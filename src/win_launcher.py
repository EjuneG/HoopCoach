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
import dashboard_server
import equipment_advisor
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

FOCUS_BONUS_OPTIONS = [
    (1.15, "轻度 1.15×"),
    (1.30, "强力 1.30×"),
]

# 亮色日系校园篮球番 × 漫画硬边贴纸色板（与贴身角标 HUD / 作战室 / 官网共享 Design Tokens）
THEME = {
    "bg": "#F5F8FF",               # 画纸奶白底
    "bg_alt": "#EAF1FF",           # 次浅底 / 轨道底
    "surface": "#FFFFFF",          # 纯白卡片底
    "surface_hover": "#F0F5FF",    # 卡片内悬停浅底
    "well": "#EAF1FF",             # 控件槽 / 胶囊轨道底
    "well_hover": "#DCE7FF",       # 控件槽悬停
    "ink": "#101B33",              # 漫画深墨蓝描边 & 主文字
    "border": "#1D2F55",           # 卡片次级墨蓝描边
    "border_soft": "#C5D5F5",      # 卡片内部柔和描边（去黑框套黑框）
    "card_shadow": "#1D2F55",      # 轻巧漫画硬偏移阴影
    "divider": "#DCE6FA",          # 卡片内柔和分隔线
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
    "gold_soft": "#FFF6DB",        # 暖金浅底（看板娘气泡）
    "gold_fg": "#8A4F00",          # 暖金深字
    "secondary_btn": "#EAF1FF",    # 次级按钮浅蓝底
    "secondary_btn_hover": "#DCE7FF",
    "seg_active_bg": "#1B5BFF",    # 分段胶囊选中底（宝蓝）
    "seg_active_fg": "#FFFFFF",    # 分段胶囊选中字
    "ok_bg": "#E6FAF4",            # 薄荷绿浅底
    "ok_fg": "#097A58",            # 深薄荷绿字（亮底高对比）
    "ok_dot": "#12B886",           # 薄荷绿运行圆点
    "hud_on_bg": "#12B886",        # HUD 运行态薄荷绿按钮
    "hud_on_hover": "#0CA678",     # HUD 运行态悬停
    "hud_off_bg": "#435370",       # HUD 暂停态深灰蓝按钮
    "hud_off_hover": "#2E3E5C",    # HUD 暂停态悬停
    "warn_dot": "#FFB703",         # 警告冠军金圆点
    "warn_bg": "#FFB703",          # 更新高亮底（冠军金）
    "warn_hover": "#E8A200",       # 更新高亮悬停
    "warn_fg": "#101B33",          # 更新高亮深墨蓝字
    "err_dot": "#F03E5A",          # 异常莓红圆点
    "berry": "#F03E5A",            # 警示莓红
    "feedback_bg": "#E8F0FF",      # 反馈按钮浅宝蓝底
    "feedback_hover": "#D4E4FF",   # 反馈按钮悬停
    "feedback_fg": "#1139A6",      # 反馈按钮深宝蓝字
    "scroll_thumb": "#B9CAE8",     # 亮色滚动条滑块
    "scroll_thumb_hover": "#1B5BFF",
}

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
):
    """用 Pillow 2× 超采样渲染带墨蓝硬边与漫画阴影的圆角 Q 版贴纸（缺库/缺图返回 None）。"""
    if not img_path or not os.path.isfile(img_path):
        return None
    try:
        from PIL import Image, ImageDraw  # type: ignore
    except Exception:
        return None

    try:
        scale = 2
        offset = 2
        out_w = size + offset
        out_h = size + offset
        w2, h2 = out_w * scale, out_h * scale
        s2 = size * scale
        off2 = offset * scale
        rad2 = 11 * scale
        border_w = 2 * scale

        canvas = Image.new("RGBA", (w2, h2), bg_hex)
        draw = ImageDraw.Draw(canvas)

        # 硬边漫画偏移阴影
        draw.rounded_rectangle(
            [off2, off2, off2 + s2 - 1, off2 + s2 - 1],
            radius=rad2,
            fill=THEME["ink"],
        )

        # 圆角底色
        fill_bg = THEME["gold_soft"] if hover else THEME["well"]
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

        # 清晰深墨蓝 / 宝蓝描边
        stroke_col = THEME["blue"] if hover else THEME["ink"]
        draw.rounded_rectangle(
            [0, 0, s2 - 1, s2 - 1],
            radius=rad2,
            outline=stroke_col,
            width=border_w,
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


class LQSNCoachDesktopApp:
    """HoopCoach 桌面控制台 + 游戏内悬浮 HUD 统一调度器（亮色校园漫画风双页签布局）。"""

    def __init__(self, preview_mode: bool = False) -> None:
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
        if pc.IS_WINDOWS:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass

        self.root = tk.Tk()
        self.root.title("HoopCoach · 实时军师（本地预览）" if self._preview_mode else "HoopCoach · 实时军师")
        self._dpi_scale = self._detect_dpi_scale()
        avail_w, avail_h = self._get_screen_work_area()
        init_w = min(int(round(560 * (1.0 + (self._dpi_scale - 1.0) * 0.55))), max(472, avail_w - 32))
        init_h = min(int(round(760 * (1.0 + (self._dpi_scale - 1.0) * 0.65))), max(520, avail_h - 36))
        self.root.geometry(f"{init_w}x{init_h}")
        self.root.minsize(468, min(520, init_h))
        self.root.configure(bg=THEME["bg"])
        self._apply_window_icon()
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
        self._tab_buttons: dict[str, tk.Button] = {}
        self._mode_buttons: dict[str, tk.Button] = {}
        self._skill_mode_buttons: dict[str, tk.Button] = {}
        self._hud_cfg_mtime: float = (
            os.path.getmtime(lc.HUD_CONFIG_FILE) if os.path.exists(lc.HUD_CONFIG_FILE) else 0.0
        )
        self._last_cfg_sync_mono: float = 0.0
        self._wrap_labels: list[tuple[tk.Label, int]] = []
        self._status_dot_lbl: Optional[tk.Label] = None
        self._btn_update_settings: Optional[tk.Button] = None
        self.btn_open_dashboard: Optional[tk.Button] = None
        self.btn_note_live_scan: Optional[tk.Button] = None
        self.btn_equip_live_scan: Optional[tk.Button] = None
        self._live_scan_poll_job = None
        self.cb_strategy: Optional[ttk.Combobox] = None
        self.cb_focus_stat: Optional[ttk.Combobox] = None
        self.cb_focus_bonus: Optional[ttk.Combobox] = None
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

        self.docs_dir, self.log_dir = pc.resolve_game_dirs(interactive_on_missing=False)
        self.hud_cfg = lc.load_hud_config(
            auto_migrate=not self._preview_mode,
            create_if_missing=not self._preview_mode,
        )
        valid_strat_keys = {k for k, _ in STRATEGY_OPTIONS}
        saved_strat = str(self.hud_cfg.get("strategy_name") or "training_flow").strip()
        self.strategy_name = saved_strat if saved_strat in valid_strat_keys else "training_flow"
        self.strategy = lc.load_strategy(self.strategy_name)

        self.mirror: Optional[LiveLogMirror] = None
        self._last_rendered_sig = ""
        self._last_data_sig = ""
        self._last_rendered_mode = ""
        self._last_note_char_id: Optional[int] = None
        self._last_story_key = None

        # Tk 控制变量
        self.var_hud_enabled = tk.BooleanVar(value=True)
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
            (lbl for k, lbl in STRATEGY_OPTIONS if k == self.strategy_name),
            STRATEGY_OPTIONS[0][1],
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
        self.var_live_preview = tk.StringVar(value="等待进入《篮球少女》育成或选人界面...")
        self.var_scan_status = tk.StringVar(value="")

        self._setup_styles()
        self._build_ui()
        self._refresh_recs_summary()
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
                check_synergy_fn=equipment_advisor.check_lineup_and_equip_synergy,
                get_char_role_tags_fn=get_char_role_tags,
                store_item_catalog=lc.STORE_ITEM_CATALOG,
            )
        self.hud.on_diegetic_changed_cb = self._on_hud_diegetic_synced
        self.hud.on_positions_changed_cb = self._on_hud_positions_synced
        self.var_diegetic_mode.set("diegetic" if self.hud.diegetic_mode else "compact")
        self._sync_mode_segment_styles(animate=False)
        self._sync_skill_mode_segment_styles(animate=False)
        self._refresh_hud_hint_text()
        self._apply_initial_window_geometry()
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

    def _detect_dpi_scale(self) -> float:
        """读取当前 Tk 缩放比并换算相对 96 DPI (100%) 的物理倍率（1.0~3.0）。"""
        try:
            tk_scaling = float(self.root.tk.call("tk", "scaling") or (96.0 / 72.0))
            return max(1.0, min(3.0, tk_scaling / (96.0 / 72.0)))
        except Exception:
            return 1.0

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
        """根据实际组件测量高度与当前屏幕 DPI 自适应计算初始窗口尺寸，确保首页主按钮（如打开作战室网页）无需下拉即可完整展示。"""
        try:
            dpi_scale = getattr(self, "_dpi_scale", 1.0)
            avail_w, avail_h = self._get_screen_work_area()
            self.root.update_idletasks()

            hdr_req_w = self._header_shell.winfo_reqwidth() if self._header_shell is not None else 0
            bot_req_w = (self._bottom_wrap.winfo_reqwidth() + 40) if self._bottom_wrap is not None else 0
            home_frame = self._tab_frames.get("home")
            settings_frame = self._tab_frames.get("settings")
            home_req_w = (home_frame.winfo_reqwidth() + 24) if home_frame is not None else 0
            settings_req_w = (settings_frame.winfo_reqwidth() + 24) if settings_frame is not None else 0

            design_w = int(round(548 * (1.0 + (dpi_scale - 1.0) * 0.55)))
            max_w = max(468, avail_w - int(round(32 * dpi_scale)))
            init_w = min(max_w, max(design_w, hdr_req_w + 16, bot_req_w, home_req_w, settings_req_w))

            if self._scroll_canvas is not None and self._scroll_window_id is not None:
                self._scroll_canvas.itemconfigure(self._scroll_window_id, width=init_w)
            for lbl, inset in self._wrap_labels:
                try:
                    lbl.configure(wraplength=max(240, init_w - inset))
                except Exception:
                    pass
            self.root.update_idletasks()

            accent_h = self._accent_bar.winfo_reqheight() if self._accent_bar is not None else 4
            header_h = self._header_shell.winfo_reqheight() if self._header_shell is not None else 66
            bottom_h = (self._bottom_wrap.winfo_reqheight() + 18) if self._bottom_wrap is not None else 82
            scroll_pad_h = 14
            breathing_h = int(round(10 * dpi_scale))
            chrome_h = accent_h + header_h + bottom_h + scroll_pad_h + breathing_h

            cards_h = self._cards_host.winfo_reqheight() if self._cards_host is not None else 0
            home_h = max(cards_h, home_frame.winfo_reqheight() if home_frame is not None else 0)
            settings_h = settings_frame.winfo_reqheight() if settings_frame is not None else 0

            design_h = int(round(520 * (1.0 + (dpi_scale - 1.0) * 0.62)))
            home_needed_h = chrome_h + home_h
            both_needed_h = chrome_h + max(home_h, settings_h)
            max_h = max(500, avail_h - int(round(36 * dpi_scale)))

            desired_h = both_needed_h if both_needed_h <= max_h else home_needed_h
            init_h = min(max_h, max(design_h, desired_h))

            min_w = min(init_w, max(468, int(round(468 * min(dpi_scale, 1.35)))))
            min_h = min(init_h, max(500, int(round(520 * min(dpi_scale, 1.35)))))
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

            img = Image.open(ico_path).resize((64, 64))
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

    def _refresh_mascot_sticker(self, animate: bool = False) -> None:
        item = self._current_mascot()
        if not item:
            self.var_mascot_name.set("")
            return
        self.var_mascot_name.set(f"★ {item['name']}")
        if self._mascot_btn is None:
            return
        try:
            img_norm = render_mascot_sticker_image(
                item["path"], size=40, hover=False, bg_hex=THEME["surface"]
            )
            img_hov = render_mascot_sticker_image(
                item["path"], size=40, hover=True, bg_hex=THEME["surface"]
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
                        size=40,
                        hover=True,
                        bg_hex=THEME["surface"],
                        content_scale=sc,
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
        quip_text = f"★ {item['name']}：{item['quip']}"
        self.var_mascot_quip.set(quip_text)
        if not hasattr(self, "root") or self.root is None:
            return
        try:
            self._cancel_anim("mascot_bubble_in")
            self._cancel_anim("mascot_bubble_out")
            if self._mascot_quip_after_id is not None:
                self.root.after_cancel(self._mascot_quip_after_id)
                self._mascot_quip_after_id = None
            if self._mascot_quip_bubble is not None:
                self._mascot_quip_bubble.destroy()
                self._mascot_quip_bubble = None

            bubble = tk.Frame(
                self.root,
                bg=THEME["gold_soft"],
                highlightbackground=THEME["ink"],
                highlightthickness=2,
                padx=10,
                pady=3,
            )
            tk.Label(
                bubble,
                text=quip_text,
                bg=THEME["gold_soft"],
                fg=THEME["ink"],
                font=self._font(8, bold=True),
            ).pack()
            start_y, target_y = 50.0, 62.0
            bubble.place(x=74, y=int(start_y))
            bubble.lift()
            self._mascot_quip_bubble = bubble
            t0 = time.monotonic()

            def _slide_in() -> None:
                if getattr(self, "_closing", False) or self._mascot_quip_bubble is not bubble:
                    return
                dt = (time.monotonic() - t0) / 0.16
                if dt >= 1.0:
                    try:
                        bubble.place(x=74, y=int(target_y))
                    except Exception:
                        pass
                    self._anim_jobs.pop("mascot_bubble_in", None)
                    return
                y_now = start_y + (target_y - start_y) * _ease_out_back(dt)
                try:
                    bubble.place(x=74, y=int(round(y_now)))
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
            y_now = 62.0 - 11.0 * _ease_out_cubic(dt)
            try:
                bubble.place(x=74, y=int(round(y_now)))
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
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except Exception:
            pass
        style.configure(
            "Anime.TCombobox",
            fieldbackground=THEME["surface"],
            background=THEME["well"],
            foreground=THEME["text"],
            selectbackground=THEME["surface"],
            selectforeground=THEME["text"],
            arrowcolor=THEME["text_secondary"],
            bordercolor=THEME["border_soft"],
            lightcolor=THEME["border_soft"],
            darkcolor=THEME["border_soft"],
            padding=(10, 7),
            font=self._font(9),
        )
        style.map(
            "Anime.TCombobox",
            fieldbackground=[("readonly", THEME["surface"]), ("focus", THEME["surface"])],
            foreground=[("readonly", THEME["text"]), ("disabled", THEME["muted"])],
            background=[("active", THEME["well_hover"]), ("pressed", "#C7DAFF")],
            bordercolor=[("focus", THEME["blue"]), ("hover", THEME["blue"])],
            lightcolor=[("focus", THEME["blue"]), ("hover", THEME["blue"])],
            darkcolor=[("focus", THEME["blue"]), ("hover", THEME["blue"])],
            arrowcolor=[("active", THEME["blue"]), ("hover", THEME["blue"])],
            selectbackground=[("readonly", THEME["surface"])],
            selectforeground=[("readonly", THEME["text"])],
        )
        # 下拉弹出列表同步亮色漫画高对比风格，杜绝黑底黑字或白底白字
        try:
            self.root.option_add("*TCombobox*Listbox.background", THEME["surface"])
            self.root.option_add("*TCombobox*Listbox.foreground", THEME["text"])
            self.root.option_add("*TCombobox*Listbox.selectBackground", THEME["blue"])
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
            background=THEME["scroll_thumb"],
            troughcolor=THEME["bg"],
            bordercolor=THEME["bg"],
            lightcolor=THEME["scroll_thumb"],
            darkcolor=THEME["scroll_thumb"],
            arrowcolor=THEME["border"],
            relief="flat",
            width=8,
        )
        style.map(
            "Anime.Vertical.TScrollbar",
            background=[("active", THEME["scroll_thumb_hover"]), ("pressed", THEME["blue_deep"])],
        )

    def _sync_scroll_layout(self, _event=None) -> None:
        if self._scroll_canvas is None or self._cards_host is None:
            return
        try:
            c_w = self._scroll_canvas.winfo_width()
            c_h = self._scroll_canvas.winfo_height()
            if c_w > 40 and self._scroll_window_id is not None:
                self._scroll_canvas.itemconfigure(self._scroll_window_id, width=c_w)
                for lbl, inset in self._wrap_labels:
                    try:
                        lbl.configure(wraplength=max(240, c_w - inset))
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
            lbl.configure(text=label_text, fg=THEME["ok_fg"])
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
            col = _lerp_hex(THEME["ok_dot"], "#72E8C6", wave * 0.72)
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
        try:
            bar_w = max(360, int(accent_bar.winfo_width() or 548))
        except Exception:
            bar_w = 548
        target_x = 0.0 if tab_key == "home" else float(max(120, bar_w - 152))
        self._cancel_anim("accent_slide")
        if not animate or getattr(self, "root", None) is None:
            self._accent_pos_x = target_x
            try:
                orange_bar.place(x=int(round(target_x)), y=0, width=124, height=4)
                gold_bar.place(x=int(round(target_x + 124)), y=0, width=28, height=4)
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
                    orange_bar.place(x=int(round(target_x)), y=0, width=124, height=4)
                    gold_bar.place(x=int(round(target_x + 124)), y=0, width=28, height=4)
                except Exception:
                    pass
                self._anim_jobs.pop("accent_slide", None)
                return
            cur_x = start_x + (target_x - start_x) * _ease_out_cubic(u)
            self._accent_pos_x = cur_x
            try:
                orange_bar.place(x=int(round(cur_x)), y=0, width=124, height=4)
                gold_bar.place(x=int(round(cur_x + 124)), y=0, width=28, height=4)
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
                if is_active_fn():
                    self._animate_widget_colors(btn, bg_to=THEME["blue_deep"], duration_ms=100)
                else:
                    self._animate_widget_colors(btn, bg_to=THEME["well_hover"], fg_to=THEME["ink"], duration_ms=100)
            except Exception:
                pass

        def _leave(_e):
            try:
                if is_active_fn():
                    self._animate_widget_colors(btn, bg_to=THEME["seg_active_bg"], fg_to=THEME["seg_active_fg"], duration_ms=120)
                else:
                    self._animate_widget_colors(btn, bg_to=THEME["well"], fg_to=THEME["text_secondary"], duration_ms=120)
            except Exception:
                pass

        def _press(_e):
            try:
                self._cancel_anim(f"col:{id(btn)}")
                if is_active_fn():
                    btn.configure(bg=_darken_hex(THEME["blue_deep"], 0.90))
                else:
                    btn.configure(bg=_darken_hex(THEME["well_hover"], 0.92), fg=THEME["ink"])
            except Exception:
                pass

        btn.bind("<Enter>", _enter, add="+")
        btn.bind("<Leave>", _leave, add="+")
        btn.bind("<ButtonPress-1>", _press, add="+")

    def _make_card(
        self,
        parent: tk.Widget,
        title: Optional[str] = None,
        right_text: Optional[str] = None,
        right_var: Optional[tk.StringVar] = None,
        right_fg: Optional[str] = None,
        pady_bottom: int = 14,
        accent_color: Optional[str] = None,
    ) -> tuple[tk.Frame, Optional[tk.Frame]]:
        """创建带漫画硬边描边与轻巧偏移阴影的纯白卡片。"""
        wrapper = tk.Frame(parent, bg=THEME["bg"])
        wrapper.pack(fill="x", padx=22, pady=(0, pady_bottom))

        shadow = tk.Frame(wrapper, bg=THEME["card_shadow"])
        shadow.place(x=3, y=3, relwidth=1.0, relheight=1.0, width=-3, height=-3)

        outer = tk.Frame(
            wrapper,
            bg=THEME["surface"],
            highlightbackground=THEME["ink"],
            highlightthickness=2,
        )
        outer.pack(fill="x", padx=(0, 3), pady=(0, 3))
        outer.lift()

        hdr_row = None
        if title:
            hdr_row = tk.Frame(outer, bg=THEME["surface"])
            hdr_row.pack(fill="x", padx=18, pady=(14, 12))
            tk.Frame(
                hdr_row,
                bg=accent_color or THEME["blue"],
                width=4,
                height=14,
            ).pack(side="left", padx=(0, 8))
            tk.Label(
                hdr_row,
                text=title,
                bg=THEME["surface"],
                fg=THEME["ink"],
                font=self._font(9, bold=True),
                anchor="w",
            ).pack(side="left")
            if right_var is not None:
                tk.Label(
                    hdr_row,
                    textvariable=right_var,
                    bg=THEME["surface"],
                    fg=right_fg or THEME["blue"],
                    font=self._font(8, bold=True),
                    anchor="e",
                ).pack(side="right")
            elif right_text is not None:
                tk.Label(
                    hdr_row,
                    text=right_text,
                    bg=THEME["surface"],
                    fg=right_fg or THEME["muted"],
                    font=self._font(8, bold=True),
                    anchor="e",
                ).pack(side="right")

        body = tk.Frame(outer, bg=THEME["surface"])
        body.pack(fill="x", padx=18, pady=(0 if title else 16, 16))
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
            x = widget.winfo_rootx() + 4
            y = widget.winfo_rooty() + widget.winfo_height() + 6
            tw = tk.Toplevel(self.root)
            tw.wm_overrideredirect(True)
            tw.wm_geometry(f"+{x}+{y}")
            tw.configure(bg=THEME["ink"])
            tk.Label(
                tw,
                text=text,
                bg=THEME["ink"],
                fg="#FFFFFF",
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
        if self._status_dot_lbl is None:
            return
        self._cancel_anim("status_dot_pulse")
        dot_color = {
            "ok": THEME["ok_dot"],
            "warn": THEME["warn_dot"],
            "err": THEME["err_dot"],
        }.get(level, THEME["muted"])
        try:
            self._status_dot_lbl.configure(fg=dot_color)
        except Exception:
            pass
        if level == "ok":
            self._start_status_dot_pulse()

    def _switch_tab(self, tab_key: str, animate: bool = True) -> None:
        if tab_key not in self._tab_frames:
            return
        self._active_tab = tab_key
        for k, frame in self._tab_frames.items():
            if k == tab_key:
                frame.pack(fill="x", expand=True)
            else:
                frame.pack_forget()
        dur = 130 if animate else 0
        for k, btn in self._tab_buttons.items():
            if k == tab_key:
                btn.configure(
                    activebackground=THEME["blue_deep"],
                    activeforeground="#FFFFFF",
                    font=self._font(9, bold=True),
                )
                self._animate_widget_colors(
                    btn,
                    bg_to=THEME["seg_active_bg"],
                    fg_to=THEME["seg_active_fg"],
                    duration_ms=dur,
                )
            else:
                btn.configure(
                    activebackground=THEME["well_hover"],
                    activeforeground=THEME["ink"],
                    font=self._font(9),
                )
                self._animate_widget_colors(
                    btn,
                    bg_to=THEME["well"],
                    fg_to=THEME["text_secondary"],
                    duration_ms=dur,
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
        cur = self.var_diegetic_mode.get()
        dur = 125 if animate else 0
        for val, btn in self._mode_buttons.items():
            if val == cur:
                btn.configure(
                    activebackground=THEME["blue_deep"],
                    activeforeground="#FFFFFF",
                    font=self._font(9, bold=True),
                )
                self._animate_widget_colors(
                    btn,
                    bg_to=THEME["seg_active_bg"],
                    fg_to=THEME["seg_active_fg"],
                    duration_ms=dur,
                )
            else:
                btn.configure(
                    activebackground=THEME["well_hover"],
                    activeforeground=THEME["ink"],
                    font=self._font(9),
                )
                self._animate_widget_colors(
                    btn,
                    bg_to=THEME["well"],
                    fg_to=THEME["text_secondary"],
                    duration_ms=dur,
                )

    def _select_skill_mode(self, mode_val: str) -> None:
        norm = "combat" if str(mode_val).strip().lower() == "combat" else "score"
        if self.var_skill_mode.get() == norm:
            return
        self.var_skill_mode.set(norm)
        self._on_skill_mode_changed()

    def _sync_skill_mode_segment_styles(self, animate: bool = True) -> None:
        cur = self.var_skill_mode.get()
        dur = 125 if animate else 0
        for val, btn in self._skill_mode_buttons.items():
            if val == cur:
                btn.configure(
                    activebackground=THEME["blue_deep"],
                    activeforeground="#FFFFFF",
                    font=self._font(9, bold=True),
                )
                self._animate_widget_colors(
                    btn,
                    bg_to=THEME["seg_active_bg"],
                    fg_to=THEME["seg_active_fg"],
                    duration_ms=dur,
                )
            else:
                btn.configure(
                    activebackground=THEME["well_hover"],
                    activeforeground=THEME["ink"],
                    font=self._font(9),
                )
                self._animate_widget_colors(
                    btn,
                    bg_to=THEME["well"],
                    fg_to=THEME["text_secondary"],
                    duration_ms=dur,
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
        # 首页策略卡右上角：仅在非全开时轻现「模块 X/7 ›」，全开保持留白
        btn_badge = getattr(self, "_btn_mods_badge", None)
        if btn_badge is not None:
            try:
                if enabled < total:
                    btn_badge.configure(text=f"模块 {enabled}/{total} ›")
                    if not btn_badge.winfo_ismapped():
                        btn_badge.pack(side="right", padx=(0, 8))
                elif btn_badge.winfo_ismapped():
                    btn_badge.pack_forget()
            except Exception:
                pass
        # 设置页「恢复全开」：仅在非全开时出现，全开隐藏
        btn_all = getattr(self, "_btn_recs_all_on", None)
        if btn_all is not None:
            try:
                if enabled < total:
                    if not btn_all.winfo_ismapped():
                        btn_all.pack(side="right")
                elif btn_all.winfo_ismapped():
                    btn_all.pack_forget()
            except Exception:
                pass

    def _sync_focus_bonus_visibility(self) -> None:
        """选「不偏科」时隐藏右侧倍率下拉框，选具体属性时自动展开。"""
        cb_bonus = getattr(self, "cb_focus_bonus", None)
        if cb_bonus is None:
            return
        sel_stat = self.var_focus_stat.get()
        stat_id = next((sid for sid, lbl in FOCUS_STAT_OPTIONS if lbl == sel_stat), None)
        try:
            if stat_id is None:
                if cb_bonus.winfo_ismapped():
                    cb_bonus.pack_forget()
                if self.cb_focus_stat is not None:
                    self.cb_focus_stat.pack_configure(padx=(0, 0))
            else:
                if self.cb_focus_stat is not None:
                    self.cb_focus_stat.pack_configure(padx=(0, 10))
                if not cb_bonus.winfo_ismapped():
                    cb_bonus.pack(side="right")
        except Exception:
            pass

    def _on_enable_all_recs(self) -> None:
        for var in self.var_recs.values():
            var.set(True)
        self._on_recs_changed()

    def _build_ui(self) -> None:
        # ── 0. 顶部校园运动番双色装饰条（炽橙 + 冠军金 + 运动宝蓝，切页平滑滑移） ──
        accent_bar = tk.Frame(self.root, bg=THEME["blue"], height=4)
        accent_bar.pack(fill="x")
        accent_bar.pack_propagate(False)
        self._accent_bar = accent_bar
        self._accent_orange_bar = tk.Frame(accent_bar, bg=THEME["primary"], width=124, height=4)
        self._accent_orange_bar.place(x=0, y=0, width=124, height=4)
        self._accent_gold_bar = tk.Frame(accent_bar, bg=THEME["gold"], width=28, height=4)
        self._accent_gold_bar.place(x=124, y=0, width=28, height=4)
        accent_bar.bind("<Configure>", lambda _e: self._animate_accent_bar(self._active_tab, animate=False))

        # ── 1. 顶栏（白底柔边 + 可点击轮换 Q 版看板娘 + 品牌与版本号 + 双页签胶囊） ──
        header_shell = tk.Frame(self.root, bg=THEME["surface"])
        header_shell.pack(fill="x")
        self._header_shell = header_shell
        top = tk.Frame(header_shell, bg=THEME["surface"])
        top.pack(fill="x", padx=22, pady=(12, 12))
        tk.Frame(header_shell, bg=THEME["divider"], height=1).pack(fill="x")

        brand_left = tk.Frame(top, bg=THEME["surface"])
        brand_left.pack(side="left")

        # 可点击轮换 Q 版看板娘贴纸（缺 Pillow 或缺图时静默降级不崩溃）
        if self._mascot_items:
            first_img = render_mascot_sticker_image(
                self._current_mascot()["path"], size=40, hover=False, bg_hex=THEME["surface"]
            )
            if first_img is not None:
                try:
                    photo_norm = _pil_to_tk_photo(first_img)
                    if photo_norm is None:
                        raise RuntimeError("PhotoImage unavailable")
                    self._mascot_photo_normal = photo_norm
                    hov_img = render_mascot_sticker_image(
                        self._current_mascot()["path"], size=40, hover=True, bg_hex=THEME["surface"]
                    )
                    self._mascot_photo_hover = _pil_to_tk_photo(hov_img) or self._mascot_photo_normal
                    mascot_lbl = tk.Label(
                        brand_left,
                        image=self._mascot_photo_normal,
                        bg=THEME["surface"],
                        bd=0,
                        highlightthickness=0,
                        cursor="hand2",
                    )
                    mascot_lbl.pack(side="left", padx=(0, 10))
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
                except Exception:
                    self._mascot_btn = None

        brand_row = tk.Frame(brand_left, bg=THEME["surface"])
        brand_row.pack(side="left")
        tk.Label(
            brand_row,
            text="HoopCoach",
            bg=THEME["surface"],
            fg=THEME["ink"],
            font=self._font(12, bold=True),
            anchor="w",
        ).pack(side="left")
        tk.Label(
            brand_row,
            text=str(self._app_meta.get("version") or "v0.10.2"),
            bg=THEME["surface"],
            fg=THEME["muted"],
            font=self._font(8),
            padx=6,
        ).pack(side="left", pady=(3, 0))

        if self._mascot_items:
            cur_m = self._current_mascot()
            self.var_mascot_name.set(f"★ {cur_m['name']}")

        # 右侧分段导航胶囊：实时护航 | 偏好与工具
        tab_track = tk.Frame(
            top,
            bg=THEME["well"],
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            padx=3,
            pady=3,
        )
        tab_track.pack(side="right")
        for tab_key, tab_label in (("home", "实时护航"), ("settings", "偏好与工具")):
            tb = tk.Button(
                tab_track,
                text=tab_label,
                command=lambda k=tab_key: self._switch_tab(k),
                bg=THEME["well"],
                fg=THEME["text_secondary"],
                relief="flat",
                bd=0,
                highlightthickness=0,
                font=self._font(9),
                padx=11,
                pady=4,
                cursor="hand2",
            )
            tb.pack(side="left")
            self._tab_buttons[tab_key] = tb
            self._bind_segment_button_feel(tb, lambda k=tab_key: self._active_tab == k)

        # ── 1.5 运行期异常非侵入式莓红告警横幅（默认隐藏，捕获异常时亮出，绝不抢游戏焦点） ──
        self._error_banner_host = tk.Frame(self.root, bg=THEME["bg"])
        self._error_banner_host.pack(fill="x", padx=20, pady=(0, 0))
        self._error_banner_frame = tk.Frame(
            self._error_banner_host,
            bg="#FFF0F3",
            highlightbackground="#E11D48",
            highlightthickness=1,
            padx=10,
            pady=6,
        )
        lbl_err_b = tk.Label(
            self._error_banner_frame,
            textvariable=self.var_error_banner,
            bg="#FFF0F3",
            fg="#9F1239",
            font=self._font(8, bold=True),
            anchor="w",
            justify="left",
            wraplength=250,
        )
        lbl_err_b.pack(side="left", fill="x", expand=True)
        err_btns = tk.Frame(self._error_banner_frame, bg="#FFF0F3")
        err_btns.pack(side="right", padx=(6, 0))
        tk.Button(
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
            padx=8,
            pady=2,
            cursor="hand2",
        ).pack(side="left", padx=(0, 4))
        tk.Button(
            err_btns,
            text="忽略",
            command=self._on_dismiss_error_banner,
            bg="#FFFFFF",
            fg="#9F1239",
            activebackground="#FFE4E9",
            relief="flat",
            bd=0,
            highlightbackground="#FDA4AF",
            highlightthickness=1,
            font=self._font(8),
            padx=6,
            pady=2,
            cursor="hand2",
        ).pack(side="left", padx=(0, 4))
        tk.Button(
            err_btns,
            text="本次不再提示",
            command=self._on_mute_runtime_error_prompts,
            bg="#FFF0F3",
            fg="#9F1239",
            activebackground="#FFE4E9",
            relief="flat",
            bd=0,
            font=self._font(8),
            padx=4,
            pady=2,
            cursor="hand2",
        ).pack(side="left")

        # ── 2. 底部固定栏（轻柔实时建议条 + 极简工具入口） ──
        bottom_wrap = tk.Frame(self.root, bg=THEME["bg"])
        bottom_wrap.pack(fill="x", side="bottom", padx=22, pady=(4, 14))
        self._bottom_wrap = bottom_wrap

        preview_pill = tk.Frame(
            bottom_wrap,
            bg=THEME["well"],
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
        )
        preview_pill.pack(fill="x")
        tk.Frame(preview_pill, bg=THEME["primary"], width=3).pack(side="left", fill="y")
        lbl_preview = tk.Label(
            preview_pill,
            textvariable=self.var_live_preview,
            bg=THEME["well"],
            fg=THEME["text_secondary"],
            font=self._font(8, bold=True),
            anchor="w",
            padx=11,
            pady=8,
            wraplength=440,
            justify="left",
        )
        lbl_preview.pack(side="left", fill="x", expand=True)
        self._wrap_labels.append((lbl_preview, 88))

        util_row = tk.Frame(bottom_wrap, bg=THEME["bg"])
        util_row.pack(fill="x", pady=(8, 0))
        self._util_row = util_row
        # 底部更新按钮平时隐藏（设置页已有「检查更新」），仅检测到新版本时亮金弹出
        self.btn_update = tk.Button(
            util_row,
            text="检查更新",
            command=self._on_click_update,
            bg=THEME["bg"],
            fg=THEME["text_secondary"],
            activebackground=THEME["well"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=self._font(8, bold=True),
            padx=8,
            pady=2,
            cursor="hand2",
        )
        self.btn_update.bind(
            "<Enter>",
            lambda _e: self.btn_update.configure(
                bg=THEME["warn_hover"] if self._update_highlighted else THEME["well"]
            )
            if str(self.btn_update.cget("state")) != "disabled"
            else None,
            add="+",
        )
        self.btn_update.bind(
            "<Leave>",
            lambda _e: self.btn_update.configure(
                bg=THEME["warn_bg"] if self._update_highlighted else THEME["bg"]
            ),
            add="+",
        )

        btn_fb_link = tk.Button(
            util_row,
            text="反馈",
            command=self._on_open_feedback,
            bg=THEME["bg"],
            fg=THEME["muted"],
            activebackground=THEME["well"],
            activeforeground=THEME["blue"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=self._font(8),
            padx=6,
            pady=2,
            cursor="hand2",
        )
        btn_fb_link.pack(side="right")
        self._bind_hover(btn_fb_link, THEME["bg"], THEME["well"])

        btn_legend = tk.Button(
            util_row,
            text="上手指南",
            command=self._on_open_quickstart_legend,
            bg=THEME["bg"],
            fg=THEME["muted"],
            activebackground=THEME["well"],
            activeforeground=THEME["blue"],
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=self._font(8),
            padx=6,
            pady=2,
            cursor="hand2",
        )
        btn_legend.pack(side="right", padx=(0, 6))
        self._bind_hover(btn_legend, THEME["bg"], THEME["well"])

        if self._preview_mode:
            btn_demo = tk.Button(
                util_row,
                text="切演示态",
                command=self._on_cycle_preview_demo,
                bg=THEME["gold_soft"],
                fg=THEME["gold_fg"],
                activebackground=THEME["gold"],
                activeforeground=THEME["ink"],
                relief="flat",
                bd=0,
                highlightbackground=THEME["border_soft"],
                highlightthickness=1,
                font=self._font(8, bold=True),
                padx=8,
                pady=1,
                cursor="hand2",
            )
            btn_demo.pack(side="left")
            self._bind_hover(btn_demo, THEME["gold_soft"], THEME["gold"])
            self._btn_preview_demo = btn_demo

        # ── 3. 中间自适应内容区（大屏零滚动条，高 DPI 小屏自动显现亮色细滚动条） ──
        scroll_wrap = tk.Frame(self.root, bg=THEME["bg"])
        scroll_wrap.pack(fill="both", expand=True, pady=(14, 0))
        self._scroll_wrap = scroll_wrap
        self._scroll_canvas = tk.Canvas(
            scroll_wrap,
            bg=THEME["bg"],
            highlightthickness=0,
            bd=0,
        )
        self._scroll_bar = ttk.Scrollbar(
            scroll_wrap,
            orient="vertical",
            command=self._scroll_canvas.yview,
            style="Anime.Vertical.TScrollbar",
        )
        self._scroll_canvas.configure(yscrollcommand=self._scroll_bar.set)
        self._scroll_canvas.pack(side="left", fill="both", expand=True)

        self._cards_host = tk.Frame(self._scroll_canvas, bg=THEME["bg"])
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
        tab_home = tk.Frame(self._cards_host, bg=THEME["bg"])
        tab_settings = tk.Frame(self._cards_host, bg=THEME["bg"])
        self._tab_frames = {"home": tab_home, "settings": tab_settings}

        self._build_home_tab(tab_home)
        self._build_settings_tab(tab_settings)
        self._switch_tab("home", animate=False)
        self.root.after(40, self._sync_scroll_layout)

    def _build_home_tab(self, parent: tk.Frame) -> None:
        # ── 卡片 1：连接状态 + 实时悬浮窗主控 ──
        c1, _ = self._make_card(parent, title=None, pady_bottom=14)

        conn_row = tk.Frame(c1, bg=THEME["surface"])
        conn_row.pack(fill="x")
        self._status_dot_lbl = tk.Label(
            conn_row,
            text="●",
            bg=THEME["surface"],
            fg=THEME["warn_dot"],
            font=self._font(10),
        )
        self._status_dot_lbl.pack(side="left", padx=(0, 8))
        lbl_status = tk.Label(
            conn_row,
            textvariable=self.var_status_badge,
            bg=THEME["surface"],
            fg=THEME["ink"],
            font=self._font(10, bold=True),
            anchor="w",
            justify="left",
        )
        lbl_status.pack(side="left", fill="x", expand=True)
        lbl_status.bind("<Enter>", lambda _e, w=lbl_status: self._schedule_conn_tooltip(w))
        lbl_status.bind("<Leave>", self._cancel_conn_tooltip)
        btn_dir_quick = tk.Button(
            conn_row,
            text="切换目录",
            command=self._on_choose_game_dir,
            bg=THEME["secondary_btn"],
            fg=THEME["ink"],
            activebackground=THEME["secondary_btn_hover"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(8, bold=True),
            padx=11,
            pady=4,
            cursor="hand2",
        )
        btn_dir_quick.pack(side="right", padx=(8, 0))
        self._bind_hover(btn_dir_quick, THEME["secondary_btn"], THEME["secondary_btn_hover"])

        # 柔和分隔线
        tk.Frame(c1, bg=THEME["divider"], height=1).pack(fill="x", pady=13)

        # HUD 主开关 + 样式胶囊切换
        hud_row = tk.Frame(c1, bg=THEME["surface"])
        hud_row.pack(fill="x")

        self.btn_toggle_hud = tk.Button(
            hud_row,
            text="● 悬浮窗已开启",
            command=self._on_toggle_hud,
            bg=THEME["hud_on_bg"],
            fg="#FFFFFF",
            activebackground=THEME["hud_on_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=self._font(9, bold=True),
            padx=14,
            pady=8,
            cursor="hand2",
        )
        self.btn_toggle_hud.pack(side="left", fill="x", expand=True, padx=(0, 12))
        self.btn_toggle_hud.bind(
            "<Enter>",
            lambda _e: self._animate_widget_colors(
                self.btn_toggle_hud,
                bg_to=THEME["hud_on_hover"] if self.var_hud_enabled.get() else THEME["hud_off_hover"],
                duration_ms=110,
            ),
            add="+",
        )
        self.btn_toggle_hud.bind(
            "<Leave>",
            lambda _e: self._animate_widget_colors(
                self.btn_toggle_hud,
                bg_to=THEME["hud_on_bg"] if self.var_hud_enabled.get() else THEME["hud_off_bg"],
                duration_ms=130,
            ),
            add="+",
        )
        self.btn_toggle_hud.bind(
            "<ButtonPress-1>",
            lambda _e: (
                self._cancel_anim(f"col:{id(self.btn_toggle_hud)}"),
                self.btn_toggle_hud.configure(
                    bg=_darken_hex(THEME["hud_on_hover"] if self.var_hud_enabled.get() else THEME["hud_off_hover"], 0.90)
                ),
            ),
            add="+",
        )

        mode_track = tk.Frame(
            hud_row,
            bg=THEME["well"],
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            padx=3,
            pady=3,
        )
        mode_track.pack(side="right")
        for val, lbl in (("diegetic", "贴身角标"), ("compact", "紧凑浮窗")):
            mb = tk.Button(
                mode_track,
                text=lbl,
                command=lambda v=val: self._select_diegetic_mode(v),
                bg=THEME["well"],
                fg=THEME["text_secondary"],
                relief="flat",
                bd=0,
                highlightthickness=0,
                font=self._font(9),
                padx=11,
                pady=5,
                cursor="hand2",
            )
            mb.pack(side="left")
            self._mode_buttons[val] = mb
            self._bind_segment_button_feel(mb, lambda v=val: self.var_diegetic_mode.get() == v)

        # ── 卡片 2：育成策略与偏科（实时热生效，平时留白） ──
        c2, c2_hdr = self._make_card(
            parent,
            title="育成策略",
            right_text="",
            right_fg=THEME["ok_fg"],
            pady_bottom=14,
            accent_color=THEME["blue"],
        )
        if c2_hdr is not None:
            for ch in c2_hdr.winfo_children():
                if isinstance(ch, tk.Label) and str(ch.cget("anchor")) == "e":
                    self._strategy_status_lbl = ch
                    break
            btn_mods_badge = tk.Button(
                c2_hdr,
                text="",
                command=lambda: self._switch_tab("settings"),
                bg=THEME["surface"],
                fg=THEME["muted"],
                activebackground=THEME["well"],
                activeforeground=THEME["blue"],
                relief="flat",
                bd=0,
                highlightthickness=0,
                font=self._font(8),
                padx=6,
                pady=1,
                cursor="hand2",
            )
            self._bind_hover(btn_mods_badge, THEME["surface"], THEME["well"])
            self._btn_mods_badge = btn_mods_badge

        row_strat = tk.Frame(c2, bg=THEME["surface"])
        row_strat.pack(fill="x", pady=(0, 12))
        tk.Label(
            row_strat,
            text="育成流派",
            bg=THEME["surface"],
            fg=THEME["text_secondary"],
            font=self._font(9, bold=True),
            width=9,
            anchor="w",
        ).pack(side="left")
        cb_strat = ttk.Combobox(
            row_strat,
            textvariable=self.var_strategy,
            values=[lbl for _, lbl in STRATEGY_OPTIONS],
            state="readonly",
            style="Anime.TCombobox",
        )
        cb_strat.pack(side="left", fill="x", expand=True)
        cb_strat.bind("<<ComboboxSelected>>", self._on_strategy_changed)
        self._guard_combobox_wheel(cb_strat)
        self.cb_strategy = cb_strat

        # 非训练流实验性提示条（选中商店流 / 扭蛋流 / 小游戏流时原地展开，不弹阻塞窗）
        self._strategy_warn_frame = tk.Frame(
            c2,
            bg=THEME["gold_soft"],
            highlightbackground=THEME["gold"],
            highlightthickness=1,
            padx=10,
            pady=8,
        )
        self._lbl_strategy_warn = tk.Label(
            self._strategy_warn_frame,
            text="",
            bg=THEME["gold_soft"],
            fg=THEME["gold_fg"],
            font=self._font(8),
            justify="left",
            anchor="w",
            wraplength=390,
        )
        self._lbl_strategy_warn.pack(fill="x")
        warn_btn_row = tk.Frame(self._strategy_warn_frame, bg=THEME["gold_soft"])
        warn_btn_row.pack(fill="x", pady=(6, 0))
        btn_strat_fb = tk.Button(
            warn_btn_row,
            text="提建议 / 反馈实测",
            command=self._on_open_strategy_feedback,
            bg=THEME["surface"],
            fg=THEME["blue_deep"],
            activebackground=THEME["feedback_hover"],
            activeforeground=THEME["blue_deep"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(8, bold=True),
            padx=9,
            pady=3,
            cursor="hand2",
        )
        btn_strat_fb.pack(side="left")
        self._bind_hover(btn_strat_fb, THEME["surface"], THEME["feedback_bg"])
        btn_strat_reset = tk.Button(
            warn_btn_row,
            text="↩ 切回训练流",
            command=self._on_reset_to_training_flow,
            bg=THEME["gold_soft"],
            fg=THEME["gold_fg"],
            activebackground=THEME["warn_bg"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["gold"],
            highlightthickness=1,
            font=self._font(8),
            padx=9,
            pady=3,
            cursor="hand2",
        )
        btn_strat_reset.pack(side="left", padx=(8, 0))
        self._bind_hover(btn_strat_reset, THEME["gold_soft"], "#FFEBB8")

        row_focus = tk.Frame(c2, bg=THEME["surface"])
        row_focus.pack(fill="x", pady=(0, 12))
        self._row_focus = row_focus
        self._refresh_strategy_warning()
        tk.Label(
            row_focus,
            text="偏科引导",
            bg=THEME["surface"],
            fg=THEME["text_secondary"],
            font=self._font(9, bold=True),
            width=9,
            anchor="w",
        ).pack(side="left")
        cb_fstat = ttk.Combobox(
            row_focus,
            textvariable=self.var_focus_stat,
            values=[lbl for _, lbl in FOCUS_STAT_OPTIONS],
            state="readonly",
            width=16,
            style="Anime.TCombobox",
        )
        cb_fstat.pack(side="left", fill="x", expand=True)
        cb_fstat.bind("<<ComboboxSelected>>", self._on_focus_changed)
        self._guard_combobox_wheel(cb_fstat)
        self.cb_focus_stat = cb_fstat

        cb_fbonus = ttk.Combobox(
            row_focus,
            textvariable=self.var_focus_bonus,
            values=[lbl for _, lbl in FOCUS_BONUS_OPTIONS],
            state="readonly",
            width=11,
            style="Anime.TCombobox",
        )
        cb_fbonus.bind("<<ComboboxSelected>>", self._on_focus_changed)
        self._guard_combobox_wheel(cb_fbonus)
        self.cb_focus_bonus = cb_fbonus

        # 选技模式两段胶囊切换（评分优先 / 实战优先，实时落盘并热刷新 HUD）
        row_skill_mode = tk.Frame(c2, bg=THEME["surface"])
        row_skill_mode.pack(fill="x")
        tk.Label(
            row_skill_mode,
            text="选技模式",
            bg=THEME["surface"],
            fg=THEME["text_secondary"],
            font=self._font(9, bold=True),
            width=9,
            anchor="w",
        ).pack(side="left")
        sm_track = tk.Frame(
            row_skill_mode,
            bg=THEME["well"],
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            padx=3,
            pady=3,
        )
        sm_track.pack(side="left")
        for val, lbl in (("score", "🏆 评分优先"), ("combat", "⚔️ 实战优先")):
            smb = tk.Button(
                sm_track,
                text=lbl,
                command=lambda v=val: self._select_skill_mode(v),
                bg=THEME["well"],
                fg=THEME["text_secondary"],
                relief="flat",
                bd=0,
                highlightthickness=0,
                font=self._font(9),
                padx=12,
                pady=4,
                cursor="hand2",
            )
            smb.pack(side="left")
            self._skill_mode_buttons[val] = smb
            self._bind_segment_button_feel(smb, lambda v=val: self.var_skill_mode.get() == v)

        # ── 卡片 3：战绩与配装 ──
        c3, _ = self._make_card(
            parent,
            title="战绩与配装",
            right_var=self.var_scan_status,
            right_fg=THEME["blue"],
            pady_bottom=6,
            accent_color=THEME["primary"],
        )
        tool_row = tk.Frame(c3, bg=THEME["surface"])
        tool_row.pack(fill="x")
        btn_dash = tk.Button(
            tool_row,
            text="打开作战室",
            command=self._on_open_dashboard,
            bg=THEME["primary"],
            fg="#FFFFFF",
            activebackground=THEME["primary_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            bd=0,
            highlightthickness=0,
            font=self._font(9, bold=True),
            padx=16,
            pady=9,
            cursor="hand2",
        )
        btn_dash.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self._bind_hover(btn_dash, THEME["primary"], THEME["primary_hover"])
        self.btn_open_dashboard = btn_dash

        self.btn_scan_runs = tk.Button(
            tool_row,
            text="扫描战绩",
            command=self._on_scan_runs,
            bg=THEME["secondary_btn"],
            fg=THEME["ink"],
            activebackground=THEME["secondary_btn_hover"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(9, bold=True),
            padx=16,
            pady=8,
            cursor="hand2",
        )
        self.btn_scan_runs.pack(side="right")
        self._bind_hover(self.btn_scan_runs, THEME["secondary_btn"], THEME["secondary_btn_hover"])

        scan_row = tk.Frame(c3, bg=THEME["surface"])
        scan_row.pack(fill="x", pady=(10, 0))
        self.btn_note_live_scan = tk.Button(
            scan_row,
            text="📷 跟拍笔记",
            command=self._on_toggle_note_live_scan,
            bg=THEME["secondary_btn"],
            fg=THEME["ink"],
            activebackground=THEME["secondary_btn_hover"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(9, bold=True),
            padx=12,
            pady=7,
            cursor="hand2",
        )
        self.btn_note_live_scan.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self._bind_hover(self.btn_note_live_scan, THEME["secondary_btn"], THEME["secondary_btn_hover"])

        self.btn_equip_live_scan = tk.Button(
            scan_row,
            text="📷 跟拍器材",
            command=self._on_toggle_equip_live_scan,
            bg=THEME["secondary_btn"],
            fg=THEME["ink"],
            activebackground=THEME["secondary_btn_hover"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(9, bold=True),
            padx=12,
            pady=7,
            cursor="hand2",
        )
        self.btn_equip_live_scan.pack(side="right", fill="x", expand=True)
        self._bind_hover(self.btn_equip_live_scan, THEME["secondary_btn"], THEME["secondary_btn_hover"])

    def _build_settings_tab(self, parent: tk.Frame) -> None:
        # ── 卡片 1：HUD 推荐模块 ──
        s1, s1_hdr = self._make_card(
            parent,
            title="HUD 推荐模块",
            pady_bottom=14,
            accent_color=THEME["blue"],
        )
        if s1_hdr is not None:
            btn_all_on = tk.Button(
                s1_hdr,
                text="恢复全开",
                command=self._on_enable_all_recs,
                bg=THEME["surface"],
                fg=THEME["blue"],
                activebackground=THEME["well"],
                activeforeground=THEME["blue_deep"],
                relief="flat",
                bd=0,
                highlightthickness=0,
                font=self._font(8, bold=True),
                padx=6,
                pady=1,
                cursor="hand2",
            )
            self._bind_hover(btn_all_on, THEME["surface"], THEME["well"])
            self._btn_recs_all_on = btn_all_on

        chk_grid = tk.Frame(s1, bg=THEME["surface"])
        chk_grid.pack(fill="x")
        chk_grid.columnconfigure(0, weight=1)
        chk_grid.columnconfigure(1, weight=1)
        for idx, (key, label, _desc, _aliases) in enumerate(lc.HUD_RECOMMENDATION_SPECS):
            r, c = divmod(idx, 2)
            cb = tk.Checkbutton(
                chk_grid,
                text=f" {label}",
                variable=self.var_recs[key],
                command=self._on_recs_changed,
                bg=THEME["surface"],
                fg=THEME["ink"],
                selectcolor=THEME["well"],
                activebackground=THEME["surface_hover"],
                activeforeground=THEME["blue"],
                bd=0,
                highlightthickness=0,
                font=self._font(9),
                anchor="w",
                cursor="hand2",
            )
            cb.grid(row=r, column=c, sticky="w", padx=(0, 14), pady=5)

        # ── 卡片 2：窗口与目录 ──
        s2, s2_hdr = self._make_card(
            parent,
            title="窗口与目录",
            pady_bottom=14,
            accent_color=THEME["ok_dot"],
        )
        if s2_hdr is not None:
            btn_reset = tk.Button(
                s2_hdr,
                text="复位浮窗位置",
                command=self._on_reset_hud_pos,
                bg=THEME["surface"],
                fg=THEME["blue"],
                activebackground=THEME["well"],
                activeforeground=THEME["blue_deep"],
                relief="flat",
                bd=0,
                highlightthickness=0,
                font=self._font(8, bold=True),
                padx=6,
                pady=1,
                cursor="hand2",
            )
            btn_reset.pack(side="right")
            self._bind_hover(btn_reset, THEME["surface"], THEME["well"])

        tk.Checkbutton(
            s2,
            text=" 仅游戏在前台时显示",
            variable=self.var_follow_focus,
            command=self._on_toggle_follow_focus,
            bg=THEME["surface"],
            fg=THEME["ink"],
            selectcolor=THEME["well"],
            activebackground=THEME["surface_hover"],
            activeforeground=THEME["blue"],
            bd=0,
            highlightthickness=0,
            font=self._font(9),
            anchor="w",
            cursor="hand2",
        ).pack(fill="x", pady=(0, 6))

        tk.Checkbutton(
            s2,
            text=" 关闭时最小化到托盘",
            variable=self.var_minimize_to_tray,
            command=self._on_toggle_minimize_to_tray,
            bg=THEME["surface"],
            fg=THEME["ink"],
            selectcolor=THEME["well"],
            activebackground=THEME["surface_hover"],
            activeforeground=THEME["blue"],
            bd=0,
            highlightthickness=0,
            font=self._font(9),
            anchor="w",
            cursor="hand2",
        ).pack(fill="x", pady=(0, 12))

        dir_row = tk.Frame(s2, bg=THEME["surface"])
        dir_row.pack(fill="x")
        lbl_dir = tk.Label(
            dir_row,
            textvariable=self.var_dir_display,
            bg=THEME["well"],
            fg=THEME["text_secondary"],
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(8),
            width=32,
            anchor="w",
            padx=10,
            pady=6,
        )
        lbl_dir.pack(side="left", fill="x", expand=True, padx=(0, 10))
        btn_choose_dir = tk.Button(
            dir_row,
            text="选择目录",
            command=self._on_choose_game_dir,
            bg=THEME["secondary_btn"],
            fg=THEME["ink"],
            activebackground=THEME["secondary_btn_hover"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(8, bold=True),
            padx=12,
            pady=5,
            cursor="hand2",
        )
        btn_choose_dir.pack(side="right")
        self._bind_hover(btn_choose_dir, THEME["secondary_btn"], THEME["secondary_btn_hover"])

        # ── 卡片 3：更新与反馈 ──
        s3, _ = self._make_card(
            parent,
            title="更新与反馈",
            pady_bottom=6,
            accent_color=THEME["gold"],
        )
        upd_chk_grid = tk.Frame(s3, bg=THEME["surface"])
        upd_chk_grid.pack(fill="x", pady=(0, 12))
        upd_chk_grid.columnconfigure(0, weight=1)
        upd_chk_grid.columnconfigure(1, weight=1)
        tk.Checkbutton(
            upd_chk_grid,
            text=" 启动时自动检查更新",
            variable=self.var_auto_check_updates,
            command=self._on_toggle_auto_check_updates,
            bg=THEME["surface"],
            fg=THEME["ink"],
            selectcolor=THEME["well"],
            activebackground=THEME["surface_hover"],
            activeforeground=THEME["blue"],
            bd=0,
            highlightthickness=0,
            font=self._font(9),
            anchor="w",
            cursor="hand2",
        ).grid(row=0, column=0, sticky="w", padx=(0, 12))

        tk.Checkbutton(
            upd_chk_grid,
            text=" 更新后显示更新日志",
            variable=self.var_show_changelog_after_update,
            command=self._on_toggle_show_changelog_after_update,
            bg=THEME["surface"],
            fg=THEME["ink"],
            selectcolor=THEME["well"],
            activebackground=THEME["surface_hover"],
            activeforeground=THEME["blue"],
            bd=0,
            highlightthickness=0,
            font=self._font(9),
            anchor="w",
            cursor="hand2",
        ).grid(row=0, column=1, sticky="w")

        action_row = tk.Frame(s3, bg=THEME["surface"])
        action_row.pack(fill="x")
        action_row.columnconfigure(0, weight=1, uniform="s3btn")
        action_row.columnconfigure(1, weight=1, uniform="s3btn")
        action_row.columnconfigure(2, weight=1, uniform="s3btn")
        self._btn_update_settings = tk.Button(
            action_row,
            text="检查更新",
            command=self._on_click_update,
            bg=THEME["secondary_btn"],
            fg=THEME["ink"],
            activebackground=THEME["secondary_btn_hover"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(9, bold=True),
            padx=10,
            pady=7,
            cursor="hand2",
        )
        self._btn_update_settings.grid(row=0, column=0, sticky="ew", padx=(0, 8))
        self._btn_update_settings.bind(
            "<Enter>",
            lambda _e: self._btn_update_settings.configure(
                bg=THEME["warn_hover"] if self._update_highlighted else THEME["secondary_btn_hover"]
            )
            if self._btn_update_settings is not None
            and str(self._btn_update_settings.cget("state")) != "disabled"
            else None,
            add="+",
        )
        self._btn_update_settings.bind(
            "<Leave>",
            lambda _e: self._btn_update_settings.configure(
                bg=THEME["warn_bg"] if self._update_highlighted else THEME["secondary_btn"]
            )
            if self._btn_update_settings is not None
            else None,
            add="+",
        )

        btn_changelog = tk.Button(
            action_row,
            text="更新日志",
            command=lambda: self._on_open_changelog(is_post_update=False),
            bg=THEME["secondary_btn"],
            fg=THEME["ink"],
            activebackground=THEME["secondary_btn_hover"],
            activeforeground=THEME["ink"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(9, bold=True),
            padx=10,
            pady=7,
            cursor="hand2",
        )
        btn_changelog.grid(row=0, column=1, sticky="ew", padx=(0, 8))
        self._bind_hover(btn_changelog, THEME["secondary_btn"], THEME["secondary_btn_hover"])

        btn_feedback = tk.Button(
            action_row,
            text="反馈问题",
            command=self._on_open_feedback,
            bg=THEME["feedback_bg"],
            fg=THEME["feedback_fg"],
            activebackground=THEME["feedback_hover"],
            activeforeground=THEME["blue_deep"],
            relief="flat",
            bd=0,
            highlightbackground=THEME["border_soft"],
            highlightthickness=1,
            font=self._font(9, bold=True),
            padx=10,
            pady=7,
            cursor="hand2",
        )
        btn_feedback.grid(row=0, column=2, sticky="ew")
        self._bind_hover(btn_feedback, THEME["feedback_bg"], THEME["feedback_hover"])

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
        if enabled:
            self.btn_toggle_hud.configure(
                text="● 悬浮窗已开启",
                activebackground=THEME["hud_on_hover"],
            )
            self._animate_widget_colors(self.btn_toggle_hud, bg_to=THEME["hud_on_bg"], duration_ms=160)
        else:
            self.btn_toggle_hud.configure(
                text="○ 悬浮窗已暂停",
                activebackground=THEME["hud_off_hover"],
            )
            self._animate_widget_colors(self.btn_toggle_hud, bg_to=THEME["hud_off_bg"], duration_ms=160)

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

    def _get_feedback_context(self) -> dict:
        ctx = self.hud.get_diagnostic_context() if hasattr(self.hud, "get_diagnostic_context") else {}
        fc = self.hud_cfg.get("focus") or {}
        st = self.mirror.state if self.mirror else None
        extra_snap = {
            "last_train_cmds_count": len(self.mirror.last_train_cmds) if self.mirror else 0,
            "strategy": self.strategy_name,
        }
        game_rect = None
        try:
            grect = getattr(self.hud, "_last_game_rect", None)
            if grect and len(grect) == 4:
                game_rect = tuple(int(v) for v in grect)
        except Exception:
            game_rect = None
        ctx.update({
            "strategy": self.strategy_name,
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
            issue_reporter.open_feedback_dialog(self.root, get_context_fn=self._get_feedback_context)
        except Exception as e:
            messagebox.showerror("打开反馈窗口失败", str(e), parent=self.root)

    def _on_toggle_auto_check_updates(self) -> None:
        self.hud_cfg["auto_check_updates"] = bool(self.var_auto_check_updates.get())
        self._save_hud_cfg()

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
            theme=THEME,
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
        self._update_highlighted = bool(highlight)
        if highlight:
            self.btn_update.configure(
                state=state,
                text=footer_text,
                bg=THEME["warn_bg"],
                fg=THEME["warn_fg"],
                activebackground=THEME["warn_hover"],
                activeforeground=THEME["ink"],
                highlightbackground=THEME["ink"],
                highlightthickness=1,
                padx=8,
            )
            if not self.btn_update.winfo_ismapped():
                btn_demo = getattr(self, "_btn_preview_demo", None)
                if btn_demo is not None and btn_demo.winfo_ismapped():
                    self.btn_update.pack(side="left", before=btn_demo, padx=(0, 6))
                else:
                    self.btn_update.pack(side="left")
            if self._btn_update_settings is not None:
                self._btn_update_settings.configure(
                    state=state,
                    text=settings_text,
                    bg=THEME["warn_bg"],
                    fg=THEME["warn_fg"],
                    activebackground=THEME["warn_hover"],
                    activeforeground=THEME["ink"],
                    highlightbackground=THEME["ink"],
                )
        else:
            fg_foot = THEME["ok_fg"] if up_to_date else THEME["text_secondary"]
            fg_set = THEME["ok_fg"] if up_to_date else THEME["ink"]
            self.btn_update.configure(
                state=state,
                text=footer_text,
                bg=THEME["bg"],
                fg=fg_foot,
                activebackground=THEME["well"],
                activeforeground=THEME["ink"],
                highlightthickness=0,
                padx=6,
            )
            if self.btn_update.winfo_ismapped():
                self.btn_update.pack_forget()
            if self._btn_update_settings is not None:
                self._btn_update_settings.configure(
                    state=state,
                    text=settings_text,
                    bg=THEME["secondary_btn"],
                    fg=fg_set,
                    activebackground=THEME["secondary_btn_hover"],
                    activeforeground=THEME["ink"],
                    highlightbackground=THEME["border_soft"],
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

        def _worker() -> None:
            res = updater.check_for_updates(meta=self._app_meta)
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
        if res.has_update:
            sz = updater.format_bytes(res.total_download_bytes)
            self._sync_update_buttons(
                state="normal",
                footer_text=f"▲ 发现新版 {res.latest_version}（{sz}）",
                settings_text=f"▲ 升级至 {res.latest_version}",
                highlight=True,
            )
            self.var_scan_status.set(f"新版 {res.latest_version} 可更新")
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
        for key, lbl in STRATEGY_OPTIONS:
            if lbl == sel:
                self.strategy_name = key
                break
        try:
            self.strategy = lc.load_strategy(self.strategy_name)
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
        self._refresh_strategy_warning()
        self._flash_strategy_saved("✓ 流派已切换")
        self._render_current_state(force=True)

    def _refresh_strategy_warning(self) -> None:
        """非训练流时在流派行下方展示柔和暖黄实验提醒与反馈入口；切回训练流时自动收起。"""
        frame = getattr(self, "_strategy_warn_frame", None)
        lbl = getattr(self, "_lbl_strategy_warn", None)
        if frame is None or lbl is None:
            return
        meta = lc.get_strategy_meta(self.strategy_name)
        if meta.get("experimental"):
            short_lbl = meta.get("short_label", "该流派")
            lbl.configure(
                text=(
                    f"▲ 实验版流派提醒：「{short_lbl}」仍处于持续校准阶段，数值与节奏可能不如「训练流」稳定，"
                    f"欢迎抢先试用体验！如果你主玩该流派或发现估价偏差，"
                    f"随时通过反馈入口 / GitHub Issue 分享思路或对局日志，一起把算法打磨得更准！"
                )
            )
            if not frame.winfo_manager():
                row_focus = getattr(self, "_row_focus", None)
                if row_focus is not None:
                    frame.pack(fill="x", pady=(0, 12), before=row_focus)
                else:
                    frame.pack(fill="x", pady=(0, 12))
        else:
            if frame.winfo_manager():
                frame.pack_forget()

    def _on_reset_to_training_flow(self) -> None:
        train_lbl = next((lbl for k, lbl in STRATEGY_OPTIONS if k == "training_flow"), STRATEGY_OPTIONS[0][1])
        self.var_strategy.set(train_lbl)
        self._on_strategy_changed()

    def _on_open_strategy_feedback(self) -> None:
        meta = lc.get_strategy_meta(self.strategy_name)
        short_lbl = meta.get("short_label", "非训练流")
        try:
            issue_reporter.open_feedback_dialog(
                self.root,
                get_context_fn=self._get_feedback_context,
                initial_category="feature",
                initial_title=f"流派策略建议：{short_lbl}",
                initial_description=(
                    f"试用流派：{short_lbl} ({self.strategy_name})\n\n"
                    "我的实测体验 / 建议调整的回合节奏或权重：\n"
                ),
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
        dlg.geometry(f"{init_w}x{init_h}+{pos_x}+{pos_y}")
        dlg.minsize(min(int(round(460 * scale_w)), init_w), min(int(round(420 * scale_h)), init_h))
        dlg.configure(bg=THEME["bg"])
        dlg.transient(self.root)
        try:
            dlg.grab_set()
        except Exception:
            pass

        top = tk.Frame(dlg, bg=THEME["surface"])
        top.pack(side="top", fill="x")
        tk.Label(
            top,
            text="? 1 分钟上手与角标图例",
            bg=THEME["surface"],
            fg=THEME["ink"],
            font=self._font(12, bold=True),
            anchor="w",
            padx=16,
            pady=11,
        ).pack(fill="x")
        tk.Frame(top, bg=THEME["ink"], height=2).pack(fill="x")

        # 底部确认按钮优先固定，防止高 DPI / 小屏被正文挤出窗外
        btn_wrap = tk.Frame(dlg, bg=THEME["bg"])
        btn_wrap.pack(side="bottom", fill="x", pady=(6, 14))
        tk.Button(
            btn_wrap,
            text="知道了",
            command=dlg.destroy,
            bg=THEME["primary"],
            fg="#FFFFFF",
            activebackground=THEME["primary_hover"],
            activeforeground="#FFFFFF",
            relief="flat",
            highlightbackground=THEME["ink"],
            highlightthickness=2,
            font=self._font(9, bold=True),
            padx=22,
            pady=6,
            cursor="hand2",
        ).pack()

        body = tk.Frame(dlg, bg=THEME["bg"])
        body.pack(side="top", fill="both", expand=True, padx=16, pady=(12, 4))

        sections = [
            (
                THEME["primary"],
                "1. 贴身角标怎么看（颜色 / EV / 哨冲）",
                "• 橙金 ★ 首选：当前综合期望收益 (EV) 最高；灰蓝 🥈/🥉 为次选对比。\n"
                "• EV 数值：已折算 1200 折半、属性上限与经理充能后的等效属性分。\n"
                "• 哨冲 / 控体提示：支援口哨快满 70/100 熟度时自动提醒留体或冲线。",
            ),
            (
                THEME["blue"],
                "2. 个人角色 / 笔记 / 器材池自动同步",
                "• 无需任何手动录入！正常打开游戏或点「扫描历史战绩」，就会自动从本地日志识别你已有的角色、自备/好友笔记与 SSR 器材。\n"
                "• 首次进入开局选人页与作战室网页，即可直接看到按你手头库存算出的最优配对。",
            ),
            (
                THEME["ok_dot"],
                "3. 自动隐身与窗口化小提示",
                "• 贴身角标 100% 鼠标穿透，切到微信/浏览器或进大厅、过场与比赛时自动隐身。\n"
                "• 游戏画面内看不到角标时，请确认游戏设为「无边框窗口化」或「窗口化」（独占全屏会压住桌面置顶窗）。",
            ),
        ]

        wrap_w = max(320, init_w - 88)
        for bar_col, title_txt, desc_txt in sections:
            card = tk.Frame(
                body,
                bg=THEME["surface"],
                highlightbackground=THEME["ink"],
                highlightthickness=1,
            )
            card.pack(fill="x", pady=(0, 10))
            tk.Frame(card, bg=bar_col, width=4).pack(side="left", fill="y")
            inner = tk.Frame(card, bg=THEME["surface"], padx=11, pady=9)
            inner.pack(side="left", fill="both", expand=True)
            tk.Label(
                inner,
                text=title_txt,
                bg=THEME["surface"],
                fg=THEME["ink"],
                font=self._font(9, bold=True),
                anchor="w",
            ).pack(fill="x", pady=(0, 4))
            tk.Label(
                inner,
                text=desc_txt,
                bg=THEME["surface"],
                fg=THEME["text_secondary"],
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
                    strategy_name=self.strategy_name,
                    force_rebuild=False,
                    log_dir=self.log_dir,
                )
                n = len(runs or [])

                n_act = 0
                n_own = 0
                n_eq = 0
                dirty_events_all: list[dict] = []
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
                    note_sweep = float((note_pool or {}).get("last_authoritative_sweep_mtime") or 0.0)
                    for ev in (note_pool or {}).get("dirty_events") or []:
                        if isinstance(ev, dict) and float(ev.get("mtime") or 0.0) > note_sweep:
                            dirty_events_all.append(ev)
                except Exception as e:
                    self._record_runtime_error("同步笔记角色池", e)

                try:
                    eq_pool = equipment_advisor.sync_equip_pool(
                        docs_dir=self.docs_dir,
                        log_dir=self.log_dir,
                    )
                    n_eq = len((eq_pool or {}).get("owned_cards") or {})
                    eq_sweep = float((eq_pool or {}).get("last_authoritative_sweep_mtime") or 0.0)
                    for ev in (eq_pool or {}).get("dirty_events") or []:
                        if isinstance(ev, dict) and float(ev.get("mtime") or 0.0) > eq_sweep:
                            dirty_events_all.append(ev)
                except Exception as e:
                    self._record_runtime_error("同步器材池", e)

                dirty_suffix = ""
                if dirty_events_all:
                    dirty_events_all.sort(key=lambda x: float(x.get("mtime") or 0.0), reverse=True)
                    reasons: list[str] = []
                    for ev in dirty_events_all:
                        lbl = str(ev.get("label") or "").strip()
                        if lbl and lbl not in reasons:
                            reasons.append(lbl)
                        if len(reasons) >= 2:
                            break
                    if reasons:
                        dirty_suffix = f" · 检测到近期{'/'.join(reasons)}"

                self._note_pool_mtime = -2.0
                if self._dashboard_engine is not None:
                    self._dashboard_engine.invalidate_caches()
                self._trigger_cloud_push_async(reason="pool_sync")
                if n == 0:
                    log_n = len(glob.glob(os.path.join(self.log_dir, "*.txt")))
                    if log_n > 0:
                        msg = f"暂未解析到完赛局 · 识别 {n_act} 角色 / {n_own} 笔记 / {n_eq} 器材{dirty_suffix}"
                    else:
                        msg = "目录已就绪 · 完成 1 局育成后自动归档"
                else:
                    msg = f"已归档 {n} 局 · 识别 {n_act} 角色 / {n_own} 笔记 / {n_eq} 器材{dirty_suffix}"
            except Exception as e:
                msg = f"扫描失败：{e}"
                self._record_runtime_error("扫描历史战绩", e)
            self.root.after(0, lambda: self._on_scan_done(msg))

        threading.Thread(target=_worker, daemon=True).start()

    def _on_scan_done(self, msg: str) -> None:
        self._scanning_runs = False
        if self._closing:
            return
        self.btn_scan_runs.configure(state="normal", text="扫描历史战绩")
        self.var_scan_status.set(msg)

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

    def _poll_log_tick(self) -> None:
        if self._closing:
            return
        try:
            self._sync_external_hud_config_if_changed()
            if self.mirror is None:
                if self.log_dir and os.path.isdir(self.log_dir) and glob.glob(os.path.join(self.log_dir, "*.txt")):
                    self._start_attach_latest_async()
            else:
                prev_log = self.mirror.log_path
                evs = self.mirror.poll()
                if self.mirror.log_path and self.mirror.log_path != prev_log:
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
                        elif ek == "rpc" and en == "education.cs_end_education":
                            self._trigger_cloud_push_async(reason="edu_end")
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
                gains_t,
                mates_t,
                sup_t,
            ))
        return tuple(out)

    def _clear_stale_hud_caches(self, state: dict, skill_choices: object) -> None:
        if not self.mirror or not self.mirror.last_train_cmds or len(self.mirror.last_train_cmds) != 6:
            if hasattr(self.hud, "_last_turn_scored"):
                self.hud._last_turn_scored = None
        if int(state.get("round_type") or 1) != 2 and not lc.has_weekday_outing(state):
            if hasattr(self.hud, "_last_wk_adv"):
                self.hud._last_wk_adv = None
        if not state.get("cur_story"):
            if hasattr(self.hud, "_last_story_adv"):
                self.hud._last_story_adv = None
        if not skill_choices:
            if hasattr(self.hud, "_last_skill_evals"):
                self.hud._last_skill_evals = None

    def _render_current_state(self, force: bool = False) -> None:
        if not self.mirror:
            return
        state = self.mirror.state
        mode = lc.compute_active_hud_view_mode(state)

        # 生成完整状态签名，避免重复重绘闪烁，同时确保跨天/面板刷新绝不漏帧
        skill_choices_raw = state.get("cur_skill_choices") or state.get("skill_choices") or ()
        self._clear_stale_hud_caches(state, skill_choices_raw)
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
            tuple(sorted((state.get("gasha_weights") or {}).items())),
            wk_train_sig,
            repr(state.get("weekend_selections") or {}),
            repr(state.get("weekend_teammates") or {}),
            repr(state.get("weekend_special") or {}),
            repr(state.get("gashapon_list") or []),
            repr(state.get("minigame_list") or []),
        )
        data_sig = (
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
            bool(state.get("store_open", False)),
            store_sig,
            state.get("cur_story"),
            bool(state.get("in_story_choice", False)),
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
        if fast_train_switch:
            self.hud.refresh_scene_overlay(state)
            return

        # 1. 开局选人笔记与本命器材推荐
        if mode == "initactor" and state.get("pre_edu_char_id"):
            try:
                chars, rules, rel_scores, _entries_cat = self._get_note_static_db()
                pool = self._get_note_pool()
                adv = lc.recommend_notes_for_character(
                    int(state["pre_edu_char_id"]), chars, rules, rel_scores, pool
                )
                if adv:
                    self.hud.render_note_selection(adv, "", "")
                    cname = adv["character"].get("short_name", "")
                    if adv.get("borrow_combos") or adv.get("pure_own_combos"):
                        self.var_live_preview.set(f"◆ 选人配装：{cname}（已推荐最优笔记组合与 5 件器材）")
                    else:
                        self.var_live_preview.set(f"◆ 选人配装：{cname}（通用最优高相性搭档 + 毕业 5 器材）")
            except Exception as e:
                self._record_runtime_error("选人配装推荐", e)
            self.hud.refresh_scene_overlay(state)
            return

        # 2. 选技能三选一
        skill_choices = state.get("cur_skill_choices") or state.get("skill_choices")
        if mode in ("skill", "skill_choice") and skill_choices:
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

        # 4b. 平日野上额外出行（round_type == 1）：同时比价平日 6 训与单动外出；点进大地图/扭蛋/街机/公园/餐厅或触发连抽时直接渲染外出参谋
        is_wd_out_now = lc.has_weekday_outing(state) and int(state.get("exp_round") or 0) > 0
        if is_wd_out_now:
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
                    self.hud.render_turn(state, scored, shop_tip)
                    best = scored[0]
                    self.var_live_preview.set(
                        f"◆ 第{int(state.get('round') or 0):02d}/28训 · 体{int(state.get('ps') or 0)} 金{int(state.get('gold') or 0)} ▶ ★ {best['name']} (EV {best['score']:.0f})"
                    )
            except Exception as e:
                self._record_runtime_error("平日训练推荐", e)
            self.hud.refresh_scene_overlay(state)
            return

        # 6. 其他场景（大厅 / 加载 / 过场 / 结算）自动隐藏悬浮窗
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

                sess = equip_visual_scanner.EquipVisualScanSession()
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
        note_active = bool(nst.get("active"))
        equip_active = bool(est.get("active"))
        if self.btn_note_live_scan is not None:
            if note_active:
                rb = int(nst.get("rainbow_count") or 0)
                rd = int(nst.get("red_count") or 0)
                self.btn_note_live_scan.configure(
                    text=f"⏹ 停止笔记跟拍 (彩{rb} 红{rd})",
                    bg=THEME["primary"],
                    fg="#FFFFFF",
                )
            else:
                self.btn_note_live_scan.configure(
                    text="📷 跟拍笔记",
                    bg=THEME["secondary_btn"],
                    fg=THEME["ink"],
                )
        if self.btn_equip_live_scan is not None:
            if equip_active:
                sc = int(est.get("ssr_count") or 0)
                self.btn_equip_live_scan.configure(
                    text=f"⏹ 停止器材跟拍 (SSR {sc})",
                    bg=THEME["primary"],
                    fg="#FFFFFF",
                )
            else:
                self.btn_equip_live_scan.configure(
                    text="📷 跟拍器材",
                    bg=THEME["secondary_btn"],
                    fg=THEME["ink"],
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
            elif est.get("phase_state") == "done" and est.get("auto_stopped"):
                self.var_scan_status.set(str(est.get("phase_hint") or "器材跟拍已完成")[:48])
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
        if self._dashboard_engine is not None:
            try:
                self._dashboard_engine.invalidate_caches()
            except Exception:
                pass
        self._trigger_cloud_push_async(reason="rainbow_auto_capture")
        msg = str(info.get("message") or "").strip()
        if msg:
            try:
                self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                self.root.after(0, lambda m=msg: self.var_live_preview.set(m))
            except Exception:
                pass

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

                ctrl = gacha_visual_parser.GachaChainAutoCaptureController(
                    on_resolved=_on_resolved,
                    is_event_still_pending=_is_pending,
                    get_parse_context=_get_parse_ctx,
                )
                self._gacha_chain_auto_capture = ctrl
            except Exception as exc:
                storage_io.log_throttled_error("win_launcher.init_gacha_chain_auto_capture", exc)
                return None
        return ctrl

    def _sync_gacha_chain_auto_capture(self, state: dict, mode: str) -> None:
        if getattr(self, "_closing", False):
            return
        if (
            mode == "weekend_gashapon"
            and state.get("gasha_is_continue")
            and state.get("gasha_pool_stale")
            and not state.get("gasha_spell_popup_open")
            and int(state.get("gasha_chain_event_seq", 0) or 0) > 0
        ):
            ctrl = self._get_gacha_chain_auto_capture()
            if ctrl is not None:
                ctrl.trigger_for_event(int(state.get("gasha_chain_event_seq", 0) or 0))
        else:
            ctrl = getattr(self, "_gacha_chain_auto_capture", None)
            if ctrl is not None:
                ctrl.cancel_pending()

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
        msg = str(info.get("message") or "").strip()
        if msg:
            try:
                self.root.after(0, lambda m=msg: self.var_scan_status.set(m))
                self.root.after(0, lambda m=msg: self.var_live_preview.set(m))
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
        for sess_attr in ("_note_scan_session", "_equip_scan_session", "_support_scan_session", "_rainbow_auto_capture", "_roster_detail_auto_capture", "_gacha_chain_auto_capture"):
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


def main(skip_startup_guards: bool = False, preview_mode: Optional[bool] = None) -> None:
    if preview_mode is None:
        preview_mode = any(arg in ("--preview", "--ui-preview") for arg in sys.argv[1:])
    if not skip_startup_guards and not preview_mode:
        try:
            if pc.warn_if_archive_temp_run(pc.BASE_DIR):
                return
            acquired, _mutex_handle = pc.acquire_single_instance_mutex()
            if not acquired:
                return
        except Exception as exc:
            storage_io.log_throttled_error("win_launcher.startup_guards", exc)
    app = LQSNCoachDesktopApp(preview_mode=bool(preview_mode))
    app.run()


if __name__ == "__main__":
    main()
