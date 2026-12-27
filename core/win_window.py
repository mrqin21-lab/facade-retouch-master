# -*- coding: utf-8 -*-
"""
Windows 原生窗口状态记忆与高清图标注入模块（零第三方依赖，基于 ctypes）。
- 启用 Per-Monitor V2 DPI 感知，避免高分屏（125%/150%）窗口尺寸漂移；
- 按类名前缀 + 标题关键字定位 Edge/Chrome `--app` 应用窗口句柄；
- 从本地多尺寸 app.ico 加载系统真实 DPI 尺寸图标并注入 WM_SETICON，根治任务栏发糊；
- 使用 GetWindowPlacement / SetWindowPlacement 精确读写最大化状态、普通尺寸位置与还原矩形，
  并内置显示器工作区越界校验与最小化关闭防呆。
非 Windows 平台所有接口安全降级为 no-op。
"""

from __future__ import annotations

import platform
from pathlib import Path
from typing import Optional, Tuple

IS_WINDOWS = platform.system() == "Windows"

if IS_WINDOWS:
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _ALLOWED_BROWSER_EXES = {"msedge.exe", "chrome.exe", "brave.exe"}

    # 窗口显示状态常量
    SW_SHOWNORMAL = 1
    SW_SHOWMINIMIZED = 2
    SW_SHOWMAXIMIZED = 3

    # 图标相关常量
    IMAGE_ICON = 1
    LR_LOADFROMFILE = 0x0010
    WM_GETICON = 0x007F
    WM_SETICON = 0x0080
    ICON_SMALL = 0
    ICON_BIG = 1
    ICON_SMALL2 = 2
    SM_CXICON = 11
    SM_CYICON = 12
    SM_CXSMICON = 49
    SM_CYSMICON = 50

    # SetWindowPos 标志
    SWP_NOZORDER = 0x0004
    SWP_NOACTIVATE = 0x0010

    # MonitorFromRect 标志
    MONITOR_DEFAULTTONEAREST = 0x00000002

    # Per-Monitor V2 DPI Awareness Context
    DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)

    class POINT(ctypes.Structure):
        _fields_ = [("x", wintypes.LONG), ("y", wintypes.LONG)]

    class RECT(ctypes.Structure):
        _fields_ = [
            ("left", wintypes.LONG),
            ("top", wintypes.LONG),
            ("right", wintypes.LONG),
            ("bottom", wintypes.LONG),
        ]

    class WINDOWPLACEMENT(ctypes.Structure):
        _fields_ = [
            ("length", wintypes.UINT),
            ("flags", wintypes.UINT),
            ("showCmd", wintypes.UINT),
            ("ptMinPosition", POINT),
            ("ptMaxPosition", POINT),
            ("rcNormalPosition", RECT),
        ]

    class MONITORINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", RECT),
            ("rcWork", RECT),
            ("dwFlags", wintypes.DWORD),
        ]

    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.EnumWindows.argtypes = [WNDENUMPROC, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.IsWindow.argtypes = [wintypes.HWND]
    user32.IsWindow.restype = wintypes.BOOL
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.restype = wintypes.BOOL
    user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetClassNameW.restype = ctypes.c_int
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.restype = ctypes.c_int
    user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(RECT)]
    user32.GetWindowRect.restype = wintypes.BOOL
    user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    user32.GetWindowPlacement.restype = wintypes.BOOL
    user32.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WINDOWPLACEMENT)]
    user32.SetWindowPlacement.restype = wintypes.BOOL
    user32.SetWindowPos.argtypes = [
        wintypes.HWND,
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SetWindowPos.restype = wintypes.BOOL
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.ShowWindow.restype = wintypes.BOOL
    user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    user32.GetSystemMetrics.restype = ctypes.c_int
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.DestroyIcon.argtypes = [wintypes.HICON]
    user32.DestroyIcon.restype = wintypes.BOOL
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = wintypes.LPARAM
    user32.MonitorFromRect.argtypes = [ctypes.POINTER(RECT), wintypes.DWORD]
    user32.MonitorFromRect.restype = wintypes.HMONITOR
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MONITORINFO)]
    user32.GetMonitorInfoW.restype = wintypes.BOOL
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL

    _dpi_initialized = False


def enable_dpi_awareness() -> None:
    """启用 Per-Monitor V2 DPI 感知（失败则回退传统 DPI 感知），确保坐标像素级准确。"""
    if not IS_WINDOWS:
        return
    global _dpi_initialized
    if _dpi_initialized:
        return
    _dpi_initialized = True
    try:
        fn = getattr(user32, "SetProcessDpiAwarenessContext", None)
        if fn is not None:
            fn.argtypes = [ctypes.c_void_p]
            fn.restype = wintypes.BOOL
            if fn(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2):
                return
    except Exception:
        pass
    try:
        fn = getattr(user32, "SetProcessDPIAware", None)
        if fn is not None:
            fn.restype = wintypes.BOOL
            fn()
    except Exception:
        pass


def is_valid_hwnd(hwnd: Optional[int]) -> bool:
    """判断窗口句柄是否仍然有效。"""
    if not IS_WINDOWS or not hwnd:
        return False
    return bool(user32.IsWindow(wintypes.HWND(hwnd)))


def _get_hwnd_process_info(hwnd) -> Tuple[int, str]:
    """获取窗口句柄所属进程的 (pid, 可执行文件完整路径)。"""
    if not IS_WINDOWS:
        return 0, ""
    pid = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return 0, ""
    exe_path = ""
    hproc = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if hproc:
        try:
            buf = ctypes.create_unicode_buffer(1024)
            sz = wintypes.DWORD(1024)
            if kernel32.QueryFullProcessImageNameW(hproc, 0, buf, ctypes.byref(sz)):
                exe_path = buf.value
        finally:
            kernel32.CloseHandle(hproc)
    return int(pid.value), exe_path


def snapshot_chrome_hwnds() -> set[int]:
    """在启动独立应用浏览器前记录当前已存在的 Chrome/Edge 可见窗口集合，避免误触旧窗口。"""
    result: set[int] = set()
    if not IS_WINDOWS:
        return result

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls_buf, 128)
        if cls_buf.value.startswith("Chrome_WidgetWin_"):
            val = int(ctypes.cast(hwnd, ctypes.c_void_p).value or 0)
            if val:
                result.add(val)
        return True

    user32.EnumWindows(WNDENUMPROC(_cb), 0)
    return result


def find_app_hwnd(
    port: int,
    title_keyword: str = "外墙精修大师",
    expected_exe: Optional[str] = None,
    expected_pid: Optional[int] = None,
    exclude_hwnds: Optional[set[int]] = None,
) -> Optional[int]:
    """
    查找 Edge/Chrome `--app` 启动的《外墙精修大师》顶层主窗口句柄。
    采用四重硬性过滤，彻底杜绝误匹配 Antigravity / VS Code / 酷家乐 / 普通浏览器标签页：
    1. 进程白名单：必须是 msedge.exe / chrome.exe / brave.exe（若指定 expected_exe 则路径精确匹配）；
    2. 窗口快照隔离：排除启动前已存在的旧窗口（exclude_hwnds）；
    3. 精确标题匹配：必须严格等于软件名或瞬态地址，且排除含浏览器后缀的普通标签页；
    4. 优先匹配本次启动的 expected_pid。
    """
    if not IS_WINDOWS:
        return None
    norm_expected_exe = str(Path(expected_exe).resolve()).lower() if expected_exe else ""
    excluded = exclude_hwnds or set()
    exact_titles = {
        title_keyword,
        f"127.0.0.1:{int(port)}",
        f"http://127.0.0.1:{int(port)}",
        f"http://127.0.0.1:{int(port)}/",
    }
    matches: list[tuple[int, int]] = []

    def _callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        hwnd_val = int(ctypes.cast(hwnd, ctypes.c_void_p).value or 0)
        if not hwnd_val or hwnd_val in excluded:
            return True

        cls_buf = ctypes.create_unicode_buffer(128)
        user32.GetClassNameW(hwnd, cls_buf, 128)
        if not cls_buf.value.startswith("Chrome_WidgetWin_"):
            return True

        title_len = user32.GetWindowTextLengthW(hwnd)
        if title_len <= 0:
            return True
        title_buf = ctypes.create_unicode_buffer(title_len + 1)
        user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
        title = title_buf.value.strip()
        # 严格排除普通浏览器标签页后缀，且必须精确匹配软件名或本端口地址
        if " - Microsoft" in title or " - Google" in title or " - Brave" in title:
            return True
        if title not in exact_titles:
            return True

        pid, exe_path = _get_hwnd_process_info(hwnd)
        if not exe_path:
            return True
        exe_name = Path(exe_path).name.lower()
        if exe_name not in _ALLOWED_BROWSER_EXES:
            return True
        if norm_expected_exe:
            try:
                norm_exe = str(Path(exe_path).resolve()).lower()
            except OSError:
                norm_exe = exe_path.lower()
            if norm_exe != norm_expected_exe:
                return True

        rc = RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rc)):
            return True
        w = rc.right - rc.left
        h = rc.bottom - rc.top
        if w < 200 or h < 150:
            return True

        # 优先级：expected_pid 命中 > 标题已加载为软件名 > 窗口面积
        score = 0
        if expected_pid and pid == int(expected_pid):
            score += 100_000_000
        if title == title_keyword:
            score += 10_000_000
        score += min(w * h, 9_000_000)
        matches.append((score, hwnd_val))
        return True

    user32.EnumWindows(WNDENUMPROC(_callback), 0)
    if not matches:
        return None
    matches.sort(key=lambda item: item[0], reverse=True)
    return matches[0][1] or None


def get_window_dpi_icon_sizes() -> Tuple[Tuple[int, int], Tuple[int, int]]:
    """获取当前系统 DPI 下的任务栏大图标与标题栏小图标尺寸。"""
    if not IS_WINDOWS:
        return (32, 32), (16, 16)
    cx_big = max(32, int(user32.GetSystemMetrics(SM_CXICON)))
    cy_big = max(32, int(user32.GetSystemMetrics(SM_CYICON)))
    cx_sm = max(16, int(user32.GetSystemMetrics(SM_CXSMICON)))
    cy_sm = max(16, int(user32.GetSystemMetrics(SM_CYSMICON)))
    return (cx_big, cy_big), (cx_sm, cy_sm)


class WindowIconInjector:
    """从本地 app.ico 加载系统原生大/小图标句柄，并注入到应用窗口。"""

    def __init__(self, ico_path: Path) -> None:
        self.ico_path = Path(ico_path)
        self.hicon_big: Optional[int] = None
        self.hicon_small: Optional[int] = None
        if IS_WINDOWS and self.ico_path.is_file():
            self._load()

    def _load(self) -> None:
        (cx_big, cy_big), (cx_sm, cy_sm) = get_window_dpi_icon_sizes()
        path_str = str(self.ico_path)
        # 按系统真实 DPI 尺寸分别从多尺寸 ico 中加载最佳帧
        h_big = user32.LoadImageW(None, path_str, IMAGE_ICON, cx_big, cy_big, LR_LOADFROMFILE)
        h_sm = user32.LoadImageW(None, path_str, IMAGE_ICON, cx_sm, cy_sm, LR_LOADFROMFILE)
        self.hicon_big = int(h_big) if h_big else None
        self.hicon_small = int(h_sm) if h_sm else None

    @property
    def ready(self) -> bool:
        return bool(self.hicon_big or self.hicon_small)

    def apply(self, hwnd: int) -> bool:
        """
        强制向目标窗口注入 ICON_BIG（任务栏/Alt+Tab）与 ICON_SMALL（标题栏）。
        注意：Win32 WM_SETICON 仅接受 ICON_SMALL(0) 与 ICON_BIG(1)；
        ICON_SMALL2(2) 仅用于 WM_GETICON 读取，若误传给 WM_SETICON 会把 ICON_BIG 覆盖为小图标。
        """
        if not IS_WINDOWS or not is_valid_hwnd(hwnd) or not self.ready:
            return False
        hw = wintypes.HWND(hwnd)
        if self.hicon_big:
            user32.SendMessageW(hw, WM_SETICON, ICON_BIG, self.hicon_big)
        if self.hicon_small:
            user32.SendMessageW(hw, WM_SETICON, ICON_SMALL, self.hicon_small)
        return True

    def ensure_applied(self, hwnd: int) -> bool:
        """检测窗口图标是否被浏览器覆盖，若被覆盖则自动重新注入。"""
        if not IS_WINDOWS or not is_valid_hwnd(hwnd) or not self.ready:
            return False
        hw = wintypes.HWND(hwnd)
        need_reapply = False
        if self.hicon_big:
            cur_big = int(user32.SendMessageW(hw, WM_GETICON, ICON_BIG, 0))
            if cur_big != self.hicon_big:
                need_reapply = True
        if not need_reapply and self.hicon_small:
            cur_sm = int(user32.SendMessageW(hw, WM_GETICON, ICON_SMALL, 0))
            if cur_sm != self.hicon_small:
                need_reapply = True
        if need_reapply:
            return self.apply(hwnd)
        return True

    def close(self) -> None:
        """释放已加载的 Win32 图标句柄。"""
        if not IS_WINDOWS:
            return
        if self.hicon_big:
            user32.DestroyIcon(wintypes.HICON(self.hicon_big))
            self.hicon_big = None
        if self.hicon_small:
            user32.DestroyIcon(wintypes.HICON(self.hicon_small))
            self.hicon_small = None


def clamp_rect_to_visible_monitor(x: int, y: int, w: int, h: int) -> Tuple[int, int, int, int]:
    """
    校验窗口矩形是否在当前可见显示器工作区内；
    若因拔掉副屏等原因跑出屏幕，则自动限幅宽高并居中到最近的显示器工作区。
    """
    w = max(640, int(w))
    h = max(480, int(h))
    x = int(x)
    y = int(y)
    if not IS_WINDOWS:
        return x, y, w, h

    rc = RECT(x, y, x + w, y + h)
    hmon = user32.MonitorFromRect(ctypes.byref(rc), MONITOR_DEFAULTTONEAREST)
    if not hmon:
        return x, y, w, h
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(MONITORINFO)
    if not user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
        return x, y, w, h

    work = mi.rcWork
    work_w = max(640, work.right - work.left)
    work_h = max(480, work.bottom - work.top)

    # 判断窗口标题栏及主体是否与工作区有足够重叠
    inter_l = max(x, work.left)
    inter_r = min(x + w, work.right)
    inter_t = max(y, work.top)
    inter_b = min(y + h, work.bottom)
    title_visible = (work.top - 16 <= y <= work.bottom - 60) and (inter_r - inter_l >= 160)
    body_visible = (inter_r - inter_l >= 160) and (inter_b - inter_t >= 120)

    if w > work_w or h > work_h:
        w = min(w, work_w)
        h = min(h, work_h)
    if not (title_visible and body_visible):
        x = work.left + (work_w - w) // 2
        y = work.top + (work_h - h) // 2
    return x, y, w, h


def _sanitize_normal_rect(raw) -> Optional[list[int]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    try:
        l, t, r, b = [int(v) for v in raw]
    except (TypeError, ValueError):
        return None
    if r - l < 640 or b - t < 480:
        return None
    return [l, t, r, b]


def read_window_state(hwnd: int, prev_state: Optional[dict] = None) -> Optional[dict]:
    """
    读取窗口当前真实状态（最大化 / 普通尺寸位置 / 还原矩形）。
    若窗口处于最小化状态，返回 None（避免覆盖上次正常的窗口记忆）。
    """
    if not IS_WINDOWS or not is_valid_hwnd(hwnd):
        return None
    wp = WINDOWPLACEMENT()
    wp.length = ctypes.sizeof(WINDOWPLACEMENT)
    if not user32.GetWindowPlacement(wintypes.HWND(hwnd), ctypes.byref(wp)):
        return None

    show_cmd = int(wp.showCmd)
    if show_cmd == SW_SHOWMINIMIZED:
        return None

    nr = wp.rcNormalPosition
    normal_rect = _sanitize_normal_rect([nr.left, nr.top, nr.right, nr.bottom])

    if show_cmd == SW_SHOWMAXIMIZED:
        out = {
            "maximized": True,
            "x": 0,
            "y": 0,
            "width": 1520,
            "height": 940,
            "normal_rect": normal_rect,
        }
        if isinstance(prev_state, dict):
            try:
                pw = int(prev_state.get("width", 0))
                ph = int(prev_state.get("height", 0))
                if pw >= 640 and ph >= 480:
                    out["x"] = int(prev_state.get("x", 0))
                    out["y"] = int(prev_state.get("y", 0))
                    out["width"] = pw
                    out["height"] = ph
            except (TypeError, ValueError):
                pass
        if out["width"] < 640 or out["height"] < 480 or (not isinstance(prev_state, dict)):
            if normal_rect is not None:
                l, t, r, b = normal_rect
                out["x"], out["y"], out["width"], out["height"] = l, t, r - l, b - t
        return out

    rc = RECT()
    if not user32.GetWindowRect(wintypes.HWND(hwnd), ctypes.byref(rc)):
        return None
    w = int(rc.right - rc.left)
    h = int(rc.bottom - rc.top)
    if w < 640 or h < 480:
        return None
    return {
        "maximized": False,
        "x": int(rc.left),
        "y": int(rc.top),
        "width": w,
        "height": h,
        "normal_rect": normal_rect or [int(rc.left), int(rc.top), int(rc.right), int(rc.bottom)],
    }


def apply_window_state(hwnd: int, state: Optional[dict]) -> bool:
    """将已保存的窗口状态精确应用到目标 Win32 窗口。"""
    if not IS_WINDOWS or not is_valid_hwnd(hwnd) or not isinstance(state, dict):
        return False

    hw = wintypes.HWND(hwnd)
    maximized = bool(state.get("maximized", False))
    normal_rect = _sanitize_normal_rect(state.get("normal_rect"))

    # 先准备经过越界校验的普通矩形（用于普通恢复或最大化点还原时的尺寸）
    base_rect = None
    if normal_rect is not None:
        l, t, r, b = normal_rect
        cx, cy, cw, ch = clamp_rect_to_visible_monitor(l, t, r - l, b - t)
        base_rect = (cx, cy, cw, ch)
    elif state.get("width") and state.get("height"):
        try:
            x = int(state.get("x", 80))
            y = int(state.get("y", 60))
            w = int(state.get("width", 1520))
            h = int(state.get("height", 940))
            base_rect = clamp_rect_to_visible_monitor(x, y, w, h)
        except (TypeError, ValueError):
            base_rect = None

    if maximized:
        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        if user32.GetWindowPlacement(hw, ctypes.byref(wp)):
            if base_rect is not None:
                cx, cy, cw, ch = base_rect
                wp.rcNormalPosition = RECT(cx, cy, cx + cw, cy + ch)
            wp.showCmd = SW_SHOWMAXIMIZED
            user32.SetWindowPlacement(hw, ctypes.byref(wp))
        user32.ShowWindow(hw, SW_SHOWMAXIMIZED)
        return True

    # 普通自定义尺寸/位置：先确保非最大化，再校准到精确矩形
    if base_rect is not None:
        cx, cy, cw, ch = base_rect
        wp = WINDOWPLACEMENT()
        wp.length = ctypes.sizeof(WINDOWPLACEMENT)
        if user32.GetWindowPlacement(hw, ctypes.byref(wp)):
            wp.rcNormalPosition = RECT(cx, cy, cx + cw, cy + ch)
            wp.showCmd = SW_SHOWNORMAL
            user32.SetWindowPlacement(hw, ctypes.byref(wp))
        # 同时使用 SetWindowPos 精确贴合用户记忆的外框矩形
        if state.get("width") and state.get("height"):
            try:
                sx, sy, sw, sh = clamp_rect_to_visible_monitor(
                    int(state.get("x", cx)),
                    int(state.get("y", cy)),
                    int(state.get("width", cw)),
                    int(state.get("height", ch)),
                )
                user32.SetWindowPos(hw, None, sx, sy, sw, sh, SWP_NOZORDER | SWP_NOACTIVATE)
            except (TypeError, ValueError):
                pass
        return True
    return False
