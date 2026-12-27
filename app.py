# -*- coding: utf-8 -*-
"""
《外墙精修大师》本地异步后端服务 V1.1（aiohttp）
- 新增 config.json 配置持久化：记住保存目录、输出格式(PNG/JPG)、自动 4K 开关、默认清晰度/微锐化
- 新增 /api/settings 与原生 Windows 文件夹选择弹窗 /api/choose_export_dir
- 支持局部手动微旋转 manual_angle
- 一键导出直写记忆目录（无需每次弹窗确认）
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import io
import json
import os
import platform
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np
from aiohttp import web
from PIL import Image

APP_ROOT = Path(__file__).resolve().parent
WEB_DIR = APP_ROOT / "web"
WORKSPACE_DIR = APP_ROOT / "workspace"
DEFAULT_EXPORTS_DIR = APP_ROOT / "exports"
CONFIG_PATH = APP_ROOT / "config.json"
BROWSER_PROFILE_DIR = WORKSPACE_DIR / "browser_profile"

sys.path.insert(0, str(APP_ROOT))
from core.aligner import (
    compute_global_alignment,
    rebase_patch_matrix,
    render_aligned_patch,
    solve_local_alignment_matrix,
)
from core.blender import compute_shape_bbox, compose_all_layers
from core.upscaler import configure_upscaler, enhance_clarity, get_upscaler_status, upscale_to_4k
from core.win_window import (
    WindowIconInjector,
    apply_window_state,
    clamp_rect_to_visible_monitor,
    enable_dpi_awareness,
    find_app_hwnd,
    is_valid_hwnd,
    read_window_state,
    snapshot_chrome_hwnds,
)

for d in (WORKSPACE_DIR, DEFAULT_EXPORTS_DIR, BROWSER_PROFILE_DIR):
    d.mkdir(parents=True, exist_ok=True)


DEFAULT_CONFIG = {
    "export_dir": str(DEFAULT_EXPORTS_DIR),
    "export_format": "png",
    "auto_4k": True,
    "default_upscale_mode": "4k_fidelity",
    "default_clarity": 0.35,
    "default_sharpen": 0.30,
    "upscayl_bin": "",
    "upscayl_models_dir": "",
    "window_state": None,
}


def _sanitize_window_state(raw) -> Optional[dict]:
    """校验并规范化窗口状态配置（最大化标记、位置尺寸及还原矩形）。"""
    if not isinstance(raw, dict):
        return None
    maximized = bool(raw.get("maximized", False))
    normal_rect = None
    raw_nr = raw.get("normal_rect")
    if isinstance(raw_nr, (list, tuple)) and len(raw_nr) == 4:
        try:
            l, t, r, b = [int(v) for v in raw_nr]
            if r - l >= 640 and b - t >= 480:
                normal_rect = [l, t, r, b]
        except (TypeError, ValueError):
            normal_rect = None

    try:
        w = int(raw.get("width", 1520))
        h = int(raw.get("height", 940))
        x = int(raw.get("x", 80))
        y = int(raw.get("y", 60))
    except (TypeError, ValueError):
        if normal_rect is None:
            return {"maximized": True, "x": 80, "y": 60, "width": 1520, "height": 940, "normal_rect": None} if maximized else None
        l, t, r, b = normal_rect
        x, y, w, h = l, t, r - l, b - t

    if w < 640 or h < 480:
        if normal_rect is not None:
            l, t, r, b = normal_rect
            x, y, w, h = l, t, r - l, b - t
        elif maximized:
            w, h = 1520, 940
        else:
            return None

    return {
        "maximized": maximized,
        "x": x,
        "y": y,
        "width": w,
        "height": h,
        "normal_rect": normal_rect,
    }


def load_config() -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.is_file():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in DEFAULT_CONFIG:
                    if k in raw:
                        cfg[k] = raw[k]
        except Exception:
            pass
    if cfg.get("export_format") not in ("png", "jpg"):
        cfg["export_format"] = "png"
    if cfg.get("default_upscale_mode") not in ("none", "4k_fidelity", "4k_sharp"):
        cfg["default_upscale_mode"] = "4k_fidelity"
    cfg["auto_4k"] = bool(cfg.get("auto_4k", True))
    cfg["default_clarity"] = float(np.clip(float(cfg.get("default_clarity", 0.35)), 0.0, 1.0))
    cfg["default_sharpen"] = float(np.clip(float(cfg.get("default_sharpen", 0.30)), 0.0, 1.0))
    cfg["upscayl_bin"] = str(cfg.get("upscayl_bin", "") or "").strip()
    cfg["upscayl_models_dir"] = str(cfg.get("upscayl_models_dir", "") or "").strip()
    cfg["window_state"] = _sanitize_window_state(cfg.get("window_state"))
    if not str(cfg.get("export_dir", "")).strip():
        cfg["export_dir"] = str(DEFAULT_EXPORTS_DIR)
    configure_upscaler(cfg["upscayl_bin"], cfg["upscayl_models_dir"])
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def find_free_port(preferred: int = 18688) -> int:
    for port in (preferred, 0):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(("127.0.0.1", port))
                return s.getsockname()[1]
            except OSError:
                continue
    return 18688


def _extract_client_stem(kjl_name: str, doubao_name: str) -> str:
    """从酷家乐原图文件名智能提取客户前缀（自动 URL 解码并剥离 -建筑-YYYYMMDD-HHMMSS 等后缀）。"""
    raw_name = urllib.parse.unquote(kjl_name or doubao_name or "外墙精修")
    stem = Path(raw_name).stem.strip()
    if kjl_name:
        stem = re.sub(r"(-建筑)?-\d{8}-\d{6}$", "", stem)
        stem = re.sub(r"_\d{8}_\d{6}$", "", stem)
        stem = stem.strip(" _-")
    stem = re.sub(r'[<>:"/\\|?*]+', "_", stem).strip()
    return stem or "外墙精修"


def _score_is_kjl(rgb: np.ndarray, filename: str) -> float:
    """评分判定一张图有多大可能是“酷家乐白底原图”（分越高越可能是酷家乐）。"""
    h, w = rgb.shape[:2]
    # 降采样快速统计边缘区与全图饱和度/白底占比
    scale = min(1.0, 480.0 / float(max(w, h, 1)))
    small = cv2.resize(rgb, (max(4, int(round(w * scale))), max(4, int(round(h * scale)))), interpolation=cv2.INTER_AREA)
    hsv = cv2.cvtColor(small, cv2.COLOR_RGB2HSV)
    sh, sw = hsv.shape[:2]

    # 边缘区（顶部 25% + 左右 12%）：酷家乐通常是纯白/浅灰棚拍底，豆包通常是蓝天和绿树
    edge_mask = np.zeros((sh, sw), dtype=bool)
    edge_mask[: max(1, int(sh * 0.25)), :] = True
    edge_mask[:, : max(1, int(sw * 0.12))] = True
    edge_mask[:, max(0, sw - int(sw * 0.12)):] = True

    S_edge = hsv[:, :, 1][edge_mask]
    V_edge = hsv[:, :, 2][edge_mask]
    white_edge_ratio = float(np.mean((S_edge < 22) & (V_edge > 215)))
    low_sat_all = float(np.mean(hsv[:, :, 1] < 28))

    score = white_edge_ratio * 2.5 + low_sat_all * 1.2
    if max(w, h) >= 3400:
        score += 0.35

    fn = (filename or "").lower()
    if "建筑" in fn:
        score += 1.2
    if "_wm_" in fn or "gemini" in fn or "chatgpt" in fn:
        score -= 1.5
    if re.fullmatch(r"\d{8}_\d{6}(_wm_\d+_\d+)?", Path(filename or "").stem):
        score -= 1.0
    return score


def _copy_image_to_clipboard(img_rgb: np.ndarray) -> None:
    """跨平台将 RGB uint8 图片写入系统剪贴板（微信里直接 Ctrl+V / Cmd+V 发送）。"""
    tmp_dir = Path(tempfile.gettempdir()) / "waiqiang_jingxiu_tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_png = tmp_dir / "clip_latest.png"
    Image.fromarray(img_rgb).save(str(tmp_png), format="PNG", compress_level=2)

    sys_name = platform.system()
    if sys_name == "Windows":
        p_esc = str(tmp_png).replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "Add-Type -AssemblyName System.Drawing; "
            f"$img = [System.Drawing.Image]::FromFile('{p_esc}'); "
            "$bmp = New-Object System.Drawing.Bitmap($img); "
            "$img.Dispose(); "
            "[System.Windows.Forms.Clipboard]::SetImage($bmp); "
            "$bmp.Dispose();"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode != 0:
            raise RuntimeError(f"剪贴板写入失败：{proc.stderr.strip()[:200]}")
    elif sys_name == "Darwin":
        p_esc = str(tmp_png).replace('"', '\\"')
        script = f'set the clipboard to (read (POSIX file "{p_esc}") as «class PNGf»)'
        proc = subprocess.run(
            ["osascript", "-e", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=30,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"macOS 剪贴板写入失败：{proc.stderr.strip()[:200]}")
    else:
        if shutil.which("wl-copy"):
            with open(tmp_png, "rb") as f:
                proc = subprocess.run(["wl-copy", "--type", "image/png"], stdin=f, timeout=30)
            if proc.returncode != 0:
                raise RuntimeError("Linux 剪贴板写入失败（wl-copy）")
        elif shutil.which("xclip"):
            proc = subprocess.run(
                ["xclip", "-selection", "clipboard", "-t", "image/png", "-i", str(tmp_png)],
                timeout=30,
            )
            if proc.returncode != 0:
                raise RuntimeError("Linux 剪贴板写入失败（xclip）")
        else:
            raise RuntimeError("当前 Linux 环境未安装 wl-copy 或 xclip，请使用「一键保存」导出图片")


_copy_image_to_windows_clipboard = _copy_image_to_clipboard


def decode_image_bytes(data: bytes) -> np.ndarray:
    img = Image.open(io.BytesIO(data)).convert("RGB")
    return np.array(img)


def encode_jpeg_bytes(img_rgb: np.ndarray, quality: int = 92) -> bytes:
    """使用 OpenCV libjpeg-turbo 快速编码预览 JPEG（比 Pillow 快 3~5 倍）。"""
    bgr = cv2.cvtColor(img_rgb, cv2.COLOR_RGB2BGR)
    ok, buf = cv2.imencode(".jpg", bgr, [int(cv2.IMWRITE_JPEG_QUALITY), int(quality)])
    if not ok:
        raise RuntimeError("JPEG 预览编码失败")
    return buf.tobytes()


class SessionState:
    """单用户桌面工作台内存状态（含对齐缓存与持久化配置）。"""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.executor = ThreadPoolExecutor(max_workers=2)
        self.config: dict = load_config()

        self.kjl_rgb: Optional[np.ndarray] = None
        self.kjl_name: str = ""
        self.doubao_raw_rgb: Optional[np.ndarray] = None
        self.doubao_name: str = ""

        self.upscale_mode: str = "none"
        self.upscale_cache: Dict[str, np.ndarray] = {}
        self.upscale_info: dict = {}

        self.global_align_cache: Dict[str, Tuple[np.ndarray, dict]] = {}
        self.kjl_aligned_cache: Dict[str, np.ndarray] = {}
        self.base_rgb: Optional[np.ndarray] = None

        # 默认开启通透清晰度与微锐化，消除豆包 2K 发闷感
        self.clarity: float = float(self.config.get("default_clarity", 0.35))
        self.sharpen: float = float(self.config.get("default_sharpen", 0.30))

        self.layers: List[dict] = []
        self.layer_seq: int = 0
        self.layer_matrices: Dict[str, Tuple[np.ndarray, Tuple[int, int, int, int]]] = {}
        # 按 align_id 记录历史对齐矩阵，确保切换模式或重新对齐后 Ctrl+Z 能精准还原原矩阵
        self.layer_matrix_store: Dict[str, Tuple[np.ndarray, Tuple[int, int, int, int], str]] = {}
        self.layer_patches: Dict[str, np.ndarray] = {}

        self.layers_composed_rgb: Optional[np.ndarray] = None
        self.composed_rgb: Optional[np.ndarray] = None
        self.composed_jpeg_cache: Tuple[int, bytes] = (-1, b"")
        self.raw_jpeg_cache: Tuple[int, bytes] = (-1, b"")
        self.version: int = 1
        self.base_version: int = 1

        self.exported_files: Dict[str, Path] = {}
        self.last_ping: float = time.time()
        self.browser_connected: bool = False
        self.bye_at: Optional[float] = None
        self.shutdown_event: Optional[asyncio.Event] = None
        self.app_hwnd: Optional[int] = None
        self.win_watcher_active: bool = False
        self.icon_injector: Optional[WindowIconInjector] = None

    def bump_version(self) -> int:
        self.version += 1
        return self.version

    def _get_current_H_global(self) -> Tuple[Optional[np.ndarray], dict]:
        if self.kjl_rgb is None or self.base_rgb is None:
            return None, {}
        cached = self.global_align_cache.get(self.upscale_mode)
        if cached is not None:
            return cached
        H_g, info = compute_global_alignment(self.kjl_rgb, self.base_rgb)
        self.global_align_cache[self.upscale_mode] = (H_g, info)
        return H_g, info

    def _get_layer_pivot_in_patch(
        self, layer: dict, work_box: Tuple[int, int, int, int]
    ) -> Optional[Tuple[float, float]]:
        """获取图层在 work_box 坐标系下的固定变换锚点。"""
        pg = layer.get("align_pivot_global")
        if isinstance(pg, (list, tuple)) and len(pg) == 2:
            return (float(pg[0]) - float(work_box[0]), float(pg[1]) - float(work_box[1]))
        bp = layer.get("bbox_in_patch")
        if isinstance(bp, (list, tuple)) and len(bp) == 4:
            return ((float(bp[0]) + float(bp[2])) * 0.5, (float(bp[1]) + float(bp[3])) * 0.5)
        return None

    def _recompute_composed_locked(self, layers_dirty: bool = True) -> None:
        if self.base_rgb is None:
            self.layers_composed_rgb = None
            self.composed_rgb = None
            self.composed_jpeg_cache = (-1, b"")
            return
        if layers_dirty or self.layers_composed_rgb is None:
            self.layers_composed_rgb = compose_all_layers(
                self.base_rgb,
                self.layers,
                self.layer_patches,
                clarity=0.0,
                sharpen=0.0,
            )
        if self.clarity > 1e-4 or self.sharpen > 1e-4:
            self.composed_rgb = enhance_clarity(
                self.layers_composed_rgb,
                clarity=self.clarity,
                sharpen=self.sharpen,
            )
        else:
            self.composed_rgb = self.layers_composed_rgb
        self.composed_jpeg_cache = (-1, b"")
        self.bump_version()

    def _align_single_layer_locked(self, layer: dict) -> None:
        if self.kjl_rgb is None or self.base_rgb is None:
            return
        H_g, _ = self._get_current_H_global()
        bh, bw = self.base_rgb.shape[:2]
        bbox = compute_shape_bbox(layer["shape"], bw, bh)
        align_mode = str(layer.get("align_mode", "ortho"))
        if align_mode not in ("ortho", "perspective"):
            align_mode = "ortho"
        H_patch, work_box, info = solve_local_alignment_matrix(
            self.kjl_rgb, self.base_rgb, H_g, bbox, align_mode=align_mode
        )
        dx = float(layer.get("manual_dx", 0.0))
        dy = float(layer.get("manual_dy", 0.0))
        sc = float(layer.get("manual_scale", 1.0))
        sc_x = float(layer.get("manual_scale_x", 1.0))
        sc_y = float(layer.get("manual_scale_y", 1.0))
        ang = float(layer.get("manual_angle", 0.0))
        bbox_in_patch = tuple(info["bbox_in_patch"])
        # 记录首次对齐时的全局稳定锚点，后续拖动选区框绝不改变缩放/旋转中心
        pivot_gx = work_box[0] + (float(bbox_in_patch[0]) + float(bbox_in_patch[2])) * 0.5
        pivot_gy = work_box[1] + (float(bbox_in_patch[1]) + float(bbox_in_patch[3])) * 0.5
        layer["align_pivot_global"] = [round(pivot_gx, 2), round(pivot_gy, 2)]
        pivot_in_patch = self._get_layer_pivot_in_patch(layer, work_box)
        kjl_patch = render_aligned_patch(
            self.kjl_rgb, H_patch, work_box, dx, dy, sc, ang,
            bbox_in_patch=bbox_in_patch,
            pivot_in_patch=pivot_in_patch,
            manual_scale_x=sc_x, manual_scale_y=sc_y,
        )

        lid = layer["id"]
        align_id = f"aln_{uuid.uuid4().hex[:10]}"
        self.layer_matrices[lid] = (H_patch, work_box)
        self.layer_matrix_store[align_id] = (H_patch.copy(), work_box, align_mode)
        if len(self.layer_matrix_store) > 200:
            oldest_key = next(iter(self.layer_matrix_store))
            self.layer_matrix_store.pop(oldest_key, None)
        self.layer_patches[lid] = kjl_patch
        layer["align_id"] = align_id
        layer["work_box"] = list(work_box)
        layer["bbox_in_patch"] = list(bbox_in_patch)
        layer["align_mode"] = align_mode
        layer["align"] = {
            "level": info["level"],
            "corr": info["corr"],
            "method": info["method"],
            "angle_deg": info.get("angle_deg", 0.0),
        }

    def _rescale_layers_locked(self, old_w: int, old_h: int, new_w: int, new_h: int) -> None:
        if old_w <= 0 or old_h <= 0 or (old_w == new_w and old_h == new_h):
            return
        sx = new_w / float(old_w)
        sy = new_h / float(old_h)
        s_avg = 0.5 * (sx + sy)
        for layer in self.layers:
            sh = layer["shape"]
            stype = sh.get("type", "rect")
            if stype == "rect":
                sh["x"] = round(float(sh["x"]) * sx, 2)
                sh["y"] = round(float(sh["y"]) * sy, 2)
                sh["w"] = round(float(sh["w"]) * sx, 2)
                sh["h"] = round(float(sh["h"]) * sy, 2)
            elif stype == "polygon":
                sh["points"] = [[round(float(p[0]) * sx, 2), round(float(p[1]) * sy, 2)] for p in sh.get("points", [])]
            elif stype == "brush":
                if "radius" in sh:
                    sh["radius"] = round(float(sh["radius"]) * s_avg, 2)
                for st in sh.get("strokes", []):
                    st["radius"] = round(float(st.get("radius", 20)) * s_avg, 2)
                    st["points"] = [[round(float(p[0]) * sx, 2), round(float(p[1]) * sy, 2)] for p in st.get("points", [])]
            layer["feather"] = round(float(layer.get("feather", 12)) * s_avg, 1)
            layer["manual_dx"] = round(float(layer.get("manual_dx", 0.0)) * sx, 2)
            layer["manual_dy"] = round(float(layer.get("manual_dy", 0.0)) * sy, 2)
            self._align_single_layer_locked(layer)

    def _get_kjl_aligned_locked(self) -> Optional[np.ndarray]:
        if self.kjl_rgb is None or self.base_rgb is None:
            return None
        cached = self.kjl_aligned_cache.get(self.upscale_mode)
        if cached is not None:
            return cached
        H_g, _ = self._get_current_H_global()
        bh, bw = self.base_rgb.shape[:2]
        warped = cv2.warpPerspective(
            self.kjl_rgb,
            H_g.astype(np.float64),
            (bw, bh),
            flags=cv2.INTER_LINEAR,
            borderMode=cv2.BORDER_CONSTANT,
        )
        self.kjl_aligned_cache[self.upscale_mode] = warped
        return warped

    def snapshot_status(self) -> dict:
        with self.lock:
            g_info = {}
            if self.upscale_mode in self.global_align_cache:
                g_info = self.global_align_cache[self.upscale_mode][1]
            return {
                "version": self.version,
                "base_version": self.base_version,
                "has_kjl": self.kjl_rgb is not None,
                "kjl_name": self.kjl_name,
                "kjl_size": [self.kjl_rgb.shape[1], self.kjl_rgb.shape[0]] if self.kjl_rgb is not None else None,
                "has_doubao": self.doubao_raw_rgb is not None,
                "doubao_name": self.doubao_name,
                "doubao_size": [self.doubao_raw_rgb.shape[1], self.doubao_raw_rgb.shape[0]] if self.doubao_raw_rgb is not None else None,
                "base_size": [self.base_rgb.shape[1], self.base_rgb.shape[0]] if self.base_rgb is not None else None,
                "upscale_mode": self.upscale_mode,
                "upscale_info": self.upscale_info,
                "global_align": g_info,
                "clarity": self.clarity,
                "sharpen": self.sharpen,
                "default_clarity": self.config["default_clarity"],
                "default_sharpen": self.config["default_sharpen"],
                "default_upscale_mode": self.config["default_upscale_mode"],
                "layers": copy.deepcopy(self.layers),
                "export_dir": self.config["export_dir"],
                "default_export_dir": str(DEFAULT_EXPORTS_DIR),
                "export_format": self.config["export_format"],
                "auto_4k": self.config["auto_4k"],
                "desktop_dir": str(Path.home() / "Desktop"),
                "kjl_root_dir": (
                    str(Path.home() / "Desktop" / "酷家乐效果图")
                    if (Path.home() / "Desktop" / "酷家乐效果图").is_dir()
                    else ""
                ),
                "platform": platform.system().lower(),
                "upscaler": get_upscaler_status(),
            }


STATE = SessionState()


async def run_blocking(fn, *args):
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(STATE.executor, fn, *args)


# ---------------- REST API 路由 ----------------

async def handle_index(request: web.Request) -> web.Response:
    html_path = WEB_DIR / "index.html"
    return web.Response(text=html_path.read_text(encoding="utf-8"), content_type="text/html", charset="utf-8")


async def handle_favicon(request: web.Request) -> web.Response:
    """直接返回根目录多尺寸 app.ico，供浏览器与桌面快捷窗口抓取清晰图标。"""
    ico_path = APP_ROOT / "app.ico"
    if not ico_path.is_file():
        return web.Response(status=404, text="favicon not found")
    return web.Response(
        body=ico_path.read_bytes(),
        content_type="image/x-icon",
        headers={"Cache-Control": "no-cache"},
    )


def _persist_window_state_if_changed(new_state: Optional[dict]) -> bool:
    """比较新旧窗口状态，有变化时更新内存并写入 config.json。"""
    clean = _sanitize_window_state(new_state)
    if clean is None:
        return False
    with STATE.lock:
        if STATE.config.get("window_state") == clean:
            return False
        STATE.config["window_state"] = clean
        save_config(STATE.config)
    return True


def _capture_native_window_state() -> None:
    """在 Windows 下即时读取一次当前窗口状态并落盘（用于关闭前防漏记）。"""
    if not STATE.win_watcher_active or not is_valid_hwnd(STATE.app_hwnd):
        return
    with STATE.lock:
        prev = STATE.config.get("window_state")
    cur = read_window_state(STATE.app_hwnd, prev_state=prev)
    if cur is not None:
        _persist_window_state_if_changed(cur)


async def handle_window_state(request: web.Request) -> web.Response:
    """供非 Windows 平台（如 macOS）前端上报窗口位置尺寸并持久化。"""
    if STATE.win_watcher_active:
        return web.json_response({"ok": True, "ignored": "native_watcher_active"})
    try:
        body = await request.json()
    except Exception:
        return web.json_response({"ok": False, "error": "invalid json"}, status=400)
    saved = _persist_window_state_if_changed(body)
    return web.json_response({"ok": True, "saved": saved})


async def handle_status(request: web.Request) -> web.Response:
    return web.json_response(STATE.snapshot_status())


async def handle_settings(request: web.Request) -> web.Response:
    """更新并持久化保存目录、输出格式、自动 4K 等设置。"""
    body = await request.json()
    with STATE.lock:
        if "export_dir" in body:
            raw_dir = str(body["export_dir"]).strip()
            if not raw_dir:
                return web.json_response({"ok": False, "error": "保存位置不能为空"}, status=400)
            p = Path(raw_dir)
            try:
                p.mkdir(parents=True, exist_ok=True)
            except Exception as e:
                return web.json_response({"ok": False, "error": f"无法创建该文件夹：{e}"}, status=400)
            STATE.config["export_dir"] = str(p)
        if "export_format" in body:
            fmt = str(body["export_format"]).strip().lower()
            if fmt in ("png", "jpg"):
                STATE.config["export_format"] = fmt
        if "auto_4k" in body:
            STATE.config["auto_4k"] = bool(body["auto_4k"])
        if "default_upscale_mode" in body:
            um = str(body["default_upscale_mode"]).strip()
            if um in ("none", "4k_fidelity", "4k_sharp"):
                STATE.config["default_upscale_mode"] = um
        if "default_clarity" in body:
            STATE.config["default_clarity"] = float(np.clip(float(body["default_clarity"]), 0.0, 1.0))
        if "default_sharpen" in body:
            STATE.config["default_sharpen"] = float(np.clip(float(body["default_sharpen"]), 0.0, 1.0))
        save_config(STATE.config)
    return web.json_response({"ok": True, "state": STATE.snapshot_status()})


def _pick_folder_dialog(initial_dir: str) -> str:
    """跨平台弹出原生文件夹选择对话框。"""
    sys_name = platform.system()
    if sys_name == "Windows":
        init_escaped = initial_dir.replace("'", "''")
        ps_script = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
            "$f.Description = '选择外墙精修成品图的保存文件夹'; "
            f"if (Test-Path '{init_escaped}') {{ $f.SelectedPath = '{init_escaped}' }}; "
            "$f.ShowNewFolderButton = $true; "
            "$owner = New-Object System.Windows.Forms.Form; "
            "$owner.TopMost = $true; "
            "if ($f.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { Write-Output $f.SelectedPath }"
        )
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-STA", "-Command", ps_script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return (proc.stdout or "").strip()
    if sys_name == "Darwin":
        script = 'try\nPOSIX path of (choose folder with prompt "选择外墙精修成品图的保存文件夹")\non error\n""\nend try'
        proc = subprocess.run(
            ["osascript", "-e", script],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        return (proc.stdout or "").strip()
    if shutil.which("zenity"):
        proc = subprocess.run(
            ["zenity", "--file-selection", "--directory", "--title=选择成品图保存文件夹"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        return (proc.stdout or "").strip()
    if shutil.which("kdialog"):
        proc = subprocess.run(
            ["kdialog", "--getexistingdirectory", initial_dir or str(Path.home())],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
        )
        return (proc.stdout or "").strip()
    raise RuntimeError("当前系统未找到可用的文件夹选择对话框工具")


async def handle_choose_export_dir(request: web.Request) -> web.Response:
    with STATE.lock:
        init_dir = STATE.config.get("export_dir", str(DEFAULT_EXPORTS_DIR))
    try:
        chosen = await run_blocking(_pick_folder_dialog, init_dir)
    except Exception as e:
        return web.json_response({"ok": False, "error": f"无法打开文件夹选择窗口：{e}"}, status=500)

    if not chosen:
        return web.json_response({"ok": True, "cancelled": True, "state": STATE.snapshot_status()})

    p = Path(chosen)
    try:
        p.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        return web.json_response({"ok": False, "error": f"无法写入该文件夹：{e}"}, status=400)

    with STATE.lock:
        STATE.config["export_dir"] = str(p)
        save_config(STATE.config)
    return web.json_response({"ok": True, "cancelled": False, "export_dir": str(p), "state": STATE.snapshot_status()})


async def handle_upload(request: web.Request) -> web.Response:
    reader = await request.multipart()
    kind = ""
    filename = "image.png"
    data = b""
    while True:
        part = await reader.next()
        if part is None:
            break
        if part.name == "kind":
            kind = (await part.text()).strip().lower()
        elif part.name == "file":
            filename = urllib.parse.unquote(part.filename or "image.png")
            data = await part.read(decode=False)

    if kind not in ("kjl", "doubao") or not data:
        return web.json_response({"ok": False, "error": "缺少图片数据或类型参数"}, status=400)

    def process():
        rgb = decode_image_bytes(data)
        with STATE.lock:
            if kind == "kjl":
                STATE.kjl_rgb = rgb
                STATE.kjl_name = filename
                STATE.global_align_cache.clear()
                STATE.kjl_aligned_cache.clear()
                STATE.layer_matrices.clear()
                STATE.layer_patches.clear()
                if STATE.base_rgb is not None:
                    STATE._get_current_H_global()
                    for layer in STATE.layers:
                        STATE._align_single_layer_locked(layer)
                    STATE._recompute_composed_locked()
                else:
                    STATE.bump_version()
            else:
                STATE.doubao_raw_rgb = rgb
                STATE.doubao_name = filename
                STATE.upscale_cache = {"none": rgb}
                STATE.upscale_mode = "none"
                STATE.upscale_info = {
                    "mode": "none",
                    "label": "原尺寸",
                    "src_size": [rgb.shape[1], rgb.shape[0]],
                    "dst_size": [rgb.shape[1], rgb.shape[0]],
                }
                STATE.base_rgb = rgb
                STATE.base_version += 1
                STATE.layers_composed_rgb = None
                STATE.composed_jpeg_cache = (-1, b"")
                STATE.raw_jpeg_cache = (-1, b"")
                STATE.clarity = float(STATE.config.get("default_clarity", 0.35))
                STATE.sharpen = float(STATE.config.get("default_sharpen", 0.30))
                STATE.global_align_cache.clear()
                STATE.kjl_aligned_cache.clear()
                STATE.layers.clear()
                STATE.layer_matrices.clear()
                STATE.layer_patches.clear()
                if STATE.kjl_rgb is not None:
                    STATE._get_current_H_global()
                STATE._recompute_composed_locked(layers_dirty=True)
        return STATE.snapshot_status()

    try:
        st = await run_blocking(process)
        return web.json_response({"ok": True, "state": st})
    except Exception as e:
        return web.json_response({"ok": False, "error": f"图片解析失败：{e}"}, status=500)


async def handle_upload_smart(request: web.Request) -> web.Response:
    """智能拖入：支持一次拖入 1 或 2 张图，自动识别哪张是酷家乐白底原图、哪张是豆包渲染图。"""
    reader = await request.multipart()
    items = []
    while True:
        part = await reader.next()
        if part is None:
            break
        if part.name in ("files", "file"):
            fn = urllib.parse.unquote(part.filename or f"image_{len(items)+1}.png")
            data = await part.read(decode=False)
            if data:
                items.append((fn, data))
    if not items:
        return web.json_response({"ok": False, "error": "未收到图片文件"}, status=400)

    def process():
        decoded = [(fn, decode_image_bytes(d)) for fn, d in items[:2]]
        assigned = {}
        with STATE.lock:
            if len(decoded) == 2:
                (fn0, rgb0), (fn1, rgb1) = decoded
                s0 = _score_is_kjl(rgb0, fn0)
                s1 = _score_is_kjl(rgb1, fn1)
                if s0 >= s1:
                    kjl_fn, kjl_rgb, db_fn, db_rgb = fn0, rgb0, fn1, rgb1
                else:
                    kjl_fn, kjl_rgb, db_fn, db_rgb = fn1, rgb1, fn0, rgb0

                STATE.kjl_rgb = kjl_rgb
                STATE.kjl_name = kjl_fn
                STATE.doubao_raw_rgb = db_rgb
                STATE.doubao_name = db_fn
                STATE.upscale_cache = {"none": db_rgb}
                STATE.upscale_mode = "none"
                STATE.upscale_info = {
                    "mode": "none",
                    "label": "原尺寸",
                    "src_size": [db_rgb.shape[1], db_rgb.shape[0]],
                    "dst_size": [db_rgb.shape[1], db_rgb.shape[0]],
                }
                STATE.base_rgb = db_rgb
                STATE.base_version += 1
                STATE.layers_composed_rgb = None
                STATE.composed_jpeg_cache = (-1, b"")
                STATE.raw_jpeg_cache = (-1, b"")
                STATE.clarity = float(STATE.config.get("default_clarity", 0.35))
                STATE.sharpen = float(STATE.config.get("default_sharpen", 0.30))
                STATE.global_align_cache.clear()
                STATE.kjl_aligned_cache.clear()
                STATE.layers.clear()
                STATE.layer_matrices.clear()
                STATE.layer_patches.clear()
                STATE._get_current_H_global()
                STATE._recompute_composed_locked(layers_dirty=True)
                assigned = {"kjl": kjl_fn, "doubao": db_fn, "scores": [round(s0, 2), round(s1, 2)]}
            else:
                fn0, rgb0 = decoded[0]
                s0 = _score_is_kjl(rgb0, fn0)
                kind = "kjl" if s0 >= 0.8 else "doubao"
                if kind == "kjl":
                    STATE.kjl_rgb = rgb0
                    STATE.kjl_name = fn0
                    STATE.global_align_cache.clear()
                    STATE.kjl_aligned_cache.clear()
                    STATE.layer_matrices.clear()
                    STATE.layer_patches.clear()
                    if STATE.base_rgb is not None:
                        STATE._get_current_H_global()
                        for layer in STATE.layers:
                            STATE._align_single_layer_locked(layer)
                        STATE._recompute_composed_locked()
                    else:
                        STATE.bump_version()
                else:
                    STATE.doubao_raw_rgb = rgb0
                    STATE.doubao_name = fn0
                    STATE.upscale_cache = {"none": rgb0}
                    STATE.upscale_mode = "none"
                    STATE.upscale_info = {
                        "mode": "none",
                        "label": "原尺寸",
                        "src_size": [rgb0.shape[1], rgb0.shape[0]],
                        "dst_size": [rgb0.shape[1], rgb0.shape[0]],
                    }
                    STATE.base_rgb = rgb0
                    STATE.base_version += 1
                    STATE.layers_composed_rgb = None
                    STATE.composed_jpeg_cache = (-1, b"")
                    STATE.raw_jpeg_cache = (-1, b"")
                    STATE.clarity = float(STATE.config.get("default_clarity", 0.35))
                    STATE.sharpen = float(STATE.config.get("default_sharpen", 0.30))
                    STATE.global_align_cache.clear()
                    STATE.kjl_aligned_cache.clear()
                    STATE.layers.clear()
                    STATE.layer_matrices.clear()
                    STATE.layer_patches.clear()
                    if STATE.kjl_rgb is not None:
                        STATE._get_current_H_global()
                    STATE._recompute_composed_locked(layers_dirty=True)
                assigned = {kind: fn0, "score": round(s0, 2)}
        return STATE.snapshot_status(), assigned

    try:
        st, assigned = await run_blocking(process)
        return web.json_response({"ok": True, "state": st, "assigned": assigned})
    except Exception as e:
        return web.json_response({"ok": False, "error": f"智能导入失败：{e}"}, status=500)


async def handle_swap_images(request: web.Request) -> web.Response:
    """一键互换酷家乐原图与豆包渲染图。"""
    def process():
        with STATE.lock:
            if STATE.kjl_rgb is None or STATE.doubao_raw_rgb is None:
                raise ValueError("需要同时导入两张图才能互换")
            STATE.kjl_rgb, STATE.doubao_raw_rgb = STATE.doubao_raw_rgb, STATE.kjl_rgb
            STATE.kjl_name, STATE.doubao_name = STATE.doubao_name, STATE.kjl_name
            db = STATE.doubao_raw_rgb
            STATE.upscale_cache = {"none": db}
            STATE.upscale_mode = "none"
            STATE.upscale_info = {
                "mode": "none",
                "label": "原尺寸",
                "src_size": [db.shape[1], db.shape[0]],
                "dst_size": [db.shape[1], db.shape[0]],
            }
            STATE.base_rgb = db
            STATE.base_version += 1
            STATE.layers_composed_rgb = None
            STATE.composed_jpeg_cache = (-1, b"")
            STATE.raw_jpeg_cache = (-1, b"")
            STATE.global_align_cache.clear()
            STATE.kjl_aligned_cache.clear()
            STATE.layers.clear()
            STATE.layer_matrices.clear()
            STATE.layer_matrix_store.clear()
            STATE.layer_patches.clear()
            STATE._get_current_H_global()
            STATE._recompute_composed_locked(layers_dirty=True)
        return STATE.snapshot_status()

    try:
        st = await run_blocking(process)
        return web.json_response({"ok": True, "state": st})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=400)


async def handle_reset(request: web.Request) -> web.Response:
    """清空当前工作台开始新一单。"""
    with STATE.lock:
        STATE.kjl_rgb = None
        STATE.kjl_name = ""
        STATE.doubao_raw_rgb = None
        STATE.doubao_name = ""
        STATE.upscale_mode = "none"
        STATE.upscale_cache.clear()
        STATE.upscale_info = {}
        STATE.global_align_cache.clear()
        STATE.kjl_aligned_cache.clear()
        STATE.base_rgb = None
        STATE.clarity = float(STATE.config.get("default_clarity", 0.35))
        STATE.sharpen = float(STATE.config.get("default_sharpen", 0.30))
        STATE.layers.clear()
        STATE.layer_matrices.clear()
        STATE.layer_matrix_store.clear()
        STATE.layer_patches.clear()
        STATE.layers_composed_rgb = None
        STATE.composed_rgb = None
        STATE.composed_jpeg_cache = (-1, b"")
        STATE.raw_jpeg_cache = (-1, b"")
        STATE.base_version += 1
        STATE.bump_version()
    return web.json_response({"ok": True, "state": STATE.snapshot_status()})


async def handle_upscale(request: web.Request) -> web.Response:
    body = await request.json()
    mode = str(body.get("mode", "none")).strip()
    if mode not in ("none", "4k_fidelity", "4k_sharp"):
        return web.json_response({"ok": False, "error": "不支持的画质模式"}, status=400)

    def process():
        with STATE.lock:
            if STATE.doubao_raw_rgb is None:
                raise ValueError("请先导入豆包渲染图")
            raw = STATE.doubao_raw_rgb
            old_h, old_w = STATE.base_rgb.shape[:2] if STATE.base_rgb is not None else raw.shape[:2]
            ref_size = (STATE.kjl_rgb.shape[1], STATE.kjl_rgb.shape[0]) if STATE.kjl_rgb is not None else None
            cached_img = STATE.upscale_cache.get(mode)

        if cached_img is None:
            up_img, info = upscale_to_4k(raw, mode=mode, ref_size=ref_size)
        else:
            up_img = cached_img
            info = {
                "mode": mode,
                "label": {"none": "原尺寸", "4k_fidelity": "4K 高保真", "4k_sharp": "4K 极锐版"}[mode],
                "engine": "cache",
                "src_size": [raw.shape[1], raw.shape[0]],
                "dst_size": [up_img.shape[1], up_img.shape[0]],
                "elapsed_sec": 0.0,
            }

        with STATE.lock:
            STATE.upscale_cache[mode] = up_img
            STATE.upscale_mode = mode
            STATE.upscale_info = info
            STATE.base_rgb = up_img
            STATE.base_version += 1
            STATE.layers_composed_rgb = None
            STATE.composed_jpeg_cache = (-1, b"")
            STATE.raw_jpeg_cache = (-1, b"")
            new_h, new_w = up_img.shape[:2]
            if STATE.kjl_rgb is not None:
                STATE._get_current_H_global()
                if STATE.layers:
                    STATE._rescale_layers_locked(old_w, old_h, new_w, new_h)
            STATE._recompute_composed_locked(layers_dirty=True)
        return STATE.snapshot_status(), info

    try:
        st, info = await run_blocking(process)
        return web.json_response({"ok": True, "state": st, "info": info})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def handle_layers_add(request: web.Request) -> web.Response:
    body = await request.json()
    shape = body.get("shape")
    if not shape or "type" not in shape:
        return web.json_response({"ok": False, "error": "缺少有效选区"}, status=400)

    def process():
        with STATE.lock:
            if STATE.base_rgb is None or STATE.kjl_rgb is None:
                raise ValueError("请先同时导入酷家乐原图和豆包渲染图")
            STATE.layer_seq += 1
            lid = f"layer_{uuid.uuid4().hex[:8]}"
            stype = shape.get("type", "rect")
            prefix = {"rect": "修复区", "polygon": "多边形", "brush": "画笔区"}.get(stype, "修复区")
            name = str(body.get("name") or f"{prefix} {STATE.layer_seq}").strip()
            bh, bw = STATE.base_rgb.shape[:2]
            scale = max(0.75, min(2.2, max(bw, bh) / 2048.0))
            default_feather = round(float(body.get("feather", 6.0 * scale)), 1)

            layer = {
                "id": lid,
                "name": name,
                "shape": shape,
                "visible": True,
                "mode": str(body.get("mode", "relight")),
                "detail_gain": float(body.get("detail_gain", 1.05)),
                "grain_weight": float(body.get("grain_weight", 0.25)),
                "feather": default_feather,
                "opacity": float(body.get("opacity", 1.0)),
                "color_keep": float(body.get("color_keep", 0.85)),
                "manual_dx": float(body.get("manual_dx", 0.0)),
                "manual_dy": float(body.get("manual_dy", 0.0)),
                "manual_scale": float(body.get("manual_scale", 1.0)),
                "manual_scale_x": float(body.get("manual_scale_x", 1.0)),
                "manual_scale_y": float(body.get("manual_scale_y", 1.0)),
                "manual_angle": float(body.get("manual_angle", 0.0)),
                "align_mode": str(body.get("align_mode", "ortho")),
                "align_pivot_global": None,
                "bbox_in_patch": None,
                "work_box": None,
                "align": {"level": "精准", "corr": 0.0, "method": "", "angle_deg": 0.0},
            }
            STATE._align_single_layer_locked(layer)
            STATE.layers.append(layer)
            STATE._recompute_composed_locked(layers_dirty=True)
            return STATE.snapshot_status(), copy.deepcopy(layer)

    try:
        st, layer = await run_blocking(process)
        return web.json_response({"ok": True, "state": st, "layer": layer})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def handle_layers_update(request: web.Request) -> web.Response:
    body = await request.json()
    lid = body.get("id")
    if not lid:
        return web.json_response({"ok": False, "error": "缺少图层ID"}, status=400)

    def process():
        with STATE.lock:
            target = next((x for x in STATE.layers if x["id"] == lid), None)
            if target is None:
                raise ValueError("未找到指定修复区域")

            need_realign = False
            if "align_mode" in body:
                am = str(body["align_mode"])
                if am in ("ortho", "perspective") and am != target.get("align_mode", "ortho"):
                    target["align_mode"] = am
                    target["manual_dx"] = 0.0
                    target["manual_dy"] = 0.0
                    target["manual_scale"] = 1.0
                    target["manual_scale_x"] = 1.0
                    target["manual_scale_y"] = 1.0
                    target["manual_angle"] = 0.0
                    need_realign = True

            if need_realign:
                STATE._align_single_layer_locked(target)
                STATE._recompute_composed_locked(layers_dirty=True)
                return STATE.snapshot_status(), copy.deepcopy(target)

            need_re_render = False
            # 仅拖动虚线框改变选区大小/位置：平滑扩展/收缩 work_box 并平移既有对齐矩阵，绝不修改稳定锚点或扯变形里面的图
            if "shape" in body and isinstance(body["shape"], dict):
                new_shape = body["shape"]
                target["shape"] = new_shape
                if STATE.base_rgb is not None and STATE.kjl_rgb is not None and lid in STATE.layer_matrices:
                    bh, bw = STATE.base_rgb.shape[:2]
                    bx0, by0, bx1, by1 = compute_shape_bbox(new_shape, bw, bh)
                    old_H, old_wb = STATE.layer_matrices[lid]
                    pad = max(32, int(round(float(target.get("feather", 12.0)) * 2.5)))
                    nwx0 = max(0, min(old_wb[0], bx0 - pad))
                    nwy0 = max(0, min(old_wb[1], by0 - pad))
                    nwx1 = min(bw, max(old_wb[2], bx1 + pad))
                    nwy1 = min(bh, max(old_wb[3], by1 + pad))
                    new_wb = (nwx0, nwy0, nwx1, nwy1)
                    if new_wb != old_wb:
                        new_H = rebase_patch_matrix(old_H, old_wb, new_wb)
                        STATE.layer_matrices[lid] = (new_H, new_wb)
                        target["work_box"] = list(new_wb)
                    else:
                        new_wb = old_wb
                    target["bbox_in_patch"] = [bx0 - new_wb[0], by0 - new_wb[1], bx1 - new_wb[0], by1 - new_wb[1]]
                    need_re_render = True

            for k in ("name", "visible", "mode", "detail_gain", "grain_weight", "feather", "opacity", "color_keep"):
                if k in body:
                    if k in ("name", "mode"):
                        target[k] = str(body[k])
                    elif k == "visible":
                        target[k] = bool(body[k])
                    else:
                        target[k] = float(body[k])

            for k in ("manual_dx", "manual_dy", "manual_scale", "manual_scale_x", "manual_scale_y", "manual_angle"):
                if k in body:
                    nv = float(body[k])
                    default_v = 1.0 if "scale" in k else 0.0
                    if abs(nv - float(target.get(k, default_v))) > 1e-6:
                        target[k] = nv
                        need_re_render = True

            if need_re_render and STATE.kjl_rgb is not None and lid in STATE.layer_matrices:
                H_patch, work_box = STATE.layer_matrices[lid]
                bp = tuple(target["bbox_in_patch"]) if target.get("bbox_in_patch") else None
                pivot_in_patch = STATE._get_layer_pivot_in_patch(target, work_box)
                STATE.layer_patches[lid] = render_aligned_patch(
                    STATE.kjl_rgb,
                    H_patch,
                    work_box,
                    float(target.get("manual_dx", 0.0)),
                    float(target.get("manual_dy", 0.0)),
                    float(target.get("manual_scale", 1.0)),
                    float(target.get("manual_angle", 0.0)),
                    bbox_in_patch=bp,
                    pivot_in_patch=pivot_in_patch,
                    manual_scale_x=float(target.get("manual_scale_x", 1.0)),
                    manual_scale_y=float(target.get("manual_scale_y", 1.0)),
                )

            STATE._recompute_composed_locked(layers_dirty=True)
            return STATE.snapshot_status(), copy.deepcopy(target)

    try:
        st, layer = await run_blocking(process)
        return web.json_response({"ok": True, "state": st, "layer": layer})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def handle_layers_realign(request: web.Request) -> web.Response:
    body = await request.json()
    lid = body.get("id")
    if not lid:
        return web.json_response({"ok": False, "error": "缺少图层ID"}, status=400)

    def process():
        with STATE.lock:
            target = next((x for x in STATE.layers if x["id"] == lid), None)
            if target is None:
                raise ValueError("未找到指定修复区域")
            target["manual_dx"] = 0.0
            target["manual_dy"] = 0.0
            target["manual_scale"] = 1.0
            target["manual_scale_x"] = 1.0
            target["manual_scale_y"] = 1.0
            target["manual_angle"] = 0.0
            STATE._align_single_layer_locked(target)
            STATE._recompute_composed_locked(layers_dirty=True)
            return STATE.snapshot_status(), copy.deepcopy(target)

    try:
        st, layer = await run_blocking(process)
        return web.json_response({"ok": True, "state": st, "layer": layer})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def handle_layers_delete(request: web.Request) -> web.Response:
    body = await request.json()
    lid = body.get("id")

    def process():
        with STATE.lock:
            STATE.layers = [x for x in STATE.layers if x["id"] != lid]
            STATE.layer_matrices.pop(lid, None)
            STATE.layer_patches.pop(lid, None)
            STATE._recompute_composed_locked(layers_dirty=True)
            return STATE.snapshot_status()

    st = await run_blocking(process)
    return web.json_response({"ok": True, "state": st})


async def handle_layers_restore(request: web.Request) -> web.Response:
    body = await request.json()
    new_layers = body.get("layers", [])

    def process():
        with STATE.lock:
            if "clarity" in body:
                STATE.clarity = float(np.clip(float(body["clarity"]), 0.0, 1.0))
            if "sharpen" in body:
                STATE.sharpen = float(np.clip(float(body["sharpen"]), 0.0, 1.0))

            STATE.layers = copy.deepcopy(new_layers)
            alive = {x["id"] for x in STATE.layers}
            for old_id in list(STATE.layer_matrices.keys()):
                if old_id not in alive:
                    STATE.layer_matrices.pop(old_id, None)
                    STATE.layer_patches.pop(old_id, None)

            if STATE.kjl_rgb is not None and STATE.base_rgb is not None:
                bh, bw = STATE.base_rgb.shape[:2]
                for layer in STATE.layers:
                    lid = layer["id"]
                    snap_align_id = str(layer.get("align_id") or "")
                    stored = STATE.layer_matrix_store.get(snap_align_id) if snap_align_id else None

                    if stored is not None:
                        base_H, base_wb, _base_mode = stored
                        raw_wb = layer.get("work_box")
                        if isinstance(raw_wb, (list, tuple)) and len(raw_wb) == 4:
                            snap_wb = tuple(int(v) for v in raw_wb)
                            sx0, sy0, sx1, sy1 = snap_wb
                            if 0 <= sx0 < sx1 <= bw and 0 <= sy0 < sy1 <= bh:
                                H_patch = rebase_patch_matrix(base_H, base_wb, snap_wb) if snap_wb != base_wb else base_H.copy()
                                work_box = snap_wb
                                STATE.layer_matrices[lid] = (H_patch, work_box)
                            else:
                                STATE._align_single_layer_locked(layer)
                                continue
                        else:
                            H_patch, work_box = base_H.copy(), base_wb
                            STATE.layer_matrices[lid] = (H_patch, work_box)
                            layer["work_box"] = list(work_box)
                    elif lid not in STATE.layer_matrices:
                        STATE._align_single_layer_locked(layer)
                        continue
                    else:
                        cur_H, cur_wb = STATE.layer_matrices[lid]
                        raw_wb = layer.get("work_box")
                        if isinstance(raw_wb, (list, tuple)) and len(raw_wb) == 4:
                            snap_wb = tuple(int(v) for v in raw_wb)
                            sx0, sy0, sx1, sy1 = snap_wb
                            if 0 <= sx0 < sx1 <= bw and 0 <= sy0 < sy1 <= bh:
                                if snap_wb != cur_wb:
                                    rebased_H = rebase_patch_matrix(cur_H, cur_wb, snap_wb)
                                    STATE.layer_matrices[lid] = (rebased_H, snap_wb)
                                    H_patch, work_box = rebased_H, snap_wb
                                else:
                                    H_patch, work_box = cur_H, cur_wb
                            else:
                                STATE._align_single_layer_locked(layer)
                                continue
                        else:
                            H_patch, work_box = cur_H, cur_wb
                            layer["work_box"] = list(cur_wb)

                    bp = tuple(layer["bbox_in_patch"]) if layer.get("bbox_in_patch") else None
                    pivot_in_patch = STATE._get_layer_pivot_in_patch(layer, work_box)
                    STATE.layer_patches[lid] = render_aligned_patch(
                        STATE.kjl_rgb,
                        H_patch,
                        work_box,
                        float(layer.get("manual_dx", 0.0)),
                        float(layer.get("manual_dy", 0.0)),
                        float(layer.get("manual_scale", 1.0)),
                        float(layer.get("manual_angle", 0.0)),
                        bbox_in_patch=bp,
                        pivot_in_patch=pivot_in_patch,
                        manual_scale_x=float(layer.get("manual_scale_x", 1.0)),
                        manual_scale_y=float(layer.get("manual_scale_y", 1.0)),
                    )
            STATE._recompute_composed_locked(layers_dirty=True)
            return STATE.snapshot_status()

    st = await run_blocking(process)
    return web.json_response({"ok": True, "state": st})


async def handle_layer_patch(request: web.Request) -> web.Response:
    """
    返回指定图层按“自动对齐基准矩阵 H_patch”渲染的纯酷家乐局部原图（不含手动偏移），
    供前端在「✋ 半透明手动对齐」模式下 60fps 实时拖动、独立拉宽拉高预览。
    """
    lid = request.match_info.get("layer_id", "")

    def build():
        with STATE.lock:
            if STATE.kjl_rgb is None or lid not in STATE.layer_matrices:
                return None
            H_patch, work_box = STATE.layer_matrices[lid]
            patch = render_aligned_patch(STATE.kjl_rgb, H_patch, work_box, 0.0, 0.0, 1.0, 0.0)
            return encode_jpeg_bytes(patch, quality=92)

    data = await run_blocking(build)
    if data is None:
        return web.Response(status=404, text="patch not found")
    return web.Response(body=data, content_type="image/jpeg", headers={"Cache-Control": "no-store"})


async def handle_global_enhance(request: web.Request) -> web.Response:
    body = await request.json()

    def process():
        with STATE.lock:
            if "clarity" in body:
                STATE.clarity = float(np.clip(float(body["clarity"]), 0.0, 1.0))
            if "sharpen" in body:
                STATE.sharpen = float(np.clip(float(body["sharpen"]), 0.0, 1.0))
            # 复用已合成图层底图，不重算各图层 Lab 融合
            STATE._recompute_composed_locked(layers_dirty=False)
            return STATE.snapshot_status()

    st = await run_blocking(process)
    return web.json_response({"ok": True, "state": st})


async def handle_image(request: web.Request) -> web.Response:
    kind = request.match_info.get("kind", "composed")
    exclude = request.query.get("exclude", "").strip()

    if kind == "composed" and exclude:
        def build_excluded():
            with STATE.lock:
                if STATE.base_rgb is None:
                    return None
                filtered = [x for x in STATE.layers if x["id"] != exclude]
                img_ex = compose_all_layers(
                    STATE.base_rgb,
                    filtered,
                    STATE.layer_patches,
                    clarity=STATE.clarity,
                    sharpen=STATE.sharpen,
                )
            return encode_jpeg_bytes(img_ex, 92)

        data = await run_blocking(build_excluded)
        if data is None:
            return web.Response(status=404, text="image not loaded")
        return web.Response(
            body=data,
            content_type="image/jpeg",
            headers={"Cache-Control": "no-store"},
        )

    with STATE.lock:
        if kind == "composed":
            if STATE.composed_rgb is None:
                return web.Response(status=404, text="image not loaded")
            cur_ver = STATE.version
            if STATE.composed_jpeg_cache[0] == cur_ver and STATE.composed_jpeg_cache[1]:
                return web.Response(
                    body=STATE.composed_jpeg_cache[1],
                    content_type="image/jpeg",
                    headers={"Cache-Control": "no-store"},
                )
            img = STATE.composed_rgb
            cache_kind = "composed"
        elif kind == "raw":
            if STATE.doubao_raw_rgb is None:
                return web.Response(status=404, text="image not loaded")
            cur_ver = STATE.base_version
            if STATE.raw_jpeg_cache[0] == cur_ver and STATE.raw_jpeg_cache[1]:
                return web.Response(
                    body=STATE.raw_jpeg_cache[1],
                    content_type="image/jpeg",
                    headers={"Cache-Control": "no-store"},
                )
            img = STATE.doubao_raw_rgb
            cache_kind = "raw"
        elif kind == "base":
            img = STATE.base_rgb
            cur_ver = -1
            cache_kind = ""
        elif kind == "kjl":
            img = STATE.kjl_rgb
            cur_ver = -1
            cache_kind = ""
        elif kind == "kjl_aligned":
            img = STATE._get_kjl_aligned_locked()
            cur_ver = -1
            cache_kind = ""
        else:
            img = STATE.composed_rgb
            cur_ver = -1
            cache_kind = ""

    if img is None:
        return web.Response(status=404, text="image not loaded")

    data = await run_blocking(encode_jpeg_bytes, img, 92)
    if cache_kind == "composed":
        with STATE.lock:
            if STATE.version == cur_ver:
                STATE.composed_jpeg_cache = (cur_ver, data)
    elif cache_kind == "raw":
        with STATE.lock:
            if STATE.base_version == cur_ver:
                STATE.raw_jpeg_cache = (cur_ver, data)

    return web.Response(
        body=data,
        content_type="image/jpeg",
        headers={"Cache-Control": "no-store"},
    )


async def handle_copy_clipboard(request: web.Request) -> web.Response:
    """将当前高清成品直接写入系统剪贴板（微信里直接 Ctrl+V / Cmd+V）。"""
    def process():
        with STATE.lock:
            if STATE.composed_rgb is None:
                raise ValueError("当前没有可复制的图片")
            img = STATE.composed_rgb.copy()
        _copy_image_to_clipboard(img)
        return {"ok": True, "size": [img.shape[1], img.shape[0]]}

    try:
        res = await run_blocking(process)
        return web.json_response(res)
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def handle_export(request: web.Request) -> web.Response:
    try:
        body = await request.json()
    except Exception:
        body = {}

    def process():
        with STATE.lock:
            if STATE.composed_rgb is None:
                raise ValueError("当前没有可导出的图片")
            fmt = str(body.get("format") or STATE.config.get("export_format", "png")).lower()
            if fmt not in ("png", "jpg"):
                fmt = "png"
            export_dir = Path(str(body.get("export_dir") or STATE.config.get("export_dir", DEFAULT_EXPORTS_DIR)).strip())
            export_dir.mkdir(parents=True, exist_ok=True)

            # 同步记住本次使用目录与格式
            STATE.config["export_dir"] = str(export_dir)
            STATE.config["export_format"] = fmt
            save_config(STATE.config)

            img = STATE.composed_rgb
            stem = _extract_client_stem(STATE.kjl_name, STATE.doubao_name)
            w, h = img.shape[1], img.shape[0]
            mode_tag = {"none": "精修", "4k_fidelity": "4K精修", "4k_sharp": "4K极锐"}.get(STATE.upscale_mode, "精修")
            ts = time.strftime("%H%M%S")
            ext = "png" if fmt == "png" else "jpg"
            filename = f"{stem}_{mode_tag}_{ts}.{ext}"
            out_path = export_dir / filename

            if fmt == "png":
                Image.fromarray(img).save(str(out_path), format="PNG", compress_level=4)
            else:
                Image.fromarray(img).save(str(out_path), format="JPEG", quality=96, subsampling=0)

            token = uuid.uuid4().hex[:12]
            STATE.exported_files[token] = out_path
            size_mb = round(out_path.stat().st_size / (1024 * 1024), 2)
            return {
                "ok": True,
                "token": token,
                "filename": filename,
                "path": str(out_path),
                "export_dir": str(export_dir),
                "size": [w, h],
                "size_mb": size_mb,
                "download_url": f"/api/download/{token}",
            }

    try:
        res = await run_blocking(process)
        return web.json_response(res)
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def handle_download(request: web.Request) -> web.Response:
    token = request.match_info.get("token", "")
    path = STATE.exported_files.get(token)
    if path is None or not path.is_file():
        return web.Response(status=404, text="file not found")
    encoded_name = urllib.parse.quote(path.name)
    return web.FileResponse(
        path=path,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}"},
    )


async def handle_open_folder(request: web.Request) -> web.Response:
    body = await request.json()
    path_str = str(body.get("path", "")).strip()
    target = Path(path_str) if path_str else Path(STATE.config.get("export_dir", DEFAULT_EXPORTS_DIR))
    sys_name = platform.system()
    try:
        if sys_name == "Windows":
            if target.is_file():
                subprocess.Popen(["explorer", "/select,", str(target)])
            else:
                target.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(["explorer", str(target)])
        elif sys_name == "Darwin":
            if target.is_file():
                subprocess.Popen(["open", "-R", str(target)])
            else:
                target.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(["open", str(target)])
        else:
            if target.is_file():
                subprocess.Popen(["xdg-open", str(target.parent)])
            else:
                target.mkdir(parents=True, exist_ok=True)
                subprocess.Popen(["xdg-open", str(target)])
        return web.json_response({"ok": True})
    except Exception as e:
        return web.json_response({"ok": False, "error": str(e)}, status=500)


async def handle_ping(request: web.Request) -> web.Response:
    STATE.last_ping = time.time()
    STATE.browser_connected = True
    STATE.bye_at = None
    return web.json_response({"ok": True})


async def handle_bye(request: web.Request) -> web.Response:
    """前端窗口关闭或刷新时调用，顺带即时记录一次窗口状态并避免后台节流误杀。"""
    _capture_native_window_state()
    STATE.bye_at = time.time()
    return web.json_response({"ok": True})


def find_browser_exe() -> Optional[str]:
    sys_name = platform.system()
    if sys_name == "Windows":
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        for p in candidates:
            if os.path.isfile(p):
                return p
        return shutil.which("msedge") or shutil.which("chrome")
    if sys_name == "Darwin":
        home = str(Path.home())
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            os.path.join(home, "Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            os.path.join(home, "Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
            os.path.join(home, "Applications/Brave Browser.app/Contents/MacOS/Brave Browser"),
        ]
        for p in candidates:
            if os.path.isfile(p):
                return p
        return None
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        exe = shutil.which(name)
        if exe:
            return exe
    return None


def launch_app_window(url: str, window_state: Optional[dict] = None) -> Tuple[Optional[str], Optional[int]]:
    """启动独立应用窗口，返回 (浏览器可执行文件路径, 进程 PID)。"""
    exe = find_browser_exe()
    if not exe:
        import webbrowser
        webbrowser.open(url)
        return None, None
    cmd = [
        exe,
        f"--app={url}",
        f"--user-data-dir={BROWSER_PROFILE_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
    ]
    ws = _sanitize_window_state(window_state)
    if ws is None:
        cmd.append("--window-size=1520,940")
    elif ws.get("maximized"):
        cmd.append("--start-maximized")
    else:
        cx, cy, cw, ch = clamp_rect_to_visible_monitor(ws["x"], ws["y"], ws["width"], ws["height"])
        cmd.append(f"--window-position={cx},{cy}")
        cmd.append(f"--window-size={cw},{ch}")

    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0)
    proc = subprocess.Popen(cmd, creationflags=creationflags)
    return exe, int(proc.pid)


async def windows_window_watcher(
    app: web.Application,
    port: int,
    expected_exe: Optional[str] = None,
    expected_pid: Optional[int] = None,
    exclude_hwnds: Optional[set[int]] = None,
) -> None:
    """
    Windows 原生窗口守护任务：
    1. 按四重硬性过滤定位 Edge/Chrome `--app` 窗口句柄，立即校准记忆状态并注入高清 app.ico；
    2. 启动初期 0.8s / 2.0s / 4.0s 节点强制补刷 WM_SETICON，防止浏览器加载完成覆盖图标；
    3. 稳定运行期每秒同步一次窗口位置尺寸到 config.json，并守护图标不被重置。
    """
    if platform.system() != "Windows":
        return

    ico_path = APP_ROOT / "app.ico"
    injector = WindowIconInjector(ico_path)
    STATE.icon_injector = injector
    hwnd = None

    try:
        # 前 20 秒高频查找应用窗口句柄
        deadline = time.time() + 20.0
        while time.time() < deadline:
            hwnd = find_app_hwnd(
                port,
                title_keyword="外墙精修大师",
                expected_exe=expected_exe,
                expected_pid=expected_pid,
                exclude_hwnds=exclude_hwnds,
            )
            if hwnd:
                break
            await asyncio.sleep(0.15)

        if not hwnd:
            return

        STATE.app_hwnd = hwnd
        STATE.win_watcher_active = True

        with STATE.lock:
            saved_state = copy.deepcopy(STATE.config.get("window_state"))

        # 立即恢复已记忆的窗口状态（若无记录则不改动默认尺寸）并注入高清图标
        if saved_state is not None:
            apply_window_state(hwnd, saved_state)
        injector.apply(hwnd)

        # 启动前 4 秒内多次补刷图标（对抗 Edge 异步覆盖 favicon），同时实时记录窗口状态
        t_found = time.time()
        reapply_marks = [0.8, 2.0, 4.0]
        reapply_idx = 0
        last_state_poll = t_found
        while reapply_idx < len(reapply_marks):
            await asyncio.sleep(0.25)
            if not is_valid_hwnd(hwnd):
                return
            now = time.time()
            if now - t_found >= reapply_marks[reapply_idx]:
                injector.apply(hwnd)
                reapply_idx += 1
            if now - last_state_poll >= 0.5:
                last_state_poll = now
                with STATE.lock:
                    prev = STATE.config.get("window_state")
                cur = read_window_state(hwnd, prev_state=prev)
                if cur is not None:
                    _persist_window_state_if_changed(cur)

        # 稳定运行期间每秒记录窗口变化并守护图标
        while True:
            await asyncio.sleep(1.0)
            if not is_valid_hwnd(hwnd):
                return
            with STATE.lock:
                prev = STATE.config.get("window_state")
            cur = read_window_state(hwnd, prev_state=prev)
            if cur is not None:
                _persist_window_state_if_changed(cur)
            injector.ensure_applied(hwnd)
    except asyncio.CancelledError:
        _capture_native_window_state()
        raise
    finally:
        STATE.win_watcher_active = False
        STATE.app_hwnd = None
        if STATE.icon_injector is injector:
            STATE.icon_injector = None
        injector.close()


def _request_graceful_shutdown() -> None:
    """触发主事件循环优雅退出，并附带 3 秒守护线程兜底防止极端阻塞。"""
    def _force_exit_fallback():
        time.sleep(3.0)
        os._exit(0)

    threading.Thread(target=_force_exit_fallback, daemon=True).start()
    if STATE.shutdown_event is not None:
        STATE.shutdown_event.set()
    else:
        os._exit(0)


async def heartbeat_watcher(app: web.Application, auto_exit: bool) -> None:
    if not auto_exit:
        return
    start = time.time()
    while True:
        await asyncio.sleep(2)
        now = time.time()
        if STATE.bye_at is not None and (now - STATE.bye_at) >= 10.0:
            # 放宽至 10 秒，避免 F5 刷新较慢误杀后端
            _request_graceful_shutdown()
            return
        if STATE.browser_connected:
            # 兜底阈值放宽至 30 分钟，彻底避免 Edge 后台/省电模式节流误杀
            if now - STATE.last_ping > 1800:
                _request_graceful_shutdown()
                return
        elif now - start > 120:
            _request_graceful_shutdown()
            return


def create_app() -> web.Application:
    app = web.Application(client_max_size=120 * 1024 * 1024)
    app.router.add_get("/", handle_index)
    app.router.add_get("/favicon.ico", handle_favicon)
    app.router.add_static("/static", str(WEB_DIR), show_index=False)

    app.router.add_get("/api/status", handle_status)
    app.router.add_post("/api/window_state", handle_window_state)
    app.router.add_post("/api/settings", handle_settings)
    app.router.add_post("/api/choose_export_dir", handle_choose_export_dir)
    app.router.add_post("/api/upload", handle_upload)
    app.router.add_post("/api/upload_smart", handle_upload_smart)
    app.router.add_post("/api/swap_images", handle_swap_images)
    app.router.add_post("/api/reset", handle_reset)
    app.router.add_post("/api/copy_clipboard", handle_copy_clipboard)
    app.router.add_post("/api/upscale", handle_upscale)
    app.router.add_post("/api/layers/add", handle_layers_add)
    app.router.add_post("/api/layers/update", handle_layers_update)
    app.router.add_post("/api/layers/realign", handle_layers_realign)
    app.router.add_post("/api/layers/delete", handle_layers_delete)
    app.router.add_post("/api/layers/restore", handle_layers_restore)
    app.router.add_get("/api/layer_patch/{layer_id}", handle_layer_patch)
    app.router.add_post("/api/global_enhance", handle_global_enhance)
    app.router.add_get("/api/image/{kind}", handle_image)
    app.router.add_post("/api/export", handle_export)
    app.router.add_get("/api/download/{token}", handle_download)
    app.router.add_post("/api/open_folder", handle_open_folder)
    app.router.add_post("/api/ping", handle_ping)
    app.router.add_post("/api/bye", handle_bye)
    return app


def main():
    enable_dpi_awareness()
    parser = argparse.ArgumentParser(description="外墙精修大师本地服务")
    parser.add_argument("--port", type=int, default=0, help="监听端口，0 表示自动选择")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开桌面窗口（用于测试）")
    args = parser.parse_args()

    port = args.port if args.port > 0 else find_free_port(18688)
    url = f"http://127.0.0.1:{port}"
    app = create_app()

    async def on_startup(app_obj):
        app_obj["hb_task"] = asyncio.create_task(heartbeat_watcher(app_obj, auto_exit=not args.no_browser))
        if not args.no_browser:
            await asyncio.sleep(0.35)
            with STATE.lock:
                saved_ws = copy.deepcopy(STATE.config.get("window_state"))
            before_hwnds = snapshot_chrome_hwnds() if platform.system() == "Windows" else set()
            browser_exe, browser_pid = launch_app_window(url, window_state=saved_ws)
            if platform.system() == "Windows":
                app_obj["win_task"] = asyncio.create_task(
                    windows_window_watcher(
                        app_obj,
                        port,
                        expected_exe=browser_exe,
                        expected_pid=browser_pid,
                        exclude_hwnds=before_hwnds,
                    )
                )

    async def on_cleanup(app_obj):
        _capture_native_window_state()
        for key in ("win_task", "hb_task"):
            task = app_obj.get(key)
            if task:
                task.cancel()
        if STATE.icon_injector is not None:
            STATE.icon_injector.close()
            STATE.icon_injector = None
        STATE.executor.shutdown(wait=False)

    app.on_startup.append(on_startup)
    app.on_cleanup.append(on_cleanup)

    async def run_server():
        STATE.shutdown_event = asyncio.Event()
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        site = web.TCPSite(runner, host="127.0.0.1", port=port)
        await site.start()
        print(f"[外墙精修大师] 服务已启动: {url}", flush=True)
        try:
            await STATE.shutdown_event.wait()
        finally:
            await runner.cleanup()

    try:
        asyncio.run(run_server())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        log_path = WORKSPACE_DIR / "app.log"
        with open(log_path, "a", encoding="utf-8") as f:
            f.write(f"\n[{time.strftime('%Y-%m-%d %H:%M:%S')}] 未捕获异常:\n")
            f.write(traceback.format_exc())
        raise
