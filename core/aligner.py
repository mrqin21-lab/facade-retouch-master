# -*- coding: utf-8 -*-
"""
两级精准对齐引擎 V1.2（建筑立面竖直保正 + 四角自由拉正）：
- 默认 align_mode="ortho"（正立面竖直保正模式）：
  局部变换矩阵严格锁定为 [[sx, 0, tx], [ky, sy, ty], [0, 0, 1]]，
  其中 H[0, 1] === 0，从数学上 100% 保证所有垂直柱线和左右回字纹竖线绝对 0° 垂直、绝不推斜成梯形！
  ky 严格限制在 [-0.025, 0.025]（±1.4° 内），仅用于将酷家乐微倾的横框自动拉平到 0° 水平。
  求解采用「多尺度 (sx, sy) 模板粗搜」+「Powell 5 参数有界优化最大化梯度相关性」。
- align_mode="perspective"（斜墙自由透视模式）：保留原有 Affine/Homography ECC 供 45° 斜拍侧墙手动切换。
- 支持固定锚点 pivot_in_patch 与 manual_dx/manual_dy/manual_scale/manual_scale_x/manual_scale_y/manual_angle，
  所有变换合并成单个单应性矩阵，仅对酷家乐原生 4K 原图执行一次 INTER_LANCZOS4 重采样。
"""

from __future__ import annotations

from typing import List, Optional, Tuple

import cv2
import numpy as np
from scipy.optimize import minimize


def compute_edge_feature(gray: np.ndarray, blur_sigma: float = 1.0) -> np.ndarray:
    """计算对光照/色温不敏感的归一化梯度结构图。"""
    g = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), blur_sigma)
    gx = cv2.Sobel(g, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(g, cv2.CV_32F, 0, 1, ksize=3)
    mag = np.sqrt(gx * gx + gy * gy)
    mag = cv2.GaussianBlur(mag, (0, 0), max(1.0, blur_sigma * 1.15))
    p99 = float(np.percentile(mag, 99.0))
    return np.clip(mag / max(p99, 1e-5), 0.0, 1.0)


def _measure_dominant_horiz_angle(gray: np.ndarray, max_abs_deg: float = 5.0) -> Optional[float]:
    """用 HoughLinesP 检测建筑主横线倾角（度），无明显长横线时返回 None。"""
    h, w = gray.shape[:2]
    if w < 60 or h < 20:
        return None
    edges = cv2.Canny(gray, 35, 110)
    min_len = max(40, int(w * 0.25))
    lines = cv2.HoughLinesP(
        edges,
        rho=1,
        theta=np.pi / 720.0,
        threshold=max(40, int(min_len * 0.45)),
        minLineLength=min_len,
        maxLineGap=max(10, int(w * 0.03)),
    )
    if lines is None or len(lines) == 0:
        return None
    angles, weights = [], []
    for x1, y1, x2, y2 in lines.reshape(-1, 4):
        dx, dy = float(x2 - x1), float(y2 - y1)
        if abs(dx) < 1e-3:
            continue
        ang = float(np.degrees(np.arctan2(dy, dx)))
        if abs(ang) <= max_abs_deg:
            angles.append(ang)
            weights.append(float(np.hypot(dx, dy)))
    if not angles:
        return None
    order = np.argsort(angles)
    sa = np.array(angles)[order]
    sw = np.array(weights)[order]
    cum = np.cumsum(sw)
    idx = min(int(np.searchsorted(cum, cum[-1] * 0.5)), len(sa) - 1)
    return float(sa[idx])


def _homography_horiz_angle(H: np.ndarray, ref_cx: float, ref_cy: float, span: float = 300.0) -> float:
    """计算单应性矩阵 H 在 (ref_cx, ref_cy) 处对水平线段的映射倾角（度）。"""
    try:
        invH = np.linalg.inv(H.astype(np.float64))
        src_c = cv2.perspectiveTransform(
            np.float32([[[ref_cx, ref_cy]]]), invH.astype(np.float32)
        ).reshape(2)
        pts_src = np.float32([
            [src_c[0] - span * 0.5, src_c[1]],
            [src_c[0] + span * 0.5, src_c[1]],
        ]).reshape(-1, 1, 2)
        pts_dst = cv2.perspectiveTransform(pts_src, H.astype(np.float32)).reshape(-1, 2)
        return float(np.degrees(np.arctan2(pts_dst[1, 1] - pts_dst[0, 1], pts_dst[1, 0] - pts_dst[0, 0])))
    except Exception:
        return 0.0


def _is_healthy_homography(
    H: np.ndarray, src_w: int, src_h: int, dst_w: int, dst_h: int, min_ratio=0.5, max_ratio=2.0
) -> bool:
    if H is None or not np.all(np.isfinite(H)):
        return False
    corners = np.float32([[0, 0], [src_w, 0], [src_w, src_h], [0, src_h]]).reshape(-1, 1, 2)
    try:
        mc = cv2.perspectiveTransform(corners, H.astype(np.float32)).reshape(-1, 2)
    except cv2.error:
        return False
    if not np.all(np.isfinite(mc)) or not cv2.isContourConvex(mc.astype(np.float32)):
        return False
    if cv2.contourArea(mc.astype(np.float32), oriented=True) <= 0:
        return False
    w_top = np.linalg.norm(mc[1] - mc[0])
    w_bot = np.linalg.norm(mc[2] - mc[3])
    h_left = np.linalg.norm(mc[3] - mc[0])
    h_right = np.linalg.norm(mc[2] - mc[1])
    w_ref, h_ref = max(dst_w, 1), max(dst_h, 1)
    for wr in (w_top / w_ref, w_bot / w_ref):
        if not (min_ratio <= wr <= max_ratio):
            return False
    for hr in (h_left / h_ref, h_right / h_ref):
        if not (min_ratio <= hr <= max_ratio):
            return False
    if max(w_top, w_bot) / max(min(w_top, w_bot), 1e-5) > 1.8:
        return False
    if max(h_left, h_right) / max(min(h_left, h_right), 1e-5) > 1.8:
        return False
    return True


def _sift_homography(g_src: np.ndarray, g_dst: np.ndarray, ratio: float = 0.75):
    sift = cv2.SIFT_create(nfeatures=5000, contrastThreshold=0.02, edgeThreshold=12)
    kp1, des1 = sift.detectAndCompute(g_src, None)
    kp2, des2 = sift.detectAndCompute(g_dst, None)
    if des1 is None or des2 is None or len(kp1) < 12 or len(kp2) < 12:
        return None, 0, 0
    matcher = cv2.BFMatcher(cv2.NORM_L2)
    raw = matcher.knnMatch(des1, des2, k=2)
    good = [m for pair in raw if len(pair) == 2 for m, n in [pair] if m.distance < ratio * n.distance]
    if len(good) < 15:
        return None, 0, len(good)
    pts1 = np.float32([kp1[m.queryIdx].pt for m in good]).reshape(-1, 1, 2)
    pts2 = np.float32([kp2[m.trainIdx].pt for m in good]).reshape(-1, 1, 2)
    H, inliers = cv2.findHomography(pts1, pts2, cv2.USAC_MAGSAC, 4.0, maxIters=5000, confidence=0.999)
    if H is None or inliers is None:
        return None, 0, len(good)
    return H, int(inliers.sum()), len(good)


def _fallback_global_match(
    f_src: np.ndarray, f_dst: np.ndarray, src_w: int, src_h: int, dst_w: int, dst_h: int
) -> Tuple[np.ndarray, float]:
    sh, sw = f_src.shape
    dh, dw = f_dst.shape
    x0, x1 = int(sw * 0.12), int(sw * 0.88)
    y0, y1 = int(sh * 0.12), int(sh * 0.88)
    tpl_base = f_src[y0:y1, x0:x1]

    base_s = dw / float(sw)
    best = (-1.0, base_s, base_s, 0.0, 0.0)
    for k in np.linspace(0.84, 1.16, 17):
        sx = base_s * k
        sy = (dh / float(sh)) * k
        tw = int(round(tpl_base.shape[1] * sx))
        th = int(round(tpl_base.shape[0] * sy))
        if tw < 32 or th < 32 or tw >= dw - 2 or th >= dh - 2:
            continue
        tpl = cv2.resize(tpl_base, (tw, th), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(f_dst, tpl, cv2.TM_CCOEFF_NORMED)
        _, mv, _, ml = cv2.minMaxLoc(res)
        if mv > best[0]:
            best = (float(mv), float(sx), float(sy), float(ml[0] - sx * x0), float(ml[1] - sy * y0))

    score, sx, sy, tx, ty = best
    sx_full = sx * (dst_w / float(dw)) / (src_w / float(sw))
    sy_full = sy * (dst_h / float(dh)) / (src_h / float(sh))
    tx_full = tx * (dst_w / float(dw))
    ty_full = ty * (dst_h / float(dh))
    H_full = np.array([[sx_full, 0.0, tx_full], [0.0, sy_full, ty_full], [0.0, 0.0, 1.0]], dtype=np.float64)
    return H_full, score


def _build_ortho_from_global(H_global: np.ndarray, ref_cx: float, ref_cy: float) -> np.ndarray:
    """
    在目标图指定中心 (ref_cx, ref_cy) 处，从全局单应性矩阵中仅提取位置与纯 (sx, sy) 缩放比例，
    剥离所有旋转与水平/垂直剪切，生成绝对横平竖直的正交初始矩阵。
    """
    try:
        invH = np.linalg.inv(H_global.astype(np.float64))
        src_c = cv2.perspectiveTransform(
            np.float32([[[ref_cx, ref_cy]]]), invH.astype(np.float32)
        ).reshape(2)
        pts = np.float32([
            [src_c[0] - 100.0, src_c[1]],
            [src_c[0] + 100.0, src_c[1]],
            [src_c[0], src_c[1] - 100.0],
            [src_c[0], src_c[1] + 100.0],
        ]).reshape(-1, 1, 2)
        dst = cv2.perspectiveTransform(pts, H_global.astype(np.float32)).reshape(-1, 2)
        sx = max(0.5, min(2.0, float(np.linalg.norm(dst[1] - dst[0]) / 200.0)))
        sy = max(0.5, min(2.0, float(np.linalg.norm(dst[3] - dst[2]) / 200.0)))
        tx = ref_cx - sx * float(src_c[0])
        ty = ref_cy - sy * float(src_c[1])
        return np.array([[sx, 0.0, tx], [0.0, sy, ty], [0.0, 0.0, 1.0]], dtype=np.float64)
    except Exception:
        return H_global.copy().astype(np.float64)


def compute_global_alignment(kjl_rgb: np.ndarray, target_rgb: np.ndarray) -> Tuple[np.ndarray, dict]:
    """计算酷家乐 4K 原图 -> 目标豆包图的全局单应性矩阵 H_global（仅用于精确定位粗略中心）。"""
    sh, sw = kjl_rgb.shape[:2]
    dh, dw = target_rgb.shape[:2]

    scale_s = min(1.0, 1000.0 / float(max(sw, 1)))
    scale_d = min(1.0, 1000.0 / float(max(dw, 1)))
    s_small = cv2.resize(kjl_rgb, (max(2, int(round(sw * scale_s))), max(2, int(round(sh * scale_s)))), interpolation=cv2.INTER_AREA)
    d_small = cv2.resize(target_rgb, (max(2, int(round(dw * scale_d))), max(2, int(round(dh * scale_d)))), interpolation=cv2.INTER_AREA)

    g_s = cv2.cvtColor(s_small, cv2.COLOR_RGB2GRAY)
    g_d = cv2.cvtColor(d_small, cv2.COLOR_RGB2GRAY)
    f_s = compute_edge_feature(g_s)
    f_d = compute_edge_feature(g_d)
    f_s_u8 = np.clip(f_s * 255.0, 0, 255).astype(np.uint8)
    f_d_u8 = np.clip(f_d * 255.0, 0, 255).astype(np.uint8)

    S_s = np.diag([scale_s, scale_s, 1.0])
    S_d_inv = np.diag([1.0 / scale_d, 1.0 / scale_d, 1.0])

    candidates = []
    for name, a, b, ratio in (
        ("edge_sift", f_s_u8, f_d_u8, 0.78),
        ("gray_sift", g_s, g_d, 0.75),
    ):
        H_small, inliers, _ = _sift_homography(a, b, ratio=ratio)
        if H_small is not None and inliers >= 15:
            H_full = S_d_inv @ H_small @ S_s
            H_full = H_full / H_full[2, 2]
            if _is_healthy_homography(H_full, sw, sh, dw, dh):
                w_edge = cv2.warpPerspective(f_s, H_small, (f_d.shape[1], f_d.shape[0]), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT)
                corr = float(np.corrcoef(w_edge.ravel(), f_d.ravel())[0, 1]) if np.std(w_edge) > 1e-5 else 0.0
                tilt = abs(_homography_horiz_angle(H_full, dw * 0.5, dh * 0.5, span=dw * 0.4))
                penalty = max(0.0, tilt - 2.5) * 0.08
                rank = corr + min(inliers, 400) / 1500.0 - penalty
                candidates.append((rank, corr, inliers, tilt, name, H_full))

    if candidates:
        candidates.sort(key=lambda x: x[0], reverse=True)
        _, best_corr, inliers, tilt, method, H_best = candidates[0]
        H_best = H_best / H_best[2, 2]
        level = "精准" if best_corr >= 0.35 or inliers >= 80 else ("良好" if best_corr >= 0.25 or inliers >= 25 else "可微调")
        return H_best, {
            "method": method,
            "inliers": inliers,
            "score": round(float(best_corr), 4),
            "tilt_deg": round(float(tilt), 3),
            "level": level,
        }

    H_fb, score_fb = _fallback_global_match(f_s, f_d, sw, sh, dw, dh)
    if _is_healthy_homography(H_fb, sw, sh, dw, dh, min_ratio=0.45, max_ratio=2.2):
        level = "精准" if score_fb >= 0.40 else ("良好" if score_fb >= 0.28 else "可微调")
        return H_fb, {
            "method": "template_ortho",
            "inliers": 0,
            "score": round(float(score_fb), 4),
            "tilt_deg": 0.0,
            "level": level,
        }

    H_id = np.array([[dw / float(sw), 0.0, 0.0], [0.0, dh / float(sh), 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    return H_id, {
        "method": "resize_fallback",
        "inliers": 0,
        "score": 0.0,
        "tilt_deg": 0.0,
        "level": "可微调",
    }


def _compute_corr(a: np.ndarray, b: np.ndarray) -> float:
    sa = float(np.std(a))
    sb = float(np.std(b))
    if sa < 1e-6 or sb < 1e-6:
        return 0.0
    c = float(np.corrcoef(a.ravel(), b.ravel())[0, 1])
    return 0.0 if not np.isfinite(c) else c


def _apply_manual_transform(
    H_local: np.ndarray,
    ww: int,
    wh: int,
    dx: float = 0.0,
    dy: float = 0.0,
    scale: float = 1.0,
    angle_deg: float = 0.0,
    bbox_in_patch: Optional[Tuple[int, int, int, int]] = None,
    pivot_in_patch: Optional[Tuple[float, float]] = None,
    scale_x: float = 1.0,
    scale_y: float = 1.0,
) -> np.ndarray:
    """
    一次性组合：手动微移(dx,dy) + 独立横纵微缩(scale*scale_x, scale*scale_y) + 微旋转(angle_deg)。
    锚点优先级：固定 pivot_in_patch -> bbox_in_patch 中心 -> work_box 中心，
    确保拖大/缩小选区框时不会因为锚点漂移导致画面跳动。
    """
    H_out = H_local.astype(np.float64)
    sx = float(scale) * float(scale_x)
    sy = float(scale) * float(scale_y)
    if abs(dx) > 1e-6 or abs(dy) > 1e-6 or abs(sx - 1.0) > 1e-6 or abs(sy - 1.0) > 1e-6 or abs(angle_deg) > 1e-6:
        if pivot_in_patch is not None:
            cx, cy = float(pivot_in_patch[0]), float(pivot_in_patch[1])
        elif bbox_in_patch is not None:
            cx = (float(bbox_in_patch[0]) + float(bbox_in_patch[2])) * 0.5
            cy = (float(bbox_in_patch[1]) + float(bbox_in_patch[3])) * 0.5
        else:
            cx, cy = ww * 0.5, wh * 0.5
        rad = np.radians(float(angle_deg))
        c, s = float(np.cos(rad)), float(np.sin(rad))
        T1 = np.array([[1.0, 0.0, -cx], [0.0, 1.0, -cy], [0.0, 0.0, 1.0]], dtype=np.float64)
        RS = np.array([[sx * c, -sy * s, 0.0], [sx * s, sy * c, 0.0], [0.0, 0.0, 1.0]], dtype=np.float64)
        T2 = np.array([[1.0, 0.0, cx + dx], [0.0, 1.0, cy + dy], [0.0, 0.0, 1.0]], dtype=np.float64)
        H_out = T2 @ RS @ T1 @ H_out
    return H_out


def rebase_patch_matrix(
    H_old_patch: np.ndarray,
    old_work_box: Tuple[int, int, int, int],
    new_work_box: Tuple[int, int, int, int],
) -> np.ndarray:
    """
    当用户只拖动虚线框改变选区大小时，将既有的精准对齐矩阵从 old_work_box 平移到 new_work_box，
    做到「只改选区范围、绝不扯变形里面的酷家乐原图」。
    """
    dx = float(old_work_box[0]) - float(new_work_box[0])
    dy = float(old_work_box[1]) - float(new_work_box[1])
    T = np.array([[1.0, 0.0, dx], [0.0, 1.0, dy], [0.0, 0.0, 1.0]], dtype=np.float64)
    return T @ H_old_patch.astype(np.float64)


def _solve_ortho_5dof(
    kjl_rgb: np.ndarray,
    H_start_ortho: np.ndarray,
    ww: int,
    wh: int,
    f_tgt: np.ndarray,
    s_fit: float,
    fw: int,
    fh: int,
    erx0: int,
    ery0: int,
    erx1: int,
    ery1: int,
) -> Tuple[np.ndarray, float, float]:
    """
    核心正立面竖直保正对齐器：
    变换严格锁定为 M = [[sx, 0, tx], [ky, sy, ty]]（其中 H[0,1] === 0！），
    数学上 100% 保证所有竖向线条（柱边、回字纹竖边、窗框竖边）保持 0.0° 绝对垂直！
    ky 严格约束在 [-0.025, 0.025]（±1.4° 内），仅用来将微斜横框拉平到水平。
    返回: (H_full_to_patch, best_corr, horiz_deg)
    """
    kjl_base_patch = cv2.warpPerspective(
        kjl_rgb, H_start_ortho, (ww, wh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )
    g_kjl = cv2.cvtColor(kjl_base_patch, cv2.COLOR_RGB2GRAY)
    g_kjl_s = cv2.resize(g_kjl, (fw, fh), interpolation=cv2.INTER_AREA) if s_fit < 0.99 else g_kjl
    f_kjl = compute_edge_feature(g_kjl_s, blur_sigma=1.1)

    # 扁长条/竖长条：把外围左右柱头、上下挑檐也纳入锚定评分框，防止重复回字纹锁错格
    eval_tgt = f_tgt[ery0:ery1, erx0:erx1]
    rcx = (erx0 + erx1) * 0.5
    rcy = (ery0 + ery1) * 0.5
    eh = ery1 - ery0
    ew = erx1 - erx0

    def make_M(sx: float, sy: float, tx: float, ty: float, ky: float) -> np.ndarray:
        """围绕核心选区中心 (rcx, rcy) 构造竖直保正仿射矩阵 (M[0,1] === 0)。"""
        return np.array([
            [sx, 0.0, (1.0 - sx) * rcx + tx],
            [ky, sy, (1.0 - sy) * rcy - ky * rcx + ty],
        ], dtype=np.float32)

    def eval_params(sx: float, sy: float, tx: float, ty: float, ky: float) -> float:
        M = make_M(sx, sy, tx, ty, ky)
        w_f = cv2.warpAffine(f_kjl, M, (fw, fh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        return _compute_corr(w_f[ery0:ery1, erx0:erx1], eval_tgt)

    # 第 1 步：放宽搜索范围（支持大位移）+ 9×9 多尺度 (sx, sy) 粗搜 + matchTemplate
    base_corr = eval_params(1.0, 1.0, 0.0, 0.0, 0.0)
    best = (base_corr, 1.0, 1.0, 0.0, 0.0)
    max_shift_x = max(28, int(round(min(64, max(ew * 0.30, (fw - ew) * 0.42)))))
    max_shift_y = max(28, int(round(min(64, max(eh * 0.45, (fh - eh) * 0.42)))))
    sx0_sr = max(0, erx0 - max_shift_x)
    sy0_sr = max(0, ery0 - max_shift_y)
    sx1_sr = min(fw, erx1 + max_shift_x)
    sy1_sr = min(fh, ery1 + max_shift_y)
    search_tgt = f_tgt[sy0_sr:sy1_sr, sx0_sr:sx1_sr]

    for sx in np.linspace(0.90, 1.10, 9):
        for sy in np.linspace(0.90, 1.10, 9):
            M_s = make_M(float(sx), float(sy), 0.0, 0.0, 0.0)
            w_s = cv2.warpAffine(f_kjl, M_s, (fw, fh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
            tpl = w_s[ery0:ery1, erx0:erx1]
            if search_tgt.shape[0] <= tpl.shape[0] or search_tgt.shape[1] <= tpl.shape[1]:
                continue
            res = cv2.matchTemplate(search_tgt, tpl, cv2.TM_CCOEFF_NORMED)
            _, mv, _, ml = cv2.minMaxLoc(res)
            tx = float((sx0_sr + ml[0]) - erx0)
            ty = float((sy0_sr + ml[1]) - ery0)
            if mv > best[0]:
                best = (float(mv), float(sx), float(sy), tx, ty)

    _, sx_b, sy_b, tx_b, ty_b = best

    # 第 2 步：在粗搜最优邻域内用 Powell 优化 5 参数 (sx, sy, tx, ty, ky)，严控 |ky| <= 0.025
    # 先快速扫描 5 个 ky 初始值（-0.015 ~ +0.015）避开局部极小
    best_ky = 0.0
    best_k_corr = eval_params(sx_b, sy_b, tx_b, ty_b, 0.0)
    for ky_try in (-0.018, -0.009, 0.009, 0.018):
        c_k = eval_params(sx_b, sy_b, tx_b, ty_b, ky_try)
        if c_k > best_k_corr + 0.003:
            best_k_corr = c_k
            best_ky = ky_try

    bounds = [
        (max(0.88, sx_b - 0.045), min(1.12, sx_b + 0.045)),
        (max(0.88, sy_b - 0.045), min(1.12, sy_b + 0.045)),
        (tx_b - 10.0, tx_b + 10.0),
        (ty_b - 10.0, ty_b + 10.0),
        (-0.025, 0.025),
    ]

    # 对 ky != 0 加极轻微正则化：若水平 0° 和微倾相关性几乎一样，优先选绝对水平！
    def obj(p):
        c_val = eval_params(float(p[0]), float(p[1]), float(p[2]), float(p[3]), float(p[4]))
        reg = abs(float(p[4])) * 0.25
        return -(c_val - reg)

    try:
        opt = minimize(
            obj,
            x0=np.array([sx_b, sy_b, tx_b, ty_b, best_ky], dtype=np.float64),
            method="Powell",
            bounds=bounds,
            options={"maxiter": 60, "xtol": 1e-3, "ftol": 1e-4},
        )
        p_opt = opt.x
        c_opt = eval_params(float(p_opt[0]), float(p_opt[1]), float(p_opt[2]), float(p_opt[3]), float(p_opt[4]))
        if c_opt >= best_k_corr - 0.002:
            sx_f, sy_f, tx_f, ty_f, ky_f = [float(v) for v in p_opt]
            final_corr = c_opt
        else:
            sx_f, sy_f, tx_f, ty_f, ky_f = sx_b, sy_b, tx_b, ty_b, best_ky
            final_corr = best_k_corr
    except Exception:
        sx_f, sy_f, tx_f, ty_f, ky_f = sx_b, sy_b, tx_b, ty_b, best_ky
        final_corr = best_k_corr

    M_small = make_M(sx_f, sy_f, tx_f, ty_f, ky_f)
    H_d_small = np.vstack([M_small, [0.0, 0.0, 1.0]]).astype(np.float64)

    S_down = np.diag([s_fit, s_fit, 1.0])
    S_up = np.diag([1.0 / s_fit, 1.0 / s_fit, 1.0])
    H_delta_full = S_up @ H_d_small @ S_down
    H_full_to_patch = H_delta_full @ H_start_ortho
    horiz_deg = float(np.degrees(np.arctan2(ky_f, sx_f)))
    return H_full_to_patch, float(final_corr), horiz_deg


def _solve_perspective_ecc(
    kjl_rgb: np.ndarray,
    H_start_base: np.ndarray,
    ww: int,
    wh: int,
    f_tgt: np.ndarray,
    s_fit: float,
    fw: int,
    fh: int,
    erx0: int,
    ery0: int,
    erx1: int,
    ery1: int,
) -> Tuple[np.ndarray, float, float]:
    """斜墙自由透视模式（供 45° 斜拍侧墙手动切换使用）。"""
    kjl_base_patch = cv2.warpPerspective(
        kjl_rgb, H_start_base, (ww, wh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
    )
    g_kjl = cv2.cvtColor(kjl_base_patch, cv2.COLOR_RGB2GRAY)
    g_kjl_s = cv2.resize(g_kjl, (fw, fh), interpolation=cv2.INTER_AREA) if s_fit < 0.99 else g_kjl
    f_kjl = compute_edge_feature(g_kjl_s, blur_sigma=1.1)
    eval_tgt = f_tgt[ery0:ery1, erx0:erx1]

    def eval_delta(H_d_small: np.ndarray) -> float:
        w_f = cv2.warpPerspective(f_kjl, H_d_small, (fw, fh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
        return _compute_corr(w_f[ery0:ery1, erx0:erx1], eval_tgt)

    best_corr = eval_delta(np.eye(3, dtype=np.float64))
    best_H_small = np.eye(3, dtype=np.float64)

    max_shift = int(round(min(30, max(16, min(erx1 - erx0, ery1 - ery0) * 0.25))))
    sx0 = max(0, erx0 - max_shift)
    sy0 = max(0, ery0 - max_shift)
    sx1 = min(fw, erx1 + max_shift)
    sy1 = min(fh, ery1 + max_shift)
    tpl = f_kjl[ery0:ery1, erx0:erx1]
    search = f_tgt[sy0:sy1, sx0:sx1]
    H_shift = np.eye(3, dtype=np.float64)
    if tpl.shape[0] >= 12 and tpl.shape[1] >= 12 and search.shape[0] > tpl.shape[0] and search.shape[1] > tpl.shape[1]:
        res = cv2.matchTemplate(search, tpl, cv2.TM_CCOEFF_NORMED)
        _, _, _, ml = cv2.minMaxLoc(res)
        H_shift = np.array([[1.0, 0.0, float((sx0 + ml[0]) - erx0)], [0.0, 1.0, float((sy0 + ml[1]) - ery0)], [0.0, 0.0, 1.0]], dtype=np.float64)
        c_s = eval_delta(H_shift)
        if c_s > best_corr:
            best_corr, best_H_small = c_s, H_shift

    cx_pad = int(round((erx1 - erx0) * 0.12))
    cy_pad = int(round((ery1 - ery0) * 0.12))
    rx0_e, ry0_e = max(0, erx0 - cx_pad), max(0, ery0 - cy_pad)
    rx1_e, ry1_e = min(fw, erx1 + cx_pad), min(fh, ery1 + cy_pad)
    f_sh = cv2.warpPerspective(f_kjl, H_shift, (fw, fh), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    roi_kjl = f_sh[ry0_e:ry1_e, rx0_e:rx1_e]
    roi_tgt = f_tgt[ry0_e:ry1_e, rx0_e:rx1_e]
    T_to = np.array([[1.0, 0.0, -rx0_e], [0.0, 1.0, -ry0_e], [0.0, 0.0, 1.0]], dtype=np.float64)
    T_fr = np.array([[1.0, 0.0, rx0_e], [0.0, 1.0, ry0_e], [0.0, 0.0, 1.0]], dtype=np.float64)

    if roi_kjl.shape[0] >= 24 and roi_kjl.shape[1] >= 24 and np.std(roi_kjl) > 1e-4 and np.std(roi_tgt) > 1e-4:
        criteria = (cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 400, 1e-6)
        M_aff = np.eye(2, 3, dtype=np.float32)
        try:
            _, M_aff = cv2.findTransformECC(roi_kjl, roi_tgt, M_aff, cv2.MOTION_AFFINE, criteria)
            H_aff = T_fr @ np.vstack([M_aff, [0.0, 0.0, 1.0]]).astype(np.float64) @ T_to @ H_shift
            c_a = eval_delta(H_aff)
            if c_a > best_corr:
                best_corr, best_H_small = c_a, H_aff
        except cv2.error:
            pass
        try:
            H_in = np.vstack([M_aff, [0.0, 0.0, 1.0]]).astype(np.float32)
            _, H_h = cv2.findTransformECC(roi_kjl, roi_tgt, H_in, cv2.MOTION_HOMOGRAPHY, criteria)
            H_hc = T_fr @ H_h.astype(np.float64) @ T_to @ H_shift
            c_h = eval_delta(H_hc)
            if c_h > best_corr:
                best_corr, best_H_small = c_h, H_hc
        except cv2.error:
            pass

    S_down = np.diag([s_fit, s_fit, 1.0])
    S_up = np.diag([1.0 / s_fit, 1.0 / s_fit, 1.0])
    H_full_to_patch = S_up @ best_H_small @ S_down @ H_start_base
    ang = _homography_horiz_angle(H_full_to_patch, ww * 0.5, wh * 0.5)
    return H_full_to_patch, float(best_corr), ang


def solve_local_alignment_matrix(
    kjl_rgb: np.ndarray,
    target_rgb: np.ndarray,
    H_global: np.ndarray,
    bbox: Tuple[int, int, int, int],
    align_mode: str = "ortho",
) -> Tuple[np.ndarray, Tuple[int, int, int, int], dict]:
    """
    求解局部对齐单应性矩阵。
    align_mode="ortho"（默认）: 竖直保正 5 自由度（H[0,1] === 0，绝不把竖线拉斜成梯形）
    align_mode="perspective": 自由透视（供 45° 斜拍侧墙手动切换）
    """
    th, tw = target_rgb.shape[:2]
    x0, y0, x1, y1 = [int(round(v)) for v in bbox]
    x0 = max(0, min(tw - 2, x0))
    y0 = max(0, min(th - 2, y0))
    x1 = max(x0 + 2, min(tw, x1))
    y1 = max(y0 + 2, min(th, y1))

    bw, bh = x1 - x0, y1 - y0
    pad_x = max(56, int(round(bw * 0.32)))
    pad_y = max(56, int(round(bh * 0.40)))
    # 扁长条（如门头横梁、压顶线）：自动借用左右柱头和上下挑檐作为定位地标，防错格
    if bw / max(float(bh), 1.0) > 2.2:
        pad_y = max(pad_y, min(220, int(round(bw * 0.14))))
        pad_x = max(pad_x, min(240, int(round(bw * 0.22))))
    # 竖长条（如单根罗马柱）：自动借用上下柱头柱础与相邻墙面定位
    elif bh / max(float(bw), 1.0) > 2.2:
        pad_x = max(pad_x, min(220, int(round(bh * 0.14))))
        pad_y = max(pad_y, min(200, int(round(bh * 0.20))))
    wx0, wy0 = max(0, x0 - pad_x), max(0, y0 - pad_y)
    wx1, wy1 = min(tw, x1 + pad_x), min(th, y1 + pad_y)
    ww, wh = wx1 - wx0, wy1 - wy0

    rx0, ry0 = x0 - wx0, y0 - wy0
    rx1, ry1 = x1 - wx0, y1 - wy0

    # 对齐评分框：扁长条仅轻度带入紧邻挑檐/柱头边缘（避免把上方大树天空算进来拉低相关性）
    ax0, ay0, ax1, ay1 = rx0, ry0, rx1, ry1
    if bw / max(float(bh), 1.0) > 2.2:
        ex_x = min(int(pad_x * 0.35), int(bw * 0.08))
        ex_y = min(int(pad_y * 0.25), 24)
        ax0, ay0 = max(0, rx0 - ex_x), max(0, ry0 - ex_y)
        ax1, ay1 = min(ww, rx1 + ex_x), min(wh, ry1 + ex_y)
    elif bh / max(float(bw), 1.0) > 2.2:
        ex_x = min(int(pad_x * 0.25), 24)
        ex_y = min(int(pad_y * 0.35), int(bh * 0.08))
        ax0, ay0 = max(0, rx0 - ex_x), max(0, ry0 - ex_y)
        ax1, ay1 = min(ww, rx1 + ex_x), min(wh, ry1 + ex_y)

    T_shift = np.array([[1.0, 0.0, -wx0], [0.0, 1.0, -wy0], [0.0, 0.0, 1.0]], dtype=np.float64)
    H_start_global = T_shift @ H_global.astype(np.float64)
    H_ortho_full = _build_ortho_from_global(H_global, (x0 + x1) * 0.5, (y0 + y1) * 0.5)
    H_start_ortho = T_shift @ H_ortho_full

    g_tgt = cv2.cvtColor(target_rgb[wy0:wy1, wx0:wx1], cv2.COLOR_RGB2GRAY)
    s_fit = min(1.0, 720.0 / float(max(ww, wh, 1)))
    if s_fit < 0.99:
        fw, fh = max(16, int(round(ww * s_fit))), max(16, int(round(wh * s_fit)))
        g_tgt_s = cv2.resize(g_tgt, (fw, fh), interpolation=cv2.INTER_AREA)
        erx0, ery0 = int(round(ax0 * s_fit)), int(round(ay0 * s_fit))
        erx1, ery1 = int(round(ax1 * s_fit)), int(round(ay1 * s_fit))
    else:
        s_fit = 1.0
        fw, fh = ww, wh
        g_tgt_s = g_tgt
        erx0, ery0, erx1, ery1 = ax0, ay0, ax1, ay1

    erx0 = max(0, min(fw - 4, erx0))
    ery0 = max(0, min(fh - 4, ery0))
    erx1 = max(erx0 + 4, min(fw, erx1))
    ery1 = max(ery0 + 4, min(fh, ery1))
    f_tgt = compute_edge_feature(g_tgt_s, blur_sigma=1.1)

    if align_mode == "perspective":
        H_patch, best_corr, ang_deg = _solve_perspective_ecc(
            kjl_rgb, H_start_global, ww, wh, f_tgt, s_fit, fw, fh, erx0, ery0, erx1, ery1
        )
        method = "perspective_ecc"
    else:
        H_patch, best_corr, ang_deg = _solve_ortho_5dof(
            kjl_rgb, H_start_ortho, ww, wh, f_tgt, s_fit, fw, fh, erx0, ery0, erx1, ery1
        )
        method = "ortho_5dof"

    level = "精准" if best_corr >= 0.48 else ("良好" if best_corr >= 0.30 else "可微调")
    info = {
        "method": method,
        "align_mode": align_mode,
        "corr": round(float(best_corr), 4),
        "angle_deg": round(float(ang_deg), 3),
        "level": level,
        "work_box": [wx0, wy0, wx1, wy1],
        "bbox_in_patch": [rx0, ry0, rx1, ry1],
    }
    return H_patch, (wx0, wy0, wx1, wy1), info


def render_aligned_patch(
    kjl_rgb: np.ndarray,
    H_full_to_patch: np.ndarray,
    work_box: Tuple[int, int, int, int],
    manual_dx: float = 0.0,
    manual_dy: float = 0.0,
    manual_scale: float = 1.0,
    manual_angle: float = 0.0,
    bbox_in_patch: Optional[Tuple[int, int, int, int]] = None,
    pivot_in_patch: Optional[Tuple[float, float]] = None,
    manual_scale_x: float = 1.0,
    manual_scale_y: float = 1.0,
) -> np.ndarray:
    """
    仅对酷家乐原生 4K 原图执行一次高质量 INTER_LANCZOS4 重采样，
    一并应用手动微移/独立横纵缩放/微旋转（基于固定锚点）。
    """
    wx0, wy0, wx1, wy1 = work_box
    ww, wh = wx1 - wx0, wy1 - wy0
    H_eff = _apply_manual_transform(
        H_full_to_patch,
        ww,
        wh,
        float(manual_dx),
        float(manual_dy),
        float(manual_scale),
        float(manual_angle),
        bbox_in_patch=bbox_in_patch,
        pivot_in_patch=pivot_in_patch,
        scale_x=float(manual_scale_x),
        scale_y=float(manual_scale_y),
    )
    return cv2.warpPerspective(
        kjl_rgb,
        H_eff,
        (ww, wh),
        flags=cv2.INTER_LANCZOS4,
        borderMode=cv2.BORDER_REPLICATE,
    )


def align_local_region(
    kjl_rgb: np.ndarray,
    target_rgb: np.ndarray,
    H_global: np.ndarray,
    bbox: Tuple[int, int, int, int],
    manual_dx: float = 0.0,
    manual_dy: float = 0.0,
    manual_scale: float = 1.0,
    manual_angle: float = 0.0,
    align_mode: str = "ortho",
) -> Tuple[np.ndarray, Tuple[int, int, int, int], np.ndarray, dict]:
    H_patch, work_box, info = solve_local_alignment_matrix(
        kjl_rgb, target_rgb, H_global, bbox, align_mode=align_mode
    )
    kjl_patch = render_aligned_patch(
        kjl_rgb,
        H_patch,
        work_box,
        manual_dx,
        manual_dy,
        manual_scale,
        manual_angle,
        bbox_in_patch=tuple(info["bbox_in_patch"]),
    )
    return kjl_patch, work_box, H_patch, info
