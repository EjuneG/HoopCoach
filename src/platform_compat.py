#!/usr/bin/env python3
"""
跨平台兼容层 (Linux & Windows · 纯粹 L1 底层 OS / 路径 / Win32 窗口工具，零业务模块依赖)
- 自动探测项目根目录 BASE_DIR（兼容源码运行与 PyInstaller 绿色目录冻结运行）与游戏日志目录 LOG_DIR / DOCS_DIR
- Windows 下支持自动搜索常见盘符、或弹窗选择游戏文件夹并记忆到 config/local_paths.json
- 提供 Win32 窗口查找、前台检测、指针轮询、穿透样式设置及单实例/压缩包直跑检测工具
- WindowsFloatingHUD 已独立迁出至 src/win_floating_hud.py，此处仅保留模块级 __getattr__ 惰性兼容导出
"""

import ctypes
import html
import http.client
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from typing import Optional

_ORIG_URLOPEN = urllib.request.urlopen

IS_WINDOWS = sys.platform == "win32"
IS_FROZEN = bool(getattr(sys, "frozen", False))

if IS_FROZEN:
    # PyInstaller --onedir 绿色目录包：BASE_DIR 指向 .exe 同级目录，配置与战绩直接读写在同目录
    BASE_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CONFIG_DIR = os.path.join(BASE_DIR, "config")
LOCAL_PATHS_FILE = os.path.join(CONFIG_DIR, "local_paths.json")

LINUX_DEFAULT_DOCS_DIR = os.path.expanduser(
    "~/Sandbox/lqsn-pc/extracted/games/LQSN/_game_data_/Documents"
)
LINUX_DEFAULT_LOG_DIR = os.path.join(LINUX_DEFAULT_DOCS_DIR, "Logs")


def _normalize_game_dirs(candidate_path: str) -> Optional[tuple[str, str]]:
    """
    给定用户选择的任意层级目录（如 LQSN 根目录、_game_data_、Documents 或 Logs），
    推导并返回 (docs_dir, log_dir)。若无效则返回 None。
    """
    if not candidate_path:
        return None
    p = os.path.abspath(os.path.expanduser(candidate_path))
    if not os.path.exists(p):
        return None
    if os.path.isfile(p):
        p = os.path.dirname(p)

    # 1. 直接就是 Logs 目录
    if os.path.basename(p).lower() == "logs":
        return os.path.dirname(p), p

    # 2. 常见子路径组合探测
    rel_candidates = [
        ("Documents", os.path.join("Documents", "Logs")),
        (".", "Logs"),
        (os.path.join("_game_data_", "Documents"), os.path.join("_game_data_", "Documents", "Logs")),
        (
            os.path.join("games", "LQSN", "_game_data_", "Documents"),
            os.path.join("games", "LQSN", "_game_data_", "Documents", "Logs"),
        ),
        (
            os.path.join("LQSN", "_game_data_", "Documents"),
            os.path.join("LQSN", "_game_data_", "Documents", "Logs"),
        ),
    ]
    for docs_rel, logs_rel in rel_candidates:
        logs_full = os.path.join(p, logs_rel)
        if os.path.isdir(logs_full):
            docs_full = os.path.normpath(os.path.join(p, docs_rel))
            return docs_full, logs_full

    # 3. 刚装好游戏还没生成 Logs，但存在 _game_data_ 目录
    gd_root = os.path.join(p, "_game_data_")
    if os.path.isdir(gd_root):
        docs_full = os.path.join(gd_root, "Documents")
        logs_full = os.path.join(docs_full, "Logs")
        try:
            os.makedirs(logs_full, exist_ok=True)
        except Exception:
            pass
        if os.path.isdir(logs_full):
            return docs_full, logs_full

    return None


def _scan_windows_registry_uninstall_dirs() -> list[str]:
    """Windows 下只读查询注册表 Uninstall 项中《篮球少女 / HoopGirls / LQSN》的安装路径。"""
    if not IS_WINDOWS:
        return []
    found: list[str] = []
    try:
        winreg = __import__("winreg")
    except Exception:
        return found

    hives = (
        getattr(winreg, "HKEY_LOCAL_MACHINE", None),
        getattr(winreg, "HKEY_CURRENT_USER", None),
    )
    subkeys = (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
        r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall",
    )
    keywords = ("篮球少女", "hoopgirls", "hoop girls", "lqsn")

    for hive in hives:
        if hive is None:
            continue
        for sub in subkeys:
            try:
                root_key = winreg.OpenKey(hive, sub)
            except OSError:
                continue
            try:
                idx = 0
                while True:
                    try:
                        name = winreg.EnumKey(root_key, idx)
                    except OSError:
                        break
                    idx += 1
                    try:
                        with winreg.OpenKey(root_key, name) as item_key:
                            disp_name = ""
                            try:
                                disp_name = str(winreg.QueryValueEx(item_key, "DisplayName")[0] or "")
                            except OSError:
                                pass
                            low_name = f"{name} {disp_name}".lower()
                            if not any(kw in low_name for kw in keywords):
                                continue
                            for val_name in ("InstallLocation", "DisplayIcon", "UninstallString"):
                                try:
                                    raw_val = str(winreg.QueryValueEx(item_key, val_name)[0] or "").strip().strip('"')
                                except OSError:
                                    continue
                                if not raw_val:
                                    continue
                                if "," in raw_val and val_name == "DisplayIcon":
                                    raw_val = raw_val.split(",", 1)[0].strip().strip('"')
                                if os.path.isfile(raw_val):
                                    raw_val = os.path.dirname(raw_val)
                                if raw_val and os.path.isdir(raw_val) and raw_val not in found:
                                    found.append(raw_val)
                    except OSError:
                        continue
            finally:
                try:
                    winreg.CloseKey(root_key)
                except Exception:
                    pass
    return found


def _auto_scan_windows_game_dirs() -> Optional[tuple[str, str]]:
    """在 Windows 注册表与常见盘符/安装位置中快速搜寻 LQSN 日志目录。"""
    search_roots = list(_scan_windows_registry_uninstall_dirs())
    search_roots.extend([
        os.path.dirname(BASE_DIR),
        os.path.expanduser("~"),
        os.path.join(os.path.expanduser("~"), "Desktop"),
        os.path.join(os.path.expanduser("~"), "Downloads"),
    ])
    for drive in "CDEFGHI":
        drive_root = f"{drive}:\\"
        if os.path.exists(drive_root):
            search_roots.extend([
                drive_root,
                os.path.join(drive_root, "Games"),
                os.path.join(drive_root, "Game"),
                os.path.join(drive_root, "Program Files"),
                os.path.join(drive_root, "Program Files (x86)"),
                os.path.join(drive_root, "SteamLibrary", "steamapps", "common"),
                os.path.join(drive_root, "WeGameApps", "rail_apps"),
            ])

    folder_names = [
        "LQSN",
        "篮球少女",
        "篮球少女：飞跃巅峰",
        "篮球少女 飞跃巅峰",
        "篮球少女飞跃巅峰",
        "HoopGirls",
        "Hoop Girls",
        os.path.join("HoopGirls", "LQSN"),
        os.path.join("篮球少女", "LQSN"),
        os.path.join("lqsn-pc", "extracted", "games", "LQSN"),
    ]
    seen_roots: set[str] = set()
    for root in search_roots:
        if not root or root in seen_roots or not os.path.isdir(root):
            continue
        seen_roots.add(root)
        res = _normalize_game_dirs(root)
        if res:
            return res
        for fname in folder_names:
            cand = os.path.join(root, fname)
            res = _normalize_game_dirs(cand)
            if res:
                return res
    return None


def get_saved_local_paths() -> Optional[tuple[str, str]]:
    if not os.path.exists(LOCAL_PATHS_FILE):
        return None
    try:
        with open(LOCAL_PATHS_FILE, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        saved_log = cfg.get("log_dir") or cfg.get("game_dir")
        return _normalize_game_dirs(saved_log)
    except Exception:
        return None


def set_game_dir(candidate_path: str) -> Optional[tuple[str, str]]:
    """校验并保存用户指定的游戏目录或 Logs 目录。"""
    res = _normalize_game_dirs(candidate_path)
    if res:
        _save_local_paths(res[0], res[1])
        return res
    return None


def choose_game_dir_with_status(parent=None) -> tuple[Optional[tuple[str, str]], str, str]:
    """
    弹出系统文件夹选择器供用户指定游戏目录并保存。
    返回 `(resolved_dirs, selected_raw_path, error_reason)`：
    - 用户取消选择：`(None, "", "")`
    - 选错目录（未发现 Logs/_game_data_）：`(None, selected_raw_path, reason)`
    - 绑定成功：`((docs_dir, log_dir), selected_raw_path, "")`
    """
    try:
        import tkinter as tk
        from tkinter import filedialog

        temp_root = None
        if parent is None:
            temp_root = tk.Tk()
            temp_root.withdraw()
            temp_root.attributes("-topmost", True)
            parent = temp_root
        selected = filedialog.askdirectory(
            parent=parent,
            title="请选择《篮球少女》游戏安装文件夹（含 LQSN.exe 或 _game_data_ / Logs）",
        )
        if temp_root is not None:
            temp_root.destroy()
        if not selected:
            return None, "", ""
        res = set_game_dir(selected)
        if res:
            return res, selected, ""
        return (
            None,
            selected,
            "未在所选目录中找到游戏日志文件夹（_game_data_/Documents/Logs）。",
        )
    except Exception as e:
        return None, "", f"打开目录选择框失败：{e}"


def choose_game_dir_via_dialog(parent=None) -> Optional[tuple[str, str]]:
    """弹出系统文件夹选择器供用户指定游戏目录并保存（向后兼容入口）。"""
    res, _selected, _err = choose_game_dir_with_status(parent=parent)
    return res


def _is_ci_or_headless_prompts_disabled() -> bool:
    """CI 或显式无头环境下严禁弹出任何阻塞式 GUI 对话框。"""
    for env_key in ("CI", "GITHUB_ACTIONS", "HOOPCOACH_NO_GUI_PROMPTS"):
        val = str(os.environ.get(env_key) or "").strip().lower()
        if val in ("1", "true", "yes", "on"):
            return True
    return False


def resolve_game_dirs(interactive_on_missing: bool = True) -> tuple[str, str]:
    """
    返回 (DOCS_DIR, LOG_DIR)：
    1. 优先读取环境变量 LQSN_LOG_DIR / LQSN_GAME_DIR
    2. 其次读取 config/local_paths.json
    3. Linux 下默认使用本机已知路径
    4. Windows 下先自动扫描常见安装位置，找不到时（可选，且非 CI/无头环境）弹出文件夹选择框并保存至 config/local_paths.json
    """
    for env_key in ("LQSN_LOG_DIR", "LQSN_GAME_DIR"):
        env_val = os.environ.get(env_key)
        if env_val:
            res = _normalize_game_dirs(env_val)
            if res:
                return res

    saved = get_saved_local_paths()
    if saved:
        return saved

    if not IS_WINDOWS and os.path.isdir(LINUX_DEFAULT_LOG_DIR):
        return LINUX_DEFAULT_DOCS_DIR, LINUX_DEFAULT_LOG_DIR

    if IS_WINDOWS:
        scanned = _auto_scan_windows_game_dirs()
        if scanned:
            _save_local_paths(scanned[0], scanned[1])
            return scanned

        if interactive_on_missing and not _is_ci_or_headless_prompts_disabled():
            chosen = _prompt_user_for_game_dir()
            if chosen:
                _save_local_paths(chosen[0], chosen[1])
                return chosen
        return "", ""

    return LINUX_DEFAULT_DOCS_DIR, LINUX_DEFAULT_LOG_DIR


def _save_local_paths(docs_dir: str, log_dir: str):
    try:
        os.makedirs(CONFIG_DIR, exist_ok=True)
        with open(LOCAL_PATHS_FILE, "w", encoding="utf-8") as f:
            json.dump({"docs_dir": docs_dir, "log_dir": log_dir}, f, indent=2, ensure_ascii=False)
    except Exception:
        pass


def _prompt_user_for_game_dir() -> Optional[tuple[str, str]]:
    """当自动搜索未找到日志目录时，在 Windows/桌面环境弹出目录选择框或命令行输入。"""
    print("⚠️ 未在默认位置找到《篮球少女》日志目录 (_game_data_/Documents/Logs)。")
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        messagebox.showinfo(
            "HoopCoach · 首次运行路径设置",
            "未自动定位到《篮球少女：飞跃巅峰》游戏目录。\n\n"
            "请在接下来的窗口中选择你的游戏安装文件夹（右键桌面游戏图标 → 打开文件所在的位置，选择那个文件夹即可），选一次即可永久记住！",
        )
        selected = filedialog.askdirectory(title="请选择《篮球少女》游戏安装文件夹 (LQSN)")
        root.destroy()
        if selected:
            res = _normalize_game_dirs(selected)
            if res:
                print(f"✅ 已成功绑定日志目录: {res[1]}")
                return res
    except Exception:
        pass

    try:
        if sys.stdin and sys.stdin.isatty():
            manual = input("👉 请粘贴《篮球少女》游戏目录或 Logs 目录路径并按回车: ").strip().strip('"').strip("'")
            res = _normalize_game_dirs(manual)
            if res:
                return res
    except Exception:
        pass
    return None


# =====================================================================
# Windows 原生只读窗口探测 & 悬浮窗样式辅助（纯 user32 只读查询 + 自窗样式）
# =====================================================================

if IS_WINDOWS:
    import ctypes.wintypes as _wintypes
    _POINT = _wintypes.POINT
    _RECT = _wintypes.RECT
else:
    class _POINT(ctypes.Structure):
        _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

    class _RECT(ctypes.Structure):
        _fields_ = [
            ("left", ctypes.c_long),
            ("top", ctypes.c_long),
            ("right", ctypes.c_long),
            ("bottom", ctypes.c_long),
        ]


def win32_find_game_hwnd(window_title: str = "篮球少女：飞跃巅峰") -> int:
    """只读查找游戏窗口句柄（先精确匹配标题，再模糊匹配含「篮球少女 / HoopGirls」的非本进程窗口）。"""
    if not IS_WINDOWS:
        return 0
    try:
        user32 = ctypes.windll.user32
        own_pid = os.getpid()

        hwnd = user32.FindWindowW(None, window_title)
        if hwnd and user32.IsWindowVisible(hwnd):
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if int(pid.value) != own_pid:
                return int(hwnd)

        found = [0]
        enum_proc_t = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        keywords = ("篮球少女", "hoopgirls", "hoop girls")

        def _cb(h, _lp):
            if not user32.IsWindowVisible(h):
                return True
            pid = ctypes.c_ulong(0)
            user32.GetWindowThreadProcessId(h, ctypes.byref(pid))
            if int(pid.value) == own_pid:
                return True
            length = user32.GetWindowTextLengthW(h)
            if length <= 0 or length > 200:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(h, buf, length + 1)
            title = buf.value
            low = title.lower()
            if any(k in low for k in keywords) and "军师" not in title and "lqsncoach" not in low and "hoopcoach" not in low:
                rect = _RECT()
                if user32.GetWindowRect(h, ctypes.byref(rect)):
                    if (rect.right - rect.left) >= 320 and (rect.bottom - rect.top) >= 200:
                        found[0] = int(h)
                        return False
            return True

        user32.EnumWindows(enum_proc_t(_cb), 0)
        return found[0]
    except Exception:
        return 0


def win32_query_game_rect(
    window_title: str = "篮球少女：飞跃巅峰",
    hwnd: Optional[int] = None,
) -> Optional[tuple[int, int, int, int]]:
    """返回游戏窗口客户区（不含系统标题栏）的屏幕坐标 (x, y, w, h)；若未运行或最小化返回 None。"""
    if not IS_WINDOWS:
        return None
    try:
        user32 = ctypes.windll.user32
        target_hwnd = int(hwnd) if hwnd else win32_find_game_hwnd(window_title)
        if not target_hwnd or not user32.IsWindowVisible(target_hwnd) or user32.IsIconic(target_hwnd):
            return None

        # 优先使用客户区坐标，窗口模式也能精准贴合游戏画面右上角，不盖住 Windows 标题栏
        crect = _RECT()
        if user32.GetClientRect(target_hwnd, ctypes.byref(crect)):
            cw = crect.right - crect.left
            ch = crect.bottom - crect.top
            if cw > 100 and ch > 100:
                pt = _POINT(0, 0)
                if user32.ClientToScreen(target_hwnd, ctypes.byref(pt)):
                    return (int(pt.x), int(pt.y), int(cw), int(ch))

        rect = _RECT()
        if user32.GetWindowRect(target_hwnd, ctypes.byref(rect)):
            w = rect.right - rect.left
            h = rect.bottom - rect.top
            if w > 100 and h > 100:
                return (int(rect.left), int(rect.top), int(w), int(h))
    except Exception:
        pass
    return None


def win32_is_foreground_in(allowed_hwnds: set[int]) -> bool:
    """只读检查当前前台激活窗口（或其根属主/同游戏进程辅助窗）是否属于允许集合（例如游戏窗口或 HUD 自身）。"""
    if not IS_WINDOWS:
        return True
    try:
        user32 = ctypes.windll.user32
        fg = int(user32.GetForegroundWindow() or 0)
        if not fg:
            return False
        if fg in allowed_hwnds:
            return True
        GA_ROOT = 2
        root_fg = int(user32.GetAncestor(fg, GA_ROOT) or 0)
        if root_fg in allowed_hwnds:
            return True
        # 兼容 Unity 切场景/无边框全屏/弹窗时前台短暂落到同游戏进程辅助窗的情况（严格排除本进程主控台）
        own_pid = os.getpid()
        fg_pid = ctypes.c_ulong(0)
        user32.GetWindowThreadProcessId(fg, ctypes.byref(fg_pid))
        fg_pid_val = int(fg_pid.value)
        if fg_pid_val and fg_pid_val != own_pid:
            for h in allowed_hwnds:
                if not h:
                    continue
                h_pid = ctypes.c_ulong(0)
                user32.GetWindowThreadProcessId(int(h), ctypes.byref(h_pid))
                if int(h_pid.value) == fg_pid_val:
                    return True
        return False
    except Exception:
        return True


_WIN32_USER32_SAFE = None


def win32_ensure_topmost(hwnd: int) -> None:
    """在不抢占前台焦点的前提下，将指定窗口重新提升至 HWND_TOPMOST Z 序顶层（64位句柄安全，不污染全局 user32）。"""
    if not IS_WINDOWS or not hwnd:
        return
    try:
        global _WIN32_USER32_SAFE
        if _WIN32_USER32_SAFE is None:
            u32 = ctypes.WinDLL("user32", use_last_error=True)
            u32.SetWindowPos.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            ]
            u32.SetWindowPos.restype = ctypes.c_int
            _WIN32_USER32_SAFE = u32
        HWND_TOPMOST = ctypes.c_void_p(-1)
        SWP_NOSIZE = 0x0001
        SWP_NOMOVE = 0x0002
        SWP_NOACTIVATE = 0x0010
        _WIN32_USER32_SAFE.SetWindowPos(
            ctypes.c_void_p(int(hwnd)),
            HWND_TOPMOST,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE,
        )
    except Exception:
        pass


def win32_query_cursor_and_lbutton() -> Optional[tuple[int, int, bool]]:
    """纯只读查询当前屏幕鼠标坐标与左键按下状态（零 Hook、零注入），用于一级界面点击「训练」热区瞬移预判。"""
    if not IS_WINDOWS:
        return None
    try:
        user32 = ctypes.windll.user32
        pt = _POINT(0, 0)
        if not user32.GetCursorPos(ctypes.byref(pt)):
            return None
        VK_LBUTTON = 0x01
        btn1 = bool(int(user32.GetAsyncKeyState(VK_LBUTTON)) & 0x8000)
        return (int(pt.x), int(pt.y), btn1)
    except Exception:
        return None


def _win32_get_toplevel_hwnd(tk_win) -> int:
    if not IS_WINDOWS:
        return 0
    try:
        tk_win.update_idletasks()
        wid = int(tk_win.winfo_id())
        parent = int(ctypes.windll.user32.GetParent(wid) or 0)
        return parent or wid
    except Exception:
        return 0


def _win32_apply_overlay_styles(tk_win, click_through: bool = False) -> int:
    """
    为自身悬浮窗设置 Win32 扩展样式：
    - WS_EX_TOOLWINDOW: 不在任务栏/Alt+Tab 列表里添乱
    - WS_EX_NOACTIVATE: 点击顶栏不抢走游戏前台焦点
    - WS_EX_LAYERED | WS_EX_TRANSPARENT (click_through=True): 正文区 100% 鼠标点穿直达游戏
    """
    if not IS_WINDOWS:
        return 0
    try:
        hwnd = _win32_get_toplevel_hwnd(tk_win)
        if not hwnd:
            return 0
        user32 = ctypes.windll.user32
        GWL_EXSTYLE = -20
        WS_EX_TRANSPARENT = 0x00000020
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_LAYERED = 0x00080000
        WS_EX_NOACTIVATE = 0x08000000
        SWP_NOMOVE = 0x0002
        SWP_NOSIZE = 0x0001
        SWP_NOZORDER = 0x0004
        SWP_NOACTIVATE = 0x0010
        SWP_FRAMECHANGED = 0x0020

        ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        ex |= WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
        if click_through:
            ex |= WS_EX_LAYERED | WS_EX_TRANSPARENT
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
        user32.SetWindowPos(
            hwnd,
            0,
            0,
            0,
            0,
            0,
            SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
        )
        return hwnd
    except Exception:
        return 0



# 公开别名，供 win_floating_hud 等跨模块调用（避免跨模块私有符号导入）
win32_apply_overlay_styles = _win32_apply_overlay_styles


# =====================================================================
# 启动防呆工具（供源码直跑 win_launcher 使用，避免反向依赖 bootstrap）
# =====================================================================

SINGLE_INSTANCE_MUTEX_NAME = "Local\\HoopCoach_SingleInstance_Mutex"
MAIN_WINDOW_TITLE = "HoopCoach · 实时军师"
_SINGLE_INSTANCE_MUTEX_HANDLE = None

_ARCHIVE_TEMP_PATTERNS = (
    re.compile(r"/temp/rar\$", re.I),
    re.compile(r"/temp/7z[a-z0-9_.-]*", re.I),
    re.compile(r"/temp/temp\d+_", re.I),
    re.compile(r"/temp/wz[0-9a-f]{2,}", re.I),
    re.compile(r"/temp/bnz\.", re.I),
    re.compile(r"/temp/bandizip", re.I),
    re.compile(r"/temp/haozip", re.I),
    re.compile(r"/temp/360zip", re.I),
    re.compile(r"/appdata/local/temp/.*\.zip/", re.I),
    re.compile(r"/appdata/local/temp/.*\.rar/", re.I),
    re.compile(r"/appdata/local/temp/.*\.7z/", re.I),
)


def detect_archive_temp_run(base_dir: str, temp_root: Optional[str] = None) -> tuple[bool, str]:
    """检测程序是否位于系统临时解压目录（如 WinRAR / 7-Zip 压缩包内直接双击运行）。"""
    if not base_dir:
        return False, ""
    norm = os.path.abspath(base_dir).replace("\\", "/")
    low = norm.lower()

    for pat in _ARCHIVE_TEMP_PATTERNS:
        if pat.search(low):
            return True, f"路径命中压缩包临时解压目录：{norm}"

    troot = temp_root if temp_root is not None else tempfile.gettempdir()
    if troot:
        t_norm = os.path.abspath(troot).replace("\\", "/").rstrip("/").lower()
        if t_norm and (low == t_norm or low.startswith(t_norm + "/")):
            rel = low[len(t_norm):].lstrip("/")
            first_seg = rel.split("/", 1)[0] if rel else ""
            if any(
                first_seg.startswith(prefix)
                for prefix in ("rar$", "7z", "temp1_", "temp2_", "temp3_", "wz", "bnz.", "bandizip", "haozip", "360zip")
            ):
                return True, f"程序正运行在系统临时目录子文件夹中：{norm}"
    return False, ""


def warn_if_archive_temp_run(base_dir: str) -> bool:
    """若检测到压缩包直跑，弹窗提醒用户先完整解压。返回 True 表示应中止启动。"""
    hit, _reason = detect_archive_temp_run(base_dir)
    if not hit:
        return False
    msg = (
        "检测到你似乎直接在压缩包里双击了程序！\n\n"
        "在压缩包临时目录中运行会导致配置、游戏路径记忆和历史战绩在关闭后丢失，且无法正常热更新。\n\n"
        "请先将压缩包完整解压到普通文件夹（如桌面或 D:\\HoopCoach）再双击运行。\n\n"
        "是否立即退出去解压？（强烈推荐选「是」）"
    )
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        should_exit = messagebox.askyesno("HoopCoach · 请先解压压缩包", msg, parent=root)
        root.destroy()
        return bool(should_exit)
    except Exception:
        pass
    sys.stderr.write(f"[HoopCoach] {msg}\n")
    return False


def _focus_existing_window_win32(window_title: str = MAIN_WINDOW_TITLE) -> bool:
    if not IS_WINDOWS:
        return False
    try:
        u32 = ctypes.windll.user32
        u32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
        u32.FindWindowW.restype = ctypes.c_void_p
        u32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
        u32.ShowWindow.restype = ctypes.c_int
        u32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
        u32.SetForegroundWindow.restype = ctypes.c_int

        hwnd = u32.FindWindowW(None, window_title)
        if not hwnd:
            found = ctypes.c_void_p(0)
            WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
            u32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
            u32.GetWindowTextLengthW.restype = ctypes.c_int
            u32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
            u32.GetWindowTextW.restype = ctypes.c_int
            u32.IsWindowVisible.argtypes = [ctypes.c_void_p]
            u32.IsWindowVisible.restype = ctypes.c_int

            def _enum_cb(h, _lp):
                if u32.IsWindowVisible(h):
                    n = u32.GetWindowTextLengthW(h)
                    if n > 0:
                        buf = ctypes.create_unicode_buffer(n + 1)
                        u32.GetWindowTextW(h, buf, n + 1)
                        t = buf.value or ""
                        if "HoopCoach" in t or "星奈育成军师" in t:
                            found.value = h
                            return 0
                return 1

            u32.EnumWindows(WNDENUMPROC(_enum_cb), 0)
            hwnd = found.value

        if hwnd:
            u32.ShowWindow(hwnd, 9)
            u32.SetForegroundWindow(hwnd)
            return True
    except Exception:
        pass
    return False


def acquire_single_instance_mutex(
    mutex_name: str = SINGLE_INSTANCE_MUTEX_NAME,
    window_title: str = MAIN_WINDOW_TITLE,
    focus_existing: bool = True,
) -> tuple[bool, object]:
    """Windows 下通过命名 Mutex 保证单实例运行；非 Windows 平台直接返回 (True, None)。"""
    global _SINGLE_INSTANCE_MUTEX_HANDLE
    if not IS_WINDOWS:
        return True, None
    ERROR_ALREADY_EXISTS = 183
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        k32.GetLastError.argtypes = []
        k32.GetLastError.restype = ctypes.c_uint32
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int

        handle = k32.CreateMutexW(None, 0, mutex_name)
        last_err = int(k32.GetLastError())
        if not handle:
            return True, None
        if last_err == ERROR_ALREADY_EXISTS:
            try:
                k32.CloseHandle(handle)
            except Exception:
                pass
            if focus_existing:
                _focus_existing_window_win32(window_title)
            return False, None
        _SINGLE_INSTANCE_MUTEX_HANDLE = handle
        return True, handle
    except Exception:
        return True, None


# =====================================================================
# 国内直连弹性 HTTPS 打开器（IPv4 优先 + 多节点轮换 + 建连/握手期安全重试）
# =====================================================================

class _PreSendConnectError(OSError):
    """标记在发送任何 HTTP 请求字节之前（DNS / TCP / TLS 握手期）发生的连接失败，可安全重试非幂等请求。"""

    def __init__(self, message: str, cause: Optional[BaseException] = None):
        super().__init__(message)
        self.cause = cause


def _is_local_or_ip_host(host: str) -> bool:
    h = (host or "").strip().lower().strip("[]")
    if not h or h in ("localhost", "127.0.0.1", "::1") or h.endswith(".local"):
        return True
    try:
        socket.inet_pton(socket.AF_INET, h)
        return True
    except OSError:
        pass
    try:
        socket.inet_pton(socket.AF_INET6, h)
        return True
    except OSError:
        pass
    return False


def _has_active_proxy_for_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
        scheme = (parsed.scheme or "").lower()
        host = parsed.hostname or ""
        if not scheme or not host:
            return False
        proxies = urllib.request.getproxies()
        if not proxies or not (proxies.get(scheme) or proxies.get("all")):
            return False
        if urllib.request.proxy_bypass(host):
            return False
        return True
    except Exception:
        return False


def _select_ordered_addrinfos(
    infos: list,
    *,
    attempt_index: int = 0,
    prefer_ipv4: bool = True,
    include_ipv6: bool = False,
) -> list:
    """
    将 getaddrinfo 结果按 IPv4 优先排序并去重，且按 attempt_index 轮换 IPv4 节点顺序。
    国内直连 Cloudflare 等双栈 CDN 时，IPv6 普遍高丢包；优先轮询 IPv4，仅在无 IPv4 或末次兜底时附带 IPv6。
    """
    seen: set[tuple] = set()
    v4: list = []
    v6: list = []
    other: list = []
    for item in infos:
        af, socktype, proto, _canon, sa = item
        key = (af, socktype, proto, sa)
        if key in seen:
            continue
        seen.add(key)
        if af == socket.AF_INET:
            v4.append(item)
        elif af == socket.AF_INET6:
            v6.append(item)
        else:
            other.append(item)

    if len(v4) > 1 and attempt_index > 0:
        shift = attempt_index % len(v4)
        v4 = v4[shift:] + v4[:shift]

    if not prefer_ipv4:
        return v4 + v6 + other
    if not v4:
        return v6 + other
    if include_ipv6 and v6:
        return v4 + v6[:1] + other
    return v4 + other


class _IPv4FirstHTTPSConnection(http.client.HTTPSConnection):
    """在纯直连 HTTPS 场景下按 IPv4 优先 + 节点轮换建连与握手，握手期用独立超时并区分发包前失败。"""

    def __init__(
        self,
        host: str,
        port: Optional[int] = None,
        *,
        attempt_index: int = 0,
        connect_timeout: float = 5.0,
        prefer_ipv4: bool = True,
        include_ipv6: bool = False,
        **kwargs,
    ):
        super().__init__(host, port=port, **kwargs)
        self._attempt_index = int(attempt_index)
        self._connect_timeout = max(1.0, float(connect_timeout))
        self._prefer_ipv4 = bool(prefer_ipv4)
        self._include_ipv6 = bool(include_ipv6)

    def connect(self) -> None:
        if getattr(self, "_tunnel_host", None):
            super().connect()
            return
        try:
            raw_infos = socket.getaddrinfo(self.host, self.port, 0, socket.SOCK_STREAM)
        except OSError as exc:
            raise _PreSendConnectError(f"DNS 解析失败 ({self.host}): {exc}", exc) from exc

        ordered = _select_ordered_addrinfos(
            raw_infos,
            attempt_index=self._attempt_index,
            prefer_ipv4=self._prefer_ipv4,
            include_ipv6=self._include_ipv6,
        )
        if not ordered:
            raise _PreSendConnectError(f"未解析到可用地址 ({self.host})")

        last_exc: Optional[BaseException] = None
        read_timeout = self.timeout
        conn_timeout = (
            min(self._connect_timeout, float(read_timeout))
            if isinstance(read_timeout, (int, float)) and read_timeout > 0
            else self._connect_timeout
        )

        for af, socktype, proto, _canon, sa in ordered:
            sock = None
            try:
                sock = socket.socket(af, socktype, proto)
                sock.settimeout(conn_timeout)
                if self.source_address:
                    sock.bind(self.source_address)
                sock.connect(sa)
                sock = self._context.wrap_socket(sock, server_hostname=self.host)
                sock.settimeout(read_timeout)
                self.sock = sock
                return
            except BaseException as exc:
                last_exc = exc
                if sock is not None:
                    try:
                        sock.close()
                    except Exception:
                        pass
                if isinstance(exc, KeyboardInterrupt):
                    raise

        raise _PreSendConnectError(
            f"HTTPS 连接/握手失败 ({self.host}): {last_exc}", last_exc
        ) from last_exc


class _IPv4FirstHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(
        self,
        *,
        attempt_index: int = 0,
        connect_timeout: float = 5.0,
        prefer_ipv4: bool = True,
        include_ipv6: bool = False,
        context: Optional[ssl.SSLContext] = None,
    ):
        super().__init__(context=context or ssl.create_default_context())
        self._attempt_index = attempt_index
        self._connect_timeout = connect_timeout
        self._prefer_ipv4 = prefer_ipv4
        self._include_ipv6 = include_ipv6

    def https_open(self, req):
        def _conn_factory(host, **kwargs):
            return _IPv4FirstHTTPSConnection(
                host,
                attempt_index=self._attempt_index,
                connect_timeout=self._connect_timeout,
                prefer_ipv4=self._prefer_ipv4,
                include_ipv6=self._include_ipv6,
                **kwargs,
            )

        return self.do_open(_conn_factory, req, context=self._context)


def _is_pre_send_error(exc: BaseException) -> bool:
    if isinstance(exc, _PreSendConnectError):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(exc.reason, _PreSendConnectError):
        return True
    return False


def _is_retryable_read_error(exc: BaseException) -> bool:
    if isinstance(exc, urllib.error.HTTPError):
        return False
    if isinstance(exc, (TimeoutError, socket.timeout, ConnectionResetError, http.client.RemoteDisconnected)):
        return True
    if isinstance(exc, urllib.error.URLError):
        reason = exc.reason
        if isinstance(reason, (TimeoutError, socket.timeout, ssl.SSLError, OSError)):
            return True
    return False


def open_url_resilient(
    req_or_url,
    *,
    timeout: float = 15.0,
    max_attempts: int = 2,
    connect_timeout: float = 5.0,
    retry_on_read_timeout: bool = False,
    prefer_ipv4: bool = True,
):
    """
    弹性打开 HTTP/HTTPS 请求：
    - 若测试环境已 monkeypatch `urllib.request.urlopen`，直接透传保障单测兼容；
    - 若命中系统代理或本地回环地址，沿用标准 `urllib.request.urlopen` 不干扰梯子与本地服务；
    - 直连外网 HTTPS 时自动启用 IPv4 优先 + 多 IP 节点轮换 + 发包前建连/TLS 握手失败自动重试；
    - 仅当 `retry_on_read_timeout=True`（幂等 GET / 带乐观锁 PUT）才在发包后的读取超时阶段重试，
      非幂等 POST（如提交反馈）绝不在发包后盲目重发，彻底杜绝重复创建 Issue。
    """
    if urllib.request.urlopen is not _ORIG_URLOPEN:
        return urllib.request.urlopen(req_or_url, timeout=timeout)

    url = req_or_url.full_url if isinstance(req_or_url, urllib.request.Request) else str(req_or_url)
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname or ""

    if scheme != "https" or _is_local_or_ip_host(host) or _has_active_proxy_for_url(url):
        return urllib.request.urlopen(req_or_url, timeout=timeout)

    attempts = max(1, int(max_attempts))
    last_exc: Optional[BaseException] = None
    for idx in range(attempts):
        include_v6 = (idx == attempts - 1)
        opener = urllib.request.build_opener(
            _IPv4FirstHTTPSHandler(
                attempt_index=idx,
                connect_timeout=min(float(connect_timeout), max(1.0, float(timeout))),
                prefer_ipv4=prefer_ipv4,
                include_ipv6=include_v6,
            )
        )
        try:
            return opener.open(req_or_url, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except Exception as exc:
            last_exc = exc
            can_retry = _is_pre_send_error(exc) or (retry_on_read_timeout and _is_retryable_read_error(exc))
            if (idx + 1) >= attempts or not can_retry:
                raise
            time.sleep(0.25 * (idx + 1))

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("open_url_resilient 未执行任何请求")


def _maybe_decompress_gzip(raw: bytes, headers) -> bytes:
    try:
        enc = str((headers.get("Content-Encoding") if headers is not None else "") or "").strip().lower()
    except Exception:
        enc = ""
    if "gzip" in enc and raw:
        try:
            return zlib.decompress(raw, 16 + zlib.MAX_WBITS)
        except Exception:
            return raw
    return raw


def _with_gzip_header(req_or_url):
    if isinstance(req_or_url, urllib.request.Request):
        if not req_or_url.has_header("Accept-encoding"):
            req_or_url.add_header("Accept-Encoding", "gzip")
        return req_or_url
    return urllib.request.Request(str(req_or_url), headers={"Accept-Encoding": "gzip"})


def fetch_url_resilient(
    req_or_url,
    *,
    timeout: float = 15.0,
    max_attempts: int = 3,
    connect_timeout: float = 4.5,
    max_bytes: Optional[int] = None,
    retry_on_read_timeout: bool = True,
    prefer_ipv4: bool = True,
    enable_gzip: bool = True,
) -> tuple[int, object, bytes]:
    """
    弹性拉取小体量响应（含建连 + 读取整段重试 + 自动 gzip 解压），专供 manifest / 云同步等幂等接口。
    返回 `(status, headers, body_bytes)`；测试 monkeypatch `urllib.request.urlopen` 时直接单次透传。
    """
    req = _with_gzip_header(req_or_url) if enable_gzip else req_or_url

    def _read_resp(resp) -> tuple[int, object, bytes]:
        status = int(getattr(resp, "status", 200) or 200)
        headers = getattr(resp, "headers", None)
        if max_bytes is not None:
            raw = resp.read(max_bytes + 1)
            raw = _maybe_decompress_gzip(raw, headers)
            if len(raw) > max_bytes:
                raise ValueError(f"响应体积超出限制 ({max_bytes} B)")
        else:
            raw = _maybe_decompress_gzip(resp.read(), headers)
        return status, headers, raw

    if urllib.request.urlopen is not _ORIG_URLOPEN:
        with urllib.request.urlopen(req_or_url, timeout=timeout) as resp:
            return _read_resp(resp)

    url = req.full_url if isinstance(req, urllib.request.Request) else str(req)
    parsed = urllib.parse.urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = parsed.hostname or ""

    if scheme != "https" or _is_local_or_ip_host(host) or _has_active_proxy_for_url(url):
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return _read_resp(resp)

    attempts = max(1, int(max_attempts))
    last_exc: Optional[BaseException] = None
    for idx in range(attempts):
        include_v6 = (idx == attempts - 1)
        opener = urllib.request.build_opener(
            _IPv4FirstHTTPSHandler(
                attempt_index=idx,
                connect_timeout=min(float(connect_timeout), max(1.0, float(timeout))),
                prefer_ipv4=prefer_ipv4,
                include_ipv6=include_v6,
            )
        )
        try:
            with opener.open(req, timeout=timeout) as resp:
                return _read_resp(resp)
        except urllib.error.HTTPError:
            raise
        except Exception as exc:
            last_exc = exc
            can_retry = _is_pre_send_error(exc) or (retry_on_read_timeout and _is_retryable_read_error(exc))
            if (idx + 1) >= attempts or not can_retry:
                raise
            time.sleep(0.2 * (idx + 1))

    if last_exc is not None:
        raise last_exc
    raise RuntimeError("fetch_url_resilient 未执行任何请求")


# =====================================================================
# 向后兼容惰性 re-export（仅允许旧外部脚本 `from platform_compat import WindowsFloatingHUD`）
# =====================================================================

def __getattr__(name: str):
    if name == "WindowsFloatingHUD":
        from win_floating_hud import WindowsFloatingHUD

        return WindowsFloatingHUD
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
