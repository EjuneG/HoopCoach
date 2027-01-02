#!/usr/bin/env python3
"""
ev/strategy.py — 流派解析、阵容天赋读取器、商店/扭蛋/小游戏流派倍率、体能阈值被动与队友 EV（DAG L2）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from coach_catalogs import (
    BLIZZARD_BUILDING_LV3_PASSIVES,
    CHARACTER_DB,
    CLARICE_PS_THRESH_BY_LV,
    FACILITY_STAT_TOPOLOGY,
    MOCHIZUKI_PS_THRESH_BY_LV,
    get_active_focus,
    get_char_short_name,
    get_strategy_meta,
    load_strategy,
)
from edu_state_machine import infer_exp_round, is_blizzard_chapter

from .constants import FAST_ARCH_PARAMS
from .primitives import (
    blizzard_has_building_lv,
    blizzard_work_friday_rounds_for_state,
    calc_1200_marginal_weight,
    calc_raw_cap_headroom,
    calc_train_cap_proximity_mult,
    get_active_gold_hold_task,
    get_chapter_cfg_id,
    get_remaining_trains,
    has_doumeki_in_lineup,
    has_nogami_in_lineup,
    is_bliz_weekday_pre_refresh_eve,
    is_final_clearance_round,
    is_fixed_shop_refresh_weekday,
    is_note_egg_exhausted,
    is_regular_w1_w5_friday,
    is_shop_refresh_eve,
    week_last_weekday_rounds_for_state,
)


_DEFAULT_STRATEGY_CACHE: Optional[dict] = None
_AUTO_STRATEGY_CACHE: dict[str, dict] = {}
_AUTO_ARCHETYPE_TO_STRATEGY_KEY: dict[str, str] = {
    "training": "training_flow",
    "store": "store_flow",
    "gacha": "gacha_flow",
    "minigame": "minigame_flow",
}


def is_auto_strategy(strategy: Optional[dict]) -> bool:
    """判断给定策略字典是否为「自适应（auto）」委托器。"""
    if not isinstance(strategy, dict):
        return False
    return bool(
        strategy.get("_is_auto")
        or strategy.get("_strategy_key") == "auto"
        or strategy.get("archetype") == "auto"
    )


def infer_lineup_archetype(state: Optional[dict]) -> tuple[str, dict[str, int]]:
    """
    纯阵容自然流派识别（无副作用、零策略依赖，供自适应流派与 detect_lineup_archetype 共享单一真值）：
    - 商店流：商店流角色 >= 3
    - 扭蛋流：野上(1037)+长谷川(1029) 同队，或扭蛋流角色 >= 3
    - 小游戏流：小游戏流角色 >= 3
    - 其余（含未进局空阵容）：training
    """
    if not isinstance(state, dict):
        return "training", {}
    main_id = state.get("main_char_id")
    tm_ids = [int(c) for c in (state.get("teammate_char_ids") or []) if c]
    lineup_set = set(tm_ids)
    if main_id:
        lineup_set.add(int(main_id))
    if not lineup_set:
        return "training", {}

    stream_counts: dict[str, int] = {}
    for cid in lineup_set:
        ch = CHARACTER_DB.get(cid)
        st_name = (ch.get("edu_stream") or "").strip() if ch else ""
        if st_name:
            stream_counts[st_name] = stream_counts.get(st_name, 0) + 1

    store_cnt = stream_counts.get("商店流", 0)
    gacha_cnt = stream_counts.get("扭蛋流", 0)
    mg_cnt = stream_counts.get("小游戏流", 0)
    has_nogami = 1037 in lineup_set
    has_hasegawa = 1029 in lineup_set

    detected_arch = "training"
    if store_cnt >= 3:
        detected_arch = "store"
    elif (has_nogami and has_hasegawa) or gacha_cnt >= 3:
        detected_arch = "gacha"
    elif mg_cnt >= 3:
        detected_arch = "minigame"
    return detected_arch, stream_counts


def _get_cached_builtin_strategy(key: str) -> dict:
    cached = _AUTO_STRATEGY_CACHE.get(key)
    if cached is None:
        try:
            cached = load_strategy(key)
        except Exception:
            cached = get_default_strategy()
        _AUTO_STRATEGY_CACHE[key] = cached
    return cached


def get_default_strategy() -> dict:
    """惰性缓存默认 training_flow 策略，确保未显式传 strategy 的平日商店入口与周末 DP 权重 100% 同源。"""
    global _DEFAULT_STRATEGY_CACHE
    if _DEFAULT_STRATEGY_CACHE is None:
        try:
            _DEFAULT_STRATEGY_CACHE = load_strategy()
        except Exception:
            _DEFAULT_STRATEGY_CACHE = {}
    return _DEFAULT_STRATEGY_CACHE


def resolve_turn_strategy(strategy: Optional[dict], state: Optional[dict] = None) -> dict:
    """
    策略回合解析唯一收口钩子：
    - 传入固定流派/自定义策略 dict 时 O(1) 零分配原样返回，保证官方 4 流派零性能损耗与 0.000 数值漂移；
    - 传入自适应策略 (`auto`) 时，根据当前局阵容 (`state`) 动态解析为对应内置流派（含实验版）；
    - 传入 None 时回落默认训练流策略。
    """
    if isinstance(strategy, dict):
        if not is_auto_strategy(strategy):
            return strategy
        det_arch, _ = infer_lineup_archetype(state)
        target_key = _AUTO_ARCHETYPE_TO_STRATEGY_KEY.get(det_arch, "training_flow")
        resolved = _get_cached_builtin_strategy(target_key)
        if "_focus_override" in strategy:
            out = dict(resolved)
            out["_focus_override"] = strategy["_focus_override"]
            return out
        return resolved
    return get_default_strategy()


def fast_strategy_archetype(strategy: Optional[dict]) -> tuple[str, float, float]:
    """零分配 O(1) 读取显式策略对应的 (archetype, keep_gold_mult, gasha_ev_mult)，供 DP 热路径使用。"""
    if not strategy:
        return ("training", 1.0, 1.0)
    arch = strategy.get("archetype")
    if arch in FAST_ARCH_PARAMS:
        base_tuple = FAST_ARCH_PARAMS[arch]
    else:
        key = strategy.get("_strategy_key")
        if key == "store_flow":
            base_tuple = FAST_ARCH_PARAMS["store"]
        elif key == "gacha_flow":
            base_tuple = FAST_ARCH_PARAMS["gacha"]
        elif key == "minigame_flow":
            base_tuple = FAST_ARCH_PARAMS["minigame"]
        elif key == "training_flow":
            base_tuple = FAST_ARCH_PARAMS["training"]
        else:
            arch_fb = str(get_strategy_meta(strategy).get("archetype") or "training")
            base_tuple = FAST_ARCH_PARAMS.get(arch_fb, ("training", 1.0, 1.0))

    # 官方 4 流派恒走原常量快路径（零分配、零漂移）；仅自定义策略显式提供可选标量覆盖键时生效
    if strategy.get("_is_custom"):
        w = strategy.get("weights")
        if isinstance(w, dict):
            kg_ov = w.get("keep_gold_mult")
            gs_ov = w.get("gasha_ev_mult")
            if kg_ov is not None or gs_ov is not None:
                return (
                    base_tuple[0],
                    float(kg_ov) if kg_ov is not None else base_tuple[1],
                    float(gs_ov) if gs_ov is not None else base_tuple[2],
                )
    return base_tuple


def build_lineup_talent_readers(state: dict):
    """提取阵容成员与安全天赋/心结读取器（兼容 int/str 键与实机日志缺省 5 位心结 ID 的保守降级）。"""
    main_cid = state.get("main_char_id")
    main_id = int(main_cid) if main_cid else 0
    lineup_set = {int(c) for c in (state.get("teammate_char_ids") or []) if c}
    if main_id:
        lineup_set.add(main_id)
    char_talents = state.get("char_talents") or {}

    def _tmap(cid: int) -> dict:
        return char_talents.get(cid) or char_talents.get(str(cid)) or {}

    def _lv5(cid: int, default: int = 5) -> int:
        tm = _tmap(cid)
        tid = cid * 100 + 1
        raw = tm.get(tid, tm.get(str(tid), default))
        return max(1, min(5, int(raw or default)))

    def _lv7(cid: int, default: int = 5) -> int:
        tm = _tmap(cid)
        tid = cid * 100 + 1
        raw = tm.get(tid, tm.get(str(tid), default))
        return max(1, min(7, int(raw or default)))

    def _has_hk(cid: int, hk_idx: int) -> bool:
        tm = _tmap(cid)
        tid = cid * 10 + hk_idx
        return int(tm.get(tid, tm.get(str(tid), 0)) or 0) > 0

    def _role_scale(cid: int) -> float:
        if main_id and cid == main_id:
            return 1.0
        lv = _lv5(cid, 5)
        return {1: 0.70, 2: 0.75, 3: 0.80, 4: 0.85, 5: 0.90}.get(lv, 0.85)

    return main_id, lineup_set, _lv5, _has_hk, _role_scale, _lv7


def calc_store_lineup_mult(
    state: dict,
    strategy: Optional[dict],
    item_tier: str = "mid",
    is_state_item: bool = False,
    *,
    upgrade_jump_override: Optional[float] = None,
) -> float:
    """
    商店流物理倍率纯函数（默认 training_flow / 非商店流恒返回 1.0 中性元）：
    - 效果直加乘区（is_state_item=False）：1006 洺瑶 / 1038 降旗 / 1045 白神 1★ / 1011 羽田 2★ / SR 2★；
    - 品质升阶乘区：**1011 羽田 与 1023 清水互斥取大，严禁叠加**，按 low/mid/high 档位区分升阶幅度；
    - 无商店流角色时回退策略 store_stat_ev_mult_fallback；总倍率封顶 [1.0, 2.35]。
    """
    arch_key, _, _ = fast_strategy_archetype(strategy)
    if arch_key != "store":
        return 1.0

    _, lineup_set, _lv5, _has_hk, _role_scale, _ = build_lineup_talent_readers(state)
    tier = item_tier if item_tier in ("low", "mid", "high") else "mid"
    is_bliz_sm = is_blizzard_chapter(state)
    store_pool_ids = {1006, 1038, 1045, 1011, 1023, 1010, 1026, 1040, 1019, 1016}
    if is_bliz_sm:
        store_pool_ids = store_pool_ids | {1041}
    store_cids = lineup_set & store_pool_ids
    if not store_cids:
        if is_state_item:
            return 1.0
        w_cfg = (strategy or {}).get("weights") or {}
        fb = float(w_cfg.get("store_stat_ev_mult_fallback", 1.45))
        tier_scale = 1.07 if tier == "low" else (0.90 if tier == "high" else 1.00)
        return round(min(2.35, max(1.0, fb * tier_scale)), 4)

    eff_mult = 1.0
    if not is_state_item:
        if 1006 in lineup_set:
            lv = _lv5(1006)
            eff_mult += (0.20 + 0.0375 * (lv - 1)) * _role_scale(1006) + (0.08 if _has_hk(1006, 2) else 0.0)
        if 1038 in lineup_set:
            lv = _lv5(1038)
            p_f = (0.40 + 0.0375 * (lv - 1)) * _role_scale(1038)
            eff_mult += p_f * (0.65 if _has_hk(1038, 2) else 0.50)
        if is_bliz_sm and 1041 in lineup_set:
            # 1041 岚山吟子：1★补货商品+15%，2★每次补货叠加+25%(最高+75%)
            if _has_hk(1041, 2):
                eff_mult += 0.35 * _role_scale(1041)
            elif _has_hk(1041, 1):
                eff_mult += 0.15 * _role_scale(1041)
        if 1045 in lineup_set and _has_hk(1045, 1):
            spent = int(state.get("store_spent_gold", 0) or 0)
            week_no = min(7, (max(1, infer_exp_round(state)) - 1) // 7 + 1)
            prog = 1.0 if (spent >= 300 or week_no >= 3) else 0.5
            eff_mult += 0.20 * _role_scale(1045) * prog
        if 1011 in lineup_set and _has_hk(1011, 2):
            eff_mult += 0.05
        for sr_cid in (1010, 1023, 1026, 1040):
            if sr_cid in lineup_set and _has_hk(sr_cid, 2):
                eff_mult += 0.03

    # 品质升阶乘区：1011 羽田（全品质含金→彩 ++→+++，2★金品概率再+10%）与 1023 清水（仅蓝/紫）严格互斥取大
    p_haneda = (0.55 + 0.025 * (_lv5(1011) - 1)) * _role_scale(1011) if 1011 in lineup_set else 0.0
    p_shimizu = (
        (0.40 + 0.025 * (_lv5(1023) - 1)) * _role_scale(1023)
        if (1023 in lineup_set and tier in ("low", "mid"))
        else 0.0
    )
    p_up = max(p_haneda, p_shimizu)
    if tier == "low":
        up_mult = 1.0 + p_up * 0.90
    elif tier == "mid":
        mid_jump = float(upgrade_jump_override) if upgrade_jump_override is not None else 0.52
        up_mult = 1.0 + p_up * mid_jump
    else:
        if 1011 in lineup_set:
            # 实机日志实锤（12_26 31017偶然饮料++ 30→40/+33%、31025弹跳秘籍++ 60→80/+33%、31204三明治 40→48/+20%）：
            # 0★羽田即可将金品(++)升阶为彩品(+++)，2★心结再对金品额外 +10% 升阶概率
            p_haneda_high = min(1.0, p_haneda + (0.10 if _has_hk(1011, 2) else 0.0))
            up_mult = 1.0 + p_haneda_high * 0.33
        else:
            up_mult = 1.00

    return round(min(2.35, max(1.0, eff_mult * up_mult)), 4)


def calc_gacha_lineup_profile(state: dict, strategy: Optional[dict]) -> dict:
    """
    扭蛋流物理建模纯函数（默认 training_flow / 非扭蛋流恒返回中性元）：
    - 2026-12-11 全员 Lv1..Lv7 官方配表 (`characters.json`) + `12_10` / Issue #27 实机满额核销：
      * 1021 千圣：Lv1..7 `{25/27/30/40/50/55/60}%` + 增强额外 `+15%` + 2★ `+8%`（陪练 100% 满额）；
      * 1032 先斗：Lv1..7 `{40/43/44/45/50/55/60}%` 概率独立乘区 `×1.30` + 2★ `+3%`（陪练 100% 满额）；
      * 1033 卧云：Lv1..7 `{25/27/30/40/50/53/55}%` 升增强版 + 2★ 增强额外 `+10%`（升级增量同乘先斗独立乘区）；
      * 1036 和歌（文班，12/3 官方公告核销）：0★ 占星 50% 升 1~2 级 + W2/3/5 转运刷新；1★ 全蛋 -10 / 增强 -15；2★ 买金/彩必升级 & 刷新后首购必超增强；
      * 1037 野上：周五出行 +15..25 金 & 首轮全增强；1★ 额外出行 +40%；2★ R9/16/30 额外出行 & 累计 +60%；
      * 1029 羽濑川 / 1025 春澄：Lv1..7 精确连抽概率链（**两者互斥取大，严禁叠加**）+ 2★ 羽濑川 6 连抽&`+5%` / SR 2★ `+3%`；
      * 1003 近江（Lv1..7 全蛋 -10..20 金）/ 1027（紫金 -5..7 金）/ 1036 和歌 1★ 精准折算盲抽均价 `avg_blind_cost`；
      * 1008（未上线预留）：Lv1..7 `+30..40%` + 金彩 `+5%` + 2★ `+5%`。
    """
    arch_key, _, _ = fast_strategy_archetype(strategy)
    if arch_key != "gacha":
        return {
            "stat_mult": 1.0,
            "chain_stat_mult": 1.0,
            "normal_chain_stat_mult": 1.0,
            "stat_mult_no_upgrade_chance": 1.0,
            "enh_stat_mult": 1.0,
            "waka_gold_rainbow_mult": 1.0,
            "waka_low_tier_mult": 1.0,
            "base_flat": 1.0,
            "enh_extra_add": 0.0,
            "sendo_crit_mult": 1.0,
            "chain_probs": [],
            "has_hasegawa": False,
            "has_harusumi": False,
            "has_waka": False,
            "has_waka_s1": False,
            "has_waka_s2": False,
            "has_nogami": False,
            "has_nogami_s2": False,
            "avg_blind_cost": 85.0,
            "gold_benchmark": 240,
            "is_nogami_extra_day": False,
        }

    _, lineup_set, _lv5, _has_hk, _role_scale, _lv7 = build_lineup_talent_readers(state)
    exp_r = infer_exp_round(state)
    has_1037 = 1037 in lineup_set
    has_1037_s2 = has_1037 and _has_hk(1037, 2)
    has_1036 = 1036 in lineup_set
    has_1036_s1 = has_1036 and _has_hk(1036, 1)
    has_1036_s2 = has_1036 and _has_hk(1036, 2)
    is_nogami_extra_day = bool(
        has_1037 and ((1 <= exp_r <= 42 and exp_r % 7 == 5) or (has_1037_s2 and exp_r in (9, 16, 30)))
    )

    gacha_stat_cids = lineup_set & {1021, 1032, 1033, 1036, 1029, 1025, 1003, 1027, 1037, 1008}
    nogami_first_only_add = 0.0
    nogami_extra_day_add = 0.0
    waka_upgrade_add = 0.0
    waka_gold_rainbow_upg_add = 0.0
    base_flat = 1.0
    enh_extra_add = 0.0
    sendo_crit_mult = 1.0
    if not gacha_stat_cids:
        w_cfg = (strategy or {}).get("weights") or {}
        stat_mult = float(w_cfg.get("gasha_stat_ev_mult_fallback", 1.40))
        chain_stat_mult = stat_mult
        normal_chain_stat_mult = stat_mult
        stat_mult_no_upg = stat_mult
        enh_stat_mult = stat_mult
        waka_gold_rainbow_mult = stat_mult
        waka_low_tier_mult = stat_mult
    else:
        # 2026-12-11 实机 12_10 + Issue #27 双证核销：
        # 1) 扭蛋流核心天赋与 2★ 心结（千圣/羽濑川/先斗/春澄/卧云/和歌/野上）陪练均 100% 满额生效；
        # 2) 先斗(1032) 40%~60% 概率 +30% 为独立乘区 ×1.30；
        # 3) 千圣增强+15% 与卧云 2★ 增强+10% 拆入 enh_extra_add，已明牌增强蛋按 enh_stat_mult 精准计价，普通蛋不虚抬。
        _CHISATO_LV = {1: 0.25, 2: 0.27, 3: 0.30, 4: 0.40, 5: 0.50, 6: 0.55, 7: 0.60}
        _SENDO_LV = {1: 0.40, 2: 0.43, 3: 0.44, 4: 0.45, 5: 0.50, 6: 0.55, 7: 0.60}
        _WOYUN_LV = {1: 0.25, 2: 0.27, 3: 0.30, 4: 0.40, 5: 0.50, 6: 0.53, 7: 0.55}
        _C1008_LV = {1: 0.30, 2: 0.32, 3: 0.33, 4: 0.35, 5: 0.37, 6: 0.38, 7: 0.40}

        woyun_upg_add = 0.0
        if 1021 in lineup_set:
            lv = _lv7(1021)
            base_flat += _CHISATO_LV[lv] + (0.08 if _has_hk(1021, 2) else 0.0)
            enh_extra_add += 0.15
        if 1008 in lineup_set:
            lv = _lv7(1008)
            base_flat += _C1008_LV[lv] + (0.05 if _has_hk(1008, 2) else 0.0)
        if 1032 in lineup_set:
            lv = _lv7(1032)
            p_1032 = _SENDO_LV[lv]
            sendo_crit_mult = 1.0 + p_1032 * 0.30
        if 1033 in lineup_set and _has_hk(1033, 2):
            enh_extra_add += 0.10
        if 1029 in lineup_set and _has_hk(1029, 2):
            base_flat += 0.05
        for sr_cid in (1003, 1025, 1027, 1032):
            if sr_cid in lineup_set and _has_hk(sr_cid, 2):
                base_flat += 0.03
        if is_nogami_extra_day:
            # 1★(+40%)/2★(+60%) 额外出行属性加成覆盖整日连抽；首轮扭蛋全增强同步触发 enh_extra_add (千圣+15%/卧云2★+10%)
            if has_1037_s2:
                nogami_extra_day_add = 0.60
            elif _has_hk(1037, 1):
                nogami_extra_day_add = 0.40
            base_flat += nogami_extra_day_add
            if int(state.get("gasha_select_cnt", 0) or 0) == 0 or bool(state.get("gasha_is_special")):
                nogami_first_only_add = (0.25 * base_flat + enh_extra_add) * sendo_crit_mult

        # 卧云(1033) 25%~55% 升增强版（增量约 +25% 面板 + 激活 enh_extra_add，且乘入先斗独立乘区）
        if 1033 in lineup_set:
            p_woyun = _WOYUN_LV[_lv7(1033)]
            woyun_upg_add = p_woyun * (0.25 * base_flat + enh_extra_add) * sendo_crit_mult

        # 和歌(1036) 占星升阶（12/3 实机核销真值，禁止读取 characters.json 旧测试服商店占位文案）：
        # - 增强(+25%) / 超增强(+55%) 升 1~2 级均值约 +40% 面板 + 激活 enh_extra_add；
        # - 0★/1★ 买任意蛋 50% 升 1~2 级（+W2/3/5 转运刷新兜底 ~+5%）；
        # - 2★ 命定买金/彩蛋 100% 必升级 + 刷新首购必超增强（全池均值按 0.85× 折算供盲抽用，
        #   明牌普通金/彩蛋走 1.00× waka_gold_rainbow_mult，明牌普通蓝/紫蛋按真实 50% 走 waka_low_tier_mult）！
        waka_low_tier_upg_add = 0.0
        if has_1036:
            waka_step_gain = (0.40 * base_flat + enh_extra_add) * sendo_crit_mult
            waka_upgrade_add = (0.85 * waka_step_gain) if has_1036_s2 else (0.50 * waka_step_gain + 0.05)
            waka_low_tier_upg_add = 0.50 * waka_step_gain + (0.05 if not has_1036_s2 else 0.0)
            waka_gold_rainbow_upg_add = (
                waka_step_gain
                if has_1036_s2
                else (0.50 * waka_step_gain + 0.05)
            )
            # 若同时带卧云与和歌，按独立概率合并防超 100% 双算
            if 1033 in lineup_set and woyun_upg_add > 0.0:
                p_w = _WOYUN_LV[_lv7(1033)]
                p_k = 0.85 if has_1036_s2 else 0.50
                p_union = 1.0 - (1.0 - p_w) * (1.0 - p_k)
                scale_u = p_union / max(1e-6, p_w + p_k)
                woyun_upg_add_low = woyun_upg_add * ((1.0 - (1.0 - p_w) * 0.50) / max(1e-6, p_w + 0.50))
                waka_low_tier_upg_add = waka_low_tier_upg_add * ((1.0 - (1.0 - p_w) * 0.50) / max(1e-6, p_w + 0.50))
                woyun_upg_add *= scale_u
                waka_upgrade_add *= scale_u
                if has_1036_s2:
                    # 2★ 和歌买金/彩已 100% 必升，不再叠卧云重复升阶
                    waka_gold_rainbow_upg_add = max(0.0, waka_gold_rainbow_upg_add - woyun_upg_add)
            else:
                woyun_upg_add_low = woyun_upg_add
        else:
            woyun_upg_add_low = woyun_upg_add

        base_mult = base_flat * sendo_crit_mult
        enh_stat_mult = (base_flat + enh_extra_add) * sendo_crit_mult
        stat_mult = base_mult + woyun_upg_add + waka_upgrade_add + nogami_first_only_add
        waka_gold_rainbow_mult = base_mult + woyun_upg_add + waka_gold_rainbow_upg_add + nogami_first_only_add
        waka_low_tier_mult = base_mult + woyun_upg_add_low + waka_low_tier_upg_add + nogami_first_only_add
        chain_stat_mult = base_mult + woyun_upg_add + waka_upgrade_add
        normal_chain_stat_mult = ((base_flat - nogami_extra_day_add) * sendo_crit_mult) + woyun_upg_add + waka_upgrade_add
        stat_mult_no_upg = base_mult

    # 放宽满配扭蛋队上限（2★野上额外出行日首轮全增强 +60% 叠加千圣/先斗/和歌可达 ~3.6×），避免野上日与普通周末剪刀差被截断
    stat_mult = round(min(3.65, max(1.0, stat_mult)), 4)
    waka_gold_rainbow_mult = round(min(3.80, max(1.0, waka_gold_rainbow_mult)), 4)
    waka_low_tier_mult = round(min(3.45, max(1.0, waka_low_tier_mult)), 4)
    chain_stat_mult = round(min(3.55, max(1.0, chain_stat_mult)), 4)
    normal_chain_stat_mult = round(min(3.10, max(1.0, normal_chain_stat_mult)), 4)
    stat_mult_no_upg = round(min(3.00, max(1.0, stat_mult_no_upg)), 4)
    enh_stat_mult = round(min(3.45, max(1.0, enh_stat_mult)), 4)

    # 连抽概率链：1029 羽濑川 与 1025 春澄严格互斥取大，绝不叠加（按 characters.json 官方 Lv1..Lv7 阶梯）
    _HASEGAWA_P2 = {1: 0.50, 2: 0.53, 3: 0.54, 4: 0.55, 5: 0.57, 6: 0.59, 7: 0.60}
    _HARUSUMI_P = {1: 0.40, 2: 0.43, 3: 0.47, 4: 0.50, 5: 0.53, 6: 0.57, 7: 0.60}
    hasegawa_chain: list[float] = []
    if 1029 in lineup_set:
        p2 = _HASEGAWA_P2[_lv7(1029)]
        p1 = 1.0
        p3 = max(0.0, p2 - 0.05)
        p4 = max(0.0, p2 - 0.15)
        hasegawa_chain = [p1, p1 * p2, p1 * p2 * p3, p1 * p2 * p3 * p4]
        if _has_hk(1029, 2):
            p5 = max(0.30, p4 - 0.05)
            hasegawa_chain.append(hasegawa_chain[-1] * p5)

    harusumi_chain: list[float] = []
    if 1025 in lineup_set:
        p_c = _HARUSUMI_P[_lv7(1025)]
        harusumi_chain = [p_c, p_c * p_c]

    if sum(hasegawa_chain) >= sum(harusumi_chain):
        chain_probs = [round(p, 4) for p in hasegawa_chain]
    else:
        chain_probs = [round(p, 4) for p in harusumi_chain]

    # 精准折算单颗盲抽均价（1003 近江 Lv1..7 降 10..20 金、1036 和歌 1★ 降 10~15 金、1027 紫金降 5~7 金）
    _OUMI_DISC = {1: 10.0, 2: 12.0, 3: 14.0, 4: 15.0, 5: 17.0, 6: 19.0, 7: 20.0}
    disc_amt = 0.0
    if 1003 in lineup_set:
        disc_amt += _OUMI_DISC[_lv7(1003)]
    if has_1036_s1:
        disc_amt += 15.0 if has_1036_s2 else 12.5  # 全蛋 -10 + 增强款额外 -5（2★ 必升级覆盖率近全额）
    if 1027 in lineup_set:
        disc_amt += 3.5 if _lv7(1027) >= 2 else 2.5  # 紫/金占 ~55%
    avg_blind_cost = round(max(45.0, 85.0 - disc_amt), 1)
    gold_benchmark = 360 if (1029 in lineup_set) else (280 if 1025 in lineup_set else 240)

    return {
        "stat_mult": stat_mult,
        "waka_gold_rainbow_mult": waka_gold_rainbow_mult,
        "waka_low_tier_mult": waka_low_tier_mult,
        "chain_stat_mult": chain_stat_mult,
        "normal_chain_stat_mult": normal_chain_stat_mult,
        "stat_mult_no_upgrade_chance": stat_mult_no_upg,
        "enh_stat_mult": enh_stat_mult,
        "base_flat": round(base_flat, 4),
        "enh_extra_add": round(enh_extra_add, 4),
        "sendo_crit_mult": round(sendo_crit_mult, 4),
        "chain_probs": chain_probs,
        "has_hasegawa": 1029 in lineup_set,
        "has_harusumi": 1025 in lineup_set,
        "has_waka": has_1036,
        "has_waka_s1": has_1036_s1,
        "has_waka_s2": has_1036_s2,
        "has_nogami": has_1037,
        "has_nogami_s2": has_1037_s2,
        "avg_blind_cost": avg_blind_cost,
        "gold_benchmark": gold_benchmark,
        "is_nogami_extra_day": is_nogami_extra_day,
    }


def calc_minigame_lineup_profile(state: dict, strategy: Optional[dict]) -> dict:
    """
    小游戏流物理建模纯函数（默认 training_flow / 非小游戏流恒返回中性元）：
    - 加法基础值 flat_add：毒岛 1018 + 稻叶 1022(随 minigame_play_cnt 叠层，2★ 上限 9 层)；
    - 乘法百分比 pct_mult：林原 1039(随 minigame_play_cnt 叠层，2★ 上限 9 层) + 绿川 1015 + SR/R 2★；
    - 额外弹跳 extra_jump_add (五十岚 1028)、幸运台增量 lucky_ev_bonus (远野 1042)、叠层复利期权 stack_option_ev (满层/W7 严格归 0)；
    - 皆川 1017 降价额度 price_discount。
    """
    arch_key, _, _ = fast_strategy_archetype(strategy)
    if arch_key != "minigame":
        return {
            "flat_add": 0.0,
            "pct_mult": 1.0,
            "extra_jump_add": 0.0,
            "lucky_ev_bonus": 0.0,
            "stack_option_ev": 0.0,
            "price_discount": 0,
        }

    _, lineup_set, _lv5, _has_hk, _role_scale, _ = build_lineup_talent_readers(state)
    exp_r = infer_exp_round(state)
    week_no = min(7, (max(1, exp_r) - 1) // 7 + 1)
    next_week_trains = 0 if (week_no >= 7 or exp_r >= 48) else (2 if week_no == 6 else (5 if week_no == 3 else 4))

    mg_cids = lineup_set & {1018, 1022, 1039, 1015, 1028, 1042, 1017}
    if not mg_cids:
        w_cfg = (strategy or {}).get("weights") or {}
        return {
            "flat_add": float(w_cfg.get("minigame_flat_add_fallback", 22.0)),
            "pct_mult": float(w_cfg.get("minigame_pct_mult_fallback", 1.22)),
            "extra_jump_add": 0.0,
            "lucky_ev_bonus": 0.0,
            "stack_option_ev": 0.0,
            "price_discount": 0,
        }

    raw_play_cnt = state.get("minigame_play_cnt")
    cur_stacks = max(0, int(raw_play_cnt)) if raw_play_cnt is not None else max(0, week_no - 1)

    flat_add = 0.0
    if 1018 in lineup_set:
        flat_add += (10.0 + 3.75 * (_lv5(1018) - 1)) * _role_scale(1018)
    max_s_1022 = 9 if (1022 in lineup_set and _has_hk(1022, 2)) else 6
    if 1022 in lineup_set:
        st_1022 = min(cur_stacks, max_s_1022)
        flat_add += ((5.0 + 3.75 * (_lv5(1022) - 1)) + 5.0 * st_1022) * _role_scale(1022)

    pct_mult = 1.0
    max_s_1039 = 9 if (1039 in lineup_set and _has_hk(1039, 2)) else 6
    if 1039 in lineup_set:
        st_1039 = min(cur_stacks, max_s_1039)
        pct_mult += ((0.10 + 0.025 * (_lv5(1039) - 1)) + 0.03 * st_1039) * _role_scale(1039)
    if 1015 in lineup_set:
        pct_mult += (0.50 + 0.025 * (_lv5(1015) - 1)) * 0.25 * _role_scale(1015)
    for sr_cid in (1015, 1017, 1018, 1028):
        if sr_cid in lineup_set and _has_hk(sr_cid, 2):
            pct_mult += 0.03

    extra_jump_add = 0.0
    if 1028 in lineup_set:
        lv_1028 = min(2, max(1, _lv5(1028, default=2)))
        extra_jump_add = (5.0 + 2.0 * (lv_1028 - 1)) * _role_scale(1028)

    lucky_ev_bonus = 0.0
    if 1042 in lineup_set:
        lucky_ev_bonus = 20.0 if _has_hk(1042, 2) else 14.0

    stack_option_ev = 0.0
    if next_week_trains > 0 and week_no < 7:
        d_flat = (5.0 * _role_scale(1022)) if (1022 in lineup_set and cur_stacks < max_s_1022) else 0.0
        d_pct = (0.03 * _role_scale(1039)) if (1039 in lineup_set and cur_stacks < max_s_1039) else 0.0
        if d_flat > 0.0 or d_pct > 0.0:
            rem_mg = max(0.0, (7 - week_no) * 1.35)
            stack_option_ev = round(0.72 * rem_mg * (d_flat * pct_mult + d_pct * 105.0), 1)

    price_discount = 0
    if 1017 in lineup_set:
        price_discount = int(round((15.0 + 2.5 * (_lv5(1017) - 1)) * _role_scale(1017)))

    return {
        "flat_add": round(flat_add, 2),
        "pct_mult": round(pct_mult, 4),
        "extra_jump_add": round(extra_jump_add, 2),
        "lucky_ev_bonus": round(lucky_ev_bonus, 1),
        "stack_option_ev": stack_option_ev,
        "price_discount": price_discount,
    }


def _read_char_talent(char_talents: dict, cid: int, tid: int, default: int = 0) -> int:
    """读取 char_talents[cid][tid]，同时兼容 int 与 str 键。"""
    if not isinstance(char_talents, dict):
        return default
    tmap = char_talents.get(cid)
    if tmap is None:
        tmap = char_talents.get(str(cid))
    if not isinstance(tmap, dict):
        return default
    val = tmap.get(tid)
    if val is None:
        val = tmap.get(str(tid))
    if val is None:
        return default
    return int(val)


def _normalize_lineup_id_set(state: dict) -> set[int]:
    """收集阵容 5 人字符 ID（兼容 int 与 str ID）。"""
    lineup_set: set[int] = set()
    for c in (state.get("teammate_char_ids") or []):
        try:
            if c is not None and str(c) != "":
                lineup_set.add(int(c))
        except (TypeError, ValueError):
            continue
    mc = state.get("main_char_id")
    if mc is not None and str(mc) != "":
        try:
            lineup_set.add(int(mc))
        except (TypeError, ValueError):
            pass
    return lineup_set


def get_lineup_ps_threshold(state: dict) -> tuple[int, str]:
    """
    检查本局 5 人阵容中是否存在依赖精力水位触发的核心育成天赋（按官方 characters.json Lv1..Lv7 精确查表）：
    - 望月透 (1012 / 101201)：Lv1=65 / Lv2=63 / Lv3=60 / Lv4=59 / Lv5=57 / Lv6=56 / Lv7=55；
    - 克拉丽丝 (1009 / 100901)：Lv1=60 / Lv2=58 / Lv3=55 / Lv4=53 / Lv5=50 / Lv6=47 / Lv7=45。
    返回 (阈值体力, 提示标签)；若无则返回 (0, "")。
    """
    lineup_set = _normalize_lineup_id_set(state)
    char_talents = state.get("char_talents") or {}
    if 1012 in lineup_set:
        lv_1012 = max(1, min(7, _read_char_talent(char_talents, 1012, 101201, 4)))
        th = MOCHIZUKI_PS_THRESH_BY_LV[lv_1012]
        return th, f"望月{th}体线"
    if 1009 in lineup_set:
        lv_1009 = max(1, min(7, _read_char_talent(char_talents, 1009, 100901, 4)))
        th = CLARICE_PS_THRESH_BY_LV[lv_1009]
        return th, f"克拉丽丝{th}体线"
    return 0, ""


def get_lineup_ps_bonus_thresholds(state: dict) -> list[tuple[int, str]]:
    """
    返回本局 5 人阵容中所有影响训练属性加成的精力阈值（按阈值升序去重）：
    - 望月透 (1012)：核心天赋 101201 (Lv1..7 -> 65..55 体，全表情 +5%/人) + ★2 心结 10122 (>=55 体，主属性底数 +2)；
    - 克拉丽丝 (1009)：核心天赋 100901 (Lv1..7 -> 60..45 体，全表情 +4%/人)。
    """
    lineup_set = _normalize_lineup_id_set(state)
    char_talents = state.get("char_talents") or {}
    by_th: dict[int, list[str]] = {}
    if 1012 in lineup_set:
        lv_1012 = max(1, min(7, _read_char_talent(char_talents, 1012, 101201, 4)))
        th_1012 = MOCHIZUKI_PS_THRESH_BY_LV[lv_1012]
        by_th.setdefault(th_1012, []).append(f"望月{th_1012}体线")
        if _read_char_talent(char_talents, 1012, 10122, 0) > 0 and 55 != th_1012:
            by_th.setdefault(55, []).append("望月★2(55体)")
    if 1009 in lineup_set:
        lv_1009 = max(1, min(7, _read_char_talent(char_talents, 1009, 100901, 4)))
        th_1009 = CLARICE_PS_THRESH_BY_LV[lv_1009]
        by_th.setdefault(th_1009, []).append(f"克拉丽丝{th_1009}体线")
    return [(th, "+".join(lbls)) for th, lbls in sorted(by_th.items())]


def calc_lineup_ps_passive_turn_ev(state: dict, strategy: Optional[dict] = None) -> dict:
    """
    按当前阵容实际合训倍率，精确估算望月(1012) / 克拉丽丝(1009)精力阈值被动断档 1 回合的真实 EV 损失：
    - 2026-12-04 实机日志零误差核销：望月(1012) 0★ 陪练核心天赋 100% 满额生效（不打 7 折），
      且按含主控与经理在内的总人数 N_total = 1 + typical_mates 逐人叠加（ps >= th 额外 +5%/人，
      ★2 心结精力 >=55 额外主属性基础 +2），整体吃 Bingo 独立乘区放大；
    - 克拉丽丝(1009)：精力 >= th 时按总人数全表情基础 Bonus +4%/人；
    - 雪原剧本中后期面板更高，按实测校准 ×1.25（雪灯祭激活再 ×1.18），封顶保持 42.0 / 32.0；ch5 严格不变。
    """
    thresholds = get_lineup_ps_bonus_thresholds(state)
    if not thresholds:
        return {"thresh": 0, "label": "", "char_name": "", "turn_loss_ev": 0.0, "thresholds": []}

    lineup_set = _normalize_lineup_id_set(state)
    char_talents = state.get("char_talents") or {}
    has_1012 = 1012 in lineup_set
    has_1009 = 1009 in lineup_set

    # 估算当前阶段典型合训的裸面板底数（主+副）、拉人后总人数（含主控）与 Bingo 期望倍率
    round_num = int(state.get("round", 1) or 1)
    typical_panel = 36.0 if round_num <= 10 else (47.0 if round_num <= 20 else 54.0)
    has_pull = (1046 in lineup_set) or (1035 in lineup_set)
    typical_total_people = 3.68 if has_pull else 2.50
    bingo_factor = 1.82 if (1007 in lineup_set or 1030 in lineup_set or 1031 in lineup_set) else 1.28

    bliz_mult = 1.0
    if is_blizzard_chapter(state):
        bliz_mult = 1.25
        if bool(state.get("witch_burst")) or (9903300 in (state.get("active_states") or ())):
            bliz_mult *= 1.18

    loss_1012 = 0.0
    th_1012 = 0
    if has_1012:
        lv_1012 = max(1, min(7, _read_char_talent(char_talents, 1012, 101201, 4)))
        th_1012 = MOCHIZUKI_PS_THRESH_BY_LV[lv_1012]
        has_hk2 = _read_char_talent(char_talents, 1012, 10122, 0) > 0
        # 实机零误差核销：精力 >= th 时含主控在内全员每人额外 +5% 表情 Bonus（不打 7 折），整体吃 Bingo 乘区
        emoji_ev = typical_panel * (0.05 * typical_total_people) * bingo_factor
        # ★2 心结：精力 >=55 额外主属性 +2（进 total_bonus 乘区，望月局均值约 2.95x）
        hk2_ev = (2.0 * 2.95) if has_hk2 else 0.0
        loss_1012 = round(max(12.0, min(42.0, (emoji_ev + hk2_ev) * bliz_mult)), 1)

    loss_1009 = 0.0
    th_1009 = 0
    if has_1009:
        lv_1009 = max(1, min(7, _read_char_talent(char_talents, 1009, 100901, 4)))
        th_1009 = CLARICE_PS_THRESH_BY_LV[lv_1009]
        emoji_ev_c = typical_panel * (0.04 * typical_total_people) * bingo_factor
        loss_1009 = round(max(9.0, min(32.0, emoji_ev_c * bliz_mult)), 1)

    if has_1012 and not has_1009:
        return {
            "thresh": th_1012,
            "label": f"望月{th_1012}体线",
            "char_name": "望月",
            "turn_loss_ev": loss_1012,
            "thresholds": thresholds,
        }
    if has_1009 and not has_1012:
        return {
            "thresh": th_1009,
            "label": f"克拉丽丝{th_1009}体线",
            "char_name": "克拉丽丝",
            "turn_loss_ev": loss_1009,
            "thresholds": thresholds,
        }

    # 双精力阈值同队（1012 望月 + 1009 克拉丽丝）：最高门槛防漏算；同线则双被动叠损，异线则按最高线主导断档估值
    if th_1009 > th_1012:
        return {
            "thresh": th_1009,
            "label": f"克拉丽丝{th_1009}体线+望月{th_1012}体线",
            "char_name": "克拉丽丝+望月",
            "turn_loss_ev": loss_1009,
            "thresholds": thresholds,
        }
    if th_1012 == th_1009:
        return {
            "thresh": th_1012,
            "label": f"望月+克拉丽丝{th_1012}体线",
            "char_name": "望月+克拉丽丝",
            "turn_loss_ev": round(min(58.0, loss_1012 + loss_1009), 1),
            "thresholds": thresholds,
        }
    return {
        "thresh": th_1012,
        "label": f"望月{th_1012}体线+克拉丽丝{th_1009}体线",
        "char_name": "望月+克拉丽丝",
        "turn_loss_ev": loss_1012,
        "thresholds": thresholds,
    }


def calc_lineup_teammate_ev(
    state: dict,
    cmd: dict,
    stat_ev: float,
    idx: int,
    props: dict,
    prop_max: dict,
    growth_rates: dict,
    w: dict,
    out_stats: dict | None = None,
    *,
    rem_trains: int | None = None,
    strategy: dict | None = None,
    per_dim_ctx: dict | None = None,
) -> tuple[float, str]:
    """
    根据本局所选 5 名角色（1名主控 initactor + 4名陪练队友 team_mate_map）及其实际天赋/心结等级，
    动态计算『队友训练』（在场同伴数 head_cnt = mate_cnt + is_mgr >= 1）期望收益。
    ⚠️ 核心机制（日志 sc_train_result_end 实测验证）：
    1) 经理在场 (is_mgr=True) 在训练结算中完全视作 1 名在场同伴（与主控组成 >=2 人合训，头顶自带表情气泡）！
       即使按钮上 0 名队友、仅站了经理 (mate_cnt=0, is_mgr=True)，也 100% 触发『队友训练』、希雅拉人（此时场下 4 名队友全空可拉）、
       佐久间主副属性固定加点与全员同表情共鸣 (Bingo)；当 1 名队友 + 经理同框时，直接视为 2 名同伴在场！
    2) 只要触发『队友训练』，5人阵容 (lineup_set) 中所有角色的育成天赋与心结均全局无差别生效，无需该角色本人站在此训练按钮上 (mate_ids)！
       2026-12-04 实机 297 训逐包零误差核销：
       - 望月(1012) 0★ 陪练核心天赋 100% 满额生效（不打 7 折），且按含主控与经理在内的总人数 N_total = min(6, 1 + eff_mates) 逐人累加（常驻 +3%/人，ps>=th 再 +5%/人，合计 +8%/人）；
       - 佐久间(1020) / 龙宫寺(1002) 的主属性固定加点（+3/+2 及概率 +2）同样 0★ 满额生效，且服务端已预先写入 before_bonus_property_tbl (cmd["gains"])，严禁在 flat_main_add 中重复计价！
       - 实机 47 训纯净验证 actual_delta / (total_bonus/100) - before_bonus ≈ 0，不存在额外的表情固定底数加值。
    - 希雅(1046) / 出羽(1035) 在阵容中：任意队友/经理训练均可触发额外拉入 1~3 名场下队友（扩编人数 + 触发多人表情共鸣）
    - 佐久间(1020) / 龙宫寺(1002) 在阵容中：主属性加点已预写入 before_bonus（吃满 total_bonus 乘区），仅 ★2 结算期心结另计
    - 望月(1012) / 克拉丽丝(1009) 在阵容中：全部表情基础 Bonus 满额提升 (+3%~+8%/人，含主控与经理) 及望月★2基础值+2
    - 闪堂(1007) 在阵容中：全部表情一致触发概率提升 (+15%~+25%) 及哭脸/平常脸升级
    - 真崎(1030) / 阵野(1031) 在阵容中：全部表情一致时的额外独立乘区倍率 (+25%~+45%)
    - 澪奈(1001) 在阵容中：队友训练时 Bonus 最终值放大 (+20%~+30%)
    """
    mate_cnt = cmd["mate_count"]
    is_xd_comp = is_blizzard_chapter(state) and bool(cmd.get("has_xiaodeng", False))
    is_mgr = bool(cmd.get("is_manager", False)) or is_xd_comp
    head_cnt = mate_cnt + (1 if is_mgr else 0)
    npc_lbl = "小灯" if is_xd_comp else "经理"
    mate_ids = cmd.get("mate_ids", [])
    main_cid = state.get("main_char_id")
    tm_cids = [c for c in state.get("teammate_char_ids", []) if c != main_cid]
    char_talents = state.get("char_talents", {})

    lineup_set = _normalize_lineup_id_set(state)

    rem_trains_eff = max(0, get_remaining_trains(state) - 1) if rem_trains is None else max(0, int(rem_trains))
    focus_st_tm, focus_bonus_tm = get_active_focus(strategy)
    cap_decay_cfg = float(w.get("cap_proximity_decay_start_ratio", 0.92))

    def _dim_shared_weights(st_id: int) -> tuple[float, float]:
        if per_dim_ctx and st_id in per_dim_ctx:
            d_info = per_dim_ctx[st_id]
            return float(d_info["base_w"]), float(d_info["prox_mult"])
        is_foc = bool(focus_st_tm and st_id == focus_st_tm)
        bw = float((w.get("stat_base_value") or {}).get(str(st_id), 1.0))
        if is_foc:
            bw *= focus_bonus_tm
        cur_v = int(props.get(st_id, 200))
        max_v = int(prop_max.get(st_id, 1600))
        cap_start = max(cap_decay_cfg, 0.94) if is_foc else cap_decay_cfg
        pm = calc_train_cap_proximity_mult(cur_v, max_v, cap_start, rem_trains_eff)
        return bw, pm

    # 辅助：逐维使用 calc_raw_cap_headroom 计算 (base_raw + extra_raw) 联合截断后的真实队友增量 EV，
    # 彻底根治「面板余量 vs 原始底数 2 倍错位」与「主维满顶把副维拉低 keep_ratio 误扣」问题
    def _eval_per_dim_teammate_ev(
        s_mult: float,
        f_main: float,
        f_sub: float,
    ) -> tuple[float, int, int]:
        gains_map = cmd.get("gains") or {}
        if not gains_map:
            est_raw = int(round((cmd.get("total_stat_gain", 0) + (f_main + f_sub) * 0.85) * s_mult + f_main + f_sub))
            return stat_ev * s_mult, est_raw, 0
        m_st = 100 + idx
        s_st = FACILITY_STAT_TOPOLOGY.get(idx, (m_st, 104))[1]
        dim_ids = sorted(
            {int(k) for k in gains_map.keys()}
            | ({m_st} if f_main > 0.0 else set())
            | ({s_st} if f_sub > 0.0 else set())
        )
        nat_base_total = 0.0
        dim_rows = []
        for st_id in dim_ids:
            cur_v = int(props.get(st_id, 200))
            max_v = int(prop_max.get(st_id, 1600))
            raw_room = float(calc_raw_cap_headroom(cur_v, max_v))
            raw_g = float(gains_map.get(st_id, gains_map.get(str(st_id), 0.0)))
            base_eff = min(raw_g, raw_room)
            extra_room = max(0.0, raw_room - base_eff)
            f_add = f_main if st_id == m_st else (f_sub if st_id == s_st else 0.0)
            raw_mult_st = raw_g * s_mult
            raw_flat_st = f_add * (1.0 + 0.85 * s_mult)
            raw_extra_st = raw_mult_st + raw_flat_st
            real_extra_st = min(raw_extra_st, extra_room)
            wasted_st = max(0.0, raw_extra_st - real_extra_st)
            bw, pm = _dim_shared_weights(st_id)
            if per_dim_ctx and st_id in per_dim_ctx:
                base_ev_st = float(per_dim_ctx[st_id]["base_ev"])
            else:
                w_1200_b = calc_1200_marginal_weight(st_id, props, prop_max, rem_trains_eff, raw_gain=base_eff)
                base_ev_st = base_eff * bw * w_1200_b * pm
            nat_base_total += base_ev_st
            dim_rows.append((
                st_id, base_eff, extra_room, raw_mult_st, raw_flat_st,
                real_extra_st, wasted_st, bw, pm, base_ev_st,
            ))

        # 正式训练路径 (per_dim_ctx) 直接逐维做总有效产出与基础有效产出的精确差分；
        # 外部单独探针调用（如测试传 stat_ev=10000.0 反推倍率）按各维独立截断比例对基础乘区等比映射，仍保持各维互不干扰。
        use_probe_scale = (
            per_dim_ctx is None
            and nat_base_total > 1e-6
            and stat_ev > 0.0
            and abs(stat_ev - nat_base_total) / nat_base_total > 0.25
        )
        probe_scale = (stat_ev / nat_base_total) if use_probe_scale else 1.0

        total_extra_ev = 0.0
        total_real_extra = 0.0
        total_wasted = 0.0
        for (
            st_id, base_eff, extra_room, raw_mult_st, raw_flat_st,
            real_extra_st, wasted_st, bw, pm, base_ev_st,
        ) in dim_rows:
            total_real_extra += real_extra_st
            total_wasted += wasted_st
            if real_extra_st <= 0.0 or pm <= 0.0 or bw <= 0.0:
                continue
            if use_probe_scale:
                kept_mult_st = min(raw_mult_st, extra_room)
                rem_after_mult = max(0.0, extra_room - kept_mult_st)
                kept_flat_st = min(raw_flat_st, rem_after_mult)
                mult_keep_ratio = (kept_mult_st / raw_mult_st) if raw_mult_st > 1e-6 else 0.0
                mult_ev_st = base_ev_st * probe_scale * s_mult * mult_keep_ratio
                flat_ev_st = 0.0
                if kept_flat_st > 0.0:
                    w_1200_f = calc_1200_marginal_weight(
                        st_id, props, prop_max, rem_trains_eff, raw_gain=base_eff + kept_mult_st + kept_flat_st
                    )
                    flat_ev_st = kept_flat_st * bw * w_1200_f * pm
                total_extra_ev += mult_ev_st + flat_ev_st
            else:
                tot_eff_st = base_eff + real_extra_st
                w_1200_tot = calc_1200_marginal_weight(
                    st_id, props, prop_max, rem_trains_eff, raw_gain=tot_eff_st
                )
                tot_ev_st = tot_eff_st * bw * w_1200_tot * pm
                total_extra_ev += max(0.0, tot_ev_st - base_ev_st)
        return total_extra_ev, int(round(total_real_extra)), int(round(total_wasted))

    # 若尚未从日志解析出 5 人阵容，则回退到校准后的基础人数模型
    has_tongxin = 420 in state.get("active_states", set())
    if not lineup_set:
        mult_map = w.get("teammate_skill_mult_by_count", {"1": 1.15, "2": 1.75, "3": 2.45, "4": 2.85})
        skill_mult = float(mult_map.get(str(min(4, max(1, head_cnt))), 2.45)) + (0.05 * head_cnt if has_tongxin else 0.0)
        mate_skill_ev, est_extra_stat, wasted_stat = _eval_per_dim_teammate_ev(skill_mult, 0.0, 0.0)
        synergy = w.get("teammate_3plus_synergy_bonus", 0.0) if head_cnt >= 3 else 0.0
        mate_growth_ev = mate_cnt * float(w.get("teammate_head_bonus", 0.0)) + synergy
        tx_tag = "·🧧同心" if has_tongxin else ""
        waste_tag = f"·⚠️溢{wasted_stat}" if wasted_stat >= 15 else ""
        lbl = f"{npc_lbl}合训" if (mate_cnt == 0 and is_mgr) else f"队友×{head_cnt}"
        if out_stats is not None:
            out_stats["est_extra_stat"] = est_extra_stat
            out_stats["exp_bonus_pct"] = round((1.0 + skill_mult) * 100.0, 1)
        return mate_skill_ev + mate_growth_ev, f"👥{lbl}(+{est_extra_stat}{tx_tag}{waste_tag})"

    ps = state.get("ps", 130)
    if mate_ids:
        on_btn_names = [get_char_short_name(mid) for mid in mate_ids]
        if is_mgr:
            on_btn_names.append(npc_lbl)
    elif mate_cnt > 0:
        on_btn_names = [f"队友×{mate_cnt}" + (f"+{npc_lbl}" if is_mgr else "")]
    else:
        on_btn_names = [f"{npc_lbl}合训"]
    tag_notes = []

    def _get_talent_lv(cid: int, tid: int, default: int = 5) -> int:
        return _read_char_talent(char_talents, cid, tid, default)

    def _has_hk(cid: int, hk_idx: int) -> bool:
        # 5位 ID (如 10461, 10462) 为星级心结
        return _read_char_talent(char_talents, cid, cid * 10 + hk_idx, 0) > 0

    def _role_scale(cid: int) -> float:
        if cid == main_cid:
            return 1.0
        # 陪练位置严格按 characters.json 的 as_teammate_ratio [70, 75, 80, 85, 90] 折算，与是否在按钮上无关
        lv = _get_talent_lv(cid, cid * 100 + 1, 5)
        return {1: 0.70, 2: 0.75, 3: 0.80, 4: 0.85, 5: 0.90}.get(min(5, max(1, lv)), 0.85)

    # 1. 希雅(1046) / 出羽(1035) 在 5 人阵容中时，任意有队友或经理的训练均可触发技能额外拉场下队友进场
    # 注意：仅站经理 (mate_cnt=0, is_mgr=True) 时，场下 4 名队友全部空闲 (bench_avail=4)，拉人空间最大！
    bench_avail = max(0, 4 - mate_cnt)
    exp_pulled = 0.0
    prob_pull_any = 0.0
    prob_reach_3plus = 1.0 if head_cnt >= 3 else 0.0
    extra_pull_bonus_pct = 0.0

    if 1046 in lineup_set and bench_avail > 0:
        lv_1046 = _get_talent_lv(1046, 104601, 5)
        scale_1046 = _role_scale(1046)
        # Lv1~Lv7 总触发率 50%~70%（拆分为拉 1 人与拉 2+ 人）
        p1_table = {1: 0.30, 2: 0.33, 3: 0.35, 4: 0.40, 5: 0.43, 6: 0.45, 7: 0.50}
        p1 = p1_table.get(lv_1046, 0.43) * scale_1046
        p2 = 0.20 * scale_1046
        hk1_1046 = _has_hk(1046, 1)
        hk2_1046 = _has_hk(1046, 2)
        if head_cnt == 1 and hk1_1046:
            # ★1 心结：如果训练中只有 1 个同伴，最少会额外增加 1 个队友
            p1_eff = max(p1, 0.65 * scale_1046 / 0.85 if scale_1046 < 1.0 else 0.75)
            p2_eff = p2
        else:
            p1_eff, p2_eff = p1, p2

        prob_pull_any = min(1.0, p1_eff + p2_eff)
        max_pull_cap = 3 if hk2_1046 else 2
        raw_pulled = p1_eff * min(1, bench_avail) + p2_eff * min(max_pull_cap, bench_avail)
        exp_pulled += raw_pulled
        if head_cnt == 2:
            prob_reach_3plus = max(prob_reach_3plus, prob_pull_any)
        elif head_cnt == 1:
            prob_reach_3plus = max(prob_reach_3plus, p2_eff)

        if hk1_1046:
            extra_pull_bonus_pct += exp_pulled * 0.10 * scale_1046
        if hk2_1046:
            extra_pull_bonus_pct += (head_cnt + exp_pulled) * 0.05 * scale_1046
        tag_notes.append(f"希雅拉人(期望{head_cnt}➔{head_cnt+exp_pulled:.1f}人)")

    if 1035 in lineup_set and bench_avail > 0:
        lv_1035 = _get_talent_lv(1035, 103501, 5)
        scale_1035 = _role_scale(1035)
        p_1035 = (0.50 + 0.05 * (min(5, max(1, lv_1035)) - 1)) * scale_1035
        pulled_1035 = min(float(bench_avail) - exp_pulled, p_1035 * min(1.6, float(bench_avail)))
        if pulled_1035 > 0:
            exp_pulled += pulled_1035
            prob_pull_any = max(prob_pull_any, min(1.0, p_1035))
            if head_cnt == 2:
                prob_reach_3plus = max(prob_reach_3plus, min(1.0, p_1035))
            elif head_cnt == 1:
                prob_reach_3plus = max(prob_reach_3plus, min(1.0, p_1035 * 0.45))
            tag_notes.append(f"出羽拉人(+{pulled_1035:.1f}人)")

    eff_mates = min(5.0, head_cnt + exp_pulled)
    eff_total_people = min(6.0, 1.0 + eff_mates)  # 含主控 + 同伴 + 拉人 + 经理（实机 multi=285 对应 6 人满编）

    # 2. 队友训练专属『主/副属性基础加值』（2026-12-04 实机日志零误差核销纠偏）：
    #    - 实机 47 训无 1200 折半纯净回合验证 actual_delta / (total_bonus/100) - before_bonus ≈ 0，
    #      不存在结算期额外的表情固定底数加值；
    #    - 佐久间(1020) 与龙宫寺(1002) 核心天赋的固定主属性加点（+3/+2 及概率 +2）已由服务端预先写入
    #      before_bonus_property_tbl (即 cmd["gains"])，严禁在此重复累加造成双重计价！
    #    - 仅保留尚未证实预写入预览面板的高星心结附加值。
    flat_main_add = 0.0
    flat_sub_add = 0.0
    if 1020 in lineup_set and _has_hk(1020, 2):
        flat_sub_add += 0.50 * 2.0
    if 1012 in lineup_set and ps >= 55 and _has_hk(1012, 2):
        flat_main_add += 2.0

    # 3. 计算表情基础 Bonus 与『全部表情一致』(Bingo) 独立总乘区期望倍率（2026-12-04 297 训实机零误差核销）：
    # 实机底层结算铁律：total_bonus = (1 + base_emoji_bonus) × (bingo_mult if Bingo else 1.0)
    # base_emoji_bonus 按含主控与经理在内的总人数 N_total = min(6, 1 + eff_mates) 逐人累加：
    # - 每人裸表情基础 Bonus 均值 ≈ 9.5%（实机 0%/10%/20% 三档均值）；
    # - 望月透(1012) 0★ 陪练 100% 满额生效（不打 7 折）：常驻 +3%/人，ps>=th 再 +5%/人（合计 +8%/人）；
    # - 克拉丽丝(1009) 同源按总人数满额 +4%/人（ps>=th）；百目鬼(1013) ★2 周六加训 +5%/人；同心护符 +5%/人。
    per_person_bonus = 0.095 + (0.05 if has_tongxin else 0.0)
    if 1012 in lineup_set:
        lv_1012 = max(1, min(7, int(_get_talent_lv(1012, 101201, 4))))
        ps_thresh = MOCHIZUKI_PS_THRESH_BY_LV[lv_1012]
        per_person_bonus += 0.03 + (0.05 if ps >= ps_thresh else 0.0)
    if 1009 in lineup_set:
        lv_1009 = max(1, min(7, int(_get_talent_lv(1009, 100901, 5))))
        ps_thresh_1009 = CLARICE_PS_THRESH_BY_LV[lv_1009]
        if ps >= ps_thresh_1009:
            per_person_bonus += 0.04
    if 1013 in lineup_set and (state.get("weekend_train") or state.get("round_type") == 2) and _has_hk(1013, 2):
        # 百目鬼 ★2 心结：在周六加训中，全部表情属性加成额外 +5%（★1/★2 的固定加点已包含在面板基础值中）
        per_person_bonus += 0.05

    base_emoji_bonus = eff_total_people * per_person_bonus + extra_pull_bonus_pct

    # 『全部表情一致』(Bingo)：主控 + 至少 1 名同伴（队友或经理，总人数 >= 2）即可触发全员同表情共鸣
    # 713 训实机双向验真（无闪堂 N=236 + 含闪堂 ch6_pull N=477）：Bingo 率随人数严格单调递减，
    # hc>=3 回归 0.24 后无闪堂（实测 23.5%）与含闪堂（0.24 + 0.245~0.28 ≈ 49%~52%，实测 51.1%）双双对齐
    if head_cnt == 1:
        base_align_prob = 0.31
    elif head_cnt == 2:
        base_align_prob = 0.29
    else:
        base_align_prob = 0.24
    if 1007 in lineup_set:
        scale_1007 = _role_scale(1007)
        lv_1007 = _get_talent_lv(1007, 100701, 5)
        shantang_prob = (0.20 + 0.025 * (min(7, max(1, lv_1007)) - 1)) * scale_1007
        if _has_hk(1007, 1):
            shantang_prob += 0.06 * scale_1007
        base_align_prob = min(0.85, base_align_prob + shantang_prob)
        tag_notes.append("闪堂锁同表情")

    # 实机 multi = 225/245/265/285 对应随人数递增的 Bingo 总乘区，叠加真崎(1030)/阵野(1031)
    bingo_mult = 1.65 + 0.17 * max(0.0, eff_mates - 1.0)
    if 1030 in lineup_set:
        scale_1030 = _role_scale(1030)
        lv_1030 = _get_talent_lv(1030, 103001, 5)
        masaki_mult = (0.22 + 0.025 * (min(7, max(1, lv_1030)) - 1) + (0.10 if _has_hk(1030, 2) else 0.0)) * scale_1030
        bingo_mult += masaki_mult
        tag_notes.append("真崎高倍率")
    if 1031 in lineup_set:
        scale_1031 = _role_scale(1031)
        lv_1031 = _get_talent_lv(1031, 103101, 5)
        bingo_mult += (0.22 + 0.025 * (min(7, max(1, lv_1031)) - 1)) * scale_1031

    exp_total_mult = (1.0 + base_emoji_bonus) * (1.0 + base_align_prob * (bingo_mult - 1.0))
    skill_mult = max(0.0, exp_total_mult - 1.0)

    if 1001 in lineup_set:
        lv_1001 = _get_talent_lv(1001, 100101, 5)
        skill_mult *= 1.0 + (0.20 + 0.025 * (min(5, max(1, lv_1001)) - 1)) * _role_scale(1001)

    # 佐久间/望月/表情固定加点属于训练基础值 (train_main_property_add)，同样吃 total_bonus 乘区放大，
    # 由 _eval_per_dim_teammate_ev 逐维按 calc_raw_cap_headroom 联合截断并乘共享单维权重。
    mate_skill_ev, est_extra_stat, wasted_stat = _eval_per_dim_teammate_ev(
        skill_mult, flat_main_add, flat_sub_add
    )

    # 4. 陪练队友自身涨属性不计入主控评价分（百分百通关前提下权重归零，默认 0.0）
    head_bonus = float(w.get("teammate_head_bonus", 0.0))
    synergy_3plus = float(w.get("teammate_3plus_synergy_bonus", 0.0)) * prob_reach_3plus
    effective_growth_mates = mate_cnt + exp_pulled * 0.85
    mate_growth_ev = effective_growth_mates * head_bonus + synergy_3plus

    total_mate_ev = mate_skill_ev + mate_growth_ev
    names_str = "/".join(on_btn_names)
    pull_badge = "·拉人" if exp_pulled > 0 else ""
    tx_badge = "·🧧同心" if has_tongxin else ""
    waste_badge = f"·⚠️溢{wasted_stat}" if wasted_stat >= 15 else ""
    if out_stats is not None:
        out_stats["est_extra_stat"] = est_extra_stat
        out_stats["exp_bonus_pct"] = round((1.0 + skill_mult) * 100.0, 1)
    return (
        total_mate_ev,
        f"👥{names_str}(+{est_extra_stat}{pull_badge}{tx_badge}{waste_badge})",
    )


def get_passive_sat_allowance(
    state: dict,
    strategy: Optional[dict] = None,
    *,
    include_friday_nogami: bool = True,
) -> float:
    """
    计算每周固定被动金币补助（周六补助多状态独立叠加 + 餐车 Lv.3 常驻 + 非训练流和泉/野上周期进账）：
    - 状态补助（全流派通用，181 局全库实锤不同 ID 独立叠加）：
      state_id=502(+140) / 324(+120) / 492(+110) / 323(+80) / 322(+40)；
    - 角色固有周期进账（仅在显式非训练流策略时叠加，严守 training_flow / strategy=None 0.000 零漂移）：
      * 1004 和泉香织：每周六 +25..40（2★ 心结 10042 再 +20），按主控 1.0 / 陪练 Lv1..5 (0.70..0.90) 折算；
      * 1037 野上泷：每周五额外出行 +15..25，按主控 / 陪练折算（include_friday_nogami=False 时不用于抵扣周六 #82 底仓）。
    """
    act_st = state.get("active_states") or ()
    base_sat = 0.0
    for _sid, _bonus in ((502, 140.0), (324, 120.0), (492, 110.0), (323, 80.0), (322, 40.0)):
        if _sid in act_st:
            base_sat += _bonus
    # 雪原餐车 Lv.3 常驻被动（9910303→9406513）：此后每个周六开局自动固定 +30 金（严守老剧本 ch5 零变更）
    if is_blizzard_chapter(state) and blizzard_has_building_lv(state, 22, 3):
        base_sat += float(BLIZZARD_BUILDING_LV3_PASSIVES[22]["sat_gold_bonus"])
    arch_key, _, _ = fast_strategy_archetype(strategy)
    if arch_key == "training":
        return base_sat

    main_cid = state.get("main_char_id")
    lineup_set = {int(c) for c in (state.get("teammate_char_ids") or []) if c}
    if main_cid:
        lineup_set.add(int(main_cid))
    need_1004 = 1004 in lineup_set
    need_1037 = include_friday_nogami and (1037 in lineup_set)
    if (not need_1004) and (not need_1037):
        return base_sat

    char_talents = state.get("char_talents") or {}

    def _tmap(cid: int) -> dict:
        return char_talents.get(cid) or char_talents.get(str(cid)) or {}

    def _core_lv(cid: int, default: int = 5) -> int:
        tm = _tmap(cid)
        tid = cid * 100 + 1
        raw = tm.get(tid, tm.get(str(tid), default))
        return max(1, min(7, int(raw or default)))

    def _role_scale_sat(cid: int) -> float:
        if main_cid and int(main_cid) == cid:
            return 1.0
        lv = _core_lv(cid, 5)
        return {1: 0.70, 2: 0.75, 3: 0.80, 4: 0.85, 5: 0.90}.get(min(5, max(1, lv)), 0.85)

    extra = 0.0
    if need_1004:
        lv_1004 = _core_lv(1004, 5)
        izumi_base = {1: 25.0, 2: 28.0, 3: 30.0, 4: 32.0, 5: 35.0, 6: 37.0, 7: 40.0}[lv_1004]
        tm_1004 = _tmap(1004)
        has_s2_1004 = int(tm_1004.get(10042, tm_1004.get("10042", 0)) or 0) > 0
        extra += (izumi_base + (20.0 if has_s2_1004 else 0.0)) * _role_scale_sat(1004)
    if need_1037:
        lv_1037 = _core_lv(1037, 5)
        nogami_base = {1: 15.0, 2: 17.0, 3: 19.0, 4: 20.0, 5: 22.0, 6: 24.0, 7: 25.0}[lv_1037]
        extra += nogami_base * _role_scale_sat(1037)
    return round(base_sat + extra, 1)


def get_weekday_gold_reserve(state: dict, strategy: Optional[dict] = None) -> tuple[int, str]:
    """
    计算平日训练回合进入本周六（或完成 650 金任务）前必须稳保的最低金币底仓 (reserve_gold, reason)：
    1. 650 金任务未达标期（active_gold_task status==1 且 exp_r <= deadline_round）：
       扣除截止前固定比赛 (+70×N)、周六补助与 R10 集训 (+30) 后，剩余目标额为硬底仓；
    2. 本局尚未出现/购入 #82 彩蛋笔记（单局限 1 次）且仍处于有效刷新窗口内：
       - 常规无野上阵容：仅第 1~4 周（week_no <= 4）周末会刷新 #82，进入本周六前需稳保 >= 120 金
         （仅扣除 100% 必拿的周六补助与周一赛前即将开赛 +70 金；R10 集训为三选一且绝大多数局面刚需 +30 体，
          严禁按固定 +30 金提前透支抵扣底仓导致与次日 +30 体前瞻双重记账）；第 5 周起底仓归零；
       - 含 1037 野上 泷 阵容：额外拥有第 5 周周五(R33)与第 6 周周五(R40)额外出行窗口（exp_r <= 40），W5~W6 平日进入周五前需实打实留足 120 金（周六补助周五尚未到账，不抵扣）；
    3. 已见过/买过 #82 彩蛋笔记或已过有效窗口（且无 650 金任务）时，底仓为 0。
    """
    exp_r = infer_exp_round(state)
    week_no = min(7, (exp_r - 1) // 7 + 1)
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1
    sat_allow = int(round(get_passive_sat_allowance(state, strategy=strategy)))
    has_nogami = has_nogami_in_lineup(state)

    task_reserve = 0
    task_reserve_label = "650金任务"
    gold_task = get_active_gold_hold_task(state)
    is_bliz_res = is_blizzard_chapter(state)
    if (
        gold_task
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    ):
        deadline_r = int(gold_task.get("deadline_round", 31) or 31)
        target = int(gold_task.get("target", gold_task.get("target_gold", 650)) or 650)
        tid_res = int(gold_task.get("id", 0) or 0)
        is_ryuguji_res = (tid_res in (0, 113, 114, 115, 116)) or str(gold_task.get("reward_mode") or "").startswith("ryuguji")
        if is_ryuguji_res and deadline_r <= 31:
            match_rs: tuple[int, ...] = (8, 15, 29)
            sat_rs: tuple[int, ...] = (6, 13, 20, 27)
        else:
            match_rs = (15, 29, 43) if is_bliz_res else (8, 15, 29, 36, 43)
            sat_rs = (6, 13, 20, 27, 34, 41)
            task_reserve_label = str(gold_task.get("name") or f"攒{target}金心愿")
        passive_match = sum(70 for mr in match_rs if exp_r <= mr <= deadline_r)
        passive_sat = sum(sat_allow for sr in sat_rs if exp_r < sr <= deadline_r) if sat_allow > 0 else 0
        # 与 keep_gold.py / 笔记底仓同源：R10 集训为三选一且绝大多数局面刚需 +30 体，严禁按固定 +30 金预支抵扣底仓
        task_reserve = max(0, target - passive_match - passive_sat)

    note_reserve = 0
    if is_bliz_res and int(state.get("chapter_cfg_id", 7) or 7) == 7 and exp_r >= 41:
        return (task_reserve, task_reserve_label) if task_reserve > 0 else (0, "")
    if not is_note_egg_exhausted(state):
        if is_bliz_res:
            # 雪原新剧本 W1~W6 周末均会刷 30052 笔记彩蛋（R15/R29 为比赛日 +70 金，R8/R36 为暴风雪 +0 比赛金）：
            # - 无野上：W1~W6 平日进入本周末前均守 120 金底仓（扣本周末必发周六补助与周一赛前即将开赛 +70 金）；
            # - 含野上：W5/W6 周五(R33/R40)额外出行早于周六补助，W5~W6 平日不扣 sat_pending，仅扣赛前即将开赛 +70 金。
            if week_no <= 6:
                fixed_before_sat = 70 if exp_r in (15, 29) else 0
                if has_nogami and week_no >= 5 and exp_r <= 40:
                    note_reserve = max(0, 120 - fixed_before_sat)
                else:
                    sat_pending = sat_allow if day_idx < 5 else 0
                    note_reserve = max(0, 120 - sat_pending - fixed_before_sat)
        elif week_no <= 4:
            sat_pending = sat_allow if day_idx < 5 else 0
            # 周一比赛日赛前逛店时即将开赛固定 +70 金
            fixed_before_sat = 70 if exp_r in (8, 15) else 0
            note_reserve = max(0, 120 - sat_pending - fixed_before_sat)
        elif has_nogami and exp_r <= 40:
            # 老剧本 W5(R29~R33) / W6(R36~R40) 含野上阵容：周五野上额外出行仍可能刷出 #82（周六补助尚未入账，故不扣 sat_pending）
            note_reserve = 120

    if task_reserve > 0 and task_reserve >= note_reserve:
        return task_reserve, task_reserve_label
    if note_reserve > 0:
        return note_reserve, "攒120金笔记"
    return 0, ""


def calc_nogami_weekday_gasha_mult(state: dict) -> float:
    """非扭蛋流（如训练流带野上）在野上平日额外出行日时，按野上自身天赋/星级计算单颗属性蛋倍率。"""
    _, lineup_set, _, _has_hk, _role_scale, _ = build_lineup_talent_readers(state)
    mult = 1.0
    if 1037 in lineup_set:
        s_1037 = _role_scale(1037)
        if int(state.get("gasha_select_cnt", 0) or 0) == 0 or bool(state.get("gasha_is_special")):
            mult += 0.25 * s_1037
        if _has_hk(1037, 2):
            mult += 0.60 * s_1037
        elif _has_hk(1037, 1):
            mult += 0.40 * s_1037
    elif bool(state.get("gasha_is_special")):
        mult += 0.25
    return round(min(2.0, max(1.0, mult)), 4)


@dataclass(frozen=True)
class TurnContext:
    """只读横切回合上下文（单源封装剧本/回合/流派/核心阵容与周五/刷店日历判定，DAG L2）。"""

    is_bliz: bool
    chapter_cfg_id: int
    arch_key: str
    exp_round: int
    is_shop_refresh_eve: bool
    is_bliz_weekday_pre_refresh_eve: bool
    is_fixed_shop_refresh_weekday: bool
    is_clearance: bool
    is_week_last_weekday: bool
    is_week_last_train: bool
    is_fri_before_sat_dm: bool
    is_regular_w1_w5_fri: bool
    is_bliz_work_fri: bool
    has_dm: bool
    has_nogami: bool
    lineup_ps_thresholds: tuple[tuple[int, str], ...]


def build_turn_context(
    state: Optional[dict],
    strategy: Optional[dict] = None,
    *,
    is_sat_train: bool = False,
    exp_round: Optional[int] = None,
) -> TurnContext:
    """构造单源只读 TurnContext，统一收口剧本章节、周五集合、刷店前夜与核心阵容判定。"""
    st = state if isinstance(state, dict) else {}
    is_bliz = is_blizzard_chapter(st)
    cid = get_chapter_cfg_id(st)
    arch_key, _, _ = fast_strategy_archetype(strategy)
    exp_r = (infer_exp_round(st) if st else 0) if exp_round is None else int(exp_round)
    has_dm = has_doumeki_in_lineup(st)
    has_nogami = has_nogami_in_lineup(st)
    is_wk_last_wd = exp_r in week_last_weekday_rounds_for_state(st)
    is_fri_dm = (not is_sat_train) and has_dm and is_wk_last_wd
    if is_sat_train:
        is_wk_last_tr = True
    elif has_dm:
        is_wk_last_tr = (exp_r == 40) if (is_bliz and cid == 7) else (exp_r == 46)
    else:
        is_wk_last_tr = is_wk_last_wd
    return TurnContext(
        is_bliz=is_bliz,
        chapter_cfg_id=cid,
        arch_key=arch_key,
        exp_round=exp_r,
        is_shop_refresh_eve=is_shop_refresh_eve(st, exp_r=exp_r),
        is_bliz_weekday_pre_refresh_eve=is_bliz_weekday_pre_refresh_eve(st, exp_r=exp_r),
        is_fixed_shop_refresh_weekday=is_fixed_shop_refresh_weekday(exp_r),
        is_clearance=is_final_clearance_round(st, exp_r=exp_r),
        is_week_last_weekday=is_wk_last_wd,
        is_week_last_train=is_wk_last_tr,
        is_fri_before_sat_dm=is_fri_dm,
        is_regular_w1_w5_fri=is_regular_w1_w5_friday(exp_r),
        is_bliz_work_fri=is_bliz and (exp_r in blizzard_work_friday_rounds_for_state(st)),
        has_dm=has_dm,
        has_nogami=has_nogami,
        lineup_ps_thresholds=tuple(get_lineup_ps_bonus_thresholds(st)),
    )
