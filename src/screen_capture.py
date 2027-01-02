#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
screen_capture.py — 100% 纯只读跨平台游戏窗口抓屏与 16:9 内容盒归一化器

安全边界：
- 严格纯只读画面采集，零进程注入、零内存读取、零 Hook DLL、零模拟键鼠输入。
- Windows：优先通过 Win32 PrintWindow(PW_RENDERFULLCONTENT=2) 穿透遮挡抓取游戏客户区，
  异常或全黑时优雅回退至 PIL.ImageGrab.grab(bbox=...)。
- Linux：支持 X11 / Wayland 只读抓屏（import / scrot / PIL.ImageGrab），方便本地实机体验。
- 统一经 compute_game_content_box() 裁切为标准 16:9 游戏内容画面，适配 16:9 / 21:9 / 4:3 / 16:10
  以及带 Windows 窗口标题栏的截图粘贴。
"""

from __future__ import annotations

import base64
import ctypes
import io
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from typing import Optional

try:
    from PIL import Image, ImageGrab
except Exception:  # pragma: no cover
    Image = None  # type: ignore
    ImageGrab = None  # type: ignore

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

from hud_badges import compute_game_content_box
from visual_primitives import img_pixels

IS_WINDOWS = sys.platform == "win32"
if IS_WINDOWS:
    import ctypes.wintypes  # noqa: F401

GAME_TITLE_KEYWORDS = (
    "篮球少女",
    "飞跃巅峰",
    "hoop girls",
    "hoopgirls",
    "lqsn",
)

GAME_TITLE_PRIMARY_KEYWORDS = (
    "篮球少女",
    "飞跃巅峰",
    "hoop girls",
    "hoopgirls",
)

SKIP_WINDOW_KEYWORDS = (
    "hoopcoach",
    "lqsncoach",
    "launcher",
    "badgepill",
    "作战室",
    "实时军师",
    "星奈",
    "live_coach",
    "chrome",
    "edge",
    "firefox",
)

_XWIN_GEOM_RE = re.compile(r"\b(\d+)x(\d+)\+-?\d+\+-?\d+")
_LINUX_WID_CACHE: tuple[float, Optional[str]] = (0.0, None)
_LINUX_WID_CACHE_TTL_SEC = 4.0
_LINUX_X11_GRABBER_LOCK = threading.Lock()
_LINUX_X11_GRABBER = None


class _XWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("border_width", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong),
        ("c_class", ctypes.c_int),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int),
        ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("screen", ctypes.c_void_p),
    ]


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]


_X11_ERR_HANDLER_TYPE = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_X11_ERR_COUNT = 0


def _x11_nonfatal_error_handler(_display, _event) -> int:
    global _X11_ERR_COUNT
    _X11_ERR_COUNT += 1
    return 0


_X11_ERR_HANDLER_CB = _X11_ERR_HANDLER_TYPE(_x11_nonfatal_error_handler)
_X11_ERR_HANDLER_INSTALLED = False


class _LinuxX11Grabber:
    """Linux X11/XWayland 纯只读极速抓屏会话（复用 Display + XGetImage，比 fork import 快 ~10 倍）。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._x11 = None
        self._dpy = None
        self._unavailable = False

    def _ensure_ready(self) -> bool:
        global _X11_ERR_HANDLER_INSTALLED
        if self._unavailable or IS_WINDOWS or Image is None:
            return False
        if not os.environ.get("DISPLAY"):
            self._unavailable = True
            return False
        if self._x11 is None:
            try:
                x11 = None
                for lib_name in ("libX11.so.6", "libX11.so"):
                    try:
                        x11 = ctypes.CDLL(lib_name)
                        break
                    except OSError:
                        continue
                if x11 is None:
                    self._unavailable = True
                    return False
                if not all(hasattr(x11, fn) for fn in ("XOpenDisplay", "XGetWindowAttributes", "XGetImage", "XDestroyImage", "XCloseDisplay")):
                    self._unavailable = True
                    return False
                x11.XOpenDisplay.restype = ctypes.c_void_p
                x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
                x11.XGetWindowAttributes.restype = ctypes.c_int
                x11.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XWindowAttributes)]
                x11.XGetImage.restype = ctypes.POINTER(_XImage)
                x11.XGetImage.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_ulong,
                    ctypes.c_int,
                    ctypes.c_int,
                    ctypes.c_uint,
                    ctypes.c_uint,
                    ctypes.c_ulong,
                    ctypes.c_int,
                ]
                x11.XDestroyImage.restype = ctypes.c_int
                x11.XDestroyImage.argtypes = [ctypes.POINTER(_XImage)]
                x11.XCloseDisplay.restype = ctypes.c_int
                x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
                if hasattr(x11, "XSetErrorHandler"):
                    x11.XSetErrorHandler.restype = ctypes.c_void_p
                    x11.XSetErrorHandler.argtypes = [_X11_ERR_HANDLER_TYPE]
                    if not _X11_ERR_HANDLER_INSTALLED:
                        x11.XSetErrorHandler(_X11_ERR_HANDLER_CB)
                        _X11_ERR_HANDLER_INSTALLED = True
                self._x11 = x11
            except Exception:
                self._unavailable = True
                return False
        if not self._dpy:
            try:
                self._dpy = self._x11.XOpenDisplay(None)
                if not self._dpy:
                    return False
            except Exception:
                self._dpy = None
                return False
        return True

    def grab(self, wid_hex: str):
        if not wid_hex:
            return None
        try:
            wid = int(str(wid_hex).strip(), 16)
        except Exception:
            return None
        with self._lock:
            if not self._ensure_ready():
                return None
            x11 = self._x11
            dpy = self._dpy
            xim = None
            try:
                attr = _XWindowAttributes()
                if not x11.XGetWindowAttributes(dpy, wid, ctypes.byref(attr)):
                    return None
                # IsViewable == 2
                if attr.map_state != 2 or attr.width < 320 or attr.height < 180 or attr.depth not in (24, 32):
                    return None
                err_before = _X11_ERR_COUNT
                # ZPixmap == 2, AllPlanes == 0xFFFFFFFF
                xim = x11.XGetImage(dpy, wid, 0, 0, attr.width, attr.height, 0xFFFFFFFF, 2)
                if not xim or _X11_ERR_COUNT != err_before:
                    return None
                xi = xim.contents
                if not xi.data or xi.width < 320 or xi.height < 180 or xi.bytes_per_line <= 0:
                    return None
                raw_mode = "BGRX" if xi.bits_per_pixel == 32 else ("BGR" if xi.bits_per_pixel == 24 else None)
                if raw_mode is None:
                    return None
                raw = ctypes.string_at(xi.data, xi.bytes_per_line * xi.height)
                im = Image.frombuffer("RGB", (xi.width, xi.height), raw, "raw", raw_mode, xi.bytes_per_line, 1).copy()
                if _is_mostly_black(im):
                    return None
                return im
            except Exception:
                self._reset_display_locked()
                return None
            finally:
                if xim:
                    try:
                        x11.XDestroyImage(xim)
                    except Exception:
                        pass

    def _reset_display_locked(self) -> None:
        if self._dpy and self._x11 is not None:
            try:
                self._x11.XCloseDisplay(self._dpy)
            except Exception:
                pass
        self._dpy = None

    def close(self) -> None:
        with self._lock:
            self._reset_display_locked()


def _get_linux_x11_grabber() -> _LinuxX11Grabber:
    global _LINUX_X11_GRABBER
    with _LINUX_X11_GRABBER_LOCK:
        if _LINUX_X11_GRABBER is None:
            _LINUX_X11_GRABBER = _LinuxX11Grabber()
        return _LINUX_X11_GRABBER


def _is_mostly_black(img) -> bool:
    """快速抽样检测抓屏图像是否全黑（如部分 DX11/独占全屏下 PrintWindow 失效）。"""
    if img is None:
        return True
    small = img.convert("RGB").resize((24, 14))
    pxs = img_pixels(small)
    if not pxs:
        return True
    non_black = sum(1 for (r, g, b) in pxs if (r + g + b) > 18)
    return non_black < max(4, int(len(pxs) * 0.03))


def _strip_windows_titlebar_if_present(img):
    """
    若输入图是带 Windows 白色/深色窗口标题栏的整窗截图（例如 1922×1112 = 1920×1080 + 31px 顶栏 + 1px 边框），
    检测并剥离标题栏后再交给 16:9 内容盒归一化，确保坐标零偏移。
    """
    if img is None:
        return None
    w, h = img.size
    if w < 320 or h < 200:
        return img
    ratio = w / float(h)
    # 标准 16:9 是 1.7778；带 30~42px 标题栏的 16:9 窗口纵横比大约在 1.66 ~ 1.76
    if 1.64 <= ratio <= 1.765:
        expected_h = int(round(w * 9.0 / 16.0))
        extra_h = h - expected_h
        if 20 <= extra_h <= 64:
            # 检查顶部 20px 是否为均匀单色标题栏（Windows 浅色或深色标题栏）
            rgb = img.convert("RGB")
            px = rgb.load()
            samples_top = [px[int(w * f), 12] for f in (0.15, 0.35, 0.55, 0.75)]
            r_vals = [c[0] for c in samples_top]
            g_vals = [c[1] for c in samples_top]
            b_vals = [c[2] for c in samples_top]
            spread = (max(r_vals) - min(r_vals)) + (max(g_vals) - min(g_vals)) + (max(b_vals) - min(b_vals))
            if spread <= 35:
                # 向下寻找标题栏与游戏画面交界处
                ref_r = sum(r_vals) / len(r_vals)
                ref_g = sum(g_vals) / len(g_vals)
                ref_b = sum(b_vals) / len(b_vals)
                top_y = extra_h - 1
                for y in range(20, min(h - expected_h + 4, 68)):
                    diffs = 0
                    for fx in (0.25, 0.50, 0.75):
                        r, g, b = px[int(w * fx), y]
                        if abs(r - ref_r) + abs(g - ref_g) + abs(b - ref_b) > 35:
                            diffs += 1
                    if diffs >= 2:
                        top_y = y
                        break
                # 同步裁掉 1px 左右细边框（如 1922 -> 1920）
                margin_x = 1 if (w % 16 == 2 and w >= 1280) else 0
                crop_w = w - 2 * margin_x
                crop_h = min(h - top_y, int(round(crop_w * 9.0 / 16.0)))
                if crop_w >= 320 and crop_h >= 180 and top_y + crop_h <= h:
                    return img.crop((margin_x, top_y, margin_x + crop_w, top_y + crop_h))
    return img


def _is_black_margin_horizontal(rgb_img, margin_w: int) -> bool:
    """检查左右各 margin_w 像素带是否为纯黑边（而非宽屏全宽自适应游戏画面）。"""
    w, h = rgb_img.size
    mw = min(margin_w, w // 4)
    if mw < 4:
        return True
    px = rgb_img.load()
    step_y = max(1, h // 24)
    step_x = max(1, mw // 6)
    total = 0
    luma_sum = 0.0
    for y in range(0, h, step_y):
        for x in range(0, mw, step_x):
            r, g, b = px[x, y]
            luma_sum += (r + g + b) / 3.0
            total += 1
        for x in range(w - mw, w, step_x):
            r, g, b = px[x, y]
            luma_sum += (r + g + b) / 3.0
            total += 1
    return total > 0 and (luma_sum / total) < 22.0


def _is_black_margin_vertical(rgb_img, margin_h: int) -> bool:
    """检查上下各 margin_h 像素带是否为纯黑边。"""
    w, h = rgb_img.size
    mh = min(margin_h, h // 4)
    if mh < 4:
        return True
    px = rgb_img.load()
    step_x = max(1, w // 24)
    step_y = max(1, mh // 6)
    total = 0
    luma_sum = 0.0
    for x in range(0, w, step_x):
        for y in range(0, mh, step_y):
            r, g, b = px[x, y]
            luma_sum += (r + g + b) / 3.0
            total += 1
        for y in range(h - mh, h, step_y):
            r, g, b = px[x, y]
            luma_sum += (r + g + b) / 3.0
            total += 1
    return total > 0 and (luma_sum / total) < 22.0


def normalize_game_frame(img):
    """
    将任意分辨率/比例的游戏窗口图像归一化为有效游戏画面（RGB）。
    - 自动剥离 Windows 标题栏；
    - 对 21:9 / 4:3 / 16:10 截图：仅当超出 16:9 的边带确为纯黑边时裁切至 16:9，
      若游戏以无黑边宽屏自适应撑满全窗（如 2560×1372），则完整保留原画面不砍左右 UI。
    """
    if img is None:
        return None
    clean = _strip_windows_titlebar_if_present(img).convert("RGB")
    w, h = clean.size
    if w < 320 or h < 180:
        return clean
    cx, cy, cw, ch = compute_game_content_box((0, 0, w, h))
    if (cx, cy, cw, ch) != (0, 0, w, h) and cw >= 320 and ch >= 180:
        if cx > 0 and cy == 0:
            if _is_black_margin_horizontal(clean, cx):
                clean = clean.crop((cx, cy, cx + cw, cy + ch))
        elif cy > 0 and cx == 0:
            if _is_black_margin_vertical(clean, cy):
                clean = clean.crop((cx, cy, cx + cw, cy + ch))
        else:
            clean = clean.crop((cx, cy, cx + cw, cy + ch))
    return clean


def load_image_from_base64(data_str: str):
    """解码 data URL 或纯 base64 图片字节并归一化为 16:9 游戏画面。"""
    if Image is None:
        raise RuntimeError("当前环境缺少 Pillow，无法解析图片")
    raw = str(data_str or "").strip()
    if not raw:
        raise ValueError("图片数据为空")
    if "," in raw and raw.lower().startswith("data:image"):
        raw = raw.split(",", 1)[1]
    blob = base64.b64decode(raw)
    im = Image.open(io.BytesIO(blob))
    im.load()
    return normalize_game_frame(im)


_WIN_HWND_CACHE_LOCK = threading.Lock()
_WIN_HWND_CACHE_TTL_SEC = 3.0
_WIN_HWND_CACHE: dict[str, object] = {"hwnd": None, "ts": 0.0}


def _set_ctypes_sig(dll, fn_name: str, argtypes: list, restype) -> None:
    """安全配置 Win32 ctypes 函数签名（跳过单测 mock 方法，避免 64 位句柄按 32 位 c_int 转换溢出）。"""
    if dll is None:
        return
    fn = getattr(dll, fn_name, None)
    if fn is None:
        return
    # 仅对真实 ctypes 函数指针设置签名（普通 Python 函数/绑定方法在单测 mock 下跳过）
    cfunc_cls = getattr(ctypes, "_CFuncPtr", None)
    if cfunc_cls is not None and not isinstance(fn, cfunc_cls):
        return
    try:
        fn.argtypes = argtypes
        fn.restype = restype
    except Exception:
        pass


def _configure_win32_capture_apis(user32=None, gdi32=None) -> None:
    """统一为 64 位 Windows 抓屏相关 Win32 API 补全 64 位安全签名，防止 HDC/HBITMAP 句柄 OverflowError。"""
    if not IS_WINDOWS:
        return
    wt = getattr(ctypes, "wintypes", None)
    if wt is None:
        return
    hwnd_t = getattr(wt, "HWND", ctypes.c_void_p)
    hdc_t = getattr(wt, "HDC", ctypes.c_void_p)
    hbmp_t = getattr(wt, "HBITMAP", ctypes.c_void_p)
    hgdi_t = getattr(wt, "HGDIOBJ", ctypes.c_void_p)
    bool_t = getattr(wt, "BOOL", ctypes.c_int)
    uint_t = getattr(wt, "UINT", ctypes.c_uint)
    dword_t = getattr(wt, "DWORD", ctypes.c_ulong)
    lpwstr_t = getattr(wt, "LPWSTR", ctypes.c_wchar_p)
    rect_t = getattr(wt, "RECT", None)
    point_t = getattr(wt, "POINT", None)

    if user32 is not None:
        _set_ctypes_sig(user32, "IsWindow", [hwnd_t], bool_t)
        _set_ctypes_sig(user32, "IsWindowVisible", [hwnd_t], bool_t)
        _set_ctypes_sig(user32, "IsIconic", [hwnd_t], bool_t)
        _set_ctypes_sig(user32, "GetWindowThreadProcessId", [hwnd_t, ctypes.POINTER(dword_t)], dword_t)
        _set_ctypes_sig(user32, "GetWindowTextLengthW", [hwnd_t], ctypes.c_int)
        _set_ctypes_sig(user32, "GetWindowTextW", [hwnd_t, lpwstr_t, ctypes.c_int], ctypes.c_int)
        # 使用 c_void_p 接收 RECT/POINT 结构体指针，既保证 64 位句柄安全，又避免污染进程全局 user32 导致其他模块自定义结构报 ArgumentError
        _set_ctypes_sig(user32, "GetWindowRect", [hwnd_t, ctypes.c_void_p], bool_t)
        _set_ctypes_sig(user32, "GetClientRect", [hwnd_t, ctypes.c_void_p], bool_t)
        _set_ctypes_sig(user32, "ClientToScreen", [hwnd_t, ctypes.c_void_p], bool_t)
        _set_ctypes_sig(user32, "GetWindowDC", [hwnd_t], hdc_t)
        _set_ctypes_sig(user32, "ReleaseDC", [hwnd_t, hdc_t], ctypes.c_int)
        _set_ctypes_sig(user32, "PrintWindow", [hwnd_t, hdc_t, uint_t], bool_t)

    if gdi32 is not None:
        _set_ctypes_sig(gdi32, "CreateCompatibleDC", [hdc_t], hdc_t)
        _set_ctypes_sig(gdi32, "CreateCompatibleBitmap", [hdc_t, ctypes.c_int, ctypes.c_int], hbmp_t)
        _set_ctypes_sig(gdi32, "SelectObject", [hdc_t, hgdi_t], hgdi_t)
        _set_ctypes_sig(
            gdi32,
            "GetDIBits",
            [hdc_t, hbmp_t, uint_t, uint_t, ctypes.c_void_p, ctypes.c_void_p, uint_t],
            ctypes.c_int,
        )
        _set_ctypes_sig(gdi32, "DeleteObject", [hgdi_t], bool_t)
        _set_ctypes_sig(gdi32, "DeleteDC", [hdc_t], bool_t)


def invalidate_windows_hwnd_cache() -> None:
    """清空 Windows 游戏窗口 HWND 缓存（窗口重建/抓取失败时立即回退全系统枚举）。"""
    with _WIN_HWND_CACHE_LOCK:
        _WIN_HWND_CACHE["hwnd"] = None
        _WIN_HWND_CACHE["ts"] = 0.0


def _is_windows_hwnd_valid(hwnd: int, user32=None) -> bool:
    """校验缓存的 Windows HWND 是否仍存活、可见、未最小化且具备有效客户区尺寸。"""
    if not hwnd:
        return False
    try:
        u32 = user32 if user32 is not None else ctypes.windll.user32
        if hasattr(u32, "IsWindow") and not u32.IsWindow(hwnd):
            return False
        if not u32.IsWindowVisible(hwnd) or u32.IsIconic(hwnd):
            return False
        if hasattr(ctypes, "wintypes") and hasattr(ctypes.wintypes, "RECT") and hasattr(u32, "GetClientRect"):
            rect = ctypes.wintypes.RECT()
            if u32.GetClientRect(hwnd, ctypes.byref(rect)):
                area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
                if area < 640 * 360:
                    return False
        return True
    except Exception:
        return False


def _find_windows_game_hwnd(*, use_cache: bool = True, cache_ttl_sec: float = _WIN_HWND_CACHE_TTL_SEC) -> Optional[int]:
    """Windows 下查找《篮球少女》顶层可见游戏窗口句柄（带短 TTL 有效性缓存，失效回退纯只读 EnumWindows）。"""
    if not IS_WINDOWS:
        return None
    try:
        user32 = ctypes.windll.user32
        _configure_win32_capture_apis(user32=user32)
        now = time.monotonic()
        if use_cache and cache_ttl_sec > 0:
            with _WIN_HWND_CACHE_LOCK:
                cached_hwnd = _WIN_HWND_CACHE.get("hwnd")
                cached_ts = float(_WIN_HWND_CACHE.get("ts") or 0.0)
            if cached_hwnd and (now - cached_ts) < cache_ttl_sec:
                if _is_windows_hwnd_valid(int(cached_hwnd), user32=user32):
                    return int(cached_hwnd)
                invalidate_windows_hwnd_cache()

        own_pid = os.getpid()
        found: list[tuple[int, int, int]] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def _enum_cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) == own_pid:
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0 or length > 256:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            low = title.lower()
            # 排除自家控制台/角标/启动器/浏览器窗口
            if any(skip in low for skip in SKIP_WINDOW_KEYWORDS):
                return True
            if any(kw in low for kw in GAME_TITLE_KEYWORDS):
                rect = ctypes.wintypes.RECT()
                if user32.GetClientRect(hwnd, ctypes.byref(rect)):
                    area = max(0, rect.right - rect.left) * max(0, rect.bottom - rect.top)
                    if area >= 640 * 360:
                        prio = 2 if any(kw in low for kw in GAME_TITLE_PRIMARY_KEYWORDS) else 1
                        found.append((prio, area, int(hwnd)))
            return True

        user32.EnumWindows(_enum_cb, 0)
        if not found:
            invalidate_windows_hwnd_cache()
            return None
        found.sort(reverse=True)
        chosen = found[0][2]
        with _WIN_HWND_CACHE_LOCK:
            _WIN_HWND_CACHE["hwnd"] = chosen
            _WIN_HWND_CACHE["ts"] = time.monotonic()
        return chosen
    except Exception:
        return None


def _capture_windows_hwnd_printwindow(hwnd: int):
    """使用 Win32 PrintWindow(PW_RENDERFULLCONTENT=2) 抓取客户区图像（可穿透遮挡，64 位句柄安全）。"""
    if not IS_WINDOWS or Image is None or not hwnd:
        return None

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    _configure_win32_capture_apis(user32=user32, gdi32=gdi32)

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", ctypes.wintypes.DWORD),
            ("biWidth", ctypes.wintypes.LONG),
            ("biHeight", ctypes.wintypes.LONG),
            ("biPlanes", ctypes.wintypes.WORD),
            ("biBitCount", ctypes.wintypes.WORD),
            ("biCompression", ctypes.wintypes.DWORD),
            ("biSizeImage", ctypes.wintypes.DWORD),
            ("biXPelsPerMeter", ctypes.wintypes.LONG),
            ("biYPelsPerMeter", ctypes.wintypes.LONG),
            ("biClrUsed", ctypes.wintypes.DWORD),
            ("biClrImportant", ctypes.wintypes.DWORD),
        ]

    class BITMAPINFO(ctypes.Structure):
        _fields_ = [("bmiHeader", BITMAPINFOHEADER), ("bmiColors", ctypes.wintypes.DWORD * 3)]

    hwnd_dc = None
    mem_dc = None
    hbmp = None
    old_obj = None
    try:
        wrect = ctypes.wintypes.RECT()
        crect = ctypes.wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
            return None
        if not user32.GetClientRect(hwnd, ctypes.byref(crect)):
            return None
        win_w = wrect.right - wrect.left
        win_h = wrect.bottom - wrect.top
        cli_w = crect.right - crect.left
        cli_h = crect.bottom - crect.top
        if win_w < 320 or win_h < 200 or cli_w < 320 or cli_h < 180:
            return None

        pt = ctypes.wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        off_x = max(0, pt.x - wrect.left)
        off_y = max(0, pt.y - wrect.top)

        hwnd_dc = user32.GetWindowDC(hwnd)
        if not hwnd_dc:
            return None
        mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
        if not mem_dc:
            return None
        hbmp = gdi32.CreateCompatibleBitmap(hwnd_dc, win_w, win_h)
        if not hbmp:
            return None
        old_obj = gdi32.SelectObject(mem_dc, hbmp)
        # PW_RENDERFULLCONTENT = 2 (Windows 8.1+ DWM 完整内容，穿透遮挡窗口)
        ok = user32.PrintWindow(hwnd, mem_dc, 2)
        if not ok:
            ok = user32.PrintWindow(hwnd, mem_dc, 0)
        if not ok:
            return None

        bmi = BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = win_w
        bmi.bmiHeader.biHeight = -win_h  # top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        buf_size = win_w * win_h * 4
        buf = ctypes.create_string_buffer(buf_size)
        lines = gdi32.GetDIBits(mem_dc, hbmp, 0, win_h, buf, ctypes.byref(bmi), 0)
        if lines <= 0:
            return None
        full_img = Image.frombuffer("RGBA", (win_w, win_h), buf, "raw", "BGRA", 0, 1).convert("RGB")
        # 裁出精确客户区
        if off_x + cli_w <= win_w and off_y + cli_h <= win_h:
            cli_img = full_img.crop((off_x, off_y, off_x + cli_w, off_y + cli_h))
        else:
            cli_img = full_img
        if _is_mostly_black(cli_img):
            return None
        return cli_img
    except Exception:
        return None
    finally:
        if old_obj and mem_dc:
            try:
                gdi32.SelectObject(mem_dc, old_obj)
            except Exception:
                pass
        if hbmp:
            try:
                gdi32.DeleteObject(hbmp)
            except Exception:
                pass
        if mem_dc:
            try:
                gdi32.DeleteDC(mem_dc)
            except Exception:
                pass
        if hwnd_dc:
            try:
                user32.ReleaseDC(hwnd, hwnd_dc)
            except Exception:
                pass


def _capture_windows_hwnd_imagegrab(hwnd: int):
    """Windows 回退抓屏：按客户区屏幕坐标调用 PIL.ImageGrab.grab。"""
    if not IS_WINDOWS or ImageGrab is None or not hwnd:
        return None
    try:
        user32 = ctypes.windll.user32
        _configure_win32_capture_apis(user32=user32)
        crect = ctypes.wintypes.RECT()
        if not user32.GetClientRect(hwnd, ctypes.byref(crect)):
            return None
        pt = ctypes.wintypes.POINT(0, 0)
        user32.ClientToScreen(hwnd, ctypes.byref(pt))
        cli_w = crect.right - crect.left
        cli_h = crect.bottom - crect.top
        if cli_w < 320 or cli_h < 180:
            return None
        bbox = (pt.x, pt.y, pt.x + cli_w, pt.y + cli_h)
        try:
            img = ImageGrab.grab(bbox=bbox, all_screens=True)
        except TypeError:
            img = ImageGrab.grab(bbox=bbox)
        return None if _is_mostly_black(img) else img.convert("RGB")
    except Exception:
        return None


def _find_linux_game_window_id() -> Optional[str]:
    """Linux X11 下查找《篮球少女》游戏窗口 ID（纯只读查询 wmctrl/xwininfo，不触发任何输入）。"""
    if IS_WINDOWS:
        return None
    if shutil.which("wmctrl"):
        try:
            out = subprocess.check_output(
                ["wmctrl", "-l"],
                stderr=subprocess.DEVNULL,
                timeout=1.5,
                text=True,
            )
            wm_candidates: list[tuple[int, int, str]] = []
            for idx, line in enumerate(out.splitlines()):
                parts = line.split(None, 3)
                if len(parts) < 4:
                    continue
                wid, title = parts[0], parts[3].strip().lower()
                if any(skip in title for skip in SKIP_WINDOW_KEYWORDS):
                    continue
                if any(kw in title for kw in GAME_TITLE_KEYWORDS):
                    prio = 2 if any(kw in title for kw in GAME_TITLE_PRIMARY_KEYWORDS) else 1
                    wm_candidates.append((prio, idx, wid))
            if wm_candidates:
                wm_candidates.sort(reverse=True)
                return wm_candidates[0][2]
        except Exception:
            pass
    if shutil.which("xwininfo"):
        try:
            out = subprocess.check_output(
                ["xwininfo", "-root", "-tree"],
                stderr=subprocess.DEVNULL,
                timeout=1.5,
                text=True,
            )
            x_candidates: list[tuple[int, int, str]] = []
            for line in out.splitlines():
                low = line.lower()
                if any(skip in low for skip in SKIP_WINDOW_KEYWORDS):
                    continue
                if any(kw in low for kw in GAME_TITLE_KEYWORDS):
                    tok = line.strip().split(" ", 1)[0]
                    if not tok.startswith("0x"):
                        continue
                    area = 0
                    m = _XWIN_GEOM_RE.search(line)
                    if m:
                        w, h = int(m.group(1)), int(m.group(2))
                        if w < 320 or h < 180:
                            continue
                        area = w * h
                    prio = 2 if any(kw in low for kw in GAME_TITLE_PRIMARY_KEYWORDS) else 1
                    x_candidates.append((prio, area, tok))
            if x_candidates:
                x_candidates.sort(reverse=True)
                return x_candidates[0][2]
        except Exception:
            pass
    return None


def _capture_linux_game_window(*, x11_grabber: Optional[_LinuxX11Grabber] = None):
    """Linux X11/桌面只读抓屏：优先原生 libX11 XGetImage（~15-25ms），回退 ImageMagick import -window / PIL.ImageGrab。"""
    global _LINUX_WID_CACHE
    if IS_WINDOWS or Image is None:
        return None
    now = time.monotonic()
    cached_ts, cached_wid = _LINUX_WID_CACHE
    wid = cached_wid if (cached_wid and (now - cached_ts) < _LINUX_WID_CACHE_TTL_SEC) else None
    if not wid:
        wid = _find_linux_game_window_id()
        _LINUX_WID_CACHE = (now, wid)
    if wid:
        grabber = x11_grabber if x11_grabber is not None else _get_linux_x11_grabber()
        for attempt in range(2):
            im = grabber.grab(wid)
            if im is not None:
                return im
            if attempt == 0 and cached_wid == wid:
                wid = _find_linux_game_window_id()
                _LINUX_WID_CACHE = (time.monotonic(), wid)
                if not wid:
                    break
            else:
                break
    if wid and shutil.which("import"):
        for attempt in range(2):
            for fmt in ("bmp:-", "png:-"):
                try:
                    raw = subprocess.check_output(
                        ["import", "-window", wid, fmt],
                        stderr=subprocess.DEVNULL,
                        timeout=5.0,
                    )
                    if raw:
                        im = Image.open(io.BytesIO(raw))
                        im.load()
                        if not _is_mostly_black(im):
                            return im.convert("RGB")
                except Exception:
                    continue
            # 缓存窗口可能已重建或失效，清空后重查一次
            if attempt == 0 and cached_wid == wid:
                wid = _find_linux_game_window_id()
                _LINUX_WID_CACHE = (time.monotonic(), wid)
                if not wid:
                    break
            else:
                break
    if ImageGrab is not None:
        try:
            im = ImageGrab.grab()
            if im is not None and not _is_mostly_black(im):
                return im.convert("RGB")
        except Exception:
            pass
    return None


class WindowCaptureSession:
    """
    高频只读抓屏会话（用于 20+ FPS 实时跟拍，严守纯只读红线）：
    - Linux：复用独立 X11 Display + XGetImage（~15-25ms/帧）；
    - Windows：复用 GDI CompatibleDC / CompatibleBitmap / 像素缓冲，窗口尺寸变化时自动重建，
      避免高频抓拍时每帧反复 CreateCompatibleDC/Bitmap 造成 GDI 与 GC 抖动；
    - 异常或抓屏失败自动优雅回退到标准 capture_game_frame()。
    """

    def __init__(self, hwnd: Optional[int] = None) -> None:
        self._fixed_hwnd = hwnd
        self._x11_grabber: Optional[_LinuxX11Grabber] = None if IS_WINDOWS else _LinuxX11Grabber()
        self._win_hwnd: Optional[int] = None
        self._win_w: int = 0
        self._win_h: int = 0
        self._win_mem_dc = None
        self._win_hbmp = None
        self._win_old_obj = None
        self._win_buf = None
        self._win_bmi = None
        self._closed = False

    def __enter__(self) -> "WindowCaptureSession":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    def _release_win_gdi(self) -> None:
        if not IS_WINDOWS:
            return
        try:
            gdi32 = ctypes.windll.gdi32
        except Exception:
            return
        if self._win_old_obj and self._win_mem_dc:
            try:
                gdi32.SelectObject(self._win_mem_dc, self._win_old_obj)
            except Exception:
                pass
        if self._win_hbmp:
            try:
                gdi32.DeleteObject(self._win_hbmp)
            except Exception:
                pass
        if self._win_mem_dc:
            try:
                gdi32.DeleteDC(self._win_mem_dc)
            except Exception:
                pass
        self._win_old_obj = None
        self._win_hbmp = None
        self._win_mem_dc = None
        self._win_buf = None
        self._win_bmi = None
        self._win_w = 0
        self._win_h = 0
        self._win_hwnd = None

    def _capture_win_reused(self, hwnd: int):
        if not IS_WINDOWS or Image is None or not hwnd:
            return None
        user32 = ctypes.windll.user32
        gdi32 = ctypes.windll.gdi32
        _configure_win32_capture_apis(user32=user32, gdi32=gdi32)

        class _BITMAPINFOHEADER(ctypes.Structure):
            _fields_ = [
                ("biSize", ctypes.wintypes.DWORD),
                ("biWidth", ctypes.wintypes.LONG),
                ("biHeight", ctypes.wintypes.LONG),
                ("biPlanes", ctypes.wintypes.WORD),
                ("biBitCount", ctypes.wintypes.WORD),
                ("biCompression", ctypes.wintypes.DWORD),
                ("biSizeImage", ctypes.wintypes.DWORD),
                ("biXPelsPerMeter", ctypes.wintypes.LONG),
                ("biYPelsPerMeter", ctypes.wintypes.LONG),
                ("biClrUsed", ctypes.wintypes.DWORD),
                ("biClrImportant", ctypes.wintypes.DWORD),
            ]

        class _BITMAPINFO(ctypes.Structure):
            _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", ctypes.wintypes.DWORD * 3)]

        hwnd_dc = None
        try:
            wrect = ctypes.wintypes.RECT()
            crect = ctypes.wintypes.RECT()
            if not user32.GetWindowRect(hwnd, ctypes.byref(wrect)):
                return None
            if not user32.GetClientRect(hwnd, ctypes.byref(crect)):
                return None
            win_w = wrect.right - wrect.left
            win_h = wrect.bottom - wrect.top
            cli_w = crect.right - crect.left
            cli_h = crect.bottom - crect.top
            if win_w < 320 or win_h < 200 or cli_w < 320 or cli_h < 180:
                return None

            pt = ctypes.wintypes.POINT(0, 0)
            user32.ClientToScreen(hwnd, ctypes.byref(pt))
            off_x = max(0, pt.x - wrect.left)
            off_y = max(0, pt.y - wrect.top)

            if self._win_hwnd != hwnd or self._win_w != win_w or self._win_h != win_h or not self._win_mem_dc:
                self._release_win_gdi()
                hwnd_dc = user32.GetWindowDC(hwnd)
                if not hwnd_dc:
                    return None
                mem_dc = gdi32.CreateCompatibleDC(hwnd_dc)
                if not mem_dc:
                    return None
                hbmp = gdi32.CreateCompatibleBitmap(hwnd_dc, win_w, win_h)
                if not hbmp:
                    gdi32.DeleteDC(mem_dc)
                    return None
                old_obj = gdi32.SelectObject(mem_dc, hbmp)
                bmi = _BITMAPINFO()
                bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
                bmi.bmiHeader.biWidth = win_w
                bmi.bmiHeader.biHeight = -win_h
                bmi.bmiHeader.biPlanes = 1
                bmi.bmiHeader.biBitCount = 32
                bmi.bmiHeader.biCompression = 0
                self._win_hwnd = hwnd
                self._win_w = win_w
                self._win_h = win_h
                self._win_mem_dc = mem_dc
                self._win_hbmp = hbmp
                self._win_old_obj = old_obj
                self._win_bmi = bmi
                self._win_buf = ctypes.create_string_buffer(win_w * win_h * 4)

            ok = user32.PrintWindow(hwnd, self._win_mem_dc, 2)
            if not ok:
                ok = user32.PrintWindow(hwnd, self._win_mem_dc, 0)
            if not ok:
                self._release_win_gdi()
                return None

            lines = gdi32.GetDIBits(
                self._win_mem_dc,
                self._win_hbmp,
                0,
                win_h,
                self._win_buf,
                ctypes.byref(self._win_bmi),
                0,
            )
            if lines <= 0:
                self._release_win_gdi()
                return None
            # frombuffer 复制一份独立图像，确保复用的底层 buf 下帧写入不会污染已入队帧
            full_img = Image.frombuffer("RGBA", (win_w, win_h), self._win_buf, "raw", "BGRA", 0, 1).convert("RGB")
            if off_x + cli_w <= win_w and off_y + cli_h <= win_h:
                cli_img = full_img.crop((off_x, off_y, off_x + cli_w, off_y + cli_h))
            else:
                cli_img = full_img
            if _is_mostly_black(cli_img):
                return None
            return cli_img
        except Exception:
            self._release_win_gdi()
            return None
        finally:
            if hwnd_dc:
                try:
                    user32.ReleaseDC(hwnd, hwnd_dc)
                except Exception:
                    pass

    def capture(self):
        if self._closed or Image is None:
            return None
        if IS_WINDOWS:
            target = self._fixed_hwnd or _find_windows_game_hwnd()
            if not target:
                return None
            raw = self._capture_win_reused(target)
            if raw is None:
                raw = _capture_windows_hwnd_imagegrab(target)
            if raw is None and self._fixed_hwnd is None:
                invalidate_windows_hwnd_cache()
                fresh = _find_windows_game_hwnd(use_cache=False)
                if fresh and fresh != target:
                    raw = self._capture_win_reused(fresh)
                    if raw is None:
                        raw = _capture_windows_hwnd_imagegrab(fresh)
            return normalize_game_frame(raw) if raw is not None else None

        raw = _capture_linux_game_window(x11_grabber=self._x11_grabber)
        return normalize_game_frame(raw) if raw is not None else None

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._release_win_gdi()
        if self._x11_grabber is not None:
            self._x11_grabber.close()
            self._x11_grabber = None


def capture_game_frame(hwnd: Optional[int] = None):
    """
    捕获当前《篮球少女》游戏窗口的一帧标准 16:9 RGB 画面（PIL.Image）。
    未找到可见游戏窗口或抓取失败时返回 None（绝不抛未捕获异常阻塞主流程）。
    """
    if Image is None:
        return None
    if IS_WINDOWS:
        target = hwnd or _find_windows_game_hwnd()
        if not target:
            return None
        raw = _capture_windows_hwnd_printwindow(target)
        if raw is None:
            raw = _capture_windows_hwnd_imagegrab(target)
        if raw is None and hwnd is None:
            # 若命中了旧缓存 HWND 导致抓帧失败，立即失效缓存并重查一次
            invalidate_windows_hwnd_cache()
            fresh_target = _find_windows_game_hwnd(use_cache=False)
            if fresh_target and fresh_target != target:
                raw = _capture_windows_hwnd_printwindow(fresh_target)
                if raw is None:
                    raw = _capture_windows_hwnd_imagegrab(fresh_target)
        if raw is None:
            return None
        return normalize_game_frame(raw)

    raw = _capture_linux_game_window()
    if raw is None:
        return None
    return normalize_game_frame(raw)


capture_game_frame._is_default_capture_fn = True  # type: ignore[attr-defined]


def query_game_window_display_and_xid() -> tuple[str, str]:
    """通过 xwininfo 只读获取当前可见游戏窗口 (display, XID)，优先自动适配独立 Xwayland 沙盒（如 :20）。"""
    displays: list[str] = []
    env_disp = (os.environ.get("LQSN_DISPLAY") or "").strip()
    if env_disp:
        displays.append(env_disp if env_disp.startswith(":") else f":{env_disp}")
    sandbox_nums: list[int] = []
    try:
        for entry in os.listdir("/tmp/.X11-unix"):
            if entry.startswith("X") and entry[1:].isdigit():
                num = int(entry[1:])
                if num not in (0, 1):
                    sandbox_nums.append(num)
    except Exception:
        pass
    for num in sorted(sandbox_nums):
        d = f":{num}"
        if d not in displays:
            displays.append(d)
    for d in (os.environ.get("DISPLAY") or ":1", ":1", ":0"):
        if d and d not in displays:
            displays.append(d)

    for disp in displays:
        try:
            out = subprocess.check_output(
                ["env", f"DISPLAY={disp}", "xwininfo", "-name", "篮球少女：飞跃巅峰"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=0.25,
            )
            if "IsViewable" not in out:
                continue
            m = re.search(r"Window id:\s+(0x[0-9a-fA-F]+|\d+)", out)
            if m:
                return disp, m.group(1)
        except Exception:
            continue
    return "", ""


def query_game_window_xid() -> str:
    """通过 xwininfo 只读获取当前可见游戏窗口 XID（供选技能视觉自学习小图抓取使用）。"""
    _, wid = query_game_window_display_and_xid()
    return wid


def is_game_window_foreground(hwnd: Optional[int] = None) -> bool:
    """
    只读检测《篮球少女》游戏主窗口当前是否位于系统前台焦点。
    用于 gasha_card / 商店按需视觉 OCR 前台焦点硬闸（防止微信/QQ/浏览器弹窗遮挡误截）。
    任一环境异常或无法确认前台时一律保守返回 False。
    """
    if IS_WINDOWS:
        try:
            target = int(hwnd or _find_windows_game_hwnd() or 0)
            if target <= 0:
                return False
            user32 = ctypes.windll.user32
            _set_ctypes_sig(user32, "GetForegroundWindow", [], ctypes.c_void_p)
            fg = int(user32.GetForegroundWindow() or 0)
            return fg > 0 and fg == target
        except Exception:
            return False

    try:
        wid_s = _find_linux_game_window_id()
        if not wid_s:
            return False
        target_id = int(str(wid_s).strip(), 0)
        if target_id <= 0:
            return False
        if not shutil.which("xprop"):
            return False
        out = subprocess.check_output(
            ["xprop", "-root", "_NET_ACTIVE_WINDOW"],
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=0.25,
        )
        m = re.search(r"window id #\s*(0x[0-9a-fA-F]+|\d+)", out)
        if not m:
            return False
        active_id = int(m.group(1), 0)
        return active_id > 0 and active_id == target_id
    except Exception:
        return False
