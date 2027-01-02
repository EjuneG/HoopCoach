#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hud_controller_base.py — Linux GTK FloatingHUD 与 Windows Tkinter WindowsFloatingHUD 共享控制器基类

职责：
1. 将双端 27 个平行同名方法中的全部平台无关业务逻辑收敛到唯一基类 `HUDControllerBase`：
   - 场景渲染（`render_turn`、`render_weekend_advice`、`render_story_choice`、`render_skill_choice`、`render_note_selection`）；
   - 14 场景角标路由与同步（`refresh_scene_overlay`、`_build_badges_for_mode`、`_build_weekday_trough_line`）；
   - 预判切屏状态机与超时调度（`_resolve_effective_view_mode`、`_has_cached_train_advice_for`、
     `_trigger_predictive_ycjm02`、`_trigger_predictive_train_back`、`_on_pred_timeout`、`_cancel_pred_timeout`）；
   - 跨入口游戏内跟拍 HUD 胶囊同步（`_sync_live_scan_overlay`）；
   - HUD 推荐开关查询、标签格式化与热配置更新（`_rec_enabled`、`_uses_bottom_trough`、
     `_format_hud_tag_spans`、`set_hud_config`）。
2. 严守单向 DAG：本模块仅依赖 L1/L2 底层模块（`hud_badges` / `game_constants` / `storage_io`），
   上层参谋与军师函数统一通过回调参数或 `hud_badges` 注册表注入，零反向 import。
"""

from __future__ import annotations

import html
import math
import os
import sys
import time
from typing import Any, Callable, Optional

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    import crowd_dict
    import game_constants
    import hud_badges
    import profile_store
    import storage_io
except ImportError:  # pragma: no cover
    from src import crowd_dict, game_constants, hud_badges, profile_store, storage_io


# ── 长按蓄力解锁拖动状态机常量（Windows Tk & Linux GTK 双端共享）──
HUD_HOLD_QUIET_MS: int = 140        # 前 140ms 静默，覆盖常规点击/双击零闪屏
HUD_HOLD_UNLOCK_MS: int = 520       # 按住满 520ms（蓄力展示 380ms）触发解锁
HUD_HOLD_RECEDE_MS: int = 180       # 蓄力未满松手时平滑退条回缩时长（消除闪灭感）
HUD_HOLD_MOVE_TOLERANCE_PX: int = 8 # 蓄力期间手抖容差（超过则取消蓄力）
HUD_UNLOCK_POP_MS: int = 180        # 解锁瞬间上浮轻弹时长
HUD_CENTER_SNAP_PX: int = 12        # 拖近水平中线 ±12px 自动轻磁吸居中
HUD_SAVE_FLASH_MS: int = 480        # 松手落锁后绿光提示持续时长


class HoldToDragController:
    """
    跨平台 HUD「长按蓄力解锁 → 微弹高亮微透明拖动 → 中线磁吸 → 松手落锁绿闪」纯状态机。
    蓄力未满松手时自动进入平滑退条回缩态（receding），避免短按闪灭感。
    无任何 GUI 依赖，支持注入 monotonic 时间源以便确定性单测。
    """

    def __init__(
        self,
        *,
        quiet_ms: int = HUD_HOLD_QUIET_MS,
        unlock_ms: int = HUD_HOLD_UNLOCK_MS,
        recede_ms: int = HUD_HOLD_RECEDE_MS,
        move_tolerance_px: int = HUD_HOLD_MOVE_TOLERANCE_PX,
        unlock_pop_ms: int = HUD_UNLOCK_POP_MS,
        center_snap_px: int = HUD_CENTER_SNAP_PX,
        save_flash_ms: int = HUD_SAVE_FLASH_MS,
        now_fn: Optional[Callable[[], float]] = None,
    ) -> None:
        self.quiet_sec = max(0.0, float(quiet_ms) / 1000.0)
        self.unlock_sec = max(self.quiet_sec + 0.08, float(unlock_ms) / 1000.0)
        self.recede_sec = max(0.05, float(recede_ms) / 1000.0)
        self.move_tolerance_px = max(2, int(move_tolerance_px))
        self.unlock_pop_sec = max(0.05, float(unlock_pop_ms) / 1000.0)
        self.center_snap_px = max(0, int(center_snap_px))
        self.save_flash_sec = max(0.1, float(save_flash_ms) / 1000.0)
        self._now = now_fn if callable(now_fn) else time.monotonic

        self.phase: str = "idle"  # idle | arming | receding | unlocked | saved_flash
        self.press_ts: float = 0.0
        self.unlock_ts: float = 0.0
        self.flash_ts: float = 0.0
        self.recede_ts: float = 0.0
        self.recede_start_progress: float = 0.0
        self.press_root: tuple[int, int] = (0, 0)
        self.cur_root: tuple[int, int] = (0, 0)
        self.drag_anchor_root: tuple[int, int] = (0, 0)
        self.drag_anchor_win: tuple[int, int] = (0, 0)
        self.snapped_center: bool = False
        self.moved_while_unlocked: bool = False

    def is_arming(self) -> bool:
        return self.phase == "arming"

    def is_unlocked(self) -> bool:
        return self.phase == "unlocked"

    def needs_anim_tick(self) -> bool:
        return self.phase in ("arming", "receding", "unlocked", "saved_flash")

    def _compute_arming_progress(self, ts: float) -> float:
        elapsed = max(0.0, ts - self.press_ts)
        if elapsed <= self.quiet_sec:
            return 0.0
        span = max(0.01, self.unlock_sec - self.quiet_sec)
        raw = min(1.0, (elapsed - self.quiet_sec) / span)
        # 先稳步起步、后段加速蓄满（ease-in），彻底消除短按起步猛冲的闪屏感
        return raw ** 1.55

    def _enter_recede_or_idle(self, ts: float) -> str:
        prog = self._compute_arming_progress(ts) if self.phase == "arming" else 0.0
        self.snapped_center = False
        self.moved_while_unlocked = False
        if prog > 0.02:
            self.phase = "receding"
            self.recede_ts = ts
            self.recede_start_progress = prog
            return "receding"
        self.phase = "idle"
        self.recede_start_progress = 0.0
        return "idle"

    def begin_press(
        self,
        root_x: int,
        root_y: int,
        win_x: int,
        win_y: int,
        now: Optional[float] = None,
    ) -> None:
        ts = self._now() if now is None else float(now)
        self.phase = "arming"
        self.press_ts = ts
        self.unlock_ts = 0.0
        self.recede_start_progress = 0.0
        self.press_root = (int(root_x), int(root_y))
        self.cur_root = (int(root_x), int(root_y))
        self.drag_anchor_root = (int(root_x), int(root_y))
        self.drag_anchor_win = (int(win_x), int(win_y))
        self.snapped_center = False
        self.moved_while_unlocked = False

    def cancel(self) -> None:
        self.phase = "idle"
        self.recede_start_progress = 0.0
        self.snapped_center = False
        self.moved_while_unlocked = False

    def update_pointer(
        self,
        root_x: int,
        root_y: int,
        now: Optional[float] = None,
    ) -> str:
        ts = self._now() if now is None else float(now)
        rx, ry = int(root_x), int(root_y)
        self.cur_root = (rx, ry)
        if self.phase == "arming":
            dx = rx - self.press_root[0]
            dy = ry - self.press_root[1]
            if dx * dx + dy * dy > self.move_tolerance_px * self.move_tolerance_px:
                self._enter_recede_or_idle(ts)
                return "cancelled"
            if ts - self.press_ts >= self.unlock_sec:
                self.phase = "unlocked"
                self.unlock_ts = ts
                self.drag_anchor_root = (rx, ry)
                return "just_unlocked"
            return "arming"
        if self.phase == "unlocked":
            return "dragging"
        return self.phase

    def tick(self, now: Optional[float] = None) -> str:
        ts = self._now() if now is None else float(now)
        if self.phase == "arming":
            if ts - self.press_ts >= self.unlock_sec:
                self.phase = "unlocked"
                self.unlock_ts = ts
                self.drag_anchor_root = self.cur_root
                return "just_unlocked"
            return "arming"
        if self.phase == "receding":
            if ts - self.recede_ts >= self.recede_sec:
                self.phase = "idle"
                self.recede_start_progress = 0.0
                return "recede_done"
            return "receding"
        if self.phase == "saved_flash":
            if ts - self.flash_ts >= self.save_flash_sec:
                self.phase = "idle"
                return "flash_done"
            return "saved_flash"
        return self.phase

    def compute_drag_pos(
        self,
        root_x: int,
        root_y: int,
        content_rect: Optional[tuple[int, int, int, int]],
        hud_w: int,
        hud_h: int,
        *,
        min_y_pad: int = 4,
    ) -> tuple[int, int, bool]:
        dx = int(root_x) - self.drag_anchor_root[0]
        dy = int(root_y) - self.drag_anchor_root[1]
        if abs(dx) >= 2 or abs(dy) >= 2:
            self.moved_while_unlocked = True
        nx = max(0, self.drag_anchor_win[0] + dx)
        ny = max(0, self.drag_anchor_win[1] + dy)
        snapped = False
        if content_rect and content_rect[2] > 0 and content_rect[3] > 0:
            gx, gy, gw, gh = content_rect
            min_x = gx + 8
            max_x = max(min_x, gx + gw - max(1, int(hud_w)) - 8)
            min_y = max(0, gy + int(min_y_pad))
            max_y = max(min_y, gy + gh - max(1, int(hud_h)) - 4)
            nx = max(min_x, min(max_x, nx))
            ny = max(min_y, min(max_y, ny))
            center_x = max(min_x, min(max_x, gx + (gw - int(hud_w)) // 2))
            if self.center_snap_px > 0 and abs(nx - center_x) <= self.center_snap_px:
                nx = center_x
                snapped = True
        self.snapped_center = snapped
        return nx, ny, snapped

    def finish_release(self, now: Optional[float] = None) -> bool:
        """松开左键；已解锁态返回 True 触发落盘绿闪，蓄力未满若已露条则平滑退条回缩。"""
        ts = self._now() if now is None else float(now)
        if self.phase == "unlocked":
            self.phase = "saved_flash"
            self.flash_ts = ts
            self.snapped_center = False
            return True
        if self.phase == "arming":
            self._enter_recede_or_idle(ts)
            return False
        self.cancel()
        return False

    def get_visual_state(self, now: Optional[float] = None) -> dict[str, Any]:
        ts = self._now() if now is None else float(now)
        progress = 0.0
        unlock_pop_dy = 0
        flash_alpha = 0.0
        bar_alpha = 1.0
        if self.phase == "arming":
            progress = self._compute_arming_progress(ts)
            # 起步前 20% 同步淡入，杜绝突兀硬切出现
            bar_alpha = min(1.0, 0.35 + 0.65 * min(1.0, progress / 0.25)) if progress > 0.0 else 0.0
        elif self.phase == "receding":
            since_rec = max(0.0, ts - self.recede_ts)
            if since_rec < self.recede_sec:
                rem = max(0.0, 1.0 - (since_rec / self.recede_sec))
                ease = rem * rem
                progress = self.recede_start_progress * ease
                bar_alpha = 0.75 * rem
            else:
                progress = 0.0
                bar_alpha = 0.0
        elif self.phase == "unlocked":
            progress = 1.0
            bar_alpha = 1.0
            since_unlock = max(0.0, ts - self.unlock_ts)
            if since_unlock < self.unlock_pop_sec:
                t = since_unlock / self.unlock_pop_sec
                unlock_pop_dy = -int(round(3.0 * math.sin(math.pi * t)))
        elif self.phase == "saved_flash":
            since_flash = max(0.0, ts - self.flash_ts)
            if since_flash < self.save_flash_sec:
                flash_alpha = max(0.0, 1.0 - (since_flash / self.save_flash_sec))
        return {
            "phase": self.phase,
            "progress": progress,
            "bar_alpha": bar_alpha,
            "unlock_pop_dy": unlock_pop_dy,
            "snapped_center": self.snapped_center,
            "flash_alpha": flash_alpha,
        }


class HUDControllerBase:
    """跨平台 HUD 共享控制器基类；Linux GTK 与 Windows Tk 子类仅需实现薄平台适配钩子。"""

    def _init_controller_base(
        self,
        *,
        strategy: Optional[dict] = None,
        auto_play: bool = False,
        stat_names: Optional[dict] = None,
        hud_config: Optional[dict] = None,
        anchors: Optional[dict] = None,
        get_whistle_step_fn: Optional[Callable] = None,
        note_markup_fn: Optional[Callable] = None,
        compute_view_mode_fn: Optional[Callable] = None,
        format_turn_header_fn: Optional[Callable] = None,
        format_weekday_tips_fn: Optional[Callable] = None,
        format_weekday_shop_tip_fn: Optional[Callable] = None,
        extract_weekday_shop_badge_fn: Optional[Callable] = None,
        extract_weekday_shop_items_fn: Optional[Callable] = None,
        check_synergy_fn: Optional[Callable] = None,
        get_char_role_tags_fn: Optional[Callable] = None,
        store_item_catalog: Optional[dict] = None,
    ) -> None:
        self.strategy = strategy
        self.auto_play = bool(auto_play)
        self.stat_names = stat_names if stat_names is not None else dict(game_constants.STAT_NAMES)
        self.hud_config = dict(hud_config or {})
        self.anchors = anchors if anchors is not None else hud_badges.load_ui_anchor_coords()

        # 注入回调（支持显式传参，缺省时优雅回退至 hud_badges 注册表）
        self.get_whistle_step = get_whistle_step_fn
        self.format_note_markup = note_markup_fn
        self._compute_view_mode_fn = compute_view_mode_fn
        self._format_turn_header_fn = format_turn_header_fn
        self._format_weekday_tips_fn = format_weekday_tips_fn
        self._format_weekday_shop_tip_fn = format_weekday_shop_tip_fn
        self._extract_weekday_shop_badge_fn = extract_weekday_shop_badge_fn
        self._extract_weekday_shop_items_fn = extract_weekday_shop_items_fn
        self._check_synergy_fn = check_synergy_fn
        self._get_char_role_tags_fn = get_char_role_tags_fn
        self._store_item_catalog = store_item_catalog

        self._last_state: Optional[dict] = None
        self._last_turn_scored: Optional[list] = None
        self._last_wk_adv: Optional[dict] = None
        self._last_story_adv: Optional[dict] = None
        self._last_skill_evals: Optional[list] = None
        self._last_note_adv: Optional[dict] = None
        self._last_pregame_card: Optional[dict] = None
        self._last_note_scan_badge: str = ""
        self._last_note_scan_status: str = ""

        self._active_view_mode: str = "ready"
        self._last_visible_view_mode: str = ""
        self._active_badge_specs: list[dict] = []
        self._in_scene_refresh: bool = False
        self._scene_hidden: bool = False
        self._scene_suppressed_by_config: bool = False
        self._closing: bool = False

        self._pred_view = hud_badges.PredictiveViewState(
            timeout_sec=hud_badges.PREDICT_YCJM02_TIMEOUT_SEC
        )
        self._pred_timeout_job: Any = None
        self._live_scan_sig: Any = None
        self._remote_banner_state: Optional[dict] = None
        self._remote_banner_shown_since: dict[str, float] = {}
        self._remote_banner_dismissed_keys: set[str] = set()
        self._profile_revision: int = hud_badges.get_profile_revision_safe()
        self._active_profile_id: str = self._safe_active_profile_id()
        self._last_profile_notice_key: str = ""
        self._active_profile_info: Optional[dict] = None

    @staticmethod
    def _safe_active_profile_id() -> str:
        try:
            return str(profile_store.get_active_profile_id() or profile_store.DEFAULT_PROFILE_ID)
        except Exception:
            return "default"

    @staticmethod
    def _safe_active_profile_info() -> Optional[dict]:
        try:
            info = profile_store.get_active_profile_info()
            return dict(info) if isinstance(info, dict) else None
        except Exception:
            return None

    def _on_profile_changed(self, old_profile_id: str, new_profile_id: str, info: Optional[dict]) -> None:
        """账号切换钩子（供子类按需覆写刷新本地渲染缓存）。"""
        return None

    def _clear_profile_scoped_caches(self) -> None:
        """账号切换后清空本地池/选人/角标缓存，防止旧账号推荐串场。"""
        self._last_note_adv = None
        self._last_pregame_card = None
        self._last_note_scan_badge = ""
        self._last_note_scan_status = ""
        self._active_badge_specs = []
        self._live_scan_sig = None

    def _sync_profile_state_if_changed(self, state: Optional[dict] = None) -> bool:
        """感知外部/跨进程账号切换（按 profile_store 修订号与 active_profile_id 双校验）。"""
        cur_rev = hud_badges.get_profile_revision_safe()
        cur_pid = self._safe_active_profile_id()
        prev_rev = int(getattr(self, "_profile_revision", -1))
        prev_pid = str(getattr(self, "_active_profile_id", "") or "")

        changed = False
        pid_changed = bool(prev_pid) and cur_pid != prev_pid
        if (cur_rev >= 0 and cur_rev != prev_rev) or pid_changed:
            self._profile_revision = cur_rev
            self._active_profile_id = cur_pid
            info = self._safe_active_profile_info()
            self._active_profile_info = info
            if prev_rev >= 0 and pid_changed:
                changed = True
                self._clear_profile_scoped_caches()
                try:
                    self._on_profile_changed(prev_pid, cur_pid, info)
                except Exception:
                    pass
                if info is not None:
                    notice = hud_badges.build_profile_switch_notice_payload(info, revision=cur_rev)
                    if notice is not None:
                        nkey = str(notice.get("key") or "")
                        self._last_profile_notice_key = nkey
                        self.set_remote_update_banner(notice)

        if isinstance(state, dict):
            ext_info = state.get("active_profile_info")
            if isinstance(ext_info, dict) and ext_info:
                self._active_profile_info = dict(ext_info)
            ext_notice = state.get("profile_notice")
            if isinstance(ext_notice, dict) and ext_notice.get("kind"):
                nkey = str(ext_notice.get("key") or "").strip()
                if nkey and nkey != getattr(self, "_last_profile_notice_key", ""):
                    self._last_profile_notice_key = nkey
                    self.set_remote_update_banner(ext_notice)
        return changed

    # ── 回调解析助手（显式注入优先，回退 hud_badges 注册表） ──

    def _resolve_cb(self, explicit_val, reg_key: str, default=None):
        if explicit_val is not None:
            return explicit_val
        return hud_badges.get_registered_hud_callback(reg_key, default)

    def _compute_view_mode(self, state: dict) -> str:
        fn = self._resolve_cb(self._compute_view_mode_fn, "compute_active_hud_view_mode_fn")
        if callable(fn):
            try:
                return str(fn(state) or "ready")
            except Exception as exc:
                storage_io.log_throttled_error("hud_controller.compute_view_mode", exc)
        return "ready"

    # ── 平台薄适配钩子（由子类覆写） ──

    def _schedule_timer_ms(self, delay_ms: int, callback: Callable) -> Any:
        return None

    def _cancel_timer(self, job: Any) -> None:
        return None

    def _update_header(self, header_markup: str) -> None:
        raise NotImplementedError

    def set_markup(self, markup_str: str, **kwargs) -> None:
        raise NotImplementedError

    def hide_all_badges(self) -> None:
        raise NotImplementedError

    def _apply_current_markup(self, sync_badges: Optional[bool] = None) -> None:
        raise NotImplementedError

    def sync_position_and_raise(self, force: bool = False, sync_badges: Optional[bool] = None):
        raise NotImplementedError

    def _on_header_avatar_char(self, char_id: Optional[int]) -> None:
        return None

    def _on_hud_config_applied(self, new_cfg: dict) -> None:
        return None

    def _on_scene_hidden(self, *, immediate: bool = False) -> None:
        self._scene_hidden = True
        self.hide_all_badges()
        self.sync_position_and_raise(force=True)

    def _on_scene_initactor(self, note_enabled: bool) -> None:
        self._scene_hidden = not note_enabled
        self.hide_all_badges()
        self._apply_current_markup()

    def _on_scene_badges_ready(
        self,
        mode: str,
        state: dict,
        specs: list[dict],
        trough_line: str,
    ) -> None:
        self._scene_hidden = False
        self._active_badge_specs = list(specs or [])
        if trough_line:
            self.trough_markup = trough_line
        self._apply_current_markup()

    def _on_scene_fallback(self, mode: str, state: dict) -> None:
        self._scene_hidden = False
        self._apply_current_markup()

    def _live_scan_overlay_allowed(
        self,
        game_hwnd: int,
        rect: Optional[tuple[int, int, int, int]],
        force: bool,
    ) -> tuple[bool, Optional[tuple[int, int, int, int]]]:
        return (bool(rect), rect)

    def _is_live_scan_badge_visible(self) -> bool:
        return False

    def _show_live_scan_badge(
        self,
        spec: dict,
        rect: tuple[int, int, int, int],
        scan_state: dict,
    ) -> None:
        return None

    def _hide_live_scan_badge(self) -> None:
        return None

    def _raise_live_scan_badge_if_needed(self) -> None:
        return None

    def _get_live_scan_badge_box(self) -> Optional[tuple[int, int, int, int]]:
        """返回当前可见跟拍/更新胶囊的屏幕包围盒 (x, y, w, h)，隐藏或屏外时返回 None。"""
        return None

    def _on_live_scan_overlay_bounds_changed(self) -> None:
        """跟拍/更新胶囊显隐或几何变化时的可选回调（供独立定时器触发选人卡即时避让）。"""
        return None

    def _compute_initactor_default_y(
        self,
        content_rect: tuple[int, int, int, int],
        hud_h: int,
        *,
        base_y: int,
        gap_px: int = 8,
    ) -> int:
        """计算选人配装卡默认纵坐标：若顶部跟拍/更新胶囊可见，自动下移至胶囊正下方留白排开，避免重叠。"""
        if not self._is_live_scan_badge_visible():
            return int(base_y)
        box = self._get_live_scan_badge_box()
        if not box or len(box) < 4:
            return int(base_y)
        bx, by, bw, bh = int(box[0]), int(box[1]), int(box[2]), int(box[3])
        if bx <= -4000 or by <= -4000 or bw <= 0 or bh <= 0:
            return int(base_y)
        _gx, gy, _gw, gh = content_rect
        shifted_y = by + bh + max(0, int(gap_px))
        if shifted_y <= int(base_y):
            return int(base_y)
        max_y = gy + gh - max(1, int(hud_h)) - 4
        return max(int(base_y), min(int(max_y), shifted_y))

    def _on_note_selection_before_render(self, adv: dict, scan_badge: str, scan_status_line: str) -> bool:
        """返回 False 时中止后续笔记渲染（例如用户关闭了开局选人推荐开关）。"""
        return True

    def _build_note_selection_header(self, cname: str, pos: str, scan_badge: str) -> str:
        pos_part = f" <span foreground='#526585' size='small'>{pos}</span>" if pos else ""
        return (
            f"<span foreground='#101B33' weight='bold'>{cname}</span>{pos_part}"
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
        )
        if refresh_state is not None:
            self.refresh_scene_overlay(refresh_state)

    # ── 共享控制器状态与配置方法 ──

    def _rec_enabled(self, key: str) -> bool:
        recs = (self.hud_config or {}).get("recommendations")
        if not isinstance(recs, dict):
            return True
        return bool(recs.get(key, True))

    def _uses_bottom_trough(self) -> bool:
        return self._active_view_mode in ("initactor", "skill_choice")

    def _get_active_position_slot(self, is_native_slot: bool) -> str:
        """返回当前显示形态对应的 4 槽位持久化键名。"""
        if is_native_slot:
            return "bottom_trough" if self._uses_bottom_trough() else "top_bar_slot"
        if self._active_view_mode == "initactor":
            return "initactor"
        return "compact_card"

    def _get_saved_hud_positions(self) -> dict[str, dict[str, float]]:
        cfg = getattr(self, "hud_config", None)
        if not isinstance(cfg, dict):
            return {}
        return hud_badges.normalize_hud_positions(cfg.get("hud_positions"))

    def _resolve_saved_slot_xy(
        self,
        slot: str,
        content_rect: tuple[int, int, int, int],
        hud_w: int,
        hud_h: int,
        *,
        min_y_pad: int = 4,
    ) -> Optional[tuple[int, int]]:
        """
        根据持久化相对比例 (rx, ry) 还原当前窗口像素坐标：
        - top_bar_slot / bottom_trough：按中心点 (rx, ry) 定位；
        - initactor / compact_card：按水平中心 rx + 顶边 ry 定位（展开/折叠正文时顶边稳如泰山）。
        """
        saved = self._get_saved_hud_positions().get(slot)
        if not saved or not content_rect or content_rect[2] <= 0 or content_rect[3] <= 0:
            return None
        gx, gy, gw, gh = content_rect
        rx = float(saved["rx"])
        ry = float(saved["ry"])
        min_x = gx + 8
        max_x = max(min_x, gx + gw - max(1, int(hud_w)) - 8)
        cx = int(round(gx + gw * rx))
        tx = max(min_x, min(max_x, cx - int(hud_w) // 2))
        min_y = max(0, gy + int(min_y_pad))
        max_y = max(min_y, gy + gh - max(1, int(hud_h)) - 4)
        if slot in ("top_bar_slot", "bottom_trough"):
            cy = int(round(gy + gh * ry))
            ty = max(min_y, min(max_y, cy - int(hud_h) // 2))
        else:
            ty = max(min_y, min(max_y, int(round(gy + gh * ry))))
        return (tx, ty)

    def _encode_slot_relative_pos(
        self,
        slot: str,
        win_x: int,
        win_y: int,
        content_rect: tuple[int, int, int, int],
        hud_w: int,
        hud_h: int,
    ) -> Optional[dict[str, float]]:
        """将当前浮窗像素坐标归一化为相对游戏内容盒的比例 {rx, ry}。"""
        if not content_rect or content_rect[2] <= 0 or content_rect[3] <= 0:
            return None
        gx, gy, gw, gh = content_rect
        rx = (int(win_x) + int(hud_w) / 2.0 - gx) / float(gw)
        if slot in ("top_bar_slot", "bottom_trough"):
            ry = (int(win_y) + int(hud_h) / 2.0 - gy) / float(gh)
        else:
            ry = (int(win_y) - gy) / float(gh)
        norm = hud_badges.normalize_hud_positions({slot: {"rx": rx, "ry": ry}})
        return norm.get(slot)

    def _save_slot_position(
        self,
        slot: str,
        win_x: int,
        win_y: int,
        content_rect: Optional[tuple[int, int, int, int]],
        hud_w: int,
        hud_h: int,
    ) -> Optional[dict[str, float]]:
        if not content_rect:
            return None
        rel = self._encode_slot_relative_pos(slot, win_x, win_y, content_rect, hud_w, hud_h)
        if not rel:
            return None
        positions = self._get_saved_hud_positions()
        positions[slot] = rel
        if not isinstance(getattr(self, "hud_config", None), dict):
            self.hud_config = {}
        self.hud_config["hud_positions"] = positions
        self._persist_hud_positions_hook(positions)
        return rel

    def _clear_saved_positions_in_cfg(self) -> None:
        if not isinstance(getattr(self, "hud_config", None), dict):
            self.hud_config = {}
        self.hud_config["hud_positions"] = {}
        self._persist_hud_positions_hook({})

    def _persist_hud_positions_hook(self, positions: dict[str, dict[str, float]]) -> None:
        """平台子类可覆写以持久化到 config/hud_config.json 并通知控制台。"""
        return None

    def set_hud_config(self, new_cfg: dict, state: Optional[dict] = None) -> None:
        self.hud_config = dict(new_cfg or {})
        self._on_hud_config_applied(self.hud_config)
        st = state or self._last_state
        if self._active_view_mode == "initactor" and self._last_note_adv:
            can_redraw_note = True
            if isinstance(st, dict):
                real_mode = self._compute_view_mode(st)
                eff_mode = self._resolve_effective_view_mode(real_mode, st)
                cur_pre_cid = st.get("pre_edu_char_id")
                cached_cid = ((self._last_note_adv or {}).get("character") or {}).get("id")
                if eff_mode != "initactor" or not cur_pre_cid or (
                    cached_cid is not None and int(cached_cid) != int(cur_pre_cid)
                ):
                    can_redraw_note = False
            if can_redraw_note:
                self.render_note_selection(
                    self._last_note_adv,
                    getattr(self, "_last_note_scan_badge", ""),
                    getattr(self, "_last_note_scan_status", ""),
                )
                return
        if st is not None:
            self.refresh_scene_overlay(st)
        else:
            self._apply_current_markup()

    # ── 共享角标构造与 14 场景路由 ──

    def _build_weekday_trough_line(
        self,
        state: dict,
        scored: list,
        *,
        include_shop: bool = True,
    ) -> str:
        return hud_badges.build_weekday_trough_line(
            state,
            scored,
            include_shop=include_shop,
            format_weekday_hud_tips_fn=self._resolve_cb(self._format_weekday_tips_fn, "format_weekday_hud_tips_fn"),
            get_whistle_step_fn=self._resolve_cb(self.get_whistle_step, "get_whistle_step_fn"),
            check_lineup_and_equip_synergy_fn=self._resolve_cb(
                self._check_synergy_fn, "check_lineup_and_equip_synergy_fn"
            ),
            strategy=getattr(self, "strategy", None),
        )

    def _build_badges_for_mode(self, mode: str, state: dict) -> tuple[list[dict], str]:
        return hud_badges.build_badges_for_mode(
            mode,
            state,
            hud_config=self.hud_config,
            anchors=self.anchors,
            strategy=getattr(self, "strategy", None),
            last_turn_scored=self._last_turn_scored,
            last_wk_adv=self._last_wk_adv,
            last_story_adv=self._last_story_adv,
            last_skill_evals=self._last_skill_evals,
            stat_names=self.stat_names,
            store_item_catalog=self._resolve_cb(self._store_item_catalog, "store_item_catalog"),
            extract_weekday_shop_badge_fn=self._resolve_cb(
                self._extract_weekday_shop_badge_fn, "extract_weekday_shop_badge_fn"
            ),
            extract_weekday_shop_items_fn=self._resolve_cb(
                self._extract_weekday_shop_items_fn, "extract_weekday_shop_items_fn"
            ),
            format_weekday_hud_tips_fn=self._resolve_cb(
                self._format_weekday_tips_fn, "format_weekday_hud_tips_fn"
            ),
            format_weekday_shop_tip_fn=self._resolve_cb(
                self._format_weekday_shop_tip_fn, "format_weekday_shop_tip_fn"
            ),
            get_whistle_step_fn=self._resolve_cb(self.get_whistle_step, "get_whistle_step_fn"),
            check_lineup_and_equip_synergy_fn=self._resolve_cb(
                self._check_synergy_fn, "check_lineup_and_equip_synergy_fn"
            ),
            get_char_role_tags_fn=self._resolve_cb(self._get_char_role_tags_fn, "get_char_role_tags_fn"),
        )

    def _set_active_view_mode(self, mode: str) -> None:
        """更新当前视图模式，并保留切窗/隐藏前最后一个有效游戏场景供诊断上报使用。"""
        m = str(mode or "")
        self._active_view_mode = m
        if m not in ("", "hidden", "ready"):
            self._last_visible_view_mode = m

    def flush_pending_skill_pick_to_crowd(self, state: Optional[dict]) -> None:
        """将状态机确认的选技动作与最近一次 HUD 推荐评估对齐，写入脱敏 `skill_choice` 旁路事件。"""
        if not isinstance(state, dict):
            return
        pick = state.pop("_pending_skill_pick", None)
        if not isinstance(pick, dict):
            return
        try:
            evals = getattr(self, "_last_skill_evals", None) or []
            if not evals:
                return
            cid = int(pick.get("char_id") or 0)
            picked_sid = int(pick.get("picked_skill_id") or 0)
            eval_cid = int(getattr(self, "_last_skill_eval_char_id", 0) or 0)
            if cid <= 0 or picked_sid <= 0 or (eval_cid > 0 and eval_cid != cid):
                return
            by_id: dict[int, dict] = {}
            for item in evals:
                if not isinstance(item, dict):
                    continue
                sid = int(item.get("skill_id") or 0)
                if sid > 0 and sid not in by_id:
                    by_id[sid] = item
            if picked_sid not in by_id or len(by_id) < 2:
                return
            picked_item = by_id[picked_sid]
            top1_item = next(
                (x for x in evals if isinstance(x, dict) and int(x.get("rank") or 0) == 1),
                evals[0],
            )
            top1_sid = int(top1_item.get("skill_id") or 0)
            if top1_sid <= 0:
                return
            picked_rank = int(picked_item.get("rank") or 0)
            picked_style = str(picked_item.get("style_key") or "second").strip().lower()
            top1_style = str(top1_item.get("style_key") or "best").strip().lower()
            mode = str(picked_item.get("skill_mode") or "").strip().lower()
            if mode not in ("score", "combat"):
                cfg = self.hud_config if isinstance(getattr(self, "hud_config", None), dict) else {}
                mode = "combat" if str(cfg.get("skill_mode", "score")).strip().lower() == "combat" else "score"
            cand_ids = list(by_id.keys())[:6]
            mismatch_ids = [sid for sid, x in by_id.items() if str(x.get("style_key") or "") == "mismatch"]
            warn_ids = [sid for sid, x in by_id.items() if str(x.get("style_key") or "") == "warn"]
            is_override = (picked_rank > 1) or (picked_style in ("mismatch", "warn"))
            crowd_dict.append_crowd_event(state, {
                "type": "skill_choice",
                "main_char_id": cid,
                "round": int(pick.get("round") or state.get("round") or 0),
                "skill_mode": mode,
                "picked_skill_id": picked_sid,
                "picked_rank": max(1, min(6, picked_rank or 1)),
                "picked_style_key": picked_style,
                "top1_skill_id": top1_sid,
                "top1_style_key": top1_style,
                "cand_skill_ids": cand_ids,
                "cand_mismatch_ids": mismatch_ids,
                "cand_warn_ids": warn_ids,
                "is_override": is_override,
            })
        except Exception:
            pass

    def _consume_crowd_events(self, state: Optional[dict]) -> None:
        """在统一状态刷新入口静默消费 `_crowd_events` 并按需异步上报（异常全隔离，关闭时零入队零网络）。"""
        if not isinstance(state, dict):
            return
        self.flush_pending_skill_pick_to_crowd(state)
        raw_buf = state.get("_crowd_events")
        if not isinstance(raw_buf, list) or not raw_buf:
            return
        try:
            cfg = self.hud_config if isinstance(getattr(self, "hud_config", None), dict) else {}
            obs = crowd_dict.get_observer()
            obs.drain_state_events(state, hud_config=cfg)
            if bool(cfg.get("crowd_dict_enabled", False)) and obs.pending_count() > 0 and not obs.is_ingest_paused():
                obs.flush_async(hud_config=cfg)
        except Exception:
            pass

    @staticmethod
    def _should_hide_scene_immediately(prev_mode: str, state: dict) -> bool:
        """商店点击购买（切入 110 动画锁或遮挡弹窗）时 0ms 瞬隐，杜绝 80ms 防抖拖尾赖在购买动画上。"""
        if prev_mode != "store":
            return False
        if int(state.get("edu_state_id", 0) or 0) == 110:
            return True
        return not bool(state.get("store_open", False))

    def _invoke_scene_hidden(self, *, immediate: bool = False) -> None:
        if immediate:
            try:
                self._on_scene_hidden(immediate=True)
                return
            except TypeError:
                pass
        self._on_scene_hidden()

    def refresh_scene_overlay(self, state: dict) -> None:
        """根据游戏当前场景栈同步角标池、单行状态槽与过场自动隐身（完整对齐 14 种场景）。"""
        if getattr(self, "_closing", False) or state is None or getattr(self, "_in_scene_refresh", False):
            return
        self._in_scene_refresh = True
        try:
            self._last_state = state
            self._sync_profile_state_if_changed(state)
            self._consume_crowd_events(state)
            prev_mode = str(getattr(self, "_active_view_mode", "") or "")
            real_mode = self._compute_view_mode(state)
            mode = self._resolve_effective_view_mode(real_mode, state)
            self._set_active_view_mode(mode)

            if mode == "hidden":
                self._scene_suppressed_by_config = False
                self._invoke_scene_hidden(immediate=self._should_hide_scene_immediately(prev_mode, state))
                return

            if mode == "initactor":
                note_enabled = self._rec_enabled("note")
                self._scene_suppressed_by_config = not note_enabled
                self._on_scene_initactor(note_enabled)
                return

            if (
                mode in ("ycjm01", "ycjm02", "story_choice", "skill_choice", "store", "match_ready")
                or mode.startswith("weekend_")
            ):
                specs, trough_line = self._build_badges_for_mode(mode, state)
                if not specs and not trough_line:
                    self._scene_suppressed_by_config = True
                    self._on_scene_hidden()
                    return
                self._scene_suppressed_by_config = False
                self._on_scene_badges_ready(mode, state, specs, trough_line)
                return

            self._scene_suppressed_by_config = False
            self._on_scene_fallback(mode, state)
        finally:
            self._in_scene_refresh = False

    # ── 共享预判切屏状态机（ycjm01/weekend_main <-> ycjm02 零延迟同步） ──

    def _cancel_pred_timeout(self) -> None:
        job = getattr(self, "_pred_timeout_job", None)
        if job is not None:
            self._pred_timeout_job = None
            try:
                self._cancel_timer(job)
            except Exception as exc:
                storage_io.log_throttled_error("hud_controller.cancel_pred_timeout", exc)

    def _resolve_effective_view_mode(self, real_mode: str, state: Optional[dict] = None) -> str:
        tok = hud_badges.build_predictive_state_token(state if state is not None else self._last_state)
        eff = self._pred_view.resolve(real_mode, token=tok)
        if not self._pred_view.is_active():
            self._cancel_pred_timeout()
        return eff

    def _on_pred_timeout(self):
        self._pred_timeout_job = None
        if getattr(self, "_closing", False):
            return False
        if self._last_state is not None:
            self.refresh_scene_overlay(self._last_state)
        return False

    def _has_cached_train_advice_for(self, from_mode: str) -> bool:
        if from_mode == "ycjm01":
            return bool(self._last_turn_scored)
        if from_mode == "weekend_main":
            return bool(self._last_wk_adv and self._last_wk_adv.get("scored_sat_trains"))
        return False

    def _trigger_predictive_ycjm02(self, from_mode: str) -> None:
        if getattr(self, "_closing", False) or self._last_state is None:
            return
        if not self._has_cached_train_advice_for(from_mode):
            return
        tok = hud_badges.build_predictive_state_token(self._last_state)
        self._pred_view.arm(from_mode=from_mode, target_mode="ycjm02", token=tok)
        self._cancel_pred_timeout()
        if self._pred_view.timeout_sec is not None:
            timeout_ms = int(round(self._pred_view.timeout_sec * 1000)) + 30
            try:
                self._pred_timeout_job = self._schedule_timer_ms(timeout_ms, self._on_pred_timeout)
            except Exception:
                self._pred_timeout_job = None
        self.refresh_scene_overlay(self._last_state)

    def _trigger_predictive_train_back(self) -> None:
        if getattr(self, "_closing", False) or self._last_state is None:
            return
        tok = hud_badges.build_predictive_state_token(self._last_state)
        if self._pred_view.is_active() and self._pred_view.target_mode == "ycjm02":
            self._pred_view.clear()
            self._cancel_pred_timeout()
        else:
            back_target = (
                "weekend_main"
                if int(self._last_state.get("round_type", 1) or 1) == 2
                else "ycjm01"
            )
            self._pred_view.arm(from_mode="ycjm02", target_mode=back_target, token=tok)
            self._cancel_pred_timeout()
            if self._pred_view.timeout_sec is not None:
                timeout_ms = int(round(self._pred_view.timeout_sec * 1000)) + 30
                try:
                    self._pred_timeout_job = self._schedule_timer_ms(timeout_ms, self._on_pred_timeout)
                except Exception:
                    self._pred_timeout_job = None
        self.refresh_scene_overlay(self._last_state)

    def _trigger_predictive_weekend_outing(self) -> None:
        """带百目鬼周六在 weekend_main 点击右下「外出」时（游戏零日志），零延迟预切至 weekend_map。"""
        if getattr(self, "_closing", False) or self._last_state is None or not self._last_wk_adv:
            return
        tok = hud_badges.build_predictive_state_token(self._last_state)
        self._pred_view.arm(from_mode="weekend_main", target_mode="weekend_map", token=tok)
        self._cancel_pred_timeout()
        if self._pred_view.timeout_sec is not None:
            timeout_ms = int(round(self._pred_view.timeout_sec * 1000)) + 30
            try:
                self._pred_timeout_job = self._schedule_timer_ms(timeout_ms, self._on_pred_timeout)
            except Exception:
                self._pred_timeout_job = None
        self.refresh_scene_overlay(self._last_state)

    def _trigger_predictive_weekend_back(self, from_mode: str) -> None:
        """在公园/餐厅或带百目鬼周六大地图点击右上「返回」（游戏零日志）时，瞬间退回上一层。"""
        if getattr(self, "_closing", False) or self._last_state is None:
            return
        tok = hud_badges.build_predictive_state_token(self._last_state)
        if from_mode in ("weekend_park", "weekend_restaurant"):
            # 清空本地子场景缓存，确保退回大地图后逛商店再关商店也不会回弹进旧子场景
            self._last_state["travel_sub_scene"] = ""
            self._last_state["weekend_map_open"] = True
            self._pred_view.clear()
            self._cancel_pred_timeout()
        elif from_mode == "weekend_map" and (
            bool(self._last_state.get("weekend_train")) or bool(self._last_state.get("weekday_outing"))
        ):
            back_target = "ycjm01" if int(self._last_state.get("round_type", 1) or 1) == 1 else "weekend_main"
            if self._pred_view.is_active() and self._pred_view.target_mode == "weekend_map":
                self._pred_view.clear()
                self._cancel_pred_timeout()
            else:
                self._last_state["weekend_map_open"] = False
                self._last_state["travel_sub_scene"] = ""
                self._pred_view.arm(from_mode="weekend_map", target_mode=back_target, token=tok)
                self._cancel_pred_timeout()
        self.refresh_scene_overlay(self._last_state)

    # ── 共享跨入口实时跟拍 HUD 胶囊 + 远端新版/公告轻提示同步 ──

    REMOTE_UPDATE_NORMAL_TTL_SEC: float = 18.0
    REMOTE_NOTICE_TTL_SEC: float = 25.0

    def set_remote_update_banner(self, payload: Optional[dict]) -> None:
        """
        设置游戏内顶沿轻量新版/赛季公告状态（由控制台定时检查更新回调注入，零抢焦点）。
        payload 示例：
        - {"key": "update:v0.28.0", "kind": "update", "version": "v0.28.0", "urgency": "high", "hud_hint": "...", "size_text": "1.6 MB"}
        - {"key": "notice:...", "kind": "notice", "tag": "赛季快报", "hud_text": "...", "level": "info"}
        """
        if not isinstance(payload, dict) or not payload.get("kind"):
            self._remote_banner_state = None
            return
        key = str(payload.get("key") or "").strip()
        if key and key in self._remote_banner_dismissed_keys:
            self._remote_banner_state = None
            return
        self._remote_banner_state = dict(payload)

    def clear_remote_update_banner(self, dismiss_key: str = "") -> None:
        """隐藏当前游戏内新版/公告轻条；传入 dismiss_key 时本轮不再重复提示同一版本或公告。"""
        k = str(dismiss_key or "").strip()
        if k:
            self._remote_banner_dismissed_keys.add(k)
        self._remote_banner_state = None

    def _resolve_active_remote_banner_spec(self, now: Optional[float] = None) -> tuple[Optional[dict], Optional[dict]]:
        """
        若当前存在待展示的远端新版/赛季公告，返回 `(spec, banner_state)`；
        - `high` 级新版：在未升级且未被用户关闭前常驻游戏最顶沿轻条；
        - `normal` 级新版：游戏前台展示 18 秒后自动收起；
        - `notice` 远端公告：游戏前台展示 25 秒后自动收起（避免整局常驻碍眼）。
        """
        st = getattr(self, "_remote_banner_state", None)
        if not isinstance(st, dict) or not st:
            return None, None
        key = str(st.get("key") or "").strip()
        if key and key in getattr(self, "_remote_banner_dismissed_keys", ()):
            return None, None
        specs = hud_badges.build_remote_update_badge_specs(st)
        if not specs:
            return None, None
        kind = str(st.get("kind") or "").strip().lower()
        urgency = str(st.get("urgency") or "normal").strip().lower()
        ttl: Optional[float] = None
        if kind == "update":
            if urgency not in ("high", "urgent", "critical"):
                ttl = self.REMOTE_UPDATE_NORMAL_TTL_SEC
        elif kind == "notice":
            custom_ttl = st.get("ttl_sec")
            try:
                ttl = float(custom_ttl) if custom_ttl is not None and float(custom_ttl) > 0 else self.REMOTE_NOTICE_TTL_SEC
            except (TypeError, ValueError):
                ttl = self.REMOTE_NOTICE_TTL_SEC

        if ttl is not None and key:
            ts = time.monotonic() if now is None else float(now)
            shown_map = getattr(self, "_remote_banner_shown_since", None)
            if isinstance(shown_map, dict):
                first_ts = shown_map.get(key)
                if first_ts is None:
                    shown_map[key] = ts
                elif (ts - first_ts) >= ttl:
                    return None, None
        return specs[0], st

    def _sync_live_scan_overlay(
        self,
        game_hwnd: int = 0,
        rect: Optional[tuple[int, int, int, int]] = None,
        *,
        force: bool = False,
        raise_badge: bool = True,
    ) -> bool:
        """在游戏窗口顶部居中实时同步跨入口跟拍胶囊或远端新版/公告轻条（完全鼠标穿透）。"""
        if getattr(self, "_closing", False):
            self._hide_live_scan_badge()
            self._live_scan_sig = None
            return False

        self._sync_profile_state_if_changed(getattr(self, "_last_state", None))

        prev_bounds = (
            self._is_live_scan_badge_visible(),
            self._get_live_scan_badge_box(),
        )

        def _finish() -> bool:
            cur_bounds = (
                self._is_live_scan_badge_visible(),
                self._get_live_scan_badge_box(),
            )
            if cur_bounds != prev_bounds:
                self._on_live_scan_overlay_bounds_changed()
            return True

        try:
            scan_state = hud_badges.read_active_live_scan_hud_state()
        except Exception as exc:
            storage_io.log_throttled_error("hud_controller.read_live_scan_state", exc)
            scan_state = None

        scan_specs = hud_badges.build_live_scan_badge_specs(scan_state) if scan_state else []
        active_spec: Optional[dict] = None
        active_payload: Optional[dict] = None
        phase_tag: Any = None

        if scan_specs:
            active_spec = scan_specs[0]
            active_payload = scan_state
            phase_tag = scan_state.get("phase_state") if isinstance(scan_state, dict) else None
        else:
            # 仅在游戏前台允许展示时再开始计算公告/普通新版自动淡出计时，避免挂后台期间白白倒计时
            allowed_pre, eff_rect_pre = self._live_scan_overlay_allowed(game_hwnd, rect, force)
            if not allowed_pre or not eff_rect_pre:
                self._hide_live_scan_badge()
                return _finish()
            remote_spec, remote_state = self._resolve_active_remote_banner_spec()
            if remote_spec is not None:
                active_spec = remote_spec
                active_payload = remote_state
                phase_tag = remote_state.get("key") if isinstance(remote_state, dict) else "remote"
                sig = (
                    eff_rect_pre,
                    active_spec.get("style"),
                    active_spec.get("left"),
                    active_spec.get("right"),
                    phase_tag,
                )
                if force or sig != self._live_scan_sig or not self._is_live_scan_badge_visible():
                    self._show_live_scan_badge(active_spec, eff_rect_pre, active_payload or {})
                    self._live_scan_sig = sig
                if raise_badge:
                    self._raise_live_scan_badge_if_needed()
                return _finish()

        if active_spec is None:
            if self._live_scan_sig is not None or self._is_live_scan_badge_visible():
                self._hide_live_scan_badge()
                self._live_scan_sig = None
            return _finish()

        allowed, eff_rect = self._live_scan_overlay_allowed(game_hwnd, rect, force)
        if not allowed or not eff_rect:
            self._hide_live_scan_badge()
            return _finish()

        sig = (
            eff_rect,
            active_spec.get("style"),
            active_spec.get("left"),
            active_spec.get("right"),
            phase_tag,
        )
        if force or sig != self._live_scan_sig or not self._is_live_scan_badge_visible():
            self._show_live_scan_badge(active_spec, eff_rect, active_payload or {})
            self._live_scan_sig = sig
        if raise_badge:
            self._raise_live_scan_badge_if_needed()
        return _finish()

    # ── 共享五大场景 Pango 富文本渲染器 ──

    @staticmethod
    def _format_hud_tag_spans(tags: list, muted: bool = False) -> str:
        if not tags:
            return ""
        if muted:
            joined = " · ".join(html.escape(t) for t in tags[:2])
            return f"  <span foreground='#64748B'>{joined}</span>"
        spans = []
        for t in tags[:4]:
            esc = html.escape(t)
            if t.startswith(("⚠️", "🚨")):
                spans.append(f"<span foreground='#BE123C' weight='bold'>{esc}</span>")
            elif any(k in t for k in ("哨冲", "必爆", "满格爆气", "满彩")):
                spans.append(f"<span foreground='#B45309' weight='bold'>{esc}</span>")
            elif any(k in t for k in ("差1升", "50%爆", "冲3爆", "冲6爆", "冲9爆", "突破")):
                spans.append(f"<span foreground='#1D4ED8'>{esc}</span>")
            else:
                spans.append(f"<span foreground='#435370'>{esc}</span>")
        sep = "<span foreground='#94A3B8'> · </span>"
        return f"  {sep.join(spans)}"

    def render_skill_choice(self, state: dict, skill_evals: list) -> None:
        """渲染育成选技能三选一界面。"""
        self._last_state = state
        self._last_skill_evals = list(skill_evals or [])
        self._last_skill_eval_char_id = int(state.get("main_char_id") or 0)
        self._on_header_avatar_char(hud_badges.extract_active_char_id(state))
        role_fn = self._resolve_cb(self._get_char_role_tags_fn, "get_char_role_tags_fn")
        roles: list[str] = []
        if callable(role_fn):
            try:
                roles = sorted(role_fn(int(state.get("main_char_id") or 0)) - {"通用"})
            except Exception as exc:
                storage_io.log_throttled_error("hud_controller.render_skill_roles", exc)
        role_str = "/".join(roles) if roles else "通用"
        self._update_header(
            f"<span weight='bold' foreground='#1B5BFF'>★ 技能三选一 · 职责[{html.escape(role_str)}]</span>"
        )
        lines: list[str] = []
        try:
            stats_strip = hud_badges.format_six_stats_strip(state, dark_bg=False)
            if stats_strip:
                lines.append(
                    f"<span foreground='#435370' weight='bold'>◆ 当前六维</span>  {stats_strip}"
                )
        except Exception as exc:
            storage_io.log_throttled_error("hud_controller.format_six_stats", exc)

        slot_uncertain = any(bool(x.get("slot_uncertain") or x.get("is_unknown")) for x in self._last_skill_evals)
        slot_names = ("候选1", "候选2", "候选3") if slot_uncertain else ("左卡", "中卡", "右卡")
        show_sec = self._rec_enabled("secondary")
        for item in self._last_skill_evals[:3]:
            st_k = item.get("style_key", "second")
            if not show_sec and st_k == "second":
                continue
            s_idx = int(item.get("slot_idx", -1))
            s_lbl = slot_names[s_idx] if 0 <= s_idx < 3 else f"#{s_idx + 1}"
            btxt = html.escape(item.get("badge_text", ""))
            snm = html.escape(item.get("skill_name", ""))
            rsn = html.escape(item.get("reason", ""))
            color = (
                "#E03A12"
                if st_k == "best"
                else ("#BE123C" if st_k == "warn" else ("#B45309" if st_k == "mismatch" else ("#64748B" if st_k == "dup" else "#1B5BFF")))
            )
            lines.append(
                f"<span foreground='{color}' weight='bold'>{s_lbl} {btxt}</span>  "
                f"<span foreground='#101B33' weight='bold'>{snm}</span>  "
                f"<span foreground='#435370'>{rsn}</span>"
            )
        top_sk = next((x for x in self._last_skill_evals if x.get("rank") == 1), None)
        mini = (
            f"<span foreground='#1B5BFF' weight='bold'>★选技能</span>  "
            f"<span foreground='#E03A12' weight='bold'>{html.escape(top_sk['skill_name'])}</span>"
            if top_sk
            else "<span foreground='#1B5BFF' weight='bold'>★选技能</span>"
        )
        self._finish_rendered_scene(
            "\n".join(lines),
            mini_summary=mini,
            tip_markup="",
            refresh_state=state,
        )

    def render_story_choice(self, state: dict, ev_advice: dict) -> None:
        self._last_state = state
        self._last_story_adv = ev_advice
        self._on_header_avatar_char(hud_badges.extract_active_char_id(state))
        ev_title = html.escape(ev_advice["ev_name"])
        self._update_header(
            f"<span weight='bold' foreground='#1B5BFF'>★ {ev_title}</span>"
        )
        lines: list[str] = []
        tip_str = ""
        scored_opts = ev_advice.get("scored_options") or []
        show_sec = self._rec_enabled("secondary")
        if scored_opts:
            top_ev = scored_opts[0]["ev"]
            for i, item in enumerate(scored_opts[: (3 if show_sec else 1)]):
                t_esc = html.escape(item["title"])
                e_esc = html.escape(item["effects"])
                if i == 0:
                    lines.append(
                        f"<span foreground='#E03A12' weight='bold'>★ {t_esc}</span> "
                        f"<span foreground='#047857' weight='bold'>EV {item['ev']:.0f}</span>  "
                        f"<span foreground='#101B33'>{e_esc}</span>"
                    )
                else:
                    diff = top_ev - item["ev"]
                    badge = "◆" if i == 1 else "▸"
                    if diff >= 35:
                        lines.append(
                            f"<span foreground='#64748B'>{badge} {t_esc}  -{diff:.0f} EV  {e_esc}</span>"
                        )
                    else:
                        lines.append(
                            f"<span foreground='#1B5BFF' weight='bold'>{badge} {t_esc}</span> "
                            f"<span foreground='#526585'>-{diff:.0f} EV</span>  "
                            f"<span foreground='#334155'>{e_esc}</span>"
                        )
        else:
            for ol in ev_advice["opt_lines"]:
                lines.append(f"<span foreground='#101B33'>{html.escape(ol)}</span>")
            if ev_advice.get("recommendation"):
                tip_str = f"<span foreground='#B45309' weight='bold'>{html.escape(ev_advice['recommendation'])}</span>"
        first_rec_line = ev_advice["recommendation"].splitlines()[0]
        self._finish_rendered_scene(
            "\n".join(lines),
            mini_summary=(
                f"<span foreground='#1B5BFF' weight='bold'>★ {ev_title}</span> "
                f"<span foreground='#E03A12' weight='bold'>{html.escape(first_rec_line)}</span>"
            ),
            tip_markup=tip_str,
            refresh_state=state,
        )

    def _experimental_strategy_tip_markup(self) -> str:
        # 流派/实验版提示仅保留在桌面控制台选择流派时展示，游戏内 HUD 与训练流一视同仁保持清爽
        return ""

    def render_weekend_advice(self, state: dict, wk: dict) -> None:
        self._last_state = state
        self._last_wk_adv = wk
        self._on_header_avatar_char(hud_badges.extract_active_char_id(state))
        day_esc = html.escape(wk["day_tag"])
        has_wt = bool(wk.get("has_weekend_train") and wk.get("best_train_opt"))
        is_cont = bool(wk.get("is_gasha_continue"))
        is_wd_out = bool(wk.get("is_weekday_outing"))
        show_sec = self._rec_enabled("secondary")
        if is_cont:
            self._update_header(f"<span weight='bold' foreground='#9333EA'>🎰 {day_esc}</span>")
        elif has_wt or is_wd_out:
            self._update_header(f"<span weight='bold' foreground='#E03A12'>★ {day_esc}</span>")
        else:
            self._update_header(f"<span weight='bold' foreground='#7C3AED'>★ {day_esc}</span>")
        raw_best_c = wk.get("best_compact") or wk.get("headline", "")
        if not is_cont:
            raw_best_c = hud_badges.simplify_weekend_route_for_display(
                raw_best_c,
                wk.get("recommended_shop_buys"),
                catalog=self._resolve_cb(self._store_item_catalog, "store_item_catalog"),
                state=state,
                wk=wk,
                strip_emoji=False,
            )
        best_c = html.escape(raw_best_c)
        best_ev = float(wk.get("best_ev", 0.0))
        base_kg = float(wk.get("base_keep_gold_ev", 0.0) or 0.0)
        best_ev_disp = float(wk.get("net_best_ev", best_ev - base_kg))
        best_act = wk.get("best_act") or (8, 19)
        alt_raw = wk.get("alt_compact", "")
        if alt_raw and not is_cont:
            alt_raw = hud_badges.simplify_weekend_route_for_display(
                alt_raw,
                None,
                catalog=self._resolve_cb(self._store_item_catalog, "store_item_catalog"),
                state=state,
                wk=wk,
                strip_emoji=False,
            )

        if is_cont:
            # 连抽扭蛋专属紧凑视图：
            # - 若日志受 LockData 折叠未吐新 3 颗池 (gasha_pool_stale=True)，严禁展示上一轮旧蛋，改展示 4 色阶实时净收益与底仓指引；
            # - 收到新池明牌 (或点和歌刷新同步明牌) 后，直接铺出「买哪颗 vs 放弃留金」与全部 3 颗实时净收益。
            cont_stop = str(wk.get("gasha_continue_action", "")) == "stop"
            is_stale_pool = bool(wk.get("gasha_pool_stale"))
            head_fg = "#B45309" if cont_stop else "#E03A12"
            head_lbl = "🛑 建议停手" if cont_stop else ("🎰 连抽色阶参考" if is_stale_pool else "★ 继续购买")
            ev_pill = "" if is_stale_pool else f"<span foreground='#047857' weight='bold'>净{best_ev_disp:+.0f}</span>  "
            lines = [
                f"<span foreground='{head_fg}' weight='bold'>{head_lbl}</span> "
                f"{ev_pill}"
                f"<span foreground='#101B33' weight='bold'>{best_c}</span>"
            ]
            if is_stale_pool:
                tier_guides = wk.get("continue_tier_guides") or []
                if tier_guides:
                    parts_t = []
                    for tg in tier_guides[:4]:
                        t_lbl = html.escape(str(tg.get("label", "")))
                        t_p = int(tg.get("price", 0) or 0)
                        t_net = float(tg.get("net_ev", 0.0))
                        if not tg.get("can_buy"):
                            parts_t.append(f"<span foreground='#94A3B8'>{t_lbl}({t_p}金·不足)</span>")
                        elif tg.get("buy_ok"):
                            parts_t.append(f"<span foreground='#047857' weight='bold'>{t_lbl}({t_p}金·净{t_net:+.0f})</span>")
                        else:
                            parts_t.append(f"<span foreground='#64748B'>{t_lbl}({t_p}金·净{t_net:+.0f})</span>")
                    lines.append("  ·  ".join(parts_t[:2]))
                    if len(parts_t) > 2:
                        lines.append("  ·  ".join(parts_t[2:4]))
                lines.append(
                    "<span foreground='#64748B'>▸ 连抽新池被游戏锁包折叠，对照卡面品质选最高正净值；#82 笔记蛋必买</span>"
                )
            else:
                gold_now_c = int(state.get("gold", 0) or 0)
                g_sorted = sorted(
                    wk.get("scored_gashapon") or [],
                    key=lambda x: (
                        1 if gold_now_c >= int(x.get("price", 0) or 0) else 0,
                        float(x.get("continue_net_ev", x.get("net_ev", 0.0))),
                        float(x.get("ev", 0.0)),
                    ),
                    reverse=True,
                )
                for idx_g, g_it in enumerate(g_sorted[:3]):
                    can_b = gold_now_c >= int(g_it.get("price", 0) or 0)
                    c_net = float(g_it.get("continue_net_ev", g_it.get("net_ev", 0.0)))
                    g_tag = html.escape(f"#{g_it['idx']} {g_it.get('short_tag', '')} ({g_it['price']}金)")
                    if not can_b:
                        lines.append(f"<span foreground='#94A3B8'>○ {g_tag} · 金币不足</span>")
                    elif c_net > 0 and idx_g == 0 and not cont_stop:
                        lines.append(
                            f"<span foreground='#047857' weight='bold'>▸ {g_tag} · EV {g_it['ev']:.0f} · 净{c_net:+.0f}</span>"
                        )
                    elif c_net > 0:
                        lines.append(
                            f"<span foreground='#1B5BFF'>◆ {g_tag} · EV {g_it['ev']:.0f} · 净{c_net:+.0f}</span>"
                        )
                    else:
                        lines.append(
                            f"<span foreground='#64748B'>▸ {g_tag} · EV {g_it['ev']:.0f} · 净{c_net:+.0f}(不如留金)</span>"
                        )
        elif has_wt:
            tr_opt = wk["best_train_opt"]
            top_t = tr_opt["train_item"]
            t2_item = wk.get("second_train_item")
            out_opt = wk.get("best_outing_opt")
            out2_opt = wk.get("second_outing_opt")
            lines: list[str] = []
            if best_act[0] == 0:
                tag_html = self._format_hud_tag_spans(top_t.get("hud_tags") or [], muted=False)
                lines.append(
                    f"<span foreground='#E03A12' weight='bold'>★ 加训</span> "
                    f"<span foreground='#047857' weight='bold'>EV {best_ev_disp:.0f}</span>  "
                    f"<span foreground='#101B33' weight='bold'>{best_c}</span>{tag_html}"
                )
                if show_sec and t2_item:
                    diff_t2 = max(0.0, best_ev - float(t2_item.get("route_ev", t2_item["score"])))
                    ps_d2 = int(t2_item["cmd"].get("ps", 0))
                    ps_s2 = f"+{ps_d2}体" if ps_d2 > 0 else f"{ps_d2}体"
                    t2_esc = html.escape(f"【{t2_item['name']}】({ps_s2})")
                    tag_html_2 = self._format_hud_tag_spans(t2_item.get("hud_tags") or [], muted=(diff_t2 >= 35.0))
                    if diff_t2 >= 35.0:
                        lines.append(
                            f"<span foreground='#64748B'>◆ 次训  -{diff_t2:.0f} EV  {t2_esc}</span>{tag_html_2}"
                        )
                    else:
                        lines.append(
                            f"<span foreground='#1B5BFF' weight='bold'>◆ 次训</span> "
                            f"<span foreground='#526585'>-{diff_t2:.0f} EV</span>  "
                            f"<span foreground='#334155'>{t2_esc}</span>{tag_html_2}"
                        )
                if show_sec and out_opt:
                    diff_out = max(0.0, best_ev - float(out_opt["total_ev"]))
                    out_c = html.escape(out_opt["compact"])
                    if diff_out >= 35.0:
                        lines.append(f"<span foreground='#64748B'>▸ 外出  -{diff_out:.0f} EV  {out_c}</span>")
                    else:
                        lines.append(
                            f"<span foreground='#7C3AED' weight='bold'>▸ 外出</span> "
                            f"<span foreground='#6D28D9'>-{diff_out:.0f} EV</span>  "
                            f"<span foreground='#1E293B'>{out_c}</span>"
                        )
            else:
                lines.append(
                    f"<span foreground='#E03A12' weight='bold'>★ 外出</span> "
                    f"<span foreground='#047857' weight='bold'>EV {best_ev_disp:.0f}</span>  "
                    f"<span foreground='#101B33' weight='bold'>{best_c}</span>"
                )
                if show_sec:
                    diff_tr = max(0.0, best_ev - float(tr_opt["total_ev"]))
                    tr_c = html.escape(tr_opt["compact"])
                    tag_html_tr = self._format_hud_tag_spans(top_t.get("hud_tags") or [], muted=(diff_tr >= 35.0))
                    if diff_tr >= 35.0:
                        lines.append(
                            f"<span foreground='#64748B'>▸ 加训  -{diff_tr:.0f} EV  {tr_c}</span>{tag_html_tr}"
                        )
                    else:
                        lines.append(
                            f"<span foreground='#B45309' weight='bold'>▸ 加训</span> "
                            f"<span foreground='#9A3412'>-{diff_tr:.0f} EV</span>  "
                            f"<span foreground='#1E293B'>{tr_c}</span>{tag_html_tr}"
                        )
                    if out2_opt:
                        diff_o2 = max(0.0, best_ev - float(out2_opt["total_ev"]))
                        out2_c = html.escape(out2_opt["compact"])
                        if diff_o2 >= 35.0:
                            lines.append(
                                f"<span foreground='#64748B'>◆ 外出次选  -{diff_o2:.0f} EV  {out2_c}</span>"
                            )
                        else:
                            lines.append(
                                f"<span foreground='#1B5BFF' weight='bold'>◆ 外出次选</span> "
                                f"<span foreground='#526585'>-{diff_o2:.0f} EV</span>  "
                                f"<span foreground='#334155'>{out2_c}</span>"
                            )
        elif is_wd_out and wk.get("best_train_opt"):
            tr_opt_wd = wk["best_train_opt"]
            out_opt_wd = wk.get("best_outing_opt")
            out2_opt_wd = wk.get("second_outing_opt")
            lines = []
            if best_act[0] == 0:
                lines.append(
                    f"<span foreground='#E03A12' weight='bold'>★ 平日训练</span> "
                    f"<span foreground='#047857' weight='bold'>EV {best_ev_disp:.0f}</span>  "
                    f"<span foreground='#101B33' weight='bold'>{best_c}</span>"
                )
                if show_sec and out_opt_wd:
                    diff_out_w = max(0.0, best_ev - float(out_opt_wd["total_ev"]))
                    out_c_w = html.escape(out_opt_wd["compact"])
                    if diff_out_w >= 35.0:
                        lines.append(f"<span foreground='#64748B'>▸ 野上外出  -{diff_out_w:.0f} EV  {out_c_w}</span>")
                    else:
                        lines.append(
                            f"<span foreground='#7C3AED' weight='bold'>▸ 野上外出</span> "
                            f"<span foreground='#6D28D9'>-{diff_out_w:.0f} EV</span>  "
                            f"<span foreground='#1E293B'>{out_c_w}</span>"
                        )
            else:
                lines.append(
                    f"<span foreground='#7C3AED' weight='bold'>★ 野上外出</span> "
                    f"<span foreground='#047857' weight='bold'>EV {best_ev_disp:.0f}</span>  "
                    f"<span foreground='#101B33' weight='bold'>{best_c}</span>"
                )
                if show_sec:
                    diff_tr_w = max(0.0, best_ev - float(tr_opt_wd["total_ev"]))
                    tr_c_w = html.escape(tr_opt_wd["compact"])
                    if diff_tr_w >= 35.0:
                        lines.append(f"<span foreground='#64748B'>▸ 平日训练  -{diff_tr_w:.0f} EV  {tr_c_w}</span>")
                    else:
                        lines.append(
                            f"<span foreground='#B45309' weight='bold'>▸ 平日训练</span> "
                            f"<span foreground='#9A3412'>-{diff_tr_w:.0f} EV</span>  "
                            f"<span foreground='#1E293B'>{tr_c_w}</span>"
                        )
                    if out2_opt_wd:
                        diff_o2_w = max(0.0, best_ev - float(out2_opt_wd["total_ev"]))
                        out2_c_w = html.escape(out2_opt_wd["compact"])
                        if diff_o2_w >= 35.0:
                            lines.append(f"<span foreground='#64748B'>◆ 外出次选  -{diff_o2_w:.0f} EV  {out2_c_w}</span>")
                        else:
                            lines.append(
                                f"<span foreground='#1B5BFF' weight='bold'>◆ 外出次选</span> "
                                f"<span foreground='#526585'>-{diff_o2_w:.0f} EV</span>  "
                                f"<span foreground='#334155'>{out2_c_w}</span>"
                            )
        else:
            lines = [
                f"<span foreground='#E03A12' weight='bold'>★ 首选</span> "
                f"<span foreground='#047857' weight='bold'>EV {best_ev_disp:.0f}</span>  "
                f"<span foreground='#101B33' weight='bold'>{best_c}</span>"
            ]
            if show_sec and alt_raw:
                alt_c = html.escape(alt_raw)
                diff_ev = float(wk.get("alt_diff_ev", 0.0))
                if diff_ev >= 35.0:
                    lines.append(f"<span foreground='#64748B'>◆ 次选  -{diff_ev:.0f} EV  {alt_c}</span>")
                else:
                    lines.append(
                        f"<span foreground='#1B5BFF' weight='bold'>◆ 次选</span> "
                        f"<span foreground='#526585'>-{diff_ev:.0f} EV</span>  "
                        f"<span foreground='#334155'>{alt_c}</span>"
                    )

        tip_lines: list[str] = []
        note_egg_alert = wk.get("note_egg_alert")
        if note_egg_alert:
            ne_fg = "#BE185D" if note_egg_alert.get("can_buy") else "#C2410C"
            tip_lines.append(
                f"<span foreground='{ne_fg}' weight='bold'>{html.escape(note_egg_alert['text'])}</span>"
            )
        waka_adv = wk.get("waka_refresh_advice")
        if isinstance(waka_adv, dict) and waka_adv.get("available"):
            if waka_adv.get("recommend"):
                tip_lines.append(
                    f"<span foreground='#9333EA' weight='bold'>{html.escape(str(waka_adv.get('reason') or waka_adv.get('short_text') or ''))}</span>"
                )
            elif is_cont and wk.get("gasha_pool_stale") and waka_adv.get("reason"):
                tip_lines.append(
                    f"<span foreground='#7C3AED'>{html.escape(str(waka_adv['reason']))}</span>"
                )
        if has_wt and best_act[0] != 0 and wk.get("second_train_item"):
            t2_i = wk["second_train_item"]
            t2_raw = float(t2_i.get("route_ev", t2_i["score"]))
            t2_disp = float(t2_i.get("net_route_ev", t2_raw - base_kg))
            d_t2 = max(0.0, best_ev - t2_raw)
            tip_lines.append(
                f"<span foreground='#B45309'>▸ 次优加训：{html.escape(t2_i['name'])}(EV {t2_disp:.0f}, -{d_t2:.0f})</span>"
            )
        if wk.get("hud_lookahead"):
            tip_lines.append(
                f"<span foreground='#B45309' weight='bold'>{html.escape(wk['hud_lookahead'])}</span>"
            )
        shop_extra = [x for x in (wk.get("hud_free_tip", ""), wk.get("hud_shop_tip", "")) if x]
        if shop_extra and self._rec_enabled("shop"):
            tip_lines.append(
                "<span foreground='#0369A1'>"
                + "  ·  ".join(html.escape(x) for x in shop_extra)
                + "</span>"
            )
        g_list = wk.get("scored_gashapon") or []
        w_sum_tip = str(wk.get("gasha_weights_summary") or "")
        if w_sum_tip and (
            is_cont
            or is_wd_out
            or "扭蛋" in wk.get("best_compact", "")
            or "扭蛋" in alt_raw
            or wk.get("best_act") == (6, 17)
        ):
            spec_tag = " · ✨首轮全增强" if wk.get("gasha_is_special") else ""
            tip_lines.append(
                f"<span foreground='#7C3AED'>🎲 实时扭蛋池率：{html.escape(w_sum_tip)}{html.escape(spec_tag)}</span>"
            )
        if (
            not is_cont
            and len(g_list) > 1
            and (g_list[0]["ev"] - g_list[1]["ev"]) <= 12.0
            and ("扭蛋" in wk.get("best_compact", "") or "扭蛋" in alt_raw or wk.get("best_act") == (6, 17))
        ):
            tip_lines.append(
                f"<span foreground='#9333EA'>▸ 扭蛋近分同档：{html.escape(g_list[1]['short'])}</span>"
            )

        exp_tip = self._experimental_strategy_tip_markup()
        if exp_tip:
            tip_lines.append(exp_tip)

        mini_hdr = (
            f"<span foreground='#E03A12' weight='bold'>★{day_esc}</span>"
            if has_wt
            else f"<span foreground='#7C3AED' weight='bold'>★{day_esc}</span>"
        )
        ne_mini = (
            f"  <span foreground='#BE185D' weight='bold'>{html.escape(note_egg_alert['short_text'])}</span>"
            if note_egg_alert
            else ""
        )
        mini = f"{mini_hdr}  <span foreground='#047857' weight='bold'>{best_c}</span>{ne_mini}"
        self._finish_rendered_scene(
            "\n".join(lines),
            mini_summary=mini,
            tip_markup="\n".join(tip_lines),
            refresh_state=state,
        )

    def render_turn(
        self,
        state: dict,
        scored: list,
        extra_tip: str = "",
        weekday_outing_wk: Optional[dict] = None,
    ) -> None:
        self._last_state = state
        self._last_turn_scored = scored
        if weekday_outing_wk is not None:
            self._last_wk_adv = weekday_outing_wk
        self._on_header_avatar_char(hud_badges.extract_active_char_id(state))
        is_ext_mode = bool(scored) and all(
            isinstance(x, dict) and x.get("external_score") is not None for x in scored
        )
        official_scored = (
            sorted(scored, key=lambda x: float(x.get("score", 0.0)), reverse=True)
            if is_ext_mode
            else scored
        )
        show_shop = self._rec_enabled("shop")
        hdr_fn = self._resolve_cb(self._format_turn_header_fn, "format_hud_turn_header_fn")
        tips_fn = self._resolve_cb(self._format_weekday_tips_fn, "format_weekday_hud_tips_fn")
        try:
            hdr_str = (
                hdr_fn(state)
                if callable(hdr_fn)
                else f"<span weight='bold' foreground='#E03A12'>★ 第{state['round']:02d}/28训</span>"
            )
            tip_lines = (
                list(
                    hud_badges.call_with_optional_strategy(
                        tips_fn, state, official_scored, strategy=getattr(self, "strategy", None), include_shop=show_shop
                    )
                    or []
                )
                if callable(tips_fn)
                else []
            )
        except Exception as exc:
            storage_io.log_throttled_error("hud_controller.render_turn_header", exc)
            hdr_str = f"<span weight='bold' foreground='#E03A12'>★ 第{state['round']:02d}/28训</span>"
            tip_lines = []

        self._update_header(hdr_str)

        lines: list[str] = []
        top_ev = official_scored[0]["score"] if official_scored else 0.0
        show_sec = self._rec_enabled("secondary")
        wd_out_active = bool(isinstance(weekday_outing_wk, dict) and weekday_outing_wk.get("is_weekday_outing"))
        wd_out_act = (weekday_outing_wk.get("best_act") or (0, 0)) if wd_out_active else (0, 0)
        wd_out_wins = bool(wd_out_active and wd_out_act[0] > 0)
        ext_ordered: list = []
        if is_ext_mode:
            ext_ordered = sorted(
                scored,
                key=lambda x: (
                    0 if x.get("external_is_best") else 1,
                    int(x.get("external_rank", 99)),
                    -float(x.get("external_score", 0.0)),
                    int(x.get("idx", 0)),
                ),
            )
        if wd_out_wins:
            out_c_top = html.escape(str(weekday_outing_wk.get("best_compact") or "野上额外出行"))
            wd_net_top = float(weekday_outing_wk.get("net_best_ev", 0.0))
            lines.append(
                f"<span foreground='#7C3AED' weight='bold'>★ 🌴野上外出</span> "
                f"<span foreground='#047857' weight='bold'>EV {wd_net_top:.0f}</span>  "
                f"<span foreground='#101B33' weight='bold'>{out_c_top}</span>"
            )
            if show_sec and official_scored:
                best_tr0 = official_scored[0]
                diff_tr0 = max(0.0, wd_net_top - float(best_tr0["score"]))
                name_tr0 = html.escape(best_tr0["name"])
                tag_tr0 = self._format_hud_tag_spans(best_tr0.get("hud_tags") or [], muted=(diff_tr0 >= 35.0))
                if diff_tr0 >= 35.0:
                    lines.append(
                        f"<span foreground='#64748B'>◆ 平日训练 {name_tr0}  -{diff_tr0:.0f} EV</span>{tag_tr0}"
                    )
                else:
                    lines.append(
                        f"<span foreground='#B45309' weight='bold'>◆ 平日训练 {name_tr0}</span> "
                        f"<span foreground='#526585'>-{diff_tr0:.0f} EV</span>{tag_tr0}"
                    )
        elif is_ext_mode and ext_ordered:
            for i, item in enumerate(ext_ordered[: (3 if show_sec else 1)]):
                name_esc = html.escape(item["name"])
                ext_s = float(item.get("external_score", 0.0) or 0.0)
                if abs(ext_s) < 0.05:
                    ext_s = 0.0
                ext_rk = int(item.get("external_rank", i + 1) or (i + 1))
                ext_tag = str(item.get("external_tag") or "").strip()
                fr_val = int(((item.get("cmd") or {}).get("fail_rate", 0)) or 0)
                fail_sfx = (
                    f" <span foreground='#D97706'>失败{fr_val}%</span>"
                    if (fr_val > 0 and ("失败" not in ext_tag or i > 0) and (f"{fr_val}%" not in ext_tag or i > 0))
                    else ""
                )
                if i == 0:
                    tag_sfx = (
                        f" <span foreground='#526585'>· {html.escape(ext_tag)}</span>"
                        if ext_tag
                        else ""
                    )
                    lines.append(
                        f"<span foreground='#E03A12' weight='bold'>★ {name_esc}</span> "
                        f"<span foreground='#047857' weight='bold'>{ext_s:.1f}</span>"
                        f"{tag_sfx}{fail_sfx}"
                    )
                else:
                    lines.append(
                        f"<span foreground='#1B5BFF' weight='bold'>◆ {name_esc}</span> "
                        f"<span foreground='#526585'>#{ext_rk} {ext_s:.1f}</span>"
                        f"{fail_sfx}"
                    )
            ext_model = str(ext_ordered[0].get("external_model") or "").strip()
            if ext_model:
                tip_lines.append(f"<span foreground='#64748B'>本机评分：{html.escape(ext_model)}</span>")
        else:
            for i, item in enumerate(scored[: (2 if show_sec else 1)]):
                name_esc = html.escape(item["name"])
                tags = item.get("hud_tags") or []
                if i == 0:
                    tag_html = self._format_hud_tag_spans(tags, muted=False)
                    lines.append(
                        f"<span foreground='#E03A12' weight='bold'>★ {name_esc}</span> "
                        f"<span foreground='#047857' weight='bold'>EV {item['score']:.0f}</span>"
                        f"{tag_html}"
                    )
                else:
                    diff = top_ev - item["score"]
                    if diff >= 35.0:
                        tag_html = self._format_hud_tag_spans(tags, muted=True)
                        lines.append(
                            f"<span foreground='#64748B'>◆ {name_esc}  -{diff:.0f} EV</span>{tag_html}"
                        )
                    else:
                        tag_html = self._format_hud_tag_spans(tags, muted=False)
                        lines.append(
                            f"<span foreground='#1B5BFF' weight='bold'>◆ {name_esc}</span> "
                            f"<span foreground='#526585'>-{diff:.0f} EV</span>"
                            f"{tag_html}"
                        )

        if extra_tip and show_shop:
            tip_lines.append(f"<span foreground='#0369A1'>{html.escape(extra_tip)}</span>")

        if wd_out_active:
            out_opt_wd = weekday_outing_wk.get("best_outing_opt")
            wd_best_net = float(weekday_outing_wk.get("net_best_ev", 0.0))
            ng_cmp = weekday_outing_wk.get("nogami_comparison") or {}
            g_gap = int(ng_cmp.get("gold_gap_to_bench", 0) or 0)
            g_bench = int(ng_cmp.get("gold_benchmark", 360) or 360)
            bench_sfx = f"（距{g_bench}金基准差{g_gap}金）" if g_gap > 0 else f"（已达{g_bench}金满弹药）"
            if wd_out_wins:
                out_c_wd = html.escape(str(weekday_outing_wk.get("best_compact") or "野上额外出行"))
                diff_vs_tr = max(0.0, wd_best_net - float(top_ev))
                tip_lines.insert(
                    0,
                    f"<span foreground='#7C3AED' weight='bold'>🌴 野上额外出行更优(+{diff_vs_tr:.0f} EV)：{out_c_wd}{html.escape(bench_sfx)}</span>",
                )
            elif out_opt_wd:
                out_c_wd = html.escape(str(out_opt_wd.get("compact") or "外出看扭蛋池"))
                out_net_wd = float(out_opt_wd.get("net_total_ev", 0.0))
                diff_out_wd = max(0.0, float(top_ev) - out_net_wd)
                tip_lines.insert(
                    0,
                    f"<span foreground='#7C3AED'>🌴 野上可额外出行：-{diff_out_wd:.0f} EV · {out_c_wd}{html.escape(bench_sfx)}</span>",
                )
            w_sum_wd = str(weekday_outing_wk.get("gasha_weights_summary") or "")
            if w_sum_wd:
                tip_lines.append(f"<span foreground='#64748B'>🎲 扭蛋池率：{html.escape(w_sum_wd)}</span>")

        exp_tip = self._experimental_strategy_tip_markup()
        if exp_tip:
            tip_lines.append(exp_tip)

        if wd_out_wins:
            out_mini = html.escape(str(weekday_outing_wk.get("best_compact") or "野上外出"))
            mini = (
                f"<span foreground='#7C3AED' weight='bold'>★{state['round']:02d}训·野上外出</span>  "
                f"<span foreground='#047857' weight='bold'>{out_mini} (EV {float(weekday_outing_wk.get('net_best_ev', 0.0)):.0f})</span>"
            )
        elif is_ext_mode and ext_ordered:
            best_m = ext_ordered[0]
            ext_m_s = float(best_m.get("external_score", 0.0) or 0.0)
            if abs(ext_m_s) < 0.05:
                ext_m_s = 0.0
            mini = (
                f"<span foreground='#1B5BFF' weight='bold'>★{state['round']:02d}训</span>  "
                f"<span foreground='#E03A12' weight='bold'>{html.escape(best_m['name'])} ({ext_m_s:.1f})</span>"
            )
        elif scored:
            best = scored[0]
            mini = (
                f"<span foreground='#1B5BFF' weight='bold'>★{state['round']:02d}训</span>  "
                f"<span foreground='#E03A12' weight='bold'>{html.escape(best['name'])} (EV {best['score']:.0f})</span>"
            )
        else:
            mini = f"<span foreground='#1B5BFF' weight='bold'>★{state['round']:02d}训</span>"
        trough_s = self._build_weekday_trough_line(state, official_scored, include_shop=show_shop)
        self._finish_rendered_scene(
            "\n".join(lines),
            mini_summary=mini,
            tip_markup="\n".join(tip_lines),
            trough_summary=trough_s,
            refresh_state=state,
        )

    def render_note_selection(
        self,
        adv: dict,
        scan_badge: str = "",
        scan_status_line: str = "",
    ) -> None:
        self._last_note_adv = adv
        self._last_note_scan_badge = str(scan_badge or "")
        self._last_note_scan_status = str(scan_status_line or "")
        if not self._on_note_selection_before_render(adv, scan_badge, scan_status_line):
            return
        c = adv["character"]
        self._on_header_avatar_char(c.get("id"))
        cname = html.escape(c.get("short_name", ""))
        pos = html.escape(c.get("best_pos", ""))
        hdr = self._build_note_selection_header(cname, pos, scan_badge)
        self._update_header(hdr)
        note_fn = self._resolve_cb(self.format_note_markup, "format_character_note_advice_hud_markup_fn")
        markup = note_fn(adv, scan_status_line=scan_status_line) if callable(note_fn) else ""
        pregame_card = adv.get("pregame_card")
        self._last_pregame_card = dict(pregame_card) if isinstance(pregame_card, dict) else None
        equip_items = adv.get("equip_icon_items") or []
        if equip_items and getattr(self, "_append_equip_summary_to_note_markup", False):
            eq_names = " · ".join(
                html.escape(str(it.get("label") or it.get("name", "")[:4]))
                for it in equip_items[:5]
                if (it.get("label") or it.get("name"))
            )
            if eq_names:
                markup = f"{markup}\n<span foreground='#B45309' weight='bold'>◆ 本命器材</span>  <span foreground='#101B33'>{eq_names}</span>"
        top_b = adv["borrow_combos"][0] if adv.get("borrow_combos") else None
        top_o = adv["pure_own_combos"][0] if adv.get("pure_own_combos") else None
        if top_b:
            b_row0 = (pregame_card.get("rows") or [{}])[0] if isinstance(pregame_card, dict) else {}
            b_src = str(b_row0.get("borrow_source") or "") if isinstance(b_row0, dict) else ""
            if b_src == "协":
                b_lbl = "协借"
            elif b_src == "友":
                b_lbl = "友借"
            elif b_src == "友·协":
                b_lbl = "友协借"
            else:
                b_lbl = "借"
            mini = (
                f"<span foreground='#1B5BFF' weight='bold'>★{cname}</span>  "
                f"<span foreground='#E03A12' weight='bold'>{b_lbl}:{html.escape(top_b['note1']['actor_name'])}+{html.escape(top_b['note2']['actor_name'])}({top_b['total_compat']}·{html.escape(top_b['rank_name'])})</span>"
            )
        elif top_o:
            mini = (
                f"<span foreground='#1B5BFF' weight='bold'>★{cname}</span>  "
                f"<span foreground='#1B5BFF' weight='bold'>自:{html.escape(top_o['note1']['actor_name'])}+{html.escape(top_o['note2']['actor_name'])}({top_o['total_compat']}·{html.escape(top_o['rank_name'])})</span>"
            )
        else:
            mini = f"<span foreground='#1B5BFF' weight='bold'>★{cname} 配装推荐</span>"
        self._finish_rendered_scene(
            markup,
            mini_summary=mini,
            equip_icons=equip_items,
            tip_markup=adv.get("hud_tip_markup", ""),
            trough_summary=hdr,
            refresh_state=None,
        )
