#!/usr/bin/env python3
"""
ev/constants.py — EV 引擎共享常量表、回合窗口与白神/雪原/扭蛋静态映射（DAG L0）。
"""

from __future__ import annotations


BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7 = (
    1, 2, 3, 4, 5,
    8, 9, 10, 11, 12,
    16, 17, 18, 19,
    22, 23, 24, 25, 26,
    30, 31, 32, 33,
    36, 37, 38, 39, 40,
)


BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 = BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7 + (44, 46)


BLIZZARD_SAT_ROUNDS_CH7 = (6, 13, 20, 27, 34, 41)


BLIZZARD_SAT_ROUNDS_CH6 = (6, 13, 20, 27, 34, 41, 48)


# W1~W5 常规周五（跨剧本通用，次日进入常规周末；不含 W6 雪灯祭周五 R40 与决赛周终训周五 R46）
REGULAR_FRI_ROUNDS_W1_W5: tuple[int, ...] = (5, 12, 19, 26, 33)


# 雪原大师 ch6 后接周末双打工的常规周五（含 W6 雪灯祭周五 R40；ch7 / 通用 W1~W5 用 REGULAR_FRI_ROUNDS_W1_W5）
REGULAR_FRI_ROUNDS_CH6_WORK: tuple[int, ...] = (5, 12, 19, 26, 33, 40)


# 本周最后常规平日训（次日无常规平日训：雪原普通 ch7 43R 制截到 R40，ch5/ch6 49R 制含决赛周五 R46）
WEEK_LAST_WEEKDAY_ROUNDS_CH7: tuple[int, ...] = (5, 12, 19, 26, 33, 40)
WEEK_LAST_WEEKDAY_ROUNDS_FULL: tuple[int, ...] = (5, 12, 19, 26, 33, 40, 46)


# 跨剧本固定平日刷店前夜（W1 跨周首刷前夜 R09，决赛周次日刷店前夜 R44）
FIXED_SHOP_REFRESH_WEEKDAY_ROUNDS: tuple[int, ...] = (9, 44)


BLIZZARD_CANON_TO_NATIVE_ACT = {
    (1, 13): (9, 102),
    (1, 14): (9, 103),
    (8, 19): (10, 104),
    (8, 20): (10, 105),
    (3, 6): (11, 106),
    (6, 17): (12, 17),
}


ARASHIYAMA_RESTOCK_MAX_PER_SHOP = 6


# 可被 1011 羽田（道具升级，全品质 55%~65% 升 1 阶）或 1023 清水（商品升级，蓝/紫 40%~50% 升 1 阶）
# 概率升阶且会提高回体量的商店精力药白名单（已满阶精力饮料++/酸奶+/苦味饮料+/怪味饮料++ 及特殊单品不列入）
UPGRADEABLE_STAMINA_ITEM_IDS = frozenset({
    # 老剧本 ch5：精力饮料 / 精力饮料+ / 酸奶 / 怪味饮料 / 怪味饮料+ / 苦味饮料
    1001, 1002, 1141, 1161, 1162, 1201,
    # 雪原 ch6/ch7：同构双射精力药
    31000, 31001, 31053, 31059, 31060, 31073,
})


STAMINA_BUY_KINDS = frozenset({
    "stamina", "potion", "passive_pot", "gamble_pot", "backup_pot", "restock_pot",
})


# 持续回体状态映射：306/307/308（原版 #22~24 每日+10/+20/+30体）及 600007（超增强 #23 实机实锤每日+25体，致谢玩家伍樱）
NIGHTLY_PS_REGEN_STATE_MAP: dict[int, int] = {
    306: 10,
    307: 20,
    308: 30,
    600007: 25,
}


FAST_ARCH_PARAMS: dict[str, tuple[str, float, float]] = {
    "training": ("training", 1.0, 1.0),
    "store": ("store", 1.28, 0.85),
    "gacha": ("gacha", 1.15, 1.12),
    "minigame": ("minigame", 1.05, 0.96),
}


# 雪原扭蛋基础 ID -> PPA 档位映射（1=蓝60金, 2=紫80金, 3=金100金, 4=彩120金），用于 5 折/异价时仍精准定档
BLIZZARD_GASHA_TIER_BY_BASE_ID: dict[int, int] = {
    **{i: 1 for i in (1, 4, 5, 6, 7, 8, 9, 22, 25, 28, 31, 40, 41, 42, 43, 44, 45, 58, 108, 109, 110, 111, 112, 205, 1119, 1120, 1121, 1122, 1123, 1124, 1125)},
    **{i: 2 for i in (2, 10, 11, 12, 13, 14, 15, 23, 26, 29, 32, 46, 47, 48, 49, 50, 51, 59, 95, 97, 99, 1126)},
    **{i: 3 for i in (3, 16, 17, 18, 19, 20, 21, 24, 27, 30, 33, 52, 53, 54, 55, 56, 57, 60, 96, 98, 100, 104, 105, 30057, 106, 107, 1127, 10143, 10144, 10151)},
    **{i: 4 for i in (76, 82, 113, 114, 115, 116, 117, 118)},
}


BLIZZARD_GASHA_TIER_META: dict[int, tuple[str, str]] = {
    1: ("🔵", "蓝蛋"),
    2: ("🟣", "紫蛋"),
    3: ("✨", "金蛋"),
    4: ("🌈", "彩蛋"),
}


# 雪原未收录 30xxx 保守中性先验（严禁乘 PPA 虚高；实锤属性彩蛋 30065..70 与 30052 均已入库，未收录项多为功能/耗体蛋）
BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET: dict[int, float] = {
    1: 24.0,
    2: 38.0,
    3: 52.0,
    4: 56.0,
}


SHIRAKAMI_TRAINING_MANUAL_IDS = range(30001, 30008)  # 白神 0★ Lv1..Lv7 双推荐属性组（实机截图实锤：白神的训练手册，Lv7 +28，吃商店 PPA）


SHIRAKAMI_GOLD_GIFT_IDS = range(30015, 30022)        # 白神 0★ Lv1..Lv7 零用钱组（实机日志 3/3 实锤：白神的馈赠，Lv7 基数 +84 金，吃物超所值 eff66 与降旗效果激增）


SHIRAKAMI_GOLD_GIFT_GOLD: dict[int, int] = {         # 白神 0★ Lv1..Lv7 零用钱基数（60 × (1 + 0%/10%/20%/25%/30%/35%/40%)，不含事件加成保守口径）
    30015: 60,
    30016: 66,
    30017: 72,
    30018: 75,
    30019: 78,
    30020: 81,
    30021: 84,
}


BLIZZARD_BOSS_GOLD_GIFT_IDS: tuple[int, ...] = (31056, 31057)  # 雪原「老板的赠礼 / 老板的赠礼+」：吃事件加成(eff66 +12%)，平时延后至刷店前夜，缺钱时动态提前解封


SHIRAKAMI_NOTE_IDS = range(30029, 30036)             # 白神 0★ Lv1..Lv7 随机属性组（实机截图实锤：白神的笔记，Lv7 随机+55，吃商店 PPA）


SHIRAKAMI_SPECIAL_DRINK_PS: dict[int, int] = {       # 白神 0★ Lv1..Lv7 纯回体组（实机截图实锤：白神特制饮料，基数 50 × Lv1..Lv7 +0%..+40%）
    30043: 50,
    30044: 55,
    30045: 60,
    30046: 62,
    30047: 65,
    30048: 67,
    30049: 70,
}


SHIRAKAMI_SUPER_DRINK_PS: dict[int, int] = {         # 白神 2★ 心结「超·强力商品」纯回体组（原价 30 金、占岚山补货槽；2★ 名雪可减至 0 金，不属于 0★ 免费品）
    30063: 70,                                       # 超·白神特制饮料（Issue #44/#45/#46 实机截图+快照实锤：原价 30 金，精力 +70，不吃 PPA）
}


# characters.json 104501 全 7 级 weight_tbl 并集精确 28 个 0★ 免费商品 ID（原价 0 金、不占岚山补货槽）；
# 区间内其余 ID（如实机 30057/30059/30063）为 2★ 心结「超·强力商品」（原价 30 金、占岚山补货槽，即使被 2★ 名雪减至 0 金也不属于 0★ 免费品）
SHIRAKAMI_FREE_ITEM_IDS: frozenset[int] = frozenset(
    list(SHIRAKAMI_TRAINING_MANUAL_IDS)
    + list(SHIRAKAMI_GOLD_GIFT_IDS)
    + list(SHIRAKAMI_NOTE_IDS)
    + list(SHIRAKAMI_SPECIAL_DRINK_PS.keys())
)
