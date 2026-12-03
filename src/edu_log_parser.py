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

# 训练设施直升书 item_id -> 对应训练位 (1..6)：*10 为 +1 级，*20 为 +2 级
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
}

_TRAIN_CMD_ITEM_RE = re.compile(
    r"before_bonus_property_tbl\s*=\s*\{(.*?)\},\s*company_supactor_tbl\s*=\s*\{(.*?)\},"
    r"\s*company_teammate_tbl\s*=\s*\{(.*?)\},\s*fail_rate\s*=\s*(\d+),\s*idx\s*=\s*(\d+),"
    r"\s*is_edu_manager\s*=\s*(true|false),\s*ps\s*=\s*(-?\d+),\s*pt\s*=\s*(-?\d+),\s*train_type\s*=\s*(\d+)",
    re.S,
)
_KV_SIGNED_RE = re.compile(r"key\s*=\s*(\d+),\s*value\s*=\s*(-?\d+)")
_KV_UNSIGNED_RE = re.compile(r"key\s*=\s*(\d+),\s*value\s*=\s*(\d+)")
_TEAMMATE_ID_RE = re.compile(r"teammate_id\s*=\s*(\d+)")


def parse_train_cmd_block(block_text: str) -> list[dict[str, Any]]:
    """
    从包含 train_cmds 的 [EDU_MODEL] 更新育成数据 块中提取 6 个训练按钮的完整面板数据。
    使用按 train_type = 1..6 切分的方式，避免嵌套花括号导致正则提前截断。
    """
    tc_pos = block_text.find("train_cmds = {")
    if tc_pos == -1:
        return []
    sub = block_text[tc_pos:]

    cmds: list[dict[str, Any]] = []
    for m in _TRAIN_CMD_ITEM_RE.finditer(sub):
        props_raw = m.group(1)
        sups_raw = m.group(2)
        mates_raw = m.group(3)
        fail_rate = int(m.group(4))
        idx = int(m.group(5))
        is_mgr = m.group(6) == "true"
        ps_cost = int(m.group(7))
        pt_gain = int(m.group(8))

        gains: dict[int, int] = {}
        for pm in _KV_SIGNED_RE.finditer(props_raw):
            gains[int(pm.group(1))] = int(pm.group(2))

        sup_cards = [
            {"card_id": int(km.group(1)), "val": int(km.group(2))}
            for km in _KV_UNSIGNED_RE.finditer(sups_raw)
        ]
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

        cmds.append({
            "idx": idx,
            "gains": gains,
            "total_stat_gain": sum(gains.values()),
            "mate_extra_gains": mate_extra_gains,
            "sup_cards": sup_cards,
            "sup_count": sup_count,
            "gold_count": gold_count,
            "rainbow_count": rainbow_count,
            "mate_ids": mate_ids,
            "mate_count": mate_count,
            "is_manager": is_mgr,
            "fail_rate": fail_rate,
            "ps": ps_cost,
            "pt": pt_gain,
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
    if isinstance(store_item_catalog, dict):
        meta = store_item_catalog.get(iid)
        if isinstance(meta, dict) and meta.get("cat") == "facility" and meta.get("train_idx"):
            t_idx = int(meta["train_idx"])
    if t_idx is None:
        t_idx = FACILITY_BOOK_TRAIN_IDX.get(iid)
    if not t_idx:
        return
    step_need = max(1, int(state.get("train_up_need", {}).get(t_idx, 3)))
    lv_gain = 2 if (iid % 100 == 20) else 1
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
