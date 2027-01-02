#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
crowd_dict.py — 玩家共享匿名词典与暗改雷达 v1 核心引擎（纯标准库 · rt1 零壳升级）

核心硬不变量：
1. 客户端硬锁「只补未知、绝不覆写已知」：静态表已收录的任何商品/扭蛋一律直接返回 None，
   确保既有 EV 0.000 零漂移；
2. 故障完全隔离（Fail-Closed / Zero-Crash）：所有网络 I/O、磁盘读写、JSON 校验、事件消费
   均套异常护盾，绝不向状态机 / EV 引擎 / HUD 抛异常；
3. 隐私三重门禁：严格白名单构造器 + `issue_reporter.sanitize_text()` 零字节差异拒发
   + `crowd_dict_enabled == False` 时零入队零 HTTP；
4. 四道防误报卫生门禁 + 精确整数区间交集反算引擎（严禁取均值，空交集自动标 `VARIANCE_WARNING`）。
"""

from __future__ import annotations

from collections import deque
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
import os
import re
import secrets
import threading
import time
from typing import Any, Callable, Optional
import urllib.error
import urllib.parse
import urllib.request

import coach_catalogs as cc
import issue_reporter
import platform_compat as pc
import storage_io

# =====================================================================
# 常量与严格白名单契约（与 Worker 端 byte-for-byte 对齐）
# =====================================================================

OVERLAY_SCHEMA_VERSION = 1
OBSERVE_SCHEMA_VERSION = 1

MAX_OVERLAY_BYTES = 262_144  # 256 KB
MAX_OBSERVE_BATCH_BYTES = 16_384  # 16 KB
MAX_OBSERVE_ITEM_PAYLOAD_BYTES = 2_048  # 2 KB
MAX_OBSERVE_BATCH_ITEMS = 10
MAX_QUEUE_ITEMS = 50
MAX_AUDIT_LOG_ENTRIES = 20
MAX_CROWD_EVENTS_PER_STATE = 16
MAX_PAYLOAD_KEYS = 32
MAX_PAYLOAD_DEPTH = 3
MAX_PAYLOAD_STR_LEN = 120
HTTP_TIMEOUT_SEC = 5.0
DEFAULT_OVERLAY_REFRESH_INTERVAL_SEC = 300.0
MIN_GASHA_OCR_CONFIDENCE = 0.85
MIN_STORE_OCR_CONFIDENCE = 0.85

_DEFAULT_DATA_DIR = getattr(pc, "DATA_DIR", os.path.join(pc.BASE_DIR, "data"))
_DEFAULT_OVERLAY_CACHE_PATH = os.path.join(_DEFAULT_DATA_DIR, "cache", "community_dict_overlay.json")
_DEFAULT_AUDIT_LOG_PATH = os.path.join(_DEFAULT_DATA_DIR, "cache", "crowd_upload_audit.jsonl")
_DEFAULT_STATIC_EVENT_CHOICES_PATH = os.path.join(_DEFAULT_DATA_DIR, "event_choices.json")

OVERLAY_CACHE_PATH = _DEFAULT_OVERLAY_CACHE_PATH
UPLOAD_AUDIT_LOG_PATH = _DEFAULT_AUDIT_LOG_PATH

_STATIC_EVENT_CHOICES_LOCK = threading.Lock()
_STATIC_EVENT_CHOICES_CACHE: Optional[dict[str, dict[str, Any]]] = None


def _load_static_event_choices_index() -> dict[str, dict[str, Any]]:
    """懒加载只读静态剧情/心愿分支表索引（`event_id -> {name, branches}`），用于硬锁「只补未知、绝不覆写静态已知」。"""
    global _STATIC_EVENT_CHOICES_CACHE
    with _STATIC_EVENT_CHOICES_LOCK:
        if _STATIC_EVENT_CHOICES_CACHE is not None:
            return _STATIC_EVENT_CHOICES_CACHE
        index: dict[str, dict[str, Any]] = {}
        try:
            if os.path.isfile(_DEFAULT_STATIC_EVENT_CHOICES_PATH):
                with open(_DEFAULT_STATIC_EVENT_CHOICES_PATH, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                if isinstance(raw, dict):
                    for ek, ev in raw.items():
                        ek_s = str(ek or "").strip()
                        if not ek_s or not isinstance(ev, dict):
                            continue
                        brs = ev.get("branches")
                        br_set = {str(bk).strip() for bk in brs.keys()} if isinstance(brs, dict) else set()
                        index[ek_s] = {
                            "name": str(ev.get("name") or "").strip(),
                            "branches": br_set,
                        }
        except Exception:
            index = {}
        _STATIC_EVENT_CHOICES_CACHE = index
        return _STATIC_EVENT_CHOICES_CACHE


def lookup_static_event_choice_info(
    event_id: int,
    branch_idx: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """查询静态 `data/event_choices.json` 是否已收录该事件（或指定分支）；未收录返回 None。"""
    if not (_is_strict_int(event_id) and event_id > 0):
        return None
    rec = _load_static_event_choices_index().get(str(int(event_id)))
    if not isinstance(rec, dict):
        return None
    if branch_idx is not None:
        if not (_is_strict_int(branch_idx) and branch_idx > 0):
            return None
        if str(int(branch_idx)) not in (rec.get("branches") or set()):
            return None
    return rec


def is_known_static_event_choice(event_id: int, branch_idx: Optional[int] = None) -> bool:
    """判断 `(event_id, branch_idx)` 是否已由本地静态 `data/event_choices.json` 收录。"""
    return lookup_static_event_choice_info(event_id, branch_idx) is not None

_BEIJING_TZ = timezone(timedelta(hours=8))

_DICT_VERSION_RE = re.compile(r"^[A-Za-z0-9._-]{1,32}$")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")
_DEVICE_HASH_RE = re.compile(r"^[0-9a-f]{16}$")
_SALT_HEX_RE = re.compile(r"^[0-9a-f]{1,32}$")
_APP_VERSION_RE = re.compile(r"^v?([0-9]{1,2}\.[0-9]{1,3}\.[0-9]{1,3}(?:[-+][A-Za-z0-9._-]{1,24})?)$")
_SEMVER_CORE_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)")
_POS_INT_STR_RE = re.compile(r"^[1-9][0-9]{0,8}$")
_OBS_KEY_RE = re.compile(r"^(?:store|gasha|event|state|equip|wish|skill|unknown):[a-z0-9_]{1,16}:[0-9]{1,12}(?:_[0-9]{1,12})?$")
_SIG_STR_RE = re.compile(r"^[A-Za-z0-9+/=._:-]{0,256}$")
_POLLUTED_GASHA_HASH_PLACEHOLDER_RE = re.compile(r"#\s*[3彐][0oO]|[3彐][0oO][0-9彐oO]{3}")
_POLLUTED_GASHA_CODE_ONLY_RE = re.compile(r"^[#\s0-9彐oO+\-._]+$")
_POLLUTED_OCR_HUD_STATUS_RE = re.compile(r"(?:识卡中|识别中|解析中|加载中)")
_POLLUTED_STORE_HUD_CAPSULE_RE = re.compile(
    r"(?:先买|暂无必买|必买|建议买|不建议|商品属性大幅提升|本期商店已补给|上新时间|能力详情|剩余\s*[:：]|已售罄)"
)

# 已被 EV 与静态逻辑实装的白神(1045) 0★ 四大特供 + 2★ 超·白神特制饮料(30063)；
# 暂未完全实锤的 2★ 白神其余三项(30057/30059/30061)刻意保留不跳过，便于众包顺手收齐。
KNOWN_SHIRAKAMI_STORE_IDS: frozenset[int] = frozenset(
    list(range(30001, 30008))
    + list(range(30015, 30022))
    + list(range(30029, 30036))
    + list(range(30043, 30050))
    + [30063]
)
APPROX_GASHA_OCR_REASONS: frozenset[str] = frozenset({
    "generic_rand_stat_fallback",
    "recommended_two_stats_approx",
    "blizzard_rec1_range_approx",
    "train_enhance_perm_approx",
    "all_stat_1_2_3_approx",
    "stat_direct_blue_30_approx",
    "stat_direct_purple_48_approx",
    "stat_direct_gold_72_approx",
    "stat_direct_rainbow_100_approx",
})
# 雪原专属新蛋族 ID 区间（30301..30312 原版 + 30313..30324 增强 + 30325..30336 超增强）：
# 严禁纯 OCR 将此区间新蛋自动映射到老扭蛋 ID (<30000)，防止同构 OCR 误匹配经多设备复读形成伪共识污染。
BLIZZARD_EXCLUSIVE_GASHA_ID_MIN = 30301
BLIZZARD_EXCLUSIVE_GASHA_ID_MAX = 30336


def is_blizzard_exclusive_gasha_id(cid: Any) -> bool:
    """判断 cfg_id 是否落入雪原专属新蛋族区间 `30301..30336`（含 +12/+24 升阶）。"""
    if isinstance(cid, bool) or not isinstance(cid, int):
        return False
    return BLIZZARD_EXCLUSIVE_GASHA_ID_MIN <= cid <= BLIZZARD_EXCLUSIVE_GASHA_ID_MAX


# 商店异常小 ID / 跨系统串场守卫（拦截 1/2/3/5/9/41 与 104101..104107 等非商店商品 ID）
STORE_VALID_ID_RANGES: dict[str, tuple[int, int]] = {
    "blizzard": (30000, 39999),
    "ch5": (1000, 29999),
    "other": (1000, 99999),
}


def is_valid_store_item_id_for_crowd(item_id: Any, chapter_family: str = "blizzard") -> bool:
    """
    校验商店商品 ID 是否落在当前剧本合法商店区间内：
    - 拦截 `<1000` 小 ID（如 1/2/3/5/9/41）与 `>=100000` 非商品实体 ID（如 104101..104107）；
    - 白名单放行 `KNOWN_PROBABILISTIC_STORE_IDS`（如 400xxx 已知随机理疗项，仅标 info_only）。
    """
    if isinstance(item_id, bool) or not isinstance(item_id, int) or item_id <= 0:
        return False
    if item_id in KNOWN_PROBABILISTIC_STORE_IDS:
        return True
    fam = str(chapter_family or "other").strip().lower()
    lo, hi = STORE_VALID_ID_RANGES.get(fam, STORE_VALID_ID_RANGES["other"])
    return lo <= item_id <= hi
APPROX_STORE_OCR_REASONS: frozenset[str] = frozenset({
    "compound_effect_approx",
    "unparsed_side_effect_approx",
    "partial_parse_approx",
    "multi_stat_approx",
})

OBSERVE_TOP_ALLOWED_KEYS = frozenset({
    "schema",
    "app_version",
    "dict_version",
    "device_hash",
    "items",
})

OBSERVE_ITEM_ALLOWED_KEYS = frozenset({
    "obs_key",
    "obs_kind",
    "chapter_family",
    "clean_grade",
    "conflict_local",
    "payload",
})

OBSERVE_KINDS = frozenset({
    "unknown_id",
    "store_diff",
    "store_ocr",
    "gasha_ocr",
    "gasha_diff",
    "gasha_card",
    "event_branch_diff",
    "wish_task_obs",
    "skill_choice",
})
CHAPTER_FAMILIES = frozenset({"blizzard", "ch5", "other"})
CLEAN_GRADES = frozenset({"gold", "silver", "info_only"})

# 与 Worker 端 POST /api/dict/observe 严格一致的 payload 白名单（含 v2 gasha_card / event_branch_diff / wish_task_obs）
OBSERVE_PAYLOAD_ALLOWED_KEYS = frozenset({
    "item_id",
    "cfg_id",
    "entity_kind",
    "entity_id",
    "round",
    "price",
    "price_paid",
    "price_clean",
    "orig_price",
    "gold_delta",
    "gold_gain",
    "ps_delta",
    "ps_before",
    "ps_after",
    "ps_cap",
    "max_ps_delta",
    "ps",
    "max_ps",
    "stat_deltas",
    "prop_deltas",
    "prop_max_deltas",
    "states_added",
    "ppa_bucket",
    "ppa_pct",
    "uses_store_ppa",
    "eff66_s2",
    "mult_num",
    "mult_den",
    "base_lo",
    "base_hi",
    "gain",
    "per_stat_gain",
    "gain_min",
    "gain_max",
    "stat",
    "stats",
    "per_stat",
    "rec_one_stat",
    "rec_two_stats",
    "ps_gain",
    "ps_cap_delta",
    "drain_all_ps",
    "no_drain_ps",
    "extra_gold",
    "instant_gold",
    "train_ps_cost_pct",
    "train_ps_cost_turns",
    "sure_success_days",
    "gasha_high_tier_prob_pct",
    "gasha_price_add",
    "cat",
    "mode",
    "inferred_mode",
    "inferred_stat",
    "inferred_per_stat_lo",
    "inferred_per_stat_hi",
    "inferred_ps_lo",
    "inferred_ps_hi",
    "local_expected",
    "local_conflict_reason",
    "mates",
    "trans_id_list",
    "base_cfg_id",
    "upgrade_tier",
    "tier_color",
    "name",
    "title",
    "card_title",
    "card_desc",
    "reason",
    "confidence",
    "known_probabilistic",
    "is_probabilistic",
    "clean_stat",
    "clean_ps",
    "has_cashback",
    "has_ponto",
    "atomic_clean",
    "main_char_id",
    "event_id",
    "event_name",
    "branch_idx",
    "task_cfg_id",
    "obs_phase",
    "progress_before",
    "progress_after",
    "left_round",
    "inferred_kind",
    "inferred_stat_id",
    "reward_ps_delta",
    "reward_gold_delta",
    "reward_prop_deltas",
    "reward_prop_max_deltas",
    "reward_states_added",
    "skill_mode",
    "picked_skill_id",
    "picked_rank",
    "picked_style_key",
    "top1_skill_id",
    "top1_style_key",
    "cand_skill_ids",
    "cand_mismatch_ids",
    "cand_warn_ids",
    "is_override",
})

# 字段级强类型白名单（与 Worker POST /api/dict/observe 100% 对齐）
_OBSERVE_PAYLOAD_STAT_DICT_KEYS = frozenset({
    "stat_deltas",
    "prop_deltas",
    "prop_max_deltas",
    "reward_prop_deltas",
    "reward_prop_max_deltas",
})
_OBSERVE_PAYLOAD_INT_LIST_KEYS = frozenset({
    "states_added",
    "trans_id_list",
    "reward_states_added",
    "cand_skill_ids",
    "cand_mismatch_ids",
    "cand_warn_ids",
})
_OBSERVE_PAYLOAD_STATS_LIST_KEYS = frozenset({"stats"})
_OBSERVE_PAYLOAD_BOOL_KEYS = frozenset({
    "price_clean",
    "known_probabilistic",
    "is_probabilistic",
    "uses_store_ppa",
    "clean_stat",
    "clean_ps",
    "has_cashback",
    "has_ponto",
    "rec_one_stat",
    "rec_two_stats",
    "drain_all_ps",
    "no_drain_ps",
    "atomic_clean",
    "is_override",
})
_OBSERVE_PAYLOAD_INT_KEYS = frozenset({
    "item_id",
    "cfg_id",
    "entity_id",
    "round",
    "price",
    "price_paid",
    "orig_price",
    "gold_delta",
    "gold_gain",
    "ps_delta",
    "ps_before",
    "ps_after",
    "ps_cap",
    "max_ps_delta",
    "ps",
    "max_ps",
    "ppa_bucket",
    "ppa_pct",
    "eff66_s2",
    "mult_num",
    "mult_den",
    "base_lo",
    "base_hi",
    "gain",
    "per_stat_gain",
    "gain_min",
    "gain_max",
    "stat",
    "per_stat",
    "ps_gain",
    "ps_cap_delta",
    "extra_gold",
    "instant_gold",
    "train_ps_cost_pct",
    "train_ps_cost_turns",
    "sure_success_days",
    "gasha_high_tier_prob_pct",
    "gasha_price_add",
    "inferred_stat",
    "inferred_per_stat_lo",
    "inferred_per_stat_hi",
    "inferred_ps_lo",
    "inferred_ps_hi",
    "mates",
    "base_cfg_id",
    "upgrade_tier",
    "main_char_id",
    "event_id",
    "branch_idx",
    "task_cfg_id",
    "progress_before",
    "progress_after",
    "left_round",
    "inferred_stat_id",
    "reward_ps_delta",
    "reward_gold_delta",
    "picked_skill_id",
    "picked_rank",
    "top1_skill_id",
})
_OBSERVE_PAYLOAD_SCALAR_NUM_KEYS = frozenset({"confidence", "local_expected"})
_OBSERVE_PAYLOAD_STR_KEYS = frozenset({
    "entity_kind",
    "cat",
    "mode",
    "inferred_mode",
    "local_conflict_reason",
    "tier_color",
    "name",
    "title",
    "card_title",
    "card_desc",
    "event_name",
    "reason",
    "obs_phase",
    "inferred_kind",
    "skill_mode",
    "picked_style_key",
    "top1_style_key",
})
SKILL_CHOICE_MODES = frozenset({"score", "combat"})
SKILL_CHOICE_STYLE_KEYS = frozenset({"best", "second", "mismatch", "warn", "dup", "unknown"})
_STAT_DELTA_ALLOWED_KEYS = frozenset({"101", "102", "103", "104", "105", "106"})
_ENTITY_KINDS = frozenset({"event", "state", "equip"})
WISH_TASK_KINDS = frozenset({
    "gold_hold",
    "stat_gain",
    "train_count",
    "shop_buy",
    "gasha_buy",
    "teammate_count",
    "custom",
})
WISH_TASK_OBS_INFERRED_KINDS = WISH_TASK_KINDS | frozenset({"unknown"})
WISH_TASK_OBS_PHASES = frozenset({"progress", "completed", "failed"})

_PRIVACY_STRING_DENY_PATTERNS = (
    re.compile(r"[A-Za-z]:\\+Users\\+", re.IGNORECASE),
    re.compile(r"[A-Za-z]:/+Users/+", re.IGNORECASE),
    re.compile(r"(?:/home/|/Users/)"),
    re.compile(r"authorization\s*:", re.IGNORECASE),
    re.compile(r"\bBearer\s+\S{6,}", re.IGNORECASE),
    re.compile(r"\bob_\d+", re.IGNORECASE),
    re.compile(r"\bwx_[A-Za-z0-9_-]+", re.IGNORECASE),
    re.compile(r"\b(?:gh[pousr]_|github_pat_)\S+"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
    re.compile(r"(?:https?://|www\.)", re.IGNORECASE),
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    re.compile(r"(?<!\d)\d{9,12}(?!\d)"),
)

_CARD_TEXT_CHAT_DENY_PATTERNS = (
    re.compile(r"\d{1,2}:\d{2}"),
    re.compile(r"@"),
    re.compile(r"[!?！？。.]{3,}"),
    re.compile(r"^\s*(?!(?:效果|条件|说明|强化|增强|超增强)\s*[:：])\S{1,16}\s*[:：]"),
)
_CARD_TITLE_CHAT_COLON_RE = re.compile(r"[:：]")
_EVENT_NAME_ALLOWED_CHARS_RE = re.compile(
    r"^[\u4e00-\u9fffA-Za-z0-9 \-_·・,，、.。!！?？~～+＋()（）「」『』《》【】]+$"
)
_CARD_DESC_ALLOWED_CHARS_RE = re.compile(
    r"^[\u4e00-\u9fffA-Za-z0-9\s+\-%~～·.,，。()（）\[\]【】/:：、]+$"
)
_CARD_DESC_PPA_TAIL_GUARD = r"(?!\s*(?:%|回合|天|周|金|个|项|次|级|点|名|位|种|张|星|层))"
_CARD_DESC_RANGE_PPA_RE = re.compile(
    r"(\+\s*\d{1,3}\s*[~～\-－—至到]\s*\+?\s*\d{1,3})"
    r"(?:\s*[\(\[]\s*[+＋十]?\s*\d{1,3}\s*[\)\]]|\s*[+＋十]\s*\d{1,3}" + _CARD_DESC_PPA_TAIL_GUARD + r"|\s+\d{1,3}" + _CARD_DESC_PPA_TAIL_GUARD + r")(?!\s*%)"
)
_CARD_DESC_SINGLE_PPA_RE = re.compile(
    r"(\+\s*\d{1,3})"
    r"(?:\s*[\(\[]\s*[+＋十]?\s*\d{1,3}\s*[\)\]]|\s*[+＋十]\s*\d{1,3}" + _CARD_DESC_PPA_TAIL_GUARD + r"|\s+\d{1,3}" + _CARD_DESC_PPA_TAIL_GUARD + r")(?!\s*%)"
)


def normalize_card_desc_text(val: Any) -> str:
    """防御性合并空白并剥离雪原动态 PPA 紫泡/火焰泡（兼顾漏认 `+` 与误认 `十`）。"""
    if not isinstance(val, str):
        return ""
    s = val.strip()
    if not s:
        return ""
    s = (
        s.replace("＋", "+")
        .replace("－", "-")
        .replace("％", "%")
        .replace("［", "[")
        .replace("］", "]")
        .replace("【", "[")
        .replace("】", "]")
        .replace("（", "(")
        .replace("）", ")")
        .replace("～", "~")
    )
    s = re.sub(r"\s+", " ", s).strip()
    for _ in range(3):
        prev = s
        s = _CARD_DESC_RANGE_PPA_RE.sub(r"\1", s)
        s = _CARD_DESC_SINGLE_PPA_RE.sub(r"\1", s)
        if s == prev:
            break
    s = re.sub(r"\[\s*\]|\(\s*\)", "", s)
    s = re.sub(r"(?<!\d)\s+|\s+(?!\d)", "", s).strip()
    return s
_CARD_DESC_GAME_ANCHOR_WORDS = (
    "属性",
    "精力",
    "体力",
    "金币",
    "零用钱",
    "训练",
    "推荐",
    "随机",
    "体能",
    "弹跳",
    "防守",
    "投射",
    "运控",
    "意识",
    "上限",
    "提升",
    "恢复",
    "获得",
    "消耗",
    "小游戏",
    "商店",
    "扭蛋",
    "成功率",
    "必定",
    "失败",
    "回合",
    "天",
    "周",
    "设施",
    "等级",
    "概率",
    "价格",
    "额外",
)

STORE_OVERLAY_ALLOWED_KEYS = frozenset({
    "name",
    "cat",
    "orig_price",
    "ps",
    "max_ps",
    "ps_cap_delta",
    "gain",
    "gain_min",
    "gain_max",
    "mode",
    "stat",
    "per_stat",
    "ppa_bucket",
    "uses_store_ppa",
    "is_probabilistic",
    "tier",
    "desc",
})

STORE_OVERLAY_ALLOWED_CATS = frozenset({
    "stamina",
    "stat",
    "gold",
    "skill",
    "special",
    "buff",
    "note",
    "other",
})

STORE_OVERLAY_ALLOWED_MODES = frozenset({
    "",
    "single",
    "all_6",
    "all_5",
    "random_1",
    "random_2",
    "random_3",
    "multi",
    "random",
})

STORE_OVERLAY_ALLOWED_TIERS = frozenset({"", "T0", "T1", "T2", "T3"})

GASHA_OVERLAY_ALLOWED_KEYS = frozenset({
    "base_cfg_id",
    "upgrade_tier",
    "name",
    "tier_color",
    "notes",
})

# 统一 Data Pack v2：自描述扭蛋规格白名单（严禁使用有歧义的 gain，统一 per_stat_gain 表示每维基础增量）
GASHA_SPEC_ALLOWED_KEYS = frozenset({
    "name",
    "short",
    "tier_color",
    "orig_price",
    "upgrade_tier",
    "ppa_bucket",
    "stat",
    "stats",
    "per_stat_gain",
    "gain_min",
    "gain_max",
    "rec_one_stat",
    "rec_two_stats",
    "ps_gain",
    "ps_cap_delta",
    "drain_all_ps",
    "no_drain_ps",
    "extra_gold",
    "instant_gold",
    "train_ps_cost_pct",
    "train_ps_cost_turns",
    "sure_success_days",
    "gasha_high_tier_prob_pct",
    "gasha_price_add",
    "provisional",
    "notes",
})

EVENT_CHOICE_ALLOWED_KEYS = frozenset({"name", "branches"})
EVENT_BRANCH_ALLOWED_KEYS = frozenset({"ps", "coins", "props", "max_props", "label"})
WISH_TASK_ALLOWED_KEYS = frozenset({
    "char_id",
    "name",
    "kind",
    "target",
    "stat_id",
    "reward_ev",
    "reward_mode",
    "short",
})
WISH_GUIDE_ALLOWED_KEYS = frozenset({
    "wish_name",
    "headline",
    "short",
    "trigger_views",
})
VERIFIED_OVERRIDE_BUCKETS = frozenset({
    "store_items",
    "gasha_specs",
    "event_choices",
    "wish_tasks",
})
SKILL_OVERLAY_ALLOWED_KEYS = frozenset({
    "name",
    "rarity",
    "quality",
    "role_tag",
    "desc",
    "short_desc",
    "is_action_card",
    "card_style",
    "preferred_style",
    "preferred_roles",
    "required_positions",
    "bonus_positions",
    "preferred_attrs",
    "action_attr_weights",
    "skill_trigger_domain",
    "stance_zone",
    "shot_actions",
    "rank",
    "pt_cost",
    "disable_mismatch",
    "notes",
})
SKILL_OVERLAY_RARITIES = frozenset({"彩", "金", "蓝", "银", "白"})
SKILL_OVERLAY_ROLE_TAGS = frozenset({"通用", "得分手", "组织者", "防守者", "篮板手"})
SKILL_OVERLAY_DUTY_ROLES = frozenset({"得分手", "组织者", "防守者", "篮板手"})
SKILL_OVERLAY_STYLES = frozenset({"", "速度", "力量", "技巧"})
SKILL_OVERLAY_POSITIONS = frozenset({"PG", "SG", "SF", "PF", "C"})
SKILL_OVERLAY_ATTRS = frozenset({"投射", "弹跳", "防守", "体能", "运控", "意识"})
SKILL_OVERLAY_DOMAINS = frozenset({"", "stance_zone", "shot_action", "defense_action", "defense_counter"})
SKILL_OVERLAY_STANCE_ZONES = frozenset({"", "near", "mid", "far"})
SKILL_OVERLAY_SHOT_ACTIONS = frozenset({"dunk", "layup", "mid_shot", "three", "drive"})
MAX_EVENT_CHOICES_ENTRIES = 500
MAX_WISH_TASKS_ENTRIES = 300
MAX_WISH_GUIDES_ENTRIES = 200
MAX_SKILL_OVERRIDES_ENTRIES = 300
MAX_VERIFIED_OVERRIDES_PER_BUCKET = 100

GASHA_TIER_COLORS = frozenset({"", "white", "blue", "purple", "gold", "rainbow"})

# 已知随机/概率/波动区间/不可单值反算商品 ID 集合（绝不触发 conflict_local=1）
KNOWN_PROBABILISTIC_STORE_IDS = frozenset({
    # 大乐透（20~200 随机金）
    1121,
    31047,
    # 怪味饮料（50% 概率回体 / 50% 无事发生）
    1161,
    1162,
    1163,
    31059,
    31060,
    31061,
    # 随机单维饮料 & 盲盒三明治 & 理疗
    1041,
    1042,
    1043,
    31015,
    31016,
    31017,
    31206,
    31216,  # 拉丝昆布汁（随机1属性+30~80）
    400105,
    # 摇摆/浮动双维饮料
    31083,
    31084,
    31085,
    # 奇妙六维秘籍（随机区间，如 +20~30）
    31108,
    31109,
    31110,
    31112,
    31113,
    31114,
    31116,
    31117,
    31118,
    31120,
    31121,
    31122,
    31124,
    31125,
    31126,
    31128,
    31129,
    31130,
})

# 会修改商店数值/升阶效果的天赋角色（用于防误报门禁：绝不触发假暗改冲突）
STORE_EFFECT_MODIFIER_CHAR_IDS = frozenset({1006, 1010, 1011, 1023, 1026, 1036, 1038, 1040, 1045})
# 商店减价角色（名雪 1019、1024 商店转换减 5 金）
STORE_DISCOUNT_CHAR_IDS = frozenset({1019, 1024})
# 商店满 3 件返 30 金角色（日向巡 1047）
STORE_CASHBACK_CHAR_IDS = frozenset({1047})
# 扭蛋先斗（×1.30 独立概率乘区）
GASHA_PONTO_CHAR_ID = 1032
# 会修改扭蛋数值/升阶倍率的天赋角色（含先斗/千圣/卧云/和歌/野上/羽濑川/春澄/近江/1027/1008）
GACHA_TALENT_MODIFIER_CHAR_IDS = frozenset({1003, 1008, 1021, 1025, 1027, 1029, 1032, 1033, 1036, 1037})
# 扭蛋减价角色
GASHA_DISCOUNT_CHAR_IDS = frozenset({1003, 1027, 1036})

# 雪原扭蛋基础 ID -> 品质分档桶位 (1=蓝/60, 2=紫/80, 3=金/100, 4=彩/120)
_BLIZZARD_GASHA_BUCKET_BY_BASE_ID: dict[int, int] = {
    1: 1,
    2: 2,
    3: 3,
    **{i: 1 for i in range(4, 10)},
    **{i: 2 for i in range(10, 16)},
    **{i: 3 for i in range(16, 22)},
    22: 1,
    23: 2,
    24: 3,
    25: 1,
    26: 2,
    27: 3,
    28: 1,
    29: 2,
    30: 3,
    31: 1,
    32: 2,
    33: 3,
    **{i: 1 for i in range(40, 46)},
    **{i: 2 for i in range(46, 52)},
    **{i: 3 for i in range(52, 58)},
    58: 1,
    59: 2,
    60: 3,
    76: 4,
    82: 4,
    95: 2,
    96: 3,
    97: 2,
    98: 3,
    99: 2,
    100: 3,
    104: 3,
    105: 3,
    106: 3,
    107: 3,
    **{i: 1 for i in range(108, 113)},
    **{i: 4 for i in range(113, 119)},
    **{i: 1 for i in range(1119, 1125)},
    1125: 1,
    1126: 2,
    1127: 3,
    10143: 3,
    10144: 3,
    10151: 3,
    30057: 3,
    30303: 3,
    30307: 2,
    30311: 2,
    30901: 4,
}

# =====================================================================
# 基础纯工具函数
# =====================================================================


def _is_strict_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_finite_num(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _normalize_app_version(raw: Any) -> str:
    s = str(raw or "").strip()
    m = _APP_VERSION_RE.match(s)
    if m:
        return m.group(1)
    return "0.32.0"


def _parse_semver_core(raw: Any) -> Optional[tuple[int, int, int]]:
    m = _SEMVER_CORE_RE.match(str(raw or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def _is_version_older(app_ver: str, min_ver: str) -> bool:
    cur = _parse_semver_core(app_ver)
    req = _parse_semver_core(min_ver)
    if cur is None or req is None:
        return False
    return cur < req


def _get_beijing_day(now_ts: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(time.time() if now_ts is None else float(now_ts), tz=_BEIJING_TZ)
    return dt.strftime("%Y-%m-%d")


def _get_beijing_iso(now_ts: Optional[float] = None) -> str:
    dt = datetime.fromtimestamp(time.time() if now_ts is None else float(now_ts), tz=_BEIJING_TZ)
    return dt.isoformat(timespec="seconds")


def _resolve_overlay_cache_path(cache_path: Optional[str] = None) -> str:
    if cache_path:
        return os.fspath(cache_path)
    if OVERLAY_CACHE_PATH != _DEFAULT_OVERLAY_CACHE_PATH:
        return OVERLAY_CACHE_PATH
    cur_data_dir = getattr(pc, "DATA_DIR", None)
    if cur_data_dir:
        return os.path.join(cur_data_dir, "cache", "community_dict_overlay.json")
    return OVERLAY_CACHE_PATH


def _resolve_audit_log_path(audit_path: Optional[str] = None) -> str:
    if audit_path:
        return os.fspath(audit_path)
    if UPLOAD_AUDIT_LOG_PATH != _DEFAULT_AUDIT_LOG_PATH:
        return UPLOAD_AUDIT_LOG_PATH
    cur_data_dir = getattr(pc, "DATA_DIR", None)
    if cur_data_dir:
        return os.path.join(cur_data_dir, "cache", "crowd_upload_audit.jsonl")
    return UPLOAD_AUDIT_LOG_PATH


def _check_json_depth_and_strings(obj: Any, *, depth: int = 0) -> tuple[bool, str]:
    """校验 JSON 值嵌套深度 <= MAX_PAYLOAD_DEPTH、字符串长度 <= MAX_PAYLOAD_STR_LEN 且无 NaN/Inf。"""
    if depth > MAX_PAYLOAD_DEPTH:
        return False, "depth_exceeded"
    if obj is None or isinstance(obj, bool):
        return True, "ok"
    if isinstance(obj, int):
        return True, "ok"
    if isinstance(obj, float):
        if not math.isfinite(obj):
            return False, "non_finite_float"
        return True, "ok"
    if isinstance(obj, str):
        if len(obj) > MAX_PAYLOAD_STR_LEN:
            return False, "string_too_long"
        return True, "ok"
    if isinstance(obj, list):
        if len(obj) > 32:
            return False, "list_too_long"
        for elem in obj:
            ok, reason = _check_json_depth_and_strings(elem, depth=depth + 1)
            if not ok:
                return False, reason
        return True, "ok"
    if isinstance(obj, dict):
        if len(obj) > MAX_PAYLOAD_KEYS:
            return False, "dict_too_many_keys"
        for k, v in obj.items():
            if not isinstance(k, str) or len(k) > 64:
                return False, "invalid_dict_key"
            ok, reason = _check_json_depth_and_strings(v, depth=depth + 1)
            if not ok:
                return False, reason
        return True, "ok"
    return False, "unsupported_type"


def _normalize_legacy_gasha_id(cid: int) -> tuple[int, int]:
    """轻量归一化老剧本/非 30xxx 扭蛋增强编号，与 ev/primitives 规则对齐。"""
    try:
        cid_i = int(cid or 0)
    except (TypeError, ValueError):
        return 0, 0
    if cid_i in cc.GASHAPON_CFG_NOTES:
        return cid_i, 0
    if 11000 < cid_i < 12000 and (cid_i - 11000) in cc.GASHAPON_CFG_NOTES:
        return cid_i - 11000, 2
    if 10000 < cid_i < 11000 and (cid_i - 10000) in cc.GASHAPON_CFG_NOTES:
        return cid_i - 10000, 2
    if 1000 < cid_i < 2000 and (cid_i - 1000) in cc.GASHAPON_CFG_NOTES:
        return cid_i - 1000, 1
    if cid_i >= 100000 and cid_i % 100 == 0 and (cid_i // 100) in cc.GASHAPON_CFG_NOTES:
        return cid_i // 100, 2
    if cid_i >= 100000 and cid_i % 10 == 1 and (cid_i // 10) in cc.GASHAPON_CFG_NOTES:
        return cid_i // 10, 2
    if cid_i >= 10000 and cid_i % 10 == 0 and (cid_i // 10) in cc.GASHAPON_CFG_NOTES:
        return cid_i // 10, 1
    return cid_i, 0


# =====================================================================
# Worker 配置读取与可重置设备盐
# =====================================================================


def get_default_worker_base_url() -> str:
    """从 config/app_meta.json 读取 feedback_worker_url（去掉末尾斜杠；缺失时返回空串）。"""
    try:
        meta = issue_reporter.load_app_meta()
        url = str((meta or {}).get("feedback_worker_url") or "").strip().rstrip("/")
        if url.startswith(("http://", "https://")):
            return url
    except Exception:
        pass
    return ""


def get_default_app_key() -> str:
    """从 config/app_meta.json 读取可选 feedback_app_key。"""
    try:
        meta = issue_reporter.load_app_meta()
        return str((meta or {}).get("feedback_app_key") or "").strip()
    except Exception:
        return ""


def get_current_app_version() -> str:
    """从 config/app_meta.json 读取规范化版本号（去除前导 v，如 '0.32.1'）。"""
    try:
        meta = issue_reporter.load_app_meta()
        return _normalize_app_version((meta or {}).get("version") or "0.32.0")
    except Exception:
        return "0.32.0"


def ensure_install_salt(cfg: Optional[dict] = None, *, persist: bool = False) -> str:
    """
    惰性获取或生成设备匿名盐（仅在用户开启共享后调用）：
    - 若 cfg 中已有合法 1..32 位小写 hex，直接复用；
    - 否则生成 `secrets.token_hex(8)`（16 位小写 hex），写入 cfg，按需原子持久化。
    """
    working = cfg if isinstance(cfg, dict) else None
    raw_salt = str((working or {}).get("crowd_dict_install_salt") or "").strip()
    if _SALT_HEX_RE.match(raw_salt):
        return raw_salt
    new_salt = secrets.token_hex(8)
    if working is not None:
        working["crowd_dict_install_salt"] = new_salt
        if persist:
            try:
                cc.save_hud_config(working)
            except Exception:
                pass
    return new_salt


def compute_device_hash(salt: str) -> str:
    """按固定域分离盐计算 16 位小写 hex 设备哈希（不可逆，可随时在设置页重置）。"""
    s = str(salt or "").strip()
    return hashlib.sha256(f"hoopcoach-crowd-v1:{s}".encode("utf-8")).hexdigest()[:16]


def reset_install_salt(
    hud_config: Optional[dict] = None,
    *,
    persist: bool = True,
) -> str:
    """一键重置匿名设备盐（供启动器设置页调用），同步刷新全局观测器兜底盐并返回新生成的 16 位小写 hex 盐。"""
    new_salt = secrets.token_hex(8)
    try:
        if isinstance(hud_config, dict):
            hud_config["crowd_dict_install_salt"] = new_salt
            if persist:
                cc.save_hud_config(hud_config)
        elif persist:
            cfg = cc.load_hud_config()
            cfg["crowd_dict_install_salt"] = new_salt
            cc.save_hud_config(cfg)
    except Exception:
        pass
    try:
        get_observer().set_fallback_salt(new_salt)
    except Exception:
        pass
    return new_salt


# =====================================================================
# 规范化 Overlay Schema v1、SHA-256 校验与只读缓存管理
# =====================================================================


def compute_overlay_sha256(overlay: dict) -> str:
    """
    计算规范化 Overlay SHA-256（64 位小写 hex）：
    剔除顶层 `"sha256"` 后，以 `sort_keys=True, separators=(",", ":"), ensure_ascii=False`
    编码为 UTF-8 字节流再取 SHA-256，与 Worker 端算法字节级一致。
    """
    if not isinstance(overlay, dict):
        return ""
    clean_obj = {k: v for k, v in overlay.items() if k != "sha256"}
    canonical = json.dumps(
        clean_obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def build_empty_overlay(
    *,
    dict_version: str = "0",
    ingest_enabled: bool = True,
    min_client_version: str = "0.32.0",
    published_at: str = "",
    notes: str = "",
    sig: str = "",
) -> dict:
    """构造合法的空统一 Data Pack（schema=1 零破坏兼容，带自洽 canonical sha256）。"""
    obj: dict[str, Any] = {
        "schema": OVERLAY_SCHEMA_VERSION,
        "dict_version": str(dict_version or "0"),
        "ingest_enabled": bool(ingest_enabled),
        "min_client_version": _normalize_app_version(min_client_version),
        "published_at": str(published_at or ""),
        "notes": str(notes or ""),
        "sig": str(sig or ""),
        "store_items": {"blizzard": {}, "ch5": {}},
        "blizzard_gashapon": {},
        "gasha_specs": {"blizzard": {}, "ch5": {}},
        "event_choices": {},
        "wish_tasks": {},
        "wish_guides": {},
        "skill_overrides": {},
        "verified_overrides": {},
    }
    obj["sha256"] = compute_overlay_sha256(obj)
    return obj


def _validate_single_store_overlay_entry(raw_id: Any, raw_entry: Any) -> Optional[tuple[str, dict]]:
    """逐条白名单校验商店 overlay 条目（与 Worker 端 Schema 字节级对齐）；合法返回 `(id_str, clean_entry)`，非法返回 `None`。"""
    id_str = str(raw_id or "").strip()
    if not _POS_INT_STR_RE.match(id_str):
        return None
    if not isinstance(raw_entry, dict):
        return None
    if not set(raw_entry.keys()).issubset(STORE_OVERLAY_ALLOWED_KEYS):
        return None

    cat = raw_entry.get("cat")
    if not isinstance(cat, str) or cat not in STORE_OVERLAY_ALLOWED_CATS:
        return None

    orig_price = raw_entry.get("orig_price")
    if not _is_strict_int(orig_price) or not (0 <= orig_price <= 2000):
        return None

    raw_name = raw_entry.get("name")
    if raw_name is None:
        name_clean = ""
    elif isinstance(raw_name, str) and len(raw_name.strip()) <= 40 and _is_privacy_clean_str(raw_name):
        name_clean = raw_name.strip()
    else:
        return None

    clean: dict[str, Any] = {"name": name_clean, "cat": cat, "orig_price": orig_price}

    int_bounds = {
        "ps": (-200, 300),
        "max_ps": (-50, 200),
        "ps_cap_delta": (-50, 50),
        "gain": (0, 1000),
        "gain_min": (0, 1000),
        "gain_max": (0, 1000),
        "per_stat": (0, 500),
        "ppa_bucket": (0, 5),
    }
    for k, (lo_b, hi_b) in int_bounds.items():
        if k in raw_entry and raw_entry[k] is not None:
            v = raw_entry[k]
            if not _is_strict_int(v) or not (lo_b <= v <= hi_b):
                return None
            clean[k] = v

    if "stat" in raw_entry and raw_entry["stat"] is not None:
        st_v = raw_entry["stat"]
        if not _is_strict_int(st_v) or st_v not in (0, 101, 102, 103, 104, 105, 106):
            return None
        clean["stat"] = st_v

    if "mode" in raw_entry and raw_entry["mode"] is not None:
        m_v = raw_entry["mode"]
        if not isinstance(m_v, str) or m_v not in STORE_OVERLAY_ALLOWED_MODES:
            return None
        clean["mode"] = m_v

    if "uses_store_ppa" in raw_entry and raw_entry["uses_store_ppa"] is not None:
        u_v = raw_entry["uses_store_ppa"]
        if not isinstance(u_v, bool):
            return None
        clean["uses_store_ppa"] = u_v

    if "is_probabilistic" in raw_entry and raw_entry["is_probabilistic"] is not None:
        p_v = raw_entry["is_probabilistic"]
        if not isinstance(p_v, bool):
            return None
        clean["is_probabilistic"] = p_v

    if (
        "gain_min" in clean
        and "gain_max" in clean
        and clean["gain_min"] > clean["gain_max"]
    ):
        return None

    if "tier" in raw_entry and raw_entry["tier"] is not None:
        t_v = raw_entry["tier"]
        if not isinstance(t_v, str) or t_v not in STORE_OVERLAY_ALLOWED_TIERS:
            return None
        clean["tier"] = t_v

    if "desc" in raw_entry and raw_entry["desc"] is not None:
        d_v = raw_entry["desc"]
        if not isinstance(d_v, str) or len(d_v) > 100 or not _is_privacy_clean_str(d_v):
            return None
        clean["desc"] = d_v

    # 跨字段合理性防呆：single 模式必须指定 101..106 合法维度（允许 max_ps < ps，如回体+20/上限+10）
    if clean.get("mode") == "single" and clean.get("stat", 0) not in (101, 102, 103, 104, 105, 106):
        return None

    return id_str, clean


def _validate_single_gasha_overlay_entry(raw_id: Any, raw_entry: Any) -> Optional[tuple[str, dict]]:
    """逐条白名单校验雪原 30xxx 扭蛋 overlay 条目（与 Worker 端 Schema 字节级对齐）；合法返回 `(id_str, clean_entry)`，非法返回 `None`。"""
    id_str = str(raw_id or "").strip()
    if not _POS_INT_STR_RE.match(id_str):
        return None
    cid = int(id_str)
    if not (30000 <= cid <= 39999):
        return None
    if not isinstance(raw_entry, dict):
        return None
    if not set(raw_entry.keys()).issubset(GASHA_OVERLAY_ALLOWED_KEYS):
        return None

    base_id = raw_entry.get("base_cfg_id")
    upg_tier = raw_entry.get("upgrade_tier")
    if not _is_strict_int(base_id) or not (1 <= base_id <= 99999) or base_id not in cc.GASHAPON_CFG_NOTES:
        return None
    if not _is_strict_int(upg_tier) or upg_tier not in (0, 1, 2):
        return None

    clean: dict[str, Any] = {
        "base_cfg_id": base_id,
        "upgrade_tier": upg_tier,
    }
    if "name" in raw_entry and raw_entry["name"] is not None:
        nm = raw_entry["name"]
        if not isinstance(nm, str) or len(nm.strip()) > 40 or not _is_privacy_clean_str(nm):
            return None
        clean["name"] = nm.strip()
    if "tier_color" in raw_entry and raw_entry["tier_color"] is not None:
        tc = raw_entry["tier_color"]
        if not isinstance(tc, str) or tc not in GASHA_TIER_COLORS:
            return None
        clean["tier_color"] = tc
    if "notes" in raw_entry and raw_entry["notes"] is not None:
        nt = raw_entry["notes"]
        if not isinstance(nt, str) or len(nt) > 100 or not _is_privacy_clean_str(nt):
            return None
        clean["notes"] = nt

    return id_str, clean


def _validate_single_gasha_spec_entry(
    raw_id: Any,
    raw_entry: Any,
    *,
    chapter_family: str = "blizzard",
) -> Optional[tuple[str, dict]]:
    """
    逐条白名单校验 `gasha_specs` 自描述扭蛋条目（与 Worker 端 Schema 字节级对齐）：
    - 严禁出现有歧义的 `gain` 键名，统一采用 `per_stat_gain` 表示每维基础增量；
    - 全六维以 `stats: [101, 102, 103, 104, 105, 106]` 表达；
    - 合法返回 `(id_str, clean_entry)`，非法返回 `None`。
    """
    id_str = str(raw_id or "").strip()
    if not _POS_INT_STR_RE.match(id_str):
        return None
    cid = int(id_str)
    if chapter_family == "blizzard":
        if not (30000 <= cid <= 39999):
            return None
    elif chapter_family in ("ch5", "other"):
        if not (1 <= cid <= 999999):
            return None
    else:
        return None
    if not isinstance(raw_entry, dict) or not raw_entry:
        return None
    if not set(raw_entry.keys()).issubset(GASHA_SPEC_ALLOWED_KEYS):
        return None

    clean: dict[str, Any] = {}

    str_limits = (("name", 40), ("short", 24), ("notes", 100))
    for k, max_len in str_limits:
        if k in raw_entry and raw_entry[k] is not None:
            v = raw_entry[k]
            if not isinstance(v, str) or len(v.strip()) > max_len or not _is_privacy_clean_str(v):
                return None
            clean[k] = v.strip()

    if "tier_color" in raw_entry and raw_entry["tier_color"] is not None:
        tc = raw_entry["tier_color"]
        if not isinstance(tc, str) or tc not in GASHA_TIER_COLORS:
            return None
        clean["tier_color"] = tc

    int_bounds = {
        "orig_price": (0, 300),
        "upgrade_tier": (0, 2),
        "ppa_bucket": (0, 4),
        "per_stat_gain": (0, 300),
        "gain_min": (0, 300),
        "gain_max": (0, 300),
        "ps_gain": (-120, 200),
        "ps_cap_delta": (-50, 50),
        "extra_gold": (0, 500),
        "instant_gold": (0, 500),
        "train_ps_cost_pct": (-50, 100),
        "train_ps_cost_turns": (0, 30),
        "sure_success_days": (0, 20),
        "gasha_high_tier_prob_pct": (0, 100),
        "gasha_price_add": (0, 100),
    }
    for k, (lo_b, hi_b) in int_bounds.items():
        if k in raw_entry and raw_entry[k] is not None:
            v = raw_entry[k]
            if not _is_strict_int(v) or not (lo_b <= v <= hi_b):
                return None
            clean[k] = v

    if "stat" in raw_entry and raw_entry["stat"] is not None:
        st_v = raw_entry["stat"]
        if not _is_strict_int(st_v) or st_v not in (0, 101, 102, 103, 104, 105, 106):
            return None
        clean["stat"] = st_v

    if "stats" in raw_entry and raw_entry["stats"] is not None:
        sts = raw_entry["stats"]
        if not isinstance(sts, list) or not (2 <= len(sts) <= 6):
            return None
        seen_st: set[int] = set()
        clean_sts: list[int] = []
        for elem in sts:
            if not _is_strict_int(elem) or not (101 <= elem <= 106) or elem in seen_st:
                return None
            seen_st.add(elem)
            clean_sts.append(elem)
        clean["stats"] = clean_sts

    for bk in ("rec_one_stat", "rec_two_stats", "drain_all_ps", "no_drain_ps", "provisional"):
        if bk in raw_entry and raw_entry[bk] is not None:
            bv = raw_entry[bk]
            if not isinstance(bv, bool):
                return None
            clean[bk] = bv

    if clean.get("rec_one_stat") and clean.get("rec_two_stats"):
        return None
    if clean.get("drain_all_ps") and clean.get("no_drain_ps"):
        return None
    if "gain_min" in clean and "gain_max" in clean and clean["gain_min"] > clean["gain_max"]:
        return None
    # 属性目标互斥校验：单维 stat / 固定多维 stats / 随机推荐 rec_one_stat / rec_two_stats 至多启用一种
    stat_mode_cnt = (
        (1 if int(clean.get("stat", 0) or 0) in (101, 102, 103, 104, 105, 106) else 0)
        + (1 if clean.get("stats") else 0)
        + (1 if clean.get("rec_one_stat") else 0)
        + (1 if clean.get("rec_two_stats") else 0)
    )
    if stat_mode_cnt > 1:
        return None

    return id_str, clean


def _validate_single_event_choice_entry(raw_id: Any, raw_entry: Any) -> Optional[tuple[str, dict]]:
    """逐条校验 `event_choices` 剧情/心愿分支热更条目。"""
    id_str = str(raw_id or "").strip()
    if not _POS_INT_STR_RE.match(id_str):
        return None
    if not isinstance(raw_entry, dict) or not raw_entry:
        return None
    if not set(raw_entry.keys()).issubset(EVENT_CHOICE_ALLOWED_KEYS):
        return None
    raw_branches = raw_entry.get("branches")
    if not isinstance(raw_branches, dict) or not (1 <= len(raw_branches) <= 10):
        return None

    clean: dict[str, Any] = {}
    if "name" in raw_entry and raw_entry["name"] is not None:
        nm = raw_entry["name"]
        if not isinstance(nm, str) or len(nm.strip()) > 32 or not _is_privacy_clean_str(nm):
            return None
        clean["name"] = nm.strip()

    clean_branches: dict[str, dict] = {}
    for b_key, b_val in raw_branches.items():
        bk_str = str(b_key or "").strip()
        if not _POS_INT_STR_RE.match(bk_str):
            return None
        bk_int = int(bk_str)
        if not (1 <= bk_int <= 10):
            return None
        if not isinstance(b_val, dict):
            return None
        if not set(b_val.keys()).issubset(EVENT_BRANCH_ALLOWED_KEYS):
            return None
        cb: dict[str, Any] = {}
        if "ps" in b_val and b_val["ps"] is not None:
            v = b_val["ps"]
            if not _is_strict_int(v) or not (-120 <= v <= 200):
                return None
            cb["ps"] = v
        if "coins" in b_val and b_val["coins"] is not None:
            v = b_val["coins"]
            if not _is_strict_int(v) or not (-500 <= v <= 800):
                return None
            cb["coins"] = v
        for pk, (lo_p, hi_p) in (("props", (-100, 200)), ("max_props", (0, 300))):
            if pk in b_val and b_val[pk] is not None:
                pmap = b_val[pk]
                if not isinstance(pmap, dict) or len(pmap) > 6:
                    return None
                cpmap: dict[str, int] = {}
                for sk, sv in pmap.items():
                    if not isinstance(sk, str) or sk not in _STAT_DELTA_ALLOWED_KEYS:
                        return None
                    if not _is_strict_int(sv) or not (lo_p <= sv <= hi_p):
                        return None
                    cpmap[sk] = sv
                cb[pk] = cpmap
        if "label" in b_val and b_val["label"] is not None:
            lb = b_val["label"]
            if not isinstance(lb, str) or len(lb.strip()) > 48 or not _is_privacy_clean_str(lb):
                return None
            cb["label"] = lb.strip()
        clean_branches[bk_str] = cb

    clean["branches"] = clean_branches
    return id_str, clean


def _validate_single_wish_task_entry(raw_id: Any, raw_entry: Any) -> Optional[tuple[str, dict]]:
    """逐条校验 `wish_tasks` 心愿目标任务参数条目。"""
    id_str = str(raw_id or "").strip()
    if not _POS_INT_STR_RE.match(id_str):
        return None
    if not isinstance(raw_entry, dict) or not raw_entry:
        return None
    if not set(raw_entry.keys()).issubset(WISH_TASK_ALLOWED_KEYS):
        return None

    kind = raw_entry.get("kind")
    if not isinstance(kind, str) or kind not in WISH_TASK_KINDS:
        return None
    target = raw_entry.get("target")
    if not _is_strict_int(target) or not (1 <= target <= 5000):
        return None

    clean: dict[str, Any] = {"kind": kind, "target": target}
    if "char_id" in raw_entry and raw_entry["char_id"] is not None:
        cid_v = raw_entry["char_id"]
        if not _is_strict_int(cid_v) or not (0 <= cid_v <= 100000):
            return None
        clean["char_id"] = cid_v
    if "stat_id" in raw_entry and raw_entry["stat_id"] is not None:
        st_v = raw_entry["stat_id"]
        if not _is_strict_int(st_v) or st_v not in (0, 101, 102, 103, 104, 105, 106):
            return None
        clean["stat_id"] = st_v
    if "reward_ev" in raw_entry and raw_entry["reward_ev"] is not None:
        rev = raw_entry["reward_ev"]
        if not _is_strict_int(rev) or not (0 <= rev <= 800):
            return None
        clean["reward_ev"] = rev
    for sk, max_len in (("name", 24), ("reward_mode", 32), ("short", 40)):
        if sk in raw_entry and raw_entry[sk] is not None:
            sv = raw_entry[sk]
            if not isinstance(sv, str) or len(sv.strip()) > max_len or not _is_privacy_clean_str(sv):
                return None
            clean[sk] = sv.strip()

    return id_str, clean


def _validate_single_wish_guide_entry(raw_id: Any, raw_entry: Any) -> Optional[tuple[str, dict]]:
    """逐条校验 `wish_guides` 交互小游戏/配方型心愿纯文本攻略卡条目。"""
    id_str = str(raw_id or "").strip()
    if not _POS_INT_STR_RE.match(id_str):
        return None
    if not isinstance(raw_entry, dict) or not raw_entry:
        return None
    if not set(raw_entry.keys()).issubset(WISH_GUIDE_ALLOWED_KEYS):
        return None

    headline = raw_entry.get("headline")
    if (
        not isinstance(headline, str)
        or not headline.strip()
        or len(headline.strip()) > 120
        or not _is_privacy_clean_str(headline)
    ):
        return None

    clean: dict[str, Any] = {"headline": headline.strip()}
    for sk, max_len in (("wish_name", 24), ("short", 48)):
        if sk in raw_entry and raw_entry[sk] is not None:
            sv = raw_entry[sk]
            if not isinstance(sv, str) or len(sv.strip()) > max_len or not _is_privacy_clean_str(sv):
                return None
            clean[sk] = sv.strip()

    if "trigger_views" in raw_entry and raw_entry["trigger_views"] is not None:
        tvs = raw_entry["trigger_views"]
        if not isinstance(tvs, list) or len(tvs) > 16:
            return None
        clean_tvs: list[str] = []
        for tv in tvs:
            if (
                not isinstance(tv, str)
                or not tv.strip()
                or len(tv.strip()) > 64
                or not _is_privacy_clean_str(tv)
            ):
                return None
            clean_tvs.append(tv.strip())
        clean["trigger_views"] = clean_tvs

    return id_str, clean


def _validate_single_skill_override_entry(raw_id: Any, raw_entry: Any) -> Optional[tuple[str, dict[str, Any]]]:
    """逐条校验云端 Data Pack `skill_overrides` 技能热更补丁/热补新卡条目（与 Worker 100% 对齐）。"""
    id_str = str(raw_id or "").strip()
    if not _POS_INT_STR_RE.match(id_str):
        return None
    if not isinstance(raw_entry, dict) or not raw_entry:
        return None
    if not set(raw_entry.keys()).issubset(SKILL_OVERLAY_ALLOWED_KEYS):
        return None

    clean: dict[str, Any] = {}
    if "name" in raw_entry and raw_entry["name"] is not None:
        nv = raw_entry["name"]
        if not isinstance(nv, str) or not nv.strip() or len(nv.strip()) > 24 or not _is_privacy_clean_str(nv):
            return None
        clean["name"] = nv.strip()
    if "rarity" in raw_entry and raw_entry["rarity"] is not None:
        rv = raw_entry["rarity"]
        if not isinstance(rv, str) or rv not in SKILL_OVERLAY_RARITIES:
            return None
        clean["rarity"] = rv
    if "quality" in raw_entry and raw_entry["quality"] is not None:
        qv = raw_entry["quality"]
        if not _is_strict_int(qv) or not (1 <= qv <= 4):
            return None
        clean["quality"] = int(qv)
    if "role_tag" in raw_entry and raw_entry["role_tag"] is not None:
        rt = raw_entry["role_tag"]
        if not isinstance(rt, str) or rt not in SKILL_OVERLAY_ROLE_TAGS:
            return None
        clean["role_tag"] = rt
    for sk, max_len in (("desc", 240), ("short_desc", 120), ("notes", 120)):
        if sk in raw_entry and raw_entry[sk] is not None:
            sv = raw_entry[sk]
            if not isinstance(sv, str) or len(sv.strip()) > max_len or not _is_privacy_clean_str(sv):
                return None
            clean[sk] = sv.strip()
    for bk in ("is_action_card", "disable_mismatch"):
        if bk in raw_entry and raw_entry[bk] is not None:
            if not isinstance(raw_entry[bk], bool):
                return None
            clean[bk] = bool(raw_entry[bk])
    for st_k in ("card_style", "preferred_style"):
        if st_k in raw_entry and raw_entry[st_k] is not None:
            sv = raw_entry[st_k]
            if not isinstance(sv, str) or sv not in SKILL_OVERLAY_STYLES:
                return None
            clean[st_k] = sv
    for lk, allowed_set, max_n in (
        ("preferred_roles", SKILL_OVERLAY_DUTY_ROLES, 4),
        ("required_positions", SKILL_OVERLAY_POSITIONS, 5),
        ("bonus_positions", SKILL_OVERLAY_POSITIONS, 5),
        ("preferred_attrs", SKILL_OVERLAY_ATTRS, 6),
        ("shot_actions", SKILL_OVERLAY_SHOT_ACTIONS, 5),
    ):
        if lk in raw_entry and raw_entry[lk] is not None:
            lv = raw_entry[lk]
            if not isinstance(lv, list) or len(lv) > max_n:
                return None
            dedup_l: list[str] = []
            for elem in lv:
                if not isinstance(elem, str) or elem not in allowed_set:
                    return None
                if elem not in dedup_l:
                    dedup_l.append(elem)
            clean[lk] = dedup_l
    if "action_attr_weights" in raw_entry and raw_entry["action_attr_weights"] is not None:
        aw = raw_entry["action_attr_weights"]
        if not isinstance(aw, dict) or not (1 <= len(aw) <= 6):
            return None
        clean_aw: dict[str, int] = {}
        for ak, av in aw.items():
            if not isinstance(ak, str) or ak not in SKILL_OVERLAY_ATTRS:
                return None
            if not _is_strict_int(av) or not (1 <= av <= 200):
                return None
            clean_aw[ak] = int(av)
        clean["action_attr_weights"] = clean_aw
    if "skill_trigger_domain" in raw_entry and raw_entry["skill_trigger_domain"] is not None:
        dv = raw_entry["skill_trigger_domain"]
        if not isinstance(dv, str) or dv not in SKILL_OVERLAY_DOMAINS:
            return None
        clean["skill_trigger_domain"] = dv
    if "stance_zone" in raw_entry and raw_entry["stance_zone"] is not None:
        zv = raw_entry["stance_zone"]
        if not isinstance(zv, str) or zv not in SKILL_OVERLAY_STANCE_ZONES:
            return None
        clean["stance_zone"] = zv
    for ik in ("rank", "pt_cost"):
        if ik in raw_entry and raw_entry[ik] is not None:
            iv = raw_entry[ik]
            if not _is_strict_int(iv) or not (0 <= iv <= 200):
                return None
            clean[ik] = int(iv)

    if not clean:
        return None
    return id_str, clean


def _validate_verified_overrides(raw_overrides: Any) -> tuple[dict[str, Any], int]:
    """
    逐条校验管理员勘误热修通道 `verified_overrides`：
    - 允许分桶：`store_items`、`gasha_specs`、`event_choices`、`wish_tasks`；
    - 每条必须声明合法 `max_client_version`，主体复用对应主表物理护栏校验；
    - 单条非法跳过计入 skipped，绝不导致整包失效。
    """
    if not isinstance(raw_overrides, dict):
        return {}, (1 if raw_overrides is not None else 0)
    clean_ov: dict[str, Any] = {}
    skipped = 0

    for b_name, b_val in raw_overrides.items():
        if b_name not in VERIFIED_OVERRIDE_BUCKETS:
            skipped += 1
            continue
        if not isinstance(b_val, dict):
            skipped += 1
            continue
        if b_name in ("store_items", "gasha_specs"):
            clean_sub: dict[str, dict[str, dict]] = {}
            for fam, fam_dict in b_val.items():
                if fam not in ("blizzard", "ch5") or not isinstance(fam_dict, dict):
                    skipped += 1
                    continue
                fam_clean: dict[str, dict] = {}
                for raw_id, raw_entry in fam_dict.items():
                    if len(fam_clean) >= MAX_VERIFIED_OVERRIDES_PER_BUCKET:
                        skipped += 1
                        continue
                    if not isinstance(raw_entry, dict):
                        skipped += 1
                        continue
                    max_ver_raw = raw_entry.get("max_client_version")
                    if not isinstance(max_ver_raw, str) or not _APP_VERSION_RE.match(max_ver_raw.strip()):
                        skipped += 1
                        continue
                    body = {k: v for k, v in raw_entry.items() if k != "max_client_version"}
                    if b_name == "store_items":
                        res = _validate_single_store_overlay_entry(raw_id, body)
                    else:
                        res = _validate_single_gasha_spec_entry(raw_id, body, chapter_family=fam)
                    if res is None:
                        skipped += 1
                        continue
                    id_s, entry_clean = res
                    entry_clean["max_client_version"] = _normalize_app_version(max_ver_raw)
                    fam_clean[id_s] = entry_clean
                if fam_clean:
                    clean_sub[fam] = fam_clean
            if clean_sub:
                clean_ov[b_name] = clean_sub
        else:
            flat_clean: dict[str, dict] = {}
            for raw_id, raw_entry in b_val.items():
                if len(flat_clean) >= MAX_VERIFIED_OVERRIDES_PER_BUCKET:
                    skipped += 1
                    continue
                if not isinstance(raw_entry, dict):
                    skipped += 1
                    continue
                max_ver_raw = raw_entry.get("max_client_version")
                if not isinstance(max_ver_raw, str) or not _APP_VERSION_RE.match(max_ver_raw.strip()):
                    skipped += 1
                    continue
                body = {k: v for k, v in raw_entry.items() if k != "max_client_version"}
                if b_name == "event_choices":
                    res = _validate_single_event_choice_entry(raw_id, body)
                else:
                    res = _validate_single_wish_task_entry(raw_id, body)
                if res is None:
                    skipped += 1
                    continue
                id_s, entry_clean = res
                entry_clean["max_client_version"] = _normalize_app_version(max_ver_raw)
                flat_clean[id_s] = entry_clean
            if flat_clean:
                clean_ov[b_name] = flat_clean

    return clean_ov, skipped


def validate_and_sanitize_overlay(raw: Any) -> tuple[Optional[dict], dict]:
    """
    全量校验并清洗统一 Data Pack (`overlay.json`，保持 `schema == 1` 零破坏兼容)：
    - 整包体积 <= 256 KB，必含 `schema == 1`、`dict_version`、`sha256` 且 canonical SHA-256 严格吻合；
    - 顶层未知字段（未来扩展字段）在 SHA-256 校验通过后静默忽略，不报错；
    - 逐条白名单校验 `store_items`、`blizzard_gashapon`、`gasha_specs`、`event_choices`、
      `wish_tasks`、`wish_guides`、`verified_overrides` 与 `sig`，单条非法仅跳过并累计 `skipped_items`，
      绝不崩溃、绝不整包抛弃。
    返回 `(sanitized_overlay_or_None, stats_dict)`。
    """
    stats: dict[str, Any] = {
        "ok": False,
        "reason": "unknown",
        "dict_version": "",
        "sha256": "",
        "ingest_enabled": True,
        "accepted_store_blizzard": 0,
        "accepted_store_ch5": 0,
        "accepted_gasha": 0,
        "accepted_gasha_specs_blizzard": 0,
        "accepted_gasha_specs_ch5": 0,
        "accepted_event_choices": 0,
        "accepted_wish_tasks": 0,
        "accepted_wish_guides": 0,
        "accepted_verified_overrides": 0,
        "skipped_items": 0,
    }
    try:
        if not isinstance(raw, dict):
            stats["reason"] = "not_a_dict"
            return None, stats

        try:
            encoded = json.dumps(raw, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        except Exception:
            stats["reason"] = "not_json_serializable"
            return None, stats
        if len(encoded) > MAX_OVERLAY_BYTES:
            stats["reason"] = "too_large"
            return None, stats

        schema = raw.get("schema")
        if not _is_strict_int(schema) or schema != OVERLAY_SCHEMA_VERSION:
            stats["reason"] = "invalid_schema"
            return None, stats

        dict_version = raw.get("dict_version")
        if not isinstance(dict_version, str) or not _DICT_VERSION_RE.match(dict_version):
            stats["reason"] = "invalid_dict_version"
            return None, stats

        raw_sha = raw.get("sha256")
        if not isinstance(raw_sha, str) or not _SHA256_HEX_RE.match(raw_sha):
            stats["reason"] = "invalid_sha256_format"
            return None, stats

        # SHA-256 必须按原始去 sha256 后的完整字典执行（兼容旧包与未来未知顶层字段）
        computed_sha = compute_overlay_sha256(raw)
        if computed_sha != raw_sha:
            stats["reason"] = "sha256_mismatch"
            return None, stats

        ingest_enabled = raw.get("ingest_enabled", True)
        if not isinstance(ingest_enabled, bool):
            stats["reason"] = "invalid_ingest_enabled"
            return None, stats

        min_cli = raw.get("min_client_version", "0.32.0")
        if not isinstance(min_cli, str) or not _APP_VERSION_RE.match(min_cli.strip()):
            min_cli = "0.32.0"
        else:
            min_cli = _normalize_app_version(min_cli)

        published_at = raw.get("published_at", "")
        if not isinstance(published_at, str):
            published_at = ""
        notes = raw.get("notes", "")
        if not isinstance(notes, str):
            notes = ""

        raw_sig = raw.get("sig", "")
        if raw_sig is None:
            clean_sig = ""
        elif isinstance(raw_sig, str) and _SIG_STR_RE.match(raw_sig):
            clean_sig = raw_sig
        else:
            stats["reason"] = "invalid_sig"
            return None, stats

        raw_store = raw.get("store_items")
        if raw_store is None:
            raw_store = {}
        elif not isinstance(raw_store, dict):
            stats["reason"] = "invalid_store_items"
            return None, stats

        raw_gasha = raw.get("blizzard_gashapon")
        if raw_gasha is None:
            raw_gasha = {}
        elif not isinstance(raw_gasha, dict):
            stats["reason"] = "invalid_blizzard_gashapon"
            return None, stats

        clean_store: dict[str, dict[str, dict]] = {"blizzard": {}, "ch5": {}}
        skipped = 0
        for fam in ("blizzard", "ch5", "other"):
            bucket = raw_store.get(fam)
            if bucket is None:
                continue
            if not isinstance(bucket, dict):
                skipped += 1
                continue
            target_bucket = clean_store.setdefault(fam, {}) if fam in ("blizzard", "ch5") else {}
            for raw_id, raw_entry in bucket.items():
                res = _validate_single_store_overlay_entry(raw_id, raw_entry)
                if res is None:
                    skipped += 1
                    continue
                id_s, entry_clean = res
                target_bucket[id_s] = entry_clean
            if fam == "other" and target_bucket:
                clean_store["other"] = target_bucket

        clean_gasha: dict[str, dict] = {}
        for raw_id, raw_entry in raw_gasha.items():
            res = _validate_single_gasha_overlay_entry(raw_id, raw_entry)
            if res is None:
                skipped += 1
                continue
            id_s, entry_clean = res
            clean_gasha[id_s] = entry_clean

        # 统一 Data Pack 扩展块：gasha_specs / event_choices / wish_tasks / wish_guides / verified_overrides
        clean_gasha_specs: dict[str, dict[str, dict]] = {"blizzard": {}, "ch5": {}}
        raw_gasha_specs = raw.get("gasha_specs")
        if raw_gasha_specs is not None:
            if not isinstance(raw_gasha_specs, dict):
                skipped += 1
            else:
                for fam in ("blizzard", "ch5", "other"):
                    bucket = raw_gasha_specs.get(fam)
                    if bucket is None:
                        continue
                    if not isinstance(bucket, dict):
                        skipped += 1
                        continue
                    target_bucket = clean_gasha_specs.setdefault(fam, {}) if fam in ("blizzard", "ch5") else {}
                    for raw_id, raw_entry in bucket.items():
                        res = _validate_single_gasha_spec_entry(raw_id, raw_entry, chapter_family=fam)
                        if res is None:
                            skipped += 1
                            continue
                        id_s, entry_clean = res
                        target_bucket[id_s] = entry_clean
                    if fam == "other" and target_bucket:
                        clean_gasha_specs["other"] = target_bucket

        clean_event_choices: dict[str, dict] = {}
        raw_event_choices = raw.get("event_choices")
        if raw_event_choices is not None:
            if not isinstance(raw_event_choices, dict):
                skipped += 1
            else:
                for raw_id, raw_entry in raw_event_choices.items():
                    if len(clean_event_choices) >= MAX_EVENT_CHOICES_ENTRIES:
                        skipped += 1
                        continue
                    res = _validate_single_event_choice_entry(raw_id, raw_entry)
                    if res is None:
                        skipped += 1
                        continue
                    id_s, entry_clean = res
                    clean_event_choices[id_s] = entry_clean

        clean_wish_tasks: dict[str, dict] = {}
        raw_wish_tasks = raw.get("wish_tasks")
        if raw_wish_tasks is not None:
            if not isinstance(raw_wish_tasks, dict):
                skipped += 1
            else:
                for raw_id, raw_entry in raw_wish_tasks.items():
                    if len(clean_wish_tasks) >= MAX_WISH_TASKS_ENTRIES:
                        skipped += 1
                        continue
                    res = _validate_single_wish_task_entry(raw_id, raw_entry)
                    if res is None:
                        skipped += 1
                        continue
                    id_s, entry_clean = res
                    clean_wish_tasks[id_s] = entry_clean

        clean_wish_guides: dict[str, dict] = {}
        raw_wish_guides = raw.get("wish_guides")
        if raw_wish_guides is not None:
            if not isinstance(raw_wish_guides, dict):
                skipped += 1
            else:
                for raw_id, raw_entry in raw_wish_guides.items():
                    if len(clean_wish_guides) >= MAX_WISH_GUIDES_ENTRIES:
                        skipped += 1
                        continue
                    res = _validate_single_wish_guide_entry(raw_id, raw_entry)
                    if res is None:
                        skipped += 1
                        continue
                    id_s, entry_clean = res
                    clean_wish_guides[id_s] = entry_clean

        clean_skill_overrides: dict[str, dict] = {}
        raw_skill_overrides = raw.get("skill_overrides")
        if raw_skill_overrides is not None:
            if not isinstance(raw_skill_overrides, dict):
                skipped += 1
            else:
                for raw_id, raw_entry in raw_skill_overrides.items():
                    if len(clean_skill_overrides) >= MAX_SKILL_OVERRIDES_ENTRIES:
                        skipped += 1
                        continue
                    res = _validate_single_skill_override_entry(raw_id, raw_entry)
                    if res is None:
                        skipped += 1
                        continue
                    id_s, entry_clean = res
                    clean_skill_overrides[id_s] = entry_clean

        clean_verified_overrides, ov_skipped = _validate_verified_overrides(raw.get("verified_overrides"))
        skipped += ov_skipped
        ov_entry_count = 0
        for b_name, b_val in clean_verified_overrides.items():
            if b_name in ("store_items", "gasha_specs") and isinstance(b_val, dict):
                for fam_d in b_val.values():
                    if isinstance(fam_d, dict):
                        ov_entry_count += len(fam_d)
            elif isinstance(b_val, dict):
                ov_entry_count += len(b_val)

        sanitized = {
            "schema": OVERLAY_SCHEMA_VERSION,
            "dict_version": dict_version,
            "ingest_enabled": ingest_enabled,
            "min_client_version": min_cli,
            "published_at": published_at[:64],
            "notes": notes[:240],
            "sig": clean_sig,
            "store_items": clean_store,
            "blizzard_gashapon": clean_gasha,
            "gasha_specs": clean_gasha_specs,
            "event_choices": clean_event_choices,
            "wish_tasks": clean_wish_tasks,
            "wish_guides": clean_wish_guides,
            "skill_overrides": clean_skill_overrides,
            "verified_overrides": clean_verified_overrides,
            "sha256": raw_sha,
        }
        stats.update({
            "ok": True,
            "reason": "ok",
            "dict_version": dict_version,
            "sha256": raw_sha,
            "ingest_enabled": ingest_enabled,
            "min_client_version": min_cli,
            "accepted_store_blizzard": len(clean_store["blizzard"]),
            "accepted_store_ch5": len(clean_store["ch5"]),
            "accepted_gasha": len(clean_gasha),
            "accepted_gasha_specs_blizzard": len(clean_gasha_specs["blizzard"]),
            "accepted_gasha_specs_ch5": len(clean_gasha_specs["ch5"]),
            "accepted_event_choices": len(clean_event_choices),
            "accepted_wish_tasks": len(clean_wish_tasks),
            "accepted_wish_guides": len(clean_wish_guides),
            "accepted_skill_overrides": len(clean_skill_overrides),
            "accepted_verified_overrides": ov_entry_count,
            "skipped_items": skipped,
        })
        return sanitized, stats
    except Exception:
        stats["reason"] = "unexpected_error"
        return None, stats


# =====================================================================
# 内存只读 Overlay 快照 & 落盘/拉取
# =====================================================================

_OVERLAY_LOCK = threading.RLock()
_OVERLAY_MEM: Optional[dict] = None
_OVERLAY_MEM_PATH: Optional[str] = None
_OVERLAY_MEM_SOURCE: str = "empty"
_OVERLAY_LAST_REFRESH_TS: float = 0.0
_OVERLAY_LAST_RESULT: dict[str, Any] = {}


def reset_overlay_cache() -> None:
    """清空进程内 overlay 只读快照缓存（主要用于单元测试隔离）。"""
    global _OVERLAY_MEM, _OVERLAY_MEM_PATH, _OVERLAY_MEM_SOURCE, _OVERLAY_LAST_REFRESH_TS, _OVERLAY_LAST_RESULT
    with _OVERLAY_LOCK:
        _OVERLAY_MEM = None
        _OVERLAY_MEM_PATH = None
        _OVERLAY_MEM_SOURCE = "empty"
        _OVERLAY_LAST_REFRESH_TS = 0.0
        _OVERLAY_LAST_RESULT = {}


def _sync_kill_switch_from_overlay(overlay: Optional[dict]) -> None:
    if not isinstance(overlay, dict):
        return
    try:
        obs = get_observer()
        ingest_en = bool(overlay.get("ingest_enabled", True))
        obs.set_remote_ingest_enabled(ingest_en)
        min_ver = str(overlay.get("min_client_version") or "").strip()
        if min_ver and _is_version_older(get_current_app_version(), min_ver):
            obs.set_version_too_old(True)
        else:
            obs.set_version_too_old(False)
    except Exception:
        pass


def load_cached_overlay(cache_path: Optional[str] = None) -> dict:
    """
    安全加载本机缓存的 overlay JSON，并刷新内存只读快照：
    - 若文件不存在、超 256 KB、坏 JSON 或 sha256 校验失败，绝不崩溃、绝不覆盖坏文件；
      优先保留内存中最近有效快照，否则返回合法空叠加层。
    """
    global _OVERLAY_MEM, _OVERLAY_MEM_PATH, _OVERLAY_MEM_SOURCE
    target = _resolve_overlay_cache_path(cache_path)
    with _OVERLAY_LOCK:
        try:
            if not target or not os.path.isfile(target):
                if _OVERLAY_MEM is None or _OVERLAY_MEM_PATH != target:
                    _OVERLAY_MEM = build_empty_overlay()
                    _OVERLAY_MEM_PATH = target
                    _OVERLAY_MEM_SOURCE = "empty"
                return copy.deepcopy(_OVERLAY_MEM)

            try:
                if os.path.getsize(target) > MAX_OVERLAY_BYTES:
                    raise ValueError("overlay cache exceeds MAX_OVERLAY_BYTES")
            except OSError:
                raise

            raw_obj, status = storage_io.read_json_safe(target, default=None, locked=True)
            if status != "ok" or not isinstance(raw_obj, dict):
                raise ValueError(f"overlay cache read status={status}")

            sanitized, _stats = validate_and_sanitize_overlay(raw_obj)
            if sanitized is None:
                raise ValueError("overlay cache validation failed")

            _OVERLAY_MEM = sanitized
            _OVERLAY_MEM_PATH = target
            _OVERLAY_MEM_SOURCE = "disk_cache"
            _sync_kill_switch_from_overlay(sanitized)
            return copy.deepcopy(sanitized)
        except Exception:
            if _OVERLAY_MEM is not None and _OVERLAY_MEM_PATH == target:
                return copy.deepcopy(_OVERLAY_MEM)
            empty = build_empty_overlay()
            _OVERLAY_MEM = empty
            _OVERLAY_MEM_PATH = target
            _OVERLAY_MEM_SOURCE = "empty"
            return copy.deepcopy(empty)


def _get_overlay_snapshot_fast() -> dict:
    """热路径免拷贝读取内存只读快照；若路径变化或尚未加载则惰性加载一次。"""
    target = _resolve_overlay_cache_path()
    with _OVERLAY_LOCK:
        if _OVERLAY_MEM is not None and _OVERLAY_MEM_PATH == target:
            return _OVERLAY_MEM
    load_cached_overlay(target)
    with _OVERLAY_LOCK:
        return _OVERLAY_MEM if _OVERLAY_MEM is not None else build_empty_overlay()


def get_overlay_status() -> dict:
    """返回当前公共词典叠加层的状态摘要（供启动器设置页与诊断面板展示）。"""
    snap = _get_overlay_snapshot_fast()
    with _OVERLAY_LOCK:
        store_items = snap.get("store_items") or {}
        blz_store = store_items.get("blizzard") or {}
        ch5_store = store_items.get("ch5") or {}
        blz_gasha = snap.get("blizzard_gashapon") or {}
        gasha_specs = snap.get("gasha_specs") or {}
        blz_gasha_specs = gasha_specs.get("blizzard") or {}
        ch5_gasha_specs = gasha_specs.get("ch5") or {}
        event_choices = snap.get("event_choices") or {}
        wish_tasks = snap.get("wish_tasks") or {}
        wish_guides = snap.get("wish_guides") or {}
        skill_overrides = snap.get("skill_overrides") or {}
        verified_overrides = snap.get("verified_overrides") or {}
        obs = get_observer()
        return {
            "schema": int(snap.get("schema", OVERLAY_SCHEMA_VERSION)),
            "dict_version": str(snap.get("dict_version", "0")),
            "sha256": str(snap.get("sha256", "")),
            "ingest_enabled": bool(snap.get("ingest_enabled", True)),
            "ingest_paused": bool(obs.is_ingest_paused()),
            "min_client_version": str(snap.get("min_client_version", "0.32.0")),
            "published_at": str(snap.get("published_at", "")),
            "notes": str(snap.get("notes", "")),
            "store_blizzard_count": len(blz_store),
            "store_ch5_count": len(ch5_store),
            "gasha_count": len(blz_gasha),
            "gasha_specs_blizzard_count": len(blz_gasha_specs),
            "gasha_specs_ch5_count": len(ch5_gasha_specs),
            "event_choices_count": len(event_choices),
            "wish_tasks_count": len(wish_tasks),
            "wish_guides_count": len(wish_guides),
            "skill_overrides_count": len(skill_overrides),
            "verified_overrides_buckets": len(verified_overrides),
            "source": _OVERLAY_MEM_SOURCE,
            "last_refresh_ts": _OVERLAY_LAST_REFRESH_TS,
            "last_refresh_result": dict(_OVERLAY_LAST_RESULT),
        }


def _http_fetch_bytes(
    req: urllib.request.Request,
    *,
    timeout: float = HTTP_TIMEOUT_SEC,
    max_bytes: Optional[int] = None,
    opener: Optional[Callable[..., Any]] = None,
    is_get: bool = True,
) -> tuple[int, Any, bytes]:
    """统一执行 HTTP 请求，支持单测注入 `opener` 隔离外网。"""
    if callable(opener):
        resp = opener(req, timeout=timeout)
        # 兼容上下文管理器与轻量模拟响应对象
        if hasattr(resp, "__enter__") and hasattr(resp, "__exit__"):
            with resp as r:
                status = int(getattr(r, "status", getattr(r, "code", 200)) or 200)
                headers = getattr(r, "headers", None)
                body = r.read(max_bytes + 1) if max_bytes is not None else r.read()
        else:
            status = int(getattr(resp, "status", getattr(resp, "code", 200)) or 200)
            headers = getattr(resp, "headers", None)
            body = resp.read(max_bytes + 1) if max_bytes is not None else resp.read()
        if isinstance(body, str):
            body = body.encode("utf-8")
        if max_bytes is not None and len(body) > max_bytes:
            raise ValueError(f"response exceeds max_bytes ({max_bytes})")
        return status, headers, bytes(body)

    if is_get:
        return pc.fetch_url_resilient(
            req,
            timeout=timeout,
            max_attempts=2,
            connect_timeout=min(4.0, timeout),
            max_bytes=max_bytes,
            retry_on_read_timeout=False,
        )

    with pc.open_url_resilient(
        req,
        timeout=timeout,
        max_attempts=1,
        connect_timeout=min(4.0, timeout),
        retry_on_read_timeout=False,
    ) as resp:
        status = int(getattr(resp, "status", getattr(resp, "code", 200)) or 200)
        headers = getattr(resp, "headers", None)
        body = resp.read(max_bytes + 1) if max_bytes is not None else resp.read()
        if max_bytes is not None and len(body) > max_bytes:
            raise ValueError(f"response exceeds max_bytes ({max_bytes})")
        return status, headers, bytes(body)


def refresh_overlay_sync(
    force: bool = False,
    hud_config: Optional[dict] = None,
    opener: Optional[Callable[..., Any]] = None,
    *,
    base_url: Optional[str] = None,
    cache_path: Optional[str] = None,
    min_interval_sec: float = DEFAULT_OVERLAY_REFRESH_INTERVAL_SEC,
) -> dict:
    """
    同步拉取只读公共词典 `GET /api/dict/overlay.json`：
    - 受 `crowd_dict_pull_enabled` 开关控制（默认开，纯只读零上报）；
    - 支持 `ETag / If-None-Match -> 304`；
    - 严格校验 <= 256 KB + canonical SHA-256 + 逐条白名单；
    - 校验失败或网络异常时保留原缓存、绝不抛异常。
    """
    global _OVERLAY_MEM, _OVERLAY_MEM_PATH, _OVERLAY_MEM_SOURCE, _OVERLAY_LAST_REFRESH_TS, _OVERLAY_LAST_RESULT
    target = _resolve_overlay_cache_path(cache_path)
    try:
        cfg = hud_config if isinstance(hud_config, dict) else cc.load_hud_config()
        if not force and not bool(cfg.get("crowd_dict_pull_enabled", True)):
            return {"ok": True, "skipped": True, "reason": "pull_disabled"}

        now_ts = time.time()
        with _OVERLAY_LOCK:
            if (
                not force
                and _OVERLAY_LAST_REFRESH_TS > 0
                and (now_ts - _OVERLAY_LAST_REFRESH_TS) < max(0.0, float(min_interval_sec))
                and _OVERLAY_MEM_PATH == target
            ):
                return {
                    "ok": True,
                    "skipped": True,
                    "reason": "throttled",
                    "dict_version": str((_OVERLAY_MEM or {}).get("dict_version", "0")),
                }

        worker_url = (base_url if base_url is not None else get_default_worker_base_url()).strip().rstrip("/")
        if not worker_url:
            return {"ok": False, "skipped": True, "reason": "no_worker_url"}

        cur_snap = load_cached_overlay(target)
        headers = {
            "Accept": "application/json",
            "User-Agent": f"HoopCoach/{get_current_app_version()}",
        }
        cur_sha = str(cur_snap.get("sha256") or "")
        if _OVERLAY_MEM_SOURCE != "empty" and _SHA256_HEX_RE.match(cur_sha):
            headers["If-None-Match"] = f'"{cur_sha}"'

        url = f"{worker_url}/api/dict/overlay.json"
        req = urllib.request.Request(url, headers=headers, method="GET")

        try:
            status, _resp_headers, body = _http_fetch_bytes(
                req,
                timeout=HTTP_TIMEOUT_SEC,
                max_bytes=MAX_OVERLAY_BYTES,
                opener=opener,
                is_get=True,
            )
        except urllib.error.HTTPError as he:
            if int(getattr(he, "code", 0) or 0) == 304:
                res = {
                    "ok": True,
                    "not_modified": True,
                    "dict_version": str(cur_snap.get("dict_version", "0")),
                    "sha256": cur_sha,
                }
                with _OVERLAY_LOCK:
                    _OVERLAY_LAST_REFRESH_TS = time.time()
                    _OVERLAY_LAST_RESULT = dict(res)
                return res
            res = {"ok": False, "reason": f"http_{getattr(he, 'code', 'err')}", "kept_previous": True}
            with _OVERLAY_LOCK:
                _OVERLAY_LAST_RESULT = dict(res)
            return res

        if status == 304:
            res = {
                "ok": True,
                "not_modified": True,
                "dict_version": str(cur_snap.get("dict_version", "0")),
                "sha256": cur_sha,
            }
            with _OVERLAY_LOCK:
                _OVERLAY_LAST_REFRESH_TS = time.time()
                _OVERLAY_LAST_RESULT = dict(res)
            return res

        if status != 200:
            res = {"ok": False, "reason": f"http_{status}", "kept_previous": True}
            with _OVERLAY_LOCK:
                _OVERLAY_LAST_RESULT = dict(res)
            return res

        if len(body) > MAX_OVERLAY_BYTES:
            res = {"ok": False, "reason": "too_large", "kept_previous": True}
            with _OVERLAY_LOCK:
                _OVERLAY_LAST_RESULT = dict(res)
            return res

        try:
            raw_obj = json.loads(body.decode("utf-8"))
        except Exception:
            res = {"ok": False, "reason": "invalid_json", "kept_previous": True}
            with _OVERLAY_LOCK:
                _OVERLAY_LAST_RESULT = dict(res)
            return res

        sanitized, vstats = validate_and_sanitize_overlay(raw_obj)
        if sanitized is None:
            res = {
                "ok": False,
                "reason": str(vstats.get("reason", "validation_failed")),
                "kept_previous": True,
            }
            with _OVERLAY_LOCK:
                _OVERLAY_LAST_RESULT = dict(res)
            return res

        # 落盘原始已验签对象，保证下次从磁盘读回时 canonical sha256 与服务端 ETag 完全自洽；
        # 内存中仅保留严格白名单清洗后的 sanitized 只读快照！
        disk_saved = False
        try:
            storage_io.atomic_write_json(
                target,
                raw_obj,
                indent=None,
                ensure_ascii=False,
                sort_keys=True,
            )
            disk_saved = True
        except Exception:
            disk_saved = False

        with _OVERLAY_LOCK:
            _OVERLAY_MEM = sanitized
            _OVERLAY_MEM_PATH = target
            _OVERLAY_MEM_SOURCE = "network" if disk_saved else "network_mem_only"
            _OVERLAY_LAST_REFRESH_TS = time.time()
            res = {
                "ok": True,
                "updated": True,
                "disk_saved": disk_saved,
                "dict_version": sanitized["dict_version"],
                "sha256": sanitized["sha256"],
                "ingest_enabled": sanitized["ingest_enabled"],
                "skipped_items": int(vstats.get("skipped_items", 0)),
            }
            _OVERLAY_LAST_RESULT = dict(res)

        _sync_kill_switch_from_overlay(sanitized)
        return res
    except Exception:
        res = {"ok": False, "reason": "network_or_runtime_error", "kept_previous": True}
        with _OVERLAY_LOCK:
            _OVERLAY_LAST_RESULT = dict(res)
        return res


def refresh_overlay_async(
    force: bool = False,
    hud_config: Optional[dict] = None,
    on_done: Optional[Callable[[dict], None]] = None,
    *,
    base_url: Optional[str] = None,
    cache_path: Optional[str] = None,
) -> Optional[threading.Thread]:
    """后台守护线程异步刷新公共词典 overlay（不阻塞主线程/UI，异常完全隔离）。"""
    try:
        if not force and isinstance(hud_config, dict) and not bool(hud_config.get("crowd_dict_pull_enabled", True)):
            return None

        def _worker() -> None:
            result = refresh_overlay_sync(
                force=force,
                hud_config=hud_config,
                base_url=base_url,
                cache_path=cache_path,
            )
            if callable(on_done):
                try:
                    on_done(result)
                except Exception:
                    pass

        th = threading.Thread(target=_worker, name="crowd-dict-refresh", daemon=True)
        th.start()
        return th
    except Exception:
        return None


# =====================================================================
# 客户端硬锁查表 API（「只补未知、绝不覆写已知」）
# =====================================================================


def lookup_overlay_store_item(iid: int, chapter_family: str) -> Optional[dict]:
    """
    Layer 2 商店词典兜底查询（硬锁只补未知、绝不覆写已知）：
    - `chapter_family == "blizzard"` 且 `iid in BLIZZARD_STORE_ITEM_CATALOG` -> 必返 `None`；
    - `chapter_family == "ch5"` 且 `iid in STORE_ITEM_CATALOG` -> 必返 `None`；
    - 仅静态表未命中时查内存 overlay 快照，返回副本并打标 `"_from_crowd_overlay": True`；
    - 任何异常安全捕获返回 `None`。
    """
    try:
        iid_i = int(iid or 0)
        if iid_i <= 0:
            return None
        fam = str(chapter_family or "").strip().lower()
        if fam == "blizzard":
            if iid_i in cc.BLIZZARD_STORE_ITEM_CATALOG:
                return None
        elif fam == "ch5":
            if iid_i in cc.STORE_ITEM_CATALOG:
                return None
        elif fam == "other":
            pass
        else:
            return None

        snap = _get_overlay_snapshot_fast()
        bucket = (snap.get("store_items") or {}).get(fam)
        if not isinstance(bucket, dict):
            return None
        entry = bucket.get(str(iid_i))
        if not isinstance(entry, dict):
            return None
        out = copy.deepcopy(entry)
        out["_from_crowd_overlay"] = True
        return out
    except Exception:
        return None


def get_overlay_store_items_map(chapter_family: str) -> dict[int, dict]:
    """
    返回当前内存 overlay 中该剧本族所有「静态表未收录」商店商品副本 `{int(iid): meta}`：
    - 严守硬锁「只补未知、绝不覆写已知」：任何已在静态目录中的 `iid` 必被剔除；
    - 供 `hud_badges` 通过单向注册回调查询（零反向 import）；任何异常安全返回空字典。
    """
    try:
        fam = str(chapter_family or "").strip().lower()
        if fam == "blizzard":
            static_cat = cc.BLIZZARD_STORE_ITEM_CATALOG
        elif fam == "ch5":
            static_cat = cc.STORE_ITEM_CATALOG
        elif fam == "other":
            static_cat = {}
        else:
            return {}

        snap = _get_overlay_snapshot_fast()
        bucket = (snap.get("store_items") or {}).get(fam)
        if not isinstance(bucket, dict) or not bucket:
            return {}
        out: dict[int, dict] = {}
        for k, entry in bucket.items():
            try:
                iid_i = int(k)
            except (TypeError, ValueError):
                continue
            if iid_i <= 0 or iid_i in static_cat or not isinstance(entry, dict):
                continue
            cp = copy.deepcopy(entry)
            cp["_from_crowd_overlay"] = True
            out[iid_i] = cp
        return out
    except Exception:
        return {}


def lookup_overlay_blizzard_gasha(
    cid: int,
    trans_id_list: Any = None,
) -> Optional[tuple[int, int, dict]]:
    """
    Layer 2 雪原 30xxx 扭蛋词典兜底查询（硬锁只补未知、绝不覆写已知）：
    - 先查 `resolve_blizzard_gashapon_base_and_tier(cid, trans_id_list=trans_id_list)`，
      若静态表已命中（`base is not None`）直接返回 `None`；
    - 仅静态未命中时查内存 overlay 的 `blizzard_gashapon`（优先直查 `str(cid)`，次查
      `trans_id_list[0]` 并推算 `upgrade_tier = min(2, len(trans_id_list) - 1)`）；
    - 二次核验 `base_cfg_id in GASHAPON_CFG_NOTES` 与 `upgrade_tier in (0, 1, 2)`；
    - 任何异常安全捕获返回 `None`。
    """
    try:
        cid_i = int(cid or 0)
        if not (30000 <= cid_i <= 39999):
            return None

        static_base, _static_tier = cc.resolve_blizzard_gashapon_base_and_tier(
            cid_i, trans_id_list=trans_id_list
        )
        if static_base is not None:
            return None

        snap = _get_overlay_snapshot_fast()
        gasha_map = snap.get("blizzard_gashapon")
        if not isinstance(gasha_map, dict) or not gasha_map:
            return None

        # 1. 优先直查 str(cid)
        direct = gasha_map.get(str(cid_i))
        if isinstance(direct, dict):
            base_id = direct.get("base_cfg_id")
            upg_tier = direct.get("upgrade_tier", 0)
            if (
                _is_strict_int(base_id)
                and base_id in cc.GASHAPON_CFG_NOTES
                and _is_strict_int(upg_tier)
                and upg_tier in (0, 1, 2)
            ):
                meta = copy.deepcopy(direct)
                meta["_from_crowd_overlay"] = True
                return base_id, upg_tier, meta

        # 2. 次查 trans_id_list[0] 并推算升阶
        if isinstance(trans_id_list, (list, tuple)) and len(trans_id_list) >= 2:
            try:
                root_cid = int(trans_id_list[0] or 0)
            except (TypeError, ValueError):
                root_cid = 0
            if 30000 <= root_cid <= 39999 and root_cid != cid_i:
                root_entry = gasha_map.get(str(root_cid))
                if isinstance(root_entry, dict):
                    base_id = root_entry.get("base_cfg_id")
                    root_tier = root_entry.get("upgrade_tier", 0)
                    if (
                        _is_strict_int(base_id)
                        and base_id in cc.GASHAPON_CFG_NOTES
                        and _is_strict_int(root_tier)
                        and root_tier in (0, 1, 2)
                    ):
                        inferred_tier = min(2, max(len(trans_id_list) - 1, root_tier + len(trans_id_list) - 1))
                        meta = copy.deepcopy(root_entry)
                        meta["upgrade_tier"] = inferred_tier
                        meta["_from_crowd_overlay"] = True
                        return base_id, inferred_tier, meta

        return None
    except Exception:
        return None


def _is_version_lte(app_ver: str, max_ver: str) -> bool:
    cur = _parse_semver_core(app_ver)
    lim = _parse_semver_core(max_ver)
    if cur is None or lim is None:
        return False
    return cur <= lim


def lookup_verified_override(
    bucket: str,
    item_id: int,
    chapter_family: str = "",
    *,
    app_version: Optional[str] = None,
) -> Optional[dict]:
    """
    管理员签发静态表勘误热修查询（`verified_overrides`）：
    - 仅当条目存在且 `current_app_version <= entry["max_client_version"]` 时才生效；
    - 返回剔除 `max_client_version` 后的条目副本并标记 `_from_verified_override=True`。
    """
    try:
        if bucket not in VERIFIED_OVERRIDE_BUCKETS:
            return None
        iid = int(item_id or 0)
        if iid <= 0:
            return None
        snap = _get_overlay_snapshot_fast()
        ov_root = snap.get("verified_overrides")
        if not isinstance(ov_root, dict) or not ov_root:
            return None
        sub = ov_root.get(bucket)
        if not isinstance(sub, dict) or not sub:
            return None
        if bucket in ("store_items", "gasha_specs"):
            fam = str(chapter_family or "").strip().lower()
            fam_map = sub.get(fam)
            if not isinstance(fam_map, dict):
                return None
            entry = fam_map.get(str(iid))
        else:
            entry = sub.get(str(iid))
        if not isinstance(entry, dict):
            return None
        max_ver = str(entry.get("max_client_version") or "").strip()
        cur_ver = _normalize_app_version(app_version) if app_version else get_current_app_version()
        if not max_ver or not _is_version_lte(cur_ver, max_ver):
            return None
        out = copy.deepcopy(entry)
        out.pop("max_client_version", None)
        out["_from_crowd_overlay"] = True
        out["_from_verified_override"] = True
        return out
    except Exception:
        return None


def lookup_overlay_gasha_spec(
    cid: int,
    chapter_family: str = "blizzard",
    trans_id_list: Any = None,
) -> Optional[dict]:
    """
    Layer 2b 自描述扭蛋规格查询（硬锁只补未知、绝不覆写静态表；精确 `cfg_id` 优先）：
    - `blizzard`：若静态实锤表 `resolve_blizzard_gashapon_base_and_tier` 已命中，必返 `None`；
    - `ch5`：若 `cid in GASHAPON_CFG_NOTES`，必返 `None`；
    - 优先直查 `gasha_specs[fam][str(cid)]`（返回 `_spec_exact_match=True`, `_spec_fallback_tier=False`）；
    - 仅精确 `cfg_id` 未收录时，才回退查 `trans_id_list[0]`（0 阶母条目），推导 `upgrade_tier`
      并标记 `_spec_exact_match=False`, `_spec_fallback_tier=True`。
    """
    try:
        cid_i = int(cid or 0)
        fam = str(chapter_family or "").strip().lower()
        if fam == "blizzard":
            if not (30000 <= cid_i <= 39999):
                return None
            static_base, _static_tier = cc.resolve_blizzard_gashapon_base_and_tier(
                cid_i, trans_id_list=trans_id_list
            )
            if static_base is not None:
                return None
        elif fam == "ch5":
            if cid_i <= 0 or cid_i in cc.GASHAPON_CFG_NOTES:
                return None
        elif fam == "other":
            if cid_i <= 0:
                return None
        else:
            return None

        snap = _get_overlay_snapshot_fast()
        specs_root = snap.get("gasha_specs")
        if not isinstance(specs_root, dict):
            return None
        bucket = specs_root.get(fam)
        if not isinstance(bucket, dict) or not bucket:
            return None

        # 1. 精确 cfg_id 优先命中（完整表达 1/2 阶精确数值与结构变化）
        direct = bucket.get(str(cid_i))
        if isinstance(direct, dict):
            out = copy.deepcopy(direct)
            out["_from_crowd_overlay"] = True
            out["_spec_exact_match"] = True
            out["_spec_fallback_tier"] = False
            return out

        # 2. 精确 cfg_id 未收录时，回退查 trans_id_list[0]（0 阶母条目）作为保守近似
        if isinstance(trans_id_list, (list, tuple)) and len(trans_id_list) >= 2:
            try:
                root_cid = int(trans_id_list[0] or 0)
            except (TypeError, ValueError):
                root_cid = 0
            valid_root = (30000 <= root_cid <= 39999) if fam == "blizzard" else (root_cid > 0)
            if valid_root and root_cid != cid_i:
                root_entry = bucket.get(str(root_cid))
                if isinstance(root_entry, dict):
                    root_tier = int(root_entry.get("upgrade_tier", 0) or 0)
                    inferred_tier = min(2, max(1, len(trans_id_list) - 1, root_tier + len(trans_id_list) - 1))
                    out = copy.deepcopy(root_entry)
                    out["upgrade_tier"] = inferred_tier
                    out["_from_crowd_overlay"] = True
                    out["_spec_exact_match"] = False
                    out["_spec_fallback_tier"] = True
                    return out

        return None
    except Exception:
        return None


def lookup_overlay_event_choice(event_id: int) -> Optional[dict]:
    """查询云端 Data Pack `event_choices` 中指定 `event_id` 的分支配置副本。"""
    try:
        eid = int(event_id or 0)
        if eid <= 0:
            return None
        snap = _get_overlay_snapshot_fast()
        ev_map = snap.get("event_choices")
        if not isinstance(ev_map, dict):
            return None
        entry = ev_map.get(str(eid))
        if not isinstance(entry, dict):
            return None
        out = copy.deepcopy(entry)
        out["_from_crowd_overlay"] = True
        return out
    except Exception:
        return None


def lookup_overlay_wish_task(task_cfg_id: int) -> Optional[dict]:
    """查询云端 Data Pack `wish_tasks` 中指定 `task_cfg_id` 的任务参数副本。"""
    try:
        tid = int(task_cfg_id or 0)
        if tid <= 0:
            return None
        snap = _get_overlay_snapshot_fast()
        wt_map = snap.get("wish_tasks")
        if not isinstance(wt_map, dict):
            return None
        entry = wt_map.get(str(tid))
        if not isinstance(entry, dict):
            return None
        out = copy.deepcopy(entry)
        out["_from_crowd_overlay"] = True
        return out
    except Exception:
        return None


def get_overlay_wish_tasks_map() -> dict[int, dict]:
    """返回云端 Data Pack `wish_tasks` 全量只读副本 `{int(task_cfg_id): meta}`。"""
    try:
        snap = _get_overlay_snapshot_fast()
        wt_map = snap.get("wish_tasks")
        if not isinstance(wt_map, dict) or not wt_map:
            return {}
        out: dict[int, dict] = {}
        for k, entry in wt_map.items():
            try:
                tid = int(k)
            except (TypeError, ValueError):
                continue
            if tid <= 0 or not isinstance(entry, dict):
                continue
            cp = copy.deepcopy(entry)
            cp["_from_crowd_overlay"] = True
            out[tid] = cp
        return out
    except Exception:
        return {}


def lookup_overlay_wish_guide(char_id: int) -> Optional[dict]:
    """查询云端 Data Pack `wish_guides` 中指定 `char_id` 的心愿攻略卡副本。"""
    try:
        cid = int(char_id or 0)
        if cid <= 0:
            return None
        snap = _get_overlay_snapshot_fast()
        wg_map = snap.get("wish_guides")
        if not isinstance(wg_map, dict):
            return None
        entry = wg_map.get(str(cid))
        if not isinstance(entry, dict):
            return None
        out = copy.deepcopy(entry)
        out["_from_crowd_overlay"] = True
        return out
    except Exception:
        return None


def get_overlay_wish_guides_map() -> dict[int, dict]:
    """返回云端 Data Pack `wish_guides` 全量只读副本 `{int(char_id): meta}`。"""
    try:
        snap = _get_overlay_snapshot_fast()
        wg_map = snap.get("wish_guides")
        if not isinstance(wg_map, dict) or not wg_map:
            return {}
        out: dict[int, dict] = {}
        for k, entry in wg_map.items():
            try:
                cid = int(k)
            except (TypeError, ValueError):
                continue
            if cid <= 0 or not isinstance(entry, dict):
                continue
            cp = copy.deepcopy(entry)
            cp["_from_crowd_overlay"] = True
            out[cid] = cp
        return out
    except Exception:
        return {}


def lookup_overlay_skill_override(skill_id: int) -> Optional[dict]:
    """查询云端 Data Pack `skill_overrides` 中指定 `skill_id` 的技能热更补丁/新卡副本。"""
    try:
        sid = int(skill_id or 0)
        if sid <= 0:
            return None
        snap = _get_overlay_snapshot_fast()
        sk_map = snap.get("skill_overrides")
        if not isinstance(sk_map, dict):
            return None
        entry = sk_map.get(str(sid))
        if not isinstance(entry, dict) or not entry:
            return None
        out = copy.deepcopy(entry)
        out["_from_crowd_overlay"] = True
        return out
    except Exception:
        return None


def get_overlay_skill_overrides_map() -> dict[int, dict]:
    """返回云端 Data Pack `skill_overrides` 全量只读副本 `{int(skill_id): patch}`。"""
    try:
        snap = _get_overlay_snapshot_fast()
        sk_map = snap.get("skill_overrides")
        if not isinstance(sk_map, dict) or not sk_map:
            return {}
        out: dict[int, dict] = {}
        for k, entry in sk_map.items():
            try:
                sid = int(k)
            except (TypeError, ValueError):
                continue
            if sid <= 0 or not isinstance(entry, dict) or not entry:
                continue
            cp = copy.deepcopy(entry)
            cp["_from_crowd_overlay"] = True
            out[sid] = cp
        return out
    except Exception:
        return {}


# =====================================================================
# 精确整数区间交集反算引擎（公共纯函数，供客户端/回放/审核台共用）
# =====================================================================


def invert_floor_mult_interval(
    obs: int,
    num: int,
    den: int = 100,
) -> Optional[tuple[int, int]]:
    """
    精确反解满足 `floor(base * num / den) == obs` 的全部正整数 `base` 闭区间 `[lo, hi]`：
    - 要求 `obs > 0`, `num > 0`, `den > 0`（均严格为 int，拒绝 bool）；
    - `lo = (obs * den + num - 1) // num`
    - `hi = ((obs + 1) * den + num - 1) // num - 1`
    - 若无整数解（`lo > hi` 或边界回代不等于 `obs`）返回 `None`。
    """
    if not (_is_strict_int(obs) and _is_strict_int(num) and _is_strict_int(den)):
        return None
    if obs <= 0 or num <= 0 or den <= 0:
        return None
    lo = (obs * den + num - 1) // num
    hi = ((obs + 1) * den + num - 1) // num - 1
    if lo <= 0 or lo > hi:
        return None
    if (lo * num) // den != obs or (hi * num) // den != obs:
        return None
    return (lo, hi)


def invert_split_floor_interval(
    obs: int,
    ppa_pct: int,
    eff66_pct: int = 0,
    den: int = 100,
) -> Optional[tuple[int, int]]:
    """
    精确反解雪原商店分开 `floor` 公式：
        `base + (base * ppa_pct) // den + (base * eff66_pct) // den == obs`
    的全部正整数 `base` 闭区间 `[lo, hi]`：
    - 当 `eff66_pct == 0` 时与 `invert_floor_mult_interval(obs, den + ppa_pct, den)` 完全等价；
    - 因左侧对正整数 `base` 严格单调递增，解集必为空或连续正整数区间，直接在 O(1) 候选窗口精确回代求 `[lo, hi]`。
    """
    if not (
        _is_strict_int(obs)
        and _is_strict_int(ppa_pct)
        and _is_strict_int(eff66_pct)
        and _is_strict_int(den)
    ):
        return None
    if obs <= 0 or ppa_pct < 0 or eff66_pct < 0 or den <= 0:
        return None
    if eff66_pct == 0:
        return invert_floor_mult_interval(obs, den + ppa_pct, den)
    tot_num = den + ppa_pct + eff66_pct
    # 数学上下界：tot_num*b/den - 2 < f(b) <= tot_num*b/den
    b_min = max(1, (obs * den) // tot_num)
    b_max = ((obs + 2) * den) // tot_num + 2
    hits: list[int] = []
    for b in range(b_min, b_max + 1):
        val = b + (b * ppa_pct) // den + (b * eff66_pct) // den
        if val == obs:
            hits.append(b)
        elif val > obs and hits:
            break
    if not hits:
        return None
    return (hits[0], hits[-1])


def is_approx_gasha_ocr_reason(reason: Any) -> bool:
    """判定扭蛋 OCR 命中规则是否属于近似兜底（仅允许本地估值，严禁以 gold 污染公共词典）。"""
    r = str(reason or "").strip().lower()
    if not r:
        return False
    return (r in APPROX_GASHA_OCR_REASONS) or r.endswith("_approx") or r.endswith("_fallback")


def is_approx_store_ocr_reason(reason: Any) -> bool:
    """判定商店详情 OCR 命中规则是否属于近似兜底或未完全解析的副作用（严禁以 gold 污染公共词典）。"""
    r = str(reason or "").strip().lower()
    if not r:
        return False
    return (r in APPROX_STORE_OCR_REASONS) or r.endswith("_approx") or r.endswith("_fallback")


def is_polluted_store_ocr_title(title: Any, item_id: Optional[int] = None) -> bool:
    """拦截商店详情 OCR 脏标题（HUD 胶囊文案、纯编号/符号串、含 item_id 占位符、空/超长串）。"""
    s = str(title or "").strip()
    if not s or len(s) < 2 or len(s) > 40:
        return True
    compact = re.sub(r"\s+", "", s)
    if not compact:
        return True
    if _POLLUTED_STORE_HUD_CAPSULE_RE.search(s):
        return True
    if _POLLUTED_OCR_HUD_STATUS_RE.search(compact):
        return True
    if _POLLUTED_GASHA_HASH_PLACEHOLDER_RE.search(compact):
        return True
    if _is_strict_int(item_id) and item_id >= 10000 and str(item_id) in compact:
        return True
    if _POLLUTED_GASHA_CODE_ONLY_RE.fullmatch(s):
        return True
    return False


def is_polluted_gasha_ocr_title(title: Any, cfg_id: Optional[int] = None) -> bool:
    """
    拦截 HUD 未知占位贴纸自遮挡污染的扭蛋 OCR 标题（如 `# 30319` / `# 彐0彐13` / `彐0彐04` / `彐01 2 1` / `30303`）：
    - 命中 `# 30xxx`、`30xxx`、`彐0xxx` 等编号占位模式 -> True；
    - 去除空白后包含当前 5 位以上 `cfg_id` -> True；
    - 整串仅由数字/`#`/`彐`/`oO`/`+` 等编号占位符组成 -> True；
    - 保留含普通英文的路径/Token/UID 交给后续隐私门禁 2 精确拦截与记账，绝不混淆两道防线。
    """
    s = str(title or "").strip()
    if not s:
        return False
    compact = re.sub(r"\s+", "", s)
    if not compact:
        return False
    if _POLLUTED_OCR_HUD_STATUS_RE.search(compact):
        return True
    if _POLLUTED_GASHA_HASH_PLACEHOLDER_RE.search(compact):
        return True
    if _is_strict_int(cfg_id) and cfg_id >= 10000 and str(cfg_id) in compact:
        return True
    if _POLLUTED_GASHA_CODE_ONLY_RE.fullmatch(s) and any(ch.isdigit() or ch == "彐" for ch in compact):
        return True
    return False


def intersect_intervals(
    intervals: list[tuple[int, int]],
) -> tuple[str, Optional[tuple[int, int]]]:
    """
    求一组正整数闭区间 `[a, b]` 的精确交集：
    - 空列表 -> `("NO_DATA", None)`；
    - `max_lo > min_hi`（空交集）-> `("VARIANCE_WARNING", (max_lo, min_hi))`（绝不取均值！）；
    - `max_lo == min_hi`（唯一解）-> `("UNIQUE", (max_lo, min_hi))`；
    - `max_lo < min_hi`（窄区间）-> `("NARROW_RANGE", (max_lo, min_hi))`。
    """
    if not intervals:
        return ("NO_DATA", None)
    valid: list[tuple[int, int]] = []
    for item in intervals:
        if not isinstance(item, (tuple, list)) or len(item) != 2:
            continue
        a, b = item[0], item[1]
        if not (_is_strict_int(a) and _is_strict_int(b)):
            continue
        if a > b:
            return ("VARIANCE_WARNING", (a, b))
        valid.append((a, b))
    if not valid:
        return ("NO_DATA", None)
    max_lo = max(a for a, _ in valid)
    min_hi = min(b for _, b in valid)
    if max_lo > min_hi:
        return ("VARIANCE_WARNING", (max_lo, min_hi))
    if max_lo == min_hi:
        return ("UNIQUE", (max_lo, min_hi))
    return ("NARROW_RANGE", (max_lo, min_hi))


def _extract_sample_interval(sample: dict) -> Optional[tuple[int, int]]:
    """从单条观测样本（支持 Worker 原始行或嵌套 payload）提取反算闭区间 `(lo, hi)`。"""
    if not isinstance(sample, dict):
        return None
    payload = sample.get("payload")
    if payload is None and isinstance(sample.get("payload_json"), str):
        try:
            payload = json.loads(sample["payload_json"])
        except Exception:
            payload = None
    src = payload if isinstance(payload, dict) else sample

    for lo_k, hi_k in (
        ("base_lo", "base_hi"),
        ("inferred_per_stat_lo", "inferred_per_stat_hi"),
        ("inferred_ps_lo", "inferred_ps_hi"),
    ):
        lo_v = src.get(lo_k)
        hi_v = src.get(hi_k)
        if _is_strict_int(lo_v) and _is_strict_int(hi_v) and lo_v > 0 and lo_v <= hi_v:
            return (lo_v, hi_v)
        # 若顶层 sample 直接给字段而 payload 没有，也兼容读取
        if src is not sample:
            lo_v2 = sample.get(lo_k)
            hi_v2 = sample.get(hi_k)
            if _is_strict_int(lo_v2) and _is_strict_int(hi_v2) and lo_v2 > 0 and lo_v2 <= hi_v2:
                return (lo_v2, hi_v2)

    # 兜底：若提供了原始观测 obs + mult_num/mult_den，现场反算
    obs_v = src.get("obs") if "obs" in src else sample.get("obs")
    mult_num = src.get("mult_num", sample.get("mult_num"))
    mult_den = src.get("mult_den", sample.get("mult_den", 100))
    if _is_strict_int(obs_v) and _is_strict_int(mult_num) and _is_strict_int(mult_den):
        return invert_floor_mult_interval(obs_v, mult_num, mult_den)
    return None


def evaluate_consensus(
    samples: list[dict],
    *,
    local_expected_base: Optional[int] = None,
    min_devices: int = 3,
    min_ip_days: int = 2,
    latest_app_version: Optional[str] = None,
) -> dict:
    """
    多样本区间交集共识评估器（供本地审核台 `review_crowd_dict.py` 与离线回放脚本共用）：
    返回清晰 verdict：
    - `HIGH_CONFIDENCE`：gold 样本交集收敛为唯一解，且满足独立设备数/独立 IP 天数门槛；
    - `PENDING_MORE_SAMPLES`：有效交集尚未收敛或设备/IP 门槛不足；
    - `VARIANCE_WARNING`：干净样本交集为空（疑似随机项或未发现隐藏乘区，绝不取均值）；
    - `STEALTH_CHANGE_ALERT`：与 `local_expected_base` 严格不交，且满足最新正式版 + 独立设备/IP 门槛；
    - `INFO_ONLY`：仅含存在性/非数值样本（如 `unknown_id` / `info_only`）。
    """
    rows = samples if isinstance(samples, list) else []
    min_dev = max(1, int(min_devices))
    min_ip = max(1, int(min_ip_days))
    latest_norm = _normalize_app_version(latest_app_version) if latest_app_version else None

    gold_entries: list[dict[str, Any]] = []
    silver_entries: list[dict[str, Any]] = []
    all_devices: set[str] = set()
    all_ip_days: set[str] = set()

    for s in rows:
        if not isinstance(s, dict):
            continue
        dev = str(s.get("device_hash") or "").strip()
        ipd = str(s.get("ip_day_hash") or "").strip()
        if dev:
            all_devices.add(dev)
        if ipd:
            all_ip_days.add(ipd)
        grade = str(s.get("clean_grade") or "gold").strip().lower()
        if grade == "info_only":
            continue
        iv = _extract_sample_interval(s)
        if iv is None:
            continue
        app_v_raw = str(s.get("app_version") or "").strip()
        app_v = _normalize_app_version(app_v_raw) if app_v_raw else ""
        rec = {
            "interval": iv,
            "device_hash": dev,
            "ip_day_hash": ipd,
            "app_version": app_v,
        }
        if grade == "gold":
            gold_entries.append(rec)
        elif grade == "silver":
            silver_entries.append(rec)

    if not gold_entries and not silver_entries:
        return {
            "verdict": "INFO_ONLY",
            "interval_status": "NO_DATA",
            "interval": None,
            "base_value": None,
            "sample_count": len(rows),
            "gold_sample_count": 0,
            "distinct_devices": len(all_devices),
            "distinct_ip_days": len(all_ip_days),
            "latest_app_devices": 0,
            "latest_app_ip_days": 0,
            "local_expected_base": local_expected_base,
            "local_mismatch": False,
            "min_devices": min_dev,
            "min_ip_days": min_ip,
        }

    # 若指定了 latest_app_version 且用于暗改比对，优先隔离最新版本 gold 样本防跨版本污染
    latest_gold = (
        [e for e in gold_entries if e["app_version"] == latest_norm]
        if latest_norm is not None
        else list(gold_entries)
    )
    latest_devs = len({e["device_hash"] for e in latest_gold if e["device_hash"]})
    latest_ips = len({e["ip_day_hash"] for e in latest_gold if e["ip_day_hash"]})

    active = gold_entries if gold_entries else silver_entries
    is_gold_active = bool(gold_entries)

    # 当存在最新正式版 gold 样本且与老版本存在潜在版本切换时，暗改判定以最新正式版子集为准
    if latest_norm is not None and local_expected_base is not None and latest_gold:
        l_status, l_iv = intersect_intervals([e["interval"] for e in latest_gold])
        if l_status == "VARIANCE_WARNING":
            return {
                "verdict": "VARIANCE_WARNING",
                "interval_status": l_status,
                "interval": l_iv,
                "base_value": None,
                "sample_count": len(rows),
                "gold_sample_count": len(gold_entries),
                "distinct_devices": len({e["device_hash"] for e in gold_entries if e["device_hash"]}),
                "distinct_ip_days": len({e["ip_day_hash"] for e in gold_entries if e["ip_day_hash"]}),
                "latest_app_devices": latest_devs,
                "latest_app_ip_days": latest_ips,
                "local_expected_base": local_expected_base,
                "local_mismatch": False,
                "min_devices": min_dev,
                "min_ip_days": min_ip,
            }
        if l_iv is not None and not (l_iv[0] <= local_expected_base <= l_iv[1]):
            verdict = (
                "STEALTH_CHANGE_ALERT"
                if (latest_devs >= min_dev and latest_ips >= min_ip)
                else "PENDING_MORE_SAMPLES"
            )
            return {
                "verdict": verdict,
                "interval_status": l_status,
                "interval": l_iv,
                "base_value": l_iv[0] if l_status == "UNIQUE" else None,
                "sample_count": len(rows),
                "gold_sample_count": len(gold_entries),
                "distinct_devices": len({e["device_hash"] for e in gold_entries if e["device_hash"]}),
                "distinct_ip_days": len({e["ip_day_hash"] for e in gold_entries if e["ip_day_hash"]}),
                "latest_app_devices": latest_devs,
                "latest_app_ip_days": latest_ips,
                "local_expected_base": local_expected_base,
                "local_mismatch": True,
                "min_devices": min_dev,
                "min_ip_days": min_ip,
            }

    status, iv = intersect_intervals([e["interval"] for e in active])
    active_devs = len({e["device_hash"] for e in active if e["device_hash"]})
    active_ips = len({e["ip_day_hash"] for e in active if e["ip_day_hash"]})
    meets_quorum = is_gold_active and (active_devs >= min_dev) and (active_ips >= min_ip)
    local_mismatch = False

    if status == "VARIANCE_WARNING":
        verdict = "VARIANCE_WARNING"
    elif local_expected_base is not None and iv is not None:
        if not (iv[0] <= local_expected_base <= iv[1]):
            local_mismatch = True
            if latest_norm is not None:
                # 仅当最新正式版独立达标才触发红警，旧版样本永不误报暗改
                verdict = (
                    "STEALTH_CHANGE_ALERT"
                    if (is_gold_active and latest_devs >= min_dev and latest_ips >= min_ip)
                    else "PENDING_MORE_SAMPLES"
                )
            else:
                verdict = "STEALTH_CHANGE_ALERT" if meets_quorum else "PENDING_MORE_SAMPLES"
        else:
            verdict = "HIGH_CONFIDENCE" if (status == "UNIQUE" and meets_quorum) else "PENDING_MORE_SAMPLES"
    else:
        verdict = "HIGH_CONFIDENCE" if (status == "UNIQUE" and meets_quorum) else "PENDING_MORE_SAMPLES"

    return {
        "verdict": verdict,
        "interval_status": status,
        "interval": iv,
        "base_value": iv[0] if (status == "UNIQUE" and iv is not None) else None,
        "sample_count": len(rows),
        "gold_sample_count": len(gold_entries),
        "distinct_devices": active_devs,
        "distinct_ip_days": active_ips,
        "latest_app_devices": latest_devs,
        "latest_app_ip_days": latest_ips,
        "local_expected_base": local_expected_base,
        "local_mismatch": local_mismatch,
        "min_devices": min_dev,
        "min_ip_days": min_ip,
    }


# =====================================================================
# 状态机只读旁路写入助手 & 透明审计日志
# =====================================================================


def append_crowd_event(state: dict, event: dict) -> None:
    """
    供状态机 / OCR 一行无痛写入 `state["_crowd_events"]`（环形上限 16 条）：
    内置异常吞掉护盾，零 I/O、零业务逻辑，绝不影响主流程。
    """
    try:
        if not isinstance(state, dict) or not isinstance(event, dict):
            return
        buf = state.get("_crowd_events")
        if not isinstance(buf, list):
            buf = []
            state["_crowd_events"] = buf
        buf.append(dict(event))
        if len(buf) > MAX_CROWD_EVENTS_PER_STATE:
            del buf[:-MAX_CROWD_EVENTS_PER_STATE]
    except Exception:
        pass


def _append_upload_audit_entries(
    items: list[dict],
    *,
    audit_path: Optional[str] = None,
) -> None:
    """将已通过隐私门禁并实际发出的观测记录原子追加到本机透明审计日志（环形最多留 20 条）。"""
    if not items:
        return
    target = _resolve_audit_log_path(audit_path)
    try:
        now_iso = _get_beijing_iso()
        new_lines: list[str] = []
        for it in items:
            rec = {
                "ts": now_iso,
                "obs_key": it.get("obs_key", ""),
                "obs_kind": it.get("obs_kind", ""),
                "chapter_family": it.get("chapter_family", ""),
                "clean_grade": it.get("clean_grade", ""),
                "conflict_local": int(it.get("conflict_local", 0)),
                "payload": it.get("payload", {}),
            }
            new_lines.append(json.dumps(rec, ensure_ascii=False, separators=(",", ":")))

        with storage_io.path_lock(target):
            existing_lines: list[str] = []
            if os.path.isfile(target):
                try:
                    with open(target, "r", encoding="utf-8") as f:
                        existing_lines = [ln.strip() for ln in f if ln.strip()]
                except Exception:
                    existing_lines = []
            merged = (existing_lines + new_lines)[-MAX_AUDIT_LOG_ENTRIES:]
            content = "\n".join(merged) + "\n"
            storage_io.atomic_write_text(target, content, encoding="utf-8")
    except Exception:
        pass


def read_upload_audit_log(
    limit: int = MAX_AUDIT_LOG_ENTRIES,
    *,
    audit_path: Optional[str] = None,
) -> list[dict]:
    """读取本机最近实际发出的匿名观测记录（最多 20 条，文件缺失或损坏安全返回空列表）。"""
    target = _resolve_audit_log_path(audit_path)
    try:
        lim = max(0, min(int(limit or 0), MAX_AUDIT_LOG_ENTRIES))
        if lim <= 0 or not target or not os.path.isfile(target):
            return []
        entries: list[dict] = []
        with storage_io.path_lock(target):
            with open(target, "r", encoding="utf-8") as f:
                for raw_ln in f:
                    ln = raw_ln.strip()
                    if not ln:
                        continue
                    try:
                        obj = json.loads(ln)
                    except Exception:
                        continue
                    if isinstance(obj, dict):
                        entries.append(obj)
        return entries[-lim:]
    except Exception:
        return []


def get_sample_payload_preview() -> str:
    """返回紧凑的 5 行真实格式上报 JSON 示例（供启动器设置页向玩家透明展示）。"""
    ver = get_current_app_version()
    return (
        "{\n"
        f'  "schema": 1, "app_version": "{ver}", "dict_version": "0", "device_hash": "a1b2c3d4e5f60718",\n'
        '  "items": [\n'
        '    {"obs_key": "store:blizzard:31299", "obs_kind": "store_diff", "chapter_family": "blizzard", "clean_grade": "gold", "conflict_local": 0, "payload": {"item_id": 31299, "price": 70, "price_clean": true, "stat_deltas": {"101": 23}, "ppa_pct": 15, "eff66_s2": 0, "base_lo": 20, "base_hi": 20}}\n'
        "  ]\n"
        "}"
    )


# =====================================================================
# 四道防误报卫生门禁 & CrowdDictObserver
# =====================================================================


def is_known_probabilistic_store_item(iid: int, meta: Optional[dict] = None) -> bool:
    """判定商品是否为已知概率/随机区间/非确定单值项（绝不触发 conflict_local=1）。"""
    try:
        iid_i = int(iid or 0)
    except (TypeError, ValueError):
        return True
    if iid_i in KNOWN_PROBABILISTIC_STORE_IDS:
        return True
    if not isinstance(meta, dict):
        return False
    if (
        meta.get("is_probabilistic")
        or meta.get("is_gamble")
        or meta.get("inferred_range")
        or meta.get("gold_min") is not None
    ):
        return True
    if (
        meta.get("gain_min") is not None
        and meta.get("gain_max") is not None
        and meta.get("gain_min") != meta.get("gain_max")
    ):
        return True
    cat = str(meta.get("cat") or "").strip().lower()
    if cat not in ("stamina", "stat", "gold"):
        return True
    mode = str(meta.get("mode") or "").strip().lower()
    if "random" in mode or "rand" in mode or mode == "dual_observed":
        return True
    if cat == "stamina" and meta.get("max_ps") is not None:
        try:
            if int(meta.get("max_ps") or 0) != int(meta.get("ps") or 0):
                return True
        except (TypeError, ValueError):
            return True
    name = str(meta.get("name") or "")
    if "奇妙" in name or "摇摆" in name or "大乐透" in name or "盲盒" in name or "怪味" in name:
        return True
    return False


def _resolve_chapter_family(event: dict, state: Optional[dict]) -> str:
    fam = str(event.get("chapter_family") or "").strip().lower()
    if fam in CHAPTER_FAMILIES:
        return fam
    ch_id = event.get("chapter_cfg_id")
    if ch_id is None and isinstance(state, dict):
        ch_id = state.get("chapter_cfg_id")
    if ch_id is None:
        return "ch5"
    try:
        ch_i = int(ch_id)
    except (TypeError, ValueError):
        return "ch5"
    if cc.is_blizzard_chapter(ch_i):
        return "blizzard"
    if ch_i == 5:
        return "ch5"
    return "other"


def chapter_family_from_state(state: Optional[dict]) -> str:
    """公开入口：将运行态 `state` 归一化为剧本族（`'blizzard'` / `'ch5'` / `'other'`）。"""
    return _resolve_chapter_family({}, state)


def _extract_lineup_ids(event: dict, state: Optional[dict]) -> set[int]:
    ids: set[int] = set()
    for raw_seq in (
        event.get("lineup"),
        event.get("char_ids"),
        (state or {}).get("teammate_char_ids") if isinstance(state, dict) else None,
    ):
        if isinstance(raw_seq, (list, tuple, set)):
            for x in raw_seq:
                try:
                    xi = int(x)
                    if xi > 0:
                        ids.add(xi)
                except (TypeError, ValueError):
                    continue
    for raw_single in (
        event.get("main_char_id"),
        (state or {}).get("main_char_id") if isinstance(state, dict) else None,
    ):
        try:
            xi = int(raw_single or 0)
            if xi > 0:
                ids.add(xi)
        except (TypeError, ValueError):
            pass
    return ids


def _to_int_stat_map(raw: Any) -> dict[int, int]:
    out: dict[int, int] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        try:
            ki = int(k)
            if isinstance(v, bool):
                continue
            vi = int(v)
            if 101 <= ki <= 106:
                out[ki] = vi
        except (TypeError, ValueError):
            continue
    return out


def _extract_stat_deltas_and_clean(
    event: dict,
    state: Optional[dict],
) -> tuple[dict[int, int], bool]:
    """
    提取六维属性变动并执行 1200 折半墙与 prop_max 顶格截断卫生检查：
    任一变动属性满足 `after >= 1200` 或 `after >= prop_max_after`（或 `before >= 1200`）时，
    一律判 `clean_stat = False`。
    """
    props_before = _to_int_stat_map(event.get("props_before"))
    props_after = _to_int_stat_map(event.get("props_after"))
    prop_max_after = _to_int_stat_map(event.get("prop_max_after"))
    if not prop_max_after and isinstance(state, dict):
        prop_max_after = _to_int_stat_map(state.get("prop_max"))

    deltas = _to_int_stat_map(event.get("stat_deltas"))
    if not deltas and props_before and props_after:
        for k in range(101, 107):
            if k in props_before and k in props_after:
                d = props_after[k] - props_before[k]
                if d != 0:
                    deltas[k] = d
    else:
        deltas = {k: v for k, v in deltas.items() if v != 0}

    if not deltas:
        return {}, True

    if not props_after and isinstance(state, dict):
        props_after = _to_int_stat_map(state.get("props"))

    clean_stat = True
    for k in deltas:
        after_v = props_after.get(k)
        before_v = props_before.get(k)
        if after_v is None:
            clean_stat = False
            break
        if after_v >= 1200:
            clean_stat = False
            break
        if before_v is not None and before_v >= 1200:
            clean_stat = False
            break
        cap_v = prop_max_after.get(k)
        if cap_v is not None and after_v >= cap_v:
            clean_stat = False
            break
    return deltas, clean_stat


def _extract_prop_max_deltas(event: dict) -> dict[str, int]:
    raw = _to_int_stat_map(event.get("prop_max_deltas"))
    if not raw:
        before = _to_int_stat_map(event.get("prop_max_before"))
        after = _to_int_stat_map(event.get("prop_max_after"))
        if before and after:
            for k in range(101, 107):
                if k in before and k in after and after[k] != before[k]:
                    raw[k] = after[k] - before[k]
    return {str(k): v for k, v in sorted(raw.items()) if v != 0}


def _extract_ps_and_clean(event: dict, state: Optional[dict]) -> tuple[int, Optional[int], Optional[int], Optional[int], bool]:
    """
    提取体力变动与顶格/零底截断判定：
    - 若本局尚未从权威日志确认 `ps_max`（`ps_max_confirmed=False`），保守按 120 顶格拦截（防真实上限 120 玩家漏穿默认 130）；
    - `ps_delta == 0` 且当前体力已达/超过有效上限（满体喝药）同样判 `clean_ps = False`，防误报 `ps_zero_expected`；
    - 变动体力 `ps_after >= eff_cap` 或 `ps_after <= 0` 判 `clean_ps = False`。
    """
    ps_before = event.get("ps_before")
    ps_after = event.get("ps_after")
    ps_cap = event.get("ps_cap_after", event.get("ps_cap"))
    if ps_cap is None and isinstance(state, dict):
        ps_cap = state.get("ps_max")

    pb_i = int(ps_before) if _is_strict_int(ps_before) else None
    pa_i = int(ps_after) if _is_strict_int(ps_after) else None
    cap_i = int(ps_cap) if _is_strict_int(ps_cap) else None

    if "ps_max_confirmed" in event:
        ps_cap_confirmed = bool(event.get("ps_max_confirmed"))
    elif isinstance(state, dict) and "_ps_max_confirmed" in state:
        ps_cap_confirmed = bool(state.get("_ps_max_confirmed"))
    else:
        ps_cap_confirmed = False

    if ps_cap_confirmed:
        eff_cap = cap_i
    else:
        eff_cap = min(cap_i, 120) if cap_i is not None else 120

    if _is_strict_int(event.get("ps_delta")):
        ps_delta = int(event["ps_delta"])
    elif pb_i is not None and pa_i is not None:
        ps_delta = pa_i - pb_i
    else:
        ps_delta = 0

    if ps_delta == 0:
        # 满体（含未确认上限时的 >=120）或缺少体位信息时，0 增量不能视为干净样本
        if pb_i is None or pa_i is None or eff_cap is None:
            return 0, pb_i, pa_i, cap_i, False
        if pb_i >= eff_cap or pa_i >= eff_cap:
            return 0, pb_i, pa_i, cap_i, False
        return 0, pb_i, pa_i, cap_i, True

    clean_ps = True
    if pa_i is None or eff_cap is None:
        clean_ps = False
    else:
        if pa_i <= 0 or pa_i >= eff_cap:
            clean_ps = False
        elif not ps_cap_confirmed and pb_i is not None and pb_i >= eff_cap:
            clean_ps = False
    return ps_delta, pb_i, pa_i, cap_i, clean_ps


def _extract_int_list(raw: Any, *, max_len: int = 12) -> list[int]:
    if not isinstance(raw, (list, tuple)):
        return []
    out: list[int] = []
    for x in raw:
        if _is_strict_int(x) and x > 0:
            out.append(x)
            if len(out) >= max_len:
                break
    return out


def _get_ppa_map(raw: Any) -> dict[int, int]:
    out: dict[int, int] = {}
    if not isinstance(raw, dict):
        return out
    for k, v in raw.items():
        try:
            ki = int(k)
            if isinstance(v, bool):
                continue
            out[ki] = max(0, int(v))
        except (TypeError, ValueError):
            continue
    return out


def _resolve_store_ppa_bucket_and_pct(
    event: dict,
    state: Optional[dict],
    chapter_family: str,
    meta: Optional[dict],
) -> tuple[Optional[int], int, bool]:
    """
    解析雪原商店属性加成桶位与百分比，返回 `(bucket_or_None, ppa_pct, is_unambiguous)`：
    - 老剧本 `ch5` 恒返 `(None, 0, True)`；
    - 雪原已知项优先取静态/overlay 目录 `ppa_bucket`，次取事件显式 `ppa_bucket`；
    - 雪原未知项若无显式桶位，当 `store_ppa` 各常用桶 (2..5) 取值一致（含全 0）时仍无歧义，否则标 `is_unambiguous=False`。
    """
    if chapter_family != "blizzard":
        return None, 0, True

    sppa = _get_ppa_map(event.get("store_ppa"))
    if not sppa and isinstance(state, dict):
        sppa = _get_ppa_map(state.get("store_ppa"))

    bucket: Optional[int] = None
    if isinstance(meta, dict) and _is_strict_int(meta.get("ppa_bucket")):
        bucket = int(meta["ppa_bucket"])
    elif _is_strict_int(event.get("ppa_bucket")):
        bucket = int(event["ppa_bucket"])

    if bucket is not None:
        return bucket, sppa.get(bucket, 0), True

    if not sppa:
        return 2, 0, True

    vals = {sppa.get(b, 0) for b in (2, 3, 4, 5)}
    if len(vals) == 1:
        only_val = next(iter(vals))
        return 2, only_val, True

    # 桶位分叉且未指定桶位：回落记桶 2 供参考，但标明有歧义（自动降级 silver 防误定值）
    return 2, sppa.get(2, 0), False


def _resolve_gasha_ppa_bucket_and_pct(
    event: dict,
    state: Optional[dict],
    chapter_family: str,
    base_cid: Optional[int],
    price: int,
    price_clean: bool,
) -> tuple[Optional[int], int, bool]:
    """
    解析雪原扭蛋 PPA 桶位与百分比（对照 `src/ev/gacha.py`：仅吃 `gasha_ppa[bucket]`，不吃商店 `eff66_s2`）。
    返回 `(bucket_or_None, ppa_pct, is_unambiguous)`。
    """
    if chapter_family != "blizzard":
        return None, 0, True

    gppa = _get_ppa_map(event.get("gasha_ppa"))
    if not gppa and isinstance(state, dict):
        gppa = _get_ppa_map(state.get("gasha_ppa"))

    if _is_strict_int(event.get("ppa_bucket")) and 1 <= int(event["ppa_bucket"]) <= 4:
        b = int(event["ppa_bucket"])
        return b, gppa.get(b, 0), True

    if base_cid is not None and base_cid in _BLIZZARD_GASHA_BUCKET_BY_BASE_ID:
        b = _BLIZZARD_GASHA_BUCKET_BY_BASE_ID[base_cid]
        return b, gppa.get(b, 0), True

    if price_clean and price > 0:
        if price >= 115:
            b = 4
        elif price >= 95:
            b = 3
        elif price >= 75:
            b = 2
        else:
            b = 1
        return b, gppa.get(b, 0), True

    if not gppa:
        return 1, 0, True

    vals = {gppa.get(b, 0) for b in (1, 2, 3, 4)}
    if len(vals) == 1:
        return 1, next(iter(vals)), True

    return None, 0, False


def _is_pure_deterministic_store_stamina(meta: Optional[dict]) -> bool:
    if not isinstance(meta, dict):
        return False
    if str(meta.get("cat") or "") != "stamina":
        return False
    ps_v = meta.get("ps")
    if not _is_strict_int(ps_v) or ps_v <= 0:
        return False
    if meta.get("max_ps") is not None or meta.get("is_gamble"):
        return False
    if meta.get("stat_delta") or meta.get("gold_gain") or meta.get("state_id"):
        return False
    return True


def _is_pure_deterministic_store_stat(meta: Optional[dict]) -> bool:
    if not isinstance(meta, dict):
        return False
    if str(meta.get("cat") or "") != "stat":
        return False
    mode = str(meta.get("mode") or "")
    if mode not in ("single", "all_6", "all_5"):
        return False
    if meta.get("is_free_gift") or meta.get("gold_gain") or meta.get("inferred_range") or meta.get("stat_delta"):
        return False
    if mode == "single":
        return _is_strict_int(meta.get("stat")) and 101 <= int(meta["stat"]) <= 106 and _is_strict_int(meta.get("gain")) and int(meta["gain"]) > 0
    return _is_strict_int(meta.get("per_stat")) and int(meta["per_stat"]) > 0


def _is_privacy_clean_str(val: str) -> bool:
    """
    强化字符串隐私门禁（与 Worker 端同步）：
    1. `issue_reporter.sanitize_text(val) == val`（零字节差异）；
    2. 显式拦截单/双反斜杠 Windows 路径、/home/、/Users/、Authorization:、6+位 Bearer、
       ob_\\d+、wx_*、gh*_/github_pat_* 及裸 9~12 位连续数字 UID。
    """
    if not isinstance(val, str):
        return False
    if issue_reporter.sanitize_text(val) != val:
        return False
    for pat in _PRIVACY_STRING_DENY_PATTERNS:
        if pat.search(val):
            return False
    return True


def _check_recursive_sanitize_clean(obj: Any) -> bool:
    """递归检查所有原始字符串与字典键（JSON 转义前）全部通过强化隐私门禁。"""
    if isinstance(obj, str):
        return _is_privacy_clean_str(obj)
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(k, str) and not _is_privacy_clean_str(k):
                return False
            if not _check_recursive_sanitize_clean(v):
                return False
        return True
    if isinstance(obj, (list, tuple)):
        return all(_check_recursive_sanitize_clean(elem) for elem in obj)
    return True


def is_safe_card_title(val: Any) -> bool:
    """校验卡面标题短文本：<=24 字、通过隐私门禁、不含聊天冒号/时间戳/@/连续标点。"""
    if not isinstance(val, str):
        return False
    s = val.strip()
    if not s or len(s) > 24:
        return False
    if not _is_privacy_clean_str(s):
        return False
    if _CARD_TITLE_CHAT_COLON_RE.search(s):
        return False
    for pat in _CARD_TEXT_CHAT_DENY_PATTERNS:
        if pat.search(s):
            return False
    return True


def is_safe_event_name(val: Any) -> bool:
    """校验游戏 `_LoadStory` 静态事件标题：<=24 字、无首尾空白/换行、严格受控字符集 + 隐私与聊天特征过滤（与 Worker 字节级一致）。"""
    if not isinstance(val, str):
        return False
    s = val.strip()
    if not s or s != val or len(s) > 24:
        return False
    if not _is_privacy_clean_str(s):
        return False
    if _CARD_TITLE_CHAT_COLON_RE.search(s):
        return False
    for pat in _CARD_TEXT_CHAT_DENY_PATTERNS:
        if pat.search(s):
            return False
    if not _EVENT_NAME_ALLOWED_CHARS_RE.match(s):
        return False
    return True


def is_safe_card_desc(val: Any) -> bool:
    """
    校验卡面效果短文本（四重防误截之文本层闸门，与 Worker 字节级一致）：
    1. 长度 2..80 字且通过强化隐私门禁；
    2. 拦截聊天文本特征（说话人冒号、时间戳、@ 提及、连续标点）；
    3. 仅含受限游戏字符集且命中 >= 2 个游戏领域语义锚点词。
    """
    if not isinstance(val, str):
        return False
    s = val.strip()
    if len(s) < 2 or len(s) > 80:
        return False
    if not _is_privacy_clean_str(s):
        return False
    for pat in _CARD_TEXT_CHAT_DENY_PATTERNS:
        if pat.search(s):
            return False
    if not _CARD_DESC_ALLOWED_CHARS_RE.match(s):
        return False
    anchor_hits = sum(1 for w in _CARD_DESC_GAME_ANCHOR_WORDS if w in s)
    return anchor_hits >= 2


def _validate_observe_payload_field(key: str, val: Any) -> tuple[bool, str]:
    """对 OBSERVE_PAYLOAD_ALLOWED_KEYS 逐一执行字段级强类型白名单与隐私校验（与 Worker 100% 对齐）。"""
    if key in _OBSERVE_PAYLOAD_STAT_DICT_KEYS:
        if not isinstance(val, dict) or len(val) > 6:
            return False, f"payload_field_type_invalid:{key}"
        for dk, dv in val.items():
            if not isinstance(dk, str) or dk not in _STAT_DELTA_ALLOWED_KEYS:
                return False, f"payload_stat_key_invalid:{key}"
            if not _is_strict_int(dv) or not (-2000 <= dv <= 2000):
                return False, f"payload_stat_val_invalid:{key}"
        return True, "ok"

    if key in _OBSERVE_PAYLOAD_STATS_LIST_KEYS:
        if not isinstance(val, list) or not (2 <= len(val) <= 6):
            return False, f"payload_field_type_invalid:{key}"
        seen: set[int] = set()
        for elem in val:
            if not _is_strict_int(elem) or not (101 <= elem <= 106) or elem in seen:
                return False, f"payload_list_elem_invalid:{key}"
            seen.add(elem)
        return True, "ok"

    if key in _OBSERVE_PAYLOAD_INT_LIST_KEYS:
        if not isinstance(val, list) or len(val) > 16:
            return False, f"payload_field_type_invalid:{key}"
        for elem in val:
            if not _is_strict_int(elem) or not (0 <= elem <= 999_999_999):
                return False, f"payload_list_elem_invalid:{key}"
        return True, "ok"

    if key in _OBSERVE_PAYLOAD_BOOL_KEYS:
        if not isinstance(val, bool):
            return False, f"payload_field_type_invalid:{key}"
        return True, "ok"

    if key in _OBSERVE_PAYLOAD_INT_KEYS:
        if not _is_strict_int(val):
            return False, f"payload_field_type_invalid:{key}"
        if key == "inferred_stat_id" and val not in (0, 101, 102, 103, 104, 105, 106):
            return False, "payload_field_range_invalid:inferred_stat_id"
        return True, "ok"

    if key == "confidence":
        if not _is_finite_num(val) or not (0.0 <= float(val) <= 1.0):
            return False, "payload_field_type_invalid:confidence"
        return True, "ok"

    if key == "local_expected":
        if _is_finite_num(val):
            return True, "ok"
        if isinstance(val, str):
            if len(val) > 64:
                return False, "payload_field_len_invalid:local_expected"
            if not _is_privacy_clean_str(val):
                return False, "privacy_sanitize_diff"
            return True, "ok"
        return False, "payload_field_type_invalid:local_expected"

    if key == "entity_kind":
        if not isinstance(val, str) or val not in _ENTITY_KINDS:
            return False, "payload_field_enum_invalid:entity_kind"
        return True, "ok"

    if key == "obs_phase":
        if not isinstance(val, str) or val not in WISH_TASK_OBS_PHASES:
            return False, "payload_field_enum_invalid:obs_phase"
        return True, "ok"

    if key == "inferred_kind":
        if not isinstance(val, str) or val not in WISH_TASK_OBS_INFERRED_KINDS:
            return False, "payload_field_enum_invalid:inferred_kind"
        return True, "ok"

    if key == "skill_mode":
        if not isinstance(val, str) or val not in SKILL_CHOICE_MODES:
            return False, "payload_field_enum_invalid:skill_mode"
        return True, "ok"

    if key in ("picked_style_key", "top1_style_key"):
        if not isinstance(val, str) or val not in SKILL_CHOICE_STYLE_KEYS:
            return False, f"payload_field_enum_invalid:{key}"
        return True, "ok"

    if key == "cat":
        if not isinstance(val, str) or val not in STORE_OVERLAY_ALLOWED_CATS:
            return False, "payload_field_enum_invalid:cat"
        return True, "ok"

    if key in ("mode", "inferred_mode"):
        if not isinstance(val, str) or val not in STORE_OVERLAY_ALLOWED_MODES:
            return False, f"payload_field_enum_invalid:{key}"
        return True, "ok"

    if key == "tier_color":
        if not isinstance(val, str) or val not in GASHA_TIER_COLORS:
            return False, "payload_field_enum_invalid:tier_color"
        return True, "ok"

    if key == "card_title":
        if not is_safe_card_title(val):
            return False, "payload_unsafe_card_title"
        return True, "ok"

    if key == "event_name":
        if not is_safe_event_name(val):
            return False, "payload_unsafe_event_name"
        return True, "ok"

    if key == "card_desc":
        if not is_safe_card_desc(val):
            return False, "payload_unsafe_card_desc"
        return True, "ok"

    if key in ("local_conflict_reason", "name", "title", "reason"):
        if not isinstance(val, str):
            return False, f"payload_field_type_invalid:{key}"
        max_len = 40 if key == "name" else MAX_PAYLOAD_STR_LEN
        if len(val) > max_len:
            return False, "string_too_long"
        if not _is_privacy_clean_str(val):
            return False, "privacy_sanitize_diff"
        return True, "ok"

    return False, f"payload_key_disallowed:{key}"


def _sanitize_and_validate_observe_item(raw_item: dict) -> tuple[Optional[dict], str]:
    """
    隐私门禁 1 + 2：严格 45 键字段级强类型白名单构造 + 体积/深度校验 + 强化零字节差异隐私拒发。
    返回 `(clean_item_or_None, reason)`。
    """
    if not isinstance(raw_item, dict):
        return None, "item_not_dict"
    if set(raw_item.keys()) != OBSERVE_ITEM_ALLOWED_KEYS:
        return None, "item_keys_invalid"

    obs_key = raw_item.get("obs_key")
    obs_kind = raw_item.get("obs_kind")
    chapter_family = raw_item.get("chapter_family")
    clean_grade = raw_item.get("clean_grade")
    conflict_local = raw_item.get("conflict_local")
    raw_payload = raw_item.get("payload")

    if not isinstance(obs_key, str) or len(obs_key) > 64 or not _OBS_KEY_RE.match(obs_key):
        return None, "invalid_obs_key"
    if obs_kind not in OBSERVE_KINDS:
        return None, "invalid_obs_kind"
    if chapter_family not in CHAPTER_FAMILIES:
        return None, "invalid_chapter_family"
    if clean_grade not in CLEAN_GRADES:
        return None, "invalid_clean_grade"
    if isinstance(conflict_local, bool):
        conflict_int = 1 if conflict_local else 0
    elif _is_strict_int(conflict_local) and conflict_local in (0, 1):
        conflict_int = conflict_local
    else:
        return None, "invalid_conflict_local"

    if not isinstance(raw_payload, dict):
        return None, "payload_not_dict"

    # 严格白名单 + 字段级强类型校验（绝不使用黑名单删键，杜绝嵌套 dict 伪装标量）
    clean_payload: dict[str, Any] = {}
    for k, v in raw_payload.items():
        if k not in OBSERVE_PAYLOAD_ALLOWED_KEYS:
            return None, f"payload_key_disallowed:{k}"
        if v is None:
            continue
        ok_field, field_reason = _validate_observe_payload_field(k, v)
        if not ok_field:
            return None, field_reason
        clean_payload[k] = v

    if len(clean_payload) > MAX_PAYLOAD_KEYS:
        return None, "payload_too_many_keys"

    ok_struct, struct_reason = _check_json_depth_and_strings(clean_payload, depth=0)
    if not ok_struct:
        return None, struct_reason

    try:
        payload_str = json.dumps(
            clean_payload,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
    except Exception:
        return None, "payload_not_serializable"

    if len(payload_str.encode("utf-8")) > MAX_OBSERVE_ITEM_PAYLOAD_BYTES:
        return None, "payload_too_large"

    clean_item = {
        "obs_key": obs_key,
        "obs_kind": obs_kind,
        "chapter_family": chapter_family,
        "clean_grade": clean_grade,
        "conflict_local": conflict_int,
        "payload": clean_payload,
    }

    try:
        item_str = json.dumps(
            clean_item,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
    except Exception:
        return None, "item_not_serializable"

    # 隐私门禁 2：payload 递归原始串强化拦截 + 整条序列化串零字节差异校验
    if not _check_recursive_sanitize_clean(clean_payload):
        return None, "privacy_sanitize_diff"
    if issue_reporter.sanitize_text(item_str) != item_str:
        return None, "privacy_sanitize_diff"

    return clean_item, "ok"


class CrowdDictObserver:
    """
    匿名图鉴观测消费者与限流上传器：
    - 默认关闭（`crowd_dict_enabled == False`）：连本地队列都不入队，绝不发起任何 POST；
    - 远程熔断（`ingest_enabled == False` 或客户端过旧）：自动静默停报；
    - 内置四道防误报卫生门禁、同日内存去重、队列上限 50、单批 <= 10 / 16KB、隐私零差异拦截与审计落盘。
    """

    def __init__(
        self,
        *,
        audit_path: Optional[str] = None,
        base_url: Optional[str] = None,
    ) -> None:
        self._lock = threading.RLock()
        self._queue: deque[dict] = deque(maxlen=MAX_QUEUE_ITEMS)
        self._seen_keys: set[tuple[str, str, str]] = set()
        self._remote_ingest_enabled: bool = True
        self._version_too_old: bool = False
        self._audit_path: Optional[str] = audit_path
        self._base_url: Optional[str] = base_url
        self._flush_in_flight: bool = False
        self._fallback_salt: str = ""
        self.stats: dict[str, int] = {
            "enqueued": 0,
            "dropped_disabled": 0,
            "dropped_paused": 0,
            "dropped_dedup": 0,
            "privacy_blocked": 0,
            "invalid_blocked": 0,
            "sent_batches": 0,
            "sent_items": 0,
            "send_failures": 0,
        }

    def reset(self) -> None:
        """清空队列、去重表、兜底盐与熔断状态（主要用于单元测试隔离）。"""
        with self._lock:
            self._queue.clear()
            self._seen_keys.clear()
            self._remote_ingest_enabled = True
            self._version_too_old = False
            self._flush_in_flight = False
            self._fallback_salt = ""
            for k in self.stats:
                self.stats[k] = 0

    def clear_pending_queue(self) -> int:
        """线程安全清空内存待发队列并返回清除条数（用户关闭共享时立即调用，防止内存残留继续上报）。"""
        with self._lock:
            cleared = len(self._queue)
            self._queue.clear()
            return cleared

    def set_fallback_salt(self, salt: str) -> None:
        """刷新或清空进程级兜底设备盐（供 reset_install_salt 同步调用）。"""
        s = str(salt or "").strip()
        with self._lock:
            self._fallback_salt = s if _SALT_HEX_RE.match(s) else ""

    def _resolve_stable_salt(self, cfg: dict, *, persist_when_generated: bool) -> str:
        """
        解析稳定设备盐（绝不因调用方传入空盐副本而在同进程反复换新 device_hash）：
        1. 若入参 cfg 已带合法 1..32 位小写 hex 盐，直接采用并缓存；
        2. 否则复用进程内缓存 `_fallback_salt`；
        3. 若尚未缓存，先尝试读取当前磁盘持久化配置中的合法盐，再生成并缓存新盐（按需落盘）。
        """
        raw_salt = str(cfg.get("crowd_dict_install_salt") or "").strip()
        if _SALT_HEX_RE.match(raw_salt):
            with self._lock:
                self._fallback_salt = raw_salt
            return raw_salt

        with self._lock:
            if _SALT_HEX_RE.match(self._fallback_salt):
                cfg["crowd_dict_install_salt"] = self._fallback_salt
                return self._fallback_salt

        if not persist_when_generated:
            try:
                disk_cfg = cc.load_hud_config()
                disk_salt = str((disk_cfg or {}).get("crowd_dict_install_salt") or "").strip()
                if _SALT_HEX_RE.match(disk_salt):
                    with self._lock:
                        self._fallback_salt = disk_salt
                    cfg["crowd_dict_install_salt"] = disk_salt
                    return disk_salt
            except Exception:
                pass

        new_salt = ensure_install_salt(cfg, persist=persist_when_generated)
        with self._lock:
            if _SALT_HEX_RE.match(self._fallback_salt):
                cfg["crowd_dict_install_salt"] = self._fallback_salt
                return self._fallback_salt
            self._fallback_salt = new_salt
        return new_salt

    def set_remote_ingest_enabled(self, enabled: bool) -> None:
        with self._lock:
            self._remote_ingest_enabled = bool(enabled)

    def set_version_too_old(self, too_old: bool) -> None:
        with self._lock:
            self._version_too_old = bool(too_old)

    def is_ingest_paused(self) -> bool:
        with self._lock:
            return (not self._remote_ingest_enabled) or self._version_too_old

    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    def peek_queue(self) -> list[dict]:
        with self._lock:
            return copy.deepcopy(list(self._queue))

    def _enqueue_observation(self, raw_item: dict, *, day: Optional[str] = None) -> bool:
        clean_item, reason = _sanitize_and_validate_observe_item(raw_item)
        if clean_item is None:
            with self._lock:
                if reason == "privacy_sanitize_diff":
                    self.stats["privacy_blocked"] += 1
                else:
                    self.stats["invalid_blocked"] += 1
            return False

        day_s = day or _get_beijing_day()
        dedup_k = (clean_item["obs_key"], clean_item["obs_kind"], day_s)
        with self._lock:
            if dedup_k in self._seen_keys:
                self.stats["dropped_dedup"] += 1
                return False
            if len(self._seen_keys) >= 4096:
                self._seen_keys = {k for k in self._seen_keys if k[2] == day_s}
            self._seen_keys.add(dedup_k)
            self._queue.append(clean_item)
            self.stats["enqueued"] += 1
            return True

    def _build_observations_from_event(self, event: dict, state: Optional[dict]) -> list[dict]:
        if not isinstance(event, dict):
            return []
        ev_type = str(event.get("type") or "").strip().lower()
        if ev_type == "store_shelf":
            return self._handle_store_shelf(event, state)
        if ev_type == "store_buy_diff":
            return self._handle_store_buy_diff(event, state)
        if ev_type == "store_ocr":
            return self._handle_store_ocr(event, state)
        if ev_type == "gasha_pool":
            return self._handle_gasha_pool(event, state)
        if ev_type == "gasha_buy_diff":
            return self._handle_gasha_buy_diff(event, state)
        if ev_type == "gasha_ocr":
            return self._handle_gasha_ocr(event, state)
        if ev_type == "gasha_card":
            return self._handle_gasha_card(event, state)
        if ev_type == "event_branch_diff":
            return self._handle_event_branch_diff(event, state)
        if ev_type == "wish_task_obs":
            return self._handle_wish_task_obs(event, state)
        if ev_type == "skill_choice":
            return self._handle_skill_choice(event, state)
        if ev_type == "unknown_entity":
            return self._handle_unknown_entity(event, state)
        return []

    def _handle_store_shelf(self, event: dict, state: Optional[dict]) -> list[dict]:
        fam = _resolve_chapter_family(event, state)
        lineup = _extract_lineup_ids(event, state)
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        items_in = event.get("items")
        if not isinstance(items_in, list):
            items_in = [event]

        results: list[dict] = []
        for entry in items_in:
            if not isinstance(entry, dict):
                continue
            raw_iid = entry.get("item_id", entry.get("edu_item_id"))
            if not _is_strict_int(raw_iid) or raw_iid <= 0:
                continue
            iid = int(raw_iid)
            if not is_valid_store_item_id_for_crowd(iid, fam):
                continue
            if iid in KNOWN_SHIRAKAMI_STORE_IDS:
                continue
            if fam == "blizzard" and iid in cc.BLIZZARD_STORE_ITEM_CATALOG:
                continue
            if fam == "ch5" and iid in cc.STORE_ITEM_CATALOG:
                continue
            if lookup_overlay_store_item(iid, fam) is not None:
                continue

            has_disc = bool(
                entry.get("has_discount")
                or event.get("has_discount")
                or entry.get("is_restock_slot")
                or event.get("activity_discount")
                or (lineup & STORE_DISCOUNT_CHAR_IDS)
            )
            if "price_clean" in entry:
                price_clean = bool(entry["price_clean"]) and not has_disc
            elif "price_clean" in event:
                price_clean = bool(event["price_clean"]) and not has_disc
            else:
                price_clean = not has_disc

            payload: dict[str, Any] = {
                "item_id": iid,
                "price_clean": price_clean,
            }
            if _is_strict_int(round_num) and round_num > 0:
                payload["round"] = int(round_num)
            raw_price = entry.get("price", entry.get("edu_item_price"))
            if _is_strict_int(raw_price) and raw_price >= 0:
                if price_clean:
                    payload["price"] = int(raw_price)
                else:
                    payload["price_paid"] = int(raw_price)

            results.append({
                "obs_key": f"store:{fam}:{iid}",
                "obs_kind": "unknown_id",
                "chapter_family": fam,
                "clean_grade": "info_only",
                "conflict_local": 0,
                "payload": payload,
            })
        return results

    def _handle_store_buy_diff(self, event: dict, state: Optional[dict]) -> list[dict]:
        raw_iid = event.get("item_id", event.get("edu_item_id"))
        if not _is_strict_int(raw_iid) or raw_iid <= 0:
            return []
        iid = int(raw_iid)
        fam = _resolve_chapter_family(event, state)
        if not is_valid_store_item_id_for_crowd(iid, fam):
            return []
        if iid in KNOWN_SHIRAKAMI_STORE_IDS:
            return []
        lineup = _extract_lineup_ids(event, state)
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)

        static_meta = (
            cc.BLIZZARD_STORE_ITEM_CATALOG.get(iid)
            if fam == "blizzard"
            else (cc.STORE_ITEM_CATALOG.get(iid) if fam == "ch5" else None)
        )
        is_known_static = static_meta is not None
        overlay_meta = None if is_known_static else lookup_overlay_store_item(iid, fam)
        eff_meta = static_meta or overlay_meta

        # 门禁 1：原子单步检查（严禁多件合并、跨回合、赠礼/小灯插队污染数值差分）
        buy_num = event.get("buy_num", 1)
        atomic_clean = (
            bool(event.get("atomic_clean", False))
            and _is_strict_int(buy_num)
            and buy_num == 1
            and not bool(event.get("triggered_gift_item", False))
            and not bool(event.get("lamp_event_interleaved", False))
            and not bool(event.get("round_changed", False))
            and not bool(event.get("stage_changed", False))
            and not bool(event.get("story_choice_interleaved", False))
            and not bool(event.get("lock_folded_multi", False))
        )

        has_disc = bool(
            event.get("has_discount")
            or event.get("is_restock_slot")
            or event.get("activity_discount")
            or (lineup & STORE_DISCOUNT_CHAR_IDS)
        )
        if "price_clean" in event:
            price_clean = bool(event["price_clean"]) and not has_disc
        else:
            price_clean = not has_disc
        has_cashback = bool(event.get("has_cashback")) or bool(lineup & STORE_CASHBACK_CHAR_IDS)

        restock_pct = int(event.get("restock_effect_pct") or 0) if _is_strict_int(event.get("restock_effect_pct")) else 0
        if "has_store_talent_modifier" in event:
            has_store_talent_mod = bool(event["has_store_talent_modifier"]) or (restock_pct > 0)
        else:
            has_store_talent_mod = bool(lineup & STORE_EFFECT_MODIFIER_CHAR_IDS) or (restock_pct > 0)

        raw_price = event.get("price_paid", event.get("price"))
        price_i = int(raw_price) if (_is_strict_int(raw_price) and raw_price >= 0) else None

        if not atomic_clean:
            # 非原子单步：未知项仅降级报 unknown_id (info_only)，绝不报 store_diff；已知项直接丢弃
            if not is_known_static and overlay_meta is None:
                payload_unk: dict[str, Any] = {
                    "item_id": iid,
                    "price_clean": price_clean,
                }
                if _is_strict_int(round_num) and round_num > 0:
                    payload_unk["round"] = int(round_num)
                if price_i is not None:
                    payload_unk["price" if price_clean else "price_paid"] = price_i
                return [{
                    "obs_key": f"store:{fam}:{iid}",
                    "obs_kind": "unknown_id",
                    "chapter_family": fam,
                    "clean_grade": "info_only",
                    "conflict_local": 0,
                    "payload": payload_unk,
                }]
            return []

        known_prob = is_known_probabilistic_store_item(iid, eff_meta)
        stat_deltas, clean_stat = _extract_stat_deltas_and_clean(event, state)
        prop_max_deltas = _extract_prop_max_deltas(event)
        ps_delta, ps_before, ps_after, ps_cap, clean_ps = _extract_ps_and_clean(event, state)
        max_ps_delta = event.get("max_ps_delta")
        max_ps_delta_i: Optional[int] = None
        if _is_strict_int(max_ps_delta) and max_ps_delta != 0 and -100 <= int(max_ps_delta) <= 100:
            max_ps_delta_i = int(max_ps_delta)
        elif (
            event.get("ps_max_confirmed") is True
            and _is_strict_int(event.get("ps_cap_before"))
            and _is_strict_int(event.get("ps_cap_after"))
        ):
            diff_cap = int(event["ps_cap_after"]) - int(event["ps_cap_before"])
            if diff_cap != 0 and -100 <= diff_cap <= 100:
                max_ps_delta_i = diff_cap
        states_added = _extract_int_list(event.get("states_added"))
        gold_delta = event.get("gold_delta")
        gold_delta_i = int(gold_delta) if _is_strict_int(gold_delta) else None

        raw_eff66 = event.get("eff66_s2")
        if raw_eff66 is None and isinstance(state, dict):
            raw_eff66 = state.get("store_extra_effect_pct", 0)
        eff66_s2 = max(0, int(raw_eff66)) if _is_strict_int(raw_eff66) else 0
        if fam != "blizzard":
            eff66_s2 = 0

        ppa_bucket, ppa_pct, bucket_unambiguous = _resolve_store_ppa_bucket_and_pct(
            event, state, fam, eff_meta
        )
        eff_ppa_for_stat = ppa_pct if fam == "blizzard" else 0
        eff66_for_stat = eff66_s2 if fam == "blizzard" else 0
        stat_mult_num = (100 + eff_ppa_for_stat + eff66_for_stat) if fam == "blizzard" else 100
        ps_mult_num = (100 + eff66_s2) if fam == "blizzard" else 100
        mult_den = 100

        pos_stats = {k: v for k, v in stat_deltas.items() if v > 0}
        neg_stats = {k: v for k, v in stat_deltas.items() if v < 0}

        # 反算属性区间（仅当 clean_stat=True 且无负属性扣减；雪原严格走分开 floor 公式）
        inferred_mode: Optional[str] = None
        inferred_stat: Optional[int] = None
        stat_base_iv: Optional[tuple[int, int]] = None
        per_stat_iv: Optional[tuple[int, int]] = None
        if pos_stats and not neg_stats and clean_stat:
            if len(pos_stats) == 1:
                st_k, st_d = next(iter(pos_stats.items()))
                inferred_mode = "single"
                inferred_stat = st_k
                stat_base_iv = invert_split_floor_interval(st_d, eff_ppa_for_stat, eff66_for_stat, mult_den)
            elif len(pos_stats) in (2, 5, 6):
                inferred_mode = {2: "multi", 5: "all_5", 6: "all_6"}[len(pos_stats)]
                ivs = [
                    invert_split_floor_interval(d, eff_ppa_for_stat, eff66_for_stat, mult_den)
                    for d in pos_stats.values()
                ]
                if all(iv is not None for iv in ivs):
                    st_status, inter_iv = intersect_intervals([iv for iv in ivs if iv is not None])
                    if st_status in ("UNIQUE", "NARROW_RANGE") and inter_iv is not None:
                        per_stat_iv = inter_iv
                        stat_base_iv = inter_iv

        # 反算体力区间（仅吃 eff66_s2，绝不吃 store_ppa！）
        ps_iv: Optional[tuple[int, int]] = None
        if ps_delta > 0 and clean_ps:
            ps_iv = invert_floor_mult_interval(ps_delta, ps_mult_num, mult_den)

        # ---- 分支 A：静态表已知项 —— 极端严格冲突检测（零误报） ----
        if is_known_static:
            if known_prob or has_store_talent_mod:
                return []

            conflict_reason = ""
            local_expected: Optional[int] = None
            use_mult_num = 100
            primary_iv: Optional[tuple[int, int]] = None

            if _is_pure_deterministic_store_stamina(static_meta):
                if not clean_ps or stat_deltas:
                    return []
                exp_ps_base = int(static_meta["ps"])
                exp_ps_eff = (exp_ps_base * ps_mult_num) // mult_den
                use_mult_num = ps_mult_num
                if ps_delta <= 0:
                    conflict_reason = f"ps_zero_expected_{exp_ps_eff}"
                    local_expected = exp_ps_base
                elif ps_iv is None or not (ps_iv[0] <= exp_ps_base <= ps_iv[1]):
                    conflict_reason = f"ps_mismatch:{ps_delta}!=exp({exp_ps_eff})"
                    local_expected = exp_ps_base
                    primary_iv = ps_iv
                else:
                    return []

            elif _is_pure_deterministic_store_stat(static_meta):
                if not clean_stat or not bucket_unambiguous or ps_delta != 0 or neg_stats:
                    return []
                mode = str(static_meta["mode"])
                use_mult_num = stat_mult_num
                if mode == "single":
                    exp_stat = int(static_meta["stat"])
                    exp_base = int(static_meta["gain"])
                    exp_eff = (
                        cc.calc_blizzard_store_boosted(exp_base, eff_ppa_for_stat, eff66_pct=eff66_for_stat)
                        if fam == "blizzard"
                        else exp_base
                    )
                    if len(pos_stats) == 1 and exp_stat in pos_stats:
                        obs_v = pos_stats[exp_stat]
                        if stat_base_iv is None or not (stat_base_iv[0] <= exp_base <= stat_base_iv[1]):
                            conflict_reason = f"stat_mismatch:{obs_v}!=exp({exp_eff})"
                            local_expected = exp_base
                            primary_iv = stat_base_iv
                        else:
                            return []
                    else:
                        # 额外校验目标维本身是否未满顶/未过1200，防止顶格导致的 0 增量误报
                        props_after = _to_int_stat_map(event.get("props_after")) or (
                            _to_int_stat_map(state.get("props")) if isinstance(state, dict) else {}
                        )
                        prop_max_after = _to_int_stat_map(event.get("prop_max_after")) or (
                            _to_int_stat_map(state.get("prop_max")) if isinstance(state, dict) else {}
                        )
                        cur_exp_v = props_after.get(exp_stat)
                        cap_exp_v = prop_max_after.get(exp_stat)
                        if cur_exp_v is None or cur_exp_v >= 1200 or (cap_exp_v is not None and cur_exp_v >= cap_exp_v):
                            return []
                        conflict_reason = f"stat_dim_mismatch:exp_{exp_stat}"
                        local_expected = exp_base
                        primary_iv = stat_base_iv
                else:
                    exp_cnt = 6 if mode == "all_6" else 5
                    exp_per = int(static_meta["per_stat"])
                    exp_eff = (
                        cc.calc_blizzard_store_boosted(exp_per, eff_ppa_for_stat, eff66_pct=eff66_for_stat)
                        if fam == "blizzard"
                        else exp_per
                    )
                    # 要求全部 6 维都明确 < 1200 且 < prop_max，避免部分维度顶格误报
                    props_after = _to_int_stat_map(event.get("props_after")) or (
                        _to_int_stat_map(state.get("props")) if isinstance(state, dict) else {}
                    )
                    prop_max_after = _to_int_stat_map(event.get("prop_max_after")) or (
                        _to_int_stat_map(state.get("prop_max")) if isinstance(state, dict) else {}
                    )
                    if len(props_after) < exp_cnt:
                        return []
                    for k_chk, v_chk in props_after.items():
                        if v_chk >= 1200 or (k_chk in prop_max_after and v_chk >= prop_max_after[k_chk]):
                            return []
                    if len(pos_stats) == exp_cnt and per_stat_iv is not None and (per_stat_iv[0] <= exp_per <= per_stat_iv[1]):
                        return []
                    conflict_reason = f"multi_stat_mismatch:exp_per({exp_eff})"
                    local_expected = exp_per
                    primary_iv = per_stat_iv
            else:
                return []

            payload_cf: dict[str, Any] = {
                "item_id": iid,
                "price_clean": price_clean,
                "eff66_s2": eff66_s2,
                "mult_num": use_mult_num,
                "mult_den": mult_den,
                "clean_stat": clean_stat,
                "clean_ps": clean_ps,
                "known_probabilistic": False,
                "has_cashback": has_cashback,
                "local_expected": local_expected,
                "local_conflict_reason": conflict_reason[:120],
            }
            if _is_strict_int(round_num) and round_num > 0:
                payload_cf["round"] = int(round_num)
            if price_i is not None:
                payload_cf["price" if price_clean else "price_paid"] = price_i
            if ppa_bucket is not None and _is_pure_deterministic_store_stat(static_meta):
                payload_cf["ppa_bucket"] = ppa_bucket
                payload_cf["ppa_pct"] = ppa_pct
            if stat_deltas:
                payload_cf["stat_deltas"] = {str(k): v for k, v in sorted(stat_deltas.items())}
            if ps_delta != 0:
                payload_cf["ps_delta"] = ps_delta
                if ps_before is not None:
                    payload_cf["ps_before"] = ps_before
                if ps_after is not None:
                    payload_cf["ps_after"] = ps_after
                if ps_cap is not None:
                    payload_cf["ps_cap"] = ps_cap
            if primary_iv is not None:
                payload_cf["base_lo"] = primary_iv[0]
                payload_cf["base_hi"] = primary_iv[1]
            if per_stat_iv is not None:
                payload_cf["inferred_per_stat_lo"] = per_stat_iv[0]
                payload_cf["inferred_per_stat_hi"] = per_stat_iv[1]
            if ps_iv is not None:
                payload_cf["inferred_ps_lo"] = ps_iv[0]
                payload_cf["inferred_ps_hi"] = ps_iv[1]
            if inferred_mode:
                payload_cf["inferred_mode"] = inferred_mode
            if inferred_stat is not None:
                payload_cf["inferred_stat"] = inferred_stat

            return [{
                "obs_key": f"store:{fam}:{iid}",
                "obs_kind": "store_diff",
                "chapter_family": fam,
                "clean_grade": "gold",
                "conflict_local": 1,
                "payload": payload_cf,
            }]

        # ---- 分支 B：未知商品买后差分 ----
        is_pure_ps_obs = (ps_delta > 0) and (not stat_deltas)
        is_stat_obs = bool(pos_stats) and (not neg_stats)

        if has_store_talent_mod or known_prob:
            clean_grade = "info_only"
        elif is_stat_obs and clean_stat and stat_base_iv is not None:
            clean_grade = "gold" if bucket_unambiguous else "silver"
        elif is_pure_ps_obs and clean_ps and ps_iv is not None:
            clean_grade = "gold"
        elif max_ps_delta_i is not None or states_added or prop_max_deltas or (gold_delta_i is not None and not has_cashback and price_clean):
            clean_grade = "silver"
        else:
            clean_grade = "info_only"

        use_mult_num = ps_mult_num if is_pure_ps_obs else stat_mult_num
        payload_u: dict[str, Any] = {
            "item_id": iid,
            "price_clean": price_clean,
            "eff66_s2": eff66_s2,
            "mult_num": use_mult_num,
            "mult_den": mult_den,
            "clean_stat": clean_stat,
            "clean_ps": clean_ps,
            "known_probabilistic": known_prob,
            "has_cashback": has_cashback,
        }
        if _is_strict_int(round_num) and round_num > 0:
            payload_u["round"] = int(round_num)
        if price_i is not None:
            payload_u["price" if price_clean else "price_paid"] = price_i
        if gold_delta_i is not None and not has_cashback:
            payload_u["gold_delta"] = gold_delta_i
        if fam == "blizzard" and not is_pure_ps_obs and ppa_bucket is not None:
            payload_u["ppa_bucket"] = ppa_bucket
            payload_u["ppa_pct"] = ppa_pct
        if stat_deltas:
            payload_u["stat_deltas"] = {str(k): v for k, v in sorted(stat_deltas.items())}
        if prop_max_deltas:
            payload_u["prop_max_deltas"] = prop_max_deltas
        if states_added:
            payload_u["states_added"] = states_added
        if ps_delta != 0:
            payload_u["ps_delta"] = ps_delta
            if ps_before is not None:
                payload_u["ps_before"] = ps_before
            if ps_after is not None:
                payload_u["ps_after"] = ps_after
            if ps_cap is not None:
                payload_u["ps_cap"] = ps_cap
        if max_ps_delta_i is not None:
            payload_u["max_ps_delta"] = max_ps_delta_i

        # 仅在卫生门禁全部通过且无角色天赋干扰时附带反算区间，严防脏区间污染共识
        if not has_store_talent_mod and not known_prob:
            if is_stat_obs and clean_stat and stat_base_iv is not None:
                payload_u["base_lo"] = stat_base_iv[0]
                payload_u["base_hi"] = stat_base_iv[1]
                if inferred_mode:
                    payload_u["inferred_mode"] = inferred_mode
                if inferred_stat is not None:
                    payload_u["inferred_stat"] = inferred_stat
                if per_stat_iv is not None:
                    payload_u["inferred_per_stat_lo"] = per_stat_iv[0]
                    payload_u["inferred_per_stat_hi"] = per_stat_iv[1]
            elif is_pure_ps_obs and clean_ps and ps_iv is not None:
                payload_u["base_lo"] = ps_iv[0]
                payload_u["base_hi"] = ps_iv[1]
                payload_u["inferred_ps_lo"] = ps_iv[0]
                payload_u["inferred_ps_hi"] = ps_iv[1]

        return [{
            "obs_key": f"store:{fam}:{iid}",
            "obs_kind": "store_diff",
            "chapter_family": fam,
            "clean_grade": clean_grade,
            "conflict_local": 0,
            "payload": payload_u,
        }]

    def _handle_gasha_pool(self, event: dict, state: Optional[dict]) -> list[dict]:
        fam = _resolve_chapter_family(event, state)
        lineup = _extract_lineup_ids(event, state)
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        items_in = event.get("items")
        if not isinstance(items_in, list):
            items_in = [event]

        sels = (state or {}).get("weekend_selections") if isinstance(state, dict) else None
        act_disc = isinstance(sels, dict) and isinstance(sels.get(17), dict) and sels[17].get("status") == 2

        results: list[dict] = []
        for entry in items_in:
            if not isinstance(entry, dict):
                continue
            raw_cid = entry.get("cfg_id")
            if not _is_strict_int(raw_cid) or raw_cid <= 0:
                continue
            cid = int(raw_cid)
            trans_list = _extract_int_list(entry.get("trans_id_list"), max_len=6)

            if fam == "blizzard" and 30000 <= cid <= 39999:
                st_base, _ = cc.resolve_blizzard_gashapon_base_and_tier(cid, trans_id_list=trans_list)
                if st_base is not None:
                    continue
                if lookup_overlay_blizzard_gasha(cid, trans_id_list=trans_list) is not None:
                    continue
            else:
                norm_b, _ = _normalize_legacy_gasha_id(cid)
                if norm_b in cc.GASHAPON_CFG_NOTES:
                    continue

            has_disc = bool(
                entry.get("has_discount")
                or event.get("has_discount")
                or act_disc
                or (lineup & GASHA_DISCOUNT_CHAR_IDS)
            )
            if "price_clean" in entry:
                price_clean = bool(entry["price_clean"]) and not has_disc
            elif "price_clean" in event:
                price_clean = bool(event["price_clean"]) and not has_disc
            else:
                price_clean = not has_disc

            payload: dict[str, Any] = {
                "cfg_id": cid,
                "price_clean": price_clean,
            }
            if _is_strict_int(round_num) and round_num > 0:
                payload["round"] = int(round_num)
            raw_price = entry.get("price")
            if _is_strict_int(raw_price) and raw_price >= 0:
                payload["price" if price_clean else "price_paid"] = int(raw_price)
            raw_mates = entry.get("mates")
            if _is_strict_int(raw_mates) and raw_mates >= 0:
                payload["mates"] = int(raw_mates)
            if trans_list:
                payload["trans_id_list"] = trans_list

            results.append({
                "obs_key": f"gasha:{fam}:{cid}",
                "obs_kind": "unknown_id",
                "chapter_family": fam,
                "clean_grade": "info_only",
                "conflict_local": 0,
                "payload": payload,
            })
        return results

    def _handle_gasha_buy_diff(self, event: dict, state: Optional[dict]) -> list[dict]:
        raw_cid = event.get("cfg_id")
        if not _is_strict_int(raw_cid) or raw_cid <= 0:
            return []
        cid = int(raw_cid)
        fam = _resolve_chapter_family(event, state)
        lineup = _extract_lineup_ids(event, state)
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        trans_list = _extract_int_list(event.get("trans_id_list"), max_len=6)

        if fam == "blizzard" and 30000 <= cid <= 39999:
            base_cid, upg_tier = cc.resolve_blizzard_gashapon_base_and_tier(cid, trans_id_list=trans_list)
            is_known_static = base_cid is not None
            overlay_hit = None if is_known_static else lookup_overlay_blizzard_gasha(cid, trans_id_list=trans_list)
            if not is_known_static and overlay_hit is None:
                spec_hit = lookup_overlay_gasha_spec(cid, fam, trans_id_list=trans_list)
                if isinstance(spec_hit, dict) and not spec_hit.get("provisional"):
                    overlay_hit = spec_hit
        else:
            base_cid, upg_tier = _normalize_legacy_gasha_id(cid)
            is_known_static = base_cid in cc.GASHAPON_CFG_NOTES
            if not is_known_static:
                base_cid = None
            overlay_hit = None
            if not is_known_static:
                spec_hit = lookup_overlay_gasha_spec(cid, fam, trans_id_list=trans_list)
                if isinstance(spec_hit, dict) and not spec_hit.get("provisional"):
                    overlay_hit = spec_hit

        if _is_strict_int(event.get("upgrade_tier")) and int(event["upgrade_tier"]) in (0, 1, 2):
            upg_tier = max(upg_tier, int(event["upgrade_tier"]))

        atomic_clean = bool(event.get("atomic_clean", False))
        mates = int(event.get("mates", 0) or 0) if _is_strict_int(event.get("mates", 0)) else 1
        has_ponto = bool(event.get("has_ponto", False)) or (GASHA_PONTO_CHAR_ID in lineup)
        gasha_pool_stale = bool(
            event.get("gasha_pool_stale", (state or {}).get("gasha_pool_stale", False) if isinstance(state, dict) else False)
        )
        talent_pct = int(event.get("talent_mult_pct", 0) or 0) if _is_strict_int(event.get("talent_mult_pct", 0)) else 0
        if "has_gacha_talent_modifier" in event:
            has_talent_mod = bool(event["has_gacha_talent_modifier"]) or has_ponto or (talent_pct != 0)
        else:
            has_talent_mod = has_ponto or bool(lineup & GACHA_TALENT_MODIFIER_CHAR_IDS) or (talent_pct != 0)

        sels = (state or {}).get("weekend_selections") if isinstance(state, dict) else None
        act_disc = isinstance(sels, dict) and isinstance(sels.get(17), dict) and sels[17].get("status") == 2
        has_disc = bool(event.get("has_discount") or act_disc or (lineup & GASHA_DISCOUNT_CHAR_IDS))
        if "price_clean" in event:
            price_clean = bool(event["price_clean"]) and not has_disc
        else:
            price_clean = not has_disc

        raw_price = event.get("price_paid", event.get("price"))
        price_i = int(raw_price) if (_is_strict_int(raw_price) and raw_price >= 0) else 0

        # 兼容读取 max_ps_delta，或在仅提供 ps_cap_before/ps_cap_after 且 ps_max_confirmed=True 时自动推导
        max_ps_delta_i: Optional[int] = None
        ps_max_confirmed = bool(event.get("ps_max_confirmed", False))
        raw_mpd = event.get("max_ps_delta")
        if _is_strict_int(raw_mpd):
            if ("ps_max_confirmed" not in event) or ps_max_confirmed:
                max_ps_delta_i = int(raw_mpd)
        else:
            cap_before = event.get("ps_cap_before")
            cap_after = event.get("ps_cap_after")
            if ps_max_confirmed and _is_strict_int(cap_before) and _is_strict_int(cap_after):
                max_ps_delta_i = int(cap_after) - int(cap_before)
        if max_ps_delta_i is not None and not (-100 <= max_ps_delta_i <= 100):
            max_ps_delta_i = None

        gasha_gold_gate = (
            atomic_clean
            and mates == 0
            and (not has_ponto)
            and (not gasha_pool_stale)
            and (not has_talent_mod)
        )

        # 未通过 gold 门禁：
        # - 已知扭蛋一律静默丢弃（绝不误报暗改）；
        # - 未知扭蛋若满足 atomic_clean 且非过期池，则走 silver 纯净边界隔离档（保留纯净结构真值，mates>0 严禁锁维/反算）；
        # - 否则降级为 unknown_id (info_only)。
        if not gasha_gold_gate:
            if is_known_static or overlay_hit is not None:
                return []
            if atomic_clean and (not gasha_pool_stale):
                stat_deltas_s, clean_stat_s = _extract_stat_deltas_and_clean(event, state)
                prop_max_deltas_s = _extract_prop_max_deltas(event)
                ps_delta_s, ps_before_s, ps_after_s, ps_cap_s, clean_ps_s = _extract_ps_and_clean(event, state)
                states_added_s = _extract_int_list(event.get("states_added"))
                gold_delta_raw_s = event.get("gold_delta")
                gold_delta_s = int(gold_delta_raw_s) if _is_strict_int(gold_delta_raw_s) else None
                # 核心纯净边界：mates > 0 或 has_ponto 时队友/碰头可能附赠额外属性维/精力/金币，
                # 强制 clean_stat=False, clean_ps=False，绝不计算/写入 base_lo/base_hi/inferred_*！
                eff_clean_stat_s = False if (mates > 0 or has_ponto) else clean_stat_s
                eff_clean_ps_s = False if (mates > 0 or has_ponto) else clean_ps_s
                has_any_signal = bool(
                    prop_max_deltas_s
                    or (max_ps_delta_i is not None and max_ps_delta_i != 0)
                    or states_added_s
                    or stat_deltas_s
                    or ps_delta_s != 0
                    or (gold_delta_s is not None and gold_delta_s != 0)
                )
                if has_any_signal:
                    payload_sv: dict[str, Any] = {
                        "cfg_id": cid,
                        "mates": max(0, mates),
                        "has_ponto": has_ponto,
                        "price_clean": price_clean,
                        "atomic_clean": True,
                        "clean_stat": eff_clean_stat_s,
                        "clean_ps": eff_clean_ps_s,
                    }
                    if _is_strict_int(round_num) and round_num > 0:
                        payload_sv["round"] = int(round_num)
                    if raw_price is not None and _is_strict_int(raw_price) and raw_price >= 0:
                        payload_sv["price" if price_clean else "price_paid"] = int(raw_price)
                    if trans_list:
                        payload_sv["trans_id_list"] = trans_list
                    if prop_max_deltas_s:
                        payload_sv["prop_max_deltas"] = prop_max_deltas_s
                    if max_ps_delta_i is not None and max_ps_delta_i != 0:
                        payload_sv["max_ps_delta"] = max_ps_delta_i
                    if states_added_s:
                        payload_sv["states_added"] = states_added_s
                    if stat_deltas_s:
                        payload_sv["stat_deltas"] = {str(k): v for k, v in sorted(stat_deltas_s.items())}
                    if gold_delta_s is not None:
                        payload_sv["gold_delta"] = gold_delta_s
                    if ps_delta_s != 0:
                        payload_sv["ps_delta"] = ps_delta_s
                        if ps_before_s is not None:
                            payload_sv["ps_before"] = ps_before_s
                        if ps_after_s is not None:
                            payload_sv["ps_after"] = ps_after_s
                        if ps_cap_s is not None:
                            payload_sv["ps_cap"] = ps_cap_s
                    return [{
                        "obs_key": f"gasha:{fam}:{cid}",
                        "obs_kind": "gasha_diff",
                        "chapter_family": fam,
                        "clean_grade": "silver",
                        "conflict_local": 0,
                        "payload": payload_sv,
                    }]

            payload_fb: dict[str, Any] = {
                "cfg_id": cid,
                "mates": max(0, mates),
                "has_ponto": has_ponto,
                "price_clean": price_clean,
            }
            if _is_strict_int(round_num) and round_num > 0:
                payload_fb["round"] = int(round_num)
            if raw_price is not None and _is_strict_int(raw_price) and raw_price >= 0:
                payload_fb["price" if price_clean else "price_paid"] = int(raw_price)
            if trans_list:
                payload_fb["trans_id_list"] = trans_list
            return [{
                "obs_key": f"gasha:{fam}:{cid}",
                "obs_kind": "unknown_id",
                "chapter_family": fam,
                "clean_grade": "info_only",
                "conflict_local": 0,
                "payload": payload_fb,
            }]

        stat_deltas, clean_stat = _extract_stat_deltas_and_clean(event, state)
        prop_max_deltas = _extract_prop_max_deltas(event)
        ps_delta, ps_before, ps_after, ps_cap, clean_ps = _extract_ps_and_clean(event, state)
        states_added = _extract_int_list(event.get("states_added"))
        gold_delta = event.get("gold_delta")
        gold_delta_i = int(gold_delta) if _is_strict_int(gold_delta) else None

        # 实机校验自 src/ev/gacha.py：雪原扭蛋主角属性仅吃 gasha_ppa[bucket]，不吃商店 eff66_s2
        apply_blz_ppa = (fam == "blizzard") and not (20000 <= cid < 30000)
        if apply_blz_ppa:
            ppa_bucket, ppa_pct, bucket_unambiguous = _resolve_gasha_ppa_bucket_and_pct(
                event, state, fam, base_cid, price_i, price_clean
            )
            mult_num = 100 + ppa_pct
        else:
            ppa_bucket, ppa_pct, bucket_unambiguous = None, 0, True
            mult_num = 100
        mult_den = 100

        pos_stats = {k: v for k, v in stat_deltas.items() if v > 0}
        neg_stats = {k: v for k, v in stat_deltas.items() if v < 0}

        inferred_mode: Optional[str] = None
        inferred_stat: Optional[int] = None
        stat_base_iv: Optional[tuple[int, int]] = None
        per_stat_iv: Optional[tuple[int, int]] = None
        if pos_stats and not neg_stats and clean_stat and bucket_unambiguous:
            if len(pos_stats) == 1:
                st_k, st_d = next(iter(pos_stats.items()))
                inferred_mode = "single"
                inferred_stat = st_k
                stat_base_iv = invert_floor_mult_interval(st_d, mult_num, mult_den)
            elif len(pos_stats) in (2, 6):
                inferred_mode = "multi" if len(pos_stats) == 2 else "all_6"
                ivs = [invert_floor_mult_interval(d, mult_num, mult_den) for d in pos_stats.values()]
                if all(iv is not None for iv in ivs):
                    st_status, inter_iv = intersect_intervals([iv for iv in ivs if iv is not None])
                    if st_status in ("UNIQUE", "NARROW_RANGE") and inter_iv is not None:
                        per_stat_iv = inter_iv
                        stat_base_iv = inter_iv

        # ---- 分支 A：已知扭蛋（极端严格防误报） ----
        if is_known_static and base_cid is not None:
            if upg_tier != 0 or not clean_stat or not bucket_unambiguous or neg_stats:
                return []
            g_meta = cc.GASHAPON_CFG_NOTES.get(base_cid)
            if not isinstance(g_meta, dict) or g_meta.get("drain_all_ps"):
                return []

            st_id = int(g_meta.get("stat", 0) or 0)
            gain_v = int(g_meta.get("gain", 0) or 0)
            if gain_v <= 0:
                return []

            conflict_reason = ""
            local_expected: Optional[int] = None
            primary_iv: Optional[tuple[int, int]] = None

            if 101 <= st_id <= 106:
                exp_eff = (gain_v * mult_num) // mult_den
                if len(pos_stats) == 1 and st_id in pos_stats:
                    if stat_base_iv is not None and (stat_base_iv[0] <= gain_v <= stat_base_iv[1]):
                        return []
                    conflict_reason = f"gasha_stat_mismatch:{pos_stats[st_id]}!=exp({exp_eff})"
                    local_expected = gain_v
                    primary_iv = stat_base_iv
                else:
                    return []
            elif base_cid in (1, 2, 3) and gain_v % 6 == 0:
                exp_per = gain_v // 6
                exp_eff = (exp_per * mult_num) // mult_den
                props_after = _to_int_stat_map(event.get("props_after")) or (
                    _to_int_stat_map(state.get("props")) if isinstance(state, dict) else {}
                )
                prop_max_after = _to_int_stat_map(event.get("prop_max_after")) or (
                    _to_int_stat_map(state.get("prop_max")) if isinstance(state, dict) else {}
                )
                if len(props_after) < 6:
                    return []
                for k_chk, v_chk in props_after.items():
                    if v_chk >= 1200 or (k_chk in prop_max_after and v_chk >= prop_max_after[k_chk]):
                        return []
                if len(pos_stats) == 6 and per_stat_iv is not None and (per_stat_iv[0] <= exp_per <= per_stat_iv[1]):
                    return []
                conflict_reason = f"gasha_all6_mismatch:exp_per({exp_eff})"
                local_expected = exp_per
                primary_iv = per_stat_iv
            else:
                return []

            payload_cf: dict[str, Any] = {
                "cfg_id": cid,
                "base_cfg_id": base_cid,
                "upgrade_tier": upg_tier,
                "mates": 0,
                "has_ponto": False,
                "price_clean": price_clean,
                "mult_num": mult_num,
                "mult_den": mult_den,
                "clean_stat": clean_stat,
                "clean_ps": clean_ps,
                "local_expected": local_expected,
                "local_conflict_reason": conflict_reason[:120],
                "stat_deltas": {str(k): v for k, v in sorted(stat_deltas.items())},
            }
            if _is_strict_int(round_num) and round_num > 0:
                payload_cf["round"] = int(round_num)
            if raw_price is not None and _is_strict_int(raw_price) and raw_price >= 0:
                payload_cf["price" if price_clean else "price_paid"] = int(raw_price)
            if ppa_bucket is not None:
                payload_cf["ppa_bucket"] = ppa_bucket
                payload_cf["ppa_pct"] = ppa_pct
            if primary_iv is not None:
                payload_cf["base_lo"] = primary_iv[0]
                payload_cf["base_hi"] = primary_iv[1]
            if trans_list:
                payload_cf["trans_id_list"] = trans_list

            return [{
                "obs_key": f"gasha:{fam}:{cid}",
                "obs_kind": "gasha_diff",
                "chapter_family": fam,
                "clean_grade": "gold",
                "conflict_local": 1,
                "payload": payload_cf,
            }]

        # ---- 分支 B：未知扭蛋买后差分 ----
        if pos_stats and not neg_stats and clean_stat and bucket_unambiguous and stat_base_iv is not None:
            clean_grade = "gold"
        elif pos_stats and not neg_stats and clean_stat and not bucket_unambiguous:
            clean_grade = "silver"
        elif states_added or prop_max_deltas or (max_ps_delta_i is not None and max_ps_delta_i != 0) or (ps_delta != 0 and clean_ps):
            clean_grade = "silver"
        else:
            clean_grade = "info_only"

        payload_g: dict[str, Any] = {
            "cfg_id": cid,
            "mates": 0,
            "has_ponto": False,
            "price_clean": price_clean,
            "atomic_clean": True,
            "mult_num": mult_num,
            "mult_den": mult_den,
            "clean_stat": clean_stat,
            "clean_ps": clean_ps,
        }
        if _is_strict_int(round_num) and round_num > 0:
            payload_g["round"] = int(round_num)
        if raw_price is not None and _is_strict_int(raw_price) and raw_price >= 0:
            payload_g["price" if price_clean else "price_paid"] = int(raw_price)
        if ppa_bucket is not None:
            payload_g["ppa_bucket"] = ppa_bucket
            payload_g["ppa_pct"] = ppa_pct
        if trans_list:
            payload_g["trans_id_list"] = trans_list
        if stat_deltas:
            payload_g["stat_deltas"] = {str(k): v for k, v in sorted(stat_deltas.items())}
        if prop_max_deltas:
            payload_g["prop_max_deltas"] = prop_max_deltas
        if max_ps_delta_i is not None and max_ps_delta_i != 0:
            payload_g["max_ps_delta"] = max_ps_delta_i
        if states_added:
            payload_g["states_added"] = states_added
        if gold_delta_i is not None:
            payload_g["gold_delta"] = gold_delta_i
        if ps_delta != 0:
            payload_g["ps_delta"] = ps_delta
            if ps_before is not None:
                payload_g["ps_before"] = ps_before
            if ps_after is not None:
                payload_g["ps_after"] = ps_after
            if ps_cap is not None:
                payload_g["ps_cap"] = ps_cap
        if clean_grade == "gold" and stat_base_iv is not None:
            payload_g["base_lo"] = stat_base_iv[0]
            payload_g["base_hi"] = stat_base_iv[1]
            if inferred_mode:
                payload_g["inferred_mode"] = inferred_mode
            if inferred_stat is not None:
                payload_g["inferred_stat"] = inferred_stat
            if per_stat_iv is not None:
                payload_g["inferred_per_stat_lo"] = per_stat_iv[0]
                payload_g["inferred_per_stat_hi"] = per_stat_iv[1]

        return [{
            "obs_key": f"gasha:{fam}:{cid}",
            "obs_kind": "gasha_diff",
            "chapter_family": fam,
            "clean_grade": clean_grade,
            "conflict_local": 0,
            "payload": payload_g,
        }]

    def _handle_gasha_ocr(self, event: dict, state: Optional[dict]) -> list[dict]:
        raw_cid = event.get("cfg_id", event.get("orig_cfg_id"))
        base_id = event.get("base_cfg_id")
        upg_tier = event.get("upgrade_tier", 0)
        conf = event.get("confidence", 0.0)
        if not (_is_strict_int(raw_cid) and raw_cid > 0):
            return []
        if not (_is_strict_int(base_id) and base_id in cc.GASHAPON_CFG_NOTES):
            return []
        if not (_is_strict_int(upg_tier) and upg_tier in (0, 1, 2)):
            return []
        if not _is_finite_num(conf) or float(conf) < MIN_GASHA_OCR_CONFIDENCE:
            return []

        cid = int(raw_cid)
        fam = _resolve_chapter_family(event, state)
        trans_list = _extract_int_list(event.get("trans_id_list"), max_len=6)

        # 防自污染与近似模板降级双门禁：拒绝 HUD 占位符脏标题（# 30xxx / 彐0xxx）及近似兜底映射上报 gold
        raw_title = event.get("title")
        raw_reason = event.get("reason")
        if is_polluted_gasha_ocr_title(raw_title, cfg_id=cid):
            return []
        if is_approx_gasha_ocr_reason(raw_reason):
            return []

        # 静态表已收录的无需再报 OCR 补录
        if fam == "blizzard" and 30000 <= cid <= 39999:
            st_base, _ = cc.resolve_blizzard_gashapon_base_and_tier(cid, trans_id_list=trans_list)
            if st_base is not None:
                return []
            # 雪原专属新蛋族 (30301..30336) 硬隔离：严禁纯 OCR 上报映射到任何老扭蛋 ID (<30000)
            if is_blizzard_exclusive_gasha_id(cid) and int(base_id) < 30000:
                return []

        payload: dict[str, Any] = {
            "cfg_id": cid,
            "base_cfg_id": int(base_id),
            "upgrade_tier": int(upg_tier),
            "confidence": round(min(1.0, float(conf)), 4),
        }
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        if _is_strict_int(round_num) and round_num > 0:
            payload["round"] = int(round_num)
        raw_price = event.get("price")
        if _is_strict_int(raw_price) and raw_price >= 0:
            price_clean = bool(event.get("price_clean", True))
            payload["price_clean"] = price_clean
            payload["price" if price_clean else "price_paid"] = int(raw_price)
        if trans_list:
            payload["trans_id_list"] = trans_list
        for txt_k in ("tier_color", "title", "reason"):
            val = event.get(txt_k)
            if isinstance(val, str) and val.strip():
                s_val = val.strip()[:MAX_PAYLOAD_STR_LEN]
                if txt_k == "tier_color" and s_val.lower() == "unknown":
                    continue
                # 保留原文交由隐私门禁 2 强化拦截（若含路径/UID/token 整条拒发）
                payload[txt_k] = s_val

        return [{
            "obs_key": f"gasha:{fam}:{cid}",
            "obs_kind": "gasha_ocr",
            "chapter_family": fam,
            "clean_grade": "gold",
            "conflict_local": 0,
            "payload": payload,
        }]

    def _handle_gasha_card(self, event: dict, state: Optional[dict]) -> list[dict]:
        """
        v2 解耦扭蛋卡面观测构造器（obs_kind='gasha_card'）：
        强制落实四重防误截硬闸 + 第 5 条雪原 PPA 紫泡剥离真机排雷规则：
        1. 前景焦点硬闸（foreground_verified 必须显式为 True）；
        2. UI 选框锚点 + 日志 price 一致硬闸（ui_anchor_verified & price_aligned）；
        3. 仅未知 ID 触发（静态表、blizzard_gashapon 与非 provisional gasha_specs 均未命中）；
        4. card_desc 先合并空白并剥离 PPA 紫泡，再与 card_title 一并过反聊天与强化隐私校验。
        """
        raw_cid = event.get("cfg_id", event.get("orig_cfg_id"))
        if not (_is_strict_int(raw_cid) and raw_cid > 0):
            return []
        cid = int(raw_cid)

        # 硬闸 1 & 2：前景焦点 + UI 结构锚点 + 价格一致（全部 fail-closed，缺省一律拒收）
        if not bool(event.get("foreground_verified", False)):
            return []
        if not bool(event.get("ui_anchor_verified", False)) or not bool(event.get("price_aligned", False)):
            return []

        fam = _resolve_chapter_family(event, state)
        trans_list = _extract_int_list(event.get("trans_id_list"), max_len=6)

        # 硬闸 3：仅未知 ID 触发
        if fam == "blizzard" and 30000 <= cid <= 39999:
            st_base, _ = cc.resolve_blizzard_gashapon_base_and_tier(cid, trans_id_list=trans_list)
            if st_base is not None:
                return []
            if lookup_overlay_blizzard_gasha(cid, trans_id_list=trans_list) is not None:
                return []
            ov_spec = lookup_overlay_gasha_spec(cid, fam, trans_id_list=trans_list)
            if isinstance(ov_spec, dict) and not ov_spec.get("provisional"):
                return []
        else:
            base_legacy, _ = _normalize_legacy_gasha_id(cid)
            if base_legacy in cc.GASHAPON_CFG_NOTES:
                return []
            ov_spec = lookup_overlay_gasha_spec(cid, fam, trans_id_list=trans_list)
            if isinstance(ov_spec, dict) and not ov_spec.get("provisional"):
                return []

        # 硬闸 4 + 第 5 条真机排雷：剥离雪原 PPA 紫泡并拦截聊天文本/隐私
        raw_title = str(event.get("card_title", event.get("title")) or "").strip()
        raw_desc = normalize_card_desc_text(event.get("card_desc", event.get("body") or ""))
        if not is_safe_card_title(raw_title) or is_polluted_gasha_ocr_title(raw_title, cfg_id=cid):
            return []
        if not is_safe_card_desc(raw_desc):
            return []

        lineup = _extract_lineup_ids(event, state)
        sels = (state or {}).get("weekend_selections") if isinstance(state, dict) else None
        act_disc = isinstance(sels, dict) and isinstance(sels.get(17), dict) and sels[17].get("status") == 2
        has_disc = bool(event.get("has_discount") or act_disc or (lineup & GASHA_DISCOUNT_CHAR_IDS))
        if "price_clean" in event:
            price_clean = bool(event["price_clean"]) and not has_disc
        else:
            price_clean = not has_disc

        payload: dict[str, Any] = {
            "cfg_id": cid,
            "card_title": raw_title[:24],
            "card_desc": raw_desc[:80],
            "price_clean": price_clean,
        }
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        if _is_strict_int(round_num) and round_num > 0:
            payload["round"] = int(round_num)
        raw_price = event.get("price", event.get("price_paid"))
        if _is_strict_int(raw_price) and raw_price >= 0:
            payload["price" if price_clean else "price_paid"] = int(raw_price)
        if trans_list:
            payload["trans_id_list"] = trans_list
        upg_tier = event.get("upgrade_tier")
        if _is_strict_int(upg_tier) and int(upg_tier) in (0, 1, 2):
            payload["upgrade_tier"] = int(upg_tier)
        t_color = str(event.get("tier_color") or "").strip().lower()
        if t_color and t_color in GASHA_TIER_COLORS:
            payload["tier_color"] = t_color
        conf = event.get("confidence")
        if _is_finite_num(conf) and 0.0 <= float(conf) <= 1.0:
            payload["confidence"] = round(float(conf), 4)
        raw_reason = str(event.get("reason") or "").strip()
        if raw_reason:
            payload["reason"] = raw_reason[:MAX_PAYLOAD_STR_LEN]

        # 可选 base_cfg_id（仅命中确定性老模板且不违反雪原专属新蛋族硬隔离时附带）
        base_id = event.get("base_cfg_id")
        if (
            _is_strict_int(base_id)
            and base_id in cc.GASHAPON_CFG_NOTES
            and not is_approx_gasha_ocr_reason(raw_reason)
            and not (fam == "blizzard" and is_blizzard_exclusive_gasha_id(cid) and int(base_id) < 30000)
        ):
            payload["base_cfg_id"] = int(base_id)

        # 扁平化透传无歧义结构化 inferred_spec（严禁写入 gain，统一使用 per_stat_gain）
        inferred_spec = event.get("inferred_spec")
        if isinstance(inferred_spec, dict):
            spec_int_bounds = (
                ("stat", 101, 106),
                ("per_stat_gain", 0, 300),
                ("gain_min", 0, 300),
                ("gain_max", 0, 300),
                ("ps_gain", -120, 200),
                ("ps_cap_delta", -50, 50),
                ("extra_gold", 0, 500),
                ("instant_gold", 0, 500),
                ("train_ps_cost_pct", -50, 100),
                ("train_ps_cost_turns", 0, 30),
                ("sure_success_days", 0, 20),
                ("gasha_high_tier_prob_pct", 0, 100),
                ("gasha_price_add", 0, 100),
            )
            for sk, slo, shi in spec_int_bounds:
                sv = inferred_spec.get(sk)
                if _is_strict_int(sv) and slo <= int(sv) <= shi:
                    payload[sk] = int(sv)
            if isinstance(inferred_spec.get("stats"), list) and 2 <= len(inferred_spec["stats"]) <= 6:
                st_dims = [int(x) for x in inferred_spec["stats"] if _is_strict_int(x) and 101 <= int(x) <= 106]
                if len(st_dims) == len(inferred_spec["stats"]) and len(set(st_dims)) == len(st_dims):
                    payload["stats"] = st_dims
            for sbk in ("rec_one_stat", "rec_two_stats", "drain_all_ps", "no_drain_ps"):
                if isinstance(inferred_spec.get(sbk), bool) and inferred_spec[sbk]:
                    payload[sbk] = True

        clean_grade = (
            "gold"
            if (_is_finite_num(conf) and float(conf) >= MIN_GASHA_OCR_CONFIDENCE)
            else "silver"
        )
        return [{
            "obs_key": f"gasha:{fam}:{cid}",
            "obs_kind": "gasha_card",
            "chapter_family": fam,
            "clean_grade": clean_grade,
            "conflict_local": 0,
            "payload": payload,
        }]

    def _handle_event_branch_diff(self, event: dict, state: Optional[dict]) -> list[dict]:
        """纯数字零 OCR 剧情/心愿分支结算差分（obs_kind='event_branch_diff'）。"""
        ev_id = event.get("event_id")
        br_idx = event.get("branch_idx")
        if not (_is_strict_int(ev_id) and ev_id > 0):
            return []
        if not (_is_strict_int(br_idx) and 1 <= br_idx <= 10):
            return []
        # 跳过球星卡动态缩放事件（100000..199999）
        if 100000 <= ev_id < 200000:
            return []
        # 硬锁「只补未知、绝不覆写静态已知」：跳过静态表或 overlay 已收录的 (event_id, branch_idx)
        if is_known_static_event_choice(int(ev_id), int(br_idx)):
            return []
        ov_ev = lookup_overlay_event_choice(int(ev_id))
        if isinstance(ov_ev, dict):
            ov_branches = ov_ev.get("branches")
            if isinstance(ov_branches, dict) and str(int(br_idx)) in ov_branches:
                return []
        fam = _resolve_chapter_family(event, state)
        atomic_clean = bool(event.get("atomic_clean", False))
        payload: dict[str, Any] = {
            "event_id": int(ev_id),
            "branch_idx": int(br_idx),
            "atomic_clean": atomic_clean,
        }
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        if _is_strict_int(round_num) and round_num > 0:
            payload["round"] = int(round_num)
        main_cid = event.get("main_char_id", (state or {}).get("main_char_id") if isinstance(state, dict) else None)
        if _is_strict_int(main_cid) and main_cid > 0:
            payload["main_char_id"] = int(main_cid)
        for fk in ("ps_delta", "gold_delta"):
            v = event.get(fk)
            if _is_strict_int(v):
                payload[fk] = int(v)
        prop_d = _to_int_stat_map(event.get("prop_deltas"))
        if prop_d:
            payload["prop_deltas"] = {str(k): v for k, v in sorted(prop_d.items()) if v != 0}
        prop_max_d = _to_int_stat_map(event.get("prop_max_deltas"))
        if prop_max_d:
            payload["prop_max_deltas"] = {str(k): v for k, v in sorted(prop_max_d.items()) if v != 0}
        st_added = _extract_int_list(event.get("states_added"))
        if st_added:
            payload["states_added"] = st_added
        raw_ev_name = event.get("event_name")
        if isinstance(raw_ev_name, str):
            cand_name = raw_ev_name.strip()
            if is_safe_event_name(cand_name):
                payload["event_name"] = cand_name

        return [{
            "obs_key": f"event:{fam}:{int(ev_id)}_{int(br_idx)}",
            "obs_kind": "event_branch_diff",
            "chapter_family": fam,
            "clean_grade": "gold" if atomic_clean else "silver",
            "conflict_local": 0,
            "payload": payload,
        }]

    def _handle_wish_task_obs(self, event: dict, state: Optional[dict]) -> list[dict]:
        """纯数字零 OCR 通用 edu_target_task 角色心愿任务观测（obs_kind='wish_task_obs'）。"""
        t_id = event.get("task_cfg_id")
        if not (_is_strict_int(t_id) and t_id > 0):
            return []
        if lookup_overlay_wish_task(int(t_id)) is not None:
            return []
        phase = str(event.get("obs_phase") or "").strip().lower()
        if phase not in WISH_TASK_OBS_PHASES:
            return []
        fam = _resolve_chapter_family(event, state)
        payload: dict[str, Any] = {
            "task_cfg_id": int(t_id),
            "obs_phase": phase,
        }
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        if _is_strict_int(round_num) and round_num > 0:
            payload["round"] = int(round_num)
        main_cid = event.get("main_char_id", (state or {}).get("main_char_id") if isinstance(state, dict) else None)
        if _is_strict_int(main_cid) and main_cid > 0:
            payload["main_char_id"] = int(main_cid)
        for fk in (
            "progress_before",
            "progress_after",
            "left_round",
            "inferred_stat_id",
            "reward_ps_delta",
            "reward_gold_delta",
        ):
            v = event.get(fk)
            if _is_strict_int(v):
                if fk == "inferred_stat_id" and int(v) not in (0, 101, 102, 103, 104, 105, 106):
                    continue
                payload[fk] = int(v)
        inf_kind = str(event.get("inferred_kind") or "").strip().lower()
        if inf_kind and inf_kind in WISH_TASK_OBS_INFERRED_KINDS:
            payload["inferred_kind"] = inf_kind
        r_props = _to_int_stat_map(event.get("reward_prop_deltas"))
        if r_props:
            payload["reward_prop_deltas"] = {str(k): v for k, v in sorted(r_props.items()) if v != 0}
        r_pmax = _to_int_stat_map(event.get("reward_prop_max_deltas"))
        if r_pmax:
            payload["reward_prop_max_deltas"] = {str(k): v for k, v in sorted(r_pmax.items()) if v != 0}
        r_states = _extract_int_list(event.get("reward_states_added"))
        if r_states:
            payload["reward_states_added"] = r_states

        return [{
            "obs_key": f"wish:{fam}:{int(t_id)}",
            "obs_kind": "wish_task_obs",
            "chapter_family": fam,
            "clean_grade": "gold" if phase == "completed" else "silver",
            "conflict_local": 0,
            "payload": payload,
        }]

    def _handle_store_ocr(self, event: dict, state: Optional[dict]) -> list[dict]:
        """商店详情按需 OCR 白名单观测构造器（零原图、零路径、严格过滤脏标题与近似规则）。"""
        raw_iid = event.get("item_id")
        if not (_is_strict_int(raw_iid) and raw_iid > 0):
            return []
        iid = int(raw_iid)
        fam = _resolve_chapter_family(event, state)
        if not is_valid_store_item_id_for_crowd(iid, fam):
            return []
        if iid in KNOWN_SHIRAKAMI_STORE_IDS:
            return []
        # 硬锁：静态表已收录项不再重复报 OCR 补录
        if fam == "blizzard" and iid in cc.BLIZZARD_STORE_ITEM_CATALOG:
            return []
        if fam == "ch5" and iid in cc.STORE_ITEM_CATALOG:
            return []

        conf = event.get("confidence", 0.0)
        if not _is_finite_num(conf) or float(conf) < MIN_STORE_OCR_CONFIDENCE:
            return []

        raw_name = str(event.get("name") or "").strip()
        raw_reason = str(event.get("reason") or "").strip()
        if is_polluted_store_ocr_title(raw_name, item_id=iid):
            return []
        if is_approx_store_ocr_reason(raw_reason):
            return []

        cat = str(event.get("cat") or "").strip()
        if cat not in STORE_OVERLAY_ALLOWED_CATS:
            return []
        mode = str(event.get("mode") or "").strip()
        if mode not in STORE_OVERLAY_ALLOWED_MODES:
            return []

        gain_min = event.get("gain_min")
        gain_max = event.get("gain_max")
        if gain_min is not None and (not _is_strict_int(gain_min) or not (0 <= gain_min <= 1000)):
            return []
        if gain_max is not None and (not _is_strict_int(gain_max) or not (0 <= gain_max <= 1000)):
            return []
        if gain_min is not None and gain_max is not None and gain_min > gain_max:
            return []

        payload: dict[str, Any] = {
            "item_id": iid,
            "name": raw_name[:40],
            "cat": cat,
            "mode": mode,
            "is_probabilistic": bool(event.get("is_probabilistic", False)),
            "confidence": round(min(1.0, float(conf)), 4),
        }
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        if _is_strict_int(round_num) and round_num > 0:
            payload["round"] = int(round_num)
        if raw_reason:
            payload["reason"] = raw_reason[:MAX_PAYLOAD_STR_LEN]

        int_fields = (
            ("gain", 0, 1000),
            ("gain_min", 0, 1000),
            ("gain_max", 0, 1000),
            ("stat", 0, 106),
            ("per_stat", 0, 500),
            ("ps", -200, 300),
            ("max_ps", -50, 200),
            ("ps_cap_delta", -50, 50),
            ("gold_gain", 0, 2000),
            ("orig_price", 0, 2000),
            ("ppa_bucket", 0, 5),
        )
        for fk, lo_b, hi_b in int_fields:
            v = event.get(fk)
            if v is not None:
                if not _is_strict_int(v) or not (lo_b <= v <= hi_b):
                    return []
                payload[fk] = int(v)

        uses_ppa = event.get("uses_store_ppa")
        if isinstance(uses_ppa, bool):
            payload["uses_store_ppa"] = uses_ppa

        return [{
            "obs_key": f"store:{fam}:{iid}",
            "obs_kind": "store_ocr",
            "chapter_family": fam,
            "clean_grade": "gold",
            "conflict_local": 0,
            "payload": payload,
        }]

    def _handle_unknown_entity(self, event: dict, state: Optional[dict]) -> list[dict]:
        ent_kind = str(event.get("entity_kind") or "").strip().lower()
        ent_id = event.get("entity_id")
        if ent_kind not in ("event", "state", "equip"):
            return []
        if not _is_strict_int(ent_id) or ent_id <= 0:
            return []

        # 跳过球星卡动态缩放事件（100000..199999 / source_type=13）
        if ent_kind == "event":
            if 100000 <= ent_id < 200000:
                return []
            src_type = event.get("source_type")
            if src_type is None and isinstance(state, dict):
                src_type = state.get("cur_story_source_type")
            if _is_strict_int(src_type) and src_type == 13:
                return []

        fam = _resolve_chapter_family(event, state)
        payload: dict[str, Any] = {
            "entity_kind": ent_kind,
            "entity_id": int(ent_id),
        }
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        if _is_strict_int(round_num) and round_num > 0:
            payload["round"] = int(round_num)

        return [{
            "obs_key": f"unknown:{ent_kind}:{ent_id}",
            "obs_kind": "unknown_id",
            "chapter_family": fam,
            "clean_grade": "info_only",
            "conflict_local": 0,
            "payload": payload,
        }]

    def _handle_skill_choice(self, event: dict, state: Optional[dict]) -> list[dict]:
        """构建选技「叛逆率雷达」零隐私聚合观测（仅含纯整数 ID、布尔值与封闭枚举，绝不含自由文本）。"""
        raw_cid = event.get("main_char_id", event.get("char_id"))
        raw_picked = event.get("picked_skill_id")
        raw_top1 = event.get("top1_skill_id")
        raw_rank = event.get("picked_rank")
        mode = str(event.get("skill_mode") or "").strip().lower()
        picked_style = str(event.get("picked_style_key") or "").strip().lower()
        top1_style = str(event.get("top1_style_key") or "").strip().lower()

        if (
            not _is_strict_int(raw_cid) or raw_cid <= 0
            or not _is_strict_int(raw_picked) or raw_picked <= 0
            or not _is_strict_int(raw_top1) or raw_top1 <= 0
            or not _is_strict_int(raw_rank) or not (1 <= raw_rank <= 6)
            or mode not in SKILL_CHOICE_MODES
            or picked_style not in SKILL_CHOICE_STYLE_KEYS
            or top1_style not in SKILL_CHOICE_STYLE_KEYS
        ):
            return []

        raw_cands = event.get("cand_skill_ids")
        if not isinstance(raw_cands, list) or len(raw_cands) < 2 or len(raw_cands) > 6:
            return []
        cand_ids: list[int] = []
        for x in raw_cands:
            if not _is_strict_int(x) or x <= 0:
                return []
            if int(x) not in cand_ids:
                cand_ids.append(int(x))
        if int(raw_picked) not in cand_ids or len(cand_ids) < 2:
            return []

        def _clean_sub_ids(raw_sub: Any) -> list[int]:
            if not isinstance(raw_sub, list):
                return []
            out_ids: list[int] = []
            for x in raw_sub:
                if _is_strict_int(x) and int(x) in cand_ids and int(x) not in out_ids:
                    out_ids.append(int(x))
            return out_ids

        mismatch_ids = _clean_sub_ids(event.get("cand_mismatch_ids"))
        warn_ids = _clean_sub_ids(event.get("cand_warn_ids"))
        is_override = bool(event.get("is_override")) or (int(raw_rank) > 1) or (picked_style in ("mismatch", "warn"))
        fam = _resolve_chapter_family(event, state)

        payload: dict[str, Any] = {
            "main_char_id": int(raw_cid),
            "skill_mode": mode,
            "picked_skill_id": int(raw_picked),
            "picked_rank": int(raw_rank),
            "picked_style_key": picked_style,
            "top1_skill_id": int(raw_top1),
            "top1_style_key": top1_style,
            "cand_skill_ids": cand_ids,
            "is_override": is_override,
        }
        if mismatch_ids:
            payload["cand_mismatch_ids"] = mismatch_ids
        if warn_ids:
            payload["cand_warn_ids"] = warn_ids
        round_num = event.get("round", (state or {}).get("round") if isinstance(state, dict) else None)
        if _is_strict_int(round_num) and round_num > 0:
            payload["round"] = int(round_num)

        return [{
            "obs_key": f"skill:{mode}:{int(raw_cid)}_{int(raw_picked)}",
            "obs_kind": "skill_choice",
            "chapter_family": fam,
            "clean_grade": "gold",
            "conflict_local": 1 if is_override else 0,
            "payload": payload,
        }]

    def drain_state_events(
        self,
        state: Optional[dict],
        hud_config: Optional[dict] = None,
    ) -> int:
        """
        消费 `state["_crowd_events"]`：
        - 总是先清空/取出本轮事件避免旧事件滞留；
        - 当 `crowd_dict_enabled == False` 或远程熔断暂停时，绝不入队列、绝不触发任何网络请求；
        - 任何畸形 state 或事件异常全部吞掉，返回本次实际入队条数。
        """
        try:
            if not isinstance(state, dict):
                return 0
            raw_buf = state.get("_crowd_events")
            if not isinstance(raw_buf, list) or not raw_buf:
                return 0
            events = list(raw_buf)
            raw_buf.clear()

            cfg = hud_config if isinstance(hud_config, dict) else cc.load_hud_config()
            if not bool(cfg.get("crowd_dict_enabled", False)):
                with self._lock:
                    self.stats["dropped_disabled"] += len(events)
                return 0

            if self.is_ingest_paused():
                with self._lock:
                    self.stats["dropped_paused"] += len(events)
                return 0

            day_s = _get_beijing_day()
            added = 0
            for ev in events:
                try:
                    obs_list = self._build_observations_from_event(ev, state)
                    for obs_item in obs_list:
                        if self._enqueue_observation(obs_item, day=day_s):
                            added += 1
                except Exception:
                    continue
            return added
        except Exception:
            return 0

    def flush_sync(
        self,
        opener: Optional[Callable[..., Any]] = None,
        hud_config: Optional[dict] = None,
        *,
        base_url: Optional[str] = None,
        app_key: Optional[str] = None,
        audit_path: Optional[str] = None,
    ) -> dict:
        """
        同步发送最多一批（<= 10 条且总包 <= 16 KB）脱敏观测到 `POST /api/dict/observe`：
        - `crowd_dict_enabled == False` 或远程熔断时直接返回，绝不发任何 HTTP 请求；
        - 整包发送前再次执行 `issue_reporter.sanitize_text` 零字节差异强校验；
        - HTTP 超时 <= 5s，失败静默不重试刷屏；
        - 收到 `ingest_enabled == False` 或 `reason == "client_version_too_old"` 自动静默暂停后续上报。
        """
        try:
            cfg = hud_config if isinstance(hud_config, dict) else cc.load_hud_config()
            if not bool(cfg.get("crowd_dict_enabled", False)):
                return {"ok": True, "skipped": True, "reason": "disabled", "sent": 0}

            if self.is_ingest_paused():
                return {"ok": True, "skipped": True, "reason": "ingest_paused", "sent": 0}

            worker_url = (
                base_url
                if base_url is not None
                else (self._base_url if self._base_url is not None else get_default_worker_base_url())
            ).strip().rstrip("/")
            if not worker_url:
                return {"ok": False, "skipped": True, "reason": "no_worker_url", "sent": 0}

            app_version = get_current_app_version()
            snap = _get_overlay_snapshot_fast()
            dict_version = str(snap.get("dict_version") or "0")
            if not _DICT_VERSION_RE.match(dict_version):
                dict_version = "0"

            persist_salt = hud_config is None
            salt = self._resolve_stable_salt(cfg, persist_when_generated=persist_salt)
            device_hash = compute_device_hash(salt)
            if not _DEVICE_HASH_RE.match(device_hash):
                return {"ok": False, "reason": "invalid_device_hash", "sent": 0}

            batch: list[dict] = []
            with self._lock:
                if not self._queue:
                    return {"ok": True, "skipped": True, "reason": "empty_queue", "sent": 0}
                while self._queue and len(batch) < MAX_OBSERVE_BATCH_ITEMS:
                    cand = self._queue[0]
                    trial = batch + [cand]
                    trial_body = {
                        "schema": OBSERVE_SCHEMA_VERSION,
                        "app_version": app_version,
                        "dict_version": dict_version,
                        "device_hash": device_hash,
                        "items": trial,
                    }
                    trial_bytes = json.dumps(
                        trial_body,
                        sort_keys=True,
                        separators=(",", ":"),
                        ensure_ascii=False,
                    ).encode("utf-8")
                    if len(trial_bytes) > MAX_OBSERVE_BATCH_BYTES:
                        if not batch:
                            # 单条即超整包上限（理论上已在 2KB 拦截，此处兜底丢弃防卡队列）
                            self._queue.popleft()
                            self.stats["invalid_blocked"] += 1
                            continue
                        break
                    batch.append(self._queue.popleft())

            if not batch:
                return {"ok": True, "skipped": True, "reason": "empty_batch", "sent": 0}

            req_obj = {
                "schema": OBSERVE_SCHEMA_VERSION,
                "app_version": app_version,
                "dict_version": dict_version,
                "device_hash": device_hash,
                "items": batch,
            }
            if set(req_obj.keys()) != OBSERVE_TOP_ALLOWED_KEYS:
                return {"ok": False, "reason": "invalid_top_keys", "sent": 0}

            body_str = json.dumps(
                req_obj,
                sort_keys=True,
                separators=(",", ":"),
                ensure_ascii=False,
            )
            # 发送前最后一道整包强类型与隐私防线（逐条 payload 复核 + 整包 JSON 零字节差异）
            for b_item in batch:
                chk_item, chk_reason = _sanitize_and_validate_observe_item(b_item)
                if chk_item is None:
                    with self._lock:
                        if chk_reason == "privacy_sanitize_diff":
                            self.stats["privacy_blocked"] += len(batch)
                        else:
                            self.stats["invalid_blocked"] += len(batch)
                    return {"ok": False, "reason": chk_reason, "sent": 0}
            if issue_reporter.sanitize_text(body_str) != body_str:
                with self._lock:
                    self.stats["privacy_blocked"] += len(batch)
                return {"ok": False, "reason": "privacy_sanitize_diff", "sent": 0}

            body_bytes = body_str.encode("utf-8")
            if len(body_bytes) > MAX_OBSERVE_BATCH_BYTES:
                with self._lock:
                    self.stats["invalid_blocked"] += len(batch)
                return {"ok": False, "reason": "batch_too_large", "sent": 0}

            headers = {
                "Content-Type": "application/json; charset=utf-8",
                "Accept": "application/json",
                "User-Agent": f"HoopCoach/{app_version}",
            }
            eff_app_key = app_key if app_key is not None else get_default_app_key()
            if eff_app_key:
                headers["X-App-Key"] = eff_app_key

            url = f"{worker_url}/api/dict/observe"
            req = urllib.request.Request(url, data=body_bytes, headers=headers, method="POST")

            try:
                status, _resp_headers, resp_bytes = _http_fetch_bytes(
                    req,
                    timeout=HTTP_TIMEOUT_SEC,
                    max_bytes=16_384,
                    opener=opener,
                    is_get=False,
                )
            except urllib.error.HTTPError as he:
                with self._lock:
                    self.stats["send_failures"] += 1
                return {"ok": False, "reason": f"http_{getattr(he, 'code', 'err')}", "sent": 0}
            except Exception:
                with self._lock:
                    self.stats["send_failures"] += 1
                return {"ok": False, "reason": "network_error", "sent": 0}

            if status != 200:
                with self._lock:
                    self.stats["send_failures"] += 1
                return {"ok": False, "reason": f"http_{status}", "sent": 0}

            resp_data: dict[str, Any] = {}
            try:
                parsed = json.loads(resp_bytes.decode("utf-8"))
                if isinstance(parsed, dict):
                    resp_data = parsed
            except Exception:
                resp_data = {}

            if resp_data.get("ingest_enabled") is False:
                self.set_remote_ingest_enabled(False)
                return {
                    "ok": True,
                    "sent": 0,
                    "accepted": 0,
                    "ingest_enabled": False,
                    "paused": True,
                }

            if str(resp_data.get("reason") or "") == "client_version_too_old":
                self.set_version_too_old(True)
                return {
                    "ok": True,
                    "sent": 0,
                    "accepted": 0,
                    "ingest_enabled": True,
                    "reason": "client_version_too_old",
                    "paused": True,
                }

            with self._lock:
                self.stats["sent_batches"] += 1
                self.stats["sent_items"] += len(batch)

            _append_upload_audit_entries(batch, audit_path=audit_path or self._audit_path)

            return {
                "ok": True,
                "sent": len(batch),
                "accepted": int(resp_data.get("accepted", len(batch)) or 0),
                "deduplicated": int(resp_data.get("deduplicated", 0) or 0),
                "ingest_enabled": True,
            }
        except Exception:
            with self._lock:
                self.stats["send_failures"] += 1
            return {"ok": False, "reason": "unexpected_error", "sent": 0}

    def flush_async(
        self,
        hud_config: Optional[dict] = None,
        *,
        on_done: Optional[Callable[[dict], None]] = None,
    ) -> Optional[threading.Thread]:
        """后台守护线程异步冲刷待发队列（单飞防重入，关闭或熔断时直接返回 None）。"""
        try:
            cfg = hud_config if isinstance(hud_config, dict) else cc.load_hud_config()
            if not bool(cfg.get("crowd_dict_enabled", False)):
                return None
            if self.is_ingest_paused():
                return None
            with self._lock:
                if not self._queue or self._flush_in_flight:
                    return None
                self._flush_in_flight = True

            def _worker() -> None:
                try:
                    res = self.flush_sync(hud_config=cfg)
                    if callable(on_done):
                        try:
                            on_done(res)
                        except Exception:
                            pass
                finally:
                    with self._lock:
                        self._flush_in_flight = False

            th = threading.Thread(target=_worker, name="crowd-dict-flush", daemon=True)
            th.start()
            return th
        except Exception:
            with self._lock:
                self._flush_in_flight = False
            return None


_OBSERVER_LOCK = threading.Lock()
_GLOBAL_OBSERVER: Optional[CrowdDictObserver] = None


def get_observer() -> CrowdDictObserver:
    """获取进程级全局 `CrowdDictObserver` 单例。"""
    global _GLOBAL_OBSERVER
    with _OBSERVER_LOCK:
        if _GLOBAL_OBSERVER is None:
            _GLOBAL_OBSERVER = CrowdDictObserver()
        return _GLOBAL_OBSERVER
