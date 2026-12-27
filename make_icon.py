# -*- coding: utf-8 -*-
"""
从纯矢量源稿 assets/icon.svg 原生光栅化生成《外墙精修大师》全套高清图标：
- app.ico（9 档 32-bit RGBA 尺寸：256 / 128 / 64 / 48 / 40 / 36 / 32 / 24 / 16，
  覆盖 Windows 100% / 125% / 150% / 200% 任务栏与标题栏精确像素，零二次缩放模糊）
- web/favicon.png（64×64）
- web/icon-32.png（32×32）
- web/icon-36.png（36×36）
- web/icon-48.png（48×48）
- web/logo.png（128×128，供界面左上角 32×32 超清显示）
- web/icon-256.png（256×256）

光栅化原理：调用本机 Edge / Chrome 无头 Chromium Skia 引擎（data URI），
同一页内分别在纯黑与纯白底色渲染所有尺寸，按精确 Alpha 反解公式还原无白边/无黑边 RGBA。
"""

from __future__ import annotations

import base64
import os
import platform
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image

APP_ROOT = Path(__file__).resolve().parent
SVG_PATH = APP_ROOT / "assets" / "icon.svg"
WEB_DIR = APP_ROOT / "web"
ICO_PATH = APP_ROOT / "app.ico"

ICO_SIZES: List[Tuple[int, int]] = [
    (256, 256),
    (128, 128),
    (64, 64),
    (48, 48),
    (40, 40),
    (36, 36),
    (32, 32),
    (24, 24),
    (16, 16),
]

PNG_EXPORTS: List[Tuple[int, str]] = [
    (64, "favicon.png"),
    (32, "icon-32.png"),
    (36, "icon-36.png"),
    (48, "icon-48.png"),
    (128, "logo.png"),
    (256, "icon-256.png"),
]


def _find_chromium_exe() -> str:
    """探测本机可用于无头矢量光栅化的 Edge / Chrome / Brave 可执行文件。"""
    sys_name = platform.system()
    candidates: List[str] = []
    if sys_name == "Windows":
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
    elif sys_name == "Darwin":
        candidates = [
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
        ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    for name in ("msedge", "microsoft-edge", "google-chrome", "chromium", "chromium-browser"):
        found = shutil.which(name)
        if found:
            return found
    raise FileNotFoundError("未找到可用于 SVG 光栅化的 Edge / Chrome 浏览器")


def _screenshot_data_uri(exe: str, html: str, png_path: Path, win_w: int, win_h: int) -> Image.Image:
    """通过 data URI 调用无头浏览器截图并等待输出文件稳定落盘。"""
    if png_path.exists():
        png_path.unlink()
    uri = "data:text/html;base64," + base64.b64encode(html.encode("utf-8")).decode("ascii")
    cmd = [
        exe,
        "--headless=new",
        "--disable-gpu",
        "--hide-scrollbars",
        "--force-device-scale-factor=1",
        f"--window-size={win_w},{win_h}",
        f"--screenshot={png_path}",
        uri,
    ]
    # 注意：Windows 下不传 CREATE_NO_WINDOW，确保无头 Edge 截图稳定落盘
    subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    deadline = time.time() + 18.0
    last_sz = -1
    stable = 0
    while time.time() < deadline:
        if png_path.is_file():
            sz = png_path.stat().st_size
            if sz > 0:
                if sz == last_sz:
                    stable += 1
                    if stable >= 2:
                        return Image.open(png_path).convert("RGB")
                else:
                    last_sz = sz
                    stable = 0
        time.sleep(0.15)
    raise RuntimeError(f"无头浏览器截图超时: {png_path}")


def render_svg_sizes_rgba(svg_path: Path, sizes: List[int]) -> Dict[int, Image.Image]:
    """一次排布所有目标尺寸，双底色渲染后精确反解无毛边 32-bit RGBA 图像。"""
    exe = _find_chromium_exe()
    svg_b64 = base64.b64encode(svg_path.read_text(encoding="utf-8").encode("utf-8")).decode("ascii")

    gap = 16
    pad = 10
    cur_x = pad
    max_h = max(sizes)
    coords: Dict[int, Tuple[int, int, int, int]] = {}
    img_tags: List[str] = []

    for sz in sizes:
        y = pad
        coords[sz] = (cur_x, y, cur_x + sz, y + sz)
        img_tags.append(
            f'<div class="ic" style="left:{cur_x}px;top:{y}px;width:{sz}px;height:{sz}px;"></div>'
        )
        cur_x += sz + gap

    win_w = max(400, cur_x + pad + 40)
    win_h = max(320, max_h + pad * 2 + 40)

    tmp_dir = Path(tempfile.mkdtemp(prefix="wq_make_icon_"))
    try:
        shots: Dict[str, np.ndarray] = {}
        for bg_name, bg_hex in (("black", "#000000"), ("white", "#FFFFFF")):
            # 仅嵌入一次 SVG base64 作为 CSS 背景，避免 Windows 命令行长度超限
            html = (
                "<!DOCTYPE html><html><head><meta charset='utf-8'>"
                "<style>"
                f"html,body{{margin:0;padding:0;background:{bg_hex};overflow:hidden;}}"
                f".ic{{position:absolute;background:url('data:image/svg+xml;base64,{svg_b64}') no-repeat center/contain;}}"
                "</style></head><body>"
                + "".join(img_tags)
                + "</body></html>"
            )
            im = _screenshot_data_uri(exe, html, tmp_dir / f"sheet_{bg_name}.png", win_w, win_h)
            shots[bg_name] = np.array(im, dtype=np.float32)

        results: Dict[int, Image.Image] = {}
        for sz, (x0, y0, x1, y1) in coords.items():
            cb = shots["black"][y0:y1, x0:x1]
            cw = shots["white"][y0:y1, x0:x1]
            alpha = 1.0 - np.mean(cw - cb, axis=2) / 255.0
            alpha = np.clip(alpha, 0.0, 1.0)
            alpha = np.where(alpha < 0.004, 0.0, alpha)

            rgb = np.zeros_like(cb)
            nz = alpha > 1e-4
            for c in range(3):
                rgb[:, :, c][nz] = np.clip(cb[:, :, c][nz] / alpha[nz], 0.0, 255.0)

            rgba = np.dstack([np.round(rgb), np.round(alpha * 255.0)]).astype(np.uint8)
            results[sz] = Image.fromarray(rgba, mode="RGBA")
        return results
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main() -> None:
    if not SVG_PATH.is_file():
        raise FileNotFoundError(f"未找到纯矢量源图标：{SVG_PATH}")
    WEB_DIR.mkdir(parents=True, exist_ok=True)

    unique_sizes = sorted({sz[0] for sz in ICO_SIZES} | {sz for sz, _ in PNG_EXPORTS}, reverse=True)
    rendered = render_svg_sizes_rgba(SVG_PATH, unique_sizes)

    # 显式使用 9 档原生矢量光栅化帧生成 app.ico（避免 Pillow 对最大图做二次缩放）
    frames = [rendered[w] for w, _ in ICO_SIZES]
    frames[0].save(ICO_PATH, format="ICO", append_images=frames[1:], sizes=ICO_SIZES)

    out_paths = [ICO_PATH]
    for sz, fname in PNG_EXPORTS:
        p = WEB_DIR / fname
        rendered[sz].save(p, format="PNG")
        out_paths.append(p)

    print("已原生矢量生成全套图标:")
    for p in out_paths:
        print(f"  {p}")


if __name__ == "__main__":
    main()
