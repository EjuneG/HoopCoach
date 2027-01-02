#!/usr/bin/env python3
"""
LQSNCoach — 历史战绩增量归档与 v0.7.0 自学习诊断引擎 (Incremental Run Archiver & Replay Analyzer)
- 自动将每局完赛育成浓缩为 8~12 KB 的结构化 JSON 存入 data/runs/archive/<run_id>.json
- 通过 data/runs/archive_manifest.json 记录已归档日志的 (mtime, size)，日常增量更新无需重扫历史大日志
- 支持 --rebuild 在军师估值模型大版本升级后一键重算全部历史归档
"""

import argparse
import glob
import hashlib
import json
import os
import re
import sys
import threading
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from coach_catalogs import (
    BLIZZARD_BUILDING_ID_META,
    BLIZZARD_WEEKEND_BUILDINGS,
    BLIZZARD_WEEKEND_OPTIONS,
    is_blizzard_chapter,
    resolve_blizzard_gashapon_base_id,
)
from edu_log_parser import (
    extract_role_identity_from_log_file,
    parse_train_cmd_block,  # noqa: F401 (re-export 兼容)
)
from platform_compat import BASE_DIR, resolve_game_dirs
from run_replayer import inspect_log_prefix_boundary, iter_compact_runs_from_log_file
try:
    import profile_store
except ImportError:  # pragma: no cover
    from src import profile_store
try:
    import storage_io
except ImportError:  # pragma: no cover
    from src import storage_io

_, LOG_DIR = resolve_game_dirs(interactive_on_missing=False)
_INITIAL_LOG_DIR = LOG_DIR
_EXTRACT_LOCK = threading.Lock()
RUNS_DIR = os.path.join(BASE_DIR, "data", "runs")
ARCHIVE_DIR = os.path.join(RUNS_DIR, "archive")
MANIFEST_PATH = os.path.join(RUNS_DIR, "archive_manifest.json")
OUT_PATH = os.path.join(RUNS_DIR, "detailed_runs.json")
_INITIAL_RUNS_DIR = RUNS_DIR
_INITIAL_ARCHIVE_DIR = ARCHIVE_DIR
_INITIAL_MANIFEST_PATH = MANIFEST_PATH
_INITIAL_OUT_PATH = OUT_PATH


def _runs_paths_are_overridden() -> bool:
    return (
        RUNS_DIR != _INITIAL_RUNS_DIR
        or ARCHIVE_DIR != _INITIAL_ARCHIVE_DIR
        or MANIFEST_PATH != _INITIAL_MANIFEST_PATH
        or OUT_PATH != _INITIAL_OUT_PATH
    )


def _resolve_runs_paths(
    profile_id: str | None = None,
    *,
    base_dir: str | None = None,
    ensure_dirs: bool = False,
) -> tuple[str, str, str, str]:
    """动态解析指定（或当前激活）账号的 runs/archive/manifest/detailed_runs 路径，兼容测试 monkeypatch。"""
    if _runs_paths_are_overridden() and profile_id is None and base_dir is None:
        runs_dir = RUNS_DIR
        arch_dir = ARCHIVE_DIR if ARCHIVE_DIR != _INITIAL_ARCHIVE_DIR else os.path.join(runs_dir, "archive")
        manifest_path = (
            MANIFEST_PATH
            if MANIFEST_PATH != _INITIAL_MANIFEST_PATH
            else os.path.join(runs_dir, "archive_manifest.json")
        )
        out_path = OUT_PATH if OUT_PATH != _INITIAL_OUT_PATH else os.path.join(runs_dir, "detailed_runs.json")
    else:
        runs_dir = profile_store.get_runs_dir(
            profile_id=profile_id,
            base_dir=base_dir,
            ensure_parent=ensure_dirs,
        )
        arch_dir = os.path.join(runs_dir, "archive")
        manifest_path = os.path.join(runs_dir, "archive_manifest.json")
        out_path = os.path.join(runs_dir, "detailed_runs.json")
    if ensure_dirs:
        os.makedirs(arch_dir, exist_ok=True)
    return runs_dir, arch_dir, manifest_path, out_path

BUILDING_NAMES = {
    0: "周六加训",
    1: "寝室休息",
    2: "器材室",
    3: "街机厅",
    4: "散心/神社",
    5: "体育馆",
    6: "扭蛋机",
    7: "商店",
    8: "打工",
    **{bid: meta["name"] for bid, meta in BLIZZARD_WEEKEND_BUILDINGS.items()},
}


def get_run_chapter_id(run: dict) -> int:
    """获取单局归档的剧本 ID（老记录缺省兼容返回 5=东部地区）。"""
    try:
        val = run.get("chapter_cfg_id")
        return int(val) if val is not None else 5
    except (TypeError, ValueError):
        return 5


def get_run_season_id(run: dict) -> int:
    """获取单局归档的赛季 ID（雪原 ch6/ch7 缺省为 2，老记录缺省兼容返回 1）。"""
    try:
        val = run.get("season_id")
        if val is not None:
            return int(val)
    except (TypeError, ValueError):
        pass
    return 2 if is_blizzard_chapter(get_run_chapter_id(run)) else 1


def get_run_mode_label(run: dict) -> str:
    """返回单局剧本简明标签。"""
    ch_id = get_run_chapter_id(run)
    if ch_id == 7:
        return "雪原普通(ch7)"
    if ch_id == 6:
        return "雪原大师(ch6)"
    if ch_id == 5:
        return "东部(ch5)"
    return f"剧本(ch{ch_id})"


def filter_runs_by_chapter(
    runs: list[dict],
    chapter_cfg_id: int | None = None,
    *,
    season_id: int | None = None,
) -> list[dict]:
    """按 chapter_cfg_id（及可选 season_id）严格隔离筛选同剧本对局，老无字段记录视为 ch5 / s1。"""
    out: list[dict] = []
    for r in runs or []:
        if chapter_cfg_id is not None and get_run_chapter_id(r) != int(chapter_cfg_id):
            continue
        if season_id is not None and get_run_season_id(r) != int(season_id):
            continue
        out.append(r)
    return out


def group_runs_by_chapter(runs: list[dict]) -> dict[tuple[int, int], list[dict]]:
    """按 (season_id, chapter_cfg_id) 分组，防止跨剧本历史基线混算。"""
    groups: dict[tuple[int, int], list[dict]] = {}
    for r in runs or []:
        key = (get_run_season_id(r), get_run_chapter_id(r))
        groups.setdefault(key, []).append(r)
    return groups


def compute_chapter_baseline_stats(
    runs: list[dict],
    chapter_cfg_id: int = 5,
    *,
    season_id: int | None = None,
) -> dict:
    """仅在同一剧本 (chapter_cfg_id + season_id) 范围内计算历史均值/基线统计，严禁跨剧本混算。"""
    scoped = filter_runs_by_chapter(runs, chapter_cfg_id=chapter_cfg_id, season_id=season_id)
    if not scoped:
        return {
            "chapter_cfg_id": int(chapter_cfg_id),
            "season_id": int(season_id) if season_id is not None else (2 if is_blizzard_chapter(chapter_cfg_id) else 1),
            "count": 0,
            "avg_rank": 0.0,
            "avg_stat_sum": 0.0,
            "avg_min_stat": 0.0,
            "avg_turn_ev_loss": 0.0,
            "avg_coach_top2_pct": 0.0,
            "avg_weekend_match_pct": 0.0,
        }
    n = len(scoped)
    return {
        "chapter_cfg_id": int(chapter_cfg_id),
        "season_id": int(season_id) if season_id is not None else get_run_season_id(scoped[0]),
        "count": n,
        "avg_rank": round(sum(float(r.get("final_rank", 0) or 0) for r in scoped) / n, 1),
        "avg_stat_sum": round(sum(float(r.get("stat_sum", 0) or 0) for r in scoped) / n, 1),
        "avg_min_stat": round(sum(float(r.get("min_stat", 0) or 0) for r in scoped) / n, 1),
        "avg_turn_ev_loss": round(sum(float(r.get("avg_turn_ev_loss", 0) or 0) for r in scoped) / n, 1),
        "avg_coach_top2_pct": round(sum(float(r.get("coach_top2_pct", 0) or 0) for r in scoped) / n, 1),
        "avg_weekend_match_pct": round(sum(float(r.get("weekend_match_pct", 0) or 0) for r in scoped) / n, 1),
    }


MANAGER_SUPERPOWER_ENTRY_IDS = (314, 315, 316, 317)
# `[雪原] 雪原的历练`（踏雪游龙）：2026-12-24/25 实机日志验真 5 阶金 entry_id=319、6 阶红 entry_id=320 (entry_type=104)；其余品阶待带入日志验真后补齐
SNOW_RESIST_ENTRY_IDS: tuple[int, ...] = (319, 320)


def _extract_braced_block(seg: str, brace_start: int, max_len: int = 300000) -> str:
    depth = 0
    limit = min(len(seg), brace_start + max_len)
    for i in range(brace_start, limit):
        ch = seg[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return seg[brace_start : i + 1]
    return ""


def _extract_opening_notes(
    seg: str,
    *,
    include_cold_resist: bool = False,
) -> tuple[list[int], list[int], list[int]] | tuple[list[int], list[int], list[int], list[int]]:
    """
    定位当局首个含 edu_note_list 的 [EDU_MODEL] 块，仅从 edu_note_list 子块逐本提取
    (note_score, note_rank, superpower_star[, cold_resist_star])，避免将外层 borrow_note_info 重复统计成 3 本。
    其中 superpower_star 为该本笔记内『经理的超能力』(entry_id 314~317) 的星级之和（未携带为 0）；
    当 include_cold_resist=True 时额外返回每本笔记内『雪原的历练』(SNOW_RESIST_ENTRY_IDS) 的星级之和。
    """
    snow_ids = frozenset(int(x) for x in SNOW_RESIST_ENTRY_IDS)
    for m in re.finditer(r"\[EDU_MODEL\][^\n]*\{", seg):
        blk = _extract_braced_block(seg, m.end() - 1, max_len=300000)
        if not blk or "note_score" not in blk:
            continue
        if "edu_note_list" not in blk and "borrow_note_info" not in blk:
            continue
        scan_blk = blk
        enl_m = re.search(r"edu_note_list\s*=\s*\{", blk)
        if enl_m:
            sub = _extract_braced_block(blk, enl_m.end() - 1, max_len=200000)
            if sub and "note_score" in sub:
                scan_blk = sub
        scores: list[int] = []
        ranks: list[int] = []
        sp_stars: list[int] = []
        cold_stars: list[int] = []
        note_blocks = list(re.finditer(r"note_data\s*=\s*\{", scan_blk))
        if note_blocks:
            for nm in note_blocks:
                nblk = _extract_braced_block(scan_blk, nm.end() - 1, max_len=100000)
                if not nblk:
                    continue
                sm = re.search(r"\bnote_score\s*=\s*(\d+)", nblk)
                if not sm:
                    continue
                scores.append(int(sm.group(1)))
                rm = re.search(r"\bnote_rank\s*=\s*(\d+)", nblk)
                ranks.append(int(rm.group(1)) if rm else 0)
                sp_star = 0
                cold_star = 0
                for em in re.finditer(
                    r"entry_id\s*=\s*(\d+)\b\s*,\s*entry_star_id\s*=\s*(\d+)(?:\s*,\s*entry_type\s*=\s*(\d+))?",
                    nblk,
                    re.S,
                ):
                    eid = int(em.group(1))
                    star = int(em.group(2))
                    etype = int(em.group(3)) if em.group(3) else 0
                    if eid in MANAGER_SUPERPOWER_ENTRY_IDS:
                        sp_star += star
                    if (snow_ids and eid in snow_ids) or etype == 104:
                        cold_star += star
                sp_stars.append(sp_star)
                cold_stars.append(cold_star)
        else:
            for sm in re.finditer(r"\bnote_score\s*=\s*(\d+)", scan_blk):
                scores.append(int(sm.group(1)))
                before_ctx = scan_blk[max(0, sm.start() - 160) : sm.start()]
                rm_before = list(re.finditer(r"\bnote_rank\s*=\s*(\d+)", before_ctx))
                if rm_before:
                    ranks.append(int(rm_before[-1].group(1)))
                else:
                    after_ctx = scan_blk[sm.end() : min(len(scan_blk), sm.end() + 80)]
                    rm_after = re.search(r"\bnote_rank\s*=\s*(\d+)", after_ctx)
                    ranks.append(int(rm_after.group(1)) if rm_after else 0)
                sp_stars.append(0)
                cold_stars.append(0)
        if scores:
            if include_cold_resist:
                return scores, ranks, sp_stars, cold_stars
            return scores, ranks, sp_stars
    if include_cold_resist:
        return [], [], [], []
    return [], [], []


def _extract_opening_note_scores(seg: str) -> list[int]:
    """兼容旧接口：提取开局携带笔记分数列表。"""
    scores, _, _ = _extract_opening_notes(seg)
    return scores


def _extract_note_superpower_stats(seg: str) -> dict:
    """
    精确统计单局笔记词条『经理的超能力』(entry_id = 314/315/316/317) 的：
    - 开局 3 本笔记携带条数与总星数 (carry_count / carry_stars)；
    - 局内每次笔记传承结算 (SwitchState 15 -> note_effect_result_list) 的实际触发次数、总星数与全六维累计属性收益。
    """
    carry_count = 0
    carry_stars = 0
    for m in re.finditer(r"\[EDU_MODEL\][^\n]*\{", seg):
        blk = _extract_braced_block(seg, m.end() - 1, max_len=300000)
        if not blk or "edu_note_list" not in blk:
            continue
        # 仅扫描 edu_note_list 子块（已完整包含自备+借用笔记，避免把外层 borrow_note_info 重复统计一遍）
        enl_m = re.search(r"edu_note_list\s*=\s*\{", blk)
        if not enl_m:
            continue
        enl_blk = _extract_braced_block(blk, enl_m.end() - 1, max_len=200000)
        if not enl_blk:
            continue
        for em in re.finditer(
            r"entry_id\s*=\s*(314|315|316|317)\b\s*,\s*entry_star_id\s*=\s*(\d+)",
            enl_blk,
            re.S,
        ):
            carry_count += 1
            carry_stars += int(em.group(2))
        break

    # 按时间顺序遍历每次 SwitchState 15（笔记传承结算），同时记录结算时所在的 experience_round
    er_positions = [(m.start(), int(m.group(1))) for m in re.finditer(r"\bexperience_round\s*=\s*(\d+)", seg)]
    er_idx = 0
    cur_er = 0
    events: list[dict] = []
    trigger_count = 0
    trigger_stars = 0
    total_stat_gain = 0

    for m in re.finditer(r"\[EDU_MODEL\]_SwitchState\s+进入状态:\s*15\s*\{", seg):
        pos = m.start()
        while er_idx < len(er_positions) and er_positions[er_idx][0] < pos:
            cur_er = er_positions[er_idx][1]
            er_idx += 1
        blk = _extract_braced_block(seg, m.end() - 1, max_len=80000)
        if not blk or "note_effect_result_list" not in blk:
            continue
        items: list[dict] = []
        for hm in re.finditer(
            r"effect_value\s*=\s*(\d+)\s*,\s*entry_id\s*=\s*(314|315|316|317)\b[^}]*?star_id\s*=\s*(\d+)",
            blk,
            re.S,
        ):
            per_stat = int(hm.group(1))
            eid = int(hm.group(2))
            star = int(hm.group(3))
            items.append({"entry_id": eid, "star": star, "per_stat": per_stat})
        ev_stars = sum(x["star"] for x in items)
        ev_stat_gain = sum(x["per_stat"] * 6 for x in items)
        trigger_count += len(items)
        trigger_stars += ev_stars
        total_stat_gain += ev_stat_gain
        events.append({
            "index": len(events) + 1,
            "exp_round": cur_er,
            "count": len(items),
            "stars": ev_stars,
            "stat_gain": ev_stat_gain,
            "items": items,
        })

    return {
        "carry_count": carry_count,
        "carry_stars": carry_stars,
        "trigger_count": trigger_count,
        "trigger_stars": trigger_stars,
        "total_stat_gain": total_stat_gain,
        "settle_count": len(events),
        "events": events,
    }


def _extract_note_cold_resist_stats(seg: str) -> dict:
    """
    双轨统计雪原抗寒词条『雪原的历练』(SNOW_RESIST_ENTRY_IDS) 与未知新剧本词条段 (318 <= entry_id <= 499)：
    - 当 SNOW_RESIST_ENTRY_IDS 已填实机 ID 时，精准统计携带条数/星数、传承结算触发次数/星数与明细；
    - 对尚未纳入已知范围的 318..499 段词条做只读自动捕获（严禁盲猜 ID），便于首份雪原笔记日志即时验真。
    """
    snow_ids = frozenset(int(x) for x in SNOW_RESIST_ENTRY_IDS)
    cold_carry_count = 0
    cold_carry_stars = 0
    extra_carry_stars = 0

    for m in re.finditer(r"\[EDU_MODEL\][^\n]*\{", seg):
        blk = _extract_braced_block(seg, m.end() - 1, max_len=300000)
        if not blk or "edu_note_list" not in blk:
            continue
        enl_m = re.search(r"edu_note_list\s*=\s*\{", blk)
        if not enl_m:
            continue
        enl_blk = _extract_braced_block(blk, enl_m.end() - 1, max_len=200000)
        if not enl_blk:
            continue
        for em in re.finditer(
            r"entry_id\s*=\s*(\d+)\b\s*,\s*entry_star_id\s*=\s*(\d+)(?:\s*,\s*entry_type\s*=\s*(\d+))?",
            enl_blk,
            re.S,
        ):
            eid = int(em.group(1))
            star = int(em.group(2))
            etype = int(em.group(3)) if em.group(3) else 0
            if (snow_ids and eid in snow_ids) or etype == 104:
                cold_carry_count += 1
                cold_carry_stars += star
            elif 318 <= eid <= 499:
                extra_carry_stars += star
        break

    er_positions = [(m.start(), int(m.group(1))) for m in re.finditer(r"\bexperience_round\s*=\s*(\d+)", seg)]
    er_idx = 0
    cur_er = 0
    total_settle_count = 0
    raw_cold_events: list[dict] = []
    cold_trigger_count = 0
    cold_trigger_stars = 0
    extra_events: list[dict] = []
    extra_trigger_count = 0
    extra_trigger_stars = 0

    for m in re.finditer(r"\[EDU_MODEL\]_SwitchState\s+进入状态:\s*15\s*\{", seg):
        pos = m.start()
        while er_idx < len(er_positions) and er_positions[er_idx][0] < pos:
            cur_er = er_positions[er_idx][1]
            er_idx += 1
        blk = _extract_braced_block(seg, m.end() - 1, max_len=80000)
        if not blk or "note_effect_result_list" not in blk:
            continue
        total_settle_count += 1
        cold_items: list[dict] = []
        extra_items: list[dict] = []
        for bm in re.finditer(r"\{([^{}]*)\}", blk):
            body = bm.group(1)
            if "entry_id" not in body or "star_id" not in body:
                continue
            em_id = re.search(r"\bentry_id\s*=\s*(\d+)\b", body)
            sm_id = re.search(r"\bstar_id\s*=\s*(\d+)\b", body)
            if not em_id or not sm_id:
                continue
            eid = int(em_id.group(1))
            star = int(sm_id.group(1))
            is_cold = bool(snow_ids and eid in snow_ids)
            is_extra = (not is_cold) and (318 <= eid <= 499)
            if not is_cold and not is_extra:
                continue
            et_m = re.search(r"\beffect_type\s*=\s*(-?\d+)\b", body)
            ek_m = re.search(r"\beffect_key\s*=\s*(-?\d+)\b", body)
            ev_m = re.search(r"\beffect_value\s*=\s*(-?\d+)\b", body)
            item = {
                "entry_id": eid,
                "star": star,
                "effect_type": int(et_m.group(1)) if et_m else None,
                "effect_key": int(ek_m.group(1)) if ek_m else None,
                "effect_value": int(ev_m.group(1)) if ev_m else None,
            }
            if is_cold:
                cold_items.append(item)
            else:
                extra_items.append(item)

        cold_ev_stars = sum(x["star"] for x in cold_items)
        cold_trigger_count += len(cold_items)
        cold_trigger_stars += cold_ev_stars
        raw_cold_events.append({
            "index": total_settle_count,
            "exp_round": cur_er,
            "count": len(cold_items),
            "stars": cold_ev_stars,
            "items": cold_items,
        })

        if extra_items:
            extra_ev_stars = sum(x["star"] for x in extra_items)
            extra_trigger_count += len(extra_items)
            extra_trigger_stars += extra_ev_stars
            extra_events.append({
                "index": len(extra_events) + 1,
                "exp_round": cur_er,
                "count": len(extra_items),
                "stars": extra_ev_stars,
                "items": extra_items,
            })

    cold_events = raw_cold_events if (cold_carry_count > 0 or cold_trigger_count > 0) else []
    return {
        "carry_count": cold_carry_count,
        "carry_stars": cold_carry_stars,
        "trigger_count": cold_trigger_count,
        "trigger_stars": cold_trigger_stars,
        "settle_count": total_settle_count if cold_events else 0,
        "skill_level": None,
        "events": cold_events,
        "extra_carry_stars": extra_carry_stars,
        "extra_trigger_stars": extra_trigger_stars,
        "extra_trigger_count": extra_trigger_count,
        "extra_events": extra_events,
    }


def _blizzard_result_label(result: int) -> str:
    if result <= 0:
        return "失败"
    if result == 1:
        return "成功"
    return "大成功"


def _extract_blizzard_events(seg: str) -> list[dict]:
    """
    提取雪原剧本 3 轮暴风雪结算记录：
    - 优先解析 `dispatch: education.cs_confirm_enter_blizzard { blizzard_id, change_temperature, code, ok, result, round, temperature }`；
    - 兜底解析 `[EDU_BLIZZARD] 暴风雪结算 <blizzard_id> <round> <result>`（仅补缺失回合）。
    返回至多 3 条按时间顺序排列的结构化事件。
    """
    events: list[dict] = []
    seen_rounds: set[int] = set()

    for m in re.finditer(r"dispatch:\s+education\.cs_confirm_enter_blizzard\s*\{", seg):
        blk = _extract_braced_block(seg, m.end() - 1, max_len=8000)
        if not blk:
            continue
        ok_m = re.search(r"\bok\s*=\s*(true|false)\b", blk)
        if ok_m and ok_m.group(1) == "false":
            continue
        code_m = re.search(r"\bcode\s*=\s*(-?\d+)\b", blk)
        if code_m and int(code_m.group(1)) != 0:
            continue
        bid_m = re.search(r"\bblizzard_id\s*=\s*(\d+)\b", blk)
        rnd_m = re.search(r"\bround\s*=\s*(\d+)\b", blk)
        res_m = re.search(r"\bresult\s*=\s*(-?\d+)\b", blk)
        if not rnd_m or not res_m:
            continue
        exp_round = int(rnd_m.group(1))
        if exp_round in seen_rounds:
            continue
        seen_rounds.add(exp_round)
        bid = int(bid_m.group(1)) if bid_m else 0
        res_v = int(res_m.group(1))
        ct_m = re.search(r"\bchange_temperature\s*=\s*(-?\d+)\b", blk)
        ta_m = re.search(r"(?<![a-zA-Z0-9_])temperature\s*=\s*(-?\d+)\b", blk)
        change_temp = int(ct_m.group(1)) if ct_m else None
        temp_after = int(ta_m.group(1)) if ta_m else None
        temp_before = (
            temp_after - change_temp
            if (temp_after is not None and change_temp is not None)
            else None
        )
        events.append({
            "index": len(events) + 1,
            "blizzard_id": bid,
            "exp_round": exp_round,
            "result": res_v,
            "result_label": _blizzard_result_label(res_v),
            "temp_before": temp_before,
            "change_temperature": change_temp,
            "temp_after": temp_after,
        })
        if len(events) >= 3:
            break

    if len(events) < 3:
        for fm in re.finditer(r"\[EDU_BLIZZARD\]\s*暴风雪结算\s+(\d+)\s+(\d+)\s+(-?\d+)", seg):
            bid = int(fm.group(1))
            exp_round = int(fm.group(2))
            res_v = int(fm.group(3))
            if exp_round in seen_rounds:
                continue
            seen_rounds.add(exp_round)
            events.append({
                "index": len(events) + 1,
                "blizzard_id": bid,
                "exp_round": exp_round,
                "result": res_v,
                "result_label": _blizzard_result_label(res_v),
                "temp_before": None,
                "change_temperature": None,
                "temp_after": None,
            })
            if len(events) >= 3:
                break

    events.sort(key=lambda x: x["exp_round"])
    for idx_e, ev in enumerate(events, start=1):
        ev["index"] = idx_e
    return events[:3]


def _extract_building_upgrade_events(seg: str, ch_id: int | None = None) -> tuple[list[dict], dict[str, dict[str, int]]]:
    """
    解析雪原营地建筑升级流水 `dispatch: education.sc_upgrade_building`，锚定当前 `experience_round` 与 `temperature`，
    按 `(build_id, build_level)` 去重并经 `BLIZZARD_BUILDING_ID_META` 映射到 role/label。
    返回 `(building_upgrade_events, building_milestone_rounds)`。
    """
    er_positions = [(m.start(), int(m.group(1))) for m in re.finditer(r"\bexperience_round\s*=\s*(\d+)", seg)]
    temp_positions = [
        (m.start(), int(m.group(1)))
        for m in re.finditer(r"(?<![a-zA-Z0-9_])temperature\s*=\s*(-?\d+)", seg)
    ]
    er_idx = 0
    cur_er = 0
    temp_idx = 0
    cur_temp: int | None = None

    events: list[dict] = []
    seen_pairs: set[tuple[int, int]] = set()
    milestones: dict[str, dict[str, int]] = {"court": {}, "diner": {}, "camp": {}}

    for m in re.finditer(r"dispatch:\s+education\.sc_upgrade_building\s*\{", seg):
        pos = m.start()
        while er_idx < len(er_positions) and er_positions[er_idx][0] < pos:
            cur_er = er_positions[er_idx][1]
            er_idx += 1
        while temp_idx < len(temp_positions) and temp_positions[temp_idx][0] < pos:
            cur_temp = temp_positions[temp_idx][1]
            temp_idx += 1
        blk = _extract_braced_block(seg, m.end() - 1, max_len=100000)
        if not blk:
            continue
        bm = re.search(r"\bbuild_id\s*=\s*(\d+)\b", blk)
        lm = re.search(r"\bbuild_level\s*=\s*(\d+)\b", blk)
        if not bm or not lm:
            continue
        bid = int(bm.group(1))
        blv = int(lm.group(1))
        if blv <= 0:
            continue
        pair = (bid, blv)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)

        meta = BLIZZARD_BUILDING_ID_META.get(bid)
        if meta:
            role = str(meta.get("category") or "unknown")
            label = str(meta.get("name") or f"建筑#{bid}")
        else:
            role = "unknown"
            label = f"建筑#{bid}"

        events.append({
            "exp_round": cur_er,
            "temperature": cur_temp,
            "build_id": bid,
            "role": role,
            "label": label,
            "build_level": blv,
        })
        if role in milestones:
            for target_lv in (3, 6, 9):
                key_s = str(target_lv)
                if blv >= target_lv and key_s not in milestones[role]:
                    milestones[role][key_s] = cur_er

    return events, milestones


_RE_SLOT_ANCHOR = re.compile(
    r"\[EDU_MODEL\] 更新育成数据\s*\{"
    r"|\[EDU_MODEL\]解锁育成货币\s+\d+\s+\d+"
    r"|request_call:\s+education\.cs_select_edu_slot_machines\s*\{[^\n]*\}"
    r"|dispatch:\s+education\.cs_select_edu_slot_machines\s*\{"
)
_RE_EMPTY_EDU_UPDATE = re.compile(r"更新育成数据\s*\{\s*\}\s*$")
_RE_SLOT_ID = re.compile(r"(?:slot_id|slot_machine_id)\s*=\s*(\d+)")
_RE_REWARD_RESULT = re.compile(r"reward_result\s*=\s*(true|false)")


def _iter_slot_tokens(seg: str):
    pos = 0
    n = len(seg)
    search = _RE_SLOT_ANCHOR.search
    while pos < n:
        m = search(seg, pos)
        if m is None:
            break
        s, e = m.start(), m.end()
        if seg[e - 1] == "{" and (seg.startswith("[EDU_MODEL]", s) or seg.startswith("dispatch:", s)):
            if e < n and seg[e] == "\n":
                close = seg.find("\n}", e)
                if close != -1:
                    end = close + 2
                    yield seg[s:end]
                    pos = end
                    continue
                pos = e
                continue
            nl = seg.find("\n", e)
            line_end = n if nl == -1 else nl
            rbrace = seg.rfind("}", e, line_end)
            if rbrace != -1:
                end = rbrace + 1
                yield seg[s:end]
                pos = end
            else:
                pos = e
        else:
            yield seg[s:e]
            pos = e


def _extract_slot_machine_results(seg: str, lc) -> list[dict]:
    """按时间顺序提取单局每次经理转盘（老虎机）的成功/失败与实际入账奖励明细。"""
    cur_state = lc.make_initial_state()
    results: list[dict] = []
    last_slot_id: int | None = None
    pending: dict | None = None

    def _finalize_pending(pend: dict, after_state: dict | None) -> dict:
        idx_no = len(results) + 1
        rr = pend.get("reward_result")
        slot_id = pend.get("slot_id")
        exp_round = int(pend.get("exp_round") or 0)
        parts: list[str] = []
        reward_type = "other"
        primary_stat_id = None
        primary_stat_name = ""
        primary_delta = 0
        primary_before = None
        primary_after = None
        gold_delta = 0
        ps_delta = 0
        focus_ups: list[str] = []
        milestones: list[str] = []

        if after_state is not None:
            b_props = pend["before_props"]
            a_props = after_state.get("props") or {}
            stat_changes = []
            for sid in range(101, 107):
                bv = b_props.get(sid)
                av = a_props.get(sid)
                if bv is not None and av is not None and int(av) != int(bv):
                    stat_changes.append((sid, int(av) - int(bv), int(bv), int(av)))
            stat_changes.sort(key=lambda x: abs(x[1]), reverse=True)
            if stat_changes:
                reward_type = "stat"
                primary_stat_id, primary_delta, primary_before, primary_after = stat_changes[0]
                primary_stat_name = lc.STAT_NAMES.get(primary_stat_id, str(primary_stat_id))
                for sid, dv, bv, _av in stat_changes:
                    sname = lc.STAT_NAMES.get(sid, str(sid))
                    sign = "+" if dv > 0 else ""
                    half_tag = ""
                    if rr is True and bv >= 1200 and 45 <= dv <= 55:
                        half_tag = "(折半)"
                    parts.append(f"{sname} {sign}{dv}{half_tag}")

            gold_delta = int(after_state.get("gold", 0)) - int(pend.get("before_gold", 0))
            if gold_delta != 0:
                if reward_type == "other":
                    reward_type = "gold"
                parts.append(f"金币 {'+' if gold_delta > 0 else ''}{gold_delta}")

            ps_delta = int(after_state.get("ps", 0)) - int(pend.get("before_ps", 0))
            if ps_delta != 0:
                if reward_type == "other":
                    reward_type = "ps"
                parts.append(f"体力 {'+' if ps_delta > 0 else ''}{ps_delta}")

            b_focus = pend.get("before_focus") or {}
            a_focus = after_state.get("focus_levels") or {}
            for ft in range(1, 7):
                blv = int(b_focus.get(ft, 0) or 0)
                alv = int(a_focus.get(ft, 0) or 0)
                if blv > 0 and alv > blv:
                    focus_ups.append(f"{lc.TRAIN_NAMES.get(ft, str(ft))}Lv{alv}")
            if focus_ups:
                parts.append("设施↑" + "/".join(focus_ups))

            b_states = pend.get("before_states") or set()
            a_states = after_state.get("active_states") or set()
            if 465 in a_states and 465 not in b_states:
                milestones.append("器材增益1")
            if 466 in a_states and 466 not in b_states:
                milestones.append("器材增益2")
            if milestones:
                parts.append("解锁" + "/".join(milestones))

        if not parts:
            if rr is False:
                summary = "小奖/无属性变动"
            elif rr is True:
                summary = "已满上限/队友加成"
            else:
                summary = "无详细变动"
        else:
            summary = " · ".join(parts)

        return {
            "index": idx_no,
            "exp_round": exp_round,
            "slot_id": slot_id,
            "reward_result": rr,
            "reward_type": reward_type,
            "stat_id": primary_stat_id,
            "stat_name": primary_stat_name,
            "delta": primary_delta,
            "before": primary_before,
            "after": primary_after,
            "gold_delta": gold_delta,
            "ps_delta": ps_delta,
            "focus_ups": focus_ups,
            "milestones": milestones,
            "summary": summary,
        }

    for tok in _iter_slot_tokens(seg):
        if tok.startswith("[EDU_MODEL]"):
            if "解锁育成货币" in tok:
                lc.update_state_from_token(cur_state, tok)
                continue
            if pending is not None:
                # 跳过空的 [EDU_MODEL] 更新育成数据 {}
                if _RE_EMPTY_EDU_UPDATE.search(tok):
                    continue
                lc.update_state_from_token(cur_state, tok)
                results.append(_finalize_pending(pending, cur_state))
                pending = None
            else:
                lc.update_state_from_token(cur_state, tok)
        elif tok.startswith("request_call:"):
            if pending is not None:
                results.append(_finalize_pending(pending, None))
                pending = None
            sm = _RE_SLOT_ID.search(tok)
            last_slot_id = int(sm.group(1)) if sm else None
        elif tok.startswith("dispatch:"):
            if pending is not None:
                results.append(_finalize_pending(pending, None))
            rm = _RE_REWARD_RESULT.search(tok)
            rr_val = (rm.group(1) == "true") if rm else None
            pending = {
                "slot_id": last_slot_id,
                "reward_result": rr_val,
                "exp_round": int(cur_state.get("exp_round") or 0),
                "before_props": dict(cur_state.get("props") or {}),
                "before_gold": int(cur_state.get("gold") or 0),
                "before_ps": int(cur_state.get("ps") or 0),
                "before_focus": dict(cur_state.get("focus_levels") or {}),
                "before_states": set(cur_state.get("active_states") or set()),
            }

    if pending is not None:
        results.append(_finalize_pending(pending, None))
    return results


_LOG_LINE_TS_RE = re.compile(r"\[(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\]")


def _extract_last_ts_near(text: str, pos: int, lookback: int = 512) -> str:
    """提取文本中 pos 所在行（若该行无时间戳则向前回溯 lookback 字符）的真实日志时间戳。"""
    if not text or pos < 0:
        return ""
    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", pos)
    if line_end == -1:
        line_end = len(text)
    m_line = _LOG_LINE_TS_RE.search(text, line_start, line_end)
    if m_line:
        return " ".join(m_line.group(1).split())
    lo = max(0, line_start - lookback)
    last_ts = ""
    for m in _LOG_LINE_TS_RE.finditer(text, lo, line_start):
        last_ts = m.group(1)
    return " ".join(last_ts.split()) if last_ts else ""


def _extract_run_timestamps(seg: str) -> tuple[str, str]:
    """
    从单局日志切片 seg 中提取精确到秒的真实开打时间 started_at 与真实完赛时间 ended_at（MM-DD HH:MM:SS）。
    - started_at 锚定在 cs_start_education 所在行（退回段首 4KB 内首个时间戳）；
    - ended_at 严格锚定在 sc_education_result / cs_end_education / 最后一帧 [EDU_MODEL]，
      绝不被完赛后游戏大厅挂机数小时的尾部日志拖偏。
    """
    if not seg:
        return "", ""

    started_at = ""
    m_start = re.search(r"request_call:\s+education\.cs_start_education", seg)
    if m_start:
        started_at = _extract_last_ts_near(seg, m_start.start(), lookback=256)
    if not started_at:
        m_first = _LOG_LINE_TS_RE.search(seg, 0, min(len(seg), 4096))
        if m_first:
            started_at = " ".join(m_first.group(1).split())

    ended_at = ""
    for pat in (
        r"education\.sc_education_result",
        r"request_call:\s+education\.cs_end_education",
        r"\[EDU_MODEL\]",
    ):
        last_m = None
        for m in re.finditer(pat, seg):
            last_m = m
        if last_m is not None:
            ts = _extract_last_ts_near(seg, last_m.start(), lookback=512)
            if ts:
                ended_at = ts
                break

    return started_at, ended_at


def sanitize_run_id(log_tag: str) -> str:
    """将 log_tag 转换为安全紧凑的文件名 ID。"""
    s = log_tag.replace("___log.txt", "").replace(".txt", "").replace("➔", "__to__").replace("#", "_r")
    return re.sub(r"[^a-zA-Z0-9_\-]", "_", s)


_ARCHETYPE_TO_STRATEGY = {
    "training": "training_flow",
    "store": "store_flow",
    "gacha": "gacha_flow",
    "minigame": "minigame_flow",
}


def _resolve_run_eval_strategy_name(
    final_st: dict,
    requested_strategy_name: str | None = None,
) -> str:
    """将请求策略名解析为单局实际评估策略 key；None/""/"auto" 时按阵容自然流派映射。"""
    req = str(requested_strategy_name or "").strip()
    if req and req.lower() != "auto":
        return req
    try:
        import ev_engine as _ev
        arch_info = _ev.detect_lineup_archetype(final_st, strategy=None)
        det = str((arch_info or {}).get("detected_archetype") or "training").strip().lower()
    except Exception:
        det = "training"
    return _ARCHETYPE_TO_STRATEGY.get(det, "training_flow")


def build_single_run_archive(
    item: dict,
    seq_no: int,
    lc,
    strategy: dict | None,
    *,
    strategy_name: str | None = None,
    strategy_cache: dict[str, dict] | None = None,
) -> dict | None:
    """从单局拼接日志文本 seg 中提取汇总指标与完整逐回合时间线。"""
    seg = item["seg"]
    res = lc.extract_education_result_ranks(seg)
    if not res:
        return None
    final_rank = res[-1]

    if hasattr(lc, "parse_run_all_from_text"):
        turns, final_st, wk_turns, story_turns = lc.parse_run_all_from_text(seg)
        if len(turns) < 15:
            return None
    else:
        turns, final_st = lc.parse_state_and_turns_from_text(seg, return_final_state=True)
        if len(turns) < 15:
            return None
        wk_turns = lc.parse_weekend_turns_from_text(seg)
        story_turns = lc.parse_story_turns_from_text(seg)

    # 精确结算六维与上限
    final_stats = {int(k): int(v) for k, v in final_st.get("props", {}).items()}
    if sum(final_stats.values()) < 3000:
        props_all = re.findall(
            r"property_tbl\s*=\s*\{\s*"
            r"\[1\]\s*=\s*\{key\s*=\s*101,value\s*=\s*(\d+)\},\s*"
            r"\[2\]\s*=\s*\{key\s*=\s*102,value\s*=\s*(\d+)\},\s*"
            r"\[3\]\s*=\s*\{key\s*=\s*103,value\s*=\s*(\d+)\},\s*"
            r"\[4\]\s*=\s*\{key\s*=\s*104,value\s*=\s*(\d+)\},\s*"
            r"\[5\]\s*=\s*\{key\s*=\s*105,value\s*=\s*(\d+)\},\s*"
            r"\[6\]\s*=\s*\{key\s*=\s*106,value\s*=\s*(\d+)\}",
            seg,
        )
        best_tuple = max(props_all, key=lambda t: sum(int(x) for x in t)) if props_all else ()
        if best_tuple:
            final_stats = {101 + k: int(v) for k, v in enumerate(best_tuple)}

    prop_max = {int(k): int(v) for k, v in final_st.get("prop_max", {}).items()}
    capped_stats = [
        lc.STAT_NAMES[k]
        for k in range(101, 107)
        if final_stats.get(k, 0) >= prop_max.get(k, 1600)
    ]
    short_stats = [
        f"{lc.STAT_NAMES[k]}({final_stats.get(k, 0)})"
        for k in range(101, 107)
        if final_stats.get(k, 0) < 1150
    ]

    # 剧本隔离键（老剧本 ch5 缺省为 5 / 1；雪原普通=7/2，大师=6/2）
    ch_id = int(final_st.get("chapter_cfg_id", 5) or 5)
    is_blizz = is_blizzard_chapter(ch_id)
    season_id = int(final_st.get("season_id", 2 if is_blizz else 1) or (2 if is_blizz else 1))

    # 自动按阵容自然流派选择复盘评估策略（显式传入具体策略时严格尊重覆盖）
    req_sname = str(strategy_name or "").strip()
    is_auto_strategy = (strategy is None) or (req_sname.lower() == "auto")
    if is_auto_strategy:
        eval_sname = _resolve_run_eval_strategy_name(final_st, None)
        if strategy_cache is not None and eval_sname in strategy_cache:
            eff_strategy = strategy_cache[eval_sname]
        else:
            eff_strategy = lc.load_strategy(eval_sname)
            if strategy_cache is not None:
                strategy_cache[eval_sname] = eff_strategy
    else:
        eff_strategy = strategy
        eval_sname = req_sname or str(eff_strategy.get("_strategy_key") or "").strip()
        if not eval_sname:
            cand_name = str(eff_strategy.get("name") or "").strip()
            eval_sname = cand_name if cand_name in _ARCHETYPE_TO_STRATEGY.values() else "training_flow"

    # 1. 平时训练逐回合轨迹与 EV 损耗（周六加训仅在 weekend_timeline 计入匹配率，避免与平日 coach_match_pct 双计）
    t_match = 0
    t_top2 = 0
    weekday_only_count = 0
    weekend_train_count = 0
    total_ev_loss = 0.0
    train_expected_stat_sum = 0.0
    train_actual_stat_est_sum = 0.0
    train_luck_turns = 0
    train_fail_count = 0
    train_bingo_count = 0
    train_coop_turns = 0
    train_dist = Counter()
    weekday_train_dist = Counter()
    weekday_timeline = []
    suboptimal_list = []

    for t in turns:
        c_idx = t["chosen_idx"]
        st = t["state"]
        is_wk_train = bool(t.get("is_weekend_train"))
        train_dist[c_idx] += 1
        scored = lc.score_training_turn(st, t["cmds"], eff_strategy)
        best = scored[0]
        chosen = next((x for x in scored if x["idx"] == c_idx), None)
        diff = round(best["score"] - chosen["score"], 1) if (chosen and best["score"] > chosen["score"]) else 0.0

        # 近似六维运气对比（严格同口径：统一以面板底数 gains 分别乘以期望倍率 expected_bonus_pct 与实出倍率 actual_bonus_pct，
        # 并做上限截断，避免因隐藏固定加点在日志中不可见导致系统性偏负）
        expected_bonus_pct = round(float(chosen.get("expected_bonus_pct", 100.0)), 1) if (chosen and 1 <= c_idx <= 6) else 0.0
        actual_bonus_pct = t.get("actual_bonus_pct")
        actual_bingo_multi = t.get("actual_bingo_multi")
        is_bingo = t.get("is_bingo")
        train_failed = bool(t.get("train_failed", False))
        if 1 <= c_idx <= 6 and not train_failed and is_bingo is not None:
            train_coop_turns += 1
            if is_bingo:
                train_bingo_count += 1
        expected_stat_gain = 0.0
        actual_stat_gain_est = None
        stat_luck_diff = None
        if 1 <= c_idx <= 6:
            chosen_cmd = next((c for c in (t.get("cmds") or []) if c.get("idx") == c_idx), None)
            st_props = st.get("props", {}) or {}
            st_pmax = st.get("prop_max", {}) or {}
            if chosen_cmd:
                fail_r = min(100, max(0, int(chosen_cmd.get("fail_rate", 0) or 0)))
                p_succ = max(0.0, 1.0 - fail_r / 100.0)
                exp_sum = 0.0
                for st_id, raw_g in (chosen_cmd.get("gains") or {}).items():
                    cur_v = int(st_props.get(st_id, 200))
                    max_v = int(st_pmax.get(st_id, 1600))
                    room = max(0, max_v - cur_v)
                    exp_sum += min(round(float(raw_g) * expected_bonus_pct / 100.0), room)
                expected_stat_gain = round(exp_sum * p_succ, 1)
            if actual_bonus_pct is not None:
                if train_failed:
                    actual_stat_gain_est = 0.0
                    train_fail_count += 1
                else:
                    est_sum = 0.0
                    if chosen_cmd:
                        for st_id, raw_g in (chosen_cmd.get("gains") or {}).items():
                            cur_v = int(st_props.get(st_id, 200))
                            max_v = int(st_pmax.get(st_id, 1600))
                            room = max(0, max_v - cur_v)
                            est_sum += min(round(float(raw_g) * float(actual_bonus_pct) / 100.0), room)
                    actual_stat_gain_est = round(est_sum, 1)
                stat_luck_diff = round(actual_stat_gain_est - expected_stat_gain, 1)
                train_expected_stat_sum += expected_stat_gain
                train_actual_stat_est_sum += actual_stat_gain_est
                train_luck_turns += 1

        if is_wk_train:
            weekend_train_count += 1
        else:
            weekday_only_count += 1
            weekday_train_dist[c_idx] += 1
            if best["idx"] == c_idx:
                t_match += 1
            if len(scored) >= 2 and c_idx in (scored[0]["idx"], scored[1]["idx"]):
                t_top2 += 1
            total_ev_loss += diff
        if is_blizz:
            w3_str = f"灯{st.get('lamp_trammel', 0)}" if st.get("has_lamp") else ""
        else:
            _, w3_str = lc.get_whistle_step(st)

        turn_rec = {
            "turn_no": t["turn_no"],
            "exp_round": st.get("exp_round", 0),
            "is_weekend_train": is_wk_train,
            "ps": st.get("ps", 0),
            "gold": st.get("gold", 0),
            "mgr_energy": st.get("mgr_energy", 0),
            "mgr_explosive": st.get("mgr_explosive", 0),
            "whistle": w3_str,
            "focus_levels": {str(k): v for k, v in st.get("focus_levels", {}).items()},
            "props": {str(k): v for k, v in st.get("props", {}).items()},
            "chosen_idx": c_idx,
            "chosen_name": chosen["name"] if chosen else f"#{c_idx}",
            "chosen_ev": round(chosen["score"], 1) if chosen else 0.0,
            "best_idx": best["idx"],
            "best_name": best["name"],
            "best_ev": round(best["score"], 1),
            "ev_loss": diff,
            "expected_stat_gain": expected_stat_gain,
            "expected_bonus_pct": expected_bonus_pct,
            "actual_bonus_pct": actual_bonus_pct,
            "actual_bingo_multi": actual_bingo_multi,
            "is_bingo": is_bingo,
            "actual_stat_gain_est": actual_stat_gain_est,
            "stat_luck_diff": stat_luck_diff,
            "train_failed": train_failed,
            "bought_items": t.get("bought_items", []),
        }
        if is_blizz:
            turn_rec["temperature"] = st.get("temperature")
            turn_rec["witch_burst"] = bool(st.get("witch_burst", False))
        weekday_timeline.append(turn_rec)

        if not is_wk_train and chosen and diff >= 12.0:
            shop_tip = lc.format_weekday_shop_tip(
                st, best_ev=best["score"], strategy=eff_strategy, scored_cmds=scored
            )
            suboptimal_list.append({
                "turn_no": t["turn_no"],
                "exp_round": st.get("exp_round", 0),
                "ps": st.get("ps", 0),
                "gold": st.get("gold", 0),
                "whistle": w3_str,
                "chosen_name": chosen["name"],
                "chosen_ev": round(chosen["score"], 1),
                "chosen_reasons": chosen.get("reasons", ""),
                "best_name": best["name"],
                "best_ev": round(best["score"], 1),
                "best_reasons": best.get("reasons", ""),
                "ev_loss": diff,
                "shop_tip": shop_tip,
            })

    suboptimal_list.sort(key=lambda x: x["ev_loss"], reverse=True)

    # 2. 周末出行逐回合轨迹与商店/扭蛋明细（同时统计是否出现过 #82 笔记继承彩蛋）
    bldg_dist = Counter()
    wk_match = 0
    weekend_timeline = []
    note_egg_rounds: list[int] = []
    note_egg_picked_count = 0

    for wt in wk_turns:
        b_id, s_id = wt["chosen_act"]
        st = wt["state"]
        bldg_dist[b_id] += 1
        wk_adv = lc.evaluate_weekend_and_shop(st, eff_strategy)
        best_act_raw = (wk_adv.get("blizzard_best_act") or wk_adv.get("best_act")) if is_blizz else wk_adv.get("best_act")
        best_act = tuple(best_act_raw) if best_act_raw else None
        base_kg_ev = round(float(wk_adv.get("base_keep_gold_ev", 0.0) or 0.0), 1)
        best_ev = round(float(wk_adv.get("net_best_ev", float(wk_adv.get("best_ev", 0.0)) - base_kg_ev)), 1)
        chosen_info = wk_adv.get("act_ev_map", {}).get((b_id, s_id))
        chosen_ev = (
            round(float(chosen_info.get("net_total_ev", float(chosen_info["total_ev"]) - base_kg_ev)), 1)
            if chosen_info
            else round(best_ev - 25.0, 1)
        )
        is_match = (b_id, s_id) == best_act or (best_ev - chosen_ev) <= 6.0
        if is_match:
            wk_match += 1

        g_pool = st.get("gashapon_list", []) or []
        has_note_egg = any(
            lc.is_note_egg_cfg_id(int(g.get("cfg_id", 0) or 0), st) for g in g_pool
        )
        if has_note_egg:
            note_egg_rounds.append(int(st.get("exp_round", 0) or 0))

        gasha_picked = None
        if b_id in (6, 12) and wt.get("chosen_gasha_idx"):
            g_idx = wt["chosen_gasha_idx"]
            if 1 <= g_idx <= len(g_pool):
                g_cfg = int(g_pool[g_idx - 1].get("cfg_id", 0) or 0)
                if is_blizz:
                    base_g_cfg = resolve_blizzard_gashapon_base_id(g_cfg)
                    g_meta = lc.GASHAPON_CFG_NOTES.get(base_g_cfg) if base_g_cfg is not None else None
                    if isinstance(g_meta, dict):
                        g_note = str(g_meta.get("tag") or g_meta.get("short") or f"雪原扭蛋#{g_cfg}")
                    elif isinstance(g_meta, str) and g_meta:
                        g_note = g_meta
                    else:
                        g_note = f"雪原扭蛋#{g_cfg}"
                    gasha_picked = {"index": g_idx, "cfg_id": g_cfg, "desc": g_note}
                    if lc.is_note_egg_cfg_id(g_cfg, st):
                        note_egg_picked_count += 1
                else:
                    base_g_cfg, _ = lc.normalize_gashapon_cfg_id(g_cfg)
                    g_meta_old = lc.GASHAPON_CFG_NOTES.get(g_cfg) or lc.GASHAPON_CFG_NOTES.get(base_g_cfg)
                    if isinstance(g_meta_old, dict):
                        g_note = str(g_meta_old.get("tag") or g_meta_old.get("short") or f"扭蛋#{g_cfg}")
                    elif isinstance(g_meta_old, str) and g_meta_old:
                        g_note = g_meta_old
                    else:
                        g_note = f"扭蛋#{g_cfg}"
                    gasha_picked = {"index": g_idx, "cfg_id": g_cfg, "desc": g_note}
                    if lc.is_note_egg_cfg_id(g_cfg, st):
                        note_egg_picked_count += 1

        if b_id == 0:
            chosen_bldg_str = f"周六加训·{lc.TRAIN_NAMES.get(s_id, str(s_id))}"
        elif (b_id, s_id) in BLIZZARD_WEEKEND_OPTIONS:
            chosen_bldg_str = BLIZZARD_WEEKEND_OPTIONS[(b_id, s_id)]["name"]
        else:
            chosen_bldg_str = BUILDING_NAMES.get(b_id, f"建筑#{b_id}")
        exp_r_wt = int(st.get("exp_round", 0) or 0)
        is_wd_outing_wt = bool(
            wk_adv.get("is_weekday_outing")
            or (int(st.get("round_type", 2) or 2) == 1 and bool(st.get("weekday_outing", False)))
        )
        day_tag_wt = str(wk_adv.get("day_tag", "") or "")
        if is_wd_outing_wt and exp_r_wt > 0:
            wk_idx_wt = min(7, (exp_r_wt - 1) // 7 + 1)
            dow_lbl = "周五" if (exp_r_wt % 7) == 5 else ("周二" if (exp_r_wt % 7) == 2 else "平日")
            day_tag_wt = f"第{wk_idx_wt}周·{dow_lbl}外出(野上)"
        weekend_timeline.append({
            "wk_no": wt["wk_no"],
            "exp_round": exp_r_wt,
            "day_tag": day_tag_wt,
            "is_weekday_outing": is_wd_outing_wt,
            "ps": st.get("ps", 0),
            "gold": st.get("gold", 0),
            "chosen_act": [b_id, s_id],
            "chosen_bldg_name": chosen_bldg_str,
            "chosen_ev": chosen_ev,
            "best_act": list(best_act) if best_act else None,
            "best_headline": wk_adv.get("headline", ""),
            "best_ev": best_ev,
            "is_match": is_match,
            "has_note_egg": has_note_egg,
            "gasha_picked": gasha_picked,
            "bought_items": wt.get("bought_items", []),
        })

    # 3. 其它全局统计（老虎机/经理转盘结果、社团三选一、开局笔记、剧情分支）
    blds = [int(x) for x in re.findall(r"request_call:\s+education\.cs_select_team_building\s*\{\s*index\s*=\s*(\d+)", seg)]
    buys = len(re.findall(r"request_call:\s+education\.cs_buy_edu_item", seg))
    slot_picks = [
        int(x)
        for x in re.findall(
            r"request_call:\s+education\.cs_select_edu_slot_machines\s*\{[^}]*(?:slot_id|slot_machine_id)\s*=\s*(\d+)",
            seg,
        )
    ]
    slots = len(re.findall(r"request_call:\s+education\.cs_select_edu_slot_machines", seg))
    slot_results = _extract_slot_machine_results(seg, lc)
    slot_success_count = sum(1 for x in slot_results if x.get("reward_result") is True)
    slot_fail_count = sum(1 for x in slot_results if x.get("reward_result") is False)
    note_scores, note_ranks, note_sp_stars, note_cold_stars = _extract_opening_notes(seg, include_cold_resist=True)
    note_superpower = _extract_note_superpower_stats(seg)
    note_cold_resist = _extract_note_cold_resist_stats(seg)
    blizzard_events: list[dict] = []
    building_upgrade_events: list[dict] = []
    building_milestone_rounds: dict[str, dict[str, int]] = {"court": {}, "diner": {}, "camp": {}}
    if is_blizz:
        blizzard_events = _extract_blizzard_events(seg)
        building_upgrade_events, building_milestone_rounds = _extract_building_upgrade_events(seg, ch_id)
    started_at, ended_at = _extract_run_timestamps(seg)
    lineup_str = lc.format_lineup_summary(final_st) or "未知阵容"
    log_tag = (
        f"{item['log']}➔{item['end_log']}"
        if item["end_log"] != item["log"]
        else f"{item['log']}#{item['run_index']}"
    )
    run_id = sanitize_run_id(log_tag)

    # v0.8.0 北极星指标：每张可暴击器材首次达到 100 熟练度（满彩）的训次（归属到触发满 100 的那一训，消除晚记 1 训偏移）
    non_crit = set(getattr(lc, "NON_CRIT_EQUIPMENT_IDS", {11004, 11005}))
    if is_blizz:
        non_crit.add(11010)
    equip_max_turns = {}
    equip_max_rounds = {}
    crit_cfg_seen = set()
    lamp_max_turn: int | None = None
    lamp_max_round: int | None = None
    prev_turn = None
    for t in turns:
        ct = t["state"].get("supactor_card_trammel", {}) or {}
        c2c = t["state"].get("supactor_card_to_cfg", {}) or {}
        trigger_t = prev_turn if prev_turn is not None else t
        for cid, v in ct.items():
            cfg = int(c2c.get(cid, cid))
            if is_blizz and cfg == 11010 and int(v) >= 100 and lamp_max_turn is None:
                lamp_max_turn = int(trigger_t["turn_no"])
                lamp_max_round = int(trigger_t["state"].get("exp_round", 0) or 0)
            if cfg in non_crit:
                continue
            crit_cfg_seen.add(cfg)
            if int(v) >= 100 and str(cfg) not in equip_max_turns:
                equip_max_turns[str(cfg)] = trigger_t["turn_no"]
                equip_max_rounds[str(cfg)] = trigger_t["state"].get("exp_round", 0)
        prev_turn = t
    for cid, v in (final_st.get("supactor_card_trammel", {}) or {}).items():
        cfg = int((final_st.get("supactor_card_to_cfg", {}) or {}).get(cid, cid))
        if is_blizz and cfg == 11010 and int(v) >= 100 and lamp_max_turn is None:
            last_t = turns[-1] if turns else None
            lamp_max_turn = int(last_t["turn_no"]) if last_t else 1
            lamp_max_round = int(last_t["state"].get("exp_round", 0) or 0) if last_t else 0
        if cfg not in non_crit:
            crit_cfg_seen.add(cfg)
            if int(v) >= 100 and str(cfg) not in equip_max_turns:
                last_t = turns[-1] if turns else None
                equip_max_turns[str(cfg)] = last_t["turn_no"] if last_t else 1
                equip_max_rounds[str(cfg)] = last_t["state"].get("exp_round", 0) if last_t else 0
    crit_maxed_by_t12 = sum(1 for tn in equip_max_turns.values() if tn <= 12)
    crit_maxed_by_t15 = sum(1 for tn in equip_max_turns.values() if tn <= 15)

    run_my_eid = str(item.get("my_eid") or "").strip()
    run_role_name = str(item.get("role_name") or "").strip()

    summary = {
        "seq_no": seq_no,
        "run_id": run_id,
        "my_eid": run_my_eid,
        "chapter_cfg_id": ch_id,
        "season_id": season_id,
        "log": item["log"],
        "end_log": item["end_log"],
        "log_tag": log_tag,
        "run_index": item["run_index"],
        "started_at": started_at,
        "ended_at": ended_at,
        "final_rank": final_rank,
        "lineup": lineup_str,
        "final_stats": {str(k): v for k, v in final_stats.items()},
        "prop_max": {str(k): v for k, v in prop_max.items()},
        "stat_sum": sum(final_stats.values()),
        "min_stat": min(final_stats.values()) if final_stats else 0,
        "max_stat": max(final_stats.values()) if final_stats else 0,
        "capped_stats": capped_stats,
        "short_stats": short_stats,
        "mgr_explosive": final_st.get("mgr_explosive", 0),
        "mgr_max_explosive": final_st.get("mgr_max_explosive", 99),
        "equip_max_turns": equip_max_turns,
        "equip_max_rounds": equip_max_rounds,
        "crit_equip_total": len(crit_cfg_seen),
        "crit_maxed_total": len(equip_max_turns),
        "crit_maxed_by_t12": crit_maxed_by_t12,
        "crit_maxed_by_t15": crit_maxed_by_t15,
        "focus_levels": {str(k): v for k, v in final_st.get("focus_levels", {}).items()},
        "train_count": len(turns),
        "weekday_train_count": weekday_only_count,
        "weekend_train_count": weekend_train_count,
        "train_dist": {str(k): v for k, v in train_dist.items()},
        "weekday_train_dist": {str(k): v for k, v in weekday_train_dist.items()},
        "coach_match_pct": round(t_match / max(1, weekday_only_count) * 100, 1),
        "coach_top2_pct": round(t_top2 / max(1, weekday_only_count) * 100, 1),
        "avg_turn_ev_loss": round(total_ev_loss / max(1, weekday_only_count), 1),
        "train_expected_stat_sum": round(train_expected_stat_sum, 1),
        "train_actual_stat_est_sum": round(train_actual_stat_est_sum, 1),
        "train_luck_diff": round(train_actual_stat_est_sum - train_expected_stat_sum, 1),
        "train_fail_count": train_fail_count,
        "train_luck_turns": train_luck_turns,
        "train_bingo_count": train_bingo_count,
        "train_coop_turns": train_coop_turns,
        "train_bingo_pct": round(train_bingo_count / train_coop_turns * 100, 1) if train_coop_turns > 0 else 0.0,
        "weekend_count": len(wk_turns),
        "weekend_match_pct": round(wk_match / max(1, len(wk_turns)) * 100, 1),
        "eval_strategy_name": eval_sname,
        "building_dist": {str(k): v for k, v in bldg_dist.items()},
        "team_building_choices": blds,
        "store_buys": buys,
        "slot_machines": slots,
        "slot_machine_ids": slot_picks,
        "slot_success_count": slot_success_count,
        "slot_fail_count": slot_fail_count,
        "note_egg_seen": bool(note_egg_rounds),
        "note_egg_seen_count": len(note_egg_rounds),
        "note_egg_picked_count": note_egg_picked_count,
        "note_egg_rounds": note_egg_rounds,
        "note_scores": note_scores[:3],
        "note_ranks": note_ranks[:3],
        "note_superpower_stars": note_sp_stars[:3],
        "note_superpower_carry_stars": note_superpower["carry_stars"],
        "note_superpower_carry_count": note_superpower["carry_count"],
        "note_superpower_trigger_stars": note_superpower["trigger_stars"],
        "note_superpower_trigger_count": note_superpower["trigger_count"],
        "note_superpower_stat_gain": note_superpower["total_stat_gain"],
        "note_superpower_settle_count": note_superpower["settle_count"],
        "note_cold_resist_stars": note_cold_stars[:3],
        "note_cold_resist_carry_stars": note_cold_resist["carry_stars"],
        "note_cold_resist_carry_count": note_cold_resist["carry_count"],
        "note_cold_resist_trigger_stars": note_cold_resist["trigger_stars"],
        "note_cold_resist_trigger_count": note_cold_resist["trigger_count"],
        "note_cold_resist_settle_count": note_cold_resist["settle_count"],
        "note_cold_resist_skill_level": note_cold_resist["skill_level"],
        "note_extra_scenario_carry_stars": note_cold_resist["extra_carry_stars"],
        "note_extra_scenario_trigger_stars": note_cold_resist["extra_trigger_stars"],
        "note_extra_scenario_trigger_count": note_cold_resist["extra_trigger_count"],
    }
    if run_role_name:
        summary["role_name"] = run_role_name
    if is_blizz:
        b_lvs = final_st.get("building_levels") or {}
        m_lvs = final_st.get("building_levels_by_mat") or {}
        try:
            from src.ev.primitives import get_effective_season_enhance_total_lv as _get_enhance_lv
        except ImportError:
            from ev.primitives import get_effective_season_enhance_total_lv as _get_enhance_lv
        summary.update({
            "final_temperature": final_st.get("temperature"),
            "final_temperature_tier": str(final_st.get("temperature_tier", "") or ""),
            "season_enhance_total_lv": _get_enhance_lv(final_st),
            "building_levels": {str(k): int(v) for k, v in sorted(b_lvs.items(), key=lambda x: int(x[0]))},
            "building_levels_by_mat": {str(k): int(v) for k, v in sorted(m_lvs.items(), key=lambda x: int(x[0]))},
            "building_total_level": int(final_st.get("building_total_level", 0) or 0),
            "building_milestone_rounds": building_milestone_rounds,
            "has_lamp": bool(final_st.get("has_lamp", False)),
            "lamp_trammel": int(final_st.get("lamp_trammel", 0) or 0),
            "lamp_awake_level": int(final_st.get("lamp_awake_level", 0) or 0),
            "lamp_break_level": int(final_st.get("lamp_break_level", 0) or 0),
            "lamp_max_turn": lamp_max_turn,
            "lamp_max_round": lamp_max_round,
            "witch_burst_triggered": bool(
                any(t["state"].get("witch_burst") for t in turns) or final_st.get("witch_burst")
            ),
            "normal_store_buy_cnt": int(final_st.get("normal_store_buy_cnt", 0) or 0),
            "blizzard_events": blizzard_events,
            "blizzard_pass_count": sum(1 for e in blizzard_events if int(e.get("result", 0)) >= 1),
            "blizzard_great_count": sum(1 for e in blizzard_events if int(e.get("result", 0)) >= 2),
            "blizzard_fail_count": sum(1 for e in blizzard_events if int(e.get("result", 0)) == 0),
            "blizzard_total_count": len(blizzard_events),
        })

    detail = dict(summary)
    detail["weekday_timeline"] = weekday_timeline
    detail["weekend_timeline"] = weekend_timeline
    detail["slot_machine_results"] = slot_results
    detail["note_superpower_events"] = note_superpower["events"]
    detail["note_cold_resist_events"] = note_cold_resist["events"]
    detail["note_extra_scenario_events"] = note_cold_resist["extra_events"]
    if is_blizz:
        detail["building_upgrade_events"] = building_upgrade_events
    detail["top_suboptimal_turns"] = suboptimal_list[:8]
    detail["story_choices"] = [
        {"ev_id": s["ev_id"], "ev_name": s["ev_name"], "chosen_branch": s["chosen_branch"]}
        for s in story_turns
    ]
    return {"summary": summary, "detail": detail}


MANIFEST_SCHEMA_VERSION = 12
_SUMMARY_STRIP_DETAIL_KEYS = (
    "weekday_timeline",
    "weekend_timeline",
    "slot_machine_results",
    "note_superpower_events",
    "top_suboptimal_turns",
    "story_choices",
    "building_upgrade_events",
    "note_cold_resist_events",
    "note_extra_scenario_events",
)


def parse_run_timestamp_tuple(ts: str) -> tuple[int, int, int, int, int, int] | None:
    """解析 'MM-DD HH:MM:SS'、'MM-DD HH:MM' 或日志名 'MM_DD___HH_MM_SS' 为可比较时间元组。"""
    s = str(ts or "").strip()
    if not s:
        return None
    m = re.match(r"(\d{2})-(\d{2})\s+(\d{2}):(\d{2})(?::(\d{2}))?", s)
    if not m:
        m = re.match(r"(\d{2})_(\d{2})___(\d{2})_(\d{2})(?:_(\d{2}))?", s)
    if not m:
        return None
    mo, dy, hh, mm = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    ss = int(m.group(5)) if m.group(5) else 0
    # 兼容跨年（若出现 01~08 月接在 09~12 月之后，统一按 09~12 -> 01~08 序）
    yr_ord = 0 if mo >= 9 else 1
    return (yr_ord, mo, dy, hh, mm, ss)


def parse_archive_sort_key(
    run_id: str,
    log_name: str = "",
    *,
    end_log: str = "",
    run_index: int = 0,
    ended_at: str = "",
    started_at: str = "",
) -> tuple:
    """
    统一对局真实时间升序键（严格按完赛时间排序）：
    1. 优先使用单局真实结算时间戳 ended_at（精确到秒）；
    2. 次选单局真实开打时间戳 started_at；
    3. 兜底旧归档（无行级时间戳）：
       - 跨日志续打局（end_log != log 或 run_id 含 __to__）结算必发生在 end_log 首个新局 (_r1) 之前，
         因此锚定在 end_log 时间戳且 phase=0，严格排在 log_rN 之后、end_log_r1 之前；
       - 同日志局锚定在 log/run_id 时间戳，phase=1，按 run_index 严格保序。
    """
    rid = str(run_id or "")
    lg = str(log_name or "")
    elg = str(end_log or "")
    m_ridx = re.search(r"_r(\d+)$", rid)
    ridx = int(m_ridx.group(1)) if m_ridx else int(run_index or 0)

    is_cross = bool((elg and lg and elg != lg) or ("__to__" in rid))
    start_src = lg
    end_src = elg
    if "__to__" in rid:
        left, right = rid.split("__to__", 1)
        if not start_src:
            start_src = left
        if not end_src:
            end_src = right
    elif not start_src:
        start_src = rid

    end_ts = parse_run_timestamp_tuple(ended_at)
    start_ts = parse_run_timestamp_tuple(started_at)
    end_log_ts = parse_run_timestamp_tuple(end_src) if end_src else None
    start_log_ts = parse_run_timestamp_tuple(start_src) or parse_run_timestamp_tuple(rid)

    if end_ts is not None:
        primary = end_ts
        phase = 1
        tie_ridx = ridx
    elif start_ts is not None:
        primary = start_ts
        phase = 1
        tie_ridx = ridx
    elif is_cross and end_log_ts is not None:
        primary = end_log_ts
        phase = 0
        tie_ridx = 0
    elif start_log_ts is not None:
        primary = start_log_ts
        phase = 1
        tie_ridx = ridx
    else:
        primary = (9, 99, 99, 99, 99, 99)
        phase = 9
        tie_ridx = ridx

    fallback_start = start_ts or start_log_ts or primary
    return (primary, phase, tie_ridx, fallback_start, rid)


_parse_archive_sort_key = parse_archive_sort_key


def _is_plausible_archived_run(arch_data: dict) -> bool:
    """校验原始日志已清理的历史归档是否合理，过滤旧版 v3 误采队伍总评价/PVP 的假分。"""
    if not isinstance(arch_data, dict):
        return False
    try:
        rk = int(arch_data.get("final_rank") or 0)
    except Exception:
        return False
    if not (1000 <= rk <= 20000):
        return False
    if not str(arch_data.get("lineup") or "").strip():
        return False
    fstats = arch_data.get("final_stats")
    if isinstance(fstats, dict) and fstats:
        try:
            stat_sum = sum(int(v or 0) for v in fstats.values())
        except Exception:
            stat_sum = 0
        # 真实育成 (final_rank - stat_sum) 稳定在 +250~+425；放宽至 [-500, +2500] 既不误杀真局，
        # 又能拦截旧版 v3 误采的队伍总评/PVP 排名假分（如 14000~19999 或异常低分）
        if stat_sum >= 4000 and not (stat_sum - 500 <= rk <= stat_sum + 2500):
            return False
    return True


def _load_manifest(manifest_path: str | None = None) -> dict:
    mp = manifest_path if manifest_path is not None else _resolve_runs_paths()[2]
    if os.path.exists(mp):
        try:
            with open(mp, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"schema_version": MANIFEST_SCHEMA_VERSION, "log_meta": {}, "runs_order": [], "runs_meta": []}


def _resolve_active_log_dir(log_dir: str | None = None) -> str:
    """动态解析有效日志目录：显式传参 > 外部改写/已存在的模块 LOG_DIR > 实时重新探测。"""
    global LOG_DIR
    if log_dir is not None:
        return str(log_dir).strip()
    if LOG_DIR != _INITIAL_LOG_DIR:
        return str(LOG_DIR or "").strip()
    if LOG_DIR and os.path.isdir(LOG_DIR):
        return LOG_DIR
    _, fresh_log_dir = resolve_game_dirs(interactive_on_missing=False)
    if fresh_log_dir:
        LOG_DIR = fresh_log_dir
    return str(LOG_DIR or "").strip()


_TAIL_SETTLEMENT_MARKERS = (
    b"new_rank",
    b"sc_education_result",
    b"cs_end_education",
)


def _log_boundary_hashes(log_path: str, end_offset: int) -> tuple[str, str]:
    """O(1) 读取日志前缀与指定偏移末尾各 256 字节摘要，用于严格校验纯尾部追加。"""
    n = max(0, int(end_offset))
    if n <= 0:
        return ("", "")
    with open(log_path, "rb") as f:
        head_bytes = f.read(min(256, n))
        tail_start = max(0, n - 256)
        if tail_start == 0:
            tail_bytes = head_bytes
        else:
            f.seek(tail_start)
            tail_bytes = f.read(n - tail_start)
    return (
        hashlib.sha1(head_bytes).hexdigest()[:16],
        hashlib.sha1(tail_bytes).hexdigest()[:16],
    )


def _append_slice_has_edu_settlement(log_path: str, old_size: int, new_size: int) -> bool:
    """流式扫描活跃日志尾部新增字节，探测是否存在任何育成结算信号（兼容半行截断）。"""
    old_n = max(0, int(old_size))
    new_n = max(0, int(new_size))
    if new_n <= old_n:
        return False
    chunk_size = 256 * 1024
    overlap = b""
    with open(log_path, "rb") as f:
        start = old_n
        if old_n > 0:
            # 仅当上次扫描落在半行中间（未以换行结束）时回退至上一行首（最多 64 字节）防关键字腰斩
            probe_start = max(0, old_n - 64)
            f.seek(probe_start)
            tail_probe = f.read(old_n - probe_start)
            if tail_probe and not tail_probe.endswith((b"\n", b"\r")):
                nl = max(tail_probe.rfind(b"\n"), tail_probe.rfind(b"\r"))
                start = probe_start + (nl + 1 if nl != -1 else 0)
        remaining = new_n - start
        f.seek(start)
        while remaining > 0:
            raw = f.read(min(chunk_size, remaining))
            if not raw:
                break
            remaining -= len(raw)
            buf = overlap + raw
            for mk in _TAIL_SETTLEMENT_MARKERS:
                if mk in buf:
                    return True
            overlap = buf[-64:] if len(buf) > 64 else buf
    return False


def _compute_seg_sig(seg_text: str) -> str:
    """计算单局精简日志段的稳定内容指纹，用于活跃大日志中已完赛老局零重算复用。"""
    return f"{len(seg_text)}:{hashlib.sha1(seg_text.encode('utf-8', errors='ignore')).hexdigest()[:16]}"


def _canonical_bucket_pid(
    profile_id: str | None,
    *,
    base_dir: str | None = None,
) -> str:
    if profile_id is None:
        raw = profile_store.get_active_profile_id(base_dir=base_dir)
    else:
        raw = str(profile_id).strip() or profile_store.DEFAULT_PROFILE_ID
    if profile_store.is_primary_profile(raw, base_dir=base_dir):
        return profile_store.DEFAULT_PROFILE_ID
    norm = profile_store.normalize_role_id(raw)
    return norm or profile_store.DEFAULT_PROFILE_ID


def _make_profile_run_bucket(
    pid: str,
    *,
    override_mode: bool,
    base_dir: str | None,
    force_rebuild: bool,
) -> dict:
    if override_mode:
        runs_dir, arch_dir, manifest_path, out_path = _resolve_runs_paths(ensure_dirs=False)
    else:
        runs_dir, arch_dir, manifest_path, out_path = _resolve_runs_paths(
            profile_id=pid,
            base_dir=base_dir,
            ensure_dirs=False,
        )
    manifest = _load_manifest(manifest_path)
    prev_runs_order = list(manifest.get("runs_order") or [])
    prev_schema_matched = (manifest.get("schema_version") == MANIFEST_SCHEMA_VERSION) and not force_rebuild
    prev_runs_meta_by_id: dict[str, dict] = {}
    if prev_schema_matched:
        for rm in manifest.get("runs_meta") or []:
            if isinstance(rm, dict) and rm.get("run_id"):
                prev_runs_meta_by_id[str(rm["run_id"])] = rm
    return {
        "pid": pid,
        "runs_dir": runs_dir,
        "arch_dir": arch_dir,
        "manifest_path": manifest_path,
        "out_path": out_path,
        "manifest": manifest,
        "prev_runs_order": prev_runs_order,
        "prev_schema_matched": prev_schema_matched,
        "prev_runs_meta_by_id": prev_runs_meta_by_id,
        "all_summaries": [],
        "runs_order": [],
        "runs_meta": [],
        "already_kept_ids": set(),
        "touched": False,
        "dirs_created": False,
    }


def extract_all_runs(
    strategy_name: str = "auto",
    force_rebuild: bool = False,
    log_dir: str | None = None,
    profile_id: str | None = None,
    base_dir: str | None = None,
) -> list[dict]:
    """
    真·按文件增量同步全部已完赛对局（支持多账号物理分桶）：
    - 对 (mtime, size) 未变化的历史日志，连 open().read() 都不调用，直接从归档秒读
    - 仅当存在新日志或正在写入的最新日志时，只读取从最后一个未完结/变更日志起的尾部 1~2 个文件
    - 无 `my_eid` 历史日志/归档归入主账号 `data/runs/`；副账号自动分桶至 `data/profiles/<eid>/runs/`
    """
    with _EXTRACT_LOCK:
        return _extract_all_runs_locked(
            strategy_name=strategy_name,
            force_rebuild=force_rebuild,
            log_dir=log_dir,
            profile_id=profile_id,
            base_dir=base_dir,
        )


def _extract_all_runs_locked(
    strategy_name: str = "auto",
    force_rebuild: bool = False,
    log_dir: str | None = None,
    profile_id: str | None = None,
    base_dir: str | None = None,
) -> list[dict]:
    active_log_dir = _resolve_active_log_dir(log_dir)
    if not active_log_dir or not os.path.isdir(active_log_dir):
        raise FileNotFoundError(
            f"游戏日志目录无效或未绑定：{active_log_dir!r}。请先在桌面控制台选择《篮球少女》游戏目录。"
        )
    override_mode = _runs_paths_are_overridden() and profile_id is None and base_dir is None
    active_pid = (
        profile_store.DEFAULT_PROFILE_ID
        if override_mode
        else _canonical_bucket_pid(profile_id, base_dir=base_dir)
    )

    buckets: dict[str, dict] = {}

    def _get_bucket(pid: str, *, ensure_dirs: bool = False) -> dict:
        key = profile_store.DEFAULT_PROFILE_ID if override_mode else _canonical_bucket_pid(pid, base_dir=base_dir)
        bk = buckets.get(key)
        if bk is None:
            bk = _make_profile_run_bucket(
                key,
                override_mode=override_mode,
                base_dir=base_dir,
                force_rebuild=force_rebuild,
            )
            buckets[key] = bk
        if ensure_dirs and not bk["dirs_created"]:
            os.makedirs(bk["arch_dir"], exist_ok=True)
            bk["dirs_created"] = True
        return bk

    primary_bk = _get_bucket(profile_store.DEFAULT_PROFILE_ID, ensure_dirs=True)
    active_bk = primary_bk if active_pid == profile_store.DEFAULT_PROFILE_ID else _get_bucket(active_pid, ensure_dirs=True)

    # 预加载已有副账号桶（仅在非 override 模式下按已有注册表加载，绝不主动创建 data/profiles/）
    if not override_mode:
        reg_state = profile_store.load_profiles_state(base_dir=base_dir)
        prim_rid = str(reg_state.get("primary_role_id") or "")
        for rid in (reg_state.get("profiles") or {}):
            norm_rid = profile_store.normalize_role_id(rid)
            if norm_rid and (not prim_rid or norm_rid != prim_rid):
                cand_runs = profile_store.get_runs_dir(profile_id=norm_rid, base_dir=base_dir, ensure_parent=False)
                if os.path.isdir(cand_runs):
                    _get_bucket(norm_rid, ensure_dirs=False)

    manifest = primary_bk["manifest"]
    prev_schema_matched = primary_bk["prev_schema_matched"]
    prev_log_meta = dict(manifest.get("log_meta") or {}) if prev_schema_matched else {}

    if manifest.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        # 协议解析/归档规则升级：清空 log_meta 强制重算当前现存日志，
        # 同时保留原有 runs_meta 并由下文兜底召回原始日志已被清理的历史归档，不丢失老战绩
        manifest["schema_version"] = MANIFEST_SCHEMA_VERSION
        manifest["log_meta"] = {}
        force_rebuild = True
    elif force_rebuild:
        # 强制重建：仅清空日志指纹让现存日志全部重算；保留 runs_meta，
        # 使原始日志已被清理的历史老局（archive/*.json 仍在）照常并入战绩总表，不被 --rebuild 丢弃
        manifest["log_meta"] = {}

    logs = sorted(
        glob.glob(os.path.join(active_log_dir, "*.txt")),
        key=lambda p: (os.path.getmtime(p), os.path.basename(p)),
    )
    log_path_by_name: dict[str, str] = {}
    cur_log_meta: dict[str, dict] = {}
    changed_logs = set()
    for lp in logs:
        bn = os.path.basename(lp)
        log_path_by_name[bn] = lp
        st = os.stat(lp)
        meta: dict = {"mtime": round(st.st_mtime, 2), "size": st.st_size}
        old_m = manifest.get("log_meta", {}).get(bn)
        if not old_m or old_m.get("mtime") != meta["mtime"] or old_m.get("size") != meta["size"]:
            changed_logs.add(bn)
            try:
                h_sha, t_sha = _log_boundary_hashes(lp, st.st_size)
                meta["head_sha1"] = h_sha
                meta["tail_sha1"] = t_sha
            except OSError:
                pass
        else:
            if old_m.get("head_sha1") and old_m.get("tail_sha1"):
                meta["head_sha1"] = old_m["head_sha1"]
                meta["tail_sha1"] = old_m["tail_sha1"]
            else:
                try:
                    h_sha, t_sha = _log_boundary_hashes(lp, st.st_size)
                    meta["head_sha1"] = h_sha
                    meta["tail_sha1"] = t_sha
                except OSError:
                    pass
            # 复用未变化日志已缓存的角色身份元数据，避免重复打开历史大日志
            if "role_id" in old_m:
                meta["role_id"] = str(old_m.get("role_id") or "")
            if "role_name" in old_m:
                meta["role_name"] = str(old_m.get("role_name") or "")
            if "profile_id" in old_m:
                meta["profile_id"] = str(old_m.get("profile_id") or "")
            if isinstance(old_m.get("profile_ids"), list):
                meta["profile_ids"] = [str(x) for x in old_m["profile_ids"] if str(x)]
            if isinstance(old_m.get("roles"), dict):
                meta["roles"] = {str(k): str(v or "") for k, v in old_m["roles"].items() if str(k)}
        cur_log_meta[bn] = meta

    # 快速通道 1：无任何日志变更时直接返回目标账号 detailed_runs.json
    if (
        not changed_logs
        and not force_rebuild
        and os.path.exists(active_bk["out_path"])
        and active_bk["manifest"].get("runs_order")
    ):
        try:
            with open(active_bk["out_path"], "r", encoding="utf-8") as f:
                cached_runs = json.load(f)
            if len(cached_runs) == len(active_bk["manifest"]["runs_order"]):
                return sorted(cached_runs, key=lambda r: r.get("seq_no", 0))
        except Exception:
            pass

    # 快速通道 2：活跃日志纯尾部追加且新增字节不含任何育成结算信号 -> O(delta) 秒返，零重写 detailed_runs/archive
    if (
        changed_logs
        and not force_rebuild
        and prev_schema_matched
        and os.path.exists(active_bk["out_path"])
        and active_bk["manifest"].get("runs_order")
        and set(cur_log_meta.keys()) == set(prev_log_meta.keys())
    ):
        pure_non_settling_append = True
        for bn in changed_logs:
            old_m = prev_log_meta.get(bn)
            new_m = cur_log_meta.get(bn)
            lp = log_path_by_name.get(bn)
            if not old_m or not new_m or not lp:
                pure_non_settling_append = False
                break
            old_sz = int(old_m.get("size") or 0)
            new_sz = int(new_m.get("size") or 0)
            old_head = str(old_m.get("head_sha1") or "")
            old_tail = str(old_m.get("tail_sha1") or "")
            if old_sz <= 0 or new_sz <= old_sz or not old_head or not old_tail:
                pure_non_settling_append = False
                break
            try:
                if _log_boundary_hashes(lp, old_sz) != (old_head, old_tail):
                    pure_non_settling_append = False
                    break
                if _append_slice_has_edu_settlement(lp, old_sz, new_sz):
                    pure_non_settling_append = False
                    break
            except OSError:
                pure_non_settling_append = False
                break
        if pure_non_settling_append:
            try:
                with open(active_bk["out_path"], "r", encoding="utf-8") as f:
                    cached_runs = json.load(f)
                if len(cached_runs) == len(active_bk["manifest"]["runs_order"]):
                    manifest["log_meta"] = cur_log_meta
                    storage_io.atomic_write_json(primary_bk["manifest_path"], manifest, indent=2, ensure_ascii=False)
                    return sorted(cached_runs, key=lambda r: r.get("seq_no", 0))
            except Exception:
                pass

    import live_coach as lc
    req_strategy_name = str(strategy_name or "auto").strip() or "auto"
    is_auto_strategy = req_strategy_name.lower() == "auto"
    strategy = None if is_auto_strategy else lc.load_strategy(req_strategy_name)
    strategy_cache: dict[str, dict] = {}

    # 计算需要真正打开读取的最小日志集合：支持跨 3+ 文件续玩拼接，确保不丢弃前驱开局或中间段
    log_basenames = [os.path.basename(lp) for lp in logs]
    bn_to_idx = {bn: i for i, bn in enumerate(log_basenames)}
    all_existing_runs_meta = [rm for bk in buckets.values() for rm in (bk["manifest"].get("runs_meta") or [])]
    if not force_rebuild and all_existing_runs_meta:
        first_dirty_idx = len(logs)
        for idx_l, bn in enumerate(log_basenames):
            if bn in changed_logs:
                first_dirty_idx = min(first_dirty_idx, max(0, idx_l - 1))
                break

        if first_dirty_idx < len(logs):
            need_back = False
            for check_i in range(first_dirty_idx, len(logs)):
                if check_i == first_dirty_idx or log_basenames[check_i] in changed_logs:
                    _, orphan_cont = inspect_log_prefix_boundary(logs[check_i])
                    if orphan_cont:
                        need_back = True
                        break
            if need_back:
                while first_dirty_idx > 0:
                    first_dirty_idx -= 1
                    has_start, orphan_cont = inspect_log_prefix_boundary(logs[first_dirty_idx])
                    if has_start and not orphan_cont:
                        break

            # 若已有跨多文件归档局的结尾落入脏区，同步把起局日志拉入脏区
            for rm in all_existing_runs_meta:
                end_i = bn_to_idx.get(rm.get("end_log", ""))
                start_i = bn_to_idx.get(rm.get("log", ""))
                if end_i is not None and end_i >= first_dirty_idx and start_i is not None:
                    first_dirty_idx = min(first_dirty_idx, start_i)

        dirty_log_set = set(log_basenames[first_dirty_idx:])
    else:
        dirty_log_set = set(log_basenames)

    # 1. 先按账号桶复用 dirty_log_set 之前所有完全静止的历史归档（零大文件 IO）
    for bk in list(buckets.values()):
        for rm in bk["manifest"].get("runs_meta", []):
            if rm["log"] not in dirty_log_set and rm["end_log"] not in dirty_log_set:
                arch_file = os.path.join(bk["arch_dir"], f"{rm['run_id']}.json")
                if os.path.exists(arch_file):
                    try:
                        with open(arch_file, "r", encoding="utf-8") as af:
                            arch_data = json.load(af)
                        if not _is_plausible_archived_run(arch_data):
                            continue
                        summ = {
                            k: v
                            for k, v in arch_data.items()
                            if k not in _SUMMARY_STRIP_DETAIL_KEYS
                        }
                        summ["seq_no"] = len(bk["all_summaries"]) + 1
                        bk["all_summaries"].append(summ)
                        bk["runs_order"].append(rm["run_id"])
                        bk["runs_meta"].append(rm)
                        bk["already_kept_ids"].add(rm["run_id"])
                    except Exception:
                        pass

    # 2. 仅对尾部 dirty_log_set 执行逐行流式过滤 + 逐局实时账号身份追踪 + 单局即时归档与分桶落盘（严禁整文件 f.read()）
    # 彻底解耦“单日志文件仅归属单一账号”假设，支持同客户端进程内多账号切换精确分桶
    known_role_names: dict[str, str] = {}
    if not override_mode:
        for _rid, _entry in (profile_store.load_profiles_state(base_dir=base_dir).get("profiles") or {}).items():
            if isinstance(_entry, dict):
                _nm = str(_entry.get("role_name") or "").strip()
                if _rid and _nm:
                    known_role_names[str(_rid)] = _nm

    def _register_seen_role(rid: str, rname: str) -> str:
        clean_rid = str(rid or "").strip()
        clean_rname = str(rname or "").strip()
        if clean_rid and clean_rname:
            known_role_names[clean_rid] = clean_rname
        elif clean_rid and not clean_rname:
            clean_rname = known_role_names.get(clean_rid, "")
        if not clean_rid or override_mode:
            return profile_store.DEFAULT_PROFILE_ID
        rec = profile_store.record_seen_profile(
            clean_rid,
            clean_rname,
            source="analyzer",
            base_dir=base_dir,
            auto_switch=False,
        )
        return str(rec.get("profile_id") or profile_store.DEFAULT_PROFILE_ID)

    pending_run: dict | None = None

    def _flush_pending_run() -> None:
        nonlocal pending_run
        if pending_run is None:
            return
        cur_item = pending_run
        pending_run = None
        log_tag = (
            f"{cur_item['log']}➔{cur_item['end_log']}"
            if cur_item["end_log"] != cur_item["log"]
            else f"{cur_item['log']}#{cur_item['run_index']}"
        )
        run_id = sanitize_run_id(log_tag)
        run_my_eid = str(cur_item.get("role_id") or "").strip()
        run_role_name = str(cur_item.get("role_name") or known_role_names.get(run_my_eid) or "").strip()
        if run_my_eid:
            target_pid = _register_seen_role(run_my_eid, run_role_name)
        else:
            target_pid = profile_store.DEFAULT_PROFILE_ID
        bk = _get_bucket(target_pid, ensure_dirs=True)
        bk["touched"] = True
        if run_id in bk["already_kept_ids"]:
            return
        arch_file = os.path.join(bk["arch_dir"], f"{run_id}.json")
        # 若该局此前因旧版“单文件单账号”被误归档到其他账号桶，主动清理错桶残档，防日后原始日志清理后被兜底召回
        if not override_mode:
            for other_bk in buckets.values():
                if other_bk["pid"] == bk["pid"]:
                    continue
                stale_arch = os.path.join(other_bk["arch_dir"], f"{run_id}.json")
                if os.path.isfile(stale_arch):
                    try:
                        os.remove(stale_arch)
                        other_bk["touched"] = True
                    except OSError:
                        pass
        involved_changed = (cur_item["log"] in changed_logs) or (cur_item["end_log"] in changed_logs)
        seg_text = "\n".join(cur_item["chunks"])
        cur_item["chunks"] = []
        seg_sig = _compute_seg_sig(seg_text)
        prev_rm = bk["prev_runs_meta_by_id"].get(run_id) if bk["prev_schema_matched"] else None
        can_reuse_settled = bool(
            bk["prev_schema_matched"]
            and cur_item["has_settled"]
            and prev_rm
            and prev_rm.get("seg_sig") == seg_sig
            and prev_rm.get("log") == cur_item["log"]
            and prev_rm.get("end_log") == cur_item["end_log"]
        )
        if not force_rebuild and (not involved_changed or can_reuse_settled) and os.path.exists(arch_file):
            try:
                with open(arch_file, "r", encoding="utf-8") as af:
                    arch_data = json.load(af)
                if not _is_plausible_archived_run(arch_data):
                    raise ValueError("implausible archived run")
                # 补齐旧归档中缺失的 my_eid / role_name（不强行重算老局）
                if run_my_eid and (
                    str(arch_data.get("my_eid") or "") != run_my_eid
                    or (run_role_name and not arch_data.get("role_name"))
                ):
                    arch_data["my_eid"] = run_my_eid
                    if run_role_name and not arch_data.get("role_name"):
                        arch_data["role_name"] = run_role_name
                    storage_io.atomic_write_json(arch_file, arch_data, indent=2, ensure_ascii=False)
                summ = {
                    k: v
                    for k, v in arch_data.items()
                    if k not in _SUMMARY_STRIP_DETAIL_KEYS
                }
                summ["seq_no"] = len(bk["all_summaries"]) + 1
                bk["all_summaries"].append(summ)
                bk["runs_order"].append(run_id)
                bk["runs_meta"].append({
                    "run_id": run_id,
                    "log": cur_item["log"],
                    "end_log": cur_item["end_log"],
                    "seg_sig": seg_sig,
                })
                bk["already_kept_ids"].add(run_id)
                return
            except Exception:
                pass

        seq_no = len(bk["all_summaries"]) + 1
        res_built = build_single_run_archive(
            {
                "log": cur_item["log"],
                "end_log": cur_item["end_log"],
                "run_index": cur_item["run_index"],
                "seg": seg_text,
                "has_settled": cur_item["has_settled"],
                "my_eid": run_my_eid,
                "role_name": run_role_name,
            },
            seq_no,
            lc,
            strategy,
            strategy_name=req_strategy_name,
            strategy_cache=strategy_cache,
        )
        if not res_built:
            return

        summ = res_built["summary"]
        detail = res_built["detail"]
        storage_io.atomic_write_json(arch_file, detail, indent=2, ensure_ascii=False)
        bk["all_summaries"].append(summ)
        bk["runs_order"].append(run_id)
        bk["runs_meta"].append({
            "run_id": run_id,
            "log": cur_item["log"],
            "end_log": cur_item["end_log"],
            "seg_sig": seg_sig,
        })
        bk["already_kept_ids"].add(run_id)

    for lp in logs:
        bn = os.path.basename(lp)
        if bn not in dirty_log_set:
            continue
        need_pre = bool(pending_run is not None and not pending_run["has_settled"])
        file_roles_map: dict[str, str] = {}
        try:
            for ev in iter_compact_runs_from_log_file(lp, need_prefix=need_pre, with_role_identity=True):
                ev_kind = ev[0]
                if ev_kind == "roles_summary":
                    file_roles_map = dict(ev[1] or {})
                elif ev_kind == "prefix":
                    _, prefix_txt, has_cont, pre_ident = ev
                    pre_rid = str((pre_ident or {}).get("role_id") or "").strip()
                    pre_rname = str((pre_ident or {}).get("role_name") or "").strip()
                    if pre_rid and pre_rname:
                        known_role_names[pre_rid] = pre_rname
                    if (
                        prefix_txt
                        and pending_run is not None
                        and not pending_run["has_settled"]
                        and has_cont
                    ):
                        pend_rid = str(pending_run.get("role_id") or "").strip()
                        # 若跨文件续玩时前段与后段明确分属不同账号，绝不跨账号错误拼接
                        if pend_rid and pre_rid and pend_rid != pre_rid:
                            _flush_pending_run()
                        else:
                            if not pend_rid and pre_rid:
                                pending_run["role_id"] = pre_rid
                            if not pending_run.get("role_name") and pre_rname:
                                if not pend_rid or pend_rid == pre_rid:
                                    pending_run["role_name"] = pre_rname
                            pending_run["chunks"].append(prefix_txt)
                            pending_run["end_log"] = bn
                            if lc.has_education_result(prefix_txt):
                                pending_run["has_settled"] = True
                                _flush_pending_run()
                else:
                    _, run_idx, run_txt, run_ident = ev
                    _flush_pending_run()
                    run_rid = str((run_ident or {}).get("role_id") or "").strip()
                    run_rname = str((run_ident or {}).get("role_name") or "").strip()
                    if run_rid and run_rname:
                        known_role_names[run_rid] = run_rname
                    is_settled = lc.has_education_result(run_txt)
                    pending_run = {
                        "log": bn,
                        "end_log": bn,
                        "run_index": run_idx,
                        "chunks": [run_txt],
                        "has_settled": is_settled,
                        "role_id": run_rid,
                        "role_name": run_rname,
                    }
                    if is_settled:
                        _flush_pending_run()
        except OSError:
            continue

        # 注册该日志中观测到的全部账号身份（不切号），并写入 log_meta 供多账号摘要与增量复用
        file_pids: list[str] = []
        last_rid = ""
        last_rname = ""
        for rid, rname in file_roles_map.items():
            clean_rid = str(rid or "").strip()
            clean_rname = str(rname or "").strip()
            if not clean_rid:
                continue
            tpid = _register_seen_role(clean_rid, clean_rname)
            if tpid not in file_pids:
                file_pids.append(tpid)
            last_rid = clean_rid
            last_rname = clean_rname or known_role_names.get(clean_rid, "")
        if not file_pids:
            file_pids = [profile_store.DEFAULT_PROFILE_ID]
        cur_log_meta[bn]["role_id"] = last_rid
        cur_log_meta[bn]["role_name"] = last_rname
        cur_log_meta[bn]["profile_id"] = file_pids[-1]
        cur_log_meta[bn]["profile_ids"] = file_pids
        cur_log_meta[bn]["roles"] = {
            str(k): str(v or known_role_names.get(str(k), ""))
            for k, v in file_roles_map.items()
            if str(k).strip()
        }

    _flush_pending_run()

    # 3. 各账号桶各自兜底召回本桶 archive/ 中尚未登记、且原始日志已不在当前 Logs/ 目录下的合法历史归档
    cur_log_names = set(log_basenames)
    for bk in buckets.values():
        seen_ids = set(bk["runs_order"])
        if os.path.isdir(bk["arch_dir"]):
            for arch_fp in sorted(glob.glob(os.path.join(bk["arch_dir"], "*.json"))):
                try:
                    with open(arch_fp, "r", encoding="utf-8") as af:
                        arch_data = json.load(af)
                except Exception:
                    continue
                rid = str(arch_data.get("run_id") or os.path.splitext(os.path.basename(arch_fp))[0])
                if not rid or rid in seen_ids:
                    continue
                arch_log = str(arch_data.get("log") or "")
                arch_end_log = str(arch_data.get("end_log") or arch_log)
                if (arch_log and arch_log in cur_log_names) or (arch_end_log and arch_end_log in cur_log_names):
                    continue
                if not override_mode:
                    arch_eid = str(arch_data.get("my_eid") or "").strip()
                    if arch_eid:
                        expected_pid = _canonical_bucket_pid(
                            profile_store.resolve_profile_id_for_role(arch_eid, base_dir=base_dir),
                            base_dir=base_dir,
                        )
                        if expected_pid != bk["pid"]:
                            continue
                if not _is_plausible_archived_run(arch_data):
                    continue
                summ = {
                    k: v
                    for k, v in arch_data.items()
                    if k not in _SUMMARY_STRIP_DETAIL_KEYS
                }
                summ["run_id"] = rid
                summ.setdefault("my_eid", "")
                bk["all_summaries"].append(summ)
                bk["runs_order"].append(rid)
                bk["runs_meta"].append({"run_id": rid, "log": arch_log, "end_log": arch_end_log})
                seen_ids.add(rid)

        # 统一按真实对局时间升序重排并重编 seq_no，保证历史召回局与新解析局时间线一致
        if bk["all_summaries"]:
            combined = list(zip(bk["all_summaries"], bk["runs_order"], bk["runs_meta"]))
            combined.sort(
                key=lambda t: _parse_archive_sort_key(
                    t[1],
                    t[2].get("log", "") or t[0].get("log", ""),
                    end_log=t[2].get("end_log", "") or t[0].get("end_log", ""),
                    run_index=int(t[0].get("run_index") or 0),
                    ended_at=str(t[0].get("ended_at") or ""),
                    started_at=str(t[0].get("started_at") or ""),
                )
            )
            bk["all_summaries"] = []
            bk["runs_order"] = []
            bk["runs_meta"] = []
            for idx_s, (summ, rid, rm) in enumerate(combined, start=1):
                summ["seq_no"] = idx_s
                bk["all_summaries"].append(summ)
                bk["runs_order"].append(rid)
                bk["runs_meta"].append(rm)

        # 防护：schema 升级/全量重算若意外得到 0 局，但磁盘上原先已有归档，
        # 禁止用空结果覆盖，避免并发扫描或日志目录异常把战绩表清空。
        if not bk["all_summaries"] and bk["prev_runs_order"] and force_rebuild and bk["pid"] == active_bk["pid"]:
            raise RuntimeError(
                f"全量重算未解析到任何完赛局（日志目录共 {len(logs)} 个文件），已保留原有 {len(bk['prev_runs_order'])} 局归档未覆盖。"
            )

        is_primary_bk = bk["pid"] == primary_bk["pid"]
        is_active_bk = bk["pid"] == active_bk["pid"]
        if not (is_primary_bk or is_active_bk or bk["touched"] or bk["runs_order"] or os.path.exists(bk["manifest_path"])):
            continue

        os.makedirs(bk["arch_dir"], exist_ok=True)
        sorted_by_rank = sorted(bk["all_summaries"], key=lambda r: r["final_rank"], reverse=True)
        should_write_out = True
        if os.path.exists(bk["out_path"]):
            try:
                with open(bk["out_path"], "r", encoding="utf-8") as f:
                    existing_runs = json.load(f)
                if existing_runs == sorted_by_rank:
                    should_write_out = False
            except Exception:
                pass
        if should_write_out:
            storage_io.atomic_write_json(bk["out_path"], sorted_by_rank, indent=2, ensure_ascii=False)

        bk_manifest = bk["manifest"]
        bk_manifest["schema_version"] = MANIFEST_SCHEMA_VERSION
        if is_primary_bk:
            bk_manifest["log_meta"] = cur_log_meta
        else:
            bk_manifest["log_meta"] = {
                bn: m
                for bn, m in cur_log_meta.items()
                if m.get("profile_id") == bk["pid"] or bk["pid"] in (m.get("profile_ids") or [])
            }
        bk_manifest["runs_order"] = bk["runs_order"]
        bk_manifest["runs_meta"] = bk["runs_meta"]
        storage_io.atomic_write_json(bk["manifest_path"], bk_manifest, indent=2, ensure_ascii=False)

    return active_bk["all_summaries"]


def load_detailed_runs(
    profile_id: str | None = None,
    *,
    base_dir: str | None = None,
) -> list[dict]:
    """直接读取指定（或当前激活）账号已落盘的 `detailed_runs.json`（零日志重扫）。"""
    _, _, _, out_path = _resolve_runs_paths(profile_id=profile_id, base_dir=base_dir, ensure_dirs=False)
    if not os.path.exists(out_path):
        return []
    try:
        with open(out_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, list):
            for r in data:
                if isinstance(r, dict):
                    r.setdefault("my_eid", "")
            return data
    except Exception:
        pass
    return []


def load_archived_run(
    run_offset: int = 1,
    *,
    profile_id: str | None = None,
    base_dir: str | None = None,
) -> dict | None:
    """直接从增量归档库读取指定（或当前激活）账号倒数第 run_offset 局的完整明细（自动触发毫秒级增量同步）。"""
    runs = extract_all_runs(profile_id=profile_id, base_dir=base_dir)
    if not runs:
        return None
    by_time = sorted(runs, key=lambda r: r["seq_no"])
    idx = max(0, len(by_time) - max(1, int(run_offset)))
    target = by_time[idx]
    run_id = target.get("run_id") or sanitize_run_id(target["log_tag"])
    _, arch_dir, _, _ = _resolve_runs_paths(profile_id=profile_id, base_dir=base_dir, ensure_dirs=False)
    arch_file = os.path.join(arch_dir, f"{run_id}.json")
    if os.path.exists(arch_file):
        with open(arch_file, "r", encoding="utf-8") as f:
            return json.load(f)
    return target


def print_learning_report(runs: list[dict], *, chapter_cfg_id: int | None = None):
    if chapter_cfg_id is not None:
        runs = filter_runs_by_chapter(runs, chapter_cfg_id=chapter_cfg_id)
    if not runs:
        print("未找到任何已结算的完整育成记录。")
        return

    by_time = sorted(runs, key=lambda r: r["seq_no"])
    recent_runs = by_time[-5:]
    groups = group_runs_by_chapter(runs)

    print("=" * 92)
    print(f"🏀 LQSNCoach 历史战绩全维复盘报告（共归档 {len(runs)} 局完整育成，共 {len(groups)} 个剧本分组，单局明细已存 data/runs/archive/）")
    print("=" * 92)

    print("\n🕒 【最近 5 局实战成绩单（按时间从近到远）】")
    for r in reversed(recent_runs):
        mode_s = get_run_mode_label(r)
        is_blizz_r = is_blizzard_chapter(get_run_chapter_id(r))
        cap_s = f"⚠️触顶:{'/'.join(r['capped_stats'])}" if r["capped_stats"] else "✅无溢出"
        short_s = f"📉短板:{'/'.join(r['short_stats'])}" if r["short_stats"] else "✅全维>=1150"
        if is_blizz_r:
            m_lvs = r.get("building_levels_by_mat") or {}
            extra_r = (
                f"终温 {r.get('final_temperature', '?')}°C | "
                f"建筑 球{m_lvs.get('23', m_lvs.get(23, 0))}/餐{m_lvs.get('22', m_lvs.get(22, 0))}/营{m_lvs.get('21', m_lvs.get(21, 0))} "
                f"(汇Lv{r.get('building_total_level', 0)})"
            )
            if r.get("has_lamp"):
                extra_r += f" | 灯熟{r.get('lamp_trammel', 0)}"
        else:
            extra_r = f"爆 {r['mgr_explosive']}次"
        print(
            f"  • [{mode_s} · {r['log_tag']}] (ID: {r.get('run_id', '')}) 评分 {r['final_rank']} | 六维和 {r['stat_sum']} (低{r['min_stat']}/高{r['max_stat']}) "
            f"| {extra_r} | 阵容: {r['lineup']}"
        )
        print(
            f"    └ 军师首选一致: {r['coach_match_pct']}% (前二 {r['coach_top2_pct']}%, 均亏 -{r['avg_turn_ev_loss']} EV/训) "
            f"| 周末一致: {r['weekend_match_pct']}% | {cap_s} | {short_s}"
        )
        if "crit_maxed_total" in r:
            emt = r.get("equip_max_turns", {}) or {}
            emt_s = "/".join(f"T{tn}" for tn in sorted(emt.values())) or "无"
            print(
                f"    └ 🌈暴击器材满彩: {r['crit_maxed_total']}/{r.get('crit_equip_total', '?')} 张 "
                f"(T12前 {r.get('crit_maxed_by_t12', 0)} · T15前 {r.get('crit_maxed_by_t15', 0)}) | 满彩训次 {emt_s}"
            )
        if r.get("note_superpower_carry_stars", 0) > 0 or r.get("note_superpower_trigger_stars", 0) > 0:
            print(
                f"    └ ✨笔记·经理的超能力: 触发 {r.get('note_superpower_trigger_stars', 0)}★ "
                f"({r.get('note_superpower_trigger_count', 0)}次 / 累计全六维 +{r.get('note_superpower_stat_gain', 0)} · "
                f"开局携带 {r.get('note_superpower_carry_stars', 0)}★)"
            )

    def _avg(lst, key_fn):
        return sum(key_fn(x) for x in lst) / max(1, len(lst))

    # 严格按 (season_id, chapter_cfg_id) 分组输出 Top 5 与基线对比，严禁把雪原 ch6/ch7 混入 ch5
    for (s_id, ch_id), grp_runs in sorted(groups.items()):
        grp_label = get_run_mode_label({"season_id": s_id, "chapter_cfg_id": ch_id})
        is_blizz_g = is_blizzard_chapter(ch_id)
        by_rank = sorted(grp_runs, key=lambda r: r["final_rank"], reverse=True)
        top_runs = by_rank[:5]
        base = compute_chapter_baseline_stats(grp_runs, chapter_cfg_id=ch_id, season_id=s_id)
        print(
            f"\n🏆 【{grp_label} · 历史 Top {len(top_runs)} 标杆（组内共 {base['count']} 局 · 均分 {base['avg_rank']:.0f} · 均六维 {base['avg_stat_sum']:.0f}）】"
        )
        for r in top_runs:
            b_dist = {int(k): v for k, v in r["building_dist"].items()}
            if is_blizz_g:
                b_str = f"🎰扭蛋{b_dist.get(12,0)}/🎮电玩{b_dist.get(11,0)}/💼打工{b_dist.get(10,0)}/💤休养{b_dist.get(9,0)}"
                m_lvs = r.get("building_levels_by_mat") or {}
                m_s = (
                    f"终温 {r.get('final_temperature', '?')}°C · 汇Lv{r.get('building_total_level', 0)}"
                    f"(球{m_lvs.get('23', m_lvs.get(23, 0))}/餐{m_lvs.get('22', m_lvs.get(22, 0))}/营{m_lvs.get('21', m_lvs.get(21, 0))})"
                )
            else:
                b_str = f"🎰扭蛋{b_dist.get(6,0)}/🎮街机{b_dist.get(3,0)}/💼打工{b_dist.get(8,0)}/💤休息{b_dist.get(1,0)}"
                m_s = f"爆 {r['mgr_explosive']}次"
            print(
                f"  • 评分 {r['final_rank']} | 六维和 {r['stat_sum']} (最低 {r['min_stat']}) | {m_s} "
                f"| 军师前二命中 {r['coach_top2_pct']}% (均亏 -{r['avg_turn_ev_loss']} EV) | 周末[{b_str}] ({r['log_tag']})"
            )

        if not is_blizz_g:
            mid_runs = [r for r in by_rank if 8000 <= r["final_rank"] < 8600]
            if mid_runs:
                print("\n📊 【东部(ch5) 高分局 (Top 5) vs 8000~8599 瓶颈局 实证数据对比】")
                print(
                    f"  1. 六维水桶底盘：Top 5 平均六维总和 {_avg(top_runs, lambda x: x['stat_sum']):.0f}（最低单项 {_avg(top_runs, lambda x: x['min_stat']):.0f}）"
                    f" vs 瓶颈局 {_avg(mid_runs, lambda x: x['stat_sum']):.0f}（最低单项 {_avg(mid_runs, lambda x: x['min_stat']):.0f}）"
                )
                print(
                    f"  2. 平时训练损耗：Top 5 平均每训偏离最优 -{_avg(top_runs, lambda x: x['avg_turn_ev_loss']):.1f} EV（前二命中 {_avg(top_runs, lambda x: x['coach_top2_pct']):.1f}%）"
                    f" vs 瓶颈局 -{_avg(mid_runs, lambda x: x['avg_turn_ev_loss']):.1f} EV（前二命中 {_avg(mid_runs, lambda x: x['coach_top2_pct']):.1f}%）"
                )
                print(
                    f"  3. 周末资源转化：Top 5 平均（🎰扭蛋 {_avg(top_runs, lambda x: int(x['building_dist'].get('6', x['building_dist'].get(6, 0)))):.1f} 次 + 🎮街机 {_avg(top_runs, lambda x: int(x['building_dist'].get('3', x['building_dist'].get(3, 0)))):.1f} 次，"
                    f"💤睡觉仅 {_avg(top_runs, lambda x: int(x['building_dist'].get('1', x['building_dist'].get(1, 0)))):.1f} 次）"
                    f" vs 瓶颈局（🎰扭蛋 {_avg(mid_runs, lambda x: int(x['building_dist'].get('6', x['building_dist'].get(6, 0)))):.1f} 次 + 🎮街机 {_avg(mid_runs, lambda x: int(x['building_dist'].get('3', x['building_dist'].get(3, 0)))):.1f} 次，"
                    f"💤睡觉 {_avg(mid_runs, lambda x: int(x['building_dist'].get('1', x['building_dist'].get(1, 0)))):.1f} 次）"
                )

    latest = by_time[-1]
    latest_is_blizz = is_blizzard_chapter(get_run_chapter_id(latest))
    latest_mode = get_run_mode_label(latest)
    print(f"\n🔍 【最新一局 ({latest_mode} · {latest['log_tag']} · {latest['final_rank']}分) 数据速览】")
    findings = []
    if latest["capped_stats"] and latest["short_stats"]:
        findings.append(
            f"📊 属性分布：{'/'.join(latest['capped_stats'])} 达到 100% 属性上限，{'/'.join(latest['short_stats'])} 未满 1150。"
        )
    elif latest["short_stats"]:
        findings.append(
            f"📊 短板属性：{'/'.join(latest['short_stats'])} 未满 1150。"
        )
    if latest_is_blizz:
        m_lvs = latest.get("building_levels_by_mat") or {}
        findings.append(
            f"❄️ 雪原终态：终温 {latest.get('final_temperature', '?')}°C（{latest.get('final_temperature_tier') or '-'}），"
            f"球场 Lv{m_lvs.get('23', m_lvs.get(23, 0))} / 餐车 Lv{m_lvs.get('22', m_lvs.get(22, 0))} / 营舍 Lv{m_lvs.get('21', m_lvs.get(21, 0))}，"
            f"汇总 Lv{latest.get('building_total_level', 0)}。"
        )
    elif latest["mgr_explosive"] < 10:
        findings.append(
            f"🎺 经理爆发：本局共触发 {latest['mgr_explosive']} 次。"
        )
    if latest["avg_turn_ev_loss"] >= 10.0:
        findings.append(
            f"🏋️ 平训 EV 差值：平均每训与模型首选相差 -{latest['avg_turn_ev_loss']:.1f} EV（明细见 data/runs/archive/{latest.get('run_id', '')}.json 的 top_suboptimal_turns）。"
        )
    if latest["weekend_match_pct"] < 70.0:
        findings.append(
            f"🌴 周末路线一致率：{latest['weekend_match_pct']:.1f}%。"
        )
    if not findings:
        findings.append("🎉 本局无异常波动项。")
    for idx_f, fd in enumerate(findings, 1):
        print(f"  {idx_f}. {fd}")
    print("\n💡 提示：输入 `python3 src/analyzer.py` 秒读增量战绩库；加 `--chapter 6/7/5` 可单看某剧本；加 `--rebuild` 可重算全部历史归档。")
    print("=" * 92)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="LQSNCoach 历史战绩增量归档与复盘分析器")
    parser.add_argument("--strategy", default="auto", help="策略名称（默认 auto 按每局阵容流派自动映射）")
    parser.add_argument("--rebuild", action="store_true", help="强制重新扫描全部原始日志并重建 archive/")
    parser.add_argument("--chapter", type=int, default=None, help="按 chapter_cfg_id 筛选展示（如 5/6/7）")
    args = parser.parse_args()
    if not _resolve_active_log_dir():
        _, _prompted_log_dir = resolve_game_dirs(interactive_on_missing=True)
        if _prompted_log_dir:
            LOG_DIR = _prompted_log_dir
    runs = extract_all_runs(strategy_name=args.strategy, force_rebuild=args.rebuild)
    print_learning_report(runs, chapter_cfg_id=args.chapter)
