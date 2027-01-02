#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
profile_store.py — 轻量多账号物理隔离底座（零迁移 · 100% 兼容 rt1 冻结壳）

核心设计：
1. **单账号/主账号零迁移**：
   主账号（`default` 或 `primary_role_id`）的 13 项个人数据继续保留在仓库原始路径
   （`data/note_pool.json`、`config/training_goal.yaml`、`data/runs` 等），不搬迁、不改格式。
2. **副账号扁平隔离**：
   任何副账号（`role_id != primary_role_id`）的 13 项个人数据统一平铺到
   `<base_dir>/data/profiles/<safe_role_id>/<key>` 下。
3. **公共知识永不隔离**：
   `resolve_profile_path()` 仅接受 13 个受控个人数据键（及其对应 `data/`、`config/` 旧相对路径），
   对共享资料、前端快照、全局 HUD 配置或路径穿越一律抛出 `ValueError`。
4. **只读无副作用 & 跨进程感知**：
   只读接口不会创建 `data/profiles/`；注册表缓存基于 `(st_mtime_ns, st_size)` 自动失效并推进版本号。

注意：为严守 `rt1` 冻结壳兼容红线，本模块仅导入 stdlib
（`json` / `os` / `re` / `sys` / `threading` / `time` / `typing`）与本地 `storage_io`。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Any, Callable, Optional

from storage_io import atomic_write_json, get_base_dir, path_lock

DEFAULT_PROFILE_ID = "default"
PROFILES_REL_DIR = "data/profiles"
PROFILES_REGISTRY_FILENAME = "profiles.json"

_PRIMARY_REL_MAP: dict[str, str] = {
    "note_pool.json": "data/note_pool.json",
    "equip_pool.json": "data/equip_pool.json",
    "roster_pool.json": "data/roster_pool.json",
    "card_swap_state.json": "data/card_swap_state.json",
    "account_snapshot.json": "data/account_snapshot.json",
    "daily_queue.json": "data/daily_queue.json",
    "daily_status.json": "data/daily_status.json",
    "note_overrides.json": "config/note_overrides.json",
    "equip_overrides.json": "config/equip_overrides.json",
    "training_goal.yaml": "config/training_goal.yaml",
    "plans": "data/plans",
    "runs": "data/runs",
    "battles": "data/battles",
}

ISOLATED_KEYS: tuple[str, ...] = tuple(_PRIMARY_REL_MAP.keys())
_DIR_KEYS: frozenset[str] = frozenset(("plans", "runs", "battles"))
_SECONDARY_SUBDIRS: tuple[str, ...] = ("plans", "runs", "runs/archive", "battles")

_ROLE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_DRIVE_PREFIX_RE = re.compile(r"^[A-Za-z]:")
_WRITE_THROTTLE_SECONDS = 60.0
_SCHEMA_VERSION = 1

_CACHE_LOCK = threading.RLock()
# norm_base_dir -> {"sig": (mtime_ns, size) | None, "state": dict, "revision": int}
_STATE_CACHE: dict[str, dict[str, Any]] = {}

_LISTENERS_LOCK = threading.Lock()
_CHANGE_LISTENERS: list[Callable[[str, str], None]] = []


def _clone_json(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _clone_json(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_clone_json(v) for v in obj]
    return obj


def _resolve_base_dir(base_dir: Optional[str] = None) -> str:
    return os.path.abspath(base_dir) if base_dir else os.path.abspath(get_base_dir())


def _base_cache_key(abs_base_dir: str) -> str:
    return os.path.normcase(abs_base_dir)


def _stat_sig(path: str) -> Optional[tuple[int, int]]:
    try:
        st = os.stat(path)
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return None


def _default_state() -> dict[str, Any]:
    return {
        "schema_version": _SCHEMA_VERSION,
        "primary_role_id": "",
        "active_profile_id": DEFAULT_PROFILE_ID,
        "auto_switch_on_login": True,
        "profiles": {},
    }


def _to_float(val: Any, default: float = 0.0) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def normalize_role_id(role_id: Any) -> str:
    """规范化并校验账号 `role_id`：去除首尾空白，仅允许 `[A-Za-z0-9_-]{1,64}`。"""
    if role_id is None or isinstance(role_id, bool):
        return ""
    s = str(role_id).strip()
    if not s or ".." in s:
        return ""
    if not _ROLE_ID_RE.match(s):
        return ""
    return s


def _canonicalize_active_id(raw_active: Any, primary_role_id: str) -> str:
    s = str(raw_active or "").strip()
    if not s or s == DEFAULT_PROFILE_ID:
        return DEFAULT_PROFILE_ID
    norm = normalize_role_id(s)
    if not norm:
        return DEFAULT_PROFILE_ID
    if primary_role_id and norm == primary_role_id:
        return DEFAULT_PROFILE_ID
    return norm


def _normalize_state(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return _default_state()
    primary_role_id = normalize_role_id(raw.get("primary_role_id"))
    active_profile_id = _canonicalize_active_id(raw.get("active_profile_id"), primary_role_id)
    auto_switch = raw.get("auto_switch_on_login")
    if not isinstance(auto_switch, bool):
        auto_switch = True if auto_switch is None else bool(auto_switch)

    raw_profiles = raw.get("profiles")
    profiles: dict[str, dict[str, Any]] = {}
    if isinstance(raw_profiles, dict):
        for k, entry in raw_profiles.items():
            norm_k = normalize_role_id(k)
            if not norm_k or not isinstance(entry, dict):
                continue
            rid = normalize_role_id(entry.get("role_id")) or norm_k
            profiles[norm_k] = {
                "role_id": rid,
                "role_name": str(entry.get("role_name") or "").strip(),
                "first_seen_at": _to_float(entry.get("first_seen_at"), 0.0),
                "last_seen_at": _to_float(entry.get("last_seen_at"), 0.0),
                "source": str(entry.get("source") or "log").strip() or "log",
            }

    return {
        "schema_version": _SCHEMA_VERSION,
        "primary_role_id": primary_role_id,
        "active_profile_id": active_profile_id,
        "auto_switch_on_login": auto_switch,
        "profiles": profiles,
    }


def _split_safe_rel_parts(raw_path: str) -> Optional[list[str]]:
    if not raw_path or "\x00" in raw_path:
        return None
    norm = raw_path.replace("\\", "/").strip()
    if not norm:
        return None
    if norm.startswith("/") or _DRIVE_PREFIX_RE.match(norm):
        return None
    while norm.startswith("./"):
        norm = norm[2:]
    if not norm:
        return None
    parts = [p for p in norm.split("/") if p != ""]
    if not parts:
        return None
    for part in parts:
        if part in (".", "..") or "\x00" in part:
            return None
    return parts


def _split_isolated_key(key: str) -> Optional[tuple[str, tuple[str, ...]]]:
    if not isinstance(key, str):
        return None
    parts = _split_safe_rel_parts(key)
    if not parts:
        return None

    head = parts[0]
    if head in _PRIMARY_REL_MAP:
        if head in _DIR_KEYS:
            return (head, tuple(parts[1:]))
        if len(parts) == 1:
            return (head, ())
        return None

    if len(parts) >= 2 and head in ("data", "config"):
        cand = parts[1]
        expected_rel = _PRIMARY_REL_MAP.get(cand)
        if expected_rel is None or expected_rel != f"{head}/{cand}":
            return None
        if cand in _DIR_KEYS:
            return (cand, tuple(parts[2:]))
        if len(parts) == 2:
            return (cand, ())
        return None

    return None


def is_isolated_key(key: str) -> bool:
    """判断传入键名或旧相对路径是否属于 13 项个人隔离数据。"""
    return _split_isolated_key(key) is not None


def get_profiles_dir(base_dir: Optional[str] = None) -> str:
    """返回 `<base_dir>/data/profiles`（纯路径计算，不创建目录）。"""
    bdir = _resolve_base_dir(base_dir)
    return os.path.join(bdir, "data", "profiles")


def get_registry_path(base_dir: Optional[str] = None) -> str:
    """返回 `<base_dir>/data/profiles/profiles.json`（纯路径计算，不创建目录）。"""
    return os.path.join(get_profiles_dir(base_dir), PROFILES_REGISTRY_FILENAME)


def _refresh_cache_entry(abs_base_dir: str) -> dict[str, Any]:
    reg_path = os.path.join(abs_base_dir, "data", "profiles", PROFILES_REGISTRY_FILENAME)
    cache_key = _base_cache_key(abs_base_dir)
    sig = _stat_sig(reg_path)

    with _CACHE_LOCK:
        cached = _STATE_CACHE.get(cache_key)
        if cached is not None and cached["sig"] == sig:
            return cached

        if sig is None:
            state = _default_state()
        else:
            try:
                with open(reg_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                state = _normalize_state(loaded)
            except Exception:
                # 损坏或半截 JSON：绝不覆写磁盘原文件，仅回退默认内存态
                state = _default_state()

        if cached is None:
            revision = 0
        else:
            revision = int(cached["revision"]) + 1

        entry = {
            "sig": sig,
            "state": state,
            "revision": revision,
        }
        _STATE_CACHE[cache_key] = entry
        return entry


def _commit_cache_entry(
    abs_base_dir: str,
    reg_path: str,
    state: dict[str, Any],
    *,
    bump_revision: bool,
) -> int:
    cache_key = _base_cache_key(abs_base_dir)
    sig = _stat_sig(reg_path)
    with _CACHE_LOCK:
        cached = _STATE_CACHE.get(cache_key)
        prev_rev = int(cached["revision"]) if cached is not None else 0
        new_rev = prev_rev + 1 if bump_revision else prev_rev
        _STATE_CACHE[cache_key] = {
            "sig": sig,
            "state": _clone_json(state),
            "revision": new_rev,
        }
        return new_rev


def load_profiles_state(base_dir: Optional[str] = None) -> dict[str, Any]:
    """安全读取账号注册表（按 `(st_mtime_ns, st_size)` 缓存；只读且不覆写损坏文件）。"""
    bdir = _resolve_base_dir(base_dir)
    entry = _refresh_cache_entry(bdir)
    return _clone_json(entry["state"])


def get_profile_revision(base_dir: Optional[str] = None) -> int:
    """返回当前注册表版本号；跨进程改写 `profiles.json` 后会自动失效并递增。"""
    bdir = _resolve_base_dir(base_dir)
    entry = _refresh_cache_entry(bdir)
    return int(entry["revision"])


def get_primary_role_id(base_dir: Optional[str] = None) -> str:
    """返回主账号 `role_id`（尚未绑定时返回 `""`）。"""
    return str(load_profiles_state(base_dir).get("primary_role_id") or "")


def get_active_profile_id(base_dir: Optional[str] = None) -> str:
    """返回当前激活 profile_id；优先读取合法的 `LQSN_PROFILE` 环境变量。"""
    env_raw = os.environ.get("LQSN_PROFILE")
    if env_raw is not None:
        env_s = env_raw.strip()
        if env_s:
            if env_s == DEFAULT_PROFILE_ID:
                return DEFAULT_PROFILE_ID
            norm_env = normalize_role_id(env_s)
            if norm_env:
                return norm_env

    state = load_profiles_state(base_dir)
    primary = str(state.get("primary_role_id") or "")
    return _canonicalize_active_id(state.get("active_profile_id"), primary)


def get_active_role_id(base_dir: Optional[str] = None) -> str:
    """返回当前激活账号的具体 `role_id`（主账号未绑定时返回 `""`）。"""
    state = load_profiles_state(base_dir)
    primary = str(state.get("primary_role_id") or "")
    active = get_active_profile_id(base_dir)
    if active == DEFAULT_PROFILE_ID or (primary and active == primary):
        return primary
    return active


def is_primary_profile(
    profile_id: Optional[str] = None,
    *,
    base_dir: Optional[str] = None,
) -> bool:
    """判断给定（或当前激活）profile_id 是否指向主账号。"""
    pid = get_active_profile_id(base_dir) if profile_id is None else str(profile_id).strip()
    if pid in ("", DEFAULT_PROFILE_ID):
        return True
    norm = normalize_role_id(pid)
    if not norm:
        return False
    primary = get_primary_role_id(base_dir)
    return bool(primary and norm == primary)


def resolve_profile_id_for_role(
    role_id: str,
    *,
    base_dir: Optional[str] = None,
) -> str:
    """将日志/战斗中观测到的 `role_id` 映射为规范 profile_id。"""
    norm = normalize_role_id(role_id)
    if not norm:
        return DEFAULT_PROFILE_ID
    primary = get_primary_role_id(base_dir)
    if not primary or norm == primary:
        return DEFAULT_PROFILE_ID
    return norm


def list_profiles(base_dir: Optional[str] = None) -> list[dict[str, Any]]:
    """列出全部账号（至少含主账号首项，副账号按 `last_seen_at` 降序排列）。"""
    bdir = _resolve_base_dir(base_dir)
    state = load_profiles_state(bdir)
    primary_role_id = str(state.get("primary_role_id") or "")
    profiles_map = state.get("profiles") if isinstance(state.get("profiles"), dict) else {}
    active_id = get_active_profile_id(bdir)
    active_is_primary = (active_id == DEFAULT_PROFILE_ID) or bool(
        primary_role_id and active_id == primary_role_id
    )

    p_entry = profiles_map.get(primary_role_id, {}) if primary_role_id else {}
    p_name = str(p_entry.get("role_name") or "").strip()
    primary_item = {
        "id": DEFAULT_PROFILE_ID,
        "role_id": primary_role_id,
        "role_name": p_name,
        "display_name": p_name or (f"主账号 ({primary_role_id})" if primary_role_id else "默认账号"),
        "is_primary": True,
        "is_active": active_is_primary,
        "first_seen_at": _to_float(p_entry.get("first_seen_at"), 0.0),
        "last_seen_at": _to_float(p_entry.get("last_seen_at"), 0.0),
    }

    secondary_items: list[dict[str, Any]] = []
    for rid, entry in profiles_map.items():
        norm_rid = normalize_role_id(rid)
        if not norm_rid or (primary_role_id and norm_rid == primary_role_id):
            continue
        rname = str(entry.get("role_name") or "").strip()
        secondary_items.append(
            {
                "id": norm_rid,
                "role_id": norm_rid,
                "role_name": rname,
                "display_name": rname or f"账号 ({norm_rid})",
                "is_primary": False,
                "is_active": (not active_is_primary and active_id == norm_rid),
                "first_seen_at": _to_float(entry.get("first_seen_at"), 0.0),
                "last_seen_at": _to_float(entry.get("last_seen_at"), 0.0),
            }
        )

    secondary_items.sort(key=lambda x: (-float(x["last_seen_at"]), str(x["role_id"])))
    return [primary_item] + secondary_items


def get_active_profile_info(base_dir: Optional[str] = None) -> dict[str, Any]:
    """返回当前激活账号的摘要信息（含版本修订号与账号总数）。"""
    bdir = _resolve_base_dir(base_dir)
    entry = _refresh_cache_entry(bdir)
    state = entry["state"]
    primary_role_id = str(state.get("primary_role_id") or "")
    profiles_map = state.get("profiles") if isinstance(state.get("profiles"), dict) else {}
    raw_active = get_active_profile_id(bdir)
    is_prim = (raw_active == DEFAULT_PROFILE_ID) or bool(primary_role_id and raw_active == primary_role_id)

    if is_prim:
        canonical_id = DEFAULT_PROFILE_ID
        role_id = primary_role_id
        p_entry = profiles_map.get(primary_role_id, {}) if primary_role_id else {}
        role_name = str(p_entry.get("role_name") or "").strip()
        display_name = role_name or (f"主账号 ({primary_role_id})" if primary_role_id else "默认账号")
    else:
        canonical_id = raw_active
        role_id = raw_active
        s_entry = profiles_map.get(raw_active, {})
        role_name = str(s_entry.get("role_name") or "").strip()
        display_name = role_name or f"账号 ({raw_active})"

    secondary_count = sum(
        1
        for rid in profiles_map
        if normalize_role_id(rid) and (not primary_role_id or normalize_role_id(rid) != primary_role_id)
    )
    return {
        "profile_id": canonical_id,
        "role_id": role_id,
        "role_name": role_name,
        "display_name": display_name,
        "is_primary": is_prim,
        "primary_role_id": primary_role_id,
        "auto_switch_on_login": bool(state.get("auto_switch_on_login", True)),
        "profile_count": 1 + secondary_count,
        "revision": int(entry["revision"]),
    }


def ensure_profile_dir(
    profile_id: Optional[str] = None,
    *,
    base_dir: Optional[str] = None,
    init_subdirs: bool = True,
) -> str:
    """确保目标账号目录存在；主账号直接返回 `base_dir` 且绝不创建 `data/profiles/`。"""
    bdir = _resolve_base_dir(base_dir)
    raw_pid = get_active_profile_id(bdir) if profile_id is None else str(profile_id).strip()
    if raw_pid == DEFAULT_PROFILE_ID:
        return bdir
    if raw_pid == "":
        raise ValueError(f"Invalid profile_id: {profile_id!r}")
    norm_id = normalize_role_id(raw_pid)
    if not norm_id:
        raise ValueError(f"Invalid profile_id: {profile_id!r}")
    primary = get_primary_role_id(bdir)
    if primary and norm_id == primary:
        return bdir

    pdir = os.path.join(bdir, "data", "profiles", norm_id)
    os.makedirs(pdir, exist_ok=True)
    if init_subdirs:
        for sub in _SECONDARY_SUBDIRS:
            os.makedirs(os.path.join(pdir, *sub.split("/")), exist_ok=True)
    return pdir


def register_profile_change_listener(callback: Callable[[str, str], None]) -> None:
    """注册账号切换监听器 `callback(old_profile_id, new_profile_id)`。"""
    if not callable(callback):
        return
    with _LISTENERS_LOCK:
        if callback not in _CHANGE_LISTENERS:
            _CHANGE_LISTENERS.append(callback)


def unregister_profile_change_listener(callback: Callable[[str, str], None]) -> None:
    """注销已注册的账号切换监听器。"""
    with _LISTENERS_LOCK:
        try:
            _CHANGE_LISTENERS.remove(callback)
        except ValueError:
            pass


def _notify_profile_change_listeners(old_id: str, new_id: str) -> None:
    with _LISTENERS_LOCK:
        listeners = list(_CHANGE_LISTENERS)
    for cb in listeners:
        try:
            cb(old_id, new_id)
        except Exception:
            pass


def _persist_registry(reg_path: str, state: dict[str, Any]) -> None:
    atomic_write_json(
        reg_path,
        state,
        indent=2,
        ensure_ascii=False,
        trailing_newline=True,
    )


def record_seen_profile(
    role_id: str,
    role_name: str = "",
    *,
    source: str = "log",
    base_dir: Optional[str] = None,
    auto_switch: Optional[bool] = None,
) -> dict[str, Any]:
    """
    记录日志/战斗中观测到的账号身份：
    - 首次观测到有效 `role_id` 时将其绑定为 `primary_role_id`（零迁移）；
    - 后续新 `role_id` 自动建立副账号条目并初始化隔离目录；
    - 无状态变更且距上次写入不足 60 秒时节流跳过落盘。
    """
    norm_id = normalize_role_id(role_id)
    if not norm_id:
        raise ValueError(f"Invalid role_id: {role_id!r}")

    clean_name = str(role_name or "").strip()
    clean_source = str(source or "log").strip() or "log"
    bdir = _resolve_base_dir(base_dir)
    reg_path = get_registry_path(bdir)

    notify_pair: Optional[tuple[str, str]] = None
    with path_lock(reg_path):
        cache_entry = _refresh_cache_entry(bdir)
        state = _clone_json(cache_entry["state"])
        primary_role_id = str(state.get("primary_role_id") or "")
        previous_profile_id = _canonicalize_active_id(state.get("active_profile_id"), primary_role_id)

        primary_just_bound = False
        if not primary_role_id:
            primary_role_id = norm_id
            state["primary_role_id"] = norm_id
            primary_just_bound = True
            is_primary = True
        else:
            is_primary = (norm_id == primary_role_id)

        target_profile_id = DEFAULT_PROFILE_ID if is_primary else norm_id
        profiles = state["profiles"]
        now = time.time()
        is_new = norm_id not in profiles

        if is_new:
            entry = {
                "role_id": norm_id,
                "role_name": clean_name,
                "first_seen_at": now,
                "last_seen_at": now,
                "source": clean_source,
            }
            profiles[norm_id] = entry
            name_changed = False
            last_seen_old = 0.0
        else:
            entry = profiles[norm_id]
            old_name = str(entry.get("role_name") or "").strip()
            name_changed = bool(clean_name and clean_name != old_name)
            last_seen_old = _to_float(entry.get("last_seen_at"), 0.0)
            if name_changed:
                entry["role_name"] = clean_name

        if not is_primary:
            ensure_profile_dir(norm_id, base_dir=bdir, init_subdirs=True)

        should_switch = (
            bool(state.get("auto_switch_on_login", True))
            if auto_switch is None
            else bool(auto_switch)
        )
        new_active_id = target_profile_id if should_switch else previous_profile_id
        switched = new_active_id != previous_profile_id
        if switched:
            state["active_profile_id"] = new_active_id

        registry_missing = not os.path.isfile(reg_path)
        need_write = (
            registry_missing
            or primary_just_bound
            or is_new
            or name_changed
            or switched
            or ((now - last_seen_old) >= _WRITE_THROTTLE_SECONDS)
        )

        if need_write:
            entry["last_seen_at"] = now
            entry["source"] = clean_source
            _persist_registry(reg_path, state)
            rev = _commit_cache_entry(
                bdir,
                reg_path,
                state,
                bump_revision=(switched or is_new or name_changed or primary_just_bound),
            )
        else:
            rev = int(cache_entry["revision"])

        if switched:
            notify_pair = (previous_profile_id, new_active_id)

        result = {
            "profile_id": target_profile_id,
            "role_id": norm_id,
            "role_name": str(entry.get("role_name") or ""),
            "is_primary": is_primary,
            "switched": switched,
            "previous_profile_id": previous_profile_id,
            "is_new": is_new,
            "revision": rev,
        }

    if notify_pair is not None:
        _notify_profile_change_listeners(notify_pair[0], notify_pair[1])
    return result


def set_active_profile(
    profile_id: str,
    *,
    base_dir: Optional[str] = None,
    create_if_missing: bool = False,
) -> dict[str, Any]:
    """显式切换当前激活账号并持久化到 `profiles.json`。"""
    raw = str(profile_id or "").strip()
    if not raw:
        raise KeyError("Empty profile_id")

    bdir = _resolve_base_dir(base_dir)
    reg_path = get_registry_path(bdir)

    notify_pair: Optional[tuple[str, str]] = None
    with path_lock(reg_path):
        cache_entry = _refresh_cache_entry(bdir)
        state = _clone_json(cache_entry["state"])
        primary_role_id = str(state.get("primary_role_id") or "")
        previous_profile_id = _canonicalize_active_id(state.get("active_profile_id"), primary_role_id)

        if raw == DEFAULT_PROFILE_ID:
            target_id = DEFAULT_PROFILE_ID
            target_role_id = primary_role_id
            is_primary = True
        else:
            norm = normalize_role_id(raw)
            if not norm:
                raise ValueError(f"Invalid profile_id: {profile_id!r}")
            if primary_role_id and norm == primary_role_id:
                target_id = DEFAULT_PROFILE_ID
                target_role_id = primary_role_id
                is_primary = True
            else:
                if norm not in state["profiles"]:
                    if not create_if_missing:
                        raise KeyError(f"Unknown profile_id: {profile_id!r}")
                    now = time.time()
                    state["profiles"][norm] = {
                        "role_id": norm,
                        "role_name": "",
                        "first_seen_at": now,
                        "last_seen_at": now,
                        "source": "manual",
                    }
                target_id = norm
                target_role_id = norm
                is_primary = False
                ensure_profile_dir(target_id, base_dir=bdir, init_subdirs=True)

        switched = target_id != previous_profile_id
        state["active_profile_id"] = target_id
        _persist_registry(reg_path, state)
        rev = _commit_cache_entry(bdir, reg_path, state, bump_revision=True)

        entry = state["profiles"].get(target_role_id, {}) if target_role_id else {}
        role_name = str(entry.get("role_name") or "").strip()

        if switched:
            notify_pair = (previous_profile_id, target_id)

        result = {
            "switched": switched,
            "previous_profile_id": previous_profile_id,
            "active_profile_id": target_id,
            "role_id": target_role_id,
            "role_name": role_name,
            "is_primary": is_primary,
            "revision": rev,
        }

    if notify_pair is not None:
        _notify_profile_change_listeners(notify_pair[0], notify_pair[1])
    return result


def set_auto_switch_on_login(
    enabled: bool,
    *,
    base_dir: Optional[str] = None,
) -> bool:
    """设置登录检测到新账号时是否自动切换，并持久化到注册表。"""
    bdir = _resolve_base_dir(base_dir)
    reg_path = get_registry_path(bdir)
    val = bool(enabled)
    with path_lock(reg_path):
        cache_entry = _refresh_cache_entry(bdir)
        state = _clone_json(cache_entry["state"])
        state["auto_switch_on_login"] = val
        _persist_registry(reg_path, state)
        _commit_cache_entry(bdir, reg_path, state, bump_revision=True)
    return val


def resolve_profile_path(
    key: str,
    *subpaths: str,
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    """
    解析 13 项个人隔离数据在目标账号下的绝对路径。
    - 接受规范键名（如 `"note_pool.json"`、`"runs"`、`"training_goal.yaml"`）
      以及对应的旧相对路径（如 `"data/note_pool.json"`、`"data/runs/detailed_runs.json"`）。
    - 任何共享/未知键或路径穿越（`..`）一律抛出 `ValueError`。
    """
    parsed = _split_isolated_key(key)
    if parsed is None:
        raise ValueError(f"Non-isolated or invalid profile key: {key!r}")
    canonical_key, key_subpaths = parsed

    extra_parts: list[str] = []
    for sp in subpaths:
        sp_str = os.fspath(sp) if sp is not None else ""
        if not sp_str:
            continue
        sp_parts = _split_safe_rel_parts(sp_str)
        if not sp_parts:
            raise ValueError(f"Invalid subpath for {canonical_key!r}: {sp!r}")
        extra_parts.extend(sp_parts)

    all_subpaths = key_subpaths + tuple(extra_parts)
    if canonical_key not in _DIR_KEYS and all_subpaths:
        raise ValueError(f"File key {canonical_key!r} does not accept subpaths: {all_subpaths!r}")

    bdir = _resolve_base_dir(base_dir)
    if profile_id is None:
        eff_pid = get_active_profile_id(bdir)
    else:
        eff_pid = str(profile_id).strip()
        if not eff_pid:
            raise ValueError(f"Invalid profile_id: {profile_id!r}")

    if eff_pid == DEFAULT_PROFILE_ID:
        use_primary = True
        safe_id = DEFAULT_PROFILE_ID
    else:
        safe_id = normalize_role_id(eff_pid)
        if not safe_id:
            raise ValueError(f"Invalid profile_id: {profile_id!r}")
        primary_role_id = get_primary_role_id(bdir)
        use_primary = bool(primary_role_id and safe_id == primary_role_id)

    if use_primary:
        primary_parts = _PRIMARY_REL_MAP[canonical_key].split("/")
        target = os.path.join(bdir, *primary_parts, *all_subpaths)
    else:
        target = os.path.join(bdir, "data", "profiles", safe_id, canonical_key, *all_subpaths)

    abs_target = os.path.abspath(target)
    if not abs_target.startswith(bdir + os.sep):
        raise ValueError(f"Resolved path escapes base_dir: {abs_target!r}")

    if ensure_parent:
        if canonical_key in _DIR_KEYS and not all_subpaths:
            os.makedirs(abs_target, exist_ok=True)
        else:
            parent = os.path.dirname(abs_target)
            if parent:
                os.makedirs(parent, exist_ok=True)

    return abs_target


def get_note_pool_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("note_pool.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_equip_pool_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("equip_pool.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_roster_pool_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("roster_pool.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_card_swap_state_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("card_swap_state.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_account_snapshot_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("account_snapshot.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_daily_queue_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("daily_queue.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_daily_status_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("daily_status.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_note_overrides_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("note_overrides.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_equip_overrides_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("equip_overrides.json", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_training_goal_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("training_goal.yaml", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_plans_dir(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("plans", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_runs_dir(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("runs", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)


def get_detailed_runs_path(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    """返回目标账号 `detailed_runs.json` 绝对路径（位于该账号 `runs` 目录下）。"""
    runs_dir = get_runs_dir(profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)
    if ensure_parent and runs_dir:
        os.makedirs(runs_dir, exist_ok=True)
    return os.path.join(runs_dir, "detailed_runs.json")


def get_battles_dir(
    profile_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    ensure_parent: bool = False,
) -> str:
    return resolve_profile_path("battles", profile_id=profile_id, base_dir=base_dir, ensure_parent=ensure_parent)
