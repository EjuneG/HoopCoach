#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
edu_log_parser.py — 底层纯文本育成日志块解析器（L0 基础层，零上层业务依赖）

职责：
1. 提供 `parse_train_cmd_block(block_text)`：从 `[EDU_MODEL] 更新育成数据` 文本块提取 6 项训练面板数据，
   切断 `analyzer.py` ↔ `live_coach.py` 循环依赖；
2. 提供 `apply_facility_book_purchase(state, item_id, ...)`：同步商店设施直升书购买对累计训练次数的影响，
   供 `live_coach.py` 与 `log_mirror.py` 共享，彻底消除 `log_mirror` 对 `live_coach` 私有函数的访问。
"""

from __future__ import annotations

import json
import re
from typing import Any, Optional

# 训练设施直升书 item_id -> 对应训练位 (1..6)：老剧本 *10/+1 级、*20/+2 级；雪原 31080..31100 显式指定等级增量
FACILITY_BOOK_TRAIN_IDX: dict[int, int] = {
    13010: 1,
    13020: 1,
    14010: 2,
    14020: 2,
    15010: 3,
    15020: 3,
    16010: 4,
    16020: 4,
    17010: 5,
    17020: 5,
    18010: 6,
    18020: 6,
    31080: 1,
    31081: 1,
    31087: 2,
    31088: 2,
    31090: 3,
    31091: 3,
    31093: 4,
    31094: 4,
    31096: 5,
    31097: 5,
    31099: 6,
    31100: 6,
}

FACILITY_BOOK_LV_GAIN: dict[int, int] = {
    13020: 2,
    14020: 2,
    15020: 2,
    16020: 2,
    17020: 2,
    18020: 2,
    31081: 2,
    31088: 2,
    31091: 2,
    31094: 2,
    31097: 2,
    31100: 2,
}

_KV_SIGNED_RE = re.compile(r"key\s*=\s*(\d+),\s*value\s*=\s*(-?\d+)")
_KV_UNSIGNED_RE = re.compile(r"key\s*=\s*(\d+),\s*value\s*=\s*(\d+)")
_TEAMMATE_ID_RE = re.compile(r"teammate_id\s*=\s*(\d+)")
_FAIL_RATE_RE = re.compile(r"\bfail_rate\s*=\s*(\d+)")
_IDX_RE = re.compile(r"\bidx\s*=\s*(\d+)")
_IS_EDU_MGR_RE = re.compile(r"\bis_edu_manager\s*=\s*(true|false)\b")
_PS_SIGNED_RE = re.compile(r"\bps\s*=\s*(-?\d+)")
_PT_SIGNED_RE = re.compile(r"\bpt\s*=\s*(-?\d+)")
_TRAIN_TYPE_RE = re.compile(r"\btrain_type\s*=\s*(\d+)")
_PREVIEW_TEMP_RE = re.compile(r"\bpreview_temperature\s*=\s*(-?\d+)")
_EXTRA_TRAIN_PLAYER_RE = re.compile(r"\bextra_train_player_type\s*=\s*(-?\d+)")
_EFFECT_UID_RE = re.compile(r"\beffect_unique_id\s*=\s*(\d+)")
_EFFECT_CFG_ID_RE = re.compile(r"\beffect_cfg_id\s*=\s*(\d+)")
_UINT_RE = re.compile(r"\b(\d+)\b")


def extract_lua_table_body(text: str, key: str) -> Optional[str]:
    """按花括号平衡提取 Lua 表 `key = { ... }` 的内部正文（顺序无关、免疫嵌套花括号截断）。"""
    if not text or key not in text:
        return None
    m = re.search(rf"\b{re.escape(key)}\s*=\s*\{{", text)
    if not m:
        return None
    start = m.end()
    depth = 1
    n = len(text)
    i = start
    while i < n:
        ch = text[i]
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start:i]
        i += 1
    return None


def iter_lua_top_tables(body: str):
    """遍历 Lua 表正文内全部顶层 `{ ... }` 子表正文字符串。"""
    if not body:
        return
    n = len(body)
    i = 0
    while i < n:
        if body[i] == "{":
            depth = 1
            start = i + 1
            i += 1
            while i < n and depth > 0:
                ch = body[i]
                if ch == "{":
                    depth += 1
                elif ch == "}":
                    depth -= 1
                i += 1
            if depth == 0:
                yield body[start : i - 1]
        else:
            i += 1


def _parse_signed_kv_table(raw: Optional[str]) -> dict[int, int]:
    if not raw:
        return {}
    out: dict[int, int] = {}
    for m in _KV_SIGNED_RE.finditer(raw):
        out[int(m.group(1))] = int(m.group(2))
    return out


def _parse_supactor_list(raw: Optional[str]) -> list[dict[str, int]]:
    if not raw or not raw.strip():
        return []
    cards = [
        {"card_id": int(km.group(1)), "val": int(km.group(2))}
        for km in _KV_UNSIGNED_RE.finditer(raw)
    ]
    if cards:
        return cards
    # 兜底：若未来 clone_supactor_tbl 下发纯 card_id 列表（如 { 123456, 234567 }）
    cleaned = re.sub(r"\[\d+\]\s*=", " ", raw)
    return [{"card_id": int(x), "val": 0} for x in _UINT_RE.findall(cleaned)]


def parse_train_common_effects(block_text: str) -> list[int]:
    """
    从 `[EDU_MODEL] 更新育成数据` 块的 `train_data.common_effect_list` 提取生效中的训练通用效果 ID 列表
    （如周六加训/雪原特殊训练触发的 effect_unique_id / effect_cfg_id）。
    """
    if not block_text or "common_effect_list" not in block_text or "train_data" not in block_text:
        return []
    td_body = extract_lua_table_body(block_text, "train_data")
    if not td_body or "common_effect_list" not in td_body:
        return []
    ce_body = extract_lua_table_body(td_body, "common_effect_list")
    if not ce_body or not ce_body.strip():
        return []
    ids = [int(m.group(1)) for m in _EFFECT_UID_RE.finditer(ce_body)]
    if ids:
        return ids
    ids = [int(m.group(1)) for m in _EFFECT_CFG_ID_RE.finditer(ce_body)]
    if ids:
        return ids
    cleaned = re.sub(r"\[\d+\]\s*=", " ", ce_body)
    return [int(x) for x in _UINT_RE.findall(cleaned)]


def parse_train_cmd_block(block_text: str) -> list[dict[str, Any]]:
    """
    从包含 train_cmds 的 [EDU_MODEL] 更新育成数据 块中提取 6 个训练按钮的完整面板数据。
    采用花括号平衡逐项逐字段解析，顺序无关，同时完整兼容：
    - 老剧本 ch5（含 `is_edu_manager`，共 9 字段）；
    - 新赛季雪原 ch6/ch7（移除 `is_edu_manager`，新增 `before_burst_property_tbl`、
      `clone_supactor_tbl`、`currency_tbl`、`extra_train_player_type`、`npc_currency_tbl`、
      `preview_temperature`，共 14 字段）。

    契约约定：
    - `gains` 已合并 `before_bonus_property_tbl + before_burst_property_tbl + mate_extra_gains`
      （单维下限 0；ch5 下 `before_burst_gains == {}`，与历史行为严格 0 漂移）；
    - `before_bonus_gains` 与 `before_burst_gains` 分别保留原始分项供上层单独核验或展示。
    """
    if not block_text or "train_cmds" not in block_text:
        return []
    tc_body = extract_lua_table_body(block_text, "train_cmds")
    if not tc_body or not tc_body.strip():
        return []

    cmds: list[dict[str, Any]] = []
    for item_raw in iter_lua_top_tables(tc_body):
        idx_m = _IDX_RE.search(item_raw)
        tt_m = _TRAIN_TYPE_RE.search(item_raw)
        if not idx_m and not tt_m:
            continue
        idx = int(idx_m.group(1)) if idx_m else int(tt_m.group(1))
        train_type = int(tt_m.group(1)) if tt_m else idx

        props_raw = extract_lua_table_body(item_raw, "before_bonus_property_tbl")
        burst_raw = extract_lua_table_body(item_raw, "before_burst_property_tbl")
        sups_raw = extract_lua_table_body(item_raw, "company_supactor_tbl")
        clone_raw = extract_lua_table_body(item_raw, "clone_supactor_tbl")
        mates_raw = extract_lua_table_body(item_raw, "company_teammate_tbl") or ""
        curr_raw = extract_lua_table_body(item_raw, "currency_tbl")
        npc_curr_raw = extract_lua_table_body(item_raw, "npc_currency_tbl")

        fr_m = _FAIL_RATE_RE.search(item_raw)
        mgr_m = _IS_EDU_MGR_RE.search(item_raw)
        ps_m = _PS_SIGNED_RE.search(item_raw)
        pt_m = _PT_SIGNED_RE.search(item_raw)
        ptemp_m = _PREVIEW_TEMP_RE.search(item_raw)
        ext_p_m = _EXTRA_TRAIN_PLAYER_RE.search(item_raw)

        fail_rate = int(fr_m.group(1)) if fr_m else 0
        is_mgr = (mgr_m.group(1) == "true") if mgr_m else False
        ps_cost = int(ps_m.group(1)) if ps_m else 0
        pt_gain = int(pt_m.group(1)) if pt_m else 0
        preview_temp = int(ptemp_m.group(1)) if ptemp_m else 0
        extra_player_type = int(ext_p_m.group(1)) if ext_p_m else 0

        before_bonus_gains = _parse_signed_kv_table(props_raw)
        before_burst_gains = _parse_signed_kv_table(burst_raw)

        gains: dict[int, int] = dict(before_bonus_gains)
        if before_burst_gains:
            for k, v in before_burst_gains.items():
                gains[k] = max(0, gains.get(k, 0) + v)

        sup_cards = _parse_supactor_list(sups_raw)
        clone_sup_cards = _parse_supactor_list(clone_raw)
        sup_count = len(sup_cards)
        gold_count = sum(1 for sc in sup_cards if sc["val"] == 1)
        rainbow_count = sum(1 for sc in sup_cards if sc["val"] >= 2)
        mate_ids = [int(x) for x in _TEAMMATE_ID_RE.findall(mates_raw)]
        mate_count = len(mate_ids)

        mate_extra_gains = 0
        for pm in _KV_SIGNED_RE.finditer(mates_raw):
            k, v = int(pm.group(1)), int(pm.group(2))
            if 101 <= k <= 106:
                gains[k] = gains.get(k, 0) + v
                mate_extra_gains += v

        currency_tbl = _parse_signed_kv_table(curr_raw)
        npc_currency_tbl = _parse_signed_kv_table(npc_curr_raw)

        cmds.append({
            "idx": idx,
            "train_type": train_type,
            "gains": gains,
            "before_bonus_gains": before_bonus_gains,
            "before_burst_gains": before_burst_gains,
            "total_stat_gain": sum(gains.values()),
            "mate_extra_gains": mate_extra_gains,
            "sup_cards": sup_cards,
            "clone_sup_cards": clone_sup_cards,
            "sup_count": sup_count,
            "gold_count": gold_count,
            "rainbow_count": rainbow_count,
            "mate_ids": mate_ids,
            "mate_count": mate_count,
            "is_manager": is_mgr,
            "fail_rate": fail_rate,
            "ps": ps_cost,
            "pt": pt_gain,
            "preview_temperature": preview_temp,
            "currency_tbl": currency_tbl,
            "npc_currency_tbl": npc_currency_tbl,
            "extra_train_player_type": extra_player_type,
            "has_xiaodeng": extra_player_type == 2,
        })
    return cmds


def apply_facility_book_purchase(
    state: dict,
    item_id: int,
    store_item_catalog: Optional[dict] = None,
) -> None:
    """
    当在商店购买训练设施直升书 (13010..18020) 时，同步增加对应训练项的等效累计次数（+1级=+3次，+2级=+6次）。
    """
    iid = int(item_id)
    t_idx: Optional[int] = None
    meta_lv_gain: Optional[int] = None
    if isinstance(store_item_catalog, dict):
        meta = store_item_catalog.get(iid)
        if isinstance(meta, dict) and meta.get("cat") == "facility" and meta.get("train_idx"):
            t_idx = int(meta["train_idx"])
            if meta.get("lv_gain"):
                meta_lv_gain = int(meta["lv_gain"])
    if t_idx is None:
        t_idx = FACILITY_BOOK_TRAIN_IDX.get(iid)
    if not t_idx:
        return
    step_need = max(1, int(state.get("train_up_need", {}).get(t_idx, 3)))
    lv_gain = int(meta_lv_gain or FACILITY_BOOK_LV_GAIN.get(iid) or (2 if (iid % 100 == 20) else 1))
    cur = int(state.get("train_counts", {}).get(t_idx, 0))
    state.setdefault("train_counts", {})[t_idx] = cur + lv_gain * step_need


_EDU_MODEL_MARKER = "[EDU_MODEL] 更新育成数据"


def extract_complete_edu_model_token(buf: str, last_line: str) -> Optional[str]:
    """
    O(1) 零回溯检测实时日志缓冲 `buf` 是否以完整 `[EDU_MODEL] 更新育成数据 {...}` 块收尾。
    与旧正则 `re.search(r"\\[EDU_MODEL\\] 更新育成数据\\s*\\{(?:\\n.*?\\n\\}|[^\\n]*\\})\\s*$", buf, re.S)` 严格等价，
    但在遇到嵌套缩进闭合花括号（如 `      }`）时 O(1) 立即跳过，彻底消除主线程 250KB 回溯尖峰。
    """
    if not buf or not last_line:
        return None
    s_line = last_line.rstrip()
    if not s_line.endswith("}"):
        return None

    # 1) 多行块收尾：必须为顶格 `}`（零前导空格，对应旧正则的 `\n\}`）
    if s_line == "}":
        pos = buf.find(_EDU_MODEL_MARKER)
        if pos < 0:
            return None
        after_marker = pos + len(_EDU_MODEL_MARKER)
        brace = buf.find("{", after_marker)
        if brace < 0 or buf[after_marker:brace].strip():
            return None
        # 紧跟 `{` 必须是换行（`\n` 或 `\r\n`）
        nxt = brace + 1
        if nxt < len(buf) and buf[nxt] == "\r":
            nxt += 1
        if nxt < len(buf) and buf[nxt] == "\n":
            return buf[pos:].rstrip()
        return None

    # 2) 单行块收尾：`[EDU_MODEL] 更新育成数据 {...}` 同行起止
    if _EDU_MODEL_MARKER in s_line:
        pos = buf.find(_EDU_MODEL_MARKER)
        if pos < 0:
            return None
        after_marker = pos + len(_EDU_MODEL_MARKER)
        brace = buf.find("{", after_marker)
        if brace < 0 or buf[after_marker:brace].strip():
            return None
        tail = buf[pos:].rstrip()
        if "\n" not in tail[brace - pos:]:
            return tail
    return None


# ---------------------------------------------------------------------------
# 登录权威身份识别（流式 + 批处理，严格防好友包/跨账号污染）
# ---------------------------------------------------------------------------

_RE_CHOOSE_ROLE_START = re.compile(r"\brequest_call\s*:\s*client\.cs_choose_role\b")
_RE_ENTER_GAME_START = re.compile(r"\bdispatch\s*:\s*client\.sc_enter_game\b")
_RE_CHOOSE_ROLE_START_B = re.compile(rb"\brequest_call\s*:\s*client\.cs_choose_role\b")
_RE_ENTER_GAME_START_B = re.compile(rb"\bdispatch\s*:\s*client\.sc_enter_game\b")
_RE_COMMIT_EVENT_START = re.compile(r"\[SDK_JF\]\s*CommitEvent\b")
_RE_NEW_PACKET_HEADER = re.compile(r"(?:\brequest_call\s*:|\bdispatch\s*:|\[EDU_MODEL\])")
_RE_BRACKET_TAG_START = re.compile(r"^(?:\[\d{2,4}[-/]\d{2}|\[[A-Za-z0-9_]+\])")
_RE_FRIEND_POLLUTE_GUARD = re.compile(r"\bfriend\.cs_batch_get_role_info\b|\bcs_batch_get_role_info\b")
_RE_KV_ROLE_ID = re.compile(r"""["']?roleId["']?\s*[:=]\s*["']?(\d+)["']?""")
_RE_KV_ROLE_NAME = re.compile(
    r"""["']?roleName["']?\s*[:=]\s*(?:"((?:\\.|[^"\\])*)"|'((?:\\.|[^'\\])*)'|([^\s,}\]]+))"""
)


def _scan_braces_state(
    text: str,
    depth: int,
    in_quote: Optional[str],
) -> tuple[int, Optional[str], bool, bool]:
    """扫描文本中的花括号平衡（忽略引号内字符），返回 (depth, in_quote, saw_open, closed)。"""
    saw_open = False
    closed = False
    escaped = False
    for ch in text:
        if in_quote is not None:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ('"', "'"):
            in_quote = ch
        elif ch == "{":
            depth += 1
            saw_open = True
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0:
                    closed = True
    return depth, in_quote, saw_open, closed


def _extract_lua_top_level_digits(block: str, key: str) -> str:
    """从 Lua `{ ... }` 块提取顶层（depth==1）`key = <digits>`；未命中时兜底全文匹配。"""
    brace_pos = block.find("{")
    if brace_pos >= 0:
        depth = 0
        in_quote: Optional[str] = None
        escaped = False
        top_chunks: list[str] = []
        chunk_start = -1
        for i in range(brace_pos, len(block)):
            ch = block[i]
            if in_quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = None
                continue
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == "{":
                depth += 1
                if depth == 1:
                    chunk_start = i + 1
                elif depth == 2 and chunk_start >= 0:
                    top_chunks.append(block[chunk_start:i])
                    chunk_start = -1
            elif ch == "}":
                if depth == 1 and chunk_start >= 0:
                    top_chunks.append(block[chunk_start:i])
                    chunk_start = -1
                if depth > 0:
                    depth -= 1
                    if depth == 0:
                        break
                if depth == 1:
                    chunk_start = i + 1
        top_text = " ".join(top_chunks)
        m_top = re.search(rf"""\b{re.escape(key)}\s*=\s*["']?(\d+)["']?""", top_text)
        if m_top and m_top.group(1) != "0":
            return m_top.group(1)
    m_any = re.search(rf"""\b{re.escape(key)}\s*=\s*["']?(\d+)["']?""", block)
    if m_any and m_any.group(1) != "0":
        return m_any.group(1)
    return ""


def _extract_commit_event_fields(block: str) -> tuple[str, str]:
    """仅从 `[SDK_JF] CommitEvent` 块提取 `(roleId, roleName)`（兼容 JSON / Lua / kv 格式）。"""
    role_id = ""
    role_name = ""

    # 1) 优先尝试严格 JSON 解析首个完整 `{...}` 子串
    start = block.find("{")
    if start >= 0:
        depth = 0
        in_quote: Optional[str] = None
        escaped = False
        end = -1
        for i in range(start, len(block)):
            ch = block[i]
            if in_quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = None
                continue
            if ch in ('"', "'"):
                in_quote = ch
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end > start:
            raw_obj = block[start:end]
            try:
                parsed = json.loads(raw_obj)
                if isinstance(parsed, dict):
                    rid_val = parsed.get("roleId")
                    rname_val = parsed.get("roleName")
                    if rid_val is not None:
                        rid_s = str(rid_val).strip()
                        if rid_s.isdigit() and rid_s != "0":
                            role_id = rid_s
                    if isinstance(rname_val, str):
                        role_name = rname_val.strip()
                    if role_id or role_name:
                        return role_id, role_name
            except Exception:
                pass

    # 2) 兜底：兼容非严格 JSON / Lua 表 / 多行键值格式
    m_id = _RE_KV_ROLE_ID.search(block)
    if m_id and m_id.group(1) != "0":
        role_id = m_id.group(1)
    m_name = _RE_KV_ROLE_NAME.search(block)
    if m_name:
        raw_name = m_name.group(1) if m_name.group(1) is not None else (
            m_name.group(2) if m_name.group(2) is not None else (m_name.group(3) or "")
        )
        if m_name.group(1) is not None:
            try:
                raw_name = json.loads(f'"{raw_name}"')
            except Exception:
                pass
        role_name = str(raw_name).strip()
    return role_id, role_name


class RoleIdentityTracker:
    """
    流式权威账号身份识别器（严格防好友包污染）：
    - 主锚点 1：`request_call: client.cs_choose_role { uid = <digits> ... }`
    - 主锚点 2：`dispatch: client.sc_enter_game { ... eid = <digits> ... uid = <digits> ... }`
    - 昵称补全：仅消费 `[SDK_JF] CommitEvent` 块且 `roleId == self.role_id` 时的 `roleName`；
      严禁采信 `friend.cs_batch_get_role_info` 或任何其他协议/跨角色 `roleName`。
    """

    def __init__(self) -> None:
        self.role_id: str = ""
        self.role_name: str = ""
        self.uid: str = ""
        self._verified_names: dict[str, str] = {}
        self._last_role_source: str = ""
        self._pending_kind: Optional[str] = None
        self._pending_lines: list[str] = []
        self._pending_depth: int = 0
        self._pending_in_quote: Optional[str] = None
        self._pending_saw_brace: bool = False

    def reset(self) -> None:
        """清空当前追踪到的账号身份、昵称缓存与未闭合块状态。"""
        self.role_id = ""
        self.role_name = ""
        self.uid = ""
        self._verified_names.clear()
        self._last_role_source = ""
        self._reset_pending()

    def _reset_pending(self) -> None:
        self._pending_kind = None
        self._pending_lines.clear()
        self._pending_depth = 0
        self._pending_in_quote = None
        self._pending_saw_brace = False

    def _start_pending(self, kind: str, payload: str) -> Optional[dict[str, str]]:
        self._reset_pending()
        self._pending_kind = kind
        self._pending_lines.append(payload)
        depth, in_quote, saw_open, closed = _scan_braces_state(payload, 0, None)
        self._pending_depth = depth
        self._pending_in_quote = in_quote
        self._pending_saw_brace = saw_open
        if saw_open and closed:
            return self._finalize_pending()
        if kind == "commit_event" and not saw_open:
            rid, rname = _extract_commit_event_fields(payload)
            if rid and rname:
                return self._finalize_pending()
        return None

    def _finalize_pending(self) -> Optional[dict[str, str]]:
        kind = self._pending_kind
        block = "\n".join(self._pending_lines)
        self._reset_pending()
        if not kind or _RE_FRIEND_POLLUTE_GUARD.search(block):
            return None

        if kind == "cs_choose_role":
            uid = _extract_lua_top_level_digits(block, "uid")
            if not uid:
                return None
            prev_uid = self.uid
            self.uid = uid
            if not self.role_id or (uid != self.role_id and uid != prev_uid):
                self.role_id = uid
                self.role_name = self._verified_names.get(uid, "")
                self._last_role_source = "cs_choose_role"
                return {
                    "role_id": self.role_id,
                    "role_name": self.role_name,
                    "source": "cs_choose_role",
                }
            return None

        if kind == "sc_enter_game":
            eid = _extract_lua_top_level_digits(block, "eid")
            uid = _extract_lua_top_level_digits(block, "uid")
            if uid:
                self.uid = uid
            target_id = eid or uid
            if not target_id:
                return None
            if target_id != self.role_id:
                self.role_id = target_id
                self.role_name = self._verified_names.get(target_id, "")
                self._last_role_source = "sc_enter_game"
                return {
                    "role_id": self.role_id,
                    "role_name": self.role_name,
                    "source": "sc_enter_game",
                }
            self._last_role_source = "sc_enter_game"
            return None

        if kind == "commit_event":
            if not self.role_id:
                return None
            ev_role_id, ev_role_name = _extract_commit_event_fields(block)
            if not ev_role_id or ev_role_id != self.role_id or not ev_role_name:
                return None
            self._verified_names[self.role_id] = ev_role_name
            if ev_role_name != self.role_name:
                self.role_name = ev_role_name
                return {
                    "role_id": self.role_id,
                    "role_name": self.role_name,
                    "source": "commit_event",
                }
            return None

        return None

    def feed_line(self, line: str) -> Optional[dict[str, str]]:
        if not line:
            return None

        # 快速通道：无未闭合块且不含任何登录/SDK 锚点词时立即跳过
        if (
            self._pending_kind is None
            and "cs_choose_role" not in line
            and "sc_enter_game" not in line
            and "CommitEvent" not in line
        ):
            return None

        # 防污染：任何好友信息包立即中止残缺块并丢弃
        if _RE_FRIEND_POLLUTE_GUARD.search(line):
            if self._pending_kind is not None:
                self._reset_pending()
            return None

        # 新锚点行优先开启新块（自动作废任何先前未闭合块）
        if "cs_choose_role" in line:
            m = _RE_CHOOSE_ROLE_START.search(line)
            if m:
                return self._start_pending("cs_choose_role", line[m.end():])
        if "sc_enter_game" in line:
            m = _RE_ENTER_GAME_START.search(line)
            if m:
                return self._start_pending("sc_enter_game", line[m.end():])
        if "CommitEvent" in line and "[SDK_JF]" in line:
            m = _RE_COMMIT_EVENT_START.search(line)
            if m:
                return self._start_pending("commit_event", line[m.end():])

        # 无未闭合块则返回 None（严禁采信非锚点行的 roleName/roleId）
        if self._pending_kind is None:
            return None

        # 遇到新协议头/新日志时间戳头：中止或收敛无花括号 CommitEvent 块
        stripped = line.strip()
        if _RE_NEW_PACKET_HEADER.search(line) or (
            not self._pending_saw_brace
            and stripped
            and "[SDK_JF]" not in stripped
            and _RE_BRACKET_TAG_START.match(stripped)
        ):
            self._reset_pending()
            return None

        max_lines = 60 if self._pending_kind == "commit_event" else 80
        if len(self._pending_lines) >= max_lines:
            self._reset_pending()
            return None

        if self._pending_kind == "commit_event" and not self._pending_saw_brace and not stripped:
            self._reset_pending()
            return None

        self._pending_lines.append(line)
        depth, in_quote, saw_open, closed = _scan_braces_state(
            line,
            self._pending_depth,
            self._pending_in_quote,
        )
        self._pending_depth = depth
        self._pending_in_quote = in_quote
        if saw_open:
            self._pending_saw_brace = True
        if self._pending_saw_brace and closed:
            return self._finalize_pending()
        if self._pending_kind == "commit_event" and not self._pending_saw_brace:
            block = "\n".join(self._pending_lines)
            rid, rname = _extract_commit_event_fields(block)
            if rid and rname:
                return self._finalize_pending()
        return None


def extract_role_identity_from_text(text: str) -> dict[str, str]:
    """从日志文本提取权威 `(role_id, role_name)`。"""
    tracker = RoleIdentityTracker()
    if text:
        for line in text.splitlines():
            tracker.feed_line(line)
    return {"role_id": tracker.role_id, "role_name": tracker.role_name}


def extract_role_identity_from_log_file(path: str, max_lines: int = 12000) -> dict[str, str]:
    """流式读取日志文件前 `max_lines` 行提取权威 `(role_id, role_name)`（绝不整文件 f.read()）。"""
    tracker = RoleIdentityTracker()
    if not path:
        return {"role_id": "", "role_name": ""}
    limit = max(1, int(max_lines))
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as f:
            for lineno, line in enumerate(f, 1):
                tracker.feed_line(line)
                if lineno >= limit and tracker._pending_kind is None:
                    break
    except OSError:
        return {"role_id": "", "role_name": ""}
    return {"role_id": tracker.role_id, "role_name": tracker.role_name}


def extract_all_role_identities_from_log_file(path: str) -> dict[str, str]:
    """
    流式扫描整份日志文件，提取其中出现过的全部权威账号映射 `{role_id: role_name}`。
    仅触发含登录/SDK 锚点及未闭合块的行解析，O(1) 内存，适用于同进程切号大日志。
    """
    if not path:
        return {}
    tracker = RoleIdentityTracker()
    seen: dict[str, str] = {}
    try:
        with open(path, "rb") as fb:
            for raw_line in fb:
                if (
                    tracker._pending_kind is None
                    and b"cs_choose_role" not in raw_line
                    and b"sc_enter_game" not in raw_line
                    and b"CommitEvent" not in raw_line
                ):
                    continue
                line = raw_line.decode("utf-8", errors="ignore")
                ev = tracker.feed_line(line)
                if ev:
                    rid = str(ev.get("role_id") or "").strip()
                    rname = str(ev.get("role_name") or "").strip()
                    if rid:
                        if rname or rid not in seen:
                            seen[rid] = rname
    except OSError:
        return {}
    if tracker.role_id:
        if tracker.role_name or tracker.role_id not in seen:
            seen[tracker.role_id] = tracker.role_name
    return seen


def extract_last_role_identity_before_offset(
    path: str,
    end_offset: int,
    *,
    chunk_bytes: int = 4 * 1024 * 1024,
) -> dict[str, str]:
    """
    反向块扫描 `[0, end_offset)` 中最后一次出现的权威登录身份 `(role_id, role_name)`。
    仅认真实协议头 `request_call: client.cs_choose_role` / `dispatch: client.sc_enter_game`，
    自动跳过 `[INFO][LOGIN]cs_choose_role`、`dispatch: client.cs_choose_role`、Lua 调用栈等非锚点同名行；
    命中后向后补扫至 `end_offset` 以同步补齐同账号的 `[SDK_JF] CommitEvent` 昵称。
    """
    if not path or end_offset <= 0:
        return extract_role_identity_from_log_file(path, max_lines=12000)
    step = max(64 * 1024, int(chunk_bytes))
    overlap = 64 * 1024
    try:
        with open(path, "rb") as fb:
            fb.seek(0, 2)
            file_size = fb.tell()
            limit = min(int(end_offset), file_size)
            if limit <= 0:
                return {"role_id": "", "role_name": ""}

            cursor = limit
            tried_offsets: set[int] = set()
            while cursor > 0:
                win_start = max(0, cursor - step)
                read_end = min(limit, cursor + overlap) if cursor < limit else limit
                fb.seek(win_start)
                buf = fb.read(read_end - win_start)

                candidates: list[int] = []
                for pat in (_RE_ENTER_GAME_START_B, _RE_CHOOSE_ROLE_START_B):
                    for m in pat.finditer(buf):
                        line_nl = buf.rfind(b"\n", 0, m.start())
                        abs_start = win_start + (line_nl + 1 if line_nl != -1 else 0)
                        if abs_start < limit and abs_start not in tried_offsets:
                            candidates.append(abs_start)

                if candidates:
                    # 从最新锚点向前逐个试探，防止末尾残缺/空包阻塞前序有效登录锚点
                    for anchor_start in sorted(set(candidates), reverse=True):
                        tried_offsets.add(anchor_start)
                        probe = RoleIdentityTracker()
                        fb.seek(anchor_start)
                        pos = anchor_start
                        probe_lines = 0
                        # 第一段：先在锚点附近最多 200 行内验证能否解出权威 role_id
                        while pos < limit and probe_lines < 200:
                            raw_line = fb.readline()
                            if not raw_line:
                                break
                            pos += len(raw_line)
                            probe_lines += 1
                            if (
                                probe._pending_kind is None
                                and b"cs_choose_role" not in raw_line
                                and b"sc_enter_game" not in raw_line
                                and b"CommitEvent" not in raw_line
                            ):
                                continue
                            probe.feed_line(raw_line.decode("utf-8", errors="ignore"))
                            if probe.role_id and probe._pending_kind is None:
                                break
                        if not probe.role_id:
                            continue

                        # 第二段：已命中最后一次有效登录，继续顺扫至 limit 吸收该账号的 CommitEvent 昵称
                        while pos < limit:
                            raw_line = fb.readline()
                            if not raw_line:
                                break
                            pos += len(raw_line)
                            if (
                                probe._pending_kind is None
                                and b"cs_choose_role" not in raw_line
                                and b"sc_enter_game" not in raw_line
                                and b"CommitEvent" not in raw_line
                            ):
                                continue
                            probe.feed_line(raw_line.decode("utf-8", errors="ignore"))
                        return {"role_id": probe.role_id, "role_name": probe.role_name}

                if win_start == 0:
                    break
                cursor = win_start
    except OSError:
        return {"role_id": "", "role_name": ""}
    return {"role_id": "", "role_name": ""}
