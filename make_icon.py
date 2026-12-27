# -*- coding: utf-8 -*-
"""
从高清源图 assets/icon_source.png 生成《外墙精修大师》透明圆角图标：
- app.ico（含 256 / 128 / 64 / 48 / 32 / 16 六个 RGBA 尺寸）
- web/favicon.png（64×64 RGBA）
- web/logo.png（128×128 RGBA，供界面左上角 32×32 高清显示）

流程：
1. 从画布四角出发做连通域洪泛填充，精准识别外围纯白背景（不误伤内部金属高光）；
2. 对主体轮廓做轻度收缩 + 亚像素柔和抗锯齿羽化；
3. 对半透明过渡边缘做去白晕（Defringe）颜色替换，确保深色桌面与任务栏无白边；
4. 按主体紧贴裁切并居中放入 512×512 透明画布（占 92%），高质量缩放导出多尺寸产物。
"""

from __future__ import annotations

from collections import deque
from pathlib import Path

import cv2
import numpy as np
from PIL import Image

APP_ROOT = Path(__file__).resolve().parent
SRC_PATH = APP_ROOT / "assets" / "icon_source.png"
WEB_DIR = APP_ROOT / "web"
ICO_PATH = APP_ROOT / "app.ico"
FAVICON_PATH = WEB_DIR / "favicon.png"
LOGO_PATH = WEB_DIR / "logo.png"

ICO_SIZES = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]


def _flood_fill_outer_background(rgb: np.ndarray, min_chan_thresh: int = 225, white_dist_thresh: float = 36.0) -> np.ndarray:
    """从四条边界像素出发洪泛填充纯白/近白外围背景，返回布尔掩码（True 表示外围背景）。"""
    h, w = rgb.shape[:2]
    arr = rgb.astype(np.float32)
    dist_white = np.sqrt(np.sum((255.0 - arr) ** 2, axis=2))
    is_bg_cand = (rgb.min(axis=2) >= min_chan_thresh) | (dist_white <= white_dist_thresh)

    bg = np.zeros((h, w), dtype=bool)
    q: deque[tuple[int, int]] = deque()

    def try_push(y: int, x: int) -> None:
        if 0 <= y < h and 0 <= x < w and not bg[y, x] and is_bg_cand[y, x]:
            bg[y, x] = True
            q.append((y, x))

    for x in range(w):
        try_push(0, x)
        try_push(h - 1, x)
    for y in range(h):
        try_push(y, 0)
        try_push(y, w - 1)

    while q:
        cy, cx = q.popleft()
        try_push(cy - 1, cx)
        try_push(cy + 1, cx)
        try_push(cy, cx - 1)
        try_push(cy, cx + 1)
    return bg


def extract_clean_icon(src_path: Path, canvas_size: int = 512, fill_ratio: float = 0.92) -> Image.Image:
    """抠除纯白背景并去白晕，居中缩放至透明正方形画布。"""
    rgb = np.array(Image.open(src_path).convert("RGB"))
    h, w = rgb.shape[:2]

    # 1. 仅剔除外围连通纯白背景，保留主体内部高光
    bg_mask = _flood_fill_outer_background(rgb, min_chan_thresh=220, white_dist_thresh=42.0)
    fg_raw = (~bg_mask).astype(np.uint8)

    # 只保留最大连通主体，过滤偶发孤立噪点
    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(fg_raw, connectivity=8)
    if num_labels > 1:
        largest_label = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        fg_raw = (labels == largest_label).astype(np.uint8)

    # 2. 基于距离变换向内轻度收缩（避开外圈白底混色像素），再做 1.1px 柔和抗锯齿羽化
    dist_in = cv2.distanceTransform(fg_raw, cv2.DIST_L2, 5)
    shrink_px = 1.8
    feather_px = 1.1
    alpha = np.clip((dist_in - shrink_px) / feather_px, 0.0, 1.0)

    # 3. 去白晕（Defringe）：将边界及外侧过渡像素的颜色替换为内部不透明主体像素色
    #    这样即便在 1px 抗锯齿或后续 LANCZOS 缩小时也不会把白底色混进深色背景边缘
    solid_mask = (dist_in >= shrink_px + 2.2).astype(np.uint8)
    out_rgb = rgb.copy()
    edge_zone = (alpha > 0.0) & (solid_mask == 0)
    if np.any(solid_mask) and np.any(edge_zone):
        # 通过距离变换索引最近的内圈不透明像素，快速填充颜色
        _, nearest_idx = cv2.distanceTransformWithLabels(
            1 - solid_mask, cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL
        )
        # 建立 label -> (y, x) 映射
        sy, sx = np.where(solid_mask > 0)
        lbl_vals = nearest_idx[sy, sx]
        max_lbl = int(nearest_idx.max()) + 1
        lut_r = np.zeros(max_lbl, dtype=np.uint8)
        lut_g = np.zeros(max_lbl, dtype=np.uint8)
        lut_b = np.zeros(max_lbl, dtype=np.uint8)
        lut_r[lbl_vals] = rgb[sy, sx, 0]
        lut_g[lbl_vals] = rgb[sy, sx, 1]
        lut_b[lbl_vals] = rgb[sy, sx, 2]

        ey, ex = np.where(edge_zone | (alpha == 0.0))
        el = nearest_idx[ey, ex]
        out_rgb[ey, ex, 0] = lut_r[el]
        out_rgb[ey, ex, 1] = lut_g[el]
        out_rgb[ey, ex, 2] = lut_b[el]

    alpha_u8 = np.clip(np.round(alpha * 255.0), 0, 255).astype(np.uint8)
    rgba = np.dstack([out_rgb, alpha_u8])

    # 4. 紧贴主体外接正方形裁切
    ys, xs = np.where(alpha_u8 > 8)
    if len(xs) == 0 or len(ys) == 0:
        raise RuntimeError("未能检测到有效图标主体")
    x0, x1 = int(xs.min()), int(xs.max()) + 1
    y0, y1 = int(ys.min()), int(ys.max()) + 1
    crop = rgba[y0:y1, x0:x1]
    ch, cw = crop.shape[:2]
    side = max(cw, ch)

    square = np.zeros((side, side, 4), dtype=np.uint8)
    ox = (side - cw) // 2
    oy = (side - ch) // 2
    square[oy : oy + ch, ox : ox + cw] = crop

    # 5. 预乘 Alpha 后做 LANCZOS 高质量缩放，彻底避免透明边泛白/泛黑
    target_inner = max(1, int(round(canvas_size * fill_ratio)))
    sq_img = Image.fromarray(square, mode="RGBA")
    resized = sq_img.resize((target_inner, target_inner), Image.Resampling.LANCZOS)

    canvas = Image.new("RGBA", (canvas_size, canvas_size), (0, 0, 0, 0))
    pad = (canvas_size - target_inner) // 2
    canvas.paste(resized, (pad, pad), resized)
    return canvas


def main() -> None:
    if not SRC_PATH.is_file():
        raise FileNotFoundError(f"未找到源图标文件：{SRC_PATH}")
    WEB_DIR.mkdir(parents=True, exist_ok=True)

    master = extract_clean_icon(SRC_PATH, canvas_size=512, fill_ratio=0.92)

    # 显式逐尺寸高质量重采样并写入 app.ico，确保 6 个尺寸帧完整嵌入
    frames = [master.resize(sz, Image.Resampling.LANCZOS) for sz in ICO_SIZES]
    frames[0].save(ICO_PATH, format="ICO", append_images=frames[1:], sizes=ICO_SIZES)

    # 导出网页端 favicon 与左上角高清 logo
    master.resize((64, 64), Image.Resampling.LANCZOS).save(FAVICON_PATH, format="PNG")
    master.resize((128, 128), Image.Resampling.LANCZOS).save(LOGO_PATH, format="PNG")

    print(f"已生成图标:\n  {ICO_PATH}\n  {FAVICON_PATH}\n  {LOGO_PATH}")


if __name__ == "__main__":
    main()
