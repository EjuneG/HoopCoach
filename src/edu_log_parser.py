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
