#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
launcher/preview_hud.py — 本地控制台预览模式（--preview）用的零副作用 HUD 替身。
"""

from __future__ import annotations

from typing import Optional


class PreviewDummyHUD:
    """本地控制台预览模式（--preview）用的零副作用 HUD 替身，不创建悬浮窗。"""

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
