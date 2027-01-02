#!/usr/bin/env python3
"""
《篮球少女：飞跃巅峰》本命器材配装参谋 & 阵容协同诊断器 (src/equipment_advisor.py)
- 融合实机校准版 data/equipment_guide_db.json (73件公测器材 + 官方定位标签 + 满级三维榜 + 社区实战五档榜)
- 融合玩家账号自有器材快照 data/equip_pool.json（自动给出「手头已练卡 5选4 实盘方案」与「全图鉴毕业顶配参考」）
- 提供 HUD 悬浮窗专用的 22×22 官方图标列表 + Pango 富文本摘要 + 开局陪练不叠加/星愿速查提示
"""

import argparse
import glob
import html
import json
import os
import re
import sys
import threading
import time
from typing import Any, Optional

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from platform_compat import BASE_DIR, resolve_game_dirs
try:
    from edu_log_parser import (
        RoleIdentityTracker,
        extract_all_role_identities_from_log_file,
        extract_role_identity_from_log_file,
    )
    import cap_supply_demand as _csd
    import game_constants
    import hud_badges
    import profile_store
    import storage_io
except ImportError:  # pragma: no cover
    from src.edu_log_parser import (
        RoleIdentityTracker,
        extract_all_role_identities_from_log_file,
        extract_role_identity_from_log_file,
    )
    from src import cap_supply_demand as _csd
    from src import game_constants, hud_badges, profile_store, storage_io

GUIDE_DB_FILE = os.path.join(BASE_DIR, "data", "equipment_guide_db.json")
EQUIP_POOL_FILE = os.path.join(BASE_DIR, "data", "equip_pool.json")
EQUIP_OVERRIDES_FILE = os.path.join(BASE_DIR, "config", "equip_overrides.json")
_DEFAULT_BASE_DIR = BASE_DIR
_DEFAULT_EQUIP_POOL_FILE = EQUIP_POOL_FILE
_DEFAULT_EQUIP_OVERRIDES_FILE = EQUIP_OVERRIDES_FILE
EQUIP_POOL_SCHEMA_VERSION = 2
CHARS_FILE = os.path.join(BASE_DIR, "data", "hoopgirls", "characters.json")
ICONS_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "equipment_icons")
_SYNC_LOCK = threading.Lock()

EQUIP_DIRTY_EVENT_LABELS = {
    "card.sc_add_supactor": "抽到/获得新器材",
    "card.sc_remove_supactor": "分解/消耗器材",
    "gacha_result_view_supactor": "器材抽卡结算",
    "card.cs_supactor_upgrade": "器材升级",
    "card.cs_supactor_break_upgrade": "器材突破",
}

STAT_NAMES = dict(game_constants.STAT_NAMES)
TRAIN_NAME_TO_ID = dict(game_constants.STAT_NAME_TO_ID)

CURRENT_ASSIST_EQUIP_ID = 11010
LEGACY_ASSIST_EQUIP_IDS = frozenset({11004})
ALL_ASSIST_EQUIP_IDS = frozenset({11010, 11004})
_ALL_ASSIST_EQUIP_ID_STRS = frozenset(str(x) for x in ALL_ASSIST_EQUIP_IDS)

COMMUNITY_TIER_SCORE = {
    "夯": 34.0,
    "顶级": 26.0,
    "人上人": 17.0,
    "未上榜": 14.0,
    "NPC": 9.0,
    "旧赛季": 4.0,
    "拉完了": 2.0,
}

STAT_TIER_SCORE = {
    "T0特例": 40.0,
    "S": 28.0,
    "A": 20.0,
    "B": 14.0,
    "C": 10.0,
    "D": 2.0,
}

_CACHE_LOCK = threading.RLock()
_CACHED_DATA = None
_CACHED_MTIMES: tuple[tuple[int, int], tuple[int, int], tuple[int, int], tuple[int, int]] | None = None
_CACHED_PATHS: tuple[str, str] | None = None
_UNSET = object()


def _get_equip_pool_file(*, ensure_parent: bool = False) -> str:
    if EQUIP_POOL_FILE != _DEFAULT_EQUIP_POOL_FILE:
        return EQUIP_POOL_FILE
    bdir = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    return profile_store.get_equip_pool_path(base_dir=bdir, ensure_parent=ensure_parent)


def _get_equip_overrides_file(*, ensure_parent: bool = False) -> str:
    if EQUIP_OVERRIDES_FILE != _DEFAULT_EQUIP_OVERRIDES_FILE:
        return EQUIP_OVERRIDES_FILE
    bdir = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    return profile_store.get_equip_overrides_path(base_dir=bdir, ensure_parent=ensure_parent)


def invalidate_profile_caches(_old_id: str = "", _new_id: str = "") -> None:
    """切号时清空器材顾问内存缓存。"""
    global _CACHED_DATA, _CACHED_MTIMES, _CACHED_PATHS
    with _CACHE_LOCK:
        _CACHED_DATA = None
        _CACHED_MTIMES = None
        _CACHED_PATHS = None


profile_store.register_profile_change_listener(invalidate_profile_caches)


def _file_mtime(path: str) -> float:
    try:
        return os.path.getmtime(path) if os.path.exists(path) else -1.0
    except OSError:
        return -1.0


def _file_sig(path: str) -> tuple[int, int]:
    try:
        st = os.stat(path)
        return (int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        return (-1, -1)


def _atomic_write_json(path: str, payload: Any) -> None:
    storage_io.atomic_write_json(path, payload, indent=2, ensure_ascii=False)


def load_equip_overrides() -> dict:
    """读取用户本地手动器材纠偏配置 config/equip_overrides.json（保留云同步 _lww_meta 墓碑）。"""
    default: dict = {"owned_overrides": {}, "excluded_cfg_ids": []}
    overrides_file = _get_equip_overrides_file()
    if not overrides_file or not os.path.isfile(overrides_file):
        return default
    try:
        with storage_io.path_lock(overrides_file):
            with open(overrides_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
        if not isinstance(raw, dict):
            return default
        owned_raw = raw.get("owned_overrides")
        owned_clean: dict[str, dict] = {}
        if isinstance(owned_raw, dict):
            for k, v in owned_raw.items():
                ks = str(k).strip()
                if not ks.isdigit() or not isinstance(v, dict):
                    continue
                item = {
                    "cfg_id": int(ks),
                    "level": max(1, min(50, int(v.get("level", 50) or 50))),
                    "break_level": max(0, min(4, int(v.get("break_level", 4) if v.get("break_level") is not None else 4))),
                    "awake_level": max(0, min(3, int(v.get("awake_level", 0) or 0))),
                    "updated_at": str(v.get("updated_at") or ""),
                }
                if v.get("_updated_at") is not None:
                    item["_updated_at"] = v["_updated_at"]
                owned_clean[ks] = item
        excl_raw = raw.get("excluded_cfg_ids")
        excl_clean = sorted({
            str(x).strip()
            for x in (excl_raw if isinstance(excl_raw, list) else [])
            if str(x).strip().isdigit() and str(x).strip() not in owned_clean
        }, key=int)
        out: dict = {"owned_overrides": owned_clean, "excluded_cfg_ids": excl_clean}
        if isinstance(raw.get("_lww_meta"), dict):
            out["_lww_meta"] = {
                str(mk): (dict(mv) if isinstance(mv, dict) else mv)
                for mk, mv in raw["_lww_meta"].items()
            }
        return out
    except Exception:
        return default


def _save_equip_overrides(data: dict) -> None:
    global _CACHED_DATA, _CACHED_MTIMES, _CACHED_PATHS
    overrides_file = _get_equip_overrides_file(ensure_parent=True)
    _atomic_write_json(overrides_file, data)
    _CACHED_DATA = None
    _CACHED_MTIMES = None
    _CACHED_PATHS = None


def set_equip_override(
    cfg_id: int | str,
    owned: bool,
    level: int = 50,
    break_level: int = 4,
    awake_level: int = 0,
) -> dict:
    """
    手动纠偏某张器材的拥有状态与练度（写入 config/equip_overrides.json，热更受保护）：
    - owned=True：强制并入 owned_cards（打 manual_override=True），支持补录未上场 SSR 或微调破/觉；
    - owned=False：强制从 owned_cards 剔除（加入 excluded_cfg_ids）。
    """
    cfg_str = str(cfg_id).strip()
    if not cfg_str.isdigit():
        return {"ok": False, "error": f"无效器材 ID: {cfg_id}"}
    cid_int = int(cfg_str)
    lv = max(1, min(50, int(level)))
    br = max(0, min(4, int(break_level)))
    aw = max(0, min(3, int(awake_level)))

    overrides_file = _get_equip_overrides_file(ensure_parent=True)
    with _SYNC_LOCK, storage_io.path_lock(overrides_file):
        ov = load_equip_overrides()
        owned_map = dict(ov["owned_overrides"])
        excl_set = set(ov["excluded_cfg_ids"])
        lww_meta = dict(ov.get("_lww_meta") or {}) if isinstance(ov.get("_lww_meta"), dict) else {}
        now_ts = round(time.time(), 3)
        if owned:
            excl_set.discard(cfg_str)
            owned_map[cfg_str] = {
                "cfg_id": cid_int,
                "level": lv,
                "break_level": br,
                "awake_level": aw,
                "updated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
                "_updated_at": now_ts,
            }
            lww_meta[cfg_str] = {"mode": "owned", "_updated_at": now_ts, "_deleted": False}
        else:
            owned_map.pop(cfg_str, None)
            excl_set.add(cfg_str)
            lww_meta[cfg_str] = {"mode": "excluded", "_updated_at": now_ts, "_deleted": False}
        _save_equip_overrides({
            "owned_overrides": owned_map,
            "excluded_cfg_ids": sorted(excl_set, key=int),
            "_lww_meta": lww_meta,
        })
    return {
        "ok": True,
        "cfg_id": cid_int,
        "owned": bool(owned),
        "level": lv,
        "break_level": br,
        "awake_level": aw,
    }


def clear_equip_override(cfg_id: int | str) -> dict:
    """清除指定器材的手动纠偏，恢复为日志自动识别结果，并写入云同步清除墓碑。"""
    cfg_str = str(cfg_id).strip()
    if not cfg_str.isdigit():
        return {"ok": False, "error": f"无效器材 ID: {cfg_id}"}
    overrides_file = _get_equip_overrides_file(ensure_parent=True)
    with _SYNC_LOCK, storage_io.path_lock(overrides_file):
        ov = load_equip_overrides()
        owned_map = dict(ov["owned_overrides"])
        excl_set = set(ov["excluded_cfg_ids"])
        lww_meta = dict(ov.get("_lww_meta") or {}) if isinstance(ov.get("_lww_meta"), dict) else {}
        changed = (cfg_str in owned_map) or (cfg_str in excl_set)
        owned_map.pop(cfg_str, None)
        excl_set.discard(cfg_str)
        if changed:
            lww_meta[cfg_str] = {"mode": "cleared", "_updated_at": round(time.time(), 3), "_deleted": True}
        payload: dict = {
            "owned_overrides": owned_map,
            "excluded_cfg_ids": sorted(excl_set, key=int),
        }
        if lww_meta:
            payload["_lww_meta"] = lww_meta
        _save_equip_overrides(payload)
    return {"ok": True, "cfg_id": int(cfg_str), "cleared": changed}


def apply_equip_overrides(
    equip_pool: dict,
    guide_db: Optional[dict] = None,
    overrides: Optional[dict] = None,
) -> dict:
    """将 config/equip_overrides.json 实时叠加到日志器材池，返回生效视图（不修改原字典）。"""
    base = dict(equip_pool or {})
    owned_cards = {
        str(k): dict(v) for k, v in (base.get("owned_cards") or {}).items() if isinstance(v, dict)
    }
    borrowed_cards = {
        str(k): dict(v) for k, v in (base.get("borrowed_cards") or {}).items() if isinstance(v, dict)
    }
    ov = overrides if isinstance(overrides, dict) else load_equip_overrides()
    owned_ov = ov.get("owned_overrides") or {}
    excluded_ids = [str(x) for x in (ov.get("excluded_cfg_ids") or []) if str(x).isdigit()]

    equips_meta = (guide_db or {}).get("equipments") if isinstance(guide_db, dict) else {}
    if not isinstance(equips_meta, dict):
        equips_meta = {}

    # 若缓存中残留旧版占位名（如「器材36004」/空串），实时用正式器材库名称纠正
    for bucket in (owned_cards, borrowed_cards):
        for cfg_str, entry in bucket.items():
            cur_name = str(entry.get("name") or "").strip()
            if not cur_name or cur_name == f"器材{cfg_str}":
                meta = equips_meta.get(cfg_str) or (equips_meta.get(int(cfg_str)) if str(cfg_str).isdigit() else None)
                if isinstance(meta, dict) and meta.get("name"):
                    entry["name"] = str(meta["name"])

    for cfg_str in excluded_ids:
        owned_cards.pop(cfg_str, None)
        if cfg_str in borrowed_cards:
            borrowed_cards[cfg_str]["manual_override"] = True
            borrowed_cards[cfg_str]["override_mode"] = "excluded"

    for cfg_str, item in owned_ov.items():
        if not isinstance(item, dict) or not str(cfg_str).isdigit():
            continue
        cid_int = int(cfg_str)
        prev = owned_cards.get(cfg_str) or borrowed_cards.get(cfg_str) or {}
        meta = equips_meta.get(cfg_str) or equips_meta.get(cid_int) or {}
        name = (
            prev.get("name")
            or (meta.get("name") if isinstance(meta, dict) else "")
            or f"器材{cid_int}"
        )
        merged = dict(prev)
        merged.update({
            "card_id": int(prev.get("card_id") or 0),
            "cfg_id": cid_int,
            "name": str(name),
            "level": max(1, min(50, int(item.get("level", 50) or 50))),
            "break_level": max(0, min(4, int(item.get("break_level", 4) if item.get("break_level") is not None else 4))),
            "awake_level": max(0, min(3, int(item.get("awake_level", 0) or 0))),
            "manual_override": True,
            "override_mode": "owned",
        })
        merged.pop("borrow_friend", None)
        owned_cards[cfg_str] = merged
        borrowed_cards.pop(cfg_str, None)

    base["owned_cards"] = owned_cards
    base["borrowed_cards"] = borrowed_cards
    unknown_cfg_ids = sorted(
        {
            int(cfg_str)
            for bucket in (owned_cards, borrowed_cards)
            for cfg_str in bucket.keys()
            if str(cfg_str).isdigit() and str(cfg_str) not in equips_meta and int(cfg_str) not in equips_meta
        }
    )
    base["unknown_cfg_ids"] = unknown_cfg_ids
    base["manual_overrides"] = {
        "owned_cfg_ids": sorted(owned_ov.keys(), key=int),
        "excluded_cfg_ids": excluded_ids,
    }
    return base


def compute_equip_freshness(dirty_events: list[dict], last_sweep_mtime: float = 0.0) -> dict:
    """计算器材池新鲜度三态（verified | dirty | log_only）。"""
    sweep_ts = float(last_sweep_mtime or 0.0)
    unverified = [
        ev for ev in (dirty_events or [])
        if isinstance(ev, dict) and float(ev.get("mtime") or 0.0) > sweep_ts
    ]
    reasons: list[str] = []
    for ev in reversed(unverified):
        lbl = str(ev.get("label") or EQUIP_DIRTY_EVENT_LABELS.get(str(ev.get("event") or ""), "")).strip()
        if lbl and lbl not in reasons:
            reasons.append(lbl)
        if len(reasons) >= 4:
            break
    if sweep_ts > 0.0 and not unverified:
        return {
            "state": "verified",
            "label": "已核验最新",
            "hint": "已完成完整画面盘点，之后未检测到器材抽卡或变动。",
            "dirty_reasons": [],
            "dirty_count": 0,
        }
    if unverified:
        return {
            "state": "dirty",
            "label": "检测到变动",
            "hint": f"检测到近期{'、'.join(reasons[:3])}，建议刷新同步或手动补录核对。",
            "dirty_reasons": reasons,
            "dirty_count": len(unverified),
        }
    return {
        "state": "log_only",
        "label": "仅日志推算",
        "hint": "当前仅根据已上场育成日志自动推导；未上场 SSR 可在下方手动补录。",
        "dirty_reasons": [],
        "dirty_count": 0,
    }


def load_equip_data(force_reload: bool = False) -> tuple[dict, dict, dict]:
    """返回 (guide_db, equip_pool, chars_by_id)；equip_pool 已实时叠加 config/equip_overrides.json。"""
    global _CACHED_DATA, _CACHED_MTIMES, _CACHED_PATHS
    with _CACHE_LOCK:
        equip_pool_file = _get_equip_pool_file()
        equip_overrides_file = _get_equip_overrides_file()
        cur_paths = (equip_pool_file, equip_overrides_file)
        cur_mtimes = (
            _file_sig(GUIDE_DB_FILE),
            _file_sig(equip_pool_file),
            _file_sig(CHARS_FILE),
            _file_sig(equip_overrides_file),
        )
        if (
            _CACHED_DATA is not None
            and not force_reload
            and _CACHED_PATHS == cur_paths
            and _CACHED_MTIMES == cur_mtimes
        ):
            return _CACHED_DATA

        guide_db = {"equipments": {}}
        if os.path.exists(GUIDE_DB_FILE):
            try:
                with open(GUIDE_DB_FILE, encoding="utf-8") as f:
                    loaded_gd = json.load(f)
                if isinstance(loaded_gd, dict):
                    guide_db = loaded_gd
            except Exception as exc:
                storage_io.log_throttled_error("equipment_advisor.load_guide_db", exc, context=GUIDE_DB_FILE)
        raw_equip_pool = {"owned_cards": {}, "borrowed_cards": {}}
        if os.path.exists(equip_pool_file):
            try:
                with open(equip_pool_file, encoding="utf-8") as f:
                    loaded_ep = json.load(f)
                if isinstance(loaded_ep, dict):
                    raw_equip_pool = loaded_ep
            except Exception as exc:
                storage_io.log_throttled_error("equipment_advisor.load_equip_pool", exc, context=equip_pool_file)
        equip_pool = apply_equip_overrides(raw_equip_pool, guide_db)
        chars_by_id = game_constants.load_characters_by_id(path=CHARS_FILE, players_only=True)
        _CACHED_DATA = (guide_db, equip_pool, chars_by_id)
        _CACHED_MTIMES = cur_mtimes
        _CACHED_PATHS = cur_paths
        return _CACHED_DATA


def get_equip_icon_path(eq: dict) -> str:
    fn = eq.get("icon_file") or ""
    if fn:
        p = os.path.join(ICONS_DIR, fn)
        if os.path.exists(p):
            return p
    return ""


def _resolve_equip_sync_dirs(
    docs_dir: Optional[str] = None,
    log_dir: Optional[str] = None,
) -> tuple[str, str]:
    if docs_dir is not None or log_dir is not None:
        d_dir = str(docs_dir or "").strip()
        l_dir = str(log_dir or "").strip()
        if l_dir and not d_dir:
            norm_l = os.path.normpath(l_dir)
            d_dir = os.path.dirname(norm_l) if os.path.basename(norm_l).lower() == "logs" else norm_l
        elif d_dir and not l_dir:
            cand_l = os.path.join(d_dir, "Logs")
            if os.path.isdir(cand_l):
                l_dir = cand_l
        return d_dir, l_dir
    return resolve_game_dirs(interactive_on_missing=False)


_ENTRY_RE = re.compile(
    r"\{\s*awake_level\s*=\s*(\d+)[^}]*?break_level\s*=\s*(\d+)[^}]*?card_id\s*=\s*(\d+)[^}]*?cfg_id\s*=\s*(\d+)[^}]*?level\s*=\s*(\d+)",
    re.S,
)
_BORROW_DATA_RE = re.compile(r"supactor_data\s*=\s*\{([^}]*)\}", re.S)
_NICK_RE = re.compile(r'nick_name\s*=\s*"([^"]+)"')
_CARD_ID_IN_TABLE_RE = re.compile(r"\[\s*\d+\s*\]\s*=\s*(\d+)")
_UPGRADE_REQ_RE = re.compile(r"card\.cs_supactor_upgrade\b[^{]*\{([^}]*)\}")
_BREAK_REQ_RE = re.compile(r"card\.cs_supactor_break_upgrade\b[^{]*\{([^}]*)\}")


def _parse_borrow_info_block(blk: str) -> tuple[Optional[int], bool, str, Optional[tuple[int, int, int, int, int]]]:
    """
    解析 supactor_borrow_info = { ... } 块：
    返回 (borrow_cid, is_empty_borrow, nick_name, optional_card_tuple)。
    """
    dm = _BORROW_DATA_RE.search(blk)
    if not dm:
        return None, False, "", None
    inner = dm.group(1).strip()
    if not inner:
        return None, True, "", None
    cid_m = re.search(r"card_id\s*=\s*(\d+)", inner)
    if not cid_m:
        return None, False, "", None
    cid = int(cid_m.group(1))
    if cid <= 0:
        return None, True, "", None
    nm = _NICK_RE.search(blk)
    nick = nm.group(1).strip() if nm else ""
    em = _ENTRY_RE.search("{" + inner + "}")
    tup = tuple(map(int, em.groups())) if em else None
    return cid, False, nick, tup


_LOG_LINE_TS_RE = re.compile(r"^\ufeff?\[(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\]")


def _parse_log_line_ts(line: str, fallback_mtime: float) -> float:
    """
    解析游戏日志行首的 `[MM-DD HH:MM:SS]` 真实事件时间戳（防止运行中日志持续追加导致旧事件 mtime 漂移）。
    若日志行不含时间戳（例如精简测试夹具），平滑回退至 fallback_mtime。
    """
    m = _LOG_LINE_TS_RE.match(line or "")
    if not m:
        return float(fallback_mtime)
    try:
        mon, day, hh, mm, ss = (int(x) for x in m.groups())
        ref_tm = time.localtime(fallback_mtime)
        year = ref_tm.tm_year
        cand = time.mktime((year, mon, day, hh, mm, ss, 0, 0, -1))
        if cand > fallback_mtime + 86400.0:
            cand = time.mktime((year - 1, mon, day, hh, mm, ss, 0, 0, -1))
        elif cand < fallback_mtime - 300 * 86400.0:
            cand = time.mktime((year + 1, mon, day, hh, mm, ss, 0, 0, -1))
        return float(cand)
    except Exception:
        return float(fallback_mtime)


def _scan_single_equip_log(
    lp: str,
    log_name: str,
    log_mtime: float,
    id_to_name: dict[int, str],
    *,
    active_role_id: str = "",
    is_primary_active: bool = True,
    filter_by_role: bool = False,
) -> dict:
    """按行流式扫描单份游戏日志，提取器材实例、5 重官方归属实锤、实时升级/突破及库存变动脏标（支持同进程切号行级隔离）。"""
    seen_cards: dict[int, dict] = {}
    own_cids: set[int] = set()
    borrow_cids: set[int] = set()
    borrow_nicks: dict[int, str] = {}
    upgrade_levels: dict[int, int] = {}
    upgrade_breaks: dict[int, int] = {}
    dirty_by_key: dict[str, dict] = {}
    has_relevant_data = False
    role_tracker = RoleIdentityTracker() if filter_by_role else None

    cur_line_ts = round(float(log_mtime), 3)

    def _record_card(aw: int, br: int, cid: int, cfg: int, lv: int) -> None:
        if cid <= 0 or cfg <= 0:
            return
        prev = seen_cards.get(cid)
        if not prev or (lv, br, aw) > (prev["level"], prev["break_level"], prev["awake_level"]):
            seen_cards[cid] = {
                "card_id": cid,
                "cfg_id": cfg,
                "name": id_to_name.get(cfg, f"器材{cfg}"),
                "level": lv,
                "break_level": br,
                "awake_level": aw,
                "log_seen_at": max(cur_line_ts, float((prev or {}).get("log_seen_at") or 0.0)),
            }
        elif cur_line_ts > float(prev.get("log_seen_at") or 0.0):
            prev["log_seen_at"] = cur_line_ts

    def _record_dirty(ev_key: str, line_ts: float) -> None:
        nonlocal has_relevant_data
        has_relevant_data = True
        ts_val = round(float(line_ts), 3)
        prev = dirty_by_key.get(ev_key)
        if prev is None or ts_val >= float(prev.get("mtime") or 0.0):
            dirty_by_key[ev_key] = {
                "event": ev_key,
                "label": EQUIP_DIRTY_EVENT_LABELS.get(ev_key, ev_key),
                "log": log_name,
                "mtime": ts_val,
            }

    in_borrow = False
    borrow_buf: list[str] = []
    pending_borrow_active = False
    pending_borrow_cid: Optional[int] = None
    pending_borrow_empty = False
    pending_borrow_gap = 0

    in_sup = False
    sup_buf: list[str] = []
    sup_brace_depth = 0

    in_card_ids = False
    card_ids_buf: list[str] = []

    pending_upgrade_cid: Optional[int] = None
    pending_break_cid: Optional[int] = None

    def _finish_borrow_block() -> None:
        nonlocal in_borrow, borrow_buf, pending_borrow_active, pending_borrow_cid, pending_borrow_empty, pending_borrow_gap, has_relevant_data
        blk = "".join(borrow_buf)
        in_borrow = False
        borrow_buf = []
        bcid, is_empty, nick, tup = _parse_borrow_info_block(blk)
        if bcid is not None:
            has_relevant_data = True
            borrow_cids.add(bcid)
            if nick:
                borrow_nicks[bcid] = nick
            if tup is not None:
                _record_card(*tup)
            pending_borrow_active = True
            pending_borrow_cid = bcid
            pending_borrow_empty = False
            pending_borrow_gap = 0
        elif is_empty:
            has_relevant_data = True
            pending_borrow_active = True
            pending_borrow_cid = None
            pending_borrow_empty = True
            pending_borrow_gap = 0

    def _finish_sup_block() -> None:
        nonlocal in_sup, sup_buf, sup_brace_depth, pending_borrow_active, pending_borrow_cid, pending_borrow_empty, has_relevant_data
        blk = "".join(sup_buf)
        in_sup = False
        sup_buf = []
        sup_brace_depth = 0
        block_cids: list[int] = []
        for m in _ENTRY_RE.finditer(blk):
            aw, br, cid, cfg, lv = map(int, m.groups())
            _record_card(aw, br, cid, cfg, lv)
            block_cids.append(cid)
        if block_cids:
            has_relevant_data = True
            if pending_borrow_active:
                if pending_borrow_empty:
                    own_cids.update(block_cids)
                elif pending_borrow_cid is not None:
                    for cid in block_cids:
                        if cid != pending_borrow_cid:
                            own_cids.add(cid)
        pending_borrow_active = False
        pending_borrow_cid = None
        pending_borrow_empty = False

    def _finish_card_ids_block() -> None:
        nonlocal in_card_ids, card_ids_buf, has_relevant_data
        blk = "".join(card_ids_buf)
        in_card_ids = False
        card_ids_buf = []
        for m in _CARD_ID_IN_TABLE_RE.finditer(blk):
            cid = int(m.group(1))
            if cid > 0:
                own_cids.add(cid)
                has_relevant_data = True

    with open(lp, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if line.startswith("[") or line.startswith("\ufeff["):
                cur_line_ts = round(float(_parse_log_line_ts(line, log_mtime)), 3)
            if role_tracker is not None:
                prev_rid = role_tracker.role_id
                prev_allowed = (
                    (not prev_rid and is_primary_active)
                    or (bool(prev_rid) and prev_rid == active_role_id)
                )
                role_tracker.feed_line(line)
                cur_rid = role_tracker.role_id
                if cur_rid != prev_rid:
                    if prev_allowed:
                        if in_borrow:
                            _finish_borrow_block()
                        if in_sup:
                            _finish_sup_block()
                        if in_card_ids:
                            _finish_card_ids_block()
                    else:
                        in_borrow = False
                        borrow_buf = []
                        in_sup = False
                        sup_buf = []
                        sup_brace_depth = 0
                        in_card_ids = False
                        card_ids_buf = []
                    pending_borrow_active = False
                    pending_borrow_cid = None
                    pending_borrow_empty = False
                    pending_borrow_gap = 0
                    pending_upgrade_cid = None
                    pending_break_cid = None
                cur_allowed = (
                    (not cur_rid and is_primary_active)
                    or (bool(cur_rid) and cur_rid == active_role_id)
                )
                if not cur_allowed:
                    continue
            if pending_borrow_active and not in_sup:
                pending_borrow_gap += 1
                if pending_borrow_gap > 15:
                    pending_borrow_active = False
                    pending_borrow_cid = None
                    pending_borrow_empty = False

            # 1. 正在收集 supactor_borrow_info
            if in_borrow:
                if "supactor_dict" in line:
                    _finish_borrow_block()
                    # 当前行含 supactor_dict，交由下方继续处理
                else:
                    borrow_buf.append(line)
                    if "supactor_data" in line and "}" in line:
                        _finish_borrow_block()
                        continue
                    if len(borrow_buf) > 60 or "trammel_dict" in line or "note_dict" in line:
                        _finish_borrow_block()
                    continue

            # 2. 正在收集 supactor_dict
            if in_sup:
                sup_buf.append(line)
                sup_brace_depth += line.count("{") - line.count("}")
                if (
                    len(sup_buf) > 120
                    or sup_brace_depth <= 0
                    or "trammel_dict" in line
                    or "note_dict" in line
                ):
                    _finish_sup_block()
                continue

            # 3. 正在收集 supactor_card_ids
            if in_card_ids:
                card_ids_buf.append(line)
                if "}" in line or len(card_ids_buf) > 20:
                    _finish_card_ids_block()
                continue

            # 4. 捕获新块起点（严格忽略折叠态 {...}）
            if "supactor_borrow_info" in line and "{...}" not in line and "{" in line:
                in_borrow = True
                borrow_buf = [line]
                if "supactor_data" in line and "}" in line:
                    _finish_borrow_block()
                continue

            if "supactor_dict" in line and "{...}" not in line and "{" in line:
                in_sup = True
                sup_buf = [line]
                sup_brace_depth = line.count("{") - line.count("}")
                if sup_brace_depth <= 0 or "trammel_dict" in line or "note_dict" in line:
                    _finish_sup_block()
                continue

            if "supactor_card_ids" in line and "{...}" not in line and "{" in line:
                in_card_ids = True
                card_ids_buf = [line]
                if "}" in line:
                    _finish_card_ids_block()
                continue

            # 5. 捕获升级/突破实时自有实锤
            if "card.cs_supactor_upgrade" in line:
                if "request_call:" in line:
                    um = _UPGRADE_REQ_RE.search(line)
                    if um:
                        inner = um.group(1)
                        cm = re.search(r"card_id\s*=\s*(\d+)", inner)
                        if cm:
                            cid = int(cm.group(1))
                            if cid > 0:
                                own_cids.add(cid)
                                pending_upgrade_cid = cid
                                _record_dirty("card.cs_supactor_upgrade", _parse_log_line_ts(line, log_mtime))
                elif "dispatch:" in line and pending_upgrade_cid is not None:
                    if re.search(r"result\s*=\s*true\b", line):
                        lm = re.search(r"\blevel\s*=\s*(\d+)", line)
                        if lm:
                            lv = int(lm.group(1))
                            if lv > upgrade_levels.get(pending_upgrade_cid, 0):
                                upgrade_levels[pending_upgrade_cid] = lv
                    pending_upgrade_cid = None
                continue

            if "card.cs_supactor_break_upgrade" in line:
                if "request_call:" in line:
                    bm = _BREAK_REQ_RE.search(line)
                    if bm:
                        cm = re.search(r"card_id\s*=\s*(\d+)", bm.group(1))
                        if cm:
                            cid = int(cm.group(1))
                            if cid > 0:
                                own_cids.add(cid)
                                pending_break_cid = cid
                                _record_dirty("card.cs_supactor_break_upgrade", _parse_log_line_ts(line, log_mtime))
                elif "dispatch:" in line and pending_break_cid is not None:
                    if re.search(r"result\s*=\s*true\b", line):
                        brm = re.search(r"break_level\s*=\s*(\d+)", line)
                        if brm:
                            br = int(brm.group(1))
                            if br > upgrade_breaks.get(pending_break_cid, -1):
                                upgrade_breaks[pending_break_cid] = br
                    pending_break_cid = None
                continue

            # 6. 库存变动脏标事件
            if "card.sc_add_supactor" in line:
                _record_dirty("card.sc_add_supactor", _parse_log_line_ts(line, log_mtime))
            elif "card.sc_remove_supactor" in line:
                _record_dirty("card.sc_remove_supactor", _parse_log_line_ts(line, log_mtime))
            elif "gacha_result_view_supactor" in line:
                _record_dirty("gacha_result_view_supactor", _parse_log_line_ts(line, log_mtime))

    if in_borrow:
        _finish_borrow_block()
    if in_sup:
        _finish_sup_block()
    if in_card_ids:
        _finish_card_ids_block()

    return {
        "seen_cards": seen_cards,
        "own_cids": own_cids,
        "borrow_cids": borrow_cids,
        "borrow_nicks": borrow_nicks,
        "upgrade_levels": upgrade_levels,
        "upgrade_breaks": upgrade_breaks,
        "dirty_events": list(dirty_by_key.values()),
        "has_relevant_data": has_relevant_data,
    }


def sync_equip_pool(
    docs_dir: Optional[str] = None,
    log_dir: Optional[str] = None,
    force_rescan: bool = False,
    max_logs: int = 80,
) -> dict:
    """
    只读扫描游戏本地 ob_* 缓存与近期日志，采用 5 重官方真值判定归属并增量同步至 data/equip_pool.json：
    1. supactor_borrow_info 配对 supactor_dict（借卡 100% 精准识别 + 全自有局空表识别）
    2. supactor_card_ids 开局自有卡表
    3. card.cs_supactor_upgrade / card.cs_supactor_break_upgrade 实时自有实锤与等级/突破同步
    4. last_edu_supactor_*.json 的 source_type == 2 / != 2 双向归属
    5. new_supactor.json 正向自有补充（绝不做负向排他）
    检测到旧版无 schema_version<2 缓存时自动洗白重建；返回值实时叠加 config/equip_overrides.json。
    """
    global _CACHED_DATA, _CACHED_MTIMES, _CACHED_PATHS
    equip_pool_file = _get_equip_pool_file(ensure_parent=True)
    equip_overrides_file = _get_equip_overrides_file()
    with _SYNC_LOCK, storage_io.multi_path_lock([equip_pool_file, equip_overrides_file]):
        active_docs_dir, active_log_dir = _resolve_equip_sync_dirs(docs_dir=docs_dir, log_dir=log_dir)
        has_valid_docs = bool(active_docs_dir and os.path.isdir(active_docs_dir))
        has_valid_logs = bool(active_log_dir and os.path.isdir(active_log_dir))

        cached = {
            "schema_version": 0,
            "total_owned_card_ids_in_cache": 0,
            "owned_cards": {},
            "borrowed_cards": {},
            "last_edu_supactor": [],
            "scanned_logs": {},
            "dirty_events": [],
            "last_authoritative_sweep_mtime": 0.0,
        }
        has_existing_cache = os.path.exists(equip_pool_file)
        prev_serialized: Optional[str] = None
        if has_existing_cache:
            try:
                with open(equip_pool_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    cached.update(loaded)
                    prev_serialized = json.dumps(loaded, sort_keys=True, ensure_ascii=False)
            except Exception:
                pass

        guide_db, _, _ = load_equip_data()
        if not has_valid_docs and not has_valid_logs and not has_existing_cache:
            cached["schema_version"] = EQUIP_POOL_SCHEMA_VERSION
            cached["freshness"] = compute_equip_freshness([], 0.0)
            return apply_equip_overrides(cached, guide_db)

        cached_schema = int(cached.get("schema_version") or 0)
        auto_migrate = (
            has_existing_cache
            and cached_schema < EQUIP_POOL_SCHEMA_VERSION
            and (has_valid_docs or has_valid_logs)
        )
        effective_force = bool(force_rescan or auto_migrate)

        id_to_name: dict[int, str] = {}
        id_to_rarity: dict[int, str] = {}
        for k, eq in (guide_db.get("equipments") or {}).items():
            if isinstance(eq, dict):
                eid = int(eq.get("id") or k)
                id_to_name[eid] = str(eq.get("name") or f"器材{eid}")
                id_to_rarity[eid] = str(eq.get("rarity") or "").upper()

        last_sweep_mtime = float(cached.get("last_authoritative_sweep_mtime") or 0.0)
        if auto_migrate:
            last_sweep_mtime = 0.0

        confirmed_own_cids: set[int] = set()
        confirmed_borrow_cids: set[int] = set()
        borrow_nick_by_cid: dict[int, str] = {}
        last_loadout: list = list(cached.get("last_edu_supactor") or []) if not effective_force else []

        bdir_override = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
        active_role_id = profile_store.get_active_role_id(base_dir=bdir_override)
        is_primary_active = profile_store.is_primary_profile(base_dir=bdir_override)
        filter_logs_by_role = bool(
            active_role_id
            and (
                len(profile_store.list_profiles(base_dir=bdir_override)) > 1
                or bool(profile_store.get_primary_role_id(base_dir=bdir_override))
            )
        )
        if has_valid_docs:
            for ob_path in sorted(glob.glob(os.path.join(active_docs_dir, "ob_*"))):
                if not os.path.isdir(ob_path):
                    continue
                ob_name = os.path.basename(ob_path)
                ob_eid = ob_name[3:].strip() if ob_name.startswith("ob_") else ""
                if active_role_id and ob_eid and ob_eid != active_role_id:
                    continue
                ns_file = os.path.join(ob_path, "new_supactor.json")
                if os.path.isfile(ns_file):
                    try:
                        with open(ns_file, "r", encoding="utf-8") as f:
                            ns = json.load(f)
                        if isinstance(ns, dict):
                            for k in ns.keys():
                                if str(k).isdigit():
                                    confirmed_own_cids.add(int(k))
                        elif isinstance(ns, list):
                            for k in ns:
                                if str(k).isdigit():
                                    confirmed_own_cids.add(int(k))
                    except Exception:
                        pass
                for ls_file in sorted(glob.glob(os.path.join(ob_path, "last_edu_supactor_*.json")), key=os.path.getmtime):
                    try:
                        with open(ls_file, "r", encoding="utf-8") as f:
                            ls = json.load(f)
                        if isinstance(ls, list) and ls:
                            last_loadout = ls
                            for item in ls:
                                if not isinstance(item, dict) or not str(item.get("id", "")).isdigit():
                                    continue
                                cid = int(item["id"])
                                if cid <= 0:
                                    continue
                                if item.get("source_type") == 2:
                                    confirmed_borrow_cids.add(cid)
                                else:
                                    confirmed_own_cids.add(cid)
                    except Exception:
                        pass

        # 保留既有缓存里已确认的 card_id（若为 schema v2 下的 force_rescan 且已有权威视觉盘点，保留视觉在库卡防止旧日志复活已核销卡）
        if effective_force:
            owned_resolved = {}
            if not auto_migrate:
                for k, v in (cached.get("owned_cards") or {}).items():
                    if isinstance(v, dict) and (
                        v.get("source") == "visual_scan"
                        or (last_sweep_mtime > 0.0 and float(v.get("visual_seen_at") or 0.0) > 0.0)
                    ):
                        owned_resolved[str(k)] = dict(v)
        else:
            owned_resolved = {
                str(k): dict(v) for k, v in (cached.get("owned_cards") or {}).items() if isinstance(v, dict)
            }
        if effective_force:
            borrowed_seen = {}
            if not auto_migrate:
                for k, v in (cached.get("borrowed_cards") or {}).items():
                    if isinstance(v, dict) and v.get("source") == "visual_borrow_scan":
                        borrowed_seen[str(k)] = dict(v)
        else:
            borrowed_seen = {
                str(k): dict(v) for k, v in (cached.get("borrowed_cards") or {}).items() if isinstance(v, dict)
            }
        scanned_logs: dict[str, dict] = {} if effective_force else dict(cached.get("scanned_logs") or {})
        role_skipped_logs: dict[str, dict] = (
            {}
            if effective_force
            else (
                dict(cached.get("role_skipped_logs") or {})
                if isinstance(cached.get("role_skipped_logs"), dict)
                else {}
            )
        )
        had_role_skipped_key = "role_skipped_logs" in cached
        dirty_events: list[dict] = [] if effective_force else [
            dict(ev) for ev in (cached.get("dirty_events") or []) if isinstance(ev, dict)
        ]

        for item in owned_resolved.values():
            cid = int(item.get("card_id") or 0)
            if cid > 0:
                confirmed_own_cids.add(cid)
        for item in borrowed_seen.values():
            cid = int(item.get("card_id") or 0)
            if cid > 0:
                confirmed_borrow_cids.add(cid)

        seen_cards: dict[int, dict] = {}
        upgrade_levels: dict[int, int] = {}
        upgrade_breaks: dict[int, int] = {}

        if has_valid_logs:
            logs_desc = sorted(
                glob.glob(os.path.join(active_log_dir, "*.txt")),
                key=os.path.getmtime,
                reverse=True,
            )
            relevant_budget_used = 0
            for lp in logs_desc:
                if max_logs > 0 and relevant_budget_used >= max_logs:
                    break
                log_name = os.path.basename(lp)
                try:
                    st = os.stat(lp)
                    log_sig = {"mtime": round(st.st_mtime, 6), "size": int(st.st_size)}
                except OSError:
                    continue
                if not effective_force and scanned_logs.get(log_name) == log_sig:
                    continue
                skipped_sig = {**log_sig, "role": active_role_id} if filter_logs_by_role else None
                if filter_logs_by_role:
                    if not effective_force and role_skipped_logs.get(log_name) == skipped_sig:
                        continue
                    log_ident = extract_role_identity_from_log_file(lp, max_lines=6000)
                    log_rid = str(log_ident.get("role_id") or "").strip()
                    head_matches = (
                        (bool(log_rid) and log_rid == active_role_id)
                        or (not log_rid and is_primary_active)
                    )
                    if not head_matches:
                        all_roles = extract_all_role_identities_from_log_file(lp)
                        if not active_role_id or active_role_id not in all_roles:
                            role_skipped_logs[log_name] = skipped_sig
                            continue
                    role_skipped_logs.pop(log_name, None)
                try:
                    parsed = _scan_single_equip_log(
                        lp,
                        log_name,
                        st.st_mtime,
                        id_to_name,
                        active_role_id=active_role_id,
                        is_primary_active=is_primary_active,
                        filter_by_role=filter_logs_by_role,
                    )
                    scanned_logs[log_name] = log_sig
                    if parsed["has_relevant_data"]:
                        relevant_budget_used += 1
                    for cid, info in parsed["seen_cards"].items():
                        prev = seen_cards.get(cid)
                        if not prev or (info["level"], info["break_level"], info["awake_level"]) > (
                            prev["level"],
                            prev["break_level"],
                            prev["awake_level"],
                        ):
                            seen_cards[cid] = info
                    confirmed_own_cids.update(parsed["own_cids"])
                    confirmed_borrow_cids.update(parsed["borrow_cids"])
                    for cid, nick in parsed["borrow_nicks"].items():
                        if nick and cid not in borrow_nick_by_cid:
                            borrow_nick_by_cid[cid] = nick
                    for cid, lv in parsed["upgrade_levels"].items():
                        if lv > upgrade_levels.get(cid, 0):
                            upgrade_levels[cid] = lv
                    for cid, br in parsed["upgrade_breaks"].items():
                        if br > upgrade_breaks.get(cid, -1):
                            upgrade_breaks[cid] = br
                    # 重扫同一份进行中日志时，先移除该日志旧脏标再填入本次行级真实时间戳，自动修复旧 mtime 漂移
                    dirty_events = [ev for ev in dirty_events if str(ev.get("log") or "") != log_name]
                    if parsed["dirty_events"]:
                        dirty_events.extend(parsed["dirty_events"])
                except Exception:
                    continue

        # 将日志中实锤的升级/突破回写至已知实例（包含本轮扫描到的 seen_cards 与既有缓存 owned_resolved）
        for cid, lv in upgrade_levels.items():
            if cid in seen_cards and lv > seen_cards[cid]["level"]:
                seen_cards[cid]["level"] = lv
            for info in owned_resolved.values():
                if int(info.get("card_id") or 0) == cid and lv > int(info.get("level") or 0):
                    info["level"] = lv
        for cid, br in upgrade_breaks.items():
            if cid in seen_cards and br > seen_cards[cid]["break_level"]:
                seen_cards[cid]["break_level"] = br
            for info in owned_resolved.values():
                if int(info.get("card_id") or 0) == cid and br > int(info.get("break_level") or 0):
                    info["break_level"] = br

        # 清理任何在后续日志中被实锤为借用的旧错配卡号
        for cfg_str in list(owned_resolved.keys()):
            cid = int(owned_resolved[cfg_str].get("card_id") or 0)
            if cid > 0 and cid in confirmed_borrow_cids:
                owned_resolved.pop(cfg_str, None)

        # 严格归属分级（彻底移除旧版 `if not own_card_ids and cfg != 11004: is_own = True` 毒兜底）
        for cid, info in seen_cards.items():
            cfg_str = str(info["cfg_id"])
            if cid in confirmed_borrow_cids:
                card_entry = dict(info)
                nick = borrow_nick_by_cid.get(cid, "")
                if nick:
                    card_entry["borrow_friend"] = nick
                prev = borrowed_seen.get(cfg_str)
                if not prev or (card_entry["level"], card_entry["break_level"], card_entry["awake_level"]) > (
                    int(prev.get("level") or 0),
                    int(prev.get("break_level") or 0),
                    int(prev.get("awake_level") or 0),
                ):
                    borrowed_seen[cfg_str] = card_entry
                elif nick and not prev.get("borrow_friend"):
                    prev["borrow_friend"] = nick
            elif cid in confirmed_own_cids:
                prev = owned_resolved.get(cfg_str)
                card_rarity = id_to_rarity.get(int(info["cfg_id"]), "")
                log_seen_at = float(info.get("log_seen_at") or 0.0)
                # 存在性时间水印：若该 SSR 已在更新的完整视觉盘点中被证伪不在库，严禁旧日志复活！
                if (
                    prev is None
                    and last_sweep_mtime > 0.0
                    and (not card_rarity or card_rarity == "SSR")
                    and log_seen_at > 0.0
                    and log_seen_at <= last_sweep_mtime
                ):
                    continue
                prev_src = str((prev or {}).get("source") or "")
                # 日志真实 card_id 永远升格覆盖视觉占位条目（source=="visual_scan"），若视觉曾漏读等级(level_verified=False)则以日志真值为准
                if not prev or prev_src == "visual_scan":
                    merged_entry = dict(info)
                    if prev:
                        if prev.get("level_verified") is False:
                            merged_entry["level"] = int(info.get("level") or prev.get("level") or 50)
                        else:
                            merged_entry["level"] = max(int(merged_entry.get("level") or 0), int(prev.get("level") or 0))
                        merged_entry["break_level"] = max(int(merged_entry.get("break_level") or 0), int(prev.get("break_level") or 0))
                        merged_entry["awake_level"] = max(int(merged_entry.get("awake_level") or 0), int(prev.get("awake_level") or 0))
                        if prev.get("visual_seen_at"):
                            merged_entry["visual_seen_at"] = prev["visual_seen_at"]
                    owned_resolved[cfg_str] = merged_entry
                elif (info["level"], info["break_level"], info["awake_level"]) > (
                    int(prev.get("level") or 0),
                    int(prev.get("break_level") or 0),
                    int(prev.get("awake_level") or 0),
                ):
                    merged_entry = dict(info)
                    if prev.get("visual_seen_at"):
                        merged_entry["visual_seen_at"] = prev["visual_seen_at"]
                    owned_resolved[cfg_str] = merged_entry
                elif log_seen_at > float(prev.get("log_seen_at") or 0.0):
                    prev["log_seen_at"] = log_seen_at
            # 两者皆无（极端残缺日志）：不盲目写入 owned_resolved，避免借用卡污染自有池

        # 去重并按时间排序保留最近 20 条库存变动脏标事件
        dedup_dirty: dict[tuple[str, str], dict] = {}
        for ev in dirty_events:
            key = (str(ev.get("log") or ""), str(ev.get("event") or ""))
            if not key[1]:
                continue
            prev_ev = dedup_dirty.get(key)
            if not prev_ev or float(ev.get("mtime") or 0.0) >= float(prev_ev.get("mtime") or 0.0):
                dedup_dirty[key] = ev
        dirty_sorted = sorted(
            dedup_dirty.values(),
            key=lambda x: (float(x.get("mtime") or 0.0), str(x.get("log") or ""), str(x.get("event") or "")),
        )[-20:]

        freshness = compute_equip_freshness(dirty_sorted, last_sweep_mtime)
        existing_lenders = (
            dict(cached.get("borrow_lenders"))
            if isinstance(cached.get("borrow_lenders"), dict)
            else {}
        )

        raw_result = {
            "schema_version": EQUIP_POOL_SCHEMA_VERSION,
            "total_owned_card_ids_in_cache": max(
                len(confirmed_own_cids),
                int(cached.get("total_owned_card_ids_in_cache") or 0) if not effective_force else 0,
            ),
            "owned_cards": owned_resolved,
            "borrowed_cards": borrowed_seen,
            "borrow_lenders": existing_lenders,
            "last_edu_supactor": last_loadout,
            "scanned_logs": scanned_logs,
            "dirty_events": dirty_sorted,
            "last_authoritative_sweep_mtime": last_sweep_mtime,
            "freshness": freshness,
        }
        if isinstance(cached.get("authoritative_sweep_owned_ids"), list) and last_sweep_mtime > 0.0:
            raw_result["authoritative_sweep_owned_ids"] = list(cached["authoritative_sweep_owned_ids"])
        if role_skipped_logs or had_role_skipped_key:
            raw_result["role_skipped_logs"] = role_skipped_logs
        should_write = bool(effective_force or not has_existing_cache or prev_serialized is None)
        if not should_write:
            try:
                should_write = json.dumps(raw_result, sort_keys=True, ensure_ascii=False) != prev_serialized
            except Exception:
                should_write = True
        if should_write:
            try:
                _atomic_write_json(equip_pool_file, raw_result)
                invalidate_profile_caches()
            except Exception:
                pass
        return apply_equip_overrides(raw_result, guide_db)


def merge_visual_equip_scan(
    scanned_cards: list[dict],
    detail_updates: Optional[list[dict]] = None,
    authoritative_sweep: bool = False,
    pool_file: Optional[str] = None,
) -> dict:
    """
    将 P1-A 纯 Pillow 器材库画面盘点结果按「三层真值融合规则」写入 equip_pool.json：
    - 字段精度（谁细听谁）：保留已有日志真值 `card_id` 与更高精度字段；详情页实锤 `break_level` 可精确更新。
    - 存在性（谁新听谁）：仅当 `authoritative_sweep=True`（完整滑过 SSR 边界或全库一屏收齐）时，
      核销未见 SSR 幽灵卡并更新 `last_authoritative_sweep_mtime`，将新鲜度切换至 🟢 `verified`；
      未滑完时仅做纯增量正向合入，绝不误删未滑到的卡。
    """
    global _CACHED_DATA, _CACHED_MTIMES, _CACHED_PATHS
    equip_pool_file = _get_equip_pool_file(ensure_parent=pool_file is None)
    equip_overrides_file = _get_equip_overrides_file()
    target_file = pool_file or equip_pool_file
    now_ts = round(time.time(), 3)

    with _SYNC_LOCK, storage_io.multi_path_lock([target_file, equip_pool_file, equip_overrides_file]):
        guide_db, _, _ = load_equip_data()
        eq_map = guide_db.get("equipments") or {}
        id_to_meta: dict[int, dict] = {}
        for k, eq in eq_map.items():
            if isinstance(eq, dict):
                eid = int(eq.get("id") or k)
                id_to_meta[eid] = eq

        raw = {
            "schema_version": EQUIP_POOL_SCHEMA_VERSION,
            "total_owned_card_ids_in_cache": 0,
            "owned_cards": {},
            "borrowed_cards": {},
            "last_edu_supactor": [],
            "scanned_logs": {},
            "dirty_events": [],
            "last_authoritative_sweep_mtime": 0.0,
        }
        if os.path.exists(target_file):
            try:
                with open(target_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    raw.update(loaded)
            except Exception:
                pass

        owned_cards: dict[str, dict] = {
            str(k): dict(v) for k, v in (raw.get("owned_cards") or {}).items() if isinstance(v, dict)
        }
        added: list[int] = []
        updated: list[int] = []
        removed: list[int] = []
        seen_ssr_cfg_ids: set[int] = set()

        for card in scanned_cards or []:
            if not isinstance(card, dict):
                continue
            cid = int(card.get("cfg_id") or 0)
            if cid <= 0:
                continue
            meta = id_to_meta.get(cid, {})
            rarity = str(meta.get("rarity") or card.get("rarity") or "").upper()
            if rarity and rarity != "SSR":
                continue
            seen_ssr_cfg_ids.add(cid)
            cfg_str = str(cid)
            lv_detected = bool(card.get("level_detected", True))
            raw_lv = int(card.get("level") or 0)
            lv = max(1, min(50, raw_lv if raw_lv > 0 else 50))
            aw = max(0, min(3, int(card.get("awake_level") or 0)))
            br = max(0, min(4, int(card.get("break_level") or 0)))
            br_verified = bool(card.get("break_verified", False))
            name = str(meta.get("name") or card.get("name") or f"器材{cid}")

            prev = owned_cards.get(cfg_str)
            if prev is None:
                entry_new: dict = {
                    "card_id": 0,
                    "cfg_id": cid,
                    "name": name,
                    "level": lv,
                    "break_level": br,
                    "awake_level": aw,
                    "source": "visual_scan",
                    "visual_seen_at": now_ts,
                }
                if not lv_detected:
                    entry_new["level_verified"] = False
                owned_cards[cfg_str] = entry_new
                added.append(cid)
            else:
                changed_item = False
                # 仅当真正识别出画面等级时才更新等级，避免漏读默认 50 锁死已有真实低等级
                if lv_detected and (prev.get("level_verified") is False or lv > int(prev.get("level") or 0)):
                    prev["level"] = lv
                    prev.pop("level_verified", None)
                    changed_item = True
                if aw > int(prev.get("awake_level") or 0):
                    prev["awake_level"] = aw
                    changed_item = True
                if br_verified and br != int(prev.get("break_level") or 0):
                    prev["break_level"] = br
                    changed_item = True
                elif br > int(prev.get("break_level") or 0):
                    prev["break_level"] = br
                    changed_item = True
                prev["name"] = prev.get("name") or name
                prev["visual_seen_at"] = now_ts
                if changed_item:
                    updated.append(cid)

        for det in detail_updates or []:
            if not isinstance(det, dict):
                continue
            cid = int(det.get("cfg_id") or 0)
            if cid <= 0:
                continue
            meta = id_to_meta.get(cid, {})
            if meta.get("rarity") and str(meta.get("rarity")).upper() != "SSR":
                continue
            cfg_str = str(cid)
            br = max(0, min(4, int(det.get("break_level") or 0)))
            aw = max(0, min(3, int(det.get("awake_level") or 0)))
            prev = owned_cards.get(cfg_str)
            if prev is not None:
                changed_det = False
                if br != int(prev.get("break_level") or 0):
                    prev["break_level"] = br
                    changed_det = True
                if aw > int(prev.get("awake_level") or 0):
                    prev["awake_level"] = aw
                    changed_det = True
                prev["visual_seen_at"] = now_ts
                if changed_det and cid not in updated and cid not in added:
                    updated.append(cid)

        # 完整核销：仅在 authoritative_sweep 且扫到 >= 1 张 SSR 时核销未见幽灵 SSR
        did_authoritative = bool(authoritative_sweep and seen_ssr_cfg_ids)
        if did_authoritative:
            for cfg_str in list(owned_cards.keys()):
                if not cfg_str.isdigit():
                    continue
                eid = int(cfg_str)
                meta = id_to_meta.get(eid, {})
                if meta.get("rarity") and str(meta.get("rarity")).upper() != "SSR":
                    continue
                if eid not in seen_ssr_cfg_ids:
                    owned_cards.pop(cfg_str, None)
                    removed.append(eid)
            raw["last_authoritative_sweep_mtime"] = now_ts
            raw["authoritative_sweep_owned_ids"] = sorted(str(x) for x in seen_ssr_cfg_ids)

        dirty_events = [ev for ev in (raw.get("dirty_events") or []) if isinstance(ev, dict)]
        last_sweep_mtime = float(raw.get("last_authoritative_sweep_mtime") or 0.0)
        freshness = compute_equip_freshness(dirty_events, last_sweep_mtime)

        raw["schema_version"] = EQUIP_POOL_SCHEMA_VERSION
        raw["owned_cards"] = owned_cards
        raw["freshness"] = freshness
        raw["last_visual_scan_ts"] = now_ts

        _atomic_write_json(target_file, raw)
        if os.path.abspath(target_file) == os.path.abspath(equip_pool_file):
            invalidate_profile_caches()

        return {
            "ok": True,
            "authoritative_sweep": did_authoritative,
            "seen_count": len(seen_ssr_cfg_ids),
            "added": added,
            "updated": updated,
            "removed": removed,
            "total_owned": len(owned_cards),
            "freshness": freshness,
        }


def merge_visual_borrow_lenders(
    lender_entries: list[dict],
    *,
    pool_file: Optional[str] = None,
) -> dict:
    """
    P1-C 彩蛋：将 `formation_support_select_view_v2` 顺路识别到的借卡大佬写入 `equip_pool.json` 借用元数据。
    铁律：
    - 严禁将任何借用卡写入或修改 `owned_cards`！
    - 仅更新顶层 `borrow_lenders[cfg_id]`（最多保留每卡前 12 位高练度大佬）及非自有参考 `borrowed_cards[cfg_id]`。
    """
    global _CACHED_DATA, _CACHED_MTIMES, _CACHED_PATHS
    equip_pool_file = _get_equip_pool_file(ensure_parent=pool_file is None)
    equip_overrides_file = _get_equip_overrides_file()
    target_file = pool_file or equip_pool_file
    now_ts = round(time.time(), 3)

    with _SYNC_LOCK, storage_io.multi_path_lock([target_file, equip_pool_file, equip_overrides_file]):
        guide_db, _, _ = load_equip_data()
        eq_map = guide_db.get("equipments") or {}
        id_to_meta: dict[int, dict] = {}
        for k, eq in eq_map.items():
            if isinstance(eq, dict):
                eid = int(eq.get("id") or k)
                id_to_meta[eid] = eq

        raw = {
            "schema_version": EQUIP_POOL_SCHEMA_VERSION,
            "total_owned_card_ids_in_cache": 0,
            "owned_cards": {},
            "borrowed_cards": {},
            "borrow_lenders": {},
            "last_edu_supactor": [],
            "scanned_logs": {},
            "dirty_events": [],
            "last_authoritative_sweep_mtime": 0.0,
        }
        if os.path.exists(target_file):
            try:
                with open(target_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    raw.update(loaded)
            except Exception:
                pass

        # 铁律：只读快照 owned_cards，绝不向 owned_cards 增删改任何键
        owned_snapshot = dict(raw.get("owned_cards") or {})
        borrowed_cards: dict[str, dict] = {
            str(k): dict(v) for k, v in (raw.get("borrowed_cards") or {}).items() if isinstance(v, dict)
        }
        borrow_lenders: dict[str, list[dict]] = {}
        for k, v in (raw.get("borrow_lenders") or {}).items():
            if str(k).isdigit() and isinstance(v, list):
                borrow_lenders[str(k)] = [dict(x) for x in v if isinstance(x, dict)]

        recorded = 0
        touched_cfgs: set[int] = set()

        for entry in lender_entries or []:
            if not isinstance(entry, dict):
                continue
            cid = int(entry.get("cfg_id") or 0)
            lender_name = str(entry.get("lender_name") or entry.get("friend") or "").strip()
            if cid <= 0 or not lender_name:
                continue
            cfg_str = str(cid)
            meta = id_to_meta.get(cid, {})
            eq_name = str(meta.get("name") or entry.get("name") or f"器材{cid}")
            lv = max(1, min(50, int(entry.get("level") or 50)))
            aw = max(0, min(3, int(entry.get("awake_level") or 0)))
            br = max(0, min(4, int(entry.get("break_level") or 0)))
            nick_fp = str(entry.get("nickname_fingerprint") or "").strip()

            cur_list = borrow_lenders.get(cfg_str, [])
            by_name: dict[str, dict] = {}
            for old in cur_list:
                oname = str(old.get("lender_name") or old.get("friend") or "").strip()
                if oname:
                    by_name[oname] = dict(old)

            prev = by_name.get(lender_name)
            new_rec = {
                "cfg_id": cid,
                "name": eq_name,
                "lender_name": lender_name,
                "level": max(lv, int(prev.get("level") or 0)) if prev else lv,
                "break_level": max(br, int(prev.get("break_level") or 0)) if prev else br,
                "awake_level": max(aw, int(prev.get("awake_level") or 0)) if prev else aw,
                "seen_at": now_ts,
                "source": "visual_borrow_scan",
            }
            if nick_fp:
                new_rec["nickname_fingerprint"] = nick_fp
            elif prev and prev.get("nickname_fingerprint"):
                new_rec["nickname_fingerprint"] = prev["nickname_fingerprint"]

            by_name[lender_name] = new_rec
            sorted_list = sorted(
                by_name.values(),
                key=lambda x: (
                    0 if not str(x.get("lender_name") or "").startswith("v_nick_") else 1,
                    -int(x.get("break_level") or 0),
                    -int(x.get("awake_level") or 0),
                    -int(x.get("level") or 0),
                    -float(x.get("seen_at") or 0.0),
                    str(x.get("lender_name") or ""),
                ),
            )[:12]
            borrow_lenders[cfg_str] = sorted_list
            touched_cfgs.add(cid)
            recorded += 1

            # 同步丰富非自有参考 borrowed_cards（仅更新借用参考信息，绝不进入 owned_cards）
            top = sorted_list[0]
            top_names = [
                str(x.get("lender_name") or "").strip()
                for x in sorted_list
                if str(x.get("lender_name") or "").strip()
            ][:5]
            prev_b = borrowed_cards.get(cfg_str)
            if prev_b is None:
                borrowed_cards[cfg_str] = {
                    "card_id": 0,
                    "cfg_id": cid,
                    "name": eq_name,
                    "level": int(top["level"]),
                    "break_level": int(top["break_level"]),
                    "awake_level": int(top["awake_level"]),
                    "borrow_friend": top["lender_name"],
                    "borrow_friends": top_names,
                    "source": "visual_borrow_scan",
                    "visual_seen_at": now_ts,
                }
            else:
                if (int(top["level"]), int(top["break_level"]), int(top["awake_level"])) > (
                    int(prev_b.get("level") or 0),
                    int(prev_b.get("break_level") or 0),
                    int(prev_b.get("awake_level") or 0),
                ):
                    prev_b["level"] = int(top["level"])
                    prev_b["break_level"] = int(top["break_level"])
                    prev_b["awake_level"] = int(top["awake_level"])
                if not prev_b.get("borrow_friend") or str(prev_b.get("borrow_friend")).startswith("v_nick_"):
                    prev_b["borrow_friend"] = top["lender_name"]
                prev_b["borrow_friends"] = top_names
                prev_b["visual_seen_at"] = now_ts

        raw["schema_version"] = EQUIP_POOL_SCHEMA_VERSION
        raw["owned_cards"] = owned_snapshot
        raw["borrowed_cards"] = borrowed_cards
        raw["borrow_lenders"] = borrow_lenders
        raw["last_borrow_lender_scan_ts"] = now_ts

        _atomic_write_json(target_file, raw)
        if os.path.abspath(target_file) == os.path.abspath(equip_pool_file):
            invalidate_profile_caches()

        return {
            "ok": True,
            "recorded": recorded,
            "touched_cfg_ids": sorted(touched_cfgs),
            "total_borrow_lender_equips": len(borrow_lenders),
        }


def _build_borrow_lender_lookup(equip_pool: Optional[dict]) -> dict[int, list[dict]]:
    """从 equip_pool.borrow_lenders 与 borrowed_cards 聚合每件器材的可借大佬列表（按练度降序）。"""
    out: dict[int, dict[str, dict]] = {}
    if not isinstance(equip_pool, dict):
        return {}

    for k, entries in (equip_pool.get("borrow_lenders") or {}).items():
        if not str(k).isdigit() or not isinstance(entries, list):
            continue
        cid = int(k)
        bucket = out.setdefault(cid, {})
        for it in entries:
            if not isinstance(it, dict):
                continue
            lname = str(it.get("lender_name") or it.get("friend") or "").strip()
            if not lname:
                continue
            bucket[lname] = {
                "lender_name": lname,
                "level": int(it.get("level") or 50),
                "break_level": int(it.get("break_level") or 0),
                "awake_level": int(it.get("awake_level") or 0),
                "seen_at": float(it.get("seen_at") or 0.0),
            }

    for k, card in (equip_pool.get("borrowed_cards") or {}).items():
        if not isinstance(card, dict):
            continue
        cid = int(card.get("cfg_id") or (int(k) if str(k).isdigit() else 0))
        if cid <= 0:
            continue
        bucket = out.setdefault(cid, {})
        names = []
        bf = str(card.get("borrow_friend") or "").strip()
        if bf:
            names.append(bf)
        for nm in (card.get("borrow_friends") or []):
            ns = str(nm or "").strip()
            if ns and ns not in names:
                names.append(ns)
        for nm in names:
            if nm not in bucket:
                bucket[nm] = {
                    "lender_name": nm,
                    "level": int(card.get("level") or 50),
                    "break_level": int(card.get("break_level") or 4),
                    "awake_level": int(card.get("awake_level") or 0),
                    "seen_at": float(card.get("visual_seen_at") or 0.0),
                }

    ranked: dict[int, list[dict]] = {}
    for cid, by_name in out.items():
        ranked[cid] = sorted(
            by_name.values(),
            key=lambda x: (
                0 if not str(x.get("lender_name") or "").startswith("v_nick_") else 1,
                -int(x.get("break_level") or 0),
                -int(x.get("awake_level") or 0),
                -int(x.get("level") or 0),
                -float(x.get("seen_at") or 0.0),
                str(x.get("lender_name") or ""),
            ),
        )
    return ranked


def _get_verified_history_borrow_cards(equip_pool: Optional[dict]) -> dict[int, dict]:
    """
    提取日志实锤借用过的历史器材池（排除未校准视觉偷拍 `visual_borrow_scan` 写入的条目）。
    仅作借卡参考信号（不强制锁死，也不假定好友未换卡）。
    """
    out: dict[int, dict] = {}
    if not isinstance(equip_pool, dict):
        return out
    for k, card in (equip_pool.get("borrowed_cards") or {}).items():
        if not isinstance(card, dict):
            continue
        if str(card.get("source") or "").strip() == "visual_borrow_scan":
            continue
        cid = int(card.get("cfg_id") or (int(k) if str(k).isdigit() else 0))
        if cid <= 0:
            continue
        out[cid] = dict(card)
    return out


def _attach_borrow_lenders(
    loadout: list[dict],
    lender_lookup: dict[int, list[dict]],
    history_borrow_map: Optional[dict[int, dict]] = None,
) -> list[dict]:
    """为配装方案中的每件器材（尤其借用卡）透传可借大佬昵称 `borrow_lender` / `borrow_friends` 与来源分层 `borrow_source`。"""
    hist_map = history_borrow_map if isinstance(history_borrow_map, dict) else {}
    out: list[dict] = []
    for item in loadout or []:
        if not isinstance(item, dict):
            continue
        cp = dict(item)
        eq = cp.get("equip") or {}
        cid = int(eq.get("id") or 0)
        lenders = lender_lookup.get(cid) or []
        names = [str(x.get("lender_name") or "").strip() for x in lenders if str(x.get("lender_name") or "").strip()]
        # 优先过滤纯指纹退化占位，仅在无真名时保留退化名
        real_names = [n for n in names if not n.startswith("v_nick_")]
        display_names = (real_names or names)[:3]
        cp["borrow_lender"] = display_names[0] if display_names else ""
        cp["borrow_friends"] = display_names
        cp["borrow_lender_details"] = lenders[:3]
        if cp.get("is_borrow"):
            cur_src = str(cp.get("borrow_source") or "").strip()
            if cur_src not in ("history", "theory"):
                cp["borrow_source"] = "history" if (cid in hist_map or bool(display_names)) else "theory"
        else:
            cp["borrow_source"] = ""
        out.append(cp)
    return out


def evaluate_skill_match(eq: dict, char_obj: dict) -> dict:
    """
    判定某件器材的金/银比赛技能是否对该球员生效，以及风格/打法是否契合：
    返回 {"active": bool, "score": float, "badge": str, "warn": str}
    """
    eid = int(eq["id"])
    if eid == CURRENT_ASSIST_EQUIP_ID:
        return {"active": True, "score": 60.0, "badge": "🏮雪原核心", "warn": ""}
    if eid in LEGACY_ASSIST_EQUIP_IDS:
        return {
            "active": False,
            "score": -20.0,
            "badge": "旧赛季协助",
            "warn": "东部剧本专属协助卡，雪原育成请改带薪火之灯",
        }

    tag = eq.get("official_tag", "通用")
    roles = set(char_obj.get("role_type") or [])
    style = char_obj.get("style", "")
    name = eq.get("name", "")
    skill_name = str(eq.get("skill_name") or "").strip()

    # 统一局外配装与局内选技的双维进攻画像口径（#77）：
    # 若器材专属金/动作技与角色站位/出手动作严重错配（如内线扣篮 PF 带三分动作卡「千金一掷/从容一箭」），
    # 局内实战选技会判为 mismatch（错配慎选），局外严禁继续发「本命」或通用满额加分。
    offense_fit_info: dict = {}
    if skill_name and char_obj.get("id"):
        try:
            try:
                import skill_advisor as _sa
            except ImportError:
                from src import skill_advisor as _sa
            offense_fit_info = _sa.evaluate_skill_name_offense_fit(
                char_obj.get("id"), skill_name, skill_mode="combat"
            )
        except Exception:
            offense_fit_info = {}
    is_offense_mismatch = offense_fit_info.get("offense_fit") == "mismatch"

    # 1. 通用类 / SR行为卡 / R过渡件 / 未分类基础件
    if tag.startswith("通用") or tag in ("行为卡(SR)", "过渡件(R)", "待确认"):
        rarity = eq.get("rarity", "SSR")
        if is_offense_mismatch:
            return {
                "active": False,
                "score": -8.0 if rarity == "SSR" else -4.0,
                "badge": "",
                "warn": "",
            }
        if rarity == "SSR":
            bonus = 18.0
            badge = "✅通用生效"
        elif rarity == "SR":
            bonus = 6.0
            badge = "✅SR过渡生效"
        else:
            bonus = 2.0
            badge = "✅R基础过渡"
        # 特殊反协同检查：都大会冠军戒指(突分狂热) 给纯得分手会稀释自身球权
        if name == "都大会冠军戒指" and ("得分手" in roles and "组织者" not in roles):
            return {"active": True, "score": -8.0, "badge": "⚠️稀释主C球权", "warn": "突分战术会分走自得分主C球权"}
        return {"active": True, "score": bonus, "badge": badge, "warn": ""}

    # 2. 角色定位专属类
    base_role = tag.split("/")[0].split("+")[0]
    if base_role in roles:
        if is_offense_mismatch:
            return {
                "active": False,
                "score": -14.0,
                "badge": "",
                "warn": "",
            }
        synergy_bonus = 24.0
        badge = f"✅{base_role}本命"
        # 细分卡色/打法微调
        if name == "高级智能篮球" and style in ("速度", "全能"):
            synergy_bonus += 6.0
            badge = "✅速卡得分绝配"
        elif name in ("智能跳绳", "高级跳绳A") and style in ("力量", "全能"):
            synergy_bonus += 6.0
            badge = "✅力卡得分绝配"
        elif name in ("高级充气游泳池", "高级跳绳") and style in ("技巧", "全能"):
            synergy_bonus += 6.0
            badge = "✅技卡得分绝配"
        elif name == "高级登山机" and char_obj.get("id") in (1012, 1013, 1040):
            synergy_bonus += 8.0
            badge = "✅中投本命"
        elif name == "都大会冠军戒指" and "得分手" in roles:
            synergy_bonus -= 14.0
            badge = "⚠️慎带(分球权)"
        return {"active": True, "score": synergy_bonus, "badge": badge, "warn": ""}

    # 3. 跨定位部分可用特例（快攻戒指给防守/篮板手、挡拆戒指给高运控）
    if name == "地区预选冠军戒指" and (roles & {"防守者", "篮板手"}):
        return {"active": True, "score": 16.0, "badge": "✅防板快攻可用", "warn": ""}

    # 4. 定位不匹配 -> 金技能比赛空转！仅吃育成训练面板
    return {
        "active": False,
        "score": -22.0,
        "badge": f"⚠️需{base_role}(金技空转)",
        "warn": f"{name}金技限定『{base_role}』，{char_obj.get('short_name','该角色')}({'/'.join(roles) or '无'})带它仅吃训练白值",
    }


HUD_CONFIG_FILE = os.path.join(BASE_DIR, "config", "hud_config.json")


def _resolve_focus_stat_name(focus_stat: Any = _UNSET) -> str:
    """解析专项偏科属性名；显式传入 focus_stat 时绕开 hud_config.json（None/空串表示禁用）。"""
    if focus_stat is not _UNSET:
        if focus_stat is None:
            return ""
        if isinstance(focus_stat, int):
            return STAT_NAMES.get(focus_stat, "")
        raw = str(focus_stat).strip()
        if not raw or raw.lower() in ("none", "null", "off", "无", "均衡", "pure", "0"):
            return ""
        if raw.isdigit():
            return STAT_NAMES.get(int(raw), "")
        if raw in TRAIN_NAME_TO_ID:
            return raw
        return ""
    return _load_active_focus_stat_name()


def _load_active_focus_stat_name() -> str:
    """读取 config/hud_config.json 中当前开启的专项偏科属性名（关闭时返回空串）。"""
    try:
        cfg = storage_io.load_hud_config_safe(HUD_CONFIG_FILE)
        fc = cfg.get("focus") if isinstance(cfg, dict) else None
        if isinstance(fc, dict) and fc.get("stat") is not None:
            return STAT_NAMES.get(int(fc["stat"]), "")
    except Exception:
        pass
    return ""


def _score_equip_for_char(
    eq: dict,
    char_obj: dict,
    break_level: int = 4,
    focus_stat_name: str = "",
    *,
    awake_level: int = 0,
    sd_ctx: Optional[dict] = None,
) -> dict:
    """综合评估单件器材对目标球员的「比赛技能适配 + 育成推荐训练契合 + 满级三维 + 专项特化 + 高压维上限红利」。"""
    eid = int(eq["id"])
    if eid == CURRENT_ASSIST_EQUIP_ID:
        return {
            "equip": eq,
            "break_level": break_level,
            "total_score": 999.0,
            "base_power_score": 999.0,
            "cap_saved_rank": 0.0,
            "cap_bonus": 0.0,
            "train_match": "协助核心",
            "skill_eval": evaluate_skill_match(eq, char_obj),
            "icon_path": get_equip_icon_path(eq),
        }
    if eid in LEGACY_ASSIST_EQUIP_IDS:
        return {
            "equip": eq,
            "break_level": break_level,
            "total_score": 10.0,
            "base_power_score": 10.0,
            "cap_saved_rank": 0.0,
            "cap_bonus": 0.0,
            "train_match": "旧赛季协助",
            "skill_eval": evaluate_skill_match(eq, char_obj),
            "icon_path": get_equip_icon_path(eq),
        }

    rec_trains = set(char_obj.get("recommend_train") or [])
    rec_attrs = set(char_obj.get("recommend_base_attr") or [])
    pref = eq.get("preferred_training", "")

    # 训练属性契合度：命中角色双主练属性权重最高（既吃擅长率又吃推荐属性加成）
    if pref in rec_trains:
        train_score = 26.0
        train_match = f"🎯主练{pref}"
    elif pref in rec_attrs:
        train_score = 16.0
        train_match = f"👍副推{pref}"
    elif pref in ("弹跳", "体能", "防守"):
        train_score = 8.0
        train_match = f"辅练{pref}"
    else:
        train_score = 2.0
        train_match = f"错位{pref}"

    skill_ev = evaluate_skill_match(eq, char_obj)
    comm_sc = COMMUNITY_TIER_SCORE.get(eq.get("community_tier", "未上榜"), 12.0)
    # 若金技能根本不触发，社区实战榜高分（如进阶教练手册的夯档续航）不能虚加到比赛端，仅保留少量通用底分
    eff_comm_sc = comm_sc if skill_ev["active"] else 4.0

    stat_sc = STAT_TIER_SCORE.get(eq.get("stat_tier", "C"), 10.0) + eq.get("lv50_composite", 85) * 0.12
    # 突破等级折算（满破4破=1.0，3破45级≈0.88，2破40级≈0.74，0~1破明显打折）
    br_mult = {4: 1.0, 3: 0.89, 2: 0.76, 1: 0.64, 0: 0.52}.get(int(break_level), 1.0)

    # 若开启专项特化（如投射协会赛），给擅长目标训练且金技有效的器材温和提权
    focus_bonus = 0.0
    if focus_stat_name and pref == focus_stat_name:
        focus_bonus = 11.0 if skill_ev["active"] else 4.0
        train_match = f"🎯{focus_stat_name}特化·{train_match}"

    base_total = (train_score + stat_sc) * br_mult + skill_ev["score"] + eff_comm_sc + focus_bonus

    # 高压撞顶维度上限卡红利（4 破 +100 / 1★+ 冒头上限，如一砖入魂/起跳之星/神谕之牌/充能汉堡/千金一掷/瓶中青芽）
    cap_saved_rank = 0.0
    cap_bonus = 0.0
    if isinstance(sd_ctx, dict):
        _s_pid, cap_map = _csd.get_equip_card_stat_and_cap(
            {"id": eid, "equip": eq, "break_level": int(break_level), "awake_level": int(awake_level)}
        )
        dim_dist = sd_ctx.get("dim_dist") or {}
        for c_pid, add_h in cap_map.items():
            dd = dim_dist.get(c_pid)
            if not dd or float(dd.get("ov_before", 0.0)) <= 20.0 or add_h <= 0.0:
                continue
            ov_after = _csd.calc_overflow(dd["mu"], dd["h_base"] + add_h, dd["s"])
            cap_saved_rank += max(0.0, float(dd["ov_before"]) - ov_after)
        if cap_saved_rank > 0.0:
            raw_cb = min(14.0, cap_saved_rank * 0.085)
            cap_bonus = raw_cb if skill_ev["active"] else (raw_cb * 0.35)

    total = base_total + cap_bonus
    return {
        "equip": eq,
        "break_level": break_level,
        "total_score": round(total, 1),
        "base_power_score": round(base_total, 1),
        "cap_saved_rank": round(cap_saved_rank, 1),
        "cap_bonus": round(cap_bonus, 1),
        "train_match": train_match,
        "skill_eval": skill_ev,
        "icon_path": get_equip_icon_path(eq),
    }


def classify_loadout_pattern(loadout: list[dict], char_obj: dict) -> dict:
    """
    统计除协助核心（薪火之灯/旧赛季口哨）外的 4 张实战器材训练位分布与上限卡数量。
    雪原（ch6）高产流派下不再贴「半集中/偏水桶」等旧赛季价值标签，仅客观呈现训练位分布与上限卡含金量。
    `archetype` 字段保留既有枚举值（pvp_31/pvp_22/hybrid/score_balanced）供内部兼容校验。
    """
    non_whistle = [x for x in (loadout or []) if int(x["equip"]["id"]) not in ALL_ASSIST_EQUIP_IDS]
    rec_trains = list(char_obj.get("recommend_train") or [])
    counts: dict[str, int] = {}
    cap_card_count = 0
    for item in non_whistle:
        pt = item["equip"].get("preferred_training") or "其他"
        counts[pt] = counts.get(pt, 0) + 1
        _s_pid, cap_map = _csd.get_equip_card_stat_and_cap(item)
        if any(float(v or 0.0) > 0.0 for v in cap_map.values()):
            cap_card_count += 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0] not in rec_trains, kv[0]))
    shape = "+".join(str(v) for _, v in ordered) if ordered else "空"
    detail = "+".join(f"{k}×{v}" for k, v in ordered) if ordered else "无"
    detail_dots = " · ".join(f"{k}×{v}" for k, v in ordered) if ordered else "无"
    top_cnt = ordered[0][1] if ordered else 0
    sec_cnt = ordered[1][1] if len(ordered) > 1 else 0
    has_defense = counts.get("防守", 0) > 0
    rec_hits = sum(counts.get(rt, 0) for rt in rec_trains)
    primary_stat = rec_trains[0] if rec_trains else (ordered[0][0] if ordered else "")
    primary_hits = counts.get(primary_stat, 0) if primary_stat else 0

    if top_cnt >= 3:
        archetype = "pvp_31"
    elif top_cnt == 2 and sec_cnt == 2:
        archetype = "pvp_22"
    elif top_cnt == 2:
        archetype = "hybrid"
    else:
        archetype = "score_balanced"

    cap_suffix = f" · 含{cap_card_count}张上限卡" if cap_card_count > 0 else ""
    style_tag = f"分布：{detail_dots}{cap_suffix}" if ordered else ""

    return {
        "shape": shape,
        "detail": detail,
        "counts": counts,
        "archetype": archetype,
        "tag": style_tag,
        "cap_card_count": cap_card_count,
        "has_defense": has_defense,
        "rec_hits": rec_hits,
        "primary_stat": primary_stat,
        "primary_hits": primary_hits,
    }


def _get_pvp_core_stats(char_obj: dict, focus_stat_name: str = "", include_defense: bool = True) -> list[str]:
    """返回角色在 PVP 实战集中配装中允许作为核心集中维度的属性白名单（按优先级去重）。"""
    rec_trains = list(char_obj.get("recommend_train") or [])
    rec_attrs = list(char_obj.get("recommend_base_attr") or [])
    raw = []
    if focus_stat_name:
        raw.append(focus_stat_name)
    raw.extend(rec_trains)
    if include_defense:
        raw.append("防守")
    raw.extend(rec_attrs)
    ordered: list[str] = []
    for st in raw:
        if st and st not in ordered:
            ordered.append(st)
    if not ordered:
        ordered = ["投射", "弹跳", "防守"] if include_defense else ["投射", "弹跳"]
    return ordered


def _is_qualified_pvp_loadout(
    trial_loadout: list[dict],
    score_loadout: list[dict],
    char_obj: dict,
    target_mode: str,
    focus_stat_name: str = "",
    max_score_drop: float = 10.0,
) -> bool:
    """
    校验自有池拼出的训练流集中方案是否真正成立（严控降级换卡）：
    1. 阵型命中目标集中度（pvp_31 须 3+1，pvp_22 须 2+2 或 3+1）；
    2. pvp_31 主核须严守专项属性或第一主练属性，绝不因副属性库存多把主维歪凑掉；
    3. 综合战力折损严格 <= max_score_drop(默认 10.0)，且绝不为凑阵型外壳踢掉 4 破上限卡换低分非上限卡。
    """
    pat = classify_loadout_pattern(trial_loadout, char_obj)
    rec_trains = list(char_obj.get("recommend_train") or [])
    if target_mode == "pvp_31":
        if pat["archetype"] != "pvp_31":
            return False
        primary_allowed = set()
        if focus_stat_name:
            primary_allowed.add(focus_stat_name)
        elif rec_trains:
            primary_allowed.add(rec_trains[0])
        else:
            primary_allowed.update(_get_pvp_core_stats(char_obj, focus_stat_name, include_defense=False)[:1])
        tri_stats = [st for st, cnt in pat["counts"].items() if cnt >= 3]
        if not tri_stats or any(st not in primary_allowed for st in tri_stats):
            return False
    else:
        if pat["archetype"] not in ("pvp_22", "pvp_31"):
            return False
        core_allowed = set(_get_pvp_core_stats(char_obj, focus_stat_name, include_defense=True))
        concentrated_stats = [st for st, cnt in pat["counts"].items() if cnt >= 2]
        if not concentrated_stats or any(st not in core_allowed for st in concentrated_stats):
            return False

    trial_non_w = [x for x in (trial_loadout or []) if int(x["equip"]["id"]) not in ALL_ASSIST_EQUIP_IDS]
    score_non_w = [x for x in (score_loadout or []) if int(x["equip"]["id"]) not in ALL_ASSIST_EQUIP_IDS]
    if len(trial_non_w) < len(score_non_w):
        return False
    trial_sum = sum(float(x.get("total_score") or 0.0) for x in trial_non_w)
    score_sum = sum(float(x.get("total_score") or 0.0) for x in score_non_w)
    if (score_sum - trial_sum) > max_score_drop:
        return False

    # 硬护栏：严禁为凑阵型踢掉 4 破上限卡（如起跳之星/一砖入魂/神谕/汉堡/千金/青芽）换低分非上限卡
    trial_ids = {int(x["equip"]["id"]) for x in trial_non_w}
    score_ids = {int(x["equip"]["id"]) for x in score_non_w}
    dropped_cards = [x for x in score_non_w if int(x["equip"]["id"]) not in trial_ids]
    added_cards = [x for x in trial_non_w if int(x["equip"]["id"]) not in score_ids]
    if dropped_cards and added_cards:
        def _has_cap_val(it: dict) -> bool:
            _, cm = _csd.get_equip_card_stat_and_cap(it)
            return any(float(v or 0.0) > 0.0 for v in cm.values())
        dropped_caps = [x for x in dropped_cards if _has_cap_val(x)]
        added_non_caps = [x for x in added_cards if not _has_cap_val(x)]
        if dropped_caps and added_non_caps:
            max_dropped_cap_sc = max(float(x.get("total_score") or 0.0) for x in dropped_caps)
            min_added_non_cap_sc = min(float(x.get("total_score") or 0.0) for x in added_non_caps)
            if (max_dropped_cap_sc - min_added_non_cap_sc) > 4.0:
                return False
    return True


def _build_specialized_loadout(
    candidates: list[dict],
    char_obj: dict,
    whistle_entry: Optional[dict],
    target_mode: str,
    focus_stat_name: str = "",
) -> list[dict]:
    """
    训练流高配偏科集中配装构造器（显式 --mode pvp_22 / pvp_31 使用）：
    - target_mode == 'pvp_31'：协助卡 + 3 张主核心属性(严守专项/第一主练) + 1 张防守(或副主练)
    - target_mode == 'pvp_22'：协助卡 + 2 张核心属性A + 2 张核心属性B(仅限专项/推荐属性/防守，绝不拉无关属性凑假2+2)
    """
    rec_trains = list(char_obj.get("recommend_train") or [])
    by_stat: dict[str, list[dict]] = {}
    for c in candidates:
        pt = c["equip"].get("preferred_training") or ""
        by_stat.setdefault(pt, []).append(c)

    picked: list[dict] = []

    def _pick_from(stat_name: str, need: int):
        for c in by_stat.get(stat_name, []):
            if len(picked) >= 4 or need <= 0:
                break
            if c in picked:
                continue
            picked.append(c)
            need -= 1

    if target_mode == "pvp_31":
        # 严守专项属性 / 第一主练属性，不再因第二属性库存多就把第一主练歪凑掉
        primary_order = _get_pvp_core_stats(char_obj, focus_stat_name, include_defense=False)
        main_stat = ""
        if focus_stat_name and len(by_stat.get(focus_stat_name, [])) >= 2:
            main_stat = focus_stat_name
        elif rec_trains and len(by_stat.get(rec_trains[0], [])) >= 2:
            main_stat = rec_trains[0]
        else:
            main_stat = max(
                primary_order,
                key=lambda st: (min(3, len(by_stat.get(st, []))), st == focus_stat_name, st in rec_trains[:1]),
                default="",
            )
        if main_stat and len(by_stat.get(main_stat, [])) >= 2:
            _pick_from(main_stat, 3)
        sub_order = (
            [s for s in rec_trains if s != main_stat] + ["弹跳", "体能"]
            if main_stat == "防守"
            else ["防守"] + [s for s in rec_trains if s != main_stat] + ["弹跳", "体能"]
        )
        for st in sub_order:
            if len(picked) >= 4:
                break
            _pick_from(st, 4 - len(picked))
    else:
        # pvp_22：仅在专项/推荐主练/防守/副推中挑选能凑出 >=2 张卡的核心属性，绝不拉非推荐属性硬凑假 2+2
        stat_priority = _get_pvp_core_stats(char_obj, focus_stat_name, include_defense=True)
        pair_stats = [st for st in stat_priority if len(by_stat.get(st, [])) >= 2][:2]
        for st in pair_stats:
            _pick_from(st, 2)

    # 剩余空位直接按单卡综合分最高从候选中补齐至 4 张
    for c in candidates:
        if len(picked) >= 4:
            break
        if c not in picked:
            picked.append(c)

    return ([whistle_entry] if whistle_entry else []) + picked


def _pick_best_missing_ssr(
    all_candidates: list[dict],
    owned_raw: dict,
    exclude_ids: set[int],
    prefer_stat: str = "",
    *,
    history_borrow_map: Optional[dict[int, dict]] = None,
    min_floor_score: float = 0.0,
) -> Optional[dict]:
    """
    从全图鉴激活金技 SSR 中挑选 1 张高收益缺失（未拥有）器材作为好友借用卡：
    - 若历史真实借用池 (`history_borrow_map`) 中存在金技生效且分差在合理范围内的缺失 SSR（且高于自备替补底线），
      优先主推该曾借卡（`borrow_source="history"`），提高好友栏命中率；
    - 否则返回全图鉴理论最优缺失 SSR（`borrow_source="theory"`），由 UI 诚实呈现为「好友/协会自选」占位槽，避免强推未确认好友持有的具体卡名。
    """
    owned_keys = {str(k) for k in (owned_raw or {}).keys()}
    missing = [
        c for c in all_candidates
        if str(c["equip"]["id"]) not in owned_keys and int(c["equip"]["id"]) not in exclude_ids
    ]
    pool = missing if missing else [c for c in all_candidates if int(c["equip"]["id"]) not in exclude_ids]
    if not pool:
        return None
    if prefer_stat:
        preferred = [c for c in pool if c["equip"].get("preferred_training") == prefer_stat]
        if preferred:
            pool = preferred

    hist_map = history_borrow_map if isinstance(history_borrow_map, dict) else {}
    best_theory = pool[0]
    best_theory_score = float(best_theory.get("total_score") or 0.0)
    chosen_base = best_theory
    chosen_source = "history" if int(best_theory["equip"]["id"]) in hist_map else "theory"

    if hist_map and chosen_source != "history":
        hist_cands = [c for c in pool if int(c["equip"]["id"]) in hist_map]
        if hist_cands:
            top_hist = hist_cands[0]
            h_score = float(top_hist.get("total_score") or 0.0)
            # 历史曾借卡只需达到理论第一的 88%（或分差 <= 15）且不弱于自备第 4 张底线即可优先主推
            if (h_score >= best_theory_score * 0.88 or (best_theory_score - h_score) <= 15.0) and h_score >= float(min_floor_score or 0.0):
                chosen_base = top_hist
                chosen_source = "history"

    chosen = dict(chosen_base)
    chosen["owned_info"] = None
    chosen["is_borrow"] = True
    chosen["borrow_source"] = chosen_source
    return chosen


def _build_borrow_alternatives(
    all_candidates: list[dict],
    owned_raw: dict,
    chosen_borrow: Optional[dict],
    exclude_ids: set[int],
    lender_lookup: dict[int, list[dict]],
    history_borrow_map: dict[int, dict],
    *,
    limit: int = 2,
) -> list[dict]:
    """
    为非协助卡借用位生成极精简的备选顺位（默认最多 2 张），防止面板被冗长清单撑满：
    - 若主槽推了曾借卡，优先把理论第一放第 1 备选；
    - 若主槽推了理论第一，优先把有效曾借卡（若有）和理论次优放进备选。
    """
    if not chosen_borrow or limit <= 0:
        return []
    chosen_id = int((chosen_borrow.get("equip") or {}).get("id") or 0)
    if chosen_id in ALL_ASSIST_EQUIP_IDS:
        return []
    owned_keys = {str(k) for k in (owned_raw or {}).keys()}
    pool = [
        c for c in all_candidates
        if str(c["equip"]["id"]) not in owned_keys
        and int(c["equip"]["id"]) not in exclude_ids
        and int(c["equip"]["id"]) != chosen_id
    ]
    if not pool:
        return []

    picked: list[dict] = []
    picked_ids: set[int] = set()

    def _add(cand: dict) -> None:
        cid = int(cand["equip"]["id"])
        if cid in picked_ids or len(picked) >= limit:
            return
        picked_ids.add(cid)
        eq = cand["equip"]
        lenders = lender_lookup.get(cid) or []
        names = [str(x.get("lender_name") or "").strip() for x in lenders if str(x.get("lender_name") or "").strip()]
        real_names = [n for n in names if not n.startswith("v_nick_")]
        display_names = (real_names or names)[:2]
        src = "history" if (cid in history_borrow_map or bool(display_names)) else "theory"
        picked.append({
            "id": cid,
            "name": str(eq.get("name") or ""),
            "pref": str(eq.get("preferred_training") or ""),
            "icon": str(eq.get("icon") or ""),
            "icon_path": str(cand.get("icon_path") or ""),
            "borrow_source": src,
            "borrow_lender": display_names[0] if display_names else "",
            "borrow_friends": display_names,
            "total_score": round(float(cand.get("total_score") or 0.0), 1),
        })

    # 若主槽是理论推荐，先看看历史曾借池里有没有高分有效备选
    if str(chosen_borrow.get("borrow_source") or "") == "theory":
        best_theory_sc = float(chosen_borrow.get("total_score") or 0.0)
        for c in pool:
            cid = int(c["equip"]["id"])
            if cid in history_borrow_map and float(c.get("total_score") or 0.0) >= best_theory_sc * 0.80:
                _add(c)
                break
    # 按理论综合分补齐至 limit 条
    for c in pool:
        if len(picked) >= limit:
            break
        _add(c)
    return picked


def _estimate_note_pool_best_delta_h(
    note_pool: Optional[dict],
    core_id: int,
) -> Optional[dict[int, float]]:
    """
    从真实笔记池（own_notes + borrowed_notes）估算各维可凑出的最高 2 本非同名笔记上限 ΔH。
    - note_pool 为 None 时返回 None（不触发缺笔记池校验）；
    - note_pool 为 dict（含空池 {}）时返回六维实际可提供 ΔH（空池即全 0）。
    """
    if note_pool is None:
        return None
    own_notes = list((note_pool.get("own_notes") or {}).values()) if isinstance(note_pool, dict) else []
    bor_notes = list((note_pool.get("borrowed_notes") or {}).values()) if isinstance(note_pool, dict) else []
    m_compat_est = 0.95

    def _note_dim_dh(notes: list[dict]) -> dict[int, list[tuple[float, int]]]:
        per_dim: dict[int, list[tuple[float, int]]] = {pid: [] for pid in _csd.STAT_IDS}
        for n in notes:
            if not isinstance(n, dict):
                continue
            aid = int(n.get("actor_id") or 0)
            if aid == int(core_id):
                continue
            cap_t, _ = _csd.extract_note_cap_stat_tuples(n)
            for pid, val, star in cap_t:
                p_star = _csd.NOTE_CAP_STAR_TRIG_PROB.get(star, 0.688)
                dh = float(val) * (1.0 + _csd.NOTE_SETTLE_ROUNDS_AVG * p_star * m_compat_est)
                per_dim[pid].append((dh, aid))
        for pid in _csd.STAT_IDS:
            per_dim[pid].sort(key=lambda x: -x[0])
        return per_dim

    own_by_dim = _note_dim_dh(own_notes)
    bor_by_dim = _note_dim_dh(bor_notes)
    best_dh: dict[int, float] = {pid: 0.0 for pid in _csd.STAT_IDS}
    for pid in _csd.STAT_IDS:
        o_list = own_by_dim[pid][:4]
        b_list = bor_by_dim[pid][:4]
        best = 0.0
        # 2 自备（非同名）
        for i in range(len(o_list)):
            best = max(best, o_list[i][0])
            for j in range(i + 1, len(o_list)):
                if o_list[i][1] != o_list[j][1]:
                    best = max(best, o_list[i][0] + o_list[j][0])
        # 1 自备 + 1 借用（非同名）
        for dh_o, aid_o in o_list:
            for dh_b, aid_b in b_list:
                if aid_o != aid_b:
                    best = max(best, dh_o + dh_b)
        # 仅借用单本（自备暂无同维上限时，1 借用仍可单本抬顶）
        if b_list:
            best = max(best, b_list[0][0])
        best_dh[pid] = round(best, 1)
    return best_dh


def _evaluate_loadout_cap_check(
    loadout: list[dict],
    char_obj: dict,
    *,
    archetype: str,
    pace_prior_tbl: Optional[dict],
    focus_stat_name: str,
    chapter: int,
    enhance_lv: Optional[int],
    pool_delta_h: Optional[dict[int, float]],
) -> dict:
    """对单套 5 卡器材方案评估六维供需撞顶态势，并在传入 note_pool 时计算真实缺顶短标。"""
    sd_ctx = _csd.build_supply_demand_context(
        char_obj,
        archetype=archetype,
        equip_cards=loadout,
        pace_prior_tbl=pace_prior_tbl,
        focus_stat_id=focus_stat_name,
        chapter=chapter,
        enhance_lv=enhance_lv,
    )
    summary = _csd.calc_equip_cap_overflow_summary(
        sd_ctx,
        note_delta_h=pool_delta_h if pool_delta_h is not None else {},
    )
    if pool_delta_h is None:
        # 未传入 note_pool 时不伪报「缺XX顶」笔记缺失告警，仅保留装备侧高压维参考
        summary["short_cap_dims"] = []
        summary["short_cap_dim_ids"] = []
        summary["cap_warning_short"] = ""
    summary["sd_ctx"] = sd_ctx
    return summary


def recommend_equipments_for_character(
    core_id: int,
    force_reload: bool = False,
    mode: str = "score",
    focus_stat: Any = _UNSET,
    *,
    note_pool: Optional[dict] = None,
    pace_prior_tbl: Optional[dict] = None,
    archetype: Optional[str] = None,
    enhance_lv: Optional[int] = None,
    chapter: int = 6,
    runs: Optional[list] = None,
    hud_cfg: Optional[dict] = None,
) -> dict:
    """
    为指定球员生成：
    1. owned_loadout: 基于玩家已识别自有器材池 + 薪火之灯（未满 3★ 满破必借好友满破 3★ 薪火之灯；自有满破 3★ 则走「自有 3★ 薪火之灯 + 自有 3 + 借 1 缺失 SSR」）
    2. bis_loadout: 全图鉴公测器材中的「本命毕业 5 卡方案」（mode='score' 默认冲评分均衡；'pvp_22'/'pvp_31' 切换实战偏科集中）
    3. pvp_22_loadout / pvp_31_loadout / owned_pvp_loadout: PVP 实战偏科集中双视角参考（防 9000 水桶虚战）
    4. cap_check: 结合供需模型与真实笔记池的高压维撞顶校验（如缺意识顶）与 4 破/冒头上限卡红利估值
    5. wish_tip / non_stack_pairs: 角色专属星愿攻略与同名陪练防踩坑提示
    """
    norm_mode = mode if mode in ("score", "pvp_22", "pvp_31") else "score"
    guide_db, equip_pool, chars_by_id = load_equip_data(force_reload=force_reload)
    equips = guide_db.get("equipments", {})
    char_obj = chars_by_id.get(int(core_id), {
        "id": int(core_id),
        "short_name": f"球员{core_id}",
        "role_type": ["得分手"],
        "recommend_train": ["投射", "弹跳"],
        "style": "全能",
    })

    assist_id_str = str(CURRENT_ASSIST_EQUIP_ID)
    assist_eq = equips.get(assist_id_str)
    focus_stat_name = _resolve_focus_stat_name(focus_stat)
    eff_archetype = _csd.normalize_archetype(archetype) or _csd.infer_char_archetype(
        char_obj, runs=runs, hud_cfg=hud_cfg, chapter=chapter
    )
    eff_enhance_lv = enhance_lv if enhance_lv is not None else _csd.infer_account_enhance_lv(runs=runs, chapter=chapter)
    base_sd_ctx = _csd.build_supply_demand_context(
        char_obj,
        archetype=eff_archetype,
        pace_prior_tbl=pace_prior_tbl,
        focus_stat_id=focus_stat_name,
        chapter=chapter,
        enhance_lv=eff_enhance_lv,
    )
    pool_delta_h = _estimate_note_pool_best_delta_h(note_pool, int(core_id))

    # 先构建全图鉴有效金技 SSR 候选列表（排除全部协助卡，供毕业顶配与「自有满破3★灯借缺失SSR」复用）
    all_candidates = []
    for eid_str, eq in equips.items():
        if eid_str in _ALL_ASSIST_EQUIP_ID_STRS or not eq.get("released", False) or eq.get("rarity") != "SSR":
            continue
        sc = _score_equip_for_char(
            eq, char_obj, break_level=4, focus_stat_name=focus_stat_name,
            awake_level=1, sd_ctx=base_sd_ctx,
        )
        if not sc["skill_eval"]["active"]:
            continue
        all_candidates.append(sc)
    all_candidates.sort(key=lambda x: -x["total_score"])

    # 检测自有池是否已有满破 3★（break_level >= 4 且 awake_level >= 3）11010 薪火之灯
    owned_raw = equip_pool.get("owned_cards", {})
    owned_assist_info = owned_raw.get(assist_id_str) or owned_raw.get(CURRENT_ASSIST_EQUIP_ID)
    has_max_owned_assist = bool(
        isinstance(owned_assist_info, dict)
        and int(owned_assist_info.get("break_level", 0) or 0) >= 4
        and int(owned_assist_info.get("awake_level", 0) or 0) >= 3
    )

    if assist_eq:
        a_break = int(owned_assist_info.get("break_level", 4)) if has_max_owned_assist else 4
        assist_entry = _score_equip_for_char(assist_eq, char_obj, break_level=a_break, focus_stat_name=focus_stat_name)
        if has_max_owned_assist:
            assist_entry["owned_info"] = owned_assist_info
            assist_entry["is_borrow"] = False
        else:
            assist_entry["is_borrow"] = True
    else:
        assist_entry = None

    # 1. 玩家实盘自有池评估（排除 11010 薪火之灯与 11004 旧赛季口哨，防止混入 4 张普通训练位）
    owned_scored = []
    for cfg_str, oinfo in owned_raw.items():
        if str(cfg_str) in _ALL_ASSIST_EQUIP_ID_STRS:
            continue
        eq = equips.get(str(cfg_str))
        if not eq or not eq.get("released", True):
            continue
        sc = _score_equip_for_char(
            eq,
            char_obj,
            break_level=int(oinfo.get("break_level", 4)),
            focus_stat_name=focus_stat_name,
            awake_level=int(oinfo.get("awake_level", 0) or 0),
            sd_ctx=base_sd_ctx,
        )
        sc["owned_info"] = oinfo
        sc["is_borrow"] = False
        owned_scored.append(sc)
    owned_scored.sort(key=lambda x: -x["total_score"])

    # 提取日志实借历史池（供借卡优先级与诚实来源分层复用）
    history_borrow_map = _get_verified_history_borrow_cards(equip_pool)
    lender_lookup = _build_borrow_lender_lookup(equip_pool)

    if has_max_owned_assist:
        owned_top3 = owned_scored[:3]
        picked_own_ids = {int(x["equip"]["id"]) for x in owned_top3}
        fourth_own_score = float(owned_scored[3]["total_score"]) if len(owned_scored) >= 4 else 0.0
        borrowed_ssr = _pick_best_missing_ssr(
            all_candidates,
            owned_raw,
            picked_own_ids,
            history_borrow_map=history_borrow_map,
            min_floor_score=fourth_own_score,
        )
        if borrowed_ssr is not None:
            owned_score_loadout = ([assist_entry] if assist_entry else []) + owned_top3 + [borrowed_ssr]
        else:
            owned_score_loadout = ([assist_entry] if assist_entry else []) + owned_scored[:4]
    else:
        owned_top4 = owned_scored[:4]
        owned_score_loadout = ([assist_entry] if assist_entry else []) + owned_top4

    # 评估玩家自有池能否凑出高质量实战集中组合 (核心属性真 2+2 / 3+1)；
    # 当有效 SSR 已足够填满自有槽位时，优先仅用有效 SSR 凑阵型，不为凑形式降级换上低分 SR/R
    owned_active = [x for x in owned_scored if x["skill_eval"]["active"]]
    owned_active_ssr = [x for x in owned_active if x["equip"].get("rarity") == "SSR"]
    min_ssr_needed = 3 if has_max_owned_assist else 4
    owned_pvp_pool = owned_active_ssr if len(owned_active_ssr) >= min_ssr_needed else (owned_active or owned_scored)
    owned_pvp_target = "pvp_31" if norm_mode == "pvp_31" else "pvp_22"

    def _pvp_3stack_overflow_penalty(trial_loadout: list[dict]) -> float:
        """若传入真实笔记池且 3 张同维残余撞顶 > 220 Rank，在自有候选对比中施加温和降权。"""
        if pool_delta_h is None:
            return 0.0
        pat = classify_loadout_pattern(trial_loadout, char_obj)
        if pat.get("archetype") != "pvp_31":
            return 0.0
        chk = _evaluate_loadout_cap_check(
            trial_loadout, char_obj,
            archetype=eff_archetype, pace_prior_tbl=pace_prior_tbl,
            focus_stat_name=focus_stat_name, chapter=chapter,
            enhance_lv=eff_enhance_lv, pool_delta_h=pool_delta_h,
        )
        res_ov = float(chk.get("total_residual_overflow", 0.0))
        if res_ov > 220.0:
            return min(35.0, (res_ov - 220.0) * 0.12)
        return 0.0

    if has_max_owned_assist:
        base_own_pool = owned_pvp_pool
        best_pvp_loadout = None
        best_pvp_score = -1.0
        # 枚举每个属性最高分的缺失 SSR 作为单张借卡尝试凑阵型，确保至多 1 张借用卡
        seen_stats = set()
        borrow_candidates = []
        for c in all_candidates:
            if str(c["equip"]["id"]) in {str(k) for k in owned_raw.keys()}:
                continue
            pt = c["equip"].get("preferred_training") or ""
            if pt not in seen_stats:
                seen_stats.add(pt)
                cand_copy = dict(c)
                cand_copy["owned_info"] = None
                cand_copy["is_borrow"] = True
                cand_copy["borrow_source"] = "history" if int(c["equip"]["id"]) in history_borrow_map else "theory"
                borrow_candidates.append(cand_copy)
        for b_cand in borrow_candidates or [None]:
            trial_pool = list(base_own_pool)
            if b_cand is not None:
                trial_pool = sorted(trial_pool + [b_cand], key=lambda x: -x["total_score"])
            trial_loadout = _build_specialized_loadout(trial_pool, char_obj, assist_entry, owned_pvp_target, focus_stat_name)
            # 严格保证非协助位至多 1 张借卡
            non_w = [x for x in trial_loadout if int(x["equip"]["id"]) not in ALL_ASSIST_EQUIP_IDS]
            if sum(1 for x in non_w if x.get("is_borrow")) > 1:
                continue
            if _is_qualified_pvp_loadout(trial_loadout, owned_score_loadout, char_obj, owned_pvp_target, focus_stat_name):
                sc_sum = sum(x["total_score"] for x in non_w) - _pvp_3stack_overflow_penalty(trial_loadout)
                if best_pvp_loadout is None or sc_sum > best_pvp_score:
                    best_pvp_loadout = trial_loadout
                    best_pvp_score = sc_sum
        owned_pvp_loadout = best_pvp_loadout if best_pvp_loadout is not None else owned_score_loadout
    else:
        cand_pvp_loadout = _build_specialized_loadout(owned_pvp_pool, char_obj, assist_entry, owned_pvp_target, focus_stat_name)
        if _is_qualified_pvp_loadout(cand_pvp_loadout, owned_score_loadout, char_obj, owned_pvp_target, focus_stat_name):
            owned_pvp_loadout = cand_pvp_loadout
        else:
            owned_pvp_loadout = owned_score_loadout

    owned_pvp_qualified = _is_qualified_pvp_loadout(
        owned_pvp_loadout, owned_score_loadout, char_obj, owned_pvp_target, focus_stat_name
    )
    owned_pvp_pattern = classify_loadout_pattern(owned_pvp_loadout, char_obj)
    if norm_mode in ("pvp_22", "pvp_31") and eff_archetype == "training" and owned_pvp_qualified:
        owned_pvp_note = f"训练流集中参考：{owned_pvp_pattern['tag']}"
    else:
        owned_pvp_note = ""

    if norm_mode in ("pvp_22", "pvp_31") and owned_pvp_qualified:
        owned_loadout = owned_pvp_loadout
    else:
        owned_loadout = owned_score_loadout
    picked_ids = {int(x["equip"]["id"]) for x in owned_loadout}
    owned_benched = [x for x in owned_scored if int(x["equip"]["id"]) not in picked_ids]

    # 2. 全图鉴毕业顶配 5 卡（1 薪火之灯 + 4 张金技能必生效的 SSR）

    # 2a. 冲评分向均衡方案（原有逻辑：尽量覆盖双主练属性且同属性不超 2 张）
    bis_four = []
    stat_counts = {}
    rec_trains = list(char_obj.get("recommend_train") or [])
    for rt in rec_trains[:2]:
        best_rt = next((c for c in all_candidates if c["equip"]["preferred_training"] == rt and c not in bis_four), None)
        if best_rt:
            bis_four.append(best_rt)
            stat_counts[rt] = stat_counts.get(rt, 0) + 1
    for c in all_candidates:
        if len(bis_four) >= 4:
            break
        if c in bis_four:
            continue
        pt = c["equip"]["preferred_training"]
        if stat_counts.get(pt, 0) >= 2:
            continue
        bis_four.append(c)
        stat_counts[pt] = stat_counts.get(pt, 0) + 1
    bis_score_loadout = ([assist_entry] if assist_entry else []) + bis_four

    # 2b. PVP 实战偏科集中方案（2+2 双核专精 & 3+1 极攻专精）
    pvp_22_loadout = _build_specialized_loadout(all_candidates, char_obj, assist_entry, "pvp_22", focus_stat_name)
    pvp_31_loadout = _build_specialized_loadout(all_candidates, char_obj, assist_entry, "pvp_31", focus_stat_name)

    if norm_mode == "pvp_22":
        bis_loadout = pvp_22_loadout
    elif norm_mode == "pvp_31":
        bis_loadout = pvp_31_loadout
    else:
        bis_loadout = bis_score_loadout

    owned_pattern = classify_loadout_pattern(owned_loadout, char_obj)
    bis_pattern = classify_loadout_pattern(bis_loadout, char_obj)
    pvp_22_pattern = classify_loadout_pattern(pvp_22_loadout, char_obj)
    pvp_31_pattern = classify_loadout_pattern(pvp_31_loadout, char_obj)

    # 3. 供需上限撞顶校验（对实盘主推与理论顶配分别产出轻量 cap_check，不含大对象）
    owned_cap_raw = _evaluate_loadout_cap_check(
        owned_loadout, char_obj,
        archetype=eff_archetype, pace_prior_tbl=pace_prior_tbl,
        focus_stat_name=focus_stat_name, chapter=chapter,
        enhance_lv=eff_enhance_lv, pool_delta_h=pool_delta_h,
    )
    owned_cap_check = {k: v for k, v in owned_cap_raw.items() if k != "sd_ctx"}
    owned_cap_check["demoted_3stack"] = bool(
        pool_delta_h is not None
        and owned_pattern.get("archetype") == "pvp_31"
        and float(owned_cap_check.get("total_residual_overflow", 0.0)) > 220.0
    )

    bis_cap_raw = _evaluate_loadout_cap_check(
        bis_loadout, char_obj,
        archetype=eff_archetype, pace_prior_tbl=pace_prior_tbl,
        focus_stat_name=focus_stat_name, chapter=chapter,
        enhance_lv=eff_enhance_lv, pool_delta_h=pool_delta_h,
    )
    bis_cap_check = {k: v for k, v in bis_cap_raw.items() if k != "sd_ctx"}

    wish_info = guide_db.get("star_wish_guides", {}).get(str(core_id))
    roles_str = "/".join(char_obj.get("role_type") or ["通用"])

    owned_loadout = _attach_borrow_lenders(owned_loadout, lender_lookup, history_borrow_map)
    bis_loadout = _attach_borrow_lenders(bis_loadout, lender_lookup, history_borrow_map)
    bis_score_loadout = _attach_borrow_lenders(bis_score_loadout, lender_lookup, history_borrow_map)
    pvp_22_loadout = _attach_borrow_lenders(pvp_22_loadout, lender_lookup, history_borrow_map)
    pvp_31_loadout = _attach_borrow_lenders(pvp_31_loadout, lender_lookup, history_borrow_map)
    owned_pvp_loadout = _attach_borrow_lenders(owned_pvp_loadout, lender_lookup, history_borrow_map)

    chosen_borrow_item = next(
        (x for x in owned_loadout if x.get("is_borrow") and int(x["equip"]["id"]) not in ALL_ASSIST_EQUIP_IDS),
        None,
    )
    owned_non_borrow_ids = {
        int(x["equip"]["id"]) for x in owned_loadout if not x.get("is_borrow")
    }
    borrow_alternatives = _build_borrow_alternatives(
        all_candidates,
        owned_raw,
        chosen_borrow_item,
        owned_non_borrow_ids,
        lender_lookup,
        history_borrow_map,
        limit=2,
    )

    return {
        "character": char_obj,
        "mode": norm_mode,
        "roles_str": roles_str,
        "archetype": eff_archetype,
        "enhance_lv": eff_enhance_lv,
        "owned_loadout": owned_loadout,
        "owned_benched": owned_benched,
        "owned_pattern": owned_pattern,
        "borrow_alternatives": borrow_alternatives,
        "bis_loadout": bis_loadout,
        "bis_pattern": bis_pattern,
        "bis_score_loadout": bis_score_loadout,
        "pvp_22_loadout": pvp_22_loadout,
        "pvp_22_pattern": pvp_22_pattern,
        "pvp_31_loadout": pvp_31_loadout,
        "pvp_31_pattern": pvp_31_pattern,
        "owned_pvp_loadout": owned_pvp_loadout,
        "owned_pvp_pattern": owned_pvp_pattern,
        "owned_pvp_note": owned_pvp_note,
        "cap_check": owned_cap_check,
        "bis_cap_check": bis_cap_check,
        "wish_headline": wish_info["headline"] if wish_info else "",
        "non_stacking_rules": guide_db.get("non_stacking_talents", []),
    }


def calc_equip_loadout_base_power_rank(loadout: list[dict], char_obj: dict) -> float:
    """
    计算 5 卡器材方案「不含上限红利」的本体基础实力（折算到终局 Rank 尺度，供联合寻优跨器材对比）。
    严格剔除 cap_bonus，确保联合净分只通过 -residual_overflow 计一次上限价值（零双计）。
    """
    total_base = 0.0
    for item in (loadout or []):
        if not isinstance(item, dict):
            continue
        eq = item.get("equip") if isinstance(item.get("equip"), dict) else item
        try:
            eid = int(eq.get("id") or item.get("id") or 0)
        except (TypeError, ValueError):
            eid = 0
        if eid in ALL_ASSIST_EQUIP_IDS:
            continue
        if "base_power_score" in item:
            total_base += float(item["base_power_score"])
        elif "total_score" in item:
            total_base += float(item["total_score"]) - float(item.get("cap_bonus") or 0.0)
        else:
            sc = _score_equip_for_char(
                eq, char_obj, break_level=int(item.get("break_level", 4) or 4)
            )
            total_base += float(sc.get("base_power_score", sc.get("total_score", 0.0)))
    # 器材本体分 1 分约折算 2.2 Rank（4 张满破 SSR 约 350~400 分 → ~800 Rank 尺度，与笔记/残余撞顶同量纲）
    return round(total_base * 2.2, 1)


def validate_equip_loadout(
    equipped_cfg_ids: list[int],
    equip_pool: dict = None,
) -> dict:
    """
    检查已选器材中是否包含 11010 薪火之灯（同时向后兼容返回 has_whistle 查询 11004）：
    纯事实查询，不做强行必带告警，因此 ok 恒为 True、warnings 为空。
    返回 {"ok": bool, "has_lamp": bool, "has_whistle": bool, "warnings": list[str]}。
    """
    ids = [int(x) for x in (equipped_cfg_ids or []) if x]
    has_lamp = CURRENT_ASSIST_EQUIP_ID in ids
    has_whistle = 11004 in ids
    return {"ok": True, "has_lamp": has_lamp, "has_whistle": has_whistle, "warnings": []}


def check_lineup_and_equip_synergy(
    core_id: int,
    teammate_ids: list[int] = None,
    equipped_cfg_ids: list[int] = None,
) -> list[str]:
    """
    兼容性接口（已停用局内 01 训马后炮体检）：
    阵容冲突、配装适配与星愿指引已在进局前的选人界面与对应事件中提示，
    进局锁卡后不再在局内弹出无法更改的事后提醒。
    """
    return []


def _format_hud_pattern_short(pat: Optional[dict]) -> tuple[str, str]:
    """将训练位分布压缩为选人 HUD 专用的中性极简短标（如「意2·投1·弹1」，去价值评价词）。"""
    if not isinstance(pat, dict):
        return "", "neutral"
    counts = pat.get("counts")
    if isinstance(counts, dict) and counts:
        ordered = sorted(counts.items(), key=lambda kv: (-int(kv[1]), str(kv[0])))
        parts = [f"{str(k)[:1]}{int(v)}" for k, v in ordered[:4] if int(v) > 0]
        if parts:
            return "·".join(parts), "neutral"
    shape = str(pat.get("shape") or "").strip()
    if not shape:
        return "", "neutral"
    return shape, "neutral"


def _format_hud_wish_short(wish_headline: str) -> str:
    """提炼纯星愿链路（如「豪门 → 爽文 → 权谋」），去掉冗余前后缀与括号。"""
    raw = str(wish_headline or "").strip()
    if not raw:
        return ""
    s = re.sub(r"（.*?）", "", raw)
    s = s.replace("星愿标签组合：首选", "").replace("星愿：", "").replace("✨", "").strip()
    s = s.strip("【】[] ")
    return s


def build_equip_hud_summary(core_id: int, focus_stat: Any = _UNSET) -> dict:
    """
    构建供选人界面 HUD 渲染的结构化器材与底栏摘要（双端共用单一真源）：
    - icon_items: 5 枚器材图标卡元数据
    - formation_short / formation_tone: 极简阵型短标（如「1+1+1+1 均衡」）
    - wish_short: 纯星愿路线（如「豪门 → 爽文 → 权谋」）
    - alerts: 仅在存在轮休换下或同技能不叠加避坑时输出简短提醒列表
    - tip_markup: 极简 1 行底栏 Pango 富文本（兼容 Linux GTK / 无 Pillow 降级态）
    """
    rec = recommend_equipments_for_character(core_id, focus_stat=focus_stat)
    c = rec["character"]
    icon_items: list[dict] = []
    alerts: list[dict] = []

    used_owned = bool(rec["owned_loadout"] and len(rec["owned_loadout"]) >= 2)
    borrow_alts: list[dict] = []
    if used_owned:
        for item in rec["owned_loadout"]:
            eq = item["equip"]
            eid = int(eq["id"])
            is_assist = eid in ALL_ASSIST_EQUIP_IDS
            is_b = bool(item.get("is_borrow", eid == CURRENT_ASSIST_EQUIP_ID and not item.get("owned_info")))
            b_src = str(item.get("borrow_source") or ("history" if (is_b and item.get("borrow_friends")) else ("theory" if is_b else "")))
            short_nm = str(eq["name"])[:4]
            pref_c = str(eq["preferred_training"])[:1]
            if is_b:
                if is_assist:
                    lbl_s = f"借用{short_nm}"
                elif b_src == "history":
                    lbl_s = f"借过{short_nm}"
                else:
                    lbl_s = "+ 好友/协会自选"
            else:
                lbl_s = (
                    f"{short_nm}({pref_c})"
                    if item["skill_eval"]["active"]
                    else (f"{short_nm}({pref_c}·无技)" if pref_c else f"{short_nm}(无技)")
                )
            icon_items.append({
                "id": eq["id"],
                "name": eq["name"],
                "label": lbl_s,
                "pref": eq["preferred_training"],
                "icon_path": item["icon_path"],
                "active": item["skill_eval"]["active"],
                "is_borrow": is_b,
                "borrow_source": b_src,
                "borrow_lender": str(item.get("borrow_lender") or ""),
                "borrow_friends": list(item.get("borrow_friends") or []),
            })
        borrow_alts = [
            {
                "id": int(a.get("id") or 0),
                "name": str(a.get("name") or ""),
                "pref": str(a.get("pref") or ""),
                "borrow_source": str(a.get("borrow_source") or "theory"),
                "borrow_lender": str(a.get("borrow_lender") or ""),
            }
            for a in (rec.get("borrow_alternatives") or [])[:2]
            if a.get("name") and str(a.get("borrow_source") or "") == "history"
        ]

        if rec["owned_benched"]:
            b0 = rec["owned_benched"][0]
            if not b0["skill_eval"]["active"]:
                bnm = str(b0["equip"]["name"])
                alerts.append({
                    "tone": "rose",
                    "text": f"轮休：{bnm}（金技不适配）",
                    "markup": f"<span size='small' foreground='#BE123C'>▸ 轮休：<b>{html.escape(bnm)}</b>(金技不适配)</span>",
                })

    if not icon_items and rec["bis_loadout"]:
        for item in rec["bis_loadout"][:5]:
            eq = item["equip"]
            eid = int(eq["id"])
            is_assist = eid in ALL_ASSIST_EQUIP_IDS
            is_b = (eid == CURRENT_ASSIST_EQUIP_ID)
            b_src = str(item.get("borrow_source") or ("history" if (is_b and item.get("borrow_friends")) else ("theory" if is_b else "")))
            short_nm = str(eq["name"])[:4]
            pref_c = str(eq["preferred_training"])[:1]
            lbl_s = (
                (f"借用{short_nm}" if is_assist else (f"借过{short_nm}" if b_src == "history" else "+ 好友/协会自选"))
                if is_b
                else f"{short_nm}({pref_c})"
            )
            icon_items.append({
                "id": eq["id"],
                "name": eq["name"],
                "label": lbl_s,
                "pref": eq["preferred_training"],
                "icon_path": item["icon_path"],
                "active": True,
                "is_borrow": is_b,
                "borrow_source": b_src,
                "borrow_lender": str(item.get("borrow_lender") or ""),
                "borrow_friends": list(item.get("borrow_friends") or []),
            })

    wish_short = _format_hud_wish_short(rec.get("wish_headline", ""))

    cid = int(c.get("id", 0))
    for rule in rec["non_stacking_rules"]:
        if cid in rule["actors"]:
            other_idx = 1 if rule["actors"][0] == cid else 0
            other_name = str(rule["names"][other_idx])
            talent_nm = str(rule["talent"])
            alerts.append({
                "tone": "amber",
                "text": f"避坑：与{other_name}「{talent_nm}」不叠加",
                "markup": (
                    f"<span size='small' foreground='#B45309'>▸ 避坑：与<b>{html.escape(other_name)}</b>"
                    f"『{html.escape(talent_nm)}』不叠加</span>"
                ),
            })

    # 拼装极简底栏 Pango 富文本：仅保留通用毕业说明 / 星愿（已移除过时的配装阵型展示），有预警时追加次行
    footer_parts: list[str] = []
    if not used_owned:
        footer_parts.append(
            "<span size='small' foreground='#1D4ED8'>通用毕业 5 卡推荐</span>"
        )

    if wish_short:
        footer_parts.append(
            f"<span size='small' foreground='#7C3AED'>星愿：</span>"
            f"<span size='small' foreground='#6D28D9' weight='bold'>{html.escape(wish_short)}</span>"
        )

    lines: list[str] = []
    if footer_parts:
        sep = "<span size='small' foreground='#CBD5E1'>  ｜  </span>"
        lines.append(sep.join(footer_parts))
    for al in alerts:
        lines.append(al["markup"])

    return {
        "icon_items": icon_items,
        "borrow_alts": borrow_alts,
        "used_owned": used_owned,
        "is_generic_equip": not used_owned,
        "formation_short": "",
        "formation_tone": "neutral",
        "wish_short": wish_short,
        "alerts": alerts,
        "tip_markup": "\n".join(lines),
    }


def format_equip_advice_hud_markup(core_id: int, focus_stat: Any = _UNSET) -> tuple[str, list[dict]]:
    """
    返回供选人界面 HUD 嵌入的 (pango_markup_block, icon_strip_items)：
    - pango_markup_block: 精简 1 行底栏（阵型 + 星愿）及可选关键避坑提醒
    - icon_strip_items: [{"name": ..., "icon_path": ..., "pref": ..., "is_borrow": ...}, ...]
    """
    summary = build_equip_hud_summary(core_id, focus_stat=focus_stat)
    return summary["tip_markup"], summary["icon_items"]


def resolve_char_query(query: str, chars_by_id: dict) -> Optional[int]:
    q = query.strip()
    if q.isdigit() and int(q) in chars_by_id:
        return int(q)
    for cid, c in chars_by_id.items():
        names = [c.get("short_name", ""), c.get("show_name", "")] + list(c.get("aliases") or [])
        if any(q == n or q in n for n in names if n):
            return cid
    return None


def get_equip_verification_notice(eq: Optional[dict]) -> tuple[bool, str]:
    """
    判断器材是否包含未实机核验的字段（定位标签语义推断或动作卡属性色待核验）。
    返回 (needs_verify, human_hint)。
    """
    if not isinstance(eq, dict):
        return False, ""
    tag_inf = bool(eq.get("tag_inferred", False))
    style = str(eq.get("action_card_style") or "").strip()
    style_pending = style == "待核验"
    if not tag_inf and not style_pending:
        return False, ""
    reasons = []
    if tag_inf:
        reasons.append("定位标签为语义推断")
    if style_pending:
        reasons.append("动作卡属性色(速/技/力)待实机截图确认")
    return True, "；".join(reasons) + "，实战/圣山配装请以游戏内详情页为准"


def format_terminal_report(core_id: int, mode: str = "score", focus_stat: Any = _UNSET) -> str:
    rec = recommend_equipments_for_character(core_id, mode=mode, focus_stat=focus_stat)
    c = rec["character"]
    cname = c.get("show_name") or c.get("short_name")
    mode_lbl = {"score": "冲评分向(默认)", "pvp_22": "PVP实战·2+2双核专精", "pvp_31": "PVP实战·3+1极攻暴击"}.get(rec["mode"], "冲评分向")
    own_assist = any(int(it["equip"]["id"]) == CURRENT_ASSIST_EQUIP_ID and it.get("owned_info") for it in rec["owned_loadout"])
    slot_title = (
        "💎 一、你的账号实盘最优 5 卡（自有满破3★薪火之灯 + 自有 3 + 借 1 缺失 SSR）"
        if own_assist
        else "💎 一、你的账号实盘最优 5 卡（1 好友满破3★薪火之灯 + 自有高破 SSR 选 4）"
    )
    lines = [
        "=" * 92,
        f"🎒 【开局选人 · 本命器材配装参谋】目标球员：{cname} (ID:{c['id']} · {c.get('best_pos','')}) | 视角：{mode_lbl}",
        f"📌 球员定位：{rec['roles_str']} | 风格：{c.get('style','')} | 流派：{c.get('edu_stream','')} | 推荐主练：{'/'.join(c.get('recommend_train') or [])}",
        "-" * 92,
        f"{slot_title} | 阵型：{rec['owned_pattern']['tag']}",
    ]
    for i, item in enumerate(rec["owned_loadout"], 1):
        eq = item["equip"]
        oinfo = item.get("owned_info")
        lender_tag = f"·可借:{'/'.join(item.get('borrow_friends') or [])}" if (not oinfo and item.get("borrow_friends")) else ""
        lv_str = f"Lv.{oinfo['level']} {oinfo['break_level']}破" if oinfo else f"好友满破3觉{lender_tag}"
        sev = item["skill_eval"]
        needs_v, v_hint = get_equip_verification_notice(eq)
        v_tag = " [待核验]" if needs_v else ""
        lines.append(
            f"  #{i} [{lv_str}] {eq['name']}{v_tag} (主练:{eq['preferred_training']} | 满级三维:{eq['lv50_composite']}·{eq['stat_tier']}档 | 实战榜:{eq['community_tier']})"
        )
        badge_prefix = f"{sev['badge']} | " if sev.get("badge") else ""
        lines.append(
            f"     └─ {badge_prefix}金技『{eq['skill_name']}』：{eq['skill_summary']}" + (f" （⚠️ {v_hint}）" if needs_v else "")
        )
    if rec["owned_benched"]:
        lines.append("  🚫 建议本局轮休换下：")
        for b in rec["owned_benched"]:
            eq = b["equip"]
            lines.append(f"     • {eq['name']} (主练:{eq['preferred_training']}) — {b['skill_eval']['warn'] or '综合契合度次于上方4张'}")
    if rec["owned_pvp_note"]:
        lines.append(f"  {rec['owned_pvp_note']}")

    lines.append(f"\n🌟 二、全图鉴毕业顶配 5 卡参考（当前视角：{mode_lbl} | 阵型：{rec['bis_pattern']['tag']}）：")
    for i, item in enumerate(rec["bis_loadout"], 1):
        eq = item["equip"]
        sev = item["skill_eval"]
        needs_v, v_hint = get_equip_verification_notice(eq)
        v_tag = " [待核验]" if needs_v else ""
        lines.append(
            f"  👑 #{i} {eq['name']}{v_tag} (主练:{eq['preferred_training']} | 满级属性:+{eq['lv50_stat']} 综合{eq['lv50_composite']}·{eq['stat_tier']}档 | 实战:{eq['community_tier']})"
        )
        badge_prefix = f"{sev['badge']} | " if sev.get("badge") else ""
        lines.append(
            f"     └─ {badge_prefix}金技『{eq['skill_name']}』：{eq['community_note']}" + (f" （⚠️ {v_hint}）" if needs_v else "")
        )

    def _fmt_compact_cards(loadout: list[dict]) -> str:
        return " + ".join(
            f"{it['equip']['name']}({it['equip']['preferred_training']})"
            for it in loadout
            if int(it["equip"]["id"]) not in ALL_ASSIST_EQUIP_IDS
        )

    lines.append("\n⚔️ 三、训练流高配偏科集中参考（商店/扭蛋流以金技+上限卡优先，仅高配训练流按需凑形）：")
    lines.append(f"  • 【2+2 双核】{rec['pvp_22_pattern']['tag']}：薪火之灯 + {_fmt_compact_cards(rec['pvp_22_loadout'])}")
    lines.append(f"  • 【3+1 单核】{rec['pvp_31_pattern']['tag']}：薪火之灯 + {_fmt_compact_cards(rec['pvp_31_loadout'])}")
    lines.append("  💡 雪原提示：商店/扭蛋流天然高产易撞顶，优先选金技生效 + 4破/冒头上限卡；仅高配训练流需要同维叠卡撬动主维，且须备齐对应上限笔记防溢出。")

    if rec["wish_headline"]:
        lines.append(f"\n{rec['wish_headline']}")
    lines.append("=" * 92)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="篮球少女本命器材配装参谋")
    parser.add_argument("--char", "-c", type=str, default="", help="查询角色名称或 ID（如：望月、稻叶、克拉丽丝）")
    parser.add_argument("--mode", "-m", choices=("score", "pvp_22", "pvp_31"), default="score", help="配装视角：score(冲评分向默认) / pvp_22(实战2+2双核) / pvp_31(实战3+1极攻)")
    parser.add_argument("--pool", action="store_true", help="查看当前已识别的自有器材池与全图鉴 S/夯 榜")
    args = parser.parse_args()

    guide_db, equip_pool, chars_by_id = load_equip_data()
    if args.pool or not args.char:
        equips = guide_db.get("equipments", {})
        print("=" * 88)
        print(f"📦 【自有常驻主力器材池】（共识别 {len(equip_pool.get('owned_cards', {}))} 张实装上阵卡，缓存总卡号 {equip_pool.get('total_owned_card_ids_in_cache', 0)} 张）")
        print("-" * 88)
        for cfg, info in equip_pool.get("owned_cards", {}).items():
            eq = equips.get(str(cfg), {})
            print(
                f"  • {info['name']} (ID:{cfg}) — Lv.{info['level']} ({info['break_level']}破/{info['awake_level']}觉) "
                f"| 主练:{eq.get('preferred_training')} | 官方标签:{eq.get('official_tag')} | 三维:{eq.get('stat_tier')}({eq.get('lv50_composite')}) | 实战:{eq.get('community_tier')}"
            )
        unknown_ids = equip_pool.get("unknown_cfg_ids") or []
        if unknown_ids:
            print(f"\n⚠️ 检测到未收录进 equipment_guide_db.json 的新器材 cfg_id：{unknown_ids}（请补录 scripts/build_equipment_guide_db.py 并重建）")
        if not args.char:
            print("\n💡 用法提示：输入 `hud equip 望月` 或 `python3 src/equipment_advisor.py -c 龙宫寺 --mode pvp_22` 查看专属 5 卡配装与 PVP 集中方案！")
            return

    cid = resolve_char_query(args.char, chars_by_id)
    if not cid:
        print(f"❌ 未找到匹配角色：{args.char}")
        sys.exit(1)
    print(format_terminal_report(cid, mode=args.mode))


hud_badges.register_hud_badge_callbacks(
    check_lineup_and_equip_synergy_fn=check_lineup_and_equip_synergy,
)


if __name__ == "__main__":
    main()
