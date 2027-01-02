#!/usr/bin/env python3
"""
coach_catalogs.py — 育成静态配表、设施常数、事件/商店/扭蛋/街机目录与 HUD 配置管理。
单向分层 L3a：仅依赖标准库、storage_io、game_constants、platform_compat 与 hud_badges。
严禁在模块导入阶段调用 resolve_game_dirs(interactive_on_missing=True) 触发弹窗。
"""

from __future__ import annotations

import copy
import json
import math
import os
import sys
import tempfile
from typing import Callable, Optional

import game_constants
import http_scorer_client
import profile_store
import storage_io
from hud_badges import (
    BLIZZARD_NOTE_EGG_CFG_IDS,
    DEFAULT_HUD_ANCHORS,
    load_ui_anchor_coords as shared_load_ui_anchor_coords,
    normalize_hud_positions,
)
from platform_compat import (
    BASE_DIR,
    IS_WINDOWS,
    resolve_game_dirs,
)

# 仅执行非交互静态/注册表默认探测，彻底杜绝导入期弹窗副作用
_, LOG_DIR = resolve_game_dirs(interactive_on_missing=False)
STRATEGY_DIR = os.path.join(BASE_DIR, "strategies")
CUSTOM_STRATEGY_DIR = os.path.join(STRATEGY_DIR, "custom")
CUSTOM_STRATEGY_PREFIX = "custom:"
CUSTOM_STRATEGY_SCHEMA_VERSION = 1
CUSTOM_STRATEGY_SUPPORTED_KINDS: tuple[str, ...] = ("weights", "http_scorer")
CONFIG_DIR = os.path.join(BASE_DIR, "config")
COORDS_FILE = os.path.join(CONFIG_DIR, "button_coords.json")
HUD_CONFIG_FILE = os.path.join(CONFIG_DIR, "hud_config.json")
HUD_CONFIG_EXAMPLE_FILE = os.path.join(CONFIG_DIR, "hud_config.example.json")
HUD_CONFIG_SCHEMA_VERSION = 1
EVENTS_FILE = os.path.join(BASE_DIR, "data", "event_choices.json")
LOCAL_EVENTS_FILE = os.path.join(BASE_DIR, "data", "event_choices.local.json")
CHAR_DB_FILE = os.path.join(BASE_DIR, "data", "hoopgirls", "characters.json")
HUD_PID_FILE = os.path.join(tempfile.gettempdir(), "lqsn_hud.pid")
HUD_FALLBACK_LOG = os.path.join(tempfile.gettempdir(), "lqsn_hud.log")

_FACADE_BRIDGE = None
_DEFAULT_BASE_DIR = BASE_DIR
_DEFAULT_HUD_CONFIG_FILE = HUD_CONFIG_FILE
_DEFAULT_CONFIG_DIR = CONFIG_DIR
_DEFAULT_LOG_DIR = LOG_DIR
_DEFAULT_EVENTS_FILE = EVENTS_FILE
_DEFAULT_LOCAL_EVENTS_FILE = LOCAL_EVENTS_FILE
_DEFAULT_STRATEGY_DIR = STRATEGY_DIR
_DEFAULT_CUSTOM_STRATEGY_DIR = CUSTOM_STRATEGY_DIR


def register_facade_config_bridge(facade_module) -> None:
    """供 live_coach 薄门面注册自身模块引用，使旧测试对 live_coach.HUD_CONFIG_FILE 等变量的 monkeypatch 100% 透明生效。"""
    global _FACADE_BRIDGE
    _FACADE_BRIDGE = facade_module


def get_effective_hud_config_file() -> str:
    bridge = _FACADE_BRIDGE
    if bridge is not None:
        val = getattr(bridge, "HUD_CONFIG_FILE", _DEFAULT_HUD_CONFIG_FILE)
        if val != _DEFAULT_HUD_CONFIG_FILE:
            return val
        cfg_dir = getattr(bridge, "CONFIG_DIR", _DEFAULT_CONFIG_DIR)
        if cfg_dir != _DEFAULT_CONFIG_DIR:
            return os.path.join(cfg_dir, "hud_config.json")
    return HUD_CONFIG_FILE


def get_effective_events_file() -> str:
    bridge = _FACADE_BRIDGE
    if bridge is not None:
        val = getattr(bridge, "EVENTS_FILE", _DEFAULT_EVENTS_FILE)
        if val != _DEFAULT_EVENTS_FILE:
            return val
    return EVENTS_FILE


def _derive_sibling_local_events_file(events_file: str) -> str:
    stem, ext = os.path.splitext(events_file)
    if ext:
        return f"{stem}.local{ext}"
    return f"{events_file}.local.json"


def get_effective_local_events_file() -> str:
    bridge = _FACADE_BRIDGE
    if bridge is not None:
        val = getattr(bridge, "LOCAL_EVENTS_FILE", _DEFAULT_LOCAL_EVENTS_FILE)
        if val != _DEFAULT_LOCAL_EVENTS_FILE:
            return val
    if LOCAL_EVENTS_FILE != _DEFAULT_LOCAL_EVENTS_FILE:
        return LOCAL_EVENTS_FILE
    events_file = get_effective_events_file()
    if events_file != _DEFAULT_EVENTS_FILE:
        return _derive_sibling_local_events_file(events_file)
    return LOCAL_EVENTS_FILE


def get_effective_strategy_dir() -> str:
    bridge = _FACADE_BRIDGE
    if bridge is not None:
        val = getattr(bridge, "STRATEGY_DIR", _DEFAULT_STRATEGY_DIR)
        if val != _DEFAULT_STRATEGY_DIR:
            return val
    return STRATEGY_DIR


def get_effective_custom_strategy_dir() -> str:
    bridge = _FACADE_BRIDGE
    if bridge is not None:
        val = getattr(bridge, "CUSTOM_STRATEGY_DIR", _DEFAULT_CUSTOM_STRATEGY_DIR)
        if val != _DEFAULT_CUSTOM_STRATEGY_DIR:
            return val
    if CUSTOM_STRATEGY_DIR != _DEFAULT_CUSTOM_STRATEGY_DIR:
        return CUSTOM_STRATEGY_DIR
    return os.path.join(get_effective_strategy_dir(), "custom")


def get_effective_log_dir(interactive_on_missing: bool = False) -> str:
    global LOG_DIR
    bridge = _FACADE_BRIDGE
    if bridge is not None:
        val = getattr(bridge, "LOG_DIR", _DEFAULT_LOG_DIR)
        if val != _DEFAULT_LOG_DIR:
            return val
    if LOG_DIR and os.path.isdir(LOG_DIR):
        return LOG_DIR
    if interactive_on_missing:
        _, resolved = resolve_game_dirs(interactive_on_missing=True)
        if resolved:
            LOG_DIR = resolved
            if bridge is not None and getattr(bridge, "LOG_DIR", _DEFAULT_LOG_DIR) == _DEFAULT_LOG_DIR:
                setattr(bridge, "LOG_DIR", resolved)
            return resolved
    return LOG_DIR


class _SafeOutputStream:
    """防止后台守护化或关闭 Kitty 终端后 stdout/stderr 触发 EIO/BrokenPipeError 导致进程退出。"""

    def __init__(self, primary, fallback_path: str = HUD_FALLBACK_LOG):
        self._primary = primary
        self._fallback_path = fallback_path
        self._fallback_fp = None

    def _open_fallback(self):
        if self._fallback_fp is None:
            try:
                self._fallback_fp = open(self._fallback_path, "a", encoding="utf-8", buffering=1)
            except Exception:
                self._fallback_fp = False
        return self._fallback_fp if self._fallback_fp else None

    def write(self, s):
        if self._primary is not None:
            try:
                return self._primary.write(s)
            except (BrokenPipeError, OSError):
                self._primary = None
        fb = self._open_fallback()
        if fb is not None:
            try:
                return fb.write(s)
            except Exception:
                pass
        return len(s) if isinstance(s, str) else 0

    def flush(self):
        if self._primary is not None:
            try:
                self._primary.flush()
                return
            except (BrokenPipeError, OSError):
                self._primary = None
        fb = self._open_fallback()
        if fb is not None:
            try:
                fb.flush()
            except Exception:
                pass

    def __getattr__(self, name):
        return getattr(self._primary, name)


def _load_character_db() -> dict:
    return game_constants.load_characters_by_id(path=CHAR_DB_FILE)


CHARACTER_DB = _load_character_db()


STAT_NAMES = dict(game_constants.STAT_NAMES)


TRAIN_NAMES = {
    0: "💤休息",
    1: "1号·投射",
    2: "2号·弹跳",
    3: "3号·防守",
    4: "4号·体能",
    5: "5号·运控",
    6: "6号·意识",
}


# 精选高频球星卡/剧情事件精确选项说明（结合历史日志 effect_id 与实机文本）
KNOWN_EVENT_NOTES = {
    "100050": {
        "name": "免费会员",
        "options": {
            "1": "左【课余进行力量训练】👉 ⚡精力 +10",
            "2": "右【学习力量训练知识】👉 💚获得体能(104) +15~20",
        },
    },
    "400105": {
        "name": "理事长的神秘理疗",
        "options": {
            "1": "选项1 👉 ⚡精力 +10（100%稳健回体）",
            "2": "选项2 👉 🎲60%推荐属性+30 / 40%失败⚡精力-10",
            "3": "选项3 👉 🎲30%推荐属性+60 / 70%失败⚡精力-10",
        },
    },
    "5200093": {
        "name": "记者来访",
        "options": {
            "1": "选项1(左) 👉 常规属性/羁绊",
            "2": "选项2(右) 👉 投射/弹跳/体能属性加成（历史偏好 26:19）",
        },
    },
}


# 商店道具全量字典（基于全量历史日志 cs_buy_edu_item 实测效果、state_id 持续天数与游戏内真实名称归类）
STORE_ITEM_CATALOG = {
    # 0金白嫖类
    1151: {"name": "老板的赠礼", "cat": "free", "ps": 0, "tier": "T0", "desc": "🎁0金白嫖道具(必买)"},
    1152: {"name": "老板的赠礼+", "cat": "free", "ps": 0, "tier": "T0", "desc": "🎁0金白嫖道具(必买)"},
    # 体力恢复药水系列（⚠️ 实测铁律：1161/1162/1163 怪味饮料为 50% 概率赌狗药，成功回 +30/+60/+90 体，失败 +0 体！
    # 1001~1003/1141~1142/1201~1202 为 100% 必回体，其中 1201/1202 苦味饮料实测会倒扣属性，1141/1142 酸奶附带属性加成）
    1161: {"name": "怪味饮料", "cat": "stamina", "ps": 15, "max_ps": 30, "is_gamble": True, "tier": "T2", "desc": "🎲50%概率+30体/50%+0(期望+15体，20~25金赌狗饮)"},
    1162: {"name": "怪味饮料+", "cat": "stamina", "ps": 30, "max_ps": 60, "is_gamble": True, "tier": "T1", "desc": "🎲50%概率+60体/50%+0(期望+30体，35~40金赌狗饮)"},
    1163: {"name": "怪味饮料++", "cat": "stamina", "ps": 45, "max_ps": 90, "is_gamble": True, "tier": "T1", "desc": "🎲50%概率+90体/50%+0(期望+45体，45~50金赌狗饮)"},
    1201: {"name": "苦味饮料", "cat": "stamina", "ps": 80, "stat_delta": -10, "tier": "T1", "desc": "⚡精力+80但扣属性(55~60金高回体大药)"},
    1202: {"name": "苦味饮料+", "cat": "stamina", "ps": 100, "stat_delta": -15, "tier": "T1", "desc": "⚡精力+100但扣属性(90~100金满体大药)"},
    1001: {"name": "精力饮料", "cat": "stamina", "ps": 20, "tier": "T1", "desc": "⚡精力+20/瓶(25~30金)"},
    1002: {"name": "精力饮料+", "cat": "stamina", "ps": 45, "tier": "T1", "desc": "⚡精力+45(45~50金)"},
    1003: {"name": "精力饮料++", "cat": "stamina", "ps": 70, "tier": "T1", "desc": "⚡精力+70(65~70金)"},
    1141: {"name": "酸奶", "cat": "stamina", "ps": 60, "stat_delta": 10, "tier": "T1", "desc": "⚡精力+60+属性(95~100金)"},
    1142: {"name": "酸奶+", "cat": "stamina", "ps": 100, "stat_delta": 20, "tier": "T1", "desc": "⚡精力+100+属性(125~130金)"},
    # 支援卡/器材熟练度提升系列（实测仅增加全体未满器材 trammel，不会重洗当前回合合训站位）
    1113: {"name": "器材手册", "cat": "bond", "trammel_gain": 5, "ps": 0, "tier": "T2", "desc": "🔧全器材熟练度+5(75~80金，非多卡卡线省训勿买)"},
    1111: {"name": "器材手册+", "cat": "bond", "trammel_gain": 10, "ps": 0, "tier": "T1", "desc": "🔧全器材熟练度+10(95~100金)"},
    1112: {"name": "器材手册++", "cat": "bond", "trammel_gain": 15, "ps": 0, "tier": "T1", "desc": "🔧全器材熟练度+15(105~110金)"},
    # 队友全属性提升系列（大师课程：所有队友全属性 +5 / +10 / +20）
    1171: {"name": "大师课程", "cat": "teammate", "ps": 0, "tier": "T2", "desc": "👥所有队友全属性+5(60金)"},
    1172: {"name": "大师课程+", "cat": "teammate", "ps": 0, "tier": "T2", "desc": "👥所有队友全属性+10(100金)"},
    1173: {"name": "大师课程++", "cat": "teammate", "ps": 0, "tier": "T2", "desc": "👥所有队友全属性+20(130金)"},
    # 持续回合增益 Buff 系列（注意：N天按自然日含周末/比赛日倒计时，周二/周三买吃满训练，周五/周末买会空转浪费！）
    21010: {
        "name": "同心护符",
        "cat": "buff",
        "subcat": "teammate_emoji",
        "state_id": 420,
        "days": 5,
        "ps": 0,
        "tier": "T0",
        "desc": "🧧5天内全队友训练表情+5%加成(100金，周二/三买吃满3~4训)",
    },
    20010: {
        "name": "器材指导教程",
        "cat": "buff",
        "subcat": "equip_boost_ps",
        "state_id": 337,
        "crit_bonus_pct": 40,
        "days": 3,
        "ps": 0,
        "tier": "T0",
        "desc": "💿3天内器材/彩圈训练加成+40%·耗体+10%(95~100金)",
    },
    20020: {
        "name": "器材指导教程+",
        "cat": "buff",
        "subcat": "equip_boost_ps",
        "state_id": 337,
        "crit_bonus_pct": 40,
        "days": 4,
        "ps": 0,
        "tier": "T0",
        "desc": "💿4天内器材/彩圈训练加成+40%·耗体+10%(115~120金)",
    },
    1181: {
        "name": "器材指导书",
        "cat": "buff",
        "subcat": "equip_boost_free",
        "state_id": 301,
        "crit_bonus_pct": 20,
        "days": 3,
        "ps": 0,
        "tier": "T1",
        "desc": "📘3天内器材暴击加成+20%·不加耗体(100金)",
    },
    1182: {
        "name": "器材指导书+",
        "cat": "buff",
        "subcat": "equip_boost_free",
        "state_id": 302,
        "crit_bonus_pct": 30,
        "days": 4,
        "ps": 0,
        "tier": "T1",
        "desc": "📘4天内器材暴击加成+30%·不加耗体(130金)",
    },
    1191: {
        "name": "特训牛奶",
        "cat": "buff",
        "subcat": "ps_discount",
        "state_id": 303,
        "discount_pct": 40,
        "days": 3,
        "ps": 0,
        "tier": "T0",
        "desc": "🔥3天内训练耗体减免40%(50金，3训省~27体)",
    },
    1192: {
        "name": "特训牛奶+",
        "cat": "buff",
        "subcat": "ps_discount",
        "state_id": 304,
        "discount_pct": 60,
        "days": 4,
        "ps": 0,
        "tier": "T0",
        "desc": "🔥4天内训练耗体减免60%(60金，4训省~54体)",
    },
    1131: {
        "name": "神之庇佑",
        "cat": "buff",
        "subcat": "zero_fail",
        "state_id": 205,
        "days": 2,
        "ps": 0,
        "tier": "T1",
        "desc": "🔰2天内训练失败率锁0%(65~70金，仅低体强点大彩圈时买)",
    },
    1132: {
        "name": "神之庇佑+",
        "cat": "buff",
        "subcat": "zero_fail",
        "state_id": 205,
        "days": 3,
        "ps": 0,
        "tier": "T1",
        "desc": "🔰3天内训练失败率锁0%(95~100金，仅低体强点大彩圈时买)",
    },
    1133: {
        "name": "神之庇佑++",
        "cat": "buff",
        "subcat": "zero_fail",
        "state_id": 205,
        "days": 4,
        "ps": 0,
        "tier": "T1",
        "desc": "🔰4天内训练失败率锁0%(120金，仅低体强点大彩圈时买)",
    },
    1121: {
        "name": "大乐透",
        "cat": "gold",
        "orig_price": 60,
        "gold_min": 20,
        "gold_max": 200,
        "gold_ev": 110.0,
        "ps": 0,
        "tier": "T1",
        "desc": "💰随机获得20~200零用钱(原价60金，均值约110金)",
    },
    # 训练设施直升书系列
    13010: {"name": "1号投射设施书I", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 1, "rarity": "purple", "desc": "📈1号投射训练等级+1"},
    13020: {"name": "1号投射设施书II", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 1, "rarity": "gold", "desc": "📈1号投射训练等级+2"},
    14010: {"name": "2号弹跳设施书I", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 2, "rarity": "purple", "desc": "📈2号弹跳训练等级+1"},
    14020: {"name": "2号弹跳设施书II", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 2, "rarity": "gold", "desc": "📈2号弹跳训练等级+2"},
    15010: {"name": "3号防守设施书I", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 3, "rarity": "purple", "desc": "📈3号防守训练等级+1"},
    15020: {"name": "3号防守设施书II", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 3, "rarity": "gold", "desc": "📈3号防守训练等级+2"},
    16010: {"name": "4号体能设施书I", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 4, "rarity": "purple", "desc": "📈4号体能训练等级+1"},
    16020: {"name": "4号体能设施书II", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 4, "rarity": "gold", "desc": "📈4号体能训练等级+2"},
    17010: {"name": "5号运控设施书I", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 5, "rarity": "purple", "desc": "📈5号运控训练等级+1"},
    17020: {"name": "5号运控设施书II", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 5, "rarity": "gold", "desc": "📈5号运控训练等级+2"},
    18010: {"name": "6号意识设施书I", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 6, "rarity": "purple", "desc": "📈6号意识训练等级+1"},
    18020: {"name": "6号意识设施书II", "cat": "facility", "ps": 0, "tier": "T1", "train_idx": 6, "rarity": "gold", "desc": "📈6号意识训练等级+2"},
    # 六维属性直加秘籍与特调饮料系列（基础值均为 <1200 时的面板原值；单维 >=1200 时触发 is_property_discount 折半 //2，触及 property_max_tbl 硬截断归零）
    1021: {"name": "全能饮料", "cat": "stat", "mode": "all_6", "stat": 0, "per_stat": 3, "gain": 18, "tier": "T1", "rarity": "blue", "desc": "🍹全属性+3(六维共+18, 70金)"},
    1022: {"name": "全能饮料+", "cat": "stat", "mode": "all_6", "stat": 0, "per_stat": 6, "gain": 36, "tier": "T1", "rarity": "purple", "desc": "🍹全属性+6(六维共+36, 110金)"},
    1023: {"name": "全能饮料++", "cat": "stat", "mode": "all_6", "stat": 0, "per_stat": 10, "gain": 60, "tier": "T1", "rarity": "gold", "desc": "🍹全属性+10(六维共+60, 150金)"},
    1031: {"name": "双维特调饮", "cat": "stat", "mode": "rec_2", "stat": 0, "per_stat": 10, "gain": 20, "tier": "T1", "rarity": "blue", "desc": "🍹双属性各+10(共+20, 60金)"},
    1032: {"name": "双维特调饮+", "cat": "stat", "mode": "rec_2", "stat": 0, "per_stat": 20, "gain": 40, "tier": "T1", "rarity": "purple", "desc": "🍹双属性各+20(共+40, 100金)"},
    1033: {"name": "双维特调饮++", "cat": "stat", "mode": "rec_2", "stat": 0, "per_stat": 30, "gain": 60, "tier": "T1", "rarity": "gold", "desc": "🍹双属性各+30(共+60, 130金)"},
    1041: {"name": "随机属性饮", "cat": "stat", "mode": "rand_1", "stat": 0, "gain": 10, "tier": "T2", "rarity": "blue", "desc": "✨随机1个属性+10(30金)"},
    1042: {"name": "随机属性饮+", "cat": "stat", "mode": "rand_1", "stat": 0, "gain": 20, "tier": "T2", "rarity": "purple", "desc": "✨随机1个属性+20(50金)"},
    1043: {"name": "随机属性饮++", "cat": "stat", "mode": "rand_1", "stat": 0, "gain": 30, "tier": "T2", "rarity": "gold", "desc": "✨随机1个属性+30(60金)"},
    12031: {"name": "特调专属饮料", "cat": "stat", "mode": "rec_1", "stat": 0, "gain": 20, "tier": "T1", "rarity": "blue", "desc": "🍹随机1个推荐属性+20(60金)"},
    12032: {"name": "特调专属饮料+", "cat": "stat", "mode": "rec_1", "stat": 0, "gain": 40, "tier": "T1", "rarity": "purple", "desc": "🍹随机1个推荐属性+40(100金)"},
    12033: {"name": "特调专属饮料++", "cat": "stat", "mode": "rec_1", "stat": 0, "gain": 60, "tier": "T1", "rarity": "gold", "desc": "🍹随机1个推荐属性+60(130金)"},
    13031: {"name": "专属双维饮料", "cat": "stat", "mode": "rec_2", "stat": 0, "per_stat": 10, "gain": 20, "tier": "T1", "rarity": "blue", "desc": "🍹2个推荐属性各+10(共+20, 60金)"},
    13032: {"name": "专属双维饮料+", "cat": "stat", "mode": "rec_2", "stat": 0, "per_stat": 20, "gain": 40, "tier": "T1", "rarity": "purple", "desc": "🍹2个推荐属性各+20(共+40, 100金)"},
    13033: {"name": "专属双维饮料++", "cat": "stat", "mode": "rec_2", "stat": 0, "per_stat": 25, "gain": 50, "tier": "T1", "rarity": "gold", "desc": "🍹2个推荐属性各+25(共+50, 130金)"},
    1051: {"name": "投射秘籍", "cat": "stat", "mode": "single", "stat": 101, "gain": 20, "tier": "T2", "desc": "💪投射+20"},
    1052: {"name": "投射秘籍+", "cat": "stat", "mode": "single", "stat": 101, "gain": 40, "tier": "T2", "desc": "💪投射+40"},
    1053: {"name": "投射秘籍++", "cat": "stat", "mode": "single", "stat": 101, "gain": 60, "tier": "T2", "desc": "💪投射+60"},
    1061: {"name": "弹跳秘籍", "cat": "stat", "mode": "single", "stat": 102, "gain": 20, "tier": "T1", "desc": "💪弹跳+20"},
    1062: {"name": "弹跳秘籍+", "cat": "stat", "mode": "single", "stat": 102, "gain": 40, "tier": "T1", "desc": "💪弹跳+40"},
    1063: {"name": "弹跳秘籍++", "cat": "stat", "mode": "single", "stat": 102, "gain": 60, "tier": "T1", "desc": "💪弹跳+60"},
    1071: {"name": "防守秘籍", "cat": "stat", "mode": "single", "stat": 103, "gain": 20, "tier": "T1", "desc": "💪防守+20"},
    1072: {"name": "防守秘籍+", "cat": "stat", "mode": "single", "stat": 103, "gain": 40, "tier": "T1", "desc": "💪防守+40"},
    1073: {"name": "防守秘籍++", "cat": "stat", "mode": "single", "stat": 103, "gain": 60, "tier": "T1", "desc": "💪防守+60"},
    1081: {"name": "运控秘籍", "cat": "stat", "mode": "single", "stat": 105, "gain": 20, "tier": "T2", "desc": "💪运控+20"},
    1082: {"name": "运控秘籍+", "cat": "stat", "mode": "single", "stat": 105, "gain": 40, "tier": "T2", "desc": "💪运控+40"},
    1083: {"name": "运控秘籍++", "cat": "stat", "mode": "single", "stat": 105, "gain": 60, "tier": "T2", "desc": "💪运控+60"},
    1091: {"name": "体能秘籍", "cat": "stat", "mode": "single", "stat": 104, "gain": 20, "tier": "T1", "desc": "💪体能+20"},
    1092: {"name": "体能秘籍+", "cat": "stat", "mode": "single", "stat": 104, "gain": 40, "tier": "T1", "desc": "💪体能+40"},
    1093: {"name": "体能秘籍++", "cat": "stat", "mode": "single", "stat": 104, "gain": 60, "tier": "T1", "desc": "💪体能+60"},
    1101: {"name": "意识秘籍", "cat": "stat", "mode": "single", "stat": 106, "gain": 20, "tier": "T1", "desc": "💪意识+20"},
    1102: {"name": "意识秘籍+", "cat": "stat", "mode": "single", "stat": 106, "gain": 40, "tier": "T1", "desc": "💪意识+40"},
    1103: {"name": "意识秘籍++", "cat": "stat", "mode": "single", "stat": 106, "gain": 60, "tier": "T1", "desc": "💪意识+60"},
    22010: {"name": "投射小补给", "cat": "stat", "mode": "single", "stat": 101, "gain": 10, "tier": "T2", "rarity": "blue", "desc": "💪投射+10"},
    22011: {"name": "投射中补给", "cat": "stat", "mode": "single", "stat": 101, "gain": 20, "tier": "T2", "rarity": "purple", "desc": "💪投射+20"},
    22012: {"name": "投射大补给", "cat": "stat", "mode": "single", "stat": 101, "gain": 30, "tier": "T2", "rarity": "gold", "desc": "💪投射+30"},
    22020: {"name": "弹跳小补给", "cat": "stat", "mode": "single", "stat": 102, "gain": 10, "tier": "T1", "rarity": "blue", "desc": "💪弹跳+10"},
    22021: {"name": "弹跳中补给", "cat": "stat", "mode": "single", "stat": 102, "gain": 20, "tier": "T1", "rarity": "purple", "desc": "💪弹跳+20"},
    22022: {"name": "弹跳大补给", "cat": "stat", "mode": "single", "stat": 102, "gain": 30, "tier": "T1", "rarity": "gold", "desc": "💪弹跳+30"},
    22030: {"name": "防守小补给", "cat": "stat", "mode": "single", "stat": 103, "gain": 10, "tier": "T1", "rarity": "blue", "desc": "💪防守+10"},
    22031: {"name": "防守中补给", "cat": "stat", "mode": "single", "stat": 103, "gain": 20, "tier": "T1", "rarity": "purple", "desc": "💪防守+20"},
    22032: {"name": "防守大补给", "cat": "stat", "mode": "single", "stat": 103, "gain": 30, "tier": "T1", "rarity": "gold", "desc": "💪防守+30"},
    22040: {"name": "运控小补给", "cat": "stat", "mode": "single", "stat": 105, "gain": 10, "tier": "T2", "rarity": "blue", "desc": "💪运控+10"},
    22041: {"name": "运控中补给", "cat": "stat", "mode": "single", "stat": 105, "gain": 20, "tier": "T2", "rarity": "purple", "desc": "💪运控+20"},
    22042: {"name": "运控大补给", "cat": "stat", "mode": "single", "stat": 105, "gain": 30, "tier": "T2", "rarity": "gold", "desc": "💪运控+30"},
    22050: {"name": "体能小补给", "cat": "stat", "mode": "single", "stat": 104, "gain": 10, "tier": "T1", "rarity": "blue", "desc": "💪体能+10"},
    22051: {"name": "体能中补给", "cat": "stat", "mode": "single", "stat": 104, "gain": 20, "tier": "T1", "rarity": "purple", "desc": "💪体能+20"},
    22052: {"name": "体能大补给", "cat": "stat", "mode": "single", "stat": 104, "gain": 30, "tier": "T1", "rarity": "gold", "desc": "💪体能+30"},
    22060: {"name": "意识小补给", "cat": "stat", "mode": "single", "stat": 106, "gain": 10, "tier": "T1", "rarity": "blue", "desc": "💪意识+10"},
    22061: {"name": "意识中补给", "cat": "stat", "mode": "single", "stat": 106, "gain": 20, "tier": "T1", "rarity": "purple", "desc": "💪意识+20"},
    22062: {"name": "意识大补给", "cat": "stat", "mode": "single", "stat": 106, "gain": 30, "tier": "T1", "rarity": "gold", "desc": "💪意识+30"},
}


STAT_NAME_TO_ID = {v: k for k, v in STAT_NAMES.items()}


def get_char_rec_stats(state: dict) -> list[int]:
    """获取当前育成主角的 2 项推荐属性 ID (101..106)，用于计算『特调专属饮料(12031~12033)』与『专属双维饮料(13031~13033)』的真实命中属性。"""
    mcid = int(state.get("main_char_id", 0) or 0)
    rec_names = CHARACTER_DB.get(mcid, {}).get("recommend_base_attr", [])
    rec_ids = [STAT_NAME_TO_ID[nm] for nm in rec_names if nm in STAT_NAME_TO_ID]
    if len(rec_ids) >= 2:
        return rec_ids[:2]
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    ranked = sorted(range(101, 107), key=lambda k: (prop_max.get(k, 1600), props.get(k, 200)), reverse=True)
    for k in ranked:
        if k not in rec_ids:
            rec_ids.append(k)
        if len(rec_ids) == 2:
            break
    return rec_ids


FIXED_STAT_BASE_W = {101: 1.00, 102: 1.00, 103: 1.00, 104: 1.00, 105: 1.00, 106: 1.00}


DEFAULT_FOCUS_STAT = 101


DEFAULT_FOCUS_BONUS = 1.35


_ACTIVE_FOCUS_CFG = {
    "stat": None,
    "bonus": DEFAULT_FOCUS_BONUS,
    "last_stat": DEFAULT_FOCUS_STAT,
}


_ACTIVE_FOCUS_SOURCE_SIG: Optional[tuple[str, Optional[tuple[int, int]], int]] = None


_EQUIP_PREF_STAT_CACHE: Optional[dict[int, int]] = None
_EQUIP_PREF_STAT_BY_NAME_CACHE: Optional[dict[str, int]] = None
# 已实机验真擅长属性的新器材静态兜底（36004 瓶中青芽已正式入表 equipment_guide_db.json，保留供缺表测试环境兜底）
_VERIFIED_EXTRA_EQUIP_PREF_BY_ID: dict[int, int] = {
    36004: 102,  # 瓶中青芽（实机截图+12-26 日志 36004010 实锤：SSR 弹跳）
}
_VERIFIED_EXTRA_EQUIP_PREF_BY_NAME: dict[str, int] = {
    "瓶中青芽": 102,
}


FOCUS_STAT_ALIASES = {
    "101": 101, "投射": 101, "投": 101, "shoot": 101, "shooting": 101, "ts": 101,
    "102": 102, "弹跳": 102, "弹": 102, "jump": 102, "tt": 102,
    "103": 103, "防守": 103, "防": 103, "def": 103, "defense": 103, "fs": 103,
    "104": 104, "体能": 104, "体": 104, "sta": 104, "stamina": 104, "tn": 104,
    "105": 105, "运控": 105, "运": 105, "ctrl": 105, "dribble": 105, "yk": 105,
    "106": 106, "意识": 106, "意": 106, "iq": 106, "sense": 106, "ys": 106,
}


def _normalize_focus_dict(raw_focus) -> dict:
    """规范化专项偏科配置：{stat: int|None, bonus: float, last_stat: int}。"""
    stat_val = None
    bonus_val = DEFAULT_FOCUS_BONUS
    last_stat_val = DEFAULT_FOCUS_STAT
    if isinstance(raw_focus, dict):
        rs = raw_focus.get("stat")
        if rs is not None and str(rs).strip() != "":
            try:
                si = int(rs)
                if 101 <= si <= 106:
                    stat_val = si
            except Exception:
                pass
        rl = raw_focus.get("last_stat")
        if rl is not None:
            try:
                li = int(rl)
                if 101 <= li <= 106:
                    last_stat_val = li
            except Exception:
                pass
        if stat_val is not None:
            last_stat_val = stat_val
        rb = raw_focus.get("bonus")
        if rb is not None:
            try:
                bf = float(rb)
                if 1.05 <= bf <= 2.00:
                    bonus_val = round(bf, 2)
            except Exception:
                pass
    return {"stat": stat_val, "bonus": bonus_val, "last_stat": last_stat_val}


SHOP_BUFF_STATE_META = {
    420: {"icon": "🧧", "name": "同心护符", "short": "🧧同心"},
    337: {"icon": "💿", "name": "器材指导教程", "short": "💿教程"},
    301: {"icon": "📘", "name": "指导书", "short": "📘指导"},
    302: {"icon": "📘", "name": "指导书+", "short": "📘指导+"},
    303: {"icon": "🔥", "name": "特训牛奶", "short": "🔥牛奶"},
    304: {"icon": "🔥", "name": "特训牛奶+", "short": "🔥牛奶+"},
    205: {"icon": "🔰", "name": "必定成功", "short": "🔰0失败"},
}


# 6号建筑·扭蛋机 (UI_Panel_Education_Travel_Gashapon) 奖池评分与效果字典
GASHAPON_CFG_NOTES = {
    # 0~20金 新手/特惠福利扭蛋
    20003: {"score": 98, "tag": "🌟T0特惠神蛋(弹跳+20/体能+20+全训主属性+2)", "short": "🌟T0特惠神蛋"},
    20002: {"score": 95, "tag": "🌟T0特惠扭蛋(10金高性价比)", "short": "🌟10金特惠蛋"},
    20001: {"score": 95, "tag": "🎁0金福利扭蛋", "short": "🎁0金福利蛋"},
    20013: {"score": 95, "tag": "🎁0金福利扭蛋", "short": "🎁0金扭蛋"},
    20022: {"score": 95, "tag": "🎁0金福利扭蛋", "short": "🎁0金扭蛋"},
    # 120金 彩蛋系列（严格区分：82读笔记T0神蛋 vs 113~118六维定向+100彩蛋 vs 76随机换位置主控0属性）
    82:  {"score": 98, "tag": "📜直接计算一次笔记(120金T0真神彩蛋)", "short": "📜计算一次笔记"},
    76:  {"score": 25, "tag": "🔄球员位置(随机得1新位置+队友大涨·主控0属性)", "short": "🔄随机换位置(主控0属性)"},
    113: {"score": 88, "stat": 101, "gain": 100, "orig_price": 120, "tag": "🌈投射彩蛋(投射+100+队友大涨)", "short": "🌈投射+100彩蛋"},
    114: {"score": 92, "stat": 102, "gain": 100, "orig_price": 120, "tag": "🌈弹跳彩蛋(弹跳+100+队友大涨)", "short": "🌈弹跳+100彩蛋"},
    115: {"score": 90, "stat": 103, "gain": 100, "orig_price": 120, "tag": "🌈防守彩蛋(防守+100+队友大涨)", "short": "🌈防守+100彩蛋"},
    116: {"score": 86, "stat": 104, "gain": 100, "orig_price": 120, "tag": "🌈体能彩蛋(体能+100+队友大涨)", "short": "🌈体能+100彩蛋"},
    117: {"score": 86, "stat": 105, "gain": 100, "orig_price": 120, "tag": "🌈运控彩蛋(运控+100+队友大涨)", "short": "🌈运控+100彩蛋"},
    118: {"score": 91, "stat": 106, "gain": 100, "orig_price": 120, "tag": "🌈意识彩蛋(意识+100+队友大涨)", "short": "🌈意识+100彩蛋"},
    # 精力与持续回体系列（107当场满体+上限+10；22/23/24实机20/20样本实锤：当场立刻回40/60/90体 + 挂state:306/307/308持续5天每日结束回10/20/30体）
    107: {"score": 92, "tag": "⚡T0破限满体蛋(体力上限+10且当场回满)", "short": "⚡满体+上限10", "ps_gain": 95},
    24:  {"score": 88, "tag": "⚡立回90体+5天日回30体(state:308)", "short": "⚡立回90+日回30", "ps_gain": 90, "daily_ps": 30},
    23:  {"score": 84, "tag": "⚡立回60体+5天日回20体(state:307)", "short": "⚡立回60+日回20", "ps_gain": 60, "daily_ps": 20},
    22:  {"score": 80, "tag": "⚡立回40体+5天日回10体(state:306)", "short": "⚡立回40+日回10", "ps_gain": 40, "daily_ps": 10},
    # 周六零用钱补助系列（58/59/60 -> state:322/323/492，游戏真名「额外零用钱/+/++」，越早买返钱越多，末周买0收益）
    60:  {"score": 90, "sat_gold": 110, "tag": "💰额外零用钱++(后续每周六+110金)", "short": "💰每周六+110金"},
    59:  {"score": 82, "sat_gold": 80,  "tag": "💰额外零用钱+(后续每周六+80金)", "short": "💰每周六+80金"},
    58:  {"score": 70, "sat_gold": 40,  "tag": "💰额外零用钱(后续每周六+40金)", "short": "💰每周六+40金"},
    # 器材熟练度与永久训练乘区系列（2026-12-01 实机日志核验：#99/#100 仅随机将 1/2 件未满器材拉满 100 熟，不挂载全训主属性+2状态）
    100: {"score": 88, "tag": "🔥熟练度暴涨+(随机2件未满器材直满100)", "short": "🔥熟练度暴涨+"},
    99:  {"score": 82, "tag": "🔥熟练度暴涨(随机1件未满器材直满100)", "short": "🔥熟练度暴涨"},
    30:  {"score": 90, "tag": "🔥器材暴击++(永久器材暴击+20%+队友大涨)", "short": "🔥器材暴击++"},
    29:  {"score": 80, "tag": "🔥器材暴击+(永久器材暴击+10%+队友中涨)", "short": "🔥器材暴击+"},
    28:  {"score": 68, "tag": "🔥器材暴击(永久器材暴击+5%+队友小涨)", "short": "🔥器材暴击"},
    33:  {"score": 88, "tag": "💪训练增强++(永久每训+3主属性+队友大涨)", "short": "💪训练增强++"},
    32:  {"score": 76, "tag": "💪训练增强+(永久每训+2主属性+队友中涨)", "short": "💪训练增强+"},
    31:  {"score": 58, "tag": "💪训练增强(永久每训+1主属性+队友小涨)", "short": "💪训练增强"},
    # 延迟满足（游戏真名）与小游戏强化
    98:  {"score": 90, "tag": "⏳延迟满足+(5天后全队全属性+20)", "short": "⏳5天全维+20"},
    97:  {"score": 84, "tag": "⏳延迟满足(5天后全队全属性+13)", "short": "⏳5天全维+13"},
    95:  {"score": 71, "tag": "🎮小游戏强化(后续每次小游戏+20体能)", "short": "🎮小游戏+20体能"},
    96:  {"score": 78, "tag": "🎮小游戏强化+(后续每次小游戏+30体能)", "short": "🎮小游戏+30体能"},
    # 训练设施等级提升 + 对应属性直加系列（40~45蓝档Lv+1/+20；46~51紫档Lv+2/+30；52~57金档Lv+3/+40，日志11_06实测核验）
    52:  {"score": 84, "stat": 101, "gain": 40, "foc_idx": 1, "foc_up": 3, "tag": "📈投射升级包++(1号Lv+3&投射+40)", "short": "📈1号投射Lv+3&+40"},
    53:  {"score": 88, "stat": 102, "gain": 40, "foc_idx": 2, "foc_up": 3, "tag": "📈弹跳升级包++(2号Lv+3&弹跳+40)", "short": "📈2号弹跳Lv+3&+40"},
    54:  {"score": 86, "stat": 103, "gain": 40, "foc_idx": 3, "foc_up": 3, "tag": "📈防守升级包++(3号Lv+3&防守+40)", "short": "📈3号防守Lv+3&+40"},
    55:  {"score": 83, "stat": 104, "gain": 40, "foc_idx": 4, "foc_up": 3, "tag": "📈体能升级包++(4号Lv+3&体能+40)", "short": "📈4号体能Lv+3&+40"},
    56:  {"score": 82, "stat": 105, "gain": 40, "foc_idx": 5, "foc_up": 3, "tag": "📈运控升级包++(5号Lv+3&运控+40)", "short": "📈5号运控Lv+3&+40"},
    57:  {"score": 87, "stat": 106, "gain": 40, "foc_idx": 6, "foc_up": 3, "tag": "📈意识升级包++(6号Lv+3&意识+40)", "short": "📈6号意识Lv+3&+40"},
    46:  {"score": 74, "stat": 101, "gain": 30, "foc_idx": 1, "foc_up": 2, "tag": "📈投射升级包+(1号Lv+2&投射+30)", "short": "📈1号投射Lv+2&+30"},
    47:  {"score": 77, "stat": 102, "gain": 30, "foc_idx": 2, "foc_up": 2, "tag": "📈弹跳升级包+(2号Lv+2&弹跳+30)", "short": "📈2号弹跳Lv+2&+30"},
    48:  {"score": 76, "stat": 103, "gain": 30, "foc_idx": 3, "foc_up": 2, "tag": "📈防守升级包+(3号Lv+2&防守+30)", "short": "📈3号防守Lv+2&+30"},
    49:  {"score": 74, "stat": 104, "gain": 30, "foc_idx": 4, "foc_up": 2, "tag": "📈体能升级包+(4号Lv+2&体能+30)", "short": "📈4号体能Lv+2&+30"},
    50:  {"score": 73, "stat": 105, "gain": 30, "foc_idx": 5, "foc_up": 2, "tag": "📈运控升级包+(5号Lv+2&运控+30)", "short": "📈5号运控Lv+2&+30"},
    51:  {"score": 76, "stat": 106, "gain": 30, "foc_idx": 6, "foc_up": 2, "tag": "📈意识升级包+(6号Lv+2&意识+30)", "short": "📈6号意识Lv+2&+30"},
    40:  {"score": 65, "stat": 101, "gain": 20, "foc_idx": 1, "foc_up": 1, "tag": "📈投射升级包(1号Lv+1&投射+20)", "short": "📈1号投射Lv+1&+20"},
    41:  {"score": 68, "stat": 102, "gain": 20, "foc_idx": 2, "foc_up": 1, "tag": "📈弹跳升级包(2号Lv+1&弹跳+20)", "short": "📈2号弹跳Lv+1&+20"},
    42:  {"score": 67, "stat": 103, "gain": 20, "foc_idx": 3, "foc_up": 1, "tag": "📈防守升级包(3号Lv+1&防守+20)", "short": "📈3号防守Lv+1&+20"},
    43:  {"score": 65, "stat": 104, "gain": 20, "foc_idx": 4, "foc_up": 1, "tag": "📈体能升级包(4号Lv+1&体能+20)", "short": "📈4号体能Lv+1&+20"},
    44:  {"score": 64, "stat": 105, "gain": 20, "foc_idx": 5, "foc_up": 1, "tag": "📈运控升级包(5号Lv+1&运控+20)", "short": "📈5号运控Lv+1&+20"},
    45:  {"score": 67, "stat": 106, "gain": 20, "foc_idx": 6, "foc_up": 1, "tag": "📈意识升级包(6号Lv+1&意识+20)", "short": "📈6号意识Lv+1&+20"},
    # 六维单属性直加与高爆发锁训系列（场外满级实测：16~21金档+72；10~15紫档+48；4~9蓝档+30；106金档随机单维+80；104/105为+250但封锁后续训练获取）
    106: {"score": 82, "stat": 0,   "gain": 80,  "orig_price": 100, "tag": "✨随机单属性+80(100金)", "short": "✨随机单维+80"},
    105: {"score": 84, "stat": 103, "gain": 250, "lock_train_stat": 103, "orig_price": 100, "tag": "⚡防守暴涨(防守+250但主力不再能从训练获得防守+队友大涨)", "short": "⚡防守+250(锁训)"},
    # 雪原剧本实锤下调版锁训暴涨（2026-12-25 00:10 实机截图实锤 30057 防守暴涨由旧版+250下调为+200，严保旧剧本 105=+250 零漂移）
    30057: {"score": 82, "stat": 103, "gain": 200, "lock_train_stat": 103, "orig_price": 100, "tag": "⚡防守暴涨(雪原防守+200但主力不再能从训练获得防守+队友大涨)", "short": "⚡防守+200(锁训)"},
    104: {"score": 84, "stat": 106, "gain": 250, "lock_train_stat": 106, "orig_price": 100, "tag": "⚡意识暴涨(意识+250但主力不再能从训练获得意识+队友大涨)", "short": "⚡意识+250(锁训)"},
    16:  {"score": 80, "stat": 101, "gain": 72, "orig_price": 100, "tag": "✨投射大幅提升(投射+72)", "short": "✨投射+72"},
    17:  {"score": 84, "stat": 102, "gain": 72, "orig_price": 100, "tag": "✨弹跳大幅提升(弹跳+72)", "short": "✨弹跳+72"},
    18:  {"score": 82, "stat": 103, "gain": 72, "orig_price": 100, "tag": "✨防守大幅提升(防守+72)", "short": "✨防守+72"},
    19:  {"score": 81, "stat": 104, "gain": 72, "orig_price": 100, "tag": "✨体能大幅提升(体能+72)", "short": "✨体能+72"},
    20:  {"score": 79, "stat": 105, "gain": 72, "orig_price": 100, "tag": "✨运控大幅提升(运控+72)", "short": "✨运控+72"},
    21:  {"score": 83, "stat": 106, "gain": 72, "orig_price": 100, "tag": "✨意识大幅提升(意识+72)", "short": "✨意识+72"},
    10:  {"score": 72, "stat": 101, "gain": 48, "orig_price": 80,  "tag": "🟣投射中幅提升(投射+48)", "short": "🟣投射+48"},
    11:  {"score": 75, "stat": 102, "gain": 48, "orig_price": 80,  "tag": "🟣弹跳中幅提升(弹跳+48)", "short": "🟣弹跳+48"},
    12:  {"score": 74, "stat": 103, "gain": 48, "orig_price": 80,  "tag": "🟣防守中幅提升(防守+48)", "short": "🟣防守+48"},
    13:  {"score": 73, "stat": 104, "gain": 48, "orig_price": 80,  "tag": "🟣体能中幅提升(体能+48)", "short": "🟣体能+48"},
    14:  {"score": 72, "stat": 105, "gain": 48, "orig_price": 80,  "tag": "🟣运控中幅提升(运控+48)", "short": "🟣运控+48"},
    15:  {"score": 74, "stat": 106, "gain": 48, "orig_price": 80,  "tag": "🟣意识中幅提升(意识+48)", "short": "🟣意识+48"},
    4:   {"score": 62, "stat": 101, "gain": 30, "orig_price": 60,  "tag": "🔵投射增加(投射+30)", "short": "🔵投射+30"},
    5:   {"score": 65, "stat": 102, "gain": 30, "orig_price": 60,  "tag": "🔵弹跳增加(弹跳+30)", "short": "🔵弹跳+30"},
    6:   {"score": 64, "stat": 103, "gain": 30, "orig_price": 60,  "tag": "🔵防守增加(防守+30)", "short": "🔵防守+30"},
    7:   {"score": 63, "stat": 104, "gain": 30, "orig_price": 60,  "tag": "🔵体能增加(体能+30)", "short": "🔵体能+30"},
    8:   {"score": 62, "stat": 105, "gain": 30, "orig_price": 60,  "tag": "🔵运控增加(运控+30)", "short": "🔵运控+30"},
    9:   {"score": 64, "stat": 106, "gain": 30, "orig_price": 60,  "tag": "🔵意识增加(意识+30)", "short": "🔵意识+30"},
    1:   {"score": 60, "stat": 0,   "gain": 24, "orig_price": 60,  "tag": "🔵全属性增加(主力全属性+4)", "short": "🔵全维+24"},
    2:   {"score": 68, "stat": 0,   "gain": 36, "orig_price": 80,  "tag": "🟣全属性增加+(主力全属性+6)", "short": "🟣全维+36"},
    3:   {"score": 74, "stat": 0,   "gain": 60, "orig_price": 100, "tag": "✨全属性增加++(主力全属性+10+队友大涨)", "short": "✨全维+60"},
    25:  {"score": 68, "trammel_gain": 30, "trammel_rand_n": 1, "tag": "🔥器材熟练度(随机1件器材熟练度+30)", "short": "🔥随机1器材熟练+30"},
    26:  {"score": 76, "trammel_gain": 30, "trammel_rand_n": 2, "tag": "🔥器材熟练度+(随机2件器材熟练度+30)", "short": "🔥随机2器材熟练+30"},
    27:  {"score": 92, "trammel_all": 30, "tag": "🔥器材熟练度++(全器材熟练度+30)", "short": "🔥全器材熟练+30"},
    # 消耗所有精力专注系列（2026-12-11 日志 trans_id_list={112, 1112} + 实机截图实锤：原版108~112耗光全部精力换单维+48；增强款1108~1112【不需消耗所有精力】直接免耗体白嫖+48！）
    108: {"score": 42, "stat": 101, "gain": 48, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️投射专注(消耗所有精力·投射+48)", "short": "⚠️耗光体·投射+48"},
    109: {"score": 42, "stat": 102, "gain": 48, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️弹跳专注(消耗所有精力·弹跳+48)", "short": "⚠️耗光体·弹跳+48"},
    110: {"score": 42, "stat": 103, "gain": 48, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️防守专注(消耗所有精力·防守+48)", "short": "⚠️耗光体·防守+48"},
    111: {"score": 42, "stat": 104, "gain": 48, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️体能专注(消耗所有精力·体能+48)", "short": "⚠️耗光体·体能+48"},
    112: {"score": 42, "stat": 105, "gain": 48, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️运控专注(消耗所有精力·运控+48)", "short": "⚠️耗光体·运控+48"},
    # 带负面代价的特训/惩罚类扭蛋（2026-12-11 实机截图实锤：1119~1124「精力转换-X」消耗所有精力换 X 训练等级+2，增强款 11190~11240 免耗体；1125~1127「推荐属性」定向加主力两项推荐属性；10151永久打工收益-60）
    1119: {"score": 45, "foc_idx": 1, "foc_up": 2, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️精力转换-投射(消耗所有精力·1号投射Lv+2)", "short": "⚠️耗光体·1号投射Lv+2"},
    1120: {"score": 45, "foc_idx": 2, "foc_up": 2, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️精力转换-弹跳(消耗所有精力·2号弹跳Lv+2)", "short": "⚠️耗光体·2号弹跳Lv+2"},
    1121: {"score": 45, "foc_idx": 3, "foc_up": 2, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️精力转换-防守(消耗所有精力·3号防守Lv+2)", "short": "⚠️耗光体·3号防守Lv+2"},
    1122: {"score": 45, "foc_idx": 4, "foc_up": 2, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️精力转换-体能(消耗所有精力·4号体能Lv+2)", "short": "⚠️耗光体·4号体能Lv+2"},
    1123: {"score": 45, "foc_idx": 5, "foc_up": 2, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️精力转换-运控(消耗所有精力·5号运控Lv+2)", "short": "⚠️耗光体·5号运控Lv+2"},
    1124: {"score": 45, "foc_idx": 6, "foc_up": 2, "drain_all_ps": True, "orig_price": 60, "tag": "⚠️精力转换-意识(消耗所有精力·6号意识Lv+2)", "short": "⚠️耗光体·6号意识Lv+2"},
    1125: {"score": 56, "stat": 0, "gain": 30, "rec_two_stats": True, "orig_price": 60, "tag": "🔵推荐属性(主力两项推荐属性各+15)", "short": "🔵双推各+15"},
    1126: {"score": 66, "stat": 0, "gain": 48, "rec_two_stats": True, "orig_price": 80, "tag": "🟣推荐属性+(主力两项推荐属性各+24)", "short": "🟣双推各+24"},
    1127: {"score": 76, "stat": 0, "gain": 72, "rec_two_stats": True, "orig_price": 100, "tag": "✨推荐属性++(主力两项推荐属性各+36)", "short": "✨双推各+36"},
    10143: {"score": 78, "stat": 106, "gain": 100, "lock_train_stat": 106, "lock_train_days": 7, "orig_price": 100, "tag": "⚡意识猛增(意识+100但接下来1周不再能从训练获得意识+队友大涨)", "short": "⚡意识+100(锁1周)"},
    10144: {"score": 78, "stat": 103, "gain": 100, "lock_train_stat": 103, "lock_train_days": 7, "orig_price": 100, "tag": "⚡防守猛增(防守+100但接下来1周不再能从训练获得防守+队友大涨)", "short": "⚡防守+100(锁1周)"},
    10151: {"score": 40, "instant_gold": 300, "tag": "💰预支300金+永久打工金币-60(state:447)", "short": "💰得300金(打工-60)"},
    # 雪原剧本专属新扭蛋（实机截图 + 实买日志双证）
    # 30303 冰湖冬钓++：2027-01-01 实机截图 + R42 实买结算日志实锤（随机1项推荐属性 +36~128，期望82，吃金蛋PPA，队友全维+16）
    30303: {
        "score": 80,
        "stat": 0,
        "gain": 82,
        "gain_min": 36,
        "gain_max": 128,
        "rec_one_stat": True,
        "orig_price": 100,
        "tag": "✨冰湖冬钓++(随机1项推荐属性+36~128·期望+82+队友大幅)",
        "short": "✨随机1推+36~128",
    },
    30307: {
        "score": 68,
        "stat": 0,
        "stats": (104, 106),
        "gain": 120,
        "ps_cap_delta": -15,
        "orig_price": 80,
        "tag": "🟣以寒淬骨(主力体能/意识各+60·本局精力上限-15+队友中幅)",
        "short": "🟣体意+60(上限-15)",
    },
    # 30311 高端购物：2027-01-01 Issue #72 实机截图 + 同局日志双证（紫80金；升阶 {30311,30323,30335}）
    30311: {
        "score": 45,
        "stat": 0,
        "gain": 0,
        "gasha_high_tier_prob_pct": 5,
        "gasha_price_add": 15,
        "orig_price": 80,
        "tag": "🟣高端购物(步行街金/彩扭蛋概率+5%·扭蛋价格+15+队友中幅)",
        "short": "🟣金彩率+5%(蛋价+15)",
    },
    30901: {
        "score": 84,
        "stat": 0,
        "gain": 156,
        "rec_two_stats": True,
        "ps_gain": -40,
        "train_ps_cost_pct": 10,
        "train_ps_cost_turns": 4,
        "orig_price": 120,
        "tag": "🌈极光献祭(两项推荐属性各+78·立刻扣40精力·4回合训耗+10%+队友巨幅)",
        "short": "🌈极光献祭·双推+78(-40体)",
    },
}


# 3号建筑·电玩小游戏 (edu_mini_games_state_data) 全量配置字典（场外升级后自动结算必拿满额：简单60/普通70/困难100/特级全维各+25共150）
MINIGAME_CFG_CATALOG = {
    1:  {"stat": 101, "tier": "简单", "range": "60",        "base_gain": 60,  "orig_price": 60,  "short": "投射·简单"},
    2:  {"stat": 101, "tier": "普通", "range": "70",        "base_gain": 70,  "orig_price": 80,  "short": "投射·普通"},
    3:  {"stat": 101, "tier": "困难", "range": "100",       "base_gain": 100, "orig_price": 100, "short": "投射·困难"},
    4:  {"stat": 0,   "tier": "特级", "range": "全维+25",   "base_gain": 150, "orig_price": 150, "short": "🌟全维·特级"},
    7:  {"stat": 102, "tier": "简单", "range": "60",        "base_gain": 60,  "orig_price": 60,  "short": "弹跳·简单"},
    8:  {"stat": 102, "tier": "普通", "range": "70",        "base_gain": 70,  "orig_price": 80,  "short": "弹跳·普通"},
    9:  {"stat": 102, "tier": "困难", "range": "100",       "base_gain": 100, "orig_price": 100, "short": "弹跳·困难"},
    10: {"stat": 103, "tier": "简单", "range": "60",        "base_gain": 60,  "orig_price": 60,  "short": "防守·简单"},
    11: {"stat": 103, "tier": "普通", "range": "70",        "base_gain": 70,  "orig_price": 80,  "short": "防守·普通"},
    12: {"stat": 103, "tier": "困难", "range": "100",       "base_gain": 100, "orig_price": 100, "short": "防守·困难"},
    15: {"stat": 104, "tier": "困难", "range": "100",       "base_gain": 100, "orig_price": 100, "short": "体能·困难"},
    18: {"stat": 105, "tier": "困难", "range": "100",       "base_gain": 100, "orig_price": 100, "short": "运控·困难"},
    19: {"stat": 106, "tier": "简单", "range": "60",        "base_gain": 60,  "orig_price": 60,  "short": "意识·简单"},
    20: {"stat": 106, "tier": "普通", "range": "70",        "base_gain": 70,  "orig_price": 80,  "short": "意识·普通"},
    21: {"stat": 106, "tier": "困难", "range": "100",       "base_gain": 100, "orig_price": 100, "short": "意识·困难"},
    31: {"stat": 104, "tier": "简单", "range": "60",        "base_gain": 60,  "orig_price": 60,  "short": "体能·简单"},
    32: {"stat": 104, "tier": "普通", "range": "70",        "base_gain": 70,  "orig_price": 80,  "short": "体能·普通"},
    33: {"stat": 104, "tier": "困难", "range": "100",       "base_gain": 100, "orig_price": 100, "short": "体能·困难"},
    34: {"stat": 105, "tier": "简单", "range": "60",        "base_gain": 60,  "orig_price": 60,  "short": "运控·简单"},
    35: {"stat": 105, "tier": "普通", "range": "70",        "base_gain": 70,  "orig_price": 80,  "short": "运控·普通"},
    36: {"stat": 105, "tier": "困难", "range": "100",       "base_gain": 100, "orig_price": 100, "short": "运控·困难"},
}


STRATEGY_CATALOG: dict[str, dict] = {
    "auto": {
        "key": "auto",
        "archetype": "auto",
        "label": "自适应（按阵容自动切换）",
        "short_label": "自适应",
        "experimental": False,
    },
    "training_flow": {
        "key": "training_flow",
        "archetype": "training",
        "label": "训练流（均衡 · 已实测）",
        "short_label": "训练流",
        "experimental": False,
    },
    "store_flow": {
        "key": "store_flow",
        "archetype": "store",
        "label": "商店流（已实测）",
        "short_label": "商店流",
        "experimental": False,
    },
    "gacha_flow": {
        "key": "gacha_flow",
        "archetype": "gacha",
        "label": "扭蛋流（实验版）",
        "short_label": "扭蛋流",
        "experimental": True,
    },
    "minigame_flow": {
        "key": "minigame_flow",
        "archetype": "minigame",
        "label": "小游戏流（实验版）",
        "short_label": "小游戏流",
        "experimental": True,
    },
}

STRATEGY_OPTIONS: list[tuple[str, str]] = [
    (k, meta["label"]) for k, meta in STRATEGY_CATALOG.items()
]

STRATEGY_CLI_ALIASES: dict[str, str] = {
    "auto": "auto",
    "auto_flow": "auto",
    "自适应": "auto",
    "自动": "auto",
    "training_flow": "training_flow",
    "training": "training_flow",
    "train": "training_flow",
    "default": "training_flow",
    "训练": "training_flow",
    "训练流": "training_flow",
    "均衡": "training_flow",
    "默认": "training_flow",
    "store_flow": "store_flow",
    "store": "store_flow",
    "shop": "store_flow",
    "商店": "store_flow",
    "商店流": "store_flow",
    "购物": "store_flow",
    "gacha_flow": "gacha_flow",
    "gacha": "gacha_flow",
    "gasha": "gacha_flow",
    "gashapon": "gacha_flow",
    "capsule": "gacha_flow",
    "扭蛋": "gacha_flow",
    "扭蛋流": "gacha_flow",
    "抽蛋": "gacha_flow",
    "minigame_flow": "minigame_flow",
    "minigame": "minigame_flow",
    "mini": "minigame_flow",
    "game": "minigame_flow",
    "arcade": "minigame_flow",
    "小游戏": "minigame_flow",
    "小游戏流": "minigame_flow",
    "街机": "minigame_flow",
}


# ev_engine.py 当前真实生效的 36 个权重键 + 2 个可选流派标量覆盖键 + 2 个风控键（单一白名单）
ACTIVE_STRATEGY_WEIGHT_KEYS: frozenset[str] = frozenset({
    # 六维与上限 (5)
    "stat_base_value",
    "cap_proximity_decay_start_ratio",
    "stamina_104_early_decay_ratio",
    "isolated_106_catchup_extra_mult",
    "growth_rate_synergy_scale",
    # 器材与助教 (9)
    "supactor_head_early",
    "supactor_head_mid_late",
    "supactor_gold_bonus",
    "supactor_rainbow_bonus",
    "equip_card_click_rate",
    "equip_rainbow_harvest_prob",
    "equip_rainbow_realized_delta",
    "equip_gold_realized_delta",
    "equip_option_turn_discount",
    # 队友合训 (3)
    "teammate_head_bonus",
    "teammate_3plus_synergy_bonus",
    "teammate_skill_mult_by_count",
    # 经理与老虎机 (4)
    "manager_unit_bar_ev",
    "manager_milestone_scale",
    "manager_sync_2bar_save_turn_bonus",
    "manager_sync_3bar_save_turn_bonus",
    # 设施升级 (5)
    "facility_base_click_rate",
    "facility_harvest_bonus_mult",
    "facility_stamina_opp_cost",
    "facility_idx6_heal_ev_per_ps",
    "facility_max_lookahead_levels",
    # 体力与日程 (5)
    "weekday_rest_expected_ps_gain",
    "stamina_potential_scale_weekday",
    "stamina_potential_scale_weekend",
    "weekend_target_ps_offset",
    "friday_work_ps_floor",
    # 非训练流与锁训特化 (5)
    "lock_train_penalty_scale",
    "store_stat_ev_mult_fallback",
    "gasha_stat_ev_mult_fallback",
    "minigame_flat_add_fallback",
    "minigame_pct_mult_fallback",
})

OPTIONAL_STRATEGY_WEIGHT_OVERRIDE_KEYS: frozenset[str] = frozenset({
    "keep_gold_mult",
    "gasha_ev_mult",
})

ALL_ALLOWED_STRATEGY_WEIGHT_KEYS: frozenset[str] = (
    ACTIVE_STRATEGY_WEIGHT_KEYS | OPTIONAL_STRATEGY_WEIGHT_OVERRIDE_KEYS
)

LEGACY_DEAD_STRATEGY_WEIGHT_KEYS: frozenset[str] = frozenset({
    "cap_overflow_multiplier",
    "dead_turn_whistle_ev_threshold",
    "high_roll_compound_mult",
    "manager_3star_whistle_bonus",
    "manager_base_bonus",
    "manager_capped_11_bonus",
    "manager_energy_2_guaranteed_burst_bonus",
    "manager_no_whistle_0_1_bonus",
    "manager_no_whistle_burst_bonus",
    "stamina_cost_penalty_per_ps",
    "supactor_noncrit_head_scale",
    "under_cap_catchup_bonus",
    "weekday_rest_ps_unit_ev",
})

ACTIVE_STRATEGY_RISK_KEYS: frozenset[str] = frozenset({
    "max_acceptable_fail_rate",
    "hard_reject_fail_rate",
})

LEGACY_DEAD_STRATEGY_RISK_KEYS: frozenset[str] = frozenset({
    "fail_rate_penalty_per_pct",
})

_SCALAR_WEIGHT_BOUNDS: dict[str, tuple[float, float, bool]] = {
    # (min_val, max_val, cast_to_int)
    "cap_proximity_decay_start_ratio": (0.5, 1.0, False),
    "stamina_104_early_decay_ratio": (0.5, 1.0, False),
    "isolated_106_catchup_extra_mult": (0.0, 5.0, False),
    "growth_rate_synergy_scale": (0.0, 5.0, False),
    "supactor_head_early": (0.0, 200.0, False),
    "supactor_head_mid_late": (0.0, 200.0, False),
    "supactor_gold_bonus": (0.0, 100.0, False),
    "supactor_rainbow_bonus": (0.0, 100.0, False),
    "equip_card_click_rate": (0.0, 1.0, False),
    "equip_rainbow_harvest_prob": (0.0, 1.0, False),
    "equip_rainbow_realized_delta": (0.0, 500.0, False),
    "equip_gold_realized_delta": (0.0, 500.0, False),
    "equip_option_turn_discount": (0.0, 5.0, False),
    "teammate_head_bonus": (0.0, 200.0, False),
    "teammate_3plus_synergy_bonus": (0.0, 200.0, False),
    "manager_unit_bar_ev": (0.0, 200.0, False),
    "manager_milestone_scale": (0.0, 5.0, False),
    "manager_sync_2bar_save_turn_bonus": (0.0, 200.0, False),
    "manager_sync_3bar_save_turn_bonus": (0.0, 200.0, False),
    "facility_base_click_rate": (0.0, 1.0, False),
    "facility_harvest_bonus_mult": (0.0, 10.0, False),
    "facility_stamina_opp_cost": (0.0, 10.0, False),
    "facility_idx6_heal_ev_per_ps": (0.0, 10.0, False),
    "facility_max_lookahead_levels": (0.0, 5.0, True),
    "weekday_rest_expected_ps_gain": (10.0, 200.0, False),
    "stamina_potential_scale_weekday": (0.0, 5.0, False),
    "stamina_potential_scale_weekend": (0.0, 5.0, False),
    "weekend_target_ps_offset": (-80.0, 80.0, False),
    "friday_work_ps_floor": (0.0, 150.0, False),
    "lock_train_penalty_scale": (0.0, 5.0, False),
    "store_stat_ev_mult_fallback": (0.1, 5.0, False),
    "gasha_stat_ev_mult_fallback": (0.1, 5.0, False),
    "minigame_flat_add_fallback": (0.0, 200.0, False),
    "minigame_pct_mult_fallback": (0.1, 5.0, False),
    "keep_gold_mult": (0.1, 5.0, False),
    "gasha_ev_mult": (0.1, 5.0, False),
}

_VALID_STRATEGY_ARCHETYPES: tuple[str, ...] = ("training", "store", "gacha", "minigame")
_LAST_CUSTOM_STRATEGY_ERRORS: list[dict] = []


def _is_finite_number(val: object) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(float(val))


def _is_safe_custom_stem(stem: str) -> bool:
    """严格校验自定义策略文件名 stem：禁止路径穿越、分隔符、控制字符及 _/. 开头。"""
    if not isinstance(stem, str):
        return False
    s = stem.strip()
    if not s or s != stem or len(s) > 80:
        return False
    if s.startswith(("_", ".")):
        return False
    if ".." in s or "/" in s or "\\" in s or ":" in s or "\0" in s:
        return False
    if any(ord(ch) < 32 for ch in s):
        return False
    if os.path.basename(s) != s:
        return False
    return True


def _resolve_custom_strategy_path(stem: str) -> Optional[str]:
    """将安全 stem 解析为 strategies/custom/<stem>.json 绝对路径；任何越界返回 None。"""
    if not _is_safe_custom_stem(stem):
        return None
    custom_dir = os.path.abspath(get_effective_custom_strategy_dir())
    cand = os.path.abspath(os.path.join(custom_dir, f"{stem}.json"))
    if not cand.startswith(custom_dir + os.sep):
        return None
    return cand


def _resolve_builtin_strategy_name(raw: Optional[str]) -> Optional[str]:
    tok = str(raw or "").strip().lower()
    if not tok:
        return None
    if tok in STRATEGY_CATALOG:
        return tok
    return STRATEGY_CLI_ALIASES.get(tok)


def _validate_custom_strategy_payload(
    raw_data: object,
    stem: str,
) -> tuple[Optional[dict], list[str], Optional[str]]:
    """
    校验并清洗自定义策略 JSON 载荷（L1 Schema v1，前向兼容 L2/L3 扩展字段）。
    返回 `(sanitized_spec | None, warnings, error_message | None)`。
    """
    if not isinstance(raw_data, dict):
        return None, [], "顶层必须为 JSON 对象"

    warnings: list[str] = []

    raw_sv = raw_data.get("schema_version", CUSTOM_STRATEGY_SCHEMA_VERSION)
    if isinstance(raw_sv, bool) or not isinstance(raw_sv, int) or raw_sv < 1:
        return None, [], f"schema_version 非法（需 >=1 整数，收到 {raw_sv!r}）"
    if raw_sv > CUSTOM_STRATEGY_SCHEMA_VERSION:
        warnings.append(f"schema_version={raw_sv} 高于当前支持版本 v{CUSTOM_STRATEGY_SCHEMA_VERSION}，已按兼容模式读取")

    raw_kind = str(raw_data.get("kind") or "weights").strip().lower()
    if raw_kind not in CUSTOM_STRATEGY_SUPPORTED_KINDS:
        return None, [], f"暂不支持的策略类型 kind={raw_kind!r}（当前支持: {', '.join(CUSTOM_STRATEGY_SUPPORTED_KINDS)}）"

    raw_base = raw_data.get("base", "training_flow")
    base_key = _resolve_builtin_strategy_name(raw_base if isinstance(raw_base, str) else None)
    if not base_key or base_key == "auto":
        warnings.append(f"无效基座 base={raw_base!r}，已回退 training_flow")
        base_key = "training_flow"

    base_arch = str(STRATEGY_CATALOG[base_key]["archetype"])
    raw_arch = raw_data.get("archetype")
    if raw_arch is None or str(raw_arch).strip() == "":
        archetype = base_arch
    else:
        arch_tok = str(raw_arch).strip().lower()
        if arch_tok in _VALID_STRATEGY_ARCHETYPES:
            archetype = arch_tok
        else:
            warnings.append(f"无效流派底盘 archetype={raw_arch!r}，已继承基座 {base_arch}")
            archetype = base_arch

    raw_name = raw_data.get("name")
    if isinstance(raw_name, str) and raw_name.strip():
        display_name = " ".join(raw_name.strip().split())[:36]
    else:
        display_name = stem[:36]

    raw_short = raw_data.get("short_label")
    if isinstance(raw_short, str) and raw_short.strip():
        short_label = " ".join(raw_short.strip().split())[:10]
    else:
        short_label = (f"自·{display_name[:6]}" if len(display_name) > 6 else f"自·{display_name}")[:10]

    desc = str(raw_data.get("description") or "").strip()[:240]

    # 校验并清洗 weights
    raw_weights = raw_data.get("weights")
    clean_weights: dict = {}
    if raw_weights is not None:
        if not isinstance(raw_weights, dict):
            return None, [], "weights 必须为 JSON 对象"
        for k, v in raw_weights.items():
            ks = str(k)
            if ks == "stat_base_value":
                if not isinstance(v, dict):
                    return None, [], "weights.stat_base_value 必须为对象（键 101..106）"
                sub_sbv: dict[str, float] = {}
                for sk, sv in v.items():
                    sk_s = str(sk).strip()
                    if sk_s not in ("101", "102", "103", "104", "105", "106"):
                        warnings.append(f"weights.stat_base_value.{sk_s} 不是有效六维键(101..106)，已忽略")
                        continue
                    if not _is_finite_number(sv):
                        return None, [], f"weights.stat_base_value.{sk_s} 必须为有限数字"
                    fv = float(sv)
                    if fv < 0.0 or fv > 10.0:
                        return None, [], f"weights.stat_base_value.{sk_s}={fv} 超出安全范围 [0.0, 10.0]"
                    sub_sbv[sk_s] = fv
                if sub_sbv:
                    clean_weights["stat_base_value"] = sub_sbv
                continue

            if ks == "teammate_skill_mult_by_count":
                if not isinstance(v, dict):
                    return None, [], "weights.teammate_skill_mult_by_count 必须为对象（键 0..4）"
                sub_tm: dict[str, float] = {}
                for tk_k, tv in v.items():
                    tk_s = str(tk_k).strip()
                    if tk_s not in ("0", "1", "2", "3", "4"):
                        warnings.append(f"weights.teammate_skill_mult_by_count.{tk_s} 不是有效人头键(0..4)，已忽略")
                        continue
                    if not _is_finite_number(tv):
                        return None, [], f"weights.teammate_skill_mult_by_count.{tk_s} 必须为有限数字"
                    fv = float(tv)
                    if fv < 0.0 or fv > 20.0:
                        return None, [], f"weights.teammate_skill_mult_by_count.{tk_s}={fv} 超出安全范围 [0.0, 20.0]"
                    sub_tm[tk_s] = fv
                if sub_tm:
                    clean_weights["teammate_skill_mult_by_count"] = sub_tm
                continue

            if ks in LEGACY_DEAD_STRATEGY_WEIGHT_KEYS:
                warnings.append(f"weights.{ks} 为已废弃历史键，不会被评分引擎读取")
                continue

            if ks not in ALL_ALLOWED_STRATEGY_WEIGHT_KEYS:
                # 注释性质键静默放行，拼写错误或未知键温和告警
                if not (ks.startswith("_") or ks.endswith("_notes") or ks in ("note", "notes", "comment", "comments")):
                    warnings.append(f"weights.{ks} 为未识别键，已忽略")
                continue

            lo, hi, is_int = _SCALAR_WEIGHT_BOUNDS[ks]
            if not _is_finite_number(v):
                return None, [], f"weights.{ks} 必须为有限数字"
            fv = float(v)
            if fv < lo or fv > hi:
                return None, [], f"weights.{ks}={fv} 超出安全范围 [{lo}, {hi}]"
            clean_weights[ks] = int(round(fv)) if is_int else fv

    # 校验并清洗 risk_control
    raw_rc = raw_data.get("risk_control")
    clean_rc: dict = {}
    if raw_rc is not None:
        if not isinstance(raw_rc, dict):
            return None, [], "risk_control 必须为 JSON 对象"
        for k, v in raw_rc.items():
            ks = str(k)
            if ks in LEGACY_DEAD_STRATEGY_RISK_KEYS:
                warnings.append(f"risk_control.{ks} 为已废弃历史键，已忽略")
                continue
            if ks not in ACTIVE_STRATEGY_RISK_KEYS:
                if not (ks.startswith("_") or ks.endswith("_notes") or ks in ("note", "notes", "comment")):
                    warnings.append(f"risk_control.{ks} 为未识别键，已忽略")
                continue
            if not _is_finite_number(v):
                return None, [], f"risk_control.{ks} 必须为有限数字"
            fv = float(v)
            if fv < 0.0 or fv > 100.0:
                return None, [], f"risk_control.{ks}={fv} 超出安全范围 [0, 100]"
            clean_rc[ks] = int(round(fv))
        if (
            "max_acceptable_fail_rate" in clean_rc
            and "hard_reject_fail_rate" in clean_rc
            and clean_rc["hard_reject_fail_rate"] < clean_rc["max_acceptable_fail_rate"]
        ):
            return None, [], "risk_control.hard_reject_fail_rate 不能小于 max_acceptable_fail_rate"

    clean_http_scorer: Optional[dict] = None
    if raw_kind == "http_scorer":
        http_cfg, http_msgs = http_scorer_client.validate_http_scorer_config(raw_data.get("http_scorer"))
        if http_cfg is None:
            return None, [], (http_msgs[0] if http_msgs else "http_scorer 配置非法")
        warnings.extend(http_msgs)
        clean_http_scorer = http_cfg
    elif raw_data.get("http_scorer") is not None:
        warnings.append("kind 不是 http_scorer，已忽略 http_scorer 配置段")

    spec = {
        "schema_version": raw_sv,
        "kind": raw_kind,
        "key": f"{CUSTOM_STRATEGY_PREFIX}{stem}",
        "stem": stem,
        "name": display_name,
        "short_label": short_label,
        "base": base_key,
        "archetype": archetype,
        "description": desc,
        "weights": clean_weights,
        "risk_control": clean_rc,
        "http_scorer": clean_http_scorer,
    }
    return spec, warnings, None


def _deep_merge_strategy_dict(base_d: dict, override_d: dict) -> dict:
    """递归深合并策略权重/风控字典（不修改入参）。"""
    out = copy.deepcopy(base_d)
    for k, v in (override_d or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_strategy_dict(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


def get_custom_strategy_diagnostics() -> list[dict]:
    """返回最近一次扫描 strategies/custom/ 时记录的畸形或拒载文件诊断列表。"""
    return [dict(item) for item in _LAST_CUSTOM_STRATEGY_ERRORS]


def is_valid_custom_strategy_in_dir(strategy_name: Optional[str], base_dir: Optional[str] = None) -> bool:
    """校验指定根目录下的 `strategies/custom/<stem>.json` 是否存在且合法（供云同步等按目标根目录校验）。"""
    raw = str(strategy_name or "").strip()
    if not raw.lower().startswith(CUSTOM_STRATEGY_PREFIX):
        return False
    stem = raw[len(CUSTOM_STRATEGY_PREFIX):].strip()
    if not _is_safe_custom_stem(stem):
        return False
    custom_dir = (
        os.path.abspath(os.path.join(base_dir, "strategies", "custom"))
        if base_dir
        else os.path.abspath(get_effective_custom_strategy_dir())
    )
    cand = os.path.abspath(os.path.join(custom_dir, f"{stem}.json"))
    if not cand.startswith(custom_dir + os.sep) or not os.path.isfile(cand):
        return False
    try:
        with open(cand, "r", encoding="utf-8") as f:
            raw_data = json.load(f)
        spec, _warns, err_msg = _validate_custom_strategy_payload(raw_data, stem)
        return (err_msg is None) and (spec is not None)
    except Exception:
        return False


def discover_custom_strategies() -> list[dict]:
    """
    扫描 strategies/custom/*.json（按文件名排序），过滤 _/. 开头文件与非法路径，
    返回合法自定义策略元数据列表，并更新畸形文件诊断缓存。
    """
    global _LAST_CUSTOM_STRATEGY_ERRORS
    custom_dir = get_effective_custom_strategy_dir()
    errors: list[dict] = []
    entries: list[dict] = []

    if not os.path.isdir(custom_dir):
        _LAST_CUSTOM_STRATEGY_ERRORS = []
        return []

    try:
        names = sorted(os.listdir(custom_dir))
    except OSError as exc:
        storage_io.log_throttled_error("coach_catalogs.discover_custom_strategies", exc, context=custom_dir)
        _LAST_CUSTOM_STRATEGY_ERRORS = [{"file": custom_dir, "error": str(exc)}]
        return []

    for fn in names:
        if fn.startswith(("_", ".")) or not fn.lower().endswith(".json"):
            continue
        stem = fn[:-5]
        abs_path = _resolve_custom_strategy_path(stem)
        if not abs_path or not os.path.isfile(abs_path):
            continue
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw_data = json.load(f)
        except Exception as exc:
            err_msg = f"JSON 解析失败: {exc}"
            errors.append({"file": fn, "path": abs_path, "error": err_msg})
            storage_io.log_throttled_error(f"custom_strategy.parse.{fn}", exc, context=abs_path)
            continue

        spec, warnings, err_msg = _validate_custom_strategy_payload(raw_data, stem)
        if err_msg or spec is None:
            reason = err_msg or "校验失败"
            errors.append({"file": fn, "path": abs_path, "error": reason})
            storage_io.log_throttled_error(
                f"custom_strategy.validate.{fn}",
                ValueError(reason),
                context=abs_path,
            )
            continue

        entries.append({
            "key": spec["key"],
            "stem": stem,
            "kind": spec["kind"],
            "name": spec["name"],
            "label": f"自定义 · {spec['name']}",
            "short_label": spec["short_label"],
            "base": spec["base"],
            "base_strategy": spec["base"],
            "archetype": spec["archetype"],
            "experimental": False,
            "is_custom": True,
            "is_http_scorer": spec["kind"] == "http_scorer",
            "http_scorer_nodes": list((spec.get("http_scorer") or {}).get("enabled_nodes") or []),
            "description": spec["description"],
            "path": abs_path,
            "warnings": warnings,
        })

    # 若存在多个自定义文件使用相同展示名，追加 (stem) 消歧，保证下拉框 label->key 一一对应
    label_counts: dict[str, int] = {}
    for item in entries:
        lbl = item["label"]
        label_counts[lbl] = label_counts.get(lbl, 0) + 1
    for item in entries:
        if label_counts.get(item["label"], 0) > 1:
            item["label"] = f"{item['label']} ({item['stem']})"

    _LAST_CUSTOM_STRATEGY_ERRORS = errors
    return entries


def list_strategy_options() -> list[tuple[str, str]]:
    """返回「内置 4 流派 + 动态发现的自定义策略」下拉选项列表 `[(key, label), ...]`。"""
    opts: list[tuple[str, str]] = [(k, meta["label"]) for k, meta in STRATEGY_CATALOG.items()]
    for item in discover_custom_strategies():
        opts.append((item["key"], item["label"]))
    return opts


def resolve_strategy_name(raw: Optional[str]) -> Optional[str]:
    """将中英文流派别名或自定义策略键/文件名解析为标准策略键；无法识别或不存在返回 None。"""
    raw_str = str(raw or "").strip()
    if not raw_str:
        return None
    builtin = _resolve_builtin_strategy_name(raw_str)
    if builtin:
        return builtin

    custom_items = discover_custom_strategies()
    by_stem = {item["stem"]: item["key"] for item in custom_items}
    by_stem_low = {item["stem"].lower(): item["key"] for item in custom_items}

    if raw_str.lower().startswith(CUSTOM_STRATEGY_PREFIX):
        stem = raw_str[len(CUSTOM_STRATEGY_PREFIX):].strip()
        if not _is_safe_custom_stem(stem):
            return None
        if stem in by_stem:
            return by_stem[stem]
        return by_stem_low.get(stem.lower())

    if raw_str in by_stem:
        return by_stem[raw_str]
    if raw_str.lower() in by_stem_low:
        return by_stem_low[raw_str.lower()]
    for item in custom_items:
        if raw_str == item["name"] or raw_str == item["label"]:
            return item["key"]
    return None


def normalize_strategy_name(raw: Optional[str]) -> str:
    """规范化策略名，确保一定回落至内置或当前存在的合法自定义策略键；失效时平滑回退 training_flow。"""
    resolved = resolve_strategy_name(raw)
    if resolved in STRATEGY_CATALOG:
        return resolved
    if resolved and resolved.startswith(CUSTOM_STRATEGY_PREFIX):
        return resolved
    return "training_flow"


def get_strategy_meta(strategy_or_name=None) -> dict:
    """统一解析策略名或策略字典对应的流派元数据（单一真值，默认回落训练流）。"""
    if isinstance(strategy_or_name, dict):
        key = str(strategy_or_name.get("_strategy_key") or "").strip()
        is_custom = bool(strategy_or_name.get("_is_custom")) or key.lower().startswith(CUSTOM_STRATEGY_PREFIX)
        if is_custom:
            base_key = _resolve_builtin_strategy_name(strategy_or_name.get("_base_strategy")) or "training_flow"
            arch = str(strategy_or_name.get("archetype") or STRATEGY_CATALOG[base_key]["archetype"]).strip().lower()
            if arch not in _VALID_STRATEGY_ARCHETYPES:
                arch = STRATEGY_CATALOG[base_key]["archetype"]
            stem = key[len(CUSTOM_STRATEGY_PREFIX):] if key.lower().startswith(CUSTOM_STRATEGY_PREFIX) else "custom"
            name = str(strategy_or_name.get("name") or stem).strip() or stem
            label = str(strategy_or_name.get("_custom_label") or f"自定义 · {name}")
            short_label = str(strategy_or_name.get("_custom_short_label") or (f"自·{name[:6]}" if len(name) > 6 else f"自·{name}"))
            kind_s = str(strategy_or_name.get("kind") or "weights").strip().lower()
            http_cfg_m = strategy_or_name.get("_http_scorer") if isinstance(strategy_or_name.get("_http_scorer"), dict) else None
            is_http_s = bool(strategy_or_name.get("_is_http_scorer")) or kind_s == "http_scorer" or http_cfg_m is not None
            return {
                "key": key or f"{CUSTOM_STRATEGY_PREFIX}{stem}",
                "kind": kind_s,
                "archetype": arch,
                "label": label,
                "short_label": short_label,
                "experimental": False,
                "is_custom": True,
                "is_http_scorer": is_http_s,
                "http_scorer_nodes": list((http_cfg_m or {}).get("enabled_nodes") or []),
                "base_strategy": base_key,
                "warnings": list(strategy_or_name.get("_custom_warnings") or []),
            }
        if not key:
            arch = str(strategy_or_name.get("archetype") or "").strip().lower()
            if strategy_or_name.get("_is_auto") or arch == "auto":
                key = "auto"
            elif arch in ("store", "gacha", "minigame", "training"):
                key = {
                    "training": "training_flow",
                    "store": "store_flow",
                    "gacha": "gacha_flow",
                    "minigame": "minigame_flow",
                }[arch]
        if not key:
            sname = str(strategy_or_name.get("name") or "")
            if "自适应" in sname or "Auto" in sname:
                key = "auto"
            elif "商店流" in sname or "Store Flow" in sname:
                key = "store_flow"
            elif "扭蛋" in sname or "Gacha" in sname:
                key = "gacha_flow"
            elif "小游戏" in sname or "Minigame" in sname:
                key = "minigame_flow"
            else:
                key = "training_flow"
        meta = dict(STRATEGY_CATALOG.get(key) or STRATEGY_CATALOG["training_flow"])
        meta["is_custom"] = False
        meta["is_auto"] = (meta["key"] == "auto")
        meta["is_http_scorer"] = False
        meta["base_strategy"] = meta["key"]
        if "experimental" in strategy_or_name:
            meta["experimental"] = bool(strategy_or_name["experimental"])
        return meta

    key = str(strategy_or_name or "").strip() if isinstance(strategy_or_name, str) else ""
    if key.lower().startswith(CUSTOM_STRATEGY_PREFIX):
        resolved = resolve_strategy_name(key)
        if resolved:
            for item in discover_custom_strategies():
                if item["key"] == resolved:
                    return {
                        "key": item["key"],
                        "kind": item.get("kind", "weights"),
                        "archetype": item["archetype"],
                        "label": item["label"],
                        "short_label": item["short_label"],
                        "experimental": False,
                        "is_custom": True,
                        "is_http_scorer": bool(item.get("is_http_scorer", False)),
                        "http_scorer_nodes": list(item.get("http_scorer_nodes") or []),
                        "base_strategy": item["base"],
                        "warnings": list(item.get("warnings") or []),
                    }
        meta_fb = dict(STRATEGY_CATALOG["training_flow"])
        meta_fb["is_custom"] = False
        meta_fb["is_http_scorer"] = False
        meta_fb["base_strategy"] = "training_flow"
        return meta_fb

    meta = dict(STRATEGY_CATALOG.get(key) or STRATEGY_CATALOG["training_flow"])
    meta["is_custom"] = False
    meta["is_auto"] = (meta["key"] == "auto")
    meta["is_http_scorer"] = False
    meta["base_strategy"] = meta["key"]
    return meta


def is_experimental_strategy(strategy_or_name=None) -> bool:
    """判断给定流派（策略名或策略 dict）是否为尚未经过实机充分测试的实验流派（自定义策略恒返回 False）。"""
    meta = get_strategy_meta(strategy_or_name)
    if meta.get("is_custom"):
        return False
    return bool(meta.get("experimental", False))


def _load_builtin_strategy(name: str = "training_flow") -> dict:
    strat_dir = get_effective_strategy_dir()
    key = str(name or "training_flow").strip() or "training_flow"
    if key == "auto":
        # 自适应模式以 training_flow 为安全兜底底盘，真实流派在回合/场景级由 resolve_turn_strategy(strategy, state) 动态解析
        base = _load_builtin_strategy("training_flow")
        data = copy.deepcopy(base) if isinstance(base, dict) else {}
        data["_strategy_key"] = "auto"
        data["_is_auto"] = True
        data["_is_custom"] = False
        data["archetype"] = "auto"
        data["experimental"] = False
        data["name"] = STRATEGY_CATALOG["auto"]["label"]
        return data
    path = os.path.join(strat_dir, f"{key}.json")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        data["_strategy_key"] = key
        data["_is_auto"] = False
        data["_is_custom"] = False
        meta = get_strategy_meta(data)
        data.setdefault("archetype", meta["archetype"])
        data.setdefault("experimental", meta["experimental"])
    return data


def load_strategy(name="training_flow"):
    """加载内置流派或 `custom:<stem>` 自定义策略（深合并官方基座；自定义异常时限流记录并安全回退 training_flow）。"""
    raw_name = str(name or "training_flow").strip() or "training_flow"
    if raw_name.lower().startswith(CUSTOM_STRATEGY_PREFIX):
        stem = raw_name[len(CUSTOM_STRATEGY_PREFIX):].strip()
        abs_path = _resolve_custom_strategy_path(stem)
        if not abs_path or not os.path.isfile(abs_path):
            storage_io.log_throttled_error(
                f"custom_strategy.missing.{raw_name}",
                FileNotFoundError(f"自定义策略不存在或路径非法: {raw_name}"),
                context=abs_path or raw_name,
            )
            return _load_builtin_strategy("training_flow")
        try:
            with open(abs_path, "r", encoding="utf-8") as f:
                raw_data = json.load(f)
            spec, warnings, err_msg = _validate_custom_strategy_payload(raw_data, stem)
            if err_msg or spec is None:
                raise ValueError(err_msg or "自定义策略校验失败")
            base_key = spec["base"]
            merged = _load_builtin_strategy(base_key)
            merged["weights"] = _deep_merge_strategy_dict(merged.get("weights") or {}, spec["weights"])
            merged["risk_control"] = _deep_merge_strategy_dict(merged.get("risk_control") or {}, spec["risk_control"])
            if (
                merged["risk_control"].get("hard_reject_fail_rate", 35)
                < merged["risk_control"].get("max_acceptable_fail_rate", 15)
            ):
                merged["risk_control"]["hard_reject_fail_rate"] = merged["risk_control"]["max_acceptable_fail_rate"]
                warnings = list(warnings) + ["risk_control.hard_reject_fail_rate 低于 max_acceptable_fail_rate，已自动对齐"]
            merged["schema_version"] = spec["schema_version"]
            merged["kind"] = spec["kind"]
            merged["name"] = spec["name"]
            merged["archetype"] = spec["archetype"]
            merged["experimental"] = False
            if spec["description"]:
                merged["description"] = spec["description"]
            merged["_strategy_key"] = spec["key"]
            merged["_is_custom"] = True
            merged["_base_strategy"] = base_key
            merged["_custom_short_label"] = spec["short_label"]
            merged["_custom_label"] = f"自定义 · {spec['name']}"
            merged["_custom_warnings"] = list(warnings)
            merged["_custom_path"] = abs_path
            if spec["kind"] == "http_scorer" and spec.get("http_scorer"):
                merged["_http_scorer"] = copy.deepcopy(spec["http_scorer"])
                merged["_is_http_scorer"] = True
            else:
                merged.pop("_http_scorer", None)
                merged["_is_http_scorer"] = False
            return merged
        except Exception as exc:
            storage_io.log_throttled_error(
                f"custom_strategy.load.{stem}",
                exc,
                context=abs_path,
            )
            return _load_builtin_strategy("training_flow")

    return _load_builtin_strategy(raw_name)


def _load_event_db_file(path: str, log_key: str) -> dict:
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
        return {}
    except Exception as exc:
        storage_io.log_throttled_error(log_key, exc, context=path)
        return {}


def _merge_event_dbs(base_db: dict, local_db: dict) -> dict:
    merged = copy.deepcopy(base_db if isinstance(base_db, dict) else {})
    if not isinstance(local_db, dict):
        return merged
    for ev_id, local_entry in local_db.items():
        if not isinstance(local_entry, dict):
            continue
        base_entry = merged.get(ev_id)
        if ev_id not in merged or not isinstance(base_entry, dict):
            merged[ev_id] = copy.deepcopy(local_entry)
            continue
        for key, value in local_entry.items():
            if key == "branches":
                continue
            base_entry[key] = copy.deepcopy(value)
        local_branches = local_entry.get("branches")
        if not isinstance(local_branches, dict):
            continue
        base_branches = base_entry.get("branches")
        if not isinstance(base_branches, dict):
            base_branches = {}
            base_entry["branches"] = base_branches
        for br_id, local_br in local_branches.items():
            base_br = base_branches.get(br_id)
            if isinstance(base_br, dict) and isinstance(local_br, dict):
                base_branches[br_id] = {**base_br, **copy.deepcopy(local_br)}
            else:
                base_branches[br_id] = copy.deepcopy(local_br)
    return merged


def _diff_event_db_against_base(event_db: dict, base_db: dict) -> dict:
    overlay: dict = {}
    if not isinstance(event_db, dict):
        return overlay
    if not isinstance(base_db, dict):
        base_db = {}
    for ev_id, entry in event_db.items():
        if not isinstance(entry, dict):
            continue
        base_entry = base_db.get(ev_id)
        if ev_id not in base_db or not isinstance(base_entry, dict):
            overlay[ev_id] = copy.deepcopy(entry)
            continue
        if entry == base_entry:
            continue
        entry_diff: dict = {}
        for key, value in entry.items():
            if key == "branches":
                continue
            if key not in base_entry or value != base_entry[key]:
                entry_diff[key] = copy.deepcopy(value)
        branches = entry.get("branches")
        if isinstance(branches, dict):
            base_branches = base_entry.get("branches")
            if not isinstance(base_branches, dict):
                base_branches = {}
            br_diff: dict = {}
            for br_id, br_val in branches.items():
                if br_id not in base_branches or br_val != base_branches[br_id]:
                    br_diff[br_id] = copy.deepcopy(br_val)
            if br_diff:
                entry_diff["branches"] = br_diff
        if entry_diff:
            overlay[ev_id] = entry_diff
    return overlay


def load_event_db() -> dict:
    base_db = _load_event_db_file(get_effective_events_file(), "live_coach.load_event_db")
    local_db = _load_event_db_file(get_effective_local_events_file(), "live_coach.load_event_db")
    return _merge_event_dbs(base_db, local_db)


def save_event_db(event_db: dict):
    local_file = get_effective_local_events_file()
    try:
        base_db = _load_event_db_file(get_effective_events_file(), "live_coach.load_event_db")
        local_overlay = _diff_event_db_against_base(event_db if isinstance(event_db, dict) else {}, base_db)
        if not local_overlay and not os.path.exists(local_file):
            return
        storage_io.atomic_write_json(local_file, local_overlay, indent=2, ensure_ascii=False)
    except Exception as exc:
        storage_io.log_throttled_error("live_coach.save_event_db", exc, context=local_file)


_EQUIP_POOL_CACHE = {"path": "", "mtime": 0.0, "whistle_awake": 1}


def _get_equip_pool_path() -> str:
    bdir = BASE_DIR if BASE_DIR != _DEFAULT_BASE_DIR else None
    return profile_store.get_equip_pool_path(base_dir=bdir)


def _reset_equip_pool_cache(_old_id: str = "", _new_id: str = "") -> None:
    _EQUIP_POOL_CACHE["path"] = ""
    _EQUIP_POOL_CACHE["mtime"] = 0.0
    _EQUIP_POOL_CACHE["whistle_awake"] = 1


def invalidate_profile_caches(_old_id: str = "", _new_id: str = "") -> None:
    """切号时清空 coach_catalogs 内与账号相关的器材池缓存。"""
    _reset_equip_pool_cache(_old_id, _new_id)


profile_store.register_profile_change_listener(invalidate_profile_caches)


def _get_whistle_awake_level() -> int:
    """读取玩家自有/助战『支援口哨(11004)』的觉醒星级（≥1星解锁器材事件上限突破总计 80+130=210 点）。"""
    pool_path = _get_equip_pool_path()
    try:
        if os.path.exists(pool_path):
            mt = os.path.getmtime(pool_path)
            if pool_path != _EQUIP_POOL_CACHE.get("path") or mt != _EQUIP_POOL_CACHE["mtime"]:
                with open(pool_path, "r", encoding="utf-8") as f:
                    ep = json.load(f)
                best_aw = -1
                for sec in ("owned_cards", "borrowed_cards"):
                    c11004 = (ep.get(sec) or {}).get("11004")
                    if isinstance(c11004, dict):
                        best_aw = max(best_aw, int(c11004.get("awake_level", 0) or 0))
                _EQUIP_POOL_CACHE["whistle_awake"] = best_aw if best_aw >= 0 else 1
                _EQUIP_POOL_CACHE["path"] = pool_path
                _EQUIP_POOL_CACHE["mtime"] = mt
        elif pool_path != _EQUIP_POOL_CACHE.get("path"):
            _EQUIP_POOL_CACHE["path"] = pool_path
            _EQUIP_POOL_CACHE["mtime"] = 0.0
            _EQUIP_POOL_CACHE["whistle_awake"] = 1
    except Exception:
        pass
    return _EQUIP_POOL_CACHE["whistle_awake"]


# 100% 由通用模板托管、无需按角色重复落盘至 data/event_choices.json 的事件类别
SHARED_TEMPLATE_NO_PERSIST_TYPES = frozenset({"camp_r10", "wish_r36", "skill_event", "blizzard_skill_event"})


SHORT_STAT_NAMES = {101: "投", 102: "弹", 103: "防", 104: "体", 105: "运", 106: "意"}


def get_char_short_name(cid: int) -> str:
    ch = CHARACTER_DB.get(cid)
    return ch.get("short_name", str(cid)) if ch else str(cid)


def format_lineup_summary(state: dict) -> str:
    main_id = state.get("main_char_id")
    tm_ids = [c for c in state.get("teammate_char_ids", []) if c != main_id]
    if not main_id and not tm_ids:
        return ""
    main_str = f"⭐{get_char_short_name(main_id)}" if main_id else ""
    tm_str = "/".join(get_char_short_name(c) for c in tm_ids[:4])
    if main_str and tm_str:
        return f"{main_str}+{tm_str}"
    return main_str or tm_str


# 官方 characters.json 精确精力阈值查表（Lv1..Lv7）
_MOCHIZUKI_PS_THRESH_BY_LV = {1: 65, 2: 63, 3: 60, 4: 59, 5: 57, 6: 56, 7: 55}


_CLARICE_PS_THRESH_BY_LV = {1: 60, 2: 58, 3: 55, 4: 53, 5: 50, 6: 47, 7: 45}


# ---------------------------------------------------------------------------
# P5 训练设施等级同口径复利模型 (v0.9.0)
# ---------------------------------------------------------------------------
# 2026-12-15 5 份实机日志全量实锤：Lv1->2(3次) / Lv2->3(4次) / Lv3->4(5次) / Lv4->5(6次)
FACILITY_UPGRADE_STEPS = {1: 3, 2: 4, 3: 5, 4: 6}


# 各级跃升 (Lv1->2, Lv2->3, Lv3->4, Lv4->5) 裸面板主/副属性增量与体力变化
FACILITY_MAIN_DELTA_NORMAL = {1: 3.0, 2: 3.2, 3: 3.4, 4: 2.9}


FACILITY_SUB_DELTA_NORMAL = {1: 1.1, 2: 1.1, 3: 1.1, 4: 0.9}


FACILITY_PS_COST_DELTA_NORMAL = {1: 2.0, 2: 2.5, 3: 2.2, 4: 2.2}


FACILITY_MAIN_DELTA_IDX6 = {1: 3.0, 2: 2.9, 3: 2.4, 4: 2.1}


FACILITY_SUB_DELTA_IDX6 = {1: 1.0, 2: 0.9, 3: 0.8, 4: 0.7}


# 实测 6 号意识回体：Lv1(+4) -> Lv2(+4) -> Lv3(+5) -> Lv4(+5) -> Lv5(+6)
FACILITY_PS_HEAL_DELTA_IDX6 = {1: 0.0, 2: 1.0, 3: 0.0, 4: 1.0}


FACILITY_STAT_TOPOLOGY = {
    1: (101, 105),  # 1号投射: 主投射, 副运控（循环A: 101->105->103->101）
    2: (102, 106),  # 2号弹跳: 主弹跳, 副意识（循环B: 102->106->104->102，301/301次实机train_cmds实锤）
    3: (103, 101),  # 3号防守: 主防守, 副投射（循环A）
    4: (104, 102),  # 4号体能: 主体能, 副弹跳（循环B）
    5: (105, 103),  # 5号运控: 主运控, 副防守（循环A）
    6: (106, 104),  # 6号意识: 主意识, 副体能（循环B）
}


DEFAULT_P5_FACILITY_WEIGHTS = {
    "facility_base_click_rate": 0.167,
    "facility_click_rate_min": 0.10,
    "facility_click_rate_max": 0.25,
    "facility_click_prior_turns": 15.0,
    "facility_harvest_bonus_mult": 1.75,
    "facility_stamina_opp_cost": 1.05,
    "facility_idx6_heal_ev_per_ps": 1.15,
    "facility_max_lookahead_levels": 2,
}


# 纯功能/友人型器材（无「金色友情训练属性加值」，不会触发金圈/彩圈暴击）：11004 支援口哨、11005 篮球吱神
NON_CRIT_EQUIPMENT_IDS = {11004, 11005}


DEFAULT_DIEGETIC_ANCHORS = DEFAULT_HUD_ANCHORS


def _deep_merge_coords(base_d: dict, override_d: dict) -> dict:
    out = dict(base_d)
    for k, v in (override_d or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_coords(out[k], v)
        else:
            out[k] = v
    return out


def load_ui_anchor_coords() -> dict:
    """只读读取 config/button_coords.json 并与内置归一化锚点兜底合并（严禁写回改动配置文件）。"""
    return shared_load_ui_anchor_coords(coords_file=COORDS_FILE)


HUD_RECOMMENDATION_SPECS = [
    ("train", "训练推荐", "平日/周六加训的一级/二级训练与休息角标及哨子体力提示", ("train", "training", "训练", "平日", "xl")),
    ("story", "剧情选项", "剧情二选一/三选一分支选项优先级角标与底部推荐", ("story", "event", "剧情", "事件", "选项", "jq")),
    ("weekend", "周末出行", "周末大地图/扭蛋/街机/公园/餐厅角标与路线", ("weekend", "wk", "outing", "周末", "出行", "扭蛋", "街机", "zm")),
    ("shop", "商店好货", "商店内部参谋、右上角🛒角标与顺路买药提醒", ("shop", "store", "商店", "买药", "好货", "sd")),
    ("skill", "选技能", "育成技能三选一契合度角标与底部推荐", ("skill", "skills", "技能", "选技能", "jn")),
    ("note", "开局选人", "开局选人编队界面笔记配对与本命器材条", ("note", "notes", "equip", "initactor", "选人", "笔记", "器材", "配装", "bj")),
    ("secondary", "次选优先级", "各界面 🥈/🥉 次选对比角标（关闭后仅保留 👑 首选与 ⚠️ 警告）", ("secondary", "second", "alt", "priority", "次选", "备选", "优先级", "cx")),
]


_HUD_REC_ALIAS_MAP = {}
for _rk, _rlabel, _rdesc, _raliases in HUD_RECOMMENDATION_SPECS:
    _HUD_REC_ALIAS_MAP[_rk] = _rk
    _HUD_REC_ALIAS_MAP[_rlabel] = _rk
    for _ra in _raliases:
        _HUD_REC_ALIAS_MAP[_ra.lower()] = _rk


def _load_equip_pref_caches() -> tuple[dict[int, int], dict[str, int]]:
    global _EQUIP_PREF_STAT_CACHE, _EQUIP_PREF_STAT_BY_NAME_CACHE
    if _EQUIP_PREF_STAT_CACHE is None or _EQUIP_PREF_STAT_BY_NAME_CACHE is None:
        mp_id: dict[int, int] = dict(_VERIFIED_EXTRA_EQUIP_PREF_BY_ID)
        mp_nm: dict[str, int] = dict(_VERIFIED_EXTRA_EQUIP_PREF_BY_NAME)
        guide_f = os.path.join(BASE_DIR, "data", "equipment_guide_db.json")
        try:
            if os.path.exists(guide_f):
                with open(guide_f, "r", encoding="utf-8") as f:
                    gd = json.load(f)
                for k_s, eq in (gd.get("equipments") or {}).items():
                    pref_nm = str(eq.get("preferred_training") or "").strip()
                    st_id = STAT_NAME_TO_ID.get(pref_nm, 0)
                    if st_id:
                        if str(k_s).isdigit():
                            mp_id[int(k_s)] = st_id
                        eq_nm = str(eq.get("name") or "").strip()
                        if eq_nm:
                            mp_nm[eq_nm] = st_id
        except Exception as exc:
            storage_io.log_throttled_error("live_coach.get_equip_pref_stat", exc, context=guide_f)
        _EQUIP_PREF_STAT_CACHE = mp_id
        _EQUIP_PREF_STAT_BY_NAME_CACHE = mp_nm
    return _EQUIP_PREF_STAT_CACHE, _EQUIP_PREF_STAT_BY_NAME_CACHE


def _get_equip_pref_stat(cfg_id: int) -> int:
    """懒加载器材 cfg_id -> 擅长训练属性 ID (101..106) 映射，供专项特化联动器材彩圈期权使用。"""
    mp_id, _ = _load_equip_pref_caches()
    return mp_id.get(int(cfg_id), 0)


def _get_equip_pref_stat_by_name(ev_name: str) -> int:
    """按器材名（支持「器材名·一/二/三」前缀）反查擅长属性 ID (101..106)，仅精确匹配器材全名防误伤无关剧情。"""
    raw = str(ev_name or "").strip()
    if not raw or "熟练度" in raw:
        return 0
    _, mp_nm = _load_equip_pref_caches()
    if raw in mp_nm:
        return mp_nm[raw]
    for sep in ("·", "・", "-", "—"):
        if sep in raw:
            prefix = raw.split(sep, 1)[0].strip()
            if prefix and prefix in mp_nm:
                return mp_nm[prefix]
    return 0


def _sync_active_focus_from_cfg(
    cfg: Optional[dict],
    *,
    source_sig: Optional[tuple[str, Optional[tuple[int, int]], int]] = None,
) -> dict:
    global _ACTIVE_FOCUS_SOURCE_SIG
    cfg_file = get_effective_hud_config_file()
    norm = _normalize_focus_dict((cfg or {}).get("focus") if isinstance(cfg, dict) else None)
    _ACTIVE_FOCUS_CFG.update(norm)
    sig = (
        source_sig
        if source_sig is not None
        else storage_io.get_hud_config_stat_sig(cfg_file)
    )
    _ACTIVE_FOCUS_SOURCE_SIG = sig
    bridge = _FACADE_BRIDGE
    if bridge is not None:
        setattr(bridge, "_ACTIVE_FOCUS_SOURCE_SIG", sig)
    return dict(_ACTIVE_FOCUS_CFG)


def _refresh_active_focus_if_stale() -> None:
    """按 HUD_CONFIG_FILE 的 (norm_path, (mtime_ns, size), version) 签名检测跨模块配置变动，自动失效陈旧缓存。"""
    global _ACTIVE_FOCUS_SOURCE_SIG
    bridge = _FACADE_BRIDGE
    cur_cached_sig = _ACTIVE_FOCUS_SOURCE_SIG
    if bridge is not None:
        bridge_sig = getattr(bridge, "_ACTIVE_FOCUS_SOURCE_SIG", cur_cached_sig)
        if bridge_sig is None:
            cur_cached_sig = None
            _ACTIVE_FOCUS_SOURCE_SIG = None
    cfg_file = get_effective_hud_config_file()
    cur_sig = storage_io.get_hud_config_stat_sig(cfg_file)
    if cur_cached_sig == cur_sig:
        return
    cfg = storage_io.load_hud_config_safe(
        cfg_file,
        default_factory=get_default_hud_config,
        normalizer=_normalize_hud_config_dict,
    )
    _sync_active_focus_from_cfg(cfg, source_sig=cur_sig)


def get_active_focus(strategy: Optional[dict] = None) -> tuple[Optional[int], float]:
    """获取当前生效的专项偏科配置 (focus_stat_id | None, bonus_mult)。支持 strategy['_focus_override'] 做纯总评双轨基准。"""
    if isinstance(strategy, dict) and "_focus_override" in strategy:
        ov = strategy["_focus_override"]
        if isinstance(ov, tuple) and len(ov) == 2:
            st, bn = ov
            if st is not None and 101 <= int(st) <= 106:
                return int(st), float(bn)
            return None, 1.0
        return None, 1.0
    _refresh_active_focus_if_stale()
    st = _ACTIVE_FOCUS_CFG.get("stat")
    if st is not None and 101 <= int(st) <= 106:
        return int(st), float(_ACTIVE_FOCUS_CFG.get("bonus", DEFAULT_FOCUS_BONUS))
    return None, 1.0


def get_default_hud_config() -> dict:
    """返回默认 HUD 推荐开关与专项特化配置（默认关闭专项偏科，不改变任何原有评分）。"""
    return {
        "schema_version": HUD_CONFIG_SCHEMA_VERSION,
        "diegetic_mode": True,
        "skill_mode": "score",
        "note_scan_min_rank": 6,
        "auto_check_updates": True,
        "show_changelog_after_update": True,
        "last_seen_changelog_version": "",
        "strategy_name": "training_flow",
        "follow_game_focus": True,
        "minimize_to_tray": True,
        "crowd_dict_enabled": False,
        "crowd_dict_prompted": False,
        "crowd_dict_settings_card_dismissed": False,
        "crowd_dict_pull_enabled": True,
        "crowd_dict_install_salt": "",
        "store_visual_ocr_enabled": True,
        "hud_positions": {},
        "recommendations": {key: True for key, *_ in HUD_RECOMMENDATION_SPECS},
        "focus": {
            "stat": None,
            "bonus": DEFAULT_FOCUS_BONUS,
            "last_stat": DEFAULT_FOCUS_STAT,
        },
    }


# 跨版本结构迁移表：key 为旧 schema_version，value 为将 dict 从 ver 迁至 ver+1 的幂等迁移函数。
# 未来若有字段重命名/拆分层级等结构重构，仅需递增 HUD_CONFIG_SCHEMA_VERSION 并在此注册迁移函数。
HUD_CONFIG_MIGRATIONS: dict[int, Callable[[dict], dict]] = {}


def _apply_hud_config_migrations(raw: dict) -> dict:
    """按 schema_version 顺序执行跨版本结构迁移（纯函数，不修改入参）。"""
    working = copy.deepcopy(raw)
    try:
        cur_ver = int(working.get("schema_version", 0))
    except Exception:
        cur_ver = 0
    if cur_ver < 0:
        cur_ver = 0
    while cur_ver < HUD_CONFIG_SCHEMA_VERSION:
        step = HUD_CONFIG_MIGRATIONS.get(cur_ver)
        if callable(step):
            migrated = step(working)
            if isinstance(migrated, dict):
                working = migrated
        cur_ver += 1
    working["schema_version"] = HUD_CONFIG_SCHEMA_VERSION
    return working


def get_default_hud_config_from_template(template_path: Optional[str] = None) -> dict:
    """优先从 config/hud_config.example.json 读取基准模板并与代码默认结构合并，模板不可用时回退代码默认。"""
    tpl_path = template_path or HUD_CONFIG_EXAMPLE_FILE
    try:
        if os.path.isfile(tpl_path):
            with open(tpl_path, "r", encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                return _normalize_hud_config_dict(loaded)
    except Exception:
        pass
    return get_default_hud_config()


def migrate_hud_config_dict(raw: Optional[dict]) -> tuple[dict, bool]:
    """将原始配置字典迁移并规范化到最新 schema，返回 `(normalized, changed)`。"""
    if not isinstance(raw, dict):
        return get_default_hud_config(), True
    normalized = _normalize_hud_config_dict(raw)
    return normalized, (normalized != raw)


def _normalize_skill_mode(val: object) -> str:
    m = str(val or "").strip().lower()
    return m if m in ("score", "combat") else "score"


def _normalize_note_scan_min_rank(val: object) -> int:
    try:
        rk = int(val)
    except Exception:
        return 6
    return rk if rk in (5, 6, 7) else 6


_CROWD_SALT_HEX_CHARS = frozenset("0123456789abcdef")


def _normalize_crowd_dict_install_salt(val: object) -> str:
    """规范化可重置匿名盐：仅保留 0..32 位小写 hex，其余非法内容一律归零为空串。"""
    if not isinstance(val, str):
        return ""
    s = val.strip()
    if len(s) > 32:
        return ""
    return s if all(ch in _CROWD_SALT_HEX_CHARS for ch in s) else ""


def _normalize_hud_config_dict(raw: Optional[dict]) -> dict:
    """将磁盘或调用方传入的配置字典按最新 schema 迁移并与默认开关合并规范化。"""
    normalized = get_default_hud_config()
    if not isinstance(raw, dict):
        return normalized
    raw = _apply_hud_config_migrations(raw)
    normalized["schema_version"] = HUD_CONFIG_SCHEMA_VERSION
    if "diegetic_mode" in raw:
        normalized["diegetic_mode"] = bool(raw["diegetic_mode"])
    if "skill_mode" in raw:
        normalized["skill_mode"] = _normalize_skill_mode(raw.get("skill_mode"))
    if "note_scan_min_rank" in raw:
        normalized["note_scan_min_rank"] = _normalize_note_scan_min_rank(raw.get("note_scan_min_rank"))
    if "auto_check_updates" in raw:
        normalized["auto_check_updates"] = bool(raw["auto_check_updates"])
    if "show_changelog_after_update" in raw:
        normalized["show_changelog_after_update"] = bool(raw["show_changelog_after_update"])
    if isinstance(raw.get("last_seen_changelog_version"), str):
        normalized["last_seen_changelog_version"] = raw["last_seen_changelog_version"].strip()
    if isinstance(raw.get("strategy_name"), str) and raw["strategy_name"].strip():
        normalized["strategy_name"] = normalize_strategy_name(raw["strategy_name"])
    if "follow_game_focus" in raw:
        normalized["follow_game_focus"] = bool(raw["follow_game_focus"])
    if "minimize_to_tray" in raw:
        normalized["minimize_to_tray"] = bool(raw["minimize_to_tray"])
    if "crowd_dict_enabled" in raw:
        normalized["crowd_dict_enabled"] = bool(raw["crowd_dict_enabled"])
    if "crowd_dict_prompted" in raw:
        normalized["crowd_dict_prompted"] = bool(raw["crowd_dict_prompted"])
    if "crowd_dict_settings_card_dismissed" in raw:
        normalized["crowd_dict_settings_card_dismissed"] = bool(raw["crowd_dict_settings_card_dismissed"])
    if "crowd_dict_pull_enabled" in raw:
        normalized["crowd_dict_pull_enabled"] = bool(raw["crowd_dict_pull_enabled"])
    if "crowd_dict_install_salt" in raw:
        normalized["crowd_dict_install_salt"] = _normalize_crowd_dict_install_salt(
            raw.get("crowd_dict_install_salt")
        )
    if "store_visual_ocr_enabled" in raw:
        normalized["store_visual_ocr_enabled"] = bool(raw["store_visual_ocr_enabled"])
    if "hud_positions" in raw:
        normalized["hud_positions"] = normalize_hud_positions(raw.get("hud_positions"))
    recs = raw.get("recommendations", raw)
    if isinstance(recs, dict):
        for key, *_ in HUD_RECOMMENDATION_SPECS:
            if key in recs:
                normalized["recommendations"][key] = bool(recs[key])
    if "focus" in raw:
        normalized["focus"] = _normalize_focus_dict(raw.get("focus"))
    return normalized


def is_hud_rec_enabled(cfg: Optional[dict], key: str) -> bool:
    """判断指定类别的 HUD 推荐是否开启。"""
    if not isinstance(cfg, dict):
        return True
    recs = cfg.get("recommendations", cfg)
    if not isinstance(recs, dict):
        return True
    return bool(recs.get(key, True))


def resolve_hud_rec_keys(raw_items: list[str]) -> tuple[list[str], list[str]]:
    """把 CLI 传入的英文/中文/逗号分隔开关名解析为规范 key 列表，返回 (keys, unknown_tokens)。"""
    keys = []
    unknown = []
    for raw in raw_items or []:
        for tok in str(raw).replace("，", ",").split(","):
            t = tok.strip().lower()
            if not t:
                continue
            if t in ("all", "全部", "所有", "*"):
                for k, *_ in HUD_RECOMMENDATION_SPECS:
                    if k not in keys:
                        keys.append(k)
                continue
            mapped = _HUD_REC_ALIAS_MAP.get(t)
            if mapped:
                if mapped not in keys:
                    keys.append(mapped)
            else:
                unknown.append(tok.strip())
    return keys, unknown


def print_hud_config_summary(cfg: Optional[dict] = None, header_note: str = ""):
    """以清爽表格打印当前 HUD 样式、模式与推荐开关配置。"""
    cur = cfg if isinstance(cfg, dict) else load_hud_config()
    if header_note:
        print(header_note)
    is_diegetic = bool(cur.get("diegetic_mode", True))
    style_str = "🏷️ 贴身角标 (badge)" if is_diegetic else "🃏 紧凑卡片 (card)"
    strat_key = normalize_strategy_name(cur.get("strategy_name"))
    strat_meta = get_strategy_meta(strat_key)
    strat_icon = "🧪" if strat_meta.get("experimental") else "🏀"
    strat_str = f"{strat_icon} {strat_meta['label']} ({strat_key})"
    sk_mode = _normalize_skill_mode(cur.get("skill_mode"))
    skill_str = "⚔️ 实战优先 (combat)" if sk_mode == "combat" else "🏆 评分优先 (score)"
    fc = _normalize_focus_dict(cur.get("focus"))
    if fc["stat"] is not None:
        st_nm = STAT_NAMES.get(fc["stat"], str(fc["stat"]))
        focus_str = f"🎯 {st_nm}特化 (×{fc['bonus']:.2f})"
    else:
        last_nm = STAT_NAMES.get(fc["last_stat"], "投射")
        focus_str = f"⚪ 关闭（纯评分 · 记忆: {last_nm}）"

    print(f"⚙️ 星奈 HUD 当前配置 ({get_effective_hud_config_file()})：")
    print(f"  [g] 育成流派 ：{strat_str}")
    print(f"  [s] HUD 样式 ：{style_str}")
    print(f"  [m] 选技模式 ：{skill_str}")
    print(f"  [f] 专项特化 ：{focus_str}")
    print("── 推荐开关 ──")
    for idx, (key, label, desc, _) in enumerate(HUD_RECOMMENDATION_SPECS, start=1):
        enabled = is_hud_rec_enabled(cur, key)
        mark = "✅ 开" if enabled else "⛔ 关"
        print(f"  [{idx}] {mark}  {key:<10} [{label}]  — {desc}")
    print("\n💡 快捷切换（全部实时热生效，无需重启 HUD）：")
    print("  hud set                        进入交互式数字开关菜单（最省心，免记参数）")
    print("  hud flow [自适应|训练|商店|扭蛋|小游戏] 一键切换育成流派（不带参查看当前与可选列表）")
    print("  hud style [贴身|卡片]           一键切换贴身角标 / 紧凑卡片样式")
    print("  hud skill [实战|评分]           一键切换实战优先 / 评分优先选技")
    print("  hud focus [属性|off]            开启/关闭六维专项特化（如: hud focus 投射）")
    print("  hud on/off <项...>              开关单项推荐（如: hud off 剧情 / hud on all）")


def apply_hud_strategy_cli_action(raw_args: Optional[list[str]] = None) -> int:
    """处理 CLI 育成流派切换（训练 / 商店 / 扭蛋 / 小游戏 / 自定义策略），写入 hud_config.json 热生效。"""
    cfg = load_hud_config()
    cur_key = normalize_strategy_name(cfg.get("strategy_name"))
    cur_meta = get_strategy_meta(cur_key)
    args = [str(a).strip() for a in (raw_args or []) if str(a).strip()]
    all_options = list_strategy_options()
    order = [k for k, _ in all_options]

    if not args or args[0].lower() in ("show", "status", "ls", "list"):
        icon = (
            "🤖" if cur_meta.get("is_auto")
            else ("🧩" if cur_meta.get("is_custom") else ("🧪" if cur_meta.get("experimental") else "🏀"))
        )
        print(f"🎯 当前育成流派：{icon} {cur_meta['label']} ({cur_key})")
        print("   可选流派：")
        for key, lbl in all_options:
            meta = get_strategy_meta(key)
            mark = "👉" if key == cur_key else "  "
            print(f"   {mark} {meta['short_label']:<6} ({key:<16}) — {lbl}")
        print("💡 用法: hud flow 自适应 | hud flow 扭蛋 | hud flow 训练 | hud flow custom:<文件名> | hud flow next")
        return 0

    tok0 = args[0].lower()
    if tok0 in ("next", "toggle", "sw", "切换", "轮换"):
        pos = order.index(cur_key) if cur_key in order else 0
        next_key = order[(pos + 1) % len(order)]
    else:
        next_key = resolve_strategy_name(args[0])
        if not next_key:
            print(f"❌ 无法识别的育成流派: {args[0]}")
            print("   可用流派: 自适应(auto) / 训练(training_flow) / 商店(store_flow) / 扭蛋(gacha_flow) / 小游戏(minigame_flow) / custom:<自定义策略名>")
            return 1

    cfg["strategy_name"] = next_key
    save_hud_config(cfg)
    meta = get_strategy_meta(next_key)
    icon = (
        "🤖" if meta.get("is_auto")
        else ("🧩" if meta.get("is_custom") else ("🧪" if meta.get("experimental") else "🏀"))
    )
    print(f"{icon} 育成流派已切为【{meta['label']}】({next_key})（后台 HUD 与作战室自动热生效，无需重启）。")
    if meta.get("experimental"):
        print("⚠️ 提示：该流派当前为实验性策略，如实机中发现估值或提示异常，欢迎记录回合与日志反馈一起打磨！")
    return 0


def apply_hud_style_cli_action(raw_args: Optional[list[str]] = None) -> int:
    """处理 CLI HUD 样式切换（贴身角标 diegetic_mode=True ↔ 紧凑卡片 diegetic_mode=False）。"""
    cfg = load_hud_config()
    cur_diegetic = bool(cfg.get("diegetic_mode", True))
    args = [str(a).strip() for a in (raw_args or []) if str(a).strip()]

    if args and args[0].lower() in ("show", "status", "ls"):
        cur_lbl = "🏷️ 贴身角标 (badge)" if cur_diegetic else "🃏 紧凑卡片 (card)"
        print(f"🎨 当前 HUD 样式：{cur_lbl}")
        print("💡 用法: hud style（直接切换）| hud style 贴身 | hud style 卡片")
        return 0

    if not args or args[0].lower() in ("toggle", "sw", "切换"):
        next_diegetic = not cur_diegetic
    else:
        tok = args[0].lower()
        if tok in ("diegetic", "badge", "badges", "pin", "贴身", "角标", "贴身角标", "原生", "1", "on", "true"):
            next_diegetic = True
        elif tok in ("compact", "card", "classic", "float", "floating", "卡片", "紧凑", "经典", "经典卡片", "紧凑卡片", "2", "off", "false"):
            next_diegetic = False
        else:
            print(f"❌ 无法识别的 HUD 样式: {args[0]}")
            print("   可用样式: 贴身 / 卡片（或 badge / card，不带参数直接切换）")
            return 1

    cfg["diegetic_mode"] = next_diegetic
    save_hud_config(cfg)
    if next_diegetic:
        print("🏷️ HUD 样式已切为【贴身角标】（后台 HUD 自动热切换，无需重启）。")
    else:
        print("🃏 HUD 样式已切为【紧凑卡片】（后台 HUD 自动热切换，无需重启）。")
    return 0


def apply_hud_skill_mode_cli_action(raw_args: Optional[list[str]] = None) -> int:
    """处理 CLI 选技模式切换（实战优先 combat ↔ 评分优先 score）。"""
    cfg = load_hud_config()
    cur_mode = _normalize_skill_mode(cfg.get("skill_mode"))
    args = [str(a).strip() for a in (raw_args or []) if str(a).strip()]

    if args and args[0].lower() in ("show", "status", "ls"):
        cur_lbl = "⚔️ 实战优先 (combat)" if cur_mode == "combat" else "🏆 评分优先 (score)"
        print(f"🎯 当前选技模式：{cur_lbl}")
        print("💡 用法: hud skill（直接切换）| hud skill 实战 | hud skill 评分")
        return 0

    if not args or args[0].lower() in ("toggle", "sw", "切换"):
        next_mode = "score" if cur_mode == "combat" else "combat"
    else:
        tok = args[0].lower()
        if tok in ("combat", "fight", "pvp", "battle", "实战", "打架", "实战优先"):
            next_mode = "combat"
        elif tok in ("score", "rating", "rank", "评分", "冲分", "评分优先"):
            next_mode = "score"
        else:
            print(f"❌ 无法识别的选技模式: {args[0]}")
            print("   可用模式: 实战 / 评分（或 combat / score，不带参数直接切换）")
            return 1

    cfg["skill_mode"] = next_mode
    save_hud_config(cfg)
    if next_mode == "combat":
        print("⚔️ 选技模式已切为【实战优先】（后台 HUD 自动热刷新）。")
    else:
        print("🏆 选技模式已切为【评分优先】（后台 HUD 自动热刷新）。")
    return 0


def run_hud_config_interactive_menu(input_fn: Optional[Callable[[str], str]] = None) -> int:
    """交互式 HUD 实时设置面板（零外部依赖，修改即落盘并触发后台 HUD 热刷新）。"""
    if input_fn is None and not sys.stdin.isatty():
        print_hud_config_summary(load_hud_config())
        return 0

    reader = input_fn or input
    strategy_cycle_order = [k for k, _ in list_strategy_options()]
    focus_cycle_order = list(STAT_NAMES.keys())
    spec_keys = [spec[0] for spec in HUD_RECOMMENDATION_SPECS]
    spec_labels = {spec[0]: spec[1] for spec in HUD_RECOMMENDATION_SPECS}
    banner = ""

    def _render(cur_cfg: dict, note: str = "") -> None:
        strat_key = normalize_strategy_name(cur_cfg.get("strategy_name"))
        strat_meta = get_strategy_meta(strat_key)
        strat_icon = "🧩" if strat_meta.get("is_custom") else ("🧪" if strat_meta.get("experimental") else "🏀")
        strat_now = f"{strat_icon} {strat_meta['label']}"
        is_diegetic = bool(cur_cfg.get("diegetic_mode", True))
        style_now = "🏷️ 贴身角标" if is_diegetic else "🃏 紧凑卡片"
        style_alt = "紧凑卡片" if is_diegetic else "贴身角标"
        sk_mode = _normalize_skill_mode(cur_cfg.get("skill_mode"))
        sk_now = "⚔️ 实战优先" if sk_mode == "combat" else "🏆 评分优先"
        sk_alt = "评分优先" if sk_mode == "combat" else "实战优先"
        fc = _normalize_focus_dict(cur_cfg.get("focus"))
        if fc["stat"] is not None:
            fc_now = f"🎯 {STAT_NAMES.get(fc['stat'], str(fc['stat']))}特化 (×{fc['bonus']:.2f})"
        else:
            fc_now = "⚪ 关闭（纯评分）"

        print("\n⚙️ 星奈 HUD 实时设置（改完立即热生效，直接回车退出）")
        print("──────────────────────────────────────────────")
        if note:
            print(f"  {note}")
            print("──────────────────────────────────────────────")
        print(f"  [g] 育成流派 ：{strat_now}   (敲 g 轮换 / g 扭蛋 / g 训练)")
        print(f"  [s] HUD 样式 ：{style_now}   (↔ {style_alt})")
        print(f"  [m] 选技模式 ：{sk_now}   (↔ {sk_alt})")
        print(f"  [f] 专项特化 ：{fc_now}   (敲 f 轮换 / f 投射 / f 关)")
        print("── 推荐开关 ──────────────────────────────────")
        for idx, (key, label, _, _) in enumerate(HUD_RECOMMENDATION_SPECS, start=1):
            mark = "✅ 开" if is_hud_rec_enabled(cur_cfg, key) else "⛔ 关"
            print(f"  [{idx}] {mark}  {label:<6} ({key})")
        print("──────────────────────────────────────────────")
        print("  输入编号或指令（支持组合，如 g 扭蛋 / 2 6 / s m / f 投射 / all / reset / 回车退出）")

    while True:
        cfg = load_hud_config()
        _render(cfg, banner)
        banner = ""
        try:
            raw = reader("👉 切换项: ")
        except (EOFError, KeyboardInterrupt):
            print("\n👋 设置已保存。")
            return 0

        text = str(raw or "").strip()
        if not text or text.lower() in ("q", "quit", "exit", "0", "退出"):
            print("👋 设置已保存。")
            return 0

        tokens = [t for t in text.replace("，", " ").replace(",", " ").split() if t]
        if not tokens:
            print("👋 设置已保存。")
            return 0

        changes: list[str] = []
        errors: list[str] = []
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            tl = tok.lower()
            if tl in ("r", "reset", "重置", "恢复默认"):
                cfg = get_default_hud_config()
                changes.append("全部恢复默认")
                i += 1
                continue
            if tl in ("all", "allon", "全开", "全部开启"):
                for k in spec_keys:
                    cfg["recommendations"][k] = True
                changes.append("推荐项全开")
                i += 1
                continue
            if tl in ("alloff", "全关", "全部关闭"):
                for k in spec_keys:
                    cfg["recommendations"][k] = False
                changes.append("推荐项全关")
                i += 1
                continue
            if tl in ("g", "flow", "strategy", "流派", "育成流派"):
                cur_sk_strat = normalize_strategy_name(cfg.get("strategy_name"))
                next_tok = tokens[i + 1] if (i + 1) < len(tokens) else ""
                resolved_strat = resolve_strategy_name(next_tok) if next_tok else None
                if resolved_strat:
                    cfg["strategy_name"] = resolved_strat
                    changes.append(f"流派→{get_strategy_meta(resolved_strat)['short_label']}")
                    i += 2
                    continue
                pos = strategy_cycle_order.index(cur_sk_strat) if cur_sk_strat in strategy_cycle_order else 0
                next_strat = strategy_cycle_order[(pos + 1) % len(strategy_cycle_order)]
                cfg["strategy_name"] = next_strat
                changes.append(f"流派→{get_strategy_meta(next_strat)['short_label']}")
                i += 1
                continue
            if tl in ("s", "style", "样式"):
                cfg["diegetic_mode"] = not bool(cfg.get("diegetic_mode", True))
                changes.append("样式→" + ("贴身角标" if cfg["diegetic_mode"] else "紧凑卡片"))
                i += 1
                continue
            if tl in ("m", "mode", "选技", "选技模式"):
                cur_sk = _normalize_skill_mode(cfg.get("skill_mode"))
                next_sk = "score" if cur_sk == "combat" else "combat"
                cfg["skill_mode"] = next_sk
                changes.append("选技→" + ("实战优先" if next_sk == "combat" else "评分优先"))
                i += 1
                continue
            if tl in ("f", "focus", "特化"):
                fc = _normalize_focus_dict(cfg.get("focus"))
                next_tok = tokens[i + 1].lower() if (i + 1) < len(tokens) else ""
                if next_tok in ("off", "none", "0", "关", "关闭", "clear"):
                    fc["stat"] = None
                    cfg["focus"] = fc
                    changes.append("特化→关闭")
                    i += 2
                    continue
                if next_tok in FOCUS_STAT_ALIASES:
                    fc["stat"] = FOCUS_STAT_ALIASES[next_tok]
                    fc["last_stat"] = fc["stat"]
                    cfg["focus"] = fc
                    changes.append(f"特化→{STAT_NAMES.get(fc['stat'], fc['stat'])}")
                    i += 2
                    continue
                # 不带目标属性时：关闭 -> 投射 -> 弹跳 -> 防守 -> 体能 -> 运控 -> 意识 -> 关闭 循环
                if fc["stat"] is None:
                    fc["stat"] = focus_cycle_order[0]
                    fc["last_stat"] = fc["stat"]
                    changes.append(f"特化→{STAT_NAMES.get(fc['stat'], fc['stat'])}")
                else:
                    try:
                        pos = focus_cycle_order.index(fc["stat"])
                    except ValueError:
                        pos = -1
                    if pos + 1 < len(focus_cycle_order):
                        fc["stat"] = focus_cycle_order[pos + 1]
                        fc["last_stat"] = fc["stat"]
                        changes.append(f"特化→{STAT_NAMES.get(fc['stat'], fc['stat'])}")
                    else:
                        fc["stat"] = None
                        changes.append("特化→关闭")
                cfg["focus"] = fc
                i += 1
                continue
            if tok.isdigit():
                idx = int(tok)
                if 1 <= idx <= len(spec_keys):
                    k = spec_keys[idx - 1]
                    nxt = not bool(cfg["recommendations"].get(k, True))
                    cfg["recommendations"][k] = nxt
                    changes.append(f"{spec_labels[k]}→{'开' if nxt else '关'}")
                    i += 1
                    continue
            mapped = _HUD_REC_ALIAS_MAP.get(tl)
            if mapped:
                nxt = not bool(cfg["recommendations"].get(mapped, True))
                cfg["recommendations"][mapped] = nxt
                changes.append(f"{spec_labels[mapped]}→{'开' if nxt else '关'}")
                i += 1
                continue
            errors.append(tok)
            i += 1

        if changes:
            save_hud_config(cfg)
            banner = "✅ 已热更新：" + "、".join(changes)
            if errors:
                banner += f"（忽略未知项: {', '.join(errors)}）"
        elif errors:
            banner = f"⚠️ 未识别输入: {', '.join(errors)}（可敲 g / s / m / f / 1~{len(spec_keys)} / 回车退出）"


def apply_hud_focus_cli_action(raw_args: Optional[list[str]] = None) -> int:
    """处理 CLI 专项偏科设置（如 hud focus 投射 / hud focus off / hud focus 投射 1.4）。"""
    cfg = load_hud_config()
    fc = _normalize_focus_dict(cfg.get("focus"))
    args = [str(a).strip() for a in (raw_args or []) if str(a).strip()]

    if not args or args[0].lower() in ("show", "status", "ls"):
        if fc["stat"] is not None:
            st_nm = STAT_NAMES.get(fc["stat"], str(fc["stat"]))
            print(f"🎯 当前专项特化：✅ 开启【{st_nm}】 (倍率 ×{fc['bonus']:.2f})")
        else:
            last_nm = STAT_NAMES.get(fc["last_stat"], "投射")
            print(f"🎯 当前专项特化：⚪ 关闭（纯评分模式 · 默认一键开启目标: {last_nm}，倍率 ×{fc['bonus']:.2f}）")
        print("💡 用法: hud focus 投射 | hud focus off | hud focus 投射 1.4")
        return 0

    tok0 = args[0].lower()
    if tok0 in ("off", "none", "0", "关", "关闭", "清空", "reset", "clear"):
        fc["stat"] = None
        if len(args) >= 2:
            try:
                bf = float(args[1])
                if 1.05 <= bf <= 2.0:
                    fc["bonus"] = round(bf, 2)
            except Exception:
                pass
        cfg["focus"] = fc
        save_hud_config(cfg)
        print("⚪ 已关闭专项偏科模式，切回纯总评最优推荐（HUD 自动热刷新）。")
        return 0

    if tok0 in ("on", "开", "开启"):
        fc["stat"] = fc["last_stat"] or DEFAULT_FOCUS_STAT
    elif tok0 in ("toggle", "sw", "切换"):
        fc["stat"] = None if fc["stat"] is not None else (fc["last_stat"] or DEFAULT_FOCUS_STAT)
    elif tok0 in FOCUS_STAT_ALIASES:
        fc["stat"] = FOCUS_STAT_ALIASES[tok0]
        fc["last_stat"] = fc["stat"]
    else:
        print(f"❌ 无法识别的属性名: {args[0]}")
        print("   可用属性: 投射 / 弹跳 / 防守 / 体能 / 运控 / 意识（或 off 关闭）")
        return 1

    if len(args) >= 2:
        try:
            bf = float(args[1])
            if not (1.05 <= bf <= 2.0):
                print("❌ 倍率需在 1.05 ~ 2.00 之间（推荐默认 1.35）。")
                return 1
            fc["bonus"] = round(bf, 2)
        except Exception:
            print(f"❌ 无效倍率参数: {args[1]}（请输入 1.05 ~ 2.00 之间的数字）")
            return 1

    cfg["focus"] = fc
    save_hud_config(cfg)
    if fc["stat"] is not None:
        st_nm = STAT_NAMES.get(fc["stat"], str(fc["stat"]))
        print(f"🎯 已开启【{st_nm}特化】模式（倍率 ×{fc['bonus']:.2f}，HUD 自动热刷新并重算当局角标）。")
    else:
        print("⚪ 已关闭专项偏科模式，切回纯总评模式（HUD 自动热刷新）。")
    return 0


def apply_hud_config_cli_action(action: str, items: Optional[list[str]] = None) -> int:
    """处理 CLI 对 HUD 推荐开关的查询或修改请求，返回进程退出码。"""
    if action == "show":
        print_hud_config_summary(load_hud_config())
        return 0
    if action == "reset":
        saved = save_hud_config(get_default_hud_config())
        print_hud_config_summary(saved, header_note="♻️ 已重置全部 HUD 推荐开关为默认开启。")
        return 0

    keys, unknown = resolve_hud_rec_keys(items or [])
    if unknown:
        valid = ", ".join(f"{k}({lbl})" for k, lbl, *_ in HUD_RECOMMENDATION_SPECS)
        print(f"❌ 未知推荐项: {', '.join(unknown)}")
        print(f"   可用项: {valid} 或 all")
        return 1
    if not keys:
        print("❌ 请至少指定一个推荐项（例如: story / train / weekend / shop / skill / note / secondary / all）。")
        return 1

    cfg = load_hud_config()
    recs = cfg["recommendations"]
    if action == "on":
        for k in keys:
            recs[k] = True
        note = f"✅ 已开启: {', '.join(keys)}"
    elif action == "off":
        for k in keys:
            recs[k] = False
        note = f"⛔ 已关闭: {', '.join(keys)}"
    elif action == "toggle":
        for k in keys:
            recs[k] = not bool(recs.get(k, True))
        note = f"🔄 已切换: {', '.join(keys)}"
    elif action == "only":
        key_set = set(keys)
        for k, *_ in HUD_RECOMMENDATION_SPECS:
            recs[k] = k in key_set
        note = f"🎯 已设为仅开启: {', '.join(keys)}"
    else:
        print(f"❌ 不支持的操作: {action}")
        return 1

    saved = save_hud_config(cfg)
    print_hud_config_summary(saved, header_note=note)
    return 0


def load_hud_config(
    *,
    auto_migrate: bool = True,
    create_if_missing: bool = False,
) -> dict:
    """
    读取 config/hud_config.json 并与最新 schema 默认开关合并；
    带路径锁、mtime 校验与防损坏覆写，同时同步全局专项偏科状态。
    - `auto_migrate=True`（默认）：当磁盘已有合法配置但结构落后（新增键/版本迁移/废弃键）时，
      自动保留用户已有设置并原子写回最新结构。
    - `create_if_missing=True`：当磁盘文件尚不存在时，优先依据模板与默认值自动生成初始配置。
    """
    cfg_file = get_effective_hud_config_file()
    cfg = storage_io.load_hud_config_safe(
        cfg_file,
        default_factory=get_default_hud_config_from_template if create_if_missing else get_default_hud_config,
        normalizer=_normalize_hud_config_dict,
        auto_migrate=auto_migrate,
        create_if_missing=create_if_missing,
    )
    _sync_active_focus_from_cfg(cfg)
    return cfg


def ensure_hud_config_synced() -> dict:
    """应用正式启动入口调用：文件缺失时从模板生成，结构落后时自动迁移落盘。"""
    return load_hud_config(auto_migrate=True, create_if_missing=True)


def save_hud_config(cfg: dict) -> dict:
    """规范化并带路径锁原子持久化 HUD 推荐开关与专项偏科配置到 config/hud_config.json。"""
    cfg_file = get_effective_hud_config_file()
    normalized = storage_io.save_hud_config_atomic(
        cfg if isinstance(cfg, dict) else {},
        cfg_file,
        normalizer=_normalize_hud_config_dict,
        trailing_newline=True,
    )
    _sync_active_focus_from_cfg(normalized)
    return normalized


# ---------------------------------------------------------------------------
# 雪原越冬合训（blizzard, chapter_cfg_id ∈ {6, 7}）专属静态目录与辅助函数
# 注意：严格与老剧本 ch5 目录物理隔离，绝不改动 STORE_ITEM_CATALOG 等原有字典！
# 所有会被局外训练升级/强化树改变的数值（训练裸底数、商店格数、三系 PPA、打工底薪）
# 必须优先从实时日志动态读取，本目录仅作语义映射与保底默认值。
# ---------------------------------------------------------------------------
BLIZZARD_CHAPTER_IDS = frozenset({6, 7})
BLIZZARD_LAMP_EQUIP_ID = 11010
BLIZZARD_STORE_FREE_GIFT_ID = 31222
BLIZZARD_STORE_FREE_GIFT_THRESHOLD = 5
BLIZZARD_STORE_REFRESH_ROUNDS = (0, 10, 15, 22, 29, 36, 43, 45)
BLIZZARD_ROUNDS = {
    "blizzard_rounds": (8, 21, 36),
    "match_rounds": (15, 29),
    "onsen_rounds": (22, 23, 24, 25),
    "onsen_state_id": 9903412,
    "witch_burst_rounds": (36, 42),
    "witch_burst_state_id": 9903300,
}

# 剧本双模式骨架（ch7=普通, ch6=大师；100% 实机日志实锤）
BLIZZARD_MODES: dict[int, dict] = {
    7: {
        "chapter_cfg_id": 7,
        "mode_key": "normal",
        "mode_label": "普通",
        "total_rounds": 43,
        "target_ids": (100601, 100602, 100603, 100604, 100605, 100606, 100607),
        "match_rounds": (15, 29, 43),
        "init_temp": -33,
        "blizzard_id": 4,
        "blizzard_temp_drops": (-12, -15, -10),
        "post_match_temp_drop": -10,
        "func_building_ids": (5, 6, 7),
        "summary_building_id": 1,
        "building_max_levels": {1: 15, 5: 7, 6: 7, 7: 7},
        "has_lamp_companion": False,
        "has_witch_burst": False,
        "material_to_building": {21: 7, 22: 6, 23: 5},
    },
    6: {
        "chapter_cfg_id": 6,
        "mode_key": "master",
        "mode_label": "大师",
        "total_rounds": 49,
        "target_ids": (100501, 100502, 100503, 100504, 100505, 100506, 100507, 100508, 100509),
        "match_rounds": (15, 29, 45),
        "init_temp": -35,
        "blizzard_id": 6,
        "blizzard_temp_drops": (-15, -20, -10),
        "post_match_temp_drop": -15,
        "func_building_ids": (2, 3, 4),
        "summary_building_id": 1,
        "building_max_levels": {1: 15, 2: 12, 3: 12, 4: 12},
        "has_lamp_companion": True,
        "has_witch_burst": True,
        "witch_burst_rounds": (36, 42),
        "witch_burst_state_id": 9903300,
        "material_to_building": {21: 4, 22: 3, 23: 2},
    },
}

# 温度三档常驻状态（注意 round_num == -1！）
BLIZZARD_TEMP_TIERS = (
    {"state_id": 9903400, "label": "极寒", "max_temp": -31, "min_temp": None, "train_penalty_pct": -50},
    {"state_id": 9903414, "label": "严寒", "max_temp": -21, "min_temp": -30, "train_penalty_pct": -10},
    {"state_id": 9903421, "label": "寒冷", "max_temp": None, "min_temp": -20, "train_penalty_pct": 0},
)

# 暴风雪目标双门槛：
# - R8 实机图实锤：成功 >=-20°C / 大成功 >=5°C（全属性+10, 全上限+50/+100, 全材各+10/+15）
# - R21 按剧本分轨（2026-12-25 17:09 大师 ch6 R21 实拍弹窗实锤纠偏）：
#   * 普通 ch7：成功 >=-20°C / 大成功 >=0°C（全属性+15/+30, 温泉材+40%/+60%, 全材各+10/+25, 无上限）
#   * 大师 ch6：成功 >=-20°C / 大成功 >=5°C（全属性+15/+15, 温泉材+40%/+60%, 全上限+50/+100, 全材各+10/+15）
# - R36 实机图实锤：成功 >=-20°C / 大成功 >=5°C（全属性+20, 全上限+50/+100, 全材各+10/+15）
# （顶层 success / great_success / great_minus_success 保留普通 ch7 R21 口径以向后兼容；分轨读取请调用 get_blizzard_target_threshold）
BLIZZARD_TARGET_THRESHOLDS = {
    "success": {
        "min_temp": -20,
        "all_stats": 15,
        "onsen_mat_bonus_pct": 40,
        "all_materials_each": 10,
    },
    "great_success": {
        "min_temp": 0,
        "all_stats": 30,
        "onsen_mat_bonus_pct": 60,
        "all_materials_each": 25,
    },
    "great_minus_success": {
        "all_stats_total": 90,
        "onsen_mat_bonus_pct": 20,
        "all_materials_total": 45,
    },
    "by_round": {
        8: {
            "success_min_temp": -20,
            "great_min_temp": 5,
            "success_all_stats": 10,
            "great_all_stats": 10,
            "success_all_prop_cap": 50,
            "great_all_prop_cap": 100,
            "success_materials_each": 10,
            "great_materials_each": 15,
        },
        21: {
            "success_min_temp": -20,
            "great_min_temp": 0,
            "success_all_stats": 15,
            "great_all_stats": 30,
            "success_onsen_mat_pct": 40,
            "great_onsen_mat_pct": 60,
            "success_materials_each": 10,
            "great_materials_each": 25,
            "by_chapter": {
                7: {
                    "success_min_temp": -20,
                    "great_min_temp": 0,
                    "success_all_stats": 15,
                    "great_all_stats": 30,
                    "success_onsen_mat_pct": 40,
                    "great_onsen_mat_pct": 60,
                    "success_materials_each": 10,
                    "great_materials_each": 25,
                },
                6: {
                    "success_min_temp": -20,
                    "great_min_temp": 5,
                    "success_all_stats": 15,
                    "great_all_stats": 15,
                    "success_onsen_mat_pct": 40,
                    "great_onsen_mat_pct": 60,
                    "success_all_prop_cap": 50,
                    "great_all_prop_cap": 100,
                    "success_materials_each": 10,
                    "great_materials_each": 15,
                },
            },
        },
        36: {
            "success_min_temp": -20,
            "great_min_temp": 5,
            "success_all_stats": 20,
            "great_all_stats": 20,
            "success_all_prop_cap": 50,
            "great_all_prop_cap": 100,
            "success_materials_each": 10,
            "great_materials_each": 15,
        },
    },
}

# 薪火之灯（11010）实锤参数（不套旧支援口哨 11004 经理充能逻辑）
BLIZZARD_LAMP_META = {
    "cfg_id": 11010,
    "name": "薪火之灯",
    "limited_tag": "雪原限定",
    "official_tag": "通用",
    "skill_name": "克制加深",
    "skill_desc": "回合开始，小概率大幅提升克制时的选卡威力，持续1回合",
    "lv1_friendship_bonus_pct": 1,
    "lv1_fail_rate_reduce_pct": 5,
    "lv1_intimacy": 50,
    "lv1_extra_material": 1,
    "max_friendship_bonus_pct": 8,
    "max_fail_rate_reduce_pct": 15,
    "max_intimacy": 100,
    "extra_material": 2,
    "extra_train_player_type": 2,
    "companion_mat_bonus_normal": 10,
    "companion_mat_bonus_max_trammel": 15,
    "no_lamp_mat_weekday": 3,
    "no_lamp_mat_onsen": 5,
    "building_upgrade_stat_mult": 1.2,
    "trammel_event_ids": {50: 6101002, 70: 6101004, 100: 6101006},
    "trammel_event_ids_base": {50: 6101001, 70: 6101003, 100: 6101005},
    "awake_1_max_prop_cap": 300,
    "awake_2_desc": "更易与小灯同框",
    "awake_3_gift_levels": (3, 6, 9),
}

# 材料 key <-> 功能建筑映射（全周期 0 残差对账）
BLIZZARD_MATERIAL_TO_BUILDING: dict[int, dict] = {
    21: {
        "key": 21,
        "name": "营舍",
        "ch7_build_id": 7,
        "ch6_build_id": 4,
        "state_prefix": 99104,
        "upgrade_event_prefix": 64104,
        "role": "扭蛋/小游戏 PPA",
    },
    22: {
        "key": 22,
        "name": "餐车",
        "ch7_build_id": 6,
        "ch6_build_id": 3,
        "state_prefix": 99103,
        "upgrade_event_prefix": 64103,
        "role": "商店 PPA + 升级直接给零用钱",
    },
    23: {
        "key": 23,
        "name": "球场",
        "ch7_build_id": 5,
        "ch6_build_id": 2,
        "state_prefix": 99102,
        "upgrade_event_prefix": 64102,
        "role": "训练加成",
    },
}

BLIZZARD_BUILDING_ID_META: dict[int, dict] = {
    1: {"build_id": 1, "name": "营地总览", "category": "summary", "material_key": None, "chapters": (6, 7), "max_level": 15, "auto_step_per_total_lv": 3},
    5: {"build_id": 5, "name": "球场", "category": "court", "material_key": 23, "chapters": (7,), "state_prefix": 99102, "upgrade_event_prefix": 64102},
    6: {"build_id": 6, "name": "餐车", "category": "diner", "material_key": 22, "chapters": (7,), "state_prefix": 99103, "upgrade_event_prefix": 64103},
    7: {"build_id": 7, "name": "营舍", "category": "camp", "material_key": 21, "chapters": (7,), "state_prefix": 99104, "upgrade_event_prefix": 64104},
    2: {"build_id": 2, "name": "球场", "category": "court", "material_key": 23, "chapters": (6,), "state_prefix": 99102, "upgrade_event_prefix": 64102},
    3: {"build_id": 3, "name": "餐车", "category": "diner", "material_key": 22, "chapters": (6,), "state_prefix": 99103, "upgrade_event_prefix": 64103},
    4: {"build_id": 4, "name": "营舍", "category": "camp", "material_key": 21, "chapters": (6,), "state_prefix": 99104, "upgrade_event_prefix": 64104},
}

# 每升 1 级所需材料（key 为目标等级，即 cur_level -> cur_level + 1）
BLIZZARD_BUILDING_UPGRADE_COSTS: dict[int, dict[int, int]] = {
    7: {1: 10, 2: 15, 3: 20, 4: 25, 5: 30, 6: 35, 7: 40},
    6: {1: 10, 2: 15, 3: 20, 4: 25, 5: 30, 6: 38, 7: 48, 8: 58, 9: 70, 10: 85},
}

# 三建筑 Lv.8(+80) / Lv.11(+120) 固定双维上限映射（2027-01-02 TapTap Lv.1~12 游戏内完整面板原图 + 01_01 r3 餐车 Lv.11 日志 6410311 实发 104体能+120/103防守+120 双重实锤，三栋建筑固定平分六维上限而非主控双推荐）
BLIZZARD_BUILDING_CAP_DIMS: dict[int, tuple[int, int]] = {
    23: (101, 106),  # 球场：投射、意识
    22: (104, 103),  # 餐车：体能、防守
    21: (102, 105),  # 营舍：弹跳、运控
}

# 已实锤建筑升级直接奖励（Lv.1~9 含 3★ 薪火之灯 ×1.2；Lv.10~12 实机实锤不受 3★ 灯缩放；属性在 >=1200 严格折半，双上限不折半且按 BLIZZARD_BUILDING_CAP_DIMS 固定双维发放；球场 Lv.10~12 已由 01_02 实机实锤 0 直接属性，仅剩营舍 Lv.11~12 一次性直接属性待实机日志补实，暂保守记 0）
BLIZZARD_BUILDING_UPGRADE_REWARDS: dict[str, dict[int, dict]] = {
    "court": {
        1: {"stat": 12},
        2: {"stat": 12},
        3: {"stat": 24},
        4: {"stat": 18},
        5: {"stat": 18},
        6: {"stat": 36},
        7: {"stat": 12},
        8: {"stat": 24, "dual_prop_max": 80},
        9: {"stat": 24},
        10: {},
        11: {"dual_prop_max": 120},
        12: {},
    },
    "diner": {
        1: {"gold": 24},
        2: {"gold": 24},
        3: {"gold": 36},
        4: {"gold": 24},
        5: {"gold": 24},
        6: {"gold": 60},
        7: {"gold": 24},
        8: {"gold": 24, "dual_prop_max": 80},
        9: {"gold": 120},
        10: {"gold": 20},
        11: {"gold": 20, "dual_prop_max": 120},
        12: {"gold": 100},
    },
    "camp_ch7": {
        1: {"stat": 12},
        2: {"stat": 12},
        3: {"stat": 12},
        4: {"stat": 18},
        5: {"stat": 18},
        6: {"stat": 18},
    },
    "camp_ch6": {
        1: {"stat": 12},
        2: {"stat": 12},
        3: {"stat": 24},
        4: {"stat": 18},
        5: {"stat": 18},
        6: {"stat": 36},
        7: {"stat": 24},
        8: {"stat": 12, "dual_prop_max": 80},
        9: {"stat": 24},
        10: {},
        11: {"dual_prop_max": 120},
        12: {},
    },
}

# 三栋功能建筑 Lv.3 常驻被动（2026-12-25 5 份实机日志 + 2027-01-02 游戏面板/贴吧弹窗实锤：均在 Lv.3 一次性解锁，Lv.4~12 不加码）
BLIZZARD_BUILDING_LV3_PASSIVES: dict[int, dict] = {
    22: {
        "category": "diner",
        "name": "餐车",
        "unlock_lv": 3,
        "state_id": 9910303,
        "effect_id": 9406513,
        "effect_type": 147,
        "sat_gold_bonus": 30,
        "trigger_rounds": (6, 13, 20, 27, 34, 41),
        "desc": "餐车 Lv.3 常驻被动：此后每个周六开局自动固定发 +30 零用钱（Lv.4~12 不加码）",
    },
    21: {
        "category": "camp",
        "name": "营舍",
        "unlock_lv": 3,
        "state_id": 9910403,
        "effect_id": 9406524,
        "event_id": 6001807,
        "fri_night_ps_heal": 20,
        "trigger_rounds": (5, 12, 19, 26, 33, 40),
        "desc": "营舍 Lv.3 常驻被动：此后每周五训后进周六前自动固定回 +20 精力（Lv.4~12 不加码）",
    },
    23: {
        "category": "court",
        "name": "球场",
        "unlock_lv": 3,
        "state_id": 9910203,
        "appear_effect_id": 9406012,
        "appear_effect_type": 6,
        "appear_rate_params": 100,
        "appear_rate_pct": 20,
        "extra_effect_id": 9962100,
        "extra_effect_type": 59,
        "work_gold_bonus": 20,
        "lv8_9_extra_effects": (9984701, 9984702),
        "desc": "球场 Lv.3 常驻被动：永久挂载 9406012（器材擅长出现率 +20%，params=100）与 9962100（打工零用钱 +20，effect_type=59）",
    },
}

# 球场自身训练属性加成跳档曲线（effect_type=229 主属性% / effect_type=230 副属性%；Lv.1~12 全量实机日志零误差核销，含 2027-01-02 实机 6410211/6410212 锁死 Lv.11 35/10、Lv.12 40/10）
BLIZZARD_COURT_TRAIN_BONUS_BY_LV: dict[int, tuple[int, int]] = {
    0: (0, 0),
    1: (10, 0),
    2: (10, 5),
    3: (10, 5),
    4: (15, 5),
    5: (15, 10),
    6: (20, 10),
    7: (25, 10),
    8: (25, 10),
    9: (30, 10),
    10: (35, 10),
    11: (35, 10),
    12: (40, 10),
}

# 餐车自身升级对商店各品质桶位 (2=蓝 / 3=紫 / 4=金 / 5=彩) 的 store_ppa 净增量（以大师 ch6 实机服务端真值为准：2026-12-26 358 次升级 + 2027-01-01 r3 实锤 Lv.10 全桶 +8%、Lv.11~12 全桶 +5%）
# 注：游戏内基础 UI 面板文案写 Lv.10 全+5% / Lv.11 仅双上限+120(0% PPA) / Lv.12 全+5%(累计 30%)，但大师实机日志 property_percent_add 实锤服务端暗加码为 20→28→33→38%(多 +8%)。
BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV: dict[int, dict[int, int]] = {
    1: {2: 10},
    2: {3: 10},
    3: {4: 10, 5: 10},
    4: {2: 5},
    5: {3: 5},
    6: {4: 5, 5: 5},
    7: {2: 5},
    8: {},
    9: {3: 5, 4: 5, 5: 5},
    10: {2: 8, 3: 8, 4: 8, 5: 8},
    11: {2: 5, 3: 5, 4: 5, 5: 5},
    12: {2: 5, 3: 5, 4: 5, 5: 5},
}


def get_blizzard_diner_eff_ppa_delta(target_lv: int, enhance_lv: int = 0) -> float:
    """
    返回餐车升至 target_lv 对商店属性商品篮子（蓝桶2:35% / 紫桶3:35% / 金彩桶4·5:30%）的等效 store_ppa 净增百分点：
    - 叠加 50 级强化 9957062（Lv.6 全桶 +5%，实机日志 100% 实锤）与 420 级强化（Lv.9 商店收益提升，保守 +5%）；
    - ch6 高阶 Lv.13+（320级强化上限 15）保守外推 +5.0%。
    """
    lv = int(target_lv or 0)
    enh = max(0, int(enhance_lv or 0))
    if lv <= 0:
        return 0.0
    if lv in BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV:
        deltas = BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV[lv]
        d2 = float(deltas.get(2, 0))
        d3 = float(deltas.get(3, 0))
        d45 = float(max(deltas.get(4, 0), deltas.get(5, 0)))
        eff = 0.35 * d2 + 0.35 * d3 + 0.30 * d45
    else:
        eff = 5.0
    if lv == 6 and enh >= 50:
        eff += 5.0
    elif lv == 9 and enh >= 420:
        eff += 5.0
    return round(eff, 3)


# 营舍自身升级对扭蛋/小游戏各品质桶位 (2=蓝 / 3=紫 / 4=金 / 5=彩) 的 PPA 净增量
# 依据 2027-01-02 TapTap 游戏内 Lv.1~12 面板原图（Lv.1~10 逐级累加恰为蓝/紫/金彩全 70%，与伍樱实机日志 100% 吻合；Lv.11 仅弹跳/运控上限+120，大师有无隐藏 PPA 待实机日志复核；Lv.12 全+5% 且金彩额外+5%，累计 75/75/80%）
BLIZZARD_CAMP_GACHA_PPA_DELTA_BY_LV: dict[int, dict[int, int]] = {
    1: {2: 25},
    2: {3: 25},
    3: {4: 15, 5: 15},
    4: {2: 10},
    5: {3: 10},
    6: {2: 10, 3: 10, 4: 20, 5: 20},
    7: {2: 10, 3: 10, 4: 10, 5: 10},
    8: {},
    9: {2: 10, 3: 10, 4: 20, 5: 20},
    10: {2: 5, 3: 5, 4: 5, 5: 5},
    11: {},
    12: {2: 5, 3: 5, 4: 10, 5: 10},
}


def get_blizzard_camp_eff_ppa_delta(target_lv: int, enhance_lv: int = 0) -> float:
    """
    返回营舍升至 target_lv 对扭蛋/小游戏属性篮子（蓝桶2:20% / 紫桶3:30% / 金彩桶4·5:50%）的等效 PPA 净增百分点：
    - 叠加强化树节点：290 级（Lv.3 扭蛋与小游戏收益小幅提升，保守 +5%）、160 级（Lv.6 提升，保守 +5%）、340 级（Lv.9 提升，保守 +5%）；
    - ch6 高阶 Lv.13+（320级强化上限 15）保守外推 +5.0%。
    """
    lv = int(target_lv or 0)
    enh = max(0, int(enhance_lv or 0))
    if lv <= 0:
        return 0.0
    if lv in BLIZZARD_CAMP_GACHA_PPA_DELTA_BY_LV:
        deltas = BLIZZARD_CAMP_GACHA_PPA_DELTA_BY_LV[lv]
        d2 = float(deltas.get(2, 0))
        d3 = float(deltas.get(3, 0))
        d45 = float(max(deltas.get(4, 0), deltas.get(5, 0)))
        eff = 0.20 * d2 + 0.30 * d3 + 0.50 * d45
    else:
        eff = 5.0
    if lv == 3 and enh >= 290:
        eff += 5.0
    elif lv == 6 and enh >= 160:
        eff += 5.0
    elif lv == 9 and enh >= 340:
        eff += 5.0
    return round(eff, 3)


# 三建筑 Lv.6 / Lv.9 自带跨流派常驻加成（2026-12-26 5 份实机日志 tlv=1~110 交叉实锤：9958615~9958618 无需 100/390 级强化即自带生效）
BLIZZARD_BUILTIN_CROSS_BUILDING_LINKS: dict[int, dict[int, dict]] = {
    6: {
        22: {
            "target_lv": 6,
            "effect_id": 9958618,
            "source_id": 99013,
            "kind": "train_main_pct",
            "pct": 10,
            "sub_pct": 0,
            "verified": True,
            "desc": "餐车 Lv.6 自带 ➔ 训练主属性永久 +10%",
        },
        23: {
            "target_lv": 6,
            "effect_id": (9958616, 9958617),
            "source_id": 99012,
            "kind": "gacha_minigame_ppa_pct",
            "pct": 10,
            "verified": True,
            "desc": "球场 Lv.6 自带 ➔ 扭蛋与小游戏永久 +10% PPA",
        },
        21: {
            "target_lv": 6,
            "effect_id": 9958615,
            "source_id": 99015,
            "kind": "store_ppa_pct",
            "pct": 5,
            "verified": True,
            "desc": "营舍 Lv.6 自带 ➔ 商店全桶永久 +5% PPA",
        },
    },
    9: {
        23: {
            "target_lv": 9,
            "effect_id": 9958615,
            "source_id": 99011,
            "kind": "store_ppa_pct",
            "pct": 5,
            "verified": True,
            "desc": "球场 Lv.9 自带 ➔ 商店全桶永久 +5% PPA",
        },
        22: {
            "target_lv": 9,
            "effect_id": (9958616, 9958617),
            "source_id": 99014,
            "kind": "gacha_minigame_ppa_pct",
            "pct": 10,
            "verified": True,
            "desc": "餐车 Lv.9 自带 ➔ 扭蛋与小游戏永久 +10% PPA",
        },
        21: {
            "target_lv": 9,
            "effect_id": 9958618,
            "source_id": None,
            "kind": "train_main_pct",
            "pct": 10,
            "sub_pct": 0,
            "verified": False,
            "desc": "营舍 Lv.9 自带 ➔ 训练主属性互抬 +10%（对称稳健建模，待 Lv.9 日志复核）",
        },
    },
}

# 强化树 100 级 (Lv.6，9957019/20/23 -> 9980001~9980005) / 390 级 (Lv.9) 额外叠加跨建筑联动（2026-12-26 tlv=96 vs 110 双局实机实锤）
BLIZZARD_CROSS_BUILDING_LINKS: dict[int, dict[int, dict]] = {
    100: {
        22: {
            "target_lv": 6,
            "effect_id": (9980004, 9980005),
            "source_id": 99021,
            "kind": "train_main_pct",
            "pct": 10,
            "sub_pct": 5,
            "verified": True,
            "desc": "100级强化·餐车 Lv.6 额外叠加 ➔ 训练主属性 +10%、副属性 +5%",
        },
        23: {
            "target_lv": 6,
            "effect_id": (9980002, 9980003),
            "source_id": 99020,
            "kind": "gacha_minigame_ppa_pct",
            "pct": 4,
            "verified": True,
            "desc": "100级强化·球场 Lv.6 额外叠加 ➔ 扭蛋与小游戏再 +4% PPA（含自带共 +14%）",
        },
        21: {
            "target_lv": 6,
            "effect_id": 9980001,
            "source_id": 99022,
            "kind": "store_ppa_pct",
            "pct": 18,
            "verified": True,
            "desc": "100级强化·营舍 Lv.6 额外叠加 ➔ 商店全桶再 +18% PPA（含自带共 +23%）",
        },
    },
    390: {
        23: {
            "target_lv": 9,
            "effect_id": None,
            "source_id": None,
            "kind": "store_ppa_pct",
            "pct": 10,
            "verified": False,
            "desc": "390级强化·球场 Lv.9 额外叠加 ➔ 商店再叠 +10% PPA（待 tlv>=390 日志实测精确值）",
        },
        22: {
            "target_lv": 9,
            "effect_id": None,
            "source_id": None,
            "kind": "gacha_minigame_ppa_pct",
            "pct": 10,
            "verified": False,
            "desc": "390级强化·餐车 Lv.9 额外叠加 ➔ 扭蛋/小游戏互抬 +10% PPA（待 tlv>=390 日志复核）",
        },
        21: {
            "target_lv": 9,
            "effect_id": None,
            "source_id": None,
            "kind": "train_main_pct",
            "pct": 10,
            "sub_pct": 0,
            "verified": False,
            "desc": "390级强化·营舍 Lv.9 额外叠加 ➔ 训练主属性互抬 +10%（待 tlv>=390 日志复核）",
        },
    },
}

# 3★ 薪火之灯 3/6/9 级馈赠表（6307101~08 实证 + 官方图文；属性同样受 1200 折半）
BLIZZARD_LAMP_3STAR_GIFTS: dict[str, dict[int, dict]] = {
    "court": {
        3: {"event_tag": "6307101", "all_equip_trammel": 5, "desc": "全队器材熟练度 +5"},
        6: {"state_id": 9307101, "appear_rate_pct": 10, "desc": "永久状态 9307101：出现率 +10%"},
        9: {"state_id": 9307102, "crit_bonus_pct": 10, "desc": "永久状态 9307102：暴击 +10%"},
    },
    "diner": {
        3: {"gold": 50, "desc": "零用钱 +50（前3级45材料含升级共吐134金）"},
        6: {"gold": 100, "desc": "零用钱 +100（官方图文）"},
        9: {"gold": 150, "desc": "零用钱 +150（官方图文）"},
    },
    "camp": {
        3: {"random_stat": 50, "desc": "随机属性 +50（吃 1200 折半）"},
        6: {"dual_rec_stat": 50, "desc": "双推荐属性各 +50（吃 1200 折半）"},
        9: {"all_stat": 30, "desc": "全属性 +30（官方图文，吃 1200 折半）"},
    },
}

# 雪原商店 108 种 31xxx 道具目录（31000～31130 与老剧本 92 种严格 1:1 双射 + 31200/31202/31204/31206/31208/31212/31216/31220/31222/31223/31224/31226 及强化Ⅰ升级档 31227/31228/31229/31231；12/24～12/31 实机日志与截图双交叉全量验真）
# 重要：每项必须保留 orig_price（岚山吟子补货判定严格看 orig_price > 0，绝不看折后价！）
# 雪原商店 PPA 精确公式（12/29 36/36 本地 + 11/11 线上零误差实锤）：
#   raw = base + (base * store_ppa[bucket]) // 100 + (base * eff66_s2) // 100 -> >=1200 再 //2
#   桶位按品质分流：2=蓝 / 3=紫(+) / 4=金(++) / 5=彩
BLIZZARD_STORE_ITEM_CATALOG: dict[int, dict] = {
    31000: {
        "name": "精力饮料",
        "cat": "stamina",
        "orig_price": 30,
        "ps": 20,
        "uses_store_ppa": False,
        "rarity": "blue",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "⚡精力+20（30金，实机日志买2瓶72→112即+40实锤）",
    },
    31001: {
        "name": "精力饮料+",
        "cat": "stamina",
        "orig_price": 50,
        "ps": 45,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "⚡精力+45（50金，实机日志50→95/95→130实锤）",
    },
    31002: {
        "name": "精力饮料++",
        "cat": "stamina",
        "orig_price": 70,
        "ps": 70,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "⚡精力+70（70金，对应1003严格双射同系尾号）",
    },
    31007: {
        "name": "全能饮料",
        "cat": "stat",
        "orig_price": 70,
        "mode": "all_6",
        "stat": 0,
        "per_stat": 3,
        "gain": 18,
        "uses_store_ppa": True,
        "ppa_bucket": 2,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🍹全属性+3（六维共+18，70金，12/24 18:52实机截图实锤，吃商店PPA[2]）",
    },
    31008: {
        "name": "全能饮料+",
        "cat": "stat",
        "orig_price": 110,
        "mode": "all_6",
        "stat": 0,
        "per_stat": 6,
        "gain": 36,
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "🍹全属性+6（六维共+36，110金，日志实见5次价格/库存吻合，对应1022双射，吃商店PPA[3]）",
    },
    31009: {
        "name": "全能饮料++",
        "cat": "stat",
        "orig_price": 150,
        "mode": "all_6",
        "stat": 0,
        "per_stat": 10,
        "gain": 60,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "🍹全属性+10（六维共+60，150金，对应1023严格双射，吃商店PPA[4]）",
    },
    31011: {
        "name": "专属饮料",
        "cat": "stat",
        "orig_price": 60,
        "mode": "rec_2",
        "stat": 0,
        "per_stat": 10,
        "gain": 20,
        "uses_store_ppa": True,
        "ppa_bucket": 2,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🍹两个推荐属性各+10（共+20，60金，实机截图确认吃商店PPA+15%泡泡+1）",
    },
    31012: {
        "name": "专属饮料+",
        "cat": "stat",
        "orig_price": 100,
        "mode": "rec_2",
        "stat": 0,
        "per_stat": 20,
        "gain": 40,
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🍹两个推荐属性各+20（共+40，100金，31011同系升级款，吃商店PPA[3]）",
    },
    31013: {
        "name": "专属饮料++",
        "cat": "stat",
        "orig_price": 130,
        "mode": "rec_2",
        "stat": 0,
        "per_stat": 30,
        "gain": 60,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "🍹两个推荐属性各+30（共+60，130金，对应1033严格双射，吃商店PPA[4]）",
    },
    31015: {
        "name": "偶然饮料",
        "cat": "stat",
        "orig_price": 30,
        "mode": "rand_1",
        "stat": 0,
        "gain": 10,
        "uses_store_ppa": True,
        "ppa_bucket": 2,
        "tier": "T2",
        "verified_from_log": True,
        "desc": "✨随机1属性+10（30金，实机截图确认原名「偶然饮料」，吃商店PPA[2]）",
    },
    31016: {
        "name": "偶然饮料+",
        "cat": "stat",
        "orig_price": 50,
        "mode": "rand_1",
        "stat": 0,
        "gain": 20,
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T2",
        "inferred_from_bijection": True,
        "desc": "✨随机1属性+20（50金，对应31015升档，实机分桶日志锁定吃商店PPA[3]）",
    },
    31017: {
        "name": "偶然饮料++",
        "cat": "stat",
        "orig_price": 60,
        "mode": "rand_1",
        "stat": 0,
        "gain": 30,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "✨随机1属性+30（60金，吃商店PPA[4]；实测ppa=10%得运控+33/防守+16[折半]）",
    },
    # 六维属性秘籍系列（步长 4：+0 蓝=+20/60金 吃PPA[2], +1 紫=+40/100金 吃PPA[3], +2 金=+60/130金 吃PPA[4]）
    31019: {"name": "投射秘籍", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 101, "gain": 20, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T2", "verified_from_log": True, "desc": "💪投射+20（60金，吃商店PPA[2]）"},
    31020: {"name": "投射秘籍+", "cat": "stat", "orig_price": 100, "mode": "single", "stat": 101, "gain": 40, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T2", "verified_from_log": True, "desc": "💪投射+40（100金，紫档吃商店PPA[3]）"},
    31021: {"name": "投射秘籍++", "cat": "stat", "orig_price": 130, "mode": "single", "stat": 101, "gain": 60, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T2", "verified_from_log": True, "desc": "💪投射+60（130金，金档吃商店PPA[4]）"},
    31023: {"name": "弹跳秘籍", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 102, "gain": 20, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T1", "verified_from_log": True, "desc": "💪弹跳+20（60金，蓝档吃商店PPA[2]）"},
    31024: {"name": "弹跳秘籍+", "cat": "stat", "orig_price": 100, "mode": "single", "stat": 102, "gain": 40, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T1", "verified_from_log": True, "desc": "💪弹跳+40（100金，紫档吃商店PPA[3]）"},
    31025: {"name": "弹跳秘籍++", "cat": "stat", "orig_price": 130, "mode": "single", "stat": 102, "gain": 60, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T1", "verified_from_log": True, "desc": "💪弹跳+60（130金，金档吃商店PPA[4]）"},
    31027: {"name": "防守秘籍", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 103, "gain": 20, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T1", "verified_from_log": True, "desc": "💪防守+20（60金，蓝档吃商店PPA[2]）"},
    31028: {"name": "防守秘籍+", "cat": "stat", "orig_price": 100, "mode": "single", "stat": 103, "gain": 40, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T1", "verified_from_log": True, "desc": "💪防守+40（100金，紫档吃商店PPA[3]）"},
    31029: {"name": "防守秘籍++", "cat": "stat", "orig_price": 130, "mode": "single", "stat": 103, "gain": 60, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T1", "verified_from_log": True, "desc": "💪防守+60（130金，金档吃商店PPA[4]）"},
    31031: {"name": "运控秘籍", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 105, "gain": 20, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T2", "verified_from_log": True, "desc": "💪运控+20（60金，蓝档吃商店PPA[2]）"},
    31032: {"name": "运控秘籍+", "cat": "stat", "orig_price": 100, "mode": "single", "stat": 105, "gain": 40, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T2", "verified_from_log": True, "desc": "💪运控+40（100金，紫档吃商店PPA[3]）"},
    31033: {"name": "运控秘籍++", "cat": "stat", "orig_price": 130, "mode": "single", "stat": 105, "gain": 60, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T2", "verified_from_log": True, "desc": "💪运控+60（130金，金档吃商店PPA[4]）"},
    31035: {"name": "体能秘籍", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 104, "gain": 20, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T1", "verified_from_log": True, "desc": "💪体能+20（60金，蓝档吃商店PPA[2]）"},
    31036: {"name": "体能秘籍+", "cat": "stat", "orig_price": 100, "mode": "single", "stat": 104, "gain": 40, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T1", "verified_from_log": True, "desc": "💪体能+40（100金，紫档吃商店PPA[3]）"},
    31037: {"name": "体能秘籍++", "cat": "stat", "orig_price": 130, "mode": "single", "stat": 104, "gain": 60, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T1", "verified_from_log": True, "desc": "💪体能+60（130金，金档吃商店PPA[4]）"},
    31039: {"name": "意识秘籍", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 106, "gain": 20, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T1", "verified_from_log": True, "desc": "💪意识+20（60金，蓝档吃商店PPA[2]）"},
    31040: {"name": "意识秘籍+", "cat": "stat", "orig_price": 100, "mode": "single", "stat": 106, "gain": 40, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T1", "verified_from_log": True, "desc": "💪意识+40（100金，紫档吃商店PPA[3]）"},
    31041: {"name": "意识秘籍++", "cat": "stat", "orig_price": 130, "mode": "single", "stat": 106, "gain": 60, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T1", "verified_from_log": True, "desc": "💪意识+60（130金，金档实机分桶日志锁定吃商店PPA[4]）"},
    31043: {
        "name": "器材手册+",
        "cat": "bond",
        "orig_price": 100,
        "trammel_gain": 10,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🔧未满熟练器材+10（100金，实机日志R21全队trammel+10实锤）",
    },
    31044: {
        "name": "器材手册++",
        "cat": "bond",
        "orig_price": 110,
        "trammel_gain": 15,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🔧未满熟练器材+15（110金，实机日志trammel 64→79实锤）",
    },
    31045: {
        "name": "器材手册",
        "cat": "bond",
        "orig_price": 80,
        "trammel_gain": 5,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "blue",
        "tier": "T2",
        "inferred_from_bijection": True,
        "desc": "🔧未满熟练器材+5（80金，日志实见34次价格/库存吻合，对应1113严格双射）",
    },
    31047: {
        "name": "大乐透",
        "cat": "gold",
        "orig_price": 60,
        "gold_min": 20,
        "gold_max": 200,
        "gold_ev": 110.0,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "💰随机获得20~200零用钱（原价60金，均值约110金；实机日志与截图双重实锤吃商店效果加成）",
    },
    31049: {
        "name": "神之庇佑",
        "cat": "buff",
        "subcat": "zero_fail",
        "orig_price": 70,
        "state_id": 205,
        "days": 2,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "blue",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🔰2天内训练必定成功（70金，12/24 18:55实机截图二次实锤）",
    },
    31050: {
        "name": "神之庇佑+",
        "cat": "buff",
        "subcat": "zero_fail",
        "orig_price": 100,
        "state_id": 205,
        "days": 3,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🔰3天内训练必定成功（100金，R36实机截图原文实锤）",
    },
    31051: {
        "name": "神之庇佑++",
        "cat": "buff",
        "subcat": "zero_fail",
        "orig_price": 120,
        "state_id": 205,
        "days": 4,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🔰4天内训练必定成功（120金，31050同系4天款）",
    },
    31053: {
        "name": "酸奶",
        "cat": "stamina",
        "orig_price": 100,
        "ps": 60,
        "stat_delta": 10,
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "⚡精力+60+随机属性+10（100金，属性吃商店PPA[3]；实测ppa=50%过1200得+7）",
    },
    31054: {
        "name": "酸奶+",
        "cat": "stamina",
        "orig_price": 130,
        "ps": 100,
        "stat_delta": 20,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "⚡精力+100+随机属性+20（130金，日志实见2次价格/库存吻合，对应1142双射，金档属性吃商店PPA[4]）",
    },
    31056: {
        "name": "老板的赠礼(50金)",
        "cat": "free",
        "orig_price": 0,
        "ps": 0,
        "gold_gain": 50,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁0金白嫖送50金（原价0，不触发岚山补货）",
    },
    31057: {
        "name": "老板的赠礼+(80金)",
        "cat": "free",
        "orig_price": 0,
        "ps": 0,
        "gold_gain": 80,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁0金白嫖送80金（原价0，不触发岚山补货）",
    },
    31059: {
        "name": "怪味饮料",
        "cat": "stamina",
        "orig_price": 25,
        "ps": 15,
        "max_ps": 30,
        "is_gamble": True,
        "uses_store_ppa": False,
        "rarity": "blue",
        "tier": "T2",
        "verified_from_log": True,
        "desc": "🎲50%概率精力+30/或无事发生（25金，期望+15体；实测+30）",
    },
    31060: {
        "name": "怪味饮料+",
        "cat": "stamina",
        "orig_price": 40,
        "ps": 30,
        "max_ps": 60,
        "is_gamble": True,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🎲50%概率精力+60/或无事发生（40金，期望+30体；实测R33 58→118即+60）",
    },
    31061: {
        "name": "怪味饮料++",
        "cat": "stamina",
        "orig_price": 50,
        "ps": 45,
        "max_ps": 90,
        "is_gamble": True,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🎲50%概率精力+90/或无事发生（50金，期望+45体；R33实机截图原文实锤）",
    },
    31063: {
        "name": "大师课程",
        "cat": "teammate",
        "orig_price": 60,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "blue",
        "tier": "T2",
        "inferred_from_bijection": True,
        "desc": "👥所有队友全属性+5（60金，对应1171严格双射）",
    },
    31064: {
        "name": "大师课程+",
        "cat": "teammate",
        "orig_price": 100,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T2",
        "inferred_from_bijection": True,
        "desc": "👥所有队友全属性+10（100金，对应1172严格双射）",
    },
    31065: {
        "name": "大师课程++",
        "cat": "teammate",
        "orig_price": 130,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T2",
        "inferred_from_bijection": True,
        "desc": "👥所有队友全属性+20（130金，对应1173严格双射）",
    },
    31067: {
        "name": "器材指导书",
        "cat": "buff",
        "subcat": "equip_boost_free",
        "orig_price": 100,
        "state_id": 301,
        "crit_bonus_pct": 20,
        "days": 3,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📘3天内器材暴击加成+20%·不加耗体（100金，日志实见3次价格/库存吻合，对应1181严格双射）",
    },
    31068: {
        "name": "器材指导书+",
        "cat": "buff",
        "subcat": "equip_boost_free",
        "orig_price": 130,
        "state_id": 302,
        "crit_bonus_pct": 30,
        "days": 4,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📘4天内器材暴击加成+30%·不加耗体（130金，日志实见1次价格/库存吻合，对应1182严格双射）",
    },
    31070: {
        "name": "特训牛奶",
        "cat": "buff",
        "subcat": "ps_discount",
        "orig_price": 50,
        "state_id": 303,
        "days": 3,
        "discount_pct": 40,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🔥3天训练耗体-40%（50金，实机挂载state_id=303/round_num=3实锤）",
    },
    31071: {
        "name": "特训牛奶+",
        "cat": "buff",
        "subcat": "ps_discount",
        "orig_price": 60,
        "state_id": 304,
        "days": 4,
        "discount_pct": 60,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T0",
        "inferred_from_bijection": True,
        "desc": "🔥4天训练耗体-60%（60金，日志实见2次价格/库存吻合，对应1192严格双射）",
    },
    31073: {
        "name": "苦味饮料",
        "cat": "stamina",
        "orig_price": 60,
        "ps": 80,
        "stat_delta": -10,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "⚡精力+80但扣属性10（60金，实测54→130截断、体能606→596即-10）",
    },
    31074: {
        "name": "苦味饮料+",
        "cat": "stamina",
        "orig_price": 100,
        "ps": 100,
        "stat_delta": -15,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "⚡精力+100但扣属性15（100金，日志实见5次价格/库存吻合，对应1202严格双射）",
    },
    31076: {
        "name": "特调专属饮料",
        "cat": "stat",
        "orig_price": 60,
        "mode": "rec_1",
        "stat": 0,
        "gain": 20,
        "uses_store_ppa": True,
        "ppa_bucket": 2,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🍹随机1个推荐属性+20（60金，31077同系蓝档，吃商店PPA[2]）",
    },
    31077: {
        "name": "特调专属饮料+",
        "cat": "stat",
        "orig_price": 100,
        "mode": "rec_1",
        "stat": 0,
        "gain": 40,
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🍹随机1个推荐属性+40（100金，紫档吃商店PPA[3]）",
    },
    31078: {
        "name": "特调专属饮料++",
        "cat": "stat",
        "orig_price": 130,
        "mode": "rec_1",
        "stat": 0,
        "gain": 60,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🍹随机1个推荐属性+60（130金，31077同系金档，吃商店PPA[4]）",
    },
    31080: {
        "name": "投射教科书",
        "cat": "facility",
        "orig_price": 100,
        "train_idx": 1,
        "lv_gain": 1,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈1号投射训练等级+1（100金，日志实见10次，对应13010严格双射）",
    },
    31081: {
        "name": "投射教科书+",
        "cat": "facility",
        "orig_price": 150,
        "train_idx": 1,
        "lv_gain": 2,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈1号投射训练等级+2（150金，对应13020严格双射）",
    },
    31083: {
        "name": "摇摆专属饮料",
        "cat": "stat",
        "orig_price": 60,
        "mode": "rec_2",
        "stat": 0,
        "per_stat": 10,
        "gain": 20,
        "uses_store_ppa": True,
        "ppa_bucket": 2,
        "tier": "T1",
        "verified_from_log": True,
        "verified_from_screenshot": True,
        "desc": "🍹摇摆专属饮料（60金，卡面+10笔日志实锤：两个推荐属性随机+5~15，数学期望双推各+10/共+20，吃商店PPA[2]）",
    },
    31084: {
        "name": "摇摆专属饮料+",
        "cat": "stat",
        "orig_price": 100,
        "mode": "dual_observed",
        "stat": 0,
        "per_stat": 15,
        "gain": 30,
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T1",
        "verified_from_log": True,
        "verified_from_screenshot": True,
        "observed_stats": (102, 104),
        "observed_note": "2026-12-31 截图实锤真名『摇摆专属饮料+』、卡面『两个推荐属性随机+15~25』（store_ppa[3]=43% 时橙泡+6=floor(15×0.43) 吻合紫档桶3）；早期 ch6 岚山吟子连购2次记录(102+104, raw各16/22)留档待与模式调整(dual_observed→rec_2)一并复核",
        "desc": "🍹摇摆专属饮料+（100金，截图实锤：两个推荐属性随机+15~25；暂保原 conservative per_stat=15 口径未改EV模型，紫档吃商店PPA[3]）",
    },
    31085: {
        "name": "双维特调饮++",
        "cat": "stat",
        "orig_price": 130,
        "mode": "rec_2",
        "stat": 0,
        "per_stat": 25,
        "gain": 50,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T1",
        "inferred_from_bijection": True,
        "inferred_range": True,
        "desc": "🍹双维药++（130金，日志实见1次，对应13033双射保守按双各+25待截图复核，金档吃商店PPA[4]）",
    },
    31087: {
        "name": "弹跳教科书",
        "cat": "facility",
        "orig_price": 100,
        "train_idx": 2,
        "lv_gain": 1,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈2号弹跳训练等级+1（100金，日志实见价格/库存吻合，对应14010严格双射）",
    },
    31088: {
        "name": "弹跳教科书+",
        "cat": "facility",
        "orig_price": 150,
        "train_idx": 2,
        "lv_gain": 2,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈2号弹跳训练等级+2（150金，日志实见价格/库存吻合，对应14020严格双射）",
    },
    31090: {
        "name": "防守教科书",
        "cat": "facility",
        "orig_price": 100,
        "train_idx": 3,
        "lv_gain": 1,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈3号防守训练等级+1（100金，日志实见价格/库存吻合，对应15010严格双射）",
    },
    31091: {
        "name": "防守教科书+",
        "cat": "facility",
        "orig_price": 150,
        "train_idx": 3,
        "lv_gain": 2,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈3号防守训练等级+2（150金，日志实见价格/库存吻合，对应15020严格双射）",
    },
    31093: {
        "name": "体能教科书",
        "cat": "facility",
        "orig_price": 100,
        "train_idx": 4,
        "lv_gain": 1,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈4号体能训练等级+1（100金，步长3同系，对应16010严格双射）",
    },
    31094: {
        "name": "体能教科书+",
        "cat": "facility",
        "orig_price": 150,
        "train_idx": 4,
        "lv_gain": 2,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈4号体能训练等级+2（150金，步长3同系，对应16020严格双射）",
    },
    31096: {
        "name": "运控教科书",
        "cat": "facility",
        "orig_price": 100,
        "train_idx": 5,
        "lv_gain": 1,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈5号运控训练等级+1（100金，日志实见价格/库存吻合，对应17010严格双射）",
    },
    31097: {
        "name": "运控教科书+",
        "cat": "facility",
        "orig_price": 150,
        "train_idx": 5,
        "lv_gain": 2,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈5号运控训练等级+2（150金，日志实见价格/库存吻合，对应17020严格双射）",
    },
    31099: {
        "name": "意识教科书",
        "cat": "facility",
        "orig_price": 100,
        "train_idx": 6,
        "lv_gain": 1,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "📈6号意识训练等级+1（100金，12/24 18:55实机截图实锤）",
    },
    31100: {
        "name": "意识教科书+",
        "cat": "facility",
        "orig_price": 150,
        "train_idx": 6,
        "lv_gain": 2,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "inferred_from_bijection": True,
        "desc": "📈6号意识训练等级+2（150金，对应18020严格双射）",
    },
    31103: {
        "name": "器材指导教程",
        "cat": "buff",
        "subcat": "equip_boost_ps",
        "orig_price": 100,
        "state_id": 337,
        "crit_bonus_pct": 40,
        "days": 3,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T0",
        "verified_from_log": True,
        "desc": "💿3天内器材暴击训练收益+40%·耗体+10%（100金，R33实机截图原文实锤）",
    },
    31104: {
        "name": "器材指导教程+",
        "cat": "buff",
        "subcat": "equip_boost_ps",
        "orig_price": 120,
        "state_id": 337,
        "crit_bonus_pct": 40,
        "days": 4,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T0",
        "verified_from_log": True,
        "desc": "💿4天内器材暴击训练收益+40%·耗体+10%（120金，实机日志R20挂载state_id=337/round_num=4实锤）",
    },
    31106: {
        "name": "同心护符",
        "cat": "buff",
        "subcat": "teammate_emoji",
        "orig_price": 100,
        "state_id": 420,
        "days": 5,
        "ps": 0,
        "uses_store_ppa": False,
        "rarity": "purple",
        "tier": "T0",
        "inferred_from_bijection": True,
        "desc": "🧧5天内全队友训练表情+5%加成（100金，日志实见2次价格/库存吻合，对应21010严格双射）",
    },
    # 奇妙六维秘籍系列（对应 22010..22062，步长 4：+0 蓝45金 PPA[2]、+1 紫60金 PPA[3]、+2 金70金 PPA[4]）
    31108: {"name": "奇妙投射秘籍", "cat": "stat", "orig_price": 45, "mode": "single", "stat": 101, "gain": 15, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T2", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机投射（45金，保守期望+15待蓝档截图定精确区间，吃商店PPA[2]）"},
    31109: {"name": "奇妙投射秘籍+", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 101, "gain": 25, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T2", "inferred_from_bijection": True, "desc": "🎲随机投射+20～30（期望+25，60金，紫档吃商店PPA[3]）"},
    31110: {"name": "奇妙投射秘籍++", "cat": "stat", "orig_price": 70, "mode": "single", "stat": 101, "gain": 30, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T2", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机投射（70金，保守期望+30待金档截图定精确区间，金档吃商店PPA[4]）"},
    31112: {"name": "奇妙弹跳秘籍", "cat": "stat", "orig_price": 45, "mode": "single", "stat": 102, "gain": 15, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T1", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机弹跳（45金，保守期望+15待蓝档截图定精确区间，吃商店PPA[2]）"},
    31113: {"name": "奇妙弹跳秘籍+", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 102, "gain": 25, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T1", "inferred_from_bijection": True, "desc": "🎲随机弹跳+20～30（期望+25，60金，紫档吃商店PPA[3]）"},
    31114: {"name": "奇妙弹跳秘籍++", "cat": "stat", "orig_price": 70, "mode": "single", "stat": 102, "gain": 30, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T1", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机弹跳（70金，日志实见5次，保守期望+30待金档截图定精确区间，金档吃商店PPA[4]）"},
    31116: {"name": "奇妙防守秘籍", "cat": "stat", "orig_price": 45, "mode": "single", "stat": 103, "gain": 15, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T1", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机防守（45金，保守期望+15待蓝档截图定精确区间，吃商店PPA[2]）"},
    31117: {"name": "奇妙防守秘籍+", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 103, "gain": 25, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T1", "inferred_from_bijection": True, "desc": "🎲随机防守+20～30（期望+25，60金，紫档吃商店PPA[3]）"},
    31118: {"name": "奇妙防守秘籍++", "cat": "stat", "orig_price": 70, "mode": "single", "stat": 103, "gain": 30, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T1", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机防守（70金，保守期望+30待金档截图定精确区间，金档吃商店PPA[4]）"},
    31120: {"name": "奇妙运控秘籍", "cat": "stat", "orig_price": 45, "mode": "single", "stat": 105, "gain": 15, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T2", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机运控（45金，保守期望+15待蓝档截图定精确区间，吃商店PPA[2]）"},
    31121: {"name": "奇妙运控秘籍+", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 105, "gain": 25, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T2", "inferred_from_bijection": True, "desc": "🎲随机运控+20～30（期望+25，60金，紫档吃商店PPA[3]）"},
    31122: {"name": "奇妙运控秘籍++", "cat": "stat", "orig_price": 70, "mode": "single", "stat": 105, "gain": 30, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T2", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机运控（70金，保守期望+30待金档截图定精确区间，金档吃商店PPA[4]）"},
    31124: {"name": "奇妙体能秘籍", "cat": "stat", "orig_price": 45, "mode": "single", "stat": 104, "gain": 15, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T1", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机体能（45金，保守期望+15待蓝档截图定精确区间，吃商店PPA[2]）"},
    31125: {"name": "奇妙体能秘籍+", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 104, "gain": 25, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T1", "verified_from_log": True, "desc": "🎲随机体能+20～30（期望+25，60金，紫档吃商店PPA[3]）"},
    31126: {"name": "奇妙体能秘籍++", "cat": "stat", "orig_price": 70, "mode": "single", "stat": 104, "gain": 30, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T1", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机体能（70金，保守期望+30待金档截图定精确区间，金档吃商店PPA[4]）"},
    31128: {"name": "奇妙意识秘籍", "cat": "stat", "orig_price": 45, "mode": "single", "stat": 106, "gain": 15, "uses_store_ppa": True, "ppa_bucket": 2, "tier": "T1", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机意识（45金，保守期望+15待蓝档截图定精确区间，吃商店PPA[2]）"},
    31129: {"name": "奇妙意识秘籍+", "cat": "stat", "orig_price": 60, "mode": "single", "stat": 106, "gain": 25, "uses_store_ppa": True, "ppa_bucket": 3, "tier": "T1", "verified_from_log": True, "desc": "🎲随机意识+20～30（期望+25，60金，紫档吃商店PPA[3]）"},
    31130: {"name": "奇妙意识秘籍++", "cat": "stat", "orig_price": 70, "mode": "single", "stat": 106, "gain": 30, "uses_store_ppa": True, "ppa_bucket": 4, "tier": "T1", "inferred_from_bijection": True, "inferred_range": True, "desc": "🎲随机意识（70金，保守期望+30待金档截图定精确区间，金档吃商店PPA[4]）"},
    31200: {
        "name": "牧场牛奶",
        "cat": "stamina",
        "orig_price": 70,
        "ps": 60,
        "stat_delta": 30,
        "mode": "rec_1",
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🥛精力+60+随机1个推荐属性+30（70金，12/24 19:28实机截图实锤吃商店PPA橙色泡泡+3）",
    },
    31202: {
        "name": "招牌三明治",
        "cat": "stat",
        "orig_price": 150,
        "mode": "all_6",
        "stat": 0,
        "per_stat": 13,
        "gain": 78,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🥪全属性+13（六维共+78，150金，金框吃商店PPA[4]）",
    },
    31204: {
        "name": "自选三明治",
        "cat": "stat",
        "orig_price": 130,
        "mode": "rec_2",
        "stat": 0,
        "per_stat": 40,
        "gain": 80,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🥪两个推荐属性各+40（共+80，130金，金框；12/29 sPPA={2:43,3:43,4:38,5:38} 实收27锁定吃商店PPA[4]）",
    },
    31206: {
        "name": "盲盒三明治",
        "cat": "stat",
        "orig_price": 60,
        "mode": "rand_1",
        "stat": 0,
        "gain": 40,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🥪随机1属性+40（60金，金框；12/26 sPPA={2:65,3:60,4:60} 实收34锁定吃商店PPA[4]）",
    },
    31208: {
        "name": "年货福袋",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 20,
        "gold_gain": 20,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 4,  # 金框，2027-01-03实机+20(+2)@sPPA[4]=10%及全盘4/5桶恒同锁定金桶4
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁随机一个属性+20，零用钱+20（无划线原价故orig_price=0，金框吃商店PPA[4]；2027-01-03实机实锤可被羽田升阶20→30，属性吃sPPA[4]+eff66实收floor(30×1.35)=+40、零用钱仅吃eff66不吃sPPA实收floor(30×1.25)=+37零误差）",
    },
    31212: {
        "name": "巧克力夹心薄饼",
        "cat": "stamina",
        "orig_price": 130,
        "ps": 120,
        "stat_delta": 30,
        "uses_store_ppa": True,
        "ppa_bucket": 4,  # R10实机sPPA={2:15%,3:15%,4:10%,5:10%}下卡面+30(+3)=10%吃4/5桶，待跨局复核4与5分流
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🍪精力+120+随机1属性+30（130金，强化120级进阶雪原特殊商品；12/27实机截图+日志实锤sPPA={2:15%,3:15%,4:10%,5:10%}下卡面+30(+3)=10%吃4/5桶，暂记ppa_bucket=4）",
    },
    31216: {
        "name": "拉丝昆布汁",
        "cat": "stat",
        "orig_price": 50,
        "mode": "rand_1",
        "stat": 0,
        "gain": 55,
        "uses_store_ppa": True,
        "ppa_bucket": 4,  # 12/29 实机截图 sPPA={2..5:86%} 火焰泡+25=floor(30×0.86) 实锤吃商店PPA，金框记桶4
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🥤随机1属性+30～80（期望+55，原价50金，金框吃商店PPA[4]；12/29 实机截图+25火焰泡与实买折半+60零误差实锤，众包26设备原价一致）",
    },
    31218: {
        "name": "烤甘薯",
        "cat": "stat",
        "orig_price": 60,
        "ps_cap_delta": 10,
        "uses_store_ppa": False,
        "rarity": "gold",
        "tier": "T1",
        "verified_from_log": True,
        "desc": "🍠本局精力上限+10（原价60金，金框不吃商店PPA；2027-01-03 实机R7折后30金×1截图与22设备曝光实锤）",
    },
    31220: {
        "name": "苦荞茶",
        "cat": "stat",
        "orig_price": 100,
        "mode": "rand_1",
        "stat": 0,
        "gain": 100,
        "ps_cap_delta": -10,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🍵本局精力上限-10，随机1属性+100（原价100金，金框吃商店PPA[4]；12/31实机截图+100(+86)火焰泡与连买2杯ps_max 130→120→110双证）",
    },
    31222: {
        "name": "买5赠礼(随机+20)",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 20,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 2,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁买满5件赠送0元随机1属性+20（原价0不触发补货，吃商店PPA[2]；实测+22/+11[折半]）",
    },
    31223: {
        "name": "神秘补给箱(随机+30)",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 30,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁买5后再买10件（累计15件）赠送0元紫卡随机1属性+30（原价0不触发补货，吃商店PPA[3]；12/29 sPPA[3]=78%+eff66=12%过1200实收(30+23+3)//2=28零误差）",
    },
    31224: {
        "name": "神秘补给箱(随机+40)",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 40,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁累计买满30件赠送0元金卡随机1属性+40（原价0不触发补货，吃商店PPA[4]与羽田升阶+40→+50）",
    },
    31226: {
        "name": "神秘补给箱(随机+40)",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 40,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁累计买满60件赠送0元金卡随机1属性+40（原价0不触发补货，吃商店PPA[4]）",
    },
    31227: {
        "name": "买5赠礼(随机+30)",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 30,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 2,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁强化Ⅰ(total_lv>=190)买满5件赠送0元随机1属性+30（原价0不触发补货，吃商店PPA[2]；12/31实机3笔零误差：+37/+58[降旗，证伪桶3·4]/+81[羽田升阶45+降旗]）",
    },
    31228: {
        "name": "神秘补给箱(随机+45)",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 45,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 3,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁强化Ⅰ(total_lv>=190)累计买满15件赠送0元紫卡随机1属性+45（原价0不触发补货，吃商店PPA[3]；12/31实机3笔零误差：+56/+51/+56[证伪桶2]）",
    },
    31229: {
        "name": "豪华补给箱(随机+60)",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 60,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁强化Ⅰ(total_lv>=190)累计买满30件赠送0元金卡随机1属性+60（原价0不触发补货，吃商店PPA[4]；Issue#67实拍+60(+46)及12/31实机3笔零误差：+115[降旗]/+110[羽田75，证伪桶2]/+46[羽田75折半，证伪桶2]）",
    },
    31231: {
        "name": "豪华补给箱(随机+60)",
        "cat": "stat",
        "orig_price": 0,
        "mode": "rand_1",
        "stat": 0,
        "gain": 60,
        "is_free_gift": True,
        "uses_store_ppa": True,
        "ppa_bucket": 4,
        "tier": "T0",
        "verified_from_log": True,
        "desc": "🎁强化Ⅰ(total_lv>=190)累计买满60件赠送0元金卡随机1属性+60（原价0不触发补货，吃商店PPA[4]；12/31实机3笔折半零误差：+53/+55[羽田75，证伪桶2]/+64[羽田75]）",
    },
}

# 雪原扭蛋 30xxx 编号映射（3 份 132MB 实机日志 76 个 ID 全量交叉验真：实锤 + 双端夹逼同系列推演；73/76=96.1% 覆盖）
# 底层规律：按老 ID 顺序紧凑重排 + 删掉雪原废弃蛋，形成分段恒定线性平移。
# - 30001..30024 -> 1..24（全属性/六维蓝+30/紫+48/金+72/精力恢复；实拍 30005/30009/30010/30011/30015/30021，实买 30003/30018/30021/30023）
# - 30025..30027 -> 31..33（训练增强 蓝60/紫80/金100，偏移 -6；30025=31 2026-12-25 00:03 实机截图实锤，30026/30027 被 30025=31 与 30028=40 双端夹死且实测原价 80/100 零反例）
# - 30028..30045 -> 40..57（六维升级包 蓝Lv+1/+20、紫Lv+2/+30、金Lv+3/+40；实拍 30030/30034，实买 30044 触发 focus_levels 升级+运控+40×PPA）
# - 30046..30048 -> 58..60（每周补助 60/80/90 金，偏移 -12；30048=60 伍樱实机日志实锤 state_id=502 每周+140金，30046/30047 紧接 30028..45 同偏移且实测原价零反例）
# - 30051 -> 76（球员位置：随机获得1个新的位置，队友属性大幅提升，主控0属性；实机路径 {30051, 30119, 30202} (+68/+151)，30202 为换位陷阱蛋2阶绝非笔记彩蛋！）
# - 30052 -> 82（笔记继承 T0 真神彩蛋；FRIEND L175749 实买触发十余连 initactor 六维暴涨 +119..+218；增强 30120）
# - 30053 -> 95（小游戏强化 · 紫 80 金，后续每次小游戏+20体能；2026-12-29 众包 10 设备 + 1 阶 30121 6 设备全票共识实锤，trans_id_list=[30053,30121] 走 +68）
# - 30054 -> 96（小游戏强化+ · 金 100 金，本局所有小游戏额外获得30点体能·队友属性大幅提升；2026-12-28 Issue #50 实机截图+日志 100% 实锤，感谢 Sebastian；1 阶增强 30122 走 +68）
# - 30056 -> 104（意识暴涨 · 金 100 金，意识大幅提升·永久锁意识训；2026-12-29 众包 6 设备 + 1 阶 30124 4 设备全票共识，trans_id_list=[30056,30124] 走 +68；待 1 张实机截图复核雪原是否与 30057 同样由 +250 下调为 +200）
# - 30057 -> 30057（防守暴涨 · 金 100 金，雪原实锤下调为防守+200·永久锁防守训；2026-12-25 00:10 实机截图 L1749602 实锤）
# - 30058 -> 106（随机加成 · 金 100 金，随机一项属性+80；2026-12-25 00:06 实机截图 L1697297 实锤）
# - 30059 -> 107（精力补充 · 金 100 金，精力上限+10并恢复所有精力；2026-12-25 00:01 & 00:10 双实机截图 L1638969/L1749614 实锤）
# - 30061..30064 -> 109..112（弹跳/防守/体能/运控专注 · 蓝 60 金，偏移 -48，耗光精力·对应属性+48；30061=109 与 30064=112 [2026-12-25 02:47 截图+L2123018] 双端实锤，30062/30063 双端夹死且实测原价全 60 金）
# - 30065..30070 -> 113..118（六维+100 彩蛋；FRIEND L631849 实买 30070 精准得意识 100×1.45+8=+153，2026-12-25 00:06 实拍 30070）
# - 30139..30144 -> 1119..1124（精力转换六维 · 蓝 60 金，偏移 -980，紧接 30145..147->1125..1127；30141/30142 实机截图实锤，30139/30140/30143/30144 同系列推演且全员实测原价 60 金）
# - 30145 -> 1125（推荐属性 · 蓝 60 金，两项推荐属性+15；2026-12-24 23:17 实机截图 L1416304 实锤）
# - 30146 -> 1126（推荐属性+ · 紫 80 金，两项推荐属性+24；2026-12-24 伍樱 17.9MB 日志 {30146,30228,30240} 实买双推暴涨实锤）
# - 30147 -> 1127（推荐属性++ · 金 100 金，两项推荐属性+36；2026-12-25 00:03 实机截图 L1641747 + 伍樱 {30147,30229,30241} 双实锤）
# - 30148 -> 10143（意识猛增 · 金 100 金，意识+100·接下来1周锁意识训；2026-12-25 实机截图 + 2026-12-26 路径 {30148, 30150, 30230} (+2/+82) 实锤）
# - 30149 -> 10144（防守猛增 · 金 100 金，防守+100·接下来1周锁防守训；2026-12-26 实机日志实锤购入当场挂 state_id=345, round_num=8 + 路径 {30149, 30151, 30231} (+2/+82)）
# - 30152 -> 10151（超前消费 · 金 100 金，立刻得300金·打工基础-60；2026-12-24 实机截图 + 日志实锤）
# 🚨 严禁猜映（未实锤 ID）：
# - 30055 / 30060：30060 在 3 份日志 3/3 次均为 100 金（且老 #108 全库 0 次出现），绝非 60 金蓝蛋「投射专注」；30055 待实机/众包核销；
# - 30203..30207：对应 30052..30057 超增强段含 1 处未实锤跳号，严禁靠 -150 盲推，待实机 trans_id_list 核销。
BLIZZARD_GASHAPON_ID_MAP: dict[int, int] = {
    **{30000 + i: i for i in range(1, 25)},
    **{30025 + i: 31 + i for i in range(3)},
    **{30028 + i: 40 + i for i in range(18)},
    **{30046 + i: 58 + i for i in range(3)},
    30051: 76,
    30052: 82,
    30053: 95,
    30054: 96,
    30056: 104,
    30057: 30057,
    30058: 106,
    30059: 107,
    **{30061 + i: 109 + i for i in range(4)},
    **{30065 + i: 113 + i for i in range(6)},
    **{30139 + i: 1119 + i for i in range(6)},
    30145: 1125,
    30146: 1126,
    30147: 1127,
    30148: 10143,
    30149: 10144,
    30152: 10151,
    # 雪原专属新扭蛋实锤 ID（仅限实机截图+日志双证，严禁凭纯 OCR 映射老 ID）：
    # - 30303=金「冰湖冬钓++」随机1项推荐属性+36~128（2027-01-01 实机截图+R42实买日志双证，自动覆盖 +12 增强 30315 与 +24 超增强 30327；
    #   蓝 30301「冰湖冬钓」与紫 30302「冰湖冬钓+」同为单推区间蛋，绝非双推 #1125/#1126，待补实机区间上限后独立建档，现走本地 OCR 区间解析）
    # - 30307=紫「以寒淬骨」；30309=彩「极光献祭」→30901；30311=紫「高端购物」（均自动覆盖 +12/+24 升阶）
    30303: 30303,
    30307: 30307,
    30309: 30901,
    30311: 30311,
}


def resolve_blizzard_gashapon_base_and_tier(
    cid: int,
    trans_id_list=None,
) -> tuple[Optional[int], int]:
    """将雪原实锤 30xxx 扭蛋（含增强/超增强）反解为 `(base_cfg_id, upgrade_tier)`；未实锤 ID 返回 `(None, 0)`。

    解码优先级（48 条实机日志升阶路径零反例实锤）：
    1. 优先读服务端下发的 `trans_id_list = [原始ID, 增强ID[, 超增强ID]]`；
    2. 次查静态基表 `BLIZZARD_GASHAPON_ID_MAP`（原始 0 阶）；
    3. 再按四段实锤偏移反解增强/超增强：
       - 段 1 (`30001..30048`): 增强 `+70` (`30071..30118`) / 超增强 `+153` (`30154..30201`)；
       - 段 2 (`30051..30070`): 增强 `+68` (`30119..30138`)；超增强 `30202 -> (76, 2)` 显式映射（实锤 `{30051,30119,30202}`），`30208..30220` 走 `-150`（覆盖 `30058..30070`），`30203..30207` 含跳号留空防误映；
       - 段 3 (`30145..30147`): 增强 `+82` (`30227..30229`) / 超增强 `+94` (`30239..30241`)（实锤 `{30146,30228,30240}` / `{30147,30229,30241}`）；
       - 段 4 (`30148..30149` 意识/防守猛增): 增强 `+2` (`30150/30151`) / 超增强 `+82` (`30230/30231`)（实锤 `{30148,30150,30230}` / `{30149,30151,30231}`）；
       - 段 5 (`30301..30312` 雪原专属新蛋族): 增强 `+12` (`30313..30324`) / 超增强 `+24` (`30325..30336`)（2026-12-29 实机日志 10 条路径零反例实锤，如 `{30307,30319,30331}`、`{30302,30314,30326}`、`{30311,30323,30335}`）。
    """
    if trans_id_list and isinstance(trans_id_list, (list, tuple)) and len(trans_id_list) >= 2:
        try:
            orig0 = int(trans_id_list[0] or 0)
        except (TypeError, ValueError):
            orig0 = 0
        base0 = BLIZZARD_GASHAPON_ID_MAP.get(orig0)
        if base0 is not None:
            return base0, min(2, len(trans_id_list) - 1)
        # 若 trans_id_list[0] 本身已是 1 阶增强（如伍樱实机 [30133, 30215] 由 1 阶再升 2 阶），
        # 严禁提前 return (None, 0)，继续回落按 cid 走四段实锤偏移解码！
    try:
        cid_i = int(cid or 0)
    except (TypeError, ValueError):
        return None, 0
    base = BLIZZARD_GASHAPON_ID_MAP.get(cid_i)
    if base is not None:
        return base, 0
    if 30071 <= cid_i <= 30118:
        b = BLIZZARD_GASHAPON_ID_MAP.get(cid_i - 70)
        if b is not None:
            return b, 1
    elif 30154 <= cid_i <= 30201:
        b = BLIZZARD_GASHAPON_ID_MAP.get(cid_i - 153)
        if b is not None:
            return b, 2
    elif 30119 <= cid_i <= 30138:
        b = BLIZZARD_GASHAPON_ID_MAP.get(cid_i - 68)
        if b is not None:
            return b, 1
    elif cid_i == 30202:
        return 76, 2
    elif 30208 <= cid_i <= 30220:
        b = BLIZZARD_GASHAPON_ID_MAP.get(cid_i - 150)
        if b is not None:
            return b, 2
    elif 30227 <= cid_i <= 30229:
        b = BLIZZARD_GASHAPON_ID_MAP.get(cid_i - 82)
        if b is not None:
            return b, 1
    elif 30239 <= cid_i <= 30241:
        b = BLIZZARD_GASHAPON_ID_MAP.get(cid_i - 94)
        if b is not None:
            return b, 2
    elif cid_i == 30150:
        return 10143, 1
    elif cid_i == 30151:
        return 10144, 1
    elif cid_i == 30230:
        return 10143, 2
    elif cid_i == 30231:
        return 10144, 2
    elif 30313 <= cid_i <= 30324:
        b = BLIZZARD_GASHAPON_ID_MAP.get(cid_i - 12)
        if b is not None:
            return b, 1
    elif 30325 <= cid_i <= 30336:
        b = BLIZZARD_GASHAPON_ID_MAP.get(cid_i - 24)
        if b is not None:
            return b, 2
    return None, 0


def resolve_blizzard_gashapon_base_id(cid: int) -> Optional[int]:
    """将雪原实锤 30xxx 扭蛋 cfg_id（含增强/超增强）映射回基础 GASHAPON_CFG_NOTES ID；未实锤 30xxx 返回 None 走安全中性兜底。"""
    return resolve_blizzard_gashapon_base_and_tier(cid)[0]


# 雪原周末新建筑与选项（实机地名：9=湖边步道, 10=渔港食堂, 11=林中小屋, 12=商业街；底薪优先读实时 work_data！）
BLIZZARD_WEEKEND_BUILDINGS: dict[int, dict] = {
    9: {"building_id": 9, "name": "湖边步道", "category": "rest", "legacy_equiv": 1},
    10: {"building_id": 10, "name": "渔港食堂", "category": "work", "legacy_equiv": 8},
    11: {"building_id": 11, "name": "林中小屋", "category": "minigame", "legacy_equiv": 3},
    12: {"building_id": 12, "name": "商业街", "category": "gashapon", "legacy_equiv": 6},
}

BLIZZARD_WEEKEND_OPTIONS: dict[tuple[int, int], dict] = {
    (9, 102): {
        "building_id": 9,
        "option_id": 102,
        "name": "后山鹿道",
        "ps_gain": 40,
        "gold_min": 20,
        "gold_max": 60,
        "gold_avg": 40,
        "gives_stat": False,
        "desc": "湖边步道·前往后山鹿道：⚡精力+40 + 20~60零用钱（期望+40金，0属性）",
    },
    (9, 103): {"building_id": 9, "option_id": 103, "name": "大休", "ps_gain": 90, "gives_stat": False, "desc": "湖边步道大休：⚡精力+90"},
    (10, 104): {"building_id": 10, "option_id": 104, "name": "轻打工", "ps_cost": 0, "default_base_salary": 80, "salary_from_work_data": True, "desc": "渔港食堂轻打工（默认底薪80，优先读实时work_data）"},
    (10, 105): {"building_id": 10, "option_id": 105, "name": "重打工", "ps_cost": 25, "default_base_salary": 130, "salary_from_work_data": True, "desc": "渔港食堂重打工（-25体，默认底薪130，优先读实时work_data）"},
    (11, 106): {"building_id": 11, "option_id": 106, "name": "林中小屋", "desc": "进入小游戏选择（吃 edu_mini_game_data.property_percent_add）"},
    (12, 17): {"building_id": 12, "option_id": 17, "name": "商业街", "desc": "进入30xxx扭蛋三选一（吃 edu_team_building_data.property_percent_add）"},
}


def is_blizzard_chapter(chapter_cfg_id) -> bool:
    """判断给定 chapter_cfg_id 是否属于雪原越冬合训剧本（6=大师 / 7=普通）。"""
    try:
        return int(chapter_cfg_id) in BLIZZARD_CHAPTER_IDS
    except (TypeError, ValueError):
        return False


def get_blizzard_mode(chapter_cfg_id) -> Optional[dict]:
    """返回雪原剧本模式配置 dict（非雪原剧本返回 None）。"""
    try:
        cid = int(chapter_cfg_id)
    except (TypeError, ValueError):
        return None
    return BLIZZARD_MODES.get(cid)


def get_blizzard_building_cost(chapter_cfg_id, cur_level: int) -> Optional[int]:
    """返回雪原功能建筑从 cur_level 升至 cur_level+1 所需材料；满级或非雪原返回 None。"""
    costs = BLIZZARD_BUILDING_UPGRADE_COSTS.get(int(chapter_cfg_id)) if is_blizzard_chapter(chapter_cfg_id) else None
    if not costs:
        return None
    return costs.get(int(cur_level) + 1)


def get_blizzard_material_building(chapter_cfg_id, mat_key: int) -> Optional[int]:
    """返回雪原材料 key (21/22/23) 在对应模式 (ch7/ch6) 下的功能 build_id。"""
    mode = get_blizzard_mode(chapter_cfg_id)
    if not mode:
        return None
    return mode["material_to_building"].get(int(mat_key))


def get_blizzard_temp_tier(temp_c: int) -> dict:
    """按摄氏温度返回对应的温度档位与训练主副属性惩罚百分比。"""
    t = int(temp_c)
    if t <= -31:
        return dict(BLIZZARD_TEMP_TIERS[0])
    if t <= -21:
        return dict(BLIZZARD_TEMP_TIERS[1])
    return dict(BLIZZARD_TEMP_TIERS[2])


def get_blizzard_target_threshold(chapter_cfg_id, target_round: int) -> dict:
    """按剧本模式 (ch6 大师 / ch7 普通) 与暴风雪轮次 (8 / 21 / 36) 返回分轨后的双门槛与奖励字典。"""
    base = (BLIZZARD_TARGET_THRESHOLDS.get("by_round") or {}).get(int(target_round)) or {}
    by_ch = base.get("by_chapter")
    if isinstance(by_ch, dict):
        try:
            cid = int(chapter_cfg_id)
        except (TypeError, ValueError):
            cid = 7
        if cid in by_ch:
            return dict(by_ch[cid])
    return {k: v for k, v in base.items() if k != "by_chapter"}


def calc_blizzard_store_boosted(
    base_val: int,
    ppa_pct: int,
    eff66_pct: int = 0,
    extra_pct: int = 0,
) -> int:
    """
    雪原商店属性增益（未过 1200 折半前）的精确整数结算（2026-12-29 36/36 本地 + 11/11 线上零误差实锤）：
    - `store_ppa[bucket]` 与商店通用效果 `eff66`（「物超所值！」）各自独立 `floor(base * pct / 100)` 后求和；
    - 可选 `extra_pct`（如岚山补货加成）同样按整数项累加。
    """
    b = max(0, int(base_val or 0))
    p = max(0, int(ppa_pct or 0))
    e66 = max(0, int(eff66_pct or 0))
    ex = max(0, int(extra_pct or 0))
    return b + (b * p) // 100 + (b * e66) // 100 + (b * ex) // 100


def apply_blizzard_ppa(
    base_val: int,
    ppa_pct: int,
    cur_prop: int,
    prop_cap: Optional[int] = None,
    *,
    eff66_pct: int = 0,
    extra_pct: int = 0,
) -> int:
    """
    雪原三系 PPA 精确结算：
    1. 先算 boosted = base + (base * ppa_pct) // 100 + (base * eff66_pct) // 100 + (base * extra_pct) // 100
       （实机零误差证实 store_ppa 与 eff66 各自独立 floor 后再求和，//2 仍在求和之后）
    2. 再按 1200 分段折半（<1200 全额，>=1200 部分 // 2）
    3. 若提供 prop_cap 则做上限硬截断
    """
    boosted = calc_blizzard_store_boosted(base_val, ppa_pct, eff66_pct=eff66_pct, extra_pct=extra_pct)
    cur = int(cur_prop or 0)
    if cur >= 1200:
        net = boosted // 2
    elif cur + boosted > 1200:
        below = 1200 - cur
        above = boosted - below
        net = below + (above // 2)
    else:
        net = boosted
    if prop_cap is not None and prop_cap > 0:
        net = max(0, min(net, int(prop_cap) - cur))
    return max(0, net)


# 公开符号别名（供同仓其他模块无私有导入地引用；旧 _xxx 名称仅在模块内部与 live_coach 门面本地兼容）
SafeOutputStream = _SafeOutputStream
load_character_db = _load_character_db
ACTIVE_FOCUS_CFG = _ACTIVE_FOCUS_CFG
ACTIVE_FOCUS_SOURCE_SIG = _ACTIVE_FOCUS_SOURCE_SIG
EQUIP_PREF_STAT_CACHE = _EQUIP_PREF_STAT_CACHE
normalize_focus_dict = _normalize_focus_dict
sync_active_focus_from_cfg = _sync_active_focus_from_cfg
refresh_active_focus_if_stale = _refresh_active_focus_if_stale
get_equip_pref_stat = _get_equip_pref_stat
get_equip_pref_stat_by_name = _get_equip_pref_stat_by_name
EQUIP_POOL_CACHE = _EQUIP_POOL_CACHE
get_whistle_awake_level = _get_whistle_awake_level
MOCHIZUKI_PS_THRESH_BY_LV = _MOCHIZUKI_PS_THRESH_BY_LV
CLARICE_PS_THRESH_BY_LV = _CLARICE_PS_THRESH_BY_LV
deep_merge_coords = _deep_merge_coords
HUD_REC_ALIAS_MAP = _HUD_REC_ALIAS_MAP
normalize_skill_mode = _normalize_skill_mode
normalize_hud_config_dict = _normalize_hud_config_dict
