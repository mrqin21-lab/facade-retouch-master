# -*- coding: utf-8 -*-
"""
4K 画质提升与建筑清晰度精修引擎：
1. 优先调用本机 Upscayl Vulkan GPU 可执行文件（upscayl-bin.exe），
   使用 ASCII 临时路径中转以避免中文路径兼容问题；
2. 若未检测到 upscayl-bin.exe 或执行异常，自动优雅回退到高质量 LANCZOS 放大 + 多尺度微锐化；
3. 提供 Lab 亮度通道的温和局部微反差（建筑通透清晰度）与精细边缘微锐化。
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Optional, Tuple

import cv2
import numpy as np
from PIL import Image

# 可通过 config.json 覆盖的超分路径配置
_CONFIGURED_BIN = ""
_CONFIGURED_MODELS_DIR = ""


def _get_ascii_tmp_dir() -> str:
    """获取纯 ASCII 临时目录，避开 Vulkan 工具对非 ASCII 路径的兼容问题。"""
    cand = os.path.join(tempfile.gettempdir(), "waiqiang_jingxiu_tmp")
    if all(ord(c) < 128 for c in cand):
        return cand
    if platform.system() == "Windows":
        sys_drive = os.environ.get("SystemDrive", "C:") + "\\"
        return os.path.join(sys_drive, "Temp", "waiqiang_jingxiu_tmp")
    return "/tmp/waiqiang_jingxiu_tmp"


ASCII_TMP_DIR = _get_ascii_tmp_dir()

MODEL_MAP = {
    "4k_fidelity": "high-fidelity-4x",
    "4k_sharp": "ultrasharp-4x",
}

MODE_LABELS = {
    "none": "原尺寸",
    "4k_fidelity": "4K 高保真",
    "4k_sharp": "4K 极锐版",
}


def configure_upscaler(bin_path: str = "", models_dir: str = "") -> None:
    """由后端载入 config.json 时注入自定义 Upscayl 路径（留空则自动探测）。"""
    global _CONFIGURED_BIN, _CONFIGURED_MODELS_DIR
    _CONFIGURED_BIN = str(bin_path or "").strip()
    _CONFIGURED_MODELS_DIR = str(models_dir or "").strip()


def _resolve_upscayl_paths() -> Tuple[str, str]:
    """按配置覆盖与各操作系统常见安装位置自动探测 upscayl-bin 及 models 目录。"""
    bin_path = ""
    if _CONFIGURED_BIN and os.path.isfile(_CONFIGURED_BIN):
        bin_path = _CONFIGURED_BIN
    else:
        sys_name = platform.system()
        candidates = []
        if sys_name == "Windows":
            local_app = os.environ.get("LOCALAPPDATA", "")
            candidates.extend([
                r"C:\Program Files\Upscayl\resources\bin\upscayl-bin.exe",
                os.path.join(local_app, "Programs", "upscayl", "resources", "bin", "upscayl-bin.exe"),
                os.path.join(local_app, "Programs", "Upscayl", "resources", "bin", "upscayl-bin.exe"),
            ])
        elif sys_name == "Darwin":
            home_app = os.path.join(str(Path.home()), "Applications")
            candidates.extend([
                "/Applications/Upscayl.app/Contents/Resources/bin/upscayl-bin",
                "/Applications/Upscayl.app/Contents/Resources/resources/bin/upscayl-bin",
                os.path.join(home_app, "Upscayl.app/Contents/Resources/bin/upscayl-bin"),
                os.path.join(home_app, "Upscayl.app/Contents/Resources/resources/bin/upscayl-bin"),
            ])
        else:
            candidates.extend([
                "/opt/Upscayl/resources/bin/upscayl-bin",
                "/usr/local/bin/upscayl-bin",
            ])
        which_bin = shutil.which("upscayl-bin")
        if which_bin:
            candidates.append(which_bin)
        for c in candidates:
            if c and os.path.isfile(c):
                bin_path = c
                break

    models_dir = ""
    if _CONFIGURED_MODELS_DIR and os.path.isdir(_CONFIGURED_MODELS_DIR):
        models_dir = _CONFIGURED_MODELS_DIR
    elif bin_path:
        bin_parent = os.path.dirname(bin_path)
        for rel in (os.path.join("..", "models"), os.path.join("..", "resources", "models")):
            inferred = os.path.normpath(os.path.join(bin_parent, rel))
            if os.path.isdir(inferred):
                models_dir = inferred
                break

    return bin_path, models_dir


def get_upscaler_status() -> dict:
    """检查本机 GPU 超分引擎可用状态。"""
    bin_path, models_dir = _resolve_upscayl_paths()
    bin_ok = bool(bin_path and os.path.isfile(bin_path))
    models = {}
    for mode, name in MODEL_MAP.items():
        if models_dir:
            p_bin = os.path.join(models_dir, f"{name}.bin")
            p_param = os.path.join(models_dir, f"{name}.param")
            models[mode] = os.path.isfile(p_bin) and os.path.isfile(p_param)
        else:
            models[mode] = False
    return {
        "available": bin_ok and any(models.values()),
        "bin_path": bin_path if bin_ok else "",
        "models_dir": models_dir,
        "models": models,
    }


def compute_target_4k_size(
    src_w: int, src_h: int, ref_size: Optional[Tuple[int, int]] = None, max_long: int = 3840
) -> Tuple[int, int]:
    """
    计算 4K 目标分辨率：
    - 若已加载酷家乐原图，优先匹配酷家乐的宽和高（如果宽高比差异 < 8%），保证像素级 1:1 对应；
    - 否则按原图比例放大至最长边 max_long（不超过原图 2.5 倍或固定上限 3840）。
    """
    if ref_size is not None:
        rw, rh = ref_size
        src_ar = src_w / max(src_h, 1)
        ref_ar = rw / max(rh, 1)
        if abs(src_ar - ref_ar) / ref_ar < 0.08:
            # 保持与酷家乐原图完全一致的目标尺寸（最长边上限 3840）
            long_ref = max(rw, rh)
            if long_ref > max_long:
                scale = max_long / float(long_ref)
                return max(2, int(round(rw * scale))), max(2, int(round(rh * scale)))
            return rw, rh

    long_src = max(src_w, src_h)
    if long_src >= max_long:
        return src_w, src_h
    scale = min(max_long / float(long_src), 2.5)
    return max(2, int(round(src_w * scale))), max(2, int(round(src_h * scale)))


def _fallback_upscale(img_rgb: np.ndarray, target_w: int, target_h: int, sharp: bool = False) -> np.ndarray:
    """当未找到 GPU 超分引擎时的回退放大方案。"""
    up = cv2.resize(img_rgb, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
    strength = 0.45 if sharp else 0.25
    return enhance_clarity(up, clarity=0.12 if sharp else 0.06, sharpen=strength)


def upscale_to_4k(
    img_rgb: np.ndarray,
    mode: str = "4k_fidelity",
    ref_size: Optional[Tuple[int, int]] = None,
    tmp_dir: str = ASCII_TMP_DIR,
) -> Tuple[np.ndarray, dict]:
    """
    将输入的 RGB uint8 图片（如豆包 2K 渲染图）超分至 4K 目标尺寸。
    返回 (输出 RGB uint8 数组, 元信息字典)。
    """
    t0 = time.perf_counter()
    h, w = img_rgb.shape[:2]

    if mode == "none" or mode not in MODEL_MAP:
        return img_rgb.copy(), {
            "mode": "none",
            "label": MODE_LABELS["none"],
            "engine": "passthrough",
            "src_size": [w, h],
            "dst_size": [w, h],
            "elapsed_sec": round(time.perf_counter() - t0, 3),
        }

    target_w, target_h = compute_target_4k_size(w, h, ref_size=ref_size, max_long=3840)

    # 若原图已经足够大（例如本身就是 4K），仅轻度对齐目标尺寸而不强行 4x 超分浪费耗时
    if max(w, h) >= max(target_w, target_h) * 0.96:
        if (w, h) != (target_w, target_h):
            out = cv2.resize(img_rgb, (target_w, target_h), interpolation=cv2.INTER_LANCZOS4)
        else:
            out = img_rgb.copy()
        return out, {
            "mode": mode,
            "label": MODE_LABELS.get(mode, mode),
            "engine": "native_4k",
            "src_size": [w, h],
            "dst_size": [target_w, target_h],
            "elapsed_sec": round(time.perf_counter() - t0, 3),
        }

    model_name = MODEL_MAP[mode]
    bin_path, models_dir = _resolve_upscayl_paths()
    status = get_upscaler_status()
    if not status["available"] or not status["models"].get(mode, False):
        out = _fallback_upscale(img_rgb, target_w, target_h, sharp=(mode == "4k_sharp"))
        return out, {
            "mode": mode,
            "label": MODE_LABELS.get(mode, mode),
            "engine": "fallback_lanczos",
            "src_size": [w, h],
            "dst_size": [target_w, target_h],
            "elapsed_sec": round(time.perf_counter() - t0, 3),
        }

    os.makedirs(tmp_dir, exist_ok=True)
    job_id = uuid.uuid4().hex[:10]
    in_path = os.path.join(tmp_dir, f"in_{job_id}.png")
    out_path = os.path.join(tmp_dir, f"out_{job_id}.png")

    try:
        Image.fromarray(img_rgb).save(in_path, format="PNG")
        cmd = [
            bin_path,
            "-i", in_path,
            "-o", out_path,
            "-m", models_dir,
            "-n", model_name,
            "-s", "4",
            "-f", "png",
        ]
        # Windows 下隐藏命令行黑框
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        proc = subprocess.run(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=180,
            creationflags=creationflags,
        )
        if proc.returncode != 0 or not os.path.isfile(out_path):
            raise RuntimeError(f"upscayl-bin 失败 (rc={proc.returncode}): {proc.stderr[-500:]}")

        up_img = Image.open(out_path).convert("RGB")
        # 4x 超分后以高质量面积插值精准缩回目标 4K，既消除了过锐伪影，又大幅提升边缘锐度与纹理细腻度
        if up_img.size != (target_w, target_h):
            up_np = np.array(up_img)
            out_np = cv2.resize(up_np, (target_w, target_h), interpolation=cv2.INTER_AREA)
        else:
            out_np = np.array(up_img)

        return out_np, {
            "mode": mode,
            "label": MODE_LABELS.get(mode, mode),
            "engine": f"upscayl:{model_name}",
            "src_size": [w, h],
            "dst_size": [target_w, target_h],
            "elapsed_sec": round(time.perf_counter() - t0, 3),
        }
    finally:
        for p in (in_path, out_path):
            try:
                if os.path.isfile(p):
                    os.remove(p)
            except OSError:
                pass


def enhance_clarity(img_rgb: np.ndarray, clarity: float = 0.0, sharpen: float = 0.0) -> np.ndarray:
    """
    在 CIE Lab 亮度通道做温和建筑通透度（局部微反差）和精细微锐化。
    clarity: 建议范围 [0.0, 1.0]，消除豆包发闷发灰感，抑制强白边光晕；
    sharpen: 建议范围 [0.0, 1.0]，提升线条与真石漆颗粒锐度。
    """
    clarity = float(np.clip(clarity, 0.0, 1.0))
    sharpen = float(np.clip(sharpen, 0.0, 1.0))
    if clarity < 1e-4 and sharpen < 1e-4:
        return img_rgb

    h, w = img_rgb.shape[:2]
    scale = max(w, h) / 2048.0

    rgb_f = img_rgb.astype(np.float32) / 255.0
    lab = cv2.cvtColor(rgb_f, cv2.COLOR_RGB2Lab)
    L = lab[:, :, 0]

    if clarity > 1e-4:
        # 大半径局部反差，使用双边风格软限幅防止天空/建筑轮廓出现白边
        sigma_c = max(6.0, 14.0 * scale)
        L_blur = cv2.GaussianBlur(L, (0, 0), sigmaX=sigma_c, sigmaY=sigma_c, borderType=cv2.BORDER_REFLECT)
        diff = L - L_blur
        # 对大幅跃变边缘（如黑窗框-白墙）做 tanh 软限幅，只增强中低幅材质立体感与通透度
        diff_soft = 18.0 * np.tanh(diff / 18.0)
        # 在中间调权重最高，保护纯黑暗部和纯白高光不死黑/过曝
        mid_w = 1.0 - np.clip(np.abs(L - 52.0) / 55.0, 0.0, 0.72)
        L = L + (clarity * 0.55) * diff_soft * mid_w

    if sharpen > 1e-4:
        sigma_s = max(0.75, 1.05 * scale)
        L_fine = cv2.GaussianBlur(L, (0, 0), sigmaX=sigma_s, sigmaY=sigma_s, borderType=cv2.BORDER_REFLECT)
        detail = L - L_fine
        # 跳过极端噪点与强边，防止产生振铃白边
        detail_clamped = np.clip(detail, -10.0, 10.0)
        # 轻微阈值抑制纯平天空的噪点放大
        mag = np.abs(detail)
        gate = np.clip((mag - 0.35) / 1.0, 0.0, 1.0)
        L = L + (sharpen * 0.90) * detail_clamped * gate

    lab[:, :, 0] = np.clip(L, 0.0, 100.0)
    out_f = cv2.cvtColor(lab, cv2.COLOR_Lab2RGB)
    return np.clip(out_f * 255.0, 0, 255).astype(np.uint8)
