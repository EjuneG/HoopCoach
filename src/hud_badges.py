#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
hud_badges.py — 跨平台共享原生贴身角标规格引擎（零 GTK / 零 Tkinter / 零 Win32 依赖）

职责：
1. 统一定义风格 B「奶白斜切章」配色表 (ACCENT_PALETTES) 与默认归一化 UI 锚点表 (DEFAULT_HUD_ANCHORS)；
2. 提供 16:9 有效内容盒换算 compute_game_content_box(rect)：
   当玩家使用 21:9 带鱼屏（左右黑边）或 4:3 / 16:10（上下黑边）时，自动算出居中的 16:9 有效画面区域，
   保证所有归一化 (rx, ry) 坐标在任意分辨率与屏幕比例下 100% 精准贴合游戏按钮；
3. 提供纯函数 build_badges_for_mode(...) 与 compute_badge_position(...)，
   同时供 Linux GTK FloatingHUD 与 Windows 原生分层窗 WindowsFloatingHUD 共用。
"""

from __future__ import annotations

import glob
import html
import json
import math
import os
import re
import sys
import time
from typing import Any, Callable, Optional

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

try:
    import game_constants
    import profile_store
    import storage_io
except ImportError:  # pragma: no cover
    from src import game_constants, profile_store, storage_io


# ── 共享日系校园篮球番视觉规范（Design Tokens · 双平台同源） ──
HUD_PAPER_RGB = (248 / 255.0, 252 / 255.0, 255 / 255.0)  # #F8FCFF 奶白底
HUD_PAPER_RGBA = (248 / 255.0, 252 / 255.0, 255 / 255.0, 0.99)
HUD_INK_STROKE_RGB = (20 / 255.0, 35 / 255.0, 66 / 255.0)  # #142342 深墨蓝细描边
HUD_INK_STROKE_RGBA = (20 / 255.0, 35 / 255.0, 66 / 255.0, 0.98)
HUD_SHADOW_RGBA = (20 / 255.0, 35 / 255.0, 66 / 255.0, 0.68)  # 轻巧 2px 硬偏移阴影
HUD_CHAMPION_GOLD_RGB = (255 / 255.0, 183 / 255.0, 3 / 255.0)  # #FFB703 冠军金
HUD_SKY_BLUE_RGB = (34 / 255.0, 167 / 255.0, 255 / 255.0)  # #22A7FF 清透天蓝
HUD_TEXT_INK = "#101B33"
HUD_TEXT_SECONDARY = "#435370"
HUD_TEXT_MUTED = "#6C7D9C"
DEFAULT_Q_AVATAR_CHAR_ID = 1001  # 默认降级角色：澪奈

# ── 新赛季「雪原越冬合训 (blizzard)」常量与视图集合（与 edu_state_machine / coach_catalogs 对齐，零反向 import） ──
BLIZZARD_CHAPTER_IDS: frozenset[int] = frozenset((6, 7))  # 7=普通(43R), 6=大师(49R)
BLIZZARD_STORE_FREE_GIFT_ID: int = 31222
BLIZZARD_STORE_FREE_GIFT_IDS: frozenset[int] = frozenset((31208, 31222, 31223, 31224, 31226, 31227, 31228, 31229, 31231))
BLIZZARD_STORE_FREE_GIFT_THRESHOLD: int = 5
BLIZZARD_LAMP_CFG_ID: int = 11010
BLIZZARD_NOTE_EGG_CFG_IDS: frozenset[int] = frozenset((30052, 30120))
BLIZZARD_WITCH_BURST_STATE_ID: int = 9903300
BLIZZARD_ONSEN_BUFF_STATE_ID: int = 9903412
BLIZZARD_BLIZZARD_ROUNDS: tuple[int, ...] = (8, 21, 36)
BLIZZARD_TEMP_STATE_LABELS: dict[int, tuple[str, str]] = {
    9903400: ("extreme_cold", "极寒"),
    9903414: ("severe_cold", "严寒"),
    9903421: ("cold", "寒冷"),
}
BLIZZARD_NON_OCCLUDING_VIEWS: frozenset[str] = frozenset((
    "edu_chapter_blizzard_basecamp_entry_sidebar",
    "hover_tips_edu_state_list_blizzard",
))
TRAIN_MAIN_VIEW_SUFFIXES: tuple[str, ...] = (
    "education_train_view_v3",
    "edu_chapter_blizzard_train_view",
)
STORE_VIEW_SUFFIXES: tuple[str, ...] = (
    "edu_store_view",
    "edu_chapter_blizzard_store_view",
)
GASHAPON_VIEW_SUFFIXES: tuple[str, ...] = (
    "edu_item_select_view",
    "edu_chapter_blizzard_item_select_view",
    "gashapon_screen",
    "edu_gashapon_view",
)
MINIGAME_VIEW_SUFFIXES: tuple[str, ...] = (
    "mini_game_choose_view",
    "edu_chapter_blizzard_mini_game_choose_view",
    "minigame_screen",
)
TRAVEL_INFO_VIEW_SUFFIXES: tuple[str, ...] = (
    "edu_travel_selection_info_view",
    "edu_chapter_blizzard_travel_selection_info_view",
)
# 95 种雪原 31xxx 商店道具轻量元数据内联回退（严守 DAG，禁止 hud_badges 导入 coach_catalogs）
BLIZZARD_STORE_ITEM_FALLBACK: dict[int, dict] = {
    31000: {"name": "精力饮料", "cat": "stamina", "orig_price": 30, "ps": 20, "rarity": "blue"},
    31001: {"name": "精力饮料+", "cat": "stamina", "orig_price": 50, "ps": 45, "rarity": "purple"},
    31002: {"name": "精力饮料++", "cat": "stamina", "orig_price": 70, "ps": 70, "rarity": "gold"},
    31007: {"name": "全能饮料", "cat": "stat", "orig_price": 70, "ppa_bucket": 2},
    31008: {"name": "全能饮料+", "cat": "stat", "orig_price": 110, "ppa_bucket": 3},
    31009: {"name": "全能饮料++", "cat": "stat", "orig_price": 150, "ppa_bucket": 4},
    31011: {"name": "专属饮料", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31012: {"name": "专属饮料+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31013: {"name": "专属饮料++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31015: {"name": "偶然饮料", "cat": "stat", "orig_price": 30, "uses_store_ppa": True, "ppa_bucket": 2},
    31016: {"name": "偶然饮料+", "cat": "stat", "orig_price": 50, "uses_store_ppa": True, "ppa_bucket": 3},
    31017: {"name": "偶然饮料++", "cat": "stat", "orig_price": 60, "uses_store_ppa": True, "ppa_bucket": 4},
    31019: {"name": "投射秘籍", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31020: {"name": "投射秘籍+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31021: {"name": "投射秘籍++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31023: {"name": "弹跳秘籍", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31024: {"name": "弹跳秘籍+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31025: {"name": "弹跳秘籍++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31027: {"name": "防守秘籍", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31028: {"name": "防守秘籍+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31029: {"name": "防守秘籍++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31031: {"name": "运控秘籍", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31032: {"name": "运控秘籍+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31033: {"name": "运控秘籍++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31035: {"name": "体能秘籍", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31036: {"name": "体能秘籍+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31037: {"name": "体能秘籍++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31039: {"name": "意识秘籍", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31040: {"name": "意识秘籍+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31041: {"name": "意识秘籍++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31043: {"name": "器材手册+", "cat": "bond", "orig_price": 100, "ps": 0, "rarity": "purple"},
    31044: {"name": "器材手册++", "cat": "bond", "orig_price": 110, "ps": 0, "rarity": "gold"},
    31045: {"name": "器材手册", "cat": "bond", "orig_price": 80, "ps": 0, "rarity": "blue"},
    31047: {"name": "大乐透", "cat": "gold", "orig_price": 60, "ps": 0, "rarity": "purple"},
    31049: {"name": "神之庇佑", "cat": "buff", "orig_price": 70, "state_id": 205, "ps": 0, "rarity": "blue"},
    31050: {"name": "神之庇佑+", "cat": "buff", "orig_price": 100, "state_id": 205, "ps": 0, "rarity": "purple"},
    31051: {"name": "神之庇佑++", "cat": "buff", "orig_price": 120, "state_id": 205, "ps": 0, "rarity": "gold"},
    31053: {"name": "酸奶", "cat": "stamina", "orig_price": 100, "ps": 60, "stat_delta": 10, "ppa_bucket": 3},
    31054: {"name": "酸奶+", "cat": "stamina", "orig_price": 130, "ps": 100, "stat_delta": 20, "ppa_bucket": 4},
    31056: {"name": "老板的赠礼(50金)", "cat": "free", "orig_price": 0, "ps": 0, "rarity": "purple"},
    31057: {"name": "老板的赠礼+(80金)", "cat": "free", "orig_price": 0, "ps": 0, "rarity": "gold"},
    31059: {"name": "怪味饮料", "cat": "stamina", "orig_price": 25, "ps": 15, "max_ps": 30, "is_gamble": True, "rarity": "blue"},
    31060: {"name": "怪味饮料+", "cat": "stamina", "orig_price": 40, "ps": 30, "max_ps": 60, "is_gamble": True, "rarity": "purple"},
    31061: {"name": "怪味饮料++", "cat": "stamina", "orig_price": 50, "ps": 45, "max_ps": 90, "is_gamble": True, "rarity": "gold"},
    31063: {"name": "大师课程", "cat": "teammate", "orig_price": 60, "ps": 0, "rarity": "blue"},
    31064: {"name": "大师课程+", "cat": "teammate", "orig_price": 100, "ps": 0, "rarity": "purple"},
    31065: {"name": "大师课程++", "cat": "teammate", "orig_price": 130, "ps": 0, "rarity": "gold"},
    31067: {"name": "器材指导书", "cat": "buff", "orig_price": 100, "state_id": 301, "ps": 0, "rarity": "purple"},
    31068: {"name": "器材指导书+", "cat": "buff", "orig_price": 130, "state_id": 302, "ps": 0, "rarity": "gold"},
    31070: {"name": "特训牛奶", "cat": "buff", "orig_price": 50, "state_id": 303, "ps": 0, "rarity": "purple"},
    31071: {"name": "特训牛奶+", "cat": "buff", "orig_price": 60, "state_id": 304, "ps": 0, "rarity": "gold"},
    31073: {"name": "苦味饮料", "cat": "stamina", "orig_price": 60, "ps": 80, "stat_delta": -10, "rarity": "purple"},
    31074: {"name": "苦味饮料+", "cat": "stamina", "orig_price": 100, "ps": 100, "stat_delta": -15, "rarity": "gold"},
    31076: {"name": "特调专属饮料", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31077: {"name": "特调专属饮料+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31078: {"name": "特调专属饮料++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31080: {"name": "投射教科书", "cat": "facility", "orig_price": 100, "ps": 0, "rarity": "purple"},
    31081: {"name": "投射教科书+", "cat": "facility", "orig_price": 150, "ps": 0, "rarity": "gold"},
    31083: {"name": "摇摆专属饮料", "cat": "stat", "orig_price": 60, "ppa_bucket": 2},
    31084: {"name": "摇摆专属饮料+", "cat": "stat", "orig_price": 100, "ppa_bucket": 3},
    31085: {"name": "双维特调饮++", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31087: {"name": "弹跳教科书", "cat": "facility", "orig_price": 100, "ps": 0, "rarity": "purple"},
    31088: {"name": "弹跳教科书+", "cat": "facility", "orig_price": 150, "ps": 0, "rarity": "gold"},
    31090: {"name": "防守教科书", "cat": "facility", "orig_price": 100, "ps": 0, "rarity": "purple"},
    31091: {"name": "防守教科书+", "cat": "facility", "orig_price": 150, "ps": 0, "rarity": "gold"},
    31093: {"name": "体能教科书", "cat": "facility", "orig_price": 100, "ps": 0, "rarity": "purple"},
    31094: {"name": "体能教科书+", "cat": "facility", "orig_price": 150, "ps": 0, "rarity": "gold"},
    31096: {"name": "运控教科书", "cat": "facility", "orig_price": 100, "ps": 0, "rarity": "purple"},
    31097: {"name": "运控教科书+", "cat": "facility", "orig_price": 150, "ps": 0, "rarity": "gold"},
    31099: {"name": "意识教科书", "cat": "facility", "orig_price": 100, "ps": 0, "rarity": "purple"},
    31100: {"name": "意识教科书+", "cat": "facility", "orig_price": 150, "ps": 0, "rarity": "gold"},
    31103: {"name": "器材指导教程", "cat": "buff", "orig_price": 100, "state_id": 337, "ps": 0, "rarity": "purple"},
    31104: {"name": "器材指导教程+", "cat": "buff", "orig_price": 120, "state_id": 337, "ps": 0, "rarity": "gold"},
    31106: {"name": "同心护符", "cat": "buff", "orig_price": 100, "state_id": 420, "ps": 0, "rarity": "purple"},
    31108: {"name": "奇妙投射秘籍", "cat": "stat", "orig_price": 45, "ppa_bucket": 2},
    31109: {"name": "奇妙投射秘籍+", "cat": "stat", "orig_price": 60, "ppa_bucket": 3},
    31110: {"name": "奇妙投射秘籍++", "cat": "stat", "orig_price": 70, "ppa_bucket": 4},
    31112: {"name": "奇妙弹跳秘籍", "cat": "stat", "orig_price": 45, "ppa_bucket": 2},
    31113: {"name": "奇妙弹跳秘籍+", "cat": "stat", "orig_price": 60, "ppa_bucket": 3},
    31114: {"name": "奇妙弹跳秘籍++", "cat": "stat", "orig_price": 70, "ppa_bucket": 4},
    31116: {"name": "奇妙防守秘籍", "cat": "stat", "orig_price": 45, "ppa_bucket": 2},
    31117: {"name": "奇妙防守秘籍+", "cat": "stat", "orig_price": 60, "ppa_bucket": 3},
    31118: {"name": "奇妙防守秘籍++", "cat": "stat", "orig_price": 70, "ppa_bucket": 4},
    31120: {"name": "奇妙运控秘籍", "cat": "stat", "orig_price": 45, "ppa_bucket": 2},
    31121: {"name": "奇妙运控秘籍+", "cat": "stat", "orig_price": 60, "ppa_bucket": 3},
    31122: {"name": "奇妙运控秘籍++", "cat": "stat", "orig_price": 70, "ppa_bucket": 4},
    31124: {"name": "奇妙体能秘籍", "cat": "stat", "orig_price": 45, "ppa_bucket": 2},
    31125: {"name": "奇妙体能秘籍+", "cat": "stat", "orig_price": 60, "ppa_bucket": 3},
    31126: {"name": "奇妙体能秘籍++", "cat": "stat", "orig_price": 70, "ppa_bucket": 4},
    31128: {"name": "奇妙意识秘籍", "cat": "stat", "orig_price": 45, "ppa_bucket": 2},
    31129: {"name": "奇妙意识秘籍+", "cat": "stat", "orig_price": 60, "ppa_bucket": 3},
    31130: {"name": "奇妙意识秘籍++", "cat": "stat", "orig_price": 70, "ppa_bucket": 4},
    31200: {"name": "牧场牛奶", "cat": "stamina", "orig_price": 70, "ps": 60, "stat_delta": 30, "ppa_bucket": 3},
    31202: {"name": "招牌三明治", "cat": "stat", "orig_price": 150, "ppa_bucket": 4},
    31204: {"name": "自选三明治", "cat": "stat", "orig_price": 130, "ppa_bucket": 4},
    31206: {"name": "盲盒三明治", "cat": "stat", "orig_price": 60, "ppa_bucket": 4},
    31208: {"name": "年货福袋", "cat": "stat", "orig_price": 0, "is_free_gift": True, "gold_gain": 20, "ppa_bucket": 4},
    31212: {"name": "巧克力夹心薄饼", "cat": "stamina", "orig_price": 130, "ps": 120, "stat_delta": 30, "ppa_bucket": 4},
    31216: {"name": "拉丝昆布汁", "cat": "stat", "orig_price": 50, "ppa_bucket": 4},
    31218: {"name": "烤甘薯", "cat": "stat", "orig_price": 60, "ps_cap_delta": 10, "rarity": "gold"},
    31220: {"name": "苦荞茶", "cat": "stat", "orig_price": 100, "ps_cap_delta": -10, "ppa_bucket": 4},
    31222: {"name": "买5赠礼(随机+20)", "cat": "stat", "orig_price": 0, "is_free_gift": True, "ppa_bucket": 2},
    31223: {"name": "神秘补给箱(随机+30)", "cat": "stat", "orig_price": 0, "is_free_gift": True, "ppa_bucket": 3},
    31224: {"name": "神秘补给箱(随机+40)", "cat": "stat", "orig_price": 0, "is_free_gift": True, "ppa_bucket": 4},
    31226: {"name": "神秘补给箱(随机+40)", "cat": "stat", "orig_price": 0, "is_free_gift": True, "ppa_bucket": 4},
    31227: {"name": "买5赠礼(随机+30)", "cat": "stat", "orig_price": 0, "is_free_gift": True, "ppa_bucket": 2},
    31228: {"name": "神秘补给箱(随机+45)", "cat": "stat", "orig_price": 0, "is_free_gift": True, "ppa_bucket": 3},
    31229: {"name": "豪华补给箱(随机+60)", "cat": "stat", "orig_price": 0, "is_free_gift": True, "ppa_bucket": 4},
    31231: {"name": "豪华补给箱(随机+60)", "cat": "stat", "orig_price": 0, "is_free_gift": True, "ppa_bucket": 4},
}
# 由内联回退表派生原价兜底（仅在 item["orig_price"] 为 None 且 catalog 未提供 orig_price 时查询）
BLIZZARD_DEFAULT_ORIG_PRICES: dict[int, int] = {
    iid: int(meta["orig_price"]) for iid, meta in BLIZZARD_STORE_ITEM_FALLBACK.items()
}
ARASHIYAMA_CHAR_ID: int = 1041
_WEEKEND_ACT_SHORT_LABELS: dict[int, str] = {
    0: "加训",
    1: "公园",
    3: "街机",
    6: "扭蛋",
    8: "打工",
    9: "湖边步道",
    10: "渔港食堂",
    11: "林中小屋",
    12: "商业街",
}
_WEEKEND_ACT_MAIN_LABELS: dict[int, str] = {
    1: "公园出行",
    3: "街机",
    6: "扭蛋机",
    8: "餐厅打工",
    9: "湖边步道",
    10: "渔港食堂",
    11: "林中小屋",
    12: "商业街",
}
# 去说教/防老剧本串味过滤词（仅作雪原外部提示安全过滤）
_BLIZZARD_FILTER_TIP_SUBSTRS: tuple[str, ...] = (
    "哨子",
    "ID70",
    "ID71",
    "49R",
    "49回合",
    "禁选",
    "禁买",
    "务必",
    "千万别",
    "勿买",
    "漏借",
    "马后炮",
)


def is_blizzard_chapter(state: Optional[dict]) -> bool:
    """判定当前是否处于新赛季「雪原越冬合训」(chapter_cfg_id in (6, 7))；老剧本 ch5 与缺省返回 False。"""
    if not isinstance(state, dict):
        return False
    try:
        return int(state.get("chapter_cfg_id", 5) or 5) in BLIZZARD_CHAPTER_IDS
    except (TypeError, ValueError):
        return False


def is_view_occluding_hud(view_name: object) -> bool:
    """轻量判定某视图名是否属于雪原常驻非遮挡视图（确保 basecamp_entry_sidebar 永不误判遮挡）。"""
    vs = str(view_name or "").strip().rsplit(".", 1)[-1]
    if not vs or vs in BLIZZARD_NON_OCCLUDING_VIEWS:
        return False
    return False if vs in TRAIN_MAIN_VIEW_SUFFIXES or vs in STORE_VIEW_SUFFIXES else vs in (
        "edu_chapter_blizzard_train_loading_view",
        "edu_chapter_blizzard_effect_animation_popup_view",
        "edu_chapter_blizzard_building_upgrade_view",
        "edu_chapter_blizzard_week_summarize_view",
        "edu_chapter_blizzard_witch_burst_start_view",
        "edu_chapter_blizzard_incoming_view",
        "edu_chapter_blizzard_select_view",
        "edu_chapter_blizzard_travel_selection_info_view",
    )


def _is_final_match_round(state: Optional[dict]) -> bool:
    """判定是否已进入终局决赛回合（ch7 普通 43R、ch6 大师 49R、ch5 老剧本严格维持 >=49）。"""
    if not isinstance(state, dict):
        return False
    exp_r = int(state.get("exp_round", 0) or 0)
    if is_blizzard_chapter(state):
        cid = int(state.get("chapter_cfg_id", 7) or 7)
        final_exp = 43 if cid == 7 else 49
        if exp_r >= final_exp:
            return True
        lr = state.get("left_round")
        if lr is not None and int(state.get("round_type", 1) or 1) == 3:
            try:
                return int(lr) == 0
            except (TypeError, ValueError):
                return False
        return False
    return exp_r >= 49


def _store_chapter_family(state: Optional[dict]) -> str:
    """将状态归一化为商店剧本族（`'blizzard'` / `'ch5'` / `'other'`）；无状态兼容 `'ch5'`，严守零反向 import。"""
    if is_blizzard_chapter(state):
        return "blizzard"
    if not isinstance(state, dict):
        return "ch5"
    try:
        ch_id = int(state.get("chapter_cfg_id", 5) or 5)
    except (TypeError, ValueError):
        ch_id = 5
    return "ch5" if ch_id == 5 else "other"


def _is_legacy_shira_item_id(iid: int, state: Optional[dict] = None) -> bool:
    """判定商店 30001..30099 是否属于白神专属商品：老剧本 ch5 放行；雪原及未来未知章节仅当阵容实含 1045 白神时放行，不含时严禁误报。"""
    iid_i = int(iid or 0)
    if not (30001 <= iid_i <= 30099):
        return False
    if _store_chapter_family(state) == "ch5":
        return True
    if not isinstance(state, dict):
        return False
    main_id = int(state.get("main_char_id") or 0)
    tm_ids = state.get("teammate_char_ids") or []
    return (main_id == 1045) or any(int(c or 0) == 1045 for c in tm_ids)


def _get_effective_store_catalog(catalog: Optional[dict], state: Optional[dict]) -> dict:
    """
    按剧本合并商店道具目录（严守「静态表 > 公共众包 overlay > 本机视觉学习表」优先级，只补未知、绝不覆写已知）：
    - 雪原剧本下合并内联回退表 `BLIZZARD_STORE_ITEM_FALLBACK`（严守 DAG 零反向导入 `coach_catalogs`）及外部显式目录；
    - 仅当某 `iid` 未命中静态表时，依次补入单向注入的 `crowd_dict` overlay（含 `"other"` 未来赛季桶）与同剧本族 `state["blizzard_store_learned_map"]`。
    """
    base = catalog if isinstance(catalog, dict) else {}
    fam = _store_chapter_family(state)
    if fam == "blizzard":
        merged = dict(BLIZZARD_STORE_ITEM_FALLBACK)
        merged.update(base)
    else:
        merged = dict(base)

    if fam:
        ov_fn = get_registered_hud_callback("get_overlay_store_items_fn")
        if callable(ov_fn):
            try:
                ov_map = ov_fn(fam)
                if isinstance(ov_map, dict):
                    for k_ov, v_ov in ov_map.items():
                        try:
                            iid_ov = int(k_ov)
                        except (TypeError, ValueError):
                            continue
                        if iid_ov > 0 and iid_ov not in merged and isinstance(v_ov, dict):
                            merged[iid_ov] = dict(v_ov)
            except Exception:
                pass

    if isinstance(state, dict):
        learned = state.get("blizzard_store_learned_map")
        if isinstance(learned, dict) and learned:
            for k_l, v_l in learned.items():
                try:
                    iid_l = int(k_l)
                except (TypeError, ValueError):
                    continue
                if iid_l <= 0 or iid_l in merged or not isinstance(v_l, dict):
                    continue
                ent_fam = str(v_l.get("chapter_family") or "").strip().lower()
                if ent_fam and fam and ent_fam != fam:
                    continue
                merged[iid_l] = dict(v_l)

    return merged


def clean_store_item_display_name(name: str) -> str:
    """剥离目录名中自带的说明性括号后缀（如 '(50金)' / '(随机+20)'），保留游戏内完整原名与 '+'/'++' 后缀。"""
    s = str(name or "").strip()
    if not s:
        return ""
    return re.sub(r"\((?:随机[+-]?\d+|\d+金)\)$", "", s).strip()


_PPA_BUCKET_TO_RARITY: dict[int, str] = {
    2: "blue",
    3: "purple",
    4: "gold",
    5: "rainbow",
}
_VALID_STORE_RARITIES: frozenset[str] = frozenset(_PPA_BUCKET_TO_RARITY.values())


def _build_unique_store_item_name_rarity() -> dict[str, str]:
    """从已核验 `rarity` / `ppa_bucket` 的静态表派生唯一名称→品质映射（同名跨档如 `神秘补给箱` 自动剔除，零猜测）。"""
    buckets_by_name: dict[str, set[str]] = {}
    for meta in BLIZZARD_STORE_ITEM_FALLBACK.values():
        rar = str(meta.get("rarity") or "").strip().lower()
        if rar not in _VALID_STORE_RARITIES:
            b = meta.get("ppa_bucket")
            rar = _PPA_BUCKET_TO_RARITY.get(int(b), "") if b is not None else ""
        if not rar:
            continue
        cn = clean_store_item_display_name(str(meta.get("name") or ""))
        if cn:
            buckets_by_name.setdefault(cn, set()).add(rar)
    # 兼容游戏内「老板的馈赠」与目录名「老板的赠礼」双写法
    buckets_by_name.setdefault("老板的馈赠", set()).add("purple")
    buckets_by_name.setdefault("老板的馈赠+", set()).add("gold")
    return {nm: next(iter(rset)) for nm, rset in buckets_by_name.items() if len(rset) == 1}


_UNIQUE_STORE_ITEM_NAME_RARITY: dict[str, str] = _build_unique_store_item_name_rarity()


def resolve_store_item_rarity(
    iid: int = 0,
    *,
    name: str = "",
    catalog: Optional[dict] = None,
    state: Optional[dict] = None,
    explicit_rarity: str = "",
) -> str:
    """
    解析商店道具的游戏内品质色键（'blue' / 'purple' / 'gold' / 'rainbow'，未实锤返回 ''，严禁凭 '+' 后缀瞎猜）：
    1. 显式传入的 `explicit_rarity`（若有效）优先；
    2. 按 `iid` 查询合并目录（及雪原静态回退表）中的 `rarity` 或实锤 `ppa_bucket` (2=blue/3=purple/4=gold/5=rainbow)；
    3. 老剧本 `10xx` 同名道具或无 `iid` 文本回退时，仅在展示名唯一对应单一已核验品质时复用（同名跨档不猜）。
    """
    exp = str(explicit_rarity or "").strip().lower()
    if exp in _VALID_STORE_RARITIES:
        return exp

    try:
        iid_i = int(iid or 0)
    except (TypeError, ValueError):
        iid_i = 0

    meta: Optional[dict] = None
    if iid_i > 0:
        eff = _get_effective_store_catalog(catalog, state)
        cand = eff.get(iid_i)
        if isinstance(cand, dict):
            meta = cand
        elif (state is None or is_blizzard_chapter(state)) and iid_i in BLIZZARD_STORE_ITEM_FALLBACK:
            meta = BLIZZARD_STORE_ITEM_FALLBACK[iid_i]

    if isinstance(meta, dict):
        m_rar = str(meta.get("rarity") or "").strip().lower()
        if m_rar in _VALID_STORE_RARITIES:
            return m_rar
        b = meta.get("ppa_bucket")
        if b is not None:
            try:
                rar = _PPA_BUCKET_TO_RARITY.get(int(b), "")
                if rar:
                    return rar
            except (TypeError, ValueError):
                pass
        if not name:
            name = str(meta.get("name") or "")

    cn = clean_store_item_display_name(str(name or ""))
    if cn:
        cn_base = re.sub(r"[×xX]\d+$", "", cn).strip()
        if cn_base in _UNIQUE_STORE_ITEM_NAME_RARITY:
            return _UNIQUE_STORE_ITEM_NAME_RARITY[cn_base]
    return ""


_SHIRAKAMI_FREE_ITEM_IDS: frozenset[int] = frozenset(
    list(range(30001, 30008))
    + list(range(30015, 30022))
    + list(range(30029, 30036))
    + list(range(30043, 30050))
)
_SHIRAKAMI_SUPER_DRINK_PS: dict[int, int] = {
    30063: 70,  # 2★ 超·白神特制饮料（原价 30 金、占岚山补货槽，精力 +70）
}


def _is_shirakami_free_item_id(iid: int) -> bool:
    """判定 30001..30099 是否属于白神 0★ 免费特供 28-ID 精确池（不占岚山补货槽）。"""
    return int(iid or 0) in _SHIRAKAMI_FREE_ITEM_IDS


def _resolve_shirakami_item_name(iid: int, is_free: bool) -> str:
    """解析 1045 白神时久专属商品实锤原名（0★ 四大特供 4/4 + 2★ 超·白神特制饮料 30063）。"""
    iid_i = int(iid or 0)
    if iid_i in _SHIRAKAMI_SUPER_DRINK_PS:
        return "超·白神特制饮料"
    if is_free and _is_shirakami_free_item_id(iid_i):
        if 30001 <= iid_i <= 30007:
            return "白神的训练手册"
        if 30015 <= iid_i <= 30021:
            return "白神的馈赠"
        if 30029 <= iid_i <= 30035:
            return "白神的笔记"
        if 30043 <= iid_i <= 30049:
            return "白神特制饮料"
        return "白神强力商品"
    return "白神超强力商品"


def _is_shirakami_free_rec_buy(
    b: dict,
    iid: int,
    price_map: Optional[dict[int, int]] = None,
) -> bool:
    """判定周末推荐购买项是否对应白神 0★ 免费特供（兼容 0 金白神特制饮料 30043..30049 走 cat='stamina'）。"""
    cat = str(b.get("cat") or "")
    if cat == "free":
        return True
    iid_i = int(iid or 0)
    if not _is_shirakami_free_item_id(iid_i):
        return False
    p = price_map.get(iid_i) if isinstance(price_map, dict) else None
    if p is None and b.get("price") is not None:
        p = int(b.get("price") or 0)
    if p is not None:
        return int(p) == 0
    return cat == "stamina" and (30043 <= iid_i <= 30049)


def _resolve_store_item_label(
    iid: int,
    price: int,
    catalog: Optional[dict],
    state: Optional[dict],
) -> str:
    """安全解析商店商品展示名；雪原优先查 BLIZZARD_STORE_ITEM_CATALOG，未收录 31xxx/30xxx 保持中性编号提示，绝不套用老剧本名。"""
    eff_cat = _get_effective_store_catalog(catalog, state)
    meta = eff_cat.get(iid, {}) if isinstance(eff_cat, dict) else {}
    nm = clean_store_item_display_name(str(meta.get("name") or meta.get("short") or "").strip())
    if nm:
        return nm
    if _is_legacy_shira_item_id(iid, state):
        return _resolve_shirakami_item_name(iid, price == 0 and _is_shirakami_free_item_id(iid))
    if is_blizzard_chapter(state):
        if 31000 <= iid <= 31999:
            return f"道具#{iid}"
        if 30000 <= iid <= 30999:
            return f"商品#{iid}"
    return f"#{iid}"


def resolve_store_item_orig_price(
    item: Optional[dict],
    catalog: Optional[dict] = None,
    state: Optional[dict] = None,
) -> Optional[int]:
    """
    严格解析商店商品原价：
    1. 优先读取 item["orig_price"]（非 None 即信，兼容协议显式下发或测试桩）；
    2. 次选 catalog[id]["orig_price"]（含外部注入的 BLIZZARD_STORE_ITEM_CATALOG）；
    3. 兜底查询内置 95 种 31xxx 原价表；
    4. 阵容含白神时，2★ 白神超强力商品（30001..30099 非 0★ 28-ID 池，如 30057）原价固定 30 金；
    5. 未收录项返回 None（保守不误判为可补货）。
    """
    if not isinstance(item, dict):
        return None
    raw_orig = item.get("orig_price")
    if raw_orig is not None:
        try:
            return max(0, int(raw_orig))
        except (TypeError, ValueError):
            pass
    try:
        iid = int(item.get("id", 0) or 0)
    except (TypeError, ValueError):
        return None
    if iid <= 0:
        return None
    eff_cat = _get_effective_store_catalog(catalog, state)
    if isinstance(eff_cat, dict):
        meta = eff_cat.get(iid) or {}
        cat_orig = meta.get("orig_price")
        if cat_orig is not None:
            try:
                return max(0, int(cat_orig))
            except (TypeError, ValueError):
                pass
    if (state is None or is_blizzard_chapter(state)) and iid in BLIZZARD_DEFAULT_ORIG_PRICES:
        return BLIZZARD_DEFAULT_ORIG_PRICES[iid]
    if isinstance(state, dict) and _is_legacy_shira_item_id(iid, state):
        ip = int(item.get("price", 0) or 0)
        if ip == 0 and _is_shirakami_free_item_id(iid):
            return 0
        if 0 <= ip <= 35:
            return 30
    return None


def can_trigger_arashiyama_restock(
    item: Optional[dict],
    catalog: Optional[dict] = None,
    state: Optional[dict] = None,
) -> bool:
    """
    判定某商品是否满足岚山吟子补货触发条件：严格按 **orig_price > 0** 判定。
    兼容 2★ 白神原价 30 金被名雪减至 0 金（price=0, orig_price=30 或 30057 缺 orig_price）仍合法触发补货；
    原价 0（如 31056/31057/31222 与白神 0★ 免费 28 ID）及未收录未知原价项均返回 False。
    """
    orig = resolve_store_item_orig_price(item, catalog=catalog, state=state)
    return bool(orig is not None and orig > 0)


def _has_arashiyama_in_lineup(state: Optional[dict]) -> bool:
    """判定当前阵容（主练或队友）是否携带 1041 岚山吟子。"""
    if not isinstance(state, dict):
        return False
    for key in ("pre_edu_char_id", "main_char_id", "char_id"):
        try:
            if int(state.get(key) or 0) == ARASHIYAMA_CHAR_ID:
                return True
        except (TypeError, ValueError):
            pass
    for tid in (state.get("teammate_char_ids") or ()):
        try:
            if int(tid or 0) == ARASHIYAMA_CHAR_ID:
                return True
        except (TypeError, ValueError):
            pass
    return False


def build_blizzard_shop_status_summary(
    state: Optional[dict],
    catalog: Optional[dict] = None,
) -> dict:
    """
    提取雪原商店两大新状态的结构化摘要（零焦虑、平静客观）：
    - buy_cnt / buy_threshold / gift_ready / gift_text：买 5 送 0 元 31222 进度
    - has_arashiyama / show_restock / restock_total / restockable_cnt / zero_price_restockable_cnt / restock_text：岚山补货状态
    """
    st = state if isinstance(state, dict) else {}
    thr = BLIZZARD_STORE_FREE_GIFT_THRESHOLD
    buy_cnt = max(0, int(st.get("normal_store_buy_cnt", 0) or 0))
    gift_ready = buy_cnt >= thr
    if gift_ready:
        gift_text = f"赠礼已达成 {buy_cnt}/{thr}"
        gift_short = f"买5赠礼{buy_cnt}/{thr}(已满)"
    elif buy_cnt == thr - 1:
        gift_text = f"差1件送免费礼 ({buy_cnt}/{thr})"
        gift_short = f"买5赠礼{buy_cnt}/{thr}"
    else:
        gift_text = f"进度 {buy_cnt}/{thr} (满{thr}送免费礼)"
        gift_short = f"买5赠礼{buy_cnt}/{thr}"

    raw_restock = st.get("item_restock_tbl")
    restock_tbl = raw_restock if isinstance(raw_restock, dict) else {}
    restock_total = 0
    for v in restock_tbl.values():
        try:
            restock_total += max(0, int(v or 0))
        except (TypeError, ValueError):
            continue

    has_arashiyama = _has_arashiyama_in_lineup(st)
    show_restock = bool(has_arashiyama or restock_total > 0)

    restockable_cnt = 0
    zero_price_restockable_cnt = 0
    restockable_ids: list[int] = []
    frozen_cnt = 0
    deferred_gift_names: list[str] = []
    deferred_gift_has_ppa = False
    deferred_gift_has_known = False
    for it in (st.get("store_items") or []):
        if not isinstance(it, dict):
            continue
        try:
            inum = int(it.get("num", 0) or 0)
            iprice = int(it.get("price", 0) or 0)
            iid = int(it.get("id", 0) or 0)
        except (TypeError, ValueError):
            continue
        if inum <= 0:
            continue
        if bool(it.get("frozen", False)):
            frozen_cnt += 1
            continue
        if _is_blizzard_deferred_free_gift_for_hud(it, st, catalog):
            nm_dg = _resolve_store_item_label(iid, iprice, catalog or {}, st)
            if nm_dg not in deferred_gift_names:
                deferred_gift_names.append(nm_dg)
            meta_dg = _get_effective_store_catalog(catalog, st).get(iid)
            if (
                meta_dg
                or (iid in BLIZZARD_STORE_FREE_GIFT_IDS)
                or (_is_legacy_shira_item_id(iid, st) and _is_shirakami_free_item_id(iid))
            ):
                deferred_gift_has_known = True
            if not (
                (_is_legacy_shira_item_id(iid, st) and (30015 <= iid <= 30021))
                or iid in (31056, 31057)
            ):
                deferred_gift_has_ppa = True
        if can_trigger_arashiyama_restock(it, catalog=catalog, state=st):
            restockable_cnt += 1
            restockable_ids.append(iid)
            if iprice == 0:
                zero_price_restockable_cnt += 1

    r_parts: list[str] = []
    if restock_total > 0:
        r_parts.append(f"已补{restock_total}次")
    if restockable_cnt > 0:
        if zero_price_restockable_cnt > 0:
            r_parts.append(f"可补{restockable_cnt}件(含{zero_price_restockable_cnt}件0金)")
        else:
            r_parts.append(f"可补{restockable_cnt}件")
    elif restock_total == 0:
        r_parts.append("当前无原价可补项")
    restock_text = " · ".join(r_parts)

    has_deferred_gift = bool(deferred_gift_names)
    deferred_gift_badge = ""
    if has_deferred_gift:
        if not deferred_gift_has_known:
            deferred_gift_badge = "商店｜未收录0金留刷店前看"
            gift_text = "未收录0金货可留刷店前看"
        else:
            exp_r_now = int(st.get("exp_round", 0) or 0)
            rt_now = int(st.get("round_type", 1) or 1)
            is_w2_to_w6_sun = 14 <= exp_r_now <= 42 and (exp_r_now - 1) % 7 == 6
            is_w2_to_w6_sat = (
                rt_now == 2
                and 13 <= exp_r_now < 43
                and not is_w2_to_w6_sun
                and int(st.get("weekend_day", 1) or 1) == 1
            )
            if is_w2_to_w6_sat:
                reason_text = "周日与商店货架一趟清"
                deferred_gift_badge = "商店｜赠礼留周日一起领"
                gift_text = f"0金礼留周日一起领({reason_text})"
            else:
                if exp_r_now >= 43 and deferred_gift_has_ppa and not _has_pending_blizzard_shop_ppa_growth_for_hud(st):
                    reason_text = "等周二刷店前统筹"
                else:
                    reason_text = "等餐车建筑加成" if deferred_gift_has_ppa else "等刷店前事件加成"
                if exp_r_now <= 8 or exp_r_now >= 43 or rt_now == 2:
                    deferred_gift_badge = "商店｜赠礼留刷店前领"
                    gift_text = f"0金礼留刷店前领({reason_text})"
                else:
                    deferred_gift_badge = "商店｜赠礼留周末领"
                    gift_text = f"0金礼可留周末领({reason_text})"

    return {
        "buy_cnt": buy_cnt,
        "buy_threshold": thr,
        "gift_ready": gift_ready,
        "has_deferred_gift": has_deferred_gift,
        "deferred_gift_badge": deferred_gift_badge,
        "deferred_gift_names": deferred_gift_names,
        "gift_text": gift_text,
        "gift_short": gift_short,
        "has_arashiyama": has_arashiyama,
        "show_restock": show_restock,
        "restock_total": restock_total,
        "restockable_cnt": restockable_cnt,
        "zero_price_restockable_cnt": zero_price_restockable_cnt,
        "restockable_ids": restockable_ids,
        "restock_text": restock_text,
        "frozen_cnt": frozen_cnt,
        "frozen_text": f"{frozen_cnt}格(≥-20°C解冻)" if frozen_cnt > 0 else "",
    }


def _build_blizzard_store_status_specs(
    state: dict,
    catalog: Optional[dict] = None,
    *,
    rx: float = 0.972,
    ry: float = 0.118,
    step_ry: float = 0.044,
) -> tuple[list[dict], dict]:
    """
    提取雪原商店状态摘要供 HUD 排序/文案决策使用。
    游戏内商店界面已原生展示「本期商店已补给：X/6 次」横幅与单格「补给」标牌，
    常客回馈与冰封状态同样已在画面直观可见，故右上角不再绘制重复的纯信息状态胶囊。
    """
    summary = build_blizzard_shop_status_summary(state, catalog=catalog)
    return [], summary


def _extract_blizzard_lamp_trammel(state: dict) -> Optional[int]:
    """若当前局携带薪火之灯 11010，返回其熟度 (0..100)；未携带返回 None。"""
    if not isinstance(state, dict):
        return None
    raw_lt = state.get("lamp_trammel")
    has_lamp = False
    if raw_lt is not None and int(raw_lt or 0) > 0:
        has_lamp = True
    if not has_lamp:
        c2c = state.get("supactor_card_to_cfg") or {}
        if isinstance(c2c, dict) and BLIZZARD_LAMP_CFG_ID in c2c.values():
            has_lamp = True
    if not has_lamp:
        s_tram = state.get("supactor_trammel") or {}
        if isinstance(s_tram, dict) and BLIZZARD_LAMP_CFG_ID in s_tram:
            has_lamp = True
    if not has_lamp and int(state.get("lamp_awake_level", 0) or 0) > 0:
        has_lamp = True
    if not has_lamp:
        return None
    if raw_lt is not None:
        return max(0, int(raw_lt or 0))
    s_tram = state.get("supactor_trammel") or {}
    if isinstance(s_tram, dict) and BLIZZARD_LAMP_CFG_ID in s_tram:
        return max(0, int(s_tram.get(BLIZZARD_LAMP_CFG_ID, 0) or 0))
    return 0


_BLIZZARD_REDUNDANT_TROUGH_SUBSTRS: tuple[str, ...] = (
    "暴风雪",
    "温泉合宿",
    "雪灯祭爆发",
    "最后平日训",
    "°C",
    "极寒",
    "严寒",
    "最省",
)


def _compact_blizzard_trough_tip(raw_seg: str) -> tuple[str, bool]:
    """将雪原平日隐藏前瞻/商店Buff压缩为极简顶栏短语，返回 (文本, 是否高亮提醒)。"""
    seg = re.sub(r"^[\s🏮♨️❄️🏁🏆🎁⚡🛒🛍️🛍💡🔥🌡️]+", "", str(raw_seg or "")).strip()
    if not seg:
        return "", False
    if any(bad in seg for bad in _BLIZZARD_FILTER_TIP_SUBSTRS):
        return "", False
    if "薪火之灯50熟" in seg:
        return "下训灯50+40体", True
    if "薪火之灯70熟" in seg:
        return "下训灯70+60体", True
    if "薪火之灯满熟" in seg:
        return "下训灯100+70体", True
    if any(red in seg for red in _BLIZZARD_REDUNDANT_TROUGH_SUBSTRS):
        return "", False
    is_hi = (
        any(k in seg for k in ("买药", "囤药", "必买", "先买", "顺手买", "免费", "急救", "低体可买"))
        or bool(re.search(r"(?<!\d)0金", seg))
        or bool(re.search(r"保\d+体", seg))
    )
    return seg[:20], is_hi


def build_blizzard_weekday_trough_line(
    state: dict,
    scored: list,
    *,
    include_shop: bool = True,
    format_weekday_hud_tips_fn: Optional[Callable] = None,
    strategy: Optional[dict] = None,
) -> str:
    """
    构建雪原剧本平日顶栏极简情报（与老剧本对齐：不重复展示游戏左侧面板已可见的温度与建筑进度）。
    仅展示主界面不可见的隐藏关键信息：薪火之灯 11010 熟度 · 下训灯回体前瞻 / 生效商店 Buff。
    """
    rnd = int(state.get("round", 1) or 1)
    tag = f"{rnd:02d}训"
    parts: list[str] = []

    # 1. 薪火之灯 11010 熟度进度（游戏主界面不可见，对齐老剧本哨子熟度）
    lamp_tram = _extract_blizzard_lamp_trammel(state)
    if lamp_tram is not None:
        l_color = "#0B966C" if lamp_tram >= 100 else "#1B5BFF"
        parts.append(f"灯<span foreground='{l_color}'>{lamp_tram}/100</span>")

    # 2. 隐藏前瞻与生效商店 Buff（如薪火之灯 50/70/100 熟下训回体、商店持续 Buff 剩余天数；过滤左侧已见冗余信息与老剧本串味）
    if format_weekday_hud_tips_fn:
        try:
            raw_tips = (
                _call_with_optional_strategy(
                    format_weekday_hud_tips_fn,
                    state,
                    scored,
                    strategy=strategy,
                    include_shop=include_shop,
                )
                or []
            )
            added_tips = 0
            for t in raw_tips:
                ct = strip_markup_to_clean_text(t)
                if not ct:
                    continue
                for raw_seg in re.split(r"\s+·\s+", ct):
                    short_tip, is_hi = _compact_blizzard_trough_tip(raw_seg)
                    if not short_tip:
                        continue
                    t_color = "#E03A12" if is_hi else HUD_TEXT_INK
                    parts.append(f"<span foreground='{t_color}'>{html.escape(short_tip)}</span>")
                    added_tips += 1
                    if added_tips >= 2:
                        break
                if added_tips >= 2:
                    break
        except Exception:
            pass

    if not parts:
        return f"{tag}｜<span foreground='{HUD_TEXT_INK}'>雪原参谋就绪</span>"
    sep = f"<span foreground='{HUD_TEXT_MUTED}'> · </span>"
    return f"{tag}｜{sep.join(parts)}"


# style_key: (grad_top_rgb, grad_bot_rgb, border_rgba, default_left_fg, default_right_fg)
ACCENT_PALETTES = {
    "best": (
        (255 / 255.0, 81 / 255.0, 38 / 255.0),   # #FF5126 炽热篮球橙红
        (224 / 255.0, 58 / 255.0, 18 / 255.0),   # #E03A12 深橙（配 #FFB703 冠军金斜切饰条）
        HUD_INK_STROKE_RGBA,
        "#FFFFFF",
        HUD_TEXT_INK,
    ),
    "second": (
        (27 / 255.0, 91 / 255.0, 255 / 255.0),   # #1B5BFF 运动宝蓝
        (17 / 255.0, 57 / 255.0, 166 / 255.0),   # #1139A6 深宝蓝
        HUD_INK_STROKE_RGBA,
        "#FFFFFF",
        HUD_TEXT_INK,
    ),
    "shop": (
        (18 / 255.0, 184 / 255.0, 134 / 255.0),  # #12B886 薄荷绿
        (11 / 255.0, 150 / 255.0, 108 / 255.0),  # #0B966C 深薄荷
        HUD_INK_STROKE_RGBA,
        "#FFFFFF",
        HUD_TEXT_INK,
    ),
    "warn": (
        (240 / 255.0, 62 / 255.0, 90 / 255.0),   # #F03E5A 警示莓红
        (201 / 255.0, 36 / 255.0, 66 / 255.0),   # #C92442 深莓红
        HUD_INK_STROKE_RGBA,
        "#FFFFFF",
        "#9F1239",
    ),
    "mismatch": (
        (245 / 255.0, 158 / 255.0, 11 / 255.0),  # #F59E0B 暖琥珀提示（区分硬性空转红 warn）
        (217 / 255.0, 119 / 255.0, 6 / 255.0),   # #D97706 深琥珀
        HUD_INK_STROKE_RGBA,
        "#FFFFFF",
        "#92400E",
    ),
    "dup": (
        (108 / 255.0, 125 / 255.0, 156 / 255.0),  # #6C7D9C 辅助灰蓝
        (67 / 255.0, 83 / 255.0, 112 / 255.0),    # #435370 次级墨蓝
        (20 / 255.0, 35 / 255.0, 66 / 255.0, 0.90),
        "#FFFFFF",
        HUD_TEXT_SECONDARY,
    ),
    "unknown": (
        (34 / 255.0, 167 / 255.0, 255 / 255.0),  # #22A7FF 清透天蓝
        (27 / 255.0, 91 / 255.0, 255 / 255.0),   # #1B5BFF 运动宝蓝
        HUD_INK_STROKE_RGBA,
        "#FFFFFF",
        HUD_TEXT_SECONDARY,
    ),
    "muted": (
        (108 / 255.0, 125 / 255.0, 156 / 255.0),
        (82 / 255.0, 98 / 255.0, 128 / 255.0),
        (20 / 255.0, 35 / 255.0, 66 / 255.0, 0.88),
        "#FFFFFF",
        HUD_TEXT_MUTED,
    ),
}

# 商店道具品质色板（方案 A · 轻量品阶锚点：右半边保持统一奶白底避免与左半边行动色撞色，仅以底部品阶细彩条 + 高对比度品阶商品名 + 统一中性价签区分蓝/紫/金）
STORE_ITEM_RARITY_PALETTES: dict[str, dict] = {
    "blue": {
        "accent_rgb": (14 / 255.0, 165 / 255.0, 233 / 255.0),   # #0EA5E9 游戏蓝卡主色
        "name_fg": "#0369A1",                                    # 清亮深海蓝商品名（奶白底高对比度）
        "meta_fg": "#3B4D6B",                                    # 价格/后缀统一中性深灰蓝
    },
    "purple": {
        "accent_rgb": (147 / 255.0, 51 / 255.0, 234 / 255.0),   # #9333EA 游戏紫卡主色
        "name_fg": "#7E22CE",                                    # 鲜明紫罗兰商品名（奶白底高对比度）
        "meta_fg": "#3B4D6B",                                    # 价格/后缀统一中性深灰蓝
    },
    "gold": {
        "accent_rgb": (245 / 255.0, 158 / 255.0, 11 / 255.0),   # #F59E0B 亮暖琥珀金主色
        "name_fg": "#B45309",                                    # 暖琥珀金商品名（奶白底高对比度）
        "meta_fg": "#3B4D6B",                                    # 价格/后缀统一中性深灰蓝
    },
    "rainbow": {
        "accent_rgb": (236 / 255.0, 72 / 255.0, 153 / 255.0),   # #EC4899 玫瑰炫彩主色（预留 5 桶）
        "name_fg": "#BE185D",
        "meta_fg": "#3B4D6B",
    },
}


def extract_active_char_id(state: Optional[dict]) -> Optional[int]:
    """从育成状态中提取当前主练/预选角色 char_id（如 1002 龙宫寺、1046 希雅）；选人编队期 pre_edu_char_id 优先于上局残留 main_char_id。"""
    if not isinstance(state, dict):
        return None
    for key in ("pre_edu_char_id", "main_char_id", "char_id"):
        raw = state.get(key)
        if raw is None or raw == "":
            continue
        try:
            cid = int(raw)
            if cid > 0:
                return cid
        except (TypeError, ValueError):
            continue
    return None


def _default_asset_roots() -> list[str]:
    roots: list[str] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass and os.path.isdir(meipass):
        roots.append(meipass)
    repo_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if repo_root not in roots and os.path.isdir(repo_root):
        roots.append(repo_root)
    return roots


def _find_q_avatar_in_roots(cid: int, roots: list[str]) -> Optional[str]:
    for root in roots:
        heads_dir = os.path.join(root, "data", "hoopgirls", "heads")
        if os.path.isdir(heads_dir):
            matches = sorted(glob.glob(os.path.join(heads_dir, f"q_head_s_{cid}_*.png")))
            if matches and os.path.isfile(matches[0]):
                return matches[0]
            exact = os.path.join(heads_dir, f"q_head_s_{cid}.png")
            if os.path.isfile(exact):
                return exact
        for rel in (
            os.path.join("packaging", "assets", "site", f"q_{cid}.png"),
            os.path.join("assets", "site", f"q_{cid}.png"),
        ):
            cand = os.path.join(root, rel)
            if os.path.isfile(cand):
                return cand
    return None


def resolve_q_avatar_path(
    char_id: Optional[int] = None,
    *,
    base_dir: Optional[str] = None,
    default_char_id: Optional[int] = DEFAULT_Q_AVATAR_CHAR_ID,
) -> Optional[str]:
    """
    跨平台解析 Q 版小头像路径（零 Pillow / GTK 依赖）：
    优先 `data/hoopgirls/heads/q_head_s_<id>_*.png`，次选 `packaging/assets/site/q_<id>.png`；
    当 `char_id` 缺失或对应资源不存在时，平滑降级到 `default_char_id`（默认 1001 澪奈），
    若仍无可用文件则返回 None（由渲染层无缝降级为几何徽章，绝不抛异常）。
    """
    roots = [base_dir] if base_dir is not None else _default_asset_roots()
    if not roots:
        return None

    target_cid: Optional[int] = None
    if char_id is not None:
        try:
            cid_int = int(char_id)
            if cid_int > 0:
                target_cid = cid_int
        except (TypeError, ValueError):
            target_cid = None

    if target_cid is not None:
        hit = _find_q_avatar_in_roots(target_cid, roots)
        if hit:
            return hit

    if default_char_id is not None:
        try:
            def_cid = int(default_char_id)
            if def_cid > 0 and def_cid != target_cid:
                return _find_q_avatar_in_roots(def_cid, roots)
        except (TypeError, ValueError):
            pass
    return None


def build_trough_spec(
    trough_markup: str,
    *,
    char_id: Optional[int] = None,
    is_bottom: bool = False,
    focus_badge: str = "",
) -> dict:
    """构造可携带 char_id 的顶栏/底栏状态胶囊 spec。"""
    return {
        "markup": trough_markup or "",
        "char_id": char_id,
        "is_bottom": bool(is_bottom),
        "focus_badge": focus_badge or "",
    }


DEFAULT_HUD_ANCHORS = {
    "main_screen": {
        "train_entry": {"rx": 0.840, "ry": 0.868, "top_edge_ry": 0.790},
        "rest_entry": {"rx": 0.880, "ry": 0.648, "top_edge_ry": 0.614},
        "shop_entry": {"rx": 0.920, "ry": 0.165, "badge_rx": 0.862, "badge_ry": 0.215},
    },
    "train_screen": {
        "back_btn": {"rx": 0.950, "ry": 0.045},
        "buttons": {
            "1": {"rx": 0.840, "ry": 0.220},
            "2": {"rx": 0.850, "ry": 0.342},
            "3": {"rx": 0.850, "ry": 0.464},
            "4": {"rx": 0.850, "ry": 0.586},
            "5": {"rx": 0.850, "ry": 0.708},
            "6": {"rx": 0.832, "ry": 0.832},
        },
        "badge_right_rx": 0.742,
        "shop_badge": {"rx": 0.972, "ry": 0.118},
    },
    "story_screen": {
        "two_options": {
            "1": {"rx": 0.354, "ry": 0.870},
            "2": {"rx": 0.646, "ry": 0.870},
        },
        "three_options": {
            "1": {"rx": 0.220, "ry": 0.870},
            "2": {"rx": 0.500, "ry": 0.870},
            "3": {"rx": 0.780, "ry": 0.870},
        },
        "vertical_two_options": {
            "1": {"rx": 0.500, "ry": 0.400, "top_edge_ry": 0.366},
            "2": {"rx": 0.500, "ry": 0.531, "top_edge_ry": 0.497},
        },
        "vertical_three_options": {
            "1": {"rx": 0.500, "ry": 0.338, "top_edge_ry": 0.302},
            "2": {"rx": 0.500, "ry": 0.466, "top_edge_ry": 0.432},
            "3": {"rx": 0.500, "ry": 0.594, "top_edge_ry": 0.562},
        },
    },
    "weekend_map": {
        "entry_btn": {"rx": 0.837, "ry": 0.856, "top_edge_ry": 0.790},
        "sat_train_btn": {"rx": 0.860, "ry": 0.665, "top_edge_ry": 0.614},
        "restaurant_work": {"rx": 0.178, "ry": 0.595},
        "arcade_game": {"rx": 0.465, "ry": 0.360},
        "street_gashapon": {"rx": 0.560, "ry": 0.785},
        "park_outing": {"rx": 0.820, "ry": 0.500},
    },
    "gashapon_screen": {
        "options": {
            "1": {"rx": 0.265, "ry": 0.500, "top_edge_ry": 0.270},
            "2": {"rx": 0.500, "ry": 0.500, "top_edge_ry": 0.270},
            "3": {"rx": 0.738, "ry": 0.500, "top_edge_ry": 0.270},
        }
    },
    "minigame_screen": {
        "options": {
            "1": {"rx": 0.272, "ry": 0.500, "top_edge_ry": 0.270},
            "2": {"rx": 0.500, "ry": 0.500, "top_edge_ry": 0.270},
            "3": {"rx": 0.728, "ry": 0.500, "top_edge_ry": 0.270},
        }
    },
    "park_screen": {
        "walk": {"rx": 0.291, "ry": 0.465, "bottom_edge_ry": 0.626},
        "boat": {"rx": 0.503, "ry": 0.465, "bottom_edge_ry": 0.626},
        "picnic": {"rx": 0.715, "ry": 0.465, "bottom_edge_ry": 0.626},
    },
    "restaurant_screen": {
        "light": {"rx": 0.398, "ry": 0.450, "bottom_edge_ry": 0.626},
        "heavy": {"rx": 0.602, "ry": 0.450, "bottom_edge_ry": 0.626},
    },
    "skill_choice_screen": {
        "options": {
            "1": {"rx": 0.207, "ry": 0.466},
            "2": {"rx": 0.501, "ry": 0.473},
            "3": {"rx": 0.794, "ry": 0.473},
        },
        "stats_bar": {"rx": 0.500, "ry": 0.858},
    },
    "store_screen": {
        "checklist_ry": 0.918,
    },
    # 雪原野上出行额外获得建筑材料三选一（实机 16:9 画面从左到右：球场23 / 餐车22 / 营舍21）
    "blizzard_material_select_screen": {
        "options": {
            "23": {"rx": 0.194, "ry": 0.205},
            "22": {"rx": 0.500, "ry": 0.205},
            "21": {"rx": 0.806, "ry": 0.205},
        },
    },
    "top_bar_slot": {"rx": 0.500, "ry": 0.095},
    "bottom_trough": {"rx": 0.500, "ry": 0.915},
}

# 向后兼容别名
DEFAULT_DIEGETIC_ANCHORS = DEFAULT_HUD_ANCHORS

# 支持用户长按解锁拖动并按相对比例持久化的 4 个主浮窗槽位
HUD_POSITION_SLOTS: tuple[str, ...] = (
    "top_bar_slot",
    "bottom_trough",
    "initactor",
    "compact_card",
)


def normalize_hud_positions(raw: object) -> dict[str, dict[str, float]]:
    """规范化用户自定义浮窗相对位置（按游戏有效内容盒归一化 rx/ry，换分辨率自动等比跟手）。"""
    out: dict[str, dict[str, float]] = {}
    if not isinstance(raw, dict):
        return out
    for slot in HUD_POSITION_SLOTS:
        item = raw.get(slot)
        if not isinstance(item, dict):
            continue
        try:
            rx = float(item.get("rx"))
            ry = float(item.get("ry"))
        except Exception:
            continue
        if not (math.isfinite(rx) and math.isfinite(ry)):
            continue
        rx = round(max(0.02, min(0.98, rx)), 4)
        ry = round(max(0.005, min(0.98, ry)), 4)
        out[slot] = {"rx": rx, "ry": ry}
    return out

DEFAULT_STAT_NAMES = dict(game_constants.STAT_NAMES)

SHORT_STAT_LABELS = tuple(
    (sid, game_constants.STAT_SHORT_NAMES[sid]) for sid in game_constants.STAT_IDS
)

# 依赖注入回调注册表（由上层参谋/军师按需注册，hud_badges 自身零反向导入，严格保持 DAG）
_REGISTERED_CALLBACKS: dict[str, object] = {}


def register_hud_badge_callbacks(**callbacks) -> None:
    """由上层模块注册可选回调（如 `format_weekday_hud_tips_fn`、`get_whistle_step_fn` 等），避免反向 import。"""
    for k, v in callbacks.items():
        if v is not None:
            _REGISTERED_CALLBACKS[str(k)] = v


def get_registered_hud_callback(name: str, default=None):
    return _REGISTERED_CALLBACKS.get(str(name), default)


def call_with_optional_strategy(
    fn: Optional[Callable],
    *args,
    strategy: Optional[dict] = None,
    **kwargs,
):
    """安全透传 strategy 给回调；兼容只收位置参数的外部桩函数（如 2 参 lambda）。"""
    if not callable(fn):
        return None
    if strategy is not None:
        try:
            return fn(*args, strategy=strategy, **kwargs)
        except TypeError as exc:
            err_s = str(exc)
            if "strategy" not in err_s and "unexpected keyword" not in err_s:
                raise
    return fn(*args, **kwargs)


_call_with_optional_strategy = call_with_optional_strategy


def _deep_merge_anchors(base_d: dict, override_d: dict) -> dict:
    out = dict(base_d)
    for k, v in (override_d or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge_anchors(out[k], v)
        else:
            out[k] = v
    return out


def load_ui_anchor_coords(coords_file: Optional[str] = None) -> dict:
    """只读读取 config/button_coords.json 并与内置归一化锚点兜底合并（严禁写回改动配置文件）。"""
    merged = _deep_merge_anchors({}, DEFAULT_HUD_ANCHORS)
    target = coords_file or os.path.join(storage_io.get_base_dir(), "config", "button_coords.json")
    if target and os.path.exists(target):
        try:
            with open(target, "r", encoding="utf-8") as f:
                disk_cfg = json.load(f)
            if isinstance(disk_cfg, dict):
                merged = _deep_merge_anchors(merged, disk_cfg)
        except Exception as exc:
            storage_io.log_throttled_error("hud_badges.load_ui_anchor_coords", exc, context=target)
    return merged


def extract_six_stats(state: Optional[dict]) -> list[tuple[int, str, int]]:
    """从 state['props'] 提取 101..106 六维当前值（兼容 int/str 键）；全为 0 或缺失时返回空列表。"""
    if not isinstance(state, dict):
        return []
    props = state.get("props")
    if not isinstance(props, dict) or not props:
        return []
    out: list[tuple[int, str, int]] = []
    has_pos = False
    for sid, short_name in SHORT_STAT_LABELS:
        raw = props.get(sid)
        if raw is None:
            raw = props.get(str(sid))
        try:
            val = int(round(float(raw or 0)))
        except (TypeError, ValueError):
            val = 0
        if val > 0:
            has_pos = True
        out.append((sid, short_name, max(0, val)))
    return out if has_pos else []


def format_six_stats_strip(state: Optional[dict], *, dark_bg: bool = False) -> str:
    """
    将当前育成角色的六维面板格式化为单行轻量 Pango 标记条（供选技能界面的六维速览贴纸与经典卡片共用）。
    当六维存在高低分化时，自动高亮当前最高维与次高维，方便选技能时 0.3 秒判断属性倾向。
    """
    items = extract_six_stats(state)
    if not items:
        return ""
    vals = [v for _, _, v in items]
    max_v = max(vals)
    min_v = min(vals)
    ranked_ids = [sid for sid, _, _ in sorted(items, key=lambda x: (-x[2], x[0]))]
    top1_id = ranked_ids[0] if max_v > min_v else None
    top2_id = ranked_ids[1] if (max_v > min_v and len(ranked_ids) > 1 and dict((s, v) for s, _, v in items)[ranked_ids[1]] > min_v) else None

    if dark_bg:
        c_top1, c_top2, c_norm, c_sep = "#fb923c", "#38bdf8", "#e2e8f0", "#64748b"
    else:
        c_top1, c_top2, c_norm, c_sep = "#E03A12", "#1B5BFF", HUD_TEXT_INK, HUD_TEXT_MUTED

    parts: list[str] = []
    for sid, short_name, val in items:
        if sid == top1_id:
            color = c_top1
        elif sid == top2_id:
            color = c_top2
        else:
            color = c_norm
        parts.append(f"<span foreground='{color}'>{short_name}{val}</span>")
    sep = f"<span foreground='{c_sep}'> · </span>"
    return sep.join(parts)


def compute_game_content_box(
    rect: Optional[tuple[int, int, int, int]],
    target_aspect: float = 16.0 / 9.0,
    tolerance: float = 0.035,
) -> Optional[tuple[int, int, int, int]]:
    """
    将游戏客户区矩形 (gx, gy, gw, gh) 换算为居中的 16:9 有效游戏画面盒 (cx, cy, cw, ch)：
    - 16:9 常规比例（误差 <= tolerance）：直接原样返回；
    - 21:9 / 32:9 超宽带鱼屏（左右黑边）：保留全高 gh，居中截取宽 cw = round(gh * 16/9)；
    - 4:3 / 16:10 / 竖屏（上下黑边）：保留全宽 gw，居中截取高 ch = round(gw / (16/9))。
    """
    if not rect or len(rect) != 4:
        return None
    gx, gy, gw, gh = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
    if gw <= 0 or gh <= 0:
        return (gx, gy, gw, gh)

    cur_aspect = gw / float(gh)
    rel_diff = abs(cur_aspect - target_aspect) / target_aspect
    if rel_diff <= tolerance:
        return (gx, gy, gw, gh)

    if cur_aspect > target_aspect:
        # 偏宽（例如 21:9 带鱼屏）：左右留黑边
        cw = max(1, int(round(gh * target_aspect)))
        cx = gx + (gw - cw) // 2
        return (cx, gy, cw, gh)

    # 偏窄（例如 4:3 或 16:10）：上下留黑边
    ch = max(1, int(round(gw / target_aspect)))
    cy = gy + (gh - ch) // 2
    return (gx, cy, gw, ch)


def compute_badge_position(
    content_rect: tuple[int, int, int, int],
    *,
    pw: int,
    ph: int,
    rx: float = 0.5,
    ry: float = 0.5,
    anchor: str = "right",
    dx_px: int = 0,
    dy_px: int = 0,
    left_of_box: Optional[tuple[int, int, int, int]] = None,
    min_top_y: int = 0,
) -> tuple[int, int, int, int]:
    """计算单枚角标的屏幕像素矩形 (tx, ty, pw, ph)，自动防重叠与夹紧在游戏内容盒内。"""
    gx, gy, gw, gh = content_rect
    if left_of_box is not None:
        bx, by, _, bh = left_of_box
        tx = bx - pw - 6
        ty = by + (bh - ph) // 2
    else:
        ax = int(gx + gw * rx) + int(dx_px)
        ay = int(gy + gh * ry) + int(dy_px)
        if anchor == "bottom_center":
            tx = ax - pw // 2
            ty = ay - ph + 2
        elif anchor == "top_center":
            tx = ax - pw // 2
            ty = ay
        elif anchor == "center":
            tx = ax - pw // 2
            ty = ay - ph // 2
        elif anchor == "left":
            tx = ax
            ty = ay - ph // 2
        else:  # "right": 右边缘贴紧目标点左侧
            tx = ax - pw
            ty = ay - ph // 2

    tx = max(gx + 6, min(gx + gw - pw - 6, tx))
    ty = max(max(min_top_y, gy + 4), min(gy + gh - ph - 4, ty))
    return (int(tx), int(ty), int(pw), int(ph))


def layout_badge_row_positions(
    content_rect: tuple[int, int, int, int],
    sizes: list[tuple[int, int]],
    *,
    rx: float = 0.5,
    ry: float = 0.918,
    gap_px: int = 10,
    min_top_y: int = 0,
) -> list[tuple[int, int, int, int]]:
    """
    将一组已知像素尺寸 [(pw, ph), ...] 的同排贴纸沿 (rx, ry) 水平自动居中排布，
    优先保零重叠，宽不足时自动收缩间距并严守内容盒边界防溢出。
    """
    if not sizes or not content_rect or len(content_rect) != 4:
        return []
    gx, gy, gw, gh = (int(content_rect[0]), int(content_rect[1]), int(content_rect[2]), int(content_rect[3]))
    norm_sizes = [(max(1, int(w)), max(1, int(h))) for w, h in sizes]
    n = len(norm_sizes)
    margin_x = min(12, max(4, gw // 40)) if gw > 0 else 6
    avail_w = max(1, gw - margin_x * 2)
    sum_w = sum(w for w, _ in norm_sizes)
    gap = max(2, int(gap_px))
    if n > 1 and (sum_w + gap * (n - 1)) > avail_w:
        gap = max(2, (avail_w - sum_w) // (n - 1))
    total_w = sum_w + gap * max(0, n - 1)
    cx = int(round(gx + gw * float(rx)))
    ay = int(round(gy + gh * float(ry)))

    out: list[tuple[int, int, int, int]] = []
    if total_w <= avail_w:
        start_x = cx - total_w // 2
        start_x = max(gx + margin_x, min(gx + gw - margin_x - total_w, start_x))
        cur_x = start_x
        for pw, ph in norm_sizes:
            tx = max(gx + 4, min(max(gx + 4, gx + gw - pw - 4), cur_x))
            ty = ay - ph // 2
            ty = max(max(min_top_y, gy + 4), min(max(min_top_y, gy + gh - ph - 4), ty))
            out.append((int(tx), int(ty), int(pw), int(ph)))
            cur_x += pw + gap
        return out

    # 极端窄屏兜底：总宽超可用宽度时均匀微叠压入内容盒内，确保零出屏
    if n == 1:
        pw, ph = norm_sizes[0]
        tx = max(gx + 4, min(max(gx + 4, gx + gw - pw - 4), cx - pw // 2))
        ty = max(max(min_top_y, gy + 4), min(max(min_top_y, gy + gh - ph - 4), ay - ph // 2))
        return [(int(tx), int(ty), int(pw), int(ph))]

    step_gap = (avail_w - sum_w) / float(n - 1)
    cur_xf = float(gx + margin_x)
    for pw, ph in norm_sizes:
        tx = int(round(cur_xf))
        tx = max(gx + 4, min(max(gx + 4, gx + gw - pw - 4), tx))
        ty = max(max(min_top_y, gy + 4), min(max(min_top_y, gy + gh - ph - 4), ay - ph // 2))
        out.append((int(tx), int(ty), int(pw), int(ph)))
        cur_xf += pw + step_gap
    return out


def strip_markup_to_clean_text(raw_markup: str) -> str:
    txt = re.sub(r"<[^>]+>", "", raw_markup or "")
    txt = html.unescape(txt)
    for ic in ("🏀", "👑", "🥈", "🥉", "🛒", "🛍️", "🛍", "🎁", "⚡", "💰", "🎺", "🌴", "📖", "🎯"):
        txt = txt.replace(ic, "")
    return re.sub(r"\s+", " ", txt).strip(" ·|")


def short_cmd_label(name: str) -> str:
    """从 '2号·弹跳' 提炼短名 '弹跳' 用于近分并排副章。"""
    if "·" in (name or ""):
        return name.split("·", 1)[1].strip()
    return (name or "").strip()


def clean_train_highlight_tag(tags: list) -> str:
    """角标在专项特化改写排名、或出现极高价值关键节点（哨冲/必爆/满彩）时附加简短后缀，常规回合只净显所练属性。"""
    for t in tags or ():
        clean = t
        for ic in ("👑", "🥈", "🥉", "🔥", "✨", "⚡", "🎺", "⚠️", "🚨", "🎯", "*"):
            clean = clean.replace(ic, "")
        clean = clean.strip()
        if "特化" in clean or clean == "原评#1":
            return clean[:12]
    for t in tags or ():
        clean = t
        for ic in ("👑", "🥈", "🥉", "🔥", "✨", "⚡", "🎺", "⚠️", "🚨", "*"):
            clean = clean.replace(ic, "")
        clean = re.sub(r"\([^)]*\)", "", clean).strip()
        if any(k in clean for k in ("哨冲", "必爆", "满格", "满彩")):
            return clean[:6]
    return ""


def format_train_subject_markup(
    item: dict,
    state: Optional[dict] = None,
    *,
    stat_names: Optional[dict] = None,
    style_key: str = "best",
    include_tag: bool = True,
    prefix: str = "",
    suffix_warn: str = "",
) -> str:
    """格式化训练按钮右侧说明：直接显示所练单项主属性，出现特化/必爆/满彩等关键节点时附加简短后缀。"""
    idx = int((item or {}).get("idx", 0) or 0)
    if idx == 0:
        return html.escape(f"{prefix}休息回体")
    props = (state or {}).get("props") or {}
    prop_max = (state or {}).get("prop_max") or {}
    snames = stat_names or DEFAULT_STAT_NAMES

    main_id = 100 + idx
    main_name = snames.get(main_id, short_cmd_label(item.get("name", "")))
    if prop_max and (int(prop_max.get(main_id, 9999)) - int(props.get(main_id, 0))) <= 0:
        main_part = f"{html.escape(main_name)}(满)"
    else:
        main_part = html.escape(main_name)

    pref_part = html.escape(prefix) if prefix else ""
    base_mk = f"{pref_part}{main_part}"

    if suffix_warn:
        return f"{base_mk} · {html.escape(suffix_warn)}"

    if include_tag:
        key_tag = clean_train_highlight_tag((item or {}).get("hud_tags") or [])
        if key_tag:
            tag_fg = "#E03A12" if style_key == "best" else "#1B5BFF"
            return f"{base_mk}<span size='88%' foreground='{tag_fg}'> · {html.escape(key_tag)}</span>"
    return base_mk


def split_legacy_markup(markup: str, style_key: str) -> tuple[str, str]:
    """把旧式单段 markup 拆分为 (left_markup, right_markup) 风格 B 双区文本。"""
    plain = re.sub(r"<[^>]+>", "", markup or "").strip()
    plain = html.unescape(plain)
    for ic in ("👑", "🥈", "🥉", "🛒", "🎁", "⚠️", "💰", "🎯", "📖"):
        plain = plain.replace(ic, "").strip()
    pal = ACCENT_PALETTES.get(style_key, ACCENT_PALETTES["second"])
    l_fg, r_fg = pal[3], pal[4]
    parts = [p.strip() for p in re.split(r"\s{2,}|\s*·\s*", plain, maxsplit=1) if p.strip()]
    if len(parts) == 2:
        lp, rp = parts[0], parts[1]
    else:
        m_ev = re.search(r"([+-]?\d+\s*EV|EV\s*\d+)", plain)
        if m_ev:
            ev_tok = m_ev.group(1).strip()
            rest = (plain[: m_ev.start()] + " " + plain[m_ev.end() :]).strip(" ·-")
            lp, rp = (f"★ {ev_tok}" if style_key == "best" else ev_tok), rest
        else:
            lp, rp = plain, ""
    l_mk = f"<span foreground='{l_fg}'>{html.escape(lp)}</span>"
    r_mk = f"<span foreground='{r_fg}'>{html.escape(rp)}</span>" if rp else ""
    return l_mk, r_mk


def resolve_badge_markups(
    *,
    left_markup: str = "",
    right_markup: str = "",
    markup: str = "",
    style_key: str = "best",
    item_rarity: str = "",
) -> tuple[str, str]:
    """统一将 spec 中的 left/right/markup 标准化为带默认前景色的 (lm, rm)；命中商店道具品质时自动分色高亮商品名。"""
    pal = ACCENT_PALETTES.get(style_key, ACCENT_PALETTES["second"])
    l_fg, r_fg = pal[3], pal[4]
    r_pal = STORE_ITEM_RARITY_PALETTES.get(str(item_rarity or "").strip().lower())
    if left_markup or right_markup:
        lm = (
            f"<span foreground='{l_fg}'>{left_markup}</span>"
            if "<span" in left_markup
            else f"<span foreground='{l_fg}'>{html.escape(left_markup)}</span>"
        )
        if not right_markup:
            rm = ""
        elif "<span" in right_markup:
            rm = f"<span foreground='{r_fg}'>{right_markup}</span>"
        elif r_pal is not None:
            if " · " in right_markup:
                nm_part, rest_part = right_markup.split(" · ", 1)
                rm = (
                    f"<span foreground='{r_pal['name_fg']}'>{html.escape(nm_part)}</span>"
                    f"<span foreground='{r_pal['meta_fg']}'> · {html.escape(rest_part)}</span>"
                )
            elif "·" in right_markup:
                nm_part, rest_part = right_markup.split("·", 1)
                rm = (
                    f"<span foreground='{r_pal['name_fg']}'>{html.escape(nm_part)}</span>"
                    f"<span foreground='{r_pal['meta_fg']}'>·{html.escape(rest_part)}</span>"
                )
            else:
                rm = f"<span foreground='{r_pal['name_fg']}'>{html.escape(right_markup)}</span>"
        else:
            rm = f"<span foreground='{r_fg}'>{html.escape(right_markup)}</span>"
        return lm, rm
    return split_legacy_markup(markup, style_key)


def _is_rec_enabled(hud_config: Optional[dict], key: str) -> bool:
    if not isinstance(hud_config, dict):
        return True
    recs = hud_config.get("recommendations", hud_config)
    if not isinstance(recs, dict):
        return True
    return bool(recs.get(key, True))


def build_weekday_trough_line(
    state: dict,
    scored: list,
    *,
    include_shop: bool = True,
    format_weekday_hud_tips_fn: Optional[Callable] = None,
    get_whistle_step_fn: Optional[Callable] = None,
    check_lineup_and_equip_synergy_fn: Optional[Callable] = None,
    strategy: Optional[dict] = None,
) -> str:
    """构建顶栏第 4 原生槽精简情报（雪原剧本切换客观气象/灯祭/薪火之灯摘要，老剧本维持哨子熟练度与关键防忘提醒）。"""
    if format_weekday_hud_tips_fn is None:
        format_weekday_hud_tips_fn = get_registered_hud_callback("format_weekday_hud_tips_fn")
    if is_blizzard_chapter(state):
        return build_blizzard_weekday_trough_line(
            state,
            scored,
            include_shop=include_shop,
            format_weekday_hud_tips_fn=format_weekday_hud_tips_fn,
            strategy=strategy,
        )
    if get_whistle_step_fn is None:
        get_whistle_step_fn = get_registered_hud_callback("get_whistle_step_fn")
    if check_lineup_and_equip_synergy_fn is None:
        check_lineup_and_equip_synergy_fn = get_registered_hud_callback("check_lineup_and_equip_synergy_fn")

    raw_tips = (
        _call_with_optional_strategy(
            format_weekday_hud_tips_fn,
            state,
            scored,
            strategy=strategy,
            include_shop=include_shop,
        )
        if format_weekday_hud_tips_fn
        else []
    )
    tag = f"{int(state.get('round', 1)):02d}训"

    # 提取常驻哨子紧凑进度（独立分槽，不再被回体前瞻或生效 Buff 覆盖）
    whistle_slot = ""
    if get_whistle_step_fn:
        try:
            _, w3_badge = get_whistle_step_fn(state)
            w_clean = strip_markup_to_clean_text(w3_badge)
            m_w = re.search(r"(\d+/\d+)", w_clean)
            if m_w:
                cur_w_val = int(m_w.group(1).split("/")[0])
                if cur_w_val < 100 or not state.get("fired_71", False):
                    whistle_slot = f"哨<span foreground='#1B5BFF'>{m_w.group(1)}</span>"
        except Exception:
            pass

    if raw_tips:
        clean_tips = [strip_markup_to_clean_text(t) for t in raw_tips if strip_markup_to_clean_text(t)]
        shop_tip = next(
            (
                t
                for t in clean_tips
                if any(
                    k in t
                    for k in (
                        "商店",
                        "0金免费",
                        "刷店前",
                        "刷店囤药",
                        "买药",
                        "囤药",
                        "必领",
                        "低体可买",
                        "先买",
                        "顺手买",
                        "必买",
                        "推荐",
                        "急救",
                        "买 ",
                        "赌 ",
                    )
                )
                or bool(re.search(r"(?<!\d)0金", t))
                or bool(re.search(r"保\d+体", t))
            ),
            "",
        )
        non_shop_tip = next((t for t in clean_tips if t != shop_tip), "")

        def _compact_status_text(txt: str) -> str:
            if not txt:
                return ""
            segs = [s.strip() for s in re.split(r"\s+·\s+", txt) if s.strip()]
            out_s: list[str] = []
            for seg in segs:
                if "哨子达70" in seg or "必弹ID70" in seg:
                    out_s.append("下训哨70+40体")
                elif "哨子满100" in seg or "必弹ID71" in seg:
                    out_s.append("下训哨100+70体")
                elif "集训" in seg and "+30体" in seg:
                    out_s.append("下训集训+30体")
                elif "合宿" in seg and "回" in seg:
                    out_s.append("下训合宿回体")
                elif "许愿" in seg and "+40体" in seg:
                    out_s.append("下周许愿+40体")
                else:
                    out_s.append(seg)
            return " · ".join(out_s)

        if shop_tip and non_shop_tip:
            compact_non_shop = _compact_status_text(non_shop_tip)
            chosen = f"{shop_tip} · {compact_non_shop}" if compact_non_shop else shop_tip
        else:
            chosen = shop_tip if shop_tip else _compact_status_text(clean_tips[0])
        color = (
            "#E03A12"
            if (
                any(
                    k in chosen
                    for k in (
                        "买药",
                        "囤药",
                        "买 ",
                        "赌 ",
                        "必买",
                        "先买",
                        "顺手买",
                        "免费",
                        "急救",
                        "低体可买",
                        "哨",
                        "ID70",
                        "ID71",
                        "集训",
                        "海滩",
                        "合宿",
                        "许愿",
                    )
                )
                or bool(re.search(r"(?<!\d)0金", chosen))
                or bool(re.search(r"保\d+体", chosen))
            )
            else HUD_TEXT_INK
        )
        w_prefix = f"{whistle_slot}｜" if whistle_slot else ""
        return f"{tag}｜{w_prefix}<span foreground='{color}'>{html.escape(chosen)}</span>"

    if get_whistle_step_fn:
        _, w3_badge = get_whistle_step_fn(state)
        w_clean = strip_markup_to_clean_text(w3_badge)
        w_clean = re.sub(r"^\d星哨\s*熟?", "哨子 ", w_clean)
        w_clean = w_clean.replace("/次", "")
        w_clean = re.sub(r"\(([^)]+)\)", r" · \1", w_clean)
        w_esc = html.escape(w_clean)
        w_esc = re.sub(r"(\d+/\d+)", r"<span foreground='#1B5BFF'>\1</span>", w_esc)
        w_esc = w_esc.replace(" · ", f"<span foreground='{HUD_TEXT_MUTED}'> · </span>")
        return f"{tag}｜<span foreground='{HUD_TEXT_INK}'>{w_esc}</span>"

    return f"{tag}｜<span foreground='{HUD_TEXT_INK}'>实时参谋就绪</span>"


def _format_shop_sweep_summary(
    shop_kinds: int,
    shop_total_cnt: int = 0,
    shop_total_gold: int = 0,
    *,
    pot_kinds: int = 0,
    pot_total_cnt: int = 0,
    pot_total_gold: int = 0,
    pot_has_gamble: bool = False,
) -> str:
    """
    统一格式化平日/周末进商店前的大扫货摘要胶囊文案（>=3 种商店货触发，扫店时一并整合精力药）：
    - 无买药：沿用 `扫货6种·共12件(350金)` / `扫货4件(220金)` / `扫货4种 · 进店看清单`；
    - 含买药/赌药：合并计入总种数、总件数与总花费，并附 `含买药` 或 `含赌药` 标注。
    """
    total_kinds = max(0, int(shop_kinds or 0)) + max(0, int(pot_kinds or 0))
    has_pot = int(pot_kinds or 0) > 0
    s_cnt = max(0, int(shop_total_cnt or 0))
    p_cnt = max(0, int(pot_total_cnt or 0))
    total_cnt = (s_cnt + p_cnt) if (s_cnt > 0 and (not has_pot or p_cnt > 0)) else 0
    total_gold = max(0, int(shop_total_gold or 0)) + max(0, int(pot_total_gold or 0))

    if total_cnt > 0:
        cnt_txt = f"{total_kinds}种·共{total_cnt}件" if total_cnt > total_kinds else f"{total_cnt}件"
    else:
        cnt_txt = f"{total_kinds}种"

    pot_tag = ("含赌药" if pot_has_gamble else "含买药") if has_pot else ""
    if total_gold > 0:
        meta_txt = f"{total_gold}金·{pot_tag}" if pot_tag else f"{total_gold}金"
        return f"扫货{cnt_txt}({meta_txt})"
    tag_sfx = f"({pot_tag})" if pot_tag else ""
    return f"扫货{cnt_txt}{tag_sfx} · 进店看清单"


def _parse_badge_part_qty_and_gold(part: str) -> tuple[int, int, int, bool]:
    """
    从平日/周末商店文本分段中尽力提取 (种数, 总件数, 总金额, 价格是否完整)，供纯文本回退模式扫货汇总使用。
    兼容 `体能秘籍×2(60金)`、`折0金 偶然饮料×2 / 投射秘籍`、`赌 怪味饮料+(10金)`；
    对无价格标注且非折0金的条目（如 `同心护符`）返回 `gold_complete=False`，防展示残缺总金额。
    """
    txt = str(part or "").strip()
    if not txt:
        return 0, 0, 0, True
    gold_matches = list(re.finditer(r"(\d+)金", txt))
    gold = sum(int(m.group(1)) for m in gold_matches)
    is_zero_tagged = bool("折0" in txt or "原30折0" in txt or re.search(r"(?<!\d)0金", txt))
    gold_complete = bool(gold_matches or is_zero_tagged)
    # 拆分子项（仅对 ` / ` 分隔的并列项如 `折0金 A×2 / B` 或 `赌 A / B` 计多种）
    body = re.sub(r"^(?:折0金|保\d+体|赌|囤药|买药)\s+", "", txt).strip()
    sub_parts = [s.strip() for s in re.split(r"\s*/\s*", body) if s.strip()] if " / " in body else [body]
    kinds = max(1, len(sub_parts))
    cnt_sum = 0
    for sp in sub_parts:
        m_q = re.search(r"[×xX](\d+)", sp)
        cnt_sum += max(1, int(m_q.group(1))) if m_q else 1
    return kinds, cnt_sum, gold, gold_complete


def _resolve_weekday_shop_items_for_hud(ctx: dict, state: dict, scored: list) -> Optional[list]:
    """
    为平日入口视图（ycjm01 / ycjm02）提取结构化待买清单（与 store 视图同源）：
    若外部/单测显式注入自定义 `extract_weekday_shop_badge_fn` 桩且未同时注入 `extract_weekday_shop_items_fn`，
    返回 None 以平滑回退到解析该自定义 badge 文本，零破坏既有测试桩。
    """
    explicit_items_fn = ctx.get("explicit_shop_items_fn")
    explicit_badge_fn = ctx.get("explicit_shop_badge_fn")
    items_fn = ctx.get("extract_weekday_shop_items_fn")
    if explicit_items_fn or (items_fn and not explicit_badge_fn):
        res_it = _call_with_optional_strategy(items_fn, state, scored, strategy=ctx.get("strategy"))
        if isinstance(res_it, list):
            return list(res_it)
    return None


def _get_blizzard_deferred_gift_right_text(state: Optional[dict], catalog: Optional[dict] = None) -> str:
    """雪原剧本外层商店入口无即刻必买时，若货架有刻意延后的 0 金赠礼（如老板的赠礼/白神馈赠），返回明确延后短签替代「暂无必买」。"""
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return ""
    summary = build_blizzard_shop_status_summary(state, catalog=catalog)
    if not summary.get("has_deferred_gift"):
        return ""
    badge = str(summary.get("deferred_gift_badge") or "").strip()
    if "｜" in badge:
        badge = badge.split("｜", 1)[1].strip()
    return badge or "赠礼留刷店前领"


def _get_capped_stat_manual_hint(
    state: Optional[dict],
    catalog: Optional[dict] = None,
    stat_names: Optional[dict] = None,
) -> str:
    """
    当商店无必买项时，检测货架上是否存在「在售、未冻结、买得起、且对应单维属性已顶满」的属性秘籍。
    返回精简短签（如 '防守已满' / '防/运已满' / '防/运等已满'），否则返回空串。
    """
    if not isinstance(state, dict):
        return ""
    props = state.get("props")
    prop_max = state.get("prop_max")
    store_items = state.get("store_items")
    if not isinstance(props, dict) or not isinstance(prop_max, dict) or not store_items:
        return ""

    snames = stat_names or get_registered_hud_callback("stat_names") or DEFAULT_STAT_NAMES

    def _read_stat_int(mapping: dict, sid: int) -> int:
        val = mapping.get(sid)
        if val is None:
            val = mapping.get(str(sid))
        try:
            return int(val or 0)
        except (TypeError, ValueError):
            return 0

    capped_stat_ids = {
        sid
        for sid in range(101, 107)
        if _read_stat_int(prop_max, sid) > 0 and _read_stat_int(props, sid) >= _read_stat_int(prop_max, sid)
    }
    if not capped_stat_ids:
        return ""

    has_gold_cap = ("gold" in state and state.get("gold") is not None)
    try:
        gold_now = int(state.get("gold") or 0) if has_gold_cap else 0
    except (TypeError, ValueError):
        gold_now = 0

    cat_map = catalog if catalog is not None else (get_registered_hud_callback("store_item_catalog") or {})
    eff_cat = _get_effective_store_catalog(cat_map, state)

    hit_ids: list[int] = []
    for it in store_items:
        if not isinstance(it, dict):
            continue
        try:
            num = int(it.get("num", 0) or 0)
        except (TypeError, ValueError):
            num = 0
        if num <= 0 or bool(it.get("frozen", False)):
            continue
        try:
            iid = int(it.get("id", 0) or 0)
        except (TypeError, ValueError):
            continue
        meta = eff_cat.get(iid) or {}
        if str(meta.get("cat") or "") != "stat":
            continue

        raw_price = it.get("price")
        if raw_price is None:
            raw_price = meta.get("orig_price", 0)
        try:
            price = max(0, int(raw_price or 0))
        except (TypeError, ValueError):
            price = 0
        if has_gold_cap and price > gold_now:
            continue

        stat_id = 0
        mode = str(meta.get("mode") or "")
        if mode == "single":
            try:
                stat_id = int(meta.get("stat") or 0)
            except (TypeError, ValueError):
                stat_id = 0
        elif not mode:
            nm = str(meta.get("name") or it.get("name") or "")
            if "秘籍" in nm:
                matched = [sid for sid in range(101, 107) if str(snames.get(sid) or "") and str(snames.get(sid)) in nm]
                if len(matched) == 1:
                    stat_id = matched[0]

        if stat_id in capped_stat_ids and stat_id not in hit_ids:
            hit_ids.append(stat_id)

    if not hit_ids:
        return ""
    if len(hit_ids) == 1:
        nm1 = str(snames.get(hit_ids[0]) or "")
        return f"{nm1}已满" if nm1 else ""
    short_names = [str(snames.get(sid) or "")[:1] for sid in hit_ids if str(snames.get(sid) or "")]
    if not short_names:
        return ""
    if len(short_names) == 2:
        return f"{short_names[0]}/{short_names[1]}已满"
    return f"{short_names[0]}/{short_names[1]}等已满"


def _resolve_empty_shop_right_text(
    state: Optional[dict],
    *,
    catalog: Optional[dict] = None,
    deferred_label: str = "",
    stat_names: Optional[dict] = None,
    blizzard_gift_label: Optional[str] = None,
    prefer_blizzard_gift: bool = False,
) -> str:
    """
    统一收口商店无即刻必买时的短签降级链（内外胶囊与进店顶栏同源）：
    1) 明确延期标签（留决赛前买 / 留周一买）与雪原刻意延后的 0 金赠礼（赠礼留刷店前领）；
    2) 货架上存在买得起的满属性单维秘籍（如 '防守已满·暂无必买'）；
    3) 默认兜底 '暂无必买'。
    """
    defer = str(deferred_label or "").strip()
    blz_gift = (
        str(blizzard_gift_label or "").strip()
        if blizzard_gift_label is not None
        else _get_blizzard_deferred_gift_right_text(state, catalog=catalog)
    )
    if prefer_blizzard_gift:
        if blz_gift:
            return blz_gift
        if defer:
            return defer
    else:
        if defer:
            return defer
        if blz_gift:
            return blz_gift
    capped_hint = _get_capped_stat_manual_hint(state, catalog=catalog, stat_names=stat_names)
    if capped_hint:
        return f"{capped_hint}·暂无必买"
    return "暂无必买"


def _build_stacked_shop_specs(
    shop_badge: str,
    *,
    rx: float,
    ry: float,
    font_scale_active: float = 1.0,
    font_scale_muted: float = 0.90,
    step_ry: float = 0.044,
    shop_items: Optional[list] = None,
    empty_right: str = "暂无必买",
) -> list[dict]:
    """
    将平日商店提示按语义分轨（买药 / 商店好货 / 0金）拆分为右上角独立纵向堆叠胶囊：
    - 优先读取结构化 `shop_items`（与周末口径 100% 统一），未传入时平滑回退到解析 `shop_badge` 文本；
    - 1~2 种商店货直展商品名，买药与 0金 独立成轨；
    - >=3 种商店货触发大扫货整合：收敛为单条 `商店 | 扫货...` 胶囊，并将精力药（买药/赌药）一并整合进扫货汇总，
      彻底避免右上角 3~4 条绿胶囊叠罗汉。
    """
    free_urgent = False
    free_parts: list[str] = []
    pot_parts: list[str] = []
    item_parts: list[str] = []
    shop_kinds = 0
    shop_total_cnt = 0
    shop_total_gold = 0
    pot_kinds = 0
    pot_total_cnt = 0
    pot_total_gold = 0
    pot_has_gamble = False
    gold_complete = True

    empty_label = str(empty_right or "").strip() or "暂无必买"
    if shop_items is not None:
        if not shop_items:
            return [{
                "left": "商店",
                "right": empty_label,
                "rx": rx,
                "ry": ry,
                "anchor": "right",
                "style": "muted",
                "tail": False,
                "font_scale": font_scale_muted,
            }]
        pot_grp: list[dict] = []
        for x in shop_items:
            k = str(x.get("kind") or "")
            cnt = max(1, int(x.get("count", 1) or 1))
            cnt_s = f"×{cnt}" if cnt > 1 else ""
            unit_p = max(0, int(x.get("price", 0) or 0))
            tot_p = unit_p * cnt
            nm = clean_store_item_display_name(str(x.get("name") or "").strip()) or str(x.get("name") or "").strip()
            is_disc_zero = bool(
                unit_p == 0
                and (
                    bool(x.get("is_discounted_zero"))
                    or (k not in ("free", "free_urgent", "passive_pot", "gamble_pot", "potion", "restock_pot", "special"))
                )
            )
            if k in ("free", "free_urgent") and not is_disc_zero:
                if k == "free_urgent":
                    free_urgent = True
                if nm:
                    free_parts.append(f"{nm}{cnt_s}")
            elif k in ("passive_pot", "gamble_pot", "potion", "restock_pot"):
                pot_grp.append(x)
                pot_kinds += 1
                pot_total_cnt += cnt
                pot_total_gold += tot_p
                if k == "gamble_pot" or bool(x.get("is_gamble")):
                    pot_has_gamble = True
            else:
                shop_kinds += 1
                shop_total_cnt += cnt
                shop_total_gold += tot_p
                if is_disc_zero:
                    item_parts.append(f"折0金 {nm}{cnt_s}")
                elif k == "gold_arb":
                    item_parts.append(f"{nm}({unit_p}金)")
                elif k == "buff":
                    res_s = f"({x['note']})" if (x.get("breaks_reserve") and x.get("note")) else ""
                    item_parts.append(f"{nm}{res_s}")
                elif k in ("bond", "facility"):
                    item_parts.append(f"{nm}{cnt_s}({tot_p}金)")
                elif k == "special" and tot_p == 0:
                    item_parts.append(f"{nm}{cnt_s}(原30折0)")
                else:
                    p_sfx = f"({tot_p}金)" if tot_p > 0 else ""
                    item_parts.append(f"{nm}{cnt_s}{p_sfx}")

        if pot_grp:
            k0 = str(pot_grp[0].get("kind") or "potion")
            p_names = " / ".join(
                f"{clean_store_item_display_name(str(x.get('name') or ''))}×{int(x.get('count', 1) or 1)}"
                if int(x.get("count", 1) or 1) > 1
                else clean_store_item_display_name(str(x.get("name") or ""))
                for x in pot_grp
            )
            res_tag = f"/{pot_grp[0]['note']}" if (pot_grp[0].get("breaks_reserve") and pot_grp[0].get("note")) else ""
            if k0 == "passive_pot":
                th = int(pot_grp[0].get("passive_thresh", 0) or 0)
                pot_parts.append(f"保{th}体 {p_names}({pot_total_gold}金{res_tag})")
            elif k0 == "gamble_pot":
                pot_parts.append(f"赌 {p_names}({pot_total_gold}金{res_tag})")
            elif k0 == "restock_pot":
                pot_parts.append(f"囤药 {p_names}({pot_total_gold}金)")
            else:
                pot_parts.append(f"{p_names}({pot_total_gold}金{res_tag})")
    else:
        clean_sh = strip_markup_to_clean_text(shop_badge) if shop_badge else ""
        if not clean_sh:
            return [{
                "left": "商店",
                "right": empty_label,
                "rx": rx,
                "ry": ry,
                "anchor": "right",
                "style": "muted",
                "tail": False,
                "font_scale": font_scale_muted,
            }]

        raw_parts = [p.strip() for p in re.split(r"\s+·\s+", clean_sh) if p.strip()]
        for p in raw_parts:
            if (
                bool(re.search(r"保\d+体", p))
                or any(k in p for k in ("保望月", "保训后", "保克拉", "低体买", "低体赌", "买药", "囤药", "刷店前买"))
                or p.startswith("赌 ")
            ):
                p_clean = re.sub(r"^买药[\s：:]+", "", p).strip()
                lbl_p = p_clean or p
                pot_parts.append(lbl_p)
                pk, pc, pg, pg_ok = _parse_badge_part_qty_and_gold(lbl_p)
                pot_kinds += pk
                pot_total_cnt += pc
                pot_total_gold += pg
                if not pg_ok:
                    gold_complete = False
                if "赌" in lbl_p:
                    pot_has_gamble = True
            elif (bool(re.search(r"(?<!\d)(?<!折)0金", p)) or "免费" in p) and "原30折0" not in p:
                if "速领" in p or "刷店前" in p:
                    free_urgent = True
                f_clean = re.sub(r"^(?:⚠️\s*)?(?:刷店前(?:必?领)?\s*)?(?:0金(?:·速领|免费领|领|[：:])?|免费领?)\s*", "", p).strip()
                free_parts.append(f_clean or p)
            else:
                i_clean = re.sub(r"^(?:商店好货[：:]|推荐买[：:]|必买|推荐)\s*", "", p).strip()
                lbl_i = i_clean or p
                item_parts.append(lbl_i)
                ik, ic, ig, ig_ok = _parse_badge_part_qty_and_gold(lbl_i)
                shop_kinds += ik
                shop_total_cnt += ic
                shop_total_gold += ig
                if not ig_ok:
                    gold_complete = False

    grouped: list[tuple[str, str]] = []
    # 与周末统一口径：>=3 种商店货触发扫货折叠，并将精力药（买药/赌药）一并整合进单条「商店」扫货摘要
    is_bulk_sweep = shop_kinds >= 3
    if is_bulk_sweep:
        grouped.append((
            "商店",
            _format_shop_sweep_summary(
                shop_kinds,
                shop_total_cnt,
                shop_total_gold if gold_complete else 0,
                pot_kinds=pot_kinds,
                pot_total_cnt=pot_total_cnt,
                pot_total_gold=pot_total_gold if gold_complete else 0,
                pot_has_gamble=pot_has_gamble,
            ),
        ))
    else:
        if pot_parts:
            grouped.append(("买药", " · ".join(pot_parts)))
        if item_parts:
            grouped.append(("商店", " · ".join(item_parts)))
    if free_parts:
        grouped.append(("0金·速领" if free_urgent else "0金", " / ".join(free_parts)))

    if not grouped:
        fallback_txt = strip_markup_to_clean_text(shop_badge) if shop_badge else empty_label
        grouped = [("商店", fallback_txt or empty_label)]

    out_specs: list[dict] = []
    for idx, (lbl, txt) in enumerate(grouped):
        out_specs.append({
            "left": lbl,
            "right": txt,
            "rx": rx,
            "ry": round(ry + idx * step_ry, 4),
            "anchor": "right",
            "style": "shop",
            "tail": False,
            "font_scale": font_scale_active,
        })
    return out_specs


def _extract_reason_paren_label(reason: str, fallback: str) -> str:
    m = re.search(r"\(([^)]+)\)", reason or "")
    return m.group(1).strip() if m else (reason or fallback).strip()


def _shorten_buy_tag(reason: str) -> str:
    inner = _extract_reason_paren_label(strip_markup_to_clean_text(reason or ""), "")
    if not inner:
        return ""
    # 优先完整提取实得/实均数值标签（兼容 `实+12`、`实均+21.5`、`实均+18`，杜绝半截 `实均+)`）
    m_real = re.search(r"实均?\+\d+(?:\.\d+)?", inner)
    if m_real:
        return m_real.group(0)
    m_rec = re.search(r"(?:随机推|双推|双维|全属性|随机)\+\d+", inner)
    if m_rec:
        return m_rec.group(0).replace("随机推", "推")
    m_stat = re.search(r"\+\d+[^\s·()（）]{1,4}", inner)
    if m_stat:
        return m_stat.group(0)
    return inner[:10].rstrip(" ··+-/：:")


def _filter_available_rec_buys(rec_buys: list, state: Optional[dict]) -> list:
    if not rec_buys:
        return []
    s_items = (state or {}).get("store_items") or []
    if not s_items:
        return list(rec_buys)
    avail_map = {
        int(it.get("id", 0) or 0): (0 if bool(it.get("frozen", False)) else int(it.get("num", 0) or 0))
        for it in s_items
    }
    out = []
    for b in rec_buys:
        iid = int(b.get("id", 0) or 0)
        if iid and iid in avail_map:
            avail = avail_map[iid]
            if avail <= 0:
                continue
            orig_cnt = max(1, int(b.get("count", 1) or 1))
            if orig_cnt > avail:
                b = dict(b)
                b["count"] = avail
        out.append(b)
    return out


def truncate_badge_label(text: str, max_len: int = 16) -> str:
    """安全截断角标短文案，绝不在未闭合括号（如 `🔵蓝蛋#30005(`）处切断。"""
    s = str(text or "").strip()
    if len(s) <= max_len:
        return s
    cut = s[:max_len]
    # 若截断导致 '(' 或 '（' 未闭合，回退到该左括号之前
    for lp, rp in (("(", ")"), ("（", "）")):
        if cut.count(lp) > cut.count(rp):
            idx = cut.rfind(lp)
            if idx > 0:
                cut = cut[:idx].rstrip(" ··-")
    return cut


_truncate_badge_label = truncate_badge_label


def _is_note_egg_for_hud(cfg_id: object, state: Optional[dict] = None) -> bool:
    try:
        cid = int(cfg_id or 0)
    except (TypeError, ValueError):
        return False
    if cid in (82, 1082, 11082):
        return True
    if not is_blizzard_chapter(state):
        return False
    if cid in BLIZZARD_NOTE_EGG_CFG_IDS:
        return True
    if 30000 <= cid < 40000 and isinstance(state, dict):
        learned = state.get("blizzard_gasha_learned_map")
        if isinstance(learned, dict):
            entry = learned.get(cid)
            if entry is None:
                entry = learned.get(str(cid))
            if isinstance(entry, int):
                return entry == 82
            if isinstance(entry, dict):
                return int(entry.get("base_cfg_id") or entry.get("resolved_base_id") or 0) == 82
    return False


def _resolve_gasha_tier_ico_for_hud(g_it: dict, state: Optional[dict] = None) -> str:
    ico = str(g_it.get("tier_ico") or "").strip()
    if ico:
        return ico
    price = int(g_it.get("price", 0) or 0)
    sels = (state or {}).get("weekend_selections") if isinstance(state, dict) else None
    gasha_disc = isinstance(sels, dict) and (sels.get(17, {}).get("status", 1) == 2)
    eff_p = (price * 2) if (gasha_disc and price <= 60) else price
    if eff_p >= 115:
        return "🌈"
    if eff_p >= 95:
        return "✨"
    if eff_p >= 75:
        return "🟣"
    return "🔵"


def _format_rec_buys_for_hud(
    rec_buys: list,
    catalog: Optional[dict] = None,
    state: Optional[dict] = None,
    *,
    compact: bool = False,
) -> str:
    """将 DP 算出的 recommended_shop_buys 格式化为进店前/周末胶囊同源极简文案（保留完整原名、严禁用 `+` 拼两件商品）。"""
    cat_map = catalog if catalog is not None else (get_registered_hud_callback("store_item_catalog") or {})
    eff_cat = _get_effective_store_catalog(cat_map, state)
    filtered = _filter_available_rec_buys(rec_buys, state)
    if not filtered:
        return ""
    price_map = {
        int(it.get("id", 0) or 0): int(it.get("price", 0) or 0)
        for it in ((state or {}).get("store_items") or [])
        if int(it.get("num", 0) or 0) > 0
    }
    free_buys = []
    gamble_pots = []
    safe_pots = []
    other_buys = []
    for b in filtered:
        iid = int(b.get("id", 0) or 0)
        cat = str(b.get("cat") or "")
        meta = eff_cat.get(iid, {})
        if cat == "free":
            free_buys.append(b)
        elif cat == "stamina":
            is_gamb = bool(b.get("is_gamble") or meta.get("is_gamble"))
            (gamble_pots if is_gamb else safe_pots).append(b)
        else:
            other_buys.append(b)

    def _name_of(b: dict, fallback: str) -> str:
        iid = int(b.get("id", 0) or 0)
        meta = eff_cat.get(iid, {})
        nm = clean_store_item_display_name(str(meta.get("name") or "").strip())
        if nm:
            return nm
        if _is_legacy_shira_item_id(iid, state):
            return _resolve_shirakami_item_name(iid, _is_shirakami_free_rec_buy(b, iid, price_map))
        if is_blizzard_chapter(state) and 30000 <= iid <= 31999:
            return _resolve_store_item_label(iid, int(price_map.get(iid, 0) or 0), eff_cat, state)
        return clean_store_item_display_name(
            _extract_reason_paren_label(strip_markup_to_clean_text(str(b.get("reason") or "")), fallback)
        )

    def _fmt_item(b: dict, fallback: str) -> str:
        iid = int(b.get("id", 0) or 0)
        cnt = max(1, int(b.get("count", 1) or 1))
        cnt_s = f"×{cnt}" if cnt > 1 else ""
        nm = _name_of(b, fallback)
        if compact:
            return f"{nm}{cnt_s}"
        price = price_map.get(iid)
        if price is None and b.get("price") is not None:
            price = int(b.get("price") or 0)
        p_s = f"{price * cnt}金" if (price is not None and price > 0) else ""
        return f"{nm}{cnt_s}({p_s})" if p_s else f"{nm}{cnt_s}"

    parts: list[str] = []
    for b in free_buys:
        nm = _name_of(b, "0金免费")
        parts.append(f"0金 {nm}" if nm != "0金免费" else "0金")

    if gamble_pots and safe_pots:
        g_txt = " / ".join(_fmt_item(b, "赌药") for b in gamble_pots)
        s_txt = " / ".join(_fmt_item(b, "体力药") for b in safe_pots)
        parts.append(f"先赌 {g_txt} → 备 {s_txt}")
    elif gamble_pots:
        g_txt = " / ".join(_fmt_item(b, "赌药") for b in gamble_pots)
        parts.append(g_txt if compact else f"赌 {g_txt}")
    elif safe_pots:
        parts.append(" / ".join(_fmt_item(b, "体力药") for b in safe_pots))

    for b in other_buys:
        parts.append(_fmt_item(b, "商店好货"))

    parts = list(dict.fromkeys(p for p in parts if p))
    return " / ".join(parts)


def _extract_current_step_compact(bc: str) -> str:
    """仅截取周末当前步路线文本：遇两天连招的 '➔ ②' / '→ ②' 截断，并剥离跨日延后后缀（'+ 下周一🛒...' / '+ 决赛前🛒...'），防止当日商店角标误抓次日购物。"""
    if not bc:
        return ""
    step = re.split(r"\s*[➔→]\s*②", bc, maxsplit=1)[0]
    step = re.split(r"\s*\+\s*(?:下周一|决赛前)🛒", step, maxsplit=1)[0]
    return step.strip()


def _detect_weekend_deferred_shop_label(wk: Optional[dict]) -> str:
    """当周末当前步主推把购物延后到跨日未刷新的同一家商店（'+ 决赛前🛒' / '+ 下周一🛒'）且当场无必买时，返回明确短标签替代笼统的「暂无必买」。"""
    if not isinstance(wk, dict):
        return ""
    bc = str(wk.get("best_compact") or "")
    if not bc:
        return ""
    cur_step = re.split(r"\s*[➔→]\s*②", bc, maxsplit=1)[0]
    if re.search(r"\+\s*决赛前🛒", cur_step):
        return "留决赛前买"
    if re.search(r"\+\s*下周一🛒", cur_step):
        return "留周一买"
    return ""


def _extract_free_tip_names(free_t: str) -> tuple[bool, list[str]]:
    """从周末 hud_free_tip 抽取 (是否刷店前加急, 干净商品名列表)，兼容新格式 '0金：X / Y' 与旧格式 '【X】'。"""
    clean_f = strip_markup_to_clean_text(free_t or "")
    if not clean_f:
        return False, []
    is_urgent = ("刷店前" in clean_f) or ("速领" in clean_f)
    m_brk = re.search(r"【([^】]+)】", clean_f)
    raw_names = m_brk.group(1) if m_brk else ""
    if not raw_names:
        m_col = re.search(r"0金(?:·速领)?[：:]\s*(.+)$", clean_f)
        if m_col:
            raw_names = m_col.group(1)
    if not raw_names:
        return is_urgent, []
    names = [
        clean_store_item_display_name(x.strip())
        for x in re.split(r"\s*/\s*|\s*、\s*", raw_names)
        if x.strip()
    ]
    return is_urgent, [n for n in names if n]


def _build_weekend_stacked_side_specs(
    wk: Optional[dict],
    *,
    rx: float,
    ry: float,
    show_shop: bool = True,
    include_note_egg: bool = True,
    font_scale_active: float = 0.96,
    font_scale_muted: float = 0.88,
    step_ry: float = 0.044,
    catalog: Optional[dict] = None,
    state: Optional[dict] = None,
) -> list[dict]:
    """
    构建周末右上角独立纵向堆叠胶囊：
    1. 刷出 #82 笔记继承彩蛋时（include_note_egg=True），栈顶独立生成醒目「彩蛋」胶囊；
    2. 商店提示按「买药 / 商店 / 0金」分轨独立纵向堆叠，保留完整原名、去公式尾巴、不用 `+` 拼接两件商品。
    """
    if not isinstance(wk, dict):
        return []
    cat_map = catalog if catalog is not None else (get_registered_hud_callback("store_item_catalog") or {})
    eff_cat = _get_effective_store_catalog(cat_map, state)
    price_map = {
        int(it.get("id", 0) or 0): int(it.get("price", 0) or 0)
        for it in ((state or {}).get("store_items") or [])
        if int(it.get("num", 0) or 0) > 0 and not bool(it.get("frozen", False))
    }
    grouped: list[tuple[str, str, str]] = []  # (left, right, style)

    note_egg_alert = wk.get("note_egg_alert") if include_note_egg else None
    if note_egg_alert:
        can_b = bool(note_egg_alert.get("can_buy"))
        price_n = int(note_egg_alert.get("price", 120) or 120)
        short_g = int(note_egg_alert.get("short_gold", 0) or 0)
        ne_right = f"笔记继承({price_n}金)" if can_b else f"笔记继承·差{short_g}金"
        grouped.append(("彩蛋", ne_right, "best" if can_b else "warn"))

    if show_shop:
        raw_rec_buys = wk.get("recommended_shop_buys") or []
        rec_buys = _filter_available_rec_buys(raw_rec_buys, state)
        free_urgent = ("刷店前" in str(wk.get("hud_free_tip") or ""))
        free_items: list[str] = []
        pot_items: list[str] = []
        shop_items: list[str] = []
        shop_total_cnt = 0
        shop_total_gold = 0
        pot_kinds = 0
        pot_total_cnt = 0
        pot_total_gold = 0
        pot_has_gamble = False

        if rec_buys:
            gamble_pot_lbls: list[str] = []
            safe_pot_lbls: list[str] = []
            for b in rec_buys:
                iid = int(b.get("id", 0) or 0)
                cnt = max(1, int(b.get("count", 1) or 1))
                cnt_s = f"×{cnt}" if cnt > 1 else ""
                cat = str(b.get("cat") or "")
                rsn = strip_markup_to_clean_text(str(b.get("reason") or ""))
                meta = eff_cat.get(iid, {})
                nm = clean_store_item_display_name(str(meta.get("name") or "").strip())
                unit_p = price_map.get(iid)
                if unit_p is None and b.get("price") is not None:
                    unit_p = int(b.get("price") or 0)
                if not nm and _is_legacy_shira_item_id(iid, state):
                    nm = _resolve_shirakami_item_name(iid, _is_shirakami_free_rec_buy(b, iid, price_map))
                elif not nm and is_blizzard_chapter(state) and 30000 <= iid <= 31999:
                    eff_p = int(unit_p) if unit_p is not None else (0 if cat == "free" else 1)
                    nm = _resolve_store_item_label(iid, eff_p, eff_cat, state)
                p_sfx = f"({unit_p * cnt}金)" if (unit_p is not None and unit_p > 0) else ""
                is_disc_zero = bool(
                    (unit_p == 0 and cat not in ("free", "stamina", "special"))
                    or bool(b.get("is_discounted_zero"))
                )
                if cat == "free" and not is_disc_zero:
                    free_items.append(f"{nm or '免费赠礼'}{cnt_s}")
                elif cat == "stamina":
                    is_gamb = bool(b.get("is_gamble") or meta.get("is_gamble"))
                    base_nm = nm or clean_store_item_display_name(_extract_reason_paren_label(rsn, "体力药"))
                    lbl = f"{base_nm}{cnt_s}{p_sfx}"
                    (gamble_pot_lbls if is_gamb else safe_pot_lbls).append(lbl)
                    pot_kinds += 1
                    pot_total_cnt += cnt
                    if unit_p is not None and unit_p > 0:
                        pot_total_gold += int(unit_p) * cnt
                    if is_gamb:
                        pot_has_gamble = True
                else:
                    base_nm = nm or clean_store_item_display_name(_extract_reason_paren_label(rsn, "商店好货"))
                    if is_disc_zero:
                        shop_items.append(f"折0金 {base_nm}{cnt_s}")
                    else:
                        shop_items.append(f"{base_nm}{cnt_s}{p_sfx}")
                    shop_total_cnt += cnt
                    if unit_p is not None and unit_p > 0:
                        shop_total_gold += int(unit_p) * cnt
            if gamble_pot_lbls and safe_pot_lbls:
                pot_items.append(f"先赌{' / '.join(gamble_pot_lbls)} → 备{' / '.join(safe_pot_lbls)}")
            elif gamble_pot_lbls:
                pot_items.append(f"赌 {' / '.join(gamble_pot_lbls)}")
            elif safe_pot_lbls:
                pot_items.extend(safe_pot_lbls)
        elif not raw_rec_buys:
            fu, f_names = _extract_free_tip_names(wk.get("hud_free_tip") or "")
            if fu:
                free_urgent = True
            if f_names:
                free_items.extend(f_names)
            elif strip_markup_to_clean_text(wk.get("hud_free_tip") or ""):
                free_items.append("免费赠礼")
            shop_t = strip_markup_to_clean_text(wk.get("hud_shop_tip") or "")
            if shop_t:
                cleaned = re.sub(r"^商店好货[：:]\s*", "", shop_t).strip()
                if cleaned:
                    segs: list[str] = []
                    buf: list[str] = []
                    depth = 0
                    i_ch = 0
                    n_ch = len(cleaned)
                    while i_ch < n_ch:
                        ch = cleaned[i_ch]
                        if ch in "（(":
                            depth += 1
                            buf.append(ch)
                        elif ch in "）)":
                            depth = max(0, depth - 1)
                            buf.append(ch)
                        elif depth == 0 and ch in "、/":
                            seg_s = "".join(buf).strip()
                            if seg_s:
                                segs.append(seg_s)
                            buf = []
                        elif depth == 0 and cleaned[i_ch:i_ch + 3] == " + ":
                            seg_s = "".join(buf).strip()
                            if seg_s:
                                segs.append(seg_s)
                            buf = []
                            i_ch += 2
                        else:
                            buf.append(ch)
                        i_ch += 1
                    tail_s = "".join(buf).strip()
                    if tail_s:
                        segs.append(tail_s)
                    for seg_c in segs:
                        if any(k in seg_c for k in ("饮料", "酸奶", "牛奶")) and ("特训" not in seg_c) and ("全能" not in seg_c) and ("专属" not in seg_c) and ("随机" not in seg_c) and ("偶然" not in seg_c) and ("特调" not in seg_c):
                            pot_items.append(seg_c)
                            pot_kinds += 1
                            if "赌" in seg_c:
                                pot_has_gamble = True
                        elif re.search(r"\+\d+体", seg_c):
                            pot_items.append(seg_c)
                            pot_kinds += 1
                            if "赌" in seg_c:
                                pot_has_gamble = True
                        else:
                            shop_items.append(seg_c)
            elif "🛒" in _extract_current_step_compact(wk.get("best_compact") or ""):
                bc = _extract_current_step_compact(wk.get("best_compact") or "")
                m_buy = re.search(r"🛒(.+?)(?=\s+\+\s+|\s+[➔→]\s+|\||$)", bc)
                if m_buy:
                    buy_s = strip_markup_to_clean_text(m_buy.group(1)).strip()
                    if buy_s:
                        shop_items.append(buy_s)

        free_items = list(dict.fromkeys(free_items))
        pot_items = list(dict.fromkeys(pot_items))
        shop_items = list(dict.fromkeys(shop_items))

        # 进商店前入口胶囊防炸屏：1~2 种直接展示商品名且买药独立成轨；
        # >=3 种大扫货（商店流/清仓）收敛为 1 条精简摘要，并将精力药（买药/赌药）一并整合进扫货汇总
        if len(shop_items) >= 3:
            sum_txt = _format_shop_sweep_summary(
                len(shop_items),
                shop_total_cnt,
                shop_total_gold,
                pot_kinds=pot_kinds if pot_items else 0,
                pot_total_cnt=pot_total_cnt if pot_items else 0,
                pot_total_gold=pot_total_gold if pot_items else 0,
                pot_has_gamble=pot_has_gamble,
            )
            grouped.append(("商店", sum_txt, "shop"))
        else:
            if pot_items:
                grouped.append(("买药", " · ".join(pot_items), "shop"))
            if shop_items:
                grouped.append(("商店", " · ".join(shop_items), "shop"))
        if free_items:
            grouped.append(("0金·速领" if free_urgent else "0金", " / ".join(free_items), "shop"))

        if not (pot_items or shop_items or free_items):
            empty_lbl = _resolve_empty_shop_right_text(
                state,
                catalog=cat_map,
                deferred_label=_detect_weekend_deferred_shop_label(wk),
            )
            grouped.append(("商店", empty_lbl, "muted"))

    out_specs: list[dict] = []
    for idx, (lbl, txt, sty) in enumerate(grouped):
        out_specs.append({
            "left": lbl,
            "right": txt,
            "rx": rx,
            "ry": round(ry + idx * step_ry, 4),
            "anchor": "right",
            "style": sty,
            "tail": False,
            "font_scale": font_scale_muted if sty == "muted" else font_scale_active,
        })
    return out_specs


def _extract_weekend_shop_badge_text(wk: Optional[dict]) -> str:
    """提炼周末独立薄荷绿「商店提示微窗」的精简具体内容，避免只写笼统的『先买商店好货』。"""
    if not isinstance(wk, dict):
        return ""
    parts: list[str] = []
    fu, f_names = _extract_free_tip_names(wk.get("hud_free_tip") or "")
    if f_names:
        pfx_fw = "0金·速领 " if fu else "0金 "
        parts.append(f"{pfx_fw}{' / '.join(f_names[:2])}")
    elif strip_markup_to_clean_text(wk.get("hud_free_tip") or ""):
        parts.append("0金·速领" if fu else "0金赠礼")

    shop_t = strip_markup_to_clean_text(wk.get("hud_shop_tip") or "")
    if shop_t:
        cleaned = re.sub(r"^商店好货[：:]\s*", "", shop_t).strip()
        if cleaned:
            parts.append(_truncate_badge_label(cleaned, 24))
    elif "🛒" in _extract_current_step_compact(wk.get("best_compact") or ""):
        bc = _extract_current_step_compact(wk.get("best_compact") or "")
        m_buy = re.search(r"🛒(.+?)(?=\s+\+\s+|\s+[➔→]\s+|\||$)", bc)
        if m_buy:
            buy_s = _truncate_badge_label(strip_markup_to_clean_text(m_buy.group(1)), 24)
            if buy_s:
                parts.append(buy_s)
        elif not parts:
            parts.append("按路线先买商店")

    return " · ".join(parts[:2])


def _extract_weekday_potion_rescue_info(shop_badge: str) -> Optional[dict]:
    """从平日商店角标中提取买药/赌药救训段（排除刷店前囤药），供主界面/训练界面与休息提示联动消歧。"""
    clean_sh = strip_markup_to_clean_text(shop_badge) if shop_badge else ""
    if not clean_sh:
        return None
    for part in (p.strip() for p in re.split(r"\s+·\s+", clean_sh) if p.strip()):
        if "囤药" in part or "刷店前买" in part:
            continue
        if (
            any(k in part for k in ("低体买", "低体赌", "保望月", "保训后", "保克拉"))
            or bool(re.search(r"保\d+体", part))
            or part.startswith(("买药 ", "买药：", "赌 "))
        ):
            return {
                "text": part,
                "is_gamble": part.startswith("赌 ") or ("低体赌" in part) or ("怪味" in part),
            }
    return None


def _extract_weekday_shield_rescue_info(
    shop_badge: str,
    scored: Optional[list] = None,
) -> Optional[dict]:
    """从平日商店角标中提取神之庇佑系救训段，供主界面/训练界面与休息提示联动消歧。"""
    clean_sh = strip_markup_to_clean_text(shop_badge) if shop_badge else ""
    if not clean_sh:
        return None
    matched_part = ""
    for part in (p.strip() for p in re.split(r"\s+·\s+", clean_sh) if p.strip()):
        if "神之庇佑" in part:
            matched_part = part
            break
    if not matched_part:
        return None

    train_only = [x for x in (scored or []) if 1 <= int(x.get("idx", 0) or 0) <= 6]
    fail_cands = [
        x for x in train_only if int((x.get("cmd") or {}).get("fail_rate", 0) or 0) >= 8
    ]
    has_sat_risk = any(float(x.get("sat_risk_ev", 0.0) or 0.0) > 0.0 for x in train_only)
    if scored and (not fail_cands) and (not has_sat_risk):
        return None

    zf_target = (
        max(fail_cands, key=lambda x: float(x.get("raw_zero_fail_score", x.get("score", 0.0)) or 0.0))
        if fail_cands
        else None
    )
    m_lbl = re.search(r"(神之庇佑\+{0,2})", matched_part)
    label = m_lbl.group(1) if m_lbl else "神之庇佑"
    is_free = bool(re.search(r"(?<!\d)0金", matched_part)) or ("免费" in matched_part)
    return {
        "kind": "shield",
        "text": matched_part,
        "label": label,
        "is_free": is_free,
        "target": zf_target,
    }


def _build_badges_empty(ctx: dict) -> tuple[list[dict], str]:
    return [], ""


def _is_external_scored_list(scored: Any) -> bool:
    return bool(scored) and all(
        isinstance(x, dict) and x.get("external_score") is not None for x in scored
    )


def _official_scored_order(scored: list) -> list:
    if not _is_external_scored_list(scored):
        return scored
    return sorted(scored, key=lambda x: float(x.get("score", 0.0)), reverse=True)


def _external_scored_order(scored: list) -> list:
    return sorted(
        scored,
        key=lambda x: (
            0 if x.get("external_is_best") else 1,
            int(x.get("external_rank", 99)),
            -float(x.get("external_score", 0.0)),
            int(x.get("idx", 0)),
        ),
    )


def _format_external_score_num(val: Any) -> str:
    fv = float(val or 0.0)
    if abs(fv) < 0.05:
        fv = 0.0
    return f"{fv:.1f}"


def _format_external_subject_markup(
    item: dict,
    state: Optional[dict] = None,
    *,
    stat_names: Optional[dict] = None,
    style_key: str = "best",
    include_tag: bool = True,
    suffix_warn: str = "",
) -> str:
    """外部评分模式右侧文案：保留主属性/休息名、首选短标签，并显式保留原生 `fail_rate` 提示。"""
    idx = int((item or {}).get("idx", 0) or 0)
    if idx == 0:
        base_mk = "休息回体"
    else:
        props = (state or {}).get("props") or {}
        prop_max = (state or {}).get("prop_max") or {}
        snames = stat_names or DEFAULT_STAT_NAMES
        main_id = 100 + idx
        main_name = snames.get(main_id, short_cmd_label(item.get("name", "")))
        if prop_max and (int(prop_max.get(main_id, 9999)) - int(props.get(main_id, 0))) <= 0:
            base_mk = f"{html.escape(main_name)}(满)"
        else:
            base_mk = html.escape(main_name)

    extra_plain = ""
    parts = [base_mk]
    if suffix_warn:
        extra_plain = suffix_warn
        parts.append(f" · {html.escape(suffix_warn)}")
    elif include_tag:
        ext_tag = str((item or {}).get("external_tag") or "").strip()
        if ext_tag:
            extra_plain = ext_tag
            tag_fg = "#E03A12" if style_key == "best" else "#1B5BFF"
            parts.append(f"<span size='88%' foreground='{tag_fg}'> · {html.escape(ext_tag)}</span>")

    if idx != 0:
        fail_rate = int((((item or {}).get("cmd") or {}).get("fail_rate", 0)) or 0)
        if fail_rate > 0 and ("失败" not in extra_plain) and (f"{fail_rate}%" not in extra_plain):
            if style_key == "warn":
                parts.append(f" · 失败{fail_rate}%")
            else:
                parts.append(f"<span size='88%' foreground='#D97706'> · 失败{fail_rate}%</span>")
    return "".join(parts)


def _has_actionable_shop_spec(specs: list[dict]) -> bool:
    """判定当前气泡池中是否包含待执行的可行动商店胶囊（排除 muted「暂无必买」与纯彩蛋标）。"""
    return any(sp.get("style") == "shop" for sp in (specs or ()))


_NON_WISH_910_EVENT_IDS_HUD: frozenset[int] = frozenset((9104720, 9104722))
_BUILTIN_WISH_TASKS_HUD: dict[int, dict[str, Any]] = {
    113: {"name": "零用钱200金", "kind": "gold_hold", "target": 200, "short": "攒200金"},
    114: {"name": "零用钱350金", "kind": "gold_hold", "target": 350, "short": "攒350金"},
    115: {"name": "零用钱500金", "kind": "gold_hold", "target": 500, "short": "攒500金"},
    116: {"name": "零用钱650金", "kind": "gold_hold", "target": 650, "short": "攒650金买单", "reward_mode": "ryuguji_free_shop_refresh"},
}


def _is_char_wish_event_id_hud(ev_id: Any) -> bool:
    s = str(ev_id or "").strip()
    if not s.isdigit():
        return False
    num = int(s)
    if num in _NON_WISH_910_EVENT_IDS_HUD:
        return False
    return (910000 <= num <= 919999) or (9100000 <= num <= 9199999)


def _lookup_wish_task_spec_hud(task_cfg_id: Any) -> Optional[dict[str, Any]]:
    try:
        tid = int(task_cfg_id)
    except (TypeError, ValueError):
        return None
    if tid <= 0:
        return None
    vo_fn = get_registered_hud_callback("lookup_verified_override_fn")
    if callable(vo_fn):
        try:
            vo = vo_fn("wish_tasks", tid)
            if isinstance(vo, dict):
                return vo
        except Exception:
            pass
    builtin = _BUILTIN_WISH_TASKS_HUD.get(tid)
    if isinstance(builtin, dict):
        return dict(builtin)
    ov_fn = get_registered_hud_callback("lookup_overlay_wish_task_fn")
    if callable(ov_fn):
        try:
            ov = ov_fn(tid)
            if isinstance(ov, dict):
                return ov
        except Exception:
            pass
    return None


def _lookup_wish_guide_hud(char_id: Any) -> Optional[dict[str, Any]]:
    try:
        cid = int(char_id or 0)
    except (TypeError, ValueError):
        return None
    if cid <= 0:
        return None
    wg_fn = get_registered_hud_callback("lookup_overlay_wish_guide_fn")
    if not callable(wg_fn):
        return None
    try:
        g = wg_fn(cid)
        return g if isinstance(g, dict) else None
    except Exception:
        return None


def build_wish_status_summary(state: Optional[dict]) -> dict[str, Any]:
    """
    构建通用角色心愿状态与攻略口诀的平静客观摘要（遵循零焦虑、不装懂、不乱锁金币原则）：
    - 已知 wish_tasks：显示名称/短标、实时进度 progress/target 与剩余回合；
    - 未知 task_cfg_id：优雅降级显示 `心愿任务 #{tid} · 进度 {progress} · 剩{lr}回`；
    - 命中 wish_guides.trigger_views 时附带 1 行纯文本极简口诀。
    """
    if not isinstance(state, dict):
        return {"tasks": [], "guide": None, "guide_triggered": False}

    raw_tasks = state.get("active_wish_tasks") or []
    tasks_out: list[dict[str, Any]] = []
    for t in raw_tasks:
        if not isinstance(t, dict) or int(t.get("status", 0) or 0) != 1:
            continue
        tid = int(t.get("id", 0) or 0)
        if tid <= 0:
            continue
        prog = int(t.get("progress", 0) or 0)
        lr = int(t.get("left_round", 0) or 0)
        spec = _lookup_wish_task_spec_hud(tid)
        target = int(t.get("target") or (spec.get("target") if isinstance(spec, dict) else 0) or 0)
        known = bool(spec is not None or target > 0)
        name = str(
            t.get("short")
            or t.get("name")
            or ((spec or {}).get("short") if isinstance(spec, dict) else "")
            or ((spec or {}).get("name") if isinstance(spec, dict) else "")
            or ""
        ).strip()
        rem_txt = f" · 剩{lr}回" if 0 < lr < 900 else ""
        if known and target > 0:
            lbl = name or f"心愿#{tid}"
            text = f"{lbl} {prog}/{target}{rem_txt}"
            done = prog >= target
        else:
            text = f"心愿任务 #{tid} · 进度 {prog}{rem_txt}"
            done = False
        tasks_out.append({
            "id": tid,
            "known": known,
            "progress": prog,
            "target": target if target > 0 else None,
            "left_round": lr,
            "done": done,
            "text": text,
        })

    cid = int(state.get("main_char_id") or 0)
    guide = _lookup_wish_guide_hud(cid)
    guide_triggered = False
    if isinstance(guide, dict):
        t_views = [str(v).strip().lower() for v in (guide.get("trigger_views") or []) if str(v).strip()]
        if t_views:
            cur_views = [str(v).strip().lower() for v in (state.get("active_ui_views") or ())]
            for cv in cur_views:
                if any(cv == tv or cv.endswith("/" + tv) or tv in cv for tv in t_views):
                    guide_triggered = True
                    break

    return {
        "tasks": tasks_out,
        "guide": guide,
        "guide_triggered": guide_triggered,
    }


def _build_wish_status_specs(state: Optional[dict]) -> list[dict]:
    """
    将活跃心愿任务（含未知 task_cfg_id 优雅降级）或命中 trigger_views 的攻略卡转为 1 枚轻量中性灰蓝角标。
    无活跃心愿且未命中攻略视图时返回 []（零干扰、零漂移）。
    """
    summary = build_wish_status_summary(state)
    tasks = summary.get("tasks") or []
    guide = summary.get("guide")
    guide_triggered = bool(summary.get("guide_triggered"))
    if not tasks and not (guide_triggered and isinstance(guide, dict)):
        return []

    if guide_triggered and isinstance(guide, dict):
        g_name = str(guide.get("wish_name") or "心愿攻略").strip()[:10]
        g_txt = str(guide.get("short") or guide.get("headline") or "").strip()[:48]
        if g_txt:
            return [{
                "left": f"🎯 {g_name}",
                "right": html.escape(g_txt),
                "rx": 0.145,
                "ry": 0.135,
                "anchor": "left_center",
                "style": "unknown",
                "tail": False,
                "font_scale": 0.88,
                "wish_status": True,
            }]

    first_t = tasks[0]
    more_sfx = f" (+{len(tasks) - 1})" if len(tasks) > 1 else ""
    left_lbl = "🎯 心愿进度" if first_t["known"] else "🎯 未知心愿"
    return [{
        "left": left_lbl,
        "right": html.escape(f"{first_t['text']}{more_sfx}"),
        "rx": 0.145,
        "ry": 0.135,
        "anchor": "left_center",
        "style": "unknown",
        "tail": False,
        "font_scale": 0.88,
        "wish_status": True,
    }]


def _is_weekday_shop_refresh_eve(state: Optional[dict]) -> bool:
    """
    判定当前平日是否为次日商店刷新的最后清仓窗口：
    - 第 2 周周二 (exp_round == 9)：W1 store_id=8 贯穿 R01~R09，R10 周三首刷；
    - 第 5 周周二 (exp_round == 30)：龙宫寺 650 金心愿达标前夜，次日 R31 触发买单并刷新货架与岚山 6 槽；
    - 第 7 周周二 (exp_round == 44)：49R 剧本 (ch5/ch6) store_id=14 贯穿 R43~R44，R45 周三刷新终店。
    （保持零向上依赖 ev.*，维持公开源码严格 DAG。）
    """
    if not isinstance(state, dict):
        return False
    if int(state.get("round_type", 1) or 1) != 1:
        return False
    exp_r = int(state.get("exp_round", 0) or 0)
    if exp_r in (9, 44):
        return True
    gt = state.get("active_gold_task")
    if isinstance(gt, dict) and int(gt.get("status", 0) or 0) == 1:
        tid = int(gt.get("id", 0) or 0)
        target = int(gt.get("target", gt.get("target_gold", 0)) or 0)
        deadline_r = int(gt.get("deadline_round", 31) or 31)
        rmode = str(gt.get("reward_mode") or "").strip().lower()
        is_ryu_650 = (tid == 116) or (rmode == "ryuguji_free_shop_refresh") or (tid in (0, 113, 114, 115) and target >= 650)
        if is_ryu_650 and exp_r == (deadline_r - 1):
            gold_now = max(0, int(state.get("gold", 0) or 0))
            if gold_now >= target:
                return True
            _shira_gold_map = {30015: 60, 30016: 66, 30017: 72, 30018: 75, 30019: 78, 30020: 81, 30021: 84}
            free_cash = 0
            for it in (state.get("store_items") or []):
                if not isinstance(it, dict) or int(it.get("num", 0) or 0) <= 0 or bool(it.get("frozen", False)):
                    continue
                if int(it.get("price", 0) or 0) != 0:
                    continue
                iid = int(it.get("id", 0) or 0)
                qty = max(1, int(it.get("num", 1) or 1))
                if iid in (1151, 31056):
                    free_cash += 50 * qty
                elif iid in (1152, 31057):
                    free_cash += 100 * qty
                elif iid in _shira_gold_map:
                    free_cash += _shira_gold_map[iid] * qty
            return (gold_now + free_cash) >= target
    return False


def _build_ycjm02_return_to_shop_spec(
    tr_a: dict,
    *,
    right_text: str = "明日刷店 · 先去商店",
) -> dict:
    """
    刷店前夜未清仓却点进训练界面 (ycjm02) 时的折返提醒胶囊：
    紧贴右上角「返回」按钮左侧，用警示莓红提醒先退回清仓；
    同时不遮蔽训练 EV 数值（Fail-Open 降级），避免商店判定偶发误报时把玩家卡死。
    """
    back_btn = (tr_a or {}).get("back_btn") or {"rx": 0.950, "ry": 0.045}
    brx = float(back_btn.get("rx", 0.950))
    bry = float(back_btn.get("ry", 0.045))
    return {
        "left": "↩ 退回清仓",
        "right": right_text,
        "rx": round(max(0.55, brx - 0.058), 4),
        "ry": round(bry, 4),
        "anchor": "right",
        "style": "warn",
        "tail": False,
    }


def _has_weekday_refresh_must_buy(
    shop_badge: str,
    shop_items: Optional[list],
    pot_rescue: Optional[dict] = None,
    shield_rescue: Optional[dict] = None,
) -> bool:
    """
    判定刷店前夜（R09 / R44）是否存在「错过必亏」的强刚需未清仓项，用于分级软化主界面入口门控与训练页退回提醒：
    - 强刚需（返回 True）：
      主界面 (ycjm01) 隐藏训练入口气泡引导先逛店；若玩家仍主动进入训练页 (ycjm02)，
      保留「↩ 退回清仓」警示胶囊但照常显示训练 EV 数值（避免误判卡死）；
      涵盖 0 金免费/速领、折 0 金、买药/赌药/囤药/保体线、庇佑救训、复利与特供项（bond/facility/buff/special/gold_arb）；
    - 仅剩普通付费纯属性书（全部为 kind == 'stat' 且 price > 0、非折0金）：
      返回 False（不隐藏主界面训练入口也不弹退回清仓，仅在右上角保留商店胶囊提示）。
    """
    if pot_rescue is not None or shield_rescue is not None:
        return True
    if shop_items is not None:
        for x in shop_items:
            if not isinstance(x, dict):
                continue
            k = str(x.get("kind") or "")
            price = int(x.get("price", 0) or 0)
            if k != "stat" or price <= 0 or bool(x.get("is_discounted_zero")):
                return True
        return False
    raw = str(shop_badge or "")
    clean = strip_markup_to_clean_text(raw)
    if not clean:
        return False
    if any(tok in raw for tok in ("🎁", "🏷️", "🛒", "🎰", "⚡")):
        return True
    if bool(re.search(r"(?<!\d)0金", clean)) or any(
        kw in clean for kw in ("折0金", "免费", "原30折0", "买药", "囤药", "庇佑", "刷店前")
    ):
        return True
    if bool(re.search(r"保\d+体", clean)) or any(
        p.strip().startswith("赌 ") for p in re.split(r"\s+·\s+", clean)
    ):
        return True
    return "🛍️" not in raw


def _has_weekend_refresh_must_buy(wk: Optional[dict], wk_side_specs: list[dict]) -> bool:
    """判定周末刷店前夜（W2~W6 周日）是否存在强刚需未清仓项（排除仅剩普通付费纯属性书）。"""
    if not _has_actionable_shop_spec(wk_side_specs):
        return False
    if not isinstance(wk, dict):
        return True
    if any(sp.get("left") in ("0金", "0金·速领", "免费", "买药") for sp in (wk_side_specs or ())):
        return True
    rec_buys = wk.get("recommended_shop_buys")
    if isinstance(rec_buys, list) and rec_buys:
        for b in rec_buys:
            if not isinstance(b, dict):
                continue
            cat = str(b.get("cat") or "")
            price = int(b.get("price", 0) or 0)
            if cat != "stat" or price <= 0 or bool(b.get("is_discounted_zero")):
                return True
        return False
    return True


def _is_strict_weekday_shop_first(
    shop_badge: str,
    pot_rescue: Optional[dict],
    shield_rescue: Optional[dict],
    *,
    state: Optional[dict] = None,
    has_refresh_must_buy: Optional[bool] = None,
) -> bool:
    """
    判定平日主界面是否存在严格「先 A(商店) → 再 B(训练/休息)」前置动作：
    - 买药/赌药救训 (pot_rescue) 或 买/领神之庇佑救训 (shield_rescue)；
    - 望月/克拉丽丝保体线买药 (`保XX体`)；
    - 刷店前急领/急买 (`0金·速领` / `刷店前`)；
    - 周二刷店前夜 (R09 / R44) 存在强刚需未清仓项（0金/折0金/囤药/复利/特供；仅剩普通付费属性书时不阻断）。
    常规非刷店日的可选投资好货（如器材手册/普通属性书）返回 False，不阻断训练气泡。
    """
    if pot_rescue is not None or shield_rescue is not None:
        return True
    clean = strip_markup_to_clean_text(shop_badge or "")
    if _is_weekday_shop_refresh_eve(state):
        if has_refresh_must_buy if has_refresh_must_buy is not None else _has_weekday_refresh_must_buy(shop_badge, None):
            return True
    if not clean:
        return False
    return bool(
        "0金·速领" in clean
        or "刷店前" in clean
        or re.search(r"保\d+体", clean)
    )


def _format_ycjm01_shop_first_trough(
    base_trough: str,
    pot_rescue: Optional[dict],
    shield_rescue: Optional[dict],
    scored: list,
    *,
    is_refresh_eve: bool = False,
) -> str:
    """平日主界面启用先逛店门控压掉 B 气泡时，把关键救训/刷店清仓说明补在顶栏中防止丢信息。"""
    prefix = ""
    best = scored[0] if scored else None
    is_rest_top = bool(best and int(best.get("idx", 0) or 0) == 0)
    if pot_rescue is not None:
        if is_rest_top:
            act_txt = "先赌药救训·未中再休" if pot_rescue.get("is_gamble") else "先买药救训·不买再休"
        else:
            act_txt = "先赌药再训" if pot_rescue.get("is_gamble") else "先买药再训"
        prefix = f"<span foreground='#D97706' weight='bold'>{act_txt}</span>"
    elif shield_rescue is not None:
        base_s = "先领庇佑救训·不领再休" if shield_rescue.get("is_free") else "先买庇佑救训·不买再休"
        tgt = shield_rescue.get("target")
        if tgt is not None:
            zf_ev = float(tgt.get("raw_zero_fail_score", tgt.get("score", 0.0)) or 0.0)
            base_s = f"{base_s}(庇佑→EV {zf_ev:.0f})"
        prefix = f"<span foreground='#D97706' weight='bold'>{base_s}</span>"
    elif is_refresh_eve:
        prefix = "<span foreground='#F03E5A' weight='bold'>明日刷店 · 先清商店</span>"
    if not prefix:
        return base_trough
    return f"{prefix}｜{base_trough}" if base_trough else prefix


def _build_badges_ycjm01(ctx: dict) -> tuple[list[dict], str]:
    state = ctx["state"]
    anc = ctx["anc"]
    snames = ctx["snames"]
    show_train = ctx["show_train"]
    show_shop = ctx["show_shop"]
    show_sec = ctx["show_sec"]
    scored = ctx["last_turn_scored"] or []
    is_ext_mode = _is_external_scored_list(scored)
    official_scored = _official_scored_order(scored) if is_ext_mode else scored
    last_wk_adv = ctx.get("last_wk_adv")
    wd_out_wk = (
        last_wk_adv
        if (isinstance(last_wk_adv, dict) and last_wk_adv.get("is_weekday_outing"))
        else None
    )
    wd_out_best = bool(wd_out_wk and (wd_out_wk.get("best_act") or (0, 0))[0] > 0)

    specs: list[dict] = []
    trough_line = ""
    main_a = anc.get("main_screen", {})
    tr_btn = main_a.get("train_entry", {"rx": 0.840, "ry": 0.868, "top_edge_ry": 0.790})
    rs_btn = main_a.get("rest_entry", {"rx": 0.880, "ry": 0.648, "top_edge_ry": 0.614})
    sh_btn = main_a.get("shop_entry", {"rx": 0.920, "ry": 0.165, "badge_rx": 0.862, "badge_ry": 0.215})
    tr_top_ry = float(tr_btn.get("top_edge_ry", 0.790))
    rs_top_ry = float(rs_btn.get("top_edge_ry", 0.614))

    extract_shop_fn = ctx["extract_weekday_shop_badge_fn"]
    shop_badge = (
        _call_with_optional_strategy(extract_shop_fn, state, official_scored, strategy=ctx.get("strategy"))
        if (show_shop and extract_shop_fn)
        else ""
    ) or ""
    shop_specs_01: list[dict] = []
    wd_shop_items_01: Optional[list] = None
    if show_shop:
        wd_shop_items_01 = _resolve_weekday_shop_items_for_hud(ctx, state, official_scored)
        shop_specs_01 = _build_stacked_shop_specs(
            shop_badge,
            rx=float(sh_btn.get("badge_rx", sh_btn["rx"] - 0.058)),
            ry=float(sh_btn.get("badge_ry", sh_btn["ry"] + 0.045)),
            font_scale_active=1.0,
            font_scale_muted=0.90,
            step_ry=0.044,
            shop_items=wd_shop_items_01,
            empty_right=_resolve_empty_shop_right_text(
                state,
                catalog=ctx.get("catalog"),
                stat_names=ctx.get("snames"),
            ),
        )
    has_actionable_shop_01 = _has_actionable_shop_spec(shop_specs_01)
    is_refresh_eve_01 = _is_weekday_shop_refresh_eve(state)
    pot_rescue_01 = _extract_weekday_potion_rescue_info(shop_badge) if shop_badge else None
    shield_rescue_01 = (
        None
        if pot_rescue_01 is not None
        else (_extract_weekday_shield_rescue_info(shop_badge, official_scored) if shop_badge else None)
    )
    has_refresh_must_buy_01 = bool(
        has_actionable_shop_01
        and _has_weekday_refresh_must_buy(shop_badge, wd_shop_items_01, pot_rescue_01, shield_rescue_01)
    )
    strict_shop_first_01 = bool(
        show_shop
        and has_actionable_shop_01
        and _is_strict_weekday_shop_first(
            shop_badge,
            pot_rescue_01,
            shield_rescue_01,
            state=state,
            has_refresh_must_buy=has_refresh_must_buy_01,
        )
    )

    if show_train and scored and is_ext_mode and not wd_out_best and not strict_shop_first_01:
        ext_ordered = _external_scored_order(scored)
        best_ext = ext_ordered[0]
        if int(best_ext.get("idx", 0) or 0) == 0:
            specs.append({
                "left": f"★ {_format_external_score_num(best_ext['external_score'])}",
                "right": _format_external_subject_markup(
                    best_ext, state, stat_names=snames, style_key="best", include_tag=True
                ),
                "rx": rs_btn["rx"] - 0.015,
                "ry": rs_top_ry,
                "anchor": "bottom_center",
                "style": "best",
                "tail": True,
            })
            if show_sec:
                t1_ext = next((x for x in ext_ordered[1:] if 1 <= int(x.get("idx", 0) or 0) <= 6), None)
                if t1_ext is not None:
                    specs.append({
                        "left": f"#{int(t1_ext.get('external_rank', 2))} {_format_external_score_num(t1_ext['external_score'])}",
                        "right": _format_external_subject_markup(
                            t1_ext, state, stat_names=snames, style_key="second", include_tag=False
                        ),
                        "rx": tr_btn["rx"],
                        "ry": tr_top_ry,
                        "anchor": "bottom_center",
                        "style": "second",
                        "tail": True,
                    })
        else:
            train_alts_ext = [x for x in ext_ordered[1:] if 1 <= int(x.get("idx", 0) or 0) <= 6]
            t2_ext = train_alts_ext[0] if (show_sec and train_alts_ext) else None
            primary_rx_ext = (tr_btn["rx"] + 0.032) if t2_ext else tr_btn["rx"]
            specs.append({
                "left": f"★ {_format_external_score_num(best_ext['external_score'])}",
                "right": _format_external_subject_markup(
                    best_ext, state, stat_names=snames, style_key="best", include_tag=True
                ),
                "rx": primary_rx_ext,
                "ry": tr_top_ry,
                "anchor": "bottom_center",
                "style": "best",
                "tail": True,
            })
            if t2_ext is not None:
                specs.append({
                    "left": f"#{int(t2_ext.get('external_rank', 2))} {_format_external_score_num(t2_ext['external_score'])}",
                    "right": _format_external_subject_markup(
                        t2_ext, state, stat_names=snames, style_key="second", include_tag=False
                    ),
                    "style": "second",
                    "tail": False,
                    "font_scale": 0.92,
                    "left_of_prev": True,
                })
            rest_ext = next((x for x in ext_ordered[1:] if int(x.get("idx", 0) or 0) == 0), None)
            if show_sec and rest_ext is not None:
                specs.append({
                    "left": f"#{int(rest_ext.get('external_rank', 7))} {_format_external_score_num(rest_ext['external_score'])}",
                    "right": "休息回体",
                    "rx": rs_btn["rx"] - 0.015,
                    "ry": rs_top_ry,
                    "anchor": "bottom_center",
                    "style": "second",
                    "tail": True,
                    "font_scale": 0.92,
                })
    elif show_train and scored and not strict_shop_first_01:
        best = scored[0]
        if best.get("idx", 0) == 0:
            if wd_out_best:
                rest_left_01 = f"EV {best['score']:.0f}"
                rest_right_01 = "休息回体·野上外出更优"
                rest_style_01 = "warn"
            elif pot_rescue_01 is not None:
                rest_left_01 = f"EV {best['score']:.0f}"
                rest_right_01 = "先赌药救训·未中再休" if pot_rescue_01["is_gamble"] else "先买药救训·不买再休"
                rest_style_01 = "warn"
            elif shield_rescue_01 is not None:
                rest_left_01 = f"EV {best['score']:.0f}"
                rest_right_01 = (
                    "先领庇佑救训·不领再休" if shield_rescue_01["is_free"] else "先买庇佑救训·不买再休"
                )
                rest_style_01 = "warn"
            else:
                rest_left_01 = f"★ EV {best['score']:.0f}"
                rest_right_01 = "休息回体"
                rest_style_01 = "best"
            specs.append({
                "left": rest_left_01,
                "right": rest_right_01,
                "rx": rs_btn["rx"] - 0.015,
                "ry": rs_top_ry,
                "anchor": "bottom_center",
                "style": rest_style_01,
                "tail": True,
            })
            if shield_rescue_01 is not None and shield_rescue_01.get("target") is not None:
                zf_t01 = shield_rescue_01["target"]
                zf_ev_01 = float(zf_t01.get("raw_zero_fail_score", zf_t01.get("score", 0.0)) or 0.0)
                specs.append({
                    "left": f"庇佑→EV {zf_ev_01:.0f}",
                    "right": format_train_subject_markup(
                        zf_t01, state, stat_names=snames, style_key="second", include_tag=False
                    ),
                    "rx": tr_btn["rx"],
                    "ry": tr_top_ry,
                    "anchor": "bottom_center",
                    "style": "second",
                    "tail": True,
                })
            elif show_sec and len(scored) > 1:
                s2 = scored[1]
                diff = max(0.0, best["score"] - s2["score"])
                if diff <= 30.0:
                    specs.append({
                        "left": f"EV {s2['score']:.0f}",
                        "right": format_train_subject_markup(
                            s2, state, stat_names=snames, style_key="second", include_tag=False
                        ),
                        "rx": tr_btn["rx"],
                        "ry": tr_top_ry,
                        "anchor": "bottom_center",
                        "style": "second",
                        "tail": True,
                    })
        else:
            train_alts = [x for x in scored[1:] if 1 <= int(x.get("idx", 0)) <= 6]
            close_t2 = (
                train_alts[0]
                if (show_sec and train_alts and (best["score"] - train_alts[0]["score"]) <= 22.0)
                else None
            )
            right_txt = format_train_subject_markup(
                best,
                state,
                stat_names=snames,
                style_key="warn" if wd_out_best else "best",
                include_tag=not wd_out_best,
                suffix_warn="野上外出更优" if wd_out_best else "",
            )
            primary_rx = (tr_btn["rx"] + 0.032) if close_t2 else tr_btn["rx"]
            specs.append({
                "left": f"EV {best['score']:.0f}" if wd_out_best else f"★ EV {best['score']:.0f}",
                "right": right_txt,
                "rx": primary_rx,
                "ry": tr_top_ry,
                "anchor": "bottom_center",
                "style": "warn" if wd_out_best else "best",
                "tail": True,
            })
            if close_t2:
                specs.append({
                    "left": f"EV {close_t2['score']:.0f}",
                    "right": format_train_subject_markup(
                        close_t2, state, stat_names=snames, style_key="second", include_tag=False
                    ),
                    "style": "second",
                    "tail": False,
                    "font_scale": 0.92,
                    "left_of_prev": True,
                })
            rest_item = next((x for x in scored[1:] if x.get("idx", 0) == 0), None)
            if show_sec and rest_item and (best["score"] - rest_item["score"]) <= 22.0:
                specs.append({
                    "left": f"EV {rest_item['score']:.0f}",
                    "right": "休息回体",
                    "rx": rs_btn["rx"] - 0.015,
                    "ry": rs_top_ry,
                    "anchor": "bottom_center",
                    "style": "second",
                    "tail": True,
                    "font_scale": 0.92,
                })

    if show_shop:
        specs.extend(shop_specs_01)
    wish_specs_01 = _build_wish_status_specs(state)
    if wish_specs_01:
        specs.extend(wish_specs_01)
    if show_train:
        if wd_out_wk and wd_out_best:
            out_ev_d = _wk_display_ev(wd_out_wk, float(wd_out_wk.get("best_ev", 0.0)), wd_out_wk.get("net_best_ev"))
            out_comp_d = strip_markup_to_clean_text(wd_out_wk.get("best_compact") or "野上额外出行")[:36]
            trough_line = (
                f"<span foreground='#7C3AED' weight='bold'>🌴野上外出更优</span>｜"
                f"EV {out_ev_d:.0f} {html.escape(out_comp_d)}"
            )
            if strict_shop_first_01 and is_refresh_eve_01:
                trough_line = f"<span foreground='#F03E5A' weight='bold'>明日刷店 · 先清商店</span>｜{trough_line}"
        else:
            trough_line = build_weekday_trough_line(
                state,
                official_scored,
                include_shop=False,
                format_weekday_hud_tips_fn=ctx["format_weekday_hud_tips_fn"],
                get_whistle_step_fn=ctx["get_whistle_step_fn"],
                check_lineup_and_equip_synergy_fn=ctx["check_lineup_and_equip_synergy_fn"],
                strategy=ctx.get("strategy"),
            )
            if wd_out_wk and wd_out_wk.get("best_outing_opt"):
                o_opt = wd_out_wk["best_outing_opt"]
                o_net = float(o_opt.get("net_total_ev", 0.0))
                trough_line = (
                    f"{trough_line}｜<span foreground='#7C3AED'>🌴野上可外出(EV {o_net:.0f})</span>"
                    if trough_line
                    else f"<span foreground='#7C3AED'>🌴野上可外出(EV {o_net:.0f})</span>"
                )
            if strict_shop_first_01:
                trough_line = _format_ycjm01_shop_first_trough(
                    trough_line,
                    pot_rescue_01,
                    shield_rescue_01,
                    official_scored,
                    is_refresh_eve=is_refresh_eve_01,
                )
    elif shop_badge:
        trough_line = f"商店｜<span foreground='#E03A12'>{html.escape(strip_markup_to_clean_text(shop_badge))}</span>"
    return specs, trough_line


def _wk_display_ev(wk: dict, raw_ev: float, net_ev: Optional[float] = None) -> float:
    """统一读取周末净增 EV（扣除进周末前底仓留金势能），兼容未提供 net/base 字段的精简测试桩。"""
    if net_ev is not None:
        return float(net_ev)
    return float(raw_ev) - float(wk.get("base_keep_gold_ev", 0.0) or 0.0)


def _build_badges_ycjm02(ctx: dict) -> tuple[list[dict], str]:
    state = ctx["state"]
    anc = ctx["anc"]
    snames = ctx["snames"]
    show_train = ctx["show_train"]
    show_shop = ctx["show_shop"]
    show_sec = ctx["show_sec"]
    last_wk_adv = ctx["last_wk_adv"]

    if not show_train and not show_shop:
        return [], ""

    specs: list[dict] = []
    trough_line = ""
    tr_a = anc.get("train_screen", {})
    btns = tr_a.get("buttons", {})
    right_rx = float(tr_a.get("badge_right_rx", 0.742))
    tr_shop_a = tr_a.get("shop_badge", {"rx": 0.972, "ry": 0.118})

    if int(state.get("round_type", 1) or 1) == 2 and last_wk_adv and last_wk_adv.get("scored_sat_trains"):
        wk = last_wk_adv
        sat_trains = wk.get("scored_sat_trains") or []
        top_ev = _wk_display_ev(
            wk,
            float(wk.get("best_ev", sat_trains[0].get("route_ev", sat_trains[0]["score"]))),
            wk.get("net_best_ev"),
        )
        is_two_day_tr = bool(wk.get("is_two_day_plan"))
        act_map_tr = wk.get("act_ev_map") or {}
        best_act_tr = wk.get("best_act")
        outing_is_best = bool(best_act_tr and int(best_act_tr[0]) != 0)
        out_lbl_tr = _WEEKEND_ACT_SHORT_LABELS.get(
            int(best_act_tr[0]) if best_act_tr else -1, "外出"
        )
        wk_shop_txt = _extract_weekend_shop_badge_text(wk) if show_shop else ""
        wk_side_specs: list[dict] = []
        if show_shop or wk.get("note_egg_alert"):
            wk_side_specs = _build_weekend_stacked_side_specs(
                wk,
                rx=float(tr_shop_a.get("rx", 0.972)),
                ry=float(tr_shop_a.get("ry", 0.118)),
                show_shop=show_shop,
                include_note_egg=True,
                font_scale_active=0.92,
                font_scale_muted=0.88,
                step_ry=0.042,
                catalog=ctx["catalog"],
                state=state,
            )
        gate_by_shop_wk_02 = bool(
            show_shop
            and _is_shop_before_action_weekend(state=state, wk=wk)
            and _has_weekend_refresh_must_buy(wk, wk_side_specs)
        )
        if show_train and gate_by_shop_wk_02:
            specs.append(_build_ycjm02_return_to_shop_spec(tr_a, right_text="明日刷店 · 先去商店"))
        if show_train:
            max_n = 3 if show_sec else 1
            for rank_i, t_item in enumerate(sat_trains[:max_n]):
                b_coord = btns.get(str(t_item["idx"]))
                if not b_coord:
                    continue
                t_ev = _wk_display_ev(
                    wk,
                    float(t_item.get("route_ev", t_item["score"])),
                    t_item.get("net_route_ev"),
                )
                sat_one_ev = (act_map_tr.get((0, int(t_item["idx"]))) or {}).get("sat_ev", t_item.get("score"))
                sat_sfx = f" (今{sat_one_ev:+.0f})" if (is_two_day_tr and sat_one_ev is not None) else ""
                if rank_i == 0 and not outing_is_best:
                    r_txt = format_train_subject_markup(
                        t_item, state, stat_names=snames, style_key="best", include_tag=True
                    ) + sat_sfx
                    specs.append({
                        "left": f"★ 两天{t_ev:.0f}" if is_two_day_tr else f"★ EV {t_ev:.0f}",
                        "right": r_txt,
                        "rx": right_rx,
                        "ry": b_coord["ry"],
                        "anchor": "right",
                        "style": "best",
                    })
                elif rank_i == 0 and outing_is_best:
                    warn_sfx = (
                        f"退回{out_lbl_tr}({top_ev:.0f})"
                        if (not is_two_day_tr and top_ev > t_ev + 0.5)
                        else f"退回{out_lbl_tr}更优"
                    )
                    r_txt = format_train_subject_markup(
                        t_item,
                        state,
                        stat_names=snames,
                        style_key="warn",
                        include_tag=False,
                        suffix_warn=warn_sfx,
                    )
                    specs.append({
                        "left": f"两天{t_ev:.0f}" if is_two_day_tr else f"EV {t_ev:.0f}",
                        "right": r_txt,
                        "rx": right_rx,
                        "ry": b_coord["ry"],
                        "anchor": "right",
                        "style": "warn",
                    })
                elif show_sec:
                    diff = max(0.0, top_ev - t_ev)
                    if diff <= 32.0:
                        r_txt = format_train_subject_markup(
                            t_item, state, stat_names=snames, style_key="second", include_tag=True
                        ) + sat_sfx
                        specs.append({
                            "left": f"两天{t_ev:.0f}" if is_two_day_tr else f"EV {t_ev:.0f}",
                            "right": r_txt,
                            "rx": right_rx,
                            "ry": b_coord["ry"],
                            "anchor": "right",
                            "style": "second",
                        })
        specs.extend(wk_side_specs)
        note_egg_tr = wk.get("note_egg_alert")
        ne_tr_prefix = ""
        if note_egg_tr:
            ne_tr_short = note_egg_tr.get("short_text") or "🌈扭蛋出笔记继承"
            ne_tr_color = "#C026D3" if note_egg_tr.get("can_buy") else "#D97706"
            ne_tr_prefix = f"<span foreground='{ne_tr_color}'>{html.escape(ne_tr_short)}</span>｜"
        if show_train:
            sat_bc = simplify_weekend_route_for_display(
                wk.get("best_compact", ""),
                wk.get("recommended_shop_buys"),
                catalog=ctx["catalog"],
                state=state,
                wk=wk,
                strip_emoji=True,
            )
            if gate_by_shop_wk_02:
                trough_line = f"{ne_tr_prefix}<span foreground='#F03E5A' weight='bold'>明日刷店 · 退回清仓</span>｜{wk.get('day_tag', '周日')}｜{sat_bc}"
            else:
                trough_line = f"{ne_tr_prefix}{wk.get('day_tag', '周六')}｜{sat_bc}"
        elif wk_shop_txt:
            trough_line = f"{ne_tr_prefix}商店｜<span foreground='#E03A12'>{html.escape(wk_shop_txt)}</span>"
        elif ne_tr_prefix:
            trough_line = ne_tr_prefix.rstrip("｜")
        return specs, trough_line

    scored = ctx["last_turn_scored"] or []
    is_ext_mode_02 = _is_external_scored_list(scored)
    official_scored_02 = _official_scored_order(scored) if is_ext_mode_02 else scored
    train_only = [x for x in scored if 1 <= int(x.get("idx", 0)) <= 6]
    rest_top = bool(scored and scored[0].get("idx", 0) == 0)
    wd_out_wk_02 = (
        last_wk_adv
        if (isinstance(last_wk_adv, dict) and last_wk_adv.get("is_weekday_outing"))
        else None
    )
    wd_out_best_02 = bool(wd_out_wk_02 and (wd_out_wk_02.get("best_act") or (0, 0))[0] > 0)
    ref_top_ev = scored[0]["score"] if scored else (train_only[0]["score"] if train_only else 0.0)
    if show_train:
        max_n = 3 if show_sec else 1
    extract_shop_fn = ctx["extract_weekday_shop_badge_fn"]
    shop_badge = (
        _call_with_optional_strategy(extract_shop_fn, state, official_scored_02, strategy=ctx.get("strategy"))
        if (show_shop and extract_shop_fn)
        else ""
    ) or ""
    shop_specs_02: list[dict] = []
    wd_shop_items_02: Optional[list] = None
    if show_shop:
        wd_shop_items_02 = _resolve_weekday_shop_items_for_hud(ctx, state, official_scored_02)
        shop_specs_02 = _build_stacked_shop_specs(
            shop_badge,
            rx=float(tr_shop_a.get("rx", 0.972)),
            ry=float(tr_shop_a.get("ry", 0.118)),
            font_scale_active=0.92,
            font_scale_muted=0.88,
            step_ry=0.042,
            shop_items=wd_shop_items_02,
            empty_right=_resolve_empty_shop_right_text(
                state,
                catalog=ctx.get("catalog"),
                stat_names=ctx.get("snames"),
            ),
        )
    pot_rescue_02 = _extract_weekday_potion_rescue_info(shop_badge) if shop_badge else None
    shield_rescue_02 = (
        None
        if pot_rescue_02 is not None
        else (_extract_weekday_shield_rescue_info(shop_badge, official_scored_02) if shop_badge else None)
    )
    clear_before_train_02 = bool(
        show_shop
        and _is_weekday_shop_refresh_eve(state)
        and _has_actionable_shop_spec(shop_specs_02)
        and _has_weekday_refresh_must_buy(shop_badge, wd_shop_items_02, pot_rescue_02, shield_rescue_02)
    )
    if show_train and clear_before_train_02:
        if pot_rescue_02 is not None:
            ret_right = "明日刷店 · 先赌药清仓" if pot_rescue_02.get("is_gamble") else "明日刷店 · 先买药清仓"
        elif shield_rescue_02 is not None:
            ret_right = "明日刷店 · 先领庇佑清仓" if shield_rescue_02.get("is_free") else "明日刷店 · 先买庇佑清仓"
        else:
            ret_right = "明日刷店 · 先去商店"
        specs.append(_build_ycjm02_return_to_shop_spec(tr_a, right_text=ret_right))

    zf_target_02 = (
        shield_rescue_02.get("target")
        if (rest_top and not wd_out_best_02 and shield_rescue_02 is not None)
        else None
    )
    zf_target_idx_02 = int(zf_target_02.get("idx", 0) or 0) if zf_target_02 else 0
    zf_target_rendered_02 = False

    if is_ext_mode_02 and not wd_out_best_02:
        ext_ordered_02 = _external_scored_order(scored)
        rest_top_ext_02 = bool(ext_ordered_02 and int(ext_ordered_02[0].get("idx", 0) or 0) == 0)
        train_ext_02 = [x for x in ext_ordered_02 if 1 <= int(x.get("idx", 0) or 0) <= 6]
        if show_train and train_ext_02:
            visible_ext_02 = train_ext_02 if show_sec else train_ext_02[:1]
            for rank_i, item in enumerate(visible_ext_02):
                b_coord = btns.get(str(item["idx"]))
                if not b_coord:
                    continue
                is_best_item = bool(item.get("external_is_best")) and not rest_top_ext_02
                if is_best_item:
                    specs.append({
                        "left": f"★ {_format_external_score_num(item['external_score'])}",
                        "right": _format_external_subject_markup(
                            item, state, stat_names=snames, style_key="best", include_tag=True
                        ),
                        "rx": right_rx,
                        "ry": b_coord["ry"],
                        "anchor": "right",
                        "style": "best",
                    })
                elif rank_i == 0 and rest_top_ext_02:
                    specs.append({
                        "left": f"#{int(item.get('external_rank', 2))} {_format_external_score_num(item['external_score'])}",
                        "right": _format_external_subject_markup(
                            item,
                            state,
                            stat_names=snames,
                            style_key="warn",
                            include_tag=False,
                            suffix_warn="退回休息更优",
                        ),
                        "rx": right_rx,
                        "ry": b_coord["ry"],
                        "anchor": "right",
                        "style": "warn",
                    })
                else:
                    specs.append({
                        "left": f"#{int(item.get('external_rank', rank_i + 1))} {_format_external_score_num(item['external_score'])}",
                        "right": _format_external_subject_markup(
                            item, state, stat_names=snames, style_key="second", include_tag=False
                        ),
                        "rx": right_rx,
                        "ry": b_coord["ry"],
                        "anchor": "right",
                        "style": "second",
                    })
        if show_shop:
            specs.extend(shop_specs_02)
        if not show_train:
            if shop_badge:
                trough_line = f"商店｜<span foreground='#E03A12'>{html.escape(strip_markup_to_clean_text(shop_badge))}</span>"
        elif rest_top_ext_02 and ext_ordered_02:
            r0 = ext_ordered_02[0]
            r0_tag = str(r0.get("external_tag") or "").strip()
            r0_tag_sfx = f" · {html.escape(r0_tag)}" if r0_tag else ""
            trough_line = (
                f"{int(state.get('round', 1)):02d}训｜"
                f"<span foreground='#F03E5A'>退回休息 (★ {_format_external_score_num(r0['external_score'])}{r0_tag_sfx})</span>"
            )
        else:
            trough_line = build_weekday_trough_line(
                state,
                official_scored_02,
                include_shop=False,
                format_weekday_hud_tips_fn=ctx["format_weekday_hud_tips_fn"],
                get_whistle_step_fn=ctx["get_whistle_step_fn"],
                check_lineup_and_equip_synergy_fn=ctx["check_lineup_and_equip_synergy_fn"],
                strategy=ctx.get("strategy"),
            )
        if show_train and clear_before_train_02:
            ret_prefix = "<span foreground='#F03E5A' weight='bold'>明日刷店 · 退回清仓</span>"
            trough_line = f"{ret_prefix}｜{trough_line}" if trough_line else ret_prefix
        return specs, trough_line

    if show_train and scored:
        for rank_i, item in enumerate(train_only[:max_n]):
            b_coord = btns.get(str(item["idx"]))
            if not b_coord:
                continue
            item_idx_02 = int(item.get("idx", 0) or 0)
            if rank_i == 0 and not rest_top and not wd_out_best_02:
                r_txt = format_train_subject_markup(
                    item, state, stat_names=snames, style_key="best", include_tag=True
                )
                specs.append({
                    "left": f"★ EV {item['score']:.0f}",
                    "right": r_txt,
                    "rx": right_rx,
                    "ry": b_coord["ry"],
                    "anchor": "right",
                    "style": "best",
                })
            else:
                diff = max(0.0, ref_top_ev - item["score"])
                if rank_i == 0 and (rest_top or wd_out_best_02):
                    if wd_out_best_02:
                        warn_s_02 = "退回野上外出更优"
                    elif pot_rescue_02 is not None:
                        warn_s_02 = "先赌药救训" if pot_rescue_02["is_gamble"] else "先买药救训"
                    elif shield_rescue_02 is not None:
                        warn_s_02 = "先领庇佑救训" if shield_rescue_02["is_free"] else "先买庇佑救训"
                    else:
                        warn_s_02 = "退回休息更赚"
                    left_02 = f"EV {item['score']:.0f}"
                    if shield_rescue_02 is not None and item_idx_02 == zf_target_idx_02:
                        zf_ev_02 = float(item.get("raw_zero_fail_score", item["score"]) or 0.0)
                        left_02 = f"庇佑→EV {zf_ev_02:.0f}"
                        zf_target_rendered_02 = True
                    specs.append({
                        "left": left_02,
                        "right": format_train_subject_markup(
                            item,
                            state,
                            stat_names=snames,
                            style_key="warn",
                            include_tag=False,
                            suffix_warn=warn_s_02,
                        ),
                        "rx": right_rx,
                        "ry": b_coord["ry"],
                        "anchor": "right",
                        "style": "warn",
                    })
                elif zf_target_idx_02 and item_idx_02 == zf_target_idx_02:
                    zf_ev_02 = float(item.get("raw_zero_fail_score", item["score"]) or 0.0)
                    s_act_02 = "先领庇佑" if shield_rescue_02["is_free"] else "先买庇佑"
                    specs.append({
                        "left": f"庇佑→EV {zf_ev_02:.0f}",
                        "right": format_train_subject_markup(
                            item,
                            state,
                            stat_names=snames,
                            style_key="warn",
                            include_tag=False,
                            suffix_warn=s_act_02,
                        ),
                        "rx": right_rx,
                        "ry": b_coord["ry"],
                        "anchor": "right",
                        "style": "warn",
                    })
                    zf_target_rendered_02 = True
                elif show_sec and diff <= 32.0:
                    r_txt = format_train_subject_markup(
                        item, state, stat_names=snames, style_key="second", include_tag=True
                    )
                    specs.append({
                        "left": f"EV {item['score']:.0f}",
                        "right": r_txt,
                        "rx": right_rx,
                        "ry": b_coord["ry"],
                        "anchor": "right",
                        "style": "second",
                    })
        if zf_target_02 is not None and not zf_target_rendered_02:
            zf_coord_02 = btns.get(str(zf_target_idx_02))
            if zf_coord_02:
                zf_ev_02 = float(zf_target_02.get("raw_zero_fail_score", zf_target_02.get("score", 0.0)) or 0.0)
                s_act_02 = "先领庇佑" if shield_rescue_02["is_free"] else "先买庇佑"
                specs.append({
                    "left": f"庇佑→EV {zf_ev_02:.0f}",
                    "right": format_train_subject_markup(
                        zf_target_02,
                        state,
                        stat_names=snames,
                        style_key="warn",
                        include_tag=False,
                        suffix_warn=s_act_02,
                    ),
                    "rx": right_rx,
                    "ry": zf_coord_02["ry"],
                    "anchor": "right",
                    "style": "warn",
                })
    if show_shop:
        specs.extend(shop_specs_02)
    if not show_train:
        if shop_badge:
            trough_line = f"商店｜<span foreground='#E03A12'>{html.escape(strip_markup_to_clean_text(shop_badge))}</span>"
    elif rest_top and scored:
        if pot_rescue_02 is not None:
            p_raw_02 = pot_rescue_02["text"]
            for _pfx in ("低体赌", "低体买", "赌 ", "买药 ", "买药："):
                if p_raw_02.startswith(_pfx):
                    p_raw_02 = p_raw_02[len(_pfx):].strip()
                    break
            p_lbl_02 = html.escape(p_raw_02)
            if pot_rescue_02["is_gamble"]:
                trough_line = (
                    f"{int(state.get('round', 1)):02d}训｜"
                    f"<span foreground='#D97706'>可先赌药救训（{p_lbl_02}），未中再休息 (EV {scored[0]['score']:.0f})</span>"
                )
            else:
                trough_line = (
                    f"{int(state.get('round', 1)):02d}训｜"
                    f"<span foreground='#D97706'>可先买药救训（{p_lbl_02}），不买再休息 (EV {scored[0]['score']:.0f})</span>"
                )
        elif shield_rescue_02 is not None:
            s_lbl_02 = html.escape(shield_rescue_02["label"])
            if shield_rescue_02["is_free"]:
                trough_line = (
                    f"{int(state.get('round', 1)):02d}训｜"
                    f"<span foreground='#D97706'>可先领庇佑救训（{s_lbl_02}），不领再休息 (EV {scored[0]['score']:.0f})</span>"
                )
            else:
                trough_line = (
                    f"{int(state.get('round', 1)):02d}训｜"
                    f"<span foreground='#D97706'>可先买庇佑救训（{s_lbl_02}），不买再休息 (EV {scored[0]['score']:.0f})</span>"
                )
        else:
            has_any_fail = any(int((x.get("cmd") or {}).get("fail_rate", 0) or 0) > 0 for x in train_only)
            has_sat_risk = any("周六加训低体风险" in str(x.get("reasons") or "") for x in train_only)
            if not has_any_fail and has_sat_risk:
                rest_prefix = "保周六加训"
            elif not has_any_fail:
                rest_prefix = "蓄力更赚"
            else:
                rest_prefix = "低体高危"
            trough_line = (
                f"{int(state.get('round', 1)):02d}训｜"
                f"<span foreground='#F03E5A'>{rest_prefix}：建议退回点休息 (EV {scored[0]['score']:.0f})</span>"
            )
    else:
        trough_line = build_weekday_trough_line(
            state,
            scored,
            include_shop=False,
            format_weekday_hud_tips_fn=ctx["format_weekday_hud_tips_fn"],
            get_whistle_step_fn=ctx["get_whistle_step_fn"],
            check_lineup_and_equip_synergy_fn=ctx["check_lineup_and_equip_synergy_fn"],
            strategy=ctx.get("strategy"),
        )
    if show_train and clear_before_train_02:
        ret_prefix = "<span foreground='#F03E5A' weight='bold'>明日刷店 · 退回清仓</span>"
        trough_line = f"{ret_prefix}｜{trough_line}" if trough_line else ret_prefix
    return specs, trough_line


_HORIZONTAL_THREE_OPTION_STORY_IDS = frozenset({"400105", "5200094"})
_VERTICAL_TWO_OPTION_STORY_IDS = frozenset({"15032"})


def resolve_story_option_layout(ev_id: Any, ev_name: str, n_opts: int) -> str:
    """判定剧情选项按钮的屏幕排布方向（竖排长条 vs 底部横排），与实机校准坐标一致。"""
    eid_s = str(ev_id or "").strip()
    eid_num = int(eid_s) if eid_s.isdigit() else 0
    if int(n_opts or 0) >= 3:
        if eid_s in _HORIZONTAL_THREE_OPTION_STORY_IDS:
            return "three_options"
        return "vertical_three_options"
    ename_s = str(ev_name or "").strip()
    if (
        eid_s in _VERTICAL_TWO_OPTION_STORY_IDS
        or ("训练失败" in ename_s)
        or ("训练大失败" in ename_s)
        or (910000 <= eid_num <= 919999)
        or (9100000 <= eid_num <= 9199999)
        or (
            "熟练度" not in ename_s
            and (
                (11000000 <= eid_num <= 39999999)
                or bool(re.search(r"[·・][一二三四五1-5]$", ename_s))
            )
        )
    ):
        return "vertical_two_options"
    return "two_options"


def _format_story_trough_title(ev_name: str) -> str:
    """精简剧情顶栏标题：保留关键熟度数字，避免 '薪火之灯-70熟练度' 被硬切为 '薪火之灯-7'。"""
    clean = strip_markup_to_clean_text(ev_name or "事件")
    clean = re.sub(r"-?(\d+)熟练度", r"\1熟", clean)
    clean = clean.replace("器材加成", "口哨")
    if len(clean) <= 10:
        return clean
    return clean[:10]


def _format_story_badge_effect(raw_effects: str, max_len: int = 22) -> str:
    """
    将剧情选项效果压成完整易读的短标签，彻底杜绝 '[:16]' 硬劈断括号/词组。
    """
    txt = strip_markup_to_clean_text(raw_effects or "")
    for ic in ("🎲", "💪", "📈", "🌟", "⚠️", "⚠", "🏮", "🔥", "✨"):
        txt = txt.replace(ic, "")
    txt = re.sub(r"\s+", " ", txt).strip()
    if not txt:
        return ""

    # 1) 精力回体/耗体精简：避免 '(实回+0,溢出40!)' 被截成无右括号半截串
    txt = re.sub(r"精力\+(\d+)\(实回\+0,溢出\d+!?\)", r"精力+\1(满体溢出)", txt)
    txt = re.sub(r"精力\+(\d+)\(实回\+(\d+),溢出\d+!?\)", r"精力+\1(实回+\2)", txt)
    txt = re.sub(r"精力([+-]\d+)\(➔\d+\)", r"精力\1", txt)

    # 2) 随机属性上限精简
    txt = txt.replace("随机1项上限+", "随机上限+")
    txt = txt.replace("(当前上限均充裕)", "(上限充裕)")
    m_tight = re.search(r"\(缺上限(\d+)/6:([^)]+)\)", txt)
    if m_tight:
        n_tight = int(m_tight.group(1))
        names_s = m_tight.group(2)
        repl = f"(缺{names_s})" if n_tight <= 2 else f"(缺{n_tight}项上限)"
        txt = txt[: m_tight.start()] + repl + txt[m_tight.end() :]

    # 3) 金币底仓与概率失败精简
    txt = txt.replace("(保120金笔记底仓)", "(保底仓)").replace("(补120金笔记底仓)", "(补底仓)")
    txt = re.sub(r"，(\d+%)失败精力(-\d+)", r" / \1\2体", txt)
    txt = re.sub(r"，失败(?:精力)?(-\d+)(?:\(➔\d+\))?", r" / 失败\1体", txt)
    txt = txt.replace("，", " ")

    if len(txt) <= max_len:
        return txt

    # 超长时优先剥离末尾括号补充说明，绝不留半个 '('
    stripped_paren = re.sub(r"\([^)]*\)$", "", txt).strip()
    if stripped_paren and len(stripped_paren) <= max_len:
        return stripped_paren
    cut = stripped_paren or txt
    if len(cut) > max_len:
        cut = cut[:max_len].rstrip(" (/，·")
        if cut.count("(") > cut.count(")"):
            cut = cut.rsplit("(", 1)[0].rstrip(" /，·")
    return cut


def _build_badges_story_choice(ctx: dict) -> tuple[list[dict], str]:
    if not ctx["show_story"]:
        return [], ""
    adv = ctx["last_story_adv"]
    if not adv:
        return [], ""
    anc = ctx["anc"]
    show_sec = ctx["show_sec"]
    specs: list[dict] = []
    s_opts = adv.get("scored_options") or []
    st_a = anc.get("story_screen", {})
    max_b_idx = max(
        (int(o.get("b_idx")) for o in s_opts if str(o.get("b_idx", "")).isdigit()),
        default=0,
    )
    n_opts = max(len(s_opts), len(adv.get("opt_lines") or []), max_b_idx)
    ocr_layout = str(adv.get("layout_key") or "").strip()
    layout_key = (
        ocr_layout
        if ocr_layout in st_a
        else resolve_story_option_layout(adv.get("ev_id"), adv.get("ev_name", ""), n_opts)
    )
    is_vertical = layout_key.startswith("vertical_")
    opt_map = (
        st_a.get(layout_key)
        or (st_a.get("three_options", {}) if n_opts >= 3 else st_a.get("two_options", {}))
    )
    if s_opts:
        top_ev = s_opts[0]["ev"]
        top_must_skill = bool(s_opts[0].get("must_pick_skill"))
        for rank_i, item in enumerate(s_opts[:3]):
            b_key = str(item.get("b_idx", rank_i + 1))
            oc = opt_map.get(b_key) or opt_map.get(str(rank_i + 1))
            if not oc:
                continue
            eff_short = _format_story_badge_effect(item.get("effects") or "")
            if is_vertical:
                top_edge = float(oc.get("top_edge_ry", float(oc["ry"]) - 0.034))
                badge_ry = top_edge - 0.004
            else:
                badge_ry = float(oc["ry"]) - 0.045
            if rank_i == 0:
                left_txt = "★ 必选技能" if item.get("must_pick_skill") else f"★ EV {item['ev']:.0f}"
                specs.append({
                    "left": left_txt,
                    "right": eff_short or "推荐选项",
                    "rx": oc["rx"],
                    "ry": badge_ry,
                    "anchor": "bottom_center",
                    "style": "best",
                    "tail": True,
                })
            elif show_sec:
                diff = max(0.0, top_ev - item["ev"])
                specs.append({
                    "left": f"EV {item['ev']:.0f}",
                    "right": eff_short or "备选选项",
                    "rx": oc["rx"],
                    "ry": badge_ry,
                    "anchor": "bottom_center",
                    "style": "muted" if top_must_skill else ("second" if diff < 35.0 else "muted"),
                    "tail": True,
                    "font_scale": 0.92,
                })
    # 剧情选项页已由按钮正上方贴纸直接给出各选项 EV/收益，不再在顶栏重复挂老旧横幅；
    # 对未收录的 910xxxx/91xxxx 心愿剧情分支仅通过顶栏单条给出客观冷静的优雅降级提示
    # （不再同时叠一张同文案居中浮动贴纸导致双泡泡重影；不编造假 EV，若有 wish_guides 则顺手附短口诀）。
    if not specs:
        ev_id_s = adv.get("ev_id")
        is_unk_wish = bool(adv.get("is_unknown_char_wish")) or _is_char_wish_event_id_hud(ev_id_s)
        if is_unk_wish:
            wg = adv.get("wish_guide")
            if not isinstance(wg, dict):
                wg = _lookup_wish_guide_hud((ctx.get("state") or {}).get("main_char_id"))
            wg_short = str((wg or {}).get("short") or (wg or {}).get("headline") or "").strip()[:36]
            right_txt = f"选后自动记住 · {wg_short}" if wg_short else "选后自动记住"
            trough_txt = f"未收录心愿分支｜{html.escape(right_txt)}"
            return [], trough_txt
    return specs, ""


def _prepare_weekend_context(ctx: dict, mode: str) -> tuple[Optional[dict], list[dict], Optional[tuple[list[dict], str]]]:
    wk = ctx["last_wk_adv"]
    note_egg_alert = wk.get("note_egg_alert") if wk else None
    show_weekend = ctx["show_weekend"]
    show_shop = ctx["show_shop"]
    anc = ctx["anc"]

    if mode not in ("weekend_main", "weekend_map", "weekend_park", "weekend_restaurant") and not show_weekend and not note_egg_alert:
        return None, [], ([], "")
    if not wk:
        return None, [], ([], "")

    specs: list[dict] = []
    sh_btn = anc.get("main_screen", {}).get(
        "shop_entry", {"rx": 0.920, "ry": 0.165, "badge_rx": 0.862, "badge_ry": 0.215}
    )
    if (show_shop or (mode == "weekend_main" and note_egg_alert)) and mode in (
        "weekend_main",
        "weekend_map",
        "weekend_park",
        "weekend_restaurant",
    ):
        specs.extend(
            _build_weekend_stacked_side_specs(
                wk,
                rx=float(sh_btn.get("badge_rx", 0.862)),
                ry=float(sh_btn.get("badge_ry", 0.215)),
                show_shop=show_shop,
                include_note_egg=(mode == "weekend_main"),
                font_scale_active=1.0,
                font_scale_muted=0.90,
                step_ry=0.044,
                catalog=ctx["catalog"],
                state=ctx["state"],
            )
        )

    if mode in ("weekend_main", "weekend_map", "weekend_park", "weekend_restaurant") and not show_weekend and not note_egg_alert:
        if specs:
            shop_msg = wk.get("hud_free_tip") or wk.get("hud_shop_tip") or "右上角商店有可买好货"
            return None, specs, (
                specs,
                f"商店｜<span foreground='#E03A12'>{html.escape(strip_markup_to_clean_text(shop_msg))}</span>",
            )
        return None, [], ([], "")

    return wk, specs, None


def _extract_weekend_single_action_tail(raw_bc: str) -> tuple[str, str]:
    """
    拆分周末单步路线 `raw_bc` 中的前置商店段与核心行动段（兼容多段 ` + ` 商店组合与尾置 ` + 下周一...` / ` + 决赛前...`）。
    返回 `(shop_head, action_tail)`；若不具备前置商店段则返回 `("", raw_bc)`。
    """
    if not raw_bc or "➔" in raw_bc or " + " not in raw_bc:
        return "", raw_bc
    segs = [s.strip() for s in raw_bc.split(" + ") if s.strip()]
    if len(segs) < 2:
        return "", raw_bc
    act_markers = (
        "抽扭蛋", "扭蛋", "街机", "打工", "散心", "划船", "野餐", "休息", "加训", "盲盒", "看池",
        "小屋", "鹿道", "大休", "食堂", "商业街", "步道", "温泉", "外出", "公园",
    )
    deferred_prefixes = ("下周一", "决赛前")
    shop_head_markers = ("🛒", "🛍️", "🎁", "⚡", "先买", "先领", "先探", "先赌")

    def _seg_has_act_marker(seg: str) -> bool:
        # 剔除「盲盒三明治」等商品名词根，避免把延后购物段误判为核心行动段
        cleaned = seg.replace("盲盒三明治", "")
        return any(m in cleaned for m in act_markers)

    # 若首段本身已是核心行动（不含前置商店前缀且命中行动词），则整条路线为「行动 + 延后购物尾」，无前置商店段
    if not any(segs[0].startswith(p) or (p in ("🛒", "🛍️", "🎁") and p in segs[0]) for p in shop_head_markers):
        if _seg_has_act_marker(segs[0]):
            return "", raw_bc

    act_idx = -1
    for i in range(1, len(segs)):
        if _seg_has_act_marker(segs[i]) and not segs[i].startswith(deferred_prefixes):
            act_idx = i
            break
    if act_idx < 1:
        if any(
            k in segs[0]
            for k in ("🛒", "买", "领", "先赌", "先探", "秘籍", "饮料", "饮", "手册", "设施", "酸奶", "庇佑", "护符", "牛奶", "补给", "三明治", "教科书")
        ):
            act_idx = len(segs) - 1
            while act_idx >= 1 and segs[act_idx].startswith(deferred_prefixes):
                act_idx -= 1
    if act_idx < 1:
        return "", raw_bc
    return " + ".join(segs[:act_idx]).strip(), " + ".join(segs[act_idx:]).strip()


def _infer_weekend_week_no(state: Optional[dict] = None, wk: Optional[dict] = None) -> Optional[int]:
    """推断当前周末所属周次（1~7），优先读 state.exp_round，缺省回退 wk.day_tag。"""
    if isinstance(state, dict):
        exp_r = int(state.get("exp_round", 0) or 0)
        if exp_r > 0:
            return min(7, (exp_r - 1) // 7 + 1)
    if isinstance(wk, dict):
        day_tag = str(wk.get("day_tag") or "")
        m_wk = re.search(r"第(\d+)周", day_tag)
        if m_wk:
            return int(m_wk.group(1))
    return None


def _is_shop_before_action_weekend(state: Optional[dict] = None, wk: Optional[dict] = None) -> bool:
    """
    判定当前周末单步行动执行后商店是否会立即刷新/关闭（导致无法再买）：
    - 第 2~6 周周日（执行完周日建筑行动即切下周一刷新商店）：True（购买建议必须排在建筑行为前）；
    - 第 7 周末周 R48 单动（无周日，执行完即进 R49 毕业）：True；
    - 第 1 周周日（store_id=8 跨周日保留至下周二 R09 不刷新）：False（明确例外）；
    - 常规周六 / 野上平日额外出行 / 经理特惠扭蛋：False。
    """
    if isinstance(wk, dict) and (wk.get("is_weekday_outing") or wk.get("is_special_event_gasha")):
        return False
    if isinstance(state, dict):
        r_type = int(state.get("round_type", 0) or 0)
        wk_d_st = int(state.get("weekend_day", 0) or 0)
        if r_type == 1 and wk_d_st == 0:
            return False

    week_no = _infer_weekend_week_no(state=state, wk=wk)
    day_tag = str(wk.get("day_tag") or "") if isinstance(wk, dict) else ""
    exp_r = int(state.get("exp_round", 0) or 0) if isinstance(state, dict) else 0

    # 第 7 周末周单动 (R48 无周日)：执行完直接结算毕业，同样必须先买后做建筑行动
    if exp_r == 48 or ("末周" in day_tag) or ("无周日" in day_tag):
        return True

    is_sunday = False
    if "周日" in day_tag:
        is_sunday = True
    elif "周六" in day_tag:
        is_sunday = False
    elif isinstance(state, dict) and int(state.get("weekend_day", 0) or 0) in (1, 2):
        is_sunday = int(state.get("weekend_day", 0) or 0) == 2
    elif isinstance(wk, dict) and int(wk.get("wk_day", 0) or 0) in (1, 2):
        is_sunday = int(wk.get("wk_day", 0) or 0) == 2
    elif exp_r > 0 and exp_r % 7 == 0:
        is_sunday = True

    if not is_sunday:
        return False
    # 第 1 周商店跨周日保留至下周二，周日执行完建筑行动后下周一仍可购买
    if week_no == 1:
        return False
    return True


def simplify_weekend_route_for_display(
    raw_bc: str,
    rec_buys: Optional[list] = None,
    *,
    catalog: Optional[dict] = None,
    state: Optional[dict] = None,
    wk: Optional[dict] = None,
    strip_emoji: bool = False,
) -> str:
    """
    将周末行动路线与冗长购物明细解耦：
    - 第 2~6 周周日与 R48 末周单动：执行完建筑行动即刷店/毕业，购物建议永远置顶于建筑行动前（`先买xxx → 行动` / `先逛店(N件) → 行动`）；
    - 第 1 周周日（跨周日不刷店）与常规周六：核心行动置顶，前置商店长串收束为 `逛店(N件)` 或单件干净原名；
    - 严禁把多件商品 + 价格 + 实得公式塞进路线展示文本，明细统一由右上角胶囊与店内底部贴纸承接。
    """
    if not raw_bc:
        return ""
    bc = strip_markup_to_clean_text(raw_bc) if strip_emoji else re.sub(r"<[^>]+>", "", str(raw_bc)).strip()
    if not bc:
        return ""

    cat_map = catalog if catalog is not None else (get_registered_hud_callback("store_item_catalog") or {})
    eff_cat = _get_effective_store_catalog(cat_map, state)
    avail_buys = _filter_available_rec_buys(rec_buys or [], state)
    total_cnt = sum(max(1, int(b.get("count", 1) or 1)) for b in avail_buys)
    shop_first = _is_shop_before_action_weekend(state=state, wk=wk)
    is_week1 = _infer_weekend_week_no(state=state, wk=wk) == 1

    def _single_clean_name() -> str:
        if len(avail_buys) != 1 or total_cnt != 1:
            return ""
        b0 = avail_buys[0]
        iid = int(b0.get("id", 0) or 0)
        price_map_s = {
            int(it.get("id", 0) or 0): int(it.get("price", 0) or 0)
            for it in ((state or {}).get("store_items") or [])
            if int(it.get("num", 0) or 0) > 0
        }
        unit_p0 = price_map_s.get(iid)
        if unit_p0 is None and b0.get("price") is not None:
            unit_p0 = int(b0.get("price") or 0)
        meta = eff_cat.get(iid, {})
        nm = clean_store_item_display_name(str(meta.get("name") or "").strip())
        if not nm and _is_legacy_shira_item_id(iid, state):
            nm = _resolve_shirakami_item_name(iid, _is_shirakami_free_rec_buy(b0, iid, price_map_s))
        elif not nm and is_blizzard_chapter(state) and 30000 <= iid <= 31999:
            eff_p0 = int(unit_p0) if unit_p0 is not None else (0 if str(b0.get("cat") or "") == "free" else 1)
            nm = _resolve_store_item_label(iid, eff_p0, eff_cat, state)
        if not nm:
            nm = clean_store_item_display_name(
                _extract_reason_paren_label(strip_markup_to_clean_text(str(b0.get("reason") or "")), "")
            )
        return nm

    if "➔" not in bc:
        shop_head, act_tail = _extract_weekend_single_action_tail(bc)
        if shop_head and act_tail:
            # 若上游传了结构化 rec_buys 但玩家已全买完（avail_buys 为空），直接吐出干净行动尾，避免顶栏残留陈旧「先买…」
            if rec_buys and total_cnt == 0:
                return act_tail
            if total_cnt >= 2 or len(avail_buys) >= 2:
                return f"先逛店({total_cnt}件) → {act_tail}" if shop_first else f"{act_tail} · 逛店({total_cnt}件)"
            if total_cnt == 1:
                sn = _single_clean_name()
                if shop_first:
                    verb = "领" if str(avail_buys[0].get("cat") or "") == "free" else "买"
                    cand = f"先{verb}{sn} → {act_tail}"
                    if sn and len(sn) <= 10 and len(cand) <= 44:
                        return cand
                    return f"先逛店(1件) → {act_tail}"
                if sn and len(sn) <= 10 and len(f"{act_tail} · 买{sn}") <= 44:
                    return f"{act_tail} · 买{sn}"
                return f"{act_tail} · 逛店(1件)"
            # rec_buys 未透传时按前置商店段收束
            clean_head = re.sub(r"[🛒🛍️🎁⚡]+", "", shop_head).strip()
            head_parts = [p.strip() for p in re.split(r"\s+\+\s+|\s*/\s*", clean_head) if p.strip()]
            if len(head_parts) >= 2:
                return f"先逛店({len(head_parts)}件) → {act_tail}" if shop_first else f"{act_tail} · 逛店({len(head_parts)}件)"
            short_h = re.sub(r"\([^)]*\)", "", head_parts[0]).strip() if head_parts else ""
            short_h = re.sub(r"^(?:先买|买|领)\s*", "", short_h).strip()
            if shop_first:
                cand_h = f"先买{short_h} → {act_tail}"
                if short_h and len(short_h) <= 10 and len(cand_h) <= 44:
                    return cand_h
                return f"先逛店 → {act_tail}"
            if short_h and len(short_h) <= 10 and len(f"{act_tail} · 买{short_h}") <= 44:
                return f"{act_tail} · 买{short_h}"
            return f"{act_tail} · 先逛店"
        return bc

    # 两天连招：逐段解耦周六/周日前置商店长串（除第 1 周外，②周日段购物永远排在建筑行为前）
    legs = [p.strip() for p in bc.split("➔") if p.strip()]
    new_legs: list[str] = []
    for idx_l, leg in enumerate(legs):
        if " + " in leg:
            m_pfx = re.match(r"^(①周六|②周日)\s+", leg)
            pfx = m_pfx.group(0) if m_pfx else ""
            body_leg = leg[len(pfx):].strip() if pfx else leg
            s_h, a_t = _extract_weekend_single_action_tail(body_leg)
            if s_h and a_t:
                if pfx.startswith("②周日") and not is_week1:
                    new_legs.append(f"{pfx}先逛店 → {a_t}")
                elif idx_l == 0 and total_cnt > 0:
                    new_legs.append(f"{pfx}{a_t}(逛店{total_cnt}件)")
                else:
                    new_legs.append(f"{pfx}{a_t}(先逛店)")
                continue
        new_legs.append(leg)
    return " ➔ ".join(new_legs)


def _format_weekend_trough(
    wk: dict,
    catalog: Optional[dict] = None,
    state: Optional[dict] = None,
) -> str:
    note_egg_alert = wk.get("note_egg_alert")
    day_s = strip_markup_to_clean_text(wk.get("day_tag", "周末")).split("(")[0][:6]
    rec_buys = wk.get("recommended_shop_buys") or []
    simplified = simplify_weekend_route_for_display(
        wk.get("best_compact") or "",
        rec_buys,
        catalog=catalog,
        state=state,
        wk=wk,
        strip_emoji=True,
    )
    best_c = _truncate_badge_label(simplified, 56)
    if note_egg_alert:
        ne_short = note_egg_alert.get("short_text") or "🌈扭蛋出笔记继承"
        ne_color = "#C026D3" if note_egg_alert.get("can_buy") else "#D97706"
        return f"<span foreground='{ne_color}'>{html.escape(ne_short)}</span>｜{day_s}｜{best_c}"
    return f"{day_s}｜{best_c}"


def _build_badges_weekend_main(ctx: dict) -> tuple[list[dict], str]:
    wk, specs, early = _prepare_weekend_context(ctx, "weekend_main")
    if early is not None:
        return early
    assert wk is not None
    state = ctx["state"]
    anc = ctx["anc"]
    snames = ctx["snames"]
    best_ev = _wk_display_ev(wk, float(wk.get("best_ev", 0.0)), wk.get("net_best_ev"))
    best_act = wk.get("best_act") or (8, 19)
    is_two_day = bool(wk.get("is_two_day_plan"))
    act_ev_map_m = wk.get("act_ev_map") or {}
    sat_cur_ev = (act_ev_map_m.get(best_act) or {}).get("sat_ev")
    sat_cur_sfx = f"(今{sat_cur_ev:+.0f})" if (is_two_day and sat_cur_ev is not None) else ""
    left_main_ev = f"★ 两天{best_ev:.0f}" if is_two_day else f"★ EV {best_ev:.0f}"
    wm_a = anc.get("weekend_map", {})
    entry_btn = wm_a.get("entry_btn", {"rx": 0.837, "ry": 0.856, "top_edge_ry": 0.790})
    sat_btn = wm_a.get("sat_train_btn") or {"rx": 0.860, "ry": 0.665, "top_edge_ry": 0.614}
    sat_rx = float(sat_btn.get("rx", 0.860))
    sat_top_ry = float(sat_btn.get("top_edge_ry", float(sat_btn.get("ry", 0.665)) - 0.051))
    has_wt = bool(wk.get("has_weekend_train") and wk.get("best_train_opt"))
    gate_by_shop = bool(
        ctx["show_shop"]
        and _is_shop_before_action_weekend(state=state, wk=wk)
        and _has_actionable_shop_spec(specs)
    )
    if not gate_by_shop:
        if has_wt and best_act[0] == 0:
            top_t = wk["best_train_opt"]["train_item"]
            specs.append({
                "left": left_main_ev,
                "right": format_train_subject_markup(
                    top_t, state, stat_names=snames, style_key="best", include_tag=False, prefix="加训·"
                ) + sat_cur_sfx,
                "rx": sat_rx,
                "ry": sat_top_ry,
                "anchor": "bottom_center",
                "style": "best",
                "tail": True,
            })
        else:
            gwo_main = wk.get("gamble_work_option")
            if gwo_main and best_act in ((8, 20), (10, 105)):
                act_lbl = "先清槽赌·打工" if gwo_main.get("clear_arashi_slots_first") else "先赌饮料·打工"
            else:
                act_lbl = _WEEKEND_ACT_MAIN_LABELS.get(best_act[0], "周末外出")
            specs.append({
                "left": left_main_ev,
                "right": f"外出·{act_lbl}{sat_cur_sfx}",
                "rx": entry_btn["rx"],
                "ry": float(entry_btn.get("top_edge_ry", 0.790)),
                "anchor": "bottom_center",
                "style": "best",
                "tail": True,
            })
    wish_specs_wk = _build_wish_status_specs(state)
    if wish_specs_wk:
        specs.extend(wish_specs_wk)
    return specs, _format_weekend_trough(wk, catalog=ctx["catalog"], state=ctx["state"])


def _build_badges_weekend_map(ctx: dict) -> tuple[list[dict], str]:
    wk, specs, early = _prepare_weekend_context(ctx, "weekend_map")
    if early is not None:
        return early
    assert wk is not None
    anc = ctx["anc"]
    show_weekend = ctx["show_weekend"]
    show_sec = ctx["show_sec"]
    act_ev_map = wk.get("act_ev_map") or {}
    note_egg_alert = wk.get("note_egg_alert")
    is_two_day_map = bool(wk.get("is_two_day_plan"))
    best_act_map = wk.get("best_act") or (8, 19)
    best_ev_map = _wk_display_ev(wk, float(wk.get("best_ev", 0.0)), wk.get("net_best_ev"))
    train_is_best = bool(best_act_map and int(best_act_map[0]) == 0)
    wm_a = anc.get("weekend_map", {})

    bldg_cands = []
    is_blz_map = is_blizzard_chapter(ctx.get("state"))
    w_keys = ((10, 104), (10, 105), (8, 19), (8, 20)) if is_blz_map else ((8, 19), (8, 20), (10, 104), (10, 105))
    w_opts = [(k, act_ev_map[k]) for k in w_keys if k in act_ev_map]
    if w_opts:
        best_act_wm = tuple(wk.get("best_act") or ())
        best_is_heavy_wm = bool(len(best_act_wm) >= 2 and int(best_act_wm[0]) in (8, 10) and int(best_act_wm[1]) in (20, 105))
        bk, bv = max(
            w_opts,
            key=lambda x: (
                round(float(x[1]["total_ev"]), 1),
                1 if (tuple(x[0]) == best_act_wm or (best_is_heavy_wm and x[0][1] in (20, 105))) else 0,
            ),
        )
        gwo_map = bv.get("gamble_work_option")
        if gwo_map and bk[1] in (20, 105):
            w_map_lbl = "先清槽赌·中重/未中轻" if gwo_map.get("clear_arashi_slots_first") else "先赌饮料·中重/未中轻"
        else:
            w_map_lbl = "重度打工" if bk[1] in (20, 105) else "轻度打工"
        bldg_cands.append(("restaurant_work", w_map_lbl, _wk_display_ev(wk, bv["total_ev"], bv.get("net_total_ev")), bv.get("sat_ev")))
    m_order = (((11, 106), "林中小屋"), ((3, 6), "街机小游戏")) if is_blz_map else (((3, 6), "街机小游戏"), ((11, 106), "林中小屋"))
    for m_key, m_lbl in m_order:
        if m_key in act_ev_map:
            mv = act_ev_map[m_key]
            bldg_cands.append(("arcade_game", m_lbl, _wk_display_ev(wk, mv["total_ev"], mv.get("net_total_ev")), mv.get("sat_ev")))
            break
    g_order = ((12, 17), (6, 17)) if is_blz_map else ((6, 17), (12, 17))
    for g_key in g_order:
        if g_key in act_ev_map:
            gv = act_ev_map[g_key]
            bldg_cands.append(("street_gashapon", "商业街扭蛋" if is_blz_map else "扭蛋机", _wk_display_ev(wk, gv["total_ev"], gv.get("net_total_ev")), gv.get("sat_ev")))
            break
    p_keys = ((9, 102), (9, 103), (1, 14), (1, 13)) if is_blz_map else ((1, 14), (1, 13), (9, 102), (9, 103))
    p_opts = [(k, act_ev_map[k]) for k in p_keys if k in act_ev_map]
    if p_opts:
        pk, pv = max(p_opts, key=lambda x: x[1]["total_ev"])
        p_lbl = {14: "野餐回体", 13: "划船散心", 102: "后山鹿道", 103: "湖边大休"}.get(pk[1], "休养回体")
        bldg_cands.append(("park_outing", p_lbl, _wk_display_ev(wk, pv["total_ev"], pv.get("net_total_ev")), pv.get("sat_ev")))

    bldg_cands.sort(key=lambda x: x[2], reverse=True)
    gasha_badged = False
    if bldg_cands and show_weekend:
        top_b_ev = bldg_cands[0][2]
        for r_i, (b_key, b_lbl, b_ev, b_sat_ev) in enumerate(bldg_cands[:2]):
            bc = wm_a.get(b_key)
            if not bc:
                continue
            if b_key == "street_gashapon":
                gasha_badged = True
                if note_egg_alert:
                    b_lbl = (
                        "笔记继承彩蛋"
                        if note_egg_alert.get("can_buy")
                        else f"笔记继承·差{note_egg_alert.get('short_gold', 0)}金"
                    )
            sat_b_sfx = f"(今{b_sat_ev:+.0f})" if (is_two_day_map and b_sat_ev is not None) else ""
            if r_i == 0 and not train_is_best:
                specs.append({
                    "left": f"★ 两天{b_ev:.0f}" if is_two_day_map else f"★ EV {b_ev:.0f}",
                    "right": f"{b_lbl}{sat_b_sfx}",
                    "rx": bc["rx"],
                    "ry": bc["ry"] - 0.068,
                    "anchor": "bottom_center",
                    "style": "best",
                    "tail": True,
                })
            elif r_i == 0 and train_is_best:
                back_lbl = "训练" if wk.get("is_weekday_outing") else "加训"
                back_sfx = (
                    f"退回{back_lbl}({best_ev_map:.0f})"
                    if (not is_two_day_map and best_ev_map > b_ev + 0.5)
                    else f"退回{back_lbl}更优"
                )
                specs.append({
                    "left": f"两天{b_ev:.0f}" if is_two_day_map else f"EV {b_ev:.0f}",
                    "right": f"{b_lbl}{sat_b_sfx}·{back_sfx}",
                    "rx": bc["rx"],
                    "ry": bc["ry"] - 0.068,
                    "anchor": "bottom_center",
                    "style": "warn",
                    "tail": True,
                })
            elif show_sec:
                diff_b = max(0.0, top_b_ev - b_ev)
                if diff_b < 45.0 or (b_key == "street_gashapon" and note_egg_alert):
                    specs.append({
                        "left": f"两天{b_ev:.0f}" if is_two_day_map else f"EV {b_ev:.0f}",
                        "right": f"{b_lbl}{sat_b_sfx}",
                        "rx": bc["rx"],
                        "ry": bc["ry"] - 0.068,
                        "anchor": "bottom_center",
                        "style": "second",
                        "tail": True,
                    })
    if note_egg_alert and not gasha_badged:
        gc_map = wm_a.get("street_gashapon")
        if gc_map:
            can_b = bool(note_egg_alert.get("can_buy"))
            specs.append({
                "left": "彩蛋必看" if can_b else f"需{note_egg_alert.get('price', 120)}金",
                "right": "笔记继承" if can_b else f"笔记继承·差{note_egg_alert.get('short_gold', 0)}金",
                "rx": gc_map["rx"],
                "ry": gc_map["ry"] - 0.068,
                "anchor": "bottom_center",
                "style": "best" if can_b else "warn",
                "tail": True,
            })
    return specs, _format_weekend_trough(wk, catalog=ctx["catalog"], state=ctx["state"])


def _build_badges_weekend_gashapon(ctx: dict) -> tuple[list[dict], str]:
    wk, specs, early = _prepare_weekend_context(ctx, "weekend_gashapon")
    if early is not None:
        return early
    assert wk is not None
    state = ctx["state"]
    anc = ctx["anc"]
    show_weekend = ctx["show_weekend"]
    show_sec = ctx["show_sec"]
    note_egg_alert = wk.get("note_egg_alert")

    g_opts = anc.get("gashapon_screen", {}).get("options", {})
    g_list = wk.get("scored_gashapon") or []
    gold_now = int(state.get("gold", 0))
    is_cont = bool(wk.get("is_gasha_continue"))
    is_stale_pool = bool(wk.get("gasha_pool_stale"))
    cont_step = int(wk.get("gasha_continue_step", 1) or 1)
    cont_stop = is_cont and str(wk.get("gasha_continue_action", "")) == "stop"
    waka_adv = wk.get("waka_refresh_advice") if isinstance(wk.get("waka_refresh_advice"), dict) else None
    if is_cont and is_stale_pool:
        # 连抽新池因游戏 LockData 折叠暂未打印明牌（且按需 OCR 尚未回填或降级）时，
        # 严禁把上一轮旧 3 颗蛋的角标贴在新卡面上！
        # 顶部栏瘦身控制在 ~32 字内，彻底消除右侧被位置标挤掉截断。
        tier_guides = wk.get("continue_tier_guides") or []
        short_tiers: list[str] = []
        for tg in tier_guides:
            if tg.get("can_buy") and tg.get("buy_ok"):
                lbl_s = str(tg.get("label") or "").replace("蛋", "")
                short_tiers.append(f"{lbl_s}{float(tg.get('net_ev', 0.0)):+.0f}")
        has_waka_short = bool(waka_adv and waka_adv.get("short_text"))
        if cont_stop or not short_tiers:
            trough_stale = f"🎰连抽第{cont_step}颗·余{gold_now}金｜🛑留金停手"
        else:
            tier_cap = 2 if has_waka_short else 3
            trough_stale = f"🎰连抽第{cont_step}颗·余{gold_now}金｜{'/'.join(short_tiers[:tier_cap])}"
        if has_waka_short:
            trough_stale = (
                f"{trough_stale}｜<span foreground='#9333EA'>{html.escape(str(waka_adv['short_text']))}</span>"
            )
        return [], trough_stale

    # 已知可买卡严格优先于未收录未知卡，绝不让未知卡抢走 ★ 头标或拉高 top_gev 挤飞已知 #2/#3 卡
    afford_known = [x for x in g_list if gold_now >= x["price"] and not x.get("is_unknown_cfg")]
    afford_unknown = [x for x in g_list if gold_now >= x["price"] and x.get("is_unknown_cfg")]
    unafford_known = [x for x in g_list if gold_now < x["price"] and not x.get("is_unknown_cfg")]
    unafford_unknown = [x for x in g_list if gold_now < x["price"] and x.get("is_unknown_cfg")]
    if is_cont:
        afford_known.sort(key=lambda x: (float(x.get("continue_net_ev", x.get("net_ev", 0.0))), float(x.get("ev", 0.0))), reverse=True)
        afford_unknown.sort(key=lambda x: (float(x.get("continue_net_ev", x.get("net_ev", 0.0))), float(x.get("ev", 0.0))), reverse=True)
    else:
        afford_known.sort(key=lambda x: (float(x.get("net_ev", 0.0)), float(x.get("ev", 0.0))), reverse=True)
        afford_unknown.sort(key=lambda x: (float(x.get("net_ev", 0.0)), float(x.get("ev", 0.0))), reverse=True)
    afford = afford_known + afford_unknown
    ranked_g = afford_known + unafford_known + afford_unknown + unafford_unknown
    ocr_pending_blz = bool(state.get("_blizzard_gasha_ocr_pending"))
    shown_g_idxs = set()
    if ranked_g:
        top_gev = (
            float(afford_known[0]["ev"])
            if afford_known
            else (float(unafford_known[0]["ev"]) if unafford_known else float(ranked_g[0]["ev"]))
        )
        known_display_limit = 3 if (show_sec or is_cont) else 1
        known_rank = 0
        for g_it in ranked_g:
            gc = g_opts.get(str(g_it["idx"]))
            if not gc:
                continue
            is_unk_g = bool(g_it.get("is_unknown_cfg"))
            g_top_ry = float(gc.get("top_edge_ry", gc["ry"] - 0.230))
            if is_unk_g:
                if not show_weekend:
                    continue
                shown_g_idxs.add(int(g_it["idx"]))
                tier_ico_u = _resolve_gasha_tier_ico_for_hud(g_it, state)
                cid_u = int(g_it.get("cfg_id", 0) or 0)
                specs.append({
                    "left": "识卡中" if ocr_pending_blz else "未收录",
                    "right": f"{tier_ico_u}#{cid_u}",
                    "rx": gc["rx"],
                    "ry": g_top_ry,
                    "anchor": "bottom_center",
                    "style": "muted",
                    "tail": True,
                    "font_scale": 0.90,
                })
                continue

            is_note_egg = _is_note_egg_for_hud(g_it.get("cfg_id", 0), state) or (
                int(g_it.get("base_cfg_id", 0) or 0) == 82
            )
            if not show_weekend and not is_note_egg:
                continue
            r_i = known_rank
            known_rank += 1
            if r_i >= known_display_limit and not is_note_egg:
                continue
            can_buy = gold_now >= g_it["price"]
            net_disp = float(g_it.get("continue_net_ev", g_it.get("net_ev", g_it["ev"]))) if is_cont else float(g_it.get("net_ev", g_it["ev"]))
            stag = (
                "笔记继承彩蛋"
                if is_note_egg
                else _truncate_badge_label(strip_markup_to_clean_text(g_it.get("short_tag", "")), 20)
            )
            if r_i == 0 and can_buy and not cont_stop:
                shown_g_idxs.add(int(g_it["idx"]))
                left_lbl = (
                    f"★ 连抽#{cont_step}·净{net_disp:+.0f}"
                    if is_cont
                    else f"★ EV {g_it['ev']:.0f}·净{net_disp:.0f}"
                )
                specs.append({
                    "left": left_lbl,
                    "right": stag or "首选扭蛋",
                    "rx": gc["rx"],
                    "ry": g_top_ry,
                    "anchor": "bottom_center",
                    "style": "best",
                    "tail": True,
                })
            elif can_buy and cont_stop:
                shown_g_idxs.add(int(g_it["idx"]))
                specs.append({
                    "left": f"净{net_disp:+.0f}·可停",
                    "right": stag or "留金更优",
                    "rx": gc["rx"],
                    "ry": g_top_ry,
                    "anchor": "bottom_center",
                    "style": "warn" if r_i == 0 else "muted",
                    "tail": True,
                    "font_scale": 0.92,
                })
            elif not can_buy and (r_i == 0 or show_sec or is_note_egg or is_cont):
                shown_g_idxs.add(int(g_it["idx"]))
                specs.append({
                    "left": f"需{g_it['price']}金",
                    "right": stag or "金币不足",
                    "rx": gc["rx"],
                    "ry": g_top_ry,
                    "anchor": "bottom_center",
                    "style": "warn",
                    "tail": True,
                    "font_scale": 0.90,
                })
            elif can_buy and (show_sec or is_note_egg or is_cont):
                diff_g = max(0.0, top_gev - g_it["ev"])
                if r_i == 1 or diff_g <= 25.0 or is_note_egg or is_cont:
                    shown_g_idxs.add(int(g_it["idx"]))
                    specs.append({
                        "left": f"EV {g_it['ev']:.0f}·净{net_disp:+.0f}" if is_cont else f"EV {g_it['ev']:.0f}·净{net_disp:.0f}",
                        "right": stag or "备选扭蛋",
                        "rx": gc["rx"],
                        "ry": g_top_ry,
                        "anchor": "bottom_center",
                        "style": "best" if is_note_egg else ("second" if net_disp > 0 else "muted"),
                        "tail": True,
                    })
    if note_egg_alert:
        ne_idx = int(note_egg_alert.get("idx", 0))
        if ne_idx and ne_idx not in shown_g_idxs:
            gc = g_opts.get(str(ne_idx))
            if gc:
                g_top_ry = float(gc.get("top_edge_ry", gc["ry"] - 0.230))
                can_b = bool(note_egg_alert.get("can_buy"))
                specs.append({
                    "left": f"★ EV {note_egg_alert['ev']:.0f}" if can_b else f"需{note_egg_alert['price']}金",
                    "right": "笔记继承彩蛋" if can_b else f"笔记继承·差{note_egg_alert['short_gold']}金",
                    "rx": gc["rx"],
                    "ry": g_top_ry,
                    "anchor": "bottom_center",
                    "style": "best" if can_b else "warn",
                    "tail": True,
                })
    if is_cont:
        # 连抽明牌顶栏瘦身防截断：优先保留核心动作与净收益（约 <=32 字）
        if cont_stop or not afford:
            trough_g = f"🎰连抽第{cont_step}颗｜🛑放弃停手(留{gold_now}金)"
        elif not afford_known:
            trough_g = f"🎰连抽#{cont_step}·余{gold_now}金｜未收录卡面待识别"
        else:
            best_g = afford_known[0]
            best_net = float(best_g.get("continue_net_ev", best_g.get("net_ev", 0.0)))
            best_is_note = _is_note_egg_for_hud(best_g.get("cfg_id", 0), state) or (
                int(best_g.get("base_cfg_id", 0) or 0) == 82
            )
            best_nm = (
                "笔记继承彩蛋"
                if best_is_note
                else _truncate_badge_label(strip_markup_to_clean_text(best_g.get("short_tag", "")), 20)
            )
            trough_g = f"🎰连抽#{cont_step}·买{best_nm}({best_g['price']}金·净{best_net:+.0f})"
    else:
        trough_g = _format_weekend_trough(wk, catalog=ctx["catalog"], state=ctx["state"])
    if waka_adv and waka_adv.get("recommend") and waka_adv.get("short_text"):
        trough_g = f"<span foreground='#9333EA'>{html.escape(str(waka_adv['short_text']))}</span>｜{trough_g}"
    w_sum = str(wk.get("gasha_weights_summary") or "")
    if w_sum and len(strip_markup_to_clean_text(trough_g)) <= 24:
        trough_g = f"{trough_g}｜<span foreground='#64748B'>{html.escape(w_sum)}</span>"
    return specs, trough_g


def _build_badges_weekend_minigame(ctx: dict) -> tuple[list[dict], str]:
    wk, specs, early = _prepare_weekend_context(ctx, "weekend_minigame")
    if early is not None:
        return early
    assert wk is not None
    state = ctx["state"]
    anc = ctx["anc"]
    show_sec = ctx["show_sec"]

    m_opts = anc.get("minigame_screen", anc.get("gashapon_screen", {})).get("options", {})
    m_list = wk.get("scored_minigame") or []
    gold_now = int(state.get("gold", 0))
    afford_m = [x for x in m_list if gold_now >= x["price"]]
    ranked_m = afford_m + [x for x in m_list if gold_now < x["price"]]
    if ranked_m:
        top_mev = ranked_m[0]["ev"]
        for r_i, m_it in enumerate(ranked_m[: (3 if show_sec else 1)]):
            ui_slot = int(m_it.get("ui_slot") or m_it["idx"])
            mc = m_opts.get(str(ui_slot))
            if not mc:
                continue
            m_top_ry = float(mc.get("top_edge_ry", mc["ry"] - 0.230))
            can_buy_m = gold_now >= m_it["price"]
            stag = strip_markup_to_clean_text(m_it.get("short_tag", ""))[:12]
            if r_i == 0 and can_buy_m:
                specs.append({
                    "left": f"★ EV {m_it['ev']:.0f}·净{m_it.get('net_ev', m_it['ev']):.0f}",
                    "right": stag or "首选街机",
                    "rx": mc["rx"],
                    "ry": m_top_ry,
                    "anchor": "bottom_center",
                    "style": "best",
                    "tail": True,
                })
            elif not can_buy_m and (r_i == 0 or show_sec):
                specs.append({
                    "left": f"需{m_it['price']}金",
                    "right": stag or "金币不足",
                    "rx": mc["rx"],
                    "ry": m_top_ry,
                    "anchor": "bottom_center",
                    "style": "warn",
                    "tail": True,
                    "font_scale": 0.90,
                })
            elif can_buy_m and show_sec:
                diff_m = max(0.0, top_mev - m_it["ev"])
                if r_i == 1 or diff_m <= 25.0:
                    specs.append({
                        "left": f"EV {m_it['ev']:.0f}·净{m_it.get('net_ev', m_it['ev']):.0f}",
                        "right": stag or "备选街机",
                        "rx": mc["rx"],
                        "ry": m_top_ry,
                        "anchor": "bottom_center",
                        "style": "second",
                        "tail": True,
                    })
    return specs, _format_weekend_trough(wk, catalog=ctx["catalog"], state=ctx["state"])


def _is_travel_confirm_popup_open(state: Optional[dict]) -> bool:
    """判断公园/餐厅/休养点击圆圈后的居中确认详情窗 (edu_travel_selection_info_view / blizzard版) 是否正处于打开态。"""
    if not isinstance(state, dict):
        return False
    views = state.get("active_ui_views") or ()
    for v in views:
        vs = v.strip() if isinstance(v, str) else str(v).strip()
        short_v = vs.rsplit(".", 1)[-1]
        if short_v in TRAVEL_INFO_VIEW_SUFFIXES:
            return True
    return False


def _build_badges_weekend_park(ctx: dict) -> tuple[list[dict], str]:
    wk, specs, early = _prepare_weekend_context(ctx, "weekend_park")
    if early is not None:
        return early
    assert wk is not None
    state = ctx["state"]
    if _is_travel_confirm_popup_open(state) or not ctx["show_weekend"]:
        return specs, _format_weekend_trough(wk, catalog=ctx["catalog"], state=ctx["state"])
    anc = ctx["anc"]
    show_sec = ctx["show_sec"]
    act_ev_map = wk.get("act_ev_map") or {}
    is_two_day = bool(wk.get("is_two_day_plan"))
    best_act = wk.get("best_act") or (8, 19)
    best_ev = _wk_display_ev(wk, float(wk.get("best_ev", 0.0)), wk.get("net_best_ev"))
    park_is_best = bool(best_act and int(best_act[0]) in (1, 9))
    other_lbl = _WEEKEND_ACT_SHORT_LABELS.get(
        int(best_act[0]) if best_act else -1, "大地图"
    )

    pk_a = anc.get("park_screen", {})
    pk_cands = []
    if (9, 103) in act_ev_map or (9, 102) in act_ev_map:
        if (9, 102) in act_ev_map:
            v102 = act_ev_map[(9, 102)]
            pk_cands.append(("walk", "鹿道休+金", _wk_display_ev(wk, v102["total_ev"], v102.get("net_total_ev")), v102.get("sat_ev")))
        if (9, 103) in act_ev_map:
            v103 = act_ev_map[(9, 103)]
            pk_cands.append(("picnic", "大休回体", _wk_display_ev(wk, v103["total_ev"], v103.get("net_total_ev")), v103.get("sat_ev")))
    else:
        if (1, 14) in act_ev_map:
            v14 = act_ev_map[(1, 14)]
            pk_cands.append(("picnic", "野餐回体", _wk_display_ev(wk, v14["total_ev"], v14.get("net_total_ev")), v14.get("sat_ev")))
        if (1, 13) in act_ev_map:
            v13 = act_ev_map[(1, 13)]
            pk_cands.append(("boat", "划船散心", _wk_display_ev(wk, v13["total_ev"], v13.get("net_total_ev")), v13.get("sat_ev")))
        if (1, 12) in act_ev_map:
            v12 = act_ev_map[(1, 12)]
            pk_cands.append(("walk", "散步赚金", _wk_display_ev(wk, v12["total_ev"], v12.get("net_total_ev")), v12.get("sat_ev")))
    pk_cands.sort(key=lambda x: x[2], reverse=True)
    for r_i, (pk_k, pk_lbl, pk_ev, pk_sat_ev) in enumerate(pk_cands[:2]):
        pc = pk_a.get(pk_k)
        if not pc:
            continue
        # 锚定在圆圈+绿字收益正下方的草地空白带，彻底避开圆圈顶部的队友头像气泡、标题横幅与火焰特活角标
        pk_bot_ry = float(pc.get("bottom_edge_ry", float(pc.get("ry", 0.465)) + 0.161))
        sat_sfx = f"(今{pk_sat_ev:+.0f})" if (is_two_day and pk_sat_ev is not None) else ""
        if r_i == 0 and park_is_best:
            specs.append({
                "left": f"★ 两天{pk_ev:.0f}" if is_two_day else f"★ EV {pk_ev:.0f}",
                "right": f"{pk_lbl}{sat_sfx}",
                "rx": pc["rx"],
                "ry": pk_bot_ry,
                "anchor": "top_center",
                "style": "best",
                "tail": False,
            })
        elif r_i == 0 and not park_is_best:
            back_sfx = (
                f"退回{other_lbl}({best_ev:.0f})"
                if (not is_two_day and best_ev > pk_ev + 0.5)
                else f"退回{other_lbl}更优"
            )
            specs.append({
                "left": f"两天{pk_ev:.0f}" if is_two_day else f"EV {pk_ev:.0f}",
                "right": f"{pk_lbl}{sat_sfx}·{back_sfx}",
                "rx": pc["rx"],
                "ry": pk_bot_ry,
                "anchor": "top_center",
                "style": "warn",
                "tail": False,
            })
        elif show_sec:
            specs.append({
                "left": f"两天{pk_ev:.0f}" if is_two_day else f"EV {pk_ev:.0f}",
                "right": f"{pk_lbl}{sat_sfx}",
                "rx": pc["rx"],
                "ry": pk_bot_ry,
                "anchor": "top_center",
                "style": "second",
                "tail": False,
            })
    return specs, _format_weekend_trough(wk, catalog=ctx["catalog"], state=ctx["state"])


def _build_badges_weekend_restaurant(ctx: dict) -> tuple[list[dict], str]:
    wk, specs, early = _prepare_weekend_context(ctx, "weekend_restaurant")
    if early is not None:
        return early
    assert wk is not None
    state = ctx["state"]
    if _is_travel_confirm_popup_open(state) or not ctx["show_weekend"]:
        return specs, _format_weekend_trough(wk, catalog=ctx["catalog"], state=ctx["state"])
    anc = ctx["anc"]
    show_sec = ctx["show_sec"]
    act_ev_map = wk.get("act_ev_map") or {}
    is_two_day = bool(wk.get("is_two_day_plan"))
    best_act = wk.get("best_act") or (8, 19)
    best_ev = _wk_display_ev(wk, float(wk.get("best_ev", 0.0)), wk.get("net_best_ev"))
    rest_is_best = bool(best_act and int(best_act[0]) in (8, 10))
    other_lbl = _WEEKEND_ACT_SHORT_LABELS.get(
        int(best_act[0]) if best_act else -1, "大地图"
    )

    rs_a = anc.get("restaurant_screen", {})
    rs_cands = []
    heavy_gwo = None
    for k_l in ((8, 19), (10, 104)):
        if k_l in act_ev_map:
            vl = act_ev_map[k_l]
            rs_cands.append(("light", "轻度打工", _wk_display_ev(wk, vl["total_ev"], vl.get("net_total_ev")), vl.get("sat_ev")))
            break
    for k_h in ((8, 20), (10, 105)):
        if k_h in act_ev_map:
            vh = act_ev_map[k_h]
            heavy_gwo = vh.get("gamble_work_option")
            h_lbl = (
                ("先清槽赌·赌中选重" if heavy_gwo.get("clear_arashi_slots_first") else "先去商店赌·赌中选重")
                if heavy_gwo
                else "重度打工"
            )
            rs_cands.append(("heavy", h_lbl, _wk_display_ev(wk, vh["total_ev"], vh.get("net_total_ev")), vh.get("sat_ev")))
            break
    best_is_heavy_rs = bool(
        best_act and len(best_act) >= 2 and int(best_act[0]) in (8, 10) and int(best_act[1]) in (20, 105)
    )
    rs_cands.sort(
        key=lambda x: (
            round(float(x[2]), 1),
            1 if (best_is_heavy_rs and x[0] == "heavy") else 0,
        ),
        reverse=True,
    )
    for r_i, (rk_k, rk_lbl, rk_ev, rk_sat_ev) in enumerate(rs_cands[:2]):
        rc = rs_a.get(rk_k)
        if not rc:
            continue
        rk_bot_ry = float(rc.get("bottom_edge_ry", float(rc.get("ry", 0.450)) + 0.176))
        sat_sfx = f"(今{rk_sat_ev:+.0f})" if (is_two_day and rk_sat_ev is not None) else ""
        if rk_k == "heavy" and heavy_gwo:
            specs.append({
                "left": f"EV {rk_ev:.0f}",
                "right": f"{rk_lbl}{sat_sfx}",
                "rx": rc["rx"],
                "ry": rk_bot_ry,
                "anchor": "top_center",
                "style": "warn",
                "tail": False,
            })
        elif rk_k == "light" and heavy_gwo and show_sec:
            specs.append({
                "left": f"EV {rk_ev:.0f}",
                "right": f"轻度打工·未中选轻{sat_sfx}",
                "rx": rc["rx"],
                "ry": rk_bot_ry,
                "anchor": "top_center",
                "style": "second",
                "tail": False,
            })
        elif r_i == 0 and rest_is_best:
            specs.append({
                "left": f"★ 两天{rk_ev:.0f}" if is_two_day else f"★ EV {rk_ev:.0f}",
                "right": f"{rk_lbl}{sat_sfx}",
                "rx": rc["rx"],
                "ry": rk_bot_ry,
                "anchor": "top_center",
                "style": "best",
                "tail": False,
            })
        elif r_i == 0 and not rest_is_best:
            back_sfx = (
                f"退回{other_lbl}({best_ev:.0f})"
                if (not is_two_day and best_ev > rk_ev + 0.5)
                else f"退回{other_lbl}更优"
            )
            specs.append({
                "left": f"两天{rk_ev:.0f}" if is_two_day else f"EV {rk_ev:.0f}",
                "right": f"{rk_lbl}{sat_sfx}·{back_sfx}",
                "rx": rc["rx"],
                "ry": rk_bot_ry,
                "anchor": "top_center",
                "style": "warn",
                "tail": False,
            })
        elif show_sec:
            specs.append({
                "left": f"两天{rk_ev:.0f}" if is_two_day else f"EV {rk_ev:.0f}",
                "right": f"{rk_lbl}{sat_sfx}",
                "rx": rc["rx"],
                "ry": rk_bot_ry,
                "anchor": "top_center",
                "style": "second",
                "tail": False,
            })
    return specs, _format_weekend_trough(wk, catalog=ctx["catalog"], state=ctx["state"])


def _build_badges_skill_choice(ctx: dict) -> tuple[list[dict], str]:
    if not ctx["show_skill"]:
        return [], ""
    state = ctx["state"]
    anc = ctx["anc"]
    hud_config = ctx["hud_config"]
    show_sec = ctx["show_sec"]
    get_char_role_tags_fn = ctx["get_char_role_tags_fn"]
    sk_evals = ctx["last_skill_evals"] or []

    specs: list[dict] = []
    sk_mode_raw = (
        (sk_evals[0].get("skill_mode") if sk_evals and isinstance(sk_evals[0], dict) else None)
        or (hud_config.get("skill_mode") if isinstance(hud_config, dict) else None)
        or "score"
    )
    sk_mode = "combat" if str(sk_mode_raw).strip().lower() == "combat" else "score"
    mode_tag = "⚔️实战" if sk_mode == "combat" else "🏆评分"
    mode_color = "#E03A12" if sk_mode == "combat" else "#1B5BFF"

    slot_uncertain = any(bool(x.get("slot_uncertain") or x.get("is_unknown")) for x in sk_evals)
    if not slot_uncertain:
        sk_opts = anc.get("skill_choice_screen", {}).get("options", {})
        for item in sk_evals[:3]:
            s_idx = int(item.get("slot_idx", 0))
            sc = sk_opts.get(str(s_idx + 1))
            if not sc:
                continue
            st_key = item.get("style_key") or "second"
            if st_key == "second" and sk_mode == "combat" and item.get("offense_fit") == "mismatch":
                st_key = "mismatch"
            if not show_sec and st_key == "second":
                continue
            btxt = strip_markup_to_clean_text(item.get("badge_text") or "")
            sname = strip_markup_to_clean_text(item.get("skill_name") or "")
            l_txt = f"★ {btxt or '首选'}" if st_key == "best" else (btxt or "备选")
            r_txt = (
                sname
                if (sname and not item.get("is_unknown"))
                else strip_markup_to_clean_text(item.get("reason") or "")[:10]
            )
            specs.append({
                "left": l_txt,
                "right": r_txt,
                "rx": sc["rx"],
                "ry": sc["ry"] - 0.195,
                "anchor": "bottom_center",
                "style": st_key,
                "tail": True,
            })
    stats_markup = format_six_stats_strip(state, dark_bg=False)
    if stats_markup:
        sb_cfg = anc.get("skill_choice_screen", {}).get("stats_bar") or {"rx": 0.500, "ry": 0.858}
        specs.append({
            "left": "当前六维",
            "right": f"<span foreground='{mode_color}'>{mode_tag}</span>｜{stats_markup}",
            "rx": float(sb_cfg.get("rx", 0.500)),
            "ry": float(sb_cfg.get("ry", 0.858)),
            "anchor": "bottom_center",
            "style": "second",
            "tail": False,
            "font_scale": 0.92,
        })
    roles = sorted(get_char_role_tags_fn(int(state.get("main_char_id") or 0)) - {"通用"})
    role_str = "/".join(roles) if roles else "通用"
    known_ranked = sorted(
        [x for x in sk_evals if not x.get("is_unknown") and not x.get("is_learned") and x.get("role_match", True)],
        key=lambda x: int(x.get("rank") or 99),
    )
    top_sk = next((x for x in sk_evals if x.get("rank") == 1), None)
    if slot_uncertain:
        if known_ranked:
            k0 = known_ranked[0]
            trough_line = (
                f"{mode_tag}·选技({role_str})｜已知优选：【{k0['skill_name']}】· "
                f"{strip_markup_to_clean_text(k0.get('reason', ''))[:16]}（含未收录卡免贴错位）"
            )
        else:
            trough_line = f"{mode_tag}·选技({role_str})｜含未收录技能，请按卡面[{role_str}/通用]与品质选"
    elif top_sk:
        trough_line = (
            f"{mode_tag}·选技({role_str})｜首选：{top_sk['skill_name']} · "
            f"{strip_markup_to_clean_text(top_sk.get('reason', ''))[:24]}"
        )
    else:
        trough_line = f"{mode_tag}·选技({role_str})｜识别比对中"
    return specs, trough_line


def _has_pending_blizzard_shop_ppa_growth_for_hud(state: Optional[dict]) -> bool:
    """HUD 侧轻量同步实现（DAG 零反向导入）：判定雪原三建筑是否仍有未满级的商店属性 PPA 档位。"""
    st = state if isinstance(state, dict) else {}
    if not is_blizzard_chapter(st):
        return False
    cid = int(st.get("chapter_cfg_id", 7) or 7)
    default_cap = 7 if cid == 7 else 12
    mbl = st.get("building_max_levels") or {}
    bid_map = {21: 4, 22: 3, 23: 2} if cid == 6 else {21: 7, 22: 6, 23: 5}

    def _cap(mat_key: int) -> int:
        if isinstance(mbl, dict) and mbl:
            raw = mbl.get(bid_map[mat_key])
            if raw is None:
                raw = mbl.get(mat_key)
            if raw is not None:
                try:
                    v = int(raw)
                    if v > 0:
                        return v
                except (TypeError, ValueError):
                    pass
        return default_cap

    levels = st.get("building_levels_by_mat") or {}
    camp_lv = int(levels.get(21, 0) or 0)
    diner_lv = int(levels.get(22, 0) or 0)
    court_lv = int(levels.get(23, 0) or 0)
    if diner_lv < _cap(22):
        return True
    if _cap(21) >= 6 and camp_lv < 6:
        return True
    if _cap(23) >= 9 and court_lv < 9:
        return True
    return False


def _has_non_gold_store_currency_hud(it: Optional[dict]) -> bool:
    """判定商店条目是否消耗非金币专属代币（如汉堡券等 currency_tbl），不按 0 金真免费赠礼处理。"""
    if not isinstance(it, dict):
        return False
    curr = it.get("currency_tbl")
    if not isinstance(curr, dict) or not curr:
        return False
    for v in curr.values():
        try:
            if int(v or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    return False


def _is_blizzard_deferred_free_gift_for_hud(it: dict, state: dict, catalog: Optional[dict] = None) -> bool:
    """判定雪原 0 金吃商店 PPA 属性货（买满赠礼 / 名雪 0 金属性货 / 白神的训练手册）是否处于延后至刷店前最后窗口的静默期。"""
    cb = get_registered_hud_callback("is_blizzard_deferred_free_gift_fn")
    if callable(cb):
        try:
            return bool(cb(it, state))
        except Exception:
            pass
    if not isinstance(it, dict) or not is_blizzard_chapter(state):
        return False
    if int(it.get("num", 0) or 0) <= 0 or bool(it.get("frozen", False)):
        return False
    if _has_non_gold_store_currency_hud(it):
        return False
    if int(it.get("price", 0) or 0) != 0:
        return False
    iid = int(it.get("id", 0) or 0)
    meta = _get_effective_store_catalog(catalog, state).get(iid) or {}
    is_shira_sp = _is_legacy_shira_item_id(iid, state)
    is_shira_gold_gift = bool(is_shira_sp and (30015 <= iid <= 30021))
    is_boss_gold_gift = iid in (31056, 31057)
    is_event_gold_gift = bool(is_shira_gold_gift or is_boss_gold_gift)
    is_unknown_free = bool(
        not meta
        and iid not in BLIZZARD_STORE_FREE_GIFT_IDS
        and not is_shira_sp
        and iid not in (1151, 1152, 31056, 31057)
    )
    is_ppa_target = (
        (iid in BLIZZARD_STORE_FREE_GIFT_IDS)
        or bool(meta.get("is_free_gift") and meta.get("uses_store_ppa", True))
        or bool(meta.get("cat") == "stat" and meta.get("uses_store_ppa"))
        or bool(is_shira_sp and (30001 <= iid <= 30007 or 30029 <= iid <= 30035))
    )
    if not (is_ppa_target or is_event_gold_gift or is_unknown_free):
        return False
    active_states = state.get("active_states") or set()
    state_rounds = state.get("state_rounds") or {}
    if (377 in active_states) and (int(state_rounds.get(377, 1) or 1) <= 1):
        return False
    exp_r = int(state.get("exp_round", 0) or 0)
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    if cid == 6 and exp_r == 48 and (state.get("store_feature_open") is not False or bool(state.get("store_items"))):
        return True
    if exp_r in (9, 44):
        return False
    if (cid == 7 and exp_r >= 43) or (cid == 6 and exp_r >= 49):
        return False
    if 14 <= exp_r <= 42 and (exp_r - 1) % 7 == 6:
        return False
    if int(state.get("round_type", 1) or 1) == 2:
        if exp_r in (6, 7):
            return True
        return int(state.get("weekend_day", 1) or 1) != 2
    if is_event_gold_gift or is_unknown_free or (cid == 6 and exp_r in (43, 45, 46, 47)):
        return True
    return _has_pending_blizzard_shop_ppa_growth_for_hud(state)


def _is_recommended_free_item_for_hud(it: dict, state: dict, catalog: dict) -> bool:
    """判定 0 金商店条目在角标/比赛日/决赛清仓下是否值得作为免费福利推荐（优先复用引擎单源真值，独立单测保留安全兜底）。"""
    cb = get_registered_hud_callback("is_recommended_free_store_item_fn")
    if callable(cb):
        try:
            return bool(cb(it, state))
        except Exception:
            pass
    if not isinstance(it, dict) or int(it.get("num", 0) or 0) <= 0:
        return False
    if _has_non_gold_store_currency_hud(it):
        return False
    iid = int(it.get("id", 0) or 0)
    iprice = int(it.get("price", 0) or 0)
    _shira_drink_ps = {30043: 50, 30044: 55, 30045: 60, 30046: 62, 30047: 65, 30048: 67, 30049: 70}
    if _is_legacy_shira_item_id(iid, state) and iprice == 0 and iid in _SHIRAKAMI_SUPER_DRINK_PS:
        ps_sd = _SHIRAKAMI_SUPER_DRINK_PS[iid]
        meta = {"cat": "stamina", "ps": ps_sd, "max_ps": ps_sd, "orig_price": 30, "stat_delta": 0}
    elif _is_legacy_shira_item_id(iid, state) and iprice == 0 and not _is_shirakami_free_item_id(iid):
        return False
    elif _is_legacy_shira_item_id(iid, state) and iprice == 0 and iid in _shira_drink_ps:
        ps_sd = _shira_drink_ps[iid]
        meta = {"cat": "stamina", "ps": ps_sd, "max_ps": ps_sd, "stat_delta": 0}
    elif iid in (1151, 1152, 31056, 31057) or iid in BLIZZARD_STORE_FREE_GIFT_IDS or (
        _is_legacy_shira_item_id(iid, state) and iprice == 0 and _is_shirakami_free_item_id(iid)
    ):
        return True
    else:
        if iprice != 0:
            return False
        eff_cat = _get_effective_store_catalog(catalog, state)
        meta = eff_cat.get(iid, {}) if isinstance(eff_cat, dict) else {}
        if isinstance(meta, dict) and str(meta.get("cat") or "").strip().lower() == "other":
            return False
        if not meta:
            if is_blizzard_chapter(state) and _is_blizzard_deferred_free_gift_for_hud(it, state, catalog):
                return False
            return True
    cat = str(meta.get("cat") or "")
    is_final = _is_final_match_round(state)
    if cat == "stamina":
        stat_delta = float(meta.get("stat_delta", 0) or 0)
        if stat_delta < 0.0:
            return False
        if is_final:
            return stat_delta > 0.0
        ps = int(state.get("ps", 130) or 0)
        ps_cap = int(state.get("ps_max", 130) or 130)
        if stat_delta > 0.0:
            return True
        deficit = ps_cap - ps
        if deficit <= 0:
            return False
        exp_r = int(state.get("exp_round", 0) or 0)
        active_states = state.get("active_states") or set()
        state_rounds = state.get("state_rounds") or {}
        free_spree_last = (377 in active_states) and (int(state_rounds.get(377, 1) or 1) <= 1)
        is_rf_eve = (exp_r in (9, 44)) or (
            exp_r not in (6, 7)
            and (
                (int(state.get("round_type", 1) or 1) == 2 and int(state.get("weekend_day", 1) or 1) == 2)
                or (14 <= exp_r <= 42 and (exp_r - 1) % 7 == 6)
            )
        )
        if is_rf_eve or free_spree_last:
            return deficit >= 8
        return False
    if cat == "buff":
        if is_final:
            return False
        sid_b = meta.get("state_id")
        if sid_b and sid_b in (state.get("active_states") or set()):
            return False
    if cat in ("bond", "facility") and is_final:
        return False
    return True


def _collect_match_day_shop_parts(
    state: dict,
    catalog: dict,
    extract_shop_fn: Optional[Callable],
    free_items: list[str],
    *,
    strategy: Optional[dict] = None,
) -> list[str]:
    """提炼非决赛比赛日的赛前商店推荐项：仅保留 0 金免费福利与永久投资类好货，屏蔽体力药与按回合倒计时的持续 Buff。"""
    parts: list[str] = []
    if free_items:
        parts.append(f"0金 {clean_store_item_display_name(free_items[0])}")
    buff_names = [
        clean_store_item_display_name(str(meta.get("name") or "").strip())
        for meta in (catalog or {}).values()
        if isinstance(meta, dict) and meta.get("cat") == "buff" and meta.get("name")
    ]
    raw_shop_b = _call_with_optional_strategy(extract_shop_fn, state, [], strategy=strategy) if extract_shop_fn else ""
    if raw_shop_b:
        clean_sb = strip_markup_to_clean_text(raw_shop_b)
        for seg in [p.strip() for p in re.split(r"\s+(?:·|\|)\s+|\s*\|\s*", clean_sb) if p.strip()]:
            # 0金免费已单独处理；比赛日不催赛前喝体力药，也严禁催买按自然回合倒计时的持续 Buff（留到次日训练前再买防空转）
            if (
                re.search(r"(?<!\d)0金", seg)
                or "低体买" in seg
                or "低体赌" in seg
                or "买药" in seg
                or "囤药" in seg
                or "刷店前买" in seg
                or seg.startswith("赌 ")
                or re.search(r"保.+体", seg)
                or any(bn and bn in seg for bn in buff_names)
            ):
                continue
            seg_clean = re.sub(r"^[🛒🛍️🛍⚡🎁🔥🔧📈]+\s*", "", seg).strip()
            if seg_clean and seg_clean not in parts:
                parts.append(seg_clean)
    return parts


def _fallback_final_match_shop_clearance(
    state: dict,
    catalog: dict,
) -> dict:
    """独立调用 hud_badges（未注册 ev_engine 回调）时的轻量本地背包兜底：严守预算上限、绝不平铺互斥商品。"""
    gold_now = max(0, int((state or {}).get("gold", 0) or 0))
    s_items = (state or {}).get("store_items") or []
    free_gold_items: list[dict] = []
    free_other_items: list[dict] = []
    paid_cands: list[dict] = []
    seen_ids: set[int] = set()
    free_gold_bonus = 0

    eff_cat = _get_effective_store_catalog(catalog, state)
    for it in s_items:
        iid = int(it.get("id", 0) or 0)
        inum = int(it.get("num", 0) or 0)
        iprice = int(it.get("price", 0) or 0)
        if iid <= 0 or inum <= 0 or bool(it.get("frozen", False)) or iid in seen_ids:
            continue
        meta_i = eff_cat.get(iid, {})
        is_shira_sp = _is_legacy_shira_item_id(iid, state) and iprice <= 40 and iid not in _SHIRAKAMI_SUPER_DRINK_PS
        is_free_ok = iprice == 0 and _is_recommended_free_item_for_hud(it, state, eff_cat)
        if is_free_ok:
            seen_ids.add(iid)
            nm = _resolve_store_item_label(iid, iprice, eff_cat, state)
            gg = int(meta_i.get("gold_gain", 0) or 0)
            entry_f = {
                "id": iid,
                "kind": "free_urgent" if gg > 0 else "free",
                "name": nm,
                "count": inum,
                "price": 0,
                "ev": 0.0,
                "real_gain": 0.0,
            }
            if gg > 0:
                free_gold_bonus += gg * inum
                free_gold_items.append(entry_f)
            else:
                free_other_items.append(entry_f)
            continue

        if iprice <= 0:
            continue

        is_stat_paid = (
            meta_i.get("cat") == "stat"
            or meta_i.get("type") in ("stat", "stat_special")
            or (meta_i.get("cat") == "stamina" and float(meta_i.get("stat_delta", 0) or 0) > 0.0)
            or is_shira_sp
        )
        if not is_stat_paid:
            continue
        raw_g = meta_i.get("gain")
        raw_p = meta_i.get("per_stat")
        raw_sd = meta_i.get("stat_delta")
        if is_shira_sp:
            est_val = 95.0
        elif raw_g is not None:
            est_val = float(raw_g)
        elif raw_p is not None:
            mode_m = str(meta_i.get("mode") or "")
            mult_m = 6.0 if mode_m == "all_6" else (2.0 if mode_m in ("rec_2", "dual_observed") else 1.0)
            est_val = float(raw_p) * mult_m
        elif raw_sd is not None and float(raw_sd) > 0.0:
            est_val = float(raw_sd)
        elif meta_i.get("mode") == "dual_observed":
            continue
        elif int(meta_i.get("ps_cap_delta", 0) or 0) != 0:
            # 纯精力上限道具在决赛清仓（无后续训练）时无收益，严禁按 0.4×price 误推购买
            continue
        else:
            est_val = float(iprice) * 0.4
        if est_val <= 0.0:
            continue
        seen_ids.add(iid)
        paid_cands.append({
            "id": iid,
            "name": _resolve_store_item_label(iid, iprice, catalog, state),
            "num": inum,
            "price": iprice,
            "val": est_val,
        })

    eff_gold = gold_now + free_gold_bonus
    paid_cands = [c for c in paid_cands if c["price"] <= eff_gold]
    paid_cands.sort(key=lambda x: (-(x["val"] / max(1, x["price"])), -x["val"], x["id"]))
    paid_cands = paid_cands[:12]

    best_key = (0.0, 0, 0, ())
    best_picked: list[dict] = []
    best_spent = 0

    def _dfs(idx: int, rem_g: int, acc_v: float, spent_g: int, qty: int, picked: list[dict]) -> None:
        nonlocal best_key, best_picked, best_spent
        if idx >= len(paid_cands) or rem_g <= 0:
            if picked:
                ck = (round(acc_v, 2), -spent_g, -qty, tuple(-int(x["id"]) for x in picked))
                if ck > best_key:
                    best_key = ck
                    best_picked = [dict(x) for x in picked]
                    best_spent = spent_g
            return
        _dfs(idx + 1, rem_g, acc_v, spent_g, qty, picked)
        c = paid_cands[idx]
        max_c = min(int(c["num"]), rem_g // int(c["price"]))
        for cnt in range(1, max_c + 1):
            picked.append({
                "id": c["id"],
                "kind": "stat",
                "name": c["name"],
                "count": cnt,
                "price": c["price"],
                "ev": round(c["val"] * cnt, 1),
                "real_gain": 0.0,
            })
            _dfs(idx + 1, rem_g - cnt * c["price"], acc_v + c["val"] * cnt, spent_g + cnt * c["price"], qty + cnt, picked)
            picked.pop()

    if paid_cands and eff_gold > 0:
        _dfs(0, eff_gold, 0.0, 0, 0, [])

    best_picked.sort(key=lambda x: (-float(x.get("ev", 0.0)), -int(x.get("price", 0)) * int(x.get("count", 1)), int(x.get("id", 0))))
    return {
        "gold": gold_now,
        "effective_gold": eff_gold,
        "free_gold_bonus": free_gold_bonus,
        "cost": best_spent,
        "rem_gold": max(0, eff_gold - best_spent),
        "ev": round(best_key[0], 1),
        "real_gain": 0.0,
        "gift_triggered": [],
        "items": free_gold_items + free_other_items + best_picked,
    }


def _resolve_final_match_clearance_plan(
    state: dict,
    catalog: dict,
    *,
    strategy: Optional[dict] = None,
    plan_fn: Optional[Callable] = None,
) -> dict:
    """获取终局决赛清仓最优购买方案（优先复用 ev_engine 单源真值，未注册时回退轻量本地背包）。"""
    cb = plan_fn if callable(plan_fn) else get_registered_hud_callback("plan_final_match_shop_clearance_fn")
    if callable(cb):
        try:
            res = _call_with_optional_strategy(cb, state, strategy=strategy)
            if isinstance(res, dict) and isinstance(res.get("items"), list):
                return res
        except Exception:
            pass
    return _fallback_final_match_shop_clearance(state, catalog)


def _build_badges_match_ready(ctx: dict) -> tuple[list[dict], str]:
    state = ctx["state"]
    anc = ctx["anc"]
    catalog = ctx["catalog"]
    show_shop = ctx["show_shop"]

    specs: list[dict] = []
    main_a = anc.get("main_screen", {})
    tr_btn = main_a.get("train_entry", {"rx": 0.840, "ry": 0.868, "top_edge_ry": 0.790})
    sh_btn = main_a.get("shop_entry", {"rx": 0.920, "ry": 0.165, "badge_rx": 0.862, "badge_ry": 0.215})
    is_final_match = _is_final_match_round(state)
    match_tag = "决赛日" if is_final_match else "比赛日"

    need_shop = False
    match_shop_parts: list[str] = []
    final_plan: Optional[dict] = None
    free_items: list[str] = []

    if show_shop and is_final_match:
        final_plan = _resolve_final_match_clearance_plan(
            state,
            catalog,
            strategy=ctx.get("strategy"),
            plan_fn=ctx.get("plan_final_match_shop_clearance_fn"),
        )
        plan_items = final_plan.get("items") or []
        free_plan = [x for x in plan_items if int(x.get("price", 0) or 0) == 0]
        paid_plan = [x for x in plan_items if int(x.get("price", 0) or 0) > 0]
        free_items = [str(x.get("name") or "") for x in free_plan if x.get("name")]

        if paid_plan:
            need_shop = True
            plan_cost = int(final_plan.get("cost", 0) or 0)
            total_qty = sum(max(1, int(x.get("count", 1) or 1)) for x in plan_items)
            if len(paid_plan) == 1 and not free_plan:
                p0 = paid_plan[0]
                cnt_s = f"×{int(p0['count'])}" if int(p0.get("count", 1) or 1) > 1 else ""
                shop_right = f"买 {clean_store_item_display_name(str(p0.get('name') or ''))}{cnt_s} · {plan_cost}金"
            else:
                shop_right = f"买{total_qty}件 · 花{plan_cost}金"
            specs.append({
                "left": "决赛清仓",
                "right": shop_right,
                "rx": float(sh_btn.get("badge_rx", 0.862)),
                "ry": float(sh_btn.get("badge_ry", 0.215)),
                "anchor": "right",
                "style": "shop",
            })
        elif free_items:
            need_shop = True
            match_shop_parts.append(f"0金 {clean_store_item_display_name(free_items[0])}")
            specs.append({
                "left": "商店",
                "right": match_shop_parts[0],
                "rx": float(sh_btn.get("badge_rx", 0.862)),
                "ry": float(sh_btn.get("badge_ry", 0.215)),
                "anchor": "right",
                "style": "shop",
            })
    elif show_shop and not is_final_match:
        s_items = state.get("store_items") or []
        for it in s_items:
            iid, inum, iprice = int(it.get("id", 0)), int(it.get("num", 0)), int(it.get("price", 0))
            if inum <= 0 or bool(it.get("frozen", False)):
                continue
            if iprice == 0:
                if _is_recommended_free_item_for_hud(it, state, catalog) and not _is_blizzard_deferred_free_gift_for_hud(it, state, catalog):
                    free_items.append(_resolve_store_item_label(iid, iprice, catalog, state))
        match_shop_parts = _collect_match_day_shop_parts(
            state,
            catalog,
            ctx.get("extract_weekday_shop_badge_fn"),
            free_items,
            strategy=ctx.get("strategy"),
        )
        if match_shop_parts:
            need_shop = True
            shop_right = " · ".join(match_shop_parts[:2])
            specs.append({
                "left": "商店",
                "right": shop_right,
                "rx": float(sh_btn.get("badge_rx", 0.862)),
                "ry": float(sh_btn.get("badge_ry", 0.215)),
                "anchor": "right",
                "style": "shop",
            })

    if not need_shop:
        specs.append({
            "left": f"★ {match_tag}",
            "right": "直接开赛",
            "rx": tr_btn["rx"],
            "ry": float(tr_btn.get("top_edge_ry", 0.790)),
            "anchor": "bottom_center",
            "style": "best",
            "tail": True,
        })
    if is_final_match and need_shop and final_plan and int(final_plan.get("cost", 0) or 0) > 0:
        trough_line = f"{match_tag}｜先清商店花{int(final_plan['cost'])}金再开赛"
    elif need_shop and free_items and len(match_shop_parts) == 1:
        trough_line = f"{match_tag}｜0金免费领完直接开赛"
    elif need_shop:
        trough_line = f"{match_tag}｜先逛店买 {' · '.join(match_shop_parts[:2])} 再开赛"
    else:
        trough_line = f"{match_tag}｜点击右下角开始比赛"
    return specs, trough_line


def _lookup_store_item_unit_price(
    name: str,
    state: Optional[dict],
    catalog: Optional[dict],
) -> Optional[int]:
    """按干净商品名从当前商店货架反查单价（兼容自定义 badge 文本桩未写价格时的补价）。"""
    target = clean_store_item_display_name(name)
    if not target:
        return None
    eff_cat = _get_effective_store_catalog(catalog, state)
    for it in ((state or {}).get("store_items") or []):
        if int(it.get("num", 0) or 0) <= 0 or bool(it.get("frozen", False)):
            continue
        iid = int(it.get("id", 0) or 0)
        iprice = int(it.get("price", 0) or 0)
        lbl = _resolve_store_item_label(iid, iprice, eff_cat, state)
        if lbl == target:
            return iprice
    return None


def _parse_shop_badge_text_to_items(
    badge_text: str,
    state: Optional[dict] = None,
    catalog: Optional[dict] = None,
) -> list[dict]:
    """
    将商店短摘要文本（兼容新极简格式与旧测试桩文案）拆解为店内逐件贴纸结构化列表。
    项格式：{"kind", "name", "count", "price", "passive_thresh"}。
    """
    clean_b = strip_markup_to_clean_text(badge_text or "")
    if not clean_b:
        return []

    out: list[dict] = []
    segs = [s.strip() for s in re.split(r"\s+·\s+|\s*\|\s*", clean_b) if s.strip()]
    for seg in segs:
        seg = re.sub(r"^[⚠️🛒🛍️🛍⚡🎁🔥🔧📈💡]+\s*", "", seg).strip()
        if not seg:
            continue

        # 1. 0金免费项
        if bool(re.search(r"(?<!\d)0金", seg)) or "免费" in seg:
            kind_f = "free_urgent" if ("速领" in seg or "刷店前" in seg) else "free"
            body_f = re.sub(r"^(?:刷店前(?:必?领)?\s*)?(?:0金(?:·速领|免费领|领|[：:])?|免费领?)\s*", "", seg).strip()
            m_brk = re.search(r"【([^】]+)】", body_f)
            if m_brk:
                body_f = m_brk.group(1).strip()
            names_f = [clean_store_item_display_name(x.strip()) for x in re.split(r"\s*/\s*|\s*、\s*", body_f) if x.strip()]
            for nm_f in (names_f or [clean_store_item_display_name(body_f) or "免费赠礼"]):
                out.append({"kind": kind_f, "name": nm_f, "count": 1, "price": 0, "passive_thresh": 0})
            continue

        # 2. 提取尾部括号价格 (如 '(50金)' / '(60金/留100金)')
        total_price: Optional[int] = None
        m_p = re.search(r"\((\d+)金[^)]*\)\s*$", seg)
        body = seg
        if m_p:
            total_price = int(m_p.group(1))
            body = seg[:m_p.start()].strip()
        else:
            # 去掉非价格说明括号如 (留100金)
            body = re.sub(r"\([^)]*\)\s*$", "", seg).strip()

        # 3. 判定语义类别与剥离前缀
        kind = "other"
        passive_thresh = 0
        m_pas = re.match(r"^保(?:望月|训后|克拉)?(\d+)体\s*(.+)$", body)
        if m_pas:
            kind = "passive_pot"
            passive_thresh = int(m_pas.group(1))
            body = m_pas.group(2).strip()
        elif body.startswith(("赌 ", "低体赌")):
            kind = "gamble_pot"
            body = re.sub(r"^(?:赌\s+|低体赌\s*)", "", body).strip()
        elif body.startswith(("囤药", "刷店前买", "刷店囤药")):
            kind = "restock_pot"
            body = re.sub(r"^(?:囤药|刷店前买|刷店囤药)[：:\s]*", "", body).strip()
        elif body.startswith(("买药", "低体买")):
            kind = "potion"
            body = re.sub(r"^(?:买药|低体买)[：:\s]*", "", body).strip()
        else:
            body = re.sub(r"^(?:商店好货[：:]|推荐买[：:]|必买|推荐|买\s+)\s*", "", body).strip()
            m_brk2 = re.search(r"【([^】]+)】", body)
            if m_brk2:
                inner = m_brk2.group(1)
                m_ip = re.search(r"\((\d+)金", inner)
                if m_ip and total_price is None:
                    total_price = int(m_ip.group(1))
                body = re.sub(r"\([^)]*\)", "", inner).strip()

        # 4. 拆 '/' 多件商品，保留商品自带 '+'/'++'
        sub_tokens = [t.strip() for t in re.split(r"\s*/\s*", body) if t.strip()]
        if not sub_tokens:
            continue
        parsed_subs: list[tuple[str, int]] = []
        for tok in sub_tokens:
            cnt = 1
            m_cnt = re.search(r"[×xX](\d+)$", tok)
            if m_cnt:
                cnt = max(1, int(m_cnt.group(1)))
                tok = tok[:m_cnt.start()].strip()
            nm = clean_store_item_display_name(tok)
            if nm:
                parsed_subs.append((nm, cnt))
        if not parsed_subs:
            continue

        tot_cnt = sum(c for _, c in parsed_subs)
        for nm, cnt in parsed_subs:
            unit_p = _lookup_store_item_unit_price(nm, state, catalog)
            if unit_p is None:
                if total_price is not None and tot_cnt > 0:
                    unit_p = int(round(total_price / float(tot_cnt)))
                else:
                    unit_p = 0
            out.append({
                "kind": kind,
                "name": nm,
                "count": cnt,
                "price": max(0, int(unit_p)),
                "passive_thresh": passive_thresh,
            })

    return out


_STORE_STEP_CIRCLES: tuple[str, ...] = ("①", "②", "③", "④", "⑤", "⑥", "⑦", "⑧")


def _order_store_checklist_items(
    items: list[dict],
    *,
    is_final: bool = False,
    blz_summary: Optional[dict] = None,
) -> list[dict]:
    """
    统一商店推荐项的真实购买先后序：
    - 决赛清仓：严格尊重背包求解输出的可执行先后序（先原价 0 免费品 → 垫件触发日向返现 / 岚山大件优先吃补货 → 其余付费项）；
    - 常规平日/周末/比赛日：
      * 常规阵容：0金速领 → 0金 → 赌药 → 保体药 → 备药 → 常规/囤药 → 其余商品；
      * 带岚山且本轮仍有补货机会（已补 < 6 次）时：
        - 原价 0 的真免费品（不占补货槽）稳居最前；
        - 引擎标注 `arashiyama_restock_prio=True` 的高单槽 EV 可补货大件直接优先于药水/Buff/便宜小件与
          名雪折至 0 金但原价 > 0 的低 EV 偷槽货，并严格保留引擎排好的先后序（确保连点叠层与防日向死锁）；
        - 未标注该旗标的同桶常规商品仍优先把可触发补货项排在不可补货项之前。
    """
    if not items:
        return []
    if is_final:
        return list(items)

    kind_rank = {
        "free_urgent": 0,
        "free": 1,
        "gold_arb": 1,
        "gamble_pot": 2,
        "passive_pot": 3,
        "backup_pot": 4,
        "potion": 5,
        "restock_pot": 5,
    }
    summary = blz_summary if isinstance(blz_summary, dict) else {}
    can_restock_now = bool(summary.get("show_restock")) and int(summary.get("restock_total", 0) or 0) < 6
    restockable_set = {int(x) for x in (summary.get("restockable_ids") or ()) if x is not None}
    has_engine_arashi_prio = can_restock_now and any(bool(it.get("arashiyama_restock_prio")) for it in items)
    has_inline_finish_prio = any(bool(it.get("inline_finish_prio")) for it in items)

    potion_kinds = ("gamble_pot", "passive_pot", "backup_pot", "potion", "restock_pot")
    indexed = list(enumerate(items))

    def _sort_key(pair: tuple[int, dict]) -> tuple:
        orig_idx, it = pair
        k = str(it.get("kind") or "other")
        iid_v = it.get("id")
        try:
            iid_i = int(iid_v) if iid_v is not None else 0
        except (TypeError, ValueError):
            iid_i = 0
        in_restock = iid_i in restockable_set
        price_i = max(0, int(it.get("price", 0) or 0))
        is_disc_zero = bool(price_i == 0 and (in_restock or it.get("is_discounted_zero")))
        is_pot_k = k in potion_kinds
        if has_engine_arashi_prio:
            # 方案 B 单源契约：引擎已由 order_items_for_arashiyama_restock 按岚山槽位净 EV 与预算可行性精确排序，
            # 真免费/大乐透置顶，其余属性货（含付费与折0金）统一严格信任引擎 orig_idx 顺位不拆桶，仅保普通药水排在非药水可补货项之后
            if k in ("free_urgent", "free") and not is_disc_zero:
                return (0 if k == "free_urgent" else 1, 0, orig_idx)
            if k == "gold_arb":
                return (1, 1, orig_idx)
            if bool(it.get("arashiyama_restock_prio")):
                return (2, 0, orig_idx)
            if k == "gamble_pot":
                return (3, 0, orig_idx)
            if k == "passive_pot":
                return (4, 0, orig_idx)
            if (not is_pot_k) and (in_restock or is_disc_zero):
                return (5, 0, orig_idx)
            if k == "backup_pot":
                return (6, 0, orig_idx)
            if k in ("potion", "restock_pot"):
                return (7, 0, orig_idx)
            return (8, 0, orig_idx)

        if has_inline_finish_prio:
            # 6/6 补货槽刚满时的零损原地收尾：真免费/大乐透/赌体药之后，优先让手头刚补出的商品收尾，不被折0金小件或普通药水插队
            if k in ("free_urgent", "free") and not is_disc_zero:
                return (0 if k == "free_urgent" else 1, 0, orig_idx)
            if k == "gold_arb":
                return (1, 1, orig_idx)
            if k == "gamble_pot":
                return (2, 0, orig_idx)
            if bool(it.get("inline_finish_prio")):
                return (2, 1, orig_idx)
            if is_disc_zero:
                return (8, 0, orig_idx)
            return (kind_rank.get(k, 6) + 1, 0, orig_idx)

        if can_restock_now:
            # 带岚山且仍有余槽（引擎未标 arashiyama_restock_prio 的兜底排序）：
            # 真免费不占槽(0/1) → 赌/保体药(2/3) → 付费可补货非药水(4) → 折0金可补货属性货(5, 必在普通药水前吃余槽) →
            # 备药/普通药水(6/7, 折0金精力药水不再被错误压到付费药水之后) → 不可补货杂项(8)
            if k in ("free_urgent", "free") and not is_disc_zero:
                return (0 if k == "free_urgent" else 1, 0, orig_idx)
            if k == "gold_arb":
                return (1, 1, orig_idx)
            if k == "gamble_pot":
                return (2, 0, orig_idx)
            if k == "passive_pot":
                return (3, 0, orig_idx)
            if (not is_pot_k) and price_i > 0 and in_restock:
                return (4, 0, orig_idx)
            if is_disc_zero and (not is_pot_k):
                return (5, 0, orig_idx)
            if k == "backup_pot":
                return (6, 0, orig_idx)
            if k in ("potion", "restock_pot"):
                return (7, 0, orig_idx)
            return (8, 0, orig_idx)

        tier = kind_rank.get(k, 6)
        return (tier, 0, orig_idx)

    indexed.sort(key=_sort_key)
    return [it for _, it in indexed]


def _build_store_checklist_specs(
    items: list[dict],
    *,
    rx: float = 0.5,
    ry: float = 0.918,
    max_slots: int = 4,
    blz_summary: Optional[dict] = None,
    catalog: Optional[dict] = None,
    state: Optional[dict] = None,
) -> list[dict]:
    """
    构建商店底部安全留白带（ry=0.918）的『按序逐件购买 · 买1消1/补后重算』居中清单贴纸。
    每枚带清晰购买顺序序号（①②③④⑤），首项醒目高亮；
    单行最多展示 max_slots + 1 枚：恰好超出 1 种时直接展示第 max_slots + 1 枚（不浪费 1 格去写「其余｜还有1种」），
    超出 ≥ 2 种时展示前 max_slots 枚并追加 `其余 | 还有N种`。
    """
    if not items:
        return []

    summary = blz_summary if isinstance(blz_summary, dict) else {}
    can_restock_now = bool(summary.get("show_restock")) and int(summary.get("restock_total", 0) or 0) < 6
    restockable_set = {
        int(x) for x in (summary.get("restockable_ids") or ()) if x is not None
    }
    valid_entries: list[tuple[dict, str]] = []
    for it in items:
        nm = clean_store_item_display_name(str(it.get("name") or "").strip())
        if nm:
            valid_entries.append((it, nm))
    if not valid_entries:
        return []

    overflow_fold = len(valid_entries) > max_slots + 1
    shown = valid_entries[:max_slots] if overflow_fold else valid_entries
    specs: list[dict] = []
    step_no = 0
    for it, nm in shown:
        kind = str(it.get("kind") or "other")
        step_no += 1
        step_badge = _STORE_STEP_CIRCLES[step_no - 1] if step_no <= len(_STORE_STEP_CIRCLES) else f"#{step_no}"
        is_first = (step_no == 1)
        cnt = max(1, int(it.get("count", 1) or 1))
        price = max(0, int(it.get("price", 0) or 0))
        cnt_s = f"×{cnt}" if cnt > 1 else ""
        try:
            iid_i = int(it.get("id", 0) or 0)
        except (TypeError, ValueError):
            iid_i = 0
        in_restock = (iid_i in restockable_set) if iid_i > 0 else False
        eff_cat_disp = _get_effective_store_catalog(catalog, state) if catalog is not None else {}
        orig_p_disp = int((eff_cat_disp.get(iid_i) or {}).get("orig_price", 0) or 0) if iid_i > 0 else 0
        is_disc_zero = bool(
            price == 0
            and (
                in_restock
                or orig_p_disp > 0
                or bool(it.get("is_discounted_zero"))
                or (kind in ("stat", "other", "bond", "facility", "buff"))
            )
        )

        if kind in ("free_urgent", "free", "stat", "other", "bond", "facility", "buff") and is_disc_zero:
            left = f"{step_badge}折0金"
            right = f"{nm}{cnt_s}"
            style = "best" if is_first else "shop"
        elif kind == "free_urgent":
            left = f"{step_badge}0金·速领"
            right = f"{nm}{cnt_s}"
            style = "best"
        elif kind == "free":
            left = f"{step_badge}0金"
            right = f"{nm}{cnt_s}"
            style = "best"
        elif kind == "gamble_pot":
            left = f"{step_badge}赌{cnt_s}"
            base_r = f"{nm} · {price}金" if price > 0 else nm
            if it.get("gamble_work_option"):
                max_gb = max(1, int(it.get("max_gamble_bottles", 1) or 1))
                if it.get("after_arashi_drain"):
                    right = f"{base_r}·中重/未中轻"
                elif max_gb > 1:
                    right = f"{base_r}·中停/补续≤{max_gb}"
                else:
                    right = f"{base_r}·中重/未中轻"
            elif it.get("zf_fallback_name"):
                right = f"{base_r}·未中补庇佑"
            else:
                right = base_r
            style = "warn"
        elif kind == "passive_pot":
            th = int(it.get("passive_thresh", 0) or 0)
            base_l = f"保{th}体" if th > 0 else "保体"
            left = f"{step_badge}{base_l}{cnt_s}"
            right = f"{nm} · {price}金" if price > 0 else nm
            style = "warn"
        elif kind == "backup_pot":
            left = f"{step_badge}备{cnt_s}"
            right = f"{nm} · {price}金" if price > 0 else nm
            style = "second"
        elif kind == "potion":
            left = f"{step_badge}买药{cnt_s}"
            if price > 0:
                right = f"{nm} · {price}金"
            elif is_disc_zero:
                right = f"{nm} · 折0金"
            else:
                right = nm
            style = "best" if is_first else "shop"
        elif kind == "restock_pot":
            left = f"{step_badge}囤药{cnt_s}"
            right = f"{nm} · {price}金" if price > 0 else nm
            style = "best" if is_first else "shop"
        elif kind == "gold_arb":
            left = f"{step_badge}买{cnt_s}"
            right = f"{nm} · {price}金" if price > 0 else f"{nm} · 折0金"
            style = "best" if is_first else "shop"
        elif kind == "special":
            left = f"{step_badge}买{cnt_s}"
            right = f"{nm} · {price}金" if price > 0 else f"{nm} · 折0金"
            style = "best" if is_first else "shop"
        else:
            left = f"{step_badge}买{cnt_s}"
            right = f"{nm} · {price}金" if price > 0 else nm
            style = "best" if is_first else "shop"

        item_rarity = resolve_store_item_rarity(
            iid_i,
            name=nm,
            catalog=catalog,
            state=state,
            explicit_rarity=str(it.get("rarity") or ""),
        )
        sp_out = {
            "left": left,
            "right": right,
            "rx": rx,
            "ry": ry,
            "anchor": "center",
            "style": style,
            "tail": False,
            "font_scale": 0.94,
            "row_group": "store_checklist",
        }
        if item_rarity:
            sp_out["item_rarity"] = item_rarity
        specs.append(sp_out)

    if overflow_fold:
        specs.append({
            "left": "其余",
            "right": f"还有{len(valid_entries) - max_slots}种",
            "rx": rx,
            "ry": ry,
            "anchor": "center",
            "style": "muted",
            "tail": False,
            "font_scale": 0.90,
            "row_group": "store_checklist",
        })
    return specs


def _collect_manual_unmodeled_store_items(
    state: Optional[dict],
    *,
    catalog: Optional[dict] = None,
    exclude_ids: Optional[set[int]] = None,
) -> list[dict]:
    """
    收集货架上可买、但刻意未纳入军师 EV 策略求解的角色心愿/特殊自选道具：
    1. 在有效目录（含云端 overlay 与本机视觉学习表）中标为 `cat == "other"` 的可买商品（如岚山生长道具、泠奈汉堡等）；
    2. 消耗非金币专属货币 `currency_tbl` 的可买商品（如汉堡券等，无需预先录表即可防误导）。
    返回按货架顺序去重后的轻量列表 `[{"id": iid, "name": display_name}]`。
    """
    st = state if isinstance(state, dict) else {}
    eff_cat = _get_effective_store_catalog(catalog, st)
    excl = set(exclude_ids or ())
    seen: set[int] = set()
    out: list[dict] = []
    for it in (st.get("store_items") or []):
        if not isinstance(it, dict):
            continue
        try:
            iid = int(it.get("id", 0) or 0)
            num = int(it.get("num", 0) or 0)
            price = int(it.get("price", 0) or 0)
        except (TypeError, ValueError):
            continue
        if iid <= 0 or num <= 0 or bool(it.get("frozen", False)):
            continue
        if iid in excl or iid in seen:
            continue
        meta = eff_cat.get(iid) if isinstance(eff_cat.get(iid), dict) else {}
        is_cat_other = str(meta.get("cat") or "").strip().lower() == "other"
        is_non_gold = _has_non_gold_store_currency_hud(it)
        if not (is_cat_other or is_non_gold):
            continue
        raw_nm = str(meta.get("name") or "").strip()
        if not raw_nm:
            raw_nm = _resolve_store_item_label(iid, price, eff_cat, st)
        nm = clean_store_item_display_name(raw_nm) or f"道具#{iid}"
        if len(nm) > 7 and not re.search(r"#\d+", nm):
            nm = nm[:7]
        seen.add(iid)
        out.append({"id": iid, "name": nm})
    return out


def _build_manual_unmodeled_store_spec(
    manual_items: list[dict],
    *,
    rx: float = 0.5,
    ry: float = 0.918,
) -> Optional[dict]:
    """为未纳算的心愿/特殊自选道具生成 1 枚平静中性灰蓝尾标，避免玩家误以为军师故意建议跳过。"""
    if not manual_items:
        return None
    nm0 = str(manual_items[0].get("name") or "").strip() or "特殊道具"
    cnt = len(manual_items)
    right = f"{nm0}·未纳算" if cnt == 1 else f"{nm0}等{cnt}件·未纳算"
    return {
        "left": "自选",
        "right": right,
        "rx": rx,
        "ry": ry,
        "anchor": "center",
        "style": "unknown",
        "tail": False,
        "font_scale": 0.90,
        "row_group": "store_checklist",
    }


def _build_badges_store(ctx: dict) -> tuple[list[dict], str]:
    """
    进商店（mode='store'）统一输出：
    - 紧凑首步指令顶栏：`商店｜先买① <商品名> · 共N件` / `商店｜先领① <商品名>` / `决赛清仓｜先买① <商品名> · 共N件/X金`；
    - 底部安全留白带（ry=0.918）按购买先后序带 ①②③④ 编号的居中清单贴纸（row_group='store_checklist'），买完/补货后立即重算下一步；
    - 游戏原生已展示「本期商店已补给：X/6 次」横幅与单格「补给」标牌，右上角不再重复绘制状态胶囊。
    """
    if not ctx["show_shop"]:
        return [], ""
    state = ctx["state"]
    last_wk_adv = ctx["last_wk_adv"]
    catalog = ctx["catalog"]
    strategy = ctx.get("strategy")
    is_blz = is_blizzard_chapter(state)
    store_anc = (ctx["anc"].get("store_screen") or {}) if isinstance(ctx.get("anc"), dict) else {}
    checklist_ry = float(store_anc.get("checklist_ry", 0.918))

    blz_specs: list[dict] = []
    blz_summary: dict = {}
    if is_blz:
        tr_shop_a = (ctx["anc"].get("train_screen") or {}).get("shop_badge", {"rx": 0.972, "ry": 0.118})
        blz_specs, blz_summary = _build_blizzard_store_status_specs(
            state,
            catalog=catalog,
            rx=float(tr_shop_a.get("rx", 0.972)),
            ry=float(tr_shop_a.get("ry", 0.118)),
            step_ry=0.044,
        )

    def _finish(
        items: list[dict],
        *,
        final_gold: Optional[int] = None,
        final_cost: Optional[int] = None,
        deferred_shop_label: str = "",
    ) -> tuple[list[dict], str]:
        is_final = (final_gold is not None)
        ordered_items = _order_store_checklist_items(
            items,
            is_final=is_final,
            blz_summary=blz_summary,
        )
        ordered_ids = {
            int(it.get("id", 0) or 0)
            for it in ordered_items
            if isinstance(it, dict) and int(it.get("id", 0) or 0) > 0
        }
        manual_items = _collect_manual_unmodeled_store_items(
            state,
            catalog=catalog,
            exclude_ids=ordered_ids,
        )
        checklist_max_slots = 3 if (manual_items and len(ordered_items) > 3) else 4
        checklist_specs = _build_store_checklist_specs(
            ordered_items,
            rx=0.5,
            ry=checklist_ry,
            max_slots=checklist_max_slots,
            blz_summary=blz_summary,
            catalog=catalog,
            state=state,
        )
        manual_spec = _build_manual_unmodeled_store_spec(
            manual_items,
            rx=0.5,
            ry=checklist_ry,
        )
        if manual_spec is not None:
            checklist_specs.append(manual_spec)
        all_specs = list(blz_specs) + checklist_specs
        first_it = ordered_items[0] if ordered_items else None
        first_nm = clean_store_item_display_name(str((first_it or {}).get("name") or "").strip())
        if len(first_nm) > 7 and not re.search(r"#\d+", first_nm):
            first_nm = first_nm[:7]
        first_kind = str((first_it or {}).get("kind") or "other")
        first_verb = "先领①" if first_kind in ("free", "free_urgent") else "先买①"
        if is_final:
            if ordered_items:
                total_qty = sum(max(1, int(it.get("count", 1) or 1)) for it in ordered_items)
                cost_v = int(final_cost or 0)
                if cost_v > 0:
                    if total_qty > 1:
                        return all_specs, f"决赛清仓｜{first_verb}{first_nm} · 共{total_qty}件/{cost_v}金"
                    return all_specs, f"决赛清仓｜{first_verb}{first_nm} · {cost_v}金"
                if total_qty > 1:
                    return all_specs, f"决赛清仓｜{first_verb}{first_nm} · 共{total_qty}件"
                return all_specs, f"决赛清仓｜{first_verb}{first_nm}"
            if int(final_gold) > 0:
                capped_hint_final = _get_capped_stat_manual_hint(
                    state,
                    catalog=catalog,
                    stat_names=ctx.get("snames"),
                )
                if capped_hint_final:
                    return all_specs, f"决赛清仓｜余{int(final_gold)}金 · {capped_hint_final}"
                return all_specs, f"决赛清仓｜余{int(final_gold)}金 · 可开赛"
            return all_specs, "决赛清仓｜已清完"
        if ordered_items:
            total_qty = sum(max(1, int(it.get("count", 1) or 1)) for it in ordered_items)
            if total_qty > 1:
                return all_specs, f"商店｜{first_verb}{first_nm} · 共{total_qty}件"
            return all_specs, f"商店｜{first_verb}{first_nm}"
        blz_gift_lbl = ""
        if blz_summary.get("has_deferred_gift"):
            raw_blz_b = str(blz_summary.get("deferred_gift_badge") or "商店｜赠礼留刷店前领")
            blz_gift_lbl = raw_blz_b.split("｜", 1)[1].strip() if "｜" in raw_blz_b else raw_blz_b
        empty_store_right = _resolve_empty_shop_right_text(
            state,
            catalog=catalog,
            deferred_label=deferred_shop_label,
            stat_names=ctx.get("snames"),
            blizzard_gift_label=blz_gift_lbl,
            prefer_blizzard_gift=True,
        )
        if empty_store_right == "暂无必买" and manual_items:
            m_nm0 = str(manual_items[0].get("name") or "特殊道具")
            if len(manual_items) == 1:
                empty_store_right = f"{m_nm0}未纳算 · 按需自选"
            else:
                empty_store_right = f"{m_nm0}等{len(manual_items)}件未纳算 · 按需自选"
        return all_specs, f"商店｜{empty_store_right}"

    # 1. 终局决赛清仓（走精确背包求解，只展示当前预算下唯一最优购买组合）
    if _is_final_match_round(state):
        gold_now = int(state.get("gold", 0) or 0)
        plan = _resolve_final_match_clearance_plan(
            state,
            catalog,
            strategy=strategy,
            plan_fn=ctx.get("plan_final_match_shop_clearance_fn"),
        )
        return _finish(
            plan.get("items") or [],
            final_gold=gold_now,
            final_cost=int(plan.get("cost", 0) or 0),
        )

    # 2. 周末进店（严格与 DP recommended_shop_buys 同源）
    if int(state.get("round_type", 1) or 1) == 2 and last_wk_adv:
        rec_buys = _filter_available_rec_buys(last_wk_adv.get("recommended_shop_buys") or [], state)
        price_map = {
            int(it.get("id", 0) or 0): int(it.get("price", 0) or 0)
            for it in (state.get("store_items") or [])
            if int(it.get("num", 0) or 0) > 0 and not bool(it.get("frozen", False))
        }
        wk_items: list[dict] = []
        if rec_buys:
            exp_r_w = int(state.get("exp_round", 0) or 0)
            wk_day_w = int(state.get("weekend_day", 1) or 1)
            is_pre_rf_wk = (
                "刷店前" in str(last_wk_adv.get("hud_free_tip") or "")
                or (is_blz and (wk_day_w == 2 or exp_r_w in (14, 21, 28, 35, 42)))
            )
            restockable_set_w = {
                int(x) for x in (blz_summary.get("restockable_ids") or ()) if x is not None
            }
            can_restock_wk = bool(blz_summary.get("show_restock")) and int(blz_summary.get("restock_total", 0) or 0) < 6
            has_gamble_stamina_wk = any(
                bool(b.get("is_gamble") or catalog.get(int(b.get("id", 0) or 0), {}).get("is_gamble"))
                for b in rec_buys
                if str(b.get("cat") or "") == "stamina"
            )
            seq_items_w: list[dict] = []
            free_b: list[dict] = []
            gamble_b: list[dict] = []
            safe_b: list[dict] = []
            other_b: list[dict] = []
            for b in rec_buys:
                iid = int(b.get("id", 0) or 0)
                cnt = max(1, int(b.get("count", 1) or 1))
                cat = str(b.get("cat") or "")
                meta = catalog.get(iid, {})
                nm = clean_store_item_display_name(str(meta.get("name") or "").strip())
                if not nm and _is_legacy_shira_item_id(iid, state):
                    nm = _resolve_shirakami_item_name(iid, _is_shirakami_free_rec_buy(b, iid, price_map))
                elif not nm and is_blz and 30000 <= iid <= 31999:
                    nm = _resolve_store_item_label(iid, int(price_map.get(iid, 0) or 0), catalog, state)
                if not nm:
                    nm = clean_store_item_display_name(
                        _extract_reason_paren_label(strip_markup_to_clean_text(str(b.get("reason") or "")), "商店好货")
                    )
                unit_p = price_map.get(iid)
                if unit_p is None and b.get("price") is not None:
                    unit_p = int(b.get("price") or 0)
                if unit_p is None and meta.get("orig_price") is not None:
                    unit_p = int(meta.get("orig_price") or 0)
                unit_p = max(0, int(unit_p or 0))
                arashi_flag = bool(b.get("arashiyama_restock_prio"))
                inline_flag = bool(b.get("inline_finish_prio"))
                if cat == "free":
                    is_disc_zero_w = bool(b.get("is_discounted_zero") or (iid in restockable_set_w))
                    entry_f = {
                        "id": iid,
                        "kind": "free" if is_disc_zero_w else ("free_urgent" if is_pre_rf_wk else "free"),
                        "name": nm,
                        "count": cnt,
                        "price": 0,
                        "arashiyama_restock_prio": arashi_flag,
                        "inline_finish_prio": inline_flag,
                        "is_discounted_zero": is_disc_zero_w,
                    }
                    free_b.append(entry_f)
                    seq_items_w.append(entry_f)
                elif cat == "stamina":
                    is_gamb = bool(b.get("is_gamble") or meta.get("is_gamble"))
                    entry_p = {
                        "id": iid,
                        "kind": "gamble_pot" if is_gamb else ("backup_pot" if has_gamble_stamina_wk else "potion"),
                        "name": nm,
                        "count": cnt,
                        "price": unit_p,
                        "arashiyama_restock_prio": arashi_flag,
                        "inline_finish_prio": inline_flag,
                    }
                    if b.get("gamble_work_option"):
                        entry_p["gamble_work_option"] = True
                        entry_p["after_arashi_drain"] = bool(b.get("after_arashi_drain"))
                        entry_p["max_gamble_bottles"] = max(1, int(b.get("max_gamble_bottles", 1) or 1))
                    (gamble_b if is_gamb else safe_b).append(entry_p)
                    seq_items_w.append(entry_p)
                elif cat == "gold_arb":
                    entry_o = {
                        "id": iid,
                        "kind": "gold_arb",
                        "name": nm,
                        "count": cnt,
                        "price": unit_p,
                        "arashiyama_restock_prio": arashi_flag,
                        "inline_finish_prio": inline_flag,
                    }
                    other_b.append(entry_o)
                    seq_items_w.append(entry_o)
                elif cat == "special":
                    entry_o = {
                        "id": iid,
                        "kind": "special",
                        "name": nm,
                        "count": cnt,
                        "price": unit_p,
                        "arashiyama_restock_prio": arashi_flag,
                        "inline_finish_prio": inline_flag,
                    }
                    other_b.append(entry_o)
                    seq_items_w.append(entry_o)
                else:
                    entry_o = {
                        "id": iid,
                        "kind": "other",
                        "name": nm,
                        "count": cnt,
                        "price": unit_p,
                        "arashiyama_restock_prio": arashi_flag,
                        "inline_finish_prio": inline_flag,
                    }
                    other_b.append(entry_o)
                    seq_items_w.append(entry_o)

            has_arashi_order_wk = (
                any(bool(it.get("arashiyama_restock_prio")) or bool(it.get("inline_finish_prio")) for it in seq_items_w)
                or (
                    can_restock_wk
                    and any(
                        int(it.get("id", 0) or 0) in restockable_set_w
                        for it in seq_items_w
                    )
                )
            )
            if has_arashi_order_wk:
                wk_items = seq_items_w
            else:
                wk_items = free_b + gamble_b + safe_b + other_b
        else:
            fu_w, f_names_w = _extract_free_tip_names(last_wk_adv.get("hud_free_tip") or "")
            for fn in f_names_w:
                wk_items.append({"kind": "free_urgent" if fu_w else "free", "name": fn, "count": 1, "price": 0})
            shop_t = strip_markup_to_clean_text(last_wk_adv.get("hud_shop_tip") or "")
            if shop_t:
                wk_items.extend(_parse_shop_badge_text_to_items(shop_t, state, catalog))
        defer_lbl_wk = _detect_weekend_deferred_shop_label(last_wk_adv) if not wk_items else ""
        return _finish(wk_items, deferred_shop_label=defer_lbl_wk)

    # 3. 普通比赛日进店（与 match_ready 同源，屏蔽体力药与自然回合倒计时 Buff）
    if int(state.get("round_type", 1) or 1) == 3:
        match_items: list[dict] = []
        seen_names: set[str] = set()
        restockable_set_m = {
            int(x) for x in (blz_summary.get("restockable_ids") or ()) if x is not None
        }
        for it in (state.get("store_items") or []):
            iid_m = int(it.get("id", 0) or 0)
            inum_m = int(it.get("num", 0) or 0)
            iprice_m = int(it.get("price", 0) or 0)
            if (
                inum_m > 0
                and not bool(it.get("frozen", False))
                and iprice_m == 0
                and _is_recommended_free_item_for_hud(it, state, catalog)
                and not _is_blizzard_deferred_free_gift_for_hud(it, state, catalog)
            ):
                nm_fm = _resolve_store_item_label(iid_m, iprice_m, catalog, state)
                if nm_fm not in seen_names:
                    seen_names.add(nm_fm)
                    is_disc_zero_m = bool(
                        (iid_m in restockable_set_m)
                        or int(it.get("orig_price", 0) or 0) > 0
                        or int((catalog.get(iid_m) or {}).get("orig_price", 0) or 0) > 0
                    )
                    match_items.append({
                        "id": iid_m,
                        "kind": "free",
                        "name": nm_fm,
                        "count": 1,
                        "price": 0,
                        "is_discounted_zero": is_disc_zero_m,
                    })
        explicit_badge_fn = ctx.get("explicit_shop_badge_fn")
        explicit_items_fn = ctx.get("explicit_shop_items_fn")
        items_fn = ctx.get("extract_weekday_shop_items_fn")
        if explicit_items_fn or (items_fn and not explicit_badge_fn):
            raw_m = _call_with_optional_strategy(items_fn, state, [], strategy=strategy) or []
            cash_unlock_m: list[dict] = []
            paid_m: list[dict] = []
            for x in raw_m:
                k = str(x.get("kind") or "")
                if k == "free_urgent" and x.get("cash_unlock"):
                    cash_unlock_m.append(x)
                    continue
                if k in ("free", "free_urgent", "passive_pot", "gamble_pot", "potion", "restock_pot", "buff"):
                    continue
                nm_x = clean_store_item_display_name(str(x.get("name") or ""))
                if nm_x and nm_x not in seen_names:
                    seen_names.add(nm_x)
                    paid_m.append(x)
            if paid_m and cash_unlock_m:
                for cu in reversed(cash_unlock_m):
                    nm_cu = clean_store_item_display_name(str(cu.get("name") or ""))
                    if nm_cu and nm_cu not in seen_names:
                        seen_names.add(nm_cu)
                        match_items.insert(0, cu)
            match_items.extend(paid_m)
        else:
            extra_parts = _collect_match_day_shop_parts(
                state,
                catalog,
                ctx.get("extract_weekday_shop_badge_fn"),
                [],
                strategy=strategy,
            )
            for ep in extra_parts:
                for pi in _parse_shop_badge_text_to_items(ep, state, catalog):
                    if pi["name"] not in seen_names:
                        seen_names.add(pi["name"])
                        match_items.append(pi)
        return _finish(match_items)

    # 4. 平日进店（优先结构化单一真值；若单测显式传自定义 badge 桩则兼容解析）
    scored = ctx["last_turn_scored"] or []
    explicit_items_fn = ctx.get("explicit_shop_items_fn")
    explicit_badge_fn = ctx.get("explicit_shop_badge_fn")
    explicit_tip_fn = ctx.get("explicit_shop_tip_fn")
    items_fn = ctx.get("extract_weekday_shop_items_fn")
    badge_fn = ctx.get("extract_weekday_shop_badge_fn")
    tip_fn = ctx.get("format_weekday_shop_tip_fn")

    wd_items: list[dict] = []
    used_structured = False
    if explicit_items_fn or (items_fn and not explicit_badge_fn and not explicit_tip_fn):
        res_items = _call_with_optional_strategy(items_fn, state, scored, strategy=strategy)
        if isinstance(res_items, list):
            wd_items = list(res_items)
            used_structured = True

    if not wd_items and not used_structured and badge_fn:
        badge_s = _call_with_optional_strategy(badge_fn, state, scored, strategy=strategy) or ""
        if badge_s:
            wd_items = _parse_shop_badge_text_to_items(badge_s, state, catalog)

    if not wd_items and (explicit_tip_fn or (not used_structured and tip_fn)):
        shop_tip_s = (
            tip_fn(
                state,
                best_ev=(scored[0]["score"] if scored else None),
                strategy=strategy,
                scored_cmds=scored,
            )
            if callable(tip_fn)
            else ""
        )
        if shop_tip_s:
            raw_segs = [seg.strip() for seg in re.split(r"\s*\|\s*", shop_tip_s) if seg.strip()]
            buy_segs = [
                strip_markup_to_clean_text(seg)
                for seg in raw_segs
                if (
                    re.search(r"(?<!\d)0金", seg)
                    or any(k in seg for k in ("买", "囤药", "商店【"))
                )
                and not seg.lstrip("💡 ").startswith(("✨Buff", "📅", "⏳", "🚫", "🏮", "❄️", "♨️", "🏁", "🏆"))
            ]
            buy_segs = [s for s in buy_segs if s]
            if buy_segs:
                wd_items = _parse_shop_badge_text_to_items(" · ".join(buy_segs), state, catalog)

    return _finish(wd_items)


def _build_badges_blizzard_material_select(ctx: dict) -> tuple[list[dict], str]:
    """雪原野上出行「今日出行可额外获得建筑材料」三选一（球场23 / 餐车22 / 营舍21）贴身角标。"""
    state = ctx["state"]
    strategy = ctx.get("strategy")
    anc = ctx["anc"]
    show_sec = ctx["show_sec"]
    wk = ctx.get("last_wk_adv")

    eval_fn = get_registered_hud_callback("evaluate_blizzard_activity_material_choices_fn")
    choices = call_with_optional_strategy(eval_fn, state, strategy=strategy) if callable(eval_fn) else []
    specs: list[dict] = []

    mat_opts = anc.get("blizzard_material_select_screen", {}).get("options", {})
    if not mat_opts:
        mat_opts = {
            "23": {"rx": 0.194, "ry": 0.205},
            "22": {"rx": 0.500, "ry": 0.205},
            "21": {"rx": 0.806, "ry": 0.205},
        }

    if choices:
        for idx, item in enumerate(choices[: (3 if show_sec else 1)]):
            mk = str(item.get("mat_id") or "")
            mc = mat_opts.get(mk)
            if not mc:
                continue
            ev_v = float(item.get("ev", 0.0) or 0.0)
            bname = str(item.get("name") or "")
            shint = str(item.get("short_hint") or "")
            if idx == 0:
                specs.append({
                    "left": f"★ EV {ev_v:.0f}",
                    "right": f"首选{bname}·{shint}" if shint else f"首选{bname}",
                    "rx": mc["rx"],
                    "ry": mc["ry"],
                    "anchor": "bottom_center",
                    "style": "best",
                    "tail": True,
                })
            elif show_sec:
                specs.append({
                    "left": f"EV {ev_v:.0f}",
                    "right": f"{bname}·{shint}" if shint else bname,
                    "rx": mc["rx"],
                    "ry": mc["ry"],
                    "anchor": "bottom_center",
                    "style": "second",
                    "tail": True,
                })

    if isinstance(wk, dict) and wk:
        trough = _format_weekend_trough(wk, catalog=ctx["catalog"], state=state)
    elif choices:
        top = choices[0]
        trough = f"野上出行建材 ▶ ★ 首选{top['name']}(+{top['cnt']}) · EV {float(top['ev']):.0f}"
    else:
        trough = ""
    return specs, trough


MODE_BADGE_BUILDERS: dict[str, Callable[[dict], tuple[list[dict], str]]] = {
    "hidden": _build_badges_empty,
    "initactor": _build_badges_empty,
    "ycjm01": _build_badges_ycjm01,
    "ycjm02": _build_badges_ycjm02,
    "story_choice": _build_badges_story_choice,
    "weekend_main": _build_badges_weekend_main,
    "weekend_map": _build_badges_weekend_map,
    "weekend_gashapon": _build_badges_weekend_gashapon,
    "weekend_minigame": _build_badges_weekend_minigame,
    "weekend_park": _build_badges_weekend_park,
    "weekend_restaurant": _build_badges_weekend_restaurant,
    "blizzard_material_select": _build_badges_blizzard_material_select,
    "skill_choice": _build_badges_skill_choice,
    "match_ready": _build_badges_match_ready,
    "store": _build_badges_store,
}


_EXPERIMENTAL_WARN_MODES = frozenset({
    "ycjm01",
    "ycjm02",
    "story_choice",
    "weekend_main",
    "weekend_map",
    "weekend_gashapon",
    "weekend_minigame",
    "weekend_park",
    "weekend_restaurant",
    "blizzard_material_select",
    "store",
})


def get_experimental_strategy_label(strategy: Optional[dict]) -> str:
    """零外部依赖判断策略是否为实验版流派；若是返回短名称（如「扭蛋流」），否则返回空串。自定义策略恒返回空串。"""
    if not isinstance(strategy, dict):
        return ""
    key = str(strategy.get("_strategy_key") or "").strip().lower()
    if strategy.get("_is_custom") or key.startswith("custom:"):
        return ""
    explicit_exp = strategy.get("experimental")
    if explicit_exp is False:
        return ""
    arch = str(strategy.get("archetype") or "").strip().lower()
    sname = str(strategy.get("name") or "")
    if key == "gacha_flow" or arch == "gacha" or "扭蛋" in sname or "Gacha" in sname:
        return "扭蛋流"
    if key == "minigame_flow" or arch == "minigame" or "小游戏" in sname or "Minigame" in sname:
        return "小游戏流"
    if explicit_exp is True:
        return sname.split("(")[0].strip() or "实验流派"
    return ""


def build_badges_for_mode(
    mode: str,
    state: dict,
    *,
    hud_config: Optional[dict] = None,
    anchors: Optional[dict] = None,
    strategy: Optional[dict] = None,
    last_turn_scored: Optional[list] = None,
    last_wk_adv: Optional[dict] = None,
    last_story_adv: Optional[dict] = None,
    last_skill_evals: Optional[list] = None,
    stat_names: Optional[dict] = None,
    store_item_catalog: Optional[dict] = None,
    extract_weekday_shop_badge_fn: Optional[Callable] = None,
    extract_weekday_shop_items_fn: Optional[Callable] = None,
    plan_final_match_shop_clearance_fn: Optional[Callable] = None,
    format_weekday_hud_tips_fn: Optional[Callable] = None,
    format_weekday_shop_tip_fn: Optional[Callable] = None,
    get_whistle_step_fn: Optional[Callable] = None,
    check_lineup_and_equip_synergy_fn: Optional[Callable] = None,
    get_char_role_tags_fn: Optional[Callable] = None,
) -> tuple[list[dict], str]:
    """
    纯函数：根据当前视图模式与 hud_config 开关通过 MODE_BADGE_BUILDERS 返回风格 B (badge_specs, trough_markup_override)。
    """
    builder = MODE_BADGE_BUILDERS.get(mode)
    if builder is None:
        return [], ""

    ctx = {
        "state": state,
        "hud_config": hud_config,
        "anc": anchors or DEFAULT_HUD_ANCHORS,
        "strategy": strategy,
        "last_turn_scored": last_turn_scored,
        "last_wk_adv": last_wk_adv,
        "last_story_adv": last_story_adv,
        "last_skill_evals": last_skill_evals,
        "snames": stat_names or get_registered_hud_callback("stat_names") or DEFAULT_STAT_NAMES,
        "catalog": _get_effective_store_catalog(
            store_item_catalog if store_item_catalog is not None else get_registered_hud_callback("store_item_catalog"),
            state,
        ),
        "explicit_shop_badge_fn": extract_weekday_shop_badge_fn,
        "explicit_shop_items_fn": extract_weekday_shop_items_fn,
        "explicit_shop_tip_fn": format_weekday_shop_tip_fn,
        "extract_weekday_shop_badge_fn": extract_weekday_shop_badge_fn or get_registered_hud_callback("extract_weekday_shop_badge_fn"),
        "extract_weekday_shop_items_fn": extract_weekday_shop_items_fn or get_registered_hud_callback("extract_weekday_shop_items_fn"),
        "plan_final_match_shop_clearance_fn": plan_final_match_shop_clearance_fn or get_registered_hud_callback("plan_final_match_shop_clearance_fn"),
        "format_weekday_hud_tips_fn": format_weekday_hud_tips_fn or get_registered_hud_callback("format_weekday_hud_tips_fn"),
        "format_weekday_shop_tip_fn": format_weekday_shop_tip_fn or get_registered_hud_callback("format_weekday_shop_tip_fn"),
        "get_whistle_step_fn": get_whistle_step_fn or get_registered_hud_callback("get_whistle_step_fn"),
        "check_lineup_and_equip_synergy_fn": check_lineup_and_equip_synergy_fn or get_registered_hud_callback("check_lineup_and_equip_synergy_fn"),
        "get_char_role_tags_fn": get_char_role_tags_fn or get_registered_hud_callback("get_char_role_tags_fn") or (lambda _cid: {"通用"}),
        "show_train": _is_rec_enabled(hud_config, "train"),
        "show_story": _is_rec_enabled(hud_config, "story"),
        "show_weekend": _is_rec_enabled(hud_config, "weekend"),
        "show_shop": _is_rec_enabled(hud_config, "shop"),
        "show_skill": _is_rec_enabled(hud_config, "skill"),
        "show_sec": _is_rec_enabled(hud_config, "secondary"),
    }

    specs, trough_line = builder(ctx)
    active_cid = extract_active_char_id(state)
    if active_cid is not None:
        for sp in specs:
            sp.setdefault("char_id", active_cid)
    return specs, trough_line


# =====================================================================
# 点击「训练 / 周六加训 / 返回」热区瞬移预判状态机（双端共享纯逻辑）
# =====================================================================

# 实测游戏点击「训练」进入 6 选 1 (ycjm02) 仅产生 3,958 字节日志（< 4,096B 写缓冲），
# 玩家静止思考期间日志不会自动刷盘；因此默认不启用短超时硬回退（None），
# 改由「日志确认 / 日志偏离 / 点击返回热区 / 回合切换」精确收口，彻底杜绝 6 选 1 角标在选项左面↔上面来回跳动。
PREDICT_YCJM02_TIMEOUT_SEC: Optional[float] = None


def build_predictive_state_token(state: Optional[dict]) -> Optional[tuple]:
    """提取当前育成回合令牌，防止跨回合残留上一回合的视图预判态。"""
    if not isinstance(state, dict):
        return None
    return (
        int(state.get("exp_round", 0) or 0),
        int(state.get("round", 0) or 0),
        int(state.get("round_type", 1) or 1),
    )


def hit_test_train_entry_click(
    mode: str,
    state: Optional[dict],
    game_rect: Optional[tuple[int, int, int, int]],
    px: int,
    py: int,
    anchors: Optional[dict] = None,
) -> bool:
    """
    判断屏幕坐标 (px, py) 是否落在可直通二级训练面板 (ycjm02) 的入口按钮热区内：
    - 平日一级主界面 (ycjm01)：右下「训练」主按钮（严格避开上方休息按钮 ry=0.648）；
    - 周六可加训主界面 (weekend_main 且 state.weekend_train 为真)：右中「加训」按钮（严格避开下方外出按钮）。
    全部基于 compute_game_content_box(game_rect) 16:9 有效内容盒归一化换算，兼容 21:9 / 16:10 / 4:3。
    """
    if not game_rect or not isinstance(state, dict):
        return False
    if state.get("train_anim_lock") or state.get("store_open") or state.get("in_story_choice"):
        return False
    content_rect = compute_game_content_box(game_rect) or game_rect
    gx, gy, gw, gh = content_rect
    if gw <= 0 or gh <= 0:
        return False
    nrx = (float(px) - float(gx)) / float(gw)
    nry = (float(py) - float(gy)) / float(gh)
    if not (0.0 <= nrx <= 1.0 and 0.0 <= nry <= 1.0):
        return False

    anc = anchors or DEFAULT_HUD_ANCHORS
    if mode == "ycjm01":
        tr_btn = (anc.get("main_screen") or {}).get("train_entry") or {
            "rx": 0.840,
            "ry": 0.868,
            "top_edge_ry": 0.790,
        }
        tr_rx = float(tr_btn.get("rx", 0.840))
        tr_ry = float(tr_btn.get("ry", 0.868))
        top_ry = float(tr_btn.get("top_edge_ry", 0.790))
        x_min = max(0.730, tr_rx - 0.105)
        x_max = min(0.968, tr_rx + 0.125)
        y_min = max(0.788, top_ry)
        y_max = min(0.960, tr_ry + 0.088)
        return (x_min <= nrx <= x_max) and (y_min <= nry <= y_max)

    if mode == "weekend_main" and bool(state.get("weekend_train")):
        wm = anc.get("weekend_map") or {}
        sat_btn = wm.get("sat_train_btn") or {"rx": 0.860, "ry": 0.665}
        srx = float(sat_btn.get("rx", 0.860))
        sry = float(sat_btn.get("ry", 0.665))
        x_min = max(0.760, srx - 0.090)
        x_max = min(0.968, srx + 0.100)
        y_min = max(0.595, sry - 0.055)
        y_max = min(0.735, sry + 0.055)
        return (x_min <= nrx <= x_max) and (y_min <= nry <= y_max)

    return False


def hit_test_train_back_click(
    mode: str,
    state: Optional[dict],
    game_rect: Optional[tuple[int, int, int, int]],
    px: int,
    py: int,
    anchors: Optional[dict] = None,
) -> bool:
    """
    判断屏幕坐标 (px, py) 是否落在 6 选 1 训练界面 (ycjm02) 右上角「返回」按钮热区内，
    用于点击返回瞬间立刻取消未落盘的 ycjm02 预判或零延迟预切回一级主界面。
    """
    if mode != "ycjm02" or not game_rect or not isinstance(state, dict):
        return False
    if state.get("train_anim_lock") or state.get("store_open") or state.get("in_story_choice"):
        return False
    content_rect = compute_game_content_box(game_rect) or game_rect
    gx, gy, gw, gh = content_rect
    if gw <= 0 or gh <= 0:
        return False
    nrx = (float(px) - float(gx)) / float(gw)
    nry = (float(py) - float(gy)) / float(gh)
    if not (0.0 <= nrx <= 1.0 and 0.0 <= nry <= 1.0):
        return False

    anc = anchors or DEFAULT_HUD_ANCHORS
    back_btn = (anc.get("train_screen") or {}).get("back_btn") or {"rx": 0.950, "ry": 0.045}
    brx = float(back_btn.get("rx", 0.950))
    bry = float(back_btn.get("ry", 0.045))
    x_min = max(0.895, brx - 0.055)
    x_max = min(0.995, brx + 0.045)
    y_min = max(0.008, bry - 0.035)
    y_max = min(0.095, bry + 0.048)
    return (x_min <= nrx <= x_max) and (y_min <= nry <= y_max)


def hit_test_weekend_outing_entry_click(
    mode: str,
    state: Optional[dict],
    game_rect: Optional[tuple[int, int, int, int]],
    px: int,
    py: int,
    anchors: Optional[dict] = None,
) -> bool:
    """
    判断屏幕坐标 (px, py) 是否落在周末一级主界面 (weekend_main) 右下「外出」按钮热区内，
    用于带百目鬼周六点「外出」展开 4 栋建筑大地图（游戏零日志）时零延迟预切至 weekend_map。
    """
    if mode != "weekend_main" or not game_rect or not isinstance(state, dict):
        return False
    # 雪原剧本已 100% 日志驱动进出大地图（[UIGuidePanelConf] 公园 / PostBGMEvent），禁用无超时点击预切以防瞬态界面误锁
    if is_blizzard_chapter(state):
        return False
    if state.get("train_anim_lock") or state.get("store_open") or state.get("in_story_choice"):
        return False
    content_rect = compute_game_content_box(game_rect) or game_rect
    gx, gy, gw, gh = content_rect
    if gw <= 0 or gh <= 0:
        return False
    nrx = (float(px) - float(gx)) / float(gw)
    nry = (float(py) - float(gy)) / float(gh)
    if not (0.0 <= nrx <= 1.0 and 0.0 <= nry <= 1.0):
        return False

    anc = anchors or DEFAULT_HUD_ANCHORS
    ent_btn = (anc.get("weekend_map") or {}).get("entry_btn") or {
        "rx": 0.837,
        "ry": 0.856,
        "top_edge_ry": 0.790,
    }
    erx = float(ent_btn.get("rx", 0.837))
    ery = float(ent_btn.get("ry", 0.856))
    top_ry = float(ent_btn.get("top_edge_ry", 0.790))
    x_min = max(0.730, erx - 0.105)
    x_max = min(0.968, erx + 0.125)
    y_min = max(0.775, top_ry - 0.005)
    y_max = min(0.960, ery + 0.090)
    return (x_min <= nrx <= x_max) and (y_min <= nry <= y_max)


def hit_test_weekend_back_click(
    mode: str,
    state: Optional[dict],
    game_rect: Optional[tuple[int, int, int, int]],
    px: int,
    py: int,
    anchors: Optional[dict] = None,
) -> bool:
    """
    判断屏幕坐标 (px, py) 是否落在周末外出子界面 (weekend_park / weekend_restaurant)
    或带百目鬼周六大地图 (weekend_map + weekend_train) 右上角「返回」按钮热区内，
    用于游戏返回不打日志时瞬间退回上一层（公园/餐厅 -> weekend_map；周六大地图 -> weekend_main）。
    """
    if not game_rect or not isinstance(state, dict):
        return False
    if mode not in ("weekend_park", "weekend_restaurant") and not (
        mode == "weekend_map" and (bool(state.get("weekend_train")) or bool(state.get("weekday_outing")))
    ):
        return False
    if state.get("train_anim_lock") or state.get("store_open") or state.get("in_story_choice"):
        return False
    if _is_travel_confirm_popup_open(state):
        return False
    content_rect = compute_game_content_box(game_rect) or game_rect
    gx, gy, gw, gh = content_rect
    if gw <= 0 or gh <= 0:
        return False
    nrx = (float(px) - float(gx)) / float(gw)
    nry = (float(py) - float(gy)) / float(gh)
    if not (0.0 <= nrx <= 1.0 and 0.0 <= nry <= 1.0):
        return False

    anc = anchors or DEFAULT_HUD_ANCHORS
    back_btn = (anc.get("train_screen") or {}).get("back_btn") or {"rx": 0.950, "ry": 0.045}
    brx = float(back_btn.get("rx", 0.950))
    bry = float(back_btn.get("ry", 0.045))
    x_min = max(0.895, brx - 0.055)
    x_max = min(0.995, brx + 0.045)
    y_min = max(0.008, bry - 0.035)
    y_max = min(0.095, bry + 0.048)
    return (x_min <= nrx <= x_max) and (y_min <= nry <= y_max)


class PredictiveViewState:
    """
    点击入口/返回热区后的瞬移预判状态机（双端共享）：
    - 玩家在 ycjm01 / 周六加训 weekend_main 点击「训练」瞬间立刻将显示模式预切为 ycjm02；
    - 玩家在 ycjm02 点击右上角「返回」瞬间取消预判或预切回 ycjm01 / weekend_main；
    - 日志真实确认到达目标视图时无缝接管（零重绘闪烁）；
    - 若日志切去了其他真实界面（过场/商店/剧情/选技能等）或跨回合令牌变化，立刻废除预判、100% 听从真实状态；
    - 默认 timeout_sec=None（不因 4KB 日志缓冲未落盘而 600ms 误回退）；若显式指定正数超时则按超时兜底回退。
    """

    def __init__(self, timeout_sec: Optional[float] = PREDICT_YCJM02_TIMEOUT_SEC):
        self.timeout_sec: Optional[float] = (
            max(0.1, float(timeout_sec)) if timeout_sec is not None else None
        )
        self.from_mode: Optional[str] = None
        self.target_mode: Optional[str] = None
        self.deadline: Optional[float] = None
        self.arm_token: Optional[tuple] = None

    def arm(
        self,
        from_mode: str,
        target_mode: str = "ycjm02",
        now: Optional[float] = None,
        token: Optional[tuple] = None,
    ) -> None:
        self.from_mode = str(from_mode)
        self.target_mode = str(target_mode)
        self.arm_token = token
        if self.timeout_sec is not None:
            ts = time.monotonic() if now is None else float(now)
            self.deadline = ts + self.timeout_sec
        else:
            self.deadline = None

    def clear(self) -> None:
        self.from_mode = None
        self.target_mode = None
        self.deadline = None
        self.arm_token = None

    def is_active(self, now: Optional[float] = None) -> bool:
        if not self.target_mode:
            return False
        if self.deadline is None:
            return True
        ts = time.monotonic() if now is None else float(now)
        return ts < self.deadline

    def resolve(
        self,
        real_mode: str,
        now: Optional[float] = None,
        token: Optional[tuple] = None,
    ) -> str:
        """结合真实日志视图模式解析当前应展示的有效模式，并在确认/偏离/跨回合/超时时自动清理预判态。"""
        if not self.target_mode:
            return real_mode
        if self.arm_token is not None and token is not None and token != self.arm_token:
            # 跨回合/切换新状态，废除旧预判
            self.clear()
            return real_mode
        if real_mode == self.target_mode:
            # 真实日志已确认到达目标视图，无缝接管
            self.clear()
            return real_mode
        if real_mode != self.from_mode:
            # 真实日志跳去了其他视图（如过场/商店/剧情），立刻取消预判
            self.clear()
            return real_mode
        if self.deadline is not None:
            ts = time.monotonic() if now is None else float(now)
            if ts >= self.deadline:
                # 超时未被日志确认，自动回退回真实视图
                self.clear()
                return real_mode
        return self.target_mode


# ── 跨端游戏内「实时跟拍 HUD 胶囊」状态共享与角标构造器 ──

_LIVE_SCAN_HUD_CACHE: dict[str, tuple[int, int, Optional[dict]]] = {}


def get_live_scan_hud_state_path() -> str:
    """返回跨进程/跨入口共享的游戏内跟拍 HUD 状态文件路径（纯本地只读状态文件，兼容冻结态与源码态）。"""
    return os.path.join(storage_io.get_base_dir(), "data", "live_scan_hud_state.json")


def publish_live_scan_hud_state(
    state: dict,
    *,
    ttl_sec: Optional[float] = None,
    path: Optional[str] = None,
) -> None:
    """原子发布实时跟拍状态供游戏内原生穿透 HUD（Windows / Linux）消费。"""
    target = path or get_live_scan_hud_state_path()
    now = time.time()
    active = bool(state.get("active"))
    phase = str(state.get("phase_state") or ("scanning" if active else "idle"))
    if ttl_sec is None:
        ttl = 8.0 if active else (3.2 if phase == "done" else 1.8)
    else:
        ttl = max(0.0, float(ttl_sec))
    payload = dict(state)
    payload["updated_at"] = round(now, 3)
    payload["expires_at"] = round(now + ttl, 3)
    try:
        storage_io.atomic_write_json(target, payload, indent=None, ensure_ascii=False)
    except Exception:
        pass


def clear_live_scan_hud_state(path: Optional[str] = None) -> None:
    """立即清除游戏内跟拍 HUD 胶囊状态。"""
    target = path or get_live_scan_hud_state_path()
    try:
        with storage_io.path_lock(target):
            if os.path.exists(target):
                os.remove(target)
    except Exception:
        pass
    _LIVE_SCAN_HUD_CACHE.pop(target, None)


def read_active_live_scan_hud_state(
    now: Optional[float] = None,
    path: Optional[str] = None,
) -> Optional[dict]:
    """轻量读取当前仍处于有效期内的实时跟拍状态（过期或不存在返回 None）。"""
    target = path or get_live_scan_hud_state_path()
    ts = time.time() if now is None else float(now)
    try:
        st = os.stat(target)
    except OSError:
        _LIVE_SCAN_HUD_CACHE.pop(target, None)
        return None
    cached = _LIVE_SCAN_HUD_CACHE.get(target)
    data: Optional[dict]
    if cached is not None and cached[0] == st.st_mtime_ns and cached[1] == st.st_size:
        data = cached[2]
    else:
        try:
            with storage_io.path_lock(target):
                with open(target, "r", encoding="utf-8") as f:
                    raw = json.load(f)
            data = raw if isinstance(raw, dict) else None
        except Exception:
            data = None
        _LIVE_SCAN_HUD_CACHE[target] = (st.st_mtime_ns, st.st_size, data)
    if not isinstance(data, dict):
        return None
    expires_at = float(data.get("expires_at") or 0.0)
    if expires_at <= 0.0 or ts > expires_at:
        return None
    phase = str(data.get("phase_state") or "")
    if not data.get("active") and phase not in ("done", "warn"):
        return None
    return data


def _format_live_scan_three_lights_markup(three_lights: dict) -> str:
    if not isinstance(three_lights, dict):
        return ""
    parts: list[str] = []
    for key, label in (("own", "我"), ("friend", "友"), ("guild", "协")):
        info = three_lights.get(key)
        if not isinstance(info, dict):
            continue
        light = str(info.get("light") or "gray")
        cnt = int(info.get("count") or 0)
        if light == "green":
            parts.append(f"<span foreground='#0f766e' weight='bold'>{label}✓{cnt}</span>")
        elif info.get("continuity_broken") or info.get("mixed_order_detected"):
            parts.append(f"<span foreground='#be123c' weight='bold'>{label}!</span>")
        elif cnt > 0:
            parts.append(f"<span foreground='#1d4ed8' weight='bold'>{label}●{cnt}</span>")
        else:
            parts.append(f"<span foreground='#94a3b8'>{label}○</span>")
    return " ".join(parts)


def build_live_scan_badge_specs(scan_state: Optional[dict]) -> list[dict]:
    """
    将实时跟拍状态（笔记彩+红 / 器材库 SSR）构造成 1 枚悬浮于游戏窗口顶部居中的穿透角标，
    Windows `Win32BadgePool` 与 Linux `FloatingHUD` 共用同一份规格，让玩家滑动时全程心里有数。
    """
    if not isinstance(scan_state, dict):
        return []
    kind = str(scan_state.get("kind") or "note").strip().lower()
    active = bool(scan_state.get("active"))
    phase = str(scan_state.get("phase_state") or ("scanning" if active else "done"))

    if kind in ("rainbow_capture", "roster_detail"):
        # 被动后台自动同步（出彩自动入库、词条补全、球员详情补全、分解丢弃/撤回）一律静默执行，
        # 不在游戏内弹 HUD 刷存在感；仅用户主动开启的跟拍（note / equip / roster）显示实时进度胶囊。
        return []

    if kind == "roster":
        cnt = int(scan_state.get("card_count") or 0)
        in_team = int(scan_state.get("in_team_count") or 0)
        tier = str(scan_state.get("cutoff_tier") or "SS")
        min_sc = int(scan_state.get("min_score") or 9000)
        reached = bool(scan_state.get("cutoff_reached") or scan_state.get("bottom_reached"))
        mixed = bool(scan_state.get("mixed_order_detected") or scan_state.get("filter_active"))
        broken = bool(scan_state.get("continuity_broken"))
        if phase == "done":
            style = "shop"
            left = "球员完工"
            right = (
                f"<span foreground='#0f766e' weight='bold'>✓ 已自动入库</span>  "
                f"<b>{cnt} 张</b>（编队 {in_team}）"
            )
        elif phase == "committing":
            style = "shop"
            left = "正在入库"
            right = f"<b>已收 {cnt} 张</b>  <span foreground='#0f766e'>正在核销并同步总览…</span>"
        elif phase == "waiting":
            style = "unknown"
            left = "跟拍球员"
            right = f"<span foreground='#435370'>请切回游戏打开「注册球员」，慢滑至低于 {html.escape(tier)}({min_sc}) 自动停</span>"
        elif mixed:
            style = "warn"
            left = "注意筛选"
            right = "<span foreground='#b45309'>请关「筛选 OFF」并保持「降序」，当前仅安全增量</span>"
        elif broken:
            style = "warn"
            left = "滑太快啦"
            right = f"<b>已收 {cnt} 张</b>  <span foreground='#b45309'>略微回滑慢滚即可完整核销</span>"
        elif cnt == 0:
            style = "second"
            left = "跟拍球员"
            right = f"<span foreground='#435370'>已开启跟拍 · 慢滑至低于 {html.escape(tier)}({min_sc}) 自动停</span>"
        else:
            style = "shop" if reached else "second"
            left = f"已达{tier}" if reached else "跟拍球员"
            tip = "正在核销入库…" if reached else f"编队置顶豁免 · 滑至低于 {tier}({min_sc}) 自动停"
            right = f"<b>已收 {cnt} 张</b>  <span foreground='#6c7d9c'>{html.escape(tip)}</span>"
        return [{
            "rx": 0.500,
            "ry": 0.056,
            "anchor": "center",
            "style": style,
            "left": left,
            "right": right,
            "live_scan": True,
        }]

    if kind == "equip":
        ssr_cnt = int(scan_state.get("ssr_count") or 0)
        new_cnt = int(scan_state.get("new_count") or 0)
        reached = bool(scan_state.get("reached_sr_boundary"))
        if phase == "done":
            style = "shop"
            left = "器材完工"
            new_s = f" (+{new_cnt}新)" if new_cnt > 0 else ""
            right = (
                f"<span foreground='#0f766e' weight='bold'>已自动入库!</span>  "
                f"<b>SSR {ssr_cnt} 张{html.escape(new_s)}</b>"
            )
        elif phase == "waiting":
            style = "unknown"
            left = "跟拍器材"
            right = "<span foreground='#435370'>请切回游戏打开器材库，露出 SR 紫框自动停</span>"
        else:
            style = "shop" if reached else "second"
            left = "已到SR" if reached else "跟拍器材"
            new_s = f" <span foreground='#0f766e' weight='bold'>+{new_cnt}新</span>" if new_cnt > 0 else ""
            tip = "正在核销入库…" if reached else "慢滑至露出 SR 紫框自动停"
            right = f"<b>SSR {ssr_cnt} 张</b>{new_s}  <span foreground='#6c7d9c'>{html.escape(tip)}</span>"
        return [{
            "rx": 0.500,
            "ry": 0.056,
            "anchor": "center",
            "style": style,
            "left": left,
            "right": right,
            "live_scan": True,
        }]

    # 笔记跟拍（按用户选择的品阶下限 min_rank: 7=仅彩 / 6=彩+红 / 5=彩+红+金）
    rainbow = int(scan_state.get("rainbow_count") or 0)
    red = int(scan_state.get("red_count") or 0)
    gold = int(scan_state.get("gold_count") or 0)
    min_rank = int(scan_state.get("min_rank") or 6)
    if min_rank not in (5, 6, 7):
        min_rank = 6
    total = int(scan_state.get("total_cards") or (rainbow + red + gold))
    broken = bool(scan_state.get("continuity_broken"))
    mixed = bool(scan_state.get("mixed_order_detected"))
    gap_short = str(scan_state.get("continuity_gap_short") or "").strip()
    speed_warn = bool(scan_state.get("scroll_speed_warn"))
    draining = bool(scan_state.get("draining_queue"))
    pending_frames = int(scan_state.get("pending_frames") or 0)
    active_view = str(scan_state.get("active_view") or "")
    three_lights = scan_state.get("three_lights") or {}

    tier_bits = [f"<span foreground='#d97706' weight='bold'>彩{rainbow}</span>"]
    if min_rank <= 6 or red > 0:
        tier_bits.append(f"<span foreground='#dc2626' weight='bold'>红{red}</span>")
    if min_rank <= 5 or gold > 0:
        tier_bits.append(f"<span foreground='#b45309'>金{gold}</span>")
    tier_mk = " · ".join(tier_bits)

    mode_left = "跟拍仅彩" if min_rank >= 7 else ("彩红金" if min_rank <= 5 else "跟拍彩红")
    cutoff_name = "红卡" if min_rank >= 7 else ("紫卡" if min_rank <= 5 else "金卡")

    lights_mk = ""
    if active_view == "formation_train_note_select_view":
        lm = _format_live_scan_three_lights_markup(three_lights)
        if lm:
            lights_mk = f"  [{lm}]"

    if phase == "done":
        style = "shop"
        left = "扫完入库"
        right = (
            f"<span foreground='#0f766e' weight='bold'>✓ 已自动保存</span>  "
            f"{tier_mk}{lights_mk}"
        )
    elif phase == "committing":
        style = "shop"
        left = "整理入库"
        right = (
            f"<span foreground='#0f766e' weight='bold'>正在整理最后几张并保存…</span>  "
            f"{tier_mk}{lights_mk}"
        )
    elif mixed:
        style = "warn"
        left = "切品质序!"
        right = (
            f"<span foreground='#be123c' weight='bold'>请先点【品质排序(降序)】再滑</span>  "
            f"({tier_mk})"
        )
    elif broken:
        style = "warn"
        left = "滑太快!"
        if gap_short:
            back_tip = f"回滚到 {html.escape(gap_short)} 接上"
        else:
            back_tip = "往回微滚半行接上"
        right = (
            f"<span foreground='#be123c' weight='bold'>{back_tip}</span>  "
            f"{tier_mk}{lights_mk}"
        )
    elif speed_warn and total > 0:
        style = "second"
        left = "略快微缓"
        right = (
            f"<span foreground='#b45309' weight='bold'>滑得略快，稍放缓一点～</span>  "
            f"{tier_mk}{lights_mk}"
        )
    elif total == 0:
        style = "unknown"
        left = mode_left
        right = (
            "<span foreground='#1e3a5f' weight='bold'>先点【品质降序】</span>  "
            f"<span foreground='#435370'>顺滑往下滚，露{cutoff_name}自动停</span>"
        )
    else:
        style = "second"
        left = mode_left
        if draining and pending_frames >= 2:
            ok_tag = f"<span foreground='#0f766e' weight='bold'>✓跟拍中(排队{pending_frames})</span>"
        else:
            ok_tag = "<span foreground='#0f766e' weight='bold'>✓衔接正常</span>"
        tip = f"切下栏或露{cutoff_name}停" if active_view == "formation_train_note_select_view" else f"露{cutoff_name}自动停"
        right = f"{tier_mk}  {ok_tag}{lights_mk}  <span foreground='#6c7d9c'>{tip}</span>"

    return [{
        "rx": 0.500,
        "ry": 0.056,
        "anchor": "center",
        "style": style,
        "left": left,
        "right": right,
        "live_scan": True,
    }]


def build_remote_update_badge_specs(banner_state: Optional[dict]) -> list[dict]:
    """
    将远端新版提醒或赛季公告构造成 1 枚悬浮于游戏窗口最顶沿居中的轻量鼠标穿透胶囊：
    - 独立于育成场景状态机：即使新剧本变更场景名导致育成角标暂时隐身，玩家仍能在游戏前台第一时间看见；
    - 仅在无主动跟拍胶囊占用时显示，绝不遮挡底部/两侧交互按钮，绝不抢焦点。
    """
    if not isinstance(banner_state, dict):
        return []
    kind = str(banner_state.get("kind") or "").strip().lower()
    if kind == "update":
        ver = html.escape(str(banner_state.get("version") or "").strip())
        if not ver:
            return []
        urgency = str(banner_state.get("urgency") or "normal").strip().lower()
        hint = str(banner_state.get("hud_hint") or "").strip()
        size_text = str(banner_state.get("size_text") or "").strip()
        is_high = urgency in ("high", "urgent", "critical")
        style = "mismatch" if is_high else "second"
        left = "新版就绪" if is_high else "发现新版"
        detail_parts: list[str] = [f"<b>{ver}</b>"]
        if hint:
            detail_parts.append(f"<span foreground='#101B33'>{html.escape(hint)}</span>")
        elif size_text:
            detail_parts.append(f"<span foreground='#435370'>{html.escape(size_text)}</span>")
        detail_parts.append("<span foreground='#6c7d9c'>切回控制台一键热更</span>")
        return [{
            "rx": 0.500,
            "ry": 0.024,
            "anchor": "center",
            "style": style,
            "left": left,
            "right": " · ".join(detail_parts),
            "live_scan": True,
            "remote_banner": True,
        }]

    if kind == "notice":
        hud_text = str(banner_state.get("hud_text") or banner_state.get("text") or "").strip()
        if not hud_text:
            return []
        tag = str(banner_state.get("tag") or "赛季快报").strip()[:10] or "赛季快报"
        level = str(banner_state.get("level") or "info").strip().lower()
        style = "mismatch" if level in ("warn", "warning", "high") else "second"
        return [{
            "rx": 0.500,
            "ry": 0.024,
            "anchor": "center",
            "style": style,
            "left": tag,
            "right": f"<span foreground='#101B33'>{html.escape(hud_text)}</span>",
            "live_scan": True,
            "remote_banner": True,
        }]

    return []


def get_profile_revision_safe(base_dir: Optional[str] = None) -> int:
    """安全读取当前账号注册表修订号（异常时返回 -1，零副作用）。"""
    try:
        return int(profile_store.get_profile_revision(base_dir=base_dir))
    except Exception:
        return -1


def build_profile_switch_notice_payload(
    profile_info: Optional[dict],
    *,
    revision: Optional[int] = None,
) -> Optional[dict]:
    """构造轻巧非侵入的账号自动切换通知载荷（可直接传入 set_remote_update_banner）。"""
    if not isinstance(profile_info, dict) or not profile_info:
        return None
    pid = str(profile_info.get("profile_id") or "").strip()
    rid = str(profile_info.get("role_id") or "").strip()
    dname = str(
        profile_info.get("display_name")
        or profile_info.get("role_name")
        or rid
        or pid
        or "默认账号"
    ).strip()
    rev_val = profile_info.get("revision") if revision is None else revision
    msg = f"已自动切换账号：{dname}"
    return {
        "key": f"profile:{rev_val}:{pid or rid or 'default'}",
        "kind": "notice",
        "tag": "账号切换",
        "hud_text": msg,
        "text": msg,
        "level": "info",
        "ttl_sec": 6.0,
        "profile_id": pid or "default",
        "role_id": rid,
        "display_name": dname,
    }


def build_profile_switch_badge_specs(
    profile_info: Optional[dict],
    *,
    revision: Optional[int] = None,
) -> list[dict]:
    """将账号切换摘要转换为顶沿居中鼠标穿透轻提示角标规格。"""
    payload = build_profile_switch_notice_payload(profile_info, revision=revision)
    return build_remote_update_badge_specs(payload) if payload else []
