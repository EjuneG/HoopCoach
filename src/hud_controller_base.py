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
import os
import sys
from typing import Any, Callable, Optional

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    import game_constants
    import hud_badges
    import storage_io
except ImportError:  # pragma: no cover
    from src import game_constants, hud_badges, storage_io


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
        self._check_synergy_fn = check_synergy_fn
        self._get_char_role_tags_fn = get_char_role_tags_fn
        self._store_item_catalog = store_item_catalog

        self._last_state: Optional[dict] = None
        self._last_turn_scored: Optional[list] = None
        self._last_wk_adv: Optional[dict] = None
        self._last_story_adv: Optional[dict] = None
        self._last_skill_evals: Optional[list] = None
        self._last_note_adv: Optional[dict] = None
        self._last_note_scan_badge: str = ""
        self._last_note_scan_status: str = ""

        self._active_view_mode: str = "ready"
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

    def _on_scene_hidden(self) -> None:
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

    def _on_note_selection_before_render(self, adv: dict, scan_badge: str, scan_status_line: str) -> bool:
        """返回 False 时中止后续笔记渲染（例如用户关闭了开局选人推荐开关）。"""
        return True

    def _build_note_selection_header(self, cname: str, pos: str, scan_badge: str) -> str:
        badge_html = f"  <span foreground='#4ade80'>{html.escape(scan_badge)}</span>" if scan_badge else ""
        return (
            f"<span weight='bold' foreground='#38bdf8'>📒 选人配装</span>  "
            f"<span foreground='#f8fafc' weight='bold'>{cname}</span>"
            f"<span foreground='#94a3b8'>({pos})</span>"
            f"{badge_html}"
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

    def set_hud_config(self, new_cfg: dict, state: Optional[dict] = None) -> None:
        self.hud_config = dict(new_cfg or {})
        self._on_hud_config_applied(self.hud_config)
        if self._active_view_mode == "initactor" and self._last_note_adv:
            self.render_note_selection(
                self._last_note_adv,
                getattr(self, "_last_note_scan_badge", ""),
                getattr(self, "_last_note_scan_status", ""),
            )
            return
        st = state or self._last_state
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
        )

    def _build_badges_for_mode(self, mode: str, state: dict) -> tuple[list[dict], str]:
        return hud_badges.build_badges_for_mode(
            mode,
            state,
            hud_config=self.hud_config,
            anchors=self.anchors,
            strategy=self.strategy,
            last_turn_scored=self._last_turn_scored,
            last_wk_adv=self._last_wk_adv,
            last_story_adv=self._last_story_adv,
            last_skill_evals=self._last_skill_evals,
            stat_names=self.stat_names,
            store_item_catalog=self._resolve_cb(self._store_item_catalog, "store_item_catalog"),
            extract_weekday_shop_badge_fn=self._resolve_cb(
                self._extract_weekday_shop_badge_fn, "extract_weekday_shop_badge_fn"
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

    def refresh_scene_overlay(self, state: dict) -> None:
        """根据游戏当前场景栈同步角标池、单行状态槽与过场自动隐身（完整对齐 14 种场景）。"""
        if getattr(self, "_closing", False) or state is None or getattr(self, "_in_scene_refresh", False):
            return
        self._in_scene_refresh = True
        try:
            self._last_state = state
            real_mode = self._compute_view_mode(state)
            mode = self._resolve_effective_view_mode(real_mode, state)
            self._active_view_mode = mode

            if mode == "hidden":
                self._scene_suppressed_by_config = False
                self._on_scene_hidden()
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

    # ── 共享跨入口实时跟拍 HUD 胶囊同步 ──

    def _sync_live_scan_overlay(
        self,
        game_hwnd: int = 0,
        rect: Optional[tuple[int, int, int, int]] = None,
        *,
        force: bool = False,
    ) -> bool:
        """在游戏窗口顶部居中实时同步跨入口跟拍胶囊（完全鼠标穿透）。"""
        if getattr(self, "_closing", False):
            self._hide_live_scan_badge()
            self._live_scan_sig = None
            return False

        try:
            scan_state = hud_badges.read_active_live_scan_hud_state()
        except Exception as exc:
            storage_io.log_throttled_error("hud_controller.read_live_scan_state", exc)
            scan_state = None

        if not scan_state:
            if self._live_scan_sig is not None or self._is_live_scan_badge_visible():
                self._hide_live_scan_badge()
                self._live_scan_sig = None
            return True

        allowed, eff_rect = self._live_scan_overlay_allowed(game_hwnd, rect, force)
        if not allowed or not eff_rect:
            self._hide_live_scan_badge()
            return True

        specs = hud_badges.build_live_scan_badge_specs(scan_state)
        if not specs:
            self._hide_live_scan_badge()
            self._live_scan_sig = None
            return True

        sp = specs[0]
        sig = (
            eff_rect,
            sp.get("style"),
            sp.get("left"),
            sp.get("right"),
            scan_state.get("phase_state"),
        )
        if force or sig != self._live_scan_sig or not self._is_live_scan_badge_visible():
            self._show_live_scan_badge(sp, eff_rect, scan_state)
            self._live_scan_sig = sig
        self._raise_live_scan_badge_if_needed()
        return True

    # ── 共享五大场景 Pango 富文本渲染器 ──

    @staticmethod
    def _format_hud_tag_spans(tags: list, muted: bool = False) -> str:
        if not tags:
            return ""
        if muted:
            joined = " · ".join(html.escape(t) for t in tags[:2])
            return f"  <span foreground='#64748b'>{joined}</span>"
        spans = []
        for t in tags[:4]:
            esc = html.escape(t)
            if t.startswith(("⚠️", "🚨")):
                spans.append(f"<span foreground='#fca5a5'>{esc}</span>")
            elif any(k in t for k in ("哨冲", "必爆", "满格爆气", "满彩")):
                spans.append(f"<span foreground='#fde047'>{esc}</span>")
            elif any(k in t for k in ("差1升", "50%爆", "冲3爆", "冲6爆", "冲9爆", "突破")):
                spans.append(f"<span foreground='#93c5fd'>{esc}</span>")
            else:
                spans.append(f"<span foreground='#cbd5e1'>{esc}</span>")
        sep = "<span foreground='#475569'> · </span>"
        return f"  {sep.join(spans)}"

    def render_skill_choice(self, state: dict, skill_evals: list) -> None:
        """渲染育成选技能三选一界面。"""
        self._last_state = state
        self._last_skill_evals = list(skill_evals or [])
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
            f"<span weight='bold' foreground='#38bdf8'>🎯 技能三选一 · 职责[{html.escape(role_str)}]</span>"
        )
        lines: list[str] = []
        try:
            stats_strip = hud_badges.format_six_stats_strip(state, dark_bg=True)
            if stats_strip:
                lines.append(
                    f"<span foreground='#94a3b8' weight='bold'>📊 当前六维</span>  {stats_strip}"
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
                "#4ade80"
                if st_k == "best"
                else ("#fca5a5" if st_k == "warn" else ("#94a3b8" if st_k == "dup" else "#7dd3fc"))
            )
            lines.append(
                f"<span foreground='{color}' weight='bold'>{s_lbl} {btxt}</span>  "
                f"<span foreground='#f8fafc' weight='bold'>{snm}</span>  "
                f"<span foreground='#cbd5e1'>{rsn}</span>"
            )
        top_sk = next((x for x in self._last_skill_evals if x.get("rank") == 1), None)
        mini = (
            f"<span foreground='#38bdf8' weight='bold'>🎯选技能</span>  "
            f"<span foreground='#4ade80' weight='bold'>{html.escape(top_sk['skill_name'])}</span>"
            if top_sk
            else "<span foreground='#38bdf8' weight='bold'>🎯选技能</span>"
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
            f"<span weight='bold' foreground='#38bdf8'>📖 {ev_title}</span>"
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
                        f"<span foreground='#4ade80' weight='bold'>👑 {t_esc}</span> "
                        f"<span foreground='#86efac'>EV {item['ev']:.0f}</span>  "
                        f"<span foreground='#e2e8f0'>{e_esc}</span>"
                    )
                else:
                    diff = top_ev - item["ev"]
                    badge = "🥈" if i == 1 else "🥉"
                    if diff >= 35:
                        lines.append(
                            f"<span foreground='#64748b'>{badge} {t_esc}  -{diff:.0f} EV  {e_esc}</span>"
                        )
                    else:
                        lines.append(
                            f"<span foreground='#38bdf8' weight='bold'>{badge} {t_esc}</span> "
                            f"<span foreground='#94a3b8'>-{diff:.0f} EV</span>  "
                            f"<span foreground='#cbd5e1'>{e_esc}</span>"
                        )
        else:
            for ol in ev_advice["opt_lines"]:
                lines.append(f"<span foreground='#e2e8f0'>{html.escape(ol)}</span>")
            if ev_advice.get("recommendation"):
                tip_str = f"<span foreground='#fde047'>{html.escape(ev_advice['recommendation'])}</span>"
        first_rec_line = ev_advice["recommendation"].splitlines()[0]
        self._finish_rendered_scene(
            "\n".join(lines),
            mini_summary=(
                f"<span foreground='#38bdf8' weight='bold'>📖 {ev_title}</span> "
                f"<span foreground='#4ade80' weight='bold'>{html.escape(first_rec_line)}</span>"
            ),
            tip_markup=tip_str,
            refresh_state=state,
        )

    def render_weekend_advice(self, state: dict, wk: dict) -> None:
        self._last_state = state
        self._last_wk_adv = wk
        self._on_header_avatar_char(hud_badges.extract_active_char_id(state))
        day_esc = html.escape(wk["day_tag"])
        has_wt = bool(wk.get("has_weekend_train") and wk.get("best_train_opt"))
        show_sec = self._rec_enabled("secondary")
        if has_wt:
            self._update_header(f"<span weight='bold' foreground='#fbbf24'>⚡ {day_esc}</span>")
        else:
            self._update_header(f"<span weight='bold' foreground='#c084fc'>🌴 {day_esc}</span>")
        best_c = html.escape(wk.get("best_compact") or wk.get("headline", ""))
        best_ev = float(wk.get("best_ev", 0.0))
        best_act = wk.get("best_act") or (8, 19)
        alt_raw = wk.get("alt_compact", "")

        if has_wt:
            tr_opt = wk["best_train_opt"]
            top_t = tr_opt["train_item"]
            t2_item = wk.get("second_train_item")
            out_opt = wk.get("best_outing_opt")
            out2_opt = wk.get("second_outing_opt")
            lines: list[str] = []
            if best_act[0] == 0:
                tag_html = self._format_hud_tag_spans(top_t.get("hud_tags") or [], muted=False)
                lines.append(
                    f"<span foreground='#4ade80' weight='bold'>👑 加训</span> "
                    f"<span foreground='#86efac'>EV {best_ev:.0f}</span>  "
                    f"<span foreground='#f8fafc' weight='bold'>{best_c}</span>{tag_html}"
                )
                if show_sec and t2_item:
                    diff_t2 = max(0.0, best_ev - float(t2_item.get("route_ev", t2_item["score"])))
                    ps_d2 = int(t2_item["cmd"].get("ps", 0))
                    ps_s2 = f"+{ps_d2}体" if ps_d2 > 0 else f"{ps_d2}体"
                    t2_esc = html.escape(f"🏋️【{t2_item['name']}】({ps_s2})")
                    tag_html_2 = self._format_hud_tag_spans(t2_item.get("hud_tags") or [], muted=(diff_t2 >= 35.0))
                    if diff_t2 >= 35.0:
                        lines.append(
                            f"<span foreground='#64748b'>🥈 次训  -{diff_t2:.0f} EV  {t2_esc}</span>{tag_html_2}"
                        )
                    else:
                        lines.append(
                            f"<span foreground='#38bdf8' weight='bold'>🥈 次训</span> "
                            f"<span foreground='#94a3b8'>-{diff_t2:.0f} EV</span>  "
                            f"<span foreground='#cbd5e1'>{t2_esc}</span>{tag_html_2}"
                        )
                if show_sec and out_opt:
                    diff_out = max(0.0, best_ev - float(out_opt["total_ev"]))
                    out_c = html.escape(out_opt["compact"])
                    if diff_out >= 35.0:
                        lines.append(f"<span foreground='#94a3b8'>🌴 外出  -{diff_out:.0f} EV  {out_c}</span>")
                    else:
                        lines.append(
                            f"<span foreground='#c084fc' weight='bold'>🌴 外出</span> "
                            f"<span foreground='#d8b4fe'>-{diff_out:.0f} EV</span>  "
                            f"<span foreground='#e2e8f0'>{out_c}</span>"
                        )
            else:
                lines.append(
                    f"<span foreground='#4ade80' weight='bold'>👑 外出</span> "
                    f"<span foreground='#86efac'>EV {best_ev:.0f}</span>  "
                    f"<span foreground='#f8fafc' weight='bold'>{best_c}</span>"
                )
                if show_sec:
                    diff_tr = max(0.0, best_ev - float(tr_opt["total_ev"]))
                    tr_c = html.escape(tr_opt["compact"])
                    tag_html_tr = self._format_hud_tag_spans(top_t.get("hud_tags") or [], muted=(diff_tr >= 35.0))
                    if diff_tr >= 35.0:
                        lines.append(
                            f"<span foreground='#94a3b8'>🏋️ 加训  -{diff_tr:.0f} EV  {tr_c}</span>{tag_html_tr}"
                        )
                    else:
                        lines.append(
                            f"<span foreground='#fbbf24' weight='bold'>🏋️ 加训</span> "
                            f"<span foreground='#fde68a'>-{diff_tr:.0f} EV</span>  "
                            f"<span foreground='#e2e8f0'>{tr_c}</span>{tag_html_tr}"
                        )
                    if out2_opt:
                        diff_o2 = max(0.0, best_ev - float(out2_opt["total_ev"]))
                        out2_c = html.escape(out2_opt["compact"])
                        if diff_o2 >= 35.0:
                            lines.append(
                                f"<span foreground='#64748b'>🥈 外出次选  -{diff_o2:.0f} EV  {out2_c}</span>"
                            )
                        else:
                            lines.append(
                                f"<span foreground='#38bdf8' weight='bold'>🥈 外出次选</span> "
                                f"<span foreground='#94a3b8'>-{diff_o2:.0f} EV</span>  "
                                f"<span foreground='#cbd5e1'>{out2_c}</span>"
                            )
        else:
            lines = [
                f"<span foreground='#4ade80' weight='bold'>👑 首选</span> "
                f"<span foreground='#86efac'>EV {best_ev:.0f}</span>  "
                f"<span foreground='#f8fafc' weight='bold'>{best_c}</span>"
            ]
            if show_sec and alt_raw:
                alt_c = html.escape(alt_raw)
                diff_ev = float(wk.get("alt_diff_ev", 0.0))
                if diff_ev >= 35.0:
                    lines.append(f"<span foreground='#64748b'>🥈 次选  -{diff_ev:.0f} EV  {alt_c}</span>")
                else:
                    lines.append(
                        f"<span foreground='#38bdf8' weight='bold'>🥈 次选</span> "
                        f"<span foreground='#94a3b8'>-{diff_ev:.0f} EV</span>  "
                        f"<span foreground='#cbd5e1'>{alt_c}</span>"
                    )

        tip_lines: list[str] = []
        note_egg_alert = wk.get("note_egg_alert")
        if note_egg_alert:
            ne_fg = "#f472b6" if note_egg_alert.get("can_buy") else "#fb923c"
            tip_lines.append(
                f"<span foreground='{ne_fg}' weight='bold'>{html.escape(note_egg_alert['text'])}</span>"
            )
        if has_wt and best_act[0] != 0 and wk.get("second_train_item"):
            t2_i = wk["second_train_item"]
            d_t2 = max(0.0, best_ev - float(t2_i.get("route_ev", t2_i["score"])))
            tip_lines.append(
                f"<span foreground='#fde68a'>🏋️ 次优加训：{html.escape(t2_i['name'])}(EV {t2_i.get('route_ev', t2_i['score']):.0f}, -{d_t2:.0f})</span>"
            )
        if wk.get("hud_lookahead"):
            tip_lines.append(
                f"<span foreground='#fcd34d' weight='bold'>{html.escape(wk['hud_lookahead'])}</span>"
            )
        shop_extra = [x for x in (wk.get("hud_free_tip", ""), wk.get("hud_shop_tip", "")) if x]
        if shop_extra and self._rec_enabled("shop"):
            tip_lines.append(
                "<span foreground='#7dd3fc'>"
                + "  ·  ".join(html.escape(x) for x in shop_extra)
                + "</span>"
            )
        g_list = wk.get("scored_gashapon") or []
        if (
            len(g_list) > 1
            and (g_list[0]["ev"] - g_list[1]["ev"]) <= 12.0
            and ("扭蛋" in wk.get("best_compact", "") or "扭蛋" in alt_raw or wk.get("best_act") == (6, 17))
        ):
            tip_lines.append(
                f"<span foreground='#f9a8d4'>🎰 扭蛋近分同档：{html.escape(g_list[1]['short'])}</span>"
            )

        mini_hdr = (
            f"<span foreground='#fbbf24' weight='bold'>⚡{day_esc}</span>"
            if has_wt
            else f"<span foreground='#c084fc' weight='bold'>🌴{day_esc}</span>"
        )
        ne_mini = (
            f"  <span foreground='#f472b6' weight='bold'>{html.escape(note_egg_alert['short_text'])}</span>"
            if note_egg_alert
            else ""
        )
        mini = f"{mini_hdr}  <span foreground='#4ade80' weight='bold'>👑{best_c}</span>{ne_mini}"
        self._finish_rendered_scene(
            "\n".join(lines),
            mini_summary=mini,
            tip_markup="\n".join(tip_lines),
            refresh_state=state,
        )

    def render_turn(self, state: dict, scored: list, extra_tip: str = "") -> None:
        self._last_state = state
        self._last_turn_scored = scored
        self._on_header_avatar_char(hud_badges.extract_active_char_id(state))
        show_shop = self._rec_enabled("shop")
        hdr_fn = self._resolve_cb(self._format_turn_header_fn, "format_hud_turn_header_fn")
        tips_fn = self._resolve_cb(self._format_weekday_tips_fn, "format_weekday_hud_tips_fn")
        try:
            hdr_str = (
                hdr_fn(state)
                if callable(hdr_fn)
                else f"<span weight='bold' foreground='#fbbf24'>🏀 第{state['round']:02d}/28训</span>"
            )
            tip_lines = list(tips_fn(state, scored, include_shop=show_shop)) if callable(tips_fn) else []
        except Exception as exc:
            storage_io.log_throttled_error("hud_controller.render_turn_header", exc)
            hdr_str = f"<span weight='bold' foreground='#fbbf24'>🏀 第{state['round']:02d}/28训</span>"
            tip_lines = []

        self._update_header(hdr_str)

        lines: list[str] = []
        top_ev = scored[0]["score"] if scored else 0.0
        show_sec = self._rec_enabled("secondary")
        for i, item in enumerate(scored[: (2 if show_sec else 1)]):
            name_esc = html.escape(item["name"])
            tags = item.get("hud_tags") or []
            if i == 0:
                tag_html = self._format_hud_tag_spans(tags, muted=False)
                lines.append(
                    f"<span foreground='#4ade80' weight='bold'>👑 {name_esc}</span> "
                    f"<span foreground='#86efac'>EV {item['score']:.0f}</span>"
                    f"{tag_html}"
                )
            else:
                diff = top_ev - item["score"]
                if diff >= 35.0:
                    tag_html = self._format_hud_tag_spans(tags, muted=True)
                    lines.append(
                        f"<span foreground='#64748b'>🥈 {name_esc}  -{diff:.0f} EV</span>{tag_html}"
                    )
                else:
                    tag_html = self._format_hud_tag_spans(tags, muted=False)
                    lines.append(
                        f"<span foreground='#38bdf8' weight='bold'>🥈 {name_esc}</span> "
                        f"<span foreground='#94a3b8'>-{diff:.0f} EV</span>"
                        f"{tag_html}"
                    )

        if extra_tip and show_shop:
            tip_lines.append(f"<span foreground='#7dd3fc'>{html.escape(extra_tip)}</span>")

        if int(state.get("round", 0)) == 1 and state.get("main_char_id"):
            syn_fn = self._resolve_cb(self._check_synergy_fn, "check_lineup_and_equip_synergy_fn")
            if callable(syn_fn):
                try:
                    cfg_ids = sorted(set((state.get("supactor_card_to_cfg") or {}).values()))
                    syn_tips = syn_fn(
                        int(state["main_char_id"]),
                        state.get("teammate_char_ids", []),
                        cfg_ids,
                    )
                    for st_line in syn_tips[:2]:
                        tip_lines.append(f"<span foreground='#fde047'>{html.escape(st_line)}</span>")
                except Exception as exc:
                    storage_io.log_throttled_error("hud_controller.render_turn_synergy", exc)

        if scored:
            best = scored[0]
            mini = (
                f"<span foreground='#fbbf24' weight='bold'>🏀{state['round']:02d}训</span>  "
                f"<span foreground='#4ade80' weight='bold'>👑{html.escape(best['name'])} (EV {best['score']:.0f})</span>"
            )
        else:
            mini = f"<span foreground='#fbbf24' weight='bold'>🏀{state['round']:02d}训</span>"
        trough_s = self._build_weekday_trough_line(state, scored, include_shop=show_shop)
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
        equip_items = adv.get("equip_icon_items") or []
        if equip_items and getattr(self, "_append_equip_summary_to_note_markup", False):
            eq_names = " · ".join(
                html.escape(str(it.get("label", ""))) for it in equip_items[:5] if it.get("label")
            )
            if eq_names:
                markup = f"{markup}\n<span foreground='#fbbf24' weight='bold'>🎽 本命器材</span>  {eq_names}"
        top_b = adv["borrow_combos"][0] if adv.get("borrow_combos") else None
        top_o = adv["pure_own_combos"][0] if adv.get("pure_own_combos") else None
        if top_b:
            mini = (
                f"<span foreground='#38bdf8' weight='bold'>📒{cname}</span>  "
                f"<span foreground='#4ade80' weight='bold'>👑借:{html.escape(top_b['note1']['actor_name'])}+{html.escape(top_b['note2']['actor_name'])}({top_b['total_compat']}分·{html.escape(top_b['rank_name'])})</span>"
            )
        elif top_o:
            mini = (
                f"<span foreground='#38bdf8' weight='bold'>📒{cname}</span>  "
                f"<span foreground='#facc15' weight='bold'>💎自:{html.escape(top_o['note1']['actor_name'])}+{html.escape(top_o['note2']['actor_name'])}({top_o['total_compat']}分·{html.escape(top_o['rank_name'])})</span>"
            )
        else:
            mini = f"<span foreground='#38bdf8' weight='bold'>📒{cname} 配装推荐</span>"
        self._finish_rendered_scene(
            markup,
            mini_summary=mini,
            equip_icons=equip_items,
            tip_markup=adv.get("hud_tip_markup", ""),
            trough_summary=hdr,
            refresh_state=None,
        )
