#!/usr/bin/env python3
"""
LQSNCoach — 开局笔记最优配对参谋 & 种马养成循环规划器 (Note Advisor & Breeding Cycle Planner)

功能一（开局选人阶段实时/手动调用）：
  根据当前选中的育成球员，结合 data/hoopgirls/inheritance_rules.json 的相性矩阵与传承档位公式，
  从玩家「自备笔记池」与「好友/社团借用笔记池」中自动检索综合期望最高（契合度档位 + 笔记评分 + 核心属性/上限因子）的配对方案。

功能二（独立战略规划功能 —— 下一位练哪个角色刷笔记最好）：
  基于「为了练 A 需要先练高契合度的 B 和 C，而 B/C 又有各自契合度」的循环养成机制，
  结合当前已拥有球员名册与现有自备笔记池，计算：
  1. 当下最值得练的「刷笔记枢纽角色」排行（下游辐射广度 × 当前笔记可喂饱度 × 边际提升）
  2. 已拥有球员中的「黄金三角互哺圈」（A ⇄ B ⇄ C 永动互刷高分红/彩笔记）
  3. 任意目标主力的「两步铺路反推链」（现有笔记 ➔ 先练 B ➔ 毕业 A）

用法：
  python3 src/note_advisor.py --auto-scan         # 【每日开局前一键扫库】自动切「我的/好友/协会」标签并平滑滚动翻页扫描入库
  python3 src/note_advisor.py --plan              # 运行「下一位练谁（为了笔记）」养成循环规划器
  python3 src/note_advisor.py --char 早濑         # 查询指定角色（名称或ID）的开局最优笔记组合与铺路方案
  python3 src/note_advisor.py --pool              # 查看当前已同步的自备笔记池与好友借用笔记池明细
"""

import argparse
import glob
import hashlib
import html
import json
import os
import re
import subprocess
import sys
import threading
import time
from typing import Any, Iterable, Optional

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
    import profile_store
    import storage_io
except ImportError:  # pragma: no cover
    from src.edu_log_parser import (
        RoleIdentityTracker,
        extract_all_role_identities_from_log_file,
        extract_role_identity_from_log_file,
    )
    from src import cap_supply_demand as _csd
    from src import game_constants, profile_store, storage_io

try:
    from local_ocr import nickname_fingerprint_distance as _nick_fp_distance
except Exception:  # pragma: no cover
    def _nick_fp_distance(fp_a: str, fp_b: str) -> int:
        return 0 if (fp_a and fp_a == fp_b) else 64

_CACHE_LOCK = threading.Lock()

DOCS_DIR, LOG_DIR = resolve_game_dirs(interactive_on_missing=False)
_INITIAL_DOCS_DIR, _INITIAL_LOG_DIR = DOCS_DIR, LOG_DIR
CHAR_DB_FILE = os.path.join(BASE_DIR, "data", "hoopgirls", "characters.json")
INHERIT_RULES_FILE = os.path.join(BASE_DIR, "data", "hoopgirls", "inheritance_rules.json")
SKILL_CATALOG_FILE = os.path.join(BASE_DIR, "data", "skill_catalog.json")
NOTE_POOL_CACHE_FILE = os.path.join(BASE_DIR, "data", "note_pool.json")
NOTE_VISUAL_CACHE_FILE = os.path.join(BASE_DIR, "data", "note_visual_cache.json")
NOTE_OVERRIDES_FILE = os.path.join(BASE_DIR, "config", "note_overrides.json")
_DEFAULT_BASE_DIR = BASE_DIR
_DEFAULT_NOTE_POOL_CACHE_FILE = NOTE_POOL_CACHE_FILE
_DEFAULT_NOTE_VISUAL_CACHE_FILE = NOTE_VISUAL_CACHE_FILE
_DEFAULT_NOTE_OVERRIDES_FILE = NOTE_OVERRIDES_FILE


def _get_note_pool_file(*, ensure_parent: bool = False) -> str:
    if NOTE_POOL_CACHE_FILE != _DEFAULT_NOTE_POOL_CACHE_FILE:
        return NOTE_POOL_CACHE_FILE
    bdir = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    return profile_store.get_note_pool_path(base_dir=bdir, ensure_parent=ensure_parent)


def get_note_visual_cache_file(*, ensure_parent: bool = False, pool_file: Optional[str] = None) -> str:
    """返回当前激活账号的旧版视觉笔记缓存路径（与 note_pool.json 同目录，自动多号隔离）。"""
    if NOTE_VISUAL_CACHE_FILE != _DEFAULT_NOTE_VISUAL_CACHE_FILE:
        return NOTE_VISUAL_CACHE_FILE
    pool_f = pool_file or _get_note_pool_file(ensure_parent=ensure_parent)
    parent = os.path.dirname(pool_f)
    if ensure_parent and parent:
        os.makedirs(parent, exist_ok=True)
    return os.path.join(parent, "note_visual_cache.json")


def get_note_overrides_file(*, ensure_parent: bool = False) -> str:
    """返回当前激活账号的笔记覆写配置路径。"""
    if NOTE_OVERRIDES_FILE != _DEFAULT_NOTE_OVERRIDES_FILE:
        return NOTE_OVERRIDES_FILE
    bdir = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    return profile_store.get_note_overrides_path(base_dir=bdir, ensure_parent=ensure_parent)


_get_note_overrides_file = get_note_overrides_file

PREGAME_TARGET_POS_TTL_SEC = 6 * 3600
PREGAME_TARGET_POS_FILENAME = "pregame_target_pos.json"
_PREGAME_TARGET_POS_LOCK = threading.Lock()
_PREGAME_POS_ORDER = ("PG", "SG", "SF", "PF", "C")


def get_pregame_target_pos_file(*, ensure_parent: bool = False) -> str:
    """返回当前活跃账号的开局临时转位同步文件路径（与 note_pool.json 同目录，自动多号隔离）。"""
    pool_f = _get_note_pool_file(ensure_parent=ensure_parent)
    parent = os.path.dirname(pool_f)
    if ensure_parent and parent:
        os.makedirs(parent, exist_ok=True)
    return os.path.join(parent, PREGAME_TARGET_POS_FILENAME)


def _load_pregame_target_pos_entries(*, now_ts: Optional[float] = None) -> dict[str, dict]:
    path = get_pregame_target_pos_file(ensure_parent=False)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            raw = json.load(f)
    except Exception:
        return {}
    if not isinstance(raw, dict):
        return {}
    by_char = raw.get("by_char")
    if not isinstance(by_char, dict):
        return {}
    now = float(time.time() if now_ts is None else now_ts)
    ttl = float(PREGAME_TARGET_POS_TTL_SEC)
    valid: dict[str, dict] = {}
    for k, v in by_char.items():
        if not isinstance(v, dict):
            continue
        try:
            cid_str = str(int(k))
        except (TypeError, ValueError):
            continue
        pos = normalize_pos_code(v.get("pos") or "")
        if not pos:
            continue
        try:
            ts = float(v.get("ts") or 0.0)
        except (TypeError, ValueError):
            ts = 0.0
        if ts <= 0.0 or (now - ts) > ttl or (ts - now) > 300.0:
            continue
        valid[cid_str] = {"pos": pos, "ts": ts}
    return valid


def _write_pregame_target_pos_entries(entries: dict[str, dict], *, now_ts: Optional[float] = None) -> None:
    path = get_pregame_target_pos_file(ensure_parent=True)
    now = float(time.time() if now_ts is None else now_ts)
    payload = {
        "schema_version": 1,
        "ttl_sec": int(PREGAME_TARGET_POS_TTL_SEC),
        "updated_at": round(now, 3),
        "by_char": entries,
    }
    tmp_path = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, path)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def load_pregame_target_pos_map(*, now_ts: Optional[float] = None) -> dict[int, str]:
    """读取当前未过期的「角色ID → 临时转练目标位置」映射。"""
    with _PREGAME_TARGET_POS_LOCK:
        entries = _load_pregame_target_pos_entries(now_ts=now_ts)
    return {int(k): str(v["pos"]) for k, v in entries.items()}


def get_char_pregame_target_pos(
    char_id: int,
    native_pos: str = "",
    *,
    now_ts: Optional[float] = None,
) -> str:
    """获取指定角色当前未过期的跨位目标位置；若与原生位一致或已过期则返回空字符串。"""
    try:
        cid_key = str(int(char_id))
    except (TypeError, ValueError):
        return ""
    norm_native = normalize_pos_code(native_pos)
    with _PREGAME_TARGET_POS_LOCK:
        entries = _load_pregame_target_pos_entries(now_ts=now_ts)
    item = entries.get(cid_key)
    if not item:
        return ""
    pos = normalize_pos_code(item.get("pos") or "")
    if not pos or (norm_native and pos == norm_native):
        return ""
    return pos


def set_char_pregame_target_pos(
    char_id: int,
    target_pos: str,
    native_pos: str = "",
    *,
    now_ts: Optional[float] = None,
) -> str:
    """写入或清除指定角色的临时转练目标位置（与作战室/HUD 自动同步，6 小时自动过期）。"""
    try:
        cid_key = str(int(char_id))
    except (TypeError, ValueError):
        return ""
    now = float(time.time() if now_ts is None else now_ts)
    norm_native = normalize_pos_code(native_pos)
    norm_target = normalize_pos_code(target_pos)
    eff_target = "" if (not norm_target or (norm_native and norm_target == norm_native)) else norm_target
    with _PREGAME_TARGET_POS_LOCK:
        entries = _load_pregame_target_pos_entries(now_ts=now)
        if eff_target:
            entries[cid_key] = {"pos": eff_target, "ts": round(now, 3)}
        else:
            entries.pop(cid_key, None)
        _write_pregame_target_pos_entries(entries, now_ts=now)
    return eff_target


def cycle_char_pregame_target_pos(
    char_id: int,
    native_pos: str = "",
    *,
    step: int = 1,
    now_ts: Optional[float] = None,
) -> str:
    """按「原生 → 非原生 4 位 → 原生」循环切换指定角色的临时转练位置并同步落盘。"""
    norm_native = normalize_pos_code(native_pos)
    ring = [""] + [p for p in _PREGAME_POS_ORDER if p != norm_native]
    cur = get_char_pregame_target_pos(char_id, norm_native, now_ts=now_ts)
    try:
        idx = ring.index(cur)
    except ValueError:
        idx = 0
    nxt = ring[(idx + int(step or 1)) % len(ring)]
    return set_char_pregame_target_pos(char_id, nxt, norm_native, now_ts=now_ts)


_ACCOUNT_SD_HINTS_LOCK = threading.Lock()
_ACCOUNT_SD_HINTS_CACHE: dict[str, tuple[tuple[str, int, int], dict]] = {}


def get_cached_account_supply_demand_hints(
    base_dir: Optional[str] = None,
    state: Optional[dict] = None,
) -> dict:
    """
    轻量按文件 mtime_ns+size 缓存当前账号 detailed_runs.json 的供需先验：
    返回 {"pace_prior_tbl": dict, "enhance_lv": Optional[int], "runs": list[dict]}。
    热路径命中纯内存字典（<0.01ms），切号时由 invalidate_profile_caches() 清空。
    """
    bdir = base_dir if base_dir is not None else (BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None)
    runs_path = profile_store.get_detailed_runs_path(base_dir=bdir)
    try:
        st = os.stat(runs_path)
        sig = (runs_path, int(st.st_mtime_ns), int(st.st_size))
    except OSError:
        sig = (runs_path, -1, -1)

    with _ACCOUNT_SD_HINTS_LOCK:
        hit = _ACCOUNT_SD_HINTS_CACHE.get(runs_path)
        if hit is not None and hit[0] == sig:
            cached = hit[1]
        else:
            cached = None

    if cached is None:
        raw_runs: list[dict] = []
        if sig[1] >= 0:
            try:
                with open(runs_path, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, list):
                    raw_runs = [r for r in loaded if isinstance(r, dict)]
            except Exception:
                raw_runs = []
        try:
            pace_tbl = _csd.build_pace_prior_table_lite(raw_runs)
        except Exception:
            pace_tbl = {}
        enh_lv = _csd.infer_account_enhance_lv(runs=raw_runs)
        cached = {
            "pace_prior_tbl": pace_tbl,
            "enhance_lv": enh_lv,
            "runs": raw_runs,
        }
        with _ACCOUNT_SD_HINTS_LOCK:
            _ACCOUNT_SD_HINTS_CACHE[runs_path] = (sig, cached)

    eff_enh = cached["enhance_lv"]
    if isinstance(state, dict):
        st_enh = _csd.infer_account_enhance_lv(runs=None, state=state)
        if st_enh is not None and (eff_enh is None or st_enh > eff_enh):
            eff_enh = st_enh
    return {
        "pace_prior_tbl": cached["pace_prior_tbl"],
        "enhance_lv": eff_enh,
        "runs": cached["runs"],
    }


def invalidate_profile_caches(_old_id: str = "", _new_id: str = "") -> None:
    """切号时供上层统一调用的缓存失效钩子（清空账号供需先验内存缓存）。"""
    with _ACCOUNT_SD_HINTS_LOCK:
        _ACCOUNT_SD_HINTS_CACHE.clear()
    return None


profile_store.register_profile_change_listener(invalidate_profile_caches)
GEMINI_API_BIN = os.path.expanduser("~/.local/bin/gemini-api")

_SKILL_CAT_CACHE: tuple[float, dict[int, dict], dict[str, dict]] = (-1.0, {}, {})


def get_skill_catalog_maps() -> tuple[dict[int, dict], dict[str, dict]]:
    """按 mtime 懒加载 data/skill_catalog.json，返回 (by_id, by_name) 只读索引。"""
    global _SKILL_CAT_CACHE
    try:
        mtime = os.path.getmtime(SKILL_CATALOG_FILE) if os.path.exists(SKILL_CATALOG_FILE) else -1.0
    except OSError:
        mtime = -1.0
    if _SKILL_CAT_CACHE[0] == mtime and (_SKILL_CAT_CACHE[1] or mtime < 0):
        return _SKILL_CAT_CACHE[1], _SKILL_CAT_CACHE[2]
    by_id: dict[int, dict] = {}
    by_name: dict[str, dict] = {}
    if mtime >= 0:
        try:
            with open(SKILL_CATALOG_FILE, "r", encoding="utf-8") as f:
                raw = json.load(f)
            skills_raw = raw.get("skills") if isinstance(raw, dict) else {}
            if isinstance(skills_raw, dict):
                for sid_s, sk in skills_raw.items():
                    if not isinstance(sk, dict):
                        continue
                    try:
                        sid = int(sid_s)
                    except (TypeError, ValueError):
                        continue
                    rec = dict(sk)
                    rec["skill_id"] = sid
                    by_id[sid] = rec
                    sname = str(rec.get("name") or "").strip()
                    if sname:
                        prev = by_name.get(sname)
                        # 同名多条时优先保留育成 21xxxx 通用池条目
                        if prev is None or (not (200000 <= int(prev["skill_id"]) < 220000) and 200000 <= sid < 220000):
                            by_name[sname] = rec
        except Exception as exc:
            storage_io.log_throttled_error("note_advisor.load_skill_catalog", exc, context=SKILL_CATALOG_FILE)
    _SKILL_CAT_CACHE = (mtime, by_id, by_name)
    return by_id, by_name

STAT_NAMES = dict(game_constants.STAT_NAMES)
STAT_NAME_TO_ID = dict(game_constants.STAT_NAME_TO_ID)


def get_char_rec_stat_ids(char_obj: dict) -> list[int]:
    rec_raw = char_obj.get("rec_stats") or char_obj.get("recommend_base_attr") or []
    res = []
    for item in rec_raw:
        if isinstance(item, int) or (isinstance(item, str) and item.isdigit()):
            res.append(int(item))
        elif item in STAT_NAME_TO_ID:
            res.append(STAT_NAME_TO_ID[item])
    return res

QUALITY_NAMES = {
    1: "1阶白",
    2: "2阶绿",
    3: "3阶蓝",
    4: "4阶紫",
    5: "5阶金",
    6: "6阶红",
    7: "7阶彩",
}

HARMONY_BONUS_BY_STAR = {0: 0, 1: 2, 2: 5, 3: 10}


def normalize_harmony_stars(raw) -> list[int]:
    """将单星 int、星级列表或逗号串规整为降序 [1..3] 星级列表（支持同一笔记多条同角色契合累加）。"""
    if raw is None or raw == "":
        return []
    out: list[int] = []
    if isinstance(raw, (int, float)):
        s = int(raw)
        if 1 <= s <= 3:
            out.append(s)
    elif isinstance(raw, str):
        for tok in re.split(r"[,+/\s]+", raw.strip()):
            if tok.isdigit():
                s = int(tok)
                if 1 <= s <= 3:
                    out.append(s)
    elif isinstance(raw, (list, tuple)):
        for item in raw:
            try:
                s = int(item)
            except (TypeError, ValueError):
                continue
            if 1 <= s <= 3:
                out.append(s)
    out.sort(reverse=True)
    return out[:10]


def calc_harmony_bonus(stars_or_int) -> int:
    """计算单角色单条或多条专属契合词条的累计加成（1★+2 / 2★+5 / 3★+10，同角色多条逐条累加）。"""
    return sum(HARMONY_BONUS_BY_STAR.get(s, 0) for s in normalize_harmony_stars(stars_or_int))


def format_harmony_stars_text(stars_or_int) -> str:
    """将星级列表格式化为可读星标（如 [3,1,1] -> '3★+1★+1★'，[2] -> '2★'，[] -> '0★'）。"""
    stars = normalize_harmony_stars(stars_or_int)
    if not stars:
        return "0★"
    return "+".join(f"{s}★" for s in stars)


def normalize_harmony_entries(note_or_entries, harmony_targets: Optional[dict] = None) -> dict[str, list[int]]:
    """
    提取并规整单本笔记的完整多条契合映射 {str(actor_id): [star_desc...]}。
    兼容旧数据结构（仅有 harmony_targets: {tid: max_star} 时自动补齐为单元素列表）。
    """
    raw_entries = {}
    raw_targets = harmony_targets if isinstance(harmony_targets, dict) else {}
    if isinstance(note_or_entries, dict):
        if isinstance(note_or_entries.get("harmony_entries"), dict):
            raw_entries = note_or_entries.get("harmony_entries") or {}
        if not raw_targets and isinstance(note_or_entries.get("harmony_targets"), dict):
            raw_targets = note_or_entries.get("harmony_targets") or {}
        if not raw_entries and not raw_targets and "actor_id" not in note_or_entries:
            raw_entries = note_or_entries

    out: dict[str, list[int]] = {}
    for k, v in (raw_entries or {}).items():
        stars = normalize_harmony_stars(v)
        if stars:
            out[str(k)] = stars
    for k, v in (raw_targets or {}).items():
        tk = str(k)
        t_stars = normalize_harmony_stars(v)
        if not t_stars:
            continue
        if tk not in out:
            out[tk] = t_stars
        elif max(t_stars) > max(out[tk]):
            # harmony_targets 是最高星投影而非额外词条：当其高于旧 harmony_entries 最高星时，
            # 替换原最高星而非追加，防止单条低星更新为高星后被双计为 [2, 1] / [3, 1]。
            out[tk] = sorted([max(t_stars)] + out[tk][1:], reverse=True)[:10]
    return out


def get_note_harmony_stars(note: Optional[dict], target_id) -> list[int]:
    """返回单本笔记命中目标角色 target_id 的全部专属契合星级列表（降序）。"""
    if not isinstance(note, dict) or target_id is None:
        return []
    key = str(target_id)
    he = note.get("harmony_entries")
    if isinstance(he, dict) and key in he:
        stars = normalize_harmony_stars(he.get(key))
        if stars:
            return stars
    ht = note.get("harmony_targets")
    if isinstance(ht, dict) and key in ht:
        return normalize_harmony_stars(ht.get(key))
    return []


def summarize_harmony_map(harmony_entries: dict[str, list[int]]) -> tuple[dict[str, int], dict[str, list[int]], int, int]:
    """从 harmony_entries 生成兼容旧版的 (harmony_targets, harmony_entries, max_star, max_bonus)。"""
    clean_entries: dict[str, list[int]] = {}
    targets: dict[str, int] = {}
    max_star = 0
    max_bonus = 0
    for k, v in (harmony_entries or {}).items():
        stars = normalize_harmony_stars(v)
        if not stars:
            continue
        tk = str(k)
        clean_entries[tk] = stars
        targets[tk] = max(stars)
        max_star = max(max_star, targets[tk])
        max_bonus = max(max_bonus, calc_harmony_bonus(stars))
    return targets, clean_entries, max_star, max_bonus


def merge_harmony_maps(base_note: dict, incoming_note: dict) -> tuple[dict[str, int], dict[str, list[int]], int, int]:
    """合并两份笔记的契合词条：同一目标保留累计加成更高者（同分保留更高最高星），100% 兼容旧 dict。"""
    base_he = normalize_harmony_entries(base_note)
    inc_he = normalize_harmony_entries(incoming_note)
    merged_he = dict(base_he)
    for tk, inc_stars in inc_he.items():
        cur_stars = merged_he.get(tk)
        if not cur_stars:
            merged_he[tk] = list(inc_stars)
        else:
            cur_key = (calc_harmony_bonus(cur_stars), max(cur_stars), len(cur_stars))
            inc_key = (calc_harmony_bonus(inc_stars), max(inc_stars), len(inc_stars))
            if inc_key > cur_key:
                merged_he[tk] = list(inc_stars)
    return summarize_harmony_map(merged_he)

# 可选本地私人笔记覆盖配置（存放在 config/note_overrides.json，公开分发包不含私人数据）
ARCHIVED_OWN_NOTE_IDS: set[str] = set()
ARCHIVED_BORROW_NOTE_IDS: set[str] = set()
MANUAL_BORROW_OVERRIDES: dict[str, dict] = {}


def _load_note_overrides_raw() -> dict:
    """读取 config/note_overrides.json 原始结构（不存在或异常时返回默认骨架，保留云同步 _lww_meta）。"""
    base: dict = {
        "archived_own_note_ids": [],
        "archived_borrow_note_ids": [],
        "manual_borrow_overrides": {},
        "archived_snapshots": {},
    }
    overrides_file = _get_note_overrides_file()
    if not overrides_file or not os.path.isfile(overrides_file):
        return base
    try:
        with storage_io.path_lock(overrides_file):
            with open(overrides_file, "r", encoding="utf-8") as f:
                raw = json.load(f)
        if isinstance(raw, dict):
            base["archived_own_note_ids"] = [
                str(x).strip() for x in (raw.get("archived_own_note_ids") or []) if str(x).strip()
            ]
            base["archived_borrow_note_ids"] = [
                str(x).strip() for x in (raw.get("archived_borrow_note_ids") or []) if str(x).strip()
            ]
            if isinstance(raw.get("manual_borrow_overrides"), dict):
                base["manual_borrow_overrides"] = dict(raw["manual_borrow_overrides"])
            if isinstance(raw.get("archived_snapshots"), dict):
                base["archived_snapshots"] = dict(raw["archived_snapshots"])
            if isinstance(raw.get("_lww_meta"), dict):
                base["_lww_meta"] = {
                    str(mk): (dict(mv) if isinstance(mv, dict) else mv)
                    for mk, mv in raw["_lww_meta"].items()
                }
    except Exception:
        pass
    return base


def _remove_manual_borrow_overrides(note_ids: Iterable[str], *, now_ts: Optional[float] = None) -> list[str]:
    """当完整视觉核销证实历史手动借用条已不在列表中时，从 config/note_overrides.json 清理并写入删除墓碑。"""
    targets = {str(x).strip() for x in (note_ids or ()) if str(x).strip()}
    overrides_file = _get_note_overrides_file()
    if not targets or not overrides_file:
        return []
    with storage_io.path_lock(overrides_file):
        if not os.path.isfile(overrides_file):
            return []
        raw_ov = _load_note_overrides_raw()
        mbo = raw_ov.get("manual_borrow_overrides")
        if not isinstance(mbo, dict) or not mbo:
            return []
        removed_keys: list[str] = []
        ts_val = round(float(now_ts if now_ts is not None else time.time()), 3)
        lww = raw_ov.setdefault("_lww_meta", {})
        if not isinstance(lww, dict):
            lww = {}
            raw_ov["_lww_meta"] = lww
        mb_meta = lww.setdefault("manual_borrow", {})
        if not isinstance(mb_meta, dict):
            mb_meta = {}
            lww["manual_borrow"] = mb_meta
        for k in list(mbo.keys()):
            if str(k).strip() in targets:
                mbo.pop(k, None)
                mb_meta[str(k).strip()] = {"_updated_at": ts_val, "_deleted": True}
                removed_keys.append(str(k).strip())
        if removed_keys:
            try:
                _atomic_write_json(overrides_file, raw_ov)
            except Exception:
                pass
        return removed_keys


def _load_note_overrides() -> tuple[set[str], dict[str, dict]]:
    """读取可选本地 config/note_overrides.json，不存在时返回空集合/空字典。"""
    archived: set[str] = set(ARCHIVED_OWN_NOTE_IDS) | set(ARCHIVED_BORROW_NOTE_IDS)
    manual_borrows: dict[str, dict] = {str(k): dict(v) for k, v in MANUAL_BORROW_OVERRIDES.items() if isinstance(v, dict)}
    raw = _load_note_overrides_raw()
    for key in ("archived_own_note_ids", "archived_borrow_note_ids"):
        for item in raw.get(key) or []:
            if str(item).strip():
                archived.add(str(item).strip())
    for k, v in (raw.get("manual_borrow_overrides") or {}).items():
        if isinstance(v, dict):
            manual_borrows[str(k)] = dict(v)
    return archived, manual_borrows


def classify_note_origin(note_id: str, last_seen: str) -> tuple[str, str]:
    """
    识别笔记来源与紧凑同步日期 (MM-DD)。
    返回 (origin, synced_date)，origin ∈ {"log", "visual", "manual"}。
    """
    nid = str(note_id or "").strip()
    ls = str(last_seen or "").strip()
    if ls == "manual_confirmed":
        return "manual", ""
    m_log = re.match(r"^(\d{2})_(\d{2})___\d{2}_\d{2}_\d{2}", ls)
    if m_log and not nid.startswith("v_"):
        return "log", f"{m_log.group(1)}-{m_log.group(2)}"
    m_vis = re.search(r"visual_(\d{2})_(\d{2})", ls)
    if m_vis or nid.startswith("v_") or ls.startswith("visual"):
        date_str = f"{m_vis.group(1)}-{m_vis.group(2)}" if m_vis else ""
        return "visual", date_str
    m_any = re.search(r"(\d{2})[_-](\d{2})", ls)
    return "log", (f"{m_any.group(1)}-{m_any.group(2)}" if m_any else "")


def _extract_log_line_timestamp(text: str, pos: int, fallback_mtime: float) -> float:
    """从日志块位置回溯所在行首（或最近带时间戳行首）的 `[MM-DD HH:MM:SS]`，转为 epoch 秒。"""
    if not text or pos < 0:
        return round(float(fallback_mtime or 0.0), 3)
    # 日志对象通常多行缩进打印，向前最多回溯 1200 字符寻找最近一个 `[MM-DD HH:MM:SS]` 行首
    scan_start = max(0, pos - 1200)
    snippet = text[scan_start : min(len(text), pos + 64)]
    matches = list(re.finditer(r"(?:^|\n)\ufeff?\[(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\]", snippet))
    if not matches:
        return round(float(fallback_mtime or 0.0), 3)
    mon, day, hh, mm, ss = (int(x) for x in matches[-1].groups())
    try:
        ref_ts = float(fallback_mtime or time.time())
        ref_tm = time.localtime(ref_ts)
        yr = ref_tm.tm_year
        cand = time.mktime((yr, mon, day, hh, mm, ss, 0, 0, -1))
        if cand > ref_ts + 86400.0:
            cand = time.mktime((yr - 1, mon, day, hh, mm, ss, 0, 0, -1))
        elif cand < ref_ts - 300 * 86400.0:
            cand = time.mktime((yr + 1, mon, day, hh, mm, ss, 0, 0, -1))
        return round(float(cand), 3)
    except Exception:
        return round(float(fallback_mtime or 0.0), 3)


def _parse_last_seen_to_epoch(last_seen: str, ref_ts: Optional[float] = None) -> float:
    """将历史缓存中的 `last_seen`（日志文件名或 `visual_MM_DD_HH_MM`）映射为可比较的 epoch 秒。"""
    ls = str(last_seen or "").strip()
    if not ls or ls == "manual_confirmed":
        return 0.0
    m_log = re.match(r"^(\d{2})_(\d{2})___(\d{2})_(\d{2})_(\d{2})", ls)
    if m_log:
        mon, day, hh, mm, ss = (int(x) for x in m_log.groups())
    else:
        m_vis = re.search(r"visual_(\d{2})_(\d{2})_(\d{2})_(\d{2})", ls)
        if not m_vis:
            return 0.0
        mon, day, hh, mm = (int(x) for x in m_vis.groups())
        ss = 0
    try:
        base_ts = float(ref_ts if ref_ts is not None else time.time())
        yr = time.localtime(base_ts).tm_year
        cand = time.mktime((yr, mon, day, hh, mm, ss, 0, 0, -1))
        if cand > base_ts + 45 * 86400.0:
            cand = time.mktime((yr - 1, mon, day, hh, mm, ss, 0, 0, -1))
        return round(float(cand), 3)
    except Exception:
        return 0.0


def _note_observed_ts(note: dict, *, ref_ts: Optional[float] = None) -> float:
    """返回单条笔记最新的真实观测时间（综合 visual_seen_at、log_seen_at 与 last_seen）。"""
    if not isinstance(note, dict):
        return 0.0
    v_ts = float(note.get("visual_seen_at") or 0.0)
    l_ts = float(note.get("log_seen_at") or 0.0)
    best = max(v_ts, l_ts)
    if best > 0.0:
        return best
    return _parse_last_seen_to_epoch(str(note.get("last_seen") or ""), ref_ts=ref_ts)


def _note_freshness_key(nid_str: str, note: dict) -> tuple:
    """
    同好友助战笔记新旧排序键（越大越优先保留 · 谁新听谁）：
    1. 真实观测时间戳第一优先（更新的视觉新卡稳赢旧日志卡，彻底消灭旧日志反杀新视觉）；
    2. 同时间戳平局时才按字段精度决胜：日志真值 (2) > 手动确认 (1) > 视觉缓存 (0)。
    """
    ls = str(note.get("last_seen") or "").strip()
    origin, _ = classify_note_origin(nid_str, ls)
    prio = 2 if origin == "log" else (1 if origin == "manual" else 0)
    obs_ts = _note_observed_ts(note)
    return (round(obs_ts, 3), prio, int(note.get("score") or 0), str(nid_str))


def archive_note(note_id: str, bucket: str = "auto") -> dict:
    """
    将指定笔记标记为已归档（已分解或好友已换下），写入 config/note_overrides.json
    并立即从 data/note_pool.json 移除，同时返回被移除的记录以便前端撤销提示。
    """
    nid = str(note_id or "").strip()
    if not nid:
        return {"ok": False, "error": "缺少 note_id"}

    pool_file = _get_note_pool_file(ensure_parent=True)
    overrides_file = _get_note_overrides_file(ensure_parent=True)
    with _CACHE_LOCK, storage_io.multi_path_lock([pool_file, overrides_file]):
        pool: dict = {}
        if os.path.exists(pool_file):
            try:
                with open(pool_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    pool = loaded
            except Exception:
                pool = {}

        own_notes = pool.get("own_notes") if isinstance(pool.get("own_notes"), dict) else {}
        bor_notes = pool.get("borrowed_notes") if isinstance(pool.get("borrowed_notes"), dict) else {}

        resolved_bucket = bucket
        if resolved_bucket not in ("own", "borrow"):
            if nid in bor_notes or nid.startswith("v_borrow_"):
                resolved_bucket = "borrow"
            else:
                resolved_bucket = "own"

        removed_note = None
        if nid in own_notes:
            removed_note = own_notes.pop(nid)
        if nid in bor_notes:
            removed_note = bor_notes.pop(nid)

        raw_ov = _load_note_overrides_raw()
        target_key = "archived_borrow_note_ids" if resolved_bucket == "borrow" else "archived_own_note_ids"
        if nid not in raw_ov[target_key]:
            raw_ov[target_key].append(nid)
        now_ts = round(time.time(), 3)
        lww = raw_ov.setdefault("_lww_meta", {})
        if isinstance(lww, dict):
            meta_bucket = "archived_borrow" if resolved_bucket == "borrow" else "archived_own"
            bmeta = lww.setdefault(meta_bucket, {})
            if isinstance(bmeta, dict):
                bmeta[nid] = {"_updated_at": now_ts, "_deleted": False}
        if isinstance(removed_note, dict):
            snaps = raw_ov.setdefault("archived_snapshots", {})
            snaps[nid] = {"bucket": resolved_bucket, "note": dict(removed_note)}
            # 最多保留最近 60 条快照，避免配置文件无限膨胀
            if len(snaps) > 60:
                for old_k in list(snaps.keys())[:-60]:
                    snaps.pop(old_k, None)
        if overrides_file:
            _atomic_write_json(overrides_file, raw_ov)

        if pool:
            arch_list = sorted(set(str(x) for x in (pool.get("archived_ids") or [])) | {nid})
            pool["own_notes"] = own_notes
            pool["borrowed_notes"] = bor_notes
            pool["archived_ids"] = arch_list
            try:
                _atomic_write_json(pool_file, pool)
            except Exception:
                pass

        return {
            "ok": True,
            "note_id": nid,
            "bucket": resolved_bucket,
            "removed": removed_note,
        }


def unarchive_note(
    note_id: str,
    chars: Optional[dict] = None,
    entries_catalog: Optional[dict] = None,
    docs_dir: Optional[str] = None,
    log_dir: Optional[str] = None,
) -> dict:
    """
    撤销指定笔记的归档状态（从 config/note_overrides.json 与 note_pool.json 的 archived_ids 移除），
    优先使用归档快照无损恢复（不清空已被游戏滚动清理的历史旧日志缓存），再增量同步笔记池。
    """
    nid = str(note_id or "").strip()
    if not nid:
        return {"ok": False, "error": "缺少 note_id"}

    restored_from_snapshot = False
    pool_file = _get_note_pool_file(ensure_parent=True)
    overrides_file = _get_note_overrides_file(ensure_parent=True)
    with _CACHE_LOCK, storage_io.multi_path_lock([pool_file, overrides_file]):
        raw_ov = _load_note_overrides_raw()
        changed = False
        now_ts = round(time.time(), 3)
        lww = raw_ov.setdefault("_lww_meta", {})
        for key, meta_bucket in (("archived_own_note_ids", "archived_own"), ("archived_borrow_note_ids", "archived_borrow")):
            before = len(raw_ov[key])
            raw_ov[key] = [x for x in raw_ov[key] if str(x).strip() != nid]
            if len(raw_ov[key]) != before:
                changed = True
                if isinstance(lww, dict):
                    bmeta = lww.setdefault(meta_bucket, {})
                    if isinstance(bmeta, dict):
                        bmeta[nid] = {"_updated_at": now_ts, "_deleted": True}
        snaps = raw_ov.get("archived_snapshots") or {}
        snap_entry = snaps.pop(nid, None) if isinstance(snaps, dict) else None
        if snap_entry is not None:
            changed = True
        if changed and overrides_file:
            _atomic_write_json(overrides_file, raw_ov)

        if os.path.exists(pool_file):
            try:
                with open(pool_file, "r", encoding="utf-8") as f:
                    pool = json.load(f)
                if isinstance(pool, dict):
                    if isinstance(pool.get("archived_ids"), list):
                        pool["archived_ids"] = [x for x in pool["archived_ids"] if str(x).strip() != nid]
                    if isinstance(snap_entry, dict) and isinstance(snap_entry.get("note"), dict):
                        target_dict_key = "borrowed_notes" if snap_entry.get("bucket") == "borrow" else "own_notes"
                        target_dict = pool.setdefault(target_dict_key, {})
                        if isinstance(target_dict, dict):
                            target_dict[nid] = dict(snap_entry["note"])
                            restored_from_snapshot = True
                    _atomic_write_json(pool_file, pool)
            except Exception:
                pass

    if chars is None or entries_catalog is None:
        chars, _, _, entries_catalog = load_static_db()
    # 视觉缓存或有快照时使用增量同步即可，绝不 force_rescan 清空已滚删旧日志里的历史真值
    need_rescan = (not restored_from_snapshot) and (not nid.startswith("v_"))
    sync_note_and_actor_pool(
        chars,
        entries_catalog,
        force_rescan=need_rescan,
        docs_dir=docs_dir,
        log_dir=log_dir,
    )
    return {"ok": True, "note_id": nid}


def _resolve_active_game_dirs(
    docs_dir: Optional[str] = None,
    log_dir: Optional[str] = None,
) -> tuple[str, str]:
    """
    动态解析当前有效的 (docs_dir, log_dir)：
    1. 优先使用显式传入参数（只要非 None 即严格尊重，传空串表示当前未绑定目录；仅传 log_dir 时自动推导父目录为 docs_dir）；
    2. 若模块级 DOCS_DIR/LOG_DIR 被外部脚本或测试显式改写，尊重改写值；
    3. 否则实时调用 resolve_game_dirs(interactive_on_missing=False)，兼容 Windows 首次未绑目录、后手动选目录的场景。
    """
    global DOCS_DIR, LOG_DIR
    if docs_dir is not None or log_dir is not None:
        d_dir = str(docs_dir or "").strip()
        l_dir = str(log_dir or "").strip()
        if l_dir and not d_dir:
            norm_l = os.path.normpath(l_dir)
            if os.path.basename(norm_l).lower() == "logs":
                d_dir = os.path.dirname(norm_l)
            else:
                d_dir = norm_l
        elif d_dir and not l_dir:
            cand_l = os.path.join(d_dir, "Logs")
            if os.path.isdir(cand_l):
                l_dir = cand_l
        return d_dir, l_dir

    if DOCS_DIR != _INITIAL_DOCS_DIR or LOG_DIR != _INITIAL_LOG_DIR:
        return DOCS_DIR, LOG_DIR

    fresh_docs, fresh_logs = resolve_game_dirs(interactive_on_missing=False)
    DOCS_DIR, LOG_DIR = fresh_docs, fresh_logs
    return fresh_docs, fresh_logs


def _atomic_write_json(path: str, payload: dict) -> None:
    storage_io.atomic_write_json(path, payload, indent=2, ensure_ascii=False)


def load_static_db():
    chars = game_constants.load_characters_by_id(path=CHAR_DB_FILE, players_only=True)

    rules = {}
    rel_scores = {}
    entries_catalog = {}
    if os.path.exists(INHERIT_RULES_FILE):
        try:
            with open(INHERIT_RULES_FILE, "r", encoding="utf-8") as f:
                rules = json.load(f)
            for cid_str, obj in rules.get("character_relationship_scores", {}).items():
                rel_scores[int(cid_str)] = {int(k): int(v) for k, v in obj.get("scores", {}).items()}
            for e in rules.get("entries", []):
                entries_catalog[int(e["entry_id"])] = e
        except Exception as exc:
            storage_io.log_throttled_error("note_advisor.load_inherit_rules", exc, context=INHERIT_RULES_FILE)

    return chars, rules, rel_scores, entries_catalog


def _parse_entries(entries_raw: str, entries_catalog: dict, chars: Optional[dict] = None) -> dict:
    """解析单本笔记中的所有词条，提取按目标角色绑定的契合度字典(harmony_targets / harmony_entries)、属性加点、属性上限加点、技能词条与特殊词条。"""
    harmony_entries: dict[str, list[int]] = {}  # {str(target_actor_id): [star_desc...]}
    stat_bonuses = {}      # {101..106: sum_val}
    cap_bonuses = {}       # {101..106: sum_val}
    stat_stars = {}        # {101..106: sum_star}
    cap_stars = {}         # {101..106: sum_star}
    special_entries = []   # [{"entry_id", "name", "star", "type", ...}]
    skill_entries = []     # [{"id", "skill_id", "name", "rarity", "star", "type": 6}]
    sk_by_id, _ = get_skill_catalog_maps()

    item_re = re.compile(
        r"entry_id\s*=\s*(\d+),\s*entry_star_id\s*=\s*(\d+),\s*entry_type\s*=\s*(\d+),\s*entry_value\s*=\s*\{(.*?)\}",
        re.S,
    )
    for m in item_re.finditer(entries_raw):
        eid = int(m.group(1))
        star = int(m.group(2))
        etype = int(m.group(3))
        val_raw = m.group(4)

        if eid == 501:
            hm = re.search(r"harmony_initactor\s*=\s*(\d+)", val_raw)
            if hm and 1 <= star <= 3:
                t_aid = str(int(hm.group(1)))
                harmony_entries.setdefault(t_aid, []).append(star)
            continue

        if eid == 601 or etype == 6:
            sm = re.search(r"(?:skill_group|skill_id)\s*=\s*(\d+)", val_raw)
            sid = int(sm.group(1)) if sm else 0
            sk_meta = sk_by_id.get(sid) if sid > 0 else None
            sname = str(sk_meta.get("name") or "").strip() if sk_meta else (f"技能#{sid}" if sid > 0 else "技能")
            srarity = str(sk_meta.get("rarity") or "").strip() if sk_meta else ""
            sp_item = {"entry_id": eid, "name": sname, "star": star, "type": etype}
            if sid > 0:
                sp_item["skill_id"] = sid
            if srarity:
                sp_item["rarity"] = srarity
            special_entries.append(sp_item)
            if sid > 0 or (sname and sname != "技能"):
                skill_entries.append({
                    "id": sid,
                    "skill_id": sid,
                    "name": sname,
                    "rarity": srarity,
                    "star": star,
                    "type": 6,
                })
            continue

        pm = re.search(r"property_id\s*=\s*(\d+),\s*property_value\s*=\s*(-?\d+)", val_raw)
        if etype == 1 and pm:
            pid, pval = int(pm.group(1)), int(pm.group(2))
            stat_bonuses[pid] = stat_bonuses.get(pid, 0) + pval
            stat_stars[pid] = stat_stars.get(pid, 0) + star
        elif etype == 2 and pm:
            pid, pval = int(pm.group(1)), int(pm.group(2))
            cap_bonuses[pid] = cap_bonuses.get(pid, 0) + pval
            cap_stars[pid] = cap_stars.get(pid, 0) + star
        else:
            ecat = entries_catalog.get(eid, {})
            if eid in SNOW_EXP_ENTRY_IDS or etype == 104:
                ename = str(ecat.get("name") or SNOW_EXP_NAME)
            else:
                ename = ecat.get("name", f"词条#{eid}")
            ename = ename.replace("${role_name}", "").replace("${skill_name}", "技能")
            special_entries.append({"entry_id": eid, "name": ename, "star": star, "type": etype})

    harmony_targets, clean_entries, max_h_star, max_h_bonus = summarize_harmony_map(harmony_entries)
    return {
        "harmony_targets": harmony_targets,
        "harmony_entries": clean_entries,
        "harmony_star": max_h_star,
        "harmony_bonus": max_h_bonus,
        "stat_bonuses": {str(k): v for k, v in sorted(stat_bonuses.items())},
        "cap_bonuses": {str(k): v for k, v in sorted(cap_bonuses.items())},
        "stat_stars": {str(k): v for k, v in sorted(stat_stars.items())},
        "cap_stars": {str(k): v for k, v in sorted(cap_stars.items())},
        "special_entries": special_entries,
        "skill_entries": skill_entries,
    }


def format_harmony_targets(note: dict, chars: dict, active_core_id: Optional[int] = None) -> str:
    """将笔记携带的专属契合词条格式化为可读文本（如『闪堂契合3★+1★+1★(+14)/佐久间契合1★(+2)』）。"""
    he = normalize_harmony_entries(note)
    if not he:
        return "无契合词条"
    parts = []
    for tid_str, stars in sorted(he.items(), key=lambda kv: (-calc_harmony_bonus(kv[1]), -max(kv[1]), kv[0])):
        tid = int(tid_str)
        tname = chars.get(tid, {}).get("short_name", str(tid))
        bonus = calc_harmony_bonus(stars)
        star_txt = format_harmony_stars_text(stars)
        mark = "🎯" if (active_core_id is not None and tid == int(active_core_id)) else ""
        parts.append(f"{mark}{tname}契合{star_txt}(+{bonus})")
    return "/".join(parts)


SUPERPOWER_ENTRY_IDS = (314, 315, 316, 317)
# 雪原新剧本同类顶级词条『雪原的历练』（实机气泡实锤：触发时大幅提高属性，有一定概率获得或升级技能踏雪游龙）
# 实机日志验真：5 阶金 entry_id=319、6 阶红 entry_id=320、7 阶彩 entry_id=321 (entry_type=104)；
# 其余未实锤品阶由 entry_type=104 与名称锚定双轨兜底识别
SNOW_EXP_NAME = "雪原的历练"
SNOW_EXP_ENTRY_IDS: tuple[int, ...] = (319, 320, 321)
# 仅 6 阶红及以上雪原笔记才带技能词条并享有「雪原绝对优先」待遇；5 阶金及以下无技能，不压老彩超能力
SNOW_EXP_MIN_PRIORITY_RANK = 6
# 实机配表（inheritance_rules.json）单次触发全六维总计原始均值（per_stat_avg × 6）：
# 314 彩(7阶): 1★=228, 2★=255, 3★=285 | 317 红(6阶): 156/180/204 | 316 金(5阶): 114/126/138 | 315 紫(4阶): 78/90/102
SUPERPOWER_RAW_MEAN_6D = {
    314: {1: 228.0, 2: 255.0, 3: 285.0},
    317: {1: 156.0, 2: 180.0, 3: 204.0},
    316: {1: 114.0, 2: 126.0, 3: 138.0},
    315: {1: 78.0, 2: 90.0, 3: 102.0},
}
# 实机 248 轮次暴露 × 576 条训练词条双证的高星触发率阶跃（40满档基准）：
# 彩 1★=56% / 2★=63% / 3★=75%（同局配对 3★ 73.3% vs 2★ 64.0%；单轮期望 1★≈128 / 2★≈161 / 3★≈214）
SUPERPOWER_BASE_TRIG_PROB = {1: 0.56, 2: 0.63, 3: 0.75}
SUPERPOWER_RANK_TO_EID = {7: 314, 6: 317, 5: 316, 4: 315}
# 仅扫过正面、尚未落日志背面词条的 4~7 阶笔记采用保守中性先验（约 1.7★ 等效：低于已证实 2★、略高于已证实 1★）
SUPERPOWER_UNKNOWN_PRIOR_FRAC = 0.59
SUPERPOWER_EVAL_WEIGHT = 0.90
# 实战模式下『雪原的历练』触发「踏雪游龙」升阶期望加分（仅用于同雪原梯队内拉高高星雪原区分度，评分模式保持 0.0）
SNOW_COMBAT_STAR_BONUS = {1: 35.0, 2: 75.0, 3: 120.0}


def _is_snow_exp_entry(item: dict) -> bool:
    if not isinstance(item, dict):
        return False
    eid = int(item.get("entry_id") or 0)
    if eid and eid in SNOW_EXP_ENTRY_IDS:
        return True
    if int(item.get("type") or 0) == 104:
        return True
    nm = str(item.get("name") or "").strip()
    return nm == SNOW_EXP_NAME


def _is_priority_snow_note(
    note: dict,
    sp_kind: Optional[str] = None,
    *,
    core_id: Optional[int] = None,
) -> bool:
    """判定单本笔记是否享有「雪原绝对优先」档位：须为雪原词条 + 红阶及以上(rank>=6，金及以下无技能) + 非目标角色本人同名卡。"""
    if not isinstance(note, dict):
        return False
    if int(note.get("rank") or 0) < SNOW_EXP_MIN_PRIORITY_RANK:
        return False
    if core_id is not None and int(note.get("actor_id") or 0) == int(core_id):
        return False
    kind = sp_kind if sp_kind is not None else str(get_note_superpower_info(note).get("kind") or "")
    return kind == "snow_exp"


def get_note_superpower_info(note: dict) -> dict:
    """
    提取单本笔记的顶级剧本因子（东部『经理的超能力』314~317 或 雪原『雪原的历练』）星级与 40 满档基准单轮六维原始属性期望。
    实机气泡已证实『雪原的历练』同样为「触发时大幅提高属性」+ 概率获得/升级踏雪游龙，在首份雪原传承六维日志校准前按同品阶同档基线计价。
    严格区分三种状态：
      - known=True, star in 1..3：已实锤星级，kind 为 "superpower"（东部）或 "snow_exp"（雪原），按『均值 × 星级触发率』计价；
      - known=True, star == 0：已拿全背面词条(log_gt / ≥5特殊词条)但确认无此类顶级剧本词条，记 0；
      - known=False, star is None：仅扫正面视觉卡且未识别出剧本贴纸(rank 4~7)给保守中性先验，虚拟空笔记(rank=0)记 0。
    """
    if not isinstance(note, dict):
        return {"known": False, "entry_id": 0, "star": None, "ev_per_round": 0.0, "kind": ""}
    sp_entries = note.get("special_entries") or []
    rank = int(note.get("rank") or 0)
    best_eid = 0
    best_star = 0
    best_kind = ""
    total_ev = 0.0
    for item in sp_entries:
        if not isinstance(item, dict):
            continue
        eid = int(item.get("entry_id") or 0)
        nm = str(item.get("name") or "").strip()
        is_east_sp = eid in SUPERPOWER_RAW_MEAN_6D or nm == "经理的超能力"
        is_snow_sp = _is_snow_exp_entry(item)
        if is_east_sp or is_snow_sp:
            st = max(1, min(3, int(item.get("star") or 1)))
            ref_eid = eid if eid in SUPERPOWER_RAW_MEAN_6D else SUPERPOWER_RANK_TO_EID.get(rank, 314)
            ev = SUPERPOWER_RAW_MEAN_6D[ref_eid][st] * SUPERPOWER_BASE_TRIG_PROB[st]
            total_ev += ev
            cur_kind = "snow_exp" if is_snow_sp else "superpower"
            if st > best_star or (st == best_star and (eid == 314 or (not best_kind))):
                best_star = st
                best_eid = eid
                best_kind = cur_kind
    if best_star > 0:
        return {
            "known": True,
            "entry_id": best_eid,
            "star": best_star,
            "ev_per_round": round(total_ev, 1),
            "kind": best_kind,
        }

    pl = str(note.get("precision_layer") or "")
    if pl == "log_gt" or len(sp_entries) >= 5:
        return {"known": True, "entry_id": 0, "star": 0, "ev_per_round": 0.0, "kind": ""}

    if rank in SUPERPOWER_RANK_TO_EID:
        eid = SUPERPOWER_RANK_TO_EID[rank]
        prior_ev = SUPERPOWER_RAW_MEAN_6D[eid][2] * SUPERPOWER_UNKNOWN_PRIOR_FRAC
        return {
            "known": False,
            "entry_id": eid,
            "star": None,
            "ev_per_round": round(prior_ev, 1),
            "kind": "",
        }
    return {"known": False, "entry_id": 0, "star": None, "ev_per_round": 0.0, "kind": ""}


# ==================== 位置适性实证触发率与实战 EV 标尺（2026-12-13 实机 21 份日志 / 92 次暴露标定）====================
VALID_POS_CODES = ("PG", "SG", "SF", "PF", "C")
POS_APT_EID_TO_POS = {
    201: "PG", 202: "SG", 203: "SF", 204: "PF", 205: "C",
    206: "PG", 207: "SG", 208: "SF", 209: "PF", 210: "C",
}
POS_APT_NAME_TO_POS = {
    "控卫": "PG", "分卫": "SG", "小前": "SF", "大前": "PF", "中锋": "C",
    "PG": "PG", "SG": "SG", "SF": "SF", "PF": "PF", "C": "C",
}
# 实机 92 次精准分母暴露标定：1★ 6/66(9.1%) -> 10%、2★ 2/6(33.3%) 平滑 -> 22%、3★ 7/20(35.0%) -> 35%
# 仅正面视觉扫入未知星按池内星级分布取保守先验 15%
POS_APT_TRIG_PROB = {1: 0.10, 2: 0.22, 3: 0.35}
POS_APT_UNKNOWN_PRIOR_PROB = 0.15
# 实机 70 局完赛归档继承轮数分布：无 #82 固定 2 轮占 55.7%、吃 #82 固定 3 轮占 44.3%（均值 2.44 轮）
POS_APT_ROUND_MIX = ((2, 0.56), (3, 0.44))
# 统一终局属性换算标尺：1 eval ≈ 1.35 终局六维属性，基准六维 S_6d≈8800 × 0.74 × 0.72 有效全维系数 ≈ 4500 eval / 100%
# 即 +1% 全属性期望 = +45 eval（必金 +5% = +225 eval，必彩 +10% = +450 eval）
POS_APT_FULL_SCALE_EVAL = 4500.0
# 跨位练卡（开局 duty_suit=0 不可上场）阶跃等效价值：解锁上场为主项，叠加升紫/升金/升彩递进收益
POS_APT_CROSS_UNLOCK_EVAL = 1800.0
POS_APT_CROSS_PURPLE_EVAL = 280.0
POS_APT_CROSS_GOLD_EVAL = 225.0
POS_APT_CROSS_RAINBOW_EVAL = 225.0


def normalize_pos_code(raw) -> str:
    """将 'PF 大前' / 'C★' / '大前适性' / 'sg' 等统一规范化为 PG/SG/SF/PF/C，无效返回空串。"""
    s = str(raw or "").strip()
    if not s:
        return ""
    s_clean = s.replace("★", "").replace("☆", "").replace("*", "").replace("适性", "").strip()
    first = s_clean.split()[0].upper() if s_clean else ""
    if first in POS_APT_NAME_TO_POS:
        return POS_APT_NAME_TO_POS[first]
    for cn, code in POS_APT_NAME_TO_POS.items():
        if cn in s_clean:
            return code
    return ""


def get_note_position_aptitude(note: dict, target_pos: str) -> dict:
    """
    提取单本笔记在目标位置 target_pos 上的位置适性星级与单轮基础触发率。
    严格区分三种状态：
      - has_apt=True, known=True, star in 1..3：日志/详情背面或正面药丸实测判星，按 1★10% / 2★22% / 3★35% 计价；
      - has_apt=True, known=False, star=None：仅有位置字母贴纸而无星级实测（或显式 star_known=False），给 15% 保守先验；
      - has_apt=False：无目标位置适性，触发率 0.0。
    """
    tpos = normalize_pos_code(target_pos)
    if not tpos or not isinstance(note, dict):
        return {"has_apt": False, "pos": tpos, "star": None, "known": False, "trig_prob": 0.0}

    pl = str(note.get("precision_layer") or "")
    has_back_detail = pl in ("log_gt", "visual_detail", "visual_full")
    best_known_star = 0
    has_front_match = False

    for item in (note.get("special_entries") or []):
        if not isinstance(item, dict):
            continue
        eid = int(item.get("entry_id") or 0)
        etype = int(item.get("type") or 0)
        ename = str(item.get("name") or "")
        epos = POS_APT_EID_TO_POS.get(eid, "")
        if not epos and (etype == 3 or "适性" in ename):
            epos = normalize_pos_code(ename)
        if epos != tpos:
            continue

        # 正面药丸扫描器 read_real_card_pos_sticker 已按黄/橙红星跨度实测 1~3★ 并写入 special_entries
        # （旧存量记录为 type=3 + star=1..3 无 entry_id，新版同步写入 entry_id=201..210）；
        # 仅当缺失有效星级或显式 star_known=False 时降级为未知星先验。
        raw_star = item.get("star")
        parsed_star = int(raw_star) if isinstance(raw_star, (int, float)) and int(raw_star) >= 1 else 0
        if "star_known" in item:
            item_known = bool(item.get("star_known")) and parsed_star >= 1
        else:
            item_known = bool(
                parsed_star >= 1
                and (eid in POS_APT_EID_TO_POS or has_back_detail or etype == 3)
            )
        if item_known:
            st = max(1, min(3, parsed_star))
            if st > best_known_star:
                best_known_star = st
        else:
            has_front_match = True

    if best_known_star > 0:
        return {
            "has_apt": True,
            "pos": tpos,
            "star": best_known_star,
            "known": True,
            "trig_prob": POS_APT_TRIG_PROB[best_known_star],
        }

    sticker_pos = normalize_pos_code(note.get("position_sticker") or note.get("pos_sticker") or "")
    if sticker_pos == tpos:
        has_front_match = True

    if has_front_match:
        return {
            "has_apt": True,
            "pos": tpos,
            "star": None,
            "known": False,
            "trig_prob": POS_APT_UNKNOWN_PRIOR_PROB,
        }
    return {
        "has_apt": False,
        "pos": tpos,
        "star": None,
        "known": has_back_detail,
        "trig_prob": 0.0,
    }


def extract_note_pos_aptitudes(note: dict, native_pos: str = "") -> dict:
    """
    提取单本笔记拥有的全部位置适性及非原生位置的跨位适性列表（供笔记规划与单卡反查统一复用）。
    """
    n_pos = normalize_pos_code(native_pos)
    pos_aptitudes: dict[str, dict] = {}
    cross_pos_codes: list[str] = []
    if isinstance(note, dict):
        for pcode in VALID_POS_CODES:
            pa = get_note_position_aptitude(note, pcode)
            if pa["has_apt"]:
                pos_aptitudes[pcode] = {
                    "star": pa["star"],
                    "known": bool(pa["known"]),
                    "trig_prob": pa["trig_prob"],
                }
                if n_pos and pcode != n_pos:
                    cross_pos_codes.append(pcode)
    return {
        "pos_aptitudes": pos_aptitudes,
        "cross_pos_codes": cross_pos_codes,
        "is_cross_pos_note": bool(cross_pos_codes),
    }


def calc_position_aptitude_outcome(p1: float, p2: float, is_cross_pos: bool = False) -> dict:
    """
    基于每轮两本独立伯努利试验 + 实盘 2/3 轮混合分布 (56%×2轮 + 44%×3轮)，
    精确解析计算整局触发次数分布、升金/升彩/解锁概率与等效实战 EV 增量。
    """
    p1 = max(0.0, min(0.95, float(p1 or 0.0)))
    p2 = max(0.0, min(0.95, float(p2 or 0.0)))
    if p1 <= 0.0 and p2 <= 0.0:
        return {
            "p_unlock": 0.0 if is_cross_pos else 1.0,
            "p_purple": 0.0 if is_cross_pos else 1.0,
            "p_gold": 0.0,
            "p_rainbow": 0.0,
            "expected_apt_pct": 0.0,
            "apt_eval_bonus": 0.0,
        }

    round_step = [
        (1.0 - p1) * (1.0 - p2),
        p1 * (1.0 - p2) + (1.0 - p1) * p2,
        p1 * p2,
    ]
    max_k = max(r for r, _ in POS_APT_ROUND_MIX) * 2
    mixed = [0.0] * (max_k + 1)

    for rounds, weight in POS_APT_ROUND_MIX:
        dist = [1.0]
        for _ in range(rounds):
            nxt = [0.0] * (len(dist) + 2)
            for k, pk in enumerate(dist):
                if pk == 0.0:
                    continue
                nxt[k] += pk * round_step[0]
                nxt[k + 1] += pk * round_step[1]
                nxt[k + 2] += pk * round_step[2]
            dist = nxt
        for k, pk in enumerate(dist):
            mixed[k] += weight * pk

    if not is_cross_pos:
        p_gold = mixed[1] if len(mixed) > 1 else 0.0
        p_rainbow = sum(mixed[2:])
        exp_pct = 0.05 * p_gold + 0.10 * p_rainbow
        apt_bonus = exp_pct * POS_APT_FULL_SCALE_EVAL
        return {
            "p_unlock": 1.0,
            "p_purple": 1.0,
            "p_gold": round(p_gold, 4),
            "p_rainbow": round(p_rainbow, 4),
            "expected_apt_pct": round(exp_pct, 4),
            "apt_eval_bonus": round(apt_bonus, 1),
        }

    p_unlock = sum(mixed[1:])
    p_purple = sum(mixed[2:])
    p_gold_cum = sum(mixed[3:])
    p_rainbow = sum(mixed[4:])
    p_gold_exact = mixed[3] if len(mixed) > 3 else 0.0
    exp_pct = 0.05 * p_gold_exact + 0.10 * p_rainbow
    apt_bonus = (
        p_unlock * POS_APT_CROSS_UNLOCK_EVAL
        + p_purple * POS_APT_CROSS_PURPLE_EVAL
        + p_gold_cum * POS_APT_CROSS_GOLD_EVAL
        + p_rainbow * POS_APT_CROSS_RAINBOW_EVAL
    )
    return {
        "p_unlock": round(p_unlock, 4),
        "p_purple": round(p_purple, 4),
        "p_gold": round(p_gold_cum, 4),
        "p_rainbow": round(p_rainbow, 4),
        "expected_apt_pct": round(exp_pct, 4),
        "apt_eval_bonus": round(apt_bonus, 1),
    }


# ==================== 实战推荐属性重加权 & 笔记技能/角色专属被动协同（2026-12-13） ====================
# 白因子(10021~10038)与双属性训练因子(301~306)归属属性映射（取自 inheritance_rules.json）
WHITE_STAT_EID_TO_PID: dict[int, int] = {
    10021: 101, 10022: 101, 10023: 101,  # 投射
    10024: 102, 10025: 102, 10026: 102,  # 弹跳
    10027: 103, 10028: 103, 10029: 103,  # 防守
    10030: 104, 10031: 104, 10032: 104,  # 体能
    10033: 105, 10034: 105, 10035: 105,  # 运控
    10036: 106, 10037: 106, 10038: 106,  # 意识
}
TRAIN_PAIR_EID_TO_PIDS: dict[int, tuple[int, int]] = {
    301: (101, 102),  # 星菱: 投射+弹跳
    302: (102, 103),  # 山垣: 弹跳+防守
    303: (103, 104),  # 御影: 防守+体能
    304: (104, 105),  # 花咲: 体能+运控
    305: (105, 106),  # 育英: 运控+意识
    306: (106, 101),  # 白鸟: 意识+投射
}
# 实战模式属性重加权标尺（与 base_eval_score / apt_eval_bonus 同尺：1 eval ≈ 1.35 终局属性）
# base_eval_score 已对主练上限给 0.17/pt、非主练上限给 0.05/pt、主练基础给 0.10/pt；
# 实战模式将核心主练上限拉至 0.42/pt（+0.25 增量）、废属性上限归零（-0.05 抵消评分虚分），
# 将核心主练基础拉至 0.32/pt（+0.22 增量），并对角色专属被动/绝技「受XX影响」第三联动属性按 0.85/0.70 高权加分。
COMBAT_CAP_TARGET_RATE = 0.42
COMBAT_STAT_TARGET_RATE = 0.32
COMBAT_WHITE_TILT_WEIGHT = 16.0
COMBAT_WHITE_TILT_MIN = -18.0
COMBAT_WHITE_TILT_MAX = 22.0

# 笔记 #601 技能词条实战协同标尺（零中心先验：未知技能正面视觉卡 = 0.0，避免偏袒 log_gt）
# 实机 20 份日志实锤：#601 存的是 skill_group，白技词条会同时抬升上位金技出现率（整局出现率 ~83%）。
NOTE_SKILL_NEUTRAL_SCORE = 88.0
NOTE_SKILL_POS_SCALE = 0.78
NOTE_SKILL_NEG_SCALE = 0.45
NOTE_SKILL_STAR_MULT = {1: 0.80, 2: 1.00, 3: 1.22}
NOTE_SKILL_BONUS_MIN = -16.0
NOTE_SKILL_BONUS_MAX = 42.0

_CHARS_STATIC_CACHE: Optional[dict[int, dict]] = None
_COMBAT_ATTR_PROFILE_CACHE: dict[tuple[int, tuple[int, ...]], dict] = {}
_NOTE_SKILL_EVAL_CACHE: tuple[float, dict[tuple[int, int, str, int], dict]] = (-1.0, {})


def _get_cached_chars_by_id() -> dict[int, dict]:
    global _CHARS_STATIC_CACHE
    if _CHARS_STATIC_CACHE is None:
        _CHARS_STATIC_CACHE = game_constants.load_characters_by_id(path=CHAR_DB_FILE, players_only=True)
    return _CHARS_STATIC_CACHE


def _extract_char_passive_and_ult_text(char_obj: dict) -> tuple[str, str, str, str]:
    """返回 (passive_name, passive_text, ult_name, ult_text)。"""
    pas_names: list[str] = []
    pas_parts: list[str] = []
    for ext in (char_obj.get("extra_skill_details") or ()):
        if not isinstance(ext, dict):
            continue
        nm = str(ext.get("name") or "").strip()
        if nm:
            pas_names.append(nm)
        if ext.get("desc"):
            pas_parts.append(str(ext["desc"]))
        for lv in (ext.get("levels") or ())[:1]:
            if isinstance(lv, dict) and lv.get("desc"):
                pas_parts.append(str(lv["desc"]))

    ult = char_obj.get("ultimate_skill") or {}
    ult_name = str(ult.get("name") or "").strip() if isinstance(ult, dict) else ""
    ult_parts: list[str] = []
    if isinstance(ult, dict):
        if ult.get("desc"):
            ult_parts.append(str(ult["desc"]))
        for lv in (ult.get("levels") or ())[:1]:
            if isinstance(lv, dict) and lv.get("desc"):
                ult_parts.append(str(lv["desc"]))

    return (
        "/".join(pas_names),
        " ".join(pas_parts),
        ult_name,
        " ".join(ult_parts),
    )


def _extract_scaling_stat_ids(text: str) -> set[int]:
    out: set[int] = set()
    if not text:
        return out
    for m in re.finditer(r"受[^）\)]*?(投射|弹跳|防守|体能|运控|意识)影响", text):
        pid = STAT_NAME_TO_ID.get(m.group(1))
        if pid:
            out.add(pid)
    for m in re.finditer(r"(投射|弹跳|防守|体能|运控|意识)\s*[×\*]", text):
        pid = STAT_NAME_TO_ID.get(m.group(1))
        if pid:
            out.add(pid)
    return out


def _extract_mech_triggers(text: str, *, self_only_filter: bool = False) -> set[str]:
    """提取专属被动/绝技中的可联动战术触发标签。"""
    if not text:
        return set()
    out: set[str] = set()
    if "看破" in text and not any(k in text for k in ("对方看破",)):
        out.add("看破")
    if "结束前" in text:
        out.add("后期")
    # 若文本仅给队友/接球人触发，限制仅保留全队/通用触发类，不强绑自身出手
    teammate_only = self_only_filter and any(k in text for k in ("接球队友", "接球者", "该队友")) and ("自身" not in text)
    for kw in ("扣篮", "上篮", "中投", "三分", "突破", "传球", "挡拆", "盖帽", "抢断", "盯防", "篮板", "技卡", "速卡", "力卡"):
        if kw not in text:
            continue
        if kw in ("扣篮", "上篮", "中投", "三分", "突破") and teammate_only:
            continue
        if f"降低" in text and kw in ("扣篮", "上篮", "中投", "三分") and ("对方" in text):
            # 排除「对方降低上篮和扣篮威力」这类敌方弱化描述
            if re.search(rf"对方[^。]*?{kw}", text) and not re.search(rf"自身[^。]*?{kw}", text):
                continue
        out.add(kw)
    if "后撤步" in text or "横撤步" in text:
        out.add("三分")
    if "耐力" in text and ("回复" in text or "吸取" in text or "消耗" in text):
        out.add("耐力")
    return out


def get_char_combat_attr_profile(
    core_id: int,
    rec_stats: Optional[list] = None,
    char_obj: Optional[dict] = None,
) -> dict:
    """
    构建角色实战模式六维属性权重与专属被动/绝技协同画像（100% 数据驱动，取自 characters.json）：
    - Tier 1 (1.00): 角色推荐主练属性 (recommend_train / rec_stats)
    - Tier 1.5 (0.85 / 0.70): 非主练但被专属被动/绝技显式标明「受XX影响」或写入威力公式的联动属性
      （如 亚理纱-意识、卧云-意识、春澄-意识、洺瑶-体能）
    - Tier 2 (0.45): 职责/高潜力次级实用属性
    - Tier 3 (0.10): 实战低效废属性（上限虚分将在实战模式归零）
    """
    cid = int(core_id or 0)
    cobj = char_obj if isinstance(char_obj, dict) and char_obj else _get_cached_chars_by_id().get(cid, {})
    eff_rec = tuple(sorted({int(x) for x in (rec_stats if rec_stats is not None else get_char_rec_stat_ids(cobj)) if int(x) in STAT_NAMES}))
    cache_key = (cid, eff_rec)
    if char_obj is None and cache_key in _COMBAT_ATTR_PROFILE_CACHE:
        return _COMBAT_ATTR_PROFILE_CACHE[cache_key]

    pas_name, pas_txt, ult_name, ult_txt = _extract_char_passive_and_ult_text(cobj)
    pas_scale_ids = _extract_scaling_stat_ids(pas_txt)
    ult_scale_ids = _extract_scaling_stat_ids(ult_txt)

    rec_set = set(eff_rec)
    roles = {str(r).strip() for r in (cobj.get("role_type") or ()) if str(r).strip()}
    pot6 = cobj.get("potential_6d") or {}

    weights: dict[int, float] = {}
    tiers: dict[int, str] = {}
    extra_passive_ids: list[int] = []
    extra_ult_ids: list[int] = []

    for pid, pname in STAT_NAMES.items():
        if pid in rec_set:
            weights[pid] = 1.00
            tiers[pid] = "rec"
        elif pid in pas_scale_ids:
            weights[pid] = 0.85
            tiers[pid] = "passive_scale"
            extra_passive_ids.append(pid)
        elif pid in ult_scale_ids:
            weights[pid] = 0.70
            tiers[pid] = "ult_scale"
            extra_ult_ids.append(pid)
        else:
            pot_val = int(pot6.get(pname) or 0)
            is_sec = (
                pot_val >= 200
                or ("防守者" in roles and pid == 103)
                or ("篮板手" in roles and pid in (102, 104))
                or ("组织者" in roles and pid in (105, 106))
            )
            if is_sec:
                weights[pid] = 0.45
                tiers[pid] = "secondary"
            else:
                weights[pid] = 0.10
                tiers[pid] = "dump"

    pas_triggers = _extract_mech_triggers(pas_txt, self_only_filter=True)
    ult_triggers = _extract_mech_triggers(ult_txt, self_only_filter=True) - pas_triggers

    profile = {
        "char_id": cid,
        "rec_set": rec_set,
        "weights": weights,
        "tiers": tiers,
        "passive_scale_ids": sorted(pas_scale_ids),
        "extra_passive_ids": sorted(extra_passive_ids),
        "extra_ult_ids": sorted(extra_ult_ids),
        "passive_name": pas_name,
        "ult_name": ult_name,
        "passive_triggers": pas_triggers,
        "ult_triggers": ult_triggers,
    }
    if char_obj is None:
        _COMBAT_ATTR_PROFILE_CACHE[cache_key] = profile
    return profile


def calc_note_combat_attr_bonus(note: dict, attr_profile: dict) -> dict:
    """
    计算单本笔记在实战模式下相对评分模式的「推荐属性 + 专属被动联动属性」增量 EV：
    - 上限因子：核心主练 +0.25/pt、被动/绝技联动高权加分、低效废属性 -0.05/pt（抵消评分虚分）
    - 基础属性因子：核心主练 +0.22/pt、被动/绝技联动高权加分、废属性 +0
    - 背面已知白因子(10021~10038)：采用零均值倾斜度加分，确保仅扫正面的视觉卡保持 0.0 无偏先验。
    """
    if not isinstance(note, dict) or not attr_profile:
        return {"eval_bonus": 0.0, "cap_delta": 0.0, "stat_delta": 0.0, "white_tilt": 0.0, "tags": []}

    weights: dict[int, float] = attr_profile.get("weights") or {}
    tiers: dict[int, str] = attr_profile.get("tiers") or {}
    rec_set: set[int] = attr_profile.get("rec_set") or set()
    if not weights:
        return {"eval_bonus": 0.0, "cap_delta": 0.0, "stat_delta": 0.0, "white_tilt": 0.0, "tags": []}

    cap_delta = 0.0
    stat_delta = 0.0
    tags: list[str] = []
    seen_tags: set[str] = set()

    def _add_tag(t: str) -> None:
        if t and t not in seen_tags:
            seen_tags.add(t)
            tags.append(t)

    for k_str, v in (note.get("cap_bonuses") or {}).items():
        try:
            pid, val = int(k_str), int(v)
        except (TypeError, ValueError):
            continue
        if val <= 0 or pid not in weights:
            continue
        w = weights[pid]
        tier = tiers.get(pid, "dump")
        if pid in rec_set:
            # base 已给 0.17/pt，目标 0.42/pt
            cap_delta += val * (COMBAT_CAP_TARGET_RATE - 0.17)
            _add_tag(f"主练{STAT_NAMES[pid]}上限")
        elif w <= 0.12:
            # 废属性上限归零（抵消 base 的 total_cap_gain * 0.05）
            cap_delta -= val * 0.05
        else:
            cap_delta += val * (COMBAT_CAP_TARGET_RATE * w - 0.05)
            if tier == "passive_scale":
                _add_tag(f"被动联动·{STAT_NAMES[pid]}上限")
            elif tier == "ult_scale":
                _add_tag(f"绝技联动·{STAT_NAMES[pid]}上限")

    for k_str, v in (note.get("stat_bonuses") or {}).items():
        try:
            pid, val = int(k_str), int(v)
        except (TypeError, ValueError):
            continue
        if val <= 0 or pid not in weights:
            continue
        w = weights[pid]
        tier = tiers.get(pid, "dump")
        if pid in rec_set:
            # base 已给 0.10/pt，目标 0.32/pt
            stat_delta += val * (COMBAT_STAT_TARGET_RATE - 0.10)
        elif w > 0.12:
            stat_delta += val * (COMBAT_STAT_TARGET_RATE * w)
            if tier == "passive_scale":
                _add_tag(f"被动联动·{STAT_NAMES[pid]}")
            elif tier == "ult_scale":
                _add_tag(f"绝技联动·{STAT_NAMES[pid]}")

    # 零均值白因子倾斜度（仅当背面存在 ≥6 条 10021~10038 白因子时启用，正面视觉卡自然为 0.0）
    white_tilt = 0.0
    white_by_pid: dict[int, list[int]] = {}
    all_w_stars: list[int] = []
    for item in (note.get("special_entries") or ()):
        if not isinstance(item, dict):
            continue
        eid = int(item.get("entry_id") or 0)
        pid = WHITE_STAT_EID_TO_PID.get(eid)
        if pid:
            st = max(1, min(3, int(item.get("star") or 1)))
            white_by_pid.setdefault(pid, []).append(st)
            all_w_stars.append(st)
    if len(all_w_stars) >= 6:
        mean_star = sum(all_w_stars) / float(len(all_w_stars))
        mean_w = sum(weights.values()) / float(len(weights))
        raw_tilt = 0.0
        for pid, w in weights.items():
            sts = white_by_pid.get(pid)
            if not sts:
                continue
            avg_st = sum(sts) / float(len(sts))
            raw_tilt += (w - mean_w) * (avg_st - mean_star)
        white_tilt = max(COMBAT_WHITE_TILT_MIN, min(COMBAT_WHITE_TILT_MAX, raw_tilt * COMBAT_WHITE_TILT_WEIGHT))

    total = cap_delta + stat_delta + white_tilt
    return {
        "eval_bonus": round(total, 1),
        "cap_delta": round(cap_delta, 1),
        "stat_delta": round(stat_delta, 1),
        "white_tilt": round(white_tilt, 1),
        "tags": tags[:2],
    }


def _extract_note_resolved_skills(note: dict) -> list[dict]:
    """提取单本笔记中已实锤的 #601 技能词条（兼容 log_gt 与 visual_detail），解析出 skill_id / name / rarity / star。"""
    if not isinstance(note, dict):
        return []
    sk_by_id, sk_by_name = get_skill_catalog_maps()
    found: list[dict] = []
    seen_keys: set[tuple[int, str]] = set()

    def _push(raw_sid: int, raw_name: str, raw_star: int, raw_rarity: str = "") -> None:
        sid = int(raw_sid or 0)
        nm = str(raw_name or "").strip()
        if nm in ("", "技能") and sid <= 0:
            return
        sk_meta = sk_by_id.get(sid) if sid > 0 else None
        if sk_meta is None and nm:
            sk_meta = sk_by_name.get(nm)
            if sk_meta is not None:
                sid = int(sk_meta.get("skill_id") or 0)
        if sk_meta is None and sid <= 0:
            return
        eff_name = str((sk_meta or {}).get("name") or nm).strip()
        eff_rarity = str((sk_meta or {}).get("rarity") or raw_rarity or "").strip()
        key = (sid, eff_name)
        if key in seen_keys:
            return
        seen_keys.add(key)
        found.append({
            "skill_id": sid,
            "name": eff_name,
            "rarity": eff_rarity,
            "star": max(1, min(3, int(raw_star or 1))),
            "meta": sk_meta,
        })

    for item in (note.get("skill_entries") or ()):
        if not isinstance(item, dict):
            continue
        _push(
            int(item.get("skill_id") or item.get("id") or 0),
            str(item.get("name") or ""),
            int(item.get("star") or 1),
            str(item.get("rarity") or ""),
        )

    for item in (note.get("special_entries") or ()):
        if not isinstance(item, dict):
            continue
        eid = int(item.get("entry_id") or 0)
        etype = int(item.get("type") or 0)
        if eid != 601 and etype != 6:
            continue
        _push(
            int(item.get("skill_id") or 0),
            str(item.get("name") or ""),
            int(item.get("star") or 1),
            str(item.get("rarity") or ""),
        )
    return found


_LATE_GAME_SKILL_NAMES = frozenset({"后程发力", "后段稳固", "后程抢势", "渐入佳境", "终局磐石", "决胜时刻", "尾声爆发"})
_MID_SHOT_EXTRA_NAMES = frozenset({"稳步精进", "千锤百炼", "中投好手", "中投大师"})


def _check_passive_skill_synergy(
    sk_meta: dict,
    up_meta: Optional[dict],
    attr_profile: dict,
) -> tuple[float, str]:
    """
    检查笔记 #601 技能（含其上位金技）是否与目标角色的专属被动/绝技存在直接机制协同。
    返回 (bonus_points_on_skill_scale, short_label)。
    """
    pas_trigs: set[str] = attr_profile.get("passive_triggers") or set()
    ult_trigs: set[str] = attr_profile.get("ult_triggers") or set()
    if not pas_trigs and not ult_trigs:
        return 0.0, ""

    metas = [m for m in (sk_meta, up_meta) if isinstance(m, dict)]
    names = [str(m.get("name") or "") for m in metas]
    joined_name = " ".join(names)
    descs = " ".join(str(m.get("desc") or "") for m in metas)
    shot_acts: set[str] = set()
    stance_zones: set[str] = set()
    pref_styles: set[str] = set()
    for m in metas:
        for a in (m.get("shot_actions") or ()):
            shot_acts.add(str(a))
        if m.get("stance_zone"):
            stance_zones.add(str(m["stance_zone"]))
        if m.get("preferred_style"):
            pref_styles.add(str(m["preferred_style"]))

    is_enemy_debuff = any(k in joined_name for k in ("制约", "克制", "削减", "打击", "妨碍", "破译"))
    matched_tags: set[str] = set()
    if "看破" in joined_name:
        matched_tags.add("看破")
    if any(nm in _LATE_GAME_SKILL_NAMES for nm in names) or "比赛结束前" in descs:
        matched_tags.add("后期")
    if "中投" in joined_name or any(nm in _MID_SHOT_EXTRA_NAMES for nm in names) or "mid_shot" in shot_acts or "mid" in stance_zones:
        matched_tags.add("中投")
    if "三分" in joined_name or "远投" in joined_name or "远程" in joined_name or "three" in shot_acts or "far" in stance_zones:
        matched_tags.add("三分")
    if "扣篮" in joined_name or "dunk" in shot_acts:
        matched_tags.add("扣篮")
    if "上篮" in joined_name or "layup" in shot_acts:
        matched_tags.add("上篮")
    if "突破" in joined_name or "drive" in shot_acts:
        matched_tags.add("突破")
    if "传球" in joined_name or "助攻" in joined_name:
        matched_tags.add("传球")
    if "挡拆" in joined_name:
        matched_tags.add("挡拆")
    if "盖帽" in joined_name:
        matched_tags.add("盖帽")
    if "抢断" in joined_name:
        matched_tags.add("抢断")
    if "盯防" in joined_name:
        matched_tags.add("盯防")
    if "篮板" in joined_name or "卡位" in joined_name:
        matched_tags.add("篮板")
    if not is_enemy_debuff:
        if "体能" in joined_name or ("耐力" in joined_name and "削减" not in joined_name):
            matched_tags.add("耐力")
        if "技巧" in pref_styles:
            matched_tags.add("技卡")
        if "速度" in pref_styles:
            matched_tags.add("速卡")
        if "力量" in pref_styles:
            matched_tags.add("力卡")

    hit_pas = matched_tags & pas_trigs
    if hit_pas:
        # 优先输出最具辨识度的机制关键词
        prio = ("看破", "后期", "中投", "三分", "扣篮", "上篮", "突破", "盖帽", "抢断", "盯防", "篮板", "挡拆", "传球", "技卡", "速卡", "力卡", "耐力")
        kw = next((k for k in prio if k in hit_pas), sorted(hit_pas)[0])
        pts = 8.0 if kw in ("看破", "后期", "中投", "三分", "扣篮", "上篮", "突破", "盖帽", "抢断", "盯防", "篮板") else 6.0
        return pts, f"被动协同·{kw}"

    hit_ult = matched_tags & ult_trigs
    if hit_ult:
        prio = ("看破", "三分", "扣篮", "上篮", "突破", "盖帽", "抢断", "盯防", "篮板", "耐力")
        kw = next((k for k in prio if k in hit_ult), sorted(hit_ult)[0])
        # 注：skill_advisor 已为 foresee_synergy 加分，此处叠加温和 +6 避免重复放大
        pts = 6.0
        return pts, f"绝技协同·{kw}"

    return 0.0, ""


def _score_single_note_skill_for_char(
    core_id: int,
    skill_id: int,
    skill_name: str,
    star: int,
    attr_profile: dict,
) -> dict:
    """用 skill_advisor 实机校准引擎 + 角色专属被动协同评估单条 #601 技能在实战模式下的零中心 EV 增量。"""
    global _NOTE_SKILL_EVAL_CACHE
    sk_by_id, sk_by_name = get_skill_catalog_maps()
    cat_mtime = _SKILL_CAT_CACHE[0]
    if _NOTE_SKILL_EVAL_CACHE[0] != cat_mtime:
        _NOTE_SKILL_EVAL_CACHE = (cat_mtime, {})
    ckey = (int(core_id), int(skill_id), str(skill_name), int(star))
    cached = _NOTE_SKILL_EVAL_CACHE[1].get(ckey)
    if cached is not None:
        return cached

    st_clamped = max(1, min(3, int(star or 1)))
    sk_meta = sk_by_id.get(skill_id) if skill_id > 0 else None
    if not isinstance(sk_meta, dict) and skill_name:
        sk_meta = sk_by_name.get(skill_name)
    if not isinstance(sk_meta, dict):
        return {
            "skill_id": int(skill_id or 0),
            "name": str(skill_name or "").strip(),
            "rarity": "",
            "star": st_clamped,
            "up_name": "",
            "eff_score": NOTE_SKILL_NEUTRAL_SCORE,
            "fit": "neutral",
            "passive_synergy": False,
            "passive_label": "",
            "eval_bonus": 0.0,
            "tag": "",
            "known_in_catalog": False,
        }

    eff_sid = int(sk_meta.get("skill_id") or skill_id or 0)
    up_ids = [int(x) for x in (sk_meta.get("replaced_by_skill_ids") or ()) if int(x) > 0]
    up_sid = up_ids[0] if up_ids else 0
    up_meta = sk_by_id.get(up_sid) if up_sid > 0 else None
    up_name = str(up_meta.get("name") or "") if isinstance(up_meta, dict) else ""

    try:
        try:
            import skill_advisor as _sa
        except ImportError:  # pragma: no cover
            from src import skill_advisor as _sa
        c1 = _sa.score_skill_for_character(int(core_id), eff_sid, skill_mode="combat")
        s1 = float(c1.get("score") or NOTE_SKILL_NEUTRAL_SCORE)
        fit = str(c1.get("offense_fit") or "neutral")
        if up_sid > 0 and isinstance(up_meta, dict):
            c2 = _sa.score_skill_for_character(int(core_id), up_sid, skill_mode="combat")
            s2 = float(c2.get("score") or s1)
            eff_score = 0.45 * s1 + 0.55 * s2
            if str(c2.get("offense_fit") or "") == "core":
                fit = "core"
            elif str(c2.get("offense_fit") or "") == "mismatch":
                fit = "mismatch"
        else:
            eff_score = s1
    except Exception:
        eff_score = NOTE_SKILL_NEUTRAL_SCORE
        fit = "neutral"

    pas_pts, pas_lbl = _check_passive_skill_synergy(sk_meta, up_meta, attr_profile)
    # 严防在 skill_advisor 明确判定空转/跨色不符时倒挂发放被动协同大奖
    if fit == "mismatch" or eff_score < 76.0:
        pas_pts = 0.0
        pas_lbl = ""

    raw_delta = (eff_score - NOTE_SKILL_NEUTRAL_SCORE) + pas_pts
    if raw_delta >= 0.0:
        bonus = min(NOTE_SKILL_BONUS_MAX, raw_delta * NOTE_SKILL_POS_SCALE * NOTE_SKILL_STAR_MULT[st_clamped])
    else:
        bonus = max(NOTE_SKILL_BONUS_MIN, raw_delta * NOTE_SKILL_NEG_SCALE)

    rarity = str(sk_meta.get("rarity") or "")
    if pas_lbl:
        tag = f"{sk_meta.get('name', skill_name)}({pas_lbl})"
    elif bonus >= 14.0:
        tag = f"{sk_meta.get('name', skill_name)}({'金技' if rarity == '金' else '契合'})"
    elif bonus <= -7.0:
        tag = f"{sk_meta.get('name', skill_name)}(偏错配)"
    else:
        tag = str(sk_meta.get("name") or skill_name)

    res = {
        "skill_id": eff_sid,
        "name": str(sk_meta.get("name") or skill_name),
        "rarity": rarity,
        "star": st_clamped,
        "up_name": up_name,
        "eff_score": round(eff_score, 1),
        "fit": fit,
        "passive_synergy": bool(pas_lbl),
        "passive_label": pas_lbl,
        "eval_bonus": round(bonus, 1),
        "tag": tag,
        "known_in_catalog": True,
    }
    _NOTE_SKILL_EVAL_CACHE[1][ckey] = res
    return res


def evaluate_note_skill_synergy(
    note: dict,
    core_id: int,
    attr_profile: dict,
) -> dict:
    """
    评估单本笔记的 #601 技能词条与目标球员实战画像及专属被动/绝技的协同收益：
    - 仅扫正面未知技能词条的视觉卡返回 known=False, eval_bonus=0.0（零偏差中性先验）；
    - 日志真值 / 详情扫卡按 skill_group（含上位金技）综合计价，并输出精炼可读标签。
    """
    skills = _extract_note_resolved_skills(note)
    if not skills:
        return {
            "known": False,
            "skills": [],
            "eval_bonus": 0.0,
            "primary_skill": None,
            "passive_synergy": False,
            "tag": "",
        }

    evaluated: list[dict] = []
    total_bonus = 0.0
    for sk in skills:
        ev = _score_single_note_skill_for_char(
            core_id, sk["skill_id"], sk["name"], sk["star"], attr_profile
        )
        evaluated.append(ev)
        total_bonus += float(ev.get("eval_bonus") or 0.0)

    total_bonus = max(NOTE_SKILL_BONUS_MIN, min(NOTE_SKILL_BONUS_MAX, total_bonus))
    evaluated.sort(
        key=lambda x: (
            -int(bool(x.get("known_in_catalog", True))),
            -int(bool(x.get("passive_synergy"))),
            -abs(float(x.get("eval_bonus") or 0.0)),
            -int(x.get("star") or 0),
        )
    )
    has_known = any(bool(x.get("known_in_catalog", True)) for x in evaluated)
    primary = evaluated[0] if has_known else None
    return {
        "known": has_known,
        "skills": evaluated,
        "eval_bonus": round(total_bonus, 1),
        "primary_skill": primary,
        "passive_synergy": any(bool(x.get("passive_synergy")) for x in evaluated),
        "tag": str((primary or {}).get("tag") or ""),
    }


def format_note_highlights(note: dict, target_rec_stats: Optional[list] = None) -> str:
    """将笔记的核心亮点（上限因子、属性因子、经理超能力、高星剧本/位置因子）浓缩为简短可读标签。"""
    parts = []
    rec_set = set(int(x) for x in (target_rec_stats or []))

    cap_b = {int(k): int(v) for k, v in note.get("cap_bonuses", {}).items()}
    if cap_b:
        cap_items = sorted(cap_b.items(), key=lambda kv: (kv[0] not in rec_set, -kv[1]))
        cap_str = "/".join(
            f"{'★' if k in rec_set else ''}{STAT_NAMES.get(k, str(k))}上限+{v}"
            for k, v in cap_items[:2]
        )
        parts.append(cap_str)

    stat_b = {int(k): int(v) for k, v in note.get("stat_bonuses", {}).items()}
    if stat_b:
        stat_items = sorted(stat_b.items(), key=lambda kv: (kv[0] not in rec_set, -kv[1]))
        stat_str = "/".join(
            f"{'★' if k in rec_set else ''}{STAT_NAMES.get(k, str(k))}+{v}"
            for k, v in stat_items[:2]
        )
        parts.append(stat_str)

    sp_info = get_note_superpower_info(note)
    if sp_info["known"] and (sp_info["star"] or 0) > 0:
        if sp_info.get("kind") == "snow_exp":
            parts.append(f"❄️雪原{sp_info['star']}★")
        else:
            parts.append(f"✨超能力{sp_info['star']}★")

    sp = note.get("special_entries", [])
    high_sp = [
        x for x in sp
        if int(x.get("entry_id") or 0) not in SUPERPOWER_ENTRY_IDS
        and not _is_snow_exp_entry(x)
        and str(x.get("name") or "").strip() not in ("", "技能", "经理的超能力")
        and (x.get("type") in (101, 102, 103, 104, 3, 6) or x.get("star", 1) >= 2)
    ]
    if high_sp:
        # 优先展示已解析出真名的 #601 技能词条，其次位置适性/高星词条
        high_sp.sort(key=lambda x: (0 if int(x.get("type") or 0) == 6 else (1 if int(x.get("type") or 0) == 3 else 2), -int(x.get("star") or 0)))
        parts.append(f"{high_sp[0]['name']}{int(high_sp[0].get('star') or 1)}★")
    elif note.get("position_sticker"):
        pos_lbl_map = {"PG": "控卫适性", "SG": "分卫适性", "SF": "小前适性", "PF": "大前适性", "C": "中锋适性"}
        ps = str(note.get("position_sticker") or "").strip()
        if ps:
            parts.append(pos_lbl_map.get(ps, ps))

    return " · ".join(parts) if parts else f"共{note.get('entry_num', 0)}条因子"


def sync_note_and_actor_pool(
    chars: dict,
    entries_catalog: dict,
    force_rescan: bool = False,
    docs_dir: Optional[str] = None,
    log_dir: Optional[str] = None,
    max_new_logs: int = 30,
) -> dict:
    """
    从本地存档目录 (ob_*) 与历史日志 (Logs/*.txt) 同步：
    - owned_actors: 玩家已解锁的球员 ID 列表
    - own_notes: 玩家自备笔记字典 {note_id_str: note_obj}
    - borrowed_notes: 好友/社团助战借用过的笔记字典 {note_id_str: note_obj}
    - min_kept_rank: 自动回收设置保留的最低品阶（默认 5 阶金）
    按日志 (mtime, size) 增量缓存，避免重复全盘读取历史大日志，并与 data/note_pool.json 原子持久化。
    """
    pool_file = _get_note_pool_file(ensure_parent=True)
    overrides_file = _get_note_overrides_file()
    vcache_file = get_note_visual_cache_file(pool_file=pool_file)
    with _CACHE_LOCK, storage_io.multi_path_lock([pool_file, overrides_file, vcache_file]):
        active_docs_dir, active_log_dir = _resolve_active_game_dirs(docs_dir=docs_dir, log_dir=log_dir)
        has_valid_docs = bool(active_docs_dir and os.path.isdir(active_docs_dir))
        has_valid_logs = bool(active_log_dir and os.path.isdir(active_log_dir))

        cached = {
            "owned_actors": [],
            "own_notes": {},
            "borrowed_notes": {},
            "min_kept_rank": 5,
            "archived_ids": [],
            "scanned_logs": {},
            "dirty_events": [],
            "last_authoritative_sweep_mtime": 0.0,
        }
        has_existing_cache = os.path.exists(pool_file)
        prev_serialized: Optional[str] = None
        if has_existing_cache:
            try:
                with open(pool_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    cached = loaded
                    prev_serialized = json.dumps(loaded, sort_keys=True, ensure_ascii=False)
            except Exception:
                pass

        if not has_valid_docs and not has_valid_logs and not has_existing_cache:
            return cached

        override_archived, manual_borrows = _load_note_overrides()
        archived_ids = set(str(x) for x in cached.get("archived_ids", [])) | override_archived
        scanned_logs = {} if force_rescan else dict(cached.get("scanned_logs") or {})
        role_skipped_logs: dict[str, dict] = (
            {}
            if force_rescan
            else (
                dict(cached.get("role_skipped_logs") or {})
                if isinstance(cached.get("role_skipped_logs"), dict)
                else {}
            )
        )
        had_role_skipped_key = "role_skipped_logs" in cached
        legacy_601_checked_logs: dict[str, dict] = (
            {}
            if force_rescan
            else (
                dict(cached.get("legacy_601_checked_logs") or {})
                if isinstance(cached.get("legacy_601_checked_logs"), dict)
                else {}
            )
        )
        had_legacy_checked_key = "legacy_601_checked_logs" in cached
        owned_set = set() if force_rescan else set(int(x) for x in cached.get("owned_actors", []) if int(x) in chars)
        bucket_sweeps = dict(cached.get("bucket_sweeps") or {}) if isinstance(cached.get("bucket_sweeps"), dict) else {}
        own_sweep_ts = max(
            float(cached.get("last_authoritative_sweep_mtime") or 0.0),
            float((bucket_sweeps.get("own") or {}).get("mtime") or 0.0),
        )
        friend_sweep_ts = float((bucket_sweeps.get("friend") or {}).get("mtime") or 0.0)
        guild_sweep_ts = float((bucket_sweeps.get("guild") or {}).get("mtime") or 0.0)

        # 仅从缓存加载日志真值笔记与 P1-B 纯本地视觉笔记（保留后者以便后续日志实锤时原地升格，绝不保留旧版遗留脏键）
        # 若某桶已完成权威视觉盘点，即便 force_rescan 也保留视觉在库快照，使日志重扫仅做深层词条补全、绝不复活过时卡
        if force_rescan:
            own_notes = (
                {
                    str(k): dict(v)
                    for k, v in (cached.get("own_notes") or {}).items()
                    if isinstance(v, dict)
                    and str(k) not in archived_ids
                    and (_is_p1b_visual_note(v) or float(v.get("visual_seen_at") or 0.0) > 0.0)
                }
                if own_sweep_ts > 0.0
                else {}
            )
            borrowed_notes = (
                {
                    str(k): dict(v)
                    for k, v in (cached.get("borrowed_notes") or {}).items()
                    if isinstance(v, dict)
                    and str(k) not in archived_ids
                    and (_is_p1b_visual_note(v) or float(v.get("visual_seen_at") or 0.0) > 0.0)
                }
                if (friend_sweep_ts > 0.0 or guild_sweep_ts > 0.0)
                else {}
            )
        else:
            own_notes = {
                str(k): dict(v)
                for k, v in (cached.get("own_notes") or {}).items()
                if isinstance(v, dict)
                and str(k) not in archived_ids
                and (not str(k).startswith("v_") or _is_p1b_visual_note(v))
            }
            borrowed_notes = {
                str(k): dict(v)
                for k, v in (cached.get("borrowed_notes") or {}).items()
                if isinstance(v, dict)
                and str(k) not in archived_ids
                and (not str(k).startswith("v_") or _is_p1b_visual_note(v))
            }

        nickname_bindings = (
            dict(cached.get("nickname_bindings") or {})
            if isinstance(cached.get("nickname_bindings"), dict)
            else {}
        )
        soft_archived_own = (
            dict(cached.get("soft_archived_own") or {})
            if isinstance(cached.get("soft_archived_own"), dict)
            else {}
        )
        soft_archived_borrowed = (
            dict(cached.get("soft_archived_borrowed") or {})
            if isinstance(cached.get("soft_archived_borrowed"), dict)
            else {}
        )
        # 历史手动借用条仅在尚未被视觉盘点淘汰（未完成好友视觉核销且未进软归档）时作为兼容兜底注入，绝不借尸还魂
        for k, v in manual_borrows.items():
            if k in archived_ids or k in borrowed_notes or k in soft_archived_borrowed:
                continue
            if friend_sweep_ts > 0.0:
                continue
            borrowed_notes[k] = dict(v)
        min_kept_rank = int(cached.get("min_kept_rank", 5))

        def _has_active_own_match(nid_str: str, cand: dict) -> bool:
            if nid_str in own_notes:
                return True
            for vk, vn in own_notes.items():
                if not str(vk).startswith("v_") or not isinstance(vn, dict):
                    continue
                if _fingerprints_compatible_for_promotion(cand, vn):
                    return True
                if (
                    int(vn.get("actor_id") or 0) == int(cand.get("actor_id") or 0)
                    and int(vn.get("score") or 0) == int(cand.get("score") or 0)
                ):
                    return True
            return False

        def _find_active_borrow_match(nid_str: str, cand: dict) -> Optional[dict]:
            if nid_str in borrowed_notes and isinstance(borrowed_notes.get(nid_str), dict):
                return borrowed_notes[nid_str]
            c_fr = str(cand.get("friend") or "").strip()
            c_aid = int(cand.get("actor_id") or 0)
            c_sc = int(cand.get("score") or 0)
            for vk, vn in borrowed_notes.items():
                if not str(vk).startswith("v_") or not isinstance(vn, dict):
                    continue
                v_fr = str(vn.get("friend") or "").strip()
                v_fp = str(vn.get("nickname_fingerprint") or (v_fr if _is_nickname_fp(v_fr) else "")).strip()
                bound_fr = nickname_bindings.get(v_fp, "") if v_fp else ""
                same_friend = bool((c_fr and v_fr == c_fr) or (bound_fr and c_fr == bound_fr))
                if int(vn.get("actor_id") or 0) == c_aid and abs(int(vn.get("score") or 0) - c_sc) <= 1:
                    if same_friend or _is_nickname_fp(v_fr):
                        return vn
                elif (
                    same_friend
                    and get_note_precision_layer(vk, vn) == "visual_front"
                    and _same_borrow_card_stats_despite_avatar_mismatch(cand, vn)
                ):
                    return vn
            return None

        def _has_active_borrow_match(nid_str: str, cand: dict) -> bool:
            return _find_active_borrow_match(nid_str, cand) is not None

        # 1. 扫描 Documents/ob_*/ 下的 new_initactor.json 与 edu_recycle_note_quality_pref.json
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
            for ob_dir in sorted(glob.glob(os.path.join(active_docs_dir, "ob_*"))):
                if not os.path.isdir(ob_dir):
                    continue
                ob_name = os.path.basename(ob_dir)
                ob_eid = ob_name[3:].strip() if ob_name.startswith("ob_") else ""
                if active_role_id and ob_eid and ob_eid != active_role_id:
                    continue
                init_file = os.path.join(ob_dir, "new_initactor.json")
                if os.path.exists(init_file):
                    try:
                        with open(init_file, "r", encoding="utf-8") as f:
                            d = json.load(f)
                        if isinstance(d, dict):
                            for k in d.keys():
                                if str(k).isdigit():
                                    cid = int(k)
                                    if cid in chars:
                                        owned_set.add(cid)
                        elif isinstance(d, list):
                            for k in d:
                                if str(k).isdigit():
                                    cid = int(k)
                                    if cid in chars:
                                        owned_set.add(cid)
                    except Exception:
                        pass

                recycle_file = os.path.join(ob_dir, "edu_recycle_note_quality_pref.json")
                if os.path.exists(recycle_file):
                    try:
                        with open(recycle_file, "r", encoding="utf-8") as f:
                            pref = json.load(f)
                        # pref 为长度 7 的布尔数组，true 表示自动分解，首个 false 对应保留的最低品阶
                        if isinstance(pref, list):
                            for idx, is_recycled in enumerate(pref):
                                if not is_recycled:
                                    min_kept_rank = idx + 1
                                    break
                    except Exception:
                        pass

        # 2. 扫描 Logs/*.txt 提取完整笔记结构、玩家选人记录与库存变动脏标（空日志不占配额）
        # S2 新版日志部分 note_data 块会在 entry 前多出标量字段（如 chapter_cfg_id = 6,），须兼容跳过且绝不跨过嵌套 { }
        note_block_re = re.compile(
            r"note_data\s*=\s*\{\s*(?:[a-zA-Z_][a-zA-Z0-9_]*\s*=\s*[^{},]+\s*,\s*)*entry\s*=\s*\{(.*?)\},\s*entry_num\s*=\s*(\d+),\s*initactor_id\s*=\s*(\d+),\s*is_locked\s*=\s*(true|false),\s*mark_type\s*=\s*(\d+),\s*note_id\s*=\s*(\d+),\s*note_rank\s*=\s*(\d+),\s*note_score\s*=\s*(\d+)",
            re.S,
        )
        note_dirty_markers = (
            ("note.cs_compound_note", "合成新笔记"),
            ("note.cs_batch_compound_note", "批量合成笔记"),
            ("note.sc_note_decompose_info", "分解笔记"),
            ("edu_end_note_breakdown_view", "完赛产出/分解笔记"),
        )
        dirty_events: list[dict] = [] if force_rescan else [
            dict(ev) for ev in (cached.get("dirty_events") or []) if isinstance(ev, dict)
        ]

        _note_ts_hdr_re = re.compile(r"^\ufeff?\[(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\]")

        def _stream_extract_note_sync_text(
            lp_path: str,
            *,
            skill_group_only: bool = False,
            fast_delta_prev_size: int = 0,
            cur_file_size: int = 0,
            active_role_id: str = "",
            is_primary_active: bool = True,
            filter_by_role: bool = False,
        ) -> tuple[bool, str, Optional[str]]:
            """
            逐行流式提取笔记同步所需切片（严禁整文件 f.read()，避免超大日志触发 MemoryError）。
            支持 `filter_by_role=True` 时按行追踪 `RoleIdentityTracker`，严格只消费当前激活账号区间内的事件，
            杜绝同客户端进程切号时漏扫或跨账号串池。
            返回 (has_rel, extracted_text, fast_delta_only_text)：
            - 当 fast_delta_prev_size > 0 且末尾追加 <=2MB 的增量段不含 note_data / borrow_note_info / 脏标 / 登录切号时，
              在同一文件句柄上直接返回 (False, "", delta_txt)，彻底跳过数十 MB 前缀扫描且严格保持单次 open。
            """
            has_rel = False
            out_chunks: list[str] = []
            last_ts_ln = ""
            in_blk = False
            blk_depth = 0
            blk_chars = 0
            blk_max_chars = 512 * 1024
            role_tracker = RoleIdentityTracker() if filter_by_role else None

            def _open_blk_depth(s: str, start_idx: int) -> int:
                bp = s.find("{", start_idx)
                if bp == -1:
                    return 0
                d = s.count("{", bp) - s.count("}", bp)
                return d if d > 0 else 0

            with open(lp_path, "rb") as fb:
                if (
                    not skill_group_only
                    and fast_delta_prev_size > 0
                    and cur_file_size > fast_delta_prev_size
                    and (cur_file_size - fast_delta_prev_size) <= 2 * 1024 * 1024
                ):
                    fb.seek(max(0, fast_delta_prev_size - 4096))
                    delta_txt = fb.read().decode("utf-8", errors="ignore")
                    has_delta_note_change = (
                        "note_data" in delta_txt
                        or "borrow_note_info" in delta_txt
                        or any(mk in delta_txt for mk, _ in note_dirty_markers)
                        or (filter_by_role and ("sc_enter_game" in delta_txt or "cs_choose_role" in delta_txt))
                    )
                    if not has_delta_note_change:
                        return False, "", delta_txt
                    fb.seek(0)

                for raw_line in fb:
                    if not raw_line:
                        continue
                    line = raw_line.decode("utf-8", errors="ignore")
                    if role_tracker is not None:
                        prev_rid = role_tracker.role_id
                        role_tracker.feed_line(line)
                        cur_rid = role_tracker.role_id
                        if cur_rid != prev_rid:
                            in_blk = False
                        role_allowed = (
                            (not cur_rid and is_primary_active)
                            or (bool(cur_rid) and cur_rid == active_role_id)
                        )
                        if not role_allowed:
                            in_blk = False
                            continue
                    is_ts_hdr = False
                    if line[0] == "[" or line[0] == "\ufeff":
                        tm_h = _note_ts_hdr_re.match(line)
                        if tm_h is not None:
                            last_ts_ln = f"[{tm_h.group(1)}]\n"
                            is_ts_hdr = True

                    if in_blk:
                        if is_ts_hdr:
                            in_blk = False
                        else:
                            out_chunks.append(line)
                            blk_depth += line.count("{") - line.count("}")
                            blk_chars += len(line)
                            if blk_depth <= 0 or blk_chars >= blk_max_chars or line.startswith("}"):
                                in_blk = False
                            continue

                    if not skill_group_only and not has_rel:
                        if (
                            "[EDU_MODEL]" in line
                            or "education." in line
                            or "note_data" in line
                            or any(mk in line for mk, _ in note_dirty_markers)
                        ):
                            has_rel = True

                    if skill_group_only:
                        if "note_data" in line:
                            has_rel = True
                            if last_ts_ln and not is_ts_hdr:
                                out_chunks.append(last_ts_ln)
                            out_chunks.append(line)
                            d = _open_blk_depth(line, line.find("note_data"))
                            if d > 0:
                                in_blk = True
                                blk_depth = d
                                blk_chars = len(line)
                        continue

                    # 1. 借用笔记块（保留完整块供 name / is_friend / eid / note_data 提取）
                    if "borrow_note_info" in line:
                        if last_ts_ln and not is_ts_hdr:
                            out_chunks.append(last_ts_ln)
                        out_chunks.append(line)
                        d = _open_blk_depth(line, line.find("borrow_note_info"))
                        if d > 0:
                            in_blk = True
                            blk_depth = d
                            blk_chars = len(line)
                        continue

                    # 2. 边界分隔行（保证 borrow_note_info 与 edu_note_list 严格定界不跨界吞卡）
                    if "burn_state =" in line or "edu_note_list =" in line:
                        out_chunks.append(line)
                        if "note_data" in line:
                            d = _open_blk_depth(line, line.find("note_data"))
                            if d > 0:
                                in_blk = True
                                blk_depth = d
                                blk_chars = len(line)
                        continue

                    # 3. 常规 note_data 块
                    if "note_data" in line:
                        if last_ts_ln and not is_ts_hdr:
                            out_chunks.append(last_ts_ln)
                        out_chunks.append(line)
                        d = _open_blk_depth(line, line.find("note_data"))
                        if d > 0:
                            in_blk = True
                            blk_depth = d
                            blk_chars = len(line)
                        continue

                    # 4. 选人记录与库存变动脏标
                    if "cs_edu_initactor_record" in line or any(mk in line for mk, _ in note_dirty_markers):
                        if last_ts_ln and not is_ts_hdr:
                            out_chunks.append(last_ts_ln)
                        out_chunks.append(line)
                        if "cs_edu_initactor_record" in line:
                            d = _open_blk_depth(line, line.find("cs_edu_initactor_record"))
                            if d > 0:
                                in_blk = True
                                blk_depth = d
                                blk_chars = len(line)
                        continue

            return has_rel, "".join(out_chunks), None

        if has_valid_logs:
            all_logs_desc = sorted(
                glob.glob(os.path.join(active_log_dir, "*.txt")),
                key=os.path.getmtime,
                reverse=True,
            )
            selected_logs: list[tuple[str, dict, float, str]] = []
            for lp in all_logs_desc:
                if max_new_logs > 0 and len(selected_logs) >= max_new_logs:
                    break
                log_name = os.path.basename(lp)
                try:
                    st = os.stat(lp)
                    log_sig = {"mtime": round(st.st_mtime, 6), "size": int(st.st_size)}
                except OSError:
                    continue
                prev_sig = None if force_rescan else scanned_logs.get(log_name)
                if prev_sig == log_sig:
                    continue
                skipped_sig = {**log_sig, "role": active_role_id} if filter_logs_by_role else None
                if filter_logs_by_role:
                    if not force_rescan and role_skipped_logs.get(log_name) == skipped_sig:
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
                prev_size = int(prev_sig.get("size") or 0) if (not force_rescan and isinstance(prev_sig, dict)) else 0
                # 单次打开逐行流式过滤：活跃大日志小幅追加且无笔记变动时在同句柄快检跳过，空日常日志不占 max_new_logs 配额
                try:
                    has_relevant, t, fast_delta_txt = _stream_extract_note_sync_text(
                        lp,
                        skill_group_only=False,
                        fast_delta_prev_size=prev_size,
                        cur_file_size=int(st.st_size),
                        active_role_id=active_role_id,
                        is_primary_active=is_primary_active,
                        filter_by_role=filter_logs_by_role,
                    )
                except Exception:
                    continue
                if fast_delta_txt is not None:
                    if "cs_edu_initactor_record" in fast_delta_txt:
                        for _m_init in re.finditer(
                            r"education\.cs_edu_initactor_record\s*\{initactor_cfg_id\s*=\s*(\d+)\}",
                            fast_delta_txt,
                        ):
                            _cid = int(_m_init.group(1))
                            if _cid in chars:
                                owned_set.add(_cid)
                    scanned_logs[log_name] = log_sig
                    if log_name in legacy_601_checked_logs:
                        legacy_601_checked_logs[log_name] = log_sig
                    continue
                if not has_relevant:
                    scanned_logs[log_name] = log_sig
                    continue
                selected_logs.append((log_name, log_sig, float(st.st_mtime), t))

            # 按时间升序处理所选有效日志，保证新日志自然覆盖旧日志的 last_seen
            for log_name, log_sig, log_mtime, t in reversed(selected_logs):
                scanned_logs[log_name] = log_sig

                # 重扫同一份进行中日志时，先移除该日志旧脏标并按标记最后出现行的真实 `[MM-DD HH:MM:SS]` 时间戳重写，防止文件追加漂移
                dirty_events = [ev for ev in dirty_events if str(ev.get("log") or "") != log_name]
                for mk, mlbl in note_dirty_markers:
                    last_idx = t.rfind(mk)
                    if last_idx != -1:
                        line_start = t.rfind("\n", 0, last_idx) + 1
                        line_end = t.find("\n", last_idx)
                        ev_line = t[line_start : (line_end if line_end != -1 else len(t))]
                        ev_ts = log_mtime
                        tm_m = re.match(r"^\ufeff?\[(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\]", ev_line)
                        if tm_m:
                            try:
                                mon, day, hh, mm, ss = (int(x) for x in tm_m.groups())
                                ref_tm = time.localtime(log_mtime)
                                yr = ref_tm.tm_year
                                cand = time.mktime((yr, mon, day, hh, mm, ss, 0, 0, -1))
                                if cand > log_mtime + 86400.0:
                                    cand = time.mktime((yr - 1, mon, day, hh, mm, ss, 0, 0, -1))
                                elif cand < log_mtime - 300 * 86400.0:
                                    cand = time.mktime((yr + 1, mon, day, hh, mm, ss, 0, 0, -1))
                                ev_ts = float(cand)
                            except Exception:
                                ev_ts = log_mtime
                        dirty_events.append({
                            "event": mk,
                            "label": mlbl,
                            "log": log_name,
                            "mtime": round(ev_ts, 3),
                        })

                # 玩家在开局选人界面点选过的角色必为已拥有角色
                for m in re.finditer(r"education\.cs_edu_initactor_record\s*\{initactor_cfg_id\s*=\s*(\d+)\}", t):
                    cid = int(m.group(1))
                    if cid in chars:
                        owned_set.add(cid)

                # 先提取 borrow_note_info 块中的助战借用笔记（严格限制在 edu_note_list 之前，防空借用跨界吞自备笔记）
                borrow_nids_in_log: set[str] = set()
                for pos in [m.start() for m in re.finditer(r"borrow_note_info\s*=\s*\{", t)]:
                    end_cands = [
                        p for p in (t.find("burn_state =", pos), t.find("edu_note_list =", pos)) if p != -1 and p > pos
                    ]
                    end_pos = min(end_cands) if end_cands else -1
                    if end_pos != -1 and end_pos - pos < 15000:
                        btxt = t[pos:end_pos]
                        nm = note_block_re.search(btxt)
                        if nm:
                            entries_raw, enum, aid, is_locked, mark_type, nid, nrank, nscore = nm.groups()
                            nid_int = int(nid)
                            if nid_int > 0:
                                nid_str = str(nid_int)
                                borrow_nids_in_log.add(nid_str)
                                name_m = re.search(r'name\s*=\s*"([^"]+)"', btxt)
                                friend_name = name_m.group(1) if name_m else "好友助战"
                                src_type_m = re.search(r"\bsource_type\s*=\s*(\d+)", btxt)
                                is_fr_m = re.search(r"\bis_friend\s*=\s*(true|false)\b", btxt)
                                eid_m = re.search(r"\beid\s*=\s*(\d+)", btxt)
                                src_type_val = int(src_type_m.group(1)) if src_type_m else None
                                is_friend_val = (is_fr_m.group(1) == "true") if is_fr_m else None
                                # 实机铁证：借用渠道真值以 source_type 为准（1=好友/推荐槽，2=协会槽）；
                                # 其中 source_type=1 且 is_friend=false 为好友栏末尾的随机路人助战（换局即刷新），
                                # 既不能误归为协会桶，也绝不能写入持久好友借用池（否则列表里永远找不到）；
                                # 同时保留 borrow_nids_in_log 防止下方自备笔记提取误认。
                                if src_type_val == 1 and is_friend_val is False:
                                    prev_bor = borrowed_notes.get(nid_str)
                                    if isinstance(prev_bor, dict) and not prev_bor.get("visual_seen_at"):
                                        prev_srcs = _normalize_borrow_sources(prev_bor.get("borrow_sources"))
                                        kept_srcs = [s for s in prev_srcs if s != "friend"]
                                        if kept_srcs:
                                            prev_bor["borrow_sources"] = kept_srcs
                                        else:
                                            borrowed_notes.pop(nid_str, None)
                                    continue
                                if src_type_val == 1:
                                    log_bucket = "friend"
                                elif src_type_val == 2:
                                    log_bucket = "guild"
                                elif is_friend_val is not None:
                                    log_bucket = "friend" if is_friend_val else "guild"
                                else:
                                    log_bucket = ""
                                log_ts = _extract_log_line_timestamp(t, pos, log_mtime)
                                parsed = _parse_entries(entries_raw, entries_catalog)
                                aid_int = int(aid)
                                cand_bor = {
                                    "note_id": nid_int,
                                    "actor_id": aid_int,
                                    "actor_name": chars.get(aid_int, {}).get("short_name", str(aid_int)),
                                    "rank": int(nrank),
                                    "score": int(nscore),
                                    "entry_num": int(enum),
                                    "friend": friend_name,
                                    "last_seen": log_name,
                                    "log_seen_at": log_ts,
                                    "precision_layer": "log_gt",
                                    **parsed,
                                }
                                if eid_m:
                                    cand_bor["friend_eid"] = int(eid_m.group(1))
                                if log_bucket:
                                    cand_bor["borrow_sources"] = [log_bucket]

                                # 存在性水印判定：若早于对应桶最新完整视觉盘点且未命中任何活跃借用卡，绝不复活过时借卡
                                prev_bor = borrowed_notes.get(nid_str)
                                prev_srcs = _normalize_borrow_sources(prev_bor.get("borrow_sources")) if isinstance(prev_bor, dict) else []
                                soft_rec = soft_archived_borrowed.get(nid_str)
                                if log_bucket == "friend":
                                    eff_sweep_ts = friend_sweep_ts
                                elif log_bucket == "guild":
                                    eff_sweep_ts = guild_sweep_ts
                                elif prev_srcs:
                                    sweeps = [float((bucket_sweeps.get(s) or {}).get("mtime") or 0.0) for s in prev_srcs]
                                    eff_sweep_ts = min((x for x in sweeps if x > 0.0), default=0.0)
                                elif isinstance(soft_rec, dict):
                                    # 缺 source_type 的旧日志遇到已被某桶权威核销软归档的卡：
                                    # 以软归档时间与相关桶最新扫描水印中的较大值为界，严防换协会后借旧日志复活！
                                    soft_ts_cands = [float(soft_rec.get("archived_at") or 0.0)]
                                    soft_note = soft_rec.get("note") if isinstance(soft_rec.get("note"), dict) else {}
                                    soft_srcs = _normalize_borrow_sources(soft_note.get("borrow_sources"))
                                    reason_str = str(soft_rec.get("reason") or "")
                                    if ":" in reason_str:
                                        r_bkt = reason_str.split(":", 1)[1].strip()
                                        if r_bkt in ("friend", "guild") and r_bkt not in soft_srcs:
                                            soft_srcs.append(r_bkt)
                                    for s in soft_srcs:
                                        soft_ts_cands.append(float((bucket_sweeps.get(s) or {}).get("mtime") or 0.0))
                                    eff_sweep_ts = max(soft_ts_cands, default=0.0)
                                elif friend_sweep_ts > 0.0 and guild_sweep_ts > 0.0:
                                    eff_sweep_ts = min(friend_sweep_ts, guild_sweep_ts)
                                else:
                                    eff_sweep_ts = friend_sweep_ts

                                if eff_sweep_ts > 0.0 and log_ts <= eff_sweep_ts:
                                    matched_active_bor = _find_active_borrow_match(nid_str, cand_bor)
                                    if matched_active_bor is None:
                                        continue
                                    # 若该笔记仅在另一桶仍活跃，而当前 log_bucket 已被更新的权威核销证伪/换协会剥离，
                                    # 绝不将早于水印的过期渠道标签（如旧协会 guild）重新并回活跃卡！
                                    if log_bucket:
                                        matched_srcs = _normalize_borrow_sources(matched_active_bor.get("borrow_sources"))
                                        if matched_srcs and log_bucket not in matched_srcs:
                                            cand_bor.pop("borrow_sources", None)
                                else:
                                    soft_archived_borrowed.pop(nid_str, None)

                                # 无损保留既有视觉元数据（borrow_sources / visual_seen_at / position_sticker / nickname_fingerprint）
                                if isinstance(prev_bor, dict):
                                    merged_srcs = _normalize_borrow_sources(
                                        [*(prev_bor.get("borrow_sources") or []), *(cand_bor.get("borrow_sources") or [])]
                                    )
                                    if merged_srcs:
                                        cand_bor["borrow_sources"] = merged_srcs
                                    if prev_bor.get("visual_seen_at"):
                                        cand_bor["visual_seen_at"] = prev_bor["visual_seen_at"]
                                    if prev_bor.get("position_sticker"):
                                        cand_bor["position_sticker"] = prev_bor["position_sticker"]
                                    if prev_bor.get("nickname_fingerprint"):
                                        cand_bor["nickname_fingerprint"] = prev_bor["nickname_fingerprint"]
                                    if "borrowed_today" in prev_bor:
                                        cand_bor["borrowed_today"] = prev_bor["borrowed_today"]
                                    if float(prev_bor.get("log_seen_at") or 0.0) > log_ts:
                                        cand_bor["log_seen_at"] = prev_bor["log_seen_at"]
                                borrowed_notes[nid_str] = cand_bor

                # 再提取所有 note_data 块，排除借用笔记后即为玩家自备笔记
                for m in note_block_re.finditer(t):
                    entries_raw, enum, aid, is_locked, mark_type, nid, nrank, nscore = m.groups()
                    nid_int = int(nid)
                    nid_str = str(nid_int)
                    if nid_int <= 0 or nid_str in borrow_nids_in_log or nid_str in borrowed_notes or nid_str in soft_archived_borrowed:
                        continue
                    parsed = _parse_entries(entries_raw, entries_catalog)
                    aid_int = int(aid)
                    if aid_int in chars:
                        owned_set.add(aid_int)
                    log_ts = _extract_log_line_timestamp(t, m.start(), log_mtime)
                    cand_own = {
                        "note_id": nid_int,
                        "actor_id": aid_int,
                        "actor_name": chars.get(aid_int, {}).get("short_name", str(aid_int)),
                        "rank": int(nrank),
                        "score": int(nscore),
                        "entry_num": int(enum),
                        "is_locked": is_locked == "true",
                        "last_seen": log_name,
                        "log_seen_at": log_ts,
                        "precision_layer": "log_gt",
                        **parsed,
                    }
                    # 存在性水印判定：若早于自备桶最新完整视觉盘点且未命中任何活跃自备卡，说明已被分解/合成/修订，绝不复活
                    if own_sweep_ts > 0.0 and log_ts <= own_sweep_ts:
                        if not _has_active_own_match(nid_str, cand_own):
                            continue
                    else:
                        soft_archived_own.pop(nid_str, None)

                    prev_own = own_notes.get(nid_str)
                    if isinstance(prev_own, dict):
                        if prev_own.get("visual_seen_at"):
                            cand_own["visual_seen_at"] = prev_own["visual_seen_at"]
                        if prev_own.get("position_sticker"):
                            cand_own["position_sticker"] = prev_own["position_sticker"]
                        if float(prev_own.get("log_seen_at") or 0.0) > log_ts:
                            cand_own["log_seen_at"] = prev_own["log_seen_at"]
                    own_notes[nid_str] = cand_own

        # 先剔除已归档/已合成的旧日志笔记，避免已归档远古记录干扰视觉缓存匹配与 gt_friends 判定
        for nid_str in list(own_notes.keys()):
            if nid_str in borrowed_notes or nid_str in archived_ids:
                del own_notes[nid_str]
        for nid_str in list(borrowed_notes.keys()):
            if nid_str in archived_ids:
                del borrowed_notes[nid_str]

        # 原地升格（Promotion）：当日志捕获真实 note_id 且物理指纹命中 P1-B 临时视觉键 v_own_* / v_borrow_* 时，
        # 无损合并保留来源/视觉元数据并删除临时 v_ 键，永不克隆分身
        promote_visual_notes_in_pool(own_notes, borrowed_notes, nickname_bindings=nickname_bindings)

        # 叠加通过游戏画面视觉扫描 (note_visual_cache.json) 捕获的自备与好友借用笔记，
        # 仅在尚未启用权威视觉盘点水印时兼容旧版视觉缓存（已按账号隔离至与 note_pool.json 同目录）
        if own_sweep_ts <= 0.0 and friend_sweep_ts <= 0.0 and guild_sweep_ts <= 0.0:
            _apply_visual_cache_to_pool(
                own_notes,
                borrowed_notes,
                chars,
                archived_ids=archived_ids,
                visual_cache_file=vcache_file,
            )

        # 二次兜底：确保借用笔记不混入自备笔记，且剔除任何已归档 ID
        for nid_str in list(own_notes.keys()):
            if nid_str in borrowed_notes or nid_str in archived_ids:
                del own_notes[nid_str]
        for nid_str in list(borrowed_notes.keys()):
            if nid_str in archived_ids:
                del borrowed_notes[nid_str]

        # 轻量无损回填：历史已扫日志中的 log_gt 笔记若含旧版 #601（仅存占位名 "技能" 缺 skill_id），
        # 按笔记引用的 last_seen 日志或最新 20 份日志补齐真实 skill_id/skill_name，绝不改动任何视觉水印与归档状态
        if has_valid_logs:
            legacy_nids: dict[str, dict] = {}
            for bucket_dict in (own_notes, borrowed_notes):
                for nid_str, nb in bucket_dict.items():
                    if not isinstance(nb, dict) or str(nid_str).startswith("v_"):
                        continue
                    if nb.get("skill_entries"):
                        continue
                    has_legacy_601 = any(
                        isinstance(e, dict)
                        and (int(e.get("entry_id") or 0) == 601 or int(e.get("type") or 0) == 6)
                        and not int(e.get("skill_id") or 0)
                        for e in (nb.get("special_entries") or [])
                    )
                    if has_legacy_601:
                        legacy_nids[nid_str] = nb
            if legacy_nids:
                cand_log_paths: list[str] = []
                seen_lp: set[str] = set()
                for nb in legacy_nids.values():
                    ls_name = str(nb.get("last_seen") or "").strip()
                    if ls_name.endswith(".txt"):
                        p_ls = os.path.join(active_log_dir, ls_name)
                        if os.path.isfile(p_ls) and p_ls not in seen_lp:
                            seen_lp.add(p_ls)
                            cand_log_paths.append(p_ls)
                for p_recent in sorted(
                    glob.glob(os.path.join(active_log_dir, "*.txt")),
                    key=os.path.getmtime,
                    reverse=True,
                )[:20]:
                    if p_recent not in seen_lp:
                        seen_lp.add(p_recent)
                        cand_log_paths.append(p_recent)
                remaining_legacy = set(legacy_nids.keys())
                for lp in cand_log_paths:
                    if not remaining_legacy:
                        break
                    bf_log_name = os.path.basename(lp)
                    try:
                        bf_st = os.stat(lp)
                        bf_sig = {"mtime": round(bf_st.st_mtime, 6), "size": int(bf_st.st_size)}
                    except OSError:
                        continue
                    if not force_rescan and legacy_601_checked_logs.get(bf_log_name) == bf_sig:
                        continue
                    bf_skipped_sig = {**bf_sig, "role": active_role_id} if filter_logs_by_role else None
                    if filter_logs_by_role:
                        if not force_rescan and role_skipped_logs.get(bf_log_name) == bf_skipped_sig:
                            continue
                        bf_ident = extract_role_identity_from_log_file(lp, max_lines=6000)
                        bf_rid = str(bf_ident.get("role_id") or "").strip()
                        bf_head_matches = (
                            (bool(bf_rid) and bf_rid == active_role_id)
                            or (not bf_rid and is_primary_active)
                        )
                        if not bf_head_matches:
                            bf_all_roles = extract_all_role_identities_from_log_file(lp)
                            if not active_role_id or active_role_id not in bf_all_roles:
                                role_skipped_logs[bf_log_name] = bf_skipped_sig
                                continue
                        role_skipped_logs.pop(bf_log_name, None)
                    try:
                        _, t_bf, _ = _stream_extract_note_sync_text(
                            lp,
                            skill_group_only=True,
                            active_role_id=active_role_id,
                            is_primary_active=is_primary_active,
                            filter_by_role=filter_logs_by_role,
                        )
                    except Exception:
                        continue
                    legacy_601_checked_logs[bf_log_name] = bf_sig
                    if "skill_group" not in t_bf:
                        continue
                    for m_bf in note_block_re.finditer(t_bf):
                        nid_bf = str(int(m_bf.group(6)))
                        if nid_bf not in remaining_legacy:
                            continue
                        parsed_bf = _parse_entries(m_bf.group(1), entries_catalog)
                        if parsed_bf.get("skill_entries"):
                            nb_ref = legacy_nids[nid_bf]
                            nb_ref["special_entries"] = parsed_bf["special_entries"]
                            nb_ref["skill_entries"] = parsed_bf["skill_entries"]
                            remaining_legacy.discard(nid_bf)
                # 仅保留最近 80 条回填检查签名，避免字典随月份无限增长
                if len(legacy_601_checked_logs) > 80:
                    _keep_bf = sorted(
                        legacy_601_checked_logs.items(),
                        key=lambda kv: float((kv[1] or {}).get("mtime") or 0.0),
                        reverse=True,
                    )[:80]
                    legacy_601_checked_logs = dict(_keep_bf)

        # 同一好友若有更新的助战笔记（严格按真实观测时间谁新听谁，彻底杜绝旧日志反杀新视觉），自动淘汰该好友的旧助战记录
        by_friend = {}
        for nid_str, nb in borrowed_notes.items():
            fr = str(nb.get("friend") or "").strip()
            if not fr or fr == "好友助战":
                continue
            by_friend.setdefault(fr, []).append((_note_freshness_key(nid_str, nb), nid_str))
        for fr, items in by_friend.items():
            if len(items) > 1:
                items.sort()
                for _, old_nid in items[:-1]:
                    borrowed_notes.pop(old_nid, None)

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

        result = {
            "owned_actors": sorted(owned_set),
            "own_notes": own_notes,
            "borrowed_notes": borrowed_notes,
            "min_kept_rank": min_kept_rank,
            "archived_ids": sorted(archived_ids),
            "scanned_logs": scanned_logs,
            "dirty_events": dirty_sorted,
            "last_authoritative_sweep_mtime": float(cached.get("last_authoritative_sweep_mtime") or 0.0),
            "settlement_auto_captured_mtime": float(cached.get("settlement_auto_captured_mtime") or 0.0),
            "bucket_sweeps": bucket_sweeps,
            "nickname_bindings": nickname_bindings,
            "soft_archived_own": soft_archived_own,
            "soft_archived_borrowed": soft_archived_borrowed,
        }
        if legacy_601_checked_logs or had_legacy_checked_key:
            result["legacy_601_checked_logs"] = legacy_601_checked_logs
        if role_skipped_logs or had_role_skipped_key:
            result["role_skipped_logs"] = role_skipped_logs
        result["freshness"] = compute_note_freshness(result)
        should_write = bool(force_rescan or not has_existing_cache or prev_serialized is None)
        if not should_write:
            try:
                should_write = json.dumps(result, sort_keys=True, ensure_ascii=False) != prev_serialized
            except Exception:
                should_write = True
        if should_write:
            try:
                _atomic_write_json(pool_file, result)
            except Exception:
                pass
        return result


def _load_visual_cache(visual_cache_file: Optional[str] = None) -> dict:
    vcache_file = visual_cache_file or get_note_visual_cache_file()
    if os.path.exists(vcache_file):
        try:
            with storage_io.path_lock(vcache_file):
                with open(vcache_file, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {"own_notes": {}, "borrowed_notes": {}, "archived_own_keys": [], "updated_at": ""}


def _save_visual_cache(cache: dict, visual_cache_file: Optional[str] = None) -> None:
    try:
        vcache_file = visual_cache_file or get_note_visual_cache_file(ensure_parent=True)
        storage_io.atomic_write_json(vcache_file, cache, indent=2, ensure_ascii=False)
    except Exception:
        pass


def _merge_note_details(existing: dict, incoming: dict) -> dict:
    """
    将视觉扫描到的词条/契合详情合并到已有笔记记录中（保留更丰富的字段）。
    ⚠️ 铁律：若 existing 为日志真值记录（非 v_ 开头的数字 note_id），绝不允许视觉扫描覆盖其 actor_id / actor_name / score / rank！
    """
    merged = dict(existing)
    is_ground_truth = bool(merged.get("note_id")) and not str(merged.get("note_id")).startswith("v_")
    has_actor = bool(merged.get("actor_id"))
    mutable_keys = ("friend", "last_seen") if (is_ground_truth or has_actor) else ("rank", "score", "actor_id", "actor_name", "friend", "last_seen")
    for k in mutable_keys:
        if incoming.get(k):
            merged[k] = incoming[k]
    if incoming.get("harmony_targets") or incoming.get("harmony_entries"):
        ht, he, max_h, max_b = merge_harmony_maps(merged, incoming)
        merged["harmony_targets"] = ht
        if he:
            merged["harmony_entries"] = he
        merged["harmony_star"] = max_h if ht else int(merged.get("harmony_star", 0))
        merged["harmony_bonus"] = max_b if ht else int(merged.get("harmony_bonus", 0))
    for dict_key in ("stat_bonuses", "cap_bonuses"):
        if incoming.get(dict_key):
            d = dict(merged.get(dict_key) or {})
            for sk, sv in incoming[dict_key].items():
                if int(sv) > 0:
                    d[str(sk)] = max(int(d.get(str(sk), 0)), int(sv))
            merged[dict_key] = d
    if incoming.get("skill_entries"):
        existing_skills = {s["name"]: s for s in merged.get("skill_entries", [])}
        for s in incoming["skill_entries"]:
            existing_skills[s["name"]] = s
        merged["skill_entries"] = list(existing_skills.values())
    if incoming.get("top_entries_str") and (not merged.get("top_entries_str") or "视觉" in str(merged.get("top_entries_str"))):
        merged["top_entries_str"] = incoming["top_entries_str"]
    return merged


def _note_stat_fingerprint(n: dict) -> tuple:
    """生成笔记的『评分 + 基础属性加点 + 属性上限加点』唯一数值指纹，用于跨帧拦截同一张卡被认错头像产生的克隆分身。"""
    sc = int(n.get("score") or 0)
    sb = tuple(sorted((int(k), int(v)) for k, v in (n.get("stat_bonuses") or {}).items() if int(v) > 0))
    cb = tuple(sorted((int(k), int(v)) for k, v in (n.get("cap_bonuses") or {}).items() if int(v) > 0))
    return (sc, sb, cb)


def _apply_visual_cache_to_pool(
    own_notes: dict,
    borrowed_notes: dict,
    chars: dict,
    archived_ids: Optional[set[str]] = None,
    visual_cache_file: Optional[str] = None,
) -> None:
    vcache = _load_visual_cache(visual_cache_file=visual_cache_file)
    arch_ids = set(str(x) for x in (archived_ids or set()))
    arch_keys = set(vcache.get("archived_own_keys") or [])
    if arch_keys:
        for nid_str, n in list(own_notes.items()):
            key = f"{n.get('actor_id')}:{n.get('score')}"
            if key in arch_keys or nid_str in arch_keys:
                own_notes.pop(nid_str, None)

    for vkey, vn_raw in (vcache.get("own_notes") or {}).items():
        vn = dict(vn_raw)
        aid = int(vn.get("actor_id", 0))
        score = int(vn.get("score", 0))
        # 自动过滤 <250 分的低阶蓝/绿/紫过渡笔记
        if not aid or score < 250:
            continue
        cand_nid = str(vn.get("note_id") or f"v_own_{aid}_{score}")
        if cand_nid in arch_ids or str(vkey) in arch_ids or f"{aid}:{score}" in arch_keys:
            continue
        # 强制按分数段校准品阶，防止旧缓存中紫卡被误标为 7 阶彩
        vn["rank"] = 7 if score >= 510 else (6 if score >= 340 else 5)
        fp_in = _note_stat_fingerprint(vn)
        matched_nid = None
        # 1) 优先匹配相同角色 + 相近分数
        for nid_str, n in own_notes.items():
            if int(n.get("actor_id", 0)) == aid and abs(int(n.get("score", 0)) - score) <= 1:
                matched_nid = nid_str
                break
        # 2) 若池中已有完全同分+同属性数值指纹的笔记（或唯一同分日志真值），必为同一张物理卡片，直接合并绝不克隆！
        if not matched_nid:
            for nid_str, n in own_notes.items():
                if _note_stat_fingerprint(n) == fp_in and (fp_in[1] or fp_in[2]):
                    matched_nid = nid_str
                    break
        if not matched_nid:
            same_score_gt = [
                nid_str for nid_str, n in own_notes.items()
                if not str(nid_str).startswith("v_") and abs(int(n.get("score", 0)) - score) <= 1
            ]
            if len(same_score_gt) == 1:
                matched_nid = same_score_gt[0]
        if matched_nid:
            own_notes[matched_nid] = _merge_note_details(own_notes[matched_nid], vn)
        else:
            vn["note_id"] = cand_nid
            own_notes[cand_nid] = vn

    for vkey, vn_raw in (vcache.get("borrowed_notes") or {}).items():
        vn = dict(vn_raw)
        aid = int(vn.get("actor_id", 0))
        score = int(vn.get("score", 0))
        friend = str(vn.get("friend") or "").strip()
        if not aid or score < 250 or not friend or friend in ("好友助战", "好友", "助战", "协会", "COACH"):
            continue
        cand_nid = str(vn.get("note_id") or f"v_borrow_{friend}_{aid}_{score}")
        if cand_nid in arch_ids or str(vkey) in arch_ids:
            continue
        vn["rank"] = 7 if score >= 510 else (6 if score >= 340 else 5)
        matched_nid = None
        if friend and friend != "好友助战":
            for nid_str, nb in list(borrowed_notes.items()):
                if nb.get("friend") == friend and abs(int(nb.get("score", 0)) - score) <= 1:
                    matched_nid = nid_str
                    break
            # 禁止因同好友名无条件 pop 删除已由日志实锤的真值笔记；仅在双方均为 source=="ocr" 且显式确认覆盖时更新移除旧 OCR 项
            if not matched_nid and vn.get("source") == "ocr" and bool(vn.get("confirm_override")):
                for nid_str, nb in list(borrowed_notes.items()):
                    if nb.get("friend") == friend and nb.get("source") == "ocr":
                        borrowed_notes.pop(nid_str, None)
        if not matched_nid:
            for nid_str, nb in borrowed_notes.items():
                if int(nb.get("actor_id", 0)) == aid and abs(int(nb.get("score", 0)) - score) <= 1 and nb.get("friend") == friend:
                    matched_nid = nid_str
                    break
        if matched_nid:
            borrowed_notes[matched_nid] = _merge_note_details(borrowed_notes[matched_nid], vn)
        else:
            vn["note_id"] = cand_nid
            borrowed_notes[cand_nid] = vn


# ── P1-B 三层真值视觉融合、原地升格 (Promotion) 与三桶新鲜度查询 ──

VISUAL_SCAN_SOURCES = frozenset({"visual_front", "visual_detail", "visual_scan"})
PRECISION_LAYER_RANK: dict[str, int] = {
    "visual_front": 1,
    "visual_detail": 2,
    "manual": 2,
    "log_gt": 3,
}
_NICK_FP_PATTERN = re.compile(r"^v_nick_[0-9a-f]{8,32}$")


def _is_p1b_visual_note(note: object) -> bool:
    return isinstance(note, dict) and str(note.get("source") or "") in VISUAL_SCAN_SOURCES


def _is_nickname_fp(name: str) -> bool:
    return bool(_NICK_FP_PATTERN.match(str(name or "").strip()))


def compute_note_physical_fingerprint(note: dict) -> tuple:
    """
    计算笔记的标准物理指纹：(actor_id, score, sorted(stat_bonuses), sorted(cap_bonuses))。
    用于 P1-B 视觉临时笔记与 Layer 1 日志真值笔记之间的精确原地升格（Promotion）与防分身去重。
    """
    aid = int(note.get("actor_id") or 0)
    score = int(note.get("score") or 0)
    sb = tuple(
        sorted(
            (int(k), int(v))
            for k, v in (note.get("stat_bonuses") or {}).items()
            if str(k).isdigit() and int(v) > 0
        )
    )
    cb = tuple(
        sorted(
            (int(k), int(v))
            for k, v in (note.get("cap_bonuses") or {}).items()
            if str(k).isdigit() and int(v) > 0
        )
    )
    return (aid, score, sb, cb)


def make_visual_note_id(bucket: str, note: dict) -> str:
    """为视觉扫入的新笔记生成稳定物理指纹临时键（v_own_<fp> 或 v_borrow_<fp>）。"""
    aid, score, sb, cb = compute_note_physical_fingerprint(note)
    prefix = "v_own_" if bucket == "own" else "v_borrow_"
    friend_part = "" if bucket == "own" else str(note.get("friend") or note.get("nickname_fingerprint") or "").strip()
    raw = f"{prefix}|{friend_part}|{aid}|{score}|{sb}|{cb}"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]
    return f"{prefix}{digest}"


def get_note_precision_layer(nid_str: str, note: dict) -> str:
    """判定单条笔记所处的字段精度层级：log_gt > visual_detail/manual > visual_front。"""
    nid = str(nid_str or note.get("note_id") or "").strip()
    ls = str(note.get("last_seen") or "").strip()
    src = str(note.get("source") or "").strip()
    if ls == "manual_confirmed":
        return "manual"
    if nid and not nid.startswith("v_") and src not in VISUAL_SCAN_SOURCES and src != "ocr":
        return "log_gt"
    pl = str(note.get("precision_layer") or "").strip()
    if pl in PRECISION_LAYER_RANK:
        return pl
    if src == "visual_detail" or note.get("detail_level") == "detail":
        return "visual_detail"
    return "visual_front"


def _normalize_borrow_sources(val, *, fallback_bucket: Optional[str] = None) -> list[str]:
    out: list[str] = []
    if isinstance(val, (list, tuple, set)):
        for item in val:
            s = str(item or "").strip().lower()
            if s in ("friend", "guild") and s not in out:
                out.append(s)
    elif isinstance(val, str) and val.strip().lower() in ("friend", "guild"):
        out.append(val.strip().lower())
    if fallback_bucket in ("friend", "guild") and fallback_bucket not in out:
        out.append(fallback_bucket)
    return sorted(out)


normalize_borrow_sources = _normalize_borrow_sources


def _merge_note_three_layer(
    existing_nid: str,
    existing: dict,
    incoming: dict,
    *,
    incoming_layer: str = "visual_front",
    bucket: str = "own",
    now_ts: float = 0.0,
) -> dict:
    """
    按「三层真值融合 · 字段精度铁律」合并单条笔记：
    - Layer 1 (`log_gt`) > Layer 2 详情弹窗 (`visual_detail`) > Layer 2 列表正面 (`visual_front`)；
    - 视觉扫描永不降级覆盖日志真值的 note_id / actor_id / score / rank / 背面专属契合 / 属性上限 / 技能词条；
    - Layer 2 列表正面扫到已有 Layer 2 详情弹窗记录时，亦绝不清空已有背面词条；
    - 正交的在库元数据（borrow_sources 并集、visual_seen_at、borrowed_today、清零 missed_sweep_days）照常刷新。
    """
    merged = dict(existing)
    ex_layer = get_note_precision_layer(existing_nid, merged)
    ex_rank = PRECISION_LAYER_RANK.get(ex_layer, 1)
    in_rank = PRECISION_LAYER_RANK.get(incoming_layer, 1)

    # 1. 正交存在性与借用元数据始终无损刷新
    if now_ts > 0:
        merged["visual_seen_at"] = round(now_ts, 3)
    if incoming.get("position_sticker") and not merged.get("position_sticker"):
        merged["position_sticker"] = incoming["position_sticker"]
    if incoming.get("nickname_fingerprint") and not merged.get("nickname_fingerprint"):
        merged["nickname_fingerprint"] = incoming["nickname_fingerprint"]
    if bucket in ("friend", "guild"):
        merged["borrow_sources"] = _normalize_borrow_sources(
            [*(merged.get("borrow_sources") or []), *(incoming.get("borrow_sources") or [])],
            fallback_bucket=bucket,
        )
        if "borrowed_today" in incoming:
            merged["borrowed_today"] = bool(incoming.get("borrowed_today"))
        # 一旦本桶重新可见（含灰卡），立即清零该桶的跨日未见计数
        mbb = dict(merged.get("missed_sweep_days_by_bucket") or {})
        if bucket in mbb:
            mbb.pop(bucket, None)
        merged["missed_sweep_days_by_bucket"] = mbb
        flat_missed = sorted({d for ds in mbb.values() for d in (ds or [])})
        merged["missed_sweep_days"] = flat_missed
        # 若已有昵称是临时指纹，且新扫入识别出了真实好友名，自动升级真名
        cur_fr = str(merged.get("friend") or "").strip()
        inc_fr = str(incoming.get("friend") or "").strip()
        if inc_fr and (not cur_fr or _is_nickname_fp(cur_fr)) and not _is_nickname_fp(inc_fr):
            merged["friend"] = inc_fr

    # 2. Layer 1 日志真值绝对受保护：任何视觉层都不得修改核心字段与背面词条
    if ex_layer == "log_gt":
        merged["precision_layer"] = "log_gt"
        return merged

    # 3. 同级或更高级视觉层才允许丰富字段（低级 visual_front 绝不覆盖 visual_detail 的背面词条）
    if in_rank >= ex_rank:
        if incoming_layer == "visual_detail":
            merged["precision_layer"] = "visual_detail"
            if merged.get("source") in ("visual_front", "visual_scan", ""):
                merged["source"] = "visual_detail"

        if incoming.get("harmony_targets") or incoming.get("harmony_entries"):
            ht, he, max_h, max_b = merge_harmony_maps(merged, incoming)
            merged["harmony_targets"] = ht
            if he:
                merged["harmony_entries"] = he
            merged["harmony_star"] = max_h
            merged["harmony_bonus"] = max_b

        for dkey in ("stat_bonuses", "cap_bonuses"):
            if incoming.get(dkey):
                d = dict(merged.get(dkey) or {})
                for sk, sv in incoming[dkey].items():
                    if int(sv) > 0:
                        d[str(sk)] = max(int(d.get(str(sk), 0)), int(sv))
                merged[dkey] = d

        if incoming.get("special_entries"):
            by_sp = {
                str(x.get("name")): dict(x)
                for x in (merged.get("special_entries") or [])
                if isinstance(x, dict) and x.get("name")
            }
            for sp in incoming["special_entries"]:
                if not isinstance(sp, dict) or not sp.get("name"):
                    continue
                nm = str(sp["name"])
                prev_sp = by_sp.get(nm)
                sp_clean = dict(sp)
                if prev_sp is not None and sp_clean.get("star_verified") is False:
                    prev_star = int(prev_sp.get("star") or 0)
                    inc_star = int(sp_clean.get("star") or 0)
                    if prev_star > inc_star:
                        sp_clean["star"] = prev_star
                        sp_clean.pop("star_verified", None)
                by_sp[nm] = sp_clean
            merged["special_entries"] = list(by_sp.values())

        if incoming.get("skill_entries"):
            by_sk = {
                str(x.get("name")): dict(x)
                for x in (merged.get("skill_entries") or [])
                if isinstance(x, dict) and x.get("name")
            }
            for sk in incoming["skill_entries"]:
                if not isinstance(sk, dict) or not sk.get("name"):
                    continue
                nm = str(sk["name"])
                prev_sk = by_sk.get(nm)
                sk_clean = dict(sk)
                if prev_sk is not None and sk_clean.get("star_verified") is False:
                    prev_star = int(prev_sk.get("star") or 0)
                    inc_star = int(sk_clean.get("star") or 0)
                    if prev_star > inc_star:
                        sk_clean["star"] = prev_star
                        sk_clean.pop("star_verified", None)
                by_sk[nm] = sk_clean
            merged["skill_entries"] = list(by_sk.values())

        if incoming.get("last_seen"):
            merged["last_seen"] = incoming["last_seen"]
        if int(incoming.get("rank") or 0) > 0:
            merged["rank"] = int(incoming["rank"])
        if int(incoming.get("entry_num") or 0) > int(merged.get("entry_num") or 0):
            merged["entry_num"] = int(incoming["entry_num"])

    return merged


def _same_borrow_card_stats_despite_avatar_mismatch(gt_note: dict, vis_note: dict) -> bool:
    """
    同好友借用卡跨头像误识强匹配校验：
    仅当双方 `score` 精确相等 (>0) 且正面主属性 `stat_bonuses` 与上限属性 `cap_bonuses` 均非空并完全精确一致时返回 True。
    用于在纯正面视觉扫卡误识头像（如 1007 闪堂误识为 1011 羽田）时，保护已有高精度真值卡不被当成“换卡”踢出，
    并在日志真值捕获后将临时视觉卡原地升格纠偏为真实 actor_id。
    """
    _, g_sc, g_sb, g_cb = compute_note_physical_fingerprint(gt_note)
    _, v_sc, v_sb, v_cb = compute_note_physical_fingerprint(vis_note)
    if g_sc <= 0 or g_sc != v_sc:
        return False
    if not g_sb or not g_cb or not v_sb or not v_cb:
        return False
    return g_sb == v_sb and g_cb == v_cb


def _fingerprints_compatible_for_promotion(gt_note: dict, vis_note: dict) -> bool:
    """判断一条视觉临时笔记与一条日志真值笔记是否命中同一张物理卡片（支持全指纹精确命中与正面子集兼容）。"""
    g_aid, g_sc, g_sb, g_cb = compute_note_physical_fingerprint(gt_note)
    v_aid, v_sc, v_sb, v_cb = compute_note_physical_fingerprint(vis_note)
    if g_aid <= 0 or g_aid != v_aid or g_sc != v_sc:
        return False
    # 1. 完整物理指纹完全一致
    if (g_sb, g_cb) == (v_sb, v_cb):
        return True
    # 2. 视觉正面扫描尚未读取具体数值（空字典）或仅读到部分词条子集且数值无冲突
    g_sb_map = dict(g_sb)
    g_cb_map = dict(g_cb)
    for k, v in v_sb:
        if k not in g_sb_map or g_sb_map[k] != v:
            return False
    for k, v in v_cb:
        if k not in g_cb_map or g_cb_map[k] != v:
            return False
    return True


def promote_visual_notes_in_pool(
    own_notes: dict,
    borrowed_notes: dict,
    nickname_bindings: Optional[dict] = None,
) -> dict:
    """
    原地升格（Promotion）：
    当 `sync_note_and_actor_pool()` / `sync_note_pool()` 从日志捕获真实 `note_id` 时，
    将其与池内已有视觉临时键 `v_own_<fp>` / `v_borrow_<fp>` 按物理指纹比对：
    命中即把视觉元数据无损合并至真实 `note_id` 并删除临时 `v_` 键，永不产生克隆分身；
    若借用笔记原为 `v_nick_<hash>` 临时昵称指纹，同时自动建立 `nickname_bindings[fp] = real_friend`。
    """
    promoted_own: list[tuple[str, str]] = []
    promoted_borrow: list[tuple[str, str]] = []

    # 1. 自有笔记原地升格
    gt_own_keys = [k for k in own_notes.keys() if not str(k).startswith("v_")]
    vis_own_keys = [k for k in list(own_notes.keys()) if str(k).startswith("v_")]
    for vk in vis_own_keys:
        vnote = own_notes.get(vk)
        if not isinstance(vnote, dict):
            continue
        matched_gk = None
        # 优先完整物理指纹精确匹配
        v_fp = compute_note_physical_fingerprint(vnote)
        for gk in gt_own_keys:
            if compute_note_physical_fingerprint(own_notes[gk]) == v_fp:
                matched_gk = gk
                break
        if matched_gk is None:
            cands = [gk for gk in gt_own_keys if _fingerprints_compatible_for_promotion(own_notes[gk], vnote)]
            if len(cands) == 1:
                matched_gk = cands[0]
        if matched_gk is not None:
            gt_obj = own_notes[matched_gk]
            if vnote.get("visual_seen_at") and not gt_obj.get("visual_seen_at"):
                gt_obj["visual_seen_at"] = vnote["visual_seen_at"]
            if vnote.get("position_sticker") and not gt_obj.get("position_sticker"):
                gt_obj["position_sticker"] = vnote["position_sticker"]
            gt_obj["precision_layer"] = "log_gt"
            own_notes.pop(vk, None)
            promoted_own.append((vk, matched_gk))

    # 2. 借用笔记原地升格（兼顾好友真名匹配与 v_nick_<hash> 指纹自动回填）
    gt_bor_keys = [k for k in borrowed_notes.keys() if not str(k).startswith("v_")]
    vis_bor_keys = [k for k in list(borrowed_notes.keys()) if str(k).startswith("v_")]
    for vk in vis_bor_keys:
        vnote = borrowed_notes.get(vk)
        if not isinstance(vnote, dict):
            continue
        v_fr = str(vnote.get("friend") or "").strip()
        v_fp_nick = str(vnote.get("nickname_fingerprint") or (v_fr if _is_nickname_fp(v_fr) else "")).strip()
        matched_gk = None
        for gk in gt_bor_keys:
            gnote = borrowed_notes[gk]
            if not _fingerprints_compatible_for_promotion(gnote, vnote):
                continue
            g_fr = str(gnote.get("friend") or "").strip()
            bound_fr = (nickname_bindings or {}).get(v_fp_nick, "") if v_fp_nick else ""
            if g_fr and (g_fr == v_fr or (bound_fr and g_fr == bound_fr) or _is_nickname_fp(v_fr)):
                matched_gk = gk
                break
        # 兜底纠偏：若纯正面视觉借用卡因立绘误识导致 actor_id 与日志真值不一致，
        # 但同好友 + 精确同分 + 正面主属性与上限属性数值 100% 一致，仍原地升格为日志真值并清理误识临时卡
        if matched_gk is None and get_note_precision_layer(vk, vnote) == "visual_front":
            cands_stat_match: list[str] = []
            bound_fr = (nickname_bindings or {}).get(v_fp_nick, "") if v_fp_nick else ""
            for gk in gt_bor_keys:
                gnote = borrowed_notes[gk]
                g_fr = str(gnote.get("friend") or "").strip()
                if not g_fr or not (g_fr == v_fr or (bound_fr and g_fr == bound_fr)):
                    continue
                if _same_borrow_card_stats_despite_avatar_mismatch(gnote, vnote):
                    cands_stat_match.append(gk)
            if len(cands_stat_match) == 1:
                matched_gk = cands_stat_match[0]
        if matched_gk is not None:
            gt_obj = borrowed_notes[matched_gk]
            gt_obj["borrow_sources"] = _normalize_borrow_sources(
                [*(gt_obj.get("borrow_sources") or []), *(vnote.get("borrow_sources") or [])]
            )
            if vnote.get("visual_seen_at"):
                gt_obj["visual_seen_at"] = vnote["visual_seen_at"]
            if vnote.get("position_sticker") and not gt_obj.get("position_sticker"):
                gt_obj["position_sticker"] = vnote["position_sticker"]
            if v_fp_nick:
                gt_obj["nickname_fingerprint"] = v_fp_nick
                real_fr = str(gt_obj.get("friend") or "").strip()
                if nickname_bindings is not None and real_fr and real_fr != "好友助战" and not _is_nickname_fp(real_fr):
                    nickname_bindings[v_fp_nick] = real_fr
            gt_obj["missed_sweep_days"] = []
            gt_obj["missed_sweep_days_by_bucket"] = {}
            gt_obj["precision_layer"] = "log_gt"
            borrowed_notes.pop(vk, None)
            promoted_borrow.append((vk, matched_gk))

    return {
        "promoted_own": promoted_own,
        "promoted_borrow": promoted_borrow,
    }


def compute_note_freshness(pool: dict) -> dict:
    """
    计算笔记池新鲜度三态（verified | dirty | log_only）及 `[我的 / 好友 / 协会]` 三桶独立新鲜度灯。
    """
    dirty_events = pool.get("dirty_events") or []
    bucket_sweeps = pool.get("bucket_sweeps") if isinstance(pool.get("bucket_sweeps"), dict) else {}
    own_sweep_ts = max(
        float(pool.get("last_authoritative_sweep_mtime") or 0.0),
        float((bucket_sweeps.get("own") or {}).get("mtime") or 0.0),
    )
    settlement_cap_ts = float(pool.get("settlement_auto_captured_mtime") or 0.0)
    friend_sweep_ts = float((bucket_sweeps.get("friend") or {}).get("mtime") or 0.0)
    guild_sweep_ts = float((bucket_sweeps.get("guild") or {}).get("mtime") or 0.0)

    # 完赛结算分解仅增不减（不消耗旧笔记）；若已无遮挡自动抓帧确认完毕，
    # 则豁免该次完赛分解的 edu_end_note_breakdown_view 及其同批伴生的 note.sc_note_decompose_info（<=15s），
    # 但笔记页主动合成/回收旧笔记的脏标绝不豁免。
    settlement_ev_ts_list = [
        float(ev.get("mtime") or 0.0)
        for ev in dirty_events
        if isinstance(ev, dict) and str(ev.get("event") or "") == "edu_end_note_breakdown_view"
    ]

    def _is_settled_by_auto_capture(ev: dict) -> bool:
        if settlement_cap_ts <= 0.0:
            return False
        ev_name = str(ev.get("event") or "")
        ev_ts = float(ev.get("mtime") or 0.0)
        if ev_ts > settlement_cap_ts + 15.0:
            return False
        if ev_name == "edu_end_note_breakdown_view":
            return True
        if ev_name == "note.sc_note_decompose_info":
            return any(abs(ev_ts - st_ts) <= 15.0 for st_ts in settlement_ev_ts_list)
        return False

    unverified = [
        ev for ev in dirty_events
        if isinstance(ev, dict)
        and float(ev.get("mtime") or 0.0) > own_sweep_ts
        and not _is_settled_by_auto_capture(ev)
    ]
    reasons: list[str] = []
    for ev in reversed(unverified):
        lbl = str(ev.get("label") or ev.get("event") or "").strip()
        if lbl and lbl not in reasons:
            reasons.append(lbl)
        if len(reasons) >= 4:
            break

    if own_sweep_ts > 0.0 and not unverified:
        own_state = "verified"
        own_label = "已核验最新"
        own_hint = "自有笔记已完成完整画面盘点，之后未检测到合成/分解变动。"
    elif unverified:
        own_state = "dirty"
        own_label = "检测到变动"
        own_hint = f"检测到近期{'、'.join(reasons[:3])}，建议打开笔记页跟拍对齐。"
    else:
        own_state = "log_only"
        own_label = "仅日志推算"
        own_hint = "当前仅根据已上场育成日志推导，打开笔记页滑过即可全量核验。"

    friend_state = "verified" if friend_sweep_ts > 0.0 else "log_only"
    guild_state = "verified" if guild_sweep_ts > 0.0 else "log_only"

    return {
        "state": own_state,
        "label": own_label,
        "hint": own_hint,
        "dirty_reasons": reasons,
        "dirty_count": len(unverified),
        "buckets": {
            "own": {
                "state": own_state,
                "label": own_label,
                "last_sweep_mtime": own_sweep_ts,
                "last_sweep_date": str((bucket_sweeps.get("own") or {}).get("date") or ""),
            },
            "friend": {
                "state": friend_state,
                "label": "已核验最新" if friend_state == "verified" else "仅日志推算",
                "last_sweep_mtime": friend_sweep_ts,
                "last_sweep_date": str((bucket_sweeps.get("friend") or {}).get("date") or ""),
            },
            "guild": {
                "state": guild_state,
                "label": "已核验最新" if guild_state == "verified" else "仅日志推算",
                "last_sweep_mtime": guild_sweep_ts,
                "last_sweep_date": str((bucket_sweeps.get("guild") or {}).get("date") or ""),
            },
        },
    }


def get_note_pool_bucket_summary(pool: dict) -> dict:
    """按 [我的 / 好友 / 协会] 三桶统计笔记池分布、双桶交集、软归档数与三态新鲜度。"""
    own_notes = pool.get("own_notes") if isinstance(pool.get("own_notes"), dict) else {}
    borrowed_notes = pool.get("borrowed_notes") if isinstance(pool.get("borrowed_notes"), dict) else {}
    friend_ids: list[str] = []
    guild_ids: list[str] = []
    dual_ids: list[str] = []
    untagged_borrow_ids: list[str] = []

    for nid, note in borrowed_notes.items():
        if not isinstance(note, dict):
            continue
        srcs = _normalize_borrow_sources(note.get("borrow_sources"))
        if "friend" in srcs and "guild" in srcs:
            dual_ids.append(nid)
            friend_ids.append(nid)
            guild_ids.append(nid)
        elif "friend" in srcs:
            friend_ids.append(nid)
        elif "guild" in srcs:
            guild_ids.append(nid)
        else:
            untagged_borrow_ids.append(nid)

    soft_arch = pool.get("soft_archived_borrowed") if isinstance(pool.get("soft_archived_borrowed"), dict) else {}
    return {
        "own_count": len(own_notes),
        "friend_count": len(friend_ids),
        "guild_count": len(guild_ids),
        "dual_source_count": len(dual_ids),
        "untagged_borrow_count": len(untagged_borrow_ids),
        "borrowed_total": len(borrowed_notes),
        "soft_archived_count": len(soft_arch),
        "friend_ids": sorted(friend_ids),
        "guild_ids": sorted(guild_ids),
        "dual_source_ids": sorted(dual_ids),
        "freshness": compute_note_freshness(pool),
    }


def load_note_pool(pool_file: Optional[str] = None) -> dict:
    """读取本地 note_pool.json（不存在时返回默认骨架），自动附带最新三态新鲜度。"""
    target = pool_file or _get_note_pool_file()
    pool = {
        "owned_actors": [],
        "own_notes": {},
        "borrowed_notes": {},
        "min_kept_rank": 5,
        "archived_ids": [],
        "scanned_logs": {},
        "dirty_events": [],
        "last_authoritative_sweep_mtime": 0.0,
        "bucket_sweeps": {},
        "nickname_bindings": {},
        "soft_archived_borrowed": {},
    }
    if target and os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                pool.update(loaded)
        except Exception:
            pass
    pool["freshness"] = compute_note_freshness(pool)
    return pool


def sync_note_pool(
    chars: Optional[dict] = None,
    entries_catalog: Optional[dict] = None,
    force_rescan: bool = False,
    docs_dir: Optional[str] = None,
    log_dir: Optional[str] = None,
    max_new_logs: int = 30,
) -> dict:
    """`sync_note_and_actor_pool` 的便捷别名（未传静态表时自动加载）。"""
    if chars is None or entries_catalog is None:
        loaded_chars, _, _, loaded_entries = load_static_db()
        chars = chars if chars is not None else loaded_chars
        entries_catalog = entries_catalog if entries_catalog is not None else loaded_entries
    return sync_note_and_actor_pool(
        chars,
        entries_catalog,
        force_rescan=force_rescan,
        docs_dir=docs_dir,
        log_dir=log_dir,
        max_new_logs=max_new_logs,
    )


def merge_visual_note_scan(
    scanned_notes: list[dict],
    *,
    bucket: str = "own",
    detail_updates: Optional[list[dict]] = None,
    authoritative_sweep: bool = False,
    allow_empty_sweep: bool = False,
    continuity_broken: bool = False,
    exempt_actor_ids: Optional[Iterable[int]] = None,
    low_score_cutoff: int = 320,
    min_sweep_rank: int = 6,
    sweep_date: Optional[str] = None,
    chars: Optional[dict] = None,
    pool_file: Optional[str] = None,
) -> dict:
    """
    将 P1-B 纯 Pillow 笔记视觉跟拍结果按「三层真值融合规则」安全写入 note_pool.json：
    1. 字段精度铁律：`Layer 1 日志精确真值 > Layer 2 详情弹窗 > Layer 2 列表正面`；
       视觉扫描永不降级覆盖日志真值背面专属契合与技能词条；
    2. 4 道防误杀铁律：
       - ① 重叠连续性锁：`continuity_broken=True` 强制降级为仅增量合入，绝不核销；
       - ② 主练角色豁免锁：`own` 桶核销严格豁免 `exempt_actor_ids`；
       - ③ `friend` / `guild` 双桶独立核销：仅维护/移除对应来源，核销 `friend` 绝不误伤 `guild`，反之亦然；
       - ④ 当日已借灰卡宽限锁：灰卡计入在库并清零未见天数；同好友换卡立即更新；缺失好友连续 2 个不同日期完整核销未见才软归档。
    """
    target_file = pool_file or _get_note_pool_file(ensure_parent=True)
    overrides_file = _get_note_overrides_file()
    bucket_norm = str(bucket or "own").strip().lower()
    if bucket_norm not in ("own", "friend", "guild"):
        return {"ok": False, "error": f"unsupported_bucket:{bucket_norm}"}

    now_ts = round(time.time(), 3)
    today_str = str(sweep_date or time.strftime("%Y-%m-%d"))
    now_tag = time.strftime("visual_%m_%d_%H_%M")
    exempt_set = {int(x) for x in (exempt_actor_ids or ()) if int(x) > 0}

    with _CACHE_LOCK, storage_io.multi_path_lock([target_file, overrides_file]):
        chars_map = chars if chars is not None else load_static_db()[0]
        override_archived, _ = _load_note_overrides()

        pool = {
            "owned_actors": [],
            "own_notes": {},
            "borrowed_notes": {},
            "min_kept_rank": 5,
            "archived_ids": [],
            "scanned_logs": {},
            "dirty_events": [],
            "last_authoritative_sweep_mtime": 0.0,
            "bucket_sweeps": {},
            "nickname_bindings": {},
            "soft_archived_own": {},
            "soft_archived_borrowed": {},
        }
        if os.path.exists(target_file):
            try:
                with open(target_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    pool.update(loaded)
            except Exception:
                pass

        own_notes: dict[str, dict] = {
            str(k): dict(v) for k, v in (pool.get("own_notes") or {}).items() if isinstance(v, dict)
        }
        borrowed_notes: dict[str, dict] = {
            str(k): dict(v) for k, v in (pool.get("borrowed_notes") or {}).items() if isinstance(v, dict)
        }
        archived_ids = set(str(x) for x in (pool.get("archived_ids") or [])) | override_archived
        bucket_sweeps = dict(pool.get("bucket_sweeps") or {}) if isinstance(pool.get("bucket_sweeps"), dict) else {}
        nickname_bindings = (
            dict(pool.get("nickname_bindings") or {})
            if isinstance(pool.get("nickname_bindings"), dict)
            else {}
        )
        soft_archived_own = (
            dict(pool.get("soft_archived_own") or {})
            if isinstance(pool.get("soft_archived_own"), dict)
            else {}
        )
        soft_archived_borrowed = (
            dict(pool.get("soft_archived_borrowed") or {})
            if isinstance(pool.get("soft_archived_borrowed"), dict)
            else {}
        )

        added: list[str] = []
        updated: list[str] = []
        removed: list[str] = []
        soft_archived: list[str] = []
        grace_marked: list[str] = []
        exempted: list[str] = []

        def _build_incoming_note(raw: dict, *, layer: str, force_bucket: str) -> Optional[dict]:
            if not isinstance(raw, dict):
                return None
            aid = int(raw.get("actor_id") or 0)
            score = int(raw.get("score") or 0)
            if aid <= 0 or score <= 0:
                return None
            actor_name = str(raw.get("actor_name") or chars_map.get(aid, {}).get("short_name") or aid)
            rank = int(raw.get("rank") or (7 if score >= 510 else (6 if score >= 340 else (5 if score >= 250 else 4))))
            ht, he, max_h, max_b = summarize_harmony_map(normalize_harmony_entries(raw))
            sb = {str(k): int(v) for k, v in (raw.get("stat_bonuses") or {}).items() if int(v) > 0}
            cb = {str(k): int(v) for k, v in (raw.get("cap_bonuses") or {}).items() if int(v) > 0}
            if not ht:
                max_h = int(raw.get("harmony_star") or 0)
                max_b = int(raw.get("harmony_bonus") or HARMONY_BONUS_BY_STAR.get(max_h, 0))
            obj = {
                "actor_id": aid,
                "actor_name": actor_name,
                "rank": rank,
                "score": score,
                "entry_num": int(raw.get("entry_num") or (len(sb) + len(cb) + sum(len(v) for v in he.values()) + len(raw.get("special_entries") or []))),
                "last_seen": str(raw.get("last_seen") or now_tag),
                "source": layer,
                "precision_layer": layer,
                "visual_seen_at": now_ts,
                "harmony_targets": ht,
                "harmony_entries": he,
                "harmony_star": max_h,
                "harmony_bonus": max_b,
                "stat_bonuses": sb,
                "cap_bonuses": cb,
                "special_entries": list(raw.get("special_entries") or []),
                "skill_entries": list(raw.get("skill_entries") or []),
            }
            if raw.get("position_sticker"):
                obj["position_sticker"] = str(raw["position_sticker"])
            if force_bucket in ("friend", "guild"):
                raw_fr = str(raw.get("friend") or "").strip()
                nick_fp = str(raw.get("nickname_fingerprint") or (raw_fr if _is_nickname_fp(raw_fr) else "")).strip()
                if nick_fp and nick_fp in nickname_bindings and (not raw_fr or _is_nickname_fp(raw_fr)):
                    raw_fr = str(nickname_bindings[nick_fp])
                if not raw_fr and nick_fp:
                    raw_fr = nick_fp
                if not raw_fr:
                    return None
                obj["friend"] = raw_fr
                if nick_fp:
                    obj["nickname_fingerprint"] = nick_fp
                obj["borrow_sources"] = _normalize_borrow_sources(raw.get("borrow_sources"), fallback_bucket=force_bucket)
                obj["borrowed_today"] = bool(raw.get("borrowed_today", False))
                obj["missed_sweep_days"] = []
                obj["missed_sweep_days_by_bucket"] = {}
            return obj

        def _find_matching_own_key(inc: dict) -> Optional[str]:
            inc_fp = compute_note_physical_fingerprint(inc)
            # 1. 优先命中真实日志 note_id（完整物理指纹精确命中）
            gt_keys = [k for k in own_notes.keys() if not str(k).startswith("v_")]
            vis_keys = [k for k in own_notes.keys() if str(k).startswith("v_")]
            for k in gt_keys:
                if compute_note_physical_fingerprint(own_notes[k]) == inc_fp:
                    return k
            for k in vis_keys:
                if compute_note_physical_fingerprint(own_notes[k]) == inc_fp:
                    return k
            # 2. 正面扫描兼容匹配（同 actor_id + score 且数值无冲突）
            gt_compat = [k for k in gt_keys if _fingerprints_compatible_for_promotion(own_notes[k], inc)]
            if len(gt_compat) == 1:
                return gt_compat[0]
            # 3. 池中存在唯一同 (actor_id, score) 日志真值笔记时直接命中，防止视觉数值误差克隆分身并保护 Layer 1 真值
            gt_same_as = [
                k for k in gt_keys
                if int(own_notes[k].get("actor_id") or 0) == inc["actor_id"]
                and int(own_notes[k].get("score") or 0) == inc["score"]
            ]
            if len(gt_same_as) == 1:
                return gt_same_as[0]
            vis_compat = [
                k for k in vis_keys
                if int(own_notes[k].get("actor_id") or 0) == inc["actor_id"]
                and int(own_notes[k].get("score") or 0) == inc["score"]
            ]
            if vis_compat:
                return vis_compat[0]
            return None

        seen_own_keys: set[str] = set()
        seen_borrow_keys: set[str] = set()
        seen_friends_in_bucket: set[str] = set()
        valid_scanned_count = 0

        if bucket_norm == "own":
            def _own_exact_stats_sig(note_obj: dict) -> Optional[tuple]:
                sc = int(note_obj.get("score") or 0)
                rk = int(note_obj.get("rank") or 0)
                sb = note_obj.get("stat_bonuses") or {}
                cb = note_obj.get("cap_bonuses") or {}
                if sc <= 0 or not sb or not cb:
                    return None
                sb_sig = tuple(sorted((str(sk), int(sv)) for sk, sv in sb.items() if int(sv or 0) > 0))
                cb_sig = tuple(sorted((str(ck), int(cv)) for ck, cv in cb.items() if int(cv or 0) > 0))
                if not sb_sig or not cb_sig:
                    return None
                return (rk, sc, sb_sig, cb_sig)

            deferred_new_own: list[tuple[str, dict]] = []
            for raw in scanned_notes or []:
                layer = "visual_detail" if str((raw or {}).get("precision_layer") or "") == "visual_detail" else "visual_front"
                inc = _build_incoming_note(raw, layer=layer, force_bucket="own")
                if inc is None:
                    continue
                valid_scanned_count += 1
                # 若曾因核销进入 soft_archived_own 的真实日志卡重新出现在画面中，先无损恢复回 own_notes 以保住背面真值词条
                for sa_k, sa_obj in list(soft_archived_own.items()):
                    sa_note = sa_obj.get("note") if isinstance(sa_obj, dict) else None
                    if not isinstance(sa_note, dict):
                        continue
                    if (
                        int(sa_note.get("actor_id") or 0) == inc["actor_id"]
                        and int(sa_note.get("score") or 0) == inc["score"]
                        and (_fingerprints_compatible_for_promotion(sa_note, inc) or not inc.get("stat_bonuses"))
                    ):
                        soft_archived_own.pop(sa_k, None)
                        if sa_k not in own_notes and sa_k not in archived_ids:
                            own_notes[sa_k] = dict(sa_note)
                        break

                mkey = _find_matching_own_key(inc)
                if mkey is not None:
                    own_notes[mkey] = _merge_note_three_layer(
                        mkey, own_notes[mkey], inc, incoming_layer=layer, bucket="own", now_ts=now_ts
                    )
                    seen_own_keys.add(mkey)
                    if mkey not in updated and mkey not in added:
                        updated.append(mkey)
                else:
                    deferred_new_own.append((layer, inc))

            seen_gt_exact_sigs: dict[tuple, set[int]] = {}
            for sk in seen_own_keys:
                if str(sk).startswith("v_"):
                    continue
                sig = _own_exact_stats_sig(own_notes[sk])
                if sig is not None:
                    seen_gt_exact_sigs.setdefault(sig, set()).add(int(own_notes[sk].get("actor_id") or 0))

            for layer, inc in deferred_new_own:
                # 兜底防跨帧误认分身：若同批已命中日志真值卡，而本条纯正面新卡却与其拥有完全一致的
                # (rank, score, stat_bonuses, cap_bonuses) 但角色不同，跳过不建 v_own_* 分身
                if layer == "visual_front":
                    inc_sig = _own_exact_stats_sig(inc)
                    if inc_sig is not None and inc_sig in seen_gt_exact_sigs:
                        if int(inc.get("actor_id") or 0) not in seen_gt_exact_sigs[inc_sig]:
                            continue
                mkey = _find_matching_own_key(inc)
                if mkey is not None:
                    own_notes[mkey] = _merge_note_three_layer(
                        mkey, own_notes[mkey], inc, incoming_layer=layer, bucket="own", now_ts=now_ts
                    )
                    seen_own_keys.add(mkey)
                    if mkey not in updated and mkey not in added:
                        updated.append(mkey)
                else:
                    vid = make_visual_note_id("own", inc)
                    if vid in archived_ids:
                        continue
                    inc["note_id"] = vid
                    own_notes[vid] = inc
                    seen_own_keys.add(vid)
                    added.append(vid)

            # 详情弹窗更新（Layer 2 visual_detail，绝不覆盖 Layer 1 log_gt；若仅命中借用池唯一卡则就地丰富借用池不误入自有池）
            for det_raw in detail_updates or []:
                det = _build_incoming_note(det_raw, layer="visual_detail", force_bucket="own")
                if det is None:
                    continue
                det_friend = str((det_raw or {}).get("friend") or "").strip() if isinstance(det_raw, dict) else ""
                mkey = None if det_friend else _find_matching_own_key(det)
                if mkey is not None:
                    own_notes[mkey] = _merge_note_three_layer(
                        mkey, own_notes[mkey], det, incoming_layer="visual_detail", bucket="own", now_ts=now_ts
                    )
                    if mkey not in updated and mkey not in added:
                        updated.append(mkey)
                    continue
                # 检查是否命中 borrowed_notes 中的对应借用卡
                bor_cands = [
                    bk for bk, nb in borrowed_notes.items()
                    if int(nb.get("actor_id") or 0) == det["actor_id"]
                    and abs(int(nb.get("score") or 0) - det["score"]) <= 1
                    and (not det_friend or str(nb.get("friend") or "") == det_friend)
                ]
                if len(bor_cands) == 1:
                    bk = bor_cands[0]
                    b_srcs = _normalize_borrow_sources(borrowed_notes[bk].get("borrow_sources"))
                    b_bucket = b_srcs[0] if b_srcs else "friend"
                    borrowed_notes[bk] = _merge_note_three_layer(
                        bk, borrowed_notes[bk], det, incoming_layer="visual_detail", bucket=b_bucket, now_ts=now_ts
                    )
                    if bk not in updated and bk not in added:
                        updated.append(bk)
                elif not det_friend:
                    vid = make_visual_note_id("own", det)
                    if vid not in archived_ids:
                        det["note_id"] = vid
                        own_notes[vid] = det
                        added.append(vid)

            # 单次无断层完整核销立即生效（除主练角色豁免外，所有未见旧卡含 5 阶及以下残留一并移出活跃池）
            effective_auth = bool(
                authoritative_sweep
                and not continuity_broken
                and (valid_scanned_count > 0 or allow_empty_sweep)
            )
            if effective_auth:
                for nid_str, note in list(own_notes.items()):
                    if nid_str in seen_own_keys:
                        continue
                    aid = int(note.get("actor_id") or 0)
                    # 防误杀铁律 ②：开局选笔记页豁免主练角色自身笔记
                    if aid in exempt_set:
                        exempted.append(nid_str)
                        continue
                    popped = own_notes.pop(nid_str, None)
                    removed.append(nid_str)
                    if isinstance(popped, dict) and not str(nid_str).startswith("v_"):
                        soft_archived_own[nid_str] = {
                            "archived_at": now_ts,
                            "archived_date": today_str,
                            "reason": "sweep_missing:own",
                            "note": popped,
                        }
                if len(soft_archived_own) > 120:
                    sorted_sa_own = sorted(
                        soft_archived_own.items(),
                        key=lambda kv: float((kv[1] or {}).get("archived_at") or 0.0),
                    )
                    for old_k, _ in sorted_sa_own[:-120]:
                        soft_archived_own.pop(old_k, None)

                pool["last_authoritative_sweep_mtime"] = max(float(pool.get("last_authoritative_sweep_mtime") or 0.0), now_ts)
                bucket_sweeps["own"] = {"mtime": now_ts, "date": today_str, "count": len(seen_own_keys)}
        else:
            # friend / guild 独立借用桶融合
            for raw in scanned_notes or []:
                layer = "visual_detail" if str((raw or {}).get("precision_layer") or "") == "visual_detail" else "visual_front"
                inc = _build_incoming_note(raw, layer=layer, force_bucket=bucket_norm)
                if inc is None:
                    continue
                valid_scanned_count += 1
                fr = inc["friend"]
                nick_fp = str(inc.get("nickname_fingerprint") or "")
                seen_friends_in_bucket.add(fr)
                if nick_fp:
                    seen_friends_in_bucket.add(nick_fp)

                # 若之前被软归档但如今又看到了，解除软归档状态；
                # 若同好友且同 (actor_id, score) 的原记录曾入软归档（特别是 Layer 1 log_gt 真值），
                # 必须先无损恢复回 borrowed_notes[sa_k]，再走下方三层合并保护真实 note_id 与背面词条！
                for sa_k, sa_obj in list(soft_archived_borrowed.items()):
                    sa_note = sa_obj.get("note") if isinstance(sa_obj, dict) else None
                    if not isinstance(sa_note, dict):
                        continue
                    sa_fr = str(sa_note.get("friend") or "").strip()
                    sa_fp = str(sa_note.get("nickname_fingerprint") or "").strip()
                    if (sa_fr and sa_fr == fr) or (nick_fp and sa_fp and sa_fp == nick_fp):
                        soft_archived_borrowed.pop(sa_k, None)
                        if (
                            int(sa_note.get("actor_id") or 0) == inc["actor_id"]
                            and abs(int(sa_note.get("score") or 0) - inc["score"]) <= 1
                            and sa_k not in borrowed_notes
                            and sa_k not in archived_ids
                        ):
                            borrowed_notes[sa_k] = dict(sa_note)

                # 查找同一好友已有记录（按好友名、精确指纹，或同卡模糊指纹）
                same_friend_keys: list[str] = []
                fuzzy_same_card_key: Optional[str] = None
                best_fuzzy_dist = 99
                fr_is_fp = _is_nickname_fp(fr)
                for k, nb in borrowed_notes.items():
                    nb_fr = str(nb.get("friend") or "").strip()
                    nb_fp = str(nb.get("nickname_fingerprint") or (nb_fr if _is_nickname_fp(nb_fr) else "")).strip()
                    if (nb_fr and nb_fr == fr) or (nick_fp and nb_fp and nb_fp == nick_fp):
                        same_friend_keys.append(k)
                        continue
                    # 滚屏亚像素偏移导致同张卡 v_nick_* 差 1~16 bit：
                    # 仅在至少一方仍是 v_nick_* 指纹槽位时才允许按指纹模糊合并；
                    # 若双方均已识出明确不同的真实文字昵称（如 小小的假假寒 475 vs 忘情猪脚饭 476），绝不跨人误合并！
                    nb_is_fp = _is_nickname_fp(nb_fr) or not nb_fr
                    if (
                        (fr_is_fp or nb_is_fp)
                        and nick_fp
                        and nb_fp
                        and int(nb.get("actor_id") or 0) == inc["actor_id"]
                        and int(nb.get("score") or 0) == inc["score"]
                    ):
                        dist = _nick_fp_distance(nick_fp, nb_fp)
                        if dist <= 16 and dist < best_fuzzy_dist:
                            best_fuzzy_dist = dist
                            fuzzy_same_card_key = k

                # 优先寻找同好友 + 同卡（同 actor_id + score）合并
                matched_key: Optional[str] = None
                for k in same_friend_keys:
                    nb = borrowed_notes[k]
                    if int(nb.get("actor_id") or 0) == inc["actor_id"] and abs(int(nb.get("score") or 0) - inc["score"]) <= 1:
                        matched_key = k
                        break
                # 防纯正面视觉立绘误识踢飞同好友高精度真值卡：同好友 + 精确同分 + 正面双属性数值 100% 一致时，
                # 判定为同一张物理卡并保留 log_gt / visual_detail 原真实 actor_id
                if matched_key is None and layer == "visual_front":
                    exact_stat_cands = [
                        k for k in same_friend_keys
                        if get_note_precision_layer(k, borrowed_notes[k]) in ("log_gt", "visual_detail")
                        and _same_borrow_card_stats_despite_avatar_mismatch(borrowed_notes[k], inc)
                    ]
                    if len(exact_stat_cands) == 1:
                        matched_key = exact_stat_cands[0]
                if matched_key is None and fuzzy_same_card_key is not None:
                    matched_key = fuzzy_same_card_key

                # 若本次扫描退化为 v_nick_*，且池内恰好存在唯一 1 条同 (actor_id, score) 的真实好友记录：
                # 仅在该真实记录尚未绑定冲突指纹（无指纹或汉明距离 <=20）且属性无明确冲突时才允许关联绑定，
                # 严禁无视指纹距离把不同好友的同分同角色卡强绑串人！
                if matched_key is None and fr_is_fp:
                    real_same_as: list[str] = []
                    for k, nb in borrowed_notes.items():
                        if _is_nickname_fp(str(nb.get("friend") or "")):
                            continue
                        if int(nb.get("actor_id") or 0) != inc["actor_id"] or int(nb.get("score") or 0) != inc["score"]:
                            continue
                        nb_fp = str(nb.get("nickname_fingerprint") or "").strip()
                        if nick_fp and nb_fp and _nick_fp_distance(nick_fp, nb_fp) > 20:
                            continue
                        # 若双方均已有正面主属性/上限且键不兼容或数值矛盾，判定为不同卡
                        stat_conflict = False
                        for dkey in ("stat_bonuses", "cap_bonuses"):
                            inc_m = inc.get(dkey) if isinstance(inc.get(dkey), dict) else {}
                            nb_m = nb.get(dkey) if isinstance(nb.get(dkey), dict) else {}
                            if inc_m and nb_m:
                                common_keys = set(inc_m.keys()) & set(nb_m.keys())
                                if not common_keys or any(int(inc_m[ck]) != int(nb_m[ck]) for ck in common_keys):
                                    stat_conflict = True
                                    break
                        if stat_conflict:
                            continue
                        real_same_as.append(k)
                    if len(real_same_as) == 1:
                        cand_k = real_same_as[0]
                        real_fr_name = str(borrowed_notes[cand_k].get("friend") or "").strip()
                        existing_bound = str(nickname_bindings.get(nick_fp) or "").strip() if nick_fp else ""
                        if (not existing_bound) or existing_bound == real_fr_name:
                            matched_key = cand_k
                            if nick_fp and real_fr_name:
                                nickname_bindings[nick_fp] = real_fr_name
                                inc["friend"] = real_fr_name
                                seen_friends_in_bucket.add(real_fr_name)

                if matched_key is not None:
                    borrowed_notes[matched_key] = _merge_note_three_layer(
                        matched_key,
                        borrowed_notes[matched_key],
                        inc,
                        incoming_layer=layer,
                        bucket=bucket_norm,
                        now_ts=now_ts,
                    )
                    seen_borrow_keys.add(matched_key)
                    if matched_key not in updated and matched_key not in added:
                        updated.append(matched_key)
                else:
                    # 同好友换卡立即更新（严格遵守双桶独立：仅更新本桶或无桶标签的旧卡）
                    for old_k in same_friend_keys:
                        old_nb = borrowed_notes.get(old_k)
                        if not isinstance(old_nb, dict):
                            continue
                        old_srcs = _normalize_borrow_sources(old_nb.get("borrow_sources"))
                        if not old_srcs or bucket_norm in old_srcs:
                            remaining = [s for s in old_srcs if s != bucket_norm]
                            if remaining:
                                old_nb["borrow_sources"] = remaining
                            else:
                                popped_old = borrowed_notes.pop(old_k, None)
                                removed.append(old_k)
                                if isinstance(popped_old, dict) and not str(old_k).startswith("v_"):
                                    soft_archived_borrowed[old_k] = {
                                        "archived_at": now_ts,
                                        "archived_date": today_str,
                                        "reason": f"friend_swapped:{bucket_norm}",
                                        "note": popped_old,
                                    }

                    vid = make_visual_note_id(bucket_norm, inc)
                    if vid in archived_ids:
                        continue
                    inc["note_id"] = vid
                    borrowed_notes[vid] = inc
                    seen_borrow_keys.add(vid)
                    added.append(vid)

            # 详情弹窗更新（可作用于对应借用笔记）
            for det_raw in detail_updates or []:
                det = _build_incoming_note(det_raw, layer="visual_detail", force_bucket=bucket_norm)
                if det is None:
                    continue
                for k, nb in borrowed_notes.items():
                    if (
                        str(nb.get("friend") or "") == det["friend"]
                        and int(nb.get("actor_id") or 0) == det["actor_id"]
                        and int(nb.get("score") or 0) == det["score"]
                    ):
                        borrowed_notes[k] = _merge_note_three_layer(
                            k, nb, det, incoming_layer="visual_detail", bucket=bucket_norm, now_ts=now_ts
                        )
                        if k not in updated and k not in added:
                            updated.append(k)
                        break

            # 双桶独立单次完整核销立即生效（取消跨 2 日宽限与低阶豁免；仅剥离当前桶，两桶全失效立即移出活跃池）
            effective_auth = bool(
                authoritative_sweep
                and not continuity_broken
                and (valid_scanned_count > 0 or allow_empty_sweep)
            )
            pruned_manual_ids: list[str] = []
            if effective_auth:
                for nid_str, nb in list(borrowed_notes.items()):
                    if nid_str in seen_borrow_keys:
                        continue
                    nb_srcs = _normalize_borrow_sources(nb.get("borrow_sources"))
                    # 铁律 ③：严格只核销属于当前桶的笔记；核销 friend 绝不触碰纯 guild，反之亦然！
                    if nb_srcs:
                        if bucket_norm not in nb_srcs:
                            continue
                    else:
                        # 旧版无 borrow_sources 的日志历史笔记仅在扫 friend 桶时受管理，扫 guild 不碰；
                        # 若它实际来自协会，后续扫 guild 桶命中时会自动从 soft_archived_borrowed 无损恢复并标 guild
                        if bucket_norm != "friend":
                            continue
                        nb_srcs = ["friend"]

                    remaining = [s for s in nb_srcs if s != bucket_norm]
                    mbb = dict(nb.get("missed_sweep_days_by_bucket") or {})
                    mbb.pop(bucket_norm, None)
                    nb["missed_sweep_days_by_bucket"] = mbb
                    nb["missed_sweep_days"] = sorted({d for ds in mbb.values() for d in (ds or [])})

                    if remaining:
                        # 另一桶仍有效，只剥离当前桶标签，绝不删除笔记！
                        nb["borrow_sources"] = remaining
                    else:
                        # 当前桶已证伪且无其他有效来源，立即移出活跃池进软归档（保留快照供将来重见时无损恢复）
                        archived_obj = borrowed_notes.pop(nid_str)
                        soft_archived_borrowed[nid_str] = {
                            "archived_at": now_ts,
                            "archived_date": today_str,
                            "reason": f"sweep_missing:{bucket_norm}",
                            "note": archived_obj,
                        }
                        soft_archived.append(nid_str)
                        removed.append(nid_str)
                        if str(archived_obj.get("last_seen") or "") == "manual_confirmed":
                            pruned_manual_ids.append(nid_str)

                if pruned_manual_ids:
                    _remove_manual_borrow_overrides(pruned_manual_ids, now_ts=now_ts)
                bucket_sweeps[bucket_norm] = {"mtime": now_ts, "date": today_str, "count": len(seen_borrow_keys)}

        # 自有笔记里的演员自动并入 owned_actors
        owned_actors = set(int(x) for x in (pool.get("owned_actors") or []) if int(x) in chars_map)
        for n in own_notes.values():
            aid = int(n.get("actor_id") or 0)
            if aid in chars_map:
                owned_actors.add(aid)

        pool["owned_actors"] = sorted(owned_actors)
        pool["own_notes"] = own_notes
        pool["borrowed_notes"] = borrowed_notes
        pool["archived_ids"] = sorted(archived_ids)
        pool["bucket_sweeps"] = bucket_sweeps
        pool["nickname_bindings"] = nickname_bindings
        pool["soft_archived_own"] = soft_archived_own
        pool["soft_archived_borrowed"] = soft_archived_borrowed
        pool["freshness"] = compute_note_freshness(pool)

        try:
            _atomic_write_json(target_file, pool)
        except Exception as exc:
            return {"ok": False, "error": f"write_failed:{exc}"}

        return {
            "ok": True,
            "bucket": bucket_norm,
            "authoritative_sweep": bool(effective_auth),
            "continuity_broken": bool(continuity_broken),
            "added": added,
            "updated": updated,
            "removed": removed,
            "soft_archived": soft_archived,
            "grace_marked": grace_marked,
            "exempted": exempted,
            "own_count": len(own_notes),
            "borrowed_count": len(borrowed_notes),
            "freshness": pool["freshness"],
        }


def upsert_visual_own_notes(
    scanned_notes: Optional[list[dict]] = None,
    *,
    detail_updates: Optional[list[dict]] = None,
    only_rank_min: int = 7,
    mark_settlement_clean: bool = False,
    settlement_clean_ts: Optional[float] = None,
    chars: Optional[dict] = None,
    pool_file: Optional[str] = None,
) -> dict:
    """
    纯增量收录新产出的自有笔记（默认仅收录 7 阶彩笔记，用于完赛结算分解 & 笔记页分解/合成自动入库）：
    1. 红线 1（不动水印、绝不核销）：严格禁止更新 `bucket_sweeps["own"]` / `last_authoritative_sweep_mtime`，
       绝不删除任何既有笔记；
    2. 红线 2（品阶与物理下界护栏）：仅收录 `rank >= only_rank_min`（`only_rank_min >= 7` 时强制要求 `score >= 420` 防假彩）；
    3. 红线 3（同卡去重与详情原地补全）：复用 `merge_visual_note_scan` 三层真值融合，永不覆盖 Layer 1 `log_gt`；
       `detail_updates` 仅原地补全已在 `own_notes` 中存在（或本批刚入库）的同 `(actor_id, score)` 满足品阶门槛的自有卡，
       严禁误新建借用卡或低阶卡；
    4. 红线 4（诚实处理脏标）：仅当 `mark_settlement_clean=True`（完赛结算分解无遮挡稳态抓帧完毕）时更新
       `settlement_auto_captured_mtime`，避免完赛分解无故翻黄，而笔记页消耗旧卡的脏标绝不清除。
    """
    target_file = pool_file or _get_note_pool_file(ensure_parent=True)
    min_rk = max(1, int(only_rank_min or 7))

    def _passes_rank_guard(card: object) -> bool:
        if not isinstance(card, dict):
            return False
        aid = int(card.get("actor_id") or 0)
        sc = int(card.get("score") or 0)
        rk = int(card.get("rank") or 0)
        if aid <= 0 or sc <= 0 or rk < min_rk:
            return False
        if min_rk >= 7 and sc < 420:
            return False
        return True

    filtered_notes = [dict(c) for c in (scanned_notes or []) if _passes_rank_guard(c)]

    # 详情更新：仅允许原地补全已存在于 own_notes（或本批 filtered_notes）中的高阶自有卡
    filtered_details: list[dict] = []
    if detail_updates:
        existing_own_pairs: set[tuple[int, int]] = {
            (int(c.get("actor_id") or 0), int(c.get("score") or 0))
            for c in filtered_notes
        }
        if os.path.exists(target_file):
            try:
                with storage_io.path_lock(target_file):
                    with open(target_file, "r", encoding="utf-8") as f:
                        cur_pool = json.load(f)
                if isinstance(cur_pool, dict):
                    for n in (cur_pool.get("own_notes") or {}).values():
                        if isinstance(n, dict) and int(n.get("rank") or 0) >= min_rk:
                            existing_own_pairs.add((int(n.get("actor_id") or 0), int(n.get("score") or 0)))
            except Exception:
                pass
        for det in detail_updates:
            if not _passes_rank_guard(det):
                continue
            if str(det.get("friend") or "").strip():
                continue
            pair = (int(det.get("actor_id") or 0), int(det.get("score") or 0))
            if pair in existing_own_pairs:
                filtered_details.append(dict(det))

    res: dict = {
        "ok": True,
        "bucket": "own",
        "authoritative_sweep": False,
        "added": [],
        "updated": [],
        "removed": [],
        "accepted_cards": filtered_notes,
        "detail_applied": len(filtered_details),
    }

    if filtered_notes or filtered_details:
        merge_res = merge_visual_note_scan(
            filtered_notes,
            bucket="own",
            detail_updates=filtered_details,
            authoritative_sweep=False,
            continuity_broken=True,
            chars=chars,
            pool_file=target_file,
        )
        res.update(merge_res)
        res["accepted_cards"] = filtered_notes
        res["detail_applied"] = len(filtered_details)
        if not res.get("ok"):
            return res

    if mark_settlement_clean:
        ts_val = round(float(settlement_clean_ts if settlement_clean_ts is not None else time.time()), 3)
        with _CACHE_LOCK, storage_io.path_lock(target_file):
            pool = {
                "owned_actors": [],
                "own_notes": {},
                "borrowed_notes": {},
                "min_kept_rank": 5,
                "archived_ids": [],
                "scanned_logs": {},
                "dirty_events": [],
                "last_authoritative_sweep_mtime": 0.0,
                "settlement_auto_captured_mtime": 0.0,
                "bucket_sweeps": {},
                "nickname_bindings": {},
                "soft_archived_own": {},
                "soft_archived_borrowed": {},
            }
            if os.path.exists(target_file):
                try:
                    with open(target_file, "r", encoding="utf-8") as f:
                        loaded = json.load(f)
                    if isinstance(loaded, dict):
                        pool.update(loaded)
                except Exception:
                    pass
            prev_ts = float(pool.get("settlement_auto_captured_mtime") or 0.0)
            pool["settlement_auto_captured_mtime"] = max(prev_ts, ts_val)
            pool["freshness"] = compute_note_freshness(pool)
            try:
                _atomic_write_json(target_file, pool)
            except Exception as exc:
                return {"ok": False, "error": f"write_failed:{exc}"}
            res["freshness"] = pool["freshness"]
            res["settlement_auto_captured_mtime"] = pool["settlement_auto_captured_mtime"]

    return res


def clear_visual_notes(
    *,
    bucket: str = "all",
    note_id: Optional[str] = None,
    pool_file: Optional[str] = None,
    visual_cache_file: Optional[str] = None,
) -> dict:
    """
    安全清理视觉扫描写入的临时笔记（v_own_* / v_borrow_*），用于纠偏历史残影错卡或重建视觉池。
    ⚠️ 铁律：严格保护 Layer 1 游戏日志真值（非 v_ 开头的真实 note_id 绝不删除）。
    支持：
    - note_id 非空：精准删除单条 v_* 视觉笔记；
    - bucket in ("own", "friend", "guild", "borrow", "all")：按桶清理视觉笔记并同步清理旧版 note_visual_cache.json。
    """
    target_file = pool_file or _get_note_pool_file()
    vcache_file = visual_cache_file if visual_cache_file is not None else get_note_visual_cache_file(pool_file=target_file)
    bucket_norm = str(bucket or "all").strip().lower()
    if bucket_norm not in ("all", "own", "friend", "guild", "borrow"):
        return {"ok": False, "error": f"unsupported_bucket:{bucket_norm}"}
    nid_req = str(note_id or "").strip()
    if nid_req and not nid_req.startswith("v_"):
        return {"ok": False, "error": "not_visual_note: 仅允许清理视觉扫描临时笔记 (v_*)，日志真值受保护"}

    with _CACHE_LOCK, storage_io.multi_path_lock([target_file, vcache_file]):
        pool: dict = {
            "owned_actors": [],
            "own_notes": {},
            "borrowed_notes": {},
            "min_kept_rank": 5,
            "archived_ids": [],
            "scanned_logs": {},
            "dirty_events": [],
            "last_authoritative_sweep_mtime": 0.0,
            "bucket_sweeps": {},
            "nickname_bindings": {},
            "soft_archived_borrowed": {},
        }
        if os.path.exists(target_file):
            try:
                with open(target_file, "r", encoding="utf-8") as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    pool.update(loaded)
            except Exception:
                pass

        own_notes: dict[str, dict] = {
            str(k): dict(v) for k, v in (pool.get("own_notes") or {}).items() if isinstance(v, dict)
        }
        borrowed_notes: dict[str, dict] = {
            str(k): dict(v) for k, v in (pool.get("borrowed_notes") or {}).items() if isinstance(v, dict)
        }
        archived_ids = [str(x) for x in (pool.get("archived_ids") or [])]
        bucket_sweeps = dict(pool.get("bucket_sweeps") or {}) if isinstance(pool.get("bucket_sweeps"), dict) else {}
        soft_archived = (
            dict(pool.get("soft_archived_borrowed") or {})
            if isinstance(pool.get("soft_archived_borrowed"), dict)
            else {}
        )

        removed_own: list[str] = []
        removed_borrowed: list[str] = []

        if nid_req:
            if nid_req in own_notes:
                own_notes.pop(nid_req, None)
                removed_own.append(nid_req)
            if nid_req in borrowed_notes:
                borrowed_notes.pop(nid_req, None)
                removed_borrowed.append(nid_req)
            soft_archived.pop(nid_req, None)
            archived_ids = [x for x in archived_ids if x != nid_req]
        else:
            if bucket_norm in ("all", "own"):
                for k in list(own_notes.keys()):
                    if str(k).startswith("v_"):
                        own_notes.pop(k, None)
                        removed_own.append(str(k))
                bucket_sweeps.pop("own", None)
                pool["last_authoritative_sweep_mtime"] = 0.0
                archived_ids = [x for x in archived_ids if not x.startswith("v_own_")]

            if bucket_norm in ("all", "borrow", "friend", "guild"):
                for k in list(borrowed_notes.keys()):
                    if not str(k).startswith("v_"):
                        continue
                    nb = borrowed_notes[k]
                    if bucket_norm in ("all", "borrow"):
                        borrowed_notes.pop(k, None)
                        removed_borrowed.append(str(k))
                    else:
                        srcs = _normalize_borrow_sources(nb.get("borrow_sources"))
                        if not srcs or bucket_norm in srcs:
                            remaining = [s for s in srcs if s != bucket_norm]
                            if remaining:
                                nb["borrow_sources"] = remaining
                            else:
                                borrowed_notes.pop(k, None)
                                removed_borrowed.append(str(k))
                for b_clr in (("friend", "guild") if bucket_norm in ("all", "borrow") else (bucket_norm,)):
                    bucket_sweeps.pop(b_clr, None)
                for sk in list(soft_archived.keys()):
                    if not str(sk).startswith("v_"):
                        continue
                    if bucket_norm in ("all", "borrow"):
                        soft_archived.pop(sk, None)
                    else:
                        reason = str((soft_archived.get(sk) or {}).get("reason") or "")
                        if bucket_norm in reason:
                            soft_archived.pop(sk, None)
                if bucket_norm in ("all", "borrow"):
                    archived_ids = [x for x in archived_ids if not x.startswith("v_borrow_")]

        pool["own_notes"] = own_notes
        pool["borrowed_notes"] = borrowed_notes
        pool["archived_ids"] = sorted(set(archived_ids))
        pool["bucket_sweeps"] = bucket_sweeps
        pool["soft_archived_borrowed"] = soft_archived
        pool["freshness"] = compute_note_freshness(pool)

        try:
            _atomic_write_json(target_file, pool)
        except Exception as exc:
            return {"ok": False, "error": f"write_failed:{exc}"}

        # 同步清理旧版 note_visual_cache.json 对应桶，防止已清理错卡借旧缓存回流
        vcache_cleared = 0
        if vcache_file and os.path.exists(vcache_file):
            try:
                with open(vcache_file, "r", encoding="utf-8") as f:
                    vcache = json.load(f)
                if isinstance(vcache, dict):
                    vc_own = vcache.get("own_notes") if isinstance(vcache.get("own_notes"), dict) else {}
                    vc_bor = vcache.get("borrowed_notes") if isinstance(vcache.get("borrowed_notes"), dict) else {}
                    if nid_req:
                        if nid_req in vc_own:
                            vc_own.pop(nid_req, None)
                            vcache_cleared += 1
                        if nid_req in vc_bor:
                            vc_bor.pop(nid_req, None)
                            vcache_cleared += 1
                    else:
                        if bucket_norm in ("all", "own"):
                            vcache_cleared += len(vc_own)
                            vc_own = {}
                        if bucket_norm in ("all", "borrow", "friend", "guild"):
                            vcache_cleared += len(vc_bor)
                            vc_bor = {}
                    vcache["own_notes"] = vc_own
                    vcache["borrowed_notes"] = vc_bor
                    vcache["updated_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    _atomic_write_json(vcache_file, vcache)
            except Exception:
                pass

        return {
            "ok": True,
            "bucket": bucket_norm,
            "note_id": nid_req or None,
            "removed_own": removed_own,
            "removed_borrowed": removed_borrowed,
            "total_removed": len(removed_own) + len(removed_borrowed),
            "vcache_cleared": vcache_cleared,
            "own_count": len(own_notes),
            "borrowed_count": len(borrowed_notes),
            "freshness": pool["freshness"],
        }


CARD_AVATAR_DIR = os.path.join(BASE_DIR, "data", "hoopgirls", "card_avatars")
COMFY_PYTHON_BIN = os.path.expanduser("~/ComfyUI/.venv/bin/python")

# 38位已实装球员在笔记卡片左上角的「标准正面半身像」显著视觉特征速查表
CHAR_VISUAL_HINTS = (
    "• 1001 澪奈：金黄马尾辫+红色发带，白底红蓝边北空球衣\n"
    "• 1002 龙宫寺：深紫黑高马尾，白底北空球衣\n"
    "• 1003 近江：黑色短发+黑/红框眼镜，白底红字KITAKOU球衣\n"
    "• 1004 和泉：粉红色双马尾+白色花朵发饰，白底北空球衣\n"
    "• 1005 亚理纱：小麦肤色+深棕大波浪卷发，白底北空球衣\n"
    "• 1006 洺瑶：棕色短发+青色发箍，白红球衣\n"
    "• 1007 闪堂：银灰双马尾+红领结蓝灰校服/白球衣\n"
    "• 1009 克拉丽丝：金黄色高马尾+蓝色发绳，白红伊澄球衣\n"
    "• 1010 早濑：黑色短发+脸颊创可贴，白红伊澄球衣\n"
    "• 1011 羽田：银白短发+头顶橙色蝴蝶结，白红伊澄球衣\n"
    "• 1012 望月：浅亚麻灰金微卷短发，白红伊澄球衣\n"
    "• 1013 百目鬼：小麦肤色+黑发挑染金色长发，深蓝樱海球衣\n"
    "• 1014 藤松：橘红色长发，深蓝樱海球衣\n"
    "• 1015 绿川：小麦肤色+灰白挑染黑短发，深蓝樱海球衣\n"
    "• 1016 雨森：墨绿色齐肩发+白色发箍，黑白球衣\n"
    "• 1017 皆川：深棕色中长发+呆毛，紫白明日叶球衣\n"
    "• 1018 毒岛：金棕色短发+发梢挑染，紫白明日叶球衣\n"
    "• 1019 名雪：浅灰棕色齐刘海短发，紫白明日叶球衣\n"
    "• 1020 佐久间：天蓝色短发+方框眼镜，紫白明日叶球衣\n"
    "• 1021 千圣：黑色高马尾长发+小麦肤色，紫色明日叶球衣（注意与闪堂/卧云区分！）\n"
    "• 1022 稻叶：浅金灰齐肩发+左侧黑色一字发夹，蓝黄樱海球衣\n"
    "• 1023 清水：金色波浪长发+紫色发饰，黑红圣菲洛斯球衣\n"
    "• 1024 榎本：小麦肤色+浅金短发丸子头，黑红圣菲洛斯球衣\n"
    "• 1025 春澄：深蓝色短发，黑红圣菲洛斯球衣\n"
    "• 1026 森田：浅灰棕双马尾，白橙球衣\n"
    "• 1027 美伽：浅棕色短发，黑红球衣\n"
    "• 1028 五十岚：深棕波波头短发，白红球衣\n"
    "• 1029 羽濑川：黑紫挑染短发+红色挑染，黑红圣菲洛斯球衣\n"
    "• 1030 真崎：棕色长发+红色圆框眼镜，黑蓝球衣\n"
    "• 1032 先斗：青绿色双马尾，黑白苍骑球衣\n"
    "• 1033 卧云：银灰紫长发+黑色发带，黑白苍骑球衣\n"
    "• 1037 野上：浅金粉白长发，白色圣山球衣\n"
    "• 1038 降旗：酒红色短发+黑色交叉发夹，黑蓝球衣\n"
    "• 1039 林原：灰褐色双马尾/长发，绿白青岚球衣\n"
    "• 1040 美星：深紫蓝色长发，绿白青岚球衣\n"
    "• 1042 远野：金橙色蓬松短发，白红球衣\n"
    "• 1045 白神：浅紫色双麻花辫，白紫圣山球衣\n"
    "• 1046 希雅：蓝灰色长卷发+齐刘海，白蓝圣山球衣\n"
    "• 1047 日向：棕色短发+黄色发带，蓝红白虹梦球衣"
)


def _pre_annotate_card_avatars(img_path: str) -> str:
    """
    使用本地 OpenCV 模板匹配 (data/hoopgirls/card_avatars/*.png + portrait_head_1007_闪堂.png)，
    在截图中的笔记卡片左上角立绘处进行像素级匹配（相关系数 >= 0.82）。
    若命中已知球员模板，直接在卡片左上角打上醒目的黑底黄字标签『【角色:千圣】』，生成临时标注图供 gemini-api 100% 零误差读取。
    """
    if not os.path.exists(COMFY_PYTHON_BIN) or not os.path.exists(img_path):
        return img_path
    out_annotated = f"{img_path}_annotated.jpg"
    py_code = r"""
import cv2, glob, os, sys
import numpy as np
from PIL import Image, ImageDraw, ImageFont

cv2.setNumThreads(2)
img_path, av_dir, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
scr = cv2.imread(img_path)
if scr is None:
    sys.exit(1)

templates = []
for p in sorted(glob.glob(os.path.join(av_dir, "*.png"))):
    base = os.path.basename(p)[:-4]
    if "_" not in base:
        continue
    cid_s, sname = base.split("_", 1)
    tpl = cv2.imread(p)
    if tpl is not None and tpl.shape[0] >= 30 and tpl.shape[1] >= 30:
        # 裁取中间偏上核心人脸立绘区域，避开底部属性文字与右上角『租借』角标
        h, w = tpl.shape[:2]
        crop = tpl[int(h*0.06):int(h*0.76), int(w*0.08):int(w*0.84)]
        templates.append((int(cid_s), sname, crop))

if not templates:
    sys.exit(1)

H, W = scr.shape[:2]
hits = []
for cid, sname, crop in templates:
    ch, cw = crop.shape[:2]
    for scale in (0.72, 0.78, 0.85, 0.92, 1.0, 1.08):
        tw, th = max(16, int(cw * scale)), max(16, int(ch * scale))
        t_res = cv2.resize(crop, (tw, th), interpolation=cv2.INTER_AREA)
        res = cv2.matchTemplate(scr, t_res, cv2.TM_CCOEFF_NORMED)
        loc = np.where(res >= 0.80)
        for pt in zip(*loc[::-1]):
            val = float(res[pt[1], pt[0]])
            hits.append((val, cid, sname, int(pt[0]), int(pt[1])))

hits.sort(reverse=True)
kept = []
for val, cid, sname, x, y in hits:
    if all(abs(x - kx) > 45 or abs(y - ky) > 45 for _, _, _, kx, ky in kept):
        kept.append((val, cid, sname, x, y))

if not kept:
    sys.exit(1)

pil_im = Image.open(img_path).convert("RGB")
draw = ImageDraw.Draw(pil_im)
font = None
for fp in ["/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc", "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc", "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"]:
    if os.path.exists(fp):
        font = ImageFont.truetype(fp, 15)
        break
if not font:
    font = ImageFont.load_default()

for val, cid, sname, x, y in kept:
    tag = f"【{sname}】"
    bx0, by0 = max(0, x - 4), max(0, y - 18)
    draw.rectangle([bx0, by0, bx0 + 68, by0 + 20], fill=(15, 23, 42), outline=(250, 204, 21), width=1)
    draw.text((bx0 + 3, by0 + 1), tag, fill=(254, 240, 138), font=font)

pil_im.save(out_path, quality=88)
"""
    try:
        r = subprocess.run(
            [COMFY_PYTHON_BIN, "-c", py_code, img_path, CARD_AVATAR_DIR, out_annotated],
            capture_output=True,
            timeout=12.0,
        )
        if r.returncode == 0 and os.path.exists(out_annotated):
            return out_annotated
    except Exception:
        pass
    return img_path


def _discover_x11_displays() -> list[str]:
    ordered: list[str] = []
    env_disp = (os.environ.get("LQSN_DISPLAY") or "").strip()
    if env_disp:
        ordered.append(env_disp if env_disp.startswith(":") else f":{env_disp}")
    sandbox_nums: list[int] = []
    try:
        for entry in os.listdir("/tmp/.X11-unix"):
            if entry.startswith("X") and entry[1:].isdigit():
                num = int(entry[1:])
                if num not in (0, 1):
                    sandbox_nums.append(num)
    except Exception:
        pass
    for num in sorted(sandbox_nums):
        d = f":{num}"
        if d not in ordered:
            ordered.append(d)
    for d in (":1", ":0"):
        if d not in ordered:
            ordered.append(d)
    return ordered


def find_game_x11_window() -> Optional[tuple[str, str]]:
    """自动在独立 Xwayland 沙盒（如 :20）与主桌面 (:1 / :0) 上定位《篮球少女：飞跃巅峰》主窗口 (返回 (display, window_id))。"""
    for disp in _discover_x11_displays():
        try:
            res = subprocess.run(
                ["env", f"DISPLAY={disp}", "xwininfo", "-root", "-tree"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
        except Exception:
            continue
        candidates = []
        for line in res.stdout.splitlines():
            if "LQSNlauncher" in line or "Weixin" in line or "Steam" in line:
                continue
            if "篮球少女" in line or "steam_proton" in line:
                m = re.search(r"(0x[0-9a-f]+)\s+(\"[^\"]*\"|\(has no name\)):\s+\([^)]*\)\s+(\d+)x(\d+)", line)
                if m:
                    wid, name, w, h = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
                    if w >= 1000 and h >= 600:
                        priority = 0 if "篮球少女" in name else 1
                        candidates.append((priority, wid))
        candidates.sort()
        for _, wid in candidates:
            try:
                st = subprocess.run(
                    ["env", f"DISPLAY={disp}", "xwininfo", "-id", wid, "-stats"],
                    capture_output=True,
                    text=True,
                    timeout=1.5,
                ).stdout
                if "IsViewable" in st:
                    return disp, wid
            except Exception:
                continue
    return None


def capture_game_screenshot(out_path: str = "/tmp/lqsn_note_scan.jpg") -> tuple[bool, Optional[list[int]]]:
    """
    通过 X11 import 零侵入截取游戏窗口画面 (<200KB)，并生成 16x16 灰度指纹用于画面变化检测。
    """
    loc = find_game_x11_window()
    if not loc:
        return False, None
    disp, wid = loc
    try:
        r = subprocess.run(
            ["env", f"DISPLAY={disp}", "import", "-window", wid, "-resize", "1366x", "-quality", "85", out_path],
            capture_output=True,
            timeout=3.0,
        )
        if r.returncode != 0 or not os.path.exists(out_path):
            return False, None
        # 计算右侧笔记列表核心区域 (在 1366x768 截图中为 460x360+885+155) 的 16x16 灰度指纹
        # 注意 ImageMagick 的 +X+Y 偏移量必须用像素值（不能加 %，否则会被当成 +55px 裁到左上角静态背景！）
        sig_proc = subprocess.run(
            [
                "convert",
                out_path,
                "-crop",
                "460x360+885+155",
                "+repage",
                "-colorspace",
                "Gray",
                "-resize",
                "16x16!",
                "-depth",
                "8",
                "txt:-",
            ],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        sig = []
        for line in sig_proc.stdout.splitlines():
            m = re.search(r"\((\d+)(?:,\d+)*\)", line)
            if m:
                sig.append(int(m.group(1)))
        return True, (sig if len(sig) == 256 else None)
    except Exception:
        return False, None


def screenshot_diff_score(sig1: Optional[list[int]], sig2: Optional[list[int]]) -> float:
    """计算两帧 16x16 灰度指纹的平均绝对像素差 (0~255)。若 < 2.2 说明画面基本静止。"""
    if not sig1 or not sig2 or len(sig1) != len(sig2):
        return 999.0
    return sum(abs(a - b) for a, b in zip(sig1, sig2)) / float(len(sig1))


def scan_notes_from_screen(
    img_path: Optional[str] = None,
    chars: Optional[dict] = None,
    entries_catalog: Optional[dict] = None,
    default_source: Optional[str] = None,
) -> dict:
    """
    截取或读取游戏画面，先经本地 OpenCV 头像模板预标注，再调用 gemini-api 提取画面中的自备/借用笔记与详情词条，
    自动写入 data/note_visual_cache.json 并刷新 data/note_pool.json。
    """
    if chars is None or entries_catalog is None:
        chars, _, _, entries_catalog = load_static_db()
    if not img_path:
        img_path = "/tmp/lqsn_note_scan.jpg"
        ok, _ = capture_game_screenshot(img_path)
        if not ok:
            return {"ok": False, "error": "未找到可见的《篮球少女》游戏窗口", "updated_count": 0}

    annotated_img_path = _pre_annotate_card_avatars(img_path)
    char_names_list = "、".join(f"{c['short_name']}({cid})" for cid, c in sorted(chars.items()))
    prompt = (
        "你是《篮球少女：飞跃巅峰》笔记画面识别器。请读取这张游戏截图，判断当前是否处于「选择训练笔记(我的笔记/好友借用/协会借用)」、「好友列表(含出借笔记)」、「笔记详情弹窗」或「笔记背包」界面。\n"
        f"已知全部球员简称与ID：{char_names_list}。\n"
        "⚠️ 角色头像识别铁律（必须严格遵守，防止张冠李戴）：\n"
        "1. 若某张笔记卡片左上角已经被预标注了黑底黄字标签（如『【千圣】』『【和泉】』『【近江】』），**直接采用该标签作为 char_name**！\n"
        "2. 在好友/协会借用列表或好友列表中，每个条目包含玩家个人头像与笔记卡片：**只有彩色长方形笔记卡片左上角的半身像**才是笔记所属球员；**圆形玩家头像框内是好友玩家的个人头像，严禁将其当作笔记角色**！\n"
        "3. 对于未预标注的卡片，请严格对照以下《卡片左上角正面半身像特征表》确认角色（切勿把黑高马尾紫球衣的『千圣』误认为灰双马尾的『闪堂』）：\n"
        f"{CHAR_VISUAL_HINTS}\n"
        "请提取画面中所有能看清『评分』数字的笔记卡片（底部被截断看不到评分数字的卡片请忽略），以及右侧或弹窗中展示的完整词条详情（特别注意『XX契合』词条及其星级1~3★、属性上限如『意识上限+165』、基础属性如『弹跳+72』、技能词条）。\n"
        "判断笔记来源 source：\n"
        "- 注意『选择笔记』画面左侧槽位中已装备的 1~2 张无好友昵称卡片是玩家自己的自备笔记，若顶部无『租借』红标则标为 source=\"self\"；\n"
        "- 带有好友/协会成员昵称（如 haruto、九曜、tes、小羊爱吃鱼、不解语、落翼之秋 等）或『租借』角标的卡片必须标为 source=\"borrow\" 并填写 friend_name；\n"
        "- 若处于『我的』列表或笔记背包且无好友昵称，则 source=\"self\"。\n"
        "只输出严格合法的 JSON（不要附加解释文字），格式如下：\n"
        "{\n"
        "  \"screen_type\": \"note_select_borrow | note_select_own | friend_list | note_detail_popup | note_bag | other\",\n"
        "  \"notes\": [\n"
        "    {\n"
        "      \"char_name\": \"千圣\",\n"
        "      \"score\": 607,\n"
        "      \"rank\": 7,\n"
        "      \"source\": \"borrow\",\n"
        "      \"friend_name\": \"九曜\",\n"
        "      \"entries\": [\n"
        "        {\"name\": \"投射\", \"star\": 3, \"value\": 75},\n"
        "        {\"name\": \"体能上限\", \"star\": 3, \"value\": 166}\n"
        "      ]\n"
        "    }\n"
        "  ]\n"
        "}"
    )
    try:
        proc = subprocess.run(
            [GEMINI_API_BIN, "analyze", "-i", annotated_img_path, prompt],
            capture_output=True,
            text=True,
            timeout=25.0,
        )
        out = proc.stdout
    except Exception as e:
        return {"ok": False, "error": f"gemini-api 调用失败: {e}", "updated_count": 0}

    m = re.search(r"\{[\s\S]*\}", out)
    if not m:
        return {"ok": False, "error": "未解析出 JSON", "updated_count": 0}
    try:
        parsed = json.loads(m.group(0))
    except Exception as e:
        return {"ok": False, "error": f"JSON 解析错误: {e}", "updated_count": 0}

    screen_type = parsed.get("screen_type", "other")
    raw_notes = parsed.get("notes") or []
    if screen_type == "other" or not raw_notes:
        return {"ok": True, "screen_type": screen_type, "updated_count": 0, "summary": "当前画面无笔记数据"}

    with _CACHE_LOCK:
        # 先加载一次已有笔记池，用已有记录防止把同分自备笔记在不同滚动帧里重复克隆成多个角色
        gt_pool = sync_note_and_actor_pool(chars, entries_catalog)
        gt_own_by_score = {}
        for nid_s, n_obj in gt_pool.get("own_notes", {}).items():
            if not str(nid_s).startswith("v_"):
                gt_own_by_score.setdefault(int(n_obj.get("score", 0)), []).append(n_obj)
        for nid_s, n_obj in gt_pool.get("own_notes", {}).items():
            sc_k = int(n_obj.get("score", 0))
            if sc_k not in gt_own_by_score:
                gt_own_by_score.setdefault(sc_k, []).append(n_obj)
        gt_borrow_by_friend_score = {}
        for nid_s, nb_obj in gt_pool.get("borrowed_notes", {}).items():
            if not str(nid_s).startswith("v_") and nb_obj.get("friend"):
                gt_borrow_by_friend_score[(nb_obj["friend"], int(nb_obj.get("score", 0)))] = nb_obj

        vcache = _load_visual_cache()
        v_own = vcache.setdefault("own_notes", {})
        v_borrow = vcache.setdefault("borrowed_notes", {})
        now_tag = time.strftime("visual_%m_%d_%H_%M")
        updated_items = []

        for rn in raw_notes:
            cname = str(rn.get("char_name") or "").strip().strip("【】")
            score = int(rn.get("score") or 0)
            # 忽略 <250 分的低阶蓝/绿/紫凑数过渡笔记（5阶金起评分为 250+）
            if not cname or score < 250:
                continue
            aid = resolve_character_id(cname, chars)
            if not aid:
                continue
            friend = str(rn.get("friend_name") or "").strip()
            if friend in ("好友", "好友助战", "助战", "协会", "COACH"):
                friend = ""
            src = str(rn.get("source") or default_source or ("borrow" if friend else "self")).lower()
            if friend:
                src = "borrow"
            elif src == "borrow" and not friend:
                # 借用列表左侧槽位展示的是已装备的自备笔记（无好友昵称），不混入好友助战池
                src = "self"

            # 若与日志真值同分（自备同分，或同好友+同分），强制采用日志真值的 actor_id
            if src == "self" and score in gt_own_by_score and len(gt_own_by_score[score]) == 1:
                aid = int(gt_own_by_score[score][0]["actor_id"])
            elif src == "borrow" and (friend, score) in gt_borrow_by_friend_score:
                aid = int(gt_borrow_by_friend_score[(friend, score)]["actor_id"])

            short_name = chars[aid]["short_name"]
            # 严格按分数段校准笔记品阶（防止视觉模型把紫色边框误判为 7 阶彩）
            if score >= 510:
                rank = 7
            elif score >= 340:
                rank = 6
            elif score >= 250:
                rank = 5
            else:
                rank = 4

            harmony_entries: dict[str, list[int]] = {}
            stat_bonuses = {}
            cap_bonuses = {}
            skill_entries = []
            for ent in rn.get("entries") or []:
                ename = str(ent.get("name") or "").strip()
                estar = max(1, min(3, int(ent.get("star") or 1)))
                eval_num = int(ent.get("value") or 0)
                if not ename:
                    continue
                if "契合" in ename:
                    target_prefix = ename.replace("契合", "").strip()
                    tid = resolve_character_id(target_prefix, chars)
                    if tid:
                        harmony_entries.setdefault(str(tid), []).append(estar)
                elif "上限" in ename:
                    for sid, sname in STAT_NAMES.items():
                        if sname in ename:
                            cap_bonuses[str(sid)] = eval_num if eval_num > 0 else {1: 45, 2: 95, 3: 155}.get(estar, 60)
                            break
                else:
                    matched_stat = False
                    for sid, sname in STAT_NAMES.items():
                        if ename == sname or ename.startswith(sname + "+"):
                            stat_bonuses[str(sid)] = eval_num if eval_num > 0 else {1: 20, 2: 45, 3: 70}.get(estar, 35)
                            matched_stat = True
                            break
                    if not matched_stat:
                        skill_entries.append({"id": 0, "name": ename, "star": estar, "type": 4})

            harmony_targets, clean_entries, max_h_star, max_h_bonus = summarize_harmony_map(harmony_entries)
            note_obj = {
                "note_id": f"v_{src}_{friend or 'self'}_{aid}_{score}",
                "actor_id": aid,
                "actor_name": short_name,
                "rank": rank,
                "score": score,
                "entry_num": len(rn.get("entries") or []),
                "last_seen": now_tag,
                "source": "ocr",
                "harmony_star": max_h_star,
                "harmony_bonus": max_h_bonus,
                "harmony_targets": harmony_targets,
                "harmony_entries": clean_entries,
                "stat_bonuses": stat_bonuses,
                "cap_bonuses": cap_bonuses,
                "skill_entries": skill_entries,
                "top_entries_str": "视觉扫描同步",
            }

            if src == "borrow":
                note_obj["friend"] = friend or "好友助战"
                # 若同一好友已有缓存键，移除旧键后写入最新记录
                if friend:
                    for old_k, old_v in list(v_borrow.items()):
                        if old_v.get("friend") == friend and old_k != f"{friend}_{aid}_{score}":
                            v_borrow.pop(old_k, None)
                vkey = f"{friend or 'borrow'}_{aid}_{score}"
                v_borrow[vkey] = _merge_note_details(v_borrow.get(vkey, {}), note_obj)
                updated_items.append(f"借:{note_obj['friend']} {short_name}({score}分)")
            else:
                vkey = f"own_{aid}_{score}"
                v_own[vkey] = _merge_note_details(v_own.get(vkey, {}), note_obj)
                updated_items.append(f"自备:{short_name}({score}分)")

        vcache["updated_at"] = now_tag
        _save_visual_cache(vcache)
        sync_note_and_actor_pool(chars, entries_catalog)
    return {
        "ok": True,
        "screen_type": screen_type,
        "updated_count": len(updated_items),
        "updated_items": updated_items,
        "summary": f"📸 画面同步 {len(updated_items)} 本笔记：{' / '.join(updated_items[:6])}",
    }


def _detect_current_note_ui_mode() -> str:
    """
    通过最新日志尾部判断当前打开的是哪个笔记相关界面：
    - 'formation_select': 开局「选择笔记」界面（含『我的 / 好友 / 协会』三个标签页）
    - 'note_bag': 主界面「训练笔记」背包界面（仅自备笔记列表）
    - 'friend_list': 主界面「好友列表」界面（可扫好友出借笔记）
    """
    def _log_mtime_key(p: str) -> tuple[int, str]:
        try:
            mt_ns = int(os.stat(p).st_mtime_ns)
        except OSError:
            mt_ns = -1
        return (mt_ns, os.path.basename(p))

    logs = sorted(glob.glob(os.path.join(LOG_DIR, "*.txt")), key=_log_mtime_key)
    if not logs:
        return "formation_select"
    try:
        lp = logs[-1]
        with open(lp, "r", encoding="utf-8", errors="ignore") as f:
            f.seek(max(0, os.path.getsize(lp) - 250000))
            tail = f.read()
        pos_sel_open = tail.rfind("OpenUIView: formation_train_note_select_view")
        pos_sel_close = tail.rfind("CloseUIView: formation_train_note_select_view")
        if pos_sel_open > pos_sel_close:
            return "formation_select"

        pos_bag_open = tail.rfind("OpenUIView: train_note_main_view_v2")
        pos_bag_close = tail.rfind("CloseUIView: train_note_main_view_v2")
        if pos_bag_open > pos_bag_close:
            return "note_bag"

        pos_fr_open = tail.rfind("friend.cs_get_friend_tbl")
        if pos_fr_open != -1 and len(tail) - pos_fr_open < 60000:
            return "friend_list"
    except Exception:
        pass
    return "formation_select"


def scan_notes_scrolling(
    pages: int = 10,
    chars: Optional[dict] = None,
    entries_catalog: Optional[dict] = None,
    auto_tabs: bool = False,
    countdown_sec: float = 0.0,
    progress_cb=None,
) -> dict:
    """纯只读模式保留签名占位：不包含任何模拟鼠标翻页逻辑，请使用只读日志或实时跟拍同步笔记池。"""
    return {
        "ok": False,
        "error": "当前为 100% 纯只读版，不包含模拟鼠标翻页；打开游戏笔记页即可通过只读日志或实时跟拍自动同步笔记池。",
        "updated_count": 0,
    }


def _calc_compat_tier_offset(total_compat: int) -> tuple[float, str]:
    """统一终局 Rank 量纲下的契合度档位偏置（30→40 档综合差约 +45 Rank，40~59 锁平，60 隐藏档再阶跃）。"""
    if total_compat >= 60:
        return 44.0 + (total_compat - 60) * 0.15, "🔥60隐藏满档(5~11条)"
    if total_compat >= 40:
        note = "⚡40档词条已满(=极收益)" if total_compat < 45 else "⚡满档收益"
        return 34.0 + (total_compat - 40) * 0.15, note
    if total_compat >= 30:
        return 5.0 + (total_compat - 30) * 1.0, f"差{40 - total_compat}分进40满词条档"
    if total_compat >= 15:
        note = f"差{30 - total_compat}分满5次学习" if total_compat >= 24 else ""
        return 1.5 + (total_compat - 15) * 0.23, note
    return total_compat * 0.10, ""


def evaluate_compatibility(
    core_id: int,
    note1: dict,
    note2: dict,
    rel_scores: dict,
    rules: dict,
    rec_stats: Optional[list] = None,
    plan_mode: str = "score",
    target_pos: str = "",
    native_pos: str = "",
    *,
    archetype: Optional[str] = None,
    equip_cards: Optional[list] = None,
    focus_stat: Any = None,
    pace_prior_tbl: Optional[dict] = None,
    enhance_lv: Optional[int] = None,
    chapter: int = 6,
    char_obj: Optional[dict] = None,
    _sd_ctx: Optional[dict] = None,
) -> dict:
    """
    精确计算主力球员 core_id 携带 note1 + note2 时的：
    - 基础角色关系分 (同名记 0 分)
    - 契合度词条加成 (1★+2 / 2★+5 / 3★+10)
    - 总相性分、相性等级 (无/差/一般/良/优/极)、开局传承学习次数 (1~5次)
    - 单次触发词条数区间 (min~max) 与全场期望触发总词条数
    - 统一终局评价分（Rank）供需上限截断期望评分 (eval_score)：
      * plan_mode="score"：纯评分模式，严守位置适性/实战技能零漂移
      * plan_mode="combat"：实战模式，按角色属性画像重加权六维收益并叠加位置适性与 #601 技能协同
    """
    a1 = int(note1["actor_id"])
    a2 = int(note2["actor_id"])
    rel_map = rel_scores.get(int(core_id), {})
    r1 = 0 if a1 == core_id else int(rel_map.get(a1, 0))
    r2 = 0 if a2 == core_id else int(rel_map.get(a2, 0))
    stars1 = get_note_harmony_stars(note1, core_id)
    stars2 = get_note_harmony_stars(note2, core_id)
    s1 = max(stars1) if stars1 else 0
    s2 = max(stars2) if stars2 else 0
    b1 = calc_harmony_bonus(stars1)
    b2 = calc_harmony_bonus(stars2)

    relation_total = r1 + r2
    harmony_bonus = b1 + b2
    total_compat = relation_total + harmony_bonus

    c_cfg = rules.get("compatibility_and_learn_times", {})
    levels = c_cfg.get("harmony_levels", [
        {"level": 1, "rank_name": "无", "min_compatibility_score": 0, "inheritance_learn_times": 1},
        {"level": 2, "rank_name": "差", "min_compatibility_score": 1, "inheritance_learn_times": 2},
        {"level": 3, "rank_name": "一般", "min_compatibility_score": 10, "inheritance_learn_times": 3},
        {"level": 4, "rank_name": "良", "min_compatibility_score": 20, "inheritance_learn_times": 4},
        {"level": 5, "rank_name": "优", "min_compatibility_score": 30, "inheritance_learn_times": 5},
        {"level": 6, "rank_name": "极", "min_compatibility_score": 45, "inheritance_learn_times": 5},
    ])
    triggers = c_cfg.get("entry_trigger_count_by_compatibility", [
        {"required_compatibility_score": 0, "min_triggered_entries": 2, "max_triggered_entries": 4},
        {"required_compatibility_score": 5, "min_triggered_entries": 3, "max_triggered_entries": 5},
        {"required_compatibility_score": 10, "min_triggered_entries": 4, "max_triggered_entries": 6},
        {"required_compatibility_score": 15, "min_triggered_entries": 4, "max_triggered_entries": 7},
        {"required_compatibility_score": 20, "min_triggered_entries": 4, "max_triggered_entries": 8},
        {"required_compatibility_score": 40, "min_triggered_entries": 5, "max_triggered_entries": 10},
        {"required_compatibility_score": 60, "min_triggered_entries": 5, "max_triggered_entries": 11},
    ])

    cur_level = levels[0]
    next_level = None
    for idx, lv in enumerate(levels):
        if total_compat >= int(lv["min_compatibility_score"]):
            cur_level = lv
            next_level = levels[idx + 1] if idx + 1 < len(levels) else None

    cur_trig = triggers[0]
    for tr in triggers:
        if total_compat >= int(tr["required_compatibility_score"]):
            cur_trig = tr

    learn_times = int(cur_level["inheritance_learn_times"])
    avg_trig = (int(cur_trig["min_triggered_entries"]) + int(cur_trig["max_triggered_entries"])) / 2.0
    expected_total_triggers = learn_times * avg_trig

    # 统计目标角色推荐属性与全部上限/基础属性词条（供展示与供需截断核共用）
    rec_set = set(int(x) for x in (rec_stats or []))
    matched_cap_gain = 0
    total_cap_gain = 0
    matched_stat_gain = 0
    for n in (note1, note2):
        for k_str, v in n.get("cap_bonuses", {}).items():
            k, val = int(k_str), int(v)
            total_cap_gain += val
            if k in rec_set:
                matched_cap_gain += val
        for k_str, v in n.get("stat_bonuses", {}).items():
            k, val = int(k_str), int(v)
            if k in rec_set:
                matched_stat_gain += val

    avg_note_score = (int(note1["score"]) + int(note2["score"])) / 2.0
    tier_offset, compat_tier_note = _calc_compat_tier_offset(total_compat)

    # 顶级剧本因子（东部『经理的超能力』 & 雪原『雪原的历练』）双乘区实证期望
    sp1 = get_note_superpower_info(note1)
    sp2 = get_note_superpower_info(note2)
    if total_compat >= 60:
        compat_sp_mult = 1.05
    elif total_compat >= 40:
        compat_sp_mult = 1.00
    elif total_compat >= 30:
        compat_sp_mult = 0.88
    else:
        compat_sp_mult = (avg_trig / 7.5) * (learn_times / 5.0)
    sp_ev_per_round = (sp1["ev_per_round"] + sp2["ev_per_round"]) * compat_sp_mult
    prio_snow1 = _is_priority_snow_note(note1, sp1.get("kind", ""), core_id=core_id)
    prio_snow2 = _is_priority_snow_note(note2, sp2.get("kind", ""), core_id=core_id)
    snow_exp_count = int(prio_snow1) + int(prio_snow2)
    snow_raw_bonus = (
        (SNOW_COMBAT_STAR_BONUS.get(int(sp1.get("star") or 0), 0.0) if prio_snow1 else 0.0)
        + (SNOW_COMBAT_STAR_BONUS.get(int(sp2.get("star") or 0), 0.0) if prio_snow2 else 0.0)
    )

    # 供需上限截断核（统一终局 Rank 量纲）
    if _sd_ctx is not None:
        sd_ctx = _sd_ctx
    else:
        cobj = char_obj if isinstance(char_obj, dict) else _get_cached_chars_by_id().get(int(core_id), {})
        sd_ctx = _csd.build_supply_demand_context(
            cobj,
            rec_stats=rec_stats,
            archetype=archetype,
            equip_cards=equip_cards,
            pace_prior_tbl=pace_prior_tbl,
            focus_stat_id=focus_stat,
            chapter=chapter,
            enhance_lv=enhance_lv,
        )
    cap_t1, stat_t1 = _csd.extract_note_cap_stat_tuples(note1)
    cap_t2, stat_t2 = _csd.extract_note_cap_stat_tuples(note2)
    sd_ev = _csd.calc_note_cap_and_stat_ev(
        sd_ctx,
        cap_t1,
        stat_t1,
        cap_t2,
        stat_t2,
        total_compat=total_compat,
        expected_triggers=expected_total_triggers,
        sp_ev_per_round=sp_ev_per_round,
    )
    snow_policy = sd_ctx["snow_policy"]
    second_snow_bonus = float(snow_policy["second_snow_bonus"]) if snow_exp_count >= 2 else 0.0
    compat_base_rank = expected_total_triggers * 2.15 + tier_offset
    sp_score_bonus = float(sd_ev["sp_rank"])
    cap_saved_rank = float(sd_ev["cap_saved_rank"])
    stat_rank = float(sd_ev["stat_rank"])
    score_prior_rank = avg_note_score * 0.05
    note_non_cap_rank = compat_base_rank + stat_rank + sp_score_bonus + second_snow_bonus + score_prior_rank
    base_eval_score = note_non_cap_rank + cap_saved_rank

    norm_mode = "combat" if str(plan_mode or "").strip().lower() == "combat" else "score"
    eff_native_pos = normalize_pos_code(native_pos)
    eff_target_pos = normalize_pos_code(target_pos) or eff_native_pos
    is_cross_pos = bool(eff_target_pos and eff_native_pos and eff_target_pos != eff_native_pos)

    pa1 = get_note_position_aptitude(note1, eff_target_pos)
    pa2 = get_note_position_aptitude(note2, eff_target_pos)
    pos_apt_count = int(pa1["has_apt"]) + int(pa2["has_apt"])

    # 契合度对位置适性触发率的温和调节（以 30~39 优档实测为 1.00 基准）
    if total_compat >= 60:
        compat_pos_mult = 1.10
    elif total_compat >= 40:
        compat_pos_mult = 1.06
    elif total_compat >= 30:
        compat_pos_mult = 1.00
    else:
        compat_pos_mult = max(0.30, min(1.00, (avg_trig / 7.0) * (learn_times / 5.0)))

    p1_eff = min(0.95, pa1["trig_prob"] * compat_pos_mult) if pa1["has_apt"] else 0.0
    p2_eff = min(0.95, pa2["trig_prob"] * compat_pos_mult) if pa2["has_apt"] else 0.0
    apt_outcome = calc_position_aptitude_outcome(p1_eff, p2_eff, is_cross_pos=is_cross_pos)

    # 实战模式：按角色属性画像重加权六维面板收益 (0.35 + 1.0 * cw) + 位置适性(*0.55) + #601 技能协同(*2.2)
    # 评分模式（plan_mode="score"）严守位置适性/技能零漂移，均保持 0.0。
    attr_profile = get_char_combat_attr_profile(core_id, rec_stats=rec_stats) if norm_mode == "combat" else None
    skill_duplicate = False
    if norm_mode == "combat" and attr_profile is not None:
        ca1 = calc_note_combat_attr_bonus(note1, attr_profile)
        ca2 = calc_note_combat_attr_bonus(note2, attr_profile)
        sk1 = evaluate_note_skill_synergy(note1, core_id, attr_profile)
        sk2 = evaluate_note_skill_synergy(note2, core_id, attr_profile)
        weights_map = attr_profile.get("weights") or {}
        reweight_delta = 0.0
        for pid in _csd.STAT_IDS:
            cw = float(weights_map.get(pid, 0.10))
            w_combat = 0.35 + 1.0 * cw
            dim_gain = (
                sd_ev["cap_saved_by_dim"][pid]
                + sd_ev["stat_rank_by_dim"][pid]
                + sd_ev["sp_rank_by_dim"][pid]
            )
            reweight_delta += dim_gain * (w_combat - 1.0)
        combat_attr_bonus = round(reweight_delta + float(ca1["white_tilt"]) + float(ca2["white_tilt"]), 1)
        b_sk1 = float(sk1["eval_bonus"])
        b_sk2 = float(sk2["eval_bonus"])
        p1_sk = sk1.get("primary_skill") or {}
        p2_sk = sk2.get("primary_skill") or {}
        if (
            p1_sk
            and p2_sk
            and (
                (int(p1_sk.get("skill_id") or 0) > 0 and int(p1_sk.get("skill_id") or 0) == int(p2_sk.get("skill_id") or 0))
                or (p1_sk.get("name") and p1_sk.get("name") == p2_sk.get("name"))
            )
        ):
            skill_duplicate = True
            # 同一技能整局仅能学习一次，双本携带同名 #601 词条次本按 0.20× 边际递减计价
            if b_sk1 > 0.0 and b_sk2 > 0.0:
                hi_b, lo_b = (b_sk1, b_sk2) if b_sk1 >= b_sk2 else (b_sk2, b_sk1)
                raw_sk_total = hi_b + lo_b * 0.20
            else:
                raw_sk_total = min(b_sk1, b_sk2) if (b_sk1 < 0.0 and b_sk2 < 0.0) else (b_sk1 + b_sk2)
        else:
            raw_sk_total = b_sk1 + b_sk2
        skill_eval_bonus = round(raw_sk_total * 2.2, 1)
    else:
        ca1 = {"eval_bonus": 0.0, "white_tilt": 0.0, "tags": []}
        ca2 = {"eval_bonus": 0.0, "white_tilt": 0.0, "tags": []}
        sk1 = {"known": False, "skills": [], "eval_bonus": 0.0, "primary_skill": None, "passive_synergy": False, "tag": ""}
        sk2 = {"known": False, "skills": [], "eval_bonus": 0.0, "primary_skill": None, "passive_synergy": False, "tag": ""}
        combat_attr_bonus = 0.0
        skill_eval_bonus = 0.0

    use_pos_apt = bool((norm_mode == "combat" or is_cross_pos) and eff_target_pos)
    apt_eval_bonus = round(apt_outcome["apt_eval_bonus"] * 0.55, 1) if use_pos_apt else 0.0
    snow_combat_bonus = round(snow_raw_bonus * compat_sp_mult, 1) if norm_mode == "combat" else 0.0
    base_eval_r = round(base_eval_score, 1)
    raw_combat_total = (
        base_eval_r
        + apt_eval_bonus
        + combat_attr_bonus
        + skill_eval_bonus
        + snow_combat_bonus
    )
    combat_eval_score = round(raw_combat_total, 1)
    eval_score = combat_eval_score if (norm_mode == "combat" or is_cross_pos) else base_eval_r

    return {
        "core_id": core_id,
        "note1": note1,
        "note2": note2,
        "r1": r1,
        "r2": r2,
        "s1": s1,
        "s2": s2,
        "stars1": stars1,
        "stars2": stars2,
        "b1": b1,
        "b2": b2,
        "relation_total": relation_total,
        "harmony_bonus": harmony_bonus,
        "total_compat": total_compat,
        "rank_name": cur_level["rank_name"],
        "level": int(cur_level["level"]),
        "learn_times": learn_times,
        "trig_min": int(cur_trig["min_triggered_entries"]),
        "trig_max": int(cur_trig["max_triggered_entries"]),
        "expected_triggers": round(expected_total_triggers, 1),
        "compat_tier_note": compat_tier_note,
        "next_rank_name": next_level["rank_name"] if next_level else None,
        "next_rank_need": (int(next_level["min_compatibility_score"]) - total_compat) if next_level else 0,
        "avg_note_score": round(avg_note_score, 1),
        "matched_cap_gain": matched_cap_gain,
        "total_cap_gain": total_cap_gain,
        "cap_saved_rank": round(cap_saved_rank, 1),
        "residual_overflow": round(float(sd_ev["residual_overflow"]), 1),
        "dim_saved_detail": sd_ev["dim_saved_detail"],
        "note_non_cap_rank": round(note_non_cap_rank, 1),
        "note_delta_h_by_dim": {int(k): round(float(v), 1) for k, v in sd_ev["delta_h_by_dim"].items()},
        "snow_policy_tier": str(snow_policy.get("tier") or ""),
        "snow_policy_label": str(snow_policy.get("label") or ""),
        "snow_floor": int(snow_policy.get("min_snow_floor") or 0),
        "second_snow_bonus": round(second_snow_bonus, 1),
        "sp_star_1": sp1["star"],
        "sp_star_2": sp2["star"],
        "sp_known_1": sp1["known"],
        "sp_known_2": sp2["known"],
        "sp_kind_1": sp1.get("kind", ""),
        "sp_kind_2": sp2.get("kind", ""),
        "snow_exp_count": snow_exp_count,
        "snow_combat_bonus": snow_combat_bonus,
        "sp_ev_per_round": round(sp_ev_per_round, 1),
        "sp_score_bonus": round(sp_score_bonus, 1),
        "plan_mode": norm_mode,
        "native_pos": eff_native_pos,
        "target_pos": eff_target_pos,
        "is_cross_pos": is_cross_pos,
        "pos_apt_has_1": pa1["has_apt"],
        "pos_apt_has_2": pa2["has_apt"],
        "pos_apt_star_1": pa1["star"],
        "pos_apt_star_2": pa2["star"],
        "pos_apt_known_1": pa1["known"],
        "pos_apt_known_2": pa2["known"],
        "pos_apt_count": pos_apt_count,
        "p_unlock": apt_outcome["p_unlock"],
        "p_purple": apt_outcome["p_purple"],
        "p_gold": apt_outcome["p_gold"],
        "p_rainbow": apt_outcome["p_rainbow"],
        "expected_apt_pct": apt_outcome["expected_apt_pct"],
        "apt_eval_bonus": apt_eval_bonus,
        "combat_attr_bonus": combat_attr_bonus,
        "combat_attr_bonus_1": round(float(ca1["eval_bonus"]), 1),
        "combat_attr_bonus_2": round(float(ca2["eval_bonus"]), 1),
        "combat_attr_tags_1": list(ca1.get("tags") or []),
        "combat_attr_tags_2": list(ca2.get("tags") or []),
        "skill_eval_bonus": skill_eval_bonus,
        "skill_eval_bonus_1": round(float(sk1["eval_bonus"]) * 2.2, 1),
        "skill_eval_bonus_2": round(float(sk2["eval_bonus"]) * 2.2, 1),
        "skill_known_1": bool(sk1["known"]),
        "skill_known_2": bool(sk2["known"]),
        "skill_primary_1": sk1["primary_skill"],
        "skill_primary_2": sk2["primary_skill"],
        "skill_passive_synergy_1": bool(sk1["passive_synergy"]),
        "skill_passive_synergy_2": bool(sk2["passive_synergy"]),
        "skill_duplicate": bool(skill_duplicate),
        "base_eval_score": base_eval_r,
        "combat_eval_score": combat_eval_score,
        "eval_score": eval_score,
    }


NOTE_REVISION_WARNING = (
    "⚠️ 笔记修订避坑：两本修订【仅保留共同拥有的词条】，其余全部纯随机且【星级不叠加】（2★+1★可能降为1★，位置适性也会洗没）！"
    "严禁拿高分/三星词条好笔记修订，仅限两本废笔记赌狗。"
)


def recommend_auto_train_breeders(
    core_id: int,
    chars: dict,
    rel_scores: dict,
    pool: Optional[dict] = None,
    top_k: int = 5,
) -> dict:
    """
    基于社区实测铁律「自动训练不会产出第二位置词条」，结合全量 rel_scores 相性矩阵，
    为目标核心球员 core_id 找出最适合每天自动训练 3 把定向刷 7 阶彩笔记的「原生同位置 + 最高契合度」种马。
    """
    char_obj = chars.get(int(core_id), {})
    best_pos = str(char_obj.get("best_pos") or "").strip()
    pos_code = best_pos.split()[0] if best_pos else ""
    rel_map = rel_scores.get(int(core_id), {})
    owned_ids = set(int(x) for x in (pool or {}).get("owned_actors", []))

    best_own_by_actor: dict[int, dict] = {}
    for n in (pool or {}).get("own_notes", {}).values():
        aid = int(n.get("actor_id", 0))
        sc = int(n.get("score", 0))
        if aid not in best_own_by_actor or sc > int(best_own_by_actor[aid].get("score", 0)):
            best_own_by_actor[aid] = n

    same_pos_candidates = []
    for cid, cinfo in chars.items():
        if int(cid) == int(core_id) or not cinfo.get("released", True):
            continue
        c_pos = str(cinfo.get("best_pos") or "").strip()
        c_code = c_pos.split()[0] if c_pos else ""
        if not pos_code or c_code != pos_code:
            continue
        r_to_core = int(rel_map.get(int(cid), 0))
        r_from_core = int(rel_scores.get(int(cid), {}).get(int(core_id), 0))
        own_note = best_own_by_actor.get(int(cid))
        same_pos_candidates.append({
            "actor_id": int(cid),
            "actor_name": cinfo.get("short_name", str(cid)),
            "show_name": cinfo.get("show_name", cinfo.get("short_name", str(cid))),
            "best_pos": c_pos,
            "rel_to_core": r_to_core,
            "rel_from_core": r_from_core,
            "is_owned": int(cid) in owned_ids,
            "best_own_score": int(own_note.get("score", 0)) if own_note else 0,
            "best_own_rank": int(own_note.get("rank", 0)) if own_note else 0,
            "rec_train": list(cinfo.get("recommend_train") or []),
        })

    same_pos_all = sorted(
        same_pos_candidates,
        key=lambda x: (-x["rel_to_core"], -int(x["is_owned"]), -x["rel_from_core"], x["actor_id"]),
    )
    same_pos_owned = [x for x in same_pos_all if x["is_owned"]]
    return {
        "core_id": int(core_id),
        "core_name": char_obj.get("short_name", f"球员{core_id}"),
        "best_pos": best_pos,
        "pos_code": pos_code,
        "same_pos_owned": same_pos_owned[:top_k],
        "same_pos_all": same_pos_all[:top_k],
        "tip": (
            f"自动训练不出第二位置词条；满级托管每天限 3 把，优先刷原生同位({pos_code or '同位置'})最高契合种马，单卡 8500+ 记录成绩约 5% 出彩且天然免转位！"
        ),
    }


def format_auto_breeder_terminal(core_id: int, chars: dict, rel_scores: dict, pool: Optional[dict] = None) -> str:
    """独立终端报告：自动训练刷彩笔记最佳原生同位种马榜 + 笔记修订避坑提示。"""
    ab = recommend_auto_train_breeders(core_id, chars, rel_scores, pool, top_k=6)
    lines = [
        "=" * 90,
        f"🤖 【自动 3 把刷彩笔记 · 原生同位置最优种马榜】目标核心：{ab['core_name']} (ID:{ab['core_id']} · {ab['best_pos']})",
        f"📌 机制依据：{ab['tip']}",
        "-" * 90,
    ]
    if ab["same_pos_owned"]:
        lines.append("✅ 一、账号已解锁原生同位种马排行（按 rel_scores 严格验算，优先挂机刷彩）：")
        for idx, it in enumerate(ab["same_pos_owned"], 1):
            own_s = (
                f"现有自备 {QUALITY_NAMES.get(it['best_own_rank'], '')} {it['best_own_score']}分"
                if it["best_own_score"] > 0
                else "尚无高分自备"
            )
            lines.append(
                f"  #{idx} 【{it['actor_name']}({it['actor_id']}·{it['best_pos']})】 "
                f"给{ab['core_name']}天生相性 +{it['rel_to_core']} (反向+{it['rel_from_core']}) | 主练:{'/'.join(it['rec_train'])} | {own_s}"
            )
    else:
        lines.append("⚠️ 当前已解锁池中暂无同位置其他已实装球员，请参考下方全图鉴同位榜：")

    lines.append("\n🌐 二、全图鉴原生同位最高契合 Top 6（抽卡/借好友同位彩笔记参考）：")
    for idx, it in enumerate(ab["same_pos_all"], 1):
        mark = "✅已解锁" if it["is_owned"] else "🔒未解锁"
        lines.append(
            f"  #{idx} 【{it['actor_name']}({it['actor_id']}·{it['best_pos']})】[{mark}] "
            f"天生相性 +{it['rel_to_core']} (反向+{it['rel_from_core']}) | 主练:{'/'.join(it['rec_train'])}"
        )
    lines.append(f"\n{NOTE_REVISION_WARNING}")
    lines.append("💡 补充规则：彩位置适性实为 +10%（金位置 +5%）；笔升至 5~6 级后单卡 8500+ 分记录成绩约 5% 概率产出 7 阶彩笔记。")
    lines.append("=" * 90)
    return "\n".join(lines)


_DEFAULT_HARMONY_LEVELS = (
    (0, 1, "无", 1),
    (1, 2, "差", 2),
    (10, 3, "一般", 3),
    (20, 4, "良", 4),
    (30, 5, "优", 5),
    (45, 6, "极", 5),
)
_DEFAULT_ENTRY_TRIGGERS = (
    (0, 2, 4),
    (5, 3, 5),
    (10, 4, 6),
    (15, 4, 7),
    (20, 4, 8),
    (40, 5, 10),
    (60, 5, 11),
)


def _build_note_eval_shared_cache(rules: dict, notes: Optional[list] = None) -> dict:
    """
    单次推荐 / 互哺循环计算生命周期内的纯内存热点缓存（仅在调用栈内存活，不跨调用保留）：
    - 预解析 rules 的相性档位与词条触发区间，并按整数 total_compat 缓存标量乘区；
    - 按笔记预提取 actor_id / score / superpower EV / cap_bonuses / stat_bonuses，避免 O(N^2) 重复解析；
    - 懒缓存 (note, pos) 位置适性与 (p1_eff, p2_eff, is_cross_pos) 伯努利分布结果。
    """
    c_cfg = (rules or {}).get("compatibility_and_learn_times", {})
    raw_levels = c_cfg.get("harmony_levels")
    if raw_levels:
        levels = tuple(
            (int(lv["min_compatibility_score"]), int(lv["level"]), str(lv["rank_name"]), int(lv["inheritance_learn_times"]))
            for lv in raw_levels
        )
    else:
        levels = _DEFAULT_HARMONY_LEVELS

    raw_triggers = c_cfg.get("entry_trigger_count_by_compatibility")
    if raw_triggers:
        triggers = tuple(
            (int(tr["required_compatibility_score"]), int(tr["min_triggered_entries"]), int(tr["max_triggered_entries"]))
            for tr in raw_triggers
        )
    else:
        triggers = _DEFAULT_ENTRY_TRIGGERS

    compat_metrics_cache: dict[int, tuple[float, float, float, float]] = {}

    def _get_compat_metrics(total_compat: int) -> tuple[float, float, float, float]:
        cached = compat_metrics_cache.get(total_compat)
        if cached is not None:
            return cached
        learn_times = levels[0][3]
        for min_sc, _lv, _rname, l_times in levels:
            if total_compat >= min_sc:
                learn_times = l_times
        trig_min, trig_max = triggers[0][1], triggers[0][2]
        for req_sc, t_min, t_max in triggers:
            if total_compat >= req_sc:
                trig_min, trig_max = t_min, t_max
        avg_trig = (trig_min + trig_max) / 2.0
        expected_total_triggers = learn_times * avg_trig

        tier_bonus, _ = _calc_compat_tier_offset(total_compat)
        if total_compat >= 60:
            compat_sp_mult = 1.05
            compat_pos_mult = 1.10
        elif total_compat >= 40:
            compat_sp_mult = 1.00
            compat_pos_mult = 1.06
        elif total_compat >= 30:
            compat_sp_mult = 0.88
            compat_pos_mult = 1.00
        else:
            compat_sp_mult = (avg_trig / 7.5) * (learn_times / 5.0)
            compat_pos_mult = max(0.30, min(1.00, (avg_trig / 7.0) * (learn_times / 5.0)))

        res = (expected_total_triggers, tier_bonus, compat_sp_mult, compat_pos_mult)
        compat_metrics_cache[total_compat] = res
        return res

    note_base_cache: dict[int, tuple] = {}

    def _get_note_base(n: dict) -> tuple:
        nid = id(n)
        cached = note_base_cache.get(nid)
        if cached is not None:
            return cached
        aid = int(n["actor_id"])
        sc = int(n.get("score", 0))
        sp_info = get_note_superpower_info(n)
        sp_ev = float(sp_info["ev_per_round"])
        sp_kind = str(sp_info.get("kind") or "")
        sp_star = int(sp_info.get("star") or 0)
        cap_star_items, stat_star_items = _csd.extract_note_cap_stat_tuples(n)
        t_cap = sum(v for _, v, _ in cap_star_items)
        res = (aid, sc, sp_ev, sp_kind, sp_star, t_cap, cap_star_items, stat_star_items)
        note_base_cache[nid] = res
        return res

    if notes:
        for n in notes:
            if isinstance(n, dict):
                _get_note_base(n)

    pos_apt_cache: dict[tuple[int, str], dict] = {}

    def _get_pos_apt(n: dict, norm_pos: str) -> dict:
        key = (id(n), norm_pos)
        cached = pos_apt_cache.get(key)
        if cached is not None:
            return cached
        pa = get_note_position_aptitude(n, norm_pos)
        pos_apt_cache[key] = pa
        return pa

    apt_outcome_cache: dict[tuple[float, float, bool], dict] = {}

    def _get_apt_outcome(p1_eff: float, p2_eff: float, is_cross_pos: bool) -> dict:
        key = (p1_eff, p2_eff, is_cross_pos)
        cached = apt_outcome_cache.get(key)
        if cached is not None:
            return cached
        out = calc_position_aptitude_outcome(p1_eff, p2_eff, is_cross_pos=is_cross_pos)
        apt_outcome_cache[key] = out
        return out

    return {
        "get_compat_metrics": _get_compat_metrics,
        "get_note_base": _get_note_base,
        "get_pos_apt": _get_pos_apt,
        "get_apt_outcome": _get_apt_outcome,
    }


# 公开别名，供 equipment_advisor.recommend_joint_plan 等外部协作模块安全复用共享缓存
build_note_eval_shared_cache = _build_note_eval_shared_cache


_VALID_BORROW_SCOPES = ("auto", "all", "friend", "guild")


def _get_current_game_day_start_ts() -> float:
    """返回当前游戏日（凌晨 05:00 切日）起点时间戳，用于校验视觉扫描 borrowed_today 时效。"""
    try:
        try:
            from src import daily_tracker as _dt
        except ImportError:
            import daily_tracker as _dt  # type: ignore
        _, day_start, _ = _dt.get_game_day_bounds()
        return float(day_start.timestamp())
    except Exception:
        return 0.0


def load_live_note_borrow_quota(
    logs_dir: Optional[str] = None,
    cache_file: str = "",
    base_dir: Optional[str] = None,
) -> Optional[dict]:
    """
    轻量读取当前游戏日的笔记借用额度（好友 3 / 协会 3 + 今日已借 lender eid 集合）。
    走 daily_tracker 字节偏移增量缓存，热路径 < 1ms；任何异常静默返回 None，不阻塞 HUD。
    """
    try:
        try:
            from src import daily_tracker as _dt
            from src import profile_store as _ps
        except ImportError:
            import daily_tracker as _dt  # type: ignore
            import profile_store as _ps  # type: ignore

        root = base_dir or BASE_DIR
        cf = cache_file or _ps.get_daily_status_path(base_dir=root)
        prog = _dt.get_daily_progress(logs_dir=logs_dir, cache_file=cf, base_dir=root)
        if not isinstance(prog, dict):
            return None
        if not prog.get("logs_found") and not prog.get("has_manual_override"):
            return None
        return prog
    except Exception:
        return None


def normalize_borrow_quota(
    borrow_quota: Optional[dict],
    borrow_scope: str = "auto",
) -> Optional[dict]:
    """
    将外部传入的借用额度（支持 daily_tracker.get_daily_progress() 完整包、
    note_borrow 子包、或简写 {friend_remaining, guild_remaining, borrowed_eids}）
    归一化为统一的内部结构。返回 None 表示不做额度/渠道过滤。
    """
    scope = str(borrow_scope or "auto").strip().lower()
    if scope not in _VALID_BORROW_SCOPES:
        scope = "auto"

    if borrow_quota is None and scope in ("auto", "all"):
        return None

    nb: dict = {}
    day_start_ts = 0.0
    if isinstance(borrow_quota, dict):
        if isinstance(borrow_quota.get("note_borrow"), dict):
            nb = borrow_quota["note_borrow"]
            day_start_ts = float(borrow_quota.get("day_start_ts") or 0.0)
        else:
            nb = borrow_quota
            day_start_ts = float(borrow_quota.get("day_start_ts") or 0.0)

    def _extract_side(side_key: str, default_target: int = 3) -> tuple[Optional[int], Optional[int], int]:
        side_obj = nb.get(side_key)
        rem_val = None
        done_val = None
        target_val = default_target
        if isinstance(side_obj, dict):
            target_val = int(side_obj.get("target") or default_target)
            if side_obj.get("remaining") is not None:
                rem_val = max(0, int(side_obj["remaining"]))
            if side_obj.get("done") is not None:
                done_val = max(0, int(side_obj["done"]))
        else:
            rk = f"{side_key}_remaining"
            dk = f"{side_key}_done"
            tk = f"{side_key}_target"
            if nb.get(tk) is not None:
                target_val = int(nb[tk])
            if nb.get(rk) is not None:
                rem_val = max(0, int(nb[rk]))
            if nb.get(dk) is not None:
                done_val = max(0, int(nb[dk]))
        if rem_val is None and done_val is not None:
            rem_val = max(0, target_val - done_val)
        if done_val is None and rem_val is not None:
            done_val = max(0, target_val - rem_val)
        return rem_val, done_val, target_val

    f_rem, f_done, f_target = _extract_side("friend", 3)
    g_rem, g_done, g_target = _extract_side("guild", 3)

    raw_eids = nb.get("borrowed_eids") or []
    borrowed_eids: set[int] = set()
    for x in raw_eids:
        try:
            xi = int(x)
            if xi > 0:
                borrowed_eids.add(xi)
        except (TypeError, ValueError):
            continue

    if day_start_ts <= 0.0:
        day_start_ts = _get_current_game_day_start_ts()

    has_quota_info = (f_rem is not None) or (g_rem is not None)
    return {
        "scope": scope,
        "has_quota_info": has_quota_info,
        "friend_remaining": f_rem,
        "friend_done": f_done,
        "friend_target": f_target,
        "guild_remaining": g_rem,
        "guild_done": g_done,
        "guild_target": g_target,
        "borrowed_eids": borrowed_eids,
        "day_start_ts": day_start_ts,
    }


def is_note_borrowed_today(
    note: dict,
    borrowed_eids: Optional[set[int]] = None,
    day_start_ts: float = 0.0,
) -> bool:
    """判断单张借用笔记今日是否已被借过（日志实锤 eid 或 当日 05:00 后视觉扫码置灰）。"""
    if not isinstance(note, dict):
        return False
    if borrowed_eids:
        feid = note.get("friend_eid")
        if feid is not None:
            try:
                if int(feid) in borrowed_eids:
                    return True
            except (TypeError, ValueError):
                pass
    if bool(note.get("borrowed_today", False)):
        v_ts = float(note.get("visual_seen_at") or 0.0)
        if day_start_ts > 0.0 and v_ts >= day_start_ts:
            return True
    return False


def get_borrow_source_tag(
    note: dict,
    allowed_sources: Optional[list[str]] = None,
) -> tuple[str, str]:
    """返回借用笔记的渠道短/长标签，如 ('协', '协会') / ('友', '好友') / ('友·协', '好友·协会') / ('', '')。"""
    if not isinstance(note, dict):
        return "", ""
    srcs = _normalize_borrow_sources(note.get("borrow_sources"))
    if not srcs:
        return "", ""
    eff = srcs
    if allowed_sources:
        inter = [s for s in srcs if s in allowed_sources]
        if inter:
            eff = inter
    has_f = "friend" in eff
    has_g = "guild" in eff
    if has_f and has_g:
        return "友·协", "好友·协会"
    if has_g:
        return "协", "协会"
    if has_f:
        return "友", "好友"
    return "", ""


def recommend_notes_for_character(
    core_id: int,
    chars: dict,
    rules: dict,
    rel_scores: dict,
    pool: dict,
    plan_mode: str = "score",
    target_pos: str = "",
    _shared_cache: Optional[dict] = None,
    borrow_quota: Optional[dict] = None,
    borrow_scope: str = "auto",
    *,
    archetype: Optional[str] = None,
    equip_cards: Optional[list] = None,
    focus_stat: Any = None,
    pace_prior_tbl: Optional[dict] = None,
    enhance_lv: Optional[int] = None,
    chapter: int = 6,
    _sd_ctx: Optional[dict] = None,
) -> dict:
    """为指定球员生成「1自备+1借用（支持按当前可借好友/协会渠道筛选）」、「2纯自备」及「助战列表定向淘金」三大最优方案。"""
    char_obj = chars.get(int(core_id), {"id": core_id, "short_name": f"球员{core_id}", "recommend_base_attr": []})
    rec_stats = get_char_rec_stat_ids(char_obj)
    min_rank = int(pool.get("min_kept_rank", 5))
    norm_mode = "combat" if str(plan_mode or "").strip().lower() == "combat" else "score"
    native_pos = normalize_pos_code(char_obj.get("best_pos") or "")
    eff_target_pos = normalize_pos_code(target_pos) or native_pos
    is_cross_pos = bool(eff_target_pos and native_pos and eff_target_pos != native_pos)
    use_pos_apt = bool((norm_mode == "combat" or is_cross_pos) and eff_target_pos)

    sd_ctx = _sd_ctx if _sd_ctx is not None else _csd.build_supply_demand_context(
        char_obj,
        rec_stats=rec_stats,
        archetype=archetype,
        equip_cards=equip_cards,
        pace_prior_tbl=pace_prior_tbl,
        focus_stat_id=focus_stat,
        chapter=chapter,
        enhance_lv=enhance_lv,
    )
    snow_policy = sd_ctx["snow_policy"]
    snow_floor = int(snow_policy.get("min_snow_floor") or 0)
    second_snow_bonus_val = float(snow_policy.get("second_snow_bonus") or 0.0)

    shared_cache = _shared_cache if _shared_cache is not None else _build_note_eval_shared_cache(rules)
    get_compat_metrics = shared_cache["get_compat_metrics"]
    get_note_base = shared_cache["get_note_base"]
    get_pos_apt = shared_cache["get_pos_apt"]
    get_apt_outcome = shared_cache["get_apt_outcome"]

    # 6 阶红及以上『雪原的历练』笔记豁免 min_kept_rank（例如玩家调高至 7 阶彩过滤时仍保留红雪原）；5 阶金及以下无技能不豁免
    own_list = [
        n for n in pool.get("own_notes", {}).values()
        if int(n.get("rank", 0)) >= min_rank or _is_priority_snow_note(n, get_note_base(n)[3])
    ]
    if len(own_list) < 2:
        own_list = list(pool.get("own_notes", {}).values())

    raw_borrow_list = list(pool.get("borrowed_notes", {}).values())
    friend_pool_count = sum(1 for n in raw_borrow_list if "friend" in _normalize_borrow_sources(n.get("borrow_sources")))
    guild_pool_count = sum(1 for n in raw_borrow_list if "guild" in _normalize_borrow_sources(n.get("borrow_sources")))

    q_norm = normalize_borrow_quota(borrow_quota, borrow_scope=borrow_scope)
    eff_scope = q_norm["scope"] if q_norm else (str(borrow_scope or "auto").strip().lower() if str(borrow_scope or "").strip().lower() in _VALID_BORROW_SCOPES else "auto")
    allowed_sources: list[str] = ["friend", "guild"]
    avail_status = "all"
    excluded_by_quota = 0
    excluded_by_today = 0
    empty_reason = ""
    filter_active = False

    if q_norm is None or eff_scope == "all":
        borrow_list = raw_borrow_list
        avail_status = "all"
    else:
        filter_active = True
        f_rem = q_norm["friend_remaining"]
        g_rem = q_norm["guild_remaining"]
        borrowed_eids = q_norm["borrowed_eids"]
        day_start_ts = q_norm["day_start_ts"]

        if eff_scope == "guild":
            allowed_sources = ["guild"]
            avail_status = "manual_guild"
        elif eff_scope == "friend":
            allowed_sources = ["friend"]
            avail_status = "manual_friend"
        else:
            # auto 模式：根据今日好友/协会剩余额度自动判定可借渠道
            f_ok = (f_rem is None) or (f_rem > 0)
            g_ok = (g_rem is None) or (g_rem > 0)
            if f_ok and g_ok:
                allowed_sources = ["friend", "guild"]
                avail_status = "both"
            elif (not f_ok) and g_ok:
                allowed_sources = ["guild"]
                avail_status = "guild_only"
            elif f_ok and (not g_ok):
                allowed_sources = ["friend"]
                avail_status = "friend_only"
            else:
                allowed_sources = []
                avail_status = "exhausted"

        if not allowed_sources:
            borrow_list = []
            excluded_by_quota = len(raw_borrow_list)
            empty_reason = "exhausted"
        else:
            filtered_borrow: list[dict] = []
            require_strict_source = (len(allowed_sources) == 1)
            allowed_set = set(allowed_sources)
            for n in raw_borrow_list:
                if require_strict_source:
                    srcs = _normalize_borrow_sources(n.get("borrow_sources"))
                    if not (set(srcs) & allowed_set):
                        excluded_by_quota += 1
                        continue
                if is_note_borrowed_today(n, borrowed_eids, day_start_ts=day_start_ts):
                    excluded_by_today += 1
                    continue
                filtered_borrow.append(n)
            borrow_list = filtered_borrow
            if not borrow_list:
                if len(raw_borrow_list) == 0:
                    empty_reason = "empty_pool"
                elif excluded_by_today > 0 and (len(raw_borrow_list) - excluded_by_quota) > 0:
                    empty_reason = "all_borrowed_today"
                elif allowed_sources == ["guild"]:
                    empty_reason = "no_guild_notes"
                elif allowed_sources == ["friend"]:
                    empty_reason = "no_friend_notes"
                else:
                    empty_reason = "empty_pool"

    borrow_availability = {
        "active": filter_active,
        "scope": eff_scope,
        "status": avail_status,
        "allowed_sources": list(allowed_sources),
        "friend_remaining": q_norm["friend_remaining"] if q_norm else None,
        "friend_done": q_norm["friend_done"] if q_norm else None,
        "friend_target": q_norm["friend_target"] if q_norm else 3,
        "guild_remaining": q_norm["guild_remaining"] if q_norm else None,
        "guild_done": q_norm["guild_done"] if q_norm else None,
        "guild_target": q_norm["guild_target"] if q_norm else 3,
        "borrowed_eids_count": len(q_norm["borrowed_eids"]) if q_norm else 0,
        "raw_borrow_count": len(raw_borrow_list),
        "eligible_borrow_count": len(borrow_list),
        "friend_pool_count": friend_pool_count,
        "guild_pool_count": guild_pool_count,
        "excluded_by_quota_count": excluded_by_quota,
        "excluded_by_today_count": excluded_by_today,
        "empty_reason": empty_reason,
    }

    # 数学等价无损剪枝：
    # - 评分模式下每张笔记的非线性相性贡献仅取决于 (actor_id, harmony_bonus)；
    # - 实战模式下额外纳入目标位置适性桶 pos_bucket (-1=无 / 0=正面未知星 / 1..3=实锤星级)，
    #   避免大笔记池下带目标位置适性的好友/自备笔记被同角色无适性高分卡提前误杀。
    rec_set = set(int(x) for x in (rec_stats or []))
    combat_attr_prof = get_char_combat_attr_profile(core_id, rec_stats=rec_stats, char_obj=char_obj) if norm_mode == "combat" else None
    eval_attr_prof = get_char_combat_attr_profile(core_id, rec_stats=rec_stats) if norm_mode == "combat" else None
    rel_map = rel_scores.get(int(core_id), {})
    use_pos_bucket = use_pos_apt

    # 单张笔记对当前 core_id 的预计算缓存，剪枝与后续两两组合评估共用（O(N) 而非 O(N^2)）
    core_note_cache: dict[int, tuple] = {}

    def _get_core_note_info(n: dict) -> tuple:
        nid = id(n)
        cached = core_note_cache.get(nid)
        if cached is not None:
            return cached
        aid, sc, sp_ev, sp_kind, sp_star, t_cap, cap_star_items, stat_star_items = get_note_base(n)
        r_val = 0 if aid == core_id else int(rel_map.get(aid, 0))
        h_bonus = calc_harmony_bonus(get_note_harmony_stars(n, core_id))
        m_cap = 0
        if cap_star_items and rec_set:
            for k, val, _st in cap_star_items:
                if k in rec_set:
                    m_cap += val
        m_stat = 0
        if stat_star_items and rec_set:
            for k, val, _st in stat_star_items:
                if k in rec_set:
                    m_stat += val
        if use_pos_apt:
            pa = get_pos_apt(n, eff_target_pos) if eff_target_pos else {"has_apt": False, "known": False, "star": None, "trig_prob": 0.0}
            pa_has = bool(pa["has_apt"])
            pa_trig = float(pa["trig_prob"]) if pa_has else 0.0
            if not pa_has:
                p_bkt = -1
            elif pa["known"] and pa["star"]:
                p_bkt = int(pa["star"])
            else:
                p_bkt = 0
            if eval_attr_prof is not None:
                ca_res = calc_note_combat_attr_bonus(n, eval_attr_prof)
                ca_wt = float(ca_res["white_tilt"])
                ca_b = float(ca_res["eval_bonus"])
                sk_res = evaluate_note_skill_synergy(n, core_id, eval_attr_prof)
                sk_b = float(sk_res["eval_bonus"])
                p_sk = sk_res.get("primary_skill") or {}
                sk_has = bool(p_sk)
                sk_id = int(p_sk.get("skill_id") or 0) if sk_has else 0
                sk_name = p_sk.get("name") or "" if sk_has else ""
            else:
                ca_wt = 0.0
                ca_b = 0.0
                sk_b = 0.0
                sk_has = False
                sk_id = 0
                sk_name = ""
            res = (
                n, aid, r_val, h_bonus, sc, t_cap, m_cap, m_stat, sp_ev, sp_kind, sp_star,
                cap_star_items, stat_star_items,
                pa_has, pa_trig, p_bkt, ca_wt, sk_b, sk_has, sk_id, sk_name, ca_b,
            )
        else:
            res = (
                n, aid, r_val, h_bonus, sc, t_cap, m_cap, m_stat, sp_ev, sp_kind, sp_star,
                cap_star_items, stat_star_items,
            )
        core_note_cache[nid] = res
        return res

    def _prune_by_actor_star(notes: list, keep_per_bucket: int = 4) -> list:
        if len(notes) <= 12:
            return notes
        buckets: dict[tuple, list[tuple[float, float, int, int, dict]]] = {}
        same_prof = (combat_attr_prof is eval_attr_prof)
        for n in notes:
            info = _get_core_note_info(n)
            aid = info[1]
            h_bonus = info[3]
            sc = info[4]
            sp_ev = info[8]
            sp_kind = info[9]
            sp_star = info[10]
            cap_star_items = info[11]
            stat_star_items = info[12]
            is_snow = 1 if _is_priority_snow_note(n, sp_kind, core_id=core_id) else 0
            cap_ev, top_cap_dim = _csd.calc_single_note_cap_marginal_ev(sd_ctx, cap_star_items)
            stat_ev = sum(
                val * (1.0 + _csd.NOTE_SETTLE_ROUNDS_AVG * _csd.NOTE_CAP_STAR_TRIG_PROB.get(st, 0.688)) * 0.5
                for _pid, val, st in stat_star_items
            )
            q_val = sc * 0.025 + cap_ev + stat_ev + sp_ev * _csd.NOTE_SETTLE_ROUNDS_AVG * 0.5 * 0.85
            if norm_mode == "combat":
                if is_snow:
                    q_val += SNOW_COMBAT_STAR_BONUS.get(sp_star, 0.0)
                if combat_attr_prof is not None:
                    if same_prof:
                        q_val += info[21] + info[17] * 2.2
                    else:
                        q_val += float(calc_note_combat_attr_bonus(n, combat_attr_prof)["eval_bonus"])
                        q_val += float(evaluate_note_skill_synergy(n, core_id, combat_attr_prof)["eval_bonus"]) * 2.2
            # 将 is_snow 纳入分桶键，保证同角色红/彩雪原笔记独立保留；桶内额外保护高上限救回卡防误杀
            if use_pos_bucket:
                bkey = (aid, h_bonus, info[15], is_snow)
            else:
                bkey = (aid, h_bonus, is_snow)
            buckets.setdefault(bkey, []).append((q_val, cap_ev, top_cap_dim, sc, n))
        pruned: list = []
        for items in buckets.values():
            if len(items) <= keep_per_bucket:
                pruned.extend(x[4] for x in items)
                continue
            items_by_q = sorted(items, key=lambda x: (x[0], x[3]), reverse=True)
            chosen: list = list(items_by_q[:keep_per_bucket])
            chosen_ids = {id(x[4]) for x in chosen}
            # 对桶内按高压维度上限救回最高的卡额外保留最多 2 名，严防高压/偏科上限笔记被剪枝误杀
            cap_specialists = sorted((x for x in items if x[1] >= 25.0), key=lambda x: (x[1], x[0], x[3]), reverse=True)
            added_cap = 0
            for x in cap_specialists:
                if id(x[4]) not in chosen_ids:
                    chosen.append(x)
                    chosen_ids.add(id(x[4]))
                    added_cap += 1
                    if added_cap >= 2:
                        break
            pruned.extend(x[4] for x in chosen)
        return pruned

    own_cand = _prune_by_actor_star(own_list, keep_per_bucket=4)
    borrow_cand = _prune_by_actor_star(borrow_list, keep_per_bucket=4)

    own_infos = [_get_core_note_info(n) for n in own_cand]
    borrow_infos = [_get_core_note_info(n) for n in borrow_cand]

    def _note_uid(n: dict) -> str:
        return str(n.get("note_id") or n.get("id") or f"{n.get('actor_id')}_{n.get('score')}_{n.get('rank')}")

    def _combo_pair_key(cb: dict) -> tuple[str, str]:
        return tuple(sorted((_note_uid(cb["note1"]), _note_uid(cb["note2"]))))

    def _pair_key_raw(n1: dict, n2: dict) -> tuple[str, str]:
        u1, u2 = _note_uid(n1), _note_uid(n2)
        return (u1, u2) if u1 <= u2 else (u2, u1)

    def _select_and_materialize_score(pair_infos: list[tuple[tuple, tuple]], top_k: int = 5) -> list[dict]:
        if not pair_infos:
            return []
        scored: list[tuple[int, float, int, float, int, dict, dict]] = []
        for idx, (p1, p2) in enumerate(pair_infos):
            total_compat = p1[2] + p2[2] + p1[3] + p2[3]
            exp_trig, tier_bonus, sp_mult, _ = get_compat_metrics(total_compat)
            avg_sc = (p1[4] + p2[4]) / 2.0
            sp_ev_r = (p1[8] + p2[8]) * sp_mult
            snow_cnt = (
                int(_is_priority_snow_note(p1[0], p1[9], core_id=core_id))
                + int(_is_priority_snow_note(p2[0], p2[9], core_id=core_id))
            )
            snow_tier = min(snow_cnt, snow_floor)
            sec_snow = second_snow_bonus_val if snow_cnt >= 2 else 0.0
            sd_ev = _csd.calc_note_cap_and_stat_ev(
                sd_ctx,
                p1[11],
                p1[12],
                p2[11],
                p2[12],
                total_compat=total_compat,
                expected_triggers=exp_trig,
                sp_ev_per_round=sp_ev_r,
            )
            base_ev = (
                exp_trig * 2.15
                + tier_bonus
                + float(sd_ev["cap_saved_rank"])
                + float(sd_ev["stat_rank"])
                + float(sd_ev["sp_rank"])
                + sec_snow
                + avg_sc * 0.05
            )
            scored.append((-snow_tier, -round(base_ev, 1), -total_compat, -round(avg_sc, 1), idx, p1[0], p2[0]))
        scored.sort()
        selected: list[dict] = []
        for _, _, _, _, _, n1, n2 in scored[:top_k]:
            ev = evaluate_compatibility(
                core_id, n1, n2, rel_scores, rules, rec_stats,
                plan_mode=norm_mode, target_pos=eff_target_pos, native_pos=native_pos,
                _sd_ctx=sd_ctx,
            )
            ev["is_max_rainbow_alt"] = False
            ev["delta_vs_score_top1"] = None
            selected.append(ev)
        return selected

    def _select_and_materialize_combat(pair_infos: list[tuple[tuple, tuple]], top_k: int = 5) -> list[dict]:
        if not pair_infos:
            return []
        # 元素：(combat_ev_r, base_ev_r, total_compat, avg_note_score_r, pos_apt_count, p_rainbow, combat_ev_r, n1, n2, snow_tier, can_unlock_pos)
        records: list[tuple[float, float, int, float, int, float, float, dict, dict, int, bool]] = []
        has_target_pos = bool(eff_target_pos)
        weights_map = (eval_attr_prof.get("weights") or {}) if eval_attr_prof is not None else {}
        for p1, p2 in pair_infos:
            total_compat = p1[2] + p2[2] + p1[3] + p2[3]
            exp_trig, tier_bonus, sp_mult, pos_mult = get_compat_metrics(total_compat)
            avg_sc = (p1[4] + p2[4]) / 2.0
            sp_ev_r = (p1[8] + p2[8]) * sp_mult
            prio_s1 = _is_priority_snow_note(p1[0], p1[9], core_id=core_id)
            prio_s2 = _is_priority_snow_note(p2[0], p2[9], core_id=core_id)
            snow_cnt = int(prio_s1) + int(prio_s2)
            snow_tier = min(snow_cnt, snow_floor)
            sec_snow = second_snow_bonus_val if snow_cnt >= 2 else 0.0
            snow_raw_b = (
                (SNOW_COMBAT_STAR_BONUS.get(p1[10], 0.0) if prio_s1 else 0.0)
                + (SNOW_COMBAT_STAR_BONUS.get(p2[10], 0.0) if prio_s2 else 0.0)
            )
            snow_combat_b = round(snow_raw_b * sp_mult, 1) if norm_mode == "combat" else 0.0
            sd_ev = _csd.calc_note_cap_and_stat_ev(
                sd_ctx,
                p1[11],
                p1[12],
                p2[11],
                p2[12],
                total_compat=total_compat,
                expected_triggers=exp_trig,
                sp_ev_per_round=sp_ev_r,
            )
            base_ev = (
                exp_trig * 2.15
                + tier_bonus
                + float(sd_ev["cap_saved_rank"])
                + float(sd_ev["stat_rank"])
                + float(sd_ev["sp_rank"])
                + sec_snow
                + avg_sc * 0.05
            )
            base_ev_r = round(base_ev, 1)
            pa_has1, pa_trig1 = p1[13], p1[14]
            pa_has2, pa_trig2 = p2[13], p2[14]
            pos_apt_cnt = int(pa_has1) + int(pa_has2)
            can_unlock_pos = (not is_cross_pos) or (pos_apt_cnt > 0)
            p1_eff = min(0.95, pa_trig1 * pos_mult) if pa_has1 else 0.0
            p2_eff = min(0.95, pa_trig2 * pos_mult) if pa_has2 else 0.0
            apt_out = get_apt_outcome(p1_eff, p2_eff, is_cross_pos)
            apt_eval_b = round(apt_out["apt_eval_bonus"] * 0.55, 1) if has_target_pos else 0.0

            if eval_attr_prof is not None:
                reweight_delta = 0.0
                for pid in _csd.STAT_IDS:
                    cw = float(weights_map.get(pid, 0.10))
                    w_combat = 0.35 + 1.0 * cw
                    dim_gain = (
                        sd_ev["cap_saved_by_dim"][pid]
                        + sd_ev["stat_rank_by_dim"][pid]
                        + sd_ev["sp_rank_by_dim"][pid]
                    )
                    reweight_delta += dim_gain * (w_combat - 1.0)
                combat_attr_bonus = round(reweight_delta + p1[16] + p2[16], 1)
            else:
                combat_attr_bonus = 0.0

            sk1_b, sk2_b = p1[17], p2[17]
            if (
                p1[18]
                and p2[18]
                and ((p1[19] > 0 and p1[19] == p2[19]) or (p1[20] and p1[20] == p2[20]))
            ):
                if sk1_b > 0.0 and sk2_b > 0.0:
                    hi_b, lo_b = (sk1_b, sk2_b) if sk1_b >= sk2_b else (sk2_b, sk1_b)
                    raw_sk_total = hi_b + lo_b * 0.20
                else:
                    raw_sk_total = min(sk1_b, sk2_b) if (sk1_b < 0.0 and sk2_b < 0.0) else (sk1_b + sk2_b)
            else:
                raw_sk_total = sk1_b + sk2_b
            skill_eval_bonus = round(raw_sk_total * 2.2, 1)

            combat_ev_r = round(
                base_ev_r
                + apt_eval_b
                + combat_attr_bonus
                + skill_eval_bonus
                + snow_combat_b,
                1,
            )
            avg_sc_r = round(avg_sc, 1)
            records.append((
                combat_ev_r, base_ev_r, total_compat, avg_sc_r,
                pos_apt_cnt, apt_out["p_rainbow"], combat_ev_r,
                p1[0], p2[0], snow_tier, can_unlock_pos,
            ))

        # 先求 score_top1（尊重自适应 snow_tier），再按「跨位解锁护栏 > 自适应雪原保底 > 实战综合分」稳定排序
        score_top1_rec = max(records, key=lambda x: (x[9], x[1], x[2], x[3]))
        records.sort(key=lambda x: (-int(x[10]), -x[9], -x[0], -x[2], -x[3]))
        sel_recs = list(records[:top_k])
        rainbow_alt_key: Optional[tuple[str, str]] = None

        if not is_cross_pos and has_target_pos:
            top3_has_dual = any(r[4] >= 2 for r in sel_recs[:3])
            if not top3_has_dual:
                floor_base = float(score_top1_rec[1]) - 320.0
                dual_cands = [
                    r for r in records
                    if r[4] >= 2
                    and (r[2] >= 20 or float(r[1]) >= floor_base)
                    and float(r[1]) >= floor_base - 80.0
                ]
                if dual_cands:
                    best_dual = max(dual_cands, key=lambda x: (x[9], x[5], x[6], x[1]))
                    dual_key = _pair_key_raw(best_dual[7], best_dual[8])
                    rainbow_alt_key = dual_key
                    existing_idx = next(
                        (i for i, r in enumerate(sel_recs) if _pair_key_raw(r[7], r[8]) == dual_key),
                        None,
                    )
                    if existing_idx is None:
                        if len(sel_recs) >= top_k:
                            sel_recs[-1] = best_dual
                        else:
                            sel_recs.append(best_dual)

        score_top1 = evaluate_compatibility(
            core_id, score_top1_rec[7], score_top1_rec[8], rel_scores, rules, rec_stats,
            plan_mode=norm_mode, target_pos=eff_target_pos, native_pos=native_pos,
            _sd_ctx=sd_ctx,
        )
        score_top1_key = _combo_pair_key(score_top1)

        selected: list[dict] = []
        for r in sel_recs:
            if _pair_key_raw(r[7], r[8]) == score_top1_key and r[7] is score_top1_rec[7] and r[8] is score_top1_rec[8]:
                ev = dict(score_top1)
            else:
                ev = evaluate_compatibility(
                    core_id, r[7], r[8], rel_scores, rules, rec_stats,
                    plan_mode=norm_mode, target_pos=eff_target_pos, native_pos=native_pos,
                    _sd_ctx=sd_ctx,
                )
            cur_key = _combo_pair_key(ev)
            ev["is_max_rainbow_alt"] = bool(rainbow_alt_key is not None and cur_key == rainbow_alt_key)
            is_same = (cur_key == score_top1_key)
            base_d = round(float(ev["base_eval_score"]) - float(score_top1["base_eval_score"]), 1)
            apt_d = round(float(ev["apt_eval_bonus"]) - float(score_top1["apt_eval_bonus"]), 1)
            attr_d = round(float(ev.get("combat_attr_bonus") or 0.0) - float(score_top1.get("combat_attr_bonus") or 0.0), 1)
            skill_d = round(float(ev.get("skill_eval_bonus") or 0.0) - float(score_top1.get("skill_eval_bonus") or 0.0), 1)
            snow_d = round(float(ev.get("snow_combat_bonus") or 0.0) - float(score_top1.get("snow_combat_bonus") or 0.0), 1)
            net_d = round(base_d + apt_d + attr_d + skill_d + snow_d, 1)
            ev["delta_vs_score_top1"] = {
                "is_same_as_score_top1": is_same,
                "base_delta": base_d,
                "apt_delta": apt_d,
                "attr_delta": attr_d,
                "skill_delta": skill_d,
                "net_delta": net_d,
                "score_top1_eval": score_top1["base_eval_score"],
            }
            selected.append(ev)
        return selected

    _select_combos = _select_and_materialize_combat if (norm_mode == "combat" or is_cross_pos) else _select_and_materialize_score

    # 1. 纯自备组合 (2 Own Notes，且两本笔记原主人不可相同)
    pure_own_pairs = [
        (own_infos[i], own_infos[j])
        for i in range(len(own_infos))
        for j in range(i + 1, len(own_infos))
        if own_infos[i][1] != own_infos[j][1]
    ]
    pure_own_top = _select_combos(pure_own_pairs, top_k=5)

    # 2. 1自备 + 1已知好友借用组合
    borrow_pairs = [
        (p1, pb)
        for p1 in own_infos
        for pb in borrow_infos
        if p1[1] != pb[1]
    ]
    borrow_top = _select_combos(borrow_pairs, top_k=5)

    # 2.5 同名同分撞车区分短标（仅存顶层映射，零侵入 combo 字典结构以保快/慢路径零漂移）
    own_disambig_map = _build_note_disambig_tag_map(own_list)
    borrow_disambig_map = _build_note_disambig_tag_map(raw_borrow_list)

    # 3. 助战淘金指南：固定手头最契合的 1 本自备笔记（优先红/彩非同名雪原笔记），推荐去好友/社团列表里搜哪几位高相性球员
    best_single_own = None
    best_single_val = (-1, -1.0)
    for n1 in own_list:
        info1 = _get_core_note_info(n1)
        is_snow1 = 1 if _is_priority_snow_note(n1, info1[9], core_id=core_id) else 0
        v = (is_snow1, (info1[2] + info1[3]) * 15 + info1[4] * 0.2)
        if v > best_single_val:
            best_single_val = v
            best_single_own = n1

    scout_targets = []
    if best_single_own:
        own_info = _get_core_note_info(best_single_own)
        own_aid = own_info[1]
        own_contrib = own_info[2] + own_info[3]
        candidates = []
        for cid, cinfo in chars.items():
            if cid in (core_id, own_aid):
                continue
            if not cinfo.get("released", True):
                continue
            r_score = int(rel_map.get(cid, 0))
            candidates.append((r_score, cid, cinfo["short_name"]))
        candidates.sort(reverse=True)
        for r_score, cid, cname in candidates[:4]:
            base_total = own_contrib + r_score
            scout_targets.append({
                "actor_id": cid,
                "actor_name": cname,
                "rel_score": r_score,
                "own_note_actor": best_single_own["actor_name"],
                "own_note_score": best_single_own["score"],
                "own_contrib": own_contrib,
                "total_0star": base_total,
                "total_2star": base_total + 5,
                "total_3star": base_total + 10,
            })

    auto_breeders = recommend_auto_train_breeders(core_id, chars, rel_scores, pool, top_k=5)

    # 4. 全图鉴通用高相性双搭档参考（严格经 evaluate_compatibility 实算，供空笔记池冷启动优雅降级与规划器参考）
    is_empty_pool = (len(own_list) == 0 and len(raw_borrow_list) == 0)
    released_partners = []
    for cid, cinfo in chars.items():
        if int(cid) == int(core_id):
            continue
        if not cinfo.get("released", True):
            continue
        r_score = int(rel_map.get(int(cid), 0))
        released_partners.append((r_score, int(cid), cinfo))
    released_partners.sort(key=lambda x: (-x[0], x[1]))
    top_partners = released_partners[:10]
    generic_rank_items = []
    for i in range(len(top_partners)):
        r1, cid1, cinfo1 = top_partners[i]
        for j in range(i + 1, len(top_partners)):
            r2, cid2, cinfo2 = top_partners[j]
            tc = r1 + r2
            exp_trig, tier_bonus, _, _ = get_compat_metrics(tc)
            ev_r = round(exp_trig * 2.15 + tier_bonus, 1)
            generic_rank_items.append((-tc, -ev_r, cid1, cid2, cinfo1, cinfo2))
    generic_rank_items.sort()
    generic_combos = []
    for _, _, cid1, cid2, cinfo1, cinfo2 in generic_rank_items[:5]:
        v_n1 = {
            "actor_id": cid1,
            "actor_name": cinfo1.get("short_name") or str(cid1),
            "rank": 0,
            "score": 0,
            "harmony_targets": {},
            "cap_bonuses": {},
            "stat_bonuses": {},
        }
        v_n2 = {
            "actor_id": cid2,
            "actor_name": cinfo2.get("short_name") or str(cid2),
            "rank": 0,
            "score": 0,
            "harmony_targets": {},
            "cap_bonuses": {},
            "stat_bonuses": {},
        }
        generic_combos.append(
            evaluate_compatibility(core_id, v_n1, v_n2, rel_scores, rules, rec_stats, _sd_ctx=sd_ctx)
        )

    ov_summary = _csd.calc_equip_cap_overflow_summary(sd_ctx)
    return {
        "character": char_obj,
        "rec_stats": rec_stats,
        "rec_stats_str": "/".join(STAT_NAMES.get(int(s), str(s)) for s in rec_stats),
        "own_count": len(own_list),
        "borrow_count": len(borrow_list),
        "raw_borrow_count": len(raw_borrow_list),
        "borrow_availability": borrow_availability,
        "is_empty_pool": is_empty_pool,
        "plan_mode": norm_mode,
        "native_pos": native_pos,
        "target_pos": eff_target_pos,
        "is_cross_pos": is_cross_pos,
        "supply_demand_meta": {
            "chapter": sd_ctx["chapter"],
            "archetype": sd_ctx["archetype"],
            "raw_total": sd_ctx["raw_total"],
            "pace_source": sd_ctx["pace_source"],
            "enhance_lv": sd_ctx["enhance_lv"],
            "snow_policy_tier": str(snow_policy.get("tier") or ""),
            "snow_policy_label": str(snow_policy.get("label") or ""),
            "snow_floor": snow_floor,
            "focus_stat_id": sd_ctx["focus_stat_id"],
            "focus_stat_name": sd_ctx["focus_stat_name"],
            "overflow_dims": [d["stat_name"] for d in ov_summary["overflow_dims"][:3]],
        },
        "borrow_combos": borrow_top,
        "pure_own_combos": pure_own_top,
        "own_disambig_tags": own_disambig_map,
        "borrow_disambig_tags": borrow_disambig_map,
        "generic_combos": generic_combos[:5],
        "scout_targets": scout_targets,
        "auto_breeders": auto_breeders,
        "revision_warning": NOTE_REVISION_WARNING,
    }


def recommend_joint_plan(
    core_id: int,
    *,
    note_pool: Optional[dict] = None,
    chars: Optional[dict] = None,
    rules: Optional[dict] = None,
    rel_scores: Optional[dict] = None,
    plan_mode: str = "score",
    equip_mode: str = "score",
    target_pos: str = "",
    focus_stat: Any = None,
    borrow_quota: Optional[dict] = None,
    borrow_scope: str = "auto",
    pace_prior_tbl: Optional[dict] = None,
    archetype: Optional[str] = None,
    enhance_lv: Optional[int] = None,
    chapter: int = 6,
    runs: Optional[list] = None,
    hud_cfg: Optional[dict] = None,
    force_reload: bool = False,
    candidate_loadouts: Optional[dict[str, list[dict]]] = None,
) -> dict:
    """
    器材 × 笔记守恒联合寻优统一入口（遵循严格单向 DAG：note_advisor -> equipment_advisor -> cap_supply_demand）：
      Joint_Net = equip_base_power + note_non_cap_rank - residual_overflow(H_equip + ΔH_notes)
    严守联合寻优守恒铁律（绝不同时加 cap_saved_rank 又减 residual_overflow）。
    """
    try:
        import equipment_advisor as eq_adv
    except ImportError:  # pragma: no cover
        from src import equipment_advisor as eq_adv

    if chars is None or rules is None or rel_scores is None:
        st_chars, st_rules, st_rels = load_static_db()[:3]
        chars = chars if chars is not None else st_chars
        rules = rules if rules is not None else st_rules
        rel_scores = rel_scores if rel_scores is not None else st_rels
    eff_note_pool = note_pool if note_pool is not None else load_note_pool()

    equip_res = eq_adv.recommend_equipments_for_character(
        core_id,
        force_reload=force_reload,
        mode=equip_mode,
        focus_stat=focus_stat,
        note_pool=eff_note_pool,
        pace_prior_tbl=pace_prior_tbl,
        archetype=archetype,
        enhance_lv=enhance_lv,
        chapter=chapter,
        runs=runs,
        hud_cfg=hud_cfg,
    )
    char_obj = chars.get(int(core_id)) or equip_res.get("character") or {"id": int(core_id)}
    focus_stat_id = _csd.normalize_stat_id(focus_stat)
    eff_arch = equip_res.get("archetype") or _csd.infer_char_archetype(char_obj, runs=runs, hud_cfg=hud_cfg, chapter=chapter)
    eff_elv = equip_res.get("enhance_lv")

    if candidate_loadouts is not None:
        raw_cands = list(candidate_loadouts.items())
    else:
        raw_cands = [
            ("owned", equip_res.get("owned_loadout") or []),
            ("owned_pvp", equip_res.get("owned_pvp_loadout") or []),
            ("pvp_22", equip_res.get("pvp_22_loadout") or []),
            ("pvp_31", equip_res.get("pvp_31_loadout") or []),
        ]

    seen_sigs: set[tuple[int, ...]] = set()
    shared_cache = build_note_eval_shared_cache(rules)
    evaluated: list[dict] = []

    for cand_key, loadout in raw_cands:
        if not loadout:
            continue
        sig = tuple(sorted(
            int((x.get("equip") or x).get("id") or 0)
            for x in loadout if isinstance(x, dict)
        ))
        if sig in seen_sigs and candidate_loadouts is None:
            continue
        seen_sigs.add(sig)

        sd_ctx = _csd.build_supply_demand_context(
            char_obj,
            archetype=eff_arch,
            equip_cards=loadout,
            pace_prior_tbl=pace_prior_tbl,
            focus_stat_id=focus_stat_id,
            chapter=chapter,
            enhance_lv=eff_elv,
        )
        note_adv = recommend_notes_for_character(
            core_id,
            chars,
            rules,
            rel_scores,
            eff_note_pool,
            plan_mode=plan_mode,
            target_pos=target_pos,
            _shared_cache=shared_cache,
            borrow_quota=borrow_quota,
            borrow_scope=borrow_scope,
            _sd_ctx=sd_ctx,
        )
        top_combo = (
            (note_adv.get("borrow_combos") or [None])[0]
            or (note_adv.get("pure_own_combos") or [None])[0]
        )
        equip_base_power = eq_adv.calc_equip_loadout_base_power_rank(loadout, char_obj)
        if top_combo is not None:
            note_non_cap_rank = float(top_combo.get("note_non_cap_rank") or 0.0)
            if plan_mode == "combat":
                note_non_cap_rank += (
                    float(top_combo.get("apt_eval_bonus") or 0.0)
                    + float(top_combo.get("combat_attr_bonus") or 0.0)
                    + float(top_combo.get("skill_eval_bonus") or 0.0)
                    + float(top_combo.get("snow_combat_bonus") or 0.0)
                )
            note_delta_h = {int(k): float(v) for k, v in (top_combo.get("note_delta_h_by_dim") or {}).items()}
        else:
            note_non_cap_rank = 0.0
            note_delta_h = {}

        joint_net_rank = _csd.calc_joint_net_rank(
            equip_base_power, note_non_cap_rank, sd_ctx, note_delta_h
        )
        cap_summary = _csd.calc_equip_cap_overflow_summary(sd_ctx, note_delta_h=note_delta_h)
        evaluated.append({
            "key": cand_key,
            "loadout": loadout,
            "note_advice": note_adv,
            "top_combo": top_combo,
            "equip_base_power": round(equip_base_power, 1),
            "note_non_cap_rank": round(note_non_cap_rank, 1),
            "residual_overflow": float(cap_summary["total_residual_overflow"]),
            "joint_net_rank": round(joint_net_rank, 1),
            "cap_check": cap_summary,
        })

    evaluated.sort(key=lambda x: -x["joint_net_rank"])
    best = evaluated[0] if evaluated else None
    return {
        "core_id": int(core_id),
        "archetype": eff_arch,
        "enhance_lv": eff_elv,
        "best_candidate_key": best["key"] if best else "",
        "best_loadout": best["loadout"] if best else (equip_res.get("owned_loadout") or []),
        "best_joint_net_rank": best["joint_net_rank"] if best else 0.0,
        "best_cap_check": best["cap_check"] if best else equip_res.get("cap_check", {}),
        "candidates": [
            {
                "key": c["key"],
                "equip_base_power": c["equip_base_power"],
                "note_non_cap_rank": c["note_non_cap_rank"],
                "residual_overflow": c["residual_overflow"],
                "joint_net_rank": c["joint_net_rank"],
                "cap_check": c["cap_check"],
            }
            for c in evaluated
        ],
        "equipments": equip_res,
        "notes": best["note_advice"] if best else None,
    }


def format_character_note_advice_terminal(adv: dict) -> str:
    """生成终端高亮显示的「开局选人 · 最优笔记配对参谋」报告。"""
    c = adv["character"]
    cname = c.get("show_name") or c.get("short_name")
    pos = c.get("best_pos", "")
    rec_stats = adv["rec_stats"]
    rec_str = adv["rec_stats_str"]
    is_cross_pos = bool(adv.get("is_cross_pos", False))
    target_pos_code = str(adv.get("target_pos") or "").strip().upper()
    cross_hdr = f" → 转练 {target_pos_code} {SAME_POS_CN_NAMES.get(target_pos_code, '')}" if is_cross_pos else ""

    lines = [
        "=" * 88,
        f"📒 【开局选人 · 笔记最优配对参谋】目标球员：{cname} (ID:{c['id']} · {pos}{cross_hdr}) | 核心主属性：{rec_str}",
        "-" * 88,
    ]

    def _fmt_cross_header(cb: dict) -> str:
        if not is_cross_pos:
            return ""
        pu = int(round(float(cb.get("p_unlock") or 0.0) * 100))
        pp = int(round(float(cb.get("p_purple") or 0.0) * 100))
        if int(cb.get("pos_apt_count") or 0) <= 0 or pu <= 0:
            return f" | ⚠️无{target_pos_code}适性"
        return f" | 🔓{target_pos_code}解锁{pu}%·紫{pp}%"

    def _fmt_sp_header(cb: dict) -> str:
        if not (cb.get("sp_known_1") or cb.get("sp_known_2")):
            return ""
        k1 = str(cb.get("sp_kind_1") or "")
        k2 = str(cb.get("sp_kind_2") or "")
        s1 = f"{cb['sp_star_1']}★" if cb.get("sp_known_1") else "?"
        s2 = f"{cb['sp_star_2']}★" if cb.get("sp_known_2") else "?"
        kinds = {k for k in (k1, k2) if k}
        if kinds == {"snow_exp"}:
            return f" | ❄️雪原 {s1}+{s2}"
        if kinds == {"superpower", "snow_exp"}:
            p1 = f"{'❄️雪原' if k1 == 'snow_exp' else '✨超能力'}{s1}"
            p2 = f"{'❄️雪原' if k2 == 'snow_exp' else '✨超能力'}{s2}"
            return f" | {p1}+{p2}"
        return f" | ✨超能力 {s1}+{s2}"

    ba = adv.get("borrow_availability") or {}
    ba_status = str(ba.get("status") or "all")
    ba_allowed = list(ba.get("allowed_sources") or [])

    if adv["borrow_combos"]:
        if ba_status == "guild_only":
            g_rem = ba.get("guild_remaining")
            g_txt = f"剩{g_rem}次" if g_rem is not None else "可用"
            lines.append(f"🔥 一、当前可借方案（好友次数已用完 · 已自动切换协会池，协会{g_txt}）：")
        elif ba_status == "friend_only":
            f_rem = ba.get("friend_remaining")
            f_txt = f"剩{f_rem}次" if f_rem is not None else "可用"
            lines.append(f"🔥 一、当前可借方案（协会次数已用完 · 仅推好友池，好友{f_txt}）：")
        elif ba_status == "manual_guild":
            lines.append("🔥 一、协会借用方案（1自备 + 1协会助战）：")
        elif ba_status == "manual_friend":
            lines.append("🔥 一、好友借用方案（1自备 + 1好友助战）：")
        else:
            lines.append("🔥 一、顶配借用方案（1自备 + 1已记录助战，冲高分首选）：")
        for idx, cb in enumerate(adv["borrow_combos"][:3], 1):
            n1, nb = cb["note1"], cb["note2"]
            h1 = f"专属契合{format_harmony_stars_text(cb.get('stars1') or cb.get('s1'))}(+{cb['b1']})" if cb.get("b1") else "专属契合+0"
            h2 = f"专属契合{format_harmony_stars_text(cb.get('stars2') or cb.get('s2'))}(+{cb['b2']})" if cb.get("b2") else "专属契合+0"
            hl1 = format_note_highlights(n1, rec_stats)
            hl2 = format_note_highlights(nb, rec_stats)
            mark = "👑 首选" if idx == 1 else f"#{idx} 备选"
            tier_note = f" | {cb['compat_tier_note']}" if cb.get("compat_tier_note") else ""
            sp_note = _fmt_sp_header(cb)
            cross_note = _fmt_cross_header(cb)
            lines.append(
                f"  {mark} 👉 【契合 {cb['total_compat']}分 · {cb['rank_name']}(Lv.{cb['level']}) | {cb['learn_times']}次学习 × 单次{cb['trig_min']}~{cb['trig_max']}词条 (期望{cb['expected_triggers']}条){cross_note}{sp_note}{tier_note}】"
            )
            lines.append(
                f"     ├─ 📗 自备：{n1['actor_name']} ({QUALITY_NAMES.get(n1['rank'], '')} {n1['score']}分 | 关系+{cb['r1']} {h1}) ➔ {hl1}"
            )
            _term_fr = str(nb.get("friend") or "助战").strip() or "助战"
            if _is_nickname_fp(_term_fr):
                _term_fr = "待识名"
            _, _src_long = get_borrow_source_tag(nb, ba_allowed if ba_allowed else None)
            _src_prefix = _src_long or "助战"
            lines.append(
                f"     └─ 🤝 借用：{nb['actor_name']} [{_src_prefix}:{_term_fr}] ({QUALITY_NAMES.get(nb['rank'], '')} {nb['score']}分 | 关系+{cb['r2']} {h2}) ➔ {hl2}"
            )
    elif ba.get("active") and ba.get("empty_reason"):
        er = ba.get("empty_reason")
        if er == "exhausted":
            lines.append("ℹ️ 一、今日借用次数已用完（好友 0/3 · 协会 0/3），以下自动优先推荐纯自备方案。")
        elif er == "no_guild_notes":
            g_rem = ba.get("guild_remaining")
            g_txt = f"（剩 {g_rem} 次）" if g_rem is not None else ""
            lines.append(f"ℹ️ 一、好友次数已用完，协会仍有次数{g_txt}，但当前尚未收录协会笔记（在协会助战列表扫码一次即可自动推荐）。")
        elif er == "no_friend_notes":
            lines.append("ℹ️ 一、协会次数已用完，当前尚未收录可用的好友笔记。")
        elif er == "all_borrowed_today":
            lines.append("ℹ️ 一、当前可借渠道里已收录的助战笔记今日均已借过，以下优先推荐纯自备方案。")

    if adv["pure_own_combos"]:
        lines.append("\n💎 二、纯自备省额度方案（2本自备笔记，不耗每日3次借用额度）：")
        for idx, cb in enumerate(adv["pure_own_combos"][:3], 1):
            n1, n2 = cb["note1"], cb["note2"]
            h1 = f"专属契合{format_harmony_stars_text(cb.get('stars1') or cb.get('s1'))}(+{cb['b1']})" if cb.get("b1") else "专属契合+0"
            h2 = f"专属契合{format_harmony_stars_text(cb.get('stars2') or cb.get('s2'))}(+{cb['b2']})" if cb.get("b2") else "专属契合+0"
            hl1 = format_note_highlights(n1, rec_stats)
            hl2 = format_note_highlights(n2, rec_stats)
            mark = "⭐ 首选" if idx == 1 else f"#{idx} 备选"
            tier_note = f" | {cb['compat_tier_note']}" if cb.get("compat_tier_note") else ""
            sp_note = _fmt_sp_header(cb)
            cross_note = _fmt_cross_header(cb)
            lines.append(
                f"  {mark} 👉 【契合 {cb['total_compat']}分 · {cb['rank_name']}(Lv.{cb['level']}) | {cb['learn_times']}次学习 × 单次{cb['trig_min']}~{cb['trig_max']}词条 (期望{cb['expected_triggers']}条){cross_note}{sp_note}{tier_note}】"
            )
            lines.append(
                f"     ├─ 📗 自备1：{n1['actor_name']} ({QUALITY_NAMES.get(n1['rank'], '')} {n1['score']}分 | 关系+{cb['r1']} {h1}) ➔ {hl1}"
            )
            lines.append(
                f"     └─ 📘 自备2：{n2['actor_name']} ({QUALITY_NAMES.get(n2['rank'], '')} {n2['score']}分 | 关系+{cb['r2']} {h2}) ➔ {hl2}"
            )

    if adv["scout_targets"]:
        st0 = adv["scout_targets"][0]
        scout_str = " / ".join(
            f"搜【{st['actor_name']}】(关系+{st['rel_score']} ➔ 0★即{st['total_0star']}分, 2★达{st['total_2star']}分)"
            for st in adv["scout_targets"][:3]
        )
        lines.append(
            f"\n🔍 三、去助战列表淘金：固定自备【{st0['own_note_actor']}({st0['own_note_score']}分, 贡献+{st0['own_contrib']})】时，优先 {scout_str}"
        )

    ab = adv.get("auto_breeders") or {}
    ab_owned = ab.get("same_pos_owned") or []
    ab_all = ab.get("same_pos_all") or []
    if ab_owned or ab_all:
        lines.append(f"\n🤖 四、自动训练 3 把刷彩笔记最佳种马（原生同位 {ab.get('pos_code', '')} · 自动训练不出第二位置词条，免洗转位）：")
        if ab_owned:
            own_s = " / ".join(
                f"【{x['actor_name']}】(关系+{x['rel_to_core']}"
                + (f", 现有{x['best_own_score']}分)" if x["best_own_score"] > 0 else ", 尚缺高分)")
                for x in ab_owned[:4]
            )
            lines.append(f"  ✅ 已解锁首选：{own_s}")
        if ab_all:
            all_s = " / ".join(
                f"{x['actor_name']}(+{x['rel_to_core']}{'·已拥有' if x['is_owned'] else '·未解锁'})"
                for x in ab_all[:4]
            )
            lines.append(f"  🌐 全图鉴同位榜：{all_s}")
        lines.append("  💡 实操节奏：笔 5~6 级后单卡 8500+ 记录成绩约 5% 出 7 阶彩；40~59 分词条期望完全一致(5~10条)，勿为凑 45 虚分牺牲主属性上限。")

    lines.append(f"\n{adv.get('revision_warning', NOTE_REVISION_WARNING)}")
    lines.append("=" * 88)
    return "\n".join(lines)


_POS_STICKER_SHORT_MAP = {
    "PG": "控卫★",
    "SG": "分卫★",
    "SF": "小前★",
    "PF": "大前★",
    "C": "中锋★",
}


def _extract_note_disambig_features(note: dict) -> tuple[str, str, str, str]:
    """提取单本笔记在游戏列表卡面上最易肉眼辨识的 4 维短特征：(剧本星级, 主属性, 上限词条, 位置贴纸/特条)。"""
    if not isinstance(note, dict):
        return ("", "", "", "")

    # 1. 剧本因子 / 星级（最醒目大贴纸）
    scenario_feat = ""
    sp_info = get_note_superpower_info(note)
    if sp_info.get("known") and int(sp_info.get("star") or 0) > 0:
        st = int(sp_info["star"])
        scenario_feat = f"雪原{st}★" if sp_info.get("kind") == "snow_exp" else f"超能力{st}★"
    else:
        for se in (note.get("special_entries") or []):
            if not isinstance(se, dict):
                continue
            nm = str(se.get("name") or "").strip()
            if not nm or nm in ("技能", "经理的超能力"):
                continue
            tp = int(se.get("type") or 0)
            st = int(se.get("star") or 0)
            if tp in (101, 102, 103, 104) and st > 0:
                short_nm = nm[:3]
                scenario_feat = f"{short_nm}{st}★"
                break

    # 2. 主属性词条（列表卡面第 1 行，如「意识+63」「弹跳+71」）
    stat_feat = ""
    stat_b = {int(k): int(v) for k, v in (note.get("stat_bonuses") or {}).items() if int(v or 0) > 0}
    if stat_b:
        sid, val = max(stat_b.items(), key=lambda kv: (kv[1], -kv[0]))
        stat_feat = f"{STAT_NAMES.get(sid, str(sid))}+{val}"

    # 3. 上限词条（列表卡面第 2 行，如「防限+138」）
    cap_feat = ""
    cap_b = {int(k): int(v) for k, v in (note.get("cap_bonuses") or {}).items() if int(v or 0) > 0}
    if cap_b:
        sid, val = max(cap_b.items(), key=lambda kv: (kv[1], -kv[0]))
        cap_feat = f"{STAT_NAMES.get(sid, str(sid))[:1]}限+{val}"

    # 4. 位置适性贴纸 / 高星特条
    pos_feat = ""
    ps = str(note.get("position_sticker") or "").strip().upper()
    if ps:
        pos_feat = _POS_STICKER_SHORT_MAP.get(ps, f"{ps}★")
    else:
        for se in (note.get("special_entries") or []):
            if not isinstance(se, dict):
                continue
            if int(se.get("entry_id") or 0) in SUPERPOWER_ENTRY_IDS or _is_snow_exp_entry(se):
                continue
            nm = str(se.get("name") or "").strip()
            if nm and nm not in ("技能", "经理的超能力"):
                st = int(se.get("star") or 0)
                pos_feat = f"{nm[:4]}{st}★" if st > 0 else nm[:4]
                break

    return (scenario_feat, stat_feat, cap_feat, pos_feat)


def _build_note_disambig_tag_map(notes: list[dict]) -> dict[int, str]:
    """
    检测同池内同名同分（相同 actor_id + score）的笔记撞车；
    仅对确实发生撞车且特征不同的笔记生成最短唯一区分标签（常态零噪音）。
    返回 `{id(note): short_tag}`。
    """
    buckets: dict[tuple[int, int], list[dict]] = {}
    for n in (notes or []):
        if not isinstance(n, dict):
            continue
        aid = int(n.get("actor_id") or 0)
        sc = int(n.get("score") or 0)
        if aid <= 0 or sc <= 0:
            continue
        buckets.setdefault((aid, sc), []).append(n)

    result: dict[int, str] = {}
    for group in buckets.values():
        if len(group) < 2:
            continue
        feats = [_extract_note_disambig_features(n) for n in group]
        # 若同桶内所有笔记的 4 维特征完全一致（重复记录），不输出冗余标签
        if len(set(feats)) < 2:
            continue
        for i, n in enumerate(group):
            fi = feats[i]
            peers = [feats[j] for j in range(len(group)) if j != i and feats[j] != fi]
            if not peers:
                continue
            chosen = ""
            # 优先单维唯一区分（剧本星级 > 主属性 > 上限 > 位置/特条）
            for d in range(4):
                cand = fi[d]
                if cand and all(p[d] != cand for p in peers):
                    chosen = cand
                    break
            # 单维不足以唯一区分时，取能唯一区分的两维短组合
            if not chosen:
                for d1 in range(4):
                    if not fi[d1]:
                        continue
                    for d2 in range(d1 + 1, 4):
                        if not fi[d2]:
                            continue
                        if all((p[d1], p[d2]) != (fi[d1], fi[d2]) for p in peers):
                            chosen = f"{fi[d1]}·{fi[d2]}"
                            break
                    if chosen:
                        break
            # 兜底：取能区分最多 peer 的首个非空特征
            if not chosen:
                best_d = max(
                    (d for d in range(4) if fi[d]),
                    key=lambda d: (sum(1 for p in peers if p[d] != fi[d]), -d),
                    default=None,
                )
                if best_d is not None:
                    chosen = fi[best_d]
            if chosen:
                result[id(n)] = chosen
    return result


def _format_combo_superpower_tag(note1: dict, note2: dict) -> str:
    """将双本笔记的顶级剧本因子（经理的超能力 / 雪原的历练）星级浓缩为极简标签（如「超能力 3★+2★」「雪原 3★+2★」「超能力3★+雪原2★」）。"""
    items: list[tuple[str, int]] = []
    for n in (note1, note2):
        if not isinstance(n, dict):
            continue
        info = get_note_superpower_info(n)
        st = int(info.get("star") or 0) if info.get("known") else 0
        if st > 0:
            kind = str(info.get("kind") or "superpower")
            items.append((kind, st))
    if not items:
        return ""
    if len(items) == 1:
        k, st = items[0]
        lbl = "雪原" if k == "snow_exp" else "超能力"
        return f"{lbl} {st}★"
    (k1, s1), (k2, s2) = items[0], items[1]
    if k1 == k2:
        lbl = "雪原" if k1 == "snow_exp" else "超能力"
        return f"{lbl} {s1}★+{s2}★"
    l1 = "雪原" if k1 == "snow_exp" else "超能力"
    l2 = "雪原" if k2 == "snow_exp" else "超能力"
    return f"{l1}{s1}★+{l2}{s2}★"


def format_character_note_advice_hud_markup(adv: dict, scan_status_line: str = "") -> str:
    """
    生成用于选人配装悬浮卡片的极简 A 版 Pango Markup 富文本，
    同时写入结构化 `adv['pregame_card']` 供跨平台抗锯齿漫画贴纸卡直接渲染。
    """
    c = adv["character"]
    char_id = int(c.get("id", 0) or 0)
    char_name = str(c.get("short_name") or "").strip()
    raw_pos = str(c.get("best_pos") or "").strip()
    pos_parts = raw_pos.split()
    native_pos_code = normalize_pos_code(adv.get("native_pos") or (pos_parts[0] if pos_parts else ""))
    target_pos_code = normalize_pos_code(adv.get("target_pos") or "") or native_pos_code
    is_cross_pos = bool(adv.get("is_cross_pos") and native_pos_code and target_pos_code and target_pos_code != native_pos_code)
    if is_cross_pos:
        pos_code = f"{native_pos_code}→{target_pos_code}"
        pos_cn = f"转{SAME_POS_CN_NAMES.get(target_pos_code, target_pos_code)}"
    else:
        pos_code = pos_parts[0] if pos_parts else native_pos_code
        pos_cn = pos_parts[1] if len(pos_parts) > 1 else SAME_POS_CN_NAMES.get(native_pos_code, "")

    def _build_cross_apt_tag(combo: dict) -> tuple[str, int, int, int]:
        if not is_cross_pos:
            return ("", 0, 0, 0)
        cnt = int(combo.get("pos_apt_count") or 0)
        p_unlock = int(round(float(combo.get("p_unlock") or 0.0) * 100))
        p_purple = int(round(float(combo.get("p_purple") or 0.0) * 100))
        if cnt <= 0 or p_unlock <= 0:
            return ("无适性", 0, 0, 0)
        if p_purple >= 15:
            return (f"解锁{p_unlock}%·紫{p_purple}%", p_unlock, p_purple, cnt)
        return (f"解锁{p_unlock}%", p_unlock, p_purple, cnt)

    lines: list[str] = []
    card_rows: list[dict] = []
    note_hint = ""
    ba = adv.get("borrow_availability") or {}
    ba_status = str(ba.get("status") or "all")
    ba_allowed = list(ba.get("allowed_sources") or [])

    own_disambig = adv.get("own_disambig_tags") or {}
    borrow_disambig = adv.get("borrow_disambig_tags") or {}

    if adv.get("borrow_combos"):
        cb = adv["borrow_combos"][0]
        n1, nb = cb["note1"], cb["note2"]
        compat = int(cb.get("total_compat") or 0)
        rank_nm = str(cb.get("rank_name") or "")
        badge_tone = "orange" if compat >= 35 else "green"
        badge_color = "#E03A12" if compat >= 35 else "#047857"
        friend_raw = str(nb.get("friend") or "").strip()
        if not friend_raw or friend_raw == "助战":
            friend_disp = ""
        elif _is_nickname_fp(friend_raw):
            friend_disp = "待识名"
        else:
            friend_disp = friend_raw
        sp_tag = _format_combo_superpower_tag(n1, nb)
        apt_tag, p_unlock_pct, p_purple_pct, pos_apt_cnt = _build_cross_apt_tag(cb)
        if apt_tag:
            sp_tag = f"{apt_tag} · {sp_tag}" if sp_tag else apt_tag

        src_short, src_long = get_borrow_source_tag(nb, ba_allowed if ba_allowed else None)
        if src_short == "协":
            badge_prefix = "协借"
        elif src_short == "友":
            badge_prefix = "友借"
        elif src_short == "友·协":
            badge_prefix = "友协借"
        else:
            badge_prefix = "借"

        left_tag = str(cb.get("disambig_tag_1") or own_disambig.get(id(n1), "") or "").strip()
        right_tag = str(cb.get("disambig_tag_2") or borrow_disambig.get(id(nb), "") or "").strip()
        left_tag_mk = f"<span foreground='#0369A1' weight='bold'>·{html.escape(left_tag)}</span>" if left_tag else ""
        right_tag_mk = f"<span foreground='#0369A1' weight='bold'>·{html.escape(right_tag)}</span>" if right_tag else ""
        src_disp = "好友/协会" if src_long == "好友·协会" else src_long
        src_fg = "#B45309" if src_short == "协" else "#047857"
        if src_disp and friend_disp:
            friend_mk = (
                f"<span foreground='#526585'>（</span>"
                f"<span foreground='{src_fg}' weight='bold'>{html.escape(src_disp)}</span>"
                f"<span foreground='#526585'>·{html.escape(friend_disp)}）</span>"
            )
        elif src_disp:
            friend_mk = (
                f"<span foreground='#526585'>（</span>"
                f"<span foreground='{src_fg}' weight='bold'>{html.escape(src_disp)}</span>"
                f"<span foreground='#526585'>）</span>"
            )
        elif friend_disp:
            friend_mk = f"<span foreground='#526585'>（{html.escape(friend_disp)}）</span>"
        else:
            friend_mk = ""
        sp_mk = f"   <span size='small' foreground='#7C3AED' weight='bold'>{html.escape(sp_tag)}</span>" if sp_tag else ""
        lines.append(
            f"<span weight='bold' foreground='{badge_color}'>★ {badge_prefix} {compat}·{html.escape(rank_nm)}</span>  "
            f"<span foreground='#101B33'><b>{html.escape(str(n1['actor_name']))}</b>"
            f"<span foreground='#64748B'> {int(n1.get('score') or 0)}</span>{left_tag_mk}"
            f" + <span foreground='#047857' weight='bold'>借</span>"
            f"<b>{html.escape(str(nb['actor_name']))}</b>"
            f"<span foreground='#64748B'> {int(nb.get('score') or 0)}</span>{right_tag_mk}{friend_mk}</span>{sp_mk}"
        )
        card_rows.append({
            "kind": "borrow",
            "primary": True,
            "badge_text": f"{badge_prefix} {compat}·{rank_nm}",
            "badge_tone": badge_tone,
            "left_name": str(n1.get("actor_name") or ""),
            "left_score": int(n1.get("score") or 0),
            "left_tag": left_tag,
            "right_name": str(nb.get("actor_name") or ""),
            "right_score": int(nb.get("score") or 0),
            "right_tag": right_tag,
            "right_is_borrow": True,
            "borrow_source": src_short,
            "borrow_source_long": src_long,
            "friend": friend_disp,
            "superpower": sp_tag,
            "apt_tag": apt_tag,
            "p_unlock": p_unlock_pct,
            "p_purple": p_purple_pct,
            "pos_apt_count": pos_apt_cnt,
        })
        if ba_status == "guild_only":
            g_rem = ba.get("guild_remaining")
            g_txt = f"协会剩 {g_rem} 次" if g_rem is not None else "仅协会可借"
            note_hint = f"好友次数已用完 · 已自动推荐协会笔记（{g_txt}）"
        elif ba_status == "friend_only":
            f_rem = ba.get("friend_remaining")
            f_txt = f"好友剩 {f_rem} 次" if f_rem is not None else "仅好友可借"
            note_hint = f"协会次数已用完 · 已自动推荐好友笔记（{f_txt}）"

    if adv.get("pure_own_combos"):
        cb = adv["pure_own_combos"][0]
        n1, n2 = cb["note1"], cb["note2"]
        compat = int(cb.get("total_compat") or 0)
        rank_nm = str(cb.get("rank_name") or "")
        is_primary = not card_rows
        sp_tag = _format_combo_superpower_tag(n1, n2)
        apt_tag, p_unlock_pct, p_purple_pct, pos_apt_cnt = _build_cross_apt_tag(cb)
        if apt_tag:
            sp_tag = f"{apt_tag} · {sp_tag}" if sp_tag else apt_tag
        left_tag = str(cb.get("disambig_tag_1") or own_disambig.get(id(n1), "") or "").strip()
        right_tag = str(cb.get("disambig_tag_2") or own_disambig.get(id(n2), "") or "").strip()
        left_tag_mk = f"<span foreground='#0369A1' weight='bold'>·{html.escape(left_tag)}</span>" if left_tag else ""
        right_tag_mk = f"<span foreground='#0369A1' weight='bold'>·{html.escape(right_tag)}</span>" if right_tag else ""
        sp_mk = f"   <span size='small' foreground='#7C3AED' weight='bold'>{html.escape(sp_tag)}</span>" if sp_tag else ""
        if is_primary:
            badge_tone = "orange" if compat >= 35 else "blue"
            badge_color = "#E03A12" if compat >= 35 else "#1B5BFF"
            lines.append(
                f"<span weight='bold' foreground='{badge_color}'>★ 自 {compat}·{html.escape(rank_nm)}</span>  "
                f"<span foreground='#101B33'><b>{html.escape(str(n1['actor_name']))}</b>"
                f"<span foreground='#64748B'> {int(n1.get('score') or 0)}</span>{left_tag_mk}"
                f" + <b>{html.escape(str(n2['actor_name']))}</b>"
                f"<span foreground='#64748B'> {int(n2.get('score') or 0)}</span>{right_tag_mk}</span>{sp_mk}"
            )
        else:
            badge_tone = "soft_blue"
            lines.append(
                f"<span weight='bold' foreground='#1D4ED8'>◆ 自 {compat}·{html.escape(rank_nm)}</span>  "
                f"<span foreground='#334155'>{html.escape(str(n1['actor_name']))}"
                f"<span foreground='#64748B'> {int(n1.get('score') or 0)}</span>{left_tag_mk}"
                f" + {html.escape(str(n2['actor_name']))}"
                f"<span foreground='#64748B'> {int(n2.get('score') or 0)}</span>{right_tag_mk}</span>{sp_mk}"
            )
        card_rows.append({
            "kind": "own",
            "primary": is_primary,
            "badge_text": f"自 {compat}·{rank_nm}",
            "badge_tone": badge_tone,
            "left_name": str(n1.get("actor_name") or ""),
            "left_score": int(n1.get("score") or 0),
            "left_tag": left_tag,
            "right_name": str(n2.get("actor_name") or ""),
            "right_score": int(n2.get("score") or 0),
            "right_tag": right_tag,
            "right_is_borrow": False,
            "friend": "",
            "superpower": sp_tag,
            "apt_tag": apt_tag,
            "p_unlock": p_unlock_pct,
            "p_purple": p_purple_pct,
            "pos_apt_count": pos_apt_cnt,
        })
        if is_primary and ba.get("active") and not note_hint:
            er = str(ba.get("empty_reason") or "")
            if er == "exhausted":
                note_hint = "今日借用次数已用完（友0·协0） · 已优先展示纯自备"
            elif er == "no_guild_notes":
                g_rem = ba.get("guild_remaining")
                g_txt = f"剩 {g_rem} 次" if g_rem is not None else "有次数"
                note_hint = f"好友已用完 · 协会{g_txt}（扫一次协会笔记即可自动推荐）"
            elif er == "no_friend_notes":
                f_rem = ba.get("friend_remaining")
                f_txt = f"剩 {f_rem} 次" if f_rem is not None else "有次数"
                note_hint = f"协会已用完 · 好友{f_txt}（暂无收录好友笔记）"
            elif er == "all_borrowed_today":
                note_hint = "当前可借池内已录笔记今日均已借过 · 已优先展示纯自备"

    if is_cross_pos and card_rows and not note_hint:
        if all(int(r.get("pos_apt_count") or 0) <= 0 for r in card_rows):
            t_cn = SAME_POS_CN_NAMES.get(target_pos_code, target_pos_code)
            note_hint = f"笔记池暂无{t_cn}适性词条 · 已按最高强度兜底（右键胶囊复原原生）"
        else:
            note_hint = "点位置胶囊切位 · 右键秒回原生"

    if note_hint and lines:
        lines.append(f"<span size='small' foreground='#64748B'>▸ {html.escape(note_hint)}</span>")

    if not lines:
        gen_combos = adv.get("generic_combos") or []
        if gen_combos:
            cb0 = gen_combos[0]
            n1, n2 = cb0["note1"], cb0["note2"]
            compat0 = int(cb0.get("total_compat") or 0)
            rank0 = str(cb0.get("rank_name") or "")
            lines.append(
                f"<span weight='bold' foreground='#E03A12'>★ 通用推荐 {compat0}·{html.escape(rank0)}</span>  "
                f"<span foreground='#101B33'><b>{html.escape(str(n1['actor_name']))}</b> + <b>{html.escape(str(n2['actor_name']))}</b></span>"
            )
            card_rows.append({
                "kind": "generic",
                "primary": True,
                "badge_text": f"推荐 {compat0}·{rank0}",
                "badge_tone": "orange" if compat0 >= 35 else "blue",
                "left_name": str(n1.get("actor_name") or ""),
                "left_score": 0,
                "right_name": str(n2.get("actor_name") or ""),
                "right_score": 0,
                "right_is_borrow": False,
                "friend": "",
                "superpower": "",
            })
            if len(gen_combos) > 1:
                cb1 = gen_combos[1]
                m1, m2 = cb1["note1"], cb1["note2"]
                compat1 = int(cb1.get("total_compat") or 0)
                rank1 = str(cb1.get("rank_name") or "")
                lines.append(
                    f"<span weight='bold' foreground='#1D4ED8'>◆ 备选 {compat1}·{html.escape(rank1)}</span>  "
                    f"<span foreground='#334155'>{html.escape(str(m1['actor_name']))} + {html.escape(str(m2['actor_name']))}</span>"
                )
                card_rows.append({
                    "kind": "generic_alt",
                    "primary": False,
                    "badge_text": f"备选 {compat1}·{rank1}",
                    "badge_tone": "soft_blue",
                    "left_name": str(m1.get("actor_name") or ""),
                    "left_score": 0,
                    "right_name": str(m2.get("actor_name") or ""),
                    "right_score": 0,
                    "right_is_borrow": False,
                    "friend": "",
                    "superpower": "",
                })
        rec_str = str(adv.get("rec_stats_str") or "主练属性")
        note_hint = f"暂未同步个人笔记池 · 优先选带「{rec_str}」上限的高分笔记"
        lines.append(f"<span size='small' foreground='#64748B'>▸ {html.escape(note_hint)}</span>")

    # 嵌入实机校准版本命器材 5 张微卡与极简单行底栏
    eq_tips: list[str] = []
    eq_summary: dict = {}
    try:
        from equipment_advisor import build_equip_hud_summary
        eq_summary = build_equip_hud_summary(char_id)
        adv["equip_icon_items"] = list(eq_summary.get("icon_items") or [])
        tip_mk = str(eq_summary.get("tip_markup") or "").strip()
        if tip_mk:
            eq_tips.extend(tip_mk.splitlines())
    except Exception:
        pass

    card_alerts = [
        {"tone": str(al.get("tone") or "amber"), "text": str(al.get("text") or "")}
        for al in (eq_summary.get("alerts") or [])
        if al.get("text")
    ]
    if scan_status_line and not scan_status_line.startswith("💡"):
        eq_tips.insert(0, f"<span size='small' foreground='#047857'>{html.escape(scan_status_line)}</span>")
        card_alerts.insert(0, {"tone": "green", "text": str(scan_status_line)})

    adv["hud_tip_markup"] = "\n".join(eq_tips)
    adv["pregame_card"] = {
        "char_id": char_id,
        "char_name": char_name,
        "pos_code": pos_code,
        "pos_cn": pos_cn,
        "pos_full": raw_pos,
        "native_pos": native_pos_code,
        "target_pos": target_pos_code,
        "is_cross_pos": is_cross_pos,
        "rows": card_rows,
        "note_hint": note_hint,
        "equip_items": list(adv.get("equip_icon_items") or [])[:5],
        "borrow_alts": list(eq_summary.get("borrow_alts") or [])[:2],
        "formation_short": str(eq_summary.get("formation_short") or ""),
        "formation_tone": str(eq_summary.get("formation_tone") or "neutral"),
        "wish_short": str(eq_summary.get("wish_short") or ""),
        "is_generic_equip": bool(eq_summary.get("is_generic_equip", False)),
        "alerts": card_alerts,
    }

    return "\n".join(lines)


SAME_POS_ORDER = ("PG", "SG", "SF", "PF", "C")
SAME_POS_CN_NAMES = {
    "PG": "控卫",
    "SG": "分卫",
    "SF": "小前",
    "PF": "大前",
    "C": "中锋",
}


def _primary_pos_code(char_obj: dict) -> str:
    raw = str((char_obj or {}).get("best_pos") or "").strip()
    return raw.split()[0].upper() if raw else ""


def compute_same_pos_loops(
    chars: dict,
    rel_scores: dict,
    owned_ids: list[int],
    best_own_by_char: dict[int, dict],
    is_empty_pool: bool,
    per_pos_limit: int = 3,
) -> tuple[list[dict], dict[str, list[dict]]]:
    """
    基于 rel_scores 真值矩阵，按 PG / SG / SF / PF / C 分桶搜索「同位闭环刷彩组合」：
    - 在 owned_ids（空池冷启动时已回退为全图鉴 released=True）中搜索「目标角色 C ← 原生同位置搭档 A + 搭档 B」；
    - 要求至少 1 名目标同位角色满足基础裸相性 rel(C, A) + rel(C, B) >= 30（优）；
    - 优先级：纯同位 3 人互喂闭环 > 2 同位 + 1 桥接 3 人互喂闭环 > 双同位互喂核 > 单向同位优档配对。
    返回 (flat_list, by_pos_dict)，两者共享同一组 dict 对象以便后端统一注入头像 URL。
    """
    owned_ids = sorted({int(x) for x in owned_ids if int(x) in chars})
    pos_of = {cid: _primary_pos_code(chars.get(cid, {})) for cid in owned_ids}
    all_loops: list[dict] = []
    by_pos: dict[str, list[dict]] = {p: [] for p in SAME_POS_ORDER}

    for pos in SAME_POS_ORDER:
        pos_ids = [cid for cid in owned_ids if pos_of.get(cid) == pos]
        if len(pos_ids) < 2:
            continue

        cands = []
        for i, a in enumerate(pos_ids):
            for j in range(i + 1, len(pos_ids)):
                b = pos_ids[j]
                for c in owned_ids:
                    if c in (a, b):
                        continue
                    c_is_same = pos_of.get(c) == pos
                    if c_is_same and c < b:
                        continue

                    sa = int(rel_scores.get(a, {}).get(b, 0)) + int(rel_scores.get(a, {}).get(c, 0))
                    sb = int(rel_scores.get(b, {}).get(a, 0)) + int(rel_scores.get(b, {}).get(c, 0))
                    sc = int(rel_scores.get(c, {}).get(a, 0)) + int(rel_scores.get(c, {}).get(b, 0))

                    triple_scores = ((a, sa), (b, sb), (c, sc))
                    same_scores = [sx for x, sx in triple_scores if pos_of.get(x) == pos]
                    same_ge30 = sum(1 for sx in same_scores if sx >= 30)
                    if same_ge30 == 0:
                        continue

                    same_cnt = 3 if c_is_same else 2
                    all_ge30 = sa >= 30 and sb >= 30 and sc >= 30
                    if same_cnt == 3 and all_ge30:
                        tier = 4
                    elif all_ge30:
                        tier = 3
                    elif same_ge30 >= 2:
                        tier = 2
                    else:
                        tier = 1

                    min_s = min(sa, sb, sc)
                    avg_s = (sa + sb + sc) / 3.0
                    cands.append((
                        tier,
                        same_cnt,
                        min(same_scores),
                        min_s,
                        avg_s,
                        max(same_scores),
                        a,
                        b,
                        c,
                        sa,
                        sb,
                        sc,
                    ))

        cands.sort(key=lambda x: (-x[0], -x[1], -x[2], -x[3], -x[4], -x[5], x[6], x[7], x[8]))

        seen_sets: list[set[int]] = []
        picked_for_pos: list[dict] = []
        for tier, same_cnt, _min_same, min_s, avg_s, _max_same, a, b, c, sa, sb, sc in cands:
            # 若已有 ≥2 组互喂闭环或双同位互喂核，不再用单向搭档稀释列表
            if tier == 1 and len(picked_for_pos) >= 2:
                continue
            member_set = {a, b, c}
            if member_set in seen_sets:
                continue
            if sum(1 for prev in seen_sets if len(prev & member_set) >= 2) >= 2:
                continue
            seen_sets.append(member_set)

            members = []
            for mid, mcompat in ((a, sa), (b, sb), (c, sc)):
                own_n = best_own_by_char.get(mid)
                m_pos = pos_of.get(mid, "")
                members.append({
                    "actor_id": mid,
                    "name": chars[mid]["short_name"],
                    "pos": m_pos,
                    "compat_from_others": mcompat,
                    "has_own": own_n is not None,
                    "own_score": int(own_n["score"]) if own_n else 0,
                    "own_rank": int(own_n["rank"]) if own_n else 0,
                    "is_same_pos": m_pos == pos,
                })
            # 同位核心排前面，跨位桥接排最后
            members.sort(key=lambda m: (0 if m["is_same_pos"] else 1, -m["compat_from_others"], m["actor_id"]))

            missing = [m["name"] for m in members if not m["has_own"]]
            have = [f"{m['name']}({m['own_score']})" for m in members if m["has_own"]]

            if tier >= 3:
                loop_type = "mutual_same_pos"
                loop_label = "纯同位闭环" if tier == 4 else "同位互喂闭环"
            else:
                loop_type = "same_pos_core"
                if tier == 2:
                    loop_label = "纯同位双核" if same_cnt == 3 else "双同位互喂核"
                else:
                    loop_label = "同位优档配对"

            if is_empty_pool:
                status = "reference"
                tip = (
                    "空池全图鉴参考（3人互喂皆达 ≥30 优，自动 3 把同位刷彩免转位）"
                    if loop_type == "mutual_same_pos"
                    else "空池全图鉴参考（同位核心达 ≥30 优，自动 3 把同位刷彩免转位）"
                )
            elif len(missing) == 0:
                status = "complete"
                tip = "全员已有自备笔记，可随时同位轮换冲 7 阶彩！"
            elif len(missing) == 1:
                status = "near"
                tip = f"仅差 {missing[0]} 即可闭环"
            else:
                status = "open"
                tip = f"待开拓（先用过渡笔记练出 {missing[0]} 启动）"

            core_targets = [m["name"] for m in members if m["is_same_pos"] and m["compat_from_others"] >= 30]
            if not core_targets:
                core_targets = [m["name"] for m in members if m["is_same_pos"]]
            target_hint = " / ".join(core_targets[:2])
            support_tip = f"托管陪练位建议塞入目标角色（如 {target_hint}），抬高分解产出对应专属契合词条概率"

            entry = {
                "pos": pos,
                "loop_type": loop_type,
                "loop_label": loop_label,
                "same_pos_count": same_cnt,
                "members": members,
                "min_compat": min_s,
                "avg_compat": round(avg_s, 1),
                "missing": missing,
                "have": have,
                "status": status,
                "tip": tip,
                "support_tip": support_tip,
            }
            picked_for_pos.append(entry)
            if len(picked_for_pos) >= per_pos_limit:
                break

        by_pos[pos] = picked_for_pos
        all_loops.extend(picked_for_pos)

    return all_loops, by_pos


def compute_breeding_cycle_data(chars: dict, rules: dict, rel_scores: dict, pool: dict) -> dict:
    """
    结构化计算种马/刷笔记养成循环规划数据（供 CLI 与回归/压测复用）：
    - hub_ranking: 刷笔记枢纽角色 Top 12（下游辐射 × 当前可喂饱度 × 笔记缺口）
    - same_pos_loops: 按 PG/SG/SF/PF/C 分桶的同位闭环刷彩规划组合（同步提供 same_pos_loops_by_pos）
    - stepping_stones: 卡手角色两步铺路反推链（当前纯自备 <35 分的主力）
    兼容空池冷启动：未同步个人池时自动基于全图鉴已实装角色计算枢纽与同位闭环。
    """
    raw_owned_ids = [
        int(x) for x in pool.get("owned_actors", [])
        if int(x) in chars and chars[int(x)].get("released", True)
    ]
    is_empty_pool = (len(raw_owned_ids) == 0 and len(pool.get("own_notes", {})) == 0)
    owned_ids = raw_owned_ids if raw_owned_ids else sorted(k for k, v in chars.items() if v.get("released", True))

    min_rank = int(pool.get("min_kept_rank", 5))
    active_own = [
        n for n in pool.get("own_notes", {}).values()
        if int(n.get("rank", 0)) >= min_rank
    ]

    best_own_by_char: dict[int, dict] = {}
    for n in active_own:
        aid = int(n["actor_id"])
        val = int(n["score"]) + int(n.get("harmony_bonus", 0)) * 18
        if aid not in best_own_by_char:
            best_own_by_char[aid] = n
        else:
            old = best_own_by_char[aid]
            old_val = int(old["score"]) + int(old.get("harmony_bonus", 0)) * 18
            if val > old_val:
                best_own_by_char[aid] = n

    # 1. 刷笔记枢纽角色排行（共享跨角色笔记元数据预提取缓存，数值与单人调用 100% 一致）
    shared_eval_cache = _build_note_eval_shared_cache(
        rules,
        list(pool.get("own_notes", {}).values()) + list(pool.get("borrowed_notes", {}).values()),
    )
    ranking = []
    adv_cache: dict[int, dict] = {}
    for x in owned_ids:
        adv_x = recommend_notes_for_character(x, chars, rules, rel_scores, pool, _shared_cache=shared_eval_cache)
        adv_cache[x] = adv_x
        best_2own = adv_x["pure_own_combos"][0] if adv_x["pure_own_combos"] else None
        best_1b = adv_x["borrow_combos"][0] if adv_x["borrow_combos"] else None
        best_gen = adv_x["generic_combos"][0] if adv_x.get("generic_combos") else None

        c_own = best_2own["total_compat"] if best_2own else 0
        c_bor = best_1b["total_compat"] if best_1b else 0

        rels_to_x = sorted(
            [(int(rel_scores.get(y, {}).get(x, 0)), y) for y in owned_ids if y != x],
            reverse=True,
        )
        top8_avg = sum(r for r, _ in rels_to_x[:8]) / max(1, len(rels_to_x[:8]))
        high_15_targets = [(r, y) for r, y in rels_to_x if r >= 15]

        upgraded_targets = []
        for r_yx, y in rels_to_x[:12]:
            if r_yx < 14:
                continue
            best_other_for_y = 0
            for aid_o, n_o in best_own_by_char.items():
                if aid_o in (y, x):
                    continue
                s_o = int(n_o.get("harmony_targets", {}).get(str(y), 0))
                v_o = int(rel_scores.get(y, {}).get(aid_o, 0)) + HARMONY_BONUS_BY_STAR.get(s_o, 0)
                if v_o > best_other_for_y:
                    best_other_for_y = v_o
            new_y_compat = best_other_for_y + r_yx + 2
            if new_y_compat >= 35:
                upgraded_targets.append({"actor_id": y, "actor_name": chars[y]["short_name"], "rel": r_yx, "proj_compat": new_y_compat})

        cur_own = best_own_by_char.get(x)
        cur_h_star = cur_own.get("harmony_star", max(cur_own.get("harmony_targets", {}).values(), default=0)) if cur_own else 0
        if not cur_own:
            marginal_mult = 1.00
            own_tag = "尚无金/红笔记"
            own_status = "missing"
        elif int(cur_own["score"]) < 300:
            marginal_mult = 0.90
            own_tag = f"现有仅{cur_own['score']}分"
            own_status = "low"
        elif int(cur_own["score"]) < 400:
            marginal_mult = 0.72
            own_tag = f"现有{cur_own['score']}分"
            own_status = "mid"
        else:
            marginal_mult = 0.35
            own_tag = f"已有{cur_own['score']}分"
            own_status = "good"

        readiness_score = max(c_own, c_bor * 0.95) if not is_empty_pool else (best_gen["total_compat"] if best_gen else 0)
        hub_score = top8_avg * 3.2 + len(high_15_targets) * 2.5 + len(upgraded_targets) * 1.8
        priority_score = (hub_score + readiness_score * 0.85) * marginal_mult

        def _brief_combo(cb: Optional[dict]) -> Optional[dict]:
            if not cb:
                return None
            return {
                "total_compat": cb["total_compat"],
                "rank_name": cb["rank_name"],
                "learn_times": cb["learn_times"],
                "n1_id": int(cb["note1"]["actor_id"]),
                "n1_name": cb["note1"]["actor_name"],
                "n1_score": int(cb["note1"].get("score") or 0),
                "n2_id": int(cb["note2"]["actor_id"]),
                "n2_name": cb["note2"]["actor_name"],
                "n2_score": int(cb["note2"].get("score") or 0),
                "n2_friend": cb["note2"].get("friend", ""),
            }

        ranking.append({
            "actor_id": x,
            "name": chars[x]["short_name"],
            "pos": str(chars[x].get("best_pos") or "").split()[0] if chars[x].get("best_pos") else "",
            "best_pos": chars[x].get("best_pos", ""),
            "own_tag": own_tag,
            "own_status": own_status,
            "cur_own_score": int(cur_own["score"]) if cur_own else 0,
            "cur_own_rank": int(cur_own["rank"]) if cur_own else 0,
            "cur_h_star": int(cur_h_star),
            "priority_score": round(priority_score, 1),
            "top8_avg": round(top8_avg, 1),
            "high_15_cnt": len(high_15_targets),
            "top_targets": [{"actor_id": y, "actor_name": chars[y]["short_name"], "rel": r} for r, y in rels_to_x[:6]],
            "best_2own": _brief_combo(best_2own),
            "best_1b": _brief_combo(best_1b),
            "best_generic": _brief_combo(best_gen),
        })

    ranking.sort(key=lambda r: -r["priority_score"])

    # 2. 卡手角色两步铺路反推链（有个人自备笔记时计算）
    stepping_stones = []
    if best_own_by_char:
        for target in owned_ids:
            adv_t = adv_cache.get(target) or recommend_notes_for_character(target, chars, rules, rel_scores, pool)
            cur_c = adv_t["pure_own_combos"][0]["total_compat"] if adv_t["pure_own_combos"] else 0
            if cur_c >= 35:
                continue
            best_bridge = None
            for bridge in owned_ids:
                if bridge == target or bridge in best_own_by_char:
                    continue
                r_tb = int(rel_scores.get(target, {}).get(bridge, 0))
                if r_tb < 15:
                    continue
                adv_b = adv_cache.get(bridge) or recommend_notes_for_character(bridge, chars, rules, rel_scores, pool)
                b_own_c = adv_b["pure_own_combos"][0]["total_compat"] if adv_b["pure_own_combos"] else 0
                if b_own_c < 34:
                    continue
                best_partner_c = 0
                best_partner_id = 0
                best_partner_name = ""
                for aid_p, n_p in best_own_by_char.items():
                    if aid_p in (target, bridge):
                        continue
                    s_p = int(n_p.get("harmony_targets", {}).get(str(target), 0))
                    c_p = int(rel_scores.get(target, {}).get(aid_p, 0)) + HARMONY_BONUS_BY_STAR.get(s_p, 0)
                    if c_p > best_partner_c:
                        best_partner_c = c_p
                        best_partner_id = aid_p
                        best_partner_name = chars[aid_p]["short_name"]
                proj_c_0star = best_partner_c + r_tb
                proj_c_2star = proj_c_0star + 5
                gain = proj_c_2star - cur_c
                if best_bridge is None or proj_c_2star > best_bridge["proj_2star"]:
                    best_bridge = {
                        "target_id": target,
                        "target_name": chars[target]["short_name"],
                        "cur_compat": cur_c,
                        "bridge_id": bridge,
                        "bridge_name": chars[bridge]["short_name"],
                        "bridge_now_compat": b_own_c,
                        "bridge_now_n1": adv_b["pure_own_combos"][0]["note1"]["actor_name"],
                        "bridge_now_n2": adv_b["pure_own_combos"][0]["note2"]["actor_name"],
                        "partner_id": best_partner_id,
                        "partner_name": best_partner_name,
                        "r_tb": r_tb,
                        "proj_0star": proj_c_0star,
                        "proj_2star": proj_c_2star,
                        "gain": gain,
                    }
            if best_bridge and best_bridge["proj_2star"] >= 35:
                stepping_stones.append(best_bridge)
        stepping_stones.sort(key=lambda x: (-x["gain"], -x["proj_2star"]))

    # 2.5 按 PG/SG/SF/PF/C 分桶的同位闭环刷彩规划
    same_pos_loops, same_pos_loops_by_pos = compute_same_pos_loops(
        chars, rel_scores, owned_ids, best_own_by_char, is_empty_pool
    )

    return {
        "is_empty_pool": is_empty_pool,
        "owned_count": len(owned_ids),
        "note_covered_count": len(best_own_by_char),
        "hub_ranking": ranking[:12],
        "same_pos_loops": same_pos_loops,
        "same_pos_loops_by_pos": same_pos_loops_by_pos,
        "stepping_stones": stepping_stones[:8],
    }


def format_same_pos_loop_plan(
    chars: dict,
    rules: dict,
    rel_scores: dict,
    pool: dict,
    pos_filter: Optional[str] = None,
    breeding: Optional[dict] = None,
) -> str:
    """输出按 PG / SG / SF / PF / C 分桶的「同位闭环刷彩规划器」终端可读报告。"""
    norm_pos: Optional[str] = None
    if pos_filter is not None and str(pos_filter).strip():
        norm_pos = str(pos_filter).strip().upper()
        if norm_pos not in SAME_POS_ORDER:
            return f"⚠️ 无效的位置参数『{pos_filter}』，请使用以下之一：{' / '.join(SAME_POS_ORDER)}"

    br = breeding if isinstance(breeding, dict) and "same_pos_loops" in breeding else compute_breeding_cycle_data(
        chars, rules, rel_scores, pool
    )
    by_pos = br.get("same_pos_loops_by_pos") or {}
    is_empty = bool(br.get("is_empty_pool"))
    mode_tag = "空池冷启动 · 全图鉴参考" if is_empty else f"个人池（已解锁 {br.get('owned_count', 0)} 人 · 自备覆盖 {br.get('note_covered_count', 0)} 人）"
    pos_scope = f"筛选位置：{norm_pos}（{SAME_POS_CN_NAMES[norm_pos]}）" if norm_pos else "全部位置（PG / SG / SF / PF / C）"

    lines = [
        "=" * 94,
        "♻️ 【篮球少女 · 同位闭环刷彩规划器 (Same-Position Rainbow Loop Planner)】",
        f"📊 模式：{mode_tag} | {pos_scope}",
        "📌 机制铁律：自动训练不出第二位置词条，每日 3 把满级托管优先刷原生同位 ≥30【优】闭环，天然免转位！",
        "=" * 94,
    ]

    status_tags = {
        "complete": "✅已闭环",
        "near": "⚡仅差1人",
        "reference": "🌐全图鉴参考",
        "open": "🔨待开拓",
    }
    target_positions = (norm_pos,) if norm_pos else SAME_POS_ORDER
    total_shown = 0

    for pos in target_positions:
        loops = by_pos.get(pos)
        if loops is None:
            loops = [lp for lp in (br.get("same_pos_loops") or []) if lp.get("pos") == pos]
        cn = SAME_POS_CN_NAMES.get(pos, pos)
        lines.append(f"\n🏀 [{pos} · {cn}] 同位刷彩规划（共 {len(loops)} 组）：")
        if not loops:
            lines.append("  （当前已解锁池在该位置暂无满足 ≥30【优】基础裸相性的同位刷彩组合）")
            continue

        for idx, lp in enumerate(loops, 1):
            total_shown += 1
            st_lbl = status_tags.get(lp.get("status", ""), lp.get("status", ""))
            type_lbl = lp.get("loop_label") or ("同位互喂闭环" if lp.get("loop_type") == "mutual_same_pos" else "同位优档配对")
            member_parts = []
            for m in lp.get("members") or []:
                pos_mark = "同位" if m.get("is_same_pos") else f"桥·{m.get('pos', '')}"
                own_str = (
                    f"{QUALITY_NAMES.get(int(m.get('own_rank') or 0), '')}{m.get('own_score', 0)}"
                    if m.get("has_own")
                    else "缺自备"
                )
                member_parts.append(f"{m['name']}[{pos_mark}](练她+{m['compat_from_others']}|{own_str})")
            lines.append(
                f"  #{idx} [{type_lbl}] [{st_lbl}] 保底 {lp['min_compat']}分 / 均分 {lp['avg_compat']}分"
            )
            lines.append(f"     ├─ 成员：{' ⇄ '.join(member_parts)}")
            lines.append(f"     ├─ 💡 {lp['support_tip']}")
            lines.append(f"     └─ 📌 {lp['tip']}")

    if total_shown == 0:
        lines.append("\n⚠️ 当前筛选范围暂无可用同位闭环组合，建议先扩充该位置同位球员或去掉 --pos 查看全位置方案。")
    lines.append(f"\n{NOTE_REVISION_WARNING}")
    lines.append("=" * 94)
    return "\n".join(lines)


def compute_single_note_activation_data(
    query: str,
    chars: dict,
    rules: dict,
    rel_scores: dict,
    pool: dict,
    actor_id: Optional[int] = None,
    harmony_star: int = 0,
    harmony_stars: Optional[object] = None,
) -> dict:
    """
    结构化计算「单本真实笔记」或「指定角色假设笔记」的反向激活真值表（100% 经 evaluate_compatibility 验算）：
    - target_note: 被反查的笔记信息（真实笔记或虚拟角色笔记）
    - own_activations: 搭配现有自备红/金笔记的真实相性排行
    - borrow_activations: 若为自备笔记（或虚拟角色），搭配好友高分助战笔记的排行
    - static_rankings: 全图鉴 37 位其他已实装角色对本笔记的单卡关系贡献排行
    """
    q = (query or "").strip()
    owned_ids = set(int(x) for x in pool.get("owned_actors", []))

    target_note = None
    src_tag = ""
    is_virtual = False
    is_target_own = True

    if q:
        all_notes = []
        for n in pool.get("own_notes", {}).values():
            all_notes.append(("自备", True, n))
        for n in pool.get("borrowed_notes", {}).values():
            all_notes.append((f"借:{n.get('friend', '助战')}", False, n))
        matched = []
        for tag, is_own, n in all_notes:
            if (
                q == str(n.get("note_id", ""))
                or q == str(n.get("score", ""))
                or q in str(n.get("actor_name", ""))
                or f"{n.get('actor_name', '')}{n.get('score', '')}" == q
            ):
                matched.append((tag, is_own, n))
        if matched:
            # note_id 精确命中优先，否则按分数降序
            matched.sort(key=lambda x: (0 if q == str(x[2].get("note_id", "")) else 1, -int(x[2].get("score", 0))))
            src_tag, is_target_own, target_note = matched[0]

    if target_note is None and actor_id is not None and int(actor_id) in chars:
        aid = int(actor_id)
        cinfo = chars[aid]
        stars_list = normalize_harmony_stars(harmony_stars) if harmony_stars not in (None, "", []) else normalize_harmony_stars(harmony_star)
        h_star = max(stars_list) if stars_list else 0
        h_bonus = calc_harmony_bonus(stars_list)
        h_label = format_harmony_stars_text(stars_list)
        ht = {str(cid): h_star for cid, c in chars.items() if cid != aid and c.get("released", True)} if stars_list else {}
        he = {str(cid): list(stars_list) for cid, c in chars.items() if cid != aid and c.get("released", True)} if stars_list else {}
        target_note = {
            "note_id": f"virtual_{aid}_{'_'.join(str(s) for s in stars_list) or '0'}",
            "actor_id": aid,
            "actor_name": cinfo.get("short_name", str(aid)),
            "rank": 0,
            "score": 0,
            "entry_num": 0,
            "friend": "",
            "harmony_targets": ht,
            "harmony_entries": he,
            "harmony_star": h_star,
            "harmony_stars": stars_list,
            "harmony_bonus": h_bonus,
            "stat_bonuses": {},
            "cap_bonuses": {},
        }
        src_tag = f"角色推演 ({h_label}契合)" if stars_list else "角色基础推演"
        is_virtual = True
        is_target_own = True

    if target_note is None:
        return {"ok": False, "error": f"未找到匹配『{query or actor_id}』的笔记或角色"}

    t_aid = int(target_note["actor_id"])
    t_name = target_note.get("actor_name") or chars.get(t_aid, {}).get("short_name", str(t_aid))
    t_pos = normalize_pos_code(chars.get(t_aid, {}).get("best_pos") or "")
    t_apt_info = extract_note_pos_aptitudes(target_note, t_pos) if not is_virtual else {
        "pos_aptitudes": {},
        "cross_pos_codes": [],
        "is_cross_pos_note": False,
    }
    t_pos_apts = t_apt_info["pos_aptitudes"]
    t_cross_pos_set = set(t_apt_info["cross_pos_codes"])
    sp_info = get_note_superpower_info(target_note) if not is_virtual else {"kind": "", "star": None, "known": False}
    min_rank = int(pool.get("min_kept_rank", 5))

    own_partners = [
        n for n in pool.get("own_notes", {}).values()
        if int(n.get("rank", 0)) >= min_rank and int(n["actor_id"]) != t_aid and int(n.get("score", 0)) >= 300
    ]
    if not own_partners:
        own_partners = [
            n for n in pool.get("own_notes", {}).values()
            if int(n["actor_id"]) != t_aid
        ]
    borrow_partners = [
        n for n in pool.get("borrowed_notes", {}).values()
        if int(n["actor_id"]) != t_aid and int(n.get("score", 0)) >= 350
    ]
    if not borrow_partners:
        borrow_partners = [
            n for n in pool.get("borrowed_notes", {}).values()
            if int(n["actor_id"]) != t_aid
        ]

    def _fmt_act(cid: int, ev: dict) -> dict:
        c = chars[cid]
        p = ev["note2"]
        c_pos = normalize_pos_code(c.get("best_pos") or "")
        matched_apt = t_pos_apts.get(c_pos) if c_pos else None
        return {
            "char_id": cid,
            "char_name": c.get("short_name", str(cid)),
            "pos": c_pos,
            "owned": cid in owned_ids,
            "matches_target_native_pos": bool(matched_apt),
            "matches_cross_pos_apt": bool(c_pos and c_pos in t_cross_pos_set),
            "matched_pos_apt": matched_apt,
            "total_compat": ev["total_compat"],
            "rank_name": ev["rank_name"],
            "level": ev["level"],
            "learn_times": ev["learn_times"],
            "trig_min": ev["trig_min"],
            "trig_max": ev["trig_max"],
            "expected_triggers": ev["expected_triggers"],
            "compat_tier_note": ev.get("compat_tier_note", ""),
            "r1": ev["r1"],
            "s1": ev["s1"],
            "stars1": ev.get("stars1") or [],
            "b1": ev["b1"],
            "r2": ev["r2"],
            "s2": ev["s2"],
            "stars2": ev.get("stars2") or [],
            "b2": ev["b2"],
            "avg_note_score": ev["avg_note_score"],
            "partner": {
                "note_id": str(p.get("note_id") or ""),
                "actor_id": int(p["actor_id"]),
                "actor_name": p.get("actor_name", ""),
                "rank": int(p.get("rank") or 0),
                "score": int(p.get("score") or 0),
                "friend": p.get("friend", ""),
            },
        }

    own_activations = []
    if own_partners:
        for cid, c in chars.items():
            if cid == t_aid or not c.get("released", True):
                continue
            rec_stats = get_char_rec_stat_ids(c)
            best_ev = None
            for p_note in own_partners:
                if int(p_note["actor_id"]) == cid:
                    continue
                ev = evaluate_compatibility(cid, target_note, p_note, rel_scores, rules, rec_stats)
                if best_ev is None or (ev["total_compat"], ev["eval_score"]) > (best_ev["total_compat"], best_ev["eval_score"]):
                    best_ev = ev
            if best_ev and best_ev["total_compat"] >= 26:
                own_activations.append((best_ev["total_compat"], best_ev["eval_score"], cid, best_ev))
        own_activations.sort(key=lambda x: (-x[0], -x[1]))

    bor_activations = []
    if is_target_own and borrow_partners:
        for cid, c in chars.items():
            if cid == t_aid or not c.get("released", True):
                continue
            rec_stats = get_char_rec_stat_ids(c)
            best_ev = None
            for b_note in borrow_partners:
                if int(b_note["actor_id"]) == cid:
                    continue
                ev = evaluate_compatibility(cid, target_note, b_note, rel_scores, rules, rec_stats)
                if best_ev is None or (ev["total_compat"], ev["eval_score"]) > (best_ev["total_compat"], best_ev["eval_score"]):
                    best_ev = ev
            if best_ev and best_ev["total_compat"] >= 28:
                bor_activations.append((best_ev["total_compat"], best_ev["eval_score"], cid, best_ev))
        bor_activations.sort(key=lambda x: (-x[0], -x[1]))

    # 全 37 人静态单卡贡献排行（含专属契合加成与跨位适性匹配标记）
    static_rankings = []
    ht_map = target_note.get("harmony_targets") or {}
    he_map = normalize_harmony_entries(target_note)
    for cid, c in chars.items():
        if cid == t_aid or not c.get("released", True):
            continue
        rel = int(rel_scores.get(cid, {}).get(t_aid, 0))
        h_stars = get_note_harmony_stars(target_note, cid)
        h_s = max(h_stars) if h_stars else 0
        h_b = calc_harmony_bonus(h_stars)
        c_pos = normalize_pos_code(c.get("best_pos") or "")
        matched_apt = t_pos_apts.get(c_pos) if c_pos else None
        static_rankings.append({
            "char_id": cid,
            "char_name": c.get("short_name", str(cid)),
            "pos": c_pos,
            "same_pos": bool(t_pos and c_pos == t_pos),
            "matches_target_native_pos": bool(matched_apt),
            "matches_cross_pos_apt": bool(c_pos and c_pos in t_cross_pos_set),
            "matched_pos_apt": matched_apt,
            "owned": cid in owned_ids,
            "rel": rel,
            "harmony_star": h_s,
            "harmony_stars": h_stars,
            "harmony_stars_text": format_harmony_stars_text(h_stars) if h_stars else "",
            "harmony_bonus": h_b,
            "single_contrib": rel + h_b,
        })
    static_rankings.sort(key=lambda x: (-x["single_contrib"], -x["rel"], -int(x["owned"]), x["char_id"]))

    v_stars = normalize_harmony_stars(target_note.get("harmony_stars") if is_virtual else [])
    return {
        "ok": True,
        "is_virtual": is_virtual,
        "source_tag": src_tag,
        "is_target_own": is_target_own,
        "target_note": {
            "note_id": str(target_note.get("note_id") or ""),
            "actor_id": t_aid,
            "actor_name": t_name,
            "pos": t_pos,
            "rank": int(target_note.get("rank") or 0),
            "score": int(target_note.get("score") or 0),
            "friend": target_note.get("friend", ""),
            "sp_kind": str(sp_info.get("kind") or ""),
            "sp_star": sp_info.get("star"),
            "position_sticker": str(target_note.get("position_sticker") or ""),
            "pos_aptitudes": t_pos_apts,
            "cross_pos_codes": list(t_apt_info["cross_pos_codes"]),
            "is_cross_pos_note": bool(t_apt_info["is_cross_pos_note"]),
            "harmony_targets": ht_map,
            "harmony_entries": he_map,
            "harmony_str": format_harmony_targets(target_note, chars) if not is_virtual else (f"假设全角色 {format_harmony_stars_text(v_stars)}(+{calc_harmony_bonus(v_stars)})" if v_stars else "0★ 基础关系分"),
            "highlights": format_note_highlights(target_note) if not is_virtual else "虚拟角色单卡推演",
        },
        "own_activations": [_fmt_act(cid, ev) for _, _, cid, ev in own_activations[:20]],
        "borrow_activations": [_fmt_act(cid, ev) for _, _, cid, ev in bor_activations[:15]],
        "static_rankings": static_rankings,
    }


def analyze_breeding_cycle(chars: dict, rules: dict, rel_scores: dict, pool: dict) -> str:
    """
    独立战略功能：分析当前账号「下一位练哪个角色（为了刷笔记）最好」的养成循环规划器。
    """
    owned_ids = [
        int(x) for x in pool.get("owned_actors", [])
        if int(x) in chars and chars[int(x)].get("released", True)
    ]
    if not owned_ids:
        owned_ids = sorted(k for k, v in chars.items() if v.get("released", True))

    min_rank = int(pool.get("min_kept_rank", 5))
    active_own = [
        n for n in pool.get("own_notes", {}).values()
        if int(n.get("rank", 0)) >= min_rank
    ]
    borrow_list = list(pool.get("borrowed_notes", {}).values())

    # 每个角色当前最好的自备笔记
    best_own_by_char = {}
    for n in active_own:
        aid = int(n["actor_id"])
        val = int(n["score"]) + int(n.get("harmony_bonus", 0)) * 18
        if aid not in best_own_by_char:
            best_own_by_char[aid] = n
        else:
            old = best_own_by_char[aid]
            old_val = int(old["score"]) + int(old.get("harmony_bonus", 0)) * 18
            if val > old_val:
                best_own_by_char[aid] = n

    lines = [
        "=" * 94,
        "🧬 【篮球少女 · 种马/刷笔记养成循环战略规划器 (Note Breeding Cycle Planner)】",
        f"📊 已解锁球员：{len(owned_ids)} 人 | 现有保留自备金/红/彩笔记：{len(active_own)} 本（覆盖 {len(best_own_by_char)} 名球员，尚缺 {len(owned_ids) - len(best_own_by_char)} 人）",
        "=" * 94,
    ]

    # 一、现有自备核心笔记池盘点
    lines.append("\n📦 一、当前自备高阶笔记池家底（金/红/彩）：")
    for aid, n in sorted(best_own_by_char.items(), key=lambda kv: (-int(kv[1].get("score", 0)), -int(kv[1].get("harmony_bonus", 0)))):
        h_str = format_harmony_targets(n, chars)
        hl = format_note_highlights(n, get_char_rec_stat_ids(chars.get(aid, {})))
        status = "✅ 毕业级基石" if int(n.get("score", 0)) >= 450 else ("🟡 可用过渡(建议后续迭代)" if int(n.get("score", 0)) >= 340 else "🔴 评分偏低急需重刷")
        lines.append(
            f"  • {n['actor_name']}({aid})：{QUALITY_NAMES.get(n['rank'], '')} {n['score']}分 | {h_str} | {hl}  [{status}]"
        )

    # 二、评估每位已拥有角色作为「下一位刷笔记目标」的综合战略价值
    # 综合价值 = 下游枢纽辐射价值 (Downstream Hub) × 上游当前可启动性 (Upstream Readiness) × 边际紧迫度 (Marginal Need)
    ranking = []
    adv_cache: dict[int, dict] = {}
    for x in owned_ids:
        adv_x = recommend_notes_for_character(x, chars, rules, rel_scores, pool)
        adv_cache[x] = adv_x
        best_2own = adv_x["pure_own_combos"][0] if adv_x["pure_own_combos"] else None
        best_1b = adv_x["borrow_combos"][0] if adv_x["borrow_combos"] else None

        c_own = best_2own["total_compat"] if best_2own else 0
        c_bor = best_1b["total_compat"] if best_1b else 0

        # 下游辐射：在已拥有的其他球员 Y 中，rel(Y, X) 的分布
        rels_to_x = sorted(
            [(int(rel_scores.get(y, {}).get(x, 0)), y) for y in owned_ids if y != x],
            reverse=True,
        )
        top8_avg = sum(r for r, _ in rels_to_x[:8]) / max(1, len(rels_to_x[:8]))
        high_15_targets = [(r, y) for r, y in rels_to_x if r >= 15]

        # 模拟：如果今天练出一本 X 的 6阶红笔记 (假设带 1★~2★契合，即 +2~+5)，能让多少原本自备相性不足 (<38分) 的已拥有球员获得相性跃升？
        upgraded_targets = []
        for r_yx, y in rels_to_x[:12]:
            if r_yx < 14:
                continue
            # Y 目前最好的单本自备笔记（排除 Y 自己和 X）
            best_other_for_y = 0
            for aid_o, n_o in best_own_by_char.items():
                if aid_o in (y, x):
                    continue
                s_o = int(n_o.get("harmony_targets", {}).get(str(y), 0))
                v_o = int(rel_scores.get(y, {}).get(aid_o, 0)) + HARMONY_BONUS_BY_STAR.get(s_o, 0)
                if v_o > best_other_for_y:
                    best_other_for_y = v_o
            new_y_compat = best_other_for_y + r_yx + 2  # 保守按 1★ 契合 (+2) 估算新刷出的 X 笔记
            if new_y_compat >= 35:
                upgraded_targets.append((chars[y]["short_name"], r_yx, new_y_compat))

        # 边际紧迫度：目前完全没有金/红笔记的权重 1.0；仅有 <300 分笔记的 0.90；300~380 分的 0.72；已有 >450 分高分笔记的 0.35
        cur_own = best_own_by_char.get(x)
        cur_h_star = cur_own.get("harmony_star", max(cur_own.get("harmony_targets", {}).values(), default=0)) if cur_own else 0
        if not cur_own:
            marginal_mult = 1.00
            own_tag = "❌ 尚无金/红笔记"
        elif int(cur_own["score"]) < 300:
            marginal_mult = 0.90
            own_tag = f"🔴 现有仅{cur_own['score']}分({cur_h_star}★)"
        elif int(cur_own["score"]) < 400:
            marginal_mult = 0.72
            own_tag = f"🟡 现有{cur_own['score']}分({cur_h_star}★)"
        else:
            marginal_mult = 0.35
            own_tag = f"✅ 已有{cur_own['score']}分({cur_h_star}★)"

        # 上游可启动分：当前就能用自备/借用凑出 ≥40 分或 ≥30 分的角色，更容易一次育成直接刷出 6阶红/7阶彩高分笔记
        readiness_score = max(c_own, c_bor * 0.95)
        hub_score = top8_avg * 3.2 + len(high_15_targets) * 2.5 + len(upgraded_targets) * 1.8
        priority_score = (hub_score + readiness_score * 0.85) * marginal_mult

        ranking.append({
            "actor_id": x,
            "name": chars[x]["short_name"],
            "pos": chars[x].get("best_pos", ""),
            "own_tag": own_tag,
            "priority_score": round(priority_score, 1),
            "top8_avg": round(top8_avg, 1),
            "high_15_cnt": len(high_15_targets),
            "top_targets": rels_to_x[:5],
            "upgraded_targets": upgraded_targets[:5],
            "best_2own": best_2own,
            "best_1b": best_1b,
        })

    ranking.sort(key=lambda r: -r["priority_score"])

    lines.append("\n🏆 二、当下最优先练的「刷笔记枢纽角色」Top 8 推荐榜（综合 下游辐射广度 × 当前可喂饱度 × 笔记缺口）：")
    for idx, item in enumerate(ranking[:8], 1):
        b2 = item["best_2own"]
        b1 = item["best_1b"]
        p2_str = (
            f"契合{b2['total_compat']}分【{b2['rank_name']}·{b2['learn_times']}次】({b2['note1']['actor_name']}+{b2['note2']['actor_name']})"
            if b2 else "无"
        )
        p1_str = (
            f"契合{b1['total_compat']}分【{b1['rank_name']}·{b1['learn_times']}次】({b1['note1']['actor_name']}+借{b1['note2']['actor_name']}[{b1['note2'].get('friend', '')}])"
            if b1 else "无"
        )
        t_str = "、".join(f"{chars[y]['short_name']}(+{r})" for r, y in item["top_targets"])
        lines.append(
            f"  #{idx} 👑 【{item['name']}({item['actor_id']}·{item['pos']})】 战略优先级：{item['priority_score']} | 状态：{item['own_tag']}"
        )
        lines.append(
            f"     ├─ 🎯 为什么练她（下游辐射）：Top8均相性 {item['top8_avg']}（≥15分高相性有 {item['high_15_cnt']} 人：{t_str}）"
        )
        lines.append(
            f"     └─ 🚀 现在怎么练她（上游喂养）：💎纯自备 {p2_str} ｜ 🔥借用 {p1_str}"
        )

    # 三、卡手主力「两步铺路反推链」（当前纯自备相性 <35 分的角色，先练谁能一步救活？）
    lines.append("\n🗺️ 三、卡手角色「两步铺路反推链」（当前纯自备相性 <35 分的球员，先练哪位种马最赚？）：")
    stepping_stones = []
    for target in owned_ids:
        adv_t = adv_cache.get(target) or recommend_notes_for_character(target, chars, rules, rel_scores, pool)
        cur_c = adv_t["pure_own_combos"][0]["total_compat"] if adv_t["pure_own_combos"] else 0
        if cur_c >= 35:
            continue
        # 寻找一个目前尚未拥有高分自备笔记的桥梁角色 B (bridge)，满足：
        # 1) B 现在就能用现有自备笔记以 ≥35 分高相性练出来
        # 2) B 练出后（假设带 2★契合 +5），搭配现有最佳单本自备笔记 A_own，能让 target 的自备相性大幅跃升
        best_bridge = None
        for bridge in owned_ids:
            if bridge == target or bridge in best_own_by_char:
                continue
            r_tb = int(rel_scores.get(target, {}).get(bridge, 0))
            if r_tb < 15:
                continue
            adv_b = adv_cache.get(bridge) or recommend_notes_for_character(bridge, chars, rules, rel_scores, pool)
            b_own_c = adv_b["pure_own_combos"][0]["total_compat"] if adv_b["pure_own_combos"] else 0
            if b_own_c < 34:
                continue
            # 找现有自备笔记里与 target 最搭的另一本 partner_note
            best_partner_c = 0
            best_partner_name = ""
            for aid_p, n_p in best_own_by_char.items():
                if aid_p in (target, bridge):
                    continue
                s_p = int(n_p.get("harmony_targets", {}).get(str(target), 0))
                c_p = int(rel_scores.get(target, {}).get(aid_p, 0)) + HARMONY_BONUS_BY_STAR.get(s_p, 0)
                if c_p > best_partner_c:
                    best_partner_c = c_p
                    best_partner_name = chars[aid_p]["short_name"]
            proj_c_0star = best_partner_c + r_tb
            proj_c_2star = proj_c_0star + 5
            gain = proj_c_2star - cur_c
            if best_bridge is None or proj_c_2star > best_bridge["proj_2star"]:
                best_bridge = {
                    "bridge_id": bridge,
                    "bridge_name": chars[bridge]["short_name"],
                    "bridge_now_compat": b_own_c,
                    "bridge_now_pair": f"{adv_b['pure_own_combos'][0]['note1']['actor_name']}+{adv_b['pure_own_combos'][0]['note2']['actor_name']}",
                    "partner_name": best_partner_name,
                    "r_tb": r_tb,
                    "proj_0star": proj_c_0star,
                    "proj_2star": proj_c_2star,
                    "gain": gain,
                }
        if best_bridge and best_bridge["proj_2star"] >= 35:
            stepping_stones.append((best_bridge["gain"], target, cur_c, best_bridge))

    stepping_stones.sort(key=lambda x: -x[0])
    for _, target, cur_c, br in stepping_stones[:6]:
        tname = chars[target]["short_name"]
        lines.append(
            f"  • 想练【{tname}({target})】(现自备仅 {cur_c}分) ➔ 第1步：先用现有({br['bridge_now_pair']} · {br['bridge_now_compat']}分)练出【{br['bridge_name']}】"
            f" ➔ 第2步：用【{br['bridge_name']}(+{br['r_tb']}) + 现有{br['partner_name']}】直接把 {tname} 拉升至 {br['proj_0star']}~{br['proj_2star']}分！"
        )

    lines.append("\n🤖 四、自动刷彩种马铁律 & 修订避坑提示：")
    lines.append("  • 自动训练不出第二位置词条：定向给主力刷 7 阶彩笔记时，优先用每日 3 把托管刷【原生同位置 + 高契合度】种马（可用 `--auto-breeder <角色名>` 一键查榜）。")
    lines.append(f"  • {NOTE_REVISION_WARNING}")
    lines.append("=" * 94)
    return "\n".join(lines)


def analyze_single_note_activation(query: str, chars: dict, rules: dict, rel_scores: dict, pool: dict) -> str:
    """
    针对单本新出炉/新借用的笔记（按分数、note_id 或角色名匹配），严格调用 evaluate_compatibility()
    计算它与现有自备池/助战池搭配时，能把哪些角色推上 ≥30 分【优】/ ≥40 分 / ≥45 分【极】。
    彻底杜绝凭印象心算角色基础相性分 (rel_scores) 导致的幻觉！
    """
    q = query.strip()
    all_notes = []
    for n in pool.get("own_notes", {}).values():
        all_notes.append(("自备", n))
    for n in pool.get("borrowed_notes", {}).values():
        all_notes.append((f"借:{n.get('friend', '助战')}", n))

    matched = []
    for src_tag, n in all_notes:
        if (
            q == str(n.get("note_id", ""))
            or q == str(n.get("score", ""))
            or q in str(n.get("actor_name", ""))
            or f"{n.get('actor_name', '')}{n.get('score', '')}" == q
        ):
            matched.append((src_tag, n))
    if not matched:
        return f"⚠️ 在当前笔记池中未找到匹配『{query}』的笔记（支持按分数如 511/666、角色名如 毒岛、或 note_id 查询）。"

    matched.sort(key=lambda x: -int(x[1].get("score", 0)))
    src_tag, target_note = matched[0]
    t_aid = int(target_note["actor_id"])
    t_name = target_note.get("actor_name", str(t_aid))
    t_score = int(target_note.get("score", 0))
    is_target_own = src_tag == "自备"
    owned_ids = set(int(x) for x in pool.get("owned_actors", []))

    ht_str = format_harmony_targets(target_note, chars)
    hl_str = format_note_highlights(target_note)
    lines = [
        "=" * 94,
        f"🔍 【单笔记反向激活真值表】目标笔记：[{src_tag}] {t_name}({t_aid}) | {QUALITY_NAMES.get(target_note.get('rank', 6), '')} {t_score}分",
        f"   ├─ 专属契合词条：{ht_str}",
        f"   └─ 核心因子亮点：{hl_str}",
        "-" * 94,
    ]

    min_rank = int(pool.get("min_kept_rank", 5))
    own_partners = [
        n for n in pool.get("own_notes", {}).values()
        if int(n.get("rank", 0)) >= min_rank and int(n["actor_id"]) != t_aid and int(n.get("score", 0)) >= 340
    ]
    borrow_partners = [
        n for n in pool.get("borrowed_notes", {}).values()
        if int(n["actor_id"]) != t_aid and int(n.get("score", 0)) >= 400
    ]

    # 1. 搭配自备高分笔记 (≥340分) 能达到 ≥30分【优】的角色
    own_activations = []
    for cid, c in chars.items():
        if cid == t_aid:
            continue
        rec_stats = get_char_rec_stat_ids(c)
        best_ev = None
        for p_note in own_partners:
            if int(p_note["actor_id"]) == cid:
                continue
            ev = evaluate_compatibility(cid, target_note, p_note, rel_scores, rules, rec_stats)
            if best_ev is None or (ev["total_compat"], ev["eval_score"]) > (best_ev["total_compat"], best_ev["eval_score"]):
                best_ev = ev
        if best_ev and best_ev["total_compat"] >= 28:
            own_activations.append((best_ev["total_compat"], best_ev["eval_score"], cid, best_ev))

    own_activations.sort(key=lambda x: (-x[0], -x[1]))
    hdr_1 = "📗 一、搭配【其他自备红/金笔记】真实相性排行（≥28分，由 evaluate_compatibility 严格验算）："
    lines.append(hdr_1)
    for compat, _, cid, ev in own_activations[:15]:
        cname = chars[cid]["short_name"]
        pos = chars[cid].get("best_pos", "")
        own_mark = "✅已拥有" if cid in owned_ids else "🔒未解锁"
        p_note = ev["note2"]
        b1_str = f"+契合{ev['b1']}" if ev["b1"] else ""
        b2_str = f"+契合{ev['b2']}" if ev["b2"] else ""
        tier_mark = "🔥" if compat >= 30 else "⚠️差一点(良)"
        lines.append(
            f"  {tier_mark} {cname}({cid}·{pos}) [{own_mark}]：总相性 {compat}分【{ev['rank_name']}·{ev['learn_times']}次×{ev['trig_min']}~{ev['trig_max']}条】"
            f" = {t_name}{t_score}(关系+{ev['r1']}{b1_str}) + 自备{p_note['actor_name']}{p_note['score']}(关系+{ev['r2']}{b2_str}) | 均分{ev['avg_note_score']}"
        )

    # 2. 若目标笔记本身是自备笔记，额外展示它搭配【好友高分助战笔记】能激活的角色
    if is_target_own and borrow_partners:
        bor_activations = []
        for cid, c in chars.items():
            if cid == t_aid:
                continue
            rec_stats = get_char_rec_stat_ids(c)
            best_ev = None
            for b_note in borrow_partners:
                if int(b_note["actor_id"]) == cid:
                    continue
                ev = evaluate_compatibility(cid, target_note, b_note, rel_scores, rules, rec_stats)
                if best_ev is None or (ev["total_compat"], ev["eval_score"]) > (best_ev["total_compat"], best_ev["eval_score"]):
                    best_ev = ev
            if best_ev and best_ev["total_compat"] >= 30:
                bor_activations.append((best_ev["total_compat"], best_ev["eval_score"], cid, best_ev))
        bor_activations.sort(key=lambda x: (-x[0], -x[1]))
        lines.append("\n🤝 二、搭配【好友高分助战笔记 (≥400分)】直达 ≥30分【优】排行：")
        for compat, _, cid, ev in bor_activations[:12]:
            cname = chars[cid]["short_name"]
            pos = chars[cid].get("best_pos", "")
            own_mark = "✅已拥有" if cid in owned_ids else "🔒未解锁"
            b_note = ev["note2"]
            b1_str = f"+契合{ev['b1']}" if ev["b1"] else ""
            b2_str = f"+契合{ev['b2']}" if ev["b2"] else ""
            lines.append(
                f"  🚀 {cname}({cid}·{pos}) [{own_mark}]：总相性 {compat}分【{ev['rank_name']}·{ev['learn_times']}次】"
                f" = 自备{t_name}{t_score}(+{ev['r1']}{b1_str}) + 借{b_note['actor_name']}[{b_note.get('friend', '')}]{b_note['score']}(+{ev['r2']}{b2_str}) | 均分{ev['avg_note_score']}"
            )

    lines.append("=" * 94)
    return "\n".join(lines)


def resolve_character_id(query: str, chars: dict) -> Optional[int]:
    q = query.strip()
    if q.isdigit() and int(q) in chars:
        return int(q)
    for cid, c in chars.items():
        if q in (c.get("short_name", ""), c.get("show_name", ""), c.get("en_name", "")):
            return cid
        for al in c.get("aliases", []):
            if q == al or q in al:
                return cid
    for cid, c in chars.items():
        if q in c.get("short_name", "") or q in c.get("show_name", ""):
            return cid
    return None


def main():
    parser = argparse.ArgumentParser(description="LQSNCoach — 开局笔记最优配对参谋 & 种马养成循环规划器")
    parser.add_argument("--char", "-c", type=str, help="查询指定球员（名字或ID）的开局最优笔记组合")
    parser.add_argument(
        "--borrow-scope",
        type=str,
        choices=["auto", "all", "friend", "guild"],
        default="auto",
        help="借用推荐范围：auto=按今日好友/协会剩余次数自动筛选（默认），all=全部，friend=仅好友，guild=仅协会",
    )
    parser.add_argument("--auto-breeder", "-b", type=str, help="查询指定目标球员最适合每日 3 把自动训练刷彩笔记的「原生同位置+最高契合」种马榜")
    parser.add_argument("--note", "-n", type=str, help="查询指定单本笔记（按分数如511/666、角色名或ID）能激活的所有角色真值表")
    parser.add_argument("--plan", "-p", action="store_true", help="运行「下一位练哪个角色（为了刷笔记）」养成循环战略规划器")
    parser.add_argument("--loop-plan", action="store_true", help="运行按 PG/SG/SF/PF/C 分桶的「同位闭环刷彩规划器」（可搭配 --pos 筛选）")
    parser.add_argument("--pos", type=str, default=None, help="搭配 --char（转练目标位置）或 --loop-plan 使用（PG/SG/SF/PF/C）")
    parser.add_argument("--pool", action="store_true", help="查看当前已同步的自备笔记池与好友借用笔记池明细")
    parser.add_argument("--scan", "-s", nargs="?", const="", default=None, help="直接截取当前游戏画面（或指定图片路径）识别自备/借用笔记并更新笔记池")
    parser.add_argument("--scan-scroll", type=int, nargs="?", const=10, default=None, metavar="PAGES", help="在当前打开的列表先归零到顶，再向下自动拖拽翻页到底连续扫描（默认最多 10 页）")
    parser.add_argument("--auto-scan", "-a", type=int, nargs="?", const=10, default=None, metavar="PAGES", help="【每日一键扫库】自动切换『我的/好友/协会』标签，每栏先归零到顶再一路翻到底扫描入库")
    parser.add_argument("--delay", type=float, default=2.5, help="运行自动翻页前的准备倒计时秒数（默认 2.5s，留出切回游戏窗口的时间）")
    args = parser.parse_args()

    chars, rules, rel_scores, entries_catalog = load_static_db()

    if args.auto_scan is not None:
        res = scan_notes_scrolling(args.auto_scan, chars, entries_catalog, auto_tabs=True, countdown_sec=args.delay)
        if not res.get("ok"):
            print(f"⚠️ 一键自动扫库失败：{res.get('error')}")
        else:
            print(f"✅ {res.get('summary')}")
        return

    if args.scan_scroll is not None:
        res = scan_notes_scrolling(args.scan_scroll, chars, entries_catalog, auto_tabs=False, countdown_sec=args.delay)
        if not res.get("ok"):
            print(f"⚠️ 翻页扫描失败：{res.get('error')}")
        else:
            print(f"✅ {res.get('summary')}")
        return

    if args.scan is not None:
        img_p = args.scan if args.scan else None
        res = scan_notes_from_screen(img_p, chars, entries_catalog)
        if not res.get("ok"):
            print(f"⚠️ 画面扫描失败：{res.get('error')}")
        else:
            print(f"✅ [{res.get('screen_type')}] {res.get('summary')}")
        return

    pool = sync_note_and_actor_pool(chars, entries_catalog)

    if args.pool:
        print("=" * 92)
        print(f"📗 自备笔记池（共 {len(pool['own_notes'])} 本，自动回收阈值：保留 ≥{pool['min_kept_rank']}阶）：")
        for n in sorted(pool["own_notes"].values(), key=lambda x: -int(x["score"])):
            hl = format_note_highlights(n, get_char_rec_stat_ids(chars.get(int(n["actor_id"]), {})))
            ht_str = format_harmony_targets(n, chars)
            print(
                f"  [自备] {n['actor_name']}({n['actor_id']}) | {QUALITY_NAMES.get(n['rank'], '')} {n['score']}分 | {ht_str} | {hl} (nid:{n['note_id']})"
            )
        print("-" * 92)
        print(f"🤝 助战/好友借用笔记池（共 {len(pool['borrowed_notes'])} 本）：")
        for n in sorted(pool["borrowed_notes"].values(), key=lambda x: -int(x["score"])):
            hl = format_note_highlights(n, get_char_rec_stat_ids(chars.get(int(n["actor_id"]), {})))
            ht_str = format_harmony_targets(n, chars)
            _, src_long = get_borrow_source_tag(n)
            src_prefix = src_long or "借"
            print(
                f"  [{src_prefix}:{n.get('friend', '助战')}] {n['actor_name']}({n['actor_id']}) | {QUALITY_NAMES.get(n['rank'], '')} {n['score']}分 | {ht_str} | {hl} (nid:{n['note_id']})"
            )
        print("=" * 92)
        return

    if args.note:
        print(analyze_single_note_activation(args.note, chars, rules, rel_scores, pool))
        return

    if args.auto_breeder:
        cid = resolve_character_id(args.auto_breeder, chars)
        if not cid:
            print(f"⚠️ 未找到匹配的球员：{args.auto_breeder}")
            return
        print(format_auto_breeder_terminal(cid, chars, rel_scores, pool))
        return

    if args.loop_plan:
        print(format_same_pos_loop_plan(chars, rules, rel_scores, pool, pos_filter=args.pos))
        return

    if args.char:
        cid = resolve_character_id(args.char, chars)
        if not cid:
            print(f"⚠️ 未找到匹配的球员：{args.char}")
            return
        b_scope = getattr(args, "borrow_scope", "auto") or "auto"
        b_quota = load_live_note_borrow_quota() if b_scope != "all" else None
        adv = recommend_notes_for_character(
            cid, chars, rules, rel_scores, pool,
            target_pos=(args.pos or ""),
            borrow_quota=b_quota,
            borrow_scope=b_scope,
        )
        print(format_character_note_advice_terminal(adv))
        return

    # 默认或 --plan 时输出养成循环规划器；若在最近日志中检测到最后选中的角色，也顺带附上该角色的开局配对建议
    print(analyze_breeding_cycle(chars, rules, rel_scores, pool))


if __name__ == "__main__":
    main()
