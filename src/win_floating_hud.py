#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
win_floating_hud.py — Windows 平台免依赖置顶悬浮窗（Tkinter + Win32 API 双窗分层）

职责：
1. 继承 `hud_controller_base.HUDControllerBase`，复用全部平台无关的场景渲染、14 场景路由、
   预判切屏状态机与实时跟拍胶囊同步逻辑；
2. 仅保留 Windows Tkinter 窗口管理、Win32 分层抗锯齿角标池 (`Win32BadgePool`)、
   25ms 纯只读指针轮询与 Pango→Tk Text 轻量绘制适配；
3. 严守单向 DAG：零反向导入 `live_coach` / `equipment_advisor` / `skill_advisor`。
"""

from __future__ import annotations

import ctypes
import html
import os
import re
import sys
import time
from typing import Callable, Optional

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    import game_constants
    import hud_badges
    from hud_controller_base import HUDControllerBase, HoldToDragController
    from platform_compat import (
        IS_WINDOWS,
        win32_apply_overlay_styles,
        win32_ensure_topmost,
        win32_find_game_hwnd,
        win32_is_foreground_in,
        win32_query_cursor_and_lbutton,
        win32_query_game_rect,
    )
    import storage_io
    from win_diegetic_hud import (
        PIL_AVAILABLE,
        Win32BadgePool,
        Win32LayeredBadgeWindow,
        load_q_avatar_rgba,
        render_pregame_card_rgba,
        render_trough_pill_rgba,
    )
except ImportError:  # pragma: no cover
    from src import game_constants, hud_badges, storage_io
    from src.hud_controller_base import HUDControllerBase, HoldToDragController
    from src.platform_compat import (
        IS_WINDOWS,
        win32_apply_overlay_styles,
        win32_ensure_topmost,
        win32_find_game_hwnd,
        win32_is_foreground_in,
        win32_query_cursor_and_lbutton,
        win32_query_game_rect,
    )
    from src.win_diegetic_hud import (
        PIL_AVAILABLE,
        Win32BadgePool,
        Win32LayeredBadgeWindow,
        load_q_avatar_rgba,
        render_pregame_card_rgba,
        render_trough_pill_rgba,
    )

# 统一校园漫画硬边亮色 Design Tokens（与 Linux GTK / 桌面控制台同源）
_WIN_BORDER_INK = "#142342"
_WIN_PAPER_BG = "#F8FCFF"
_WIN_HEADER_BG = "#EEF4FF"
_WIN_TIP_BG = "#EAF1FF"
_WIN_DIVIDER = "#D6E3FA"
_WIN_TEXT_INK = "#101B33"
_WIN_TEXT_MUTED = "#435370"
_WIN_BLUE = "#1B5BFF"
_WIN_ORANGE = "#FF5126"
_WIN_GOLD = "#FFB703"
_WIN_PILL_KEY = "#010203"
_WIN_FONT_FAMILY = "Microsoft YaHei UI" if IS_WINDOWS else "Noto Sans CJK SC"


def _pil_rgba_to_tk_photo(
    img,
    bg_hex: Optional[str] = None,
    transparent_key_hex: Optional[str] = None,
    master=None,
):
    """将 Pillow RGBA 图像安全转换为 Tkinter ImageTk.PhotoImage，可选透明键色去毛边合成。"""
    if not PIL_AVAILABLE or img is None:
        return None
    try:
        from PIL import Image, ImageTk

        rgba = img.convert("RGBA")
        kwargs = {"master": master} if master is not None else {}
        if transparent_key_hex:
            # 将有效不透明/描边/阴影像素合在深墨蓝 (#142342) 底上，外缘纯透明区域填透明键色，杜绝品红毛边
            kr = int(transparent_key_hex[1:3], 16)
            kg = int(transparent_key_hex[3:5], 16)
            kb = int(transparent_key_hex[5:7], 16)
            ink_bg = Image.new("RGBA", rgba.size, (20, 35, 66, 255))
            comp = Image.alpha_composite(ink_bg, rgba).convert("RGB")
            alpha_mask = rgba.getchannel("A").point(lambda a: 255 if a >= 96 else 0)
            out_rgb = Image.new("RGB", rgba.size, (kr, kg, kb))
            out_rgb.paste(comp, (0, 0), alpha_mask)
            return ImageTk.PhotoImage(out_rgb, **kwargs)
        if bg_hex:
            br = int(bg_hex[1:3], 16)
            bg_g = int(bg_hex[3:5], 16)
            bb = int(bg_hex[5:7], 16)
            flat = Image.new("RGBA", rgba.size, (br, bg_g, bb, 255))
            return ImageTk.PhotoImage(Image.alpha_composite(flat, rgba).convert("RGB"), **kwargs)
        return ImageTk.PhotoImage(rgba, **kwargs)
    except Exception:
        return None


class _TkGLibShim:
    def __init__(self, root):
        self._root = root
        self._jobs: set = set()
        self._closed: bool = False

    def timeout_add(self, interval_ms: int, callback):
        if self._closed or self._root is None:
            return None
        job_holder: list = [None]

        def _tick():
            jid = job_holder[0]
            if jid is not None:
                self._jobs.discard(jid)
                job_holder[0] = None
            if self._closed or self._root is None:
                return
            try:
                keep_going = callback()
            except Exception as exc:
                storage_io.log_throttled_error("win_floating_hud.glib_timeout", exc)
                keep_going = True
            if keep_going is not False and not self._closed and self._root is not None:
                try:
                    nxt = self._root.after(interval_ms, _tick)
                    job_holder[0] = nxt
                    self._jobs.add(nxt)
                except Exception:
                    pass

        try:
            jid = self._root.after(interval_ms, _tick)
            job_holder[0] = jid
            self._jobs.add(jid)
            return jid
        except Exception:
            return None

    def idle_add(self, callback, *args):
        if self._closed or self._root is None:
            return None
        job_holder: list = [None]

        def _run_idle():
            jid = job_holder[0]
            if jid is not None:
                self._jobs.discard(jid)
                job_holder[0] = None
            if self._closed or self._root is None:
                return
            callback(*args)

        try:
            jid = self._root.after(1, _run_idle)
            job_holder[0] = jid
            self._jobs.add(jid)
            return jid
        except Exception:
            return None

    def cancel_all(self) -> None:
        self._closed = True
        root = self._root
        jobs = list(self._jobs)
        self._jobs.clear()
        if root is not None:
            for jid in jobs:
                try:
                    root.after_cancel(jid)
                except Exception:
                    pass
        self._root = None


class _TkGtkShim:
    def __init__(self, root):
        self._root = root

    def events_pending(self) -> bool:
        return False

    def main_iteration(self):
        if self._root is None:
            return
        try:
            self._root.update_idletasks()
        except Exception:
            pass

    def main(self):
        if self._root is not None:
            self._root.mainloop()

    def detach(self) -> None:
        self._root = None


class WindowsFloatingHUD(HUDControllerBase):
    """
    Windows 平台专用的置顶半透明悬浮窗（Python 标准库 tkinter + ctypes.windll.user32）：
    - 无需安装 GTK3 / PyGObject 等任何第三方库
    - 支持两种挂载模式：独立运行（自建 tk.Tk）或嵌入桌面控制台（作为 master 的 tk.Toplevel）
    - 默认开启「仅游戏窗口在前台时显示」：切微信/浏览器/终端或游戏最小化时瞬间自动隐身
    - 双窗分层设计：
      * 顶栏窗口 (self.root)：支持鼠标左键拖拽、右键一键折叠/展开，不抢焦点、不占任务栏
      * 正文窗口 (self.body_win)：紧贴顶栏正下方，设 WS_EX_TRANSPARENT 100% 鼠标点击穿透
    """

    _append_equip_summary_to_note_markup = not PIL_AVAILABLE
    BADGE_POOL_SIZE = 14
    HIDE_DEBOUNCE_MS = 80

    def __init__(
        self,
        strategy: dict,
        auto_play: bool,
        stat_names: dict,
        get_whistle_step_fn,
        note_markup_fn,
        hud_config: Optional[dict] = None,
        master=None,
        follow_game_focus: bool = True,
        diegetic_mode: Optional[bool] = None,
        *,
        anchors: Optional[dict] = None,
        compute_view_mode_fn: Optional[Callable] = None,
        format_turn_header_fn: Optional[Callable] = None,
        format_weekday_tips_fn: Optional[Callable] = None,
        format_weekday_shop_tip_fn: Optional[Callable] = None,
        extract_weekday_shop_badge_fn: Optional[Callable] = None,
        extract_weekday_shop_items_fn: Optional[Callable] = None,
        check_synergy_fn: Optional[Callable] = None,
        get_char_role_tags_fn: Optional[Callable] = None,
        store_item_catalog: Optional[dict] = None,
    ):
        import tkinter as tk

        if IS_WINDOWS and master is None:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except Exception:
                pass

        self._init_controller_base(
            strategy=strategy,
            auto_play=auto_play,
            stat_names=stat_names,
            hud_config=hud_config,
            anchors=anchors,
            get_whistle_step_fn=get_whistle_step_fn,
            note_markup_fn=note_markup_fn,
            compute_view_mode_fn=compute_view_mode_fn,
            format_turn_header_fn=format_turn_header_fn,
            format_weekday_tips_fn=format_weekday_tips_fn,
            format_weekday_shop_tip_fn=format_weekday_shop_tip_fn,
            extract_weekday_shop_badge_fn=extract_weekday_shop_badge_fn,
            extract_weekday_shop_items_fn=extract_weekday_shop_items_fn,
            check_synergy_fn=check_synergy_fn,
            get_char_role_tags_fn=get_char_role_tags_fn,
            store_item_catalog=store_item_catalog,
        )

        self.tk = tk
        self._owns_root = master is None

        self.pil_available = bool(PIL_AVAILABLE)
        want_diegetic = (
            bool(self.hud_config.get("diegetic_mode", True))
            if diegetic_mode is None
            else bool(diegetic_mode)
        )
        # 缺少 Pillow 时优雅降级为紧凑浮窗模式
        self.diegetic_mode = bool(want_diegetic and self.pil_available)

        self.follow_game_focus = bool(follow_game_focus)
        self.user_enabled = True
        self._is_shown = True

        # 主根窗 = 紧凑顶栏 / 贴身模式高清抗锯齿漫画状态胶囊（可长按拖拽、不抢焦点）
        self.root = tk.Tk() if master is None else tk.Toplevel(master)
        self.root.title("HoopCoach · 实时军师 HUD")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.attributes("-alpha", 0.97)
        self.root.configure(bg=_WIN_BORDER_INK)

        # 独立正文子窗 = 100% 鼠标点击穿透（奶白画纸 + 深墨蓝硬描边）
        self.body_win = tk.Toplevel(self.root)
        self.body_win.title("HoopCoach HUD 正文")
        self.body_win.overrideredirect(True)
        self.body_win.attributes("-topmost", True)
        self.body_win.attributes("-alpha", 0.96)
        self.body_win.configure(bg=_WIN_BORDER_INK)

        # 方案 A 原生抗锯齿分层穿透角标池（14 枚，支持双轨分栏）+ 1 枚独立跟拍状态胶囊（解耦育成与跟拍）
        self.badge_pool = Win32BadgePool(size=self.BADGE_POOL_SIZE)
        self._live_scan_badge = Win32LayeredBadgeWindow()
        self._pending_hide_job = None
        self._trough_hidden = False
        self.trough_markup = "待命｜进入选人或育成自动贴标"
        self._top_slot_custom_offset = None
        self._trough_custom_offset = None
        self.on_diegetic_changed_cb = None
        self.on_positions_changed_cb = None
        self._drag_ctrl = HoldToDragController()
        self._drag_anim_job = None
        self._drag_base_pos: Optional[tuple[int, int]] = None
        self._drag_visual_mode: str = "idle"  # idle | arming | unlocked | snapped | saved_flash
        self._active_char_id: Optional[int] = None
        self.equip_icons_data: list = []
        self._slot_pill_photo = None
        self._header_avatar_photo = None
        self._equip_strip_photos: list = []
        self._using_pill_visual: bool = False
        self._transparent_key_active: bool = False

        self.GLib = _TkGLibShim(self.root)
        self.Gtk = _TkGtkShim(self.root)

        self.collapsed = False
        self.full_markup = ""
        self.tip_markup = ""
        self.mini_markup = "<span foreground='#1B5BFF' weight='bold'>★ HoopCoach 待命中...</span>"
        self.custom_offset = None
        self.manual_pos = None
        self.drag_active = False
        self.drag_start_root = (0, 0)
        self.drag_start_win = (0, 0)
        self.last_game_rect = None
        self.on_auto_scan_cb = None

        self._prewarm_job = None
        self._prev_win32_btn1 = False
        self._cached_game_hwnd = 0
        self._header_hwnd = 0
        self._body_hwnd = 0

        # 顶部 3px 校园运动三色彩带（仅卡片模式显示）
        self._ribbon_frame = tk.Frame(self.root, bg=_WIN_BLUE, height=3, bd=0, highlightthickness=0)
        self._ribbon_frame.pack(fill="x", padx=2, pady=(2, 0))
        self._ribbon_frame.pack_propagate(False)
        tk.Frame(self._ribbon_frame, bg=_WIN_BLUE).place(relx=0.0, rely=0.0, relwidth=0.52, relheight=1.0)
        tk.Frame(self._ribbon_frame, bg=_WIN_ORANGE).place(relx=0.52, rely=0.0, relwidth=0.30, relheight=1.0)
        tk.Frame(self._ribbon_frame, bg=_WIN_GOLD).place(relx=0.82, rely=0.0, relwidth=0.18, relheight=1.0)

        # 顶栏容器
        self.header_inner = tk.Frame(self.root, bg=_WIN_HEADER_BG, bd=0, highlightthickness=0)
        self.header_inner.pack(fill="both", expand=True, padx=2, pady=(0, 1))

        # 1) 贴身顶栏/底槽专用：2× 超采样抗锯齿漫画状态胶囊视图（Pillow 渲染）
        self._slot_pill_lbl = tk.Label(
            self.header_inner,
            bg=_WIN_HEADER_BG,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._slot_pill_lbl.bind("<ButtonPress-1>", self._on_header_press)
        self._slot_pill_lbl.bind("<ButtonRelease-1>", self._on_header_release)
        self._slot_pill_lbl.bind("<B1-Motion>", self._on_header_motion)
        self._slot_pill_lbl.bind("<ButtonPress-3>", self._on_header_right_click)

        # 2) 选人配装 / 经典卡片专用：浅冰蓝漫画标题栏（Q版小头像 + 富文本标题 + 右侧专项特化胶囊）
        self._card_header_row = tk.Frame(self.header_inner, bg=_WIN_HEADER_BG, bd=0, highlightthickness=0)
        self._card_header_row.pack(fill="x", expand=True)

        self._header_avatar_lbl = tk.Label(
            self._card_header_row,
            bg=_WIN_HEADER_BG,
            bd=0,
            highlightthickness=0,
            cursor="hand2",
        )
        self._header_avatar_lbl.bind("<ButtonPress-1>", self._on_header_press)
        self._header_avatar_lbl.bind("<ButtonRelease-1>", self._on_header_release)
        self._header_avatar_lbl.bind("<B1-Motion>", self._on_header_motion)
        self._header_avatar_lbl.bind("<ButtonPress-3>", self._on_header_right_click)

        self.header_text = tk.Text(
            self._card_header_row,
            bg=_WIN_HEADER_BG,
            fg=_WIN_TEXT_INK,
            font=(_WIN_FONT_FAMILY, 10),
            bd=0,
            highlightthickness=0,
            wrap="none",
            height=1,
            width=54,
            padx=8,
            pady=5,
            cursor="hand2",
        )
        self.header_text.pack(side="left", fill="x", expand=True)
        self.header_text.bind("<ButtonPress-1>", self._on_header_press)
        self.header_text.bind("<ButtonRelease-1>", self._on_header_release)
        self.header_text.bind("<B1-Motion>", self._on_header_motion)
        self.header_text.bind("<ButtonPress-3>", self._on_header_right_click)

        # 仅在开启偏科引导时显示炽橙纯状态胶囊（关闭时隐藏，操作统一收口至桌面工具台）
        self._focus_pill_lbl = tk.Label(
            self._card_header_row,
            text="",
            bg=_WIN_ORANGE,
            fg="#FFFFFF",
            font=(_WIN_FONT_FAMILY, 8, "bold"),
            padx=7,
            pady=2,
            highlightbackground=_WIN_BORDER_INK,
            highlightthickness=1,
            cursor="hand2",
        )
        self._focus_pill_lbl.bind("<ButtonPress-1>", self._on_header_press)
        self._focus_pill_lbl.bind("<ButtonRelease-1>", self._on_header_release)
        self._focus_pill_lbl.bind("<B1-Motion>", self._on_header_motion)
        self._focus_pill_lbl.bind("<ButtonPress-3>", self._on_header_right_click)

        # 底部 3px 蓄力进度与状态动效光条（空闲时与底色一致无缝隐身）
        self._hold_bar_canvas = tk.Canvas(
            self.header_inner,
            height=3,
            bg=_WIN_HEADER_BG,
            bd=0,
            highlightthickness=0,
        )
        self._hold_bar_canvas.pack(fill="x", side="bottom")
        self._hold_bar_canvas.bind("<ButtonPress-1>", self._on_header_press)
        self._hold_bar_canvas.bind("<ButtonRelease-1>", self._on_header_release)
        self._hold_bar_canvas.bind("<B1-Motion>", self._on_header_motion)

        # 正文布局（独立穿透窗：奶白画纸 + 器材图标条 + 底部浅蓝提示槽）
        self.body_inner = tk.Frame(self.body_win, bg=_WIN_PAPER_BG, bd=0, highlightthickness=0)
        self.body_inner.pack(fill="both", expand=True, padx=2, pady=(0, 2))

        tk.Frame(self.body_inner, bg=_WIN_DIVIDER, height=1, bd=0, highlightthickness=0).pack(fill="x")

        self.body_text = tk.Text(
            self.body_inner,
            bg=_WIN_PAPER_BG,
            fg=_WIN_TEXT_INK,
            font=(_WIN_FONT_FAMILY, 10),
            bd=0,
            highlightthickness=0,
            wrap="word",
            height=4,
            width=54,
            padx=10,
            pady=6,
            cursor="arrow",
        )
        self.body_text.pack(fill="both", expand=True)

        self._equip_strip_frame = tk.Frame(self.body_inner, bg=_WIN_PAPER_BG, bd=0, highlightthickness=0)
        self._tip_divider = tk.Frame(self.body_inner, bg=_WIN_DIVIDER, height=1, bd=0, highlightthickness=0)
        self._tip_text = tk.Text(
            self.body_inner,
            bg=_WIN_TIP_BG,
            fg=_WIN_TEXT_MUTED,
            font=(_WIN_FONT_FAMILY, 9),
            bd=0,
            highlightthickness=0,
            wrap="word",
            height=1,
            width=54,
            padx=10,
            pady=5,
            cursor="arrow",
        )

        # 绑定 Win32 不抢焦点 + 正文穿透扩展样式
        self.root.update_idletasks()
        self.body_win.update_idletasks()
        self._header_hwnd = win32_apply_overlay_styles(self.root, click_through=False)
        self._body_hwnd = win32_apply_overlay_styles(self.body_win, click_through=True)

        mode_str = "实时军师"
        self._update_header(f"<span weight='bold' foreground='#1B5BFF'>★ HoopCoach · {mode_str}</span>")
        init_body = "<span foreground='#334155'>监听中，进入选人或育成自动刷新</span>"
        init_tip = "<span foreground='#526585'>长按顶栏 0.5s 解锁拖动（自动记住位置） · 右键折叠 · 正文鼠标穿透</span>"
        self.set_markup(
            init_body,
            mini_summary="<span foreground='#1B5BFF' weight='bold'>★ HoopCoach 待命</span>",
            tip_markup=init_tip,
        )
        self.sync_position_and_raise(force=True)
        self.GLib.timeout_add(150, self.sync_position_and_raise)
        if IS_WINDOWS:
            self.GLib.timeout_add(25, self._poll_win32_pointer)

    # ── 平台薄适配钩子实现 ──

    def _schedule_timer_ms(self, delay_ms: int, callback: Callable):
        return self.root.after(delay_ms, callback)

    def _cancel_timer(self, job) -> None:
        self.root.after_cancel(job)

    def _on_hud_config_applied(self, new_cfg: dict) -> None:
        if "diegetic_mode" in new_cfg:
            self.diegetic_mode = bool(new_cfg["diegetic_mode"] and self.pil_available)
            if not self.diegetic_mode:
                self.hide_all_badges()

    def _cancel_deferred_hide(self) -> None:
        job = getattr(self, "_pending_hide_job", None)
        if job is not None:
            self._pending_hide_job = None
            try:
                self._cancel_timer(job)
            except Exception:
                pass

    def _set_scene_hidden(self, hidden: bool) -> None:
        if not hidden:
            self._cancel_deferred_hide()
        else:
            self._trough_hidden = False
        self._scene_hidden = bool(hidden)
        if self._scene_hidden:
            self.hide_all_badges()
            self.sync_position_and_raise(force=True)

    def _commit_deferred_hide(self) -> bool:
        self._pending_hide_job = None
        if getattr(self, "_closing", False):
            return False
        if self._active_view_mode == "hidden" or getattr(self, "_scene_suppressed_by_config", False):
            self._set_scene_hidden(True)
        return False

    def _on_scene_hidden(self, *, immediate: bool = False) -> None:
        if self._scene_hidden:
            self._cancel_deferred_hide()
            self.hide_all_badges()
            return
        if immediate or getattr(self, "_closing", False):
            self._cancel_deferred_hide()
            self._set_scene_hidden(True)
            return
        # 80ms 隐藏防抖：合并过场毫秒级 SHOW<->HIDDEN 瞬闪，对齐 Linux 端体验
        if getattr(self, "_pending_hide_job", None) is None:
            try:
                self._pending_hide_job = self._schedule_timer_ms(
                    self.HIDE_DEBOUNCE_MS,
                    self._commit_deferred_hide,
                )
            except Exception:
                self._pending_hide_job = None
                self._set_scene_hidden(True)

    def _on_scene_initactor(self, note_enabled: bool) -> None:
        if not note_enabled:
            self._on_scene_hidden()
            return
        self._cancel_deferred_hide()
        self._trough_hidden = False
        self._scene_hidden = False
        self.hide_all_badges()
        self._apply_current_markup()

    def _on_scene_badges_ready(self, mode: str, state: dict, specs: list[dict], trough_line: str) -> None:
        self._cancel_deferred_hide()
        self._scene_hidden = False
        self._trough_hidden = bool(self.diegetic_mode and specs and not trough_line)
        self._active_badge_specs = list(specs or [])
        if trough_line:
            self.trough_markup = trough_line
        if not self.diegetic_mode:
            self._trough_hidden = False
            self.badge_pool.hide_all()
        self._apply_current_markup()
        if self.diegetic_mode and (
            mode == "ycjm01" or (mode == "weekend_main" and bool(state.get("weekend_train")))
        ):
            self._schedule_prewarm_ycjm02(state)

    def _on_scene_fallback(self, mode: str, state: dict) -> None:
        self._cancel_deferred_hide()
        self._trough_hidden = False
        self._scene_hidden = False
        self._apply_current_markup()

    def _live_scan_overlay_allowed(
        self,
        game_hwnd: int,
        rect: Optional[tuple[int, int, int, int]],
        force: bool,
    ) -> tuple[bool, Optional[tuple[int, int, int, int]]]:
        if not self.user_enabled or not rect:
            return False, None
        if IS_WINDOWS and self.follow_game_focus:
            if not game_hwnd:
                return False, None
            allowed = {game_hwnd}
            if self._header_hwnd:
                allowed.add(self._header_hwnd)
            if self._body_hwnd:
                allowed.add(self._body_hwnd)
            allowed.update(self.badge_pool.get_hwnds())
            if self._live_scan_badge.hwnd:
                allowed.add(self._live_scan_badge.hwnd)
            if not win32_is_foreground_in(allowed):
                return False, None
        return True, rect

    def _is_live_scan_badge_visible(self) -> bool:
        badge = getattr(self, "_live_scan_badge", None)
        return bool(badge is not None and getattr(badge, "_visible", False))

    def _get_live_scan_badge_box(self) -> Optional[tuple[int, int, int, int]]:
        badge = getattr(self, "_live_scan_badge", None)
        if badge is None or not getattr(badge, "_visible", False) or getattr(badge, "_closing", False):
            return None
        box = getattr(badge, "_last_box", None)
        if not box or len(box) < 4:
            return None
        bx, by, bw, bh = int(box[0]), int(box[1]), int(box[2]), int(box[3])
        if bx <= -4000 or by <= -4000 or bw <= 0 or bh <= 0:
            return None
        return (bx, by, bw, bh)

    def _show_live_scan_badge(
        self,
        spec: dict,
        rect: tuple[int, int, int, int],
        scan_state: dict,
    ) -> None:
        content_rect = hud_badges.compute_game_content_box(rect) or rect
        self._live_scan_badge.show_spec(spec, content_rect)

    def _hide_live_scan_badge(self) -> None:
        self._live_scan_badge.hide()

    def _raise_live_scan_badge_if_needed(self, force: bool = True) -> None:
        badge = getattr(self, "_live_scan_badge", None)
        if badge is None or not getattr(badge, "_visible", False) or getattr(badge, "_closing", False):
            self._last_scan_topmost_ts = 0.0
            return
        now_mono = time.monotonic()
        last_scan_ts = float(getattr(self, "_last_scan_topmost_ts", 0.0) or 0.0)
        if force or last_scan_ts <= 0.0 or (now_mono - last_scan_ts >= 1.8):
            badge.ensure_topmost()
            self._last_scan_topmost_ts = now_mono

    def _on_note_selection_before_render(self, adv: dict, scan_badge: str, scan_status_line: str) -> bool:
        self._last_note_scan_badge = str(scan_badge or "")
        self._last_note_scan_status = str(scan_status_line or "")
        self._set_active_view_mode("initactor")
        if not self._rec_enabled("note"):
            self._scene_suppressed_by_config = True
            self._on_scene_hidden()
            return False
        self._scene_suppressed_by_config = False
        self._cancel_deferred_hide()
        self._set_scene_hidden(False)
        self.hide_all_badges()
        return True

    def _finish_rendered_scene(
        self,
        markup_str: str,
        *,
        mini_summary: str,
        tip_markup: str = "",
        trough_summary: Optional[str] = None,
        equip_icons: Optional[list] = None,
        refresh_state: Optional[dict] = None,
    ) -> None:
        self.set_markup(
            markup_str,
            mini_summary=mini_summary,
            equip_icons=equip_icons,
            tip_markup=tip_markup,
        )
        # 仅在选技能等需要立即同步角标的场景或显式要求时刷新（保持与原 WindowsFloatingHUD 一致）
        if refresh_state is not None and self._active_view_mode == "skill_choice":
            self.refresh_scene_overlay(refresh_state)

    def render_skill_choice(self, state: dict, skill_evals: list) -> None:
        super().render_skill_choice(state, skill_evals)
        self.refresh_scene_overlay(state)

    # ── Windows 平台专属窗口管理、拖拽与预热 ──

    def _is_native_slot_mode(self) -> bool:
        return bool(self.diegetic_mode and self._active_view_mode != "initactor")

    def _uses_pregame_card_visual(self) -> bool:
        return bool(
            self._active_view_mode == "initactor"
            and self.pil_available
            and isinstance(getattr(self, "_last_pregame_card", None), dict)
        )

    def _build_pregame_collapsed_trough(self) -> str:
        card = getattr(self, "_last_pregame_card", None) or {}
        cname = str(card.get("char_name") or "选人")
        rows = card.get("rows") or []
        if rows:
            r0 = rows[0]
            btxt = str(r0.get("badge_text") or "")
            lnm = str(r0.get("left_name") or "")
            rnm = str(r0.get("right_name") or "")
            pair = f"{lnm}+{rnm}" if (lnm and rnm) else (lnm or rnm)
            return f"选人配装｜{cname} · {pair} ({btxt}) · 右键展开"
        return f"选人配装｜{cname} · 右键展开"

    def _render_pregame_card_visual(self, drag_status: str = "") -> bool:
        lbl = getattr(self, "_slot_pill_lbl", None)
        card = getattr(self, "_last_pregame_card", None)
        if lbl is None or not self.pil_available or not isinstance(card, dict):
            return False
        try:
            gh = self.last_game_rect[3] if self.last_game_rect else 1080
            is_on, _s1, full_2 = self._get_focus_pill_state()
            focus_badge = f"◆ {full_2}" if is_on else ""
            if self.collapsed:
                self._pregame_pos_pill_rect = None
                if drag_status == "snapped":
                    trough_s = "已居中｜拖动调位 · 松手自动保存"
                elif drag_status == "dragging":
                    trough_s = "拖动中｜移至理想位置 · 松手保存"
                else:
                    trough_s = self._build_pregame_collapsed_trough()
                img = render_trough_pill_rgba(
                    trough_s,
                    dpi_scale=1.0,
                    gh=gh,
                    is_bottom=False,
                    focus_badge=focus_badge,
                    char_id=card.get("char_id") or getattr(self, "_active_char_id", None),
                    show_avatar=True,
                )
            else:
                img = render_pregame_card_rgba(
                    card,
                    dpi_scale=1.0,
                    gh=gh,
                    focus_badge=focus_badge,
                    drag_status=drag_status,
                )
                rect_info = img.info.get("pos_pill_rect") if hasattr(img, "info") and isinstance(img.info, dict) else None
                self._pregame_pos_pill_rect = rect_info if (isinstance(rect_info, tuple) and len(rect_info) == 4) else None
            if IS_WINDOWS:
                photo = _pil_rgba_to_tk_photo(img, transparent_key_hex=_WIN_PILL_KEY, master=self.root)
                bg_c = _WIN_PILL_KEY
            else:
                photo = _pil_rgba_to_tk_photo(img, bg_hex=_WIN_PAPER_BG, master=self.root)
                bg_c = _WIN_PAPER_BG
            if photo is None:
                return False
            self._slot_pill_photo = photo
            lbl.configure(image=photo, bg=bg_c)
            return True
        except Exception as exc:
            storage_io.log_throttled_error("win_floating_hud.render_pregame_card", exc)
            return False

    def set_diegetic_mode(self, enabled: bool) -> bool:
        """一键热切「✨ 原生贴身角标 / 📋 紧凑浮窗」；若缺少 Pillow 自动降级返回 False。"""
        want = bool(enabled)
        if want and not self.pil_available:
            self.diegetic_mode = False
            self.hide_all_badges()
            self._apply_current_markup()
            return False
        self.diegetic_mode = want
        if not self.diegetic_mode:
            self.collapsed = False
            self.hide_all_badges()
        if self._last_state is not None:
            self.refresh_scene_overlay(self._last_state)
        else:
            self._apply_current_markup()
        if callable(self.on_diegetic_changed_cb):
            try:
                self.on_diegetic_changed_cb(self.diegetic_mode)
            except Exception as exc:
                storage_io.log_throttled_error("win_floating_hud.on_diegetic_changed", exc)
        return self.diegetic_mode

    def set_follow_game_focus(self, enabled: bool):
        self.follow_game_focus = bool(enabled)
        self.sync_position_and_raise(force=True)

    def set_user_enabled(self, enabled: bool):
        self.user_enabled = bool(enabled)
        if not self.user_enabled:
            self.badge_pool.hide_all()
        self.sync_position_and_raise(force=True)

    def reset_position(self):
        self.custom_offset = None
        self._top_slot_custom_offset = None
        self._trough_custom_offset = None
        self.manual_pos = None
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is not None:
            ctrl.cancel()
        self.drag_active = False
        self._clear_saved_positions_in_cfg()
        self._restore_normal_drag_visuals()
        self.sync_position_and_raise(force=True)

    def _persist_hud_positions_hook(self, positions: dict[str, dict[str, float]]) -> None:
        cb = getattr(self, "on_positions_changed_cb", None)
        if callable(cb):
            try:
                cb(dict(positions))
                return
            except Exception as exc:
                storage_io.log_throttled_error("win_floating_hud.on_positions_changed", exc)
        fallback = hud_badges.get_registered_hud_callback("save_hud_positions")
        if callable(fallback):
            try:
                fallback(dict(positions))
            except Exception as exc:
                storage_io.log_throttled_error("win_floating_hud.save_hud_positions", exc)

    def hide_all_badges(self):
        self._active_badge_specs = []
        self.badge_pool.hide_all()

    def get_diagnostic_context(self) -> dict:
        """供快捷 Issue 反馈模块采集脱敏 HUD / 窗口状态上下文。"""
        rect = self.last_game_rect or (win32_query_game_rect() if IS_WINDOWS else None)
        content_box = hud_badges.compute_game_content_box(rect) if rect else None
        aspect = round(rect[2] / float(rect[3]), 3) if (rect and rect[3] > 0) else None
        st = self._last_state or {}
        return {
            "hud_mode": "diegetic_badges" if self.diegetic_mode else "compact_card",
            "pil_available": self.pil_available,
            "follow_game_focus": self.follow_game_focus,
            "active_view_mode": self._active_view_mode,
            "last_active_view_mode": getattr(self, "_last_visible_view_mode", ""),
            "game_client_size": f"{rect[2]}x{rect[3]}" if rect else "未检测到游戏窗口",
            "game_aspect_ratio": aspect,
            "content_box_size": f"{content_box[2]}x{content_box[3]}" if content_box else None,
            "round": int(st.get("round") or 0),
            "exp_round": int(st.get("exp_round") or 0),
            "round_type": int(st.get("round_type") or 1),
        }

    def _cancel_prewarm_job(self):
        job = getattr(self, "_prewarm_job", None)
        if job is not None:
            self._prewarm_job = None
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _poll_win32_pointer(self) -> bool:
        """Windows 25ms 纯只读指针轮询：游戏前台时检测点击「训练/加训」与 6 选 1「返回」热区并零延迟同步角标。"""
        if self._closing:
            return False
        if (
            not self.user_enabled
            or not self.diegetic_mode
            or self._scene_hidden
            or self.drag_active
            or self._active_view_mode not in ("ycjm01", "weekend_main", "ycjm02")
            or not self.last_game_rect
            or self._last_state is None
        ):
            self._prev_win32_btn1 = False
            return True
        try:
            game_hwnd = self._cached_game_hwnd or win32_find_game_hwnd()
            if not game_hwnd or not win32_is_foreground_in({game_hwnd}):
                self._prev_win32_btn1 = False
                return True
            cur = win32_query_cursor_and_lbutton()
            if cur is None:
                return True
            px, py, btn1 = cur
            if btn1 and not self._prev_win32_btn1:
                if (
                    self._active_view_mode in ("ycjm01", "weekend_main")
                    and not (self._pred_view.is_active() and self._pred_view.target_mode == "ycjm02")
                    and hud_badges.hit_test_train_entry_click(
                        self._active_view_mode,
                        self._last_state,
                        self.last_game_rect,
                        px,
                        py,
                        self.anchors,
                    )
                ):
                    self._trigger_predictive_ycjm02(self._active_view_mode)
                elif self._active_view_mode == "ycjm02" and hud_badges.hit_test_train_back_click(
                    self._active_view_mode,
                    self._last_state,
                    self.last_game_rect,
                    px,
                    py,
                    self.anchors,
                ):
                    self._trigger_predictive_train_back()
                elif (
                    self._active_view_mode == "weekend_main"
                    and not (self._pred_view.is_active() and self._pred_view.target_mode == "weekend_map")
                    and hud_badges.hit_test_weekend_outing_entry_click(
                        self._active_view_mode,
                        self._last_state,
                        self.last_game_rect,
                        px,
                        py,
                        self.anchors,
                    )
                ):
                    self._trigger_predictive_weekend_outing()
                elif (
                    self._active_view_mode in ("weekend_park", "weekend_restaurant", "weekend_map")
                    and hud_badges.hit_test_weekend_back_click(
                        self._active_view_mode,
                        self._last_state,
                        self.last_game_rect,
                        px,
                        py,
                        self.anchors,
                    )
                ):
                    self._trigger_predictive_weekend_back(self._active_view_mode)
            self._prev_win32_btn1 = btn1
        except Exception as exc:
            storage_io.log_throttled_error("win_floating_hud.poll_pointer", exc)
        return True

    def _schedule_prewarm_ycjm02(self, state: dict) -> None:
        """在 ycjm01 / 周六可加训界面空闲帧预热 ycjm02 贴图缓存，消除进训练瞬间的冷渲染卡顿。"""
        if self._closing or not self.diegetic_mode or not self.pil_available or not self.last_game_rect:
            return
        if not hasattr(self.badge_pool, "prewarm_specs"):
            return
        self._cancel_prewarm_job()

        def _do_prewarm():
            self._prewarm_job = None
            if self._closing or not self.diegetic_mode or not self.last_game_rect or self._last_state is None:
                return
            try:
                specs, _ = self._build_badges_for_mode("ycjm02", self._last_state)
                if specs:
                    self.badge_pool.prewarm_specs(specs, self.last_game_rect)
            except Exception as exc:
                storage_io.log_throttled_error("win_floating_hud.prewarm_ycjm02", exc)

        try:
            self._prewarm_job = self.root.after(16, _do_prewarm)
        except Exception:
            self._prewarm_job = None

    def _set_windows_visible(self, show_header: bool, show_body: bool, *, hide_badges: bool = True):
        try:
            if not show_header and hide_badges:
                self.badge_pool.hide_all()
            if show_header:
                if self.root.state() == "withdrawn":
                    self.root.deiconify()
                    self._header_hwnd = win32_apply_overlay_styles(self.root, click_through=False)
                self.root.attributes("-topmost", True)
                if IS_WINDOWS and self._header_hwnd:
                    win32_ensure_topmost(self._header_hwnd)
            else:
                if self.root.state() != "withdrawn":
                    self.root.withdraw()

            if (
                show_header
                and show_body
                and not self.collapsed
                and not self._is_native_slot_mode()
                and not getattr(self, "_using_pill_visual", False)
            ):
                if self.body_win.state() == "withdrawn":
                    self.body_win.deiconify()
                    self._body_hwnd = win32_apply_overlay_styles(self.body_win, click_through=True)
                self.body_win.attributes("-topmost", True)
                if IS_WINDOWS and self._body_hwnd:
                    win32_ensure_topmost(self._body_hwnd)
            else:
                if self.body_win.state() != "withdrawn":
                    self.body_win.withdraw()
            self._is_shown = show_header
        except Exception as exc:
            storage_io.log_throttled_error("win_floating_hud.set_windows_visible", exc)

    def _sync_body_geometry(self, hx: int, hy: int):
        if self._is_native_slot_mode() or getattr(self, "_using_pill_visual", False):
            return
        try:
            self.root.update_idletasks()
            self.body_win.update_idletasks()
            req_hw = max(self.root.winfo_reqwidth(), 360)
            req_bw = self.body_win.winfo_reqwidth()
            hw = max(self.root.winfo_width(), req_hw, req_bw, 360)
            hh = max(self.root.winfo_height(), self.root.winfo_reqheight(), 28)
            bh = max(self.body_win.winfo_reqheight(), 48)
            if abs(self.root.winfo_width() - hw) > 2:
                self.root.geometry(f"{hw}x{hh}+{hx}+{hy}")
            self.body_win.geometry(f"{hw}x{bh}+{hx}+{hy + hh}")
        except Exception:
            pass

    def _clear_tk_image_refs(self) -> None:
        """在主线程销毁 Tk 窗口前释放全部 ImageTk.PhotoImage 引用，防止滞留到子线程 GC 触发 Tcl_AsyncDelete。"""
        for attr in ("_slot_pill_lbl", "_header_avatar_lbl"):
            lbl = getattr(self, attr, None)
            if lbl is not None:
                try:
                    lbl.configure(image="")
                except Exception:
                    pass
        frame = getattr(self, "_equip_strip_frame", None)
        if frame is not None:
            try:
                for child in list(frame.winfo_children()):
                    try:
                        child.destroy()
                    except Exception:
                        pass
            except Exception:
                pass
        self._slot_pill_photo = None
        self._header_avatar_photo = None
        if isinstance(getattr(self, "_equip_strip_photos", None), list):
            self._equip_strip_photos.clear()
        else:
            self._equip_strip_photos = []

    def close_cleanly(self, quit_main_loop: bool = True):
        if self._closing:
            return
        self._closing = True
        self._cancel_deferred_hide()
        self._cancel_pred_timeout()
        self._cancel_prewarm_job()
        self._cancel_drag_anim_job()
        glib = getattr(self, "GLib", None)
        if glib is not None and hasattr(glib, "cancel_all"):
            try:
                glib.cancel_all()
            except Exception:
                pass
        try:
            self.badge_pool.destroy_all()
            try:
                self._live_scan_badge.destroy()
            except Exception:
                pass
        except Exception:
            pass
        # 必须在 root/master destroy 之前在主线程释放所有 PhotoImage，杜绝子线程 GC 析构 Tcl 句柄
        self._clear_tk_image_refs()
        try:
            self.body_win.withdraw()
            self.body_win.destroy()
        except Exception:
            pass
        try:
            self.root.withdraw()
            self.root.update_idletasks()
            if self._owns_root and quit_main_loop:
                self.root.quit()
            self.root.destroy()
        except Exception:
            pass
        gtk = getattr(self, "Gtk", None)
        if gtk is not None and hasattr(gtk, "detach"):
            try:
                gtk.detach()
            except Exception:
                pass

    def _on_header_avatar_char(self, char_id: Optional[int]) -> None:
        self._active_char_id = char_id
        self._refresh_header_avatar_widget()

    def _get_focus_pill_state(self) -> tuple[bool, str, str]:
        cfg = getattr(self, "hud_config", None) or {}
        fc = cfg.get("focus") if isinstance(cfg, dict) else {}
        if not isinstance(fc, dict):
            fc = {}
        raw_st = fc.get("stat")
        is_on = raw_st is not None
        st_id = raw_st if is_on else (fc.get("last_stat") or 101)
        try:
            st_id_i = int(st_id)
        except (TypeError, ValueError):
            st_id_i = 101
        short_1 = game_constants.STAT_SHORT_NAMES.get(st_id_i, "投")
        full_2 = (self.stat_names or game_constants.STAT_NAMES).get(st_id_i, "投射")
        return (is_on, short_1, full_2)

    def _refresh_focus_pill_widget(self) -> None:
        lbl = getattr(self, "_focus_pill_lbl", None)
        if lbl is None:
            return
        try:
            is_on, _short_1, full_2 = self._get_focus_pill_state()
            if is_on:
                lbl.configure(
                    text=f"◆ {full_2}",
                    bg=_WIN_ORANGE,
                    fg="#FFFFFF",
                    highlightbackground=_WIN_BORDER_INK,
                    highlightthickness=1,
                )
                if not lbl.winfo_ismapped():
                    lbl.pack(side="right", padx=(4, 8), pady=3)
            else:
                if lbl.winfo_ismapped():
                    lbl.pack_forget()
        except Exception as exc:
            storage_io.log_throttled_error("win_floating_hud.refresh_focus_pill", exc)

    def _refresh_header_avatar_widget(self) -> None:
        lbl = getattr(self, "_header_avatar_lbl", None)
        if lbl is None:
            return
        if not self.pil_available:
            try:
                lbl.pack_forget()
            except Exception:
                pass
            return
        try:
            av = load_q_avatar_rgba(getattr(self, "_active_char_id", None), size_px=24, ring_width_px=2)
            photo = _pil_rgba_to_tk_photo(av, bg_hex=_WIN_HEADER_BG, master=self.root)
            if photo is not None:
                self._header_avatar_photo = photo
                lbl.configure(image=photo, bg=_WIN_HEADER_BG)
                if not lbl.winfo_ismapped():
                    lbl.pack(side="left", padx=(7, 0), pady=2, before=self.header_text)
                return
        except Exception:
            pass
        try:
            lbl.pack_forget()
        except Exception:
            pass

    def _set_root_transparent_key(self, enabled: bool) -> None:
        want = bool(enabled and IS_WINDOWS)
        if getattr(self, "_transparent_key_active", False) == want:
            return
        self._transparent_key_active = want
        try:
            self.root.attributes("-transparentcolor", _WIN_PILL_KEY if want else "")
        except Exception:
            self._transparent_key_active = False

    def _render_native_slot_pill(self, trough_str: str) -> bool:
        lbl = getattr(self, "_slot_pill_lbl", None)
        if lbl is None or not self.pil_available:
            return False
        try:
            gh = self.last_game_rect[3] if self.last_game_rect else 1080
            is_on, _s1, full_2 = self._get_focus_pill_state()
            focus_badge = f"◆ {full_2}" if is_on else ""
            img = render_trough_pill_rgba(
                trough_str or "HoopCoach｜实时参谋就绪",
                dpi_scale=1.0,
                gh=gh,
                is_bottom=self._uses_bottom_trough(),
                focus_badge=focus_badge,
                char_id=getattr(self, "_active_char_id", None),
                show_avatar=True,
            )
            if IS_WINDOWS:
                photo = _pil_rgba_to_tk_photo(img, transparent_key_hex=_WIN_PILL_KEY, master=self.root)
                bg_c = _WIN_PILL_KEY
            else:
                photo = _pil_rgba_to_tk_photo(img, bg_hex=_WIN_PAPER_BG, master=self.root)
                bg_c = _WIN_PAPER_BG
            if photo is None:
                return False
            self._slot_pill_photo = photo
            lbl.configure(image=photo, bg=bg_c)
            return True
        except Exception as exc:
            storage_io.log_throttled_error("win_floating_hud.render_native_slot_pill", exc)
            return False

    def _rebuild_equip_strip_widget(self) -> None:
        frame = getattr(self, "_equip_strip_frame", None)
        if frame is None:
            return
        for child in list(frame.winfo_children()):
            try:
                child.destroy()
            except Exception:
                pass
        self._equip_strip_photos = []
        items = list(getattr(self, "equip_icons_data", None) or [])
        try:
            frame.pack_forget()
        except Exception:
            pass
        if not items or not self.pil_available:
            return
        try:
            from PIL import Image

            shown = 0
            for item in items[:5]:
                chip = self.tk.Frame(
                    frame,
                    bg="#EEF4FF",
                    highlightbackground="#CBD8F0",
                    highlightthickness=1,
                    padx=3,
                    pady=2,
                )
                chip.pack(side="left", padx=(0, 4), pady=(1, 4))
                icon_path = str(item.get("icon_path") or "")
                if icon_path and os.path.isfile(icon_path):
                    try:
                        with Image.open(icon_path) as im:
                            im_r = im.convert("RGBA").resize((19, 19), Image.Resampling.LANCZOS)
                            ph = _pil_rgba_to_tk_photo(im_r, bg_hex="#EEF4FF", master=self.root)
                            if ph is not None:
                                self._equip_strip_photos.append(ph)
                                self.tk.Label(chip, image=ph, bg="#EEF4FF", bd=0).pack(side="left", padx=(0, 2))
                    except Exception:
                        pass
                nm = str(item.get("name") or "")[:4]
                pref = str(item.get("pref") or "")[:1]
                if item.get("is_borrow"):
                    txt = f"借{nm}"
                    fg = "#047857"
                    wt = "bold"
                elif item.get("active", True):
                    txt = f"{nm}({pref})" if pref else nm
                    fg = _WIN_TEXT_INK
                    wt = "bold"
                else:
                    txt = f"{nm}({pref}·无技)" if pref else f"{nm}(无技)"
                    fg = "#64748B"
                    wt = "normal"
                self.tk.Label(
                    chip,
                    text=txt,
                    bg="#EEF4FF",
                    fg=fg,
                    font=(_WIN_FONT_FAMILY, 8, wt),
                    bd=0,
                ).pack(side="left")
                shown += 1
            if shown > 0:
                frame.pack(fill="x", padx=10, pady=(0, 4))
        except Exception:
            try:
                frame.pack_forget()
            except Exception:
                pass

    def _render_tip_widget(self) -> None:
        div = getattr(self, "_tip_divider", None)
        tip_w = getattr(self, "_tip_text", None)
        if div is None or tip_w is None:
            return
        try:
            div.pack_forget()
            tip_w.pack_forget()
        except Exception:
            pass
        tip_clean = (getattr(self, "tip_markup", "") or "").strip()
        if not tip_clean:
            return
        try:
            self._render_pango_to_text_widget(tip_w, tip_clean, is_header=False, base_pt=9, min_rows=1)
            div.pack(fill="x")
            tip_w.pack(fill="x")
        except Exception:
            pass

    def _render_pango_to_text_widget(
        self,
        widget,
        markup_str: str,
        is_header: bool = False,
        *,
        base_pt: int = 10,
        min_rows: int = 2,
    ):
        widget.configure(state="normal")
        widget.delete("1.0", "end")

        token_re = re.compile(r"(<span\b[^>]*>|</span>|<b>|</b>)", re.I)
        parts = token_re.split(markup_str or "")
        style_stack = [{"fg": _WIN_TEXT_INK, "bold": False, "pt": base_pt}]
        tag_counter = 0

        for part in parts:
            if not part:
                continue
            low = part.lower()
            if low.startswith("<span"):
                cur = dict(style_stack[-1])
                fg_m = re.search(r"foreground=['\"]([^'\"]+)['\"]", part, re.I)
                if fg_m:
                    cur["fg"] = fg_m.group(1)
                if "weight='bold'" in low or 'weight="bold"' in low:
                    cur["bold"] = True
                if "size='x-small'" in low or 'size="x-small"' in low:
                    cur["pt"] = max(8, base_pt - 2)
                elif "size='small'" in low or 'size="small"' in low:
                    cur["pt"] = max(8, base_pt - 1)
                style_stack.append(cur)
            elif low == "</span>":
                if len(style_stack) > 1:
                    style_stack.pop()
            elif low == "<b>":
                cur = dict(style_stack[-1])
                cur["bold"] = True
                style_stack.append(cur)
            elif low == "</b>":
                if len(style_stack) > 1:
                    style_stack.pop()
            else:
                txt = html.unescape(part)
                st = style_stack[-1]
                tag_name = f"t_{tag_counter}"
                tag_counter += 1
                font_spec = (_WIN_FONT_FAMILY, st["pt"], "bold") if st["bold"] else (_WIN_FONT_FAMILY, st["pt"])
                widget.tag_configure(tag_name, foreground=st["fg"], font=font_spec)
                widget.insert("end", txt, (tag_name,))

        if not is_header:
            raw_lines = widget.get("1.0", "end-1c").splitlines()
            est_rows = 0
            for ln in raw_lines:
                est_rows += max(1, (len(ln) + 46) // 48)
            widget.configure(height=max(min_rows, min(24, est_rows)))
        widget.configure(state="disabled")

    def _cancel_drag_anim_job(self):
        job = getattr(self, "_drag_anim_job", None)
        if job is not None:
            self._drag_anim_job = None
            try:
                self.root.after_cancel(job)
            except Exception:
                pass

    def _normal_border_and_bar_colors(self) -> tuple[str, str]:
        if getattr(self, "_using_pill_visual", False):
            bg_k = _WIN_PILL_KEY if IS_WINDOWS else _WIN_PAPER_BG
            return (bg_k, bg_k)
        if self._is_native_slot_mode():
            return (_WIN_BORDER_INK, _WIN_PAPER_BG)
        return (_WIN_BORDER_INK, _WIN_HEADER_BG)

    def _draw_hold_bar(self, progress: float, fill_color: str, track_color: Optional[str] = None) -> None:
        canvas = getattr(self, "_hold_bar_canvas", None)
        if canvas is None:
            return
        try:
            _, normal_bg = self._normal_border_and_bar_colors()
            bg = track_color if track_color is not None else normal_bg
            canvas.configure(bg=bg)
            canvas.delete("all")
            if progress > 0.0:
                w = max(canvas.winfo_width(), self.root.winfo_width(), self.root.winfo_reqwidth(), 220)
                fill_w = max(2, int(round(w * min(1.0, progress))))
                canvas.create_rectangle(0, 0, fill_w, 3, fill=fill_color, outline="")
        except Exception:
            pass

    def _restore_normal_drag_visuals(self) -> None:
        self._drag_visual_mode = "idle"
        self._drag_base_pos = None
        try:
            border_c, bar_bg = self._normal_border_and_bar_colors()
            self.root.configure(bg=border_c)
            self.root.attributes("-alpha", 0.99 if getattr(self, "_using_pill_visual", False) else 0.97)
            self.body_win.attributes("-alpha", 0.96)
            self.header_text.configure(cursor="hand2")
            pill_lbl = getattr(self, "_slot_pill_lbl", None)
            if pill_lbl is not None:
                pill_lbl.configure(cursor="hand2")
            self._draw_hold_bar(0.0, bar_bg, track_color=bar_bg)
        except Exception:
            pass

    def _render_drag_status_header(self, snapped: bool) -> None:
        try:
            if self._uses_pregame_card_visual() and getattr(self, "_using_pill_visual", False):
                if self._render_pregame_card_visual(drag_status="snapped" if snapped else "dragging"):
                    return
            if self._is_native_slot_mode():
                if getattr(self, "_using_pill_visual", False):
                    trough_s = (
                        "已居中｜拖动调位 · 松手自动保存"
                        if snapped
                        else "拖动中｜移至理想位置 · 松手保存"
                    )
                    if self._render_native_slot_pill(trough_s):
                        return
                if snapped:
                    mk = (
                        "<span foreground='#0369A1' weight='bold'>[已居中]</span> "
                        "<span foreground='#101B33' weight='bold'>拖动调位 · 松手自动保存</span>"
                    )
                else:
                    mk = (
                        "<span foreground='#B45309' weight='bold'>[拖动中]</span> "
                        "<span foreground='#101B33' weight='bold'>移至理想位置 · 松手保存</span>"
                    )
            else:
                if snapped:
                    mk = "<span foreground='#0369A1' weight='bold'>◆ 已居中对齐 · 松手自动保存位置</span>"
                else:
                    mk = "<span foreground='#E03A12' weight='bold'>◆ 拖动调位中 · 松手自动保存位置</span>"
            self._render_pango_to_text_widget(self.header_text, mk, is_header=True)
        except Exception:
            pass

    def _apply_drag_visual_frame(self) -> None:
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None:
            return
        vs = ctrl.get_visual_state()
        phase = vs["phase"]
        progress = float(vs["progress"])
        snapped = bool(vs["snapped_center"])
        pop_dy = int(vs["unlock_pop_dy"])

        if phase == "arming":
            self._drag_visual_mode = "arming"
            if progress > 0.0:
                fill_c = "#FF5126" if progress >= 0.78 else "#1B5BFF"
                self._draw_hold_bar(progress, fill_c, track_color="#DCE7FF")
            else:
                _, bar_bg = self._normal_border_and_bar_colors()
                self._draw_hold_bar(0.0, bar_bg, track_color=bar_bg)
        elif phase == "receding":
            self._drag_visual_mode = "receding"
            if progress > 0.0:
                self._draw_hold_bar(progress, "#60A5FA", track_color="#E8F0FE")
            else:
                self._restore_normal_drag_visuals()
        elif phase == "unlocked":
            want_mode = "snapped" if snapped else "unlocked"
            border_c = "#06B6D4" if snapped else ("#FF5126" if self._is_native_slot_mode() else "#1B5BFF")
            try:
                if not getattr(self, "_using_pill_visual", False):
                    self.root.configure(bg=border_c)
                self.root.attributes("-alpha", 0.88)
                self.body_win.attributes("-alpha", 0.84)
                self.header_text.configure(cursor="fleur")
                pill_lbl = getattr(self, "_slot_pill_lbl", None)
                if pill_lbl is not None:
                    pill_lbl.configure(cursor="fleur")
            except Exception:
                pass
            self._draw_hold_bar(1.0, border_c, track_color=border_c)
            if self._drag_visual_mode != want_mode:
                self._drag_visual_mode = want_mode
                self._render_drag_status_header(snapped)
            if self._drag_base_pos is not None:
                bx, by = self._drag_base_pos
                ny = max(0, by + pop_dy)
                try:
                    self.root.geometry(f"+{bx}+{ny}")
                    if not self.collapsed and not self._is_native_slot_mode():
                        self._sync_body_geometry(bx, ny)
                except Exception:
                    pass
        elif phase == "saved_flash":
            if self._drag_visual_mode != "saved_flash":
                self._drag_visual_mode = "saved_flash"
                try:
                    if not getattr(self, "_using_pill_visual", False):
                        self.root.configure(bg="#22c55e")
                    self.root.attributes("-alpha", 0.96 if getattr(self, "_using_pill_visual", False) else 0.94)
                    self.body_win.attributes("-alpha", 0.90)
                    self.header_text.configure(cursor="hand2")
                    pill_lbl = getattr(self, "_slot_pill_lbl", None)
                    if pill_lbl is not None:
                        pill_lbl.configure(cursor="hand2")
                except Exception:
                    pass
            self._draw_hold_bar(float(vs["flash_alpha"]), "#22c55e")
        else:
            if self._drag_visual_mode != "idle":
                self._restore_normal_drag_visuals()

    def _schedule_drag_anim_tick(self) -> None:
        self._cancel_drag_anim_job()
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None or not ctrl.needs_anim_tick() or self._closing:
            return
        try:
            self._drag_anim_job = self.root.after(16, self._on_drag_anim_tick)
        except Exception:
            self._drag_anim_job = None

    def _on_drag_anim_tick(self) -> None:
        self._drag_anim_job = None
        if self._closing:
            return
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None:
            return
        ev = ctrl.tick()
        if ev == "just_unlocked":
            self.drag_active = True
            self._drag_base_pos = (self.root.winfo_x(), self.root.winfo_y())
        elif ev in ("flash_done", "recede_done"):
            self._restore_normal_drag_visuals()
            return
        self._apply_drag_visual_frame()
        if ctrl.needs_anim_tick():
            self._schedule_drag_anim_tick()

    def _hit_test_pregame_pos_pill(self, x_root: int, y_root: int) -> bool:
        if self.collapsed or not self._uses_pregame_card_visual():
            return False
        rect = getattr(self, "_pregame_pos_pill_rect", None)
        if not (isinstance(rect, tuple) and len(rect) == 4):
            return False
        try:
            rx = float(x_root - self.root.winfo_x())
            ry = float(y_root - self.root.winfo_y())
        except Exception:
            return False
        px, py, pw, ph = rect
        pad = 4.0
        return (px - pad <= rx <= px + pw + pad) and (py - pad <= ry <= py + ph + pad)

    def _on_header_press(self, event):
        if self._hit_test_pregame_pos_pill(event.x_root, event.y_root):
            self._pos_pill_pressed = True
            self.drag_active = False
            return "break"
        self._pos_pill_pressed = False
        ctrl = getattr(self, "_drag_ctrl", None)
        wx, wy = self.root.winfo_x(), self.root.winfo_y()
        self.drag_start_root = (event.x_root, event.y_root)
        self.drag_start_win = (wx, wy)
        if ctrl is not None:
            ctrl.begin_press(event.x_root, event.y_root, wx, wy)
            self.drag_active = False
            self._drag_base_pos = (wx, wy)
            self._apply_drag_visual_frame()
            self._schedule_drag_anim_tick()
        else:
            self.drag_active = True
        return "break"

    def _on_header_release(self, event):
        if getattr(self, "_pos_pill_pressed", False):
            self._pos_pill_pressed = False
            if self._hit_test_pregame_pos_pill(event.x_root, event.y_root):
                cb = getattr(self, "on_pregame_pos_cycle_cb", None)
                card = getattr(self, "_last_pregame_card", None)
                cid = int((card or {}).get("char_id") or getattr(self, "_active_char_id", 0) or 0)
                if callable(cb) and cid > 0:
                    try:
                        cb(cid)
                    except Exception as exc:
                        storage_io.log_throttled_error("win_floating_hud.pos_cycle", exc)
            return "break"
        ctrl = getattr(self, "_drag_ctrl", None)
        was_unlocked = ctrl.finish_release() if ctrl is not None else bool(self.drag_active)
        self.drag_active = False
        if was_unlocked:
            bx, by = self._drag_base_pos if self._drag_base_pos is not None else (self.root.winfo_x(), self.root.winfo_y())
            self._drag_base_pos = None
            try:
                self.root.geometry(f"+{bx}+{by}")
            except Exception:
                pass
            native_slot = self._is_native_slot_mode()
            w = max(self.root.winfo_width(), self.root.winfo_reqwidth(), 220 if native_slot else 360)
            h = max(self.root.winfo_height(), self.root.winfo_reqheight(), 28)
            if self.last_game_rect:
                content_rect = hud_badges.compute_game_content_box(self.last_game_rect) or self.last_game_rect
                slot = self._get_active_position_slot(native_slot)
                self._save_slot_position(slot, bx, by, content_rect, w, h)
                # 清掉旧内存像素偏移，统一以归一化 hud_positions 为准
                if native_slot:
                    if self._uses_bottom_trough():
                        self._trough_custom_offset = None
                    else:
                        self._top_slot_custom_offset = None
                else:
                    self.custom_offset = None
            else:
                self.manual_pos = (bx, by)
            if not native_slot:
                self._sync_body_geometry(bx, by)
            # 还原业务顶栏文案并播放松手落锁绿闪
            self._restore_header_after_drag()
            self._apply_drag_visual_frame()
            self._schedule_drag_anim_tick()
        else:
            self._drag_base_pos = None
            if ctrl is not None and ctrl.needs_anim_tick():
                self._apply_drag_visual_frame()
                self._schedule_drag_anim_tick()
            else:
                self._cancel_drag_anim_job()
                self._restore_normal_drag_visuals()
        return "break"

    def _restore_header_after_drag(self) -> None:
        try:
            if self._uses_pregame_card_visual() and getattr(self, "_using_pill_visual", False):
                if self._render_pregame_card_visual(drag_status=""):
                    return
            if self._is_native_slot_mode():
                raw_t = self.trough_markup or "HoopCoach｜实时参谋就绪"
                if getattr(self, "_using_pill_visual", False) and self._render_native_slot_pill(raw_t):
                    return
                if "｜" in raw_t:
                    tag_s, body_s = raw_t.split("｜", 1)
                else:
                    tag_s, body_s = "HoopCoach", hud_badges.strip_markup_to_clean_text(raw_t)
                tag_clean = hud_badges.strip_markup_to_clean_text(tag_s)[:10] or "HoopCoach"
                body_clean = hud_badges.strip_markup_to_clean_text(body_s)[:36]
                slot_mk = (
                    f"<span foreground='#1B5BFF' weight='bold'>[{html.escape(tag_clean)}]</span> "
                    f"<span foreground='#101B33' weight='bold'>{html.escape(body_clean)}</span>"
                )
                self._render_pango_to_text_widget(self.header_text, slot_mk, is_header=True)
            elif self.collapsed:
                self._render_pango_to_text_widget(
                    self.header_text,
                    f"{self.mini_markup}  <span foreground='#526585'>▸</span>",
                    is_header=True,
                )
            else:
                self._render_pango_to_text_widget(
                    self.header_text,
                    getattr(self, "_last_header", "<span weight='bold' foreground='#1B5BFF'>★ HoopCoach · 实时军师</span>"),
                    is_header=True,
                )
        except Exception:
            pass

    def _on_header_motion(self, event):
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is not None:
            state = ctrl.update_pointer(event.x_root, event.y_root)
            if state == "cancelled":
                self.drag_active = False
                self._drag_base_pos = None
                if ctrl.needs_anim_tick():
                    self._apply_drag_visual_frame()
                    self._schedule_drag_anim_tick()
                else:
                    self._cancel_drag_anim_job()
                    self._restore_normal_drag_visuals()
                return "break"
            if state == "just_unlocked":
                self.drag_active = True
                self._drag_base_pos = (self.root.winfo_x(), self.root.winfo_y())
                self._apply_drag_visual_frame()
                return "break"
            if state == "dragging":
                self.drag_active = True
                native_slot = self._is_native_slot_mode()
                hud_w = max(self.root.winfo_width(), self.root.winfo_reqwidth(), 220 if native_slot else 360)
                hud_h = max(self.root.winfo_height(), self.root.winfo_reqheight(), 28)
                content_rect = (
                    hud_badges.compute_game_content_box(self.last_game_rect) or self.last_game_rect
                    if self.last_game_rect
                    else None
                )
                nx, ny, _snapped = ctrl.compute_drag_pos(
                    event.x_root,
                    event.y_root,
                    content_rect,
                    hud_w,
                    hud_h,
                    min_y_pad=4,
                )
                self._drag_base_pos = (nx, ny)
                vs = ctrl.get_visual_state()
                draw_y = max(0, ny + int(vs["unlock_pop_dy"]))
                self.root.geometry(f"+{nx}+{draw_y}")
                if not self.collapsed and not native_slot:
                    self._sync_body_geometry(nx, draw_y)
                self._apply_drag_visual_frame()
            return "break"
        if self.drag_active:
            dx = event.x_root - self.drag_start_root[0]
            dy = event.y_root - self.drag_start_root[1]
            nx = max(0, self.drag_start_win[0] + dx)
            ny = max(0, self.drag_start_win[1] + dy)
            self.root.geometry(f"+{nx}+{ny}")
            if not self.collapsed and not self._is_native_slot_mode():
                self._sync_body_geometry(nx, ny)
        return "break"

    def _on_header_right_click(self, event):
        # 选人配装卡跨位状态下，右键点胶囊一键复原原生位置；其余场景维持原有折叠/展开行为
        if (
            event is not None
            and getattr(self, "pil_available", False)
            and self._uses_pregame_card_visual()
            and not getattr(self, "collapsed", False)
        ):
            card = getattr(self, "_last_pregame_card", None)
            is_cross = bool(isinstance(card, dict) and card.get("is_cross_pos"))
            if is_cross and self._hit_test_pregame_pos_pill(event.x_root, event.y_root):
                cb = getattr(self, "on_pregame_pos_reset_cb", None)
                cid = int((card or {}).get("char_id") or getattr(self, "_active_char_id", 0) or 0)
                if callable(cb) and cid > 0:
                    try:
                        cb(cid)
                    except Exception as exc:
                        storage_io.log_throttled_error("win_floating_hud.pos_reset", exc)
                return "break"
        # 切换「贴身角标 / 紧凑浮窗」风格收归控制台；浮窗右键用于选人配装卡/紧凑卡折叠成单行胶囊与展开
        if not self._is_native_slot_mode():
            self.collapsed = not self.collapsed
            self._apply_current_markup()
        return "break"

    def sync_position_and_raise(self, force=False, sync_badges: Optional[bool] = None):
        if self._closing:
            return False
        drag_ctrl = getattr(self, "_drag_ctrl", None)
        if self.drag_active or (drag_ctrl is not None and (drag_ctrl.is_arming() or drag_ctrl.is_unlocked())):
            return True

        game_hwnd = win32_find_game_hwnd() if IS_WINDOWS else 0
        self._cached_game_hwnd = game_hwnd
        rect = win32_query_game_rect(hwnd=game_hwnd) if game_hwnd else None
        now_mono = time.monotonic()
        last_topmost_ts = float(getattr(self, "_last_topmost_ts", 0.0) or 0.0)
        topmost_due = bool(force or last_topmost_ts <= 0.0 or (now_mono - last_topmost_ts >= 1.8))

        # 独立同步游戏内顶部「跟拍 HUD 胶囊」（即使当前在笔记页/器材库等 _scene_hidden 画面也能实时提示！）
        # Z 序保活延后到本拍主窗/角标池置顶之后，避免 win32_ensure_topmost(header) 反向压盖跟拍胶囊
        self._sync_live_scan_overlay(game_hwnd, rect, force=force, raise_badge=False)

        # 守护自愈（对齐 Linux 端）：若底层 state 真实视图模式与当前 HUD 缓存模式/显隐失步（如进训练切场景跨批次落盘后），立即自动重刷拉回
        if (
            not force
            and not getattr(self, "_in_scene_refresh", False)
            and self._last_state is not None
        ):
            live_mode = self._resolve_effective_view_mode(
                self._compute_view_mode(self._last_state),
                self._last_state,
            )
            need_hidden_heal = (
                live_mode == "hidden"
                and not self._scene_hidden
                and getattr(self, "_pending_hide_job", None) is None
            )
            need_visible_heal = (
                live_mode != "hidden"
                and self._scene_hidden
                and not getattr(self, "_scene_suppressed_by_config", False)
            )
            if live_mode != self._active_view_mode or need_hidden_heal or need_visible_heal:
                self.refresh_scene_overlay(self._last_state)
                return True

        # 1. 用户关闭或过场隐身 → 全隐藏（含角标池）
        if not self.user_enabled or self._scene_hidden:
            self._set_windows_visible(False, False)
            if self.user_enabled:
                self._raise_live_scan_badge_if_needed(force=force)
            else:
                self._last_scan_topmost_ts = 0.0
            return True

        # 2. 仅游戏在前台时显示
        if IS_WINDOWS and self.follow_game_focus:
            if not game_hwnd or not rect:
                self._set_windows_visible(False, False)
                return True
            allowed = {game_hwnd}
            if self._header_hwnd:
                allowed.add(self._header_hwnd)
            if self._body_hwnd:
                allowed.add(self._body_hwnd)
            allowed.update(self.badge_pool.get_hwnds())
            if self._live_scan_badge.hwnd:
                allowed.add(self._live_scan_badge.hwnd)
            if not win32_is_foreground_in(allowed):
                self._set_windows_visible(False, False)
                return True

        native_slot = self._is_native_slot_mode()
        trough_only_hidden = bool(native_slot and getattr(self, "_trough_hidden", False))
        was_shown = self._is_shown
        if trough_only_hidden:
            self._set_windows_visible(False, False, hide_badges=False)
        else:
            self._set_windows_visible(True, (not self.collapsed) and (not native_slot))

        prev_rect = self.last_game_rect
        moved = False
        target_x, target_y = self.root.winfo_x(), self.root.winfo_y()
        if trough_only_hidden:
            if rect:
                self.last_game_rect = rect
        else:
            self.root.update_idletasks()
            hud_w = max(self.root.winfo_reqwidth(), 220 if native_slot else 360)
            hud_h = max(self.root.winfo_reqheight(), 28)

            if rect:
                self.last_game_rect = rect
                content_rect = hud_badges.compute_game_content_box(rect) or rect
                gx, gy, gw, gh = content_rect
                slot_key = self._get_active_position_slot(native_slot)
                saved_xy = self._resolve_saved_slot_xy(slot_key, content_rect, hud_w, hud_h, min_y_pad=4)
                if native_slot:
                    use_bot = self._uses_bottom_trough()
                    cust_off = self._trough_custom_offset if use_bot else self._top_slot_custom_offset
                    if cust_off is not None:
                        target_x = max(0, gx + cust_off[0])
                        target_y = max(0, gy + cust_off[1])
                    elif saved_xy is not None:
                        target_x, target_y = saved_xy
                    elif use_bot:
                        tr_cfg = self.anchors.get("bottom_trough", {"rx": 0.500, "ry": 0.915})
                        cx = int(gx + gw * float(tr_cfg.get("rx", 0.500)))
                        cy = int(gy + gh * float(tr_cfg.get("ry", 0.915)))
                        min_x = gx + 8
                        max_x = max(min_x, gx + gw - hud_w - 8)
                        target_x = max(min_x, min(max_x, cx - hud_w // 2))
                        target_y = max(gy + 4, min(gy + gh - hud_h - 4, cy - hud_h // 2))
                    else:
                        ts_cfg = self.anchors.get("top_bar_slot", {"rx": 0.500, "ry": 0.095})
                        cx = int(gx + gw * float(ts_cfg.get("rx", 0.500)))
                        cy = int(gy + gh * float(ts_cfg.get("ry", 0.095)))
                        min_x = gx + 8
                        max_x = max(min_x, gx + gw - hud_w - 8)
                        target_x = max(min_x, min(max_x, cx - hud_w // 2))
                        target_y = max(gy + 4, min(gy + gh - hud_h - 4, cy - hud_h // 2))
                else:
                    if self.custom_offset is not None:
                        margin_r, margin_t = self.custom_offset
                        target_x = max(0, gx + gw - hud_w - margin_r)
                        target_y = max(0, gy + margin_t)
                    elif saved_xy is not None:
                        target_x, target_y = saved_xy
                    elif self._active_view_mode == "initactor":
                        min_x = gx + 8
                        max_x = max(min_x, gx + gw - hud_w - 8)
                        target_x = max(min_x, min(max_x, gx + (gw - hud_w) // 2))
                        target_y = self._compute_initactor_default_y(
                            content_rect,
                            hud_h,
                            base_y=max(0, gy + 12),
                        )
                    else:
                        margin_r, margin_t = (14, 12)
                        target_x = max(0, gx + gw - hud_w - margin_r)
                        target_y = max(0, gy + margin_t)
                if force or abs(self.root.winfo_x() - target_x) > 3 or abs(self.root.winfo_y() - target_y) > 3:
                    self.root.geometry(f"+{target_x}+{target_y}")
                    moved = True
            elif force and self.manual_pos is None:
                sw = self.root.winfo_screenwidth()
                if self._active_view_mode == "initactor" or native_slot:
                    target_x = max(0, (sw - hud_w) // 2)
                else:
                    target_x = max(0, sw - hud_w - 30)
                target_y = 96 if native_slot else 40
                self.root.geometry(f"+{target_x}+{target_y}")
                moved = True

        if native_slot:
            if sync_badges is False:
                pass
            elif rect and self._active_badge_specs:
                need_reapply = (
                    force
                    or (not was_shown and not trough_only_hidden)
                    or rect != prev_rect
                    or bool(sync_badges)
                    or any(
                        not w._visible
                        for w in self.badge_pool.windows[: len(self._active_badge_specs)]
                    )
                )
                if need_reapply:
                    self.badge_pool.apply_specs(self._active_badge_specs, rect)
                    self._last_topmost_ts = now_mono
                elif topmost_due or moved:
                    # 场景切换（如进入训练 ycjm02）时游戏窗口可能压盖分层角标，按 1.8s 低频兜底保活 HWND_TOPMOST
                    self.badge_pool.ensure_topmost()
                    self._last_topmost_ts = now_mono
            else:
                self.badge_pool.hide_all()
        else:
            self.badge_pool.hide_all()
            if not self.collapsed and (force or moved):
                self._sync_body_geometry(target_x, target_y)
        self._raise_live_scan_badge_if_needed(force=bool(force or moved or (not was_shown)))
        return True

    def _update_header(self, header_markup: str):
        self._last_header = header_markup
        if not self.collapsed and not self._is_native_slot_mode():
            self._render_pango_to_text_widget(self.header_text, header_markup, is_header=True)

    def _apply_current_markup(self, sync_badges: Optional[bool] = True):
        ribbon = getattr(self, "_ribbon_frame", None)
        pill_lbl = getattr(self, "_slot_pill_lbl", None)
        card_row = getattr(self, "_card_header_row", None)
        if self._is_native_slot_mode():
            if getattr(self, "_trough_hidden", False):
                self._set_windows_visible(False, False, hide_badges=False)
                if sync_badges is not False:
                    self.sync_position_and_raise(force=False, sync_badges=sync_badges)
                return
            raw_t = self.trough_markup or "HoopCoach｜实时参谋就绪"
            rendered_pill = self._render_native_slot_pill(raw_t)
            self._using_pill_visual = rendered_pill
            if rendered_pill and pill_lbl is not None:
                self._set_root_transparent_key(True)
                bg_k = _WIN_PILL_KEY if IS_WINDOWS else _WIN_PAPER_BG
                self.root.configure(bg=bg_k)
                self.root.attributes("-alpha", 0.99)
                if ribbon is not None:
                    ribbon.pack_forget()
                self.header_inner.configure(bg=bg_k)
                self.header_inner.pack_configure(padx=0, pady=0)
                if card_row is not None:
                    card_row.pack_forget()
                pill_lbl.pack(side="top")
                if getattr(self, "_drag_visual_mode", "idle") == "idle":
                    self._draw_hold_bar(0.0, bg_k, track_color=bg_k)
            else:
                self._set_root_transparent_key(False)
                self.root.configure(bg=_WIN_BORDER_INK)
                self.root.attributes("-alpha", 0.97)
                if ribbon is not None:
                    ribbon.pack_forget()
                self.header_inner.configure(bg=_WIN_PAPER_BG)
                self.header_inner.pack_configure(padx=2, pady=2)
                if pill_lbl is not None:
                    pill_lbl.pack_forget()
                if card_row is not None and not card_row.winfo_ismapped():
                    card_row.pack(fill="x", expand=True)
                self.header_text.configure(bg=_WIN_PAPER_BG, fg=_WIN_TEXT_INK, width=36)
                if getattr(self, "_drag_visual_mode", "idle") == "idle":
                    self._draw_hold_bar(0.0, _WIN_PAPER_BG, track_color=_WIN_PAPER_BG)
                if "｜" in raw_t:
                    tag_s, body_s = raw_t.split("｜", 1)
                else:
                    tag_s, body_s = "HoopCoach", hud_badges.strip_markup_to_clean_text(raw_t)
                tag_clean = hud_badges.strip_markup_to_clean_text(tag_s)[:10] or "HoopCoach"
                body_clean = hud_badges.strip_markup_to_clean_text(body_s)[:36]
                slot_mk = (
                    f"<span foreground='#1B5BFF' weight='bold'>[{html.escape(tag_clean)}]</span> "
                    f"<span foreground='#101B33' weight='bold'>{html.escape(body_clean)}</span>"
                )
                est_w = max(24, min(52, len(tag_clean) * 2 + len(body_clean) * 2 + 4))
                self.header_text.configure(width=est_w)
                self._render_pango_to_text_widget(self.header_text, slot_mk, is_header=True)
                self._refresh_header_avatar_widget()
                self._refresh_focus_pill_widget()
            self._set_windows_visible(self._is_shown, False)
        elif self._uses_pregame_card_visual() and pill_lbl is not None and self._render_pregame_card_visual():
            # 选人配装卡（2× 超采样抗锯齿漫画贴纸风，与训练顶栏胶囊 100% 同源，右键可折成单行胶囊）
            self._using_pill_visual = True
            self._set_root_transparent_key(True)
            bg_k = _WIN_PILL_KEY if IS_WINDOWS else _WIN_PAPER_BG
            self.root.configure(bg=bg_k)
            self.root.attributes("-alpha", 0.99)
            if ribbon is not None:
                ribbon.pack_forget()
            self.header_inner.configure(bg=bg_k)
            self.header_inner.pack_configure(padx=0, pady=0)
            if card_row is not None:
                card_row.pack_forget()
            if not pill_lbl.winfo_ismapped():
                pill_lbl.pack(side="top")
            if getattr(self, "_drag_visual_mode", "idle") == "idle":
                self._draw_hold_bar(0.0, bg_k, track_color=bg_k)
            self._set_windows_visible(self._is_shown, False)
        else:
            self._using_pill_visual = False
            self._set_root_transparent_key(False)
            self.root.configure(bg=_WIN_BORDER_INK)
            self.root.attributes("-alpha", 0.97)
            self.body_win.configure(bg=_WIN_BORDER_INK)
            self.body_win.attributes("-alpha", 0.96)
            if pill_lbl is not None:
                pill_lbl.pack_forget()
            if ribbon is not None and not ribbon.winfo_ismapped():
                ribbon.pack(fill="x", padx=2, pady=(2, 0), before=self.header_inner)
            self.header_inner.configure(bg=_WIN_HEADER_BG)
            self.header_inner.pack_configure(padx=2, pady=(0, 1))
            if card_row is not None and not card_row.winfo_ismapped():
                card_row.pack(fill="x", expand=True)
            self.header_text.configure(bg=_WIN_HEADER_BG, fg=_WIN_TEXT_INK, width=54)
            self._refresh_header_avatar_widget()
            self._refresh_focus_pill_widget()
            if getattr(self, "_drag_visual_mode", "idle") == "idle":
                self._draw_hold_bar(0.0, _WIN_HEADER_BG, track_color=_WIN_HEADER_BG)
            if self.collapsed:
                self._render_pango_to_text_widget(
                    self.header_text,
                    f"{self.mini_markup}  <span foreground='#526585'>▸</span>",
                    is_header=True,
                )
                self._set_windows_visible(self._is_shown, False)
            else:
                self._render_pango_to_text_widget(
                    self.header_text,
                    getattr(self, "_last_header", "<span weight='bold' foreground='#1B5BFF'>★ HoopCoach · 实时军师</span>"),
                    is_header=True,
                )
                self._render_pango_to_text_widget(self.body_text, self.full_markup, is_header=False)
                self._rebuild_equip_strip_widget()
                self._render_tip_widget()
        self.sync_position_and_raise(force=True, sync_badges=sync_badges)

    def set_markup(
        self,
        markup_str: str,
        mini_summary: str = None,
        equip_icons: list = None,
        tip_markup: str = "",
        sync_badges: bool = False,
    ):
        self.full_markup = markup_str
        self.tip_markup = tip_markup or ""
        self.equip_icons_data = list(equip_icons) if equip_icons else []
        if mini_summary:
            self.mini_markup = mini_summary
        self._apply_current_markup(sync_badges=sync_badges)
