#!/usr/bin/env python3
"""
edu_state_machine.py — 育成状态机、日志增量解析与 14 视图模式裁决。
单向分层 L3b：仅依赖标准库、edu_log_parser 与 coach_catalogs。
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Optional

import crowd_dict
from coach_catalogs import (
    BLIZZARD_NOTE_EGG_CFG_IDS,
    BLIZZARD_STORE_ITEM_CATALOG,
    CHARACTER_DB,
    STORE_ITEM_CATALOG,
    resolve_blizzard_gashapon_base_and_tier,
)
from edu_log_parser import (
    extract_lua_table_body as _extract_lua_table_body,
    iter_lua_top_tables as _iter_lua_top_tables,
    parse_train_cmd_block,
    parse_train_common_effects,
)

# =============================================================================
# 新赛季「雪原越冬合训 (blizzard)」协议常量（与老剧本 ch5 严格隔离）
# =============================================================================
BLIZZARD_CHAPTER_IDS: frozenset[int] = frozenset((6, 7))  # 7=普通模式(43R), 6=大师模式(49R)
BLIZZARD_TEMP_STATE_IDS: dict[int, str] = {
    9903400: "extreme_cold",  # T <= -31°C (-50%)
    9903414: "severe_cold",   # -30°C <= T <= -21°C (-10%)
    9903421: "cold",          # T >= -20°C (0%)
}
BLIZZARD_WITCH_BURST_STATE_ID: int = 9903300
BLIZZARD_ONSEN_BUFF_STATE_ID: int = 9903412
BLIZZARD_LAMP_CFG_ID: int = 11010
BLIZZARD_LAMP_STORY_EVENT_IDS: frozenset[str] = frozenset(
    ("6101001", "6101002", "6101003", "6101004", "6101005", "6101006")
)
# 建筑 build_id -> 对应材料 key（21=营舍, 22=餐车, 23=球场；build_id=1 为总建筑汇总等级）
BLIZZARD_BUILD_ID_TO_MAT: dict[int, int] = {
    2: 23,  # 大师 ch6 球场
    3: 22,  # 大师 ch6 餐车
    4: 21,  # 大师 ch6 营舍
    5: 23,  # 普通 ch7 球场
    6: 22,  # 普通 ch7 餐车
    7: 21,  # 普通 ch7 营舍
}
BLIZZARD_CH7_MAT_TO_BUILD_ID: dict[int, int] = {23: 5, 22: 6, 21: 7}
BLIZZARD_CH6_MAT_TO_BUILD_ID: dict[int, int] = {23: 2, 22: 3, 21: 4}
# states 内建筑等级常驻状态前缀 -> 材料 key
BLIZZARD_STATE_PREFIX_TO_MAT: dict[int, int] = {
    99102: 23,  # 球场 99102xx
    99103: 22,  # 餐车 99103xx
    99104: 21,  # 营舍 99104xx
}
# 明确不可划入遮挡列表的雪原常驻侧边栏 / 悬停浮窗
BLIZZARD_NON_OCCLUDING_VIEWS: frozenset[str] = frozenset((
    "edu_chapter_blizzard_basecamp_entry_sidebar",
    "hover_tips_edu_state_list_blizzard",
))
# 雪原周末地图实际存在的选项 ID（9号休养 102/103、10号食堂 104/105、11号林中小屋 106、12号商业街共用 17）；
# 服务端在雪原局仍会同步下发老东部幽灵选项 {6, 13, 14, 19, 20} 的 weekend_teammate_activity，客户端不显示且点击雪原建筑 0 队友加成。
BLIZZARD_WEEKEND_SELECTION_IDS: frozenset[int] = frozenset((17, 102, 103, 104, 105, 106))

# =============================================================================
# 预编译正则表（消除高频 update_state_from_token / update_ui_state_from_line 运行时编译与标志位按位或开销）
# =============================================================================
_RE_EDU_MANAGER = re.compile(
    r"edu_manager\s*=\s*\{energy_cnt\s*=\s*(\d+),explosive_cnt\s*=\s*(\d+),max_explosive_cnt\s*=\s*(\d+)\}"
)
_RE_ACTIVE_STATE = re.compile(r"operating_status\s*=\s*(\d+),\s*round_num\s*=\s*(-?\d+),\s*state_id\s*=\s*(\d+)")
_RE_STATE_NO_OP = re.compile(r"round_num\s*=\s*(-?\d+),\s*state_id\s*=\s*(\d+)")
_RE_TOP_CHAPTER_CFG_ID = re.compile(r"^  chapter_cfg_id\s*=\s*(\d+)\b", re.M)
_RE_TOP_SEASON_ID = re.compile(r"^  season_id\s*=\s*(\d+)\b", re.M)
_RE_INLINE_CHAPTER_CFG_ID = re.compile(r"\bchapter_cfg_id\s*=\s*(\d+)\b")
_RE_INLINE_SEASON_ID = re.compile(r"\bseason_id\s*=\s*(\d+)\b")
_RE_TEMPERATURE = re.compile(r"\btemperature\s*=\s*(-?\d+)")
_RE_CHANGE_TEMPERATURE = re.compile(r"\bchange_temperature\s*=\s*(-?\d+)")
_RE_BUILD_ID = re.compile(r"\bbuild_id\s*=\s*(\d+)")
_RE_BUILD_LEVEL = re.compile(r"\bbuild_level\s*=\s*(\d+)")
_RE_BUILDING_ID = re.compile(r"\bbuilding_id\s*=\s*(\d+)\b")
_RE_BUILDING_CFG_ID = re.compile(r"\bbuilding_cfg_id\s*=\s*(\d+)\b")
_RE_IS_BURST = re.compile(r"\bis_burst\s*=\s*(true|false)\b")
_RE_AUTO_SELECT = re.compile(r"\bauto_select\s*=\s*(true|false)\b")
_RE_BLIZZ_GREAT_RATE = re.compile(r"\bgreat_rate\s*=\s*(\d+)")
_RE_BLIZZ_SUC_RATE = re.compile(r"\bsuc_rate\s*=\s*(\d+)")
_RE_NORMAL_STORE_BUY_CNT = re.compile(r"\bnormal_store_buy_cnt\s*=\s*(\d+)")
_RE_STORE_CUR_BUY_CNT = re.compile(r"\bcur_buy_cnt\s*=\s*(\d+)")
_RE_STORE_ITEM_FROZEN = re.compile(r"\bfrozen\s*=\s*(true|false)\b")
_RE_STORE_ITEM_RESTOCK_PCT = re.compile(r"\brestock_item_effect_percent\s*=\s*(\d+)")
_RE_STORE_ITEM_ORIG_PRICE_TBL = re.compile(
    r"\b(?:origin_price|orig_price|original_price|base_price)\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}"
)
_RE_STORE_ITEM_ORIG_PRICE_INT = re.compile(
    r"\b(?:origin_price|orig_price|original_price|base_price)\s*=\s*(\d+)\b"
)
_RE_SEL_ID = re.compile(r"\bselection_id\s*=\s*(\d+)")
_RE_SEL_CFG_ID = re.compile(r"\bselection_cfg_id\s*=\s*(\d+)")
_RE_SPECIAL_ACT_ID = re.compile(r"\bspecial_activity_id\s*=\s*(\d+)")
_RE_SEL_STATUS = re.compile(r"\bselection_status\s*=\s*(\d+)")
_RE_SEL_CONSUME_PS = re.compile(r"\bselection_consume_ps\s*=\s*(-?\d+)")
_RE_WORK_CNT = re.compile(r"\bwork_cnt\s*=\s*(\d+)")
_RE_LAMP_EFFECT = re.compile(
    r"effect_cfg_id\s*=\s*(11010\d{3})\b[^{}]*source_data\s*=\s*\{source_id\s*=\s*(\d+),\s*source_type\s*=\s*1\}",
    re.S,
)
_RE_SCENE_NAME = re.compile(r'scene_name\s*=\s*"([^"]+)"')
_RE_SCENE_ASSET = re.compile(r'asset_path\s*=\s*"[^"]*/([^"/]+?)(?:\.unity)?"')
_RE_ENHANCE_TOTAL_LV = re.compile(r"\btotal_lv\s*=\s*(\d+)")
_RE_ENHANCE_CHOICE_CFG = re.compile(r"\bchoice_cfg_id\s*=\s*(\d+)")
_RE_ENHANCE_CHOICE_LV = re.compile(r"\bchoice_lv\s*=\s*(\d+)")
_RE_KV_SIGNED = re.compile(r"key\s*=\s*(\d+),\s*value\s*=\s*(-?\d+)")
_RE_GAME_CFG_ID = re.compile(r"\bgame_cfg_id\s*=\s*(\d+)")
_RE_UINT_TOKEN = re.compile(r"\b(\d+)\b")
_RE_EMPTY_TASK_LIST = re.compile(r"task_list\s*=\s*\{\s*\}")
_RE_GOLD_TASK = re.compile(
    r"left_round\s*=\s*(\d+),\s*task_cfg_id\s*=\s*(\d+),\s*task_progress\s*=\s*(\d+),\s*task_status\s*=\s*(\d+)"
)
_RE_TASK_CFG_ID = re.compile(r"\btask_cfg_id\s*=\s*(\d+)")
_RE_TASK_PROGRESS = re.compile(r"\btask_progress\s*=\s*(-?\d+)")
_RE_TASK_STATUS = re.compile(r"\btask_status\s*=\s*(\d+)")
_RE_TASK_LEFT_ROUND = re.compile(r"\bleft_round\s*=\s*(\d+)")
_RE_EVENT_BRANCH_IDX = re.compile(r"\bbranch_idx\s*=\s*(\d+)")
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
_RE_EDU_TEAM_INFO_START = re.compile(r"\bedu_team_info\s*=\s*\{")
_RE_TEAM_MATE_ENTRY_SPLIT = re.compile(r"(?=\[\d+\]\s*=\s*\{(?:\s*\n\s*(?:available_skills|cfg_id)|\s*cfg_id))")
_RE_BLIZZARD_ENHANCE_S4 = re.compile(
    r"effect_cfg_id\s*=\s*(995[789]\d{3})\b[^{}]*source_data\s*=\s*\{[^{}]*\bsource_type\s*=\s*4\b",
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
# 商店流核心全员（含陪练）1★/2★ 心结效果块白名单：实机日志已核验 1038001/1038002(降旗)、1019001/1019002(名雪)、
# 1047001/1047002(日向) 严格按 <cid>001/<cid>002 下发，0★ 角色(1011/1041/1045)不含对应 ID 零误判，
# 且训练流下 calc_store_lineup_mult 恒返回 1.0 严保 0.000 零漂移。
_STORE_EFFECT_STAR_CIDS = frozenset({1006, 1010, 1011, 1019, 1023, 1026, 1038, 1040, 1041, 1045, 1047})
# 商店流角色中需从 effect_list (source_type=3) 同步核心天赋等级的白名单（1047 日向巡：104701..104707 -> Lv1..7）
_STORE_CORE_EFFECT_TO_LV: dict[int, tuple[int, int]] = {
    **{104700 + lv: (1047, lv) for lv in range(1, 8)},  # 日向 巡 1047: 104701..104707 (购物返钱)
}
_EFFECT_SRC3_WATCH_CIDS = _GACHA_EFFECT_STAR_CIDS | _STORE_EFFECT_STAR_CIDS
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
_RE_UNLOCK_EDU_CURRENCY = re.compile(r"\[EDU_MODEL\]解锁育成货币\s+(\d+)\s+(\d+)")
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
_RE_BLDG_SEL_LIST = re.compile(r"\bbuilding_selection_list\s*=\s*\{(.*?)\}\s*,\s*edu_activity_data", re.S)
_RE_HAS_BLDG_SEL_LIST = re.compile(r"\bbuilding_selection_list\s*=")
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
_RE_TEAM_BLDG_LIST = re.compile(r"\bteam_building_list\s*=\s*\{(.*?)\}\s*,\s*team_building_refresh_cnt", re.S)
_RE_HAS_TEAM_BLDG_LIST = re.compile(r"\bteam_building_list\s*=")


def has_team_building_list_field(tok: str) -> bool:
    """精确判断日志块是否包含真实 `team_building_list =` 字段（避免被 `pending_team_building_list` / `select_team_building_list` 误命中）。"""
    return bool(tok and _RE_HAS_TEAM_BLDG_LIST.search(tok))
_RE_TEAM_BLDG_CFG_ID = re.compile(r"\bteam_building_cfg_id\s*=\s*(\d+)")
_RE_PRICE_VAL = re.compile(r"price\s*=\s*\{\s*(?:\[\d+\]\s*=\s*)?\{key\s*=\s*1,\s*value\s*=\s*(\d+)\}")
_RE_GASHA_IS_CONTINUE = re.compile(r"\bis_continue\s*=\s*(true|false)")
_RE_GASHA_SELECT_CNT = re.compile(r"\bselect_cnt\s*=\s*(\d+)")
_RE_GASHA_IS_SPECIAL = re.compile(r"\bis_special_team_building\s*=\s*(true|false)")
_RE_GASHA_REFRESH_CNT = re.compile(r"\bteam_building_refresh_cnt\s*=\s*(\d+)")
_RE_GASHA_GROUP_REFRESH_CNT = re.compile(r"\bgroup_refresh_count\s*=\s*(\d+)")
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
_RE_EFFECT_TYPE = re.compile(r"\beffect_type\s*=\s*(-?\d+)\b")
_RE_EFFECT_PARAMS_INT = re.compile(r"\bparams\s*=\s*(-?\d+)\b")
_RE_EFFECT_SOURCE_TYPE = re.compile(r"\bsource_type\s*=\s*(-?\d+)\b")
_RE_EFFECT_SHOW_NAME = re.compile(r'\bshow_name\s*=\s*"([^"]*)"')
_RE_UINT_TOKEN = re.compile(r"\b(\d+)\b")
_RE_STORE_BUY_ITEM_ID = re.compile(r"\bstore_item_id\s*=\s*(\d+)")
_RE_STORE_BUY_NUM = re.compile(r"\bbuy_num\s*=\s*(\d+)")
_RE_SHOW_STORE_TRUE = re.compile(r"\bshow_store\s*=\s*true\b")
_RE_KEEP_STORE_OPEN_TRUE = re.compile(r"\bkeep_store_open\s*=\s*true\b")
# 原地连买（keep_store_open=true）切回状态 1/16/104 后，紧跟 UnlockData 与完整 edu_store_info 落地的短等待兜底超时（秒）
_STORE_KEEP_OPEN_SYNC_TIMEOUT_SEC = 0.65
_RE_RPC_RESULT = re.compile(r"\bresult\s*=\s*(true|false)")
_RE_RPC_CODE = re.compile(r"\bcode\s*=\s*(-?\d+)")
_UI_LINE_TRIGGER_SEARCH = re.compile(
    r"\[(?:SceneMgr|UIManager|CameraStack\]ResetBaseCamera:|SCENARIO\]进入选择节点|EDU_MODEL\](?:_SwitchState|_LoadStory|LockData|UnlockData|UnlockState|解锁育成货币|\s*更新后的通用效果数据))"
    r"|request_call:|dispatch:\s+(?:education\.(?:sc_team_building_effect|sc_switch_state|sc_upgrade_building|sc_refresh_witch_burst|cs_buy_edu_item|sc_event_effect)"
    r"|edu_enhance\.cs_edu_season_enhance_lv_up)"
    r"|PostAMBEvent:|PostBGMEvent:|UI节点没有对应的Transform配置:\s*公园|UnityEngineUIToggleWrap:_s_set_isOn|event_source_data"
).search

_PRE_EDU_LOADOUT_VIEW_SET = frozenset((
    "formation_train_note_select_view",
    "formation_support_select_view_v2",
    "formation_support_select_view",
    "education_formation_confirm_view_v2",
    "education_formation_confirm_view",
    "initactor",
))
_PRE_EDU_FORMATION_VIEW_SET = frozenset((
    "ui_education_formation_main_player_panel_v2",
    "ui_education_formation_main_player_panel",
    "ui_education_formation_teammate_panel_v2",
    "ui_education_formation_teammate_panel",
)) | _PRE_EDU_LOADOUT_VIEW_SET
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
_PRE_EDU_TEAMMATE_PANEL_VIEWS = frozenset((
    "ui_education_formation_teammate_panel_v2",
    "ui_education_formation_teammate_panel",
))
_PRE_EDU_TEAMMATE_COVERING_VIEW_SET = frozenset((
    "formation_train_note_select_view",
    "formation_support_select_view_v2",
    "formation_support_select_view",
    "education_formation_confirm_view_v2",
    "education_formation_confirm_view",
    "edu_formation_train_start_blizzard_view",
    "formation_after_confirm_blizzard_view",
    "message_box_view",
    "story_view",
)) | _PRE_EDU_OVERLAY_BLOCK_VIEW_SET


def _is_pre_edu_formation_view(vname: Any) -> bool:
    if not vname:
        return False
    vs = vname.strip() if isinstance(vname, str) else str(vname).strip()
    if not vs:
        return False
    short_v = _short_view_name(vs)
    return short_v in _PRE_EDU_FORMATION_VIEW_SET

_GOLD_TASK_TARGETS = {113: 200, 114: 350, 115: 500, 116: 650}
_BUILTIN_WISH_TASKS: dict[int, dict[str, Any]] = {
    113: {
        "char_id": 1002,
        "name": "零用钱200金",
        "kind": "gold_hold",
        "target": 200,
        "stat_id": 0,
        "reward_ev": 180,
        "reward_mode": "ryuguji_free_shop",
        "deadline_round": 31,
        "short": "攒200金",
    },
    114: {
        "char_id": 1002,
        "name": "零用钱350金",
        "kind": "gold_hold",
        "target": 350,
        "stat_id": 0,
        "reward_ev": 240,
        "reward_mode": "ryuguji_free_shop",
        "deadline_round": 31,
        "short": "攒350金",
    },
    115: {
        "char_id": 1002,
        "name": "零用钱500金",
        "kind": "gold_hold",
        "target": 500,
        "stat_id": 0,
        "reward_ev": 320,
        "reward_mode": "ryuguji_free_shop",
        "deadline_round": 31,
        "short": "攒500金",
    },
    116: {
        "char_id": 1002,
        "name": "零用钱650金",
        "kind": "gold_hold",
        "target": 650,
        "stat_id": 0,
        "reward_ev": 420,
        "reward_mode": "ryuguji_free_shop_refresh",
        "deadline_round": 31,
        "short": "攒650金买单",
    },
}
# 编入 910xxxx 号段但属于 R10/R30 通用固定节日日程的事件（非 210 级角色心愿解锁链）
_NON_WISH_910_EVENT_IDS: frozenset[int] = frozenset((9104720, 9104722))


def is_char_wish_event_id(ev_id: Any) -> bool:
    """判定事件 ID 是否属于角色心愿剧情链（91xxxx / 910xxxx，排除通用圣诞/新年固定日程号段）。"""
    s = str(ev_id or "").strip()
    if not s.isdigit():
        return False
    num = int(s)
    if num in _NON_WISH_910_EVENT_IDS:
        return False
    return (910000 <= num <= 919999) or (9100000 <= num <= 9199999)


def lookup_wish_task_spec(task_cfg_id: Any) -> Optional[dict[str, Any]]:
    """
    只读查询通用心愿任务规格（优先级：verified_overrides.wish_tasks → 内置静态表 → overlay.wish_tasks）。
    未知 task_cfg_id 返回 None（优雅降级，严禁瞎猜或锁金币）。
    """
    try:
        tid = int(task_cfg_id)
    except (TypeError, ValueError):
        return None
    if tid <= 0:
        return None
    try:
        vo = crowd_dict.lookup_verified_override("wish_tasks", tid)
        if isinstance(vo, dict):
            return dict(vo)
    except Exception:
        pass
    builtin = _BUILTIN_WISH_TASKS.get(tid)
    if isinstance(builtin, dict):
        return dict(builtin)
    try:
        ov = crowd_dict.lookup_overlay_wish_task(tid)
        if isinstance(ov, dict):
            return dict(ov)
    except Exception:
        pass
    return None


_HIDDEN_EDU_STATE_IDS = frozenset((
    2, 3, 4, 5, 7, 8, 9, 10, 15, 18, 20, 21, 24, 29,
    101, 110, 111, 113, 114, 117, 201, 301, 302, 303,
))


def is_blizzard_chapter(state: Optional[dict]) -> bool:
    """判定当前是否处于新赛季「雪原越冬合训」(chapter_cfg_id in (6, 7))。老剧本 ch5 与未设置均返回 False。"""
    if not isinstance(state, dict):
        return False
    return int(state.get("chapter_cfg_id", 5) or 5) in BLIZZARD_CHAPTER_IDS


def get_temperature_tier(state: Optional[dict]) -> str:
    """
    返回当前雪原温度档位枚举："extreme_cold" (<= -31°C / 9903400)、
    "severe_cold" (-30..-21°C / 9903414)、"cold" (>= -20°C / 9903421) 或 ""（非雪原/未知）。
    """
    if not isinstance(state, dict):
        return ""
    act = state.get("active_states") or set()
    for sid, tier in BLIZZARD_TEMP_STATE_IDS.items():
        if sid in act:
            return tier
    temp = state.get("temperature")
    if temp is None:
        return ""
    t_val = int(temp)
    if t_val <= -31:
        return "extreme_cold"
    if t_val <= -21:
        return "severe_cold"
    return "cold"


def _sync_building_level(
    state: dict,
    *,
    build_id: Optional[int] = None,
    mat_key: Optional[int] = None,
    level: int = 0,
    allow_zero: bool = False,
) -> None:
    """双路同步建筑等级（building_level_tbl / sc_upgrade_building / states 99102xx~99104xx）。"""
    b_lvs = state.setdefault("building_levels", {})
    m_lvs = state.setdefault("building_levels_by_mat", {21: 0, 22: 0, 23: 0})
    lv = max(0, int(level))
    if build_id is not None:
        bid = int(build_id)
        if allow_zero:
            b_lvs[bid] = lv
        else:
            b_lvs[bid] = max(int(b_lvs.get(bid, 0) or 0), lv)
        if bid == 1:
            state["building_total_level"] = b_lvs[bid]
        elif bid in BLIZZARD_BUILD_ID_TO_MAT:
            mk = BLIZZARD_BUILD_ID_TO_MAT[bid]
            if allow_zero:
                m_lvs[mk] = lv
            else:
                m_lvs[mk] = max(int(m_lvs.get(mk, 0) or 0), lv)
            if 1 not in b_lvs:
                state["building_total_level"] = sum(int(m_lvs.get(k, 0) or 0) for k in (21, 22, 23)) // 3
    elif mat_key is not None:
        mk = int(mat_key)
        if mk in (21, 22, 23):
            if allow_zero:
                m_lvs[mk] = lv
            else:
                m_lvs[mk] = max(int(m_lvs.get(mk, 0) or 0), lv)
            ch_id = int(state.get("chapter_cfg_id", 5) or 5)
            mapped_bid = None
            if ch_id == 7:
                mapped_bid = BLIZZARD_CH7_MAT_TO_BUILD_ID.get(mk)
            elif ch_id == 6:
                mapped_bid = BLIZZARD_CH6_MAT_TO_BUILD_ID.get(mk)
            if mapped_bid is not None:
                if allow_zero:
                    b_lvs[mapped_bid] = lv
                else:
                    b_lvs[mapped_bid] = max(int(b_lvs.get(mapped_bid, 0) or 0), lv)
            if 1 not in b_lvs:
                state["building_total_level"] = sum(int(m_lvs.get(k, 0) or 0) for k in (21, 22, 23)) // 3


def _reset_blizzard_run_fields(state: dict, *, reset_chapter: bool = False) -> None:
    """新开局或跨局切换时清空雪原单局临时态，防 ch7/ch6 跨局残留（保留会话级强化树总等级）。"""
    if reset_chapter:
        state["chapter_cfg_id"] = 5
        state["season_id"] = 1
    state["temperature"] = None
    state["temperature_change"] = 0
    state["temperature_tier"] = ""
    state["building_levels"] = {}
    state["building_max_levels"] = {}
    state["building_levels_by_mat"] = {21: 0, 22: 0, 23: 0}
    state["building_total_level"] = 0
    state["building_materials"] = {21: 0, 22: 0, 23: 0}
    state["building_consume_tbl"] = {}
    state["weekdays_activity_material_list"] = []
    state["weekdays_activity_material_index"] = 0
    state["witch_burst"] = False
    state["witch_burst_rounds"] = []
    state["witch_burst_left_rounds"] = 0
    state["blizzard_data"] = {"auto_select": False, "option_list": []}
    state["normal_store_buy_cnt"] = 0
    state["_saw_normal_store_buy_cnt"] = False
    state["store_cur_buy_cnt"] = 0
    state["store_ppa"] = {}
    state["store_extra_effect_pct"] = 0
    state["gasha_ppa"] = {}
    state["minigame_ppa"] = {}
    state["item_restock_tbl"] = {}
    state["arashiyama_max_obs_restock_pct"] = 0
    state["last_store_buy_item_id"] = 0
    state["store_added_items"] = []
    state["work_base_salaries"] = {}
    state["train_common_effects"] = []
    state["has_lamp"] = False
    state["lamp_card_id"] = None
    state["lamp_awake_level"] = 0
    state["lamp_break_level"] = 0
    state["lamp_trammel"] = 0
    state["lamp_fired_events"] = set()
    state["is_onsen_scene"] = False
    state["_scene_set_buf_active"] = False
    state["_scene_set_asset_fallback"] = ""
    state["_upgrade_bldg_buf_active"] = False
    state["_upgrade_bldg_id"] = 0
    state["_upgrade_bldg_lv"] = -1
    state["_witch_burst_buf_active"] = False
    state["_blz_wk_map_bgm_pending"] = False
    state["_ce_buf_active"] = False
    state["_ce_brace_depth"] = 0
    state["_ce_sum_66"] = 0
    state["_ce_entry_type"] = None
    state["_ce_entry_param"] = None
    state["_crowd_pending_store_buy"] = None
    state["_crowd_pending_gasha_buy"] = None
    state["_crowd_pending_event_branch"] = None
    state["_crowd_event_branch_req_buf_active"] = False
    state["_crowd_event_branch_req_idx"] = 0
    state["active_wish_tasks"] = []
    state["active_gold_task"] = None
    state["seen_char_wish_events"] = set()
    state["_wish_task_snapshots"] = {}
    state["_crowd_seen_unknown_entities"] = set()
    state["_crowd_last_store_shelf_sig"] = None
    state["_crowd_seen_props"] = False
    state["_crowd_seen_ps"] = False
    state["_crowd_store_buy_req_buf_active"] = False
    state["_crowd_store_buy_req_id"] = 0
    state["_crowd_store_buy_req_num"] = 0
    state["_crowd_store_buy_disp_buf_active"] = False
    state["_crowd_store_char_eff66_pct"] = 0
    state["_ce_sum_char_66"] = 0
    state["_ce_entry_is_char"] = False
    state["_ce_entry_non_store"] = False


# =============================================================================
# 玩家共享匿名词典只读旁路（零 I/O 热路径、全异常隔离、严禁改变主状态机语义）
# =============================================================================
_CROWD_STORE_DISCOUNT_STATE_IDS: frozenset[int] = frozenset((231, 232, 233, 234, 277, 278, 279, 280, 377))
_CROWD_STORE_EFFECT_STATE_IDS: frozenset[int] = frozenset((299,))
_CROWD_GASHA_DISCOUNT_STATE_IDS: frozenset[int] = frozenset((281, 282, 327, 332, 361, 377, 455))
_CROWD_GASHA_EFFECT_STATE_IDS: frozenset[int] = frozenset((1003,))
_CROWD_GIFT_BOX_ITEM_IDS: frozenset[int] = frozenset((31222, 31223, 31224, 31226, 31227, 31228, 31229, 31231))
# 已实证的雪原常态系统/建筑联动/强化树/温度常驻状态（绝不包含限时增益如 9306700 或未验证态如 99007/9903411）
_CROWD_KNOWN_BLIZZARD_SYSTEM_STATE_IDS: frozenset[int] = frozenset((
    99011, 99012, 99013, 99014, 99015, 99016,  # 建筑 Lv.6 / Lv.9 自带跨建筑联动常驻态
    99020, 99021, 99022,                        # 100 级强化树·建筑 Lv.6 额外联动常驻态
    99033, 99034, 99036,                        # 建筑 Lv.6 伴生强化树常驻态（区别于 9903300 雪灯祭）
    9903422,                                    # 温度 >= 0°C 暖和档常驻态
    9306800, 9306802,                           # 开局 999 回合局内强化树常驻态
    9307101, 9307102,                           # 3★ 薪火之灯球场 Lv.6/Lv.9 常驻态
))
_CROWD_KNOWN_ENTITY_CACHE: Optional[dict[str, frozenset[int]]] = None


def _crowd_get_known_entities() -> dict[str, frozenset[int]]:
    """惰性加载本地已知剧情/状态/器材 ID 集合（仅首次读取静态 JSON，热路径 O(1) 内存命中）。"""
    global _CROWD_KNOWN_ENTITY_CACHE
    if _CROWD_KNOWN_ENTITY_CACHE is not None:
        return _CROWD_KNOWN_ENTITY_CACHE
    root_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    known_events: set[int] = {70, 71, 6101001, 6101002, 6101003, 6101004, 6101005, 6101006}
    known_states: set[int] = (
        set(BLIZZARD_TEMP_STATE_IDS.keys())
        | {BLIZZARD_WITCH_BURST_STATE_ID, BLIZZARD_ONSEN_BUFF_STATE_ID}
        | set(_HIDDEN_EDU_STATE_IDS)
        | set(_CROWD_KNOWN_BLIZZARD_SYSTEM_STATE_IDS)
    )
    known_equips: set[int] = {11004, 11005, 11010}
    try:
        ev_path = os.path.join(root_dir, "data", "event_choices.json")
        if os.path.isfile(ev_path):
            with open(ev_path, "r", encoding="utf-8") as f:
                ev_db = json.load(f)
            if isinstance(ev_db, dict):
                for k in ev_db:
                    if str(k).isdigit():
                        known_events.add(int(k))
    except Exception:
        pass
    try:
        st_path = os.path.join(root_dir, "data", "hoopgirls", "states.json")
        if os.path.isfile(st_path):
            with open(st_path, "r", encoding="utf-8") as f:
                st_db = json.load(f)
            rows = st_db.get("states") if isinstance(st_db, dict) else (st_db if isinstance(st_db, list) else [])
            for row in rows or ():
                if isinstance(row, dict) and isinstance(row.get("state_id"), int):
                    known_states.add(int(row["state_id"]))
    except Exception:
        pass
    for rel_p in (
        os.path.join("data", "equipment_guide_db.json"),
        os.path.join("data", "hoopgirls", "equipments.json"),
    ):
        try:
            ep = os.path.join(root_dir, rel_p)
            if not os.path.isfile(ep):
                continue
            with open(ep, "r", encoding="utf-8") as f:
                eq_db = json.load(f)
            if isinstance(eq_db, dict) and isinstance(eq_db.get("equipments"), dict):
                for k in eq_db["equipments"]:
                    if str(k).isdigit():
                        known_equips.add(int(k))
            elif isinstance(eq_db, list):
                for row in eq_db:
                    if isinstance(row, dict) and isinstance(row.get("id"), int):
                        known_equips.add(int(row["id"]))
        except Exception:
            pass
    _CROWD_KNOWN_ENTITY_CACHE = {
        "event": frozenset(known_events),
        "state": frozenset(known_states),
        "equip": frozenset(known_equips),
    }
    return _CROWD_KNOWN_ENTITY_CACHE


def _crowd_chapter_family(state: dict) -> str:
    if is_blizzard_chapter(state):
        return "blizzard"
    ch = int(state.get("chapter_cfg_id", 5) or 5)
    return "ch5" if ch == 5 else "other"


def _crowd_lineup_ids(state: dict) -> set[int]:
    ids: set[int] = set()
    mc = state.get("main_char_id")
    if isinstance(mc, int) and not isinstance(mc, bool) and mc > 0:
        ids.add(mc)
    for x in (state.get("teammate_char_ids") or ()):
        if isinstance(x, int) and not isinstance(x, bool) and x > 0:
            ids.add(x)
    return ids


def _crowd_round_num(state: dict) -> int:
    er = int(state.get("exp_round", 0) or 0)
    if er > 0:
        return er
    return int(state.get("round", 0) or 0)


def _crowd_emit_unknown_entity(
    state: dict,
    kind: str,
    eid: int,
    *,
    source_type: Optional[int] = None,
) -> None:
    try:
        if not isinstance(eid, int) or isinstance(eid, bool) or eid <= 0:
            return
        if not state.get("_crowd_chapter_confirmed", True):
            return
        if kind == "event":
            if 100000 <= eid < 200000:
                return
            st_v = source_type if source_type is not None else state.get("cur_story_source_type")
            if isinstance(st_v, int) and st_v == 13:
                return
        elif kind == "state":
            # 雪原建筑等级常驻状态 99102xx / 99103xx / 99104xx
            if 9910200 <= eid <= 9910499:
                return
            # 未读到权威 chapter_cfg_id 时，拦截明显雪原特征状态防误标 ch5
            if not state.get("_crowd_saw_top_chapter", False) and not is_blizzard_chapter(state):
                if eid == 31003900 or (99000 <= eid <= 99999) or (9300000 <= eid <= 9999999):
                    return
        known = _crowd_get_known_entities().get(kind)
        if known is not None and eid in known:
            return
        seen = state.setdefault("_crowd_seen_unknown_entities", set())
        key = (kind, eid)
        if key in seen:
            return
        seen.add(key)
        ev: dict[str, Any] = {
            "type": "unknown_entity",
            "entity_kind": kind,
            "entity_id": eid,
            "chapter_cfg_id": int(state.get("chapter_cfg_id", 5) or 5),
            "chapter_family": _crowd_chapter_family(state),
            "round": _crowd_round_num(state),
        }
        if kind == "event" and isinstance(source_type, int) and source_type > 0:
            ev["source_type"] = source_type
        crowd_dict.append_crowd_event(state, ev)
    except Exception:
        pass


def _crowd_emit_store_shelf(state: dict, items_list: list[dict], *, is_add_list: bool = False) -> None:
    try:
        if not items_list:
            return
        if not state.get("_crowd_chapter_confirmed", True):
            return
        fam = _crowd_chapter_family(state)
        # 未读到顶层 chapter_cfg_id 前，若出现雪原 31xxx 商品，严禁错标为 ch5
        if fam == "ch5" and not state.get("_crowd_saw_top_chapter", False):
            if any(isinstance(x, dict) and 30000 <= int(x.get("id", 0) or 0) <= 39999 for x in items_list):
                return
        lineup = _crowd_lineup_ids(state)
        act_states = state.get("active_states") or set()
        restock_tbl = state.get("item_restock_tbl") or {}
        global_disc = bool(lineup & crowd_dict.STORE_DISCOUNT_CHAR_IDS) or bool(
            act_states & _CROWD_STORE_DISCOUNT_STATE_IDS
        )
        rnum = _crowd_round_num(state)
        sig = (
            fam,
            rnum,
            is_add_list,
            tuple(
                (
                    int(x.get("id", 0) or 0),
                    int(x.get("price", 0) or 0),
                    int(x.get("restock_effect_pct", 0) or 0),
                )
                for x in items_list
                if isinstance(x, dict)
            ),
        )
        if not is_add_list and state.get("_crowd_last_store_shelf_sig") == sig:
            return
        if not is_add_list:
            state["_crowd_last_store_shelf_sig"] = sig

        shelf_items: list[dict[str, Any]] = []
        any_disc = global_disc
        for x in items_list:
            if not isinstance(x, dict):
                continue
            iid = int(x.get("id", 0) or 0)
            if iid <= 0:
                continue
            price = int(x.get("price", 0) or 0)
            orig_p = x.get("orig_price")
            restock_pct = int(x.get("restock_effect_pct", 0) or 0)
            curr_tbl = x.get("currency_tbl") or {}
            is_restock = (restock_pct > 0) or (iid in restock_tbl and int(restock_tbl.get(iid, 0) or 0) > 0)
            item_disc = (
                global_disc
                or is_restock
                or price <= 0
                or bool(curr_tbl)
                or (isinstance(orig_p, int) and orig_p > 0 and orig_p != price)
                or (iid in _CROWD_GIFT_BOX_ITEM_IDS)
            )
            if item_disc:
                any_disc = True
            shelf_items.append({
                "item_id": iid,
                "price": price,
                "price_clean": not item_disc,
                "has_discount": item_disc,
                "is_restock_slot": is_restock,
            })
        if not shelf_items:
            return
        crowd_dict.append_crowd_event(state, {
            "type": "store_shelf",
            "chapter_cfg_id": int(state.get("chapter_cfg_id", 5) or 5),
            "chapter_family": fam,
            "round": rnum,
            "price_clean": not any_disc,
            "has_discount": global_disc,
            "items": shelf_items,
        })
    except Exception:
        pass


def _crowd_emit_gasha_pool(state: dict, g_list: list[dict]) -> None:
    try:
        if not g_list:
            return
        if not state.get("_crowd_chapter_confirmed", True):
            return
        fam = _crowd_chapter_family(state)
        if fam == "ch5" and not state.get("_crowd_saw_top_chapter", False):
            if any(isinstance(g, dict) and 30000 <= int(g.get("cfg_id", 0) or 0) <= 39999 for g in g_list):
                return
        lineup = _crowd_lineup_ids(state)
        act_states = state.get("active_states") or set()
        sels = state.get("weekend_selections") or {}
        act_disc = isinstance(sels.get(17), dict) and sels[17].get("status") == 2
        global_disc = (
            act_disc
            or bool(lineup & crowd_dict.GASHA_DISCOUNT_CHAR_IDS)
            or bool(act_states & _CROWD_GASHA_DISCOUNT_STATE_IDS)
        )
        slots: list[dict[str, Any]] = []
        for g in g_list:
            if not isinstance(g, dict):
                continue
            cid = int(g.get("cfg_id", 0) or 0)
            if cid <= 0:
                continue
            price = int(g.get("price", 0) or 0)
            mates = int(g.get("mates", 0) or 0)
            trans_ids = [int(t) for t in (g.get("trans_id_list") or ()) if isinstance(t, int) and t > 0]
            slot_disc = global_disc or (price <= 0)
            slots.append({
                "cfg_id": cid,
                "price": price,
                "mates": mates,
                "trans_id_list": trans_ids,
                "price_clean": not slot_disc,
                "has_discount": slot_disc,
            })
        if not slots:
            return
        crowd_dict.append_crowd_event(state, {
            "type": "gasha_pool",
            "chapter_cfg_id": int(state.get("chapter_cfg_id", 5) or 5),
            "chapter_family": fam,
            "round": _crowd_round_num(state),
            "gasha_pool_stale": bool(state.get("gasha_pool_stale", False)),
            "items": slots,
            "slots": slots,
        })
    except Exception:
        pass


def _crowd_mark_pending_dirty(state: dict, reason: str, *, flag: Optional[str] = None) -> None:
    try:
        for pkey in ("_crowd_pending_store_buy", "_crowd_pending_gasha_buy"):
            pend = state.get(pkey)
            if isinstance(pend, dict):
                dr = pend.setdefault("dirty_reasons", [])
                if reason and reason not in dr:
                    dr.append(reason)
                if flag:
                    pend[flag] = True
    except Exception:
        pass


def _crowd_start_store_buy(state: dict, item_id: int, buy_num: int = 1) -> None:
    try:
        if not isinstance(item_id, int) or item_id <= 0:
            return
        state["last_store_buy_item_id"] = int(item_id)
        old_pend = state.get("_crowd_pending_store_buy")
        overlap = False
        if isinstance(old_pend, dict):
            if old_pend.get("unlocked"):
                _crowd_finalize_store_buy(state)
            else:
                old_pend["lock_folded_multi"] = True
                old_pend.setdefault("dirty_reasons", []).append("overlapping_store_buy")
                _crowd_finalize_store_buy(state)
                overlap = True

        buy_n = int(buy_num) if isinstance(buy_num, int) and buy_num > 0 else 1
        dirty_reasons: list[str] = []
        if overlap:
            dirty_reasons.append("overlapping_store_buy")
        if buy_n != 1:
            dirty_reasons.append(f"buy_num_{buy_n}")
        if item_id in _CROWD_GIFT_BOX_ITEM_IDS:
            dirty_reasons.append("gift_box_item")

        props_before = {int(k): int(v) for k, v in (state.get("props") or {}).items()}
        if (
            not state.get("_crowd_seen_props", False)
            and int(state.get("exp_round", 1) or 1) > 2
            and props_before
            and all(v == 200 for v in props_before.values())
        ):
            dirty_reasons.append("incomplete_baseline")

        # 匹配当前货架上的对应槽位（检测补货槽 / 白神 0 金槽 / 折扣价 / 同 ID 多槽歧义）
        cur_shelf = [
            x for x in (state.get("store_items") or ())
            if isinstance(x, dict) and int(x.get("id", 0) or 0) == item_id
        ]
        buyable_matches = [x for x in cur_shelf if int(x.get("num", 0) or 0) > 0 and not bool(x.get("frozen", False))]
        cand_slots = buyable_matches if buyable_matches else cur_shelf
        restock_tbl = dict(state.get("item_restock_tbl") or {})

        shelf_price: Optional[int] = None
        shelf_orig_price: Optional[int] = None
        restock_pct = 0
        is_restock_slot = (item_id in restock_tbl and int(restock_tbl.get(item_id, 0) or 0) > 0)
        has_non_gold_curr = False
        ambiguous_slot = False
        if len(cand_slots) == 1:
            slot = cand_slots[0]
            shelf_price = int(slot.get("price", 0) or 0)
            op = slot.get("orig_price")
            shelf_orig_price = int(op) if isinstance(op, int) and op > 0 else None
            restock_pct = int(slot.get("restock_effect_pct", 0) or 0)
            if restock_pct > 0:
                is_restock_slot = True
            has_non_gold_curr = bool(slot.get("currency_tbl"))
        elif len(cand_slots) > 1:
            prices = {int(s.get("price", 0) or 0) for s in cand_slots}
            rpcts = {int(s.get("restock_effect_pct", 0) or 0) for s in cand_slots}
            if len(prices) > 1 or len(rpcts) > 1:
                ambiguous_slot = True
            slot = cand_slots[0]
            shelf_price = int(slot.get("price", 0) or 0)
            op = slot.get("orig_price")
            shelf_orig_price = int(op) if isinstance(op, int) and op > 0 else None
            restock_pct = max(rpcts) if rpcts else 0
            if restock_pct > 0:
                is_restock_slot = True
            has_non_gold_curr = any(bool(s.get("currency_tbl")) for s in cand_slots)

        state["_crowd_pending_store_buy"] = {
            "item_id": item_id,
            "buy_num": buy_n,
            "chapter_cfg_id": int(state.get("chapter_cfg_id", 5) or 5),
            "chapter_family": _crowd_chapter_family(state),
            "round_before": _crowd_round_num(state),
            "exp_round_before": int(state.get("exp_round", 0) or 0),
            "round_type_before": int(state.get("round_type", 1) or 1),
            "in_story_before": bool(state.get("in_story_choice", False)),
            "props_before": props_before,
            "prop_max_before": {int(k): int(v) for k, v in (state.get("prop_max") or {}).items()},
            "ps_before": int(state.get("ps", 0) or 0),
            "ps_cap_before": (
                int(state.get("ps_max", 130) or 130)
                if state.get("_ps_max_confirmed", False)
                else get_ps_max(state)
            ),
            "ps_max_confirmed_before": bool(state.get("_ps_max_confirmed", False)),
            "gold_before": int(state.get("gold", 0) or 0),
            "states_before": set(state.get("active_states") or ()),
            "store_ppa_before": dict(state.get("store_ppa") or {}),
            "eff66_s2_before": int(state.get("store_extra_effect_pct", 0) or 0),
            "store_char_eff66_before": int(state.get("_crowd_store_char_eff66_pct", 0) or 0),
            "restock_tbl_before": restock_tbl,
            "shelf_price": shelf_price,
            "shelf_orig_price": shelf_orig_price,
            "restock_effect_pct": restock_pct,
            "is_restock_slot": is_restock_slot,
            "has_non_gold_curr": has_non_gold_curr,
            "ambiguous_slot": ambiguous_slot,
            "triggered_gift_item": False,
            "lamp_event_interleaved": False,
            "story_choice_interleaved": bool(state.get("in_story_choice", False)),
            "lock_folded_multi": overlap,
            "dirty_reasons": dirty_reasons,
            "unlocked": False,
        }
    except Exception:
        pass


def _crowd_finalize_store_buy(state: dict) -> None:
    try:
        pend = state.get("_crowd_pending_store_buy")
        if not isinstance(pend, dict):
            return
        state["_crowd_pending_store_buy"] = None

        iid = int(pend["item_id"])
        buy_n = int(pend.get("buy_num", 1) or 1)
        dirty_reasons = list(pend.get("dirty_reasons") or [])

        round_after = _crowd_round_num(state)
        exp_round_after = int(state.get("exp_round", 0) or 0)
        round_type_after = int(state.get("round_type", 1) or 1)
        in_story_after = bool(state.get("in_story_choice", False))

        round_changed = (
            (pend["exp_round_before"] > 0 and exp_round_after != pend["exp_round_before"])
            or (round_after != pend["round_before"])
        )
        stage_changed = (round_type_after != pend["round_type_before"])
        story_interleaved = bool(pend.get("story_choice_interleaved")) or in_story_after or bool(pend.get("in_story_before"))
        lamp_interleaved = bool(pend.get("lamp_event_interleaved"))
        triggered_gift = bool(pend.get("triggered_gift_item"))
        lock_folded = bool(pend.get("lock_folded_multi"))

        if round_changed and "round_changed" not in dirty_reasons:
            dirty_reasons.append("round_changed")
        if stage_changed and "stage_changed" not in dirty_reasons:
            dirty_reasons.append("stage_changed")
        if story_interleaved and "story_choice_interleaved" not in dirty_reasons:
            dirty_reasons.append("story_choice_interleaved")
        if lamp_interleaved and "lamp_event_interleaved" not in dirty_reasons:
            dirty_reasons.append("lamp_event_interleaved")
        if triggered_gift and "triggered_gift_item" not in dirty_reasons:
            dirty_reasons.append("triggered_gift_item")
        if lock_folded and "lock_folded_multi" not in dirty_reasons:
            dirty_reasons.append("lock_folded_multi")

        lineup = _crowd_lineup_ids(state)
        states_before: set[int] = set(pend.get("states_before") or ())
        states_after: set[int] = set(state.get("active_states") or ())
        states_added = sorted(s for s in (states_after - states_before) if isinstance(s, int) and s > 0)

        props_after = {int(k): int(v) for k, v in (state.get("props") or {}).items()}
        prop_max_after = {int(k): int(v) for k, v in (state.get("prop_max") or {}).items()}
        ps_after = int(state.get("ps", 0) or 0)
        ps_max_confirmed = bool(pend.get("ps_max_confirmed_before", False)) or bool(state.get("_ps_max_confirmed", False))
        ps_cap_after = (
            int(state.get("ps_max", 130) or 130)
            if state.get("_ps_max_confirmed", False)
            else get_ps_max(state)
        )
        gold_after = int(state.get("gold", 0) or 0)
        gold_delta = gold_after - int(pend["gold_before"])

        shelf_price = pend.get("shelf_price")
        if isinstance(shelf_price, int) and shelf_price >= 0:
            price_paid = shelf_price
        elif gold_delta < 0 and not (lineup & crowd_dict.STORE_CASHBACK_CHAR_IDS):
            price_paid = -gold_delta
        else:
            price_paid = None

        restock_pct = int(pend.get("restock_effect_pct", 0) or 0)
        is_restock_slot = bool(pend.get("is_restock_slot", False))
        # 若购买前尚无补货记录但本次货架未见异常，不因买后新补货误杀；若买前已在 restock_tbl 则保持 is_restock_slot=True
        has_discount = bool(
            (lineup & crowd_dict.STORE_DISCOUNT_CHAR_IDS)
            or (states_before & _CROWD_STORE_DISCOUNT_STATE_IDS)
            or is_restock_slot
            or (restock_pct > 0)
            or bool(pend.get("has_non_gold_curr"))
            or bool(pend.get("ambiguous_slot"))
            or (price_paid == 0)
            or (
                isinstance(pend.get("shelf_orig_price"), int)
                and isinstance(price_paid, int)
                and pend["shelf_orig_price"] > 0
                and pend["shelf_orig_price"] != price_paid
            )
            or (iid in _CROWD_GIFT_BOX_ITEM_IDS)
        )
        has_cashback = bool(lineup & crowd_dict.STORE_CASHBACK_CHAR_IDS)
        store_char_eff66 = max(
            int(pend.get("store_char_eff66_before", 0) or 0),
            int(state.get("_crowd_store_char_eff66_pct", 0) or 0),
        )
        has_store_talent_mod = bool(
            (lineup & crowd_dict.STORE_EFFECT_MODIFIER_CHAR_IDS)
            or (states_before & _CROWD_STORE_EFFECT_STATE_IDS)
            or (store_char_eff66 > 0)
            or (restock_pct > 0)
            or is_restock_slot
        )

        atomic_clean = (
            buy_n == 1
            and not dirty_reasons
            and not round_changed
            and not stage_changed
            and not story_interleaved
            and not lamp_interleaved
            and not triggered_gift
            and not lock_folded
        )

        ev: dict[str, Any] = {
            "type": "store_buy_diff",
            "item_id": iid,
            "buy_num": buy_n,
            "chapter_cfg_id": int(pend["chapter_cfg_id"]),
            "chapter_family": str(pend["chapter_family"]),
            "round": int(pend["round_before"]),
            "gold_delta": gold_delta,
            "props_before": pend["props_before"],
            "props_after": props_after,
            "prop_max_before": pend["prop_max_before"],
            "prop_max_after": prop_max_after,
            "ps_before": int(pend["ps_before"]),
            "ps_after": ps_after,
            "ps_cap_before": int(pend["ps_cap_before"]),
            "ps_cap_after": ps_cap_after,
            "ps_max_confirmed": ps_max_confirmed,
            "max_ps_delta": ps_cap_after - int(pend["ps_cap_before"]),
            "states_added": states_added,
            "store_ppa": pend["store_ppa_before"],
            "eff66_s2": int(pend["eff66_s2_before"]),
            "price_clean": not has_discount,
            "has_discount": has_discount,
            "is_restock_slot": is_restock_slot,
            "restock_effect_pct": restock_pct,
            "has_cashback": has_cashback,
            "has_store_talent_modifier": has_store_talent_mod,
            "atomic_clean": atomic_clean,
            "triggered_gift_item": triggered_gift,
            "lamp_event_interleaved": lamp_interleaved,
            "round_changed": round_changed,
            "stage_changed": stage_changed,
            "story_choice_interleaved": story_interleaved,
            "lock_folded_multi": lock_folded,
            "dirty_reasons": dirty_reasons,
        }
        if price_paid is not None:
            ev["price_paid"] = price_paid
        crowd_dict.append_crowd_event(state, ev)
    except Exception:
        pass


def _crowd_start_gasha_buy(state: dict, slot_idx: int) -> None:
    try:
        old_pend = state.get("_crowd_pending_gasha_buy")
        overlap = False
        if isinstance(old_pend, dict):
            if old_pend.get("unlocked"):
                _crowd_finalize_gasha_buy(state)
            else:
                old_pend["lock_folded_multi"] = True
                old_pend.setdefault("dirty_reasons", []).append("overlapping_gasha_buy")
                _crowd_finalize_gasha_buy(state)
                overlap = True

        dirty_reasons: list[str] = []
        if overlap:
            dirty_reasons.append("overlapping_gasha_buy")
        pool_stale = bool(state.get("gasha_pool_stale", False)) or bool(state.get("gasha_is_continue", False)) or int(state.get("gasha_select_cnt", 0) or 0) > 0
        if pool_stale:
            dirty_reasons.append("gasha_pool_stale")

        g_list = state.get("gashapon_list") or []
        chosen: Optional[dict] = None
        if isinstance(slot_idx, int) and 1 <= slot_idx <= len(g_list):
            for pos, g in enumerate(g_list, 1):
                if isinstance(g, dict) and int(g.get("idx", pos) or pos) == slot_idx:
                    chosen = g
                    break
            if chosen is None and isinstance(g_list[slot_idx - 1], dict):
                chosen = g_list[slot_idx - 1]

        cid = int(chosen.get("cfg_id", 0) or 0) if isinstance(chosen, dict) else 0
        price = int(chosen.get("price", 0) or 0) if isinstance(chosen, dict) else -1
        mates = int(chosen.get("mates", 0) or 0) if isinstance(chosen, dict) else -1
        trans_ids = [
            int(t) for t in ((chosen or {}).get("trans_id_list") or ())
            if isinstance(t, int) and t > 0
        ]
        if chosen is None:
            dirty_reasons.append("missing_gasha_slot")

        props_before = {int(k): int(v) for k, v in (state.get("props") or {}).items()}
        if (
            not state.get("_crowd_seen_props", False)
            and int(state.get("exp_round", 1) or 1) > 2
            and props_before
            and all(v == 200 for v in props_before.values())
        ):
            dirty_reasons.append("incomplete_baseline")

        state["_crowd_pending_gasha_buy"] = {
            "cfg_id": cid,
            "slot_idx": int(slot_idx or 0),
            "trans_id_list": trans_ids,
            "price": price,
            "mates": mates,
            "gasha_pool_stale": pool_stale,
            "gasha_refreshed_in_session": bool(state.get("gasha_refreshed_in_session", False)),
            "chapter_cfg_id": int(state.get("chapter_cfg_id", 5) or 5),
            "chapter_family": _crowd_chapter_family(state),
            "round_before": _crowd_round_num(state),
            "exp_round_before": int(state.get("exp_round", 0) or 0),
            "props_before": props_before,
            "prop_max_before": {int(k): int(v) for k, v in (state.get("prop_max") or {}).items()},
            "ps_before": int(state.get("ps", 0) or 0),
            "ps_cap_before": (
                int(state.get("ps_max", 130) or 130)
                if state.get("_ps_max_confirmed", False)
                else get_ps_max(state)
            ),
            "ps_max_confirmed_before": bool(state.get("_ps_max_confirmed", False)),
            "gold_before": int(state.get("gold", 0) or 0),
            "states_before": set(state.get("active_states") or ()),
            "gasha_ppa_before": dict(state.get("gasha_ppa") or {}),
            "eff66_s2_before": int(state.get("store_extra_effect_pct", 0) or 0),
            "act_disc_before": (
                isinstance((state.get("weekend_selections") or {}).get(17), dict)
                and (state.get("weekend_selections") or {})[17].get("status") == 2
            ),
            "story_choice_interleaved": bool(state.get("in_story_choice", False)),
            "lock_folded_multi": overlap,
            "dirty_reasons": dirty_reasons,
            "unlocked": False,
        }
    except Exception:
        pass


def _crowd_finalize_gasha_buy(state: dict) -> None:
    try:
        pend = state.get("_crowd_pending_gasha_buy")
        if not isinstance(pend, dict):
            return
        state["_crowd_pending_gasha_buy"] = None

        cid = int(pend.get("cfg_id", 0) or 0)
        if cid <= 0:
            return
        dirty_reasons = list(pend.get("dirty_reasons") or [])
        pool_stale = bool(pend.get("gasha_pool_stale", False)) or bool(state.get("gasha_pool_stale", False))
        if pool_stale and "gasha_pool_stale" not in dirty_reasons:
            dirty_reasons.append("gasha_pool_stale")

        exp_before = int(pend.get("exp_round_before", 0) or 0)
        exp_after = int(state.get("exp_round", 0) or 0)
        if exp_before > 0 and exp_after > 0 and (exp_after - exp_before) > 1:
            if "multi_round_jump" not in dirty_reasons:
                dirty_reasons.append("multi_round_jump")

        if bool(pend.get("story_choice_interleaved")) or bool(state.get("in_story_choice", False)):
            if "story_choice_interleaved" not in dirty_reasons:
                dirty_reasons.append("story_choice_interleaved")
        if bool(pend.get("lock_folded_multi")) and "lock_folded_multi" not in dirty_reasons:
            dirty_reasons.append("lock_folded_multi")

        lineup = _crowd_lineup_ids(state)
        states_before: set[int] = set(pend.get("states_before") or ())
        states_after: set[int] = set(state.get("active_states") or ())
        states_added = sorted(s for s in (states_after - states_before) if isinstance(s, int) and s > 0)

        props_after = {int(k): int(v) for k, v in (state.get("props") or {}).items()}
        prop_max_after = {int(k): int(v) for k, v in (state.get("prop_max") or {}).items()}
        ps_after = int(state.get("ps", 0) or 0)
        ps_max_confirmed = bool(pend.get("ps_max_confirmed_before", False)) or bool(state.get("_ps_max_confirmed", False))
        ps_cap_after = (
            int(state.get("ps_max", 130) or 130)
            if state.get("_ps_max_confirmed", False)
            else get_ps_max(state)
        )
        gold_after = int(state.get("gold", 0) or 0)
        gold_delta = gold_after - int(pend["gold_before"])

        raw_price = int(pend.get("price", -1))
        if raw_price >= 0:
            price_paid = raw_price
        elif gold_delta < 0:
            price_paid = -gold_delta
        else:
            price_paid = None

        has_ponto = crowd_dict.GASHA_PONTO_CHAR_ID in lineup
        has_gacha_talent_mod = bool(
            has_ponto
            or (lineup & crowd_dict.GACHA_TALENT_MODIFIER_CHAR_IDS)
            or (states_before & _CROWD_GASHA_EFFECT_STATE_IDS)
            or bool(pend.get("gasha_refreshed_in_session", False))
        )
        has_discount = bool(
            pend.get("act_disc_before", False)
            or (lineup & crowd_dict.GASHA_DISCOUNT_CHAR_IDS)
            or (states_before & _CROWD_GASHA_DISCOUNT_STATE_IDS)
            or (price_paid == 0)
        )
        mates_v = int(pend.get("mates", -1))
        if mates_v < 0:
            mates_v = 1
            if "unknown_mates" not in dirty_reasons:
                dirty_reasons.append("unknown_mates")

        atomic_clean = (not dirty_reasons) and (not pool_stale)
        ev: dict[str, Any] = {
            "type": "gasha_buy_diff",
            "cfg_id": cid,
            "trans_id_list": list(pend.get("trans_id_list") or []),
            "chapter_cfg_id": int(pend["chapter_cfg_id"]),
            "chapter_family": str(pend["chapter_family"]),
            "round": int(pend["round_before"]),
            "gold_delta": gold_delta,
            "mates": mates_v,
            "has_ponto": has_ponto,
            "gasha_pool_stale": pool_stale,
            "props_before": pend["props_before"],
            "props_after": props_after,
            "prop_max_before": pend["prop_max_before"],
            "prop_max_after": prop_max_after,
            "ps_before": int(pend["ps_before"]),
            "ps_after": ps_after,
            "ps_cap_before": int(pend["ps_cap_before"]),
            "ps_cap_after": ps_cap_after,
            "ps_max_confirmed": ps_max_confirmed,
            "max_ps_delta": ps_cap_after - int(pend["ps_cap_before"]),
            "states_added": states_added,
            "gasha_ppa": pend["gasha_ppa_before"],
            "eff66_s2": int(pend["eff66_s2_before"]),
            "talent_mult_pct": 0,
            "has_gacha_talent_modifier": has_gacha_talent_mod,
            "price_clean": not has_discount,
            "has_discount": has_discount,
            "atomic_clean": atomic_clean,
            "dirty_reasons": dirty_reasons,
        }
        if price_paid is not None:
            ev["price_paid"] = price_paid
        crowd_dict.append_crowd_event(state, ev)
    except Exception:
        pass


def _crowd_start_event_branch(state: dict, branch_idx: int) -> None:
    """在发起 cs_event_branch 时记录纯数字前态快照，用于离开状态 2 时结算 event_branch_diff。"""
    try:
        br = int(branch_idx)
        if not (1 <= br <= 10):
            return
        cs_tup = state.get("cur_story")
        if not (isinstance(cs_tup, (tuple, list)) and cs_tup):
            return
        ev_s = str(cs_tup[0] or "").strip()
        if not ev_s.isdigit():
            return
        ev_id = int(ev_s)
        # 跳过球星卡动态缩放事件（100000..199999）
        if ev_id <= 0 or (100000 <= ev_id < 200000):
            return
        ev_name = str(cs_tup[1] if len(cs_tup) > 1 else "").strip()
        cid_ch = int(state.get("chapter_cfg_id", 5) or 5)
        fam = _crowd_chapter_family(state)
        main_cid = int(state.get("main_char_id", 0) or 0)
        state["_crowd_pending_event_branch"] = {
            "event_id": ev_id,
            "event_name": ev_name,
            "branch_idx": br,
            "chapter_cfg_id": cid_ch,
            "chapter_family": fam,
            "round": infer_exp_round(state),
            "main_char_id": main_cid,
            "ps_before": int(state.get("ps", 0) or 0),
            "gold_before": int(state.get("gold", 0) or 0),
            "props_before": {int(k): int(v) for k, v in (state.get("props") or {}).items()},
            "prop_max_before": {int(k): int(v) for k, v in (state.get("prop_max") or {}).items()},
            "states_before": set(state.get("active_states") or ()),
            "atomic_clean": True,
        }
    except Exception:
        pass


def _crowd_finalize_event_branch(state: dict) -> None:
    """结算剧情/心愿分支纯数字差分并通过 crowd_dict.append_crowd_event 上报 event_branch_diff。"""
    pend = state.get("_crowd_pending_event_branch")
    state["_crowd_pending_event_branch"] = None
    if not isinstance(pend, dict):
        return
    try:
        ev_id = int(pend.get("event_id", 0) or 0)
        br_idx = int(pend.get("branch_idx", 0) or 0)
        if ev_id <= 0 or not (1 <= br_idx <= 10):
            return
        props_before = pend.get("props_before") or {}
        props_after = {int(k): int(v) for k, v in (state.get("props") or {}).items()}
        prop_deltas = {}
        for k in range(101, 107):
            d = int(props_after.get(k, 0)) - int(props_before.get(k, 0))
            if d != 0:
                prop_deltas[k] = d
        pmax_before = pend.get("prop_max_before") or {}
        pmax_after = {int(k): int(v) for k, v in (state.get("prop_max") or {}).items()}
        prop_max_deltas = {}
        for k in range(101, 107):
            d = int(pmax_after.get(k, 0)) - int(pmax_before.get(k, 0))
            if d != 0:
                prop_max_deltas[k] = d
        states_before: set[int] = set(pend.get("states_before") or ())
        states_after: set[int] = set(state.get("active_states") or ())
        states_added = sorted(s for s in (states_after - states_before) if isinstance(s, int) and s > 0)
        ps_delta = int(state.get("ps", 0) or 0) - int(pend.get("ps_before", 0) or 0)
        gold_delta = int(state.get("gold", 0) or 0) - int(pend.get("gold_before", 0) or 0)

        ev: dict[str, Any] = {
            "type": "event_branch_diff",
            "chapter_cfg_id": int(pend.get("chapter_cfg_id", 5) or 5),
            "chapter_family": str(pend.get("chapter_family") or _crowd_chapter_family(state)),
            "round": int(pend.get("round", 1) or 1),
            "event_id": ev_id,
            "branch_idx": br_idx,
            "ps_delta": ps_delta,
            "gold_delta": gold_delta,
            "prop_deltas": prop_deltas,
            "prop_max_deltas": prop_max_deltas,
            "states_added": states_added,
            "atomic_clean": bool(pend.get("atomic_clean", True)),
        }
        main_cid = int(pend.get("main_char_id", 0) or 0)
        if main_cid > 0:
            ev["main_char_id"] = main_cid
        ev_name = str(pend.get("event_name") or "").strip()
        if ev_name:
            ev["event_name"] = ev_name
        crowd_dict.append_crowd_event(state, ev)
    except Exception:
        pass


def apply_load_story_event(state: dict, ev_id: str, ev_name: str = "") -> None:
    """统一登记 [EDU_MODEL]_LoadStory 剧情事件，同步标记老口哨 70/71、雪原薪火之灯熟事件与 910xxxx/91xxxx 心愿剧情已触发。"""
    eid = str(ev_id or "").strip()
    if not eid:
        return
    if isinstance(state.get("_crowd_pending_event_branch"), dict):
        _crowd_finalize_event_branch(state)
    state["cur_story"] = (eid, str(ev_name or ""))
    state["story_choice_seq"] = int(state.get("story_choice_seq", 0) or 0) + 1
    state["story_visual_ocr"] = None
    _crowd_mark_pending_dirty(
        state,
        "lamp_story_interleaved" if eid in BLIZZARD_LAMP_STORY_EVENT_IDS else "story_interleaved",
        flag="lamp_event_interleaved" if eid in BLIZZARD_LAMP_STORY_EVENT_IDS else "story_choice_interleaved",
    )
    if eid == "70":
        state["fired_70"] = True
    elif eid == "71":
        state["fired_71"] = True
    elif eid in BLIZZARD_LAMP_STORY_EVENT_IDS:
        state.setdefault("lamp_fired_events", set()).add(eid)
    if is_char_wish_event_id(eid):
        state.setdefault("seen_char_wish_events", set()).add(int(eid))


def parse_common_effects_store_extra_pct(block_text: str) -> int:
    """
    解析 `[EDU_MODEL] 更新后的通用效果数据` 块，动态累加商店事件类 `effect_type = 66`（「物超所值！」等）的整数 `params`。
    - 严禁混入 `source_type = 3` 角色天赋（如千圣 +60/+15/+8、羽濑川 +5、白神 +20，已由专属公式独立计入），
      并跳过 `show_name` 含「扭蛋」「小游戏」的非商店条目；
    - 保留 `source_type = 2`（如 `99033 物超所值！`）及无 `source_data` 的精简单测桩；
    - 严禁硬编码 12%，严格支持多个商店同类效果叠加及效果失效后清零；忽略 `params = { ... }` 子表型通用效果。
    """
    if not block_text or "effect_type" not in block_text:
        return 0
    start = block_text.find("{")
    if start < 0:
        return 0
    total_pct = 0
    depth = 0
    entry_start = -1
    for i in range(start, len(block_text)):
        ch = block_text[i]
        if ch == "{":
            depth += 1
            if depth == 2:
                entry_start = i + 1
        elif ch == "}":
            if depth == 2 and entry_start >= 0:
                entry_body = block_text[entry_start:i]
                et_m = _RE_EFFECT_TYPE.search(entry_body)
                if et_m and int(et_m.group(1)) == 66:
                    st_m = _RE_EFFECT_SOURCE_TYPE.search(entry_body)
                    sn_m = _RE_EFFECT_SHOW_NAME.search(entry_body)
                    is_char_talent = bool(st_m and int(st_m.group(1)) == 3)
                    is_non_store_name = bool(
                        sn_m and ("扭蛋" in sn_m.group(1) or "小游戏" in sn_m.group(1))
                    )
                    if not is_char_talent and not is_non_store_name:
                        # 仅提取顶层整数 params（跳过嵌套花括号内的字段）
                        pm_m = _RE_EFFECT_PARAMS_INT.search(entry_body)
                        if pm_m:
                            total_pct += int(pm_m.group(1))
                entry_start = -1
            depth -= 1
            if depth <= 0:
                break
    return max(0, total_pct)


def parse_common_effects_store_char_pct(block_text: str) -> int:
    """解析 `[EDU_MODEL] 更新后的通用效果数据` 中角色天赋/心结类 `source_type = 3` 的商店 `effect_type = 66` 百分比之和（如 2★ 日向 1047002 +3%、2★ 羽田 1011002 +5%）。"""
    if not block_text or "effect_type" not in block_text:
        return 0
    start = block_text.find("{")
    if start < 0:
        return 0
    total_pct = 0
    depth = 0
    entry_start = -1
    for i in range(start, len(block_text)):
        ch = block_text[i]
        if ch == "{":
            depth += 1
            if depth == 2:
                entry_start = i + 1
        elif ch == "}":
            if depth == 2 and entry_start >= 0:
                entry_body = block_text[entry_start:i]
                et_m = _RE_EFFECT_TYPE.search(entry_body)
                if et_m and int(et_m.group(1)) == 66:
                    st_m = _RE_EFFECT_SOURCE_TYPE.search(entry_body)
                    sn_m = _RE_EFFECT_SHOW_NAME.search(entry_body)
                    is_char_talent = bool(st_m and int(st_m.group(1)) == 3)
                    is_non_store_name = bool(
                        sn_m and ("扭蛋" in sn_m.group(1) or "小游戏" in sn_m.group(1))
                    )
                    if is_char_talent and not is_non_store_name:
                        pm_m = _RE_EFFECT_PARAMS_INT.search(entry_body)
                        if pm_m:
                            total_pct += int(pm_m.group(1))
                entry_start = -1
            depth -= 1
            if depth <= 0:
                break
    return max(0, total_pct)


def update_common_effects_from_block(state: dict, block_text: str) -> int:
    """用完整的 `[EDU_MODEL] 更新后的通用效果数据` 块刷新 state['store_extra_effect_pct'] 并返回最新值。"""
    pct = parse_common_effects_store_extra_pct(block_text)
    if isinstance(state, dict):
        state["store_extra_effect_pct"] = pct
        state["_crowd_store_char_eff66_pct"] = parse_common_effects_store_char_pct(block_text)
    return pct


def _parse_store_items_data(items_body: str) -> list[dict]:
    """
    从 edu_store_info.items_data / add_store_item_list 正文解析全部商品（顺序无关，兼容白神 0 金免费商品 edu_item_price={}）。
    除保留既有 id/num/price 外，同步保留：
    - orig_price: 若日志包内显式含 origin_price/orig_price/original_price/base_price 则记录 int，否则 None（交上层查目录原价）；
    - frozen: 是否冻结；
    - restock_effect_pct: 岚山 1★/2★ 补货强化百分比；
    - currency_tbl: 非金币货币消耗表。
    """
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
        orig_price: Optional[int] = None
        op_tbl_m = _RE_STORE_ITEM_ORIG_PRICE_TBL.search(item_raw)
        if op_tbl_m:
            orig_price = int(op_tbl_m.group(1))
        else:
            op_int_m = _RE_STORE_ITEM_ORIG_PRICE_INT.search(item_raw)
            if op_int_m:
                orig_price = int(op_int_m.group(1))
        fr_m = _RE_STORE_ITEM_FROZEN.search(item_raw)
        frozen = (fr_m.group(1) == "true") if fr_m else False
        rp_m = _RE_STORE_ITEM_RESTOCK_PCT.search(item_raw)
        restock_pct = int(rp_m.group(1)) if rp_m else 0
        curr_body = _extract_lua_table_body(item_raw, "currency_tbl")
        curr_tbl: dict[int, int] = {}
        if curr_body:
            for km in _RE_KV_SIGNED.finditer(curr_body):
                curr_tbl[int(km.group(1))] = int(km.group(2))
        out.append({
            "id": iid,
            "num": inum,
            "price": iprice,
            "orig_price": orig_price,
            "frozen": frozen,
            "restock_effect_pct": restock_pct,
            "currency_tbl": curr_tbl,
        })
    return out


def _parse_team_building_list_items(tb_body: str) -> list[dict]:
    """从 team_building_list 正文解析全部扭蛋项（字段顺序无关，兼容 0 金免费蛋 price={}，同步保留 trans_id_list 升阶链路）。"""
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
        trans_body = _extract_lua_table_body(item_raw, "trans_id_list")
        trans_ids: list[int] = []
        if trans_body:
            cleaned_trans = _RE_BRACKET_ASSIGN.sub("", trans_body)
            trans_ids = [int(x) for x in _RE_UINT_TOKEN.findall(cleaned_trans)]
        g_list.append({
            "idx": idx_i,
            "cfg_id": cid,
            "price": price,
            "mates": mates,
            "trans_id_list": trans_ids,
        })
    return g_list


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


def is_special_event_gasha_cfg_id(cfg_id: Any) -> bool:
    """判断单个扭蛋 cfg_id 是否为东部经理老虎机等平日特惠扭蛋（20000..29999；严禁误伤雪原普通 30xxx+ 与高阶增强蛋）。"""
    try:
        cid = int(cfg_id or 0)
    except (TypeError, ValueError):
        return False
    return 20000 <= cid < 30000


def is_normal_gasha_cfg_id(cfg_id: Any) -> bool:
    """判断单个扭蛋 cfg_id 是否为常规扭蛋机/商业街扭蛋（非 20000..29999 经理特惠蛋且 >0）。"""
    try:
        cid = int(cfg_id or 0)
    except (TypeError, ValueError):
        return False
    return cid > 0 and not (20000 <= cid < 30000)


def is_special_event_gasha_pool(g_list: Optional[list]) -> bool:
    """判定当前扭蛋列表是否为经理老虎机等平日随机事件弹出的『特惠扭蛋三选一』(20000 <= cfg_id < 30000)。"""
    if not g_list:
        return False
    return all(is_special_event_gasha_cfg_id(item.get("cfg_id", 0)) for item in g_list)


def is_in_weekday_special_gasha(state: Optional[dict]) -> bool:
    """判定当前是否正处于平日经理特惠扭蛋三选一弹窗（20000 <= cfg_id < 30000，非野上平日额外出行）。"""
    if not isinstance(state, dict):
        return False
    if int(state.get("round_type", 1) or 1) != 1:
        return False
    if not is_special_event_gasha_pool(state.get("gashapon_list")):
        return False
    views = state.get("active_ui_views") or set()
    return (
        int(state.get("edu_state_id", 0) or 0) == 11
        or _ui_views_has(views, "edu_item_select_view", "edu_chapter_blizzard_item_select_view")
    )


def has_weekday_outing(state: Optional[dict]) -> bool:
    """
    判定当前平日回合（round_type == 1）是否处于「野上额外出行」可用/已进入态：
    - 强信号：服务端下发 weekday_outing / 非空出行建筑 / 常规扭蛋(非 20000..29999 特惠蛋)或街机池 / 已进入大地图或出行子视图；
    - 弱信号：阵容含野上泷且处于其额外出行日程日（应对回合初尚未下发出行包、点击外出后才下发的情况）。
    经理老虎机弹出的平日特惠扭蛋（20000 <= cfg_id < 30000，复用 state=11 / edu_item_select_view）严禁触发本判定。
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
    if any(int(k) in (1, 2, 3, 5, 6, 13, 14, 17, 19, 20, 102, 103, 104, 105, 106) for k in sels):
        return True
    g_list = state.get("gashapon_list") or []
    if any(is_normal_gasha_cfg_id(x.get("cfg_id", 0)) for x in g_list):
        return True
    if state.get("minigame_list"):
        return True
    return is_nogami_extra_outing_day(state)


def get_ps_max(state: Optional[dict], extra: int = 0) -> int:
    """获取当前真实精力上限 ps_cap（默认 130；#107 破限可升至 140+，雪原以寒淬骨/苦荞茶可降至 120/110 及以下），严禁硬编码 130。"""
    raw_cap = int((state or {}).get("ps_max", 130) or 130)
    return max(50, raw_cap) + int(extra)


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
        "_ps_max_confirmed": False,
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
        "active_wish_tasks": [],
        "seen_char_wish_events": set(),
        "_wish_task_snapshots": {},
        "cur_story": ("unknown", "未知事件"),
        "cur_story_source_type": 0,
        "story_choice_seq": 0,
        "story_visual_ocr": None,
        "store_open": False,
        "store_feature_open": False,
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
        "gasha_group_refresh_cnt": None,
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
        # 新赛季「雪原越冬合训 (blizzard)」状态字段（ch5 默认值严保零漂移）
        "chapter_cfg_id": 5,
        "season_id": 1,
        "temperature": None,
        "temperature_change": 0,
        "temperature_tier": "",
        "building_levels": {},
        "building_max_levels": {},
        "building_levels_by_mat": {21: 0, 22: 0, 23: 0},
        "building_total_level": 0,
        "building_materials": {21: 0, 22: 0, 23: 0},
        "building_consume_tbl": {},
        "weekdays_activity_material_list": [],
        "weekdays_activity_material_index": 0,
        "witch_burst": False,
        "witch_burst_rounds": [],
        "witch_burst_left_rounds": 0,
        "blizzard_data": {"auto_select": False, "option_list": []},
        "normal_store_buy_cnt": 0,
        "_saw_normal_store_buy_cnt": False,
        "store_cur_buy_cnt": 0,
        "store_ppa": {},
        "store_extra_effect_pct": 0,
        "gasha_ppa": {},
        "blizzard_gasha_learned_map": {},
        "_gasha_blizzard_learned_diag": {},
        "_blizzard_gasha_ocr_pending": False,
        "blizzard_store_learned_map": {},
        "_store_ocr_diag": {},
        "minigame_ppa": {},
        "item_restock_tbl": {},
        "arashiyama_max_obs_restock_pct": 0,
        "last_store_buy_item_id": 0,
        "store_added_items": [],
        "work_base_salaries": {},
        "train_common_effects": [],
        "has_lamp": False,
        "lamp_card_id": None,
        "lamp_awake_level": 0,
        "lamp_break_level": 0,
        "lamp_trammel": 0,
        "lamp_fired_events": set(),
        "is_onsen_scene": False,
        "season_enhance_total_lv": None,
        "season_enhance_total_lv_inferred": None,
        "_blizzard_enhance_s4_eids": set(),
        "season_enhance_choices": {},
        "team_total_rank": None,
        "teammate_ranks": [],
        "_scene_set_buf_active": False,
        "_scene_set_asset_fallback": "",
        "_upgrade_bldg_buf_active": False,
        "_upgrade_bldg_id": 0,
        "_upgrade_bldg_lv": -1,
        "_witch_burst_buf_active": False,
        "_enhance_lv_buf_active": False,
        "_enhance_lv_total": -1,
        "_enhance_lv_choice_cfg": 0,
        "_enhance_lv_choice_lv": -1,
        "_ce_buf_active": False,
        "_ce_brace_depth": 0,
        "_ce_sum_66": 0,
        "_ce_entry_type": None,
        "_ce_entry_param": None,
        # 原生 UI 场景与叠层视图状态机字段
        "ycjm_scene": "",
        "is_beach_scene": False,
        "active_ui_views": set(),
        "in_story_choice": False,
        "cur_skill_choices": [],
        "learned_skills": set(),
        "train_anim_lock": False,
        "_store_keep_open_sync_ts": 0.0,
        "edu_state_id": 0,
        "weekend_map_open": False,
        "travel_sub_scene": "",
        "_blz_wk_map_bgm_pending": False,
        "pre_edu_char_id": None,
        "pre_edu_teammate_seq": 0,
        # 玩家共享匿名词典只读旁路缓冲（环形上限 16，零 I/O）
        "_crowd_events": [],
        "_crowd_pending_store_buy": None,
        "_crowd_pending_gasha_buy": None,
        "_crowd_pending_event_branch": None,
        "_crowd_event_branch_req_buf_active": False,
        "_crowd_event_branch_req_idx": 0,
        "_crowd_seen_unknown_entities": set(),
        "_crowd_last_store_shelf_sig": None,
        "_crowd_seen_props": False,
        "_crowd_seen_ps": False,
        "_crowd_store_buy_req_buf_active": False,
        "_crowd_store_buy_req_id": 0,
        "_crowd_store_buy_req_num": 0,
        "_crowd_store_buy_disp_buf_active": False,
        "_crowd_store_char_eff66_pct": 0,
        "_crowd_chapter_confirmed": True,
        "_crowd_saw_top_chapter": False,
        "_ce_sum_char_66": 0,
        "_ce_entry_is_char": False,
        "_ce_entry_non_store": False,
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
        "active_wish_tasks": [dict(x) for x in (state.get("active_wish_tasks") or []) if isinstance(x, dict)],
        "seen_char_wish_events": set(state.get("seen_char_wish_events") or set()),
        "cur_story": state.get("cur_story", ("unknown", "未知事件")),
        "cur_story_source_type": int(state.get("cur_story_source_type", 0) or 0),
        "story_choice_seq": int(state.get("story_choice_seq", 0) or 0),
        "story_visual_ocr": (
            dict(state["story_visual_ocr"]) if isinstance(state.get("story_visual_ocr"), dict) else None
        ),
        "store_open": state.get("store_open", False),
        "store_feature_open": bool(state.get("store_feature_open", False)),
        "store_items": [dict(x) for x in state.get("store_items", [])],
        "weekend_selections": {k: dict(v) for k, v in state.get("weekend_selections", {}).items()},
        "weekend_teammates": dict(state.get("weekend_teammates", {})),
        "weekend_special": dict(state.get("weekend_special", {})),
        "gashapon_list": [
            (
                {**x, "trans_id_list": list(x.get("trans_id_list") or [])}
                if isinstance(x, dict) and "trans_id_list" in x
                else dict(x)
            )
            for x in state.get("gashapon_list", [])
        ],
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
        "gasha_group_refresh_cnt": (
            int(state["gasha_group_refresh_cnt"])
            if state.get("gasha_group_refresh_cnt") is not None
            else None
        ),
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
                "before_bonus_gains": dict(c.get("before_bonus_gains", {})),
                "before_burst_gains": dict(c.get("before_burst_gains", {})),
                "currency_tbl": dict(c.get("currency_tbl", {})),
                "npc_currency_tbl": dict(c.get("npc_currency_tbl", {})),
                "sup_cards": [dict(sc) for sc in c.get("sup_cards", [])],
                "clone_sup_cards": [dict(sc) for sc in c.get("clone_sup_cards", [])],
                "mate_ids": list(c.get("mate_ids", [])),
            }
            for c in state.get("weekend_train_cmds", [])
        ],
        "chapter_cfg_id": int(state.get("chapter_cfg_id", 5) or 5),
        "season_id": int(state.get("season_id", 1) or 1),
        "temperature": state.get("temperature"),
        "temperature_change": int(state.get("temperature_change", 0) or 0),
        "temperature_tier": str(state.get("temperature_tier", "") or ""),
        "building_levels": dict(state.get("building_levels", {})),
        "building_max_levels": dict(state.get("building_max_levels", {})),
        "building_levels_by_mat": dict(state.get("building_levels_by_mat", {21: 0, 22: 0, 23: 0})),
        "building_total_level": int(state.get("building_total_level", 0) or 0),
        "building_materials": dict(state.get("building_materials", {21: 0, 22: 0, 23: 0})),
        "building_consume_tbl": {
            k: (dict(v) if isinstance(v, dict) else v)
            for k, v in (state.get("building_consume_tbl") or {}).items()
        },
        "weekdays_activity_material_list": [
            dict(x) if isinstance(x, dict) else x
            for x in (state.get("weekdays_activity_material_list") or [])
        ],
        "weekdays_activity_material_index": int(state.get("weekdays_activity_material_index", 0) or 0),
        "witch_burst": bool(state.get("witch_burst", False)),
        "witch_burst_rounds": list(state.get("witch_burst_rounds", [])),
        "witch_burst_left_rounds": int(state.get("witch_burst_left_rounds", 0) or 0),
        "blizzard_data": {
            "auto_select": bool((state.get("blizzard_data") or {}).get("auto_select", False)),
            "option_list": [dict(x) for x in ((state.get("blizzard_data") or {}).get("option_list") or [])],
        },
        "normal_store_buy_cnt": int(state.get("normal_store_buy_cnt", 0) or 0),
        "_saw_normal_store_buy_cnt": bool(state.get("_saw_normal_store_buy_cnt", False)),
        "store_cur_buy_cnt": int(state.get("store_cur_buy_cnt", 0) or 0),
        "store_ppa": dict(state.get("store_ppa", {})),
        "store_extra_effect_pct": int(state.get("store_extra_effect_pct", 0) or 0),
        "gasha_ppa": dict(state.get("gasha_ppa", {})),
        "blizzard_gasha_learned_map": {
            k: (
                {**v, "visual_override": dict(v["visual_override"])}
                if isinstance(v, dict) and isinstance(v.get("visual_override"), dict)
                else (dict(v) if isinstance(v, dict) else v)
            )
            for k, v in (state.get("blizzard_gasha_learned_map") or {}).items()
        },
        "_gasha_blizzard_learned_diag": {
            k: dict(v) if isinstance(v, dict) else v
            for k, v in (state.get("_gasha_blizzard_learned_diag") or {}).items()
        },
        "_blizzard_gasha_ocr_pending": bool(state.get("_blizzard_gasha_ocr_pending", False)),
        "blizzard_store_learned_map": {
            k: dict(v) if isinstance(v, dict) else v
            for k, v in (state.get("blizzard_store_learned_map") or {}).items()
        },
        "_store_ocr_diag": {
            k: dict(v) if isinstance(v, dict) else v
            for k, v in (state.get("_store_ocr_diag") or {}).items()
        },
        "minigame_ppa": dict(state.get("minigame_ppa", {})),
        "item_restock_tbl": dict(state.get("item_restock_tbl", {})),
        "arashiyama_max_obs_restock_pct": int(state.get("arashiyama_max_obs_restock_pct", 0) or 0),
        "last_store_buy_item_id": int(state.get("last_store_buy_item_id", 0) or 0),
        "store_added_items": [dict(x) for x in state.get("store_added_items", [])],
        "work_base_salaries": {k: dict(v) for k, v in (state.get("work_base_salaries") or {}).items()},
        "train_common_effects": list(state.get("train_common_effects", [])),
        "has_lamp": bool(state.get("has_lamp", False)),
        "lamp_card_id": state.get("lamp_card_id"),
        "lamp_awake_level": int(state.get("lamp_awake_level", 0) or 0),
        "lamp_break_level": int(state.get("lamp_break_level", 0) or 0),
        "lamp_trammel": int(state.get("lamp_trammel", 0) or 0),
        "lamp_fired_events": set(state.get("lamp_fired_events", set())),
        "is_onsen_scene": bool(state.get("is_onsen_scene", False)),
        "season_enhance_total_lv": state.get("season_enhance_total_lv"),
        "season_enhance_total_lv_inferred": state.get("season_enhance_total_lv_inferred"),
        "season_enhance_choices": dict(state.get("season_enhance_choices", {})),
        "team_total_rank": state.get("team_total_rank"),
        "teammate_ranks": list(state.get("teammate_ranks", [])),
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
        "_crowd_events": list(state.get("_crowd_events") or ()),
    }


def _apply_token_chapter_and_env(state: dict, tok: str, erm: Any) -> bool:
    """提取章节、赛季、经理能量、活跃状态与雪原温度/建筑/雪灯祭/暴风雪环境数据。返回 states_touched。"""
    is_multiline_tok = "\n" in tok
    top_ch_val: Optional[int] = None
    if "chapter_cfg_id" in tok:
        ch_m = _RE_TOP_CHAPTER_CFG_ID.search(tok) if is_multiline_tok else _RE_INLINE_CHAPTER_CFG_ID.search(tok)
        if ch_m:
            top_ch_val = int(ch_m.group(1))
            prev_ch_val = int(state.get("chapter_cfg_id", 5) or 5)
            prev_er_chk = int(state.get("exp_round", 0) or 0)
            new_er_chk = int(erm.group(1)) if erm else prev_er_chk
            if top_ch_val != prev_ch_val or (new_er_chk <= 1 and prev_er_chk >= 5):
                _reset_blizzard_run_fields(state, reset_chapter=False)
                if "states" in tok:
                    state["active_states"] = set()
                    state["state_rounds"] = {}
            state["chapter_cfg_id"] = top_ch_val
            state["_crowd_chapter_confirmed"] = True
            state["_crowd_saw_top_chapter"] = True
            if top_ch_val in BLIZZARD_CHAPTER_IDS and 11004 not in (state.get("supactor_card_to_cfg") or {}).values() and not state.get("whistle_effects"):
                if "11004" not in tok:
                    state["whistle_awake_level"] = 0
                    state["whistle_break_level"] = 0

    if "season_id" in tok:
        s_m = _RE_TOP_SEASON_ID.search(tok) if is_multiline_tok else _RE_INLINE_SEASON_ID.search(tok)
        if s_m:
            state["season_id"] = int(s_m.group(1))

    if "edu_manager" in tok:
        em = _RE_EDU_MANAGER.search(tok)
        if em:
            state["mgr_energy"] = int(em.group(1))
            state["mgr_explosive"] = int(em.group(2))
            raw_max = int(em.group(3))
            state["mgr_max_explosive"] = 99 if raw_max >= 1000 else raw_max

    states_touched = False
    witch_state_touched = False
    if "operating_status" in tok:
        states_touched = True
        active_states = state["active_states"]
        state_rounds = state.setdefault("state_rounds", {})
        for sid_m in _RE_ACTIVE_STATE.finditer(tok):
            op_st, r_num, sid = int(sid_m.group(1)), int(sid_m.group(2)), int(sid_m.group(3))
            if r_num != 0 and op_st in (1, 3):
                active_states.add(sid)
                state_rounds[sid] = r_num
                _crowd_emit_unknown_entity(state, "state", sid)
            else:
                active_states.discard(sid)
                state_rounds.pop(sid, None)
            if sid == BLIZZARD_WITCH_BURST_STATE_ID:
                witch_state_touched = True

    # 开局快照 states 内常驻温度态（如 {round_num = -1, state_id = 9903400}）可能省略 operating_status，一并兼容解析
    if "states" in tok and "state_id" in tok:
        st_body = _extract_lua_table_body(tok, "states")
        if st_body:
            active_states = state["active_states"]
            state_rounds = state.setdefault("state_rounds", {})
            for st_item in _iter_lua_top_tables(st_body):
                if "operating_status" in st_item:
                    continue
                nm = _RE_STATE_NO_OP.search(st_item)
                if nm:
                    states_touched = True
                    r_num, sid = int(nm.group(1)), int(nm.group(2))
                    if r_num != 0:
                        active_states.add(sid)
                        state_rounds[sid] = r_num
                        _crowd_emit_unknown_entity(state, "state", sid)
                    else:
                        active_states.discard(sid)
                        state_rounds.pop(sid, None)
                    if sid == BLIZZARD_WITCH_BURST_STATE_ID:
                        witch_state_touched = True

    if states_touched:
        active_states = state["active_states"]
        state_rounds = state.setdefault("state_rounds", {})
        # 同步雪灯祭 9903300 与建筑等级状态 99102xx / 99103xx / 99104xx
        if witch_state_touched:
            if BLIZZARD_WITCH_BURST_STATE_ID in active_states:
                state["witch_burst"] = True
                state["witch_burst_left_rounds"] = int(state_rounds.get(BLIZZARD_WITCH_BURST_STATE_ID, 0) or 0)
            else:
                state["witch_burst"] = False
                state["witch_burst_left_rounds"] = 0
        for sid in active_states:
            if 9910200 <= sid <= 9910499:
                mk = BLIZZARD_STATE_PREFIX_TO_MAT.get(sid // 100)
                lv = sid % 100
                if mk is not None and lv > 0:
                    _sync_building_level(state, mat_key=mk, level=lv)
        state["temperature_tier"] = get_temperature_tier(state)

    # 提取雪原温度数据 (temperature_data)
    if "temperature_data" in tok:
        td_body = _extract_lua_table_body(tok, "temperature_data")
        if td_body is not None:
            tm_t = _RE_TEMPERATURE.search(td_body)
            if tm_t:
                state["temperature"] = int(tm_t.group(1))
            tm_c = _RE_CHANGE_TEMPERATURE.search(td_body)
            if tm_c:
                state["temperature_change"] = int(tm_c.group(1))
            state["temperature_tier"] = get_temperature_tier(state)

    # 提取雪原营地建筑数据 (building_data: building_level_tbl / max_building_level_tbl / building_consume_tbl / weekdays_activity_material_list)
    if "building_data" in tok:
        bd_body = _extract_lua_table_body(tok, "building_data")
        if bd_body is not None:
            bl_body = _extract_lua_table_body(bd_body, "building_level_tbl")
            if bl_body:
                for kv in _RE_KV_UINT.finditer(bl_body):
                    _sync_building_level(state, build_id=int(kv.group(1)), level=int(kv.group(2)), allow_zero=True)
            mbl_body = _extract_lua_table_body(bd_body, "max_building_level_tbl")
            if mbl_body:
                mbl = state.setdefault("building_max_levels", {})
                for kv in _RE_KV_UINT.finditer(mbl_body):
                    mbl[int(kv.group(1))] = int(kv.group(2))
            bc_body = _extract_lua_table_body(bd_body, "building_consume_tbl")
            if bc_body is not None:
                bc_map: dict = {}
                if "build_id" in bc_body and "level_consume_tbl" in bc_body:
                    bid_matches = list(_RE_BUILD_ID.finditer(bc_body))
                    for idx_m, m_bid in enumerate(bid_matches):
                        bid = int(m_bid.group(1))
                        seg_start = m_bid.end()
                        seg_end = bid_matches[idx_m + 1].start() if (idx_m + 1) < len(bid_matches) else len(bc_body)
                        lct_body = _extract_lua_table_body(bc_body[seg_start:seg_end], "level_consume_tbl")
                        if not lct_body:
                            continue
                        lv_map: dict[int, int] = {}
                        for kv in _RE_KV_UINT.finditer(lct_body):
                            k_lv, v_cost = int(kv.group(1)), int(kv.group(2))
                            if k_lv > 0 and v_cost > 0:
                                lv_map[k_lv] = v_cost
                        if lv_map:
                            bc_map[bid] = lv_map
                if not bc_map:
                    for kv in _RE_KV_UINT.finditer(bc_body):
                        k_lv, v_cost = int(kv.group(1)), int(kv.group(2))
                        if k_lv > 0 and v_cost > 0:
                            bc_map[k_lv] = v_cost
                state["building_consume_tbl"] = bc_map
            wmi_m = re.search(r"\bweekdays_activity_material_index\s*=\s*(\d+)", bd_body)
            if wmi_m:
                state["weekdays_activity_material_index"] = int(wmi_m.group(1))
            wml_body = _extract_lua_table_body(bd_body, "weekdays_activity_material_list")
            if wml_body is not None:
                parsed_wml: list[dict[str, int]] = []
                for sub_m in re.finditer(r"\{([^{}]*)\}", wml_body):
                    sub = sub_m.group(1)
                    id_m = re.search(r"\bid\s*=\s*(\d+)", sub)
                    cnt_m = re.search(r"\bcnt\s*=\s*(\d+)", sub)
                    if id_m:
                        parsed_wml.append({
                            "id": int(id_m.group(1)),
                            "cnt": int(cnt_m.group(1)) if cnt_m else 20,
                        })
                if parsed_wml:
                    state["weekdays_activity_material_list"] = parsed_wml
                else:
                    cleaned_wml = _RE_BRACKET_ASSIGN.sub(" ", wml_body)
                    state["weekdays_activity_material_list"] = [
                        {"id": int(x), "cnt": 20} for x in _RE_UINT_TOKEN.findall(cleaned_wml)
                    ]

    # 提取雪灯祭数据 (witch_data)
    if "witch_data" in tok:
        wd_body = _extract_lua_table_body(tok, "witch_data")
        if wd_body is not None:
            ib_m = _RE_IS_BURST.search(wd_body)
            if ib_m:
                is_b = ib_m.group(1) == "true"
                state["witch_burst"] = is_b
                if not is_b and BLIZZARD_WITCH_BURST_STATE_ID not in state["active_states"]:
                    state["witch_burst_left_rounds"] = 0
            br_body = _extract_lua_table_body(wd_body, "burst_round_tbl")
            if br_body is not None and "..." not in br_body:
                cleaned_br = _RE_BRACKET_ASSIGN.sub(" ", br_body)
                state["witch_burst_rounds"] = [int(x) for x in _RE_UINT_TOKEN.findall(cleaned_br)]

    # 提取暴风雪事件数据 (blizzard_data: auto_select / option_list)
    if "blizzard_data" in tok:
        bz_body = _extract_lua_table_body(tok, "blizzard_data")
        if bz_body is not None:
            bz_state = state.setdefault("blizzard_data", {"auto_select": False, "option_list": []})
            as_m = _RE_AUTO_SELECT.search(bz_body)
            if as_m:
                bz_state["auto_select"] = as_m.group(1) == "true"
            ol_body = _extract_lua_table_body(bz_body, "option_list")
            if ol_body is not None:
                opts: list[dict[str, int]] = []
                for opt_raw in _iter_lua_top_tables(ol_body):
                    im = _RE_TB_SELECT_IDX.search(opt_raw)
                    sm = _RE_BLIZZ_SUC_RATE.search(opt_raw)
                    gm = _RE_BLIZZ_GREAT_RATE.search(opt_raw)
                    if im or sm or gm:
                        opts.append({
                            "index": int(im.group(1)) if im else 0,
                            "suc_rate": int(sm.group(1)) if sm else 0,
                            "great_rate": int(gm.group(1)) if gm else 0,
                        })
                bz_state["option_list"] = opts
    return states_touched


def _apply_token_shop_quest_cards(state: dict, tok: str, erm: Any) -> tuple[bool, Optional[str]]:
    """提取商店累计计数/赠品、心愿任务、训练计数、支援卡熟练度、通用效果、笔记与队伍映射。返回 (has_team_mate_map, init_blk)。"""
    # 提取普通商店累计购买计数 (normal_store_buy_cnt: 4->5 送 0 元 31222；日向巡 1047 每 3 件返 30 金 1:1 同源)
    if "normal_store_buy_cnt" in tok:
        ns_m = _RE_NORMAL_STORE_BUY_CNT.search(tok)
        if ns_m:
            state["normal_store_buy_cnt"] = int(ns_m.group(1))
            state["_saw_normal_store_buy_cnt"] = True

    # 提取买 5 赠送商品增量包 (add_store_item_list)
    if "add_store_item_list" in tok:
        asi_body = _extract_lua_table_body(tok, "add_store_item_list")
        if asi_body is not None:
            added_items = _parse_store_items_data(asi_body)
            state["store_added_items"] = added_items
            if added_items:
                _pend_sb_add = state.get("_crowd_pending_store_buy")
                if isinstance(_pend_sb_add, dict):
                    _pend_sb_add["triggered_gift_item"] = True
                    _dr_add = _pend_sb_add.setdefault("dirty_reasons", [])
                    if "add_store_item_list" not in _dr_add:
                        _dr_add.append("add_store_item_list")
                _crowd_emit_store_shelf(state, added_items, is_add_list=True)
                cur_items = state.setdefault("store_items", [])
                existing_keys = {(int(x.get("id", 0) or 0), int(x.get("price", 0) or 0)) for x in cur_items}
                for ai in added_items:
                    if int(ai.get("num", 0) or 0) > 0 and (ai["id"], ai["price"]) not in existing_keys:
                        cur_items.append(ai)
                        existing_keys.add((ai["id"], ai["price"]))

    # 提取 6 项训练当前设施等级 (focus_levels)、级内次数 (train_counts) 与升下一级步长 (train_up_need_counts)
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
        is_full_supactor_snapshot = len(full_awk_matches) >= 3
        if is_full_supactor_snapshot:
            state["supactor_card_to_cfg"] = {}
            state["has_lamp"] = False
            state["lamp_card_id"] = None
            state["lamp_awake_level"] = 0
            state["lamp_break_level"] = 0
            state["lamp_trammel"] = 0
        c2c = state["supactor_card_to_cfg"]
        s_tram = state["supactor_trammel"]
        found_11004 = False
        for awk_m in full_awk_matches:
            awk_lv, brk_lv, cid, cfg_id = (
                int(awk_m.group(1)),
                int(awk_m.group(2)),
                int(awk_m.group(3)),
                int(awk_m.group(4)),
            )
            c2c[cid] = cfg_id
            _crowd_emit_unknown_entity(state, "equip", cfg_id)
            if cfg_id == 11004:
                found_11004 = True
                state["whistle_awake_level"] = awk_lv
                state["whistle_break_level"] = brk_lv
                s_tram.setdefault(11004, 0)
            elif cfg_id == BLIZZARD_LAMP_CFG_ID:
                state["has_lamp"] = True
                state["lamp_card_id"] = cid
                state["lamp_awake_level"] = awk_lv
                state["lamp_break_level"] = brk_lv
                s_tram.setdefault(BLIZZARD_LAMP_CFG_ID, 0)
        if "cfg_id" in tok:
            for cm_cfg in _RE_SUP_CARD_CFG.finditer(tok):
                cid, cfg_id = int(cm_cfg.group(1)), int(cm_cfg.group(2))
                c2c[cid] = cfg_id
                _crowd_emit_unknown_entity(state, "equip", cfg_id)
                if cfg_id == 11004:
                    found_11004 = True
                    s_tram.setdefault(11004, 0)
                elif cfg_id == BLIZZARD_LAMP_CFG_ID:
                    state["has_lamp"] = True
                    state["lamp_card_id"] = cid
                    s_tram.setdefault(BLIZZARD_LAMP_CFG_ID, 0)
        # 仅在明确检出完整 supactor_dict 无 11004，或明确处于雪原剧本 (ch6/ch7) 且无 11004 时将口哨星级归 0，严保老剧本 ch5 单测零漂移
        if (is_full_supactor_snapshot and not found_11004 and 11004 not in c2c.values()) or (
            is_blizzard_chapter(state) and not found_11004 and 11004 not in c2c.values() and not state.get("whistle_effects")
        ):
            state["whistle_awake_level"] = 0
            state["whistle_break_level"] = 0
        if "trammel" in tok:
            sc_tram = state["supactor_card_trammel"]
            for sm_c in _RE_SUP_TRAMMEL.finditer(tok):
                card_id, tram = int(sm_c.group(1)), int(sm_c.group(2))
                sc_tram[card_id] = tram
                cfg_id = c2c.get(card_id, card_id)
                s_tram[cfg_id] = tram
                if cfg_id == BLIZZARD_LAMP_CFG_ID or (
                    state.get("lamp_card_id") is not None and card_id == int(state["lamp_card_id"])
                ):
                    state["has_lamp"] = True
                    state["lamp_card_id"] = card_id
                    state["lamp_trammel"] = tram
                    s_tram[BLIZZARD_LAMP_CFG_ID] = tram

    # 从 edu_common_effect_info 中反推哨子(11004)与薪火之灯(11010)的 card_id 与词条
    if "edu_common_effect_info" in tok:
        if "1047002" in tok:
            state["_crowd_store_char_eff66_pct"] = max(int(state.get("_crowd_store_char_eff66_pct", 0) or 0), 3)
        if "11004" in tok or "10109" in tok or "10110" in tok or "10111" in tok:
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
        if "11010" in tok:
            for lm_m in _RE_LAMP_EFFECT.finditer(tok):
                src_cid = int(lm_m.group(2))
                state["supactor_card_to_cfg"][src_cid] = BLIZZARD_LAMP_CFG_ID
                state["has_lamp"] = True
                state["lamp_card_id"] = src_cid
                if src_cid in state["supactor_card_trammel"]:
                    lt = max(state.get("lamp_trammel", 0), state["supactor_card_trammel"][src_cid])
                    state["lamp_trammel"] = lt
                    state["supactor_trammel"][BLIZZARD_LAMP_CFG_ID] = lt
                else:
                    state["supactor_trammel"].setdefault(BLIZZARD_LAMP_CFG_ID, 0)
        # 雪原局外强化总等级解码（source_type = 4 的 9957xxx/9958xxx/9959xxx 效果）：
        # 2026-12-26 5 份实机日志（tlv=45/54/72/84/96/110）0 误差实锤：
        # 6 槽属性强化固定编码为 9958001..9958100 (槽30, 1..100)、9958101..9958200 (槽31, 1..100)、
        # 9958201..9958300 (槽32, 1..100)、9958301..9958390 (槽33, 1..90)、9958391..9958480 (槽34, 1..90)、
        # 9958481..9958570 (槽35, 1..90)，6 槽上限之和恰为 570（即强化树满级），求和即精确 total_lv；
        # 同时叠加里程碑节点 9957004(40)/9957062(50)/9957019·20·23(100)/9957039(110) 下界兜底。
        if "source_type = 4" in tok and ("9957" in tok or "9958" in tok or "9959" in tok):
            s4_set = state.setdefault("_blizzard_enhance_s4_eids", set())
            found_s4 = False
            for s4_m in _RE_BLIZZARD_ENHANCE_S4.finditer(tok):
                s4_set.add(int(s4_m.group(1)))
                found_s4 = True
            if found_s4:
                cur_inf = int(state.get("season_enhance_total_lv_inferred") or 0)
                slot_lvs: dict[int, int] = {}
                for eid_s4 in s4_set:
                    if 9958001 <= eid_s4 <= 9958100:
                        slot_lvs[30] = max(slot_lvs.get(30, 0), eid_s4 - 9958000)
                    elif 9958101 <= eid_s4 <= 9958200:
                        slot_lvs[31] = max(slot_lvs.get(31, 0), eid_s4 - 9958100)
                    elif 9958201 <= eid_s4 <= 9958300:
                        slot_lvs[32] = max(slot_lvs.get(32, 0), eid_s4 - 9958200)
                    elif 9958301 <= eid_s4 <= 9958390:
                        slot_lvs[33] = max(slot_lvs.get(33, 0), eid_s4 - 9958300)
                    elif 9958391 <= eid_s4 <= 9958480:
                        slot_lvs[34] = max(slot_lvs.get(34, 0), eid_s4 - 9958390)
                    elif 9958481 <= eid_s4 <= 9958570:
                        slot_lvs[35] = max(slot_lvs.get(35, 0), eid_s4 - 9958480)
                if slot_lvs:
                    cur_inf = max(cur_inf, sum(slot_lvs.values()))
                if 9957036 in s4_set:
                    cur_inf = max(cur_inf, 200)
                if 9957039 in s4_set:
                    cur_inf = max(cur_inf, 110)
                if (9957019 in s4_set) or (9957020 in s4_set) or (9957023 in s4_set):
                    cur_inf = max(cur_inf, 100)
                if 9957062 in s4_set:
                    cur_inf = max(cur_inf, 50)
                if 9957004 in s4_set or len(s4_set) >= 6:
                    cur_inf = max(cur_inf, 40)
                if cur_inf > 0:
                    state["season_enhance_total_lv_inferred"] = cur_inf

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
                if cfg_id_r == BLIZZARD_LAMP_CFG_ID or (
                    state.get("lamp_card_id") is not None and cid_r == int(state["lamp_card_id"])
                ):
                    state["lamp_trammel"] = max(int(state.get("lamp_trammel", 0) or 0), int(s_tram.get(BLIZZARD_LAMP_CFG_ID, 0) or 0))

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

    # 提取 edu_team_info 顶层全队战力 rank（= 主角 rank + 4 名队友 rank 精确之和）与 4 名队友各自 rank，
    # 严格防折叠包 edu_team_info = {...} / team_mate_map = {...} 或局部增量包闪零覆盖！
    if "edu_team_info" in tok and "edu_team_info = {...}" not in tok:
        ti_m = _RE_EDU_TEAM_INFO_START.search(tok)
        if ti_m:
            ti_start = ti_m.end()
            ti_end = tok.find("\n  }", ti_start)
            ti_blk = tok[ti_start:ti_end] if ti_end != -1 else tok[ti_start:]
            if "team_mate_map" in ti_blk:
                ti_head = ti_blk.split("team_mate_map", 1)[0]
            else:
                ti_head = ti_blk
            if "{...}" not in ti_head:
                tr_m = _RE_RANK.search(ti_head)
                if tr_m:
                    tr_val = int(tr_m.group(1))
                    if tr_val > 0:
                        state["team_total_rank"] = tr_val

    # 提取 4 名陪练队友的角色 ID 与各自天赋/心结等级 (team_mate_map)
    has_team_mate_map = "team_mate_map" in tok
    if has_team_mate_map and "team_mate_map = {}" not in tok and "team_mate_map = {...}" not in tok:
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
                # 仅在完整 4 人包中增量更新队友 rank 列表（跳过含折叠符或人数不全的局部包）
                if "{...}" not in tm_blk and "rank" in tm_blk:
                    tm_ranks: list[int] = []
                    for chunk in _RE_TEAM_MATE_ENTRY_SPLIT.split(tm_blk):
                        if "cfg_id" not in chunk or "rank" not in chunk:
                            continue
                        rm_c = _RE_RANK.search(chunk)
                        if rm_c:
                            rv = int(rm_c.group(1))
                            if rv > 0:
                                tm_ranks.append(rv)
                    if len(tm_ranks) == 4:
                        state["teammate_ranks"] = tm_ranks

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

    # 实机同步识别扭蛋流与商店流全员 1★/2★ 心结 (<cid>001/<cid>011、 <cid>002/<cid>012/<cid>022) 与核心天赋 Lv1..7：
    # 2026-12-11 12_10 + Issue #27 + 2026-12-26 商店流实机日志交叉验证（source_type = 3 角色效果源精确绑定）。
    if "effect_cfg_id" in tok and "source_type = 3" in tok:
        for eff_m in _RE_CHAR_EFFECT_SRC3.finditer(tok):
            ecid = int(eff_m.group(1))
            src_cid = int(eff_m.group(2))
            if src_cid not in _EFFECT_SRC3_WATCH_CIDS:
                continue
            tmap_g = state["char_talents"].setdefault(src_cid, {})
            if ecid in (src_cid * 1000 + 2, src_cid * 1000 + 12, src_cid * 1000 + 22):
                tmap_g[src_cid * 10 + 1] = 1
                tmap_g[src_cid * 10 + 2] = 1
            elif ecid in (src_cid * 1000 + 1, src_cid * 1000 + 11):
                tmap_g[src_cid * 10 + 1] = 1
            elif src_cid in _GACHA_EFFECT_STAR_CIDS:
                lv_pair = _GACHA_CORE_EFFECT_TO_LV.get(ecid)
                if lv_pair is not None and lv_pair[0] == src_cid:
                    core_tid = src_cid * 100 + 1
                    tmap_g[core_tid] = max(int(tmap_g.get(core_tid, 0) or 0), lv_pair[1])
            else:
                lv_pair = _STORE_CORE_EFFECT_TO_LV.get(ecid)
                if lv_pair is not None and lv_pair[0] == src_cid:
                    core_tid = src_cid * 100 + 1
                    tmap_g[core_tid] = max(int(tmap_g.get(core_tid, 0) or 0), lv_pair[1])

    if "train_with_team_cnt" in tok:
        twm = _RE_TRAIN_WITH_TEAM.search(tok)
        if twm:
            state["train_with_team_cnt"] = int(twm.group(1))
    return has_team_mate_map, init_blk


def _apply_token_stamina_round_match(state: dict, tok: str, erm: Any) -> tuple[int, int]:
    """提取精力/上限、日程回合、剩余回合、已购扭蛋、货币与回合类型。返回 (prev_exp_r_for_reset, gold_spent_in_tok)。"""
    # 匹配独立 ps 更新（如 {ps = 120} 或多行块顶层 2 空格缩进的 ps = 65），排除 train_cmds 内部的 6 空格 ps = 4
    if "\n  ps" in tok or "{ps" in tok or "{ ps" in tok or tok.startswith("  ps"):
        psm = _RE_PS.search(tok)
        if psm:
            val_str = psm.group(1) or psm.group(2)
            state["ps"] = int(val_str)
            state["_crowd_seen_ps"] = True
    elif "ps" in tok and "{" in tok:
        psm = _RE_PS.search(tok)
        if psm:
            val_str = psm.group(1) or psm.group(2)
            state["ps"] = int(val_str)
            state["_crowd_seen_ps"] = True

    if "ps_max" in tok:
        psmax_m = _RE_PS_MAX.search(tok)
        if psmax_m:
            pm_val = int(psmax_m.group(1))
            if 50 <= pm_val <= 300:
                state["ps_max"] = pm_val
                state["_ps_max_confirmed"] = True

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
            state["gasha_group_refresh_cnt"] = None
            state["gasha_refresh_price"] = 0
            state["gasha_refreshed_in_session"] = False
            state["waka_refresh_used_weeks"] = set()
            state["_gasha_bought_in_session"] = False
            state["_gasha_pending_grew"] = False
            state["_tb_effect_buf_active"] = False
            state["_tb_effect_is_finish"] = None
            state["_tb_switch_seen_after_buy"] = False
            state["weekday_outing"] = False
            if "blizzard_data" not in tok:
                state["blizzard_data"] = {"auto_select": False, "option_list": []}
            if "train_data" not in tok:
                state["train_common_effects"] = []
            state["fired_70"] = False
            state["fired_71"] = False
            state["lamp_fired_events"] = set()
            state["minigame_play_cnt"] = 0
            state["store_spent_gold"] = 0
            state["_store_gold_credit"] = 0
            state["store_feature_open"] = False
            state["arashiyama_max_obs_restock_pct"] = 0
        state["exp_round"] = exp_r_new
        if prev_exp_r > 0 and exp_r_new != prev_exp_r:
            # 真正跨回合推进时先无条件清掉上一回合残留的出行与连抽状态（若本包携带新回合出行数据，后文 _apply_token_store_bldg_teambuilding 会立刻重新写入；
            # 严禁用裸子串 `"team_building_list" not in tok` 跳过清理，否则同包 `pending_team_building_list = {}` 会令上回合扭蛋池泄漏进下一天！）
            state["weekend_selections"] = {}
            state["weekend_teammates"] = {}
            state["weekend_special"] = {}
            state["gashapon_list"] = []
            state["minigame_list"] = []
            state["gasha_is_continue"] = False
            state["gasha_select_cnt"] = 0
            state["gasha_is_special"] = False
            state["gasha_pool_stale"] = False
            state["gasha_pending_cnt"] = 0
            state["gasha_refresh_cnt"] = 0
            state["gasha_refresh_price"] = 0
            state["gasha_refreshed_in_session"] = False
            # 严禁把已知的 gasha_group_refresh_cnt = 0 抹回 None；仅在跨入 W2/W3/W5 新补发周时放开等待新包刷新
            _prev_wk_rf = (prev_exp_r - 1) // 7 + 1
            _new_wk_rf = (exp_r_new - 1) // 7 + 1
            if (
                _new_wk_rf > _prev_wk_rf
                and state.get("gasha_group_refresh_cnt") == 0
                and any(_prev_wk_rf < rw <= _new_wk_rf for rw in (2, 3, 5))
            ):
                state["gasha_group_refresh_cnt"] = None
            state["_gasha_bought_in_session"] = False
            state["_gasha_pending_grew"] = False
            state["_tb_effect_buf_active"] = False
            state["_tb_effect_is_finish"] = None
            state["_tb_switch_seen_after_buy"] = False
            state["weekday_outing"] = False
            if "blizzard_data" not in tok:
                state["blizzard_data"] = {"auto_select": False, "option_list": []}
            if "train_data" not in tok:
                state["train_common_effects"] = []
        if exp_r_new >= 49:
            # 毕业决赛日 (R49)：强制清除末周周六(R48，含百目鬼周六加训)残留的周末出行状态
            state["weekend_day"] = 0
            state["weekend_train"] = False
            state["weekend_train_cmds"] = []
            state["weekend_map_open"] = False
            state["travel_sub_scene"] = ""
            state["_blz_wk_map_bgm_pending"] = False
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
            _pend_gb_ptb = state.get("_crowd_pending_gasha_buy")
            if isinstance(_pend_gb_ptb, dict) and p_ids:
                if len(p_ids) > 1:
                    _pend_gb_ptb["lock_folded_multi"] = True
                    _dr_gb = _pend_gb_ptb.setdefault("dirty_reasons", [])
                    if "multi_pending_gasha" not in _dr_gb:
                        _dr_gb.append("multi_pending_gasha")
                else:
                    auth_cid = int(p_ids[0])
                    if int(_pend_gb_ptb.get("cfg_id", 0) or 0) <= 0:
                        _pend_gb_ptb["cfg_id"] = auth_cid
                    elif int(_pend_gb_ptb["cfg_id"]) != auth_cid:
                        _pend_gb_ptb["cfg_id"] = auth_cid
                        _dr_gb = _pend_gb_ptb.setdefault("dirty_reasons", [])
                        if "cfg_id_pool_mismatch" not in _dr_gb:
                            _dr_gb.append("cfg_id_pool_mismatch")
            if any(
                pid in (82, 1082, 11082) or (is_blizzard_chapter(state) and pid in BLIZZARD_NOTE_EGG_CFG_IDS)
                for pid in p_ids
            ):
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

    # 提取当前持有金币 (key=1) 与雪原建筑材料 (key=21 营舍 / 22 餐车 / 23 球场)
    # 严禁仅凭 state["store_open"] 误将抽扭蛋/小游戏扣金记为商店消费；
    # 严禁因 sc_refresh_education 空刷新包或 cs_buy_edu_item 仅含 key=1 局部包而将未出现的 21/22/23 建筑材料覆盖闪零！
    prev_gold_tok = int(state.get("gold", 0) or 0)
    gold_spent_in_tok = 0
    if "currency_list" in tok:
        cl_body = _extract_lua_table_body(tok, "currency_list")
        parsed_curr: dict[int, int] = {}
        if cl_body is not None:
            for km in _RE_KV_UINT.finditer(cl_body):
                parsed_curr[int(km.group(1))] = int(km.group(2))
        else:
            cm = _RE_CURRENCY.search(tok)
            if cm:
                parsed_curr[1] = int(cm.group(1))
        if 1 in parsed_curr:
            new_gold_tok = parsed_curr[1]
            state["gold"] = new_gold_tok
            store_view_open = _ui_views_has(
                state.get("active_ui_views") or set(),
                "edu_store_view",
                "edu_chapter_blizzard_store_view",
            )
            if new_gold_tok < prev_gold_tok and (store_view_open or "cs_buy_edu_item" in tok):
                gold_spent_in_tok = prev_gold_tok - new_gold_tok
                state["store_spent_gold"] = int(state.get("store_spent_gold", 0) or 0) + gold_spent_in_tok
                state["_store_gold_credit"] = int(state.get("_store_gold_credit", 0) or 0) + gold_spent_in_tok
        mats = state.setdefault("building_materials", {21: 0, 22: 0, 23: 0})
        for mk in (21, 22, 23):
            if mk in parsed_curr:
                mats[mk] = parsed_curr[mk]
    if "解锁育成货币" in tok:
        apply_unlock_edu_currency_line(state, tok)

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
                    state["weekend_selections"] = {}
                    state["weekend_teammates"] = {}
                    state["weekend_special"] = {}
                    state["gashapon_list"] = []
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
                    if prev_rt_val == 2:
                        state["weekend_map_open"] = False
                        state["travel_sub_scene"] = ""
                        state["_blz_wk_map_bgm_pending"] = False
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
    return prev_exp_r_for_reset, gold_spent_in_tok


def _apply_token_store_bldg_teambuilding(
    state: dict,
    tok: str,
    erm: Any,
    prev_exp_r_for_reset: int,
    gold_spent_in_tok: int,
) -> None:
    """提取商店货架、周末队友与建筑、扭蛋池、周末加训、已学技能与电玩小游戏数据。"""
    # 提取商店货架商品、岚山补货记录、商店 PPA 与开启状态 (edu_store_info，括号平衡顺序无关解析，兼容白神 0 金免费商品 edu_item_price = {})
    inv_spent_in_tok = 0
    if "edu_store_info" in tok:
        store_scope = _extract_lua_table_body(tok, "edu_store_info") or tok
        op_m = _RE_STORE_OPEN.search(store_scope)
        if op_m:
            feat_open = op_m.group(1) == "true"
            state["store_feature_open"] = feat_open
            if not feat_open:
                state["store_open"] = False
                state["_store_gold_credit"] = 0
                state["last_store_buy_item_id"] = 0
        cb_m = _RE_STORE_CUR_BUY_CNT.search(store_scope)
        if cb_m:
            state["store_cur_buy_cnt"] = int(cb_m.group(1))
        restock_delta_iid = 0
        if "item_restock_tbl" in store_scope:
            ir_body = _extract_lua_table_body(store_scope, "item_restock_tbl")
            if ir_body is not None:
                prev_ir = state.get("item_restock_tbl") or {}
                ir_map: dict[int, int] = {}
                for km in _RE_KV_UINT.finditer(ir_body):
                    ir_map[int(km.group(1))] = int(km.group(2))
                state["item_restock_tbl"] = ir_map
                if not ir_map and prev_ir:
                    state["last_store_buy_item_id"] = 0
                else:
                    inc_iids = [
                        (iid_k, cnt_v - int(prev_ir.get(iid_k, 0) or 0))
                        for iid_k, cnt_v in ir_map.items()
                        if cnt_v > int(prev_ir.get(iid_k, 0) or 0)
                    ]
                    if inc_iids:
                        inc_iids.sort(key=lambda pair: (-pair[1], pair[0]))
                        restock_delta_iid = int(inc_iids[0][0])
                        state["last_store_buy_item_id"] = restock_delta_iid
        if "property_percent_add" in store_scope:
            sppa_body = _extract_lua_table_body(store_scope, "property_percent_add")
            if sppa_body is not None:
                sppa_map: dict[int, int] = {}
                for km in _RE_KV_SIGNED.finditer(sppa_body):
                    sppa_map[int(km.group(1))] = int(km.group(2))
                state["store_ppa"] = sppa_map
        if "items_data" in store_scope:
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
                        store_items.append({
                            "id": iid,
                            "num": inum,
                            "price": iprice,
                            "orig_price": None,
                            "frozen": False,
                            "restock_effect_pct": 0,
                            "currency_tbl": {},
                        })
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
                        dec_iids: set[int] = set()
                        for (k_iid, k_price), old_cnt in prev_map.items():
                            new_cnt = new_map.get((k_iid, k_price), 0)
                            if old_cnt > new_cnt:
                                dec_iids.add(int(k_iid))
                                if k_price > 0:
                                    inv_spent_in_tok += (old_cnt - new_cnt) * k_price
                        if not restock_delta_iid and len(dec_iids) == 1:
                            state["last_store_buy_item_id"] = next(iter(dec_iids))
                        if inv_spent_in_tok > 0:
                            credit = int(state.get("_store_gold_credit", 0) or 0)
                            used_credit = min(inv_spent_in_tok, credit)
                            state["_store_gold_credit"] = credit - used_credit
                            extra_inv_spent = inv_spent_in_tok - used_credit
                            if extra_inv_spent > 0:
                                state["store_spent_gold"] = int(state.get("store_spent_gold", 0) or 0) + extra_inv_spent
                    else:
                        state["_store_gold_credit"] = 0
                        # 跨期刷店兜底：若本次换货包未显式携带 item_restock_tbl，且确属大换血刷店
                        # （排除同店内仅新上架买5/15/30/60 补给箱 31222/31223/31224/31226 或强化Ⅰ档 31227/31228/31229/31231 的情况），清空旧期补货计数防残留
                        if "item_restock_tbl" not in store_scope:
                            _gift_ids = _CROWD_GIFT_BOX_ITEM_IDS
                            _removed_cnt = len(prev_ids - new_ids)
                            _added_non_gift_cnt = len((new_ids - prev_ids) - _gift_ids)
                            if _removed_cnt >= 2 and _added_non_gift_cnt >= 2:
                                state["item_restock_tbl"] = {}
                                state["store_cur_buy_cnt"] = 0
                                state["last_store_buy_item_id"] = 0
                state["store_items"] = store_items
                state["store_added_items"] = []
                if store_items:
                    _obs_restock_pct = max(
                        (max(0, int(x.get("restock_effect_pct", 0) or 0)) for x in store_items if isinstance(x, dict)),
                        default=0,
                    )
                    if _obs_restock_pct > int(state.get("arashiyama_max_obs_restock_pct", 0) or 0):
                        state["arashiyama_max_obs_restock_pct"] = _obs_restock_pct
                    _is_blz_sh = is_blizzard_chapter(state)
                    _static_sh = BLIZZARD_STORE_ITEM_CATALOG if _is_blz_sh else STORE_ITEM_CATALOG
                    _has_unk_sh = any(int(x.get("id", 0) or 0) not in _static_sh for x in store_items)
                    if (not prev_items) or (not is_same_store_buy) or _has_unk_sh:
                        _crowd_emit_store_shelf(state, store_items)
        # 完整 edu_store_info 已落地：解除原地连买（keep_store_open=true）的货架同步等待锁，立即以最新货架显屏
        state["_store_keep_open_sync_ts"] = 0.0

    # 老剧本等未下发 normal_store_buy_cnt 时，在客户端发起 cs_buy_edu_item 请求时兜底累加购买件数（供日向巡 1047 返现追踪；一旦见过服务端 normal_store_buy_cnt 则完全以服务端权威值为准防双计）
    if "request_call:" in tok and "cs_buy_edu_item" in tok and not state.get("_saw_normal_store_buy_cnt", False):
        m_bnum_fb = re.search(r"buy_num\s*=\s*(\d+)", tok)
        buy_n_fb = max(1, int(m_bnum_fb.group(1))) if m_bnum_fb else 1
        state["normal_store_buy_cnt"] = int(state.get("normal_store_buy_cnt", 0) or 0) + buy_n_fb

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

    # 提取周末队友驻留分布 (weekend_teammate_activity，括号平衡兼容不同字段顺位；雪原过滤老东部幽灵选项 6/13/14/19/20)
    if "weekend_teammate_activity" in tok:
        if "weekend_teammate_activity = {}" in tok:
            state["weekend_teammates"] = {}
        else:
            wt_body = _extract_lua_table_body(tok, "weekend_teammate_activity")
            if wt_body is None:
                wt_m = _RE_WK_TEAMMATE_ACT.search(tok)
                wt_body = wt_m.group(1) if wt_m else None
            if wt_body is not None:
                w_mates = {}
                for item_raw in _iter_lua_top_tables(wt_body):
                    sm = _RE_SEL_CFG_ID.search(item_raw)
                    if not sm:
                        continue
                    sel_id = int(sm.group(1))
                    tdl = _extract_lua_table_body(item_raw, "teammate_data_list") or item_raw
                    cnt = len(_RE_TEAMMATE_CFG_ID.findall(tdl))
                    if cnt > 0:
                        w_mates[sel_id] = cnt
                if not w_mates:
                    for blk in _RE_WK_TEAMMATE_BLK.finditer(wt_body):
                        sel_id = int(blk.group(1))
                        cnt = len(_RE_TEAMMATE_CFG_ID.findall(blk.group(2)))
                        if cnt > 0:
                            w_mates[sel_id] = cnt
                if is_blizzard_chapter(state):
                    w_mates = {k: v for k, v in w_mates.items() if k in BLIZZARD_WEEKEND_SELECTION_IDS}
                state["weekend_teammates"] = w_mates

    # 优先解析服务端权威平日出行开关 weekdays_activity，避免被同包建筑/扭蛋残留反向覆盖
    wa_explicit: Optional[bool] = None
    if "weekdays_activity" in tok:
        wa_m = _RE_WEEKDAYS_ACTIVITY.search(tok)
        if wa_m:
            wa_explicit = wa_m.group(1) == "true"
            state["weekday_outing"] = wa_explicit
            if (
                wa_explicit is False
                and int(state.get("round_type", 1) or 1) == 1
                and not is_special_event_gasha_pool(state.get("gashapon_list"))
            ):
                state["gashapon_list"] = []
                state["weekend_selections"] = {}
                state["minigame_list"] = []

    # 提取周末建筑分支详情 (building_selection_list，括号平衡解析，兼容雪原 101..106 与实时 work_data 打工底薪)
    if _RE_HAS_BLDG_SEL_LIST.search(tok):
        bs_body = _extract_lua_table_body(tok, "building_selection_list")
        if bs_body is None:
            bs_m = _RE_BLDG_SEL_LIST.search(tok)
            bs_body = bs_m.group(1) if bs_m else None
        if bs_body is not None:
            bs_stripped = bs_body.strip()
            if not bs_stripped:
                state["weekend_selections"] = {}
            elif bs_stripped != "...":
                if not _RE_HAS_TEAM_BLDG_LIST.search(tok):
                    state["gashapon_list"] = []
                if "edu_mini_games_state_data" not in tok:
                    state["minigame_list"] = []
                sels = {}
                work_salaries = state.setdefault("work_base_salaries", {})
                for item_raw in _iter_lua_top_tables(bs_body):
                    sid_m = _RE_SEL_ID.search(item_raw)
                    st_m = _RE_SEL_STATUS.search(item_raw)
                    if not sid_m or not st_m:
                        continue
                    sel_id = int(sid_m.group(1))
                    status = int(st_m.group(1))
                    ps_m = _RE_SEL_CONSUME_PS.search(item_raw)
                    ps_cost = int(ps_m.group(1)) if ps_m else 0
                    w_raw = _extract_lua_table_body(item_raw, "work_data") or ""
                    base_gold = 0
                    tips_gold = 0
                    w_lvl = 1
                    w_cnt = 0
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
                    if "work_cnt" in w_raw:
                        cm_w = _RE_WORK_CNT.search(w_raw)
                        if cm_w:
                            w_cnt = int(cm_w.group(1))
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
                            "work_cnt": w_cnt,
                        }
                        if base_gold > 0:
                            work_salaries[sel_id] = {
                                "base_gold": base_gold,
                                "tips_gold": tips_gold,
                                "total_gold": base_gold + tips_gold,
                                "work_level": w_lvl,
                                "work_cnt": w_cnt,
                                "ps_cost": ps_cost,
                            }
                state["weekend_selections"] = sels
                if (
                    wa_explicit is not False
                    and int(state.get("round_type", 1) or 1) == 1
                    and any(
                        int(k) in (1, 2, 3, 5, 6, 13, 14, 17, 19, 20, 102, 103, 104, 105, 106) for k in sels
                    )
                ):
                    state["weekday_outing"] = True

    if "edu_activity_data" in tok:
        ead_body = _extract_lua_table_body(tok, "edu_activity_data")
        if ead_body is not None:
            sm_ead = _RE_SEL_CFG_ID.search(ead_body)
            am_ead = _RE_SPECIAL_ACT_ID.search(ead_body)
            if sm_ead and am_ead:
                state["weekend_special"] = {
                    "sel_id": int(sm_ead.group(1)),
                    "act_id": int(am_ead.group(1)),
                }
            else:
                state["weekend_special"] = {}
        else:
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
    tb_match = _RE_HAS_TEAM_BLDG_LIST.search(tok)
    if "edu_team_building_data" in tok or tb_match:
        tb_scope = _extract_lua_table_body(tok, "edu_team_building_data")
        if tb_scope is None and tb_match:
            # 兼容精简测试桩（无外层 edu_team_building_data 包裹，截取 team_building_list 之后段落避免串入商店 weight_distribution）
            tb_scope = tok[tb_match.start():]
        if tb_scope:
            if "property_percent_add" in tb_scope:
                gppa_body = _extract_lua_table_body(tb_scope, "property_percent_add")
                if gppa_body is not None:
                    gppa_map: dict[int, int] = {}
                    for km in _RE_KV_SIGNED.finditer(gppa_body):
                        gppa_map[int(km.group(1))] = int(km.group(2))
                    state["gasha_ppa"] = gppa_map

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
            grc_m = _RE_GASHA_GROUP_REFRESH_CNT.search(tb_scope)
            if grc_m:
                new_grc = int(grc_m.group(1))
                prev_grc = state.get("gasha_group_refresh_cnt")
                if prev_grc is not None and int(prev_grc) > new_grc:
                    state["gasha_refreshed_in_session"] = True
                    cur_wk_gr = min(7, max(1, (infer_exp_round(state) - 1) // 7 + 1))
                    state.setdefault("waka_refresh_used_weeks", set()).add(cur_wk_gr)
                state["gasha_group_refresh_cnt"] = new_grc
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

            if _RE_HAS_TEAM_BLDG_LIST.search(tb_scope):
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
                        state["_blizzard_gasha_ocr_pending"] = False
                        if g_list != prev_g_list:
                            _crowd_emit_gasha_pool(state, g_list)
                        _blz_learned = state.get("blizzard_gasha_learned_map") if isinstance(state.get("blizzard_gasha_learned_map"), dict) else {}
                        if any(
                            int(item.get("cfg_id", 0) or 0) in (82, 1082, 11082)
                            or (
                                is_blizzard_chapter(state)
                                and (
                                    resolve_blizzard_gashapon_base_and_tier(
                                        int(item.get("cfg_id", 0) or 0),
                                        trans_id_list=item.get("trans_id_list"),
                                    )[0] == 82
                                    or (
                                        isinstance(_blz_learned.get(int(item.get("cfg_id", 0) or 0)), dict)
                                        and int(_blz_learned[int(item.get("cfg_id", 0) or 0)].get("base_cfg_id", 0) or 0) == 82
                                    )
                                )
                            )
                            for item in g_list
                        ):
                            state["note_egg_seen"] = True
                        if (
                            wa_explicit is not False
                            and int(state.get("round_type", 1) or 1) == 1
                            and any(is_normal_gasha_cfg_id(item.get("cfg_id", 0)) for item in g_list)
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
                                    or _ui_views_has(
                                        state.get("active_ui_views") or set(),
                                        "edu_item_select_view",
                                        "edu_chapter_blizzard_item_select_view",
                                    )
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
                    elif not tb_list_body.strip():
                        state["gashapon_list"] = []

    # 提取 train_data.common_effect_list（如周六加训/雪原特殊训练触发的通用效果；新 train_cmds 无该键时自动归空防跨回合残留）
    if "train_data" in tok:
        td_scope = _extract_lua_table_body(tok, "train_data")
        if td_scope is not None and ("common_effect_list" in td_scope or "train_cmds" in td_scope):
            state["train_common_effects"] = parse_train_common_effects(tok)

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
        state["_blz_wk_map_bgm_pending"] = False

    # 提取周末 3号/11号建筑·电玩小游戏三选一池与小游戏 PPA (edu_mini_game_data -> property_percent_add / games_list)
    if "edu_mini_game_data" in tok or ("edu_mini_games_state_data" in tok and "games_list" in tok):
        mg_parent = _extract_lua_table_body(tok, "edu_mini_game_data")
        if mg_parent is not None and "property_percent_add" in mg_parent:
            mppa_body = _extract_lua_table_body(mg_parent, "property_percent_add")
            if mppa_body is not None:
                mppa_map: dict[int, int] = {}
                for km in _RE_KV_SIGNED.finditer(mppa_body):
                    mppa_map[int(km.group(1))] = int(km.group(2))
                state["minigame_ppa"] = mppa_map
        mg_scope = mg_parent if mg_parent is not None else tok
        if "games_list" in mg_scope:
            gl_body = _extract_lua_table_body(mg_scope, "games_list")
            m_list = []
            if gl_body is not None:
                idx_i = 0
                for g_raw in _iter_lua_top_tables(gl_body):
                    gm = _RE_GAME_CFG_ID.search(g_raw)
                    if not gm:
                        continue
                    idx_i += 1
                    gid = int(gm.group(1))
                    pm = _RE_PRICE_VAL.search(g_raw)
                    price = int(pm.group(1)) if pm else 0
                    mates_body = _extract_lua_table_body(g_raw, "teammate_data_list") or ""
                    mates = len(_RE_TEAMMATE_CFG_ID.findall(mates_body))
                    m_list.append({"idx": idx_i, "game_id": gid, "price": price, "mates": mates})
            if not m_list:
                mg_m = _RE_GAMES_LIST.search(mg_scope)
                if mg_m:
                    for idx_i, mm_g in enumerate(_RE_GAME_ITEM.finditer(mg_m.group(1)), 1):
                        gid = int(mm_g.group(1))
                        price = int(mm_g.group(2))
                        mates = len(_RE_TEAMMATE_CFG_ID.findall(mm_g.group(3)))
                        m_list.append({"idx": idx_i, "game_id": gid, "price": price, "mates": mates})
            if m_list:
                state["minigame_list"] = m_list


def _capture_wish_task_state_snap(state: dict) -> dict[str, Any]:
    """捕获用于 edu_target_task 归因差分与达标奖励捕获的轻量纯数字快照。"""
    t_counts = state.get("train_counts") or {}
    train_sum = sum(int(v or 0) for v in t_counts.values())
    return {
        "gold": int(state.get("gold", 0) or 0),
        "ps": int(state.get("ps", 0) or 0),
        "props": {int(k): int(v) for k, v in (state.get("props") or {}).items()},
        "prop_max": {int(k): int(v) for k, v in (state.get("prop_max") or {}).items()},
        "states": set(state.get("active_states") or ()),
        "train_sum": train_sum,
        "shop_cnt": int(state.get("normal_store_buy_cnt", 0) or 0),
        "gasha_cnt": int(state.get("gasha_select_cnt", 0) or 0),
        "team_cnt": int(state.get("train_with_team_cnt", 0) or 0),
        "exp_round": infer_exp_round(state),
    }


def _parse_wish_task_entries(tok: str) -> list[tuple[int, int, int, int]]:
    """
    通用解析 edu_target_task.task_list 全部条目，返回 [(task_cfg_id, task_progress, left_round, task_status), ...]。
    兼容子表内字段任意顺序与紧凑单行格式；空 task_list 返回 []。
    """
    if _RE_EMPTY_TASK_LIST.search(tok):
        tl_body_chk = _extract_lua_table_body(tok, "task_list")
        if tl_body_chk is None or not tl_body_chk.strip():
            return []
    entries: list[tuple[int, int, int, int]] = []
    seen_ids: set[int] = set()
    tl_body = _extract_lua_table_body(tok, "task_list")
    if tl_body is not None:
        for sub_tbl in _iter_lua_top_tables(tl_body):
            m_id = _RE_TASK_CFG_ID.search(sub_tbl)
            m_st = _RE_TASK_STATUS.search(sub_tbl)
            if not (m_id and m_st):
                continue
            tid = int(m_id.group(1))
            if tid <= 0 or tid in seen_ids:
                continue
            m_prog = _RE_TASK_PROGRESS.search(sub_tbl)
            m_lr = _RE_TASK_LEFT_ROUND.search(sub_tbl)
            tprog = int(m_prog.group(1)) if m_prog else 0
            lr = int(m_lr.group(1)) if m_lr else 0
            tst = int(m_st.group(1))
            entries.append((tid, tprog, lr, tst))
            seen_ids.add(tid)
    if not entries:
        for m in _RE_GOLD_TASK.finditer(tok):
            lr, tid, tprog, tst = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
            if tid > 0 and tid not in seen_ids:
                entries.append((tid, tprog, lr, tst))
                seen_ids.add(tid)
    return entries


def _infer_wish_task_attribution(
    tprog: int,
    d_prog: int,
    base_snap: dict[str, Any],
    after_snap: dict[str, Any],
    *,
    is_first_obs: bool = False,
) -> tuple[str, int]:
    """基于任务进度与金币/六维属性/训练/商店/扭蛋/队友计数差分，纯数字推断 (inferred_kind, inferred_stat_id)。"""
    gold_after = int(after_snap.get("gold", 0) or 0)
    d_gold = gold_after - int(base_snap.get("gold", 0) or 0)
    # 1) gold_hold 特征：进度实时等于当前持有金币且同步增减（尤其随消费回落）
    if tprog == gold_after and (
        (d_prog != 0 and d_prog == d_gold)
        or (d_prog < 0 and d_gold < 0)
        or (is_first_obs and gold_after > 0)
    ):
        return "gold_hold", 0

    if d_prog <= 0:
        return "unknown", 0

    # 2) 单项/总属性累积 (stat_gain)
    props_b = base_snap.get("props") or {}
    props_a = after_snap.get("props") or {}
    pos_prop_deltas = {
        k: (int(props_a.get(k, 0)) - int(props_b.get(k, 0)))
        for k in range(101, 107)
        if (int(props_a.get(k, 0)) - int(props_b.get(k, 0))) > 0
    }
    exact_stats = [k for k, dv in pos_prop_deltas.items() if dv == d_prog]
    if len(exact_stats) == 1:
        return "stat_gain", exact_stats[0]
    if pos_prop_deltas and sum(pos_prop_deltas.values()) == d_prog:
        return "stat_gain", 0

    # 3) 商店 / 扭蛋 / 队友 / 训练次数
    d_shop = int(after_snap.get("shop_cnt", 0) or 0) - int(base_snap.get("shop_cnt", 0) or 0)
    if d_shop > 0 and d_prog == d_shop:
        return "shop_buy", 0
    d_gasha = int(after_snap.get("gasha_cnt", 0) or 0) - int(base_snap.get("gasha_cnt", 0) or 0)
    if d_gasha > 0 and d_prog == d_gasha:
        return "gasha_buy", 0
    d_team = int(after_snap.get("team_cnt", 0) or 0) - int(base_snap.get("team_cnt", 0) or 0)
    if d_team > 0 and d_prog == d_team:
        return "teammate_count", 0
    d_train = int(after_snap.get("train_sum", 0) or 0) - int(base_snap.get("train_sum", 0) or 0)
    if d_train > 0 and d_prog == d_train:
        return "train_count", 0

    return "unknown", 0


def _apply_token_wish_tasks(state: dict, tok: str, pre_snap: dict[str, Any]) -> None:
    """
    通用解析 edu_target_task.task_list 全部条目：
    1. 将全部 status==1 且 left_round>0 的活跃心愿写入 state['active_wish_tasks']（动态推导 deadline_round）；
    2. 凡命中 kind=='gold_hold' 且有 target 的活跃任务，向下兼容投影至 state['active_gold_task']（未知任务绝不锁金币）；
    3. 对未收录的未知 task_cfg_id，执行进度归因差分与 status 1->2/3 达标临界捕获并上报纯数字 wish_task_obs。
    """
    entries = _parse_wish_task_entries(tok)
    after_snap = _capture_wish_task_state_snap(state)
    exp_r_now = int(after_snap["exp_round"])
    snaps: dict[int, dict[str, Any]] = state.setdefault("_wish_task_snapshots", {})

    active_list: list[dict[str, Any]] = []
    projected_gold_task: Optional[dict[str, Any]] = None

    for tid, tprog, lr, tst in entries:
        spec = lookup_wish_task_spec(tid)
        prev_rec = snaps.get(tid)
        # 实机协议双语义兼容推导 deadline_round：
        # 1) 逐回合递减型（如 117：999->998->997）：lr < prev_lr 时实时按 exp_r + lr 推导；
        # 2) 初始期限锁死不递减型（如龙宫寺 116：R03~R31 恒报 left_round=28）：lr == prev_lr 且回合推进时锁定首见 deadline_round，
        #    防止 R30 错算成 30+28=58 导致留金护栏与前夜清仓失效！
        if 0 < lr < 900:
            prev_raw_lr = int(prev_rec.get("raw_left_round", prev_rec.get("left_round", -1))) if isinstance(prev_rec, dict) else -1
            prev_dl = prev_rec.get("deadline_round") if isinstance(prev_rec, dict) else None
            spec_dl = int(spec["deadline_round"]) if (isinstance(spec, dict) and spec.get("deadline_round")) else None
            if prev_rec is None:
                deadline_r: Optional[int] = spec_dl if spec_dl is not None else (exp_r_now + lr)
            elif lr < prev_raw_lr:
                deadline_r = exp_r_now + lr
            elif lr == prev_raw_lr and prev_dl is not None:
                deadline_r = int(prev_dl)
            else:
                deadline_r = spec_dl if spec_dl is not None else (exp_r_now + lr)
            eff_left_r = max(0, deadline_r - exp_r_now) if deadline_r is not None else lr
        else:
            deadline_r = None
            eff_left_r = lr

        if tst == 1 and lr > 0:
            item: dict[str, Any] = {
                "id": tid,
                "progress": tprog,
                "left_round": eff_left_r,
                "raw_left_round": lr,
                "deadline_round": deadline_r,
                "status": tst,
                "known": spec is not None,
            }
            if isinstance(spec, dict):
                item["kind"] = str(spec.get("kind") or "")
                if spec.get("target") is not None:
                    item["target"] = int(spec["target"])
                item["stat_id"] = int(spec.get("stat_id", 0) or 0)
                item["reward_ev"] = int(spec.get("reward_ev", 0) or 0)
                item["reward_mode"] = str(spec.get("reward_mode") or "")
                item["name"] = str(spec.get("name") or "")
                item["short"] = str(spec.get("short") or "")
            active_list.append(item)

            if (
                projected_gold_task is None
                and isinstance(spec, dict)
                and str(spec.get("kind") or "") == "gold_hold"
                and int(spec.get("target", 0) or 0) > 0
            ):
                projected_gold_task = {
                    "id": tid,
                    "target": int(spec["target"]),
                    "progress": tprog,
                    "left_round": eff_left_r,
                    "deadline_round": deadline_r if deadline_r is not None else 31,
                    "status": 1,
                    "kind": "gold_hold",
                    "reward_ev": int(spec.get("reward_ev", 0) or 0),
                    "reward_mode": str(spec.get("reward_mode") or ""),
                    "name": str(spec.get("name") or ""),
                }

        # 未知任务纯数字归因差分 + 达标临界捕获（已知静态任务与 overlay 收录项跳过）
        if spec is None and tid not in _BUILTIN_WISH_TASKS:
            try:
                prev_st = int(prev_rec.get("status", 0)) if isinstance(prev_rec, dict) else 0
                prev_prog = int(prev_rec.get("progress", tprog)) if isinstance(prev_rec, dict) else tprog
                obs_phase = ""
                if prev_st == 1 and tst == 2:
                    obs_phase = "completed"
                elif prev_st == 1 and tst == 3:
                    obs_phase = "failed"
                elif tst == 1 and (prev_rec is None or tprog != prev_prog):
                    obs_phase = "progress"

                if obs_phase:
                    # 若同一块内已有数值变动则用 pre_snap，否则回退对比上一快照 prev_rec
                    tok_changed = (
                        after_snap["gold"] != pre_snap["gold"]
                        or after_snap["ps"] != pre_snap["ps"]
                        or after_snap["props"] != pre_snap["props"]
                        or after_snap["prop_max"] != pre_snap["prop_max"]
                        or after_snap["train_sum"] != pre_snap["train_sum"]
                        or after_snap["shop_cnt"] != pre_snap["shop_cnt"]
                        or after_snap["gasha_cnt"] != pre_snap["gasha_cnt"]
                        or after_snap["team_cnt"] != pre_snap["team_cnt"]
                        or after_snap["states"] != pre_snap["states"]
                    )
                    base_snap = pre_snap if (tok_changed or not isinstance(prev_rec, dict)) else prev_rec
                    d_prog = tprog - prev_prog
                    inf_kind, inf_stat_id = _infer_wish_task_attribution(
                        tprog,
                        d_prog,
                        base_snap,
                        after_snap,
                        is_first_obs=(prev_rec is None),
                    )
                    if inf_kind == "unknown" and isinstance(prev_rec, dict) and prev_rec.get("inferred_kind"):
                        inf_kind = str(prev_rec["inferred_kind"])
                        inf_stat_id = int(prev_rec.get("inferred_stat_id", 0) or 0)
                    ev: dict[str, Any] = {
                        "type": "wish_task_obs",
                        "chapter_cfg_id": int(state.get("chapter_cfg_id", 5) or 5),
                        "chapter_family": _crowd_chapter_family(state),
                        "round": exp_r_now,
                        "task_cfg_id": tid,
                        "obs_phase": obs_phase,
                        "progress_before": prev_prog,
                        "progress_after": tprog,
                        "left_round": lr,
                        "inferred_kind": inf_kind,
                        "inferred_stat_id": inf_stat_id,
                    }
                    main_cid = int(state.get("main_char_id", 0) or 0)
                    if main_cid > 0:
                        ev["main_char_id"] = main_cid
                    # 仅当达标同块内确实伴随数值变动（tok_changed=True）时相对 pre_snap 计算达标奖励差分，
                    # 严禁在纯任务态回包里回退对比多回合前的 prev_rec，防止常规回合收益被错算成任务奖励。
                    if obs_phase == "completed" and tok_changed:
                        r_ps = after_snap["ps"] - int(pre_snap.get("ps", after_snap["ps"]) or 0)
                        r_gold = after_snap["gold"] - int(pre_snap.get("gold", after_snap["gold"]) or 0)
                        r_props = {
                            k: (after_snap["props"].get(k, 0) - int((pre_snap.get("props") or {}).get(k, 0)))
                            for k in range(101, 107)
                            if (after_snap["props"].get(k, 0) - int((pre_snap.get("props") or {}).get(k, 0))) != 0
                        }
                        r_pmax = {
                            k: (after_snap["prop_max"].get(k, 0) - int((pre_snap.get("prop_max") or {}).get(k, 0)))
                            for k in range(101, 107)
                            if (after_snap["prop_max"].get(k, 0) - int((pre_snap.get("prop_max") or {}).get(k, 0))) != 0
                        }
                        r_states = sorted(
                            s for s in (after_snap["states"] - set(pre_snap.get("states") or ()))
                            if isinstance(s, int) and s > 0
                        )
                        if r_ps != 0:
                            ev["reward_ps_delta"] = r_ps
                        if r_gold != 0:
                            ev["reward_gold_delta"] = r_gold
                        if r_props:
                            ev["reward_prop_deltas"] = r_props
                        if r_pmax:
                            ev["reward_prop_max_deltas"] = r_pmax
                        if r_states:
                            ev["reward_states_added"] = r_states
                    crowd_dict.append_crowd_event(state, ev)
                    snaps[tid] = {
                        **after_snap,
                        "progress": tprog,
                        "status": tst,
                        "left_round": eff_left_r,
                        "raw_left_round": lr,
                        "deadline_round": deadline_r,
                        "inferred_kind": inf_kind,
                        "inferred_stat_id": inf_stat_id,
                    }
                    continue
            except Exception:
                pass

        snaps[tid] = {
            **after_snap,
            "progress": tprog,
            "status": tst,
            "left_round": eff_left_r,
            "raw_left_round": lr,
            "deadline_round": deadline_r,
            "inferred_kind": str((prev_rec or {}).get("inferred_kind") or ""),
            "inferred_stat_id": int((prev_rec or {}).get("inferred_stat_id", 0) or 0),
        }

    state["active_wish_tasks"] = active_list
    state["active_gold_task"] = projected_gold_task


def update_state_from_token(state: dict, tok: str):
    """从单个 EDU_MODEL 更新育成数据块中提取最新属性、成长率、设施训练次数、经理能量、金币、支援卡熟练度(trammel)、笔记词条、商店货架、周末建筑/扭蛋及雪原赛季状态。"""
    if not tok:
        return
    if "更新后的通用效果数据" in tok:
        update_common_effects_from_block(state, tok)
        if "更新育成数据" not in tok and "chapter_cfg_id" not in tok and "edu_store_info" not in tok:
            return

    has_task_list_in_tok = "task_list" in tok
    pre_wish_snap = _capture_wish_task_state_snap(state) if has_task_list_in_tok else None

    # 0. 顶层 2 空格缩进精确提取 chapter_cfg_id 与 season_id（严防嵌套 8 空格笔记子表中的 ch5 / season 1 污染）
    erm = _RE_EXP_ROUND.search(tok) if "experience_round" in tok else None
    _apply_token_chapter_and_env(state, tok, erm)
    has_team_mate_map, init_blk = _apply_token_shop_quest_cards(state, tok, erm)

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
                        state["_crowd_seen_props"] = True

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

    prev_exp_r_for_reset, gold_spent_in_tok = _apply_token_stamina_round_match(state, tok, erm)
    _apply_token_store_bldg_teambuilding(state, tok, erm, prev_exp_r_for_reset, gold_spent_in_tok)

    if has_task_list_in_tok and pre_wish_snap is not None:
        _apply_token_wish_tasks(state, tok, pre_wish_snap)

    # 解锁完成后的紧邻更新育成数据块：结算单步商店/扭蛋购买只读差分事件
    _pend_sb_end = state.get("_crowd_pending_store_buy")
    if isinstance(_pend_sb_end, dict) and _pend_sb_end.get("unlocked"):
        _crowd_finalize_store_buy(state)
    _pend_gb_end = state.get("_crowd_pending_gasha_buy")
    if isinstance(_pend_gb_end, dict) and _pend_gb_end.get("unlocked"):
        _crowd_finalize_gasha_buy(state)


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
    "edu_main_rank_up_view",
    # 新赛季「雪原越冬合训 (blizzard)」全屏过渡/动画/弹窗（严禁放入常驻侧边栏 edu_chapter_blizzard_basecamp_entry_sidebar！）
    "edu_chapter_blizzard_train_loading_view",
    "edu_chapter_blizzard_effect_animation_popup_view",
    "edu_chapter_blizzard_building_upgrade_view",
    "edu_chapter_blizzard_week_summarize_view",
    "edu_chapter_blizzard_basecamp_view",
    "edu_chapter_blizzard_select_view",
    "edu_chapter_blizzard_incoming_view",
    "edu_chapter_blizzard_agenda_view",
    "edu_chapter_blizzard_witch_burst_start_view",
    "edu_chapter_blizzard_target_main_panel",
    "education_blizzard_target_thermometer_panel",
    "edu_formation_train_start_blizzard_view",
    "formation_after_confirm_blizzard_view",
    "edu_chapter_blizzard_travel_selection_info_view",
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
    "edu_main_rank_up_view",
    "edu_stock_settlement_view",
    "edu_stock_choice_view",
    "education_match_reward_pop_view",
    "education_target_success_view",
    "task_success_view",
    "education_note_effect_view",
    "education_event_result_pop_view_v2",
    "lottery_result_view",
    "mechanism_close_view",
    # 雪原瞬态动画/过场/确认窗清理（不含常驻侧边栏 edu_chapter_blizzard_basecamp_entry_sidebar）
    "edu_chapter_blizzard_train_loading_view",
    "edu_chapter_blizzard_effect_animation_popup_view",
    "edu_chapter_blizzard_building_upgrade_view",
    "edu_chapter_blizzard_week_summarize_view",
    "edu_chapter_blizzard_basecamp_view",
    "edu_chapter_blizzard_select_view",
    "edu_chapter_blizzard_incoming_view",
    "edu_chapter_blizzard_agenda_view",
    "edu_chapter_blizzard_witch_burst_start_view",
    "edu_chapter_blizzard_target_main_panel",
    "education_blizzard_target_thermometer_panel",
    "edu_formation_train_start_blizzard_view",
    "formation_after_confirm_blizzard_view",
    "edu_chapter_blizzard_travel_selection_info_view",
    "edu_chapter_blizzard_activity_material_select_view",
)

_LOADING_VIEW_SUFFIXES = (
    "edu_train_loading_view",
    "edu_chapter_blizzard_train_loading_view",
    "common_loading_view",
)
TRAIN_MAIN_VIEW_SUFFIXES = ("education_train_view_v3", "edu_chapter_blizzard_train_view")
STORE_VIEW_SUFFIXES = ("edu_store_view", "edu_chapter_blizzard_store_view")
GASHAPON_VIEW_SUFFIXES = (
    "edu_item_select_view",
    "edu_chapter_blizzard_item_select_view",
    "gashapon_screen",
    "edu_gashapon_view",
)
MINIGAME_VIEW_SUFFIXES = (
    "mini_game_choose_view",
    "edu_chapter_blizzard_mini_game_choose_view",
    "minigame_screen",
)
TRAVEL_INFO_VIEW_SUFFIXES = (
    "edu_travel_selection_info_view",
    "edu_chapter_blizzard_travel_selection_info_view",
)

_OCCLUDING_SUFFIX_SET = frozenset(_OCCLUDING_UI_VIEW_SUFFIXES)
_STALE_MODAL_SUFFIX_SET = frozenset(_STALE_MODAL_CLEANUP_SUFFIXES)
_TRAIN_MAIN_VIEW_SET = frozenset(TRAIN_MAIN_VIEW_SUFFIXES)
_STORE_VIEW_SET = frozenset(STORE_VIEW_SUFFIXES)
_GASHAPON_VIEW_SET = frozenset(GASHAPON_VIEW_SUFFIXES)
_MINIGAME_VIEW_SET = frozenset(MINIGAME_VIEW_SUFFIXES)
_TRAVEL_INFO_VIEW_SET = frozenset(TRAVEL_INFO_VIEW_SUFFIXES)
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


def apply_unlock_edu_currency_line(state: dict, text: str) -> bool:
    """解析雪原等剧本在 LockData 期间单独吐出的 `[EDU_MODEL]解锁育成货币    <key>    <value>` 权威余额。

    实机（如扭蛋 `cs_select_team_building` 结算）提前按此单行解锁 key=1 金币后，
    紧随其后的 `UnlockPartialData` / `currency_list` 会省略 key=1（仅留 21/22/23 建材）。
    本函数仅同步权威余额，绝不计入 `store_spent_gold` / `_store_gold_credit`。
    返回本次是否有余额数值变化。
    """
    if not text or "解锁育成货币" not in text:
        return False
    changed = False
    for um in _RE_UNLOCK_EDU_CURRENCY.finditer(text):
        c_key = int(um.group(1))
        c_val = int(um.group(2))
        if c_key == 1:
            if int(state.get("gold", 0) or 0) != c_val:
                changed = True
            state["gold"] = c_val
        elif c_key in (21, 22, 23):
            mats = state.setdefault("building_materials", {21: 0, 22: 0, 23: 0})
            if int(mats.get(c_key, 0) or 0) != c_val:
                changed = True
            mats[c_key] = c_val
    return changed


def _apply_scene_activation(state: dict, views: set, sc_str: str) -> None:
    if not sc_str:
        return
    if "ycjm01" in sc_str or "drb_yc001" in sc_str:
        state["ycjm_scene"] = "ycjm01"
        state["is_beach_scene"] = False
        state["is_onsen_scene"] = False
        state["store_open"] = False
        state["weekend_map_open"] = False
        state["travel_sub_scene"] = ""
        state["_blz_wk_map_bgm_pending"] = False
        cur_est = int(state.get("edu_state_id", 0) or 0)
        in_active_story = bool(state.get("in_story_choice")) or _ui_views_has(views, "story_view")
        if cur_est == 2 and not in_active_story:
            state["edu_state_id"] = 1
        if in_active_story and cur_est == 2:
            _ui_views_discard_suffix(
                views,
                *_LOADING_VIEW_SUFFIXES,
                *STORE_VIEW_SUFFIXES,
            )
        else:
            _ui_views_discard_suffix(
                views,
                *_STALE_MODAL_CLEANUP_SUFFIXES,
                *_LOADING_VIEW_SUFFIXES,
                *STORE_VIEW_SUFFIXES,
            )
    elif "ycjm02" in sc_str or "drb_yc002" in sc_str:
        state["ycjm_scene"] = "ycjm02"
        state["is_beach_scene"] = False
        state["is_onsen_scene"] = False
        state["weekend_map_open"] = False
        state["travel_sub_scene"] = ""
        state["_blz_wk_map_bgm_pending"] = False
        state["in_story_choice"] = False
        state["train_anim_lock"] = False
        if int(state.get("edu_state_id", 0) or 0) == 2:
            state["edu_state_id"] = 1
        _ui_views_discard_suffix(
            views,
            *_STALE_MODAL_CLEANUP_SUFFIXES,
            *_LOADING_VIEW_SUFFIXES,
            *STORE_VIEW_SUFFIXES,
        )
        state["store_open"] = False
    elif "hbyc01" in sc_str or "夏日特训" in sc_str or "drb_wq001" in sc_str or "冬日杯_温泉" in sc_str:
        state["ycjm_scene"] = "ycjm01"
        state["is_beach_scene"] = True
        state["is_onsen_scene"] = ("drb_wq001" in sc_str or "温泉" in sc_str)
        state["weekend_map_open"] = False
        state["travel_sub_scene"] = ""
        state["_blz_wk_map_bgm_pending"] = False
    elif any(
        tok_l in sc_str
        for tok_l in ("主界面场景", "大厅", "bsjm", "drb_zjm_", "gh_001_Pack", "drb_lt_", "drb_dfw", "drb_qgds")
    ):
        state["ycjm_scene"] = ""
        state["is_beach_scene"] = False
        state["is_onsen_scene"] = False
        state["weekend_map_open"] = False
        state["travel_sub_scene"] = ""
        state["_blz_wk_map_bgm_pending"] = False

def _activate_chained_gacha_unlock(state: dict) -> None:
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
    _pend_gb_ch = state.get("_crowd_pending_gasha_buy")
    if isinstance(_pend_gb_ch, dict):
        _pend_gb_ch["gasha_pool_stale"] = True
        _dr_ch = _pend_gb_ch.setdefault("dirty_reasons", [])
        if "gasha_chain_continue" not in _dr_ch:
            _dr_ch.append("gasha_chain_continue")

def _finalize_tb_select_req(state: dict) -> None:
    idx_v = int(state.get("_tb_select_req_idx", 0) or 0)
    ch_v = state.get("_tb_select_req_choose")
    if ch_v is False or idx_v <= 0:
        state["gasha_last_bought_idx"] = 0
    elif 1 <= idx_v <= 3:
        state["gasha_last_bought_idx"] = idx_v
        _crowd_start_gasha_buy(state, idx_v)
    state["_tb_select_req_buf_active"] = False
    state["_tb_select_req_idx"] = 0
    state["_tb_select_req_choose"] = None

def _finalize_upgrade_bldg(state: dict) -> None:
    bid_v = int(state.get("_upgrade_bldg_id", 0) or 0)
    blv_v = int(state.get("_upgrade_bldg_lv", -1))
    if bid_v > 0 and blv_v >= 0:
        _sync_building_level(state, build_id=bid_v, level=blv_v)
    state["_upgrade_bldg_buf_active"] = False
    state["_upgrade_bldg_id"] = 0
    state["_upgrade_bldg_lv"] = -1

def _finalize_enhance_lv(state: dict) -> None:
    tlv = int(state.get("_enhance_lv_total", -1))
    ccfg = int(state.get("_enhance_lv_choice_cfg", 0) or 0)
    clv = int(state.get("_enhance_lv_choice_lv", -1))
    if tlv >= 0:
        state["season_enhance_total_lv"] = tlv
    if ccfg > 0 and clv >= 0:
        state.setdefault("season_enhance_choices", {})[ccfg] = clv
    state["_enhance_lv_buf_active"] = False
    state["_enhance_lv_total"] = -1
    state["_enhance_lv_choice_cfg"] = 0
    state["_enhance_lv_choice_lv"] = -1


def _flush_ui_line_buffers(
    state: dict,
    line: str,
    views: set,
    skill_buf: Optional[list],
    prev_mode: str,
    *,
    has_skill_buf: bool,
    has_tb_buf: bool,
    has_tb_sel_buf: bool,
    has_initactor_buf: bool,
    has_preview_auto_buf: bool,
    has_scene_buf: bool,
    has_upgrade_buf: bool,
    has_witch_buf: bool,
    has_enhance_buf: bool,
    has_ce_buf: bool,
    has_crowd_sb_req_buf: bool,
    has_crowd_sb_disp_buf: bool,
) -> tuple[bool, Optional[dict]]:
    """冲刷跨行流式解析缓冲区（通用效果/场景/建筑/雪灯祭/强化/请求/扭蛋连抽/技能块）。返回 (skill_popup_ready_hit, early_return)。"""
    skill_popup_ready_hit = False
    # 0h. 流式解析跨行 [EDU_MODEL] 更新后的通用效果数据 { ... }（动态累加商店事件类 effect_type = 66，严禁混入 source_type=3 角色天赋及扭蛋/小游戏类）
    if has_ce_buf:
        if line.startswith("[") and "]:" in line[:30]:
            # 异常截断遇新日志头：放弃本次残块，保留已有 store_extra_effect_pct
            state["_ce_buf_active"] = False
            state["_ce_brace_depth"] = 0
            state["_ce_sum_66"] = 0
            state["_ce_sum_char_66"] = 0
            state["_ce_entry_type"] = None
            state["_ce_entry_param"] = None
            state["_ce_entry_skip"] = False
            state["_ce_entry_is_char"] = False
            state["_ce_entry_non_store"] = False
        else:
            cur_d = int(state.get("_ce_brace_depth", 0) or 0)
            opens = line.count("{")
            closes = line.count("}")
            next_d = cur_d + opens - closes
            if cur_d == 1 and opens >= 1 and next_d == 1:
                # 单行条目 `[uid] = { effect_type = 66, params = 12, source_data = { ... } }`
                et_s = _RE_EFFECT_TYPE.search(line)
                if et_s and int(et_s.group(1)) == 66:
                    st_s = _RE_EFFECT_SOURCE_TYPE.search(line)
                    sn_s = _RE_EFFECT_SHOW_NAME.search(line)
                    is_char_s = bool(st_s and int(st_s.group(1)) == 3)
                    non_store_s = bool(sn_s and ("扭蛋" in sn_s.group(1) or "小游戏" in sn_s.group(1)))
                    pm_s = _RE_EFFECT_PARAMS_INT.search(line)
                    if pm_s and not non_store_s:
                        if is_char_s:
                            state["_ce_sum_char_66"] = int(state.get("_ce_sum_char_66", 0) or 0) + int(pm_s.group(1))
                        else:
                            state["_ce_sum_66"] = int(state.get("_ce_sum_66", 0) or 0) + int(pm_s.group(1))
            elif cur_d == 2 or (cur_d == 1 and next_d == 2):
                et_m = _RE_EFFECT_TYPE.search(line)
                if et_m:
                    state["_ce_entry_type"] = int(et_m.group(1))
                pm_m = _RE_EFFECT_PARAMS_INT.search(line)
                if pm_m:
                    state["_ce_entry_param"] = int(pm_m.group(1))
            if cur_d >= 2 or (cur_d == 1 and next_d >= 2):
                st_m = _RE_EFFECT_SOURCE_TYPE.search(line)
                if st_m and int(st_m.group(1)) == 3:
                    state["_ce_entry_skip"] = True
                    state["_ce_entry_is_char"] = True
                sn_m = _RE_EFFECT_SHOW_NAME.search(line)
                if sn_m and ("扭蛋" in sn_m.group(1) or "小游戏" in sn_m.group(1)):
                    state["_ce_entry_skip"] = True
                    state["_ce_entry_non_store"] = True
            if cur_d >= 2 and next_d <= 1:
                if state.get("_ce_entry_type") == 66 and state.get("_ce_entry_param") is not None:
                    if not state.get("_ce_entry_skip"):
                        state["_ce_sum_66"] = int(state.get("_ce_sum_66", 0) or 0) + int(state["_ce_entry_param"])
                    elif state.get("_ce_entry_is_char") and not state.get("_ce_entry_non_store"):
                        state["_ce_sum_char_66"] = int(state.get("_ce_sum_char_66", 0) or 0) + int(state["_ce_entry_param"])
                state["_ce_entry_type"] = None
                state["_ce_entry_param"] = None
                state["_ce_entry_skip"] = False
                state["_ce_entry_is_char"] = False
                state["_ce_entry_non_store"] = False
            state["_ce_brace_depth"] = next_d
            if next_d <= 0:
                prev_extra = int(state.get("store_extra_effect_pct", 0) or 0)
                new_extra = max(0, int(state.get("_ce_sum_66", 0) or 0))
                state["store_extra_effect_pct"] = new_extra
                state["_crowd_store_char_eff66_pct"] = max(0, int(state.get("_ce_sum_char_66", 0) or 0))
                state["_ce_buf_active"] = False
                state["_ce_brace_depth"] = 0
                state["_ce_sum_66"] = 0
                state["_ce_sum_char_66"] = 0
                state["_ce_entry_type"] = None
                state["_ce_entry_param"] = None
                state["_ce_entry_skip"] = False
                state["_ce_entry_is_char"] = False
                state["_ce_entry_non_store"] = False
                return False, {
                    "changed": new_extra != prev_extra,
                    "skill_popup_ready": False,
                    "mode": prev_mode,
                }
            return False, {
                "changed": False,
                "skill_popup_ready": False,
                "mode": prev_mode,
            }

    if "更新后的通用效果数据" in line and "[EDU_MODEL]" in line:
        opens_ce = line.count("{")
        closes_ce = line.count("}")
        if opens_ce > 0 and opens_ce <= closes_ce:
            prev_extra = int(state.get("store_extra_effect_pct", 0) or 0)
            new_extra = update_common_effects_from_block(state, line)
            return False, {
                "changed": new_extra != prev_extra,
                "skill_popup_ready": False,
                "mode": prev_mode,
            }
        if opens_ce > closes_ce:
            state["_ce_buf_active"] = True
            state["_ce_brace_depth"] = opens_ce - closes_ce
            state["_ce_sum_66"] = 0
            state["_ce_sum_char_66"] = 0
            state["_ce_entry_type"] = None
            state["_ce_entry_param"] = None
            state["_ce_entry_skip"] = False
            state["_ce_entry_is_char"] = False
            state["_ce_entry_non_store"] = False
            return False, {
                "changed": False,
                "skill_popup_ready": False,
                "mode": prev_mode,
            }

    # 0g. 处理跨行 [SceneMgr]SetActiveScene: { ... scene_name = "drb_yc001_Pack", ... }
    if has_scene_buf:
        sn_m = _RE_SCENE_NAME.search(line)
        if sn_m:
            _apply_scene_activation(state, views, sn_m.group(1))
            state["_scene_set_buf_active"] = False
            state["_scene_set_asset_fallback"] = ""
        else:
            ap_m = _RE_SCENE_ASSET.search(line)
            if ap_m:
                state["_scene_set_asset_fallback"] = ap_m.group(1)
            if line.rstrip() == "}" or line.startswith("["):
                fb = str(state.get("_scene_set_asset_fallback") or "")
                if fb:
                    _apply_scene_activation(state, views, fb)
                state["_scene_set_buf_active"] = False
                state["_scene_set_asset_fallback"] = ""

    # 0f. 处理跨行 dispatch: education.sc_upgrade_building { build_id = ..., build_level = ... }
    if has_upgrade_buf:
        bm_id = _RE_BUILD_ID.search(line)
        if bm_id:
            state["_upgrade_bldg_id"] = int(bm_id.group(1))
        bm_lv = _RE_BUILD_LEVEL.search(line)
        if bm_lv:
            state["_upgrade_bldg_lv"] = int(bm_lv.group(1))
        if line.rstrip() == "}" or line.startswith("["):
            _finalize_upgrade_bldg(state)

    # 0e. 处理跨行 dispatch: education.sc_refresh_witch_burst { is_burst = true|false }
    if has_witch_buf:
        wm_ib = _RE_IS_BURST.search(line)
        if wm_ib:
            is_b_w = wm_ib.group(1) == "true"
            state["witch_burst"] = is_b_w
            if not is_b_w:
                state["witch_burst_left_rounds"] = 0
            state["_witch_burst_buf_active"] = False
        elif line.rstrip() == "}" or line.startswith("["):
            state["_witch_burst_buf_active"] = False

    # 0d. 处理跨行 dispatch: edu_enhance.cs_edu_season_enhance_lv_up { choice_cfg_id, choice_lv, total_lv }
    if has_enhance_buf:
        em_t = _RE_ENHANCE_TOTAL_LV.search(line)
        if em_t:
            state["_enhance_lv_total"] = int(em_t.group(1))
        em_c = _RE_ENHANCE_CHOICE_CFG.search(line)
        if em_c:
            state["_enhance_lv_choice_cfg"] = int(em_c.group(1))
        em_l = _RE_ENHANCE_CHOICE_LV.search(line)
        if em_l:
            state["_enhance_lv_choice_lv"] = int(em_l.group(1))
        if line.rstrip() == "}" or line.startswith("["):
            _finalize_enhance_lv(state)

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

    # 0b. 处理跨行 request_call: education.cs_buy_edu_item / cs_select_team_building 字段
    if has_crowd_sb_req_buf:
        if not line.startswith("["):
            im_sb = _RE_STORE_BUY_ITEM_ID.search(line)
            if im_sb:
                state["_crowd_store_buy_req_id"] = int(im_sb.group(1))
            nm_sb = _RE_STORE_BUY_NUM.search(line)
            if nm_sb:
                state["_crowd_store_buy_req_num"] = int(nm_sb.group(1))
        if "}" in line or line.startswith("["):
            sb_iid = int(state.get("_crowd_store_buy_req_id", 0) or 0)
            sb_num = int(state.get("_crowd_store_buy_req_num", 1) or 1)
            state["_crowd_store_buy_req_buf_active"] = False
            state["_crowd_store_buy_req_id"] = 0
            state["_crowd_store_buy_req_num"] = 0
            if sb_iid > 0:
                _crowd_start_store_buy(state, sb_iid, sb_num)

    if has_crowd_sb_disp_buf:
        rm_sd = _RE_RPC_RESULT.search(line)
        cm_sd = _RE_RPC_CODE.search(line)
        if (rm_sd and rm_sd.group(1) == "false") or (cm_sd and int(cm_sd.group(1)) != 0):
            state["_crowd_pending_store_buy"] = None
            state["_crowd_store_buy_disp_buf_active"] = False
        elif line.strip() == "}" or line.startswith("["):
            state["_crowd_store_buy_disp_buf_active"] = False

    if bool(state.get("_crowd_event_branch_req_buf_active")):
        if not line.startswith("["):
            bm_eb = _RE_EVENT_BRANCH_IDX.search(line)
            if bm_eb:
                state["_crowd_event_branch_req_idx"] = int(bm_eb.group(1))
        if "}" in line or line.startswith("["):
            eb_idx = int(state.get("_crowd_event_branch_req_idx", 0) or 0)
            state["_crowd_event_branch_req_buf_active"] = False
            state["_crowd_event_branch_req_idx"] = 0
            if eb_idx > 0:
                _crowd_start_event_branch(state, eb_idx)

    if has_tb_sel_buf:
        im_tb = _RE_TB_SELECT_IDX.search(line)
        if im_tb:
            state["_tb_select_req_idx"] = int(im_tb.group(1))
        cm_tb = _RE_TB_SELECT_CHOOSE.search(line)
        if cm_tb:
            state["_tb_select_req_choose"] = cm_tb.group(1) == "true"
        if "}" in line or line.startswith("["):
            _finalize_tb_select_req(state)

    # 0a. 处理跨行 dispatch: education.sc_team_building_effect 内的 is_finish 字段
    if has_tb_buf:
        fm = _RE_IS_FINISH.search(line)
        if fm:
            is_fin = fm.group(1) == "true"
            state["_tb_effect_buf_active"] = False
            state["_tb_effect_is_finish"] = is_fin
            if not is_fin and state.get("_gasha_bought_in_session"):
                _activate_chained_gacha_unlock(state)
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
                _activate_chained_gacha_unlock(state)

    # 0. 处理跨行的 _SwitchState 进入状态: 22 { skill_list = ... }
    if has_skill_buf:
        skill_buf[0] += line
        if skill_buf[0].count("{") > 0 and skill_buf[0].count("}") >= skill_buf[0].count("{"):
            parsed_cards = parse_skill_state_block(skill_buf[0])
            skill_buf[0] = ""
            if parsed_cards:
                state["cur_skill_choices"] = parsed_cards
                state["_last_skill_choices_snapshot"] = list(parsed_cards)
                skill_popup_ready_hit = True
        elif len(skill_buf[0]) > 16384:
            skill_buf[0] = ""
    return skill_popup_ready_hit, None


def _handle_ui_engine_events(state: dict, line: str, views: set) -> bool:
    """处理 [SceneMgr]、合宿 Toggle、[CameraStack]、[UIManager]、PostAMBEvent 与雪原大地图锚点。返回 skill_popup_ready_hit。"""
    skill_popup_ready_hit = False
    # 1. [SceneMgr] 场景激活切换：兼容老单行 (ycjm01/ycjm02/hbyc01) 与雪原多行块 (drb_yc001_Pack / drb_yc002_01..04_Pack / drb_wq001_Pack)
    if "[SceneMgr]" in line:
        if "SetActiveScene:" in line:
            if "{" in line and "}" not in line:
                state["_scene_set_buf_active"] = True
                state["_scene_set_asset_fallback"] = ""
            else:
                _apply_scene_activation(state, views, line)
        elif "UnloadSceneFinish:" in line:
            if "hbyc01" in line or "夏日特训" in line or "drb_wq001" in line:
                state["is_beach_scene"] = False
                state["is_onsen_scene"] = False
                if not _ui_views_has(views, *TRAIN_MAIN_VIEW_SUFFIXES):
                    state["ycjm_scene"] = ""
            elif not state.get("is_beach_scene"):
                if ("ycjm01" in line or "drb_yc001" in line) and state.get("ycjm_scene") == "ycjm01":
                    state["ycjm_scene"] = ""
                elif ("ycjm02" in line or "drb_yc002" in line) and state.get("ycjm_scene") == "ycjm02":
                    state["ycjm_scene"] = ""

    # 1b. 海滩合宿(hbyc01) / 雪原温泉合宿(drb_wq001_Pack) 无独立 ycjm02 场景，点『训练』进入6按钮面板时会触发 Toggle 状态切换 _s_set_isOn
    if (
        state.get("is_beach_scene")
        and "UnityEngineUIToggleWrap:_s_set_isOn" in line
        and not state.get("train_anim_lock")
        and (_ui_views_has(views, *TRAIN_MAIN_VIEW_SUFFIXES) or state.get("ycjm_scene") == "ycjm01")
    ):
        state["ycjm_scene"] = "ycjm02"
        _ui_views_discard_suffix(views, *_STALE_MODAL_CLEANUP_SUFFIXES, *_LOADING_VIEW_SUFFIXES)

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
            state["_blz_wk_map_bgm_pending"] = False
            if int(state.get("edu_state_id", 0) or 0) == 2:
                state["edu_state_id"] = 1
            _ui_views_discard_suffix(
                views,
                *_STALE_MODAL_CLEANUP_SUFFIXES,
                *_LOADING_VIEW_SUFFIXES,
                *STORE_VIEW_SUFFIXES,
            )
        elif "=> [EduSceneCamera1-1]" in line and state.get("ycjm_scene") == "ycjm02":
            state["ycjm_scene"] = "ycjm01"

    # 2. [UIManager] OpenUIView / CloseUIView / HideUIView / CloseAll 精确入栈出栈（兼容带 <color=cyan> 与纯文本）
    if "[UIManager]" in line and "CloseAll" in line:
        views.clear()
        state["in_story_choice"] = False
        state["store_open"] = False
        state["_store_gold_credit"] = 0
        state["_store_buy_in_flight"] = False
        state["_store_reopen_pending_ts"] = 0.0
        state["_store_keep_open_sync_ts"] = 0.0
        state["_sw1_reopen_buf_active"] = False
        state["_store_view_before_buy"] = ""
        state["cur_skill_choices"] = []
        state["weekend_map_open"] = False
        state["travel_sub_scene"] = ""
        state["_blz_wk_map_bgm_pending"] = False
        if not state.get("ycjm_scene"):
            state["pre_edu_char_id"] = None
    elif "[UIManager]" in line and ("OpenUIView" in line or "CloseUIView" in line or "HideUIView" in line):
        um = _RE_UI_MGR_1.search(line)
        if not um:
            um = _RE_UI_MGR_2.search(line)
        if um:
            act_op, vname = um.group(1), um.group(2).strip()
            short_v = vname.rsplit(".", 1)[-1]
            if act_op == "OpenUIView":
                views.add(vname)
                if short_v in _STORE_VIEW_SET:
                    state["store_open"] = True
                    state["_store_buy_in_flight"] = False
                    state["_store_reopen_pending_ts"] = 0.0
                    state["_store_keep_open_sync_ts"] = 0.0
                    state["_sw1_reopen_buf_active"] = False
                    state["_store_view_before_buy"] = ""
                    # 购买结算动画弹窗若偶发漏 Close，重开商店即代表结算动画已结束
                    _ui_views_discard_suffix(
                        views,
                        "effect_animation_popup_view",
                        "edu_chapter_blizzard_effect_animation_popup_view",
                    )
                elif short_v in _TRAIN_MAIN_VIEW_SET:
                    cur_est = int(state.get("edu_state_id", 0) or 0)
                    if cur_est in (0, 1, 104) or (
                        cur_est == 2 and not state.get("in_story_choice") and not _ui_views_has(views, "story_view")
                    ):
                        if cur_est == 2:
                            state["edu_state_id"] = 1
                        state["train_anim_lock"] = False
                        _ui_views_discard_suffix(views, *_STALE_MODAL_CLEANUP_SUFFIXES, *_LOADING_VIEW_SUFFIXES)
                    if state.get("is_beach_scene"):
                        state["ycjm_scene"] = "ycjm01"
                elif short_v == "education_note_effect_view":
                    _ui_views_discard_suffix(views, *_LOADING_VIEW_SUFFIXES)
                elif short_v == "education_skill_choice_view_v2" and state.get("cur_skill_choices"):
                    skill_popup_ready_hit = True
                elif short_v in ("mini_game_choose_view", "edu_chapter_blizzard_mini_game_choose_view"):
                    state["travel_sub_scene"] = ""
                    if int(state.get("round_type", 1) or 1) == 1:
                        state["weekday_outing"] = True
                elif short_v in ("edu_item_select_view", "edu_chapter_blizzard_item_select_view"):
                    state["travel_sub_scene"] = ""
                    # 经理老虎机特惠扭蛋三选一（20000 <= cfg_id < 30000）复用扭蛋选择视图，严禁在无野上/非出行日误置 weekday_outing！
                    if int(state.get("round_type", 1) or 1) == 1:
                        g_cur = state.get("gashapon_list") or []
                        if not is_special_event_gasha_pool(g_cur) and (
                            any(is_normal_gasha_cfg_id(x.get("cfg_id", 0)) for x in g_cur)
                            or bool(state.get("weekend_map_open"))
                            or is_nogami_extra_outing_day(state)
                        ):
                            state["weekday_outing"] = True
                elif short_v == "edu_spell_skill_view":
                    # 实机铁证：春澄/羽濑川/和歌触发连抽或「增强款/超增强款」现场升级时会弹技能特写横幅遮挡 2~3 秒；
                    # 期间暂停抢跑 OCR 并保持旧池过期态，待 CloseUIView 关窗定型后再精准抓 1 帧！
                    if state.get("gasha_is_continue") or _ui_views_has(
                        views, "edu_item_select_view", "edu_chapter_blizzard_item_select_view"
                    ):
                        state["gasha_spell_popup_open"] = True
                        if state.get("gasha_is_continue"):
                            state["gasha_pool_stale"] = True
                elif short_v in _PRE_EDU_TEAMMATE_PANEL_VIEWS and not state.get("ycjm_scene"):
                    state["pre_edu_teammate_seq"] = int(state.get("pre_edu_teammate_seq", 0) or 0) + 1
                elif "ui_education_formation_main_player_panel" in vname and not state.get("ycjm_scene"):
                    pass
                elif short_v in ("edu_auto_main_view_v2", "edu_auto_main_view"):
                    state["pre_edu_char_id"] = None
                    state["_initactor_req_buf_active"] = False
                    state["_preview_auto_req_buf_active"] = False
                    for fv in list(views):
                        if _is_pre_edu_formation_view(fv):
                            views.discard(fv)
            else:
                views.discard(vname)
                _ui_views_discard_suffix(views, short_v)
                if short_v == "story_view":
                    state["in_story_choice"] = False
                elif short_v == "education_skill_choice_view_v2":
                    state["cur_skill_choices"] = []
                    if state.get("edu_state_id") == 22:
                        state["edu_state_id"] = 1
                elif short_v in _STORE_VIEW_SET:
                    state["store_open"] = False
                    state["_store_gold_credit"] = 0
                    state["_store_keep_open_sync_ts"] = 0.0
                    _pend_sb_cl = state.get("_crowd_pending_store_buy")
                    if isinstance(_pend_sb_cl, dict) and _pend_sb_cl.get("unlocked"):
                        _crowd_finalize_store_buy(state)
                    if state.get("is_beach_scene"):
                        state["ycjm_scene"] = "ycjm01"
                elif short_v in ("edu_item_select_view", "edu_chapter_blizzard_item_select_view"):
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
                        _ui_views_has(views, "edu_item_select_view", "edu_chapter_blizzard_item_select_view")
                        or int(state.get("edu_state_id", 0) or 0) == 11
                    ):
                        state["train_anim_lock"] = False
                        state["gasha_pool_stale"] = True
                        state["gasha_chain_event_seq"] = int(state.get("gasha_chain_event_seq", 0) or 0) + 1
                elif short_v == "edu_item_select_result_view":
                    # 连抽（再买一个）结算弹窗关闭后，若扭蛋视图仍在栈内且已处于连抽态，立刻解除过渡锁展示新池
                    if _ui_views_has(views, "edu_item_select_view", "edu_chapter_blizzard_item_select_view") and (
                        state.get("gasha_is_continue") or int(state.get("gasha_select_cnt", 0) or 0) > 0
                    ):
                        state["train_anim_lock"] = False
                elif short_v in ("edu_train_loading_view", "edu_chapter_blizzard_train_loading_view"):
                    if state.get("is_beach_scene"):
                        state["ycjm_scene"] = "ycjm01"
                elif short_v in _TRAVEL_INFO_VIEW_SET:
                    # 实机中该视图是点击公园/餐厅圆圈后弹出的确认详情框，关闭后人仍在公园/餐厅界面，绝不可清空 travel_sub_scene
                    pass
                elif _is_pre_edu_formation_view(vname) or _is_pre_edu_formation_view(short_v):
                    if not any(_is_pre_edu_formation_view(x) for x in views):
                        state["pre_edu_char_id"] = None
                        state["_initactor_req_buf_active"] = False
                        state["_preview_auto_req_buf_active"] = False
                if (
                    short_v in _PRE_EDU_TEAMMATE_COVERING_VIEW_SET
                    and not state.get("ycjm_scene")
                    and _ui_views_has(views, *_PRE_EDU_TEAMMATE_PANEL_VIEWS)
                    and not _ui_views_has(views, *_PRE_EDU_TEAMMATE_COVERING_VIEW_SET)
                ):
                    cur_tm_seq = int(state.get("pre_edu_teammate_seq", 0) or 0)
                    last_tm_diag = state.get("_formation_main_char_ocr_diag")
                    already_verified = (
                        isinstance(last_tm_diag, dict)
                        and bool(last_tm_diag.get("ok"))
                        and int(last_tm_diag.get("seq", -1) or -1) == cur_tm_seq
                    )
                    if not already_verified:
                        state["pre_edu_teammate_seq"] = cur_tm_seq + 1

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
            # 实机铁证：
            # - 老剧本 (ch5)：无加训周末开场与从扭蛋/街机退出时均发「周末主界面」直落 4 建筑大地图；
            # - 雪原剧本 (ch6/ch7)：周末无论周六/周日或是否可加训，开场都先落在一级主界面（右下「出行」按钮），
            #   但打开 train_view（及打开/退出扭蛋弹窗）时照样会发「育成训练-周末主界面」，
            #   绝不可据此提前置 weekend_map_open=True（雪原进入大地图 100% 由下方 3b 的 UIGuidePanelConf: 公园 驱动）。
            if not is_blizzard_chapter(state):
                state["weekend_map_open"] = True
                state["travel_sub_scene"] = ""
                if int(state.get("round_type", 1) or 1) == 1:
                    state["weekday_outing"] = True

    # 3b. 雪原剧本周末出行大地图精确日志锚点（老剧本 ch5 零触发，严保零漂移）：
    # - 实机铁证（87/87 次零漏报）：雪原周六/周日点击「出行」瞬间与从 11/12 号子面板退出到大地图时，
    #   必然输出 `[UIGuidePanelConf] UI节点没有对应的Transform配置: 公园`（后接游戏厅/商场/餐厅/队友 + 伴生 BGM_PAGE_MORNING_01）；
    # - 周末（无论周六可加训还是周日无加训）及平日野上出行从大地图点「返回」退回一级主界面时，
    #   必然发出独立 `PostBGMEvent: BGM_PAGE_MORNING_01`（前无刚入图/离弹窗伴生标记；关商店 214/214 次不发该 BGM），
    #   据此精确复位 `weekend_map_open = False`，避免大地图角标残留到主界面。
    if is_blizzard_chapter(state):
        if "[UIGuidePanelConf]" in line and line.rstrip().endswith(": 公园"):
            rt_now_g = int(state.get("round_type", 1) or 1)
            if (
                not state.get("train_anim_lock")
                and not state.get("in_story_choice")
                and not _ui_views_has(views, "story_view", *_OCCLUDING_UI_VIEW_SUFFIXES)
                and (
                    rt_now_g == 2
                    or bool(state.get("weekdays_activity"))
                    or bool(state.get("weekday_outing"))
                )
            ):
                state["weekend_map_open"] = True
                state["travel_sub_scene"] = ""
                state["_blz_wk_map_bgm_pending"] = True
                if rt_now_g == 1:
                    state["weekday_outing"] = True
        elif "PostBGMEvent:" in line and "BGM_PAGE_MORNING_01" in line:
            if state.get("_blz_wk_map_bgm_pending"):
                state["_blz_wk_map_bgm_pending"] = False
            elif (
                bool(state.get("weekend_map_open"))
                and not state.get("train_anim_lock")
                and not state.get("store_open")
                and not state.get("in_story_choice")
                and int(state.get("edu_state_id", 0) or 0) not in (11, 14, 104, 105)
                and not _ui_views_has(
                    views,
                    *GASHAPON_VIEW_SUFFIXES,
                    *MINIGAME_VIEW_SUFFIXES,
                    *STORE_VIEW_SUFFIXES,
                    "story_view",
                    *_OCCLUDING_UI_VIEW_SUFFIXES,
                )
                and (
                    int(state.get("round_type", 1) or 1) == 2
                    or (int(state.get("round_type", 1) or 1) == 1 and bool(state.get("weekday_outing")))
                )
            ):
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
    return skill_popup_ready_hit


def _handle_ui_story_and_switch_state(
    state: dict,
    line: str,
    views: set,
    skill_buf: Optional[list],
) -> bool:
    """处理剧情分支节点事件与 [EDU_MODEL]_SwitchState 状态机切换。返回 skill_popup_ready_hit。"""
    skill_popup_ready_hit = False
    # 4. 剧情分支节点进出与事件来源类型捕捉
    if "[EDU_MODEL]_LoadStory:" in line:
        _crowd_mark_pending_dirty(state, "story_load_interleaved", flag="story_choice_interleaved")
    if "event_source_data" in line and "source_type" in line:
        st_src_m = re.search(r"\bsource_type\s*=\s*(\d+)", line)
        if st_src_m:
            state["cur_story_source_type"] = int(st_src_m.group(1))
    if "[SCENARIO]进入选择节点" in line:
        state["in_story_choice"] = True
        state["story_choice_seq"] = int(state.get("story_choice_seq", 0) or 0) + 1
        state["story_visual_ocr"] = None
        _crowd_mark_pending_dirty(state, "story_choice_interleaved", flag="story_choice_interleaved")
        _cs_tup = state.get("cur_story")
        if isinstance(_cs_tup, (tuple, list)) and _cs_tup and str(_cs_tup[0]).isdigit():
            _crowd_emit_unknown_entity(
                state,
                "event",
                int(str(_cs_tup[0])),
                source_type=int(state.get("cur_story_source_type", 0) or 0) or None,
            )
    if "request_call:" in line and ("education.cs_event_branch" in line or "education.cs_event_finish" in line):
        state["in_story_choice"] = False
        if "education.cs_event_branch" in line:
            bm_ev_s = _RE_EVENT_BRANCH_IDX.search(line)
            if bm_ev_s:
                state["_crowd_event_branch_req_buf_active"] = False
                state["_crowd_event_branch_req_idx"] = 0
                _crowd_start_event_branch(state, int(bm_ev_s.group(1)))
            elif "{" in line and "}" not in line:
                state["_crowd_event_branch_req_buf_active"] = True
                state["_crowd_event_branch_req_idx"] = 0
        if "education.cs_event_finish" in line:
            state["story_visual_ocr"] = None
            _ui_views_discard_suffix(views, "story_view", "story_popup_view", "story_end_transition_view")

    # 5. [EDU_MODEL]_SwitchState 状态机（22=选技能，104=周末外出大地图，11=扭蛋三选一，14=街机三选一，105=建筑确认框）
    if "[EDU_MODEL]_SwitchState" in line:
        enter_m = _RE_SWITCH_ENTER.search(line)
        leave_m = _RE_SWITCH_LEAVE.search(line)
        if enter_m:
            prev_edu_st = int(state.get("edu_state_id", 0) or 0)
            st_id = int(enter_m.group(1))
            state["edu_state_id"] = st_id
            keep_store_open_now = False
            if st_id == 110:
                cur_store_views = [v for v in views if _short_view_name(v) in _STORE_VIEW_SET]
                if cur_store_views:
                    state["_store_view_before_buy"] = cur_store_views[-1]
                state["_store_buy_in_flight"] = True
                state["_store_reopen_pending_ts"] = 0.0
                state["_store_keep_open_sync_ts"] = 0.0
                state["_sw1_reopen_buf_active"] = False
            elif st_id in (1, 16, 104) and (prev_edu_st == 110 or bool(state.get("_store_buy_in_flight"))):
                state["_store_buy_in_flight"] = False
                if _RE_KEEP_STORE_OPEN_TRUE.search(line):
                    keep_store_open_now = True
                elif _RE_SHOW_STORE_TRUE.search(line):
                    state["_store_reopen_pending_ts"] = time.monotonic()
                    state["_sw1_reopen_buf_active"] = False
                elif "{" in line and "}" not in line:
                    state["_sw1_reopen_buf_active"] = True
                    state["_sw1_reopen_buf_lines"] = 0
                    state["_sw1_reopen_buf_depth"] = line.count("{") - line.count("}")
                else:
                    state["_store_view_before_buy"] = ""
            else:
                state["_store_buy_in_flight"] = False
                state["_store_reopen_pending_ts"] = 0.0
                state["_store_keep_open_sync_ts"] = 0.0
                state["_sw1_reopen_buf_active"] = False
                state["_store_view_before_buy"] = ""
            if st_id in (1, 104):
                state["in_story_choice"] = False
                state["story_visual_ocr"] = None
                _ui_views_discard_suffix(views, *_STALE_MODAL_CLEANUP_SUFFIXES, *_LOADING_VIEW_SUFFIXES)
                if st_id == 104:
                    state["weekend_map_open"] = True
                    state["travel_sub_scene"] = ""
                    if int(state.get("round_type", 1) or 1) == 1:
                        state["weekday_outing"] = True
            elif st_id == 14:
                state["travel_sub_scene"] = ""
                if int(state.get("round_type", 1) or 1) == 1:
                    state["weekday_outing"] = True
            elif st_id == 11:
                state["travel_sub_scene"] = ""
                # 经理老虎机特惠扭蛋三选一（20000 <= cfg_id < 30000）复用状态 11，绝不可一刀切标成野上平日额外出行
                if int(state.get("round_type", 1) or 1) == 1:
                    g_cur_st = state.get("gashapon_list") or []
                    if not is_special_event_gasha_pool(g_cur_st) and (
                        any(is_normal_gasha_cfg_id(x.get("cfg_id", 0)) for x in g_cur_st)
                        or bool(state.get("weekend_map_open"))
                        or is_nogami_extra_outing_day(state)
                    ):
                        state["weekday_outing"] = True
            elif st_id == 15:
                _ui_views_discard_suffix(views, *_LOADING_VIEW_SUFFIXES)
            elif st_id in (2, 16, 101, 110):
                if st_id == 2:
                    _crowd_mark_pending_dirty(state, "story_state_interleaved", flag="story_choice_interleaved")
                if not keep_store_open_now:
                    state["store_open"] = False
                    _ui_views_discard_suffix(views, *STORE_VIEW_SUFFIXES, "puzzle_qmodel_view", "shoot_ball_qmodel_view")
                if st_id == 16:
                    # 比赛日待开赛态（每周周一比赛日 & 决赛日 R43/R49）：清除周末残留与训练过场锁，防误判为周末外出
                    state["train_anim_lock"] = False
                    state["in_story_choice"] = False
                    state["weekend_day"] = 0
                    state["weekend_train"] = False
                    state["weekend_train_cmds"] = []
                    state["weekend_map_open"] = False
                    state["travel_sub_scene"] = ""
                    state["_blz_wk_map_bgm_pending"] = False
                    if state.get("round_type") == 2:
                        state["round_type"] = 0
                    _ui_views_discard_suffix(views, *_STALE_MODAL_CLEANUP_SUFFIXES, *_LOADING_VIEW_SUFFIXES)
            elif st_id == 5:
                state["ycjm_scene"] = ""
                state["is_beach_scene"] = False
                state["is_onsen_scene"] = False
                state["train_anim_lock"] = False
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
                state["_blz_wk_map_bgm_pending"] = False
            elif st_id == 105:
                # 精确匹配 building_id，严防 "building_id = 1" 子串误命中 "building_id = 10"！
                bid_m = _RE_BUILDING_ID.search(line)
                if bid_m:
                    bid_105 = int(bid_m.group(1))
                    if bid_105 in (1, 9):
                        state["travel_sub_scene"] = "park"
                    elif bid_105 in (8, 10):
                        state["travel_sub_scene"] = "restaurant"
            elif st_id == 22:
                if "skill_id" in line and line.count("}") >= line.count("{") and line.count("{") > 0:
                    parsed_cards = parse_skill_state_block(line)
                    if parsed_cards:
                        state["cur_skill_choices"] = parsed_cards
                        state["_last_skill_choices_snapshot"] = list(parsed_cards)
                        skill_popup_ready_hit = True
                elif skill_buf is not None:
                    skill_buf[0] = line
            if keep_store_open_now:
                _restore_kept_open_store_view(state, views)
        elif leave_m:
            lv_id = int(leave_m.group(1))
            if lv_id == 2:
                _crowd_finalize_event_branch(state)
                state["in_story_choice"] = False
                state["cur_story_source_type"] = 0
                state["story_visual_ocr"] = None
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
                _ui_views_discard_suffix(views, "edu_item_select_view", "edu_chapter_blizzard_item_select_view")
                if is_blizzard_chapter(state) and state.get("weekend_map_open"):
                    state["_blz_wk_map_bgm_pending"] = True
                if state.get("edu_state_id") == lv_id:
                    state["edu_state_id"] = 0
            elif lv_id == 14:
                _ui_views_discard_suffix(views, "mini_game_choose_view", "edu_chapter_blizzard_mini_game_choose_view")
                if is_blizzard_chapter(state) and state.get("weekend_map_open"):
                    state["_blz_wk_map_bgm_pending"] = True
                if state.get("edu_state_id") == lv_id:
                    state["edu_state_id"] = 0
            elif lv_id == 22:
                state["cur_skill_choices"] = []
                _ui_views_discard_suffix(views, "education_skill_choice_view_v2")
                if state.get("edu_state_id") == lv_id:
                    state["edu_state_id"] = 0
            elif lv_id == 110:
                # 实机离开商店购买态 110 后同帧紧跟「进入状态: 1/16/...」，保持 edu_state_id=110 至下一状态接管，杜绝中间闪出假 ycjm01
                pass
            elif state.get("edu_state_id") == lv_id:
                state["edu_state_id"] = 0
    return skill_popup_ready_hit


def _handle_ui_request_and_dispatch(
    state: dict,
    line: str,
    views: set,
    learned: set,
    *,
    preserve_edu_data: bool,
) -> None:
    """处理 UnlockData/UnlockState、request_call: 与 dispatch: 网络协议事件。"""
    # 6. 网络请求与数据锁（训练点击锁、选技能提交、选人配装、开局/结束重置）
    if "[EDU_MODEL]UnlockData" in line:
        state["train_anim_lock"] = False
        _pend_sb_ul = state.get("_crowd_pending_store_buy")
        if isinstance(_pend_sb_ul, dict):
            _pend_sb_ul["unlocked"] = True
        _pend_gb_ul = state.get("_crowd_pending_gasha_buy")
        if isinstance(_pend_gb_ul, dict):
            _pend_gb_ul["unlocked"] = True
    elif "[EDU_MODEL]UnlockState" in line:
        if state.get("gasha_is_continue") or int(state.get("gasha_select_cnt", 0) or 0) > 0:
            state["train_anim_lock"] = False
        _pend_gb_us = state.get("_crowd_pending_gasha_buy")
        if isinstance(_pend_gb_us, dict) and re.search(r"\b11\b", line):
            _pend_gb_us["unlocked"] = True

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
            _ui_views_discard_suffix(views, *STORE_VIEW_SUFFIXES)
            for _pk_m, _fin_m in (
                ("_crowd_pending_store_buy", _crowd_finalize_store_buy),
                ("_crowd_pending_gasha_buy", _crowd_finalize_gasha_buy),
            ):
                _pm_obj = state.get(_pk_m)
                if isinstance(_pm_obj, dict):
                    if not _pm_obj.get("unlocked"):
                        _pm_obj["lock_folded_multi"] = True
                        _pm_obj.setdefault("dirty_reasons", []).append("match_interleaved")
                    _fin_m(state)
        elif "education.cs_buy_edu_item" in line:
            im_sb_s = _RE_STORE_BUY_ITEM_ID.search(line)
            nm_sb_s = _RE_STORE_BUY_NUM.search(line)
            state["_crowd_store_buy_req_id"] = int(im_sb_s.group(1)) if im_sb_s else 0
            state["_crowd_store_buy_req_num"] = int(nm_sb_s.group(1)) if nm_sb_s else 1
            if "}" in line or ("{" not in line and im_sb_s is not None):
                sb_iid_s = int(state.get("_crowd_store_buy_req_id", 0) or 0)
                sb_num_s = int(state.get("_crowd_store_buy_req_num", 1) or 1)
                state["_crowd_store_buy_req_buf_active"] = False
                state["_crowd_store_buy_req_id"] = 0
                state["_crowd_store_buy_req_num"] = 0
                if sb_iid_s > 0:
                    _crowd_start_store_buy(state, sb_iid_s, sb_num_s)
            else:
                state["_crowd_store_buy_req_buf_active"] = True
        elif "education.cs_start_education" in line or "education.cs_restore_education" in line:
            state["_crowd_pending_store_buy"] = None
            state["_crowd_pending_gasha_buy"] = None
            state["_crowd_pending_event_branch"] = None
            state["_crowd_event_branch_req_buf_active"] = False
            state["_crowd_event_branch_req_idx"] = 0
            state["_crowd_chapter_confirmed"] = False
            state["_crowd_saw_top_chapter"] = False
            state["_ps_max_confirmed"] = False
            if "education.cs_start_education" in line:
                state["ps_max"] = 130
                state["_crowd_seen_unknown_entities"] = set()
                state["_crowd_last_store_shelf_sig"] = None
                state["_crowd_seen_props"] = False
                state["_crowd_seen_ps"] = False
                state["_crowd_store_char_eff66_pct"] = 0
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
                state["gasha_group_refresh_cnt"] = None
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
                state["store_feature_open"] = False
                _reset_blizzard_run_fields(state, reset_chapter=True)
            _ui_views_discard_suffix(views, *_OCCLUDING_UI_VIEW_SUFFIXES)
        elif "education.cs_end_education" in line:
            state["_crowd_pending_store_buy"] = None
            state["_crowd_pending_gasha_buy"] = None
            state["_crowd_pending_event_branch"] = None
            state["_crowd_event_branch_req_buf_active"] = False
            state["_crowd_event_branch_req_idx"] = 0
            state["pre_edu_char_id"] = None
            state["ycjm_scene"] = ""
            state["is_beach_scene"] = False
            state["is_onsen_scene"] = False
            state["in_story_choice"] = False
            state["store_open"] = False
            state["store_feature_open"] = False
            state["cur_skill_choices"] = []
            state["weekend_map_open"] = False
            state["travel_sub_scene"] = ""
            state["_blz_wk_map_bgm_pending"] = False
            views.clear()
        elif "education.cs_train" in line or "education.cs_decide" in line:
            for _pk_t, _fin_t in (
                ("_crowd_pending_store_buy", _crowd_finalize_store_buy),
                ("_crowd_pending_gasha_buy", _crowd_finalize_gasha_buy),
            ):
                _pt_obj = state.get(_pk_t)
                if isinstance(_pt_obj, dict):
                    if not _pt_obj.get("unlocked"):
                        _pt_obj["lock_folded_multi"] = True
                        _pt_obj.setdefault("dirty_reasons", []).append("train_interleaved")
                    _fin_t(state)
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
                    raw_cands = state.get("cur_skill_choices") or state.get("_last_skill_choices_snapshot") or []
                    cand_ids = [
                        int(c.get("skill_id") or c.get("id") or 0)
                        for c in raw_cands
                        if isinstance(c, dict) and int(c.get("skill_id") or c.get("id") or 0) > 0
                    ]
                    if sid_chosen in cand_ids and len(cand_ids) >= 2:
                        state["_pending_skill_pick"] = {
                            "char_id": int(state.get("main_char_id") or 0),
                            "picked_skill_id": sid_chosen,
                            "cand_ids": cand_ids,
                            "round": int(state.get("round") or 0),
                        }
            state["cur_skill_choices"] = []
            state["_last_skill_choices_snapshot"] = []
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
            state["_blz_wk_map_bgm_pending"] = False
            # 解析本次买走的槽位 index(1..3) 与 is_choose，供连抽单槽位增量 OCR 精准保留另外 2 张未变旧卡
            state["gasha_last_bought_idx"] = 0
            im_same = _RE_TB_SELECT_IDX.search(line)
            cm_same = _RE_TB_SELECT_CHOOSE.search(line)
            state["_tb_select_req_idx"] = int(im_same.group(1)) if im_same else 0
            state["_tb_select_req_choose"] = (cm_same.group(1) == "true") if cm_same else None
            if "}" in line:
                _finalize_tb_select_req(state)
            else:
                state["_tb_select_req_buf_active"] = True
            # 严禁在此处提前踢除扭蛋选择视图：正常单抽会由 CloseUIView/离开状态11 关闭；
            # 羽濑川/春澄触发「再买一个」连抽时，扭蛋视图留在栈内原地刷新第 2~6 颗扭蛋。
        elif (
            "education.cs_refresh_team_building_group" in line
            or "refresh_team_building" in line
            or "team_building_refresh" in line
        ):
            # 和歌初咲（文班）占卜刷新扭蛋货架：不锁死 HUD，立刻将权威剩余次数归 0 并标记全 3 卡待刷新（供 2★ 刷新后首购必升超增强估值）
            state["gasha_group_refresh_cnt"] = 0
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
            state["_blz_wk_map_bgm_pending"] = False
            _ui_views_discard_suffix(views, "mini_game_choose_view", "edu_chapter_blizzard_mini_game_choose_view")
        elif "education.cs_select_edu_activity" in line:
            # 选餐厅打工(8/10)或公园休养(1/9)直接发起结算；选扭蛋(6/12)或街机(3/11)会紧接着弹子面板
            bc_m = _RE_BUILDING_CFG_ID.search(line)
            bldg_cfg_id = int(bc_m.group(1)) if bc_m else 0
            if bldg_cfg_id not in (3, 6, 11, 12):
                state["train_anim_lock"] = True
                state["weekend_map_open"] = False
                state["travel_sub_scene"] = ""
                state["_blz_wk_map_bgm_pending"] = False
                _ui_views_discard_suffix(views, *TRAVEL_INFO_VIEW_SUFFIXES)

    if "dispatch:" in line:
        if "education.cs_buy_edu_item" in line:
            rm_sd_s = _RE_RPC_RESULT.search(line)
            cm_sd_s = _RE_RPC_CODE.search(line)
            if (rm_sd_s and rm_sd_s.group(1) == "false") or (cm_sd_s and int(cm_sd_s.group(1)) != 0):
                state["_crowd_pending_store_buy"] = None
                state["_crowd_store_buy_disp_buf_active"] = False
            elif "}" not in line:
                state["_crowd_store_buy_disp_buf_active"] = True
        elif "education.sc_team_building_effect" in line:
            state["_tb_effect_buf_active"] = True
            state["_tb_effect_is_finish"] = None
            fm_same = _RE_IS_FINISH.search(line)
            if fm_same:
                is_fin_s = fm_same.group(1) == "true"
                state["_tb_effect_buf_active"] = False
                state["_tb_effect_is_finish"] = is_fin_s
                if not is_fin_s and state.get("_gasha_bought_in_session"):
                    _activate_chained_gacha_unlock(state)
                elif is_fin_s:
                    state["_gasha_pending_grew"] = False
        elif "education.sc_event_effect" in line:
            _crowd_mark_pending_dirty(state, "sc_event_effect_interleaved", flag="story_choice_interleaved")
        elif "education.sc_switch_state" in line:
            if state.get("_gasha_bought_in_session"):
                state["_tb_switch_seen_after_buy"] = True
            if "edu_episode_state_data" in line:
                _crowd_mark_pending_dirty(state, "sc_switch_story_interleaved", flag="story_choice_interleaved")
        elif "education.sc_upgrade_building" in line:
            state["_upgrade_bldg_id"] = 0
            state["_upgrade_bldg_lv"] = -1
            bm_id_s = _RE_BUILD_ID.search(line)
            bm_lv_s = _RE_BUILD_LEVEL.search(line)
            if bm_id_s:
                state["_upgrade_bldg_id"] = int(bm_id_s.group(1))
            if bm_lv_s:
                state["_upgrade_bldg_lv"] = int(bm_lv_s.group(1))
            if "}" in line:
                _finalize_upgrade_bldg(state)
            else:
                state["_upgrade_bldg_buf_active"] = True
        elif "education.sc_refresh_witch_burst" in line:
            wm_s = _RE_IS_BURST.search(line)
            if wm_s:
                is_b_s = wm_s.group(1) == "true"
                state["witch_burst"] = is_b_s
                if not is_b_s:
                    state["witch_burst_left_rounds"] = 0
                state["_witch_burst_buf_active"] = False
            elif "}" not in line:
                state["_witch_burst_buf_active"] = True
        elif "edu_enhance.cs_edu_season_enhance_lv_up" in line:
            state["_enhance_lv_total"] = -1
            state["_enhance_lv_choice_cfg"] = 0
            state["_enhance_lv_choice_lv"] = -1
            em_t_s = _RE_ENHANCE_TOTAL_LV.search(line)
            em_c_s = _RE_ENHANCE_CHOICE_CFG.search(line)
            em_l_s = _RE_ENHANCE_CHOICE_LV.search(line)
            if em_t_s:
                state["_enhance_lv_total"] = int(em_t_s.group(1))
            if em_c_s:
                state["_enhance_lv_choice_cfg"] = int(em_c_s.group(1))
            if em_l_s:
                state["_enhance_lv_choice_lv"] = int(em_l_s.group(1))
            if "}" in line:
                _finalize_enhance_lv(state)
            else:
                state["_enhance_lv_buf_active"] = True


def update_ui_state_from_line(
    state: dict,
    line: str,
    skill_buf: Optional[list] = None,
    *,
    preserve_edu_data: bool = False,
) -> dict:
    """
    增量维护育成 UI 场景、打开的 UIView 集合、剧情选择节点、选技能三选一池、雪原多行协议推送与动画遮挡锁。
    skill_buf: 可选单元素列表 [""]，用于跨行拼接 _SwitchState 进入状态: 22 { ... }。
    preserve_edu_data: 为 True 时，遇到 cs_start_education 仅清 UI 视图与弹窗锁，不抹除已还原的 EDU_MODEL 数据字段。
    返回 {"changed": bool, "skill_popup_ready": bool, "mode": str}。
    """
    has_skill_buf = skill_buf is not None and bool(skill_buf[0])
    has_tb_buf = bool(state.get("_tb_effect_buf_active"))
    has_tb_sel_buf = bool(state.get("_tb_select_req_buf_active"))
    has_initactor_buf = bool(state.get("_initactor_req_buf_active"))
    has_preview_auto_buf = bool(state.get("_preview_auto_req_buf_active"))
    has_scene_buf = bool(state.get("_scene_set_buf_active"))
    has_upgrade_buf = bool(state.get("_upgrade_bldg_buf_active"))
    has_witch_buf = bool(state.get("_witch_burst_buf_active"))
    has_enhance_buf = bool(state.get("_enhance_lv_buf_active"))
    has_ce_buf = bool(state.get("_ce_buf_active"))
    has_crowd_sb_req_buf = bool(state.get("_crowd_store_buy_req_buf_active"))
    has_crowd_sb_disp_buf = bool(state.get("_crowd_store_buy_disp_buf_active"))
    has_crowd_eb_req_buf = bool(state.get("_crowd_event_branch_req_buf_active"))
    has_sw1_reopen_buf = bool(state.get("_sw1_reopen_buf_active"))
    # 极速快路径：98.8%+ 日志行不含任何 UI/状态机触发关键词，零状态变更、仅算一次 mode
    if (
        not has_skill_buf
        and not has_tb_buf
        and not has_tb_sel_buf
        and not has_initactor_buf
        and not has_preview_auto_buf
        and not has_scene_buf
        and not has_upgrade_buf
        and not has_witch_buf
        and not has_enhance_buf
        and not has_ce_buf
        and not has_crowd_sb_req_buf
        and not has_crowd_sb_disp_buf
        and not has_crowd_eb_req_buf
        and not has_sw1_reopen_buf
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
    prev_teammate_seq = int(state.get("pre_edu_teammate_seq", 0) or 0)
    skill_popup_ready = False
    currency_changed = False
    views = state.setdefault("active_ui_views", set())
    learned = state.setdefault("learned_skills", set())

    if "解锁育成货币" in line:
        currency_changed = apply_unlock_edu_currency_line(state, line)

    if has_sw1_reopen_buf:
        if line.startswith("["):
            state["_sw1_reopen_buf_active"] = False
            state["_store_view_before_buy"] = ""
        elif _RE_KEEP_STORE_OPEN_TRUE.search(line):
            _restore_kept_open_store_view(state, views)
        else:
            if _RE_SHOW_STORE_TRUE.search(line):
                state["_store_reopen_pending_ts"] = time.monotonic()
            sw1_cnt = int(state.get("_sw1_reopen_buf_lines", 0) or 0) + 1
            sw1_depth = int(state.get("_sw1_reopen_buf_depth", 1) or 1) + line.count("{") - line.count("}")
            state["_sw1_reopen_buf_lines"] = sw1_cnt
            state["_sw1_reopen_buf_depth"] = sw1_depth
            if sw1_depth <= 0 or sw1_cnt >= 120:
                state["_sw1_reopen_buf_active"] = False
                if float(state.get("_store_reopen_pending_ts", 0.0) or 0.0) <= 0.0:
                    state["_store_view_before_buy"] = ""

    buf_skill_ready, early_ret = _flush_ui_line_buffers(
        state,
        line,
        views,
        skill_buf,
        prev_mode,
        has_skill_buf=has_skill_buf,
        has_tb_buf=has_tb_buf,
        has_tb_sel_buf=has_tb_sel_buf,
        has_initactor_buf=has_initactor_buf,
        has_preview_auto_buf=has_preview_auto_buf,
        has_scene_buf=has_scene_buf,
        has_upgrade_buf=has_upgrade_buf,
        has_witch_buf=has_witch_buf,
        has_enhance_buf=has_enhance_buf,
        has_ce_buf=has_ce_buf,
        has_crowd_sb_req_buf=has_crowd_sb_req_buf,
        has_crowd_sb_disp_buf=has_crowd_sb_disp_buf,
    )
    if early_ret is not None:
        return early_ret
    if buf_skill_ready:
        skill_popup_ready = True

    if _handle_ui_engine_events(state, line, views):
        skill_popup_ready = True
    if _handle_ui_story_and_switch_state(state, line, views, skill_buf):
        skill_popup_ready = True
    _handle_ui_request_and_dispatch(state, line, views, learned, preserve_edu_data=preserve_edu_data)

    new_mode = compute_active_hud_view_mode(state)
    return {
        "changed": (
            (new_mode != prev_mode)
            or skill_popup_ready
            or (state.get("pre_edu_char_id") != prev_pre_cid)
            or (int(state.get("pre_edu_teammate_seq", 0) or 0) != prev_teammate_seq)
            or currency_changed
        ),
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


def _restore_kept_open_store_view(state: dict, views: set) -> None:
    """原地连买（_StepRepeatBuy）切回状态 1/16/104 且 keep_store_open=true 时，商店窗全程未关且不重发 OpenUIView，恢复商店态。"""
    prev_v = state.get("_store_view_before_buy")
    if not isinstance(prev_v, str) or not prev_v:
        prev_v = (
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view"
            if is_blizzard_chapter(state)
            else "ui.view.education.edu_store.edu_store_view"
        )
    views.add(prev_v)
    state["store_open"] = True
    state["_store_buy_in_flight"] = False
    state["_store_reopen_pending_ts"] = 0.0
    # 实机 100% 在 keep_store_open=true 后隔 24~61 行才刷出 UnlockData + 完整 edu_store_info；
    # 挂短同步锁保持 hidden 至新货架落地，杜绝拿「已扣新金币 + 旧货架/旧补货表」抢跑闪现答案 A 再跳变成答案 B
    state["_store_keep_open_sync_ts"] = time.monotonic()
    state["_sw1_reopen_buf_active"] = False
    state["_store_view_before_buy"] = ""
    _ui_views_discard_suffix(
        views,
        "effect_animation_popup_view",
        "edu_chapter_blizzard_effect_animation_popup_view",
    )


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
    返回值枚举（同时兼容老剧本 ch5 与新赛季雪原 ch6/ch7）：
      - "hidden"             : 过场动画/加载/老虎机/比赛/暴风雪确认/建筑升级/纯对话剧情(无选项)/训练结算锁/大厅闲置（100% 零遮挡）
      - "skill_choice"       : 育成选技能三选一弹窗 (education_skill_choice_view_v2)
      - "story_choice"       : 剧情事件二选一/三选一分支节点 (story_view + in_story_choice)
      - "store"              : 育成商店内部 (edu_store_view / edu_chapter_blizzard_store_view)
      - "initactor"          : 开局选人编队笔记与本命器材配装界面
      - "weekend_gashapon"   : 周末 6号/12号扭蛋机三选一界面 (edu_item_select_view / edu_chapter_blizzard_item_select_view)
      - "weekend_minigame"   : 周末 3号/11号街机小游戏三选一界面 (mini_game_choose_view / edu_chapter_blizzard_mini_game_choose_view)
      - "weekend_park"       : 周末 1号/9号公园休养选项界面
      - "weekend_restaurant" : 周末 8号/10号餐厅轻度/重度打工二选一界面
      - "blizzard_material_select" : 雪原野上出行额外建筑材料三选一界面 (edu_chapter_blizzard_activity_material_select_view)
      - "ycjm02"             : 平日或周六加训二级面板（右侧 1~6 号训练按钮界面）
      - "weekend_map"        : 周末出行大地图（餐厅/街机/扭蛋/公园四大建筑）
      - "weekend_main"       : 周末一级主界面（右下外出/加训入口 + 右上商店入口）
      - "match_ready"        : 比赛日待开赛主界面（周一目标赛 & 末周决赛 R43/R49，右下开赛 + 右上商店）
      - "ycjm01"             : 平日一级主界面（右下训练入口 + 右侧休息入口 + 右上商店入口；保留雪原常驻侧边栏 basecamp_entry_sidebar 不遮挡）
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

    # 1. 强遮挡过场/动画/加载/老虎机/比赛/雪原过场弹窗 -> 100% 隐藏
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
    if short_views and not short_views.isdisjoint(_STORE_VIEW_SET):
        keep_sync_ts = float(state.get("_store_keep_open_sync_ts", 0.0) or 0.0)
        if keep_sync_ts > 0.0:
            if (time.monotonic() - keep_sync_ts) < _STORE_KEEP_OPEN_SYNC_TIMEOUT_SEC:
                return "hidden"
            state["_store_keep_open_sync_ts"] = 0.0
        return "store"

    # 5. 开局选人配装界面：前 2 步「训练核心 / 选择队友」仅静默追踪 pre_edu_char_id 与后台 OCR 校正，不弹配装卡；
    #    仅在进入后 2 步「选择笔记 / 选择器材」及最终确认页且未被非编队全屏页覆盖时，才显示选人配装卡片。
    if state.get("pre_edu_char_id") and not state.get("ycjm_scene"):
        if short_views:
            has_loadout_view = not short_views.isdisjoint(_PRE_EDU_LOADOUT_VIEW_SET)
            blocked_by_non_formation = not short_views.isdisjoint(_PRE_EDU_OVERLAY_BLOCK_VIEW_SET)
            if has_loadout_view and not blocked_by_non_formation:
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
        if "edu_chapter_blizzard_activity_material_select_view" in short_views:
            return "blizzard_material_select"
        if not short_views.isdisjoint(_PARK_VIEW_SET):
            return "weekend_park"
        if not short_views.isdisjoint(_TRAVEL_INFO_VIEW_SET):
            sub_sc = state.get("travel_sub_scene", "")
            if sub_sc == "park":
                return "weekend_park"
            if sub_sc == "restaurant":
                return "weekend_restaurant"
            return "weekend_park"

    # 8. 育成一级/二级主场景、比赛日与周末地图
    ycjm = state.get("ycjm_scene", "")
    has_train_v3 = bool(short_views and not short_views.isdisjoint(_TRAIN_MAIN_VIEW_SET))
    has_wk_map = bool(short_views and "weekend_map" in short_views)
    has_wk_scene = bool(
        (int(state.get("round_type", 1) or 1) == 2 or bool(state.get("weekday_outing")))
        and (state.get("weekend_map_open") or state.get("travel_sub_scene"))
    )
    if ycjm not in ("ycjm01", "ycjm02") and not has_train_v3 and not has_wk_map and not has_wk_scene:
        return "hidden"

    # 购买动画结束切回状态 1/16/104 且携带 show_store = true（含多行参数表读取中）：同帧紧跟 OpenUIView store_view，短窗保持隐藏防闪现一帧 ycjm01/match_ready
    if state.get("_sw1_reopen_buf_active"):
        return "hidden"
    reopen_ts = float(state.get("_store_reopen_pending_ts", 0.0) or 0.0)
    if reopen_ts > 0.0:
        if (time.monotonic() - reopen_ts) < 0.35:
            return "hidden"
        state["_store_reopen_pending_ts"] = 0.0

    # 比赛日待开赛主界面（edu_state_id == 16 或末周决赛 R43[ch7]/R49[ch5/ch6] 且 left_round == 0）：
    # 优先级高于 round_type == 2，彻底杜绝末周带百目鬼周六加训后或周日跨周一开赛时误判为周末出行
    edu_st = int(state.get("edu_state_id", 0) or 0)
    final_match_r = 43 if int(state.get("chapter_cfg_id", 5) or 5) == 7 else 49
    if edu_st == 16 or (
        int(state.get("exp_round", 0) or 0) >= final_match_r and int(state.get("left_round", 1)) == 0
    ):
        return "match_ready"

    # 纯剧情衔接/结算动画/老虎机/炒股/笔记继承/雪原暴风雪与建筑升级过场等非待命态 -> 保持隐藏防过场闪现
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
HIDDEN_EDU_STATE_IDS = _HIDDEN_EDU_STATE_IDS
ui_views_has = _ui_views_has
ui_views_discard_suffix = _ui_views_discard_suffix
