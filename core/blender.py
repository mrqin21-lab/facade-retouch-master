# -*- coding: utf-8 -*-
"""
选区蒙版生成与 CIE Lab 零重影光照平面融合引擎 V1.1：
- 支持矩形(rect)、多边形(polygon)、自由画笔(brush)三种建筑常用选区；
- 核心升级：基于选区外环干净墙面拟合平滑 2D 线性光照/色度平面 (P(x,y) = c0 + c1*x + c2*y)，
  彻底根治旧浮雕暗影透过低频层形成“淡灰重影/发脏”的问题！
- 提供「融光影 (relight)」和「保原色 (keep_color)」两种融合模式：
  - relight: 亮度 = L2_plane + detail_gain * (L1 - L1_plane) + 极高频平坦底板微颗粒；
             色度 = ab2_plane（完全排除豆包旧浮雕的冷灰阴影斑），羽化过渡带无缝衔接周边原像素；
  - keep_color: 亮度同上零重影平面；色度在补偿环境色温差后按 color_keep 保留酷家乐原色（专救金线/木柱）。
"""

from __future__ import annotations

from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from .upscaler import enhance_clarity


def compute_shape_bbox(shape: dict, img_w: int, img_h: int) -> Tuple[int, int, int, int]:
    """根据选区定义计算图像坐标系下的外接矩形 (x0, y0, x1, y1)。"""
    stype = shape.get("type", "rect")
    if stype == "rect":
        x = float(shape["x"])
        y = float(shape["y"])
        w = float(shape["w"])
        h = float(shape["h"])
        x0, x1 = (x, x + w) if w >= 0 else (x + w, x)
        y0, y1 = (y, y + h) if h >= 0 else (y + h, y)
    elif stype == "polygon":
        pts = shape.get("points", [])
        if not pts:
            raise ValueError("多边形选区缺少顶点")
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    elif stype == "brush":
        strokes = shape.get("strokes", [])
        radius = float(shape.get("radius", 18.0))
        xs, ys = [], []
        for stroke in strokes:
            r = float(stroke.get("radius", radius))
            for p in stroke.get("points", []):
                xs.extend([float(p[0]) - r, float(p[0]) + r])
                ys.extend([float(p[1]) - r, float(p[1]) + r])
        if not xs:
            raise ValueError("画笔选区缺少轨迹")
        x0, x1, y0, y1 = min(xs), max(xs), min(ys), max(ys)
    else:
        raise ValueError(f"不支持的选区类型: {stype}")

    ix0 = max(0, min(img_w - 2, int(np.floor(x0))))
    iy0 = max(0, min(img_h - 2, int(np.floor(y0))))
    ix1 = max(ix0 + 2, min(img_w, int(np.ceil(x1))))
    iy1 = max(iy0 + 2, min(img_h, int(np.ceil(y1))))
    return ix0, iy0, ix1, iy1


def build_patch_mask(
    shape: dict,
    work_box: Tuple[int, int, int, int],
    feather: float = 10.0,
) -> np.ndarray:
    """在 work_box 局部窗口内生成 float32 羽化蒙版 (0.0~1.0)。"""
    wx0, wy0, wx1, wy1 = work_box
    ww, wh = wx1 - wx0, wy1 - wy0
    mask = np.zeros((wh, ww), dtype=np.float32)

    stype = shape.get("type", "rect")
    if stype == "rect":
        x = float(shape["x"]) - wx0
        y = float(shape["y"]) - wy0
        w = float(shape["w"])
        h = float(shape["h"])
        x0, x1 = (x, x + w) if w >= 0 else (x + w, x)
        y0, y1 = (y, y + h) if h >= 0 else (y + h, y)
        ix0, iy0 = max(0, int(round(x0))), max(0, int(round(y0)))
        ix1, iy1 = min(ww, int(round(x1))), min(wh, int(round(y1)))
        mask[iy0:iy1, ix0:ix1] = 1.0
    elif stype == "polygon":
        pts = shape.get("points", [])
        if len(pts) >= 3:
            poly = np.array([[float(p[0]) - wx0, float(p[1]) - wy0] for p in pts], dtype=np.int32)
            cv2.fillPoly(mask, [poly], 1.0)
    elif stype == "brush":
        default_r = float(shape.get("radius", 18.0))
        for stroke in shape.get("strokes", []):
            pts = stroke.get("points", [])
            r = max(1, int(round(float(stroke.get("radius", default_r)))))
            if len(pts) == 1:
                px = int(round(float(pts[0][0]) - wx0))
                py = int(round(float(pts[0][1]) - wy0))
                cv2.circle(mask, (px, py), r, 1.0, thickness=-1, lineType=cv2.LINE_AA)
            elif len(pts) >= 2:
                arr = np.array(
                    [[int(round(float(p[0]) - wx0)), int(round(float(p[1]) - wy0))] for p in pts],
                    dtype=np.int32,
                )
                cv2.polylines(mask, [arr], False, 1.0, thickness=r * 2, lineType=cv2.LINE_AA)
                for p in arr:
                    cv2.circle(mask, (int(p[0]), int(p[1])), r, 1.0, thickness=-1, lineType=cv2.LINE_AA)

    feather = float(max(0.0, feather))
    if feather >= 0.5:
        sigma = max(0.8, feather * 0.55)
        ksize = int(np.ceil(sigma * 6)) | 1
        ksize = min(ksize, max(3, (min(ww, wh) // 2) | 1))
        mask = cv2.GaussianBlur(mask, (ksize, ksize), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_CONSTANT)

    return np.clip(mask, 0.0, 1.0)


def _fit_2d_plane(channel: np.ndarray, ys: np.ndarray, xs: np.ndarray, h: int, w: int, clip_range=None) -> np.ndarray:
    """
    在给定采样像素 (ys, xs) 上做稳健 2D 线性平面拟合（剔除异常深黑窗框/强反光噪点），
    返回整块 (h, w) 的平滑光照/色度平面。
    """
    vals = channel[ys, xs].astype(np.float64)
    # 先用中位数 + MAD 剔除跨进窗框或极暗极亮阴影的离群像素
    med = float(np.median(vals))
    mad = float(np.median(np.abs(vals - med)))
    if mad > 1e-4:
        keep = np.abs(vals - med) <= max(3.5, 2.5 * 1.4826 * mad)
        if int(keep.sum()) >= max(30, int(len(vals) * 0.35)):
            ys_f, xs_f, vals_f = ys[keep], xs[keep], vals[keep]
        else:
            ys_f, xs_f, vals_f = ys, xs, vals
    else:
        ys_f, xs_f, vals_f = ys, xs, vals

    # 归一化坐标 [-1, 1] 保证矩阵数值稳定
    nx = (xs_f.astype(np.float64) / max(w - 1, 1)) * 2.0 - 1.0
    ny = (ys_f.astype(np.float64) / max(h - 1, 1)) * 2.0 - 1.0
    A = np.column_stack([np.ones_like(nx), nx, ny])
    coef, _, _, _ = np.linalg.lstsq(A, vals_f, rcond=None)

    gx = np.linspace(-1.0, 1.0, w, dtype=np.float64)
    gy = np.linspace(-1.0, 1.0, h, dtype=np.float64)
    plane = coef[0] + coef[1] * gx[None, :] + coef[2] * gy[:, None]
    # 限幅在采样分布稳健区间附近，避免长条形边界外推过冲
    lo = float(np.percentile(vals_f, 5)) - 6.0
    hi = float(np.percentile(vals_f, 95)) + 6.0
    plane = np.clip(plane, lo, hi)
    if clip_range is not None:
        plane = np.clip(plane, clip_range[0], clip_range[1])
    return plane.astype(np.float32)


def _sample_clean_ring(mask: np.ndarray, L1: np.ndarray, L2: np.ndarray, canvas_scale: float):
    """
    构造选区外环干净墙面采样带（优先避开黑窗框、深阴影和高梯度边缘）。
    返回 (ys, xs) 或 None（样本不足时回退全局低频）。
    """
    h, w = mask.shape
    core = (mask > 0.15).astype(np.uint8)
    if int(core.sum()) < 20:
        return None

    r_in = max(3, int(round(4 * canvas_scale)))
    r_out = max(14, int(round(20 * canvas_scale)))
    k_in = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (r_in * 2 + 1, r_in * 2 + 1))
    k_out = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (r_out * 2 + 1, r_out * 2 + 1))
    ring_raw = (cv2.dilate(core, k_out) > 0) & (cv2.dilate(core, k_in) == 0)

    # 同时筛选梯度平缓且与选区墙面亮度接近的像素，尽量排除黑窗框和树叶
    core_med_L1 = float(np.median(L1[core > 0]))
    core_med_L2 = float(np.median(L2[core > 0]))

    # 取外环像素
    gx = cv2.Sobel(L2, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(L2, cv2.CV_32F, 0, 1, ksize=3)
    grad2 = np.sqrt(gx * gx + gy * gy)

    clean = (
        ring_raw
        & (grad2 < 14.0)
        & (np.abs(L1 - core_med_L1) < 24.0)
        & (np.abs(L2 - core_med_L2) < 24.0)
    )
    ys, xs = np.where(clean)
    if len(ys) >= 80:
        return ys, xs

    # 若严格筛选样本偏少，放宽为外环全部像素（再交由 _fit_2d_plane 内部 MAD 剔除离群值）
    ys_fb, xs_fb = np.where(ring_raw)
    if len(ys_fb) >= 80:
        return ys_fb, xs_fb

    # 极端兜底：取蒙版自身最明亮平坦的部分（一般是墙面底板而非阴影/花纹）
    flat_core = (core > 0) & (grad2 < 10.0) & (L1 >= np.percentile(L1[core > 0], 35))
    ys_c, xs_c = np.where(flat_core)
    if len(ys_c) >= 60:
        return ys_c, xs_c
    return None


def blend_patch(
    kjl_patch: np.ndarray,
    target_patch: np.ndarray,
    mask_patch: np.ndarray,
    mode: str = "relight",
    detail_gain: float = 1.05,
    grain_weight: float = 0.25,
    color_keep: float = 0.85,
    opacity: float = 1.0,
    canvas_scale: float = 1.0,
) -> np.ndarray:
    """
    在 float32 CIE Lab 空间将酷家乐局部锐利细节干净无重影地融入豆包光影与真石漆质感中。
    """
    eff_mask = np.clip(mask_patch.astype(np.float32) * float(np.clip(opacity, 0.0, 1.0)), 0.0, 1.0)
    if float(np.max(eff_mask)) < 1e-4:
        return target_patch.copy()

    ph, pw = target_patch.shape[:2]
    lab1 = cv2.cvtColor(kjl_patch.astype(np.float32) / 255.0, cv2.COLOR_RGB2Lab)
    lab2 = cv2.cvtColor(target_patch.astype(np.float32) / 255.0, cv2.COLOR_RGB2Lab)

    L1, a1, b1 = lab1[:, :, 0], lab1[:, :, 1], lab1[:, :, 2]
    L2, a2, b2 = lab2[:, :, 0], lab2[:, :, 1], lab2[:, :, 2]

    # 采样选区外环干净墙面，拟合平滑 2D 光照/色度平面（彻底剔除豆包旧浮雕的暗影重影）
    ring = _sample_clean_ring(eff_mask, L1, L2, canvas_scale)

    # 提取极高频真石漆微颗粒（采用极小 sigma，仅抓微米级颗粒，绝不带入大块旧阴影！）
    grain_sigma = float(np.clip(1.35 * canvas_scale, 1.0, 2.2))
    L2_micro = cv2.GaussianBlur(L2, (0, 0), sigmaX=grain_sigma, sigmaY=grain_sigma, borderType=cv2.BORDER_REFLECT)
    grain2 = np.clip(L2 - L2_micro, -3.5, 3.5)

    # 基于酷家乐 L1 梯度构造平坦底板权重（平坦区≈1，浮雕/回字纹/福字边缘≈0）
    gx = cv2.Sobel(L1, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(L1, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.sqrt(gx * gx + gy * gy)
    grad_smooth = cv2.GaussianBlur(grad, (0, 0), max(1.0, 1.25 * canvas_scale))
    flat_w = 1.0 - np.clip((grad_smooth - 2.8) / 8.5, 0.0, 1.0)
    flat_w = cv2.GaussianBlur(flat_w, (0, 0), max(0.9, 1.0 * canvas_scale))

    if ring is not None:
        ys, xs = ring
        L1_plane = _fit_2d_plane(L1, ys, xs, ph, pw, clip_range=(0.0, 100.0))
        L2_plane = _fit_2d_plane(L2, ys, xs, ph, pw, clip_range=(0.0, 100.0))
        a1_plane = _fit_2d_plane(a1, ys, xs, ph, pw, clip_range=(-127.0, 127.0))
        b1_plane = _fit_2d_plane(b1, ys, xs, ph, pw, clip_range=(-127.0, 127.0))
        a2_plane = _fit_2d_plane(a2, ys, xs, ph, pw, clip_range=(-127.0, 127.0))
        b2_plane = _fit_2d_plane(b2, ys, xs, ph, pw, clip_range=(-127.0, 127.0))

        # 关键防重影公式：全部基于平滑干净平面映射亮度与色度，内部 0 豆包旧阴影残留！
        L_relit = L2_plane + float(detail_gain) * (L1 - L1_plane) + (float(grain_weight) * flat_w * grain2)
        # 对非常剧烈的暗部/高光差做软保护（避免超出合理亮度区间）
        L_relit = np.clip(L_relit, 0.0, 100.0)

        # 用“干净无重影平面色度”替换选区内部色度，避免豆包旧浮雕的冷灰影斑透出
        a_relit = a2_plane
        b_relit = b2_plane
    else:
        # 极端情况回退：大半径低频融合
        sigma = float(np.clip(32.0 * canvas_scale, 14.0, 68.0))
        L1_low = cv2.GaussianBlur(L1, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)
        L2_low = cv2.GaussianBlur(L2, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)
        L_relit = np.clip(L2_low + float(detail_gain) * (L1 - L1_low) + (float(grain_weight) * flat_w * grain2), 0.0, 100.0)
        a1_plane = cv2.GaussianBlur(a1, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)
        b1_plane = cv2.GaussianBlur(b1, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)
        a2_plane = cv2.GaussianBlur(a2, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)
        b2_plane = cv2.GaussianBlur(b2, (0, 0), sigmaX=sigma, sigmaY=sigma, borderType=cv2.BORDER_REFLECT)
        a_relit = a2_plane
        b_relit = b2_plane

    if mode == "keep_color":
        # 保原色模式：救回被豆包吃掉的金色压顶线/木柱原色，同时补偿豆包周边环境色温差
        ck = float(np.clip(color_keep, 0.0, 1.0))
        da = np.clip(a2_plane - a1_plane, -10.0, 10.0)
        db = np.clip(b2_plane - b1_plane, -10.0, 10.0)
        a_target = a1 + da * 0.45
        b_target = b1 + db * 0.45
        chroma1 = np.sqrt(a1 * a1 + b1 * b1)
        chroma_w = np.clip((chroma1 - 1.5) / 8.0, 0.40, 1.0)
        w_ab = ck * chroma_w
        a_inner = a_relit * (1.0 - w_ab) + a_target * w_ab
        b_inner = b_relit * (1.0 - w_ab) + b_target * w_ab
    else:
        # 融光影模式：色度完全跟随干净的豆包环境色温平面（无灰重影）
        a_inner = a_relit
        b_inner = b_relit

    # 按羽化蒙版无缝拼回原图（最外圈自然过渡回豆包周边像素）
    L_out = L2 * (1.0 - eff_mask) + L_relit * eff_mask
    a_out = a2 * (1.0 - eff_mask) + a_inner * eff_mask
    b_out = b2 * (1.0 - eff_mask) + b_inner * eff_mask

    lab_out = np.empty_like(lab2)
    lab_out[:, :, 0] = L_out
    lab_out[:, :, 1] = a_out
    lab_out[:, :, 2] = b_out

    rgb_out_f = cv2.cvtColor(lab_out, cv2.COLOR_Lab2RGB)
    return np.clip(rgb_out_f * 255.0, 0, 255).astype(np.uint8)


def compose_all_layers(
    base_img: np.ndarray,
    layers: List[dict],
    layer_cache: Dict[str, np.ndarray],
    clarity: float = 0.0,
    sharpen: float = 0.0,
) -> np.ndarray:
    """
    按顺序将所有可见修复图层合成到底图（已超分或原尺寸豆包图）上，
    并施加整图清晰度/微锐化。
    """
    out = base_img.copy()
    bh, bw = out.shape[:2]
    canvas_scale = max(0.75, min(2.2, max(bw, bh) / 2048.0))

    for layer in layers:
        if not layer.get("visible", True):
            continue
        lid = layer["id"]
        kjl_patch = layer_cache.get(lid)
        work_box = layer.get("work_box")
        if kjl_patch is None or not work_box:
            continue
        wx0, wy0, wx1, wy1 = [int(v) for v in work_box]
        if wx0 < 0 or wy0 < 0 or wx1 > bw or wy1 > bh or wx1 <= wx0 or wy1 <= wy0:
            continue

        target_patch = out[wy0:wy1, wx0:wx1]
        if kjl_patch.shape[:2] != target_patch.shape[:2]:
            continue

        feather = float(layer.get("feather", 8.0 * canvas_scale))
        mask_patch = build_patch_mask(
            layer["shape"],
            (wx0, wy0, wx1, wy1),
            feather=feather,
        )
        blended = blend_patch(
            kjl_patch=kjl_patch,
            target_patch=target_patch,
            mask_patch=mask_patch,
            mode=layer.get("mode", "relight"),
            detail_gain=float(layer.get("detail_gain", 1.05)),
            grain_weight=float(layer.get("grain_weight", 0.25)),
            color_keep=float(layer.get("color_keep", 0.85)),
            opacity=float(layer.get("opacity", 1.0)),
            canvas_scale=canvas_scale,
        )
        out[wy0:wy1, wx0:wx1] = blended

    if clarity > 1e-4 or sharpen > 1e-4:
        out = enhance_clarity(out, clarity=clarity, sharpen=sharpen)

    return out
