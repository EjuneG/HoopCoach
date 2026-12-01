#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
game_constants.py — 全仓共享基础游戏常量与角色静态表缓存单点真值（L1 底层，零上层业务依赖）

职责：
1. 统一定义六维属性字典 `STAT_NAMES` / `STAT_NAME_TO_ID` / `STAT_SHORT_NAMES` / `STAT_IDS`，
   消除 `live_coach`、`hud_badges`、`note_advisor`、`equipment_advisor`、`analyzer` 等处的重复定义；
2. 统一提供带 `mtime` 缓存与节流错误日志的 `characters.json` 只读加载器。
"""

from __future__ import annotations

import json
import os
import sys
import threading
from typing import Any, Optional

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    import storage_io
except ImportError:  # pragma: no cover
    from src import storage_io


STAT_IDS: tuple[int, ...] = (101, 102, 103, 104, 105, 106)

STAT_NAMES: dict[int, str] = {
    101: "投射",
    102: "弹跳",
    103: "防守",
    104: "体能",
    105: "运控",
    106: "意识",
}

STAT_NAME_TO_ID: dict[str, int] = {v: k for k, v in STAT_NAMES.items()}

STAT_SHORT_NAMES: dict[int, str] = {
    101: "投",
    102: "弹",
    103: "防",
    104: "体",
    105: "运",
    106: "意",
}

_CHARS_CACHE_LOCK = threading.Lock()
# norm_path -> (stat_sig, raw_list)
_CHARS_CACHE: dict[str, tuple[Optional[tuple[int, int]], list[dict[str, Any]]]] = {}


def get_characters_json_path(base_dir: Optional[str] = None) -> str:
    """返回 `data/hoopgirls/characters.json` 绝对路径。"""
    root = base_dir or storage_io.get_base_dir()
    return os.path.join(root, "data", "hoopgirls", "characters.json")


def invalidate_characters_cache() -> None:
    """清空角色静态表进程内缓存。"""
    with _CHARS_CACHE_LOCK:
        _CHARS_CACHE.clear()


def load_characters_raw(path: Optional[str] = None) -> list[dict[str, Any]]:
    """
    带 `(st_mtime_ns, st_size)` 缓存只读加载 `characters.json` 原始列表。
    读取异常时通过 `storage_io.log_throttled_error` 记录并返回空列表，绝不抛错打断主流程。
    """
    target = path or get_characters_json_path()
    norm_key = storage_io.normalize_lock_path(target)
    try:
        st = os.stat(target)
        sig: Optional[tuple[int, int]] = (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        with _CHARS_CACHE_LOCK:
            _CHARS_CACHE.pop(norm_key, None)
        return []

    with _CHARS_CACHE_LOCK:
        cached = _CHARS_CACHE.get(norm_key)
        if cached is not None and cached[0] == sig:
            return [dict(item) for item in cached[1]]

    try:
        with open(target, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, list):
            raise ValueError("characters.json root must be a list")
        clean_list = [dict(item) for item in data if isinstance(item, dict)]
        with _CHARS_CACHE_LOCK:
            _CHARS_CACHE[norm_key] = (sig, clean_list)
        return [dict(item) for item in clean_list]
    except Exception as exc:
        storage_io.log_throttled_error("game_constants.load_characters", exc, context=target)
        return []


def load_characters_by_id(
    path: Optional[str] = None,
    *,
    players_only: bool = False,
) -> dict[int, dict[str, Any]]:
    """返回 `{char_id: char_dict}` 映射（可选仅保留 `kind == 'player'` 的球员条目）。"""
    out: dict[int, dict[str, Any]] = {}
    for item in load_characters_raw(path=path):
        if players_only and item.get("kind") != "player":
            continue
        cid = item.get("id")
        if cid is None:
            continue
        try:
            out[int(cid)] = item
        except (TypeError, ValueError):
            continue
    return out
