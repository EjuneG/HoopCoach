#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
roster_pool.py — LQSNCoach 注册球员库真值存储与三层真值融合引擎（100% 外部只读）

三层真值架构：
  - 层 1（列表定生死）：`finalactor_select_list_view_v2` 无感滚屏跟拍，确定现存花名册、
    评分、段位、位置、流派、编队状态，并在权威全扫时将已分解过期老卡移入归档。
  - 层 2（零 OCR 自动回填）：扫描本地明文战报回放（Documents/ob_*/c5cc_*/65e0_*/
    GUILD_WAR_CRITICAL_REPORT，严禁碰 K3_PVP_REPLAY）与历史手操归档
    `data/runs/detailed_runs.json`，无损挂载精确裸卡六维（manual_run）、
    进场实战六维与完整 `skill_cfg_id_list` / `duty_suit`（battle_replay）。
  - 层 3（详情页按需补全）：玩家点开达标卡详情（`finalactor_base_info_view_v2`）或
    结算注册页（`edu_end_sign_actor_detail_view`）时，增量补齐裸卡六维、彩/紫适性
    与闭集技能列表。

绝对红线：
  - 严禁读取进程内存、Hook DLL 或模拟点击；
  - 严禁触碰 `K3_PVP_REPLAY` 目录；
  - 所有持久化均通过 `storage_io.atomic_write_json` 与 `path_lock` 原子完成。
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.parse
from datetime import datetime
from typing import Any, Optional

import battle_analyzer as ba
import platform_compat as pc
import profile_store
import storage_io as sio

SRC_DIR = os.path.dirname(os.path.abspath(__file__))
BASE_DIR = os.path.dirname(SRC_DIR)
DATA_DIR = os.path.join(BASE_DIR, "data")
HEADS_DIR = os.path.join(DATA_DIR, "hoopgirls", "heads")
ROSTER_POOL_PATH = os.path.join(DATA_DIR, "roster_pool.json")
DETAILED_RUNS_PATH = os.path.join(DATA_DIR, "runs", "detailed_runs.json")
CHAR_DB_PATH = os.path.join(DATA_DIR, "hoopgirls", "characters.json")
SKILL_CATALOG_PATH = os.path.join(DATA_DIR, "skill_catalog.json")

_DEFAULT_BASE_DIR = BASE_DIR
_DEFAULT_DATA_DIR = DATA_DIR
_DEFAULT_ROSTER_POOL_PATH = ROSTER_POOL_PATH
_DEFAULT_DETAILED_RUNS_PATH = DETAILED_RUNS_PATH


def _get_roster_pool_path(pool_path: Optional[str] = None, *, ensure_parent: bool = False) -> str:
    if pool_path:
        return pool_path
    if ROSTER_POOL_PATH != _DEFAULT_ROSTER_POOL_PATH:
        return ROSTER_POOL_PATH
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "roster_pool.json")
    bdir = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    return profile_store.get_roster_pool_path(base_dir=bdir, ensure_parent=ensure_parent)


def _get_detailed_runs_path(runs_path: Optional[str] = None) -> str:
    if runs_path:
        return runs_path
    if DETAILED_RUNS_PATH != _DEFAULT_DETAILED_RUNS_PATH:
        return DETAILED_RUNS_PATH
    if DATA_DIR != _DEFAULT_DATA_DIR:
        return os.path.join(DATA_DIR, "runs", "detailed_runs.json")
    bdir = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    return os.path.join(profile_store.get_runs_dir(base_dir=bdir), "detailed_runs.json")


def invalidate_profile_caches(_old_id: str = "", _new_id: str = "") -> None:
    """切号时供上层统一调用的缓存失效钩子（球员池本身按磁盘直读，无跨账号内存快照）。"""
    return None

SCHEMA_VERSION = 1

# 球员总分评级 -> 最低评价分映射（2026-12-24 雪原改版实机截图 + 日志 rank_lv 全线交叉实锤：
#   6762=S, 8515~8951=S+(lv16), 9012~9922=SS(lv17), 10014~10738=SS+(lv18),
#   10797~11294=SSS(lv19), 12040=SSS+(lv20), 12307=★A(lv21), 13642~13724=★A+,
#   13802~14492=★S, 14518~15133=★S+, 15928=★SS；10000 起严格每档 +750）
ROSTER_TIER_ORDER: tuple[str, ...] = (
    "★SSS+", "★SSS", "★SS+", "★SS", "★S+", "★S", "★A+", "★A",
    "SSS+", "SSS", "SS+", "SS", "S+", "S", "A+", "A",
)
ROSTER_TIER_THRESHOLDS: dict[str, int] = {
    "★SSS+": 17500,
    "★SSS": 16750,
    "★SS+": 16000,
    "★SS": 15250,
    "★S+": 14500,
    "★S": 13750,
    "★A+": 13000,
    "★A": 12250,
    "SSS+": 11500,
    "SSS": 10750,
    "SS+": 10000,
    "SS": 9000,
    "S+": 7750,
    "S": 6500,
    "A+": 5500,
    "A": 0,
}

# 日志内部整数字段 `rank_lv` -> 展示段位映射（2026-12-26 实机日志实锤 lv9/10/16/17/18/19/21）
RANK_LV_TO_TIER: dict[int, str] = {
    1: "G", 2: "G+", 3: "F", 4: "F+", 5: "E", 6: "E+", 7: "D", 8: "D+",
    9: "C", 10: "C+", 11: "B", 12: "B+", 13: "A", 14: "A+", 15: "S", 16: "S+",
    17: "SS", 18: "SS+", 19: "SSS", 20: "SSS+",
    21: "★A", 22: "★A+", 23: "★S", 24: "★S+", 25: "★SS", 26: "★SS+", 27: "★SSS", 28: "★SSS+",
}

# 单项属性评级 -> 最低属性值映射（2026-12-26 66 个实拍样本 66/66 零误差锁死：
#   S=1000, S+=1200, SS=1500, SS+=1700, SSS=1900, SSS+=2100(2299仍SSS+),
#   ★G=2300(2316起), ★G+=2500(2570~2678), ★F=2700 起每档 +150：
#   ★E=3000(3093/3124), ★E+=3150(3247), ★D=3300(3401), ★C=3600(3635~3745),
#   ★C+=3750(3781), ★B=3900(4008), ★A+=4350(4487)）
ATTR_TIER_ORDER: tuple[str, ...] = (
    "★S+", "★S", "★A+", "★A", "★B+", "★B", "★C+", "★C",
    "★D+", "★D", "★E+", "★E", "★F+", "★F", "★G+", "★G",
    "SSS+", "SSS", "SS+", "SS", "S+", "S", "A+", "A",
    "B+", "B", "C+", "C", "D+", "D", "E", "F", "G",
)
ATTR_TIER_THRESHOLDS: dict[str, int] = {
    "★S+": 4650,
    "★S": 4500,
    "★A+": 4350,
    "★A": 4200,
    "★B+": 4050,
    "★B": 3900,
    "★C+": 3750,
    "★C": 3600,
    "★D+": 3450,
    "★D": 3300,
    "★E+": 3150,
    "★E": 3000,
    "★F+": 2850,
    "★F": 2700,
    "★G+": 2500,
    "★G": 2300,
    "SSS+": 2100,
    "SSS": 1900,
    "SS+": 1700,
    "SS": 1500,
    "S+": 1200,
    "S": 1000,
    "A+": 800,
    "A": 650,
    "B+": 550,
    "B": 450,
    "C+": 350,
    "C": 250,
    "D+": 180,
    "D": 120,
    "E": 60,
    "F": 30,
    "G": 0,
}

# 支持在界面/跟拍栏快速切换的停扫档位
CUTOFF_TIER_CHOICES: tuple[str, ...] = (
    "★S+", "★S", "★A+", "★A", "SSS+", "SSS", "SS+", "SS", "S+", "S", "CUSTOM",
)

POS_ORDER: tuple[str, ...] = ("PG", "SG", "SF", "PF", "C")
POS_CN_TO_CODE: dict[str, str] = {
    "控卫": "PG",
    "控球后卫": "PG",
    "分卫": "SG",
    "得分后卫": "SG",
    "小前": "SF",
    "小前锋": "SF",
    "大前": "PF",
    "大前锋": "PF",
    "中锋": "C",
    "PG": "PG",
    "SG": "SG",
    "SF": "SF",
    "PF": "PF",
    "C": "C",
}
POS_CODE_TO_CN: dict[str, str] = {
    "PG": "控卫",
    "SG": "分卫",
    "SF": "小前",
    "PF": "大前",
    "C": "中锋",
}
# 游戏内复合位置标签映射
COMPOUND_POS_MAP: dict[str, tuple[str, ...]] = {
    "摇摆人": ("PG", "SG", "SF"),
    "后场": ("PG", "SG"),
    "锋卫": ("SG", "SF"),
    "锋线": ("SF", "PF"),
    "内线": ("PF", "C"),
    "双能卫": ("PG", "SG"),
    "全能锋": ("SF", "PF", "C"),
}

# `duty_suit` 数组 [PG, SG, SF, PF, C] -> 适性色档映射（实机验证：1=灰, 2=紫, 3=金, 4=彩）
DUTY_SUIT_LEVEL_MAP: dict[int, str] = {
    1: "gray",
    2: "purple",
    3: "gold",
    4: "rainbow",
}

STAT_KEYS: tuple[str, ...] = ("101", "102", "103", "104", "105", "106")
STAT_LABELS: dict[str, str] = {
    "101": "投射",
    "102": "弹跳",
    "103": "防守",
    "104": "体能",
    "105": "运控",
    "106": "意识",
}

SOURCE_PRIORITY: dict[str, int] = {
    "battle_replay": 40,
    "manual_run": 30,
    "visual_detail": 20,
    "list_only": 10,
}

DEFAULT_ROSTER_CONFIG: dict[str, Any] = {
    "cutoff_tier": "SS",
    "min_score": 9000,
    "detail_filter_tier": "SS",
    "detail_min_score": 9000,
    "auto_capture_detail": True,
}

# 静态目录缓存（避免重复读磁盘）
_CHAR_CATALOG_CACHE: Optional[dict[str, Any]] = None
_SKILL_CATALOG_CACHE: Optional[dict[int, dict[str, Any]]] = None
_HEAD_FILE_MAP_CACHE: Optional[dict[int, str]] = None


def _get_head_url_map() -> dict[int, str]:
    global _HEAD_FILE_MAP_CACHE
    if _HEAD_FILE_MAP_CACHE is not None:
        return _HEAD_FILE_MAP_CACHE
    out: dict[int, str] = {}
    if os.path.isdir(HEADS_DIR):
        try:
            for fn in sorted(os.listdir(HEADS_DIR)):
                m = re.match(r"portrait_head_(\d+)(?:_.*)?\.png$", fn)
                if m:
                    out[int(m.group(1))] = f"/assets/heads/{urllib.parse.quote(fn)}"
        except OSError:
            pass
    _HEAD_FILE_MAP_CACHE = out
    return out


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def load_char_catalog() -> dict[str, Any]:
    """加载 `characters.json`，返回 `by_id` / `by_name` 索引。"""
    global _CHAR_CATALOG_CACHE
    if _CHAR_CATALOG_CACHE is not None:
        return _CHAR_CATALOG_CACHE

    by_id: dict[int, dict[str, Any]] = {}
    by_name: dict[str, int] = {}
    if os.path.exists(CHAR_DB_PATH):
        try:
            with open(CHAR_DB_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            items = raw.values() if isinstance(raw, dict) else raw
            for c in items:
                if not isinstance(c, dict) or c.get("kind") != "player" or "id" not in c:
                    continue
                cid = int(c["id"])
                by_id[cid] = c
                for key in ("short_name", "show_name", "en_name"):
                    val = str(c.get(key) or "").strip()
                    if val:
                        by_name[val] = cid
                        by_name[re.sub(r"[\s·・•\-_]+", "", val)] = cid
                for al in c.get("aliases") or []:
                    val = str(al or "").strip()
                    if val:
                        by_name[val] = cid
                        by_name[re.sub(r"[\s·・•\-_]+", "", val)] = cid
        except Exception:
            pass
    _CHAR_CATALOG_CACHE = {"by_id": by_id, "by_name": by_name}
    return _CHAR_CATALOG_CACHE


def load_skill_catalog_map() -> dict[int, dict[str, Any]]:
    """加载 `skill_catalog.json`，返回 `{skill_id: info}`。"""
    global _SKILL_CATALOG_CACHE
    if _SKILL_CATALOG_CACHE is not None:
        return _SKILL_CATALOG_CACHE

    out: dict[int, dict[str, Any]] = {}
    if os.path.exists(SKILL_CATALOG_PATH):
        try:
            with open(SKILL_CATALOG_PATH, "r", encoding="utf-8") as f:
                raw = json.load(f)
            skills = raw.get("skills", raw) if isinstance(raw, dict) else {}
            if isinstance(skills, dict):
                for sid_s, info in skills.items():
                    if not isinstance(info, dict):
                        continue
                    try:
                        sid = int(sid_s)
                    except (TypeError, ValueError):
                        continue
                    out[sid] = info
        except Exception:
            pass
    _SKILL_CATALOG_CACHE = out
    return out


def resolve_actor_id_by_name(name: str) -> int:
    """将全名/简称/带空格或中点名解析为 `actor_id`；未命中返回 0。"""
    s = str(name or "").strip()
    if not s:
        return 0
    cat = load_char_catalog()
    by_name = cat["by_name"]
    if s in by_name:
        return int(by_name[s])
    compact = re.sub(r"[\s·・•\-_]+", "", s)
    if compact in by_name:
        return int(by_name[compact])
    # 前缀/包含兜底（避免单字误命中）
    if len(compact) >= 2:
        for k, cid in by_name.items():
            if len(k) >= 2 and (compact == k or k.startswith(compact) or compact.startswith(k)):
                return int(cid)
    return 0


def get_actor_meta(actor_id: int) -> dict[str, Any]:
    return load_char_catalog()["by_id"].get(int(actor_id or 0), {})


def infer_tier_from_score(score: int) -> str:
    """根据新版（2026-12-24+）球员总分评价推算段位标签。"""
    s = int(score or 0)
    for tier in ROSTER_TIER_ORDER:
        if s >= ROSTER_TIER_THRESHOLDS[tier]:
            return tier
    return "A"


def infer_team_tier_from_score(team_score: int, *, member_count: int = 5) -> str:
    """根据编队小队总分推算段位（实拍验证：5 人编队门槛 = 单人门槛 × 5）。"""
    cnt = max(1, int(member_count or 5))
    return infer_tier_from_score(int(team_score or 0) // cnt)


def infer_attr_tier(stat_val: int) -> str:
    """根据新版（2026-12-24+）单项属性值推算属性评级标签（S～SSS+、★G～★S+）。"""
    v = int(stat_val or 0)
    for tier in ATTR_TIER_ORDER:
        if v >= ATTR_TIER_THRESHOLDS[tier]:
            return tier
    return "G"


def resolve_cutoff_min_score(tier: str, custom_min_score: int = 0) -> int:
    """将停扫段位与自定义最低分解析为最终数值门槛。"""
    t = str(tier or "SS").strip().upper()
    if t == "CUSTOM":
        return max(0, int(custom_min_score or 0))
    if t in ROSTER_TIER_THRESHOLDS:
        return int(ROSTER_TIER_THRESHOLDS[t])
    if custom_min_score and int(custom_min_score) > 0:
        return int(custom_min_score)
    return int(ROSTER_TIER_THRESHOLDS["SS"])


def normalize_positions(positions: Any) -> list[str]:
    """规范化位置列表为按 PG/SG/SF/PF/C 排序的去重代码列表。"""
    if not positions:
        return []
    raw_items: list[str] = []
    if isinstance(positions, str):
        for part in re.split(r"[/,+、\s]+", positions.strip()):
            if part:
                raw_items.append(part)
    elif isinstance(positions, (list, tuple, set)):
        for p in positions:
            if p:
                raw_items.append(str(p).strip())

    found: set[str] = set()
    for item in raw_items:
        if item in COMPOUND_POS_MAP:
            found.update(COMPOUND_POS_MAP[item])
            continue
        code = POS_CN_TO_CODE.get(item) or POS_CN_TO_CODE.get(item.upper())
        if code:
            found.add(code)
    return [p for p in POS_ORDER if p in found]


def format_pos_sig(positions: Any) -> str:
    codes = normalize_positions(positions)
    return "+".join(codes) if codes else "UNK"


def make_roster_card_key(
    actor_id: int,
    score: int,
    positions: Any = None,
    slot_hint: int = 0,
) -> str:
    """
    构造注册球员卡唯一键：`(actor_id, score, pos_sig)`。
    同角色同分同位置极端碰撞时通过 `slot_hint >= 1` 追加 `#<n>` 区分。
    """
    aid = int(actor_id or 0)
    sc = int(score or 0)
    sig = format_pos_sig(positions)
    base = f"{aid}_{sc}_{sig}"
    if int(slot_hint or 0) >= 1:
        return f"{base}#{int(slot_hint)}"
    return base


def duty_suit_to_positions(duty_suit: Any) -> tuple[list[str], dict[str, str]]:
    """将战报回放的 `duty_suit` ([PG,SG,SF,PF,C]) 转为 `(positions, pos_suit)`。"""
    if not isinstance(duty_suit, (list, tuple)) or len(duty_suit) < 5:
        return [], {}
    positions: list[str] = []
    pos_suit: dict[str, str] = {}
    for idx, code in enumerate(POS_ORDER):
        try:
            lv = int(duty_suit[idx] or 0)
        except (TypeError, ValueError):
            lv = 0
        if lv > 0:
            positions.append(code)
            pos_suit[code] = DUTY_SUIT_LEVEL_MAP.get(lv, "rainbow" if lv >= 4 else ("gold" if lv == 3 else "gray"))
    return positions, pos_suit


def filter_display_skill_ids(
    raw_skill_ids: Any,
    skill_catalog: Optional[dict[int, dict[str, Any]]] = None,
) -> list[int]:
    """
    按 2026-12-08 实机纠偏真值过滤 `skill_cfg_id_list`：
      - 保留 `10xx001..10xx009`（角色大招，需在技能目录中）
      - 保留 `20xx001..20xx009`（角色自带核心天赋，需在技能目录中）
      - 保留 `200001..299999`（育成被动 + 器材给予的行为卡）
      - 严格剔除 `6300000~7999999`（角色/定位天赋节点）、`3000000+`（协会光环）、
        `700000+`（星级全局增益）及未入目录的衍生子技。
    """
    if not isinstance(raw_skill_ids, (list, tuple)):
        return []
    cat = skill_catalog if skill_catalog is not None else load_skill_catalog_map()
    out: list[int] = []
    seen: set[int] = set()
    for raw in raw_skill_ids:
        try:
            sid = int(raw)
        except (TypeError, ValueError):
            continue
        if sid <= 0 or sid in seen:
            continue
        # 剔除定位天赋节点、协会光环与星级全局增益
        if sid >= 3_000_000:
            continue
        if 300_000 <= sid < 1_000_000:
            continue
        if 1_000_000 <= sid < 3_000_000:
            # 角色大招/自带天赋必须在目录中（排除如 1046004 觉醒子技）
            if cat and sid not in cat:
                continue
        elif not (200_000 <= sid < 300_000):
            continue
        seen.add(sid)
        out.append(sid)
    # 稳定排序：大招(10xx) -> 天赋(20xx) -> 其余按原序
    ults = [s for s in out if 1_000_000 <= s < 2_000_000]
    talents = [s for s in out if 2_000_000 <= s < 3_000_000]
    others = [s for s in out if s < 1_000_000]
    return ults + talents + others


def resolve_skill_names(
    skill_ids: list[int],
    skill_catalog: Optional[dict[int, dict[str, Any]]] = None,
) -> list[str]:
    cat = skill_catalog if skill_catalog is not None else load_skill_catalog_map()
    names: list[str] = []
    for sid in skill_ids:
        info = cat.get(int(sid))
        names.append(str(info.get("name")) if isinstance(info, dict) and info.get("name") else f"#{sid}")
    return names


def _normalize_stats_6d(raw: Any) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, int] = {}
    for k in STAT_KEYS:
        v = raw.get(k)
        if v is None:
            v = raw.get(int(k))
        if v is not None:
            try:
                iv = int(round(float(v)))
                if iv > 0:
                    out[k] = iv
            except (TypeError, ValueError):
                pass
    return out if len(out) == 6 else {}


def compute_card_completeness(card: dict[str, Any]) -> str:
    """
    判定单卡数据完备度：
      - `"full"`：同时具备六维（裸卡或战报实战六维）与 ≥3 条有效技能；
      - `"partial"`：具备六维或技能其中之一；
      - `"list_only"`：仅有列表基础信息（角色/分/段位/位置/流派）。
    """
    has_stats = len(card.get("stats_6d") or {}) == 6 or len(card.get("battle_stats_6d") or {}) == 6
    skill_count = len(card.get("skill_ids") or []) + len(card.get("unverified_skills") or [])
    has_skills = skill_count >= 3
    if has_stats and has_skills:
        return "full"
    if has_stats or has_skills:
        return "partial"
    return "list_only"


def _compute_best_data_source(card: dict[str, Any]) -> str:
    sources = [
        str(card.get("data_source") or "list_only"),
        str(card.get("stats_source") or ""),
        str(card.get("skills_source") or ""),
    ]
    best = "list_only"
    best_p = SOURCE_PRIORITY.get(best, 0)
    for src in sources:
        p = SOURCE_PRIORITY.get(src, 0)
        if p > best_p:
            best = src
            best_p = p
    return best


def make_empty_roster_pool() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": "",
        "config": dict(DEFAULT_ROSTER_CONFIG),
        "authoritative_sweep_ts": "",
        "authoritative_cutoff_tier": "",
        "authoritative_min_score": 0,
        "dirty": False,
        "dirty_reasons": [],
        "active_roster": [],
        "archived_roster": [],
    }


def _normalize_config(raw_cfg: Any) -> dict[str, Any]:
    cfg = dict(DEFAULT_ROSTER_CONFIG)
    if isinstance(raw_cfg, dict):
        ct = str(raw_cfg.get("cutoff_tier") or cfg["cutoff_tier"]).strip().upper()
        if ct in CUTOFF_TIER_CHOICES:
            cfg["cutoff_tier"] = ct
        if raw_cfg.get("min_score") is not None:
            try:
                cfg["min_score"] = max(0, int(raw_cfg["min_score"]))
            except (TypeError, ValueError):
                pass
        if cfg["cutoff_tier"] != "CUSTOM":
            cfg["min_score"] = resolve_cutoff_min_score(cfg["cutoff_tier"], cfg["min_score"])

        dt = str(raw_cfg.get("detail_filter_tier") or cfg["cutoff_tier"]).strip().upper()
        if dt in CUTOFF_TIER_CHOICES:
            cfg["detail_filter_tier"] = dt
        if raw_cfg.get("detail_min_score") is not None:
            try:
                cfg["detail_min_score"] = max(0, int(raw_cfg["detail_min_score"]))
            except (TypeError, ValueError):
                pass
        if cfg["detail_filter_tier"] != "CUSTOM":
            cfg["detail_min_score"] = resolve_cutoff_min_score(cfg["detail_filter_tier"], cfg["detail_min_score"])

        if "auto_capture_detail" in raw_cfg:
            cfg["auto_capture_detail"] = bool(raw_cfg["auto_capture_detail"])
    return cfg


def load_roster_pool(pool_path: Optional[str] = None) -> dict[str, Any]:
    path = _get_roster_pool_path(pool_path)
    data, status = sio.read_json_safe(path, default=None, locked=True)
    if status != "ok" or not isinstance(data, dict):
        return make_empty_roster_pool()
    pool = make_empty_roster_pool()
    pool.update({
        "schema_version": int(data.get("schema_version") or SCHEMA_VERSION),
        "updated_at": str(data.get("updated_at") or ""),
        "config": _normalize_config(data.get("config")),
        "authoritative_sweep_ts": str(data.get("authoritative_sweep_ts") or ""),
        "authoritative_cutoff_tier": str(data.get("authoritative_cutoff_tier") or ""),
        "authoritative_min_score": int(data.get("authoritative_min_score") or 0),
        "dirty": bool(data.get("dirty", False)),
        "dirty_reasons": list(data.get("dirty_reasons") or []),
        "active_roster": list(data.get("active_roster") or []),
        "archived_roster": list(data.get("archived_roster") or []),
    })
    return pool


def save_roster_pool(pool: dict[str, Any], pool_path: Optional[str] = None) -> dict[str, Any]:
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    out = make_empty_roster_pool()
    out.update(pool)
    out["schema_version"] = SCHEMA_VERSION
    out["config"] = _normalize_config(out.get("config"))
    out["updated_at"] = _now_iso()
    # 按评分降序、in_team 优先稳定排序
    out["active_roster"] = sorted(
        list(out.get("active_roster") or []),
        key=lambda c: (-int(c.get("score") or 0), 0 if c.get("in_team") else 1, int(c.get("actor_id") or 0), str(c.get("card_key") or "")),
    )
    out["archived_roster"] = sorted(
        list(out.get("archived_roster") or []),
        key=lambda c: (str(c.get("archived_at") or ""), -int(c.get("score") or 0)),
        reverse=True,
    )[:300]
    sio.atomic_write_json(path, out, indent=2, ensure_ascii=False)
    return out


def update_roster_config(patch: dict[str, Any], pool_path: Optional[str] = None) -> dict[str, Any]:
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    with sio.path_lock(path):
        pool = load_roster_pool(path)
        cfg = dict(pool.get("config") or DEFAULT_ROSTER_CONFIG)
        if isinstance(patch, dict):
            for k in ("cutoff_tier", "min_score", "detail_filter_tier", "detail_min_score", "auto_capture_detail"):
                if k in patch and patch[k] is not None:
                    cfg[k] = patch[k]
            # 若仅改了 cutoff_tier 且未显式指定 detail_filter_tier，同步默认跟随（当二者原本一致时）
            if "cutoff_tier" in patch and "detail_filter_tier" not in patch:
                old_cfg = pool.get("config") or DEFAULT_ROSTER_CONFIG
                if old_cfg.get("detail_filter_tier") == old_cfg.get("cutoff_tier"):
                    cfg["detail_filter_tier"] = cfg["cutoff_tier"]
                    if "min_score" in patch and "detail_min_score" not in patch:
                        cfg["detail_min_score"] = cfg["min_score"]
        pool["config"] = _normalize_config(cfg)
        return save_roster_pool(pool, path)


def mark_roster_dirty(reason: str, pool_path: Optional[str] = None) -> dict[str, Any]:
    """当日志检测到签约/托管产出、分解成笔记或编队变动时标记脏位。"""
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    reason_s = str(reason or "球员库发生变动").strip()
    with sio.path_lock(path):
        pool = load_roster_pool(path)
        pool["dirty"] = True
        reasons = [r for r in (pool.get("dirty_reasons") or []) if isinstance(r, dict)]
        # 同原因覆盖最新时间戳，保留最近 8 条
        reasons = [r for r in reasons if r.get("reason") != reason_s]
        reasons.insert(0, {"reason": reason_s, "ts": _now_iso()})
        pool["dirty_reasons"] = reasons[:8]
        return save_roster_pool(pool, path)


def clear_roster_dirty(pool_path: Optional[str] = None) -> dict[str, Any]:
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    with sio.path_lock(path):
        pool = load_roster_pool(path)
        pool["dirty"] = False
        pool["dirty_reasons"] = []
        return save_roster_pool(pool, path)


# ---------------------------------------------------------------------------
# 层 2：零 OCR 自动回填（战报明文回放 + 历史手操归档 detailed_runs.json）
# ---------------------------------------------------------------------------

def _extract_main_actor_from_lineup(lineup: str) -> tuple[int, str]:
    """从 `⭐希雅+真崎/望月/百目鬼/闪堂` 提取主力角色 `(actor_id, short_name)`。"""
    s = str(lineup or "").strip()
    if not s:
        return 0, ""
    head = s.split("+", 1)[0].strip()
    head = re.sub(r"^[⭐★☆\s]+", "", head).strip()
    if not head:
        return 0, ""
    aid = resolve_actor_id_by_name(head)
    return aid, head


def collect_replay_card_truth(
    docs_dir: Optional[str] = None,
    *,
    max_replays: int = 200,
) -> dict[tuple[int, int], list[dict[str, Any]]]:
    """
    只读扫描游戏 `Documents/ob_*/` 下的明文回放（严格跳过 K3_PVP_REPLAY），
    按 `(actor_id, score)` 聚合己方出战成卡的完整技能、`duty_suit` 与进场六维。
    """
    resolved_docs = docs_dir
    if resolved_docs is None:
        try:
            resolved_docs, _ = pc.resolve_game_dirs(interactive_on_missing=False)
        except Exception:
            resolved_docs = ""
    if not resolved_docs or not os.path.isdir(resolved_docs):
        return {}

    replays = ba.discover_plaintext_replays(resolved_docs)
    if not replays:
        return {}

    skill_cat = load_skill_catalog_map()
    by_actor_score: dict[tuple[int, int], dict[str, dict[str, Any]]] = {}
    bdir_override = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    active_role_id = profile_store.get_active_role_id(base_dir=bdir_override)
    limit_replays = max(1, int(max_replays))
    matched_replays = 0

    for fp, my_eid in replays:
        clean_eid = str(my_eid or "").strip()
        if active_role_id and clean_eid and clean_eid != active_role_id:
            continue
        if matched_replays >= limit_replays:
            break
        matched_replays += 1
        try:
            with open(fp, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            continue
        if not isinstance(data, dict):
            continue
        pre = data.get("pre_match_data")
        if not isinstance(pre, dict):
            continue
        meta = pre.get("meta_data")
        if not isinstance(meta, dict):
            continue
        players = meta.get("players")
        if not isinstance(players, list) or len(players) < 5:
            continue

        side = ba.detect_my_side(data, fp, my_eid)
        mine = players[:5] if side == "home" else players[5:10]
        try:
            mtime = os.path.getmtime(fp)
        except OSError:
            mtime = 0.0
        battle_tag = os.path.basename(fp)

        for slot_i, p in enumerate(mine):
            if not isinstance(p, dict):
                continue
            try:
                aid = int(p.get("card_cfg_id") or 0)
                score = int(p.get("rank") or 0)
            except (TypeError, ValueError):
                continue
            if aid <= 0 or score <= 0:
                continue

            positions, pos_suit = duty_suit_to_positions(p.get("duty_suit"))
            if not positions and 0 <= slot_i < len(POS_ORDER):
                positions = [POS_ORDER[slot_i]]
            pos_sig = format_pos_sig(positions)
            skill_ids = filter_display_skill_ids(p.get("skill_cfg_id_list"), skill_cat)
            skill_names = resolve_skill_names(skill_ids, skill_cat)
            battle_stats_6d = _normalize_stats_6d(p.get("property"))

            bucket = by_actor_score.setdefault((aid, score), {})
            prev = bucket.get(pos_sig)
            if prev is None or (len(skill_ids) > len(prev.get("skill_ids") or [])) or (mtime > float(prev.get("mtime") or 0.0)):
                bucket[pos_sig] = {
                    "actor_id": aid,
                    "score": score,
                    "positions": positions,
                    "pos_sig": pos_sig,
                    "pos_suit": pos_suit,
                    "duty_suit": list(p.get("duty_suit") or [])[:5],
                    "star_level": int(p.get("star_level") or 0),
                    "battle_stats_6d": battle_stats_6d,
                    "skill_ids": skill_ids,
                    "skill_names": skill_names,
                    "source_battle_file": battle_tag,
                    "mtime": mtime,
                }

    out: dict[tuple[int, int], list[dict[str, Any]]] = {}
    for k, sub in by_actor_score.items():
        out[k] = sorted(sub.values(), key=lambda x: float(x.get("mtime") or 0.0), reverse=True)
    return out


def collect_manual_run_truth(
    runs_path: Optional[str] = None,
) -> dict[tuple[int, int], dict[str, Any]]:
    """
    读取 `data/runs/detailed_runs.json`，按 `(actor_id, final_rank)` 索引历史手操成卡的
    精确裸卡六维（`final_stats`）与 `run_id`。
    """
    path = _get_detailed_runs_path(runs_path)
    data, status = sio.read_json_safe(path, default=None, locked=False)
    if status != "ok" or not isinstance(data, list):
        return {}

    out: dict[tuple[int, int], dict[str, Any]] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        try:
            score = int(item.get("final_rank") or 0)
        except (TypeError, ValueError):
            continue
        if score <= 0:
            continue
        aid, _ = _extract_main_actor_from_lineup(str(item.get("lineup") or ""))
        if aid <= 0:
            continue
        stats_6d = _normalize_stats_6d(item.get("final_stats"))
        if not stats_6d:
            continue
        run_id = str(item.get("run_id") or "")
        ts_str = str(item.get("ended_at") or item.get("started_at") or "")
        key = (aid, score)
        prev = out.get(key)
        if prev is None or (ts_str and ts_str > str(prev.get("ended_at") or "")):
            out[key] = {
                "actor_id": aid,
                "score": score,
                "stats_6d": stats_6d,
                "source_run_id": run_id,
                "ended_at": ts_str,
            }
    return out


def _pick_best_replay_entry(
    entries: list[dict[str, Any]],
    card_positions: list[str],
) -> Optional[dict[str, Any]]:
    if not entries:
        return None
    if len(entries) == 1 or not card_positions:
        return entries[0]
    target_set = set(card_positions)
    # 1. 位置集合完全一致
    for e in entries:
        if set(e.get("positions") or []) == target_set:
            return e
    # 2. 位置集合包含关系（如列表页漏识别次位置，或摇摆人展开匹配）
    for e in entries:
        e_set = set(e.get("positions") or [])
        if e_set and (target_set.issubset(e_set) or e_set.issubset(target_set)):
            return e
    return entries[0]


def normalize_roster_card(raw: dict[str, Any]) -> dict[str, Any]:
    """将任意来源（列表扫描/详情扫描/已有缓存）的卡字典规范化为标准结构。"""
    aid = int(raw.get("actor_id") or 0)
    actor_name = str(raw.get("actor_name") or "").strip()
    if aid <= 0 and actor_name:
        aid = resolve_actor_id_by_name(actor_name)
    meta = get_actor_meta(aid)
    if not actor_name and meta:
        actor_name = str(meta.get("short_name") or meta.get("show_name") or "")

    score = int(raw.get("score") or 0)
    # 始终以当前新版评级表按评价分实时重算，自动迁移旧版落盘段位（如 12307 旧 SSS -> ★A）
    tier = infer_tier_from_score(score) if score > 0 else (str(raw.get("tier") or "").strip().upper() or "A")
    style = str(raw.get("style") or meta.get("style") or "").strip()
    positions = normalize_positions(raw.get("positions"))
    if not positions and meta.get("best_pos"):
        bp = str(meta.get("best_pos")).split()[0]
        positions = normalize_positions([bp])

    pos_suit = dict(raw.get("pos_suit") or {}) if isinstance(raw.get("pos_suit"), dict) else {}
    # 清理非法位置键
    pos_suit = {k: str(v) for k, v in pos_suit.items() if k in POS_ORDER and v}

    slot_hint = int(raw.get("slot_hint") or 0)
    card_key = str(raw.get("card_key") or "").strip()
    if not card_key:
        card_key = make_roster_card_key(aid, score, positions, slot_hint=slot_hint)

    stats_6d = _normalize_stats_6d(raw.get("stats_6d"))
    battle_stats_6d = _normalize_stats_6d(raw.get("battle_stats_6d"))
    skill_ids = [int(x) for x in (raw.get("skill_ids") or []) if str(x).isdigit()]
    skill_cat = load_skill_catalog_map()
    skill_names = list(raw.get("skill_names") or [])
    if skill_ids and len(skill_names) != len(skill_ids):
        skill_names = resolve_skill_names(skill_ids, skill_cat)

    now = _now_iso()
    card: dict[str, Any] = {
        "card_key": card_key,
        "actor_id": aid,
        "actor_name": actor_name,
        "score": score,
        "tier": tier,
        "style": style,
        "positions": positions,
        "pos_suit": pos_suit,
        "in_team": bool(raw.get("in_team", False)),
        "locked": bool(raw.get("locked", False)),
        "stats_6d": stats_6d,
        "stats_source": str(raw.get("stats_source") or ("manual_run" if stats_6d else "")),
        "battle_stats_6d": battle_stats_6d,
        "growth_rates": dict(raw.get("growth_rates") or {}) if isinstance(raw.get("growth_rates"), dict) else {},
        "skill_ids": skill_ids,
        "skill_names": skill_names,
        "unverified_skills": list(raw.get("unverified_skills") or []),
        "skills_source": str(raw.get("skills_source") or ""),
        "data_source": str(raw.get("data_source") or "list_only"),
        "source_run_id": str(raw.get("source_run_id") or ""),
        "source_battle_file": str(raw.get("source_battle_file") or ""),
        "first_seen_ts": str(raw.get("first_seen_ts") or now),
        "last_seen_ts": str(raw.get("last_seen_ts") or now),
        "detail_captured_ts": str(raw.get("detail_captured_ts") or ""),
    }
    card["data_source"] = _compute_best_data_source(card)
    card["completeness"] = compute_card_completeness(card)
    return card


def merge_roster_cards(existing: dict[str, Any], incoming: dict[str, Any], *, from_list: bool = False) -> dict[str, Any]:
    """合并同一张现存卡的已有信息与新采集信息，严格遵守各字段最高可信来源。"""
    base = normalize_roster_card(existing)
    inc = normalize_roster_card(incoming)

    merged = dict(base)
    merged["last_seen_ts"] = inc["last_seen_ts"] or _now_iso()
    if inc["tier"]:
        merged["tier"] = inc["tier"]
    if inc["style"]:
        merged["style"] = inc["style"]
    if inc["actor_name"]:
        merged["actor_name"] = inc["actor_name"]
    if len(inc["positions"]) > len(merged["positions"]) or (
        not from_list and inc["positions"] and len(inc["positions"]) >= len(merged["positions"])
    ):
        merged["positions"] = inc["positions"]

    # 列表扫是 `in_team` 的权威真值；详情页不包含编队中徽章，不得抹掉已有 in_team
    if from_list:
        merged["in_team"] = bool(inc["in_team"])
        if inc["locked"]:
            merged["locked"] = True
    else:
        if inc["locked"]:
            merged["locked"] = True

    # 适性色档合并：详情页(visual_detail) > 战报(battle_replay) > 已有（不让 unknown 覆盖已有色档）
    if inc["pos_suit"]:
        ps = dict(merged["pos_suit"])
        for k, v in inc["pos_suit"].items():
            if not v or (v == "unknown" and ps.get(k)):
                continue
            if not ps.get(k) or not from_list:
                ps[k] = v
        merged["pos_suit"] = ps

    # 裸卡六维：manual_run(30) > visual_detail(20)，已有同源六维不覆写（防动画/遮挡帧 OCR 抖动污染）
    if inc["stats_6d"]:
        cur_p = SOURCE_PRIORITY.get(merged["stats_source"], 0) if merged["stats_6d"] else 0
        inc_p = SOURCE_PRIORITY.get(inc["stats_source"], 0)
        if not merged["stats_6d"] or inc_p > cur_p:
            merged["stats_6d"] = dict(inc["stats_6d"])
            merged["stats_source"] = inc["stats_source"] or "visual_detail"

    if inc["battle_stats_6d"]:
        merged["battle_stats_6d"] = dict(inc["battle_stats_6d"])

    if inc["growth_rates"]:
        merged["growth_rates"] = dict(inc["growth_rates"])

    # 技能列表：battle_replay(40) 恒高于 visual_detail(20)；同源时合并去重（支持滚屏增量）
    if inc["skill_ids"] or inc["unverified_skills"]:
        cur_sp = SOURCE_PRIORITY.get(merged["skills_source"], 0) if merged["skill_ids"] else 0
        inc_sp = SOURCE_PRIORITY.get(inc["skills_source"], 0)
        if inc_sp > cur_sp or not merged["skill_ids"]:
            merged["skill_ids"] = list(inc["skill_ids"])
            merged["skill_names"] = list(inc["skill_names"])
            merged["unverified_skills"] = list(inc["unverified_skills"])
            merged["skills_source"] = inc["skills_source"] or "visual_detail"
        elif inc_sp == cur_sp:
            # 增量并集（详情页翻页合并）
            seen_ids = set(merged["skill_ids"])
            new_ids = list(merged["skill_ids"])
            for sid in inc["skill_ids"]:
                if sid not in seen_ids:
                    seen_ids.add(sid)
                    new_ids.append(sid)
            merged["skill_ids"] = new_ids
            merged["skill_names"] = resolve_skill_names(new_ids)
            unv = list(merged["unverified_skills"])
            for u in inc["unverified_skills"]:
                if u not in unv:
                    unv.append(u)
            merged["unverified_skills"] = unv

    if inc["source_run_id"]:
        merged["source_run_id"] = inc["source_run_id"]
    if inc["source_battle_file"]:
        merged["source_battle_file"] = inc["source_battle_file"]
    if inc["detail_captured_ts"]:
        merged["detail_captured_ts"] = inc["detail_captured_ts"]

    merged["data_source"] = _compute_best_data_source(merged)
    merged["completeness"] = compute_card_completeness(merged)
    return merged


_merge_two_cards = merge_roster_cards


def backfill_roster_cards(
    cards: list[dict[str, Any]],
    *,
    docs_dir: Optional[str] = None,
    runs_path: Optional[str] = None,
    replay_truth: Optional[dict[tuple[int, int], list[dict[str, Any]]]] = None,
    run_truth: Optional[dict[tuple[int, int], dict[str, Any]]] = None,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """
    层 2 零 OCR 自动回填：对输入的注册球员卡列表，无损挂载战报回放技能/适性/实战面板
    与历史手操裸卡六维。返回 `(updated_cards, stats_summary)`。
    """
    r_truth = replay_truth if replay_truth is not None else collect_replay_card_truth(docs_dir=docs_dir)
    m_truth = run_truth if run_truth is not None else collect_manual_run_truth(runs_path=runs_path)

    replay_hits = 0
    run_hits = 0
    updated: list[dict[str, Any]] = []

    for raw_c in cards:
        c = normalize_roster_card(raw_c)
        aid = c["actor_id"]
        sc = c["score"]
        if aid <= 0 or sc <= 0:
            updated.append(c)
            continue

        # 1) 历史手操精确裸卡六维（manual_run）
        m_entry = m_truth.get((aid, sc))
        if m_entry:
            run_hits += 1
            c["stats_6d"] = dict(m_entry["stats_6d"])
            c["stats_source"] = "manual_run"
            if m_entry.get("source_run_id"):
                c["source_run_id"] = str(m_entry["source_run_id"])

        # 2) 战报回放完整技能 + duty_suit + 进场六维（battle_replay）
        r_list = r_truth.get((aid, sc))
        r_entry = _pick_best_replay_entry(r_list or [], c["positions"])
        if r_entry:
            replay_hits += 1
            if r_entry.get("skill_ids"):
                c["skill_ids"] = list(r_entry["skill_ids"])
                c["skill_names"] = list(r_entry["skill_names"])
                c["unverified_skills"] = []
                c["skills_source"] = "battle_replay"
            if r_entry.get("battle_stats_6d"):
                c["battle_stats_6d"] = dict(r_entry["battle_stats_6d"])
            if r_entry.get("pos_suit"):
                # 战报回放 duty_suit（1=灰/2=紫/3=金/4=彩）为游戏原生整数真值，权威覆盖同位置适性
                ps = dict(c["pos_suit"])
                for k, v in r_entry["pos_suit"].items():
                    ps[k] = v
                c["pos_suit"] = ps
                if len(r_entry.get("positions") or []) > len(c["positions"]):
                    c["positions"] = list(r_entry["positions"])
            if r_entry.get("source_battle_file"):
                c["source_battle_file"] = str(r_entry["source_battle_file"])

        c["data_source"] = _compute_best_data_source(c)
        c["completeness"] = compute_card_completeness(c)
        updated.append(c)

    return updated, {
        "total": len(updated),
        "replay_hits": replay_hits,
        "run_hits": run_hits,
        "full": sum(1 for c in updated if c["completeness"] == "full"),
        "partial": sum(1 for c in updated if c["completeness"] == "partial"),
        "list_only": sum(1 for c in updated if c["completeness"] == "list_only"),
    }


def find_matching_card_index(
    roster: list[dict[str, Any]],
    incoming: dict[str, Any],
    *,
    exclude_indices: Optional[set[int]] = None,
) -> int:
    excl = exclude_indices or set()
    inc_key = str(incoming.get("card_key") or "")
    inc_aid = int(incoming.get("actor_id") or 0)
    inc_sc = int(incoming.get("score") or 0)
    inc_pos = set(normalize_positions(incoming.get("positions")))

    # 1. 精确 card_key 匹配
    for i, c in enumerate(roster):
        if i in excl:
            continue
        if inc_key and str(c.get("card_key") or "") == inc_key:
            return i

    # 2. 同 (actor_id, score) 且位置兼容（如详情页补全出了副位置或摇摆人展开）
    if inc_aid > 0 and inc_sc > 0:
        for i, c in enumerate(roster):
            if i in excl:
                continue
            if int(c.get("actor_id") or 0) == inc_aid and int(c.get("score") or 0) == inc_sc:
                c_pos = set(normalize_positions(c.get("positions")))
                if not inc_pos or not c_pos or inc_pos == c_pos or inc_pos.issubset(c_pos) or c_pos.issubset(inc_pos):
                    return i
    return -1


_find_matching_card_index = find_matching_card_index


def merge_roster_sweep(
    scanned_cards: list[dict[str, Any]],
    *,
    authoritative_sweep: bool = False,
    cutoff_tier: str = "SS",
    min_score: int = 9000,
    pool_path: Optional[str] = None,
    docs_dir: Optional[str] = None,
    runs_path: Optional[str] = None,
    auto_backfill: bool = True,
    replay_truth: Optional[dict[tuple[int, int], list[dict[str, Any]]]] = None,
    run_truth: Optional[dict[tuple[int, int], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    将一次注册球员列表跟拍结果合并入 `data/roster_pool.json`。

    - `authoritative_sweep=True`（权威连续滚屏且触达停扫门槛/几何触底）：
      将历史 `active_roster` 中未在本次出现且 `score >= min_score` 的旧卡移入
      `archived_roster`，清除已分解老卡，并清除 `dirty` 脏标；
    - `authoritative_sweep=False`（单帧或中断局部扫描）：
      仅安全增量 upsert，绝不误删历史卡。
    """
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    eff_min_score = resolve_cutoff_min_score(cutoff_tier, min_score)

    with sio.path_lock(path):
        pool = load_roster_pool(path)
        existing_active = [normalize_roster_card(c) for c in (pool.get("active_roster") or [])]
        existing_archived = list(pool.get("archived_roster") or [])

        # 为本次扫到的重名同分同位卡自动分配 slot_hint
        seen_base_counts: dict[str, int] = {}
        prepared_incoming: list[dict[str, Any]] = []
        for raw in scanned_cards:
            c = normalize_roster_card(raw)
            if c["actor_id"] <= 0 or c["score"] <= 0:
                continue
            base_k = make_roster_card_key(c["actor_id"], c["score"], c["positions"], slot_hint=0)
            cnt = seen_base_counts.get(base_k, 0)
            seen_base_counts[base_k] = cnt + 1
            if cnt > 0:
                c["card_key"] = make_roster_card_key(c["actor_id"], c["score"], c["positions"], slot_hint=cnt)
            else:
                c["card_key"] = base_k
            prepared_incoming.append(c)

        matched_existing_indices: set[int] = set()
        new_active: list[dict[str, Any]] = []
        added_count = 0
        updated_count = 0
        archived_now = 0

        for inc in prepared_incoming:
            idx = _find_matching_card_index(existing_active, inc, exclude_indices=matched_existing_indices)
            if idx >= 0:
                matched_existing_indices.add(idx)
                merged = _merge_two_cards(existing_active[idx], inc, from_list=True)
                merged["card_key"] = inc["card_key"]
                new_active.append(merged)
                updated_count += 1
            else:
                new_active.append(inc)
                added_count += 1

        now_ts = _now_iso()
        for i, old_c in enumerate(existing_active):
            if i in matched_existing_indices:
                continue
            old_score = int(old_c.get("score") or 0)
            if authoritative_sweep and old_score >= eff_min_score:
                # 权威全扫区间内消失 → 已分解/移出花名册，归档保存历史记录
                arch_item = dict(old_c)
                arch_item["in_team"] = False
                arch_item["archived_at"] = now_ts
                arch_item["archive_reason"] = "not_seen_in_authoritative_sweep"
                existing_archived.insert(0, arch_item)
                archived_now += 1
            else:
                # 非权威扫或位于本次更高门槛之下，安全保留
                new_active.append(old_c)

        backfill_stats = {"replay_hits": 0, "run_hits": 0}
        if auto_backfill and new_active:
            new_active, backfill_stats = backfill_roster_cards(
                new_active,
                docs_dir=docs_dir,
                runs_path=runs_path,
                replay_truth=replay_truth,
                run_truth=run_truth,
            )

        pool["active_roster"] = new_active
        pool["archived_roster"] = existing_archived
        if authoritative_sweep:
            pool["authoritative_sweep_ts"] = now_ts
            pool["authoritative_cutoff_tier"] = str(cutoff_tier or "SS").strip().upper()
            pool["authoritative_min_score"] = eff_min_score
            pool["dirty"] = False
            pool["dirty_reasons"] = []

        saved = save_roster_pool(pool, path)
        return {
            "ok": True,
            "authoritative_sweep": bool(authoritative_sweep),
            "cutoff_tier": str(cutoff_tier or "SS").strip().upper(),
            "min_score": eff_min_score,
            "scanned_count": len(prepared_incoming),
            "added": added_count,
            "updated": updated_count,
            "archived": archived_now,
            "active_total": len(saved["active_roster"]),
            "backfill": backfill_stats,
            "pool": saved,
        }


def _roster_card_substantive_snapshot(card: dict[str, Any]) -> dict[str, Any]:
    """提取不含易变时间戳的卡片实质内容快照，用于判定详情补全是否产生真实增量。"""
    return {
        "card_key": str(card.get("card_key") or ""),
        "actor_id": int(card.get("actor_id") or 0),
        "actor_name": str(card.get("actor_name") or ""),
        "score": int(card.get("score") or 0),
        "tier": str(card.get("tier") or ""),
        "style": str(card.get("style") or ""),
        "positions": list(card.get("positions") or []),
        "pos_suit": dict(card.get("pos_suit") or {}),
        "in_team": bool(card.get("in_team", False)),
        "locked": bool(card.get("locked", False)),
        "stats_6d": dict(card.get("stats_6d") or {}),
        "stats_source": str(card.get("stats_source") or ""),
        "battle_stats_6d": dict(card.get("battle_stats_6d") or {}),
        "growth_rates": dict(card.get("growth_rates") or {}),
        "skill_ids": list(card.get("skill_ids") or []),
        "skills_source": str(card.get("skills_source") or ""),
        "data_source": str(card.get("data_source") or ""),
        "source_run_id": str(card.get("source_run_id") or ""),
        "source_battle_file": str(card.get("source_battle_file") or ""),
        "completeness": str(card.get("completeness") or ""),
    }


def upsert_roster_detail(
    detail_card: dict[str, Any],
    *,
    pool_path: Optional[str] = None,
    docs_dir: Optional[str] = None,
    runs_path: Optional[str] = None,
    auto_backfill: bool = True,
    replay_truth: Optional[dict[tuple[int, int], list[dict[str, Any]]]] = None,
    run_truth: Optional[dict[tuple[int, int], dict[str, Any]]] = None,
) -> dict[str, Any]:
    """
    层 3：详情页（`finalactor_base_info_view_v2`）或结算页（`edu_end_sign_actor_detail_view`）
    自动补全入库。不改变权威扫时间戳，不删除任何卡。
    若目标卡已存在且合并+回填后无实质字段增量，则跳过落盘并返回 `action="unchanged", changed=False`。
    """
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    inc = normalize_roster_card(detail_card)
    if inc["actor_id"] <= 0 or inc["score"] <= 0:
        return {"ok": False, "reason": "invalid_detail_card"}

    inc["detail_captured_ts"] = inc["detail_captured_ts"] or _now_iso()
    if inc["stats_6d"] and not inc["stats_source"]:
        inc["stats_source"] = "visual_detail"
    if (inc["skill_ids"] or inc["unverified_skills"]) and not inc["skills_source"]:
        inc["skills_source"] = "visual_detail"

    with sio.path_lock(path):
        pool = load_roster_pool(path)
        active = [normalize_roster_card(c) for c in (pool.get("active_roster") or [])]
        idx = _find_matching_card_index(active, inc)
        before_card: Optional[dict[str, Any]] = None
        action = "added"
        if idx >= 0:
            before_card = active[idx]
            merged = _merge_two_cards(before_card, inc, from_list=False)
            active[idx] = merged
            action = "updated"
            target_idx = idx
        else:
            active.append(inc)
            target_idx = len(active) - 1

        if auto_backfill:
            refreshed, _ = backfill_roster_cards(
                [active[target_idx]],
                docs_dir=docs_dir,
                runs_path=runs_path,
                replay_truth=replay_truth,
                run_truth=run_truth,
            )
            active[target_idx] = refreshed[0]

        card_out = active[target_idx]
        if before_card is not None:
            substantive_changed = (
                _roster_card_substantive_snapshot(card_out)
                != _roster_card_substantive_snapshot(before_card)
            )
            unverified_changed = (
                list(card_out.get("unverified_skills") or [])
                != list(before_card.get("unverified_skills") or [])
            )
            if not substantive_changed and not unverified_changed:
                return {
                    "ok": True,
                    "action": "unchanged",
                    "changed": False,
                    "card": before_card,
                    "active_total": len(active),
                }
            pool["active_roster"] = active
            save_roster_pool(pool, path)
            return {
                "ok": True,
                "action": action,
                "changed": bool(substantive_changed),
                "card": card_out,
                "active_total": len(active),
            }

        pool["active_roster"] = active
        save_roster_pool(pool, path)
        return {
            "ok": True,
            "action": action,
            "changed": True,
            "card": card_out,
            "active_total": len(active),
        }


def archive_roster_cards(
    card_keys: Any,
    *,
    reason: str = "manual_decomposed",
    pool_path: Optional[str] = None,
) -> dict[str, Any]:
    """
    将指定 `card_key`（支持单条字符串或列表）从 `active_roster` 移入 `archived_roster`。
    保留在归档列表中，支持随时经 `restore_roster_card` 一键撤销还原。
    """
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    if isinstance(card_keys, str):
        raw_keys = [card_keys]
    elif isinstance(card_keys, (list, tuple, set)):
        raw_keys = [str(k or "") for k in card_keys]
    else:
        raw_keys = []
    target_keys = {k.strip() for k in raw_keys if k and k.strip()}
    if not target_keys:
        return {"ok": False, "reason": "empty_card_keys", "archived_count": 0, "archived_cards": []}

    reason_s = str(reason or "manual_decomposed").strip() or "manual_decomposed"
    with sio.path_lock(path):
        pool = load_roster_pool(path)
        active = [normalize_roster_card(c) for c in (pool.get("active_roster") or [])]
        existing_archived = list(pool.get("archived_roster") or [])

        kept: list[dict[str, Any]] = []
        moved: list[dict[str, Any]] = []
        now_ts = _now_iso()
        for c in active:
            if str(c.get("card_key") or "") in target_keys:
                arch_item = dict(c)
                arch_item["in_team"] = False
                arch_item["archived_at"] = now_ts
                arch_item["archive_reason"] = reason_s
                moved.append(arch_item)
            else:
                kept.append(c)

        if not moved:
            return {
                "ok": False,
                "reason": "card_not_found",
                "archived_count": 0,
                "archived_cards": [],
                "active_total": len(active),
                "pool": pool,
            }

        moved_keys = {str(c.get("card_key") or "") for c in moved}
        dedup_archived = [c for c in existing_archived if str(c.get("card_key") or "") not in moved_keys]
        pool["active_roster"] = kept
        pool["archived_roster"] = moved + dedup_archived
        saved = save_roster_pool(pool, path)
        return {
            "ok": True,
            "archived_count": len(moved),
            "archived_cards": moved,
            "active_total": len(saved["active_roster"]),
            "archived_total": len(saved["archived_roster"]),
            "pool": saved,
        }


def restore_roster_cards(
    card_keys: Any,
    *,
    pool_path: Optional[str] = None,
) -> dict[str, Any]:
    """将归档中的指定 `card_key`（支持单条字符串或列表）还原回 `active_roster`。"""
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    if isinstance(card_keys, str):
        raw_keys = [card_keys]
    elif isinstance(card_keys, (list, tuple, set)):
        raw_keys = [str(k or "") for k in card_keys]
    else:
        raw_keys = []
    target_keys = {k.strip() for k in raw_keys if k and k.strip()}
    if not target_keys:
        return {"ok": False, "reason": "empty_card_key", "restored_count": 0, "restored_cards": []}

    with sio.path_lock(path):
        pool = load_roster_pool(path)
        active = [normalize_roster_card(c) for c in (pool.get("active_roster") or [])]
        archived = list(pool.get("archived_roster") or [])

        kept_archived: list[dict[str, Any]] = []
        restored_cards: list[dict[str, Any]] = []
        now_ts = _now_iso()
        for raw_c in archived:
            if str(raw_c.get("card_key") or "") in target_keys:
                raw_item = dict(raw_c)
                raw_item.pop("archived_at", None)
                raw_item.pop("archive_reason", None)
                restored = normalize_roster_card(raw_item)
                restored["last_seen_ts"] = now_ts
                ex_idx = _find_matching_card_index(active, restored)
                if ex_idx >= 0:
                    active[ex_idx] = _merge_two_cards(active[ex_idx], restored, from_list=False)
                    restored_cards.append(active[ex_idx])
                else:
                    active.append(restored)
                    restored_cards.append(restored)
            else:
                kept_archived.append(raw_c)

        if not restored_cards:
            return {
                "ok": False,
                "reason": "archived_card_not_found",
                "restored_count": 0,
                "restored_cards": [],
                "pool": pool,
            }

        pool["active_roster"] = active
        pool["archived_roster"] = kept_archived
        saved = save_roster_pool(pool, path)
        return {
            "ok": True,
            "restored": True,
            "restored_count": len(restored_cards),
            "card": restored_cards[0],
            "restored_cards": restored_cards,
            "active_total": len(saved["active_roster"]),
            "archived_total": len(saved["archived_roster"]),
            "pool": saved,
        }


def restore_roster_card(
    card_key: str,
    *,
    pool_path: Optional[str] = None,
) -> dict[str, Any]:
    """将归档中的指定 `card_key` 还原回 `active_roster`。"""
    return restore_roster_cards(card_key, pool_path=pool_path)


def run_layer2_backfill_on_pool(
    *,
    pool_path: Optional[str] = None,
    docs_dir: Optional[str] = None,
    runs_path: Optional[str] = None,
) -> dict[str, Any]:
    """对现存 `data/roster_pool.json` 执行一次层 2 零 OCR 自动回填并保存。"""
    path = _get_roster_pool_path(pool_path, ensure_parent=True)
    with sio.path_lock(path):
        pool = load_roster_pool(path)
        active = list(pool.get("active_roster") or [])
        if not active:
            return {"ok": True, "total": 0, "replay_hits": 0, "run_hits": 0}
        updated, stats = backfill_roster_cards(active, docs_dir=docs_dir, runs_path=runs_path)
        pool["active_roster"] = updated
        save_roster_pool(pool, path)
        return {"ok": True, **stats}


def summarize_roster_pool(
    pool: Optional[dict[str, Any]] = None,
    *,
    pool_path: Optional[str] = None,
) -> dict[str, Any]:
    """生成供作战室总览与 API 直接消费的现存注册球员摘要。"""
    data = pool if isinstance(pool, dict) else load_roster_pool(pool_path)
    active = [normalize_roster_card(c) for c in (data.get("active_roster") or [])]
    archived = list(data.get("archived_roster") or [])
    char_cat = load_char_catalog()["by_id"]
    head_url_map = _get_head_url_map()

    by_char: dict[int, dict[str, Any]] = {}
    full_cnt = 0
    partial_cnt = 0
    list_only_cnt = 0
    in_team_cnt = 0

    enriched_cards: list[dict[str, Any]] = []
    for c in active:
        comp = c.get("completeness") or compute_card_completeness(c)
        if comp == "full":
            full_cnt += 1
        elif comp == "partial":
            partial_cnt += 1
        else:
            list_only_cnt += 1
        if c.get("in_team"):
            in_team_cnt += 1

        head_img = head_url_map.get(c["actor_id"], "")
        card_view = dict(c)
        card_view["head"] = head_img
        card_view["pos_labels"] = [POS_CODE_TO_CN.get(p, p) for p in c["positions"]]
        card_view["has_rainbow_pos"] = any(v == "rainbow" for v in (c.get("pos_suit") or {}).values())
        card_view["has_gold_pos"] = any(v == "gold" for v in (c.get("pos_suit") or {}).values())
        card_view["has_purple_pos"] = any(v == "purple" for v in (c.get("pos_suit") or {}).values())
        card_view["needs_detail"] = (comp != "full")
        enriched_cards.append(card_view)

        aid = c["actor_id"]
        prev = by_char.get(aid)
        if prev is None or c["score"] > prev["score"]:
            by_char[aid] = dict(card_view)
            by_char[aid]["copy_count"] = (prev.get("copy_count", 0) + 1) if prev else 1
        else:
            prev["copy_count"] = prev.get("copy_count", 1) + 1
            if c.get("in_team"):
                prev["in_team"] = True

    by_char_best = sorted(
        by_char.values(),
        key=lambda x: (-int(x.get("score") or 0), 0 if x.get("in_team") else 1, int(x.get("actor_id") or 0)),
    )

    archived_cards: list[dict[str, Any]] = []
    for raw_a in archived[:60]:
        if not isinstance(raw_a, dict):
            continue
        ac = normalize_roster_card(raw_a)
        ac_view = dict(ac)
        ac_view["head"] = head_url_map.get(ac["actor_id"], "")
        ac_view["pos_labels"] = [POS_CODE_TO_CN.get(p, p) for p in ac["positions"]]
        ac_view["has_rainbow_pos"] = any(v == "rainbow" for v in (ac.get("pos_suit") or {}).values())
        ac_view["has_gold_pos"] = any(v == "gold" for v in (ac.get("pos_suit") or {}).values())
        ac_view["has_purple_pos"] = any(v == "purple" for v in (ac.get("pos_suit") or {}).values())
        ac_view["archived"] = True
        ac_view["archived_at"] = str(raw_a.get("archived_at") or "")
        ac_view["archive_reason"] = str(raw_a.get("archive_reason") or "")
        archived_cards.append(ac_view)

    return {
        "schema_version": int(data.get("schema_version") or SCHEMA_VERSION),
        "updated_at": str(data.get("updated_at") or ""),
        "has_authoritative_sweep": bool(data.get("authoritative_sweep_ts")),
        "authoritative_sweep_ts": str(data.get("authoritative_sweep_ts") or ""),
        "authoritative_cutoff_tier": str(data.get("authoritative_cutoff_tier") or ""),
        "authoritative_min_score": int(data.get("authoritative_min_score") or 0),
        "dirty": bool(data.get("dirty", False)),
        "dirty_reasons": list(data.get("dirty_reasons") or []),
        "config": _normalize_config(data.get("config")),
        "tier_thresholds": [
            {"tier": t, "min": int(ROSTER_TIER_THRESHOLDS[t])}
            for t in ROSTER_TIER_ORDER
        ],
        "cutoff_tier_choices": [t for t in CUTOFF_TIER_CHOICES if t != "CUSTOM"],
        "counts": {
            "active": len(enriched_cards),
            "archived": len(archived),
            "unique_chars": len(by_char_best),
            "in_team": in_team_cnt,
            "full": full_cnt,
            "partial": partial_cnt,
            "list_only": list_only_cnt,
            "needs_detail": partial_cnt + list_only_cnt,
        },
        "by_char_best": by_char_best,
        "cards": enriched_cards,
        "archived_cards": archived_cards,
        "archived_count": len(archived),
    }


__all__ = [
    "SCHEMA_VERSION",
    "ROSTER_POOL_PATH",
    "ROSTER_TIER_ORDER",
    "ROSTER_TIER_THRESHOLDS",
    "RANK_LV_TO_TIER",
    "ATTR_TIER_ORDER",
    "ATTR_TIER_THRESHOLDS",
    "CUTOFF_TIER_CHOICES",
    "POS_ORDER",
    "POS_CN_TO_CODE",
    "POS_CODE_TO_CN",
    "COMPOUND_POS_MAP",
    "DUTY_SUIT_LEVEL_MAP",
    "STAT_KEYS",
    "STAT_LABELS",
    "SOURCE_PRIORITY",
    "DEFAULT_ROSTER_CONFIG",
    "load_char_catalog",
    "load_skill_catalog_map",
    "resolve_actor_id_by_name",
    "get_actor_meta",
    "infer_tier_from_score",
    "infer_team_tier_from_score",
    "infer_attr_tier",
    "resolve_cutoff_min_score",
    "normalize_positions",
    "format_pos_sig",
    "make_roster_card_key",
    "duty_suit_to_positions",
    "filter_display_skill_ids",
    "resolve_skill_names",
    "compute_card_completeness",
    "make_empty_roster_pool",
    "load_roster_pool",
    "save_roster_pool",
    "update_roster_config",
    "mark_roster_dirty",
    "clear_roster_dirty",
    "collect_replay_card_truth",
    "collect_manual_run_truth",
    "normalize_roster_card",
    "merge_roster_cards",
    "find_matching_card_index",
    "backfill_roster_cards",
    "merge_roster_sweep",
    "upsert_roster_detail",
    "archive_roster_cards",
    "restore_roster_cards",
    "restore_roster_card",
    "run_layer2_backfill_on_pool",
    "summarize_roster_pool",
]
