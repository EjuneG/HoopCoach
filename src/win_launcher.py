#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
win_launcher.py — HoopCoach · 实时军师桌面控制台与实时悬浮军师入口

设计目标：
- 双击 HoopCoach.exe 即可使用，清爽直观掌控实时护航与战绩复盘
- 一个轻巧明亮的桌面控制窗集中管理：
  1. 游戏日志目录自动探测 / 一键手动绑定
  2. 游戏内悬浮 HUD 开关、「仅游戏在前台时显示」开关、浮窗位置复位
  3. 流派策略（训练/商店/扭蛋）、偏科属性倍率、各模块推荐开关（实时保存并热生效）
  4. 一键打开本地作战室网页（战绩复盘 & 实盘笔记/器材配装）与一键扫描历史战绩
- 严格外部只读监听游戏明文日志（_game_data_/Documents/Logs），绝不包含任何自动点击或内存读取逻辑
"""

from __future__ import annotations

from collections import OrderedDict
import ctypes
from datetime import datetime
import base64
import glob
import io
import json
import math
import os
import re
import sys
import threading
import time
import traceback
import webbrowser
from typing import Optional

try:
    import tkinter as tk
    from tkinter import messagebox, ttk
except ImportError:
    tk = None
    messagebox = None
    ttk = None

try:
    from tkinter import font as tkfont
except Exception:
    tkfont = None


def _pil_to_tk_photo(pil_img):
    """将 PIL.Image 转为 Tk PhotoImage：优先 PIL.ImageTk，缺失时回退 Tk 8.6 原生 PNG data（兼容 rt1 热更壳）。"""
    if pil_img is None or tk is None:
        return None
    try:
        from PIL import ImageTk  # type: ignore

        return ImageTk.PhotoImage(pil_img)
    except Exception:
        pass
    try:
        buf = io.BytesIO()
        pil_img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return tk.PhotoImage(data=b64)
    except Exception:
        return None

# 确保 src 目录可被导入（兼容源码运行与 PyInstaller 冻结模式）
_THIS_DIR = os.path.dirname(os.path.abspath(__file__))
if _THIS_DIR not in sys.path:
    sys.path.insert(0, _THIS_DIR)

import analyzer
import cloud_sync
import daily_tracker
import dashboard_server
import equipment_advisor
import http_scorer_client
import issue_reporter
import live_coach as lc
from log_mirror import LiveLogMirror, NOTE_VISUAL_VIEWS
import note_advisor
import platform_compat as pc
from skill_advisor import evaluate_skill_choices, get_char_role_tags
import storage_io
import updater
from win_floating_hud import WindowsFloatingHUD
from win_tray import WinTrayIcon


STRATEGY_OPTIONS = list(lc.STRATEGY_OPTIONS)

FOCUS_STAT_OPTIONS = [
    (None, "不偏科"),
    (101, "偏投射"),
    (102, "偏弹跳"),
    (103, "偏防守"),
    (104, "偏体能"),
    (105, "偏运控"),
    (106, "偏意识"),
]

# 偏科战术胶囊短标签（与 FOCUS_STAT_OPTIONS 一一对应，保证一排 7 颗齐整不折行）
FOCUS_STAT_CHIP_LABELS = {
    "不偏科": "不偏科",
    "偏投射": "投射",
    "偏弹跳": "弹跳",
    "偏防守": "防守",
    "偏体能": "体能",
    "偏运控": "运控",
    "偏意识": "意识",
}

FOCUS_BONUS_OPTIONS = [
    (1.15, "轻度 1.15×"),
    (1.30, "强力 1.30×"),
]

FOCUS_BONUS_SHORT_LABELS = {
    "轻度 1.15×": "1.15×",
    "强力 1.30×": "1.30×",
}

THEME_MODE_OPTIONS = (
    ("system", "跟随系统"),
    ("light", "浅色"),
    ("dark", "深色"),
)

# 方案 B 日间配色：亮白通透顶栏 × 12px 圆角运动钴蓝漫画浮卡（与作战室 / 贴身角标共享核心 Design Tokens）
THEME_LIGHT: dict[str, str] = {
    "bg": "#F5F8FF",               # 清透冷蓝画布底
    "bg_alt": "#EAF1FF",           # 次浅底 / 轨道底
    "surface": "#FFFFFF",          # 纯白卡片底
    "surface_hover": "#F0F5FF",    # 卡片内悬停浅底
    "well": "#EAF1FF",             # 控件槽 / 胶囊轨道底
    "well_hover": "#DCE7FF",       # 控件槽悬停
    "header_bg": "#FFFFFF",        # 亮白通透顶栏底（与系统标题栏无缝衔接）
    "header_well": "#EEF4FF",      # 顶栏浅蓝导航轨道底
    "header_well_hover": "#DFE9FF",# 顶栏未选中页签悬停底
    "header_border": "#CFDEF7",    # 顶栏控件淡蓝细描边
    "header_divider": "#DCE6FA",   # 顶栏底部分隔线
    "header_fg": "#101B33",        # 顶栏深墨蓝主字
    "header_muted": "#526486",     # 顶栏版本与未选中页签灰蓝字
    "header_hover_fg": "#101B33",  # 顶栏未选中页签悬停深字
    "header_badge_bg": "#EEF4FF",  # 顶栏版本小胶囊底
    "ink": "#101B33",              # 深墨蓝主文字
    "border": "#1D2F55",           # 强调深墨蓝描边
    "border_soft": "#D4E0F3",      # 控件内部柔和细描边
    "card_border": "#2248A8",      # 真圆角运动钴蓝漫画描边（方案 B）
    "card_shadow": "#A2BFF6",      # 轻盈 3px 柔冷浅蓝漫画硬偏移影
    "bubble_shadow": "#D6E2F6",    # 看板娘气泡柔冷蓝底托影
    "bubble_border": "#E4B343",    # 看板娘应援气泡暖金细边
    "chip_bg": "#F2F6FD",          # 未选中战术胶囊浅底
    "chip_hover": "#E4EEFF",       # 战术胶囊悬停浅蓝底
    "chip_border": "#D7E3F7",      # 战术胶囊细描边
    "chip_hover_border": "#B5CAF0",# 战术胶囊悬停描边
    "hero_well": "#F3F7FF",        # 作战室入口浅蓝柔底
    "divider": "#EAF0FA",          # 卡片内极淡分隔线
    "pill_neutral_bg": "#E9F0FA",  # 今日进度未满平静灰蓝胶囊底
    "pill_neutral_fg": "#384A6B",  # 今日进度未满深灰蓝字
    "pill_neutral_border": "#D2DDF0",
    "pill_done_bg": "#E3F8F0",     # 今日进度打满清透薄荷绿胶囊底
    "pill_done_fg": "#097A58",     # 今日进度打满深薄荷绿字
    "pill_done_border": "#99E2C7",
    "text": "#101B33",             # 主文字（深墨蓝）
    "text_secondary": "#435370",   # 次级正文
    "muted": "#6C7D9C",            # 辅助灰蓝
    "subtle": "#6C7D9C",           # 弱提示文字
    "blue": "#1B5BFF",             # 运动宝蓝（选中页签 / 强调）
    "blue_deep": "#1139A6",        # 深运动蓝
    "sky": "#22A7FF",              # 清透天蓝
    "accent": "#1B5BFF",           # 强调链接蓝
    "accent_hover": "#1139A6",     # 链接悬停蓝
    "primary": "#FF5126",          # 炽热篮球橙红（主 CTA：打开作战室）
    "primary_hover": "#E03A12",    # 炽橙悬停
    "gold": "#FFB703",             # 冠军金
    "gold_soft": "#FFF6DB",        # 暖金浅底（看板娘气泡 / 实验流提示）
    "gold_fg": "#8A4F00",          # 暖金深字
    "warn_hover_soft": "#FFE9AD",  # 暖金浅按钮悬停
    "secondary_btn": "#EFF4FF",    # 次级按钮浅蓝底
    "secondary_btn_hover": "#E1EBFF",
    "seg_active_bg": "#1B5BFF",    # 分段胶囊选中底（宝蓝）
    "seg_active_fg": "#FFFFFF",    # 分段胶囊选中字
    "ok_bg": "#E6FAF4",            # 薄荷绿浅底
    "ok_fg": "#097A58",            # 深薄荷绿字（亮底高对比）
    "ok_dot": "#12B886",           # 薄荷绿运行圆点
    "hud_on_bg": "#12B886",        # HUD 运行态薄荷绿基色
    "hud_on_hover": "#0CA678",     # HUD 运行态悬停
    "hud_on_soft": "#E6FAF4",      # HUD 开关开启柔绿底
    "hud_on_soft_hover": "#D2F4E8",
    "hud_on_border": "#88DFC3",
    "hud_off_bg": "#435370",       # HUD 暂停态深灰蓝基色
    "hud_off_hover": "#2E3E5C",    # HUD 暂停态悬停
    "hud_off_soft": "#EEF2F9",     # HUD 开关暂停浅灰底
    "hud_off_soft_hover": "#E2E9F5",
    "hud_off_border": "#CBD5E1",
    "toggle_off_bg": "#C5D2E6",    # 滑动开关关闭态冷灰轨道
    "warn_dot": "#FFB703",         # 警告冠军金圆点
    "warn_bg": "#FFB703",          # 更新高亮底（冠军金）
    "warn_hover": "#E8A200",       # 更新高亮悬停
    "warn_fg": "#101B33",          # 更新高亮深墨蓝字
    "err_dot": "#F03E5A",          # 异常莓红圆点
    "berry": "#F03E5A",            # 警示莓红
    "feedback_bg": "#E8F0FF",      # 反馈按钮浅宝蓝底
    "feedback_hover": "#D4E4FF",   # 反馈按钮悬停
    "feedback_fg": "#1139A6",      # 反馈按钮深宝蓝字
    "feedback_border": "#C8DBFF",  # 反馈按钮细描边
    "scroll_thumb": "#B9CAE8",     # 亮色滚动条滑块
    "scroll_thumb_hover": "#1B5BFF",
    "rec_on_bg": "#EEF4FF",        # Tab2 模块开启态胶囊底
    "rec_on_hover": "#E2ECFF",
    "rec_on_border": "#BDD3FA",
    "rec_off_bg": "#F5F7FC",       # Tab2 模块关闭态胶囊底
    "rec_off_hover": "#ECF1FA",
    "rec_off_border": "#E1E8F5",
    "rec_off_icon": "#B0C0DC",
    "input_bg": "#F7FAFF",         # 下拉框底
    "input_hover": "#EFF5FF",
    "input_press": "#E4EEFF",
    "dropdown_sel_bg": "#EEF4FF",  # 下拉菜单当前项底
    "dropdown_sel_hover": "#E3EEFF",
    "dropdown_hover": "#F3F7FF",
    "err_banner_bg": "#FFF0F3",    # 运行期异常横幅
    "err_banner_border": "#E11D48",
    "err_banner_fg": "#9F1239",
    "err_banner_btn_bg": "#FFFFFF",
    "err_banner_btn_hover": "#FFE4E9",
    "err_banner_btn_border": "#FDA4AF",
    "upd_banner_bg": "#FFF7DB",    # 首页顶部新版提醒横幅（暖金）
    "upd_banner_border": "#F59E0B",
    "upd_banner_fg": "#78350F",
    "upd_banner_btn_bg": "#F59E0B",
    "upd_banner_btn_hover": "#D97706",
    "notice_banner_bg": "#EEF4FF", # 首页顶部赛季/赶工公告横幅（清透天蓝）
    "notice_banner_border": "#93C5FD",
    "notice_banner_fg": "#1E3A8A",
    "tooltip_bg": "#101B33",       # 悬浮提示气泡
    "tooltip_fg": "#FFFFFF",
    "disabled_bg": "#E6ECF5",      # 禁用态按钮
    "disabled_fg": "#93A3BE",
}

# 夜间模式配色：深蓝夜场球馆 × 12px 圆角霓虹钴蓝漫画浮卡（与方案 B 一脉相承）
THEME_DARK: dict[str, str] = {
    "bg": "#0D1424",               # 深海夜场蓝画布底
    "bg_alt": "#162238",           # 次深底 / 轨道底
    "surface": "#152036",          # 卡片实体深蓝面板
    "surface_hover": "#1C2A45",    # 卡片内悬停深蓝
    "well": "#1C2A45",             # 控件槽 / 胶囊轨道底
    "well_hover": "#253657",       # 控件槽悬停
    "header_bg": "#121B2E",        # 夜场深蓝顶栏（衔接 Win11 暗色标题栏）
    "header_well": "#1B2740",      # 顶栏导航轨道底
    "header_well_hover": "#243454",# 顶栏未选中页签悬停底
    "header_border": "#2B3E63",    # 顶栏控件细描边
    "header_divider": "#233352",   # 顶栏底部分隔线
    "header_fg": "#F1F5FF",        # 顶栏清透柔白主字
    "header_muted": "#94A8CC",     # 顶栏版本与未选中页签浅灰蓝字
    "header_hover_fg": "#FFFFFF",  # 顶栏未选中页签悬停纯白字
    "header_badge_bg": "#1B2740",  # 顶栏版本小胶囊底
    "ink": "#EEF4FF",              # 清透柔白主文字
    "border": "#3B6FE8",           # 强调夜场钴蓝描边
    "border_soft": "#2B3E63",      # 控件内部柔和深蓝描边
    "card_border": "#3B6FE8",      # 夜场运动钴蓝漫画描边
    "card_shadow": "#070C18",      # 3px 深墨硬偏移影
    "bubble_shadow": "#060B16",    # 看板娘气泡深墨底托影
    "bubble_border": "#A87F24",    # 看板娘应援气泡暖金细边
    "chip_bg": "#1B2842",          # 未选中战术胶囊深蓝底
    "chip_hover": "#243556",       # 战术胶囊悬停
    "chip_border": "#2D4066",      # 战术胶囊细描边
    "chip_hover_border": "#4B7BF5",# 战术胶囊悬停描边
    "hero_well": "#101A2D",        # 作战室入口内嵌深槽（托出橙色 CTA 与进度胶囊）
    "divider": "#223250",          # 卡片内柔暗分隔线
    "pill_neutral_bg": "#1D2B46",  # 今日进度未满夜蓝胶囊底
    "pill_neutral_fg": "#C7D6F0",  # 今日进度未满亮灰蓝字
    "pill_neutral_border": "#31466E",
    "pill_done_bg": "#103730",     # 今日进度打满夜光翡翠胶囊底
    "pill_done_fg": "#4AE3B5",     # 今日进度打满清透薄荷绿字
    "pill_done_border": "#1F6E5B",
    "text": "#EEF4FF",             # 主文字
    "text_secondary": "#B4C4E0",   # 次级正文
    "muted": "#7F93B8",            # 辅助冷灰蓝
    "subtle": "#7F93B8",           # 弱提示文字
    "blue": "#3B7BFF",             # 暗底通透运动宝蓝
    "blue_deep": "#2860E6",        # 深运动宝蓝
    "sky": "#38B6FF",              # 夜光天蓝
    "accent": "#4D8BFF",           # 强调链接蓝
    "accent_hover": "#74A6FF",     # 链接悬停蓝
    "primary": "#FF5D33",          # 夜场炽热篮球橙红 CTA
    "primary_hover": "#E8471E",    # 炽橙悬停
    "gold": "#FFC42E",             # 夜场冠军金
    "gold_soft": "#2B2414",        # 暗夜暖金气泡 / 实验流提示底
    "gold_fg": "#FFD66E",          # 暗夜暖金亮字
    "warn_hover_soft": "#3B3119",  # 暖金暗底按钮悬停
    "secondary_btn": "#1C2A45",    # 次级按钮深蓝底
    "secondary_btn_hover": "#263759",
    "seg_active_bg": "#2D6BFF",    # 分段胶囊选中底
    "seg_active_fg": "#FFFFFF",    # 分段胶囊选中字
    "ok_bg": "#103730",            # 薄荷绿深底
    "ok_fg": "#3DE0B0",            # 亮薄荷绿字（暗底高对比）
    "ok_dot": "#18C996",           # 薄荷绿运行圆点
    "hud_on_bg": "#18C996",        # HUD 运行态薄荷绿基色
    "hud_on_hover": "#12B083",     # HUD 运行态悬停
    "hud_on_soft": "#103730",
    "hud_on_soft_hover": "#164A40",
    "hud_on_border": "#1F6E5B",
    "hud_off_bg": "#4A5C7D",
    "hud_off_hover": "#3A4B69",
    "hud_off_soft": "#1B2842",
    "hud_off_soft_hover": "#233352",
    "hud_off_border": "#2F4369",
    "toggle_off_bg": "#34476B",    # 滑动开关关闭态深灰蓝轨道
    "warn_dot": "#FFC42E",         # 警告冠军金圆点
    "warn_bg": "#FFC42E",          # 更新高亮底（冠军金）
    "warn_hover": "#E8AE1C",       # 更新高亮悬停
    "warn_fg": "#101B33",          # 更新高亮深墨蓝字（金底配深字高对比）
    "err_dot": "#FF5470",          # 异常莓红圆点
    "berry": "#FF5470",            # 警示莓红
    "feedback_bg": "#1A2E57",      # 反馈按钮深宝蓝底
    "feedback_hover": "#223C70",   # 反馈按钮悬停
    "feedback_fg": "#7CB0FF",      # 反馈按钮亮宝蓝字
    "feedback_border": "#2E4E8C",  # 反馈按钮深蓝描边
    "scroll_thumb": "#304469",     # 暗色滚动条滑块
    "scroll_thumb_hover": "#3B7BFF",
    "rec_on_bg": "#192D54",        # Tab2 模块开启态胶囊底
    "rec_on_hover": "#21396B",
    "rec_on_border": "#355DA8",
    "rec_off_bg": "#121C30",       # Tab2 模块关闭态胶囊底
    "rec_off_hover": "#192742",
    "rec_off_border": "#243454",
    "rec_off_icon": "#52678F",
    "input_bg": "#111B2E",         # 下拉框底
    "input_hover": "#192742",
    "input_press": "#223457",
    "dropdown_sel_bg": "#1B315C",  # 下拉菜单当前项底
    "dropdown_sel_hover": "#244078",
    "dropdown_hover": "#1B2945",
    "err_banner_bg": "#33141E",    # 运行期异常横幅
    "err_banner_border": "#D93654",
    "err_banner_fg": "#FFB3C1",
    "err_banner_btn_bg": "#241018",
    "err_banner_btn_hover": "#3E1A27",
    "err_banner_btn_border": "#7D263A",
    "upd_banner_bg": "#2F2411",    # 首页顶部新版提醒横幅（夜场暖金）
    "upd_banner_border": "#D99216",
    "upd_banner_fg": "#FDE68A",
    "upd_banner_btn_bg": "#FFC42E",
    "upd_banner_btn_hover": "#E8AE1C",
    "notice_banner_bg": "#162646", # 首页顶部赛季/赶工公告横幅（夜场柔蓝）
    "notice_banner_border": "#355DA8",
    "notice_banner_fg": "#BFDBFE",
    "tooltip_bg": "#070D19",       # 悬浮提示气泡
    "tooltip_fg": "#EEF4FF",
    "disabled_bg": "#19243A",      # 禁用态按钮
    "disabled_fg": "#566B91",
}

# 模块级默认亮色引用（保持既有外部调用与测试断言兼容；实例级动态换肤通过 app._theme 独立维护）
THEME: dict[str, str] = dict(THEME_LIGHT)


def normalize_theme_mode(raw: object) -> str:
    """规范化主题模式为 'system' / 'light' / 'dark'，非法值安全回退 'system'。"""
    s = str(raw or "").strip().lower()
    if s in ("light", "white", "day"):
        return "light"
    if s in ("dark", "black", "night"):
        return "dark"
    return "system"


def detect_system_theme_is_dark() -> bool:
    """检测系统深色模式：支持 HOOPCOACH_THEME 覆盖、Windows 注册表与 Linux 桌面配置。"""
    env_override = str(os.environ.get("HOOPCOACH_THEME") or "").strip().lower()
    if env_override in ("dark", "black", "night"):
        return True
    if env_override in ("light", "white", "day"):
        return False

    if pc.IS_WINDOWS:
        try:
            # 使用 rt1 外壳内置的 ctypes 直调 advapi32.RegGetValueW，无需引入 winreg，确保老壳热更 100% 兼容
            advapi32 = getattr(getattr(ctypes, "windll", None), "advapi32", None)
            if advapi32 is None:
                return False
            reg_get = advapi32.RegGetValueW
            reg_get.argtypes = [
                ctypes.c_void_p,
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                ctypes.c_uint32,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            reg_get.restype = ctypes.c_long
            hkey_current_user = ctypes.c_void_p(0x80000001)
            rrf_rt_reg_dword = 0x00000010
            data = ctypes.c_uint32(1)
            data_size = ctypes.c_uint32(ctypes.sizeof(data))
            rc = reg_get(
                hkey_current_user,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
                "AppsUseLightTheme",
                rrf_rt_reg_dword,
                None,
                ctypes.byref(data),
                ctypes.byref(data_size),
            )
            return rc == 0 and int(data.value) == 0
        except Exception:
            return False

    # Linux / 其他平台：轻量检测常见桌面暗色信号，不阻塞启动
    gtk_theme = str(os.environ.get("GTK_THEME") or "").strip().lower()
    if gtk_theme:
        if "dark" in gtk_theme:
            return True
        if "light" in gtk_theme:
            return False
    try:
        # COSMIC / Freedesktop 桌面配置直读（纯本地文件零子进程）
        cosmic_dark = os.path.expanduser("~/.config/cosmic/com.system76.CosmicTheme.Mode/v1/is_dark")
        if os.path.isfile(cosmic_dark):
            with open(cosmic_dark, "r", encoding="utf-8") as f:
                txt = f.read().strip().lower()
            if txt == "true":
                return True
            if txt == "false":
                return False
    except Exception:
        pass
    try:
        import subprocess

        out = subprocess.check_output(
            ["gsettings", "get", "org.gnome.desktop.interface", "color-scheme"],
            stderr=subprocess.DEVNULL,
            timeout=0.35,
            text=True,
        ).strip().lower()
        if "prefer-dark" in out:
            return True
        if "prefer-light" in out or "default" in out:
            return False
    except Exception:
        pass
    return False


def resolve_effective_theme_mode(mode: str, system_is_dark: Optional[bool] = None) -> str:
    """将三态模式（system/light/dark）解析为实际生效的 'light' 或 'dark'。"""
    norm = normalize_theme_mode(mode)
    if norm == "dark":
        return "dark"
    if norm == "light":
        return "light"
    is_dark = detect_system_theme_is_dark() if system_is_dark is None else bool(system_is_dark)
    return "dark" if is_dark else "light"


def get_theme_palette(mode: str = "light", system_is_dark: Optional[bool] = None) -> dict[str, str]:
    """返回指定三态模式对应的完整 Design Tokens 字典拷贝。"""
    eff = resolve_effective_theme_mode(mode, system_is_dark=system_is_dark)
    return dict(THEME_DARK if eff == "dark" else THEME_LIGHT)


def apply_win32_window_dark_titlebar(window, is_dark: bool) -> bool:
    """Windows 10/11 原生标题栏暗色/浅色同步（DWMWA_USE_IMMUTABLE_DARK_MODE 20 → 19 回退）。"""
    if not pc.IS_WINDOWS or window is None:
        return False
    try:
        window.update_idletasks()
        wid = int(window.winfo_id())
        hwnd = int(ctypes.windll.user32.GetParent(wid) or 0) or wid
        if not hwnd:
            return False
        dwmapi = ctypes.windll.dwmapi
        val = ctypes.c_int(1 if is_dark else 0)
        ok = False
        for attr in (20, 19):
            hr = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(attr),
                ctypes.byref(val),
                ctypes.sizeof(val),
            )
            if hr == 0:
                ok = True
                break
        if ok:
            # 触发非客户区标题栏重绘，避免实时切换后需失焦才刷新标题栏颜色
            SWP_NOSIZE = 0x0001
            SWP_NOMOVE = 0x0002
            SWP_NOZORDER = 0x0004
            SWP_NOACTIVATE = 0x0010
            SWP_FRAMECHANGED = 0x0020
            try:
                ctypes.windll.user32.SetWindowPos(
                    ctypes.c_void_p(hwnd),
                    ctypes.c_void_p(0),
                    0,
                    0,
                    0,
                    0,
                    SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
                )
            except Exception:
                pass
        return ok
    except Exception:
        return False

FONT_FAMILY = "Microsoft YaHei UI" if pc.IS_WINDOWS else "Noto Sans CJK SC"

# Q 版看板娘精选顺位与元气应援台词
MASCOT_FEATURED_IDS = (1001, 1002, 1046, 1012, 1007, 1030, 1045, 1004, 1021, 1018)

MASCOT_FALLBACK_NAMES: dict[int, str] = {
    1001: "澪奈",
    1002: "龙宫寺",
    1004: "和泉",
    1007: "闪堂",
    1008: "仓理",
    1009: "克拉丽丝",
    1011: "羽田",
    1012: "望月",
    1013: "百目鬼",
    1016: "雨森",
    1017: "皆川",
    1018: "毒岛",
    1020: "佐久间",
    1021: "千圣",
    1025: "春澄",
    1030: "真崎",
    1036: "和歌",
    1042: "远野",
    1045: "白神",
    1046: "希雅",
}

MASCOT_COACH_QUIPS: dict[int, str] = {
    1001: "今天也要元气满满冲破万！",
    1002: "彩圈一亮，直接拉满拿下！",
    1046: "稳住节奏，每回合都在涨分！",
    1012: "体力算准，绝不白白赌失败率！",
    1007: "外线手感火热，这把稳了！",
    1030: "控场到位，队友羁绊全拉满！",
    1045: "冷静看 EV，稳稳冲出新纪录！",
    1004: "内线卡位就绪，篮板全部收下！",
    1021: "篮下统治力全开，冲向 S+！",
    1018: "关键回合果断出手，绝不手软！",
}

_MASCOT_GENERIC_QUIPS = (
    "场边应援已就位，这把一起冲新高！",
    "哨子充能看好时机，收益直接起飞！",
    "商店好货别错过，属性冲起来！",
    "羁绊拉满彩圈多，破万近在眼前！",
)

MASCOT_XMAS_QUIPS = (
    "圣诞快乐！戴好圣诞帽一起冲破万！",
    "平安夜的彩圈特别亮，这把稳稳拿下！",
    "圣诞许愿一张 7 阶彩笔记，今天必出货！",
    "下雪天打球也要算准体力，绝不翻车！",
    "场边彩灯亮起来啦，外线手感直接拉满！",
)

XMAS_ACCENT_COLORS_LIGHT = {
    "base": "#14966E",     # 清透冬青翡翠
    "primary": "#E03A4B",  # 莓果圣诞红
    "gold": "#F5BE3B",     # 香槟暖金
}

XMAS_ACCENT_COLORS_DARK = {
    "base": "#19A87B",     # 夜场翡翠松绿
    "primary": "#EF4A5A",  # 夜场绯红
    "gold": "#FFCA42",     # 夜场香槟金
}

XMAS_ACCENT_COLORS = dict(XMAS_ACCENT_COLORS_LIGHT)

_XMAS_BULB_PALETTE_LIGHT = ("#DF4152", "#EAA526", "#189E72", "#F2B83B")
_XMAS_BULB_PALETTE_DARK = ("#FF5B6D", "#FFD25A", "#2FD69E", "#FFE07D")
_XMAS_BULB_PALETTE = _XMAS_BULB_PALETTE_LIGHT
_XMAS_GARLAND_FULL_H = 15
_XMAS_BULB_COUNT = 12


XMAS_FESTIVAL_AUTO_ENABLED = True


def is_christmas_festival_window(now: Optional[datetime] = None) -> bool:
    """判断当前是否处于圣诞节氛围窗口期（每年 12/17～12/26；支持 HOOPCOACH_FESTIVAL=christmas|off 覆盖）。"""
    env_val = str(os.environ.get("HOOPCOACH_FESTIVAL") or "").strip().lower()
    if env_val in ("christmas", "xmas", "on", "1", "true"):
        return True
    if env_val in ("off", "none", "0", "false"):
        return False
    if not XMAS_FESTIVAL_AUTO_ENABLED:
        return False
    dt = now or datetime.now()
    return dt.month == 12 and 17 <= dt.day <= 26


def is_christmas_dismissed_in_prefs(prefs: Optional[dict], now: Optional[datetime] = None) -> bool:
    """检查用户当年是否已在启动器收起圣诞装饰（环境变量强制开启时忽略收起记录）。"""
    env_val = str(os.environ.get("HOOPCOACH_FESTIVAL") or "").strip().lower()
    if env_val in ("christmas", "xmas", "on", "1", "true"):
        return False
    if not isinstance(prefs, dict):
        return False
    dt = now or datetime.now()
    return str(prefs.get("xmas_dismissed_year") or "").strip() == str(dt.year)

_LAUNCHER_PREFS_REL = os.path.join("config", "launcher_ui.json")


def load_launcher_ui_prefs(base_dir: Optional[str] = None) -> dict:
    """读取桌面控制台轻量 UI 偏好（如 Q 版看板娘编号），缺省安全返回空字典。"""
    root = base_dir or pc.BASE_DIR
    path = os.path.join(root, _LAUNCHER_PREFS_REL)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception as exc:
        storage_io.log_throttled_error("win_launcher.load_launcher_ui_prefs", exc, context=path)
        return {}


def save_launcher_ui_prefs(prefs: dict, base_dir: Optional[str] = None) -> None:
    """保存桌面控制台轻量 UI 偏好到 config/launcher_ui.json（原子写 + 节流告警）。"""
    root = base_dir or pc.BASE_DIR
    path = os.path.join(root, _LAUNCHER_PREFS_REL)
    try:
        storage_io.atomic_write_json(path, prefs, indent=2)
    except Exception as exc:
        storage_io.log_throttled_error("win_launcher.save_launcher_ui_prefs", exc, context=path)


def discover_mascot_stickers(base_dir: Optional[str] = None) -> list[dict]:
    """扫描可用的 Q 版篮球少女贴纸素材（优先 heads/q_head_s_*.png，回退 site/q_*.png）。"""
    root = base_dir or pc.BASE_DIR
    found: dict[int, dict] = {}

    head_pattern = os.path.join(root, "data", "hoopgirls", "heads", "q_head_s_*.png")
    for fp in sorted(glob.glob(head_pattern)):
        bn = os.path.basename(fp)
        m = re.match(r"^q_head_s_(\d+)_(.+)\.png$", bn)
        if not m:
            continue
        cid = int(m.group(1))
        name = m.group(2).strip() or MASCOT_FALLBACK_NAMES.get(cid, f"球员{cid}")
        quip = MASCOT_COACH_QUIPS.get(
            cid, _MASCOT_GENERIC_QUIPS[cid % len(_MASCOT_GENERIC_QUIPS)]
        )
        found[cid] = {"char_id": cid, "name": name, "path": fp, "quip": quip}

    if not found:
        fallback_patterns = (
            os.path.join(root, "packaging", "assets", "site", "q_*.png"),
            os.path.join(root, "assets", "site", "q_*.png"),
        )
        for pat in fallback_patterns:
            for fp in sorted(glob.glob(pat)):
                bn = os.path.basename(fp)
                m = re.match(r"^q_(\d+)\.png$", bn)
                if not m:
                    continue
                cid = int(m.group(1))
                name = MASCOT_FALLBACK_NAMES.get(cid, f"球员{cid}")
                quip = MASCOT_COACH_QUIPS.get(
                    cid, _MASCOT_GENERIC_QUIPS[cid % len(_MASCOT_GENERIC_QUIPS)]
                )
                found[cid] = {"char_id": cid, "name": name, "path": fp, "quip": quip}
            if found:
                break

    if not found:
        return []

    featured_rank = {cid: idx for idx, cid in enumerate(MASCOT_FEATURED_IDS)}
    return sorted(
        found.values(),
        key=lambda item: (featured_rank.get(item["char_id"], 9999), item["char_id"]),
    )


def _parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
    """解析 #RRGGBB 为 (r, g, b)，异常时返回深墨蓝兜底。"""
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        return (16, 27, 51)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (16, 27, 51)


def _lerp_hex(c1: str, c2: str, t: float) -> str:
    """在两个 #RRGGBB 颜色间做线性插值（t 裁剪至 [0, 1]）。"""
    u = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = _parse_hex_rgb(c1)
    r2, g2, b2 = _parse_hex_rgb(c2)
    r = int(round(r1 + (r2 - r1) * u))
    g = int(round(g1 + (g2 - g1) * u))
    b = int(round(b1 + (b2 - b1) * u))
    return f"#{r:02X}{g:02X}{b:02X}"


def _darken_hex(hex_color: str, factor: float = 0.88) -> str:
    """将颜色略微压暗，用于按钮按压瞬间的实体阻尼反馈。"""
    r, g, b = _parse_hex_rgb(hex_color)
    f = max(0.0, min(1.0, float(factor)))
    return f"#{int(round(r * f)):02X}{int(round(g * f)):02X}{int(round(b * f)):02X}"


def _ease_out_cubic(t: float) -> float:
    u = max(0.0, min(1.0, float(t)))
    inv = 1.0 - u
    return 1.0 - inv * inv * inv


def _ease_out_back(t: float) -> float:
    u = max(0.0, min(1.0, float(t)))
    c1 = 1.70158
    c3 = c1 + 1.0
    p = u - 1.0
    return 1.0 + c3 * p * p * p + c1 * p * p


DASHBOARD_SUMMARY_DEFAULT_TITLE = "本地网页作战室"
DASHBOARD_SUMMARY_DEFAULT_SUB = "笔记与器材配装 · 战绩走势 · 逐回合复盘"
PREVIEW_DAILY_SUMMARY_TITLE = "模拟战 2/3 · 竞技场 5/5✓"
PREVIEW_DAILY_SUMMARY_SUB = "训练 3 局 · 借器材 3/6 · 笔记 2/6"


def load_daily_memo_structured(
    log_dir: Optional[str] = None,
    base_dir: Optional[str] = None,
    preview_mode: bool = False,
) -> dict:
    """读取今日（05:00 日切）每日备忘结构化进度，供卡片 3 微型进度胶囊与摘要复用。"""
    if preview_mode:
        return {
            "is_live": True,
            "hm_done": 2,
            "hm_target": 3,
            "ar_done": 5,
            "ar_target": 5,
            "edu_runs": 3,
            "eq_done": 3,
            "eq_target": 6,
            "nt_done": 2,
            "nt_target": 6,
            "title": PREVIEW_DAILY_SUMMARY_TITLE,
            "subtitle": PREVIEW_DAILY_SUMMARY_SUB,
        }

    fallback = {
        "is_live": False,
        "hm_done": 0,
        "hm_target": daily_tracker.HOLY_MOUNTAIN_TARGET,
        "ar_done": 0,
        "ar_target": daily_tracker.ARENA_TARGET,
        "edu_runs": 0,
        "eq_done": 0,
        "eq_target": daily_tracker.BORROW_TOTAL_TARGET,
        "nt_done": 0,
        "nt_target": daily_tracker.BORROW_TOTAL_TARGET,
        "title": DASHBOARD_SUMMARY_DEFAULT_TITLE,
        "subtitle": DASHBOARD_SUMMARY_DEFAULT_SUB,
    }

    root_dir = base_dir or pc.BASE_DIR
    cache_file = os.path.join(root_dir, "data", "daily_status.json")
    has_dir = bool(log_dir and os.path.isdir(log_dir))
    if not has_dir and not os.path.isfile(cache_file):
        return fallback

    try:
        prog = daily_tracker.get_daily_progress(
            logs_dir=(log_dir if has_dir else None),
            cache_file=cache_file,
        )
    except Exception:
        return fallback

    if not isinstance(prog, dict):
        return fallback
    if not prog.get("logs_found") and not prog.get("has_manual_override"):
        return fallback

    hm = prog.get("holy_mountain") or {}
    ar = prog.get("arena") or {}
    eq = prog.get("equip_borrow") or {}
    nt = prog.get("note_borrow") or {}

    hm_done = int(hm.get("done") or 0)
    hm_target = int(hm.get("target") or daily_tracker.HOLY_MOUNTAIN_TARGET)
    ar_done = int(ar.get("done") or 0)
    ar_target = int(ar.get("target") or daily_tracker.ARENA_TARGET)
    edu_runs = int(prog.get("edu_runs_today") or 0)
    eq_done = int(eq.get("done") or 0)
    eq_target = int(eq.get("target") or daily_tracker.BORROW_TOTAL_TARGET)
    nt_done = int(nt.get("done") or 0)
    nt_target = int(nt.get("target") or daily_tracker.BORROW_TOTAL_TARGET)

    hm_ok = "✓" if hm_done >= hm_target else ""
    ar_ok = "✓" if ar_done >= ar_target else ""
    title = f"模拟战 {hm_done}/{hm_target}{hm_ok} · 竞技场 {ar_done}/{ar_target}{ar_ok}"
    subtitle = f"训练 {edu_runs} 局 · 借器材 {eq_done}/{eq_target} · 笔记 {nt_done}/{nt_target}"
    return {
        "is_live": True,
        "hm_done": hm_done,
        "hm_target": hm_target,
        "ar_done": ar_done,
        "ar_target": ar_target,
        "edu_runs": edu_runs,
        "eq_done": eq_done,
        "eq_target": eq_target,
        "nt_done": nt_done,
        "nt_target": nt_target,
        "title": title,
        "subtitle": subtitle,
    }


def load_daily_memo_summary(
    log_dir: Optional[str] = None,
    base_dir: Optional[str] = None,
    preview_mode: bool = False,
) -> tuple[str, str]:
    """读取今日（05:00 日切）每日备忘进度，生成卡片 3 作战室入口条两行摘要。

    - preview_mode 下零写盘零扫日志，直接返回演示进度；
    - 正常模式下复用 daily_tracker 与 data/daily_status.json 共享增量缓存与手动补记；
    - 未绑定有效目录且无当日补记时，回退冷启动引导语。
    """
    info = load_daily_memo_structured(
        log_dir=log_dir,
        base_dir=base_dir,
        preview_mode=preview_mode,
    )
    return (info["title"], info["subtitle"])


class _PreviewDummyHUD:
    """本地控制台预览模式（--preview）用的零副作用 HUD 替身，不创建 Win32 悬浮窗。"""

    def __init__(self, strategy=None, diegetic_mode: bool = True, hud_config: Optional[dict] = None) -> None:
        self.strategy = strategy
        self.diegetic_mode = bool(diegetic_mode)
        self.hud_config = dict(hud_config or {})
        self.user_enabled = True
        self.follow_game_focus = True
        self.on_diegetic_changed_cb = None
        self.on_positions_changed_cb = None
        self._last_game_rect = None
        self._last_turn_scored = None
        self._last_wk_adv = None
        self._last_story_adv = None
        self._last_skill_evals = None

    def set_user_enabled(self, enabled: bool) -> None:
        self.user_enabled = bool(enabled)

    def set_diegetic_mode(self, want_diegetic: bool) -> bool:
        self.diegetic_mode = bool(want_diegetic)
        return self.diegetic_mode

    def set_follow_game_focus(self, val: bool) -> None:
        self.follow_game_focus = bool(val)

    def set_hud_config(self, cfg: dict, state=None) -> None:
        self.hud_config = dict(cfg or {})

    def reset_position(self) -> None:
        return None

    def get_diagnostic_context(self) -> dict:
        return {"preview_mode": True, "diegetic_mode": self.diegetic_mode}

    def refresh_scene_overlay(self, state=None) -> None:
        return None

    def render_note_selection(self, *args, **kwargs) -> None:
        return None

    def render_skill_choice(self, *args, **kwargs) -> None:
        return None

    def render_story_choice(self, *args, **kwargs) -> None:
        return None

    def render_weekend_advice(self, *args, **kwargs) -> None:
        return None

    def render_turn(self, *args, **kwargs) -> None:
        return None

    def show_rainbow_toast(self, *args, **kwargs) -> None:
        return None

    def close_cleanly(self, quit_main_loop: bool = False) -> None:
        return None


def render_mascot_sticker_image(
    img_path: str,
    size: int = 44,
    hover: bool = False,
    bg_hex: str = "#FFFFFF",
    content_scale: float = 1.0,
    santa_hat: bool = False,
    theme: Optional[dict] = None,
):
    """用 Pillow 2× 超采样渲染带墨蓝硬边与漫画阴影的圆角 Q 版贴纸（缺库/缺图返回 None）。"""
    if not img_path or not os.path.isfile(img_path):
        return None
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return None

    try:
        pal = theme if isinstance(theme, dict) else THEME
        scale = 2
        offset = 2 if size <= 50 else max(2, int(round(size * 0.05)))
        out_w = size + offset
        out_h = size + offset
        w2, h2 = out_w * scale, out_h * scale
        s2 = size * scale
        off2 = offset * scale
        rad2 = max(8 * scale, int(round(size * 0.25 * scale)))
        border_w = max(2 * scale, int(round(size * 0.05 * scale)))

        bg_r, bg_g, bg_b = _parse_hex_rgb(bg_hex)
        dark_bg = (bg_r * 0.299 + bg_g * 0.587 + bg_b * 0.114) < 128

        canvas = Image.new("RGBA", (w2, h2), bg_hex)
        draw = ImageDraw.Draw(canvas)

        # 硬边漫画偏移阴影（深色顶栏加深衬托，亮色底保持深墨蓝）
        shadow_col = "#050A15" if dark_bg else "#101B33"
        draw.rounded_rectangle(
            [off2, off2, off2 + s2 - 1, off2 + s2 - 1],
            radius=rad2,
            fill=shadow_col,
        )

        # 圆角底色
        if dark_bg:
            fill_bg = "#362A14" if hover else "#1E2D4A"
        else:
            fill_bg = pal.get("gold_soft", "#FFF6DB") if hover else pal.get("well", "#EAF1FF")
        draw.rounded_rectangle(
            [0, 0, s2 - 1, s2 - 1],
            radius=rad2,
            fill=fill_bg,
        )

        # 头像等比缩放并按圆角裁剪贴入
        inner_pad = border_w + 1
        inner_box = s2 - inner_pad * 2
        with Image.open(img_path) as raw:
            avatar = raw.convert("RGBA")
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        # 适度放大 8% 让 Q 版头部更饱满可爱
        crop_s = int(inner_box * 1.08)
        avatar = avatar.resize((crop_s, crop_s), resample)
        dx = (crop_s - inner_box) // 2
        dy = max(0, int((crop_s - inner_box) * 0.35))
        avatar_cropped = avatar.crop((dx, dy, dx + inner_box, dy + inner_box))

        mask = Image.new("L", (inner_box, inner_box), 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, inner_box - 1, inner_box - 1],
            radius=max(4, rad2 - inner_pad),
            fill=255,
        )
        tile = Image.new("RGBA", (inner_box, inner_box), (0, 0, 0, 0))
        tile.paste(avatar_cropped, (0, 0), mask)
        canvas.alpha_composite(tile, (inner_pad, inner_pad))

        # 清晰描边：深墨蓝顶栏上用柔蓝白/冠军金提亮徽章轮廓，亮底保留深墨蓝/宝蓝
        if dark_bg:
            stroke_col = pal.get("gold", "#FFC42E") if hover else "#7FA7F5"
        else:
            stroke_col = pal.get("blue", "#1B5BFF") if hover else "#101B33"
        draw.rounded_rectangle(
            [0, 0, s2 - 1, s2 - 1],
            radius=rad2,
            outline=stroke_col,
            width=border_w,
        )

        # 圣诞彩蛋：贴纸右上角斜戴漫画硬边迷你圣诞帽（固定深墨轮廓 + 蓬松云朵绒边，日/夜双态皆通透立体）
        if santa_hat:
            hat_ink = "#18243D"
            hat_sc = max(1.0, float(size) / 40.0)
            lw = max(2, int(round(1.45 * scale * hat_sc)))
            # 红帽身（右上轻巧斜扣，曲线圆润不压人物眉眼）
            hat_poly = [
                (int(s2 * 0.47), int(s2 * 0.22)),
                (int(s2 * 0.56), int(s2 * 0.09)),
                (int(s2 * 0.68), int(s2 * 0.03)),
                (int(s2 * 0.82), int(s2 * 0.04)),
                (int(s2 * 0.92), int(s2 * 0.12)),
                (int(s2 * 0.94), int(s2 * 0.23)),
                (int(s2 * 0.86), int(s2 * 0.35)),
            ]
            draw.polygon(hat_poly, fill="#E03748")
            # 帽身下半微暗折影，增加布料体积感
            shade_poly = [
                (int(s2 * 0.52), int(s2 * 0.23)),
                (int(s2 * 0.85), int(s2 * 0.34)),
                (int(s2 * 0.93), int(s2 * 0.22)),
                (int(s2 * 0.77), int(s2 * 0.22)),
            ]
            draw.polygon(shade_poly, fill="#BC2335")
            # 左上柔亮高光弧
            draw.line(
                [
                    (int(s2 * 0.57), int(s2 * 0.14)),
                    (int(s2 * 0.70), int(s2 * 0.08)),
                    (int(s2 * 0.82), int(s2 * 0.10)),
                ],
                fill="#FF96A0",
                width=max(2, int(round(1.15 * scale))),
                joint="curve",
            )
            draw.line(hat_poly + [hat_poly[0]], fill=hat_ink, width=lw, joint="curve")

            # 蓬松云朵白绒帽檐（5 团重叠小圆外描墨边 + 内填暖白，彻底告别硬直条）
            puff_specs = (
                (0.47, 0.23, 0.068),
                (0.56, 0.26, 0.072),
                (0.66, 0.29, 0.074),
                (0.76, 0.32, 0.072),
                (0.85, 0.35, 0.068),
            )
            pad_out = max(2, int(round(1.45 * scale)))
            for px_f, py_f, pr_f in puff_specs:
                pcx, pcy, pr = int(s2 * px_f), int(s2 * py_f), int(round(s2 * pr_f))
                draw.ellipse(
                    [pcx - pr - pad_out, pcy - pr - pad_out, pcx + pr + pad_out, pcy + pr + pad_out],
                    fill=hat_ink,
                )
            for px_f, py_f, pr_f in puff_specs:
                pcx, pcy, pr = int(s2 * px_f), int(s2 * py_f), int(round(s2 * pr_f))
                draw.ellipse([pcx - pr, pcy - pr, pcx + pr, pcy + pr], fill="#E7ECF5")
                draw.ellipse(
                    [pcx - pr + 1, pcy - pr, pcx + pr, pcy + pr - max(2, scale)],
                    fill="#FFFDF8",
                )

            # 右侧俏皮白毛球（饱满圆润 + 极轻暖灰底影 + 纯白高光）
            pr = int(round(s2 * 0.088))
            pcx, pcy = int(s2 * 0.91), int(s2 * 0.23)
            draw.ellipse(
                [pcx - pr, pcy - pr, pcx + pr, pcy + pr],
                fill="#FFFDF8",
                outline=hat_ink,
                width=lw,
            )
            draw.ellipse(
                [pcx - int(pr * 0.52), pcy - int(pr * 0.55), pcx + int(pr * 0.1), pcy + int(pr * 0.08)],
                fill="#FFFFFF",
            )

        out_img = canvas.resize((out_w, out_h), resample).convert("RGB")
        c_scale = max(0.80, min(1.14, float(content_scale)))
        if abs(c_scale - 1.0) > 0.005:
            frame = Image.new("RGB", (out_w, out_h), bg_hex)
            nw = max(8, int(round(out_w * c_scale)))
            nh = max(8, int(round(out_h * c_scale)))
            scaled = out_img.resize((nw, nh), resample)
            px = (out_w - nw) // 2
            py = (out_h - nh) // 2
            frame.paste(scaled, (px, py))
            return frame
        return out_img
    except Exception:
        return None


def render_xmas_garland_image(
    width: int,
    height: int,
    bulb_lit: list[bool],
    *,
    is_dark: bool,
    bg_hex: str,
):
    """用 Pillow 2× 超采样渲染克制精致的顶栏冬日仙女灯丝（4 拱对称水滴灯 + 高斯零裁边柔光）。"""
    iw = max(120, int(width))
    ih = int(height)
    if ih <= 1:
        return None
    try:
        from PIL import Image, ImageDraw, ImageFilter  # type: ignore
    except Exception:
        return None

    try:
        scale = 2
        w2, h2 = iw * scale, ih * scale
        img = Image.new("RGBA", (w2, h2), bg_hex)

        # 舒缓 4 拱对称细灯丝（按实际画布高度相对 15px 基准等比缩放，适配 100%~200% HiDPI）
        hs = max(0.8, float(ih) / float(_XMAS_GARLAND_FULL_H))
        seg_count = 4
        seg_w = w2 / float(seg_count)
        wire_pts: list[tuple[float, float]] = []
        steps_per_seg = 24
        y_top = min(2.8 * hs, max(1.0, h2 * 0.09))
        max_sag = min(max(2.0 * hs, h2 - 19.0 * hs), 6.4 * hs)
        for s in range(seg_count):
            x0 = s * seg_w
            for st in range(steps_per_seg + (1 if s == seg_count - 1 else 0)):
                u = st / float(steps_per_seg)
                px = x0 + u * seg_w
                arch = 4.0 * u * (1.0 - u)
                py = y_top + arch * max_sag
                wire_pts.append((px, py))

        wire_layer = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        wdraw = ImageDraw.Draw(wire_layer)
        wire_rgba = (94, 126, 178, 175) if is_dark else (148, 168, 200, 200)
        if len(wire_pts) >= 2:
            wdraw.line(wire_pts, fill=wire_rgba, width=max(1, int(round(1.0 * scale * hs))), joint="curve")
        img = Image.alpha_composite(img, wire_layer)

        # 对称分布的纤巧水滴仙女灯（12 颗默认按 4 拱 × 每拱 u=0.22/0.50/0.78 排布）
        bulb_n = max(1, len(bulb_lit))
        palette = _XMAS_BULB_PALETTE_DARK if is_dark else _XMAS_BULB_PALETTE_LIGHT
        glow_layer = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        gdraw = ImageDraw.Draw(glow_layer)
        bulb_layer = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
        bdraw = ImageDraw.Draw(bulb_layer)

        cap_col = (156, 134, 92, 230) if is_dark else (168, 138, 86, 230)
        off_fill = (42, 58, 92, 215) if is_dark else (218, 228, 244, 225)
        off_out = (70, 94, 140, 220) if is_dark else (178, 194, 220, 220)

        bulb_xs: list[float] = []
        if bulb_n == seg_count * 3:
            for s in range(seg_count):
                for local_u in (0.22, 0.50, 0.78):
                    bulb_xs.append((s + local_u) * seg_w)
        else:
            for i in range(bulb_n):
                bulb_xs.append((i + 0.5) * (w2 / float(bulb_n)))

        bulb_out_w = max(1, int(round(1.0 * hs)))
        for i, bx in enumerate(bulb_xs):
            local_u = (bx % seg_w) / seg_w
            arch = 4.0 * local_u * (1.0 - local_u)
            wire_y = y_top + arch * max_sag
            by = min(h2 - 7.6 * hs, wire_y + 4.8 * hs)
            lit = bool(bulb_lit[i])

            # 迷你古铜金小灯座
            bdraw.rounded_rectangle(
                [bx - 1.9 * hs, wire_y - 0.5 * hs, bx + 1.9 * hs, wire_y + 2.2 * hs],
                radius=max(1, int(round(1.0 * hs))),
                fill=cap_col,
            )

            rx = 3.1 * hs
            ry = 4.0 * hs
            if lit:
                col_hex = palette[i % len(palette)]
                cr, cg, cb = _parse_hex_rgb(col_hex)
                if is_dark:
                    gdraw.ellipse([bx - 7.2 * hs, by - 6.8 * hs, bx + 7.2 * hs, by + 7.2 * hs], fill=(cr, cg, cb, 140))
                    gdraw.ellipse([bx - 4.0 * hs, by - 4.0 * hs, bx + 4.0 * hs, by + 4.2 * hs], fill=(255, 245, 220, 90))
                    bdraw.ellipse(
                        [bx - rx, by - ry, bx + rx, by + ry],
                        fill=(cr, cg, cb, 255),
                        outline=(255, 248, 232, 130),
                        width=bulb_out_w,
                    )
                    bdraw.ellipse(
                        [bx - 1.3 * hs, by - 2.0 * hs, bx + 0.9 * hs, by + 0.3 * hs],
                        fill=(255, 252, 242, 235),
                    )
                else:
                    gdraw.ellipse([bx - 6.0 * hs, by - 5.6 * hs, bx + 6.0 * hs, by + 6.0 * hs], fill=(cr, cg, cb, 64))
                    dr, dg, db = _parse_hex_rgb(_darken_hex(col_hex, 0.78))
                    bdraw.ellipse(
                        [bx - rx, by - ry, bx + rx, by + ry],
                        fill=(cr, cg, cb, 248),
                        outline=(dr, dg, db, 155),
                        width=bulb_out_w,
                    )
                    bdraw.ellipse(
                        [bx - 1.3 * hs, by - 2.0 * hs, bx + 0.7 * hs, by - 0.1 * hs],
                        fill=(255, 255, 255, 225),
                    )
            else:
                bdraw.ellipse(
                    [bx - rx, by - ry, bx + rx, by + ry],
                    fill=off_fill,
                    outline=off_out,
                    width=bulb_out_w,
                )

        # 统一高斯柔光模糊 + 上下边缘平滑渐隐，彻底杜绝光晕平切边
        glow_blur = (3.6 if is_dark else 2.4) * hs
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(radius=glow_blur))
        if h2 >= 12:
            fade_h = min(max(6, int(round(6 * hs))), h2 // 4)
            g_alpha = glow_layer.split()[3]
            px = g_alpha.load()
            if px is not None:
                for yy in range(fade_h):
                    fac = yy / float(fade_h)
                    for xx in range(w2):
                        px[xx, yy] = int(px[xx, yy] * fac)
                        px[xx, h2 - 1 - yy] = int(px[xx, h2 - 1 - yy] * fac)
                glow_layer.putalpha(g_alpha)

        img = Image.alpha_composite(img, glow_layer)
        img = Image.alpha_composite(img, bulb_layer)
        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        return img.resize((iw, ih), resample).convert("RGB")
    except Exception:
        return None


# ======================================================================
# 2× 超采样真圆角与自绘轻控件底座（Pillow 缺失时自动平滑降级原生 Tk）
# ======================================================================

_ROUNDED_PIL_CACHE: OrderedDict = OrderedDict()
_ROUNDED_PIL_CACHE_MAX = 360


def _draw_vector_icon_2x(draw, icon_name: str, cx: float, cy: float, size2: float, color: str) -> None:
    """在 2× 超采样画布上绘制清晰干练的小矢量图标，彻底告别模糊黑白 Emoji。"""
    if not icon_name:
        return
    r = size2 * 0.5
    lw = max(2, int(round(size2 * 0.135)))
    if icon_name == "arrow_ur":
        x0, y0 = cx - r * 0.62, cy + r * 0.62
        x1, y1 = cx + r * 0.64, cy - r * 0.64
        draw.line([(x0, y0), (x1, y1)], fill=color, width=lw)
        arm = r * 0.72
        draw.line([(x1 - arm, y1), (x1, y1), (x1, y1 + arm)], fill=color, width=lw, joint="curve")
    elif icon_name == "camera":
        bw, bh = r * 1.62, r * 1.18
        top_y = cy - bh * 0.44
        bot_y = cy + bh * 0.58
        draw.rounded_rectangle(
            [cx - bw * 0.5, top_y, cx + bw * 0.5, bot_y],
            radius=max(3, int(round(size2 * 0.16))),
            outline=color,
            width=lw,
        )
        # 顶部取景器小凸起
        tw = bw * 0.34
        th = bh * 0.22
        draw.rounded_rectangle(
            [cx - tw * 0.5, top_y - th * 0.78, cx + tw * 0.5, top_y + lw * 0.4],
            radius=max(2, int(round(size2 * 0.08))),
            fill=color,
        )
        # 镜头圆环
        lr = r * 0.34
        lcy = (top_y + bot_y) * 0.52
        draw.ellipse([cx - lr, lcy - lr, cx + lr, lcy + lr], outline=color, width=lw)
    elif icon_name == "stop":
        sr = r * 0.56
        draw.rounded_rectangle(
            [cx - sr, cy - sr, cx + sr, cy + sr],
            radius=max(2, int(round(size2 * 0.12))),
            fill=color,
        )
    elif icon_name == "refresh":
        rr = r * 0.66
        draw.arc(
            [cx - rr, cy - rr, cx + rr, cy + rr],
            start=35,
            end=325,
            fill=color,
            width=lw,
        )
        # 右上角顺时针小箭头
        ax = cx + rr * 0.82
        ay = cy - rr * 0.56
        ah = r * 0.36
        draw.polygon(
            [(ax + ah * 0.25, ay + ah * 0.55), (ax + ah * 0.55, ay - ah * 0.65), (ax - ah * 0.70, ay - ah * 0.05)],
            fill=color,
        )
    elif icon_name == "trophy":
        # 简约高脚奖杯轮廓
        cw = r * 0.62
        top_y = cy - r * 0.68
        mid_y = cy + r * 0.08
        bot_y = cy + r * 0.68
        draw.rounded_rectangle(
            [cx - cw, top_y, cx + cw, mid_y + r * 0.10],
            radius=max(3, int(round(r * 0.38))),
            outline=color,
            width=lw,
        )
        # 左右小耳
        ear_r = r * 0.28
        draw.arc([cx - cw - ear_r * 1.4, top_y + r * 0.12, cx - cw + ear_r * 0.4, mid_y - r * 0.02], 90, 270, fill=color, width=lw)
        draw.arc([cx + cw - ear_r * 0.4, top_y + r * 0.12, cx + cw + ear_r * 1.4, mid_y - r * 0.02], 270, 90, fill=color, width=lw)
        # 杯脚与底座
        draw.line([(cx, mid_y + r * 0.10), (cx, bot_y)], fill=color, width=lw)
        draw.line([(cx - r * 0.46, bot_y), (cx + r * 0.46, bot_y)], fill=color, width=lw)
    elif icon_name == "bolt":
        # 锐利爆发力闪电图标（实战优先）
        pts = [
            (cx + r * 0.14, cy - r * 0.78),
            (cx - r * 0.54, cy + r * 0.08),
            (cx - r * 0.02, cy + r * 0.08),
            (cx - r * 0.18, cy + r * 0.78),
            (cx + r * 0.54, cy - r * 0.10),
            (cx + r * 0.04, cy - r * 0.10),
        ]
        draw.polygon(pts, fill=color)
    elif icon_name == "chevron_down":
        dx = r * 0.58
        dy = r * 0.32
        draw.line(
            [(cx - dx, cy - dy * 0.55), (cx, cy + dy * 0.85), (cx + dx, cy - dy * 0.55)],
            fill=color,
            width=lw,
            joint="curve",
        )
    elif icon_name == "check":
        pts = [
            (cx - r * 0.56, cy + r * 0.02),
            (cx - r * 0.14, cy + r * 0.48),
            (cx + r * 0.62, cy - r * 0.44),
        ]
        draw.line(pts, fill=color, width=max(2, int(round(lw * 1.1))), joint="curve")
    elif icon_name == "check_circle_on":
        cr = r * 0.76
        draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], fill=color)
        pts = [
            (cx - cr * 0.44, cy + cr * 0.02),
            (cx - cr * 0.10, cy + cr * 0.36),
            (cx + cr * 0.46, cy - cr * 0.32),
        ]
        draw.line(pts, fill="#FFFFFF", width=max(2, int(round(size2 * 0.14))), joint="curve")
    elif icon_name == "check_circle_off":
        cr = r * 0.74
        draw.ellipse([cx - cr, cy - cr, cx + cr, cy + cr], outline=color, width=lw)
    elif icon_name == "folder":
        bw, bh = r * 1.56, r * 1.18
        x0, x1 = cx - bw * 0.5, cx + bw * 0.5
        y0, y1 = cy - bh * 0.44, cy + bh * 0.56
        draw.rounded_rectangle(
            [x0, y0, x1, y1],
            radius=max(2, int(round(size2 * 0.13))),
            outline=color,
            width=lw,
        )
        draw.line([(x0 + lw * 0.5, y0 - bh * 0.14), (x0 + bw * 0.44, y0 - bh * 0.14)], fill=color, width=lw)


def _render_rounded_box_pil(
    w: int,
    h: int,
    *,
    radius: int = 10,
    fill: str = "#FFFFFF",
    outline: Optional[str] = None,
    outline_w: float = 1.0,
    outer_bg: str = "#F5F8FF",
    shadow_color: Optional[str] = None,
    shadow_dx: int = 0,
    shadow_dy: int = 0,
    icon: Optional[str] = None,
    icon_color: Optional[str] = None,
    icon_cx: Optional[float] = None,
    icon_cy: Optional[float] = None,
    icon_size: int = 12,
):
    """用 Pillow 2× 超采样生成抗锯齿真圆角背景图（可选水平/垂直偏移阴影与内嵌矢量图标）。"""
    iw = max(4, int(w))
    ih = max(4, int(h))
    sh_dx = max(0, int(shadow_dx)) if shadow_color else 0
    sh_dy = max(0, int(shadow_dy)) if shadow_color else 0
    rad = max(0, min(int(radius), (ih - sh_dy) // 2, (iw - sh_dx) // 2))
    ow_f = round(max(0.0, float(outline_w)), 2)
    key = (
        iw,
        ih,
        rad,
        str(fill),
        str(outline or ""),
        ow_f,
        str(outer_bg),
        str(shadow_color or ""),
        sh_dx,
        sh_dy,
        str(icon or ""),
        str(icon_color or ""),
        round(float(icon_cx), 1) if icon_cx is not None else None,
        round(float(icon_cy), 1) if icon_cy is not None else None,
        int(icon_size),
    )
    cached = _ROUNDED_PIL_CACHE.get(key)
    if cached is not None:
        _ROUNDED_PIL_CACHE.move_to_end(key)
        return cached
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return None
    try:
        scale = 2
        w2, h2 = iw * scale, ih * scale
        rad2 = rad * scale
        sh_dx2 = sh_dx * scale
        sh_dy2 = sh_dy * scale
        img = Image.new("RGBA", (w2, h2), outer_bg)
        draw = ImageDraw.Draw(img)

        if shadow_color and (sh_dx2 > 0 or sh_dy2 > 0):
            draw.rounded_rectangle(
                [sh_dx2, sh_dy2, w2 - 1, h2 - 1],
                radius=rad2,
                fill=shadow_color,
            )

        body_right = w2 - 1 - sh_dx2
        body_bot = h2 - 1 - sh_dy2
        ow2 = max(1, int(round(ow_f * scale))) if outline and ow_f > 0 else 0
        draw.rounded_rectangle(
            [0, 0, body_right, body_bot],
            radius=rad2,
            fill=fill,
            outline=(outline if ow2 > 0 else None),
            width=ow2,
        )

        if icon:
            icx = (float(icon_cx) if icon_cx is not None else ((iw - sh_dx) * 0.5)) * scale
            icy = (float(icon_cy) if icon_cy is not None else ((ih - sh_dy) * 0.5)) * scale
            _draw_vector_icon_2x(draw, icon, icx, icy, float(icon_size * scale), icon_color or "#101B33")

        resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
        out = img.resize((iw, ih), resample).convert("RGB")
        _ROUNDED_PIL_CACHE[key] = out
        if len(_ROUNDED_PIL_CACHE) > _ROUNDED_PIL_CACHE_MAX:
            _ROUNDED_PIL_CACHE.popitem(last=False)
        return out
    except Exception:
        return None


def _attach_rounded_bg(
    frame: tk.Frame,
    *,
    radius: int = 12,
    fill: str = "#FFFFFF",
    outline: Optional[str] = None,
    outline_w: float = 1.0,
    outer_bg: str = "#F5F8FF",
    shadow_color: Optional[str] = None,
    shadow_dx: int = 0,
    shadow_dy: int = 0,
):
    """给任意 Tk Frame 铺设 2× 超采样抗锯齿真圆角背景（不干扰原有 pack 尺寸测量）。"""
    cfg = {
        "radius": radius,
        "fill": fill,
        "outline": outline,
        "outline_w": outline_w,
        "outer_bg": outer_bg,
        "shadow_color": shadow_color,
        "shadow_dx": shadow_dx,
        "shadow_dy": shadow_dy,
    }
    state = {"last_key": None, "photo": None}
    bg_lbl = tk.Label(frame, bg=outer_bg, bd=0, highlightthickness=0)
    bg_lbl.place(x=0, y=0, relwidth=1.0, relheight=1.0)
    bg_lbl.lower()

    def _redraw(_event=None, force: bool = False) -> None:
        try:
            w = int(frame.winfo_width())
            h = int(frame.winfo_height())
        except Exception:
            return
        if w < 8 or h < 8:
            return
        rkey = (
            w,
            h,
            cfg["radius"],
            cfg["fill"],
            cfg["outline"],
            cfg["outline_w"],
            cfg["outer_bg"],
            cfg["shadow_color"],
            cfg["shadow_dx"],
            cfg["shadow_dy"],
        )
        if not force and state["last_key"] == rkey:
            return
        pil_im = _render_rounded_box_pil(
            w,
            h,
            radius=cfg["radius"],
            fill=cfg["fill"],
            outline=cfg["outline"],
            outline_w=cfg["outline_w"],
            outer_bg=cfg["outer_bg"],
            shadow_color=cfg["shadow_color"],
            shadow_dx=cfg["shadow_dx"],
            shadow_dy=cfg["shadow_dy"],
        )
        photo = _pil_to_tk_photo(pil_im) if pil_im is not None else None
        if photo is not None:
            state["photo"] = photo
            state["last_key"] = rkey
            try:
                bg_lbl.configure(image=photo, bg=cfg["outer_bg"])
            except Exception:
                pass
        else:
            # 缺 Pillow 时静默降级为清晰细边框原生 Frame
            try:
                bg_lbl.place_forget()
                frame.configure(
                    bg=cfg["fill"],
                    highlightbackground=cfg["outline"] or cfg["fill"],
                    highlightthickness=max(1, int(round(cfg["outline_w"]))) if cfg["outline"] else 0,
                )
            except Exception:
                pass

    def _update_style(**new_opts) -> None:
        cfg.update(new_opts)
        _redraw(force=True)

    frame.bind("<Configure>", _redraw, add="+")
    frame._rounded_bg_label = bg_lbl  # type: ignore[attr-defined]
    frame._update_rounded_bg = _update_style  # type: ignore[attr-defined]
    return _update_style


class _PillButton(tk.Canvas if tk is not None else object):
    """2× 超采样真圆角自绘按钮（支持矢量图标、悬停/按压手感与原生 tk.Button 兼容接口）。"""

    def __init__(
        self,
        parent,
        *,
        text: str = "",
        command=None,
        font=None,
        outer_bg: str = "#FFFFFF",
        bg: str = "#EFF4FF",
        hover_bg: Optional[str] = None,
        press_bg: Optional[str] = None,
        fg: str = "#101B33",
        hover_fg: Optional[str] = None,
        border: Optional[str] = None,
        hover_border: Optional[str] = None,
        border_w: int = 1,
        radius: int = 8,
        padx: int = 12,
        pady: int = 6,
        min_width: int = 0,
        height: Optional[int] = None,
        icon: Optional[str] = None,
        icon_side: str = "left",
        icon_size: int = 12,
        icon_color: Optional[str] = None,
        align: str = "center",
        disabled_bg: str = "#E6ECF5",
        disabled_fg: str = "#93A3BE",
        state: str = "normal",
    ) -> None:
        self._parent_ref = parent
        self._text = str(text)
        self._command = command
        self._font = font or (FONT_FAMILY, 9, "bold")
        self._outer_bg = outer_bg
        self._bg = bg
        self._hover_bg = hover_bg or _darken_hex(bg, 0.94)
        self._press_bg = press_bg or _darken_hex(self._hover_bg, 0.92)
        self._fg = fg
        self._hover_fg = hover_fg
        self._border = border
        self._hover_border = hover_border
        self._border_w = int(border_w)
        self._radius = int(radius)
        self._padx = int(padx)
        self._pady = int(pady)
        self._min_width = int(min_width)
        self._fixed_height = height
        self._icon = icon
        self._icon_side = icon_side
        self._icon_size = int(icon_size)
        self._icon_color = icon_color
        self._align = align
        self._disabled_bg = disabled_bg
        self._disabled_fg = disabled_fg
        self._state = state
        self._hovered = False
        self._pressed = False
        self._photo_ref = None
        self._last_draw_key = None

        req_w, req_h = self._measure_natural_size()
        super().__init__(
            parent,
            width=req_w,
            height=req_h,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2" if state != "disabled" else "",
        )
        self.bind("<Configure>", self._on_configure, add="+")
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        self.bind("<ButtonPress-1>", self._on_press, add="+")
        self.bind("<ButtonRelease-1>", self._on_release, add="+")
        self._redraw(force=True)

    def _icon_gap_px(self) -> int:
        if not (self._icon and self._text):
            return 0
        return max(4, int(round(self._icon_size * 0.5)))

    def _measure_natural_size(self) -> tuple[int, int]:
        tw, th = len(self._text) * 11, 16
        if tkfont is not None:
            try:
                fobj = tkfont.Font(root=self._parent_ref, font=self._font)
                tw = int(fobj.measure(self._text)) if self._text else 0
                th = max(13, int(fobj.metrics("linespace")))
            except Exception:
                pass
        icon_extra = (self._icon_size + self._icon_gap_px()) if self._icon else 0
        w = max(self._min_width, tw + icon_extra + self._padx * 2)
        border_extra = (self._border_w * 2) if self._border else 0
        min_content_h = max(th, self._icon_size if self._icon else 0) + self._pady * 2 + border_extra
        if self._fixed_height is not None:
            h = max(int(self._fixed_height), min_content_h)
        else:
            h = max(24, min_content_h)
        return max(16, w), max(18, h)

    def _on_configure(self, _event=None) -> None:
        self._redraw()

    def _on_enter(self, _event=None) -> None:
        if self._state == "disabled":
            return
        self._hovered = True
        self._redraw()

    def _on_leave(self, _event=None) -> None:
        self._hovered = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _event=None) -> None:
        if self._state == "disabled":
            return
        self._pressed = True
        self._redraw()

    def _on_release(self, event=None) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if self._state == "disabled":
            self._redraw()
            return
        inside = self._hovered
        if event is not None:
            try:
                w = max(1, int(self.winfo_width()))
                h = max(1, int(self.winfo_height()))
                inside = (0 <= event.x <= w) and (0 <= event.y <= h)
            except Exception:
                pass
        self._hovered = inside
        self._redraw()
        if was_pressed and inside and callable(self._command):
            self._command()

    def _current_visual(self) -> tuple[str, str, Optional[str], str]:
        if self._state == "disabled":
            return (self._disabled_bg, self._disabled_fg, self._border, self._disabled_fg)
        if self._pressed:
            fg = self._hover_fg or self._fg
            bd = self._hover_border or self._border
            return (self._press_bg, fg, bd, self._icon_color or fg)
        if self._hovered:
            fg = self._hover_fg or self._fg
            bd = self._hover_border or self._border
            return (self._hover_bg, fg, bd, self._icon_color or fg)
        return (self._bg, self._fg, self._border, self._icon_color or self._fg)

    def _redraw(self, force: bool = False) -> None:
        try:
            w = int(self.winfo_width())
            h = int(self.winfo_height())
        except Exception:
            return
        if w <= 2 or h <= 2:
            w, h = self._measure_natural_size()
        fill, fg, bd, ic_col = self._current_visual()

        tw = 0
        if self._text and tkfont is not None:
            try:
                tw = int(tkfont.Font(root=self, font=self._font).measure(self._text))
            except Exception:
                tw = len(self._text) * 10
        icon_w = self._icon_size if self._icon else 0
        gap = self._icon_gap_px()

        icon_cx = None
        if self._align == "left":
            if self._icon and self._icon_side == "right":
                text_anchor = "w"
                text_x = float(self._padx)
                icon_cx = float(w - self._padx - icon_w * 0.5)
            elif self._icon and self._icon_side == "left":
                text_anchor = "w"
                icon_cx = float(self._padx + icon_w * 0.5)
                text_x = float(self._padx + icon_w + gap)
            else:
                text_anchor = "w"
                text_x = float(self._padx)
        else:
            total_w = tw + icon_w + gap
            start_x = (w - total_w) * 0.5
            text_anchor = "w"
            if self._icon and self._icon_side == "right":
                text_x = start_x
                icon_cx = start_x + tw + gap + icon_w * 0.5
            elif self._icon and self._icon_side == "left":
                icon_cx = start_x + icon_w * 0.5
                text_x = start_x + icon_w + gap
            else:
                text_anchor = "center"
                text_x = w * 0.5

        dkey = (
            w,
            h,
            self._text,
            fill,
            fg,
            bd,
            self._border_w,
            self._radius,
            self._outer_bg,
            self._icon,
            ic_col,
            round(icon_cx, 1) if icon_cx is not None else None,
            self._font,
        )
        if not force and self._last_draw_key == dkey:
            return
        self._last_draw_key = dkey

        try:
            self.delete("all")
            pil_im = _render_rounded_box_pil(
                w,
                h,
                radius=self._radius,
                fill=fill,
                outline=bd,
                outline_w=self._border_w,
                outer_bg=self._outer_bg,
                icon=self._icon,
                icon_color=ic_col,
                icon_cx=icon_cx,
                icon_cy=h * 0.5,
                icon_size=self._icon_size,
            )
            photo = _pil_to_tk_photo(pil_im) if pil_im is not None else None
            if photo is not None:
                self._photo_ref = photo
                self.create_image(0, 0, anchor="nw", image=photo)
            else:
                self.create_rectangle(
                    0,
                    0,
                    w - 1,
                    h - 1,
                    fill=fill,
                    outline=(bd or fill),
                    width=(self._border_w if bd else 0),
                )
            if self._text:
                self.create_text(
                    text_x,
                    h * 0.5,
                    text=self._text,
                    fill=fg,
                    font=self._font,
                    anchor=text_anchor,
                )
        except Exception:
            pass

    def configure(self, cnf=None, **kw):
        opts = dict(cnf or {})
        opts.update(kw)
        need_redraw = False
        need_resize = False
        if "text" in opts:
            self._text = str(opts.pop("text"))
            need_redraw = True
            need_resize = True
        if "command" in opts:
            self._command = opts.pop("command")
        if "bg" in opts:
            new_bg = opts.pop("bg")
            self._bg = new_bg
            if "hover_bg" not in opts and "activebackground" not in opts:
                self._hover_bg = _darken_hex(new_bg, 0.93)
                self._press_bg = _darken_hex(self._hover_bg, 0.92)
            need_redraw = True
        if "hover_bg" in opts:
            self._hover_bg = opts.pop("hover_bg")
            self._press_bg = _darken_hex(self._hover_bg, 0.92)
            need_redraw = True
        if "activebackground" in opts:
            self._hover_bg = opts.pop("activebackground")
            self._press_bg = _darken_hex(self._hover_bg, 0.92)
            need_redraw = True
        if "press_bg" in opts:
            self._press_bg = opts.pop("press_bg")
            need_redraw = True
        if "fg" in opts:
            self._fg = opts.pop("fg")
            need_redraw = True
        if "hover_fg" in opts:
            self._hover_fg = opts.pop("hover_fg")
            need_redraw = True
        if "activeforeground" in opts:
            self._hover_fg = opts.pop("activeforeground")
            need_redraw = True
        if "border" in opts:
            self._border = opts.pop("border")
            need_redraw = True
        if "hover_border" in opts:
            self._hover_border = opts.pop("hover_border")
            need_redraw = True
        if "highlightbackground" in opts:
            self._border = opts.pop("highlightbackground")
            need_redraw = True
        if "highlightthickness" in opts:
            ht = int(opts.pop("highlightthickness") or 0)
            self._border_w = ht
            if ht <= 0:
                self._border = None
            need_redraw = True
        if "outer_bg" in opts:
            self._outer_bg = opts.pop("outer_bg")
            opts["bg"] = self._outer_bg
            need_redraw = True
        if "disabled_bg" in opts:
            self._disabled_bg = opts.pop("disabled_bg")
            need_redraw = True
        if "disabled_fg" in opts:
            self._disabled_fg = opts.pop("disabled_fg")
            need_redraw = True
        if "icon" in opts:
            self._icon = opts.pop("icon")
            need_redraw = True
            need_resize = True
        if "icon_color" in opts:
            self._icon_color = opts.pop("icon_color")
            need_redraw = True
        if "font" in opts:
            self._font = opts.pop("font")
            need_redraw = True
            need_resize = True
        if "padx" in opts:
            self._padx = int(opts.pop("padx"))
            need_redraw = True
            need_resize = True
        if "pady" in opts:
            self._pady = int(opts.pop("pady"))
            need_redraw = True
            need_resize = True
        if "state" in opts:
            self._state = str(opts.pop("state"))
            opts["cursor"] = "hand2" if self._state != "disabled" else ""
            if self._state == "disabled":
                self._hovered = False
                self._pressed = False
            need_redraw = True

        if need_resize:
            req_w, req_h = self._measure_natural_size()
            if "width" not in opts:
                opts["width"] = req_w
            if "height" not in opts:
                opts["height"] = req_h

        res = super().configure(**opts) if opts else None
        if need_redraw:
            self._redraw(force=True)
        return res

    config = configure

    def cget(self, key: str):
        if key == "state":
            return self._state
        if key == "bg" or key == "background":
            return self._bg
        if key == "fg" or key == "foreground":
            return self._fg
        if key == "text":
            return self._text
        return super().cget(key)


class _ToggleSwitch(tk.Canvas if tk is not None else object):
    """2× 超采样抗锯齿现代滑动开关（平滑位移动画 + BooleanVar 双向同步）。"""

    def __init__(
        self,
        parent,
        *,
        variable: tk.BooleanVar,
        command=None,
        width: int = 38,
        height: int = 21,
        outer_bg: str = "#FFFFFF",
        on_bg: str = "#12B886",
        off_bg: str = "#C5D2E6",
        knob_bg: str = "#FFFFFF",
    ) -> None:
        self._var = variable
        self._command = command
        # 注意：禁止使用 self._w（Tk Widget 基类内部保留字段），改用 _sw_w / _sw_h
        self._sw_w = int(width)
        self._sw_h = int(height)
        self._outer_bg = outer_bg
        self._on_bg = on_bg
        self._off_bg = off_bg
        self._knob_bg = knob_bg
        self._pos = 1.0 if bool(variable.get()) else 0.0
        self._anim_id = None
        self._photo_ref = None
        self._hovered = False

        super().__init__(
            parent,
            width=self._sw_w,
            height=self._sw_h,
            bg=outer_bg,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self.bind("<Button-1>", self._on_click, add="+")
        self.bind("<Enter>", self._on_enter, add="+")
        self.bind("<Leave>", self._on_leave, add="+")
        try:
            self._var.trace_add("write", self._on_var_changed)
        except Exception:
            pass
        self._draw(self._pos)

    def _on_enter(self, _e=None) -> None:
        self._hovered = True
        self._draw(self._pos)

    def _on_leave(self, _e=None) -> None:
        self._hovered = False
        self._draw(self._pos)

    def _on_click(self, _e=None) -> None:
        self.toggle()

    def toggle(self) -> None:
        if callable(self._command):
            # 允许外部 command 自行控制 BooleanVar（如 _on_toggle_hud）或由开关翻转后触发回调
            self._command()
            self.sync_from_var(animate=True)
        else:
            self._var.set(not bool(self._var.get()))

    def _on_var_changed(self, *_args) -> None:
        self.sync_from_var(animate=True)

    def sync_from_var(self, animate: bool = True) -> None:
        target = 1.0 if bool(self._var.get()) else 0.0
        if abs(self._pos - target) < 0.01:
            self._pos = target
            self._draw(target)
            return
        if self._anim_id is not None:
            try:
                self.after_cancel(self._anim_id)
            except Exception:
                pass
            self._anim_id = None
        if not animate:
            self._pos = target
            self._draw(target)
            return
        try:
            if not self.winfo_viewable():
                self._pos = target
                self._draw(target)
                return
        except Exception:
            self._pos = target
            self._draw(target)
            return

        start = self._pos
        t0 = time.monotonic()
        dur = 0.11

        def _tick() -> None:
            u = (time.monotonic() - t0) / dur
            if u >= 1.0:
                self._pos = target
                self._anim_id = None
                self._draw(target)
                return
            self._pos = start + (target - start) * _ease_out_cubic(u)
            self._draw(self._pos)
            try:
                self._anim_id = self.after(15, _tick)
            except Exception:
                self._anim_id = None

        _tick()

    def configure_theme(
        self,
        *,
        outer_bg: Optional[str] = None,
        on_bg: Optional[str] = None,
        off_bg: Optional[str] = None,
        knob_bg: Optional[str] = None,
    ) -> None:
        if outer_bg is not None:
            self._outer_bg = outer_bg
            try:
                super().configure(bg=outer_bg)
            except Exception:
                pass
        if on_bg is not None:
            self._on_bg = on_bg
        if off_bg is not None:
            self._off_bg = off_bg
        if knob_bg is not None:
            self._knob_bg = knob_bg
        self._draw(self._pos)

    def _draw(self, pos: float) -> None:
        p = max(0.0, min(1.0, float(pos)))
        track_col = _lerp_hex(self._off_bg, self._on_bg, p)
        if self._hovered:
            tr, tg, tb = _parse_hex_rgb(track_col)
            if (tr * 0.299 + tg * 0.587 + tb * 0.114) < 110:
                track_col = _lerp_hex(track_col, "#FFFFFF", 0.12)
            else:
                track_col = _darken_hex(track_col, 0.93)
        try:
            from PIL import Image, ImageDraw  # type: ignore

            scale = 2
            w2, h2 = self._sw_w * scale, self._sw_h * scale
            img = Image.new("RGBA", (w2, h2), self._outer_bg)
            draw = ImageDraw.Draw(img)
            draw.rounded_rectangle([0, 0, w2 - 1, h2 - 1], radius=h2 // 2, fill=track_col)

            pad = max(4, int(round(h2 * 0.125)))
            d = h2 - pad * 2
            kx0 = pad + (w2 - pad * 2 - d) * p
            ky0 = pad
            # 用独立透明图层合成极柔和滑块底影，避免直接盖灰
            sh_layer = Image.new("RGBA", (w2, h2), (0, 0, 0, 0))
            sh_draw = ImageDraw.Draw(sh_layer)
            sh_dy = max(scale, int(round(h2 * 0.045)))
            sh_draw.ellipse(
                [kx0, ky0 + sh_dy, kx0 + d, ky0 + d + sh_dy],
                fill=(16, 27, 51, 42),
            )
            img = Image.alpha_composite(img, sh_layer)
            draw2 = ImageDraw.Draw(img)
            draw2.ellipse([kx0, ky0, kx0 + d, ky0 + d], fill=self._knob_bg)

            resample = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.LANCZOS)
            out = img.resize((self._sw_w, self._sw_h), resample).convert("RGB")
            photo = _pil_to_tk_photo(out)
            if photo is not None:
                self._photo_ref = photo
                self.delete("all")
                self.create_image(0, 0, anchor="nw", image=photo)
                return
        except Exception:
            pass
        # 缺 Pillow 兜底
        try:
            self.delete("all")
            self.create_rectangle(0, 0, self._sw_w - 1, self._sw_h - 1, fill=track_col, outline=track_col)
            pad = max(2, int(round(self._sw_h * 0.13)))
            d = self._sw_h - pad * 2
            kx = pad + (self._sw_w - pad * 2 - d) * p
            self.create_oval(kx, pad, kx + d, pad + d, fill=self._knob_bg, outline="")
        except Exception:
            pass


class _CustomDropdown(_PillButton):
    """自绘真圆角现代下拉选择器，替代原生灰框 ttk.Combobox（天然防滚轮误触、易适配暗色与 HiDPI）。"""

    def __init__(
        self,
        parent,
        *,
        variable: tk.StringVar,
        values: list[str],
        on_select=None,
        font=None,
        outer_bg: str = "#FFFFFF",
        root_win=None,
        theme: Optional[dict] = None,
        dpi_scale: float = 1.0,
    ) -> None:
        self._var = variable
        self._values = list(values)
        self._on_select = on_select
        self._root_win = root_win
        self._theme = theme if isinstance(theme, dict) else THEME
        self._dpi_scale = max(1.0, float(dpi_scale or 1.0))
        self._popup: Optional[tk.Toplevel] = None
        pal = self._theme
        super().__init__(
            parent,
            text=str(variable.get() or ""),
            command=self._toggle_popup,
            font=font or (FONT_FAMILY, 9),
            outer_bg=outer_bg,
            bg=pal.get("input_bg", "#F7FAFF"),
            hover_bg=pal.get("input_hover", "#EFF5FF"),
            press_bg=pal.get("input_press", "#E4EEFF"),
            fg=pal["ink"],
            border=pal["border_soft"],
            hover_border=pal["blue"],
            disabled_bg=pal.get("disabled_bg", "#E6ECF5"),
            disabled_fg=pal.get("disabled_fg", "#93A3BE"),
            radius=self._ds(8),
            padx=self._ds(11),
            pady=self._ds(6),
            height=self._ds(32),
            icon="chevron_down",
            icon_side="right",
            icon_size=self._ds(11),
            icon_color=pal["muted"],
            align="left",
        )
        try:
            self._var.trace_add("write", self._sync_var_text)
        except Exception:
            pass

    def _ds(self, px: int | float, min_px: int = 1) -> int:
        return max(int(min_px), int(round(float(px) * self._dpi_scale)))

    def refresh_theme(self, *, outer_bg: Optional[str] = None, theme: Optional[dict] = None) -> None:
        if isinstance(theme, dict):
            self._theme = theme
        self._close_popup()
        pal = self._theme
        self.configure(
            outer_bg=outer_bg or pal["surface"],
            bg=pal.get("input_bg", "#F7FAFF"),
            hover_bg=pal.get("input_hover", "#EFF5FF"),
            press_bg=pal.get("input_press", "#E4EEFF"),
            fg=pal["ink"],
            border=pal["border_soft"],
            hover_border=pal["blue"],
            icon_color=pal["muted"],
            disabled_bg=pal.get("disabled_bg", "#E6ECF5"),
            disabled_fg=pal.get("disabled_fg", "#93A3BE"),
        )

    def _sync_var_text(self, *_args) -> None:
        try:
            val = str(self._var.get() or "")
            if val != self._text:
                self.configure(text=val)
        except Exception:
            pass

    def set_values(self, values: list[str]) -> None:
        """动态更新下拉可选项并关闭可能打开的旧菜单浮层。"""
        self._close_popup()
        self._values = list(values)
        self._sync_var_text()

    def _close_popup(self, _event=None) -> None:
        pop = self._popup
        self._popup = None
        if pop is not None:
            try:
                pop.destroy()
            except Exception:
                pass

    def _pick(self, val: str) -> None:
        self._close_popup()
        self._var.set(val)
        self.configure(text=val)
        if callable(self._on_select):
            self._on_select()

    def _toggle_popup(self) -> None:
        if self._popup is not None:
            self._close_popup()
            return
        try:
            pal = self._theme
            top = self._root_win or self.winfo_toplevel()
            x = self.winfo_rootx()
            gap_y = self._ds(4)
            y = self.winfo_rooty() + self.winfo_height() + gap_y
            w = max(self._ds(210), int(self.winfo_width()))
            pop = tk.Toplevel(top)
            pop.wm_overrideredirect(True)
            pop.configure(bg=pal["border_soft"])
            try:
                pop.attributes("-topmost", True)
            except Exception:
                pass
            inner = tk.Frame(pop, bg=pal["surface"], padx=self._ds(4), pady=self._ds(4))
            inner.pack(fill="both", expand=True, padx=1, pady=1)

            cur = str(self._var.get() or "")
            sel_bg = pal.get("dropdown_sel_bg", "#EEF4FF")
            sel_hov = pal.get("dropdown_sel_hover", "#E3EEFF")
            norm_hov = pal.get("dropdown_hover", "#F3F7FF")
            row_px = self._ds(10)
            row_py = self._ds(7)
            for val in self._values:
                is_cur = (val == cur)
                row_bg = sel_bg if is_cur else pal["surface"]
                row_fg = pal["blue"] if is_cur else pal["ink"]
                prefix = "✓  " if is_cur else "    "
                row = tk.Label(
                    inner,
                    text=f"{prefix}{val}",
                    bg=row_bg,
                    fg=row_fg,
                    font=(self._font[0], self._font[1], "bold") if is_cur else self._font,
                    anchor="w",
                    padx=row_px,
                    pady=row_py,
                    cursor="hand2",
                )
                row.pack(fill="x", pady=1)
                row.bind("<Button-1>", lambda _e, v=val: self._pick(v))
                row.bind(
                    "<Enter>",
                    lambda _e, r=row, ic=is_cur, sh=sel_hov, nh=norm_hov: r.configure(bg=sh if ic else nh),
                )
                row.bind(
                    "<Leave>",
                    lambda _e, r=row, bg0=row_bg: r.configure(bg=bg0),
                )

            pop.update_idletasks()
            pop_h = pop.winfo_reqheight()
            pop_w = max(w, pop.winfo_reqwidth())
            try:
                scr_h = int(top.winfo_screenheight() or 0)
                if scr_h > 200 and (y + pop_h > scr_h - self._ds(16)):
                    alt_y = self.winfo_rooty() - pop_h - gap_y
                    if alt_y >= 8:
                        y = alt_y
            except Exception:
                pass
            pop.wm_geometry(f"{pop_w}x{pop_h}+{x}+{y}")
            pop.bind("<FocusOut>", self._close_popup)
            pop.bind("<Escape>", self._close_popup)
            pop.focus_force()
            self._popup = pop
        except Exception:
            self._close_popup()


class LQSNCoachDesktopApp:
    """HoopCoach 桌面控制台 + 游戏内悬浮 HUD 统一调度器（亮色校园漫画风双页签布局）。"""

    def __init__(
        self,
        preview_mode: bool = False,
        theme_override: Optional[str] = None,
        dpi_scale_override: Optional[float] = None,
    ) -> None:
        if tk is None:
            raise RuntimeError("当前 Python 环境未安装 tkinter（Windows 官方 Python 默认自带；Linux 请安装 python3-tk）。")
        self._preview_mode = bool(preview_mode)
        self._preview_demo_stage = 0
        self._anim_jobs: dict[str, object] = {}
        self._status_level = "warn"
        self._pulse_phase = 0.0
        self._accent_orange_bar: Optional[tk.Frame] = None
        self._accent_gold_bar: Optional[tk.Frame] = None
        self._accent_pos_x: float = 0.0
        self._strategy_status_lbl: Optional[tk.Label] = None
        self._btn_mods_badge: Optional[tk.Button] = None
        self._btn_recs_all_on: Optional[tk.Button] = None
        self._conn_detail_text: str = ""
        self._conn_tooltip_win: Optional[tk.Toplevel] = None
        self._conn_tooltip_after_id = None
        self._mascot_pop_frames: list = []

        # 主题三态（跟随系统 / 浅色 / 深色）：在创建根窗前解析调色板，零闪烁一步到位
        _ui_prefs_init = {} if self._preview_mode else load_launcher_ui_prefs(pc.BASE_DIR)
        if theme_override is not None:
            self._theme_mode: str = normalize_theme_mode(theme_override)
        elif str(os.environ.get("HOOPCOACH_THEME") or "").strip():
            self._theme_mode = normalize_theme_mode(os.environ.get("HOOPCOACH_THEME"))
        else:
            self._theme_mode = normalize_theme_mode(_ui_prefs_init.get("theme_mode") or "system")
        self._effective_theme: str = resolve_effective_theme_mode(self._theme_mode)
        self._is_dark_theme: bool = self._effective_theme == "dark"
        self._theme: dict[str, str] = get_theme_palette(self._effective_theme)
        self._theme_hooks: list = []
        self._theme_mode_buttons: dict[str, _PillButton] = {}
        self._last_daily_memo_info: Optional[dict] = None
        self._last_update_btn_kwargs: dict = {
            "state": "normal",
            "footer_text": "检查更新",
            "settings_text": "检查更新",
            "highlight": False,
            "up_to_date": False,
        }
        self._last_live_scan_active: tuple[bool, bool] = (False, False)

        if pc.IS_WINDOWS:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass

        self.root = tk.Tk()
        self.root.title("HoopCoach · 实时军师（本地预览）" if self._preview_mode else "HoopCoach · 实时军师")
        raw_dpi_ov = dpi_scale_override
        if raw_dpi_ov is None:
            env_dpi = str(os.environ.get("HOOPCOACH_DPI_SCALE") or "").strip()
            if env_dpi:
                try:
                    raw_dpi_ov = float(env_dpi)
                except ValueError:
                    raw_dpi_ov = None
        if raw_dpi_ov is not None:
            try:
                ov_s = max(1.0, min(3.0, float(raw_dpi_ov)))
                self.root.tk.call("tk", "scaling", (96.0 / 72.0) * ov_s)
            except Exception:
                pass
        self._dpi_scale = self._detect_dpi_scale()
        avail_w, avail_h = self._get_screen_work_area()
        init_w = min(self._s(520), max(472, avail_w - self._s(32)))
        init_h = min(self._s(660), max(520, avail_h - self._s(36)))
        self.root.geometry(f"{init_w}x{init_h}")
        self.root.minsize(min(init_w, self._s(452)), min(init_h, self._s(456)))
        self.root.configure(bg=self._theme["bg"])
        self._apply_window_icon()
        apply_win32_window_dark_titlebar(self.root, self._is_dark_theme)
        self._use_bold_cjk = self._detect_bold_cjk_support()

        self._closing = False
        self._tray_icon: Optional[WinTrayIcon] = None
        self._tray_hint_shown = False
        self._hud_enabled_flag = True
        self._attaching_log = False
        self._syncing_pools = False
        self._scanning_runs = False
        self._checking_updates = False
        self._equip_scan_stop = threading.Event()
        self._equip_scan_thread: Optional[threading.Thread] = None
        self._equip_scan_active = False
        self._equip_scan_session = None
        self._note_scan_stop = threading.Event()
        self._note_scan_thread: Optional[threading.Thread] = None
        self._note_scan_active = False
        self._note_scan_views: set[str] = set()
        self._note_scan_view_hint = "auto"
        self._note_scan_session = None
        self._support_scan_stop = threading.Event()
        self._support_scan_thread: Optional[threading.Thread] = None
        self._support_scan_active = False
        self._support_scan_session = None
        self._rainbow_auto_capture = None
        self._roster_detail_auto_capture = None
        self._gacha_chain_auto_capture = None
        self._story_choice_auto_capture = None
        self._story_event_learner = None
        self._blizzard_gasha_learned_cache: dict[int, dict] = {}
        self._blizzard_gasha_learned_diag_cache: dict[int, dict] = {}
        self._cloud_sync_lock = threading.Lock()
        self._cloud_push_last_ts: float = 0.0
        self._latest_update_res = None
        self._app_meta = updater.load_app_meta()
        self._dashboard_srv = None
        self._dashboard_url = ""
        self._dashboard_engine = None
        self._dashboard_monitor = None
        self._dashboard_lock = threading.Lock()
        self._note_static_db = None
        self._note_pool_cache: dict = {}
        self._note_pool_mtime: float = -2.0
        self._event_db: Optional[dict] = None
        self._logged_runtime_errors: set[tuple[str, str, str]] = set()
        self._mute_runtime_error_prompts: bool = False
        self._last_error_prompt_ts: float = 0.0
        self._error_prompt_cooldown_sec: float = 60.0
        self._active_runtime_error: Optional[dict] = None
        self._error_banner_frame: Optional[tk.Frame] = None
        self.var_error_banner = tk.StringVar(value="")
        self._update_banner_host: Optional[tk.Frame] = None
        self._update_banner_frame: Optional[tk.Frame] = None
        self._lbl_update_banner: Optional[tk.Label] = None
        self._update_banner_btns: Optional[tk.Frame] = None
        self._btn_update_banner_action: Optional[tk.Button] = None
        self._btn_update_banner_dismiss: Optional[tk.Button] = None
        self.var_update_banner = tk.StringVar(value="")
        self._update_banner_mode: str = ""  # "" | "update" | "notice"
        self._active_update_banner_key: str = ""
        self._dismissed_update_banner_keys: set[str] = set()
        self._update_poll_job: Optional[str] = None
        self._accent_bar: Optional[tk.Frame] = None
        self._header_shell: Optional[tk.Frame] = None
        self._bottom_wrap: Optional[tk.Frame] = None
        self._scroll_wrap: Optional[tk.Frame] = None
        self._scroll_canvas = None
        self._scroll_bar = None
        self._scroll_window_id = None
        self._cards_host = None
        self._active_tab = "home"
        self._tab_frames: dict[str, tk.Frame] = {}
        self._tab_buttons: dict[str, _PillButton] = {}
        self._mode_buttons: dict[str, _PillButton] = {}
        self._skill_mode_buttons: dict[str, _PillButton] = {}
        self._focus_chip_buttons: dict[str, _PillButton] = {}
        self._focus_bonus_buttons: dict[str, _PillButton] = {}
        self._focus_bonus_track: Optional[tk.Frame] = None
        self._rec_chip_buttons: dict[str, _PillButton] = {}
        self._settings_toggles: dict[str, _ToggleSwitch] = {}
        self._hud_toggle_switch: Optional[_ToggleSwitch] = None
        self._hud_state_lbl: Optional[tk.Label] = None
        self._btn_dir_missing: Optional[_PillButton] = None
        self._daily_pills_row: Optional[tk.Frame] = None
        self._daily_hm_pill: Optional[tk.Frame] = None
        self._daily_hm_lbl: Optional[tk.Label] = None
        self._daily_ar_pill: Optional[tk.Frame] = None
        self._daily_ar_lbl: Optional[tk.Label] = None
        self._daily_fallback_lbl: Optional[tk.Label] = None
        self._hud_cfg_mtime: float = (
            os.path.getmtime(lc.HUD_CONFIG_FILE) if os.path.exists(lc.HUD_CONFIG_FILE) else 0.0
        )
        self._last_cfg_sync_mono: float = 0.0
        self._wrap_labels: list[tuple[tk.Label, int]] = []
        self._status_dot_lbl: Optional[tk.Label] = None
        self._btn_update_settings: Optional[_PillButton] = None
        self.btn_open_dashboard: Optional[_PillButton] = None
        self.btn_note_live_scan: Optional[_PillButton] = None
        self.btn_equip_live_scan: Optional[_PillButton] = None
        self._live_scan_poll_job = None
        self.cb_strategy: Optional[_CustomDropdown] = None
        self.cb_focus_stat: Optional[tk.Widget] = None
        self.cb_focus_bonus: Optional[tk.Widget] = None
        self._update_highlighted = False
        self._mascot_items: list[dict] = discover_mascot_stickers(pc.BASE_DIR)
        self._mascot_index: int = self._resolve_initial_mascot_index()
        self._mascot_photo_normal = None
        self._mascot_photo_hover = None
        self._mascot_btn: Optional[tk.Label] = None
        self._mascot_chip_lbl: Optional[tk.Label] = None
        self._mascot_quip_bubble: Optional[tk.Frame] = None
        self._mascot_quip_after_id = None
        self.var_mascot_name = tk.StringVar(value="")
        self.var_mascot_quip = tk.StringVar(value="")

        # 圣诞节日氛围状态（12/17～12/26 自动亮起；可在「系统」页按需开关）
        self._xmas_in_window: bool = is_christmas_festival_window()
        self._xmas_active: bool = bool(
            self._xmas_in_window and not is_christmas_dismissed_in_prefs(_ui_prefs_init)
        )
        self._ver_wrap: Optional[tk.Frame] = None
        self._ver_lbl: Optional[tk.Label] = None
        self._xmas_garland_canvas: Optional[tk.Canvas] = None
        self._xmas_garland_photo = None
        self._xmas_garland_h: int = self._s(_XMAS_GARLAND_FULL_H) if self._xmas_in_window else 0
        self._xmas_bulb_ids: list[int] = []
        self._xmas_bulb_lit: list[bool] = []
        self._header_top_frame: Optional[tk.Frame] = None
        self._scan_status_bar: Optional[tk.Frame] = None
        self._lbl_scan_status: Optional[tk.Label] = None

        self.docs_dir, self.log_dir = pc.resolve_game_dirs(interactive_on_missing=False)
        self.hud_cfg = lc.load_hud_config(
            auto_migrate=not self._preview_mode,
            create_if_missing=not self._preview_mode,
        )
        self._strategy_options: list[tuple[str, str]] = lc.list_strategy_options()
        valid_strat_keys = {k for k, _ in self._strategy_options}
        saved_strat = lc.normalize_strategy_name(self.hud_cfg.get("strategy_name"))
        self.strategy_name = saved_strat if saved_strat in valid_strat_keys else "training_flow"
        self.strategy = lc.load_strategy(self.strategy_name)

        self.mirror: Optional[LiveLogMirror] = None
        self._http_scorer = http_scorer_client.AsyncHttpScorerClient()
        self._last_http_scorer_status_sig: tuple = ()
        self._last_official_weekday_ctx: Optional[dict] = None
        self._last_rendered_sig = ""
        self._last_data_sig = ""
        self._last_rendered_mode = ""
        self._last_note_char_id: Optional[int] = None
        self._last_story_key = None

        # Tk 控制变量
        self.var_hud_enabled = tk.BooleanVar(value=True)
        self.var_theme_mode = tk.StringVar(value=self._theme_mode)
        self.var_xmas_festival = tk.BooleanVar(value=self._xmas_active)
        self.var_follow_focus = tk.BooleanVar(
            value=bool(self.hud_cfg.get("follow_game_focus", True))
        )
        self.var_minimize_to_tray = tk.BooleanVar(
            value=bool(self.hud_cfg.get("minimize_to_tray", True))
        )
        self.var_auto_check_updates = tk.BooleanVar(
            value=bool(self.hud_cfg.get("auto_check_updates", True))
        )
        self.var_show_changelog_after_update = tk.BooleanVar(
            value=bool(self.hud_cfg.get("show_changelog_after_update", True))
        )
        self.var_diegetic_mode = tk.StringVar(
            value="diegetic" if bool(self.hud_cfg.get("diegetic_mode", True)) else "compact"
        )
        self.var_skill_mode = tk.StringVar(
            value="combat" if str(self.hud_cfg.get("skill_mode", "score")).strip().lower() == "combat" else "score"
        )
        self.var_hud_hint = tk.StringVar(value="")
        init_strat_lbl = next(
            (lbl for k, lbl in self._strategy_options if k == self.strategy_name),
            self._strategy_options[0][1],
        )
        self.var_strategy = tk.StringVar(value=init_strat_lbl)
        cur_fc = self.hud_cfg.get("focus") or {}
        cur_stat = cur_fc.get("stat")
        cur_bonus = float(cur_fc.get("bonus") or 1.15)
        self.var_focus_stat = tk.StringVar(
            value=next((lbl for sid, lbl in FOCUS_STAT_OPTIONS if sid == cur_stat), FOCUS_STAT_OPTIONS[0][1])
        )
        self.var_focus_bonus = tk.StringVar(
            value=next(
                (lbl for bv, lbl in FOCUS_BONUS_OPTIONS if abs(bv - cur_bonus) < 0.05),
                FOCUS_BONUS_OPTIONS[0][1],
            )
        )
        self.var_recs: dict[str, tk.BooleanVar] = {}
        for key, _label, _desc, _aliases in lc.HUD_RECOMMENDATION_SPECS:
            self.var_recs[key] = tk.BooleanVar(value=lc.is_hud_rec_enabled(self.hud_cfg, key))

        self.var_recs_summary = tk.StringVar(value="")
        self.var_status_badge = tk.StringVar(value="正在初始化...")
        self.var_dir_display = tk.StringVar(value=self.log_dir or "未绑定游戏日志目录")
        self.var_dir_short = tk.StringVar(value=self._format_short_dir(self.log_dir))
        self.var_live_preview = tk.StringVar(value="等待进入《篮球少女》育成或选人界面...")
        self.var_scan_status = tk.StringVar(value="")
        self.var_dash_summary_title = tk.StringVar(value=DASHBOARD_SUMMARY_DEFAULT_TITLE)
        self.var_dash_summary_sub = tk.StringVar(value=DASHBOARD_SUMMARY_DEFAULT_SUB)

        self._setup_styles()
        self._build_ui()
        self._refresh_recs_summary()
        self._refresh_dashboard_live_summary()
        self._sync_focus_bonus_visibility()

        # 在同一 Tk 主循环下挂载游戏内悬浮 HUD（预览模式使用零副作用替身）
        if self._preview_mode:
            self.hud = _PreviewDummyHUD(
                strategy=self.strategy,
                diegetic_mode=(self.var_diegetic_mode.get() == "diegetic"),
                hud_config=self.hud_cfg,
            )
        else:
            self.hud = WindowsFloatingHUD(
                strategy=self.strategy,
                auto_play=False,
                stat_names=lc.STAT_NAMES,
                get_whistle_step_fn=lc.get_whistle_step,
                note_markup_fn=lc.format_character_note_advice_hud_markup,
                hud_config=self.hud_cfg,
                master=self.root,
                follow_game_focus=self.var_follow_focus.get(),
                diegetic_mode=(self.var_diegetic_mode.get() == "diegetic"),
                compute_view_mode_fn=lc.compute_active_hud_view_mode,
                format_turn_header_fn=lc.format_hud_turn_header,
                format_weekday_tips_fn=lc.format_weekday_hud_tips,
                format_weekday_shop_tip_fn=lc.format_weekday_shop_tip,
                extract_weekday_shop_badge_fn=lc.extract_weekday_shop_badge,
                extract_weekday_shop_items_fn=lc.extract_weekday_shop_items,
                check_synergy_fn=equipment_advisor.check_lineup_and_equip_synergy,
                get_char_role_tags_fn=get_char_role_tags,
                store_item_catalog=lc.STORE_ITEM_CATALOG,
            )
        self.hud.on_diegetic_changed_cb = self._on_hud_diegetic_synced
        self.hud.on_positions_changed_cb = self._on_hud_positions_synced
        self.var_diegetic_mode.set("diegetic" if self.hud.diegetic_mode else "compact")
        self._sync_mode_segment_styles(animate=False)
        self._sync_skill_mode_segment_styles(animate=False)
        self._sync_focus_chip_styles()
        self._sync_rec_chip_styles()
        self._sync_theme_segment_styles()
        self._refresh_hud_hint_text()
        self._apply_initial_window_geometry()
        self.root.after(120, lambda: apply_win32_window_dark_titlebar(self.root, self._is_dark_theme))
        if not self._preview_mode:
            self._init_system_tray()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Unmap>", self._on_root_unmap, add="+")
        self.root.bind("<Map>", self._on_root_map, add="+")

        if self._preview_mode:
            self._conn_detail_text = "预览演示 · 2026-12-06_live.txt"
            self._set_connection_status("ok", "已连接")
            self.var_live_preview.set("★ 推荐：投射训练（+46 · 双彩圈） | 体力 78/100 · EV +112.4")
            self.var_scan_status.set("")
        else:
            if self.log_dir and os.path.isdir(self.log_dir):
                self._start_attach_latest_async()
                self.root.after(600, lambda: self._maybe_auto_scan_on_first_bind(force=False))
                self.root.after(450, self._maybe_show_post_update_changelog)
            else:
                self._conn_detail_text = ""
                self._set_connection_status("warn", "未定位游戏目录")
                self.root.after(350, self._prompt_first_time_dir)

            self.root.after(40, self._poll_log_tick)
            # 错峰 2.5s 后再静默就绪本地作战室服务，避开首屏 HUD 加载、更新弹窗与首次自动扫局的 I/O 高峰
            self.root.after(2500, self._start_dashboard_server_async)
            # 错峰 3.2s 后静默执行多端云漫游拉取（默认关闭，仅在用户开启后才发网络请求）
            self.root.after(3200, self._start_cloud_pull_async)
            if self.var_auto_check_updates.get():
                self.root.after(1800, lambda: self._start_check_updates(silent=True))
                self._schedule_next_update_check()

    def _detect_dpi_scale(self) -> float:
        """读取当前 Tk 缩放比并换算相对 96 DPI (100%) 的物理倍率（1.0~3.0）。"""
        try:
            tk_scaling = float(self.root.tk.call("tk", "scaling") or (96.0 / 72.0))
            return max(1.0, min(3.0, tk_scaling / (96.0 / 72.0)))
        except Exception:
            return 1.0

    def _s(self, px: int | float, min_px: int = 1) -> int:
        """按当前屏幕 DPI 缩放比等比换算物理像素（100%=1.0×, 150%=1.5×, 175%=1.75×）。"""
        scale = max(1.0, float(getattr(self, "_dpi_scale", 1.0) or 1.0))
        return max(int(min_px), int(round(float(px) * scale)))

    def _mascot_sticker_size(self) -> int:
        return self._s(40, min_px=36)

    def _get_screen_work_area(self) -> tuple[int, int]:
        """获取除去任务栏后的屏幕可用工作区宽高（物理像素）。"""
        screen_w = int(self.root.winfo_screenwidth() or 1440)
        screen_h = int(self.root.winfo_screenheight() or 900)
        if pc.IS_WINDOWS:
            try:
                class _WinRect(ctypes.Structure):
                    _fields_ = [
                        ("left", ctypes.c_long),
                        ("top", ctypes.c_long),
                        ("right", ctypes.c_long),
                        ("bottom", ctypes.c_long),
                    ]

                rect = _WinRect()
                if ctypes.windll.user32.SystemParametersInfoW(0x0030, 0, ctypes.byref(rect), 0):
                    w = int(rect.right - rect.left)
                    h = int(rect.bottom - rect.top)
                    if w >= 480 and h >= 480:
                        return w, h
            except Exception:
                pass
        dpi_scale = getattr(self, "_dpi_scale", 1.0)
        return screen_w, max(480, screen_h - int(round(72 * dpi_scale)))

    def _apply_initial_window_geometry(self) -> None:
        """根据「实时护航」首屏实际测量高度与当前屏幕 DPI 自适应计算初始窗口尺寸，确保首页主按钮完整展示且底部紧凑；低频设置页超出时交由滚动条承接。"""
        try:
            dpi_scale = getattr(self, "_dpi_scale", 1.0)
            avail_w, avail_h = self._get_screen_work_area()
            self.root.update_idletasks()

            hdr_req_w = self._header_shell.winfo_reqwidth() if self._header_shell is not None else 0
            bot_req_w = (self._bottom_wrap.winfo_reqwidth() + self._s(40)) if self._bottom_wrap is not None else 0
            home_frame = self._tab_frames.get("home")
            settings_frame = self._tab_frames.get("settings")
            home_req_w = (home_frame.winfo_reqwidth() + self._s(24)) if home_frame is not None else 0
            settings_req_w = (settings_frame.winfo_reqwidth() + self._s(24)) if settings_frame is not None else 0

            design_w = self._s(486)
            max_w = max(456, avail_w - self._s(32))
            init_w = min(max_w, max(design_w, hdr_req_w + self._s(16), bot_req_w, home_req_w, settings_req_w))

            if self._scroll_canvas is not None and self._scroll_window_id is not None:
                self._scroll_canvas.itemconfigure(self._scroll_window_id, width=init_w)
            min_wrap = self._s(240)
            for lbl, inset in self._wrap_labels:
                try:
                    lbl.configure(wraplength=max(min_wrap, init_w - inset))
                except Exception:
                    pass
            self.root.update_idletasks()

            accent_h = self._accent_bar.winfo_reqheight() if self._accent_bar is not None else self._s(3)
            header_h = self._header_shell.winfo_reqheight() if self._header_shell is not None else self._s(64)
            bottom_pad = self._s(12)
            bottom_h = (self._bottom_wrap.winfo_reqheight() + bottom_pad) if self._bottom_wrap is not None else self._s(36)
            scroll_pad_h = self._s(12)
            breathing_h = self._s(8)
            chrome_h = accent_h + header_h + bottom_h + scroll_pad_h + breathing_h

            cards_h = self._cards_host.winfo_reqheight() if self._cards_host is not None else 0
            home_h = max(cards_h, home_frame.winfo_reqheight() if home_frame is not None else 0)

            design_h = self._s(460)
            home_needed_h = chrome_h + home_h
            max_h = max(460, avail_h - self._s(36))

            # 初始窗高严格贴合高频「实时护航」首屏，避免「偏好与工具」随开关增多反向撑出首页底部空洞；
            # Tab 2 超出窗口高度时由现有细滚动条自然承接。
            init_h = min(max_h, max(design_h, home_needed_h))

            min_w = min(init_w, max(452, int(round(460 * min(dpi_scale, 1.5)))))
            min_h = min(init_h, max(440, int(round(456 * min(dpi_scale, 1.5)))))
            self.root.geometry(f"{init_w}x{init_h}")
            self.root.minsize(min_w, min_h)
            self.root.update_idletasks()
            self._sync_scroll_layout()
        except Exception:
            pass

    def _apply_window_icon(self) -> None:
        """Windows 控制台窗口接入专属篮球 .ico 图标（Linux / 缺失时静默跳过）。"""
        candidates = (
            os.path.join(pc.BASE_DIR, "packaging", "assets", "hoopcoach.ico"),
            os.path.join(pc.BASE_DIR, "assets", "hoopcoach.ico"),
        )
        ico_path = next((p for p in candidates if os.path.isfile(p)), "")
        if not ico_path:
            return
        if pc.IS_WINDOWS:
            try:
                self.root.iconbitmap(default=ico_path)
                return
            except Exception:
                pass
        try:
            from PIL import Image  # type: ignore

            with Image.open(ico_path) as raw_ico:
                img = raw_ico.resize((64, 64))
            photo = _pil_to_tk_photo(img)
            if photo is not None:
                self._window_icon_photo = photo
                self.root.iconphoto(True, photo)
        except Exception:
            pass

    def _detect_bold_cjk_support(self) -> bool:
        """Windows 原生 GDI/DirectWrite 与启用 Xft 的 Linux Tk 支持中文粗体；无 Xft 点阵 Tk 回退常规字重避免缺字。"""
        if pc.IS_WINDOWS or tkfont is None:
            return True
        try:
            actual_fam = str(
                tkfont.Font(root=self.root, family=FONT_FAMILY, size=10).actual().get("family") or ""
            ).lower()
            return actual_fam not in ("", "fixed")
        except Exception:
            return True

    def _font(self, size: int | float, bold: bool = False) -> tuple:
        safe_int = max(1, int(round(size)))
        if getattr(self, "_use_bold_cjk", True):
            return (FONT_FAMILY, safe_int, "bold") if bold else (FONT_FAMILY, safe_int)
        # 无 Xft 的 X11 点阵 Tk 仅在 8~10pt 拥有完整 CJK 字形表
        safe_size = min(10, max(8, safe_int))
        return (FONT_FAMILY, safe_size)

    def _resolve_initial_mascot_index(self) -> int:
        if not self._mascot_items:
            return 0
        prefs = load_launcher_ui_prefs(pc.BASE_DIR)
        saved_id = prefs.get("mascot_char_id")
        if saved_id is not None:
            try:
                target_id = int(saved_id)
                for idx, item in enumerate(self._mascot_items):
                    if item["char_id"] == target_id:
                        return idx
            except Exception:
                pass
        return 0

    def _current_mascot(self) -> Optional[dict]:
        if not self._mascot_items:
            return None
        return self._mascot_items[self._mascot_index % len(self._mascot_items)]

    def _t(self) -> dict[str, str]:
        """返回当前实例生效的主题调色板（半初始化单测对象安全回退模块级 THEME）。"""
        return getattr(self, "_theme", THEME)

    def _bind_theme_fn(self, fn) -> None:
        hooks = getattr(self, "_theme_hooks", None)
        if isinstance(hooks, list) and callable(fn):
            hooks.append(fn)

    def _bind_theme_bg(self, widget, bg_key: str) -> None:
        def _upd() -> None:
            try:
                widget.configure(bg=self._t()[bg_key])
            except Exception:
                pass

        self._bind_theme_fn(_upd)

    def _bind_theme_fg(self, widget, bg_key: str, fg_key: str) -> None:
        def _upd() -> None:
            T = self._t()
            try:
                widget.configure(bg=T[bg_key], fg=T[fg_key])
            except Exception:
                pass

        self._bind_theme_fn(_upd)

    def _bind_theme_rounded(self, frame, **token_map: Optional[str]) -> None:
        def _upd() -> None:
            T = self._t()
            opts = {}
            for k, v in token_map.items():
                if v is None:
                    opts[k] = None
                else:
                    opts[k] = T.get(v, v)
            if "outer_bg" in opts:
                try:
                    frame.configure(bg=opts["outer_bg"])
                except Exception:
                    pass
            upd = getattr(frame, "_update_rounded_bg", None)
            if callable(upd):
                upd(**opts)

        self._bind_theme_fn(_upd)

    def _bind_theme_pill(self, btn, **token_map: Optional[str]) -> None:
        def _upd() -> None:
            T = self._t()
            opts = {}
            for k, v in token_map.items():
                if v is None:
                    opts[k] = None
                else:
                    opts[k] = T.get(v, v)
            opts.setdefault("disabled_bg", T["disabled_bg"])
            opts.setdefault("disabled_fg", T["disabled_fg"])
            try:
                btn.configure(**opts)
            except Exception:
                pass

        self._bind_theme_fn(_upd)

    def _bind_theme_toggle(self, sw, outer_bg_key: str, on_bg_key: str, off_bg_key: str) -> None:
        def _upd() -> None:
            T = self._t()
            try:
                sw.configure_theme(
                    outer_bg=T[outer_bg_key],
                    on_bg=T[on_bg_key],
                    off_bg=T[off_bg_key],
                )
            except Exception:
                pass

        self._bind_theme_fn(_upd)

    def _select_theme_mode(self, mode_val: str) -> None:
        norm = normalize_theme_mode(mode_val)
        prev_mode = getattr(self, "_theme_mode", "system")
        self._theme_mode = norm
        if hasattr(self, "var_theme_mode") and self.var_theme_mode is not None:
            try:
                self.var_theme_mode.set(norm)
            except Exception:
                pass
        if not getattr(self, "_preview_mode", False):
            prefs = load_launcher_ui_prefs(pc.BASE_DIR)
            prefs["theme_mode"] = norm
            save_launcher_ui_prefs(prefs, pc.BASE_DIR)
        self._sync_theme_segment_styles()
        new_eff = resolve_effective_theme_mode(norm)
        if new_eff != getattr(self, "_effective_theme", "light") or norm != prev_mode:
            self._apply_theme(new_eff)

    def _sync_theme_segment_styles(self) -> None:
        T = self._t()
        cur = getattr(self, "_theme_mode", "system")
        for val, btn in getattr(self, "_theme_mode_buttons", {}).items():
            if val == cur:
                btn.configure(
                    outer_bg=T["well"],
                    bg=T["seg_active_bg"],
                    hover_bg=T["blue_deep"],
                    fg=T["seg_active_fg"],
                    hover_fg="#FFFFFF",
                    font=self._font(8, bold=True),
                )
            else:
                btn.configure(
                    outer_bg=T["well"],
                    bg=T["well"],
                    hover_bg=T["well_hover"],
                    fg=T["text_secondary"],
                    hover_fg=T["ink"],
                    font=self._font(8),
                )

    def _apply_theme(self, effective_mode: Optional[str] = None) -> None:
        """零重启整窗实时换肤（同步更新调色板、Win32 标题栏、圆角底图、自绘控件、看板娘与圣诞元素）。"""
        eff = effective_mode or resolve_effective_theme_mode(getattr(self, "_theme_mode", "system"))
        self._effective_theme = "dark" if eff == "dark" else "light"
        self._is_dark_theme = self._effective_theme == "dark"
        pal = THEME_DARK if self._is_dark_theme else THEME_LIGHT
        if hasattr(self, "_theme") and isinstance(self._theme, dict):
            self._theme.clear()
            self._theme.update(pal)
        else:
            self._theme = dict(pal)

        root = getattr(self, "root", None)
        if root is None:
            return
        try:
            root.configure(bg=self._theme["bg"])
        except Exception:
            pass
        apply_win32_window_dark_titlebar(root, self._is_dark_theme)

        # 关闭旧底色漂浮气泡/提示框，避免换肤瞬间残影
        self._cancel_conn_tooltip()
        if getattr(self, "_mascot_quip_bubble", None) is not None:
            try:
                self._mascot_quip_bubble.destroy()
            except Exception:
                pass
            self._mascot_quip_bubble = None

        self._setup_styles()

        for fn in list(getattr(self, "_theme_hooks", [])):
            try:
                fn()
            except Exception:
                pass

        # 刷新所有动态状态控件与双态专属视觉
        self._switch_tab(getattr(self, "_active_tab", "home"), animate=False)
        self._apply_xmas_accent_colors(bool(getattr(self, "_xmas_active", False)), animate=False)
        self._sync_mode_segment_styles(animate=False)
        self._sync_skill_mode_segment_styles(animate=False)
        self._sync_focus_chip_styles()
        self._sync_rec_chip_styles()
        self._sync_theme_segment_styles()

        if self.cb_strategy is not None:
            try:
                self.cb_strategy.refresh_theme(outer_bg=self._theme["surface"], theme=self._theme)
            except Exception:
                pass

        # 同步 HUD 开关文字色
        lbl_hud = getattr(self, "_hud_state_lbl", None)
        if lbl_hud is not None:
            try:
                enabled = bool(self.var_hud_enabled.get())
                lbl_hud.configure(
                    bg=self._theme["surface"],
                    fg=self._theme["ok_fg"] if enabled else self._theme["muted"],
                )
            except Exception:
                pass

        # 同步连接状态指示点
        if hasattr(self, "var_status_badge"):
            self._set_connection_status(
                getattr(self, "_status_level", "warn"),
                self.var_status_badge.get(),
            )

        # 同步今日进度微型胶囊
        if isinstance(getattr(self, "_last_daily_memo_info", None), dict):
            self._apply_daily_memo_info(self._last_daily_memo_info)

        # 同步更新按钮与跟拍按钮
        if getattr(self, "btn_update", None) is not None:
            upd_kw = dict(getattr(self, "_last_update_btn_kwargs", {}))
            if upd_kw:
                self._sync_update_buttons(**upd_kw)
        self._sync_live_scan_buttons_theme()

        # 同步看板娘贴纸（按新 header_bg 与圣诞帽渲染）与圣诞彩灯
        self._refresh_mascot_sticker(animate=False)
        if getattr(self, "_xmas_in_window", False):
            self._redraw_xmas_garland()

    def _sync_live_scan_buttons_theme(self) -> None:
        T = self._t()
        note_active, equip_active = getattr(self, "_last_live_scan_active", (False, False))
        for btn, is_active in (
            (getattr(self, "btn_note_live_scan", None), note_active),
            (getattr(self, "btn_equip_live_scan", None), equip_active),
        ):
            if btn is None:
                continue
            try:
                if is_active:
                    btn.configure(
                        outer_bg=T["surface"],
                        bg=T["primary"],
                        hover_bg=T["primary_hover"],
                        fg="#FFFFFF",
                        hover_fg="#FFFFFF",
                        border=T["primary"],
                        hover_border=T["primary_hover"],
                        icon_color="#FFFFFF",
                        disabled_bg=T["disabled_bg"],
                        disabled_fg=T["disabled_fg"],
                    )
                else:
                    btn.configure(
                        outer_bg=T["surface"],
                        bg=T["secondary_btn"],
                        hover_bg=T["secondary_btn_hover"],
                        fg=T["ink"],
                        hover_fg=T["ink"],
                        border=T["border_soft"],
                        hover_border=T["chip_hover_border"],
                        icon_color=T["blue"],
                        disabled_bg=T["disabled_bg"],
                        disabled_fg=T["disabled_fg"],
                    )
            except Exception:
                pass

    def _refresh_mascot_sticker(self, animate: bool = False) -> None:
        item = self._current_mascot()
        if not item:
            self.var_mascot_name.set("")
            return
        self.var_mascot_name.set(f"★ {item['name']}")
        if self._mascot_btn is None:
            return
        try:
            T = self._t()
            xmas_on = bool(getattr(self, "_xmas_active", False))
            m_sz = self._mascot_sticker_size()
            img_norm = render_mascot_sticker_image(
                item["path"],
                size=m_sz,
                hover=False,
                bg_hex=T["header_bg"],
                santa_hat=xmas_on,
                theme=T,
            )
            img_hov = render_mascot_sticker_image(
                item["path"],
                size=m_sz,
                hover=True,
                bg_hex=T["header_bg"],
                santa_hat=xmas_on,
                theme=T,
            )
            if img_norm is None:
                return
            photo_norm = _pil_to_tk_photo(img_norm)
            if photo_norm is None:
                return
            self._mascot_photo_normal = photo_norm
            self._mascot_photo_hover = _pil_to_tk_photo(img_hov) or self._mascot_photo_normal
            if animate and getattr(self, "root", None) is not None:
                pop_scales = (0.86, 1.09, 0.97)
                frames = []
                for sc in pop_scales:
                    im = render_mascot_sticker_image(
                        item["path"],
                        size=m_sz,
                        hover=True,
                        bg_hex=T["header_bg"],
                        content_scale=sc,
                        santa_hat=xmas_on,
                        theme=T,
                    )
                    ph = _pil_to_tk_photo(im) if im is not None else None
                    if ph is not None:
                        frames.append(ph)
                frames.append(self._mascot_photo_normal)
                self._mascot_pop_frames = frames
                self._cancel_anim("mascot_pop")

                def _step(idx: int = 0) -> None:
                    if getattr(self, "_closing", False) or self._mascot_btn is None:
                        return
                    if idx >= len(frames):
                        self._anim_jobs.pop("mascot_pop", None)
                        return
                    try:
                        self._mascot_btn.configure(image=frames[idx])
                    except Exception:
                        return
                    if idx + 1 < len(frames):
                        self._anim_jobs["mascot_pop"] = self.root.after(34, lambda: _step(idx + 1))
                    else:
                        self._anim_jobs.pop("mascot_pop", None)

                _step(0)
            else:
                self._mascot_btn.configure(image=self._mascot_photo_normal)
        except Exception:
            pass

    def _show_mascot_quip(self, item: dict) -> None:
        raw_quip = item["quip"]
        if getattr(self, "_xmas_active", False) and MASCOT_XMAS_QUIPS:
            raw_quip = MASCOT_XMAS_QUIPS[(int(item.get("char_id") or 0) + self._mascot_index) % len(MASCOT_XMAS_QUIPS)]
        quip_text = f"★ {item['name']}：{raw_quip}"
        self.var_mascot_quip.set(quip_text)
        if not hasattr(self, "root") or self.root is None:
            return
        try:
            T = self._t()
            self._cancel_anim("mascot_bubble_in")
            self._cancel_anim("mascot_bubble_out")
            if self._mascot_quip_after_id is not None:
                self.root.after_cancel(self._mascot_quip_after_id)
                self._mascot_quip_after_id = None
            if self._mascot_quip_bubble is not None:
                self._mascot_quip_bubble.destroy()
                self._mascot_quip_bubble = None

            bubble = tk.Frame(self.root, bg=T["bg"])
            _attach_rounded_bg(
                bubble,
                radius=self._s(9),
                fill=T["gold_soft"],
                outline=T["bubble_border"],
                outline_w=1,
                outer_bg=T["bg"],
                shadow_color=T["bubble_shadow"],
                shadow_dy=self._s(2),
            )
            tk.Label(
                bubble,
                text=quip_text,
                bg=T["gold_soft"],
                fg=T["gold_fg"] if getattr(self, "_is_dark_theme", False) else T["ink"],
                font=self._font(8, bold=True),
                padx=self._s(8),
                pady=self._s(2),
            ).pack(padx=self._s(3), pady=(self._s(3), self._s(5)))
            bx = self._s(74)
            start_y, target_y = float(self._s(54)), float(self._s(66))
            bubble.place(x=bx, y=int(start_y))
            bubble.lift()
            self._mascot_quip_bubble = bubble
            t0 = time.monotonic()

            def _slide_in() -> None:
                if getattr(self, "_closing", False) or self._mascot_quip_bubble is not bubble:
                    return
                dt = (time.monotonic() - t0) / 0.16
                if dt >= 1.0:
                    try:
                        bubble.place(x=bx, y=int(target_y))
                    except Exception:
                        pass
                    self._anim_jobs.pop("mascot_bubble_in", None)
                    return
                y_now = start_y + (target_y - start_y) * _ease_out_back(dt)
                try:
                    bubble.place(x=bx, y=int(round(y_now)))
                except Exception:
                    return
                self._anim_jobs["mascot_bubble_in"] = self.root.after(16, _slide_in)

            _slide_in()
            self._mascot_quip_after_id = self.root.after(3400, self._hide_mascot_quip)
        except Exception:
            pass

    def _hide_mascot_quip(self) -> None:
        self._mascot_quip_after_id = None
        bubble = self._mascot_quip_bubble
        if bubble is None:
            return
        if getattr(self, "_closing", False) or getattr(self, "root", None) is None:
            try:
                bubble.destroy()
            except Exception:
                pass
            self._mascot_quip_bubble = None
            return
        self._cancel_anim("mascot_bubble_in")
        self._cancel_anim("mascot_bubble_out")
        t0 = time.monotonic()
        bx = self._s(74)
        y_from = float(self._s(62))
        y_delta = float(self._s(11))

        def _slide_out() -> None:
            if self._mascot_quip_bubble is not bubble:
                return
            dt = (time.monotonic() - t0) / 0.12
            if dt >= 1.0 or getattr(self, "_closing", False):
                try:
                    bubble.destroy()
                except Exception:
                    pass
                if self._mascot_quip_bubble is bubble:
                    self._mascot_quip_bubble = None
                self._anim_jobs.pop("mascot_bubble_out", None)
                return
            y_now = y_from - y_delta * _ease_out_cubic(dt)
            try:
                bubble.place(x=bx, y=int(round(y_now)))
            except Exception:
                pass
            self._anim_jobs["mascot_bubble_out"] = self.root.after(16, _slide_out)

        _slide_out()

    def _on_rotate_mascot(self, _event=None) -> None:
        """点击顶栏 Q 版贴纸轮换篮球少女，记住偏好并弹出轻快应援气泡。"""
        if not self._mascot_items:
            return
        if len(self._mascot_items) > 1:
            self._mascot_index = (self._mascot_index + 1) % len(self._mascot_items)
        item = self._current_mascot()
        if not item:
            return
        if not getattr(self, "_preview_mode", False):
            prefs = load_launcher_ui_prefs(pc.BASE_DIR)
            prefs["mascot_char_id"] = item["char_id"]
            save_launcher_ui_prefs(prefs, pc.BASE_DIR)
        self._refresh_mascot_sticker(animate=True)
        self._show_mascot_quip(item)

    def _setup_styles(self) -> None:
        T = self._t()
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Anime.TCombobox",
            fieldbackground=T["surface"],
            background=T["well"],
            foreground=T["text"],
            selectbackground=T["surface"],
            selectforeground=T["text"],
            arrowcolor=T["text_secondary"],
            bordercolor=T["border_soft"],
            lightcolor=T["border_soft"],
            darkcolor=T["border_soft"],
            padding=(10, 7),
            font=self._font(9),
        )
        style.map(
            "Anime.TCombobox",
            fieldbackground=[("readonly", T["surface"]), ("focus", T["surface"])],
            foreground=[("readonly", T["text"]), ("disabled", T["muted"])],
            background=[("active", T["well_hover"]), ("pressed", T["input_press"])],
            bordercolor=[("focus", T["blue"]), ("hover", T["blue"])],
            lightcolor=[("focus", T["blue"]), ("hover", T["blue"])],
            darkcolor=[("focus", T["blue"]), ("hover", T["blue"])],
            arrowcolor=[("active", T["blue"]), ("hover", T["blue"])],
            selectbackground=[("readonly", T["surface"])],
            selectforeground=[("readonly", T["text"])],
        )
        # 下拉弹出列表同步当前日/夜主题高对比风格，杜绝黑底黑字或白底白字
        try:
            self.root.option_add("*TCombobox*Listbox.background", T["surface"])
            self.root.option_add("*TCombobox*Listbox.foreground", T["text"])
            self.root.option_add("*TCombobox*Listbox.selectBackground", T["blue"])
            self.root.option_add("*TCombobox*Listbox.selectForeground", "#FFFFFF")
            self.root.option_add("*TCombobox*Listbox.font", self._font(9))
        except Exception:
            pass
        # 禁用 TCombobox 等中间选项控件默认的鼠标滚轮切项行为，防止滚动页面时误改策略/偏科配置
        for cls_name in ("TCombobox", "TSpinbox", "TScale"):
            for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
                try:
                    self.root.unbind_class(cls_name, seq)
                except Exception:
                    pass
        style.configure(
            "Anime.Vertical.TScrollbar",
            background=T["scroll_thumb"],
            troughcolor=T["bg"],
            bordercolor=T["bg"],
            lightcolor=T["scroll_thumb"],
            darkcolor=T["scroll_thumb"],
            arrowcolor=T["border"],
            relief="flat",
            width=self._s(8),
        )
        style.map(
            "Anime.Vertical.TScrollbar",
            background=[("active", T["scroll_thumb_hover"]), ("pressed", T["blue_deep"])],
        )

    def _sync_scroll_layout(self, _event=None) -> None:
        if self._scroll_canvas is None or self._cards_host is None:
            return
        try:
            c_w = self._scroll_canvas.winfo_width()
            c_h = self._scroll_canvas.winfo_height()
            if c_w > 40 and self._scroll_window_id is not None:
                self._scroll_canvas.itemconfigure(self._scroll_window_id, width=c_w)
                min_wrap = self._s(220)
                for lbl, inset in self._wrap_labels:
                    try:
                        lbl.configure(wraplength=max(min_wrap, c_w - inset))
                    except Exception:
                        pass
            req_h = self._cards_host.winfo_reqheight()
            self._scroll_canvas.configure(scrollregion=(0, 0, max(c_w, 1), max(req_h, 1)))
            if self._scroll_bar is not None:
                need_scroll = req_h > max(c_h, 1) + 2
                if need_scroll and not self._scroll_bar.winfo_ismapped():
                    self._scroll_bar.pack(side="right", fill="y", padx=(0, 4), pady=(0, 4))
                elif not need_scroll and self._scroll_bar.winfo_ismapped():
                    self._scroll_bar.pack_forget()
                    self._scroll_canvas.yview_moveto(0.0)
        except Exception:
            pass

    def _on_combobox_mousewheel(self, event) -> str:
        """收起态下拉框上的滚轮事件只滚动外层页面（若需要），绝不篡改当前选中的选项。"""
        self._on_mousewheel(event)
        return "break"

    def _guard_combobox_wheel(self, cb: ttk.Combobox) -> None:
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            cb.bind(seq, self._on_combobox_mousewheel)
        cb.bind(
            "<<ComboboxSelected>>",
            lambda _e, w=cb: (w.selection_clear(), self.root.focus_set()),
            add="+",
        )

    def _on_mousewheel(self, event) -> None:
        if self._scroll_canvas is None or self._cards_host is None:
            return
        try:
            w = getattr(event, "widget", None)
            # 展开后的下拉弹出列表（Tcl popdown Listbox）或独立子窗口滚动时，不联动主面板滚动条
            if isinstance(w, str):
                if "popdown" in w.lower():
                    return
            elif isinstance(w, tk.Misc):
                if w.winfo_toplevel() != self.root:
                    return
                if str(w.winfo_class()) in ("Listbox", "Text"):
                    return
            if self._cards_host.winfo_reqheight() <= self._scroll_canvas.winfo_height() + 2:
                return
            if getattr(event, "num", None) == 4:
                self._scroll_canvas.yview_scroll(-2, "units")
            elif getattr(event, "num", None) == 5:
                self._scroll_canvas.yview_scroll(2, "units")
            elif getattr(event, "delta", 0):
                step = -1 if event.delta > 0 else 1
                units = max(1, int(abs(event.delta) / 120)) * 2
                self._scroll_canvas.yview_scroll(step * units, "units")
        except Exception:
            pass

    def _cancel_anim(self, key: str) -> None:
        jobs = getattr(self, "_anim_jobs", None)
        if not isinstance(jobs, dict):
            return
        job = jobs.pop(key, None)
        if job is not None and getattr(self, "root", None) is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _animate_widget_colors(
        self,
        widget: tk.Widget,
        *,
        bg_to: Optional[str] = None,
        fg_to: Optional[str] = None,
        duration_ms: int = 120,
        key: Optional[str] = None,
    ) -> None:
        """对 Tk 组件的 bg / fg 做短促丝滑的 RGB 插值过渡（零依赖、可随时打断）。"""
        if getattr(self, "_closing", False) or getattr(self, "root", None) is None:
            return
        anim_key = key or f"col:{id(widget)}"
        self._cancel_anim(anim_key)
        try:
            bg_from = str(widget.cget("bg")) if bg_to is not None else None
            fg_from = str(widget.cget("fg")) if fg_to is not None else None
        except Exception:
            return
        if (bg_to is None or (bg_from or "").lower() == bg_to.lower()) and (
            fg_to is None or (fg_from or "").lower() == fg_to.lower()
        ):
            return
        if duration_ms <= 0:
            try:
                kw = {}
                if bg_to is not None:
                    kw["bg"] = bg_to
                if fg_to is not None:
                    kw["fg"] = fg_to
                if kw:
                    widget.configure(**kw)
            except Exception:
                pass
            return

        t0 = time.monotonic()
        dur_s = max(0.03, duration_ms / 1000.0)

        def _tick() -> None:
            if getattr(self, "_closing", False):
                return
            u = (time.monotonic() - t0) / dur_s
            if u >= 1.0:
                kw = {}
                if bg_to is not None:
                    kw["bg"] = bg_to
                if fg_to is not None:
                    kw["fg"] = fg_to
                try:
                    widget.configure(**kw)
                except Exception:
                    pass
                self._anim_jobs.pop(anim_key, None)
                return
            e = _ease_out_cubic(u)
            kw = {}
            if bg_to is not None and bg_from is not None:
                kw["bg"] = _lerp_hex(bg_from, bg_to, e)
            if fg_to is not None and fg_from is not None:
                kw["fg"] = _lerp_hex(fg_from, fg_to, e)
            try:
                widget.configure(**kw)
            except Exception:
                self._anim_jobs.pop(anim_key, None)
                return
            self._anim_jobs[anim_key] = self.root.after(16, _tick)

        _tick()

    def _save_hud_cfg(self) -> dict:
        """统一保存 hud_config；本地预览模式（--preview）不写入磁盘以保护真实配置。"""
        if getattr(self, "_preview_mode", False):
            return self.hud_cfg
        self.hud_cfg = lc.save_hud_config(self.hud_cfg)
        if os.path.exists(lc.HUD_CONFIG_FILE):
            try:
                self._hud_cfg_mtime = os.path.getmtime(lc.HUD_CONFIG_FILE)
            except OSError:
                pass
        return self.hud_cfg

    def _flash_strategy_saved(self, label_text: str = "✓ 已生效") -> None:
        """切换流派/偏科/选技后，策略卡右上角短闪薄荷绿确认再淡出留白。"""
        lbl = getattr(self, "_strategy_status_lbl", None)
        if lbl is None or getattr(self, "_closing", False) or getattr(self, "root", None) is None:
            return
        self._cancel_anim("strategy_saved_reset")
        self._cancel_anim("strategy_saved_fade")
        try:
            lbl.configure(text=label_text, fg=self._t()["ok_fg"])
        except Exception:
            return

        def _restore() -> None:
            if getattr(self, "_closing", False):
                return
            try:
                lbl.configure(text="")
            except Exception:
                return

        self._anim_jobs["strategy_saved_reset"] = self.root.after(1350, _restore)

    def _is_window_visible(self) -> bool:
        root = getattr(self, "root", None)
        if root is None or getattr(self, "_closing", False):
            return False
        try:
            if str(root.state()) in ("iconic", "withdrawn"):
                return False
            return bool(root.winfo_viewable())
        except Exception:
            return False

    def _on_root_unmap(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.root:
            return
        self._cancel_anim("status_dot_pulse")

    def _on_root_map(self, event=None) -> None:
        if event is not None and getattr(event, "widget", None) is not self.root:
            return
        if getattr(self, "_status_level", "") == "ok" and "status_dot_pulse" not in getattr(self, "_anim_jobs", {}):
            self._start_status_dot_pulse()
        self._refresh_dashboard_live_summary(force=False)

    def _start_status_dot_pulse(self) -> None:
        """运行正常（ok）时让连接状态绿点做极克制的柔和呼吸（窗口隐藏/缩进托盘时零唤醒）。"""
        self._cancel_anim("status_dot_pulse")
        if getattr(self, "_closing", False) or getattr(self, "root", None) is None:
            return
        if getattr(self, "_status_level", "") != "ok" or self._status_dot_lbl is None:
            return
        if not self._is_window_visible():
            return
        t0 = time.monotonic()

        def _tick() -> None:
            if getattr(self, "_closing", False) or getattr(self, "_status_level", "") != "ok":
                self._anim_jobs.pop("status_dot_pulse", None)
                return
            if not self._is_window_visible() or self._status_dot_lbl is None:
                self._anim_jobs.pop("status_dot_pulse", None)
                return
            # 2.4s 正弦周期，在薄荷绿与浅青薄荷间轻微呼吸
            wave = 0.5 - 0.5 * math.cos((time.monotonic() - t0) * (2.0 * math.pi / 2.4))
            col = _lerp_hex(self._t()["ok_dot"], "#72E8C6", wave * 0.72)
            try:
                self._status_dot_lbl.configure(fg=col)
            except Exception:
                self._anim_jobs.pop("status_dot_pulse", None)
                return
            self._anim_jobs["status_dot_pulse"] = self.root.after(70, _tick)

        _tick()

    def _animate_accent_bar(self, tab_key: str, animate: bool = True) -> None:
        """切页时让顶部橙+金双色运动彩带平滑滑移，提供轻量空间连续性。"""
        orange_bar = getattr(self, "_accent_orange_bar", None)
        gold_bar = getattr(self, "_accent_gold_bar", None)
        accent_bar = getattr(self, "_accent_bar", None)
        if orange_bar is None or gold_bar is None or accent_bar is None:
            return
        bar_h = self._s(3)
        orange_w = self._s(124)
        gold_w = self._s(28)
        total_w = orange_w + gold_w
        try:
            bar_w = max(self._s(360), int(accent_bar.winfo_width() or self._s(548)))
        except Exception:
            bar_w = self._s(548)
        target_x = 0.0 if tab_key == "home" else float(max(self._s(120), bar_w - total_w))
        self._cancel_anim("accent_slide")
        if not animate or getattr(self, "root", None) is None:
            self._accent_pos_x = target_x
            try:
                orange_bar.place(x=int(round(target_x)), y=0, width=orange_w, height=bar_h)
                gold_bar.place(x=int(round(target_x + orange_w)), y=0, width=gold_w, height=bar_h)
            except Exception:
                pass
            return

        start_x = float(getattr(self, "_accent_pos_x", 0.0))
        if abs(target_x - start_x) < 1.0:
            return
        t0 = time.monotonic()

        def _tick() -> None:
            if getattr(self, "_closing", False):
                return
            u = (time.monotonic() - t0) / 0.19
            if u >= 1.0:
                self._accent_pos_x = target_x
                try:
                    orange_bar.place(x=int(round(target_x)), y=0, width=orange_w, height=bar_h)
                    gold_bar.place(x=int(round(target_x + orange_w)), y=0, width=gold_w, height=bar_h)
                except Exception:
                    pass
                self._anim_jobs.pop("accent_slide", None)
                return
            cur_x = start_x + (target_x - start_x) * _ease_out_cubic(u)
            self._accent_pos_x = cur_x
            try:
                orange_bar.place(x=int(round(cur_x)), y=0, width=orange_w, height=bar_h)
                gold_bar.place(x=int(round(cur_x + orange_w)), y=0, width=gold_w, height=bar_h)
            except Exception:
                return
            self._anim_jobs["accent_slide"] = self.root.after(16, _tick)

        _tick()

    def _bind_hover(self, widget: tk.Widget, normal_bg: str, hover_bg: str, press_bg: Optional[str] = None) -> None:
        p_bg = press_bg or _darken_hex(hover_bg, 0.91)
        state = {"inside": False}

        def _enter(_e):
            state["inside"] = True
            try:
                if str(widget.cget("state")) != "disabled":
                    self._animate_widget_colors(widget, bg_to=hover_bg, duration_ms=110)
            except Exception:
                pass

        def _leave(_e):
            state["inside"] = False
            try:
                if str(widget.cget("state")) != "disabled":
                    self._animate_widget_colors(widget, bg_to=normal_bg, duration_ms=130)
            except Exception:
                pass

        def _press(_e):
            try:
                if str(widget.cget("state")) != "disabled":
                    self._cancel_anim(f"col:{id(widget)}")
                    widget.configure(bg=p_bg)
            except Exception:
                pass

        def _release(_e):
            try:
                if str(widget.cget("state")) != "disabled":
                    target = hover_bg if state["inside"] else normal_bg
                    self._animate_widget_colors(widget, bg_to=target, duration_ms=110)
            except Exception:
                pass

        widget.bind("<Enter>", _enter, add="+")
        widget.bind("<Leave>", _leave, add="+")
        widget.bind("<ButtonPress-1>", _press, add="+")
        widget.bind("<ButtonRelease-1>", _release, add="+")

    def _bind_segment_button_feel(self, btn: tk.Button, is_active_fn) -> None:
        """为分段胶囊按钮补齐悬停浅高亮与按下瞬沉阻尼感。"""
        def _enter(_e):
            try:
                T = self._t()
                if is_active_fn():
                    self._animate_widget_colors(btn, bg_to=T["blue_deep"], duration_ms=100)
                else:
                    self._animate_widget_colors(btn, bg_to=T["well_hover"], fg_to=T["ink"], duration_ms=100)
            except Exception:
                pass

        def _leave(_e):
            try:
                T = self._t()
                if is_active_fn():
                    self._animate_widget_colors(btn, bg_to=T["seg_active_bg"], fg_to=T["seg_active_fg"], duration_ms=120)
                else:
                    self._animate_widget_colors(btn, bg_to=T["well"], fg_to=T["text_secondary"], duration_ms=120)
            except Exception:
                pass

        def _press(_e):
            try:
                T = self._t()
                self._cancel_anim(f"col:{id(btn)}")
                if is_active_fn():
                    btn.configure(bg=_darken_hex(T["blue_deep"], 0.90))
                else:
                    btn.configure(bg=_darken_hex(T["well_hover"], 0.92), fg=T["ink"])
            except Exception:
                pass

        btn.bind("<Enter>", _enter, add="+")
        btn.bind("<Leave>", _leave, add="+")
        btn.bind("<ButtonPress-1>", _press, add="+")

    @staticmethod
    def _format_short_dir(path: Optional[str]) -> str:
        raw = str(path or "").strip()
        if not raw:
            return ""
        norm = raw.replace("\\", "/").rstrip("/")
        parts = [p for p in norm.split("/") if p]
        if len(parts) >= 2:
            tail = "/".join(parts[-2:])
            return f"…/{tail}"
        return norm

    def _make_card(
        self,
        parent: tk.Widget,
        title: Optional[str] = None,
        right_text: Optional[str] = None,
        right_var: Optional[tk.StringVar] = None,
        right_fg: Optional[str] = None,
        right_fg_key: Optional[str] = None,
        pady_bottom: int = 10,
        accent_color: Optional[str] = None,
        accent_key: Optional[str] = None,
    ) -> tuple[tk.Frame, Optional[tk.Frame]]:
        """创建 2× 超采样抗锯齿真圆角漫画浮卡（12px 圆角 + 钴蓝描边 + 3px 偏移影，支持日/夜实时换肤）。"""
        T = self._t()
        outer = tk.Frame(parent, bg=T["bg"])
        outer.pack(fill="x", padx=self._s(16), pady=(0, self._s(pady_bottom)))
        card_ow = round(1.75 * min(1.4, max(1.0, float(getattr(self, "_dpi_scale", 1.0) or 1.0))), 2)
        _attach_rounded_bg(
            outer,
            radius=self._s(12),
            fill=T["surface"],
            outline=T["card_border"],
            outline_w=card_ow,
            outer_bg=T["bg"],
            shadow_color=T["card_shadow"],
            shadow_dx=self._s(3),
            shadow_dy=self._s(3),
        )
        self._bind_theme_rounded(
            outer,
            fill="surface",
            outline="card_border",
            outer_bg="bg",
            shadow_color="card_shadow",
        )

        hdr_row = None
        if title:
            hdr_row = tk.Frame(outer, bg=T["surface"])
            hdr_row.pack(fill="x", padx=(self._s(14), self._s(17)), pady=(self._s(12), self._s(9)))
            self._bind_theme_bg(hdr_row, "surface")
            ak = accent_key or ("blue" if accent_color is None else None)
            acc_bar = tk.Frame(
                hdr_row,
                bg=(T[ak] if ak else accent_color),
                width=self._s(3),
                height=self._s(13),
            )
            acc_bar.pack(side="left", padx=(0, self._s(7)))
            if ak:
                self._bind_theme_bg(acc_bar, ak)
            lbl_title = tk.Label(
                hdr_row,
                text=title,
                bg=T["surface"],
                fg=T["ink"],
                font=self._font(9, bold=True),
                anchor="w",
            )
            lbl_title.pack(side="left")
            self._bind_theme_fg(lbl_title, "surface", "ink")
            if right_var is not None:
                rfk = right_fg_key or ("blue" if right_fg is None else None)
                rl = tk.Label(
                    hdr_row,
                    textvariable=right_var,
                    bg=T["surface"],
                    fg=(T[rfk] if rfk else right_fg),
                    font=self._font(8, bold=True),
                    anchor="e",
                )
                rl.pack(side="right")
                if rfk:
                    self._bind_theme_fg(rl, "surface", rfk)
                else:
                    self._bind_theme_bg(rl, "surface")
            elif right_text is not None:
                rfk = right_fg_key or ("muted" if right_fg is None else None)
                rl = tk.Label(
                    hdr_row,
                    text=right_text,
                    bg=T["surface"],
                    fg=(T[rfk] if rfk else right_fg),
                    font=self._font(8, bold=True),
                    anchor="e",
                )
                rl.pack(side="right")
                if rfk:
                    self._bind_theme_fg(rl, "surface", rfk)
                else:
                    self._bind_theme_bg(rl, "surface")

        body = tk.Frame(outer, bg=T["surface"])
        body.pack(fill="x", padx=(self._s(14), self._s(17)), pady=(0 if title else self._s(12), self._s(16)))
        self._bind_theme_bg(body, "surface")
        return body, hdr_row

    def _schedule_conn_tooltip(self, widget: tk.Widget) -> None:
        self._cancel_conn_tooltip()
        detail = str(getattr(self, "_conn_detail_text", "") or "").strip()
        if not detail or getattr(self, "_closing", False) or getattr(self, "root", None) is None:
            return
        self._conn_tooltip_after_id = self.root.after(320, lambda: self._show_conn_tooltip(widget, detail))

    def _show_conn_tooltip(self, widget: tk.Widget, text: str) -> None:
        self._conn_tooltip_after_id = None
        if getattr(self, "_closing", False) or not text:
            return
        self._hide_conn_tooltip()
        try:
            T = self._t()
            x = widget.winfo_rootx() + 4
            y = widget.winfo_rooty() + widget.winfo_height() + 6
            tw = tk.Toplevel(self.root)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x}+{y}")
            tw.configure(bg=T["tooltip_bg"])
            tk.Label(
                tw,
                text=text,
                bg=T["tooltip_bg"],
                fg=T["tooltip_fg"],
                font=self._font(8),
                padx=8,
                pady=4,
            ).pack()
            self._conn_tooltip_win = tw
        except Exception:
            self._conn_tooltip_win = None

    def _cancel_conn_tooltip(self, _event=None) -> None:
        aid = getattr(self, "_conn_tooltip_after_id", None)
        if aid is not None and getattr(self, "root", None) is not None:
            try:
                self.root.after_cancel(aid)
            except Exception:
                pass
        self._conn_tooltip_after_id = None
        self._hide_conn_tooltip()

    def _hide_conn_tooltip(self) -> None:
        tw = getattr(self, "_conn_tooltip_win", None)
        if tw is not None:
            try:
                tw.destroy()
            except Exception:
                pass
        self._conn_tooltip_win = None

    def _set_connection_status(self, level: str, text: str) -> None:
        self._status_level = level
        self.var_status_badge.set(text)
        # 仅在未定位目录或日志异常时在首页卡片 1 右上角亮出「选择目录」引导，正常已连接保持极简留白
        btn_dir = getattr(self, "_btn_dir_missing", None)
        if btn_dir is not None:
            try:
                has_valid_dir = bool(getattr(self, "log_dir", None) and os.path.isdir(self.log_dir))
                need_prompt_btn = (level == "err") or (level != "ok" and not has_valid_dir)
                if need_prompt_btn:
                    if btn_dir.winfo_manager() != "pack":
                        btn_dir.pack(side="right")
                else:
                    if btn_dir.winfo_manager() == "pack":
                        btn_dir.pack_forget()
            except Exception:
                pass
        if self._status_dot_lbl is None:
            return
        T = self._t()
        self._cancel_anim("status_dot_pulse")
        dot_color = {
            "ok": T["ok_dot"],
            "warn": T["warn_dot"],
            "err": T["err_dot"],
        }.get(level, T["muted"])
        try:
            self._status_dot_lbl.configure(bg=T["surface"], fg=dot_color)
        except Exception:
            pass
        if level == "ok":
            self._start_status_dot_pulse()

    def _switch_tab(self, tab_key: str, animate: bool = True) -> None:
        if tab_key not in self._tab_frames:
            return
        T = self._t()
        self._active_tab = tab_key
        for k, frame in self._tab_frames.items():
            if k == tab_key:
                frame.pack(fill="x", expand=True)
            else:
                frame.pack_forget()
        for k, btn in self._tab_buttons.items():
            if k == tab_key:
                btn.configure(
                    outer_bg=T["header_well"],
                    bg=T["seg_active_bg"],
                    hover_bg=T["blue_deep"],
                    fg=T["seg_active_fg"],
                    hover_fg="#FFFFFF",
                    font=self._font(9, bold=True),
                )
            else:
                btn.configure(
                    outer_bg=T["header_well"],
                    bg=T["header_well"],
                    hover_bg=T["header_well_hover"],
                    fg=T["header_muted"],
                    hover_fg=T["header_hover_fg"],
                    font=self._font(9),
                )
        self._animate_accent_bar(tab_key, animate=animate)
        if self._scroll_canvas is not None:
            try:
                self._scroll_canvas.yview_moveto(0.0)
            except Exception:
                pass
        self.root.after(15, self._sync_scroll_layout)

    def _select_diegetic_mode(self, mode_val: str) -> None:
        if self.var_diegetic_mode.get() == mode_val:
            return
        self.var_diegetic_mode.set(mode_val)
        self._on_diegetic_mode_changed()

    def _sync_mode_segment_styles(self, animate: bool = True) -> None:
        T = self._t()
        cur = self.var_diegetic_mode.get()
        for val, btn in self._mode_buttons.items():
            if val == cur:
                btn.configure(
                    outer_bg=T["well"],
                    bg=T["seg_active_bg"],
                    hover_bg=T["blue_deep"],
                    fg=T["seg_active_fg"],
                    hover_fg="#FFFFFF",
                    font=self._font(8, bold=True),
                )
            else:
                btn.configure(
                    outer_bg=T["well"],
                    bg=T["well"],
                    hover_bg=T["well_hover"],
                    fg=T["text_secondary"],
                    hover_fg=T["ink"],
                    font=self._font(8),
                )

    def _select_skill_mode(self, mode_val: str) -> None:
        norm = "combat" if str(mode_val).strip().lower() == "combat" else "score"
        if self.var_skill_mode.get() == norm:
            return
        self.var_skill_mode.set(norm)
        self._on_skill_mode_changed()

    def _sync_skill_mode_segment_styles(self, animate: bool = True) -> None:
        T = self._t()
        cur = self.var_skill_mode.get()
        for val, btn in self._skill_mode_buttons.items():
            if val == cur:
                btn.configure(
                    outer_bg=T["well"],
                    bg=T["seg_active_bg"],
                    hover_bg=T["blue_deep"],
                    fg=T["seg_active_fg"],
                    hover_fg="#FFFFFF",
                    icon_color="#FFFFFF",
                    font=self._font(8, bold=True),
                )
            else:
                btn.configure(
                    outer_bg=T["well"],
                    bg=T["well"],
                    hover_bg=T["well_hover"],
                    fg=T["text_secondary"],
                    hover_fg=T["ink"],
                    icon_color=T["muted"],
                    font=self._font(8),
                )

    def _select_focus_stat(self, full_label: str) -> None:
        if self.var_focus_stat.get() == full_label:
            return
        self.var_focus_stat.set(full_label)
        self._on_focus_changed()

    def _select_focus_bonus(self, full_label: str) -> None:
        if self.var_focus_bonus.get() == full_label:
            return
        self.var_focus_bonus.set(full_label)
        self._on_focus_changed()

    def _sync_focus_chip_styles(self) -> None:
        T = self._t()
        cur_stat = self.var_focus_stat.get()
        for full_lbl, btn in self._focus_chip_buttons.items():
            if full_lbl == cur_stat:
                btn.configure(
                    outer_bg=T["surface"],
                    bg=T["blue"],
                    hover_bg=T["blue_deep"],
                    fg="#FFFFFF",
                    hover_fg="#FFFFFF",
                    border=T["blue"],
                    hover_border=T["blue_deep"],
                    font=self._font(8, bold=True),
                )
            else:
                btn.configure(
                    outer_bg=T["surface"],
                    bg=T["chip_bg"],
                    hover_bg=T["chip_hover"],
                    fg=T["text_secondary"],
                    hover_fg=T["ink"],
                    border=T["chip_border"],
                    hover_border=T["chip_hover_border"],
                    font=self._font(8),
                )
        cur_bonus = self.var_focus_bonus.get()
        for full_lbl, btn in self._focus_bonus_buttons.items():
            if full_lbl == cur_bonus:
                btn.configure(
                    outer_bg=T["well"],
                    bg=T["blue"],
                    hover_bg=T["blue_deep"],
                    fg="#FFFFFF",
                    hover_fg="#FFFFFF",
                    font=self._font(8, bold=True),
                )
            else:
                btn.configure(
                    outer_bg=T["well"],
                    bg=T["well"],
                    hover_bg=T["well_hover"],
                    fg=T["text_secondary"],
                    hover_fg=T["ink"],
                    font=self._font(8),
                )

    def _toggle_rec_module(self, key: str) -> None:
        var = self.var_recs.get(key)
        if var is None:
            return
        var.set(not bool(var.get()))
        self._on_recs_changed()

    def _sync_rec_chip_styles(self) -> None:
        T = self._t()
        for key, btn in self._rec_chip_buttons.items():
            var = self.var_recs.get(key)
            enabled = bool(var.get()) if var is not None else True
            if enabled:
                btn.configure(
                    outer_bg=T["surface"],
                    bg=T["rec_on_bg"],
                    hover_bg=T["rec_on_hover"],
                    fg=T["ink"],
                    hover_fg=T["ink"],
                    border=T["rec_on_border"],
                    hover_border=T["blue"],
                    icon="check_circle_on",
                    icon_color=T["blue"],
                    font=self._font(9, bold=True),
                )
            else:
                btn.configure(
                    outer_bg=T["surface"],
                    bg=T["rec_off_bg"],
                    hover_bg=T["rec_off_hover"],
                    fg=T["muted"],
                    hover_fg=T["text_secondary"],
                    border=T["rec_off_border"],
                    hover_border=T["chip_hover_border"],
                    icon="check_circle_off",
                    icon_color=T["rec_off_icon"],
                    font=self._font(9),
                )

    def _on_skill_mode_changed(self) -> None:
        norm = "combat" if str(self.var_skill_mode.get()).strip().lower() == "combat" else "score"
        self.hud_cfg["skill_mode"] = norm
        self._save_hud_cfg()
        self._sync_skill_mode_segment_styles(animate=True)
        self._flash_strategy_saved("✓ 选技已切换")
        if hasattr(self, "hud") and self.hud:
            self.hud.set_hud_config(self.hud_cfg, state=(self.mirror.state if self.mirror else None))
        self._render_current_state(force=True)

    def _refresh_recs_summary(self) -> None:
        total = len(self.var_recs)
        enabled = sum(1 for v in self.var_recs.values() if v.get())
        if enabled == total:
            self.var_recs_summary.set(f"推荐模块 · 全部开启（{enabled}/{total}）")
        elif enabled == 0:
            self.var_recs_summary.set(f"推荐模块 · 已全部关闭（0/{total}）")
        else:
            self.var_recs_summary.set(f"推荐模块 · 已开启 {enabled}/{total} 项")
        self._sync_rec_chip_styles()
        # 首页策略卡右上角：仅在非全开时轻现「模块 X/7 ›」，全开保持留白
        btn_badge = getattr(self, "_btn_mods_badge", None)
        if btn_badge is not None:
            try:
                if enabled < total:
                    btn_badge.configure(text=f"模块 {enabled}/{total} ›")
                    if btn_badge.winfo_manager() != "pack":
                        btn_badge.pack(side="right", padx=(0, 8))
                else:
                    btn_badge.pack_forget()
            except Exception:
                pass
        # 设置页「恢复全开」：仅在非全开时出现，全开隐藏
        btn_all = getattr(self, "_btn_recs_all_on", None)
        if btn_all is not None:
            try:
                if enabled < total:
                    if btn_all.winfo_manager() != "pack":
                        btn_all.pack(side="right")
                else:
                    btn_all.pack_forget()
            except Exception:
                pass

    def _sync_focus_bonus_visibility(self) -> None:
        """选「不偏科」时隐藏右侧倍率二段器，选具体属性时原地展开（零卡片高度抖动）。"""
        self._sync_focus_chip_styles()
        track = getattr(self, "_focus_bonus_track", None)
        if track is None:
            return
        sel_stat = self.var_focus_stat.get()
        stat_id = next((sid for sid, lbl in FOCUS_STAT_OPTIONS if lbl == sel_stat), None)
        try:
            if stat_id is None:
                if track.winfo_manager() == "pack":
                    track.pack_forget()
            else:
                if track.winfo_manager() != "pack":
                    track.pack(side="right")
        except Exception:
            pass

    def _on_enable_all_recs(self) -> None:
        for var in self.var_recs.values():
            var.set(True)
        self._on_recs_changed()

    # ==================== 圣诞节日氛围：系统页开关 + 顶部彩条与顶栏彩灯 ====================

    def _xmas_accent_palette(self, active: bool) -> dict[str, str]:
        T = self._t()
        if active:
            return dict(XMAS_ACCENT_COLORS_DARK if getattr(self, "_is_dark_theme", False) else XMAS_ACCENT_COLORS_LIGHT)
        return {
            "base": T["blue"],
            "primary": T["primary"],
            "gold": T["gold"],
        }

    def _apply_xmas_accent_colors(self, active: bool, animate: bool = True) -> None:
        pal = self._xmas_accent_palette(active)
        pairs = (
            (self._accent_bar, pal["base"]),
            (self._accent_orange_bar, pal["primary"]),
            (self._accent_gold_bar, pal["gold"]),
        )
        for widget, target_bg in pairs:
            if widget is None:
                continue
            try:
                if animate:
                    self._animate_widget_colors(widget, bg_to=target_bg, duration_ms=220)
                else:
                    widget.configure(bg=target_bg)
            except Exception:
                pass

    def _redraw_xmas_garland(self, _event=None) -> None:
        cv = self._xmas_garland_canvas
        if cv is None:
            return
        try:
            T = self._t()
            is_dark = bool(getattr(self, "_is_dark_theme", False))
            bg_hex = T["header_bg"]
            cv.configure(bg=bg_hex)
            h = int(self._xmas_garland_h)
            # 熄灭态保持画布为纯 header_bg 固定留白（零高度变动、零窗口抖动）
            if h <= 1 or not self._xmas_active:
                cv.delete("all")
                self._xmas_bulb_ids = []
                self._xmas_garland_photo = None
                return
            w = max(320, int(cv.winfo_width() or 548))
            bulb_n = _XMAS_BULB_COUNT
            self._xmas_bulb_lit = [True] * bulb_n

            pil_im = render_xmas_garland_image(
                w,
                h,
                self._xmas_bulb_lit,
                is_dark=is_dark,
                bg_hex=bg_hex,
            )
            photo = _pil_to_tk_photo(pil_im) if pil_im is not None else None
            cv.delete("all")
            self._xmas_bulb_ids = []
            if photo is not None:
                self._xmas_garland_photo = photo
                cv.create_image(0, 0, anchor="nw", image=photo)
                return

            # 缺 Pillow 安全回退
            hs = max(0.8, float(h) / float(_XMAS_GARLAND_FULL_H))
            seg_count = 4
            seg_w = w / float(seg_count)
            pts: list[float] = []
            for s in range(seg_count):
                x0 = s * seg_w
                xm = x0 + seg_w * 0.5
                x1 = (s + 1) * seg_w
                pts.extend([x0, 1.5 * hs, xm, min(h - 4.0 * hs, 5.5 * hs), x1, 1.5 * hs])
            cv.create_line(*pts, fill="#4E6896" if is_dark else "#B6C6DF", width=1.1 * hs, smooth=True)
            pal = _XMAS_BULB_PALETTE_DARK if is_dark else _XMAS_BULB_PALETTE_LIGHT
            for i in range(bulb_n):
                bx = (i + 0.5) * (w / float(bulb_n))
                local_u = ((bx % seg_w) / seg_w) * 2.0 - 1.0
                sag = (1.0 - local_u * local_u) * 3.5 * hs
                by = min(h - 3.6 * hs, 3.2 * hs + sag)
                col = pal[i % len(pal)]
                bid = cv.create_oval(
                    bx - 2.0 * hs, by - 1.4 * hs, bx + 2.0 * hs, by + 2.6 * hs, fill=col, outline=""
                )
                self._xmas_bulb_ids.append(bid)
        except Exception:
            pass

    def _set_xmas_festival(self, active: bool) -> None:
        """统一设置圣诞节日氛围状态：零位移同步系统页开关、顶部彩条、彩灯与看板娘圣诞帽。"""
        if not self._xmas_in_window:
            return
        target = bool(active)
        self._xmas_active = target

        if getattr(self, "var_xmas_festival", None) is not None:
            try:
                if bool(self.var_xmas_festival.get()) != target:
                    self.var_xmas_festival.set(target)
            except Exception:
                pass
        sw = getattr(self, "_settings_toggles", {}).get("xmas_festival")
        if sw is not None:
            try:
                sw.sync_from_var(animate=False)
            except Exception:
                pass

        if not getattr(self, "_preview_mode", False):
            prefs = load_launcher_ui_prefs(pc.BASE_DIR)
            if self._xmas_active:
                prefs.pop("xmas_dismissed_year", None)
            else:
                prefs["xmas_dismissed_year"] = str(datetime.now().year)
            save_launcher_ui_prefs(prefs, pc.BASE_DIR)

        self._apply_xmas_accent_colors(self._xmas_active, animate=False)
        self._redraw_xmas_garland()
        self._refresh_mascot_sticker(animate=False)

    def _on_toggle_xmas_from_settings(self) -> None:
        """系统页「圣诞节日氛围」开关回调。"""
        if not self._xmas_in_window:
            return
        self._set_xmas_festival(bool(self.var_xmas_festival.get()))

    def _build_ui(self) -> None:
        T = self._t()
        # ── 0. 顶部运动三色滑移彩带（圣诞窗口期为红/金/松绿） ──
        init_pal = self._xmas_accent_palette(self._xmas_active)
        bar_h = self._s(3)
        orange_w = self._s(124)
        gold_w = self._s(28)
        accent_bar = tk.Frame(self.root, bg=init_pal["base"], height=bar_h)
        accent_bar.pack(fill="x")
        accent_bar.pack_propagate(False)
        self._accent_bar = accent_bar
        self._accent_orange_bar = tk.Frame(accent_bar, bg=init_pal["primary"], width=orange_w, height=bar_h)
        self._accent_orange_bar.place(x=0, y=0, width=orange_w, height=bar_h)
        self._accent_gold_bar = tk.Frame(accent_bar, bg=init_pal["gold"], width=gold_w, height=bar_h)
        self._accent_gold_bar.place(x=orange_w, y=0, width=gold_w, height=bar_h)
        accent_bar.bind("<Configure>", lambda _e: self._animate_accent_bar(self._active_tab, animate=False))

        # ── 1. 顶栏（看板娘徽章 + 品牌版本 + 圆角导航胶囊） ──
        header_shell = tk.Frame(self.root, bg=T["header_bg"])
        header_shell.pack(fill="x")
        self._header_shell = header_shell
        self._bind_theme_bg(header_shell, "header_bg")
        top = tk.Frame(header_shell, bg=T["header_bg"])
        top.pack(
            fill="x",
            padx=self._s(16),
            pady=(self._s(11), 0) if self._xmas_in_window else (self._s(12), self._s(12)),
        )
        self._header_top_frame = top
        self._bind_theme_bg(top, "header_bg")
        if self._xmas_in_window:
            garland_cv = tk.Canvas(
                header_shell,
                height=self._xmas_garland_h,
                bg=T["header_bg"],
                bd=0,
                highlightthickness=0,
            )
            garland_cv.pack(fill="x")
            garland_cv.bind("<Configure>", self._redraw_xmas_garland)
            self._xmas_garland_canvas = garland_cv
            self._bind_theme_bg(garland_cv, "header_bg")
        hdr_div = tk.Frame(header_shell, bg=T["header_divider"], height=1)
        hdr_div.pack(fill="x")
        self._bind_theme_bg(hdr_div, "header_divider")

        brand_left = tk.Frame(top, bg=T["header_bg"])
        brand_left.pack(side="left")
        self._bind_theme_bg(brand_left, "header_bg")

        # 可点击轮换 Q 版看板娘贴纸（缺 Pillow 或缺图时静默降级）
        if self._mascot_items:
            m_sz = self._mascot_sticker_size()
            first_img = render_mascot_sticker_image(
                self._current_mascot()["path"],
                size=m_sz,
                hover=False,
                bg_hex=T["header_bg"],
                santa_hat=self._xmas_active,
                theme=T,
            )
            if first_img is not None:
                try:
                    photo_norm = _pil_to_tk_photo(first_img)
                    if photo_norm is None:
                        raise RuntimeError("PhotoImage unavailable")
                    self._mascot_photo_normal = photo_norm
                    hov_img = render_mascot_sticker_image(
                        self._current_mascot()["path"],
                        size=m_sz,
                        hover=True,
                        bg_hex=T["header_bg"],
                        santa_hat=self._xmas_active,
                        theme=T,
                    )
                    self._mascot_photo_hover = _pil_to_tk_photo(hov_img) or self._mascot_photo_normal
                    mascot_lbl = tk.Label(
                        brand_left,
                        image=self._mascot_photo_normal,
                        bg=T["header_bg"],
                        bd=0,
                        highlightthickness=0,
                        cursor="hand2",
                    )
                    mascot_lbl.pack(side="left", padx=(0, self._s(10)))
                    mascot_lbl.bind("<Button-1>", self._on_rotate_mascot)
                    mascot_lbl.bind(
                        "<Enter>",
                        lambda _e, w=mascot_lbl: w.configure(image=self._mascot_photo_hover)
                        if self._mascot_photo_hover is not None
                        else None,
                    )
                    mascot_lbl.bind(
                        "<Leave>",
                        lambda _e, w=mascot_lbl: w.configure(image=self._mascot_photo_normal)
                        if self._mascot_photo_normal is not None
                        else None,
                    )
                    self._mascot_btn = mascot_lbl
                    self._bind_theme_bg(mascot_lbl, "header_bg")
                except Exception:
                    self._mascot_btn = None

        brand_row = tk.Frame(brand_left, bg=T["header_bg"])
        brand_row.pack(side="left")
        self._bind_theme_bg(brand_row, "header_bg")
        lbl_brand = tk.Label(
            brand_row,
            text="HoopCoach",
            bg=T["header_bg"],
            fg=T["header_fg"],
            font=self._font(12, bold=True),
            anchor="w",
        )
        lbl_brand.pack(side="left")
        self._bind_theme_fg(lbl_brand, "header_bg", "header_fg")
        ver_wrap = tk.Frame(brand_row, bg=T["header_bg"])
        ver_wrap.pack(side="left", padx=(self._s(7), 0), pady=(self._s(2), 0))
        self._ver_wrap = ver_wrap
        _attach_rounded_bg(
            ver_wrap,
            radius=self._s(6),
            fill=T["header_badge_bg"],
            outline=T["header_border"],
            outline_w=1,
            outer_bg=T["header_bg"],
        )
        self._bind_theme_rounded(
            ver_wrap,
            fill="header_badge_bg",
            outline="header_border",
            outer_bg="header_bg",
        )
        lbl_ver = tk.Label(
            ver_wrap,
            text=str(self._app_meta.get("version") or "v0.10.2"),
            bg=T["header_badge_bg"],
            fg=T["header_muted"],
            font=self._font(8),
            padx=self._s(5),
            pady=0,
        )
        lbl_ver.pack(padx=self._s(2), pady=self._s(2))
        self._ver_lbl = lbl_ver
        self._bind_theme_fg(lbl_ver, "header_badge_bg", "header_muted")

        if self._mascot_items:
            cur_m = self._current_mascot()
            self.var_mascot_name.set(f"★ {cur_m['name']}")

        # 右侧真圆角分段导航胶囊：实时护航 | 偏好与工具
        tab_track = tk.Frame(top, bg=T["header_bg"])
        tab_track.pack(side="right")
        _attach_rounded_bg(
            tab_track,
            radius=self._s(9),
            fill=T["header_well"],
            outline=T["header_border"],
            outline_w=1,
            outer_bg=T["header_bg"],
        )
        self._bind_theme_rounded(
            tab_track,
            fill="header_well",
            outline="header_border",
            outer_bg="header_bg",
        )
        tab_inner = tk.Frame(tab_track, bg=T["header_well"])
        tab_inner.pack(padx=self._s(3), pady=self._s(3))
        self._bind_theme_bg(tab_inner, "header_well")

        for idx, (tab_key, tab_label) in enumerate((("home", "实时护航"), ("settings", "偏好与工具"))):
            tb = _PillButton(
                tab_inner,
                text=tab_label,
                command=lambda k=tab_key: self._switch_tab(k),
                font=self._font(9),
                outer_bg=T["header_well"],
                bg=T["header_well"],
                hover_bg=T["header_well_hover"],
                fg=T["header_muted"],
                hover_fg=T["header_hover_fg"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(7),
                padx=self._s(11),
                pady=self._s(4),
                height=self._s(28),
            )
            tb.pack(side="left", padx=(0, self._s(2)) if idx == 0 else (0, 0))
            self._tab_buttons[tab_key] = tb

        # ── 1.4 非侵入式新版提醒 / 赛季赶工公告横幅（默认隐藏 0 占位，绝不自动弹窗抢焦点） ──
        self._update_banner_host = tk.Frame(self.root, bg=T["bg"])
        self._update_banner_host.pack(fill="x", padx=self._s(16), pady=(0, 0))
        self._bind_theme_bg(self._update_banner_host, "bg")
        self._update_banner_frame = tk.Frame(
            self._update_banner_host,
            bg=T["upd_banner_bg"],
            highlightbackground=T["upd_banner_border"],
            highlightthickness=1,
            padx=self._s(10),
            pady=self._s(5),
        )
        self._lbl_update_banner = tk.Label(
            self._update_banner_frame,
            textvariable=self.var_update_banner,
            bg=T["upd_banner_bg"],
            fg=T["upd_banner_fg"],
            font=self._font(8, bold=True),
            anchor="w",
            justify="left",
            wraplength=self._s(300),
        )
        self._lbl_update_banner.pack(side="left", fill="x", expand=True)
        self._update_banner_btns = tk.Frame(self._update_banner_frame, bg=T["upd_banner_bg"])
        self._update_banner_btns.pack(side="right", padx=(self._s(6), 0))
        self._btn_update_banner_action = tk.Button(
            self._update_banner_btns,
            text="立即更新",
            command=self._on_click_update,
            bg=T["upd_banner_btn_bg"],
            fg="#101B33",
            activebackground=T["upd_banner_btn_hover"],
            activeforeground="#101B33",
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=self._font(8, bold=True),
            padx=self._s(9),
            pady=self._s(3),
            cursor="hand2",
        )
        self._btn_update_banner_dismiss = tk.Button(
            self._update_banner_btns,
            text="×",
            command=self._on_dismiss_update_banner,
            bg=T["upd_banner_bg"],
            fg=T["upd_banner_fg"],
            activebackground=T["upd_banner_bg"],
            activeforeground=T["upd_banner_fg"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=self._font(10, bold=True),
            padx=self._s(5),
            pady=self._s(1),
            cursor="hand2",
        )
        self._btn_update_banner_dismiss.pack(side="right")

        self._bind_theme_fn(self._apply_update_banner_theme)

        # ── 1.5 运行期异常非侵入式莓红告警横幅（默认隐藏，捕获异常时亮出，绝不抢游戏焦点） ──
        self._error_banner_host = tk.Frame(self.root, bg=T["bg"])
        self._error_banner_host.pack(fill="x", padx=self._s(16), pady=(0, 0))
        self._bind_theme_bg(self._error_banner_host, "bg")
        self._error_banner_frame = tk.Frame(
            self._error_banner_host,
            bg=T["err_banner_bg"],
            highlightbackground=T["err_banner_border"],
            highlightthickness=1,
            padx=self._s(10),
            pady=self._s(6),
        )
        lbl_err_b = tk.Label(
            self._error_banner_frame,
            textvariable=self.var_error_banner,
            bg=T["err_banner_bg"],
            fg=T["err_banner_fg"],
            font=self._font(8, bold=True),
            anchor="w",
            justify="left",
            wraplength=self._s(250),
        )
        lbl_err_b.pack(side="left", fill="x", expand=True)
        err_btns = tk.Frame(self._error_banner_frame, bg=T["err_banner_bg"])
        err_btns.pack(side="right", padx=(self._s(6), 0))
        btn_err_report = tk.Button(
            err_btns,
            text="一键上报",
            command=self._on_report_active_runtime_error,
            bg="#E11D48",
            fg="#FFFFFF",
            activebackground="#BE123C",
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            font=self._font(8, bold=True),
            padx=self._s(8),
            pady=self._s(2),
            cursor="hand2",
        )
        btn_err_report.pack(side="left", padx=(0, self._s(4)))
        btn_err_dismiss = tk.Button(
            err_btns,
            text="忽略",
            command=self._on_dismiss_error_banner,
            bg=T["err_banner_btn_bg"],
            fg=T["err_banner_fg"],
            activebackground=T["err_banner_btn_hover"],
            relief="flat",
            bd=0,
            highlightbackground=T["err_banner_btn_border"],
            highlightthickness=1,
            font=self._font(8),
            padx=self._s(6),
            pady=self._s(2),
            cursor="hand2",
        )
        btn_err_dismiss.pack(side="left", padx=(0, self._s(4)))
        btn_err_mute = tk.Button(
            err_btns,
            text="本次不再提示",
            command=self._on_mute_runtime_error_prompts,
            bg=T["err_banner_bg"],
            fg=T["err_banner_fg"],
            activebackground=T["err_banner_btn_hover"],
            relief="flat",
            bd=0,
            font=self._font(8),
            padx=self._s(4),
            pady=self._s(2),
            cursor="hand2",
        )
        btn_err_mute.pack(side="left")

        def _sync_err_banner_theme() -> None:
            pal = self._t()
            try:
                self._error_banner_frame.configure(
                    bg=pal["err_banner_bg"],
                    highlightbackground=pal["err_banner_border"],
                )
                lbl_err_b.configure(bg=pal["err_banner_bg"], fg=pal["err_banner_fg"])
                err_btns.configure(bg=pal["err_banner_bg"])
                btn_err_dismiss.configure(
                    bg=pal["err_banner_btn_bg"],
                    fg=pal["err_banner_fg"],
                    activebackground=pal["err_banner_btn_hover"],
                    highlightbackground=pal["err_banner_btn_border"],
                )
                btn_err_mute.configure(
                    bg=pal["err_banner_bg"],
                    fg=pal["err_banner_fg"],
                    activebackground=pal["err_banner_btn_hover"],
                )
            except Exception:
                pass

        self._bind_theme_fn(_sync_err_banner_theme)

        # ── 2. 极简底栏（已去掉冗余的底部实时推荐条，仅保留轻量上手指南/反馈与新版提醒） ──
        bottom_wrap = tk.Frame(self.root, bg=T["bg"])
        bottom_wrap.pack(fill="x", side="bottom", padx=self._s(16), pady=(self._s(2), self._s(10)))
        self._bottom_wrap = bottom_wrap
        self._bind_theme_bg(bottom_wrap, "bg")

        util_row = tk.Frame(bottom_wrap, bg=T["bg"])
        util_row.pack(fill="x")
        self._util_row = util_row
        self._bind_theme_bg(util_row, "bg")
        # 底部更新按钮平时隐藏（设置页已有「检查更新」），仅检测到新版本时亮金胶囊弹出
        self.btn_update = _PillButton(
            util_row,
            text="检查更新",
            command=self._on_click_update,
            font=self._font(8, bold=True),
            outer_bg=T["bg"],
            bg=T["bg"],
            hover_bg=T["well"],
            fg=T["text_secondary"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(7),
            padx=self._s(9),
            pady=self._s(3),
            height=self._s(24),
        )

        btn_fb_link = _PillButton(
            util_row,
            text="反馈 / 提建议",
            command=self._on_open_feedback,
            font=self._font(8, bold=True),
            outer_bg=T["bg"],
            bg=T["feedback_bg"],
            hover_bg=T["feedback_hover"],
            fg=T["feedback_fg"],
            hover_fg=T["blue"],
            border=T["feedback_border"],
            hover_border=T["blue"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(8),
            padx=self._s(10),
            pady=self._s(3),
            height=self._s(24),
        )
        btn_fb_link.pack(side="right")
        self._bind_theme_pill(
            btn_fb_link,
            outer_bg="bg",
            bg="feedback_bg",
            hover_bg="feedback_hover",
            fg="feedback_fg",
            hover_fg="blue",
            border="feedback_border",
            hover_border="blue",
        )

        btn_legend = _PillButton(
            util_row,
            text="上手指南",
            command=self._on_open_quickstart_legend,
            font=self._font(8),
            outer_bg=T["bg"],
            bg=T["bg"],
            hover_bg=T["well"],
            fg=T["muted"],
            hover_fg=T["blue"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(6),
            padx=self._s(8),
            pady=self._s(3),
            height=self._s(24),
        )
        btn_legend.pack(side="right", padx=(0, self._s(4)))
        self._bind_theme_pill(
            btn_legend,
            outer_bg="bg",
            bg="bg",
            hover_bg="well",
            fg="muted",
            hover_fg="blue",
        )

        if self._preview_mode:
            btn_demo = _PillButton(
                util_row,
                text="切演示态",
                command=self._on_cycle_preview_demo,
                font=self._font(8, bold=True),
                outer_bg=T["bg"],
                bg=T["gold_soft"],
                hover_bg=T["gold"],
                fg=T["gold_fg"],
                hover_fg=T["warn_fg"],
                border=T["border_soft"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(6),
                padx=self._s(9),
                pady=self._s(2),
                height=self._s(24),
            )
            btn_demo.pack(side="left")
            self._btn_preview_demo = btn_demo
            self._bind_theme_pill(
                btn_demo,
                outer_bg="bg",
                bg="gold_soft",
                hover_bg="gold",
                fg="gold_fg",
                hover_fg="warn_fg",
                border="border_soft",
            )

        # ── 3. 中间自适应内容区（大屏零滚动条，高 DPI 小屏自动显现细滚动条） ──
        scroll_wrap = tk.Frame(self.root, bg=T["bg"])
        scroll_wrap.pack(fill="both", expand=True, pady=(self._s(12), 0))
        self._scroll_wrap = scroll_wrap
        self._bind_theme_bg(scroll_wrap, "bg")
        self._scroll_canvas = tk.Canvas(
            scroll_wrap,
            bg=T["bg"],
            highlightthickness=0,
            bd=0,
        )
        self._bind_theme_bg(self._scroll_canvas, "bg")
        self._scroll_bar = ttk.Scrollbar(
            scroll_wrap,
            orient="vertical",
            command=self._scroll_canvas.yview,
            style="Anime.Vertical.TScrollbar",
        )
        self._scroll_canvas.configure(yscrollcommand=self._scroll_bar.set)
        self._scroll_canvas.pack(side="left", fill="both", expand=True)

        self._cards_host = tk.Frame(self._scroll_canvas, bg=T["bg"])
        self._bind_theme_bg(self._cards_host, "bg")
        self._scroll_window_id = self._scroll_canvas.create_window(
            (0, 0),
            window=self._cards_host,
            anchor="nw",
        )
        self._cards_host.bind("<Configure>", self._sync_scroll_layout)
        self._scroll_canvas.bind("<Configure>", self._sync_scroll_layout)
        self.root.bind_all("<MouseWheel>", self._on_mousewheel)
        self.root.bind_all("<Button-4>", self._on_mousewheel)
        self.root.bind_all("<Button-5>", self._on_mousewheel)

        # 搭建两个页签容器
        tab_home = tk.Frame(self._cards_host, bg=T["bg"])
        tab_settings = tk.Frame(self._cards_host, bg=T["bg"])
        self._bind_theme_bg(tab_home, "bg")
        self._bind_theme_bg(tab_settings, "bg")
        self._tab_frames = {"home": tab_home, "settings": tab_settings}

        self._build_home_tab(tab_home)
        self._build_settings_tab(tab_settings)
        self._switch_tab("home", animate=False)
        self.root.after(40, self._sync_scroll_layout)

    def _sync_scan_status_visibility(self, *_args) -> None:
        """卡片 3 底部轻提示条显隐联动：空串零高度隐藏，有长文案时独立展开并按窗宽自动折行。"""
        bar = getattr(self, "_scan_status_bar", None)
        if bar is None:
            return
        try:
            txt = str(self.var_scan_status.get() or "").strip()
            if txt:
                lbl = getattr(self, "_lbl_scan_status", None)
                if lbl is not None and self._scroll_canvas is not None:
                    c_w = int(self._scroll_canvas.winfo_width() or 0)
                    if c_w > 40:
                        lbl.configure(wraplength=max(self._s(220), c_w - self._s(82)))
                if bar.winfo_manager() != "pack":
                    bar.pack(fill="x", pady=(self._s(8), 0))
            else:
                if bar.winfo_manager() == "pack":
                    bar.pack_forget()
            self._sync_scroll_layout()
        except Exception:
            pass

    def _build_home_tab(self, parent: tk.Frame) -> None:
        T = self._t()
        # ── 卡片 1：实时护航中控台（去低频目录按钮，现代滑动总开关 + 真圆角二段切换） ──
        c1, _ = self._make_card(parent, title=None, pady_bottom=10)

        conn_row = tk.Frame(c1, bg=T["surface"])
        conn_row.pack(fill="x")
        self._bind_theme_bg(conn_row, "surface")
        self._status_dot_lbl = tk.Label(
            conn_row,
            text="●",
            bg=T["surface"],
            fg=T["warn_dot"],
            font=self._font(10),
        )
        self._status_dot_lbl.pack(side="left", padx=(0, self._s(6)))
        lbl_status = tk.Label(
            conn_row,
            textvariable=self.var_status_badge,
            bg=T["surface"],
            fg=T["ink"],
            font=self._font(10, bold=True),
            anchor="w",
            justify="left",
        )
        lbl_status.pack(side="left")
        lbl_status.bind("<Enter>", lambda _e, w=lbl_status: self._schedule_conn_tooltip(w))
        lbl_status.bind("<Leave>", self._cancel_conn_tooltip)
        self._bind_theme_fg(lbl_status, "surface", "ink")

        lbl_dir_short = tk.Label(
            conn_row,
            textvariable=self.var_dir_short,
            bg=T["surface"],
            fg=T["muted"],
            font=self._font(8),
            anchor="w",
            justify="left",
        )
        lbl_dir_short.pack(side="left", fill="x", expand=True, padx=(self._s(10), self._s(6)))
        lbl_dir_short.bind("<Enter>", lambda _e, w=lbl_dir_short: self._schedule_conn_tooltip(w))
        lbl_dir_short.bind("<Leave>", self._cancel_conn_tooltip)
        self._bind_theme_fg(lbl_dir_short, "surface", "muted")

        # 低频「选择目录」默认隐藏，仅在未绑定目录或读取异常时亮出引导
        self._btn_dir_missing = _PillButton(
            conn_row,
            text="选择目录",
            command=self._on_choose_game_dir,
            font=self._font(8, bold=True),
            outer_bg=T["surface"],
            bg=T["gold_soft"],
            hover_bg=T["warn_hover_soft"],
            fg=T["gold_fg"],
            border=T["gold"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(7),
            padx=self._s(9),
            pady=self._s(3),
            height=self._s(24),
            icon="folder",
            icon_size=self._s(11),
            icon_color=T["gold_fg"],
        )
        self._bind_theme_pill(
            self._btn_dir_missing,
            outer_bg="surface",
            bg="gold_soft",
            hover_bg="warn_hover_soft",
            fg="gold_fg",
            border="gold",
            icon_color="gold_fg",
        )

        # 极淡分隔线
        c1_div = tk.Frame(c1, bg=T["divider"], height=1)
        c1_div.pack(fill="x", pady=self._s(10))
        self._bind_theme_bg(c1_div, "divider")

        # 左侧现代滑动总开关 + 状态标签；右侧真圆角显示模式分段器
        hud_row = tk.Frame(c1, bg=T["surface"])
        hud_row.pack(fill="x")
        self._bind_theme_bg(hud_row, "surface")

        hud_ctrl = tk.Frame(hud_row, bg=T["surface"], cursor="hand2")
        hud_ctrl.pack(side="left")
        self.btn_toggle_hud = hud_ctrl
        self._bind_theme_bg(hud_ctrl, "surface")

        sw = _ToggleSwitch(
            hud_ctrl,
            variable=self.var_hud_enabled,
            command=self._on_toggle_hud,
            width=self._s(42),
            height=self._s(23),
            outer_bg=T["surface"],
            on_bg=T["hud_on_bg"],
            off_bg=T["toggle_off_bg"],
        )
        sw.pack(side="left", padx=(0, self._s(9)))
        self._hud_toggle_switch = sw
        self._bind_theme_toggle(sw, "surface", "hud_on_bg", "toggle_off_bg")

        lbl_hud_title = tk.Label(
            hud_ctrl,
            text="游戏内悬浮窗",
            bg=T["surface"],
            fg=T["ink"],
            font=self._font(9, bold=True),
            cursor="hand2",
        )
        lbl_hud_title.pack(side="left")
        lbl_hud_title.bind("<Button-1>", lambda _e: self._on_toggle_hud())
        self._bind_theme_fg(lbl_hud_title, "surface", "ink")

        lbl_hud_state = tk.Label(
            hud_ctrl,
            text="已开启",
            bg=T["surface"],
            fg=T["ok_fg"],
            font=self._font(8, bold=True),
            cursor="hand2",
        )
        lbl_hud_state.pack(side="left", padx=(self._s(6), 0))
        lbl_hud_state.bind("<Button-1>", lambda _e: self._on_toggle_hud())
        self._hud_state_lbl = lbl_hud_state

        mode_track = tk.Frame(hud_row, bg=T["surface"])
        mode_track.pack(side="right")
        _attach_rounded_bg(
            mode_track,
            radius=self._s(8),
            fill=T["well"],
            outline=T["border_soft"],
            outline_w=1,
            outer_bg=T["surface"],
        )
        self._bind_theme_rounded(
            mode_track,
            fill="well",
            outline="border_soft",
            outer_bg="surface",
        )
        mode_inner = tk.Frame(mode_track, bg=T["well"])
        mode_inner.pack(padx=self._s(3), pady=self._s(3))
        self._bind_theme_bg(mode_inner, "well")
        for idx, (val, lbl) in enumerate((("diegetic", "贴身角标"), ("compact", "紧凑浮窗"))):
            mb = _PillButton(
                mode_inner,
                text=lbl,
                command=lambda v=val: self._select_diegetic_mode(v),
                font=self._font(8),
                outer_bg=T["well"],
                bg=T["well"],
                hover_bg=T["well_hover"],
                fg=T["text_secondary"],
                hover_fg=T["ink"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(6),
                padx=self._s(10),
                pady=self._s(3),
                height=self._s(26),
            )
            mb.pack(side="left", padx=(0, self._s(2)) if idx == 0 else (0, 0))
            self._mode_buttons[val] = mb

        # ── 卡片 2：育成策略（偏科一键战术胶囊 + 选技二段器 + 自绘流派下拉） ──
        c2, c2_hdr = self._make_card(
            parent,
            title="育成策略",
            right_text="",
            right_fg_key="ok_fg",
            pady_bottom=10,
            accent_key="blue",
        )
        if c2_hdr is not None:
            for ch in c2_hdr.winfo_children():
                if isinstance(ch, tk.Label) and str(ch.cget("anchor")) == "e":
                    self._strategy_status_lbl = ch
                    break
            btn_mods_badge = _PillButton(
                c2_hdr,
                text="",
                command=lambda: self._switch_tab("settings"),
                font=self._font(8),
                outer_bg=T["surface"],
                bg=T["surface"],
                hover_bg=T["well"],
                fg=T["muted"],
                hover_fg=T["blue"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(6),
                padx=self._s(7),
                pady=self._s(2),
                height=self._s(22),
            )
            self._btn_mods_badge = btn_mods_badge
            self._bind_theme_pill(
                btn_mods_badge,
                outer_bg="surface",
                bg="surface",
                hover_bg="well",
                fg="muted",
                hover_fg="blue",
            )

        # 2-1. 高频「偏科引导」：7 颗一键战术胶囊 + 右上原地展开 1.15×/1.30× 倍率二段器（按实测行高锁定防抖动且永不裁切）
        row_focus_hdr = tk.Frame(c2, bg=T["surface"])
        row_focus_hdr.pack(fill="x", pady=(0, self._s(6)))
        self._bind_theme_bg(row_focus_hdr, "surface")
        lbl_focus_title = tk.Label(
            row_focus_hdr,
            text="偏科引导",
            bg=T["surface"],
            fg=T["text_secondary"],
            font=self._font(9, bold=True),
            anchor="w",
        )
        lbl_focus_title.pack(side="left")
        self._bind_theme_fg(lbl_focus_title, "surface", "text_secondary")

        bonus_track = tk.Frame(row_focus_hdr, bg=T["surface"])
        _attach_rounded_bg(
            bonus_track,
            radius=self._s(7),
            fill=T["well"],
            outline=T["border_soft"],
            outline_w=1,
            outer_bg=T["surface"],
        )
        self._bind_theme_rounded(
            bonus_track,
            fill="well",
            outline="border_soft",
            outer_bg="surface",
        )
        bonus_pad = self._s(2)
        bonus_inner = tk.Frame(bonus_track, bg=T["well"])
        bonus_inner.pack(padx=bonus_pad, pady=bonus_pad)
        self._bind_theme_bg(bonus_inner, "well")
        bonus_btn_max_h = self._s(20)
        for idx, (_bv, full_lbl) in enumerate(FOCUS_BONUS_OPTIONS):
            short_lbl = FOCUS_BONUS_SHORT_LABELS.get(full_lbl, full_lbl)
            bb = _PillButton(
                bonus_inner,
                text=short_lbl,
                command=lambda fl=full_lbl: self._select_focus_bonus(fl),
                font=self._font(8),
                outer_bg=T["well"],
                bg=T["well"],
                hover_bg=T["well_hover"],
                fg=T["text_secondary"],
                hover_fg=T["ink"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(5),
                padx=self._s(8),
                pady=self._s(2),
                height=self._s(21),
            )
            bb.pack(side="left", padx=(0, self._s(2)) if idx == 0 else (0, 0))
            self._guard_combobox_wheel(bb)
            self._focus_bonus_buttons[full_lbl] = bb
            bonus_btn_max_h = max(bonus_btn_max_h, int(bb.winfo_reqheight()))
        self._focus_bonus_track = bonus_track
        self.cb_focus_bonus = bonus_track
        focus_hdr_h = max(
            self._s(26),
            int(lbl_focus_title.winfo_reqheight()) + self._s(4),
            bonus_btn_max_h + bonus_pad * 2 + 2,
        )
        row_focus_hdr.configure(height=focus_hdr_h)
        row_focus_hdr.pack_propagate(False)
        self._row_focus_hdr = row_focus_hdr

        focus_grid = tk.Frame(c2, bg=T["surface"])
        focus_grid.pack(fill="x", pady=(0, self._s(11)))
        self._bind_theme_bg(focus_grid, "surface")
        self._row_focus = focus_grid
        self.cb_focus_stat = focus_grid
        for idx, (_sid, full_lbl) in enumerate(FOCUS_STAT_OPTIONS):
            weight = 13 if idx == 0 else 10
            focus_grid.columnconfigure(idx, weight=weight, uniform="focuschip")
            chip_txt = FOCUS_STAT_CHIP_LABELS.get(full_lbl, full_lbl)
            chip = _PillButton(
                focus_grid,
                text=chip_txt,
                command=lambda fl=full_lbl: self._select_focus_stat(fl),
                font=self._font(8),
                outer_bg=T["surface"],
                bg=T["chip_bg"],
                hover_bg=T["chip_hover"],
                fg=T["text_secondary"],
                hover_fg=T["ink"],
                border=T["chip_border"],
                hover_border=T["chip_hover_border"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(7),
                padx=self._s(4),
                pady=self._s(4),
                height=self._s(28),
            )
            chip.grid(
                row=0,
                column=idx,
                sticky="ew",
                padx=(0, self._s(4) if idx < len(FOCUS_STAT_OPTIONS) - 1 else 0),
            )
            self._guard_combobox_wheel(chip)
            self._focus_chip_buttons[full_lbl] = chip

        # 2-2. 选技模式两段胶囊（矢量小图标，告别模糊 Emoji）
        row_skill_mode = tk.Frame(c2, bg=T["surface"])
        row_skill_mode.pack(fill="x", pady=(0, self._s(10)))
        self._bind_theme_bg(row_skill_mode, "surface")
        lbl_skill_mode = tk.Label(
            row_skill_mode,
            text="选技模式",
            bg=T["surface"],
            fg=T["text_secondary"],
            font=self._font(9, bold=True),
            width=8,
            anchor="w",
        )
        lbl_skill_mode.pack(side="left")
        self._bind_theme_fg(lbl_skill_mode, "surface", "text_secondary")
        sm_track = tk.Frame(row_skill_mode, bg=T["surface"])
        sm_track.pack(side="left")
        _attach_rounded_bg(
            sm_track,
            radius=self._s(8),
            fill=T["well"],
            outline=T["border_soft"],
            outline_w=1,
            outer_bg=T["surface"],
        )
        self._bind_theme_rounded(
            sm_track,
            fill="well",
            outline="border_soft",
            outer_bg="surface",
        )
        sm_inner = tk.Frame(sm_track, bg=T["well"])
        sm_inner.pack(padx=self._s(3), pady=self._s(3))
        self._bind_theme_bg(sm_inner, "well")
        for idx, (val, lbl, ic) in enumerate((("score", "评分优先", "trophy"), ("combat", "实战优先", "bolt"))):
            smb = _PillButton(
                sm_inner,
                text=lbl,
                command=lambda v=val: self._select_skill_mode(v),
                font=self._font(8),
                outer_bg=T["well"],
                bg=T["well"],
                hover_bg=T["well_hover"],
                fg=T["text_secondary"],
                hover_fg=T["ink"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(6),
                padx=self._s(12),
                pady=self._s(3),
                height=self._s(26),
                icon=ic,
                icon_size=self._s(12),
                icon_color=T["muted"],
            )
            smb.pack(side="left", padx=(0, self._s(2)) if idx == 0 else (0, 0))
            self._skill_mode_buttons[val] = smb

        # 2-3. 育成流派：自绘真圆角现代下拉框（零原生灰框）
        row_strat = tk.Frame(c2, bg=T["surface"])
        row_strat.pack(fill="x")
        self._row_strat = row_strat
        self._bind_theme_bg(row_strat, "surface")
        lbl_strat = tk.Label(
            row_strat,
            text="育成流派",
            bg=T["surface"],
            fg=T["text_secondary"],
            font=self._font(9, bold=True),
            width=8,
            anchor="w",
        )
        lbl_strat.pack(side="left")
        self._bind_theme_fg(lbl_strat, "surface", "text_secondary")
        cb_strat = _CustomDropdown(
            row_strat,
            variable=self.var_strategy,
            values=[lbl for _, lbl in self._strategy_options],
            on_select=self._on_strategy_changed,
            font=self._font(9),
            outer_bg=T["surface"],
            root_win=self.root,
            theme=self._theme,
            dpi_scale=self._dpi_scale,
        )
        cb_strat.pack(side="left", fill="x", expand=True)
        self._guard_combobox_wheel(cb_strat)
        self.cb_strategy = cb_strat

        # 自定义策略极简操作按钮：打开自定义目录 / 刷新列表
        btn_custom_dir = _PillButton(
            row_strat,
            text="目录",
            command=self._on_open_custom_strategy_dir,
            font=self._font(8),
            outer_bg=T["surface"],
            bg=T["input_bg"],
            hover_bg=T["input_hover"],
            fg=T["text_secondary"],
            border=T["border_soft"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(7),
            padx=self._s(8),
            pady=self._s(4),
            height=self._s(32),
        )
        btn_custom_dir.pack(side="left", padx=(self._s(6), 0))
        self._bind_theme_pill(
            btn_custom_dir,
            outer_bg="surface",
            bg="input_bg",
            hover_bg="input_hover",
            fg="text_secondary",
            border="border_soft",
        )
        self.btn_custom_strategy_dir = btn_custom_dir

        btn_custom_refresh = _PillButton(
            row_strat,
            text="↻",
            command=self._on_refresh_strategies,
            font=self._font(9, bold=True),
            outer_bg=T["surface"],
            bg=T["input_bg"],
            hover_bg=T["input_hover"],
            fg=T["text_secondary"],
            border=T["border_soft"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(7),
            padx=self._s(8),
            pady=self._s(4),
            height=self._s(32),
        )
        btn_custom_refresh.pack(side="left", padx=(self._s(4), 0))
        self._bind_theme_pill(
            btn_custom_refresh,
            outer_bg="surface",
            bg="input_bg",
            hover_bg="input_hover",
            fg="text_secondary",
            border="border_soft",
        )
        self.btn_custom_strategy_refresh = btn_custom_refresh

        # 自定义策略轻量校验提示行（仅当前选中自定义策略有温和告警或目录存在畸形 JSON 时显示）
        self._lbl_custom_strat_note = tk.Label(
            c2,
            text="",
            bg=T["surface"],
            fg=T["gold_fg"],
            font=self._font(8),
            justify="left",
            anchor="w",
            wraplength=self._s(360),
        )
        self._wrap_labels.append((self._lbl_custom_strat_note, self._s(96)))
        self._bind_theme_fg(self._lbl_custom_strat_note, "surface", "gold_fg")

        # 实验流派提示条（选中扭蛋流 / 小游戏流等实验版流派时原地展开真圆角暖金卡）
        self._strategy_warn_frame = tk.Frame(c2, bg=T["surface"])
        _attach_rounded_bg(
            self._strategy_warn_frame,
            radius=self._s(9),
            fill=T["gold_soft"],
            outline=T["gold"],
            outline_w=1,
            outer_bg=T["surface"],
        )
        self._bind_theme_rounded(
            self._strategy_warn_frame,
            fill="gold_soft",
            outline="gold",
            outer_bg="surface",
        )
        warn_inner = tk.Frame(self._strategy_warn_frame, bg=T["gold_soft"])
        warn_inner.pack(fill="x", padx=self._s(11), pady=self._s(9))
        self._bind_theme_bg(warn_inner, "gold_soft")
        self._lbl_strategy_warn = tk.Label(
            warn_inner,
            text="",
            bg=T["gold_soft"],
            fg=T["gold_fg"],
            font=self._font(8),
            justify="left",
            anchor="w",
            wraplength=self._s(360),
        )
        self._lbl_strategy_warn.pack(fill="x")
        self._wrap_labels.append((self._lbl_strategy_warn, self._s(96)))
        self._bind_theme_fg(self._lbl_strategy_warn, "gold_soft", "gold_fg")
        warn_btn_row = tk.Frame(warn_inner, bg=T["gold_soft"])
        warn_btn_row.pack(fill="x", pady=(self._s(7), 0))
        self._bind_theme_bg(warn_btn_row, "gold_soft")
        btn_strat_fb = _PillButton(
            warn_btn_row,
            text="提建议 / 反馈实测",
            command=self._on_open_strategy_feedback,
            font=self._font(8, bold=True),
            outer_bg=T["gold_soft"],
            bg=T["surface"],
            hover_bg=T["feedback_bg"],
            fg=T["feedback_fg"],
            border=T["border_soft"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(6),
            padx=self._s(9),
            pady=self._s(3),
            height=self._s(24),
        )
        btn_strat_fb.pack(side="left")
        self._bind_theme_pill(
            btn_strat_fb,
            outer_bg="gold_soft",
            bg="surface",
            hover_bg="feedback_bg",
            fg="feedback_fg",
            border="border_soft",
        )
        btn_strat_reset = _PillButton(
            warn_btn_row,
            text="↩ 切回训练流",
            command=self._on_reset_to_training_flow,
            font=self._font(8),
            outer_bg=T["gold_soft"],
            bg=T["gold_soft"],
            hover_bg=T["warn_hover_soft"],
            fg=T["gold_fg"],
            border=T["gold"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(6),
            padx=self._s(9),
            pady=self._s(3),
            height=self._s(24),
        )
        btn_strat_reset.pack(side="left", padx=(self._s(8), 0))
        self._bind_theme_pill(
            btn_strat_reset,
            outer_bg="gold_soft",
            bg="gold_soft",
            hover_bg="warn_hover_soft",
            fg="gold_fg",
            border="gold",
        )
        self._refresh_strategy_warning()

        # ── 卡片 3：战绩与配装（作战室日常进度仪表条 + 宽敞双跟拍键 + 轻扫描入口） ──
        c3, c3_hdr = self._make_card(
            parent,
            title="战绩与配装",
            pady_bottom=4,
            accent_key="primary",
        )
        self._c3_hdr = c3_hdr
        if c3_hdr is not None:
            self.btn_scan_runs = _PillButton(
                c3_hdr,
                text="扫描战绩",
                command=self._on_scan_runs,
                font=self._font(8, bold=True),
                outer_bg=T["surface"],
                bg=T["chip_bg"],
                hover_bg=T["chip_hover"],
                fg=T["text_secondary"],
                hover_fg=T["blue"],
                border=T["chip_border"],
                hover_border=T["chip_hover_border"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(6),
                padx=self._s(8),
                pady=self._s(2),
                height=self._s(23),
                icon="refresh",
                icon_size=self._s(12),
                icon_color=T["muted"],
            )
            self.btn_scan_runs.pack(side="right")
            self._bind_theme_pill(
                self.btn_scan_runs,
                outer_bg="surface",
                bg="chip_bg",
                hover_bg="chip_hover",
                fg="text_secondary",
                hover_fg="blue",
                border="chip_border",
                hover_border="chip_hover_border",
                icon_color="muted",
            )

        # 作战室主入口条（真圆角内嵌柔底，左侧同源微型进度胶囊，右侧炽橙真圆角主 CTA）
        hero_bar = tk.Frame(c3, bg=T["surface"])
        hero_bar.pack(fill="x")
        _attach_rounded_bg(
            hero_bar,
            radius=self._s(10),
            fill=T["hero_well"],
            outline=T["border_soft"],
            outline_w=1,
            outer_bg=T["surface"],
        )
        self._bind_theme_rounded(
            hero_bar,
            fill="hero_well",
            outline="border_soft",
            outer_bg="surface",
        )
        hero_inner = tk.Frame(hero_bar, bg=T["hero_well"])
        hero_inner.pack(fill="x", padx=self._s(12), pady=self._s(10))
        self._bind_theme_bg(hero_inner, "hero_well")

        hero_txt = tk.Frame(hero_inner, bg=T["hero_well"])
        hero_txt.pack(side="left", fill="x", expand=True, padx=(0, self._s(10)))
        self._bind_theme_bg(hero_txt, "hero_well")

        # 实机每日备忘微型进度胶囊行（模拟战 + 竞技场，打满自动切薄荷绿 ✓，未满中性胶囊）
        pills_row = tk.Frame(hero_txt, bg=T["hero_well"])
        pills_row.pack(fill="x")
        self._daily_pills_row = pills_row
        self._bind_theme_bg(pills_row, "hero_well")

        hm_pill = tk.Frame(pills_row, bg=T["hero_well"])
        hm_pill.pack(side="left", padx=(0, self._s(6)))
        _attach_rounded_bg(
            hm_pill,
            radius=self._s(7),
            fill=T["pill_neutral_bg"],
            outline=T["pill_neutral_border"],
            outline_w=1,
            outer_bg=T["hero_well"],
        )
        hm_lbl = tk.Label(
            hm_pill,
            text="模拟战 0/3",
            bg=T["pill_neutral_bg"],
            fg=T["pill_neutral_fg"],
            font=self._font(8, bold=True),
            padx=self._s(6),
            pady=self._s(1),
        )
        hm_lbl.pack(padx=self._s(2), pady=self._s(2))
        self._daily_hm_pill = hm_pill
        self._daily_hm_lbl = hm_lbl

        ar_pill = tk.Frame(pills_row, bg=T["hero_well"])
        ar_pill.pack(side="left")
        _attach_rounded_bg(
            ar_pill,
            radius=self._s(7),
            fill=T["pill_neutral_bg"],
            outline=T["pill_neutral_border"],
            outline_w=1,
            outer_bg=T["hero_well"],
        )
        ar_lbl = tk.Label(
            ar_pill,
            text="竞技场 0/5",
            bg=T["pill_neutral_bg"],
            fg=T["pill_neutral_fg"],
            font=self._font(8, bold=True),
            padx=self._s(6),
            pady=self._s(1),
        )
        ar_lbl.pack(padx=self._s(2), pady=self._s(2))
        self._daily_ar_pill = ar_pill
        self._daily_ar_lbl = ar_lbl

        # 冷启动未绑目录回退标题（与 pills_row 互斥显示）
        fallback_lbl = tk.Label(
            hero_txt,
            textvariable=self.var_dash_summary_title,
            bg=T["hero_well"],
            fg=T["ink"],
            font=self._font(9, bold=True),
            anchor="w",
        )
        self._daily_fallback_lbl = fallback_lbl
        self._bind_theme_fg(fallback_lbl, "hero_well", "ink")

        lbl_dash_sub = tk.Label(
            hero_txt,
            textvariable=self.var_dash_summary_sub,
            bg=T["hero_well"],
            fg=T["muted"],
            font=self._font(8),
            anchor="w",
        )
        lbl_dash_sub.pack(fill="x", pady=(self._s(4), 0))
        self._bind_theme_fg(lbl_dash_sub, "hero_well", "muted")

        btn_dash = _PillButton(
            hero_inner,
            text="打开作战室",
            command=self._on_open_dashboard,
            font=self._font(9, bold=True),
            outer_bg=T["hero_well"],
            bg=T["primary"],
            hover_bg=T["primary_hover"],
            fg="#FFFFFF",
            hover_fg="#FFFFFF",
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(9),
            padx=self._s(14),
            pady=self._s(7),
            height=self._s(36),
            icon="arrow_ur",
            icon_side="right",
            icon_size=self._s(12),
            icon_color="#FFFFFF",
        )
        btn_dash.pack(side="right")
        self.btn_open_dashboard = btn_dash
        self._bind_theme_pill(
            btn_dash,
            outer_bg="hero_well",
            bg="primary",
            hover_bg="primary_hover",
            fg="#FFFFFF",
            hover_fg="#FFFFFF",
            icon_color="#FFFFFF",
        )

        # 下方宽敞 2 等分跟拍工具键（清晰矢量相机图标，运行中直接亮起炽橙实时计数态）
        tool_grid = tk.Frame(c3, bg=T["surface"])
        tool_grid.pack(fill="x", pady=(self._s(10), 0))
        tool_grid.columnconfigure(0, weight=1, uniform="c3tool")
        tool_grid.columnconfigure(1, weight=1, uniform="c3tool")
        self._bind_theme_bg(tool_grid, "surface")

        self.btn_note_live_scan = _PillButton(
            tool_grid,
            text="跟拍笔记",
            command=self._on_toggle_note_live_scan,
            font=self._font(9, bold=True),
            outer_bg=T["surface"],
            bg=T["secondary_btn"],
            hover_bg=T["secondary_btn_hover"],
            fg=T["ink"],
            border=T["border_soft"],
            hover_border=T["chip_hover_border"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(8),
            padx=self._s(10),
            pady=self._s(6),
            height=self._s(34),
            icon="camera",
            icon_size=self._s(13),
            icon_color=T["blue"],
        )
        self.btn_note_live_scan.grid(row=0, column=0, sticky="ew", padx=(0, self._s(8)))

        self.btn_equip_live_scan = _PillButton(
            tool_grid,
            text="跟拍器材",
            command=self._on_toggle_equip_live_scan,
            font=self._font(9, bold=True),
            outer_bg=T["surface"],
            bg=T["secondary_btn"],
            hover_bg=T["secondary_btn_hover"],
            fg=T["ink"],
            border=T["border_soft"],
            hover_border=T["chip_hover_border"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(8),
            padx=self._s(10),
            pady=self._s(6),
            height=self._s(34),
            icon="camera",
            icon_size=self._s(13),
            icon_color=T["blue"],
        )
        self.btn_equip_live_scan.grid(row=0, column=1, sticky="ew")

        # 独立轻提示行（默认空串零高度隐藏；触发扫描/跟拍/刚抽卡核验提示时在卡片内优雅展开自动折行，绝不撞标题）
        scan_bar = tk.Frame(c3, bg=T["surface"])
        _attach_rounded_bg(
            scan_bar,
            radius=self._s(7),
            fill=T["hero_well"],
            outline=T["border_soft"],
            outline_w=1,
            outer_bg=T["surface"],
        )
        self._bind_theme_rounded(
            scan_bar,
            fill="hero_well",
            outline="border_soft",
            outer_bg="surface",
        )
        lbl_scan_status = tk.Label(
            scan_bar,
            textvariable=self.var_scan_status,
            bg=T["hero_well"],
            fg=T["blue"],
            font=self._font(8, bold=True),
            anchor="w",
            justify="left",
            wraplength=self._s(360),
        )
        lbl_scan_status.pack(fill="x", padx=self._s(10), pady=self._s(6))
        self._bind_theme_fg(lbl_scan_status, "hero_well", "blue")
        self._wrap_labels.append((lbl_scan_status, self._s(82)))
        self._scan_status_bar = scan_bar
        self._lbl_scan_status = lbl_scan_status
        try:
            self.var_scan_status.trace_add("write", self._sync_scan_status_visibility)
        except Exception:
            pass
        self._sync_scan_status_visibility()

    def _make_toggle_row(
        self,
        parent: tk.Frame,
        label: str,
        variable: tk.BooleanVar,
        command,
        key: str,
        pady_bottom: int = 8,
    ) -> tk.Frame:
        """创建「左侧清晰标签 + 右侧现代滑动开关」整行可点击偏好条。"""
        T = self._t()
        row = tk.Frame(parent, bg=T["surface"], cursor="hand2")
        row.pack(fill="x", pady=(0, self._s(pady_bottom)))
        self._bind_theme_bg(row, "surface")

        lbl = tk.Label(
            row,
            text=label,
            bg=T["surface"],
            fg=T["ink"],
            font=self._font(9),
            anchor="w",
            cursor="hand2",
        )
        lbl.pack(side="left", fill="x", expand=True)
        self._bind_theme_fg(lbl, "surface", "ink")

        def _on_flip() -> None:
            variable.set(not bool(variable.get()))
            if callable(command):
                command()

        sw = _ToggleSwitch(
            row,
            variable=variable,
            command=_on_flip,
            width=self._s(38),
            height=self._s(21),
            outer_bg=T["surface"],
            on_bg=T["blue"],
            off_bg=T["toggle_off_bg"],
        )
        sw.pack(side="right")
        lbl.bind("<Button-1>", lambda _e: sw.toggle())
        row.bind("<Button-1>", lambda _e: sw.toggle())
        self._settings_toggles[key] = sw
        self._bind_theme_toggle(sw, "surface", "blue", "toggle_off_bg")
        return row

    def _build_settings_tab(self, parent: tk.Frame) -> None:
        T = self._t()
        # ── 卡片 1：HUD 推荐模块（7 颗真圆角状态胶囊，点整块直切） ──
        s1, s1_hdr = self._make_card(
            parent,
            title="HUD 推荐模块",
            pady_bottom=10,
            accent_key="blue",
        )
        if s1_hdr is not None:
            btn_all_on = _PillButton(
                s1_hdr,
                text="恢复全开",
                command=self._on_enable_all_recs,
                font=self._font(8, bold=True),
                outer_bg=T["surface"],
                bg=T["surface"],
                hover_bg=T["well"],
                fg=T["blue"],
                hover_fg=T["blue_deep"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(6),
                padx=self._s(7),
                pady=self._s(2),
                height=self._s(22),
            )
            self._btn_recs_all_on = btn_all_on
            self._bind_theme_pill(
                btn_all_on,
                outer_bg="surface",
                bg="surface",
                hover_bg="well",
                fg="blue",
                hover_fg="blue_deep",
            )

        chk_grid = tk.Frame(s1, bg=T["surface"])
        chk_grid.pack(fill="x")
        chk_grid.columnconfigure(0, weight=1, uniform="recchip")
        chk_grid.columnconfigure(1, weight=1, uniform="recchip")
        self._bind_theme_bg(chk_grid, "surface")
        for idx, (key, label, _desc, _aliases) in enumerate(lc.HUD_RECOMMENDATION_SPECS):
            r, c = divmod(idx, 2)
            chip = _PillButton(
                chk_grid,
                text=label,
                command=lambda k=key: self._toggle_rec_module(k),
                font=self._font(9, bold=True),
                outer_bg=T["surface"],
                bg=T["rec_on_bg"],
                hover_bg=T["rec_on_hover"],
                fg=T["ink"],
                border=T["rec_on_border"],
                hover_border=T["blue"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(8),
                padx=self._s(10),
                pady=self._s(4),
                height=self._s(29),
                icon="check_circle_on",
                icon_side="left",
                icon_size=self._s(13),
                icon_color=T["blue"],
                align="left",
            )
            chip.grid(
                row=r,
                column=c,
                sticky="ew",
                padx=(0, self._s(8) if c == 0 else 0),
                pady=(0, self._s(5) if r < 3 else 0),
            )
            self._rec_chip_buttons[key] = chip

        # ── 卡片 2：窗口与目录（外观三态胶囊 + 现代滑动开关 + 真圆角目录栏） ──
        s2, s2_hdr = self._make_card(
            parent,
            title="窗口与目录",
            pady_bottom=10,
            accent_key="ok_dot",
        )
        if s2_hdr is not None:
            btn_reset = _PillButton(
                s2_hdr,
                text="复位浮窗位置",
                command=self._on_reset_hud_pos,
                font=self._font(8, bold=True),
                outer_bg=T["surface"],
                bg=T["surface"],
                hover_bg=T["well"],
                fg=T["blue"],
                hover_fg=T["blue_deep"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(6),
                padx=self._s(7),
                pady=self._s(2),
                height=self._s(22),
            )
            btn_reset.pack(side="right")
            self._bind_theme_pill(
                btn_reset,
                outer_bg="surface",
                bg="surface",
                hover_bg="well",
                fg="blue",
                hover_fg="blue_deep",
            )

        # 界面外观三态切换行：跟随系统 / 浅色 / 深色（零重启实时生效）
        theme_row = tk.Frame(s2, bg=T["surface"])
        theme_row.pack(fill="x", pady=(0, self._s(9)))
        self._bind_theme_bg(theme_row, "surface")
        lbl_theme = tk.Label(
            theme_row,
            text="界面外观",
            bg=T["surface"],
            fg=T["ink"],
            font=self._font(9),
            anchor="w",
        )
        lbl_theme.pack(side="left")
        self._bind_theme_fg(lbl_theme, "surface", "ink")

        theme_track = tk.Frame(theme_row, bg=T["surface"])
        theme_track.pack(side="right")
        _attach_rounded_bg(
            theme_track,
            radius=self._s(8),
            fill=T["well"],
            outline=T["border_soft"],
            outline_w=1,
            outer_bg=T["surface"],
        )
        self._bind_theme_rounded(
            theme_track,
            fill="well",
            outline="border_soft",
            outer_bg="surface",
        )
        theme_inner = tk.Frame(theme_track, bg=T["well"])
        theme_inner.pack(padx=self._s(3), pady=self._s(3))
        self._bind_theme_bg(theme_inner, "well")
        for idx, (mode_val, mode_lbl) in enumerate(THEME_MODE_OPTIONS):
            tbtn = _PillButton(
                theme_inner,
                text=mode_lbl,
                command=lambda v=mode_val: self._select_theme_mode(v),
                font=self._font(8),
                outer_bg=T["well"],
                bg=T["well"],
                hover_bg=T["well_hover"],
                fg=T["text_secondary"],
                hover_fg=T["ink"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                radius=self._s(6),
                padx=self._s(9),
                pady=self._s(2),
                height=self._s(24),
            )
            tbtn.pack(side="left", padx=(0, self._s(2)) if idx < len(THEME_MODE_OPTIONS) - 1 else (0, 0))
            self._theme_mode_buttons[mode_val] = tbtn

        if self._xmas_in_window:
            self._make_toggle_row(
                s2,
                "圣诞节日氛围",
                self.var_xmas_festival,
                self._on_toggle_xmas_from_settings,
                key="xmas_festival",
                pady_bottom=7,
            )

        self._make_toggle_row(
            s2,
            "仅游戏在前台时显示",
            self.var_follow_focus,
            self._on_toggle_follow_focus,
            key="follow_focus",
            pady_bottom=7,
        )
        self._make_toggle_row(
            s2,
            "关闭时最小化到托盘",
            self.var_minimize_to_tray,
            self._on_toggle_minimize_to_tray,
            key="minimize_to_tray",
            pady_bottom=9,
        )

        dir_row = tk.Frame(s2, bg=T["surface"])
        dir_row.pack(fill="x")
        self._bind_theme_bg(dir_row, "surface")
        dir_box = tk.Frame(dir_row, bg=T["surface"])
        dir_box.pack(side="left", fill="x", expand=True, padx=(0, self._s(8)))
        _attach_rounded_bg(
            dir_box,
            radius=self._s(8),
            fill=T["chip_bg"],
            outline=T["border_soft"],
            outline_w=1,
            outer_bg=T["surface"],
        )
        self._bind_theme_rounded(
            dir_box,
            fill="chip_bg",
            outline="border_soft",
            outer_bg="surface",
        )
        lbl_dir_disp = tk.Label(
            dir_box,
            textvariable=self.var_dir_display,
            bg=T["chip_bg"],
            fg=T["text_secondary"],
            font=self._font(8),
            width=30,
            anchor="w",
            padx=self._s(8),
            pady=self._s(4),
        )
        lbl_dir_disp.pack(fill="x", padx=self._s(2), pady=self._s(2))
        self._bind_theme_fg(lbl_dir_disp, "chip_bg", "text_secondary")

        btn_choose_dir = _PillButton(
            dir_row,
            text="选择目录",
            command=self._on_choose_game_dir,
            font=self._font(8, bold=True),
            outer_bg=T["surface"],
            bg=T["secondary_btn"],
            hover_bg=T["secondary_btn_hover"],
            fg=T["ink"],
            border=T["border_soft"],
            hover_border=T["chip_hover_border"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(8),
            padx=self._s(12),
            pady=self._s(4),
            height=self._s(29),
        )
        btn_choose_dir.pack(side="right")
        self._bind_theme_pill(
            btn_choose_dir,
            outer_bg="surface",
            bg="secondary_btn",
            hover_bg="secondary_btn_hover",
            fg="ink",
            border="border_soft",
            hover_border="chip_hover_border",
        )

        # ── 卡片 3：更新与反馈（滑动开关 + 3 等分真圆角按钮） ──
        s3, _ = self._make_card(
            parent,
            title="更新与反馈",
            pady_bottom=4,
            accent_key="gold",
        )
        self._make_toggle_row(
            s3,
            "启动时自动检查更新",
            self.var_auto_check_updates,
            self._on_toggle_auto_check_updates,
            key="auto_check_updates",
            pady_bottom=7,
        )
        self._make_toggle_row(
            s3,
            "更新后显示更新日志",
            self.var_show_changelog_after_update,
            self._on_toggle_show_changelog_after_update,
            key="show_changelog_after_update",
            pady_bottom=9,
        )

        action_row = tk.Frame(s3, bg=T["surface"])
        action_row.pack(fill="x")
        action_row.columnconfigure(0, weight=1, uniform="s3btn")
        action_row.columnconfigure(1, weight=1, uniform="s3btn")
        action_row.columnconfigure(2, weight=1, uniform="s3btn")
        self._bind_theme_bg(action_row, "surface")
        self._btn_update_settings = _PillButton(
            action_row,
            text="检查更新",
            command=self._on_click_update,
            font=self._font(9, bold=True),
            outer_bg=T["surface"],
            bg=T["secondary_btn"],
            hover_bg=T["secondary_btn_hover"],
            fg=T["ink"],
            border=T["border_soft"],
            hover_border=T["chip_hover_border"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(8),
            padx=self._s(10),
            pady=self._s(5),
            height=self._s(31),
        )
        self._btn_update_settings.grid(row=0, column=0, sticky="ew", padx=(0, self._s(8)))

        btn_changelog = _PillButton(
            action_row,
            text="更新日志",
            command=lambda: self._on_open_changelog(is_post_update=False),
            font=self._font(9, bold=True),
            outer_bg=T["surface"],
            bg=T["secondary_btn"],
            hover_bg=T["secondary_btn_hover"],
            fg=T["ink"],
            border=T["border_soft"],
            hover_border=T["chip_hover_border"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(8),
            padx=self._s(10),
            pady=self._s(5),
            height=self._s(31),
        )
        btn_changelog.grid(row=0, column=1, sticky="ew", padx=(0, self._s(8)))
        self._bind_theme_pill(
            btn_changelog,
            outer_bg="surface",
            bg="secondary_btn",
            hover_bg="secondary_btn_hover",
            fg="ink",
            border="border_soft",
            hover_border="chip_hover_border",
        )

        btn_feedback = _PillButton(
            action_row,
            text="反馈问题",
            command=self._on_open_feedback,
            font=self._font(9, bold=True),
            outer_bg=T["surface"],
            bg=T["feedback_bg"],
            hover_bg=T["feedback_hover"],
            fg=T["feedback_fg"],
            hover_fg=T["blue"],
            border=T["feedback_border"],
            hover_border=T["blue"],
            disabled_bg=T["disabled_bg"],
            disabled_fg=T["disabled_fg"],
            radius=self._s(8),
            padx=self._s(10),
            pady=self._s(5),
            height=self._s(31),
        )
        btn_feedback.grid(row=0, column=2, sticky="ew")
        self._bind_theme_pill(
            btn_feedback,
            outer_bg="surface",
            bg="feedback_bg",
            hover_bg="feedback_hover",
            fg="feedback_fg",
            hover_fg="blue",
            border="feedback_border",
            hover_border="blue",
        )

    # ------------------------------------------------------------------
    # 目录选择与日志异步附着
    # ------------------------------------------------------------------

    def _prompt_first_time_dir(self) -> None:
        if self._closing:
            return
        if messagebox.askyesno(
            "HoopCoach · 实时军师 — 首次运行",
            "未自动找到《篮球少女：飞跃巅峰》游戏目录。\n\n"
            "现在选择你的游戏安装文件夹吗？\n"
            "（小技巧：右键桌面游戏图标 → 打开文件所在的位置，选择那个文件夹即可，选一次永久记住）",
            parent=self.root,
        ):
            self._on_choose_game_dir()

    def _on_choose_game_dir(self) -> None:
        chosen, selected_raw, err_reason = pc.choose_game_dir_with_status(parent=self.root)
        if not chosen:
            if selected_raw or err_reason:
                guide_msg = (
                    f"{err_reason or '未在所选目录找到游戏日志目录（_game_data_/Documents/Logs）。'}\n\n"
                    f"你刚才选择的是：\n{selected_raw or '（未识别）'}\n\n"
                    "找目录小技巧：\n"
                    "右键桌面游戏图标 →「打开文件所在的位置」，选择那个文件夹即可（或直接选中其中的 _game_data_/Documents/Logs）。"
                )
                if messagebox is not None:
                    messagebox.showwarning("未找到游戏日志目录", guide_msg, parent=self.root)
                self.var_scan_status.set("所选目录无效 · 请重新选择游戏安装目录")
            return
        self.docs_dir, self.log_dir = chosen
        analyzer.LOG_DIR = self.log_dir
        self.var_dir_display.set(self.log_dir)
        self.var_dir_short.set(self._format_short_dir(self.log_dir))
        if self._dashboard_engine is not None:
            self._dashboard_engine.set_game_dirs(self.docs_dir, self.log_dir)
        if self._dashboard_monitor is not None:
            self._dashboard_monitor.set_log_dir(self.log_dir)
        if self.mirror is not None:
            self.mirror.close()
            self.mirror = None
        self._last_rendered_sig = ""
        self._start_attach_latest_async()
        self._maybe_auto_scan_on_first_bind(force=True)

    def _maybe_auto_scan_on_first_bind(self, force: bool = False) -> None:
        """首次绑定有效目录或本地尚无 detailed_runs.json 时，后台自动增量扫一次战绩并同步池。"""
        if self._closing or self._scanning_runs:
            return
        if not self.log_dir or not os.path.isdir(self.log_dir):
            return
        runs_json = os.path.join(pc.BASE_DIR, "data", "runs", "detailed_runs.json")
        if not force and os.path.isfile(runs_json):
            return
        if not glob.glob(os.path.join(self.log_dir, "*.txt")):
            self._start_sync_pools_async()
            return
        self._on_scan_runs(auto_triggered=True)

    def _start_sync_pools_async(self, force_rescan: bool = False) -> None:
        if self._syncing_pools:
            return
        docs_dir = self.docs_dir
        log_dir = self.log_dir
        if not ((docs_dir and os.path.isdir(docs_dir)) or (log_dir and os.path.isdir(log_dir))):
            return
        self._syncing_pools = True

        def _worker():
            err: Optional[Exception] = None
            try:
                chars, _, _, entries_cat = self._get_note_static_db()
                note_advisor.sync_note_and_actor_pool(
                    chars,
                    entries_cat,
                    force_rescan=force_rescan,
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                )
            except Exception as e:
                err = e
            try:
                equipment_advisor.sync_equip_pool(
                    docs_dir=docs_dir,
                    log_dir=log_dir,
                    force_rescan=force_rescan,
                )
            except Exception as e:
                if err is None:
                    err = e
            self.root.after(0, lambda: self._on_sync_pools_done(err))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_sync_pools_done(self, err: Optional[Exception]) -> None:
        self._syncing_pools = False
        if self._closing:
            return
        if err is not None:
            self._record_runtime_error("自动同步本地角色/笔记/器材池", err)
        self._note_pool_mtime = -2.0
        if self._dashboard_engine is not None:
            try:
                self._dashboard_engine.invalidate_caches()
            except Exception:
                pass
        self._refresh_dashboard_live_summary()
        if self.mirror is not None:
            self._last_rendered_sig = ""
            self._render_current_state(force=True)

    def _start_attach_latest_async(self) -> None:
        if self._attaching_log or not self.log_dir or not os.path.isdir(self.log_dir):
            return
        self._start_sync_pools_async()
        self._attaching_log = True
        self._set_connection_status("warn", "正在读取最新游戏日志...")

        def _worker():
            mirror = LiveLogMirror(self.log_dir)
            ok = False
            err = ""
            try:
                ok = mirror.attach_latest()
            except Exception as e:
                err = str(e)
            self.root.after(0, lambda: self._on_attach_done(mirror, ok, err))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_attach_done(self, mirror: LiveLogMirror, ok: bool, err: str) -> None:
        self._attaching_log = False
        if self._closing:
            mirror.close()
            return
        if self.mirror is not None:
            self.mirror.close()
        self.mirror = mirror
        if ok and mirror.log_path:
            self._conn_detail_text = f"当前日志：{os.path.basename(mirror.log_path)}"
            self._set_connection_status("ok", "已连接")
            self._invalidate_http_scorer(new_run=True)
            self._last_rendered_sig = ""
            self._render_current_state(force=True)
        elif err:
            self._conn_detail_text = str(err)
            self._set_connection_status("err", "日志读取异常")
        else:
            self._conn_detail_text = self.log_dir or ""
            self._set_connection_status("warn", "等待游戏启动")

    # ------------------------------------------------------------------
    # 控制面板交互事件
    # ------------------------------------------------------------------

    def _on_toggle_hud(self) -> None:
        enabled = not self.var_hud_enabled.get()
        self.var_hud_enabled.set(enabled)
        self._hud_enabled_flag = bool(enabled)
        self.hud.set_user_enabled(enabled)
        sw = getattr(self, "_hud_toggle_switch", None)
        if sw is not None:
            try:
                sw.sync_from_var(animate=True)
            except Exception:
                pass
        lbl = getattr(self, "_hud_state_lbl", None)
        if lbl is not None:
            try:
                T = self._t()
                if enabled:
                    lbl.configure(text="已开启", fg=T["ok_fg"])
                else:
                    lbl.configure(text="已暂停", fg=T["muted"])
            except Exception:
                pass

    def _refresh_hud_hint_text(self) -> None:
        if self.var_diegetic_mode.get() == "diegetic":
            self.var_hud_hint.set(
                "长按浮窗 0.5s 解锁拖动（自动记住位置） · 贴身角标 100% 鼠标点穿"
            )
        else:
            self.var_hud_hint.set(
                "长按顶栏 0.5s 解锁拖动（自动记住位置） · 右键折叠 · 正文鼠标点穿"
            )

    def _on_diegetic_mode_changed(self) -> None:
        want_diegetic = self.var_diegetic_mode.get() == "diegetic"
        actual = self.hud.set_diegetic_mode(want_diegetic)
        if want_diegetic and not actual:
            self.var_diegetic_mode.set("compact")
            messagebox.showinfo(
                "已自动切换为紧凑浮窗",
                "当前环境缺少图形渲染组件，暂无法启用贴身角标模式。\n"
                "已自动保持「紧凑浮窗」模式；使用官方 Windows 完整包即可直接开启贴身角标。",
                parent=self.root,
            )
        self.hud_cfg["diegetic_mode"] = bool(actual)
        self._save_hud_cfg()
        self._sync_mode_segment_styles(animate=True)
        self._refresh_hud_hint_text()
        self._render_current_state(force=True)

    def _on_hud_diegetic_synced(self, is_diegetic: bool) -> None:
        self.var_diegetic_mode.set("diegetic" if is_diegetic else "compact")
        self.hud_cfg["diegetic_mode"] = bool(is_diegetic)
        try:
            self.hud_cfg = lc.save_hud_config(self.hud_cfg)
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.save_hud_config", exc)
        self._sync_mode_segment_styles()
        self._refresh_hud_hint_text()

    def _resolve_feedback_game_rect(self) -> Optional[tuple[int, int, int, int]]:
        """优先读取 HUD 缓存的 last_game_rect，兼容 preview stub 与 Windows 实时窗口坐标。"""
        hud = getattr(self, "hud", None)
        for attr in ("last_game_rect", "_last_game_rect"):
            try:
                grect = getattr(hud, attr, None)
                if grect and len(grect) == 4:
                    rect = tuple(int(v) for v in grect)
                    if rect[2] > 0 and rect[3] > 0:
                        return rect
            except Exception:
                pass
        if pc.IS_WINDOWS and hasattr(pc, "win32_query_game_rect"):
            try:
                grect = pc.win32_query_game_rect()
                if grect and len(grect) == 4:
                    rect = tuple(int(v) for v in grect)
                    if rect[2] > 0 and rect[3] > 0:
                        return rect
            except Exception:
                pass
        return None

    def _capture_game_screenshot_for_feedback(self) -> bytes:
        """供反馈弹窗按需截取当前游戏画面（优先 PrintWindow/直抓穿透遮挡，失败回退区域抓拍）。"""
        # 1) 优先走 screen_capture.capture_game_frame()（Windows PrintWindow 穿透弹窗与控制台，Linux 直抓游戏窗）
        try:
            import screen_capture

            frame = screen_capture.capture_game_frame()
            if frame is not None and int(getattr(frame, "width", 0) or 0) > 0:
                if int(frame.width) > 1280 and int(getattr(frame, "height", 0) or 0) > 0:
                    nh = max(1, int(round(frame.height * (1280.0 / frame.width))))
                    try:
                        from PIL import Image as _PILImage

                        resample = getattr(getattr(_PILImage, "Resampling", _PILImage), "LANCZOS", None)
                        frame = frame.resize((1280, nh), resample) if resample is not None else frame.resize((1280, nh))
                    except Exception:
                        frame = frame.resize((1280, nh))
                buf = io.BytesIO()
                frame.save(buf, format="PNG", optimize=True)
                raw = buf.getvalue()
                if raw:
                    return raw
        except Exception:
            pass

        # 2) 优雅回退：按 hud.last_game_rect / Windows 实时窗口坐标区域抓拍
        try:
            rect = self._resolve_feedback_game_rect()
            data = issue_reporter.capture_window_screenshot_png(rect) if rect else b""
            if data:
                return data
            if pc.IS_WINDOWS and hasattr(pc, "win32_query_game_rect"):
                live_rect = pc.win32_query_game_rect()
                if live_rect and len(live_rect) == 4:
                    norm_live = tuple(int(v) for v in live_rect)
                    if norm_live != rect and norm_live[2] > 0 and norm_live[3] > 0:
                        return issue_reporter.capture_window_screenshot_png(norm_live)
        except Exception:
            pass
        return b""

    def _build_feedback_dialog_kwargs(self) -> dict:
        """统一装配反馈弹窗主题、看板娘贴纸与安全抓拍回调。"""
        mascot_info = None
        try:
            cur = self._current_mascot()
            if isinstance(cur, dict):
                mascot_info = {
                    "char_id": cur.get("char_id"),
                    "name": str(cur.get("name") or ""),
                    "image_path": str(cur.get("path") or cur.get("image_path") or ""),
                }
        except Exception:
            mascot_info = None
        return {
            "is_dark": bool(getattr(self, "_is_dark_theme", False)),
            "apply_dark_titlebar_fn": apply_win32_window_dark_titlebar,
            "mascot_info": mascot_info,
            "capture_game_screenshot_fn": self._capture_game_screenshot_for_feedback,
        }

    def _get_feedback_context(self) -> dict:
        ctx = self.hud.get_diagnostic_context() if hasattr(self.hud, "get_diagnostic_context") else {}
        if not isinstance(ctx, dict):
            ctx = {}
        fc = self.hud_cfg.get("focus") or {}
        st = self.mirror.state if self.mirror else None
        strat_obj = getattr(self, "strategy", None)
        strat_meta = lc.get_strategy_meta(strat_obj if isinstance(strat_obj, dict) else self.strategy_name)
        is_custom_strat = bool(strat_meta.get("is_custom", False))
        base_strat = str(strat_meta.get("base_strategy") or self.strategy_name)
        http_diag = http_scorer_client.get_safe_http_scorer_diag(strat_obj)
        extra_snap = {
            "last_train_cmds_count": len(self.mirror.last_train_cmds) if self.mirror else 0,
            "strategy": self.strategy_name,
            "is_custom_strategy": is_custom_strat,
            "base_strategy": base_strat,
        }
        if http_diag:
            extra_snap.update(http_diag)
        game_rect = self._resolve_feedback_game_rect()
        last_active_mode = str(
            ctx.get("last_active_view_mode")
            or getattr(self.hud, "_last_visible_view_mode", "")
            or ""
        )
        ctx.update({
            "last_active_view_mode": last_active_mode,
            "strategy": self.strategy_name,
            "is_custom_strategy": is_custom_strat,
            "base_strategy": base_strat,
            "is_http_scorer": bool(http_diag),
            "http_scorer_nodes": list((http_diag or {}).get("http_scorer_nodes") or []),
            "http_scorer_port": (http_diag or {}).get("http_scorer_port"),
            "http_scorer_timeout_ms": (http_diag or {}).get("http_scorer_timeout_ms"),
            "http_scorer_has_token": bool((http_diag or {}).get("http_scorer_has_token", False)),
            "focus_stat": fc.get("stat"),
            "focus_bonus": fc.get("bonus"),
            "log_path": (self.mirror.log_path if self.mirror else ""),
            "hud_config": self.hud_cfg,
            "state_snapshot": issue_reporter.build_state_snapshot(st, extra=extra_snap) if st else None,
            "runtime_error_path": os.path.join(pc.BASE_DIR, "runtime_error.log"),
            "game_rect": game_rect,
        })
        return ctx

    def _on_open_feedback(self) -> None:
        try:
            issue_reporter.open_feedback_dialog(
                self.root,
                get_context_fn=self._get_feedback_context,
                **self._build_feedback_dialog_kwargs(),
            )
        except Exception as e:
            messagebox.showerror("打开反馈窗口失败", str(e), parent=self.root)

    UPDATE_POLL_INTERVAL_MS = 60 * 60 * 1000  # 每 60 分钟静默复查 1.5 KB manifest（零偷跑流量、零弹窗）

    def _cancel_update_poll_job(self) -> None:
        job = getattr(self, "_update_poll_job", None)
        if job is not None and getattr(self, "root", None) is not None:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
        self._update_poll_job = None

    def _schedule_next_update_check(self) -> None:
        self._cancel_update_poll_job()
        if getattr(self, "_closing", False) or getattr(self, "_preview_mode", False):
            return
        if not bool(self.var_auto_check_updates.get()):
            return
        try:
            self._update_poll_job = self.root.after(
                self.UPDATE_POLL_INTERVAL_MS,
                self._on_periodic_update_check_tick,
            )
        except Exception:
            self._update_poll_job = None

    def _on_periodic_update_check_tick(self) -> None:
        self._update_poll_job = None
        if getattr(self, "_closing", False) or getattr(self, "_preview_mode", False):
            return
        if not bool(self.var_auto_check_updates.get()):
            return
        self._start_check_updates(silent=True)
        self._schedule_next_update_check()

    def _apply_update_banner_theme(self) -> None:
        frame = getattr(self, "_update_banner_frame", None)
        if frame is None:
            return
        pal = self._t()
        is_notice = getattr(self, "_update_banner_mode", "") == "notice"
        bg = pal["notice_banner_bg"] if is_notice else pal["upd_banner_bg"]
        border = pal["notice_banner_border"] if is_notice else pal["upd_banner_border"]
        fg = pal["notice_banner_fg"] if is_notice else pal["upd_banner_fg"]
        try:
            frame.configure(bg=bg, highlightbackground=border)
            if self._lbl_update_banner is not None:
                self._lbl_update_banner.configure(bg=bg, fg=fg)
            if self._update_banner_btns is not None:
                self._update_banner_btns.configure(bg=bg)
            if self._btn_update_banner_action is not None:
                self._btn_update_banner_action.configure(
                    bg=pal["upd_banner_btn_bg"],
                    fg="#101B33",
                    activebackground=pal["upd_banner_btn_hover"],
                    activeforeground="#101B33",
                )
            if self._btn_update_banner_dismiss is not None:
                self._btn_update_banner_dismiss.configure(
                    bg=bg,
                    fg=fg,
                    activebackground=bg,
                    activeforeground=fg,
                )
        except Exception:
            pass

    def _show_update_banner(
        self,
        *,
        mode: str,
        key: str,
        text: str,
        action_text: str = "立即更新",
    ) -> None:
        self._update_banner_mode = mode
        self._active_update_banner_key = key
        try:
            self.var_update_banner.set(text)
            self._apply_update_banner_theme()
            if self._lbl_update_banner is not None:
                self._lbl_update_banner.configure(
                    wraplength=self._s(296) if mode == "update" else self._s(384)
                )
            btn_act = getattr(self, "_btn_update_banner_action", None)
            btn_dis = getattr(self, "_btn_update_banner_dismiss", None)
            if btn_act is not None:
                if mode == "update":
                    btn_act.configure(text=action_text)
                    if btn_act.winfo_manager() != "pack":
                        if btn_dis is not None and btn_dis.winfo_manager() == "pack":
                            btn_act.pack(side="left", before=btn_dis, padx=(0, self._s(4)))
                        else:
                            btn_act.pack(side="left", padx=(0, self._s(4)))
                else:
                    if btn_act.winfo_manager() == "pack":
                        btn_act.pack_forget()
            if self._update_banner_frame is not None and self._update_banner_frame.winfo_manager() != "pack":
                self._update_banner_frame.pack(fill="x", pady=(self._s(8), 0))
        except Exception:
            pass

    def _hide_update_banner(self) -> None:
        self._update_banner_mode = ""
        self._active_update_banner_key = ""
        try:
            if self._update_banner_frame is not None and self._update_banner_frame.winfo_manager() == "pack":
                self._update_banner_frame.pack_forget()
        except Exception:
            pass

    def _on_dismiss_update_banner(self) -> None:
        key = str(getattr(self, "_active_update_banner_key", "") or "").strip()
        if key:
            self._dismissed_update_banner_keys.add(key)
        self._hide_update_banner()
        hud = getattr(self, "hud", None)
        if hud is not None and hasattr(hud, "clear_remote_update_banner"):
            try:
                hud.clear_remote_update_banner(dismiss_key=key)
            except Exception:
                pass

    def _on_toggle_auto_check_updates(self) -> None:
        enabled = bool(self.var_auto_check_updates.get())
        self.hud_cfg["auto_check_updates"] = enabled
        self._save_hud_cfg()
        if enabled:
            self._schedule_next_update_check()
        else:
            self._cancel_update_poll_job()

    def _on_toggle_show_changelog_after_update(self) -> None:
        self.hud_cfg["show_changelog_after_update"] = bool(self.var_show_changelog_after_update.get())
        self._save_hud_cfg()

    def _set_show_changelog_after_update(self, enabled: bool) -> None:
        flag = bool(enabled)
        try:
            self.var_show_changelog_after_update.set(flag)
        except Exception:
            pass
        self.hud_cfg["show_changelog_after_update"] = flag
        self._save_hud_cfg()

    def _on_open_changelog(self, is_post_update: bool = False):
        if self._closing:
            return None
        return updater.open_changelog_dialog(
            self.root,
            self._app_meta,
            show_after_update=bool(self.var_show_changelog_after_update.get()),
            on_change_show_after_update=self._set_show_changelog_after_update,
            is_post_update=is_post_update,
            theme=self._t(),
        )

    def _maybe_show_post_update_changelog(self) -> None:
        if self._closing:
            return
        if not updater.should_show_post_update_changelog(self._app_meta, self.hud_cfg):
            return
        cur_ver = str(self._app_meta.get("version") or "").strip()
        if cur_ver:
            self.hud_cfg["last_seen_changelog_version"] = cur_ver
            self.hud_cfg = lc.save_hud_config(self.hud_cfg)
        self._on_open_changelog(is_post_update=True)

    def _sync_update_buttons(
        self,
        *,
        state: str = "normal",
        footer_text: str,
        settings_text: str,
        highlight: bool = False,
        up_to_date: bool = False,
    ) -> None:
        T = self._t()
        self._last_update_btn_kwargs = {
            "state": state,
            "footer_text": footer_text,
            "settings_text": settings_text,
            "highlight": highlight,
            "up_to_date": up_to_date,
        }
        self._update_highlighted = bool(highlight)
        if highlight:
            self.btn_update.configure(
                state=state,
                text=footer_text,
                outer_bg=T["bg"],
                bg=T["warn_bg"],
                hover_bg=T["warn_hover"],
                fg=T["warn_fg"],
                hover_fg=T["warn_fg"],
                border=T["card_border"],
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                padx=self._s(9),
            )
            if self.btn_update.winfo_manager() != "pack":
                btn_demo = getattr(self, "_btn_preview_demo", None)
                if btn_demo is not None and btn_demo.winfo_manager() == "pack":
                    self.btn_update.pack(side="left", before=btn_demo, padx=(0, self._s(6)))
                else:
                    self.btn_update.pack(side="left")
            if self._btn_update_settings is not None:
                self._btn_update_settings.configure(
                    state=state,
                    text=settings_text,
                    outer_bg=T["surface"],
                    bg=T["warn_bg"],
                    hover_bg=T["warn_hover"],
                    fg=T["warn_fg"],
                    hover_fg=T["warn_fg"],
                    border=T["card_border"],
                    disabled_bg=T["disabled_bg"],
                    disabled_fg=T["disabled_fg"],
                )
        else:
            fg_foot = T["ok_fg"] if up_to_date else T["text_secondary"]
            fg_set = T["ok_fg"] if up_to_date else T["ink"]
            self.btn_update.configure(
                state=state,
                text=footer_text,
                outer_bg=T["bg"],
                bg=T["bg"],
                hover_bg=T["well"],
                fg=fg_foot,
                hover_fg=T["ink"],
                border=None,
                disabled_bg=T["disabled_bg"],
                disabled_fg=T["disabled_fg"],
                padx=self._s(8),
            )
            if self.btn_update.winfo_manager() == "pack":
                self.btn_update.pack_forget()
            if self._btn_update_settings is not None:
                self._btn_update_settings.configure(
                    state=state,
                    text=settings_text,
                    outer_bg=T["surface"],
                    bg=T["secondary_btn"],
                    hover_bg=T["secondary_btn_hover"],
                    fg=fg_set,
                    hover_fg=T["ink"],
                    border=T["border_soft"],
                    hover_border=T["chip_hover_border"],
                    disabled_bg=T["disabled_bg"],
                    disabled_fg=T["disabled_fg"],
                )

    def _on_click_update(self) -> None:
        if self._latest_update_res is not None and self._latest_update_res.has_update:
            updater.open_update_dialog(
                self.root,
                self._latest_update_res,
                on_restart_required=lambda: self._on_close(force_quit=True),
            )
            return
        self._start_check_updates(silent=False)

    def _start_check_updates(self, silent: bool = True) -> None:
        if self._checking_updates or self._closing:
            return
        self._checking_updates = True
        if not silent:
            self._sync_update_buttons(
                state="disabled",
                footer_text="检查更新中...",
                settings_text="检查中...",
            )
            self.var_scan_status.set("正在检查新版本...")

        prev_res = self._latest_update_res if silent else None

        def _worker() -> None:
            res = updater.check_for_updates(meta=self._app_meta, previous_result=prev_res)
            try:
                self.root.after(0, lambda r=res, s=silent: self._on_check_updates_done(r, s))
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    def _on_check_updates_done(self, res: updater.UpdateCheckResult, silent: bool) -> None:
        self._checking_updates = False
        if self._closing:
            return

        if not res.ok:
            self._sync_update_buttons(
                state="normal",
                footer_text="检查更新",
                settings_text="检查新版本",
            )
            if not silent:
                self.var_scan_status.set("检查更新失败")
                if res.release_page_url:
                    if messagebox.askyesno(
                        "检查更新失败",
                        f"暂时无法连接更新服务器：\n{res.error}\n\n要直接在浏览器打开 GitHub Releases 页面查看吗？",
                        parent=self.root,
                    ):
                        webbrowser.open(res.release_page_url)
                else:
                    messagebox.showwarning("检查更新失败", res.error, parent=self.root)
            return

        self._latest_update_res = res
        hud = getattr(self, "hud", None)
        if res.has_update:
            sz = updater.format_bytes(res.total_download_bytes)
            is_high = str(getattr(res, "urgency", "normal") or "normal").lower() == "high"
            hud_hint = str(getattr(res, "hud_hint", "") or "").strip()
            self._sync_update_buttons(
                state="normal",
                footer_text=f"▲ 发现新版 {res.latest_version}（{sz}）",
                settings_text=f"▲ 升级至 {res.latest_version}",
                highlight=True,
            )
            self.var_scan_status.set(f"新版 {res.latest_version} 可更新")
            banner_key = f"update:{res.latest_version}"
            prefix = "🚀 重要更新" if is_high else "▲ 发现新版"
            banner_txt = (
                f"{prefix} {res.latest_version}（{sz}）\n{hud_hint}"
                if hud_hint
                else f"{prefix} {res.latest_version}（{sz}）"
            )
            if banner_key not in self._dismissed_update_banner_keys:
                self._show_update_banner(
                    mode="update",
                    key=banner_key,
                    text=banner_txt,
                    action_text="立即热更" if res.mode == "patch" else "查看更新",
                )
                if hud is not None and hasattr(hud, "set_remote_update_banner"):
                    try:
                        hud.set_remote_update_banner({
                            "key": banner_key,
                            "kind": "update",
                            "version": res.latest_version,
                            "urgency": "high" if is_high else "normal",
                            "hud_hint": hud_hint,
                            "size_text": sz,
                        })
                    except Exception:
                        pass
            if not silent:
                updater.open_update_dialog(
                    self.root,
                    res,
                    on_restart_required=lambda: self._on_close(force_quit=True),
                )
        else:
            self._sync_update_buttons(
                state="normal",
                footer_text=f"✓ 已是最新 ({res.current_version})",
                settings_text="✓ 当前已是最新",
                up_to_date=True,
            )
            notice = getattr(res, "notice", None)
            if isinstance(notice, dict) and notice.get("text"):
                notice_txt = str(notice.get("text") or "").strip()
                notice_tag = str(notice.get("tag") or "赛季快报").strip() or "赛季快报"
                notice_hud_txt = str(notice.get("hud_text") or notice_txt).strip()
                notice_lvl = str(notice.get("level") or "info").strip().lower()
                notice_key = f"notice:{notice_txt}"
                if notice_key not in self._dismissed_update_banner_keys:
                    self._show_update_banner(
                        mode="notice",
                        key=notice_key,
                        text=f"📣 {notice_txt}",
                    )
                    if hud is not None and hasattr(hud, "set_remote_update_banner"):
                        try:
                            hud.set_remote_update_banner({
                                "key": notice_key,
                                "kind": "notice",
                                "tag": notice_tag,
                                "text": notice_txt,
                                "hud_text": notice_hud_txt,
                                "level": notice_lvl,
                            })
                        except Exception:
                            pass
            else:
                self._hide_update_banner()
                if hud is not None and hasattr(hud, "clear_remote_update_banner"):
                    try:
                        hud.clear_remote_update_banner()
                    except Exception:
                        pass
            if not silent:
                self.var_scan_status.set(f"已是最新 {res.current_version}")
                updater.open_update_dialog(
                    self.root,
                    res,
                    on_restart_required=lambda: self._on_close(force_quit=True),
                )

    def _on_toggle_follow_focus(self) -> None:
        val = bool(self.var_follow_focus.get())
        self.hud.set_follow_game_focus(val)
        self.hud_cfg["follow_game_focus"] = val
        try:
            self._save_hud_cfg()
        except Exception:
            pass

    def _on_toggle_minimize_to_tray(self) -> None:
        val = bool(self.var_minimize_to_tray.get())
        self.hud_cfg["minimize_to_tray"] = val
        try:
            self._save_hud_cfg()
        except Exception:
            pass

    def _is_hud_enabled_flag(self) -> bool:
        """供系统托盘后台线程安全读取当前 HUD 启停状态（不触碰 Tk 变量）。"""
        return bool(getattr(self, "_hud_enabled_flag", True))

    def _dispatch_from_tray(self, fn) -> None:
        """将系统托盘线程的菜单/左键事件通过 root.after(0, ...) 安全切回 Tk 主线程。"""
        if getattr(self, "_closing", False):
            return
        root = getattr(self, "root", None)
        if root is None:
            return
        try:
            root.after(0, fn)
        except Exception:
            pass

    def _restore_from_tray(self) -> None:
        """从系统托盘唤起并置顶控制台主窗（须在 Tk 主线程执行）。"""
        if getattr(self, "_closing", False):
            return
        root = getattr(self, "root", None)
        if root is None:
            return
        try:
            root.deiconify()
        except Exception:
            pass
        try:
            root.lift()
        except Exception:
            pass
        try:
            root.focus_force()
        except Exception:
            pass
        if getattr(self, "_status_level", "") == "ok":
            self._start_status_dot_pulse()

    def _open_feedback_from_tray(self) -> None:
        """从系统托盘打开反馈弹窗：先唤起控制台主窗，再延迟 60ms 弹出以避开焦点竞争。"""
        if getattr(self, "_closing", False):
            return
        self._restore_from_tray()
        root = getattr(self, "root", None)
        if root is None:
            return
        try:
            root.after(60, self._on_open_feedback)
        except Exception:
            pass

    def _init_system_tray(self) -> None:
        """初始化 Windows 系统托盘（非 Windows 自动优雅降级为安全 no-op）。"""
        if not pc.IS_WINDOWS:
            self._tray_icon = None
            return
        try:
            tray = WinTrayIcon(
                tooltip="HoopCoach · 实时军师",
                base_dir=pc.BASE_DIR,
                on_show=lambda: self._dispatch_from_tray(self._restore_from_tray),
                on_toggle_hud=lambda: self._dispatch_from_tray(self._on_toggle_hud),
                on_open_dashboard=lambda: self._dispatch_from_tray(self._on_open_dashboard),
                on_feedback=lambda: self._dispatch_from_tray(self._open_feedback_from_tray),
                on_quit=lambda: self._dispatch_from_tray(lambda: self._on_close(force_quit=True)),
                is_hud_enabled=self._is_hud_enabled_flag,
            )
            if tray.start():
                self._tray_icon = tray
            else:
                tray.stop()
                self._tray_icon = None
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.init_system_tray", exc)
            self._tray_icon = None

    def _should_minimize_to_tray(self) -> bool:
        """判断当前点击关闭按钮是否应隐藏至系统托盘（保留 HUD 与出彩自动入库）。"""
        if not pc.IS_WINDOWS:
            return False
        tray = getattr(self, "_tray_icon", None)
        if tray is None or not bool(getattr(tray, "available", False)):
            return False
        var_min = getattr(self, "var_minimize_to_tray", None)
        if var_min is not None:
            try:
                return bool(var_min.get())
            except Exception:
                pass
        cfg = getattr(self, "hud_cfg", None)
        if isinstance(cfg, dict):
            return bool(cfg.get("minimize_to_tray", True))
        return True

    def _on_hud_positions_synced(self, positions: dict) -> None:
        self.hud_cfg["hud_positions"] = dict(positions or {})
        try:
            self.hud_cfg = lc.save_hud_config(self.hud_cfg)
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.save_hud_positions", exc)

    def _on_reset_hud_pos(self) -> None:
        self.hud.reset_position()

    def _on_strategy_changed(self, _event=None) -> None:
        sel = self.var_strategy.get()
        for key, lbl in self._strategy_options:
            if lbl == sel:
                self.strategy_name = key
                break
        try:
            self.strategy = lc.load_strategy(self.strategy_name)
            actual_key = str((self.strategy or {}).get("_strategy_key") or self.strategy_name)
            if actual_key != self.strategy_name:
                self.strategy_name = actual_key
                fb_lbl = next(
                    (lbl for k, lbl in self._strategy_options if k == self.strategy_name),
                    self._strategy_options[0][1],
                )
                self.var_strategy.set(fb_lbl)
            self.hud.strategy = self.strategy
            if self._dashboard_engine is not None:
                self._dashboard_engine.strategy_name = self.strategy_name
            if self._dashboard_monitor is not None:
                self._dashboard_monitor.strategy = self.strategy
            self.hud_cfg["strategy_name"] = self.strategy_name
            self._save_hud_cfg()
        except Exception as e:
            if messagebox is not None:
                messagebox.showerror("加载策略失败", str(e), parent=self.root)
            return
        self._invalidate_http_scorer(reset_status=True)
        self._refresh_strategy_warning()
        self._flash_strategy_saved("✓ 流派已切换")
        self._render_current_state(force=True)

    def _on_open_custom_strategy_dir(self) -> None:
        """首次点击自动创建 strategies/custom/ 并在系统文件管理器中打开。"""
        custom_dir = lc.get_effective_custom_strategy_dir()
        try:
            os.makedirs(custom_dir, exist_ok=True)
            if pc.IS_WINDOWS:
                os.startfile(os.path.normpath(custom_dir))  # type: ignore[attr-defined]
            elif sys.platform == "darwin":
                import subprocess

                subprocess.Popen(["open", custom_dir])
            else:
                import subprocess

                subprocess.Popen(["xdg-open", custom_dir])
        except Exception as e:
            if messagebox is not None:
                messagebox.showerror("打开自定义策略目录失败", f"{custom_dir}\n\n{e}", parent=self.root)

    def _on_refresh_strategies(self) -> None:
        """重新扫描 strategies/custom/*.json，动态更新下拉列表并平滑处理已删除条目。"""
        prev_key = self.strategy_name
        self._strategy_options = lc.list_strategy_options()
        valid_keys = {k for k, _ in self._strategy_options}
        cb = getattr(self, "cb_strategy", None)
        if cb is not None and hasattr(cb, "set_values"):
            cb.set_values([lbl for _, lbl in self._strategy_options])

        fell_back = False
        if prev_key not in valid_keys:
            self.strategy_name = "training_flow"
            fell_back = True

        target_lbl = next(
            (lbl for k, lbl in self._strategy_options if k == self.strategy_name),
            self._strategy_options[0][1],
        )
        self.var_strategy.set(target_lbl)

        try:
            self.strategy = lc.load_strategy(self.strategy_name)
            self.hud.strategy = self.strategy
            if self._dashboard_engine is not None:
                self._dashboard_engine.strategy_name = self.strategy_name
            if self._dashboard_monitor is not None:
                self._dashboard_monitor.strategy = self.strategy
            if fell_back or self.hud_cfg.get("strategy_name") != self.strategy_name:
                self.hud_cfg["strategy_name"] = self.strategy_name
                self._save_hud_cfg()
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.refresh_strategies", exc)

        self._invalidate_http_scorer(reset_status=True)
        self._refresh_strategy_warning()
        custom_cnt = sum(1 for k, _ in self._strategy_options if k.startswith(lc.CUSTOM_STRATEGY_PREFIX))
        err_cnt = len(lc.get_custom_strategy_diagnostics())
        if fell_back:
            self._flash_strategy_saved("↩ 已回退训练流")
        elif err_cnt > 0:
            self._flash_strategy_saved(f"✓ 自定义 {custom_cnt} 份 · {err_cnt} 份跳过")
        elif custom_cnt > 0:
            self._flash_strategy_saved(f"✓ 已刷新 ({custom_cnt} 份自定义)")
        else:
            self._flash_strategy_saved("✓ 已刷新")
        self._render_current_state(force=True)

    def _refresh_strategy_warning(self) -> None:
        """非训练流时在流派行下方展示柔和暖黄实验提醒与反馈入口；自定义策略不弹实验卡，仅按需轻显 1 行校验提示。"""
        frame = getattr(self, "_strategy_warn_frame", None)
        lbl = getattr(self, "_lbl_strategy_warn", None)
        custom_note = getattr(self, "_lbl_custom_strat_note", None)
        meta = lc.get_strategy_meta(self.strategy if isinstance(self.strategy, dict) else self.strategy_name)
        is_custom = bool(meta.get("is_custom", False))

        if frame is not None and lbl is not None:
            if meta.get("experimental") and not is_custom:
                short_lbl = meta.get("short_label", "该流派")
                lbl.configure(
                    text=(
                        f"▲ 实验版流派提醒：「{short_lbl}」仍处于持续校准阶段，数值与节奏可能不如「训练流」稳定，"
                        f"欢迎抢先试用体验！如果你主玩该流派或发现估价偏差，"
                        f"随时通过反馈入口 / GitHub Issue 分享思路或对局日志，一起把算法打磨得更准！"
                    )
                )
                if not frame.winfo_manager():
                    frame.pack(fill="x", pady=(self._s(9), 0))
            else:
                if frame.winfo_manager():
                    frame.pack_forget()

        if custom_note is not None:
            warns = list(meta.get("warnings") or []) if is_custom else []
            diags = lc.get_custom_strategy_diagnostics()
            note_parts: list[str] = []
            scorer = getattr(self, "_http_scorer", None)
            if scorer is not None and http_scorer_client.is_http_scorer_strategy(self.strategy, "weekday"):
                http_line = scorer.format_status_line(self.strategy)
                if http_line:
                    note_parts.append(http_line)
            if warns:
                note_parts.append(f"提示：{warns[0]}" + (f"（等 {len(warns)} 项）" if len(warns) > 1 else ""))
            if diags:
                bad_files = "、".join(str(d.get("file") or "") for d in diags[:2] if d.get("file"))
                more = f" 等 {len(diags)} 份" if len(diags) > 2 else ""
                note_parts.append(f"已跳过格式异常文件：{bad_files}{more}")
            if note_parts:
                custom_note.configure(text=" · ".join(note_parts))
                if not custom_note.winfo_manager():
                    custom_note.pack(fill="x", pady=(self._s(6), 0))
            else:
                if custom_note.winfo_manager():
                    custom_note.pack_forget()

    def _on_reset_to_training_flow(self) -> None:
        train_lbl = next(
            (lbl for k, lbl in self._strategy_options if k == "training_flow"),
            self._strategy_options[0][1],
        )
        self.var_strategy.set(train_lbl)
        self._on_strategy_changed()

    def _on_open_strategy_feedback(self) -> None:
        meta = lc.get_strategy_meta(self.strategy_name)
        short_lbl = meta.get("short_label", "非训练流")
        try:
            issue_reporter.open_feedback_dialog(
                self.root,
                get_context_fn=self._get_feedback_context,
                initial_category="advice",
                initial_title="",
                initial_description=f"试用流派：{short_lbl}（{self.strategy_name}）\n",
                **self._build_feedback_dialog_kwargs(),
            )
        except Exception as e:
            if messagebox is not None:
                messagebox.showerror("无法打开反馈窗口", str(e), parent=self.root)

    def _on_open_quickstart_legend(self) -> None:
        """打开 1 屏清爽的「上手与角标图例」卡片窗（高 DPI 自适应 + 底栏常驻）。"""
        if tk is None:
            return
        dlg = tk.Toplevel(self.root)
        dlg.title("上手与角标图例 — HoopCoach")
        dpi = max(1.0, min(3.0, float(getattr(self, "_dpi_scale", 1.0) or 1.0)))
        avail_w, avail_h = self._get_screen_work_area()
        scale_w = 1.0 + (dpi - 1.0) * 0.60
        scale_h = 1.0 + (dpi - 1.0) * 0.68
        init_w = min(int(round(520 * scale_w)), max(440, avail_w - 40))
        init_h = min(int(round(500 * scale_h)), max(420, avail_h - 48))
        pos_x = max(16, (avail_w - init_w) // 2)
        pos_y = max(16, (avail_h - init_h) // 2)
        T = self._t()
        dlg.geometry(f"{init_w}x{init_h}+{pos_x}+{pos_y}")
        dlg.minsize(min(int(round(460 * scale_w)), init_w), min(int(round(420 * scale_h)), init_h))
        dlg.configure(bg=T["bg"])
        apply_win32_window_dark_titlebar(dlg, bool(getattr(self, "_is_dark_theme", False)))
        dlg.transient(self.root)
        try:
            dlg.grab_set()
        except Exception:
            pass

        top = tk.Frame(dlg, bg=T["surface"])
        top.pack(side="top", fill="x")
        tk.Label(
            top,
            text="? 1 分钟上手与角标图例",
            bg=T["surface"],
            fg=T["ink"],
            font=self._font(12, bold=True),
            anchor="w",
            padx=16,
            pady=11,
        ).pack(fill="x")
        tk.Frame(top, bg=T["card_border"], height=2).pack(fill="x")

        # 底部确认按钮优先固定，防止高 DPI / 小屏被正文挤出窗外
        btn_wrap = tk.Frame(dlg, bg=T["bg"])
        btn_wrap.pack(side="bottom", fill="x", pady=(6, 14))
        tk.Button(
            btn_wrap,
            text="知道了",
            command=dlg.destroy,
            bg=T["primary"],
            fg="#FFFFFF",
            activebackground=T["primary_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            highlightbackground=T["card_border"],
            highlightthickness=2,
            font=self._font(9, bold=True),
            padx=22,
            pady=6,
            cursor="hand2",
        ).pack()

        body = tk.Frame(dlg, bg=T["bg"])
        body.pack(side="top", fill="both", expand=True, padx=16, pady=(12, 4))

        sections = [
            (
                T["primary"],
                "1. 贴身角标怎么看（颜色 / EV / 哨冲）",
                "• 橙金 ★ 首选：当前综合期望收益 (EV) 最高；灰蓝 🥈/🥉 为次选对比。\n"
                "• EV 数值：已折算 1200 折半、属性上限与经理充能后的等效属性分。\n"
                "• 哨冲 / 控体提示：支援口哨快满 70/100 熟度时自动提醒留体或冲线。",
            ),
            (
                T["blue"],
                "2. 个人角色 / 笔记 / 器材池自动同步",
                "• 无需任何手动录入！正常打开游戏或点「扫描历史战绩」，就会自动从本地日志识别你已有的角色、自备/好友笔记与 SSR 器材。\n"
                "• 首次进入开局选人页与作战室网页，即可直接看到按你手头库存算出的最优配对。",
            ),
            (
                T["ok_dot"],
                "3. 自动隐身与窗口化小提示",
                "• 贴身角标 100% 鼠标穿透，切到微信/浏览器或进大厅、过场与比赛时自动隐身。\n"
                "• 游戏画面内看不到角标时，请确认游戏设为「无边框窗口化」或「窗口化」（独占全屏会压住桌面置顶窗）。",
            ),
        ]

        wrap_w = max(320, init_w - 88)
        for bar_col, title_txt, desc_txt in sections:
            card = tk.Frame(
                body,
                bg=T["surface"],
                highlightbackground=T["card_border"],
                highlightthickness=1,
            )
            card.pack(fill="x", pady=(0, 10))
            tk.Frame(card, bg=bar_col, width=4).pack(side="left", fill="y")
            inner = tk.Frame(card, bg=T["surface"], padx=11, pady=9)
            inner.pack(side="left", fill="both", expand=True)
            tk.Label(
                inner,
                text=title_txt,
                bg=T["surface"],
                fg=T["ink"],
                font=self._font(9, bold=True),
                anchor="w",
            ).pack(fill="x", pady=(0, 4))
            tk.Label(
                inner,
                text=desc_txt,
                bg=T["surface"],
                fg=T["text_secondary"],
                font=self._font(8),
                anchor="w",
                justify="left",
                wraplength=wrap_w,
            ).pack(fill="x")

    def _on_focus_changed(self, _event=None) -> None:
        sel_stat = self.var_focus_stat.get()
        stat_id = next((sid for sid, lbl in FOCUS_STAT_OPTIONS if lbl == sel_stat), None)
        sel_bonus = self.var_focus_bonus.get()
        bonus_val = next((bv for bv, lbl in FOCUS_BONUS_OPTIONS if lbl == sel_bonus), 1.15)
        fc = dict(self.hud_cfg.get("focus") or {})
        fc["stat"] = stat_id
        fc["bonus"] = bonus_val
        if stat_id is not None:
            fc["last_stat"] = stat_id
        self.hud_cfg["focus"] = fc
        self._save_hud_cfg()
        self._sync_focus_bonus_visibility()
        self._flash_strategy_saved("✓ 偏科已生效")
        self.hud.set_hud_config(self.hud_cfg, state=(self.mirror.state if self.mirror else None))
        self._render_current_state(force=True)

    def _on_recs_changed(self) -> None:
        recs = dict(self.hud_cfg.get("recommendations") or {})
        for key, var in self.var_recs.items():
            recs[key] = bool(var.get())
        self.hud_cfg["recommendations"] = recs
        self._save_hud_cfg()
        self._refresh_recs_summary()
        self._flash_strategy_saved("✓ 模块已更新")
        self.hud.set_hud_config(self.hud_cfg, state=(self.mirror.state if self.mirror else None))
        self._render_current_state(force=True)

    def _on_cycle_preview_demo(self) -> None:
        """预览模式下循环演示常用运行态（连接/更新高亮/异常横幅/更新日志弹窗），方便每版验 UI。"""
        if not getattr(self, "_preview_mode", False):
            return
        stage = (int(getattr(self, "_preview_demo_stage", 0)) + 1) % 4
        self._preview_demo_stage = stage
        if stage == 0:
            self._on_dismiss_error_banner()
            self._conn_detail_text = "预览演示 · 2026-12-06_live.txt"
            self._set_connection_status("ok", "已连接")
            self.var_live_preview.set("★ 推荐：投射训练（+46 · 双彩圈） | 体力 78/100 · EV +112.4")
            self._sync_update_buttons(
                state="normal",
                footer_text="检查更新",
                settings_text="检查更新",
                highlight=False,
            )
            self.var_scan_status.set("")
        elif stage == 1:
            self._on_dismiss_error_banner()
            self._conn_detail_text = "预览演示 · 发现新版本"
            self._set_connection_status("ok", "已连接")
            self.var_live_preview.set("★ 周末建议：先买体力药 → 冲刺特训（净收益 +84.2 EV）")
            self._sync_update_buttons(
                state="normal",
                footer_text="▲ 新版 v0.21.0 可更新",
                settings_text="▲ 升级 v0.21.0",
                highlight=True,
            )
            self.var_scan_status.set("")
        elif stage == 2:
            self._set_connection_status("warn", "目录已绑定 · 模拟告警横幅")
            self.var_error_banner.set("⚠ 模拟运行期告警横幅（预览演示，点击忽略可收起）")
            if self._error_banner_frame is not None:
                try:
                    self._error_banner_frame.pack(fill="x", pady=(8, 0))
                except Exception:
                    pass
            self.var_scan_status.set("预览态 3/4 · 非侵入告警横幅")
        else:
            self._on_dismiss_error_banner()
            self._set_connection_status("ok", "已连接（预览演示）· 弹出更新说明")
            self.var_scan_status.set("预览态 4/4 · 更新说明弹窗")
            self._on_open_changelog(is_post_update=False)

    def _ensure_dashboard_server(self) -> str:
        with self._dashboard_lock:
            if self._dashboard_srv is not None:
                return self._dashboard_url
            srv, url, engine, monitor = dashboard_server.start_background_server(
                host="127.0.0.1",
                port=8765,
                log_dir=self.log_dir,
                docs_dir=self.docs_dir,
            )
            self._dashboard_srv = srv
            self._dashboard_url = url
            self._dashboard_engine = engine
            self._dashboard_engine.strategy_name = self.strategy_name
            self._dashboard_monitor = monitor
            return url

    def _start_dashboard_server_async(self) -> None:
        """应用启动错峰后静默拉起本地作战室服务（不弹出浏览器），确保重启后旧作战室标签页可直接复用。"""
        if self._closing:
            return

        def _worker() -> None:
            if self._closing:
                return
            try:
                self._ensure_dashboard_server()
            except Exception as e:
                if not self._closing:
                    self._record_runtime_error("后台启动作战室服务", e)

        threading.Thread(target=_worker, daemon=True).start()

    def _on_open_dashboard(self) -> None:
        if getattr(self, "_preview_mode", False):
            import urllib.request
            try:
                with urllib.request.urlopen("http://127.0.0.1:8765/api/overview", timeout=0.4):
                    webbrowser.open("http://127.0.0.1:8765")
                    self.var_scan_status.set("已复用本地作战室 (127.0.0.1:8765)")
                    return
            except Exception:
                pass
            self.var_scan_status.set("预览模式 · 先敲 site 启动本地作战室即可直开")
            return
        try:
            url = self._ensure_dashboard_server()
        except Exception as e:
            messagebox.showerror("启动作战室失败", str(e), parent=self.root)
            return
        webbrowser.open(url)
        self.var_scan_status.set("作战室已在浏览器打开")

    def _on_scan_runs(self, auto_triggered: bool = False) -> None:
        if getattr(self, "_preview_mode", False):
            self.var_scan_status.set("预览模式 · 模拟扫描完成（未改真实战绩）")
            self._flash_strategy_saved("✓ 模拟扫描完成")
            return
        if self._scanning_runs:
            return
        if not self.log_dir or not os.path.isdir(self.log_dir):
            if not auto_triggered and messagebox is not None:
                messagebox.showwarning("尚未绑定目录", "请先选择《篮球少女》游戏目录后再扫描历史战绩。", parent=self.root)
            return
        self._scanning_runs = True
        try:
            self.btn_scan_runs.configure(state="disabled", text="扫描中...")
        except Exception:
            pass
        self.var_scan_status.set("正在自动同步战绩与个人池..." if auto_triggered else "正在增量扫描战绩...")

        def _worker():
            try:
                # 显式传入当前控制台绑定的日志目录，避免首次启动未识别导致 analyzer.LOG_DIR 为空
                analyzer.LOG_DIR = self.log_dir
                runs = analyzer.extract_all_runs(
                    strategy_name="auto",
                    force_rebuild=False,
                    log_dir=self.log_dir,
                )
                n = len(runs or [])

                n_act = 0
                n_own = 0
                n_eq = 0
                try:
                    chars, _, _, entries_cat = self._get_note_static_db()
                    note_pool = note_advisor.sync_note_and_actor_pool(
                        chars,
                        entries_cat,
                        docs_dir=self.docs_dir,
                        log_dir=self.log_dir,
                    )
                    n_act = len((note_pool or {}).get("owned_actors") or [])
                    n_own = len((note_pool or {}).get("own_notes") or {})
                except Exception as e:
                    self._record_runtime_error("同步笔记角色池", e)

                try:
                    eq_pool = equipment_advisor.sync_equip_pool(
                        docs_dir=self.docs_dir,
                        log_dir=self.log_dir,
                    )
                    n_eq = len((eq_pool or {}).get("owned_cards") or {})
                except Exception as e:
                    self._record_runtime_error("同步器材池", e)

                self._note_pool_mtime = -2.0
                if self._dashboard_engine is not None:
                    self._dashboard_engine.invalidate_caches()
                self._trigger_cloud_push_async(reason="pool_sync")
                if n == 0:
                    log_n = len(glob.glob(os.path.join(self.log_dir, "*.txt")))
                    if log_n > 0:
                        msg = f"暂未解析到完赛局 · 识别 {n_act} 角色 / {n_own} 笔记 / {n_eq} 器材"
                    else:
                        msg = "目录已就绪 · 完成 1 局育成后自动归档"
                else:
                    msg = f"已归档 {n} 局 · 识别 {n_act} 角色 / {n_own} 笔记 / {n_eq} 器材"
            except Exception as e:
                msg = f"扫描失败：{e}"
                self._record_runtime_error("扫描历史战绩", e)
            self.root.after(0, lambda: self._on_scan_done(msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _apply_daily_memo_info(self, info: dict) -> None:
        """将结构化今日进度同步到卡片 3 微型进度胶囊（或冷启动回退文案）。"""
        T = self._t()
        self._last_daily_memo_info = dict(info) if isinstance(info, dict) else None
        var_t = getattr(self, "var_dash_summary_title", None)
        var_s = getattr(self, "var_dash_summary_sub", None)
        if var_t is not None:
            var_t.set(str(info.get("title") or DASHBOARD_SUMMARY_DEFAULT_TITLE))
        if var_s is not None:
            var_s.set(str(info.get("subtitle") or DASHBOARD_SUMMARY_DEFAULT_SUB))

        pills_row = getattr(self, "_daily_pills_row", None)
        fb_lbl = getattr(self, "_daily_fallback_lbl", None)
        if pills_row is None or fb_lbl is None:
            return
        try:
            if info.get("is_live"):
                if fb_lbl.winfo_manager() == "pack":
                    fb_lbl.pack_forget()
                if pills_row.winfo_manager() != "pack":
                    pills_row.pack(fill="x", before=pills_row.master.winfo_children()[-1])

                hm_done = int(info.get("hm_done") or 0)
                hm_target = int(info.get("hm_target") or daily_tracker.HOLY_MOUNTAIN_TARGET)
                ar_done = int(info.get("ar_done") or 0)
                ar_target = int(info.get("ar_target") or daily_tracker.ARENA_TARGET)

                for pill_f, pill_l, name, done, target in (
                    (self._daily_hm_pill, self._daily_hm_lbl, "模拟战", hm_done, hm_target),
                    (self._daily_ar_pill, self._daily_ar_lbl, "竞技场", ar_done, ar_target),
                ):
                    if pill_f is None or pill_l is None:
                        continue
                    is_done = done >= target
                    bg_c = T["pill_done_bg"] if is_done else T["pill_neutral_bg"]
                    fg_c = T["pill_done_fg"] if is_done else T["pill_neutral_fg"]
                    bd_c = T["pill_done_border"] if is_done else T["pill_neutral_border"]
                    suffix = " ✓" if is_done else ""
                    pill_f.configure(bg=T["hero_well"])
                    pill_l.configure(text=f"{name} {done}/{target}{suffix}", bg=bg_c, fg=fg_c)
                    upd = getattr(pill_f, "_update_rounded_bg", None)
                    if callable(upd):
                        upd(fill=bg_c, outline=bd_c, outer_bg=T["hero_well"])
            else:
                if pills_row.winfo_manager() == "pack":
                    pills_row.pack_forget()
                if fb_lbl.winfo_manager() != "pack":
                    fb_lbl.pack(fill="x", before=fb_lbl.master.winfo_children()[-1])
        except Exception:
            pass

    def _refresh_dashboard_live_summary(self, force: bool = True) -> None:
        """刷新卡片 3 作战室入口条左侧的今日每日备忘（模拟战/竞技场微型胶囊 + 训练/借用）。"""
        if getattr(self, "_closing", False):
            return
        if getattr(self, "_preview_mode", False):
            info = load_daily_memo_structured(preview_mode=True)
            self._apply_daily_memo_info(info)
            return

        now = time.monotonic()
        last_ts = float(getattr(self, "_daily_summary_refresh_ts", 0.0))
        if not force and (now - last_ts) < 3.0:
            return
        if getattr(self, "_daily_summary_refreshing", False):
            return
        self._daily_summary_refresh_ts = now
        self._daily_summary_refreshing = True
        log_dir = getattr(self, "log_dir", None)
        base_dir = pc.BASE_DIR

        def _worker() -> None:
            try:
                info = load_daily_memo_structured(
                    log_dir=log_dir,
                    base_dir=base_dir,
                    preview_mode=False,
                )
            except Exception:
                info = {
                    "is_live": False,
                    "title": DASHBOARD_SUMMARY_DEFAULT_TITLE,
                    "subtitle": DASHBOARD_SUMMARY_DEFAULT_SUB,
                }

            def _apply() -> None:
                self._daily_summary_refreshing = False
                if getattr(self, "_closing", False):
                    return
                self._apply_daily_memo_info(info)

            try:
                if getattr(self, "root", None) is not None and not getattr(self, "_closing", False):
                    self.root.after(0, _apply)
                else:
                    self._daily_summary_refreshing = False
            except Exception:
                self._daily_summary_refreshing = False

        threading.Thread(target=_worker, name="daily-memo-summary", daemon=True).start()

    def _on_scan_done(self, msg: str) -> None:
        self._scanning_runs = False
        if self._closing:
            return
        self.btn_scan_runs.configure(state="normal", text="扫描战绩")
        self.var_scan_status.set(msg)
        self._refresh_dashboard_live_summary()

    # ------------------------------------------------------------------
    # 按需数据缓存与轻量去重运行时错误记录
    # ------------------------------------------------------------------

    def _get_note_static_db(self):
        if self._note_static_db is None:
            self._note_static_db = lc.load_note_static_db()
        return self._note_static_db

    def _get_note_pool(self) -> dict:
        pool_path = os.path.join(pc.BASE_DIR, "data", "note_pool.json")
        try:
            mt = os.path.getmtime(pool_path) if os.path.isfile(pool_path) else -1.0
        except OSError:
            mt = -1.0
        if mt == self._note_pool_mtime:
            return self._note_pool_cache
        if mt < 0:
            self._note_pool_cache = {}
            self._note_pool_mtime = -1.0
            return self._note_pool_cache
        try:
            with open(pool_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            self._note_pool_cache = data if isinstance(data, dict) else {}
        except Exception as e:
            self._note_pool_cache = {}
            self._record_runtime_error("读取本地笔记池", e)
        self._note_pool_mtime = mt
        return self._note_pool_cache

    def _get_event_db(self) -> dict:
        if self._event_db is None:
            self._event_db = lc.load_event_db() or {}
        return self._event_db

    def _is_game_in_foreground(self) -> bool:
        """只读检测《篮球少女》游戏窗口当前是否处于前台（避免运行期报错弹窗切屏打断）。"""
        if not pc.IS_WINDOWS:
            return False
        try:
            ghwnd = pc.win32_find_game_hwnd()
            if not ghwnd:
                return False
            return bool(pc.win32_is_foreground_in({int(ghwnd)}))
        except Exception:
            return False

    def _should_auto_popup_runtime_error(self, now_ts: Optional[float] = None) -> bool:
        """判定是否允许自动轻弹快捷报错窗（严格去重、冷却熔断、游戏前台绝不打断）。"""
        if getattr(self, "_closing", False) or getattr(self, "_mute_runtime_error_prompts", False):
            return False
        now = time.time() if now_ts is None else float(now_ts)
        cooldown = float(getattr(self, "_error_prompt_cooldown_sec", 60.0))
        last_ts = float(getattr(self, "_last_error_prompt_ts", 0.0))
        if last_ts > 0 and (now - last_ts) < cooldown:
            return False
        if self._is_game_in_foreground():
            return False
        return True

    def _show_error_banner(self, text: str) -> None:
        try:
            self.var_error_banner.set(text)
            if self._error_banner_frame is not None:
                self._error_banner_frame.pack(fill="x", pady=(8, 0))
        except Exception:
            pass

    def _on_dismiss_error_banner(self) -> None:
        try:
            if self._error_banner_frame is not None:
                self._error_banner_frame.pack_forget()
        except Exception:
            pass

    def _on_mute_runtime_error_prompts(self, muted: bool = True) -> None:
        self._mute_runtime_error_prompts = bool(muted)
        if self._mute_runtime_error_prompts:
            self._on_dismiss_error_banner()

    def _on_report_active_runtime_error(self) -> None:
        payload = self._active_runtime_error
        if not isinstance(payload, dict):
            self._on_open_feedback()
            return
        try:
            issue_reporter.open_feedback_dialog(
                self.root,
                get_context_fn=self._get_feedback_context,
                initial_category=payload.get("category", "crash"),
                initial_title=payload.get("title", ""),
                initial_description=payload.get("description", ""),
                auto_error_banner=f"! 检测到运行异常（{payload.get('context', '运行期')}），标题与脱敏堆栈已自动预填，核对后点右下角即可一键上报。",
                show_mute_session_cb=self._on_mute_runtime_error_prompts,
                **self._build_feedback_dialog_kwargs(),
            )
        except Exception as e:
            if messagebox is not None:
                messagebox.showerror("打开异常上报窗口失败", str(e), parent=self.root)

    def _record_runtime_error(self, context: str, exc: Exception) -> None:
        key = (context, type(exc).__name__, str(exc))
        if key in self._logged_runtime_errors:
            return
        self._logged_runtime_errors.add(key)
        log_path = os.path.join(pc.BASE_DIR, "runtime_error.log")
        tb = traceback.format_exc()
        if not tb or tb.strip() == "NoneType: None":
            tb = f"{type(exc).__name__}: {exc}"
        try:
            if os.path.isfile(log_path) and os.path.getsize(log_path) > 512 * 1024:
                with open(log_path, "r", encoding="utf-8", errors="ignore") as rf:
                    tail = rf.read()[-128 * 1024 :]
                with open(log_path, "w", encoding="utf-8") as wf:
                    wf.write(tail)
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(f"[{ts}] [{context}] {type(exc).__name__}: {exc}\n{tb}\n")
        except Exception:
            pass

        payload = issue_reporter.build_auto_error_payload(context, exc, traceback_text=tb)
        self._active_runtime_error = payload
        try:
            self.var_live_preview.set(f"! {context}异常（{type(exc).__name__}），详情已写入 runtime_error.log")
        except Exception:
            pass
        if not getattr(self, "_mute_runtime_error_prompts", False):
            self._show_error_banner(f"! 检测到运行异常（{context} · {type(exc).__name__}）")
            if self._should_auto_popup_runtime_error():
                self._last_error_prompt_ts = time.time()
                try:
                    if hasattr(self, "root") and self.root is not None:
                        self.root.after(150, self._on_report_active_runtime_error)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # 实时日志增量轮询与 HUD 渲染调度
    # ------------------------------------------------------------------

    def _sync_external_hud_config_if_changed(self) -> None:
        now_m = time.monotonic()
        if (now_m - self._last_cfg_sync_mono) < 0.8:
            return
        self._last_cfg_sync_mono = now_m
        if not os.path.exists(lc.HUD_CONFIG_FILE):
            return
        try:
            cur_mt = os.path.getmtime(lc.HUD_CONFIG_FILE)
        except OSError:
            return
        if cur_mt == self._hud_cfg_mtime:
            return
        self._hud_cfg_mtime = cur_mt
        new_cfg = lc.load_hud_config()
        old_sm = str(self.hud_cfg.get("skill_mode", "score")).strip().lower()
        new_sm = str(new_cfg.get("skill_mode", "score")).strip().lower()
        self.hud_cfg = new_cfg
        var_min = getattr(self, "var_minimize_to_tray", None)
        if var_min is not None:
            new_min = bool(new_cfg.get("minimize_to_tray", True))
            try:
                if bool(var_min.get()) != new_min:
                    var_min.set(new_min)
            except Exception:
                pass
        if new_sm != old_sm or self.var_skill_mode.get() != new_sm:
            self.var_skill_mode.set("combat" if new_sm == "combat" else "score")
            self._sync_skill_mode_segment_styles()
            if hasattr(self, "hud") and self.hud:
                self.hud.set_hud_config(self.hud_cfg, state=(self.mirror.state if self.mirror else None))
            self._render_current_state(force=True)

    def _invalidate_http_scorer(self, *, new_run: bool = False, reset_status: bool = False) -> None:
        self._last_official_weekday_ctx = None
        scorer = getattr(self, "_http_scorer", None)
        if scorer is not None:
            scorer.invalidate(new_run=new_run, reset_status=reset_status)
        if reset_status:
            self._last_http_scorer_status_sig = ()

    def _consume_http_scorer_tick(self) -> None:
        scorer = getattr(self, "_http_scorer", None)
        strat = getattr(self, "strategy", None)
        if scorer is None or not http_scorer_client.is_http_scorer_strategy(strat, "weekday"):
            return
        st_info = scorer.get_status_info()
        st_sig = (st_info.get("state"), st_info.get("model"), st_info.get("reason"))
        if st_sig != getattr(self, "_last_http_scorer_status_sig", ()):
            self._last_http_scorer_status_sig = st_sig
            self._refresh_strategy_warning()
        resp = scorer.poll_result()
        if resp is None:
            return
        ctx = getattr(self, "_last_official_weekday_ctx", None)
        mirror = getattr(self, "mirror", None)
        if not ctx or mirror is None:
            return
        cur_state = mirror.state
        if resp.get("request_id") != ctx.get("req_id"):
            return
        cur_mode = lc.compute_active_hud_view_mode(cur_state)
        if (
            cur_mode not in ("ycjm01", "ycjm02", "store")
            or int(cur_state.get("round_type") or 1) != 1
            or (cur_state.get("exp_round"), cur_state.get("round")) != (ctx.get("exp_round"), ctx.get("round"))
            or not mirror.last_train_cmds
            or len(mirror.last_train_cmds) != 6
            or lc.has_weekday_outing(cur_state)
            or lc.is_in_weekday_special_gasha(cur_state)
        ):
            self._invalidate_http_scorer()
            return
        if (
            isinstance(scorer, http_scorer_client.AsyncHttpScorerClient)
            and scorer.current_display_response(cur_state, mirror.last_train_cmds, strat) is None
        ):
            return
        ext_scored = http_scorer_client.apply_external_scores(ctx["scored"], resp)
        if not ext_scored or ext_scored[0].get("external_score") is None:
            return
        if cur_mode == "store":
            if hasattr(self.hud, "_last_turn_scored"):
                self.hud._last_turn_scored = ext_scored
            return
        self._render_model_turn(cur_state, ext_scored, ctx["shop_tip"])
        self.hud.refresh_scene_overlay(cur_state)

    def _render_model_turn(self, cur_state: dict, ext_scored: list, shop_tip: str) -> None:
        self.hud.render_turn(cur_state, ext_scored, shop_tip)
        best_ext = ext_scored[0]
        ext_s = float(best_ext.get("external_score", 0.0) or 0.0)
        if abs(ext_s) < 0.05:
            ext_s = 0.0
        ext_mdl = str(best_ext.get("external_model") or "").strip()
        mdl_sfx = f" · {ext_mdl}" if ext_mdl else ""
        if hasattr(self, "var_live_preview"):
            self.var_live_preview.set(
                f"◆ 第{int(cur_state.get('round') or 0):02d}/28训 · 体{int(cur_state.get('ps') or 0)} 金{int(cur_state.get('gold') or 0)} ▶ ★ {best_ext['name']} ({ext_s:.1f}{mdl_sfx})"
            )

    def _poll_log_tick(self) -> None:
        if self._closing:
            return
        try:
            self._consume_http_scorer_tick()
            self._sync_external_hud_config_if_changed()
            if self.mirror is None:
                if self.log_dir and os.path.isdir(self.log_dir) and glob.glob(os.path.join(self.log_dir, "*.txt")):
                    self._start_attach_latest_async()
            else:
                prev_log = self.mirror.log_path
                evs = self.mirror.poll()
                if self.mirror.log_path and self.mirror.log_path != prev_log:
                    self._invalidate_http_scorer(new_run=True)
                    if getattr(self, "_story_event_learner", None) is not None:
                        self._story_event_learner.reset()
                    self._set_connection_status("ok", f"已连接 · {os.path.basename(self.mirror.log_path)}")
                    self._render_current_state(force=True)
                elif evs:
                    if not self._scanning_runs:
                        dirty_evs = [ev for ev in evs if isinstance(ev, dict) and ev.get("kind") == "inventory_dirty"]
                        if dirty_evs:
                            lbl = str(dirty_evs[-1].get("label") or "库存变动")
                            self.var_scan_status.set(f"检测到刚{lbl} · 可打开游戏「器材库」2 秒自动核验或点扫描")
                    for ev in evs:
                        if not isinstance(ev, dict):
                            continue
                        ek = ev.get("kind")
                        en = ev.get("name")
                        if ek == "view_open" and en == "equipment_main_view":
                            self._start_equip_visual_follow()
                        elif ek == "view_close" and en == "equipment_main_view":
                            self._stop_equip_visual_follow()
                        elif ek == "view_open" and en in NOTE_VISUAL_VIEWS:
                            self._on_note_visual_view_open(str(en))
                        elif ek == "view_close" and en in NOTE_VISUAL_VIEWS:
                            self._on_note_visual_view_close(str(en))
                        elif ek == "view_open" and en == "formation_support_select_view_v2":
                            self._start_support_select_follow()
                        elif ek == "view_close" and en == "formation_support_select_view_v2":
                            self._stop_support_select_follow()
                        elif ek == "rpc" and en == "education.cs_start_education":
                            self._invalidate_http_scorer(new_run=True)
                            if getattr(self, "_story_event_learner", None) is not None:
                                self._story_event_learner.reset()
                        elif ek == "story_branch_chosen":
                            self._handle_story_learn_event(ev)
                        elif ek == "story_effect_id":
                            self._handle_story_learn_event(ev)
                        elif ek == "story_finalize_learn":
                            self._handle_story_learn_event(ev)
                        elif ek == "rpc" and en == "education.cs_restore_education":
                            self._invalidate_http_scorer(new_run=False)
                        elif ek == "rpc" and en == "education.cs_end_education":
                            self._invalidate_http_scorer(new_run=False)
                            self._trigger_cloud_push_async(reason="edu_end")
                        elif ek == "edu_settled":
                            self._invalidate_http_scorer(new_run=False)
                    self._handle_rainbow_auto_capture_events(evs)
                    self._handle_roster_detail_auto_capture_events(evs)
                    self._render_current_state(force=False)
        except Exception as e:
            self._record_runtime_error("日志轮询", e)
        next_ms = 25 if (self.mirror is not None and self.mirror.fp is not None) else 150
        self.root.after(next_ms, self._poll_log_tick)

    @staticmethod
    def _build_train_cmds_sig(cmds: list) -> tuple:
        if not cmds:
            return ()
        out = []
        for c in cmds:
            if not isinstance(c, dict):
                continue
            gains_t = tuple(sorted((c.get("gains") or c.get("props") or {}).items()))
            mates_t = tuple(c.get("mate_ids") or c.get("teammates") or ())
            sup_t = tuple(
                (int(s.get("card_id") or 0), int(s.get("val") or 0))
                if isinstance(s, dict)
                else s
                for s in (c.get("sup_cards") or c.get("supactor_cards") or ())
            )
            out.append((
                int(c.get("idx") or c.get("cmd_idx") or 0),
                int(c.get("ps") or 0),
                int(c.get("pt") or 0),
                int(c.get("fail_rate") or 0),
                bool(c.get("is_manager", False)),
                bool(c.get("has_xiaodeng", False)),
                tuple(sorted((c.get("currency_tbl") or {}).items())),
                tuple(sorted((c.get("npc_currency_tbl") or {}).items())),
                gains_t,
                mates_t,
                sup_t,
            ))
        return tuple(out)

    def _clear_stale_hud_caches(self, state: dict, skill_choices: object, mode: str = "") -> None:
        if not self.mirror or not self.mirror.last_train_cmds or len(self.mirror.last_train_cmds) != 6:
            if hasattr(self.hud, "_last_turn_scored"):
                self.hud._last_turn_scored = None
            self._invalidate_http_scorer()
        if (
            int(state.get("round_type") or 1) != 2
            and not lc.has_weekday_outing(state)
            and not lc.is_in_weekday_special_gasha(state)
        ):
            if hasattr(self.hud, "_last_wk_adv"):
                self.hud._last_wk_adv = None
        if not state.get("cur_story"):
            if hasattr(self.hud, "_last_story_adv"):
                self.hud._last_story_adv = None
        if not skill_choices:
            if hasattr(self.hud, "_last_skill_evals"):
                self.hud._last_skill_evals = None
        if mode != "initactor" or not state.get("pre_edu_char_id"):
            if hasattr(self.hud, "_last_note_adv"):
                self.hud._last_note_adv = None
            if hasattr(self.hud, "_last_pregame_card"):
                self.hud._last_pregame_card = None

    def _render_current_state(self, force: bool = False) -> None:
        if not self.mirror:
            return
        state = self.mirror.state
        # 进程内已学雪原 30xxx 扭蛋映射跨局保留（绝不写静态源码文件；兼容 object.__new__ 无头单测实例）
        learned_cache = getattr(self, "_blizzard_gasha_learned_cache", None)
        if isinstance(learned_cache, dict) and learned_cache:
            st_learned = state.setdefault("blizzard_gasha_learned_map", {})
            for k_l, v_l in learned_cache.items():
                if k_l not in st_learned:
                    st_learned[k_l] = dict(v_l) if isinstance(v_l, dict) else v_l
        diag_cache = getattr(self, "_blizzard_gasha_learned_diag_cache", None)
        if isinstance(diag_cache, dict) and diag_cache:
            st_diag = state.setdefault("_gasha_blizzard_learned_diag", {})
            for k_d, v_d in diag_cache.items():
                if k_d not in st_diag:
                    st_diag[k_d] = dict(v_d) if isinstance(v_d, dict) else v_d
        mode = lc.compute_active_hud_view_mode(state)

        # 生成完整状态签名，避免重复重绘闪烁，同时确保跨天/面板刷新绝不漏帧
        skill_choices_raw = state.get("cur_skill_choices") or state.get("skill_choices") or ()
        self._clear_stale_hud_caches(state, skill_choices_raw, mode=mode)
        skill_sig = tuple(
            (int(x.get("id") or x.get("skill_id") or 0), int(x.get("lv") or x.get("level") or 0))
            if isinstance(x, dict)
            else x
            for x in skill_choices_raw
        )
        store_sig = tuple(
            (int(it.get("id") or 0), int(it.get("num") or 0), int(it.get("price") or 0))
            for it in (state.get("store_items") or ())
            if isinstance(it, dict)
        )
        train_cmds_sig = self._build_train_cmds_sig(self.mirror.last_train_cmds)
        wk_train_sig = self._build_train_cmds_sig(state.get("weekend_train_cmds") or [])
        weekend_sig = (
            int(state.get("weekend_day") or 0),
            bool(state.get("weekend_train", False)),
            bool(state.get("weekday_outing", False)),
            bool(state.get("weekend_map_open", False)),
            str(state.get("travel_sub_scene") or ""),
            bool(state.get("gasha_is_continue", False)),
            bool(state.get("gasha_pool_stale", False)),
            bool(state.get("gasha_spell_popup_open", False)),
            int(state.get("gasha_chain_event_seq") or 0),
            int(state.get("gasha_select_cnt") or 0),
            int(state.get("gasha_pending_cnt") or 0),
            int(state.get("gasha_refresh_cnt") or 0),
            int(state.get("gasha_refresh_price") or 0),
            bool(state.get("gasha_refreshed_in_session", False)),
            bool(state.get("gasha_is_special", False)),
            len(state.get("blizzard_gasha_learned_map") or {}),
            bool(state.get("_blizzard_gasha_ocr_pending", False)),
            tuple(sorted((state.get("gasha_weights") or {}).items())),
            wk_train_sig,
            repr(state.get("weekend_selections") or {}),
            repr(state.get("weekend_teammates") or {}),
            repr(state.get("weekend_special") or {}),
            repr(state.get("gashapon_list") or []),
            repr(state.get("minigame_list") or []),
        )
        model_sig = None
        if (
            self.mirror.last_train_cmds
            and len(self.mirror.last_train_cmds) == 6
            and http_scorer_client.is_http_scorer_strategy(getattr(self, "strategy", None), "weekday")
        ):
            model_sig = http_scorer_client.compute_weekday_snapshot_sig(
                state,
                self.mirror.last_train_cmds,
                http_scorer_client.get_http_scorer_config(self.strategy),
            )
        data_sig = (
            model_sig,
            int(state.get("exp_round") or 0),
            int(state.get("round") or 0),
            int(state.get("round_type") or 1),
            int(state.get("left_round") or 0),
            bool(state.get("rest_status", False)),
            int(state.get("ps") or 0),
            int(state.get("ps_max") or 130),
            int(state.get("gold") or 0),
            int(state.get("mgr_energy") or 0),
            int(state.get("mgr_explosive") or 0),
            tuple(sorted((state.get("props") or {}).items())),
            tuple(sorted((state.get("prop_max") or {}).items())),
            tuple(sorted((state.get("supactor_card_trammel") or {}).items())),
            bool(state.get("fired_70", False)),
            bool(state.get("fired_71", False)),
            int(state.get("lamp_trammel") or 0),
            tuple(sorted(str(x) for x in (state.get("lamp_fired_events") or ()))),
            state.get("temperature"),
            tuple(sorted((state.get("building_materials") or {}).items())),
            tuple(sorted((state.get("building_levels_by_mat") or {}).items())),
            tuple(sorted((state.get("train_counts") or {}).items())),
            tuple(sorted((state.get("focus_levels") or {}).items())),
            bool(state.get("store_open", False)),
            bool(state.get("store_feature_open", False)),
            store_sig,
            state.get("cur_story"),
            bool(state.get("in_story_choice", False)),
            int(state.get("story_choice_seq", 0) or 0),
            (
                str((state.get("story_visual_ocr") or {}).get("ev_id") or ""),
                int((state.get("story_visual_ocr") or {}).get("seq", -1) or -1),
                str((state.get("story_visual_ocr") or {}).get("layout_key") or ""),
                bool((state.get("story_visual_ocr") or {}).get("ok")),
            ) if isinstance(state.get("story_visual_ocr"), dict) else None,
            state.get("pre_edu_char_id"),
            state.get("main_char_id"),
            skill_sig,
            tuple(sorted(state.get("learned_skills") or ())),
            int(getattr(self.mirror, "train_cmds_seq", 0)),
            train_cmds_sig,
            weekend_sig,
            self.strategy_name,
            (self.hud_cfg.get("focus") or {}).get("stat"),
            (self.hud_cfg.get("focus") or {}).get("bonus"),
            str(self.hud_cfg.get("skill_mode", "score")),
        )
        sig = (mode, data_sig)
        sig_str = repr(sig)
        data_sig_str = repr(data_sig)
        if not force and sig_str == self._last_rendered_sig:
            self.hud.refresh_scene_overlay(state)
            return
        # 零重算快速通道：ycjm01 <-> ycjm02（或周六加训 weekend_main <-> ycjm02）切换且回合数据未变时，
        # 直接复用已算好的评分缓存刷新角标布局，省去重复打分与文案重绘延迟
        last_data_sig = getattr(self, "_last_data_sig", "")
        last_rendered_mode = getattr(self, "_last_rendered_mode", "")
        fast_train_switch = (
            not force
            and data_sig_str == last_data_sig
            and (
                (
                    mode in ("ycjm01", "ycjm02")
                    and last_rendered_mode in ("ycjm01", "ycjm02")
                    and bool(getattr(self.hud, "_last_turn_scored", None))
                )
                or (
                    mode in ("weekend_main", "ycjm02")
                    and last_rendered_mode in ("weekend_main", "ycjm02")
                    and bool(getattr(self.hud, "_last_wk_adv", None))
                )
            )
        )
        self._last_rendered_sig = sig_str
        self._last_data_sig = data_sig_str
        self._last_rendered_mode = mode
        self._sync_gacha_chain_auto_capture(state, mode)
        self._sync_story_choice_auto_capture(state, mode)
        if fast_train_switch:
            self.hud.refresh_scene_overlay(state)
            return

        # 1. 开局选人笔记与本命器材推荐
        if mode == "initactor" and state.get("pre_edu_char_id"):
            self._invalidate_http_scorer()
            rendered_ok = False
            try:
                chars, rules, rel_scores, _entries_cat = self._get_note_static_db()
                pool = self._get_note_pool()
                adv = lc.recommend_notes_for_character(
                    int(state["pre_edu_char_id"]),
                    chars,
                    rules,
                    rel_scores,
                    pool,
                    plan_mode=self.hud_cfg.get("skill_mode", "score"),
                )
                if adv:
                    self.hud.render_note_selection(adv, "", "")
                    rendered_ok = True
                    cname = adv["character"].get("short_name", "")
                    if adv.get("borrow_combos") or adv.get("pure_own_combos"):
                        self.var_live_preview.set(f"◆ 选人配装：{cname}（已推荐最优笔记组合与 5 件器材）")
                    else:
                        self.var_live_preview.set(f"◆ 选人配装：{cname}（通用最优高相性搭档 + 毕业 5 器材）")
            except Exception as e:
                self._record_runtime_error("选人配装推荐", e)
            if not rendered_ok:
                if hasattr(self.hud, "_last_note_adv"):
                    self.hud._last_note_adv = None
                if hasattr(self.hud, "_last_pregame_card"):
                    self.hud._last_pregame_card = None
                if hasattr(self.hud, "_active_view_mode"):
                    self.hud._active_view_mode = "hidden"
                if hasattr(self.hud, "_on_scene_hidden"):
                    self.hud._on_scene_hidden()
                return
            self.hud.refresh_scene_overlay(state)
            return

        # 2. 选技能三选一
        skill_choices = state.get("cur_skill_choices") or state.get("skill_choices")
        if mode in ("skill", "skill_choice") and skill_choices:
            self._invalidate_http_scorer()
            try:
                pool = self._get_note_pool()
                sk_mode = "combat" if str(self.hud_cfg.get("skill_mode", "score")).strip().lower() == "combat" else "score"
                evals = evaluate_skill_choices(
                    int(state.get("main_char_id") or 0),
                    list(skill_choices or []),
                    set(state.get("learned_skills") or ()),
                    note_pool=(pool if pool else None),
                    skill_mode=sk_mode,
                )
                if evals:
                    self.hud.render_skill_choice(state, evals)
                    top = next((x for x in evals if x.get("rank") == 1), evals[0])
                    self.var_live_preview.set(f"★ 技能三选一：首选【{top.get('skill_name', '')}】")
            except Exception as e:
                self._record_runtime_error("选技能推荐", e)
            self.hud.refresh_scene_overlay(state)
            return

        # 3. 剧情分支选项
        if mode in ("story", "story_choice") and state.get("cur_story"):
            self._invalidate_http_scorer()
            try:
                sid, sname = state["cur_story"]
                event_db = self._get_event_db()
                adv = lc.evaluate_story_event(str(sid), str(sname), state, self.strategy, event_db)
                if adv:
                    self.hud.render_story_choice(state, adv)
                    first_rec = (adv.get("recommendation") or "").splitlines()[0]
                    self.var_live_preview.set(f"◆ 事件【{adv.get('ev_name', '')}】：{first_rec}")
            except Exception as e:
                self._record_runtime_error("剧情分支推荐", e)
            self.hud.refresh_scene_overlay(state)
            return

        # 4. 周末 / 商店 / 扭蛋 / 街机 / 公园（含扭蛋连抽态）
        if int(state.get("round_type") or 1) == 2 and int(state.get("exp_round") or 0) > 0:
            self._invalidate_http_scorer()
            try:
                wk = lc.evaluate_weekend_and_shop(state, self.strategy)
                if wk:
                    self.hud.render_weekend_advice(state, wk)
                    self.var_live_preview.set(
                        f"◆ {wk.get('day_tag', '周末')}：★ {wk.get('best_compact') or wk.get('headline', '')} (EV {wk.get('net_best_ev', wk.get('best_ev', 0)):.0f})"
                    )
            except Exception as e:
                self._record_runtime_error("周末决策推荐", e)
            self.hud.refresh_scene_overlay(state)
            return

        # 4a. 平日经理老虎机弹出的特惠扭蛋三选一（cfg_id >= 20000，非野上平日额外出行）
        if int(state.get("round_type") or 1) == 1 and lc.is_in_weekday_special_gasha(state):
            self._invalidate_http_scorer()
            try:
                wk_sp = lc.evaluate_weekend_and_shop(state, self.strategy)
                if wk_sp:
                    self.hud.render_weekend_advice(state, wk_sp)
                    self.var_live_preview.set(
                        f"◆ {wk_sp.get('day_tag', '经理特惠扭蛋')}：★ {wk_sp.get('best_compact') or wk_sp.get('headline', '')} (EV {wk_sp.get('net_best_ev', wk_sp.get('best_ev', 0)):.0f})"
                    )
            except Exception as e:
                self._record_runtime_error("特惠扭蛋推荐", e)
            self.hud.refresh_scene_overlay(state)
            return

        # 4b. 平日野上额外出行（round_type == 1）：同时比价平日 6 训与单动外出；点进大地图/扭蛋/街机/公园/餐厅或触发连抽时直接渲染外出参谋
        is_wd_out_now = lc.has_weekday_outing(state) and int(state.get("exp_round") or 0) > 0
        if is_wd_out_now:
            self._invalidate_http_scorer()
            scored_wd = None
            shop_tip_wd = ""
            if self.mirror.last_train_cmds and len(self.mirror.last_train_cmds) == 6:
                try:
                    scored_wd = lc.score_training_turn(state, self.mirror.last_train_cmds, self.strategy)
                    best_ev_wd = scored_wd[0]["score"] if scored_wd else None
                    shop_tip_wd = lc.format_weekday_shop_tip(
                        state,
                        best_ev=best_ev_wd,
                        strategy=self.strategy,
                        scored_cmds=scored_wd,
                    )
                except Exception as e:
                    self._record_runtime_error("野上平日训练估值", e)
            wk_wd = None
            try:
                wk_wd = lc.evaluate_weekend_and_shop(
                    state,
                    self.strategy,
                    weekday_train_scored=scored_wd,
                )
            except Exception as e:
                self._record_runtime_error("野上额外出行推荐", e)

            in_outing_view = (
                mode in ("weekend_map", "weekend_gashapon", "weekend_minigame", "weekend_park", "weekend_restaurant")
                or bool(wk_wd and wk_wd.get("is_gasha_continue"))
                or not scored_wd
            )
            if in_outing_view and wk_wd:
                if scored_wd and hasattr(self.hud, "_last_turn_scored"):
                    self.hud._last_turn_scored = scored_wd
                self.hud.render_weekend_advice(state, wk_wd)
                self.var_live_preview.set(
                    f"◆ {wk_wd.get('day_tag', '野上额外出行')}：★ {wk_wd.get('best_compact') or wk_wd.get('headline', '')} (EV {wk_wd.get('net_best_ev', wk_wd.get('best_ev', 0)):.0f})"
                )
                self.hud.refresh_scene_overlay(state)
                return
            if scored_wd:
                self.hud.render_turn(state, scored_wd, shop_tip_wd, weekday_outing_wk=wk_wd)
                if wk_wd and (wk_wd.get("best_act") or (0, 0))[0] > 0:
                    self.var_live_preview.set(
                        f"◆ 第{int(state.get('round') or 0):02d}/28训 · 野上额外出行更优 ▶ ★ {wk_wd.get('best_compact', '')} (EV {wk_wd.get('net_best_ev', 0):.0f})"
                    )
                else:
                    best = scored_wd[0]
                    self.var_live_preview.set(
                        f"◆ 第{int(state.get('round') or 0):02d}/28训(可野上外出) · 体{int(state.get('ps') or 0)} 金{int(state.get('gold') or 0)} ▶ ★ {best['name']} (EV {best['score']:.0f})"
                    )
                self.hud.refresh_scene_overlay(state)
                return

        # 5. 平日训练 6 选 1
        if self.mirror.last_train_cmds and len(self.mirror.last_train_cmds) == 6:
            try:
                scored = lc.score_training_turn(state, self.mirror.last_train_cmds, self.strategy)
                best_ev = scored[0]["score"] if scored else None
                shop_tip = lc.format_weekday_shop_tip(
                    state,
                    best_ev=best_ev,
                    strategy=self.strategy,
                    scored_cmds=scored,
                )
                if scored:
                    active_client = getattr(self, "_http_scorer", None)
                    if (
                        model_sig is not None
                        and int(state.get("round_type") or 1) == 1
                        and isinstance(active_client, http_scorer_client.AsyncHttpScorerClient)
                    ):
                        cached_resp = active_client.current_display_response(
                            state,
                            self.mirror.last_train_cmds,
                            self.strategy,
                        )
                        if cached_resp is not None:
                            decorated = http_scorer_client.apply_external_scores(scored, cached_resp)
                            if decorated and decorated[0].get("external_score") is not None:
                                self._render_model_turn(state, decorated, shop_tip)
                                self.hud.refresh_scene_overlay(state)
                                return
                    self.hud.render_turn(state, scored, shop_tip)
                    best = scored[0]
                    self.var_live_preview.set(
                        f"◆ 第{int(state.get('round') or 0):02d}/28训 · 体{int(state.get('ps') or 0)} 金{int(state.get('gold') or 0)} ▶ ★ {best['name']} (EV {best['score']:.0f})"
                    )
                    scorer = getattr(self, "_http_scorer", None)
                    if (
                        scorer is not None
                        and int(state.get("round_type") or 1) == 1
                        and http_scorer_client.is_http_scorer_strategy(self.strategy, "weekday")
                    ):
                        req_id_sub = scorer.submit_weekday(
                            state,
                            self.mirror.last_train_cmds,
                            self.strategy,
                            is_weekday_outing=False,
                        )
                        if req_id_sub is not None:
                            self._last_official_weekday_ctx = {
                                "state": state,
                                "scored": scored,
                                "shop_tip": shop_tip,
                                "req_id": req_id_sub,
                                "exp_round": state.get("exp_round"),
                                "round": state.get("round"),
                            }
                    else:
                        self._last_official_weekday_ctx = None
            except Exception as e:
                self._record_runtime_error("平日训练推荐", e)
            self.hud.refresh_scene_overlay(state)
            return

        # 6. 其他场景（大厅 / 加载 / 过场 / 结算）自动隐藏悬浮窗
        self._invalidate_http_scorer()
        self.hud.refresh_scene_overlay(state)
        if mode == "hidden":
            self.var_live_preview.set("○ 当前处于大厅 / 剧情 / 过场界面，游戏内浮窗已自动隐藏")

    def _start_equip_visual_follow(self) -> None:
        """进入游戏「器材库」界面时启动外部只读 P1-A 无感跟拍线程（零模拟点击、零内存读取，与作战室跟拍严格互斥）。"""
        if self._closing or self._equip_scan_active:
            return
        ok_slot, lease_token, holder = storage_io.acquire_live_scan_slot(
            "win_launcher",
            "equip",
            label="桌面端器材库自动跟拍",
        )
        if not ok_slot:
            if holder and holder.get("owner") != "win_launcher":
                lbl = str(holder.get("label") or holder.get("owner") or "作战室跟拍")
                try:
                    self.var_scan_status.set(f"◆ 当前已有跟拍进行中（{lbl}），已避免重复抓屏")
                except Exception:
                    pass
            return
        self._equip_scan_stop.clear()
        self._equip_scan_active = True
        try:
            self.var_scan_status.set("◆ 已进入器材库 · 正在无感跟拍自有 SSR（轻滑至 SR 边界自动核验最新）")
        except Exception:
            pass

        def _worker() -> None:
            sess = None
            try:
                import equip_visual_scanner
                import screen_capture

                sess = equip_visual_scanner.EquipVisualScanSession(boundary_confirm_frames=2)
                self._equip_scan_session = sess
                last_commit_count = 0
                while not self._closing and not self._equip_scan_stop.is_set():
                    try:
                        frame = screen_capture.capture_game_frame()
                        if frame is not None:
                            out = sess.feed_image(frame)
                            if out.get("changed"):
                                snap = sess.status_snapshot()
                                cnt = int(snap.get("ssr_count") or 0)
                                auth = bool(snap.get("authoritative_sweep"))
                                if auth and not sess.committed_sweep:
                                    res = sess.commit_to_pool()
                                    if res.get("ok"):
                                        last_commit_count = cnt
                                        if self._dashboard_engine is not None:
                                            try:
                                                self._dashboard_engine.invalidate_caches()
                                            except Exception:
                                                pass
                                        msg = f"● 器材库已核验最新（共 {cnt} 张自有 SSR · 已自动入库）"
                                        try:
                                            self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                                            self.root.after(0, lambda m=msg: self.var_live_preview.set(m))
                                            self.root.after(0, self._refresh_dashboard_live_summary)
                                        except Exception:
                                            pass
                                        self._trigger_cloud_push_async(reason="equip_visual_sweep")
                                elif cnt > 0:
                                    msg = f"◆ 器材库无感跟拍中：已识别 {cnt} 张自有 SSR（继续下滑过 SR 即完成核验）"
                                    try:
                                        self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                                    except Exception:
                                        pass
                    except Exception as exc:
                        storage_io.log_throttled_error("win_launcher.equip_visual_follow", exc)
                    self._equip_scan_stop.wait(0.45)

                # 离开器材库时若尚未完整核销但识别到了 SSR，执行纯增量安全落盘（绝不误删）
                if not self._closing and (sess.ssr_cards or sess.detail_updates):
                    if not sess.committed_sweep or len(sess.ssr_cards) > last_commit_count:
                        res = sess.commit_to_pool()
                        if res.get("ok"):
                            if self._dashboard_engine is not None:
                                try:
                                    self._dashboard_engine.invalidate_caches()
                                except Exception:
                                    pass
                            self._trigger_cloud_push_async(reason="equip_visual_commit")
                            cnt = len(sess.ssr_cards)
                            if res.get("authoritative_sweep"):
                                msg = f"● 器材库已核验最新（共 {cnt} 张自有 SSR）"
                            else:
                                msg = f"◆ 已增量记录 {cnt} 张自有 SSR（完整滑至 SR 可亮绿灯核验）"
                            try:
                                self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                                self.root.after(0, self._refresh_dashboard_live_summary)
                            except Exception:
                                pass
            finally:
                if sess is not None and hasattr(sess, "close"):
                    try:
                        sess.close()
                    except Exception:
                        pass
                self._equip_scan_session = None
                self._equip_scan_active = False
                storage_io.release_live_scan_slot(lease_token)

        try:
            t = threading.Thread(target=_worker, name="equip-visual-follow", daemon=True)
            self._equip_scan_thread = t
            t.start()
        except Exception:
            self._equip_scan_active = False
            storage_io.release_live_scan_slot(lease_token)
            raise

    def _stop_equip_visual_follow(self) -> None:
        self._equip_scan_stop.set()

    def _collect_known_friend_names(self) -> list[str]:
        """从本地笔记池与器材池汇总已知好友真名，供昵称 OCR 模糊纠偏复用。"""
        names: set[str] = set()
        try:
            pool = self._get_note_pool()
            for nb in (pool.get("borrowed_notes") or {}).values():
                if isinstance(nb, dict):
                    fr = str(nb.get("friend") or "").strip()
                    if fr and fr != "好友助战" and not fr.startswith("v_nick_"):
                        names.add(fr)
            for real_nm in (pool.get("nickname_bindings") or {}).values():
                rn = str(real_nm or "").strip()
                if rn and rn != "好友助战" and not rn.startswith("v_nick_"):
                    names.add(rn)
        except Exception:
            pass
        try:
            _, eq_pool, _ = equipment_advisor.load_equip_data()
            for card in (eq_pool.get("borrowed_cards") or {}).values():
                if isinstance(card, dict):
                    bf = str(card.get("borrow_friend") or "").strip()
                    if bf and not bf.startswith("v_nick_"):
                        names.add(bf)
            for entries in (eq_pool.get("borrow_lenders") or {}).values():
                if isinstance(entries, list):
                    for it in entries:
                        if isinstance(it, dict):
                            ln = str(it.get("lender_name") or "").strip()
                            if ln and not ln.startswith("v_nick_"):
                                names.add(ln)
        except Exception:
            pass
        return sorted(names)

    def _resolve_cur_main_actor_id(self) -> Optional[int]:
        if self.mirror is None:
            return None
        aid = getattr(self.mirror, "cur_main_actor_id", None)
        if not aid and isinstance(self.mirror.state, dict):
            aid = (
                self.mirror.state.get("cur_main_actor_id")
                or self.mirror.state.get("pre_edu_char_id")
                or self.mirror.state.get("main_char_id")
            )
        try:
            return int(aid) if aid and int(aid) > 0 else None
        except (TypeError, ValueError):
            return None

    @staticmethod
    def _format_note_three_lights(lights: dict) -> str:
        """将三桶灯快照格式化为简短状态栏提示：[我的:xxx] [好友:xxx] [协会:xxx]。"""
        parts: list[str] = []
        for bname, label in (("own", "我的"), ("friend", "好友"), ("guild", "协会")):
            info = lights.get(bname) if isinstance(lights, dict) else None
            if not isinstance(info, dict):
                parts.append(f"[{label}:未扫]")
                continue
            cnt = int(info.get("count") or 0)
            light = str(info.get("light") or "gray")
            if light == "green":
                parts.append(f"[{label}:已核验{cnt}]")
            elif info.get("continuity_broken"):
                parts.append(f"[{label}:断层·回滚]")
            elif cnt > 0:
                parts.append(f"[{label}:跟拍{cnt}]")
            else:
                parts.append(f"[{label}:未扫]")
        return " ".join(parts)

    def _on_toggle_note_live_scan(self) -> None:
        """桌面控制台一键开启/停止「彩+红笔记高频跟拍」，同步在游戏内顶部浮出实时 HUD 胶囊。"""
        if getattr(self, "_preview_mode", False):
            self.var_scan_status.set("预览模式 · 已跳过游戏抓屏（仅演示按钮手感）")
            return
        try:
            self._ensure_dashboard_server()
            eng = self._dashboard_engine
            if eng is None:
                raise RuntimeError("本地作战室引擎未就绪")
            cur = eng.get_note_live_scan_status()
            if cur.get("active"):
                res = eng.stop_note_live_scan(commit=True)
                self._note_pool_mtime = -2.0
                self.var_scan_status.set(str(res.get("phase_hint") or "已停止笔记跟拍并保存"))
                self._refresh_dashboard_live_summary()
            else:
                cur_aid = self._resolve_cur_main_actor_id()
                res = eng.start_note_live_scan(
                    view_type="auto",
                    cur_main_actor_id=cur_aid,
                    interval_sec=0.15,
                )
                if not res.get("ok"):
                    messagebox.showerror("启动笔记跟拍失败", str(res.get("error") or "未知错误"), parent=self.root)
                    return
                self.var_scan_status.set("◆ 彩+红跟拍中：切回游戏点【品质降序】滑至露金卡自动停")
            self._sync_live_scan_buttons()
            self._schedule_live_scan_poll()
        except Exception as e:
            self._record_runtime_error("桌面控制台切换笔记跟拍", e)
            messagebox.showerror("笔记跟拍异常", str(e), parent=self.root)

    def _on_toggle_equip_live_scan(self) -> None:
        """桌面控制台一键开启/停止「器材库 SSR 高频跟拍」，同步在游戏内顶部浮出实时 HUD 胶囊。"""
        if getattr(self, "_preview_mode", False):
            self.var_scan_status.set("预览模式 · 已跳过游戏抓屏（仅演示按钮手感）")
            return
        try:
            self._ensure_dashboard_server()
            eng = self._dashboard_engine
            if eng is None:
                raise RuntimeError("本地作战室引擎未就绪")
            cur = eng.get_equip_live_scan_status()
            if cur.get("active"):
                res = eng.stop_equip_live_scan(commit=True)
                self.var_scan_status.set(str(res.get("phase_hint") or "已停止器材库跟拍并保存"))
                self._refresh_dashboard_live_summary()
            else:
                res = eng.start_equip_live_scan(interval_sec=0.20)
                if not res.get("ok"):
                    messagebox.showerror("启动器材跟拍失败", str(res.get("error") or "未知错误"), parent=self.root)
                    return
                self.var_scan_status.set("◆ 器材库跟拍中：切回游戏滑至露出 SR 紫框即自动停")
            self._sync_live_scan_buttons()
            self._schedule_live_scan_poll()
        except Exception as e:
            self._record_runtime_error("桌面控制台切换器材跟拍", e)
            messagebox.showerror("器材跟拍异常", str(e), parent=self.root)

    def _sync_live_scan_buttons(self) -> bool:
        """同步桌面控制台跟拍按钮文案与状态栏；返回当前是否仍有跟拍会话在运行。"""
        eng = self._dashboard_engine
        if eng is None:
            return False
        try:
            nst = eng.get_note_live_scan_status()
            est = eng.get_equip_live_scan_status()
        except Exception:
            return False
        T = self._t()
        note_active = bool(nst.get("active"))
        equip_active = bool(est.get("active"))
        self._last_live_scan_active = (note_active, equip_active)
        if self.btn_note_live_scan is not None:
            if note_active:
                rb = int(nst.get("rainbow_count") or 0)
                rd = int(nst.get("red_count") or 0)
                self.btn_note_live_scan.configure(
                    text=f"停跟拍 (彩{rb}红{rd})",
                    outer_bg=T["surface"],
                    bg=T["primary"],
                    hover_bg=T["primary_hover"],
                    fg="#FFFFFF",
                    hover_fg="#FFFFFF",
                    border=T["primary"],
                    hover_border=T["primary_hover"],
                    icon="stop",
                    icon_color="#FFFFFF",
                )
            else:
                self.btn_note_live_scan.configure(
                    text="跟拍笔记",
                    outer_bg=T["surface"],
                    bg=T["secondary_btn"],
                    hover_bg=T["secondary_btn_hover"],
                    fg=T["ink"],
                    hover_fg=T["ink"],
                    border=T["border_soft"],
                    hover_border=T["chip_hover_border"],
                    icon="camera",
                    icon_color=T["blue"],
                )
        if self.btn_equip_live_scan is not None:
            if equip_active:
                sc = int(est.get("ssr_count") or 0)
                self.btn_equip_live_scan.configure(
                    text=f"停跟拍 (SSR {sc})",
                    outer_bg=T["surface"],
                    bg=T["primary"],
                    hover_bg=T["primary_hover"],
                    fg="#FFFFFF",
                    hover_fg="#FFFFFF",
                    border=T["primary"],
                    hover_border=T["primary_hover"],
                    icon="stop",
                    icon_color="#FFFFFF",
                )
            else:
                self.btn_equip_live_scan.configure(
                    text="跟拍器材",
                    outer_bg=T["surface"],
                    bg=T["secondary_btn"],
                    hover_bg=T["secondary_btn_hover"],
                    fg=T["ink"],
                    hover_fg=T["ink"],
                    border=T["border_soft"],
                    hover_border=T["chip_hover_border"],
                    icon="camera",
                    icon_color=T["blue"],
                )
        if note_active:
            hint = str(nst.get("phase_hint") or "")
            if hint:
                self.var_scan_status.set(hint[:48])
        elif equip_active:
            hint = str(est.get("phase_hint") or "")
            if hint:
                self.var_scan_status.set(hint[:48])
        else:
            if nst.get("phase_state") == "done" and nst.get("auto_stopped"):
                self._note_pool_mtime = -2.0
                self.var_scan_status.set(str(nst.get("phase_hint") or "笔记跟拍已完成")[:48])
                self._refresh_dashboard_live_summary()
            elif est.get("phase_state") == "done" and est.get("auto_stopped"):
                self.var_scan_status.set(str(est.get("phase_hint") or "器材跟拍已完成")[:48])
                self._refresh_dashboard_live_summary()
        return note_active or equip_active

    def _schedule_live_scan_poll(self) -> None:
        if self._closing:
            return
        if self._live_scan_poll_job is not None:
            try:
                self.root.after_cancel(self._live_scan_poll_job)
            except Exception:
                pass
            self._live_scan_poll_job = None

        def _tick() -> None:
            self._live_scan_poll_job = None
            if self._closing:
                return
            if self._sync_live_scan_buttons():
                self._live_scan_poll_job = self.root.after(450, _tick)

        self._live_scan_poll_job = self.root.after(450, _tick)

    def _on_note_visual_view_open(self, view_name: str) -> None:
        """记录笔记视图上下文并刷新主练角色 ID，不再在游戏笔记页静默自动拉起跟拍（统一由桌面控制台/作战室手动开启）。"""
        self._note_scan_views.add(view_name)
        self._note_scan_view_hint = view_name
        cur_aid = self._resolve_cur_main_actor_id()
        eng = self._dashboard_engine
        if eng is not None and cur_aid:
            try:
                with eng._live_scan_lock:
                    sess = eng._note_live_scan.get("session")
                    if sess is not None:
                        sess.set_main_actor(cur_aid)
            except Exception:
                pass

    def _on_note_visual_view_close(self, view_name: str) -> None:
        self._note_scan_views.discard(view_name)
        if self._note_scan_views:
            self._note_scan_view_hint = next(iter(self._note_scan_views))
            return
        if self.mirror is not None and hasattr(self.mirror, "is_in_any_note_view") and self.mirror.is_in_any_note_view():
            return
        self._stop_note_visual_follow()

    def _start_note_visual_follow(self, view_name: str = "auto") -> None:
        """进入游戏笔记 / 好友视图时启动后台只读 P1-B 无感跟拍线程（零模拟键鼠、零内存读取，与作战室跟拍严格互斥）。"""
        if self._closing or self._note_scan_active:
            return
        ok_slot, lease_token, holder = storage_io.acquire_live_scan_slot(
            "win_launcher",
            "note",
            label="桌面端笔记自动跟拍",
        )
        if not ok_slot:
            if holder and holder.get("owner") != "win_launcher":
                lbl = str(holder.get("label") or holder.get("owner") or "作战室跟拍")
                try:
                    self.var_scan_status.set(f"◆ 当前已有跟拍进行中（{lbl}），已避免重复抓屏")
                except Exception:
                    pass
            return
        self._note_scan_stop.clear()
        self._note_scan_active = True
        self._note_scan_view_hint = view_name or "auto"
        try:
            self.var_scan_status.set("◆ 笔记页无感跟拍已启动 · [我的:未扫] [好友:未扫] [协会:未扫]")
        except Exception:
            pass

        def _worker() -> None:
            sess = None
            try:
                import note_visual_scanner
                import screen_capture

                sess = note_visual_scanner.NoteVisualScanSession(
                    cur_main_actor_id=self._resolve_cur_main_actor_id(),
                    known_friends=self._collect_known_friend_names(),
                )
                self._note_scan_session = sess
                while not self._closing and not self._note_scan_stop.is_set():
                    try:
                        cur_aid = self._resolve_cur_main_actor_id()
                        if cur_aid:
                            sess.set_main_actor(cur_aid)
                        frame = screen_capture.capture_game_frame()
                        if frame is not None:
                            vt = self._note_scan_view_hint or "auto"
                            out = sess.feed_image(frame, view_type=vt)
                            if out.get("changed") or out.get("continuity_broken"):
                                lights_txt = self._format_note_three_lights(sess.get_three_lights_status())
                                if out.get("continuity_broken"):
                                    msg = f"! 滚屏过快断层(请往回微滚) · {lights_txt}"
                                else:
                                    msg = f"◆ 笔记跟拍中 · {lights_txt}"
                                try:
                                    self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                                except Exception:
                                    pass
                    except Exception as exc:
                        storage_io.log_throttled_error("win_launcher.note_visual_follow", exc)
                    self._note_scan_stop.wait(0.45)

                # 离开笔记相关视图后自动收尾提交（三桶独立核销 + 4 道防误杀铁律）
                if not self._closing:
                    res = sess.commit_to_pool()
                    lights_txt = self._format_note_three_lights(sess.get_three_lights_status())
                    if res.get("ok"):
                        self._note_pool_mtime = -2.0
                        if self._dashboard_engine is not None:
                            try:
                                self._dashboard_engine.invalidate_caches()
                            except Exception:
                                pass
                        self._trigger_cloud_push_async(reason="note_visual_commit")
                        msg = f"● 笔记已同步入库 · {lights_txt}"
                        try:
                            self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                            self.root.after(0, lambda m=msg: self.var_live_preview.set(m))
                            self.root.after(0, self._refresh_dashboard_live_summary)
                        except Exception:
                            pass
            finally:
                if sess is not None and hasattr(sess, "close"):
                    try:
                        sess.close()
                    except Exception:
                        pass
                self._note_scan_session = None
                self._note_scan_active = False
                storage_io.release_live_scan_slot(lease_token)

        try:
            t = threading.Thread(target=_worker, name="note-visual-follow", daemon=True)
            self._note_scan_thread = t
            t.start()
        except Exception:
            self._note_scan_active = False
            storage_io.release_live_scan_slot(lease_token)
            raise

    def _stop_note_visual_follow(self) -> None:
        self._note_scan_stop.set()

    def _start_support_select_follow(self) -> None:
        """进入开局选器材借卡页 (`formation_support_select_view_v2`) 时顺路启动 P1-C 借卡大佬只读识别（与作战室跟拍互斥）。"""
        if self._closing or self._support_scan_active:
            return
        ok_slot, lease_token, _holder = storage_io.acquire_live_scan_slot(
            "win_launcher",
            "support",
            label="桌面端借卡顺路识别",
        )
        if not ok_slot:
            return
        self._support_scan_stop.clear()
        self._support_scan_active = True

        def _worker() -> None:
            sess = None
            try:
                import equip_visual_scanner
                import screen_capture

                sess = equip_visual_scanner.SupportSelectScanSession(
                    known_friends=self._collect_known_friend_names(),
                )
                self._support_scan_session = sess
                while not self._closing and not self._support_scan_stop.is_set():
                    try:
                        frame = screen_capture.capture_game_frame()
                        if frame is not None:
                            sess.feed_image(frame)
                    except Exception as exc:
                        storage_io.log_throttled_error("win_launcher.support_select_follow", exc)
                    self._support_scan_stop.wait(0.55)

                if not self._closing and sess.lender_items:
                    res = sess.commit_to_pool()
                    if res.get("ok") and int(res.get("recorded") or 0) > 0:
                        if self._dashboard_engine is not None:
                            try:
                                self._dashboard_engine.invalidate_caches()
                            except Exception:
                                pass
                        self._trigger_cloud_push_async(reason="borrow_lenders_commit")
                        cnt = int(res.get("recorded") or 0)
                        msg = f"◆ 已顺路记录 {cnt} 条好友借卡大佬参考（配装推荐可直接查看）"
                        try:
                            self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                        except Exception:
                            pass
            finally:
                if sess is not None and hasattr(sess, "close"):
                    try:
                        sess.close()
                    except Exception:
                        pass
                self._support_scan_session = None
                self._support_scan_active = False
                storage_io.release_live_scan_slot(lease_token)

        try:
            t = threading.Thread(target=_worker, name="support-select-follow", daemon=True)
            self._support_scan_thread = t
            t.start()
        except Exception:
            self._support_scan_active = False
            storage_io.release_live_scan_slot(lease_token)
            raise

    def _stop_support_select_follow(self) -> None:
        self._support_scan_stop.set()

    def _get_rainbow_auto_capture(self):
        if self._rainbow_auto_capture is None:
            try:
                import note_scan_session

                self._rainbow_auto_capture = note_scan_session.RainbowNoteAutoCaptureController(
                    owner="win_launcher",
                    on_captured=self._on_rainbow_note_captured,
                )
            except Exception as exc:
                storage_io.log_throttled_error("win_launcher.init_rainbow_auto_capture", exc)
                return None
        return self._rainbow_auto_capture

    def _handle_rainbow_auto_capture_events(self, evs: list[dict]) -> None:
        if self._closing or not evs:
            return
        # 快速过滤：仅含相关视图或 note_rpc 事件时才进入控制器
        relevant = [
            ev for ev in evs
            if isinstance(ev, dict)
            and (
                ev.get("kind") == "note_rpc"
                or (
                    ev.get("kind") in ("view_open", "view_close")
                    and str(ev.get("name") or "") in (
                        "train_note_trans_result_view",
                        "education_end_reward_view",
                        "education_auto_end_reward_view",
                        "edu_end_note_breakdown_view",
                        "activity_edu_extra_pt_reward_view",
                        "favor_level_up_view",
                        "message_box_view",
                        "train_note_detail_view",
                        "train_note_main_view_v2",
                        "formation_train_note_select_view",
                        "friend_main_view_v2",
                    )
                )
            )
        ]
        if not relevant:
            return
        ctrl = self._get_rainbow_auto_capture()
        if ctrl is None:
            return
        try:
            st = self.mirror.state if self.mirror is not None else None
            ctrl.handle_events(relevant, mirror_state=st)
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.rainbow_auto_capture", exc)

    def _on_rainbow_note_captured(self, info: dict) -> None:
        if self._closing or not isinstance(info, dict):
            return
        self._note_pool_mtime = -2.0
        msg = str(info.get("message") or "").strip()
        if self._dashboard_engine is not None:
            try:
                self._dashboard_engine.notify_pool_updated(
                    event={"kind": "rainbow_note", "label": msg or "已自动收录 7阶彩笔记"},
                )
            except Exception:
                pass
        self._refresh_dashboard_live_summary()
        self._trigger_cloud_push_async(reason="rainbow_auto_capture")

    def _get_gacha_chain_auto_capture(self):
        ctrl = getattr(self, "_gacha_chain_auto_capture", None)
        if ctrl is None:
            try:
                import gacha_visual_parser

                def _is_pending(ev_seq: int) -> bool:
                    if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
                        return False
                    st = self.mirror.state
                    return (
                        bool(st.get("gasha_is_continue"))
                        and bool(st.get("gasha_pool_stale"))
                        and not bool(st.get("gasha_spell_popup_open"))
                        and int(st.get("gasha_chain_event_seq", 0) or 0) == int(ev_seq)
                        and lc.compute_active_hud_view_mode(st) == "weekend_gashapon"
                    )

                def _on_resolved(ev_seq: int, g_list: list[dict], meta: dict) -> None:
                    root_w = getattr(self, "root", None)
                    if getattr(self, "_closing", False) or root_w is None:
                        return
                    try:
                        root_w.after(
                            0,
                            lambda s=int(ev_seq), gl=list(g_list), mt=dict(meta or {}): self._on_gacha_chain_ocr_resolved(
                                s, gl, mt
                            ),
                        )
                    except Exception:
                        pass

                def _get_parse_ctx(_ev_seq: int):
                    if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
                        return None, None
                    st = self.mirror.state
                    return (
                        [dict(x) for x in (st.get("gashapon_list") or ()) if isinstance(x, dict)],
                        set(st.get("gasha_dirty_slots") or ()),
                    )

                def _on_diag(diag: dict) -> None:
                    if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
                        return
                    try:
                        self.mirror.state["_gasha_last_ocr_diag"] = dict(diag or {})
                    except Exception:
                        pass

                def _is_blizzard_pending(pool_sig: tuple) -> bool:
                    if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
                        return False
                    st = self.mirror.state
                    return (
                        not bool(st.get("gasha_pool_stale"))
                        and not bool(st.get("gasha_spell_popup_open"))
                        and lc.compute_active_hud_view_mode(st) == "weekend_gashapon"
                        and gacha_visual_parser.build_blizzard_gacha_pool_sig(st) == pool_sig
                        and bool(gacha_visual_parser.get_blizzard_unknown_gacha_slots(st))
                    )

                def _get_blizzard_parse_ctx(_pool_sig: tuple):
                    if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
                        return None, None
                    st = self.mirror.state
                    unk_s = gacha_visual_parser.get_blizzard_unknown_gacha_slots(st)
                    return (
                        [dict(x) for x in (st.get("gashapon_list") or ()) if isinstance(x, dict)],
                        {int(u["idx"]) for u in unk_s},
                    )

                def _on_blizzard_resolved(pool_sig: tuple, resolved_by_idx: dict, meta: dict) -> None:
                    root_w = getattr(self, "root", None)
                    if getattr(self, "_closing", False) or root_w is None:
                        return
                    try:
                        root_w.after(
                            0,
                            lambda ps=pool_sig, rb=dict(resolved_by_idx or {}), mt=dict(meta or {}): self._on_blizzard_unknown_gacha_ocr_resolved(
                                ps, rb, mt
                            ),
                        )
                    except Exception:
                        pass

                def _on_blizzard_finished(pool_sig: tuple, meta: dict) -> None:
                    root_w = getattr(self, "root", None)
                    if getattr(self, "_closing", False) or root_w is None:
                        return
                    try:
                        root_w.after(
                            0,
                            lambda ps=pool_sig, mt=dict(meta or {}): self._on_blizzard_unknown_gacha_ocr_finished(
                                ps, mt
                            ),
                        )
                    except Exception:
                        pass

                ctrl = gacha_visual_parser.GachaChainAutoCaptureController(
                    on_resolved=_on_resolved,
                    on_diag=_on_diag,
                    is_event_still_pending=_is_pending,
                    get_parse_context=_get_parse_ctx,
                    on_blizzard_unknown_resolved=_on_blizzard_resolved,
                    on_blizzard_unknown_finished=_on_blizzard_finished,
                    is_blizzard_pool_still_pending=_is_blizzard_pending,
                    get_blizzard_parse_context=_get_blizzard_parse_ctx,
                )
                self._gacha_chain_auto_capture = ctrl
            except Exception as exc:
                storage_io.log_throttled_error("win_launcher.init_gacha_chain_auto_capture", exc)
                return None
        return ctrl

    def _sync_gacha_chain_auto_capture(self, state: dict, mode: str) -> None:
        if getattr(self, "_closing", False):
            return
        if state.get("gasha_spell_popup_open"):
            state["_blizzard_gasha_ocr_pending"] = False
            ctrl = getattr(self, "_gacha_chain_auto_capture", None)
            if ctrl is not None:
                ctrl.cancel_pending()
            return
        if (
            mode == "weekend_gashapon"
            and state.get("gasha_is_continue")
            and state.get("gasha_pool_stale")
            and int(state.get("gasha_chain_event_seq", 0) or 0) > 0
        ):
            state["_blizzard_gasha_ocr_pending"] = False
            ctrl = self._get_gacha_chain_auto_capture()
            if ctrl is not None:
                ctrl.trigger_for_event(int(state.get("gasha_chain_event_seq", 0) or 0))
            return
        if mode == "weekend_gashapon" and not state.get("gasha_pool_stale"):
            try:
                import gacha_visual_parser

                unk_slots = gacha_visual_parser.get_blizzard_unknown_gacha_slots(state)
                if unk_slots:
                    ctrl = self._get_gacha_chain_auto_capture()
                    if ctrl is not None:
                        p_sig = gacha_visual_parser.build_blizzard_gacha_pool_sig(state)
                        ctrl.trigger_for_blizzard_unknown(p_sig)
                        state["_blizzard_gasha_ocr_pending"] = ctrl.is_blizzard_pool_in_flight(p_sig)
                        return
            except Exception as exc:
                storage_io.log_throttled_error("win_launcher.sync_blizzard_unknown_gacha_ocr", exc)
        state["_blizzard_gasha_ocr_pending"] = False
        ctrl = getattr(self, "_gacha_chain_auto_capture", None)
        if ctrl is not None:
            ctrl.cancel_pending()

    def _get_story_event_learner(self):
        learner = getattr(self, "_story_event_learner", None)
        if learner is None:
            try:
                import story_visual_parser

                learner = story_visual_parser.StoryEventLearner()
                self._story_event_learner = learner
            except Exception as exc:
                storage_io.log_throttled_error("win_launcher.init_story_event_learner", exc)
                return None
        return learner

    def _handle_story_learn_event(self, ev: dict) -> None:
        learner = self._get_story_event_learner()
        if learner is None or not isinstance(ev, dict):
            return
        try:
            ek = ev.get("kind")
            if ek == "story_branch_chosen":
                learner.on_branch_selected(
                    ev.get("ev_id"),
                    str(ev.get("ev_name") or ""),
                    ev.get("br_idx"),
                    ev.get("snap_state") or {},
                )
            elif ek == "story_effect_id":
                if ev.get("eff_id") is not None:
                    learner.on_effect_id(int(ev["eff_id"]))
            elif ek == "story_finalize_learn":
                if learner.has_pending:
                    event_db = self._get_event_db()
                    learner.finalize(
                        ev.get("post_state") or {},
                        event_db,
                        classify_fn=lc.classify_shared_story_event,
                        save_fn=lc.save_event_db,
                    )
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.story_event_learn", exc)

    def _get_story_choice_auto_capture(self):
        ctrl = getattr(self, "_story_choice_auto_capture", None)
        if ctrl is None:
            try:
                import story_visual_parser

                def _is_pending(ev_id: str, expected_seq: int) -> bool:
                    if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
                        return False
                    st = self.mirror.state
                    cur_st = st.get("cur_story")
                    return bool(
                        st.get("in_story_choice")
                        and cur_st
                        and str(cur_st[0]) == str(ev_id)
                        and int(st.get("story_choice_seq", 0) or 0) == int(expected_seq)
                    )

                def _on_resolved(ev_id: str, ev_seq: int, parsed: dict) -> None:
                    if getattr(self, "_closing", False):
                        return
                    try:
                        root_w = getattr(self, "root", None)
                        if root_w is not None:
                            root_w.after(0, lambda e=ev_id, s=ev_seq, p=parsed: self._on_story_choice_ocr_resolved(e, s, p))
                    except Exception:
                        pass

                ctrl = story_visual_parser.StoryChoiceAutoCaptureController(
                    on_resolved=_on_resolved,
                    is_event_still_pending=_is_pending,
                )
                self._story_choice_auto_capture = ctrl
            except Exception as exc:
                storage_io.log_throttled_error("win_launcher.init_story_choice_auto_capture", exc)
                return None
        return ctrl

    def _sync_story_choice_auto_capture(self, state: dict, mode: str) -> None:
        if getattr(self, "_closing", False):
            return
        if mode in ("story", "story_choice") and state.get("in_story_choice") and state.get("cur_story"):
            try:
                import story_visual_parser

                sid, sname = state["cur_story"]
                event_db = self._get_event_db()
                shared_kind = lc.classify_shared_story_event(str(sid), str(sname), state=state)
                if story_visual_parser.should_trigger_story_visual_ocr(
                    str(sid), str(sname), state, event_db, shared_kind=shared_kind
                ):
                    ctrl = self._get_story_choice_auto_capture()
                    if ctrl is not None:
                        ctrl.trigger_for_story(str(sid), int(state.get("story_choice_seq", 0) or 0))
                    return
            except Exception as exc:
                storage_io.log_throttled_error("win_launcher.sync_story_choice_ocr", exc)
        ctrl = getattr(self, "_story_choice_auto_capture", None)
        if ctrl is not None:
            ctrl.cancel_pending()

    def _on_story_choice_ocr_resolved(self, ev_id: str, ev_seq: int, parsed: dict) -> None:
        if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
            return
        try:
            import story_visual_parser

            if story_visual_parser.apply_visual_story_choice_to_state(
                self.mirror.state,
                str(ev_id),
                int(ev_seq),
                parsed,
            ):
                self._render_current_state(force=True)
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.on_story_choice_ocr_resolved", exc)

    def _on_gacha_chain_ocr_resolved(self, ev_seq: int, g_list: list[dict], meta: dict) -> None:
        if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
            return
        try:
            import gacha_visual_parser

            if gacha_visual_parser.apply_visual_gacha_pool_to_state(
                self.mirror.state,
                g_list,
                expected_event_seq=ev_seq,
            ):
                self._render_current_state(force=True)
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.on_gacha_chain_ocr_resolved", exc)

    def _on_blizzard_unknown_gacha_ocr_resolved(
        self,
        pool_sig: tuple,
        resolved_by_idx: dict,
        meta: dict,
    ) -> None:
        if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
            return
        try:
            import gacha_visual_parser

            st = self.mirror.state
            if gacha_visual_parser.apply_visual_blizzard_unknown_gacha_to_state(
                st,
                resolved_by_idx,
                expected_pool_sig=pool_sig,
            ):
                learned_cache = getattr(self, "_blizzard_gasha_learned_cache", None)
                if not isinstance(learned_cache, dict):
                    learned_cache = {}
                    self._blizzard_gasha_learned_cache = learned_cache
                for k_l, v_l in (st.get("blizzard_gasha_learned_map") or {}).items():
                    learned_cache[k_l] = dict(v_l) if isinstance(v_l, dict) else v_l
                diag_cache = getattr(self, "_blizzard_gasha_learned_diag_cache", None)
                if not isinstance(diag_cache, dict):
                    diag_cache = {}
                    self._blizzard_gasha_learned_diag_cache = diag_cache
                for k_d, v_d in (st.get("_gasha_blizzard_learned_diag") or {}).items():
                    diag_cache[k_d] = dict(v_d) if isinstance(v_d, dict) else v_d
                self._render_current_state(force=True)
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.on_blizzard_unknown_gacha_ocr_resolved", exc)

    def _on_blizzard_unknown_gacha_ocr_finished(self, pool_sig: tuple, meta: dict) -> None:
        if getattr(self, "_closing", False) or getattr(self, "mirror", None) is None:
            return
        st = self.mirror.state
        was_pending = bool(st.get("_blizzard_gasha_ocr_pending"))
        st["_blizzard_gasha_ocr_pending"] = False
        if was_pending and lc.compute_active_hud_view_mode(st) == "weekend_gashapon":
            self._render_current_state(force=True)

    def _get_roster_detail_auto_capture(self):
        if self._roster_detail_auto_capture is None:
            try:
                import roster_detail_parser

                self._roster_detail_auto_capture = roster_detail_parser.RosterDetailAutoCaptureController(
                    owner="win_launcher",
                    on_captured=self._on_roster_detail_captured,
                )
            except Exception as exc:
                storage_io.log_throttled_error("win_launcher.init_roster_detail_auto_capture", exc)
                return None
        return self._roster_detail_auto_capture

    def _handle_roster_detail_auto_capture_events(self, evs: list[dict]) -> None:
        if self._closing or not evs:
            return
        relevant = [
            ev for ev in evs
            if isinstance(ev, dict)
            and (
                (ev.get("kind") == "inventory_dirty" and ev.get("domain") == "roster")
                or (
                    ev.get("kind") == "note_rpc"
                    and str(ev.get("name") or "") == "note.cs_batch_note_trans_finalactors"
                )
                or (
                    ev.get("kind") in ("view_open", "view_close")
                    and str(ev.get("name") or "") in (
                        "finalactor_base_info_view_v2",
                        "edu_end_sign_actor_detail_view",
                        "education_end_reward_view",
                        "education_auto_end_reward_view",
                        "edu_end_note_breakdown_view",
                        "train_note_main_view_v2",
                        "lobby_main_view",
                    )
                )
            )
        ]
        if not relevant:
            return
        ctrl = self._get_roster_detail_auto_capture()
        if ctrl is None:
            return
        try:
            st = self.mirror.state if self.mirror is not None else None
            ctrl.handle_events(relevant, mirror_state=st)
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.roster_detail_auto_capture", exc)

    def _on_roster_detail_captured(self, info: dict) -> None:
        if self._closing or not isinstance(info, dict):
            return
        if self._dashboard_engine is not None:
            try:
                self._dashboard_engine.invalidate_caches()
            except Exception:
                pass

    def _start_cloud_pull_async(self) -> None:
        """启动时后台静默拉取并合并云漫游数据（默认关闭，仅用户开启后才发网络请求，绝不阻塞 UI）。"""
        if self._closing:
            return

        def _worker() -> None:
            if self._closing:
                return
            with self._cloud_sync_lock:
                try:
                    res = cloud_sync.pull_and_merge_if_enabled(docs_dir=self.docs_dir)
                except Exception as exc:
                    storage_io.log_throttled_error("win_launcher.cloud_pull", exc)
                    return
            if self._closing or not isinstance(res, dict) or res.get("skipped"):
                return
            if res.get("ok") and res.get("merged"):
                self._note_pool_mtime = -2.0
                try:
                    equipment_advisor.load_equip_data(force_reload=True)
                except Exception as exc:
                    storage_io.log_throttled_error("win_launcher.cloud_pull.reload_equip", exc)
                if self._dashboard_engine is not None:
                    try:
                        self._dashboard_engine.invalidate_caches()
                    except Exception as exc:
                        storage_io.log_throttled_error("win_launcher.cloud_pull.invalidate_caches", exc)
                ver = int(res.get("version") or 0)
                msg = f"● 多端云漫游已合并最新数据（版本 v{ver}）"
                try:
                    self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                    self.root.after(0, self._refresh_dashboard_live_summary)
                except Exception:
                    pass

        threading.Thread(target=_worker, name="cloud-sync-pull", daemon=True).start()

    def _trigger_cloud_push_async(self, reason: str = "") -> None:
        """育成结束 / 视觉盘点提交 / 同步刷池后后台静默推送云漫游（默认关闭时零网络开销）。"""
        if self._closing:
            return
        now = time.monotonic()
        if (now - float(getattr(self, "_cloud_push_last_ts", 0.0))) < 2.0:
            return
        self._cloud_push_last_ts = now

        def _worker() -> None:
            if self._closing:
                return
            with self._cloud_sync_lock:
                try:
                    cloud_sync.push_if_enabled(docs_dir=self.docs_dir)
                except Exception as exc:
                    storage_io.log_throttled_error("win_launcher.cloud_push", exc, context=reason)

        threading.Thread(target=_worker, name=f"cloud-sync-push-{reason or 'auto'}", daemon=True).start()

    def _on_close(self, force_quit: bool = False) -> None:
        if getattr(self, "_closing", False):
            return
        if not force_quit and self._should_minimize_to_tray():
            self._cancel_conn_tooltip()
            self._cancel_anim("status_dot_pulse")
            root = getattr(self, "root", None)
            if root is not None:
                try:
                    root.withdraw()
                except Exception:
                    pass
            if not getattr(self, "_tray_hint_shown", False):
                self._tray_hint_shown = True
                tray = getattr(self, "_tray_icon", None)
                if tray is not None and hasattr(tray, "show_balloon"):
                    try:
                        tray.show_balloon(
                            "HoopCoach · 实时军师",
                            "HoopCoach 已最小化到托盘，实时角标与出彩自动入库仍在后台运行",
                        )
                    except Exception:
                        pass
            return

        self._closing = True
        self._cancel_conn_tooltip()
        self._cancel_update_poll_job()
        scorer = getattr(self, "_http_scorer", None)
        if scorer is not None:
            try:
                scorer.close()
            except Exception:
                pass

        for anim_key in list(getattr(self, "_anim_jobs", {}).keys()):
            self._cancel_anim(anim_key)

        tray = getattr(self, "_tray_icon", None)
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
            self._tray_icon = None

        poll_job = getattr(self, "_live_scan_poll_job", None)
        if poll_job is not None and getattr(self, "root", None) is not None:
            try:
                self.root.after_cancel(poll_job)
            except Exception:
                pass
            self._live_scan_poll_job = None

        for stop_attr in ("_equip_scan_stop", "_note_scan_stop", "_support_scan_stop"):
            evt = getattr(self, stop_attr, None)
            if evt is not None:
                try:
                    evt.set()
                except Exception:
                    pass

        # 先收口作战室活跃跟拍线程（不阻塞提交）
        dash_eng = getattr(self, "_dashboard_engine", None)
        if dash_eng is not None and hasattr(dash_eng, "close_live_scans"):
            try:
                dash_eng.close_live_scans(commit=False)
            except Exception:
                pass

        # 短超时 join 桌面端后台跟拍线程，避免退出卡死 UI
        cur_thread = threading.current_thread()
        for t_attr in ("_equip_scan_thread", "_note_scan_thread", "_support_scan_thread"):
            th = getattr(self, t_attr, None)
            if th is not None and th is not cur_thread and th.is_alive():
                try:
                    th.join(timeout=0.8)
                except Exception:
                    pass

        # 显式关闭可能仍挂在实例上的视觉扫描会话（释放异步 OCR 队列与工作线程）
        for sess_attr in ("_note_scan_session", "_equip_scan_session", "_support_scan_session", "_rainbow_auto_capture", "_roster_detail_auto_capture", "_gacha_chain_auto_capture", "_story_choice_auto_capture"):
            sess = getattr(self, sess_attr, None)
            if sess is not None:
                try:
                    if hasattr(sess, "close"):
                        sess.close()
                except Exception:
                    pass
                setattr(self, sess_attr, None)

        # 关闭作战室日志监控器的 tailer 句柄
        dash_mon = getattr(self, "_dashboard_monitor", None)
        if dash_mon is not None:
            try:
                if hasattr(dash_mon, "close"):
                    dash_mon.close()
                elif getattr(dash_mon, "tailer", None) is not None:
                    dash_mon.tailer.close()
            except Exception:
                pass

        hud = getattr(self, "hud", None)
        if hud is not None:
            try:
                hud.close_cleanly(quit_main_loop=False)
            except Exception:
                pass
        mirror = getattr(self, "mirror", None)
        if mirror is not None:
            try:
                mirror.close()
            except Exception:
                pass
        dash_srv = getattr(self, "_dashboard_srv", None)
        if dash_srv is not None:
            try:
                dash_srv.shutdown()
                dash_srv.server_close()
            except Exception:
                pass

        # 若已加载本地 OCR 引擎，有序关闭常驻子进程
        ocr_mod = sys.modules.get("local_ocr")
        if ocr_mod is not None:
            eng = getattr(ocr_mod, "_DEFAULT_OCR_ENGINE", None)
            if eng is not None and hasattr(eng, "close"):
                try:
                    eng.close()
                except Exception:
                    pass

        root = getattr(self, "root", None)
        if root is not None:
            try:
                root.destroy()
            except Exception:
                pass

    def run(self) -> None:
        self.root.mainloop()


def main(
    skip_startup_guards: bool = False,
    preview_mode: Optional[bool] = None,
    theme_override: Optional[str] = None,
) -> None:
    if preview_mode is None:
        preview_mode = any(arg in ("--preview", "--ui-preview") for arg in sys.argv[1:])
    if theme_override is None:
        argv = sys.argv[1:]
        for idx, arg in enumerate(argv):
            if arg.startswith("--theme="):
                theme_override = arg.split("=", 1)[1].strip()
                break
            if arg == "--theme" and idx + 1 < len(argv):
                theme_override = argv[idx + 1].strip()
                break
    if not skip_startup_guards and not preview_mode:
        try:
            if pc.warn_if_archive_temp_run(pc.BASE_DIR):
                return
            acquired, _mutex_handle = pc.acquire_single_instance_mutex()
            if not acquired:
                return
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.startup_guards", exc)
    app = LQSNCoachDesktopApp(preview_mode=bool(preview_mode), theme_override=theme_override)
    app.run()


if __name__ == "__main__":
    main()
