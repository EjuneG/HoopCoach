#!/usr/bin/env python3
"""
run_replayer.py — 历史育成日志片段拼接、回合重放与离线复盘分析。
单向分层 L3d：仅依赖标准库、edu_log_parser、coach_catalogs、edu_state_machine 与 ev_engine。
"""

from __future__ import annotations

from collections import deque
import glob
import os
import re

from coach_catalogs import (
    BLIZZARD_STORE_ITEM_CATALOG,
    BLIZZARD_WEEKEND_OPTIONS,
    LOG_DIR,
    STAT_NAMES,
    STORE_ITEM_CATALOG,
    TRAIN_NAMES,
    format_lineup_summary,
    get_effective_log_dir,
    is_blizzard_chapter,
    load_event_db,
    load_strategy,
)
from edu_log_parser import RoleIdentityTracker, apply_facility_book_purchase, parse_train_cmd_block
from edu_state_machine import (
    BLIZZARD_BUILD_ID_TO_MAT,
    apply_load_story_event,
    clone_state_snapshot,
    make_initial_state,
    parse_common_effects_store_extra_pct,
    update_state_from_token,
)
from ev_engine import (
    evaluate_story_event,
    evaluate_weekend_and_shop,
    format_weekday_shop_tip,
    get_whistle_step,
    score_training_turn,
)

_apply_facility_book_purchase = apply_facility_book_purchase


_EDU_RESULT_BLOCK_RE = re.compile(
    r"education\.sc_education_result\s*\{(.*?)\n\}",
    re.S,
)
_NON_EDU_NEW_RANK_CTX_RE = re.compile(
    r"(?:card\.sc_team_rank_reward|pvp\.cs_challenge_pvp|old_rank\s*=|home_pvp_score\s*=|total_point\s*=|new_mark\s*=|reward_idx_list\s*=)"
)

# 预编译离线重放高频词法正则（消除每局重复 re.compile 与逐 token re.search 缓存查找）
_RE_LOAD_STORY = re.compile(
    r"\[EDU_MODEL\]_LoadStory:\s+(\d+)\s+([^\t\r\n]+?)(?:\s+new_disable_speed_up=|\s{2,}|$)"
)
_RE_CMD_IDX = re.compile(r"\bcmd_idx\s*=\s*(\d+)")
_RE_CODE_VAL = re.compile(r"\bcode\s*=\s*(-?\d+)")
_RE_TOTAL_BONUS = re.compile(r"\btotal_bonus\s*=\s*(\d+)")
_RE_MULTI_VAL = re.compile(r"\bmulti\s*=\s*(\d+)")
_RE_STORE_ITEM_ID = re.compile(r"store_item_id\s*=\s*(\d+)")
_RE_ACTIVITY_IDS = re.compile(r"building_cfg_id\s*=\s*(\d+),selection_cfg_id\s*=\s*(\d+)")
_RE_NEXT_ACT_OR_EXIT = re.compile(r"request_call:\s+education\.(cs_train|cs_select_edu_activity|cs_exit_state)")
_RE_SELECT_TEAM_BLDG_IDX = re.compile(r"request_call:\s+education\.cs_select_team_building\s*\{\s*index\s*=\s*(\d+)")
_RE_BRANCH_IDX = re.compile(r"branch_idx\s*=\s*(\d+)")
_RE_BUILD_ID_VAL = re.compile(r"\bbuild_id\s*=\s*(\d+)")
_RE_BUILD_LV_VAL = re.compile(r"\bbuild_level\s*=\s*(\d+)")
_RE_IS_BURST_VAL = re.compile(r"\bis_burst\s*=\s*(true|false)\b")


def _get_store_item_name(item_id: int) -> str:
    """兼容老剧本 10xxx/20xxx 与雪原剧本 31xxx 商店道具名。"""
    meta = STORE_ITEM_CATALOG.get(item_id) or BLIZZARD_STORE_ITEM_CATALOG.get(item_id)
    if meta and meta.get("name"):
        return str(meta["name"])
    return f"道具#{item_id}"


def _apply_blizzard_dispatch_token(state: dict, tok: str) -> bool:
    """
    在离线回放中同步雪原服务端直推包：
    - education.sc_upgrade_building（含 build_id=1 汇总等级）
    - education.sc_refresh_witch_burst（雪灯祭开关）
    命中返回 True，非雪原直推包返回 False。
    """
    if "sc_upgrade_building" in tok:
        bm = _RE_BUILD_ID_VAL.search(tok)
        lm = _RE_BUILD_LV_VAL.search(tok)
        if bm and lm:
            bid = int(bm.group(1))
            lv = max(0, int(lm.group(1)))
            b_lvs = state.setdefault("building_levels", {})
            b_lvs[bid] = max(int(b_lvs.get(bid, 0) or 0), lv)
            if bid == 1:
                state["building_total_level"] = b_lvs[bid]
            else:
                mk = BLIZZARD_BUILD_ID_TO_MAT.get(bid)
                if mk is not None:
                    m_lvs = state.setdefault("building_levels_by_mat", {21: 0, 22: 0, 23: 0})
                    m_lvs[mk] = max(int(m_lvs.get(mk, 0) or 0), lv)
                    if 1 not in b_lvs:
                        state["building_total_level"] = sum(int(m_lvs.get(k, 0) or 0) for k in (21, 22, 23)) // 3
        return True
    if "sc_refresh_witch_burst" in tok:
        im = _RE_IS_BURST_VAL.search(tok)
        if im:
            is_b = im.group(1) == "true"
            state["witch_burst"] = is_b
            if not is_b and 9903300 not in (state.get("active_states") or set()):
                state["witch_burst_left_rounds"] = 0
        return True
    return False


# 极速非回溯锚点扫描正则（替代 dotall .*? 回溯大正则）
_RE_TURN_ANCHOR = re.compile(
    r"\[EDU_MODEL\] 更新育成数据\s*\{"
    r"|\[EDU_MODEL\] 更新后的通用效果数据[：:]?\s*\{"
    r"|\[EDU_MODEL\]解锁育成货币\s+\d+\s+\d+"
    r"|\[EDU_MODEL\]_LoadStory:\s+\d+\s+[^\r\n]+"
    r"|request_call:\s+education\.(?:cs_train|cs_decide|cs_buy_edu_item)\s*\{[^\r\n]*\}"
    r"|dispatch:\s+education\.(?:sc_train_result_end|sc_upgrade_building|sc_refresh_witch_burst)\s*\{"
)
_RE_WK_ANCHOR = re.compile(
    r"\[EDU_MODEL\] 更新育成数据\s*\{"
    r"|\[EDU_MODEL\] 更新后的通用效果数据[：:]?\s*\{"
    r"|\[EDU_MODEL\]解锁育成货币\s+\d+\s+\d+"
    r"|\[EDU_MODEL\]_LoadStory:\s+\d+\s+[^\r\n]+"
    r"|request_call:\s+education\.(?:cs_train|cs_decide|cs_select_edu_activity|cs_buy_edu_item|cs_exit_state)\s*\{[^\n]*\}"
    r"|dispatch:\s+education\.(?:sc_upgrade_building|sc_refresh_witch_burst)\s*\{"
)
_RE_STORY_ANCHOR = re.compile(
    r"\[EDU_MODEL\] 更新育成数据\s*\{"
    r"|\[EDU_MODEL\] 更新后的通用效果数据[：:]?\s*\{"
    r"|\[EDU_MODEL\]解锁育成货币\s+\d+\s+\d+"
    r"|\[EDU_MODEL\]_LoadStory:\s+\d+\s+[^\r\n]+"
    r"|\[SCENARIO\]进入选择节点"
    r"|request_call:\s+education\.(?:cs_train|cs_decide|cs_buy_edu_item|cs_event_branch)\s*\{[^\n]*\}"
    r"|dispatch:\s+education\.(?:sc_upgrade_building|sc_refresh_witch_burst)\s*\{"
)
_RE_ALL_ANCHOR = re.compile(
    r"\[EDU_MODEL\] 更新育成数据\s*\{"
    r"|\[EDU_MODEL\] 更新后的通用效果数据[：:]?\s*\{"
    r"|\[EDU_MODEL\]解锁育成货币\s+\d+\s+\d+"
    r"|\[EDU_MODEL\]_LoadStory:\s+\d+\s+[^\r\n]+"
    r"|\[SCENARIO\]进入选择节点"
    r"|request_call:\s+education\.(?:cs_train|cs_decide|cs_select_edu_activity|cs_buy_edu_item|cs_exit_state|cs_event_branch)\s*\{[^\r\n]*\}"
    r"|dispatch:\s+education\.(?:sc_train_result_end|sc_upgrade_building|sc_refresh_witch_burst)\s*\{"
)


def _extract_brace_token_fast(text: str, start: int, brace_end: int, allow_cr: bool = True) -> tuple[str | None, int]:
    r"""
    与原正则 `(?:\r?\n.*?\r?\n\}|[^\r\n]*\})` 或 `(?:\n.*?\n\}|[^\n]*\})` 100% 等价的零回溯扫描。
    返回 (matched_token_or_None, next_search_pos)。
    """
    n = len(text)
    if brace_end < n:
        ch = text[brace_end]
        if ch == "\n" or (allow_cr and ch == "\r" and brace_end + 1 < n and text[brace_end + 1] == "\n"):
            # 多行块：找首个 \n}（或 \r\n}）
            close = text.find("\n}", brace_end)
            if close != -1:
                end = close + 2
                return text[start:end], end
            return None, brace_end
    # 单行块：在当前行内贪婪匹配至最后一个 '}'
    nl = text.find("\n", brace_end)
    line_end = n if nl == -1 else nl
    if allow_cr and line_end > brace_end and text[line_end - 1] == "\r":
        line_end -= 1
    rbrace = text.rfind("}", brace_end, line_end)
    if rbrace != -1:
        end = rbrace + 1
        return text[start:end], end
    return None, brace_end


def _iter_anchored_tokens(text: str, anchor_re: re.Pattern[str], allow_cr: bool = True):
    """按严格顺序产出 (tok, end_pos)，行为与旧 `token_re.finditer(text)` 100% 等价。"""
    pos = 0
    n = len(text)
    search = anchor_re.search
    while pos < n:
        m = search(text, pos)
        if m is None:
            break
        s, e = m.start(), m.end()
        if text[e - 1] == "{" and (text.startswith("[EDU_MODEL]", s) or text.startswith("dispatch:", s)):
            tok, nxt = _extract_brace_token_fast(text, s, e, allow_cr=allow_cr)
            if tok is not None:
                yield tok, nxt
                pos = nxt
            else:
                pos = e
        else:
            yield text[s:e], e
            pos = e


def extract_education_result_ranks(text: str) -> list[int]:
    """
    精准提取育成结算包 (education.sc_education_result) 内的单局评价分 new_rank，
    严格排除队伍总评价奖励 (card.sc_team_rank_reward)、竞技场排名 (pvp.cs_challenge_pvp)
    及榜单积分等其他协议中的同名 new_rank 字段。
    """
    if not text or "new_rank" not in text:
        return []
    ranks: list[int] = []
    for bm in _EDU_RESULT_BLOCK_RE.finditer(text):
        rm = re.search(r"\bnew_rank\s*=\s*(\d+)\b", bm.group(1))
        if rm:
            val = int(rm.group(1))
            if 1000 <= val <= 20000:
                ranks.append(val)
    if ranks:
        return ranks

    # 兜底（仅用于无完整网络包头的极简日志/单测片段）：严禁命中任何非育成协议上下文
    for rm in re.finditer(r"\bnew_rank\s*=\s*(\d+)\b", text):
        val = int(rm.group(1))
        if not (3000 <= val <= 20000):
            continue
        ctx = text[max(0, rm.start() - 320) : min(len(text), rm.end() + 200)]
        if _NON_EDU_NEW_RANK_CTX_RE.search(ctx):
            continue
        disp_matches = list(re.finditer(r"dispatch:\s*([a-zA-Z0-9_.]+)", ctx))
        if disp_matches and disp_matches[-1].group(1) != "education.sc_education_result":
            continue
        ranks.append(val)
    return ranks


def has_education_result(text: str) -> bool:
    return bool(extract_education_result_ranks(text))


_RE_STARTUP_ANCHOR = re.compile(
    r"\[EDU_MODEL\] 更新育成数据\s*\{"
    r"|\[EDU_MODEL\]解锁育成货币\s+\d+\s+\d+"
    r"|request_call:\s+education\.(?:cs_train|cs_buy_edu_item)\s*\{[^\n]*\}"
)


def iter_startup_edu_tokens(text: str):
    """零回溯扫描当前育成段内的 EDU_MODEL 块与训练/购店请求（替代 HUD 冷启动慢正则）。"""
    for tok, _ in _iter_anchored_tokens(text, _RE_STARTUP_ANCHOR, allow_cr=False):
        yield tok


_RE_CS_START_EDU_LINE = re.compile(r"request_call:\s+education\.cs_start_education")
_RE_LOG_TS_PREFIX = re.compile(r"\[(\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2})\]")
_RE_DISPATCH_PROTO_LINE = re.compile(r"dispatch:\s*([a-zA-Z0-9_.]+)")
_RE_SWITCH_STATE_15 = re.compile(r"\[EDU_MODEL\]_SwitchState\s+进入状态:\s*15\b")

_STREAM_KEEP_DISPATCH_PROTOS = frozenset({
    "education.sc_education_result",
    "education.sc_train_result_end",
    "education.sc_upgrade_building",
    "education.sc_refresh_witch_burst",
    "education.cs_confirm_enter_blizzard",
    "education.cs_select_edu_slot_machines",
})

_STREAM_KEEP_REQ_MARKERS = (
    "education.cs_start_education",
    "education.cs_restore_education",
    "education.cs_end_education",
    "education.cs_train",
    "education.cs_decide",
    "education.cs_select_edu_activity",
    "education.cs_buy_edu_item",
    "education.cs_exit_state",
    "education.cs_event_branch",
    "education.cs_select_team_building",
    "education.cs_select_edu_slot_machines",
)

_MAX_STREAM_BLOCK_CHARS = 2 * 1024 * 1024


def _line_opens_multiline_brace(line: str) -> int:
    """若该行包含未闭合的 '{'（多行 Lua 表头），返回净大括号深度 (>0)；否则返回 0。"""
    bpos = line.find("{")
    if bpos == -1:
        return 0
    depth = line.count("{", bpos) - line.count("}", bpos)
    return depth if depth > 0 else 0


def _line_closes_multiline_block(line: str, depth: int, block_chars: int) -> bool:
    if depth <= 0 or block_chars >= _MAX_STREAM_BLOCK_CHARS:
        return True
    if line.startswith("}"):
        return True
    if line.rstrip("\r\n") == "}":
        return True
    return False


def inspect_log_prefix_boundary(log_path: str) -> tuple[bool, bool]:
    """
    O(1) 内存流式探测单份日志文件头部边界，替代整文件 f.read()：
    返回 `(has_start, orphan_cont)`：
      - `has_start`: 文件中是否出现 `request_call: education.cs_start_education`；
      - `orphan_cont`: 首个 `cs_start_education` 之前（或整份文件无新开局时）是否存在跨文件续玩痕迹且尚未结算。
    """
    has_start = False
    has_cont = False
    has_settled = False

    in_res_block = False
    res_depth = 0
    res_chars = 0
    res_buf: list[str] = []

    in_other_dispatch = False
    other_depth = 0
    other_chars = 0

    recent_lines: deque[str] = deque(maxlen=6)
    follow_new_rank_buf: list[str] = []
    follow_rem = 0

    try:
        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            for line in f:
                if _RE_CS_START_EDU_LINE.search(line):
                    has_start = True
                    break

                is_new_log_hdr = line.startswith("[") and (_RE_LOG_TS_PREFIX.match(line) is not None)

                if in_res_block:
                    if is_new_log_hdr:
                        if res_buf and has_education_result("".join(res_buf)):
                            has_settled = True
                        in_res_block = False
                        res_buf.clear()
                    else:
                        res_buf.append(line)
                        res_depth += line.count("{") - line.count("}")
                        res_chars += len(line)
                        if _line_closes_multiline_block(line, res_depth, res_chars):
                            if has_education_result("".join(res_buf)):
                                has_settled = True
                            in_res_block = False
                            res_buf.clear()
                        continue

                if in_other_dispatch:
                    if is_new_log_hdr:
                        in_other_dispatch = False
                    else:
                        other_depth += line.count("{") - line.count("}")
                        other_chars += len(line)
                        if _line_closes_multiline_block(line, other_depth, other_chars):
                            in_other_dispatch = False
                        continue

                if follow_rem > 0:
                    follow_new_rank_buf.append(line[:256])
                    follow_rem -= 1
                    if follow_rem == 0:
                        if has_education_result("".join(follow_new_rank_buf)):
                            has_settled = True
                        follow_new_rank_buf.clear()

                if "dispatch:" in line:
                    dm = _RE_DISPATCH_PROTO_LINE.search(line)
                    if dm:
                        proto = dm.group(1)
                        if proto == "education.sc_education_result":
                            has_cont = True
                            d = _line_opens_multiline_brace(line)
                            if d > 0:
                                in_res_block = True
                                res_depth = d
                                res_chars = len(line)
                                res_buf = [line]
                            elif has_education_result(line):
                                has_settled = True
                            continue
                        d = _line_opens_multiline_brace(line)
                        if d > 0:
                            in_other_dispatch = True
                            other_depth = d
                            other_chars = len(line)
                        continue

                if not has_cont and (
                    "cs_restore_education" in line
                    or "education.cs_" in line
                    or "education.sc_education_result" in line
                    or "[EDU_MODEL]" in line
                ):
                    has_cont = True

                if "new_rank" in line and not has_settled:
                    if "dispatch:" not in line or "education.sc_education_result" in line:
                        follow_new_rank_buf = list(recent_lines) + [line[:512]]
                        follow_rem = 2
                        if not _NON_EDU_NEW_RANK_CTX_RE.search(line):
                            has_cont = True
                else:
                    recent_lines.append(line[:256])

            if in_res_block and res_buf and not has_settled:
                if has_education_result("".join(res_buf)):
                    has_settled = True
            if follow_new_rank_buf and not has_settled:
                if has_education_result("".join(follow_new_rank_buf)):
                    has_settled = True
    except OSError:
        return False, False

    return has_start, bool(has_cont and not has_settled)


def iter_compact_runs_from_log_file(
    log_path: str,
    *,
    need_prefix: bool = True,
    with_role_identity: bool = False,
):
    """
    逐行流式解析单份日志文件，按 `request_call: education.cs_start_education` 切分对局，
    并剔除 90%+ 无关 Unity/大厅/通用效果噪声，仅保留战绩归档与离线回放所需的育成协议与 `[EDU_MODEL]` 块。
    彻底消除大日志（数百 MB ~ 数 GB）整文件 `f.read()` 引发的 `MemoryError`。

    按顺序产出（`with_role_identity=False` 默认保持 3 元组向后兼容）：
      - `("prefix", compact_prefix_text, prefix_has_cont)`（首个 `cs_start_education` 之前，或整文件无开局时在 EOF 产出；
        当 `need_prefix=False` 时不缓冲前缀文本，`compact_prefix_text` 为 `""`）；
      - `("run", run_index, compact_run_text)`（每局独立产出，1-indexed）。
    当 `with_role_identity=True` 时，每条 `prefix`/`run` 末尾附加该段发生时的权威账号快照
    `{"role_id": str, "role_name": str}`（支持同进程切号按局精确归属），并在文件末尾额外产出
    `("roles_summary", {role_id: role_name, ...})`。
    """
    cur_run_idx = 0
    prefix_has_cont = False
    prefix_emitted = False
    chunks: list[str] = []

    role_tracker = RoleIdentityTracker() if with_role_identity else None
    seen_roles: dict[str, str] = {}
    cur_seg_role_id = ""
    cur_seg_role_name = ""

    def _current_seg_identity() -> dict[str, str]:
        rid = cur_seg_role_id
        rname = seen_roles.get(rid) or cur_seg_role_name if rid else ""
        return {"role_id": rid, "role_name": rname}

    in_kept_block = False
    kept_depth = 0
    kept_chars = 0

    in_other_dispatch = False
    other_depth = 0
    other_chars = 0

    in_ce_compact = False
    ce_depth = 0
    ce_buf: list[str] = []
    last_emitted_ce_pct: int | None = None

    def _emit_compact_common_effect(pct: int) -> None:
        nonlocal last_emitted_ce_pct
        val = max(0, int(pct))
        if last_emitted_ce_pct == val:
            return
        last_emitted_ce_pct = val
        if val > 0:
            _emit_line(
                f"[EDU_MODEL] 更新后的通用效果数据 {{ [0] = {{ effect_type = 66, params = {val}, source_data = {{ source_type = 2 }} }} }}\n"
            )
        else:
            _emit_line("[EDU_MODEL] 更新后的通用效果数据 {}\n")

    last_ts_marker = ""
    emitted_ts_for_last = ""
    recent_lines: deque[str] = deque(maxlen=6)
    follow_lines_rem = 0

    def _emit_line(ln: str, *, need_ts: bool = False) -> None:
        nonlocal emitted_ts_for_last
        if cur_run_idx == 0 and not need_prefix:
            return
        if need_ts and last_ts_marker and _RE_LOG_TS_PREFIX.search(ln) is None:
            if emitted_ts_for_last != last_ts_marker:
                chunks.append(last_ts_marker)
                emitted_ts_for_last = last_ts_marker
        chunks.append(ln)
        if _RE_LOG_TS_PREFIX.search(ln) is not None:
            emitted_ts_for_last = last_ts_marker

    with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
        for line in f:
            if not line:
                continue
            # 0. 流式追踪权威登录账号（须置于块跳过分支之前，防止多行 sc_enter_game / CommitEvent 被吞）
            if role_tracker is not None:
                role_ev = role_tracker.feed_line(line)
                if role_ev:
                    ev_rid = str(role_ev.get("role_id") or "").strip()
                    ev_rname = str(role_ev.get("role_name") or "").strip()
                    if ev_rid:
                        if ev_rname or ev_rid not in seen_roles:
                            seen_roles[ev_rid] = ev_rname
                        if cur_run_idx == 0:
                            # 前缀尚未进入实质续玩前允许随切号更新；已进入续玩后锁定该段归属
                            if not prefix_has_cont or not cur_seg_role_id:
                                cur_seg_role_id = ev_rid
                                cur_seg_role_name = seen_roles.get(ev_rid) or ev_rname
                            elif ev_rid == cur_seg_role_id and ev_rname:
                                cur_seg_role_name = ev_rname
                        else:
                            # 已开启的对局严格锁定开局时的账号，绝不被完赛后大厅切号覆盖
                            if not cur_seg_role_id:
                                cur_seg_role_id = ev_rid
                                cur_seg_role_name = seen_roles.get(ev_rid) or ev_rname
                            elif ev_rid == cur_seg_role_id and ev_rname:
                                cur_seg_role_name = ev_rname
            is_ts_line = False
            if line[0] == "[":
                tm = _RE_LOG_TS_PREFIX.match(line)
                if tm is not None:
                    last_ts_marker = f"[{tm.group(1)}]\n"
                    is_ts_line = True

            # 1. 新局边界：无论当前处于何种块状态，立即收敛上一局并开启新局
            if "cs_start_education" in line and _RE_CS_START_EDU_LINE.search(line):
                in_kept_block = False
                in_other_dispatch = False
                in_ce_compact = False
                ce_depth = 0
                ce_buf.clear()
                last_emitted_ce_pct = None
                follow_lines_rem = 0
                recent_lines.clear()
                if cur_run_idx == 0:
                    prefix_emitted = True
                    if with_role_identity:
                        yield ("prefix", "".join(chunks) if need_prefix else "", prefix_has_cont, _current_seg_identity())
                    else:
                        yield ("prefix", "".join(chunks) if need_prefix else "", prefix_has_cont)
                else:
                    if with_role_identity:
                        yield ("run", cur_run_idx, "".join(chunks), _current_seg_identity())
                    else:
                        yield ("run", cur_run_idx, "".join(chunks))
                chunks = []
                cur_run_idx += 1
                if role_tracker is not None:
                    cur_seg_role_id = role_tracker.role_id
                    cur_seg_role_name = seen_roles.get(cur_seg_role_id) or role_tracker.role_name
                emitted_ts_for_last = ""
                _emit_line(line, need_ts=True)
                d_start = _line_opens_multiline_brace(line)
                if d_start > 0:
                    in_kept_block = True
                    kept_depth = d_start
                    kept_chars = len(line)
                continue

            # 2. 多行保留块体内：整块透传直至大括号归零或遇到新日志头（容错截断文件）
            if in_kept_block:
                if is_ts_line:
                    in_kept_block = False
                else:
                    _emit_line(line)
                    kept_depth += line.count("{") - line.count("}")
                    kept_chars += len(line)
                    if _line_closes_multiline_block(line, kept_depth, kept_chars):
                        in_kept_block = False
                    continue

            # 2b. [EDU_MODEL] 更新后的通用效果数据 多行压缩透传（原块单次 ~88KB，压缩为单行合成 token 零体积膨胀）
            if in_ce_compact:
                if is_ts_line:
                    in_ce_compact = False
                    ce_depth = 0
                    ce_buf.clear()
                else:
                    ce_buf.append(line)
                    ce_depth += line.count("{") - line.count("}")
                    if ce_depth <= 0:
                        pct = parse_common_effects_store_extra_pct("".join(ce_buf))
                        in_ce_compact = False
                        ce_depth = 0
                        ce_buf.clear()
                        _emit_compact_common_effect(pct)
                    continue

            # 3. 非育成/冗余 dispatch 多行块体内：整块跳过，杜绝 PVP/队评 new_rank 混入
            if in_other_dispatch:
                if is_ts_line:
                    in_other_dispatch = False
                else:
                    other_depth += line.count("{") - line.count("}")
                    other_chars += len(line)
                    if _line_closes_multiline_block(line, other_depth, other_chars):
                        in_other_dispatch = False
                    continue

            # 4. 前缀续玩标记探测（即便 need_prefix=False 也保持准确）
            if cur_run_idx == 0 and not prefix_has_cont:
                if (
                    "cs_restore_education" in line
                    or "education.cs_" in line
                    or "education.sc_education_result" in line
                    or "[EDU_MODEL]" in line
                ):
                    prefix_has_cont = True
                elif "new_rank" in line and "dispatch:" not in line and not _NON_EDU_NEW_RANK_CTX_RE.search(line):
                    prefix_has_cont = True

            # 5. dispatch: 协议头分流（保留 5 类育成回包，其余整块跳过）
            if "dispatch:" in line:
                dm = _RE_DISPATCH_PROTO_LINE.search(line)
                if dm:
                    proto = dm.group(1)
                    if proto in _STREAM_KEEP_DISPATCH_PROTOS:
                        _emit_line(line, need_ts=(proto == "education.sc_education_result"))
                        d = _line_opens_multiline_brace(line)
                        if d > 0:
                            in_kept_block = True
                            kept_depth = d
                            kept_chars = len(line)
                        recent_lines.clear()
                        continue
                    d = _line_opens_multiline_brace(line)
                    if d > 0:
                        in_other_dispatch = True
                        other_depth = d
                        other_chars = len(line)
                    elif proto == "education.sc_refresh_education" and "experience_round" in line:
                        # 单行 {experience_round = N} 供 _extract_note_superpower_stats 精确锚定 SwitchState 15 回合号
                        _emit_line(line)
                    recent_lines.clear()
                    continue

            # 6. [EDU_MODEL] 关键块与剧情加载
            if "[EDU_MODEL]" in line:
                if "[EDU_MODEL] 更新育成数据" in line or (
                    "[EDU_MODEL]_SwitchState" in line and _RE_SWITCH_STATE_15.search(line) is not None
                ):
                    _emit_line(line, need_ts=True)
                    d = _line_opens_multiline_brace(line)
                    if d > 0:
                        in_kept_block = True
                        kept_depth = d
                        kept_chars = len(line)
                    recent_lines.clear()
                    continue
                if "更新后的通用效果数据" in line:
                    opens_ce = line.count("{")
                    closes_ce = line.count("}")
                    if opens_ce > 0 and opens_ce <= closes_ce:
                        _emit_compact_common_effect(parse_common_effects_store_extra_pct(line))
                        recent_lines.clear()
                        continue
                    if opens_ce > closes_ce:
                        in_ce_compact = True
                        ce_depth = opens_ce - closes_ce
                        ce_buf = [line]
                        recent_lines.clear()
                        continue
                if "[EDU_MODEL]_LoadStory:" in line or "[EDU_MODEL]解锁育成货币" in line:
                    _emit_line(line)
                    recent_lines.clear()
                    continue

            # 7. request_call: 育成操作请求
            if "request_call:" in line and "education." in line:
                if any(mk in line for mk in _STREAM_KEEP_REQ_MARKERS):
                    _emit_line(line, need_ts=("cs_end_education" in line))
                    d = _line_opens_multiline_brace(line)
                    if d > 0:
                        in_kept_block = True
                        kept_depth = d
                        kept_chars = len(line)
                    recent_lines.clear()
                    continue

            # 8. 剧情分支选择锚点
            if "[SCENARIO]进入选择节点" in line:
                _emit_line(line)
                recent_lines.clear()
                continue

            # 8b. 雪原暴风雪结算兜底行
            if "[EDU_BLIZZARD]" in line:
                _emit_line(line)
                recent_lines.clear()
                continue

            # 9. 独立兜底 new_rank（兼容无 sc_education_result 包头的极简单测，并附带紧邻上下文供防误判正则校验）
            if "new_rank" in line:
                if "dispatch:" not in line or "education.sc_education_result" in line:
                    for ctx_ln in recent_lines:
                        _emit_line(ctx_ln)
                    recent_lines.clear()
                    _emit_line(line, need_ts=True)
                    follow_lines_rem = 2
                    continue

            # 10. 独立兜底 property_tbl（兼容极简片段）
            if "property_tbl" in line:
                _emit_line(line)
                d = _line_opens_multiline_brace(line)
                if d > 0:
                    in_kept_block = True
                    kept_depth = d
                    kept_chars = len(line)
                recent_lines.clear()
                continue

            if follow_lines_rem > 0:
                _emit_line(line[:256])
                follow_lines_rem -= 1
            else:
                recent_lines.append(line[:256])

    if not prefix_emitted:
        if with_role_identity:
            yield ("prefix", "".join(chunks) if need_prefix else "", prefix_has_cont, _current_seg_identity())
        else:
            yield ("prefix", "".join(chunks) if need_prefix else "", prefix_has_cont)
    elif cur_run_idx > 0:
        if with_role_identity:
            yield ("run", cur_run_idx, "".join(chunks), _current_seg_identity())
        else:
            yield ("run", cur_run_idx, "".join(chunks))
    if with_role_identity:
        if role_tracker is not None and role_tracker.role_id:
            if role_tracker.role_name or role_tracker.role_id not in seen_roles:
                seen_roles[role_tracker.role_id] = role_tracker.role_name
        yield ("roles_summary", dict(seen_roles))


def _list_logs_chronologically(log_dir: str) -> list[str]:
    """按修改时间升序（st_mtime_ns，同刻回退文件名）列出日志文件，避免跨年时 12_31 字典序排在 01_01 之后。"""
    if not log_dir or not os.path.isdir(log_dir):
        return []
    files = glob.glob(os.path.join(log_dir, "*.txt"))

    def _sort_key(p: str) -> tuple[int, str]:
        try:
            mt_ns = int(os.stat(p).st_mtime_ns)
        except OSError:
            mt_ns = -1
        return (mt_ns, os.path.basename(p))

    return sorted(files, key=_sort_key)


def extract_stitched_run_segments(log_dir: str = LOG_DIR) -> list[dict]:
    """
    按时间顺序流式扫描全部日志文件，以 cs_start_education 为新局起点，
    并将跨日志文件通过 cs_restore_education 续玩的半局自动拼接到上一局未结算的轨迹中。
    """
    logs = _list_logs_chronologically(log_dir)
    if not logs:
        return []
    stitched = []

    for lp in logs:
        bn = os.path.basename(lp)
        need_pre = bool(stitched and not stitched[-1]["has_settled"])
        try:
            events = iter_compact_runs_from_log_file(lp, need_prefix=need_pre)
            for ev in events:
                if ev[0] == "prefix":
                    _, prefix, has_cont = ev
                    if prefix and stitched and not stitched[-1]["has_settled"] and has_cont:
                        stitched[-1]["seg"] += "\n" + prefix
                        stitched[-1]["end_log"] = bn
                        if has_education_result(prefix) or has_education_result(stitched[-1]["seg"]):
                            stitched[-1]["has_settled"] = True
                else:
                    _, ridx, seg = ev
                    stitched.append({
                        "log": bn,
                        "end_log": bn,
                        "run_index": ridx,
                        "seg": seg,
                        "has_settled": has_education_result(seg),
                    })
        except OSError:
            continue

    return stitched


def extract_recent_stitched_run_segments(
    log_dir: str = LOG_DIR,
    need_runs: int = 1,
    *,
    require_train: bool = True,
) -> list[dict]:
    """
    倒序按需流式扫描最近日志文件，仅读取凑够 `need_runs` 局（含跨日志续玩自动拼接）所需的尾部 1~N 份日志，
    避免 `--replay-latest` 在数百 MB 历史日志目录中全量读入所有旧日志导致高内存与卡顿。
    返回按时间升序排列的已拼接对局列表（末尾即为最新局）。
    """
    logs = _list_logs_chronologically(log_dir)
    if not logs:
        return []
    target_n = max(1, int(need_runs))

    collected: list[dict] = []
    # 待向更早日志拼接的续玩后缀：tuple(suffix_text, end_log_name)
    pending_suffix: tuple[str, str] | None = None

    for lp in reversed(logs):
        base_name = os.path.basename(lp)
        prefix = ""
        prefix_has_cont = False
        file_runs: list[dict] = []
        try:
            for ev in iter_compact_runs_from_log_file(lp, need_prefix=True):
                if ev[0] == "prefix":
                    _, prefix, prefix_has_cont = ev
                else:
                    _, ridx, seg = ev
                    file_runs.append({
                        "log": base_name,
                        "end_log": base_name,
                        "run_index": ridx,
                        "seg": seg,
                        "has_settled": has_education_result(seg),
                    })
        except OSError:
            continue

        if not prefix and not file_runs:
            continue

        if pending_suffix is not None:
            suf_txt, suf_end_log = pending_suffix
            if file_runs:
                if not file_runs[-1]["has_settled"]:
                    file_runs[-1]["seg"] += "\n" + suf_txt
                    file_runs[-1]["end_log"] = suf_end_log
                    if has_education_result(suf_txt) or has_education_result(file_runs[-1]["seg"]):
                        file_runs[-1]["has_settled"] = True
                pending_suffix = None
            else:
                # 整份文件无新开局，把本文件作为更早的续玩中段合并后继续往回找起点
                if prefix_has_cont and prefix:
                    pending_suffix = (prefix + "\n" + suf_txt, suf_end_log)
                continue

        if file_runs:
            collected = file_runs + collected

        # 若本文件开头还有跨日续玩前缀，先挂起到 pending_suffix（仅在仍需更多局时继续往回读）
        if pending_suffix is None and prefix_has_cont and prefix:
            pending_suffix = (prefix, base_name)

        matched_cnt = (
            sum(1 for r in collected if "education.cs_train" in r["seg"])
            if require_train
            else len(collected)
        )
        if matched_cnt >= target_n:
            break

    if require_train:
        return [r for r in collected if "education.cs_train" in r["seg"]]
    return collected


def parse_state_and_turns_from_text(text: str, return_final_state: bool = False):
    state = make_initial_state()
    turns = []
    last_cmds = None
    bought_in_weekday = []

    for tok, _ in _iter_anchored_tokens(text, _RE_TURN_ANCHOR, allow_cr=True):
        if tok.startswith("dispatch:"):
            if _apply_blizzard_dispatch_token(state, tok):
                continue
            if turns and turns[-1].get("actual_bonus_pct") is None and 1 <= turns[-1]["chosen_idx"] <= 6:
                cm_res = _RE_CMD_IDX.search(tok)
                if cm_res and int(cm_res.group(1)) != turns[-1]["chosen_idx"]:
                    continue
                code_m = _RE_CODE_VAL.search(tok)
                bonus_m = _RE_TOTAL_BONUS.search(tok)
                multi_m = _RE_MULTI_VAL.search(tok)
                code_val = int(code_m.group(1)) if code_m else 0
                bonus_val = int(bonus_m.group(1)) if bonus_m else 100
                multi_val = int(multi_m.group(1)) if multi_m else None
                turns[-1]["train_failed"] = (code_val != 0)
                turns[-1]["actual_bonus_pct"] = 0 if code_val != 0 else bonus_val
                turns[-1]["actual_bingo_multi"] = None if code_val != 0 else multi_val
                turns[-1]["is_bingo"] = None if (code_val != 0 or multi_val is None) else (multi_val > 100)
            continue
        if tok.startswith("[EDU_MODEL]_LoadStory:"):
            sm = _RE_LOAD_STORY.search(tok)
            if sm:
                apply_load_story_event(state, sm.group(1), sm.group(2).strip())
            continue
        if tok.startswith("request_call:"):
            if "cs_buy_edu_item" in tok:
                bm = _RE_STORE_ITEM_ID.search(tok)
                if bm:
                    iid = int(bm.group(1))
                    _apply_facility_book_purchase(state, iid)
                    if state.get("round_type", 1) == 1:
                        inm = _get_store_item_name(iid)
                        bought_in_weekday.append(f"{inm}({iid})")
                continue
            chosen_idx = None
            if "cs_decide" in tok and "decide_type = 2" in tok:
                chosen_idx = 0
            else:
                cm = _RE_CMD_IDX.search(tok)
                if cm:
                    chosen_idx = int(cm.group(1))
            if chosen_idx is not None and last_cmds:
                snap = clone_state_snapshot(state)
                snap["round"] = len(turns) + 1
                turns.append({
                    "turn_no": len(turns) + 1,
                    "state": snap,
                    "cmds": last_cmds,
                    "chosen_idx": chosen_idx,
                    "is_weekend_train": bool(snap.get("round_type") == 2 or snap.get("weekend_train")),
                    "bought_items": list(bought_in_weekday),
                })
                if 1 <= chosen_idx <= 6:
                    state["train_counts"][chosen_idx] = state["train_counts"].get(chosen_idx, 0) + 1
                state["round"] = len(turns) + 1
                last_cmds = None
                bought_in_weekday = []
        else:
            update_state_from_token(state, tok)
            if state.get("round_type") == 2:
                bought_in_weekday = []
            if "train_cmds" in tok and "train_cmds = {}" not in tok:
                cmds = parse_train_cmd_block(tok)
                if len(cmds) == 6:
                    last_cmds = cmds
            elif "train_cmds = {}" in tok:
                last_cmds = None

    if return_final_state:
        return turns, clone_state_snapshot(state)
    return turns


def print_weekend_advice(state: dict, wk: dict, title_prefix: str = "🌴 【周末出行 & 商店参谋】"):
    print("\n" + "=" * 80)
    print(f"{title_prefix} [{wk['day_tag']}] ⚡精力: {wk['ps']}/130 | 💰金币: {wk['gold']} 金")
    print("-" * 80)
    if wk.get("lookahead_line"):
        print(f"  {wk['lookahead_line']}")
    print(f"  {wk['headline']}")
    for step_line in wk["plan_steps"]:
        print(f"    • {step_line}")
    print("-" * 80)
    print(f"  {wk['shop_one_line']}")
    if wk.get("has_weekend_train") and wk.get("scored_sat_trains"):
        tr_strs = " | ".join(
            f"{'👑' if i == 0 else ''}{t['name']}(双日EV:{t.get('net_route_ev', t.get('route_ev', t['score'])):.0f}·{t['reasons']})"
            for i, t in enumerate(wk["scored_sat_trains"][:3])
        )
        print(f"  🏋️ 周六加训(耗体-80%): {tr_strs}")
    if wk.get("note_egg_alert"):
        print(f"  {wk['note_egg_alert']['text']}")
    waka_r = wk.get("waka_refresh_advice")
    if isinstance(waka_r, dict) and waka_r.get("available") and (waka_r.get("recommend") or wk.get("gasha_pool_stale")):
        print(f"  {waka_r.get('reason') or waka_r.get('short_text', '')}")
    if wk.get("is_gasha_continue") and wk.get("gasha_pool_stale"):
        t_guides = wk.get("continue_tier_guides") or []
        if t_guides:
            t_str = " | ".join(
                f"{tg['label']}({tg['price']}金·{'净' + format(tg['net_ev'], '+.0f') if tg['can_buy'] else '金币不足'})"
                for tg in t_guides
            )
            print(f"  🎰 连抽色阶净EV参考: {t_str}")
    elif wk["scored_gashapon"]:
        g_strs = " | ".join(
            f"{'👑' if i == 0 else ''}{g['short']}" for i, g in enumerate(wk["scored_gashapon"])
        )
        print(f"  🎰 今日扭蛋: {g_strs}")
    if wk.get("scored_minigame"):
        mg_strs = " | ".join(
            f"{'👑' if i == 0 else ''}{m['short']}" for i, m in enumerate(wk["scored_minigame"])
        )
        print(f"  🎮 今日街机: {mg_strs}")
    if wk.get("mate_line"):
        print(f"  {wk['mate_line']}")
    print("=" * 80)


def _is_weekday_outing_capture_ready(state: dict) -> bool:
    """
    判定当前平日状态是否处于野上(1037)额外出行窗口（周五 R5/12/19/26/33/40 或 2★ 周二）：
    - 严格要求 round_type == 1、state['weekday_outing'] == True（已由状态机用 is_normal_gasha_cfg_id 排除老虎机 20xxx 特殊扭蛋），
      且具备常规扭蛋池，严防把常规平日训练或老虎机特殊扭蛋误录为外出回合。
    """
    if int(state.get("round_type", 1) or 1) != 1:
        return False
    if not bool(state.get("weekday_outing", False)):
        return False
    exp_r = int(state.get("exp_round", 0) or 0)
    if exp_r > 0 and (exp_r % 7) not in (2, 5):
        return False
    return bool(state.get("gashapon_list"))


def parse_weekend_turns_from_text(text: str):
    state = make_initial_state()
    weekend_turns = []
    pending_weekend_snapshot = None
    pre_shop_snapshot = None
    bought_in_turn = []

    for tok, end_pos in _iter_anchored_tokens(text, _RE_WK_ANCHOR, allow_cr=False):
        if tok.startswith("dispatch:"):
            _apply_blizzard_dispatch_token(state, tok)
            continue
        if tok.startswith("[EDU_MODEL]_LoadStory:"):
            sm = _RE_LOAD_STORY.search(tok)
            if sm:
                apply_load_story_event(state, sm.group(1), sm.group(2).strip())
            continue
        if tok.startswith("request_call:"):
            if "cs_train" in tok:
                cm = _RE_CMD_IDX.search(tok)
                c_idx = int(cm.group(1)) if cm else None
                if c_idx and 1 <= c_idx <= 6:
                    state["train_counts"][c_idx] = state["train_counts"].get(c_idx, 0) + 1
                if state.get("round_type") == 2 and pending_weekend_snapshot and c_idx:
                    weekend_turns.append({
                        "wk_no": len(weekend_turns) + 1,
                        "state": pending_weekend_snapshot,
                        "pre_shop_state": pre_shop_snapshot or pending_weekend_snapshot,
                        "chosen_act": (0, c_idx),
                        "chosen_gasha_idx": None,
                        "bought_items": list(bought_in_turn),
                    })
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                elif state.get("round_type") == 1:
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                state["round"] = state.get("round", 1) + 1
                bought_in_turn = []
            elif "cs_decide" in tok and "decide_type = 2" in tok:
                if state.get("round_type") == 1:
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                state["round"] = state.get("round", 1) + 1
                bought_in_turn = []
            elif "cs_buy_edu_item" in tok:
                bm = _RE_STORE_ITEM_ID.search(tok)
                if bm:
                    iid = int(bm.group(1))
                    _apply_facility_book_purchase(state, iid)
                    if state.get("round_type") == 2 or (
                        state.get("round_type") == 1 and pending_weekend_snapshot is not None
                    ):
                        inm = _get_store_item_name(iid)
                        bought_in_turn.append(f"{inm}({iid})")
            elif "cs_select_edu_activity" in tok and pending_weekend_snapshot:
                am = _RE_ACTIVITY_IDS.search(tok)
                if am:
                    b_id, s_id = int(am.group(1)), int(am.group(2))
                    # 检查是否只是点进扭蛋(6/12)或街机(3/11)看一眼就退出（含关窗未买再转选其它建筑）
                    after_s = text[end_pos:end_pos + 180000]
                    nxt_c = _RE_NEXT_ACT_OR_EXIT.search(after_s)
                    if nxt_c and "cs_exit_state" in nxt_c.group(0):
                        continue
                    chosen_gasha_idx = None
                    if b_id in (6, 12):
                        bound_end = nxt_c.start() if nxt_c else len(after_s)
                        gbm = _RE_SELECT_TEAM_BLDG_IDX.search(after_s[:bound_end])
                        if gbm:
                            chosen_gasha_idx = int(gbm.group(1))
                        elif nxt_c is not None:
                            # 进了扭蛋机未发任何 cs_select_team_building 就发了下一次建筑/训练请求 -> 纯进门看池退出
                            continue
                    weekend_turns.append({
                        "wk_no": len(weekend_turns) + 1,
                        "state": pending_weekend_snapshot,
                        "pre_shop_state": pre_shop_snapshot or pending_weekend_snapshot,
                        "chosen_act": (b_id, s_id),
                        "chosen_gasha_idx": chosen_gasha_idx,
                        "bought_items": list(bought_in_turn),
                    })
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                    bought_in_turn = []
        else:
            update_state_from_token(state, tok)
            has_tb_list_tok = bool(re.search(r"\bteam_building_list\s*=", tok))
            if state.get("round_type") == 1:
                if _is_weekday_outing_capture_ready(state):
                    if has_tb_list_tok and pre_shop_snapshot is None:
                        pre_snap = clone_state_snapshot(state)
                        pre_snap["round_type"] = 1
                        pre_snap["weekend_day"] = 0
                        pre_snap["weekday_outing"] = True
                        pre_shop_snapshot = pre_snap
                    if has_tb_list_tok or pending_weekend_snapshot is not None:
                        snap = clone_state_snapshot(state)
                        snap["round_type"] = 1
                        snap["weekend_day"] = 0
                        snap["weekday_outing"] = True
                        pending_weekend_snapshot = snap
                else:
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                    bought_in_turn = []
            elif state.get("round_type") == 2:
                # v0.10.0 修复买药后采样失真：
                # 首次收到 team_building_list 记录买前 pre_shop_snapshot；
                # 后续（包括买药/赌狗药结算后）持续刷新 pending_weekend_snapshot，确保 chosen_act 对照执行动作前真实状态！
                if has_tb_list_tok and pre_shop_snapshot is None:
                    pre_snap = clone_state_snapshot(state)
                    pre_snap["round_type"] = 2
                    pre_snap["weekend_day"] = state.get("weekend_day", 1) or 1
                    pre_shop_snapshot = pre_snap
                if has_tb_list_tok or pending_weekend_snapshot is not None:
                    snap = clone_state_snapshot(state)
                    snap["round_type"] = 2
                    snap["weekend_day"] = state.get("weekend_day", 1) or 1
                    pending_weekend_snapshot = snap
    return weekend_turns


def parse_story_turns_from_text(text: str):
    """提取一局中触发的带选项节点 ([SCENARIO]进入选择节点 + cs_event_branch) 及其当时状态快照。"""
    state = make_initial_state()
    story_turns = []
    pending_story_snap = None

    for tok, _ in _iter_anchored_tokens(text, _RE_STORY_ANCHOR, allow_cr=False):
        if tok.startswith("dispatch:"):
            _apply_blizzard_dispatch_token(state, tok)
            continue
        if tok.startswith("[EDU_MODEL]_LoadStory:"):
            sm = _RE_LOAD_STORY.search(tok)
            if sm:
                apply_load_story_event(state, sm.group(1), sm.group(2).strip())
            pending_story_snap = None
            continue
        if tok == "[SCENARIO]进入选择节点":
            pending_story_snap = clone_state_snapshot(state)
            continue
        if tok.startswith("request_call:"):
            if "cs_train" in tok:
                cm = _RE_CMD_IDX.search(tok)
                if cm:
                    c_idx = int(cm.group(1))
                    if 1 <= c_idx <= 6:
                        state["train_counts"][c_idx] = state["train_counts"].get(c_idx, 0) + 1
                state["round"] = state.get("round", 1) + 1
            elif "cs_decide" in tok and "decide_type = 2" in tok:
                state["round"] = state.get("round", 1) + 1
            elif "cs_buy_edu_item" in tok:
                bm = _RE_STORE_ITEM_ID.search(tok)
                if bm:
                    _apply_facility_book_purchase(state, int(bm.group(1)))
            elif "cs_event_branch" in tok:
                bm = _RE_BRANCH_IDX.search(tok)
                if bm and state.get("cur_story"):
                    snap = pending_story_snap or clone_state_snapshot(state)
                    story_turns.append({
                        "ev_id": str(state["cur_story"][0]),
                        "ev_name": state["cur_story"][1],
                        "chosen_branch": str(bm.group(1)),
                        "state": snap,
                    })
                    pending_story_snap = None
        else:
            update_state_from_token(state, tok)
    return story_turns


def parse_run_all_from_text(text: str) -> tuple[list, dict, list, list]:
    """
    单趟扫描同时提取 (turns, final_state, weekend_turns, story_turns)，
    避免 analyzer.py / replay_last_run 对同一局 10~15 MB 文本重复扫描 3 遍与重复更新状态机 3 遍。
    输出与分别调用 parse_state_and_turns_from_text / parse_weekend_turns_from_text / parse_story_turns_from_text
    保持 100% 字节级一致。
    """
    state = make_initial_state()
    turns = []
    weekend_turns = []
    story_turns = []

    last_cmds = None
    bought_in_weekday = []
    pending_weekend_snapshot = None
    pre_shop_snapshot = None
    bought_in_wk = []
    pending_story_snap = None
    # 独立追踪 turns 与 wk/story 在极罕见无 last_cmds 时的 round 与 train_counts 差异
    wk_round = 1
    wk_train_counts = dict(state["train_counts"])
    turn_round = 1
    turn_train_counts = dict(state["train_counts"])

    for tok, end_pos in _iter_anchored_tokens(text, _RE_ALL_ANCHOR, allow_cr=True):

        if tok.startswith("dispatch:"):
            if _apply_blizzard_dispatch_token(state, tok):
                continue
            if turns and turns[-1].get("actual_bonus_pct") is None and 1 <= turns[-1]["chosen_idx"] <= 6:
                cm_res = _RE_CMD_IDX.search(tok)
                if cm_res and int(cm_res.group(1)) != turns[-1]["chosen_idx"]:
                    continue
                code_m = _RE_CODE_VAL.search(tok)
                bonus_m = _RE_TOTAL_BONUS.search(tok)
                multi_m = _RE_MULTI_VAL.search(tok)
                code_val = int(code_m.group(1)) if code_m else 0
                bonus_val = int(bonus_m.group(1)) if bonus_m else 100
                multi_val = int(multi_m.group(1)) if multi_m else None
                turns[-1]["train_failed"] = (code_val != 0)
                turns[-1]["actual_bonus_pct"] = 0 if code_val != 0 else bonus_val
                turns[-1]["actual_bingo_multi"] = None if code_val != 0 else multi_val
                turns[-1]["is_bingo"] = None if (code_val != 0 or multi_val is None) else (multi_val > 100)
            continue

        if tok.startswith("[EDU_MODEL]_LoadStory:"):
            sm = _RE_LOAD_STORY.search(tok)
            if sm:
                apply_load_story_event(state, sm.group(1), sm.group(2).strip())
            pending_story_snap = None
            continue

        if tok == "[SCENARIO]进入选择节点":
            state["round"] = wk_round
            state["train_counts"] = dict(wk_train_counts)
            pending_story_snap = clone_state_snapshot(state)
            continue

        if tok.startswith("request_call:"):
            if "cs_buy_edu_item" in tok:
                bm = _RE_STORE_ITEM_ID.search(tok)
                if bm:
                    iid = int(bm.group(1))
                    state["train_counts"] = turn_train_counts
                    _apply_facility_book_purchase(state, iid)
                    state["train_counts"] = wk_train_counts
                    _apply_facility_book_purchase(state, iid)
                    inm = _get_store_item_name(iid)
                    if state.get("round_type", 1) == 1:
                        bought_in_weekday.append(f"{inm}({iid})")
                        if pending_weekend_snapshot is not None:
                            bought_in_wk.append(f"{inm}({iid})")
                    elif state.get("round_type") == 2:
                        bought_in_wk.append(f"{inm}({iid})")
                continue

            if "cs_event_branch" in tok:
                bm = _RE_BRANCH_IDX.search(tok)
                if bm and state.get("cur_story"):
                    if pending_story_snap is not None:
                        snap = pending_story_snap
                    else:
                        state["round"] = wk_round
                        state["train_counts"] = dict(wk_train_counts)
                        snap = clone_state_snapshot(state)
                    story_turns.append({
                        "ev_id": str(state["cur_story"][0]),
                        "ev_name": state["cur_story"][1],
                        "chosen_branch": str(bm.group(1)),
                        "state": snap,
                    })
                    pending_story_snap = None
                continue

            if "cs_select_edu_activity" in tok:
                if pending_weekend_snapshot:
                    am = _RE_ACTIVITY_IDS.search(tok)
                    if am:
                        b_id, s_id = int(am.group(1)), int(am.group(2))
                        after_s = text[end_pos:end_pos + 180000]
                        nxt_c = _RE_NEXT_ACT_OR_EXIT.search(after_s)
                        if nxt_c and "cs_exit_state" in nxt_c.group(0):
                            continue
                        chosen_gasha_idx = None
                        if b_id in (6, 12):
                            bound_end = nxt_c.start() if nxt_c else len(after_s)
                            gbm = _RE_SELECT_TEAM_BLDG_IDX.search(after_s[:bound_end])
                            if gbm:
                                chosen_gasha_idx = int(gbm.group(1))
                            elif nxt_c is not None:
                                continue
                        weekend_turns.append({
                            "wk_no": len(weekend_turns) + 1,
                            "state": pending_weekend_snapshot,
                            "pre_shop_state": pre_shop_snapshot or pending_weekend_snapshot,
                            "chosen_act": (b_id, s_id),
                            "chosen_gasha_idx": chosen_gasha_idx,
                            "bought_items": list(bought_in_wk),
                        })
                        pending_weekend_snapshot = None
                        pre_shop_snapshot = None
                        bought_in_wk = []
                continue

            if "cs_exit_state" in tok:
                continue

            # cs_train / cs_decide
            is_train = "cs_train" in tok
            is_rest = ("cs_decide" in tok and "decide_type = 2" in tok)
            chosen_idx = 0 if is_rest else None
            c_idx = None
            if not is_rest:
                cm = _RE_CMD_IDX.search(tok)
                if cm:
                    c_idx = int(cm.group(1))
                    chosen_idx = c_idx

            # 1) turns 轨迹
            if chosen_idx is not None and last_cmds:
                state["round"] = turn_round
                state["train_counts"] = dict(turn_train_counts)
                snap = clone_state_snapshot(state)
                snap["round"] = len(turns) + 1
                turns.append({
                    "turn_no": len(turns) + 1,
                    "state": snap,
                    "cmds": last_cmds,
                    "chosen_idx": chosen_idx,
                    "is_weekend_train": bool(snap.get("round_type") == 2 or snap.get("weekend_train")),
                    "bought_items": list(bought_in_weekday),
                })
                if 1 <= chosen_idx <= 6:
                    turn_train_counts[chosen_idx] = turn_train_counts.get(chosen_idx, 0) + 1
                turn_round = len(turns) + 1
                last_cmds = None
                bought_in_weekday = []

            # 2) weekend & story 共享的 wk_round / wk_train_counts 推进
            if is_train:
                if c_idx and 1 <= c_idx <= 6:
                    wk_train_counts[c_idx] = wk_train_counts.get(c_idx, 0) + 1
                if state.get("round_type") == 2 and pending_weekend_snapshot and c_idx:
                    weekend_turns.append({
                        "wk_no": len(weekend_turns) + 1,
                        "state": pending_weekend_snapshot,
                        "pre_shop_state": pre_shop_snapshot or pending_weekend_snapshot,
                        "chosen_act": (0, c_idx),
                        "chosen_gasha_idx": None,
                        "bought_items": list(bought_in_wk),
                    })
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                elif state.get("round_type") == 1:
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                wk_round += 1
                bought_in_wk = []
            elif is_rest:
                if state.get("round_type") == 1:
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                wk_round += 1
                bought_in_wk = []
        else:
            # [EDU_MODEL] 更新育成数据
            state["round"] = wk_round
            state["train_counts"] = wk_train_counts
            had_tc = "train_counts" in tok
            if had_tc:
                prev_turn_tc = dict(turn_train_counts)
                prev_fl = dict(state.get("focus_levels", {}))
            update_state_from_token(state, tok)
            if had_tc:
                # 若 tok 含 train_counts，同步按原规则更新 turn_train_counts
                has_fl = ("focus_levels" in tok) or any(lv > 1 for lv in prev_fl.values()) or any(
                    lv > 1 for lv in state.get("focus_levels", {}).values()
                )
                for k_tc, v_tc in wk_train_counts.items():
                    if has_fl:
                        turn_train_counts[k_tc] = v_tc
                    else:
                        turn_train_counts[k_tc] = max(prev_turn_tc.get(k_tc, 0), v_tc)

            has_tb_list_tok = bool(re.search(r"\bteam_building_list\s*=", tok))
            if state.get("round_type") == 2:
                bought_in_weekday = []
                if has_tb_list_tok and pre_shop_snapshot is None:
                    pre_snap = clone_state_snapshot(state)
                    pre_snap["round_type"] = 2
                    pre_snap["weekend_day"] = state.get("weekend_day", 1) or 1
                    pre_shop_snapshot = pre_snap
                if has_tb_list_tok or pending_weekend_snapshot is not None:
                    snap = clone_state_snapshot(state)
                    snap["round_type"] = 2
                    snap["weekend_day"] = state.get("weekend_day", 1) or 1
                    pending_weekend_snapshot = snap
            elif state.get("round_type") == 1:
                if _is_weekday_outing_capture_ready(state):
                    if has_tb_list_tok and pre_shop_snapshot is None:
                        pre_snap = clone_state_snapshot(state)
                        pre_snap["round_type"] = 1
                        pre_snap["weekend_day"] = 0
                        pre_snap["weekday_outing"] = True
                        pre_shop_snapshot = pre_snap
                    if has_tb_list_tok or pending_weekend_snapshot is not None:
                        snap = clone_state_snapshot(state)
                        snap["round_type"] = 1
                        snap["weekend_day"] = 0
                        snap["weekday_outing"] = True
                        pending_weekend_snapshot = snap
                else:
                    pending_weekend_snapshot = None
                    pre_shop_snapshot = None
                    bought_in_wk = []

            if "train_cmds" in tok and "train_cmds = {}" not in tok:
                cmds = parse_train_cmd_block(tok)
                if len(cmds) == 6:
                    last_cmds = cmds
            elif "train_cmds = {}" in tok:
                last_cmds = None

    state["round"] = turn_round
    state["train_counts"] = dict(turn_train_counts)
    return turns, clone_state_snapshot(state), weekend_turns, story_turns


def replay_last_run(strategy_name="training_flow", run_offset: int = 1):
    strategy = load_strategy(strategy_name)
    event_db = load_event_db()
    need_n = max(1, int(run_offset))
    stitched = extract_recent_stitched_run_segments(LOG_DIR, need_runs=need_n, require_train=True)
    if not stitched:
        print("未找到包含训练记录的育成对局。")
        return

    idx = max(0, len(stitched) - need_n)
    target = stitched[idx]
    seg = target["seg"]
    log_label = (
        f"{target['log']} ➔ {target['end_log']}"
        if target["end_log"] != target["log"]
        else f"{target['log']}#{target['run_index']}"
    )

    turns, final_st, wk_turns, story_turns = parse_run_all_from_text(seg)

    res_ranks = extract_education_result_ranks(seg)
    final_rank = res_ranks[-1] if res_ranks else final_st.get("rank", 0)
    lineup_str = format_lineup_summary(final_st) or "未知阵容"
    ch_id = int(final_st.get("chapter_cfg_id", 5) or 5)
    is_blizz = is_blizzard_chapter(ch_id)
    mode_label = "雪原普通(ch7)" if ch_id == 7 else ("雪原大师(ch6)" if ch_id == 6 else f"东部(ch{ch_id})")
    _, w3_final = get_whistle_step(final_st)

    # 1. 结算体检与水桶底盘诊断
    f_props = final_st.get("props", {})
    f_max = final_st.get("prop_max", {})
    stat_sum = sum(f_props.values())
    capped_list = []
    short_list = []
    stat_cells = []
    for k in range(101, 107):
        v = f_props.get(k, 0)
        mv = f_max.get(k, 1600)
        pct = v / max(1, mv) * 100
        nm = STAT_NAMES[k]
        flag = ""
        if v >= mv:
            flag = "⚠️满顶"
            capped_list.append(f"{nm}({v}/{mv})")
        elif pct >= 94:
            flag = "🔥准满"
        elif v < 1150:
            flag = "📉短板"
            short_list.append(f"{nm}({v}/{mv})")
        stat_cells.append(f"{nm}:{v}/{mv}({pct:.0f}%{flag})")

    fac_strs = []
    click_dist = {k: 0 for k in range(0, 7)}
    for t in turns:
        click_dist[t["chosen_idx"]] = click_dist.get(t["chosen_idx"], 0) + 1
    for k in range(1, 7):
        lv = final_st.get("focus_levels", {}).get(k, 1)
        fac_strs.append(f"{k}号({STAT_NAMES[100+k]}):Lv{lv}[点{click_dist.get(k, 0)}次]")

    print("=" * 88)
    print(
        f"🏀 星奈 v0.7.0 单局深度体检报告 | 对局: {log_label} (倒数第{run_offset}局) | 策略: {strategy['name']}"
    )
    print("=" * 88)
    print(
        f"📌 【一、结算总览】剧本: {mode_label} | 最终评分: {final_rank} 分 | 六维总和: {stat_sum} | 5人阵容: {lineup_str}"
    )
    sat_train_cnt = sum(1 for t in turns if t.get("is_weekend_train"))
    weekday_train_cnt = len(turns) - sat_train_cnt
    train_summary_str = (
        f"训练总计: {len(turns)} 训 (平时 {weekday_train_cnt} + ⚡周六加训 {sat_train_cnt}, 休息 {click_dist.get(0, 0)} 次)"
        if sat_train_cnt > 0
        else f"平时训练: {len(turns)} 训 (休息 {click_dist.get(0, 0)} 次)"
    )
    if is_blizz:
        m_lvs = final_st.get("building_levels_by_mat") or {}
        lamp_s = (
            f"薪火之灯({final_st.get('lamp_awake_level', 0)}★{final_st.get('lamp_break_level', 0)}破·熟度{final_st.get('lamp_trammel', 0)})"
            if final_st.get("has_lamp")
            else "未带薪火之灯"
        )
        print(
            f"   • 终局温度: {final_st.get('temperature')}°C | 建筑: 球场Lv{m_lvs.get(23, 0)}/餐车Lv{m_lvs.get(22, 0)}/营舍Lv{m_lvs.get(21, 0)} "
            f"(汇总Lv{final_st.get('building_total_level', 0)}) | {lamp_s} | {train_summary_str}"
        )
    else:
        print(
            f"   • 经理爆发: {final_st['mgr_explosive']} 次 | 哨子状态: {w3_final} | {train_summary_str}"
        )
    print(f"   • 期末六维: {' | '.join(stat_cells[:3])}")
    print(f"              {' | '.join(stat_cells[3:])}")
    print(f"   • 设施等级: {' | '.join(fac_strs)}")
    if capped_list or short_list:
        diag_parts = []
        if capped_list:
            diag_parts.append(f"⚠️ 触顶溢出项: {'、'.join(capped_list)}（后期继续点主训收益被硬截断归零）")
        if short_list:
            diag_parts.append(f"📉 未满短板项: {'、'.join(short_list)}（分流 2~3 训补短板可显著抬升结算 Rank）")
        for dp in diag_parts:
            print(f"   👉 {dp}")

    # 2. 平时 28 训决策对比 & 商店联动抓虫
    match_count = 0
    top2_count = 0
    total_ev_loss = 0.0
    suboptimal_turns = []

    for t in turns:
        scored = score_training_turn(t["state"], t["cmds"], strategy)
        best = scored[0]
        chosen = next((x for x in scored if x["idx"] == t["chosen_idx"]), None)
        if best["idx"] == t["chosen_idx"]:
            match_count += 1
        if t["chosen_idx"] in (scored[0]["idx"], scored[1]["idx"]):
            top2_count += 1
        diff = (best["score"] - chosen["score"]) if chosen else 0.0
        if diff > 0:
            total_ev_loss += diff
        if chosen and diff >= 12.0:
            shop_tip = format_weekday_shop_tip(
                t["state"], best_ev=best["score"], strategy=strategy, scored_cmds=scored
            )
            suboptimal_turns.append((t, best, chosen, diff, shop_tip))

    suboptimal_turns.sort(key=lambda x: x[3], reverse=True)
    avg_loss = total_ev_loss / max(1, len(turns))
    print("\n" + "-" * 88)
    print(
        f"🏋️ 【二、平时训练决策复盘】首选一致率: {match_count}/{len(turns)} ({match_count / max(1, len(turns)) * 100:.1f}%) "
        f"| 前二命中率: {top2_count}/{len(turns)} ({top2_count / max(1, len(turns)) * 100:.1f}%) "
        f"| 平均每训EV偏离: -{avg_loss:.1f} EV"
    )
    print("-" * 88)
    if suboptimal_turns:
        print(f"💡 抓出 {len(suboptimal_turns)} 个高分差分歧回合（按亏损 EV 从大到小展示 Top 5）：")
        for t, best, chosen, diff, shop_tip in suboptimal_turns[:5]:
            st = t["state"]
            props_str = " ".join(f"{STAT_NAMES[k]}:{v}" for k, v in sorted(st["props"].items()))
            if is_blizz:
                t_val = st.get("temperature")
                temp_tag = f"🌡{t_val}°C" if t_val is not None else "🌡-"
                wb_tag = " · 🏮雪灯祭" if st.get("witch_burst") else ""
                status_seg = f"{temp_tag}{wb_tag}"
            else:
                _, w3_str = get_whistle_step(st)
                status_seg = f"经理:{st['mgr_energy']}/3 爆{st['mgr_explosive']} ({w3_str})"
            bought_str = f" | 已买:{'、'.join(t['bought_items'])}" if t.get("bought_items") else ""
            sat_badge = " · ⚡周六加训" if t.get("is_weekend_train") else ""
            print(
                f"  • [第 {t['turn_no']:02d} 训{sat_badge} | ⚡{st['ps']} 💰{st['gold']} | {status_seg}{bought_str}] ({props_str})"
            )
            print(f"    ❌ 实操选了 [{chosen['name']}] (EV {chosen['score']:.1f}): {chosen['reasons']}")
            print(f"    👑 星奈首选 [{best['name']}] (EV {best['score']:.1f}, 差 -{diff:.1f} EV): {best['reasons']}")
            if shop_tip and ("🛒必买" in shop_tip or "🎁" in shop_tip or "⚡低体" in shop_tip or "🔥商店" in shop_tip):
                print(f"    🛒 当回合商店联动: {shop_tip}")
    else:
        print("  🎉 太强了！全周期平时训练零重大失误（所有回合与星奈首选 EV 差均 < 12）！")

    # 3. 周末 13 动路线 & 扭蛋/街机/商店复盘
    if wk_turns:
        act_names = {
            **{(0, k): f"🏋️周六加训·{TRAIN_NAMES[k]}" for k in range(1, 7)},
            (6, 17): "🎰6号·抽扭蛋",
            (3, 6): "🎮3号·玩街机",
            (8, 19): "💼8号·散步/轻打工(0体)",
            (8, 20): "🔨8号·重度打工(-25体)",
            (1, 14): "🧺1号·外出野餐(+70体)",
            (1, 13): "🚣1号·公园划船(+30体)",
            (1, 1): "🚣1号·公园划船(+30体)",
            **{
                k: f"{v['name']}"
                for k, v in BLIZZARD_WEEKEND_OPTIONS.items()
            },
        }
        wk_match_cnt = 0
        gasha_total_cnt = 0
        gasha_top1_cnt = 0
        wk_divergences = []
        wk_highlights = []

        for wt in wk_turns:
            wk_adv = evaluate_weekend_and_shop(wt["state"], strategy)
            c_act = wt["chosen_act"]
            best_act_raw = (wk_adv.get("blizzard_best_act") or wk_adv.get("best_act")) if is_blizz else wk_adv.get("best_act")
            best_act = tuple(best_act_raw) if best_act_raw else None
            best_ev = wk_adv.get("best_ev", 0.0)
            act_map = wk_adv.get("act_ev_map", {})
            chosen_route_info = act_map.get(c_act)
            chosen_ev = chosen_route_info["total_ev"] if chosen_route_info else (best_ev - 25.0)
            ev_gap = max(0.0, best_ev - chosen_ev)

            # 检查若进了扭蛋(6/12号)，三选一机台是否选了当日最高 EV 那台
            gasha_machine_note = ""
            gasha_machine_loss = 0.0
            if c_act in ((6, 17), (12, 17)) and wk_adv.get("scored_gashapon"):
                gasha_total_cnt += 1
                sg = wk_adv["scored_gashapon"]
                top_g = sg[0]
                c_g_idx = wt.get("chosen_gasha_idx")
                if c_g_idx is not None:
                    picked_g = next((x for x in sg if x["idx"] == c_g_idx), None)
                    if picked_g:
                        if picked_g["cfg_id"] == top_g["cfg_id"] or abs(picked_g["ev"] - top_g["ev"]) <= 3.0:
                            gasha_top1_cnt += 1
                            gasha_machine_note = f"🎯选机命中👑[{picked_g['short']}]"
                        else:
                            gasha_machine_loss = round(top_g["ev"] - picked_g["ev"], 1)
                            gasha_machine_note = (
                                f"🎰扭蛋选了[{picked_g['short']}]（最高EV参考：[{top_g['short']}], 差 {gasha_machine_loss:.0f}EV）"
                            )

            is_route_match = (c_act == best_act) or (ev_gap <= 6.0)
            if is_route_match:
                wk_match_cnt += 1

            total_wk_loss = round(ev_gap + gasha_machine_loss, 1)
            item_record = (wt, wk_adv, c_act, total_wk_loss, gasha_machine_note)
            if total_wk_loss >= 10.0:
                wk_divergences.append(item_record)
            else:
                wk_highlights.append(item_record)

        wk_divergences.sort(key=lambda x: x[3], reverse=True)
        print("\n" + "-" * 88)
        gasha_acc_str = (
            f" | 🎰扭蛋选机命中: {gasha_top1_cnt}/{gasha_total_cnt}"
            if gasha_total_cnt > 0
            else ""
        )
        print(
            f"🌴 【三、周末出行 & 商店/扭蛋复盘】周末路线一致率: {wk_match_cnt}/{len(wk_turns)} ({wk_match_cnt / max(1, len(wk_turns)) * 100:.1f}%)"
            f"{gasha_acc_str}"
        )
        print("-" * 88)
        if wk_divergences:
            print(f"💡 发现 {len(wk_divergences)} 个可优化的周末决策节点（展示亏损最大的前 4 动）：")
            for wt, wk_adv, c_act, loss_v, gm_note in wk_divergences[:4]:
                act_str = act_names.get(c_act, f"建筑{c_act}")
                buy_str = "、".join(wt["bought_items"]) if wt["bought_items"] else "未买道具"
                gm_sfx = f" | {gm_note}" if gm_note else ""
                print(
                    f"  • [{wk_adv['day_tag']} (第{wt['wk_no']:02d}动) | ⚡{wk_adv['ps']}/130 💰{wk_adv['gold']}金 | 亏损: -{loss_v:.0f} EV]"
                )
                print(f"    ❌ 实操: {act_str} (🛒商店:{buy_str}){gm_sfx}")
                print(f"    {wk_adv['headline']}")
                if wk_adv.get("lookahead_line"):
                    print(f"    📅 前瞻依据: {wk_adv['lookahead_line']}")
                print(f"    {wk_adv['shop_one_line']}")
        else:
            print("  🎉 本局周末路线与扭蛋选机全部合拍！展示 2 个高光周末决策：")
            for wt, wk_adv, c_act, _, gm_note in wk_highlights[:2]:
                act_str = act_names.get(c_act, f"建筑{c_act}")
                buy_str = "、".join(wt["bought_items"]) if wt["bought_items"] else "未买道具"
                print(f"  • [{wk_adv['day_tag']} | 实操: {act_str} | 商店: {buy_str}] 👉 {wk_adv['headline']}")

    # 4. 关键三选一/剧情事件复盘（集训、许愿、哨子70/100熟练度、球星卡分支）
    eval_events = []
    ev_match_cnt = 0
    ev_suboptimal = []
    for st_ev in story_turns:
        adv = evaluate_story_event(st_ev["ev_id"], st_ev["ev_name"], st_ev["state"], strategy, event_db)
        s_opts = adv.get("scored_options") or []
        if len(s_opts) < 2:
            continue
        eval_events.append((st_ev, adv))
        best_opt = s_opts[0]
        chosen_opt = next((x for x in s_opts if x["b_idx"] == st_ev["chosen_branch"]), None)
        if best_opt["b_idx"] == st_ev["chosen_branch"] or (
            chosen_opt and best_opt["ev"] - chosen_opt["ev"] <= 3.0
        ):
            ev_match_cnt += 1
        elif chosen_opt and (best_opt["ev"] - chosen_opt["ev"]) >= 6.0:
            ev_suboptimal.append((st_ev, best_opt, chosen_opt, best_opt["ev"] - chosen_opt["ev"]))

    if eval_events:
        print("\n" + "-" * 88)
        print(
            f"📖 【四、关键事件三选一/二选一复盘】有效事件一致率: {ev_match_cnt}/{len(eval_events)} ({ev_match_cnt / max(1, len(eval_events)) * 100:.1f}%)"
        )
        print("-" * 88)
        if ev_suboptimal:
            for st_ev, best_o, chosen_o, diff_e in ev_suboptimal[:5]:
                snap = st_ev["state"]
                print(
                    f"  • 《{st_ev['ev_name']}》(ID:{st_ev['ev_id']} | 当时⚡精力:{snap['ps']}/130 💰金币:{snap['gold']})"
                )
                print(f"    ❌ 实操选了 {chosen_o['title']} (EV:{chosen_o['ev']:.1f}) — {chosen_o['effects']}")
                print(
                    f"    👑 星奈推荐 {best_o['title']} (EV:{best_o['ev']:.1f}, 差 -{diff_e:.1f} EV) — {best_o['effects']}"
                )
        else:
            print("  🎉 所有关键事件（集训/许愿/哨子70&100三选一/球星卡事件）均命中当时的最优分支！")
    print("=" * 88)


def _collect_current_run_segments(logs: list[str], latest_text: str) -> tuple[str, str, bool]:
    """
    为实时监听提取当前正在进行的育成局片段：
    返回 (history_prefix, cur_seg, found_start)。
    - 若本局在 latest_text 内通过 cs_start_education 开局且未中断，history_prefix 为空；
    - 若经历过同日志断线重连或重启游戏续玩 (cs_restore_education)，先在本文件内往前找最近的
      cs_start_education，若仍未找到则倒序回溯最多 5 份旧日志拼接同局历史，避免丢失
      _LoadStory: 70/71（哨子事件）等跨进程累计状态。
    """
    start_pat = re.compile(r"request_call:\s+education\.cs_start_education")
    restore_pat = re.compile(r"request_call:\s+education\.cs_restore_education")
    end_pat = re.compile(r"request_call:\s+education\.cs_end_education")

    start_ms = list(start_pat.finditer(latest_text))
    restore_ms = list(restore_pat.finditer(latest_text))
    last_start = start_ms[-1].start() if start_ms else -1
    last_restore = restore_ms[-1].start() if restore_ms else -1

    # 正常从头开局（或尚未遇到 restore）
    if last_start >= last_restore:
        cur_seg = latest_text[last_start:] if last_start >= 0 else latest_text
        return "", cur_seg, last_start >= 0

    # 遇到 cs_restore_education：cur_seg 从最后一次 restore 开始，保证 UI 状态干净
    cur_seg = latest_text[last_restore:]

    # 1. 先检查同一份日志内 last_restore 之前是否有同局 cs_start_education（中间未 end）
    if last_start >= 0:
        between = latest_text[last_start:last_restore]
        if not end_pat.search(between):
            return between, cur_seg, True
        return "", cur_seg, False

    # 2. 当前日志里没有 cs_start_education（重启游戏续玩）：倒序回溯最多 5 份旧日志
    prefix_parts = [latest_text[:last_restore]]
    found_start = False
    for old_path in reversed(logs[:-1][-5:]):
        try:
            with open(old_path, "r", encoding="utf-8", errors="ignore") as _of:
                old_txt = _of.read()
        except Exception:
            continue
        if not old_txt:
            continue

        old_starts = list(start_pat.finditer(old_txt))
        old_ends = list(end_pat.finditer(old_txt))
        last_old_start = old_starts[-1].start() if old_starts else -1
        last_old_end = old_ends[-1].start() if old_ends else -1

        if last_old_end > last_old_start:
            # 旧日志最后一局已正常结算，不再往前追溯
            break
        if last_old_start >= 0:
            prefix_parts.append(old_txt[last_old_start:])
            found_start = True
            break
        prefix_parts.append(old_txt)

    history_prefix = "\n".join(reversed(prefix_parts))
    return history_prefix, cur_seg, found_start


# 公开符号别名（供同仓模块与门面无私有导入引用）
EDU_RESULT_BLOCK_RE = _EDU_RESULT_BLOCK_RE
NON_EDU_NEW_RANK_CTX_RE = _NON_EDU_NEW_RANK_CTX_RE
collect_current_run_segments = _collect_current_run_segments
