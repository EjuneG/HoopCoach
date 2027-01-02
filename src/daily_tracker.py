"""
每日进度纯只读追踪器（仅读取游戏明文日志，零进程注入）。

追踪范围（按游戏凌晨 05:00 日切）：
1. 圣山模拟战（每日 3 次）：`match_mirror.sc_point_challenge_match_result` (`ok = true`)
2. 竞技场（每日 5 次）：优先读取服务器快照 `pvp.sc_pvp_info` (`challenge_count` 剩余次数)，
   兜底统计 `pvp.cs_challenge_pvp` (`ok = true`)
3. 器材借用（每日 6 次 = 好友 3 + 协会 3）与笔记借用（每日 6 次 = 好友 3 + 协会 3）：
   - 手动育成：`education.cs_start_education` 请求中的 `borrow_*_eid` / `*_source_type`
     配对 `dispatch: education.cs_start_education` (`ok = true`)
   - 自动育成：最近一次 `education.cs_preview_auto_education` 请求中的借用来源
     配对 `dispatch: education.cs_start_auto_education` (`ok = true`)
   - 来源映射（实机 EDU_MODEL 核销）：`source_type = 1` 好友，`source_type = 2` 协会。

支持文件字节偏移级增量续读缓存与当日手动补记（跨 05:00 自动归零）。
"""

from __future__ import annotations

import datetime
import glob
import json
import os
import re
import threading
from typing import Any, Dict, List, Optional, Tuple

try:
    from src.storage_io import atomic_write_json
except ImportError:
    from storage_io import atomic_write_json  # type: ignore

try:
    from src.platform_compat import find_game_log_dir
except ImportError:
    try:
        from platform_compat import find_game_log_dir  # type: ignore
    except ImportError:
        find_game_log_dir = None  # type: ignore

try:
    from src import profile_store as _profile_store
except ImportError:
    try:
        import profile_store as _profile_store  # type: ignore
    except ImportError:
        _profile_store = None  # type: ignore

try:
    from src.edu_log_parser import RoleIdentityTracker as _RoleIdentityTracker
except ImportError:
    try:
        from edu_log_parser import RoleIdentityTracker as _RoleIdentityTracker  # type: ignore
    except ImportError:
        _RoleIdentityTracker = None  # type: ignore


SCHEMA_VERSION = 1
DAILY_RESET_HOUR = 5  # 每日 05:00 重置

HOLY_MOUNTAIN_TARGET = 3
ARENA_TARGET = 5
BORROW_FRIEND_TARGET = 3
BORROW_GUILD_TARGET = 3
BORROW_TOTAL_TARGET = BORROW_FRIEND_TARGET + BORROW_GUILD_TARGET

SOURCE_FRIEND = 1
SOURCE_GUILD = 2

MAX_SCAN_LOG_FILES = 8
MANUAL_START_MATCH_WINDOW_SEC = 30.0
AUTO_PREVIEW_MATCH_WINDOW_SEC = 600.0

MANUAL_OVERRIDE_KEYS = (
    "holy_mountain",
    "arena",
    "equip_friend",
    "equip_guild",
    "note_friend",
    "note_guild",
)

_TS_RE = re.compile(r"^\[(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\]")
_NETWORK_PROTO_RE = re.compile(
    r"\[NETWORK\]\s+(request_call|dispatch):\s+"
    r"(pvp\.sc_pvp_info"
    r"|pvp\.cs_challenge_pvp"
    r"|match_mirror\.sc_point_challenge_match_result"
    r"|education\.cs_start_education"
    r"|education\.cs_preview_auto_education"
    r"|education\.cs_start_auto_education)\b"
)
_CHALLENGE_COUNT_RE = re.compile(r"\bchallenge_count\s*=\s*(\d+)")
_OK_TRUE_RE = re.compile(r"\bok\s*=\s*true\b")
_TOTAL_POINT_RE = re.compile(r"\btotal_point\s*=\s*(\d+)")
_BORROW_NOTE_EID_RE = re.compile(r"\bborrow_note_eid\s*=\s*(\d+)")
_NOTE_SOURCE_TYPE_RE = re.compile(r"\bnote_source_type\s*=\s*(\d+)")
_BORROW_SUP_EID_RE = re.compile(r"\bborrow_supactor_eid\s*=\s*(\d+)")
_SUP_SOURCE_TYPE_RE = re.compile(r"\bsupactor_source_type\s*=\s*(\d+)")

_LOCK = threading.RLock()


def get_game_day_bounds(
    now_dt: Optional[datetime.datetime] = None,
    reset_hour: int = DAILY_RESET_HOUR,
) -> Tuple[str, datetime.datetime, datetime.datetime]:
    """返回当前游戏日 (day_key, day_start, day_end)，按本地时间每日 reset_hour:00 切日。"""
    now = now_dt if now_dt is not None else datetime.datetime.now()
    if now.tzinfo is not None:
        now = now.replace(tzinfo=None)
    today_reset = now.replace(hour=reset_hour, minute=0, second=0, microsecond=0)
    if now < today_reset:
        day_start = today_reset - datetime.timedelta(days=1)
    else:
        day_start = today_reset
    day_end = day_start + datetime.timedelta(days=1)
    return day_start.strftime("%Y-%m-%d"), day_start, day_end


def _infer_log_datetime(
    month: int,
    day: int,
    hour: int,
    minute: int,
    second: int,
    ref_dt: datetime.datetime,
) -> Optional[datetime.datetime]:
    """根据日志文件的参考年份将 `[MM-DD HH:MM:SS]` 转为 naive datetime，兼容跨年边界。"""
    year = ref_dt.year
    if ref_dt.month == 1 and month == 12:
        year -= 1
    elif ref_dt.month == 12 and month == 1:
        year += 1
    try:
        return datetime.datetime(year, month, day, hour, minute, second)
    except ValueError:
        return None


def _empty_file_summary() -> Dict[str, Any]:
    return {
        "holy_mountain_done": 0,
        "holy_mountain_best_point": 0,
        "pvp_events": 0,
        "pvp_snapshot_ts": None,
        "pvp_snapshot_remaining": None,
        "edu_runs_today": 0,
        "equip_friend": 0,
        "equip_guild": 0,
        "note_friend": 0,
        "note_guild": 0,
        "note_borrowed_eids": [],
    }


def _empty_overrides() -> Dict[str, int]:
    return {k: 0 for k in MANUAL_OVERRIDE_KEYS}


def _default_cache(day_key: str) -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "day_key": day_key,
        "file_cache": {},
        "manual_overrides": _empty_overrides(),
    }


def _load_cache(cache_file: str, day_key: str) -> Dict[str, Any]:
    if not cache_file or not os.path.exists(cache_file):
        return _default_cache(day_key)
    try:
        with open(cache_file, "r", encoding="utf-8") as f:
            raw = json.load(f)
        if not isinstance(raw, dict):
            return _default_cache(day_key)
        if raw.get("schema_version") != SCHEMA_VERSION or raw.get("day_key") != day_key:
            return _default_cache(day_key)
        fc = raw.get("file_cache")
        mo = raw.get("manual_overrides")
        cleaned_mo = _empty_overrides()
        if isinstance(mo, dict):
            for k in MANUAL_OVERRIDE_KEYS:
                try:
                    cleaned_mo[k] = int(mo.get(k, 0) or 0)
                except (TypeError, ValueError):
                    cleaned_mo[k] = 0
        return {
            "schema_version": SCHEMA_VERSION,
            "day_key": day_key,
            "file_cache": fc if isinstance(fc, dict) else {},
            "manual_overrides": cleaned_mo,
        }
    except Exception:
        return _default_cache(day_key)


def _save_cache(cache_file: str, data: Dict[str, Any]) -> None:
    if not cache_file:
        return
    try:
        atomic_write_json(cache_file, data)
    except Exception:
        pass


def _extract_borrow_details(block_text: str) -> Tuple[Optional[int], Optional[int], Optional[int]]:
    """从开局/预览请求块提取 (note_source_type, supactor_source_type, borrow_note_eid)。未借用返回 None。"""
    note_src: Optional[int] = None
    sup_src: Optional[int] = None
    note_eid: Optional[int] = None

    m_note_eid = _BORROW_NOTE_EID_RE.search(block_text)
    if m_note_eid:
        eid_val = int(m_note_eid.group(1))
        if eid_val > 0:
            note_eid = eid_val
            m_ns = _NOTE_SOURCE_TYPE_RE.search(block_text)
            if m_ns:
                src_val = int(m_ns.group(1))
                if src_val in (SOURCE_FRIEND, SOURCE_GUILD):
                    note_src = src_val

    m_sup_eid = _BORROW_SUP_EID_RE.search(block_text)
    if m_sup_eid and int(m_sup_eid.group(1)) > 0:
        m_ss = _SUP_SOURCE_TYPE_RE.search(block_text)
        if m_ss:
            src_val = int(m_ss.group(1))
            if src_val in (SOURCE_FRIEND, SOURCE_GUILD):
                sup_src = src_val

    return note_src, sup_src, note_eid


def _extract_borrow_sources(block_text: str) -> Tuple[Optional[int], Optional[int]]:
    """从开局/预览请求块提取 (note_source_type, supactor_source_type)。未借用返回 None。"""
    note_src, sup_src, _ = _extract_borrow_details(block_text)
    return note_src, sup_src


def _apply_borrow_counts(
    summary: Dict[str, Any],
    note_src: Optional[int],
    sup_src: Optional[int],
    note_eid: Optional[int] = None,
) -> None:
    if note_src == SOURCE_FRIEND:
        summary["note_friend"] += 1
    elif note_src == SOURCE_GUILD:
        summary["note_guild"] += 1
    if note_eid and int(note_eid) > 0:
        eids = summary.setdefault("note_borrowed_eids", [])
        eid_int = int(note_eid)
        if eid_int not in eids:
            eids.append(eid_int)
    if sup_src == SOURCE_FRIEND:
        summary["equip_friend"] += 1
    elif sup_src == SOURCE_GUILD:
        summary["equip_guild"] += 1


def _resolve_role_filter(
    *,
    role_id: Optional[str] = None,
    base_dir: Optional[str] = None,
    cache_file: str = "",
) -> Tuple[str, bool]:
    """解析日常进度统计的账号隔离过滤条件 (target_role_id, is_primary_active)。

    约定：
    - 显式传 `role_id=""` 关闭账号过滤；显式传非空 `role_id` 精确按该账号过滤。
    - 未传 `role_id` 时：仅当显式传入 `base_dir`、或 `cache_file` 为空/位于当前 profile `base_dir` 之下时，
      读取 `profile_store` 当前活跃账号身份（防止隔离在临时目录中的单测误读宿主机 `profiles.json`）。
    """
    if _profile_store is None:
        return ("", True)
    if role_id is not None:
        norm_rid = _profile_store.normalize_role_id(role_id)
        if not norm_rid:
            return ("", True)
        try:
            primary_rid = _profile_store.get_primary_role_id(base_dir=base_dir)
        except Exception:
            primary_rid = ""
        is_primary = (not primary_rid) or (norm_rid == primary_rid)
        return (norm_rid, is_primary)

    if base_dir is None and cache_file:
        try:
            root_dir = os.path.abspath(_profile_store.get_base_dir())
            cf_abs = os.path.abspath(cache_file)
            if os.path.commonpath([root_dir, cf_abs]) != root_dir:
                return ("", True)
        except Exception:
            return ("", True)

    try:
        active_rid = _profile_store.get_active_role_id(base_dir=base_dir)
        if not active_rid:
            return ("", True)
        is_primary = bool(_profile_store.is_primary_profile(base_dir=base_dir))
        return (active_rid, is_primary)
    except Exception:
        return ("", True)


def _parse_log_file_incremental(
    file_path: str,
    day_start: datetime.datetime,
    day_end: datetime.datetime,
    prev_entry: Optional[Dict[str, Any]] = None,
    *,
    target_role_id: str = "",
    is_primary_active: bool = True,
) -> Dict[str, Any]:
    """流式增量解析单个日志文件中落在 [day_start, day_end) 内的日常事件（支持同日/同日志多账号隔离）。"""
    st = os.stat(file_path)
    file_size = st.st_size
    mtime_ns = st.st_mtime_ns
    ref_dt = datetime.datetime.fromtimestamp(st.st_mtime)

    role_filter_sig = f"{target_role_id}|{1 if is_primary_active else 0}"
    prev_summary = prev_entry.get("summary") if isinstance(prev_entry, dict) else None
    has_eid_field = isinstance(prev_summary, dict) and isinstance(prev_summary.get("note_borrowed_eids"), list)
    same_role_sig = (
        isinstance(prev_entry, dict)
        and prev_entry.get("role_filter_sig") == role_filter_sig
        and isinstance(prev_entry.get("cur_role_id"), str)
    )

    if (
        prev_entry
        and prev_entry.get("size") == file_size
        and prev_entry.get("mtime_ns") == mtime_ns
        and has_eid_field
        and same_role_sig
    ):
        return prev_entry

    start_offset = 0
    summary = _empty_file_summary()
    pending_manual: Optional[Dict[str, Any]] = None
    last_auto_preview: Optional[Dict[str, Any]] = None
    role_tracker = _RoleIdentityTracker() if (target_role_id and _RoleIdentityTracker is not None) else None

    if (
        prev_entry
        and has_eid_field
        and same_role_sig
        and isinstance(prev_entry.get("offset"), int)
        and 0 < prev_entry["offset"] <= file_size
    ):
        start_offset = prev_entry["offset"]
        summary = dict(_empty_file_summary())
        summary.update(prev_summary)
        summary["note_borrowed_eids"] = list(prev_summary.get("note_borrowed_eids") or [])
        if isinstance(prev_entry.get("pending_manual"), dict):
            pending_manual = dict(prev_entry["pending_manual"])
        if isinstance(prev_entry.get("last_auto_preview"), dict):
            last_auto_preview = dict(prev_entry["last_auto_preview"])
        if role_tracker is not None:
            role_tracker.role_id = str(prev_entry.get("cur_role_id") or "")
            role_tracker.uid = str(prev_entry.get("cur_uid") or "")

    active_block: Optional[Dict[str, Any]] = None
    role_pending_start_pos: Optional[int] = None
    committed_offset = start_offset

    def _belongs_to_target() -> bool:
        if not target_role_id or role_tracker is None:
            return True
        cur_rid = role_tracker.role_id
        if cur_rid:
            return cur_rid == target_role_id
        return bool(is_primary_active)

    def _flush_block(blk: Dict[str, Any]) -> None:
        nonlocal pending_manual, last_auto_preview
        if not _belongs_to_target():
            return
        direction = blk["direction"]
        proto = blk["proto"]
        ts_epoch = blk["ts_epoch"]
        in_day = blk["in_day"]
        text = "\n".join(blk["lines"])

        if direction == "request_call":
            if proto == "education.cs_start_education":
                note_src, sup_src, note_eid = _extract_borrow_details(text)
                pending_manual = {
                    "ts": ts_epoch,
                    "note_src": note_src,
                    "sup_src": sup_src,
                    "note_eid": note_eid,
                }
            elif proto == "education.cs_preview_auto_education":
                note_src, sup_src, note_eid = _extract_borrow_details(text)
                last_auto_preview = {
                    "ts": ts_epoch,
                    "note_src": note_src,
                    "sup_src": sup_src,
                    "note_eid": note_eid,
                }
            return

        # direction == "dispatch"
        if not in_day:
            if proto == "education.cs_start_education":
                pending_manual = None
            return

        if proto == "pvp.sc_pvp_info":
            m_cnt = _CHALLENGE_COUNT_RE.search(text)
            if m_cnt:
                rem = int(m_cnt.group(1))
                prev_ts = summary.get("pvp_snapshot_ts")
                if prev_ts is None or ts_epoch >= prev_ts:
                    summary["pvp_snapshot_ts"] = ts_epoch
                    summary["pvp_snapshot_remaining"] = rem
        elif proto == "pvp.cs_challenge_pvp":
            if _OK_TRUE_RE.search(text):
                summary["pvp_events"] += 1
        elif proto == "match_mirror.sc_point_challenge_match_result":
            if _OK_TRUE_RE.search(text):
                summary["holy_mountain_done"] += 1
                m_pt = _TOTAL_POINT_RE.search(text)
                if m_pt:
                    pt = int(m_pt.group(1))
                    if pt > int(summary.get("holy_mountain_best_point") or 0):
                        summary["holy_mountain_best_point"] = pt
        elif proto == "education.cs_start_education":
            if _OK_TRUE_RE.search(text):
                summary["edu_runs_today"] += 1
                if (
                    pending_manual is not None
                    and abs(ts_epoch - float(pending_manual.get("ts", 0))) <= MANUAL_START_MATCH_WINDOW_SEC
                ):
                    _apply_borrow_counts(
                        summary,
                        pending_manual.get("note_src"),
                        pending_manual.get("sup_src"),
                        pending_manual.get("note_eid"),
                    )
            pending_manual = None
        elif proto == "education.cs_start_auto_education":
            if _OK_TRUE_RE.search(text):
                summary["edu_runs_today"] += 1
                if (
                    last_auto_preview is not None
                    and 0.0 <= (ts_epoch - float(last_auto_preview.get("ts", 0))) <= AUTO_PREVIEW_MATCH_WINDOW_SEC
                ):
                    _apply_borrow_counts(
                        summary,
                        last_auto_preview.get("note_src"),
                        last_auto_preview.get("sup_src"),
                        last_auto_preview.get("note_eid"),
                    )

    with open(file_path, "rb") as fp:
        if start_offset > 0:
            fp.seek(start_offset)
        while True:
            line_start_pos = fp.tell()
            raw_line = fp.readline()
            if not raw_line:
                break

            decoded_line: Optional[str] = None
            if active_block is not None:
                decoded_line = raw_line.decode("utf-8", errors="ignore")
                stripped = decoded_line.strip()
                if stripped.startswith("}"):
                    active_block["lines"].append(decoded_line)
                    _flush_block(active_block)
                    active_block = None
                    committed_offset = fp.tell()
                    continue
                if stripped.startswith("UnityEngine") or (decoded_line.startswith("[") and _TS_RE.match(decoded_line)):
                    _flush_block(active_block)
                    active_block = None
                    # 继续检查当前行是否是新的协议头或登录身份行
                else:
                    active_block["lines"].append(decoded_line)
                    if len(active_block["lines"]) >= 40:
                        _flush_block(active_block)
                        active_block = None
                        committed_offset = fp.tell()
                    continue

            # 同日/同日志多账号身份追踪（不受 [NETWORK] 跳过影响，覆盖 cs_choose_role / sc_enter_game / CommitEvent）
            if role_tracker is not None and (
                role_tracker._pending_kind is not None
                or b"cs_choose_role" in raw_line
                or b"sc_enter_game" in raw_line
                or b"CommitEvent" in raw_line
            ):
                if decoded_line is None:
                    decoded_line = raw_line.decode("utf-8", errors="ignore")
                prev_rid = role_tracker.role_id
                was_pending = role_tracker._pending_kind is not None
                role_tracker.feed_line(decoded_line)
                if not was_pending and role_tracker._pending_kind is not None:
                    role_pending_start_pos = line_start_pos
                elif role_tracker._pending_kind is None:
                    role_pending_start_pos = None
                if role_tracker.role_id != prev_rid and prev_rid:
                    # 同一日志中发生真实切号时立即清空挂起的开局/自动预览借用请求，杜绝跨号串配额
                    pending_manual = None
                    last_auto_preview = None

            # 字节级快速跳过无关行（避免对海量日志逐行 UTF-8 解码）
            if b"[NETWORK]" not in raw_line:
                continue

            line = decoded_line if decoded_line is not None else raw_line.decode("utf-8", errors="ignore")
            m_proto = _NETWORK_PROTO_RE.search(line)
            if not m_proto:
                continue

            m_ts = _TS_RE.match(line)
            if not m_ts:
                continue

            dt = _infer_log_datetime(
                int(m_ts.group(1)),
                int(m_ts.group(2)),
                int(m_ts.group(3)),
                int(m_ts.group(4)),
                int(m_ts.group(5)),
                ref_dt,
            )
            if dt is None:
                continue

            line_end_pos = fp.tell()
            blk = {
                "direction": m_proto.group(1),
                "proto": m_proto.group(2),
                "ts_epoch": dt.timestamp(),
                "in_day": day_start <= dt < day_end,
                "lines": [line],
                "start_pos": line_start_pos,
            }
            # 单行完整表（如 `{challenge_count = 5}` 或 `nil` 或 `{}`）直接结束
            after_proto = line[m_proto.end():]
            if ("{" in after_proto and "}" in after_proto) or "{" not in after_proto:
                _flush_block(blk)
                committed_offset = line_end_pos
            else:
                active_block = blk

        # 如果文件末尾正好停在一个未闭合的多行块或登录块上，不推进 committed_offset，下次写入补全后再读
        if active_block is not None:
            committed_offset = active_block["start_pos"]
        elif role_tracker is not None and role_tracker._pending_kind is not None and role_pending_start_pos is not None:
            committed_offset = role_pending_start_pos
        else:
            committed_offset = fp.tell()

    return {
        "size": file_size,
        "mtime_ns": mtime_ns,
        "offset": committed_offset,
        "role_filter_sig": role_filter_sig,
        "cur_role_id": role_tracker.role_id if role_tracker is not None else "",
        "cur_uid": role_tracker.uid if role_tracker is not None else "",
        "summary": summary,
        "pending_manual": pending_manual,
        "last_auto_preview": last_auto_preview,
    }


def _select_candidate_logs(logs_dir: str, day_start: datetime.datetime) -> List[str]:
    if not logs_dir or not os.path.isdir(logs_dir):
        return []
    cutoff_ts = day_start.timestamp() - 3600.0
    candidates: List[Tuple[float, str]] = []
    for path in glob.glob(os.path.join(logs_dir, "*.txt")):
        try:
            mt = os.path.getmtime(path)
        except OSError:
            continue
        if mt >= cutoff_ts:
            candidates.append((mt, path))
    candidates.sort(key=lambda item: item[0], reverse=True)
    selected = [p for _, p in candidates[:MAX_SCAN_LOG_FILES]]
    selected.reverse()  # 按时间从早到晚汇总
    return selected


def _resolve_logs_dir(logs_dir: Optional[str]) -> Optional[str]:
    if logs_dir:
        return logs_dir
    if find_game_log_dir is not None:
        try:
            return find_game_log_dir()
        except Exception:
            return None
    return None


def _compose_progress_payload(
    day_key: str,
    logs_found: bool,
    scanned_files: int,
    agg: Dict[str, Any],
    overrides: Dict[str, int],
    now_dt: datetime.datetime,
    day_start_ts: float = 0.0,
) -> Dict[str, Any]:
    # 1. 圣山模拟战（3 次）
    hm_log = int(agg["holy_mountain_done"])
    hm_delta = int(overrides.get("holy_mountain", 0))
    hm_done = max(0, hm_log + hm_delta)
    hm_rem = max(0, HOLY_MOUNTAIN_TARGET - hm_done)
    hm_completed = hm_done >= HOLY_MOUNTAIN_TARGET

    # 2. 竞技场（5 次）：服务器快照优先，日志事件兜底
    has_srv_pvp = agg["pvp_snapshot_remaining"] is not None
    if has_srv_pvp:
        srv_rem = max(0, int(agg["pvp_snapshot_remaining"]))
        arena_log = max(0, ARENA_TARGET - srv_rem)
        arena_source = "server_snapshot"
    else:
        srv_rem = None
        arena_log = int(agg["pvp_events"])
        arena_source = "pc_log"
    arena_delta = int(overrides.get("arena", 0))
    arena_done = max(0, arena_log + arena_delta)
    if has_srv_pvp and arena_delta == 0:
        arena_rem = srv_rem
    else:
        arena_rem = max(0, ARENA_TARGET - arena_done)
    arena_completed = arena_rem == 0

    # 3. 器材借用（好友 3 + 协会 3 = 6）
    ef_log = int(agg["equip_friend"])
    ef_delta = int(overrides.get("equip_friend", 0))
    ef_done = max(0, ef_log + ef_delta)
    ef_rem = max(0, BORROW_FRIEND_TARGET - ef_done)

    eg_log = int(agg["equip_guild"])
    eg_delta = int(overrides.get("equip_guild", 0))
    eg_done = max(0, eg_log + eg_delta)
    eg_rem = max(0, BORROW_GUILD_TARGET - eg_done)

    equip_done = ef_done + eg_done
    equip_rem = ef_rem + eg_rem

    # 4. 笔记借用（好友 3 + 协会 3 = 6）
    nf_log = int(agg["note_friend"])
    nf_delta = int(overrides.get("note_friend", 0))
    nf_done = max(0, nf_log + nf_delta)
    nf_rem = max(0, BORROW_FRIEND_TARGET - nf_done)

    ng_log = int(agg["note_guild"])
    ng_delta = int(overrides.get("note_guild", 0))
    ng_done = max(0, ng_log + ng_delta)
    ng_rem = max(0, BORROW_GUILD_TARGET - ng_done)

    note_done = nf_done + ng_done
    note_rem = nf_rem + ng_rem

    has_manual_override = any(int(overrides.get(k, 0)) != 0 for k in MANUAL_OVERRIDE_KEYS)

    note_borrowed_eids = sorted({int(x) for x in (agg.get("note_borrowed_eids") or []) if int(x) > 0})

    return {
        "day_key": day_key,
        "day_start_ts": float(day_start_ts),
        "reset_hour": DAILY_RESET_HOUR,
        "reset_label": f"{DAILY_RESET_HOUR:02d}:00 重置",
        "logs_found": logs_found,
        "scanned_files": scanned_files,
        "edu_runs_today": int(agg["edu_runs_today"]),
        "core_all_done": bool(hm_completed and arena_completed),
        "has_manual_override": has_manual_override,
        "updated_at": now_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "holy_mountain": {
            "done": hm_done,
            "log_done": hm_log,
            "manual_delta": hm_delta,
            "target": HOLY_MOUNTAIN_TARGET,
            "remaining": hm_rem,
            "completed": hm_completed,
            "best_point": int(agg["holy_mountain_best_point"]),
            "source": "pc_log",
        },
        "arena": {
            "done": arena_done,
            "log_done": arena_log,
            "manual_delta": arena_delta,
            "target": ARENA_TARGET,
            "remaining": arena_rem,
            "completed": arena_completed,
            "server_remaining": srv_rem,
            "has_server_snapshot": has_srv_pvp,
            "source": arena_source,
        },
        "equip_borrow": {
            "done": equip_done,
            "log_done": ef_log + eg_log,
            "manual_delta": ef_delta + eg_delta,
            "target": BORROW_TOTAL_TARGET,
            "remaining": equip_rem,
            "completed": equip_rem == 0,
            "friend": {
                "done": ef_done,
                "log_done": ef_log,
                "manual_delta": ef_delta,
                "target": BORROW_FRIEND_TARGET,
                "remaining": ef_rem,
            },
            "guild": {
                "done": eg_done,
                "log_done": eg_log,
                "manual_delta": eg_delta,
                "target": BORROW_GUILD_TARGET,
                "remaining": eg_rem,
            },
            "source": "pc_log",
        },
        "note_borrow": {
            "done": note_done,
            "log_done": nf_log + ng_log,
            "manual_delta": nf_delta + ng_delta,
            "target": BORROW_TOTAL_TARGET,
            "remaining": note_rem,
            "completed": note_rem == 0,
            "friend": {
                "done": nf_done,
                "log_done": nf_log,
                "manual_delta": nf_delta,
                "target": BORROW_FRIEND_TARGET,
                "remaining": nf_rem,
            },
            "guild": {
                "done": ng_done,
                "log_done": ng_log,
                "manual_delta": ng_delta,
                "target": BORROW_GUILD_TARGET,
                "remaining": ng_rem,
            },
            "borrowed_eids": note_borrowed_eids,
            "source": "pc_log",
        },
    }


def _scan_and_aggregate(
    logs_dir: Optional[str],
    cache_file: str,
    now_dt: Optional[datetime.datetime] = None,
    *,
    role_id: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> Tuple[str, float, bool, int, Dict[str, Any], Dict[str, Any], datetime.datetime]:
    now = now_dt if now_dt is not None else datetime.datetime.now()
    if now.tzinfo is not None:
        now = now.replace(tzinfo=None)
    day_key, day_start, day_end = get_game_day_bounds(now)
    cache = _load_cache(cache_file, day_key)
    file_cache: Dict[str, Any] = cache["file_cache"]
    target_role_id, is_primary_active = _resolve_role_filter(
        role_id=role_id,
        base_dir=base_dir,
        cache_file=cache_file,
    )

    resolved_dir = _resolve_logs_dir(logs_dir)
    log_files = _select_candidate_logs(resolved_dir or "", day_start)
    logs_found = bool(resolved_dir and os.path.isdir(resolved_dir))

    agg = _empty_file_summary()
    cache_dirty = False
    active_names = set()

    for path in log_files:
        bn = os.path.basename(path)
        active_names.add(bn)
        prev = file_cache.get(bn)
        try:
            updated = _parse_log_file_incremental(
                path,
                day_start,
                day_end,
                prev,
                target_role_id=target_role_id,
                is_primary_active=is_primary_active,
            )
        except OSError:
            continue
        if updated is not prev:
            file_cache[bn] = updated
            cache_dirty = True
        s = updated["summary"]
        agg["holy_mountain_done"] += int(s.get("holy_mountain_done", 0))
        if int(s.get("holy_mountain_best_point", 0)) > agg["holy_mountain_best_point"]:
            agg["holy_mountain_best_point"] = int(s.get("holy_mountain_best_point", 0))
        agg["pvp_events"] += int(s.get("pvp_events", 0))
        snap_ts = s.get("pvp_snapshot_ts")
        snap_rem = s.get("pvp_snapshot_remaining")
        if snap_ts is not None and snap_rem is not None:
            if agg["pvp_snapshot_ts"] is None or float(snap_ts) >= float(agg["pvp_snapshot_ts"]):
                agg["pvp_snapshot_ts"] = float(snap_ts)
                agg["pvp_snapshot_remaining"] = int(snap_rem)
        agg["edu_runs_today"] += int(s.get("edu_runs_today", 0))
        agg["equip_friend"] += int(s.get("equip_friend", 0))
        agg["equip_guild"] += int(s.get("equip_guild", 0))
        agg["note_friend"] += int(s.get("note_friend", 0))
        agg["note_guild"] += int(s.get("note_guild", 0))
        for raw_eid in (s.get("note_borrowed_eids") or []):
            try:
                eid_i = int(raw_eid)
            except (TypeError, ValueError):
                continue
            if eid_i > 0 and eid_i not in agg["note_borrowed_eids"]:
                agg["note_borrowed_eids"].append(eid_i)

    # 清理当日已不存在的旧文件缓存
    stale = [k for k in list(file_cache.keys()) if k not in active_names]
    if stale:
        for k in stale:
            file_cache.pop(k, None)
        cache_dirty = True

    if cache_dirty or (cache_file and not os.path.exists(cache_file)):
        _save_cache(cache_file, cache)

    return day_key, day_start.timestamp(), logs_found, len(log_files), agg, cache, now


def get_daily_progress(
    logs_dir: Optional[str] = None,
    cache_file: str = "",
    now_dt: Optional[datetime.datetime] = None,
    *,
    role_id: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """获取当前游戏日（05:00 重置）的 4 项核心日常与借用进度。"""
    with _LOCK:
        day_key, day_start_ts, logs_found, scanned, agg, cache, now = _scan_and_aggregate(
            logs_dir=logs_dir,
            cache_file=cache_file,
            now_dt=now_dt,
            role_id=role_id,
            base_dir=base_dir,
        )
        return _compose_progress_payload(
            day_key=day_key,
            logs_found=logs_found,
            scanned_files=scanned,
            agg=agg,
            overrides=cache["manual_overrides"],
            now_dt=now,
            day_start_ts=day_start_ts,
        )


def adjust_daily_progress(
    key: str,
    action: str,
    logs_dir: Optional[str] = None,
    cache_file: str = "",
    now_dt: Optional[datetime.datetime] = None,
    *,
    role_id: Optional[str] = None,
    base_dir: Optional[str] = None,
) -> Dict[str, Any]:
    """
    手动补记/微调当日某项进度（应对手机端完成等跨设备场景），次日 05:00 自动归零。

    key:
      - "holy_mountain" | "arena" | "equip_friend" | "equip_guild" | "note_friend" | "note_guild"
      - "all"（仅支持 action="reset"）
    action:
      - "inc" (+1) | "dec" (-1) | "toggle_done" (未满→补满，已满→归零补记) | "reset" (清除补记)
    """
    valid_actions = ("inc", "dec", "toggle_done", "reset")
    if action not in valid_actions:
        raise ValueError(f"不支持的 action: {action}")
    if key != "all" and key not in MANUAL_OVERRIDE_KEYS:
        raise ValueError(f"不支持的 key: {key}")
    if key == "all" and action != "reset":
        raise ValueError("key='all' 仅支持 action='reset'")

    with _LOCK:
        day_key, day_start_ts, logs_found, scanned, agg, cache, now = _scan_and_aggregate(
            logs_dir=logs_dir,
            cache_file=cache_file,
            now_dt=now_dt,
            role_id=role_id,
            base_dir=base_dir,
        )
        overrides: Dict[str, int] = cache["manual_overrides"]

        if key == "all":
            for k in MANUAL_OVERRIDE_KEYS:
                overrides[k] = 0
        else:
            # 计算日志基数与该项上限
            if key == "holy_mountain":
                base_val = int(agg["holy_mountain_done"])
                cap = HOLY_MOUNTAIN_TARGET
            elif key == "arena":
                if agg["pvp_snapshot_remaining"] is not None:
                    base_val = max(0, ARENA_TARGET - max(0, int(agg["pvp_snapshot_remaining"])))
                else:
                    base_val = int(agg["pvp_events"])
                cap = ARENA_TARGET
            else:
                base_val = int(agg[key])
                cap = BORROW_FRIEND_TARGET if key.endswith("_friend") else BORROW_GUILD_TARGET

            cur_delta = int(overrides.get(key, 0))
            cur_done = max(0, base_val + cur_delta)

            if action == "reset":
                overrides[key] = 0
            elif action == "inc":
                new_done = min(cap, cur_done + 1)
                overrides[key] = new_done - base_val
            elif action == "dec":
                new_done = max(0, cur_done - 1)
                overrides[key] = new_done - base_val
            elif action == "toggle_done":
                if cur_done >= cap:
                    overrides[key] = 0
                else:
                    overrides[key] = max(0, cap - base_val)

        _save_cache(cache_file, cache)
        return _compose_progress_payload(
            day_key=day_key,
            logs_found=logs_found,
            scanned_files=scanned,
            agg=agg,
            overrides=overrides,
            now_dt=now,
            day_start_ts=day_start_ts,
        )
