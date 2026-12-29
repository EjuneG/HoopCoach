#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher/theme.py — HoopCoach 桌面控制台日/夜双色 Design Tokens、系统主题检测、Win32 标题栏适配与色阶/缓动原语。
"""

from __future__ import annotations

import ctypes
import os
from typing import Optional

import platform_compat as pc


THEME_MODE_OPTIONS = (
    ("system", "跟随系统"),
    ("light", "浅色"),
    ("dark", "深色"),
)

# 清爽球馆战术板日间配色：亮白通透顶栏 × 12px 圆角 1px 冷灰蓝细边浮卡（与作战室 / 贴身角标共享核心 Design Tokens）
THEME_LIGHT: dict[str, str] = {
    "bg": "#EEF3FA",               # 清爽球馆战术板冷灰蓝画布底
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
    "card_border": "#D2DFF2",      # 1px 安静冷灰蓝卡片细边（清爽球馆战术板）
    "card_shadow": "#E3ECF8",      # 极轻柔底托微影（亮度须高于 card_border）
    "bubble_shadow": "#D6E2F6",    # 看板娘气泡柔冷蓝底托影
    "bubble_border": "#E4B343",    # 看板娘应援气泡暖金细边
    "chip_bg": "#F2F6FD",          # 未选中战术胶囊浅底
    "chip_hover": "#E4EEFF",       # 战术胶囊悬停浅蓝底
    "chip_border": "#D7E3F7",      # 战术胶囊细描边
    "chip_hover_border": "#B5CAF0",# 战术胶囊悬停描边
    "hero_well": "#F4F7FC",        # 作战室入口通透浅底（无框）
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
    "err_banner_cta_bg": "#E11D48",  # 异常横幅「一键上报」主按钮
    "err_banner_cta_hover": "#BE123C",
    "err_banner_cta_fg": "#FFFFFF",
    "upd_banner_bg": "#FFF7DB",    # 首页顶部新版提醒横幅（暖金）
    "upd_banner_border": "#F59E0B",
    "upd_banner_fg": "#78350F",
    "upd_banner_btn_bg": "#F59E0B",
    "upd_banner_btn_hover": "#D97706",
    "upd_banner_btn_fg": "#101B33",  # 新版横幅「立即更新」字色
    "notice_banner_bg": "#EEF4FF", # 首页顶部赛季/赶工公告横幅（清透天蓝）
    "notice_banner_border": "#93C5FD",
    "notice_banner_fg": "#1E3A8A",
    "tooltip_bg": "#101B33",       # 悬浮提示气泡
    "tooltip_fg": "#FFFFFF",
    "disabled_bg": "#E6ECF5",      # 禁用态按钮
    "disabled_fg": "#93A3BE",
}

# 夜间模式配色：深蓝夜场球馆 × 12px 圆角 1px 柔深蓝细边浮卡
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
    "card_border": "#26395C",      # 1px 柔和深蓝卡片细边（清爽球馆战术板·夜）
    "card_shadow": "#080E1B",      # 柔深底托微影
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
    "err_banner_cta_bg": "#D93654",  # 异常横幅「一键上报」主按钮
    "err_banner_cta_hover": "#B92A45",
    "err_banner_cta_fg": "#FFFFFF",
    "upd_banner_bg": "#2F2411",    # 首页顶部新版提醒横幅（夜场暖金）
    "upd_banner_border": "#D99216",
    "upd_banner_fg": "#FDE68A",
    "upd_banner_btn_bg": "#FFC42E",
    "upd_banner_btn_hover": "#E8AE1C",
    "upd_banner_btn_fg": "#101B33",  # 新版横幅「立即更新」字色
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

FONT_FAMILY = "Microsoft YaHei UI" if pc.IS_WINDOWS else "Noto Sans CJK SC"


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


def parse_hex_rgb(hex_color: str) -> tuple[int, int, int]:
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


def lerp_hex(c1: str, c2: str, t: float) -> str:
    """在两个 #RRGGBB 颜色间做线性插值（t 裁剪至 [0, 1]）。"""
    u = max(0.0, min(1.0, float(t)))
    r1, g1, b1 = parse_hex_rgb(c1)
    r2, g2, b2 = parse_hex_rgb(c2)
    r = int(round(r1 + (r2 - r1) * u))
    g = int(round(g1 + (g2 - g1) * u))
    b = int(round(b1 + (b2 - b1) * u))
    return f"#{r:02X}{g:02X}{b:02X}"


def darken_hex(hex_color: str, factor: float = 0.88) -> str:
    """将颜色略微压暗，用于按钮按压瞬间的实体阻尼反馈。"""
    r, g, b = parse_hex_rgb(hex_color)
    f = max(0.0, min(1.0, float(factor)))
    return f"#{int(round(r * f)):02X}{int(round(g * f)):02X}{int(round(b * f)):02X}"


def ease_out_cubic(t: float) -> float:
    u = max(0.0, min(1.0, float(t)))
    inv = 1.0 - u
    return 1.0 - inv * inv * inv


def ease_out_back(t: float) -> float:
    u = max(0.0, min(1.0, float(t)))
    c1 = 1.70158
    c3 = c1 + 1.0
    p = u - 1.0
    return 1.0 + c3 * p * p * p + c1 * p * p
