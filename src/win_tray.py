#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
win_tray.py — Windows 系统托盘图标与原生右键菜单（纯 Win32 ctypes，零三方依赖，100% 兼容 rt1 壳）

核心设计：
1. 严守零新增三方依赖红线：仅使用标准库 `ctypes` / `os` / `sys` / `threading` / `typing`，
   直接调用 Win32 `Shell_NotifyIconW` / `CreatePopupMenu` / `TrackPopupMenuEx`，保住 `rt1` 增量热更；
2. 64-bit 安全与线程安全：
   - 全部 Win32 API 完整声明 `argtypes` / `restype`（`LRESULT = c_ssize_t`、`WPARAM = c_size_t`、
     `LPARAM = c_ssize_t`、`HWND/HICON/HMENU/HINSTANCE = c_void_p`）；
   - 隐藏消息窗与 `GetMessageW` 循环运行在独立守护线程中，所有左键点击/右键菜单动作仅触发外部注入的回调
     （由调用方通过 Tk `root.after(0, ...)` 安全切回主线程，严禁在托盘线程直接操作 Tk 控件）；
   - 退出与 `stop()` 必定发送 `NIM_DELETE` 清理任务栏通知区图标并 `PostMessageW(hwnd, WM_QUIT, 0, 0)`，
     杜绝幽灵图标残留；
3. 跨平台优雅降级：Linux / 非 Windows 环境下 `WinTrayIcon` 自动作为安全 no-op（`available == False`），
   结构体定义、图标路径解析与菜单派发均可在 Linux/CI 离线单测验证。
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from typing import Callable, Optional


IS_WINDOWS = sys.platform == "win32"


# =====================================================================
# 64-bit 安全 Win32 基础类型与结构体（跨平台可定义、可测 sizeof 与字段布局）
# =====================================================================

BOOL = ctypes.c_int
INT = ctypes.c_int
UINT = ctypes.c_uint
DWORD = ctypes.c_uint32
WORD = ctypes.c_uint16
BYTE = ctypes.c_ubyte
LONG = ctypes.c_int32
ATOM = ctypes.c_uint16
LPCWSTR = ctypes.c_wchar_p
LPVOID = ctypes.c_void_p
HANDLE = ctypes.c_void_p
HWND = ctypes.c_void_p
HICON = ctypes.c_void_p
HMENU = ctypes.c_void_p
HINSTANCE = ctypes.c_void_p
HMODULE = ctypes.c_void_p
HBRUSH = ctypes.c_void_p
HCURSOR = ctypes.c_void_p
WPARAM = ctypes.c_size_t
LPARAM = ctypes.c_ssize_t
LRESULT = ctypes.c_ssize_t

if hasattr(ctypes, "WINFUNCTYPE"):
    WNDPROCTYPE = ctypes.WINFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)
else:
    WNDPROCTYPE = ctypes.CFUNCTYPE(LRESULT, HWND, UINT, WPARAM, LPARAM)


# Win32 消息与托盘常量
WM_NULL = 0x0000
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_QUIT = 0x0012
WM_COMMAND = 0x0111
WM_USER = 0x0400
WM_TRAYICON = WM_USER + 20

WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B

NIM_ADD = 0x00000000
NIM_MODIFY = 0x00000001
NIM_DELETE = 0x00000002

NIF_MESSAGE = 0x00000001
NIF_ICON = 0x00000002
NIF_TIP = 0x00000004
NIF_INFO = 0x00000010

NIIF_INFO = 0x00000001
NIIF_NOSOUND = 0x00000010

IMAGE_ICON = 1
LR_LOADFROMFILE = 0x00000010
LR_DEFAULTSIZE = 0x00000040
IDI_APPLICATION = 32512

MF_STRING = 0x00000000
MF_SEPARATOR = 0x00000800

TPM_LEFTALIGN = 0x0000
TPM_RIGHTBUTTON = 0x0002
TPM_BOTTOMALIGN = 0x0020
TPM_NONOTIFY = 0x0080
TPM_RETURNCMD = 0x0100

# 托盘右键菜单命令 ID
MENU_ID_SHOW = 1001
MENU_ID_TOGGLE_HUD = 1002
MENU_ID_OPEN_DASHBOARD = 1003
MENU_ID_QUIT = 1004
MENU_ID_FEEDBACK = 1005


class GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", DWORD),
        ("Data2", WORD),
        ("Data3", WORD),
        ("Data4", BYTE * 8),
    ]


class POINT(ctypes.Structure):
    _fields_ = [
        ("x", LONG),
        ("y", LONG),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", HWND),
        ("message", UINT),
        ("wParam", WPARAM),
        ("lParam", LPARAM),
        ("time", DWORD),
        ("pt", POINT),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", UINT),
        ("style", UINT),
        ("lpfnWndProc", WNDPROCTYPE),
        ("cbClsExtra", INT),
        ("cbWndExtra", INT),
        ("hInstance", HINSTANCE),
        ("hIcon", HICON),
        ("hCursor", HCURSOR),
        ("hbrBackground", HBRUSH),
        ("lpszMenuName", LPCWSTR),
        ("lpszClassName", LPCWSTR),
        ("hIconSm", HICON),
    ]


class NOTIFYICONDATAW_TIMEOUT_VERSION(ctypes.Union):
    _fields_ = [
        ("uTimeout", UINT),
        ("uVersion", UINT),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    """Win32 Shell_NotifyIconW 宽字符结构体（含 Vista+ 气泡通知与 hBalloonIcon 字段，64-bit 对齐安全）。"""

    _anonymous_ = ("_u",)
    _fields_ = [
        ("cbSize", DWORD),
        ("hWnd", HWND),
        ("uID", UINT),
        ("uFlags", UINT),
        ("uCallbackMessage", UINT),
        ("hIcon", HICON),
        ("szTip", ctypes.c_wchar * 128),
        ("dwState", DWORD),
        ("dwStateMask", DWORD),
        ("szInfo", ctypes.c_wchar * 256),
        ("_u", NOTIFYICONDATAW_TIMEOUT_VERSION),
        ("szInfoTitle", ctypes.c_wchar * 64),
        ("dwInfoFlags", DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", HICON),
    ]


def resolve_tray_icon_path(
    icon_path: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> Optional[str]:
    """
    按优先级定位托盘图标 `.ico` 路径：
    1. 显式传入的 `icon_path`；
    2. `<base_dir>/packaging/assets/hoopcoach.ico`；
    3. `<base_dir>/assets/hoopcoach.ico`；
    4. `<base_dir>/hoopcoach.ico`（冻结目录同级图标）；
    5. 冻结可执行文件同级 `hoopcoach.ico`。
    全部不存在时返回 None（由 Win32 端回落 `IDI_APPLICATION` 系统默认图标）。
    """
    candidates: list[str] = []
    if icon_path:
        candidates.append(icon_path)

    root = base_dir
    if not root:
        if bool(getattr(sys, "frozen", False)):
            root = os.path.dirname(os.path.abspath(sys.executable))
        else:
            root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

    candidates.extend([
        os.path.join(root, "packaging", "assets", "hoopcoach.ico"),
        os.path.join(root, "assets", "hoopcoach.ico"),
        os.path.join(root, "hoopcoach.ico"),
    ])

    if bool(getattr(sys, "frozen", False)):
        exe_dir = os.path.dirname(os.path.abspath(sys.executable))
        candidates.extend([
            os.path.join(exe_dir, "packaging", "assets", "hoopcoach.ico"),
            os.path.join(exe_dir, "hoopcoach.ico"),
        ])

    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return None


def _truncate_wstr(text: str, max_chars: int) -> str:
    s = str(text or "")
    if len(s) <= max_chars:
        return s
    return s[:max_chars]


def _load_win32_apis():
    """在 Windows 上独立加载并完整声明 64-bit 安全 Win32 API 签名（绝不污染全局 windll 缓存）。"""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    shell32 = ctypes.WinDLL("shell32", use_last_error=True)

    kernel32.GetModuleHandleW.argtypes = [LPCWSTR]
    kernel32.GetModuleHandleW.restype = HMODULE

    user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
    user32.RegisterClassExW.restype = ATOM

    user32.UnregisterClassW.argtypes = [LPCWSTR, HINSTANCE]
    user32.UnregisterClassW.restype = BOOL

    user32.RegisterWindowMessageW.argtypes = [LPCWSTR]
    user32.RegisterWindowMessageW.restype = UINT

    user32.CreateWindowExW.argtypes = [
        DWORD,
        LPCWSTR,
        LPCWSTR,
        DWORD,
        INT,
        INT,
        INT,
        INT,
        HWND,
        HMENU,
        HINSTANCE,
        LPVOID,
    ]
    user32.CreateWindowExW.restype = HWND

    user32.DestroyWindow.argtypes = [HWND]
    user32.DestroyWindow.restype = BOOL

    user32.DefWindowProcW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.DefWindowProcW.restype = LRESULT

    user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), HWND, UINT, UINT]
    user32.GetMessageW.restype = BOOL

    user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
    user32.TranslateMessage.restype = BOOL

    user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
    user32.DispatchMessageW.restype = LRESULT

    user32.PostMessageW.argtypes = [HWND, UINT, WPARAM, LPARAM]
    user32.PostMessageW.restype = BOOL

    user32.PostQuitMessage.argtypes = [INT]
    user32.PostQuitMessage.restype = None

    user32.LoadImageW.argtypes = [HINSTANCE, LPCWSTR, UINT, INT, INT, UINT]
    user32.LoadImageW.restype = HANDLE

    user32.LoadIconW.argtypes = [HINSTANCE, ctypes.c_void_p]
    user32.LoadIconW.restype = HICON

    user32.DestroyIcon.argtypes = [HICON]
    user32.DestroyIcon.restype = BOOL

    user32.CreatePopupMenu.argtypes = []
    user32.CreatePopupMenu.restype = HMENU

    user32.AppendMenuW.argtypes = [HMENU, UINT, ctypes.c_size_t, LPCWSTR]
    user32.AppendMenuW.restype = BOOL

    user32.TrackPopupMenuEx.argtypes = [HMENU, UINT, INT, INT, HWND, LPVOID]
    user32.TrackPopupMenuEx.restype = INT

    user32.DestroyMenu.argtypes = [HMENU]
    user32.DestroyMenu.restype = BOOL

    user32.GetCursorPos.argtypes = [ctypes.POINTER(POINT)]
    user32.GetCursorPos.restype = BOOL

    user32.SetForegroundWindow.argtypes = [HWND]
    user32.SetForegroundWindow.restype = BOOL

    shell32.Shell_NotifyIconW.argtypes = [DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
    shell32.Shell_NotifyIconW.restype = BOOL

    return kernel32, user32, shell32


class WinTrayIcon:
    """
    Windows 任务栏系统托盘控制器（纯 Win32 ctypes + 独立消息线程）。

    - 非 Windows 环境下自动优雅降级为安全 no-op（`available == False`）；
    - 所有菜单/点击回调均由调用方注入（在 `win_launcher.py` 中经 `root.after(0, ...)` 切回 Tk 主线程）。
    """

    def __init__(
        self,
        *,
        tooltip: str = "HoopCoach · 实时军师",
        icon_path: Optional[str] = None,
        base_dir: Optional[str] = None,
        on_show: Optional[Callable[[], None]] = None,
        on_toggle_hud: Optional[Callable[[], None]] = None,
        on_open_dashboard: Optional[Callable[[], None]] = None,
        on_feedback: Optional[Callable[[], None]] = None,
        on_quit: Optional[Callable[[], None]] = None,
        is_hud_enabled: Optional[Callable[[], bool]] = None,
    ) -> None:
        self.tooltip = _truncate_wstr(tooltip or "HoopCoach · 实时军师", 127)
        self.icon_path = resolve_tray_icon_path(icon_path=icon_path, base_dir=base_dir)
        self._on_show = on_show
        self._on_toggle_hud = on_toggle_hud
        self._on_open_dashboard = on_open_dashboard
        self._on_feedback = on_feedback
        self._on_quit = on_quit
        self._is_hud_enabled = is_hud_enabled

        self._lock = threading.Lock()
        self._available = False
        self._stopping = False
        self._icon_added = False
        self._owns_hicon = False
        self._hwnd = None
        self._hicon = None
        self._hinst = None
        self._class_name = ""
        self._taskbar_created_msg = 0
        self._icon_uid = 1
        self._wnd_proc_ref = None
        self._thread: Optional[threading.Thread] = None
        self._apis = None

    @property
    def available(self) -> bool:
        return bool(self._available)

    def build_menu_items(self) -> list[tuple[Optional[int], Optional[str]]]:
        """构造右键原生菜单项列表；`(None, None)` 表示分隔线。"""
        hud_on = True
        if callable(self._is_hud_enabled):
            try:
                hud_on = bool(self._is_hud_enabled())
            except Exception:
                hud_on = True
        toggle_label = "暂停悬浮角标" if hud_on else "开启悬浮角标"
        return [
            (MENU_ID_SHOW, "显示控制台"),
            (MENU_ID_TOGGLE_HUD, toggle_label),
            (MENU_ID_OPEN_DASHBOARD, "打开作战室网页"),
            (MENU_ID_FEEDBACK, "反馈问题 / 提建议"),
            (None, None),
            (MENU_ID_QUIT, "退出 HoopCoach"),
        ]

    def dispatch_menu_command(self, cmd_id: int) -> bool:
        """按菜单 ID 派发对应回调（安全容错，绝不让异常击穿消息循环）。"""
        cb_map: dict[int, Optional[Callable[[], None]]] = {
            MENU_ID_SHOW: self._on_show,
            MENU_ID_TOGGLE_HUD: self._on_toggle_hud,
            MENU_ID_OPEN_DASHBOARD: self._on_open_dashboard,
            MENU_ID_FEEDBACK: self._on_feedback,
            MENU_ID_QUIT: self._on_quit,
        }
        cb = cb_map.get(int(cmd_id))
        if cb is None:
            return False
        try:
            cb()
        except Exception:
            pass
        return True

    def handle_tray_mouse_message(self, mouse_msg: int) -> str:
        """处理来自 `WM_TRAYICON` 的鼠标事件代码，返回动作类型字符串。"""
        code = int(mouse_msg) & 0xFFFF
        if code in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
            self.dispatch_menu_command(MENU_ID_SHOW)
            return "show"
        if code in (WM_RBUTTONUP, WM_CONTEXTMENU):
            if IS_WINDOWS and self._apis is not None and self._hwnd:
                self._show_context_menu()
            return "menu"
        return ""

    def start(self, timeout: float = 2.0) -> bool:
        """启动托盘守护线程并注册系统托盘图标；非 Windows 安全返回 False。"""
        if not IS_WINDOWS:
            self._available = False
            return False

        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return self._available
            self._stopping = False
            self._available = False

        ready_evt = threading.Event()
        t = threading.Thread(
            target=self._run_message_loop,
            args=(ready_evt,),
            name="hoopcoach-win-tray",
            daemon=True,
        )
        self._thread = t
        t.start()
        ready_evt.wait(timeout=max(0.2, float(timeout)))
        return self._available

    def _make_nid(self, flags: int) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self._hwnd
        nid.uID = self._icon_uid
        nid.uFlags = flags
        return nid

    def _add_shell_icon(self) -> bool:
        if self._apis is None or not self._hwnd:
            return False
        _, _, shell32 = self._apis
        nid = self._make_nid(NIF_MESSAGE | NIF_ICON | NIF_TIP)
        nid.uCallbackMessage = WM_TRAYICON
        nid.hIcon = self._hicon
        nid.szTip = _truncate_wstr(self.tooltip, 127)
        ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))
        if ok:
            self._icon_added = True
        return ok

    def _delete_shell_icon(self) -> None:
        with self._lock:
            if not self._icon_added or self._apis is None or not self._hwnd:
                self._icon_added = False
                return
            _, _, shell32 = self._apis
            hwnd = self._hwnd
            self._icon_added = False
        try:
            nid = NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
            nid.hWnd = hwnd
            nid.uID = self._icon_uid
            shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))
        except Exception:
            pass

    def show_balloon(self, title: str, message: str, timeout_ms: int = 4000) -> bool:
        """向 Windows 通知区发送轻量气泡提示（NIF_INFO，静音无打扰）；非 Windows 安全 no-op。"""
        if not IS_WINDOWS or not self._available or self._apis is None or not self._hwnd:
            return False
        with self._lock:
            if not self._icon_added or not self._hwnd or self._stopping:
                return False
            _, _, shell32 = self._apis
            nid = self._make_nid(NIF_INFO)
            nid.szInfoTitle = _truncate_wstr(title, 63)
            nid.szInfo = _truncate_wstr(message, 255)
            nid.uTimeout = max(1000, int(timeout_ms))
            nid.dwInfoFlags = NIIF_INFO | NIIF_NOSOUND
            try:
                return bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
            except Exception:
                return False

    def update_tooltip(self, tooltip: str) -> bool:
        """更新托盘鼠标悬停提示文本；非 Windows 安全 no-op。"""
        self.tooltip = _truncate_wstr(tooltip or "HoopCoach · 实时军师", 127)
        if not IS_WINDOWS or not self._available or self._apis is None or not self._hwnd:
            return False
        with self._lock:
            if not self._icon_added or not self._hwnd or self._stopping:
                return False
            _, _, shell32 = self._apis
            nid = self._make_nid(NIF_TIP)
            nid.szTip = self.tooltip
            try:
                return bool(shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(nid)))
            except Exception:
                return False

    def _show_context_menu(self) -> None:
        if self._apis is None or not self._hwnd:
            return
        _, user32, _ = self._apis
        hmenu = user32.CreatePopupMenu()
        if not hmenu:
            return
        try:
            for item_id, label in self.build_menu_items():
                if item_id is None:
                    user32.AppendMenuW(hmenu, MF_SEPARATOR, 0, None)
                else:
                    user32.AppendMenuW(hmenu, MF_STRING, int(item_id), str(label or ""))
            pt = POINT()
            user32.GetCursorPos(ctypes.byref(pt))
            user32.SetForegroundWindow(self._hwnd)
            flags = TPM_LEFTALIGN | TPM_BOTTOMALIGN | TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY
            cmd_id = int(user32.TrackPopupMenuEx(hmenu, flags, pt.x, pt.y, self._hwnd, None) or 0)
            user32.PostMessageW(self._hwnd, WM_NULL, 0, 0)
        finally:
            try:
                user32.DestroyMenu(hmenu)
            except Exception:
                pass
        if cmd_id > 0:
            self.dispatch_menu_command(cmd_id)

    def _load_icon_handle(self, user32) -> tuple[Optional[object], bool]:
        """优先加载 hoopcoach.ico，缺失或失败时回落系统默认图标 IDI_APPLICATION。"""
        if self.icon_path and os.path.isfile(self.icon_path):
            try:
                hicon = user32.LoadImageW(
                    None,
                    self.icon_path,
                    IMAGE_ICON,
                    0,
                    0,
                    LR_LOADFROMFILE | LR_DEFAULTSIZE,
                )
                if hicon:
                    return hicon, True
            except Exception:
                pass
        try:
            fallback = user32.LoadIconW(None, ctypes.c_void_p(IDI_APPLICATION))
            return fallback, False
        except Exception:
            return None, False

    def _run_message_loop(self, ready_evt: threading.Event) -> None:
        kernel32 = user32 = shell32 = None
        try:
            kernel32, user32, shell32 = _load_win32_apis()
            self._apis = (kernel32, user32, shell32)
            hinst = kernel32.GetModuleHandleW(None)
            self._hinst = hinst
            self._taskbar_created_msg = int(user32.RegisterWindowMessageW("TaskbarCreated") or 0)
            self._hicon, self._owns_hicon = self._load_icon_handle(user32)

            def _wnd_proc(hwnd, msg, wparam, lparam):
                try:
                    if msg == WM_TRAYICON:
                        self.handle_tray_mouse_message(int(lparam))
                        return 0
                    if self._taskbar_created_msg and msg == self._taskbar_created_msg:
                        if not self._stopping:
                            self._add_shell_icon()
                        return 0
                    if msg == WM_CLOSE:
                        self._delete_shell_icon()
                        user32.DestroyWindow(hwnd)
                        return 0
                    if msg == WM_DESTROY:
                        self._delete_shell_icon()
                        user32.PostQuitMessage(0)
                        return 0
                except Exception:
                    pass
                return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

            self._wnd_proc_ref = WNDPROCTYPE(_wnd_proc)
            self._class_name = f"HoopCoachTrayWnd_{os.getpid()}_{id(self)}"
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._wnd_proc_ref
            wc.hInstance = hinst
            wc.lpszClassName = self._class_name
            wc.hIcon = self._hicon
            wc.hIconSm = self._hicon

            atom = user32.RegisterClassExW(ctypes.byref(wc))
            if not atom and ctypes.get_last_error() != 1410:
                ready_evt.set()
                return

            hwnd = user32.CreateWindowExW(
                0,
                self._class_name,
                "HoopCoachTray",
                0,
                0,
                0,
                0,
                0,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                ready_evt.set()
                return

            self._hwnd = hwnd
            if not self._add_shell_icon():
                user32.DestroyWindow(hwnd)
                self._hwnd = None
                ready_evt.set()
                return

            self._available = True
            ready_evt.set()

            msg = MSG()
            while not self._stopping:
                ret = int(user32.GetMessageW(ctypes.byref(msg), None, 0, 0))
                if ret <= 0:
                    break
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception:
            ready_evt.set()
        finally:
            self._available = False
            self._delete_shell_icon()
            if user32 is not None:
                if self._hwnd:
                    try:
                        user32.DestroyWindow(self._hwnd)
                    except Exception:
                        pass
                if self._class_name:
                    try:
                        user32.UnregisterClassW(self._class_name, self._hinst)
                    except Exception:
                        pass
                if self._owns_hicon and self._hicon:
                    try:
                        user32.DestroyIcon(self._hicon)
                    except Exception:
                        pass
            self._hwnd = None
            self._hicon = None
            self._owns_hicon = False
            ready_evt.set()

    def stop(self, timeout: float = 1.5) -> None:
        """幂等清理托盘图标并安全结束隐藏窗口消息循环，杜绝幽灵图标残留。"""
        self._stopping = True
        self._available = False
        if not IS_WINDOWS:
            return

        self._delete_shell_icon()
        apis = self._apis
        hwnd = self._hwnd
        if apis is not None and hwnd:
            _, user32, _ = apis
            try:
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
            try:
                user32.PostMessageW(hwnd, WM_QUIT, 0, 0)
            except Exception:
                pass

        t = self._thread
        if t is not None and t.is_alive() and t is not threading.current_thread():
            try:
                t.join(timeout=max(0.1, float(timeout)))
            except Exception:
                pass
        self._thread = None
