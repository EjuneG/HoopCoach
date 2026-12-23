#!/usr/bin/env python3
"""
edu_state_machine.py — 育成状态机、日志增量解析与 14 视图模式裁决。
单向分层 L3b：仅依赖标准库、edu_log_parser 与 coach_catalogs。
"""

from __future__ import annotations

import re
from typing import Any, Optional

from coach_catalogs import CHARACTER_DB
from edu_log_parser import parse_train_cmd_block

# =============================================================================
# 预编译正则表（消除高频 update_state_from_token / update_ui_state_from_line 运行时编译与标志位按位或开销）
# =============================================================================
_RE_EDU_MANAGER = re.compile(
    r"edu_manager\s*=\s*\{energy_cnt\s*=\s*(\d+),explosive_cnt\s*=\s*(\d+),max_explosive_cnt\s*=\s*(\d+)\}"
)
_RE_ACTIVE_STATE = re.compile(r"operating_status\s*=\s*(\d+),\s*round_num\s*=\s*(\d+),\s*state_id\s*=\s*(\d+)")
_RE_EMPTY_TASK_LIST = re.compile(r"task_list\s*=\s*\{\s*\}")
_RE_GOLD_TASK = re.compile(
    r"left_round\s*=\s*(\d+),\s*task_cfg_id\s*=\s*(\d+),\s*task_progress\s*=\s*(\d+),\s*task_status\s*=\s*(\d+)"
)
_RE_FOCUS_LEVELS = re.compile(r"focus_levels\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}", re.S)
_RE_TRAIN_COUNTS = re.compile(r"train_counts\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}", re.S)
_RE_TRAIN_UP_NEED = re.compile(r"train_up_need_counts\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}", re.S)
_RE_KV_UINT = re.compile(r"key\s*=\s*(\d+),\s*value\s*=\s*(\d+)")
_RE_KV_POS = re.compile(r"key\s*=\s*(\d+),\s*value\s*=\s*([1-9]\d*)")
_RE_SUP_FULL_AWK = re.compile(
    r"awake_level\s*=\s*(\d+),\s*break_level\s*=\s*(\d+),\s*card_id\s*=\s*(\d+),\s*cfg_id\s*=\s*(\d+)"
)
_RE_SUP_CARD_CFG = re.compile(r"card_id\s*=\s*(\d+),\s*cfg_id\s*=\s*(\d+)")
_RE_SUP_TRAMMEL = re.compile(r"card_id\s*=\s*(\d+),(?:[^{}]|\{[^{}]*\})*?trammel\s*=\s*(\d+)", re.S)
_RE_WHISTLE_EFFECT = re.compile(
    r"effect_cfg_id\s*=\s*(11004\d+|10109|10110|10111)\b.*?source_data\s*=\s*\{source_id\s*=\s*(\d+),\s*source_type\s*=\s*1\}",
    re.S,
)
_RE_COMPANY_SUP = re.compile(r"company_supactor_tbl\s*=\s*\{([^}]*)\}")
_RE_NOTE_ENTRY = re.compile(
    r"entry_type\s*=\s*([12]),\s*entry_value\s*=\s*\{property_id\s*=\s*\d+,\s*property_value\s*=\s*(\d+)\}"
)
_RE_INITACTOR_START = re.compile(r"(?:^|\s)initactor\s*=\s*\{")
_RE_INITACTOR_END = re.compile(r"\n  \w+\s*=|\n\}")
_RE_CFG_ID = re.compile(r"\bcfg_id\s*=\s*(\d+)")
_RE_TALENT_TBL = re.compile(r"talent_tbl\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}", re.S)
_RE_TEAM_MATE_START = re.compile(r"team_mate_map\s*=\s*\{")
_RE_TEAM_MATE_ENTRY = re.compile(
    r"cfg_id\s*=\s*(\d+).*?talent_tbl\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}",
    re.S,
)
_RE_DOUMEKI_2 = re.compile(
    r"effect_cfg_id\s*=\s*(?:1013002|1013012|1013022|100430)\b[^{}]*source_data\s*=\s*\{[^{}]*\bsource_id\s*=\s*1013\b",
    re.S,
)
_RE_DOUMEKI_1 = re.compile(
    r"effect_cfg_id\s*=\s*(?:1013001|1013011)\b[^{}]*source_data\s*=\s*\{[^{}]*\bsource_id\s*=\s*1013\b",
    re.S,
)
# 扭蛋流核心全员（含陪练）开局效果块严格匹配：同一子项内 source_type=3 & source_id=<char_id>，
# 解决实机 team_mate_map.talent_tbl 不下发 5 位心结 ID 导致 1★/2★ 技能（千圣/羽濑川/先斗/卧云/和歌/野上/春澄/近江/和泉）与 Lv1..7 核心天赋漏识的问题。
# 仅针对扭蛋流角色白名单触发，严格保证训练流角色 0.000 零漂移。
_GACHA_EFFECT_STAR_CIDS = frozenset({1003, 1004, 1008, 1021, 1025, 1027, 1029, 1032, 1033, 1036, 1037})
_RE_CHAR_EFFECT_SRC3 = re.compile(
    r"effect_cfg_id\s*=\s*(\d+)\b[^{}]*source_data\s*=\s*\{\s*source_id\s*=\s*(\d+)\s*,\s*source_type\s*=\s*3\s*\}",
    re.S,
)
# characters.json 实锤的扭蛋流角色核心天赋 effect_cfg_id -> (char_id, core_talent_lv 1..7)
_GACHA_CORE_EFFECT_TO_LV: dict[int, tuple[int, int]] = {
    **{101700 + lv: (1003, lv) for lv in range(1, 8)},  # 近江 1003: 101701..101707
    **{102102 + lv: (1004, lv) for lv in range(1, 8)},  # 和泉 1004: 102103..102109
    **{103701 + lv: (1021, lv) for lv in range(1, 8)},  # 千圣 1021: 103702..103708
    **{102300 + lv: (1025, lv) for lv in range(1, 8)},  # 春澄 1025: 102301..102307
    **{102700 + lv: (1027, lv) for lv in range(1, 3)},  # 1027: 102701..102702
    **{103200 + lv: (1029, lv) for lv in range(1, 8)},  # 羽濑川 1029: 103201..103207
    **{100904 + lv: (1032, lv) for lv in range(1, 8)},  # 先斗 1032: 100905..100911
    **{101800 + lv: (1033, lv) for lv in range(1, 8)},  # 卧云 1033: 101801..101807
    **{103401 + lv: (1037, lv) for lv in range(1, 8)},  # 野上 1037: 103402..103408
}
_RE_TRAIN_WITH_TEAM = re.compile(r"\btrain_with_team_cnt\s*=\s*(\d+)")
_RE_PROPERTY_TBL = re.compile(r"property_tbl\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}", re.S)
_RE_GROWTH_TBL = re.compile(r"property_growth_rate_tbl\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}", re.S)
_RE_PROP_MAX_TBL = re.compile(r"property_max_tbl\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}", re.S)
_RE_RANK = re.compile(r"\brank\s*=\s*(\d+)")
_RE_PS = re.compile(r"(?:^  ps\s*=\s*(\d+)|\{\s*ps\s*=\s*(\d+)\s*\})", re.M)
_RE_PS_MAX = re.compile(r"\bps_max\s*=\s*(\d+)")
_RE_EXP_ROUND = re.compile(r"\bexperience_round\s*=\s*(\d+)")
_RE_LEFT_ROUND = re.compile(r"\bleft_round\s*=\s*(\d+)")
_RE_PENDING_NOTE_EGG = re.compile(
    r"pending_team_building_list\s*=\s*\{.*?\bcfg_id\s*=\s*(?:82|1082|11082)\b",
    re.S,
)
_RE_CURRENCY = re.compile(r"currency_list\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}")
_RE_REST_STATUS = re.compile(r"\brest_status\s*=\s*(true|false)")
_RE_ROUND_TYPE = re.compile(r"\bround_type\s*=\s*(\d+)")
_RE_STORE_OPEN = re.compile(r"edu_store_open_status\s*=\s*(true|false)")
_RE_STORE_ITEMS_1 = re.compile(r"items_data\s*=\s*\{(.*?)\}\s*,\s*(?:store_common_effect_list|weight_distribution)", re.S)
_RE_STORE_ITEMS_2 = re.compile(r"items_data\s*=\s*\{(.*?)\n    \}", re.S)
_RE_STORE_ITEM = re.compile(
    r"edu_item_id\s*=\s*(\d+),\s*edu_item_num\s*=\s*(\d+),\s*edu_item_price\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}"
)
_RE_STORE_ITEM_ID = re.compile(r"\bedu_item_id\s*=\s*(\d+)")
_RE_STORE_ITEM_NUM = re.compile(r"\bedu_item_num\s*=\s*(\d+)")
_RE_STORE_ITEM_PRICE = re.compile(r"edu_item_price\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}")
_RE_WK_TEAMMATE_ACT = re.compile(r"weekend_teammate_activity\s*=\s*\{(.*?)\}\s*,\s*work_cnt", re.S)
_RE_WK_TEAMMATE_BLK = re.compile(r"selection_cfg_id\s*=\s*(\d+),\s*teammate_data_list\s*=\s*\{(.*?)\}\s*\}", re.S)
_RE_TEAMMATE_CFG_ID = re.compile(r"teammate_cfg_id\s*=\s*\d+")
_RE_BLDG_SEL_LIST = re.compile(r"building_selection_list\s*=\s*\{(.*?)\}\s*,\s*edu_activity_data", re.S)
_RE_BLDG_SEL_ITEM = re.compile(
    r"selection_consume_ps\s*=\s*(-?\d+).*?selection_id\s*=\s*(\d+),\s*selection_status\s*=\s*(\d+),\s*work_data\s*=\s*\{(.*?)\n      \}",
    re.S,
)
_RE_WORK_CURRENCY = re.compile(r"all_work_currency\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}")
_RE_WORK_TIPS = re.compile(r"work_tips\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}")
_RE_WORK_LEVEL = re.compile(r"work_level\s*=\s*(\d+)")
_RE_EDU_ACT_DATA = re.compile(
    r"edu_activity_data\s*=\s*\{\s*edu_common_effect_list\s*=\s*\{.*?\}(?:,\s*selection_cfg_id\s*=\s*(\d+),\s*special_activity_id\s*=\s*(\d+))?\s*\}",
    re.S,
)
_RE_GASHA_WEIGHTS = re.compile(
    r"weight_distribution\s*=\s*\{((?:\s*(?:\[\d+\]\s*=\s*)?\{[^}]*\},?)+)\s*\}",
    re.S,
)
_RE_TEAM_BLDG_LIST = re.compile(r"team_building_list\s*=\s*\{(.*?)\}\s*,\s*team_building_refresh_cnt", re.S)
_RE_TEAM_BLDG_CFG_ID = re.compile(r"\bteam_building_cfg_id\s*=\s*(\d+)")
_RE_PRICE_VAL = re.compile(r"price\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}")
_RE_GASHA_IS_CONTINUE = re.compile(r"\bis_continue\s*=\s*(true|false)")
_RE_GASHA_SELECT_CNT = re.compile(r"\bselect_cnt\s*=\s*(\d+)")
_RE_GASHA_IS_SPECIAL = re.compile(r"\bis_special_team_building\s*=\s*(true|false)")
_RE_GASHA_REFRESH_CNT = re.compile(r"\bteam_building_refresh_cnt\s*=\s*(\d+)")
_RE_GASHA_REFRESH_PRICE = re.compile(r"team_building_refresh_price\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}")
_RE_IS_FINISH = re.compile(r"\bis_finish\s*=\s*(true|false)")
_RE_TB_SELECT_IDX = re.compile(r"\bindex\s*=\s*(\d+)")
_RE_TB_SELECT_CHOOSE = re.compile(r"\bis_choose\s*=\s*(true|false)")
_RE_WEEKDAYS_ACTIVITY = re.compile(r"\bweekdays_activity\s*=\s*(true|false)")
_RE_WEEKEND_TRAIN = re.compile(r"\bweekend_train\s*=\s*(true|false)")
_RE_AVAIL_SKILLS = re.compile(r"available_skills\s*=\s*\{([^}]*)\}")
_RE_BRACKET_ASSIGN = re.compile(r"\[\d+\]\s*=\s*")
_RE_SKILL_NUM = re.compile(r"\b(\d{5,9})\b")
_RE_GAMES_LIST = re.compile(r"games_list\s*=\s*\{(.*?)\}\s*,\s*mini_game_params", re.S)
_RE_GAME_ITEM = re.compile(
    r"game_cfg_id\s*=\s*(\d+),\s*price\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}\s*\},\s*teammate_data_list\s*=\s*\{(.*?)\}",
    re.S,
)
_RE_SKILL_LIST = re.compile(r"skill_list\s*=\s*\{(.*)\}", re.S)
_RE_SKILL_ITEM = re.compile(r"\{([^{}]*\bskill_id\s*=\s*\d+[^{}]*)\}")
_RE_WORD_INT = re.compile(r"(\w+)\s*=\s*(-?\d+)")
_RE_UI_MGR_1 = re.compile(
    r"(OpenUIView|CloseUIView|HideUIView)(?:</color>|:)?\s+(?:\d+\s+(?:(?:true|false)\s+)?)?((?:ui\.view\.|mini_game\.)[^\s,;\]]+)"
)
_RE_UI_MGR_2 = re.compile(r"(OpenUIView|CloseUIView|HideUIView)(?:</color>|:)?\s+([a-zA-Z0-9_.]+)")
_RE_SWITCH_ENTER = re.compile(r"进入状态:\s*(\d+)")
_RE_SWITCH_LEAVE = re.compile(r"离开状态:\s*(\d+)")
_RE_INITACTOR_CFG = re.compile(r"\b(?:initactor_cfg_id|initactor_id|actor_cfg_id)\s*=\s*(\d+)")
_RE_CHOICE_SKILL_ID = re.compile(r"skill_id\s*=\s*(\d+)")
_UI_LINE_TRIGGER_SEARCH = re.compile(
    r"\[(?:SceneMgr|UIManager|CameraStack\]ResetBaseCamera:|SCENARIO\]进入选择节点|EDU_MODEL\](?:_SwitchState|UnlockData|UnlockState))"
    r"|request_call:|dispatch:\s+education\.(?:sc_team_building_effect|sc_switch_state)"
    r"|PostAMBEvent:|UnityEngineUIToggleWrap:_s_set_isOn"
).search

_PRE_EDU_FORMATION_VIEW_SET = frozenset((
    "ui_education_formation_main_player_panel_v2",
    "ui_education_formation_main_player_panel",
    "ui_education_formation_teammate_panel_v2",
    "ui_education_formation_teammate_panel",
    "formation_train_note_select_view",
    "formation_support_select_view_v2",
    "formation_support_select_view",
    "education_formation_confirm_view_v2",
    "education_formation_confirm_view",
    "initactor",
))
_PRE_EDU_OVERLAY_BLOCK_VIEW_SET = frozenset((
    "edu_auto_main_view_v2",
    "edu_auto_main_view",
    "initactor_main_view_v4",
    "initactor_preview_view_v4",
    "train_note_main_view_v2",
    "train_note_detail_view",
    "finalactor_base_info_view_v2",
    "formation_tactical_board_view_v3",
    "equipment_main_view",
    "bag_view_v2",
))


def _is_pre_edu_formation_view(vname: Any) -> bool:
    if not vname:
        return False
    vs = vname.strip() if isinstance(vname, str) else str(vname).strip()
    if not vs:
        return False
    if "education.formation." in vs:
        return True
    short_v = _short_view_name(vs)
    return short_v in _PRE_EDU_FORMATION_VIEW_SET

_GOLD_TASK_TARGETS = {113: 200, 114: 350, 115: 500, 116: 650}
_HIDDEN_EDU_STATE_IDS = frozenset((2, 3, 4, 5, 7, 8, 10, 15, 18, 20, 21, 24, 111, 113, 114, 117))


def _extract_lua_table_body(text: str, key: str) -> Optional[str]:
    """按括号平衡提取 Lua 字典块 `key = { ... }` 的内部正文（不受字段顺序或嵌套子表影响）。"""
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


def _iter_lua_top_tables(body: str):
    """遍历 Lua 表正文内全部顶层 `{ ... }` 子表字符串（用于顺序无关解析列表项）。"""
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


def _parse_team_building_list_items(tb_body: str) -> list[dict]:
    """从 team_building_list 正文解析全部扭蛋项（字段顺序无关，兼容 0 金免费蛋 price={}）。"""
    g_list: list[dict] = []
    idx_i = 0
    for item_raw in _iter_lua_top_tables(tb_body):
        cid_m = _RE_TEAM_BLDG_CFG_ID.search(item_raw)
        if not cid_m:
            continue
        idx_i += 1
        cid = int(cid_m.group(1))
        pm = _RE_PRICE_VAL.search(item_raw)
        price = int(pm.group(1)) if pm else 0
        mates_body = _extract_lua_table_body(item_raw, "teammate_data_list") or ""
        mates = len(_RE_TEAMMATE_CFG_ID.findall(mates_body))
        g_list.append({"idx": idx_i, "cfg_id": cid, "price": price, "mates": mates})
    return g_list


def _parse_store_items_data(items_body: str) -> list[dict]:
    """从 edu_store_info.items_data 正文解析全部商品（顺序无关，兼容白神 0 金免费商品 edu_item_price={}）。"""
    out: list[dict] = []
    for item_raw in _iter_lua_top_tables(items_body):
        id_m = _RE_STORE_ITEM_ID.search(item_raw)
        if not id_m:
            continue
        iid = int(id_m.group(1))
        num_m = _RE_STORE_ITEM_NUM.search(item_raw)
        inum = int(num_m.group(1)) if num_m else 1
        pm = _RE_STORE_ITEM_PRICE.search(item_raw)
        iprice = int(pm.group(1)) if pm else 0
        out.append({"id": iid, "num": inum, "price": iprice})
    return out


def is_nogami_extra_outing_day(state: Optional[dict]) -> bool:
    """
    判定当前是否为 1037 野上 泷 的平日「额外出行」日程日：
    - 核心天赋：常规周第 1~6 周的每个周五（R05/12/19/26/33/40）；
    - 2★ 心结「更多出行！」（talent_id=10372）：额外解锁 R09/16/30。
    仅在 round_type == 1（平日）且阵容含 1037 时返回 True；常规无野上阵容恒为 False。
    """
    if not isinstance(state, dict):
        return False
    if int(state.get("round_type", 1) or 1) != 1:
        return False
    main_id = state.get("main_char_id")
    lineup = set(int(x) for x in (state.get("teammate_char_ids") or []) if x)
    if main_id:
        lineup.add(int(main_id))
    if 1037 not in lineup:
        return False
    exp_r = infer_exp_round(state)
    if not (1 <= exp_r <= 42):
        return False
    if exp_r % 7 == 5:
        return True
    ct = (state.get("char_talents") or {})
    t_map = ct.get(1037) or ct.get("1037") or {}
    has_s2 = int(t_map.get(10372, t_map.get("10372", 0)) or 0) > 0
    return bool(has_s2 and exp_r in (9, 16, 30))


def is_special_event_gasha_pool(g_list: Optional[list]) -> bool:
    """判定当前扭蛋列表是否为经理老虎机等平日随机事件弹出的『特惠扭蛋三选一』(cfg_id >= 20000)。"""
    if not g_list:
        return False
    return all(int(item.get("cfg_id", 0) or 0) >= 20000 for item in g_list)


def is_in_weekday_special_gasha(state: Optional[dict]) -> bool:
    """判定当前是否正处于平日经理特惠扭蛋三选一弹窗（cfg_id >= 20000，非野上平日额外出行）。"""
    if not isinstance(state, dict):
        return False
    if int(state.get("round_type", 1) or 1) != 1:
        return False
    if not is_special_event_gasha_pool(state.get("gashapon_list")):
        return False
    views = state.get("active_ui_views") or set()
    return (
        int(state.get("edu_state_id", 0) or 0) == 11
        or _ui_views_has(views, "edu_item_select_view")
    )


def has_weekday_outing(state: Optional[dict]) -> bool:
    """
    判定当前平日回合（round_type == 1）是否处于「野上额外出行」可用/已进入态：
    - 强信号：服务端下发 weekday_outing / 非空出行建筑 / 常规扭蛋(<20000)或街机池 / 已进入大地图或出行子视图；
    - 弱信号：阵容含野上泷且处于其额外出行日程日（应对回合初尚未下发出行包、点击外出后才下发的情况）。
    经理老虎机弹出的平日特惠扭蛋（cfg_id >= 20000，复用 state=11 / edu_item_select_view）严禁触发本判定。
    常规无野上平日恒返回 False，严守训练流零回归。
    """
    if not isinstance(state, dict):
        return False
    if int(state.get("round_type", 1) or 1) != 1:
        return False
    if int(state.get("exp_round", 0) or 0) >= 49:
        return False
    if bool(state.get("weekday_outing")):
        return True
    if bool(state.get("weekend_map_open")) or bool(state.get("travel_sub_scene")):
        return True
    if int(state.get("edu_state_id", 0) or 0) in (14, 104, 105):
        return True
    sels = state.get("weekend_selections") or {}
    if any(int(k) in (1, 2, 3, 5, 6, 13, 14, 17, 19, 20) for k in sels):
        return True
    g_list = state.get("gashapon_list") or []
    if any(int(x.get("cfg_id", 0) or 0) < 20000 for x in g_list):
        return True
    if state.get("minigame_list"):
        return True
    return is_nogami_extra_outing_day(state)


def get_ps_max(state: Optional[dict], extra: int = 0) -> int:
    """获取当前真实精力上限 ps_cap（默认 130；吃到 #107 破限蛋后可升至 140+），严禁硬编码 130。"""
    raw_cap = int((state or {}).get("ps_max", 130) or 130)
    return max(130, raw_cap) + int(extra)


def infer_exp_round(state: dict) -> int:
    """
    获取或从当前已完成训练次数推断 1..49 的日程回合 (experience_round)：
    - 第1周(R01-07): 5训(R01-05, 周一无比赛) + 周末(R06-07)
    - 第2周(R08-14): R08周一比赛(+70金) + 4训(R09-12, 其中R10必出集训三选一) + 周末(R13-14)
    - 第3周(R15-21): R15周一比赛(+70金) + 4训(R16-19) + 周末(R20-21)
    - 第4周(R22-28 海边合宿): 5训(R22-26, 周一无比赛+0金, R24必出合宿回体活动) + 周末(R27-28)
    - 第5周(R29-35): R29周一比赛(+70金) + 4训(R30-33) + 周末(R34-35)
    - 第6周(R36-42): R36必出许愿三选一+周一比赛(+70金, 无训练) + 4训(R37-40) + 周末(R41-42)
    - 第7周(R43-49 决赛周): R43比赛(+70金) + R44第27训 + R45比赛(+70金) + R46第28训 + R47比赛(+70金) + R48最后周末 + R49毕业
    """
    exp_r = int(state.get("exp_round", 0) or 0)
    if 1 <= exp_r <= 49:
        return exp_r
    t_no = max(1, int(state.get("round", 1)))
    rt = int(state.get("round_type", 1))
    wk_day = int(state.get("weekend_day", 1) or 1)
    if rt == 2:
        # 根据已完成训练数 state['round']-1 映射所属周末
        done = max(0, t_no - 1)
        if done <= 6:
            return 5 + wk_day
        elif done <= 10:
            return 12 + wk_day
        elif done <= 14:
            return 19 + wk_day
        elif done <= 19:
            return 26 + wk_day
        elif done <= 23:
            return 33 + wk_day
        elif done <= 26:
            return 40 + wk_day
        else:
            return 48
    train_to_exp = {
        1: 1, 2: 2, 3: 3, 4: 4, 5: 5,
        6: 9, 7: 10, 8: 11, 9: 12,
        10: 16, 11: 17, 12: 18, 13: 19,
        14: 22, 15: 23, 16: 24, 17: 25, 18: 26,
        19: 30, 20: 31, 21: 32, 22: 33,
        23: 37, 24: 38, 25: 39, 26: 40,
        27: 44, 28: 46,
    }
    return train_to_exp.get(min(28, t_no), 46)


def make_initial_state():
    return {
        "props": {101: 200, 102: 200, 103: 200, 104: 200, 105: 200, 106: 200},
        "prop_max": {101: 1575, 102: 1800, 103: 1575, 104: 1625, 105: 1615, 106: 1575},
        "growth_rates": {101: 0, 102: 0, 103: 0, 104: 0, 105: 0, 106: 0},
        "focus_levels": {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1},
        "base_focus_levels": {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1},
        "train_counts": {1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0},
        "train_up_need": {1: 3, 2: 3, 3: 3, 4: 3, 5: 3, 6: 3},
        "rank": 0,
        "ps": 130,
        "ps_max": 130,
        "gold": 0,
        "round": 1,
        "exp_round": 1,
        "left_round": 7,
        "round_type": 1,
        "rest_status": True,
        "weekend_day": 0,  # 0=平时, 1=周六(周末第1动), 2=周日(周末第2动)
        "fired_70": False,
        "fired_71": False,
        "note_egg_bought": False,
        "note_egg_seen": False,
        "mgr_energy": 0,
        "mgr_explosive": 0,
        "mgr_max_explosive": 99,
        "active_states": set(),
        "state_rounds": {},
        "active_gold_task": None,
        "cur_story": ("unknown", "未知事件"),
        "store_open": False,
        "store_items": [],
        "weekend_selections": {},
        "weekend_teammates": {},
        "weekend_special": {},
        "gashapon_list": [],
        "gasha_weights": {1: 39, 2: 30, 3: 25, 4: 5},
        "gasha_is_continue": False,
        "gasha_select_cnt": 0,
        "gasha_is_special": False,
        "gasha_pool_stale": False,
        "gasha_chain_event_seq": 0,
        "gasha_spell_popup_open": False,
        "gasha_last_bought_idx": 0,
        "gasha_dirty_slots": set(),
        "gasha_pending_cnt": 0,
        "gasha_refresh_cnt": 0,
        "gasha_refresh_price": 0,
        "gasha_refreshed_in_session": False,
        "waka_refresh_used_weeks": set(),
        "_gasha_bought_in_session": False,
        "_gasha_pending_grew": False,
        "_tb_effect_buf_active": False,
        "_tb_effect_is_finish": None,
        "_tb_select_req_buf_active": False,
        "_tb_select_req_idx": 0,
        "_tb_select_req_choose": None,
        "_tb_switch_seen_after_buy": False,
        "weekday_outing": False,
        "supactor_trammel": {},
        "supactor_card_trammel": {},
        "supactor_card_to_cfg": {},
        "whistle_awake_level": 3,
        "whistle_break_level": 4,
        "whistle_effects": set(),
        "note_stat_sum": 175,
        "note_cap_sum": 161,
        "minigame_list": [],
        "minigame_play_cnt": 0,
        "store_spent_gold": 0,
        "_store_gold_credit": 0,
        "main_char_id": None,
        "teammate_char_ids": [],
        "char_talents": {},
        "train_with_team_cnt": 0,
        "weekend_train": False,
        "weekend_train_cmds": [],
        # 原生 UI 场景与叠层视图状态机字段
        "ycjm_scene": "",
        "is_beach_scene": False,
        "active_ui_views": set(),
        "in_story_choice": False,
        "cur_skill_choices": [],
        "learned_skills": set(),
        "train_anim_lock": False,
        "edu_state_id": 0,
        "weekend_map_open": False,
        "travel_sub_scene": "",
        "pre_edu_char_id": None,
    }


def clone_state_snapshot(state: dict) -> dict:
    """深拷贝当前育成状态快照，确保平时训练、周末出行与剧情事件复盘拥有 100% 完整的上下文。"""
    return {
        "props": dict(state.get("props", {})),
        "prop_max": dict(state.get("prop_max", {})),
        "growth_rates": dict(state.get("growth_rates", {})),
        "focus_levels": dict(state.get("focus_levels", {})),
        "base_focus_levels": dict(state.get("base_focus_levels", state.get("focus_levels", {}))),
        "train_counts": dict(state.get("train_counts", {})),
        "train_up_need": dict(state.get("train_up_need", {})),
        "rank": state.get("rank", 0),
        "ps": state.get("ps", 130),
        "ps_max": get_ps_max(state),
        "gold": state.get("gold", 0),
        "round": state.get("round", 1),
        "exp_round": state.get("exp_round", 1),
        "left_round": state.get("left_round", 7),
        "round_type": state.get("round_type", 1),
        "rest_status": state.get("rest_status", True),
        "weekend_day": state.get("weekend_day", 0),
        "fired_70": state.get("fired_70", False),
        "fired_71": state.get("fired_71", False),
        "note_egg_bought": bool(state.get("note_egg_bought", False)),
        "note_egg_seen": bool(state.get("note_egg_seen", False)),
        "mgr_energy": state.get("mgr_energy", 0),
        "mgr_explosive": state.get("mgr_explosive", 0),
        "mgr_max_explosive": state.get("mgr_max_explosive", 99),
        "active_states": set(state.get("active_states", set())),
        "state_rounds": dict(state.get("state_rounds", {})),
        "active_gold_task": dict(state["active_gold_task"]) if isinstance(state.get("active_gold_task"), dict) else None,
        "cur_story": state.get("cur_story", ("unknown", "未知事件")),
        "store_open": state.get("store_open", False),
        "store_items": [dict(x) for x in state.get("store_items", [])],
        "weekend_selections": {k: dict(v) for k, v in state.get("weekend_selections", {}).items()},
        "weekend_teammates": dict(state.get("weekend_teammates", {})),
        "weekend_special": dict(state.get("weekend_special", {})),
        "gashapon_list": [dict(x) for x in state.get("gashapon_list", [])],
        "gasha_weights": dict(state.get("gasha_weights", {})),
        "gasha_is_continue": bool(state.get("gasha_is_continue", False)),
        "gasha_select_cnt": int(state.get("gasha_select_cnt", 0) or 0),
        "gasha_is_special": bool(state.get("gasha_is_special", False)),
        "gasha_pool_stale": bool(state.get("gasha_pool_stale", False)),
        "gasha_chain_event_seq": int(state.get("gasha_chain_event_seq", 0) or 0),
        "gasha_spell_popup_open": bool(state.get("gasha_spell_popup_open", False)),
        "gasha_last_bought_idx": int(state.get("gasha_last_bought_idx", 0) or 0),
        "gasha_dirty_slots": set(state.get("gasha_dirty_slots", set()) or set()),
        "gasha_pending_cnt": int(state.get("gasha_pending_cnt", 0) or 0),
        "gasha_refresh_cnt": int(state.get("gasha_refresh_cnt", 0) or 0),
        "gasha_refresh_price": int(state.get("gasha_refresh_price", 0) or 0),
        "gasha_refreshed_in_session": bool(state.get("gasha_refreshed_in_session", False)),
        "waka_refresh_used_weeks": set(state.get("waka_refresh_used_weeks", set()) or set()),
        "_gasha_bought_in_session": bool(state.get("_gasha_bought_in_session", False)),
        "_gasha_pending_grew": bool(state.get("_gasha_pending_grew", False)),
        "weekday_outing": bool(state.get("weekday_outing", False)),
        "supactor_trammel": dict(state.get("supactor_trammel", {})),
        "supactor_card_trammel": dict(state.get("supactor_card_trammel", {})),
        "supactor_card_to_cfg": dict(state.get("supactor_card_to_cfg", {})),
        "whistle_awake_level": state.get("whistle_awake_level", 3),
        "whistle_break_level": state.get("whistle_break_level", 4),
        "whistle_effects": set(state.get("whistle_effects", set())),
        "note_stat_sum": state.get("note_stat_sum", 175),
        "note_cap_sum": state.get("note_cap_sum", 161),
        "minigame_list": [dict(x) for x in state.get("minigame_list", [])],
        "minigame_play_cnt": int(state.get("minigame_play_cnt", 0) or 0),
        "store_spent_gold": int(state.get("store_spent_gold", 0) or 0),
        "_store_gold_credit": int(state.get("_store_gold_credit", 0) or 0),
        "main_char_id": state.get("main_char_id"),
        "teammate_char_ids": list(state.get("teammate_char_ids", [])),
        "char_talents": {k: dict(v) for k, v in state.get("char_talents", {}).items()},
        "train_with_team_cnt": state.get("train_with_team_cnt", 0),
        "weekend_train": bool(state.get("weekend_train", False)),
        "weekend_train_cmds": [
            {
                **c,
                "gains": dict(c.get("gains", {})),
                "sup_cards": [dict(sc) for sc in c.get("sup_cards", [])],
                "mate_ids": list(c.get("mate_ids", [])),
            }
            for c in state.get("weekend_train_cmds", [])
        ],
        "ycjm_scene": state.get("ycjm_scene", ""),
        "is_beach_scene": bool(state.get("is_beach_scene", False)),
        "active_ui_views": set(state.get("active_ui_views", set())),
        "in_story_choice": bool(state.get("in_story_choice", False)),
        "cur_skill_choices": [dict(x) for x in state.get("cur_skill_choices", [])],
        "learned_skills": set(state.get("learned_skills", set())),
        "train_anim_lock": bool(state.get("train_anim_lock", False)),
        "edu_state_id": int(state.get("edu_state_id", 0) or 0),
        "weekend_map_open": bool(state.get("weekend_map_open", False)),
        "travel_sub_scene": state.get("travel_sub_scene", ""),
        "pre_edu_char_id": state.get("pre_edu_char_id"),
    }


def update_state_from_token(state: dict, tok: str):
    """从单个 EDU_MODEL 更新育成数据块中提取最新属性、成长率、设施训练次数、经理能量、金币、支援卡熟练度(trammel)、笔记词条、商店货架与周末建筑/扭蛋数据。"""
    if not tok:
        return

    if "edu_manager" in tok:
        em = _RE_EDU_MANAGER.search(tok)
        if em:
            state["mgr_energy"] = int(em.group(1))
            state["mgr_explosive"] = int(em.group(2))
            raw_max = int(em.group(3))
            state["mgr_max_explosive"] = 99 if raw_max >= 1000 else raw_max

    if "operating_status" in tok:
        active_states = state["active_states"]
        state_rounds = state.setdefault("state_rounds", {})
        for sid_m in _RE_ACTIVE_STATE.finditer(tok):
            op_st, r_num, sid = int(sid_m.group(1)), int(sid_m.group(2)), int(sid_m.group(3))
            if r_num > 0 and op_st in (1, 3):
                active_states.add(sid)
                state_rounds[sid] = r_num
            else:
                active_states.discard(sid)
                state_rounds.pop(sid, None)

    # 提取角色心愿攒钱挑战任务 (龙宫寺心叶 task_cfg_id: 113=200金, 114=350金, 115=500金, 116=650金；固定于 R31 第5周周三验收)
    if "task_list" in tok:
        if _RE_EMPTY_TASK_LIST.search(tok):
            state["active_gold_task"] = None
        else:
            _tm = _RE_GOLD_TASK.search(tok)
            if _tm:
                _lr, _tid, _tprog, _tst = int(_tm.group(1)), int(_tm.group(2)), int(_tm.group(3)), int(_tm.group(4))
                if _tid in _GOLD_TASK_TARGETS:
                    if _tst == 1 and _lr > 0:
                        state["active_gold_task"] = {
                            "id": _tid,
                            "target": _GOLD_TASK_TARGETS[_tid],
                            "progress": _tprog,
                            "left_round": _lr,
                            "deadline_round": 31,
                            "status": _tst,
                        }
                    else:
                        state["active_gold_task"] = None

    # 提取 6 项训练当前设施等级 (focus_levels)、级内次数 (train_counts) 与升下一级步长 (train_up_need_counts)
    erm = _RE_EXP_ROUND.search(tok) if "experience_round" in tok else None
    flm = _RE_FOCUS_LEVELS.search(tok) if "focus_levels" in tok else None
    if flm:
        _er_fl = int(erm.group(1)) if erm else infer_exp_round(state)
        _in_beach_fl = 22 <= _er_fl <= 25
        parsed_fl = {}
        focus_levels = state["focus_levels"]
        for kv in _RE_KV_UINT.finditer(flm.group(1)):
            k, v = int(kv.group(1)), int(kv.group(2))
            if 1 <= k <= 6 and 1 <= v <= 5:
                focus_levels[k] = v
                parsed_fl[k] = v
        # 非海滩周同步记录真实基础设施等级，供海滩 R22~R26 评估海滩后常规收割复利
        if parsed_fl and not _in_beach_fl:
            base_fl = state.setdefault("base_focus_levels", {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1})
            for k, v in parsed_fl.items():
                base_fl[k] = v

    if "train_counts" in tok:
        tcm = _RE_TRAIN_COUNTS.search(tok)
        if tcm:
            has_fl = bool(flm) or any(lv > 1 for lv in state.get("focus_levels", {}).values())
            train_counts = state["train_counts"]
            for kv in _RE_KV_UINT.finditer(tcm.group(1)):
                k, v = int(kv.group(1)), int(kv.group(2))
                if 1 <= k <= 6 and 0 <= v <= 60:
                    if has_fl:
                        train_counts[k] = v
                    else:
                        prev_tc = train_counts.get(k, 0)
                        if v > prev_tc:
                            train_counts[k] = v

    if "train_up_need_counts" in tok:
        tum = _RE_TRAIN_UP_NEED.search(tok)
        if tum:
            train_up_need = state["train_up_need"]
            for kv in _RE_KV_UINT.finditer(tum.group(1)):
                k, v = int(kv.group(1)), int(kv.group(2))
                if 1 <= k <= 6 and 1 <= v <= 10:
                    train_up_need[k] = v

    # 提取支援卡/器材熟练度与星级/突破 (supactor_dict / supactor_borrow_info / edu_common_effect_info 双重映射，兼容增量更新与中途续玩)
    if "supactor_dict" in tok or "supactor_borrow_info" in tok or "supactor_data" in tok:
        full_awk_matches = list(_RE_SUP_FULL_AWK.finditer(tok)) if "awake_level" in tok else []
        # 若单块内含完整开局/恢复器材列表 (>=3 张完整配置)，先清旧映射防止上一局残留器材混入体检
        if len(full_awk_matches) >= 3:
            state["supactor_card_to_cfg"] = {}
        c2c = state["supactor_card_to_cfg"]
        s_tram = state["supactor_trammel"]
        for awk_m in full_awk_matches:
            awk_lv, brk_lv, cid, cfg_id = (
                int(awk_m.group(1)),
                int(awk_m.group(2)),
                int(awk_m.group(3)),
                int(awk_m.group(4)),
            )
            c2c[cid] = cfg_id
            if cfg_id == 11004:
                state["whistle_awake_level"] = awk_lv
                state["whistle_break_level"] = brk_lv
                s_tram.setdefault(11004, 0)
        if "cfg_id" in tok:
            for cm_cfg in _RE_SUP_CARD_CFG.finditer(tok):
                cid, cfg_id = int(cm_cfg.group(1)), int(cm_cfg.group(2))
                c2c[cid] = cfg_id
                if cfg_id == 11004:
                    s_tram.setdefault(11004, 0)
        if "trammel" in tok:
            sc_tram = state["supactor_card_trammel"]
            for sm_c in _RE_SUP_TRAMMEL.finditer(tok):
                card_id, tram = int(sm_c.group(1)), int(sm_c.group(2))
                sc_tram[card_id] = tram
                cfg_id = c2c.get(card_id, card_id)
                s_tram[cfg_id] = tram

    # 从 edu_common_effect_info 中反推哨子(11004)的 card_id、觉醒星级(10109..10111)与满破三倍经验词条(11004154)
    if "edu_common_effect_info" in tok and ("11004" in tok or "10109" in tok or "10110" in tok or "10111" in tok):
        for ef_m in _RE_WHISTLE_EFFECT.finditer(tok):
            ef_id, src_cid = int(ef_m.group(1)), int(ef_m.group(2))
            state["supactor_card_to_cfg"][src_cid] = 11004
            state.setdefault("whistle_effects", set()).add(ef_id)
            if src_cid in state["supactor_card_trammel"]:
                state["supactor_trammel"][11004] = max(
                    state["supactor_trammel"].get(11004, 0),
                    state["supactor_card_trammel"][src_cid],
                )
            else:
                state["supactor_trammel"].setdefault(11004, 0)
            if ef_id == 10111:
                state["whistle_awake_level"] = 3
            elif ef_id == 10110:
                state["whistle_awake_level"] = max(state.get("whistle_awake_level", 0), 2)
            elif ef_id == 10109:
                state["whistle_awake_level"] = max(state.get("whistle_awake_level", 0), 1)
            elif ef_id == 11004154:
                state["whistle_break_level"] = 4

    if "company_supactor_tbl" in tok:
        c2c = state["supactor_card_to_cfg"]
        sc_tram = state["supactor_card_trammel"]
        s_tram = state["supactor_trammel"]
        for sup_blk in _RE_COMPANY_SUP.finditer(tok):
            for r_m in _RE_KV_POS.finditer(sup_blk.group(1)):
                cid_r = int(r_m.group(1))
                val_r = int(r_m.group(2))
                cfg_id_r = c2c.get(cid_r, cid_r)
                if val_r >= 2:
                    # value=2 为 100 满熟练度彩爆
                    sc_tram[cid_r] = 100
                    s_tram[cfg_id_r] = 100
                elif val_r == 1:
                    # value=1 为 70~99 熟练度金爆（绝不可覆写为 100，仅在中途续玩未知熟练度时兜底 >=70）
                    if sc_tram.get(cid_r, 0) < 70:
                        sc_tram[cid_r] = 70
                    if cfg_id_r in s_tram and s_tram[cfg_id_r] < 70:
                        s_tram[cfg_id_r] = 70

    # 提取开局携带的 3 本笔记属性与上限词条总和 (用于精确计算 ID:82『直接计算一次笔记』彩蛋的本局真值)
    if "edu_note_list" in tok and "entry_type" in tok:
        st_sum = 0
        cap_sum = 0
        for em_n in _RE_NOTE_ENTRY.finditer(tok):
            etype, eval_v = int(em_n.group(1)), int(em_n.group(2))
            if etype == 1:
                st_sum += eval_v
            elif etype == 2:
                cap_sum += eval_v
        if st_sum > 0 or cap_sum > 0:
            state["note_stat_sum"] = st_sum
            state["note_cap_sum"] = cap_sum

    # 提取主角角色 ID、天赋等级、六维属性与原生属性成长率（兼容 6 维多行全量刷新与单维局部刷新，排除队友的 team_mate_map）
    init_blk = None
    if "initactor" in tok:
        im_s = _RE_INITACTOR_START.search(tok)
        if im_s:
            im_e = _RE_INITACTOR_END.search(tok, im_s.end())
            if im_e:
                init_blk = tok[im_s.end():im_e.start()]
    if init_blk is not None:
        cid_m = _RE_CFG_ID.search(init_blk) if "cfg_id" in init_blk else None
        if cid_m:
            mcid = int(cid_m.group(1))
            if mcid in CHARACTER_DB or mcid >= 1000:
                state["main_char_id"] = mcid
                if "talent_tbl" in init_blk:
                    t_m = _RE_TALENT_TBL.search(init_blk)
                    if t_m:
                        tmap = state["char_talents"].setdefault(mcid, {})
                        for kv in _RE_KV_UINT.finditer(t_m.group(1)):
                            tmap[int(kv.group(1))] = int(kv.group(2))

    # 提取 4 名陪练队友的角色 ID 与各自天赋/心结等级 (team_mate_map)
    has_team_mate_map = "team_mate_map" in tok
    if has_team_mate_map and "team_mate_map = {}" not in tok:
        tm_s = _RE_TEAM_MATE_START.search(tok)
        if tm_s:
            tm_end = tok.find("\n    }", tm_s.end())
            if tm_end != -1:
                tm_blk = tok[tm_s.end():tm_end]
                found_tm_ids = []
                for entry_m in _RE_TEAM_MATE_ENTRY.finditer(tm_blk):
                    tcid = int(entry_m.group(1))
                    if tcid not in found_tm_ids:
                        found_tm_ids.append(tcid)
                    tmap = state["char_talents"].setdefault(tcid, {})
                    for kv in _RE_KV_UINT.finditer(entry_m.group(2)):
                        tmap[int(kv.group(1))] = int(kv.group(2))
                if found_tm_ids:
                    state["teammate_char_ids"] = found_tm_ids

    # 实机 team_mate_map.talent_tbl 不下发 5 位心结 ID，改从开局 EDU_MODEL 效果表 (同项含 source_id = 1013) 精准识别百目鬼 1星/2星心结：
    # - 1星心结(10131): effect_cfg_id = 1013001 / 1013011
    # - 2星心结(10132): effect_cfg_id = 1013002 / 1013012 / 1013022 / 100430 (解锁周六/周日任选一天加训 + 表情bonus+5%)
    if "effect_cfg_id" in tok and "source_id = 1013" in tok:
        # 严格限定 effect_cfg_id 与 source_data = {source_id = 1013} 处于同一效果子项内，防止 100430 等通用段号跨项串台
        if _RE_DOUMEKI_2.search(tok):
            tmap_1013 = state["char_talents"].setdefault(1013, {})
            tmap_1013[10131] = 1
            tmap_1013[10132] = 1
        elif _RE_DOUMEKI_1.search(tok):
            state["char_talents"].setdefault(1013, {})[10131] = 1

    # 实机同步识别扭蛋流全员 1★/2★ 心结 (<cid>001/<cid>011、 <cid>002/<cid>012/<cid>022) 与核心天赋 Lv1..7：
    # 2026-12-11 12_10 实机日志 + Issue #27 实机日志交叉验证（source_type = 3 角色效果源精确绑定）。
    if "effect_cfg_id" in tok and "source_type = 3" in tok:
        for eff_m in _RE_CHAR_EFFECT_SRC3.finditer(tok):
            ecid = int(eff_m.group(1))
            src_cid = int(eff_m.group(2))
            if src_cid not in _GACHA_EFFECT_STAR_CIDS:
                continue
            tmap_g = state["char_talents"].setdefault(src_cid, {})
            if ecid in (src_cid * 1000 + 2, src_cid * 1000 + 12, src_cid * 1000 + 22):
                tmap_g[src_cid * 10 + 1] = 1
                tmap_g[src_cid * 10 + 2] = 1
            elif ecid in (src_cid * 1000 + 1, src_cid * 1000 + 11):
                tmap_g[src_cid * 10 + 1] = 1
            else:
                lv_pair = _GACHA_CORE_EFFECT_TO_LV.get(ecid)
                if lv_pair is not None and lv_pair[0] == src_cid:
                    core_tid = src_cid * 100 + 1
                    tmap_g[core_tid] = max(int(tmap_g.get(core_tid, 0) or 0), lv_pair[1])

    if "train_with_team_cnt" in tok:
        twm = _RE_TRAIN_WITH_TEAM.search(tok)
        if twm:
            state["train_with_team_cnt"] = int(twm.group(1))

    sub = init_blk if init_blk is not None else (tok if not has_team_mate_map and "company_teammate_tbl" not in tok else "")
    if sub:
        if "property_tbl" in sub:
            ptm = _RE_PROPERTY_TBL.search(sub)
            if ptm:
                props = state["props"]
                for kv in _RE_KV_UINT.finditer(ptm.group(1)):
                    k, v = int(kv.group(1)), int(kv.group(2))
                    if 101 <= k <= 106:
                        props[k] = v

        if "property_growth_rate_tbl" in sub:
            grm = _RE_GROWTH_TBL.search(sub)
            if grm:
                gr = state["growth_rates"]
                for kv in _RE_KV_UINT.finditer(grm.group(1)):
                    k, v = int(kv.group(1)), int(kv.group(2))
                    if 101 <= k <= 106:
                        gr[k] = v

    if "property_max_tbl" in tok:
        mm = _RE_PROP_MAX_TBL.search(tok)
        if mm:
            pmax = state["prop_max"]
            for kv in _RE_KV_UINT.finditer(mm.group(1)):
                k, v = int(kv.group(1)), int(kv.group(2))
                if 101 <= k <= 106:
                    pmax[k] = v

    if not has_team_mate_map and "rank" in tok:
        rm = _RE_RANK.search(tok)
        if rm:
            state["rank"] = int(rm.group(1))

    # 匹配独立 ps 更新（如 {ps = 120} 或多行块顶层 2 空格缩进的 ps = 65），排除 train_cmds 内部的 6 空格 ps = 4
    if "\n  ps" in tok or "{ps" in tok or "{ ps" in tok or tok.startswith("  ps"):
        psm = _RE_PS.search(tok)
        if psm:
            val_str = psm.group(1) or psm.group(2)
            state["ps"] = int(val_str)
    elif "ps" in tok and "{" in tok:
        psm = _RE_PS.search(tok)
        if psm:
            val_str = psm.group(1) or psm.group(2)
            state["ps"] = int(val_str)

    if "ps_max" in tok:
        psmax_m = _RE_PS_MAX.search(tok)
        if psmax_m:
            pm_val = int(psmax_m.group(1))
            if 100 <= pm_val <= 300:
                state["ps_max"] = pm_val

    # 提取 1..49 真实日程回合 (experience_round) 与距下一场比赛剩余回合 (left_round)
    prev_exp_r_for_reset = int(state.get("exp_round", 0) or 0)
    if erm:
        exp_r_new = int(erm.group(1))
        prev_exp_r = prev_exp_r_for_reset
        if exp_r_new <= 2 and prev_exp_r >= 5:
            state["note_egg_bought"] = False
            state["note_egg_seen"] = False
            state["gashapon_list"] = []
            state["gasha_is_continue"] = False
            state["gasha_select_cnt"] = 0
            state["gasha_is_special"] = False
            state["gasha_pool_stale"] = False
            state["gasha_pending_cnt"] = 0
            state["gasha_refresh_cnt"] = 0
            state["gasha_refresh_price"] = 0
            state["gasha_refreshed_in_session"] = False
            state["waka_refresh_used_weeks"] = set()
            state["_gasha_bought_in_session"] = False
            state["_gasha_pending_grew"] = False
            state["_tb_effect_buf_active"] = False
            state["_tb_effect_is_finish"] = None
            state["_tb_switch_seen_after_buy"] = False
            state["weekday_outing"] = False
            state["fired_70"] = False
            state["fired_71"] = False
            state["minigame_play_cnt"] = 0
            state["store_spent_gold"] = 0
            state["_store_gold_credit"] = 0
        state["exp_round"] = exp_r_new
        if prev_exp_r > 0 and exp_r_new != prev_exp_r:
            # 真正跨回合推进时先清掉上一回合残留的出行与连抽状态（若本包携带新回合出行数据，后文会立刻重新写入）
            if "building_selection_list" not in tok:
                state["weekend_selections"] = {}
            if "weekend_teammate_activity" not in tok:
                state["weekend_teammates"] = {}
            if "edu_activity_data" not in tok:
                state["weekend_special"] = {}
            if "team_building_list" not in tok:
                state["gashapon_list"] = []
            if "edu_mini_games_state_data" not in tok:
                state["minigame_list"] = []
            state["gasha_is_continue"] = False
            state["gasha_select_cnt"] = 0
            state["gasha_is_special"] = False
            state["gasha_pool_stale"] = False
            state["gasha_pending_cnt"] = 0
            state["gasha_refresh_cnt"] = 0
            state["gasha_refresh_price"] = 0
            state["gasha_refreshed_in_session"] = False
            state["_gasha_bought_in_session"] = False
            state["_gasha_pending_grew"] = False
            state["_tb_effect_buf_active"] = False
            state["_tb_effect_is_finish"] = None
            state["_tb_switch_seen_after_buy"] = False
            state["weekday_outing"] = False
        if exp_r_new >= 49:
            # 毕业决赛日 (R49)：强制清除末周周六(R48，含百目鬼周六加训)残留的周末出行状态
            state["weekend_day"] = 0
            state["weekend_train"] = False
            state["weekend_train_cmds"] = []
            state["weekend_map_open"] = False
            state["travel_sub_scene"] = ""
            if state.get("round_type") == 2:
                state["round_type"] = 0
        elif state.get("round_type") == 2 and exp_r_new > 0 and (exp_r_new % 7 in (0, 6)):
            prev_wk_day = int(state.get("weekend_day", 0) or 0)
            state["weekend_day"] = 2 if (exp_r_new % 7 == 0) else 1
            if state["weekend_day"] == 2 and prev_wk_day != 2:
                # 跨入周日时先清掉周六残留面板，实际是否可周日加训由同包/后续下发的 weekend_train 与 train_cmds 决定（2星百目鬼周六未加训时周日仍可加训）
                state["weekend_train"] = False
                state["weekend_train_cmds"] = []

    if "left_round" in tok:
        lrm = _RE_LEFT_ROUND.search(tok)
        if lrm:
            state["left_round"] = int(lrm.group(1))
            if state["left_round"] == 0 and int(state.get("exp_round", 0) or 0) >= 49:
                state["weekend_train"] = False
                state["weekend_train_cmds"] = []
                if state.get("round_type") == 2:
                    state["round_type"] = 0

    # 检测已购扭蛋列表 pending_team_building_list（#82/#1082/#11082 笔记彩蛋单局限 1 次；连抽期间实时同步已购颗数）
    if "pending_team_building_list" in tok:
        ptb_body = _extract_lua_table_body(tok, "pending_team_building_list")
        if ptb_body is not None:
            p_ids = [int(x) for x in _RE_CFG_ID.findall(ptb_body)]
            prev_pcnt = int(state.get("gasha_pending_cnt", 0) or 0)
            state["gasha_pending_cnt"] = len(p_ids)
            if any(pid in (82, 1082, 11082) for pid in p_ids):
                state["note_egg_bought"] = True
                state["note_egg_seen"] = True
            if len(p_ids) == 0:
                state["_gasha_pending_grew"] = False
            elif state.get("_gasha_bought_in_session") and len(p_ids) > prev_pcnt:
                state["_gasha_pending_grew"] = True
                # 若 cs_select_team_building 请求体未含 index，尝试按服务端权威新购 cfg_id 在当前 3 卡池唯一反推槽位
                if int(state.get("gasha_last_bought_idx", 0) or 0) <= 0 and p_ids:
                    bought_cid = int(p_ids[-1])
                    cur_pool_p = state.get("gashapon_list") or []
                    dirty_cur = set(state.get("gasha_dirty_slots") or ())
                    if len(cur_pool_p) == 3:
                        matched_slots = [
                            int(it.get("idx", pos) or pos)
                            for pos, it in enumerate(cur_pool_p, 1)
                            if isinstance(it, dict)
                            and int(it.get("cfg_id", 0) or 0) == bought_cid
                            and int(it.get("idx", pos) or pos) not in dirty_cur
                        ]
                        if len(matched_slots) == 1 and 1 <= matched_slots[0] <= 3:
                            state["gasha_last_bought_idx"] = matched_slots[0]
        elif _RE_PENDING_NOTE_EGG.search(tok):
            state["note_egg_bought"] = True
            state["note_egg_seen"] = True

    # 兼容直接喂入小游戏结算/启动 token 的轻量计数（实机 EDU_MODEL 不含以下请求名，避免与 update_ui_state_from_line 双计）
    if (
        "cs_start_games" in tok
        or "cs_games_result" in tok
        or "sc_games_result" in tok
        or "edu_mini_games_result" in tok
    ):
        state["minigame_play_cnt"] = int(state.get("minigame_play_cnt", 0) or 0) + 1

    # 提取当前持有金币 (currency_list 中 key = 1)
    # 严禁仅凭 state["store_open"] (其来自 edu_store_open_status=true 表示商店解锁而非弹窗打开) 误将抽扭蛋/小游戏扣金记为商店消费！
    prev_gold_tok = int(state.get("gold", 0) or 0)
    gold_spent_in_tok = 0
    if "currency_list" in tok:
        cm = _RE_CURRENCY.search(tok)
        if cm:
            new_gold_tok = int(cm.group(1))
            state["gold"] = new_gold_tok
            store_view_open = _ui_views_has(state.get("active_ui_views") or set(), "edu_store_view")
            if new_gold_tok < prev_gold_tok and (store_view_open or "cs_buy_edu_item" in tok):
                gold_spent_in_tok = prev_gold_tok - new_gold_tok
                state["store_spent_gold"] = int(state.get("store_spent_gold", 0) or 0) + gold_spent_in_tok
                state["_store_gold_credit"] = int(state.get("_store_gold_credit", 0) or 0) + gold_spent_in_tok

    if "rest_status" in tok:
        rsm = _RE_REST_STATUS.search(tok)
        if rsm:
            state["rest_status"] = rsm.group(1) == "true"

    if "round_type" in tok:
        rtm = _RE_ROUND_TYPE.search(tok)
        if rtm:
            prev_rt_val = int(state.get("round_type", 1) or 1)
            rt_val = int(rtm.group(1))
            state["round_type"] = rt_val
            if rt_val == 1:
                state["weekend_day"] = 0
                state["weekend_train"] = False
                state["weekend_train_cmds"] = []
                if prev_rt_val != 1:
                    if "building_selection_list" not in tok:
                        state["weekend_selections"] = {}
                    if "weekend_teammate_activity" not in tok:
                        state["weekend_teammates"] = {}
                    if "edu_activity_data" not in tok:
                        state["weekend_special"] = {}
                    if "team_building_list" not in tok:
                        state["gashapon_list"] = []
                    if "edu_mini_games_state_data" not in tok:
                        state["minigame_list"] = []
                    state["gasha_is_continue"] = False
                    state["gasha_select_cnt"] = 0
                    state["gasha_is_special"] = False
                    state["gasha_pool_stale"] = False
                    state["gasha_last_bought_idx"] = 0
                    state["gasha_dirty_slots"] = set()
                    state["gasha_pending_cnt"] = 0
                    state["gasha_refresh_cnt"] = 0
                    state["gasha_refresh_price"] = 0
                    state["gasha_refreshed_in_session"] = False
                    state["_gasha_bought_in_session"] = False
                    state["_gasha_pending_grew"] = False
                    state["_tb_effect_buf_active"] = False
                    state["_tb_effect_is_finish"] = None
                    state["_tb_select_req_buf_active"] = False
                    state["_tb_select_req_idx"] = 0
                    state["_tb_select_req_choose"] = None
                    state["_tb_switch_seen_after_buy"] = False
                    state["weekday_outing"] = False
            elif rt_val == 2:
                prev_wk_day = int(state.get("weekend_day", 0) or 0)
                exp_r_cur = int(state.get("exp_round", 0) or 0)
                if exp_r_cur > 0 and (exp_r_cur % 7 in (0, 6)):
                    state["weekend_day"] = 2 if (exp_r_cur % 7 == 0) else 1
                elif "building_selection_list" in tok and "building_selection_list = {}" not in tok:
                    state["weekend_day"] = min(2, state.get("weekend_day", 0) + 1)
                elif state.get("weekend_day", 0) == 0:
                    state["weekend_day"] = 1
                if state.get("weekend_day") == 2 and prev_wk_day != 2:
                    state["weekend_train"] = False
                    state["weekend_train_cmds"] = []

    # 提取商店货架商品 (edu_store_info，括号平衡顺序无关解析，兼容白神 0 金免费商品 edu_item_price = {})
    inv_spent_in_tok = 0
    if "edu_store_info" in tok and "items_data" in tok:
        store_scope = _extract_lua_table_body(tok, "edu_store_info") or tok
        op_m = _RE_STORE_OPEN.search(store_scope)
        if op_m:
            state["store_open"] = op_m.group(1) == "true"
            if not state["store_open"]:
                state["_store_gold_credit"] = 0
        items_body = _extract_lua_table_body(store_scope, "items_data")
        if items_body is None:
            items_m = _RE_STORE_ITEMS_1.search(store_scope)
            if not items_m:
                items_m = _RE_STORE_ITEMS_2.search(store_scope)
            items_body = items_m.group(1) if items_m else None
        if items_body is not None:
            prev_items = state.get("store_items") or []
            store_items = _parse_store_items_data(items_body)
            if not store_items and "edu_item_id" in items_body:
                for im_item in _RE_STORE_ITEM.finditer(items_body):
                    iid, inum, iprice = int(im_item.group(1)), int(im_item.group(2)), int(im_item.group(3))
                    store_items.append({"id": iid, "num": inum, "price": iprice})
            if prev_items and store_items:
                prev_ids = {int(x.get("id", 0) or 0) for x in prev_items}
                new_ids = {int(x.get("id", 0) or 0) for x in store_items}
                prev_map: dict[tuple[int, int], int] = {}
                for x in prev_items:
                    k_it = (int(x.get("id", 0) or 0), int(x.get("price", 0) or 0))
                    prev_map[k_it] = prev_map.get(k_it, 0) + int(x.get("num", 0) or 0)
                new_map: dict[tuple[int, int], int] = {}
                for x in store_items:
                    k_it = (int(x.get("id", 0) or 0), int(x.get("price", 0) or 0))
                    new_map[k_it] = new_map.get(k_it, 0) + int(x.get("num", 0) or 0)
                # 严格同店减库判定：无新商品上架 (new_ids <= prev_ids) 且无任何商品库存增加/新价位，防止跨周刷店将下架货误算为购买
                is_same_store_buy = bool(
                    new_ids <= prev_ids
                    and all(new_cnt <= prev_map.get(k, 0) for k, new_cnt in new_map.items())
                )
                if is_same_store_buy:
                    for (k_iid, k_price), old_cnt in prev_map.items():
                        if k_price > 0:
                            new_cnt = new_map.get((k_iid, k_price), 0)
                            if old_cnt > new_cnt:
                                inv_spent_in_tok += (old_cnt - new_cnt) * k_price
                    if inv_spent_in_tok > 0:
                        credit = int(state.get("_store_gold_credit", 0) or 0)
                        used_credit = min(inv_spent_in_tok, credit)
                        state["_store_gold_credit"] = credit - used_credit
                        extra_inv_spent = inv_spent_in_tok - used_credit
                        if extra_inv_spent > 0:
                            state["store_spent_gold"] = int(state.get("store_spent_gold", 0) or 0) + extra_inv_spent
                else:
                    state["_store_gold_credit"] = 0
            state["store_items"] = store_items

    # 兼容单测直接喂入 cs_buy_edu_item 请求（无 currency_list 与 items_data 变动时按货架单价兜底累加）
    if "cs_buy_edu_item" in tok and gold_spent_in_tok == 0 and inv_spent_in_tok == 0:
        m_bid = re.search(r"store_item_id\s*=\s*(\d+)", tok)
        m_bnum = re.search(r"buy_num\s*=\s*(\d+)", tok)
        m_bprice = re.search(r"price\s*=\s*(\d+)", tok)
        buy_n = max(1, int(m_bnum.group(1))) if m_bnum else 1
        unit_p = int(m_bprice.group(1)) if m_bprice else 0
        if unit_p <= 0 and m_bid:
            bid_val = int(m_bid.group(1))
            for it in (state.get("store_items") or []):
                if int(it.get("id", 0) or 0) == bid_val:
                    unit_p = int(it.get("price", 0) or 0)
                    break
        if unit_p > 0:
            state["store_spent_gold"] = int(state.get("store_spent_gold", 0) or 0) + unit_p * buy_n

    # 提取周末队友驻留分布 (weekend_teammate_activity)
    if "weekend_teammate_activity" in tok:
        if "weekend_teammate_activity = {}" in tok:
            state["weekend_teammates"] = {}
        else:
            wt_m = _RE_WK_TEAMMATE_ACT.search(tok)
            if wt_m:
                w_mates = {}
                for blk in _RE_WK_TEAMMATE_BLK.finditer(wt_m.group(1)):
                    sel_id = int(blk.group(1))
                    cnt = len(_RE_TEAMMATE_CFG_ID.findall(blk.group(2)))
                    if cnt > 0:
                        w_mates[sel_id] = cnt
                state["weekend_teammates"] = w_mates

    # 提取周末建筑分支详情 (building_selection_list) 与周末单次特殊活动 (edu_activity_data)
    if "building_selection_list" in tok and "building_selection_list = {}" not in tok:
        if "team_building_list" not in tok:
            state["gashapon_list"] = []
        if "edu_mini_games_state_data" not in tok:
            state["minigame_list"] = []
        bs_m = _RE_BLDG_SEL_LIST.search(tok)
        if bs_m:
            sels = {}
            for sm_blk in _RE_BLDG_SEL_ITEM.finditer(bs_m.group(1)):
                ps_cost = int(sm_blk.group(1))
                sel_id = int(sm_blk.group(2))
                status = int(sm_blk.group(3))
                w_raw = sm_blk.group(4) or ""
                base_gold = 0
                tips_gold = 0
                w_lvl = 1
                if "all_work_currency" in w_raw:
                    bm_g = _RE_WORK_CURRENCY.search(w_raw)
                    if bm_g:
                        base_gold = int(bm_g.group(1))
                if "work_tips" in w_raw:
                    tm_g = _RE_WORK_TIPS.search(w_raw)
                    if tm_g:
                        tips_gold = int(tm_g.group(1))
                if "work_level" in w_raw:
                    lm_g = _RE_WORK_LEVEL.search(w_raw)
                    if lm_g:
                        w_lvl = int(lm_g.group(1))
                # status=1 为常规可用，status=2(8折特价)/3(特级机台或散心双倍)/4(打工急招2倍) 均为周末单次特殊活动激活态！
                if status > 0:
                    sels[sel_id] = {
                        "sel_id": sel_id,
                        "status": status,
                        "is_urgent": status == 4,
                        "ps_cost": ps_cost,
                        "base_gold": base_gold,
                        "tips_gold": tips_gold,
                        "total_gold": base_gold + tips_gold,
                        "work_level": w_lvl,
                    }
            state["weekend_selections"] = sels
            if int(state.get("round_type", 1) or 1) == 1 and any(
                int(k) in (1, 2, 3, 5, 6, 13, 14, 17, 19, 20) for k in sels
            ):
                state["weekday_outing"] = True

    if "weekdays_activity" in tok:
        wa_m = _RE_WEEKDAYS_ACTIVITY.search(tok)
        if wa_m:
            state["weekday_outing"] = wa_m.group(1) == "true"

    if "edu_activity_data" in tok:
        ead_m = _RE_EDU_ACT_DATA.search(tok)
        if ead_m:
            if ead_m.group(1) and ead_m.group(2):
                state["weekend_special"] = {
                    "sel_id": int(ead_m.group(1)),
                    "act_id": int(ead_m.group(2)),
                }
            else:
                state["weekend_special"] = {}

    # 提取 6号建筑·扭蛋机三选一池、实时档位刷新权重与连抽状态 (edu_team_building_data，括号平衡解析，防与商店权重混淆并兼容连抽局部刷新包)
    if "edu_team_building_data" in tok or "team_building_list" in tok:
        tb_scope = _extract_lua_table_body(tok, "edu_team_building_data")
        if tb_scope is None and "team_building_list" in tok:
            # 兼容精简测试桩（无外层 edu_team_building_data 包裹，截取 team_building_list 之后段落避免串入商店 weight_distribution）
            tb_pos = tok.find("team_building_list")
            tb_scope = tok[tb_pos:] if tb_pos >= 0 else tok
        if tb_scope:
            if "weight_distribution" in tb_scope:
                wd_body = _extract_lua_table_body(tb_scope, "weight_distribution")
                if not wd_body:
                    wd_m = _RE_GASHA_WEIGHTS.search(tb_scope)
                    wd_body = wd_m.group(1) if wd_m else None
                if wd_body:
                    w_dist = {}
                    for km in _RE_KV_UINT.finditer(wd_body):
                        k_w, v_w = int(km.group(1)), int(km.group(2))
                        if 1 <= k_w <= 4:
                            w_dist[k_w] = v_w
                    if w_dist:
                        state["gasha_weights"] = w_dist

            ic_m = _RE_GASHA_IS_CONTINUE.search(tb_scope)
            if ic_m:
                state["gasha_is_continue"] = ic_m.group(1) == "true"
            sc_m = _RE_GASHA_SELECT_CNT.search(tb_scope)
            if sc_m:
                state["gasha_select_cnt"] = int(sc_m.group(1))
            sp_m = _RE_GASHA_IS_SPECIAL.search(tb_scope)
            if sp_m:
                state["gasha_is_special"] = sp_m.group(1) == "true"
            rc_m = _RE_GASHA_REFRESH_CNT.search(tb_scope)
            if rc_m:
                new_rc = int(rc_m.group(1))
                prev_rc = int(state.get("gasha_refresh_cnt", 0) or 0)
                if new_rc > prev_rc:
                    state["gasha_refreshed_in_session"] = True
                    cur_wk_r = min(7, max(1, (infer_exp_round(state) - 1) // 7 + 1))
                    state.setdefault("waka_refresh_used_weeks", set()).add(cur_wk_r)
                state["gasha_refresh_cnt"] = new_rc
            rp_m = _RE_GASHA_REFRESH_PRICE.search(tb_scope)
            if rp_m:
                state["gasha_refresh_price"] = int(rp_m.group(1))
            elif "team_building_refresh_price = {}" in tb_scope:
                state["gasha_refresh_price"] = 0

            if "team_building_list" in tb_scope:
                tb_list_body = _extract_lua_table_body(tb_scope, "team_building_list")
                if tb_list_body is None:
                    tb_m = _RE_TEAM_BLDG_LIST.search(tb_scope)
                    tb_list_body = tb_m.group(1) if tb_m else None
                if tb_list_body is not None:
                    g_list = _parse_team_building_list_items(tb_list_body)
                    if g_list:
                        prev_g_list = state.get("gashapon_list") or []
                        state["gashapon_list"] = g_list
                        state["gasha_pool_stale"] = False
                        state["gasha_last_bought_idx"] = 0
                        state["gasha_dirty_slots"] = set()
                        if any(int(item.get("cfg_id", 0) or 0) in (82, 1082, 11082) for item in g_list):
                            state["note_egg_seen"] = True
                        if int(state.get("round_type", 1) or 1) == 1 and any(
                            int(item.get("cfg_id", 0) or 0) < 20000 for item in g_list
                        ):
                            state["weekday_outing"] = True
                        # 羽濑川/春澄触发「再买一个」连抽（或文班刷新出新池）兜底识别与即时解锁：
                        if (
                            state.get("gasha_is_continue")
                            or int(state.get("gasha_select_cnt", 0) or 0) > 0
                            or (
                                state.get("_gasha_bought_in_session")
                                and (
                                    int(state.get("edu_state_id", 0) or 0) == 11
                                    or _ui_views_has(state.get("active_ui_views") or set(), "edu_item_select_view")
                                )
                                and (g_list != prev_g_list or ic_m is None)
                            )
                        ):
                            state["gasha_is_continue"] = True
                            if int(state.get("gasha_select_cnt", 0) or 0) <= 0:
                                state["gasha_select_cnt"] = max(1, int(state.get("gasha_pending_cnt", 0) or 0))
                            state["train_anim_lock"] = False
                        elif state.get("gasha_refreshed_in_session"):
                            state["train_anim_lock"] = False

    # 提取百目鬼『周末加训』标识 (weekend_train) 与周末 6 大训练面板 (weekend_train_cmds，含 2 星百目鬼周日加训)
    wt_flag_m = _RE_WEEKEND_TRAIN.search(tok) if "weekend_train" in tok else None
    if wt_flag_m:
        is_wt = wt_flag_m.group(1) == "true"
        state["weekend_train"] = is_wt
        if not is_wt:
            state["weekend_train_cmds"] = []
    has_train_cmds = "train_cmds" in tok
    if has_train_cmds:
        empty_train_cmds = "train_cmds = {}" in tok
        if not empty_train_cmds:
            if state.get("round_type") == 2 or state.get("weekend_train"):
                wt_cmds = parse_train_cmd_block(tok)
                if len(wt_cmds) == 6:
                    state["weekend_train_cmds"] = wt_cmds
                    if not (wt_flag_m and wt_flag_m.group(1) == "false"):
                        state["weekend_train"] = True
            state["train_anim_lock"] = False
        elif state.get("round_type") == 2:
            state["weekend_train_cmds"] = []

    # 提取已学技能列表 (available_skills = { 6800103, ... } 或增量 [idx] = skill_id)
    if "available_skills" in tok:
        learned = state.setdefault("learned_skills", set())
        for ask_m in _RE_AVAIL_SKILLS.finditer(tok):
            cleaned_sk = _RE_BRACKET_ASSIGN.sub(" ", ask_m.group(1))
            for sid_str in _RE_SKILL_NUM.findall(cleaned_sk):
                sid_i = int(sid_str)
                if sid_i > 0:
                    learned.add(sid_i)

    # 日期推进时收起旧周末地图标记（仅真正跨回合推进才清空，防同回合买道具刷包误清大地图/公园状态）
    if erm and int(state.get("exp_round", 0) or 0) != prev_exp_r_for_reset:
        state["weekend_map_open"] = False
        state["travel_sub_scene"] = ""

    # 提取周末 3号建筑·电玩小游戏三选一池 (edu_mini_games_state_data -> games_list)
    if "edu_mini_games_state_data" in tok and "games_list" in tok:
        mg_m = _RE_GAMES_LIST.search(tok)
        if mg_m:
            m_list = []
            for idx_i, mm_g in enumerate(_RE_GAME_ITEM.finditer(mg_m.group(1)), 1):
                gid = int(mm_g.group(1))
                price = int(mm_g.group(2))
                mates = len(_RE_TEAMMATE_CFG_ID.findall(mm_g.group(3)))
                m_list.append({"idx": idx_i, "game_id": gid, "price": price, "mates": mates})
            if m_list:
                state["minigame_list"] = m_list


_OCCLUDING_UI_VIEW_SUFFIXES = (
    "edu_train_loading_view",
    "common_loading_view",
    "slot_machine_view",
    "effect_animation_popup_view",
    "education_match_prepare_view_v4",
    "match_result_main_view",
    "education_manager_transition_view",
    "story_end_transition_view",
    "edu_item_select_result_view",
    "education_skill_choice_result",
    "shoot_ball_qmodel_view",
    "puzzle_qmodel_view",
    "edu_agenda_week_summarize_view",
    "education_final_settlement_view",
    "edu_settlement_view",
)


# 部分瞬态动画/剧情/老虎机/小游戏弹窗被引擎直接销毁或跨 4KB 刷盘截断时未匹配 CloseUIView；
# 回到主待命状态(1/104)、打开主训练视图或切入主/二级训练场景时主动回收防永久锁死隐藏
_STALE_MODAL_CLEANUP_SUFFIXES = (
    "slot_machine_view",
    "effect_animation_popup_view",
    "education_match_prepare_view_v4",
    "match_result_main_view",
    "education_manager_transition_view",
    "story_end_transition_view",
    "story_view",
    "story_popup_view",
    "edu_item_select_result_view",
    "education_skill_choice_result",
    "shoot_ball_qmodel_view",
    "puzzle_qmodel_view",
    "edu_agenda_week_summarize_view",
    "education_final_settlement_view",
    "edu_settlement_view",
    "edu_stock_settlement_view",
    "edu_stock_choice_view",
    "education_match_reward_pop_view",
    "education_target_success_view",
    "task_success_view",
    "education_note_effect_view",
    "education_event_result_pop_view_v2",
    "lottery_result_view",
    "mechanism_close_view",
)


_OCCLUDING_SUFFIX_SET = frozenset(_OCCLUDING_UI_VIEW_SUFFIXES)
_STALE_MODAL_SUFFIX_SET = frozenset(_STALE_MODAL_CLEANUP_SUFFIXES)
_GASHAPON_VIEW_SET = frozenset(("edu_item_select_view", "gashapon_screen", "edu_gashapon_view"))
_MINIGAME_VIEW_SET = frozenset(("mini_game_choose_view", "minigame_screen"))
_PARK_VIEW_SET = frozenset(("park_screen", "edu_park_view"))


def _ui_views_has(active_views: set, *suffixes: str) -> bool:
    if not active_views or not suffixes:
        return False
    if len(suffixes) == 1:
        suf = suffixes[0]
        if "." not in suf:
            for v in active_views:
                vs = v.strip() if isinstance(v, str) else str(v).strip()
                if vs.rsplit(".", 1)[-1] == suf:
                    return True
            return False
    elif all("." not in s for s in suffixes):
        suf_set = frozenset(suffixes)
        for v in active_views:
            vs = v.strip() if isinstance(v, str) else str(v).strip()
            if vs.rsplit(".", 1)[-1] in suf_set:
                return True
        return False
    for v in active_views:
        vs = v.strip() if isinstance(v, str) else str(v).strip()
        for suf in suffixes:
            if vs == suf or vs.endswith("." + suf):
                return True
    return False


def _ui_views_discard_suffix(active_views: set, *suffixes: str) -> bool:
    if not active_views or not suffixes:
        return False
    removed = False
    if all("." not in s for s in suffixes):
        suf_set = frozenset(suffixes)
        to_remove = [
            v for v in active_views
            if (v.strip() if isinstance(v, str) else str(v).strip()).rsplit(".", 1)[-1] in suf_set
        ]
        if to_remove:
            active_views.difference_update(to_remove)
            return True
        return False
    for v in list(active_views):
        vs = v.strip() if isinstance(v, str) else str(v).strip()
        if any(vs == suf or vs.endswith("." + suf) for suf in suffixes):
            active_views.discard(v)
            removed = True
    return removed


def parse_skill_state_block(block_text: str) -> list[dict]:
    """解析 [EDU_MODEL]_SwitchState 进入状态: 22 的 skill_list 三张候选卡字典。"""
    if not block_text or "skill_id" not in block_text:
        return []
    sl_m = _RE_SKILL_LIST.search(block_text)
    body = sl_m.group(1) if sl_m else block_text
    cards = []
    for item_m in _RE_SKILL_ITEM.finditer(body):
        raw = item_m.group(1)
        kv_map = {}
        for kv in _RE_WORD_INT.finditer(raw):
            kv_map[kv.group(1)] = int(kv.group(2))
        sid = kv_map.get("skill_id", 0)
        if sid > 0:
            cards.append({
                "note_id": kv_map.get("note_id", 0),
                "refresh_cnt": kv_map.get("refresh_cnt", 0),
                "skill_id": sid,
                "skill_lib_type": kv_map.get("skill_lib_type", 0),
                "supactor_card_id": kv_map.get("supactor_card_id", 0),
            })
    return cards


def update_ui_state_from_line(
    state: dict,
    line: str,
    skill_buf: Optional[list] = None,
    *,
    preserve_edu_data: bool = False,
) -> dict:
    """
    增量维护育成 UI 场景、打开的 UIView 集合、剧情选择节点、选技能三选一池与动画遮挡锁。
    skill_buf: 可选单元素列表 [""]，用于跨行拼接 _SwitchState 进入状态: 22 { ... }。
    preserve_edu_data: 为 True 时，遇到 cs_start_education 仅清 UI 视图与弹窗锁，不抹除已还原的 EDU_MODEL 数据字段。
    返回 {"changed": bool, "skill_popup_ready": bool, "mode": str}。
    """
    has_skill_buf = skill_buf is not None and bool(skill_buf[0])
    has_tb_buf = bool(state.get("_tb_effect_buf_active"))
    has_tb_sel_buf = bool(state.get("_tb_select_req_buf_active"))
    has_initactor_buf = bool(state.get("_initactor_req_buf_active"))
    has_preview_auto_buf = bool(state.get("_preview_auto_req_buf_active"))
    # 极速快路径：98.8%+ 日志行不含任何 UI/状态机触发关键词，零状态变更、仅算一次 mode
    if (
        not has_skill_buf
        and not has_tb_buf
        and not has_tb_sel_buf
        and not has_initactor_buf
        and not has_preview_auto_buf
        and _UI_LINE_TRIGGER_SEARCH(line) is None
    ):
        if "active_ui_views" not in state:
            state["active_ui_views"] = set()
        if "learned_skills" not in state:
            state["learned_skills"] = set()
        return {
            "changed": False,
            "skill_popup_ready": False,
            "mode": compute_active_hud_view_mode(state),
        }

    prev_mode = compute_active_hud_view_mode(state)
    prev_pre_cid = state.get("pre_edu_char_id")
    skill_popup_ready = False
    views = state.setdefault("active_ui_views", set())
    learned = state.setdefault("learned_skills", set())

    def _activate_chained_gacha_unlock() -> None:
        """实机铁证：羽濑川/春澄触发「再买一个」连抽时客户端保持 LockData 不解锁，且仅替换被买走的那 1 个槽位。"""
        state["train_anim_lock"] = False
        state["gasha_is_continue"] = True
        state["gasha_select_cnt"] = max(
            int(state.get("gasha_select_cnt", 0) or 0) + 1,
            int(state.get("gasha_pending_cnt", 0) or 0),
            1,
        )
        state["gasha_pool_stale"] = True
        last_idx = int(state.get("gasha_last_bought_idx", 0) or 0)
        cur_pool = state.get("gashapon_list") or []
        dirty_set = set(state.get("gasha_dirty_slots") or ())
        if 1 <= last_idx <= 3 and len(cur_pool) == 3:
            dirty_set.add(last_idx)
        else:
            dirty_set = {1, 2, 3}
        state["gasha_dirty_slots"] = dirty_set
        state["gasha_chain_event_seq"] = int(state.get("gasha_chain_event_seq", 0) or 0) + 1
        state["gasha_refreshed_in_session"] = False
        state["_gasha_pending_grew"] = False

    def _finalize_tb_select_req() -> None:
        idx_v = int(state.get("_tb_select_req_idx", 0) or 0)
        ch_v = state.get("_tb_select_req_choose")
        if ch_v is False or idx_v <= 0:
            state["gasha_last_bought_idx"] = 0
        elif 1 <= idx_v <= 3:
            state["gasha_last_bought_idx"] = idx_v
        state["_tb_select_req_buf_active"] = False
        state["_tb_select_req_idx"] = 0
        state["_tb_select_req_choose"] = None

    # 0c. 处理跨行 request_call: education.cs_edu_initactor_record / cs_preview_auto_education 内的 initactor_cfg_id
    if has_initactor_buf:
        pm_buf = _RE_INITACTOR_CFG.search(line)
        if pm_buf:
            state["pre_edu_char_id"] = int(pm_buf.group(1))
            state["_initactor_req_buf_active"] = False
        elif line.strip() == "}" or line.startswith("["):
            state["_initactor_req_buf_active"] = False

    if has_preview_auto_buf:
        pm_auto = _RE_INITACTOR_CFG.search(line)
        if pm_auto:
            if any(_is_pre_edu_formation_view(x) for x in views):
                state["pre_edu_char_id"] = int(pm_auto.group(1))
            state["_preview_auto_req_buf_active"] = False
        elif line.strip() == "}" or line.startswith("["):
            state["_preview_auto_req_buf_active"] = False

    # 0b. 处理跨行 request_call: education.cs_select_team_building 内的 index / is_choose 字段
    if has_tb_sel_buf:
        im_tb = _RE_TB_SELECT_IDX.search(line)
        if im_tb:
            state["_tb_select_req_idx"] = int(im_tb.group(1))
        cm_tb = _RE_TB_SELECT_CHOOSE.search(line)
        if cm_tb:
            state["_tb_select_req_choose"] = cm_tb.group(1) == "true"
        if "}" in line or line.startswith("["):
            _finalize_tb_select_req()

    # 0a. 处理跨行 dispatch: education.sc_team_building_effect 内的 is_finish 字段
    if has_tb_buf:
        fm = _RE_IS_FINISH.search(line)
        if fm:
            is_fin = fm.group(1) == "true"
            state["_tb_effect_buf_active"] = False
            state["_tb_effect_is_finish"] = is_fin
            if not is_fin and state.get("_gasha_bought_in_session"):
                _activate_chained_gacha_unlock()
            elif is_fin:
                state["_gasha_pending_grew"] = False
        elif line.strip() == "}" or line.startswith("["):
            state["_tb_effect_buf_active"] = False
            # 精简日志兜底：仅当 sc_team_building_effect 块闭合时未见 is_finish=true、未切状态且 pending 增长，才判定连抽
            if (
                state.get("_gasha_bought_in_session")
                and state.get("_gasha_pending_grew")
                and state.get("_tb_effect_is_finish") is not True
                and not state.get("_tb_switch_seen_after_buy")
            ):
                _activate_chained_gacha_unlock()

    # 0. 处理跨行的 _SwitchState 进入状态: 22 { skill_list = ... }
    if has_skill_buf:
        skill_buf[0] += line
        if skill_buf[0].count("{") > 0 and skill_buf[0].count("}") >= skill_buf[0].count("{"):
            parsed_cards = parse_skill_state_block(skill_buf[0])
            skill_buf[0] = ""
            if parsed_cards:
                state["cur_skill_choices"] = parsed_cards
                skill_popup_ready = True
        elif len(skill_buf[0]) > 16384:
            skill_buf[0] = ""

    # 1. [SceneMgr] 场景激活切换：ycjm01(一级主界面) <-> ycjm02(二级6项训练界面) & hbyc01(海滩合宿夏日特训单场景)
    if "[SceneMgr]" in line:
        if "SetActiveScene:" in line:
            if "ycjm01" in line:
                state["ycjm_scene"] = "ycjm01"
                state["is_beach_scene"] = False
                state["store_open"] = False
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
                cur_est = int(state.get("edu_state_id", 0) or 0)
                in_active_story = bool(state.get("in_story_choice")) or _ui_views_has(views, "story_view")
                if cur_est == 2 and not in_active_story:
                    state["edu_state_id"] = 1
                if in_active_story and cur_est == 2:
                    _ui_views_discard_suffix(
                        views,
                        "edu_train_loading_view",
                        "common_loading_view",
                        "edu_store_view",
                    )
                else:
                    _ui_views_discard_suffix(
                        views,
                        *_STALE_MODAL_CLEANUP_SUFFIXES,
                        "edu_train_loading_view",
                        "common_loading_view",
                        "edu_store_view",
                    )
            elif "ycjm02" in line:
                state["ycjm_scene"] = "ycjm02"
                state["is_beach_scene"] = False
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
                state["in_story_choice"] = False
                state["train_anim_lock"] = False
                if int(state.get("edu_state_id", 0) or 0) == 2:
                    state["edu_state_id"] = 1
                _ui_views_discard_suffix(
                    views,
                    *_STALE_MODAL_CLEANUP_SUFFIXES,
                    "edu_train_loading_view",
                    "common_loading_view",
                    "edu_store_view",
                )
                state["store_open"] = False
            elif "hbyc01" in line or "夏日特训" in line:
                state["ycjm_scene"] = "ycjm01"
                state["is_beach_scene"] = True
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
            elif "主界面场景" in line or "大厅" in line or "bsjm" in line:
                state["ycjm_scene"] = ""
                state["is_beach_scene"] = False
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
        elif "UnloadSceneFinish:" in line:
            if "hbyc01" in line or "夏日特训" in line:
                state["is_beach_scene"] = False
                if not _ui_views_has(views, "education_train_view_v3"):
                    state["ycjm_scene"] = ""
            elif not state.get("is_beach_scene"):
                if "ycjm01" in line and state.get("ycjm_scene") == "ycjm01":
                    state["ycjm_scene"] = ""
                elif "ycjm02" in line and state.get("ycjm_scene") == "ycjm02":
                    state["ycjm_scene"] = ""

    # 1b. 海滩合宿(hbyc01)无独立 ycjm02 场景，点『训练』进入6按钮面板时会触发 Toggle 状态切换 _s_set_isOn
    if (
        state.get("is_beach_scene")
        and "UnityEngineUIToggleWrap:_s_set_isOn" in line
        and not state.get("train_anim_lock")
        and (_ui_views_has(views, "education_train_view_v3") or state.get("ycjm_scene") == "ycjm01")
    ):
        state["ycjm_scene"] = "ycjm02"
        _ui_views_discard_suffix(views, *_STALE_MODAL_CLEANUP_SUFFIXES, "edu_train_loading_view", "common_loading_view")

    # 1c. [CameraStack] 提前捕获 ycjm01 <-> ycjm02 切镜信号（比 SetActiveScene 早 ~20 行，降低 4KB 日志分块刷盘的切位延迟）
    if (
        "[CameraStack]ResetBaseCamera:" in line
        and not state.get("is_beach_scene")
        and not state.get("train_anim_lock")
        and not state.get("store_open")
        and not state.get("in_story_choice")
    ):
        if "=> [EduSceneCamera2-1]" in line and state.get("ycjm_scene") == "ycjm01":
            state["ycjm_scene"] = "ycjm02"
            state["weekend_map_open"] = False
            state["travel_sub_scene"] = ""
            if int(state.get("edu_state_id", 0) or 0) == 2:
                state["edu_state_id"] = 1
            _ui_views_discard_suffix(
                views,
                *_STALE_MODAL_CLEANUP_SUFFIXES,
                "edu_train_loading_view",
                "common_loading_view",
                "edu_store_view",
            )
        elif "=> [EduSceneCamera1-1]" in line and state.get("ycjm_scene") == "ycjm02":
            state["ycjm_scene"] = "ycjm01"

    # 2. [UIManager] OpenUIView / CloseUIView / HideUIView / CloseAll 精确入栈出栈（兼容带 <color=cyan> 与纯文本）
    if "[UIManager]" in line and "CloseAll" in line:
        views.clear()
        state["in_story_choice"] = False
        state["store_open"] = False
        state["_store_gold_credit"] = 0
        state["cur_skill_choices"] = []
        state["weekend_map_open"] = False
        state["travel_sub_scene"] = ""
        if not state.get("ycjm_scene"):
            state["pre_edu_char_id"] = None
    elif "[UIManager]" in line and ("OpenUIView" in line or "CloseUIView" in line or "HideUIView" in line):
        um = _RE_UI_MGR_1.search(line)
        if not um:
            um = _RE_UI_MGR_2.search(line)
        if um:
            act_op, vname = um.group(1), um.group(2).strip()
            if act_op == "OpenUIView":
                views.add(vname)
                if vname.endswith("edu_store_view"):
                    state["store_open"] = True
                elif vname.endswith("education_train_view_v3"):
                    cur_est = int(state.get("edu_state_id", 0) or 0)
                    if cur_est in (0, 1, 104) or (
                        cur_est == 2 and not state.get("in_story_choice") and not _ui_views_has(views, "story_view")
                    ):
                        if cur_est == 2:
                            state["edu_state_id"] = 1
                        state["train_anim_lock"] = False
                        _ui_views_discard_suffix(views, *_STALE_MODAL_CLEANUP_SUFFIXES, "edu_train_loading_view", "common_loading_view")
                    if state.get("is_beach_scene"):
                        state["ycjm_scene"] = "ycjm01"
                elif vname.endswith("education_note_effect_view"):
                    _ui_views_discard_suffix(views, "edu_train_loading_view", "common_loading_view")
                elif vname.endswith("education_skill_choice_view_v2") and state.get("cur_skill_choices"):
                    skill_popup_ready = True
                elif vname.endswith("mini_game_choose_view"):
                    if int(state.get("round_type", 1) or 1) == 1:
                        state["weekday_outing"] = True
                elif vname.endswith("edu_item_select_view"):
                    # 经理老虎机特惠扭蛋三选一（cfg_id >= 20000）复用 edu_item_select_view，严禁在无野上/非出行日误置 weekday_outing！
                    if int(state.get("round_type", 1) or 1) == 1:
                        g_cur = state.get("gashapon_list") or []
                        if not is_special_event_gasha_pool(g_cur) and (
                            any(int(x.get("cfg_id", 0) or 0) < 20000 for x in g_cur)
                            or bool(state.get("weekend_map_open"))
                            or is_nogami_extra_outing_day(state)
                        ):
                            state["weekday_outing"] = True
                elif vname.endswith("edu_spell_skill_view"):
                    # 实机铁证：春澄/羽濑川/和歌触发连抽或「增强款/超增强款」现场升级时会弹技能特写横幅遮挡 2~3 秒；
                    # 期间暂停抢跑 OCR 并保持旧池过期态，待 CloseUIView 关窗定型后再精准抓 1 帧！
                    if state.get("gasha_is_continue") or _ui_views_has(views, "edu_item_select_view"):
                        state["gasha_spell_popup_open"] = True
                        if state.get("gasha_is_continue"):
                            state["gasha_pool_stale"] = True
                elif "ui_education_formation_main_player_panel" in vname and not state.get("ycjm_scene"):
                    pass
                elif vname.endswith("edu_auto_main_view_v2") or vname.endswith("edu_auto_main_view"):
                    state["pre_edu_char_id"] = None
                    state["_initactor_req_buf_active"] = False
                    state["_preview_auto_req_buf_active"] = False
                    for fv in list(views):
                        if _is_pre_edu_formation_view(fv):
                            views.discard(fv)
            else:
                views.discard(vname)
                short_v = vname.rsplit(".", 1)[-1]
                _ui_views_discard_suffix(views, short_v)
                if short_v == "story_view":
                    state["in_story_choice"] = False
                elif short_v == "education_skill_choice_view_v2":
                    state["cur_skill_choices"] = []
                    if state.get("edu_state_id") == 22:
                        state["edu_state_id"] = 1
                elif short_v == "edu_store_view":
                    state["store_open"] = False
                    state["_store_gold_credit"] = 0
                    if state.get("is_beach_scene"):
                        state["ycjm_scene"] = "ycjm01"
                elif short_v == "edu_item_select_view":
                    if is_special_event_gasha_pool(state.get("gashapon_list")):
                        state["gashapon_list"] = []
                        state["gasha_is_special"] = False
                    state["gasha_is_continue"] = False
                    state["gasha_select_cnt"] = 0
                    state["gasha_pool_stale"] = False
                    state["gasha_spell_popup_open"] = False
                    state["gasha_last_bought_idx"] = 0
                    state["gasha_dirty_slots"] = set()
                    state["gasha_pending_cnt"] = 0
                    state["gasha_refreshed_in_session"] = False
                    state["_gasha_bought_in_session"] = False
                    state["_gasha_pending_grew"] = False
                    state["_tb_effect_buf_active"] = False
                    state["_tb_effect_is_finish"] = None
                    state["_tb_select_req_buf_active"] = False
                    state["_tb_select_req_idx"] = 0
                    state["_tb_select_req_choose"] = None
                    state["_tb_switch_seen_after_buy"] = False
                elif short_v == "edu_spell_skill_view":
                    state["gasha_spell_popup_open"] = False
                    # 技能特写横幅关闭后（增强/超增强已定型且 3 卡完全露出），若仍在连抽态则推进事件号触发精准 OCR（不递增 select_cnt）
                    if state.get("gasha_is_continue") and (
                        _ui_views_has(views, "edu_item_select_view") or int(state.get("edu_state_id", 0) or 0) == 11
                    ):
                        state["train_anim_lock"] = False
                        state["gasha_pool_stale"] = True
                        state["gasha_chain_event_seq"] = int(state.get("gasha_chain_event_seq", 0) or 0) + 1
                elif short_v == "edu_item_select_result_view":
                    # 连抽（再买一个）结算弹窗关闭后，若 edu_item_select_view 仍在栈内且已处于连抽态，立刻解除过渡锁展示新池
                    if _ui_views_has(views, "edu_item_select_view") and (
                        state.get("gasha_is_continue") or int(state.get("gasha_select_cnt", 0) or 0) > 0
                    ):
                        state["train_anim_lock"] = False
                elif short_v == "edu_train_loading_view":
                    if state.get("is_beach_scene"):
                        state["ycjm_scene"] = "ycjm01"
                elif short_v == "edu_travel_selection_info_view":
                    # 实机中该视图是点击公园/餐厅圆圈后弹出的确认详情框，关闭后人仍在公园/餐厅三/二选一界面，绝不可清空 travel_sub_scene
                    pass
                elif _is_pre_edu_formation_view(vname) or _is_pre_edu_formation_view(short_v):
                    if not any(_is_pre_edu_formation_view(x) for x in views):
                        state["pre_edu_char_id"] = None
                        state["_initactor_req_buf_active"] = False
                        state["_preview_auto_req_buf_active"] = False

    # 3. 音频环境精确锚定周末外出层级（实机铁证：无加训周末开场及从扭蛋/街机退出时均发「周末主界面」直落 4 建筑大地图；
    #    进公园/餐厅三/二选一圆圈界面时不弹新 UIView，直接发「公园/餐厅」AMB 事件）
    if "PostAMBEvent:" in line:
        if "育成训练-公园" in line:
            state["weekend_map_open"] = True
            state["travel_sub_scene"] = "park"
            if int(state.get("round_type", 1) or 1) == 1:
                state["weekday_outing"] = True
        elif "育成训练-餐厅" in line:
            state["weekend_map_open"] = True
            state["travel_sub_scene"] = "restaurant"
            if int(state.get("round_type", 1) or 1) == 1:
                state["weekday_outing"] = True
        elif "育成训练-周末主界面" in line:
            state["weekend_map_open"] = True
            state["travel_sub_scene"] = ""
            if int(state.get("round_type", 1) or 1) == 1:
                state["weekday_outing"] = True

    # 4. 剧情分支节点进出
    if "[SCENARIO]进入选择节点" in line:
        state["in_story_choice"] = True
    if "request_call:" in line and ("education.cs_event_branch" in line or "education.cs_event_finish" in line):
        state["in_story_choice"] = False
        if "education.cs_event_finish" in line:
            _ui_views_discard_suffix(views, "story_view", "story_popup_view", "story_end_transition_view")

    # 5. [EDU_MODEL]_SwitchState 状态机（22=选技能，104=周末外出大地图，11=扭蛋三选一，14=街机三选一，105=建筑确认框）
    if "[EDU_MODEL]_SwitchState" in line:
        enter_m = _RE_SWITCH_ENTER.search(line)
        leave_m = _RE_SWITCH_LEAVE.search(line)
        if enter_m:
            st_id = int(enter_m.group(1))
            state["edu_state_id"] = st_id
            if st_id in (1, 104):
                state["in_story_choice"] = False
                _ui_views_discard_suffix(views, *_STALE_MODAL_CLEANUP_SUFFIXES, "edu_train_loading_view", "common_loading_view")
                if st_id == 104:
                    state["weekend_map_open"] = True
                    state["travel_sub_scene"] = ""
                    if int(state.get("round_type", 1) or 1) == 1:
                        state["weekday_outing"] = True
            elif st_id == 14:
                if int(state.get("round_type", 1) or 1) == 1:
                    state["weekday_outing"] = True
            elif st_id == 11:
                # 经理老虎机特惠扭蛋三选一（cfg_id >= 20000）复用状态 11，绝不可一刀切标成野上平日额外出行
                if int(state.get("round_type", 1) or 1) == 1:
                    g_cur_st = state.get("gashapon_list") or []
                    if not is_special_event_gasha_pool(g_cur_st) and (
                        any(int(x.get("cfg_id", 0) or 0) < 20000 for x in g_cur_st)
                        or bool(state.get("weekend_map_open"))
                        or is_nogami_extra_outing_day(state)
                    ):
                        state["weekday_outing"] = True
            elif st_id == 15:
                _ui_views_discard_suffix(views, "edu_train_loading_view", "common_loading_view")
            elif st_id in (2, 16, 101, 110):
                state["store_open"] = False
                _ui_views_discard_suffix(views, "edu_store_view", "puzzle_qmodel_view", "shoot_ball_qmodel_view")
                if st_id == 16:
                    # 比赛日待开赛态（每周周一比赛日 & 决赛日 R49）：清除周末残留与训练过场锁，防误判为周末外出
                    state["train_anim_lock"] = False
                    state["in_story_choice"] = False
                    state["weekend_day"] = 0
                    state["weekend_train"] = False
                    state["weekend_train_cmds"] = []
                    state["weekend_map_open"] = False
                    state["travel_sub_scene"] = ""
                    if state.get("round_type") == 2:
                        state["round_type"] = 0
                    _ui_views_discard_suffix(views, *_STALE_MODAL_CLEANUP_SUFFIXES, "edu_train_loading_view", "common_loading_view")
            elif st_id == 5:
                state["ycjm_scene"] = ""
                state["is_beach_scene"] = False
                state["train_anim_lock"] = False
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
            elif st_id == 105:
                if "building_id = 1" in line:
                    state["travel_sub_scene"] = "park"
                elif "building_id = 8" in line:
                    state["travel_sub_scene"] = "restaurant"
            elif st_id == 22:
                if "skill_id" in line and line.count("}") >= line.count("{") and line.count("{") > 0:
                    parsed_cards = parse_skill_state_block(line)
                    if parsed_cards:
                        state["cur_skill_choices"] = parsed_cards
                        skill_popup_ready = True
                elif skill_buf is not None:
                    skill_buf[0] = line
        elif leave_m:
            lv_id = int(leave_m.group(1))
            if lv_id == 2:
                state["in_story_choice"] = False
                _ui_views_discard_suffix(views, "story_view", "story_popup_view", "story_end_transition_view")
                # 实机 100% 在「离开状态: 2」后紧跟下发「进入状态: <next_id>」（73% 仍为 4/7/8/21/111 等隐藏过渡态），
                # 保持 edu_state_id=2 至下一状态显式接管，避免剧情结束瞬间闪出假 ycjm01 触发高频 SHOW<->HIDDEN 震荡
            elif lv_id == 11:
                if is_special_event_gasha_pool(state.get("gashapon_list")):
                    state["gashapon_list"] = []
                    state["gasha_is_special"] = False
                state["gasha_is_continue"] = False
                state["gasha_select_cnt"] = 0
                state["gasha_pool_stale"] = False
                state["gasha_last_bought_idx"] = 0
                state["gasha_dirty_slots"] = set()
                state["gasha_pending_cnt"] = 0
                state["gasha_refreshed_in_session"] = False
                state["_gasha_bought_in_session"] = False
                state["_gasha_pending_grew"] = False
                state["_tb_effect_buf_active"] = False
                state["_tb_effect_is_finish"] = None
                state["_tb_select_req_buf_active"] = False
                state["_tb_select_req_idx"] = 0
                state["_tb_select_req_choose"] = None
                state["_tb_switch_seen_after_buy"] = False
                _ui_views_discard_suffix(views, "edu_item_select_view")
                if state.get("edu_state_id") == lv_id:
                    state["edu_state_id"] = 0
            elif lv_id == 22:
                state["cur_skill_choices"] = []
                _ui_views_discard_suffix(views, "education_skill_choice_view_v2")
                if state.get("edu_state_id") == lv_id:
                    state["edu_state_id"] = 0
            elif state.get("edu_state_id") == lv_id:
                state["edu_state_id"] = 0

    # 6. 网络请求与数据锁（训练点击锁、选技能提交、选人配装、开局/结束重置）
    if "[EDU_MODEL]UnlockData" in line:
        state["train_anim_lock"] = False
    elif "[EDU_MODEL]UnlockState" in line and (
        state.get("gasha_is_continue") or int(state.get("gasha_select_cnt", 0) or 0) > 0
    ):
        state["train_anim_lock"] = False

    if "request_call:" in line:
        if "education.cs_edu_initactor_record" in line:
            pm = _RE_INITACTOR_CFG.search(line)
            if pm:
                state["pre_edu_char_id"] = int(pm.group(1))
                state["_initactor_req_buf_active"] = False
            elif "}" not in line:
                state["_initactor_req_buf_active"] = True
        elif "education.cs_preview_auto_education" in line:
            pm_p = _RE_INITACTOR_CFG.search(line)
            if pm_p:
                if any(_is_pre_edu_formation_view(x) for x in views):
                    state["pre_edu_char_id"] = int(pm_p.group(1))
                state["_preview_auto_req_buf_active"] = False
            elif "}" not in line:
                state["_preview_auto_req_buf_active"] = True
        elif "education.cs_start_auto_education" in line:
            state["pre_edu_char_id"] = None
            state["_initactor_req_buf_active"] = False
            state["_preview_auto_req_buf_active"] = False
            for fv in list(views):
                if _is_pre_edu_formation_view(fv):
                    views.discard(fv)
        elif "education.cs_match" in line:
            state["store_open"] = False
            _ui_views_discard_suffix(views, "edu_store_view")
        elif "education.cs_start_education" in line or "education.cs_restore_education" in line:
            state["pre_edu_char_id"] = None
            state["train_anim_lock"] = False
            state["in_story_choice"] = False
            state["cur_skill_choices"] = []
            if "education.cs_start_education" in line and not preserve_edu_data:
                state["note_egg_bought"] = False
                state["note_egg_seen"] = False
                state["gashapon_list"] = []
                state["gasha_is_continue"] = False
                state["gasha_select_cnt"] = 0
                state["gasha_is_special"] = False
                state["gasha_pool_stale"] = False
                state["gasha_last_bought_idx"] = 0
                state["gasha_dirty_slots"] = set()
                state["gasha_pending_cnt"] = 0
                state["gasha_refresh_cnt"] = 0
                state["gasha_refresh_price"] = 0
                state["gasha_refreshed_in_session"] = False
                state["waka_refresh_used_weeks"] = set()
                state["_gasha_bought_in_session"] = False
                state["_gasha_pending_grew"] = False
                state["_tb_effect_buf_active"] = False
                state["_tb_effect_is_finish"] = None
                state["_tb_select_req_buf_active"] = False
                state["_tb_select_req_idx"] = 0
                state["_tb_select_req_choose"] = None
                state["_tb_switch_seen_after_buy"] = False
                state["weekday_outing"] = False
                state["minigame_play_cnt"] = 0
                state["store_spent_gold"] = 0
                state["_store_gold_credit"] = 0
            _ui_views_discard_suffix(views, *_OCCLUDING_UI_VIEW_SUFFIXES)
        elif "education.cs_end_education" in line:
            state["pre_edu_char_id"] = None
            state["ycjm_scene"] = ""
            state["is_beach_scene"] = False
            state["in_story_choice"] = False
            state["cur_skill_choices"] = []
            state["weekend_map_open"] = False
            state["travel_sub_scene"] = ""
            views.clear()
        elif "education.cs_train" in line or "education.cs_decide" in line:
            state["train_anim_lock"] = True
            if "education.cs_train" in line and state.get("ycjm_scene") == "ycjm02":
                # 提交训练后过场动画结束必然回到一级主界面（平日 ycjm01 / 周末主界面），提前复位避免下回合解锁先闪左面再跳上面
                state["ycjm_scene"] = "ycjm01"
        elif "education.cs_edu_choice_skill" in line:
            sk_m = _RE_CHOICE_SKILL_ID.search(line)
            if sk_m:
                sid_chosen = int(sk_m.group(1))
                if sid_chosen > 0:
                    learned.add(sid_chosen)
            state["cur_skill_choices"] = []
            _ui_views_discard_suffix(views, "education_skill_choice_view_v2")
            if state.get("edu_state_id") == 22:
                state["edu_state_id"] = 1
        elif "education.cs_select_team_building" in line:
            state["train_anim_lock"] = True
            state["_gasha_bought_in_session"] = True
            state["_gasha_pending_grew"] = False
            state["_tb_effect_buf_active"] = False
            state["_tb_effect_is_finish"] = None
            state["_tb_switch_seen_after_buy"] = False
            state["weekend_map_open"] = False
            state["travel_sub_scene"] = ""
            # 解析本次买走的槽位 index(1..3) 与 is_choose，供连抽单槽位增量 OCR 精准保留另外 2 张未变旧卡
            state["gasha_last_bought_idx"] = 0
            im_same = _RE_TB_SELECT_IDX.search(line)
            cm_same = _RE_TB_SELECT_CHOOSE.search(line)
            state["_tb_select_req_idx"] = int(im_same.group(1)) if im_same else 0
            state["_tb_select_req_choose"] = (cm_same.group(1) == "true") if cm_same else None
            if "}" in line:
                _finalize_tb_select_req()
            else:
                state["_tb_select_req_buf_active"] = True
            # 严禁在此处提前踢除 edu_item_select_view：正常单抽会由 CloseUIView/离开状态11 关闭；
            # 羽濑川/春澄触发「再买一个」连抽时，edu_item_select_view 留在栈内原地刷新第 2~6 颗扭蛋。
        elif "refresh_team_building" in line or "team_building_refresh" in line:
            # 和歌初咲（文班）占卜刷新扭蛋货架：不锁死 HUD，标记全 3 卡待刷新并记录本轮已刷新（供 2★ 刷新后首购必升超增强估值）
            state["gasha_refreshed_in_session"] = True
            state["gasha_last_bought_idx"] = 0
            state["gasha_dirty_slots"] = {1, 2, 3}
            cur_wk_rf = min(7, max(1, (infer_exp_round(state) - 1) // 7 + 1))
            state.setdefault("waka_refresh_used_weeks", set()).add(cur_wk_rf)
        elif "education.cs_start_games" in line:
            state["minigame_play_cnt"] = int(state.get("minigame_play_cnt", 0) or 0) + 1
            state["train_anim_lock"] = True
            state["weekend_map_open"] = False
            state["travel_sub_scene"] = ""
            _ui_views_discard_suffix(views, "mini_game_choose_view")
        elif "education.cs_select_edu_activity" in line:
            # 选餐厅打工或公园出行直接发起结算；选6号扭蛋或3号街机会紧接着弹子面板
            if "building_cfg_id = 6" not in line and "building_cfg_id = 3" not in line:
                state["train_anim_lock"] = True
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
                _ui_views_discard_suffix(views, "edu_travel_selection_info_view")

    if "dispatch:" in line:
        if "education.sc_team_building_effect" in line:
            state["_tb_effect_buf_active"] = True
            state["_tb_effect_is_finish"] = None
            fm_same = _RE_IS_FINISH.search(line)
            if fm_same:
                is_fin_s = fm_same.group(1) == "true"
                state["_tb_effect_buf_active"] = False
                state["_tb_effect_is_finish"] = is_fin_s
                if not is_fin_s and state.get("_gasha_bought_in_session"):
                    _activate_chained_gacha_unlock()
                elif is_fin_s:
                    state["_gasha_pending_grew"] = False
        elif "education.sc_switch_state" in line:
            if state.get("_gasha_bought_in_session"):
                state["_tb_switch_seen_after_buy"] = True

    new_mode = compute_active_hud_view_mode(state)
    return {
        "changed": (new_mode != prev_mode) or skill_popup_ready or (state.get("pre_edu_char_id") != prev_pre_cid),
        "skill_popup_ready": skill_popup_ready,
        "mode": new_mode,
    }


def replay_ui_state_from_text(
    state: dict,
    text: str,
    *,
    preserve_edu_data: bool = False,
) -> None:
    """对给定日志片段逐行回放 UI 场景与叠层状态机。"""
    if not text:
        return
    sk_buf = [""]
    for ln in text.splitlines(True):
        update_ui_state_from_line(state, ln, sk_buf, preserve_edu_data=preserve_edu_data)


_SHORT_VIEW_CACHE: dict[Any, str] = {}


def _short_view_name(v: Any) -> str:
    res = _SHORT_VIEW_CACHE.get(v)
    if res is not None:
        return res
    vs = v.strip() if isinstance(v, str) else str(v).strip()
    dot = vs.rfind(".")
    res = vs[dot + 1:] if dot != -1 else vs
    if len(_SHORT_VIEW_CACHE) < 1024:
        _SHORT_VIEW_CACHE[v] = res
    return res


def compute_active_hud_view_mode(state: dict) -> str:
    """
    纯函数：根据当前 state 裁决 HUD 应该呈现的精确视图模式。
    返回值枚举：
      - "hidden"             : 过场动画/加载/老虎机/比赛/纯对话剧情(无选项)/训练结算锁/大厅闲置（100% 零遮挡）
      - "skill_choice"       : 育成选技能三选一弹窗 (education_skill_choice_view_v2)
      - "story_choice"       : 剧情事件二选一/三选一分支节点 (story_view + in_story_choice)
      - "store"              : 育成商店内部 (edu_store_view)
      - "initactor"          : 开局选人编队笔记与本命器材配装界面
      - "weekend_gashapon"   : 周末 6号扭蛋机三选一界面
      - "weekend_minigame"   : 周末 3号街机小游戏三选一界面
      - "weekend_park"       : 周末 1号公园散步/划船/野餐三选一界面
      - "weekend_restaurant" : 周末 8号餐厅轻度/重度打工二选一界面
      - "ycjm02"             : 平日或周六加训二级面板（右侧 1~6 号训练按钮界面）
      - "weekend_map"        : 周末出行大地图（餐厅/街机/扭蛋/公园四大建筑）
      - "weekend_main"       : 周末一级主界面（右下外出/加训入口 + 右上商店入口）
      - "match_ready"        : 比赛日待开赛主界面（周一目标赛 & 末周决赛 R49，右下开赛 + 右上商店）
      - "ycjm01"             : 平日一级主界面（右下训练入口 + 右侧休息入口 + 右上商店入口）
    """
    if not isinstance(state, dict):
        return "hidden"
    views = state.get("active_ui_views")
    if views:
        cache_get = _SHORT_VIEW_CACHE.get
        short_views = {
            (cache_get(v) if v in _SHORT_VIEW_CACHE else _short_view_name(v))
            for v in views
        }
    else:
        short_views = None

    # 1. 强遮挡过场/动画/加载/老虎机/比赛界面 -> 100% 隐藏
    if short_views:
        if not short_views.isdisjoint(_OCCLUDING_SUFFIX_SET):
            return "hidden"

    # 2. 选技能三选一弹窗（优先级高于栈底的 story_view 与 train_anim_lock）
    if (short_views and "education_skill_choice_view_v2" in short_views) or (
        int(state.get("edu_state_id", 0) or 0) == 22 and bool(state.get("cur_skill_choices"))
    ):
        return "skill_choice"

    # 3. 剧情视图：仅在进入选择节点时显示选项角标，纯剧情对话 100% 隐藏防挡台词
    if short_views and "story_view" in short_views:
        return "story_choice" if state.get("in_story_choice") else "hidden"
    if state.get("in_story_choice"):
        return "story_choice"

    # 4. 商店弹窗打开中
    if short_views and "edu_store_view" in short_views:
        return "store"

    # 5. 开局选人编队界面（严格校验当前确实停留在编队视图栈内，且未被角色详情/自动育成/笔记库/战术板等非编队全屏页覆盖）
    if state.get("pre_edu_char_id") and not state.get("ycjm_scene"):
        if short_views:
            has_formation_view = any(_is_pre_edu_formation_view(v) for v in views)
            blocked_by_non_formation = not short_views.isdisjoint(_PRE_EDU_OVERLAY_BLOCK_VIEW_SET)
            if has_formation_view and not blocked_by_non_formation:
                return "initactor"
        elif state.get("in_init_actor"):
            return "initactor"

    # 6. 点击训练/休息/建筑后至下一回合数据解锁前的过场过渡锁
    if state.get("train_anim_lock"):
        return "hidden"

    # 7. 出行子面板（扭蛋 / 街机 / 公园 / 餐厅；同时兼容周末 round_type=2 与野上平日额外出行 round_type=1）
    if (short_views and not short_views.isdisjoint(_GASHAPON_VIEW_SET)) or (
        int(state.get("edu_state_id", 0) or 0) == 11
        and (state.get("gashapon_list") or state.get("gasha_is_continue"))
    ):
        return "weekend_gashapon"

    if (short_views and not short_views.isdisjoint(_MINIGAME_VIEW_SET)) or (
        int(state.get("edu_state_id", 0) or 0) == 14 and state.get("minigame_list")
    ):
        return "weekend_minigame"

    if short_views:
        if not short_views.isdisjoint(_PARK_VIEW_SET):
            return "weekend_park"
        if "edu_travel_selection_info_view" in short_views:
            sub_sc = state.get("travel_sub_scene", "")
            if sub_sc == "park":
                return "weekend_park"
            if sub_sc == "restaurant":
                return "weekend_restaurant"
            return "weekend_park"

    # 8. 育成一级/二级主场景、比赛日与周末地图
    ycjm = state.get("ycjm_scene", "")
    has_train_v3 = bool(short_views and "education_train_view_v3" in short_views)
    has_wk_map = bool(short_views and "weekend_map" in short_views)
    has_wk_scene = bool(
        (int(state.get("round_type", 1) or 1) == 2 or bool(state.get("weekday_outing")))
        and (state.get("weekend_map_open") or state.get("travel_sub_scene"))
    )
    if ycjm not in ("ycjm01", "ycjm02") and not has_train_v3 and not has_wk_map and not has_wk_scene:
        return "hidden"

    # 比赛日待开赛主界面（edu_state_id == 16 或 R49 决赛且 left_round == 0）：
    # 优先级高于 round_type == 2，彻底杜绝末周带百目鬼周六加训后或周日跨周一开赛时误判为周末出行
    edu_st = int(state.get("edu_state_id", 0) or 0)
    if edu_st == 16 or (
        int(state.get("exp_round", 0) or 0) >= 49 and int(state.get("left_round", 1)) == 0
    ):
        return "match_ready"

    # 纯剧情衔接/结算动画/老虎机/炒股/笔记继承等非待命态（已排除前文的 story_choice / skill_choice / store）-> 保持隐藏防过场闪现
    if edu_st in _HIDDEN_EDU_STATE_IDS:
        return "hidden"

    if int(state.get("round_type", 1) or 1) == 2:
        if ycjm == "ycjm02" and state.get("weekend_train"):
            return "ycjm02"
        sub_sc = state.get("travel_sub_scene", "")
        if sub_sc == "park":
            return "weekend_park"
        if sub_sc == "restaurant":
            return "weekend_restaurant"
        if has_wk_map or state.get("weekend_map_open") or edu_st == 104:
            return "weekend_map"
        return "weekend_main"

    # 平日野上额外出行（round_type == 1）：若已点进外出大地图 / 公园 / 餐厅，切换对应出行视图；在训练界面或一级主界面保持 ycjm02/ycjm01
    if ycjm == "ycjm02":
        return "ycjm02"
    sub_sc_wd = state.get("travel_sub_scene", "")
    if sub_sc_wd == "park":
        return "weekend_park"
    if sub_sc_wd == "restaurant":
        return "weekend_restaurant"
    if has_wk_map or state.get("weekend_map_open") or edu_st == 104:
        return "weekend_map"
    return "ycjm01"


# 公开符号别名（供同仓模块零私有导入引用）
OCCLUDING_UI_VIEW_SUFFIXES = _OCCLUDING_UI_VIEW_SUFFIXES
STALE_MODAL_CLEANUP_SUFFIXES = _STALE_MODAL_CLEANUP_SUFFIXES
ui_views_has = _ui_views_has
ui_views_discard_suffix = _ui_views_discard_suffix
