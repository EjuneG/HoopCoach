#!/usr/bin/env python3
"""
LQSNCoach — 统一只读战斗战报引擎与增量索引底座 (battle_analyzer.py)

严格遵守反作弊零侵入与数据真值红线：
  1. 100% 外部只读：仅解析客户端已落盘的明文回放 JSON
     (`Documents/ob_<eid>/c5cc_<eid>/**/*.json`、`c5cc_<eid>_match_detail/**/*.json`、
      `65e0_*/**/*.json`) 与明文日志 (`Documents/Logs/*.txt`)；
  2. 严禁触碰加密二进制目录 `K3_PVP_REPLAY/`；
  3. 严禁凭中文技能名猜测动作卡红/绿/蓝属性色（仅消费已实机验真表）；
  4. 严禁在圣山模拟战中编造日志不存在的个人得分/奖励分；
  5. 所有个人战报缓存落盘至 `data/battles/`，受 `.gitignore` 与发布清单保护。
"""

from __future__ import annotations

import glob
import hashlib
import json
import os
import re
import sys
import time
import urllib.parse
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any, Optional

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
_INITIAL_REPO_ROOT = REPO_ROOT
SRC_DIR = os.path.join(REPO_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

try:
    from platform_compat import resolve_game_dirs
except Exception:
    resolve_game_dirs = None  # type: ignore[assignment]

from edu_log_parser import RoleIdentityTracker, extract_role_identity_from_log_file
import profile_store
from storage_io import atomic_write_json, path_lock, read_json_safe


SCHEMA_VERSION = 9
MAX_LOGS_TO_SCAN = 12
FORBIDDEN_DIR_NAMES = frozenset({"k3_pvp_replay"})
PVP_MODES = ("arena", "group_pvp", "guild_war")
MODE_LABELS: dict[str, str] = {
    "arena": "竞技场",
    "group_pvp": "小组杯赛 BO3",
    "guild_war": "协会赛",
    "holy_mountain": "圣山模拟战",
}
_UNSET: Any = object()

POS_LABELS = ("PG", "SG", "SF", "PF", "C")
DUTY_SUIT_LABELS = {0: "F", 1: "紫", 2: "紫", 3: "金", 4: "彩"}
STAT_ID_NAMES = {
    "101": "投射",
    "102": "弹跳",
    "103": "防守",
    "104": "体能",
    "105": "运控",
    "106": "意识",
}

STYLE_META: dict[str, dict[str, str]] = {
    "速": {"label": "速", "icon": "⚡", "color": "blue"},
    "技": {"label": "技", "icon": "✦", "color": "green"},
    "力": {"label": "力", "icon": "✊", "color": "red"},
    "无属性": {"label": "无属性", "icon": "○", "color": "muted"},
}

# 与 docs/holy_mountain_guide.md 严格同源的 4 大圣山 Boss 档案
HOLY_MOUNTAIN_BOSSES: dict[int, dict[str, Any]] = {
    1001: {
        "chapter_id": 1001,
        "char_id": 1045,
        "name": "白神 时久",
        "short_name": "白神",
        "break_style": "速",
        "break_icon": "⚡",
        "break_label": "【速】技能 / 动作卡",
        "bonuses": ["胜场 +20%", "上篮 +900", "扣篮 +900", "盖帽 +300"],
        "tip": "优先堆高频【速】绝技与已验真【速】动作卡破盾，切忌硬塞非速系扣篮手挤占破盾位。",
    },
    1002: {
        "chapter_id": 1002,
        "char_id": 1046,
        "name": "希雅·奥黛拉",
        "short_name": "希雅",
        "break_style": "力",
        "break_icon": "✊",
        "break_label": "【力】技能 / 动作卡",
        "bonuses": ["胜场 +20%", "中投 +900", "勾手 +300", "篮板 +300"],
        "tip": "优先【力】破盾核搭配中投/勾手/篮板吃分；注意希雅本尊绝技与附加盖帽均为【力】。",
    },
    1003: {
        "chapter_id": 1003,
        "char_id": 1037,
        "name": "野上 泷",
        "short_name": "野上",
        "break_style": "技",
        "break_icon": "✦",
        "break_label": "【技】技能 / 动作卡",
        "bonuses": ["胜场 +20%", "三分 +900", "后撤 +300", "横撤 +300"],
        "tip": "避开组织者无属性绝技假技巧坑；可用【技】绝技与千金一掷/起跳之星/一砖入魂高频破盾。",
    },
    1004: {
        "chapter_id": 1004,
        "char_id": 1035,
        "name": "出羽 十明",
        "short_name": "出羽",
        "break_style": "无属性",
        "break_icon": "○",
        "break_label": "【无属性】绝技",
        "bonuses": ["胜场 +20%", "突破 +900", "背打 +300", "抢断 +300"],
        "tip": "所有【无属性】绝技均可破盾（组织者配突分战术高效吃突破 +900）；无尽双塔压板，C 位需高弹跳保胜场。",
    },
}

# 严格仅收录 docs/holy_mountain_guide.md 实机核验的角色绝技破盾属性（未验真角色不列入，绝不猜测）
VERIFIED_ULT_STYLES: dict[int, str] = {
    # 【速】绝技（白神期实机确认）
    1004: "速",  # 和泉
    1007: "速",  # 闪堂
    1012: "速",  # 望月
    1022: "速",  # 稻叶
    1030: "速",  # 真崎
    # 【技】绝技（野上期回放矩阵与实机图鉴确认）
    1002: "技",  # 龙宫寺 心叶
    1011: "技",  # 羽田 朱志香
    1013: "技",  # 百目鬼 剑
    1033: "技",  # 卧云 真昼（妖刀乱舞，2026-12-11 实机确认）
    1038: "技",  # 降旗
    1040: "技",  # 美星
    1042: "技",  # 远野 桐
    # 【力】绝技（希雅期实机确认）
    1018: "力",  # 毒岛（中投教科书实机红拳头确认）
    1020: "力",  # 佐久间（流星灌篮）
    1032: "力",  # 先斗
    1046: "力",  # 希雅
    # 【无属性】绝技（出羽期与实机确认）
    1005: "无属性",  # 亚理纱（强袭驱进为无属性篮板增益，不破速盾；2027-01-02 实机纠偏）
    1009: "无属性",  # 克拉丽丝
    1010: "无属性",  # 早濑（铁壁护卫为无属性篮板增益，不破力盾；2026-12-15 实机纠偏）
    1016: "无属性",  # 雨森
    1017: "无属性",  # 皆川
    1025: "无属性",  # 春澄
}

# 严格仅收录实机核验的动作卡/器材技能 ID → 属性色（未验真一律不猜测）
VERIFIED_SKILL_ID_STYLES: dict[int, str] = {
    210388: "技",  # 从容一箭（36001 千金一掷）
    210386: "技",  # 无惧重围（32003 起跳之星）
    210384: "技",  # 渐入佳境+（31003 一砖入魂）
    210390: "速",  # 掌落无声（33002 神谕之牌）
    210459: "速",  # 掌落无声+（33002 满星神谕之牌）
    210389: "力",  # 气盛如虹（34003 充能汉堡）
}

# 回合结束原因与对决动作可读文案（仅做中文展示润色）
VERSUS_ACTION_LABELS: dict[int, str] = {
    1001: "突破",
    1002: "背打",
    1003: "挡拆",
    1004: "传球/组织",
    1005: "传切",
    1011: "上篮",
    1012: "扣篮",
    1013: "中投",
    1014: "三分",
    1015: "勾手",
    1016: "抛投",
    1020: "后撤/横撤",
    1021: "卡位/篮板",
}

ULT_FAIL_REASON_LABELS: dict[str, str] = {
    "condition_is_not_met": "条件未满足",
    "energy_not_enough": "能量不足",
    "cooldown": "冷却中",
    "already_used": "次数耗尽",
    "position_not_met": "站位不符",
}

_RE_GROUP_PVP_NAME = re.compile(
    r"group_pvp_(\d+)-(\d+)_bo3_(\d+)_sub_(\d+)_(\d+)", re.IGNORECASE
)
_RE_PAIR_NAME = re.compile(r"(?:^|[^0-9])(\d{4,12})-(\d{4,12})_(\d{9,12})")
_RE_LOG_TS = re.compile(r"^\[(\d{2})-(\d{2})\s+(\d{2}):(\d{2}):(\d{2})\]")
_RE_LOG_FILE_DATE = re.compile(r"^(\d{2})_(\d{2})___(\d{2})_(\d{2})_(\d{2})")
_RE_PC_FIELD_INT = re.compile(r"\b(chapter_id|level|new_rank|total_point)\s*=\s*(-?\d+)")
_RE_PC_FIELD_BOOL = re.compile(r"\b(new_mark|ok)\s*=\s*(true|false)", re.IGNORECASE)
_RE_BOSS_BUFF = re.compile(r"InitBossBuffFx:\s+(\d+)\s+(\d+)\s+(\d+)")
_RE_MATCH_FINISH = re.compile(r"\[MATCH_DEBUG\]MatchFinish:\s+(\d+)\s+(\d+)")
_RE_PERF_EVENT = re.compile(r"fileName\s*=\s*performance/(skill|buff)_(\d+)")
_RE_ULT_STEP = re.compile(r"触发的时候有大招,step_id=\s*(\d+)")


# ---------------------------------------------------------------------------
# 静态数据加载与基础纯函数
# ---------------------------------------------------------------------------

def _read_json(path: str, default: Any = None, locked: bool = True) -> Any:
    data, _status = read_json_safe(path, default=default, locked=locked)
    return data


def _resolve_profile_base_dir(repo_root: Any = _UNSET) -> Optional[str]:
    if repo_root is _UNSET or repo_root is None:
        return None if REPO_ROOT == _INITIAL_REPO_ROOT else REPO_ROOT
    if repo_root == _INITIAL_REPO_ROOT:
        return None
    return str(repo_root)


def get_battles_dir(
    data_dir: Optional[str] = None,
    repo_root: Any = _UNSET,
    profile_id: Optional[str] = None,
) -> str:
    if data_dir:
        return data_dir
    return profile_store.get_battles_dir(
        profile_id=profile_id,
        base_dir=_resolve_profile_base_dir(repo_root),
    )


def load_characters_map(repo_root: str = REPO_ROOT) -> dict[int, dict[str, Any]]:
    path = os.path.join(repo_root, "data", "hoopgirls", "characters.json")
    raw = _read_json(path, default=[])
    if not isinstance(raw, list):
        return {}
    return {int(c["id"]): c for c in raw if isinstance(c, dict) and str(c.get("id", "")).isdigit()}


def load_skill_catalog(repo_root: str = REPO_ROOT) -> dict[int, dict[str, Any]]:
    path = os.path.join(repo_root, "data", "skill_catalog.json")
    raw = _read_json(path, default={})
    src = raw.get("skills", raw) if isinstance(raw, dict) else {}
    out: dict[int, dict[str, Any]] = {}
    if isinstance(src, dict):
        for k, v in src.items():
            if str(k).isdigit() and isinstance(v, dict):
                out[int(k)] = v
    return out


def load_verified_skill_styles(
    repo_root: str = REPO_ROOT,
    skill_catalog: Optional[dict[int, dict[str, Any]]] = None,
) -> dict[int, str]:
    """
    仅从 data/equipment_guide_db.json 中 action_card_style 已核验项（速/技/力）
    与 VERIFIED_SKILL_ID_STYLES 构建 skill_id -> style 真值映射，绝不猜测未核验项。
    """
    styles: dict[int, str] = dict(VERIFIED_SKILL_ID_STYLES)
    eq_path = os.path.join(repo_root, "data", "equipment_guide_db.json")
    eq_raw = _read_json(eq_path, default={})
    equipments = eq_raw.get("equipments", []) if isinstance(eq_raw, dict) else []
    if not isinstance(equipments, list):
        equipments = []

    name_to_style: dict[str, str] = {}
    for eq in equipments:
        if not isinstance(eq, dict):
            continue
        st = str(eq.get("action_card_style") or "").strip()
        if st not in ("速", "技", "力"):
            continue
        sname = str(eq.get("skill_name") or "").strip()
        if sname:
            name_to_style[sname] = st
            # 去掉「银·」「金·」前缀做精确匹配
            clean = re.sub(r"^[金银铜]\s*[·・.]\s*", "", sname)
            if clean:
                name_to_style[clean] = st

    if skill_catalog and name_to_style:
        for sid, info in skill_catalog.items():
            if sid in styles:
                continue
            nm = str(info.get("name") or "").strip()
            if nm in name_to_style:
                styles[sid] = name_to_style[nm]
            else:
                clean = re.sub(r"^[金银铜]\s*[·・.]\s*", "", nm)
                if clean in name_to_style:
                    styles[sid] = name_to_style[clean]
    return styles


_HEAD_MAP_CACHE: dict[str, dict[int, str]] = {}


def _build_head_file_map(repo_root: str = REPO_ROOT) -> dict[int, str]:
    cached = _HEAD_MAP_CACHE.get(repo_root)
    if cached is not None:
        return cached
    heads_dir = os.path.join(repo_root, "data", "hoopgirls", "heads")
    mapping: dict[int, str] = {}
    if os.path.isdir(heads_dir):
        for fn in os.listdir(heads_dir):
            m = re.match(r"portrait_head_(\d+)_.*\.png$", fn)
            if m:
                mapping[int(m.group(1))] = fn
    _HEAD_MAP_CACHE[repo_root] = mapping
    return mapping


def _char_head_url(cmeta: dict[str, Any], head_map: Optional[dict[int, str]] = None) -> str:
    cid = int(cmeta.get("id") or 0) if isinstance(cmeta, dict) else 0
    if head_map is None:
        head_map = _build_head_file_map()
    if cid and cid in head_map:
        return f"/assets/heads/{urllib.parse.quote(head_map[cid])}"
    imgs = cmeta.get("images") if isinstance(cmeta, dict) else None
    if isinstance(imgs, dict):
        ph = imgs.get("portrait_head") or ""
        if ph:
            base = os.path.basename(str(ph))
            return f"/assets/heads/{urllib.parse.quote('portrait_head_' + base)}"
    return ""


def classify_skill_ids(skill_ids: list[int]) -> dict[str, Any]:
    """
    严格按 docs/code-and-log-map.md 口径拆分 skill_cfg_id_list：
      - 6300000..7999999: 行为卡/动作卡（尾数 03=金, 02=银, 01=铜）
      - 200000..219999: 育成/器材被动技能
      - 1000000..1999999: 角色自带大招 (10xx001)
      - 2000000..2999999: 角色核心被动 (20xx001)
      - 3000000..3999999: 固定系统/流派被动
    """
    action_cards: list[int] = []
    gold_actions: list[int] = []
    passives: list[int] = []
    ults: list[int] = []
    char_passives: list[int] = []
    system_passives: list[int] = []

    for raw in skill_ids or []:
        try:
            sid = int(raw)
        except (TypeError, ValueError):
            continue
        if 6300000 <= sid < 8000000:
            action_cards.append(sid)
            if sid % 10 == 3:
                gold_actions.append(sid)
        elif 200000 <= sid < 220000:
            passives.append(sid)
        elif 1000000 <= sid < 2000000:
            ults.append(sid)
        elif 2000000 <= sid < 3000000:
            char_passives.append(sid)
        elif 3000000 <= sid < 4000000:
            system_passives.append(sid)
        else:
            passives.append(sid)

    return {
        "action_count": len(action_cards),
        "gold_action_count": len(gold_actions),
        "passive_count": len(passives),
        "ult_ids": ults,
        "char_passive_ids": char_passives,
        "system_passive_count": len(system_passives),
        "action_ids": action_cards,
        "passive_ids": passives,
        "summary_text": f"{len(action_cards)}行为({len(gold_actions)}金)+{len(passives)}被动",
    }


def calc_guild_war_shoot_bonus(shoot_stat: int, is_scorer: bool) -> dict[str, Any]:
    """
    协会赛终局投射整百个人加成精确分段公式（15/15 实机零误差）：
      - 1200..1599 (4档): 每满100点 非得分手 +1.0% / 得分手 +2.0%
      - 1600..1999 (4档): 每满100点 非得分手 +1.5% / 得分手 +2.5%
      - >= 2000    (无上限): 每满100点 非得分手 +2.0% / 得分手 +3.0%
    """
    s = int(shoot_stat or 0)
    tiers = max(0, (s - 1200) // 100)
    t1 = min(tiers, 4)
    t2 = min(max(0, tiers - 4), 4)
    t3 = max(0, tiers - 8)
    if is_scorer:
        bonus_pct = t1 * 2.0 + t2 * 2.5 + t3 * 3.0
        next_step = 2.0 if s < 1500 else (2.5 if s < 1900 else 3.0)
    else:
        bonus_pct = t1 * 1.0 + t2 * 1.5 + t3 * 2.0
        next_step = 1.0 if s < 1500 else (1.5 if s < 1900 else 2.0)

    next_target = 1200 if s < 1200 else ((s // 100) + 1) * 100
    gap = next_target - s
    return {
        "bonus_pct": round(bonus_pct, 2),
        "next_target": next_target,
        "gap": gap,
        "next_step_pct": next_step,
        "near_threshold": s >= 1150 and gap <= 35,
    }


def resolve_skill_name(
    sid: int,
    skill_catalog: dict[int, dict[str, Any]],
    chars_map: dict[int, dict[str, Any]],
) -> str:
    if sid in skill_catalog:
        nm = str(skill_catalog[sid].get("name") or "").strip()
        if nm:
            return nm
    # 9 位子技能效果 ID（如 204600102 -> 2046001 华彩领舞者、103700105 -> 1037001 战车重炮）
    if 100_000_000 <= sid < 300_000_000:
        parent_nm = resolve_skill_name(sid // 100, skill_catalog, chars_map)
        if parent_nm != str(sid // 100):
            return parent_nm
    if 1000000 <= sid < 2000000:
        cid = sid // 1000
        cmeta = chars_map.get(cid) or {}
        ult = cmeta.get("ultimate_skill") or {}
        if ult.get("name"):
            return f"大招·{ult['name']}"
        if cmeta.get("short_name"):
            return f"{cmeta['short_name']}·绝技"
    if 2000000 <= sid < 3000000:
        cid = (sid - 1000000) // 1000
        cmeta = chars_map.get(cid) or {}
        for ex in cmeta.get("extra_skill_details") or []:
            if isinstance(ex, dict) and ex.get("name"):
                return f"被动·{ex['name']}"
        if cmeta.get("short_name"):
            return f"{cmeta['short_name']}·核心被动"
    return str(sid)


def _format_duty_suit(duty_suit: Any, slot_idx: int) -> str:
    if not isinstance(duty_suit, list) or slot_idx >= len(duty_suit):
        return "-"
    try:
        val = int(duty_suit[slot_idx])
    except (TypeError, ValueError):
        return "-"
    return DUTY_SUIT_LABELS.get(val, str(val))


def _make_card_fingerprint(char_id: int, rank: int, stats_6d: dict[str, int]) -> str:
    vals = [str(stats_6d.get(k, 0)) for k in ("101", "102", "103", "104", "105", "106")]
    return f"{char_id}_{rank}_{'_'.join(vals)}"


# ---------------------------------------------------------------------------
# 路径发现与安全隔离（零个人硬编码，严格排除 K3_PVP_REPLAY）
# ---------------------------------------------------------------------------

def discover_game_paths(
    docs_root: Any = _UNSET,
    log_dir: Any = _UNSET,
) -> tuple[Optional[str], Optional[str]]:
    r_docs = None if docs_root is _UNSET else docs_root
    r_logs = None if log_dir is _UNSET else log_dir
    need_auto_docs = docs_root is _UNSET
    need_auto_logs = log_dir is _UNSET
    if (need_auto_docs or need_auto_logs) and resolve_game_dirs is not None:
        try:
            d, l = resolve_game_dirs(interactive_on_missing=False)
            if need_auto_docs and d and os.path.isdir(d):
                r_docs = d
            if need_auto_logs and l and os.path.isdir(l):
                r_logs = l
        except Exception:
            pass
    if need_auto_logs and r_docs and not r_logs:
        cand = os.path.join(r_docs, "Logs")
        if os.path.isdir(cand):
            r_logs = cand
    if r_docs and not os.path.isdir(r_docs):
        r_docs = None
    if r_logs and not os.path.isdir(r_logs):
        r_logs = None
    return r_docs, r_logs


def _path_has_forbidden_dir(path: str) -> bool:
    parts = [p.lower() for p in path.replace("\\", "/").split("/")]
    return any(p in FORBIDDEN_DIR_NAMES for p in parts)


def _extract_ob_eid(path: str) -> str:
    for part in path.replace("\\", "/").split("/"):
        if part.startswith("ob_") and part[3:].isdigit():
            return part[3:]
    return ""


def discover_plaintext_replays(docs_root: Optional[str]) -> list[tuple[str, str]]:
    """
    扫描 Documents/ob_<eid>/ 下全部明文回放 JSON，返回 [(file_path, my_eid), ...]。
    涵盖：
      - c5cc_<eid>/**/*.json
      - c5cc_<eid>_match_detail/**/*.json
      - 65e0_*/**/*.json
      - GUILD_WAR_CRITICAL_REPORT/**/*.json
    硬红线：严格跳过 K3_PVP_REPLAY 目录！
    """
    if not docs_root or not os.path.isdir(docs_root):
        return []
    found: dict[str, str] = {}
    for ob_dir in sorted(glob.glob(os.path.join(docs_root, "ob_*"))):
        if not os.path.isdir(ob_dir):
            continue
        ob_name = os.path.basename(ob_dir)
        my_eid = ob_name[3:] if ob_name.startswith("ob_") and ob_name[3:].isdigit() else ""
        try:
            entries = sorted(os.listdir(ob_dir))
        except OSError:
            continue
        for entry in entries:
            low = entry.lower()
            if low in FORBIDDEN_DIR_NAMES:
                continue
            sub = os.path.join(ob_dir, entry)
            if not os.path.isdir(sub):
                continue
            is_target = (
                low.startswith("c5cc_")
                or low.startswith("65e0_")
                or low == "guild_war_critical_report"
            )
            if not is_target:
                continue
            for fp in glob.glob(os.path.join(sub, "**", "*.json"), recursive=True):
                if _path_has_forbidden_dir(fp):
                    continue
                if os.path.isfile(fp):
                    found[os.path.abspath(fp)] = my_eid
    items = list(found.items())
    items.sort(key=lambda it: os.path.getmtime(it[0]) if os.path.exists(it[0]) else 0.0, reverse=True)
    return items


# ---------------------------------------------------------------------------
# PVP / 协会赛回放解析（含己方视角自动校正、BO3 归组、技能触发与走势）
# ---------------------------------------------------------------------------

def detect_my_side(data: dict[str, Any], source_path: str = "", my_eid: str = "") -> str:
    """
    自动判定己方是 home 还是 away：
      1. 优先用 ob_<my_eid> 匹配 meta_data.players[0..4] / [5..9] 的 role_id；
      2. 其次解析文件名中的 `<home_eid>-<away_eid>` 匹配 my_eid；
      3. 兜底返回 "home"。
    """
    eid = str(my_eid or _extract_ob_eid(source_path) or "").strip()
    pre = data.get("pre_match_data") or {}
    meta = pre.get("meta_data") or {}
    players = meta.get("players") or []
    if eid and isinstance(players, list) and len(players) >= 10:
        home_hits = sum(1 for p in players[:5] if isinstance(p, dict) and str(p.get("role_id") or "") == eid)
        away_hits = sum(1 for p in players[5:10] if isinstance(p, dict) and str(p.get("role_id") or "") == eid)
        if away_hits > home_hits and away_hits > 0:
            return "away"
        if home_hits > away_hits and home_hits > 0:
            return "home"
    if eid and source_path:
        bn = os.path.basename(source_path)
        m = _RE_GROUP_PVP_NAME.search(bn) or _RE_PAIR_NAME.search(bn)
        if m:
            h_id, a_id = m.group(1), m.group(2)
            if a_id == eid and h_id != eid:
                return "away"
            if h_id == eid and a_id != eid:
                return "home"
    return "home"


def classify_replay_mode_and_series(
    source_path: str,
    my_eid: str = "",
    data: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """
    基于 pre_match_data.battle_info.match_reason 精准分流玩法并提取 BO3 归组键：
      - match_reason == 2 / match_template_id == 9  -> arena (竞技场)
      - match_reason == 15 / match_template_id == 27 -> group_pvp (小组杯赛 BO3)
      - GUILD_WAR_CRITICAL_REPORT/                   -> guild_war (协会赛)
      - 兜底再按路径/文件名判定，绝不把小组杯赛误判为协会赛。
    """
    norm = source_path.replace("\\", "/")
    bn = os.path.basename(norm)
    low_norm = norm.lower()
    low_bn = bn.lower()

    battle_info = {}
    if isinstance(data, dict):
        pre = data.get("pre_match_data")
        if isinstance(pre, dict) and isinstance(pre.get("battle_info"), dict):
            battle_info = pre["battle_info"]

    raw_reason = battle_info.get("match_reason")
    raw_tpl = battle_info.get("match_template_id")
    m_gp = _RE_GROUP_PVP_NAME.search(bn)

    if "guild_war_critical_report" in low_norm:
        mode = "guild_war"
    elif raw_reason == 2 or (raw_reason is None and raw_tpl == 9):
        mode = "arena"
    elif raw_reason == 15 or (raw_reason is None and raw_tpl == 27):
        mode = "group_pvp"
    elif m_gp or "/65e0_" in low_norm or low_bn.startswith("group_pvp_"):
        mode = "group_pvp"
    else:
        mode = "arena"

    series_id = ""
    bo3_game = 0
    series_ts = 0
    if m_gp:
        a, b = m_gp.group(1), m_gp.group(2)
        bo3_game = int(m_gp.group(3))
        series_ts = int(m_gp.group(5))
        pair = "-".join(sorted((a, b)))
        # 同场 BO3 可能在不同文件里有 ±5 秒时间戳差异，按 60 秒桶归一
        ts_bucket = series_ts // 60
        s_prefix = "gw" if mode == "guild_war" else "gp"
        series_id = f"{s_prefix}_{pair}_{ts_bucket}"
    return {
        "mode": mode,
        "series_id": series_id,
        "bo3_game": bo3_game,
        "series_ts": series_ts,
        "my_eid": my_eid or _extract_ob_eid(source_path),
        "match_reason": raw_reason,
        "match_template_id": raw_tpl,
    }


def _infer_replay_timestamp(source_path: str, data: dict[str, Any]) -> float:
    bn = os.path.basename(source_path)
    m_gp = _RE_GROUP_PVP_NAME.search(bn)
    if m_gp:
        ts = int(m_gp.group(5))
        if 1_600_000_000 <= ts <= 2_200_000_000:
            return float(ts)
    m_pair = _RE_PAIR_NAME.search(bn)
    if m_pair:
        ts = int(m_pair.group(3))
        if 1_600_000_000 <= ts <= 2_200_000_000:
            return float(ts)
    # 尝试解析 c5cc_*_match_detail/2026_12_04/15-02-23_1/...
    m_dir = re.search(r"(\d{4})_(\d{2})_(\d{2})[/\\](\d{2})-(\d{2})-(\d{2})", source_path)
    if m_dir:
        try:
            dt = datetime(
                int(m_dir.group(1)),
                int(m_dir.group(2)),
                int(m_dir.group(3)),
                int(m_dir.group(4)),
                int(m_dir.group(5)),
                int(m_dir.group(6)),
            )
            return dt.timestamp()
        except ValueError:
            pass
    try:
        return float(os.path.getmtime(source_path))
    except OSError:
        return time.time()


def _build_battle_id(mode: str, match_id: Any, source_path: str, ts: float) -> str:
    prefix = {"arena": "ar", "group_pvp": "gp", "guild_war": "gw"}.get(mode, "bt")
    mid = str(match_id or "").strip()
    if mid and re.match(r"^[A-Za-z0-9_-]{4,64}$", mid):
        return f"{prefix}_{mid}"
    sig = f"{mode}|{os.path.basename(source_path)}|{int(ts)}"
    h = hashlib.sha1(sig.encode("utf-8", errors="ignore")).hexdigest()[:12]
    return f"{prefix}_{h}"


def _extract_auras(effect_list: Any) -> list[dict[str, Any]]:
    if not isinstance(effect_list, list):
        return []
    out: list[dict[str, Any]] = []
    for item in effect_list:
        if not isinstance(item, dict):
            continue
        tbl = item.get("match_player_all_property_tbl")
        if not isinstance(tbl, dict) or not tbl:
            continue
        out.append({
            "source_type": item.get("source_type"),
            "source_id": item.get("source_id"),
            "effects": {str(k): round(float(v), 4) for k, v in tbl.items() if isinstance(v, (int, float))},
        })
    return out


_STAMINA_SKILL_KW = ("耐力", "精力", "体力", "续航", "治愈", "恢复", "补充", "装填", "回能")
_ENERGY_SKILL_KW = ("能量", "充能", "回能", "领舞", "华彩", "鼓舞", "激励")
_TACTICAL_NOISE_KW = (
    "抗干扰",
    "升星强化",
    "通用天赋",
    "得分手天赋",
    "组织者天赋",
    "防守者天赋",
    "核心权重",
    "无情终结者",
)


def _skill_targets_set(skill_info: dict[str, Any]) -> set[int]:
    at = skill_info.get("action_target_player_tbl")
    out: set[int] = set()
    if isinstance(at, dict):
        for v in at.values():
            if isinstance(v, list):
                for x in v:
                    if isinstance(x, int):
                        out.add(x)
    return out


def _pick_resource_source_skill(
    sks: list[dict[str, Any]],
    target_idx: int,
    kind: str,
    skill_catalog: dict[int, dict[str, Any]],
    chars_map: dict[int, dict[str, Any]],
) -> Optional[tuple[int, int, str]]:
    """
    从同 (round, step) 触发技能中为精力/能量变化归因最可信的来源技能：
    返回 (actor_idx, skill_id, skill_name)，无明确来源返回 None。
    """
    kws = _STAMINA_SKILL_KW if kind == "stamina" else _ENERGY_SKILL_KW
    best: Optional[tuple[int, int, int, str]] = None
    for sk in sks:
        if not isinstance(sk, dict):
            continue
        pidx = sk.get("player_idx")
        si = sk.get("skill_info") or {}
        sid = si.get("skill_id")
        if not (isinstance(pidx, int) and isinstance(sid, int)):
            continue
        if 3000000 <= sid < 4000000:
            continue
        targets = _skill_targets_set(si)
        if targets and target_idx not in targets and pidx != target_idx:
            continue
        if not targets and pidx != target_idx:
            continue

        nm = resolve_skill_name(sid, skill_catalog, chars_map)
        if any(nk in nm for nk in _TACTICAL_NOISE_KW):
            continue
        # 跳过纯面板动作卡/升星卡（6300xxx 除明确含能量/耐力关键词外）
        if 6300000 <= sid < 8000000 and not any(k in nm for k in kws):
            continue

        score = 0
        has_kw = any(k in nm for k in kws)
        is_cross = pidx != target_idx and target_idx in targets
        is_ult = 1000000 <= sid < 2000000
        is_char_passive = (2000000 <= sid < 3000000) or (200_000_000 <= sid < 300_000_000)
        if is_cross and has_kw:
            score = 100
        elif is_ult and (is_cross or has_kw):
            score = 92
        elif is_char_passive and (is_cross or has_kw):
            score = 88
        elif has_kw:
            score = 80
        elif is_cross and is_char_passive:
            score = 65
        else:
            continue

        if best is None or score > best[0]:
            best = (score, pidx, sid, nm)
    if best is None:
        return None
    return best[1], best[2], best[3]


def _extract_tactical_axis(
    inm: dict[str, Any],
    my_side: str,
    players_by_idx: dict[int, dict[str, Any]],
    skill_catalog: dict[int, dict[str, Any]],
    chars_map: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """
    基于 in_match_data.rounds + skills + property(201=精力, 202=精力上限, 301=能量, 302=能量上限)
    提取客观「战术节奏轴」：大招释放时间、精力回复流向与技能充能流向。
    """
    rounds_raw = inm.get("rounds") or []
    skills_raw = inm.get("skills") or []
    prop_raw = inm.get("property") or []

    # 1. 建立 round -> (period, clock_str, sort_sec) 映射（支持常规 180s 与加时 OT）
    first_period_len = 180.0
    if rounds_raw and isinstance(rounds_raw[0], dict):
        lt0 = float(rounds_raw[0].get("period_left_time") or 0)
        if lt0 >= 60:
            first_period_len = lt0
    ot_lens: dict[int, float] = {}
    for rd in rounds_raw:
        if not isinstance(rd, dict):
            continue
        p = int(rd.get("period_idx") or 1)
        if p >= 2:
            lt = float(rd.get("period_left_time") or 0)
            ot_lens[p] = max(ot_lens.get(p, 18.0), lt)

    round_clock: dict[int, tuple[int, str, float]] = {}
    max_sort_sec = first_period_len
    for rd in rounds_raw:
        if not isinstance(rd, dict):
            continue
        ri = int(rd.get("round_idx") or 0)
        p = int(rd.get("period_idx") or 1)
        lt = float(rd.get("period_left_time") or 0)
        if p <= 1:
            el = max(0.0, first_period_len - lt)
            cstr = f"{int(el) // 60:02d}:{int(el) % 60:02d}"
            ssec = round(el, 1)
        else:
            ol = ot_lens.get(p, 18.0)
            el = max(0.0, ol - lt)
            cstr = f"OT{p - 1} {int(el) // 60:02d}:{int(el) % 60:02d}"
            prev_ot = sum(ot_lens.get(k, 18.0) for k in range(2, p))
            ssec = round(first_period_len + prev_ot + el, 1)
        round_clock[ri] = (p, cstr, ssec)
        if ssec > max_sort_sec:
            max_sort_sec = ssec

    # 2. 按 (round_idx, step_idx) 索引技能
    skills_by_rs: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)
    for sk in skills_raw:
        if isinstance(sk, dict):
            r = int(sk.get("round_idx") or 0)
            s = int(sk.get("step_idx") or 0)
            skills_by_rs[(r, s)].append(sk)

    # 3. 顺序追踪 property 里的 201(精力) / 202(上限) / 301(能量) / 302(上限)
    cur_201: dict[int, float] = {}
    cap_202: dict[int, float] = {}
    cur_301: dict[int, float] = {}
    cap_302: dict[int, float] = {}
    ult_spent_rs: set[tuple[int, int, int]] = set()
    prop_changes: dict[tuple[int, int], list[dict[str, Any]]] = defaultdict(list)

    for item in prop_raw:
        if not isinstance(item, dict):
            continue
        r = int(item.get("round_idx") or 0)
        s = int(item.get("step_idx") or 0)
        tbl = item.get("player_property_tbl")
        entries: list[tuple[int, dict[str, Any]]] = []
        if isinstance(tbl, list):
            for idx, v in enumerate(tbl, 1):
                if isinstance(v, dict):
                    entries.append((idx, v))
        elif isinstance(tbl, dict):
            for k, v in tbl.items():
                if str(k).isdigit() and isinstance(v, dict):
                    entries.append((int(k), v))
        for pidx, v in entries:
            if "202" in v and isinstance(v["202"], (int, float)):
                cap_202[pidx] = float(v["202"])
            if "302" in v and isinstance(v["302"], (int, float)):
                cap_302[pidx] = float(v["302"])
            if "201" in v and isinstance(v["201"], (int, float)):
                nv = float(v["201"])
                if pidx in cur_201 and r >= 1:
                    dl = nv - cur_201[pidx]
                    if dl >= 40.0:
                        cap = int(round(cap_202.get(pidx, 0.0)))
                        prop_changes[(r, s)].append({
                            "kind": "stamina",
                            "target_idx": pidx,
                            "before": int(round(cur_201[pidx])),
                            "after": int(round(nv)),
                            "cap": cap,
                            "delta": int(round(dl)),
                            "hit_cap": cap > 0 and int(round(nv)) >= cap,
                            "consumed": False,
                        })
                cur_201[pidx] = nv
            if "301" in v and isinstance(v["301"], (int, float)):
                nv = float(v["301"])
                ov = cur_301.get(pidx, 0.0)
                dl = nv - ov
                if dl <= -50.0:
                    ult_spent_rs.add((r, s, pidx))
                elif dl >= 10.0 and r >= 1:
                    # 排除刚释放大招后的系统自身返还，避免污染充能流向
                    if (r, s, pidx) not in ult_spent_rs:
                        cap = int(round(cap_302.get(pidx, 80.0)))
                        prop_changes[(r, s)].append({
                            "kind": "energy",
                            "target_idx": pidx,
                            "before": int(round(ov)),
                            "after": int(round(nv)),
                            "cap": cap,
                            "delta": int(round(dl)),
                            "hit_cap": cap > 0 and int(round(nv)) >= cap,
                            "consumed": False,
                        })
                cur_301[pidx] = nv

    def _pack_effect(ch: dict[str, Any]) -> dict[str, Any]:
        tm = players_by_idx.get(ch["target_idx"]) or {}
        return {
            "kind": ch["kind"],
            "target_idx": ch["target_idx"],
            "target_name": tm.get("name") or f"P{ch['target_idx']}",
            "target_pos": tm.get("pos") or "",
            "target_head": tm.get("head") or "",
            "target_is_mine": bool(tm.get("is_mine", False)),
            "delta": ch["delta"],
            "before": ch["before"],
            "after": ch["after"],
            "cap": ch["cap"],
            "hit_cap": bool(ch.get("hit_cap", False)),
        }

    events: list[dict[str, Any]] = []
    seen_ult: set[tuple[int, int, int, int]] = set()

    # 4. 提取全部大招节点，并将同一步直接关联的精力/能量流向合并挂载到大招下
    for (r, s), sks in sorted(skills_by_rs.items()):
        period, clock, sort_sec = round_clock.get(r, (1, "00:00", 0.0))
        changes = prop_changes.get((r, s), [])
        for sk in sks:
            si = sk.get("skill_info") or {}
            sid = si.get("skill_id")
            pidx = sk.get("player_idx")
            if not (isinstance(pidx, int) and isinstance(sid, int) and 1000000 <= sid < 2000000):
                continue
            ukey = (r, s, pidx, sid)
            if ukey in seen_ult:
                continue
            seen_ult.add(ukey)

            pm = players_by_idx.get(pidx) or {}
            targets = _skill_targets_set(si)
            attached: list[dict[str, Any]] = []
            for ch in changes:
                if ch["consumed"]:
                    continue
                tidx = ch["target_idx"]
                tm = players_by_idx.get(tidx) or {}
                same_team = bool(tm.get("is_mine", False)) == bool(pm.get("is_mine", False))
                if same_team and (tidx in targets or tidx == pidx):
                    ch["consumed"] = True
                    attached.append(_pack_effect(ch))

            events.append({
                "type": "ult",
                "round": r,
                "step": s,
                "period": period,
                "clock": clock,
                "sort_sec": sort_sec,
                "is_mine": bool(pm.get("is_mine", False)),
                "actor_idx": pidx,
                "actor_name": pm.get("name") or f"P{pidx}",
                "actor_pos": pm.get("pos") or "",
                "actor_head": pm.get("head") or "",
                "skill_id": sid,
                "skill_name": resolve_skill_name(sid, skill_catalog, chars_map),
                "effects": attached,
            })

    # 5. 提取独立的精力回复与能量充能事件（同一步同来源技能自动合并多目标）
    for (r, s), changes in sorted(prop_changes.items()):
        unconsumed = [c for c in changes if not c["consumed"]]
        if not unconsumed:
            continue
        period, clock, sort_sec = round_clock.get(r, (1, "00:00", 0.0))
        sks = skills_by_rs.get((r, s), [])
        grouped: dict[tuple[str, int, int, str], list[dict[str, Any]]] = defaultdict(list)

        for ch in unconsumed:
            kind = ch["kind"]
            tidx = ch["target_idx"]
            src = _pick_resource_source_skill(sks, tidx, kind, skill_catalog, chars_map)
            if src is None:
                # 无明确技能来源：精力大额回血保留为自身回体，能量自然微增忽略防噪音
                if kind == "stamina" and ch["delta"] >= 100:
                    actor_idx, sid, sname = tidx, 0, "耐力回复"
                else:
                    continue
            else:
                actor_idx, sid, sname = src
            grouped[(kind, actor_idx, sid, sname)].append(_pack_effect(ch))

        for (kind, actor_idx, sid, sname), effs in grouped.items():
            pm = players_by_idx.get(actor_idx) or {}
            events.append({
                "type": kind,  # "stamina" or "energy"
                "round": r,
                "step": s,
                "period": period,
                "clock": clock,
                "sort_sec": sort_sec,
                "is_mine": bool(pm.get("is_mine", False)),
                "actor_idx": actor_idx,
                "actor_name": pm.get("name") or f"P{actor_idx}",
                "actor_pos": pm.get("pos") or "",
                "actor_head": pm.get("head") or "",
                "skill_id": sid,
                "skill_name": sname,
                "effects": effs,
            })

    # 按时间/回合/step/事件优先级（大招在前）排序
    type_order = {"ult": 0, "energy": 1, "stamina": 2}
    events.sort(key=lambda e: (e["sort_sec"], e["round"], e["step"], type_order.get(e["type"], 9)))
    events = events[:180]

    # 6. 聚合纯客观的资源流向摘要（谁吃到了多少精力/能量）
    my_stam: dict[int, dict[str, Any]] = {}
    my_ener: dict[int, dict[str, Any]] = {}
    opp_stam: dict[int, dict[str, Any]] = {}
    opp_ener: dict[int, dict[str, Any]] = {}

    for ev in events:
        for ef in ev.get("effects") or []:
            tidx = ef["target_idx"]
            bucket = (
                (my_stam if ef["target_is_mine"] else opp_stam)
                if ef["kind"] == "stamina"
                else (my_ener if ef["target_is_mine"] else opp_ener)
            )
            row = bucket.setdefault(tidx, {
                "player_idx": tidx,
                "name": ef["target_name"],
                "pos": ef["target_pos"],
                "head": ef["target_head"],
                "total": 0,
                "count": 0,
                "hit_cap_count": 0,
            })
            row["total"] += int(ef["delta"])
            row["count"] += 1
            if ef.get("hit_cap"):
                row["hit_cap_count"] += 1

    def _sorted_targets(m: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
        return sorted(m.values(), key=lambda x: (-x["total"], x["player_idx"]))

    summary = {
        "total_duration_sec": round(max(first_period_len, max_sort_sec), 1),
        "my_ult_count": sum(1 for e in events if e["type"] == "ult" and e["is_mine"]),
        "opp_ult_count": sum(1 for e in events if e["type"] == "ult" and not e["is_mine"]),
        "stamina_event_count": sum(
            1 for e in events
            if e["type"] == "stamina" or any(ef["kind"] == "stamina" for ef in e.get("effects") or [])
        ),
        "energy_event_count": sum(
            1 for e in events
            if e["type"] == "energy" or any(ef["kind"] == "energy" for ef in e.get("effects") or [])
        ),
        "my_stamina_targets": _sorted_targets(my_stam),
        "my_energy_targets": _sorted_targets(my_ener),
        "opp_stamina_targets": _sorted_targets(opp_stam),
        "opp_energy_targets": _sorted_targets(opp_ener),
    }
    return events, summary


def _extract_timeline_and_rounds(
    inm: dict[str, Any],
    my_side: str,
    players_by_idx: dict[int, dict[str, Any]],
    skill_catalog: dict[int, dict[str, Any]],
    chars_map: dict[int, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rounds_raw = inm.get("rounds") or []
    steps_raw = inm.get("steps") or []
    skills_raw = inm.get("skills") or []
    morale_raw = inm.get("morale") or []

    # 士气按 round 聚合（team_name: 1=home, 2=away）
    morale_by_round: dict[int, dict[str, int]] = {}
    cur_home_m = 0
    cur_away_m = 0
    for m in morale_raw:
        if not isinstance(m, dict):
            continue
        r_idx = int(m.get("round") or 0)
        t_code = int(m.get("team_name") or 0)
        val = int(m.get("morale_val") or 0)
        if t_code == 1:
            cur_home_m = val
        elif t_code == 2:
            cur_away_m = val
        if r_idx > 0:
            morale_by_round[r_idx] = {"home": cur_home_m, "away": cur_away_m}

    # 大招释放按 round 聚合
    ults_by_round: dict[int, list[dict[str, Any]]] = defaultdict(list)
    seen_ult_key: set[tuple[int, int, int]] = set()
    for ev in skills_raw:
        if not isinstance(ev, dict):
            continue
        pidx = ev.get("player_idx")
        r_idx = int(ev.get("round_idx") or 0)
        sid = (ev.get("skill_info") or {}).get("skill_id")
        if not (isinstance(pidx, int) and isinstance(sid, int) and 1000000 <= sid < 2000000):
            continue
        key = (r_idx, pidx, sid)
        if key in seen_ult_key:
            continue
        seen_ult_key.add(key)
        pm = players_by_idx.get(pidx) or {}
        ults_by_round[r_idx].append({
            "player_idx": pidx,
            "is_mine": pm.get("is_mine", False),
            "name": pm.get("name") or f"P{pidx}",
            "pos": pm.get("pos") or "",
            "skill_id": sid,
            "skill_name": resolve_skill_name(sid, skill_catalog, chars_map),
        })

    # steps 按 round 聚合：克制、主要进攻动作、失误/抢断/盖帽特征
    steps_by_round: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for st in steps_raw:
        if isinstance(st, dict):
            steps_by_round[int(st.get("round_idx") or 0)].append(st)

    timeline_points: list[dict[str, Any]] = []
    rounds_out: list[dict[str, Any]] = []

    prev_my = 0
    prev_opp = 0
    last_hm = 0
    last_am = 0

    for rd in rounds_raw:
        if not isinstance(rd, dict):
            continue
        r_idx = int(rd.get("round_idx") or 0)
        hs = int(rd.get("home_score") or 0)
        as_ = int(rd.get("away_score") or 0)
        my_s = hs if my_side == "home" else as_
        opp_s = as_ if my_side == "home" else hs
        d_my = my_s - prev_my
        d_opp = opp_s - prev_opp
        prev_my, prev_opp = my_s, opp_s

        mb = morale_by_round.get(r_idx)
        if mb:
            last_hm, last_am = mb["home"], mb["away"]
        my_m = last_hm if my_side == "home" else last_am
        opp_m = last_am if my_side == "home" else last_hm

        home_off = bool(rd.get("home_off"))
        my_off = home_off if my_side == "home" else (not home_off)
        ult_casts = ults_by_round.get(r_idx, [])

        # 分析本回合关键步（克制/终结动作）
        r_steps = steps_by_round.get(r_idx, [])
        restrain_hits: list[dict[str, Any]] = []
        last_actor_name = ""
        last_action_label = ""
        for st in r_steps:
            vs = st.get("versus") or {}
            if not isinstance(vs, dict):
                continue
            off_idx = vs.get("versus_off_player_idx") or st.get("core_player_idx")
            def_idx = vs.get("versus_def_player_idx")
            act_code = vs.get("versus")
            if isinstance(off_idx, int) and off_idx in players_by_idx:
                last_actor_name = players_by_idx[off_idx]["name"]
            if isinstance(act_code, int) and act_code in VERSUS_ACTION_LABELS:
                last_action_label = VERSUS_ACTION_LABELS[act_code]
            rr = vs.get("restrain_ratio")
            if isinstance(rr, (int, float)) and abs(rr) >= 0.09:
                off_nm = (players_by_idx.get(off_idx) or {}).get("name", "") if isinstance(off_idx, int) else ""
                def_nm = (players_by_idx.get(def_idx) or {}).get("name", "") if isinstance(def_idx, int) else ""
                restrain_hits.append({
                    "off": off_nm,
                    "def": def_nm,
                    "ratio": round(float(rr), 2),
                })

        key_tags: list[str] = []
        if ult_casts:
            key_tags.append("大招")
        if d_my >= 3 or d_opp >= 3:
            key_tags.append("三分")
        if restrain_hits:
            key_tags.append("强克制")
        end_reason = rd.get("round_end_reason")
        if d_my == 0 and d_opp == 0 and end_reason in (3, 4, 5, 6):
            key_tags.append("防守/失误")
        if rd.get("is_match_burst"):
            key_tags.append("决胜时刻")

        # 生成人类可读的一句战报摘要
        side_txt = "我方进攻" if my_off else "敌方进攻"
        parts = [side_txt]
        if last_actor_name:
            parts.append(f"{last_actor_name}{(' ' + last_action_label) if last_action_label else ''}")
        if d_my > 0:
            parts.append(f"我方 +{d_my} 分")
        elif d_opp > 0:
            parts.append(f"敌方 +{d_opp} 分")
        else:
            parts.append("未得分")
        if ult_casts:
            u_str = "、".join(f"{u['name']}开大" for u in ult_casts[:2])
            parts.append(u_str)

        is_key = bool(key_tags) or (r_idx == len(rounds_raw))

        timeline_points.append({
            "round": r_idx,
            "my_score": my_s,
            "opp_score": opp_s,
            "diff": my_s - opp_s,
            "my_morale": my_m,
            "opp_morale": opp_m,
            "my_ult": any(u["is_mine"] for u in ult_casts),
            "opp_ult": any(not u["is_mine"] for u in ult_casts),
            "ult_names": [u["name"] for u in ult_casts[:2]],
        })

        rounds_out.append({
            "round": r_idx,
            "period": int(rd.get("period_idx") or 1),
            "left_sec": int(rd.get("period_left_time") or 0),
            "my_off": my_off,
            "my_score": my_s,
            "opp_score": opp_s,
            "d_my": d_my,
            "d_opp": d_opp,
            "is_key": is_key,
            "tags": key_tags,
            "summary": " · ".join(parts),
            "ults": ult_casts,
            "restrains": restrain_hits[:2],
        })

    return timeline_points, rounds_out


def parse_pvp_replay(
    data: dict[str, Any],
    source_path: str = "",
    my_eid: str = "",
    chars_map: Optional[dict[int, dict[str, Any]]] = None,
    skill_catalog: Optional[dict[int, dict[str, Any]]] = None,
    mode_override: Optional[str] = None,
) -> Optional[tuple[dict[str, Any], dict[str, Any]]]:
    """解析单份 PVP 或协会赛明文 JSON，返回 (summary, detail)。非法/残缺返回 None。"""
    if not isinstance(data, dict):
        return None
    pre = data.get("pre_match_data")
    post = data.get("post_match_data")
    if not isinstance(pre, dict) or not isinstance(post, dict):
        return None
    meta = pre.get("meta_data") or {}
    players_raw = meta.get("players") or []
    if not isinstance(players_raw, list) or len(players_raw) < 10:
        return None

    chars_map = chars_map if chars_map is not None else load_characters_map()
    skill_catalog = skill_catalog if skill_catalog is not None else load_skill_catalog()

    cls_info = classify_replay_mode_and_series(source_path, my_eid=my_eid, data=data)
    mode = mode_override or cls_info["mode"]
    my_side = detect_my_side(data, source_path=source_path, my_eid=cls_info["my_eid"])
    opp_side = "away" if my_side == "home" else "home"

    battle_info = pre.get("battle_info") if isinstance(pre.get("battle_info"), dict) else {}
    raw_home_pvp_score = battle_info.get("home_pvp_score")
    raw_away_pvp_score = battle_info.get("away_pvp_score")
    my_pvp_score: Optional[int] = None
    opp_pvp_score: Optional[int] = None
    pvp_score_diff: Optional[int] = None
    if isinstance(raw_home_pvp_score, (int, float)) and isinstance(raw_away_pvp_score, (int, float)):
        hs_pvp = int(raw_home_pvp_score)
        as_pvp = int(raw_away_pvp_score)
        if hs_pvp > 0 or as_pvp > 0:
            my_pvp_score = hs_pvp if my_side == "home" else as_pvp
            opp_pvp_score = as_pvp if my_side == "home" else hs_pvp
            pvp_score_diff = my_pvp_score - opp_pvp_score

    stats_raw = post.get("statistics") or []
    score_data = post.get("score_data") or {}
    mvp_info = post.get("mvp_player_info") or {}
    inm = data.get("in_match_data") or {}

    home_mvp_list = mvp_info.get("home_player_mvp_score_tbl") or []
    away_mvp_map = mvp_info.get("away_player_mvp_score_tbl") or {}
    home_mvp_idx = int(mvp_info.get("home_mvp") or 0)
    away_mvp_idx = int(mvp_info.get("away_mvp") or 0)

    # 统计每人局内技能实际触发次数
    trig_by_player: dict[int, Counter[int]] = {i: Counter() for i in range(1, 11)}
    for ev in inm.get("skills") or []:
        if not isinstance(ev, dict):
            continue
        pidx = ev.get("player_idx")
        sid = (ev.get("skill_info") or {}).get("skill_id")
        if isinstance(pidx, int) and isinstance(sid, int) and pidx in trig_by_player:
            trig_by_player[pidx][sid] += 1

    # 统计每人开大未触发原因 (ultimate_skill.fail_params)
    ult_fails_by_player: dict[int, Counter[str]] = {i: Counter() for i in range(1, 11)}
    ult_raw = inm.get("ultimate_skill")
    if isinstance(ult_raw, dict):
        for ev_list in ult_raw.values():
            if not isinstance(ev_list, list):
                continue
            for ev in ev_list:
                if not isinstance(ev, dict):
                    continue
                pidx = ev.get("player_idx")
                fp = ev.get("fail_params")
                if isinstance(pidx, int) and pidx in ult_fails_by_player and isinstance(fp, dict):
                    ft = str(fp.get("fail_type") or "unknown")
                    ult_fails_by_player[pidx][ULT_FAIL_REASON_LABELS.get(ft, ft)] += 1

    players_by_idx: dict[int, dict[str, Any]] = {}
    my_players: list[dict[str, Any]] = []
    opp_players: list[dict[str, Any]] = []

    for idx, pl in enumerate(players_raw[:10], 1):
        if not isinstance(pl, dict):
            continue
        raw_side = "home" if idx <= 5 else "away"
        is_mine = raw_side == my_side
        slot_idx = (idx - 1) % 5
        pos = POS_LABELS[slot_idx]
        cid = int(pl.get("card_cfg_id") or 0)
        cmeta = chars_map.get(cid) or {}
        name = str(cmeta.get("short_name") or cid)
        head = _char_head_url(cmeta)
        role_types = list(cmeta.get("role_type") or [])
        is_scorer = "得分手" in role_types

        prop = pl.get("property") or {}
        stats_6d = {k: int(prop.get(k) or 0) for k in ("101", "102", "103", "104", "105", "106")}
        rank = int(pl.get("rank") or 0)
        sk_ids = [int(x) for x in (pl.get("skill_cfg_id_list") or []) if isinstance(x, (int, float))]
        sk_cls = classify_skill_ids(sk_ids)
        gw_bonus = calc_guild_war_shoot_bonus(stats_6d["101"], is_scorer) if mode == "guild_war" else None

        st = stats_raw[idx - 1] if idx - 1 < len(stats_raw) and isinstance(stats_raw[idx - 1], dict) else {}
        if raw_side == "home":
            mvp_score = home_mvp_list[slot_idx] if isinstance(home_mvp_list, list) and slot_idx < len(home_mvp_list) else 0
            is_mvp = idx == home_mvp_idx
        else:
            mvp_score = away_mvp_map.get(str(idx), 0) if isinstance(away_mvp_map, dict) else 0
            is_mvp = idx == away_mvp_idx

        trig = trig_by_player.get(idx, Counter())
        ult_triggers = sum(trig.get(uid, 0) for uid in sk_cls["ult_ids"])

        top_triggers: list[dict[str, Any]] = []
        for sid, cnt in trig.most_common(16):
            if 3000000 <= sid < 4000000:
                continue
            cat = (
                "ult" if 1000000 <= sid < 2000000
                else ("action" if 6300000 <= sid < 8000000 else "passive")
            )
            top_triggers.append({
                "skill_id": sid,
                "name": resolve_skill_name(sid, skill_catalog, chars_map),
                "count": cnt,
                "cat": cat,
            })

        # 携带但 0 触发提醒（仅检查育成被动 + 角色核心被动 + 大招，排除系统被动与基础通用动作）
        zero_triggers: list[dict[str, Any]] = []
        seen_z: set[int] = set()
        for sid in sk_cls["ult_ids"] + sk_cls["char_passive_ids"] + sk_cls["passive_ids"]:
            if sid in seen_z or trig.get(sid, 0) > 0:
                continue
            seen_z.add(sid)
            zero_triggers.append({
                "skill_id": sid,
                "name": resolve_skill_name(sid, skill_catalog, chars_map),
                "cat": "ult" if 1000000 <= sid < 2000000 else "passive",
            })

        ult_fail_reasons = [
            {"reason": r, "count": c}
            for r, c in ult_fails_by_player.get(idx, Counter()).most_common(4)
        ]

        box = {
            "PTS": int(st.get("PTS") or 0),
            "FG": int(st.get("FG") or 0),
            "FGA": int(st.get("FGA") or 0),
            "EPM": int(st.get("EPM") or 0),
            "EPA": int(st.get("EPA") or 0),
            "TPM": int(st.get("TPM") or 0),
            "TPA": int(st.get("TPA") or 0),
            "SLM": int(st.get("SLM") or 0),
            "SL": int(st.get("SL") or 0),
            "ZTM": int(st.get("ZTM") or 0),
            "ZT": int(st.get("ZT") or 0),
            "KLM": int(st.get("KLM") or 0),
            "KL": int(st.get("KL") or 0),
            "TPCG": int(st.get("TPCG") or 0),
            "TP": int(st.get("TP") or 0),
            "BDCG": int(st.get("BDCG") or 0),
            "BD": int(st.get("BD") or 0),
            "DCCG": int(st.get("DCCG") or 0),
            "DC": int(st.get("DC") or 0),
            "REB": int(st.get("REB") or 0),
            "ORB": int(st.get("ORB") or 0),
            "AST": int(st.get("AST") or 0),
            "STL": int(st.get("STL") or 0),
            "BLK": int(st.get("BLK") or 0),
            "CGFS": int(st.get("CGFS") or 0),
            "TOV": int(st.get("TOV") or 0),
            "SKC": int(st.get("SKC") or 0),
            "LKC": int(st.get("LKC") or 0),
            "JKC": int(st.get("JKC") or 0),
        }

        p_obj = {
            "player_idx": idx,
            "is_mine": is_mine,
            "pos": pos,
            "char_id": cid,
            "name": name,
            "head": head,
            "style": str(cmeta.get("style") or "?"),
            "role_type": role_types,
            "is_scorer": is_scorer,
            "rank": rank,
            "star_level": int(pl.get("star_level") or 0),
            "suit": _format_duty_suit(pl.get("duty_suit"), slot_idx),
            "stats_6d": stats_6d,
            "card_fingerprint": _make_card_fingerprint(cid, rank, stats_6d),
            "skills": {
                "action_count": sk_cls["action_count"],
                "gold_action_count": sk_cls["gold_action_count"],
                "passive_count": sk_cls["passive_count"],
                "summary_text": sk_cls["summary_text"],
                "action_names": [resolve_skill_name(s, skill_catalog, chars_map) for s in sk_cls["action_ids"]],
                "passive_names": [resolve_skill_name(s, skill_catalog, chars_map) for s in sk_cls["passive_ids"]],
            },
            "guild_war_bonus": gw_bonus,
            "mvp_score": int(mvp_score or 0),
            "is_mvp": is_mvp,
            "ult_triggers": ult_triggers,
            "ult_fails": ult_fail_reasons,
            "top_triggers": top_triggers[:8],
            "zero_triggers": zero_triggers[:8],
            "box": box,
        }
        players_by_idx[idx] = p_obj
        if is_mine:
            my_players.append(p_obj)
        else:
            opp_players.append(p_obj)

    def _sum_team(plist: list[dict[str, Any]]) -> dict[str, int]:
        keys = ("PTS", "FG", "FGA", "TPM", "TPA", "REB", "ORB", "AST", "STL", "BLK", "CGFS", "TOV", "TP", "TPCG", "BD", "BDCG")
        return {k: sum(p["box"][k] for p in plist) for k in keys}

    my_totals = _sum_team(my_players)
    opp_totals = _sum_team(opp_players)

    raw_hs = int(score_data.get("home_score") or 0)
    raw_as = int(score_data.get("away_score") or 0)
    if raw_hs == 0 and raw_as == 0:
        my_score, opp_score = my_totals["PTS"], opp_totals["PTS"]
    else:
        my_score = raw_hs if my_side == "home" else raw_as
        opp_score = raw_as if my_side == "home" else raw_hs

    my_team_name = str(meta.get(f"{my_side}_team_name") or "").strip() or "我方球队"
    opp_team_name = str(meta.get(f"{opp_side}_team_name") or "").strip() or "对手球队"
    my_team_rank = int(meta.get(f"{my_side}_team_rank") or sum(p["rank"] for p in my_players))
    opp_team_rank = int(meta.get(f"{opp_side}_team_rank") or sum(p["rank"] for p in opp_players))

    # 结构化智能诊断告警（严格区分红/琥珀级别）
    alerts: list[dict[str, str]] = []
    win = my_score > opp_score
    score_diff = my_score - opp_score
    if my_score < opp_score:
        alerts.append({
            "level": "danger",
            "code": "loss",
            "title": f"本场惜败 ({my_score}:{opp_score})",
            "detail": f"分差 {score_diff} 分，优先核查命中、篮板与单点失分缺口。",
        })
    reb_diff = my_totals["REB"] - opp_totals["REB"]
    if reb_diff <= -3:
        c_p = next((p for p in my_players if p["pos"] == "C"), None)
        jump_note = f"（我方 C {c_p['name']} 弹跳 {c_p['stats_6d']['102']}）" if c_p else ""
        alerts.append({
            "level": "danger" if reb_diff <= -5 else "warn",
            "code": "rebound_gap",
            "title": f"篮板劣势 ({my_totals['REB']}:{opp_totals['REB']})",
            "detail": f"前板 {my_totals['ORB']}:{opp_totals['ORB']}{jump_note}，丢掉二次进攻球权。",
        })
    if my_totals["TOV"] - opp_totals["TOV"] >= 2:
        alerts.append({
            "level": "warn",
            "code": "tov_gap",
            "title": f"团队失误偏多 ({my_totals['TOV']}:{opp_totals['TOV']})",
            "detail": "多送出对手转换球权，注意检查运控偏低或被高频抢断的对位。",
        })

    for idx_pos, p in enumerate(my_players):
        opp_p = opp_players[idx_pos] if idx_pos < len(opp_players) else None
        if p["pos"] == "C" and p["stats_6d"]["102"] < 1900:
            alerts.append({
                "level": "danger",
                "code": "low_c_jump",
                "title": f"内线弹跳偏低：{p['name']} ({p['stats_6d']['102']})",
                "detail": "中锋进场弹跳低于 1900 易被双塔/高跳中锋压板。",
            })
        if p["is_scorer"] and (p["skills"]["action_count"] <= 1 or p["skills"]["gold_action_count"] == 0):
            alerts.append({
                "level": "warn",
                "code": "low_skill_card",
                "title": f"疑似低技能卡：{p['pos']} {p['name']}",
                "detail": f"当前仅 {p['skills']['summary_text']}，技能得分上限偏低。",
            })
        if p["box"]["TOV"] >= 2:
            alerts.append({
                "level": "warn",
                "code": "player_tov",
                "title": f"单人失误过多：{p['pos']} {p['name']} ({p['box']['TOV']}失误)",
                "detail": "检查运控面板或更换对位站位。",
            })
        if p["is_scorer"] and p["box"]["PTS"] == 0 and p["box"]["FGA"] >= 2:
            alerts.append({
                "level": "danger",
                "code": "scorer_shutout",
                "title": f"得分手挂零：{p['pos']} {p['name']} (0分 · 0/{p['box']['FGA']})",
                "detail": f"对位敌方 {opp_p['name'] if opp_p else '防守者'} 被彻底锁死。",
            })
        if opp_p and opp_p["box"]["PTS"] >= 14 and opp_p["box"]["PTS"] - p["box"]["PTS"] >= 8:
            alerts.append({
                "level": "warn",
                "code": "matchup_blown",
                "title": f"{p['pos']} 对位被砍爆：敌方 {opp_p['name']} {opp_p['box']['PTS']}分",
                "detail": f"我方 {p['name']} 仅得 {p['box']['PTS']} 分，对位净负 {opp_p['box']['PTS'] - p['box']['PTS']} 分。",
            })
        if mode == "guild_war" and p["guild_war_bonus"] and p["guild_war_bonus"]["near_threshold"]:
            gw = p["guild_war_bonus"]
            alerts.append({
                "level": "warn",
                "code": "gw_shoot_threshold",
                "title": f"协会赛投射卡线：{p['name']} ({p['stats_6d']['101']})",
                "detail": f"距 {gw['next_target']} 整百档仅差 {gw['gap']} 点（+{gw['next_step_pct']}%）。",
            })

    timeline_points, rounds_out = _extract_timeline_and_rounds(
        inm, my_side, players_by_idx, skill_catalog, chars_map
    )
    tactical_axis, tactical_summary = _extract_tactical_axis(
        inm, my_side, players_by_idx, skill_catalog, chars_map
    )

    ts = _infer_replay_timestamp(source_path, data)
    date_str = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    battle_id = _build_battle_id(mode, data.get("match_id"), source_path, ts)

    alert_level = (
        "danger" if any(a["level"] == "danger" for a in alerts)
        else ("warn" if alerts else "ok")
    )

    resolved_my_eid = str(cls_info.get("my_eid") or my_eid or "").strip()

    summary = {
        "battle_id": battle_id,
        "mode": mode,
        "my_eid": resolved_my_eid,
        "timestamp": ts,
        "date_str": date_str,
        "win": win,
        "my_score": my_score,
        "opp_score": opp_score,
        "score_diff": score_diff,
        "my_team_name": my_team_name,
        "opp_team_name": opp_team_name,
        "my_team_rank": my_team_rank,
        "opp_team_rank": opp_team_rank,
        "rank_diff": my_team_rank - opp_team_rank,
        "my_pvp_score": my_pvp_score,
        "opp_pvp_score": opp_pvp_score,
        "pvp_score_diff": pvp_score_diff,
        "my_side": my_side,
        "series_id": cls_info["series_id"],
        "bo3_game": cls_info["bo3_game"],
        "alert_count": len(alerts),
        "alert_level": alert_level,
        "top_alert": alerts[0]["title"] if alerts else "",
        "my_chars": [
            {
                "char_id": p["char_id"],
                "name": p["name"],
                "pos": p["pos"],
                "head": p["head"],
                "rank": p["rank"],
                "pts": p["box"]["PTS"],
            }
            for p in my_players
        ],
        "opp_chars": [
            {
                "char_id": p["char_id"],
                "name": p["name"],
                "pos": p["pos"],
                "head": p["head"],
                "rank": p["rank"],
                "pts": p["box"]["PTS"],
            }
            for p in opp_players
        ],
        "reb_diff": reb_diff,
        "tov_diff": my_totals["TOV"] - opp_totals["TOV"],
        "source_name": os.path.basename(source_path) if source_path else "",
    }

    detail = {
        "schema_version": SCHEMA_VERSION,
        "battle_id": battle_id,
        "mode": mode,
        "my_eid": resolved_my_eid,
        "timestamp": ts,
        "date_str": date_str,
        "match_id": data.get("match_id"),
        "win": win,
        "my_score": my_score,
        "opp_score": opp_score,
        "score_diff": score_diff,
        "my_team_name": my_team_name,
        "opp_team_name": opp_team_name,
        "my_team_rank": my_team_rank,
        "opp_team_rank": opp_team_rank,
        "rank_diff": my_team_rank - opp_team_rank,
        "my_pvp_score": my_pvp_score,
        "opp_pvp_score": opp_pvp_score,
        "pvp_score_diff": pvp_score_diff,
        "match_reason": cls_info["match_reason"],
        "match_template_id": cls_info["match_template_id"],
        "my_side": my_side,
        "series_id": cls_info["series_id"],
        "bo3_game": cls_info["bo3_game"],
        "my_auras": _extract_auras(meta.get(f"{my_side}_team_all_property_effect_list")),
        "opp_auras": _extract_auras(meta.get(f"{opp_side}_team_all_property_effect_list")),
        "my_totals": my_totals,
        "opp_totals": opp_totals,
        "my_players": my_players,
        "opp_players": opp_players,
        "alerts": alerts,
        "timeline_points": timeline_points,
        "rounds": rounds_out,
        "tactical_axis": tactical_axis,
        "tactical_summary": tactical_summary,
        "source_name": os.path.basename(source_path) if source_path else "",
    }
    return summary, detail


# ---------------------------------------------------------------------------
# 圣山模拟战流式日志解析（支持完整播片与中途 ForceFinishMatch 跳过）
# ---------------------------------------------------------------------------

def _parse_log_line_ts(line: str, ref_year: int, ref_month: int) -> Optional[float]:
    m = _RE_LOG_TS.match(line)
    if not m:
        return None
    mm, dd, hh, mi, ss = (int(m.group(i)) for i in range(1, 6))
    yr = ref_year
    if ref_month == 1 and mm == 12:
        yr -= 1
    elif ref_month == 12 and mm == 1:
        yr += 1
    try:
        return datetime(yr, mm, dd, hh, mi, ss).timestamp()
    except ValueError:
        return None


def _finalize_point_challenge_run(
    run: dict[str, Any],
    chars_map: dict[int, dict[str, Any]],
    skill_catalog: dict[int, dict[str, Any]],
    verified_styles: dict[int, str],
) -> tuple[dict[str, Any], dict[str, Any]]:
    cid = int(run.get("chapter_id") or 0)
    level = int(run.get("level") or 0)
    total_point = int(run.get("total_point") or 0)
    new_rank = int(run.get("new_rank") or 0)
    new_mark = bool(run.get("new_mark"))
    start_ts = float(run.get("start_ts") or time.time())
    end_ts = float(run.get("end_ts") or start_ts)
    duration_sec = max(0, int(round(end_ts - start_ts)))

    boss_meta = HOLY_MOUNTAIN_BOSSES.get(cid) or {
        "chapter_id": cid,
        "char_id": 0,
        "name": f"圣山 Boss #{cid}",
        "short_name": f"Boss#{cid}",
        "break_style": "未知",
        "break_icon": "◆",
        "break_label": "待核验",
        "bonuses": ["胜场 +20%"],
        "tip": "未知期次 Boss，请以游戏内「对抗思路」为准。",
    }
    boss_cmeta = chars_map.get(int(boss_meta.get("char_id") or 0)) or {}
    boss_head = _char_head_url(boss_cmeta)

    level_label = {4: "地狱", 5: "无尽"}.get(level, f"Lv.{level}" if level else "模拟战")
    has_mid_jump = bool(run.get("mid_match_jump"))
    has_force_finish = bool(run.get("force_finish")) or bool(run.get("skipped"))
    raw_played_rounds = run.get("raw_played_rounds")
    total_rounds_val = run.get("total_rounds")
    # 仅在战斗中途实际跳回合丢日志时判为 skipped：
    # 1) 进入正式比赛（match_main_view）后中途触发了 _DoJumpTo 跳关键回合；
    # 2) 触发 ForceFinishMatch 且未播完全部回合（raw_played < total 或总回合未知）。
    # 若从头播到尾（无战斗中 _DoJumpTo）且全部回合已走完（如终场过场按跳过打出 38/37），
    # 战斗日志 100% 完整，仍按完整播片 full 归类。
    finished_all_rounds = (
        raw_played_rounds is not None
        and total_rounds_val is not None
        and total_rounds_val > 0
        and raw_played_rounds >= total_rounds_val
    )
    has_skip = has_mid_jump or (has_force_finish and not finished_all_rounds)
    has_finish = bool(run.get("finished"))
    if has_skip:
        playback_status = "skipped"
    elif has_finish:
        playback_status = "full"
    else:
        playback_status = "partial"

    events = run.get("events") or []
    break_events = [e for e in events if e.get("type") == "boss_break"]
    ult_events = [e for e in events if e.get("type") == "ult"]
    ult_steps = sorted({int(e["step_id"]) for e in events if e.get("step_id")})
    max_step = max(ult_steps) if ult_steps else 0

    first_break_sec = break_events[0]["offset_sec"] if break_events else None
    first_break_step = break_events[0].get("est_step") if break_events else None

    # 统计大招角色频次与是否匹配破盾色（严格只标已验真色标），并补齐角色头像供战术节奏轴渲染
    break_style = boss_meta["break_style"]
    ult_char_counts: Counter[str] = Counter()
    ult_char_meta: dict[str, dict[str, Any]] = {}
    style_action_counts: Counter[str] = Counter()
    for e in events:
        if e.get("type") == "ult":
            ecid = int(e.get("char_id") or 0)
            cmeta = chars_map.get(ecid) or {}
            chead = e.get("char_head") or _char_head_url(cmeta)
            if chead:
                e["char_head"] = chead
            if e.get("char_name"):
                cname = str(e["char_name"])
                ult_char_counts[cname] += 1
                if cname not in ult_char_meta:
                    ult_char_meta[cname] = {"char_id": ecid, "head": chead}
        st = e.get("style") or ""
        if st in ("速", "技", "力", "无属性"):
            style_action_counts[st] += 1

    # 圣山明文日志不含赛场比分（[MATCH_DEBUG]MatchFinish: A B 为当前播放回合/总回合数）；
    # 真实胜负由 match_point_challenge_win_pop_view / cutscene_match_game_over 唯一决定（完整与跳过局均适用）
    my_score = None
    opp_score = None
    win: Optional[bool] = bool(run.get("win_pop")) if has_finish else None
    played_rounds = run.get("played_rounds")
    total_rounds = run.get("total_rounds")

    dt = datetime.fromtimestamp(start_ts)
    date_str = dt.strftime("%Y-%m-%d %H:%M")
    battle_id = f"hm_{dt.strftime('%Y%m%d_%H%M%S')}_{cid}_L{level}_{total_point}"

    # 针对圣山的克制/破盾诊断提示（绝不对 skipped 局误判后半场未开大）
    alerts: list[dict[str, str]] = []
    if win is False:
        alerts.append({
            "level": "danger",
            "code": "hm_loss",
            "title": "本局未取胜，错失胜场 +20% 乘区",
            "detail": "检查篮板与防守底盘，保胜场是圣山高分硬乘区。",
        })
    if playback_status == "full" and len(break_events) == 0:
        alerts.append({
            "level": "danger",
            "code": "hm_zero_break",
            "title": "全场未触发破盾动画",
            "detail": f"当前 Boss 需 {boss_meta['break_label']} 破盾，请检查阵容克制色技能密度。",
        })
    elif playback_status == "full" and first_break_sec is not None and first_break_sec > 95:
        alerts.append({
            "level": "warn",
            "code": "hm_slow_break",
            "title": f"破盾偏慢（播片第 {first_break_sec}s）",
            "detail": "击碎全部结晶过晚会错过早期翻倍倍率窗口，可考虑换低能耗破盾核或补克制动作卡。",
        })

    alert_level = (
        "danger" if any(a["level"] == "danger" for a in alerts)
        else ("warn" if alerts else "ok")
    )

    summary = {
        "battle_id": battle_id,
        "mode": "holy_mountain",
        "timestamp": start_ts,
        "date_str": date_str,
        "chapter_id": cid,
        "boss_name": boss_meta["name"],
        "boss_short": boss_meta["short_name"],
        "boss_head": boss_head,
        "boss_break_style": break_style,
        "boss_break_icon": boss_meta["break_icon"],
        "level": level,
        "level_label": level_label,
        "total_point": total_point,
        "new_rank": new_rank,
        "new_mark": new_mark,
        "crystal_layers": run.get("crystal_layers"),
        "win": win,
        "my_score": my_score,
        "opp_score": opp_score,
        "played_rounds": played_rounds,
        "total_rounds": total_rounds,
        "playback_status": playback_status,
        "duration_sec": duration_sec,
        "break_count": len(break_events),
        "first_break_sec": first_break_sec,
        "first_break_step": first_break_step,
        "ult_count": len(ult_steps) or len(ult_events),
        "max_step": max_step,
        "alert_count": len(alerts),
        "alert_level": alert_level,
        "top_alert": alerts[0]["title"] if alerts else "",
        "my_eid": str(run.get("my_eid") or "").strip(),
        "source_name": run.get("source_name") or "",
    }

    detail = {
        "schema_version": SCHEMA_VERSION,
        **summary,
        "boss_info": {
            **boss_meta,
            "head": boss_head,
        },
        "alerts": alerts,
        "ult_char_counts": [
            {
                "name": k,
                "count": v,
                "char_id": (ult_char_meta.get(k) or {}).get("char_id") or 0,
                "head": (ult_char_meta.get(k) or {}).get("head") or "",
            }
            for k, v in ult_char_counts.most_common(10)
        ],
        "style_action_counts": dict(style_action_counts),
        "timeline": events[:160],
    }
    return summary, detail


def parse_point_challenge_from_log(
    log_path: str,
    chars_map: Optional[dict[int, dict[str, Any]]] = None,
    skill_catalog: Optional[dict[int, dict[str, Any]]] = None,
    verified_styles: Optional[dict[int, str]] = None,
    my_eid: str = "",
    collect_roles: Optional[dict[str, str]] = None,
) -> list[tuple[dict[str, Any], dict[str, Any]]]:
    """
    流式逐行扫描单份 Logs/*.txt，提取全部圣山模拟战记录（完整局与跳过局均保留）。
    严禁一次性 f.read() 全目录；单文件逐行迭代，内存占用 O(1)。
    """
    if not log_path or not os.path.isfile(log_path):
        return []
    chars_map = chars_map if chars_map is not None else load_characters_map()
    skill_catalog = skill_catalog if skill_catalog is not None else load_skill_catalog()
    verified_styles = (
        verified_styles
        if verified_styles is not None
        else load_verified_skill_styles(skill_catalog=skill_catalog)
    )

    try:
        st_mtime = os.path.getmtime(log_path)
    except OSError:
        st_mtime = time.time()
    ref_dt = datetime.fromtimestamp(st_mtime)
    ref_year, ref_month = ref_dt.year, ref_dt.month
    source_name = os.path.basename(log_path)

    results: list[tuple[dict[str, Any], dict[str, Any]]] = []
    cur: Optional[dict[str, Any]] = None
    in_result_block = False
    result_buf: list[str] = []
    last_ts = st_mtime
    explicit_eid = str(my_eid or "").strip()
    role_tracker = RoleIdentityTracker()

    def _flush_current() -> None:
        nonlocal cur
        if cur is not None and cur.get("chapter_id") and cur.get("total_point", 0) > 0:
            if not cur.get("my_eid"):
                cur["my_eid"] = explicit_eid or role_tracker.role_id
            results.append(_finalize_point_challenge_run(cur, chars_map, skill_catalog, verified_styles))
        cur = None

    try:
        with open(log_path, "r", encoding="utf-8", errors="ignore") as f:
            for lineno, line in enumerate(f, 1):
                if not explicit_eid or collect_roles is not None:
                    role_ev = role_tracker.feed_line(line)
                    if role_ev and collect_roles is not None:
                        ev_rid = str(role_ev.get("role_id") or "").strip()
                        ev_rname = str(role_ev.get("role_name") or "").strip()
                        if ev_rid and (ev_rname or ev_rid not in collect_roles):
                            collect_roles[ev_rid] = ev_rname
                ts_val = _parse_log_line_ts(line, ref_year, ref_month)
                if ts_val is not None:
                    last_ts = ts_val

                # 1. 多行读取 sc_point_challenge_match_result 块
                if in_result_block:
                    result_buf.append(line)
                    if "}" in line or len(result_buf) >= 14:
                        in_result_block = False
                        block_text = "".join(result_buf)
                        result_buf.clear()
                        fields: dict[str, Any] = {}
                        for m_i in _RE_PC_FIELD_INT.finditer(block_text):
                            fields[m_i.group(1)] = int(m_i.group(2))
                        for m_b in _RE_PC_FIELD_BOOL.finditer(block_text):
                            fields[m_b.group(1)] = m_b.group(2).lower() == "true"
                        if fields.get("chapter_id") and fields.get("total_point", 0) > 0:
                            _flush_current()
                            cur = {
                                "chapter_id": fields["chapter_id"],
                                "level": fields.get("level", 0),
                                "total_point": fields["total_point"],
                                "new_rank": fields.get("new_rank", 0),
                                "new_mark": fields.get("new_mark", False),
                                "start_ts": last_ts,
                                "end_ts": last_ts,
                                "crystal_layers": None,
                                "played_rounds": None,
                                "raw_played_rounds": None,
                                "total_rounds": None,
                                "win_pop": False,
                                "preloading": False,
                                "main_view_ts": None,
                                "main_view_line": None,
                                "mid_match_jump": False,
                                "force_finish": False,
                                "finished": False,
                                "skipped": False,
                                "source_name": source_name,
                                "my_eid": explicit_eid or role_tracker.role_id,
                                "events": [],
                                "_seen_ult_steps": set(),
                                "_last_break_ts": -1.0,
                                "_last_step": 0,
                                "_seen_first_sec_ids": set(),
                            }
                    continue

                if "sc_point_challenge_match_result" in line:
                    in_result_block = True
                    result_buf = [line]
                    continue

                if cur is None:
                    continue

                # 若已超过 10 分钟仍未收到新事件，说明切去别的玩法了，收口当前局
                if last_ts - cur["start_ts"] > 600:
                    _flush_current()
                    continue

                # 2. InitBossBuffFx: 1003 15 6
                if "InitBossBuffFx:" in line:
                    m_b = _RE_BOSS_BUFF.search(line)
                    if m_b:
                        cur["crystal_layers"] = int(m_b.group(3))
                        cur["scene_start_ts"] = last_ts
                        cur["events"].append({
                            "type": "boss_init",
                            "offset_sec": max(0, int(round(last_ts - cur["start_ts"]))),
                            "label": f"开局 Boss 结晶 {m_b.group(3)} 层",
                            "style": "",
                        })
                    continue

                # 2b. 区分开场入场/跳球预加载阶段与正式进场开打（match_main_view）
                # 跳球前批量刷出的 performance/skill_* 与 buff_* 为客户端预加载，非实战触发
                if "OpenUIView" in line:
                    if "match_show_boss_entrance_pop_view" in line or "match_game_play_jump_ball_view" in line:
                        cur["preloading"] = True
                    elif "match_main_view" in line:
                        cur["preloading"] = False
                        if cur.get("main_view_line") is None:
                            cur["main_view_line"] = lineno
                            cur["main_view_ts"] = last_ts

                # 2c. 战斗中途跳关键回合（_DoJumpTo）：
                # 开场跳过跳球/入场动画会在 OpenUIView match_main_view 前后 0s / ~15 行内触发一次，不丢战斗日志；
                # 正式开打之后（脱离入场窗口 >=1s 或 >30 行）再出现 _DoJumpTo 才是真中途快进跳回合。
                if "in method '_DoJumpTo'" in line and "match_skip_stage_manager" in line:
                    mv_line = cur.get("main_view_line")
                    mv_ts = cur.get("main_view_ts")
                    if mv_line is not None and (
                        (lineno - mv_line) > 30
                        or (mv_ts is not None and (last_ts - mv_ts) >= 1.0)
                    ):
                        cur["mid_match_jump"] = True
                    continue

                # 3. 圣山结晶清零破盾：优先捕获真正击碎瞬间的 UI_LEGEND_CHALLENGE_BREAK，
                # 兼容兜底 2~3 秒后的 OpenUIView match_boss_debuff_pop_view / cutscene_boss_reduce；
                # 10 秒防抖合并为单次破盾结果，并彻底排除关窗 CloseUIView / CutInAnimPlayFinish
                if (
                    "UI_LEGEND_CHALLENGE_BREAK" in line
                    or ("OpenUIView" in line and "match_boss_debuff_pop_view" in line)
                    or "cutscene_boss_reduce" in line
                ):
                    if last_ts - cur["_last_break_ts"] >= 10.0:
                        cur["_last_break_ts"] = last_ts
                        base_ts = cur.get("scene_start_ts") or cur["start_ts"]
                        cur["events"].append({
                            "type": "boss_break",
                            "offset_sec": max(0, int(round(last_ts - base_ts))),
                            "label": "💥 圣山结晶击破（破盾）",
                            "style": (HOLY_MOUNTAIN_BOSSES.get(cur["chapter_id"]) or {}).get("break_style", ""),
                        })
                    continue

                # 4. 大招 step_id
                if "触发的时候有大招,step_id=" in line:
                    m_u = _RE_ULT_STEP.search(line)
                    if m_u:
                        step_id = int(m_u.group(1))
                        cur["_last_step"] = max(cur["_last_step"], step_id)
                        if step_id not in cur["_seen_ult_steps"]:
                            cur["_seen_ult_steps"].add(step_id)
                            base_ts = cur.get("scene_start_ts") or cur["start_ts"]
                            # 尝试关联 3 秒内刚出现的大招角色事件
                            linked_char = ""
                            linked_style = ""
                            for prev_ev in reversed(cur["events"][-6:]):
                                if prev_ev.get("type") == "ult" and abs(prev_ev.get("_ts", 0) - last_ts) <= 3.5:
                                    linked_char = prev_ev.get("char_name") or ""
                                    linked_style = prev_ev.get("style") or ""
                                    prev_ev["step_id"] = step_id
                                    break
                            if not linked_char:
                                cur["events"].append({
                                    "type": "ult_step",
                                    "step_id": step_id,
                                    "offset_sec": max(0, int(round(last_ts - base_ts))),
                                    "label": f"绝技释放 · Step {step_id}",
                                    "style": linked_style,
                                })
                    continue

                # 5. performance/skill_XXXX 与 performance/buff_XXXX（屏蔽开球前批量预加载假触发）
                if "performance/" in line and "fileName" in line:
                    if cur.get("preloading"):
                        continue
                    m_p = _RE_PERF_EVENT.search(line)
                    if m_p:
                        kind, raw_num = m_p.group(1), m_p.group(2)
                        num = int(raw_num)
                        base_ts = cur.get("scene_start_ts") or cur["start_ts"]
                        offset_sec = max(0, int(round(last_ts - base_ts)))

                        # 角色绝技（4位 10XX 或 6位 10XX01）
                        if kind == "skill" and (
                            (1001 <= num <= 1099) or (100100 <= num <= 109999 and num % 100 in (1, 2))
                        ):
                            cid = num if num < 2000 else num // 100
                            cmeta = chars_map.get(cid)
                            if cmeta:
                                cname = str(cmeta.get("short_name") or cid)
                                ult_name = ((cmeta.get("ultimate_skill") or {}).get("name")) or "绝技"
                                st = VERIFIED_ULT_STYLES.get(cid, "")
                                # 过滤同角色 2 秒内重复 10XX + 10XX01
                                dup_recent = any(
                                    ev.get("type") == "ult"
                                    and ev.get("char_id") == cid
                                    and abs(ev.get("_ts", 0) - last_ts) <= 2.5
                                    for ev in cur["events"][-4:]
                                )
                                if not dup_recent:
                                    cur["events"].append({
                                        "type": "ult",
                                        "char_id": cid,
                                        "char_name": cname,
                                        "char_head": _char_head_url(cmeta),
                                        "skill_name": ult_name,
                                        "offset_sec": offset_sec,
                                        "label": f"{cname} 释放大招·{ult_name}",
                                        "style": st,
                                        "_ts": last_ts,
                                    })
                            continue

                        # 已验真色标动作卡/器材技能（如 210388 从容一箭、210386 无惧重围）；排除开局静态天赋噪音
                        if num in verified_styles or (6300000 <= num < 8000000 and num in skill_catalog):
                            st = verified_styles.get(num, "")
                            sname = resolve_skill_name(num, skill_catalog, chars_map)
                            if num not in verified_styles and any(nk in sname for nk in _TACTICAL_NOISE_KW):
                                continue
                            dedup_k = (num, offset_sec // 3)
                            if dedup_k not in cur["_seen_first_sec_ids"]:
                                cur["_seen_first_sec_ids"].add(dedup_k)
                                cur["events"].append({
                                    "type": "action_skill",
                                    "skill_id": num,
                                    "offset_sec": offset_sec,
                                    "label": f"触发技能·{sname}",
                                    "style": st,
                                })
                    continue

                # 6. 比赛播片结束进度 [MATCH_DEBUG]MatchFinish: A B（当前播放回合 / 总回合数，非比分）
                if "[MATCH_DEBUG]MatchFinish:" in line:
                    m_f = _RE_MATCH_FINISH.search(line)
                    if m_f:
                        played_r, total_r = int(m_f.group(1)), int(m_f.group(2))
                        prev_raw = cur.get("raw_played_rounds")
                        raw_best = max(prev_raw, played_r) if prev_raw is not None else played_r
                        cur["raw_played_rounds"] = raw_best
                        cur["played_rounds"] = min(raw_best, total_r) if total_r > 0 else raw_best
                        cur["total_rounds"] = total_r if total_r > 0 else None
                        cur["finished"] = True
                        cur["end_ts"] = last_ts
                    continue

                # 6b. 圣山真实胜负信号：仅胜局触发 match_point_challenge_win_pop_view / cutscene_match_game_over（跳过局同样触发）
                if "match_point_challenge_win_pop_view" in line or "cutscene_match_game_over" in line:
                    cur["win_pop"] = True
                    continue

                # 7. ForceFinishMatch（可能来自中途强退，也可能来自所有回合播完后跳过终场过场）
                if "ForceFinishMatch" in line and "match_skip_stage_manager" in line:
                    cur["force_finish"] = True
                    cur["end_ts"] = last_ts
                    continue

                # 8. 退出到结算/排行榜请求时收口
                if cur.get("finished") and ("cs_get_point_challenge_rank" in line or "exitedState ==> [GameApp]-[MATCH]" in line):
                    _flush_current()
                    continue
    except OSError:
        return results

    _flush_current()
    if collect_roles is not None and role_tracker.role_id:
        if role_tracker.role_name or role_tracker.role_id not in collect_roles:
            collect_roles[role_tracker.role_id] = role_tracker.role_name
    # 清理内部临时字段 _ts
    for _, detail in results:
        for ev in detail.get("timeline") or []:
            ev.pop("_ts", None)
    return results


# ---------------------------------------------------------------------------
# 增量缓存仓库（index.json + detail/<id>.json + user_notes.json）
# ---------------------------------------------------------------------------

def _load_user_notes(bdir: str, locked: bool = True) -> dict[str, str]:
    raw = _read_json(os.path.join(bdir, "user_notes.json"), default={}, locked=locked)
    if not isinstance(raw, dict):
        return {}
    return {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}


def save_battle_note(
    battle_id: str,
    note: str,
    data_dir: Optional[str] = None,
    repo_root: Any = _UNSET,
    profile_id: Optional[str] = None,
) -> dict[str, Any]:
    bid = str(battle_id or "").strip()
    if not bid or "/" in bid or "\\" in bid or ".." in bid:
        raise ValueError("invalid battle_id")
    cleaned = str(note or "").strip()
    if len(cleaned) > 40:
        cleaned = cleaned[:40]
    bdir = get_battles_dir(data_dir, repo_root=repo_root, profile_id=profile_id)
    os.makedirs(bdir, exist_ok=True)
    notes_path = os.path.join(bdir, "user_notes.json")
    with path_lock(notes_path):
        notes = _load_user_notes(bdir, locked=False)
        if cleaned:
            notes[bid] = cleaned
        else:
            notes.pop(bid, None)
        atomic_write_json(notes_path, notes)
    return {"ok": True, "battle_id": bid, "note": cleaned}


def _sync_single_battles_dir(
    bdir: str,
    replay_files: list[tuple[str, str]],
    log_entries: list[tuple[str, str]],
    *,
    repo_root: str,
    docs_detected: bool,
    logs_detected: bool,
    force: bool,
    extra_log_roles: Optional[dict[str, dict[str, Any]]] = None,
    preparsed_logs: Optional[dict[str, tuple[float, int, list[tuple[dict[str, Any], dict[str, Any]]]]]] = None,
) -> dict[str, Any]:
    """将指定子集的回放 JSON 与圣山日志增量写入单个 `battles/` 目录。"""
    detail_dir = os.path.join(bdir, "detail")
    os.makedirs(detail_dir, exist_ok=True)
    index_path = os.path.join(bdir, "index.json")

    with path_lock(index_path):
        prev_idx = {} if force else _read_json(index_path, default={}, locked=False)
        if not isinstance(prev_idx, dict) or prev_idx.get("schema_version") != SCHEMA_VERSION:
            prev_idx = {}

        prev_watermarks: dict[str, dict[str, Any]] = dict(prev_idx.get("source_watermarks") or {})
        battles_by_id: dict[str, dict[str, Any]] = {}
        for b in (prev_idx.get("battles") or []):
            if isinstance(b, dict) and b.get("battle_id"):
                item = dict(b)
                item.setdefault("my_eid", "")
                battles_by_id[str(item["battle_id"])] = item

        chars_map: Optional[dict[int, dict[str, Any]]] = None
        skill_catalog: Optional[dict[int, dict[str, Any]]] = None
        verified_styles: Optional[dict[int, str]] = None

        def _ensure_catalogs() -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]], dict[int, str]]:
            nonlocal chars_map, skill_catalog, verified_styles
            if chars_map is None:
                chars_map = load_characters_map(repo_root)
            if skill_catalog is None:
                skill_catalog = load_skill_catalog(repo_root)
            if verified_styles is None:
                verified_styles = load_verified_skill_styles(repo_root, skill_catalog)
            return chars_map, skill_catalog, verified_styles

        parsed_files = 0
        skipped_files = 0
        new_watermarks: dict[str, dict[str, Any]] = dict(prev_watermarks)

        # 1. 增量扫描 PVP & 协会赛明文 JSON
        for fp, my_eid in replay_files:
            try:
                st = os.stat(fp)
            except OSError:
                continue
            wm_key = f"replay::{os.path.abspath(fp)}"
            old_wm = prev_watermarks.get(wm_key)
            if (
                not force
                and isinstance(old_wm, dict)
                and old_wm.get("mtime") == st.st_mtime
                and old_wm.get("size") == st.st_size
                and all(
                    bid in battles_by_id and os.path.isfile(os.path.join(detail_dir, f"{bid}.json"))
                    for bid in (old_wm.get("battle_ids") or [])
                )
            ):
                skipped_files += 1
                continue

            try:
                with open(fp, "r", encoding="utf-8", errors="ignore") as f:
                    raw_data = json.load(f)
            except Exception:
                continue

            cm, sc, _ = _ensure_catalogs()
            parsed = parse_pvp_replay(raw_data, source_path=fp, my_eid=my_eid, chars_map=cm, skill_catalog=sc)
            if not parsed:
                new_watermarks[wm_key] = {"mtime": st.st_mtime, "size": st.st_size, "battle_ids": []}
                continue

            summary, detail = parsed
            bid = summary["battle_id"]
            battles_by_id[bid] = summary
            atomic_write_json(os.path.join(detail_dir, f"{bid}.json"), detail, indent=None)
            new_watermarks[wm_key] = {
                "mtime": st.st_mtime,
                "size": st.st_size,
                "my_eid": str(summary.get("my_eid") or ""),
                "battle_ids": [bid],
            }
            parsed_files += 1

        # 2. 增量流式扫描圣山模拟战日志
        for lp, log_eid in log_entries:
            try:
                st = os.stat(lp)
            except OSError:
                continue
            wm_key = f"log::{os.path.abspath(lp)}"
            old_wm = prev_watermarks.get(wm_key)
            if (
                not force
                and isinstance(old_wm, dict)
                and old_wm.get("mtime") == st.st_mtime
                and old_wm.get("size") == st.st_size
                and all(
                    bid in battles_by_id and os.path.isfile(os.path.join(detail_dir, f"{bid}.json"))
                    for bid in (old_wm.get("battle_ids") or [])
                )
            ):
                skipped_files += 1
                continue

            cm, sc, vs = _ensure_catalogs()
            runs = parse_point_challenge_from_log(
                lp,
                chars_map=cm,
                skill_catalog=sc,
                verified_styles=vs,
                my_eid=log_eid,
            )
            bids: list[str] = []
            for summary, detail in runs:
                bid = summary["battle_id"]
                battles_by_id[bid] = summary
                atomic_write_json(os.path.join(detail_dir, f"{bid}.json"), detail, indent=None)
                bids.append(bid)
            new_watermarks[wm_key] = {
                "mtime": st.st_mtime,
                "size": st.st_size,
                "my_eid": str(log_eid or ""),
                "battle_ids": bids,
            }
            parsed_files += 1

        # 2b. 多账号逐场分桶预解析圣山结果（单份日志内支持跨账号切号，零重复大文件 IO）
        if preparsed_logs:
            for abs_lp, (mt_val, sz_val, runs) in preparsed_logs.items():
                wm_key = f"log::{abs_lp}"
                old_wm = prev_watermarks.get(wm_key)
                old_bids = set(old_wm.get("battle_ids") or []) if isinstance(old_wm, dict) else set()
                bids: list[str] = []
                for summary, detail in runs:
                    bid = summary["battle_id"]
                    battles_by_id[bid] = summary
                    atomic_write_json(os.path.join(detail_dir, f"{bid}.json"), detail, indent=None)
                    bids.append(bid)
                removed_bids = old_bids - set(bids)
                for stale_bid in removed_bids:
                    battles_by_id.pop(stale_bid, None)
                    stale_fp = os.path.join(detail_dir, f"{stale_bid}.json")
                    if os.path.isfile(stale_fp):
                        try:
                            os.remove(stale_fp)
                        except OSError:
                            pass
                if bids:
                    new_watermarks[wm_key] = {
                        "mtime": mt_val,
                        "size": sz_val,
                        "battle_ids": bids,
                    }
                    parsed_files += 1
                elif wm_key in new_watermarks:
                    new_watermarks.pop(wm_key, None)
                    parsed_files += 1

        # 仅当有解析变动或首次建库时重刷 index.json
        battles_sorted = sorted(
            battles_by_id.values(),
            key=lambda b: float(b.get("timestamp") or 0.0),
            reverse=True,
        )
        idx_payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "updated_at": time.time(),
            "docs_detected": bool(docs_detected),
            "logs_detected": bool(logs_detected),
            "source_watermarks": new_watermarks,
            "battles": battles_sorted,
        }
        if extra_log_roles is not None:
            idx_payload["log_role_cache"] = extra_log_roles
        elif isinstance(prev_idx.get("log_role_cache"), dict):
            idx_payload["log_role_cache"] = prev_idx["log_role_cache"]

        role_cache_changed = (
            extra_log_roles is not None
            and extra_log_roles != (prev_idx.get("log_role_cache") or {})
        )
        if parsed_files > 0 or not os.path.isfile(index_path) or force or role_cache_changed:
            atomic_write_json(index_path, idx_payload)

    return {
        "ok": True,
        "total": len(battles_sorted),
        "parsed_files": parsed_files,
        "skipped_files": skipped_files,
        "docs_detected": bool(docs_detected),
        "logs_detected": bool(logs_detected),
    }


def sync_battles(
    docs_root: Any = _UNSET,
    log_dir: Any = _UNSET,
    data_dir: Optional[str] = None,
    repo_root: str = REPO_ROOT,
    force: bool = False,
    profile_id: Optional[str] = None,
) -> dict[str, Any]:
    """
    增量扫描 PVP / 协会赛明文 JSON 与最新 Logs/*.txt 圣山记录：
    - 显式传入 `data_dir` 时保持单目录兼容行为（仍持久化 `my_eid`）；
    - 未传 `data_dir` 时按 `my_eid` 分桶写入主账号 `data/battles/` 与副账号 `data/profiles/<eid>/battles/`，绝不混写。
    """
    r_docs, r_logs = discover_game_paths(docs_root=docs_root, log_dir=log_dir)
    replay_files = discover_plaintext_replays(r_docs)
    replay_files.sort(key=lambda pair: (str(pair[1] or ""), str(pair[0] or "")))

    log_files: list[str] = []
    if r_logs and os.path.isdir(r_logs):
        cand = glob.glob(os.path.join(r_logs, "*.txt"))
        cand.sort(key=lambda p: os.path.getmtime(p) if os.path.exists(p) else 0.0, reverse=True)
        log_files = cand[:MAX_LOGS_TO_SCAN]

    # 显式单目录模式（兼容旧测试与单目录工具调用）
    if data_dir:
        return _sync_single_battles_dir(
            data_dir,
            replay_files,
            [(lp, "") for lp in log_files],
            repo_root=repo_root,
            docs_detected=bool(r_docs),
            logs_detected=bool(r_logs),
            force=force,
        )

    eff_base = _resolve_profile_base_dir(repo_root)
    primary_bdir = profile_store.get_battles_dir(
        profile_id=profile_store.DEFAULT_PROFILE_ID,
        base_dir=eff_base,
    )
    prev_primary_idx = {} if force else _read_json(os.path.join(primary_bdir, "index.json"), default={})
    if not isinstance(prev_primary_idx, dict) or prev_primary_idx.get("schema_version") != SCHEMA_VERSION:
        prev_primary_idx = {}
    prev_log_roles: dict[str, dict[str, Any]] = (
        dict(prev_primary_idx.get("log_role_cache") or {})
        if isinstance(prev_primary_idx, dict)
        else {}
    )
    new_log_roles: dict[str, dict[str, Any]] = {}

    replays_by_pid: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for fp, my_eid in replay_files:
        clean_eid = str(my_eid or "").strip()
        if clean_eid:
            profile_store.record_seen_profile(
                clean_eid,
                source="battle_ob",
                base_dir=eff_base,
                auto_switch=False,
            )
        tpid = profile_store.resolve_profile_id_for_role(clean_eid, base_dir=eff_base)
        replays_by_pid[tpid].append((fp, clean_eid))

    # 惰性缓存各账号 index.json 以校验多账号圣山日志 watermark（无变动时 O(1) 跳过重读大日志）
    idx_cache_by_pid: dict[str, dict[str, Any]] = {
        profile_store.DEFAULT_PROFILE_ID: prev_primary_idx,
    }

    def _get_bucket_prev_idx(pid: str) -> dict[str, Any]:
        if pid not in idx_cache_by_pid:
            bdir_p = profile_store.get_battles_dir(profile_id=pid, base_dir=eff_base)
            raw_p = {} if force else _read_json(os.path.join(bdir_p, "index.json"), default={})
            if not isinstance(raw_p, dict) or raw_p.get("schema_version") != SCHEMA_VERSION:
                raw_p = {}
            idx_cache_by_pid[pid] = raw_p
        return idx_cache_by_pid[pid]

    def _bucket_log_wm_valid(pid: str, abs_lp: str, mt: float, sz: int) -> bool:
        pidx = _get_bucket_prev_idx(pid)
        wms = pidx.get("source_watermarks") if isinstance(pidx, dict) else None
        if not isinstance(wms, dict):
            return False
        wm = wms.get(f"log::{abs_lp}")
        if not isinstance(wm, dict) or wm.get("mtime") != mt or wm.get("size") != sz:
            return False
        bdir_p = profile_store.get_battles_dir(profile_id=pid, base_dir=eff_base)
        detail_p = os.path.join(bdir_p, "detail")
        known_ids = {
            str(b.get("battle_id"))
            for b in (pidx.get("battles") or [])
            if isinstance(b, dict) and b.get("battle_id")
        }
        return all(
            bid in known_ids and os.path.isfile(os.path.join(detail_p, f"{bid}.json"))
            for bid in (wm.get("battle_ids") or [])
        )

    shared_catalogs: list[Any] = [None, None, None]

    def _ensure_shared_catalogs() -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]], dict[int, str]]:
        if shared_catalogs[0] is None:
            shared_catalogs[0] = load_characters_map(repo_root)
            shared_catalogs[1] = load_skill_catalog(repo_root)
            shared_catalogs[2] = load_verified_skill_styles(repo_root, shared_catalogs[1])
        return shared_catalogs[0], shared_catalogs[1], shared_catalogs[2]

    preparsed_logs_by_pid: dict[str, dict[str, tuple[float, int, list[tuple[dict[str, Any], dict[str, Any]]]]]] = defaultdict(dict)
    touched_log_pids: set[str] = set()

    for lp in log_files:
        abs_lp = os.path.abspath(lp)
        try:
            st = os.stat(lp)
        except OSError:
            continue
        cached_role = prev_log_roles.get(abs_lp)
        if (
            not force
            and isinstance(cached_role, dict)
            and cached_role.get("mtime") == st.st_mtime
            and cached_role.get("size") == st.st_size
            and isinstance(cached_role.get("roles"), dict)
            and isinstance(cached_role.get("pids"), list)
        ):
            cached_pids = [str(p) for p in cached_role.get("pids") or [] if str(p)]
            if all(_bucket_log_wm_valid(cpid, abs_lp, st.st_mtime, st.st_size) for cpid in cached_pids):
                new_log_roles[abs_lp] = dict(cached_role)
                touched_log_pids.update(cached_pids)
                continue

        # 逐行流式解析单份圣山日志（内嵌 RoleIdentityTracker），按每场真实 my_eid 分桶
        cm, sc, vs = _ensure_shared_catalogs()
        seen_roles: dict[str, str] = {}
        runs = parse_point_challenge_from_log(
            lp,
            chars_map=cm,
            skill_catalog=sc,
            verified_styles=vs,
            my_eid="",
            collect_roles=seen_roles,
        )
        for rid, rname in seen_roles.items():
            clean_rid = str(rid or "").strip()
            if clean_rid:
                profile_store.record_seen_profile(
                    clean_rid,
                    str(rname or "").strip(),
                    source="battle_log",
                    base_dir=eff_base,
                    auto_switch=False,
                )

        runs_by_pid: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = defaultdict(list)
        for summary, detail in runs:
            run_eid = str(summary.get("my_eid") or "").strip()
            tpid = profile_store.resolve_profile_id_for_role(run_eid, base_dir=eff_base)
            runs_by_pid[tpid].append((summary, detail))

        prev_pids = (
            [str(p) for p in (cached_role.get("pids") or []) if str(p)]
            if isinstance(cached_role, dict)
            else []
        )
        cur_pids = sorted(runs_by_pid.keys())
        for pid_t in set(cur_pids) | set(prev_pids):
            preparsed_logs_by_pid[pid_t][abs_lp] = (st.st_mtime, st.st_size, runs_by_pid.get(pid_t, []))
            touched_log_pids.add(pid_t)

        new_log_roles[abs_lp] = {
            "mtime": st.st_mtime,
            "size": st.st_size,
            "roles": seen_roles,
            "pids": cur_pids,
        }

    raw_active = profile_id if profile_id is not None else profile_store.get_active_profile_id(base_dir=eff_base)
    active_pid = (
        profile_store.DEFAULT_PROFILE_ID
        if profile_store.is_primary_profile(raw_active, base_dir=eff_base)
        else (profile_store.normalize_role_id(raw_active) or profile_store.DEFAULT_PROFILE_ID)
    )

    target_pids = sorted(
        set(replays_by_pid.keys())
        | set(preparsed_logs_by_pid.keys())
        | touched_log_pids
        | {profile_store.DEFAULT_PROFILE_ID, active_pid}
    )
    results_by_pid: dict[str, dict[str, Any]] = {}
    for pid in target_pids:
        target_bdir = profile_store.get_battles_dir(profile_id=pid, base_dir=eff_base)
        results_by_pid[pid] = _sync_single_battles_dir(
            target_bdir,
            replays_by_pid.get(pid, []),
            [],
            repo_root=repo_root,
            docs_detected=bool(r_docs),
            logs_detected=bool(r_logs),
            force=force,
            extra_log_roles=new_log_roles if pid == profile_store.DEFAULT_PROFILE_ID else None,
            preparsed_logs=preparsed_logs_by_pid.get(pid) or None,
        )

    active_res = dict(results_by_pid[active_pid])
    active_res["profiles_synced"] = len(results_by_pid)
    return active_res


# ---------------------------------------------------------------------------
# 对外查询 API（供 dashboard_server.py 消费）
# ---------------------------------------------------------------------------

def _group_bo3_series(battles: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for b in battles:
        if b.get("mode") in ("group_pvp", "guild_war") and b.get("series_id"):
            groups[str(b["series_id"])].append(b)
    out: dict[str, dict[str, Any]] = {}
    for sid, items in groups.items():
        items.sort(key=lambda x: (int(x.get("bo3_game") or 0), float(x.get("timestamp") or 0)))
        wins = sum(1 for x in items if x.get("win"))
        losses = sum(1 for x in items if not x.get("win"))
        out[sid] = {
            "series_id": sid,
            "mode": items[0].get("mode") or "group_pvp",
            "my_wins": wins,
            "opp_wins": losses,
            "series_win": wins > losses,
            "games": [
                {
                    "battle_id": x["battle_id"],
                    "bo3_game": x.get("bo3_game") or (i + 1),
                    "win": bool(x.get("win")),
                    "my_score": x.get("my_score", 0),
                    "opp_score": x.get("opp_score", 0),
                }
                for i, x in enumerate(items)
            ],
        }
    return out


_group_guild_war_series = _group_bo3_series


def load_battles_overview(
    data_dir: Optional[str] = None,
    repo_root: str = REPO_ROOT,
    auto_sync: bool = False,
    docs_root: Any = _UNSET,
    log_dir: Any = _UNSET,
    profile_id: Optional[str] = None,
) -> dict[str, Any]:
    bdir = get_battles_dir(data_dir, repo_root=repo_root, profile_id=profile_id)
    index_path = os.path.join(bdir, "index.json")
    idx = _read_json(index_path, default={})
    if auto_sync or not os.path.isfile(index_path) or not isinstance(idx, dict) or idx.get("schema_version") != SCHEMA_VERSION:
        sync_battles(
            docs_root=docs_root,
            log_dir=log_dir,
            data_dir=data_dir,
            repo_root=repo_root,
            profile_id=profile_id,
        )
        idx = _read_json(index_path, default={})
    if not isinstance(idx, dict):
        idx = {}
    notes = _load_user_notes(bdir)
    raw_battles = idx.get("battles") or []

    battles: list[dict[str, Any]] = []
    char_counter: Counter[int] = Counter()
    char_meta: dict[int, dict[str, Any]] = {}
    mode_counts = {"all": 0, "arena": 0, "group_pvp": 0, "guild_war": 0, "holy_mountain": 0}

    for b in raw_battles:
        if not isinstance(b, dict) or not b.get("battle_id"):
            continue
        item = dict(b)
        item.setdefault("my_eid", "")
        item["note"] = notes.get(item["battle_id"], "")
        battles.append(item)
        m = str(item.get("mode") or "")
        mode_counts["all"] += 1
        if m in mode_counts:
            mode_counts[m] += 1
        if m in PVP_MODES:
            for ch in item.get("my_chars") or []:
                cid = int(ch.get("char_id") or 0)
                if cid:
                    char_counter[cid] += 1
                    if cid not in char_meta:
                        char_meta[cid] = {
                            "char_id": cid,
                            "name": ch.get("name") or str(cid),
                            "head": ch.get("head") or "",
                        }

    # 宏观客观 KPI 统计（纯事实指标）
    def _calc_pvp_kpi(subset: list[dict[str, Any]]) -> dict[str, Any]:
        if not subset:
            return {"count": 0, "sample": 0, "wins": 0, "win_rate": 0.0, "avg_diff": 0.0, "avg_reb_diff": 0.0}
        recent = subset[:20]
        wins = sum(1 for x in recent if x.get("win"))
        avg_diff = sum(int(x.get("score_diff") or 0) for x in recent) / len(recent)
        avg_reb_diff = sum(int(x.get("reb_diff") or 0) for x in recent) / len(recent)
        return {
            "count": len(subset),
            "sample": len(recent),
            "wins": wins,
            "win_rate": round(wins / len(recent) * 100.0, 1),
            "avg_diff": round(avg_diff, 1),
            "avg_reb_diff": round(avg_reb_diff, 1),
        }

    arena_list = [b for b in battles if b.get("mode") == "arena"]
    gp_list = [b for b in battles if b.get("mode") == "group_pvp"]
    gw_list = [b for b in battles if b.get("mode") == "guild_war"]
    all_pvp_list = [b for b in battles if b.get("mode") in PVP_MODES]
    hm_list = [b for b in battles if b.get("mode") == "holy_mountain"]

    # 圣山按 Boss + 难度分组趋势
    hm_boss_groups: dict[str, dict[str, Any]] = {}
    for b in hm_list:
        cid = int(b.get("chapter_id") or 0)
        lv = int(b.get("level") or 0)
        gkey = f"{cid}_{lv}"
        grp = hm_boss_groups.setdefault(gkey, {
            "key": gkey,
            "chapter_id": cid,
            "boss_name": b.get("boss_name") or f"Boss#{cid}",
            "boss_short": b.get("boss_short") or f"Boss#{cid}",
            "boss_head": b.get("boss_head") or "",
            "level": lv,
            "level_label": b.get("level_label") or "",
            "best_point": 0,
            "best_rank": 0,
            "count": 0,
            "points": [],
        })
        pt = int(b.get("total_point") or 0)
        rk = int(b.get("new_rank") or 0)
        grp["count"] += 1
        if pt > grp["best_point"]:
            grp["best_point"] = pt
        if rk > 0 and (grp["best_rank"] == 0 or rk < grp["best_rank"]):
            grp["best_rank"] = rk
        grp["points"].append({
            "battle_id": b["battle_id"],
            "timestamp": b.get("timestamp", 0),
            "date_str": b.get("date_str", ""),
            "total_point": pt,
            "new_rank": rk,
            "playback_status": b.get("playback_status", "partial"),
            "break_count": b.get("break_count", 0),
            "first_break_sec": b.get("first_break_sec"),
            "first_break_step": b.get("first_break_step"),
            "ult_count": b.get("ult_count", 0),
            "win": b.get("win"),
            "note": b.get("note", ""),
        })

    for grp in hm_boss_groups.values():
        grp["points"].sort(key=lambda p: float(p.get("timestamp") or 0.0))

    bo3_series = _group_bo3_series(gp_list + gw_list)

    char_options = [
        {**char_meta[cid], "count": cnt}
        for cid, cnt in char_counter.most_common()
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "updated_at": idx.get("updated_at") or 0,
        "docs_detected": bool(idx.get("docs_detected")),
        "logs_detected": bool(idx.get("logs_detected")),
        "counts": mode_counts,
        "kpi": {
            "all": _calc_pvp_kpi(all_pvp_list),
            "arena": _calc_pvp_kpi(arena_list),
            "group_pvp": _calc_pvp_kpi(gp_list),
            "guild_war": _calc_pvp_kpi(gw_list),
            "holy_mountain": {
                "count": len(hm_list),
                "best_point": max((int(b.get("total_point") or 0) for b in hm_list), default=0),
                "best_rank": min((int(b["new_rank"]) for b in hm_list if int(b.get("new_rank") or 0) > 0), default=0),
                "full_count": sum(1 for b in hm_list if b.get("playback_status") == "full"),
            },
        },
        "bo3_series": bo3_series,
        "guild_war_series": bo3_series,
        "holy_mountain_groups": list(hm_boss_groups.values()),
        "characters": char_options,
        "battles": battles,
    }


def load_battle_detail(
    battle_id: str,
    data_dir: Optional[str] = None,
    repo_root: str = REPO_ROOT,
    profile_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    bid = str(battle_id or "").strip()
    if not bid or "/" in bid or "\\" in bid or ".." in bid:
        return None
    bdir = get_battles_dir(data_dir, repo_root=repo_root, profile_id=profile_id)
    dpath = os.path.join(bdir, "detail", f"{bid}.json")
    detail = _read_json(dpath, default=None)
    if not isinstance(detail, dict):
        return None

    notes = _load_user_notes(bdir)
    detail = dict(detail)
    detail["note"] = notes.get(bid, "")

    # 附加同系列赛 / 同 Boss 对比上下文
    idx = _read_json(os.path.join(bdir, "index.json"), default={})
    all_b = idx.get("battles") or [] if isinstance(idx, dict) else []

    if detail.get("mode") in ("group_pvp", "guild_war") and detail.get("series_id"):
        series_map = _group_bo3_series([b for b in all_b if isinstance(b, dict)])
        detail["series_info"] = series_map.get(str(detail["series_id"]))

    if detail.get("mode") == "holy_mountain":
        cid = int(detail.get("chapter_id") or 0)
        lv = int(detail.get("level") or 0)
        peers = [
            {
                "battle_id": b["battle_id"],
                "timestamp": b.get("timestamp", 0),
                "date_str": b.get("date_str", ""),
                "total_point": b.get("total_point", 0),
                "new_rank": b.get("new_rank", 0),
                "new_mark": bool(b.get("new_mark")),
                "playback_status": b.get("playback_status", "partial"),
                "duration_sec": b.get("duration_sec", 0),
                "break_count": b.get("break_count", 0),
                "first_break_sec": b.get("first_break_sec"),
                "first_break_step": b.get("first_break_step"),
                "ult_count": b.get("ult_count", 0),
                "win": b.get("win"),
                "my_score": b.get("my_score"),
                "opp_score": b.get("opp_score"),
                "note": notes.get(b["battle_id"], ""),
            }
            for b in all_b
            if isinstance(b, dict)
            and b.get("mode") == "holy_mountain"
            and int(b.get("chapter_id") or 0) == cid
            and int(b.get("level") or 0) == lv
        ]
        peers.sort(key=lambda x: float(x.get("timestamp") or 0.0))
        detail["same_boss_history"] = peers

    return detail


def build_character_combat_stats(
    char_id: int,
    data_dir: Optional[str] = None,
    repo_root: str = REPO_ROOT,
    profile_id: Optional[str] = None,
) -> dict[str, Any]:
    """
    角色实战验收：仅聚合 my_side 出场的 PVP & 协会赛战报，
    按成卡指纹 (char_id, rank, 6维) 分桶对比场均数据、胜率与面板差异。
    """
    cid = int(char_id)
    bdir = get_battles_dir(data_dir, repo_root=repo_root, profile_id=profile_id)
    detail_dir = os.path.join(bdir, "detail")
    idx = _read_json(os.path.join(bdir, "index.json"), default={})
    raw_battles = idx.get("battles") or [] if isinstance(idx, dict) else []
    chars_map = load_characters_map(repo_root)
    cmeta = chars_map.get(cid) or {}

    buckets: dict[str, dict[str, Any]] = {}
    total_games = 0
    total_wins = 0
    agg_box = Counter()
    agg_ult = 0
    recent_matches: list[dict[str, Any]] = []

    for b in raw_battles:
        if not isinstance(b, dict) or b.get("mode") not in PVP_MODES:
            continue
        if not any(int(ch.get("char_id") or 0) == cid for ch in (b.get("my_chars") or [])):
            continue
        bid = str(b.get("battle_id") or "")
        detail = _read_json(os.path.join(detail_dir, f"{bid}.json"), default=None)
        if not isinstance(detail, dict):
            continue
        player = next(
            (p for p in (detail.get("my_players") or []) if int(p.get("char_id") or 0) == cid),
            None,
        )
        if not player:
            continue

        win = bool(detail.get("win"))
        box = player.get("box") or {}
        ult_cnt = int(player.get("ult_triggers") or 0)
        total_games += 1
        if win:
            total_wins += 1
        for k in ("PTS", "FG", "FGA", "TPM", "TPA", "REB", "ORB", "AST", "STL", "BLK", "TOV"):
            agg_box[k] += int(box.get(k) or 0)
        agg_ult += ult_cnt

        fp = str(player.get("card_fingerprint") or _make_card_fingerprint(cid, int(player.get("rank") or 0), player.get("stats_6d") or {}))
        bk = buckets.get(fp)
        if bk is None:
            bk = {
                "fingerprint": fp,
                "rank": int(player.get("rank") or 0),
                "star_level": int(player.get("star_level") or 0),
                "suit": player.get("suit") or "-",
                "pos_counts": Counter(),
                "stats_6d": dict(player.get("stats_6d") or {}),
                "skills": dict(player.get("skills") or {}),
                "games": 0,
                "wins": 0,
                "box_sum": Counter(),
                "ult_sum": 0,
                "last_ts": 0.0,
                "battles": [],
            }
            buckets[fp] = bk

        bk["games"] += 1
        if win:
            bk["wins"] += 1
        bk["pos_counts"][player.get("pos") or "?"] += 1
        for k in ("PTS", "FG", "FGA", "TPM", "TPA", "REB", "ORB", "AST", "STL", "BLK", "TOV"):
            bk["box_sum"][k] += int(box.get(k) or 0)
        bk["ult_sum"] += ult_cnt
        ts = float(detail.get("timestamp") or 0.0)
        if ts > bk["last_ts"]:
            bk["last_ts"] = ts
        match_brief = {
            "battle_id": bid,
            "mode": detail.get("mode"),
            "date_str": detail.get("date_str", ""),
            "opp_team_name": detail.get("opp_team_name", ""),
            "win": win,
            "my_score": detail.get("my_score", 0),
            "opp_score": detail.get("opp_score", 0),
            "pos": player.get("pos", ""),
            "pts": int(box.get("PTS") or 0),
            "fg": int(box.get("FG") or 0),
            "fga": int(box.get("FGA") or 0),
            "reb": int(box.get("REB") or 0),
            "ast": int(box.get("AST") or 0),
            "stl_blk": int(box.get("STL") or 0) + int(box.get("BLK") or 0),
            "tov": int(box.get("TOV") or 0),
            "ult": ult_cnt,
            "fingerprint": fp,
        }
        bk["battles"].append(match_brief)
        recent_matches.append(match_brief)

    def _avg_metrics(games: int, wins: int, bsum: Counter[str], usum: int) -> dict[str, Any]:
        g = max(1, games)
        fg_pct = round(bsum["FG"] / bsum["FGA"] * 100.0, 1) if bsum["FGA"] > 0 else 0.0
        tp_pct = round(bsum["TPM"] / bsum["TPA"] * 100.0, 1) if bsum["TPA"] > 0 else 0.0
        return {
            "games": games,
            "wins": wins,
            "win_rate": round(wins / g * 100.0, 1) if games > 0 else 0.0,
            "pts": round(bsum["PTS"] / g, 1),
            "fg_pct": fg_pct,
            "tp_pct": tp_pct,
            "reb": round(bsum["REB"] / g, 1),
            "orb": round(bsum["ORB"] / g, 1),
            "ast": round(bsum["AST"] / g, 1),
            "stl_blk": round((bsum["STL"] + bsum["BLK"]) / g, 1),
            "tov": round(bsum["TOV"] / g, 1),
            "ult": round(usum / g, 2),
        }

    # 按最近出场时间降序、场次降序排列版本
    sorted_buckets = sorted(buckets.values(), key=lambda x: (x["last_ts"], x["games"]), reverse=True)
    # 基准版本：出战场次最多的历史成卡（或最早的一张）用于标出面板 diff
    baseline = max(sorted_buckets, key=lambda x: (x["games"], -x["last_ts"])) if len(sorted_buckets) >= 2 else None

    versions: list[dict[str, Any]] = []
    for bk in sorted_buckets:
        stat_deltas: dict[str, int] = {}
        gold_delta = 0
        if baseline is not None and bk["fingerprint"] != baseline["fingerprint"]:
            for k in ("101", "102", "103", "104", "105", "106"):
                diff = int(bk["stats_6d"].get(k) or 0) - int(baseline["stats_6d"].get(k) or 0)
                if diff != 0:
                    stat_deltas[k] = diff
            gold_delta = int((bk["skills"] or {}).get("gold_action_count") or 0) - int(
                (baseline["skills"] or {}).get("gold_action_count") or 0
            )
        versions.append({
            "fingerprint": bk["fingerprint"],
            "is_baseline": bool(baseline and bk["fingerprint"] == baseline["fingerprint"]),
            "rank": bk["rank"],
            "star_level": bk["star_level"],
            "suit": bk["suit"],
            "main_pos": bk["pos_counts"].most_common(1)[0][0] if bk["pos_counts"] else "-",
            "stats_6d": bk["stats_6d"],
            "stat_deltas": stat_deltas,
            "gold_delta": gold_delta,
            "skills": bk["skills"],
            "last_date": datetime.fromtimestamp(bk["last_ts"]).strftime("%Y-%m-%d") if bk["last_ts"] else "",
            "metrics": _avg_metrics(bk["games"], bk["wins"], bk["box_sum"], bk["ult_sum"]),
            "battles": bk["battles"][:20],
        })

    return {
        "char_id": cid,
        "name": str(cmeta.get("short_name") or cid),
        "show_name": str(cmeta.get("show_name") or cmeta.get("short_name") or cid),
        "head": _char_head_url(cmeta),
        "style": str(cmeta.get("style") or "?"),
        "best_pos": str(cmeta.get("best_pos") or ""),
        "role_type": list(cmeta.get("role_type") or []),
        "overall": _avg_metrics(total_games, total_wins, agg_box, agg_ult),
        "version_count": len(versions),
        "versions": versions,
        "recent_battles": recent_matches[:25],
    }
