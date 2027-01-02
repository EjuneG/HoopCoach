#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
sync_skill_catalog.py — 从公开配表数据源同步并构建 data/skill_catalog.json

功能说明：
1. 拉取 `https://hoopgirls.live/data/skills.json`（或读取本地 `--input` JSON 文件）；
2. 结合 `data/hoopgirls/characters.json` 关联角色专属被动（2001001 等）；
3. 解析品质（彩/金/蓝/白）、游戏原生 quality(1~4)、评分 rank、消耗 pt_cost、
   上下位覆盖链（replaces_skill_ids / replaced_by_skill_ids / net_score_delta_on_upgrade）、
   硬性职责/位置限定（role_tag / required_positions）与柔性契合偏好（preferred_roles / bonus_positions / preferred_style / preferred_attrs）；
4. 原子写入 `data/skill_catalog.json`（默认过滤掉内部测试/关卡干预/附属子 Buff，保持热更包轻巧）。
"""

from __future__ import annotations

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import re
from typing import Any
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_URL = "https://hoopgirls.live/data/skills.json"
DEFAULT_CHARS_PATH = os.path.join(REPO_ROOT, "data", "hoopgirls", "characters.json")
DEFAULT_OUT_PATH = os.path.join(REPO_ROOT, "data", "skill_catalog.json")

POS_CN_TO_CODE = {
    "控卫": "PG",
    "分卫": "SG",
    "小前": "SF",
    "大前": "PF",
    "中锋": "C",
}

ATTR_NAMES = ("投射", "弹跳", "防守", "体能", "运控", "意识")

# 实机截图已直接核验的官方卡面胶囊/蓝动作卡覆盖表（Layer 2 真值，优先级高于正则推断；严禁盲猜未实机见过的技能）
# 可按需持续增量沉淀，确保实机确认过的条目绝不被正则改动回退。
VERIFIED_SKILL_OVERRIDES: dict[int, dict[str, Any]] = {
    210360: {"preferred_roles": ["组织者"]},  # 实机截图确认：节奏掌控 = 组织者（金）
    210423: {"preferred_roles": []},  # 实机截图确认：前期赋能 = 通用（金）
    210399: {"rarity": "蓝", "is_action_card": True, "preferred_roles": ["得分手"]},  # 实机截图确认：快速中投 = 得分手（蓝动作卡）
    210377: {"preferred_roles": []},  # 实机截图确认：看破提升 = 通用（金）
    210389: {"is_action_card": True, "preferred_roles": ["得分手"]},  # 实机截图确认：渐入佳境 = 得分手·行为卡（金）
    210418: {"preferred_roles": []},  # 实机截图确认：后段稳固 = 通用（金）
    # 2026-12-04 12/3 新池实机详情截图打假旧测试服拆包（旧拆包误标副属性为运控*40%）：
    210388: {
        "is_action_card": True,
        "preferred_roles": ["得分手"],
        "preferred_attrs": ["投射", "意识"],
        "action_attr_weights": {"投射": 80, "意识": 40},
        "skill_trigger_domain": "shot_action",
        "stance_zone": "far",
        "shot_actions": ["three"],
        "desc": "获得灵巧三分动作[技]，动作威力：投射*80%+意识*40%\n获得技能效果：三分/中投得分后，大概率中幅提升抢篮板成功率（意识高于对位人越多加成越高），持续2分钟",
        "short_desc": "获得[技]灵巧三分动作(投射80%+意识40%)\n三分/中投得分后提抢板率",
    },
    # 2026-12-28 实机三选一截图 + 日志(Issue #49，感谢 Sebastian)实锤：210398 为「从容一箭」下位蓝动作卡，旧拆包误标「快速三分 / 运控*30%」
    210398: {
        "name": "从容一箭",
        "rarity": "蓝",
        "is_action_card": True,
        "preferred_roles": ["得分手"],
        "preferred_attrs": ["投射", "意识"],
        "action_attr_weights": {"投射": 70, "意识": 30},
        "skill_trigger_domain": "shot_action",
        "stance_zone": "far",
        "shot_actions": ["three"],
        "desc": "获得灵活三分动作[技]，动作威力：投射*70%+意识*30%",
        "short_desc": "获得[技]灵活三分动作(投射70%+意识30%)",
    },
    210390: {
        "is_action_card": True,
        "card_style": "速度",
        "preferred_roles": ["防守者"],
        "preferred_attrs": ["防守", "弹跳"],
        "action_attr_weights": {"防守": 80, "弹跳": 40},
        "skill_trigger_domain": "defense_action",
        "desc": "获得急速盖帽动作[速]，动作威力：防守*80%+弹跳*40%（3★掌落无声+ 90%+50%）\n获得技能效果：防守回合，中概率中幅提升自己及我方分卫和小前干扰能力，持续1回合",
        "short_desc": "获得[速]急速盖帽动作(防守80%+弹跳40%)\n防守回合提自己与分卫/小前干扰",
    },
    # 2026-12-24 实机三选一截图 + 竞技场战报交叉实锤：3★ 神谕之牌满破红技掌落无声+（skill_id=210459，附属干扰触发 210460）
    210459: {
        "rarity": "彩",
        "quality": 4,
        "is_action_card": True,
        "card_style": "速度",
        "preferred_roles": ["防守者"],
        "preferred_attrs": ["防守", "弹跳"],
        "action_attr_weights": {"防守": 90, "弹跳": 50},
        "skill_trigger_domain": "defense_action",
        "desc": "获得急速盖帽动作[速]，动作威力：防守*90%+弹跳*50%\n获得技能效果：防守回合，中概率中幅提升自己及我方分卫和小前干扰能力，持续1回合",
        "short_desc": "获得[速]急速盖帽动作(防守90%+弹跳50%)\n防守回合提自己与分卫/小前干扰",
    },
    # 2026-12-02 / 12-05 回放克制矩阵 + 2027-01-02 实机选技截图实锤：防守动作卡真实三色（card_style）与属性公式
    # 注：未实锤的跨色防卡（210277/210278 灵活/灵巧抢断、210279/210280 强力/强硬盯防）留空，运行时走中性兜底不盲猜。
    210028: {"card_style": "速度"},  # 23001 瑜伽垫 快速盯防（12-05 回放矩阵 15/15 实锤【速】）
    210046: {"card_style": "速度"},  # 急速盯防（210028 上位金卡，【速】）
    210029: {
        "card_style": "力量",
        "preferred_attrs": ["防守", "弹跳"],
        "action_attr_weights": {"防守": 70, "弹跳": 30},
        "desc": "获得动作卡【大力抢断】[力]，动作威力：防守*70%+弹跳*30%",
        "short_desc": "获得[力]大力抢断动作(防守70%+弹跳30%)",
    },  # 23003 壶铃 / 高级壶铃B型 大力抢断（12-02 回放矩阵 + 2027-01-02 实拍截图 100% 实锤）
    210047: {"card_style": "力量"},  # 强力抢断（210029 上位金卡，【力】）
    210030: {
        "card_style": "技巧",
        "preferred_attrs": ["防守", "投射"],
        "action_attr_weights": {"防守": 70, "投射": 30},
    },  # 灵活盖帽（12-01 实锤 防守*70%+投射*30%，【技】）
    210048: {"card_style": "技巧"},  # 灵巧盖帽（210030 上位金卡，【技】）
    210281: {"card_style": "速度"},  # 26001 动感单车 快速盖帽（11-29 圣山白神战实锤【速】）
    210282: {"card_style": "速度"},  # 急速盖帽（210281 上位金卡，【速】）
    210400: {"card_style": "速度"},  # 公测蓝卡 快速盖帽（防守*70%+运控*30%，【速】）
    210405: {"card_style": "速度"},  # 掌落无声（蓝，急速盖帽，【速】）
    # 2027-01-01 实机详情截图 + 上游 skills.json 交叉实锤：13004 黑星瑜伽垫白/金技 210464 快速锁防 <-> 210465 疾影锁防 上下位覆盖链
    210464: {
        "preferred_roles": ["防守者"],
        "skill_group": 210464,
        "replaced_by_skill_ids": [210465],
    },
    210465: {
        "preferred_roles": ["防守者"],
        "skill_group": 210464,
        "replaces_skill_ids": [210464],
        "net_score_delta_on_upgrade": 25,
    },
    # 2026-12-25 实机三选一截图 + 日志(L2134326)实锤下位白技 210539 克制提升；补齐 210539 <-> 210540 覆盖链与已核验详述
    210540: {
        "preferred_roles": [],
        "skill_group": 210539,
        "replaces_skill_ids": [210539],
        "net_score_delta_on_upgrade": 25,
        "desc": "回合开始，小概率大幅提升克制时的选卡威力，持续1回合",
        "short_desc": "卡牌克制威力提升",
    },
    # 2026-12-28 实机三选一截图 + 日志(Issue #49，感谢 Sebastian) 结合 36004 瓶中青芽实机详情实锤：0★ 金技「背抵千钧」
    210531: {
        "name": "背抵千钧",
        "rarity": "金",
        "quality": 2,
        "is_action_card": True,
        "preferred_roles": ["得分手"],
        "preferred_attrs": ["弹跳", "体能"],
        "action_attr_weights": {"弹跳": 80, "体能": 40},
        "skill_trigger_domain": "stance_zone",
        "stance_zone": "near",
        "desc": "获得巨兽背打动作[力]，动作威力：弹跳*80%+体能*40%\n获得技能效果：我方触发战术时，中概率中幅提升自身命中率，持续1回合；自身得分后，中概率中幅提升抗干扰能力，持续1.5分钟；作为战术终结点得分时提升近距离落位，持续1分钟",
        "short_desc": "获得[力]巨兽背打动作(弹跳80%+体能40%)\n战术提命中·得分提抗干扰与近距落位",
    },
}

# 上游 hoopgirls.live/data/skills.json 尚未同步、但已通过实机截图 + 日志 100% 实锤的新技能条目
# 当上游配表正式收录对应 skill_id 后，build_catalog_from_raw 会优先使用上游条目并叠加 VERIFIED_SKILL_OVERRIDES。
VERIFIED_NEW_SKILLS: dict[int, dict[str, Any]] = {
    210459: {
        "skill_id": 210459,
        "name": "掌落无声+",
        "rarity": "彩",
        "quality": 4,
        "role_tag": "通用",
        "desc": "获得急速盖帽动作[速]，动作威力：防守*90%+弹跳*50%\n获得技能效果：防守回合，中概率中幅提升自己及我方分卫和小前干扰能力，持续1回合",
        "short_desc": "获得[速]急速盖帽动作(防守90%+弹跳50%)\n防守回合提自己与分卫/小前干扰",
        "rank": 50,
        "pt_cost": 20,
        "level": 3,
        "skill_group": 210390,
        "is_action_card": True,
        "card_style": "速度",
        "preferred_roles": ["防守者"],
        "preferred_attrs": ["防守", "弹跳"],
        "action_attr_weights": {"防守": 90, "弹跳": 50},
        "skill_trigger_domain": "defense_action",
        "source": "verified_live_capture:equip_33002_3star",
    },
    210464: {
        "skill_id": 210464,
        "name": "快速锁防",
        "rarity": "白",
        "quality": 1,
        "role_tag": "通用",
        "desc": "防守回合，在近距离，中概率小幅提升速卡威力，持续1回合",
        "short_desc": "防守速卡威力提升",
        "rank": 25,
        "pt_cost": 10,
        "level": 1,
        "skill_group": 210464,
        "replaced_by_skill_ids": [210465],
        "preferred_roles": ["防守者"],
        "source": "verified_live_capture:equip_13004",
    },
    # 2027-01-01 实机详情截图 + 上游 skills.json 实锤：13004 黑星瑜伽垫上位金技「疾影锁防」
    210465: {
        "skill_id": 210465,
        "name": "疾影锁防",
        "rarity": "金",
        "quality": 2,
        "role_tag": "通用",
        "desc": "防守回合，在近距离，中概率中幅提升速卡威力，持续1回合",
        "short_desc": "防守速卡威力提升",
        "rank": 50,
        "pt_cost": 20,
        "level": 2,
        "skill_group": 210464,
        "replaces_skill_ids": [210464],
        "net_score_delta_on_upgrade": 25,
        "preferred_roles": ["防守者"],
        "source": "verified_live_capture:equip_13004",
    },
    # 2026-12-28 实机三选一截图 + 日志(Issue #49，感谢 Sebastian) 结合 36004 瓶中青芽实机详情实锤：0★ 金技「背抵千钧」
    210531: {
        "skill_id": 210531,
        "name": "背抵千钧",
        "rarity": "金",
        "quality": 2,
        "role_tag": "通用",
        "desc": "获得巨兽背打动作[力]，动作威力：弹跳*80%+体能*40%\n获得技能效果：我方触发战术时，中概率中幅提升自身命中率，持续1回合；自身得分后，中概率中幅提升抗干扰能力，持续1.5分钟；作为战术终结点得分时提升近距离落位，持续1分钟",
        "short_desc": "获得[力]巨兽背打动作(弹跳80%+体能40%)\n战术提命中·得分提抗干扰与近距落位",
        "rank": 50,
        "pt_cost": 20,
        "level": 2,
        "skill_group": 210531,
        "is_action_card": True,
        "preferred_roles": ["得分手"],
        "preferred_attrs": ["弹跳", "体能"],
        "action_attr_weights": {"弹跳": 80, "体能": 40},
        "skill_trigger_domain": "stance_zone",
        "stance_zone": "near",
        "source": "verified_live_capture:equip_36004_0star",
    },
    # 2026-12-25 02:49 实机三选一截图 + 日志(L2134326)实锤：3★ 薪火之灯(11010) 下位白技「克制提升」
    210539: {
        "skill_id": 210539,
        "name": "克制提升",
        "rarity": "白",
        "quality": 1,
        "role_tag": "通用",
        "desc": "卡牌克制威力提升",
        "short_desc": "卡牌克制威力提升",
        "rank": 25,
        "pt_cost": 10,
        "level": 1,
        "skill_group": 210539,
        "replaced_by_skill_ids": [210540],
        "source": "verified_live_capture:equip_11010_3star",
    },
    # 2026-12-24 22:43 实机三选一截图 + 日志(L1045339/L1045402)实锤：3★ 薪火之灯(11010) 红握手徽章金技
    210540: {
        "skill_id": 210540,
        "name": "克制加深",
        "rarity": "金",
        "quality": 2,
        "role_tag": "通用",
        "desc": "回合开始，小概率大幅提升克制时的选卡威力，持续1回合",
        "short_desc": "卡牌克制威力提升",
        "rank": 50,
        "pt_cost": 20,
        "level": 2,
        "skill_group": 210539,
        "replaces_skill_ids": [210539],
        "net_score_delta_on_upgrade": 25,
        "source": "verified_live_capture:equip_11010_3star",
    },
}


def _now_iso() -> str:
    return datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds")


def _load_owner_map(chars_path: str) -> dict[int, tuple[int, str]]:
    """从 characters.json 提取 {skill_id: (char_id, short_name)} 映射。"""
    owners: dict[int, tuple[int, str]] = {}
    if not os.path.isfile(chars_path):
        return owners
    with open(chars_path, "r", encoding="utf-8-sig") as f:
        chars = json.load(f)
    items = chars.values() if isinstance(chars, dict) else chars
    for ch in items:
        if not isinstance(ch, dict) or ch.get("id") is None:
            continue
        cid = int(ch["id"])
        cname = str(ch.get("short_name") or ch.get("show_name") or cid)
        ult = ch.get("ultimate_skill") or {}
        if isinstance(ult, dict):
            for lv_item in ult.get("levels") or ():
                if isinstance(lv_item, dict) and lv_item.get("id"):
                    owners[int(lv_item["id"])] = (cid, cname)
            if ult.get("id"):
                owners[int(ult["id"])] = (cid, cname)
            for ext in ult.get("attached_extra_skills") or ():
                if isinstance(ext, dict):
                    if ext.get("id"):
                        owners[int(ext["id"])] = (cid, cname)
                    for lv_item in ext.get("levels") or ():
                        if isinstance(lv_item, dict) and lv_item.get("id"):
                            owners[int(lv_item["id"])] = (cid, cname)
        for ext in ch.get("extra_skill_details") or ():
            if isinstance(ext, dict):
                if ext.get("id"):
                    owners[int(ext["id"])] = (cid, cname)
                for lv_item in ext.get("levels") or ():
                    if isinstance(lv_item, dict) and lv_item.get("id"):
                        owners[int(lv_item["id"])] = (cid, cname)
    return owners


def _extract_positions_from_clause(clause: str) -> list[str]:
    found: list[str] = []
    for cn, code in POS_CN_TO_CODE.items():
        if cn in clause and code not in found:
            found.append(code)
    return found


_DEFENSE_COUNTER_ACTION_RE = re.compile(
    r"(上篮|三分|中投|勾手|扣篮|横撤|突破|后撤|背打)(?:妨碍|妨害|干扰|强干扰)"
)
_DEFENSE_COUNTER_DESC_RE = re.compile(
    r"(?:降低对位球员(?:上篮|三分|中投|勾手|扣篮|横撤|突破|后撤|背打)|"
    r"降低对方全队(?:上篮|三分|中投|勾手|扣篮|横撤|突破|后撤|背打)|"
    r"对位球员(?:上篮|三分|中投|勾手|扣篮)时.*?(?:提升干扰|降低)|"
    r"对方(?:挡拆|快攻)(?:成功|失败)时.*?额外.*?(?:降低|干扰))"
)
_ENEMY_DEBUFF_CLAUSE_RE = re.compile(
    r"(?:(?:小幅|中幅|大幅|巨幅|略微)?降低(?:对位(?:球员|防守人|人)?|对方(?:全队|大前和中锋|球员)?)|"
    r"对位(?:球员|防守人|人)[^，。；;\n]*(?:降低|下降|削减|弱化)|"
    r"对方(?:全队)?[^，。；;\n]*(?:弱化|降低))"
    r"[^，。；;\n]*"
)
_POWER_FORMULA_RE = re.compile(r"(?:动作)?威力\s*[：:=＝]\s*([^\n。；;]+)")
_FORMULA_TERM_RE = re.compile(r"(投射|弹跳|防守|体能|运控|意识)\s*[*×xX]\s*(\d+)\s*%?")
_ACTION_GAIN_DESC_RE = re.compile(r"获得[^，。；;\n]{1,12}动作|获得动作卡【")
_DEFENSE_ACTION_DESC_RE = re.compile(r"获得[^，。；;\n]{0,6}(?:盖帽|抢断|盯防)动作")
_OWN_ATTR_RE = re.compile(
    r"(?:(?:小幅|中幅|大幅|巨幅|略微)?(?:提升|增加)(?:自身|我方|全队|自己|\d+%?){0,2}[^，。；;\n]{0,6}|"
    r"受[^，。；;\n）)]{1,8}?)(投射|弹跳|防守|体能|运控|意识)(?:属性|影响)?"
)
_STANCE_ZONE_PATTERNS = (
    ("near", re.compile(r"进攻回合[，,\s]*(?:在|位于)(?:篮下和)?近距离")),
    ("mid", re.compile(r"进攻回合[，,\s]*(?:在|位于)中距离")),
    ("far", re.compile(r"进攻回合[，,\s]*(?:在|位于)(?:三分线和)?远距离")),
)
_SHOT_ACTION_KEYWORDS = (
    ("dunk", "扣篮"),
    ("layup", "上篮"),
    ("mid_shot", "中投"),
    ("three", "三分"),
    ("drive", "突破"),
)
_DEFENSE_ATTR_NOISE_RE = re.compile(
    r"(?:前期|后期|内线|外线|稳定)防守|"
    r"防守(?:选卡威力|人|回合|篮板|威力|干扰|者|擅长|精通|熟练|破译|破解|专家|核心|防线|稳)"
)


def _extract_preferred_attrs_and_weights(
    name: str, desc: str, short_desc: str
) -> tuple[list[str], dict[str, int]]:
    """精准提取自身增益/动作威力公式所需六维属性与主副系数权重，避免抓取敌方弱化句中的属性词。"""
    attrs: list[str] = []
    weights: dict[str, int] = {}

    def _add(a: str) -> None:
        if a in ATTR_NAMES and a not in attrs:
            attrs.append(a)

    # 1. 动作威力公式优先（如 动作威力：弹跳*80%+投射*40%），按系数降序排主副属性
    formula_pairs: list[tuple[str, int, int]] = []
    for m in _POWER_FORMULA_RE.finditer(desc):
        formula = m.group(1)
        matched_terms = list(_FORMULA_TERM_RE.finditer(formula))
        if matched_terms:
            for idx, tm in enumerate(matched_terms):
                attr = tm.group(1)
                pct = int(tm.group(2))
                if attr in ATTR_NAMES:
                    weights[attr] = max(weights.get(attr, 0), pct)
                    formula_pairs.append((attr, pct, idx))
        else:
            for attr in ATTR_NAMES:
                if attr in formula:
                    _add(attr)
    if formula_pairs:
        formula_pairs.sort(key=lambda t: (-t[1], t[2]))
        for attr, _, _ in formula_pairs:
            _add(attr)
        return attrs, weights
    if attrs:
        return attrs, weights

    # 2. 从去除敌方弱化子句后的描述中提取我方/自身属性增益或受属性影响词
    clean_desc = _ENEMY_DEBUFF_CLAUSE_RE.sub("", desc)
    clean_desc_no_noise = _DEFENSE_ATTR_NOISE_RE.sub("", clean_desc)
    for m in _OWN_ATTR_RE.finditer(clean_desc_no_noise):
        _add(m.group(1))
    if attrs:
        return attrs, weights

    # 3. 名称显式属性强化技（排除妨碍/妨害/破译/破解/防守篮板/前期防守/防守者等非属性提升类）
    is_debuff_name = any(k in name for k in ("妨碍", "妨害", "破译", "破解", "削减", "打击"))
    if not is_debuff_name and not re.search(r"降低(?:对位|对方)", desc):
        clean_name = _DEFENSE_ATTR_NOISE_RE.sub("", name)
        # 特殊保留：防守擅长/防守精通/SR升星强化防守/SSR升星强化防守
        if re.search(r"(?:^防守(?:擅长|精通|熟练)|升星强化防守$)", name):
            _add("防守")
        for attr in ATTR_NAMES:
            if attr in clean_name:
                _add(attr)
    return attrs, weights


def _extract_preferred_attrs(name: str, desc: str, short_desc: str) -> list[str]:
    attrs, _ = _extract_preferred_attrs_and_weights(name, desc, short_desc)
    return attrs


def _infer_role_and_affinity(
    sid: int,
    name: str,
    desc: str,
    short_desc: str,
    is_action_card: bool,
) -> dict[str, Any]:
    full = f"{name} {desc} {short_desc}"
    is_action_gain = ("获得" in desc and "动作" in desc) or is_action_card

    # 1. 硬性职责天赋锁（如「受组织者天赋加成」）
    role_tag = "通用"
    for r_name in ("得分手", "防守者", "组织者", "篮板手"):
        if f"受{r_name}天赋加成" in full or f"限{r_name}" in full:
            role_tag = r_name
            break

    # 2. 硬性位置锁 vs 额外位置加成
    required_positions: list[str] = []
    bonus_positions: list[str] = []

    # 形如 "(控卫和分卫额外小幅提升)" / "（小前额外中幅提升）" 为额外加成，所有位置本身均生效
    for m in re.finditer(r"[（(]([^）)]*?)额外[^）)]*[）)]", desc):
        for code in _extract_positions_from_clause(m.group(1)):
            if code not in bonus_positions:
                bonus_positions.append(code)

    # 形如 "中锋更擅长抢篮板" 或 "我方中锋和大前 抢篮板时"（仅当不是全队光环时）
    if re.match(r"^(控卫|分卫|小前|大前|中锋)更擅长", desc.strip()):
        required_positions = _extract_positions_from_clause(desc)

    # 3. 判定技能主体性质：纯防守回合技 / 针对敌方投篮动作的防守反制技 / 进攻站位距离技 / 出手动作技
    is_defense_counter = bool(
        not is_action_gain
        and "抗干扰" not in name
        and (
            _DEFENSE_COUNTER_ACTION_RE.search(name)
            or _DEFENSE_COUNTER_DESC_RE.search(desc)
        )
    )
    is_defense_turn_only = bool(
        not is_action_gain
        and (
            "防守回合" in desc
            or "核心防守回合" in desc
            or "防守时，选卡威力" in desc
        )
        and "进攻回合" not in desc
        and "持球进攻" not in desc
    )
    is_enemy_offense_debuff = bool(
        not is_action_gain
        and (
            re.search(r"降低(?:对位球员|对方全队)(?:的)?(?:投射|弹跳|运控|意识|体能)属性", desc)
            or re.search(r"降低对手(?:挡拆|快攻)", desc)
            or re.search(r"降低对位球员传球成功率", desc)
            or ("干扰能力" in desc and "抗干扰" not in desc)
        )
    )
    is_enemy_defense_debuff = bool(
        not is_action_gain
        and re.search(r"降低对位球员(?:的防守属性|盖帽|抢断|看破|盯防)", desc)
    )
    is_tactic_selection = "发动战术时，战术回合的选卡威力" in desc
    is_assist_or_pass_support = bool(
        not is_action_gain
        and (
            "成功助攻后" in desc
            or "助攻后" in short_desc
            or "传球成功时" in desc
            or "接球人" in desc
        )
    )
    is_defense_action = bool(
        is_action_gain
        and (
            any(k in name for k in ("盖帽", "抢断", "盯防"))
            or bool(_DEFENSE_ACTION_DESC_RE.search(desc))
        )
    )
    is_catch_and_shoot = bool(
        not is_action_gain
        and ("接传球后" in desc or ("接球" in name and "出手" in desc))
    )

    # 4. 站位距离 (stance_zone) 与出手动作 (shot_actions) 双维打标
    stance_zone = ""
    for zone_key, pat in _STANCE_ZONE_PATTERNS:
        if pat.search(desc):
            stance_zone = zone_key
            break

    is_pure_stance_selection = bool(
        stance_zone
        and not is_action_gain
        and any(k in desc for k in ("提升选卡威力", "提升技卡威力", "提升速卡威力", "提升力卡威力"))
    )

    shot_actions: list[str] = []
    if (
        not is_defense_counter
        and not is_defense_turn_only
        and not is_pure_stance_selection
        and not is_defense_action
    ):
        # 排除「突分」组织战术与「防守动作卡（如急速盖帽/掌落无声）」
        is_tufen_only = ("突分" in name or "突破分球" in desc) and not any(
            k in name for k in ("扣篮", "上篮", "中投", "三分")
        )
        if not is_tufen_only:
            # 对角色固有绝技（主动释放时...）或普通技能，仅看动作自身与我方正文，忽略敌方弱化子句
            clean_body = _ENEMY_DEBUFF_CLAUSE_RE.sub("", desc)
            target_text = f"{name} {clean_body}"
            # 角色固有主动大招/被动(sid >= 1000000)仅在明确动作卡时标 shot_actions，避免误标全队光环
            if sid < 1000000 or is_action_gain:
                for act_key, kw in _SHOT_ACTION_KEYWORDS:
                    if kw in target_text and act_key not in shot_actions:
                        shot_actions.append(act_key)

    skill_trigger_domain = ""
    if is_defense_counter:
        skill_trigger_domain = "defense_counter"
    elif is_defense_action:
        skill_trigger_domain = "defense_action"
    elif shot_actions:
        skill_trigger_domain = "shot_action"
    elif stance_zone:
        skill_trigger_domain = "stance_zone"

    # 5. 柔性职责偏好（不判死刑空转，仅用于同品质择优加分）
    preferred_roles: list[str] = []
    if role_tag != "通用":
        preferred_roles.append(role_tag)
    elif is_defense_counter or is_defense_action:
        preferred_roles.append("防守者")
    elif is_defense_turn_only:
        if any(k in full for k in ("抢篮板", "进攻篮板", "防守篮板", "篮板")):
            preferred_roles.append("篮板手")
        else:
            preferred_roles.append("防守者")
    elif is_tactic_selection or is_assist_or_pass_support:
        preferred_roles.append("组织者")
    else:
        clean_full = _ENEMY_DEBUFF_CLAUSE_RE.sub("", full)
        clean_desc_only = _ENEMY_DEBUFF_CLAUSE_RE.sub("", desc)
        # 接传球后直接出手（接球快投/速投）或挡拆/快攻触发的自身出手威力技，属于得分手终结而非组织者传球
        is_playmaker_signal = any(
            k in clean_full for k in ("助攻", "传球", "接球", "空位队友", "挡拆", "传切", "突分", "快攻")
        )
        if (
            is_playmaker_signal
            and not is_enemy_offense_debuff
            and not is_catch_and_shoot
            and not (shot_actions and sid < 1000000)
        ):
            preferred_roles.append("组织者")
        if any(k in clean_full for k in ("抢篮板", "进攻篮板", "防守篮板", "补篮", "补扣", "篮板")):
            preferred_roles.append("篮板手")
        # 注：「看破」为攻防两端高价值全职责通用词条（且真崎等得分手大招直接吃看破次数），不再一刀切划归纯防守者
        # 注：若描述纯为战术倾向（如 210175 抢断快攻狂热：提升挡拆战术倾向），不因名字含抢断/盖帽误挂防守者
        is_pure_tactic_tendency = "战术倾向" in clean_desc_only and not any(
            k in clean_desc_only for k in ("抢断", "盖帽", "盯防", "协防", "防守")
        )
        if (
            is_enemy_offense_debuff
            or (
                not is_enemy_defense_debuff
                and not is_pure_tactic_tendency
                and any(
                    k in clean_full
                    for k in ("抢断", "盖帽", "盯防", "协防", "干扰对手", "被突破", "防守回合", "防守属性", "防守擅长", "防守精通", "防守熟练")
                )
            )
        ):
            if "防守者" not in preferred_roles:
                preferred_roles.append("防守者")

        # 仅纯进攻回合/自身出手/进攻选卡/动作卡才归入得分手（严禁防守选卡/敌方妨碍/攻防通用选卡/「得分人」误标）
        offense_keywords = (
            "三分",
            "中投",
            "远投",
            "近投",
            "近框",
            "上篮",
            "扣篮",
            "勾手",
            "背打",
            "后撤",
            "横撤",
            "突破",
            "出手",
            "进攻速卡",
            "进攻力卡",
            "进攻技卡",
            "进攻威力",
            "持球进攻",
        )
        is_rebound_offense_turn = any(k in clean_full for k in ("篮板", "补篮", "补扣"))
        has_offense_signal = (
            any(k in clean_full for k in offense_keywords)
            or bool(re.search(r"得分(?!人)", clean_full))
            or ("进攻回合" in clean_full and not is_rebound_offense_turn)
        )
        # 仅当明确限定进攻场景（进攻回合/持球进攻/得分后/连续得分/中近远距进攻）的选卡威力归入得分手；
        # 「回合开始/上下半场提升选卡/速/力/技卡威力」（如快速启动/电光石火/争锋盖压/开局抢势）攻防双端通用，归为空(通用)
        has_offense_selection = (
            any(k in clean_full for k in ("选卡威力", "技卡威力", "速卡威力", "力卡威力"))
            and "防守" not in clean_full
            and "发动战术" not in clean_full
            and any(k in clean_full for k in ("进攻", "得分后", "连续得分"))
        )
        if (
            not is_enemy_offense_debuff
            and not is_enemy_defense_debuff
            and (has_offense_signal or has_offense_selection)
        ):
            # 排除纯组织突分战术误挂得分手
            if not (("突分" in name or "突破分球" in desc) and not shot_actions):
                preferred_roles.append("得分手")

    # 6. 球风流派偏好（速度 / 力量 / 技巧）
    # 仅针对「自身出对应色卡生效」的技能（如 速卡威力/使用速卡/速克制增强·加深）；
    # 严禁将「对方/对位使用某色卡」或「降低对位某色卡威力」的敌方反制技误标为自身流派！
    is_enemy_style_counter = any(
        k in desc
        for k in (
            "对方使用速卡",
            "对方使用力卡",
            "对方使用技卡",
            "对位球员使用速卡",
            "对位球员使用力卡",
            "对位球员使用技卡",
            "降低对位球员速卡",
            "降低对位球员力卡",
            "降低对位球员技卡",
        )
    )
    preferred_style = ""
    if not is_enemy_style_counter:
        if any(k in full for k in ("速卡", "速度优势", "速度强势", "快速启动", "电光石火", "速克制")):
            preferred_style = "速度"
        elif any(k in full for k in ("力卡", "力量优势", "力量强势", "力克制")):
            preferred_style = "力量"
        elif any(k in full for k in ("技卡", "技术优势", "稳步精进", "千锤百炼", "技克制")):
            preferred_style = "技巧"

    # 7. 关联六维属性偏好与动作威力主副系数
    preferred_attrs, action_attr_weights = _extract_preferred_attrs_and_weights(name, desc, short_desc)

    return {
        "role_tag": role_tag,
        "preferred_roles": preferred_roles,
        "required_positions": required_positions,
        "bonus_positions": bonus_positions,
        "preferred_style": preferred_style,
        "preferred_attrs": preferred_attrs,
        "action_attr_weights": action_attr_weights,
        "skill_trigger_domain": skill_trigger_domain,
        "stance_zone": stance_zone,
        "shot_actions": shot_actions,
    }


def _detect_is_action_card(sid: int, q: int, desc: str, short_desc: str) -> bool:
    """识别动作/行为卡：兼容老测试服空描述动作卡与公测「获得XX动作，动作威力：...」格式。"""
    if 200000 <= sid < 300000 and q in (1, 2, 4) and desc == "" and short_desc == "":
        return True
    if 200000 <= sid < 300000 and bool(_ACTION_GAIN_DESC_RE.search(desc)):
        return True
    return False


def _apply_verified_overrides(sid: int, entry: dict[str, Any]) -> None:
    """应用实机截图已核验的 Layer 2 覆盖真值，确保官方胶囊与蓝动作卡不被正则回退。"""
    ov = VERIFIED_SKILL_OVERRIDES.get(sid)
    if not ov:
        return
    for k, v in ov.items():
        if k == "preferred_roles":
            if v:
                entry["preferred_roles"] = list(v)
            else:
                entry.pop("preferred_roles", None)
        elif k == "is_action_card":
            if v:
                entry["is_action_card"] = True
            else:
                entry.pop("is_action_card", None)
        else:
            entry[k] = v


def _append_verified_new_skills(skills_out: dict[str, dict[str, Any]]) -> None:
    """补入上游配表尚未收录、但已通过实机截图 + 日志核验的新技能条目。"""
    for sid, raw_entry in sorted(VERIFIED_NEW_SKILLS.items()):
        sid_str = str(sid)
        if sid_str in skills_out:
            continue
        entry = dict(raw_entry)
        entry["skill_id"] = sid
        name = str(entry.get("name") or "").strip()
        desc = str(entry.get("desc") or "").strip()
        short_desc = str(entry.get("short_desc") or "").strip()
        q = int(entry.get("quality") or 0)
        is_action_card = bool(entry.get("is_action_card", False)) or _detect_is_action_card(sid, q, desc, short_desc)
        if is_action_card:
            entry["is_action_card"] = True
            if q == 1 and entry.get("rarity") == "白":
                entry["rarity"] = "蓝"
        aff = _infer_role_and_affinity(sid, name, desc, short_desc, is_action_card)
        entry["role_tag"] = aff["role_tag"]
        for k in (
            "preferred_roles",
            "required_positions",
            "bonus_positions",
            "preferred_style",
            "preferred_attrs",
            "action_attr_weights",
            "skill_trigger_domain",
            "stance_zone",
            "shot_actions",
        ):
            if aff[k] and not entry.get(k):
                entry[k] = aff[k]
        _apply_verified_overrides(sid, entry)
        skills_out[sid_str] = entry


def _map_rarity_and_quality(raw_item: dict[str, Any], sid: int, is_owner_skill: bool = False) -> tuple[str, int, bool]:
    q = int(raw_item.get("quality") or 0)
    cls = int(raw_item.get("class") or 0)
    desc = str(raw_item.get("desc") or raw_item.get("skill_desc") or "").strip()
    short_desc = str(raw_item.get("skill_desc_short") or "").strip()

    is_action_card = _detect_is_action_card(sid, q, desc, short_desc)

    if q >= 4:
        return "彩", q, is_action_card
    if q == 3 or cls in (1, 3) or is_owner_skill:
        return "金", max(q, 3), is_action_card
    if q == 2:
        return "金", 2, is_action_card
    if q == 1:
        if is_action_card:
            return "蓝", 1, True
        return "白", 1, False
    return "白", 0, False


def build_catalog_from_raw(
    raw_skills_data: dict[str, Any],
    owner_map: dict[int, tuple[int, str]],
) -> dict[str, Any]:
    smap = raw_skills_data.get("skills_by_id") or {}
    skills_out: dict[str, dict[str, Any]] = {}

    for sid_str, item in sorted(smap.items(), key=lambda kv: int(kv[0])):
        if not isinstance(item, dict):
            continue
        sid = int(item.get("skill_id") or sid_str)
        if sid < 100000:
            continue
        q_raw = int(item.get("quality") or 0)
        cls_raw = int(item.get("class") or 0)
        is_owner = sid in owner_map
        if q_raw <= 0 and cls_raw not in (1, 3) and not is_owner:
            continue
        if bool(item.get("ignore_show", False)) and q_raw <= 0 and not is_owner:
            continue

        name = str(item.get("show_name") or item.get("name") or "").lstrip("*").strip()
        if not name:
            continue
        desc = str(item.get("desc") or item.get("skill_desc") or "").strip()
        short_desc = str(item.get("skill_desc_short") or "").strip()
        rarity, quality, is_action_card = _map_rarity_and_quality(item, sid, is_owner_skill=is_owner)
        aff = _infer_role_and_affinity(sid, name, desc, short_desc, is_action_card)

        replaces_ids = [int(x) for x in (item.get("replaces_skill_ids") or ()) if int(x) > 0]
        replaced_by_ids = [int(x) for x in (item.get("replaced_by_skill_ids") or ()) if int(x) > 0]
        rank_val = int(item.get("rank") or 0)
        pt_cost = int(item.get("pt_cost") or 0)
        net_delta = int(item.get("net_score_delta_on_upgrade") or rank_val)

        entry: dict[str, Any] = {
            "skill_id": sid,
            "name": name,
            "rarity": rarity,
            "quality": quality,
            "role_tag": aff["role_tag"],
            "desc": desc or (f"获得动作卡【{name}】" if is_action_card else ""),
            "source": "hoopgirls.live:skills.json",
        }
        if short_desc:
            entry["short_desc"] = short_desc
        if is_action_card:
            entry["is_action_card"] = True
        if rank_val > 0:
            entry["rank"] = rank_val
        if pt_cost > 0:
            entry["pt_cost"] = pt_cost
        if int(item.get("level") or 0) > 0:
            entry["level"] = int(item["level"])
        if int(item.get("skill_group") or 0) > 0:
            entry["skill_group"] = int(item["skill_group"])
        if replaces_ids:
            entry["replaces_skill_ids"] = replaces_ids
            entry["net_score_delta_on_upgrade"] = net_delta
        if replaced_by_ids:
            entry["replaced_by_skill_ids"] = replaced_by_ids
        if aff["preferred_roles"]:
            entry["preferred_roles"] = aff["preferred_roles"]
        if aff["required_positions"]:
            entry["required_positions"] = aff["required_positions"]
        if aff["bonus_positions"]:
            entry["bonus_positions"] = aff["bonus_positions"]
        if aff["preferred_style"]:
            entry["preferred_style"] = aff["preferred_style"]
        if aff["preferred_attrs"]:
            entry["preferred_attrs"] = aff["preferred_attrs"]
        if aff["action_attr_weights"]:
            entry["action_attr_weights"] = aff["action_attr_weights"]
        if aff["skill_trigger_domain"]:
            entry["skill_trigger_domain"] = aff["skill_trigger_domain"]
        if aff["stance_zone"]:
            entry["stance_zone"] = aff["stance_zone"]
        if aff["shot_actions"]:
            entry["shot_actions"] = aff["shot_actions"]
        if sid in owner_map:
            cid, cname = owner_map[sid]
            entry["owner_char_id"] = cid
            entry["source"] = f"hoopgirls.live:skills.json+characters.json:{cid}({cname})"
        _apply_verified_overrides(sid, entry)

        skills_out[str(sid)] = entry

    _append_verified_new_skills(skills_out)
    skills_out = dict(sorted(skills_out.items(), key=lambda kv: int(kv[0])))

    return {
        "version": 2,
        "updated_at": _now_iso(),
        "notes": (
            "《篮球少女：飞跃巅峰》全量技能真值库（同步自 hoopgirls.live/data/skills.json 并关联 characters.json）。"
            "包含普通技/动作蓝卡/高级金技/红色进化彩技/角色固有与专属被动，附带上下位覆盖链、职责位置偏好与双维进攻触发域。"
        ),
        "skills": skills_out,
    }


def enrich_existing_catalog(existing_catalog: dict[str, Any]) -> dict[str, Any]:
    """基于现存 data/skill_catalog.json 原地离线重算推断字段，保持所有原始配表与自学习字段零破坏。"""
    raw_skills = existing_catalog.get("skills") or {}
    skills_out: dict[str, dict[str, Any]] = {}
    inferred_keys = (
        "preferred_roles",
        "required_positions",
        "bonus_positions",
        "preferred_style",
        "preferred_attrs",
        "action_attr_weights",
        "skill_trigger_domain",
        "stance_zone",
        "shot_actions",
    )

    for sid_str, raw_entry in sorted(raw_skills.items(), key=lambda kv: int(kv[0])):
        if not isinstance(raw_entry, dict):
            continue
        entry = dict(raw_entry)
        sid = int(entry.get("skill_id") or sid_str)
        name = str(entry.get("name") or "").strip()
        desc = str(entry.get("desc") or "").strip()
        short_desc = str(entry.get("short_desc") or "").strip()
        q = int(entry.get("quality") or 0)
        is_action_card = bool(entry.get("is_action_card", False)) or _detect_is_action_card(sid, q, desc, short_desc)
        if is_action_card:
            entry["is_action_card"] = True
            if q == 1 and entry.get("rarity") == "白":
                entry["rarity"] = "蓝"

        aff = _infer_role_and_affinity(sid, name, desc, short_desc, is_action_card)
        entry["role_tag"] = aff["role_tag"]
        for k in inferred_keys:
            entry.pop(k, None)
            if aff[k]:
                entry[k] = aff[k]
        _apply_verified_overrides(sid, entry)
        skills_out[str(sid)] = entry

    _append_verified_new_skills(skills_out)
    skills_out = dict(sorted(skills_out.items(), key=lambda kv: int(kv[0])))

    out = dict(existing_catalog)
    out["version"] = max(2, int(existing_catalog.get("version") or 2))
    out["updated_at"] = _now_iso()
    out["notes"] = (
        "《篮球少女：飞跃巅峰》全量技能真值库（同步自 hoopgirls.live/data/skills.json 并关联 characters.json）。"
        "包含普通技/动作蓝卡/高级金技/红色进化彩技/角色固有与专属被动，附带上下位覆盖链、职责位置偏好与双维进攻触发域。"
    )
    out["skills"] = skills_out
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description="同步并生成 data/skill_catalog.json")
    parser.add_argument("--input", default="", help="可选本地 skills.json 路径；未指定时从 hoopgirls.live 拉取")
    parser.add_argument("--enrich-local", action="store_true", help="离线原地重跑现存 skill_catalog.json 的规则推断字段")
    parser.add_argument("--url", default=DEFAULT_URL, help="远端 skills.json URL")
    parser.add_argument("--chars", default=DEFAULT_CHARS_PATH, help="characters.json 路径")
    parser.add_argument("--output", default=DEFAULT_OUT_PATH, help="输出 skill_catalog.json 路径")
    args = parser.parse_args()

    if args.enrich_local:
        with open(args.output, "r", encoding="utf-8-sig") as f:
            existing = json.load(f)
        catalog = enrich_existing_catalog(existing)
    else:
        if args.input:
            with open(args.input, "r", encoding="utf-8-sig") as f:
                raw_data = json.load(f)
        else:
            req = urllib.request.Request(args.url, headers={"User-Agent": "Mozilla/5.0 (HoopCoach SkillSync)"})
            with urllib.request.urlopen(req, timeout=20) as resp:
                raw_data = json.loads(resp.read().decode("utf-8"))

        owner_map = _load_owner_map(args.chars)
        catalog = build_catalog_from_raw(raw_data, owner_map)

    os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
    tmp_path = f"{args.output}.tmp.{os.getpid()}"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(catalog, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp_path, args.output)

    skills = catalog["skills"]
    by_rarity: dict[str, int] = {}
    for v in skills.values():
        r = v.get("rarity", "?")
        by_rarity[r] = by_rarity.get(r, 0) + 1
    print(f"Synced {len(skills)} skills -> {args.output} | by rarity: {by_rarity}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
