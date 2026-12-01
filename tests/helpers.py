#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/helpers.py — 公共测试辅助工具集（无任何私有模块依赖，可随公开仓一同导出）

收敛此前分散在多个测试文件中的重复 Mock/Stub：
- DummyVar / DummyRoot / FakeTk / DummyHUD
- FakeUrlopenResponse / http_json_request
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any


class DummyVar:
    """轻量替代 tkinter.StringVar / BooleanVar 等变量对象。"""

    def __init__(self, value: Any = "") -> None:
        self._val = value

    def get(self) -> Any:
        return self._val

    def set(self, val: Any) -> None:
        self._val = val


class DummyRoot:
    """轻量替代 tkinter.Tk 根窗口，记录 after() 调度。"""

    def __init__(self) -> None:
        self.after_calls: list[tuple[int, object]] = []

    def after(self, ms: int, cb: object) -> str:
        self.after_calls.append((ms, cb))
        return f"after_{len(self.after_calls)}"


class FakeTk:
    """轻量替代 tkinter 模块（含 PhotoImage Base64 捕获），用于无 GUI 环境测试。"""

    def __init__(self) -> None:
        self.captured: dict[str, Any] = {}

    def PhotoImage(self, data: Any = None) -> tuple[str, int]:  # noqa: N802
        self.captured["data"] = data
        return ("fake-photo", len(data or ""))


class DummyHUD:
    """轻量替代 WindowsFloatingHUD / FloatingHUD，兼容调用序列与回合渲染断言。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...]]] = []
        self._last_turn_scored: Any = None
        self._last_wk_adv: Any = None
        self._last_story_adv: Any = None
        self._last_skill_evals: Any = None
        self.turn_renders: list[tuple[int, int]] = []

    def render_note_selection(self, adv: Any, scan_badge: str = "", scan_status_line: str = "") -> None:
        self.calls.append(("render_note_selection", (adv, scan_badge, scan_status_line)))

    def render_skill_choice(self, state: Any, evals: Any) -> None:
        self._last_skill_evals = evals
        self.calls.append(("render_skill_choice", (state, evals)))

    def render_story_choice(self, state: Any, adv: Any) -> None:
        self._last_story_adv = adv
        self.calls.append(("render_story_choice", (state, adv)))

    def render_weekend_advice(self, state: Any, wk: Any) -> None:
        self._last_wk_adv = wk
        self.calls.append(("render_weekend_advice", (state, wk)))

    def render_turn(self, state: Any, scored: Any, shop_tip: str = "") -> None:
        self._last_turn_scored = scored
        if scored and isinstance(scored, list) and isinstance(scored[0], dict) and "idx" in scored[0]:
            exp_round = int(state.get("exp_round") or 0) if isinstance(state, dict) else 0
            self.turn_renders.append((exp_round, int(scored[0]["idx"])))
        self.calls.append(("render_turn", (state, scored, shop_tip)))

    def refresh_scene_overlay(self, state: Any) -> None:
        self.calls.append(("refresh_scene_overlay", (state,)))


class FakeUrlopenResponse:
    """轻量上下文管理器，模拟 urllib.request.urlopen 返回体。"""

    def __init__(self, payload: Any, status: int = 200) -> None:
        self.status = status
        if isinstance(payload, bytes):
            self._raw = payload
        elif isinstance(payload, str):
            self._raw = payload.encode("utf-8")
        else:
            self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self) -> "FakeUrlopenResponse":
        return self

    def __exit__(self, *_args: Any) -> bool:
        return False

    def read(self) -> bytes:
        return self._raw


def http_json_request(
    url: str,
    method: str = "GET",
    payload: dict | None = None,
    headers: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> tuple[int, dict]:
    """向本地或 Mock HTTP 服务发起 JSON 请求并返回 (status_code, json_dict)。"""
    data = None
    req_headers = {"Accept": "application/json"}
    if headers:
        req_headers.update(headers)
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json; charset=utf-8")
    req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return int(resp.status), json.loads(raw) if raw.strip() else {}
    except urllib.error.HTTPError as err:
        raw = err.read().decode("utf-8", errors="replace")
        return int(err.code), json.loads(raw) if raw.strip() else {}
