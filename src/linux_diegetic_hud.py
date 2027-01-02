#!/usr/bin/env python3
"""
linux_diegetic_hud.py — Linux GTK3/Cairo 贴身角标池 (BadgePillWindow)、顶栏悬浮窗 (FloatingHUD) 与实时监听主循环 (watch_live)。
单向分层 L3e：继承 HUDControllerBase，复用 coach_catalogs / edu_state_machine / ev_engine / run_replayer。
"""

from __future__ import annotations

import atexit
import faulthandler
import glob
import html
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import traceback
from typing import Optional

import crowd_dict
import http_scorer_client
import storage_io
from coach_catalogs import (
    BASE_DIR,
    HUD_CONFIG_FILE,
    HUD_FALLBACK_LOG,
    HUD_PID_FILE,
    HUD_RECOMMENDATION_SPECS,
    SHARED_TEMPLATE_NO_PERSIST_TYPES,
    STAT_NAMES,
    STORE_ITEM_CATALOG,
    SafeOutputStream,
    get_effective_hud_config_file,
    get_effective_log_dir,
    get_strategy_meta,
    is_hud_rec_enabled,
    load_event_db,
    load_hud_config,
    load_strategy,
    load_ui_anchor_coords,
    normalize_focus_dict,
    normalize_skill_mode,
    normalize_strategy_name,
    resolve_strategy_name,
    save_event_db,
    save_hud_config,
)
from edu_log_parser import (
    RoleIdentityTracker,
    apply_facility_book_purchase,
    extract_complete_edu_model_token,
    parse_train_cmd_block,
)
from edu_state_machine import (
    apply_load_story_event,
    apply_unlock_edu_currency_line,
    compute_active_hud_view_mode,
    get_ps_max,
    has_weekday_outing,
    infer_exp_round,
    is_in_weekday_special_gasha,
    make_initial_state,
    replay_ui_state_from_text,
    update_state_from_token,
    update_ui_state_from_line,
)
from equipment_advisor import check_lineup_and_equip_synergy
from ev_engine import (
    build_account_pace_prior_table,
    classify_shared_story_event,
    evaluate_story_event,
    evaluate_weekend_and_shop,
    extract_weekday_shop_badge,
    extract_weekday_shop_items,
    format_hud_turn_header,
    format_weekday_hud_tips,
    format_weekday_shop_tip,
    get_whistle_step,
    score_training_turn,
)
from hud_badges import (
    ACCENT_PALETTES as SHARED_ACCENT_PALETTES,
    DEFAULT_HUD_ANCHORS,
    HUD_CHAMPION_GOLD_RGB,
    HUD_INK_STROKE_RGBA,
    HUD_PAPER_RGB,
    HUD_SHADOW_RGBA,
    HUD_SKY_BLUE_RGB,
    HUD_TEXT_INK,
    PREDICT_YCJM02_TIMEOUT_SEC,
    STORE_ITEM_RARITY_PALETTES,
    PredictiveViewState,
    build_badges_for_mode as shared_build_badges_for_mode,
    build_live_scan_badge_specs,
    build_predictive_state_token,
    build_profile_switch_notice_payload,
    compute_badge_position,
    compute_game_content_box,
    extract_active_char_id,
    format_six_stats_strip,
    hit_test_train_back_click,
    hit_test_train_entry_click,
    hit_test_weekend_back_click,
    hit_test_weekend_outing_entry_click,
    layout_badge_row_positions,
    read_active_live_scan_hud_state,
    register_hud_badge_callbacks,
    resolve_badge_markups,
    resolve_q_avatar_path,
    split_legacy_markup,
    truncate_badge_label,
)
register_hud_badge_callbacks(
    get_overlay_store_items_fn=crowd_dict.get_overlay_store_items_map,
    lookup_verified_override_fn=crowd_dict.lookup_verified_override,
    lookup_overlay_wish_task_fn=crowd_dict.lookup_overlay_wish_task,
    lookup_overlay_wish_guide_fn=crowd_dict.lookup_overlay_wish_guide,
)
from hud_controller_base import HUDControllerBase, HoldToDragController
import profile_store
from linux_focus_tracker import LinuxGameFocusTracker
from note_advisor import (
    capture_game_screenshot,
    cycle_char_pregame_target_pos,
    format_character_note_advice_hud_markup,
    format_character_note_advice_terminal,
    get_char_pregame_target_pos,
    get_pregame_target_pos_file,
    load_live_note_borrow_quota,
    load_static_db as load_note_static_db,
    normalize_pos_code,
    recommend_notes_for_character,
    scan_notes_from_screen,
    screenshot_diff_score,
    set_char_pregame_target_pos,
    sync_note_and_actor_pool,
)
from platform_compat import IS_WINDOWS
from run_replayer import collect_current_run_segments, print_weekend_advice
from screen_capture import query_game_window_display_and_xid, query_game_window_xid
from skill_advisor import (
    evaluate_skill_choices,
    get_char_role_tags,
    has_experimental_skill_learner,
    has_unknown_skills,
    learn_unknown_skills_from_window_async,
    register_overlay_skill_provider,
    register_staging_skill_provider,
    register_unknown_skill_learner,
)
register_overlay_skill_provider(crowd_dict.lookup_overlay_skill_override)
from win_floating_hud import WindowsFloatingHUD

_RUN_SETTLED_CALLBACK = None


def _resolve_active_note_pool_file(base_dir: Optional[str] = None) -> str:
    """动态解析当前激活账号的 note_pool.json 路径（禁止在模块/启动期冻结路径）。"""
    return profile_store.get_note_pool_path(base_dir=base_dir or BASE_DIR)


def _get_active_profile_revision_safe(base_dir: Optional[str] = None) -> int:
    try:
        return int(profile_store.get_profile_revision(base_dir=base_dir or BASE_DIR))
    except Exception:
        return -1


def register_run_settled_callback(callback) -> None:
    """注册育成结算完成后的可选回调（避免 live_coach 反向导入 analyzer）。"""
    global _RUN_SETTLED_CALLBACK
    _RUN_SETTLED_CALLBACK = callback if callable(callback) else None


def get_run_settled_callback():
    return _RUN_SETTLED_CALLBACK


_SafeOutputStream = SafeOutputStream
_apply_facility_book_purchase = apply_facility_book_purchase
_collect_current_run_segments = collect_current_run_segments
_normalize_focus_dict = normalize_focus_dict
_normalize_skill_mode = normalize_skill_mode


def _sync_gdk_process_updates(gdk_win) -> bool:
    """在 opacity=0 离屏/隐身态下同步提交 Cairo 重绘到 X11 backing store，消除 1~2 帧复显延迟。"""
    if gdk_win is None or not hasattr(gdk_win, "process_updates"):
        return False
    try:
        _w = sys.modules.get("warnings")
        if _w is not None:
            with _w.catch_warnings():
                _w.simplefilter("ignore", DeprecationWarning)
                gdk_win.process_updates(True)
        else:
            gdk_win.process_updates(True)
        return True
    except Exception:
        return False


class BadgePillWindow:
    """
    轻量级单枚按钮贴身徽章微窗 (Gtk.WindowType.POPUP · 风格B 清爽奶白斜切章)：
    - 复刻游戏左上角『7天 | 赢得比赛』与『休息』按钮视觉语言：奶白底板 #F8FCFF + 左侧斜切色块 + 深藏青粗黑体字 + 可选底部指向尖角
    - 自适应紧贴文字尺寸（绝不创建全屏 RGBA 大窗，100% 保护 275Hz Direct Scanout 帧率）
    - 空 cairo.Region 实现 100% 鼠标点击穿透
    """

    ACCENT_PALETTES = SHARED_ACCENT_PALETTES

    def __init__(self, Gtk, Gdk, cairo, Pango, gdk_display):
        import gi
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import GLib, PangoCairo

        self.Gtk = Gtk
        self.Gdk = Gdk
        self.GLib = GLib
        self.cairo = cairo
        self.Pango = Pango
        self.PangoCairo = PangoCairo
        self._gdk_display = gdk_display
        self.style_key = "best"
        self._item_rarity = ""
        self._left_markup = ""
        self._right_markup = ""
        self._with_tail = False
        self._font_pt = 13.5
        self._card_geom = (120, 32, 48, 20, 20, 0)
        self._render_sig = None
        self._drawn_sig = None
        self._drawn_size: Optional[tuple[int, int]] = None
        self._visible = False
        self._visible_opacity = 0.0
        self._closing = False
        self._last_pos: Optional[tuple[int, int]] = None
        self._last_size: Optional[tuple[int, int]] = None
        self._pending_reveal = False
        self._reveal_src_id = None

        self.win = Gtk.Window(type=Gtk.WindowType.POPUP)
        self.win.set_title("LQSNBadgePill")
        self.win.set_keep_above(True)
        self.win.set_accept_focus(False)
        self.win.set_focus_on_map(False)
        self.win.set_decorated(False)
        self.win.set_resizable(False)
        self.win.set_app_paintable(True)

        screen = self.win.get_screen()
        visual = screen.get_rgba_visual() if screen else None
        if visual and screen.is_composited():
            self.win.set_visual(visual)

        self.canvas = Gtk.DrawingArea()
        self.canvas.show()
        self.win.add(self.canvas)

        self.win.connect("draw", self._on_draw)
        self.win.connect("delete-event", lambda *_a: True)
        self.win.connect("realize", self._apply_click_through)
        self.win.connect("size-allocate", self._apply_click_through)
        self.Gtk.Widget.set_opacity(self.win, 0.0)
        self.win.move(-8192, -8192)

    def _apply_click_through(self, *_args):
        if self._closing:
            return
        gdk_win = self.win.get_window()
        if not gdk_win:
            return
        empty_reg = self.cairo.Region(self.cairo.RectangleInt(0, 0, 0, 0))
        if self._gdk_display:
            self._gdk_display.error_trap_push()
        try:
            gdk_win.input_shape_combine_region(empty_reg, 0, 0)
        finally:
            if self._gdk_display:
                self._gdk_display.error_trap_pop_ignored()

    def _measure_size(self) -> tuple[int, int]:
        """仅测量文字尺寸并更新 _card_geom，不提前 resize 窗口，避免在旧坐标先拉伸再移动引发瞬移漂移。"""
        surf = self.cairo.ImageSurface(self.cairo.FORMAT_ARGB32, 8, 8)
        cr = self.cairo.Context(surf)
        weight_l = "Black" if self.style_key == "best" else "Bold"
        weight_r = "Black" if self.style_key == "best" else "Bold"

        lay_l = self.PangoCairo.create_layout(cr)
        lay_l.set_font_description(self.Pango.FontDescription(f"Noto Sans CJK SC {weight_l} {self._font_pt:.1f}"))
        lay_l.set_markup(self._left_markup, -1)
        _, log_l = lay_l.get_pixel_extents()

        has_right = bool(self._right_markup.strip())
        if has_right:
            lay_r = self.PangoCairo.create_layout(cr)
            lay_r.set_font_description(self.Pango.FontDescription(f"Noto Sans CJK SC {weight_r} {self._font_pt:.1f}"))
            lay_r.set_markup(self._right_markup, -1)
            _, log_r = lay_r.get_pixel_extents()
            rw, rh = log_r.width, log_r.height
        else:
            rw, rh = 0, 0

        lw, lh = log_l.width, log_l.height
        pad_l_x = max(10, round(self._font_pt * 0.82))
        slant = max(8, round(self._font_pt * 0.65)) if has_right else 0
        pad_r_x = max(11, round(self._font_pt * 0.92)) if has_right else pad_l_x
        pad_y = max(5, round(self._font_pt * 0.38))

        card_h = max(lh, rh) + pad_y * 2
        if has_right:
            left_w = int(lw + pad_l_x * 2 + slant * 0.5)
            card_w = int(left_w + rw + pad_r_x + 5)
        else:
            left_w = int(lw + pad_l_x * 2)
            card_w = left_w

        tail_h = 6 if self._with_tail else 0
        # 预留四周透明描边 + 2px 轻硬偏移阴影余量，确保圆角与底部尖角 100% 不被窗口裁剪
        win_w = max(40, card_w + 8)
        win_h = max(24, card_h + tail_h + 8)
        self._card_geom = (card_w, card_h, left_w, lh, rh, tail_h, pad_l_x, slant, has_right)
        return win_w, win_h

    def _cancel_reveal_timer(self):
        src_id = getattr(self, "_reveal_src_id", None)
        if src_id is not None:
            self._reveal_src_id = None
            try:
                self.GLib.source_remove(src_id)
            except Exception:
                pass

    def _reveal_if_pending(self):
        self._reveal_src_id = None
        if self._closing or not self._visible:
            self._pending_reveal = False
            return False
        if self._pending_reveal:
            self._pending_reveal = False
            if self._gdk_display:
                self._gdk_display.error_trap_push()
            try:
                self.Gtk.Widget.set_opacity(self.win, 1.0)
                self._visible_opacity = 1.0
                gdk_win = self.win.get_window()
                if gdk_win:
                    gdk_win.raise_()
                if self._gdk_display:
                    self._gdk_display.flush()
            finally:
                if self._gdk_display:
                    self._gdk_display.error_trap_pop_ignored()
        return False

    def _on_draw(self, widget, cr):
        cr.set_operator(self.cairo.OPERATOR_CLEAR)
        cr.paint()
        if self._closing or not self._visible:
            return True
        cr.set_operator(self.cairo.OPERATOR_OVER)
        import math

        card_w, card_h, left_w, lh, rh, tail_h, pad_l_x, slant, has_right = self._card_geom
        x0, y0 = 2.5, 2.5
        rad = min(9.5, card_h / 2.0)
        tail_w = 12.0
        tail_x = x0 + card_w * 0.5

        def _card_path(ox: float, oy: float):
            r = min(rad, card_w / 2.0, card_h / 2.0)
            cr.new_sub_path()
            cr.arc(ox + card_w - r, oy + r, r, -math.pi / 2, 0)
            cr.arc(ox + card_w - r, oy + card_h - r, r, 0, math.pi / 2)
            if tail_h > 0:
                tx0 = max(ox + r + 3, min(ox + card_w - r - tail_w - 3, ox + card_w * 0.5 - tail_w / 2.0))
                tx1 = tx0 + tail_w
                cr.line_to(tx1, oy + card_h)
                cr.line_to((tx0 + tx1) * 0.5, oy + card_h + tail_h)
                cr.line_to(tx0, oy + card_h)
            cr.arc(ox + r, oy + card_h - r, r, math.pi / 2, math.pi)
            cr.arc(ox + r, oy + r, r, math.pi, 3 * math.pi / 2)
            cr.close_path()

        pal = self.ACCENT_PALETTES.get(self.style_key, self.ACCENT_PALETTES["second"])
        g_top, g_bot, border_rgba, _, _ = pal
        r_pal = STORE_ITEM_RARITY_PALETTES.get(self._item_rarity) if has_right else None

        # 1. 轻巧 2px 硬偏移漫画贴纸阴影 (#142342)
        cr.save()
        _card_path(x0 + 2.0, y0 + 2.0)
        cr.set_source_rgba(*HUD_SHADOW_RGBA)
        cr.fill()
        cr.restore()

        # 2. 画纸奶白主体底板（保持统一奶白底，不与左侧行动色块撞色）
        _card_path(x0, y0)
        cr.set_source_rgba(HUD_PAPER_RGB[0], HUD_PAPER_RGB[1], HUD_PAPER_RGB[2], 0.99)
        cr.fill_preserve()

        # 3. 左侧热血斜切渐变色块 + 冠军金/天蓝斜切饰条 + 右端极淡斜向速度线
        cr.save()
        cr.clip()
        cr.new_path()
        slant_top_x = x0 + left_w + slant * 0.5
        slant_bot_x = x0 + left_w - slant * 0.5
        if has_right:
            cr.move_to(x0 - 2, y0 - 2)
            cr.line_to(slant_top_x, y0 - 2)
            cr.line_to(slant_bot_x, y0 + card_h + tail_h + 2)
            cr.line_to(x0 - 2, y0 + card_h + tail_h + 2)
        else:
            cr.rectangle(x0 - 2, y0 - 2, card_w + 4, card_h + tail_h + 4)
        cr.close_path()
        grad = self.cairo.LinearGradient(0, y0, 0, y0 + card_h)
        grad.add_color_stop_rgb(0.0, *g_top)
        grad.add_color_stop_rgb(1.0, *g_bot)
        cr.set_source(grad)
        cr.fill()

        if has_right and self.style_key in ("best", "second"):
            trim_w = 3.2 if self.style_key == "best" else 2.0
            trim_rgb = HUD_CHAMPION_GOLD_RGB if self.style_key == "best" else HUD_SKY_BLUE_RGB
            cr.new_path()
            cr.move_to(slant_top_x - 0.5, y0 - 2)
            cr.line_to(slant_top_x + trim_w, y0 - 2)
            cr.line_to(slant_bot_x + trim_w, y0 + card_h + tail_h + 2)
            cr.line_to(slant_bot_x - 0.5, y0 + card_h + tail_h + 2)
            cr.close_path()
            cr.set_source_rgba(trim_rgb[0], trim_rgb[1], trim_rgb[2], 0.96)
            cr.fill()

        if has_right and r_pal is not None:
            bar_h = 3.0
            ac_rgb = r_pal["accent_rgb"]
            cr.new_path()
            cr.move_to(slant_bot_x - 1.0, y0 + card_h - bar_h)
            cr.line_to(x0 + card_w + 2.0, y0 + card_h - bar_h)
            cr.line_to(x0 + card_w + 2.0, y0 + card_h + 2.0)
            cr.line_to(slant_bot_x - 2.0, y0 + card_h + 2.0)
            cr.close_path()
            cr.set_source_rgba(ac_rgb[0], ac_rgb[1], ac_rgb[2], 0.94)
            cr.fill()

        if has_right:
            slope = max(6.0, slant * 0.85)
            right_edge = x0 + card_w
            line_rgb = r_pal["accent_rgb"] if r_pal else g_top
            stripe_specs = (
                ((5.5, 3.8, 0.13), (13.0, 2.4, 0.085), (19.5, 1.5, 0.055))
                if r_pal
                else ((5.5, 3.8, 0.11), (13.0, 2.4, 0.08), (19.5, 1.5, 0.055))
            )
            for offset_r, thick, alpha in stripe_specs:
                tx_s = right_edge - offset_r + slope * 0.35
                bx_s = right_edge - offset_r - slope * 0.65
                cr.new_path()
                cr.move_to(tx_s, y0 - 2)
                cr.line_to(tx_s + thick, y0 - 2)
                cr.line_to(bx_s + thick, y0 + card_h + 2)
                cr.line_to(bx_s, y0 + card_h + 2)
                cr.close_path()
                cr.set_source_rgba(line_rgb[0], line_rgb[1], line_rgb[2], alpha)
                cr.fill()
        cr.restore()

        # 4. 1.5px 深墨蓝细描边 (#142342)
        _card_path(x0, y0)
        cr.set_source_rgba(*border_rgba)
        cr.set_line_width(1.5)
        cr.set_line_join(self.cairo.LINE_JOIN_ROUND)
        cr.stroke()

        # 5. 左右分区粗黑体文字
        weight_c = "Black" if self.style_key == "best" else "Bold"
        fdesc = self.Pango.FontDescription(f"Noto Sans CJK SC {weight_c} {self._font_pt:.1f}")

        lay_l = self.PangoCairo.create_layout(cr)
        lay_l.set_font_description(fdesc)
        lay_l.set_markup(self._left_markup, -1)
        cr.move_to(x0 + pad_l_x, y0 + (card_h - lh) * 0.5 - 0.5)
        self.PangoCairo.show_layout(cr, lay_l)

        if has_right:
            lay_r = self.PangoCairo.create_layout(cr)
            lay_r.set_font_description(fdesc)
            lay_r.set_markup(self._right_markup, -1)
            extra_gap = 7 if self.style_key == "best" else 5
            cr.move_to(x0 + left_w + extra_gap, y0 + (card_h - rh) * 0.5 - 0.5)
            self.PangoCairo.show_layout(cr, lay_r)
        alloc_d = widget.get_allocation()
        self._drawn_sig = self._render_sig
        self._drawn_size = (int(alloc_d.width), int(alloc_d.height))
        if self._pending_reveal and self._visible:
            # 首次新帧已绘制完毕，高优 idle 立刻揭开透明度，杜绝旧位置/旧内容闪烁及多贴纸错帧蹦出
            self.GLib.idle_add(self._reveal_if_pending, priority=self.GLib.PRIORITY_HIGH_IDLE)
        return True

    @classmethod
    def _split_legacy_markup(cls, markup: str, style_key: str) -> tuple[str, str]:
        return split_legacy_markup(markup, style_key)

    def prepare_and_measure(
        self,
        markup: str = "",
        rect: tuple = None,
        style_key: str = "best",
        left_markup: str = "",
        right_markup: str = "",
        with_tail: bool = False,
        font_scale: float = 1.0,
        item_rarity: str = "",
    ) -> tuple[int, int]:
        """预计算同排居中贴纸的精确窗口像素尺寸 (pw, ph)，供 row_group 排布使用。"""
        if self._closing or not rect:
            return (40, 24)
        content_rect = compute_game_content_box(rect) or rect
        gh = content_rect[3]
        rarity_key = str(item_rarity or "").strip().lower()
        if rarity_key not in STORE_ITEM_RARITY_PALETTES:
            rarity_key = ""
        lm, rm = resolve_badge_markups(
            left_markup=left_markup,
            right_markup=right_markup,
            markup=markup,
            style_key=style_key,
            item_rarity=rarity_key,
        )
        base_pt = 14.2 if style_key == "best" else 13.0
        scale = max(0.82, min(1.32, (gh / 1080.0) * font_scale))
        f_pt = round(base_pt * scale, 1)
        sig = (lm, rm, style_key, bool(with_tail), f_pt, rarity_key)
        if sig != self._render_sig:
            self._render_sig = sig
            self._prepared_dirty = True
            self.style_key = style_key
            self._item_rarity = rarity_key
            self._left_markup = lm
            self._right_markup = rm
            self._with_tail = bool(with_tail)
            self._font_pt = f_pt
            return self._measure_size()
        return (
            max(40, self._card_geom[0] + 8),
            max(24, self._card_geom[1] + self._card_geom[5] + 8),
        )

    def show_at(
        self,
        markup: str = "",
        rect: tuple = None,
        rx: float = 0.5,
        ry: float = 0.5,
        anchor: str = "right",
        style_key: str = "best",
        dx_px: int = 0,
        dy_px: int = 0,
        left_markup: str = "",
        right_markup: str = "",
        with_tail: bool = False,
        font_scale: float = 1.0,
        left_of_box: tuple = None,
        override_box: Optional[tuple[int, int, int, int]] = None,
        item_rarity: str = "",
    ) -> Optional[tuple[int, int, int, int]]:
        if self._closing or not rect:
            return None
        content_rect = compute_game_content_box(rect) or rect
        gx, gy, gw, gh = content_rect
        rarity_key = str(item_rarity or "").strip().lower()
        if rarity_key not in STORE_ITEM_RARITY_PALETTES:
            rarity_key = ""
        lm, rm = resolve_badge_markups(
            left_markup=left_markup,
            right_markup=right_markup,
            markup=markup,
            style_key=style_key,
            item_rarity=rarity_key,
        )

        base_pt = 14.2 if style_key == "best" else 13.0
        scale = max(0.82, min(1.32, (gh / 1080.0) * font_scale))
        f_pt = round(base_pt * scale, 1)

        sig = (lm, rm, style_key, bool(with_tail), f_pt, rarity_key)
        prepared_dirty = bool(getattr(self, "_prepared_dirty", False))
        self._prepared_dirty = False
        sig_changed = sig != self._render_sig
        need_redraw = sig_changed or prepared_dirty
        if sig_changed:
            self._render_sig = sig
            self.style_key = style_key
            self._item_rarity = rarity_key
            self._left_markup = lm
            self._right_markup = rm
            self._with_tail = bool(with_tail)
            self._font_pt = f_pt
            pw, ph = self._measure_size()
        else:
            pw = max(40, self._card_geom[0] + 8)
            ph = max(24, self._card_geom[1] + self._card_geom[5] + 8)

        if override_box is not None:
            tx, ty, pw, ph = override_box
        else:
            tx, ty, pw, ph = compute_badge_position(
                content_rect,
                pw=pw,
                ph=ph,
                rx=rx,
                ry=ry,
                anchor=anchor,
                dx_px=dx_px,
                dy_px=dy_px,
                left_of_box=left_of_box,
                min_top_y=30,
            )

        was_hidden = (not self._visible) or (not self.win.get_visible())
        pos_changed = self._last_pos is None or abs(self._last_pos[0] - tx) > 1 or abs(self._last_pos[1] - ty) > 1
        size_changed = self._last_size is None or self._last_size != (pw, ph)
        need_sync_paint = bool(
            need_redraw
            or self._drawn_sig != self._render_sig
            or self._drawn_size != (pw, ph)
        )
        if not need_sync_paint and not pos_changed and not size_changed and not was_hidden and not self._pending_reveal:
            return (tx, ty, pw, ph)

        big_jump = (
            self._last_pos is not None
            and self._last_pos[0] > -4000
            and (abs(self._last_pos[0] - tx) > 48 or abs(self._last_pos[1] - ty) > 48)
        )
        defer_reveal = bool(need_sync_paint and (was_hidden or big_jump))

        if self._gdk_display:
            self._gdk_display.error_trap_push()
        try:
            self._cancel_reveal_timer()
            if defer_reveal:
                self.Gtk.Widget.set_opacity(self.win, 0.0)
                self._visible_opacity = 0.0
            self._pending_reveal = False

            if size_changed:
                self.canvas.set_size_request(pw, ph)

            gdk_win = self.win.get_window()
            if gdk_win is not None:
                # 单次原子 move_resize 提交，彻底杜绝先改尺寸再移动引发的横向漂移抽搐
                if pos_changed or size_changed:
                    gdk_win.move_resize(tx, ty, pw, ph)
                    self.win.move(tx, ty)
                    if size_changed:
                        self.win.resize(pw, ph)
            else:
                # 首次映射前先定位再 show_all，杜绝在 (-8192, -8192) 触发 XMapWindow 导致 cosmic-comp 丢窗
                self.win.move(tx, ty)
                self.win.resize(pw, ph)

            if was_hidden:
                if not self.win.get_visible():
                    self.win.show_all()
                gdk_win = self.win.get_window()
                if gdk_win is not None:
                    gdk_win.move_resize(tx, ty, pw, ph)

            self._visible = True
            self._last_pos = (tx, ty)
            self._last_size = (pw, ph)

            synced_reveal_ok = False
            if defer_reveal and gdk_win is not None:
                try:
                    cur_alloc = self.win.get_allocation()
                    if (
                        size_changed
                        or int(cur_alloc.width) != pw
                        or int(cur_alloc.height) != ph
                    ) and hasattr(self.Gdk, "Rectangle"):
                        rect_a = self.Gdk.Rectangle()
                        rect_a.x = 0
                        rect_a.y = 0
                        rect_a.width = pw
                        rect_a.height = ph
                        self.win.size_allocate(rect_a)
                        self.canvas.size_allocate(rect_a)
                except Exception:
                    pass
                self.canvas.queue_draw()
                self.win.queue_draw()
                if _sync_gdk_process_updates(gdk_win):
                    synced_reveal_ok = bool(
                        self._drawn_sig == self._render_sig
                        and self._drawn_size == (pw, ph)
                    )
            elif need_sync_paint:
                self.canvas.queue_draw()
                self.win.queue_draw()

            if defer_reveal and not synced_reveal_ok:
                # 未能同步完成首帧（例如首次 map 尚未 viewable），平滑降级为异步 14ms 兜底显形
                self._pending_reveal = True
                self._reveal_src_id = self.GLib.timeout_add(14, self._reveal_if_pending)
            elif float(getattr(self, "_visible_opacity", 0.0)) < 0.999:
                self.Gtk.Widget.set_opacity(self.win, 1.0)
                self._visible_opacity = 1.0

            gdk_win = self.win.get_window()
            if gdk_win:
                gdk_win.raise_()
            self._apply_click_through()
        finally:
            if self._gdk_display:
                self._gdk_display.error_trap_pop_ignored()
        return (tx, ty, pw, ph)

    def hide_pill(self):
        if self._closing or not self._visible:
            return
        self._cancel_reveal_timer()
        self._pending_reveal = False
        self._visible = False
        self._last_pos = (-8192, -8192)
        if self._gdk_display:
            self._gdk_display.error_trap_push()
        try:
            # 保持映射并透明移至屏外 + 置空点击区，保留 backing store 像素供同内容 0ms 复显
            self.Gtk.Widget.set_opacity(self.win, 0.0)
            self._visible_opacity = 0.0
            self.win.move(-8192, -8192)
            self._apply_click_through()
        finally:
            if self._gdk_display:
                self._gdk_display.error_trap_pop_ignored()

    def destroy_cleanly(self):
        if self._closing:
            return
        self._cancel_reveal_timer()
        self._pending_reveal = False
        self._closing = True
        self._visible = False
        try:
            self.win.queue_draw()
            self.win.resize(1, 1)
            self.win.move(-4096, -4096)
            gdk_win = self.win.get_window()
            if gdk_win:
                gdk_win.hide()
            self.win.hide()
            self.win.destroy()
        except Exception:
            pass


_PREGAME_STAT_PILL_STYLES: dict[str, tuple[tuple[int, int, int], tuple[int, int, int], str]] = {
    "投": ((255, 241, 232), (253, 186, 116), "#C2410C"),
    "弹": ((254, 243, 199), (252, 211, 77), "#B45309"),
    "运": ((224, 242, 254), (125, 211, 252), "#0369A1"),
    "体": ((220, 252, 231), (134, 239, 172), "#047857"),
    "防": ((224, 231, 255), (165, 180, 252), "#4338CA"),
    "意": ((243, 232, 255), (216, 180, 254), "#7C3AED"),
    "协": ((238, 244, 255), (191, 211, 248), "#3B527A"),
}


def _clean_pregame_text(text: str) -> str:
    if not text:
        return ""
    cleaned = str(text).replace("➔", "→").replace("▸", "▶")
    return FloatingHUD._SLOT_EMOJI_STRIP_RE.sub("", cleaned).strip()


def _cairo_rounded_rect_path(cr, x0: float, y0: float, rw: float, rh: float, rad: float) -> None:
    import math

    r = max(0.0, min(float(rad), rw / 2.0, rh / 2.0))
    cr.new_sub_path()
    cr.arc(x0 + rw - r, y0 + r, r, -math.pi / 2.0, 0.0)
    cr.arc(x0 + rw - r, y0 + rh - r, r, 0.0, math.pi / 2.0)
    cr.arc(x0 + r, y0 + rh - r, r, math.pi / 2.0, math.pi)
    cr.arc(x0 + r, y0 + r, r, math.pi, 3.0 * math.pi / 2.0)
    cr.close_path()


def measure_pregame_card_cairo(
    cairo_mod,
    pango_mod,
    pangocairo_mod,
    card: dict,
    *,
    gh: int = 1080,
    focus_badge: str = "",
    drag_status: str = "",
    has_equip_icon_fn=None,
) -> dict:
    """
    使用原生 PangoCairo 精确测量「选人配装」漫画贴纸卡片布局：
    - 黄金字号层级：主角名(12.8pt) > 笔记主体(11.2/10.8pt) > 器材名(10.2pt) >= 底栏(9.8pt) / 克制蓝标(9.6pt) / 徽章胶囊(9.2~9.5pt) / 属性微标(8.8pt)
    - 单次测量+绘制仅需 ~2~4ms，彻底替代多层 GTK Label 混拼并消除字号倒挂与重排抖动。
    """
    card = card if isinstance(card, dict) else {}
    scale = max(0.86, min(1.16, max(360, int(gh or 1080)) / 1080.0))

    char_id = card.get("char_id")
    norm_cid: Optional[int] = None
    if char_id is not None:
        try:
            v = int(char_id)
            if v > 0:
                norm_cid = v
        except (TypeError, ValueError):
            norm_cid = None

    char_name = _clean_pregame_text(card.get("char_name") or "") or "选人"
    pos_code = _clean_pregame_text(card.get("pos_code") or "")
    pos_cn = _clean_pregame_text(card.get("pos_cn") or "")
    pos_pill_text = f"{pos_code} {pos_cn}".strip() if (pos_code or pos_cn) else _clean_pregame_text(card.get("pos_full") or "")
    is_cross_pos = bool(card.get("is_cross_pos", False))

    clean_focus = _clean_pregame_text(focus_badge or "")
    if clean_focus and not clean_focus.startswith(("★", "◆", "▸", "●", "✓")):
        clean_focus = f"◆ {clean_focus}"

    drag_mode = str(drag_status or "").strip().lower()
    if drag_mode == "snapped":
        tag_text = "已居中"
        tag_top = (6 / 255.0, 182 / 255.0, 212 / 255.0)
        tag_bot = (2 / 255.0, 132 / 255.0, 199 / 255.0)
    elif drag_mode == "dragging":
        tag_text = "拖动中"
        tag_top = (255 / 255.0, 81 / 255.0, 38 / 255.0)
        tag_bot = (224 / 255.0, 58 / 255.0, 18 / 255.0)
    else:
        tag_text = "选人配装"
        tag_top = (27 / 255.0, 91 / 255.0, 255 / 255.0)
        tag_bot = (17 / 255.0, 57 / 255.0, 166 / 255.0)

    # 黄金字号阶梯（pt）
    pt_title = round(12.8 * scale, 1)
    pt_row_p = round(11.2 * scale, 1)
    pt_row_s = round(10.8 * scale, 1)
    pt_row_b = round(10.6 * scale, 1)
    pt_row_meta = round(9.6 * scale, 1)
    pt_eq = round(10.2 * scale, 1)
    pt_foot = round(9.8 * scale, 1)
    pt_tag = round(9.6 * scale, 1)
    pt_badge = round(9.4 * scale, 1)
    pt_pill = round(9.2 * scale, 1)
    pt_stat = round(8.8 * scale, 1)

    probe_surf = cairo_mod.ImageSurface(cairo_mod.FORMAT_ARGB32, 8, 8)
    pcr = cairo_mod.Context(probe_surf)

    def _m_markup(mk: str) -> tuple[int, int]:
        lay = pangocairo_mod.create_layout(pcr)
        lay.set_markup(mk, -1)
        _, log = lay.get_pixel_extents()
        return int(log.width), int(log.height)

    pad_x = max(10, int(round(12 * scale)))
    av_px = max(20, int(round(24 * scale)))
    slant = max(5.5, round(6.5 * scale, 1))

    tag_mk = f"<span font_desc='Noto Sans CJK SC Black {pt_tag}' foreground='#FFFFFF'>{html.escape(tag_text)}</span>"
    tw, th = _m_markup(tag_mk)

    name_mk = f"<span font_desc='Noto Sans CJK SC Black {pt_title}' foreground='{HUD_TEXT_INK}'>{html.escape(char_name)}</span>"
    nw, nh = _m_markup(name_mk)

    pos_fg = "#B45309" if is_cross_pos else "#3B527A"
    pos_wt = "Black" if is_cross_pos else "Bold"
    pos_mk = (
        f"<span font_desc='Noto Sans CJK SC {pos_wt} {pt_pill}' foreground='{pos_fg}'>{html.escape(pos_pill_text)}</span>"
        if pos_pill_text
        else ""
    )
    pos_w, pos_h = _m_markup(pos_mk) if pos_mk else (0, 0)

    focus_mk = (
        f"<span font_desc='Noto Sans CJK SC Black {pt_pill}' foreground='#FFFFFF'>{html.escape(clean_focus)}</span>"
        if clean_focus
        else ""
    )
    fw, fh = _m_markup(focus_mk) if focus_mk else (0, 0)

    header_h = max(int(round(36 * scale)), av_px + 11, nh + 12, th + 14)
    tag_pad_l = int(round(8 * scale))
    tag_pad_r = int(round(8 * scale))
    tag_pill_w = tw + tag_pad_l + tag_pad_r + int(round(slant * 0.55))
    pos_pill_w = (pos_w + int(round(12 * scale))) if pos_mk else 0
    focus_pill_w = (fw + int(round(14 * scale))) if focus_mk else 0

    header_content_w = (
        pad_x
        + av_px
        + int(round(7 * scale))
        + tag_pill_w
        + int(round(9 * scale))
        + nw
        + (int(round(7 * scale)) + pos_pill_w if pos_pill_w else 0)
        + (int(round(14 * scale)) + focus_pill_w if focus_pill_w else int(round(18 * scale)))
        + pad_x
    )

    # 笔记推荐行（最多 2 行，左侧等宽胶囊，右侧对齐超能力微胶囊）
    rows = [r for r in (card.get("rows") or []) if isinstance(r, dict)][:2]
    badge_pad_x = int(round(8 * scale))
    max_badge_w = int(round(64 * scale))
    row_badges_tmp = []
    for r in rows:
        btxt = _clean_pregame_text(r.get("badge_text") or "")
        tone = str(r.get("badge_tone") or "blue")
        b_fg = "#1D4ED8" if tone == "soft_blue" else "#FFFFFF"
        b_wt = "Bold" if tone == "soft_blue" else "Black"
        b_mk = f"<span font_desc='Noto Sans CJK SC {b_wt} {pt_badge}' foreground='{b_fg}'>{html.escape(btxt)}</span>"
        bw, bh = _m_markup(b_mk)
        max_badge_w = max(max_badge_w, bw + badge_pad_x * 2)
        row_badges_tmp.append((btxt, tone, b_mk, bw, bh))

    row_gap_after_badge = int(round(9 * scale))
    sp_pad_x = int(round(8 * scale))
    sp_min_gap = int(round(12 * scale))
    row_h = max(int(round(25 * scale)), int(round(pt_row_p * 1.95)))
    max_row_w = 0
    measured_rows = []

    for r, (_btxt, tone, b_mk, bw, bh) in zip(rows, row_badges_tmp):
        is_primary = bool(r.get("primary", False))
        name_fg = HUD_TEXT_INK if is_primary else "#334155"
        pt_nm = pt_row_p if is_primary else pt_row_s
        left_nm = html.escape(_clean_pregame_text(r.get("left_name") or ""))
        right_nm = html.escape(_clean_pregame_text(r.get("right_name") or ""))
        left_sc = int(r.get("left_score") or 0)
        right_sc = int(r.get("right_score") or 0)
        left_tag = _clean_pregame_text(r.get("left_tag") or "")
        right_tag = _clean_pregame_text(r.get("right_tag") or "")
        right_is_b = bool(r.get("right_is_borrow", False))
        borrow_src_raw = _clean_pregame_text(r.get("borrow_source") or r.get("borrow_source_long") or "")
        if borrow_src_raw in ("协", "协会"):
            borrow_src_lbl, borrow_src_fg = "协会", "#B45309"
        elif borrow_src_raw in ("友", "好友"):
            borrow_src_lbl, borrow_src_fg = "好友", "#047857"
        elif borrow_src_raw in ("友·协", "好友·协会", "好友/协会"):
            borrow_src_lbl, borrow_src_fg = "好友/协会", "#047857"
        else:
            borrow_src_lbl, borrow_src_fg = "", ""
        friend_s = _clean_pregame_text(r.get("friend") or "")
        sp_s = _clean_pregame_text(r.get("superpower") or "")

        parts = [f"<span font_desc='Noto Sans CJK SC Bold {pt_nm}' foreground='{name_fg}'>{left_nm}</span>"]
        if left_sc > 0:
            parts.append(f"<span font_desc='Noto Sans CJK SC Medium {pt_row_meta}' foreground='#64748B'> {left_sc}</span>")
        if left_tag:
            parts.append(f"<span font_desc='Noto Sans CJK SC Bold {pt_row_meta}' foreground='#0369A1'>·{html.escape(left_tag)}</span>")
        parts.append(f"<span font_desc='Noto Sans CJK SC Regular {pt_row_meta}' foreground='#94A3B8'>  +  </span>")
        if right_is_b:
            parts.append(f"<span font_desc='Noto Sans CJK SC Bold {pt_row_b}' foreground='#047857'>借 </span>")
        parts.append(f"<span font_desc='Noto Sans CJK SC Bold {pt_nm}' foreground='{name_fg}'>{right_nm}</span>")
        if right_sc > 0:
            parts.append(f"<span font_desc='Noto Sans CJK SC Medium {pt_row_meta}' foreground='#64748B'> {right_sc}</span>")
        if right_tag:
            parts.append(f"<span font_desc='Noto Sans CJK SC Bold {pt_row_meta}' foreground='#0369A1'>·{html.escape(right_tag)}</span>")
        if right_is_b and borrow_src_lbl:
            parts.append(f"<span font_desc='Noto Sans CJK SC Regular {pt_row_meta}' foreground='#94A3B8'> · </span>")
            parts.append(
                f"<span font_desc='Noto Sans CJK SC Bold {pt_row_meta}' foreground='{borrow_src_fg}'>[{html.escape(borrow_src_lbl)}]</span>"
            )
            if friend_s:
                parts.append(
                    f"<span font_desc='Noto Sans CJK SC Regular {pt_row_meta}' foreground='#526585'> {html.escape(friend_s)}</span>"
                )
        elif friend_s:
            parts.append(
                f"<span font_desc='Noto Sans CJK SC Regular {pt_row_meta}' foreground='#526585'> · {html.escape(friend_s)}</span>"
            )
        main_mk = "".join(parts)
        mw, mh = _m_markup(main_mk)

        sp_mk = ""
        sp_w, sp_h, sp_pill_w = 0, 0, 0
        is_snow_only = sp_s.startswith("雪原") and ("超能力" not in sp_s)
        if sp_s:
            sp_fg = "#0369A1" if is_snow_only else "#7C3AED"
            sp_mk = f"<span font_desc='Noto Sans CJK SC Bold {pt_pill}' foreground='{sp_fg}'>{html.escape(sp_s)}</span>"
            sp_w, sp_h = _m_markup(sp_mk)
            sp_pill_w = sp_w + sp_pad_x * 2

        line_w = pad_x + max_badge_w + row_gap_after_badge + mw + (sp_min_gap + sp_pill_w if sp_pill_w else 0) + pad_x
        max_row_w = max(max_row_w, line_w)
        measured_rows.append({
            "tone": tone,
            "b_mk": b_mk,
            "bw": bw,
            "bh": bh,
            "main_mk": main_mk,
            "mw": mw,
            "mh": mh,
            "sp_mk": sp_mk,
            "sp_w": sp_w,
            "sp_h": sp_h,
            "sp_pill_w": sp_pill_w,
            "is_snow_only": is_snow_only,
        })

    note_hint = _clean_pregame_text(card.get("note_hint") or "")
    hint_mk = ""
    hint_w, hint_h = 0, 0
    if note_hint:
        hint_mk = f"<span font_desc='Noto Sans CJK SC Regular {pt_foot}' foreground='#64748B'>● {html.escape(note_hint)}</span>"
        hint_w, hint_h = _m_markup(hint_mk)
        max_row_w = max(max_row_w, pad_x * 2 + hint_w)

    # 5 枚本命器材圆角微卡片
    equip_items = [it for it in (card.get("equip_items") or []) if isinstance(it, dict)][:5]
    eq_h = max(int(round(29 * scale)), int(round(pt_eq * 2.45)))
    eq_icon_px = max(18, int(round(20 * scale)))
    eq_gap = max(5, int(round(6 * scale)))
    eq_pad_l = max(5, int(round(6 * scale)))
    eq_pad_r = max(5, int(round(6 * scale)))
    eq_inner_gap = max(4, int(round(5 * scale)))
    stat_box_w = max(16, int(round(18 * scale)))
    stat_box_h = max(16, int(round(18 * scale)))

    measured_eqs = []
    total_eq_w = 0
    for it in equip_items:
        nm = _clean_pregame_text(str(it.get("name") or "")[:4])
        pref = _clean_pregame_text(str(it.get("pref") or "")[:1])
        eq_id = int(it.get("id") or 0)
        is_b = bool(it.get("is_borrow", False))
        is_assist_borrow = bool(is_b and (eq_id in (11010, 11004) or pref == "协"))
        b_src_raw = str(it.get("borrow_source") or "").strip()
        if is_b and b_src_raw not in ("history", "theory"):
            has_lender = bool(str(it.get("borrow_lender") or "").strip() or (it.get("borrow_friends") or []))
            b_src_raw = "history" if has_lender else "theory"
        is_open_borrow = bool(is_b and b_src_raw == "theory" and not is_assist_borrow)
        is_act = bool(it.get("active", True))
        icon_path = "" if is_open_borrow else str(it.get("icon_path") or "")
        has_icon = bool(
            (not is_open_borrow)
            and (
                has_equip_icon_fn(icon_path, eq_icon_px)
                if callable(has_equip_icon_fn)
                else (icon_path and os.path.isfile(icon_path))
            )
        )

        if is_open_borrow:
            display_nm = "+ 好友/协会自选"
            fg_nm = "#475569"
            wt_nm = "Medium"
            tag_s = ""
        else:
            display_nm = nm
            fg_nm = "#047857" if is_b else (HUD_TEXT_INK if is_act else "#64748B")
            wt_nm = "Bold" if (is_b or is_act) else "Regular"
            tag_s = (
                ("借用" if is_assist_borrow else "借过")
                if is_b
                else (pref if (is_act and pref) else (f"{pref}·无技" if pref else "无技"))
            )
        nm_mk = f"<span font_desc='Noto Sans CJK SC {wt_nm} {pt_eq}' foreground='{fg_nm}'>{html.escape(display_nm)}</span>"
        nw_e, nh_e = _m_markup(nm_mk)

        tag_mk_e = ""
        tw_e, th_e, tbox_w = 0, 0, 0
        s_bg, s_bd, s_fg = (238, 244, 255), (191, 211, 248), "#334155"
        if tag_s:
            if is_b:
                t_fg = "#FFFFFF"
                t_wt = "Black"
            elif is_act:
                s_bg, s_bd, s_fg = _PREGAME_STAT_PILL_STYLES.get(tag_s, ((238, 244, 255), (191, 211, 248), "#334155"))
                t_fg = s_fg
                t_wt = "Bold"
            else:
                s_bg, s_bd, s_fg = ((226, 232, 240), (203, 213, 225), "#64748B")
                t_fg = s_fg
                t_wt = "Bold"
            tag_mk_e = f"<span font_desc='Noto Sans CJK SC {t_wt} {pt_stat}' foreground='{t_fg}'>{html.escape(tag_s)}</span>"
            tw_e, th_e = _m_markup(tag_mk_e)
            tbox_w = max(stat_box_w, tw_e + int(round(6 * scale)))

        if is_open_borrow:
            open_pad = int(round(3 * scale))
            chip_w = eq_pad_l + open_pad + nw_e + open_pad + eq_pad_r
        else:
            chip_w = (
                eq_pad_l
                + (eq_icon_px + eq_inner_gap if has_icon else 0)
                + (tbox_w + int(round(4 * scale)) if (is_b and tag_s) else 0)
                + nw_e
                + (int(round(5 * scale)) + tbox_w if (not is_b and tag_s) else 0)
                + eq_pad_r
            )
        measured_eqs.append({
            "icon_path": icon_path if has_icon else "",
            "is_borrow": is_b,
            "is_open_borrow": is_open_borrow,
            "active": is_act,
            "nm_mk": nm_mk,
            "nw": nw_e,
            "nh": nh_e,
            "tag": tag_s,
            "tag_mk": tag_mk_e,
            "tw": tw_e,
            "th": th_e,
            "tbox_w": tbox_w,
            "s_bg": s_bg,
            "s_bd": s_bd,
            "chip_w": chip_w,
        })
        total_eq_w += chip_w
    if measured_eqs:
        total_eq_w += eq_gap * (len(measured_eqs) - 1) + pad_x * 2

    # 极轻 1 行历史曾借备选（仅展示真实借过记录，不放理论推荐以免误导）
    raw_borrow_alts = [
        a for a in (card.get("borrow_alts") or [])
        if isinstance(a, dict)
        and _clean_pregame_text(a.get("name") or "")
        and str(a.get("borrow_source") or "") == "history"
    ][:2]
    borrow_alts_mk = ""
    borrow_alts_w, borrow_alts_h = 0, 0
    if raw_borrow_alts:
        alt_parts = [f"<span font_desc='Noto Sans CJK SC Regular {pt_foot}' foreground='#64748B'>备借（借过）：</span>"]
        for idx_a, a in enumerate(raw_borrow_alts):
            if idx_a > 0:
                alt_parts.append(f"<span font_desc='Noto Sans CJK SC Regular {pt_foot}' foreground='#94A3B8'>  ›  </span>")
            anm = _clean_pregame_text(str(a.get("name") or "")[:6])
            alt_parts.append(f"<span font_desc='Noto Sans CJK SC Bold {pt_foot}' foreground='#047857'>{html.escape(anm)}</span>")
        borrow_alts_mk = "".join(alt_parts)
        borrow_alts_w, borrow_alts_h = _m_markup(borrow_alts_mk)
        total_eq_w = max(total_eq_w, pad_x * 2 + borrow_alts_w)

    # 底栏（通用推荐 / 星愿 + 可选提醒；已移除过时的配装阵型展示）
    wish_short = _clean_pregame_text(card.get("wish_short") or "")
    is_generic_equip = bool(card.get("is_generic_equip", False))

    foot_parts = []
    if is_generic_equip:
        foot_parts.append(f"<span font_desc='Noto Sans CJK SC Bold {pt_foot}' foreground='#1D4ED8'>通用毕业 5 卡推荐</span>")
    if wish_short:
        if foot_parts:
            foot_parts.append(f"<span font_desc='Noto Sans CJK SC Regular {pt_foot}' foreground='#CBD5E1'>   |   </span>")
        foot_parts.append(f"<span font_desc='Noto Sans CJK SC Regular {pt_foot}' foreground='#7C3AED'>星愿 </span>")
        foot_parts.append(f"<span font_desc='Noto Sans CJK SC Bold {pt_foot}' foreground='#5B21B6'>{html.escape(wish_short)}</span>")
    foot_mk = "".join(foot_parts)
    foot_w, foot_h = _m_markup(foot_mk) if foot_mk else (0, 0)
    footer_content_w = (pad_x * 2 + foot_w) if foot_mk else 0

    alerts = [
        {"tone": str(al.get("tone") or "amber"), "text": _clean_pregame_text(al.get("text") or "")}
        for al in (card.get("alerts") or [])
        if isinstance(al, dict) and _clean_pregame_text(al.get("text") or "")
    ][:2]
    measured_alerts = []
    al_pill_pad_x = int(round(6 * scale))
    al_pill_gap = int(round(6 * scale))
    for al in alerts:
        raw_t = al["text"]
        if "：" in raw_t and len(raw_t.split("：", 1)[0]) <= 4:
            al_tag, al_body = raw_t.split("：", 1)
        else:
            al_tag = "同步" if al["tone"] == "green" else "提示"
            al_body = raw_t
        if al["tone"] == "rose":
            p_bg, p_bd, p_fg, b_fg = ((255, 228, 230), (253, 164, 175), "#BE123C", "#9F1239")
        elif al["tone"] == "green":
            p_bg, p_bd, p_fg, b_fg = ((209, 250, 229), (110, 231, 183), "#047857", "#065F46")
        else:
            p_bg, p_bd, p_fg, b_fg = ((254, 243, 199), (252, 211, 77), "#B45309", "#92400E")
        at_mk = f"<span font_desc='Noto Sans CJK SC Bold {pt_stat}' foreground='{p_fg}'>{html.escape(al_tag)}</span>"
        ab_mk = f"<span font_desc='Noto Sans CJK SC Regular {pt_foot}' foreground='{b_fg}'>{html.escape(al_body.strip())}</span>"
        tw_a, th_a = _m_markup(at_mk)
        bw_a, bh_a = _m_markup(ab_mk)
        tpill_w = tw_a + al_pill_pad_x * 2
        measured_alerts.append({
            "p_bg": p_bg,
            "p_bd": p_bd,
            "at_mk": at_mk,
            "tw": tw_a,
            "th": th_a,
            "tpill_w": tpill_w,
            "ab_mk": ab_mk,
            "bh": bh_a,
        })
        footer_content_w = max(footer_content_w, pad_x * 2 + tpill_w + al_pill_gap + bw_a)

    min_card_w = int(round(396 * scale))
    card_w = max(min_card_w, header_content_w, max_row_w, total_eq_w, footer_content_w)

    body_pad_top = int(round(9 * scale))
    row_spacing = int(round(5 * scale))
    section_gap = int(round(8 * scale))
    body_pad_bot = int(round(9 * scale))

    cur_y = header_h + body_pad_top
    row_ys = []
    for i in range(len(measured_rows)):
        row_ys.append(cur_y)
        cur_y += row_h + (row_spacing if i < len(measured_rows) - 1 else 0)
    hint_y = 0
    if hint_mk:
        if measured_rows:
            cur_y += int(round(4 * scale))
        hint_y = cur_y
        cur_y += max(int(round(18 * scale)), hint_h + 2)

    eq_y = 0
    if measured_eqs:
        if measured_rows or hint_mk:
            cur_y += section_gap
        eq_y = cur_y
        cur_y += eq_h

    borrow_alts_y = 0
    if borrow_alts_mk:
        cur_y += int(round(5 * scale))
        borrow_alts_y = cur_y
        cur_y += max(int(round(16 * scale)), borrow_alts_h + 2)

    cur_y += body_pad_bot
    has_footer = bool(foot_mk or measured_alerts)
    footer_y = cur_y
    footer_line_h = max(int(round(27 * scale)), foot_h + 10)
    alert_line_h = int(round(22 * scale))
    footer_h = 0
    if has_footer:
        if foot_mk:
            footer_h += footer_line_h
        if measured_alerts:
            footer_h += alert_line_h * len(measured_alerts) + int(round(4 * scale))

    card_h = footer_y + footer_h
    x0, y0 = 2.0, 2.0
    win_w = int(card_w + 6)
    win_h = int(card_h + 6)

    pos_pill_rect = None
    if pos_pill_w > 0:
        _tx_p = x0 + pad_x + av_px + 7.0 * scale
        _name_x_p = _tx_p + tag_pill_w + 9.0 * scale
        _px_p = _name_x_p + float(nw) + 7.0 * scale
        _ph_p = max(18.0, float(pos_h) + 5.0 * scale)
        _py_p = y0 + (header_h - _ph_p) * 0.5
        pos_pill_rect = (_px_p, _py_p, float(pos_pill_w), _ph_p)

    return {
        "scale": scale,
        "char_id": norm_cid,
        "x0": x0,
        "y0": y0,
        "card_w": card_w,
        "card_h": card_h,
        "win_w": win_w,
        "win_h": win_h,
        "header_h": header_h,
        "pad_x": pad_x,
        "av_px": av_px,
        "slant": slant,
        "tag_top": tag_top,
        "tag_bot": tag_bot,
        "tag_mk": tag_mk,
        "tw": tw,
        "th": th,
        "tag_pad_l": tag_pad_l,
        "tag_pill_w": tag_pill_w,
        "name_mk": name_mk,
        "nw": nw,
        "nh": nh,
        "pos_mk": pos_mk,
        "pos_w": pos_w,
        "pos_h": pos_h,
        "pos_pill_w": pos_pill_w,
        "is_cross_pos": is_cross_pos,
        "pos_pill_rect": pos_pill_rect,
        "focus_mk": focus_mk,
        "fw": fw,
        "fh": fh,
        "focus_pill_w": focus_pill_w,
        "max_badge_w": max_badge_w,
        "row_gap_after_badge": row_gap_after_badge,
        "row_h": row_h,
        "row_ys": row_ys,
        "measured_rows": measured_rows,
        "sp_pad_x": sp_pad_x,
        "hint_mk": hint_mk,
        "hint_y": hint_y,
        "hint_h": hint_h,
        "eq_y": eq_y,
        "eq_h": eq_h,
        "eq_icon_px": eq_icon_px,
        "eq_gap": eq_gap,
        "eq_pad_l": eq_pad_l,
        "eq_inner_gap": eq_inner_gap,
        "stat_box_h": stat_box_h,
        "measured_eqs": measured_eqs,
        "borrow_alts_mk": borrow_alts_mk,
        "borrow_alts_y": borrow_alts_y,
        "borrow_alts_h": borrow_alts_h,
        "has_footer": has_footer,
        "footer_y": footer_y,
        "footer_line_h": footer_line_h,
        "alert_line_h": alert_line_h,
        "foot_mk": foot_mk,
        "foot_h": foot_h,
        "measured_alerts": measured_alerts,
        "al_pill_pad_x": al_pill_pad_x,
        "al_pill_gap": al_pill_gap,
    }


def draw_pregame_card_cairo(
    cr,
    cairo_mod,
    gdk_mod,
    pangocairo_mod,
    layout: dict,
    *,
    get_avatar_pixbuf_fn=None,
    get_equip_pixbuf_fn=None,
) -> None:
    """将 measure_pregame_card_cairo() 计算好的选人配装卡片以原生矢量 Cairo/PangoCairo 渲染。"""
    import math

    scale = float(layout["scale"])
    x0 = float(layout["x0"])
    y0 = float(layout["y0"])
    card_w = float(layout["card_w"])
    card_h = float(layout["card_h"])
    header_h = float(layout["header_h"])
    pad_x = float(layout["pad_x"])
    av_px = int(layout["av_px"])
    slant = float(layout["slant"])
    rad = min(11.5 * scale, header_h * 0.5)

    def _show_mk(mk: str, x: float, y: float) -> None:
        if not mk:
            return
        lay = pangocairo_mod.create_layout(cr)
        lay.set_markup(mk, -1)
        cr.move_to(x, y)
        pangocairo_mod.show_layout(cr, lay)

    # 1. 轻巧 2px 硬偏移阴影
    _cairo_rounded_rect_path(cr, x0 + 2.0, y0 + 2.0, card_w, card_h, rad)
    cr.set_source_rgba(*HUD_SHADOW_RGBA)
    cr.fill()

    # 2. 画纸奶白主体底板 (#F8FCFF)
    _cairo_rounded_rect_path(cr, x0, y0, card_w, card_h, rad)
    cr.set_source_rgba(HUD_PAPER_RGB[0], HUD_PAPER_RGB[1], HUD_PAPER_RGB[2], 0.99)
    cr.fill_preserve()

    # 3. 内部裁切区：浅冰蓝顶栏 + 右端 3 条斜向漫画速度线 + 浅冰蓝底栏 + 细分割线
    cr.save()
    cr.clip()

    cr.set_source_rgba(239 / 255.0, 245 / 255.0, 255 / 255.0, 0.985)
    cr.rectangle(x0, y0, card_w, header_h)
    cr.fill()

    tag_top = layout["tag_top"]
    right_edge = x0 + card_w
    for offset_r, thick, alpha in ((5.5, 3.6, 0.095), (13.0, 2.2, 0.07), (19.5, 1.4, 0.045)):
        tx_s = right_edge - offset_r + slant * 0.35
        bx_s = right_edge - offset_r - slant * 0.65
        cr.new_path()
        cr.move_to(tx_s, y0)
        cr.line_to(tx_s + thick, y0)
        cr.line_to(bx_s + thick, y0 + header_h)
        cr.line_to(bx_s, y0 + header_h)
        cr.close_path()
        cr.set_source_rgba(tag_top[0], tag_top[1], tag_top[2], alpha)
        cr.fill()

    if layout["has_footer"]:
        fy_bg = y0 + float(layout["footer_y"])
        cr.set_source_rgba(238 / 255.0, 244 / 255.0, 255 / 255.0, 0.98)
        cr.rectangle(x0, fy_bg, card_w, max(0.0, card_h - float(layout["footer_y"])))
        cr.fill()

    # 分割线
    cr.set_source_rgba(20 / 255.0, 35 / 255.0, 66 / 255.0, 0.14)
    cr.set_line_width(1.0)
    cr.move_to(x0 + 1.0, y0 + header_h + 0.5)
    cr.line_to(x0 + card_w - 1.0, y0 + header_h + 0.5)
    cr.stroke()
    if layout["has_footer"]:
        fy_div = y0 + float(layout["footer_y"])
        cr.move_to(x0 + 1.0, fy_div + 0.5)
        cr.line_to(x0 + card_w - 1.0, fy_div + 0.5)
        cr.stroke()
    cr.restore()

    # 4. 顶栏元素：24×24 Q 版头像 + 克制斜切宝蓝标签 + 主角名 + 位置微胶囊 + 可选偏科胶囊
    av_x = x0 + pad_x
    av_y = y0 + (header_h - av_px) * 0.5
    if callable(get_avatar_pixbuf_fn):
        av_pb = get_avatar_pixbuf_fn(layout["char_id"], av_px)
        if av_pb is not None and gdk_mod is not None:
            cr.save()
            gdk_mod.cairo_set_source_pixbuf(cr, av_pb, av_x, av_y)
            cr.paint()
            cr.restore()

    tx = av_x + av_px + 7.0 * scale
    th_box = max(19.0, float(layout["th"]) + 6.0 * scale)
    ty = y0 + (header_h - th_box) * 0.5
    tag_pill_w = float(layout["tag_pill_w"])
    t_rad = min(6.0 * scale, th_box * 0.5)
    cr.save()
    cr.new_path()
    cr.arc(tx + t_rad, ty + t_rad, t_rad, math.pi, 3.0 * math.pi / 2.0)
    cr.line_to(tx + tag_pill_w, ty)
    cr.line_to(tx + tag_pill_w - slant * 0.85, ty + th_box)
    cr.arc(tx + t_rad, ty + th_box - t_rad, t_rad, math.pi / 2.0, math.pi)
    cr.close_path()
    grad_t = cairo_mod.LinearGradient(0, ty, 0, ty + th_box)
    grad_t.add_color_stop_rgb(0.0, *layout["tag_top"])
    grad_t.add_color_stop_rgb(1.0, *layout["tag_bot"])
    cr.set_source(grad_t)
    cr.fill()
    cr.restore()
    _show_mk(layout["tag_mk"], tx + float(layout["tag_pad_l"]), ty + (th_box - layout["th"]) * 0.5 - 0.5)

    name_x = tx + tag_pill_w + 9.0 * scale
    _show_mk(layout["name_mk"], name_x, y0 + (header_h - layout["nh"]) * 0.5 - 0.5)

    if layout["pos_pill_w"] > 0:
        px_pill = name_x + float(layout["nw"]) + 7.0 * scale
        ph_pill = max(18.0, float(layout["pos_h"]) + 5.0 * scale)
        py_pill = y0 + (header_h - ph_pill) * 0.5
        _cairo_rounded_rect_path(cr, px_pill, py_pill, float(layout["pos_pill_w"]), ph_pill, min(5.5 * scale, ph_pill * 0.5))
        if layout.get("is_cross_pos"):
            cr.set_source_rgba(254 / 255.0, 243 / 255.0, 199 / 255.0, 1.0)
            cr.fill_preserve()
            cr.set_source_rgba(245 / 255.0, 158 / 255.0, 11 / 255.0, 1.0)
            cr.set_line_width(1.3)
            cr.stroke()
        else:
            cr.set_source_rgba(226 / 255.0, 236 / 255.0, 255 / 255.0, 1.0)
            cr.fill_preserve()
            cr.set_source_rgba(191 / 255.0, 211 / 255.0, 248 / 255.0, 1.0)
            cr.set_line_width(1.0)
            cr.stroke()
        _show_mk(layout["pos_mk"], px_pill + (float(layout["pos_pill_w"]) - layout["pos_w"]) * 0.5, py_pill + (ph_pill - layout["pos_h"]) * 0.5 - 0.5)

    if layout["focus_pill_w"] > 0:
        fx = x0 + card_w - pad_x - float(layout["focus_pill_w"])
        fh_box = th_box
        fy = y0 + (header_h - fh_box) * 0.5
        _cairo_rounded_rect_path(cr, fx, fy, float(layout["focus_pill_w"]), fh_box, min(6.5 * scale, fh_box * 0.5))
        grad_f = cairo_mod.LinearGradient(0, fy, 0, fy + fh_box)
        grad_f.add_color_stop_rgb(0.0, 255 / 255.0, 81 / 255.0, 38 / 255.0)
        grad_f.add_color_stop_rgb(1.0, 224 / 255.0, 58 / 255.0, 18 / 255.0)
        cr.set_source(grad_f)
        cr.fill_preserve()
        cr.set_source_rgba(*HUD_INK_STROKE_RGBA)
        cr.set_line_width(1.1)
        cr.stroke()
        _show_mk(layout["focus_mk"], fx + (float(layout["focus_pill_w"]) - layout["fw"]) * 0.5, fy + (fh_box - layout["fh"]) * 0.5 - 0.5)

    # 5. 中段 A：笔记推荐行
    max_badge_w = float(layout["max_badge_w"])
    row_h = float(layout["row_h"])
    b_box_h = max(19.0, min(row_h - 2.0, 21.0 * scale))
    b_rad = 5.5 * scale
    for mr, ry_rel in zip(layout["measured_rows"], layout["row_ys"]):
        ry = y0 + float(ry_rel)
        bx = x0 + pad_x
        by = ry + (row_h - b_box_h) * 0.5
        tone = mr["tone"]
        _cairo_rounded_rect_path(cr, bx, by, max_badge_w, b_box_h, b_rad)
        if tone == "soft_blue":
            cr.set_source_rgba(234 / 255.0, 242 / 255.0, 255 / 255.0, 1.0)
            cr.fill_preserve()
            cr.set_source_rgba(186 / 255.0, 209 / 255.0, 250 / 255.0, 1.0)
            cr.set_line_width(1.0)
            cr.stroke()
        else:
            if tone == "orange":
                bt, bb = (255 / 255.0, 81 / 255.0, 38 / 255.0), (224 / 255.0, 58 / 255.0, 18 / 255.0)
            elif tone == "green":
                bt, bb = (16 / 255.0, 185 / 255.0, 129 / 255.0), (4 / 255.0, 120 / 255.0, 87 / 255.0)
            else:
                bt, bb = (27 / 255.0, 91 / 255.0, 255 / 255.0), (17 / 255.0, 57 / 255.0, 166 / 255.0)
            grad_b = cairo_mod.LinearGradient(0, by, 0, by + b_box_h)
            grad_b.add_color_stop_rgb(0.0, *bt)
            grad_b.add_color_stop_rgb(1.0, *bb)
            cr.set_source(grad_b)
            cr.fill()
        _show_mk(mr["b_mk"], bx + (max_badge_w - mr["bw"]) * 0.5, by + (b_box_h - mr["bh"]) * 0.5 - 0.5)

        main_x = bx + max_badge_w + float(layout["row_gap_after_badge"])
        _show_mk(mr["main_mk"], main_x, ry + (row_h - mr["mh"]) * 0.5 - 0.5)

        if mr["sp_pill_w"] > 0:
            sp_h_box = max(18.0, float(mr["sp_h"]) + 5.0 * scale)
            sp_x = x0 + card_w - pad_x - float(mr["sp_pill_w"])
            sp_y = ry + (row_h - sp_h_box) * 0.5
            _cairo_rounded_rect_path(cr, sp_x, sp_y, float(mr["sp_pill_w"]), sp_h_box, min(5.5 * scale, sp_h_box * 0.5))
            if mr["is_snow_only"]:
                cr.set_source_rgba(224 / 255.0, 242 / 255.0, 254 / 255.0, 1.0)
                cr.fill_preserve()
                cr.set_source_rgba(125 / 255.0, 211 / 255.0, 252 / 255.0, 1.0)
            else:
                cr.set_source_rgba(243 / 255.0, 232 / 255.0, 255 / 255.0, 1.0)
                cr.fill_preserve()
                cr.set_source_rgba(221 / 255.0, 214 / 255.0, 254 / 255.0, 1.0)
            cr.set_line_width(1.0)
            cr.stroke()
            _show_mk(mr["sp_mk"], sp_x + float(layout["sp_pad_x"]), sp_y + (sp_h_box - mr["sp_h"]) * 0.5 - 0.5)

    if layout["hint_mk"]:
        _show_mk(layout["hint_mk"], x0 + pad_x, y0 + float(layout["hint_y"]))

    # 6. 中段 B：5 枚本命器材圆角微卡片
    measured_eqs = layout["measured_eqs"]
    if measured_eqs:
        eq_rad = 6.5 * scale
        ex = x0 + pad_x
        ey = y0 + float(layout["eq_y"])
        eq_h = float(layout["eq_h"])
        eq_icon_px = int(layout["eq_icon_px"])
        eq_gap = float(layout["eq_gap"])
        eq_pad_l = float(layout["eq_pad_l"])
        eq_inner_gap = float(layout["eq_inner_gap"])
        stat_box_h = float(layout["stat_box_h"])

        avail_eq_w = card_w - pad_x * 2.0
        raw_chips_w = sum(float(m["chip_w"]) for m in measured_eqs)
        extra_gap = 0.0
        if len(measured_eqs) > 1 and avail_eq_w > raw_chips_w + eq_gap * (len(measured_eqs) - 1):
            extra_gap = min(
                8.0 * scale,
                (avail_eq_w - raw_chips_w - eq_gap * (len(measured_eqs) - 1)) / (len(measured_eqs) - 1),
            )
        step_gap = eq_gap + extra_gap

        for me in measured_eqs:
            cw = float(me["chip_w"])
            _cairo_rounded_rect_path(cr, ex, ey, cw, eq_h, eq_rad)
            is_ob = bool(me.get("is_open_borrow", False))
            if is_ob:
                cr.set_source_rgba(248 / 255.0, 250 / 255.0, 252 / 255.0, 1.0)
                cr.fill_preserve()
                cr.save()
                cr.set_source_rgba(148 / 255.0, 163 / 255.0, 184 / 255.0, 1.0)
                cr.set_line_width(1.0)
                cr.set_dash([3.5 * scale, 2.5 * scale])
                cr.stroke()
                cr.restore()
                _show_mk(me["nm_mk"], ex + (cw - float(me["nw"])) * 0.5, ey + (eq_h - me["nh"]) * 0.5 - 0.5)
                ex += cw + step_gap
                continue
            elif me["is_borrow"]:
                cr.set_source_rgba(236 / 255.0, 253 / 255.0, 245 / 255.0, 1.0)
                cr.fill_preserve()
                cr.set_source_rgba(110 / 255.0, 231 / 255.0, 183 / 255.0, 1.0)
                cr.set_line_width(1.0)
                cr.stroke()
            elif me["active"]:
                cr.set_source_rgba(1.0, 1.0, 1.0, 1.0)
                cr.fill_preserve()
                cr.set_source_rgba(203 / 255.0, 216 / 255.0, 240 / 255.0, 1.0)
                cr.set_line_width(1.0)
                cr.stroke()
            else:
                cr.set_source_rgba(241 / 255.0, 245 / 255.0, 249 / 255.0, 1.0)
                cr.fill_preserve()
                cr.set_source_rgba(203 / 255.0, 213 / 255.0, 225 / 255.0, 1.0)
                cr.set_line_width(1.0)
                cr.stroke()

            cx = ex + eq_pad_l
            if me["icon_path"] and callable(get_equip_pixbuf_fn) and gdk_mod is not None:
                eq_pb = get_equip_pixbuf_fn(me["icon_path"], eq_icon_px)
                if eq_pb is not None:
                    iy = ey + (eq_h - eq_icon_px) * 0.5
                    cr.save()
                    _cairo_rounded_rect_path(cr, cx, iy, eq_icon_px, eq_icon_px, max(3.0, 3.5 * scale))
                    cr.clip()
                    gdk_mod.cairo_set_source_pixbuf(cr, eq_pb, cx, iy)
                    cr.paint()
                    cr.restore()
                    cx += eq_icon_px + eq_inner_gap

            if me["is_borrow"] and me["tag"]:
                tbw = float(me["tbox_w"])
                tby = ey + (eq_h - stat_box_h) * 0.5
                _cairo_rounded_rect_path(cr, cx, tby, tbw, stat_box_h, 4.0 * scale)
                cr.set_source_rgba(5 / 255.0, 150 / 255.0, 105 / 255.0, 1.0)
                cr.fill()
                _show_mk(me["tag_mk"], cx + (tbw - me["tw"]) * 0.5, tby + (stat_box_h - me["th"]) * 0.5 - 0.5)
                cx += tbw + 4.0 * scale

            _show_mk(me["nm_mk"], cx, ey + (eq_h - me["nh"]) * 0.5 - 0.5)
            cx += float(me["nw"])

            if not me["is_borrow"] and me["tag"]:
                cx += 5.0 * scale
                tbw = float(me["tbox_w"])
                tby = ey + (eq_h - stat_box_h) * 0.5
                s_bg = me["s_bg"]
                s_bd = me["s_bd"]
                _cairo_rounded_rect_path(cr, cx, tby, tbw, stat_box_h, 4.0 * scale)
                cr.set_source_rgba(s_bg[0] / 255.0, s_bg[1] / 255.0, s_bg[2] / 255.0, 1.0)
                cr.fill_preserve()
                cr.set_source_rgba(s_bd[0] / 255.0, s_bd[1] / 255.0, s_bd[2] / 255.0, 1.0)
                cr.set_line_width(0.9)
                cr.stroke()
                _show_mk(me["tag_mk"], cx + (tbw - me["tw"]) * 0.5, tby + (stat_box_h - me["th"]) * 0.5 - 0.5)

            ex += cw + step_gap

    if layout.get("borrow_alts_mk"):
        _show_mk(
            layout["borrow_alts_mk"],
            x0 + pad_x,
            y0 + float(layout["borrow_alts_y"]) + max(0.0, (16.0 * scale - float(layout.get("borrow_alts_h") or 0.0)) * 0.5),
        )

    # 7. 底栏（阵型 ｜ 星愿 + 可选提醒）
    if layout["has_footer"]:
        fy_cur = y0 + float(layout["footer_y"])
        if layout["foot_mk"]:
            _show_mk(layout["foot_mk"], x0 + pad_x, fy_cur + (float(layout["footer_line_h"]) - layout["foot_h"]) * 0.5 - 0.5)
            fy_cur += float(layout["footer_line_h"])
        al_pill_h = max(16.0, 18.0 * scale)
        al_line_h = float(layout["alert_line_h"])
        for ma in layout["measured_alerts"]:
            ax = x0 + pad_x
            ay = fy_cur + (al_line_h - al_pill_h) * 0.5
            p_bg = ma["p_bg"]
            p_bd = ma["p_bd"]
            _cairo_rounded_rect_path(cr, ax, ay, float(ma["tpill_w"]), al_pill_h, 4.0 * scale)
            cr.set_source_rgba(p_bg[0] / 255.0, p_bg[1] / 255.0, p_bg[2] / 255.0, 1.0)
            cr.fill_preserve()
            cr.set_source_rgba(p_bd[0] / 255.0, p_bd[1] / 255.0, p_bd[2] / 255.0, 1.0)
            cr.set_line_width(0.9)
            cr.stroke()
            _show_mk(ma["at_mk"], ax + float(layout["al_pill_pad_x"]), ay + (al_pill_h - ma["th"]) * 0.5 - 0.5)
            _show_mk(ma["ab_mk"], ax + float(ma["tpill_w"]) + float(layout["al_pill_gap"]), fy_cur + (al_line_h - ma["bh"]) * 0.5 - 0.5)
            fy_cur += al_line_h

    # 8. 最外层 1.5px 深墨蓝外描边 (#142342)
    _cairo_rounded_rect_path(cr, x0, y0, card_w, card_h, rad)
    cr.set_source_rgba(*HUD_INK_STROKE_RGBA)
    cr.set_line_width(1.5)
    cr.set_line_join(cairo_mod.LINE_JOIN_ROUND)
    cr.stroke()


class FloatingHUD(HUDControllerBase):
    BADGE_POOL_SIZE = 14
    HIDE_DEBOUNCE_MS = 80

    def __init__(self, strategy: dict, auto_play: bool, hud_config: Optional[dict] = None):
        os.environ["GDK_BACKEND"] = "x11"
        if "DISPLAY" not in os.environ:
            os.environ["DISPLAY"] = ":1"
        import cairo
        import gi
        gi.require_version("Gtk", "3.0")
        gi.require_version("Gdk", "3.0")
        gi.require_version("GdkPixbuf", "2.0")
        gi.require_version("PangoCairo", "1.0")
        from gi.repository import Gtk, Gdk, GdkPixbuf, GLib, Pango, PangoCairo

        self.cairo = cairo
        self.Gtk = Gtk
        self.Gdk = Gdk
        self.GdkPixbuf = GdkPixbuf
        self.GLib = GLib
        self.Pango = Pango
        self.PangoCairo = PangoCairo
        from collections import OrderedDict as _OrderedDict
        self._pixbuf_cache = {}
        self._q_avatar_pixbuf_cache = _OrderedDict()
        self._active_char_id = None
        self.equip_icons_data = []
        self._pregame_layout_cache = None
        self._pregame_layout_sig = None
        self._pregame_header_h = 38
        self._pregame_pos_pill_rect = None
        self._pos_pill_pressed = False
        self.on_pregame_pos_cycle_cb = None
        self.on_pregame_pos_reset_cb = None
        self._main_pending_reveal = False
        self._main_reveal_src_id = None
        self._main_reveal_target_size = None
        self._main_visible_opacity = 1.0
        self._main_draw_seq = 0
        self._main_last_drawn_size: Optional[tuple[int, int]] = None

        self._init_controller_base(
            strategy=strategy,
            auto_play=auto_play,
            stat_names=STAT_NAMES,
            hud_config=hud_config if hud_config is not None else load_hud_config(),
            anchors=load_ui_anchor_coords(),
            get_whistle_step_fn=get_whistle_step,
            note_markup_fn=format_character_note_advice_hud_markup,
            compute_view_mode_fn=compute_active_hud_view_mode,
            format_turn_header_fn=format_hud_turn_header,
            format_weekday_tips_fn=format_weekday_hud_tips,
            format_weekday_shop_tip_fn=format_weekday_shop_tip,
            extract_weekday_shop_badge_fn=extract_weekday_shop_badge,
            extract_weekday_shop_items_fn=extract_weekday_shop_items,
            check_synergy_fn=check_lineup_and_equip_synergy,
            get_char_role_tags_fn=get_char_role_tags,
            store_item_catalog=STORE_ITEM_CATALOG,
        )

        # 默认开启「原生按钮贴身角标 + 顶部/底部状态胶囊」模式（风格切换统一在控制台/配置中调整）
        self.diegetic_mode = bool((self.hud_config or {}).get("diegetic_mode", True))
        self.follow_game_focus = bool((self.hud_config or {}).get("follow_game_focus", True))
        self._game_window_focused = True
        self._focus_hidden = False
        self._pending_focus_hide_src_id = None
        self._focus_tracker = None
        self._active_view_mode = "ycjm01"
        self._last_turn_extra_tip = ""
        self._last_note_scan_badge = ""
        self._last_note_scan_status = ""

        # 主窗口：POPUP (override_redirect=True)，在角标模式下作为底部深海蓝槽迷你条，经典模式下作为右上角紧凑卡片
        self.win = Gtk.Window(type=Gtk.WindowType.POPUP)
        self.win.set_title("🏀 星奈育成军师 HUD")
        self.win.set_keep_above(True)
        self.win.set_accept_focus(False)
        self.win.set_focus_on_map(False)
        self.win.set_decorated(False)
        self.win.set_resizable(False)
        self.win.set_app_paintable(True)

        screen = self.win.get_screen()
        visual = screen.get_rgba_visual() if screen else None
        if visual and screen.is_composited():
            self.win.set_visual(visual)

        self.win.connect("draw", self._on_draw_bg)
        self.win.connect("delete-event", lambda *_a: True)

        self.collapsed = False
        self._trough_hidden = False
        self.full_markup = ""
        self.tip_markup = ""
        self.trough_markup = "待命｜进入选人或育成自动贴标"
        self.mini_markup = "<span foreground='#FFB703' weight='bold'>★ 星奈待命</span>"
        self.custom_offset = None          # 经典卡片模式相对游戏左上角偏移
        self.trough_custom_offset = None   # 底部深海蓝槽模式相对游戏左上角偏移
        self.manual_pos = None
        self.drag_active = False
        self.drag_start_root = (0, 0)
        self.drag_start_win = (0, 0)
        self._drag_ctrl = HoldToDragController()
        self._drag_anim_src_id = None
        self._drag_base_pos: Optional[tuple[int, int]] = None
        self.last_game_rect = None
        self.on_auto_scan_cb = None
        self._prev_btn1 = False
        self._prev_btn2 = False
        self._prev_btn3 = False
        self._last_btn1_press_ts = 0.0
        self._last_btn1_press_pos = (0, 0)
        self._last_toggle_ts = 0.0
        self._last_scan_ts = 0.0
        self._closing = False
        self._pending_hide_src_id = None
        self._last_rect_query_ts = 0.0
        self._last_topmost_raise_ts = 0.0
        self._rect_query_inflight = False
        self._async_rect_result = None
        self._async_rect_ready = False
        self._gdk_display = self.win.get_display()
        # 常驻开启根级 GDK X11 异步错误陷阱（深度始终 >= 1），防止 cosmic-comp Xwayland 在高频 POPUP 显隐/改尺寸时
        # 偶发异步 BadWindow/BadDrawable 落入 GTK 内部帧循环触发 C 层 _exit(1) 导致 HUD 莫名静默退出
        self._root_x11_trap_active = False
        if self._gdk_display:
            self._gdk_display.error_trap_push()
            self._root_x11_trap_active = True
        self._gdk_root = screen.get_root_window() if screen else None
        seat = self._gdk_display.get_default_seat() if self._gdk_display else None
        self._gdk_pointer = seat.get_pointer() if seat else None

        # 预分配 8 枚点击穿透微窗池 + 1 枚独立跟拍状态胶囊（与育成角标完全解耦）
        self.badge_pool = [
            BadgePillWindow(Gtk, Gdk, cairo, Pango, self._gdk_display)
            for _ in range(self.BADGE_POOL_SIZE)
        ]
        self._live_scan_pill = BadgePillWindow(Gtk, Gdk, cairo, Pango, self._gdk_display)
        self._live_scan_sig = None
        self._active_badge_specs = []

        vbox = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)

        drag_mask = (
            Gdk.EventMask.BUTTON_PRESS_MASK
            | Gdk.EventMask.BUTTON_RELEASE_MASK
            | Gdk.EventMask.POINTER_MOTION_MASK
            | Gdk.EventMask.BUTTON1_MOTION_MASK
        )
        self.header_ev = Gtk.EventBox()
        self.header_ev.set_visible_window(False)
        self.header_ev.set_size_request(-1, 26)
        self.header_ev.add_events(drag_mask)
        self.header_ev.connect("button-press-event", self._on_header_press)
        self.header_ev.connect("button-release-event", self._on_header_release)
        self.header_ev.connect("motion-notify-event", self._on_header_motion)

        header_hbox = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        header_hbox.set_margin_start(6)
        header_hbox.set_margin_end(8)
        header_hbox.set_margin_top(6)
        header_hbox.set_margin_bottom(5)

        self.header_avatar = Gtk.Image()
        self.header_avatar.set_no_show_all(True)
        header_hbox.pack_start(self.header_avatar, False, False, 0)

        self.slot_tag_label = Gtk.Label()
        self.slot_tag_label.set_no_show_all(True)
        self.slot_tag_label.set_xalign(0.5)
        self.slot_tag_label.set_yalign(0.5)
        self.slot_tag_label.set_margin_start(8)
        self.slot_tag_label.set_margin_end(11)
        self.slot_tag_label.set_margin_top(2)
        self.slot_tag_label.set_margin_bottom(2)
        header_hbox.pack_start(self.slot_tag_label, False, False, 0)

        self.header_label = Gtk.Label()
        self.header_label.set_xalign(0.0)
        self.header_label.set_yalign(0.5)
        header_hbox.pack_start(self.header_label, True, True, 0)

        self.focus_btn_label = Gtk.Label()
        self.focus_btn_label.set_no_show_all(True)
        self.focus_btn_label.set_xalign(0.5)
        self.focus_btn_label.set_yalign(0.5)
        self.focus_btn_label.set_margin_start(8)
        self.focus_btn_label.set_margin_end(8)
        self.focus_btn_label.set_margin_top(2)
        self.focus_btn_label.set_margin_bottom(2)
        header_hbox.pack_end(self.focus_btn_label, False, False, 0)

        self.header_ev.add(header_hbox)
        vbox.pack_start(self.header_ev, False, False, 0)

        self.rows_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        self.rows_box.set_margin_start(12)
        self.rows_box.set_margin_end(14)
        self.rows_box.set_margin_top(5)
        self.rows_box.set_margin_bottom(6)
        vbox.pack_start(self.rows_box, False, False, 0)

        self.equip_strip_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.equip_strip_box.set_no_show_all(True)
        self.equip_strip_box.set_margin_start(12)
        self.equip_strip_box.set_margin_end(14)
        self.equip_strip_box.set_margin_top(0)
        self.equip_strip_box.set_margin_bottom(6)
        vbox.pack_start(self.equip_strip_box, False, False, 0)

        self.tip_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        self.tip_box.set_no_show_all(True)
        self.tip_box.set_margin_start(12)
        self.tip_box.set_margin_end(14)
        self.tip_box.set_margin_top(4)
        self.tip_box.set_margin_bottom(6)
        self.tip_label = Gtk.Label()
        self.tip_label.set_xalign(0.0)
        self.tip_label.set_yalign(0.5)
        self.tip_label.set_line_wrap(True)
        self.tip_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
        self.tip_label.set_max_width_chars(56)
        self.tip_box.pack_start(self.tip_label, False, False, 0)
        vbox.pack_start(self.tip_box, False, False, 0)

        # 原生 Cairo/PangoCairo 选人配装漫画贴纸画布占位（非 initactor 时隐藏，零 GTK Label 排版抖动）
        self.pregame_canvas = Gtk.DrawingArea()
        self.pregame_canvas.set_no_show_all(True)
        self.pregame_canvas.add_events(drag_mask)
        self.pregame_canvas.connect("button-press-event", self._on_header_press)
        self.pregame_canvas.connect("button-release-event", self._on_header_release)
        self.pregame_canvas.connect("motion-notify-event", self._on_header_motion)
        vbox.pack_start(self.pregame_canvas, False, False, 0)

        self.win.add(vbox)
        self.win.connect("size-allocate", self._on_size_allocate)

        self.slot_tag_text = "星奈"
        mode_str = "自动代打" if auto_play else "实时军师"
        self._update_header(
            f"<span weight='bold' foreground='#1B5BFF'>★ 星奈 · {mode_str}</span>  "
            f"<span size='x-small' foreground='#526585'>长按 0.5s 调位</span>"
        )
        init_body = "<span foreground='#334155'>监听中，进入选人或育成自动贴标</span>"
        init_tip = "<span foreground='#526585'>长按顶栏 0.5s 解锁拖动（自动记住位置） · 右键折叠</span>"
        self.set_markup(
            init_body,
            mini_summary="<span foreground='#1B5BFF' weight='bold'>★ 星奈待命</span>",
            tip_markup=init_tip,
            trough_summary="待命｜进入选人或育成自动贴标",
        )

        # 启动只读游戏窗口焦点追踪器（COSMIC Wayland 0ms 事件流 / X11 兜底），避免启动瞬间在桌面闪现
        try:
            self._focus_tracker = LinuxGameFocusTracker(
                window_title="篮球少女：飞跃巅峰",
                on_change=self._on_game_focus_changed_threadsafe,
            )
            self._focus_tracker.start()
            self._focus_tracker.wait_ready(timeout=0.20)
            self._game_window_focused = bool(self._focus_tracker.is_game_active())
        except Exception:
            self._focus_tracker = None
            self._game_window_focused = True
        self._focus_hidden = bool(self.follow_game_focus and not self._game_window_focused)

        # 首次映射前保持屏内安全坐标 + 透明启动（避免在 (-8192,-8192) 首次 XMapWindow 导致 cosmic-comp 丢窗）
        if self._focus_hidden:
            self.Gtk.Widget.set_opacity(self.win, 0.0)
            self._main_visible_opacity = 0.0
        self.win.move(1280, 72)
        self.win.show_all()
        while Gtk.events_pending():
            Gtk.main_iteration()
        self.sync_position_and_raise(force=True)
        while Gtk.events_pending():
            Gtk.main_iteration()
        GLib.timeout_add(400, self.sync_position_and_raise)
        GLib.timeout_add(250, self._sync_live_scan_overlay)
        if self._gdk_display:
            GLib.timeout_add_seconds(30, self._rotate_root_x11_trap)
        if self._gdk_root and self._gdk_pointer:
            GLib.timeout_add(25, self._poll_x11_pointer)

    def _rotate_root_x11_trap(self):
        """无缝轮换根级 X11 错误陷阱（先 push 新陷阱再 pop_ignored 旧陷阱，确保陷阱深度任何瞬间绝不归零）。"""
        if getattr(self, "_closing", False) or not self._gdk_display:
            return False
        try:
            self._gdk_display.error_trap_push()
            if self._root_x11_trap_active:
                self._gdk_display.error_trap_pop_ignored()
            self._root_x11_trap_active = True
        except Exception:
            pass
        return True

    def _is_effectively_hidden(self) -> bool:
        return bool(self._scene_hidden or getattr(self, "_focus_hidden", False))

    def _cancel_deferred_focus_hide(self) -> None:
        src_id = getattr(self, "_pending_focus_hide_src_id", None)
        if src_id is not None:
            self._pending_focus_hide_src_id = None
            try:
                self._cancel_timer(src_id)
            except Exception:
                pass

    def _cancel_main_reveal_timer(self) -> None:
        src_id = getattr(self, "_main_reveal_src_id", None)
        if src_id is not None:
            self._main_reveal_src_id = None
            try:
                self.GLib.source_remove(src_id)
            except Exception:
                pass

    def _reveal_main_if_pending(self) -> bool:
        self._main_reveal_src_id = None
        if (
            getattr(self, "_closing", False)
            or self._is_effectively_hidden()
            or (self.diegetic_mode and getattr(self, "_trough_hidden", False))
        ):
            self._main_pending_reveal = False
            self._main_reveal_target_size = None
            return False
        if self._main_pending_reveal:
            self._main_pending_reveal = False
            self._main_reveal_target_size = None
            ctrl = getattr(self, "_drag_ctrl", None)
            target_op = 0.85 if (ctrl is not None and ctrl.is_unlocked()) else 1.0
            if self._gdk_display:
                self._gdk_display.error_trap_push()
            try:
                self.Gtk.Widget.set_opacity(self.win, target_op)
                self._main_visible_opacity = target_op
                gdk_win = self.win.get_window()
                if gdk_win:
                    gdk_win.raise_()
                self._raise_live_scan_badge_if_needed()
                if self._gdk_display:
                    self._gdk_display.flush()
            finally:
                if self._gdk_display:
                    self._gdk_display.error_trap_pop_ignored()
        return False

    def _hide_overlay_offscreen(self, clear_specs: bool = False, hide_live_scan: bool = False) -> None:
        """保持窗口映射并透明移至屏外 + 置空点击区，避免 cosmic-comp 高频 unmap/map 导致丢窗。"""
        self._cancel_main_reveal_timer()
        self._main_pending_reveal = False
        self._main_reveal_target_size = None
        if clear_specs:
            self._active_badge_specs = []
        for pill in getattr(self, "badge_pool", ()):
            pill.hide_pill()
        if hide_live_scan:
            self._hide_live_scan_badge()
        if self._gdk_display:
            self._gdk_display.error_trap_push()
        try:
            cur_x, cur_y = self.win.get_position()
            already_offscreen = (
                cur_x <= -4000
                and cur_y <= -4000
                and float(getattr(self, "_main_visible_opacity", 1.0)) <= 0.001
            )
            if not already_offscreen:
                self.Gtk.Widget.set_opacity(self.win, 0.0)
                self._main_visible_opacity = 0.0
                if cur_x > -4000 or cur_y > -4000:
                    self.win.move(-8192, -8192)
                gdk_win = self.win.get_window()
                if gdk_win:
                    empty_reg = self.cairo.Region(self.cairo.RectangleInt(0, 0, 0, 0))
                    gdk_win.input_shape_combine_region(empty_reg, 0, 0)
                self.win.queue_draw()
        finally:
            if self._gdk_display:
                self._gdk_display.error_trap_pop_ignored()

    def _on_game_focus_changed_threadsafe(self, is_active: bool) -> None:
        if getattr(self, "_closing", False):
            return
        try:
            self.GLib.idle_add(self._handle_game_focus_change, bool(is_active))
        except Exception:
            pass

    def _commit_deferred_focus_hide(self) -> bool:
        self._pending_focus_hide_src_id = None
        if getattr(self, "_closing", False):
            return False
        want_hidden = bool(self.follow_game_focus and not self._game_window_focused)
        if want_hidden:
            drag_ctrl = getattr(self, "_drag_ctrl", None)
            if self.drag_active or (drag_ctrl is not None and (drag_ctrl.is_arming() or drag_ctrl.is_unlocked())):
                return False
            self._set_focus_hidden(True)
        return False

    def _handle_game_focus_change(self, is_active: bool) -> bool:
        if getattr(self, "_closing", False):
            return False
        self._game_window_focused = bool(is_active)
        want_hidden = bool(self.follow_game_focus and not self._game_window_focused)
        if not want_hidden:
            self._cancel_deferred_focus_hide()
            self._set_focus_hidden(False)
            return False
        if self._focus_hidden:
            return False
        # 切出游戏 60ms 极短防抖，合并切工作区/Alt+Tab 瞬间合成器双包抖动
        if getattr(self, "_pending_focus_hide_src_id", None) is None:
            try:
                self._pending_focus_hide_src_id = self._schedule_timer_ms(60, self._commit_deferred_focus_hide)
            except Exception:
                self._pending_focus_hide_src_id = None
                self._set_focus_hidden(True)
        return False

    def _set_focus_hidden(self, hidden: bool) -> None:
        hidden = bool(hidden)
        if not hidden:
            self._cancel_deferred_focus_hide()
        if self._focus_hidden == hidden:
            if hidden:
                self._hide_overlay_offscreen(clear_specs=False, hide_live_scan=True)
            return
        self._focus_hidden = hidden
        if hidden:
            self.drag_active = False
            self._hide_overlay_offscreen(clear_specs=False, hide_live_scan=True)
        else:
            if not self._scene_hidden:
                self._apply_current_markup(sync_badges=True)
            self._sync_live_scan_overlay(force=True)

    def set_follow_game_focus(self, enabled: bool) -> None:
        want = bool(enabled)
        if want == self.follow_game_focus:
            return
        self.follow_game_focus = want
        if self._focus_tracker is not None:
            self._game_window_focused = bool(self._focus_tracker.is_game_active())
        self._cancel_deferred_focus_hide()
        self._set_focus_hidden(bool(self.follow_game_focus and not self._game_window_focused))

    def hide_all_badges(self):
        self._active_badge_specs = []
        for pill in self.badge_pool:
            pill.hide_pill()

    def _apply_badge_specs(self, specs: list):
        """将计算出的风格B角标规格投射到微窗复用池（支持 left_of_prev 与 row_group 水平居中无重叠排布）。"""
        self._active_badge_specs = list(specs or [])
        if getattr(self, "_closing", False) or not self.diegetic_mode or self._is_effectively_hidden():
            for pill in self.badge_pool:
                pill.hide_pill()
            return
        rect = self.last_game_rect or self._query_game_rect()
        if not rect:
            for pill in self.badge_pool:
                pill.hide_pill()
            return
        self.last_game_rect = rect
        content_rect = compute_game_content_box(rect) or rect
        gh = content_rect[3]
        active_specs = self._active_badge_specs[: len(self.badge_pool)]

        row_groups: dict[str, list[int]] = {}
        for idx, sp in enumerate(active_specs):
            rg = sp.get("row_group")
            if rg:
                row_groups.setdefault(str(rg), []).append(idx)

        override_boxes: dict[int, tuple[int, int, int, int]] = {}
        if row_groups:
            scale_gap = max(0.80, min(1.30, max(360, int(gh or 1080)) / 1080.0))
            default_gap = max(6, int(round(10 * scale_gap)))
            for grp_indices in row_groups.values():
                sizes: list[tuple[int, int]] = []
                for i in grp_indices:
                    sp = active_specs[i]
                    pw, ph = self.badge_pool[i].prepare_and_measure(
                        markup=sp.get("markup", ""),
                        rect=rect,
                        style_key=sp.get("style", "best"),
                        left_markup=sp.get("left", ""),
                        right_markup=sp.get("right", ""),
                        with_tail=bool(sp.get("tail", False)),
                        font_scale=float(sp.get("font_scale", 1.0)),
                        item_rarity=str(sp.get("item_rarity") or ""),
                    )
                    sizes.append((pw, ph))
                first_sp = active_specs[grp_indices[0]]
                row_boxes = layout_badge_row_positions(
                    content_rect,
                    sizes,
                    rx=float(first_sp.get("rx", 0.5)),
                    ry=float(first_sp.get("ry", 0.918)),
                    gap_px=int(first_sp.get("row_gap", default_gap) or default_gap),
                    min_top_y=30,
                )
                for i, box in zip(grp_indices, row_boxes):
                    override_boxes[i] = box

        prev_box = None
        for idx, pill in enumerate(self.badge_pool):
            if idx < len(active_specs):
                sp = active_specs[idx]
                prev_box = pill.show_at(
                    markup=sp.get("markup", ""),
                    rect=rect,
                    rx=sp.get("rx", 0.5),
                    ry=sp.get("ry", 0.5),
                    anchor=sp.get("anchor", "right"),
                    style_key=sp.get("style", "best"),
                    dx_px=sp.get("dx", 0),
                    dy_px=sp.get("dy", 0),
                    left_markup=sp.get("left", ""),
                    right_markup=sp.get("right", ""),
                    with_tail=bool(sp.get("tail", False)),
                    font_scale=float(sp.get("font_scale", 1.0)),
                    left_of_box=(prev_box if sp.get("left_of_prev") else None),
                    override_box=override_boxes.get(idx),
                    item_rarity=str(sp.get("item_rarity") or ""),
                )
            else:
                pill.hide_pill()
        if self._gdk_display:
            try:
                self._gdk_display.flush()
            except Exception:
                pass

    def _is_pregame_card_mode(self) -> bool:
        return bool(
            self._active_view_mode == "initactor"
            and isinstance(getattr(self, "_last_pregame_card", None), dict)
            and (self.diegetic_mode or not self.collapsed)
        )

    def _get_pregame_focus_and_drag(self) -> tuple[str, str]:
        fc = _normalize_focus_dict((self.hud_config or {}).get("focus"))
        st_id = fc["stat"]
        focus_txt = f"◆ {STAT_NAMES.get(st_id, '投射')}" if st_id is not None else ""
        drag_status = ""
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is not None:
            vs = ctrl.get_visual_state()
            if vs.get("phase") == "unlocked":
                drag_status = "snapped" if vs.get("snapped_center") else "dragging"
        return focus_txt, drag_status

    def _compute_pregame_card_layout(self) -> Optional[dict]:
        card = getattr(self, "_last_pregame_card", None)
        if not isinstance(card, dict):
            self._pregame_layout_cache = None
            self._pregame_layout_sig = None
            return None
        gh = self.last_game_rect[3] if self.last_game_rect else 1080
        focus_txt, drag_status = self._get_pregame_focus_and_drag()
        sig = (
            id(card),
            card.get("char_id"),
            card.get("char_name"),
            card.get("pos_code"),
            card.get("pos_cn"),
            bool(card.get("is_cross_pos", False)),
            len(card.get("rows") or ()),
            len(card.get("equip_items") or ()),
            len(card.get("borrow_alts") or ()),
            card.get("formation_short"),
            card.get("wish_short"),
            len(card.get("alerts") or ()),
            int(gh or 1080),
            focus_txt,
            drag_status,
        )
        if self._pregame_layout_cache is not None and self._pregame_layout_sig == sig:
            return self._pregame_layout_cache
        layout = measure_pregame_card_cairo(
            self.cairo,
            self.Pango,
            self.PangoCairo,
            card,
            gh=gh,
            focus_badge=focus_txt,
            drag_status=drag_status,
            has_equip_icon_fn=lambda p, sz: bool(self._load_scaled_pixbuf(p, size=sz) is not None),
        )
        self._pregame_layout_cache = layout
        self._pregame_layout_sig = sig
        self._pregame_header_h = max(32, int(round(layout["header_h"] + layout["y0"])))
        self._pregame_pos_pill_rect = layout.get("pos_pill_rect")
        return layout

    def _maybe_finish_main_reveal_after_draw(self, w: int, h: int) -> None:
        self._main_draw_seq = int(getattr(self, "_main_draw_seq", 0)) + 1
        self._main_last_drawn_size = (int(w), int(h))
        if not getattr(self, "_main_pending_reveal", False) or self._is_effectively_hidden():
            return
        tgt = getattr(self, "_main_reveal_target_size", None)
        if tgt is None or (abs(w - int(tgt[0])) <= 6 and abs(h - int(tgt[1])) <= 6):
            self.GLib.idle_add(self._reveal_main_if_pending, priority=self.GLib.PRIORITY_HIGH_IDLE)

    def _on_draw_bg(self, widget, cr):
        if getattr(self, "_closing", False) or self._is_effectively_hidden():
            cr.set_operator(self.cairo.OPERATOR_CLEAR)
            cr.paint()
            return True
        import math

        cr.set_operator(self.cairo.OPERATOR_CLEAR)
        cr.paint()
        cr.set_operator(self.cairo.OPERATOR_OVER)

        alloc = widget.get_allocation()
        w, h = max(4, alloc.width), max(4, alloc.height)

        if self._is_pregame_card_mode():
            layout = self._compute_pregame_card_layout()
            if layout is not None:
                draw_pregame_card_cairo(
                    cr,
                    self.cairo,
                    self.Gdk,
                    self.PangoCairo,
                    layout,
                    get_avatar_pixbuf_fn=self._build_q_avatar_pixbuf,
                    get_equip_pixbuf_fn=self._load_scaled_pixbuf,
                )
                rad_pg = min(11.5 * float(layout["scale"]), float(layout["header_h"]) * 0.5)
                self._draw_drag_overlay_fx(
                    cr,
                    float(layout["card_w"]),
                    float(layout["card_h"]),
                    rad_pg,
                    x_off=float(layout["x0"]),
                    y_off=float(layout["y0"]),
                    is_native_slot=False,
                )
                self._maybe_finish_main_reveal_after_draw(w, h)
                return True

        is_initactor_card = self.diegetic_mode and (self._active_view_mode == "initactor") and bool(
            self.equip_icons_data or self.full_markup
        )
        is_native_slot = self.diegetic_mode and not is_initactor_card

        def _rounded_rect_path(x0, y0, rw, rh, rad):
            rad = min(rad, rw / 2.0, rh / 2.0)
            cr.new_sub_path()
            cr.arc(x0 + rw - rad, y0 + rad, rad, -math.pi / 2, 0)
            cr.arc(x0 + rw - rad, y0 + rh - rad, rad, 0, math.pi / 2)
            cr.arc(x0 + rad, y0 + rh - rad, rad, math.pi / 2, math.pi)
            cr.arc(x0 + rad, y0 + rad, rad, math.pi, 3 * math.pi / 2)
            cr.close_path()

        if is_native_slot:
            # 顶栏漫画贴纸胶囊（与 Windows Pillow 同源：奶白底 #F8FCFF + 1.5px #142342 描边 + 2px 硬阴影 + 速度线）
            pw = max(4.0, w - 4.0)
            ph = max(4.0, h - 4.0)
            r = min(12.0, ph / 2.0)

            # 1. 轻巧 2px 硬偏移阴影
            _rounded_rect_path(3.0, 3.0, pw, ph, r)
            cr.set_source_rgba(*HUD_SHADOW_RGBA)
            cr.fill()

            # 2. 画纸奶白主体底板 (#F8FCFF / 底槽 #F5F8FF)
            _rounded_rect_path(1.0, 1.0, pw, ph, r)
            if self._uses_bottom_trough():
                cr.set_source_rgba(245 / 255.0, 248 / 255.0, 255 / 255.0, 0.98)
            else:
                cr.set_source_rgba(HUD_PAPER_RGB[0], HUD_PAPER_RGB[1], HUD_PAPER_RGB[2], 0.99)
            cr.fill_preserve()

            # 3. 右端极淡斜向漫画速度线
            cr.save()
            cr.clip()
            slope = 7.0
            right_edge = 1.0 + pw
            for offset_r, thick, alpha in ((5.5, 3.6, 0.10), (13.0, 2.2, 0.075), (19.5, 1.4, 0.05)):
                tx_s = right_edge - offset_r + slope * 0.35
                bx_s = right_edge - offset_r - slope * 0.65
                cr.new_path()
                cr.move_to(tx_s, 0.0)
                cr.line_to(tx_s + thick, 0.0)
                cr.line_to(bx_s + thick, ph + 2.0)
                cr.line_to(bx_s, ph + 2.0)
                cr.close_path()
                cr.set_source_rgba(27 / 255.0, 91 / 255.0, 255 / 255.0, alpha)
                cr.fill()
            cr.restore()

            # 4. 1.5px 深墨蓝细描边 (#142342)
            _rounded_rect_path(1.0, 1.0, pw, ph, r)
            cr.set_source_rgba(*HUD_INK_STROKE_RGBA)
            cr.set_line_width(1.5)
            cr.set_line_join(self.cairo.LINE_JOIN_ROUND)
            cr.stroke()

            if self.slot_tag_label.get_visible():
                ta = self.slot_tag_label.get_allocation()
                tx = max(4.0, ta.x - 7.0)
                ty = 4.5
                tw = max(36.0, ta.width + 15.0)
                th = max(16.0, ph - 7.0)
                slant_t = 6.0
                cr.save()
                cr.new_path()
                t_r = min(6.5, th / 2.0)
                cr.arc(tx + t_r, ty + t_r, t_r, math.pi, 3 * math.pi / 2)
                cr.line_to(tx + tw, ty)
                cr.line_to(tx + tw - slant_t, ty + th)
                cr.arc(tx + t_r, ty + th - t_r, t_r, math.pi / 2, math.pi)
                cr.close_path()
                grad_t = self.cairo.LinearGradient(0, ty, 0, ty + th)
                grad_t.add_color_stop_rgb(0.0, 27 / 255.0, 91 / 255.0, 255 / 255.0)
                grad_t.add_color_stop_rgb(1.0, 17 / 255.0, 57 / 255.0, 166 / 255.0)
                cr.set_source(grad_t)
                cr.fill()
                cr.restore()
            if self.focus_btn_label.get_visible():
                fa = self.focus_btn_label.get_allocation()
                fc = _normalize_focus_dict((self.hud_config or {}).get("focus"))
                if fa.width > 6 and fc["stat"] is not None:
                    fx = max(4.0, fa.x - 6.0)
                    fy = 4.5
                    fw = min(pw - fx - 3.0, max(32.0, fa.width + 12.0))
                    fh = max(16.0, ph - 7.0)
                    _rounded_rect_path(fx, fy, fw, fh, min(7.5, fh / 2.0))
                    grad_f = self.cairo.LinearGradient(0, fy, 0, fy + fh)
                    grad_f.add_color_stop_rgb(0.0, 255 / 255.0, 81 / 255.0, 38 / 255.0)
                    grad_f.add_color_stop_rgb(1.0, 224 / 255.0, 58 / 255.0, 18 / 255.0)
                    cr.set_source(grad_f)
                    cr.fill_preserve()
                    cr.set_source_rgba(*HUD_INK_STROKE_RGBA)
                    cr.set_line_width(1.1)
                    cr.stroke()
            self._draw_drag_overlay_fx(cr, pw, ph, r, x_off=1.0, y_off=1.0, is_native_slot=True)
            self._maybe_finish_main_reveal_after_draw(w, h)
            return False

        # 选人配装展开卡片 & 经典紧凑悬浮卡片（统一升级为新版奶白画纸漫画硬边贴纸风）
        pw = max(4.0, w - 4.0)
        ph = max(4.0, h - 4.0)
        r = min(11.0, ph / 2.0)

        # 1. 轻巧 2px 硬偏移阴影（与顶栏胶囊/角标同源）
        _rounded_rect_path(3.0, 3.0, pw, ph, r)
        cr.set_source_rgba(*HUD_SHADOW_RGBA)
        cr.fill()

        # 2. 画纸奶白主体底板 (#F8FCFF)
        _rounded_rect_path(1.0, 1.0, pw, ph, r)
        cr.set_source_rgba(HUD_PAPER_RGB[0], HUD_PAPER_RGB[1], HUD_PAPER_RGB[2], 0.985)
        cr.fill_preserve()

        # 3. 卡片内部裁切层：浅冰蓝标题栏 + 右端漫画速度线 + 底部浅蓝提示槽
        # （选人配装卡与训练顶栏胶囊视觉统一，去掉顶部三色彩带保持清爽）
        cr.save()
        cr.clip()

        ribbon_h = 0.0 if is_initactor_card else 3.2
        if ribbon_h > 0.0:
            # 经典紧凑卡片保留顶部 3px 校园运动三色彩带
            cr.set_source_rgb(27 / 255.0, 91 / 255.0, 255 / 255.0)
            cr.rectangle(1.0, 1.0, pw * 0.52, ribbon_h)
            cr.fill()
            cr.set_source_rgb(255 / 255.0, 81 / 255.0, 38 / 255.0)
            cr.rectangle(1.0 + pw * 0.52, 1.0, pw * 0.30, ribbon_h)
            cr.fill()
            cr.set_source_rgb(255 / 255.0, 183 / 255.0, 3 / 255.0)
            cr.rectangle(1.0 + pw * 0.82, 1.0, pw * 0.18 + 1.0, ribbon_h)
            cr.fill()

        h_alloc = self.header_ev.get_allocation()
        hdr_h = max(30.0, float(h_alloc.height) if h_alloc.height > 1 else 32.0)
        is_expanded_card = (not self.collapsed or is_initactor_card) and h > 36

        # 浅冰蓝标题衬底
        cr.set_source_rgba(239 / 255.0, 245 / 255.0, 255 / 255.0, 0.97)
        cr.rectangle(1.0, 1.0 + ribbon_h, pw, max(20.0, hdr_h - ribbon_h + 1.0))
        cr.fill()

        # 标题栏右端极淡 3 条斜向漫画速度线
        slope = 7.0
        right_edge = 1.0 + pw
        hdr_bottom = 1.0 + hdr_h + 1.0
        for offset_r, thick, alpha in ((6.0, 3.6, 0.095), (13.5, 2.2, 0.07), (20.0, 1.4, 0.045)):
            tx_s = right_edge - offset_r + slope * 0.35
            bx_s = right_edge - offset_r - slope * 0.65
            cr.new_path()
            cr.move_to(tx_s, 1.0 + ribbon_h)
            cr.line_to(tx_s + thick, 1.0 + ribbon_h)
            cr.line_to(bx_s + thick, hdr_bottom)
            cr.line_to(bx_s, hdr_bottom)
            cr.close_path()
            cr.set_source_rgba(27 / 255.0, 91 / 255.0, 255 / 255.0, alpha)
            cr.fill()

        if is_expanded_card:
            # 标题栏底部分隔线
            cr.set_source_rgba(20 / 255.0, 35 / 255.0, 66 / 255.0, 0.18)
            cr.set_line_width(1.1)
            cr.move_to(1.0, hdr_bottom)
            cr.line_to(1.0 + pw, hdr_bottom)
            cr.stroke()

            # 底部提示槽 (#EEF4FF 浅冰蓝底 + 细分割线)
            if self.tip_box.get_visible():
                t_alloc = self.tip_box.get_allocation()
                if t_alloc.y > hdr_h + 4:
                    div_y = float(t_alloc.y) - 4.0
                    cr.set_source_rgba(234 / 255.0, 241 / 255.0, 255 / 255.0, 0.88)
                    cr.rectangle(1.0, div_y, pw, max(0.0, 1.0 + ph - div_y))
                    cr.fill()
                    cr.set_source_rgba(20 / 255.0, 35 / 255.0, 66 / 255.0, 0.14)
                    cr.set_line_width(1.0)
                    cr.move_to(10.0, div_y + 0.5)
                    cr.line_to(pw - 9.0, div_y + 0.5)
                    cr.stroke()
        cr.restore()

        # 4. 左侧斜切宝蓝标签块（如「选人配装」「经典卡片」）
        if self.slot_tag_label.get_visible():
            ta = self.slot_tag_label.get_allocation()
            if ta.width > 6:
                tx = max(5.0, float(ta.x) - 6.0)
                ty = max(6.5, float(ta.y) - 1.5)
                tw = max(36.0, float(ta.width) + 14.0)
                th = max(18.0, float(ta.height) + 3.0)
                slant_t = 6.0
                cr.save()
                cr.new_path()
                t_r = min(6.0, th / 2.0)
                cr.arc(tx + t_r, ty + t_r, t_r, math.pi, 3 * math.pi / 2)
                cr.line_to(tx + tw, ty)
                cr.line_to(tx + tw - slant_t, ty + th)
                cr.arc(tx + t_r, ty + th - t_r, t_r, math.pi / 2, math.pi)
                cr.close_path()
                grad_t = self.cairo.LinearGradient(0, ty, 0, ty + th)
                grad_t.add_color_stop_rgb(0.0, 27 / 255.0, 91 / 255.0, 255 / 255.0)
                grad_t.add_color_stop_rgb(1.0, 17 / 255.0, 57 / 255.0, 166 / 255.0)
                cr.set_source(grad_t)
                cr.fill()
                cr.restore()

        # 5. 右侧专项特化纯状态胶囊（仅开启时亮炽橙，关闭时隐藏）
        if self.focus_btn_label.get_visible():
            fa = self.focus_btn_label.get_allocation()
            fc = _normalize_focus_dict((self.hud_config or {}).get("focus"))
            if fa.width > 6 and fc["stat"] is not None:
                fx = max(4.0, float(fa.x) - 6.0)
                fy = max(7.0, float(fa.y) - 1.0)
                fw = min(pw - fx - 4.0, max(32.0, float(fa.width) + 12.0))
                fh = max(18.0, float(fa.height) + 2.0)
                _rounded_rect_path(fx, fy, fw, fh, min(7.0, fh / 2.0))
                grad_f = self.cairo.LinearGradient(0, fy, 0, fy + fh)
                grad_f.add_color_stop_rgb(0.0, 255 / 255.0, 81 / 255.0, 38 / 255.0)
                grad_f.add_color_stop_rgb(1.0, 224 / 255.0, 58 / 255.0, 18 / 255.0)
                cr.set_source(grad_f)
                cr.fill_preserve()
                cr.set_source_rgba(*HUD_INK_STROKE_RGBA)
                cr.set_line_width(1.1)
                cr.stroke()

        # 6. 1.5px 深墨蓝外描边 (#142342)
        _rounded_rect_path(1.0, 1.0, pw, ph, r)
        cr.set_source_rgba(*HUD_INK_STROKE_RGBA)
        cr.set_line_width(1.5)
        cr.set_line_join(self.cairo.LINE_JOIN_ROUND)
        cr.stroke()

        self._draw_drag_overlay_fx(cr, pw, ph, r, x_off=1.0, y_off=1.0, is_native_slot=False)
        self._maybe_finish_main_reveal_after_draw(w, h)
        return False

    def _draw_drag_overlay_fx(
        self,
        cr,
        bw: float,
        bh: float,
        rad: float,
        *,
        x_off: float,
        y_off: float,
        is_native_slot: bool,
    ) -> None:
        """绘制长按蓄力进度光条、解锁发光虚线边框（含中线磁吸变色）与松手落锁绿闪。"""
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None:
            return
        vs = ctrl.get_visual_state()
        phase = vs["phase"]
        if phase == "idle":
            return

        def _rrect(x0, y0, rw, rh, rr):
            rr = min(rr, rw / 2.0, rh / 2.0)
            cr.new_sub_path()
            cr.arc(x0 + rw - rr, y0 + rr, rr, -math.pi / 2, 0)
            cr.arc(x0 + rw - rr, y0 + rh - rr, rr, 0, math.pi / 2)
            cr.arc(x0 + rr, y0 + rh - rr, rr, math.pi / 2, math.pi)
            cr.arc(x0 + rr, y0 + rr, rr, math.pi, 3 * math.pi / 2)
            cr.close_path()

        progress = float(vs["progress"])
        bar_alpha = float(vs.get("bar_alpha", 1.0))
        snapped = bool(vs["snapped_center"])
        flash_alpha = float(vs["flash_alpha"])

        if phase in ("arming", "receding") and progress > 0.0 and bar_alpha > 0.0:
            cr.save()
            _rrect(x_off, y_off, bw, bh, rad)
            cr.clip()
            bar_h = 3.5
            bar_y = y_off + bh - bar_h
            # 清晰全宽浅蓝底槽，让玩家一眼看清终点在哪里（引导长按而非闪屏）
            track_a = (0.30 if is_native_slot else 0.34) * bar_alpha
            cr.set_source_rgba(20 / 255.0, 35 / 255.0, 66 / 255.0, track_a)
            cr.rectangle(x_off, bar_y, bw, bar_h)
            cr.fill()
            fill_w = max(3.0, bw * progress)
            grad = self.cairo.LinearGradient(x_off, bar_y, x_off + bw, bar_y)
            if phase == "receding":
                grad.add_color_stop_rgba(0.0, 96 / 255.0, 165 / 255.0, 250 / 255.0, 0.85 * bar_alpha)
                grad.add_color_stop_rgba(1.0, 56 / 255.0, 189 / 255.0, 248 / 255.0, 0.90 * bar_alpha)
            else:
                grad.add_color_stop_rgba(0.0, 27 / 255.0, 91 / 255.0, 255 / 255.0, 0.92 * bar_alpha)
                grad.add_color_stop_rgba(0.75, 59 / 255.0, 130 / 255.0, 246 / 255.0, 0.96 * bar_alpha)
                grad.add_color_stop_rgba(1.0, 255 / 255.0, 81 / 255.0, 38 / 255.0, 0.98 * bar_alpha)
            cr.set_source(grad)
            cr.rectangle(x_off, bar_y, fill_w, bar_h)
            cr.fill()
            cr.restore()
        elif phase == "unlocked":
            cr.save()
            _rrect(x_off, y_off, bw, bh, rad)
            if snapped:
                cr.set_source_rgba(6 / 255.0, 182 / 255.0, 212 / 255.0, 0.96)
            elif is_native_slot:
                cr.set_source_rgba(245 / 255.0, 158 / 255.0, 11 / 255.0, 0.96)
            else:
                cr.set_source_rgba(56 / 255.0, 189 / 255.0, 248 / 255.0, 0.96)
            cr.set_line_width(2.2)
            cr.set_dash([7.0, 4.0], 0.0)
            cr.stroke()
            if snapped:
                mid_x = x_off + bw / 2.0
                cr.set_dash([], 0.0)
                cr.set_line_width(2.4)
                cr.move_to(mid_x - 10.0, y_off + 2.0)
                cr.line_to(mid_x + 10.0, y_off + 2.0)
                cr.stroke()
            cr.restore()
        elif phase == "saved_flash" and flash_alpha > 0.0:
            cr.save()
            _rrect(x_off, y_off, bw, bh, rad)
            cr.set_source_rgba(34 / 255.0, 197 / 255.0, 94 / 255.0, 0.92 * flash_alpha)
            cr.set_line_width(2.4)
            cr.stroke()
            cr.restore()

    def _get_diegetic_handle_width(self, alloc) -> int:
        if self.slot_tag_label.get_visible():
            ta = self.slot_tag_label.get_allocation()
            if ta.width > 8:
                return min(alloc.width, max(54, ta.x + ta.width + 10))
        return min(68, max(36, alloc.width))

    def _on_size_allocate(self, widget, alloc):
        """
        动态裁剪鼠标可点击输入区域：
        - 原生贴身角标模式 (diegetic_mode=True)：整条状态胶囊支持长按解锁拖动；
        - 经典紧凑卡片模式 (diegetic_mode=False)：仅顶部标题栏可点击/拖拽，正文区 100% 穿透！
        """
        if getattr(self, "_closing", False):
            return
        gdk_win = self.win.get_window()
        if not gdk_win:
            return
        if self._is_effectively_hidden():
            reg = self.cairo.Region(self.cairo.RectangleInt(0, 0, 0, 0))
        elif self._is_native_slot_mode():
            # 贴身模式整条状态胶囊均支持长按 0.35s 解锁拖动（右侧🎯特化开关继续独立响应短按）
            reg = self.cairo.Region(self.cairo.RectangleInt(0, 0, max(1, alloc.width), max(1, alloc.height)))
        elif self._is_pregame_card_mode():
            raw_hdr_h = max(32, int(getattr(self, "_pregame_header_h", 38) or 38))
            header_h = min(raw_hdr_h, alloc.height)
            reg = self.cairo.Region(self.cairo.RectangleInt(0, 0, max(1, alloc.width), max(1, header_h)))
        else:
            h_alloc = self.header_ev.get_allocation()
            raw_hdr_h = max(30, h_alloc.height if h_alloc.height > 1 else 30)
            header_h = alloc.height if self.collapsed else min(raw_hdr_h, alloc.height)
            reg = self.cairo.Region(self.cairo.RectangleInt(0, 0, alloc.width, header_h))
        if self._gdk_display:
            self._gdk_display.error_trap_push()
        try:
            gdk_win.input_shape_combine_region(reg, 0, 0)
        finally:
            if self._gdk_display:
                self._gdk_display.error_trap_pop_ignored()

    def close_cleanly(self, quit_main_loop: bool = True):
        """
        优雅卸载主窗口与全部 8 枚卫星徽章微窗：
        显式执行透明重绘 + move(-4096,-4096) + XUnmapWindow(gdk_win.hide) + GDK flush/sync，
        确保 275Hz cosmic-comp 合成器图层 100% 零残影卸载。
        """
        if getattr(self, "_closing", False):
            return
        self._closing = True
        self._cancel_deferred_hide()
        self._cancel_deferred_focus_hide()
        self._cancel_main_reveal_timer()
        self._main_pending_reveal = False
        self._main_reveal_target_size = None
        self._cancel_pred_timeout()
        self._cancel_drag_anim_timer()
        reposition_src = getattr(self, "_live_scan_reposition_src_id", None)
        if reposition_src is not None:
            self._live_scan_reposition_src_id = None
            try:
                self.GLib.source_remove(reposition_src)
            except Exception:
                pass
        tracker = getattr(self, "_focus_tracker", None)
        if tracker is not None:
            self._focus_tracker = None
            try:
                tracker.close()
            except Exception:
                pass
        try:
            if self._gdk_display:
                self._gdk_display.error_trap_push()
            for pill in getattr(self, "badge_pool", ()):
                pill.destroy_cleanly()
            if getattr(self, "_live_scan_pill", None) is not None:
                self._live_scan_pill.destroy_cleanly()
            self.win.queue_draw()
            self.win.resize(1, 1)
            self.win.move(-4096, -4096)
            while self.Gtk.events_pending():
                self.Gtk.main_iteration_do(False)
            gdk_win = self.win.get_window()
            if gdk_win:
                gdk_win.hide()
            self.win.hide()
            if self._gdk_display:
                self._gdk_display.flush()
                self._gdk_display.sync()
            time.sleep(0.06)
            while self.Gtk.events_pending():
                self.Gtk.main_iteration_do(False)
            self.win.destroy()
            if self._gdk_display:
                self._gdk_display.flush()
                self._gdk_display.sync()
                self._gdk_display.error_trap_pop_ignored()
                if getattr(self, "_root_x11_trap_active", False):
                    self._root_x11_trap_active = False
                    self._gdk_display.error_trap_pop_ignored()
        except Exception:
            pass
        if quit_main_loop:
            try:
                if self.Gtk.main_level() > 0:
                    self.Gtk.main_quit()
            except Exception:
                pass

    def toggle_diegetic_mode_debounced(self):
        """右键点击 🏀 小把手：在『原生贴身角标 + 底部槽迷你条』与『经典紧凑悬浮卡片』间一键热切。"""
        now = time.time()
        if now - self._last_toggle_ts < 0.25:
            return
        self._last_toggle_ts = now
        self.diegetic_mode = not self.diegetic_mode
        if not self.diegetic_mode:
            self.collapsed = False
            self.hide_all_badges()
        if self._active_view_mode == "initactor" and self._last_note_adv:
            self.render_note_selection(self._last_note_adv, self._last_note_scan_badge, self._last_note_scan_status)
        elif self._last_state is not None:
            self.refresh_scene_overlay(self._last_state)
        else:
            self._apply_current_markup()

    def _toggle_collapse_debounced(self):
        now = time.time()
        if now - self._last_toggle_ts < 0.25:
            return
        self._last_toggle_ts = now
        self.collapsed = not self.collapsed
        self._apply_current_markup()

    def _trigger_scan_debounced(self):
        now = time.time()
        if now - self._last_scan_ts < 1.0:
            return
        self._last_scan_ts = now
        if self.on_auto_scan_cb:
            self.on_auto_scan_cb()

    def _update_focus_btn_label(self):
        """刷新顶栏/卡片右侧专项特化纯状态胶囊（仅开启时显示炽橙角标，关闭时隐藏，操作统一在终端 hud focus）。"""
        fc = _normalize_focus_dict((self.hud_config or {}).get("focus"))
        st_id = fc["stat"]
        if st_id is None:
            self.focus_btn_label.hide()
            return
        full_2 = STAT_NAMES.get(st_id, "投射")
        gh = self.last_game_rect[3] if self.last_game_rect else 1080
        scale = max(0.84, min(1.30, gh / 1080.0))
        is_native = self._is_native_slot_mode()
        pt_f = round((10.8 if is_native else 9.6) * scale, 1)
        mk = f"<span font_desc='Noto Sans CJK SC Black {pt_f}' foreground='#FFFFFF'>◆ {html.escape(full_2)}</span>"
        self.focus_btn_label.set_markup(mk)
        self.focus_btn_label.show()

    # ── HUDControllerBase Linux GTK 平台薄适配钩子 ──

    def _schedule_timer_ms(self, delay_ms: int, callback):
        return self.GLib.timeout_add(delay_ms, callback)

    def _cancel_timer(self, job) -> None:
        self.GLib.source_remove(job)

    def _on_header_avatar_char(self, char_id: Optional[int]) -> None:
        self._set_header_avatar_by_char(char_id)

    def _on_hud_config_applied(self, new_cfg: dict) -> None:
        if "follow_game_focus" in new_cfg:
            self.set_follow_game_focus(bool(new_cfg["follow_game_focus"]))
        if "diegetic_mode" in new_cfg:
            want = bool(new_cfg["diegetic_mode"])
            if want != self.diegetic_mode:
                self.diegetic_mode = want
                if not self.diegetic_mode:
                    self.collapsed = False
                    self.hide_all_badges()
                try:
                    self._last_sync_geo = None
                    if hasattr(self, "win") and self.win is not None:
                        self.win.queue_draw()
                except Exception:
                    pass

    def _cancel_deferred_hide(self) -> None:
        src_id = getattr(self, "_pending_hide_src_id", None)
        if src_id is not None:
            self._pending_hide_src_id = None
            try:
                self._cancel_timer(src_id)
            except Exception:
                pass

    def _commit_deferred_hide(self) -> bool:
        self._pending_hide_src_id = None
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
        # 80ms 隐藏防抖：合并 1 秒内毫秒级过场 SHOW<->HIDDEN 震荡，避免整组 POPUP 反复甩去 (-8192,-8192) 在 COSMIC Xwayland 掉层/卡透明
        if getattr(self, "_pending_hide_src_id", None) is None:
            try:
                self._pending_hide_src_id = self._schedule_timer_ms(self.HIDE_DEBOUNCE_MS, self._commit_deferred_hide)
            except Exception:
                self._pending_hide_src_id = None
                self._set_scene_hidden(True)

    def _hide_main_trough_offscreen(self) -> None:
        """仅将主顶栏窗透明移至屏外并置空点击区，保留屏幕上的独立贴纸角标（用于剧情选项纯贴纸模式）。"""
        self._cancel_main_reveal_timer()
        self._main_pending_reveal = False
        self._main_reveal_target_size = None
        self.drag_active = False
        if self._gdk_display:
            self._gdk_display.error_trap_push()
        try:
            self.Gtk.Widget.set_opacity(self.win, 0.0)
            self._main_visible_opacity = 0.0
            self.win.move(-8192, -8192)
            gdk_win = self.win.get_window()
            if gdk_win:
                empty_reg = self.cairo.Region(self.cairo.RectangleInt(0, 0, 0, 0))
                gdk_win.input_shape_combine_region(empty_reg, 0, 0)
            self.win.queue_draw()
        finally:
            if self._gdk_display:
                self._gdk_display.error_trap_pop_ignored()

    def _on_scene_initactor(self, note_enabled: bool) -> None:
        if not note_enabled:
            self._on_scene_hidden()
            return
        # 若刚切进选人页但尚无任何可渲染配装内容，保持隐藏等待推荐就绪，杜绝亮出空框/旧框
        if not (
            isinstance(getattr(self, "_last_pregame_card", None), dict)
            or self.equip_icons_data
            or self.full_markup
        ):
            self.hide_all_badges()
            return
        self._cancel_deferred_hide()
        self._trough_hidden = False
        self.hide_all_badges()
        self._set_scene_hidden(False, refresh_markup=False)
        self._apply_current_markup(sync_badges=False)

    def _on_scene_badges_ready(self, mode: str, state: dict, specs: list[dict], trough_line: str) -> None:
        self._cancel_deferred_hide()
        self._trough_hidden = bool(self.diegetic_mode and specs and not trough_line)
        if trough_line:
            self.trough_markup = trough_line
        self._set_scene_hidden(False, refresh_markup=False)
        self._set_header_avatar_by_char(extract_active_char_id(state))
        if not self.diegetic_mode:
            self._trough_hidden = False
            self.hide_all_badges()
            self._apply_current_markup(sync_badges=False)
            return
        self._active_badge_specs = list(specs or [])
        if self._trough_hidden:
            self._hide_main_trough_offscreen()
        else:
            self._apply_current_markup(sync_badges=False)
        self._apply_badge_specs(specs)

    def _on_scene_fallback(self, mode: str, state: dict) -> None:
        self._cancel_deferred_hide()
        self._trough_hidden = False
        self._set_scene_hidden(False, refresh_markup=False)
        self._apply_current_markup(sync_badges=False)

    def _live_scan_overlay_allowed(self, game_hwnd: int, rect, force: bool):
        pill = getattr(self, "_live_scan_pill", None)
        if pill is None or getattr(self, "_focus_hidden", False):
            return False, None
        now = time.time()
        if force or self.last_game_rect is None or (now - self._last_rect_query_ts >= 1.2):
            self._last_rect_query_ts = now
            q_rect = self._query_game_rect()
            if q_rect:
                self.last_game_rect = q_rect
        eff_rect = rect or self.last_game_rect
        return (bool(eff_rect), eff_rect)

    def _is_live_scan_badge_visible(self) -> bool:
        pill = getattr(self, "_live_scan_pill", None)
        return bool(pill is not None and getattr(pill, "_visible", False))

    def _get_live_scan_badge_box(self) -> Optional[tuple[int, int, int, int]]:
        pill = getattr(self, "_live_scan_pill", None)
        if pill is None or not getattr(pill, "_visible", False) or getattr(pill, "_closing", False):
            return None
        pos = getattr(pill, "_last_pos", None)
        size = getattr(pill, "_last_size", None)
        if not pos or not size or len(pos) < 2 or len(size) < 2:
            return None
        bx, by = int(pos[0]), int(pos[1])
        bw, bh = int(size[0]), int(size[1])
        if bx <= -4000 or by <= -4000 or bw <= 0 or bh <= 0:
            return None
        return (bx, by, bw, bh)

    def _on_live_scan_overlay_bounds_changed(self) -> None:
        if (
            getattr(self, "_closing", False)
            or getattr(self, "_in_sync_position_and_raise", False)
            or getattr(self, "_active_view_mode", "") != "initactor"
            or self._is_effectively_hidden()
        ):
            return
        if getattr(self, "_live_scan_reposition_src_id", None) is not None:
            return
        glib = getattr(self, "GLib", None)
        if glib is None or not hasattr(glib, "idle_add"):
            return

        def _do_reposition() -> bool:
            self._live_scan_reposition_src_id = None
            if not getattr(self, "_closing", False):
                self.sync_position_and_raise()
            return False

        try:
            self._live_scan_reposition_src_id = glib.idle_add(_do_reposition)
        except Exception:
            self._live_scan_reposition_src_id = None

    def _show_live_scan_badge(self, spec: dict, rect: tuple[int, int, int, int], scan_state: dict) -> None:
        pill = getattr(self, "_live_scan_pill", None)
        if pill is None:
            return
        pill.show_at(
            markup=spec.get("markup", ""),
            rect=rect,
            rx=spec.get("rx", 0.5),
            ry=spec.get("ry", 0.056),
            anchor=spec.get("anchor", "center"),
            style_key=spec.get("style", "second"),
            left_markup=spec.get("left", ""),
            right_markup=spec.get("right", ""),
            with_tail=False,
            font_scale=1.0,
        )

    def _hide_live_scan_badge(self) -> None:
        pill = getattr(self, "_live_scan_pill", None)
        if pill is not None:
            pill.hide_pill()

    def _raise_live_scan_badge_if_needed(self) -> None:
        pill = getattr(self, "_live_scan_pill", None)
        if pill is not None and pill._visible and not pill._closing:
            if not pill.win.get_visible():
                pill.win.show_all()
            if not getattr(pill, "_pending_reveal", False) and float(getattr(pill, "_visible_opacity", 0.0)) < 0.999:
                self.Gtk.Widget.set_opacity(pill.win, 1.0)
                pill._visible_opacity = 1.0
            pw_gdk = pill.win.get_window()
            if pw_gdk:
                pw_gdk.raise_()

    def _on_note_selection_before_render(self, adv: dict, scan_badge: str, scan_status_line: str) -> bool:
        self._last_note_scan_badge = scan_badge
        self._last_note_scan_status = scan_status_line
        self._active_view_mode = "initactor"
        if not self._rec_enabled("note"):
            self._scene_suppressed_by_config = True
            self._on_scene_hidden()
            return False
        self._scene_suppressed_by_config = False
        self._cancel_deferred_hide()
        # 严禁在新数据装填完前提前 refresh_markup 亮出旧尺寸窗口；统一在 render_note_selection 末尾原子测寸+首帧揭透明
        self._set_scene_hidden(False, refresh_markup=False)
        self.hide_all_badges()
        return True

    def _build_note_selection_header(self, cname: str, pos: str, scan_badge: str) -> str:
        return (
            f"<span foreground='#101B33' weight='bold'>{cname}</span>"
            f"<span size='small' foreground='#435370'>({pos})</span>"
        )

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
            trough_summary=trough_summary,
            refresh_now=(refresh_state is None),
        )
        if refresh_state is not None:
            self.refresh_scene_overlay(refresh_state)

    def _is_native_slot_mode(self) -> bool:
        is_initactor_card = (
            self.diegetic_mode
            and (self._active_view_mode == "initactor")
            and bool(
                isinstance(getattr(self, "_last_pregame_card", None), dict)
                or self.equip_icons_data
                or self.full_markup
            )
        )
        return bool(self.diegetic_mode and not is_initactor_card)

    def _persist_hud_positions_hook(self, positions: dict[str, dict[str, float]]) -> None:
        try:
            cfg = load_hud_config()
            cfg["hud_positions"] = dict(positions)
            saved = save_hud_config(cfg)
            self.hud_config = saved
        except Exception as exc:
            storage_io.log_throttled_error("linux_diegetic_hud.save_hud_positions", exc)

    def reset_position(self) -> None:
        self.custom_offset = None
        self.trough_custom_offset = None
        self._top_slot_custom_offset = None
        self.manual_pos = None
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is not None:
            ctrl.cancel()
        self.drag_active = False
        self._drag_base_pos = None
        self._cancel_drag_anim_timer()
        self._clear_saved_positions_in_cfg()
        try:
            if not self._is_effectively_hidden():
                self.Gtk.Widget.set_opacity(self.win, 1.0)
            self.win.queue_draw()
        except Exception:
            pass
        self.sync_position_and_raise(force=True)

    def _cancel_drag_anim_timer(self) -> None:
        src_id = getattr(self, "_drag_anim_src_id", None)
        if src_id is not None:
            self._drag_anim_src_id = None
            try:
                self.GLib.source_remove(src_id)
            except Exception:
                pass

    def _ensure_drag_anim_timer(self) -> None:
        if getattr(self, "_drag_anim_src_id", None) is not None or getattr(self, "_closing", False):
            return
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None or not ctrl.needs_anim_tick():
            return
        try:
            self._drag_anim_src_id = self.GLib.timeout_add(16, self._on_drag_anim_tick)
        except Exception:
            self._drag_anim_src_id = None

    def _apply_linux_drag_frame(self) -> None:
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None:
            return
        vs = ctrl.get_visual_state()
        phase = vs["phase"]
        try:
            if phase == "unlocked":
                if not getattr(self, "_main_pending_reveal", False):
                    self.Gtk.Widget.set_opacity(self.win, 0.85)
                    self._main_visible_opacity = 0.85
                if self._drag_base_pos is not None:
                    bx, by = self._drag_base_pos
                    self.win.move(bx, max(0, by + int(vs["unlock_pop_dy"])))
            else:
                if not self._is_effectively_hidden() and not getattr(self, "_main_pending_reveal", False):
                    self.Gtk.Widget.set_opacity(self.win, 1.0)
                    self._main_visible_opacity = 1.0
            self.win.queue_draw()
        except Exception:
            pass

    def _on_drag_anim_tick(self) -> bool:
        if getattr(self, "_closing", False):
            self._drag_anim_src_id = None
            return False
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None:
            self._drag_anim_src_id = None
            return False
        ev = ctrl.tick()
        if ev == "just_unlocked":
            self.drag_active = True
            wx, wy = self.win.get_position()
            self._drag_base_pos = (wx, wy)
        elif ev in ("flash_done", "recede_done"):
            self._apply_linux_drag_frame()
            self._drag_anim_src_id = None
            return False
        self._apply_linux_drag_frame()
        if not ctrl.needs_anim_tick():
            self._drag_anim_src_id = None
            return False
        return True

    def _begin_hold_press(self, root_x: int, root_y: int) -> None:
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None:
            return
        if ctrl.phase in ("arming", "unlocked"):
            return
        wx, wy = self.win.get_position()
        self.drag_start_root = (int(root_x), int(root_y))
        self.drag_start_win = (wx, wy)
        self._drag_base_pos = (wx, wy)
        self.drag_active = False
        ctrl.begin_press(root_x, root_y, wx, wy)
        self._apply_linux_drag_frame()
        self._ensure_drag_anim_timer()

    def _update_hold_pointer(self, root_x: int, root_y: int) -> None:
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None or ctrl.phase not in ("arming", "unlocked"):
            return
        state = ctrl.update_pointer(root_x, root_y)
        if state == "cancelled":
            self.drag_active = False
            self._drag_base_pos = None
            self._apply_linux_drag_frame()
            if ctrl.needs_anim_tick():
                self._ensure_drag_anim_timer()
            else:
                self._cancel_drag_anim_timer()
            return
        if state == "just_unlocked":
            self.drag_active = True
            wx, wy = self.win.get_position()
            self._drag_base_pos = (wx, wy)
            self._apply_linux_drag_frame()
            return
        if state == "dragging":
            self.drag_active = True
            alloc = self.win.get_allocation()
            hud_w = max(40, alloc.width)
            hud_h = max(20, alloc.height)
            content_rect = (
                compute_game_content_box(self.last_game_rect) or self.last_game_rect
                if self.last_game_rect
                else None
            )
            nx, ny, _snapped = ctrl.compute_drag_pos(
                root_x,
                root_y,
                content_rect,
                hud_w,
                hud_h,
                min_y_pad=30,
            )
            self._drag_base_pos = (nx, ny)
            self.manual_pos = (nx, ny)
            vs = ctrl.get_visual_state()
            draw_y = max(0, ny + int(vs["unlock_pop_dy"]))
            self.win.move(nx, draw_y)
            self.win.queue_draw()

    def _finish_hold_release(self) -> None:
        ctrl = getattr(self, "_drag_ctrl", None)
        if ctrl is None:
            self.drag_active = False
            return
        if ctrl.phase not in ("arming", "unlocked"):
            return
        was_unlocked = ctrl.finish_release()
        self.drag_active = False
        if was_unlocked:
            bx, by = self._drag_base_pos if self._drag_base_pos is not None else self.win.get_position()
            self._drag_base_pos = None
            self.win.move(bx, by)
            self.manual_pos = (bx, by)
            native_slot = self._is_native_slot_mode()
            alloc = self.win.get_allocation()
            hud_w = max(40, alloc.width)
            hud_h = max(20, alloc.height)
            if self.last_game_rect:
                content_rect = compute_game_content_box(self.last_game_rect) or self.last_game_rect
                slot = self._get_active_position_slot(native_slot)
                self._save_slot_position(slot, bx, by, content_rect, hud_w, hud_h)
                if native_slot:
                    if self._uses_bottom_trough():
                        self.trough_custom_offset = None
                    else:
                        self._top_slot_custom_offset = None
                else:
                    self.custom_offset = None
            self._apply_linux_drag_frame()
            self._ensure_drag_anim_timer()
        else:
            self._drag_base_pos = None
            self._apply_linux_drag_frame()
            if ctrl.needs_anim_tick():
                self._ensure_drag_anim_timer()
            else:
                self._cancel_drag_anim_timer()

    def _poll_x11_pointer(self):
        """25ms GDK X11 根窗口指针轮询：支持全屏游戏下长按 0.35s 解锁拖拽、右侧🎯小开关热切、左键双击扫笔记与紧凑模式右键折叠。"""
        if getattr(self, "_closing", False) or not self._gdk_root or not self._gdk_pointer:
            return False
        if self._is_effectively_hidden() or (self.diegetic_mode and getattr(self, "_trough_hidden", False)):
            return True
        try:
            if self._gdk_display:
                self._gdk_display.error_trap_push()
            try:
                _, px, py, mask = self._gdk_root.get_device_position(self._gdk_pointer)
                mval = int(mask)
                btn1 = bool(mval & int(self.Gdk.ModifierType.BUTTON1_MASK))
                btn2 = bool(mval & int(self.Gdk.ModifierType.BUTTON2_MASK))
                btn3 = bool(mval & int(self.Gdk.ModifierType.BUTTON3_MASK))

                wx, wy = self.win.get_position()
                alloc = self.win.get_allocation()
                if self._is_native_slot_mode():
                    hit_w = alloc.width
                    hit_h = alloc.height
                elif self._is_pregame_card_mode():
                    hit_w = alloc.width
                    hit_h = max(32, int(getattr(self, "_pregame_header_h", 38) or 38))
                else:
                    h_alloc = self.header_ev.get_allocation()
                    hit_w = alloc.width
                    hit_h = alloc.height if self.collapsed else max(30, h_alloc.height if h_alloc.height > 1 else 30)

                in_interactive = (wx - 3 <= px <= wx + hit_w + 3) and (wy - 3 <= py <= wy + hit_h + 3)
                in_pos_pill = False
                if self._is_pregame_card_mode():
                    prect = getattr(self, "_pregame_pos_pill_rect", None)
                    if isinstance(prect, tuple) and len(prect) == 4:
                        rx_p, ry_p = float(px - wx), float(py - wy)
                        ppx, ppy, ppw, pph = prect
                        in_pos_pill = (ppx - 4.0 <= rx_p <= ppx + ppw + 4.0) and (ppy - 4.0 <= ry_p <= ppy + pph + 4.0)

                if btn1 and not self._prev_btn1:
                    if in_pos_pill:
                        self._pos_pill_pressed = True
                        self._drag_ctrl.cancel()
                        self.drag_active = False
                    elif in_interactive:
                        now = time.time()
                        if (
                            now - self._last_btn1_press_ts <= 0.40
                            and abs(px - self._last_btn1_press_pos[0]) <= 8
                            and abs(py - self._last_btn1_press_pos[1]) <= 8
                        ):
                            self._drag_ctrl.cancel()
                            self.drag_active = False
                            self._last_btn1_press_ts = 0.0
                            self._trigger_scan_debounced()
                        else:
                            self._last_btn1_press_ts = now
                            self._last_btn1_press_pos = (px, py)
                            self._begin_hold_press(px, py)
                    elif (
                        self.diegetic_mode
                        and self._last_state is not None
                        and self.last_game_rect
                        and self._active_view_mode in ("ycjm01", "weekend_main")
                        and not (self._pred_view.is_active() and self._pred_view.target_mode == "ycjm02")
                        and hit_test_train_entry_click(
                            self._active_view_mode,
                            self._last_state,
                            self.last_game_rect,
                            px,
                            py,
                            self.anchors,
                        )
                    ):
                        self._trigger_predictive_ycjm02(self._active_view_mode)
                    elif (
                        self.diegetic_mode
                        and self._last_state is not None
                        and self.last_game_rect
                        and self._active_view_mode == "ycjm02"
                        and hit_test_train_back_click(
                            self._active_view_mode,
                            self._last_state,
                            self.last_game_rect,
                            px,
                            py,
                            self.anchors,
                        )
                    ):
                        self._trigger_predictive_train_back()
                    elif (
                        self.diegetic_mode
                        and self._last_state is not None
                        and self.last_game_rect
                        and self._active_view_mode == "weekend_main"
                        and not (self._pred_view.is_active() and self._pred_view.target_mode == "weekend_map")
                        and hit_test_weekend_outing_entry_click(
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
                        self.diegetic_mode
                        and self._last_state is not None
                        and self.last_game_rect
                        and self._active_view_mode in ("weekend_park", "weekend_restaurant", "weekend_map")
                        and hit_test_weekend_back_click(
                            self._active_view_mode,
                            self._last_state,
                            self.last_game_rect,
                            px,
                            py,
                            self.anchors,
                        )
                    ):
                        self._trigger_predictive_weekend_back(self._active_view_mode)
                elif not btn1 and getattr(self, "_pos_pill_pressed", False):
                    self._pos_pill_pressed = False
                    if in_pos_pill:
                        cb_c = getattr(self, "on_pregame_pos_cycle_cb", None)
                        card_c = getattr(self, "_last_pregame_card", None)
                        cid_c = int((card_c or {}).get("char_id") or getattr(self, "_active_char_id", 0) or 0)
                        if callable(cb_c) and cid_c > 0:
                            cb_c(cid_c)
                elif btn1 and self._drag_ctrl.phase in ("arming", "unlocked"):
                    self._update_hold_pointer(px, py)
                elif not btn1 and self._drag_ctrl.phase in ("arming", "unlocked"):
                    self._finish_hold_release()
            finally:
                if self._gdk_display:
                    self._gdk_display.error_trap_pop_ignored()

            if btn3 and not self._prev_btn3:
                if self._is_pregame_card_mode():
                    card_r = getattr(self, "_last_pregame_card", None)
                    is_cross_r = bool(isinstance(card_r, dict) and card_r.get("is_cross_pos"))
                    if in_pos_pill or (in_interactive and is_cross_r):
                        cb_r = getattr(self, "on_pregame_pos_reset_cb", None)
                        cid_r = int((card_r or {}).get("char_id") or getattr(self, "_active_char_id", 0) or 0)
                        if callable(cb_r) and cid_r > 0:
                            cb_r(cid_r)
                elif in_interactive and not self._is_native_slot_mode() and self._active_view_mode != "initactor":
                    # 风格切换收归工具/配置，浮窗右键仅在紧凑卡片模式下折叠/展开正文
                    self._toggle_collapse_debounced()

            if btn2 and not self._prev_btn2 and in_interactive:
                self._trigger_scan_debounced()

            self._prev_btn1 = btn1
            self._prev_btn2 = btn2
            self._prev_btn3 = btn3
        except Exception:
            pass
        return True

    def _on_header_press(self, widget, event):
        if event.button == 2 or (event.button == 1 and event.type == self.Gdk.EventType._2BUTTON_PRESS):
            self._drag_ctrl.cancel()
            self.drag_active = False
            self._trigger_scan_debounced()
            return True
        if event.button == 1:
            self._begin_hold_press(int(event.x_root), int(event.y_root))
            return True
        elif event.button == 3:
            if not self._is_native_slot_mode() and self._active_view_mode != "initactor":
                self._toggle_collapse_debounced()
            return True
        return False

    def _on_header_release(self, widget, event):
        if event.button == 1 and self._drag_ctrl.phase in ("arming", "unlocked"):
            self._finish_hold_release()
            return True
        return False

    def _on_header_motion(self, widget, event):
        if self._drag_ctrl.phase in ("arming", "unlocked"):
            self._update_hold_pointer(int(event.x_root), int(event.y_root))
            return True
        return False

    def _query_game_rect(self):
        try:
            out = subprocess.check_output(
                ["xwininfo", "-name", "篮球少女：飞跃巅峰"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=0.35,
            )
            if "IsViewable" not in out:
                return None
            mx = re.search(r"Absolute upper-left X:\s+(-?\d+)", out)
            my = re.search(r"Absolute upper-left Y:\s+(-?\d+)", out)
            mw = re.search(r"Width:\s+(\d+)", out)
            mh = re.search(r"Height:\s+(\d+)", out)
            if mx and my and mw and mh:
                return (int(mx.group(1)), int(my.group(1)), int(mw.group(1)), int(mh.group(1)))
        except subprocess.TimeoutExpired:
            return self.last_game_rect
        except Exception:
            pass
        return self.last_game_rect

    def _start_async_game_rect_query(self) -> None:
        """后台轻量刷新游戏窗口几何坐标，避免每数秒在 GTK 主线程同步 fork xwininfo 阻塞渲染。"""
        if getattr(self, "_closing", False) or getattr(self, "_rect_query_inflight", False):
            return
        self._rect_query_inflight = True

        def _worker():
            try:
                res = self._query_game_rect()
                self._async_rect_result = res
                self._async_rect_ready = True
            except Exception:
                pass
            finally:
                self._rect_query_inflight = False

        threading.Thread(target=_worker, daemon=True, name="hud-rect-query").start()

    def sync_position_and_raise(self, force=False, sync_badges: Optional[bool] = None):
        if getattr(self, "_closing", False):
            return False
        self._in_sync_position_and_raise = True
        try:
            self._sync_live_scan_overlay(force=force, raise_badge=False)
            now_mono = time.monotonic()
            last_raise_ts = float(getattr(self, "_last_topmost_raise_ts", 0.0) or 0.0)
            raise_due = bool(force or (now_mono - last_raise_ts >= 2.5))
            # 400ms 守护自愈：若底层 state 真实视图模式与当前 HUD 缓存模式/显隐失步（如跨行批次切换后），立即自动重刷对齐
            if (
                not force
                and not getattr(self, "_in_scene_refresh", False)
                and self._last_state is not None
            ):
                live_mode = self._resolve_effective_view_mode(
                    compute_active_hud_view_mode(self._last_state),
                    self._last_state,
                )
                need_hidden_heal = (
                    live_mode == "hidden"
                    and not self._scene_hidden
                    and getattr(self, "_pending_hide_src_id", None) is None
                )
                need_visible_heal = (
                    live_mode != "hidden"
                    and self._scene_hidden
                    and not getattr(self, "_scene_suppressed_by_config", False)
                )
                if live_mode != self._active_view_mode or need_hidden_heal or need_visible_heal:
                    self.refresh_scene_overlay(self._last_state)
                    return True
            if self._is_effectively_hidden():
                hide_scan = bool(getattr(self, "_focus_hidden", False))
                self._hide_overlay_offscreen(
                    clear_specs=False,
                    hide_live_scan=hide_scan,
                )
                if not hide_scan and raise_due:
                    self._raise_live_scan_badge_if_needed()
                    self._last_topmost_raise_ts = now_mono
                return True
            drag_ctrl = getattr(self, "_drag_ctrl", None)
            if self.drag_active or (drag_ctrl is not None and (drag_ctrl.is_arming() or drag_ctrl.is_unlocked())):
                if raise_due:
                    self._raise_live_scan_badge_if_needed()
                    self._last_topmost_raise_ts = now_mono
                return True
            now = time.time()
            prev_rect = self.last_game_rect
            if getattr(self, "_async_rect_ready", False):
                self._async_rect_ready = False
                if self._async_rect_result is not None:
                    self.last_game_rect = self._async_rect_result
            rect_ttl = 2.0 if (force and self.last_game_rect is not None) else 2.5
            if self.last_game_rect is None:
                self._last_rect_query_ts = now
                rect = self._query_game_rect()
            elif now - self._last_rect_query_ts >= rect_ttl:
                self._last_rect_query_ts = now
                # 若单测覆写了实例方法则直接同步调用，否则走后台线程避免阻塞 GTK 主循环
                if "_query_game_rect" in getattr(self, "__dict__", {}):
                    rect = self._query_game_rect()
                else:
                    self._start_async_game_rect_query()
                    rect = self.last_game_rect
            else:
                rect = self.last_game_rect
            if self._is_pregame_card_mode():
                pg_layout = self._compute_pregame_card_layout()
                if pg_layout is not None:
                    self.pregame_canvas.set_size_request(int(pg_layout["win_w"]), int(pg_layout["win_h"]))
                    hud_w = max(40, int(pg_layout["win_w"]))
                    hud_h = max(20, int(pg_layout["win_h"]))
                else:
                    hud_w, hud_h = 280, 36
            else:
                try:
                    _, nat_req = self.win.get_preferred_size()
                    pref_w, pref_h = nat_req.width, nat_req.height
                except Exception:
                    pref_w, pref_h = 0, 0
                alloc = self.win.get_allocation()
                hud_w = max(40, int(pref_w)) if pref_w > 40 else (alloc.width if alloc.width > 40 else 280)
                hud_h = max(20, int(pref_h)) if pref_h > 18 else (alloc.height if alloc.height > 18 else 36)

            if self._gdk_display:
                self._gdk_display.error_trap_push()
            try:
                trough_only_hidden = bool(self.diegetic_mode and getattr(self, "_trough_hidden", False))
                need_geom = False
                returning_from_offscreen = False
                was_transparent = False
                should_sync_badges = False
                if trough_only_hidden:
                    if rect:
                        self.last_game_rect = rect
                        should_sync_badges = (
                            bool(sync_badges)
                            if sync_badges is not None
                            else bool(rect != prev_rect)
                        )
                        if self._active_badge_specs and should_sync_badges:
                            self._apply_badge_specs(self._active_badge_specs)
                elif rect:
                    self.last_game_rect = rect
                    content_rect = compute_game_content_box(rect) or rect
                    gx, gy, gw, gh = content_rect
                    native_slot = self._is_native_slot_mode()
                    slot_key = self._get_active_position_slot(native_slot)
                    saved_xy = self._resolve_saved_slot_xy(slot_key, content_rect, hud_w, hud_h, min_y_pad=30)
                    if native_slot:
                        use_bot = self._uses_bottom_trough()
                        cust_off = self.trough_custom_offset if use_bot else getattr(self, "_top_slot_custom_offset", None)
                        if cust_off is not None:
                            dx, dy = cust_off
                            target_x = max(0, gx + dx)
                            target_y = max(30, gy + dy)
                        elif saved_xy is not None:
                            target_x, target_y = saved_xy
                        elif use_bot:
                            tr_cfg = self.anchors.get("bottom_trough", {"rx": 0.500, "ry": 0.915})
                            cx = int(gx + gw * float(tr_cfg.get("rx", 0.500)))
                            cy = int(gy + gh * float(tr_cfg.get("ry", 0.915)))
                            min_x = gx + 8
                            max_x = max(min_x, gx + gw - hud_w - 8)
                            target_x = max(min_x, min(max_x, cx - hud_w // 2))
                            target_y = max(34, min(gy + gh - hud_h - 4, cy - hud_h // 2))
                        else:
                            # 训练置顶浮窗：默认水平居中并下移至顶部状态栏下方，避免遮挡金币信息 (rx=0.500, ry=0.095)
                            ts_cfg = self.anchors.get("top_bar_slot", {"rx": 0.500, "ry": 0.095})
                            cx = int(gx + gw * float(ts_cfg.get("rx", 0.500)))
                            cy = int(gy + gh * float(ts_cfg.get("ry", 0.095)))
                            min_x = gx + 8
                            max_x = max(min_x, gx + gw - hud_w - 8)
                            target_x = max(min_x, min(max_x, cx - hud_w // 2))
                            target_y = max(30, min(gy + gh - hud_h - 4, cy - hud_h // 2))
                    else:
                        if self.custom_offset is not None:
                            dx, dy = self.custom_offset
                            target_x = max(0, gx + dx)
                            target_y = max(38, gy + dy)
                        elif saved_xy is not None:
                            target_x, target_y = saved_xy
                        elif self._active_view_mode == "initactor":
                            min_x = gx + 8
                            max_x = max(min_x, gx + gw - hud_w - 8)
                            target_x = max(min_x, min(max_x, gx + (gw - hud_w) // 2))
                            target_y = self._compute_initactor_default_y(
                                content_rect,
                                hud_h,
                                base_y=max(38, gy + 10),
                            )
                        else:
                            margin_r, margin_t = 14, 10
                            target_x = max(0, gx + gw - hud_w - margin_r)
                            target_y = max(38, gy + margin_t)
                    cur_x, cur_y = self.win.get_position()
                    cur_w, cur_h = self.win.get_size()
                    returning_from_offscreen = cur_x <= -4000 or cur_y <= -4000
                    size_changed = abs(cur_w - hud_w) > 1 or abs(cur_h - hud_h) > 1
                    size_jump = abs(cur_w - hud_w) > 16 or abs(cur_h - hud_h) > 16
                    was_transparent = float(getattr(self, "_main_visible_opacity", 1.0)) < 0.95
                    defer_main_reveal = bool(returning_from_offscreen or was_transparent or size_jump)
                    need_geom = (
                        force
                        or returning_from_offscreen
                        or abs(cur_x - target_x) > 2
                        or abs(cur_y - target_y) > 2
                        or size_changed
                    )
                    if defer_main_reveal:
                        self._cancel_main_reveal_timer()
                        self._main_pending_reveal = True
                        self._main_reveal_target_size = (hud_w, hud_h)
                        self.Gtk.Widget.set_opacity(self.win, 0.0)
                        self._main_visible_opacity = 0.0
                    if need_geom:
                        gdk_w = self.win.get_window()
                        if gdk_w is not None:
                            gdk_w.move_resize(target_x, target_y, hud_w, hud_h)
                        if size_changed:
                            self.win.resize(hud_w, hud_h)
                        self.win.move(target_x, target_y)
                        if returning_from_offscreen or size_changed:
                            self._on_size_allocate(self.win, self.win.get_allocation())
                            self.win.queue_draw()
                    if defer_main_reveal:
                        self.win.queue_draw()
                        main_sync_ok = False
                        gdk_w_sync = self.win.get_window()
                        if gdk_w_sync is not None and not size_jump:
                            alloc_m = self.win.get_allocation()
                            if abs(int(alloc_m.width) - hud_w) <= 6 and abs(int(alloc_m.height) - hud_h) <= 6:
                                seq_before = int(getattr(self, "_main_draw_seq", 0))
                                self._main_pending_reveal = False
                                if _sync_gdk_process_updates(gdk_w_sync):
                                    drawn_sz = getattr(self, "_main_last_drawn_size", None)
                                    if (
                                        int(getattr(self, "_main_draw_seq", 0)) > seq_before
                                        and drawn_sz is not None
                                        and abs(int(drawn_sz[0]) - hud_w) <= 6
                                        and abs(int(drawn_sz[1]) - hud_h) <= 6
                                    ):
                                        main_sync_ok = True
                                        self._main_reveal_target_size = None
                                if not main_sync_ok:
                                    self._main_pending_reveal = True
                        if not main_sync_ok:
                            self._main_reveal_src_id = self.GLib.timeout_add(16, self._reveal_main_if_pending)
                    should_sync_badges = (
                        bool(sync_badges)
                        if sync_badges is not None
                        else bool(rect != prev_rect)
                    )
                    if self.diegetic_mode and self._active_badge_specs and should_sync_badges:
                        self._apply_badge_specs(self._active_badge_specs)
                elif self.manual_pos is not None:
                    cur_x, cur_y = self.win.get_position()
                    tx, ty = self.manual_pos
                    if force or abs(cur_x - tx) > 2 or abs(cur_y - ty) > 2:
                        self.win.move(tx, ty)
                elif force:
                    if self.diegetic_mode:
                        self.win.move(1280, 72)
                    else:
                        self.win.move(1980, 40)

                need_topmost_raise = bool(
                    raise_due
                    or returning_from_offscreen
                    or need_geom
                    or was_transparent
                    or should_sync_badges
                )
                did_x11_change = bool(need_geom or returning_from_offscreen or should_sync_badges)

                if not trough_only_hidden:
                    if not self.win.get_visible():
                        self.win.show()
                        need_topmost_raise = True
                        did_x11_change = True
                    if not getattr(self, "_main_pending_reveal", False) and float(getattr(self, "_main_visible_opacity", 0.0)) < 0.999:
                        self.Gtk.Widget.set_opacity(self.win, 1.0)
                        self._main_visible_opacity = 1.0
                        did_x11_change = True
                    gdk_win = self.win.get_window()
                    if gdk_win:
                        if hasattr(gdk_win, "is_viewable") and not gdk_win.is_viewable():
                            self.win.show()
                            need_topmost_raise = True
                            did_x11_change = True
                        if need_topmost_raise:
                            gdk_win.raise_()
                            did_x11_change = True
                if self.diegetic_mode:
                    for pill in self.badge_pool[: len(self._active_badge_specs)]:
                        if pill._visible and not pill._closing:
                            pill_recovered = False
                            if not pill.win.get_visible():
                                pill.win.show_all()
                                pill_recovered = True
                            px, py = pill.win.get_position()
                            if (px <= -4000 or py <= -4000) and pill._last_pos and pill._last_pos[0] > -4000:
                                tx_p, ty_p = pill._last_pos
                                pw_p, ph_p = pill._last_size or pill.win.get_size()
                                pw_gdk_fix = pill.win.get_window()
                                if pw_gdk_fix is not None:
                                    pw_gdk_fix.move_resize(tx_p, ty_p, pw_p, ph_p)
                                pill.win.move(tx_p, ty_p)
                                pill.canvas.queue_draw()
                                pill.win.queue_draw()
                                pill_recovered = True
                            if not getattr(pill, "_pending_reveal", False) and float(getattr(pill, "_visible_opacity", 0.0)) < 0.999:
                                self.Gtk.Widget.set_opacity(pill.win, 1.0)
                                pill._visible_opacity = 1.0
                                did_x11_change = True
                            pw_gdk = pill.win.get_window()
                            if pw_gdk:
                                if hasattr(pw_gdk, "is_viewable") and not pw_gdk.is_viewable():
                                    pill.win.show_all()
                                    pill_recovered = True
                                if need_topmost_raise or pill_recovered:
                                    pw_gdk.raise_()
                                    did_x11_change = True
                # 统一在主窗与贴身角标之后再保活独立跟拍/更新胶囊 Z 序，杜绝与选人配装卡互抢置顶狂闪
                if need_topmost_raise:
                    self._raise_live_scan_badge_if_needed()
                    self._last_topmost_raise_ts = now_mono
                    did_x11_change = True
                if did_x11_change and self._gdk_display:
                    self._gdk_display.flush()
            finally:
                if self._gdk_display:
                    self._gdk_display.error_trap_pop_ignored()
        except Exception as exc:
            storage_io.log_throttled_error("linux_hud.sync_position_and_raise", exc)
        finally:
            self._in_sync_position_and_raise = False
        return True

    def _load_scaled_pixbuf(self, path: str, size: int = 22):
        if not path or not os.path.exists(path):
            return None
        key = (path, size)
        if key not in self._pixbuf_cache:
            try:
                self._pixbuf_cache[key] = self.GdkPixbuf.Pixbuf.new_from_file_at_scale(path, size, size, True)
            except Exception:
                self._pixbuf_cache[key] = None
        return self._pixbuf_cache[key]

    def _build_q_avatar_pixbuf(self, char_id: Optional[int], size: int = 24):
        """懒加载并 LRU 缓存带 1.5px #142342 描边环的 24×24 圆形 Q 版小头像，缺失时平滑降级几何星徽。"""
        import math

        sz = max(18, int(size))
        norm_cid = None
        if char_id is not None:
            try:
                v = int(char_id)
                if v > 0:
                    norm_cid = v
            except (TypeError, ValueError):
                norm_cid = None
        key = (norm_cid, sz)
        cached = self._q_avatar_pixbuf_cache.get(key)
        if cached is not None:
            self._q_avatar_pixbuf_cache.move_to_end(key)
            return cached

        pb_out = None
        try:
            surf = self.cairo.ImageSurface(self.cairo.FORMAT_ARGB32, sz, sz)
            cr = self.cairo.Context(surf)
            cx, cy = sz * 0.5, sz * 0.5
            r_in = max(4.0, sz * 0.5 - 1.2)
            path = resolve_q_avatar_path(norm_cid)
            drawn_img = False
            if path and os.path.isfile(path):
                try:
                    raw_pb = self.GdkPixbuf.Pixbuf.new_from_file_at_scale(path, sz, sz, False)
                    if raw_pb is not None:
                        cr.save()
                        cr.arc(cx, cy, r_in, 0, 2 * math.pi)
                        cr.clip()
                        cr.set_source_rgb(*HUD_PAPER_RGB)
                        cr.paint()
                        self.Gdk.cairo_set_source_pixbuf(cr, raw_pb, 0, 0)
                        cr.paint()
                        cr.restore()
                        drawn_img = True
                except Exception:
                    drawn_img = False
            if not drawn_img:
                cr.save()
                cr.arc(cx, cy, r_in, 0, 2 * math.pi)
                cr.clip()
                grad = self.cairo.LinearGradient(0, 0, 0, sz)
                grad.add_color_stop_rgb(0.0, 27 / 255.0, 91 / 255.0, 255 / 255.0)
                grad.add_color_stop_rgb(1.0, 17 / 255.0, 57 / 255.0, 166 / 255.0)
                cr.set_source(grad)
                cr.paint()
                cr.move_to(sz * 0.58, 0)
                cr.line_to(sz, 0)
                cr.line_to(sz * 0.72, sz)
                cr.line_to(sz * 0.34, sz)
                cr.close_path()
                cr.set_source_rgba(255 / 255.0, 81 / 255.0, 38 / 255.0, 0.70)
                cr.fill()
                # 冠军金五角星
                r_o, r_s = sz * 0.31, sz * 0.135
                cr.new_path()
                for i in range(10):
                    ang = -math.pi * 0.5 + i * (math.pi / 5.0)
                    rr = r_o if (i % 2 == 0) else r_s
                    px, py = cx + rr * math.cos(ang), cy + rr * math.sin(ang)
                    if i == 0:
                        cr.move_to(px, py)
                    else:
                        cr.line_to(px, py)
                cr.close_path()
                cr.set_source_rgb(*HUD_CHAMPION_GOLD_RGB)
                cr.fill()
                cr.restore()
            # 1.5px 深墨蓝细描边环 (#142342)
            cr.arc(cx, cy, sz * 0.5 - 0.85, 0, 2 * math.pi)
            cr.set_source_rgba(*HUD_INK_STROKE_RGBA)
            cr.set_line_width(1.5)
            cr.stroke()
            pb_out = self.Gdk.pixbuf_get_from_surface(surf, 0, 0, sz, sz)
        except Exception:
            pb_out = None

        if pb_out is not None:
            self._q_avatar_pixbuf_cache[key] = pb_out
            if len(self._q_avatar_pixbuf_cache) > 64:
                self._q_avatar_pixbuf_cache.popitem(last=False)
        return pb_out

    def _set_header_avatar_by_char(self, char_id: Optional[int]):
        self._active_char_id = char_id
        try:
            pb = self._build_q_avatar_pixbuf(char_id, size=24)
            if pb is not None:
                self.header_avatar.set_from_pixbuf(pb)
                self.header_avatar.show()
                return
        except Exception:
            pass
        self.header_avatar.hide()


    @staticmethod
    def _clean_train_highlight_tag(tags: list) -> str:
        """角标在专项特化改写排名、或出现极高价值关键节点（哨冲/必爆/满彩）时附加简短后缀，常规回合只净显所练属性。"""
        for t in tags or ():
            clean = t
            for ic in ("👑", "🥈", "🥉", "🔥", "✨", "⚡", "🎺", "⚠️", "🚨", "🎯", "*"):
                clean = clean.replace(ic, "")
            clean = clean.strip()
            if "特化" in clean or clean == "原评#1":
                return clean[:12]
        for t in tags or ():
            clean = t
            for ic in ("👑", "🥈", "🥉", "🔥", "✨", "⚡", "🎺", "⚠️", "🚨", "*"):
                clean = clean.replace(ic, "")
            clean = re.sub(r"\([^)]*\)", "", clean).strip()
            if any(k in clean for k in ("哨冲", "必爆", "满格", "满彩")):
                return clean[:6]
        return ""

    @classmethod
    def _format_train_subject_markup(
        cls,
        item: dict,
        state: Optional[dict] = None,
        style_key: str = "best",
        include_tag: bool = True,
        prefix: str = "",
        suffix_warn: str = "",
    ) -> str:
        """
        格式化训练按钮右侧说明：直接干脆显示当前所练单项主属性（如 防守、意识、弹跳），
        不显示副属性，也不再展示冗余的『差 XX 分』或『合训≈+XX』。
        """
        idx = int((item or {}).get("idx", 0) or 0)
        if idx == 0:
            return html.escape(f"{prefix}休息回体")
        props = (state or {}).get("props") or {}
        prop_max = (state or {}).get("prop_max") or {}

        main_id = 100 + idx
        main_name = STAT_NAMES.get(main_id, cls._short_cmd_label(item.get("name", "")))
        if prop_max and (int(prop_max.get(main_id, 9999)) - int(props.get(main_id, 0))) <= 0:
            main_part = f"{html.escape(main_name)}(满)"
        else:
            main_part = html.escape(main_name)

        pref_part = html.escape(prefix) if prefix else ""
        base_mk = f"{pref_part}{main_part}"

        if suffix_warn:
            return f"{base_mk} · {html.escape(suffix_warn)}"

        if include_tag:
            key_tag = cls._clean_train_highlight_tag((item or {}).get("hud_tags") or [])
            if key_tag:
                tag_fg = "#B45309" if style_key == "best" else "#0369A1"
                return f"{base_mk}<span size='88%' foreground='{tag_fg}'> · {html.escape(key_tag)}</span>"
        return base_mk

    @staticmethod
    def _clean_plain_pill_reason(tags: list, max_items: int = 1) -> str:
        """提取适合风格B奶白右侧色块的干净人话词条（去除冗余 Emoji 与杂乱星号）。"""
        if not tags:
            return ""
        picked = []
        for t in tags:
            clean = t
            for ic in ("👑", "🥈", "🥉", "🔥", "✨", "⚡", "🎺", "⚠️", "🚨", "*"):
                clean = clean.replace(ic, "")
            clean = clean.strip()
            if not clean or "合训" in clean:
                continue
            if any(k in clean for k in ("哨冲", "必爆", "满格", "满彩", "彩×", "差1升", "50%爆", "同框")):
                picked.append(clean)
            if len(picked) >= max_items:
                break
        if not picked and tags:
            for t0 in tags:
                c0 = t0
                for ic in ("👑", "🥈", "🥉", "🔥", "✨", "⚡", "🎺", "*"):
                    c0 = c0.replace(ic, "")
                if c0.strip() and "合训" not in c0:
                    picked.append(c0.strip())
                    break
        return " · ".join(picked[:max_items])

    @staticmethod
    def _strip_markup_to_clean_text(raw_markup: str) -> str:
        txt = re.sub(r"<[^>]+>", "", raw_markup or "")
        txt = html.unescape(txt)
        for ic in ("🏀", "👑", "🥈", "🥉", "🛒", "🎁", "⚡", "💰", "🎺", "🌴", "📖", "🎯"):
            txt = txt.replace(ic, "")
        return re.sub(r"\s+", " ", txt).strip(" ·|")

    def _rebuild_rows_box(self, max_chars: int = 46):
        for child in list(self.rows_box.get_children()):
            self.rows_box.remove(child)
        row_lines = [ln for ln in (self.full_markup or "").splitlines() if ln.strip()]
        for ln in row_lines:
            lbl = self.Gtk.Label()
            lbl.set_xalign(0.0)
            lbl.set_yalign(0.5)
            lbl.set_line_wrap(True)
            lbl.set_line_wrap_mode(self.Pango.WrapMode.WORD_CHAR)
            lbl.set_max_width_chars(max_chars)
            lbl.set_markup(ln)
            lbl.show()
            self.rows_box.pack_start(lbl, False, False, 0)

    def _rebuild_equip_strip(self):
        for child in list(self.equip_strip_box.get_children()):
            self.equip_strip_box.remove(child)
        has_tip = bool((self.tip_markup or "").strip())
        if (not self.diegetic_mode and self.collapsed) or not self.equip_icons_data:
            self.equip_strip_box.hide()
            self.rows_box.set_margin_bottom(5 if has_tip else 8)
            return
        stat_fg_map = {
            "投": "#C2410C",
            "弹": "#B45309",
            "运": "#0369A1",
            "体": "#047857",
            "防": "#4338CA",
            "意": "#7C3AED",
        }
        shown = 0
        for item in self.equip_icons_data[:5]:
            chip = self.Gtk.Box(orientation=self.Gtk.Orientation.HORIZONTAL, spacing=4)
            pb = self._load_scaled_pixbuf(item.get("icon_path", ""), size=21)
            if pb is not None:
                img = self.Gtk.Image.new_from_pixbuf(pb)
                chip.pack_start(img, False, False, 0)
            lbl = self.Gtk.Label()
            nm = html.escape(item.get("name", "")[:4])
            pref = html.escape(item.get("pref", "")[:1])
            if item.get("is_borrow"):
                lbl.set_markup(
                    f"<span size='x-small' foreground='#047857'><b>借·{nm}</b></span>"
                )
            elif item.get("active", True):
                pref_fg = stat_fg_map.get(pref, "#435370")
                pref_mk = f" <span size='x-small' foreground='{pref_fg}' weight='bold'>{pref}</span>" if pref else ""
                lbl.set_markup(
                    f"<span size='x-small' foreground='#101B33'><b>{nm}</b></span>{pref_mk}"
                )
            else:
                lbl.set_markup(f"<span size='x-small' foreground='#64748B'>{nm} 白</span>")
            chip.pack_start(lbl, False, False, 0)
            chip.show_all()
            self.equip_strip_box.pack_start(chip, False, False, 0)
            shown += 1
        if shown > 0:
            self.rows_box.set_margin_bottom(4)
            self.equip_strip_box.set_margin_bottom(6 if has_tip else 8)
            self.equip_strip_box.show()
        else:
            self.rows_box.set_margin_bottom(5 if has_tip else 8)
            self.equip_strip_box.hide()

    def _update_header(self, header_markup: str):
        self._last_header = header_markup
        if not self.diegetic_mode and not self.collapsed:
            self.header_label.set_markup(header_markup)

    def _set_scene_hidden(self, hidden: bool, refresh_markup: bool = True):
        if not hidden:
            self._cancel_deferred_hide()
        if self._scene_hidden == hidden:
            if hidden:
                self.hide_all_badges()
            return
        self._scene_hidden = hidden
        if hidden:
            self._trough_hidden = False
            self._cancel_main_reveal_timer()
            self._main_pending_reveal = False
            self._main_reveal_target_size = None
            self.drag_active = False
            self.hide_all_badges()
            if self._gdk_display:
                self._gdk_display.error_trap_push()
            try:
                # 保持窗口映射并透明移至屏外 + 置空点击区，避免 cosmic-comp 高频 unmap/map 导致丢窗
                self.Gtk.Widget.set_opacity(self.win, 0.0)
                self._main_visible_opacity = 0.0
                self.win.move(-8192, -8192)
                gdk_win = self.win.get_window()
                if gdk_win:
                    empty_reg = self.cairo.Region(self.cairo.RectangleInt(0, 0, 0, 0))
                    gdk_win.input_shape_combine_region(empty_reg, 0, 0)
                self.win.queue_draw()
                if self._gdk_display:
                    self._gdk_display.flush()
            finally:
                if self._gdk_display:
                    self._gdk_display.error_trap_pop_ignored()
        else:
            # 严禁在主窗仍停留在 (-8192, -8192) 时提前拉高透明度/raise；
            # 统一由 _apply_current_markup -> sync_position_and_raise 先 move_resize 回屏内，再亮透明度、恢复输入区并重绘
            if refresh_markup:
                self._apply_current_markup(sync_badges=False)

    _SLOT_EMOJI_STRIP_RE = re.compile(
        "["
        "\U0001F300-\U0001FAFF"
        "\u26A0\u26A1\u2705\u2728\u274C\u2757\u23F3\u23F8"
        "\uFE0F"
        "]+"
    )

    @classmethod
    def _strip_slot_emoji(cls, text: str) -> str:
        """与 Windows 渲染器同口径清理彩色 Emoji 与缺字箭头，杜绝 Linux/Windows 顶栏视觉差异。"""
        if not text:
            return ""
        cleaned = text.replace("➔", "→").replace("▸", "▶")
        return cls._SLOT_EMOJI_STRIP_RE.sub("", cleaned)

    def _format_native_slot_labels(self, raw_trough: str):
        """将『标签｜正文』格式化进顶栏浅冰灰原生第4槽（自动按游戏窗口高度缩放字号，并与 Windows 同口径清理 Emoji）。"""
        gh = self.last_game_rect[3] if self.last_game_rect else 1080
        scale = max(0.84, min(1.30, gh / 1080.0))
        pt_tag = round(12.6 * scale, 1)
        pt_body = round(12.8 * scale, 1)

        if "｜" in (raw_trough or ""):
            tag_s, body_s = raw_trough.split("｜", 1)
        else:
            plain = self._strip_markup_to_clean_text(raw_trough)
            tag_s, body_s = "星奈", (plain or "军师待命")

        tag_clean = self._strip_slot_emoji(self._strip_markup_to_clean_text(tag_s)).strip()[:10] or "星奈"
        self.slot_tag_label.set_markup(
            f"<span font_desc='Noto Sans CJK SC Black {pt_tag}' foreground='#FFFFFF'>{html.escape(tag_clean)}</span>"
        )
        self.slot_tag_label.show()

        # 若 body_s 已带显式深色系 span 则仅清理彩色 Emoji 后包裹字号，否则自动着深墨蓝并高亮关键数字
        if "<span" in body_s and any(
            c in body_s for c in (HUD_TEXT_INK, "#1B5BFF", "#E03A12", "#F03E5A", "#253B52", "#1E88E5", "#C2410C", "#B91C1C")
        ):
            body_no_emoji = self._strip_slot_emoji(body_s)
            body_mk = f"<span font_desc='Noto Sans CJK SC Bold {pt_body}'>{body_no_emoji}</span>"
        else:
            is_warn_body = ("⚠️" in body_s) or ("高危" in body_s) or ("空转" in body_s)
            b_clean = self._strip_slot_emoji(self._strip_markup_to_clean_text(body_s))
            b_clean = truncate_badge_label(re.sub(r"\s+", " ", b_clean).strip(), 64)
            b_esc = html.escape(b_clean)
            b_esc = re.sub(
                r"(\d+/\d+|EV\s*\d+|\+\d+)",
                r"<span foreground='#1B5BFF'>\1</span>",
                b_esc,
            )
            fg_main = "#F03E5A" if is_warn_body else HUD_TEXT_INK
            body_mk = f"<span font_desc='Noto Sans CJK SC Bold {pt_body}' foreground='{fg_main}'>{b_esc}</span>"
        self.header_label.set_markup(body_mk)

    def _apply_current_markup(self, sync_badges: bool = False):
        if getattr(self, "_closing", False):
            return
        if self._is_effectively_hidden():
            return
        if self.diegetic_mode and getattr(self, "_trough_hidden", False):
            self._hide_main_trough_offscreen()
            if sync_badges:
                self.sync_position_and_raise(force=False, sync_badges=True)
            return

        if self._is_pregame_card_mode():
            layout = self._compute_pregame_card_layout()
            if layout is not None:
                self.header_ev.hide()
                self.rows_box.hide()
                self.equip_strip_box.hide()
                self.tip_box.hide()
                self.pregame_canvas.set_size_request(int(layout["win_w"]), int(layout["win_h"]))
                self.pregame_canvas.show()
                self.sync_position_and_raise(force=True, sync_badges=sync_badges)
                if self._gdk_display:
                    self._gdk_display.error_trap_push()
                try:
                    self.win.queue_draw()
                finally:
                    if self._gdk_display:
                        self._gdk_display.error_trap_pop_ignored()
                self.GLib.idle_add(self._idle_redraw_and_raise)
                return

        self.pregame_canvas.hide()
        self.header_ev.show()
        if self.diegetic_mode:
            is_initactor = (self._active_view_mode == "initactor") and bool(self.equip_icons_data or self.full_markup)
            if is_initactor:
                gh = self.last_game_rect[3] if self.last_game_rect else 1080
                scale = max(0.84, min(1.30, gh / 1080.0))
                pt_tag = round(11.6 * scale, 1)
                self.slot_tag_label.set_markup(
                    f"<span font_desc='Noto Sans CJK SC Black {pt_tag}' foreground='#FFFFFF'>选人配装</span>"
                )
                self.slot_tag_label.show()
                self._set_header_avatar_by_char(self._active_char_id)
                self.header_label.set_markup(self.trough_markup)
                self._rebuild_rows_box(max_chars=66)
                self.rows_box.show()
                self._rebuild_equip_strip()
                tip_lines = [ln for ln in (self.tip_markup or "").splitlines() if ln.strip()]
                if tip_lines:
                    self.tip_label.set_markup("\n".join(tip_lines[:2]))
                    self.tip_label.show()
                    self.tip_box.show()
                else:
                    self.tip_box.hide()
            else:
                self._format_native_slot_labels(self.trough_markup)
                self.rows_box.hide()
                self.equip_strip_box.hide()
                self.tip_box.hide()
        else:
            self._set_header_avatar_by_char(self._active_char_id)
            if self.collapsed:
                self.slot_tag_label.hide()
                self.header_label.set_markup(
                    f"{self.mini_markup}  <span size='x-small' foreground='#526585'>▸</span>"
                )
                self.rows_box.hide()
                self.equip_strip_box.hide()
                self.tip_box.hide()
            else:
                if self._active_view_mode == "initactor":
                    gh = self.last_game_rect[3] if self.last_game_rect else 1080
                    scale = max(0.84, min(1.30, gh / 1080.0))
                    pt_tag = round(11.6 * scale, 1)
                    self.slot_tag_label.set_markup(
                        f"<span font_desc='Noto Sans CJK SC Black {pt_tag}' foreground='#FFFFFF'>选人配装</span>"
                    )
                    self.slot_tag_label.show()
                else:
                    self.slot_tag_label.hide()
                self.header_label.set_markup(
                    getattr(self, "_last_header", "<span weight='bold' foreground='#1B5BFF'>★ 星奈 · 实时军师</span>")
                )
                self._rebuild_rows_box(max_chars=50)
                self.rows_box.show()
                self._rebuild_equip_strip()
                tip_clean = (self.tip_markup or "").strip()
                if tip_clean:
                    self.tip_label.set_markup(tip_clean)
                    self.tip_label.show()
                    self.tip_box.show()
                else:
                    self.tip_box.hide()

        self._update_focus_btn_label()
        # 由 sync_position_and_raise 统一按最新 preferred_size 原子 move_resize，杜绝顶栏胶囊先缩放再偏移回弹
        self.sync_position_and_raise(force=True, sync_badges=sync_badges)
        if self._gdk_display:
            self._gdk_display.error_trap_push()
        try:
            self.win.queue_draw()
        finally:
            if self._gdk_display:
                self._gdk_display.error_trap_pop_ignored()
        self.GLib.idle_add(self._idle_redraw_and_raise)

    def _idle_redraw_and_raise(self):
        if getattr(self, "_closing", False):
            return False
        try:
            if not self._is_effectively_hidden():
                self.win.queue_draw()
                self.sync_position_and_raise(force=False, sync_badges=False)
        except Exception:
            pass
        return False

    def set_markup(
        self,
        markup_str: str,
        mini_summary: str = None,
        equip_icons: list = None,
        tip_markup: str = "",
        trough_summary: str = None,
        refresh_now: bool = True,
    ):
        self.full_markup = markup_str
        self.tip_markup = tip_markup or ""
        self.equip_icons_data = list(equip_icons) if equip_icons else []
        if mini_summary:
            self.mini_markup = mini_summary
        if trough_summary:
            self.trough_markup = trough_summary
        elif mini_summary:
            self.trough_markup = mini_summary
        if refresh_now:
            self._apply_current_markup(sync_badges=False)


    # -----------------------------------------------------------------
    # 6 大场景贴身角标计算与一键联动刷新 (refresh_scene_overlay · 风格B)
    # -----------------------------------------------------------------

    @staticmethod
    def _short_cmd_label(name: str) -> str:
        """从 '2号·弹跳' 提炼短名 '弹跳' 用于近分并排副章。"""
        if "·" in (name or ""):
            return name.split("·", 1)[1].strip()
        return (name or "").strip()


def _decode_log_line_bytes(raw_line: bytes) -> str:
    """将完整单行原始字节流安全解码为 UTF-8 字符串，并规范化末尾 CRLF 为 LF。"""
    line = raw_line.decode("utf-8", errors="ignore")
    if line.endswith("\r\n"):
        return line[:-2] + "\n"
    return line


def read_complete_log_lines(
    fp,
    partial_line: str | bytes = b"",
    max_partial_len: int = 65536,
) -> tuple[list[str], str | bytes]:
    """
    从增量追加的日志句柄读取所有以 '\\n' 结尾的完整行，并将末尾未换行的半截行暂存返回。
    当 fp 以二进制模式 ('rb') 打开时，在字节层攒齐完整 b'\\n' 后再整行 UTF-8 解码，
    彻底免疫 Unity/.NET 分块刷盘将多字节 UTF-8 汉字劈在 EOF 处导致 TextIOWrapper 静默丢字的问题；
    同时向后兼容历史文本模式句柄 ('r')。
    """
    complete: list[str] = []
    carry: str | bytes = partial_line if partial_line is not None else b""
    while True:
        chunk = fp.readline()
        if not chunk:
            break
        if isinstance(chunk, (bytes, bytearray)):
            carry_b = bytes(carry) if isinstance(carry, (bytes, bytearray)) else (carry.encode("utf-8") if carry else b"")
            chunk_b = bytes(chunk)
            if not chunk_b.endswith(b"\n") and len(carry_b) + len(chunk_b) < max_partial_len:
                carry = carry_b + chunk_b
                break
            raw_line = (carry_b + chunk_b) if carry_b else chunk_b
            carry = b""
            complete.append(_decode_log_line_bytes(raw_line))
        else:
            carry_s = carry if isinstance(carry, str) else carry.decode("utf-8", errors="ignore")
            if not chunk.endswith("\n") and len(carry_s) + len(chunk) < max_partial_len:
                carry = carry_s + chunk
                break
            line = (carry_s + chunk) if carry_s else chunk
            carry = ""
            complete.append(line)
    return complete, carry


def split_trailing_partial_line(
    data: str | bytes,
    max_partial_len: int = 65536,
) -> tuple[str, str | bytes]:
    """
    拆分一次性快读日志末尾可能尚未写完换行符的半截行，留给后续增量监听拼齐。
    二进制 bytes 输入会在切分后再对完整前缀做 UTF-8 解码，确保末尾半个多字节汉字以原始 bytes 留存。
    """
    if isinstance(data, (bytes, bytearray)):
        raw = bytes(data)
        if not raw:
            return "", b""
        if raw.endswith(b"\n"):
            return raw.decode("utf-8", errors="ignore").replace("\r\n", "\n"), b""
        nl_pos = raw.rfind(b"\n")
        if nl_pos < 0:
            if len(raw) < max_partial_len:
                return "", raw
            return raw.decode("utf-8", errors="ignore").replace("\r\n", "\n"), b""
        tail_part = raw[nl_pos + 1:]
        if len(tail_part) < max_partial_len:
            head_txt = raw[:nl_pos + 1].decode("utf-8", errors="ignore").replace("\r\n", "\n")
            return head_txt, tail_part
        return raw.decode("utf-8", errors="ignore").replace("\r\n", "\n"), b""

    text = data or ""
    if not text or text.endswith("\n"):
        return text, ""
    nl_pos = text.rfind("\n")
    if nl_pos < 0:
        if len(text) < max_partial_len:
            return "", text
        return text, ""
    tail_part = text[nl_pos + 1:]
    if len(tail_part) < max_partial_len:
        return text[:nl_pos + 1], tail_part
    return text, ""


_STARTUP_FAST_SKIP_PREFIXES = (
    "\t",
    "UnityEngine.",
    "XLua.",
    "P3Client.",
    "Animancer.",
    "DG.Tweening.",
    "System.",
)
_RE_STARTUP_TRAIN_CMD_IDX = re.compile(r"cmd_idx\s*=\s*(\d+)")
_RE_STARTUP_BUY_ITEM_ID = re.compile(r"store_item_id\s*=\s*(\d+)")
_RE_STARTUP_LOAD_STORY = re.compile(
    r"\[EDU_MODEL\]_LoadStory:\s+(\d+)\s+([^\t\r\n]+?)(?:\s+new_disable_speed_up=|\s{2,}|$)"
)
_RE_STARTUP_CHOICE_SKILL_ID = re.compile(r"skill_id\s*=\s*(\d+)")
_RE_STARTUP_INITACTOR_REC = re.compile(
    r"request_call:\s+education\.cs_edu_initactor_record\s*\{initactor_cfg_id\s*=\s*(\d+)\}"
)


def hydrate_startup_state(state: dict, logs: list[str], tail_text: str) -> dict:
    """
    冷启动按真实时间顺序单遍还原当前育成局状态与 UI 栈：
    1. 先对跨断线/续玩保留的 history_prefix 还原单局累计数据（#82 已购、商店消费、哨子 70/71、小游戏次数、和歌刷新周次等），不污染瞬时 UI 栈；
    2. 再对 cur_seg 单遍按行顺序交错执行 update_ui_state_from_line 与 update_state_from_token，
       彻底杜绝旧版「先扫 token 再倒回去扫 UI」时 cur_seg 开头的 cs_start_education 反手清空 note_egg_bought/store_spent_gold 等数据字段的 Bug。
    """
    history_prefix, cur_seg, found_start = _collect_current_run_segments(logs, tail_text)
    full_run_seg = (history_prefix + "\n" + cur_seg) if history_prefix else cur_seg

    pre_matches = list(_RE_STARTUP_INITACTOR_REC.finditer(tail_text))
    last_pre_edu_pos = pre_matches[-1].start() if pre_matches else -1
    last_start_edu_pos = max(
        tail_text.rfind("education.cs_start_education"),
        tail_text.rfind("education.cs_start_auto_education"),
        tail_text.rfind("education.cs_restore_education"),
    )
    last_end_edu_pos = tail_text.rfind("education.cs_end_education")
    in_pre_edu = last_pre_edu_pos > max(last_start_edu_pos, last_end_edu_pos)

    def _replay_segment_chronologically(seg_text: str, *, include_ui: bool):
        if not seg_text:
            return None
        buf_parts: list[str] = []
        buf_len = 0
        sk_buf = [""]
        last_cmds = None
        skip_pfx = _STARTUP_FAST_SKIP_PREFIXES

        for line in seg_text.splitlines(True):
            if not buf_parts and not sk_buf[0]:
                if not line or line.startswith(skip_pfx) or "cs_heartbeat" in line:
                    continue

            if "[EDU_MODEL] 更新育成数据" in line:
                buf_parts = [line]
                buf_len = len(line)
            elif buf_parts:
                buf_parts.append(line)
                buf_len += len(line)
                if buf_len > 250000:
                    buf_parts = []
                    buf_len = 0

            if include_ui:
                update_ui_state_from_line(state, line, sk_buf)
            elif "解锁育成货币" in line:
                apply_unlock_edu_currency_line(state, line)
            elif "request_call:" in line:
                if "education.cs_edu_choice_skill" in line:
                    sk_m = _RE_STARTUP_CHOICE_SKILL_ID.search(line)
                    if sk_m:
                        sid_chosen = int(sk_m.group(1))
                        if sid_chosen > 0:
                            state.setdefault("learned_skills", set()).add(sid_chosen)
                elif "education.cs_start_games" in line:
                    state["minigame_play_cnt"] = int(state.get("minigame_play_cnt", 0) or 0) + 1
                elif "refresh_team_building" in line or "team_building_refresh" in line:
                    cur_wk_rf = min(7, max(1, (infer_exp_round(state) - 1) // 7 + 1))
                    state.setdefault("waka_refresh_used_weeks", set()).add(cur_wk_rf)

            if "request_call:" in line:
                if "education.cs_train" in line:
                    cm = _RE_STARTUP_TRAIN_CMD_IDX.search(line)
                    if cm:
                        c_idx = int(cm.group(1))
                        if 1 <= c_idx <= 6:
                            state["train_counts"][c_idx] = state["train_counts"].get(c_idx, 0) + 1
                elif "education.cs_buy_edu_item" in line:
                    bm = _RE_STARTUP_BUY_ITEM_ID.search(line)
                    if bm:
                        _apply_facility_book_purchase(state, int(bm.group(1)))

            if "[EDU_MODEL]_LoadStory:" in line:
                sm = _RE_STARTUP_LOAD_STORY.search(line)
                if sm:
                    apply_load_story_event(state, sm.group(1), sm.group(2).strip())

            if buf_parts and line.rstrip().endswith("}"):
                tok = extract_complete_edu_model_token("".join(buf_parts), line)
                if tok:
                    buf_parts = []
                    buf_len = 0
                    update_state_from_token(state, tok)
                    if "train_cmds" in tok and "train_cmds = {}" not in tok:
                        c = parse_train_cmd_block(tok)
                        if len(c) == 6:
                            last_cmds = c

        return last_cmds

    if history_prefix:
        _replay_segment_chronologically(history_prefix, include_ui=False)

    last_init_cmds = _replay_segment_chronologically(cur_seg, include_ui=(not in_pre_edu))

    # 计算已完成平时行动总次数（兼顾从头开局与中途 cs_restore_education 续玩恢复的局，含平时休息 cs_decide）
    level_base_clicks = {1: 0, 2: 3, 3: 7, 4: 12, 5: 18}
    fac_total_clicks = sum(
        level_base_clicks.get(state["focus_levels"].get(k, 1), 0) + state["train_counts"].get(k, 0)
        for k in range(1, 7)
    )
    log_train_clicks = len(re.findall(r"request_call:\s+education\.cs_train", full_run_seg))
    log_rest_clicks = len(re.findall(r"request_call:\s+education\.cs_decide\s*\{decide_type\s*=\s*2\}", full_run_seg))
    if found_start:
        state["round"] = log_train_clicks + log_rest_clicks + 1
    else:
        state["round"] = max(log_train_clicks + log_rest_clicks, fac_total_clicks + log_rest_clicks) + 1

    if in_pre_edu:
        replay_ui_state_from_text(
            state,
            tail_text[max(0, last_pre_edu_pos - 4096):],
            preserve_edu_data=True,
        )
        if not state.get("pre_edu_char_id"):
            in_pre_edu = False
    elif last_init_cmds and cur_seg.rfind("train_cmds = {") > max(
        cur_seg.rfind("education.cs_train"), cur_seg.rfind("education.cs_decide")
    ):
        state["train_anim_lock"] = False

    return {
        "history_prefix": history_prefix,
        "cur_seg": cur_seg,
        "full_run_seg": full_run_seg,
        "found_start": found_start,
        "last_init_cmds": last_init_cmds,
        "in_pre_edu": in_pre_edu,
        "pre_edu_cid": int(pre_matches[-1].group(1)) if (in_pre_edu and pre_matches) else None,
    }


def _list_logs_chronologically(log_dir: str) -> list[str]:
    """按文件修改时间升序（st_mtime_ns，同秒回退文件名）列出游戏日志，避免跨年时 12_31 字典序压过 01_01。"""
    if not log_dir or not os.path.isdir(log_dir):
        return []
    files = glob.glob(os.path.join(log_dir, "*.txt"))
    if not files:
        return []

    def _sort_key(p: str) -> tuple[int, str]:
        try:
            mt_ns = int(os.stat(p).st_mtime_ns)
        except OSError:
            mt_ns = -1
        return (mt_ns, os.path.basename(p))

    return sorted(files, key=_sort_key)


def _find_latest_log_in_dir(log_dir: str) -> Optional[str]:
    """按文件修改时间（st_mtime_ns，同秒回退文件名）定位最新游戏日志，避免跨年时 12_31 字典序压过 01_01。"""
    logs = _list_logs_chronologically(log_dir)
    return logs[-1] if logs else None


def watch_live(strategy_name=None, auto_play=False, use_gui=True):
    if not IS_WINDOWS:
        try:
            faulthandler.enable(all_threads=True)
        except Exception:
            pass
        sys.stdout = _SafeOutputStream(sys.stdout, HUD_FALLBACK_LOG)
        sys.stderr = _SafeOutputStream(sys.stderr, HUD_FALLBACK_LOG)
        for _ign_sig in ("SIGHUP", "SIGPIPE"):
            if hasattr(signal, _ign_sig):
                try:
                    signal.signal(getattr(signal, _ign_sig), signal.SIG_IGN)
                except Exception:
                    pass
        try:
            with open(HUD_PID_FILE, "w", encoding="utf-8") as _pf:
                _pf.write(f"{os.getpid()}\n")
        except Exception:
            pass

        def _cleanup_pid_file():
            try:
                if os.path.exists(HUD_PID_FILE):
                    with open(HUD_PID_FILE, "r", encoding="utf-8") as _pf:
                        if _pf.read().strip() == str(os.getpid()):
                            os.remove(HUD_PID_FILE)
            except Exception:
                pass

        atexit.register(_cleanup_pid_file)

    hud_cfg = load_hud_config()
    _exp_skill_ocr_loaded = False

    def _sync_experimental_skill_ocr_learner(cfg_obj: dict) -> None:
        nonlocal _exp_skill_ocr_loaded
        env_raw = str(os.environ.get("LQSN_EXPERIMENTAL_SKILL_OCR_LEARN") or "").strip().lower()
        want_enable = bool((cfg_obj or {}).get("experimental_skill_ocr_learn", False)) or (
            env_raw in ("1", "true", "yes", "on")
        )
        plugin_path = os.path.join(BASE_DIR, "src", "experimental", "skill_ocr_learner.py")
        if want_enable and os.path.isfile(plugin_path):
            if not _exp_skill_ocr_loaded:
                try:
                    ns: dict = {"__file__": plugin_path, "__name__": "_lqsn_exp_skill_ocr_learner"}
                    with open(plugin_path, "r", encoding="utf-8") as _pf:
                        exec(compile(_pf.read(), plugin_path, "exec"), ns)
                    installer = ns.get("install_experimental_skill_ocr_learner")
                    if callable(installer) and installer():
                        _exp_skill_ocr_loaded = True
                        print(
                            "🧪 [实验隔离] 已启用选技纯本地 OCR 自学习"
                            "（仅写 data/learned_skills_staging.json，不修改 skill_catalog.json，不进正式版）"
                        )
                except Exception as _exp_err:
                    print(f"⚠️ [实验隔离] 加载选技本地 OCR 自学习失败（已安全降级关闭）: {_exp_err}")
        elif _exp_skill_ocr_loaded:
            register_staging_skill_provider(None)
            register_unknown_skill_learner(None)
            _exp_skill_ocr_loaded = False
            print("🧪 [实验隔离] 已卸载选技纯本地 OCR 自学习")

    _sync_experimental_skill_ocr_learner(hud_cfg)
    if strategy_name is None or not str(strategy_name).strip():
        strategy_name = normalize_strategy_name(hud_cfg.get("strategy_name"))
    else:
        resolved_arg = resolve_strategy_name(strategy_name)
        strategy_name = resolved_arg or str(strategy_name).strip()
        if resolved_arg and normalize_strategy_name(hud_cfg.get("strategy_name")) != resolved_arg:
            hud_cfg["strategy_name"] = resolved_arg
            try:
                hud_cfg = save_hud_config(hud_cfg)
            except Exception:
                pass
    strategy = load_strategy(strategy_name)
    event_db = load_event_db()
    hud_cfg_mtime = os.path.getmtime(get_effective_hud_config_file()) if os.path.exists(get_effective_hud_config_file()) else 0.0

    active_log_dir = get_effective_log_dir(interactive_on_missing=True)
    logs = _list_logs_chronologically(active_log_dir)
    if not logs:
        print(f"未找到游戏日志（当前查找目录: {active_log_dir}）。请先启动游戏或检查 config/local_paths.json。")
        return
    latest_log = logs[-1]
    print(f"📡 实时军师 HUD 模式已启动！当前流派：【{strategy['name']}】")
    if strategy.get("experimental"):
        print("🧪 提示：当前所选流派为实验版（持续实机校准中），欢迎抢先试用；如遇估价或提示异常，欢迎通过 GitHub Issue 或控制台反馈入口分享对局日志一起共建！")
    disabled_init = [k for k, *_ in HUD_RECOMMENDATION_SPECS if not is_hud_rec_enabled(hud_cfg, k)]
    if disabled_init:
        print(f"⚙️ 当前已关闭的 HUD 推荐：{', '.join(disabled_init)}（可用 hud on/off/cfg 随时切换）")
    print(f"📂 正在监听最新日志：{os.path.basename(latest_log)}（原生贴身角标 + 底部深海蓝槽 HUD 已就绪）...")

    state = make_initial_state()
    _pace_prior_cache: dict[str, object] = {"key": None, "profiles": {}}

    def _load_live_account_pace_profiles() -> dict[str, dict]:
        try:
            runs_path = os.path.join(profile_store.get_runs_dir(base_dir=BASE_DIR), "detailed_runs.json")
            if not os.path.isfile(runs_path):
                return {}
            st_runs = os.stat(runs_path)
            eff_eid = str(profile_store.get_active_role_id(base_dir=BASE_DIR) or "").strip()
            ckey = (os.path.abspath(runs_path), int(st_runs.st_mtime_ns), int(st_runs.st_size), eff_eid)
            if _pace_prior_cache.get("key") == ckey and isinstance(_pace_prior_cache.get("profiles"), dict):
                return dict(_pace_prior_cache["profiles"])
            with open(runs_path, "r", encoding="utf-8") as fp_runs:
                raw_runs = json.load(fp_runs)
            if not isinstance(raw_runs, list):
                return {}
            tbl = build_account_pace_prior_table(raw_runs, my_eid=eff_eid)
            _pace_prior_cache["key"] = ckey
            _pace_prior_cache["profiles"] = dict(tbl)
            return dict(tbl)
        except Exception:
            return {}

    state["player_pace_profiles"] = _load_live_account_pace_profiles()

    hud = None
    if use_gui:
        try:
            if IS_WINDOWS:
                hud = WindowsFloatingHUD(
                    strategy,
                    auto_play,
                    STAT_NAMES,
                    get_whistle_step,
                    format_character_note_advice_hud_markup,
                    hud_config=hud_cfg,
                    compute_view_mode_fn=compute_active_hud_view_mode,
                    format_turn_header_fn=format_hud_turn_header,
                    format_weekday_tips_fn=format_weekday_hud_tips,
                    format_weekday_shop_tip_fn=format_weekday_shop_tip,
                    extract_weekday_shop_badge_fn=extract_weekday_shop_badge,
                    extract_weekday_shop_items_fn=extract_weekday_shop_items,
                    check_synergy_fn=check_lineup_and_equip_synergy,
                    get_char_role_tags_fn=get_char_role_tags,
                    store_item_catalog=STORE_ITEM_CATALOG,
                )
            else:
                hud = FloatingHUD(strategy, auto_play, hud_config=hud_cfg)
        except Exception as e:
            print(f"⚠️ GUI 悬浮窗初始化失败 ({e})，回退为纯终端模式。")
            hud = None

    f = open(latest_log, "rb")
    tail_text, partial_line = split_trailing_partial_line(f.read())
    startup_ctx = hydrate_startup_state(state, logs, tail_text)
    cur_seg = startup_ctx["cur_seg"]
    last_init_cmds = startup_ctx["last_init_cmds"]
    startup_in_pre_edu = bool(startup_ctx.get("in_pre_edu"))
    startup_pre_edu_cid = startup_ctx.get("pre_edu_cid")

    # 检查启动瞬间是否正停留在「开局选人编队界面」、「事件二选一」、「选技能三选一」、「周末出行界面」或「训练界面」
    note_chars, note_rules, note_rel_scores, note_entries_cat = load_note_static_db()
    note_pool = sync_note_and_actor_pool(note_chars, note_entries_cat)

    last_choice_pos = cur_seg.rfind("[SCENARIO]进入选择节点")
    last_branch_req_pos = cur_seg.rfind("education.cs_event_branch")
    last_train_req_pos = max(cur_seg.rfind("education.cs_train"), cur_seg.rfind("education.cs_decide"))
    last_cmds_pos = cur_seg.rfind("train_cmds = {")
    _last_wk_m = None
    for _m_wk in re.finditer(r"\bteam_building_list\s*=\s*\{", cur_seg):
        _last_wk_m = _m_wk
    last_wk_pos = _last_wk_m.start() if _last_wk_m else -1

    cur_pre_edu_cid = None
    auto_scan_running = False
    bg_pool_sync_running = False
    last_bg_pool_sync_ts = time.monotonic()
    last_rendered_skill_sig = None
    skill_state_buf = [""]
    note_pool_mtime = (
        os.path.getmtime(_resolve_active_note_pool_file())
        if os.path.exists(_resolve_active_note_pool_file())
        else 0.0
    )
    daily_status_f_init = profile_store.get_daily_status_path(base_dir=BASE_DIR)
    daily_status_mtime = os.path.getmtime(daily_status_f_init) if os.path.exists(daily_status_f_init) else 0.0
    target_pos_f_init = get_pregame_target_pos_file()
    target_pos_mtime = os.path.getmtime(target_pos_f_init) if os.path.exists(target_pos_f_init) else 0.0
    active_profile_rev = _get_active_profile_revision_safe()
    active_profile_id = profile_store.get_active_profile_id(base_dir=BASE_DIR)
    role_tracker = RoleIdentityTracker()

    def _load_cur_borrow_quota() -> Optional[dict]:
        cur_log_dir = os.path.dirname(latest_log) if latest_log else None
        return load_live_note_borrow_quota(
            logs_dir=cur_log_dir,
            cache_file=profile_store.get_daily_status_path(base_dir=BASE_DIR),
            base_dir=BASE_DIR,
        )

    def _build_pre_edu_note_sd_kwargs(cid: int) -> dict:
        """零磁盘 IO 命中内存缓存：组装与作战室 100% 同口径的供需与同步目标位置参数。"""
        cobj_pre = note_chars.get(int(cid), {}) if isinstance(note_chars, dict) else {}
        native_pos_pre = normalize_pos_code(cobj_pre.get("best_pos") or "")
        synced_target_pos = get_char_pregame_target_pos(int(cid), native_pos_pre)
        try:
            import cap_supply_demand as _csd_hud
            import equipment_advisor as _eq_hud
            from note_advisor import get_cached_account_supply_demand_hints as _get_sd_hints
        except ImportError:
            from src import cap_supply_demand as _csd_hud
            from src import equipment_advisor as _eq_hud
            from src.note_advisor import get_cached_account_supply_demand_hints as _get_sd_hints
        try:
            hints = _get_sd_hints(base_dir=BASE_DIR, state=state)
            pace_tbl = hints.get("pace_prior_tbl") or {}
            enh_lv = hints.get("enhance_lv")
            runs_ref = hints.get("runs") or []
            arch = _csd_hud.infer_char_archetype(cobj_pre, runs=runs_ref, hud_cfg=hud_cfg)
            focus_st = hud_cfg.get("focus_stat") or None
            eq_adv = _eq_hud.recommend_equipments_for_character(
                int(cid),
                mode="score",
                focus_stat=focus_st,
                note_pool=note_pool,
                pace_prior_tbl=pace_tbl,
                archetype=arch,
                enhance_lv=enh_lv,
            )
            eq_cards = eq_adv.get("owned_loadout") or eq_adv.get("bis_loadout") or None
            return {
                "target_pos": synced_target_pos,
                "archetype": arch,
                "equip_cards": eq_cards,
                "focus_stat": focus_st,
                "pace_prior_tbl": pace_tbl,
                "enhance_lv": enh_lv,
            }
        except Exception:
            return {"target_pos": synced_target_pos}

    def _note_pool_brief_sig(pool_obj: Optional[dict]) -> tuple:
        if not isinstance(pool_obj, dict):
            return ()
        own = pool_obj.get("own_notes") or {}
        bor = pool_obj.get("borrowed_notes") or {}
        bor_sig = tuple(
            (
                str(k),
                tuple(sorted(str(s) for s in ((v or {}).get("borrow_sources") or []))) if isinstance(v, dict) else (),
                bool((v or {}).get("borrowed_today", False)) if isinstance(v, dict) else False,
            )
            for k, v in sorted(bor.items(), key=lambda kv: str(kv[0]))
        )
        return (
            tuple(sorted(str(k) for k in own.keys())),
            bor_sig,
            tuple(sorted(int(x) for x in (pool_obj.get("owned_actors") or []))),
        )

    def _trigger_bg_note_pool_sync_if_due(req_cid: int) -> None:
        nonlocal bg_pool_sync_running, last_bg_pool_sync_ts
        now_m = time.monotonic()
        if bg_pool_sync_running or (now_m - last_bg_pool_sync_ts) < 2.0:
            return
        bg_pool_sync_running = True
        last_bg_pool_sync_ts = now_m
        prev_sig = _note_pool_brief_sig(note_pool)

        def _bg_sync_worker():
            nonlocal bg_pool_sync_running
            try:
                synced = sync_note_and_actor_pool(note_chars, note_entries_cat)
                pool_f = _resolve_active_note_pool_file()
                new_mt = os.path.getmtime(pool_f) if os.path.exists(pool_f) else 0.0
                changed = _note_pool_brief_sig(synced) != prev_sig

                def _apply_bg_synced():
                    nonlocal note_pool, note_pool_mtime
                    note_pool = synced
                    if new_mt > note_pool_mtime:
                        note_pool_mtime = new_mt
                    if (
                        changed
                        and hud
                        and cur_pre_edu_cid == req_cid
                        and state.get("pre_edu_char_id") == req_cid
                        and compute_active_hud_view_mode(state) == "initactor"
                    ):
                        adv_fresh = recommend_notes_for_character(
                            req_cid,
                            note_chars,
                            note_rules,
                            note_rel_scores,
                            note_pool,
                            plan_mode=hud_cfg.get("skill_mode", "score"),
                            borrow_quota=_load_cur_borrow_quota(),
                            **_build_pre_edu_note_sd_kwargs(req_cid),
                        )
                        if adv_fresh:
                            hud.render_note_selection(adv_fresh, "", "")
                    return False

                if hud and hasattr(hud, "GLib"):
                    hud.GLib.idle_add(_apply_bg_synced)
                else:
                    _apply_bg_synced()
            except Exception:
                pass
            finally:
                bg_pool_sync_running = False

        threading.Thread(target=_bg_sync_worker, daemon=True).start()
    rainbow_auto_capture = None
    try:
        from note_scan_session import RainbowNoteAutoCaptureController

        def _on_linux_rainbow_captured(info: dict) -> None:
            msg = str((info or {}).get("message") or "").strip()
            if msg:
                print(f"\n{msg}")

        rainbow_auto_capture = RainbowNoteAutoCaptureController(
            owner="linux_hud",
            on_captured=_on_linux_rainbow_captured,
        )
    except Exception:
        rainbow_auto_capture = None

    roster_detail_auto_capture = None
    try:
        from roster_detail_parser import RosterDetailAutoCaptureController

        def _on_linux_roster_detail_captured(info: dict) -> None:
            msg = str((info or {}).get("message") or "").strip()
            if msg:
                print(f"\n📋 {msg}")

        roster_detail_auto_capture = RosterDetailAutoCaptureController(
            owner="linux_hud",
            on_captured=_on_linux_roster_detail_captured,
        )
    except Exception:
        roster_detail_auto_capture = None

    gacha_chain_ocr_lock = threading.Lock()
    pending_gacha_ocr_result: list[tuple[int, list[dict], dict]] = []
    pending_blizzard_gacha_ocr_results: list[tuple[tuple, dict, dict]] = []
    pending_blizzard_gacha_ocr_finished: list[tuple[tuple, dict]] = []
    gacha_chain_auto_capture = None
    apply_visual_blizzard_unknown_gacha_to_state = None  # type: ignore
    build_blizzard_gacha_pool_sig = None  # type: ignore
    get_blizzard_unknown_gacha_slots = None  # type: ignore
    try:
        from gacha_visual_parser import (
            GachaChainAutoCaptureController,
            apply_visual_blizzard_unknown_gacha_to_state,
            apply_visual_gacha_pool_to_state,
            build_blizzard_gacha_pool_sig,
            get_blizzard_unknown_gacha_slots,
        )

        def _on_linux_gacha_chain_ocr_resolved(ev_seq: int, g_list: list[dict], meta: dict) -> None:
            with gacha_chain_ocr_lock:
                pending_gacha_ocr_result.clear()
                pending_gacha_ocr_result.append((int(ev_seq), list(g_list), dict(meta or {})))

        def _is_linux_gacha_chain_event_pending(ev_seq: int) -> bool:
            return (
                bool(state.get("gasha_is_continue"))
                and bool(state.get("gasha_pool_stale"))
                and not bool(state.get("gasha_spell_popup_open"))
                and int(state.get("gasha_chain_event_seq", 0) or 0) == int(ev_seq)
                and compute_active_hud_view_mode(state) == "weekend_gashapon"
            )

        def _get_linux_gacha_parse_ctx(_ev_seq: int):
            return (
                [dict(x) for x in (state.get("gashapon_list") or ()) if isinstance(x, dict)],
                set(state.get("gasha_dirty_slots") or ()),
            )

        def _on_linux_blizzard_unknown_resolved(pool_sig: tuple, resolved_by_idx: dict, meta: dict) -> None:
            with gacha_chain_ocr_lock:
                pending_blizzard_gacha_ocr_results.append((pool_sig, dict(resolved_by_idx or {}), dict(meta or {})))

        def _on_linux_blizzard_unknown_finished(pool_sig: tuple, meta: dict) -> None:
            with gacha_chain_ocr_lock:
                pending_blizzard_gacha_ocr_finished.append((pool_sig, dict(meta or {})))

        def _is_linux_blizzard_unknown_pending(pool_sig: tuple) -> bool:
            return (
                not bool(state.get("gasha_pool_stale"))
                and not bool(state.get("gasha_spell_popup_open"))
                and compute_active_hud_view_mode(state) == "weekend_gashapon"
                and build_blizzard_gacha_pool_sig(state) == pool_sig
                and bool(get_blizzard_unknown_gacha_slots(state))
            )

        def _get_linux_blizzard_parse_ctx(_pool_sig: tuple):
            unk_s = get_blizzard_unknown_gacha_slots(state)
            return (
                [dict(x) for x in (state.get("gashapon_list") or ()) if isinstance(x, dict)],
                {int(u["idx"]) for u in unk_s},
            )

        gacha_chain_auto_capture = GachaChainAutoCaptureController(
            on_resolved=_on_linux_gacha_chain_ocr_resolved,
            is_event_still_pending=_is_linux_gacha_chain_event_pending,
            get_parse_context=_get_linux_gacha_parse_ctx,
            on_blizzard_unknown_resolved=_on_linux_blizzard_unknown_resolved,
            on_blizzard_unknown_finished=_on_linux_blizzard_unknown_finished,
            is_blizzard_pool_still_pending=_is_linux_blizzard_unknown_pending,
            get_blizzard_parse_context=_get_linux_blizzard_parse_ctx,
        )
    except Exception:
        gacha_chain_auto_capture = None
        apply_visual_gacha_pool_to_state = None  # type: ignore
        apply_visual_blizzard_unknown_gacha_to_state = None  # type: ignore
        build_blizzard_gacha_pool_sig = None  # type: ignore
        get_blizzard_unknown_gacha_slots = None  # type: ignore

    store_detail_auto_capture = None
    store_detail_ocr_lock = threading.Lock()
    pending_store_ocr_results: list[tuple[tuple, int, dict, dict]] = []
    pending_store_ocr_finished: list[tuple[tuple, dict]] = []
    store_ocr_diag_log_ts: dict[str, float] = {}
    blz_gasha_diag_log_ts: dict[str, float] = {}
    apply_visual_store_detail_to_state = None  # type: ignore
    compute_store_shelf_signature = None  # type: ignore
    collect_unknown_buyable_store_items = None  # type: ignore
    try:
        import store_visual_parser as _svp_mod

        StoreDetailAutoCaptureController = _svp_mod.StoreDetailAutoCaptureController
        _apply_store_detail_to_state = _svp_mod.apply_visual_store_detail_to_state
        _collect_unk_store_items = _svp_mod.collect_unknown_buyable_store_items
        _compute_store_shelf_sig = _svp_mod.compute_store_shelf_signature

        apply_visual_store_detail_to_state = _apply_store_detail_to_state
        compute_store_shelf_signature = _compute_store_shelf_sig
        collect_unknown_buyable_store_items = _collect_unk_store_items

        if hasattr(_svp_mod, "load_local_store_ocr_cache"):
            try:
                _cached_store_ocr = _svp_mod.load_local_store_ocr_cache()
                if isinstance(_cached_store_ocr, dict) and _cached_store_ocr:
                    _st_lmap = state.setdefault("blizzard_store_learned_map", {})
                    _seeded_n = 0
                    for _k_c, _v_c in _cached_store_ocr.items():
                        if _k_c not in _st_lmap and isinstance(_v_c, dict):
                            _st_lmap[_k_c] = dict(_v_c)
                            _seeded_n += 1
                    if _seeded_n > 0:
                        print(f"📦 已加载本机商店 OCR 缓存 {_seeded_n} 条（静态表与公共词典优先）")
            except Exception:
                pass

        def _is_linux_store_ocr_enabled() -> bool:
            cfg_now = getattr(hud, "hud_config", None) if hud is not None else None
            if isinstance(cfg_now, dict):
                return bool(cfg_now.get("store_visual_ocr_enabled", True))
            return True

        def _is_linux_store_detail_pending(shelf_sig: tuple) -> bool:
            if not _is_linux_store_ocr_enabled():
                return False
            if compute_active_hud_view_mode(state) != "store":
                return False
            if _compute_store_shelf_sig(state) != shelf_sig:
                return False
            unks, _ = _collect_unk_store_items(state.get("store_items") or [], state)
            return bool(unks)

        def _get_linux_store_parse_ctx(shelf_sig: tuple):
            if _compute_store_shelf_sig(state) != shelf_sig:
                return None
            return (
                [dict(x) for x in (state.get("store_items") or ()) if isinstance(x, dict)],
                {
                    "chapter_cfg_id": state.get("chapter_cfg_id"),
                    "round": state.get("round"),
                    "main_char_id": state.get("main_char_id"),
                    "char_id": state.get("char_id"),
                    "teammate_char_ids": list(state.get("teammate_char_ids") or ()),
                    "store_ppa": dict(state.get("store_ppa") or {}),
                    "blizzard_store_learned_map": dict(state.get("blizzard_store_learned_map") or {}),
                },
            )

        def _on_linux_store_detail_resolved(shelf_sig: tuple, iid: int, learned_entry: dict, meta: dict) -> None:
            with store_detail_ocr_lock:
                pending_store_ocr_results.append((shelf_sig, int(iid), dict(learned_entry or {}), dict(meta or {})))

        def _on_linux_store_detail_finished(shelf_sig: tuple, meta: dict) -> None:
            with store_detail_ocr_lock:
                pending_store_ocr_finished.append((shelf_sig, dict(meta or {})))

        store_detail_auto_capture = StoreDetailAutoCaptureController(
            is_still_pending=_is_linux_store_detail_pending,
            get_parse_context=_get_linux_store_parse_ctx,
            on_resolved=_on_linux_store_detail_resolved,
            on_finished=_on_linux_store_detail_finished,
            is_enabled_fn=_is_linux_store_ocr_enabled,
        )
    except Exception:
        store_detail_auto_capture = None
        apply_visual_store_detail_to_state = None  # type: ignore
        compute_store_shelf_signature = None  # type: ignore
        collect_unknown_buyable_store_items = None  # type: ignore

    def _sync_linux_store_auto_capture() -> None:
        if store_detail_auto_capture is None or collect_unknown_buyable_store_items is None or compute_store_shelf_signature is None:
            return
        if compute_active_hud_view_mode(state) == "store":
            unks, _ = collect_unknown_buyable_store_items(state.get("store_items") or [], state)
            if unks:
                store_detail_auto_capture.schedule_if_needed(compute_store_shelf_signature(state))
                return
        store_detail_auto_capture.cancel_pending()

    def _sync_linux_gacha_auto_capture(post_spell: bool = False) -> None:
        if gacha_chain_auto_capture is None:
            return
        cur_m_g = compute_active_hud_view_mode(state)
        if state.get("gasha_spell_popup_open"):
            state["_blizzard_gasha_ocr_pending"] = False
            gacha_chain_auto_capture.cancel_pending()
            return
        if (
            cur_m_g == "weekend_gashapon"
            and state.get("gasha_is_continue")
            and state.get("gasha_pool_stale")
            and int(state.get("gasha_chain_event_seq", 0) or 0) > 0
        ):
            state["_blizzard_gasha_ocr_pending"] = False
            gacha_chain_auto_capture.trigger_for_event(
                int(state.get("gasha_chain_event_seq", 0) or 0),
                delay_sec=0.45 if post_spell else None,
            )
            return
        if (
            cur_m_g == "weekend_gashapon"
            and not state.get("gasha_pool_stale")
            and get_blizzard_unknown_gacha_slots is not None
            and build_blizzard_gacha_pool_sig is not None
        ):
            unk_slots = get_blizzard_unknown_gacha_slots(state)
            if unk_slots:
                p_sig = build_blizzard_gacha_pool_sig(state)
                gacha_chain_auto_capture.trigger_for_blizzard_unknown(p_sig)
                in_fl = gacha_chain_auto_capture.is_blizzard_pool_in_flight(p_sig)
                if bool(state.get("_blizzard_gasha_ocr_pending")) != in_fl:
                    state["_blizzard_gasha_ocr_pending"] = in_fl
                    if hud and hasattr(hud, "refresh_scene_overlay"):
                        hud.refresh_scene_overlay(state)
                return
        prev_pend = bool(state.get("_blizzard_gasha_ocr_pending"))
        state["_blizzard_gasha_ocr_pending"] = False
        gacha_chain_auto_capture.cancel_pending()
        if prev_pend and hud and hasattr(hud, "refresh_scene_overlay"):
            hud.refresh_scene_overlay(state)

    # 剧情事件选项白底胶囊按需 OCR 控制器（球星卡升级数值动态真值 + 任意未知/反序事件自动识别）
    story_ocr_lock = threading.Lock()
    pending_story_ocr_result: list[tuple[str, int, dict]] = []
    story_choice_auto_capture = None
    try:
        from story_visual_parser import (
            StoryChoiceAutoCaptureController,
            StoryEventLearner,
            apply_visual_story_choice_to_state,
            should_trigger_story_visual_ocr,
        )

        def _is_linux_story_choice_pending(ev_id_s: str, expected_seq: int) -> bool:
            cur_st = state.get("cur_story")
            return bool(
                state.get("in_story_choice")
                and cur_st
                and str(cur_st[0]) == str(ev_id_s)
                and int(state.get("story_choice_seq", 0) or 0) == int(expected_seq)
            )

        def _on_linux_story_ocr_resolved(ev_id_s: str, ev_seq: int, parsed: dict) -> None:
            with story_ocr_lock:
                pending_story_ocr_result.clear()
                pending_story_ocr_result.append((str(ev_id_s), int(ev_seq), dict(parsed)))

        story_choice_auto_capture = StoryChoiceAutoCaptureController(
            on_resolved=_on_linux_story_ocr_resolved,
            is_event_still_pending=_is_linux_story_choice_pending,
        )
    except Exception:
        story_choice_auto_capture = None
        StoryEventLearner = None  # type: ignore
        apply_visual_story_choice_to_state = None  # type: ignore
        should_trigger_story_visual_ocr = None  # type: ignore

    def _sync_linux_story_auto_capture() -> None:
        if story_choice_auto_capture is None or should_trigger_story_visual_ocr is None:
            return
        if state.get("in_story_choice") and state.get("cur_story"):
            sid, sname = state["cur_story"]
            shared_kind = classify_shared_story_event(str(sid), str(sname), state=state)
            if should_trigger_story_visual_ocr(str(sid), str(sname), state, event_db, shared_kind=shared_kind):
                story_choice_auto_capture.trigger_for_story(str(sid), int(state.get("story_choice_seq", 0) or 0))
                return
        story_choice_auto_capture.cancel_pending()

    # 开局编队「选择队友」前景主练角色按需单次核验控制器（修复切回已缓存角色时日志静默导致的配装卡错人）
    formation_char_ocr_lock = threading.Lock()
    pending_formation_char_result: list[tuple[int, int, dict]] = []
    formation_main_char_auto_capture = None
    try:
        from formation_visual_parser import (
            FormationMainCharAutoCaptureController,
            apply_visual_pre_edu_char_to_state,
            is_teammate_panel_top_active,
        )

        def _is_linux_formation_teammate_pending(expected_seq: int) -> bool:
            return bool(
                is_teammate_panel_top_active(state)
                and int(state.get("pre_edu_teammate_seq", 0) or 0) == int(expected_seq)
            )

        def _on_linux_formation_char_resolved(tm_seq: int, cid_v: int, parsed: dict) -> None:
            with formation_char_ocr_lock:
                pending_formation_char_result.clear()
                pending_formation_char_result.append((int(tm_seq), int(cid_v), dict(parsed or {})))

        formation_main_char_auto_capture = FormationMainCharAutoCaptureController(
            on_resolved=_on_linux_formation_char_resolved,
            is_still_pending=_is_linux_formation_teammate_pending,
        )
    except Exception:
        formation_main_char_auto_capture = None
        apply_visual_pre_edu_char_to_state = None  # type: ignore
        is_teammate_panel_top_active = None  # type: ignore

    def _sync_linux_formation_char_auto_capture() -> None:
        if formation_main_char_auto_capture is None or is_teammate_panel_top_active is None:
            return
        tm_seq = int(state.get("pre_edu_teammate_seq", 0) or 0)
        if tm_seq > 0 and is_teammate_panel_top_active(state):
            formation_main_char_auto_capture.trigger_for_teammate_panel(tm_seq)
            return
        formation_main_char_auto_capture.cancel_pending()

    def trigger_skill_choice_advice(force: bool = False):
        nonlocal last_rendered_skill_sig
        sk_list = state.get("cur_skill_choices") or []
        if not sk_list:
            return
        invalidate_http_scorer()
        cur_skill_mode = _normalize_skill_mode(hud_cfg.get("skill_mode"))
        sig = (cur_skill_mode, tuple(int(c.get("skill_id", 0)) for c in sk_list))
        if not force and sig == last_rendered_skill_sig:
            if hud and hasattr(hud, "refresh_scene_overlay"):
                hud.refresh_scene_overlay(state)
            return
        last_rendered_skill_sig = sig
        cid = int(state.get("main_char_id") or 0)
        evals = evaluate_skill_choices(
            cid,
            sk_list,
            learned_skills=state.get("learned_skills", set()),
            note_pool=note_pool,
            skill_mode=cur_skill_mode,
        )
        roles = sorted(get_char_role_tags(cid) - {"通用"})
        role_lbl = "/".join(roles) if roles else "通用"
        mode_lbl = "⚔️实战优先" if cur_skill_mode == "combat" else "🏆评分优先"
        print("\n" + "-" * 78)
        print(f"🎯 【育成技能三选一参谋 · {mode_lbl} · 球员职责[{role_lbl}]】")
        for it in evals:
            print(
                f"  槽位#{it['slot_idx']+1} {it['badge_text']} 👉 【{it['skill_name']}】(ID:{it['skill_id']}, 评分:{it['score']}) — {it['reason']}"
            )
        print("-" * 78)
        if hud and hasattr(hud, "render_skill_choice"):
            hud.render_skill_choice(state, evals)

        if has_experimental_skill_learner() and has_unknown_skills(sk_list):
            disp, wid = query_game_window_display_and_xid()
            if wid:
                def _on_skill_learned(_learned_map):
                    def _ui_refresh():
                        cur_sk = state.get("cur_skill_choices") or []
                        if not cur_sk:
                            return False
                        new_evals = evaluate_skill_choices(
                            int(state.get("main_char_id") or 0),
                            cur_sk,
                            learned_skills=state.get("learned_skills", set()),
                            note_pool=note_pool,
                            skill_mode=_normalize_skill_mode(hud_cfg.get("skill_mode")),
                        )
                        print("🧪 [实验隔离·本地OCR] 新技能已写入暂存库 data/learned_skills_staging.json，热刷新三选一角标：")
                        for sid_k, info_v in sorted((_learned_map or {}).items()):
                            print(
                                f"  + #{sid_k} 【{info_v.get('name', '?')}】"
                                f"({info_v.get('rarity', '?')}/{info_v.get('detail_level', 'short')}) "
                                f"roles={info_v.get('preferred_roles', [])} desc={info_v.get('desc', '')}"
                            )
                        for nit in new_evals:
                            print(
                                f"  槽位#{nit['slot_idx']+1} {nit['badge_text']} 👉 【{nit['skill_name']}】 — {nit['reason']}"
                            )
                        if hud and hasattr(hud, "render_skill_choice"):
                            hud.render_skill_choice(state, new_evals)
                        return False

                    if hud and hasattr(hud, "GLib"):
                        hud.GLib.idle_add(_ui_refresh)
                    else:
                        _ui_refresh()

                learn_unknown_skills_from_window_async(wid, sk_list, on_learned_cb=_on_skill_learned, display=disp or None)

    def trigger_hud_auto_scan():
        nonlocal auto_scan_running, note_pool, note_pool_mtime
        if auto_scan_running:
            return
        auto_scan_running = True

        req_cid = cur_pre_edu_cid

        def _bg():
            nonlocal auto_scan_running, note_pool, note_pool_mtime
            try:
                note_pool = sync_note_and_actor_pool(note_chars, note_entries_cat)
                pool_f = _resolve_active_note_pool_file()
                if os.path.exists(pool_f):
                    note_pool_mtime = os.path.getmtime(pool_f)
                if req_cid and hud and compute_active_hud_view_mode(state) == "initactor" and state.get("pre_edu_char_id") == req_cid:
                    adv_n = recommend_notes_for_character(
                        req_cid,
                        note_chars,
                        note_rules,
                        note_rel_scores,
                        note_pool,
                        plan_mode=hud_cfg.get("skill_mode", "score"),
                        borrow_quota=_load_cur_borrow_quota(),
                        **_build_pre_edu_note_sd_kwargs(req_cid),
                    )

                    def _apply_if_still_current():
                        if (
                            adv_n
                            and cur_pre_edu_cid == req_cid
                            and state.get("pre_edu_char_id") == req_cid
                            and compute_active_hud_view_mode(state) == "initactor"
                        ):
                            hud.render_note_selection(adv_n, "✅日志已同步", "纯只读模式：已从游戏日志刷新笔记池")
                        return False

                    hud.GLib.idle_add(_apply_if_still_current)
            finally:
                auto_scan_running = False

        threading.Thread(target=_bg, daemon=True).start()

    last_train_cmds = last_init_cmds
    http_scorer = http_scorer_client.AsyncHttpScorerClient()
    atexit.register(http_scorer.close)
    last_official_weekday_ctx: Optional[dict] = None

    def invalidate_http_scorer(*, new_run: bool = False, reset_status: bool = False) -> None:
        nonlocal last_official_weekday_ctx
        last_official_weekday_ctx = None
        http_scorer.invalidate(new_run=new_run, reset_status=reset_status)

    def submit_weekday_http_if_enabled(
        st_obj: dict,
        cmds_6: list,
        scored_official: list,
        shop_tip_s: str,
        *,
        is_wd_out: bool = False,
    ) -> None:
        nonlocal last_official_weekday_ctx
        if (
            is_wd_out
            or int(st_obj.get("round_type", 1) or 1) != 1
            or not http_scorer_client.is_http_scorer_strategy(strategy, "weekday")
        ):
            invalidate_http_scorer()
            return
        req_id_sub = http_scorer.submit_weekday(st_obj, cmds_6, strategy, is_weekday_outing=False)
        if req_id_sub is not None:
            last_official_weekday_ctx = {
                "state": st_obj,
                "scored": scored_official,
                "shop_tip": shop_tip_s,
                "req_id": req_id_sub,
                "exp_round": st_obj.get("exp_round"),
                "round": st_obj.get("round"),
            }

    def render_weekday_turn_with_http_cache(
        st_obj: dict,
        cmds_6: list,
        scored_official: list,
        shop_tip_s: str,
        *,
        weekday_outing_wk=None,
    ) -> None:
        is_wd_out = bool(weekday_outing_wk)
        if (
            not is_wd_out
            and int(st_obj.get("round_type", 1) or 1) == 1
            and http_scorer_client.is_http_scorer_strategy(strategy, "weekday")
        ):
            cached_resp = http_scorer.current_display_response(st_obj, cmds_6, strategy)
            if cached_resp is not None:
                decorated = http_scorer_client.apply_external_scores(scored_official, cached_resp)
                if decorated and decorated[0].get("external_score") is not None:
                    if hud:
                        hud.render_turn(st_obj, decorated, shop_tip_s)
                    return
        if hud:
            hud.render_turn(st_obj, scored_official, shop_tip_s, weekday_outing_wk=weekday_outing_wk)
        submit_weekday_http_if_enabled(
            st_obj,
            cmds_6,
            scored_official,
            shop_tip_s,
            is_wd_out=is_wd_out,
        )

    _HUD_SLOW_FRAME_MS = 150.0

    def _log_slow_ev_frame(fn_label: str, st_obj: dict, elapsed_ms: float) -> None:
        er = int((st_obj or {}).get("exp_round") or (st_obj or {}).get("round") or 0)
        gold = int((st_obj or {}).get("gold", 0) or 0)
        shelf_cnt = len((st_obj or {}).get("store_items") or [])
        print(
            f"🐢 [HUD慢帧] {fn_label} R{er} 金{gold} 货架{shelf_cnt}件 耗时{elapsed_ms:.1f}ms"
        )

    def _timed_score_training_turn(st_obj: dict, cmds_obj: list, strat_obj: dict):
        t0_ev = time.perf_counter()
        res_ev = score_training_turn(st_obj, cmds_obj, strat_obj)
        el_ms = (time.perf_counter() - t0_ev) * 1000.0
        if el_ms > _HUD_SLOW_FRAME_MS:
            _log_slow_ev_frame("score_training_turn", st_obj, el_ms)
        return res_ev

    def _timed_evaluate_weekend_and_shop(st_obj: dict, strat_obj: dict, **kwargs):
        t0_ev = time.perf_counter()
        res_ev = evaluate_weekend_and_shop(st_obj, strat_obj, **kwargs)
        el_ms = (time.perf_counter() - t0_ev) * 1000.0
        if el_ms > _HUD_SLOW_FRAME_MS:
            _log_slow_ev_frame("evaluate_weekend_and_shop", st_obj, el_ms)
        return res_ev

    def recompute_current_scene_for_config(new_cfg: dict):
        nonlocal hud_cfg, hud_cfg_mtime, strategy, strategy_name
        hud_cfg = new_cfg
        _sync_experimental_skill_ocr_learner(hud_cfg)
        want_strat = normalize_strategy_name(hud_cfg.get("strategy_name"))
        if want_strat != strategy_name:
            try:
                strategy = load_strategy(want_strat)
                strategy_name = want_strat
                if hud:
                    hud.strategy = strategy
                invalidate_http_scorer(reset_status=True)
            except Exception as strat_err:
                print(f"⚠️ [流派热切换失败] {want_strat}: {strat_err}")
        if os.path.exists(get_effective_hud_config_file()):
            try:
                hud_cfg_mtime = os.path.getmtime(get_effective_hud_config_file())
            except Exception:
                pass
        if hud:
            hud.hud_config = hud_cfg
            if hasattr(hud, "_on_hud_config_applied"):
                hud._on_hud_config_applied(hud_cfg)
        try:
            cur_mode = compute_active_hud_view_mode(state)
            if cur_mode == "initactor" and state.get("pre_edu_char_id"):
                pre_cid_cfg = int(state["pre_edu_char_id"])
                adv_cfg = recommend_notes_for_character(
                    pre_cid_cfg,
                    note_chars,
                    note_rules,
                    note_rel_scores,
                    note_pool,
                    plan_mode=hud_cfg.get("skill_mode", "score"),
                    borrow_quota=_load_cur_borrow_quota(),
                    **_build_pre_edu_note_sd_kwargs(pre_cid_cfg),
                )
                if hud and adv_cfg:
                    hud.render_note_selection(adv_cfg, "", "")
                return
            if cur_mode == "skill_choice" and state.get("cur_skill_choices"):
                invalidate_http_scorer()
                trigger_skill_choice_advice(force=True)
                return
            if cur_mode == "story_choice" and state.get("cur_story") and state["cur_story"][0]:
                invalidate_http_scorer()
                ev_id_c, ev_name_c = state["cur_story"]
                adv_c = evaluate_story_event(ev_id_c, ev_name_c, state, strategy, event_db)
                if hud:
                    hud.render_story_choice(state, adv_c)
                return
            if state.get("round_type") == 2 and (state.get("gashapon_list") or state.get("minigame_list") or state.get("weekend_train_cmds")):
                invalidate_http_scorer()
                wk_c = _timed_evaluate_weekend_and_shop(state, strategy)
                if hud:
                    hud.render_weekend_advice(state, wk_c)
                return
            if state.get("round_type", 1) == 1 and is_in_weekday_special_gasha(state):
                invalidate_http_scorer()
                wk_c = _timed_evaluate_weekend_and_shop(state, strategy)
                if hud:
                    hud.render_weekend_advice(state, wk_c)
                return
            if state.get("round_type", 1) == 1 and has_weekday_outing(state):
                invalidate_http_scorer()
                scored_c = (
                    _timed_score_training_turn(state, last_train_cmds, strategy)
                    if (last_train_cmds and len(last_train_cmds) == 6)
                    else None
                )
                wk_c = _timed_evaluate_weekend_and_shop(state, strategy, weekday_train_scored=scored_c)
                if hud:
                    if scored_c and hasattr(hud, "_last_turn_scored"):
                        hud._last_turn_scored = scored_c
                    if cur_mode in ("weekend_map", "weekend_gashapon", "weekend_minigame", "weekend_park", "weekend_restaurant", "blizzard_material_select") or wk_c.get("is_gasha_continue") or not scored_c:
                        hud.render_weekend_advice(state, wk_c)
                    else:
                        shop_tip_c = format_weekday_shop_tip(
                            state, best_ev=scored_c[0]["score"], strategy=strategy, scored_cmds=scored_c
                        )
                        hud.render_turn(state, scored_c, shop_tip_c, weekday_outing_wk=wk_c)
                return
            if state.get("round_type", 1) == 1 and last_train_cmds and len(last_train_cmds) == 6:
                scored_c = _timed_score_training_turn(state, last_train_cmds, strategy)
                shop_tip_c = format_weekday_shop_tip(
                    state, best_ev=scored_c[0]["score"], strategy=strategy, scored_cmds=scored_c
                )
                render_weekday_turn_with_http_cache(state, last_train_cmds, scored_c, shop_tip_c)
                return
        except Exception as rec_err:
            print(f"⚠️ [热切换重算异常] {rec_err}")
        if hud and hasattr(hud, "set_hud_config"):
            hud.set_hud_config(hud_cfg, state=state)

    def _on_pregame_pos_change(cid: int, *, reset: bool = False) -> None:
        nonlocal target_pos_mtime
        try:
            cobj_p = note_chars.get(int(cid), {}) if isinstance(note_chars, dict) else {}
            native_p = normalize_pos_code(cobj_p.get("best_pos") or "")
            if reset:
                new_p = set_char_pregame_target_pos(int(cid), "", native_p)
            else:
                new_p = cycle_char_pregame_target_pos(int(cid), native_p, step=1)
            tp_f = get_pregame_target_pos_file()
            if os.path.exists(tp_f):
                target_pos_mtime = os.path.getmtime(tp_f)
            adv_p = recommend_notes_for_character(
                int(cid),
                note_chars,
                note_rules,
                note_rel_scores,
                note_pool,
                plan_mode=hud_cfg.get("skill_mode", "score"),
                borrow_quota=_load_cur_borrow_quota(),
                **_build_pre_edu_note_sd_kwargs(int(cid)),
            )
            if hud and adv_p and compute_active_hud_view_mode(state) == "initactor":
                badge_p = f"转练 {new_p}" if new_p else "已回原生位"
                hud.render_note_selection(adv_p, badge_p, "")
        except Exception as pos_err:
            print(f"⚠️ [星奈军师] 选人转位切换异常: {pos_err}")

    if hud:
        hud.on_auto_scan_cb = trigger_hud_auto_scan
        hud.on_pregame_pos_cycle_cb = lambda cid: _on_pregame_pos_change(cid, reset=False)
        hud.on_pregame_pos_reset_cb = lambda cid: _on_pregame_pos_change(cid, reset=True)

    # 预先填充当前回合的底层训练/周末缓存（即使此刻叠加打开了商店或选技能弹窗，关弹窗瞬间也有完整数据可回显）
    try:
        if state.get("round_type") == 2 and last_wk_pos >= 0:
            wk_init = _timed_evaluate_weekend_and_shop(state, strategy)
            if hud and hasattr(hud, "_last_wk_adv"):
                hud._last_wk_adv = wk_init
        elif last_init_cmds and last_cmds_pos > last_train_req_pos:
            scored_init = _timed_score_training_turn(state, last_init_cmds, strategy)
            if hud and hasattr(hud, "_last_turn_scored"):
                hud._last_turn_scored = scored_init

        init_mode = compute_active_hud_view_mode(state)
        if startup_in_pre_edu and init_mode == "initactor" and startup_pre_edu_cid and state.get("pre_edu_char_id"):
            pre_cid = int(startup_pre_edu_cid)
            cur_pre_edu_cid = pre_cid
            adv_note = recommend_notes_for_character(
                pre_cid,
                note_chars,
                note_rules,
                note_rel_scores,
                note_pool,
                plan_mode=hud_cfg.get("skill_mode", "score"),
                borrow_quota=_load_cur_borrow_quota(),
                **_build_pre_edu_note_sd_kwargs(pre_cid),
            )
            print("\n" + format_character_note_advice_terminal(adv_note))
            if hud:
                hud.render_note_selection(adv_note, "", "")
        elif init_mode == "skill_choice" and state.get("cur_skill_choices"):
            trigger_skill_choice_advice(force=True)
        elif init_mode == "story_choice" or (last_choice_pos > max(last_branch_req_pos, last_cmds_pos, last_wk_pos) and state.get("in_story_choice")):
            ev_id, ev_name = state["cur_story"]
            adv = evaluate_story_event(ev_id, ev_name, state, strategy, event_db)
            print(f"\n📖 【事件选项决策：《{ev_name}》(ID:{ev_id})】当前精力: {state['ps']}/130")
            for ol in adv["opt_lines"]:
                print(f"  {ol}")
            print(f"  {adv['recommendation']}\n")
            if hud:
                hud.render_story_choice(state, adv)
        elif state.get("round_type") == 2 and last_wk_pos >= 0:
            wk_adv = _timed_evaluate_weekend_and_shop(state, strategy)
            print_weekend_advice(state, wk_adv)
            if hud:
                hud.render_weekend_advice(state, wk_adv)
        elif state.get("round_type", 1) == 1 and is_in_weekday_special_gasha(state):
            wk_adv = _timed_evaluate_weekend_and_shop(state, strategy)
            print_weekend_advice(state, wk_adv, title_prefix="🎁 【经理特惠扭蛋三选一】")
            if hud:
                hud.render_weekend_advice(state, wk_adv)
        elif last_init_cmds and last_cmds_pos > last_train_req_pos:
            scored = _timed_score_training_turn(state, last_init_cmds, strategy)
            shop_tip = format_weekday_shop_tip(state, best_ev=scored[0]["score"], strategy=strategy, scored_cmds=scored)
            wk_init_wd = (
                _timed_evaluate_weekend_and_shop(state, strategy, weekday_train_scored=scored)
                if has_weekday_outing(state)
                else None
            )
            if hud:
                if wk_init_wd and (
                    init_mode in ("weekend_map", "weekend_gashapon", "weekend_minigame", "weekend_park", "weekend_restaurant", "blizzard_material_select")
                    or wk_init_wd.get("is_gasha_continue")
                ):
                    if hasattr(hud, "_last_turn_scored"):
                        hud._last_turn_scored = scored
                    hud.render_weekend_advice(state, wk_init_wd)
                else:
                    render_weekday_turn_with_http_cache(
                        state, last_init_cmds, scored, shop_tip, weekday_outing_wk=wk_init_wd
                    )
        elif hud and hasattr(hud, "refresh_scene_overlay"):
            hud.refresh_scene_overlay(state)
    except Exception as init_err:
        print(f"⚠️ [星奈军师] 启动初始面板恢复异常（已忽略并继续监听）: {init_err}")

    buf = ""
    story_event_learner = StoryEventLearner() if StoryEventLearner is not None else None

    def finalize_event_learn():
        if story_event_learner is not None:
            story_event_learner.finalize(
                state,
                event_db,
                classify_fn=classify_shared_story_event,
                save_fn=save_event_db,
            )

    last_cfg_check_ts = 0.0
    last_dir_scan_ts = 0.0
    last_dir_mtime = -1.0
    last_pool_check_ts = 0.0

    def poll_log():
        nonlocal f, latest_log, buf, partial_line
        nonlocal cur_pre_edu_cid, note_pool, note_pool_mtime, daily_status_mtime, target_pos_mtime, last_rendered_skill_sig
        nonlocal hud_cfg, hud_cfg_mtime, last_train_cmds
        nonlocal last_cfg_check_ts, last_dir_scan_ts, last_dir_mtime, last_pool_check_ts
        nonlocal active_profile_rev, active_profile_id, role_tracker
        if hud and getattr(hud, "_closing", False):
            http_scorer.close()
            return False
        try:
            if http_scorer_client.is_http_scorer_strategy(strategy, "weekday"):
                ext_resp = http_scorer.poll_result()
                if ext_resp is not None and last_official_weekday_ctx is not None:
                    cur_mode_ext = compute_active_hud_view_mode(state)
                    if (
                        ext_resp.get("request_id") == last_official_weekday_ctx.get("req_id")
                        and cur_mode_ext in ("ycjm01", "ycjm02", "store")
                        and int(state.get("round_type", 1) or 1) == 1
                        and (state.get("exp_round"), state.get("round"))
                        == (last_official_weekday_ctx.get("exp_round"), last_official_weekday_ctx.get("round"))
                        and last_train_cmds
                        and len(last_train_cmds) == 6
                        and not has_weekday_outing(state)
                        and not is_in_weekday_special_gasha(state)
                    ):
                        if http_scorer.current_display_response(state, last_train_cmds, strategy) is not None:
                            ext_scored = http_scorer_client.apply_external_scores(
                                last_official_weekday_ctx["scored"], ext_resp
                            )
                            if hud and ext_scored and ext_scored[0].get("external_score") is not None:
                                if cur_mode_ext == "store":
                                    if hasattr(hud, "_last_turn_scored"):
                                        hud._last_turn_scored = ext_scored
                                else:
                                    hud.render_turn(
                                        state,
                                        ext_scored,
                                        last_official_weekday_ctx["shop_tip"],
                                    )
                    else:
                        invalidate_http_scorer()
            now_mono = time.monotonic()
            def _apply_profile_switch_reload(notice_payload: Optional[dict] = None) -> None:
                nonlocal active_profile_rev, active_profile_id, note_pool, note_pool_mtime, daily_status_mtime, target_pos_mtime, cur_pre_edu_cid
                cur_rev_p = _get_active_profile_revision_safe()
                cur_pid_p = profile_store.get_active_profile_id(base_dir=BASE_DIR)
                pid_changed = cur_pid_p != active_profile_id
                if cur_rev_p == active_profile_rev and not pid_changed and notice_payload is None:
                    return
                active_profile_rev = cur_rev_p
                active_profile_id = cur_pid_p
                info_p = profile_store.get_active_profile_info(base_dir=BASE_DIR)
                state["active_profile_info"] = dict(info_p)
                _pace_prior_cache["key"] = None
                _pace_prior_cache["profiles"] = {}
                state["player_pace_profiles"] = _load_live_account_pace_profiles()
                if not pid_changed and notice_payload is None:
                    # 仅 profiles.json 元数据更新（如完局 analyzer 首次绑定主号、刷新 last_seen_at 等），
                    # 激活账号槽位未切换，严禁误弹“已自动切换账号”气泡或中断当前局评分器缓存。
                    return
                note_pool = {}
                note_pool_mtime = 0.0
                note_pool = sync_note_and_actor_pool(note_chars, note_entries_cat)
                pf_now = _resolve_active_note_pool_file()
                note_pool_mtime = os.path.getmtime(pf_now) if os.path.exists(pf_now) else 0.0
                df_now = profile_store.get_daily_status_path(base_dir=BASE_DIR)
                daily_status_mtime = os.path.getmtime(df_now) if os.path.exists(df_now) else 0.0
                tpf_now = get_pregame_target_pos_file()
                target_pos_mtime = os.path.getmtime(tpf_now) if os.path.exists(tpf_now) else 0.0
                invalidate_http_scorer(new_run=True)
                notice_eff = notice_payload
                if notice_eff is None:
                    notice_eff = build_profile_switch_notice_payload(info_p, revision=cur_rev_p)
                if isinstance(notice_eff, dict):
                    state["profile_notice"] = dict(notice_eff)
                    print(f"\n👤 {notice_eff.get('hud_text') or notice_eff.get('text')}")
                    if hud and hasattr(hud, "set_remote_update_banner"):
                        hud.set_remote_update_banner(notice_eff)
                if cur_pre_edu_cid and compute_active_hud_view_mode(state) == "initactor":
                    adv_sw = recommend_notes_for_character(
                        cur_pre_edu_cid,
                        note_chars,
                        note_rules,
                        note_rel_scores,
                        note_pool,
                        plan_mode=hud_cfg.get("skill_mode", "score"),
                        borrow_quota=_load_cur_borrow_quota(),
                        **_build_pre_edu_note_sd_kwargs(cur_pre_edu_cid),
                    )
                    if hud and adv_sw:
                        hud.render_note_selection(adv_sw, "👤已切号", "")
                elif hud and hasattr(hud, "refresh_scene_overlay"):
                    hud.refresh_scene_overlay(state)

            if (now_mono - last_cfg_check_ts) >= 0.35:
                last_cfg_check_ts = now_mono
                _apply_profile_switch_reload()
                cur_cfg_mtime = os.path.getmtime(get_effective_hud_config_file()) if os.path.exists(get_effective_hud_config_file()) else 0.0
                if cur_cfg_mtime != hud_cfg_mtime:
                    hud_cfg_mtime = cur_cfg_mtime
                    hud_cfg = load_hud_config()
                    disabled_k = [k for k, *_ in HUD_RECOMMENDATION_SPECS if not is_hud_rec_enabled(hud_cfg, k)]
                    fc_now = _normalize_focus_dict(hud_cfg.get("focus"))
                    fc_desc = f"🎯{STAT_NAMES.get(fc_now['stat'], fc_now['stat'])}特化(×{fc_now['bonus']:.2f})" if fc_now["stat"] else "纯评分模式"
                    sk_mode_desc = "⚔️实战优先" if _normalize_skill_mode(hud_cfg.get("skill_mode")) == "combat" else "🏆评分优先"
                    style_desc = "🏷️贴身角标" if bool(hud_cfg.get("diegetic_mode", True)) else "🃏紧凑卡片"
                    strat_now_key = normalize_strategy_name(hud_cfg.get("strategy_name"))
                    strat_now_meta = get_strategy_meta(strat_now_key)
                    strat_desc = f"{'🧪' if strat_now_meta.get('experimental') else '🏀'}{strat_now_meta['short_label']}({strat_now_key})"
                    print(f"\n⚙️ [HUD配置热更新] 流派: {strat_desc} | 样式: {style_desc} | 模式: {fc_desc} | 选技: {sk_mode_desc} | 已关闭推荐: {', '.join(disabled_k) if disabled_k else '无（全部开启）'}")
                    recompute_current_scene_for_config(hud_cfg)

            try:
                cur_dir_mtime = os.stat(active_log_dir).st_mtime if active_log_dir else -1.0
            except OSError:
                cur_dir_mtime = -1.0
            if cur_dir_mtime != last_dir_mtime or (now_mono - last_dir_scan_ts) >= 1.5:
                last_dir_mtime = cur_dir_mtime
                last_dir_scan_ts = now_mono
                newest_log = _find_latest_log_in_dir(active_log_dir)
                if newest_log and newest_log != latest_log:
                    latest_log = newest_log
                    print(f"\n🔄 检测到新开启的游戏日志：{os.path.basename(latest_log)}，已自动切换监听！")
                    f.close()
                    f = open(latest_log, "rb")
                    buf = ""
                    partial_line = b""
                    skill_state_buf[0] = ""
                    last_train_cmds = []
                    if hasattr(role_tracker, "reset"):
                        role_tracker.reset()
                    else:
                        role_tracker = RoleIdentityTracker()
                    invalidate_http_scorer(new_run=True)

            ui_mode_dirty = False

            # 消费按需连抽 3 卡、剧情白底胶囊与编队主练核验回调（主线程安全回填，绝不阻塞抓屏或日志监听）
            formation_char_payload = None
            with formation_char_ocr_lock:
                if pending_formation_char_result:
                    formation_char_payload = pending_formation_char_result.pop()
            if formation_char_payload is not None and apply_visual_pre_edu_char_to_state is not None:
                tm_seq_f, cid_f, parsed_f = formation_char_payload
                if apply_visual_pre_edu_char_to_state(
                    state,
                    cid_f,
                    expected_teammate_seq=tm_seq_f,
                    parsed=parsed_f,
                ):
                    resolved_pre_cid = int(cid_f)
                    invalidate_http_scorer()
                    print(f"\n👁️ 【编队主练视觉校正】已同步为 {parsed_f.get('char_name', cid_f)} (ID:{resolved_pre_cid})")
                    if compute_active_hud_view_mode(state) == "initactor":
                        cur_pre_edu_cid = resolved_pre_cid
                        adv_note_f = recommend_notes_for_character(
                            cur_pre_edu_cid,
                            note_chars,
                            note_rules,
                            note_rel_scores,
                            note_pool,
                            plan_mode=hud_cfg.get("skill_mode", "score"),
                            borrow_quota=_load_cur_borrow_quota(),
                            **_build_pre_edu_note_sd_kwargs(cur_pre_edu_cid),
                        )
                        if adv_note_f:
                            print(format_character_note_advice_terminal(adv_note_f))
                            if hud:
                                hud.render_note_selection(adv_note_f, "", "")
                                ui_mode_dirty = False
                    else:
                        cur_pre_edu_cid = None
                    _trigger_bg_note_pool_sync_if_due(resolved_pre_cid)

            story_ocr_payload = None
            with story_ocr_lock:
                if pending_story_ocr_result:
                    story_ocr_payload = pending_story_ocr_result.pop()
            if story_ocr_payload is not None and apply_visual_story_choice_to_state is not None:
                ev_id_s, ev_seq_s, parsed_s = story_ocr_payload
                if apply_visual_story_choice_to_state(state, ev_id_s, ev_seq_s, parsed_s):
                    ev_cur = state.get("cur_story") or (ev_id_s, "")
                    adv_s = evaluate_story_event(str(ev_cur[0]), str(ev_cur[1]), state, strategy, event_db)
                    ms_s = float((parsed_s or {}).get("elapsed_ms", 0.0) or 0.0)
                    print("\n" + "-" * 78)
                    print(f"👁️ 【剧情白底胶囊实拍补全：《{ev_cur[1]}》(ID:{ev_cur[0]}) ({ms_s:.0f}ms)】当前精力: {state['ps']}/{get_ps_max(state)}")
                    for ol in adv_s["opt_lines"]:
                        print(f"  {ol}")
                    print(f"  {adv_s['recommendation']}")
                    print("-" * 78)
                    if hud:
                        hud.render_story_choice(state, adv_s)

            ocr_payload = None
            blz_ocr_payloads: list[tuple[tuple, dict, dict]] = []
            blz_ocr_finished: list[tuple[tuple, dict]] = []
            with gacha_chain_ocr_lock:
                if pending_gacha_ocr_result:
                    ocr_payload = pending_gacha_ocr_result.pop()
                if pending_blizzard_gacha_ocr_results:
                    blz_ocr_payloads = list(pending_blizzard_gacha_ocr_results)
                    pending_blizzard_gacha_ocr_results.clear()
                if pending_blizzard_gacha_ocr_finished:
                    blz_ocr_finished = list(pending_blizzard_gacha_ocr_finished)
                    pending_blizzard_gacha_ocr_finished.clear()
            if ocr_payload is not None and apply_visual_gacha_pool_to_state is not None:
                ev_seq_ocr, g_list_ocr, meta_ocr = ocr_payload
                if apply_visual_gacha_pool_to_state(state, g_list_ocr, expected_event_seq=ev_seq_ocr):
                    scored_for_ocr = (
                        _timed_score_training_turn(state, last_train_cmds, strategy)
                        if (state.get("round_type", 1) == 1 and last_train_cmds and len(last_train_cmds) == 6)
                        else None
                    )
                    wk_ocr = _timed_evaluate_weekend_and_shop(
                        state,
                        strategy,
                        weekday_train_scored=scored_for_ocr,
                    )
                    ms_ocr = float((meta_ocr or {}).get("elapsed_ms", 0.0) or 0.0)
                    ocr_mode = str((meta_ocr or {}).get("mode") or "full")
                    ocr_slots = list((meta_ocr or {}).get("ocr_slots") or [])
                    if ocr_mode == "incremental" and ocr_slots:
                        slot_desc = "/".join(f"#{s}" for s in ocr_slots)
                        mode_tag = f"增量识别槽{slot_desc}"
                    else:
                        mode_tag = "视觉识别补全"
                    title_ocr = f"👁️ 【扭蛋连抽第{wk_ocr.get('gasha_continue_step', 2)}颗 · {mode_tag} ({ms_ocr:.0f}ms)】"
                    print_weekend_advice(state, wk_ocr, title_prefix=title_ocr)
                    if hud:
                        if scored_for_ocr and hasattr(hud, "_last_turn_scored"):
                            hud._last_turn_scored = scored_for_ocr
                        hud.render_weekend_advice(state, wk_ocr)
            if blz_ocr_payloads and apply_visual_blizzard_unknown_gacha_to_state is not None:
                blz_any_applied = False
                blz_cards_emitted = 0
                last_blz_meta: dict = {}
                for p_sig_b, res_by_idx_b, meta_b in blz_ocr_payloads:
                    if isinstance(meta_b, dict) and isinstance(meta_b.get("card_observations_by_idx"), dict):
                        try:
                            import gacha_visual_parser as _gvp_card

                            blz_cards_emitted += _gvp_card.emit_visual_blizzard_gasha_card_observations(
                                state,
                                meta_b["card_observations_by_idx"],
                                expected_pool_sig=p_sig_b,
                            )
                        except Exception:
                            pass
                    if apply_visual_blizzard_unknown_gacha_to_state(state, res_by_idx_b, expected_pool_sig=p_sig_b):
                        blz_any_applied = True
                        last_blz_meta = meta_b or {}
                if (blz_any_applied or blz_cards_emitted > 0) and hud and hasattr(hud, "_consume_crowd_events"):
                    hud._consume_crowd_events(state)
                if blz_any_applied:
                    scored_for_blz = (
                        _timed_score_training_turn(state, last_train_cmds, strategy)
                        if (state.get("round_type", 1) == 1 and last_train_cmds and len(last_train_cmds) == 6)
                        else None
                    )
                    wk_blz_ocr = _timed_evaluate_weekend_and_shop(
                        state,
                        strategy,
                        weekday_train_scored=scored_for_blz,
                    )
                    ms_blz = float(last_blz_meta.get("elapsed_ms", 0.0) or 0.0)
                    slots_blz = list(last_blz_meta.get("ocr_slots") or [])
                    slot_s_b = "/".join(f"#{s}" for s in slots_blz) if slots_blz else ""
                    title_blz = f"👁️ 【雪原未收录扭蛋补全 {slot_s_b} ({ms_blz:.0f}ms)】"
                    print_weekend_advice(state, wk_blz_ocr, title_prefix=title_blz)
                    if hud:
                        if scored_for_blz and hasattr(hud, "_last_turn_scored"):
                            hud._last_turn_scored = scored_for_blz
                        hud.render_weekend_advice(state, wk_blz_ocr)
            if blz_ocr_finished:
                if bool(state.get("_blizzard_gasha_ocr_pending")):
                    state["_blizzard_gasha_ocr_pending"] = False
                    if hud and hasattr(hud, "refresh_scene_overlay"):
                        hud.refresh_scene_overlay(state)
                now_blz_log = time.monotonic()
                for _p_sig_fin, meta_fin in blz_ocr_finished:
                    m_fin = meta_fin if isinstance(meta_fin, dict) else {}
                    if isinstance(m_fin.get("card_observations_by_idx"), dict) and m_fin["card_observations_by_idx"]:
                        try:
                            import gacha_visual_parser as _gvp_card

                            if _gvp_card.emit_visual_blizzard_gasha_card_observations(
                                state,
                                m_fin["card_observations_by_idx"],
                                expected_pool_sig=_p_sig_fin,
                            ) > 0 and hud and hasattr(hud, "_consume_crowd_events"):
                                hud._consume_crowd_events(state)
                        except Exception:
                            pass
                    rsn_fin = str(m_fin.get("reason") or "")
                    if m_fin.get("all_resolved") or rsn_fin in ("", "no_target_slots", "cancelled"):
                        continue
                    c_reasons = list(m_fin.get("card_reasons") or [])
                    if not c_reasons:
                        for idx_c, card_c in enumerate(m_fin.get("cards") or [], 1):
                            if isinstance(card_c, dict):
                                c_reasons.append(f"#{card_c.get('idx', idx_c)}:{card_c.get('reason', '')}")
                        c_reasons = c_reasons[:3]
                    key_blz = f"{rsn_fin}|{'/'.join(c_reasons)}"
                    if now_blz_log - blz_gasha_diag_log_ts.get(key_blz, 0.0) >= 15.0:
                        blz_gasha_diag_log_ts[key_blz] = now_blz_log
                        ms_fin = float(m_fin.get("elapsed_ms", 0.0) or 0.0)
                        c_str = f" cards={','.join(c_reasons)}" if c_reasons else ""
                        print(f"[雪原扭蛋OCR未命中] reason={rsn_fin}{c_str} ({ms_fin:.0f}ms)")

            store_ocr_payloads: list[tuple[tuple, int, dict, dict]] = []
            store_ocr_finished: list[tuple[tuple, dict]] = []
            with store_detail_ocr_lock:
                if pending_store_ocr_results:
                    store_ocr_payloads = list(pending_store_ocr_results)
                    pending_store_ocr_results.clear()
                if pending_store_ocr_finished:
                    store_ocr_finished = list(pending_store_ocr_finished)
                    pending_store_ocr_finished.clear()
            if store_ocr_payloads and apply_visual_store_detail_to_state is not None:
                store_any_applied = False
                for s_sig_st, iid_st, l_entry_st, meta_st in store_ocr_payloads:
                    res_st = apply_visual_store_detail_to_state(
                        state,
                        l_entry_st,
                        expected_shelf_sig=s_sig_st,
                        persist_local_cache=True,
                    )
                    if res_st.get("applied"):
                        store_any_applied = True
                        m_st = meta_st if isinstance(meta_st, dict) else {}
                        ms_st = float(m_st.get("elapsed_ms", 0.0) or 0.0)
                        slot_mode_st = str(m_st.get("slot_mode") or "")
                        slot_tag_st = f"{m_st.get('slot_idx', '?')}({slot_mode_st})" if slot_mode_st else str(m_st.get("slot_idx", "?"))
                        print(
                            f"[商店OCR命中] id={iid_st} name={l_entry_st.get('name', '')} "
                            f"slot={slot_tag_st} price={m_st.get('unit_price')} "
                            f"crowd={'Y' if res_st.get('emitted_crowd') else 'N'} "
                            f"local={'Y' if res_st.get('persisted_local') else 'N'} "
                            f"approx={'Y' if l_entry_st.get('approx') else 'N'} ({ms_st:.0f}ms)"
                        )
                    else:
                        rsn_skip = str(res_st.get("reason") or "")
                        if rsn_skip and rsn_skip != "shelf_sig_changed":
                            now_st_skip = time.monotonic()
                            key_skip = f"skip|{iid_st}|{rsn_skip}"
                            if now_st_skip - store_ocr_diag_log_ts.get(key_skip, 0.0) >= 15.0:
                                store_ocr_diag_log_ts[key_skip] = now_st_skip
                                print(f"[商店OCR跳过回写] id={iid_st} reason={rsn_skip}")
                if store_any_applied:
                    scored_for_st = (
                        _timed_score_training_turn(state, last_train_cmds, strategy)
                        if (state.get("round_type", 1) == 1 and last_train_cmds and len(last_train_cmds) == 6)
                        else None
                    )
                    wk_st_ocr = _timed_evaluate_weekend_and_shop(
                        state,
                        strategy,
                        weekday_train_scored=scored_for_st,
                    )
                    if hud:
                        if hasattr(hud, "_consume_crowd_events"):
                            hud._consume_crowd_events(state)
                        if scored_for_st and hasattr(hud, "_last_turn_scored"):
                            hud._last_turn_scored = scored_for_st
                        hud.render_weekend_advice(state, wk_st_ocr)
            if store_ocr_finished:
                now_st_log = time.monotonic()
                for _s_sig_fin, meta_st_fin in store_ocr_finished:
                    m_st_f = meta_st_fin if isinstance(meta_st_fin, dict) else {}
                    rsn_st_f = str(m_st_f.get("reason") or "")
                    if m_st_f.get("ok") or rsn_st_f in ("", "all_unknowns_resolved", "no_unknown_items", "cancelled"):
                        continue
                    if now_st_log - store_ocr_diag_log_ts.get(rsn_st_f, 0.0) >= 15.0:
                        store_ocr_diag_log_ts[rsn_st_f] = now_st_log
                        ms_st_f = float(m_st_f.get("elapsed_ms", 0.0) or 0.0)
                        parts_st = [f"reason={rsn_st_f}"]
                        if m_st_f.get("title"):
                            parts_st.append(f"title={m_st_f.get('title')}")
                        if m_st_f.get("unit_price") is not None:
                            parts_st.append(f"unit_price={m_st_f.get('unit_price')}")
                        if m_st_f.get("slot_idx") is not None:
                            parts_st.append(f"slot={m_st_f.get('slot_idx')}")
                        print(f"[商店OCR未命中] {' '.join(parts_st)} ({ms_st_f:.0f}ms)")

            new_lines, partial_line = read_complete_log_lines(f, partial_line)
            pending_wk_eval = None
            pending_wd_eval = None
            deferred_terminal_prints: list = []

            def _snap_state_for_terminal_print(st_src: dict) -> dict:
                snap = dict(st_src)
                for _ck in ("props", "state_rounds", "train_counts"):
                    if isinstance(st_src.get(_ck), dict):
                        snap[_ck] = dict(st_src[_ck])
                for _ck in ("active_states",):
                    if isinstance(st_src.get(_ck), set):
                        snap[_ck] = set(st_src[_ck])
                for _ck in ("store_items", "team_buildings", "gashapon_list"):
                    if isinstance(st_src.get(_ck), list):
                        snap[_ck] = [dict(x) if isinstance(x, dict) else x for x in st_src[_ck]]
                return snap

            def _emit_weekday_terminal_print(
                st_snap: dict,
                scored_snap: list,
                shop_tip_pre: Optional[str],
                wk_wd_snap,
                is_shop_ref_snap: bool,
                strat_snap: dict,
            ) -> None:
                tip_txt = (
                    shop_tip_pre
                    if shop_tip_pre is not None
                    else format_weekday_shop_tip(
                        st_snap,
                        best_ev=scored_snap[0]["score"],
                        strategy=strat_snap,
                        scored_cmds=scored_snap,
                    )
                )
                _, w3_badge_p = get_whistle_step(st_snap)
                props_str_p = " ".join(
                    f"{STAT_NAMES[k]}:{v}" for k, v in sorted(st_snap["props"].items())
                )
                tag_prefix_p = "🛒 【商店购买后面板重算 · " if is_shop_ref_snap else "🏀 【"
                print("\n" + "=" * 84)
                print(
                    f"{tag_prefix_p}第 {st_snap['round']:02d} 训】体力:{st_snap['ps']} | 金币:{st_snap.get('gold', 0)} | 经理:{st_snap['mgr_energy']}/3格 已爆:{st_snap['mgr_explosive']}次 ({w3_badge_p})"
                )
                print(f"📊 当前六维：{props_str_p}")
                for rank_i_p, item_p in enumerate(scored_snap[:3], 1):
                    mark_p = "👑 首选" if rank_i_p == 1 else f"#{rank_i_p} 备选"
                    print(f"  {mark_p} 👉 【{item_p['name']}】 (EV: {item_p['score']}) — {item_p['reasons']}")
                if wk_wd_snap and wk_wd_snap.get("best_outing_opt"):
                    print(f"  🌴 野上额外出行对比 ▶ {wk_wd_snap.get('headline', '')}")
                if tip_txt:
                    print(f"  {tip_txt}")
                print("=" * 84)

            line_queue = list(new_lines)
            extra_drain_passes = 0
            line_cursor = 0
            while line_cursor < len(line_queue):
                line = line_queue[line_cursor]
                line_cursor += 1
                try:
                    ev_role = role_tracker.feed_line(line)
                    if ev_role:
                        rid_role = profile_store.normalize_role_id(ev_role.get("role_id"))
                        if rid_role:
                            rname_role = str(ev_role.get("role_name") or "").strip()
                            role_res = profile_store.record_seen_profile(
                                rid_role,
                                rname_role,
                                source="log",
                                base_dir=BASE_DIR,
                            )
                            info_role = profile_store.get_active_profile_info(base_dir=BASE_DIR)
                            state["active_profile_info"] = dict(info_role)
                            if isinstance(role_res, dict) and role_res.get("switched"):
                                notice_role = build_profile_switch_notice_payload(
                                    info_role,
                                    revision=role_res.get("revision"),
                                )
                                _apply_profile_switch_reload(notice_role)
                except Exception:
                    pass
                if "[EDU_MODEL] 更新育成数据" in line:
                    buf = line
                elif buf:
                    buf += line
                    if len(buf) > 250000:
                        buf = ""

                prev_gasha_chain_sig = (
                    bool(state.get("gasha_is_continue")),
                    int(state.get("gasha_select_cnt") or 0),
                    bool(state.get("gasha_pool_stale")),
                    bool(state.get("gasha_spell_popup_open")),
                    int(state.get("gasha_chain_event_seq") or 0),
                    int(state.get("gasha_refresh_cnt") or 0),
                    bool(state.get("gasha_refreshed_in_session")),
                )
                prev_gasha_render_sig = (
                    bool(state.get("gasha_is_continue")),
                    int(state.get("gasha_select_cnt") or 0),
                    bool(state.get("gasha_pool_stale")),
                    int(state.get("gasha_refresh_cnt") or 0),
                    bool(state.get("gasha_refreshed_in_session")),
                )
                ui_ev = update_ui_state_from_line(state, line, skill_state_buf)
                cur_gasha_chain_sig = (
                    bool(state.get("gasha_is_continue")),
                    int(state.get("gasha_select_cnt") or 0),
                    bool(state.get("gasha_pool_stale")),
                    bool(state.get("gasha_spell_popup_open")),
                    int(state.get("gasha_chain_event_seq") or 0),
                    int(state.get("gasha_refresh_cnt") or 0),
                    bool(state.get("gasha_refreshed_in_session")),
                )
                cur_gasha_render_sig = (
                    bool(state.get("gasha_is_continue")),
                    int(state.get("gasha_select_cnt") or 0),
                    bool(state.get("gasha_pool_stale")),
                    int(state.get("gasha_refresh_cnt") or 0),
                    bool(state.get("gasha_refreshed_in_session")),
                )
                if gacha_chain_auto_capture is not None:
                    post_spell = bool(prev_gasha_chain_sig[3]) and not bool(cur_gasha_chain_sig[3])
                    if (
                        state.get("gasha_spell_popup_open")
                        or (
                            state.get("gasha_is_continue")
                            and state.get("gasha_pool_stale")
                            and int(state.get("gasha_chain_event_seq", 0) or 0) > 0
                        )
                        or (cur_gasha_chain_sig != prev_gasha_chain_sig and not state.get("gasha_pool_stale"))
                    ):
                        _sync_linux_gacha_auto_capture(post_spell=post_spell)
                # 技能横幅开关仅控制 OCR 暂停/重启，不重复刷屏打印同一颗连抽的色阶指引
                if cur_gasha_render_sig != prev_gasha_render_sig and (
                    state.get("gasha_is_continue") or state.get("gasha_pool_stale")
                ):
                    scored_for_ch = (
                        _timed_score_training_turn(state, last_train_cmds, strategy)
                        if (state.get("round_type", 1) == 1 and last_train_cmds and len(last_train_cmds) == 6)
                        else None
                    )
                    wk_ch = _timed_evaluate_weekend_and_shop(
                        state,
                        strategy,
                        weekday_train_scored=scored_for_ch,
                    )
                    title_ch = f"🎰 【扭蛋连抽第{wk_ch.get('gasha_continue_step', 2)}颗 · 实时重算】"
                    print_weekend_advice(state, wk_ch, title_prefix=title_ch)
                    if hud:
                        if scored_for_ch and hasattr(hud, "_last_turn_scored"):
                            hud._last_turn_scored = scored_for_ch
                        hud.render_weekend_advice(state, wk_ch)
                        ui_mode_dirty = False
                if rainbow_auto_capture is not None and ("[UIManager]" in line or "note." in line):
                    try:
                        rainbow_auto_capture.feed_log_line(line)
                    except Exception:
                        pass
                if roster_detail_auto_capture is not None and (
                    "[UIManager]" in line or "finalactor" in line or "others_team" in line
                ):
                    try:
                        roster_detail_auto_capture.feed_log_line(line)
                    except Exception:
                        pass
                if ui_ev["changed"]:
                    ui_mode_dirty = True
                if not state.get("cur_skill_choices"):
                    last_rendered_skill_sig = None
                elif ui_ev["skill_popup_ready"] and compute_active_hud_view_mode(state) == "skill_choice":
                    trigger_skill_choice_advice(force=False)
                    ui_mode_dirty = False

                cur_view_mode = compute_active_hud_view_mode(state)
                state_pre_cid = state.get("pre_edu_char_id")
                if not state_pre_cid or cur_view_mode != "initactor":
                    cur_pre_edu_cid = None
                elif int(state_pre_cid) != cur_pre_edu_cid:
                    pre_cid = int(state_pre_cid)
                    cur_pre_edu_cid = pre_cid
                    invalidate_http_scorer()
                    # 选人切换热路径零磁盘 IO：立刻用内存 note_pool 计算并秒绘卡片（~4ms），增量日志同步放后台线程无感热刷新
                    adv_note = recommend_notes_for_character(
                        pre_cid,
                        note_chars,
                        note_rules,
                        note_rel_scores,
                        note_pool,
                        plan_mode=hud_cfg.get("skill_mode", "score"),
                        borrow_quota=_load_cur_borrow_quota(),
                        **_build_pre_edu_note_sd_kwargs(pre_cid),
                    )
                    if adv_note:
                        print("\n" + format_character_note_advice_terminal(adv_note))
                        if hud:
                            hud.render_note_selection(adv_note, "", "")
                            ui_mode_dirty = False
                    elif hud:
                        if hasattr(hud, "_last_note_adv"):
                            hud._last_note_adv = None
                        if hasattr(hud, "_last_pregame_card"):
                            hud._last_pregame_card = None
                        if hasattr(hud, "_on_scene_hidden"):
                            hud._on_scene_hidden()
                    _trigger_bg_note_pool_sync_if_due(pre_cid)

                if "request_call:" in line and "education.cs_start_education" in line:
                    cur_pre_edu_cid = None
                    if story_event_learner is not None:
                        story_event_learner.reset()
                    if story_choice_auto_capture is not None:
                        story_choice_auto_capture.cancel_pending()
                    if formation_main_char_auto_capture is not None:
                        formation_main_char_auto_capture.cancel_pending()
                    last_rendered_skill_sig = None
                    skill_state_buf[0] = ""
                    last_train_cmds = []
                    invalidate_http_scorer(new_run=True)
                    prev_blz_learned = dict(state.get("blizzard_gasha_learned_map") or {})
                    prev_blz_diag = dict(state.get("_gasha_blizzard_learned_diag") or {})
                    prev_blz_store_learned = dict(state.get("blizzard_store_learned_map") or {})
                    prev_blz_store_diag = dict(state.get("_store_ocr_diag") or {})
                    fresh = make_initial_state()
                    fresh["blizzard_gasha_learned_map"] = prev_blz_learned
                    fresh["_gasha_blizzard_learned_diag"] = prev_blz_diag
                    fresh["blizzard_store_learned_map"] = prev_blz_store_learned
                    fresh["_store_ocr_diag"] = prev_blz_store_diag
                    fresh["player_pace_profiles"] = _load_live_account_pace_profiles()
                    state.clear()
                    state.update(fresh)
                    print("\n🎉 检测到新的一局育成开始！状态已重置。")
                    if hud:
                        if hasattr(hud, "hide_all_badges"):
                            hud.hide_all_badges()
                        hud._update_header(
                            "<span weight='bold' foreground='#fbbf24'>🏀 星奈 · 实时军师</span>"
                        )
                        hud.set_markup(
                            "<span foreground='#4ade80' weight='bold'>🎉 新局开启，等待第 01 训面板...</span>",
                            mini_summary="🏀 新局待命",
                        )
                        if hasattr(hud, "refresh_scene_overlay"):
                            hud.refresh_scene_overlay(state)
                        ui_mode_dirty = False
                        pending_wk_eval = None
                        pending_wd_eval = None

                if "dispatch:" in line and "education.sc_education_result" in line:
                    state["_in_edu_result_block"] = True
                    invalidate_http_scorer()
                elif state.get("_in_edu_result_block") and line.strip() == "}":
                    state["_in_edu_result_block"] = False

                if ("request_call:" in line and "education.cs_end_education" in line) or (
                    state.get("_in_edu_result_block")
                    and "new_rank =" in line
                    and re.search(r"new_rank\s*=\s*(\d+)\b", line)
                ):
                    invalidate_http_scorer()
                    rk_m = re.search(r"new_rank\s*=\s*(\d+)", line)
                    if rk_m and 1000 <= int(rk_m.group(1)) <= 20000 and not state.get("_settled_archived"):
                        state["_settled_archived"] = True
                        settled_rk = int(rk_m.group(1))
                        def _bg_archive(rk_val=settled_rk):
                            try:
                                cb = _RUN_SETTLED_CALLBACK
                                if callable(cb):
                                    cb(strategy_name=strategy_name, final_rank=rk_val)
                                else:
                                    analyzer_py = os.path.join(os.path.dirname(os.path.abspath(__file__)), "analyzer.py")
                                    if os.path.isfile(analyzer_py) and not getattr(sys, "frozen", False):
                                        subprocess.run(
                                            [sys.executable, analyzer_py, "--strategy", str(strategy_name)],
                                            stdout=subprocess.DEVNULL,
                                            stderr=subprocess.PIPE,
                                            text=True,
                                            timeout=60,
                                            check=False,
                                        )
                                print(
                                    f"\n💾 [战绩自动归档] 本局（最终评分 {rk_val}）已触发战绩归档（detailed_runs.json）！"
                                )
                            except Exception as ex:
                                storage_io.log_throttled_error("live_coach.bg_archive", ex)
                                print(f"⚠️ [战绩自动归档] 归档异常: {ex}")
                        threading.Thread(target=_bg_archive, daemon=True).start()

                if "request_call:" in line and "education.cs_train" in line:
                    invalidate_http_scorer()
                    cm_t = re.search(r"cmd_idx\s*=\s*(\d+)", line)
                    if cm_t:
                        c_idx = int(cm_t.group(1))
                        if 1 <= c_idx <= 6:
                            state["train_counts"][c_idx] = state["train_counts"].get(c_idx, 0) + 1
                    state["round"] = state.get("round", 1) + 1

                if "request_call:" in line and "education.cs_decide" in line and "decide_type = 2" in line:
                    invalidate_http_scorer()
                    state["round"] = state.get("round", 1) + 1

                if "request_call:" in line and "education.cs_buy_edu_item" in line:
                    bm_i = re.search(r"store_item_id\s*=\s*(\d+)", line)
                    if bm_i:
                        _apply_facility_book_purchase(state, int(bm_i.group(1)))

                if "[EDU_MODEL]_LoadStory:" in line:
                    finalize_event_learn()
                    sm = _RE_STARTUP_LOAD_STORY.search(line)
                    if sm:
                        apply_load_story_event(state, sm.group(1), sm.group(2).strip())

                if "request_call:" in line and "education.cs_event_branch" in line:
                    bm = re.search(r"branch_idx\s*=\s*(\d+)", line)
                    if bm and state.get("cur_story") and story_event_learner is not None:
                        story_event_learner.on_branch_selected(
                            state["cur_story"][0],
                            state["cur_story"][1],
                            bm.group(1),
                            state,
                        )
                    _sync_linux_story_auto_capture()

                if "[SCENARIO]触发事件效果:" in line and story_event_learner is not None:
                    efm = re.search(r"\[SCENARIO\]触发事件效果:\s*(\d+)", line)
                    if efm:
                        story_event_learner.on_effect_id(int(efm.group(1)))

                if "[EDU_MODEL]_SwitchState 离开状态:" in line and re.search(r"离开状态:\s+2\b", line):
                    finalize_event_learn()
                    _sync_linux_story_auto_capture()

                if "[SCENARIO]进入选择节点" in line:
                    invalidate_http_scorer()
                    ev_id, ev_name = state["cur_story"]
                    adv = evaluate_story_event(ev_id, ev_name, state, strategy, event_db)
                    print("\n" + "-" * 78)
                    print(f"📖 【事件选项决策：《{ev_name}》(ID:{ev_id})】当前精力: {state['ps']}/130")
                    for ol in adv["opt_lines"]:
                        print(f"  {ol}")
                    print(f"  {adv['recommendation']}")
                    print("-" * 78)
                    if hud:
                        hud.render_story_choice(state, adv)
                        ui_mode_dirty = False
                        pending_wk_eval = None
                        pending_wd_eval = None
                    _sync_linux_story_auto_capture()

                tok = extract_complete_edu_model_token(buf, line) if buf else None
                if tok:
                    buf = ""
                    prev_m_tok = compute_active_hud_view_mode(state)
                    update_state_from_token(state, tok)
                    if compute_active_hud_view_mode(state) != prev_m_tok or (
                        "edu_store_info" in tok and state.get("store_open")
                    ):
                        ui_mode_dirty = True

                    # 周末出行回合 & 平日野上额外出行/扭蛋连抽实时刷新：
                    if (
                        state.get("round_type") == 2
                        and (
                            "team_building_list" in tok
                            or "edu_team_building_data" in tok
                            or "pending_team_building_list" in tok
                            or "edu_mini_games_state_data" in tok
                            or ("edu_store_info" in tok and ("items_data" in tok or "item_restock_tbl" in tok))
                            or ("train_cmds" in tok and "train_cmds = {}" not in tok and bool(state.get("gashapon_list")))
                        )
                    ) or (
                        state.get("round_type", 1) == 1
                        and (has_weekday_outing(state) or is_in_weekday_special_gasha(state))
                        and (
                            "team_building_list" in tok
                            or "edu_team_building_data" in tok
                            or "pending_team_building_list" in tok
                            or "edu_mini_games_state_data" in tok
                            or "building_selection_list" in tok
                        )
                        and "train_cmds" not in tok
                    ):
                        invalidate_http_scorer()
                        pending_wk_eval = {
                            "is_store_only_tok": bool(
                                "edu_store_info" in tok and not re.search(r"\bteam_building_list\s*=", tok)
                            )
                        }
                        pending_wd_eval = None

                    has_wd_train_cmds = (
                        state.get("round_type", 1) == 1
                        and "train_cmds" in tok
                        and "train_cmds = {}" not in tok
                    )
                    has_wd_store_only = (
                        state.get("round_type", 1) == 1
                        and not has_wd_train_cmds
                        and "edu_store_info" in tok
                        and "round_type" not in tok
                        and bool(last_train_cmds)
                        and len(last_train_cmds) == 6
                    )
                    if has_wd_train_cmds or has_wd_store_only:
                        cmds = parse_train_cmd_block(tok) if has_wd_train_cmds else last_train_cmds
                        if len(cmds) == 6:
                            last_train_cmds = cmds
                            is_shop_refresh = "edu_store_info" in tok and "round_type" not in tok
                            pending_wd_eval = {
                                "cmds": cmds,
                                "is_shop_refresh": bool(is_shop_refresh),
                            }
                            pending_wk_eval = None

                # 若当前正卡在一个写了一半的 [EDU_MODEL] 多行块上，或刚命中 keep_store_open=true 正等待紧跟的 edu_store_info，
                # 零等待顺手再追读最多 2 次，尽快同拍吃进完整货架包，避免白等下一拍轮询
                if (
                    line_cursor >= len(line_queue)
                    and (buf or float(state.get("_store_keep_open_sync_ts", 0.0) or 0.0) > 0.0)
                    and extra_drain_passes < 2
                ):
                    more_lines, partial_line = read_complete_log_lines(f, partial_line)
                    extra_drain_passes += 1
                    if more_lines:
                        line_queue.extend(more_lines)

            # 同批次多条 EDU_MODEL 日志合并到批末统一算一次 EV，避免商店连买或切回合瞬间在主线程重复重算
            if pending_wk_eval is not None:
                is_sp_gasha_wd = is_in_weekday_special_gasha(state)
                scored_for_wd = (
                    _timed_score_training_turn(state, last_train_cmds, strategy)
                    if (
                        not is_sp_gasha_wd
                        and state.get("round_type", 1) == 1
                        and last_train_cmds
                        and len(last_train_cmds) == 6
                    )
                    else None
                )
                wk_adv = _timed_evaluate_weekend_and_shop(
                    state,
                    strategy,
                    weekday_train_scored=scored_for_wd,
                )
                title_p = (
                    f"🎰 【扭蛋连抽第{wk_adv.get('gasha_continue_step', 2)}颗 · 实时重算】"
                    if wk_adv.get("is_gasha_continue")
                    else (
                        "🎁 【经理特惠扭蛋三选一】"
                        if wk_adv.get("is_special_event_gasha")
                        else (
                            "🌴 【野上额外出行 · 实时参谋】"
                            if wk_adv.get("is_weekday_outing")
                            else (
                                "🛒 【周末商店购买后 · 实时重算参谋】"
                                if pending_wk_eval.get("is_store_only_tok")
                                else (
                                    ("⚡ 【周日加训 / 外出 & 商店全局参谋】" if int(state.get("weekend_day", 1) or 1) == 2 else "⚡ 【周六加训 / 外出 & 商店全局参谋】")
                                    if wk_adv.get("has_weekend_train")
                                    else "🌴 【周末出行 & 商店全局参谋】"
                                )
                            )
                        )
                    )
                )
                if hud:
                    if scored_for_wd and hasattr(hud, "_last_turn_scored"):
                        hud._last_turn_scored = scored_for_wd
                    hud.render_weekend_advice(state, wk_adv)
                    ui_mode_dirty = False
                    deferred_terminal_prints.append(
                        (
                            print_weekend_advice,
                            (_snap_state_for_terminal_print(state), wk_adv),
                            {"title_prefix": title_p},
                        )
                    )
                else:
                    print_weekend_advice(state, wk_adv, title_prefix=title_p)
            elif pending_wd_eval is not None:
                cmds_p = pending_wd_eval["cmds"]
                is_shop_refresh_p = bool(pending_wd_eval.get("is_shop_refresh"))
                scored_p = _timed_score_training_turn(state, cmds_p, strategy)
                wk_wd_turn_p = (
                    _timed_evaluate_weekend_and_shop(state, strategy, weekday_train_scored=scored_p)
                    if has_weekday_outing(state)
                    else None
                )
                is_diegetic_hud = bool(hud and getattr(hud, "diegetic_mode", False))
                if is_diegetic_hud:
                    # 贴身模式先零阻塞渲染 HUD 与角标（顺带预热 weekday_shop 缓存），
                    # 把 format_weekday_shop_tip 与大段终端日志延后到低优 idle 异步输出
                    shop_tip_p = ""
                    deferred_terminal_prints.append(
                        (
                            _emit_weekday_terminal_print,
                            (
                                _snap_state_for_terminal_print(state),
                                scored_p,
                                None,
                                wk_wd_turn_p,
                                is_shop_refresh_p,
                                strategy,
                            ),
                            {},
                        )
                    )
                else:
                    shop_tip_p = format_weekday_shop_tip(
                        state, best_ev=scored_p[0]["score"], strategy=strategy, scored_cmds=scored_p
                    )
                    if hud:
                        deferred_terminal_prints.append(
                            (
                                _emit_weekday_terminal_print,
                                (
                                    _snap_state_for_terminal_print(state),
                                    scored_p,
                                    shop_tip_p,
                                    wk_wd_turn_p,
                                    is_shop_refresh_p,
                                    strategy,
                                ),
                                {},
                            )
                        )
                    else:
                        _emit_weekday_terminal_print(
                            state, scored_p, shop_tip_p, wk_wd_turn_p, is_shop_refresh_p, strategy
                        )
                render_weekday_turn_with_http_cache(
                    state, cmds_p, scored_p, shop_tip_p, weekday_outing_wk=wk_wd_turn_p
                )
                if hud:
                    ui_mode_dirty = False

            if hud and hasattr(hud, "refresh_scene_overlay"):
                final_batch_mode = compute_active_hud_view_mode(state)
                eff_batch_mode = (
                    hud._resolve_effective_view_mode(final_batch_mode, state)
                    if hasattr(hud, "_resolve_effective_view_mode")
                    else final_batch_mode
                )
                mode_desynced = eff_batch_mode != getattr(hud, "_active_view_mode", None)
                if ui_mode_dirty or mode_desynced:
                    if final_batch_mode == "skill_choice" and state.get("cur_skill_choices"):
                        trigger_skill_choice_advice(force=False)
                    else:
                        hud.refresh_scene_overlay(state)

            if deferred_terminal_prints:
                if hud and hasattr(hud, "GLib"):
                    _tasks_to_print = list(deferred_terminal_prints)

                    def _flush_deferred_terminal_prints(_items=_tasks_to_print):
                        for _fn, _args, _kwargs in _items:
                            try:
                                _fn(*_args, **_kwargs)
                            except Exception as _pe:
                                storage_io.log_throttled_error("live_coach.deferred_print", _pe)
                        return False

                    hud.GLib.idle_add(
                        _flush_deferred_terminal_prints,
                        priority=hud.GLib.PRIORITY_LOW,
                    )
                else:
                    for _fn, _args, _kwargs in deferred_terminal_prints:
                        _fn(*_args, **_kwargs)
            _sync_linux_gacha_auto_capture()
            _sync_linux_store_auto_capture()
            _sync_linux_formation_char_auto_capture()

            if cur_pre_edu_cid and (now_mono - last_pool_check_ts) >= 0.25:
                last_pool_check_ts = now_mono
                if compute_active_hud_view_mode(state) != "initactor" or state.get("pre_edu_char_id") != cur_pre_edu_cid:
                    cur_pre_edu_cid = None
                else:
                    pool_f = _resolve_active_note_pool_file()
                    daily_f = profile_store.get_daily_status_path(base_dir=BASE_DIR)
                    tp_f = get_pregame_target_pos_file()
                    refreshed_by = ""
                    if os.path.exists(pool_f):
                        cur_mtime = os.path.getmtime(pool_f)
                        if cur_mtime > note_pool_mtime + 0.05:
                            note_pool = sync_note_and_actor_pool(note_chars, note_entries_cat)
                            post_mtime = os.path.getmtime(pool_f) if os.path.exists(pool_f) else cur_mtime
                            note_pool_mtime = max(cur_mtime, post_mtime)
                            refreshed_by = "pool"
                    if os.path.exists(daily_f):
                        cur_daily_mt = os.path.getmtime(daily_f)
                        if cur_daily_mt > daily_status_mtime + 0.05:
                            daily_status_mtime = cur_daily_mt
                            if not refreshed_by:
                                refreshed_by = "daily"
                    if os.path.exists(tp_f):
                        cur_tp_mt = os.path.getmtime(tp_f)
                        if cur_tp_mt > target_pos_mtime + 0.05:
                            target_pos_mtime = cur_tp_mt
                            if not refreshed_by:
                                refreshed_by = "target_pos"
                    if refreshed_by:
                        adv_note = recommend_notes_for_character(
                            cur_pre_edu_cid,
                            note_chars,
                            note_rules,
                            note_rel_scores,
                            note_pool,
                            plan_mode=hud_cfg.get("skill_mode", "score"),
                            borrow_quota=_load_cur_borrow_quota(),
                            **_build_pre_edu_note_sd_kwargs(cur_pre_edu_cid),
                        )
                        print("\n" + format_character_note_advice_terminal(adv_note))
                        if hud and adv_note and compute_active_hud_view_mode(state) == "initactor":
                            if refreshed_by == "pool":
                                badge_lbl = "✅库存已刷新"
                            elif refreshed_by == "target_pos":
                                badge_lbl = f"转练 {adv_note.get('target_pos')}" if adv_note.get("is_cross_pos") else "已回原生位"
                            else:
                                badge_lbl = "✅借用额度已更新"
                            hud.render_note_selection(adv_note, badge_lbl, "")
        except Exception as e:
            print(f"⚠️ [星奈军师] 实时日志解析异常（已自动恢复继续监听）: {e}")
        return True

    # 错峰 2.2s 后静默同步只读公共图鉴词典（默认开启、零上报、不阻塞启动）
    def _start_crowd_overlay_refresh_async() -> bool:
        try:
            cfg_snap = dict(hud_cfg) if isinstance(hud_cfg, dict) else {}
            if bool(cfg_snap.get("crowd_dict_pull_enabled", True)):
                crowd_dict.refresh_overlay_async(force=False, hud_config=cfg_snap)
        except Exception:
            pass
        return False

    if hud:
        def _graceful_quit(*_args):
            print(f"\n🛑 [{time.strftime('%H:%M:%S')}] 收到退出信号，正在优雅卸载星奈 HUD...")
            if hud:
                hud.close_cleanly(quit_main_loop=True)
            return False

        atexit.register(lambda: hud.close_cleanly(quit_main_loop=False))
        if not IS_WINDOWS and hasattr(hud.GLib, "unix_signal_add"):
            for _qsig in (signal.SIGTERM, signal.SIGINT):
                try:
                    hud.GLib.unix_signal_add(hud.GLib.PRIORITY_HIGH, int(_qsig), _graceful_quit)
                except Exception:
                    signal.signal(_qsig, _graceful_quit)
        else:
            for _qsig in (signal.SIGTERM, signal.SIGINT):
                try:
                    signal.signal(_qsig, _graceful_quit)
                except Exception:
                    pass

        hud.GLib.timeout_add(16, poll_log)
        try:
            if bool(hud_cfg.get("crowd_dict_pull_enabled", True)):
                hud.GLib.timeout_add(2200, _start_crowd_overlay_refresh_async)
        except Exception:
            pass
        try:
            hud.Gtk.main()
        except KeyboardInterrupt:
            pass
        except Exception as main_err:
            import traceback
            print(f"\n❌ [{time.strftime('%H:%M:%S')}] Gtk.main 异常退出: {main_err}")
            traceback.print_exc()
        finally:
            if rainbow_auto_capture is not None:
                try:
                    rainbow_auto_capture.close()
                except Exception:
                    pass
            if roster_detail_auto_capture is not None:
                try:
                    roster_detail_auto_capture.close()
                except Exception:
                    pass
            if gacha_chain_auto_capture is not None:
                try:
                    gacha_chain_auto_capture.close()
                except Exception:
                    pass
            if store_detail_auto_capture is not None:
                try:
                    store_detail_auto_capture.close()
                except Exception:
                    pass
            if story_choice_auto_capture is not None:
                try:
                    story_choice_auto_capture.close()
                except Exception:
                    pass
            if formation_main_char_auto_capture is not None:
                try:
                    formation_main_char_auto_capture.close()
                except Exception:
                    pass
            hud.close_cleanly(quit_main_loop=False)
            try:
                f.close()
            except Exception:
                pass
    else:
        stop_loop = False

        def _stop_cli(*_args):
            nonlocal stop_loop
            stop_loop = True

        for _qsig in (signal.SIGTERM, signal.SIGINT):
            try:
                signal.signal(_qsig, _stop_cli)
            except Exception:
                pass
        crowd_refresh_timer = None
        try:
            if bool(hud_cfg.get("crowd_dict_pull_enabled", True)):
                crowd_refresh_timer = threading.Timer(2.2, _start_crowd_overlay_refresh_async)
                crowd_refresh_timer.daemon = True
                crowd_refresh_timer.start()
        except Exception:
            crowd_refresh_timer = None
        try:
            while not stop_loop:
                poll_log()
                time.sleep(0.05)
        except KeyboardInterrupt:
            pass
        finally:
            if crowd_refresh_timer is not None:
                try:
                    crowd_refresh_timer.cancel()
                except Exception:
                    pass
            if rainbow_auto_capture is not None:
                try:
                    rainbow_auto_capture.close()
                except Exception:
                    pass
            if roster_detail_auto_capture is not None:
                try:
                    roster_detail_auto_capture.close()
                except Exception:
                    pass
            if gacha_chain_auto_capture is not None:
                try:
                    gacha_chain_auto_capture.close()
                except Exception:
                    pass
            if store_detail_auto_capture is not None:
                try:
                    store_detail_auto_capture.close()
                except Exception:
                    pass
            if story_choice_auto_capture is not None:
                try:
                    story_choice_auto_capture.close()
                except Exception:
                    pass
            if formation_main_char_auto_capture is not None:
                try:
                    formation_main_char_auto_capture.close()
                except Exception:
                    pass
            try:
                f.close()
            except Exception:
                pass
