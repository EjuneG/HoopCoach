#!/usr/bin/env python3
"""
ev_engine.py — 平日训练 EV 评分、剧情事件决策、周末双步 DP 与商店寻优引擎。
单向分层 L3c：仅依赖标准库、edu_log_parser、coach_catalogs、edu_state_machine 与 equipment_advisor。
"""

from __future__ import annotations

import html
import json
import math
import re
from typing import Callable, Optional

from coach_catalogs import (
    CHARACTER_DB,
    CLARICE_PS_THRESH_BY_LV,
    DEFAULT_P5_FACILITY_WEIGHTS,
    FACILITY_MAIN_DELTA_IDX6,
    FACILITY_MAIN_DELTA_NORMAL,
    FACILITY_PS_COST_DELTA_NORMAL,
    FACILITY_PS_HEAL_DELTA_IDX6,
    FACILITY_STAT_TOPOLOGY,
    FACILITY_SUB_DELTA_IDX6,
    FACILITY_SUB_DELTA_NORMAL,
    FACILITY_UPGRADE_STEPS,
    FIXED_STAT_BASE_W,
    GASHAPON_CFG_NOTES,
    KNOWN_EVENT_NOTES,
    MINIGAME_CFG_CATALOG,
    MOCHIZUKI_PS_THRESH_BY_LV,
    NON_CRIT_EQUIPMENT_IDS,
    SHOP_BUFF_STATE_META,
    SHORT_STAT_NAMES,
    BLIZZARD_BUILDING_ID_META,
    BLIZZARD_BUILDING_LV3_PASSIVES,
    BLIZZARD_BUILDING_UPGRADE_COSTS,
    BLIZZARD_BUILDING_UPGRADE_REWARDS,
    BLIZZARD_CHAPTER_IDS,
    BLIZZARD_COURT_TRAIN_BONUS_BY_LV,
    BLIZZARD_CROSS_BUILDING_LINKS,
    BLIZZARD_LAMP_3STAR_GIFTS,
    BLIZZARD_LAMP_EQUIP_ID,
    BLIZZARD_LAMP_META,
    BLIZZARD_MATERIAL_TO_BUILDING,
    BLIZZARD_MODES,
    BLIZZARD_NOTE_EGG_CFG_IDS,
    BLIZZARD_ROUNDS,
    BLIZZARD_STORE_FREE_GIFT_ID,
    BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
    BLIZZARD_STORE_ITEM_CATALOG,
    BLIZZARD_STORE_REFRESH_ROUNDS,
    BLIZZARD_TARGET_THRESHOLDS,
    BLIZZARD_TEMP_TIERS,
    BLIZZARD_WEEKEND_BUILDINGS,
    BLIZZARD_WEEKEND_OPTIONS,
    STAT_NAMES,
    STAT_NAME_TO_ID,
    STORE_ITEM_CATALOG,
    TRAIN_NAMES,
    apply_blizzard_ppa,
    get_active_focus,
    get_blizzard_building_cost,
    get_blizzard_material_building,
    get_blizzard_mode,
    get_blizzard_target_threshold,
    get_blizzard_temp_tier,
    get_char_rec_stats,
    get_char_short_name,
    get_equip_pref_stat,
    get_equip_pref_stat_by_name,
    get_strategy_meta,
    get_whistle_awake_level,
    load_strategy,
    resolve_blizzard_gashapon_base_and_tier,
    resolve_blizzard_gashapon_base_id,
)
from edu_log_parser import apply_facility_book_purchase
from edu_state_machine import (
    clone_state_snapshot,
    get_ps_max,
    get_temperature_tier,
    infer_exp_round,
    is_blizzard_chapter,
    is_special_event_gasha_pool,
)

# 本地内部兼容绑定（避免模块内改写大量已有引用）
_get_equip_pref_stat = get_equip_pref_stat
_get_equip_pref_stat_by_name = get_equip_pref_stat_by_name
_get_whistle_awake_level = get_whistle_awake_level
_MOCHIZUKI_PS_THRESH_BY_LV = MOCHIZUKI_PS_THRESH_BY_LV
_CLARICE_PS_THRESH_BY_LV = CLARICE_PS_THRESH_BY_LV
_apply_facility_book_purchase = apply_facility_book_purchase

# ---------------------------------------------------------------------------
# 雪原越冬合训（blizzard, chapter_cfg_id ∈ {6, 7}）专属纯辅助与策略模块
# 严守红线：仅在 is_blizzard_chapter(state) 为 True 时激活，老剧本 ch5 严格零漂移！
# ---------------------------------------------------------------------------
_BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7 = (
    1, 2, 3, 4, 5,
    8, 9, 10, 11, 12,
    16, 17, 18, 19,
    22, 23, 24, 25, 26,
    30, 31, 32, 33,
    36, 37, 38, 39, 40,
)
_BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 = _BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7 + (44, 46)
_BLIZZARD_SAT_ROUNDS_CH7 = (6, 13, 20, 27, 34, 41)
_BLIZZARD_SAT_ROUNDS_CH6 = (6, 13, 20, 27, 34, 41, 48)
_BLIZZARD_CANON_TO_NATIVE_ACT = {
    (1, 13): (9, 102),
    (1, 14): (9, 103),
    (8, 19): (10, 104),
    (8, 20): (10, 105),
    (3, 6): (11, 106),
    (6, 17): (12, 17),
}


def _is_non_crit_equip(cfg_id: int, state: Optional[dict] = None) -> bool:
    """判断器材是否属于不可暴击友人/辅助卡（雪原下同步排除 11010 薪火之灯；ch5 零变更）。"""
    cid = int(cfg_id or 0)
    if cid in NON_CRIT_EQUIPMENT_IDS:
        return True
    if state is not None and is_blizzard_chapter(state) and cid == BLIZZARD_LAMP_EQUIP_ID:
        return True
    return False


def is_store_item_buyable(item: Optional[dict]) -> bool:
    """判定商店货架项当前是否可购买（库存 > 0 且未被雪原低温冰封 frozen=True；老剧本 ch5 恒为 False）。"""
    if not isinstance(item, dict):
        return False
    return int(item.get("num", 0) or 0) > 0 and not bool(item.get("frozen", False))


def _get_store_item_meta(iid: int, state: Optional[dict] = None) -> Optional[dict]:
    """按剧本隔离读取商店道具目录：雪原只查 BLIZZARD_STORE_ITEM_CATALOG（未收录 31xxx 严禁错映老表）。"""
    iid_i = int(iid or 0)
    if state is not None and is_blizzard_chapter(state):
        return BLIZZARD_STORE_ITEM_CATALOG.get(iid_i)
    return STORE_ITEM_CATALOG.get(iid_i)


def clean_store_item_display_name(name: str) -> str:
    """剥离目录名中自带的说明性括号后缀（如 '(50金)' / '(随机+20)'），保留游戏内完整原名与 '+'/'++' 后缀。"""
    s = str(name or "").strip()
    if not s:
        return ""
    return re.sub(r"\((?:随机[+-]?\d+|\d+金)\)$", "", s).strip()


def _get_blizzard_store_eff_ppa(state: Optional[dict], bucket: int) -> int:
    """
    雪原商店有效属性加成百分比（老剧本 ch5 恒返 0）：
    叠加 edu_store_info.property_percent_add[bucket] 与通用效果 effect_type=66（如「物超所值！」params=12）。
    实机 3/3 零误差验证：floor(base * (1 + (ppa + eff66) / 100))，过 1200 再 // 2。
    """
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return 0
    base_ppa = int(((state.get("store_ppa") or {}).get(int(bucket), 0)) or 0)
    extra_pct = int(state.get("store_extra_effect_pct", 0) or 0)
    return max(0, base_ppa + extra_pct)


def get_store_potion_effective_ps(meta: Optional[dict], state: Optional[dict] = None) -> tuple[int, int]:
    """
    计算商店回体药的实际回体量 (ps, max_ps)：
    - 老剧本 ch5 恒返目录基础值（0 漂移）；
    - 雪原实机 8/8 样本 0 误差实锤：store_ppa（餐车/雪灯祭）仅加属性、不加回体，
      而商店事件通用效果 effect_type=66（物超所值！store_extra_effect_pct，如 +12%）同步按
      floor(base * (100 + extra_pct) // 100) 放大商店回体药（20->22 / 30->33 / 60->67 / 80->89）。
    """
    if not isinstance(meta, dict):
        return 0, 0
    base_ps = int(meta.get("ps", 0) or 0)
    base_max = int(meta.get("max_ps", base_ps) or base_ps)
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return base_ps, base_max
    extra_pct = max(0, int(state.get("store_extra_effect_pct", 0) or 0))
    if extra_pct <= 0:
        return base_ps, base_max
    if meta.get("is_gamble"):
        eff_max = (base_max * (100 + extra_pct)) // 100
        eff_ps = eff_max // 2 if base_max > 0 else (base_ps * (100 + extra_pct)) // 100
        return eff_ps, eff_max
    eff_ps = (base_ps * (100 + extra_pct)) // 100
    return eff_ps, eff_ps


def resolve_blizzard_item_orig_price(item: Optional[dict]) -> Optional[int]:
    """解析雪原商店商品的原价：优先读协议下发的 orig_price，缺失时回落查 BLIZZARD_STORE_ITEM_CATALOG。"""
    if not isinstance(item, dict):
        return None
    raw_orig = item.get("orig_price")
    if raw_orig is None:
        raw_orig = item.get("origin_price")
    if raw_orig is not None:
        try:
            return int(raw_orig)
        except (TypeError, ValueError):
            pass
    iid = int(item.get("id", 0) or 0)
    meta = BLIZZARD_STORE_ITEM_CATALOG.get(iid)
    if meta is not None and meta.get("orig_price") is not None:
        return int(meta["orig_price"])
    return None


def is_blizzard_item_restockable(item: Optional[dict], state: Optional[dict] = None) -> bool:
    """
    岚山吟子补货资格严格按原价 orig_price > 0 判定：
    - 兼容 2★ 白神原价 30 金被 2★ 名雪减至 0 金仍合法触发补货；
    - 31056/31057/31222 原价 0 严格返回 False；
    - 未知 31xxx 未带 orig_price 时保守返回 False。
    """
    orig_p = resolve_blizzard_item_orig_price(item)
    return orig_p is not None and orig_p > 0


def _get_effective_season_enhance_total_lv(state: Optional[dict]) -> Optional[int]:
    """读取雪原强化总等级：优先使用强化面板实测下发的真实值，未点面板时保守回退至 source_type=4 反推下界。"""
    if not isinstance(state, dict):
        return None
    raw = state.get("season_enhance_total_lv")
    if raw is not None:
        try:
            return int(raw)
        except (TypeError, ValueError):
            pass
    inf = state.get("season_enhance_total_lv_inferred")
    if inf is not None:
        try:
            return int(inf)
        except (TypeError, ValueError):
            pass
    return None


def is_blizzard_wish_gated(state: Optional[dict]) -> bool:
    """
    雪原低强化期心愿/专属事件门禁：
    - 老剧本 ch5 恒返 False（零漂移）；
    - 雪原下若未检出已激活心愿（active_gold_task status==1 或 state_id=396），
      且雪原强化等级 season_enhance_total_lv（或反推下界）低于 210（或未观测到），关闭未解锁心愿的未来 EV 透支。
    """
    if not is_blizzard_chapter(state):
        return False
    gt = state.get("active_gold_task") or {}
    has_active_gold = bool(gt.get("status") == 1)
    has_active_stock = 396 in (state.get("active_states") or set())
    if has_active_gold or has_active_stock:
        return False
    enh_lv = _get_effective_season_enhance_total_lv(state)
    if enh_lv is None:
        return True
    return enh_lv < 210


def _get_blizzard_lamp_info(state: dict) -> dict:
    """统一读取雪原 11010 薪火之灯状态（星级/突破/熟度/已触发事件/下一个排队事件）。"""
    sup_tram = state.get("supactor_trammel") or {}
    c2cfg = state.get("supactor_card_to_cfg") or {}
    c_tram = state.get("supactor_card_trammel") or {}
    has_lamp = bool(state.get("has_lamp")) or (BLIZZARD_LAMP_EQUIP_ID in sup_tram) or (
        BLIZZARD_LAMP_EQUIP_ID in c2cfg.values()
    )
    tram = int(state.get("lamp_trammel", 0) or 0)
    tram = max(tram, int(sup_tram.get(BLIZZARD_LAMP_EQUIP_ID, 0) or 0))
    for cid_k, cfg_k in c2cfg.items():
        if int(cfg_k or 0) == BLIZZARD_LAMP_EQUIP_ID:
            tram = max(tram, int(c_tram.get(cid_k, 0) or 0))
    tram = min(100, max(0, tram))
    fired = {int(x) for x in (state.get("lamp_fired_events") or set()) if str(x).isdigit()}
    awake_lv = int(state.get("lamp_awake_level", 0) or 0)
    break_lv = int(state.get("lamp_break_level", 0) or 0)
    next_ev: Optional[int] = None
    if has_lamp:
        for thresh_t, ev_id in ((50, 6101002), (70, 6101004), (100, 6101006)):
            if tram >= thresh_t and ev_id not in fired:
                next_ev = ev_id
                break
    return {
        "has_lamp": has_lamp,
        "trammel": tram,
        "awake_level": awake_lv,
        "break_level": break_lv,
        "fired_events": fired,
        "next_event": next_ev,
    }


def _get_blizzard_temperature(state: dict) -> int:
    """读取当前雪原摄氏温度（缺失时按常驻温度状态或模式初温安全回落）。"""
    raw_t = state.get("temperature")
    if raw_t is not None:
        try:
            return int(raw_t)
        except (TypeError, ValueError):
            pass
    tier = get_temperature_tier(state)
    if tier == "extreme_cold":
        return -33
    if tier == "severe_cold":
        return -25
    if tier == "cold":
        return -15
    mode = get_blizzard_mode(state.get("chapter_cfg_id"))
    return int(mode["init_temp"]) if mode else -33


def _blizzard_weekday_rounds_for_state(state: dict) -> tuple[int, ...]:
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    return _BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 if cid == 6 else _BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7


def _blizzard_sat_rounds_for_state(state: dict) -> tuple[int, ...]:
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    return _BLIZZARD_SAT_ROUNDS_CH6 if cid == 6 else _BLIZZARD_SAT_ROUNDS_CH7


def _blizzard_is_final_train(state: dict, exp_r: int, round_num: int) -> bool:
    """判定当前是否处于雪原最后一次训练（区分 ch7 43R 与 ch6 49R）。"""
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    has_dm = has_doumeki_in_lineup(state)
    if cid == 7:
        return (exp_r >= 41) if has_dm else (exp_r >= 40)
    return (exp_r >= 48) if has_dm else (exp_r >= 46 if exp_r > 0 else round_num >= 30)


def _blizzard_has_building_lv(state: Optional[dict], mat_key: int, min_lv: int) -> bool:
    """判定雪原功能建筑（21 营舍 / 22 餐车 / 23 球场）当前是否已达到 min_lv 级（双路兼容 building_levels_by_mat 与 active_states 99102~4xx）。"""
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return False
    mk_i = int(mat_key)
    req_lv = int(min_lv)
    b_lvs = state.get("building_levels_by_mat") or {}
    raw_lv = b_lvs.get(mk_i, b_lvs.get(str(mk_i), 0))
    try:
        if int(raw_lv or 0) >= req_lv:
            return True
    except (TypeError, ValueError):
        pass
    meta = BLIZZARD_MATERIAL_TO_BUILDING.get(mk_i)
    if meta and meta.get("state_prefix"):
        prefix = int(meta["state_prefix"])
        lo_sid = prefix * 100 + req_lv
        hi_sid = prefix * 100 + 25
        for sid in (state.get("active_states") or ()):
            try:
                sid_i = int(sid)
            except (TypeError, ValueError):
                continue
            if lo_sid <= sid_i <= hi_sid:
                return True
    return False


def _blizzard_camp_lv3_fri_heal(
    state: Optional[dict],
    *,
    exp_r: Optional[int] = None,
    immediate_ups: Optional[list] = None,
) -> int:
    """
    雪原营舍 Lv.3 常驻被动（9910403→9406524→6001807）：
    每周五训后进周六前（ER ∈ {5,12,19,26,33,40}）自动固定回 +20 精力（Lv.4~10 不加码）。
    - 已解锁营舍 Lv.3 或传入的 immediate_ups 显示本回合直接把营舍升至 >=Lv.3 时返回 20，否则返回 0。
    - 老剧本 ch5 恒返 0。
    """
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return 0
    er = infer_exp_round(state) if exp_r is None else int(exp_r)
    fri_rounds = BLIZZARD_BUILDING_LV3_PASSIVES[21]["trigger_rounds"]
    if er not in fri_rounds:
        return 0
    if _blizzard_has_building_lv(state, 21, 3):
        return int(BLIZZARD_BUILDING_LV3_PASSIVES[21]["fri_night_ps_heal"])
    if immediate_ups:
        for mk_u, lv_u in immediate_ups:
            try:
                if int(mk_u) == 21 and int(lv_u) >= 3:
                    return int(BLIZZARD_BUILDING_LV3_PASSIVES[21]["fri_night_ps_heal"])
            except (TypeError, ValueError):
                continue
    return 0


def _blizzard_next_building_cost(
    chapter_cfg_id: int,
    cur_lv: int,
    *,
    mat_key: Optional[int] = None,
    state: Optional[dict] = None,
) -> Optional[int]:
    """
    读取雪原建筑下一级消耗：
    - 优先读取实时 `state["building_max_levels"]` 对应 `build_id` 上限（支持未来 320 级强化把大师上限 12→15 平滑生效），
      缺失时回落默认上限（ch7=7 / ch6=12）；
    - 注：34MB 实机双局日志核实 `building_consume_tbl` 全程恒为空表 `{}`，严禁臆测覆盖官方消耗表；
    - ch6 超过 9 级（含 12→15）按平滑递增外推防止越界返回 None。
    """
    cid = int(chapter_cfg_id or 7)
    mode = get_blizzard_mode(cid)
    if not mode:
        return None
    max_func_lv = 7 if cid == 7 else 12
    if isinstance(state, dict):
        mbl = state.get("building_max_levels") or {}
        if isinstance(mbl, dict) and mbl:
            raw_cap = None
            if mat_key is not None and int(mat_key) in BLIZZARD_MATERIAL_TO_BUILDING:
                bid_key = "ch6_build_id" if cid == 6 else "ch7_build_id"
                bid = int(BLIZZARD_MATERIAL_TO_BUILDING[int(mat_key)][bid_key])
                raw_cap = mbl.get(bid)
                if raw_cap is None:
                    raw_cap = mbl.get(int(mat_key))
            else:
                func_bids = (2, 3, 4) if cid == 6 else (5, 6, 7)
                caps = [int(mbl[b]) for b in func_bids if b in mbl and int(mbl[b] or 0) > 0]
                if caps:
                    raw_cap = max(caps)
            if raw_cap is not None:
                try:
                    cap_i = int(raw_cap)
                    if cap_i > 0:
                        max_func_lv = cap_i
                except (TypeError, ValueError):
                    pass
    if cur_lv >= max_func_lv:
        return None
    cost = get_blizzard_building_cost(cid, cur_lv)
    if cost is not None:
        return int(cost)
    if cid == 6 and cur_lv >= 9:
        return 70 + (cur_lv - 8) * 14
    if cid == 7 and cur_lv >= 7:
        return 40 + (cur_lv - 6) * 8
    return None


def _calc_blizzard_cap_ev_single(
    st_id: int,
    cap_gain: int,
    state: dict,
    strategy: dict,
    rem_trains: int,
) -> float:
    """计算单个维度上限 +cap_gain（不折半）的闭式期望填充 EV。"""
    if cap_gain <= 0 or rem_trains <= 0:
        return 0.0
    props = state.get("props") or {}
    prop_max = state.get("prop_max") or {}
    cur_v = int(props.get(st_id, 200))
    max_v = int(prop_max.get(st_id, 1600))
    raw_cap_gain = float(calc_raw_cap_headroom(cur_v, max_v + cap_gain) - calc_raw_cap_headroom(cur_v, max_v))
    if raw_cap_gain <= 0.0:
        return 0.0
    raw_headroom = float(calc_raw_cap_headroom(cur_v, max_v))
    mu_in, sigma_in = _estimate_cap_raw_flow(rem_trains)
    sigma_safe = max(1.0, sigma_in)
    z_hi = (mu_in - raw_headroom) / sigma_safe
    z_lo = (mu_in - (raw_headroom + raw_cap_gain)) / sigma_safe
    exp_fill = max(0.0, sigma_safe * (_softplus(z_hi) - _softplus(z_lo)))
    w_map = ((strategy or {}).get("weights") or {}).get("stat_base_value") or {}
    bw = float(w_map.get(str(st_id), 1.0))
    focus_st, focus_bonus = get_active_focus(strategy)
    if focus_st and st_id == focus_st:
        bw *= focus_bonus
    return exp_fill * bw


def _cmd_has_companion_npc(cmd: Optional[dict], state: Optional[dict]) -> bool:
    """判定训练按钮上是否存在可触发队友合训/拉人/表情 Bingo 的同伴 NPC（老剧本为经理，雪原为小灯）。"""
    if not isinstance(cmd, dict):
        return False
    if is_blizzard_chapter(state):
        return bool(cmd.get("has_xiaodeng", False))
    return bool(cmd.get("is_manager", False))


def _estimate_blizzard_max_future_heat(
    state: dict,
    future_wd_rounds: list[int],
    *,
    optimistic_for_great: bool = False,
    carry_materials: Optional[dict[int, int]] = None,
) -> float:
    """
    基于三栋功能建筑（21 营舍 / 22 餐车 / 23 球场）当前等级与余料，按真实升级消耗表
    贪心模拟剩余 future_wd_rounds 个平日可升温回合的真实升温上限（°C）。
    - 默认 optimistic_for_great=False（用于 `-20°C` 保底线严守不误判）：
      常规平日 14.5 / 温泉周 19.5 / 野上平日出行 20.0（仅在显式观测到强化树 >=60 级时叠加 +1/+3/+5/+6 实锤建材加成）；
    - optimistic_for_great=True（专用于评估 R8/R21/R36 大成功线是否可通过全力追小灯+灯同框摸到）：
      大师 ch6 带薪火之灯时按追灯同框与强化树产出估算真实冲刺上界，避免大成功线被保守均值误判不可达而全程归零；
    - carry_materials（可选）：本回合点击训练后**结转至下回合的未升级建材增量**（已扣除本回合已触发升级的建筑，严防与 delta_t 双计）。
    """
    if not future_wd_rounds:
        return 0.0
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    b_lvs = state.get("building_levels_by_mat") or {}
    b_mats = state.get("building_materials") or {}
    sim_lvs = {k: max(0, int(b_lvs.get(k, 0) or 0)) for k in (21, 22, 23)}
    sim_mats = {
        k: max(0.0, float(b_mats.get(k, 0) or 0) + float((carry_materials or {}).get(k, 0) or 0))
        for k in (21, 22, 23)
    }
    enh_lv_h = _get_effective_season_enhance_total_lv(state)
    enh_mat_bonus = 0.0
    if enh_lv_h is not None:
        if enh_lv_h >= 250:
            enh_mat_bonus = 6.0
        elif enh_lv_h >= 180:
            enh_mat_bonus = 5.0
        elif enh_lv_h >= 80:
            enh_mat_bonus = 3.0
        elif enh_lv_h >= 60:
            enh_mat_bonus = 1.0
    lamp_info_h = _get_blizzard_lamp_info(state) if optimistic_for_great else {}
    has_lamp_opt = bool(optimistic_for_great and cid == 6 and lamp_info_h.get("has_lamp"))
    lamp_full_opt = bool(has_lamp_opt and int(lamp_info_h.get("trammel", 0) or 0) >= 100)
    # 2026-12-25 官方第二期 FAQ Q7 + 伍樱 17.9MB 实机日志 6/6 实锤：
    # 含 1037 野上 泷时，周五额外出行（及 2★+ 的 R9/16/30 周二额外出行）经 cs_select_weekdays_activity_material 稳定自选单种建材 +20（不吃小灯 +2）
    has_nogami = False
    has_nogami_s2 = False
    try:
        _, lineup_set_h, _, _has_hk_h, _, _ = _build_lineup_talent_readers(state)
        has_nogami = 1037 in lineup_set_h
        has_nogami_s2 = has_nogami and _has_hk_h(1037, 2)
    except Exception:
        has_nogami = _lineup_has_nogami(state)
    ups = 0
    for r_no in future_wd_rounds:
        r_i = int(r_no)
        is_nogami_mat_day = has_nogami and (
            (1 <= r_i <= 42 and r_i % 7 == 5)
            or (has_nogami_s2 and r_i in (9, 16, 30))
        )
        if optimistic_for_great:
            if is_nogami_mat_day:
                turn_mat = 20.0 + enh_mat_bonus
            elif has_lamp_opt:
                turn_mat = ((27.0 if lamp_full_opt else 25.0) if (22 <= r_i <= 25) else (21.5 if lamp_full_opt else 19.5)) + enh_mat_bonus
            else:
                turn_mat = (21.5 if (22 <= r_i <= 25) else 16.0) + enh_mat_bonus
        else:
            # 实机日志均值：野上平日出行稳定自选 +20、温泉周常规格 16~20 材、普通平日 12~15 材（贪心集中单建筑已是乐观上界，故取真实均值防高估）
            turn_mat = (20.0 if is_nogami_mat_day else (19.5 if (22 <= r_i <= 25) else 14.5)) + enh_mat_bonus
        best_k = None
        best_need = None
        for k in (21, 22, 23):
            c_need = _blizzard_next_building_cost(cid, sim_lvs[k], mat_key=k, state=state)
            if c_need is None or c_need <= 0:
                continue
            rem_need = max(0.0, float(c_need) - sim_mats[k])
            if best_need is None or rem_need < best_need:
                best_need = rem_need
                best_k = k
        if best_k is None:
            break
        sim_mats[best_k] += turn_mat
        while True:
            c_cur = _blizzard_next_building_cost(cid, sim_lvs[best_k], mat_key=best_k, state=state)
            if c_cur is None or c_cur <= 0 or sim_mats[best_k] < float(c_cur):
                break
            sim_mats[best_k] -= float(c_cur)
            sim_lvs[best_k] += 1
            ups += 1
    deg_per_up = 4.3 if (optimistic_for_great and cid == 6) else 4.2
    return round(ups * deg_per_up, 1)


def calc_blizzard_temperature_ev(
    cmd: dict,
    state: dict,
    strategy: dict,
    *,
    is_sat_train: bool = False,
) -> dict:
    """
    雪原温度三档挽损 + 暴风雪（R8 / R21 / R36）`-20°C 成功 / 0°C(R36 5°C) 大成功` 双门槛冲刺估值
    + `delta_t == 0` 低费建筑蓄水拉温估值：
    - 周末加训（含百目鬼）零建材零升温，恒返回 0.0；
    - 极寒 (<= -31°C, -50%) 与严寒 (-30..-21°C, -10%) 用 preview_temperature 精确估算跨线挽损；
    - 暴风雪前瞻窗口（R8: E1~5 / R21: E10~19 / R36: E22~33，严格不计周六/周日，跨赛扣赛后降温）：
      1) 用 _estimate_blizzard_max_future_heat 按三建筑真实消耗表贪心估算剩余平日升温上限；
      2) 大师 ch6 R36 `-20°C` 雪灯祭成败线按 ~400 EV 战略差值计价，防止痛失雪灯祭与连吃 4 训极寒腰斩；
      3) 当 `delta_t == 0` 且净温尚未锁 `-20°C` 时，对推进低费/短缺口建筑的蓄水按缺口推进比与次训可兑现度计入 `reserve_heat_ev`。
    """
    cur_temp = _get_blizzard_temperature(state)
    if is_sat_train:
        return {
            "ev": 0.0,
            "tier_ev": 0.0,
            "sprint_ev": 0.0,
            "reserve_heat_ev": 0.0,
            "delta_t": 0,
            "new_temp": cur_temp,
            "reasons": [],
            "hud_tags": [],
            "can_reach_great": False,
        }

    delta_t = max(0, int(cmd.get("preview_temperature", 0) or 0))
    new_temp = cur_temp + delta_t

    exp_r = infer_exp_round(state)
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    mode = get_blizzard_mode(cid) or BLIZZARD_MODES[7]
    wd_rounds = _blizzard_weekday_rounds_for_state(state)
    witch_active = bool(state.get("witch_burst")) or (9903300 in (state.get("active_states") or set()))

    # 1. 当前寒潮阶段剩余平日训练回合数（距下一次降温事件：R8/15/21/29/36）
    drop_rounds = (8, 15, 21, 29, 36)
    next_drop = next((dr for dr in drop_rounds if dr > exp_r), 99)
    rem_spell_trains = sum(1 for r in wd_rounds if exp_r < r < next_drop)
    if exp_r <= 5:
        typ_turn_ev = 68.0
    elif exp_r <= 19:
        typ_turn_ev = 84.0
    elif 22 <= exp_r <= 25:
        typ_turn_ev = 108.0
    elif exp_r <= 33:
        typ_turn_ev = 96.0
    else:
        typ_turn_ev = 120.0 if witch_active else 104.0

    tier_ev = 0.0
    reasons: list[str] = []
    hud_tags: list[str] = []
    if delta_t > 0:
        if cur_temp <= -31:
            if new_temp >= -30:
                saved_turns = min(2.3, 0.85 + 0.55 * min(rem_spell_trains, 3))
                tier_ev += 0.40 * typ_turn_ev * saved_turns
                reasons.append(f"🌡️破极寒({cur_temp}➔{new_temp}°C)")
                hud_tags.append(f"破极寒+{delta_t}°C")
                if new_temp >= -20:
                    saved_c = min(2.2, 0.70 + 0.50 * min(rem_spell_trains, 3))
                    tier_ev += 0.10 * typ_turn_ev * saved_c
            else:
                tier_ev += delta_t * 5.2
                reasons.append(f"🌡️极寒升温({cur_temp}➔{new_temp}°C)")
                hud_tags.append(f"升温+{delta_t}°C")
        elif cur_temp <= -21:
            if new_temp >= -20:
                saved_c = min(2.4, 0.75 + 0.55 * min(rem_spell_trains, 4))
                tier_ev += 0.10 * typ_turn_ev * saved_c
                reasons.append(f"🌡️破严寒({cur_temp}➔{new_temp}°C)")
                hud_tags.append(f"破严寒+{delta_t}°C")
            else:
                tier_ev += delta_t * 1.8
                reasons.append(f"🌡️升温+{delta_t}°C")
                hud_tags.append(f"升温+{delta_t}°C")
        else:
            # 已达 >= -20°C：暴风雪/赛后均为固定温差降温（21/21 日志实锤），提前堆温 100% 跨轮保值（防下轮落极寒 & 助冲下轮大成功）；R36 后无降温归零
            if exp_r < 36:
                tier_ev += delta_t * (2.6 if cid == 6 else 1.8)

    # 2. 暴风雪（R8 / R21 / R36）前瞻窗双门槛 + 低费建筑蓄水估值（严格不含周六/周日）
    next_bliz: Optional[int] = None
    win_rounds: tuple[int, ...] = ()
    intervening_drop = 0
    if 1 <= exp_r <= 5:
        next_bliz = 8
        win_rounds = (1, 2, 3, 4, 5)
    elif 10 <= exp_r <= 19:
        next_bliz = 21
        win_rounds = (10, 11, 12, 16, 17, 18, 19)
        if exp_r < 15:
            intervening_drop = int(mode.get("post_match_temp_drop", -10))
    elif 22 <= exp_r <= 33:
        next_bliz = 36
        win_rounds = (22, 23, 24, 25, 26, 30, 31, 32, 33)
        if exp_r < 29:
            intervening_drop = int(mode.get("post_match_temp_drop", -10))

    sprint_ev = 0.0
    reserve_heat_ev = 0.0
    can_reach_great = False
    if next_bliz is not None and win_rounds:
        rem_wd_incl = [r for r in win_rounds if r >= exp_r]
        rem_heat_turns = len(rem_wd_incl)
        future_wd_rounds = [r for r in win_rounds if r > exp_r]
        if rem_heat_turns >= 1:
            eff_cur = cur_temp + intervening_drop
            eff_new = eff_cur + delta_t
            max_future_heat = _estimate_blizzard_max_future_heat(state, future_wd_rounds)

            # 区分 ch6 R36 雪灯祭成败线（~400 EV）与 ch7 / 前两轮暴风雪保底线（135~155 EV）
            if cid == 6 and next_bliz == 36:
                succ_line_ev = 400.0
            elif cid == 7 and next_bliz == 36:
                succ_line_ev = 155.0
            elif cid == 6 and next_bliz == 21:
                succ_line_ev = 150.0
            else:
                succ_line_ev = 135.0

            # 提取当回合全部建筑建材增量，供 A 段 (-20°C 蓄水) 与 B 段 (大成功蓄水) 共享，严格跳过本回合已触发升级建筑防双计
            mat_gains_r: dict[int, int] = {}
            for src_tbl in (cmd.get("currency_tbl") or {}, cmd.get("npc_currency_tbl") or {}):
                for mk, mv in src_tbl.items():
                    try:
                        mk_i, mv_i = int(mk), int(mv or 0)
                    except (TypeError, ValueError):
                        continue
                    if mk_i in (21, 22, 23) and mv_i > 0:
                        mat_gains_r[mk_i] = mat_gains_r.get(mk_i, 0) + mv_i

            # A. -20°C 成功线（直接升温 + delta_t==0 低费蓄水）
            if eff_cur < -20:
                gap_succ = max(1, -20 - eff_cur)
                slack_if_skip = (eff_cur + max_future_heat) - (-20.0)
                must_now_succ = slack_if_skip < 0.0
                if rem_heat_turns == 1:
                    w_push = 0.85
                elif must_now_succ:
                    w_push = 0.80 if rem_heat_turns <= 2 else (0.75 if rem_heat_turns == 3 else (0.70 if rem_heat_turns == 4 else 0.62))
                elif slack_if_skip < 5.0:
                    w_push = 0.56 - (slack_if_skip / 5.0) * 0.22
                else:
                    w_push = max(0.14, 0.32 - (slack_if_skip - 5.0) * 0.025)

                if delta_t > 0:
                    deg_succ = min(delta_t, gap_succ)
                    if rem_heat_turns == 1:
                        if eff_new >= -20:
                            sprint_ev += succ_line_ev * 0.85
                            reasons.append(f"🔥R{next_bliz}暴风雪保底达-20°C")
                            hud_tags.append("保-20°C成功")
                        else:
                            sprint_ev += deg_succ * 3.5
                    else:
                        if eff_new >= -20:
                            if must_now_succ:
                                sprint_ev += min(
                                    succ_line_ev * 0.72,
                                    succ_line_ev * (float(deg_succ) / max(4.0, float(gap_succ))) * 0.82 + 28.0,
                                )
                            else:
                                per_deg_lock = 8.0 if (cid == 6 and next_bliz == 36) else 4.0
                                sprint_ev += min(succ_line_ev * 0.45, 22.0 + deg_succ * per_deg_lock)
                            reasons.append(f"🌡️R{next_bliz}锁-20°C成功线")
                            if not hud_tags:
                                hud_tags.append("锁-20°C")
                        else:
                            # 留 8°C（2 级小灯/事件）救场窗，绝不因常规贪心略差而过早摆烂归零
                            rescue_reachable = (eff_new + max_future_heat + 8.0) >= -20.0
                            reach_scale = 1.0 if rescue_reachable else 0.55
                            frac_succ = min(1.0, float(deg_succ) / float(gap_succ))
                            urgent_bonus = (
                                min(38.0, abs(slack_if_skip) * 3.5) * min(2.0, float(deg_succ) / 4.0)
                                if must_now_succ
                                else 0.0
                            )
                            sprint_ev += (succ_line_ev * frac_succ * w_push + urgent_bonus) * reach_scale
                            if cid == 6 and next_bliz == 36 and (must_now_succ or slack_if_skip < 4.0):
                                reasons.append(f"🔥冲R36雪灯祭(+{delta_t}°C)")
                                hud_tags.insert(0, f"冲雪灯+{delta_t}°C")
                    # 未在本回合触发升级的建筑蓄水估值（覆盖 delta_t==0 全图蓄水，以及 delta_t>0 时小灯对另一栋建筑的额外蓄水）：
                    # 严格跳过本回合已触发升级的建筑（防与 delta_t 重复计价），并按真实单位建材拉温效率 (25 / c_need) 区分低费餐车 vs 高费无底洞！
                if mat_gains_r and eff_new < -20:
                    b_lvs_r = state.get("building_levels_by_mat") or {}
                    b_mats_r = state.get("building_materials") or {}
                    if rem_heat_turns >= 2:
                        urg_u = min(24.0, abs(slack_if_skip) * 2.5) if must_now_succ else 0.0
                        one_up_ev = succ_line_ev * min(1.0, 4.0 / float(gap_succ)) * w_push + urg_u
                    else:
                        # 最后 1 训全图 delta_t==0 时，为暴风雪后快速破极寒保留低费蓄水价值
                        one_up_ev = 85.0 if cid == 6 else 45.0
                    best_r_contrib = 0.0
                    best_r_mk: Optional[int] = None
                    best_r_after = 0
                    raw_res_sum = 0.0
                    for mk_i, gain_m in mat_gains_r.items():
                        cur_lv_r = max(0, int(b_lvs_r.get(mk_i, 0) or 0))
                        cur_st_r = max(0, int(b_mats_r.get(mk_i, 0) or 0))
                        c_need_r = _blizzard_next_building_cost(cid, cur_lv_r, mat_key=mk_i, state=state)
                        if c_need_r is None or c_need_r <= 0:
                            continue
                        # 本回合已触发升级的建筑已计入 delta_t，严禁在蓄水侧重复计价
                        if cur_st_r + gain_m >= int(c_need_r):
                            continue
                        rem_gap_r = max(1, int(c_need_r) - cur_st_r)
                        prog_frac = min(1.0, float(gain_m) / float(rem_gap_r))
                        rem_after_r = max(0, rem_gap_r - gain_m)
                        # 单位建材拉温效率（1 级固定 +4°C，25 材低费档满权 1.0，38/48/58/70 材高费档按 25/c_need 自然衰减）
                        cost_eff = 1.0 if int(c_need_r) <= 25 else max(0.32, 25.0 / float(c_need_r))
                        if rem_heat_turns == 2:
                            # 只剩最后 1 训可点爆：下回合点不爆的高费无底洞大幅折杀
                            feas_disc = 0.85 if rem_after_r <= 20 else (0.48 if rem_after_r <= 28 else 0.08)
                        elif rem_heat_turns == 1:
                            feas_disc = 0.82 if rem_after_r <= 18 else (0.35 if rem_after_r <= 30 else 0.10)
                        else:
                            feas_disc = 0.78 if rem_after_r <= 18 else (0.52 if rem_after_r <= 28 else 0.22)
                        contrib_i = one_up_ev * prog_frac * feas_disc * cost_eff
                        raw_res_sum += contrib_i
                        if contrib_i > best_r_contrib:
                            best_r_contrib = contrib_i
                            best_r_mk = mk_i
                            best_r_after = rem_after_r
                    reserve_heat_ev = min(one_up_ev * 1.15, raw_res_sum)
                    if reserve_heat_ev > 0.0:
                        sprint_ev += reserve_heat_ev
                        if delta_t == 0 and reserve_heat_ev >= 14.0 and best_r_mk in BLIZZARD_MATERIAL_TO_BUILDING:
                            b_nm_r = BLIZZARD_MATERIAL_TO_BUILDING[best_r_mk]["name"]
                            reasons.append(f"🧱蓄水{b_nm_r}(差{best_r_after}材升温)")
                            if not hud_tags:
                                hud_tags.append(f"蓄水{b_nm_r}")

            # B. 大成功线（直接升温 delta_t > 0 + 建材蓄水 delta_t == 0 双轨）：按剧本分轨读取（大师 ch6 R8/R21/R36 统一 5°C；普通 ch7 R21 0°C）
            bliz_round_cfg = get_blizzard_target_threshold(cid, next_bliz)
            great_min_temp = int(bliz_round_cfg.get("great_min_temp", 5 if (cid == 6 or next_bliz in (8, 36)) else 0))
            # 仅把本回合未触发升级的结转建材传给未来升温前瞻（本回合已升级建筑已计入 delta_t，严禁双计）
            b_lvs_carry = state.get("building_levels_by_mat") or {}
            b_mats_carry = state.get("building_materials") or {}
            carry_mats_g: dict[int, int] = {}
            for mk_c, gm_c in mat_gains_r.items():
                c_lv_c = max(0, int(b_lvs_carry.get(mk_c, 0) or 0))
                c_st_c = max(0, int(b_mats_carry.get(mk_c, 0) or 0))
                c_nd_c = _blizzard_next_building_cost(cid, c_lv_c, mat_key=mk_c, state=state)
                if c_nd_c is not None and c_nd_c > 0 and (c_st_c + gm_c) < int(c_nd_c):
                    carry_mats_g[mk_c] = gm_c
            max_great_heat = _estimate_blizzard_max_future_heat(
                state, future_wd_rounds, optimistic_for_great=True, carry_materials=carry_mats_g
            )
            max_great_heat_skip = _estimate_blizzard_max_future_heat(
                state, future_wd_rounds, optimistic_for_great=True
            )
            great_rescue_buf = (4.0 if cid == 6 else 2.0) if rem_heat_turns >= 2 else 0.0
            great_reachable = (
                eff_cur < great_min_temp
                and (
                    (eff_new >= great_min_temp)
                    if rem_heat_turns == 1
                    else ((eff_new + max_great_heat + great_rescue_buf) >= great_min_temp)
                )
            )
            if great_reachable and (delta_t > 0 or rem_heat_turns >= 2):
                arch_key_t, _, _ = _fast_strategy_archetype(strategy)
                props = state.get("props") or {}
                prop_max = state.get("prop_max") or {}
                rem_tr_g = max(0, get_remaining_trains(state) - 1)
                r_no_g = int(state.get("round", 1) or 1)
                delta_cap_g = max(
                    0,
                    int(bliz_round_cfg.get("great_all_prop_cap", 0) or 0)
                    - int(bliz_round_cfg.get("success_all_prop_cap", 0) or 0),
                )
                delta_stat_g = max(
                    0,
                    int(bliz_round_cfg.get("great_all_stats", 0) or 0)
                    - int(bliz_round_cfg.get("success_all_stats", 0) or 0),
                )
                delta_mat_each_g = max(
                    0,
                    int(bliz_round_cfg.get("great_materials_each", 0) or 0)
                    - int(bliz_round_cfg.get("success_materials_each", 0) or 0),
                )
                delta_onsen_g = max(
                    0,
                    int(bliz_round_cfg.get("great_onsen_mat_pct", 0) or 0)
                    - int(bliz_round_cfg.get("success_onsen_mat_pct", 0) or 0),
                )
                # 解耦累加四类大成功净差（全上限 / 全属性 / 全建筑材料 / 温泉合宿材料% + R8 跨轮保温红利）：
                # - 大师 ch6 R21 实机实锤：大成功净差为 全上限+50×6 + 温泉材+20% + 全材各+5（全属性净差为 0）；
                # - 普通 ch7 R21：大成功净差为 全属性+15×6 + 温泉材+20% + 全材各+15（无全上限）；
                # - R8 / R36：大成功净差为 全上限+50×6 + 全材各+5（+ R8 跨轮保温红利）。
                great_cap_ev = 0.0
                if delta_cap_g > 0:
                    cap_scale = delta_cap_g / 50.0
                    for sk in range(101, 107):
                        cur_v_g = int(props.get(sk, 600) or 600)
                        max_v_g = int(prop_max.get(sk, 1600) or 1600)
                        headroom = max(0, max_v_g - cur_v_g)
                        great_cap_ev += (14.0 if headroom <= 450 else (9.5 if headroom <= 800 else 5.0)) * cap_scale

                great_stat_ev = 0.0
                if delta_stat_g > 0:
                    for sk in range(101, 107):
                        ev_k, _ = calc_stat_gain_ev(sk, delta_stat_g, props, prop_max, strategy, r_no_g, True, rem_tr_g)
                        great_stat_ev += ev_k

                great_mat_ev = 0.0
                if delta_mat_each_g > 0:
                    if delta_cap_g > 0:
                        if next_bliz == 8:
                            mat_unit5 = 32.0 if arch_key_t == "gacha" else 24.0
                        elif next_bliz == 21:
                            mat_unit5 = 28.0 if arch_key_t == "gacha" else 20.0
                        else:
                            mat_unit5 = 24.0 if arch_key_t == "gacha" else 16.0
                        great_mat_ev = mat_unit5 * (delta_mat_each_g / 5.0)
                    else:
                        mat_unit15 = (78.0 if arch_key_t == "gacha" else 58.0) if next_bliz <= 21 else 32.0
                        great_mat_ev = mat_unit15 * (delta_mat_each_g / 15.0)

                great_onsen_ev = (
                    (46.0 if arch_key_t == "gacha" else 34.0) * (delta_onsen_g / 20.0)
                    if delta_onsen_g > 0
                    else 0.0
                )
                carry_heat_bonus = (26.0 if cid == 6 else 16.0) if next_bliz == 8 else 0.0
                great_delta_ev = great_cap_ev + great_stat_ev + great_mat_ev + great_onsen_ev + carry_heat_bonus

                gap_great = max(1, great_min_temp - eff_cur)
                must_heat_now = (eff_cur + max_great_heat_skip) < great_min_temp
                g_lbl = f"{great_min_temp}°C"
                if delta_t > 0:
                    can_reach_great = True
                    deg_great = min(delta_t, gap_great)
                    if rem_heat_turns == 1 and eff_new >= great_min_temp:
                        sprint_ev += great_delta_ev * 0.85
                        reasons.append(f"🔥R{next_bliz}达{g_lbl}大成功!")
                        hud_tags.insert(0, f"达{g_lbl}大成功")
                    elif eff_new >= great_min_temp:
                        sprint_ev += great_delta_ev * 0.58
                        reasons.append(f"🔥R{next_bliz}提前锁{g_lbl}大成功")
                        hud_tags.insert(0, f"锁{g_lbl}大成功")
                    else:
                        frac_z = deg_great / float(gap_great)
                        w_sprint = 0.62 if must_heat_now else 0.38
                        sprint_ev += great_delta_ev * frac_z * w_sprint
                        reasons.append(f"🌡️冲R{next_bliz} {g_lbl}大成功(+{delta_t}°C)")
                        hud_tags.insert(0, f"冲{g_lbl}+{delta_t}°C")

                # 补齐大成功线建材蓄水估值（覆盖 delta_t == 0 全图蓄水及 delta_t > 0 时另一建筑的额外建材蓄水，跳过本回合已升级建筑防双计）
                if rem_heat_turns >= 2 and mat_gains_r and eff_new < great_min_temp:
                    b_lvs_g = state.get("building_levels_by_mat") or {}
                    b_mats_g = state.get("building_materials") or {}
                    w_res_g = 0.56 if must_heat_now else 0.36
                    one_up_g_ev = great_delta_ev * min(1.0, 4.0 / float(gap_great)) * w_res_g
                    # 若 eff_new < -20 已在 A 段享受全额 -20°C 保底蓄水，大成功蓄水仅叠温和边际（0.35×）防双计
                    overlap_g_scale = 1.0 if eff_new >= -20 else 0.35
                    raw_g_res_sum = 0.0
                    for mk_i, gain_m in mat_gains_r.items():
                        cur_lv_g = max(0, int(b_lvs_g.get(mk_i, 0) or 0))
                        cur_st_g = max(0, int(b_mats_g.get(mk_i, 0) or 0))
                        c_need_g = _blizzard_next_building_cost(cid, cur_lv_g, mat_key=mk_i, state=state)
                        if c_need_g is None or c_need_g <= 0:
                            continue
                        if cur_st_g + gain_m >= int(c_need_g):
                            continue
                        rem_gap_g = max(1, int(c_need_g) - cur_st_g)
                        prog_frac_g = min(1.0, float(gain_m) / float(rem_gap_g))
                        rem_after_g = max(0, rem_gap_g - gain_m)
                        cost_eff_g = 1.0 if int(c_need_g) <= 25 else max(0.32, 25.0 / float(c_need_g))
                        if rem_heat_turns == 2:
                            feas_disc_g = 0.85 if rem_after_g <= 22 else (0.48 if rem_after_g <= 32 else 0.10)
                        else:
                            feas_disc_g = 0.80 if rem_after_g <= 22 else (0.55 if rem_after_g <= 34 else 0.25)
                        raw_g_res_sum += one_up_g_ev * prog_frac_g * feas_disc_g * cost_eff_g * overlap_g_scale
                    great_reserve_ev = min(one_up_g_ev * 1.15 * overlap_g_scale, raw_g_res_sum)
                    if great_reserve_ev > 0.0:
                        sprint_ev += great_reserve_ev
                        reserve_heat_ev += great_reserve_ev
                        can_reach_great = True
                        if delta_t == 0 and eff_new >= -20 and great_reserve_ev >= 12.0:
                            reasons.append(f"🌡️蓄水冲R{next_bliz}大成功")
                            if not hud_tags:
                                hud_tags.append("蓄水冲大成功")

    total_temp_ev = round(tier_ev + sprint_ev, 1)
    return {
        "ev": total_temp_ev,
        "tier_ev": round(tier_ev, 1),
        "sprint_ev": round(sprint_ev, 1),
        "reserve_heat_ev": round(reserve_heat_ev, 1),
        "delta_t": delta_t,
        "new_temp": new_temp,
        "reasons": reasons,
        "hud_tags": hud_tags[:2],
        "can_reach_great": can_reach_great,
    }


def _blizzard_binom_at_least(n: int, k_req: int, p: float) -> float:
    """精确计算 n 次独立尝试（单次命中率 p）中至少命中 k_req 次的尾概率。"""
    if k_req <= 0:
        return 1.0
    if n <= 0 or k_req > n:
        return 0.0
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    q = 1.0 - p
    total = 0.0
    for k in range(k_req, n + 1):
        total += math.comb(n, k) * (p ** k) * (q ** (n - k))
    return min(1.0, max(0.0, total))


def _blizzard_material_reach_prob(
    k_turns: int,
    gap_mat: int,
    *,
    avg_gain: float = 18.0,
    base_p: float = 0.45,
) -> float:
    """
    估计在剩余 k_turns 个平日训练回合内，自然凑齐 gap_mat 建筑材料的概率：
    - 6 项训练固定 2 项产该建材，适度倾向下单回合命中概率约 base_p=0.45、单刀均值约 avg_gain=18 材；
    - 小缺口 (gap_mat <= avg_gain) 容易被单次顺手训练或休息补平，给予温和的有效命中率抬升；
    - k_turns == 1 且缺口略超一刀均值 (18 < gap_mat <= 26) 时保留小灯/双人单刀爆材的低概率平滑尾。
    """
    if gap_mat <= 0:
        return 1.0
    if k_turns <= 0:
        return 0.0
    hits = int(math.ceil(float(gap_mat) / float(avg_gain)))
    if hits <= 1:
        p_eff = min(0.65, base_p + 0.10 * max(0.0, 1.0 - float(gap_mat) / float(avg_gain)))
        return min(1.0, max(0.0, 1.0 - ((1.0 - p_eff) ** k_turns)))
    p_std = _blizzard_binom_at_least(k_turns, hits, base_p)
    if k_turns == 1 and hits == 2 and gap_mat <= 26:
        p_burst = 0.12 * max(0.0, 1.0 - (float(gap_mat) - float(avg_gain)) / 10.0)
        return max(p_std, p_burst)
    return p_std


def calc_blizzard_building_material_ev(
    cmd: dict,
    state: dict,
    strategy: dict,
    *,
    is_sat_train: bool = False,
) -> dict:
    """
    雪原三栋功能建筑（21 营舍 / 22 餐车 / 23 球场）平铺拉温与材料边际 EV：
    - 周末加训（含百目鬼）严禁计算材料收益（0 建材 0 升温）；
    - 材料严格守恒拆分：直接升级仅按「实际消耗的补缺材料 used_m / c_need」归属本级价值，溢出材料 rem_gain
      严格结转至下一级，彻底消除存量白嫖与溢出双重计价；
    - 收益按「会不会过期」严格解耦：
      1) 不会过期的一次性礼包（直接属性/双上限/合并金币、3★馈赠、汇总推进、40/240齐级）守恒记账，
         仅在整局末班车（剩余平日不点真可能凑不齐）或周五现金流紧张时计入额外挽损；
      2) 会过期的周期窗口收益（餐车 Lv.3 最近一期周六 +30 金、营舍 Lv.3 最近一期周五晚 +20 体）
         按距截止日剩余平日回合数 K 的达标概率差 ΔP = P(点) - P(不点) 计价（自然覆盖周五压线 100%、
         周四平滑过渡与周四蓄水防周五一刀不够）；
      3) 持续被动（球场训练%、餐车/营舍日常 PPA、100/390 跨建筑联动）额外计入提前生效时间差；
    - 严禁重复计算已由 preview_temperature 计价的当回合直接升温！
    """
    if is_sat_train:
        return {"ev": 0.0, "mat_gains": {}, "immediate_ups": [], "reasons": [], "hud_tags": []}

    mat_gains: dict[int, int] = {}
    for src_tbl in (cmd.get("currency_tbl") or {}, cmd.get("npc_currency_tbl") or {}):
        for mk, mv in src_tbl.items():
            try:
                mk_i, mv_i = int(mk), int(mv or 0)
            except (TypeError, ValueError):
                continue
            if mk_i in (21, 22, 23) and mv_i > 0:
                mat_gains[mk_i] = mat_gains.get(mk_i, 0) + mv_i

    if not mat_gains:
        return {"ev": 0.0, "mat_gains": {}, "immediate_ups": [], "reasons": [], "hud_tags": []}

    cid = int(state.get("chapter_cfg_id", 7) or 7)
    exp_r = infer_exp_round(state)
    round_num = int(state.get("round", 1) or 1)
    rem_trains = max(0, get_remaining_trains(state) - 1)
    wd_rounds = _blizzard_weekday_rounds_for_state(state)
    rem_wd_after = sum(1 for r in wd_rounds if r > exp_r)
    sat_rounds_all = BLIZZARD_BUILDING_LV3_PASSIVES[22]["trigger_rounds"]
    fri_rounds_all = BLIZZARD_BUILDING_LV3_PASSIVES[21]["trigger_rounds"]
    next_sat_r = next((r for r in sat_rounds_all if r > exp_r), None)
    k_to_next_sat = sum(1 for r in wd_rounds if next_sat_r is not None and exp_r < r < next_sat_r)
    next_fri_r = next((r for r in fri_rounds_all if r >= exp_r), None)
    k_to_next_fri = sum(1 for r in wd_rounds if next_fri_r is not None and exp_r < r <= next_fri_r)

    props = state.get("props") or {}
    prop_max = state.get("prop_max") or {}
    rec_stats = get_char_rec_stats(state)
    b_lvs = state.get("building_levels_by_mat") or {}
    b_mats = state.get("building_materials") or {}
    lamp_info = _get_blizzard_lamp_info(state)
    has_lamp = bool(lamp_info["has_lamp"])
    lamp_3star = has_lamp and int(lamp_info["awake_level"]) >= 3
    lamp_stat_scale = 1.0 if has_lamp else (1.0 / 1.2)
    arch_key, _, _ = _fast_strategy_archetype(strategy)
    gold_now = float(state.get("gold", 0) or 0)
    cur_temp = _get_blizzard_temperature(state)
    tot_func_lv = sum(int(b_lvs.get(k, 0) or 0) for k in (21, 22, 23))
    witch_active = bool(state.get("witch_burst")) or (9903300 in (state.get("active_states") or set()))

    def _gold_ev(g_add: float) -> float:
        if g_add <= 0.0:
            return 0.0
        g_diff = calc_keep_gold_ev(gold_now + g_add, state, strategy=strategy) - calc_keep_gold_ev(
            gold_now, state, strategy=strategy
        )
        return max(g_add * 0.22, g_diff)

    def _rand_stat_ev(raw_v: float) -> float:
        if raw_v <= 0.0:
            return 0.0
        return sum(
            calc_stat_gain_ev(sk, raw_v, props, prop_max, strategy, round_num, True, rem_trains)[0]
            for sk in range(101, 107)
        ) / 6.0

    def _eval_single_level_up_breakdown(mk_i: int, target_lv: int) -> dict:
        """
        将建筑 mk_i 升至 target_lv 的全部非即时温度价值按性质拆分为：
        - onetime: 不会过期的一次性礼包（同级金币奖励与 3★ 馈赠合并估值防重复吃高斜率）
        - gold_ev: 其中一次性金币对应的 EV（供周五现金流微溢价参考）
        - long_passive: 剩余整局的长期持续被动总池（不含最近一期会过期的 Lv.3 截止日单期）
        - per_train_rate: 每训练回合生效的持续被动速率（用于算提前生效时间差）
        - per_week_rate: 每周末消费窗口生效的周 PPA 速率（用于算赶上周六的提前生效时间差）
        - deadline_ev / deadline_k: 最近一期会过期的周期窗口收益及距截止日剩余平日回合数 K
        """
        onetime = 0.0
        long_passive = 0.0
        per_train_rate = 0.0
        per_week_rate = 0.0
        deadline_ev = 0.0
        deadline_k: Optional[int] = None
        total_gold_reward = 0.0

        # 1) 直接升级奖励（目录按 3★薪火之灯 ×1.2 记，无灯按 /1.2 折回；显式 {} 表示 0 直接奖励，严禁用 or 回落）
        if mk_i == 23:  # 球场
            court_tbl = BLIZZARD_BUILDING_UPGRADE_REWARDS["court"]
            rew = court_tbl[target_lv] if target_lv in court_tbl else {"stat": 18}
            if rew.get("stat"):
                onetime += _rand_stat_ev(float(rew["stat"]) * lamp_stat_scale)
            if rew.get("dual_prop_max"):
                cap_g = int(rew["dual_prop_max"])
                dims = rec_stats[:2] if len(rec_stats) >= 2 else [101, 102]
                onetime += sum(_calc_blizzard_cap_ev_single(dk, cap_g, state, strategy, rem_trains) for dk in dims)
        elif mk_i == 22:  # 餐车
            diner_tbl = BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"]
            rew = diner_tbl[target_lv] if target_lv in diner_tbl else {"gold": 24}
            if rew.get("gold"):
                total_gold_reward += float(rew["gold"]) * lamp_stat_scale
        else:  # 21 营舍
            camp_key = "camp_ch6" if cid == 6 else "camp_ch7"
            camp_tbl = BLIZZARD_BUILDING_UPGRADE_REWARDS[camp_key]
            rew = camp_tbl[target_lv] if target_lv in camp_tbl else {"stat": 18}
            if rew.get("stat"):
                onetime += _rand_stat_ev(float(rew["stat"]) * lamp_stat_scale)
            if rew.get("dual_prop_max"):
                cap_g = int(rew["dual_prop_max"])
                dims = rec_stats[:2] if len(rec_stats) >= 2 else [101, 102]
                onetime += sum(_calc_blizzard_cap_ev_single(dk, cap_g, state, strategy, rem_trains) for dk in dims)

        # 2) 3★ 薪火之灯 3/6/9 级馈赠
        if lamp_3star and target_lv in (3, 6, 9):
            cat_k = {21: "camp", 22: "diner", 23: "court"}[mk_i]
            gift = BLIZZARD_LAMP_3STAR_GIFTS.get(cat_k, {}).get(target_lv) or {}
            if gift.get("all_equip_trammel"):
                t_add = int(gift["all_equip_trammel"])
                raw_tm = state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
                c2cfg = state.get("supactor_card_to_cfg") or {}
                w_st = (strategy or {}).get("weights") or {}
                if raw_tm:
                    m_cnt = float(_count_maxed_crit_cards(raw_tm, c2cfg, state=state))
                    for kid_t, cur_tv in raw_tm.items():
                        cfg_t = int(c2cfg.get(kid_t, kid_t))
                        cur_vi = min(100, max(0, int(cur_tv or 0)))
                        if cur_vi < 100:
                            onetime += _eval_single_card_trammel_gain_ev(
                                cfg_t, cur_vi, min(t_add, 100 - cur_vi), rem_trains, state, w_st,
                                already_maxed_crit_cnt=m_cnt, strategy=strategy,
                            )[0]
                else:
                    onetime += min(28.0, 1.15 * rem_trains)
            if gift.get("appear_rate_pct"):
                v_app = min(34.0, 1.45 * rem_trains)
                long_passive += v_app
                if rem_trains > 0:
                    per_train_rate += v_app / float(rem_trains)
            if gift.get("crit_bonus_pct"):
                v_crit = min(40.0, 1.80 * rem_trains)
                long_passive += v_crit
                if rem_trains > 0:
                    per_train_rate += v_crit / float(rem_trains)
            if gift.get("gold"):
                total_gold_reward += float(gift["gold"])
            if gift.get("random_stat"):
                onetime += _rand_stat_ev(float(gift["random_stat"]))
            if gift.get("dual_rec_stat"):
                r_v = float(gift["dual_rec_stat"])
                dims = rec_stats[:2] if len(rec_stats) >= 2 else [101, 102]
                onetime += sum(
                    calc_stat_gain_ev(dk, r_v, props, prop_max, strategy, round_num, True, rem_trains)[0]
                    for dk in dims
                )
            if gift.get("all_stat"):
                a_v = float(gift["all_stat"])
                onetime += sum(
                    calc_stat_gain_ev(sk, a_v, props, prop_max, strategy, round_num, True, rem_trains)[0]
                    for sk in range(101, 107)
                )

        # 同级一次性金币合并估值（避免直接奖励 + 3★ 馈赠拆两次重复吃前段高斜率）
        gold_ev_part = _gold_ev(total_gold_reward) if total_gold_reward > 0.0 else 0.0
        onetime += gold_ev_part

        # 3) 建筑持续被动收益（球场真实主/副跳档 / 餐车商店 PPA / 营舍扭蛋小游戏 PPA）
        rem_wks = max(0.0, (43.0 if cid == 7 else 48.0) - float(exp_r)) / 7.0
        if mk_i == 23:
            if target_lv in BLIZZARD_COURT_TRAIN_BONUS_BY_LV:
                cur_m, cur_s = BLIZZARD_COURT_TRAIN_BONUS_BY_LV[target_lv]
                prev_m, prev_s = BLIZZARD_COURT_TRAIN_BONUS_BY_LV.get(target_lv - 1, (0, 0))
                d_main = float(max(0, cur_m - prev_m))
                d_sub = float(max(0, cur_s - prev_s))
            else:
                d_main, d_sub = 2.5, 0.0
            eff_pct_delta = d_main + 0.40 * d_sub
            per_pct_rate = 0.17 if arch_key == "training" else 0.09
            if eff_pct_delta > 0.0:
                tr_r = eff_pct_delta * per_pct_rate
                long_passive += rem_trains * tr_r
                per_train_rate += tr_r
            else:
                tr_r = 0.15 if arch_key == "training" else 0.08
                long_passive += rem_trains * tr_r
                per_train_rate += tr_r
            if target_lv in (8, 9):
                # 球场 Lv.8/Lv.9 额外挂载 9984701 / 9984702（缺中文文案，严格保守小额建模不臆造高权）
                v_ex = min(5.0, rem_trains * (0.25 if arch_key == "training" else 0.12))
                long_passive += v_ex
                if rem_trains > 0:
                    per_train_rate += v_ex / float(rem_trains)
        elif mk_i == 22:
            diner_rate = 6.5 if arch_key == "store" else 2.2
            long_passive += rem_wks * diner_rate
            per_week_rate += diner_rate
        else:
            if arch_key == "gacha":
                if target_lv <= 5:
                    camp_eff_wks = min(rem_wks, 2.8)
                    camp_rate = 7.5
                elif target_lv <= 10:
                    camp_eff_wks = min(max(rem_wks, 2.2 if exp_r <= 40 else rem_wks), 3.6)
                    camp_rate = 16.0 if target_lv == 10 else 13.5
                elif target_lv == 11:
                    camp_eff_wks = min(max(rem_wks, 1.8 if exp_r <= 40 else rem_wks), 3.0)
                    camp_rate = 10.5
                else:
                    camp_eff_wks = rem_wks
                    camp_rate = 5.0
                long_passive += camp_eff_wks * camp_rate
                per_week_rate += camp_rate
            elif arch_key == "minigame":
                long_passive += rem_wks * 6.5
                per_week_rate += 6.5
            else:
                long_passive += rem_wks * 2.0
                per_week_rate += 2.0

        # 3B) 三建筑 Lv.3 常驻被动一次性解锁估值（100% 日志实锤仅在 Lv.3 解锁，Lv.4~10 不加码）
        #     将「最近一期会过期的周期收益」拆到 deadline_ev/deadline_k（走 ΔP 窗口模型），其余远期入 long_passive 防双计
        if target_lv == 3:
            if mk_i == 22:
                # 餐车 Lv.3 (9910303→9406513): 此后每个周六开局固定 +30 金
                rem_sats = sum(1 for r in sat_rounds_all if r > exp_r)
                if rem_sats > 0:
                    per_sat_gold_ev = _gold_ev(float(BLIZZARD_BUILDING_LV3_PASSIVES[22]["sat_gold_bonus"]))
                    deadline_ev = per_sat_gold_ev
                    deadline_k = k_to_next_sat
                    if rem_sats > 1:
                        long_passive += float(rem_sats - 1) * 0.78 * per_sat_gold_ev
            elif mk_i == 21:
                # 营舍 Lv.3 (9910403→9406524→6001807): 每周五晚进周六前固定回 +20 精力（周五当天升 Lv.3 当晚即触发）
                rem_fri_heals = sum(1 for r in fri_rounds_all if r >= exp_r)
                if rem_fri_heals > 0:
                    if exp_r in fri_rounds_all:
                        cur_ps_b = int(state.get("ps", 100) or 100)
                        ps_cap_b = get_ps_max(state)
                        ps_room_b = max(0, ps_cap_b - cur_ps_b)
                        first_heal_ev = 12.5 if ps_room_b >= 15 else max(4.0, 12.5 * (ps_room_b / 20.0))
                    else:
                        first_heal_ev = 11.0
                    deadline_ev = first_heal_ev
                    deadline_k = k_to_next_fri
                    if rem_fri_heals > 1:
                        long_passive += float(rem_fri_heals - 1) * 9.5
            elif mk_i == 23:
                # 球场 Lv.3 (9910203→9406012 出现率 params=100 + 9962100 保守小额)
                v_c3 = min(
                    28.0 if arch_key == "training" else 16.0,
                    rem_trains * (1.15 if arch_key == "training" else 0.65),
                )
                long_passive += v_c3
                if rem_trains > 0:
                    per_train_rate += v_c3 / float(rem_trains)

        # 4) 汇总建筑 build_id=1 推进（ch6 R36 雪灯祭触发与总等级/汇总等级正相关，平滑鼓励低费平铺，不设刚性 9/6/6 门槛）
        if cid == 6 and not witch_active and exp_r <= 33 and tot_func_lv < 21:
            onetime += 9.5 if target_lv <= 5 else 6.5
        elif exp_r <= 33 and tot_func_lv < 15:
            onetime += 3.0

        # 5) 40 级强化节点「三座建筑均达 3/6 级触发奖励事件」（240 级均达 9 级）：对短板建筑补齐门槛给温和一次性平铺激励
        enh_lv_opt = _get_effective_season_enhance_total_lv(state)
        enh_lv_i = int(enh_lv_opt) if enh_lv_opt is not None else 0
        if (target_lv in (3, 6) and enh_lv_i >= 40) or (target_lv == 9 and enh_lv_i >= 240):
            other_lvs = [int(b_lvs.get(ok, 0) or 0) for ok in (21, 22, 23) if ok != mk_i]
            if other_lvs:
                if min(other_lvs) >= target_lv:
                    onetime += 10.0
                elif max(other_lvs) >= target_lv:
                    onetime += 4.0

        # 6) 强化树 100 级 (Lv.6) / 390 级 (Lv.9) 跨建筑联动常驻加成（实机实锤餐车/球场/营舍 Lv.6 与球场 Lv.9）
        cross_tier = 100 if (target_lv == 6 and enh_lv_i >= 100) else (390 if (target_lv == 9 and enh_lv_i >= 390) else 0)
        if cross_tier:
            link_cfg = (BLIZZARD_CROSS_BUILDING_LINKS.get(cross_tier) or {}).get(mk_i)
            if link_cfg:
                verify_scale = 1.0 if link_cfg.get("verified", True) else 0.70
                l_kind = link_cfg.get("kind")
                if l_kind == "train_main_pct":
                    # 餐车 Lv.6 (9958618) / 营舍 Lv.9: 训练主属性永久 +10%（等价球场连升两级主属性）
                    tr_l = (1.70 if arch_key == "training" else 0.75) * verify_scale
                    long_passive += rem_trains * tr_l
                    per_train_rate += tr_l
                elif l_kind == "gacha_minigame_ppa_pct":
                    # 球场 Lv.6 (9958616/17) / 餐车 Lv.9: 扭蛋与小游戏永久 +10% PPA
                    eff_w_g = min(max(rem_wks, 1.5 if exp_r <= 40 else rem_wks), 3.2)
                    g_rate = (14.0 if arch_key == "gacha" else (10.0 if arch_key == "minigame" else 4.0)) * verify_scale
                    long_passive += eff_w_g * g_rate
                    per_week_rate += g_rate
                elif l_kind == "store_ppa_pct":
                    # 营舍 Lv.6 (9958615) / 球场 Lv.9 (9958615): 商店永久 +10% PPA
                    eff_w_s = min(max(rem_wks, 1.4 if exp_r <= 42 else rem_wks), 3.2)
                    s_rate = (12.0 if arch_key == "store" else (6.5 if arch_key == "training" else 5.0)) * verify_scale
                    long_passive += eff_w_s * s_rate
                    per_week_rate += s_rate

        return {
            "onetime": onetime,
            "gold_ev": gold_ev_part,
            "long_passive": long_passive,
            "per_train_rate": per_train_rate,
            "per_week_rate": per_week_rate,
            "deadline_ev": deadline_ev,
            "deadline_k": deadline_k,
        }

    total_bldg_ev = 0.0
    immediate_ups: list[tuple[int, int]] = []
    reasons: list[str] = []
    hud_tags: list[str] = []
    # 当未触发当回合升级时，剩余部分进度对未来拉温的温和准备分（按 1/next_cost 自然偏袒低费平铺，绝不与 preview_temperature 重算；过 -20°C 后仍保留跨轮保温价值）
    future_heat_unit = (
        16.0 if (cur_temp < -20 and exp_r < 22)
        else (12.0 if (cur_temp < -20 and exp_r < 36)
              else ((11.0 if cid == 6 else 8.5) if exp_r < 36 else 0.0))
    )

    for mk_i, gain_m in sorted(mat_gains.items()):
        cur_lv = int(b_lvs.get(mk_i, 0) or 0)
        cur_stock = int(b_mats.get(mk_i, 0) or 0)
        sim_lv = cur_lv
        cur_sim_stock = cur_stock
        rem_gain = int(gain_m)

        # 1) 本回合直接触发升级的每一级：严格按实际补缺材料 used_m / c_need 守恒归属，绝不把溢出材重复算进本级！
        while rem_gain > 0:
            c_need = _blizzard_next_building_cost(cid, sim_lv, mat_key=mk_i, state=state)
            if c_need is None or c_need <= 0:
                break
            c_need_i = int(c_need)
            gap_before = max(1, c_need_i - cur_sim_stock)
            if rem_gain < gap_before:
                break
            used_m = gap_before
            rem_gain -= used_m
            cur_sim_stock = 0
            sim_lv += 1
            immediate_ups.append((mk_i, sim_lv))

            bd = _eval_single_level_up_breakdown(mk_i, sim_lv)
            mat_share = min(1.0, float(used_m) / float(max(1, c_need_i)))
            static_total = bd["onetime"] + bd["long_passive"]

            # 1A) 纯材料边际基底（全生命周期从 0 -> c_need 严格守恒累加至 100%）
            ev_up = mat_share * static_total

            # 1B) 整局末班车防错过：仅在剩余平日回合里不点确实可能凑不齐 gap_before 时，计入挽损
            p_miss_forever = 1.0 - _blizzard_material_reach_prob(rem_wd_after, gap_before)
            if p_miss_forever > 0.0:
                ev_up += p_miss_forever * (1.0 - mat_share) * static_total

            # 1C) 硬截止日单期窗口收益（餐车 Lv.3 下一个周六 +30 金 / 营舍 Lv.3 下一个周五晚 +20 体）
            #     按距截止日剩余平日 K 的错过概率 ΔP = 1 - P(跳过仍能赶上) 计价：周五 K=0 恒为 1.00，周四 ~0.51，周三 ~0.26
            if bd["deadline_ev"] > 0.0 and bd["deadline_k"] is not None:
                dp_dl = 1.0 - _blizzard_material_reach_prob(int(bd["deadline_k"]), gap_before)
                ev_up += dp_dl * bd["deadline_ev"]

            # 1D) 持续被动提前生效的时间差溢价（不点平均多等 E_delay 训才自然升上去，多吃到的是这几训的时间差）
            if bd["per_train_rate"] > 0.0 and rem_trains > 0:
                e_delay_tr = min(float(rem_trains), min(3.5, max(1.0, float(gap_before) / 18.0) / 0.45))
                ev_up += (1.0 - mat_share) * e_delay_tr * bd["per_train_rate"]
            if bd["per_week_rate"] > 0.0 and next_sat_r is not None:
                dp_wk = 1.0 - _blizzard_material_reach_prob(k_to_next_sat, gap_before)
                ev_up += (1.0 - mat_share) * dp_wk * bd["per_week_rate"]

            # 1E) 周五压线现金流微溢价（仅明天立刻进周六商店且手头金币偏紧时给温和周转分，非周五不虚抬）
            if bd["gold_ev"] > 0.0 and next_sat_r is not None and k_to_next_sat == 0 and gold_now < 260.0:
                ev_up += 0.15 * (1.0 - mat_share) * bd["gold_ev"]

            total_bldg_ev += ev_up

        # 2) 未触发升级的新增材料 / 升级后结转的剩余溢出 rem_gain：按下一级进度与终局达标概率平滑计价 + 截止日蓄水窗口
        if rem_gain > 0:
            nxt_cost = _blizzard_next_building_cost(cid, sim_lv, mat_key=mk_i, state=state)
            if nxt_cost is not None and nxt_cost > 0:
                nxt_cost_i = int(nxt_cost)
                frac = min(1.0, float(rem_gain) / float(nxt_cost_i))
                if frac > 0.0:
                    nxt_bd = _eval_single_level_up_breakdown(mk_i, sim_lv + 1)
                    nxt_gap_before = max(1, nxt_cost_i - cur_sim_stock)
                    nxt_gap_after = max(0, nxt_gap_before - rem_gain)
                    # 终局凑齐概率 × 0.90 温和折现，既与收尾 100% 守恒衔接、又保持低费优先平铺
                    p_finish = _blizzard_material_reach_prob(rem_wd_after, nxt_gap_after)
                    nxt_static = nxt_bd["onetime"] + nxt_bd["long_passive"]
                    total_bldg_ev += frac * (nxt_static * (0.90 * p_finish) + future_heat_unit * 0.55)

                    # 截止日蓄水窗口（如周四先蓄水把缺口压进单刀射程，防止周五 1 刀不够错过周六 +30 金 / 周五晚 +20 体）
                    if nxt_bd["deadline_ev"] > 0.0 and nxt_bd["deadline_k"] is not None and int(nxt_bd["deadline_k"]) >= 1:
                        dl_k = int(nxt_bd["deadline_k"])
                        dp_res = max(
                            0.0,
                            _blizzard_material_reach_prob(dl_k, nxt_gap_after)
                            - _blizzard_material_reach_prob(dl_k, nxt_gap_before),
                        )
                        total_bldg_ev += dp_res * nxt_bd["deadline_ev"]
                    if nxt_bd["per_week_rate"] > 0.0 and next_sat_r is not None and k_to_next_sat >= 1:
                        dp_wk_res = max(
                            0.0,
                            _blizzard_material_reach_prob(k_to_next_sat, nxt_gap_after)
                            - _blizzard_material_reach_prob(k_to_next_sat, nxt_gap_before),
                        )
                        total_bldg_ev += dp_wk_res * nxt_bd["per_week_rate"]

    # 小灯同框 + 器材同框（npc_currency_tbl 已全额计入上面材料估值；区分「小灯+薪火之灯同框 +13~18 材」与「小灯单站 +3 材」，扭蛋流强化营舍与同框建材节奏）
    has_xd = bool(cmd.get("has_xiaodeng"))
    sup_cnt = int(cmd.get("sup_count", 0) or 0)
    npc_tbl_xd = cmd.get("npc_currency_tbl") or {}
    npc_camp_mat = int(npc_tbl_xd.get(21, 0) or 0)
    npc_total_mat = sum(
        int(mv or 0)
        for mk, mv in npc_tbl_xd.items()
        if str(mk).isdigit() and int(mk) in (21, 22, 23) and int(mv or 0) > 0
    )
    if has_xd:
        if arch_key == "gacha":
            if npc_camp_mat > 0 and int(b_lvs.get(21, 0) or 0) < 11 and exp_r <= 42:
                total_bldg_ev += min(24.0, round(npc_camp_mat * 1.45, 1))
            if npc_total_mat >= 10 and exp_r <= 44:
                # 小灯与薪火之灯同框（额外送 +13~18 建材）：扭蛋流平训面板低而高阶营舍/大成功雪球极大，给同框节奏协同分
                total_bldg_ev += 14.0 if exp_r <= 35 else (10.0 if exp_r <= 42 else 6.0)
        if sup_cnt >= 1 and exp_r <= 26:
            total_bldg_ev += 3.5
            hud_tags.append("小灯+器材")
        elif npc_total_mat >= 10 and exp_r <= 42:
            hud_tags.append("小灯同框")
        elif exp_r <= 26:
            hud_tags.append("小灯同框")

    if immediate_ups:
        up_strs = [
            f"{BLIZZARD_MATERIAL_TO_BUILDING[m]['name']}➔Lv{lv}"
            for m, lv in immediate_ups[:2]
        ]
        reasons.append("🏗️" + "/".join(up_strs))
        if not hud_tags:
            hud_tags.append("/".join(up_strs[:1]))
    elif total_bldg_ev >= 6.0:
        top_mk = max(mat_gains.items(), key=lambda kv: kv[1])[0]
        b_nm = BLIZZARD_MATERIAL_TO_BUILDING[top_mk]["name"]
        reasons.append(f"🧱{b_nm}材+{mat_gains[top_mk]}")

    return {
        "ev": round(total_bldg_ev, 1),
        "mat_gains": mat_gains,
        "immediate_ups": immediate_ups,
        "reasons": reasons,
        "hud_tags": hud_tags[:2],
    }


def calc_blizzard_weekday_rest_material_ev(
    state: dict,
    strategy: dict,
) -> dict:
    """
    雪原平日休息（education.cs_decide decide_type=2）随机单种建材期望 EV：
    - 2026-12-24/25 实机 12/12 次日志实锤（ch7 普通 + ch6 大师 + 伍樱日志，正常休/充分休）：
      平日休息均随休息事件结算单种建材 +12（基础 +10 + 满级 11010 薪火之灯「额外材料 +2」，无事前预报字段）；
    - 周末湖边步道休息与周末加训（官方 FAQ Q6 + 实机 0 建材）、ch7 普通模式 R1 营地未解锁引导回合（实测 6/6 训练格 currency_tbl={}）及老剧本 ch5 恒返 0.0；
    - 按三栋功能建筑（21 营舍 / 22 餐车 / 23 球场）各 1/3 等权复用同源计价，并对不可控 1/3 随机建材施加 0.75、随机升温悬崖分施加 0.65 折算，防止把确定性定向收益与保暴风雪悬崖奖金过度塞入随机休息。
    """
    if not is_blizzard_chapter(state):
        return {"ev": 0.0, "bldg_ev": 0.0, "temp_ev": 0.0, "mat_qty": 0}

    cid = int(state.get("chapter_cfg_id", 7) or 7)
    exp_r = infer_exp_round(state)
    # 周末全流派 0 建材（官方 FAQ Q6），ch7 普通 R1 营地未开 0 建材（实机 14_58_09_r1 T1/R1 实锤，避免 ps=130 满体推休息）
    if (exp_r > 0 and exp_r % 7 in (6, 0)) or (cid == 7 and exp_r <= 1):
        return {"ev": 0.0, "bldg_ev": 0.0, "temp_ev": 0.0, "mat_qty": 0}

    lamp_info = _get_blizzard_lamp_info(state)
    mat_qty = 10 + (2 if lamp_info.get("has_lamp") else 0)
    b_lvs = state.get("building_levels_by_mat") or {}
    b_mats = state.get("building_materials") or {}

    bldg_sum = 0.0
    temp_sum = 0.0
    for mk in (21, 22, 23):
        sim_lv = max(0, int(b_lvs.get(mk, 0) or 0))
        sim_stock = max(0, int(b_mats.get(mk, 0) or 0)) + mat_qty
        ups = 0
        while True:
            c_need = _blizzard_next_building_cost(cid, sim_lv, mat_key=mk, state=state)
            if c_need is None or c_need <= 0 or sim_stock < int(c_need):
                break
            sim_stock -= int(c_need)
            sim_lv += 1
            ups += 1
        pseudo_cmd = {
            "currency_tbl": {mk: mat_qty},
            "npc_currency_tbl": {},
            "preview_temperature": ups * 4,
            "has_xiaodeng": False,
            "sup_count": 0,
        }
        b_res = calc_blizzard_building_material_ev(pseudo_cmd, state, strategy, is_sat_train=False)
        t_res = calc_blizzard_temperature_ev(pseudo_cmd, state, strategy, is_sat_train=False)
        bldg_sum += float(b_res.get("ev", 0.0) or 0.0)
        temp_sum += float(t_res.get("ev", 0.0) or 0.0)

    # 休息建材为 1/3 随机不可定向选建筑，对建材建筑价值施加 0.75、暴风雪/极寒升温悬崖分施加 0.65 不可控折算
    exp_bldg = (bldg_sum / 3.0) * 0.75
    exp_temp = (temp_sum / 3.0) * 0.65
    return {
        "ev": round(exp_bldg + exp_temp, 1),
        "bldg_ev": round(exp_bldg, 1),
        "temp_ev": round(exp_temp, 1),
        "mat_qty": mat_qty,
    }


def calc_blizzard_buy5_marginal_ev(
    state: dict,
    strategy: Optional[dict] = None,
    *,
    cur_buy_cnt: Optional[int] = None,
    step_buys: int = 1,
) -> float:
    """
    计算雪原商店「买满 5 件送 0 元 31222（随机属性 +20，吃商店 PPA[2] 后判 1200 折半）」的边际进度 EV。
    - 实机日志证实 normal_store_buy_cnt 为整局全局累计（买药/0 元赠礼/书均计数），跨周不清零；
    - W1~W5 后续仍有大量自然购入（且晚触发还能吃到更高餐车 / W6 雪灯祭 PPA），严禁把整份 +23 EV 算作当回合不买就作废的即时补贴；
    - 仅终局清仓窗口（ch6 决赛周 exp_r>=43 / ch7 决战周末 exp_r>=41）按完整凑单边际计价；W6 非终局仅保留轻度防漏单权重，W1~W5 归零。
    """
    if not is_blizzard_chapter(state) or step_buys <= 0:
        return 0.0
    cnt = int(state.get("normal_store_buy_cnt", 0) or 0) if cur_buy_cnt is None else int(cur_buy_cnt)
    thresh = int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD)
    if cnt >= thresh:
        return 0.0
    exp_r = infer_exp_round(state)
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    endgame_r = 41 if cid == 7 else 43
    if exp_r < 36:
        return 0.0
    gift_res = calc_shop_stat_item_ev(BLIZZARD_STORE_FREE_GIFT_ID, state, strategy=strategy)
    gift_ev = float(gift_res.get("ev", 0.0) or 0.0)
    if gift_ev <= 0.0:
        return 0.0
    if exp_r >= endgame_r:
        if cnt + step_buys >= thresh:
            return round(gift_ev * 0.95, 1)
        prog_w = 0.35 + 0.12 * min(3, cnt)
        return round(gift_ev * (float(step_buys) / float(thresh)) * prog_w, 1)
    # W6 非终局（ch6 R36~R42 / ch7 R36~R40）：后续仍有商店，仅保留轻微防漏单权重
    if cnt + step_buys >= thresh:
        return round(gift_ev * 0.15, 1)
    prog_w = 0.06 + 0.02 * min(3, cnt)
    return round(gift_ev * (float(step_buys) / float(thresh)) * prog_w, 1)


def get_hinata_rebate_cap(state: Optional[dict]) -> int:
    """
    计算 1047 日向巡核心天赋『购物返钱』（effect_type=165）的本局返现上限（金币）：
    - 未携带 1047 时恒返 0（对非日向阵容 0.000 零漂移）；
    - 2026-12-26 实机日志 + 截图实锤：每购买 3 件商品固定返 +30 零用钱（含 0 元常客赠礼 31222/31223、买药、
      单次 buy_num>=2，严格与 normal_store_buy_cnt 1:1 同步），仅单局上限随主控/陪练折算：
      * 主控：Lv1..7 原生上限 300..360（290 + 10*lv）；
      * 陪练：按常见满级指导 90% 折算（Lv1×90%=270，吻合实机指导面板『本局最多获得270零用钱』；Lv7×90%=324）。
    """
    if not isinstance(state, dict):
        return 0
    main_id = int(state.get("main_char_id") or 0)
    tm_ids = state.get("teammate_char_ids") or []
    is_main = main_id == 1047
    is_tm = (not is_main) and any(int(c or 0) == 1047 for c in tm_ids)
    if not (is_main or is_tm):
        return 0
    char_talents = state.get("char_talents") or {}
    tmap = char_talents.get(1047) or char_talents.get("1047") or {}
    raw_lv = tmap.get(104701, tmap.get("104701", 1))
    lv = max(1, min(7, int(raw_lv or 1)))
    raw_cap = 290 + 10 * lv
    if is_main:
        return raw_cap
    return int(round(raw_cap * 0.90))


def calc_hinata_buy3_rebate(
    state: Optional[dict],
    *,
    cur_buy_cnt: Optional[int] = None,
    step_buys: int = 1,
    allow_progress_credit: Optional[bool] = None,
) -> tuple[int, float]:
    """
    计算 1047 日向巡『每买 3 件返 30 零用钱』在本次再购 `step_buys` 件时的返现收益 `(immediate_gold, effective_gold)`：
    - `immediate_gold`：本次跨过 3 的倍数后立即落袋的真实金币（受单局上限截顶）；
    - `effective_gold`：伸缩势函数差分 `prog(c + step) - prog(c)`，其中
      `prog(c) = min(cap, (c//3)*30) + disc * min(cap - earned, (c%3)*10)`（非终局 `disc=0.75`，终局 `disc=0.0`）：
      * 0→1 / 1→2 各折算 +7.5 金，2→3 凑满跃升 +15.0 金，连续 3 件总和严格等于 30.0 金（天然零双计）；
      * 终局窗口（无后续商店）`disc=0.0`，只认实打实凑满 3 落袋的 `immediate_gold`；
      * 未带 1047 或已吃满本局上限时恒返 `(0, 0.0)`，绝对零漂移。
    """
    if step_buys <= 0:
        return 0, 0.0
    cap = get_hinata_rebate_cap(state)
    if cap <= 0:
        return 0, 0.0
    st = state or {}
    prev_cnt = max(0, int(st.get("normal_store_buy_cnt", 0) or 0)) if cur_buy_cnt is None else max(0, int(cur_buy_cnt))
    new_cnt = prev_cnt + int(step_buys)

    prev_earned = min(cap, (prev_cnt // 3) * 30)
    new_earned = min(cap, (new_cnt // 3) * 30)
    imm_gold = max(0, new_earned - prev_earned)

    if allow_progress_credit is None:
        exp_r = infer_exp_round(st)
        left_r = st.get("left_round")
        cid = int(st.get("chapter_cfg_id", 5) or 5)
        is_endgame = (left_r == 0) or (exp_r >= (41 if cid == 7 else 45))
        disc = 0.0 if is_endgame else 0.75
    else:
        disc = 0.75 if allow_progress_credit else 0.0

    if disc <= 0.0:
        return imm_gold, float(imm_gold)

    prev_prog = float(prev_earned) + disc * float(min(cap - prev_earned, (prev_cnt % 3) * 10))
    new_prog = float(new_earned) + disc * float(min(cap - new_earned, (new_cnt % 3) * 10))
    eff_gold = max(0.0, round(new_prog - prev_prog, 2))
    return imm_gold, eff_gold


def _gold_after_store_buy_with_hinata(
    gold: float,
    price: float,
    state: Optional[dict],
    *,
    cur_buy_cnt: Optional[int] = None,
    step_buys: int = 1,
    allow_progress_credit: Optional[bool] = None,
) -> float:
    """估算买单扣款并计入日向巡(1047)等效返现后的金币水位（未带 1047 时与 max(0, gold - price) 严格一致）。"""
    rem = max(0.0, float(gold) - float(price))
    _, eff_reb = calc_hinata_buy3_rebate(
        state,
        cur_buy_cnt=cur_buy_cnt,
        step_buys=step_buys,
        allow_progress_credit=allow_progress_credit,
    )
    return rem + eff_reb


ARASHIYAMA_RESTOCK_MAX_PER_SHOP = 6


def is_store_item_arashiyama_restockable(item: Optional[dict], state: Optional[dict] = None) -> bool:
    """
    判定商品是否可触发 1041 岚山吟子商店补货（严格按原价 orig_price > 0）：
    - 雪原剧本完全委托 is_blizzard_item_restockable（严守未知 31xxx 缺原价保守 False）；
    - 老剧本 ch5 按原价 > 0 或非免费付费目录品（含白神 2★ 30 金特供）判定。
    """
    if not isinstance(item, dict):
        return False
    if is_blizzard_chapter(state):
        return is_blizzard_item_restockable(item, state)
    raw_orig = item.get("orig_price")
    if raw_orig is None:
        raw_orig = item.get("origin_price")
    if raw_orig is not None:
        try:
            return int(raw_orig) > 0
        except (TypeError, ValueError):
            pass
    iid = int(item.get("id", 0) or 0)
    price = int(item.get("price", 0) or 0)
    is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, state)
    if is_shira_sp:
        return not is_shira_free
    meta = STORE_ITEM_CATALOG.get(iid)
    if meta is not None:
        if meta.get("cat") == "free":
            return False
        if meta.get("orig_price") is not None:
            return int(meta["orig_price"]) > 0
        if meta.get("price") is not None:
            return int(meta["price"]) > 0
        return price > 0
    return price > 0


def _get_shelf_item_restock_effect_pct(iid: int, state: Optional[dict]) -> int:
    """读取服务端实时下发的单品补货额外加成 restock_effect_pct（如 1★ +15%、2★ +25%/+50%/+75%）。"""
    if not isinstance(state, dict) or iid <= 0:
        return 0
    best_pct = 0
    for it in (state.get("store_items") or []):
        if not isinstance(it, dict):
            continue
        if int(it.get("id", 0) or 0) == iid and is_store_item_buyable(it):
            pct = max(0, int(it.get("restock_effect_pct", 0) or 0))
            if pct > best_pct:
                best_pct = pct
    return best_pct


def get_arashiyama_restock_profile(state: Optional[dict]) -> dict:
    """
    解析 1041 岚山吟子当前商店周期的补货配额与星级档案（未带 1041 时 active=False，零漂移）：
    - 实机 5/5 轮实锤：每次商店刷新全店最多补货 6 次，跨刷店清零；
    - 0★：单品最多补 2 次，75% 概率，+0% 额外加成；
    - 1★【新芽/生长】：每件原价>0商品首购必补，单品最多补 3 次，补货商品 +15%；
    - 2★【滋养】：首购必补，单品最多补 3 次，每次补货叠 +25%（1/2/3 层依次 +25%/+50%/+75%）。
    """
    if not isinstance(state, dict):
        return {
            "active": False,
            "has_hk1": False,
            "has_hk2": False,
            "max_total": ARASHIYAMA_RESTOCK_MAX_PER_SHOP,
            "used_total": 0,
            "rem_total": 0,
            "per_item_cap": 2,
            "first_guaranteed": False,
            "base_prob": 0.75,
            "restock_tbl": {},
        }
    _, lineup_set, _, _has_hk, _, _ = _build_lineup_talent_readers(state)
    active = 1041 in lineup_set
    if not active:
        return {
            "active": False,
            "has_hk1": False,
            "has_hk2": False,
            "max_total": ARASHIYAMA_RESTOCK_MAX_PER_SHOP,
            "used_total": 0,
            "rem_total": 0,
            "per_item_cap": 2,
            "first_guaranteed": False,
            "base_prob": 0.75,
            "restock_tbl": {},
        }
    has_hk2 = _has_hk(1041, 2)
    has_hk1 = has_hk2 or _has_hk(1041, 1)
    # 兜底：若协议 team_mate_map 漏下发 5 位心结，但货架已出现实时 restock_effect_pct，直接反推星级
    max_obs_pct = 0
    for it in (state.get("store_items") or []):
        if isinstance(it, dict):
            pct = max(0, int(it.get("restock_effect_pct", 0) or 0))
            if pct > max_obs_pct:
                max_obs_pct = pct
    if max_obs_pct >= 25:
        has_hk2 = True
        has_hk1 = True
    elif max_obs_pct >= 15:
        has_hk1 = True

    raw_tbl = state.get("item_restock_tbl") or {}
    restock_tbl: dict[int, int] = {}
    if isinstance(raw_tbl, dict):
        for k, v in raw_tbl.items():
            try:
                ik = int(k)
                iv = max(0, int(v or 0))
                if iv > 0:
                    restock_tbl[ik] = iv
            except (TypeError, ValueError):
                continue
    used_total = sum(restock_tbl.values())
    max_total = ARASHIYAMA_RESTOCK_MAX_PER_SHOP
    rem_total = max(0, max_total - used_total)
    per_item_cap = 3 if has_hk1 else 2
    return {
        "active": True,
        "has_hk1": has_hk1,
        "has_hk2": has_hk2,
        "max_total": max_total,
        "used_total": used_total,
        "rem_total": rem_total,
        "per_item_cap": per_item_cap,
        "first_guaranteed": has_hk1,
        "base_prob": 0.75,
        "restock_tbl": restock_tbl,
    }


def _arashiyama_restock_bonus_pct(restock_step: int, profile: dict) -> int:
    """返回某件商品触发第 restock_step 次补货（1..3）后，该补货份获得的额外属性加成百分比。"""
    step = max(1, min(3, int(restock_step)))
    if profile.get("has_hk2"):
        return min(75, 25 * step)
    if profile.get("has_hk1"):
        return 15
    return 0


def calc_arashiyama_item_chain_metrics(
    iid: int,
    price: int,
    base_unit_ev: float,
    avail_budget: int,
    gold_unit_opp: float,
    state: dict,
    *,
    profile: Optional[dict] = None,
    cur_restocked: Optional[int] = None,
    rem_total: Optional[int] = None,
    is_restockable: bool = True,
    stock_num: int = 1,
    is_stat_like: bool = True,
) -> dict:
    """
    估算在当前余额 avail_budget 与剩余全店补货槽 rem_total 下，优先连买商品 iid 的岚山补货期望变现指标：
    - 仅当买完当前库存后仍有预算买下补货出来的额外份、且该额外份边际净赚 > 0 时，补货槽才计入正变现；
    - 2★ 岚山连续补货 1/2/3 次自动叠算 +25%/+50%/+75% 加成，天然鼓励集中把高单件 EV 大件连补叠满；
    - 买不起连补的贵货（如只剩 160 金买 130 金大件）expected_extra_buys=0，避免无脑追贵造成空气库存。
    """
    prof = profile if profile is not None else get_arashiyama_restock_profile(state)
    empty = {
        "can_restock": False,
        "cur_restocked": 0,
        "expected_extra_buys": 0.0,
        "expected_extra_ev": 0.0,
        "expected_extra_net_ev": 0.0,
        "per_slot_net_ev": 0.0,
        "is_stacking": False,
    }
    if not prof.get("active") or not is_restockable:
        return empty

    rem_slots = int(prof["rem_total"] if rem_total is None else rem_total)
    cur_r = int(prof["restock_tbl"].get(int(iid), 0) if cur_restocked is None else cur_restocked)
    per_cap = int(prof["per_item_cap"])
    rem_item_slots = min(rem_slots, max(0, per_cap - cur_r))
    obs_pct = _get_shelf_item_restock_effect_pct(int(iid), state)
    is_stacking = bool((prof.get("has_hk2") and (cur_r > 0 or obs_pct > 0)) or obs_pct >= 25)

    if rem_item_slots <= 0 or not is_stat_like or base_unit_ev <= 0.0:
        return {
            "can_restock": rem_item_slots > 0,
            "cur_restocked": cur_r,
            "expected_extra_buys": 0.0,
            "expected_extra_ev": 0.0,
            "expected_extra_net_ev": 0.0,
            "per_slot_net_ev": 0.0,
            "is_stacking": is_stacking,
        }

    p_i = max(0, int(price))
    # 剥离当前货架已有 restock_effect_pct，还原 0 补货基准单件 EV 再按未来层数递推
    raw_base_ev = base_unit_ev / (1.0 + obs_pct / 100.0) if obs_pct > 0 else base_unit_ev
    # 需先买得起当前第 1 份，剩余预算决定最多还能买几份补货出来的副本
    if avail_budget < p_i:
        return {
            "can_restock": True,
            "cur_restocked": cur_r,
            "expected_extra_buys": 0.0,
            "expected_extra_ev": 0.0,
            "expected_extra_net_ev": 0.0,
            "per_slot_net_ev": 0.0,
            "is_stacking": is_stacking,
        }
    rem_after_first = max(0, int(avail_budget) - p_i)
    max_affordable_extra = rem_item_slots if p_i == 0 else min(rem_item_slots, rem_after_first // p_i)
    if max_affordable_extra <= 0:
        return {
            "can_restock": True,
            "cur_restocked": cur_r,
            "expected_extra_buys": 0.0,
            "expected_extra_ev": 0.0,
            "expected_extra_net_ev": 0.0,
            "per_slot_net_ev": 0.0,
            "is_stacking": is_stacking,
        }

    # 若当前货架原始库存 >= 2，买完现有库存期间有多次独立触发机会，首补成功概率趋近 1 - (1-p)^stock
    base_p = float(prof["base_prob"])
    first_guar = bool(prof["first_guaranteed"])
    stk = max(1, int(stock_num))

    surv_prob = 1.0
    exp_buys = 0.0
    exp_ev = 0.0
    exp_net = 0.0
    for step_idx in range(1, max_affordable_extra + 1):
        target_r = cur_r + step_idx
        if target_r == 1 and first_guar:
            p_step = 1.0
        elif step_idx == 1 and stk > 1:
            p_step = 1.0 - ((1.0 - base_p) ** stk)
        else:
            p_step = base_p
        surv_prob *= p_step
        bonus_pct = _arashiyama_restock_bonus_pct(target_r, prof)
        step_ev = raw_base_ev * (1.0 + bonus_pct / 100.0)
        step_net = step_ev - p_i * max(0.0, float(gold_unit_opp))
        if step_net <= 0.0:
            break
        exp_buys += surv_prob
        exp_ev += surv_prob * step_ev
        exp_net += surv_prob * step_net

    per_slot_net = (exp_net / exp_buys) if exp_buys > 1e-6 else 0.0
    return {
        "can_restock": True,
        "cur_restocked": cur_r,
        "expected_extra_buys": round(exp_buys, 3),
        "expected_extra_ev": round(exp_ev, 2),
        "expected_extra_net_ev": round(exp_net, 2),
        "per_slot_net_ev": round(per_slot_net, 2),
        "is_stacking": is_stacking,
    }


def calc_arashiyama_bundle_restock_bonus(
    picked_entries: list[dict],
    rem_budget: int,
    state: dict,
    *,
    profile: Optional[dict] = None,
    keep_gold_fn: Optional[Callable[[float], float]] = None,
    end_gold_after_picked: float = 0.0,
    is_clearance: bool = False,
) -> float:
    """
    评估购买一组商品 picked_entries 后，利用剩余金币 rem_budget 与全店剩余岚山补货槽，
    继续连买补货出来的优质副本所能带来的额外期望收益（周末返回净 EV 增量，终局清仓返回总属性 EV 增量）：
    - 严格按单槽期望净变现从高到低分配剩余补货槽（<= rem_total），且受真实剩余预算 rem_budget 约束；
    - 买不起连补时自然返回 0.0，高预算时自然引导组合优先纳入高单件 EV 大件并保留现金吃满连补。
    """
    prof = profile if profile is not None else get_arashiyama_restock_profile(state)
    if not prof.get("active") or int(prof.get("rem_total", 0)) <= 0 or not picked_entries:
        return 0.0
    rem_slots = int(prof["rem_total"])
    bud = max(0, int(rem_budget))
    per_cap = int(prof["per_item_cap"])
    first_guar = bool(prof["first_guaranteed"])
    base_p = float(prof["base_prob"])
    restock_tbl = prof["restock_tbl"]

    # 合并同 ID 条目，计算每件可补货属性大件可提供的未来补货层
    by_id: dict[int, dict] = {}
    for e in picked_entries:
        iid = int(e.get("id", 0) or 0)
        if iid <= 0 or not e.get("is_restockable", False):
            continue
        cat = str(e.get("cat") or e.get("kind") or "")
        if cat not in ("special", "stat", "stamina_stat"):
            continue
        u_ev = float(e.get("unit_ev", 0.0) or 0.0)
        if u_ev <= 0.0:
            continue
        cnt = max(1, int(e.get("count", 1) or 1))
        price = max(0, int(e.get("price", 0) or 0))
        prev = by_id.get(iid)
        if prev is None:
            by_id[iid] = {"id": iid, "price": price, "count": cnt, "unit_ev": u_ev}
        else:
            prev["count"] += cnt

    if not by_id:
        return 0.0

    # 为每个商品构造未来补货层候选；2★ 时按单品整条链的均槽收益优先，确保集中叠满 3 层而非拆散
    item_chains: list[tuple[float, int, list[tuple[float, int, float]]]] = []
    for iid, info in by_id.items():
        cur_r = int(restock_tbl.get(iid, 0))
        rem_item = min(rem_slots, max(0, per_cap - cur_r))
        if rem_item <= 0:
            continue
        p_i = info["price"]
        if p_i > bud:
            continue
        obs_pct = _get_shelf_item_restock_effect_pct(iid, state)
        raw_u_ev = info["unit_ev"] / (1.0 + obs_pct / 100.0) if obs_pct > 0 else info["unit_ev"]
        max_steps = rem_item if p_i == 0 else min(rem_item, bud // p_i)
        if max_steps <= 0:
            continue
        steps: list[tuple[float, int, float]] = []
        surv = 1.0
        for s_idx in range(1, max_steps + 1):
            t_r = cur_r + s_idx
            if t_r == 1 and first_guar:
                ps = 1.0
            elif s_idx == 1 and info["count"] > 1:
                ps = 1.0 - ((1.0 - base_p) ** info["count"])
            else:
                ps = base_p
            surv *= ps
            b_pct = _arashiyama_restock_bonus_pct(t_r, prof)
            s_ev = raw_u_ev * (1.0 + b_pct / 100.0)
            steps.append((surv, p_i, s_ev))
        avg_step_ev = sum(sv * ev for sv, _, ev in steps) / max(1e-6, sum(sv for sv, _, _ in steps))
        sort_score = avg_step_ev - (0.0 if is_clearance else 0.35 * p_i)
        item_chains.append((sort_score, iid, steps))

    if not item_chains:
        return 0.0

    item_chains.sort(key=lambda x: (-x[0], x[1]))
    slots_left = float(rem_slots)
    bud_left = float(bud)
    end_g_cur = float(end_gold_after_picked)
    total_bonus = 0.0
    for _, _, steps in item_chains:
        if slots_left <= 1e-6:
            break
        for prob_s, p_s, ev_s in steps:
            if slots_left <= 1e-6:
                break
            if p_s > 0 and bud_left < float(p_s):
                break
            eff_prob = min(prob_s, slots_left)
            exp_cost = eff_prob * float(p_s)
            if is_clearance or keep_gold_fn is None:
                step_gain = eff_prob * ev_s
            else:
                g_opp = keep_gold_fn(end_g_cur) - keep_gold_fn(max(0.0, end_g_cur - exp_cost))
                step_gain = eff_prob * ev_s - g_opp
            if step_gain <= 0.0:
                break
            total_bonus += step_gain
            slots_left -= eff_prob
            bud_left = max(0.0, bud_left - exp_cost)
            end_g_cur = max(0.0, end_g_cur - exp_cost)
    return round(total_bonus, 2)


def order_items_for_arashiyama_restock(
    items: list[dict],
    state: dict,
    *,
    strategy: Optional[dict] = None,
    avail_gold: Optional[int] = None,
    is_final: bool = False,
) -> list[dict]:
    """
    岚山吟子（1041）商店购买先后序统一重排器（未带 1041 或本轮 6 次补货已满时原样返回，绝对零漂移）：
    1. 真免费不占补货槽（orig_price == 0，如老板的赠礼、白神 0★ 赠礼、买5/15补给箱）永远排最前先领；
    2. 本轮剩余补货槽 > 0 时，计算可补货大件（属性大件/白神 2★ 特供）的单槽期望净变现 per_slot_net_ev：
       - 优先把「正在叠层中（2★已补未满）→ 单槽净变现最高且买得起连补」的顶级大件提至药水/Buff/便宜件/
         名雪 0 金折后低 EV 小件之前，并标注 `arashiyama_restock_prio=True` 供 HUD 底栏贴纸遵循；
       - 严格扣减刚需药水费用防挤穿，且自动维护日向巡（1047）返现解锁的可执行预算顺序防死锁。
    """
    if not items or len(items) <= 1:
        return list(items)
    prof = get_arashiyama_restock_profile(state)
    if not prof.get("active") or int(prof.get("rem_total", 0)) <= 0:
        return list(items)

    strat_eff = strategy if strategy is not None else _get_default_strategy()
    shelf_by_id: dict[int, dict] = {}
    for sit in (state.get("store_items") or []):
        if isinstance(sit, dict) and is_store_item_buyable(sit):
            sid = int(sit.get("id", 0) or 0)
            if sid > 0 and sid not in shelf_by_id:
                shelf_by_id[sid] = sit

    gold_now = int(state.get("gold", 0) or 0) if avail_gold is None else int(avail_gold)
    # 1. 分离原价 0 的真免费品（不耗补货槽，永远最先领并把送金币纳入后续预算）
    pure_free: list[dict] = []
    rest_items: list[dict] = []
    free_gold_gain = 0
    pure_free_qty = 0
    for it in items:
        iid = int(it.get("id", 0) or 0)
        shelf_lookup = shelf_by_id.get(iid)
        price = (
            max(0, int(it["price"]))
            if it.get("price") is not None
            else max(0, int((shelf_lookup or {}).get("price", 0) or 0))
        )
        cnt = max(1, int(it.get("count", 1) or 1))
        shelf_it = shelf_lookup or {"id": iid, "price": price, "num": cnt}
        restockable = is_store_item_arashiyama_restockable(shelf_it, state)
        kind = str(it.get("kind") or it.get("cat") or "other")
        if price == 0 and not restockable and kind in ("free", "free_urgent"):
            pure_free.append(dict(it))
            pure_free_qty += cnt
            meta_f = _get_store_item_meta(iid, state) or {}
            free_gold_gain += int(meta_f.get("gold_gain", 0) or 0) * cnt
        else:
            rest_items.append(dict(it))

    if len(rest_items) <= 1:
        return pure_free + rest_items

    has_hinata = get_hinata_rebate_cap(state) > 0
    base_buy_cnt = max(0, int(state.get("normal_store_buy_cnt", 0) or 0))
    free_hinata_reb = (
        calc_hinata_buy3_rebate(state, cur_buy_cnt=base_buy_cnt, step_buys=pure_free_qty, allow_progress_credit=False)[0]
        if (has_hinata and pure_free_qty > 0)
        else 0
    )
    eff_gold = max(0, gold_now + free_gold_gain + free_hinata_reb)
    # 估算非属性刚需药水费用，计算属性大件可连补预算时自动预留防挤穿
    pot_cost_reserve = 0
    for x in rest_items:
        if str(x.get("kind") or x.get("cat") or "") in ("gamble_pot", "passive_pot", "backup_pot", "potion", "restock_pot", "stamina"):
            x_iid = int(x.get("id", 0) or 0)
            x_p = (
                max(0, int(x["price"]))
                if x.get("price") is not None
                else max(0, int((shelf_by_id.get(x_iid) or {}).get("price", 0) or 0))
            )
            pot_cost_reserve += x_p * max(1, int(x.get("count", 1) or 1))
    if is_final:
        gold_unit_opp = 0.0
    else:
        kg_hi = calc_keep_gold_ev(eff_gold, state, strategy=strat_eff)
        kg_lo = calc_keep_gold_ev(max(0, eff_gold - 100), state, strategy=strat_eff)
        gold_unit_opp = max(0.0, (kg_hi - kg_lo) / 100.0) if eff_gold > 0 else 0.35

    # 为每个剩余项打分：高单槽 EV 的可补货大件进 high_restock，其余保留原相对顺序
    scored_rest: list[tuple[int, dict, bool, dict, float, int]] = []
    for idx_r, it in enumerate(rest_items):
        iid = int(it.get("id", 0) or 0)
        shelf_lookup = shelf_by_id.get(iid)
        price = (
            max(0, int(it["price"]))
            if it.get("price") is not None
            else max(0, int((shelf_lookup or {}).get("price", 0) or 0))
        )
        cnt = max(1, int(it.get("count", 1) or 1))
        kind = str(it.get("kind") or it.get("cat") or "other")
        shelf_it = shelf_lookup or {"id": iid, "price": price, "num": cnt}
        restockable = is_store_item_arashiyama_restockable(shelf_it, state)
        is_shira_sp, _ = is_shirakami_special_store_item(iid, price, state)
        meta = _get_store_item_meta(iid, state)
        is_stat_like = bool(
            is_shira_sp
            or kind in ("special", "stat", "stamina_stat")
            or (isinstance(meta, dict) and meta.get("cat") == "stat")
            or (is_final and isinstance(meta, dict) and meta.get("cat") == "stamina" and float(meta.get("stat_delta", 0) or 0) > 0)
        )
        u_ev = 0.0
        if is_shira_sp or kind == "special":
            u_ev = 95.0
        elif isinstance(meta, dict) and meta.get("cat") == "stat":
            s_res = calc_shop_stat_item_ev(
                iid,
                state,
                strat_eff,
                cnt=1,
                rem_trains_override=(0 if is_final else None),
            )
            u_ev = float(s_res.get("ev", 0.0) or 0.0)
        elif is_final and isinstance(meta, dict) and meta.get("cat") == "stamina" and float(meta.get("stat_delta", 0) or 0) > 0:
            s_res = _eval_final_clearance_stamina_stat_item(iid, state, strat_eff, dict(state.get("props") or {}), cnt=1)
            u_ev = float(s_res.get("ev", 0.0) or 0.0)
        elif it.get("ev") is not None:
            u_ev = float(it.get("ev", 0.0) or 0.0) / float(cnt)

        bud_for_chain = eff_gold if is_final else max(0, eff_gold - pot_cost_reserve)
        metrics = calc_arashiyama_item_chain_metrics(
            iid,
            price,
            u_ev,
            bud_for_chain,
            gold_unit_opp,
            state,
            profile=prof,
            is_restockable=restockable,
            stock_num=max(cnt, int(shelf_it.get("num", cnt) or cnt)),
            is_stat_like=is_stat_like,
        )
        # 门槛：必须是可补货属性大件/白神特供，且要么有正的补货变现（买得起连补），要么在终局/叠层中单件净EV高
        is_high_slot = bool(
            restockable
            and is_stat_like
            and metrics["can_restock"]
            and (metrics["per_slot_net_ev"] >= 12.0 or (metrics["is_stacking"] and u_ev >= 20.0))
        )
        scored_rest.append((idx_r, it, is_high_slot, metrics, u_ev, price))

    if not any(x[2] for x in scored_rest):
        return pure_free + rest_items

    # 期望排在前面的大件按「正在叠层 → 单槽净变现 → 单件 EV → 单价」降序；非大件保持原相对顺序
    # 注意：被名雪折成 0 金但原价 > 0 的低 EV 便宜货 (per_slot_net_ev < 高大件) 自动落入低优先级，在大件吃完补货槽后再领！
    high_entries = [x for x in scored_rest if x[2]]
    low_entries = [x for x in scored_rest if not x[2]]
    high_entries.sort(
        key=lambda x: (
            1 if x[3]["is_stacking"] else 0,
            x[3]["per_slot_net_ev"],
            x[4],
            x[5],
            -x[0],
        ),
        reverse=True,
    )
    # 若存在特别高单槽 EV 大件（>= 25 EV/槽），把原本因价格=0 而被标为 free 的低 EV 折后货压到 low_entries
    top_slot_ev = high_entries[0][3]["per_slot_net_ev"]
    if top_slot_ev >= 25.0:
        kept_high = []
        demoted_zero_low = []
        for x in high_entries:
            if x[5] == 0 and x[3]["per_slot_net_ev"] < top_slot_ev * 0.55 and not x[3]["is_stacking"]:
                demoted_zero_low.append(x)
            else:
                kept_high.append(x)
        if kept_high:
            high_entries = kept_high
            low_entries = low_entries + demoted_zero_low

    desired_order: list[tuple[dict, int]] = []
    for x in high_entries:
        it_cp = dict(x[1])
        it_cp["arashiyama_restock_prio"] = True
        desired_order.append((it_cp, x[5]))
    for x in low_entries:
        desired_order.append((dict(x[1]), x[5]))

    # 模拟真实可执行预算顺序（含日向 1047 买3返30）：若队首贵货当前余额买不起，先挑可买得起的垫件触发返现解锁
    ordered_rest: list[dict] = []
    remaining = list(desired_order)
    sim_g = eff_gold
    sim_bc = base_buy_cnt + pure_free_qty
    while remaining:
        picked_pos = None
        for pos, (it_r, p_r) in enumerate(remaining):
            c_r = max(1, int(it_r.get("count", 1) or 1))
            g_tmp = sim_g
            b_tmp = sim_bc
            ok = True
            for _ in range(c_r):
                if g_tmp < p_r:
                    ok = False
                    break
                reb = (
                    calc_hinata_buy3_rebate(state, cur_buy_cnt=b_tmp, step_buys=1, allow_progress_credit=False)[0]
                    if has_hinata
                    else 0
                )
                g_tmp = g_tmp - p_r + reb
                b_tmp += 1
            if ok:
                picked_pos = pos
                sim_g = g_tmp
                sim_bc = b_tmp
                break
        if picked_pos is None:
            # 极端情况（预算仅够单件不足全套或单测无真实金币桩）：尊重期望顺序直接追加剩余项
            ordered_rest.extend(it_r for it_r, _ in remaining)
            break
        it_chosen, _ = remaining.pop(picked_pos)
        ordered_rest.append(it_chosen)

    return pure_free + ordered_rest


# 可被 1011 羽田（道具升级，全品质 55%~65% 升 1 阶）或 1023 清水（商品升级，蓝/紫 40%~50% 升 1 阶）
# 概率升阶且会提高回体量的商店精力药白名单（已满阶精力饮料++/酸奶+/苦味饮料+/怪味饮料++ 及特殊单品不列入）
_UPGRADEABLE_STAMINA_ITEM_IDS = frozenset({
    # 老剧本 ch5：精力饮料 / 精力饮料+ / 酸奶 / 怪味饮料 / 怪味饮料+ / 苦味饮料
    1001, 1002, 1141, 1161, 1162, 1201,
    # 雪原 ch6/ch7：同构双射精力药
    31000, 31001, 31053, 31059, 31060, 31073,
})

_STAMINA_BUY_KINDS = frozenset({
    "stamina", "potion", "passive_pot", "gamble_pot", "backup_pot", "restock_pot",
})


def has_shop_item_upgrade_chance(state: Optional[dict]) -> bool:
    """判定当前阵容是否带商店道具概率升阶天赋（1011 羽田「道具升级」或 1023 清水「商品升级」）。"""
    if not isinstance(state, dict):
        return False
    lineup = {int(x) for x in (state.get("teammate_char_ids") or []) if x}
    main_id = int(state.get("main_char_id", 0) or 0)
    if main_id:
        lineup.add(main_id)
    return (1011 in lineup) or (1023 in lineup)


def is_upgradeable_stamina_store_item(item_id: int, state: Optional[dict] = None) -> bool:
    """判定该商店商品是否为概率升阶后会额外提高回体量的精力药。"""
    iid = int(item_id or 0)
    if iid not in _UPGRADEABLE_STAMINA_ITEM_IDS:
        return False
    meta = _get_store_item_meta(iid, state)
    return bool(meta and meta.get("cat") == "stamina")


def _stamina_item_upgrade_sort_key(item_id: int, state: Optional[dict], orig_idx: int) -> tuple[int, int]:
    """多瓶可升阶精力药组合拆成单步时，优先先买单瓶回体更高者（升阶易一步到位并省小药），同值保持原序。"""
    meta = _get_store_item_meta(int(item_id or 0), state) or {}
    eff_ps, eff_max = get_store_potion_effective_ps(meta, state)
    gain = int(eff_max if meta.get("is_gamble") else (eff_ps or eff_max or 0))
    return (-gain, orig_idx)


def _clean_single_buy_reason(reason: str) -> str:
    if not reason:
        return reason
    return re.sub(r"×\d+", "", reason)


def cap_upgradeable_stamina_buys_for_step(
    items: list[dict],
    state: Optional[dict],
    *,
    is_final: bool = False,
) -> list[dict]:
    """
    带商店道具概率升阶（1011 羽田 / 1023 清水）时的精力药单步防溢出收口：
    - 仅作用于最终输出给玩家的当前下单清单（在 DP 估值与岚山补货预算预留之后执行），
      不破坏低体救场、周末路线 EV 与药水预算预留；
    - 决赛日清仓（is_final=True）买酸奶纯为属性，不限购；
    - 平日/周末当推荐买药包含可升阶精力药且总瓶数 > 1（同款 ×2/×3 或多款拼单）时，
      先只推荐买 1 瓶（买完日志实时刷新体力，若升阶即可省钱防溢出，未升阶自动续推下一瓶）；
    - 若同时含赌狗药与备选稳药，分别把各自组内可升阶精力药收敛为先买 1 瓶。
    """
    if is_final or not items or not has_shop_item_upgrade_chance(state):
        return list(items)

    def _is_gamble_entry(it: dict) -> bool:
        if bool(it.get("is_gamble")) or str(it.get("kind") or "") == "gamble_pot":
            return True
        meta_g = _get_store_item_meta(int(it.get("id", 0) or 0), state) or {}
        return bool(meta_g.get("is_gamble"))

    free_stamina_idxs: list[int] = []
    gamble_idxs: list[int] = []
    safe_stamina_idxs: list[int] = []

    for idx, it in enumerate(items):
        iid = int(it.get("id", 0) or 0)
        kind_or_cat = str(it.get("kind") or it.get("cat") or "")
        if kind_or_cat in ("free", "free_urgent"):
            if is_upgradeable_stamina_store_item(iid, state):
                free_stamina_idxs.append(idx)
        elif kind_or_cat in _STAMINA_BUY_KINDS:
            if _is_gamble_entry(it):
                gamble_idxs.append(idx)
            else:
                safe_stamina_idxs.append(idx)

    drop_idxs: set[int] = set()
    cap_one_idxs: set[int] = set()

    def _cap_group_to_one(group_idxs: list[int]) -> bool:
        if not group_idxs:
            return False
        tot_qty = sum(max(1, int(items[i].get("count", 1) or 1)) for i in group_idxs)
        upg_idxs = [i for i in group_idxs if is_upgradeable_stamina_store_item(int(items[i].get("id", 0) or 0), state)]
        if tot_qty <= 1 or not upg_idxs:
            return False
        keep_idx = min(
            upg_idxs,
            key=lambda i: _stamina_item_upgrade_sort_key(int(items[i].get("id", 0) or 0), state, i),
        )
        cap_one_idxs.add(keep_idx)
        for i in group_idxs:
            if i != keep_idx:
                drop_idxs.add(i)
        return True

    # 1. 若有 0 金可升阶精力药，先领 1 瓶看升阶结果，延后其余免费/付费精力药避免白溢体或花冤枉钱
    if free_stamina_idxs:
        tot_all_stamina = sum(
            max(1, int(items[i].get("count", 1) or 1))
            for i in (free_stamina_idxs + gamble_idxs + safe_stamina_idxs)
        )
        if tot_all_stamina > 1:
            keep_f = min(
                free_stamina_idxs,
                key=lambda i: _stamina_item_upgrade_sort_key(int(items[i].get("id", 0) or 0), state, i),
            )
            cap_one_idxs.add(keep_f)
            for i in (free_stamina_idxs + gamble_idxs + safe_stamina_idxs):
                if i != keep_f:
                    drop_idxs.add(i)
    else:
        # 2. 付费精力药：赌狗药与稳药各自按组收敛至先买 1 瓶
        _cap_group_to_one(gamble_idxs)
        _cap_group_to_one(safe_stamina_idxs)

    if not drop_idxs and not cap_one_idxs:
        return list(items)

    out: list[dict] = []
    for idx, it in enumerate(items):
        if idx in drop_idxs:
            continue
        it_cp = dict(it)
        if idx in cap_one_idxs:
            it_cp["count"] = 1
            it_cp["step_buy_one_for_upgrade"] = True
            if isinstance(it_cp.get("reason"), str):
                it_cp["reason"] = _clean_single_buy_reason(it_cp["reason"])
        out.append(it_cp)
    return out


def build_blizzard_shop_meta(state: dict) -> dict:
    """汇总雪原商店买 5 赠礼进度与岚山原价补货元数据（供 HUD/调用方消费）。"""
    buy_cnt = max(0, int(state.get("normal_store_buy_cnt", 0) or 0))
    thresh = int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD)
    prof = get_arashiyama_restock_profile(state)
    store_items = [it for it in (state.get("store_items") or []) if is_store_item_buyable(it)]
    restockable_ids = [
        int(it["id"]) for it in store_items if is_blizzard_item_restockable(it, state)
    ]
    return {
        "buy_cnt": buy_cnt,
        "threshold": thresh,
        "remaining_for_gift": max(0, thresh - buy_cnt),
        "restock_counts": dict(prof["restock_tbl"]),
        "restock_used": int(prof["used_total"]),
        "restock_remaining": int(prof["rem_total"]),
        "restock_per_item_cap": int(prof["per_item_cap"]),
        "restockable_ids": restockable_ids,
        "has_arashiyama": bool(prof["active"]),
    }


# 持续回体状态映射：306/307/308（原版 #22~24 每日+10/+20/+30体）及 600007（超增强 #23 实机实锤每日+25体，致谢玩家伍樱）
_NIGHTLY_PS_REGEN_STATE_MAP: dict[int, int] = {
    306: 10,
    307: 20,
    308: 30,
    600007: 25,
}


def _get_active_nightly_ps_regen(state: Optional[dict]) -> tuple[int, int]:
    """返回当前生效的每晚持续自动回体 `(daily_ps, max_rem_rounds)`；无持续回体状态时返回 `(0, 0)`。"""
    if not isinstance(state, dict):
        return 0, 0
    active_states = state.get("active_states") or ()
    if not active_states:
        return 0, 0
    state_rounds = state.get("state_rounds") or {}
    total_daily = 0
    max_rem = 0
    for sid, daily in _NIGHTLY_PS_REGEN_STATE_MAP.items():
        if sid in active_states:
            rem_r = int(state_rounds.get(sid, 1) if sid in state_rounds else 1)
            if rem_r > 0:
                total_daily += daily
                if rem_r > max_rem:
                    max_rem = rem_r
    return total_daily, max_rem


def _get_blizzard_schedule_context(
    state: dict,
    strategy: Optional[dict] = None,
) -> dict:
    """雪原越冬合训（ch7 普通 43R / ch6 大师 49R）专属周历、暴风雪、温泉、雪灯祭与 11010 薪火之灯前瞻。"""
    exp_r = infer_exp_round(state)
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    mode = get_blizzard_mode(cid) or BLIZZARD_MODES[7]
    week_no = min(7, (max(1, exp_r) - 1) // 7 + 1)
    cur_temp = _get_blizzard_temperature(state)
    temp_tier = get_temperature_tier(state) or (
        "extreme_cold" if cur_temp <= -31 else ("severe_cold" if cur_temp <= -21 else "cold")
    )
    witch_burst = bool(state.get("witch_burst")) or (9903300 in (state.get("active_states") or set()))
    lamp = _get_blizzard_lamp_info(state)
    lamp_tram = int(lamp["trammel"])
    lamp_next_ev = lamp["next_event"]
    wish_gated = is_blizzard_wish_gated(state)

    next_bliz = next((br for br in BLIZZARD_ROUNDS["blizzard_rounds"] if br >= exp_r), None)
    bliz_left = (next_bliz - exp_r) if next_bliz is not None else None

    target_pot_ps = 122
    safe_ps_floor = 86
    next_week_trains = 4
    lookahead_notes: list[str] = []
    weekday_next_turn_heal = 0
    weekday_next_turn_auto_heal = 0
    weekday_next_turn_choice_heal = 0
    weekday_heal_note = ""
    fri_camp_heal = _blizzard_camp_lv3_fri_heal(state, exp_r=exp_r)

    # 平日训练前瞻（绝不套用 ch5 哨子 ID70/71 与 R10/R36 假回体）
    # 实机 4 局 12/12 样本实锤：
    # - 周五 (5/12/19/26/33/40) 次日为周末不弹；决赛周 (44/46) 次日为比赛；
    # - ER=9 (次日 ER=10 固定集训事件)、ER=17 (次日 ER=18 固定温泉前夕事件)、
    #   ER=23/24 (次日 ER=24/25 固定温泉剧情)、大师 ch6 ER=32 (次日 ER=33 固定雪灯预感 6103002) 会占槽顶掉下训灯事件；
    # - ER=22 (温泉周一) 次日 ER=23 (温泉周二) 为空槽，实机已实锤可正常弹出薪火之灯事件！
    if int(state.get("round_type", 1) or 1) == 1:
        blocked_next_lamp_rounds = (5, 9, 12, 17, 19, 23, 24, 26, 33, 40, 44, 46)
        if cid == 6:
            blocked_next_lamp_rounds = blocked_next_lamp_rounds + (32,)
        can_pop_lamp_next = (
            exp_r not in blocked_next_lamp_rounds
            and not _blizzard_is_final_train(state, exp_r, int(state.get("round", 1) or 1))
        )
        if lamp_next_ev == 6101002 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 40
            weekday_heal_note = "🏮薪火之灯50熟：下训前可触发回体(+40体/+40金)"
        elif lamp_next_ev == 6101004 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 70
            weekday_heal_note = "🏮薪火之灯70熟：下训前可触发事件(+70体/上限+100)"
        elif lamp_next_ev == 6101006 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 70
            weekday_heal_note = "🏮薪火之灯满熟：下训前可触发事件(+70体/+50金)"

        if not weekday_heal_note:
            if witch_burst and cid == 6:
                weekday_heal_note = "🏮雪灯祭爆发期(训练+20%·三系加成+30%)"
            elif 22 <= exp_r <= 25:
                weekday_heal_note = "♨️温泉合宿(R22~R25全设施Lv5)"
            elif next_bliz is not None and bliz_left is not None and 1 <= bliz_left <= 4:
                weekday_heal_note = f"❄️距R{next_bliz}暴风雪{bliz_left}回合(当前{cur_temp}°C)"
            elif cid == 7 and exp_r >= 40:
                weekday_heal_note = "🏁普通模式最后平日训(周末后R43最终赛)"
            elif cid == 6 and exp_r >= 46:
                weekday_heal_note = "🏆大师决赛周最后平日训"

        active_regen_daily_b, active_regen_rem_b = _get_active_nightly_ps_regen(state)
        if active_regen_daily_b > 0:
            weekday_next_turn_auto_heal = max(weekday_next_turn_auto_heal, active_regen_daily_b)
            regen_note_b = f"💚持续回体+{active_regen_daily_b}/晚(剩{active_regen_rem_b}天)"
            weekday_heal_note = f"{weekday_heal_note} | {regen_note_b}".strip(" | ")
        weekday_next_turn_heal = max(weekday_next_turn_choice_heal, weekday_next_turn_auto_heal)
        if fri_camp_heal > 0:
            camp_note_b = f"⛺营舍Lv3今晚回+{fri_camp_heal}体"
            weekday_heal_note = f"{weekday_heal_note} | {camp_note_b}".strip(" | ")

    hud_lookahead = ""
    if week_no == 1:
        next_week_trains = 5
        target_pot_ps = 122
        safe_ps_floor = 86
        lookahead_notes.append(f"❄️ 下周一R8暴风雪+第2周5训(R8~R12)，周日建议保持 90~122 体")
        hud_lookahead = "❄️ 下周R8暴风雪+5训 · 周日建议留 90~122 体"
    elif week_no == 2:
        next_week_trains = 4
        target_pot_ps = 122
        safe_ps_floor = 86
        lookahead_notes.append("📅 下周R15比赛后接4训(R16~R19)，周日建议补至 90~122 体")
        hud_lookahead = "📅 下周R15赛后4训 · 周日建议留 90~122 体"
    elif week_no == 3:
        next_week_trains = 5
        target_pot_ps = 128
        safe_ps_floor = 98
        lookahead_notes.append("♨️ 下周温泉合宿4训全Lv5(R22~R25)+周五常规训，周日建议补至 105~128 体进场")
        hud_lookahead = "♨️ 下周温泉4训全Lv5(R22~R25) · 建议周日补足体力"
    elif week_no == 4:
        next_week_trains = 4
        target_pot_ps = 124
        safe_ps_floor = 88
        lookahead_notes.append("📅 下周R29比赛后接4训(R30~R33)，周日建议补至 95~124 体")
        hud_lookahead = "📅 下周R29赛后4训 · 周日建议补至 ≥95 体"
    elif week_no == 5:
        next_week_trains = 5
        target_pot_ps = 126
        safe_ps_floor = 92
        if cid == 6:
            if _is_ch6_snow_lantern_reachable(state, exp_r):
                lookahead_notes.append("🏮 下周R36暴风雪+雪灯祭5训(训练+20%·三系加成+30%)，周日建议补至 100~126 体")
                hud_lookahead = "🏮 下周雪灯祭5训爆发 · 周日建议补至 ≥100 体"
            else:
                lookahead_notes.append("❄️ 当前温度未达 -20°C（R36雪灯祭无望），周日建议补至 100~126 体应对下周5训")
                hud_lookahead = "❄️ 下周R36暴风雪(无雪灯祭) · 周日建议补至 ≥100 体"
        else:
            lookahead_notes.append("❄️ 下周R36暴风雪+普通模式最终训练周5训(R36~R40)，周日建议补至 100~126 体")
            hud_lookahead = "❄️ 下周R36暴风雪+5训 · 周日建议补至 ≥100 体"
    elif week_no == 6:
        if cid == 7:
            next_week_trains = 0
            target_pot_ps = 0
            safe_ps_floor = 0
            lookahead_notes.append("🏁 普通模式决战前周末(R41~R42后即R43终战·无后续训练)：余钱可留作R43终店或当周属性")
            hud_lookahead = "🏁 普通模式终战前周末 · 无需留体，余钱可购属性"
        else:
            next_week_trains = 2
            target_pot_ps = 90
            safe_ps_floor = 74
            if witch_burst:
                lookahead_notes.append("🏮 雪灯祭爆发期(训练+20%·三系加成+30%)")
            lookahead_notes.append("🏆 大师决赛周剩2训(R44+R46)，周日补至 80~92 体即可")
            hud_lookahead = (
                "🏮 雪灯祭爆发中 · 大师决赛周剩2训"
                if witch_burst
                else "🏆 大师决赛周剩2训 · 周日留 80~92 体即可"
            )
    else:
        next_week_trains = 0
        target_pot_ps = 0
        safe_ps_floor = 0
        lookahead_notes.append("🎓 终局赛前收官：余钱可直接清仓商店属性")
        hud_lookahead = "🎓 终局收官 · 余钱可直接购属性"

    # 薪火之灯待弹回体事件平滑下调下周买药目标（防溢体）
    if next_week_trains > 0 and lamp_next_ev in (6101002, 6101004, 6101006):
        lamp_heal_est = {6101002: 40, 6101004: 60, 6101006: 70}[lamp_next_ev]
        if lamp_heal_est >= 60:
            target_pot_ps = min(target_pot_ps, 98 if week_no != 3 else 112)
            safe_ps_floor = min(safe_ps_floor, 68 if week_no != 3 else 84)
        else:
            target_pot_ps = min(target_pot_ps, 108 if week_no != 3 else 118)
            safe_ps_floor = min(safe_ps_floor, 76 if week_no != 3 else 90)

    # 持续回体状态（306/307/308/600007）跨周续航下调周末买药目标水位（防满体/高体持回体还买冤枉药）
    active_regen_daily_bw, active_regen_rem_bw = _get_active_nightly_ps_regen(state)
    if next_week_trains > 0 and active_regen_daily_bw > 0 and active_regen_rem_bw >= 2:
        regen_drop_bw = min(32, int(round(active_regen_daily_bw * min(1.4, (active_regen_rem_bw - 1) * 0.65))))
        target_pot_ps = max(75, target_pot_ps - regen_drop_bw)
        safe_ps_floor = max(55, min(target_pot_ps, safe_ps_floor - int(round(regen_drop_bw * 0.75))))
        lookahead_notes.append(f"💚当前持续回体+{active_regen_daily_bw}/晚(剩{active_regen_rem_bw}天)，下周续航充裕")

    # 望月/克拉丽丝被动底线保护
    lineup_cids = set(state.get("teammate_char_ids") or [])
    if state.get("main_char_id"):
        lineup_cids.add(state.get("main_char_id"))
    if (1012 in lineup_cids or 1009 in lineup_cids) and next_week_trains >= 2 and lamp_next_ev != 6101006:
        ps_cap_ctx = get_ps_max(state)
        safe_ps_floor = min(115, safe_ps_floor + 6)
        target_pot_ps = min(ps_cap_ctx, target_pot_ps + 6)

    w_sched = (strategy or {}).get("weights") or {}
    wk_ps_offset = int(w_sched.get("weekend_target_ps_offset", 0) or 0)
    if wk_ps_offset != 0 and next_week_trains > 0:
        eff_off = int(round(wk_ps_offset * 0.5)) if (week_no == 6 and cid == 6) else wk_ps_offset
        safe_off = int(round(eff_off * 0.8))
        ps_cap_ctx = get_ps_max(state)
        safe_ps_floor = max(55, safe_ps_floor + safe_off)
        target_pot_ps = min(ps_cap_ctx, max(75, safe_ps_floor, target_pot_ps + eff_off))
        safe_ps_floor = min(target_pot_ps, safe_ps_floor)

    return {
        "exp_round": exp_r,
        "week_no": week_no,
        "whistle_tram": 0,
        "queued_id70": False,
        "queued_id71": False,
        "next_whistle_event": None,
        "target_pot_ps": target_pot_ps,
        "safe_ps_floor": safe_ps_floor,
        "next_week_trains": next_week_trains,
        "lookahead_notes": lookahead_notes,
        "hud_lookahead": hud_lookahead,
        "weekday_next_turn_heal": weekday_next_turn_heal,
        "weekday_next_turn_auto_heal": weekday_next_turn_auto_heal,
        "weekday_next_turn_choice_heal": weekday_next_turn_choice_heal,
        "weekday_heal_note": weekday_heal_note,
        "friday_night_camp_heal": fri_camp_heal,
        "is_blizzard": True,
        "blizzard_mode": mode["mode_key"],
        "temperature": cur_temp,
        "temp_tier": temp_tier,
        "next_blizzard_round": next_bliz,
        "blizzard_rounds_left": bliz_left,
        "witch_burst": witch_burst,
        "lamp_trammel": lamp_tram,
        "lamp_next_event": str(lamp_next_ev) if lamp_next_ev else None,
        "wish_gated": wish_gated,
    }


def calc_real_stat_gain(cur_v: int, max_v: int, raw_gain: float, apply_1200_discount: bool = True) -> int:
    """
    计算游戏内当场面板真实的单次属性增加量：
    1. 属性上限硬截断 (property_max_tbl)：已达或超过 max_v 的部分直接归零（+0）；
    2. 全局 1200 属性折半线 (2026-12-02 64/64 实机日志实锤)：
       平时训练（含彩圈乘区）与所有 sub_type=20 固定属性获取（商店道具/街机/扭蛋/事件/老虎机/驻留队友）
       统一在当前属性 <1200 区间享受 100% 面板入账，跨过或处于 >=1200 区间向下取整折半 (// 2)。
    """
    if not isinstance(raw_gain, (int, float)) or not math.isfinite(raw_gain) or raw_gain <= 0 or cur_v >= max_v:
        return 0
    raw_i = int(round(raw_gain))
    if apply_1200_discount:
        below_1200 = max(0, min(raw_i, 1200 - cur_v))
        above_1200 = max(0, raw_i - below_1200)
        eff = below_1200 + (above_1200 // 2)
    else:
        eff = raw_i
    return min(eff, max(0, max_v - cur_v))


def calc_raw_cap_headroom(cur_v: int, max_v: int) -> int:
    """
    计算从当前面板值 cur_v 填满上限 max_v 最多可吸收的「折半前原始属性点」容量：
    - max_v <= 1200：全程不折半，容量 = max_v - cur_v；
    - cur_v >= 1200：每 2 点原始属性才占 1 点上限空间，容量 = (max_v - cur_v) * 2；
    - 跨 1200 区间：1200 以下按 1:1，1200 以上按 2:1。
    """
    if cur_v >= max_v:
        return 0
    if max_v <= 1200:
        return max_v - cur_v
    if cur_v >= 1200:
        return (max_v - cur_v) * 2
    return (1200 - cur_v) + (max_v - 1200) * 2


def _softplus(x: float) -> float:
    """数值稳定的 softplus(x) = log(1 + exp(x))。"""
    if x > 30.0:
        return x
    if x < -30.0:
        return math.exp(x)
    return math.log1p(math.exp(x))


def _estimate_stat_raw_flow(rem_trains: int) -> tuple[float, float]:
    """
    估算 <1200 条件维度在剩余 rem_trains 训内的折半前原始流入均值 mu 与离散度 sigma：
    2026-12-03 基于 51 局 >=9500 (N=6707) + 79 局 >=9000 + 全 116 局交叉拟合：
    - mu = 52.0 * rem - 15.0, sigma = 7.0 * rem + 25.0
    - >=9500 ECE: 0.0555 -> 0.0043 (降 13 倍)，典型补短区预测 0.183 vs 实测 0.180。
    """
    rem = max(0.0, float(rem_trains))
    mu = 52.0 * rem - 15.0
    sigma = 7.0 * rem + 25.0
    return mu, sigma


def _estimate_cap_raw_flow(rem_trains: int) -> tuple[float, float]:
    """估算属性上限触顶评估用的全 6 维无条件原始流入均值与离散度（51 局高分归档 52~65/rem 中点 58/rem）。"""
    rem = max(0.0, float(rem_trains))
    return 58.0 * rem, 8.0 * rem + 30.0


def estimate_under_1200_final_prob(
    cur_v: int,
    max_v: int,
    rem_trains: int,
    raw_gain: float = 0.0,
) -> float:
    """
    基于全局 1200 折半与「终局路径无关定理」（51 局 >=9500 归档实测拟合）：
    估算本次 raw_gain 原始属性加点中，在毕业结算时仍停留在 <1200（真实保留 1.0x 终局 Rank = 2.0 EV/原始点
    而非 0.5x 终局 Rank = 1.0 EV/原始点）的等效概率 p_under：
    - cur_v >= 1200：已过线，终局必 >=1200 → 0.0；
    - max_v <= 1200：上限不超 1200，绝不会折半 → 1.0；
    - raw_gain > 0 时采用闭式解析积分按 1200 线严格分段：
      eff_g = min(raw_gain, 1200 - cur_v)
      p = sigma * (softplus((gap - mu)/sigma) - softplus((gap - eff_g - mu)/sigma)) / raw_gain
      与 rem_trains <= 0 连续收敛且满足严格可加性；
    - rem_trains <= 0（R48 毕业前最后清仓）：严格返回 eff_g / raw_gain（raw_gain<=0 时返回 1.0）。
    """
    if cur_v >= 1200:
        return 0.0
    if max_v <= 1200:
        return 1.0
    gap = float(1200 - cur_v)
    gain_f = max(0.0, float(raw_gain))
    if rem_trains <= 0:
        if gain_f <= 0.0:
            return 1.0
        eff_g = min(gain_f, gap)
        return max(0.0, min(1.0, eff_g / gain_f))
    mu, sigma = _estimate_stat_raw_flow(rem_trains)
    if gain_f > 1e-6:
        eff_g = min(gain_f, gap)
        if eff_g <= 0.0:
            return 0.0
        z_hi = (gap - mu) / sigma
        z_lo = (gap - eff_g - mu) / sigma
        p_avg = sigma * (_softplus(z_hi) - _softplus(z_lo)) / gain_f
        return max(0.0, min(1.0, p_avg))
    z = max(-12.0, min(12.0, (gap - mu) / sigma))
    return 1.0 / (1.0 + math.exp(-z))


def calc_1200_marginal_weight(
    st_id: int,
    props: dict,
    prop_max: dict,
    rem_trains: int,
    raw_gain: float = 0.0,
) -> float:
    """
    返回绝对标尺下的终局 1200 边际权重 w_1200 = 1.0 + P(终局<1200)（锚定 1 EV = 0.5 终局 Rank）：
    - 取消旧版 / mean_m 归一化，防止有维度终局不过 1200 时把已过线维压成 0.75x、相对买药/留金/经理打折；
    - 已过 1200 维（及高概率必破 1200 维）恒锚定 1.000；
    - 真过不了 1200 的收官短板维与 R48 清仓 <1200 段自动升至最高 2.000；
    - 对 rem_trains > 0 的大额跨 1200 增益，通过 estimate_under_1200_final_prob 按 <1200 / >=1200 严格分段计价。
    """
    cur_v = int(props.get(st_id, 200))
    max_v = int(prop_max.get(st_id, 1600))
    return 1.0 + estimate_under_1200_final_prob(cur_v, max_v, rem_trains, raw_gain=raw_gain)


def _calc_train_cap_proximity_mult(
    cur_v: int,
    max_v: int,
    cap_decay_start: float,
    rem_trains: int,
) -> float:
    """
    训练端与固定属性端共享的近顶衰减系数：
    - 在 [cap_decay_start, 1.0] 区间内从 1.00 C0 连续线性平滑衰减至 0.55，消除 0.92 处的 -30% 垂直断崖；
    - 严格仅按训前 cur_v / max_v 单调非增，保证对任意固定状态 raw_gain 单调性严格成立；
    - 已触顶归 0；末训 (rem_trains <= 0) 无未来溢出风险，不衰减 (1.0)。
    """
    if cur_v >= max_v:
        return 0.0
    if rem_trains <= 0:
        return 1.0
    ratio = cur_v / max(1, max_v)
    if ratio <= cap_decay_start:
        return 1.0
    span = max(0.01, 1.0 - cap_decay_start)
    t = min(1.0, max(0.0, (ratio - cap_decay_start) / span))
    return round(1.0 - 0.45 * t, 4)


def calc_stat_gain_ev(
    st_id: int,
    raw_gain: float,
    props: dict,
    prop_max: dict,
    strategy: dict = None,
    round_num: int = 20,
    apply_1200_discount: bool = True,
    rem_trains: int = 10,
) -> tuple[float, int]:
    """
    统一将原始固定属性加点 raw_gain（扭蛋/街机小游戏/商店属性道具/剧情固定加点）转化为
    (绝对标尺终局等效属性当量 EV, 当场面板真实入账属性点 real_gain)：
    - 1 EV 锚定 0.5 终局 Rank（>=1200 的 1 点原始属性）；
    - real_gain 严格反映点下去这一瞬间面板实际增加的点数（含 >=1200 折半与上限截断，供界面提示与属性递推）；
    - apply_1200_discount=True：先按 calc_raw_cap_headroom() 截断超出上限 max_v 的溢出原始点，
      再乘绝对标尺权重 calc_1200_marginal_weight()（已过线 1.0x，真过不了 1200 最高 2.0x，跨线精确分段）；
    - apply_1200_discount=False（如 1152 老板的赠礼+ 真正免折半）：<1200 面板段与普通加点同尺，
      >=1200 面板段免折半直接享 2.0 EV/面板点（绝对标尺，无 /mean_m 扭曲）；
    - 清理旧时代 ratio<0.45 补短 1.08 叠乘，仅保留 rem_trains > 0 的近顶防溢出衰减。
    """
    cur_v = int(props.get(st_id, 200))
    max_v = int(prop_max.get(st_id, 1600))
    real_gain = calc_real_stat_gain(cur_v, max_v, raw_gain, apply_1200_discount=apply_1200_discount)
    if real_gain <= 0:
        return 0.0, 0
    if rem_trains <= 0:
        # R48 毕业清仓（无后续缓冲可凑整）：无论是否跨 1200 或免折半，每 1 点真实面板入账
        # 严格等于 1.0 终局 Rank = 2.0 EV，消除 >=1200 奇数 raw_gain 被 //2 吞掉 1 点仍虚增 +1.0 EV 的失真
        raw_scaled_ev = 2.0 * float(real_gain)
    elif apply_1200_discount:
        eff_raw = min(float(raw_gain), float(calc_raw_cap_headroom(cur_v, max_v)))
        if eff_raw <= 0.0:
            return 0.0, 0
        w_1200 = calc_1200_marginal_weight(st_id, props, prop_max, rem_trains, raw_gain=eff_raw)
        raw_scaled_ev = eff_raw * w_1200
    else:
        below_panel = max(0, min(real_gain, max(0, 1200 - cur_v)))
        above_panel = max(0, real_gain - below_panel)
        below_ev = 0.0
        if below_panel > 0:
            p_u_below = estimate_under_1200_final_prob(cur_v, max_v, rem_trains, raw_gain=float(below_panel))
            below_ev = float(below_panel) * (1.0 + p_u_below)
        raw_scaled_ev = below_ev + float(above_panel) * 2.0

    focus_st, focus_bonus = get_active_focus(strategy)
    is_focus_stat = bool(focus_st and int(st_id) == focus_st)
    strat_stat_w = ((strategy or {}).get("weights") or {}).get("stat_base_value") or {}
    bw = float(strat_stat_w.get(str(int(st_id)), FIXED_STAT_BASE_W.get(int(st_id), 1.0)))
    if is_focus_stat:
        bw = bw * focus_bonus
    if rem_trains <= 0:
        return round(raw_scaled_ev * bw, 1), real_gain

    # 统一复用训前 cur_v 驱动的 C0 连续近顶衰减，保证对固定状态 raw_gain 严格单调非减且无 0.92 断崖
    decay_thresh = 0.94 if is_focus_stat else 0.92
    prox_mult = _calc_train_cap_proximity_mult(cur_v, max_v, decay_thresh, rem_trains)
    return round(raw_scaled_ev * bw * prox_mult, 1), real_gain


def classify_shared_story_event(ev_id: str, ev_name: str, state: dict = None) -> Optional[str]:
    """
    将剧情事件统一归类到「通用日程/事件模板」或「角色专属心愿链」：
    - 优先级 1：全角色完全一致的固定日程/通用技能事件（R10 集训/圣诞 "camp_r10"、
                R36 许愿 "wish_r36"、角色/经理技能事件 "skill_event"、雪原抗寒 "blizzard_skill_event"），
                必须先于 910xxxx 心愿兜底判定，防止新角色编入 910xxxx 号段的 R10/R30 固定事件（如 9104720 日向巡圣诞事件）被截胡；
    - 优先级 2：91xxxx / 910xxxx 角色专属心愿链 ("char_wish")；
    - 优先级 3：全角色统一结构的通用事件模板（加练事件 "extra_train"、器材冒头事件 "equip_burst"、球星卡日常 "card_daily"）。
    """
    eid_str = str(ev_id or "").strip()
    eid_num = int(eid_str) if eid_str.isdigit() else 0
    ename = str(ev_name or "")

    # 1. R10 集训/圣诞三选一（全角色固定 R10 出现，奖励结构一致：随机2项属性各+10 / 回体+30 / 金币+30；
    #    部分新角色如 5200290 岚山吟子圣诞事件、9104720 日向巡圣诞事件采用圣诞主题文案）
    if (
        "集训" in ename
        or "圣诞事件" in ename
        or (81001 <= eid_num <= 81034)
        or eid_num in (5200182, 5200186, 5200290, 9104720)
    ):
        return "camp_r10"

    # 2. R36/R30 许愿/新年三选一（全角色固定出现，奖励统一为 双推荐+20 / +40体 / +50金；
    #    部分新角色如 9104722 日向巡新年事件采用新年主题文案；雪原新角色/剧本段延伸至 81074~81120+）
    if (
        "许愿" in ename
        or "新年事件" in ename
        or (81035 <= eid_num <= 81120)
        or eid_num in (5200190, 5200192, 9104722)
    ):
        return "wish_r36"

    # 3. 角色/经理技能事件（统一 1=婉拒+10体 / 2=答应得随机比赛技能）
    if "技能事件" in ename or (5300220 <= eid_num <= 5300299):
        return "skill_event"

    # 3.5 雪原剧本抗寒技能事件《雪原的历练》（大师 ch6 第 6 周 R39 二选一：1=恢复精力 / 2=转盘必得「踏雪游龙」）
    # 实机 6/6 日志核验 6103208 (episode=6103204) 与 6103233 (episode=6103205)，其余暴风雪通关组合共用同事件名
    if ("雪原的历练" in ename) or (eid_num in (6103208, 6103233)):
        return "blizzard_skill_event"

    # 4. 角色专属心愿剧情链（91xxxx / 910xxxx）：不同角色差异化核心，严禁与普通加练/器材混淆
    if (910000 <= eid_num <= 919999) or (9100000 <= eid_num <= 9199999):
        return "char_wish"

    # 5. 加练事件（注意：老角色多为 1=婉拒+10体/2=陪练，20090+ 新角色部分反序，由对偶补全保序）
    if "加练事件" in ename or ("失败" not in ename and ((15000 <= eid_num <= 15099) or (20080 <= eid_num <= 20150))):
        return "extra_train"

    # 6. 器材冒头事件（除口哨/薪火之灯等熟练度三选一外，凡带选项的器材事件均为 1=获得属性 / 2=获得属性上限）
    if (
        "熟练度" not in ename
        and eid_num not in (70, 71, 6101002, 6101004, 6101006)
        and (
            (11000000 <= eid_num <= 39999999)
            or bool(re.search(r"[·・][一二三四五1-5]$", ename.strip()))
            or ("一砖入魂" in ename)
            or ("起跳之星" in ename)
            or (_get_equip_pref_stat_by_name(ename) > 0)
            or (
                eid_num >= 10000000
                and isinstance(state, dict)
                and (eid_num // 1000) not in NON_CRIT_EQUIPMENT_IDS
                and (eid_num // 1000) != BLIZZARD_LAMP_EQUIP_ID
                and (
                    (eid_num // 1000) in (state.get("supactor_trammel") or {})
                    or (eid_num // 1000) in (state.get("supactor_card_to_cfg") or {}).values()
                )
            )
        )
    ):
        return "equip_burst"

    # 7. 日常球星卡事件（100001..100200）
    if 100001 <= eid_num <= 100200:
        return "card_daily"

    return None


def _infer_event_branches(ev_id: str, ev_name: str, event_db: dict, state: dict = None) -> dict:
    """获取或按通用模板 / 事件 ID 段自动推导事件各选项的基础属性/精力/金币/上限收益结构。"""
    eid_num = int(ev_id) if str(ev_id).isdigit() else 0
    existing = json.loads(json.dumps(event_db.get(str(ev_id), {}).get("branches", {})))
    shared_kind = classify_shared_story_event(str(ev_id), ev_name, state=state)

    if shared_kind == "camp_r10":
        # 实证修正 (2026-12-25 16:56 实机日志 81001 澪奈集训事件 b1 实锤)：
        # 选1严格 0 耗体 (ps 112→112)，直接给予随机 2 项属性各 +10（实测 104体能592→602 / 105运控426→436，共+20，rank+20）；
        # 旧版 ps=-20 / est_stat_ev=32.0 源自早期 81005 单次训练扣体串台脏样本，现已彻底纠偏。
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 0
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"]["random_prop"] = 10
        existing["1"]["random_prop_count"] = 2
        existing["1"].pop("random_rec_prop", None)
        existing["1"].pop("est_stat_ev", None)
        existing["1"]["label"] = "选项1(随机2项属性各+10)"

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 30, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 30
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"].pop("random_prop", None)
        existing["2"].pop("random_prop_count", None)
        existing["2"].pop("est_stat_ev", None)
        existing["2"]["label"] = "选项2(回体⚡+30)"

        # 实证修正：26/26局日志证实 R36『许愿事件』为第6周周一 100% 必出固定事件（即使 R10 集训选2回+30体也必出许愿），选3不再虚增开启许愿的 chain_ev
        existing.setdefault("3", {"count": 0, "effect_id": None, "ps": 0, "coins": 30, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 30
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"].pop("chain_ev", None)
        existing["3"].pop("random_prop", None)
        existing["3"].pop("random_prop_count", None)
        existing["3"].pop("est_stat_ev", None)
        existing["3"]["label"] = "选项3(金币💰+30)"
    elif shared_kind == "wish_r36":
        rec_stats = get_char_rec_stats(state or {})
        rec_props = {str(st_id): 20 for st_id in rec_stats}
        rec_names_str = "/".join(STAT_NAMES.get(st_id, str(st_id)) for st_id in rec_stats)
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 0
        existing["1"]["coins"] = 0
        existing["1"]["props"] = rec_props
        existing["1"]["max_props"] = {}
        existing["1"].pop("est_stat_ev", None)
        existing["1"]["label"] = f"选项1(推荐属性{rec_names_str}各+20)"

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 40, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 40
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"]["label"] = "选项2(大回体⚡+40)"

        existing.setdefault("3", {"count": 0, "effect_id": None, "ps": 0, "coins": 50, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 50
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"]["label"] = "选项3(金币💰+50)"
    elif shared_kind == "skill_event":
        is_mgr_skill = (eid_num == 5300226) or ("经理" in str(ev_name or ""))
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({
            "ps": 10,
            "coins": 0,
            "props": {},
            "max_props": {},
            "label": "选项1(维持原计划·⚡精力+10)" if is_mgr_skill else "选项1(婉拒邀请·⚡精力+10)",
        })
        existing["1"].pop("est_stat_ev", None)
        existing["1"].pop("must_pick_skill", None)

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].update({
            "ps": 0,
            "coins": 0,
            "props": {},
            "max_props": {},
            "est_stat_ev": 80.0,
            "must_pick_skill": True,
            "label": "选项2(临时改练法·获得随机比赛技能)" if is_mgr_skill else "选项2(热情答应·获得随机比赛技能)",
        })
    elif shared_kind == "blizzard_skill_event":
        # 雪原大师模式第 6 周(R39)《雪原的历练》二选一（6/6 实机日志证实 branch_idx=2 触发转盘发放抗寒技能 5000042/5000043）：
        # 选项 1 = 恢复精力（保留本地实测回体值，未观测时按基线 +10 估价）；
        # 选项 2 = 转盘必得抗寒技能「踏雪游龙」（剧本核心，must_pick_skill=True 无论精力多低恒排第一位）。
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        obs_ps = int(existing["1"].get("ps") or 0)
        existing["1"].update({
            "ps": obs_ps if obs_ps > 0 else 10,
            "coins": 0,
            "props": {},
            "max_props": {},
            "label": f"选项1(恢复精力·⚡+{obs_ps})" if obs_ps > 0 else "选项1(恢复精力)",
        })
        existing["1"].pop("est_stat_ev", None)
        existing["1"].pop("must_pick_skill", None)

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].update({
            "ps": 0,
            "coins": 0,
            "props": {},
            "max_props": {},
            "est_stat_ev": 120.0,
            "must_pick_skill": True,
            "label": "选项2(剧本抗寒技能·踏雪游龙)",
        })
    elif shared_kind == "extra_train":
        # 加练事件实测规律（18/18 角色全命中）：
        # - ID <= 20089（15001~15046 及 20082~20088）：选项 1=婉拒加练(⚡精力+10, eff=392)，选项 2=陪同加练(💪推荐属性+10, eff=439)；
        # - ID >= 20090（先斗/真崎/降旗/希雅等新角色）：选项 1/2 严格反序（1=陪同加练，2=婉拒加练）。
        # 若库里已观测到任意一侧分支，优先按实测分支对称补全；两侧均未收录时按 20090 分界线自动模板化，新角色 0 接管。
        def _is_decline(br: dict) -> bool:
            return int(br.get("effect_id") or 0) == 392 or int(br.get("ps") or 0) >= 10

        def _is_accept(br: dict) -> bool:
            return int(br.get("effect_id") or 0) == 439 or (
                int(br.get("ps") or 0) == 0 and (bool(br.get("props")) or float(br.get("est_stat_ev") or 0) > 0)
            )

        b1 = existing.get("1")
        b2 = existing.get("2")
        if not b1 and not b2 and eid_num > 0:
            reversed_order = (eid_num >= 20090)
            decline_key, accept_key = ("2", "1") if reversed_order else ("1", "2")
            existing[decline_key] = {
                "count": 0,
                "effect_id": 392,
                "ps": 10,
                "coins": 0,
                "props": {},
                "max_props": {},
                "label": f"选项{decline_key}(婉拒加练·⚡精力+10)",
            }
            existing[accept_key] = {
                "count": 0,
                "effect_id": 439,
                "ps": 0,
                "coins": 0,
                "props": {},
                "max_props": {},
                "est_stat_ev": 8.0,
                "label": f"选项{accept_key}(陪同加练·💪属性+5~10+队友成长)",
            }
            b1 = existing.get("1")
            b2 = existing.get("2")
        if b1 and not b2:
            if _is_decline(b1):
                existing["2"] = {
                    "count": 0,
                    "effect_id": 439,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "est_stat_ev": 8.0,
                    "label": "选项2(陪同加练·💪属性+5~10+队友成长)",
                }
            elif _is_accept(b1):
                existing["2"] = {
                    "count": 0,
                    "effect_id": 392,
                    "ps": 10,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "label": "选项2(婉拒加练·⚡精力+10)",
                }
        elif b2 and not b1:
            if _is_decline(b2):
                existing["1"] = {
                    "count": 0,
                    "effect_id": 439,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "est_stat_ev": 8.0,
                    "label": "选项1(陪同加练·💪属性+5~10+队友成长)",
                }
            elif _is_accept(b2):
                existing["1"] = {
                    "count": 0,
                    "effect_id": 392,
                    "ps": 10,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "label": "选项1(婉拒加练·⚡精力+10)",
                }
        for bk in ("1", "2"):
            br = existing.get(bk)
            if not br:
                continue
            if _is_decline(br):
                br["ps"] = max(10, int(br.get("ps") or 0))
                br.setdefault("label", f"选项{bk}(婉拒加练·⚡精力+10)")
                if not br.get("label"):
                    br["label"] = f"选项{bk}(婉拒加练·⚡精力+10)"
            elif _is_accept(br):
                if not br.get("props") and not br.get("max_props") and not br.get("est_stat_ev"):
                    br["est_stat_ev"] = 8.0
                if not br.get("label"):
                    br["label"] = f"选项{bk}(陪同加练·💪属性+5~10+队友成长)"
    elif shared_kind == "equip_burst":
        # 器材冒头二选一（全器材通用规律：1=获得属性 / 2=获得属性上限；支持单属性、双属性及未入库新器材）
        def _clean_stat_dict(raw_map: dict) -> dict[str, int]:
            out: dict[str, int] = {}
            for k_s, v_n in (raw_map or {}).items():
                if str(k_s).isdigit() and int(v_n or 0) > 0:
                    out[str(k_s)] = int(v_n)
            return out

        def _format_stat_label(stat_map: dict[str, int], suffix: str) -> str:
            items = sorted(stat_map.items(), key=lambda kv: int(kv[0]))
            if len(items) == 1:
                sk, sv = items[0]
                return f"获得{STAT_NAMES.get(int(sk), sk)}{suffix}+{sv}"
            names_join = "/".join(STAT_NAMES.get(int(sk), sk) for sk, _ in items)
            return f"获得{names_join}{suffix}"

        b1_obs_props = _clean_stat_dict((existing.get("1") or {}).get("props") or {})
        b2_obs_max = _clean_stat_dict((existing.get("2") or {}).get("max_props") or {})

        inferred_stat_k = None
        if not b1_obs_props and not b2_obs_max:
            # 优先按事件名匹配器材（因早期起跳之星/千金一掷/神谕之牌共用 310030xx 前缀，不可直接按 //1000 误判为一砖入魂）
            st_by_name = _get_equip_pref_stat_by_name(str(ev_name or ""))
            if st_by_name:
                inferred_stat_k = str(st_by_name)
            elif "一砖入魂" in str(ev_name or "") or (str(ev_id).startswith("3100301") and eid_num <= 31003012):
                inferred_stat_k = "101"
            elif "起跳之星" in str(ev_name or "") or eid_num == 31003013:
                inferred_stat_k = "102"
            elif eid_num >= 10000000 and (eid_num // 1000) != 31003:
                st_by_cfg = _get_equip_pref_stat(eid_num // 1000)
                if st_by_cfg:
                    inferred_stat_k = str(st_by_cfg)

        if b1_obs_props or b2_obs_max or inferred_stat_k:
            if b1_obs_props:
                synth_b2_max = dict(b1_obs_props)
            elif b2_obs_max:
                synth_b2_max = dict(b2_obs_max)
            else:
                synth_b2_max = {inferred_stat_k: 40}

            if b1_obs_props:
                synth_b1_props = dict(b1_obs_props)
            elif b2_obs_max:
                # 历史仅观测到上限侧（如一砖入魂·二 上限+70）时，属性侧保守按单维封顶 40 对称补齐
                synth_b1_props = {k: min(40, v) for k, v in b2_obs_max.items()}
            else:
                synth_b1_props = {inferred_stat_k: 40}

            if "1" not in existing:
                existing["1"] = {
                    "count": 0,
                    "effect_id": 1,
                    "ps": 0,
                    "coins": 0,
                    "props": synth_b1_props,
                    "max_props": {},
                    "label": f"选项1({_format_stat_label(synth_b1_props, '属性')})",
                }
            else:
                if not _clean_stat_dict(existing["1"].get("props") or {}):
                    existing["1"]["props"] = synth_b1_props
                if not existing["1"].get("label"):
                    existing["1"]["label"] = f"选项1({_format_stat_label(_clean_stat_dict(existing['1'].get('props') or {}) or synth_b1_props, '属性')})"

            if "2" not in existing:
                existing["2"] = {
                    "count": 0,
                    "effect_id": 2,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": synth_b2_max,
                    "label": f"选项2({_format_stat_label(synth_b2_max, '上限')})",
                }
            else:
                if not _clean_stat_dict(existing["2"].get("max_props") or {}):
                    existing["2"]["max_props"] = synth_b2_max
                if not existing["2"].get("label"):
                    existing["2"]["label"] = f"选项2({_format_stat_label(_clean_stat_dict(existing['2'].get('max_props') or {}) or synth_b2_max, '上限')})"
        else:
            # 全新未收录器材兜底：即便尚未知晓对应单维属性，也严格按「1=获得属性 vs 2=获得属性上限」算 EV，绝不回落至回体/低精力误导文案
            existing.setdefault(
                "1",
                {
                    "count": 0,
                    "effect_id": 1,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "random_prop": 40,
                    "label": "选项1(获得属性)",
                },
            )
            if not existing["1"].get("props") and not existing["1"].get("random_prop"):
                existing["1"]["random_prop"] = 40
            if not existing["1"].get("label"):
                existing["1"]["label"] = "选项1(获得属性)"

            existing.setdefault(
                "2",
                {
                    "count": 0,
                    "effect_id": 2,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "random_max_prop": 40,
                    "label": "选项2(获得属性上限)",
                },
            )
            if not existing["2"].get("max_props") and not existing["2"].get("random_max_prop"):
                existing["2"]["random_max_prop"] = 40
            if not existing["2"].get("label"):
                existing["2"]["label"] = "选项2(获得属性上限)"
    elif eid_num == 6101002:
        # 薪火之灯 11010 50熟专属事件（三选一竖排：选1 随机上限+100 / 选2 精力+40 / 选3 金币+40）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["random_max_prop"] = max(100, int(existing["1"].get("random_max_prop") or 0))
        existing["1"]["label"] = f"选项1(随机上限+{existing['1']['random_max_prop']})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110004, "ps": 40, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = max(40, int(existing["2"].get("ps") or 0))
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{existing['2']['ps']})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110006, "ps": 0, "coins": 40, "props": {}, "max_props": {}})
        existing["3"]["coins"] = max(40, int(existing["3"].get("coins") or 0))
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{existing['3']['coins']})"
    elif eid_num == 6101004:
        # 薪火之灯 11010 70熟专属事件（三选一竖排：选1 随机上限+100 / 选2 精力+70[实机62→130触顶+68] / 选3 金币+50[3/3实锤]）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["random_max_prop"] = max(100, int(existing["1"].get("random_max_prop") or 0))
        existing["1"]["label"] = f"选项1(随机上限+{existing['1']['random_max_prop']})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110010, "ps": 70, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = max(70, int(existing["2"].get("ps") or 0))
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{existing['2']['ps']})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110012, "ps": 0, "coins": 50, "props": {}, "max_props": {}})
        existing["3"]["coins"] = max(50, int(existing["3"].get("coins") or 0))
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{existing['3']['coins']})"
    elif eid_num == 6101006:
        # 薪火之灯 11010 100熟专属事件（三选一竖排：选1 随机上限+100 / 选2 精力+70 / 选3 金币+50）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["random_max_prop"] = max(100, int(existing["1"].get("random_max_prop") or 0))
        existing["1"]["label"] = f"选项1(随机上限+{existing['1']['random_max_prop']})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110016, "ps": 70, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = max(70, int(existing["2"].get("ps") or 0))
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{existing['2']['ps']})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110018, "ps": 0, "coins": 50, "props": {}, "max_props": {}})
        existing["3"]["coins"] = max(50, int(existing["3"].get("coins") or 0))
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{existing['3']['coins']})"
    elif eid_num == 70 or ("70熟练度" in ev_name and "薪火之灯" not in ev_name and not str(ev_id).startswith("61010")):
        cap_70 = 80
        existing.setdefault("1", {"count": 0, "effect_id": 41004181, "ps": 40, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 40
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"].pop("random_max_prop", None)
        existing["1"]["label"] = "选项1(大回体⚡+40)"

        # 实证修正：选项2为六维随机1项属性上限+80，强制清空历史按字典累加的多维 max_props 脏数据
        existing.setdefault("2", {"count": 0, "effect_id": 41004182, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 0
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"]["random_max_prop"] = cap_70
        existing["2"]["label"] = f"选项2(随机1项上限📈+{cap_70})"

        existing.setdefault("3", {"count": 0, "effect_id": 41004183, "ps": 0, "coins": 40, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 40
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = "选项3(金币💰+40)"
    elif eid_num == 71 or ("100熟练度" in ev_name and "薪火之灯" not in ev_name and not str(ev_id).startswith("61010")):
        # 支援口哨 1 星觉醒词条(effect 2206)将 70/100 熟上限事件升级至合计 210 点（80 + 130 = 210；0觉为 +100）
        cap_71 = 130 if _get_whistle_awake_level() >= 1 else 100
        existing.setdefault("1", {"count": 0, "effect_id": 41004184, "ps": 70, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 70
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"].pop("random_max_prop", None)
        existing["1"]["label"] = "选项1(超大幅回体⚡+70)"

        # 实证修正：选项2为六维随机1项属性上限+130/+100，严禁把多次随机命中的不同属性叠成五维齐加
        existing.setdefault("2", {"count": 0, "effect_id": 41004185, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 0
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"]["random_max_prop"] = cap_71
        existing["2"]["label"] = f"选项2(随机1项上限📈+{cap_71})"

        existing.setdefault("3", {"count": 0, "effect_id": 41004186, "ps": 0, "coins": 50, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 50
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = "选项3(金币💰+50)"
    elif eid_num == 400105 or "理事长的神秘理疗" in ev_name:
        # 实机真值：选项1稳定+10体(eff=401)；选项2为60%概率推荐属性+30/40%扣10体(eff=402/403)；选项3为30%概率推荐属性+60/70%扣10体(eff=404/405)
        existing.setdefault("1", {"count": 0, "effect_id": 401, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "选项1(稳健回体⚡+10)"})

        for b_k, eff_k, r_gain, w_rate in (("2", 402, 30, 0.60), ("3", 404, 60, 0.30)):
            existing.setdefault(b_k, {"count": 0, "effect_id": eff_k, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
            w_pct = int(round(w_rate * 100))
            f_pct = 100 - w_pct
            existing[b_k].update({
                "ps": 0,
                "coins": 0,
                "props": {},
                "max_props": {},
                "random_prop": r_gain,
                "random_rec_prop": True,
                "win_rate": w_rate,
                "fail_ps": -10,
                "label": f"选项{b_k}(🎲{w_pct}%推荐属性+{r_gain}/{f_pct}%⚡-10)",
            })
            existing[b_k].pop("est_stat_ev", None)
    elif eid_num == 5200094 or "神秘的梦" in ev_name:
        # 实证修正：选项1稳定+10体(eff=417)；选项3大成功(eff=420, 3/5)真·全六维各+10(≥1200折半+5)，失败(eff=418, 2/5)精力-10且0属性
        existing.setdefault("1", {"count": 0, "effect_id": 417, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "选项1(稳回精力⚡+10)"})

        existing.setdefault("2", {"count": 0, "effect_id": 419, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].update({
            "ps": 0,
            "coins": 0,
            "props": {},
            "max_props": {},
            "random_prop": 30,
            "win_rate": 0.50,
            "fail_ps": -10,
            "label": "选项2(🎲50%随机1项+30/50%⚡-10)",
        })
        existing["2"].pop("est_stat_ev", None)

        all6_ten = {str(k): 10 for k in (101, 102, 103, 104, 105, 106)}
        existing.setdefault("3", {"count": 0, "effect_id": 420, "ps": 0, "coins": 0, "props": all6_ten, "max_props": {}})
        existing["3"].update({
            "ps": 0,
            "coins": 0,
            "props": all6_ten,
            "max_props": {},
            "win_rate": 0.55,
            "fail_ps": -10,
            "label": "选项3(🎲55%全六维各+10/45%⚡-10)",
        })
        existing["3"].pop("est_stat_ev", None)
    elif eid_num == 5100005 or "海边的波子汽水" in ev_name:
        # 海滩合宿周三(R24)单节点自动随机奖励：服务器在 +20/+30/+60体 与 全六维各+10 之间随机发一种，并非同时获得
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 35, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({
            "ps": 35,
            "coins": 0,
            "props": {},
            "max_props": {},
            "label": "海滩自动随机奖励(⚡+20~60体 或 全六维各+10)",
        })
    elif shared_kind == "card_daily":
        existing.setdefault("1", {"count": 0, "effect_id": 7000, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 10
        existing["1"].setdefault("label", "选项1(上/左·稳回精力)")

        existing.setdefault("2", {"count": 0, "effect_id": eid_num - 92922, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].setdefault("label", "选项2(下/右·加属性或上限)")
        if not existing["2"].get("props") and not existing["2"].get("max_props"):
            existing["2"]["est_stat_ev"] = 15.5

    return existing


def has_doumeki_in_lineup(state: dict) -> bool:
    """判定 5 人阵容中是否包含百目鬼 剑 (1013，解锁每周六『周末加训』weekend_train=true)。"""
    if state.get("weekend_train"):
        return True
    if state.get("main_char_id") == 1013:
        return True
    return 1013 in (state.get("teammate_char_ids") or [])


def has_doumeki_star2(state: dict) -> bool:
    """判定 5 人阵容中是否包含 2 星及以上百目鬼 剑 (1013，心结 10132 解锁周六/周日任选一天加训)。"""
    if not has_doumeki_in_lineup(state):
        return False
    char_talents = state.get("char_talents") or {}
    tmap = char_talents.get(1013) or char_talents.get("1013") or {}
    return tmap.get(10132, 0) > 0 or tmap.get("10132", 0) > 0


def _has_nogami_in_lineup(state: Optional[dict]) -> bool:
    """判定当前 5 人育成阵容是否包含 1037 野上 泷（主控或陪练）。"""
    if not isinstance(state, dict):
        return False
    try:
        if int(state.get("main_char_id") or 0) == 1037:
            return True
    except (TypeError, ValueError):
        pass
    for cid in (state.get("teammate_char_ids") or ()):
        try:
            if int(cid) == 1037:
                return True
        except (TypeError, ValueError):
            continue
    return False


def is_note_egg_exhausted(state: dict) -> bool:
    """
    判定本局后续是否已不可能再刷出 #82『笔记继承』彩蛋（含老剧本 1082/11082 与雪原 30052/30120/30202）。
    实机日志分剧本交叉实锤：
    1. 单局限 1 次（一旦本局已刷出或已购入，后续不再返场）；
    2. 东部老剧本 (ch5，2026-12-14 156 局全量归档实锤)：
       - 常规无野上阵容仅在前 4 周周末（W1~W4，R06~R28）刷新 #82，第 5 周起周末（R34+）彻底移出奖池（0/203）；
       - 含 1037 野上 泷 阵容的前 6 周周五额外出行（含 W5 R33 / W6 R40）仍可能刷出 #82，过完 R40（exp_r >= 41）彻底结束；
    3. 雪原新剧本 (ch6/ch7，2026-12-25 实机日志双证：无野上 ch6 W5D7 ER=35 与 W6D6 ER=41 均实刷 30052)：
       - 无论是否带野上，W1~W6 全部周末（至 R42 周日）均会正常刷新笔记继承彩蛋 30052，至进入第 7 周（exp_r >= 43）退出窗口。
    注意：当回合眼前池正展示笔记彩蛋时，对这颗彩蛋本体的购买估值不受此函数影响。
    """
    if not isinstance(state, dict):
        return False
    if bool(state.get("note_egg_bought", False)) or bool(state.get("note_egg_seen", False)):
        return True
    g_list = state.get("gashapon_list") or []
    if any(is_note_egg_cfg_id(int(item.get("cfg_id", 0) or 0), state) for item in g_list):
        return True
    exp_r = infer_exp_round(state)
    if is_blizzard_chapter(state):
        return exp_r >= 43
    if _has_nogami_in_lineup(state):
        return exp_r >= 41
    return exp_r >= 29


def _has_next_week_note_egg_window(
    state: dict,
    week_no: int,
    *,
    is_weekday_outing: bool = False,
) -> bool:
    """
    判定当前决策结束、带入「下一窗口」（常规周末结束进下周；或野上平日额外出行结束进后续窗口）后，
    本局是否仍存在尚未结束的笔记继承彩蛋刷新窗口：
    - 东部老剧本 (ch5)：
      * 无野上阵容：仅 W1~W4 周末会出 #82 -> 仅 W1~W3 周末结束进下周（W2~W4）需为下周留 120 金，W4 周末结束进 W5 起解除；
      * 含野上阵容：额外拥有 W5 周五(R33) / W6 周五(R40) 窗口 -> W1~W5 周末结束进下周均保留底仓，W6 周五 R40 结束后解除；
    - 雪原新剧本 (ch6/ch7)：
      * 无论是否带野上，W1~W6 全部周末（至 W6 周日 R42）均可能刷出 30052 -> W1~W5 周末结束进下周（W2~W6）均保留底仓，
        平日额外出行在 W1~W6（week_no <= 6）结束后仍接本周末窗口，W6 周末结束后解除。
    """
    if is_note_egg_exhausted(state):
        return False
    if is_blizzard_chapter(state):
        return (week_no <= 6) if is_weekday_outing else (week_no <= 5)
    has_nogami = _has_nogami_in_lineup(state)
    if is_weekday_outing:
        exp_r = infer_exp_round(state)
        return (exp_r < 40) if has_nogami else (week_no <= 4)
    return (week_no <= 5) if has_nogami else (week_no <= 3)


def _get_weekday_supply_vps_scale(strategy: Optional[dict]) -> Optional[float]:
    """
    平日补给/买药/剧情事件回体势能标定：
    - 非训练流（或社区自定义权重）压低 stamina_potential_scale_weekday（vps_wd < vps_wk）
      以抑制低合训期盲目休息时，买药与剧情事件回体回退到更稳健的 vps_wk 标尺，避免连坐误杀补给；
    - training_flow（1.0/1.0）及未压低平日势能的策略恒返 None（零漂移）。
    """
    w = (strategy or {}).get("weights") or {}
    vps_wd = float(w.get("stamina_potential_scale_weekday", 1.0))
    vps_wk = float(w.get("stamina_potential_scale_weekend", 1.0))
    return max(0.0, vps_wk) if vps_wd < vps_wk else None


def calc_stamina_potential(
    ps: int,
    state: dict,
    *,
    extra_w_gain: int = 0,
    cap_override: Optional[int] = None,
    sched_ctx: Optional[dict] = None,
    is_weekend: Optional[bool] = None,
    strategy: Optional[dict] = None,
    vps_scale_override: Optional[float] = None,
    pre_train_buffer: int = 0,
) -> float:
    """
    全引擎唯一凹形体力势函数 V_ps(ps)（统一驱动平日扣体、6号回体、平时休息、剧情事件与周末 DP）：
    - 周末 (wk_mode=True)：彻底解耦「真实低体失败/逼休区 (<55 / 55~75)」与「下周 4 训不休息线 safe_ps_floor」，
      锚定商店药水与周末弹性补给，根治 87/130 健康安全区间被按 1.60~1.80 EV/体 算价与决赛前满血买药的扭曲；
    - 周中 (wk_mode=False)：按 105 局实盘全 7 周精确 Bellman DP 校准，采用五段非递增斜率 (55 / 75 / 95 / cap-12)
      并按真实周中连训链分档（W4 海滩 / W3·W5·W6 无回体硬仗含 R36 许愿 / W1·W2 常规 / W6 周五 R40 决赛前夕），
      根治周中刚性连训误套周末药水底价与 W6 周中 (R36~R39) 误用决赛 2 训斜率导致的精力严重降权；
    - 同步感知动态 ps_max (130/140 破限)、W6/R44/R46 剩余训封顶归零、以及平日下训前固定回体事件 next_heal；
    - 全分支严格满足边际斜率非递增与拐点单调，保证全局单调非减、凹性与同回合 Telescoping 零重复计价。
    """
    exp_r = infer_exp_round(state)
    round_num = int(state.get("round", 1) or 1)
    has_dm = has_doumeki_in_lineup(state)
    wk_mode = (state.get("round_type") == 2) if is_weekend is None else bool(is_weekend)

    # 1. 毕业后无剩余耗体训练：体力势能严格归零（雪原 ch7 普通 43R 严格按 R40/R41/R43 收官，绝不误套 49R）
    is_bliz_vps = is_blizzard_chapter(state)
    bliz_cid_vps = int(state.get("chapter_cfg_id", 5) or 5) if is_bliz_vps else 5
    if is_bliz_vps and bliz_cid_vps == 7:
        if exp_r >= 43 or (exp_r >= 41 and not wk_mode):
            return 0.0
        if not wk_mode and not has_dm and exp_r >= 40:
            return 0.0
    else:
        if exp_r >= 48:
            return 0.0
        if not has_dm and (exp_r >= 46 if exp_r > 0 else round_num >= 28):
            return 0.0

    ctx = (
        get_upcoming_schedule_context(state, extra_whistle_gain=extra_w_gain, strategy=strategy)
        if (sched_ctx is None or extra_w_gain > 0)
        else sched_ctx
    )
    if wk_mode and int(ctx.get("next_week_trains", 4)) == 0:
        return 0.0

    ps_cap = get_ps_max(state)
    cap = max(ps_cap, int(cap_override or ps_cap))
    week_no = int(ctx.get("week_no", min(7, (max(1, exp_r) - 1) // 7 + 1)))

    lineup_cids = set(state.get("teammate_char_ids") or [])
    if state.get("main_char_id"):
        lineup_cids.add(state.get("main_char_id"))
    has_mo_or_cl = (1012 in lineup_cids) or (1009 in lineup_cids)

    # 2. 确定分段拐点与非递增斜率（周一~周四五段刚性连训曲线 vs 周末/周五衔接周末弹性补给曲线）
    # - 常规周五 (exp_r ∈ {5,12,19,26,33}) 完训后即进入周末弹性补给体系，延续价值严格对齐本周末 V_wk(ps)
    #   （周六百目鬼加训低体风险已由 score_training_turn 单独精准刻画），消除周五→周六跨日势能跳崖；
    # - 平日挂载多日神之庇佑 (state_id=205, round_num>=2) 时，明日全训练锁 0% 失败，剥离 0~55 低体失败悬崖溢价 (s1=s2)。
    is_fri_transition = (not wk_mode) and (exp_r in (5, 12, 19, 26, 33))
    use_wk_curve = wk_mode or is_fri_transition
    has_next_day_zero_fail_shield = (
        (not wk_mode)
        and (205 in (state.get("active_states") or ()))
        and (int((state.get("state_rounds") or {}).get(205, 0) or 0) >= 2)
    )
    use_five_seg = False
    b4 = cap
    s5 = 0.0
    if is_bliz_vps and bliz_cid_vps == 7 and (not wk_mode) and exp_r == 40 and has_dm:
        # 雪原普通模式 R40 周五（百目鬼阵容）：训后仅剩 R41 省体周六加训
        b1, b2, b3 = min(cap, 38), min(cap, 50), min(cap, 56)
        s1, s2, s3, s4 = 1.10, 0.60, 0.25, 0.0
    elif is_bliz_vps and bliz_cid_vps == 7 and (not wk_mode) and exp_r == 39:
        # 雪原普通模式 R39 周四：非百目鬼剩 R40 1 训，百目鬼剩 R40+R41
        mo_add = 4 if has_mo_or_cl else 0
        if has_dm:
            b1, b2, b3 = min(cap, 55), min(cap, 70), min(cap, 78 + mo_add)
            s1, s2, s3, s4 = 1.35, 0.90, 0.65, 0.0
        else:
            t_r39 = min(cap, 70 + mo_add)
            b1, b2, b3 = min(cap, 55), t_r39, t_r39
            s1, s2, s3, s4 = 1.30, 0.85, 0.0, 0.0
    elif not wk_mode and exp_r in (46, 47) and has_dm:
        # 百目鬼 R46/R47 训后仅剩 R48 省体周六加训（耗体 -4~-6，50+ 体 0% 失败）
        b1, b2, b3 = min(cap, 38), min(cap, 50), min(cap, 56)
        s1, s2, s3, s4 = 1.10, 0.60, 0.25, 0.0
    elif not wk_mode and exp_r in (44, 45):
        # 决赛周第 1 训/半决赛日 (R44/R45)：非百目鬼仅剩 R46 1 训（~70 体封顶），百目鬼剩 R46+R48（~78 体封顶）
        mo_add = 4 if has_mo_or_cl else 0
        if has_dm:
            b1, b2, b3 = min(cap, 55), min(cap, 70), min(cap, 78 + mo_add)
            s1, s2, s3, s4 = 1.35, 0.90, 0.65, 0.0
        else:
            t_r44 = min(cap, 70 + mo_add)
            b1, b2, b3 = min(cap, 55), t_r44, t_r44
            s1, s2, s3, s4 = 1.30, 0.85, 0.0, 0.0
    elif use_wk_curve:
        # 周末及常规周五衔接模式：保持清醒的药水/周末行动弹性补给曲线（单调非减严格凹，跨步 Telescoping 零双计）
        # - 老剧本 ch5 W3 (R20/R21) 与雪原 W3 (R20/R21) 紧接 5 连训全 Lv5 且次周店大多无药，
        #   无排队回体事件（ch5 哨子 ID70/71 或雪原薪火之灯 6101002/6101004/6101006）时升级为五段防炸曲线，
        #   有排队回体事件则降回四段清醒曲线并压低尾段 s4 防溢出；
        # - 2026-12-25 雪原 W5 (R33 周五 / R34~R35 周末) 实盘 + Bellman DP 校准（严保老剧本 ch5 零漂移）：
        #   雪原 W6 为 5 训（大师雪灯祭 5 训实收追平温泉、均耗体 27.2 且 6/6 局 W6 商店 0 常规回体药；普通 ch7 为终局 5 训），
        #   无待弹薪火之灯回体事件时：
        #     * ch6 雪灯祭可达或 ch7 普通：升级为「次温泉」五段曲线 (55/75/95/target_pot_ps)，斜率 (1.90, 1.75, 1.55, 1.25, 0.40)
        #       （Δ(62→130)=94.1 EV 稳压 100 金顶配困难街机，Δ(80→130)=63.6 EV 80+体无药不强迫大休硬弃困难街机、有药仍闭眼买）；
        #     * ch6 雪灯祭不可达：温和四段 (1.65, 1.40, 1.15, 0.38)（全定义域严格受雪灯可达支配）；
        #   有待弹薪火之灯回体事件时统一降回四段并按回体量压低 s4（+60/+70→0.22，+40→0.28）防溢体。
        b1 = min(cap, 55)
        b2 = min(cap, 75)
        raw_target = int(ctx.get("target_pot_ps", 110))
        lamp_next_ev = str(ctx.get("lamp_next_event") or "") if is_bliz_vps else ""
        has_queued_lamp_heal = lamp_next_ev in ("6101002", "6101004", "6101006")
        has_queued_big_lamp_heal = lamp_next_ev in ("6101004", "6101006")
        has_queued_heal_ev = bool(ctx.get("queued_id70") or ctx.get("queued_id71") or has_queued_lamp_heal)
        expand_weeks = (2, 3, 4, 5) if is_bliz_vps else (2, 3, 4)
        if cap > ps_cap and week_no in expand_weeks and not has_queued_heal_ev:
            raw_target += (cap - ps_cap)

        is_bliz_w5_high = (
            is_bliz_vps
            and week_no == 5
            and (bliz_cid_vps == 7 or _is_ch6_snow_lantern_reachable(state, exp_r))
        )
        if week_no == 3 and not has_queued_heal_ev:
            use_five_seg = True
            b3 = min(cap, 95)
            b4 = min(cap, max(b3, raw_target))
            s1, s2, s3, s4, s5 = 1.90, 1.75, 1.60, 1.40, 0.42
        elif is_bliz_w5_high and not has_queued_heal_ev:
            use_five_seg = True
            b3 = min(cap, 95)
            b4 = min(cap, max(b3, raw_target))
            s1, s2, s3, s4, s5 = 1.90, 1.75, 1.55, 1.25, 0.40
        else:
            b3 = min(cap, max(b2, raw_target))
            if week_no == 3:
                s1, s2, s3, s4 = 1.65, 1.35, 1.05, 0.42
            elif week_no == 4:
                s1, s2, s3, s4 = 1.50, 1.15, 0.98, 0.38
            elif week_no == 2:
                s1, s2, s3, s4 = 1.50, 1.15, 0.88, 0.35
            elif week_no == 1:
                s1, s2, s3, s4 = 1.45, 1.10, 0.80, 0.36
            elif week_no == 5:
                if is_bliz_vps:
                    if is_bliz_w5_high:
                        # ch6 雪灯祭可达 / ch7 普通，但有待弹薪火之灯回体事件兜底 -> 四段降档防溢出
                        s1, s2, s3, s4 = 1.65, 1.35, 1.05, 0.38
                    elif not has_queued_heal_ev:
                        # ch6 雪灯祭不可达且无待弹灯事件 -> 温和上调（仍为 5 训 0 药，全段严格受雪灯可达支配）
                        s1, s2, s3, s4 = 1.65, 1.40, 1.15, 0.38
                    else:
                        # ch6 雪灯祭不可达且有待弹灯事件 -> 保守四段防溢出
                        s1, s2, s3, s4 = 1.55, 1.20, 0.90, 0.32
                else:
                    s1, s2, s3, s4 = 1.45, 1.10, 0.78, 0.28
            else:
                # week_no == 6（进决赛仅剩 2 训，超出 target_ps 完全溢出归零）
                s1, s2, s3, s4 = 1.30, 0.95, 0.70, 0.00

            if ctx.get("queued_id71") or has_queued_big_lamp_heal:
                s4 = min(s4, 0.22)
            elif ctx.get("queued_id70") or has_queued_lamp_heal:
                s4 = min(s4, 0.28)
    else:
        # 周中模式 (周一~周四 + R40 周五)：按 105 局实盘全 7 周 Bellman DP 校准的五段刚性连训凹势曲线
        # 拐点 0 <= 55 <= 75 <= 95 <= b4 <= cap，斜率 s1 >= s2 >= s3 >= s4 >= s5 >= 0：
        # - 0~55: 高危断体/失败悬崖区；55~75: 失败边缘+望月断档区；75~95: 1训即掉险核心续航区；
        # - 95~b4: 健康蓄水区；b4~cap: 近顶防溢出区（R40 周五进决赛仅剩 2 训，超线归零）
        use_five_seg = True
        b1 = min(cap, 55)
        b2 = min(cap, 75)
        b3 = min(cap, 95)
        if exp_r == 40:
            raw_target = 96 + (6 if has_mo_or_cl else 0)
            b4 = min(cap, max(b3, raw_target))
            s1, s2, s3, s4, s5 = 1.30, 0.95, 0.70, 0.70, 0.00
        else:
            b4 = min(cap, max(b3, cap - 12))
            if (22 <= exp_r <= 25) if is_bliz_vps else (22 <= exp_r <= 26):
                # W4 海滩全 Lv5 高耗体 5 训（雪原温泉为 R22~R25 共 4 训，R26 周五已恢复常规训练）
                s1, s2, s3, s4, s5 = 1.90, 1.65, 1.45, 1.15, 0.35
            elif (15 <= exp_r <= 19) or (29 <= exp_r <= 33) or (36 <= exp_r <= 39):
                # W3 / W5 / W6 周中无回体高 Lv 4 训（含 R36 许愿本身，后接 4 训 + 决赛 2 训）
                s1, s2, s3, s4, s5 = 1.80, 1.58, 1.38, 1.05, 0.32
            else:
                # W1 (R01~R04) / W2 (R08~R11 常规周中)
                s1, s2, s3, s4, s5 = 1.75, 1.52, 1.30, 1.00, 0.30

    # 3. 周中周一~周四次日回体前瞻分流（彻底区分「多选一排队事件」与「真·强制自动回体」）：
    #    - 多选一排队事件 (R10/ID70/ID71/6101002/6101004/6101006)：高体时次日可改拿金币/上限而不必强行溢体，
    #      效仿周末曲线做三档温和斜率折扣并强制非递增，绝不再硬平移水位截顶归零（根治 74~106 体事件回体误报 EV 0）；
    #    - 强制自动回体 (每晚持续回体 306/307/308、ch5 R24 自动回体)：保持水位右移 min(cap, ps + max(0, 0.80*auto - pre_train_buffer))，
    #      训前剧情事件通过 pre_train_buffer 扣除本回合 1 训耗体缓冲，避免与次日自动回体误判提前撞顶；
    #    - 常规周五已走周末延续曲线（内化下周初全部固定/哨子/灯回体），不再重复折算防双计。
    if "weekday_next_turn_auto_heal" in ctx or "weekday_next_turn_choice_heal" in ctx:
        auto_heal = int(ctx.get("weekday_next_turn_auto_heal", 0) or 0)
        choice_heal = int(ctx.get("weekday_next_turn_choice_heal", 0) or 0)
    else:
        auto_heal = int(ctx.get("weekday_next_turn_heal", 0) or 0)
        choice_heal = 0

    if not use_wk_curve and choice_heal > 0:
        if choice_heal >= 60:
            m1, m2, m3, m4, m5 = 0.62, 0.48, 0.36, 0.28, 0.55
        elif choice_heal >= 40:
            m1, m2, m3, m4, m5 = 0.72, 0.58, 0.45, 0.34, 0.65
        else:
            m1, m2, m3, m4, m5 = 0.82, 0.72, 0.62, 0.52, 0.75
        s1 = round(s1 * m1, 2)
        s2 = min(s1, round(s2 * m2, 2))
        s3 = min(s2, round(s3 * m3, 2))
        s4 = min(s3, round(s4 * m4, 2))
        s5 = min(s4, round(s5 * m5, 2))

    if has_next_day_zero_fail_shield and s1 > s2:
        s1 = s2

    x_raw = max(0, min(cap, int(ps)))
    if not use_wk_curve:
        if auto_heal > 0:
            eff_auto_shift = max(0, int(round(auto_heal * 0.80)) - max(0, int(pre_train_buffer or 0)))
            x = min(cap, x_raw + eff_auto_shift)
        else:
            x = x_raw
    else:
        x = x_raw

    # 4. 流派体力势能标定（默认 training_flow 或 strategy=None 恒为 1.0 零漂移）：
    #    对各段非递增斜率先行 round(s * scale, 2)，既忠实保持 α * V_train(x) 标定比例，
    #    又保证所有斜率均为精确两位小数且 s1 >= s2 >= ... >= 0，在整数网格上严格满足 Δ²V <= 0（零舍入锯齿）。
    if vps_scale_override is not None:
        vps_scale = max(0.0, float(vps_scale_override))
    else:
        w_vps = (strategy or {}).get("weights") or {}
        vps_scale = max(
            0.0,
            float(
                w_vps.get("stamina_potential_scale_weekend", 1.0)
                if wk_mode
                else w_vps.get("stamina_potential_scale_weekday", 1.0)
            ),
        )
    if vps_scale != 1.0:
        s1 = round(s1 * vps_scale, 2)
        s2 = round(s2 * vps_scale, 2)
        s3 = round(s3 * vps_scale, 2)
        s4 = round(s4 * vps_scale, 2)
        s5 = round(s5 * vps_scale, 2)

    v = min(x, b1) * s1
    if x > b1:
        v += (min(x, b2) - b1) * s2
    if x > b2:
        v += (min(x, b3) - b2) * s3
    if use_five_seg:
        if x > b3:
            v += (min(x, b4) - b3) * s4
        if x > b4:
            v += (x - b4) * s5
    elif x > b3:
        v += (x - b3) * s4
    return round(v, 2)


def calc_stamina_potential_delta(
    start_ps: int,
    end_ps: int,
    state: dict,
    *,
    extra_w_gain: int = 0,
    cap_override: Optional[int] = None,
    sched_ctx: Optional[dict] = None,
    is_weekend: Optional[bool] = None,
    strategy: Optional[dict] = None,
    vps_scale_override: Optional[float] = None,
    pre_train_buffer: int = 0,
) -> float:
    """全引擎统一凹势函数的严格单步增量 V_ps(end_ps) - V_ps(start_ps)（可正可负，跨步 Telescoping 零双计）。"""
    v_end = calc_stamina_potential(
        end_ps,
        state,
        extra_w_gain=extra_w_gain,
        cap_override=cap_override,
        sched_ctx=sched_ctx,
        is_weekend=is_weekend,
        strategy=strategy,
        vps_scale_override=vps_scale_override,
        pre_train_buffer=pre_train_buffer,
    )
    v_start = calc_stamina_potential(
        start_ps,
        state,
        extra_w_gain=extra_w_gain,
        cap_override=cap_override,
        sched_ctx=sched_ctx,
        is_weekend=is_weekend,
        strategy=strategy,
        vps_scale_override=vps_scale_override,
        pre_train_buffer=pre_train_buffer,
    )
    return round(v_end - v_start, 2)


def calc_train_fail_penalty(score: float, fail_rate: int) -> float:
    """
    内域 (score > 0, 0 < fail_rate < 100) C1 连续平滑失败率惩罚：
    pen = p_fail * ((1 - eps) * max(0.0, score) + C_fail(fail_rate))，eps = 1e-3。
    - 彻底消除 15%→16%、26%→27% 与 34%→35% 垂直断崖（p=0.25 拐点 C1 连续）；
    - 对 score >= 0 在含 fail_rate=100% 的全闭区间 [0, 100] 上均保持严格线性单调递增（导数 >= 1e-3 > 0），
      确保极端 100% 失败下更高毛收益选项在 0.1 EV 展示精度上仍可区分排序；
    - 高危 (>=35%~100%) 通过二次风险厌恶项平滑拉低至远逊安全选项/垫底。
    """
    sc_val = float(score or 0.0)
    if not math.isfinite(sc_val):
        sc_val = 0.0
    fr_raw = float(fail_rate or 0.0)
    if not math.isfinite(fr_raw):
        fr_raw = 0.0
    fr = max(0.0, min(100.0, fr_raw))
    if fr <= 0.0:
        return 0.0
    p_fail = fr / 100.0
    excess = max(0.0, p_fail - 0.25)
    c_fail = 55.0 + 180.0 * p_fail + 450.0 * (excess ** 2)
    return p_fail * (0.999 * max(0.0, sc_val) + c_fail)


def get_stamina_unit_ev(state: dict, ps_override: int = None, *, strategy: Optional[dict] = None) -> float:
    """
    全局统一的 1 点不溢出精力（体力）边际有效属性当量 (EV)：
    直接取自全引擎统一凹势函数 calc_stamina_potential 的局部边际斜率 V_ps(ps+1) - V_ps(ps)，
    同步感知动态 ps_max (130/140)、W6/R44/R46 剩余训封顶归零与海滩周溢价。
    """
    ps_cap = get_ps_max(state)
    ps = int(ps_override if ps_override is not None else state.get("ps", 130))
    if ps >= ps_cap:
        return 0.0
    p0 = max(0, ps)
    return round(calc_stamina_potential_delta(p0, min(ps_cap, p0 + 1), state, strategy=strategy), 2)


def evaluate_story_event(ev_id: str, ev_name: str, state: dict, strategy: dict, event_db: dict):
    """
    当触发 [EDU_MODEL]_LoadStory + [SCENARIO]进入选择节点 时，
    使用与训练/周末完全统一的【有效属性当量 EV】对每个事件选项动态算分并排序推荐。
    """
    strategy = resolve_turn_strategy(strategy, state)
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    w = (strategy.get("weights") or {}).get("stat_base_value") or {}
    focus_st, focus_bonus = get_active_focus(strategy)
    rem_trains = 0 if infer_exp_round(state) >= 48 else get_remaining_trains(state)
    eid_num = int(ev_id) if str(ev_id).isdigit() else 0

    # 找出当前最缺的短板属性与最核心的高权重未满属性
    sorted_by_low = sorted(props.items(), key=lambda x: x[1] / max(1, prop_max.get(x[0], 1600)))
    lowest_two_ids = {k for k, _ in sorted_by_low[:2]}
    lowest_two = [f"{STAT_NAMES[k]}({v})" for k, v in sorted_by_low[:2]]

    def _ev_stat_w(k_id: int) -> float:
        bw_k = float(w.get(str(k_id), 1.0))
        if focus_st and k_id == focus_st:
            return bw_k * focus_bonus
        return bw_k

    core_prio = sorted(
        [k for k in (102, 103, 104, 106, 101, 105) if props.get(k, 200) < prop_max.get(k, 1600) * (0.94 if focus_st == k else 0.92)],
        key=lambda k: (-_ev_stat_w(k), props.get(k, 200)),
    )
    prio_names = " > ".join(STAT_NAMES[k] for k in core_prio[:4])

    # 防御保护：评估哨子 70/100 熟事件本体或薪火之灯 50/70/100 熟事件本体时，若调用方尚未提前置 fired，
    # 严禁把事件本身即将发放的回体算进 weekday_next_turn_heal 造成自身水位右移误判溢出
    ps_eval_state = state
    if eid_num in (6101002, 6101004, 6101006):
        fired_l = set(state.get("lamp_fired_events") or set())
        eid_s_guard = str(eid_num)
        if eid_s_guard not in fired_l and eid_num not in fired_l:
            fired_l.add(eid_s_guard)
            ps_eval_state = dict(state, lamp_fired_events=fired_l)
    elif (eid_num == 70 or ("70熟练度" in ev_name and "薪火之灯" not in ev_name)) and not state.get("fired_70", False):
        ps_eval_state = dict(state, fired_70=True)
    elif (eid_num == 71 or ("100熟练度" in ev_name and "薪火之灯" not in ev_name)) and not state.get("fired_71", False):
        ps_eval_state = dict(state, fired_71=True)

    # 使用全局统一的精力边际价值标尺（低体高溢价、海滩周提权、高体防溢出）
    ps_unit_ev = get_stamina_unit_ev(ps_eval_state, ps_override=ps, strategy=strategy)

    # 龙宫寺心愿攒钱挑战 (task 113~116: 200/350/500/650金，固定于 R31 第5周周三验收) 激活且未达标时：
    # 卡片事件(+10精力)与日常回体享有额外续航溢价，避免周末被迫寝室休息而丢掉打工位；直接给金币也按高折现计价
    # 雪原低强化期（is_blizzard_wish_gated）关闭未解锁心愿的 R1~R3 提前透支
    _gt_ev = state.get("active_gold_task") or {}
    _er_ev = int(state.get("exp_round", 1) or 1)
    _gold_ev = float(state.get("gold", 0) or 0)
    _gt_deadline = int(_gt_ev.get("deadline_round", 31) or 31)
    gold_task_active = bool(
        (
            _gt_ev.get("status") == 1
            and _er_ev <= _gt_deadline
            and _gold_ev < float(_gt_ev.get("target", 650))
        )
        or (int(state.get("main_char_id") or 0) == 1002 and _er_ev <= 3 and not is_blizzard_wish_gated(state))
    )

    branches = _infer_event_branches(str(ev_id), ev_name, event_db, state=state)
    scored_options = []

    for b_idx in sorted(branches.keys(), key=lambda x: int(x) if str(x).isdigit() else 99):
        b_info = branches[b_idx]
        b_ps = int(b_info.get("ps", 0) or 0)
        b_coins = int(b_info.get("coins", 0) or 0)
        b_props = b_info.get("props", {}) or {}
        b_max = b_info.get("max_props", {}) or {}
        est_stat_ev = float(b_info.get("est_stat_ev", 0.0) or 0.0)
        chain_ev = float(b_info.get("chain_ev", 0.0) or 0.0)
        win_rate = float(b_info.get("win_rate", 1.0) or 1.0)
        fail_ps = int(b_info.get("fail_ps", 0) or 0)
        cnt = int(b_info.get("count", 0) or 0)
        label = b_info.get("label", f"选项 {b_idx}")

        ev_score = 0.0
        eff_parts = []

        # 1. 精力收益/消耗 EV（统一由全引擎凹势函数 calc_stamina_potential_delta 驱动，自动处理溢出/破限/封顶）
        #    平日训前剧情事件发生在当天训练之前，传入 pre_train_buffer=22 避免每晚自动回体与次日撞顶误杀
        supply_vps_scale = _get_weekday_supply_vps_scale(strategy)
        ev_pre_train_buf = 22 if int(state.get("round_type", 1) or 1) == 1 else 0
        if b_ps > 0:
            eff_ps = min(b_ps, max(0, ps_cap - ps))
            over_ps = b_ps - eff_ps
            ps_delta_ev = calc_stamina_potential_delta(
                ps,
                min(ps_cap, ps + b_ps),
                ps_eval_state,
                strategy=strategy,
                vps_scale_override=supply_vps_scale,
                pre_train_buffer=ev_pre_train_buf,
            )
            # 龙宫寺攒钱心愿期：未溢出的回体享有续航溢价，优先选 +10 精力保住周末打工位
            gold_task_ps_bonus = (eff_ps * 0.95) if (gold_task_active and eff_ps > 0) else 0.0
            ev_score += ps_delta_ev + gold_task_ps_bonus
            if over_ps > 0:
                eff_parts.append(f"⚡精力+{b_ps}(实回+{eff_ps},溢出{over_ps}!)")
            else:
                eff_parts.append(f"⚡精力+{b_ps}(➔{ps + eff_ps})")
        elif b_ps < 0:
            ps_delta_ev = calc_stamina_potential_delta(
                ps,
                max(0, ps + b_ps),
                ps_eval_state,
                strategy=strategy,
                vps_scale_override=supply_vps_scale,
                pre_train_buffer=ev_pre_train_buf,
            )
            ev_score += ps_delta_ev
            eff_parts.append(f"⚡精力{b_ps}(➔{max(0, ps + b_ps)})")

        # 2. 精确六维属性收益 EV（统一复用 calc_stat_gain_ev，消除 0.72 折杀与 val>=10 假免折半）
        ev_round_num = int(state.get("round", 1) or 1)
        is_all6_uniform = (
            len(b_props) == 6
            and len({int(v) for v in b_props.values()}) == 1
            and next(iter(int(v) for v in b_props.values())) > 0
        )
        all6_real_total = 0
        for st_k, st_v in sorted(b_props.items(), key=lambda x: int(x[0])):
            kid = int(st_k)
            val = int(st_v)
            if val == 0:
                continue
            base_w = _ev_stat_w(kid)
            st_nm = STAT_NAMES.get(kid, str(kid))
            if val > 0:
                st_ev_k, real_v = calc_stat_gain_ev(
                    kid,
                    val,
                    props,
                    prop_max,
                    strategy=strategy,
                    round_num=ev_round_num,
                    apply_1200_discount=True,
                    rem_trains=rem_trains,
                )
                all6_real_total += real_v
                ev_score += st_ev_k * win_rate
                if not is_all6_uniform:
                    if real_v <= 0:
                        eff_parts.append(f"💪{st_nm}+{val}(⚠️已满+0)")
                    elif real_v < val:
                        eff_parts.append(f"💪{st_nm}+{val}(实+{real_v})")
                    else:
                        eff_parts.append(f"💪{st_nm}+{val}")
            else:
                ev_score += val * base_w * win_rate
                eff_parts.append(f"💪{st_nm}{val}")
        if is_all6_uniform:
            u_val = next(iter(int(v) for v in b_props.values()))
            if win_rate < 1.0:
                eff_parts.append(f"🎲{int(round(win_rate * 100))}%全六维各+{u_val}(实拿共+{all6_real_total})")
            else:
                eff_parts.append(f"🌟全六维各+{u_val}(实拿共+{all6_real_total})")

        # 2.4 随机固定属性收益 EV (random_prop，支持 random_prop_count >= 1 项各加 random_prop；
        # 若 random_rec_prop=True 则在角色推荐属性内等权取期望，否则六维等权)
        b_rand_prop = int(b_info.get("random_prop", 0) or 0)
        b_rand_cnt = max(1, int(b_info.get("random_prop_count", 1) or 1))
        if b_rand_prop > 0 and not b_props:
            is_rec_pool = bool(b_info.get("random_rec_prop", False))
            rec_kids = [k for k in get_char_rec_stats(state) if k in (101, 102, 103, 104, 105, 106)] if is_rec_pool else []
            cand_kids = rec_kids if rec_kids else [101, 102, 103, 104, 105, 106]
            rand_p_evs = []
            rand_real_vals = []
            for kid in cand_kids:
                st_ev_r, real_v = calc_stat_gain_ev(
                    kid,
                    b_rand_prop,
                    props,
                    prop_max,
                    strategy=strategy,
                    round_num=ev_round_num,
                    apply_1200_discount=True,
                    rem_trains=rem_trains,
                )
                rand_real_vals.append(real_v)
                rand_p_evs.append(st_ev_r)
            n_cand = float(len(cand_kids))
            ev_score += (sum(rand_p_evs) / n_cand) * b_rand_cnt * win_rate
            avg_real = (sum(rand_real_vals) / n_cand) * b_rand_cnt
            raw_total = b_rand_prop * b_rand_cnt
            if b_rand_cnt > 1:
                pool_txt = f"推荐{b_rand_cnt}项" if is_rec_pool else f"随机{b_rand_cnt}项"
                real_note = f"(均实+{avg_real:.0f})" if avg_real < raw_total - 1.5 else f"(共+{raw_total})"
                if win_rate < 1.0:
                    eff_parts.append(f"🎲{int(round(win_rate * 100))}%{pool_txt}各+{b_rand_prop}{real_note}")
                else:
                    eff_parts.append(f"🎲{pool_txt}各+{b_rand_prop}{real_note}")
            else:
                real_note = f"(均实+{avg_real:.0f})" if avg_real < b_rand_prop - 1.5 else ""
                pool_txt = "推荐属性" if is_rec_pool else "随机1项"
                if win_rate < 1.0:
                    eff_parts.append(f"🎲{int(round(win_rate * 100))}%{pool_txt}+{b_rand_prop}{real_note}")
                else:
                    eff_parts.append(f"🎲{pool_txt}属性+{b_rand_prop}{real_note}")

        # 2.5 概率分支失败扣体期望与残血防爆惩罚 (fail_ps < 0, 如 400105 理疗2/3 与 5200094 神秘的梦2/3)
        if win_rate < 1.0 and fail_ps < 0:
            fail_prob = max(0.0, 1.0 - win_rate)
            fail_ps_ev = calc_stamina_potential_delta(
                ps,
                max(0, ps + fail_ps),
                ps_eval_state,
                strategy=strategy,
                vps_scale_override=supply_vps_scale,
                pre_train_buffer=ev_pre_train_buf,
            )
            low_ps_risk_unit = 8.0 if (ps + fail_ps < 55) else (3.0 if ps < 70 else 0.0)
            ev_score += fail_prob * (fail_ps_ev - low_ps_risk_unit)
            eff_parts.append(f"{int(round(fail_prob * 100))}%失败⚡{fail_ps}(➔{max(0, ps + fail_ps)})")

        def _calc_single_cap_ev(kid: int, val: int):
            base_w = _ev_stat_w(kid)
            cur_v = int(props.get(kid, 200))
            max_v = int(prop_max.get(kid, 1600))
            if val <= 0 or rem_trains <= 0:
                return 0.0, False
            # 新增上限可吸收的折半前原始属性容量：max_v>=1200 时精确等于 2.0*val，max_v+val<=1200 时等于 1.0*val
            raw_cap_gain = float(
                calc_raw_cap_headroom(cur_v, max_v + val) - calc_raw_cap_headroom(cur_v, max_v)
            )
            if raw_cap_gain <= 0.0:
                return 0.0, False
            raw_headroom = float(calc_raw_cap_headroom(cur_v, max_v))
            mu_in, sigma_in = _estimate_cap_raw_flow(rem_trains)
            sigma_safe = max(1.0, sigma_in)
            # 闭式解析积分 E[min(X, H+Δ) - min(X, H)] = ∫_H^{H+Δ} P(X>t) dt，对 val 严格单调递增且满足可加性
            z_hi = (mu_in - raw_headroom) / sigma_safe
            z_lo = (mu_in - (raw_headroom + raw_cap_gain)) / sigma_safe
            exp_fill = max(0.0, sigma_safe * (_softplus(z_hi) - _softplus(z_lo)))
            p_hit_cur = 1.0 / (1.0 + math.exp(-max(-12.0, min(12.0, z_hi))))
            return exp_fill * base_w, (p_hit_cur >= 0.30)

        # 3. 六维属性上限突破 EV (property_max_tbl 确定单项 vs random_max_prop 六维随机1项期望)
        # 凹 9500 分神局视角：若主属性初始上限偏低(<=1650)或中后期已冲高，突破上限是冲 9500 分的关键天花板；反之若上限已高(>1850)且属性尚低则价值极小。
        b_rand_max = int(b_info.get("random_max_prop", 0) or 0)
        if b_rand_max > 0:
            rand_cap_evs = []
            tight_names = []
            for kid in (101, 102, 103, 104, 105, 106):
                c_ev, is_tight = _calc_single_cap_ev(kid, b_rand_max)
                rand_cap_evs.append(c_ev)
                if is_tight:
                    tight_names.append(STAT_NAMES.get(kid, str(kid)))
            ev_score += sum(rand_cap_evs) / 6.0
            if tight_names:
                eff_parts.append(f"🎲随机1项上限+{b_rand_max}(缺上限{len(tight_names)}/6:{'/'.join(tight_names)})")
            else:
                eff_parts.append(f"🎲随机1项上限+{b_rand_max}(当前上限均充裕)")
        else:
            for st_k, st_v in sorted(b_max.items(), key=lambda x: int(x[0])):
                kid = int(st_k)
                val = int(st_v)
                if val <= 0:
                    continue
                cap_ev, _ = _calc_single_cap_ev(kid, val)
                ev_score += cap_ev
                eff_parts.append(f"📈{STAT_NAMES.get(kid, str(kid))}上限+{val}")

        # 4. 尚未观测到具体单项但已知加属性/上限/技能的分支期望 EV
        must_pick_skill = bool(b_info.get("must_pick_skill", False))
        shared_kind_ev = classify_shared_story_event(str(ev_id), ev_name, state=state)
        if est_stat_ev > 0 and not b_props and not b_max and not b_rand_max and not b_rand_prop:
            ev_score += est_stat_ev
            if must_pick_skill:
                if shared_kind_ev == "blizzard_skill_event":
                    eff_parts.append("🎯抗寒技能「踏雪游龙」")
                else:
                    eff_parts.append("🎯角色/比赛技能")
            elif 100001 <= (int(ev_id) if str(ev_id).isdigit() else 0) <= 100200:
                eff_parts.append("💪单维属性+20(或上限+15)")
            elif "技能" in label or shared_kind_ev == "skill_event":
                eff_parts.append("🎯必拿角色/比赛技能")
            elif b_ps < 0:
                eff_parts.append(f"💪比赛/属性收益(约+{est_stat_ev:.0f}EV)")
            else:
                eff_parts.append(f"💪属性/技能增益(约+{est_stat_ev:.0f}EV)")

        # 5. 金币收益 EV（训练流在满足 120 金底仓时维持 0.38 EV/金零漂移；低于本周 #82 笔记底仓时按保底仓边际计价；
        #    非训练流走 calc_keep_gold_ev 真实边际差分；龙宫寺攒钱心愿期 1.00 EV/金）
        if b_coins != 0:
            arch_ev, _, _ = _fast_strategy_archetype(strategy)
            coin_note = ""
            if gold_task_active and b_coins > 0:
                ev_score += b_coins * 1.00
            elif arch_ev == "training":
                er_coin = infer_exp_round(state)
                day_coin = (er_coin - 1) % 7 if er_coin > 0 else 1
                wd_res_coin, wd_reason_coin = (
                    get_weekday_gold_reserve(state, strategy=strategy)
                    if day_coin < 6
                    else (0, "")
                )
                use_note_floor = (wd_res_coin > 0) and (wd_reason_coin == "攒120金笔记")
                if use_note_floor and b_coins > 0 and _gold_ev < wd_res_coin:
                    fill_g = min(float(b_coins), float(wd_res_coin) - _gold_ev)
                    excess_g = max(0.0, float(b_coins) - fill_g)
                    crosses_floor = (_gold_ev + b_coins) >= wd_res_coin
                    ev_score += fill_g * 1.20 + excess_g * 0.38 + (20.0 if crosses_floor else 0.0)
                    coin_note = "(保120金笔记底仓)" if crosses_floor else "(补120金笔记底仓)"
                elif use_note_floor and b_coins < 0 and _gold_ev >= wd_res_coin and (_gold_ev + b_coins) < wd_res_coin:
                    drop_below = min(float(abs(b_coins)), float(wd_res_coin) - (_gold_ev + b_coins))
                    above_part = max(0.0, float(abs(b_coins)) - drop_below)
                    ev_score -= drop_below * 1.20 + above_part * 0.38 + 20.0
                    coin_note = "(跌破120金笔记底仓)"
                else:
                    ev_score += b_coins * 0.38
            elif b_coins > 0:
                ev_score += (
                    calc_keep_gold_ev(_gold_ev + b_coins, state, strategy=strategy)
                    - calc_keep_gold_ev(_gold_ev, state, strategy=strategy)
                )
            else:
                spend_abs = abs(b_coins)
                if _gold_ev >= spend_abs:
                    ev_score -= (
                        calc_keep_gold_ev(_gold_ev, state, strategy=strategy)
                        - calc_keep_gold_ev(_gold_ev - spend_abs, state, strategy=strategy)
                    )
                else:
                    ev_score -= (
                        calc_keep_gold_ev(_gold_ev + spend_abs, state, strategy=strategy)
                        - calc_keep_gold_ev(_gold_ev, state, strategy=strategy)
                    )
            sign = "+" if b_coins > 0 else ""
            eff_parts.append(f"💰金币{sign}{b_coins}{coin_note}")

        # 6. 连锁后续事件收益（如集训事件选3开启后续许愿事件）
        if chain_ev > 0:
            ev_score += chain_ev
            eff_parts.append("🌟开启后续许愿(+40体/+50金)")

        if not eff_parts:
            eff_parts.append(f"历史选过 {cnt} 次(技能/剧情分支)")

        if not label.startswith("选项"):
            title_str = f"选项{b_idx}【{label}】"
        else:
            title_str = label

        scored_options.append({
            "b_idx": str(b_idx),
            "title": title_str,
            "ev": round(ev_score, 1),
            "effects": "，".join(eff_parts),
            "count": cnt,
            "must_pick_skill": must_pick_skill,
        })

    # 仅当至少有 2 个可比分支（或单分支有明确非零 EV）时输出 EV 排序榜单
    has_meaningful_ev = len(scored_options) >= 2 or (len(scored_options) == 1 and scored_options[0]["ev"] > 0)
    opt_lines = []

    if has_meaningful_ev:
        scored_options.sort(key=lambda x: (1 if x.get("must_pick_skill") else 0, x["ev"]), reverse=True)
        best = scored_options[0]
        for rank_i, item in enumerate(scored_options):
            badge = "👑首选" if rank_i == 0 else (f"🥈备选" if rank_i == 1 else f"#{rank_i+1}备选")
            if item.get("must_pick_skill"):
                opt_lines.append(f"{badge} 👉 {item['title']} (必选技能) — {item['effects']}")
            else:
                opt_lines.append(f"{badge} 👉 {item['title']} (EV: {item['ev']:.1f}) — {item['effects']}")

        if best.get("must_pick_skill"):
            recommended_choice = (
                f"👑 必选【{best['title']}】！\n"
                f"   └ 理由：{best['effects']}（当前精力 {ps}/{ps_cap}）"
            )
        elif len(scored_options) >= 2:
            diff = best["ev"] - scored_options[1]["ev"]
            recommended_choice = (
                f"👑 推荐点【{best['title']}】(EV: {best['ev']:.1f}，领先次选 +{diff:.1f} EV)！\n"
                f"   └ 理由：{best['effects']}（当前精力 {ps}/{ps_cap} | 短板：{'、'.join(lowest_two)}）"
            )
        else:
            recommended_choice = f"👑 推荐点【{best['title']}】(EV: {best['ev']:.1f}) — {best['effects']}"
    else:
        for item in scored_options:
            opt_lines.append(f"• {item['title']}：{item['effects']}")
        if ps >= max(115, ps_cap - 15):
            recommended_choice = (
                f"👑 【满精力防溢出】当前精力 {ps}/{ps_cap} 接近满值，优先选【加属性/技能】\n"
                f"   └ 属性优先级：{prio_names}（当前短板：{'、'.join(lowest_two)}）"
            )
        elif ps <= 60:
            recommended_choice = (
                f"👑 【低精力续航】当前精力仅 {ps}/{ps_cap}，若有『⚡精力+15~30』优先回体；否则选：{prio_names}"
            )
        else:
            recommended_choice = (
                f"👑 【属性/技能优先】当前精力 {ps}/{ps_cap} 充足 👉 优先选：{prio_names}（短板：{'、'.join(lowest_two)}）"
            )

    return {
        "ev_id": ev_id,
        "ev_name": ev_name,
        "scored_options": scored_options if has_meaningful_ev else [],
        "opt_lines": opt_lines,
        "recommendation": recommended_choice,
        "prio_names": prio_names,
        "lowest_two": lowest_two,
    }


def get_whistle_step(state: dict) -> tuple[int, str]:
    """
    根据本局携带的器材卡 (11004 支援口哨) 的星级 (awake_level)、突破等级 (break_level) 与实时熟练度 (trammel)，
    返回【哨子与经理同框时】的充能档位标识 (1=无哨+1, 2=固定+2, 3=满熟4破50%概率+3/50%概率+2，期望+2.5) 及 HUD 状态标签。
    雪原剧本 (chapter_cfg_id in (6, 7)) 停用旧支援口哨经理充能，改为返回 (0, 薪火之灯状态或空串)。
    """
    if is_blizzard_chapter(state):
        lamp = _get_blizzard_lamp_info(state)
        if not lamp["has_lamp"]:
            return 0, ""
        l_star = int(lamp["awake_level"])
        l_tram = int(lamp["trammel"])
        star_s = f"{l_star}★" if l_star > 0 else ""
        if l_tram >= 100:
            return 0, f"🏮{star_s}满熟薪火之灯(100/100)"
        return 0, f"🏮{star_s}薪火之灯 熟{l_tram}/100"

    sup_trammel = state.get("supactor_trammel", {})
    card_to_cfg = state.get("supactor_card_to_cfg", {})
    card_trammel = state.get("supactor_card_trammel", {})
    w_effects = state.get("whistle_effects", set())

    has_whistle = (11004 in sup_trammel) or (11004 in card_to_cfg.values()) or bool(w_effects)
    if not has_whistle:
        return 1, "无哨子(经理+1/次)"

    w_tram = int(sup_trammel.get(11004, 0))
    for cid, cfg_id in card_to_cfg.items():
        if cfg_id == 11004:
            w_tram = max(w_tram, int(card_trammel.get(cid, 0)))
    if state.get("fired_71", False):
        w_tram = 100
    elif state.get("fired_70", False):
        w_tram = max(w_tram, 70)

    w_star = int(state.get("whistle_awake_level", 3))
    w_break = int(state.get("whistle_break_level", 4))
    has_triple_effect = (11004154 in w_effects) or (w_break >= 4)

    if w_tram >= 100 and has_triple_effect:
        return 3, f"🎺{w_star}星满熟哨(同框+2~3/次)"
    if w_tram >= 100:
        return 2, f"🎺{w_star}星满熟哨(同框+2/次)"
    return 2, f"🎺{w_star}星哨·熟{w_tram}/100(同框+2/次)"


def format_hud_props_bar(state: dict) -> str:
    """
    生成 HUD 紧凑染色六维仪表盘：
    - ≥上限: 红色⚠️满顶 | ≥92%上限: 橙色!近顶 | ≥1200折半区: 青色½ | 中后期短板: 黄色📉 | 主属性甜区: 翠绿粗体
    - 尾部同步展示当前六维总和 ∑ 与实时面板评价分 ⭐
    """
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    rec_set = set(get_char_rec_stats(state))
    r_num = int(state.get("round", 1) or 1)
    min_val = min((int(props.get(k, 200)) for k in range(101, 107)), default=200)
    parts = []
    total_sum = 0
    for k in range(101, 107):
        v = int(props.get(k, 200))
        cap = int(prop_max.get(k, 1600))
        total_sum += v
        sn = SHORT_STAT_NAMES.get(k, str(k))
        ratio = v / max(1, cap)
        if v >= cap:
            parts.append(f"<span foreground='#f87171' weight='bold'>{sn}{v}/{cap}⚠️</span>")
        elif ratio >= 0.92:
            parts.append(f"<span foreground='#fb923c'>{sn}<b>{v}</b>/{cap}!</span>")
        elif v >= 1200:
            parts.append(f"<span foreground='#38bdf8'>{sn}<b>{v}</b>/{cap}½</span>")
        elif r_num >= 12 and v == min_val and v < 850:
            parts.append(f"<span foreground='#facc15'>{sn}<b>{v}</b>/{cap}📉</span>")
        elif k in rec_set:
            parts.append(f"<span foreground='#a7f3d0'><b>{sn}{v}</b>/{cap}</span>")
        else:
            parts.append(f"<b>{sn}</b>{v}/{cap}")
    rank_v = int(state.get("rank", 0) or 0)
    tail = f" <span foreground='#fbbf24'>∑<b>{total_sum}</b></span>"
    if rank_v > 0:
        r_col = "#f43f5e" if rank_v >= 9500 else ("#34d399" if rank_v >= 8500 else "#fde047")
        tail += f" <span foreground='{r_col}'>⭐<b>{rank_v}</b></span>"
    return " ".join(parts) + tail


def get_remaining_trains(state: dict) -> int:
    """根据当前真实日程回合 experience_round 精确返回本局剩余的期望训练总次数（区分 ch5 / 雪原 ch7 43R / 雪原 ch6 49R）。"""
    exp_r = infer_exp_round(state)
    if is_blizzard_chapter(state):
        wd_rounds = _blizzard_weekday_rounds_for_state(state)
        sat_rounds = _blizzard_sat_rounds_for_state(state)
        is_wk = int(state.get("round_type", 1) or 1) == 2
        if is_wk:
            base_rem = sum(1 for r in wd_rounds if r > exp_r)
        else:
            base_rem = sum(1 for r in wd_rounds if r >= exp_r)
        if has_doumeki_in_lineup(state):
            cur_is_wk_train = (
                (exp_r in sat_rounds)
                and (
                    bool(state.get("weekend_train"))
                    or (is_wk and int(state.get("weekend_day", 1) or 1) == 1)
                )
            ) or (
                (exp_r in tuple(s + 1 for s in sat_rounds))
                and bool(state.get("weekend_train"))
            )
            future_sats = sum(1 for sr in sat_rounds if sr > exp_r)
            final_wd = wd_rounds[-1]
            sat_equiv = (1 if cur_is_wk_train else 0) + (
                1 if (exp_r >= final_wd and future_sats >= 1) else int(future_sats * 0.75 + 0.5)
            )
            return base_rem + sat_equiv
        return base_rem

    if exp_r <= 5:
        base_rem = 28 - (exp_r - 1)
    elif exp_r <= 7:
        base_rem = 23
    elif exp_r <= 12:
        base_rem = 23 - max(0, exp_r - 9)
    elif exp_r <= 14:
        base_rem = 19
    elif exp_r <= 19:
        base_rem = 19 - max(0, exp_r - 16)
    elif exp_r <= 21:
        base_rem = 15
    elif exp_r <= 26:
        base_rem = 15 - max(0, exp_r - 22)
    elif exp_r <= 28:
        base_rem = 10
    elif exp_r <= 33:
        base_rem = 10 - max(0, exp_r - 30)
    elif exp_r <= 35:
        base_rem = 6
    elif exp_r <= 40:
        base_rem = 6 - max(0, exp_r - 37)
    elif exp_r <= 42:
        base_rem = 2
    elif exp_r <= 44:
        base_rem = 2
    elif exp_r <= 46:
        base_rem = 1
    else:
        base_rem = 0

    if has_doumeki_in_lineup(state):
        cur_is_wk_train = (
            (exp_r in (6, 13, 20, 27, 34, 41, 48))
            and (
                bool(state.get("weekend_train"))
                or (state.get("round_type") == 2 and state.get("weekend_day", 1) == 1)
            )
        ) or (
            (exp_r in (7, 14, 21, 28, 35, 42))
            and bool(state.get("weekend_train"))
        )
        future_sats = sum(1 for sr in (6, 13, 20, 27, 34, 41, 48) if sr > exp_r)
        sat_equiv = (1 if cur_is_wk_train else 0) + (
            1 if (exp_r >= 46 and future_sats >= 1) else int(future_sats * 0.75 + 0.5)
        )
        return base_rem + sat_equiv
    return base_rem


def get_upcoming_schedule_context(
    state: dict,
    extra_whistle_gain: int = 0,
    *,
    strategy: Optional[dict] = None,
) -> dict:
    """
    全周期固定事件与三选一回体窗口前瞻分析器：
    识别即将到来的固定回体事件（R10集训三选一+30体、R24合宿全员活动+25体、R36许愿三选一+40体）
    以及哨子(11004)熟练度跨过 70/100 后排队必出的 ID 70(+40体)/ID 71(+70体) 三选一事件。
    日志实证铁律：
    - 海滩合宿周(R22~R26)中，R22(周一开场)、R24(周三全员活动)、R25(周四落幕烟花)被固定剧情 100% 占满，绝不弹出 ID 70/71；
    - 海滩期间仅 R23(周二·第15训前) 与 R26(周五·第18训前) 可弹出 ID 70/71，且单日最多弹出 1 个（若70与100同时待弹，先弹ID70，ID71顺延至下一空闲窗口）。
    """
    if is_blizzard_chapter(state):
        return _get_blizzard_schedule_context(state, strategy=strategy)

    exp_r = infer_exp_round(state)
    week_no = (exp_r - 1) // 7 + 1
    sup_tram = state.get("supactor_trammel", {})
    whistle_tram = min(100, int(sup_tram.get(11004, 0)) + extra_whistle_gain)
    fired_70 = bool(state.get("fired_70", False))
    fired_71 = bool(state.get("fired_71", False))

    # 判定当前是否有待弹出的 ID 70 / ID 71（注意：若 ID 70 尚未弹出，即便熟练度已满 100，下一个窗口也必定先弹 ID 70！）
    queued_id70 = (whistle_tram >= 70) and (not fired_70)
    queued_id71 = (whistle_tram >= 100) and (not fired_71)
    next_whistle_event = "id70" if queued_id70 else ("id71" if queued_id71 else None)

    # 决定周末结束时的买药目标水位 target_pot_ps、低体风险起算线 safe_ps_floor、下周训练数与前瞻提示
    # 注意：高配阵容在爆出多人合训+彩圈且设施 Lv3~Lv5 时，单训耗体高达 -26 ~ -45 体（常规4训周连爆3训即耗 80~95 体）；
    # 要保证下周第4训（或决赛周第2训）进场仍有 >=68 体(0%失败率)而无需在平日被迫休息，必须留足高爆发余量！
    target_pot_ps = 124
    safe_ps_floor = 88
    next_week_trains = 4
    lookahead_notes = []
    weekday_next_turn_heal = 0
    weekday_next_turn_auto_heal = 0
    weekday_next_turn_choice_heal = 0
    weekday_heal_note = ""

    # 平日训练前瞻：检查下一训之前是否有必出的回体事件（严格区分海滩固定剧情占位日 R22/R24/R25 与空闲可弹日 R23/R26）
    if state.get("round_type", 1) == 1:
        # 哨子事件仅在『下一训前无强制全屏剧情锁死』时才能在下一训前立刻弹出（R05/R12/R19/R26/R33/R40 为周五，之后进周末）
        can_pop_whistle_next_turn = exp_r not in (5, 9, 12, 19, 23, 24, 26, 33, 40, 44, 46)
        if exp_r == 9:
            weekday_next_turn_choice_heal = 30
            weekday_heal_note = "📅下训前必出集训(+30体/+30金)"
        elif exp_r == 23:
            weekday_next_turn_auto_heal = 25
            weekday_heal_note = "🏖️下训前合宿活动自动回+20~60体"
        elif exp_r == 33:
            if has_doumeki_in_lineup(state):
                # 百目鬼阵容在周五(R33)后紧接周六加训(R34)，下周一R36许愿(+40体)在周六加训之后，不可计入下训前回体
                weekday_next_turn_choice_heal = 0
                weekday_heal_note = "🌠下周一R36必出许愿(+40体/周六加训先不吃)"
            else:
                weekday_next_turn_choice_heal = 40
                weekday_heal_note = "🌠下周一R36必出许愿(+40体/+50金)"
        elif exp_r == 44:
            weekday_heal_note = (
                "🏆决赛周剩2次平训 + R48周六可加训"
                if has_doumeki_in_lineup(state)
                else "🏆决赛周仅剩最后2训"
            )
        elif exp_r >= 46:
            weekday_heal_note = (
                "🔥最后1次平训！(R48周六仍可加训·耗体-80%)"
                if has_doumeki_in_lineup(state)
                else "🔥最后1训！0%失败率即可打空精力"
            )

        if next_whistle_event == "id70":
            if can_pop_whistle_next_turn:
                weekday_next_turn_choice_heal = max(weekday_next_turn_choice_heal, 40)
                weekday_heal_note = "🎁哨子达70：下训前必弹ID70(+40体/上限+80)"
            elif exp_r in (23, 24):
                weekday_heal_note = (weekday_heal_note + " | ⏳ID70将于周五R26弹出").strip(" | ")
        elif next_whistle_event == "id71":
            if can_pop_whistle_next_turn:
                weekday_next_turn_choice_heal = max(weekday_next_turn_choice_heal, 70)
                weekday_heal_note = "🎁哨子满100：下训前必弹ID71(+70体/上限+100)"
            elif exp_r in (23, 24):
                weekday_heal_note = (weekday_heal_note + " | ⏳ID71被合宿剧情顺延至周五R26弹出").strip(" | ")

        active_regen_daily_c, active_regen_rem_c = _get_active_nightly_ps_regen(state)
        if active_regen_daily_c > 0:
            weekday_next_turn_auto_heal = max(weekday_next_turn_auto_heal, active_regen_daily_c)
            regen_note_c = f"💚持续回体+{active_regen_daily_c}/晚(剩{active_regen_rem_c}天)"
            weekday_heal_note = f"{weekday_heal_note} | {regen_note_c}".strip(" | ")
        weekday_next_turn_heal = max(weekday_next_turn_choice_heal, weekday_next_turn_auto_heal)

    # 周末规划前瞻 (按所属周次 week_no = 1..7)
    hud_lookahead = ""
    if week_no == 1:
        # 下周仅周二(R09) 1 训后即到周三(R10)必出集训(+30体)，但若R09~R12连爆4次耗体训练需耗 ~95 体，周日留 75~105 体最稳
        target_pot_ps = 106
        safe_ps_floor = 68
        lookahead_notes.append("📅 下周三(R10)第2训前必出集训(+30体/+30金)，周日建议保持 75~105 体以防连爆4训断体")
        hud_lookahead = "📅 下周三集训+30体 · 周日留 75~105 体即可"
    elif week_no == 2:
        # 第3周(R16~R19)共 4 训且无固定回体事件！连爆 3 训耗体约 78，需 115~125 体进周才不会在周五(T13)被迫休息
        target_pot_ps = 124
        safe_ps_floor = 88
        lookahead_notes.append("📅 下周(第3周)4训无固定回体，连续彩圈耗体较快，周日建议补至 95~124 体")
        hud_lookahead = "📅 下周4训无固定回体 · 周日建议补至 ≥95 体"
    elif week_no == 3:
        next_week_trains = 5
        # 海滩合宿周(R22~R26)全员 Lv5 满级训练共 5 训，多人彩圈单训耗体高达 -33~-45，适合满体进海滩
        target_pot_ps = 128
        safe_ps_floor = 98
        lookahead_notes.append("🏖️ 下周海滩5训全Lv5(单训耗体-30~-45)，周日建议靠买药/散心补至 105~130 体进场")
        hud_lookahead = "🏖️ 下周海滩5训全Lv5 · 建议周日补满体力"
    elif week_no == 4:
        # 第5周(R30~R33)高设施等级 4 训且周中无固定回体，单训耗体 -28~-37，需 115~126 体进场防第4训断体
        target_pot_ps = 126
        safe_ps_floor = 90
        lookahead_notes.append("⚠️ 下周(第5周)高Lv 4训无固定回体(单训-28~-37体)，周日建议补至 100~126 体防周中休息")
        hud_lookahead = "⚠️ 下周高Lv 4训无回体 · 周日建议补至 ≥100 体"
    elif week_no == 5:
        # 下周一(R36)无训练必出许愿(+40体)，但第6周 4 训全是 Lv4~5 大耗体(-28~-35/训)，周日需留 75~95 体才能在许愿后满体(120+)打满4训！
        target_pot_ps = 105
        safe_ps_floor = 74
        lookahead_notes.append("🌠 下周一(R36)必出许愿(+40体)，但第6周高Lv连爆耗体超100，周日需留 75~95 体(许愿后满体)防断体")
        hud_lookahead = "🌠 下周一许愿+40体 · 周日留 75~95 体即可"
    elif week_no == 6:
        # 2026-12-03 114 局实盘 + 精确 Bellman DP 校准：下周决赛仅 2 训(R44平均耗体25.6/P90=32 + R46)，
        # 失败率按扣体后绝对余体 >=35 判定 0% 失败，实盘 >=88~92 体进第 7 周全员 0 失败/0 休息/0 断望月，
        # 超过 90~96 体完全溢出归零（根治 R41/R42 高体买冤枉药、冤枉休息与虚高推荐 #107）
        next_week_trains = 2
        target_pot_ps = 90
        safe_ps_floor = 74
        lookahead_notes.append("🏆 下周决赛仅 2 训(R44+R46)，周日补至 80~92 体即稳保 0% 失败，≥96 体无需再买药")
        hud_lookahead = "🏆 下周决赛仅2训 · 周日留 80~92 体即封顶"
    elif week_no >= 7 or exp_r >= 48:
        next_week_trains = 0
        target_pot_ps = 0
        safe_ps_floor = 0
        if has_doumeki_in_lineup(state):
            lookahead_notes.append("🎓 毕业前最后周末(仅周六1动·无周日)：可⚡周六加训或外出，余钱可清仓买商店属性")
            hud_lookahead = "🎓 最后周末(仅1动) · 可⚡加训或外出，余钱可买属性"
        else:
            lookahead_notes.append("🎓 毕业前最后周末(仅周六1动·无周日)：余钱可当场清仓买商店属性")
            hud_lookahead = "🎓 最后周末(仅1动) · 余钱可清仓买属性"

    # 叠加排队中的 ID 70 (+40体) / ID 71 (+70体) 器材熟练度三选一前瞻（打足余量，确保吃完事件后接近 120~130 满体！）
    if next_week_trains > 0:
        if next_whistle_event == "id71":
            if week_no == 3:
                target_pot_ps = min(target_pot_ps, 108)
                safe_ps_floor = min(safe_ps_floor, 80)
                lookahead_notes.append("🎁 哨子满100：海滩周二(R23)必弹ID71(+70体)，周日保持 85~108 体即可在R23回满130体")
                hud_lookahead = "🎁 海滩周二必弹哨子+70体 · 周日留 85~108 体"
            else:
                target_pot_ps = min(target_pot_ps, 92)
                safe_ps_floor = min(safe_ps_floor, 60)
                lookahead_notes.append("🎁 哨子满100：下周初必弹ID71(+70体/上限+100)，周日留 60~90 体即可满体开局")
                hud_lookahead = "🎁 下周初必弹哨子+70体 · 周日留 60~90 体即可"
        elif next_whistle_event == "id70":
            if week_no == 3:
                target_pot_ps = min(target_pot_ps, 116)
                safe_ps_floor = min(safe_ps_floor, 88)
                lookahead_notes.append(f"🎁 哨子已{whistle_tram}(≥70)：海滩周二(R23)必弹ID70(+40体)，周日保持 90~115 体进海滩")
                hud_lookahead = "🎁 海滩周二必弹哨子+40体 · 周日留 90~115 体"
            else:
                target_pot_ps = min(target_pot_ps, 106)
                safe_ps_floor = min(safe_ps_floor, 74)
                lookahead_notes.append(f"🎁 哨子已{whistle_tram}(≥70)：下周初必弹ID70(+40体)，周日需留 75~100 体才能在+40后满体撑完4训")
                hud_lookahead = "🎁 下周初必弹哨子+40体 · 周日留 75~100 体即可"

    # 持续回体状态（306/307/308/600007）跨周续航下调周末买药目标水位（无该状态时 0 漂移）
    active_regen_daily_cw, active_regen_rem_cw = _get_active_nightly_ps_regen(state)
    if next_week_trains > 0 and active_regen_daily_cw > 0 and active_regen_rem_cw >= 2:
        regen_drop_cw = min(32, int(round(active_regen_daily_cw * min(1.4, (active_regen_rem_cw - 1) * 0.65))))
        target_pot_ps = max(75, target_pot_ps - regen_drop_cw)
        safe_ps_floor = max(55, min(target_pot_ps, safe_ps_floor - int(round(regen_drop_cw * 0.75))))
        lookahead_notes.append(f"💚当前持续回体+{active_regen_daily_cw}/晚(剩{active_regen_rem_cw}天)，下周续航充裕")

    # 若阵容中含有望月透(1012，精力>=59额外+5%全表情Bonus)或克拉丽丝(1009，精力>=48~55额外+4%Bonus)，周末留体底线额外上浮 +6 体防下周断被动
    lineup_cids = set(state.get("teammate_char_ids", []))
    if state.get("main_char_id"):
        lineup_cids.add(state.get("main_char_id"))
    if (1012 in lineup_cids or 1009 in lineup_cids) and next_week_trains >= 2 and not queued_id71:
        ps_cap_ctx = get_ps_max(state)
        safe_ps_floor = min(115, safe_ps_floor + 6)
        target_pot_ps = min(ps_cap_ctx, target_pot_ps + 6)

    # 非训练流周末目标体力平滑下调（W6 决赛周仅下调一半，严格保持 target >= safe >= 55 与 target >= 75）
    w_sched = (strategy or {}).get("weights") or {}
    wk_ps_offset = int(w_sched.get("weekend_target_ps_offset", 0) or 0)
    if wk_ps_offset != 0 and next_week_trains > 0:
        eff_off = int(round(wk_ps_offset * 0.5)) if week_no == 6 else wk_ps_offset
        safe_off = int(round(eff_off * 0.8))
        ps_cap_ctx = get_ps_max(state)
        safe_ps_floor = max(55, safe_ps_floor + safe_off)
        target_pot_ps = min(ps_cap_ctx, max(75, safe_ps_floor, target_pot_ps + eff_off))
        safe_ps_floor = min(target_pot_ps, safe_ps_floor)

    return {
        "exp_round": exp_r,
        "week_no": week_no,
        "whistle_tram": whistle_tram,
        "queued_id70": queued_id70,
        "queued_id71": queued_id71,
        "next_whistle_event": next_whistle_event,
        "target_pot_ps": target_pot_ps,
        "safe_ps_floor": safe_ps_floor,
        "next_week_trains": next_week_trains,
        "lookahead_notes": lookahead_notes,
        "hud_lookahead": hud_lookahead,
        "weekday_next_turn_heal": weekday_next_turn_heal,
        "weekday_next_turn_auto_heal": weekday_next_turn_auto_heal,
        "weekday_next_turn_choice_heal": weekday_next_turn_choice_heal,
        "weekday_heal_note": weekday_heal_note,
    }


def format_hud_turn_header(state: dict) -> str:
    """生成极简平日训练顶栏：只保留训练进度与真实星期/赛程阶段，剔除游戏画面已有的体力/金币/经理/哨子星级。"""
    t_no = max(1, int(state.get("round", 1)))
    exp_r = infer_exp_round(state)
    has_dm = has_doumeki_in_lineup(state)
    if is_blizzard_chapter(state):
        cid = int(state.get("chapter_cfg_id", 7) or 7)
        witch_on = bool(state.get("witch_burst")) or (9903300 in (state.get("active_states") or set()))
        cur_temp = _get_blizzard_temperature(state)
        temp_s = f" · {cur_temp}°C"
        if cid == 7:
            if exp_r >= 43:
                phase_str = "普通终战日(R43)"
                phase_col = "#B45309"
            elif exp_r >= 40:
                phase_str = "第6周·末训(R43终战)"
                phase_col = "#B45309"
            else:
                week_no = (max(1, exp_r) - 1) // 7 + 1
                day_idx = min(4, max(0, (max(1, exp_r) - 1) % 7))
                wk_lbl = "温泉" if week_no == 4 else f"第{week_no}周"
                day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
                phase_str = f"{wk_lbl}·{day_lbl}{temp_s}"
                phase_col = "#B45309" if day_idx == 4 else "#435370"
            turn_badge = f"第{t_no:02d}训" if has_dm else f"第{t_no:02d}/28训"
        else:
            if exp_r >= 48:
                phase_str = "大师最终周末"
                phase_col = "#B45309"
            elif exp_r >= 46:
                phase_str = "大师决赛周五"
                phase_col = "#B45309"
            elif exp_r >= 43:
                phase_str = f"大师决赛周{temp_s}"
                phase_col = "#B45309"
            else:
                week_no = (max(1, exp_r) - 1) // 7 + 1
                day_idx = min(4, max(0, (max(1, exp_r) - 1) % 7))
                if week_no == 4:
                    wk_lbl = "温泉"
                elif week_no == 6 and witch_on:
                    wk_lbl = "雪灯祭"
                else:
                    wk_lbl = f"第{week_no}周"
                day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
                phase_str = f"{wk_lbl}·{day_lbl}{temp_s}"
                phase_col = "#B45309" if (witch_on or day_idx == 4) else "#435370"
            turn_badge = f"第{t_no:02d}训" if has_dm else f"第{t_no:02d}/30训"
        return (
            f"<span weight='bold' foreground='#E03A12'>★ {turn_badge}</span>  "
            f"<span size='small' foreground='{phase_col}'>{phase_str}</span>"
        )
    if has_dm:
        if exp_r >= 48:
            phase_str = "最终周末·加训"
            phase_col = "#B45309"
        elif exp_r >= 46:
            phase_str = "决赛周五(周六可加训)"
            phase_col = "#B45309"
        elif exp_r >= 43:
            phase_str = "决赛周·倒数2平训"
            phase_col = "#B45309"
        else:
            week_no = (exp_r - 1) // 7 + 1
            day_idx = min(4, max(0, (exp_r - 1) % 7))
            wk_lbl = "海滩" if week_no == 4 else f"第{week_no}周"
            day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
            if day_idx == 4:
                phase_str = f"{wk_lbl}·{day_lbl}(明日可加训)"
                phase_col = "#B45309"
            else:
                phase_str = f"{wk_lbl}·{day_lbl}"
                phase_col = "#435370"
        turn_badge = f"第{t_no:02d}训"
    else:
        if exp_r >= 46 or t_no >= 28:
            phase_str = "最终训"
            phase_col = "#B45309"
        elif exp_r >= 43 or t_no == 27:
            phase_str = "决赛周·倒数2训"
            phase_col = "#B45309"
        else:
            week_no = (exp_r - 1) // 7 + 1
            day_idx = min(4, max(0, (exp_r - 1) % 7))
            wk_lbl = "海滩" if week_no == 4 else f"第{week_no}周"
            day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
            if day_idx == 4:
                phase_str = f"{wk_lbl}·{day_lbl}(末训)"
                phase_col = "#B45309"
            else:
                phase_str = f"{wk_lbl}·{day_lbl}"
                phase_col = "#435370"
        turn_badge = f"第{t_no:02d}/28训"
    return (
        f"<span weight='bold' foreground='#E03A12'>★ {turn_badge}</span>  "
        f"<span size='small' foreground='{phase_col}'>{phase_str}</span>"
    )


def get_lineup_ps_threshold(state: dict) -> tuple[int, str]:
    """
    检查本局 5 人阵容中是否存在依赖精力水位触发的核心育成天赋（按官方 characters.json Lv1..Lv7 精确查表）：
    - 望月透 (1012 / 101201)：Lv1=65 / Lv2=63 / Lv3=60 / Lv4=59 / Lv5=57 / Lv6=56 / Lv7=55；
    - 克拉丽丝 (1009 / 100901)：Lv1=60 / Lv2=58 / Lv3=55 / Lv4=53 / Lv5=50 / Lv6=47 / Lv7=45。
    返回 (阈值体力, 提示标签)；若无则返回 (0, "")。
    """
    lineup_set = set(state.get("teammate_char_ids", []))
    if state.get("main_char_id"):
        lineup_set.add(state.get("main_char_id"))
    char_talents = state.get("char_talents", {})
    if 1012 in lineup_set:
        lv_1012 = max(1, min(7, int(char_talents.get(1012, {}).get(101201, 4))))
        th = _MOCHIZUKI_PS_THRESH_BY_LV[lv_1012]
        return th, f"望月{th}体线"
    if 1009 in lineup_set:
        lv_1009 = max(1, min(7, int(char_talents.get(1009, {}).get(100901, 4))))
        th = _CLARICE_PS_THRESH_BY_LV[lv_1009]
        return th, f"克拉丽丝{th}体线"
    return 0, ""


def _get_lineup_ps_bonus_thresholds(state: dict) -> list[tuple[int, str]]:
    """
    返回本局 5 人阵容中所有影响训练属性加成的精力阈值（按阈值升序去重）：
    - 望月透 (1012)：核心天赋 101201 (Lv1..7 -> 65..55 体，全表情 +5%/人) + ★2 心结 10122 (>=55 体，主属性底数 +2)；
    - 克拉丽丝 (1009)：核心天赋 100901 (Lv1..7 -> 60..45 体，全表情 +4%/人)。
    """
    lineup_set = set(state.get("teammate_char_ids") or [])
    if state.get("main_char_id"):
        lineup_set.add(state["main_char_id"])
    char_talents = state.get("char_talents") or {}
    by_th: dict[int, list[str]] = {}
    if 1012 in lineup_set:
        lv_1012 = max(1, min(7, int(char_talents.get(1012, {}).get(101201, 4))))
        th_1012 = _MOCHIZUKI_PS_THRESH_BY_LV[lv_1012]
        by_th.setdefault(th_1012, []).append(f"望月{th_1012}体线")
        if int(char_talents.get(1012, {}).get(10122, 0)) > 0 and 55 != th_1012:
            by_th.setdefault(55, []).append("望月★2(55体)")
    if 1009 in lineup_set:
        lv_1009 = max(1, min(7, int(char_talents.get(1009, {}).get(100901, 4))))
        th_1009 = _CLARICE_PS_THRESH_BY_LV[lv_1009]
        by_th.setdefault(th_1009, []).append(f"克拉丽丝{th_1009}体线")
    return [(th, "+".join(lbls)) for th, lbls in sorted(by_th.items())]


def calc_lineup_ps_passive_turn_ev(state: dict, strategy: Optional[dict] = None) -> dict:
    """
    按当前阵容实际合训倍率，精确估算望月(1012) / 克拉丽丝(1009)精力阈值被动断档 1 回合的真实 EV 损失：
    - 2026-12-04 实机日志零误差核销：望月(1012) 0★ 陪练核心天赋 100% 满额生效（不打 7 折），
      且按含主控与经理在内的总人数 N_total = 1 + typical_mates 逐人叠加（ps >= th 额外 +5%/人，
      ★2 心结精力 >=55 额外主属性基础 +2），整体吃 Bingo 独立乘区放大；
    - 克拉丽丝(1009)：精力 >= th 时按总人数全表情基础 Bonus +4%/人。
    """
    th, lbl = get_lineup_ps_threshold(state)
    if th <= 0:
        return {"thresh": 0, "label": "", "char_name": "", "turn_loss_ev": 0.0}

    main_cid = state.get("main_char_id")
    tm_cids = [c for c in (state.get("teammate_char_ids") or []) if c != main_cid]
    lineup_set = set(tm_cids)
    if main_cid:
        lineup_set.add(main_cid)
    char_talents = state.get("char_talents", {}) or {}

    # 估算当前阶段典型合训的裸面板底数（主+副）、拉人后总人数（含主控）与 Bingo 期望倍率
    round_num = int(state.get("round", 1) or 1)
    typical_panel = 36.0 if round_num <= 10 else (47.0 if round_num <= 20 else 54.0)
    has_pull = (1046 in lineup_set) or (1035 in lineup_set)
    typical_total_people = 3.68 if has_pull else 2.50
    bingo_factor = 1.82 if (1007 in lineup_set or 1030 in lineup_set or 1031 in lineup_set) else 1.28

    if 1012 in lineup_set:
        has_hk2 = int(char_talents.get(1012, {}).get(10122, 0)) > 0
        # 实机零误差核销：精力 >= th 时含主控在内全员每人额外 +5% 表情 Bonus（不打 7 折），整体吃 Bingo 乘区
        emoji_ev = typical_panel * (0.05 * typical_total_people) * bingo_factor
        # ★2 心结：精力 >=55 额外主属性 +2（进 total_bonus 乘区，望月局均值约 2.95x）
        hk2_ev = (2.0 * 2.95) if has_hk2 else 0.0
        loss_ev = round(max(12.0, min(42.0, emoji_ev + hk2_ev)), 1)
        return {"thresh": th, "label": lbl, "char_name": "望月", "turn_loss_ev": loss_ev}

    emoji_ev = typical_panel * (0.04 * typical_total_people) * bingo_factor
    loss_ev = round(max(9.0, min(32.0, emoji_ev)), 1)
    return {"thresh": th, "label": lbl, "char_name": "克拉丽丝", "turn_loss_ev": loss_ev}


def estimate_potion_stat_ev(
    meta: dict,
    state: Optional[dict] = None,
    *,
    strategy: Optional[dict] = None,
) -> float:
    """
    估算体力恢复药水附带的属性增减期望 EV：
    - 1201/1202/31073/31074 苦味饮料：实测倒扣随机属性 (-10/-15)，按全额负 EV 计入隐性成本；
    - 1141/1142/31053/31054 酸奶：随机六维加点，31200 牧场牛奶（mode="rec_1"）：随机 1 个推荐属性 +30（吃商店 PPA[3]）；
    - strategy=None：保持原始属性当量口径（兼容基础工具调用与单测精确断言）；
    - strategy!=None（EV 比价调用点）：按 target_sids 均值复用 calc_stat_gain_ev 统一 1200 分段绝对标尺（先算未折半 PPA 放大增量，不重复折半、不叠加未实证商店升阶乘区）。
    """
    raw_delta = float((meta or {}).get("stat_delta", 0) or 0)
    if raw_delta == 0.0:
        return 0.0
    if raw_delta < 0.0:
        return raw_delta
    props = (state or {}).get("props") or (state or {}).get("properties") or {}
    prop_max = (state or {}).get("prop_max") or {}
    stat_mode = str((meta or {}).get("mode") or "")
    if stat_mode == "rec_1" and state is not None:
        rec_sids = tuple(k for k in get_char_rec_stats(state) if k in (101, 102, 103, 104, 105, 106))
        target_sids = rec_sids or (101, 102, 103, 104, 105, 106)
    else:
        target_sids = (101, 102, 103, 104, 105, 106)
    if strategy is not None and state is not None:
        if is_blizzard_chapter(state) and (meta or {}).get("uses_store_ppa"):
            bucket = int((meta or {}).get("ppa_bucket", 3) or 3)
            ppa_pct = _get_blizzard_store_eff_ppa(state, bucket)
            base_i = int(round(raw_delta))
            eff_raw = float((base_i * (100 + ppa_pct)) // 100) if ppa_pct > 0 else float(base_i)
        else:
            eff_raw = raw_delta
        round_num = int(state.get("round", 1) or 1)
        rem_trains = get_remaining_trains(state)
        tot_ev = 0.0
        for sid in target_sids:
            ev_k, _ = calc_stat_gain_ev(
                sid,
                eff_raw,
                props,
                prop_max,
                strategy=strategy,
                round_num=round_num,
                apply_1200_discount=True,
                rem_trains=rem_trains,
            )
            tot_ev += ev_k
        return round(tot_ev / float(len(target_sids)), 1)
    if state is not None and is_blizzard_chapter(state) and (meta or {}).get("uses_store_ppa"):
        bucket = int((meta or {}).get("ppa_bucket", 3) or 3)
        ppa_pct = _get_blizzard_store_eff_ppa(state, bucket)
        base_i = int(round(raw_delta))
        if props and prop_max:
            tot_net = 0.0
            for sid in target_sids:
                cur_v = int(props.get(sid, 0) or 0)
                max_v = int(prop_max.get(sid, 1600) or 1600)
                if cur_v >= max_v:
                    continue
                net_k = apply_blizzard_ppa(base_i, ppa_pct, cur_v, prop_cap=max_v)
                # 统一原始属性当量尺度：>=1200 折半后 1 面板点 ≈ 2.0 原始点，此处按原始等效计回
                tot_net += float(net_k * 2) if cur_v >= 1200 else float(net_k)
            return round(tot_net / float(len(target_sids)), 1)
        return round((base_i * (100 + ppa_pct)) // 100, 1)
    if props and prop_max:
        open_cnt = sum(
            1 for sid in target_sids
            if int(props.get(sid, 0) or 0) < int(prop_max.get(sid, 1600) or 1600)
        )
        eff_mult = open_cnt / float(len(target_sids))
    else:
        eff_mult = 1.0
    return round(raw_delta * eff_mult, 1)


def find_best_stamina_potion(
    store_items: list,
    gold: int,
    cur_ps: int,
    ps_cap: int,
    target_ps: int,
    allow_gamble: bool = False,
    state: Optional[dict] = None,
    strategy: Optional[dict] = None,
) -> Optional[dict]:
    """
    从商店可用货架中选出综合性价比最高且买得起的补体药：
    - 优先稳定必回体（精力饮料/酸奶/苦味饮料）> 50% 赌狗怪味饮料；
    - 若传入 state，直接使用全引擎统一势函数 calc_stamina_potential_delta（赌狗药用两点真期望）计算真实边际 EV，
      杜绝 W6/R44 尾部废体摊薄单价，并防止「单瓶达标但大额溢出/扣属性」的贪心死锁。
    """
    cands = []
    room_ps = max(0, ps_cap - cur_ps)
    gold_ev_rate = 0.45
    for it in (store_items or []):
        if not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        meta = _get_store_item_meta(iid, state)
        if not meta or meta.get("cat") != "stamina" or gold < price:
            continue
        is_gamble = bool(meta.get("is_gamble", False))
        if is_gamble and not allow_gamble:
            continue
        ps_gain, max_ps = get_store_potion_effective_ps(meta, state)
        eff_gain = min(ps_gain, room_ps)
        if eff_gain <= 0:
            continue
        stat_ev = estimate_potion_stat_ev(meta, state, strategy=strategy)
        if state is not None:
            supply_vps_scale = _get_weekday_supply_vps_scale(strategy)
            if is_gamble:
                v0 = calc_stamina_potential(cur_ps, state, strategy=strategy, vps_scale_override=supply_vps_scale)
                v_win = calc_stamina_potential(min(ps_cap, cur_ps + max_ps), state, strategy=strategy, vps_scale_override=supply_vps_scale)
                ps_ev = 0.5 * (v_win - v0)
            else:
                ps_ev = calc_stamina_potential_delta(cur_ps, min(ps_cap, cur_ps + ps_gain), state, strategy=strategy, vps_scale_override=supply_vps_scale)
            marg_ev = ps_ev + stat_ev
            if marg_ev <= 0.0:
                continue
            unit_cost = price / max(0.5, marg_ev)
        else:
            eff_gold_cost = max(1.0, price - stat_ev / gold_ev_rate)
            marg_ev = float(eff_gain) + stat_ev
            unit_cost = eff_gold_cost / max(1, eff_gain)
        reaches_target = (cur_ps + (0 if is_gamble else ps_gain)) >= target_ps
        # 防止带负面扣属性的苦味饮料靠大体积 reaches_target 强行压过更干净的高性价比稳药
        clean_reach = reaches_target and (stat_ev >= 0.0)
        cands.append({
            "id": iid,
            "name": meta["name"],
            "ps": ps_gain,
            "max_ps": max_ps,
            "eff_ps": eff_gain,
            "price": price,
            "stat_ev": stat_ev,
            "marg_ev": round(marg_ev, 2),
            "is_gamble": is_gamble,
            "reaches_target": reaches_target,
            "clean_reach": clean_reach,
            "unit_cost": unit_cost,
        })
    if not cands:
        return None
    # 排序：稳定药优先 > 无负属性达标优先 > 达标且不过度扣分 > 真实每 EV 成本最优 > 边际净 EV 更高 > 标价更低
    cands.sort(key=lambda x: (x["is_gamble"], not x["clean_reach"], not x["reaches_target"], x["unit_cost"], -x["marg_ev"], x["price"]))
    return cands[0]


_FAST_ARCH_PARAMS: dict[str, tuple[str, float, float]] = {
    "training": ("training", 1.0, 1.0),
    "store": ("store", 1.28, 0.85),
    "gacha": ("gacha", 1.15, 1.12),
    "minigame": ("minigame", 1.05, 0.96),
}


def resolve_turn_strategy(strategy: Optional[dict], state: Optional[dict] = None) -> dict:
    """
    策略回合解析唯一收口钩子（L1 阶段 O(1) 零分配直返原策略；为未来 L2 分回合/分剧本规则覆盖预留）。
    - 传入有效 dict 时原样返回，保证官方 4 流派零性能损耗与 0.000 数值漂移；
    - 传入 None 时回落默认训练流策略。
    """
    if isinstance(strategy, dict):
        return strategy
    return _get_default_strategy()


def _fast_strategy_archetype(strategy: Optional[dict]) -> tuple[str, float, float]:
    """零分配 O(1) 读取显式策略对应的 (archetype, keep_gold_mult, gasha_ev_mult)，供 DP 热路径使用。"""
    if not strategy:
        return ("training", 1.0, 1.0)
    arch = strategy.get("archetype")
    if arch in _FAST_ARCH_PARAMS:
        base_tuple = _FAST_ARCH_PARAMS[arch]
    else:
        key = strategy.get("_strategy_key")
        if key == "store_flow":
            base_tuple = _FAST_ARCH_PARAMS["store"]
        elif key == "gacha_flow":
            base_tuple = _FAST_ARCH_PARAMS["gacha"]
        elif key == "minigame_flow":
            base_tuple = _FAST_ARCH_PARAMS["minigame"]
        elif key == "training_flow":
            base_tuple = _FAST_ARCH_PARAMS["training"]
        else:
            arch_fb = str(get_strategy_meta(strategy).get("archetype") or "training")
            base_tuple = _FAST_ARCH_PARAMS.get(arch_fb, ("training", 1.0, 1.0))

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


def detect_lineup_archetype(state: dict, strategy: Optional[dict] = None) -> dict:
    """
    流派策略判定（走稳妥不误伤口径）：
    - 仅当用户主动选择非训练流策略（store_flow / gacha_flow / minigame_flow）时，才启用对应的实验性流派倍率与提醒；
    - 默认训练流（training_flow）或未传 strategy 时，无论上场阵容凑巧带了几名商店/扭蛋/小游戏角色，全部系数严格保持中性 (1.0 / 0.0 / False)，对已实测的训练流模型 0 副作用；
    - 仍会按 characters.json `edu_stream` 计算阵容自然倾向 `detected_archetype` 与 `stream_counts` 供展示/调试参考。
    """
    neutral = {
        "archetype": "training",
        "label": "训练流",
        "badge": "",
        "is_experimental": False,
        "warning": "",
        "detected_archetype": "training",
        "core_names": [],
        "stream_counts": {},
        "work_ev_bonus": 0.0,
        "gasha_ev_mult": 1.0,
        "minigame_ev_mult": 1.0,
        "shop_stat_weekend_buy": False,
        "keep_gold_mult": 1.0,
        "note": "",
    }
    main_id = state.get("main_char_id")
    tm_ids = [int(c) for c in (state.get("teammate_char_ids") or []) if c]
    lineup_set = set(tm_ids)
    if main_id:
        lineup_set.add(int(main_id))

    stream_counts: dict[str, int] = {}
    for cid in lineup_set:
        ch = CHARACTER_DB.get(cid)
        st_name = (ch.get("edu_stream") or "").strip() if ch else ""
        if st_name:
            stream_counts[st_name] = stream_counts.get(st_name, 0) + 1

    store_cnt = stream_counts.get("商店流", 0)
    gacha_cnt = stream_counts.get("扭蛋流", 0)
    mg_cnt = stream_counts.get("小游戏流", 0)
    has_shirakami = 1045 in lineup_set
    has_nogami = 1037 in lineup_set
    has_hasegawa = 1029 in lineup_set

    detected_arch = "training"
    if (has_shirakami and store_cnt >= 2) or store_cnt >= 3:
        detected_arch = "store"
    elif (has_nogami and has_hasegawa) or gacha_cnt >= 3:
        detected_arch = "gacha"
    elif mg_cnt >= 3:
        detected_arch = "minigame"

    strat_meta = get_strategy_meta(strategy) if strategy is not None else get_strategy_meta("training_flow")
    archetype = str(strat_meta.get("archetype") or "training")
    is_custom_strat = bool(strat_meta.get("is_custom", False))
    is_exp = bool(strat_meta.get("experimental", False)) and archetype != "training" and not is_custom_strat

    def _dyn_keep_gold_ratio(ref_gold: float) -> float:
        ref_st = dict(state)
        ref_st["active_gold_task"] = None
        ref_st["exp_round"] = min(35, max(1, infer_exp_round(state)))
        base_kg = calc_keep_gold_ev(ref_gold, ref_st, strategy=_get_default_strategy())
        arch_kg = calc_keep_gold_ev(ref_gold, ref_st, strategy=strategy)
        return round(arch_kg / max(1.0, base_kg), 3)

    if archetype == "store":
        core_names = [
            get_char_short_name(c)
            for c in (1045, 1041, 1011, 1019, 1038, 1006, 1016, 1010, 1023, 1040, 1047, 1037)
            if c in lineup_set
        ][:3]
        core_tag = "+".join(core_names) if core_names else ("自定义" if is_custom_strat else "实验")
        badge = (
            f"🧩{strat_meta.get('short_label', '自定义')}({core_tag})"
            if is_custom_strat
            else (f"🧪商店流·实验({core_tag})" if core_names else "🧪商店流·实验")
        )
        dyn_kg_mult = _dyn_keep_gold_ratio(200.0)
        return {
            "archetype": "store",
            "label": strat_meta.get("short_label", "商店流") if is_custom_strat else "商店流",
            "badge": badge,
            "is_experimental": is_exp,
            "warning": (
                "商店流策略尚未实机充分测试，请谨慎试用；欢迎通过反馈入口或 GitHub Issue 分享建议与日志"
                if is_exp
                else ""
            ),
            "detected_archetype": detected_arch,
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 4.0,
            "gasha_ev_mult": 0.85,
            "minigame_ev_mult": 0.94,
            "shop_stat_weekend_buy": True,
            "keep_gold_mult": dyn_kg_mult,
            "note": f"🧪 商店流·实验版({core_tag})：周末除 #82 彩蛋笔记外优先打工攒金、尽量清空商店高优属性/道具（实验版持续校准中）",
        }
    if archetype == "gacha":
        core_names = [
            get_char_short_name(c)
            for c in (1037, 1029, 1036, 1021, 1033, 1032, 1004, 1025, 1003)
            if c in lineup_set
        ][:3]
        core_tag = "+".join(core_names) if core_names else ("自定义" if is_custom_strat else "实验")
        badge = (
            f"🧩{strat_meta.get('short_label', '自定义')}({core_tag})"
            if is_custom_strat
            else (f"🧪扭蛋流·实验({core_tag})" if core_names else "🧪扭蛋流·实验")
        )
        gasha_prof = calc_gacha_lineup_profile(state, strategy)
        dyn_gasha_mult = round(float(gasha_prof.get("stat_mult", 1.4) or 1.4), 3)
        dyn_kg_mult = _dyn_keep_gold_ratio(260.0)
        return {
            "archetype": "gacha",
            "label": strat_meta.get("short_label", "扭蛋流") if is_custom_strat else "扭蛋流",
            "badge": badge,
            "is_experimental": is_exp,
            "warning": (
                "扭蛋流策略尚未实机充分测试，请谨慎试用；欢迎通过反馈入口或 GitHub Issue 分享建议与日志"
                if is_exp
                else ""
            ),
            "detected_archetype": detected_arch,
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 4.0,
            "gasha_ev_mult": dyn_gasha_mult,
            "minigame_ev_mult": 0.96,
            "shop_stat_weekend_buy": False,
            "keep_gold_mult": dyn_kg_mult,
            "note": f"🧪 扭蛋流·实验版({core_tag})：提高周末高阶扭蛋权重，优先保足 120 金防踏空彩蛋（实验版持续校准中）",
        }
    if archetype == "minigame":
        core_names = [get_char_short_name(c) for c in (1015, 1017, 1018, 1022, 1028, 1039, 1042) if c in lineup_set][:3]
        core_tag = "+".join(core_names) if core_names else ("自定义" if is_custom_strat else "实验")
        badge = (
            f"🧩{strat_meta.get('short_label', '自定义')}({core_tag})"
            if is_custom_strat
            else (f"🧪小游戏流·实验({core_tag})" if core_names else "🧪小游戏流·实验")
        )
        mg_prof = calc_minigame_lineup_profile(state, strategy)
        dyn_mg_mult = round(
            float(mg_prof.get("pct_mult", 1.0) or 1.0)
            * (100.0 + float(mg_prof.get("flat_add", 0.0) or 0.0))
            / 100.0,
            3,
        )
        dyn_kg_mult = _dyn_keep_gold_ratio(200.0)
        return {
            "archetype": "minigame",
            "label": strat_meta.get("short_label", "小游戏流") if is_custom_strat else "小游戏流",
            "badge": badge,
            "is_experimental": is_exp,
            "warning": (
                "小游戏流策略尚未实机充分测试，请谨慎试用；欢迎通过反馈入口或 GitHub Issue 分享建议与日志"
                if is_exp
                else ""
            ),
            "detected_archetype": detected_arch,
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 2.0,
            "gasha_ev_mult": 0.96,
            "minigame_ev_mult": dyn_mg_mult,
            "shop_stat_weekend_buy": False,
            "keep_gold_mult": dyn_kg_mult,
            "note": f"🧪 小游戏流·实验版({core_tag})：提升 3 号电玩城小游戏周末优先级（实验版持续校准中）",
        }

    neutral["detected_archetype"] = detected_arch
    neutral["stream_counts"] = stream_counts
    return neutral


def _classify_store_stat_tier(meta: Optional[dict]) -> str:
    """区分商店属性道具品质档位：high(金/++ /大补给)、mid(紫/+ /中补给)、low(蓝/基础/小补给)。"""
    name = str((meta or {}).get("name") or "")
    if name.endswith("++") or "大补给" in name or "三明治" in name:
        return "high"
    if name.endswith("+") or "中补给" in name or "补给箱" in name:
        return "mid"
    return "low"


def _build_lineup_talent_readers(state: dict):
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
) -> float:
    """
    商店流物理倍率纯函数（默认 training_flow / 非商店流恒返回 1.0 中性元）：
    - 效果直加乘区（is_state_item=False）：1006 洺瑶 / 1038 降旗 / 1045 白神 1★ / 1011 羽田 2★ / SR 2★；
    - 品质升阶乘区：**1011 羽田 与 1023 清水互斥取大，严禁叠加**，按 low/mid/high 档位区分升阶幅度；
    - 无商店流角色时回退策略 store_stat_ev_mult_fallback；总倍率封顶 [1.0, 2.35]。
    """
    arch_key, _, _ = _fast_strategy_archetype(strategy)
    if arch_key != "store":
        return 1.0

    _, lineup_set, _lv5, _has_hk, _role_scale, _ = _build_lineup_talent_readers(state)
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

    # 品质升阶乘区：1011 羽田 与 1023 清水严格互斥取大（清水仅对 low/mid 蓝紫道具生效）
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
        up_mult = 1.0 + p_up * 0.52
    else:
        up_mult = 1.12 if (1011 in lineup_set and _has_hk(1011, 2)) else 1.00

    return round(min(2.35, max(1.0, eff_mult * up_mult)), 4)


def normalize_gashapon_cfg_id(cid: int) -> tuple[int, int]:
    """
    将增强版 / 超增强版扭蛋 cfg_id 归一化为基础 ID 与升级档位 `(base_cid, upgrade_tier)`：
    - 实机铁证（2026-12-10 Issue #26 + 2026-12-11 12_10 日志）：
      * 原始蛋：直接存在于 GASHAPON_CFG_NOTES（如 12/17/18/82/1119..1127/10143/10144/10151/20001..20022）-> tier=0
      * 增强版：`1000 + base_id`（如 1018 = 增强防守+72、1082 = 增强笔记继承+30金）或 4/5 位基础 ID 末尾补 0（如 11230 -> 1123, 101510 -> 10151）-> tier=1
      * 超增强版：`11000 + base_id` 或 `10000 + base_id`（如 11017 = 超增强弹跳+72、11012 = 超增强防守+48），或 4/5 位基础 ID 末尾补 1/00（如 112300 / 101511）-> tier=2
    """
    cid_i = int(cid or 0)
    if cid_i in GASHAPON_CFG_NOTES:
        return cid_i, 0
    if 11000 < cid_i < 12000 and (cid_i - 11000) in GASHAPON_CFG_NOTES:
        return cid_i - 11000, 2
    if 10000 < cid_i < 11000 and (cid_i - 10000) in GASHAPON_CFG_NOTES:
        return cid_i - 10000, 2
    if 1000 < cid_i < 2000 and (cid_i - 1000) in GASHAPON_CFG_NOTES:
        return cid_i - 1000, 1
    if cid_i >= 100000 and cid_i % 100 == 0 and (cid_i // 100) in GASHAPON_CFG_NOTES:
        return cid_i // 100, 2
    if cid_i >= 100000 and cid_i % 10 == 1 and (cid_i // 10) in GASHAPON_CFG_NOTES:
        return cid_i // 10, 2
    if cid_i >= 10000 and cid_i % 10 == 0 and (cid_i // 10) in GASHAPON_CFG_NOTES:
        return cid_i // 10, 1
    return cid_i, 0


# 雪原扭蛋基础 ID -> PPA 档位映射（1=蓝60金, 2=紫80金, 3=金100金, 4=彩120金），用于 5 折/异价时仍精准定档
_BLIZZARD_GASHA_TIER_BY_BASE_ID: dict[int, int] = {
    **{i: 1 for i in (1, 4, 5, 6, 7, 8, 9, 22, 25, 28, 31, 40, 41, 42, 43, 44, 45, 58, 108, 109, 110, 111, 112, 205, 1119, 1120, 1121, 1122, 1123, 1124, 1125)},
    **{i: 2 for i in (2, 10, 11, 12, 13, 14, 15, 23, 26, 29, 32, 46, 47, 48, 49, 50, 51, 59, 95, 97, 99, 1126)},
    **{i: 3 for i in (3, 16, 17, 18, 19, 20, 21, 24, 27, 30, 33, 52, 53, 54, 55, 56, 57, 60, 96, 98, 100, 104, 105, 106, 107, 1127, 10143, 10144, 10151)},
    **{i: 4 for i in (76, 82, 113, 114, 115, 116, 117, 118)},
}
_BLIZZARD_GASHA_TIER_META: dict[int, tuple[str, str]] = {
    1: ("🔵", "蓝蛋"),
    2: ("🟣", "紫蛋"),
    3: ("✨", "金蛋"),
    4: ("🌈", "彩蛋"),
}
# 雪原未收录 30xxx 保守中性先验（严禁乘 PPA 虚高；实锤属性彩蛋 30065..70 与 30052 均已入库，未收录项多为功能/耗体蛋）
_BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET: dict[int, float] = {
    1: 24.0,
    2: 38.0,
    3: 52.0,
    4: 56.0,
}


def _resolve_blizzard_gasha_effective_entry(
    cid: int,
    state: Optional[dict] = None,
    visual_override: Optional[dict] = None,
    trans_id_list=None,
) -> tuple[Optional[int], Optional[dict], bool]:
    """
    统一解析雪原扭蛋基础 ID 与视觉覆写，返回 `(resolved_base_id, eff_visual_override, is_unknown_blizzard_cfg)`：
    - 非雪原剧本：直接透传 `(None, visual_override, False)`，严保 ch5 0.000 零漂移；
    - 雪原 `30000..39999`：依次查实锤静态表与升阶反解 `resolve_blizzard_gashapon_base_and_tier`
      （支持服务端 `trans_id_list` 与双段线性偏移）→ `visual_override["resolved_base_id"]`
      → 进程/状态机内存学习表 `state["blizzard_gasha_learned_map"]`；均未命中时若 `visual_override` 也不含明确
      `gain > 0` / `sure_success_days` 等语义字段，则标记 `is_unknown_blizzard_cfg = True` 走保守中性安全网；
    - 雪原 `< 20000`（如连抽 OCR 回填老 ID）：视作已识别基础 ID（`is_unknown_blizzard_cfg = False`），交由统一估值器并正常吃雪原 PPA。
    """
    if state is None or not is_blizzard_chapter(state):
        return None, visual_override, False
    try:
        cid_i = int(cid or 0)
    except (TypeError, ValueError):
        cid_i = 0
    if not (30000 <= cid_i < 40000):
        return None, visual_override, False

    eff_ovr: Optional[dict] = dict(visual_override) if isinstance(visual_override, dict) and visual_override else None
    eff_trans = trans_id_list if trans_id_list else (eff_ovr.get("trans_id_list") if isinstance(eff_ovr, dict) else None)

    # 1. 静态实锤表 + trans_id_list / 双段偏移升阶解码最高优先级
    static_base, static_upg_tier = resolve_blizzard_gashapon_base_and_tier(cid_i, trans_id_list=eff_trans)
    if static_base is not None:
        if static_upg_tier > 0:
            eff_ovr = dict(eff_ovr or {})
            if not eff_ovr.get("upgrade_tier"):
                eff_ovr["upgrade_tier"] = int(static_upg_tier)
        return int(static_base), eff_ovr, False

    # 2. 槽位 visual_override 显式透传的 resolved_base_id
    if isinstance(eff_ovr, dict) and eff_ovr.get("resolved_base_id"):
        try:
            rb_v = int(eff_ovr["resolved_base_id"])
            if rb_v > 0:
                return rb_v, eff_ovr, False
        except (TypeError, ValueError):
            pass

    # 3. 同会话/进程内存学习缓存 blizzard_gasha_learned_map
    learned_map = state.get("blizzard_gasha_learned_map") if isinstance(state, dict) else None
    if isinstance(learned_map, dict) and learned_map:
        entry = learned_map.get(cid_i)
        if entry is None:
            entry = learned_map.get(str(cid_i))
        if isinstance(entry, int) and entry > 0:
            return int(entry), eff_ovr, False
        if isinstance(entry, dict):
            try:
                lb_v = int(entry.get("base_cfg_id") or entry.get("resolved_base_id") or 0)
            except (TypeError, ValueError):
                lb_v = 0
            learned_ovr = entry.get("visual_override") if isinstance(entry.get("visual_override"), dict) else None
            if learned_ovr:
                merged_ovr = dict(learned_ovr)
                if eff_ovr:
                    merged_ovr.update(eff_ovr)
                eff_ovr = merged_ovr
            if lb_v > 0:
                return lb_v, eff_ovr, False

    # 4. 虽无 base_id 但 visual_override 提供了显式语义（如通用随机属性 gain>0 或必定成功）
    if isinstance(eff_ovr, dict) and (
        int(eff_ovr.get("gain", 0) or 0) > 0
        or int(eff_ovr.get("sure_success_days", 0) or 0) > 0
    ):
        return None, eff_ovr, False

    # 5. 未收录雪原未知卡
    return None, eff_ovr, True


def _infer_blizzard_gasha_tier_bucket(
    price: int,
    state: Optional[dict] = None,
    *,
    base_cid: Optional[int] = None,
    g_meta: Optional[dict] = None,
) -> tuple[int, str, str]:
    """推断雪原扭蛋 PPA 分档 `(bucket 1..4, tier_ico, tier_nm)`，优先查已知 base_cid 避免 5 折误降档。"""
    if base_cid is not None and int(base_cid) in _BLIZZARD_GASHA_TIER_BY_BASE_ID:
        b = _BLIZZARD_GASHA_TIER_BY_BASE_ID[int(base_cid)]
        ico, nm = _BLIZZARD_GASHA_TIER_META[b]
        return b, ico, nm
    sels_g = (state or {}).get("weekend_selections") or {}
    gasha_disc_b = (sels_g.get(17, {}).get("status", 1) == 2)
    orig_p_meta = int((g_meta or {}).get("orig_price", 0) or 0)
    eff_p = orig_p_meta if orig_p_meta > 0 else ((price * 2) if (gasha_disc_b and price <= 60) else price)
    if eff_p >= 115:
        b = 4
    elif eff_p >= 95:
        b = 3
    elif eff_p >= 75:
        b = 2
    else:
        b = 1
    ico, nm = _BLIZZARD_GASHA_TIER_META[b]
    return b, ico, nm


def _resolve_gasha_upgrade_tier(cid: int, visual_override: Optional[dict] = None) -> tuple[int, int]:
    """统一归一化 (base_cid, upgrade_tier)，并兼容视觉 OCR 对 4/5 位 ID 显式透传的 `upgrade_tier`。"""
    base_cid, upg_tier = normalize_gashapon_cfg_id(cid)
    if isinstance(visual_override, dict) and visual_override.get("upgrade_tier"):
        try:
            ov_t = int(visual_override["upgrade_tier"])
            if ov_t > upg_tier:
                upg_tier = min(2, ov_t)
        except Exception:
            pass
    return base_cid, upg_tier


def calc_gasha_instant_gold(
    cid: int,
    state: dict,
    strategy: Optional[dict] = None,
    *,
    gasha_profile: Optional[dict] = None,
    visual_override: Optional[dict] = None,
) -> int:
    """
    计算扭蛋即时落袋金币（#10151 预支 300 金、#1082/#11082 增强笔记蛋附带金币等）：
    - 2026-12-11 实机铁证（12_10 日志 1082 增强笔记 +30 金实收 +60 金）+ Issue #27 实测（#10151 增幅后 300~1000 金）：
      非状态类即时金币扭蛋完整吃增强/超增强增幅与扭蛋队角色倍率（千圣/先斗/羽濑川/卧云/和歌/野上额外出行）；
    - 默认 training_flow 下普通 #10151 (upg_tier=0) 严格返回 300 金（0.000 零漂移）。
    """
    blz_bid, eff_vo, is_blz_unk = _resolve_blizzard_gasha_effective_entry(cid, state, visual_override)
    if is_blz_unk:
        return 0
    eff_cid_g = blz_bid if blz_bid is not None else cid
    base_cid, upg_tier = _resolve_gasha_upgrade_tier(eff_cid_g, eff_vo)
    visual_override = eff_vo
    arch_key, _, _ = _fast_strategy_archetype(strategy)
    prof = (
        gasha_profile
        if isinstance(gasha_profile, dict)
        else (calc_gacha_lineup_profile(state, strategy) if arch_key == "gacha" else None)
    )
    if base_cid == 82 and upg_tier >= 1:
        # 增强款 1082 实机 +30 金；和歌占星超增强 11082 图鉴实锤 +100 金
        base_note_gold = 100 if upg_tier >= 2 else 30
        if arch_key == "gacha" and prof:
            return int(round(base_note_gold * min(2.6, float(prof.get("enh_stat_mult", 1.0)))))
        return base_note_gold

    # 和歌占星超增强（全 89 种图鉴实锤）额外当场立得金币：
    # #58 蓝额外零用钱 +80金 / #59 紫额外零用钱+ +120金 / #60 金额外零用钱++ +150金 / #96 金小游戏强化+ +100金
    if upg_tier >= 2 and base_cid in (58, 59, 60, 96):
        base_super_gold = {58: 80, 59: 120, 60: 150, 96: 100}[base_cid]
        if arch_key == "gacha" and prof:
            return int(round(base_super_gold * min(2.6, float(prof.get("enh_stat_mult", 1.0)))))
        return base_super_gold

    if base_cid == 10151:
        extra_ocr_g = 0
        if isinstance(visual_override, dict) and visual_override.get("extra_gold"):
            try:
                extra_ocr_g = max(0, min(600, int(visual_override["extra_gold"])))
            except Exception:
                extra_ocr_g = 0
        if extra_ocr_g > 0:
            raw_g = 300.0 + float(extra_ocr_g)
        elif upg_tier >= 2:
            raw_g = 400.0  # 和歌占星超增强实机+图鉴实锤：300 + 100（且取消打工减益）
        elif upg_tier == 1:
            raw_g = 375.0  # 300 * 1.25
        else:
            raw_g = 300.0

        if arch_key == "gacha" and prof:
            enh_m = float(prof.get("enh_stat_mult", 1.0))
            plain_mult = float(
                prof.get("waka_gold_rainbow_mult", prof.get("stat_mult", 1.0))
                if prof.get("has_waka_s2")
                else prof.get("stat_mult", 1.0)
            )
            plain_floor = (300.0 * plain_mult) if upg_tier >= 1 else 300.0
            super_target = max(400.0, raw_g) * enh_m
            if upg_tier >= 2:
                est_g = raw_g * enh_m
            elif upg_tier == 1:
                # 增强款升级至超增强（基础 400 金）的期望按凸组合计算，数学上严格保证 普通 <= 增强 <= 超增强
                base_enh_g = raw_g * enh_m
                p_to_super = 0.75 if prof.get("has_waka_s2") else (0.35 if prof.get("has_waka") else 0.0)
                est_g = (1.0 - p_to_super) * base_enh_g + p_to_super * max(base_enh_g, super_target)
            else:
                # #10151 原价 100 金属金蛋，2★ 和歌命定必升级走 waka_gold_rainbow_mult
                est_g = 300.0 * plain_mult
            return min(1000, max(300, int(round(max(est_g, plain_floor)))))
        if upg_tier >= 1:
            return min(650, max(300, int(round(raw_g))))
        return 300

    g_meta = GASHAPON_CFG_NOTES.get(base_cid) or {}
    return int(g_meta.get("instant_gold", 0) or 0)


def _resolve_gasha_extra_ps_cap(
    base_cid: int,
    upg_tier: int,
    visual_override: Optional[dict] = None,
) -> int:
    """
    解析扭蛋附带的永久精力上限增量：
    - #107 破限满体蛋：+10 精力上限；
    - #1024 增强款·精力恢复++（2026-12-11 实机日志 + 截图实锤）：[增强] 额外获取 +20 精力上限（立回90/日回30不变）；
      若视觉 OCR 读到精确 `extra_ps_cap` 则优先采信；同系未见实机的 1022/1023 与超增强档按保守档位先验映射。
    """
    if isinstance(visual_override, dict) and visual_override.get("extra_ps_cap"):
        try:
            v = int(visual_override["extra_ps_cap"])
            if 1 <= v <= 60:
                return v
        except Exception:
            pass
    if base_cid == 107:
        # 原版 +10 精力上限；和歌占星超增强图鉴实锤「精力上限再加 20」（共 +30）
        return 30 if upg_tier >= 2 else 10
    if base_cid in (22, 23, 24) and upg_tier >= 1:
        if upg_tier >= 2:
            # 和歌占星超增强图鉴实锤：仅 #24 金精力恢复++ 提升精力上限 (+40)；#22/#23 改为提升立回/日回精力，不加精力上限
            return 40 if base_cid == 24 else 0
        return 20 if base_cid == 24 else (15 if base_cid == 23 else 10)
    return 0


def _calc_gasha_ps_cap_bonus(
    extra_cap: int,
    state: dict,
    week_no: int,
    rem_turns: int,
) -> float:
    """
    复用 #107 经 114 局实盘 + 精确 Bellman DP & 6000 局 MC 校准的精力上限复利模型：
    - extra_cap == 10 时严格等于原 #107 基准（零漂移）；
    - extra_cap > 10 时按凹性指数 0.85 缩放（如 +20 上限 ≈ 1.80× +10 上限）。
    """
    if extra_cap <= 0 or rem_turns <= 0 or week_no >= 7:
        return 0.0
    _cap10_base_by_wk = {1: 27.0, 2: 23.0, 3: 17.0, 4: 9.0, 5: 4.0, 6: 0.0}
    _cap10_base = _cap10_base_by_wk.get(week_no, 0.0)
    if _cap10_base <= 0.0:
        return 0.0
    _lineup_cap = set(state.get("teammate_char_ids", []))
    if state.get("main_char_id"):
        _lineup_cap.add(state.get("main_char_id"))
    _mo_mult = 1.18 if (1012 in _lineup_cap or 1009 in _lineup_cap) else 1.0
    _dm_mult = 1.15 if has_doumeki_in_lineup(state) else 1.0
    scale = 1.0 if extra_cap == 10 else ((float(extra_cap) / 10.0) ** 0.85)
    return round(_cap10_base * _mo_mult * _dm_mult * scale, 1)


def is_note_egg_cfg_id(cid: int, state: Optional[dict] = None) -> bool:
    """判定是否为笔记继承彩蛋（老剧本 82/1082/11082；雪原剧本同步识别实锤 30052 与同会话 OCR 学到的 82）。"""
    cid_i = int(cid or 0)
    if state is not None and is_blizzard_chapter(state):
        if cid_i in BLIZZARD_NOTE_EGG_CFG_IDS:
            return True
        if 30000 <= cid_i < 40000:
            blz_bid, _, _ = _resolve_blizzard_gasha_effective_entry(cid_i, state)
            if blz_bid is not None:
                base_b, _ = normalize_gashapon_cfg_id(blz_bid)
                return base_b == 82
            return False
    base_id, _ = normalize_gashapon_cfg_id(cid_i)
    return base_id == 82


def is_shirakami_special_store_item(
    iid: int,
    price: int,
    state: Optional[dict] = None,
) -> tuple[bool, bool]:
    """
    判定商店货架条目是否为 1045 白神时久 专属特殊商品，返回 `(is_shirakami_special, is_free)`：
    - 核心天赋 0★（characters.json 实锤 weight_tbl 30001..30049 及扩展至 30099）：0 金免费强力商品 -> (True, True)
    - 2★ 心结「超·强力商品」：30 金（兼容 ≤35 金）超强力商品 -> (True, False)
    - 当阵容明确含 1045 白神时，同步放宽未收录的 30000..39999（price==0 或 price<=40）防新档位漏报。
    """
    iid_i = int(iid or 0)
    p_i = int(price or 0)
    # 雪原剧本商店常规商品切为 31xxx，但阵容含 1045 白神时仍照常刷新 30001..30099 专属特供（不含白神则保守静默）
    if isinstance(state, dict) and is_blizzard_chapter(state):
        main_id_b = int(state.get("main_char_id") or 0)
        tm_ids_b = state.get("teammate_char_ids") or []
        has_1045_b = (main_id_b == 1045) or any(int(c or 0) == 1045 for c in tm_ids_b)
        if has_1045_b and 30001 <= iid_i <= 30099:
            if p_i == 0:
                return True, True
            if 0 < p_i <= 35:
                return True, False
        return False, False
    if 30001 <= iid_i <= 30099:
        if p_i == 0:
            return True, True
        if 0 < p_i <= 35:
            return True, False
    if isinstance(state, dict) and iid_i not in STORE_ITEM_CATALOG and 30000 <= iid_i <= 39999:
        main_id = int(state.get("main_char_id") or 0)
        tm_ids = state.get("teammate_char_ids") or []
        has_1045 = (main_id == 1045) or any(int(c or 0) == 1045 for c in tm_ids)
        if has_1045:
            if p_i == 0:
                return True, True
            if 0 < p_i <= 40:
                return True, False
    return False, False


SHIRAKAMI_TRAINING_MANUAL_IDS = range(30001, 30008)  # 白神 0★ Lv1..Lv7 双推荐属性组（实机截图实锤：白神的训练手册，Lv7 +28，吃商店 PPA）
SHIRAKAMI_GOLD_GIFT_IDS = range(30015, 30022)        # 白神 0★ Lv1..Lv7 零用钱组（实机截图实锤：白神的馈赠，Lv7 +70金，纯现金不吃 PPA）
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


def resolve_shirakami_store_item_name(
    iid: int,
    price: int = 0,
    state: Optional[dict] = None,
    *,
    fallback_free: str = "白神强力商品",
    fallback_paid: str = "白神超强力商品",
) -> str:
    """
    解析 1045 白神时久专属商店商品实锤原名（0★ 四大特供 4/4 全覆盖，2★ 付费组零猜测）：
    - 30001..30007 (0 金)：白神的训练手册（双推荐属性，Lv7 +28，吃商店 PPA）
    - 30015..30021 (0 金)：白神的馈赠（零用钱，Lv7 +70金，纯现金不吃 PPA）
    - 30029..30035 (0 金)：白神的笔记（随机属性，Lv7 +55，吃商店 PPA）
    - 30043..30049 (0 金)：白神特制饮料（纯回体，Lv1 +50 ~ Lv7 +70 精力，不吃 PPA，受防溢体限购保护）
    - 其余未截图确认的扩展 0 金 ID 与 2★ 30 金组保持原兜底名。
    """
    iid_i = int(iid or 0)
    p_i = int(price or 0)
    if p_i == 0:
        if iid_i in SHIRAKAMI_TRAINING_MANUAL_IDS:
            return "白神的训练手册"
        if iid_i in SHIRAKAMI_GOLD_GIFT_IDS:
            return "白神的馈赠"
        if iid_i in SHIRAKAMI_NOTE_IDS:
            return "白神的笔记"
        if iid_i in SHIRAKAMI_SPECIAL_DRINK_PS:
            return "白神特制饮料"
        return fallback_free
    return fallback_paid


def _is_shop_refresh_eve(st: dict) -> bool:
    """判断当前是否为次日商店刷新的最后窗口（雪原 W1 周末 R06/R07 不刷新，R09 才刷；W2~W6 周日刷新；R44 刷店前夜）。"""
    exp_r = infer_exp_round(st) if st else 0
    is_bliz = is_blizzard_chapter(st)
    if is_bliz:
        if exp_r in (9, 44):
            return True
        if exp_r in (6, 7):
            return False
        if int(st.get("round_type", 1) or 1) == 2 and int(st.get("weekend_day", 1) or 1) == 2 and (exp_r == 0 or exp_r >= 14):
            return True
        return 14 <= exp_r <= 42 and (exp_r - 1) % 7 == 6
    if exp_r == 9:
        return True
    if int(st.get("round_type", 1) or 1) == 2 and int(st.get("weekend_day", 1) or 1) == 2:
        return True
    return 0 < exp_r <= 42 and (exp_r - 1) % 7 == 6


def _calc_free_pure_stamina_qty(it: dict, meta: dict, st: dict) -> int:
    """
    计算 0 金纯回体药（stat_delta == 0，涵盖名雪减至 0 金的常驻货架与龙宫寺买单期）的推荐领取件数：
    - 计入雪原 eff66 真实单瓶回体（赌药按 max_ps 控溢出上限）；
    - 常规非刷店前夜且非买单末日：qty = min(num, (ps_cap - ps) // eff_gain)，严格零溢体；
    - 刷店前夜（R09 / R44 / W2~W6 周日）或买单末日：缺体 >= 8 才放行，且最多 min(num, max(1, (deficit + 8) // eff_gain)) 不白扔整瓶。
    """
    num = max(0, int(it.get("num", 0) or 0))
    if num <= 0:
        return 0
    ps = int(st.get("ps", 130) or 0)
    ps_cap = get_ps_max(st)
    deficit = ps_cap - ps
    if deficit <= 0:
        return 0
    eff_ps, eff_max = get_store_potion_effective_ps(meta, st)
    eff_gain = max(1, int(eff_max if meta.get("is_gamble") else (eff_ps or eff_max or 20)))

    active_states = st.get("active_states") or set()
    state_rounds = st.get("state_rounds") or {}
    free_spree_last_day = (377 in active_states) and (int(state_rounds.get(377, 1) or 1) <= 1)
    urgent_window = _is_shop_refresh_eve(st) or free_spree_last_day

    if urgent_window:
        if deficit < 8:
            return 0
        return min(num, max(1, (deficit + 8) // eff_gain))
    return min(num, deficit // eff_gain)


def calc_recommended_free_store_qty(it: dict, state: Optional[dict] = None) -> int:
    """
    返回商店 0 金商品当前推荐领取件数（0 表示当前不应领取）：
    - 纯回体药按当前体槽余量与真实单瓶回体精确限购件数，避免 107/130 推 2 瓶硬溢体；
    - 其余符合 is_recommended_free_store_item 的 0 金福利返回货架库存 num。
    """
    if not is_recommended_free_store_item(it, state):
        return 0
    num = max(0, int(it.get("num", 0) or 0))
    if num <= 0:
        return 0
    st = state if isinstance(state, dict) else {}
    iid = int(it.get("id", 0) or 0)
    price = int(it.get("price", 0) or 0)
    _, is_shira_free = is_shirakami_special_store_item(iid, price, st)
    if is_shira_free and iid in SHIRAKAMI_SPECIAL_DRINK_PS:
        ps_v = SHIRAKAMI_SPECIAL_DRINK_PS[iid]
        meta = {"name": "白神特制饮料", "cat": "stamina", "ps": ps_v, "max_ps": ps_v, "stat_delta": 0}
        return _calc_free_pure_stamina_qty(it, meta, st)
    meta = _get_store_item_meta(iid, st)
    if meta and str(meta.get("cat") or "") == "stamina" and float(meta.get("stat_delta", 0) or 0) == 0.0:
        return _calc_free_pure_stamina_qty(it, meta, st)
    return num


def is_recommended_free_store_item(it: dict, state: Optional[dict] = None) -> bool:
    """
    判断商店货架上的 0 金商品（含白神 0★ 免费特供、1151/1152/31056/31057 老板的赠礼、31222 买5赠礼、龙宫寺集团买单 state_id=377 全场 0 金、名雪减至 0 金常驻货架）
    当前回合是否值得无条件作为「0金免费领」推荐：
    - 1151/1152/31056/31057/31222 与白神 0★ 强力商品：纯正向福利，恒为 True（雪原吃 PPA 项另由 is_blizzard_deferred_free_gift 延后）；
    - 1201/1202/31073/31074 苦味饮料（stat_delta < 0）：即便 0 金仍会倒扣 -10/-15 随机属性，绝不作为无条件白嫖推荐，
      转由常规补体药链路（stamina_items / find_best_stamina_potion）按 ΔV_ps + stat_ev > 0 严格裁决；
    - 无负属性补体药（精力饮料/怪味饮料/酸奶）：
      * 决赛日/无剩余训练时，纯回体药无收益跳过，酸奶仅在属性未全满时推荐；
      * 纯回体药（stat_delta == 0）统一走 _calc_free_pure_stamina_qty：非刷店前夜严格按体槽空位防溢体（名雪 0 金同受保护），刷店前夜/买单末日缺体 >= 8 放行；
      * 正属性酸奶（stat_delta > 0）多日买单且非次日刷店时防大额溢出，买单末日/刷店前夕即使满体也可领免费属性；
    - 持续 Buff：无剩余训练、已激活同类 state_id、窗口内覆盖 0 次训练、或带 +10% 耗体副作用的器材指导教程在无暴击器材时，均不推荐；
    - 器材熟练度/设施书：无剩余训练（ch5/ch6 R48 非百目鬼 / R49；ch7 R43）时不推荐；
    - 单项属性秘籍：目标单维已触及 prop_max 时（实得 +0）不推荐。
    """
    if not is_store_item_buyable(it):
        return False
    iid = int(it.get("id", 0) or 0)
    price = int(it.get("price", 0) or 0)
    st = state if isinstance(state, dict) else {}
    is_bliz = is_blizzard_chapter(st)
    meta = _get_store_item_meta(iid, st)
    _, is_shira_free = is_shirakami_special_store_item(iid, price, st)
    if is_shira_free and iid in SHIRAKAMI_SPECIAL_DRINK_PS:
        ps_v = SHIRAKAMI_SPECIAL_DRINK_PS[iid]
        meta = {"name": "白神特制饮料", "cat": "stamina", "ps": ps_v, "max_ps": ps_v, "stat_delta": 0}
    elif is_shira_free or (meta and (meta.get("cat") == "free" or meta.get("is_free_gift"))) or (
        (not is_bliz) and iid in (1151, 1152)
    ):
        return True
    if price != 0:
        return False
    if not meta:
        return True

    cat = str(meta.get("cat") or "")
    exp_r = int(st.get("exp_round", 0) or 0)
    has_sat_train = has_doumeki_in_lineup(st)
    if is_bliz and int(st.get("chapter_cfg_id", 7) or 7) == 7:
        no_more_trains = (exp_r >= 43) or (exp_r >= 41 and not has_sat_train)
    else:
        no_more_trains = (exp_r >= 49) or (exp_r == 48 and not has_sat_train)
    active_states = st.get("active_states") or set()
    state_rounds = st.get("state_rounds") or {}
    free_spree_active = 377 in active_states
    free_spree_days_left = int(state_rounds.get(377, 1) or 1)
    shop_refreshes_next = _is_shop_refresh_eve(st)

    if cat == "stamina":
        stat_delta = float(meta.get("stat_delta", 0) or 0)
        if stat_delta < 0.0:
            return False
        ps = int(st.get("ps", 130) or 0)
        ps_cap = get_ps_max(st)
        eff_ps, eff_max = get_store_potion_effective_ps(meta, st)
        gain_p = int(eff_max or eff_ps or meta.get("max_ps") or meta.get("ps") or 30)
        if stat_delta > 0.0:
            stat_ev = estimate_potion_stat_ev(meta, st)
            if no_more_trains:
                return stat_ev > 0.0
            if free_spree_active and free_spree_days_left > 1 and not shop_refreshes_next and (ps + gain_p > ps_cap + 10):
                return False
            return stat_ev > 0.0 or ps < ps_cap
        if no_more_trains:
            return False
        return _calc_free_pure_stamina_qty(it, meta, st) > 0

    if cat == "buff":
        if no_more_trains:
            return False
        if is_match_day_round(st, exp_r) and not shop_refreshes_next:
            # 比赛日当天无训练且商店次日不刷新，0 金持续 Buff 留到次日训练前免费领不空转（仅 0 金买单最后 1 天例外）
            if not free_spree_active or free_spree_days_left > 1:
                return False
        sid_b = meta.get("state_id")
        if sid_b and sid_b in active_states:
            return False
        days = int(meta.get("days", 3) or 3)
        if exp_r > 0 and count_training_days_in_window(exp_r, days, has_sat_train=has_sat_train, state=st) <= 0:
            return False
        if meta.get("subcat") == "equip_boost_ps":
            crit_ready_cnt, tracked_cnt = get_crit_ready_equipment_count(st)
            if tracked_cnt > 0 and crit_ready_cnt == 0:
                return False
        return True

    if cat in ("bond", "facility"):
        return not no_more_trains

    if cat == "stat":
        if meta.get("mode") == "single":
            st_id = int(meta.get("stat", 0) or 0)
            props = st.get("props") or {}
            prop_max = st.get("prop_max") or {}
            if st_id and st_id in props and st_id in prop_max:
                if int(props.get(st_id, 0) or 0) >= int(prop_max.get(st_id, 9999) or 9999):
                    return False
        return True

    return True


def is_blizzard_deferred_free_gift(it: dict, state: Optional[dict] = None) -> bool:
    """
    判定雪原商店 0 金吃商店 PPA 的属性货当前是否处于「留至刷店前最后窗口吃更高餐车加成」的延后窗：
    - 覆盖对象（均需雪原剧本、货架可购、0 金）：
      1) 买满赠礼（31222 买5赠礼 / 31223 神秘补给箱：is_free_gift + uses_store_ppa）；
      2) 名雪减价至 0 金且 cat=='stat' 且 uses_store_ppa 的常规属性货（如 31015 偶然饮料等）；
      3) 白神 0★ 吃 PPA 属性组（30001..30007 白神的训练手册）；
      * 豁免：30015..30021 白神的馈赠（纯现金）、31056/31057 老板的赠礼、纯回体药、Buff、器材/设施书。
    - 延后窗（餐车 < 9 级 且 非龙宫寺买单末日）：
      * 常规周一～周五（非 R09/R44、非决赛日）及 W1 周末 R06/R07（W1 商店跨周末不刷新，R08 暴风雪送建材后 R09 才刷店）返回 True；
      * W1 R09 / W2～W6 周末 / W7 R44 / 决赛日 / 餐车 Lv9 满级 / 买单末日 返回 False，立刻恢复正常领取/速领提示。
    """
    st = state if isinstance(state, dict) else {}
    if not is_blizzard_chapter(st) or not is_store_item_buyable(it):
        return False
    price = int(it.get("price", 0) or 0)
    if price != 0:
        return False
    iid = int(it.get("id", 0) or 0)
    meta = _get_store_item_meta(iid, st) or {}
    _, is_shira_free = is_shirakami_special_store_item(iid, price, st)
    is_ppa_free_target = (
        bool(meta.get("is_free_gift") and meta.get("uses_store_ppa"))
        or bool(meta.get("cat") == "stat" and meta.get("uses_store_ppa"))
        or bool(is_shira_free and (iid in SHIRAKAMI_TRAINING_MANUAL_IDS or iid in SHIRAKAMI_NOTE_IDS))
    )
    if not is_ppa_free_target:
        return False
    active_states = st.get("active_states") or set()
    state_rounds = st.get("state_rounds") or {}
    if (377 in active_states) and (int(state_rounds.get(377, 1) or 1) <= 1):
        return False
    exp_r = infer_exp_round(st)
    round_type = int(st.get("round_type", 1) or 1)
    cid = int(st.get("chapter_cfg_id", 7) or 7)
    if exp_r in (9, 44):
        return False
    if (cid == 7 and exp_r >= 43) or (cid == 6 and exp_r >= 48):
        return False
    # W1 周末 R06/R07 商店跨周末不刷新且 R08 暴风雪大送建材，继续延后至 R09；W2~W6 周末正常放开
    if round_type == 2 and exp_r not in (6, 7):
        return False
    if 13 <= exp_r <= 42 and (exp_r - 1) % 7 == 6:
        return False
    diner_lv = int((st.get("building_levels_by_mat") or {}).get(22, 0) or 0)
    return diner_lv < 9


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
    arch_key, _, _ = _fast_strategy_archetype(strategy)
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

    _, lineup_set, _lv5, _has_hk, _role_scale, _lv7 = _build_lineup_talent_readers(state)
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
    arch_key, _, _ = _fast_strategy_archetype(strategy)
    if arch_key != "minigame":
        return {
            "flat_add": 0.0,
            "pct_mult": 1.0,
            "extra_jump_add": 0.0,
            "lucky_ev_bonus": 0.0,
            "stack_option_ev": 0.0,
            "price_discount": 0,
        }

    _, lineup_set, _lv5, _has_hk, _role_scale, _ = _build_lineup_talent_readers(state)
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


def _eval_gacha_chain_addon(
    rem_gold: int,
    state: dict,
    strategy: Optional[dict],
    keep_gold_fn,
    gasha_profile: dict,
    gasha_disc: bool = False,
    note_egg_bought: Optional[bool] = None,
    *,
    is_sunday: bool = False,
    need_120_override: Optional[int] = None,
) -> tuple[float, float]:
    """
    扭蛋流羽濑川(1029)/春澄(1025)连抽增量期望估值 (exp_chain_gross_ev, exp_chain_cost)：
    - 严守 #82 笔记 120 金底仓：周六保留 120 金（5 折 60 金）确保周日刷出 #82 必买得起；
      周日（is_sunday=True）下周一固定 +70 金比赛（W3 海滩除外），仅保留 need_120_next 即可守住下周六 #82 底仓；
    - 逐颗按 chain_probs[k] 与真实边际金价判断净赚 > 0 才执行，返回期望毛收益与期望扣款（防双花）。
    """
    chain_probs = (gasha_profile or {}).get("chain_probs") or []
    if not chain_probs or rem_gold <= 0:
        return 0.0, 0.0
    arch_key, _, _ = _fast_strategy_archetype(strategy)
    if arch_key != "gacha":
        return 0.0, 0.0

    exp_r = infer_exp_round(state)
    week_no = min(7, (max(1, exp_r) - 1) // 7 + 1)
    is_weekday_nogami = (int(state.get("round_type", 2) or 2) == 1) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
    has_nogami = _has_nogami_in_lineup(state)
    is_bliz_ch = is_blizzard_chapter(state)
    end_wk_cut = 7 if is_bliz_ch else 6
    note_egg_done_eff = bool(note_egg_bought) or is_note_egg_exhausted(state)
    if need_120_override is not None:
        need_120_protect = 0 if (note_egg_done_eff or week_no >= end_wk_cut) else max(0, int(need_120_override))
    elif note_egg_done_eff or week_no >= end_wk_cut:
        need_120_protect = 0
    elif is_weekday_nogami:
        sat_for_120 = _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
        if is_bliz_ch or week_no <= 4:
            # 雪原 W1~W6（或老剧本 W1~W4）平日野上额外出行后进本周末（仍可能出 #82/30052），严守本周末 120 金底仓（仅扣周六被动补助）
            need_120_protect = max(0, int(round((60.0 if gasha_disc else 120.0) - sat_for_120)))
        else:
            # 老剧本 W5 周五(R33) 结束后本周末不出 #82，下一窗口为 W6 周五(R40)，中间含 W6 周一比赛 +70 金与 W5 周六补助
            need_120_protect = max(0, int(round(120.0 - 70.0 - sat_for_120)))
    elif is_sunday:
        if not _has_next_week_note_egg_window(state, week_no, is_weekday_outing=False):
            need_120_protect = 0
        else:
            sat_for_120 = _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
            if is_bliz_ch:
                # 雪原 W3(温泉 R22)与 W5(暴风雪 R36)下周一均无 +70 比赛金；W4(R29)有 +70 比赛金
                if week_no in (3, 5):
                    passive_next = 0.0 if (has_nogami and week_no == 5) else sat_for_120
                elif has_nogami and week_no == 4:
                    passive_next = 70.0
                else:
                    passive_next = 70.0 + sat_for_120
            elif has_nogami and week_no >= 4:
                # 老剧本 W4/W5 周日结束进 W5/W6：仅靠周一比赛 +70 金抵扣周五 R33/R40 野上出行前的 120 金（周六补助周五尚未发）
                passive_next = 70.0
            else:
                passive_next = sat_for_120 if week_no == 3 else (70.0 + sat_for_120)
            need_120_protect = max(0, int(round(120.0 - passive_next)))
    else:
        if is_bliz_ch or week_no <= 4:
            # 雪原 W1~W6（含 W5/W6 周六）或老剧本 W1~W4 周六：保护明天周日的 #82/30052 底仓
            need_120_protect = 60 if gasha_disc else 120
        else:
            # 老剧本 W5 周六（仅含野上时未耗尽）：R35 周日周末不出 #82，仅需为 W6 周五(R40) 留足扣周一 +70 金后的 50 金
            need_120_protect = 50
    chain_budget = max(0, int(rem_gold) - need_120_protect)
    step_cost = max(30, int(round(float(gasha_profile.get("avg_blind_cost", 85.0)) * (0.5 if gasha_disc else 1.0))))
    if chain_budget < step_cost:
        return 0.0, 0.0

    # 连抽第 2~6 颗严格使用 chain_stat_mult（不含野上仅限首轮的 +0.25 增强），消除野上日连抽虚高
    stat_mult = float(gasha_profile.get("chain_stat_mult", gasha_profile.get("stat_mult", 1.0)))
    # 单颗连抽盲抽期望毛收益：按扭蛋池非笔记均态 66 EV × (1 + 0.85*(stat_mult-1)) 保守估价
    eff_mult = 1.0 + (stat_mult - 1.0) * 0.85
    blind_single_ev = round(66.0 * eff_mult, 1)

    # 野上平日（is_weekday_nogami）零套利校正：
    # 若手头资金 <= 满弹药基准（羽濑川 360 金），这些金币留到本周末（周六/周日）同样能打满 1 次羽濑川连抽！
    # 因此野上平日提前花掉基准以内资金的真实净增量，仅在于『野上 1★/2★ 额外出行日专属倍率差 + 提前变现/解放 1 格周末打工』，
    # 而不能把普通周末本来也能拿到的连抽利润重复算成今天的净超额 EV（彻底消除 360 金烂池虚高碾压强训练的套利缺口）。
    gold_bench = int(gasha_profile.get("gold_benchmark", 360) or 360)
    normal_c_mult = float(gasha_profile.get("normal_chain_stat_mult", stat_mult))
    normal_blind_ev = 66.0 * (1.0 + (normal_c_mult - 1.0) * 0.85)
    # 留到本周末连抽的折现机会成本（保留 0.78 折算：含周末 1 格进场机会与提前兑现收益）
    weekend_chain_floor_step = round(0.78 * normal_blind_ev, 1) if is_weekday_nogami else 0.0

    exp_gross_ev = 0.0
    exp_cost = 0.0
    cur_rem = int(rem_gold)
    avail = chain_budget
    for p_k in chain_probs:
        if p_k <= 0.0 or avail < step_cost:
            break
        if keep_gold_fn is not None:
            kg_diff = keep_gold_fn(cur_rem, note_egg_bought=note_egg_done_eff) - keep_gold_fn(
                cur_rem - step_cost, note_egg_bought=note_egg_done_eff
            )
        else:
            kg_diff = calc_keep_gold_ev(cur_rem, state, strategy=strategy) - calc_keep_gold_ev(
                cur_rem - step_cost, state, strategy=strategy
            )
        eff_step_ev = blind_single_ev
        if is_weekday_nogami and cur_rem <= gold_bench + 15 and weekend_chain_floor_step > kg_diff:
            # 基准线以内资金：将『本可在周末同样拿到的普通连抽折现底价』从今天毛收益中扣除至与 kg_diff 对齐，
            # 保证最终 net_ev = (eff_step_ev - kg_diff) 严格等于 (blind_single_ev - weekend_chain_floor_step)
            eff_step_ev = round(blind_single_ev - (weekend_chain_floor_step - kg_diff), 1)
        if eff_step_ev - kg_diff > 0.0:
            exp_gross_ev += p_k * eff_step_ev
            exp_cost += p_k * step_cost
            cur_rem -= step_cost
            avail -= step_cost
        else:
            break
    return round(exp_gross_ev, 1), round(exp_cost, 1)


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

    lineup_set = set(tm_cids)
    if main_cid:
        lineup_set.add(main_cid)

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
        pm = _calc_train_cap_proximity_mult(cur_v, max_v, cap_start, rem_trains_eff)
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
        return int(char_talents.get(cid, {}).get(tid, default))

    def _has_hk(cid: int, hk_idx: int) -> bool:
        tmap = char_talents.get(cid, {})
        # 5位 ID (如 10461, 10462) 为星级心结
        return tmap.get(cid * 10 + hk_idx, 0) > 0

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
        ps_thresh = _MOCHIZUKI_PS_THRESH_BY_LV[lv_1012]
        per_person_bonus += 0.03 + (0.05 if ps >= ps_thresh else 0.0)
    if 1009 in lineup_set:
        lv_1009 = max(1, min(7, int(_get_talent_lv(1009, 100901, 5))))
        ps_thresh_1009 = _CLARICE_PS_THRESH_BY_LV[lv_1009]
        if ps >= ps_thresh_1009:
            per_person_bonus += 0.04
    if 1013 in lineup_set and (state.get("weekend_train") or state.get("round_type") == 2) and _has_hk(1013, 2):
        # 百目鬼 ★2 心结：在周六加训中，全部表情属性加成额外 +5%（★1/★2 的固定加点已包含在面板基础值中）
        per_person_bonus += 0.05

    base_emoji_bonus = eff_total_people * per_person_bonus + extra_pull_bonus_pct

    # 『全部表情一致』(Bingo)：主控 + 至少 1 名同伴（队友或经理，总人数 >= 2）即可触发全员同表情共鸣
    if head_cnt == 1:
        base_align_prob = 0.31
    elif head_cnt == 2:
        base_align_prob = 0.29
    else:
        base_align_prob = 0.42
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


def _interp_equip_comp_mult(maxed_cnt: float) -> float:
    """多满彩可暴击器材并发竞争系数（支持浮点平滑插值：0/1/2/3/4 张 -> 1.00/0.86/0.74/0.64/0.55）。"""
    m_f = max(0.0, float(maxed_cnt or 0.0))
    pts = ((0.0, 1.00), (1.0, 0.86), (2.0, 0.74), (3.0, 0.64), (4.0, 0.55))
    if m_f <= 0.0:
        return 1.00
    for i in range(len(pts) - 1):
        x0, y0 = pts[i]
        x1, y1 = pts[i + 1]
        if m_f <= x1:
            return y0 + (y1 - y0) * (m_f - x0) / (x1 - x0)
    return max(0.45, 0.55 - 0.06 * (m_f - 4.0))


def _equip_harvest_phase_weight(rem: int, s: int) -> float:
    """
    415 训实机反事实分阶段底数权重（s=0 为下一训，s=rem-1 为末训）：
    - 距结局 >18 训（W1~W2 Lv1~2 薄底数阶段，实测彩爆面板增量仅中期的 ~55%）：0.62；
    - 距结局 13~18 训：平滑过渡至 1.00；
    - 距结局 7~13 训（W3~W4 中期/海滩 Lv5 黄金收割窗）：1.00；
    - 距结局 <7 训（W5~W7 高设施 + 6/9 爆增益）：1.12。
    """
    turns_left = rem - 1 - s
    if turns_left > 18:
        return 0.62
    if turns_left > 13:
        return 0.62 + 0.38 * (18.0 - turns_left) / 5.0
    if turns_left >= 7:
        return 1.00
    return 1.12


_EXP_HARVEST_TURNS_CACHE: dict[tuple[int, int, float, float], float] = {}


def _exp_harvest_turns_int_cached(rem: int, n: int, q: float, turn_disc: float) -> float:
    """带分阶段底数权重与可选时间折现的期望加权可收割回合数（纯字典缓存，零额外 stdlib 依赖与零精度损失）。"""
    ck = (rem, n, q, turn_disc)
    cached = _EXP_HARVEST_TURNS_CACHE.get(ck)
    if cached is not None:
        return cached
    if n <= 0:
        tot = sum(_equip_harvest_phase_weight(rem, s) * (turn_disc ** s) for s in range(rem))
    elif n > rem:
        tot = 0.0
    else:
        dp = [0.0] * (n + 1)
        dp[0] = 1.0
        tot = 0.0
        one_minus_q = 1.0 - q
        for s in range(rem):
            tot += dp[n] * _equip_harvest_phase_weight(rem, s) * (turn_disc ** s)
            if s + 1 < rem:
                dp[n] = dp[n] + dp[n - 1] * q
                for j in range(n - 1, 0, -1):
                    dp[j] = dp[j] * one_minus_q + dp[j - 1] * q
                dp[0] = dp[0] * one_minus_q
    if len(_EXP_HARVEST_TURNS_CACHE) >= 2048:
        _EXP_HARVEST_TURNS_CACHE.clear()
    _EXP_HARVEST_TURNS_CACHE[ck] = tot
    return tot


def calc_equip_trammel_option_ev(
    cur_t: int,
    step_tram: int,
    rem_after: int,
    w: dict,
    already_maxed_crit_cnt: float = 0.0,
    *,
    fractional_step: bool = False,
    discrete_train_step: int = 0,
) -> dict:
    """
    可暴击器材「本次合训 +13(+20) 熟练度」或「商店/扭蛋 +gain 熟练度」的彩圈/金圈期权价值（v0.14.2 实机校准）：
    - 依据 415 训实机反事实统计 × 6,000 局配对蒙特卡洛标定：
      * 未满卡自然点击率 q=0.24，满彩单卡有效彩爆收割率 p=0.13（仅计站对擅长位且实际中选的净超额，非任意白圈合训率）；
      * 金爆(70~99熟)已拿走彩爆 ~62% 净收益（Δ_rb=56.0 / Δ_gd=35.0），彻底消除 70→100 冲线暴走与 W3 倒挂；
      * 叠加前/中/后期底数阶段权重（0.62→1.00→1.12）与平滑多满彩竞争递减（1.00/0.86/0.74/0.64/0.55）；
    - fractional_step=True 供商店/扭蛋非 13 整数倍熟练度道具估价；
      当同时指定 discrete_train_step=13（已知实时熟练度逐卡实算）时，以真实每训 +13 离散台阶为主值，
      未跨台阶空转部分仅保留 15% 未来凑整垫步残值，杜绝白板 +5 器材手册在零省训局面虚高。
    """
    q = min(0.95, max(0.05, float(w.get("equip_card_click_rate", 0.24))))
    p = float(w.get("equip_rainbow_harvest_prob", 0.13))
    delta_rb = float(w.get("equip_rainbow_realized_delta", 56.0))
    delta_gd = float(w.get("equip_gold_realized_delta", 35.0))
    turn_disc = min(1.0, max(0.80, float(w.get("equip_option_turn_discount", 1.0))))
    step = max(1, int(step_tram))
    rem = max(0, int(rem_after))
    cur = int(cur_t)
    if rem <= 0 or cur >= 100:
        return {"ev": 0.0, "rb_ev": 0.0, "gd_ev": 0.0, "n_after": 0, "saved_clicks": 0, "grad": False}

    comp_mult = _interp_equip_comp_mult(already_maxed_crit_cnt)

    def _exp_harvest_turns_int(n: int) -> float:
        return _exp_harvest_turns_int_cached(rem, n, q, turn_disc)

    def _exp_harvest_turns_frac(n_f: float) -> float:
        if n_f <= 0.0:
            return _exp_harvest_turns_int(0)
        lo = int(n_f)
        frac = n_f - lo
        if frac <= 1e-9:
            return _exp_harvest_turns_int(lo)
        return (1.0 - frac) * _exp_harvest_turns_int(lo) + frac * _exp_harvest_turns_int(lo + 1)

    def _n_need(threshold: int, base: int, unit: int = step) -> int:
        return -(-max(0, threshold - base) // max(1, int(unit)))

    def _value_frac(base: int, unit_f: float = 13.0) -> tuple[float, float]:
        n100_f = 0.0 if base >= 100 else max(0.0, (100.0 - base) / unit_f)
        n70_f = 0.0 if base >= 70 else max(0.0, (70.0 - base) / unit_f)
        h100 = _exp_harvest_turns_frac(n100_f)
        h70 = _exp_harvest_turns_frac(n70_f)
        return p * delta_rb * comp_mult * h100, p * delta_gd * comp_mult * max(0.0, h70 - h100)

    def _value_disc(base: int, unit: int) -> tuple[float, float]:
        h100 = _exp_harvest_turns_int(_n_need(100, base, unit))
        h70 = _exp_harvest_turns_int(_n_need(70, base, unit))
        return p * delta_rb * comp_mult * h100, p * delta_gd * comp_mult * max(0.0, h70 - h100)

    next_t = min(100, cur + step)
    if fractional_step and int(discrete_train_step or 0) > 0:
        d_unit = int(discrete_train_step)
        rb_w_d, gd_w_d = _value_disc(next_t, d_unit)
        rb_0_d, gd_0_d = _value_disc(cur, d_unit)
        rb_d = max(0.0, rb_w_d - rb_0_d)
        gd_d = gd_w_d - gd_0_d
        ev_disc = max(0.0, rb_d + gd_d)

        rb_w_f, gd_w_f = _value_frac(next_t, float(d_unit))
        rb_0_f, gd_0_f = _value_frac(cur, float(d_unit))
        ev_frac = max(0.0, (rb_w_f - rb_0_f) + (gd_w_f - gd_0_f))

        # 离散台阶为主，空转部分仅留 15% 未来凑整垫步残值；保持 ev == rb_ev + gd_ev 分解守恒
        bridge_w = min(0.5, max(0.0, float(w.get("equip_discrete_bridge_weight", 0.15))))
        ev_final = max(0.0, ev_disc + bridge_w * max(0.0, ev_frac - ev_disc))
        rb_ev = rb_d + bridge_w * max(0.0, (rb_w_f - rb_0_f) - rb_d)
        ev_r = round(ev_final, 1)
        rb_r = round(rb_ev, 1)
        gd_r = round(ev_r - rb_r, 1)
        saved_clicks = max(0, _n_need(100, cur, d_unit) - _n_need(100, next_t, d_unit))
        return {
            "ev": ev_r,
            "rb_ev": rb_r,
            "gd_ev": gd_r,
            "n_after": _n_need(100, next_t, d_unit),
            "saved_clicks": saved_clicks,
            "grad": cur + step >= 100,
        }

    if fractional_step:
        rb_with, gd_with = _value_frac(next_t, 13.0)
        rb_without, gd_without = _value_frac(cur, 13.0)
        saved_clicks = max(0, _n_need(100, cur, 13) - _n_need(100, next_t, 13))
    else:
        rb_with, gd_with = _value_disc(next_t, step)
        rb_without, gd_without = _value_disc(cur, step)
        saved_clicks = max(0, _n_need(100, cur, step) - _n_need(100, next_t, step))
    rb_ev = rb_with - rb_without
    gd_ev = gd_with - gd_without
    ev_r = round(max(0.0, rb_ev + gd_ev), 1)
    rb_r = round(rb_ev, 1)
    gd_r = round(ev_r - rb_r, 1)
    return {
        "ev": ev_r,
        "rb_ev": rb_r,
        "gd_ev": gd_r,
        "n_after": _n_need(100, next_t, 13 if fractional_step else step),
        "saved_clicks": saved_clicks,
        "grad": cur + step >= 100,
    }


def _resolve_effective_focus_levels(state: dict) -> dict:
    """获取当前用于海滩后复利评估的真实基础设施等级（海滩周 R22~R25 全锁 Lv5 时优先回退至 base_focus_levels）。"""
    focus_lvs = state.get("focus_levels", {}) or {}
    base_lvs = state.get("base_focus_levels", {}) or {}
    er = infer_exp_round(state)
    in_beach = (22 <= er <= 25) and not bool(state.get("weekend_train"))
    if (
        in_beach
        and focus_lvs
        and all(int(focus_lvs.get(k, 1)) == 5 for k in range(1, 7))
        and base_lvs
        and any(int(base_lvs.get(k, 1)) < 5 for k in range(1, 7))
    ):
        return base_lvs
    return focus_lvs


def build_future_train_harvest_mask(state: dict) -> list[int]:
    """
    构造「本训之后」未来每个训练回合是否吃常规设施等级差的 0/1 序列 harvest_mask：
    - 海滩合宿周 R22~R25 (实机锁全 Lv5 的 4 训，R26 周五恢复常规等级) 不产生面板差值也不推进升级计数 → 记 0
    - 其余常规平日训（含 R26 周五）及百目鬼周六加训均按常规设施等级结算 → 记 1
    """
    exp_r = infer_exp_round(state)
    has_dm = has_doumeki_in_lineup(state)

    if is_blizzard_chapter(state):
        weekday_train_rounds = list(_blizzard_weekday_rounds_for_state(state))
        sat_rounds = list(_blizzard_sat_rounds_for_state(state))
        final_wd_r = weekday_train_rounds[-1]
    else:
        weekday_train_rounds = [
            1, 2, 3, 4, 5,
            9, 10, 11, 12,
            16, 17, 18, 19,
            22, 23, 24, 25, 26,
            30, 31, 32, 33,
            37, 38, 39, 40,
            44, 46,
        ]
        sat_rounds = [6, 13, 20, 27, 34, 41, 48]
        final_wd_r = 46

    future_events: list[tuple[int, int]] = []
    for r in weekday_train_rounds:
        if r > exp_r:
            is_beach = 1 if (22 <= r <= 25) else 0
            future_events.append((r, 0 if is_beach else 1))

    if has_dm:
        future_sats = [sr for sr in sat_rounds if sr > exp_r]
        sat_equiv = 1 if (exp_r >= final_wd_r and future_sats) else int(round(len(future_sats) * 0.75))
        if sat_equiv > 0 and future_sats:
            step = len(future_sats) / sat_equiv
            picked_sats = [future_sats[min(len(future_sats) - 1, int(i * step))] for i in range(sat_equiv)]
            for sr in picked_sats:
                future_events.append((sr, 1))

    future_events.sort(key=lambda x: x[0])
    return [h for _, h in future_events]


def expected_harvest_turns_with_mask(n_clicks: int, harvest_mask: list[int], q: float) -> float:
    """
    精确计算：在未来回合序列 harvest_mask (1=常规可收割且推进升级计数, 0=海滩锁Lv5冻结回合) 中，
    当还需 n_clicks 次命中（每常规回合独立概率 q）即可达标时，达标后的期望可收割回合数。
    实机已证海滩 R22~R25 锁 Lv5 期间训练不推进常规升级计数，因此 mask==0 回合 dp 严格冻结不推进！
    无海滩掩码时与负二项分布期望 E[(M - T_n)+] 严格恒等。
    """
    m = len(harvest_mask)
    if m <= 0:
        return 0.0
    active_turns = sum(1 for h in harvest_mask if h)
    if n_clicks <= 0:
        return float(active_turns)
    if n_clicks > active_turns:
        return 0.0

    q_clamped = min(0.95, max(0.02, float(q)))
    dp = [0.0] * (n_clicks + 1)
    dp[0] = 1.0
    tot = 0.0

    for s_idx in range(m):
        if harvest_mask[s_idx]:
            tot += dp[n_clicks]
            if s_idx + 1 < m:
                dp[n_clicks] = dp[n_clicks] + dp[n_clicks - 1] * q_clamped
                for j in range(n_clicks - 1, 0, -1):
                    dp[j] = dp[j] * (1.0 - q_clamped) + dp[j - 1] * q_clamped
                dp[0] = dp[0] * (1.0 - q_clamped)

    return tot


def _facility_stat_cap_room_factor(st_id: int, state: dict, strategy: dict) -> float:
    """连续平滑防触顶系数：属性接近上限时设施升级长期收益平滑归零。"""
    props = state.get("props", {}) or {}
    prop_max = state.get("prop_max", {}) or {}
    cur_v = int(props.get(st_id, 200))
    max_v = max(1, int(prop_max.get(st_id, 1600)))
    if cur_v >= max_v:
        return 0.0
    ratio = cur_v / max_v

    focus_st, _ = get_active_focus(strategy)
    is_focus = bool(focus_st and st_id == focus_st)

    if is_focus:
        start_r, end_r = 0.88, 0.97
    else:
        start_r, end_r = 0.84, 0.96

    if ratio <= start_r:
        return 1.0
    if ratio >= end_r:
        return 0.0
    return max(0.0, (end_r - ratio) / (end_r - start_r))


def estimate_facility_click_rate(idx: int, state: dict, strategy: dict, p5_cfg: dict | None = None) -> float:
    """估计设施 idx 在未来非毕业回合中被选中的自然点击概率 q_f（贝叶斯平滑）。"""
    w = (strategy or {}).get("weights", {})
    cfg = {**DEFAULT_P5_FACILITY_WEIGHTS, **{k: w[k] for k in DEFAULT_P5_FACILITY_WEIGHTS if k in w}, **(p5_cfg or {})}

    q_base = float(cfg["facility_base_click_rate"])
    q_min = float(cfg["facility_click_rate_min"])
    q_max = float(cfg["facility_click_rate_max"])
    prior_n = float(cfg["facility_click_prior_turns"])

    train_counts = state.get("train_counts", {}) or {}
    focus_lvs = _resolve_effective_focus_levels(state)
    round_done = max(0, int(state.get("round", 1)) - 1)

    cur_cnt = int(train_counts.get(idx, 0))
    cur_lv = int(focus_lvs.get(idx, 1))
    er = infer_exp_round(state)
    in_beach = (22 <= er <= 25) and not bool(state.get("weekend_train"))
    if in_beach and all(int(focus_lvs.get(k, 1)) == 5 for k in range(1, 7)):
        est_clicks = cur_cnt
    else:
        prior_lv_clicks = sum(FACILITY_UPGRADE_STEPS.get(lv, 4) for lv in range(1, min(cur_lv, 5)))
        est_clicks = min(round_done, prior_lv_clicks + cur_cnt)

    q_est = (q_base * prior_n + est_clicks) / (prior_n + max(0, round_done))

    main_st = 100 + idx
    cap_room = _facility_stat_cap_room_factor(main_st, state, strategy)
    prop_max = state.get("prop_max", {}) or {}
    if int(prop_max.get(main_st, 1600)) >= 1950:
        q_est *= 1.12

    focus_st, focus_bonus = get_active_focus(strategy)
    if focus_st == main_st:
        q_est *= (1.0 + (focus_bonus - 1.0) * 0.45)

    q_est *= (0.45 + 0.55 * cap_room)
    return round(min(q_max, max(q_min, q_est)), 4)


def calc_facility_level_step_net_ev(
    idx: int,
    from_lv: int,
    state: dict,
    strategy: dict,
    p5_cfg: dict | None = None,
) -> float:
    """计算设施 idx 从 from_lv 升至 from_lv + 1 后，未来单次收割时的净 EV 增量 (Δ_fac_net)。"""
    if from_lv < 1 or from_lv >= 5 or idx not in FACILITY_STAT_TOPOLOGY:
        return 0.0

    w = (strategy or {}).get("weights", {})
    cfg = {**DEFAULT_P5_FACILITY_WEIGHTS, **{k: w[k] for k in DEFAULT_P5_FACILITY_WEIGHTS if k in w}, **(p5_cfg or {})}

    main_st, sub_st = FACILITY_STAT_TOPOLOGY[idx]
    stat_base_w = w.get("stat_base_value", {})
    growth_rates = state.get("growth_rates", {}) or {}
    growth_scale = float(w.get("growth_rate_synergy_scale", 0.0))
    focus_st, focus_bonus = get_active_focus(strategy)
    props_f = state.get("props", {}) or {}
    prop_max_f = state.get("prop_max", {}) or {}
    rem_fac_w = max(0, get_remaining_trains(state))

    def _eff_stat_w(st_id: int) -> float:
        bw = float(stat_base_w.get(str(st_id), 1.0))
        bw *= calc_1200_marginal_weight(st_id, props_f, prop_max_f, rem_trains=rem_fac_w)
        if focus_st and st_id == focus_st:
            bw = bw * (1.0 + (focus_bonus - 1.0) * 0.70)
        g_mult = 1.0 + (float(growth_rates.get(st_id, 0)) / 10000.0) * growth_scale
        cap_f = _facility_stat_cap_room_factor(st_id, state, strategy)
        return bw * g_mult * cap_f

    if idx == 6:
        d_main = FACILITY_MAIN_DELTA_IDX6.get(from_lv, 2.8)
        d_sub = FACILITY_SUB_DELTA_IDX6.get(from_lv, 0.8)
    else:
        d_main = FACILITY_MAIN_DELTA_NORMAL.get(from_lv, 3.0)
        d_sub = FACILITY_SUB_DELTA_NORMAL.get(from_lv, 1.0)

    bonus_mult = float(cfg["facility_harvest_bonus_mult"])
    gross_stat_ev = (d_main * _eff_stat_w(main_st) + d_sub * _eff_stat_w(sub_st)) * bonus_mult

    if idx == 6:
        heal_delta = FACILITY_PS_HEAL_DELTA_IDX6.get(from_lv, 0.0)
        ps_net_ev = heal_delta * float(cfg["facility_idx6_heal_ev_per_ps"])
    else:
        ps_delta = FACILITY_PS_COST_DELTA_NORMAL.get(from_lv, 2.2)
        dm_discount = 0.86 if has_doumeki_in_lineup(state) else 1.0
        ps_net_ev = -ps_delta * dm_discount * float(cfg["facility_stamina_opp_cost"])

    return max(0.0, gross_stat_ev + ps_net_ev)


def calc_facility_compound_option_ev(
    idx: int,
    state: dict,
    strategy: dict,
    *,
    p5_cfg: dict | None = None,
    base_focus_lv_override: int | None = None,
) -> dict:
    """
    P5 核心入口：计算本回合点击设施 idx 带来的设施等级复利边际 EV。
    与 calc_equip_trammel_option_ev 严格同构：
        EV_fac = q_f * sum_{step k} Δ_net(L+k-1 -> L+k) * [H_mask(n_k - 1) - H_mask(n_k)]
    """
    w = (strategy or {}).get("weights", {})
    cfg = {**DEFAULT_P5_FACILITY_WEIGHTS, **{k: w[k] for k in DEFAULT_P5_FACILITY_WEIGHTS if k in w}, **(p5_cfg or {})}

    if idx not in FACILITY_STAT_TOPOLOGY:
        return {"ev": 0.0, "cur_lv": 5, "rem_to_up": 0, "q_f": 0.0, "delta_net": 0.0, "delta_hits": 0.0, "rem_non_beach": 0, "tag": "", "hud_tag": "", "breakdown": []}

    er = infer_exp_round(state)
    has_dm = has_doumeki_in_lineup(state)
    focus_lvs = _resolve_effective_focus_levels(state)
    is_final_fac = (
        _blizzard_is_final_train(state, er, int(state.get("round", 1) or 1))
        if is_blizzard_chapter(state)
        else ((has_dm and er >= 48) or (not has_dm and er >= 46))
    )
    if is_final_fac:
        return {"ev": 0.0, "cur_lv": int(focus_lvs.get(idx, 1)), "rem_to_up": 0, "q_f": 0.0, "delta_net": 0.0, "delta_hits": 0.0, "rem_non_beach": 0, "tag": "", "hud_tag": "", "breakdown": []}

    # 2026-12-01 跨 9 局服务端原始日志实锤：海滩合宿全员锁 Lv5 期间（R22~R25，focus_levels 全 5 且 train_up_need 全 0），
    # 点击训练不会推进 train_counts（海滩结束 R26 后计数与海滩前完全一致），故海滩锁 Lv5 期间设施推进 EV 严格归零。
    raw_focus_lvs = state.get("focus_levels") or {}
    is_beach_lv5_locked = (
        base_focus_lv_override is None
        and 22 <= er <= 25
        and len(raw_focus_lvs) >= 6
        and all(int(v or 0) >= 5 for v in raw_focus_lvs.values())
    )
    if is_beach_lv5_locked:
        return {"ev": 0.0, "cur_lv": int(focus_lvs.get(idx, 1)), "rem_to_up": 0, "q_f": 0.0, "delta_net": 0.0, "delta_hits": 0.0, "rem_non_beach": 0, "tag": "", "hud_tag": "", "breakdown": []}

    train_counts = state.get("train_counts", {}) or {}
    train_up_need = state.get("train_up_need", {}) or {}

    cur_cnt = int(train_counts.get(idx, 0))
    raw_need_idx = int(train_up_need.get(idx, 0) or 0)
    if base_focus_lv_override is not None:
        cur_lv = int(base_focus_lv_override)
        step_need = raw_need_idx if raw_need_idx > 0 else max(1, int(FACILITY_UPGRADE_STEPS.get(cur_lv, 3)))
        rem_to_up = max(1, step_need - cur_cnt)
    elif idx in focus_lvs:
        cur_lv = int(focus_lvs[idx])
        step_need = raw_need_idx if raw_need_idx > 0 else max(1, int(FACILITY_UPGRADE_STEPS.get(cur_lv, 3)))
        rem_to_up = max(1, step_need - cur_cnt)
    else:
        step_need = raw_need_idx if raw_need_idx > 0 else 3
        cur_lv = min(5, 1 + cur_cnt // step_need)
        rem_to_up = step_need - (cur_cnt % step_need)

    harvest_mask = build_future_train_harvest_mask(state)
    rem_non_beach = int(sum(harvest_mask))

    if cur_lv >= 5 or rem_non_beach <= 0:
        return {
            "ev": 0.0,
            "cur_lv": cur_lv,
            "rem_to_up": 0,
            "q_f": 0.0,
            "delta_net": 0.0,
            "delta_hits": 0.0,
            "rem_non_beach": rem_non_beach,
            "tag": "",
            "hud_tag": "",
            "breakdown": [],
        }

    q_f = estimate_facility_click_rate(idx, state, strategy, p5_cfg=cfg)
    max_look = max(1, int(cfg["facility_max_lookahead_levels"]))

    total_ev = 0.0
    total_delta_hits = 0.0
    first_delta_net = 0.0
    breakdown = []

    cum_clicks_needed = 0
    for offset in range(min(max_look, 5 - cur_lv)):
        from_lv = cur_lv + offset
        if offset == 0:
            cum_clicks_needed = rem_to_up
        else:
            cum_clicks_needed += FACILITY_UPGRADE_STEPS.get(from_lv, 5)

        delta_net = calc_facility_level_step_net_ev(idx, from_lv, state, strategy, p5_cfg=cfg)
        if offset == 0:
            first_delta_net = delta_net
        if delta_net <= 0.0:
            continue

        h_with = expected_harvest_turns_with_mask(cum_clicks_needed - 1, harvest_mask, q_f)
        h_without = expected_harvest_turns_with_mask(cum_clicks_needed, harvest_mask, q_f)
        delta_harvest_turns = max(0.0, h_with - h_without)
        delta_hits = q_f * delta_harvest_turns
        step_ev = delta_net * delta_hits
        total_ev += step_ev
        total_delta_hits += delta_hits
        breakdown.append({
            "transition": f"Lv{from_lv}->Lv{from_lv+1}",
            "clicks_before": cum_clicks_needed,
            "clicks_after": cum_clicks_needed - 1,
            "delta_net": round(delta_net, 2),
            "delta_hits": round(delta_hits, 3),
            "ev": round(step_ev, 2),
        })

    ev_rounded = round(max(0.0, total_ev), 1)
    tag = ""
    hud_tag = ""
    if ev_rounded >= 3.0:
        if rem_to_up == 1:
            tag = f"📈差1升Lv{cur_lv+1}(+{ev_rounded:.0f})"
            hud_tag = f"差1升Lv{cur_lv+1}"
        elif ev_rounded >= 4.5:
            tag = f"🏗️设施推进({cur_cnt}/{step_need}→Lv{cur_lv+1}·+{ev_rounded:.0f})"
            hud_tag = f"推Lv{cur_lv+1}"

    return {
        "ev": ev_rounded,
        "cur_lv": cur_lv,
        "rem_to_up": rem_to_up,
        "q_f": q_f,
        "delta_net": round(first_delta_net, 2),
        "delta_hits": round(total_delta_hits, 3),
        "rem_non_beach": rem_non_beach,
        "tag": tag,
        "hud_tag": hud_tag,
        "breakdown": breakdown,
    }


def calc_shop_facility_book_p5_ev(
    iid: int,
    state: dict,
    strategy: dict,
    *,
    p5_cfg: dict | None = None,
    lv_gain_override: int | None = None,
    train_idx_override: int | None = None,
    cur_lv_override: int | None = None,
) -> dict:
    """
    商店设施直升书 I/II (+1/+2级) 与扭蛋设施升级包同口径复利估值：
    - 精确扣除海滩锁 Lv5 训（不吃常规等级）
    - 精确扣除不买书时未来自然点击升级的重叠收割时段
    - 支持 cur_lv_override 以防止同维设施书 I+II 在商店组合寻优中重复计价
    """
    meta = _get_store_item_meta(iid, state) or {}
    t_idx = int(train_idx_override if train_idx_override is not None else meta.get("train_idx", 1))
    lv_gain = int(
        lv_gain_override
        if lv_gain_override is not None
        else (meta.get("lv_gain") or (2 if (iid % 100 == 20) else 1))
    )

    focus_lvs = _resolve_effective_focus_levels(state)
    train_counts = state.get("train_counts", {}) or {}
    train_up_need = state.get("train_up_need", {}) or {}

    actual_lv = int(focus_lvs.get(t_idx, 1))
    actual_cnt = int(train_counts.get(t_idx, 0))
    raw_need_t = int(train_up_need.get(t_idx, 0) or 0)

    # 2026-12-15 实机日志实锤（希雅 ER=8 买 18020 & 佐久间 ER=17 事件直升）：
    # 设施书/事件直接升级会完整保留当前累计点击数 train_counts（不清零），仅将升级门槛切换为新等级步长。
    # 因此无论单买还是同维 I+II 叠买，均须保留真实 actual_cnt，彻底杜绝周末 DP 传 cur_lv_override=actual_lv 时误吞进度虚高 EV。
    if cur_lv_override is not None:
        cur_lv = max(1, min(5, int(cur_lv_override)))
    else:
        cur_lv = actual_lv
    cur_cnt = actual_cnt
    if cur_lv == actual_lv and raw_need_t > 0:
        step_need = raw_need_t
    else:
        step_need = max(1, int(FACILITY_UPGRADE_STEPS.get(cur_lv, 6)))
    eff_lv = max(0, min(lv_gain, 5 - cur_lv))

    harvest_mask = build_future_train_harvest_mask(state)
    rem_non_beach = int(sum(harvest_mask))
    if eff_lv <= 0 or rem_non_beach <= 0:
        return {"ev": 0.0, "eff_lv": 0, "rem_non_beach": rem_non_beach, "tag": "已满Lv5" if cur_lv >= 5 else "无剩余非海滩训"}

    q_f = estimate_facility_click_rate(t_idx, state, strategy, p5_cfg=p5_cfg)
    total_ev = 0.0
    rem_to_up_base = max(1, step_need - cur_cnt)

    def _clicks_to_reach(start_lv: int, target_lv: int, first_rem: int) -> int:
        if target_lv <= start_lv:
            return 0
        tot = first_rem
        for lv in range(start_lv + 1, target_lv):
            tot += FACILITY_UPGRADE_STEPS.get(lv, 6)
        return tot

    new_lv = cur_lv + eff_lv
    new_step_need = max(1, int(FACILITY_UPGRADE_STEPS.get(new_lv, 6)))
    new_first_rem = max(1, new_step_need - cur_cnt)

    for target_lv in range(cur_lv + 1, 6):
        delta_net = calc_facility_level_step_net_ev(t_idx, target_lv - 1, state, strategy, p5_cfg=p5_cfg)
        if delta_net <= 0.0:
            continue
        n_before = _clicks_to_reach(cur_lv, target_lv, rem_to_up_base)
        n_after = _clicks_to_reach(new_lv, target_lv, new_first_rem)
        h_before = expected_harvest_turns_with_mask(n_before, harvest_mask, q_f)
        h_after = expected_harvest_turns_with_mask(n_after, harvest_mask, q_f)
        total_ev += delta_net * q_f * max(0.0, h_after - h_before)

    return {
        "ev": round(total_ev, 1),
        "eff_lv": eff_lv,
        "q_f": q_f,
        "rem_non_beach": rem_non_beach,
        "tag": f"Lv{cur_lv}➔Lv{new_lv}(非海滩余{rem_non_beach}训)",
    }


def _score_single_training_cmd(cmd: dict, state: dict, strategy: dict, turn_ctx: dict) -> dict:
    """子评分器 1：单项训练 (1~6号) 综合评分（属性+设施复利+器材期权+队友倍率+经理充能+体力风险）。"""
    w = turn_ctx["w"]
    rc = turn_ctx["rc"]
    props = turn_ctx["props"]
    prop_max = turn_ctx["prop_max"]
    growth_rates = turn_ctx["growth_rates"]
    train_counts = turn_ctx["train_counts"]
    train_up_need = turn_ctx["train_up_need"]
    round_num = turn_ctx["round_num"]
    mgr_e = turn_ctx["mgr_e"]
    mgr_ex = turn_ctx["mgr_ex"]
    mgr_max_ex = turn_ctx["mgr_max_ex"]
    whistle_step = turn_ctx["whistle_step"]
    has_dm = turn_ctx["has_dm"]
    exp_r_top = turn_ctx["exp_r_top"]
    is_sat_train = turn_ctx["is_sat_train"]
    is_early = turn_ctx["is_early"]
    rem_turns_factor = turn_ctx["rem_turns_factor"]
    stamina_104_decay_ratio = turn_ctx["stamina_104_decay_ratio"]
    iso_106_mult = turn_ctx["iso_106_mult"]
    growth_scale = turn_ctx["growth_scale"]
    focus_st = turn_ctx["focus_st"]
    focus_bonus = turn_ctx["focus_bonus"]
    focus_cur_ratio = turn_ctx["focus_cur_ratio"]
    already_maxed_crit_cnt = turn_ctx["already_maxed_crit_cnt"]
    is_bliz = bool(turn_ctx.get("is_blizzard", False))

    idx = cmd["idx"]
    gains = cmd["gains"]
    sup_cnt = cmd["sup_count"]
    gold_cnt = cmd.get("gold_count", 0)
    rainbow_cnt = cmd["rainbow_count"]
    mate_cnt = cmd["mate_count"]
    is_mgr = False if is_bliz else cmd["is_manager"]
    has_companion_npc = bool(cmd.get("has_xiaodeng")) if is_bliz else bool(is_mgr)
    fail_rate = cmd["fail_rate"]
    ps_cost = cmd["ps"]

    score = 0.0
    reasons = []
    hud_tags = []
    lamp_trammel_ev = 0.0

    # 1. 属性收益计算（统一 calc_raw_cap_headroom 原始容量截断 + 绝对标尺 1200 终局边际权重 + 单调近顶衰减 + 六维等权底盘）
    rem_trains_stat = max(0, get_remaining_trains(state) - 1)
    stat_ev = 0.0
    real_total_gain = 0
    per_dim_train_ctx = {}
    for st_id, val in gains.items():
        is_focus_stat = bool(focus_st and st_id == focus_st)
        base_w = float((w.get("stat_base_value") or {}).get(str(st_id), 1.0))
        if is_focus_stat:
            base_w = base_w * focus_bonus
        cur_v = int(props.get(st_id, 200))
        max_v = int(prop_max.get(st_id, 1600))
        raw_room = calc_raw_cap_headroom(cur_v, max_v)
        eff_base_raw = min(int(val), raw_room)
        real_total_gain += eff_base_raw
        st_name = STAT_NAMES.get(st_id, str(st_id))
        cap_decay_start = (
            max(float(w.get("cap_proximity_decay_start_ratio", 0.92)), 0.94)
            if is_focus_stat
            else float(w.get("cap_proximity_decay_start_ratio", 0.92))
        )
        prox_mult = _calc_train_cap_proximity_mult(cur_v, max_v, cap_decay_start, rem_trains_stat)

        if raw_room <= 0:
            if st_id == 100 + idx:
                reasons.append(f"⚠️{st_name}已满(+0)")
                hud_tags.append(f"⚠️{st_name}已满")
        elif eff_base_raw < int(val):
            if st_id == 100 + idx:
                reasons.append(f"⚠️{st_name}触顶(实+{eff_base_raw})")
                hud_tags.append(f"⚠️{st_name}触顶(实+{eff_base_raw})")

        w_1200_tr = calc_1200_marginal_weight(
            st_id, props, prop_max, rem_trains_stat, raw_gain=float(eff_base_raw)
        )
        dim_base_ev = eff_base_raw * base_w * w_1200_tr * prox_mult
        stat_ev += dim_base_ev
        per_dim_train_ctx[int(st_id)] = {
            "base_raw": float(val),
            "base_eff_raw": float(eff_base_raw),
            "raw_room": float(raw_room),
            "base_w": base_w,
            "prox_mult": prox_mult,
            "base_ev": dim_base_ev,
        }

    score += stat_ev
    if real_total_gain < cmd["total_stat_gain"]:
        reasons.append(f"+{cmd['total_stat_gain']}(实+{real_total_gain})")
    else:
        reasons.append(f"+{cmd['total_stat_gain']}")

    # 1.5 P5 训练设施等级同口径复利模型（连续级内推进 + 海滩 5 训扣减 + 6 号意识免费回体优势 + 贝叶斯点击率）
    p5_fac_info = calc_facility_compound_option_ev(idx, state, strategy)
    p5_fac_ev = p5_fac_info["ev"]
    if p5_fac_ev > 0.0:
        score += p5_fac_ev
        if p5_fac_info["tag"]:
            reasons.append(p5_fac_info["tag"])
        if p5_fac_info["hud_tag"]:
            hud_tags.append(p5_fac_info["hud_tag"])

    # 2. 器材熟练度与金爆/彩爆加成（利用 card_id 与 val=0/1/2 精确区分「100熟彩爆(val=2)」「70~99熟金爆+继续涨熟(val=1)」「未满100白圈涨熟(val=0)」，并感知哨子跨 70/100 触发三选一）
    if sup_cnt > 0:
        card_tram = state.get("supactor_card_trammel", {})
        card_to_cfg = state.get("supactor_card_to_cfg", {})
        sup_tram_cfg = state.get("supactor_trammel", {})
        sup_cards = cmd.get("sup_cards")
        has_tutorial_421 = 421 in state.get("active_states", set())
        step_tram = 20 if has_tutorial_421 else 13
        whistle_milestone_bonus = 0.0
        whistle_milestone_tag = ""
        hud_whistle_tag = ""
        grad_100_cnt = 0
        # v0.8.0：可暴击器材改用彩圈/金圈期权 EV（按距 100 差几次 + 满彩后剩余可收割训数连续折算）；
        # 哨子/吱神等不可暴击器材(NON_CRIT_EQUIPMENT_IDS)不进期权，仅保留平滑人头分(+哨子里程碑)。
        rem_after_sup = max(0, get_remaining_trains(state) - 1)
        option_ev_total = 0.0
        option_cnt = 0
        noncrit_unmaxed_cnt = 0
        use_option_model = bool(sup_cards and card_tram)
        if sup_cards and card_tram:
            unmaxed_sup_cnt = 0
            maxed_non_rainbow_cnt = 0
            for sc in sup_cards:
                cid = sc["card_id"]
                cfg_id = card_to_cfg.get(cid, cid)
                cur_t = card_tram.get(cid, sup_tram_cfg.get(cfg_id, 0))
                # 仅 val >= 2 (100熟彩爆) 已满熟练度；val == 1 (70~99熟金爆) 点击后照常 +13/+20 熟练度冲 100！
                if sc["val"] >= 2:
                    continue
                if cur_t >= 100:
                    maxed_non_rainbow_cnt += 1
                else:
                    unmaxed_sup_cnt += 1
                    if _is_non_crit_equip(cfg_id, state):
                        noncrit_unmaxed_cnt += 1
                        # 统一训练端与商店/扭蛋端不可暴击器材口径（消除 11004 4.3× 分裂与 11005 吱神 0 vs +19.5 分裂）：
                        # - 11005 等无暴击/无里程碑器材：两头统一计 0.0 EV；
                        # - 11004 口哨（老剧本） / 11010 薪火之灯（雪原）：直接复用 _eval_single_card_trammel_gain_ev 统一定价！
                        if (not is_bliz) and cfg_id == 11004 and rem_after_sup > 0:
                            eff_w_step = min(step_tram, 100 - cur_t)
                            w_ev_tr, w_tag_tr = _eval_single_card_trammel_gain_ev(
                                11004,
                                cur_t,
                                eff_w_step,
                                rem_after_sup,
                                state,
                                w,
                                whistle_70_ev=10.0,
                                whistle_100_ev=12.0,
                                strategy=strategy,
                            )
                            whistle_milestone_bonus += w_ev_tr
                            if "哨➔100" in w_tag_tr and "哨➔70" in w_tag_tr:
                                whistle_milestone_tag = "🎯哨冲70+100"
                                hud_whistle_tag = "哨冲满(+110体)"
                            elif "哨➔70" in w_tag_tr:
                                whistle_milestone_tag = "🎯哨冲70"
                                hud_whistle_tag = "哨冲70(+40体)"
                            elif "哨➔100" in w_tag_tr:
                                whistle_milestone_tag = "🎯哨冲100"
                                hud_whistle_tag = "哨冲100(+70体)"
                            elif cur_t < 70:
                                whistle_milestone_tag = f"🎺哨涨熟({cur_t}➔{min(100, cur_t + step_tram)})"
                                hud_whistle_tag = "养哨子"
                            elif cur_t < 100:
                                whistle_milestone_tag = f"🎺哨冲满({cur_t}➔{min(100, cur_t + step_tram)})"
                                hud_whistle_tag = "养哨子"
                        elif is_bliz and cfg_id == BLIZZARD_LAMP_EQUIP_ID and rem_after_sup > 0:
                            eff_l_step = min(step_tram, 100 - cur_t)
                            l_ev_tr, l_tag_tr = _eval_single_card_trammel_gain_ev(
                                BLIZZARD_LAMP_EQUIP_ID,
                                cur_t,
                                eff_l_step,
                                rem_after_sup,
                                state,
                                w,
                                strategy=strategy,
                            )
                            whistle_milestone_bonus += l_ev_tr
                            lamp_trammel_ev += l_ev_tr
                            if "灯➔100" in l_tag_tr:
                                whistle_milestone_tag = "🏮灯冲100(+15材/+70体)"
                                hud_whistle_tag = "灯冲满熟"
                            elif "灯➔70" in l_tag_tr:
                                whistle_milestone_tag = "🏮灯冲70(+60体/上限+100)"
                                hud_whistle_tag = "灯冲70"
                            elif "灯➔50" in l_tag_tr:
                                whistle_milestone_tag = "🏮灯冲50(+40体/+40金)"
                                hud_whistle_tag = "灯冲50"
                            elif cur_t < 100:
                                whistle_milestone_tag = f"🏮养灯({cur_t}➔{min(100, cur_t + step_tram)})"
                                hud_whistle_tag = "养薪火之灯"
                    else:
                        opt = calc_equip_trammel_option_ev(
                            cur_t, step_tram, rem_after_sup, w,
                            already_maxed_crit_cnt=already_maxed_crit_cnt,
                        )
                        opt_ev = opt["ev"]
                        pref_st_eq = _get_equip_pref_stat(cfg_id)
                        if pref_st_eq:
                            eq_main_cap_f = _facility_stat_cap_room_factor(pref_st_eq, state, strategy)
                            eq_sub_st = FACILITY_STAT_TOPOLOGY.get(pref_st_eq - 100, (pref_st_eq, 0))[1]
                            eq_sub_cap_f = _facility_stat_cap_room_factor(eq_sub_st, state, strategy) if eq_sub_st else eq_main_cap_f
                            eq_cap_scale = eq_main_cap_f * 0.78 + eq_sub_cap_f * 0.22
                            opt_ev = round(opt_ev * eq_cap_scale, 1)
                        if focus_st and focus_cur_ratio < 0.94 and pref_st_eq == focus_st:
                            opt_ev = round(opt_ev * (1.0 + (focus_bonus - 1.0) * 0.45), 1)
                        option_ev_total += opt_ev
                        option_cnt += 1
                        if opt["grad"] and opt_ev > 0:
                            grad_100_cnt += 1
        else:
            unmaxed_sup_cnt = max(0, sup_cnt - rainbow_cnt)
            maxed_non_rainbow_cnt = 0

        is_final_train_sup = (
            _blizzard_is_final_train(state, exp_r_top, round_num)
            if is_bliz
            else ((exp_r_top >= 48) if has_dm else (exp_r_top >= 46 if exp_r_top > 0 else round_num >= 28))
        )
        if is_final_train_sup:
            # 末训后无后续训练或事件弹出窗口，涨熟练度与里程碑冲线严格归零
            unmaxed_sup_cnt = 0
            noncrit_unmaxed_cnt = 0
            option_ev_total = 0.0
            option_cnt = 0
            grad_100_cnt = 0
            whistle_milestone_bonus = 0.0
            lamp_trammel_ev = 0.0
            whistle_milestone_tag = ""
            hud_whistle_tag = ""

        # 平滑人头分（仅在尚未解析出 card_tram 时的回退分支使用）
        head_early = float(w.get("supactor_head_early", 19.5))
        head_late = float(w.get("supactor_head_mid_late", 11.0))
        rem_now_sup = get_remaining_trains(state)
        head_blend = max(0.0, min(1.0, (rem_now_sup - 10) / 12.0))
        head_w = head_late + (head_early - head_late) * head_blend
        gold_w = float(w.get("supactor_gold_bonus", 0.5))
        rainbow_w = float(w.get("supactor_rainbow_bonus", 2.0))
        if use_option_model:
            # 可暴击器材 → 期权 EV；11004 口哨 → 已由同源 _eval_single_card_trammel_gain_ev 计入 whistle_milestone_bonus；
            # 11005 吱神等其他不可暴击器材 → 0.0 EV（彻底消除训练/商店 4.3× 分裂与双计）
            trammel_score = option_ev_total
        else:
            # 日志尚未解析出器材熟练度时回退旧人头模型
            grad_bonus = grad_100_cnt * (3.5 if rem_turns_factor > 0.25 else 1.5)
            trammel_score = unmaxed_sup_cnt * head_w + grad_bonus
        all_gains_capped = bool(gains) and all(
            props.get(st_k, 200) >= prop_max.get(st_k, 1600) for st_k in gains
        )
        eff_gold_rb_bonus = 0.0 if all_gains_capped else (gold_cnt * gold_w + rainbow_cnt * rainbow_w)
        sup_score = (
            trammel_score
            + eff_gold_rb_bonus
            + whistle_milestone_bonus
        )
        score += sup_score
        sup_parts = []
        if rainbow_cnt > 0:
            sup_parts.append(f"🌈彩×{rainbow_cnt}")
        if gold_cnt > 0:
            sup_parts.append(f"✨金爆×{gold_cnt}")
        if unmaxed_sup_cnt > 0:
            opt_s = f"·养{option_ev_total:.0f}" if (use_option_model and option_cnt > 0) else ""
            if grad_100_cnt > 0:
                sup_parts.append(f"涨熟×{unmaxed_sup_cnt}(满彩×{grad_100_cnt}){opt_s}")
            else:
                sup_parts.append(f"涨熟×{unmaxed_sup_cnt}{opt_s}")
        if whistle_milestone_tag:
            sup_parts.append(whistle_milestone_tag)
        if sup_parts:
            reasons.append("+".join(sup_parts))
        if hud_whistle_tag:
            hud_tags.append(hud_whistle_tag)
        elif grad_100_cnt > 0:
            hud_tags.append(f"满彩×{grad_100_cnt}")

    # 3. 队友/经理合训加成（基于 hoopgirls.live 角色配表，结合本局 5 人阵容的主控/队友天赋等级、心结与在场同伴动态精算；
    #    日志 sc_train_result_end 实证：即使 mate_cnt == 0 仅站了经理 is_mgr == True，也 100% 触发队友训练、希雅拉人与佐久间加点！）
    mate_detail = {}
    if mate_cnt > 0 or has_companion_npc:
        mate_total_ev, mate_reason_str = calc_lineup_teammate_ev(
            state=state,
            cmd=cmd,
            stat_ev=stat_ev,
            idx=idx,
            props=props,
            prop_max=prop_max,
            growth_rates=growth_rates,
            w=w,
            out_stats=mate_detail,
            rem_trains=rem_trains_stat,
            strategy=strategy,
            per_dim_ctx=per_dim_train_ctx,
        )
        score += mate_total_ev
        reasons.append(mate_reason_str)
        if "⚠️溢" in mate_reason_str:
            hud_tags.append("⚠️倍率溢出")

    # 4. 经理在场 + 哨子同框判定(+1 / +2 / 满熟50%概率+3) + 3/6/9爆阶段性全局被动里程碑 + 溢出保留（无11爆上限，11爆后照常触发老虎机！）
    # 核心机制实证：
    # - 每次经理满 3 格触发爆气事件 (event 1212) 与免费老虎机 (slot_id=63)，max_explosive_cnt=100011 代表全场无爆发次数上限（实测12爆+照常给老虎机属性）；
    # - 满 100 熟 4 破哨子 (词条 11004154, params={"2":50}) 与经理同框时：50% 概率 +3 格、50% 概率 +2 格（期望 +2.5 格）：
    #   * 当 mgr_e == 0 时：50% 概率直爆 (0➔3🔥)，50% 概率停在 2/3 格；
    #   * 当 mgr_e == 1 时：100% 必爆，且 50% 概率余 1 格保留至下一管；
    #   * 当 mgr_e == 2 时：100% 必爆，且 50% 概率余 1 格、50% 概率余 2 格（期望余 1.5 格）。
    # - 阶段性全局被动里程碑（越早达成，后续吃满暴击增益的训练回合越多！）：
    #   * 第 3 爆：额外令随机 2 项训练设施等级直接 +1；
    #   * 第 6~7 爆：永久挂载 state_id=465（训练有金圈/彩圈时，训练主属性基础加值 +3）；
    #   * 第 9 爆：永久挂载 state_id=466（训练有金圈/彩圈时，器材陪伴加成额外 +15%）。
    if is_mgr:
        card_to_cfg = state.get("supactor_card_to_cfg", {})
        whistle_on_cmd = any(
            card_to_cfg.get(sc["card_id"], sc["card_id"]) == 11004
            for sc in (cmd.get("sup_cards") or [])
        )
        eff_mgr_step = whistle_step if whistle_on_cmd else 1
        rem_trains_now = get_remaining_trains(state)
        rem_after = max(0, rem_trains_now - 1)

        # 爆气概率：eff_mgr_step>=3 时为 50% +3 格 / 50% +2 格；eff_mgr_step==2 固定 +2 格；无哨同框固定 +1 格
        if whistle_on_cmd and eff_mgr_step >= 3:
            burst_prob = 0.5 if mgr_e == 0 else 1.0
        elif whistle_on_cmd and eff_mgr_step == 2:
            burst_prob = 1.0 if (mgr_e + 2) >= 3 else 0.0
        else:
            burst_prob = 1.0 if (mgr_e + 1) >= 3 else 0.0

        # 3爆(双设施+1) / 6爆(465 金彩圈主属+3, 经实测299%倍率≈+9.0/次) / 9爆(466 金彩圈陪伴+15%, ≈+13.5~15/次)
        # 阶段性全局被动里程碑的前中期提前解锁边际复利（2026-12-01 60,000 次蒙特卡洛 × 174 训实机校准）：
        # - 3爆前同时拥有 3/6/9 全部三个未来里程碑的提前解锁复利（约 +8.5 EV/格）
        # - 3~5爆拥有 6/9 两个未来里程碑的提前复利（约 +7.5 × rem/19 EV/格，海滩剩15训约 +5.9 EV/格）
        # - 6~8爆拥有 9 爆里程碑的提前复利（约 +5.0 × rem/19 EV/格）
        # - 9爆后全场无第 12 爆里程碑（470 仅解除次数上限），里程碑复利严格归零
        early_boom_comp = min(1.0, max(0.0, rem_after / 19.0))
        hud_ms_short = ""
        if mgr_ex < 3:
            per_bar_milestone = 8.5 * early_boom_comp
            ms_early_unit = (6.0 * early_boom_comp) if mgr_ex == 2 else 0.0
            ms_tag = "·冲3爆升设施" if (mgr_ex == 2 and burst_prob > 0 and rem_after > 0) else ""
            hud_ms_short = "·冲3爆" if ms_tag else ""
        elif mgr_ex < 6:
            per_bar_milestone = 7.5 * early_boom_comp
            ms_early_unit = (6.0 * early_boom_comp) if mgr_ex == 5 else 0.0
            ms_tag = "·冲6爆主属+3" if (mgr_ex == 5 and burst_prob > 0 and rem_after > 0) else ""
            hud_ms_short = "·冲6爆" if ms_tag else ""
        elif mgr_ex < 9:
            per_bar_milestone = 5.0 * early_boom_comp
            ms_early_unit = (5.0 * early_boom_comp) if mgr_ex == 8 else 0.0
            ms_tag = "·冲9爆暴击+15%" if (mgr_ex == 8 and burst_prob > 0 and rem_after > 0) else ""
            hud_ms_short = "·冲9爆" if ms_tag else ""
        else:
            per_bar_milestone = 0.0
            ms_early_unit = 0.0
            ms_tag = ""

        mgr_ms_scale = float(w.get("manager_milestone_scale", 1.0))
        if mgr_ms_scale != 1.0:
            per_bar_milestone *= mgr_ms_scale
            ms_early_unit *= mgr_ms_scale

        # 每格能量边际守恒势函数（2026-12-02 全局 1200 折半纠偏统一口径）：
        # - 平时训练与老虎机同步过 1200 折半，因此在统一原始属性当量尺度下，老虎机单格基准保持 28.5 EV，
        #   不再随六维过 1200 错误腰斩至 14.3 EV；仅对已触上限 (cur >= max) 的维度按未满比例折算防溢出；
        # - 前中期 (rem_after >= 5)：溢出能量 100% 保留且后续必能凑满，每 1 格价值严格恒定为 bar_ev，
        #   故 0➔1、1➔2、普通 2➔3 完全平权，仅跨 3/6/9 爆享 ms_early_unit 早鸟被动复利，同框享省回合压缩效率奖；
        # - 收官期 (rem_after < 5)：未凑满 3 格的留存散装能量面临毕业清零风险（第28训 rem_after=0 时未爆能量严格归零，2➔3 救活沉没格数兑现整管老虎机）。
        base_unit_bar_ev = float(w.get("manager_unit_bar_ev", 28.5))
        open_dim_cnt = sum(
            1 for st_k in (101, 102, 103, 104, 105, 106)
            if int(props.get(st_k, 200)) < int(prop_max.get(st_k, 1600))
        )
        # 3 选 1 机台可规避少量满顶维：保留率 = 1 - (满顶比例)^3
        capped_ratio = (6 - open_dim_cnt) / 6.0
        slot_cap_ret = max(0.0, 1.0 - (capped_ratio ** 3))
        unit_bar_ev = base_unit_bar_ev * slot_cap_ret
        if slot_cap_ret <= 0.0:
            # 六维全满顶时老虎机无法吸收任何属性，无哨保底与里程碑进度同步归零
            per_bar_milestone = 0.0
            ms_early_unit = 0.0
        elif whistle_step == 1 and not whistle_on_cmd:
            unit_bar_ev += 2.0 * slot_cap_ret  # 全卡组无哨子时单格保底微调
        bar_ev = unit_bar_ev + per_bar_milestone
        full_burst_ev = 3.0 * unit_bar_ev + 3.0 * per_bar_milestone + ms_early_unit

        def _stored_bars_potential(bars: int, rem_t: int) -> float:
            b = max(0, min(2, int(bars)))
            if b == 0 or rem_t <= 0:
                return 0.0
            if rem_t >= 5:
                return b * bar_ev
            # 末 1~4 训留存 1 格 / 2 格的毕业变现期望系数（按剩余训数内再遇经理/哨子同框凑满 3 格的概率校准）
            reten_tbl = {
                1: (0.18, 0.65),
                2: (0.42, 0.82),
                3: (0.62, 0.92),
                4: (0.78, 0.97),
            }
            r1, r2 = reten_tbl.get(rem_t, (1.0, 1.0))
            return (1.0 * r1 * bar_ev) if b == 1 else (2.0 * r2 * bar_ev)

        def _marginal_gain_for_step(step_bars: int) -> float:
            tot = mgr_e + step_bars
            base_pot = _stored_bars_potential(mgr_e, rem_after)
            if tot >= 3:
                return full_burst_ev + _stored_bars_potential(tot - 3, rem_after) - base_pot
            return _stored_bars_potential(tot, rem_after) - base_pot

        save_turn_scale = min(1.0, max(0.0, rem_after / 10.0))
        if whistle_on_cmd and eff_mgr_step >= 2:
            if eff_mgr_step >= 3:
                # 已含完整 2.5×bar_ev（含 3/6/9 爆提前复利），默认清零 sync_save_ev 消除 9 爆后 2.5 格 > 整管 3 格双计
                sync_save_ev = float(w.get("manager_sync_3bar_save_turn_bonus", 0.0)) * save_turn_scale
                mgr_w = 0.5 * _marginal_gain_for_step(2) + 0.5 * _marginal_gain_for_step(3) + sync_save_ev
                if mgr_e == 0:
                    reasons.append(f"🎺👩‍💼同框+2~3(50%🔥爆|0➔2~3){ms_tag}")
                    hud_tags.append(f"同框50%爆{hud_ms_short}")
                elif mgr_e == 1:
                    reasons.append(f"🎺👩‍💼同框+2~3🔥必爆!(50%余1){ms_tag}")
                    hud_tags.append(f"同框必爆{hud_ms_short}")
                else:
                    reasons.append(f"🎺👩‍💼同框+2~3🔥必爆!(余1~2){ms_tag}")
                    hud_tags.append(f"同框必爆{hud_ms_short}")
            else:
                sync_save_ev = float(w.get("manager_sync_2bar_save_turn_bonus", 0.0)) * save_turn_scale
                mgr_w = _marginal_gain_for_step(2) + sync_save_ev
                if (mgr_e + 2) >= 3:
                    ov = (mgr_e + 2) - 3
                    ov_s = f"(余{ov})" if ov > 0 else ""
                    reasons.append(f"🎺👩‍💼同框+2🔥必爆!{ov_s}{ms_tag}")
                    hud_tags.append(f"同框必爆{hud_ms_short}")
                else:
                    reasons.append(f"🎺👩‍💼同框{mgr_e}➔{mgr_e + 2}/3{ms_tag}")
                    hud_tags.append("同框充能")
            score += mgr_w
        else:
            mgr_w = _marginal_gain_for_step(1)
            if mgr_e + 1 >= 3:
                tag_p = "👩‍💼无哨" if whistle_step >= 2 else "👩‍💼"
                reasons.append(f"{tag_p}2➔3🔥爆(+1格{ms_tag})")
                if ms_tag or rem_after <= 4:
                    hud_tags.append(f"满格爆气{hud_ms_short}")
            else:
                next_e = mgr_e + 1
                if whistle_step >= 2:
                    reasons.append(f"👩‍💼无哨{mgr_e}➔{next_e}/3")
                else:
                    reasons.append(f"👩‍💼{mgr_e}➔{next_e}/3")
            score += mgr_w

    # 4B. 雪原越冬合训专属：温度三档挽损 + 暴风雪双门槛冲刺 + 营地建筑平铺材料 EV（严格与 ch5 物理隔离）
    blizzard_detail: Optional[dict] = None
    bldg_immediate_ups: list[tuple[int, int]] = []
    if is_bliz:
        temp_res = calc_blizzard_temperature_ev(cmd, state, strategy, is_sat_train=is_sat_train)
        bldg_res = calc_blizzard_building_material_ev(cmd, state, strategy, is_sat_train=is_sat_train)
        bldg_immediate_ups = list(bldg_res.get("immediate_ups") or [])
        score += float(temp_res["ev"]) + float(bldg_res["ev"])
        reasons.extend(temp_res["reasons"])
        reasons.extend(bldg_res["reasons"])
        for t_tag in temp_res["hud_tags"] + bldg_res["hud_tags"]:
            if t_tag and t_tag not in hud_tags:
                hud_tags.append(t_tag)
        blizzard_detail = {
            "temp_ev": float(temp_res["ev"]),
            "building_ev": float(bldg_res["ev"]),
            "lamp_ev": round(lamp_trammel_ev, 1),
            "preview_temperature": int(temp_res["delta_t"]),
            "can_reach_great": bool(temp_res["can_reach_great"]),
        }

    # 5. 体力消耗与失败率惩罚（结合全局精力边际标尺、角色59体力被动门槛保护、6号意识满体防溢出与高上限神局博弈模型）
    pre_ps_score = score
    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r_now = sched_ctx.get("exp_round", 1)
    # 雪原营舍 Lv.3 周五晚进周六前自动回 +20 体：
    # - fri_camp_heal_existing：已解锁营舍 Lv.3 时对周五所有训练/休息同步平移 V_ps 起终点（严格 Telescoping 零双计）；
    # - fri_camp_heal_sat：已解锁 Lv.3 或本训直接升至 Lv.3 时，同步抵扣周六加训低体风险与保打工精力线。
    fri_camp_heal_existing = (
        int(sched_ctx.get("friday_night_camp_heal", 0) or 0)
        if (is_bliz and not is_sat_train)
        else 0
    )
    fri_camp_heal_sat = (
        _blizzard_camp_lv3_fri_heal(state, exp_r=exp_r_now, immediate_ups=bldg_immediate_ups)
        if (is_bliz and not is_sat_train)
        else 0
    )
    cur_ps = state.get("ps", 130)
    bliz_cid_tr = int(state.get("chapter_cfg_id", 5) or 5) if is_bliz else 5
    is_last_train = (
        _blizzard_is_final_train(state, exp_r_now, round_num)
        if is_bliz
        else ((exp_r_now >= 48) if has_dm else (exp_r_now >= 46 if exp_r_now > 0 else round_num >= 28))
    )
    _fri_set_dm = (5, 12, 19, 26, 33, 40) if (is_bliz and bliz_cid_tr == 7) else (5, 12, 19, 26, 33, 40, 46)
    is_fri_before_sat_dm = (not is_sat_train) and has_dm and (exp_r_now in _fri_set_dm)
    is_week_last_train = True if is_sat_train else (
        ((exp_r_now == 40) if (is_bliz and bliz_cid_tr == 7) else (exp_r_now == 46))
        if has_dm
        else (exp_r_now in _fri_set_dm)
    )
    ps_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    lineup_ps_thresh = ps_passive_info["thresh"]
    thresh_label = ps_passive_info["label"]
    passive_turn_loss = ps_passive_info["turn_loss_ev"]
    ps_cap_tr = get_ps_max(state)
    safe_pots_avail = [
        it for it in state.get("store_items", [])
        if is_store_item_buyable(it)
        and state.get("gold", 0) >= it["price"]
        and (
            (
                (lambda m: bool(m and m.get("cat") == "stamina" and not m.get("is_gamble", False)))(
                    _get_store_item_meta(it["id"], state)
                )
            )
            if is_bliz
            else it["id"] in (1001, 1002, 1003, 1201, 1202, 1141, 1142)
        )
    ]
    ps_after_turn = cur_ps
    if ps_cost < 0:
        ps_after_cost = max(0, cur_ps + ps_cost)
        ps_after_turn = ps_after_cost
        score += calc_stamina_potential_delta(
            min(ps_cap_tr, cur_ps + fri_camp_heal_existing),
            min(ps_cap_tr, ps_after_cost + fri_camp_heal_existing),
            state,
            sched_ctx=sched_ctx,
            is_weekend=is_sat_train,
            strategy=strategy,
        )
        if is_sat_train:
            reasons.append(f"省体{ps_cost}")
        # 若本训扣体后会导致下一训跌破望月透(55~65体)/克拉丽丝的精力被动门槛，按真实合训倍率计入下训断档损失
        # （周五含百目鬼时次日为周末可选外出/买药，由下方周六加训风险统一刻画，避免与 V_ps 低体溢价三层叠扣）
        next_ps_est = cur_ps + ps_cost + next_heal
        has_safe_pot = bool(safe_pots_avail)
        if (
            lineup_ps_thresh > 0
            and not is_week_last_train
            and not is_fri_before_sat_dm
            and cur_ps >= lineup_ps_thresh
            and next_ps_est < lineup_ps_thresh
        ):
            raw_drop_pen = passive_turn_loss * 0.85
            if has_safe_pot:
                cheapest_p = min(safe_pots_avail, key=lambda it: it["price"])
                g_now_p = float(state.get("gold", 0) or 0)
                pot_opp = max(
                    6.0,
                    calc_keep_gold_ev(g_now_p, state, strategy=strategy)
                    - calc_keep_gold_ev(max(0.0, g_now_p - cheapest_p["price"]), state, strategy=strategy),
                )
                drop_pen = min(raw_drop_pen, pot_opp * 0.65)
            else:
                drop_pen = raw_drop_pen
            score -= drop_pen
            reasons.append(f"下训破{thresh_label}(-{drop_pen:.0f})")
            if not has_safe_pot:
                hud_tags.append(f"破{lineup_ps_thresh}体被动")
    elif ps_cost > 0:
        # 6号·意识训练：与 1~5 号扣体、平时休息、周末 DP 严格共享同一凹势函数 calc_stamina_potential_delta，
        # 自动感知 ps_max=140 破限与 W6/R44/R46 封顶，彻底删除旧 cur_ps>=118 (-16)/-10/+6 硬台阶
        eff_heal = min(ps_cost, max(0, ps_cap_tr - cur_ps))
        ps_after_heal = min(ps_cap_tr, cur_ps + ps_cost)
        ps_after_turn = ps_after_heal
        score += calc_stamina_potential_delta(
            min(ps_cap_tr, cur_ps + fri_camp_heal_existing),
            min(ps_cap_tr, ps_after_heal + fri_camp_heal_existing),
            state,
            sched_ctx=sched_ctx,
            is_weekend=is_sat_train,
            strategy=strategy,
        )
        if (
            not is_last_train
            and not is_sat_train
            and lineup_ps_thresh > 0
            and cur_ps < lineup_ps_thresh <= ps_after_heal
            and next_heal == 0
            and not is_week_last_train
        ):
            heal_passive_bonus = round(max(11.0, passive_turn_loss * 0.75), 1)
            score += heal_passive_bonus
            reasons.append(f"回{thresh_label}(+{heal_passive_bonus:.0f})")
            hud_tags.append(f"回{lineup_ps_thresh}体保被动")
        if eff_heal < ps_cost:
            reasons.append(f"回体+{ps_cost}(实+{eff_heal})")
            hud_tags.append(f"实回+{eff_heal}体")
        else:
            reasons.append(f"回体+{ps_cost}")

    # 百目鬼周六加训前瞻（统一覆盖 1~6 号全部训练，含低体点 6号·意识后次日仍 <49 体的情形）：
    # - 实机 19 组低体周六加训样本证实：周六加训耗体 -80%(-4~-6体)，49+体基本 0% 失败，43~48体均值仅 ~7% 失败；
    #   放弃周六加训改外出/6号意识的净机会成本约为 ~160 EV（非归零 280 EV）。
    # - 豁免 1：2★ 百目鬼在常规周 (exp_r_now < 46) 可周六休整/周日加训，不损失百目鬼加训日（R46→R48 决赛周无周日，仍需防炸）；
    # - 豁免 2：当前已挂载多日神之庇佑 (state_id=205) 且剩余回合 >= 2，明日周六加训仍锁 0% 失败；
    # - 豁免 3（雪原营舍 Lv.3）：周五训后进周六前自动回 +20 体（含本训当场升至 Lv.3），计入 sat_ps_est 防虚报低体险；
    # - 封顶：若商店此刻有买得起的稳定精力药或神之庇佑 (1131/1132/1133)，风险封顶为对应金币机会成本。
    sat_ps_est = min(ps_cap_tr, ps_after_turn + next_heal + fri_camp_heal_sat)
    can_defer_dm_to_sun = has_doumeki_star2(state) and (exp_r_now < 46)
    has_sat_zero_fail_shield = (
        205 in (state.get("active_states") or ())
        and int((state.get("state_rounds") or {}).get(205, 0) or 0) >= 2
    )
    sat_risk_applied = 0.0
    if (
        is_fri_before_sat_dm
        and not can_defer_dm_to_sun
        and not has_sat_zero_fail_shield
        and sat_ps_est < 49
    ):
        if sat_ps_est <= 25:
            sat_fail_p = 0.55
        elif sat_ps_est <= 35:
            sat_fail_p = 0.35
        elif sat_ps_est <= 42:
            sat_fail_p = 0.18
        else:
            sat_fail_p = 0.07
        sat_risk_ev = min(95.0, 160.0 * sat_fail_p)
        safe_shields_avail = [
            it for it in state.get("store_items", [])
            if is_store_item_buyable(it)
            and state.get("gold", 0) >= it["price"]
            and (
                (
                    (lambda m: bool(m and m.get("cat") == "buff" and m.get("subcat") == "zero_fail"))(
                        _get_store_item_meta(it["id"], state)
                    )
                )
                if is_bliz
                else it["id"] in (1131, 1132, 1133)
            )
        ]
        sat_mitigators = safe_pots_avail + safe_shields_avail
        if sat_mitigators:
            cheapest_mit = min(sat_mitigators, key=lambda it: it["price"])
            g_now = float(state.get("gold", 0) or 0)
            mit_opp = max(
                8.0,
                calc_keep_gold_ev(g_now, state, strategy=strategy)
                - calc_keep_gold_ev(max(0.0, g_now - cheapest_mit["price"]), state, strategy=strategy),
            )
            sat_risk_ev = min(sat_risk_ev, mit_opp)
        if sat_risk_ev >= 8.0:
            score -= sat_risk_ev
            sat_risk_applied = round(sat_risk_ev, 1)
            reasons.append(f"周六加训低体风险-{sat_risk_ev:.0f}")
            if sat_risk_ev >= 45.0:
                hud_tags.append(f"周六险-{sat_risk_ev:.0f}")

    # 周五「保周末打工精力」前瞻（紧接百目鬼周六加训前瞻之后；默认 training_flow friday_work_ps_floor=0 零漂移）：
    # 仅在非百目鬼、非周六、常规周五(W1~W5)且策略配置了 friday_work_ps_floor > 0 时启用（扭蛋流仅在金币 < 260 缺弹药时启用）。
    fri_floor = int(w.get("friday_work_ps_floor", 0) or 0)
    if (
        fri_floor > 0
        and not has_dm
        and not is_sat_train
        and exp_r_now in (5, 12, 19, 26, 33)
        and sat_ps_est < fri_floor
    ):
        arch_key_tr, _, _ = _fast_strategy_archetype(strategy)
        g_now_fp = float(state.get("gold", 0) or 0)
        if arch_key_tr != "gacha" or g_now_fp < 260.0:
            fri_work_risk = min(24.0, (fri_floor - sat_ps_est) * 0.85)
            if safe_pots_avail:
                cheapest_fp = min(safe_pots_avail, key=lambda it: it["price"])
                fp_opp = max(
                    6.0,
                    calc_keep_gold_ev(g_now_fp, state, strategy=strategy)
                    - calc_keep_gold_ev(max(0.0, g_now_fp - cheapest_fp["price"]), state, strategy=strategy),
                )
                fri_work_risk = min(fri_work_risk, fp_opp)
            if fri_work_risk > 0.0:
                score -= fri_work_risk
                reasons.append(f"保周末打工体-{fri_work_risk:.0f}")
                if fri_work_risk >= 10.0:
                    hud_tags.append(f"保打工体-{fri_work_risk:.0f}")

    raw_zero_fail_score = round(score, 1)
    non_ps_score = pre_ps_score
    if fail_rate > 0:
        # 扣体训练（ps_cost <= 0）失败时体力已付出、受损对象为毛收益 pre_ps_score（避免 score=0 非物理折点与失败退体）；
        # 回体训练（ps_cost > 0，如 6 号意识）失败时连带失去回体收益，按 score 计受损
        at_risk_score = pre_ps_score if ps_cost <= 0 else score
        score -= calc_train_fail_penalty(at_risk_score, fail_rate)
        non_ps_score -= calc_train_fail_penalty(non_ps_score, fail_rate)
        if fail_rate >= rc.get("hard_reject_fail_rate", 35) or fail_rate >= 35:
            reasons.append(f"⚠️高危失败率{fail_rate}%")
            hud_tags.append(f"⚠️高危{fail_rate}%")
        elif fail_rate > rc.get("max_acceptable_fail_rate", 15):
            is_high_roll_tag = (raw_zero_fail_score >= 165.0) and (fail_rate <= 28)
            reasons.append(f"🎲博上限失败率{fail_rate}%" if is_high_roll_tag else f"⚠️失败率{fail_rate}%")
            hud_tags.append(f"🎲博上限{fail_rate}%" if is_high_roll_tag else f"⚠️失败{fail_rate}%")
        else:
            reasons.append(f"失败率{fail_rate}%")

    p_succ_stat = max(0.0, 1.0 - min(100, max(0, int(fail_rate or 0))) / 100.0)
    est_extra_stat = float(mate_detail.get("est_extra_stat", 0.0))
    expected_bonus_pct = float(mate_detail.get("exp_bonus_pct", 100.0))
    expected_stat_gain = round((real_total_gain + est_extra_stat) * p_succ_stat, 1)

    res_cmd = {
        "idx": idx,
        "name": TRAIN_NAMES.get(idx, f"{idx}号训练"),
        "score": round(score, 1),
        "non_ps_score": round(non_ps_score, 1),
        "pre_fail_non_ps_score": round(pre_ps_score, 1),
        "raw_zero_fail_score": raw_zero_fail_score,
        "sat_risk_ev": sat_risk_applied,
        "p5_fac_ev": p5_fac_ev,
        "expected_stat_gain": expected_stat_gain,
        "expected_bonus_pct": expected_bonus_pct,
        "cmd": cmd,
        "reasons": " | ".join(reasons),
        "hud_tags": hud_tags[:4],
    }
    if is_bliz and blizzard_detail is not None:
        res_cmd["blizzard_detail"] = blizzard_detail
    return res_cmd



def _score_weekday_rest_candidate(
    state: dict,
    cmds: list,
    scored: list,
    strategy: dict,
    turn_ctx: dict,
) -> dict:
    """子评分器 2：评估『💤平时休息(退回主界面点休息)』作为第 7 个同台候选项。"""
    w = turn_ctx["w"]
    round_num = turn_ctx["round_num"]
    has_dm = turn_ctx["has_dm"]
    is_bliz = bool(turn_ctx.get("is_blizzard", False))

    ps = state.get("ps", 130)
    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    fri_camp_heal_r = int(sched_ctx.get("friday_night_camp_heal", 0) or 0) if is_bliz else 0
    exp_r_now = sched_ctx.get("exp_round", 1)
    exp_gain = int(w.get("weekday_rest_expected_ps_gain", 75))
    ps_cap_rest = get_ps_max(state)
    effective_cap = max(65, ps_cap_rest - int(next_heal * 0.75) - fri_camp_heal_r)
    eff_ps = min(exp_gain, max(0, effective_cap - ps))
    over_ps = max(0, exp_gain - eff_ps)
    bliz_cid_r = int(state.get("chapter_cfg_id", 5) or 5) if is_bliz else 5
    is_week_last_r = exp_r_now in ((5, 12, 19, 26, 33, 40) if (is_bliz and bliz_cid_r == 7) else (5, 12, 19, 26, 33, 40, 46))
    # 雪原下取消 6 号意识 0% 失败率写死（实测 ps=28 出现 13%、ps=22 出现 22%）
    high_fail_cnt = sum(1 for c in cmds if (is_bliz or c["idx"] != 6) and c["fail_rate"] >= 15)
    is_last_r = (
        _blizzard_is_final_train(state, exp_r_now, round_num)
        if is_bliz
        else ((exp_r_now >= 48) if has_dm else (exp_r_now >= 46 if exp_r_now > 0 else round_num >= 28))
    )
    if is_last_r:
        rest_score = -99.0  # 最后一训绝不休息
    else:
        # 统一使用全引擎凹势函数 calc_stamina_potential_delta（自动感知 ps_max=140、next_heal、雪原周五营舍Lv3+20体 与 R44/R46 剩余训封顶）
        rest_score = calc_stamina_potential_delta(
            min(ps_cap_rest, ps + fri_camp_heal_r),
            min(ps_cap_rest, ps + exp_gain + fri_camp_heal_r),
            state,
            sched_ctx=sched_ctx,
            is_weekend=False,
            strategy=strategy,
        )
        if ps <= 44 and next_heal == 0 and not is_week_last_r and high_fail_cnt >= 4:
            # 周中残体(<=44体，1~5号全红高危)且非本周最后一训：及时休息一次回满，防止硬点6号意识(+4体)导致次日依然无法点彩圈/同框
            rest_score += 9.0

    # 望月(1012)/克拉丽丝(1009)体力线挽救评估：
    # 仅当「当前已跌破精力线 + 商店无买得起的稳定补体药 + 下回合无免费回体 + 本周后续还有连训日」时，
    # 提前休息可挽救后续 1~2 个连训日的全队表情被动断档（若商店有药应优先买药而非浪费回合休息；若本回合是大彩圈神局则仍远胜休息）。
    rest_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    rest_ps_th = rest_passive_info["thresh"]
    rest_passive_rescue = 0.0
    if not is_last_r and rest_ps_th > 0 and ps < rest_ps_th and next_heal == 0 and not is_week_last_r:
        has_affordable_pot = find_best_stamina_potion(
            state.get("store_items", []),
            int(state.get("gold", 0) or 0),
            ps,
            ps_cap_rest,
            rest_ps_th,
            allow_gamble=False,
        ) is not None
        if not has_affordable_pot:
            day_in_wk = ((exp_r_now - 1) % 7) if exp_r_now > 0 else 1  # 0=周一,1=周二,2=周三,3=周四,4=周五
            rem_wk_trains = max(0, 4 - day_in_wk) + (1 if has_dm else 0)
            if exp_r_now >= 43:
                rem_wk_trains = 1 if exp_r_now == 44 else 0
            if rem_wk_trains >= 1:
                rest_passive_rescue = round(min(2, rem_wk_trains) * rest_passive_info["turn_loss_ev"] * 0.72, 1)
                rest_score += rest_passive_rescue

    rest_bliz_mat_ev = 0.0
    rest_bliz_mat_qty = 0
    if is_bliz and not is_last_r:
        bliz_rest_res = calc_blizzard_weekday_rest_material_ev(state, strategy)
        rest_bliz_mat_ev = float(bliz_rest_res.get("ev", 0.0) or 0.0)
        rest_bliz_mat_qty = int(bliz_rest_res.get("mat_qty", 0) or 0)
        rest_score += rest_bliz_mat_ev

    best_train = max(scored, key=lambda x: x["score"]) if scored else None
    rest_reasons = [f"⚡精力+70~80({ps}➔{min(ps_cap_rest, ps + exp_gain)})"]
    rest_hud_tags = [f"有效+{eff_ps}体" if (over_ps > 0 and ps < 85) else f"回体+{exp_gain}"]
    if rest_bliz_mat_ev >= 1.0 and rest_bliz_mat_qty > 0:
        rest_reasons.append(f"🧱随机单建材+{rest_bliz_mat_qty}(期望+{rest_bliz_mat_ev:.1f})")
        if rest_bliz_mat_ev >= 4.0:
            rest_hud_tags.append(f"随机建材+{rest_bliz_mat_qty}")
    if rest_passive_rescue > 0:
        rest_reasons.append(f"无药提前蓄力保{rest_passive_info['label']}(+{rest_passive_rescue:.0f})")
        rest_hud_tags.append(f"保{rest_passive_info['char_name']}被动")
    if next_heal > 0:
        rest_reasons.append(f"下回合有+{next_heal}体事件，无需提前休息")
        rest_hud_tags.append(f"下训有+{next_heal}体")
    elif over_ps > 0 and ps < 85:
        rest_reasons.append(f"有效+{eff_ps}体")
    if high_fail_cnt >= 3 and best_train and best_train["score"] < rest_score:
        rest_reasons.append(f"1~5号高危失败率，攒体下回合爆发优于低效{best_train['idx']}号({best_train['score']:.1f})")
        rest_hud_tags.append("攒体防炸")
    elif ps <= 55 and next_heal == 0:
        is_zero_fail_today = bool(cmds) and all(int(c.get("fail_rate", 0) or 0) == 0 for c in cmds)
        has_sat_risk_any = any("周六加训低体风险" in str(x.get("reasons") or "") for x in scored)
        if is_zero_fail_today and has_sat_risk_any:
            rest_reasons.append("本日0失败但明日周六加训低体高危，提前蓄力更赚")
            rest_hud_tags.append("保周六加训")
        elif is_zero_fail_today:
            rest_reasons.append("本日0失败但低体蓄力更赚")
            rest_hud_tags.append("蓄力更赚")
        else:
            rest_reasons.append("低体安全蓄力防炸训练")
    else:
        rest_reasons.append("当前精力充足无需休息")

    res_rest = {
        "idx": 0,
        "name": TRAIN_NAMES[0],
        "score": round(rest_score, 1),
        "expected_stat_gain": 0.0,
        "expected_bonus_pct": 0.0,
        "cmd": {"idx": 0, "gains": {}, "total_stat_gain": 0, "ps": exp_gain, "fail_rate": 0},
        "reasons": " | ".join(rest_reasons),
        "hud_tags": rest_hud_tags[:3],
    }
    if is_bliz:
        res_rest["blizzard_rest_mat_ev"] = round(rest_bliz_mat_ev, 1)
    return res_rest



def _annotate_focus_dual_track(
    scored: list,
    state: dict,
    cmds: list,
    strategy: dict,
    focus_st: Optional[int],
) -> list:
    """子评分器 3：专项特化双轨对照，透明标注总评 EV 让利与原总评 #1。"""
    if focus_st and not (isinstance(strategy, dict) and "_focus_override" in strategy):
        base_strat = dict(strategy)
        base_strat["_focus_override"] = (None, 1.0)
        base_scored = score_training_turn(state, cmds, base_strat)
        base_map = {item["idx"]: item["score"] for item in base_scored}
        for item in scored:
            b_sc = base_map.get(item["idx"], item["score"])
            item["base_score"] = b_sc
            item["focus_delta"] = round(item["score"] - b_sc, 1)
        if scored and base_scored and scored[0]["idx"] != base_scored[0]["idx"]:
            f_short = STAT_NAMES.get(focus_st, "特化")
            top_item = scored[0]
            orig_top = base_scored[0]
            base_loss = max(0.0, round(orig_top["score"] - base_map.get(top_item["idx"], 0.0), 1))
            f_tag = f"🎯{f_short}特化(评-{base_loss:.0f})" if base_loss >= 1.0 else f"🎯{f_short}优先"
            top_item["focus_promoted"] = True
            top_item["focus_base_loss"] = base_loss
            top_item["hud_tags"] = ([f_tag] + list(top_item.get("hud_tags") or []))[:4]
            top_item["reasons"] = f"{f_tag} | {top_item['reasons']}"
            for cand in scored[1:]:
                if cand["idx"] == orig_top["idx"]:
                    cand["is_orig_top"] = True
                    cand["hud_tags"] = (["原评#1"] + list(cand.get("hud_tags") or []))[:4]
                    cand["reasons"] = f"原评#1 | {cand['reasons']}"
                    break

    return scored


def score_training_turn(state: dict, cmds: list, strategy: dict):
    """
    结合赛马娘经典 EV 模型 + 篮球少女专属实证机制（按单训评分器 / 平时休息评分器 / 专项双轨标注三段拆解）：
    - 线性 Rank 水桶底盘 + 六维主副属性拓扑修正 + 角色原生成长率感知 + P5 训练设施复利
    - 器材彩圈期权去重 + 队友合训实收倍率 + 经理能量与 3/6/9 爆里程碑复利 + 体力线挽救
    """
    strategy = resolve_turn_strategy(strategy, state)
    w = strategy.get("weights") or {}
    rc = strategy.get("risk_control") or {}
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    growth_rates = state.get("growth_rates", {})
    train_counts = state.get("train_counts", {})
    train_up_need = state.get("train_up_need", {})
    round_num = state.get("round", 1)
    mgr_e = state.get("mgr_energy", 0)
    mgr_ex = state.get("mgr_explosive", 0)
    mgr_max_ex = state.get("mgr_max_explosive", 11)

    whistle_step, _ = get_whistle_step(state)
    has_dm = has_doumeki_in_lineup(state)
    is_sat_train = (state.get("round_type") == 2) or bool(state.get("weekend_train"))
    exp_r_top = infer_exp_round(state)

    is_early = (exp_r_top <= 18) if has_dm else (round_num <= 12)
    rem_turns_factor = (
        max(0.0, min(1.0, (get_remaining_trains(state) - 2) / 20.0))
        if has_dm
        else max(0.0, min(1.0, (26 - round_num) / 18.0))
    )
    stamina_104_decay_ratio = float(w.get("stamina_104_early_decay_ratio", w.get("cap_proximity_decay_start_ratio", 0.92)))
    iso_106_mult = float(w.get("isolated_106_catchup_extra_mult", 1.0))
    growth_scale = float(w.get("growth_rate_synergy_scale", 0.0))
    focus_st, focus_bonus = get_active_focus(strategy)
    focus_cur_ratio = (
        props.get(focus_st, 200) / max(1, prop_max.get(focus_st, 1600))
        if focus_st
        else 1.0
    )
    is_bliz_turn = is_blizzard_chapter(state)
    _card_tram_all = state.get("supactor_card_trammel", {}) or {}
    _card_to_cfg_all = state.get("supactor_card_to_cfg", {}) or {}
    _sup_tram_cfg_all = state.get("supactor_trammel", {}) or {}
    if _card_tram_all:
        already_maxed_crit_cnt = sum(
            1
            for cid_k, tv in _card_tram_all.items()
            if int(tv or 0) >= 100 and not _is_non_crit_equip(_card_to_cfg_all.get(cid_k, cid_k), state)
        )
    else:
        already_maxed_crit_cnt = sum(
            1
            for cfg_k, tv in _sup_tram_cfg_all.items()
            if int(tv or 0) >= 100 and not _is_non_crit_equip(int(cfg_k), state)
        )

    turn_ctx = {
        "w": w,
        "rc": rc,
        "props": props,
        "prop_max": prop_max,
        "growth_rates": growth_rates,
        "train_counts": train_counts,
        "train_up_need": train_up_need,
        "round_num": round_num,
        "mgr_e": mgr_e,
        "mgr_ex": mgr_ex,
        "mgr_max_ex": mgr_max_ex,
        "whistle_step": whistle_step,
        "has_dm": has_dm,
        "exp_r_top": exp_r_top,
        "is_sat_train": is_sat_train,
        "is_early": is_early,
        "rem_turns_factor": rem_turns_factor,
        "stamina_104_decay_ratio": stamina_104_decay_ratio,
        "iso_106_mult": iso_106_mult,
        "growth_scale": growth_scale,
        "focus_st": focus_st,
        "focus_bonus": focus_bonus,
        "focus_cur_ratio": focus_cur_ratio,
        "already_maxed_crit_cnt": already_maxed_crit_cnt,
        "is_blizzard": is_bliz_turn,
    }

    scored = [_score_single_training_cmd(cmd, state, strategy, turn_ctx) for cmd in cmds]
    if state.get("rest_status", True) and not is_sat_train:
        scored.append(_score_weekday_rest_candidate(state, cmds, scored, strategy, turn_ctx))

    scored.sort(key=lambda x: x["score"], reverse=True)
    return _annotate_focus_dual_track(scored, state, cmds, strategy, focus_st)


def _count_maxed_crit_cards(raw_map: dict, card_to_cfg: dict, state: Optional[dict] = None) -> int:
    """统计已满 100 熟的可暴击器材数量（老剧本排除 NON_CRIT_EQUIPMENT_IDS，雪原同步排除 11010 薪火之灯）。"""
    cnt = 0
    for k_id, cur_t in (raw_map or {}).items():
        cfg_k = card_to_cfg.get(k_id, k_id)
        if not _is_non_crit_equip(int(cfg_k), state) and int(cur_t or 0) >= 100:
            cnt += 1
    return cnt


def _eval_single_card_trammel_gain_ev(
    cfg_id: int,
    cur_v: int,
    eff_g: int,
    rem_turns: int,
    state: dict,
    w: dict,
    already_maxed_crit_cnt: float = 0.0,
    whistle_70_ev: float = 10.0,
    whistle_100_ev: float = 12.0,
    strategy: Optional[dict] = None,
) -> tuple[float, str]:
    """
    统一训练/商店/扭蛋单张器材熟练度增量估值（与训练期权 calc_equip_trammel_option_ev 严格同口径）：
    - 不可暴击器材 (NON_CRIT_EQUIPMENT_IDS / 雪原 11010 薪火之灯)：
      * 11004 支援口哨（老剧本）：独立判定 70/100 双里程碑跨线、4破满熟(+0.5格同框)提前收益与推线进度；
      * 11010 薪火之灯（雪原）：追踪 50/70/100 专属事件 (6101002/04/06) 与满熟 trammel=100 后小灯材料 +10➔+15 质变；
      * 其余不可暴击器材 (如 11005 吱神)：无法触发彩圈暴击，全引擎统一记 0.0 EV；
    - 可暴击器材：调用 calc_equip_trammel_option_ev(..., fractional_step=True, discrete_train_step=20 if 421 else 13)，
      同步接入防触顶缩放 (_facility_stat_cap_room_factor) 与 focus_bonus。
    """
    if eff_g <= 0 or rem_turns <= 0 or cur_v >= 100:
        return 0.0, ""
    new_v = min(100, cur_v + eff_g)
    if _is_non_crit_equip(int(cfg_id), state):
        if int(cfg_id) == BLIZZARD_LAMP_EQUIP_ID and is_blizzard_chapter(state):
            rem_ratio = max(0.0, min(1.0, rem_turns / 22.0))
            lamp = _get_blizzard_lamp_info(state)
            fired = lamp["fired_events"]
            cid_b = int(state.get("chapter_cfg_id", 7) or 7)
            has_companion = (cid_b == 6)
            ev = 0.0
            tags_l = []
            # 2026-12-25 实机平滑校准：大师 ch6 0熟即享 2★ 小灯同框率，真正吃熟练度的是 50/70/100 事件与满熟小灯 +10➔+15 材；
            # 削峰填谷将前期非跨线刀抬至 ~13.3~14.6 EV（不再仅 6.5 EV 长期弃点），温和保留跨 50/70/100 节点 (~18~25 EV)，
            # 全 8 刀总盘 ~134 EV（仍低于未满核心暴击 SSR 的 20~24 EV）；普通 ch7 保持温和原曲线。
            ev50_base = 4.8 if has_companion else 11.0
            ev70_base = 6.2 if has_companion else 15.0
            if cur_v < 50 and new_v >= 50 and 6101002 not in fired:
                ev += ev50_base * (0.45 + 0.55 * rem_ratio)
                tags_l.append("灯➔50")
            if cur_v < 70 and new_v >= 70 and 6101004 not in fired:
                ev += ev70_base * (0.45 + 0.55 * rem_ratio)
                tags_l.append("灯➔70")
            if cur_v < 100 and new_v >= 100:
                # 6101006 (+70体/+50金) + ch6 满熟后小灯同框材料 +10➔+15 质变
                ev100_base = (
                    (20.2 if (6101006 not in fired) else 10.5)
                    if has_companion
                    else (18.0 if (6101006 not in fired) else 0.0)
                )
                ev += ev100_base * (0.45 + 0.55 * rem_ratio)
                tags_l.append("灯➔100")
            below_70 = max(0, min(new_v, 70) - cur_v)
            above_70 = max(0, new_v - max(cur_v, 70))
            u_below, u_above = (1.02, 1.06) if has_companion else (0.42, 0.48)
            rem_soft = min(1.0, max(0.0, rem_turns / 3.0))
            ev += (below_70 * u_below + above_70 * u_above) * rem_ratio * rem_soft
            if has_companion and _fast_strategy_archetype(strategy)[0] == "gacha":
                ev *= 1.35
            return round(ev, 1), "+".join(tags_l)
        if int(cfg_id) == 11004 and not is_blizzard_chapter(state):
            rem_ratio = max(0.0, min(1.0, rem_turns / 20.0))
            w_effects = state.get("whistle_effects", set()) or set()
            w_break = int(state.get("whistle_break_level", 4))
            is_4break = (11004154 in w_effects) or (w_break >= 4)
            ev = 0.0
            tags_w = []
            # 独立双 if：同时跨过 70 与 100（如 50->100）时分别计入 ID70(+40体) 与 ID71(+70体/4破同框) 两段里程碑
            if cur_v < 70 and new_v >= 70 and not state.get("fired_70", False):
                ev += whistle_70_ev * (0.45 + 0.55 * rem_ratio)
                tags_w.append("哨➔70")
            if cur_v < 100 and new_v >= 100 and not state.get("fired_71", False):
                w100_base = max(whistle_100_ev, 22.0) if is_4break else whistle_100_ev
                ev += w100_base * (0.45 + 0.55 * rem_ratio)
                tags_w.append("哨➔100")
            # 按 <70 / >=70 严格分段累加进度分，消除跨 70 线反转；rem_turns∈{1,2} 线性软衰减取代硬截断
            below_70 = max(0, min(new_v, 70) - cur_v)
            above_70 = max(0, new_v - max(cur_v, 70))
            u_below, u_above = (0.52, 0.72) if is_4break else (0.42, 0.45)
            rem_soft = min(1.0, max(0.0, rem_turns / 3.0))
            ev += (below_70 * u_below + above_70 * u_above) * rem_ratio * rem_soft
            return round(ev, 1), "+".join(tags_w)
        return 0.0, ""

    step_click = 20 if 421 in (state.get("active_states") or set()) else 13
    opt = calc_equip_trammel_option_ev(
        cur_v,
        eff_g,
        rem_turns,
        w,
        already_maxed_crit_cnt=already_maxed_crit_cnt,
        fractional_step=True,
        discrete_train_step=step_click,
    )
    opt_ev = float(opt["ev"])
    if opt_ev > 0.0:
        pref_st_eq = _get_equip_pref_stat(int(cfg_id))
        if pref_st_eq:
            strat_eff = strategy or {}
            eq_main_cap_f = _facility_stat_cap_room_factor(pref_st_eq, state, strat_eff)
            eq_sub_st = FACILITY_STAT_TOPOLOGY.get(pref_st_eq - 100, (pref_st_eq, 0))[1]
            eq_sub_cap_f = _facility_stat_cap_room_factor(eq_sub_st, state, strat_eff) if eq_sub_st else eq_main_cap_f
            eq_cap_scale = eq_main_cap_f * 0.78 + eq_sub_cap_f * 0.22
            opt_ev = round(opt_ev * eq_cap_scale, 1)
            focus_st_e, focus_bonus_e = get_active_focus(strat_eff)
            if focus_st_e and pref_st_eq == focus_st_e and focus_bonus_e > 1.0:
                props_e = state.get("props") or {}
                pmax_e = state.get("prop_max") or {}
                foc_r = float(props_e.get(focus_st_e, 200)) / max(1.0, float(pmax_e.get(focus_st_e, 1600)))
                if foc_r < 0.94:
                    opt_ev = round(opt_ev * (1.0 + (focus_bonus_e - 1.0) * 0.45), 1)
    return opt_ev, ""


def _trammel_comp_increment(cfg_id: int, cur_v: int, eff_g: int, state: Optional[dict] = None) -> float:
    """单张可暴击器材在多卡并发提速（#27/#26/#100/商店手册）中对后续卡竞争计数的有效增量。"""
    if _is_non_crit_equip(int(cfg_id), state) or eff_g <= 0:
        return 0.0
    return 0.85 if (cur_v + eff_g >= 100) else min(0.55, eff_g / 50.0)


def get_teammate_stat_weight(state: dict, strategy: Optional[dict] = None) -> float:
    """
    自动区分「开荒未通关新手 (1.0)」与「稳过剧本的毕业冲分玩家 (0.0)」对『队友属性提升』的边际权重：
    - 毕业冲分玩家比赛稳胜，最终评分 final_rank 仅由主角六维 + 主角技能分决定，队友属性贡献为 0；
    - 开荒新手练度低、比赛存在翻车风险，全队属性提升有助于保通关，保留原队友微调分。
    完全基于 EDU_MODEL 实时硬件与当局进度自动判定，无需手动切开关：
      1) 当局六维总和已达当前周次稳过安全线 -> 0.0；
      2) 否则综合六维上限总和 sum(prop_max)（<=7800 为 1.0，>=9200 为 0.0）与阵容天赋等级平滑过渡。
    """
    w_strat = (strategy or {}).get("weights") or {}
    if "teammate_stat_weight" in w_strat:
        return max(0.0, min(1.0, float(w_strat["teammate_stat_weight"])))

    props = state.get("props") or {}
    prop_max = state.get("prop_max") or {}
    exp_r = infer_exp_round(state)
    week_no = min(7, (exp_r - 1) // 7 + 1)

    prop_sum = sum(int(props.get(k, 200)) for k in range(101, 107))
    safe_prop_by_week = {1: 1800, 2: 2800, 3: 4000, 4: 5400, 5: 6600, 6: 7400, 7: 7800}
    if prop_sum >= safe_prop_by_week.get(week_no, 7800):
        return 0.0

    cap_sum = sum(int(prop_max.get(k, 1600)) for k in range(101, 107))
    if cap_sum >= 9200:
        cap_w = 0.0
    elif cap_sum <= 7800:
        cap_w = 1.0
    else:
        cap_w = (9200.0 - cap_sum) / (9200.0 - 7800.0)

    talents = state.get("char_talents") or {}
    if talents and cap_sum < 9200:
        lv_vals = [
            int(lv)
            for tmap in talents.values()
            if isinstance(tmap, dict)
            for lv in tmap.values()
            if isinstance(lv, (int, float))
        ]
        if lv_vals:
            avg_lv = sum(lv_vals) / len(lv_vals)
            if avg_lv <= 2.5:
                cap_w = max(cap_w, 0.85)
            elif avg_lv <= 3.5:
                cap_w = max(cap_w, 0.45)

    return round(max(0.0, min(1.0, cap_w)), 3)


def calc_blizzard_master_teammate_insurance_ev(
    state: dict,
    *,
    source: str,
    tier_bucket: int = 1,
    strategy: Optional[dict] = None,
) -> float:
    """
    雪原大师模式（ch6）比赛队友战力保险加权（平滑克制，绝不破坏冲分上限）：
    - 老剧本 ch5 与普通 ch7 恒返回 0.0（严格零漂移）；
    - 实机验证：大师 ch6 商业街属性扭蛋 4/4 次 100% 令 4 名队友同步大涨全六维（单次合计 +468~+738 战力），
      而林中小屋普通台队友 +0、困难/特级台大幅波动；且 R45 赛 1101 全队总战力 33,731 仍存在翻车风险；
    - 依据当前回合 exp_r 对应的阶段通关安全线（R15:~16k / R29:~26k / R43:~34k / R45:~37k）
      与实测 state["team_total_rank"] 平滑衰减：一旦显著高于安全线或已过 R45 赛，权重自动归 0.0。
    """
    if not is_blizzard_chapter(state) or int(state.get("chapter_cfg_id", 7) or 7) != 6:
        return 0.0
    exp_r = infer_exp_round(state)
    if exp_r >= 46:
        return 0.0

    # 分段线性插值估算当前回合的阶段通关安全全队总战力
    if exp_r <= 15:
        safe_rank = 16000.0
    elif exp_r <= 29:
        safe_rank = 16000.0 + (26000.0 - 16000.0) * (exp_r - 15.0) / 14.0
    elif exp_r <= 43:
        safe_rank = 26000.0 + (34000.0 - 26000.0) * (exp_r - 29.0) / 14.0
    else:
        safe_rank = 34000.0 + (37000.0 - 34000.0) * min(1.0, (exp_r - 43.0) / 2.0)

    raw_team_rank = state.get("team_total_rank")
    enh_lv = _get_effective_season_enhance_total_lv(state)
    if isinstance(raw_team_rank, (int, float)) and raw_team_rank > 0:
        tr = float(raw_team_rank)
        hi_line = safe_rank + 3000.0
        lo_line = safe_rank - 1500.0
        if tr >= hi_line:
            ins_factor = 0.0
        elif tr <= lo_line:
            ins_factor = 1.0
        else:
            ins_factor = (hi_line - tr) / (hi_line - lo_line)
    else:
        # 尚未观测到 edu_team_info.rank 时的保守默认系数（满高强化树平滑衰减）
        if enh_lv is not None and enh_lv >= 400:
            ins_factor = 0.25
        elif enh_lv is not None and enh_lv >= 260:
            ins_factor = 0.55
        else:
            ins_factor = 0.85

    if ins_factor <= 0.0:
        return 0.0

    tb = max(1, min(4, int(tier_bucket or 1)))
    if source == "gasha_stat":
        base_ev = {1: 8.0, 2: 12.0, 3: 16.0, 4: 20.0}[tb]
        return round(base_ev * ins_factor, 1)
    if source == "minigame":
        if tb <= 2:
            return 0.0
        base_ev = 5.0 if tb >= 4 else 3.5
        return round(base_ev * ins_factor, 1)
    return 0.0


def _calc_early_flat_stat_scale(
    state: dict,
    strategy: Optional[dict],
    price: int,
    orig_price: int,
    st_id: int = 0,
) -> float:
    """
    保留兼容签名（live_coach / 外部门面导出）：
    按全局 1200 路径无关定理清零旧时代 W1~W3 纯单维属性 22% 折杀与双计折扣，恒返回 1.0。
    """
    return 1.0


def _iter_combinations(items: list, k: int) -> list[tuple]:
    """零外部标准库依赖的轻量组合生成器（严守 rt1 热更壳不新增 itertools 依赖，n<=6 耗时 <0.02ms）。"""
    n = len(items)
    if k <= 0 or k > n:
        return []
    out: list[tuple] = []

    def _dfs(start: int, path: list) -> None:
        if len(path) == k:
            out.append(tuple(path))
            return
        need = k - len(path)
        for idx in range(start, n - need + 1):
            path.append(items[idx])
            _dfs(idx + 1, path)
            path.pop()

    _dfs(0, [])
    return out


def calc_gashapon_dynamic_ev(
    cid: int,
    price: int,
    mates: int,
    state: dict,
    strategy: Optional[dict] = None,
    visual_override: Optional[dict] = None,
) -> tuple[float, str, int]:
    """
    基于 EDU_MODEL 实时数据与历史日志结算实证，按每颗扭蛋的具体效果计算真实有效属性当量 (EV)：
    - 1 EV = 1 点有效属性当量
    - 1 点不溢出的有效精力 = 动态边际体力价值 get_stamina_unit_ev (1.18~1.55 EV/ps)
    - 1 名驻留队友 (👥×1) = +10 点随机单属性（受 >=1200 折半影响，前期约 +11 EV，后期高维折半约 +6~8.5 EV）
    - 移除旧版虚高的固定队友战力补贴 (mate_boost)，严格以主角六维有效属性 + 前中期复利雪球上限 (High-Roll) 计分：
      * 82 (直接计算一次笔记): T0真神彩蛋 (~200~260 EV)
      * 100 / 99 (熟练度暴涨+ / 暴涨) & 25/26/27: 区分 NON_CRIT_EQUIPMENT_IDS 并对齐彩圈期权模型
      * 40~57 / 1119~1124 (设施升级包): 接入 P5 设施复利模型 calc_shop_facility_book_p5_ev()
      * 30 / 29 (器材暴击++ / +) & 33 / 32 (训练增强++ / +): 按剩余训练回合数复利计分，末期自动衰减
      * 10151 (预支300金+打工-60) & 58/59/60 (周六补助): 前期周转可用，后期/决赛前因金币饱和大幅衰减
    """
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    round_num = state.get("round", 1)
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    trammel_map = state.get("supactor_trammel", {})
    note_stat = state.get("note_stat_sum", 0)
    note_cap = state.get("note_cap_sum", 0)

    orig_cid = cid
    is_blz = is_blizzard_chapter(state)
    blz_base_id, eff_vis_ovr, is_blz_unk = _resolve_blizzard_gasha_effective_entry(orig_cid, state, visual_override)
    visual_override = eff_vis_ovr

    # 雪原未收录 30xxx 诚实保守安全网（严禁乘 PPA 放大或盲猜映射！）：
    # 全部 6 颗属性彩蛋 (30065..70)、笔记彩蛋 (30052) 与位置蛋 (30051) 均已实锤入库，
    # 未收录项多为功能/状态/耗体蛋，给不乘 PPA 的克制中性先验，防止周末大地图被假 177 EV 拉偏进商业街。
    if is_blz_unk:
        g_bucket_u, tier_ico_u, _ = _infer_blizzard_gasha_tier_bucket(price, state)
        prior_u = float(_BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET.get(g_bucket_u, 24.0))
        rem_tr_u = 0 if (int(state.get("chapter_cfg_id", 7) or 7) == 7 and infer_exp_round(state) >= 42) else get_remaining_trains(state)
        g_strat_u = strategy if isinstance(strategy, dict) and "weights" in strategy else {
            "weights": {"stat_base_value": {str(k): 1.0 for k in range(101, 107)}}
        }
        ev_dims_u = [
            calc_stat_gain_ev(k, prior_u, props, prop_max, g_strat_u, round_num=round_num, apply_1200_discount=True, rem_trains=rem_tr_u)[0]
            for k in range(101, 107)
        ]
        base_ev_u = sum(ev_dims_u) / 6.0
        open_dim_u = sum(1 for k in range(101, 107) if props.get(k, 200) < prop_max.get(k, 1600))
        mate_unit_u = round(10.0 * (open_dim_u / 6.0) + 1.0, 1)
        return round(base_ev_u + mates * mate_unit_u, 1), f"{tier_ico_u}未收录#{orig_cid}", 0

    if is_blz and blz_base_id is not None:
        cid = blz_base_id

    base_cid, upg_tier = _resolve_gasha_upgrade_tier(cid, visual_override)
    # 雪原剧本已识别扭蛋（含静态实锤 30xxx、同会话 OCR 学到的 30xxx、以及连抽 OCR 直接回填的老 ID < 20000）：
    # 全部走下方统一标准估值器保留完整惩罚/复利/设施逻辑，仅对主角属性直加增量施加雪原分档 gasha_ppa；
    # 队友附赠绝不乘 PPA，老剧本 ch5 下 apply_blz_ppa 恒为 False（严格 0.000 零漂移）。
    apply_blz_ppa = bool(is_blz and not (20000 <= int(orig_cid or 0) < 30000))
    if apply_blz_ppa:
        g_bucket_blz, tier_ico_blz, _ = _infer_blizzard_gasha_tier_bucket(
            price, state, base_cid=base_cid, g_meta=GASHAPON_CFG_NOTES.get(base_cid)
        )
        g_ppa_blz = int((state.get("gasha_ppa") or {}).get(g_bucket_blz, 0) or 0)
    else:
        g_bucket_blz, tier_ico_blz, g_ppa_blz = 1, "🔵", 0

    arch_key_gd, _, _ = _fast_strategy_archetype(strategy)
    # 2026-12-11 实机铁证（trans_id_list={112, 1112}）：增强款专注 (#1108~1112) 为「不需消耗所有精力」；
    # 2026-12-14 全 89 种和歌占星超增强图鉴实锤：
    # - 单项专注 (#108~112) 超增强：无需耗尽精力，且精力 +30（不乘 1.55 属性倍率）；
    # - 精力转换 (#1119~1124) 超增强：仍消耗所有精力（除非 OCR 明确读到免耗体），改为额外加对应属性 +40（常规增强 tier=1 保持既有行为）。
    is_no_drain_enh = bool(isinstance(visual_override, dict) and visual_override.get("no_drain_ps")) or (
        (upg_tier >= 1 and base_cid in (108, 109, 110, 111, 112))
        or (upg_tier == 1 and base_cid in (1119, 1120, 1121, 1122, 1123, 1124))
    )
    upg_stat_mult = 1.0 if is_no_drain_enh else (1.55 if upg_tier >= 2 else (1.25 if upg_tier == 1 else 1.0))
    upg_pfx = "🌟超增强·" if upg_tier >= 2 else ("✨增强·" if upg_tier == 1 else "")
    g_meta = GASHAPON_CFG_NOTES.get(base_cid)
    if isinstance(visual_override, dict) and visual_override:
        g_meta = dict(g_meta or {})
        if visual_override.get("short"):
            g_meta["short"] = str(visual_override["short"])
        if "stat" in visual_override:
            g_meta["stat"] = int(visual_override["stat"] or 0)
        if "gain" in visual_override:
            g_meta["gain"] = int(visual_override["gain"] or 0)
        if "foc_idx" in visual_override:
            fi_v = int(visual_override["foc_idx"] or 0)
            if fi_v > 0:
                g_meta["foc_idx"] = fi_v
                g_meta["foc_up"] = int(visual_override.get("foc_up", 1) or 1)
            else:
                g_meta.pop("foc_idx", None)
                g_meta.pop("foc_up", None)
        if visual_override.get("no_drain_ps") or visual_override.get("drain_all_ps") is False:
            g_meta["drain_all_ps"] = False
            g_meta["ps_gain"] = 0
        elif visual_override.get("drain_all_ps"):
            g_meta["drain_all_ps"] = True
            g_meta["ps_gain"] = -max(0, int(ps))
    raw_short = g_meta["short"] if g_meta else (
        f"🌈未知彩蛋#{cid}" if price >= 115 else ("✨金蛋" if price >= 95 else ("🟣紫蛋" if price >= 75 else "🔵蓝蛋"))
    )
    if is_no_drain_enh and "免耗体" not in raw_short:
        raw_short = raw_short.replace("⚠️耗光体·", "🔵免耗体·").replace("⚠️", "🔵免耗体·")
        raw_short = re.sub(r"\(扣\d+体\)", "", raw_short)
    short_tag = f"{upg_pfx}{raw_short}" if (upg_pfx and g_meta) else raw_short
    if is_no_drain_enh:
        if upg_tier >= 2 and base_cid in (108, 109, 110, 111, 112):
            ps_gain = int((visual_override or {}).get("extra_ps_heal") or 30)
            if "+30体" not in short_tag and f"+{ps_gain}体" not in short_tag:
                short_tag = f"{short_tag}(+{ps_gain}体)"
        else:
            ps_gain = 0
    elif g_meta and g_meta.get("drain_all_ps"):
        ps_gain = -max(0, int(ps))
    else:
        ps_gain = g_meta.get("ps_gain", 0) if g_meta else 0
    if upg_tier >= 1 and ps_gain > 0 and base_cid not in (22, 23, 24, 107, 108, 109, 110, 111, 112):
        ps_gain = int(round(ps_gain * (1.35 if upg_tier >= 2 else 1.20)))
    exp_r = infer_exp_round(state)
    is_weekday_nonfri = (int(state.get("round_type", 2) or 2) == 1) and (exp_r > 0 and exp_r % 7 not in (0, 5, 6))
    vps_is_weekend = not is_weekday_nonfri
    # 毕业末周选外出扭蛋将消耗唯一 1 动，后续训练严格为 0（ch5/ch6 R48，雪原普通 ch7 R42）
    if is_blz and int(state.get("chapter_cfg_id", 7) or 7) == 7 and exp_r >= 42:
        rem_turns = 0
    else:
        rem_turns = 0 if exp_r >= 48 else get_remaining_trains(state)
    rem_ratio = max(0.15, min(1.0, rem_turns / 24.0))
    ps_unit = get_stamina_unit_ev(state, ps_override=ps, strategy=strategy)
    week_no = min(7, (exp_r - 1) // 7 + 1)
    wk_day = state.get("weekend_day", 1) or 1
    w_strat = (strategy or {}).get("weights") or {}
    strat_stat_raw = w_strat.get("stat_base_value") or {}
    stat_base_w = {
        k: float(strat_stat_raw.get(str(k), FIXED_STAT_BASE_W.get(k, 1.0)))
        for k in range(101, 107)
    }
    g_strat = strategy if isinstance(strategy, dict) and "weights" in strategy else {
        "weights": {"stat_base_value": {str(k): v for k, v in stat_base_w.items()}}
    }
    mate_w = get_teammate_stat_weight(state, strategy)
    cid = base_cid

    def _eval_one_rec_stat_bonus(bonus_v: float) -> float:
        """计算「一项推荐属性 +bonus_v」的期望 EV（按角色推荐维度均分求期望，防过估触顶维度）。"""
        if bonus_v <= 0.0:
            return 0.0
        rec_dims = tuple(sorted(get_char_rec_stats(state)))
        dims = rec_dims if rec_dims else (101, 102, 103, 104, 105, 106)
        tot_e = 0.0
        for dk in dims:
            ev_dk, _ = calc_stat_gain_ev(
                dk, bonus_v, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
            )
            tot_e += ev_dk
        return tot_e / float(len(dims))

    def _eval_all_equip_trammel_bonus(t_add: int) -> float:
        """计算「全部器材熟练度 +t_add」的精确期望 EV（供超增强 #29/#30 附带全器材熟练度复用）。"""
        if t_add <= 0 or rem_turns <= 0:
            return 0.0
        raw_tm = trammel_map or state.get("supactor_card_trammel") or {}
        c2cfg = state.get("supactor_card_to_cfg", {})
        if raw_tm:
            maxed_c = float(_count_maxed_crit_cards(raw_tm, c2cfg))
            unmaxed_c = []
            for k_i, cur_t_i in raw_tm.items():
                cfg_i = c2cfg.get(k_i, k_i)
                cur_vi = min(100, max(0, int(cur_t_i)))
                if cur_vi < 100:
                    unmaxed_c.append((cfg_i, cur_vi, min(t_add, 100 - cur_vi)))
            if not unmaxed_c:
                return 0.0
            unmaxed_c.sort(key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]))
            ev_s = 0.0
            m_e = maxed_c
            for cfg_i, cur_vi, eff_gi in unmaxed_c:
                ev_i, _ = _eval_single_card_trammel_gain_ev(
                    cfg_i, cur_vi, eff_gi, rem_turns, state, w_strat,
                    already_maxed_crit_cnt=m_e,
                    whistle_70_ev=10.0, whistle_100_ev=12.0,
                    strategy=g_strat,
                )
                ev_s += ev_i
                m_e += _trammel_comp_increment(cfg_i, cur_vi, eff_gi)
            return ev_s
        m_e = 0.0
        ev_s = 0.0
        for _ in range(4):
            ev_s += calc_equip_trammel_option_ev(
                45, t_add, rem_turns, w_strat, already_maxed_crit_cnt=m_e, fractional_step=True
            )["ev"]
            m_e += 0.50
        return ev_s

    # 视觉 OCR 专属兜底：必定成功扭蛋（挂载 state_id=205，原版 4 天训练必定成功；和歌超增强额外训练主属性 +3）
    if (isinstance(visual_override, dict) and visual_override.get("sure_success_days")) or cid == 205:
        ss_days = max(1, min(5, int((visual_override or {}).get("sure_success_days") or 4)))
        if rem_turns <= 0 or week_no >= 7 or ps >= 75:
            base_ev = round(3.0 + 2.0 * mate_w, 1)
        elif ps >= 58:
            base_ev = round(min(14.0, ss_days * 4.5) + 2.0 * mate_w, 1)
        else:
            base_ev = round(min(28.0, ss_days * 9.0) + 2.0 * mate_w, 1)
        if upg_tier >= 2 and rem_turns > 0 and week_no < 7:
            if arch_key_gd == "gacha":
                ss_main_mult = 0.55 if is_blz else 0.85
            elif arch_key_gd == "store":
                ss_main_mult = 0.75 if is_blz else 1.25
            elif arch_key_gd == "minigame":
                ss_main_mult = 0.90 if is_blz else 1.35
            else:
                ss_main_mult = 2.85
            base_ev = round(base_ev + min(ss_days, rem_turns) * 3.0 * ss_main_mult, 1)
            short_tag = f"{short_tag}(+3主属)"
    elif cid in (100, 99):
        # 熟练度暴涨+ (100: 随机2件未满器材直满100) / 熟练度暴涨 (99: 随机1件未满器材直满100)：
        # 2026-12-01 实机日志核验：不挂载任何全训主属性+2状态！
        # 2026-12-11 Issue #27 实测补充：增强版额外多拉满 1 件（99->2件、100->3件，超增强再+1），
        # 对任意 n_picks <= len(unmaxed_cards) 按 C(k, n_picks) 无放回精确遍历竞争递减。
        base_picks = 2 if cid == 100 else 1
        upg_extra_picks = 2 if upg_tier >= 2 else (1 if upg_tier == 1 else 0)
        want_picks = base_picks + upg_extra_picks
        raw_map = trammel_map or state.get("supactor_card_trammel") or {}
        card_to_cfg = state.get("supactor_card_to_cfg", {})
        if raw_map:
            maxed_crit_cnt = float(_count_maxed_crit_cards(raw_map, card_to_cfg))
            unmaxed_cards = []
            for k_id, cur_t in raw_map.items():
                cfg_k = card_to_cfg.get(k_id, k_id)
                cur_v = min(100, max(0, int(cur_t)))
                if cur_v < 98:
                    unmaxed_cards.append((cfg_k, cur_v, 100 - cur_v))
            if not unmaxed_cards:
                short_tag = f"{short_tag}(⚠️已全满)"
                base_ev = round(3.0 * mate_w, 1)
            else:
                n_picks = min(want_picks, len(unmaxed_cards))
                if n_picks == 1:
                    evs_1 = [
                        _eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=14.0,
                            strategy=g_strat,
                        )[0]
                        for cfg_k, cur_v, eff_g in unmaxed_cards
                    ]
                    base_ev = round(sum(evs_1) / len(evs_1) + 3.0 * mate_w, 1)
                elif n_picks == 2:
                    pair_evs = []
                    k_un = len(unmaxed_cards)
                    for i_c in range(k_un):
                        for j_c in range(i_c + 1, k_un):
                            c1, v1, g1 = unmaxed_cards[i_c]
                            c2, v2, g2 = unmaxed_cards[j_c]
                            inc1 = _trammel_comp_increment(c1, v1, g1)
                            inc2 = _trammel_comp_increment(c2, v2, g2)
                            e1_a = _eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            e2_b = _eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc1,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            e2_a = _eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            e1_b = _eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc2,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            pair_evs.append(0.5 * (e1_a + e2_b + e2_a + e1_b))
                    base_ev = round(sum(pair_evs) / len(pair_evs) + 3.0 * mate_w, 1)
                else:
                    # n_picks >= 3（增强/超增强拉满 3~4 件）：精确遍历 C(k, n_picks) 组合，组合内按暴击优先+熟练降序递增竞争
                    comb_evs = []
                    for comb in _iter_combinations(unmaxed_cards, n_picks):
                        ordered_c = sorted(
                            comb,
                            key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]),
                        )
                        m_eff_c = maxed_crit_cnt
                        c_sum = 0.0
                        for ck, cv, cg in ordered_c:
                            c_sum += _eval_single_card_trammel_gain_ev(
                                ck, cv, cg, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=m_eff_c,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            m_eff_c += _trammel_comp_increment(ck, cv, cg)
                        comb_evs.append(c_sum)
                    base_ev = round(sum(comb_evs) / len(comb_evs) + 3.0 * mate_w, 1)
                if upg_extra_picks > 0:
                    short_tag = f"{short_tag}(拉满{n_picks}件)"
        else:
            # 无实时字典时按期权近似（按 want_picks 递增竞争计数）
            m_cur_99 = 0.0
            ev_acc_99 = 0.0
            for _ in range(min(5, want_picks)):
                ev_acc_99 += calc_equip_trammel_option_ev(
                    40, 60, rem_turns, w_strat, already_maxed_crit_cnt=m_cur_99, fractional_step=True
                )["ev"]
                m_cur_99 += 0.85
            base_ev = round(ev_acc_99 * 0.85 + 3.0 * mate_w, 1)
        if is_blz and arch_key_gd in ("gacha", "store", "minigame"):
            # 雪原非训练流平训少追多张彩爆、薪火之灯靠平日跟走自然满熟，熟练度蛋按流派折算防挤占核心预算
            tr_egg_scale = 0.48 if arch_key_gd == "gacha" else (0.58 if arch_key_gd == "store" else 0.65)
            base_ev = round(max(0.0, base_ev - 3.0 * mate_w) * tr_egg_scale + 3.0 * mate_w, 1)
    elif cid in (25, 26, 27):
        # 器材熟练度 (25,60金,随机1件+30) / 器材熟练度+ (26,80金,随机2件+30) / 器材熟练度++ (27,100金,全队+30)：
        # 2026-12-11 Issue #27 实测补充：随机款增强后目标数 +1（25->2件、26->3件，超增强再+1），全队款增强后增幅提升 (+45/+60)；
        # 逐卡区分 NON_CRIT_EQUIPMENT_IDS 并与 calc_equip_trammel_option_ev 对齐，多卡并发精确计入竞争递减！
        base_t_gain = int(g_meta.get("trammel_gain", g_meta.get("trammel_all", 30)))
        base_rand_n = int(g_meta.get("trammel_rand_n", 0))
        upg_extra_t = 2 if upg_tier >= 2 else (1 if upg_tier == 1 else 0)
        if base_rand_n > 0:
            t_gain = base_t_gain
            rand_n = base_rand_n + upg_extra_t
        else:
            # #27 全器材 +30：常规增强 +45 (+15)，和歌占星超增强图鉴实锤 +50 (+20)
            t_gain = base_t_gain + (20 if upg_tier >= 2 else (15 if upg_tier == 1 else 0))
            rand_n = 0
        raw_map = trammel_map or state.get("supactor_card_trammel") or {}
        card_to_cfg = state.get("supactor_card_to_cfg", {})
        if raw_map:
            maxed_crit_cnt = float(_count_maxed_crit_cards(raw_map, card_to_cfg))
            unmaxed_cards = []
            eff_total = 0
            maxed_new = 0
            whistle_tag = ""
            for k_id, cur_t in raw_map.items():
                cfg_k = card_to_cfg.get(k_id, k_id)
                cur_v = min(100, max(0, int(cur_t)))
                if cur_v >= 100:
                    continue
                eff_g = min(t_gain, 100 - cur_v)
                eff_total += eff_g
                new_v = cur_v + eff_g
                if new_v >= 100 and int(cfg_k) not in NON_CRIT_EQUIPMENT_IDS:
                    maxed_new += 1
                unmaxed_cards.append((cfg_k, cur_v, eff_g))

            if eff_total <= 0 or not unmaxed_cards:
                short_tag = f"{short_tag}(⚠️已全满)"
                base_ev = round(4.0 * mate_w, 1)
            elif rand_n > 0:
                n_eff = min(rand_n, len(unmaxed_cards))
                exp_eff_g = eff_total * (n_eff / len(unmaxed_cards))
                # 检查哨子是否在未满卡池中以生成标签
                for cfg_k, cur_v, eff_g in unmaxed_cards:
                    if int(cfg_k) == 11004:
                        _, wt = _eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=12.0,
                            strategy=g_strat,
                        )
                        if wt:
                            whistle_tag = wt
                if n_eff == 1:
                    evs_r1 = [
                        _eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=12.0,
                            strategy=g_strat,
                        )[0]
                        for cfg_k, cur_v, eff_g in unmaxed_cards
                    ]
                    ev_rand = sum(evs_r1) / len(evs_r1)
                elif n_eff == 2:
                    pair_evs = []
                    k_un = len(unmaxed_cards)
                    for i_c in range(k_un):
                        for j_c in range(i_c + 1, k_un):
                            c1, v1, g1 = unmaxed_cards[i_c]
                            c2, v2, g2 = unmaxed_cards[j_c]
                            inc1 = _trammel_comp_increment(c1, v1, g1)
                            inc2 = _trammel_comp_increment(c2, v2, g2)
                            e1_a = _eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            e2_b = _eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc1,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            e2_a = _eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            e1_b = _eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc2,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            pair_evs.append(0.5 * (e1_a + e2_b + e2_a + e1_b))
                    ev_rand = sum(pair_evs) / len(pair_evs)
                else:
                    comb_evs_r = []
                    for comb in _iter_combinations(unmaxed_cards, n_eff):
                        ordered_r = sorted(
                            comb,
                            key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]),
                        )
                        m_eff_r = maxed_crit_cnt
                        c_sum_r = 0.0
                        for ck, cv, cg in ordered_r:
                            c_sum_r += _eval_single_card_trammel_gain_ev(
                                ck, cv, cg, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=m_eff_r,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            m_eff_r += _trammel_comp_increment(ck, cv, cg)
                        comb_evs_r.append(c_sum_r)
                    ev_rand = sum(comb_evs_r) / len(comb_evs_r)
                base_ev = round(ev_rand + 3.0 * mate_w, 1)
                w_sfx = f"·{whistle_tag}?" if whistle_tag else ""
                short_tag = f"{short_tag}(期望+{exp_eff_g:.0f}熟{w_sfx})"
            else:
                # #27 全队 +30 (增强 +45/+60)：按当前熟练度降序推进，同步递增多满彩竞争计数 m_eff
                ordered = sorted(
                    unmaxed_cards,
                    key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]),
                )
                ev_sum = 0.0
                m_eff = maxed_crit_cnt
                for cfg_k, cur_v, eff_g in ordered:
                    ev_k, w_tag_k = _eval_single_card_trammel_gain_ev(
                        cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                        already_maxed_crit_cnt=m_eff,
                        whistle_70_ev=10.0, whistle_100_ev=12.0,
                        strategy=g_strat,
                    )
                    ev_sum += ev_k
                    if w_tag_k:
                        whistle_tag = w_tag_k
                    m_eff += _trammel_comp_increment(cfg_k, cur_v, eff_g)
                base_ev = round(ev_sum + 3.0 * mate_w, 1)
                w_sfx = f"·{whistle_tag}" if whistle_tag else (f"·满{maxed_new}张" if maxed_new > 0 else "")
                short_tag = f"{short_tag}(实+{eff_total}熟{w_sfx})"
        else:
            if rand_n > 0:
                m_cur = 0.0
                ev_acc = 0.0
                for _ in range(min(5, rand_n)):
                    ev_acc += calc_equip_trammel_option_ev(45, t_gain, rem_turns, w_strat, already_maxed_crit_cnt=m_cur, fractional_step=True)["ev"]
                    m_cur += 0.50
                base_ev = round(ev_acc * 0.85 + 3.0 * mate_w, 1)
            else:
                m_cur = 0.0
                ev_acc = 0.0
                for _ in range(4):
                    ev_acc += calc_equip_trammel_option_ev(45, t_gain, rem_turns, w_strat, already_maxed_crit_cnt=m_cur, fractional_step=True)["ev"]
                    m_cur += 0.50
                base_ev = round(ev_acc + 3.0 * mate_w, 1)
        if is_blz and arch_key_gd in ("gacha", "store", "minigame"):
            # 雪原非训练流平训极少吃多张可暴击器材彩爆、薪火之灯靠跟灯自然满熟，按流派压低 #25~27 熟练度蛋
            tr_egg_scale_25 = 0.48 if arch_key_gd == "gacha" else (0.58 if arch_key_gd == "store" else 0.65)
            base_ev = round(max(0.0, base_ev - 3.0 * mate_w) * tr_egg_scale_25 + 3.0 * mate_w, 1)
    elif cid == 82:
        # 120金T0真神彩蛋：直接计算一次笔记（7局实测均值 +175~300属性 / +161~240上限，上限神局核心胜负手）
        # 增强版 1082 额外 +30 零用钱（超增强 11082 估 +50 零用钱），金币增量在外层 instant_gold 中严格转移不双计
        high_roll_note_bonus = 18.0 if rem_turns >= 12 else (10.0 if rem_turns >= 5 else 4.0)
        if note_stat > 0 or note_cap > 0:
            base_ev = max(195.0, note_stat * 1.15 + note_cap * 0.22) + high_roll_note_bonus
        else:
            base_ev = 215.0 + high_roll_note_bonus
        if is_blz:
            # 雪原新剧本下笔记额外兼顾「雪原的历练/踏雪游龙」与防后期高 gPPA 爆发顶穿上限，扭蛋流下稳坐 T0 顶档
            base_ev += 55.0 if arch_key_gd == "gacha" else 25.0
        if upg_tier == 1:
            short_tag = f"{short_tag}(+30金)"
        elif upg_tier >= 2:
            short_tag = f"{short_tag}(+100金)"
    elif cid == 76:
        # 120金功能型彩蛋：随机获得1个新的球员位置 + 队友属性提升（原版主控0属性）
        # 和歌占星超增强图鉴实锤：获得金色位置 + 一项推荐属性 +40
        if upg_tier >= 2:
            rec_ev_76 = _eval_one_rec_stat_bonus(40.0)
            base_ev = round(rec_ev_76 + 8.0 + 10.0 * mate_w, 1)
            short_tag = f"{upg_pfx}🔄金位+推荐40"
        else:
            base_ev = round(2.0 + 10.0 * mate_w, 1)
    elif cid in (20003, 20002):
        base_ev = 165.0 if cid == 20003 else 142.0
    elif cid in (20001, 20013, 20022):
        base_ev = 92.0
    elif cid == 107:
        # 100金破限满体蛋：体力上限+10 且 当场回满体力（按 ps_cap + 10 算真实回满量！）
        # 2026-12-03 114 局实盘 + 精确 Bellman DP & 6000 局实战 MC 校准：
        # 失败率与望月 55~59 体线均按绝对精力判定，上限+10 的真实复利随剩余充放周期非线性衰减（W6仅剩2训严格归0），
        # 且阵容含望月/克拉丽丝(×1.18)或百目鬼(×1.15，周六加训压缩休息位)时安全缓冲价值显著放大。
        extra_cap_107 = _resolve_gasha_extra_ps_cap(107, upg_tier, visual_override)
        eff_cap_107 = ps_cap + extra_cap_107
        eff_ps = max(0, eff_cap_107 - ps)
        ps_gain = eff_ps
        cap_10_bonus = _calc_gasha_ps_cap_bonus(extra_cap_107, state, week_no, rem_turns)
        v_after_107 = calc_stamina_potential(eff_cap_107, state, cap_override=eff_cap_107, is_weekend=vps_is_weekend, strategy=strategy)
        v_before_107 = calc_stamina_potential(ps, state, is_weekend=vps_is_weekend, strategy=strategy)
        base_ev = round(v_after_107 - v_before_107, 2) + cap_10_bonus
    elif cid in (22, 23, 24):
        # 2026-12-06 20/20 实机样本零误差纠偏：22/23/24 为【当场立刻回 40/60/90 体】+【挂 state:306/307/308 (round_num=5) 持续 5 天每日结束回 10/20/30 体】
        # 2026-12-11 实机日志 + 截图实锤：增强款 1024 为【额外获取 +20 精力上限】+ 原档立回 90 体 / 日回 30 体（不放大回体量，改为抬高精力上限）！
        # 1) 当场立回 instant_ps：与外层周末 DP 状态转移 ps -> min(eff_cap, ps + ps_gain) 完全同源，走 calc_stamina_potential 差分；
        # 2) 周日当晚第 1 跳 (5200012/13/14)：周日买当晚立刻落袋进周一前 (权 1.0)，周六买延至周日当晚 (权 0.75 防重叠)，超上限自动归零；
        # 3) 下周 4 个平日训后每日结束回 +daily_ps：因训后已扣 20~35 体，+10 体几乎零溢出，按档位与下周固定/哨子大回体事件精确折算；
        # 4) 若为增强款/超增强款 (extra_ps_cap > 0)，同步计入永久精力上限抬高的周期复利 _calc_gasha_ps_cap_bonus()。
        instant_ps = int(g_meta.get("ps_gain", 60)) if g_meta else (40 if cid == 22 else (60 if cid == 23 else 90))
        daily_ps = int(g_meta.get("daily_ps", 20)) if g_meta else (10 if cid == 22 else (20 if cid == 23 else 30))
        # 和歌占星超增强图鉴实锤：#22 立即再回+40(共80)；#23 立即再回+30(共90)&日回+5(共25)；#24 精力上限+40
        if upg_tier >= 2:
            if cid == 22:
                instant_ps += 40
            elif cid == 23:
                instant_ps += 30
                daily_ps += 5
        extra_ps_cap = _resolve_gasha_extra_ps_cap(cid, upg_tier, visual_override)
        eff_cap = ps_cap + extra_ps_cap
        if isinstance(visual_override, dict) and visual_override.get("full_ps_heal"):
            instant_ps = max(instant_ps, max(0, eff_cap - ps))
        ps_gain = instant_ps
        sched_c = get_upcoming_schedule_context(state, strategy=strategy)
        ps_after_inst = min(eff_cap, ps + instant_ps)
        if extra_ps_cap > 0:
            v_after_inst = calc_stamina_potential(ps_after_inst, state, cap_override=eff_cap, is_weekend=vps_is_weekend, strategy=strategy)
            v_before_inst = calc_stamina_potential(ps, state, is_weekend=vps_is_weekend, strategy=strategy)
            inst_ev = v_after_inst - v_before_inst
        else:
            inst_ev = calc_stamina_potential_delta(ps, ps_after_inst, state, is_weekend=vps_is_weekend, strategy=strategy)
        is_sun_now = (wk_day >= 2) or (exp_r > 0 and exp_r % 7 == 0)
        ps_after_n1 = min(eff_cap, ps_after_inst + daily_ps)
        night1_ev = calc_stamina_potential_delta(
            ps_after_inst,
            ps_after_n1,
            state,
            cap_override=(eff_cap if extra_ps_cap > 0 else None),
            is_weekend=vps_is_weekend,
            strategy=strategy,
        ) * (1.0 if is_sun_now else 0.75)
        future_days = min(4, max(0, rem_turns))
        if is_blz and arch_key_gd == "gacha" and rem_turns > 0 and week_no <= 5:
            # 雪原扭蛋流续航校准（老剧本 ch5 严守零漂移）：
            # 1) 持续 5 天日回 +30/+20 体可令平日少点 1~2 次休息、持续跟小灯拿定向建材并支持周末重打工(-25体)零损回满；
            # 2) 雪原 W5 进 W6 雪灯祭无老剧本 R36 +40 体许愿且商店缺常规药，严禁套用老剧本 W5 ×0.58 折算。
            overlap_discount = 0.86 if daily_ps <= 10 else (0.82 if daily_ps <= 20 else 0.80)
            if week_no == 1:
                overlap_discount *= 0.88
            if ps_after_n1 >= eff_cap - 10:
                overlap_discount *= 0.92
            future_unit = 1.10 if week_no == 3 else (1.02 if week_no in (4, 5) else (0.95 if week_no == 2 else 0.90))
            future_ev = future_days * daily_ps * overlap_discount * future_unit
            # 90 精力 (#24, 日回+30) 可完整抵消周末重打工(-25体)与全周跟灯高耗体连训，补齐跟灯省休 + 无损重打工红利
            blz_gacha_sustain = 42.0 if daily_ps >= 30 else (20.0 if daily_ps >= 20 else 6.0)
            if week_no == 5:
                blz_gacha_sustain *= 0.75
            future_ev += blz_gacha_sustain
        else:
            overlap_discount = 0.82 if daily_ps <= 10 else (0.72 if daily_ps <= 20 else 0.62)
            if sched_c.get("queued_id71"):
                overlap_discount *= 0.40
            elif ((not is_blz) and week_no == 5) or sched_c.get("queued_id70"):
                overlap_discount *= 0.58
            elif week_no == 1 or week_no >= 6:
                overlap_discount *= 0.65
            if ps_after_n1 >= eff_cap - 10:
                overlap_discount *= 0.85
            future_unit = 0.0 if (rem_turns <= 0 or week_no >= 7) else (
                1.10 if week_no == 3 else (1.00 if (week_no == 4 or (is_blz and week_no == 5)) else (0.90 if week_no == 2 else (0.80 if week_no in (1, 5) else 0.55)))
            )
            future_ev = future_days * daily_ps * overlap_discount * future_unit
        cap_bonus_regen = _calc_gasha_ps_cap_bonus(extra_ps_cap, state, week_no, rem_turns)
        if extra_ps_cap > 0:
            short_tag = f"{short_tag}(+{extra_ps_cap}上限)"
        base_ev = round(inst_ev + night1_ev + future_ev + cap_bonus_regen + 3.0 * mate_w, 1)
    elif cid == 10151:
        # 100金超前预支300金（增幅/扭蛋队倍率后实测可达 300~1000 金，由 calc_gasha_instant_gold 写入金币状态转移并经 keep_gold_ev 差分精确体现）
        # + 器材指导书+(state:302) + 永久打工金币-60(state:447)：
        # base_ev 仅计非金币净效应；扭蛋流下获大额预支后几乎不再依赖打工，work_pen 随真实入账金币动态衰减；
        # 龙宫寺攒钱心愿期（status==1 且未过死线）若买完仍存在达标缺口，按死线前跨周剩余打工期望次数同步加权 -60 金折损；
        # 默认 training_flow 无心愿局下普通 10151 (est_g==300) 与旧版 100% 保持 0.000 零漂移。
        est_g_10151 = calc_gasha_instant_gold(orig_cid, state, strategy, visual_override=visual_override)
        # 和歌占星超增强实机+图鉴实锤：取消打工减益（不挂 state:447）+ 基础额外获得 100 零用钱（300+100）
        no_work_pen_151 = (upg_tier >= 2) or bool(isinstance(visual_override, dict) and visual_override.get("no_work_penalty"))
        if rem_turns <= 0 or week_no >= 7:
            base_ev = 0.0
        else:
            guide_ev = 22.0 if week_no <= 2 else (18.0 if week_no == 3 else (14.0 if week_no == 4 else (9.0 if week_no == 5 else 4.0)))
            work_pen = 47.0 if week_no <= 2 else (36.0 if week_no == 3 else (29.0 if week_no == 4 else (17.0 if week_no == 5 else 7.0)))
            if no_work_pen_151 or (447 in (state.get("active_states") or set())):
                # 超增强取消打工减益，或身上已挂 state:447 时不扣打工惩罚（含龙宫寺心愿期一并豁免）
                work_pen = 0.0
                if arch_key_gd == "gacha":
                    guide_ev *= 0.55
            else:
                if arch_key_gd == "gacha":
                    guide_ev *= 0.55
                    work_pen *= max(0.20, 1.0 - max(0.0, float(est_g_10151 - 300)) / 500.0)
                elif est_g_10151 > 300:
                    work_pen *= max(0.35, 1.0 - max(0.0, float(est_g_10151 - 300)) / 600.0)

                gold_task_151 = state.get("active_gold_task")
                deadline_r_151 = int((gold_task_151 or {}).get("deadline_round", 31) or 31)
                if (
                    gold_task_151
                    and gold_task_151.get("status") == 1
                    and exp_r <= deadline_r_151
                ):
                    sat_allow_151 = _get_passive_sat_allowance(state, strategy=strategy)
                    passive_match_151 = sum(70.0 for mr in (8, 15, 29) if exp_r < mr <= deadline_r_151)
                    passive_sat_151 = (
                        sum(sat_allow_151 for sr in (6, 13, 20, 27) if exp_r < sr <= deadline_r_151)
                        if sat_allow_151 > 0
                        else 0.0
                    )
                    eff_target_151 = max(
                        0.0,
                        float(gold_task_151.get("target", 650)) - passive_match_151 - passive_sat_151,
                    )
                    cur_g_151 = float(state.get("gold", 0) or 0)
                    g_after_151 = max(0.0, max(cur_g_151, float(price)) - float(price)) + float(est_g_10151)
                    rem_gap_151 = max(0.0, eff_target_151 - g_after_151)
                    # 若当前为周六，周日那 1 格会在外层周末 DP 中直接实扣 sun_work_gold，此处只计跨周后续周末格防双扣
                    is_sat_now_151 = (exp_r in (6, 13, 20, 27)) and (wk_day == 1)
                    future_wk_slots_151 = sum(
                        1
                        for wr in (6, 7, 13, 14, 20, 21, 27, 28)
                        if (wr > exp_r + (1 if is_sat_now_151 else 0)) and wr <= deadline_r_151
                    )
                    if rem_gap_151 > 0.0 and future_wk_slots_151 > 0:
                        est_future_works = min(float(future_wk_slots_151), rem_gap_151 / 85.0) * 0.80
                        task_gold_u = 1.80 if exp_r >= 22 else 1.65
                        task_work_pen = round(est_future_works * 60.0 * task_gold_u + 17.0, 1)
                        work_pen = max(work_pen, task_work_pen)
            base_ev = round(guide_ev - work_pen + 2.0 * mate_w, 1)
        if no_work_pen_151:
            short_tag = short_tag.replace("(打工-60)", "(免减益)")
        if est_g_10151 > 300:
            short_tag = f"{short_tag}(约+{est_g_10151}金)"
        else:
            short_tag = f"{short_tag}(净+200金)"
    elif g_meta and "sat_gold" in g_meta:
        # 额外零用钱 / 周六补助 (58:+40金, 59:+80金, 60:+110金, state_id: 322/323/492)：
        # - 常规增强 tier=1 (Issue #27): 蓝 40+40 / 紫 80+30 / 金 110+20，普通版保持 40/80/110 零漂移；
        # - 和歌占星超增强 tier=2 (全 89 种图鉴): 蓝提至80+立得80金 / 紫提至120+立得120金 / 金维持110+立得150金（立得金走外层 instant_gold）。
        sat_gold = int(g_meta["sat_gold"])
        extra_sat = 0
        if isinstance(visual_override, dict) and visual_override.get("extra_sat_gold"):
            try:
                extra_sat = max(0, min(120, int(visual_override["extra_sat_gold"])))
            except Exception:
                extra_sat = 0
        elif upg_tier == 1:
            extra_sat = {58: 40, 59: 30, 60: 20}.get(cid, 30)
        elif upg_tier >= 2:
            extra_sat = {58: 40, 59: 40, 60: 0}.get(cid, 0)
        sat_gold += extra_sat
        rem_saturdays = max(0, 6 - week_no)
        arch_key_sat = arch_key_gd
        gold_task_sat = state.get("active_gold_task")
        deadline_r_sat = int((gold_task_sat or {}).get("deadline_round", 31) or 31)
        if (
            gold_task_sat
            and gold_task_sat.get("status") == 1
            and exp_r <= deadline_r_sat
        ):
            # 龙宫寺攒钱心愿期同源计价（消除支出按 1.65~2.40+悬崖扣、收入却写死 0.42 的双标）：
            # 1) R31 死线前会到账的周六补助 (R13/R20/R27) 与手头现金 1:1 抵扣目标缺口，按同一 keep_gold_ev 差分精确守恒；
            # 2) R31 死线后才到账的周六补助 (R34/R41) 按后期常规现金残值计价，死线前最后周末 (pre_sats=0) 绝不虚抬。
            pre_sats = sum(1 for sr in (6, 13, 20, 27) if exp_r < sr <= deadline_r_sat)
            post_sats = max(0, rem_saturdays - pre_sats)
            pre_gold = float(pre_sats * sat_gold)
            cur_gold_sat = float(state.get("gold", 0) or 0)
            g_base_sat = max(cur_gold_sat, float(price))
            g_after_sat = max(0.0, g_base_sat - float(price))
            pre_ev = (
                calc_keep_gold_ev(g_after_sat + pre_gold, state, strategy=strategy)
                - calc_keep_gold_ev(g_after_sat, state, strategy=strategy)
            ) if pre_gold > 0.0 else 0.0
            _, arch_gold_m_sat, _ = _fast_strategy_archetype(strategy)
            post_unit = (
                0.28
                if arch_key_sat == "training"
                else min(0.45, max(0.28, round(0.32 * arch_gold_m_sat, 2)))
            )
            post_ev = post_sats * sat_gold * post_unit
            early_engine_bonus = (12.0 if sat_gold >= 80 else 6.0) if week_no <= 2 else 0.0
            base_ev = round(pre_ev + post_ev + early_engine_bonus + 2.0 * mate_w, 1)
        else:
            if arch_key_sat == "training":
                eff_gold_unit = 0.42 if week_no <= 2 else (0.30 if week_no == 3 else (0.15 if week_no == 4 else 0.08))
            else:
                marg_sat = (
                    calc_keep_gold_ev(220.0, state, strategy=strategy)
                    - calc_keep_gold_ev(120.0, state, strategy=strategy)
                ) / 100.0
                if arch_key_sat == "gacha":
                    if week_no <= 2:
                        eff_gold_unit = min(0.95, max(0.45, round(marg_sat * 0.90, 2)))
                    elif week_no == 3:
                        eff_gold_unit = min(0.75, max(0.32, round(marg_sat * 0.72, 2)))
                    elif week_no == 4:
                        eff_gold_unit = min(0.45, max(0.18, round(marg_sat * 0.45, 2)))
                    else:
                        eff_gold_unit = min(0.22, max(0.08, round(marg_sat * 0.25, 2)))
                else:
                    if week_no <= 2:
                        eff_gold_unit = min(0.72, max(0.42, round(marg_sat * 1.15, 2)))
                    elif week_no == 3:
                        eff_gold_unit = min(0.58, max(0.30, round(marg_sat * 0.90, 2)))
                    elif week_no == 4:
                        eff_gold_unit = min(0.32, max(0.15, round(marg_sat * 0.50, 2)))
                    else:
                        eff_gold_unit = min(0.18, max(0.08, round(marg_sat * 0.28, 2)))
            early_engine_bonus = (12.0 if sat_gold >= 80 else 6.0) if week_no <= 2 else 0.0
            base_ev = round(rem_saturdays * sat_gold * eff_gold_unit + early_engine_bonus + 2.0 * mate_w, 1)
        if upg_tier >= 2:
            super_inst_g_sat = {58: 80, 59: 120, 60: 150}.get(cid, 0)
            short_tag = f"{upg_pfx}💰周六+{sat_gold}&立得+{super_inst_g_sat}金"
        elif extra_sat > 0:
            short_tag = f"{upg_pfx}💰每周六+{sat_gold}金(剩{rem_saturdays}周)"
        else:
            short_tag = f"{short_tag}(剩{rem_saturdays}周)"
    elif cid in (28, 29, 30):
        # 器材暴击(28,60金,+5%) / 器材暴击+(29,80金,+10%) / 器材暴击++(30,100金,+20%) [state_id: 310/311/312]：
        # 统计满熟卡与平均熟练度时严格排除 NON_CRIT_EQUIPMENT_IDS（哨子/吱神不暴击）；
        # 扭蛋流四拖一低彩爆底座不依赖平训器材暴击，按 0.45 物理折算；
        # 和歌占星超增强图鉴实锤：#28 暴击+10%(共15%) / #29 暴击+5%(共15%)+全器材熟+10 / #30 暴击维持20%+全器材熟+20！
        raw_tmap = trammel_map or state.get("supactor_card_trammel") or {}
        card_to_cfg_crit = state.get("supactor_card_to_cfg", {})
        crit_vals = [
            min(100, max(0, int(v)))
            for k_id, v in raw_tmap.items()
            if int(card_to_cfg_crit.get(k_id, k_id)) not in NON_CRIT_EQUIPMENT_IDS
        ]
        if crit_vals:
            maxed_cnt = sum(1 for v in crit_vals if v >= 100)
            avg_tram = sum(crit_vals) / max(1, len(crit_vals))
            cur_mult = min(1.45, max(0.65, 0.65 + 0.14 * maxed_cnt + 0.35 * (avg_tram / 100.0)))
            crit_mult = max(1.12, cur_mult) if rem_turns >= 14 else (max(1.0, cur_mult) if rem_turns >= 8 else cur_mult)
        elif raw_tmap:
            # 卡组已知但全部为不可暴击器材（如仅哨子/吱神），暴击率蛋无暴击受益者
            crit_mult = 0.0
        else:
            crit_mult = 1.12 if rem_turns >= 14 else 1.0
        per_turn_crit_ev = 4.8 if cid == 30 else (3.4 if cid == 29 else 2.1)
        extra_tram_ev_crit = 0.0
        if upg_tier >= 2:
            if cid == 28:
                per_turn_crit_ev *= 3.0  # 5% -> 15%
            elif cid == 29:
                per_turn_crit_ev *= 1.5  # 10% -> 15%
                extra_tram_ev_crit = _eval_all_equip_trammel_bonus(10)
            else:
                extra_tram_ev_crit = _eval_all_equip_trammel_bonus(20)
        elif upg_tier == 1:
            per_turn_crit_ev *= 1.35
        if arch_key_gd == "gacha":
            per_turn_crit_ev *= (0.28 if is_blz else 0.45)
        elif arch_key_gd == "store":
            per_turn_crit_ev *= (0.42 if is_blz else 0.62)
        elif arch_key_gd == "minigame":
            per_turn_crit_ev *= (0.50 if is_blz else 0.68)
        base_ev = rem_turns * per_turn_crit_ev * crit_mult + extra_tram_ev_crit + 4.0 * mate_w
    elif cid in (31, 32, 33):
        # 训练增强(31,60金,+1基础主属性/训) / +(32,80金,+2) / ++(33,100金,+3) [state_id: 313/314/315]：
        # - 常规增强 tier=1 (Issue #27)：主属性 +1（2/3/4）；
        # - 和歌占星超增强 tier=2 (全 89 种图鉴)：#31 再+2(共3) / #32 再+1(共3)&训耗体-10% / #33 维持3&训耗体-20%；
        # - 流派差异化复利折算：非训练流合训倍率显著低于训练流（store_flow 满合训仅 1.25 且属性主力在商店/易触 1200 折半），
        #   仅 training 流保持 2.85 / 0.70 零漂移，gacha 保持 0.55/0.85 零漂移，补齐 store / minigame 折算防止虚高抢压周末打工/小游戏。
        if upg_tier >= 2:
            stat_per_turn = 3
            ps_save_pct = 0.20 if cid == 33 else (0.10 if cid == 32 else 0.0)
        elif upg_tier == 1:
            stat_per_turn = (3 if cid == 33 else (2 if cid == 32 else 1)) + 1
            ps_save_pct = 0.0
        else:
            stat_per_turn = 3 if cid == 33 else (2 if cid == 32 else 1)
            ps_save_pct = 0.0
        if arch_key_gd == "gacha":
            per_stat_mult = 0.55 if is_blz else 0.85
            ps_save_scale = 0.22 if is_blz else 0.30
        elif arch_key_gd == "store":
            per_stat_mult = 0.75 if is_blz else 1.25
            ps_save_scale = 0.28 if is_blz else 0.42
        elif arch_key_gd == "minigame":
            per_stat_mult = 0.90 if is_blz else 1.35
            ps_save_scale = 0.35 if is_blz else 0.48
        else:
            per_stat_mult = 2.85
            ps_save_scale = 0.70
        ps_save_ev = (
            rem_turns * (26.0 * ps_save_pct) * ps_save_scale
            if ps_save_pct > 0.0
            else 0.0
        )
        base_ev = rem_turns * (stat_per_turn * per_stat_mult) + ps_save_ev + 4.0 * mate_w
    elif cid in (97, 98):
        # 延迟满足(97,80金: 5天后全队全属性+13) / 98(100金: 5天后全维各+20)
        # 和歌占星超增强图鉴实锤：立即生效（无 5 天等待与剩 4 训门禁！），且全维精确 +22(13+9) / +39(20+19)！
        is_imm_97 = (upg_tier >= 2) or bool(isinstance(visual_override, dict) and visual_override.get("immediate"))
        if is_imm_97 or rem_turns >= 4:
            if upg_tier >= 2:
                per_d = 22.0 if cid == 97 else 39.0
            else:
                per_d = (13.0 if cid == 97 else 20.0) * upg_stat_mult
            stat_ev_97 = 0.0
            real_tot_97 = 0
            if is_imm_97:
                proj_props = {k: int(props.get(k, 200)) for k in range(101, 107)}
                rem_after_97 = rem_turns
                short_tag = short_tag.replace("5天全维+13", "立即全维+22").replace("5天全维+20", "立即全维+39")
            else:
                proj_delta = 65 if rem_turns >= 6 else 35
                proj_props = {
                    k: min(int(prop_max.get(k, 1600)), int(props.get(k, 200)) + proj_delta)
                    for k in range(101, 107)
                }
                rem_after_97 = max(0, rem_turns - 4)
            for k in range(101, 107):
                ev_k, rk = calc_stat_gain_ev(
                    k, per_d, proj_props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_after_97
                )
                stat_ev_97 += ev_k
                real_tot_97 += rk
            if real_tot_97 < int(round(per_d * 6)):
                short_tag = f"{short_tag}(面+{real_tot_97})"
            base_ev = round(stat_ev_97 + 4.0 * mate_w, 1)
        else:
            base_ev = round(2.0 + 10.0 * mate_w, 1)  # 剩余不足4训时可能毕业前无法触发5天结算
    elif cid in (95, 96):
        # 小游戏强化（后续每次小游戏+20/+30体能）：
        # 和歌占星超增强图鉴实锤：#95 提至 40 体能/次；#96 提至 60 体能/次 + 另得 100 零用钱（走外层 instant_gold）。
        arch_key_95 = arch_key_gd
        if arch_key_95 == "minigame" and rem_turns > 0 and week_no < 7:
            per_mg = (40.0 if cid == 95 else 60.0) if upg_tier >= 2 else ((20.0 if cid == 95 else 30.0) * upg_stat_mult)
            n_fut_mg = max(1.0, (7 - week_no) * 1.45 + (1.0 if wk_day == 1 else 0.0))
            mg_prof_95 = calc_minigame_lineup_profile(state, strategy)
            pct_mult_eff = max(1.0, float(mg_prof_95.get("pct_mult", 1.0)))
            ev_9596, _ = calc_stat_gain_ev(
                104,
                per_mg * n_fut_mg * pct_mult_eff,
                props,
                prop_max,
                g_strat,
                round_num=round_num,
                apply_1200_discount=True,
                rem_trains=rem_turns,
            )
            base_ev = round(ev_9596 + 4.0 * mate_w, 1)
        elif arch_key_95 == "gacha":
            base_ev = round(4.0 * mate_w, 1)
        else:
            base_ev = (22.0 if cid == 95 else 32.0) * rem_ratio + 4.0 * mate_w
        if upg_tier >= 2 and cid == 96:
            short_tag = f"{short_tag}(+100金)"
    elif g_meta and ("stat" in g_meta or "foc_idx" in g_meta):
        st_id = int(g_meta.get("stat", 0))
        gain = float(g_meta.get("gain", 0)) * upg_stat_mult
        extra_rec_stat_bonus = 0.0
        no_lock_train_super = bool(isinstance(visual_override, dict) and visual_override.get("no_lock_train"))
        # 和歌占星超增强（全 89 种图鉴精确真值，仅作用于 upg_tier >= 2，严守原版与 tier=1 零漂移）
        if upg_tier >= 2:
            if cid == 1:
                gain = 36.0   # 全属性 +4 -> +6/维 (总36)
            elif cid == 2:
                gain = 60.0   # 全属性 +6 -> +10/维 (总60)
            elif cid == 3:
                gain = 90.0   # 全属性 +10 -> +15/维 (总90)
            elif 4 <= cid <= 9:
                gain = 36.0   # 蓝单项 30+6 + 一项推荐+10
                extra_rec_stat_bonus = 10.0
            elif 10 <= cid <= 15:
                gain = 58.0   # 紫单项 48+10 + 一项推荐+15
                extra_rec_stat_bonus = 15.0
            elif 16 <= cid <= 21:
                gain = 86.0   # 金单项 72+14 + 一项推荐+20
                extra_rec_stat_bonus = 20.0
            elif 113 <= cid <= 118:
                gain = 127.0  # 彩单项 100+27 + 一项推荐+30
                extra_rec_stat_bonus = 30.0
            elif 40 <= cid <= 45:
                gain = 35.0   # 蓝升级包 20+15
            elif 46 <= cid <= 51:
                gain = 50.0   # 紫升级包 30+20
            elif 52 <= cid <= 57:
                gain = 64.0   # 金升级包 40+24
            elif cid == 1125:
                gain = 46.0   # 蓝推荐属性 两项各 15+8=23
            elif cid == 1126:
                # 紫推荐属性：东部两项各 24+12=36(总72)；雪原 30146->30240 伍樱日志+社区交叉实锤上调至两项各 ~48(总96)
                gain = 96.0 if is_blz else 72.0
            elif cid == 1127:
                # 金推荐属性：东部两项各 36+17=53(总106)；雪原 30147->30241 伍樱日志(103:+129/105:+169)+社区实锤上调为两项各 36+24=60(总120)
                gain = 120.0 if is_blz else 106.0
            elif cid in (104, 105, 30057):
                # 意识/防守暴涨超增强（含雪原 30057 防守+200 锁训）：取消永久锁训 + 一项推荐属性 +32
                gain = 200.0 if cid == 30057 else 250.0
                extra_rec_stat_bonus = 32.0
                no_lock_train_super = True
            elif cid in (10143, 10144):
                # 意识/防守猛增超增强(仍锁1周)：东部 100+73=173；雪原社区多源实测下调至 100+50=150（老剧本 ch5 严守零漂移）
                gain = 150.0 if is_blz else 173.0
            elif cid == 106:
                gain = 130.0  # 随机加成超增强：80+50
            elif 1119 <= cid <= 1124 and not is_no_drain_enh:
                # 精力转换超增强：仍消耗所有精力，额外得对应属性 +40
                st_id = 101 + (cid - 1119)
                gain = float((visual_override or {}).get("gain") or 40.0)
        orig_p = int(g_meta.get("orig_price", price)) if g_meta else price
        raw_gain_pre_ppa = gain
        ppa_add_single = 0
        ppa_add_per = 0
        stat_ev = 0.0
        if 101 <= st_id <= 106 and gain > 0:
            if apply_blz_ppa:
                raw_g_int = int(round(gain))
                eff_g_val = float((raw_g_int * (100 + g_ppa_blz)) // 100)
                ppa_add_single = max(0, int(eff_g_val) - raw_g_int)
                gain = eff_g_val
            stat_ev, real_g = calc_stat_gain_ev(
                st_id, gain, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
            )
            if apply_blz_ppa:
                st_nm_b = STAT_NAMES.get(st_id, str(st_id))
                ppa_sfx_b = f"(+{ppa_add_single})" if ppa_add_single > 0 else ""
                if (4 <= cid <= 21) or (113 <= cid <= 118):
                    short_tag = f"{upg_pfx}{tier_ico_blz}{st_nm_b}+{int(round(raw_gain_pre_ppa))}{ppa_sfx_b}"
                elif "foc_idx" in g_meta and (40 <= cid <= 57):
                    foc_up_lbl = int(g_meta.get("foc_up", 1))
                    short_tag = f"{upg_pfx}📈{st_nm_b}Lv+{foc_up_lbl}&+{int(round(raw_gain_pre_ppa))}{ppa_sfx_b}"
                elif ppa_add_single > 0 and "(+" not in short_tag:
                    raw_tok = f"+{int(round(raw_gain_pre_ppa))}"
                    if raw_tok in short_tag:
                        short_tag = short_tag.replace(raw_tok, f"{raw_tok}{ppa_sfx_b}", 1)
                    else:
                        short_tag = f"{short_tag}{ppa_sfx_b}"
            if real_g <= 0:
                short_tag = f"{short_tag}(⚠️已满+0)"
            elif real_g < gain and not (apply_blz_ppa and ppa_add_single > 0):
                short_tag = f"{short_tag}(实+{real_g})"
            # 纯单维固定直加扭蛋（无设施升级/回体/锁训）与街机小游戏共享第 1~3 周前中期折现口径，消除双标
            if "foc_idx" not in g_meta and ps_gain == 0 and not g_meta.get("lock_train_stat"):
                stat_ev *= _calc_early_flat_stat_scale(state, g_strat, price, orig_p, st_id=st_id)
        elif st_id == 0 and gain > 0:
            rec_two = bool(g_meta.get("rec_two_stats"))
            target_dims = tuple(sorted(get_char_rec_stats(state))) if rec_two else ()
            if rec_two and len(target_dims) >= 2:
                if apply_blz_ppa:
                    per_raw_r = int(round(gain)) // len(target_dims)
                    per_boosted_r = (per_raw_r * (100 + g_ppa_blz)) // 100
                    ppa_add_per = max(0, per_boosted_r - per_raw_r)
                    per_dim = float(per_boosted_r)
                    eff_tot_disp = per_boosted_r * len(target_dims)
                    ppa_sfx_r = f"(+{ppa_add_per})" if ppa_add_per > 0 else ""
                    short_tag = f"{upg_pfx}{tier_ico_blz}双推各+{per_raw_r}{ppa_sfx_r}"
                else:
                    per_dim = gain / float(len(target_dims))
                    eff_tot_disp = int(round(gain))
                real_tot = 0
                for k in target_dims:
                    ev_k, rk = calc_stat_gain_ev(
                        k, per_dim, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                    )
                    stat_ev += ev_k
                    real_tot += rk
            elif apply_blz_ppa and cid in (1, 2, 3):
                per_raw_a = int(round(gain)) // 6
                per_boosted_a = (per_raw_a * (100 + g_ppa_blz)) // 100
                ppa_add_per = max(0, per_boosted_a - per_raw_a)
                per_dim = float(per_boosted_a)
                eff_tot_disp = per_boosted_a * 6
                ppa_sfx_a = f"(+{ppa_add_per})" if ppa_add_per > 0 else ""
                short_tag = f"{upg_pfx}{tier_ico_blz}全维+{per_raw_a}{ppa_sfx_a}"
                real_tot = 0
                for k in range(101, 107):
                    ev_k, rk = calc_stat_gain_ev(
                        k, per_dim, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                    )
                    stat_ev += ev_k
                    real_tot += rk
            else:
                if apply_blz_ppa:
                    raw_g0_int = int(round(gain))
                    boosted_g0 = (raw_g0_int * (100 + g_ppa_blz)) // 100
                    ppa_add_single = max(0, boosted_g0 - raw_g0_int)
                    per_dim = boosted_g0 / 6.0
                    eff_tot_disp = boosted_g0
                    if ppa_add_single > 0 and "(+" not in short_tag:
                        raw_tok0 = f"+{raw_g0_int}"
                        if raw_tok0 in short_tag:
                            short_tag = short_tag.replace(raw_tok0, f"{raw_tok0}(+{ppa_add_single})", 1)
                        else:
                            short_tag = f"{short_tag}(+{ppa_add_single})"
                else:
                    per_dim = gain / 6.0
                    eff_tot_disp = int(round(gain))
                real_tot = 0
                for k in range(101, 107):
                    ev_k, rk = calc_stat_gain_ev(
                        k, per_dim, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                    )
                    stat_ev += ev_k
                    real_tot += rk
            if real_tot < eff_tot_disp and not (apply_blz_ppa and (ppa_add_per > 0 or ppa_add_single > 0)):
                short_tag = f"{short_tag}(实+{real_tot})"
        if extra_rec_stat_bonus > 0.0:
            stat_ev += _eval_one_rec_stat_bonus(extra_rec_stat_bonus)

        fac_ev = 0.0
        if "foc_idx" in g_meta:
            foc_idx = int(g_meta["foc_idx"])
            foc_up = int(g_meta.get("foc_up", 1))
            eff_focus_lvs = _resolve_effective_focus_levels(state)
            cur_lv = int(eff_focus_lvs.get(foc_idx, 1))
            eff_lv = max(0, min(foc_up, 5 - cur_lv))
            p5_fac = calc_shop_facility_book_p5_ev(
                0,
                state,
                g_strat,
                lv_gain_override=foc_up,
                train_idx_override=foc_idx,
            )
            fac_ev = float(p5_fac.get("ev", 0.0))
            if is_blz and arch_key_gd in ("gacha", "store", "minigame"):
                # 雪原非训练流六维设施等级复利远不如训练流（gacha 停 Lv1~2 折 0.20×，store 0.35×，minigame 0.45×；严守老剧本 ch5 与训练流零漂移）
                fac_egg_scale = 0.20 if arch_key_gd == "gacha" else (0.35 if arch_key_gd == "store" else 0.45)
                fac_ev = round(fac_ev * fac_egg_scale, 1)
            if eff_lv == 0:
                short_tag = f"{short_tag}(已Lv5)"
            elif not (apply_blz_ppa and 40 <= cid <= 57):
                short_tag = f"{short_tag}(Lv{cur_lv}➔{cur_lv + eff_lv})"

        ps_delta_ev = 0.0
        penalty_ev = 0.0
        if ps_gain > 0:
            ps_delta_ev = calc_stamina_potential_delta(ps, min(ps_cap, ps + ps_gain), state, is_weekend=vps_is_weekend, strategy=strategy)
        elif ps_gain < 0:
            # 扣体扭蛋 (#1119~1124) 统一走凹势函数差分（自然为负），严禁外层 max(0.0) 截断翻正
            ps_delta_ev = calc_stamina_potential_delta(ps, max(0, ps + ps_gain), state, is_weekend=vps_is_weekend, strategy=strategy)
        if g_meta and g_meta.get("lock_train_stat") and no_lock_train_super:
            # 和歌占星超增强意识/防守暴涨 (#104/#105)：训练仍可获得该属性，彻底免除锁训惩罚！
            short_tag = short_tag.replace("(锁训)", "(免锁训+推荐32)")
        elif g_meta and g_meta.get("lock_train_stat"):
            # 104/105 (意识/防守暴涨+250 · 永久锁训 state:344/345) 与 10143/10144 (意识/防守猛增+100 · 锁训1周)
            # 2026-12-11 states.json × Issue #27 实锤：state_id=344/345 遵循 same_id_refresh_duration（同 ID 刷新持续时间），
            # 因此已有永久锁训时再买 7 天猛增不仅无新增负面，反而直接把永久锁覆盖缩短为 7 天（净解封正收益）！
            lock_st = int(g_meta["lock_train_stat"])
            lock_days = int(g_meta.get("lock_train_days", 0) or 0)
            lock_sid = 344 if lock_st == 106 else (345 if lock_st == 103 else 0)
            act_st_lock = state.get("active_states") or set()
            st_rounds_lock = state.get("state_rounds") or {}
            lock_cur = int(props.get(lock_st, 200))
            lock_max = int(prop_max.get(lock_st, 1600))
            lock_real_g = calc_real_stat_gain(lock_cur, lock_max, gain, apply_1200_discount=True)
            raw_headroom_after = calc_raw_cap_headroom(min(lock_max, lock_cur + lock_real_g), lock_max)
            focus_st_l, _ = get_active_focus(g_strat)
            rec_stats_l = get_char_rec_stats(state)
            # 2号弹跳副带106意识、5号运控副带103防守，主训副属性被锁同样属核心受影响维度
            focus_sub_l = FACILITY_STAT_TOPOLOGY.get(
                {101: 1, 102: 2, 103: 3, 104: 4, 105: 5, 106: 6}.get(focus_st_l, 0), (0, 0)
            )[1]
            is_key_lock = (focus_st_l == lock_st) or (focus_sub_l == lock_st) or (lock_st in rec_stats_l)
            lock_pen_scale = float(w_strat.get("lock_train_penalty_scale", 1.0))

            def _calc_lock_loss(turns_cnt: int, is_perm: bool) -> float:
                if turns_cnt <= 0:
                    return 0.0
                per_t = (11.5 if is_key_lock else 7.5) if is_perm else (10.5 if is_key_lock else 6.5)
                base_l = min(
                    raw_headroom_after * 0.55,
                    turns_cnt * per_t * min(1.0, raw_headroom_after / 650.0),
                )
                return base_l * lock_pen_scale if lock_pen_scale != 1.0 else base_l

            if lock_days > 0:
                eff_lock_turns = min(
                    rem_turns,
                    count_training_days_in_window(
                        exp_r + 1,
                        max(0, lock_days - 1),
                        has_sat_train=has_doumeki_in_lineup(state),
                    ),
                )
            else:
                eff_lock_turns = rem_turns

            unlock_ev = 0.0
            overwrite_tag = ""
            if lock_sid and lock_sid in act_st_lock:
                cur_lock_r = int(st_rounds_lock.get(lock_sid, 999) or 999)
                if cur_lock_r >= 50:
                    # 身上已有永久锁训 (round_num>=50/999)
                    if lock_days > 0:
                        # 7 天猛增覆盖永久锁 -> 解封剩余回合获得正收益
                        perm_l = _calc_lock_loss(rem_turns, True)
                        wk_l = _calc_lock_loss(eff_lock_turns, False)
                        unlock_ev = round(max(0.0, perm_l - wk_l), 1)
                        lock_loss = 0.0
                        overwrite_tag = f"🔓顶永久锁+{unlock_ev:.0f}" if unlock_ev >= 4.0 else "🔓顶永久锁"
                    else:
                        lock_loss = 0.0
                        overwrite_tag = "已锁无新增负"
                else:
                    # 身上已有短锁：仅按增量锁定回合扣罚
                    cur_locked_turns = min(
                        rem_turns,
                        count_training_days_in_window(
                            exp_r + 1,
                            max(0, cur_lock_r - 1),
                            has_sat_train=has_doumeki_in_lineup(state),
                        ),
                    )
                    if lock_days > 0:
                        lock_loss = _calc_lock_loss(max(0, eff_lock_turns - cur_locked_turns), False)
                    else:
                        lock_loss = max(0.0, _calc_lock_loss(rem_turns, True) - _calc_lock_loss(cur_locked_turns, False))
            else:
                lock_loss = _calc_lock_loss(eff_lock_turns, lock_days <= 0)

            penalty_ev += lock_loss
            stat_ev += unlock_ev
            st_nm_l = STAT_NAMES.get(lock_st, str(lock_st))
            gain_int = int(round(gain))
            gain_disp_l = (
                f"+{int(round(raw_gain_pre_ppa))}(+{ppa_add_single})"
                if (apply_blz_ppa and ppa_add_single > 0)
                else f"+{gain_int}"
            )
            lock_lbl = f"锁{max(1, lock_days // 7)}周" if lock_days > 0 else "锁训"
            if lock_real_g <= 0 and unlock_ev <= 0.0:
                short_tag = f"{upg_pfx}⚡{st_nm_l}{gain_disp_l}(⚠️已满+0)"
            elif overwrite_tag:
                real_part = f"实+{lock_real_g}·" if lock_real_g < gain_int else ""
                short_tag = f"{upg_pfx}⚡{st_nm_l}{gain_disp_l}({real_part}{overwrite_tag})"
            elif eff_lock_turns <= 0 or lock_loss < 8.0:
                real_part = f"实+{lock_real_g}·" if lock_real_g < gain_int else ""
                short_tag = f"{upg_pfx}⚡{st_nm_l}{gain_disp_l}({real_part}无负)"
            else:
                real_part = f"实+{lock_real_g}·" if lock_real_g < gain_int else ""
                short_tag = f"{upg_pfx}⚡{st_nm_l}{gain_disp_l}({real_part}{lock_lbl}-{lock_loss:.0f})"

        # 队友属性微调分 (2~4 EV) 按 get_teammate_stat_weight() 自动衰减：开荒新手保留，毕业冲分自动归 0
        is_gold_tier = orig_p >= 95 or cid in (3, 16, 17, 18, 19, 20, 21, 52, 53, 54, 55, 56, 57, 104, 105, 106, 1127, 10143, 10144)
        raw_mate_boost = 4.0 if (orig_p >= 115 or cid in (113, 114, 115, 116, 117, 118)) else (3.0 if is_gold_tier else 2.0)
        tie_mate_boost = round(raw_mate_boost * mate_w, 2)
        # 大师 ch6 商业街正向属性/升级包扭蛋另附克制队友战力保险分（耗体惩罚蛋与非属性蛋不加，ch5/ch7 恒为 0）
        master_ins_blz = (
            calc_blizzard_master_teammate_insurance_ev(
                state, source="gasha_stat", tier_bucket=g_bucket_blz, strategy=strategy
            )
            if (apply_blz_ppa and ps_gain >= 0 and (raw_gain_pre_ppa > 0 or fac_ev > 0.0))
            else 0.0
        )
        raw_base_ev = stat_ev + fac_ev + ps_delta_ev + tie_mate_boost + master_ins_blz - penalty_ev
        # 扣体扭蛋 (#1119~1124) 与负面惩罚允许真实负值，绝不 max(0.0, ...) 截断翻正
        base_ev = raw_base_ev if (ps_gain < 0 or penalty_ev > 0.0) else max(0.0, raw_base_ev)
    else:
        if price >= 115:
            base_ev = 90.0
        elif price >= 95:
            base_ev = 74.0
        elif price >= 75:
            base_ev = 54.0
        else:
            base_ev = 34.0

    # 驻留队友每人提供 +10 原始随机属性（六维均值终局 1200 权重恒为 1.0，仅扣满上限溢出）+ 默契微调
    open_dim_cnt = sum(1 for k in range(101, 107) if props.get(k, 200) < prop_max.get(k, 1600))
    mate_unit_ev = round(10.0 * (open_dim_cnt / 6.0) + 1.0, 1)
    total_ev = round(base_ev + mates * mate_unit_ev, 1)
    return total_ev, short_tag, ps_gain


def calc_minigame_dynamic_ev(
    gid: int,
    price: int,
    mates: int,
    state: dict,
    strategy: dict,
    *,
    _mg_profile: Optional[dict] = None,
) -> tuple[float, str, str]:
    """
    计算 3号建筑·电玩小游戏的真实有效属性当量 (EV)（场外升级后自动结算必拿满额）：
    - 简单(60金/打折30~48金): 必拿主属性 +60
    - 普通(80金/打折40~64金): 必拿主属性 +70
    - 困难(100金/打折50~80金): 必拿主属性 +100
    - 特级(cfg_id=4, 150金/打折75~120金): 全六维各 +25 (合计 +150)！
    - 驻留队友 (👥×1): 触发 teammate_effect 给主角随机推荐/单维 +10 属性 + 默契提升（前期约 +12 EV/人）
    - 小游戏流 (archetype="minigame")：接入 calc_minigame_lineup_profile 的加法基础值(毒岛/稻叶) × 乘法倍率(林原/绿川)、
      五十岚额外弹跳、远野幸运台增量与稻叶+林原叠层复利期权（默认训练流 0.000 零漂移）。
    """
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    active_states = state.get("active_states", set())
    round_num = state.get("round", 1)

    meta = MINIGAME_CFG_CATALOG.get(gid)
    if not meta:
        is_special_fb = price >= 150
        tier_s = "特级" if is_special_fb else ("困难" if price >= 80 else ("普通" if price >= 60 else "简单"))
        base_g = 150 if is_special_fb else (100 if price >= 80 else (70 if price >= 60 else 60))
        meta = {"stat": 0, "tier": tier_s, "range": str(base_g), "base_gain": base_g, "orig_price": price, "short": f"小游戏#{gid}"}

    st_id = meta["stat"]
    base_gain = float(meta["base_gain"])
    orig_price = int(meta["orig_price"])
    short_name = meta["short"]

    arch_mg_key, _, _ = _fast_strategy_archetype(strategy)
    is_mg_arch = (arch_mg_key == "minigame")
    mg_prof = (
        (_mg_profile if _mg_profile is not None else calc_minigame_lineup_profile(state, strategy))
        if is_mg_arch
        else None
    )
    eff_base_gain = base_gain + (float(mg_prof["flat_add"]) if mg_prof else 0.0)
    pct_mult = float(mg_prof["pct_mult"]) if mg_prof else 1.0

    # 雪原小游戏动态 PPA：先 floor(base * (1 + ppa/100)) 再交 calc_stat_gain_ev 判 >=1200 折半，绝不乘队友附赠
    mg_bucket = 1
    if is_blizzard_chapter(state):
        mg_bucket_map = {"简单": 1, "普通": 2, "困难": 3, "特级": 4}
        mg_bucket = mg_bucket_map.get(str(meta.get("tier", "")), 4 if orig_price >= 150 else (3 if orig_price >= 100 else (2 if orig_price >= 80 else 1)))
        mg_ppa = int((state.get("minigame_ppa") or {}).get(mg_bucket, 0) or 0)
        if mg_ppa > 0:
            eff_base_gain = float((int(round(eff_base_gain)) * (100 + mg_ppa)) // 100)
            short_name = f"{short_name}(建筑+{mg_ppa}%)"

    rem_trains = 0 if infer_exp_round(state) >= 48 else get_remaining_trains(state)
    if st_id == 0:
        # 全维特级小游戏（含未收录的兜底全维台）：按六维分别计算扣除 >=1200 折半与上限截断后的真实有效属性当量
        per_dim = eff_base_gain / 6.0
        stat_ev = 0.0
        real_tot = 0
        for k in range(101, 107):
            ev_k, rk = calc_stat_gain_ev(
                k, per_dim, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
            )
            stat_ev += ev_k
            real_tot += rk
        if real_tot < int(round(eff_base_gain)):
            short_name = f"{short_name}(实+{real_tot})"
    elif 101 <= st_id <= 106:
        stat_ev, real_g = calc_stat_gain_ev(
            st_id, eff_base_gain, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
        )
        if real_g <= 0:
            short_name = f"{short_name}(⚠️已满+0)"
        elif real_g < int(round(eff_base_gain)):
            short_name = f"{short_name}(实+{real_g})"
    else:
        stat_ev = eff_base_gain

    if is_mg_arch and pct_mult != 1.0:
        stat_ev *= pct_mult

    # 若持有扭蛋『小游戏强化/+』对应真实状态（state_id 338:+20体能 / 339:+30体能 / 367:+60体能）
    extra_mg_sta = (
        (20 if 338 in active_states else 0)
        + (30 if 339 in active_states else 0)
        + (60 if 367 in active_states else 0)
    )
    if extra_mg_sta > 0:
        ev_mg_sta, _ = calc_stat_gain_ev(
            104, extra_mg_sta, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
        )
        if is_mg_arch and pct_mult != 1.0:
            ev_mg_sta *= (1.0 + (pct_mult - 1.0) * 0.5)
        stat_ev += ev_mg_sta

    if is_mg_arch and mg_prof:
        extra_jump = float(mg_prof.get("extra_jump_add", 0.0))
        if extra_jump > 0.0:
            ev_jmp, _ = calc_stat_gain_ev(
                102, extra_jump, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
            )
            stat_ev += ev_jmp * pct_mult
        stat_ev += float(mg_prof.get("lucky_ev_bonus", 0.0)) + float(mg_prof.get("stack_option_ev", 0.0))

    # 街机驻留队友每人提供推荐/单维 +10 原始属性（统一终局边际口径，仅扣满上限溢出）+ 队友默契提升
    open_dim_cnt = sum(1 for k in range(101, 107) if props.get(k, 200) < prop_max.get(k, 1600))
    mate_unit_ev = round(10.0 * (open_dim_cnt / 6.0) + 1.5, 1)
    mate_ev = mates * mate_unit_ev
    # 前后期侧重：前2~3周纯单维固定直加无长期复利且易过早撞 1200 折半墙，与纯单维属性扭蛋共享同一折现口径
    if gid != 4:
        stat_ev *= _calc_early_flat_stat_scale(state, strategy, price, orig_price, st_id=st_id)
    master_mg_ins = calc_blizzard_master_teammate_insurance_ev(
        state, source="minigame", tier_bucket=mg_bucket, strategy=strategy
    )
    total_ev = round(stat_ev + mate_ev + master_mg_ins, 1)

    disc_tag = f"折{price}金" if price < orig_price else f"{price}金"
    return total_ev, short_name, disc_tag


def estimate_blind_sunday_minigame_ev(
    state: dict,
    strategy: dict,
    disc_active: bool = False,
    *,
    budget: Optional[int] = None,
    keep_gold_fn=None,
):
    """
    精确估算周日未开牌 3 选 1 街机池的期望 EV：
    依据实机日志 weight_distribution = {简单: 45%, 普通: 30%, 困难: 25%} 且 6 维等概率随机出 3 台，
    按独立同分布 3 选 1 最大值精确分布 E[max(X1, X2, X3)] = Σ ev_i * (F_i^3 - F_{i-1}^3) 计算；
    - 不传 budget 时保持旧签名返回 float（向后兼容）；
    - 传入 budget 时，自动感知皆川(1017)降价、过滤买得起机台并按净收益做 O(K) 顺序统计量 CDF 差分，返回 (exp_ev, exp_cost)。
    """
    arch_k, _, _ = _fast_strategy_archetype(strategy)
    mg_prof = calc_minigame_lineup_profile(state, strategy) if arch_k == "minigame" else None
    flat_disc = int(mg_prof.get("price_discount", 0)) if (mg_prof and budget is not None) else 0

    p1 = max(10, (30 if disc_active else 60) - flat_disc)
    p2 = max(15, (40 if disc_active else 80) - flat_disc)
    p3 = max(20, (50 if disc_active else 100) - flat_disc)
    tiers = (
        ((1, 7, 10, 19, 31, 34), p1, 0.45 / 6.0),
        ((2, 8, 11, 20, 32, 35), p2, 0.30 / 6.0),
        ((3, 9, 12, 21, 33, 36), p3, 0.25 / 6.0),
    )

    if budget is None:
        outcomes: list[tuple[float, float]] = []
        for gids, p_cost, prob in tiers:
            for gid_k in gids:
                ev_k = calc_minigame_dynamic_ev(gid_k, p_cost, 0, state, strategy, _mg_profile=mg_prof)[0]
                outcomes.append((ev_k, prob))
        outcomes.sort(key=lambda x: x[0])
        cdf_prev = 0.0
        exp_max = 0.0
        for ev_k, prob in outcomes:
            cdf_cur = min(1.0, cdf_prev + prob)
            exp_max += ev_k * (cdf_cur ** 3 - cdf_prev ** 3)
            cdf_prev = cdf_cur
        # 附带少量队友驻留期望 +3.2
        return round(exp_max + 3.2, 1)

    bud = max(0, int(budget))
    if bud < p1:
        return 0.0, 0.0

    # 预计算 3 档价格对应的边际金价机会成本（O(3) 而非 O(18)）
    kg_base = keep_gold_fn(bud) if keep_gold_fn is not None else None
    opp_by_price: dict[int, float] = {}
    for p_cost in (p1, p2, p3):
        if p_cost <= bud:
            if kg_base is not None:
                opp_by_price[p_cost] = kg_base - keep_gold_fn(bud - p_cost)
            else:
                opp_by_price[p_cost] = p_cost * 0.35

    ranked: list[tuple[float, float, float, float]] = []  # (net_k, ev_k, cost_k, prob)
    unafford_prob = 0.0
    for gids, p_cost, prob in tiers:
        if p_cost > bud:
            unafford_prob += prob * len(gids)
            continue
        opp_c = opp_by_price[p_cost]
        for gid_k in gids:
            ev_k = calc_minigame_dynamic_ev(gid_k, p_cost, 0, state, strategy, _mg_profile=mg_prof)[0]
            ranked.append((ev_k - opp_c, ev_k, float(p_cost), prob))

    if not ranked:
        return 0.0, 0.0

    ranked.sort(key=lambda x: x[0])
    cdf_prev = min(1.0, unafford_prob)
    exp_ev = 0.0
    exp_cost = 0.0
    for _, ev_k, cost_k, prob in ranked:
        cdf_cur = min(1.0, cdf_prev + prob)
        w_pick = (cdf_cur ** 3) - (cdf_prev ** 3)
        exp_ev += ev_k * w_pick
        exp_cost += cost_k * w_pick
        cdf_prev = cdf_cur

    p_any_afford = max(0.0, 1.0 - (min(1.0, unafford_prob) ** 3))
    return round(exp_ev + 3.2 * p_any_afford, 1), round(exp_cost, 1)


def calc_shop_bond_item_ev(
    iid: int,
    price: int,
    state: dict,
    trammel_override: dict = None,
    strategy: Optional[dict] = None,
) -> dict:
    """
    基于 supactor_dict 实时器材熟练度 (0..100) 与本局剩余训练回合数，
    精确计算商店『全器材熟练+5/+10/+15』(1113/1111/1112) 的动态有效属性当量 (EV)（v0.10.2 离散台阶校准）：
    - 区分 NON_CRIT_EQUIPMENT_IDS（哨子 11004 单独走 70/100 里程碑；其余不可暴击器材计 0 EV）；
    - 可暴击器材按每训固定 +13 离散台阶为主值 + 15% 空转垫步残值计价，剩余回合来不及满彩自动归零；
    - 已满 100 熟练的器材溢出部分计 0 EV，并统计实际减少的满彩点击次数 saved_clicks。
    """
    meta = _get_store_item_meta(iid, state) or {}
    gain = int(meta.get("trammel_gain", 5))
    rem_turns = get_remaining_trains(state)
    if rem_turns <= 0:
        return {"ev": 0.0, "eff_total": 0, "maxed_new": 0, "saved_clicks": 0, "w_gain": 0, "tag": "末周0训"}

    w_strat = (strategy or {}).get("weights") or {}
    raw_map = trammel_override if trammel_override is not None else (
        state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
    )
    card_to_cfg = state.get("supactor_card_to_cfg", {})

    if raw_map:
        m_eff = float(_count_maxed_crit_cards(raw_map, card_to_cfg, state=state))
        eff_total = 0
        maxed_new = 0
        saved_clicks = 0
        w_gain = 0
        ev_sum = 0.0
        whistle_tag = ""
        ordered_items = sorted(
            raw_map.items(),
            key=lambda kv: (
                1 if _is_non_crit_equip(int(card_to_cfg.get(kv[0], kv[0])), state) else 0,
                -min(100, max(0, int(kv[1]))),
            ),
        )
        step_click_shop = 20 if 421 in (state.get("active_states") or set()) else 13
        for k_id, cur_t in ordered_items:
            cfg_id = card_to_cfg.get(k_id, k_id)
            cur_v = min(100, max(0, int(cur_t)))
            if cur_v >= 100:
                continue
            eff_g = min(gain, 100 - cur_v)
            eff_total += eff_g
            new_v = cur_v + eff_g
            if not _is_non_crit_equip(int(cfg_id), state):
                if new_v >= 100:
                    maxed_new += 1
                n_before = -(-max(0, 100 - cur_v) // step_click_shop)
                n_after = -(-max(0, 100 - new_v) // step_click_shop)
                saved_clicks += max(0, n_before - n_after)
            if int(cfg_id) == 11004 and not is_blizzard_chapter(state):
                w_gain = eff_g
            ev_k, w_tag_k = _eval_single_card_trammel_gain_ev(
                cfg_id, cur_v, eff_g, rem_turns, state, w_strat,
                already_maxed_crit_cnt=m_eff,
                whistle_70_ev=8.0, whistle_100_ev=10.0,
                strategy=strategy,
            )
            ev_sum += ev_k
            if w_tag_k:
                whistle_tag = w_tag_k
            m_eff += _trammel_comp_increment(cfg_id, cur_v, eff_g, state=state)

        ev = round(ev_sum, 1)
        tag_parts = [f"+{eff_total}熟"]
        if saved_clicks > 0:
            tag_parts.append(f"省{saved_clicks}训")
        elif maxed_new == 0 and not whistle_tag:
            tag_parts.append("省0训")
        if whistle_tag:
            tag_parts.append(whistle_tag)
        elif maxed_new > 0:
            tag_parts.append(f"满{maxed_new}张")
        return {
            "ev": ev,
            "eff_total": eff_total,
            "maxed_new": maxed_new,
            "saved_clicks": saved_clicks,
            "w_gain": w_gain,
            "tag": "·".join(tag_parts),
        }

    approx_one = calc_equip_trammel_option_ev(45, gain, rem_turns, w_strat, fractional_step=True)["ev"]
    small_disc = 0.75 if gain < 10 else 1.0
    eff_total = 5 * gain
    ev = round((4.0 * approx_one * small_disc) + gain * 0.45 * min(1.0, rem_turns / 20.0), 1)
    return {"ev": ev, "eff_total": eff_total, "maxed_new": 0, "saved_clicks": 0, "w_gain": gain, "tag": f"约+{eff_total}熟"}


def _get_passive_sat_allowance(
    state: dict,
    strategy: Optional[dict] = None,
    *,
    include_friday_nogami: bool = True,
) -> float:
    """
    计算每周固定被动金币补助（周六补助状态 + 非训练流和泉/野上周期进账）：
    - 状态补助（全流派通用）：state_id=324(+120) / 492(+110) / 323(+80) / 322(+40)；
    - 角色固有周期进账（仅在显式非训练流策略时叠加，严守 training_flow / strategy=None 0.000 零漂移）：
      * 1004 和泉香织：每周六 +25..40（2★ 心结 10042 再 +20），按主控 1.0 / 陪练 Lv1..5 (0.70..0.90) 折算；
      * 1037 野上泷：每周五额外出行 +15..25，按主控 / 陪练折算（include_friday_nogami=False 时不用于抵扣周六 #82 底仓）。
    """
    act_st = state.get("active_states") or ()
    base_sat = (
        140.0
        if 502 in act_st
        else (
            120.0
            if 324 in act_st
            else (110.0 if 492 in act_st else (80.0 if 323 in act_st else (40.0 if 322 in act_st else 0.0)))
        )
    )
    # 雪原餐车 Lv.3 常驻被动（9910303→9406513）：此后每个周六开局自动固定 +30 金（严守老剧本 ch5 零变更）
    if is_blizzard_chapter(state) and _blizzard_has_building_lv(state, 22, 3):
        base_sat += float(BLIZZARD_BUILDING_LV3_PASSIVES[22]["sat_gold_bonus"])
    arch_key, _, _ = _fast_strategy_archetype(strategy)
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
    sat_allow = int(round(_get_passive_sat_allowance(state, strategy=strategy)))
    has_nogami = _has_nogami_in_lineup(state)

    task_reserve = 0
    gold_task = state.get("active_gold_task")
    if (
        gold_task
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    ):
        deadline_r = int(gold_task.get("deadline_round", 31) or 31)
        target = int(gold_task.get("target", 650) or 650)
        passive_match = sum(70 for mr in (8, 15, 29) if exp_r <= mr <= deadline_r)
        passive_sat = sum(sat_allow for sr in (6, 13, 20, 27) if exp_r < sr <= deadline_r) if sat_allow > 0 else 0
        passive_camp = 30 if exp_r < 10 <= deadline_r else 0
        task_reserve = max(0, target - passive_match - passive_sat - passive_camp)

    note_reserve = 0
    is_bliz_res = is_blizzard_chapter(state)
    if is_bliz_res and int(state.get("chapter_cfg_id", 7) or 7) == 7 and exp_r >= 41:
        return (task_reserve, "650金任务") if task_reserve > 0 else (0, "")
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
        return task_reserve, "650金任务"
    if note_reserve > 0:
        return note_reserve, "攒120金笔记"
    return 0, ""


def calc_weekday_shop_potion_reserve(
    state: dict,
    scored_cmds: Optional[list] = None,
) -> tuple[int, str]:
    """
    计算平日商店中「本周剩余连训几乎必然需要喝掉的同店救命稳药」现金流预留金 (reserve_gold, reason)：
    - 独立于 get_weekday_gold_reserve()（后者管跨周 120 金笔记 / 650 金任务底仓，买药本身可花该预算）；
    - 仅约束平日非省体/非急救类大件（器材指导书/教程、同心护符、器材手册等），防止周二/周三买完 130 金书后
      手头余额打穿同店 70 金精力饮料++，导致次日断体买不起药被迫休息或训练失败；
    - 即使持有周六 +110 金补助（R34 才发），周三 R31 仍救不了急，故此处按「周六发钱前」纯现金流判定。
    """
    if state.get("round_type", 1) != 1:
        return 0, ""
    store_items = state.get("store_items") or []
    if not store_items:
        return 0, ""
    exp_r = infer_exp_round(state)
    is_bliz_pr = is_blizzard_chapter(state)
    if is_bliz_pr:
        if int(state.get("chapter_cfg_id", 7) or 7) == 7 and exp_r >= 40:
            return 0, ""
        if exp_r >= 46 or exp_r in (9, 15, 29, 43, 44):
            return 0, ""
    elif exp_r >= 46 or exp_r in (8, 9, 15, 29, 36, 43, 44):
        return 0, ""

    gold = int(state.get("gold", 0) or 0)
    ps = int(state.get("ps", 130) or 0)
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1  # 0=周一..4=周五
    has_sat = has_doumeki_in_lineup(state)

    if exp_r >= 43:
        rem_normal = 1 if exp_r == 44 else 0
        rem_sat = 1 if (has_sat and exp_r < 46) else 0
    else:
        rem_normal = max(0, 4 - day_idx)
        rem_sat = 1 if has_sat else 0

    if (rem_normal + rem_sat) <= 0:
        return 0, ""

    # 货架上存在买得起的无负属性稳定补体药（排除 50% 赌狗怪味饮料与扣属性苦味饮料）
    safe_pots = []
    for it in store_items:
        if not is_store_item_buyable(it):
            continue
        meta = _get_store_item_meta(it.get("id"), state)
        if (
            not meta
            or meta.get("cat") != "stamina"
            or meta.get("is_gamble")
            or int(meta.get("stat_delta", 0) or 0) < 0
        ):
            continue
        pot_ps, _ = get_store_potion_effective_ps(meta, state)
        pot_price = int(it.get("price", 0) or 0)
        if pot_ps > 0 and 0 < pot_price <= gold:
            safe_pots.append((pot_price, pot_ps, meta.get("name", "精力药")))
    if not safe_pots:
        return 0, ""

    sched_ctx = get_upcoming_schedule_context(state)
    next_heal = int(sched_ctx.get("weekday_next_turn_heal", 0) or 0)

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    if best_train and best_train.get("cmd"):
        cur_burn = max(0, -int(best_train["cmd"].get("ps", -22) or 0))
    else:
        cur_burn = 30 if ((22 <= exp_r <= 25) if is_bliz_pr else (22 <= exp_r <= 26)) else 22

    act_st = state.get("active_states", set())
    milk_mult = 0.55 if (303 in act_st or 304 in act_st) else 1.0
    per_turn_burn = (30 if ((22 <= exp_r <= 25) if is_bliz_pr else (22 <= exp_r <= 26)) else 22) * milk_mult

    # 仅防范近 1~2 训内的真实刚性断体（避免周二满体 130 被机械连扣 4 训误锁 50~70 金药钱；
    # 周二/周三起还有 6 号意识回体与随机回体事件缓冲，只需确保「次日不破线」且「近 2 训后不明显跌穿安全线」）
    lineup_th, _ = get_lineup_ps_threshold(state)
    safe_floor = max(55, int(lineup_th or 0))
    ps_after_cur = ps + next_heal - cur_burn
    near_normal = min(rem_normal, 1)
    near_sat = 1 if (rem_normal == 0 and rem_sat > 0) else 0
    proj_end_ps = ps_after_cur - int(round(near_normal * per_turn_burn)) - near_sat * 5
    if ps_after_cur >= safe_floor and proj_end_ps >= safe_floor - 5:
        return 0, ""

    deficit = max(safe_floor - ps_after_cur, safe_floor - proj_end_ps)
    # 优先预留足够覆盖缺口（至少 45 体档或最大可用档）里最便宜的稳药，确保关键时刻买得起
    need_pot_ps = min(deficit, 45)
    enough_pots = [p for p in safe_pots if p[1] >= need_pot_ps]
    chosen = min(enough_pots, key=lambda x: (x[0], -x[1])) if enough_pots else min(safe_pots, key=lambda x: (x[0], -x[1]))
    return chosen[0], f"留药钱({chosen[2]})"


def eval_shop_bond_buy_advice(
    iid: int,
    price: int,
    state: dict,
    trammel_override: dict = None,
    strategy: Optional[dict] = None,
) -> dict:
    """
    统一商店『器材手册 / + / ++』(1113/1111/1112) 的平日/HUD/顶栏购买建议判据（v0.10.2）：
    - 动态按周次与金币余量计算真实金币机会成本（W1~W4: 0.48/0.40 EV/金，W5~W6: 0.38/0.32 EV/金），
      未达标 650 金任务或买完将跌破本周 120 金彩蛋笔记底仓时自动暂缓推荐；
    - 要求单位性价比 ev/price 与净赚 net_ev 双重达标，禁止单卡满彩或推哨跨线绕过亏本校验。
    """
    b_info = calc_shop_bond_item_ev(iid, price, state, trammel_override=trammel_override, strategy=strategy)
    ev = float(b_info.get("ev", 0.0) or 0.0)
    p = max(1, int(price or 0))
    ev_per_gold = ev / p
    exp_r = infer_exp_round(state)
    week_no = min(7, (exp_r - 1) // 7 + 1)
    gold = int(state.get("gold", 0) or 0)

    gold_task = state.get("active_gold_task")
    has_gold_task = bool(
        gold_task
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    )
    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    pot_reserve, _ = calc_weekday_shop_potion_reserve(state)
    breaks_reserve = (gold - p) < (gold_reserve + pot_reserve)
    arch_key_bond, _, _ = _fast_strategy_archetype(strategy)
    if arch_key_bond == "training":
        if week_no <= 4:
            gold_unit_ev = 0.40 if gold >= 240 else 0.48
        elif week_no <= 6:
            gold_unit_ev = 0.32 if gold >= 240 else 0.38
        else:
            gold_unit_ev = 0.25
        gold_opp = p * gold_unit_ev
    else:
        gold_opp = (
            calc_keep_gold_ev(gold, state, strategy=strategy)
            - calc_keep_gold_ev(max(0, gold - p), state, strategy=strategy)
        )
        gold_unit_ev = round(gold_opp / p, 3)

    net_ev = round(ev - gold_opp, 1)
    has_milestone = (
        (int(b_info.get("maxed_new", 0) or 0) > 0)
        or ("哨➔" in str(b_info.get("tag") or ""))
        or ("灯➔" in str(b_info.get("tag") or ""))
    )

    recommend = False
    level = ""
    if int(b_info.get("eff_total", 0) or 0) > 0 and not has_gold_task and not breaks_reserve:
        if ev_per_gold >= 0.90 and net_ev >= 25.0:
            recommend = True
            level = "必买"
        elif (ev_per_gold >= 0.65 and net_ev >= 14.0) or (has_milestone and ev_per_gold >= 0.62 and net_ev >= 8.0):
            recommend = True
            level = "推荐"

    return {
        "recommend": recommend,
        "level": level,
        "ev": ev,
        "net_ev": net_ev,
        "ev_per_gold": round(ev_per_gold, 2),
        "gold_unit_ev": gold_unit_ev,
        "b_info": b_info,
    }


def calc_shop_facility_item_ev(iid: int, price: int, state: dict, strategy: dict, cur_lv_override: int | None = None) -> dict:
    """计算商店『训练设施直升书I/II』(13010..18020, +1/+2级) 的 P5 同口径动态复利 EV。"""
    return calc_shop_facility_book_p5_ev(iid, state, strategy, cur_lv_override=cur_lv_override)


_DEFAULT_STRATEGY_CACHE: Optional[dict] = None


def _get_default_strategy() -> dict:
    """惰性缓存默认 training_flow 策略，确保未显式传 strategy 的平日商店入口与周末 DP 权重 100% 同源。"""
    global _DEFAULT_STRATEGY_CACHE
    if _DEFAULT_STRATEGY_CACHE is None:
        try:
            _DEFAULT_STRATEGY_CACHE = load_strategy()
        except Exception:
            _DEFAULT_STRATEGY_CACHE = {}
    return _DEFAULT_STRATEGY_CACHE


def eval_shop_facility_buy_advice(
    iid: int,
    price: int,
    state: dict,
    strategy: Optional[dict] = None,
    scored_cmds: Optional[list] = None,
    cur_lv_override: Optional[int] = None,
) -> dict:
    """
    [待测 · EV 推荐行为改动 · 下一大版本暂不推公开仓]
    统一商店『训练设施直升书I/II』(13010..18020) 的平日/HUD/顶栏购买建议判据：
    - 复用 P5 设施复利模型 calc_shop_facility_book_p5_ev() 与周末 DP 同源非线性边际金价 calc_keep_gold_ev()；
    - 严守 650 金任务、120 金彩蛋笔记底仓 (get_weekday_gold_reserve) 与本周剩余连训刚需稳药预留金 (calc_weekday_shop_potion_reserve)；
    - 要求净收益 net_ev >= 3.0 才推荐（>= 12.0 标「必买」），防止边缘抖动与跨周底仓击穿。
    """
    meta = _get_store_item_meta(iid, state) or {}
    p = max(1, int(price or 0))
    gold = int(state.get("gold", 0) or 0)
    if meta.get("cat") != "facility" or int(price or 0) <= 0:
        return {
            "recommend": False,
            "level": "",
            "ev": 0.0,
            "net_ev": 0.0,
            "gold_opp": 0.0,
            "f_info": {"ev": 0.0, "eff_lv": 0, "rem_non_beach": 0, "tag": ""},
        }

    strat_eff = strategy if strategy is not None else _get_default_strategy()
    f_info = calc_shop_facility_book_p5_ev(iid, state, strat_eff, cur_lv_override=cur_lv_override)
    f_ev = float(f_info.get("ev", 0.0) or 0.0)
    eff_lv = int(f_info.get("eff_lv", 0) or 0)
    exp_r = infer_exp_round(state)

    gold_task = state.get("active_gold_task")
    has_gold_task = bool(
        gold_task
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    )
    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    pot_reserve, _ = calc_weekday_shop_potion_reserve(state, scored_cmds=scored_cmds)
    breaks_reserve = (gold < p) or ((gold - p) < (gold_reserve + pot_reserve))

    gold_opp = round(
        calc_keep_gold_ev(gold, state, strategy=strategy)
        - calc_keep_gold_ev(max(0, gold - p), state, strategy=strategy),
        2,
    )
    net_ev = round(f_ev - gold_opp, 1)

    recommend = False
    level = ""
    if eff_lv > 0 and f_ev >= 4.0 and not has_gold_task and not breaks_reserve and net_ev >= 3.0:
        recommend = True
        level = "必买" if net_ev >= 12.0 else "推荐"

    return {
        "recommend": recommend,
        "level": level,
        "ev": f_ev,
        "net_ev": net_ev,
        "gold_opp": gold_opp,
        "f_info": f_info,
    }


def _eval_keep_gold_pw4(
    g: float,
    c0: float,
    c1: float,
    c2: float,
    r0: float,
    r1: float,
    r2: float,
    r3: float,
    pot_reserve: float = 0.0,
) -> float:
    """
    计算四段凹折线留金价值；当传入低体药费挤出量 pot_reserve > 0 时，将第一段底仓右移至 c0' = c0 + pot_reserve
    并减去常数偏移 Δ = F_shift(c0') - F_base(c0')：
    - 对 g >= c0' 且 c0' <= c1：精确与基准曲线重合（钱够买下周药且不跌穿 120 金底仓，零惩罚）；
    - 对 g < c0'：平滑扣减 (r0 - r1) * min(pot_reserve, c0' - g)（低体且低金被下周药费挤穿 120 金底仓）；
    - 关于 g 严格单调递增、全局严格凹（常数平移不改导数与二阶差分）、整数网格零离散锯齿；
    - 关于 end_ps 单调非减（绝不奖励低体）。
    """
    def _pw4(x: float, k0: float, k1: float, k2: float) -> float:
        g0 = min(x, k0)
        g1 = max(0.0, min(x, k1) - k0)
        g2 = max(0.0, min(x, k2) - k1)
        g3 = max(0.0, x - max(k2, k1))
        return g0 * r0 + g1 * r1 + g2 * r2 + g3 * r3

    if pot_reserve <= 0.0 or c0 <= 0.0 or r0 <= r1:
        return round(_pw4(g, c0, c1, c2), 2)
    c0_eff = c0 + pot_reserve
    c1_eff = max(c1, c0_eff)
    c2_eff = max(c2, c1_eff)
    shift_offset = _pw4(c0_eff, c0_eff, c1_eff, c2_eff) - _pw4(c0_eff, c0, c1, c2)
    return round(_pw4(g, c0_eff, c1_eff, c2_eff) - shift_offset, 2)


def _is_ch6_snow_lantern_reachable(state: dict, exp_r_now: int) -> bool:
    """
    判定雪原大师 ch6 R36 雪灯祭（9903300）是否已触发或仍可达（老剧本 ch5 / 普通模式 ch7 恒返 False）：
    - 已触发雪灯祭（witch_burst 或 9903300 在 active_states）恒为 True；
    - W5 周末 (R34/R35，0 升温)：R36 暴风雪先判 cur_temp >= -20°C 后扣 -10°C，严格以 cur_temp >= -20 为准；
    - W5 平日 (R29~R33)：按当前温度 + 剩余平日贪心升温上限（含 1 级小灯容错）判定是否可达 -20°C；
    - W4 (R22~R28)：扣 R29 赛后降温 -15°C 后，结合至 R33 剩余平日升温上限判定是否可达 -20°C。
    """
    if not (is_blizzard_chapter(state) and int(state.get("chapter_cfg_id", 7) or 7) == 6):
        return False
    act_st = state.get("active_states") or set()
    if bool(state.get("witch_burst")) or (9903300 in act_st):
        return True
    if exp_r_now >= 36:
        return False
    cur_temp = _get_blizzard_temperature(state)
    if exp_r_now >= 34:
        return cur_temp >= -20
    if cur_temp >= -20 and exp_r_now >= 29:
        return True
    future_wd = [r for r in _BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 if exp_r_now <= r <= 33]
    if not future_wd:
        return cur_temp >= -20
    max_heat = _estimate_blizzard_max_future_heat(state, future_wd)
    if exp_r_now >= 29:
        return (cur_temp + max_heat + 4.0) >= -20.0
    if exp_r_now >= 22:
        # 跨 R29 比赛降温 -15°C，并保留温泉/小灯拉温余量
        return (cur_temp - 15.0 + max_heat + 10.0) >= -20.0
    return True


def _calc_ch6_snow_lantern_keep_gold_ev(
    g: float,
    *,
    week_no: int,
    arch_key: str,
    arch_gold_mult: float,
    sat_allow: float,
    need_120: float,
    note_egg_done: bool,
    pot_reserve: float,
    high_sat_printer: bool,
    fest_reachable: bool,
    witch_active: bool,
    sppa_b2: int,
    ammo_cap: float = 240.0,
    deep_cap_w14: float = 240.0,
    deep_cap_w5: float = 240.0,
    high_mult_eng: bool = False,
) -> Optional[float]:
    """
    雪原大师 ch6 雪灯祭跨周留金四段凹折线（全部经 _eval_keep_gold_pw4 与两位小数斜率构造，确保全局单调且整数网格严格凹）：
    1) W5 (week_no == 5, 雪灯祭可达)：R36 暴风雪 +0 金且触发 R36~R42 三系 PPA +30%，首段核心弹药仓 (0~360 金)
       锚定次日 W6 紫书+/专属+ 效率 (100+exp_w6_ppa)/250 (r1 ∈ [0.58, 0.64])，稳拦过 1200 的 W5 130 金 秘籍++
       (0.554 / 叠 eff66 0.608) 以及蓝/紫书，同时在中段溢仓泄洪区 (360~600 金, r2 ∈ [0.50, 0.54]) 与短板双倍维
       (1.108) 精准放行 ++ 大件防爆仓；
    2) W4 (week_no == 4, 雪灯祭可达)：对齐 W5 雪灯祭前瞻下界，防止餐车早升 Lv5 (PPA>=20%) 提前开闸漏买 45~100 金普/紫书；
    3) W6 (week_no == 6, 雪灯祭生效中)：反映 R43 进入决赛周失去 +30% 雪灯祭 PPA 的真实回落，保留 0~80 金买药缓冲后
       将 W6->W7 斜率下调至 W7 真实无祭 PPA 水平 (0.34~0.38 / 0.28~0.32 / 0.16~0.20)，鼓励在 R41/R42 黄金窗吃干抹净。
    """
    # 1B. W6 雪灯祭生效中 -> 进 W7 (R43 立刻失 -30% PPA)
    if week_no == 6 and witch_active:
        if g <= 0.0:
            return 0.0
        passive_w7 = 210.0 + sat_allow
        base_w7_ppa = max(0, int(sppa_b2) - 30)
        ppa_adj = min(0.04, max(0.0, round(base_w7_ppa * 0.0012, 2)))
        c0 = 80.0
        if arch_key == "store":
            c1 = max(c0, 560.0 - passive_w7)
            c2 = max(c1, 880.0 - passive_w7)
            r0 = round(0.44 + ppa_adj * 0.5, 2)
            r1 = round(0.40 + ppa_adj, 2)
            r2 = round(0.34 + ppa_adj, 2)
            r3 = round(0.20 + ppa_adj, 2)
        elif arch_key == "gacha":
            c1 = max(c0, 460.0 - passive_w7)
            c2 = max(c1, 780.0 - passive_w7)
            r0 = round(0.40 + ppa_adj * 0.5, 2)
            r1 = round(0.36 + ppa_adj, 2)
            r2 = round(0.30 + ppa_adj, 2)
            r3 = round(0.18 + ppa_adj, 2)
        else:  # training / minigame
            c1 = max(c0, 440.0 - passive_w7)
            c2 = max(c1, 760.0 - passive_w7)
            r0 = round(0.38 + ppa_adj * 0.5, 2)
            r1 = round(0.34 + ppa_adj, 2)
            r2 = round(0.28 + ppa_adj, 2)
            r3 = round(0.16 + ppa_adj, 2)
        r0 = max(r0, r1)
        r1 = max(r1, r2)
        r2 = max(r2, r3)
        return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3)

    if week_no not in (4, 5):
        return None

    sat_deduct = sat_allow if high_sat_printer else 0.0
    has_note_floor = (not note_egg_done) and (need_120 > 0.0)
    pr_eff = 0.0 if (note_egg_done or high_sat_printer or need_120 <= 0.0) else pot_reserve

    # 1D. W5 无雪灯祭（fest_reachable=False，非扭蛋流）：
    # 大师 ch6 在 R36 暴风雪无 +70 比赛金，且后续仍有 W6 商店 + W6 周末街机/扭蛋 + W7 双店 (store 14+23)；
    # 严禁回落到老剧本 W5 的 0.38/0.26/0.14（与 W6 的 0.40/0.35/0.22 跨周倒挂并把钱包掏空连药都不买），
    # 改为：首段 0~120 金护住 W6 流动底仓（周中买药+周末街机/扭蛋），中后段与 W6 无祭曲线平滑衔接（零倒挂）。
    if week_no == 5 and (not fest_reachable) and arch_key != "gacha":
        c0_base = max(0.0, 120.0 - sat_deduct)
        c0 = max(need_120, c0_base) if has_note_floor else c0_base
        if arch_key == "store":
            c1 = max(c0 + 140.0, 400.0 - sat_deduct)
            c2 = max(c1 + 260.0, 780.0 - sat_deduct)
            r0 = 1.08 if has_note_floor else 0.58
            return _eval_keep_gold_pw4(g, c0, c1, c2, r0, 0.52, 0.44, 0.28, pot_reserve=pr_eff)
        if arch_key == "minigame":
            c1 = max(c0 + 120.0, 280.0 - sat_deduct)
            c2 = max(c1 + 240.0, 620.0 - sat_deduct)
            r0 = 0.82 if has_note_floor else 0.50
            return _eval_keep_gold_pw4(g, c0, c1, c2, r0, 0.44, 0.37, 0.23, pot_reserve=pr_eff)
        # training 无雪灯祭 W5 锚定（严格 >= W6 的 0.40/0.35/0.22，同时显著低于雪灯祭可达的 0.52/0.46/0.26）
        c1 = max(c0 + 120.0, 260.0 - sat_deduct)
        c2 = max(c1 + 240.0, 600.0 - sat_deduct)
        r0 = round((0.76 if has_note_floor else 0.50) * arch_gold_mult, 2)
        r1 = min(r0, round(0.42 * arch_gold_mult, 2))
        r2 = min(r1, round(0.36 * arch_gold_mult, 2))
        r3 = min(r2, round(0.22 * arch_gold_mult, 2))
        return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)

    if (not fest_reachable) and arch_key != "gacha":
        return None

    exp_w6_ppa = int(sppa_b2) + (0 if witch_active else 30)
    w6_purple_eff = (100.0 + exp_w6_ppa) / 250.0
    # 2026-12-26 校准：W5 训练流雪灯祭可达首段核心弹药仓锚定次日 W6 紫书+/专属+ 效率 (100+exp_w6_ppa)/250，
    # 上限放宽至 0.72 避免高餐车+eff66 (sppa>=30%) 时 W5/W4 留金线被硬封顶截断而与当周商店效率倒挂：
    # - sppa=20% (exp_w6=50%) 保持 r1=0.60 / r2=0.50（稳拦蓝/紫书，422+ 高金段仍放行 130 金 ++ 书 0.554）；
    # - sppa=37% (exp_w6=67%) 升至 r1=0.67 / r2=0.57（稳拦 0.567 奇妙紫书+，放行 0.90 盲盒三明治与真溢出爆仓）；
    # - 训练流高额印钞机 (sat_allow>=80) 按 50% 温和折抵仓位（上限 80 金），防 +140 金周补助过早压穿核心仓。
    sat_deduct_tr = min(80.0, sat_allow * 0.5) if high_sat_printer else 0.0
    r1_w5_tr = min(0.72, max(0.58, round(w6_purple_eff, 2)))
    r2_w5_tr = min(0.62, max(0.50, round(r1_w5_tr - 0.10, 2)))
    r3_w5_tr = 0.28

    # 1A. W5 雪灯祭可达 -> 留金进 W6 黄金窗
    if week_no == 5:
        if arch_key == "store":
            c0 = need_120 if has_note_floor else 0.0
            c1 = max(c0 + 120.0, 460.0 - sat_deduct)
            c2 = max(c1 + 220.0, 740.0 - sat_deduct)
            r1 = min(0.78, max(0.66, round(r1_w5_tr + 0.06, 2)))
            r2 = max(0.56, round(r1 - 0.10, 2))
            r3 = 0.30
            r0 = max(1.08, round(r1 + 0.40, 2)) if has_note_floor else r1
            return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
        if arch_key == "gacha":
            # 雪原大师 ch6 W5 扭蛋流：W6 营舍 Lv9~10 (gPPA 55%->70%) + 野上 R40+R41+R42 三天连抽真实消化 600~900+ 金
            # （无论是否进雪灯祭，仅对雪灯祭可达加 +0.04 溢价；高额每周补助只温和折抵仓位不砸穿斜率）
            sat_deduct_g5 = min(140.0, sat_allow * 0.5) if high_sat_printer else 0.0
            c0 = need_120 if has_note_floor else 0.0
            c1 = max(c0 + 160.0, ammo_cap + 60.0, 420.0 - sat_deduct_g5)
            c2 = max(c1 + 260.0, deep_cap_w5 + 320.0, 860.0 - sat_deduct_g5)
            fest_add = 0.04 if fest_reachable else 0.0
            r1 = round((1.12 if high_mult_eng else 1.02) + fest_add, 2)
            r2 = round((0.86 if high_mult_eng else 0.78) + fest_add, 2)
            r3 = 0.42 if high_mult_eng else 0.36
            r0 = max(r1, round(r1 + 0.18, 2)) if has_note_floor else r1
            return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
        if arch_key == "minigame":
            c0 = need_120 if has_note_floor else 0.0
            c1 = max(c0 + 120.0, 380.0 - sat_deduct)
            c2 = max(c1 + 200.0, 620.0 - sat_deduct)
            r1 = min(0.74, max(0.60, round(r1_w5_tr + 0.02, 2)))
            r2 = max(0.51, round(r1 - 0.09, 2))
            r3 = 0.28
            r0 = max(0.84, round(r1 + 0.26, 2)) if has_note_floor else r1
            return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
        # training（含无印钞机与有印钞机统一护住雪灯祭核心窗口）
        c0 = need_120 if has_note_floor else 0.0
        c1 = max(c0 + 120.0 if has_note_floor else 240.0, 360.0 - sat_deduct_tr)
        c2 = max(c1 + 200.0, 600.0 - sat_deduct_tr)
        r1 = round(r1_w5_tr * arch_gold_mult, 2)
        r2 = min(r1, round(r2_w5_tr * arch_gold_mult, 2))
        r3 = min(r2, round(r3_w5_tr * arch_gold_mult, 2))
        r0 = max(r1, round(max(0.76, r1_w5_tr + 0.22) * arch_gold_mult, 2)) if has_note_floor else r1
        return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)

    # 1C. W4 (week_no == 4, 雪灯祭可达)：紧跟 W5 雪灯祭前瞻下界（仅留 0.02 跨周温和折现），
    # 彻底消除餐车早升 Lv5/Lv6 或叠 eff66 时被旧 0.56 硬封顶截断而提前漏买 0.54~0.57 紫/奇妙+ 书的问题
    r1_w4_tr = min(0.68, max(0.56, round(r1_w5_tr - 0.02, 2)))
    r2_w4_tr = min(0.60, max(0.50, round(r1_w4_tr - 0.06, 2)))
    r3_w4_tr = 0.26
    if arch_key == "store":
        c0 = need_120 if has_note_floor else 0.0
        c1 = max(c0 + 120.0, 390.0 - sat_deduct)
        c2 = max(c1 + 220.0, 670.0 - sat_deduct)
        r1 = min(0.76, max(0.64, round(r1_w4_tr + 0.08, 2)))
        r2 = max(0.54, round(r1 - 0.10, 2))
        r3 = 0.28
        r0 = max(1.20, round(r1 + 0.54, 2)) if has_note_floor else r1
        return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
    if arch_key == "gacha":
        # 雪原大师 ch6 W4 扭蛋流：严格保障各段斜率 >= W5，消除 W4->W5 跨周倒挂
        sat_deduct_g4 = min(140.0, sat_allow * 0.5) if high_sat_printer else 0.0
        c0 = need_120 if has_note_floor else 0.0
        c1 = max(c0 + 160.0, ammo_cap + 40.0, 400.0 - sat_deduct_g4)
        c2 = max(c1 + 240.0, deep_cap_w14, 800.0 - sat_deduct_g4)
        fest_add_4 = 0.04 if fest_reachable else 0.0
        r1 = round((1.14 if high_mult_eng else 1.04) + fest_add_4, 2)
        r2 = round((0.88 if high_mult_eng else 0.80) + fest_add_4, 2)
        r3 = 0.44 if high_mult_eng else 0.38
        r0 = max(r1, round(r1 + 0.20, 2)) if has_note_floor else r1
        return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
    if arch_key == "minigame":
        c0 = need_120 if has_note_floor else 0.0
        c1 = max(c0 + 100.0, 310.0 - sat_deduct)
        c2 = max(c1 + 200.0, 550.0 - sat_deduct)
        r1 = min(0.70, max(0.58, round(r1_w4_tr + 0.02, 2)))
        r2 = max(0.50, round(r1 - 0.07, 2))
        r3 = 0.26
        r0 = max(0.92, round(r1 + 0.38, 2)) if has_note_floor else r1
        return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
    # training W4
    c0 = need_120 if has_note_floor else 0.0
    c1 = max(c0 + 100.0 if has_note_floor else 220.0, 300.0 - sat_deduct_tr)
    c2 = max(c1 + 200.0, 540.0 - sat_deduct_tr)
    r1 = round(r1_w4_tr * arch_gold_mult, 2)
    r2 = min(r1, round(r2_w4_tr * arch_gold_mult, 2))
    r3 = min(r2, round(r3_w4_tr * arch_gold_mult, 2))
    r0 = max(r1, round(0.85 * arch_gold_mult, 2)) if has_note_floor else r1
    return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)


def _get_blizzard_blind_gasha_stat_mults(state: dict) -> dict[int, float]:
    """
    计算雪原周日盲盒 1~4 档扭蛋的纯属性缩放因子（老剧本 ch5 或 gasha_ppa 为空时恒返 1.0，零漂移）：
    - 保守按盲盒池中受 gasha_ppa 加成的纯属性蛋占比 0.80 折算，仅乘纯属性期望基数；
    - 严禁放大 high_roll 长期 Buff 溢价、#82/30052 笔记彩蛋与队友保险分。
    """
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return {1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0}
    g_ppa_map = state.get("gasha_ppa") or {}
    if not g_ppa_map:
        return {1: 1.0, 2: 1.0, 3: 1.0, 4: 1.0}
    out: dict[int, float] = {}
    for tier_k in (1, 2, 3, 4):
        raw_v = g_ppa_map.get(tier_k)
        if raw_v is None:
            raw_v = g_ppa_map.get(str(tier_k), 0)
        ppa_pct = max(0, int(raw_v or 0))
        out[tier_k] = 1.0 + 0.80 * (ppa_pct / 100.0)
    return out


def _build_keep_gold_precomp(state: dict, strategy: Optional[dict] = None) -> dict:
    """为单次周末 DP 预计算 calc_keep_gold_ev 的局内不变量，消除百次重复扫描 state/策略/阵容。"""
    exp_r_now = infer_exp_round(state)
    week_no = min(7, (exp_r_now - 1) // 7 + 1)
    sat_allow = _get_passive_sat_allowance(state, strategy=strategy)
    sat_for_120 = _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
    arch_info = _fast_strategy_archetype(strategy)
    is_wd_outing = (int(state.get("round_type", 2) or 2) == 1) and (exp_r_now <= 0 or exp_r_now % 7 not in (0, 6))
    note_egg_done = not _has_next_week_note_egg_window(state, week_no, is_weekday_outing=is_wd_outing)
    lineup_readers = _build_lineup_talent_readers(state) if arch_info[0] == "gacha" else None
    is_bliz_ch6 = is_blizzard_chapter(state) and int(state.get("chapter_cfg_id", 7) or 7) == 6
    if is_bliz_ch6:
        act_st_p = state.get("active_states") or set()
        ch6_witch_active = bool(state.get("witch_burst")) or (9903300 in act_st_p)
        ch6_fest_reachable = _is_ch6_snow_lantern_reachable(state, exp_r_now)
        ch6_sppa_b2 = _get_blizzard_store_eff_ppa(state, 2)
    else:
        ch6_witch_active = False
        ch6_fest_reachable = False
        ch6_sppa_b2 = 0
    return {
        "exp_r_now": exp_r_now,
        "week_no": week_no,
        "sat_allow": sat_allow,
        "sat_for_120": sat_for_120,
        "arch_info": arch_info,
        "is_wd_outing": is_wd_outing,
        "note_egg_done": note_egg_done,
        "lineup_readers": lineup_readers,
        "is_bliz_ch6": is_bliz_ch6,
        "ch6_witch_active": ch6_witch_active,
        "ch6_fest_reachable": ch6_fest_reachable,
        "ch6_sppa_b2": ch6_sppa_b2,
    }


def calc_keep_gold_ev(
    rem_gold: float,
    state: dict,
    is_final_single_weekend: bool = False,
    *,
    end_ps: Optional[int] = None,
    safe_ps_floor: Optional[int] = None,
    strategy: Optional[dict] = None,
    _precomp: Optional[dict] = None,
) -> float:
    """
    计算周末结束带入下周的留存金币真实期望价值（围绕「下周六保120金抽T0彩蛋笔记#82」、跨周时间价值一致性、
    低体入下周刚性药费挤出与闪堂电/龙宫寺角色专属心愿现金流定价）：
    - 毕业前最后周末 (R48, is_final_single_weekend=True)：后续0回合，留存金币价值为 0；
    - 周一比赛固定 +70 金规律（除第1周 R01 与第4周海滩合宿 R22 无比赛外，第2/3/5/6周的周一 R08/R15/R29/R36 均有比赛固定 +70 金）：
      * 第1、2、4、5周周末结束：下周一比赛保底 +70 金（另加周六补助 state 322/323/492）。
        因此周日结束留足 `need_120 = max(0, 120 - 70 - sat_allow)`（无补助时即 **50金**）即可保底凑够下周六 **120金** 买彩蛋笔记；
        若传入终态体力 `end_ps` 且低于下周安全底线，额外计入刚性药费挤出（防买药后跌破下周 120 金底仓）。
      * 第3周周末结束 (R21 ➔ 进入第4周海滩合宿 R22)：**海滩周一 R22 无比赛（+0金）**！
        因此必须在第3周周日结束时直接留足 **120金**（减去周六补助），才能在第4周周六 (R27) 握有 120 金防踏空彩蛋笔记！
    - 闪堂电 (1007) 炒股心愿 (state_id=396)：实机固定于 W1/W2/W3/W5 周四 (ER=4/11/18/32) 选股（W4 海滩跳过、W6 ER=39 只结算不买股），
      W2 股价最高达 200~260 金、W5 压轴档达 300~360 金，因此在 ER < 32 时抬升中段流动资金仓位与斜率，ER >= 32 自动解除。
    - 第6周周末 (R41-42)：下周固定3场比赛保底 +210 金，叠加两轮独立商店 (store_id=14+23) 按 0.40/0.35/0.22 分段递减计价；
      W1~W4 富余金币下界严格不低于 W6 对应区间，消除早周金币反不如末周值钱的跨周倒挂。
    """
    if is_final_single_weekend:
        return 0.0
    g = max(0.0, float(rem_gold))
    if g <= 0.0 and end_ps is None:
        return 0.0
    gold_task = state.get("active_gold_task")
    exp_r_now = _precomp["exp_r_now"] if _precomp is not None else infer_exp_round(state)
    deadline_r = int((gold_task or {}).get("deadline_round", 31) or 31)
    act_st = state.get("active_states", set())
    sat_allow = _precomp["sat_allow"] if _precomp is not None else _get_passive_sat_allowance(state, strategy=strategy)
    # 雪原普通模式 ch7 (43R)：R43 终战日留金价值归零；W6 周末 (R41/R42) 仅剩 R43 终店清仓，无 ch5/ch6 的 W7 三赛 +210 金
    is_bliz_now = is_blizzard_chapter(state)
    cid_now = int(state.get("chapter_cfg_id", 7) or 7)
    if is_bliz_now and cid_now == 7:
        if exp_r_now >= 43:
            return 0.0
        if exp_r_now >= 36:
            return _eval_keep_gold_pw4(g, 0.0, 260.0, 480.0, 0.34, 0.34, 0.24, 0.10)
    if _precomp is not None:
        is_bliz_ch6 = bool(_precomp["is_bliz_ch6"])
        ch6_witch_active = bool(_precomp["ch6_witch_active"])
        ch6_fest_reachable = bool(_precomp["ch6_fest_reachable"])
        ch6_sppa_b2 = int(_precomp["ch6_sppa_b2"])
    else:
        is_bliz_ch6 = is_bliz_now and (cid_now == 6)
        if is_bliz_ch6:
            ch6_witch_active = bool(state.get("witch_burst")) or (9903300 in act_st)
            ch6_fest_reachable = _is_ch6_snow_lantern_reachable(state, exp_r_now)
            ch6_sppa_b2 = _get_blizzard_store_eff_ppa(state, 2)
        else:
            ch6_witch_active = False
            ch6_fest_reachable = False
            ch6_sppa_b2 = 0
    if (
        gold_task
        and gold_task.get("status") == 1
        and exp_r_now <= deadline_r
    ):
        if g <= 0.0:
            return 0.0
        target = float(gold_task.get("target", 650))
        # 固定于 R31(第5周周三)验收：仅扣减 R31 前必拿的周一比赛 +70 金 (R08/R15/R29，海滩 R22 无比赛) 与周六补助 (R06/13/20/27)
        passive_match = sum(70.0 for mr in (8, 15, 29) if exp_r_now < mr <= deadline_r)
        passive_sat = sum(sat_allow for sr in (6, 13, 20, 27) if exp_r_now < sr <= deadline_r) if sat_allow > 0 else 0.0
        eff_target = max(0.0, target - passive_match - passive_sat)
        if eff_target > 0:
            # 达标 R31 奖励 4 天『龙宫寺集团买单』(商店/扭蛋/小游戏全 0 金，综合约 +350~500 EV，且保留全部原有金币)：
            # - 实机 4/4 局证实后续 W5 周日 + W6 + W7 两轮终店仍会花光全部现金，故超额金币斜率按后期真实购买力校准
            #   （训练流 0.32、印钞机期 0.20；非训练流按流派倍率平滑至 <=0.45），消除 W4 过线后 EV 虚低；
            # - 第 4 周末起 (exp_r_now >= 27，死线前最后周末及 R29~R31 无打工窗)：W4 周日结束后再无任何打工机会，
            #   跌破 eff_target(580金) 即 100% 痛失 4 天买单大奖，故 g >= eff_target 叠加 0/1 达标悬崖护栏
            #   pass_bonus (+280 * target/650)，彻底杜绝 602 金玩 50 金五折街机跌穿 580 金导致任务暴毙，且严格保持预算单调性；
            # - 第 4 周平日 (22 <= exp_r_now < 27)：仍有完整 W4 周末可打工补救，维持连续凹积分 [0, eff-140] 2.40 / (eff-140, eff] 1.65；
            # - 第 1~3 周 (exp_r_now < 22)：[0, eff_target] 边际 1.65。
            arch_key_gt, arch_gold_m_gt, _ = (
                _precomp["arch_info"] if _precomp is not None else _fast_strategy_archetype(strategy)
            )
            high_sat_gt = sat_allow >= 80.0 and exp_r_now >= 22
            if arch_key_gt == "training":
                excess_rate = 0.20 if high_sat_gt else 0.32
            else:
                excess_rate = 0.22 if high_sat_gt else min(0.45, round(0.32 * arch_gold_m_gt, 2))
            g_excess = max(0.0, g - eff_target)
            if exp_r_now >= 22:
                urgent_cap = max(0.0, eff_target - 140.0)
                g_urgent = min(g, urgent_cap)
                g_normal = max(0.0, min(g, eff_target) - urgent_cap)
                pass_bonus = (
                    round(280.0 * min(1.0, target / 650.0), 1)
                    if (exp_r_now >= 27 and g >= eff_target)
                    else 0.0
                )
                return round(g_urgent * 2.40 + g_normal * 1.65 + g_excess * excess_rate + pass_bonus, 2)
            g_toward = min(g, eff_target)
            return round(g_toward * 1.65 + g_excess * excess_rate, 2)
    exp_r = exp_r_now
    week_no = _precomp["week_no"] if _precomp is not None else min(7, (exp_r - 1) // 7 + 1)
    arch_key, arch_gold_mult, _ = _precomp["arch_info"] if _precomp is not None else _fast_strategy_archetype(strategy)
    if arch_key != "training":
        # 三大非训练流分阶段四段凹折线（全部通过 _eval_keep_gold_pw4 构造，严格满足 0<=c0<=c1<=c2 与 r0>=r1>=r2>=r3>0，
        # 所有斜率精确到两位小数保证整数网格离散凹性 0 锯齿；训练流路径下方 100% 原样保留零漂移）
        if week_no >= 6:
            if g <= 0.0:
                return 0.0
            if is_bliz_ch6 and week_no == 6 and ch6_witch_active:
                ch6_w6_nt = _calc_ch6_snow_lantern_keep_gold_ev(
                    g,
                    week_no=6,
                    arch_key=arch_key,
                    arch_gold_mult=arch_gold_mult,
                    sat_allow=sat_allow,
                    need_120=0.0,
                    note_egg_done=True,
                    pot_reserve=0.0,
                    high_sat_printer=False,
                    fest_reachable=True,
                    witch_active=True,
                    sppa_b2=ch6_sppa_b2,
                )
                if ch6_w6_nt is not None:
                    return ch6_w6_nt
            passive_w7 = 210.0 + sat_allow
            if arch_key == "store":
                c1 = max(0.0, 680.0 - passive_w7)
                c2 = max(c1, 1020.0 - passive_w7)
                return _eval_keep_gold_pw4(g, 0.0, c1, c2, 0.52, 0.52, 0.44, 0.28)
            if arch_key == "gacha":
                c1 = max(0.0, 560.0 - passive_w7)
                c2 = max(c1, 900.0 - passive_w7)
                return _eval_keep_gold_pw4(g, 0.0, c1, c2, 0.50, 0.50, 0.40, 0.24)
            # minigame
            c1 = max(0.0, 510.0 - passive_w7)
            c2 = max(c1, 850.0 - passive_w7)
            return _eval_keep_gold_pw4(g, 0.0, c1, c2, 0.42, 0.42, 0.36, 0.23)

        if _precomp is not None:
            is_wd_outing_nt = _precomp["is_wd_outing"]
            note_egg_done = _precomp["note_egg_done"]
            sat_for_120 = _precomp["sat_for_120"]
        else:
            is_wd_outing_nt = (int(state.get("round_type", 2) or 2) == 1) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
            note_egg_done = not _has_next_week_note_egg_window(state, week_no, is_weekday_outing=is_wd_outing_nt)
            sat_for_120 = _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
        high_sat_printer = (sat_allow >= 80.0 and week_no >= 4)
        pot_reserve = 0.0
        if (end_ps is not None) and (not note_egg_done) and (not high_sat_printer):
            safe_floor_kg = (
                int(safe_ps_floor)
                if safe_ps_floor is not None
                else int(get_upcoming_schedule_context(state, strategy=strategy).get("safe_ps_floor", 74) or 74)
            )
            ps_gap_kg = max(0, (safe_floor_kg + 4) - int(end_ps))
            if ps_gap_kg > 0:
                pot_reserve = min(60.0, round(ps_gap_kg * 2.5, 1))

        # 雪原剧本 (ch6/ch7) 下 R8 虽非比赛但送全建材+10 推低级餐车当场吐金 +86~+136；唯独 W5 进 R36 暴风雪无 +70 比赛金，不虚扣 +70 金
        passive_next = sat_for_120 if (week_no == 3 or (is_bliz_now and week_no == 5)) else (70.0 + sat_for_120)
        need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next)

        if arch_key == "store":
            if is_bliz_ch6 and ((week_no == 5) or (ch6_fest_reachable and week_no == 4)):
                ch6_st_ev = _calc_ch6_snow_lantern_keep_gold_ev(
                    g,
                    week_no=week_no,
                    arch_key="store",
                    arch_gold_mult=arch_gold_mult,
                    sat_allow=sat_allow,
                    need_120=need_120,
                    note_egg_done=note_egg_done,
                    pot_reserve=pot_reserve,
                    high_sat_printer=high_sat_printer,
                    fest_reachable=ch6_fest_reachable,
                    witch_active=ch6_witch_active,
                    sppa_b2=ch6_sppa_b2,
                )
                if ch6_st_ev is not None:
                    return ch6_st_ev
            if high_sat_printer:
                if note_egg_done or need_120 <= 0.0:
                    return _eval_keep_gold_pw4(g, 60.0, 220.0, 380.0, 0.54, 0.52, 0.44, 0.24)
                c0 = need_120
                c1 = max(220.0, c0 + 120.0)
                c2 = max(380.0, c1 + 160.0)
                return _eval_keep_gold_pw4(g, c0, c1, c2, 0.72, 0.52, 0.44, 0.24)
            if week_no == 3:
                if note_egg_done:
                    c1 = max(80.0, 150.0 - sat_allow)
                    c2 = max(c1 + 100.0, 300.0)
                    return _eval_keep_gold_pw4(g, 0.0, c1, c2, 0.64, 0.64, 0.46, 0.28)
                c1 = need_120 + 90.0
                c2 = max(c1 + 100.0, 320.0)
                return _eval_keep_gold_pw4(g, need_120, c1, c2, 1.12, 0.70, 0.52, 0.32, pot_reserve=pot_reserve)
            if week_no <= 4:
                if note_egg_done:
                    return _eval_keep_gold_pw4(g, 0.0, 120.0, 280.0, 0.64, 0.64, 0.48, 0.28)
                c1 = need_120 + 90.0
                c2 = max(c1 + 120.0, 280.0)
                return _eval_keep_gold_pw4(g, need_120, c1, c2, 1.20, 0.72, 0.56, 0.34, pot_reserve=pot_reserve)
            # W5 商店流过渡清仓
            if note_egg_done:
                return _eval_keep_gold_pw4(g, 0.0, 120.0, 260.0, 0.56, 0.56, 0.42, 0.24)
            c1 = need_120 + 90.0
            c2 = max(c1 + 120.0, 280.0)
            return _eval_keep_gold_pw4(g, need_120, c1, c2, 1.08, 0.64, 0.48, 0.26, pot_reserve=pot_reserve)

        if arch_key == "gacha":
            # 2026-12-12 精确 7 周 Bellman DP 校准（响应 Issue #23 第 3~5 条，严格全段 _eval_keep_gold_pw4 单调凹折线）：
            # 1) 羽濑川/春澄连抽 + 野上平日额外出行 + 2★和歌金彩必升级使 W1~W4 真实金币消化容量远高于 360 金（可达 640~760+ 金），
            #    消除旧版 >360 金骤降 0.26 导致 2★和歌 #10151（实收 700~1000 金）被严重贱卖的失真；
            # 2) 当阵容含 1037 野上且尚未拿到周六零用钱扭蛋（sat_for_120 < 40）时，W1~W4（尤以 W1~W2）现金高度紧缺且花在野上额外出行日
            #    的单金转化率高出普通周末 35%~65%，抬升前中段现金影子价格自然引导周末打工留钱喂野上，同时让便宜高性价比蓝色数值蛋反超低效状态蛋。
            _, g_lineup_set, _, _g_has_hk, _, _ = (
                _precomp["lineup_readers"]
                if (_precomp is not None and _precomp.get("lineup_readers") is not None)
                else _build_lineup_talent_readers(state)
            )
            has_1029 = 1029 in g_lineup_set
            has_1025 = 1025 in g_lineup_set
            has_1037 = 1037 in g_lineup_set
            has_1037_s2 = has_1037 and _g_has_hk(1037, 2)
            has_1036_s2 = (1036 in g_lineup_set) and _g_has_hk(1036, 2)
            has_chain_eng = has_1029 or has_1025
            high_mult_eng = has_1037_s2 or has_1036_s2
            has_sat_egg = sat_for_120 >= 40.0
            # 扭蛋流满弹药基准：含羽濑川锚定 360 金（#82底仓+高概率连抽），含春澄锚定 280 金，其余 240 金
            ammo_cap = 360.0 if has_1029 else (280.0 if has_1025 else 240.0)
            # 平日野上额外出行日（round_type=1 且非周六/日）：次日并非周一比赛，绝不虚扣不存在的 +70 金比赛收入；雪原剧本 W5 进 R36 暴风雪亦 +0 金
            is_wd_gacha_now = is_wd_outing_nt
            passive_next_g = sat_for_120 if (week_no == 3 or is_wd_gacha_now or (is_bliz_now and week_no == 5)) else (70.0 + sat_for_120)
            need_120_g = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next_g)
            # 消化仓上限 c2：有连抽+野上/2★和歌时大幅拓展消化区间防 #10151 贱卖；常规队仍保守收口
            if has_1029 and (has_1037 or has_1036_s2):
                deep_cap_w14 = 760.0 if high_mult_eng else 640.0
                deep_cap_w5 = 520.0
            elif has_chain_eng or has_1036_s2:
                deep_cap_w14 = 580.0 if has_1029 else 460.0
                deep_cap_w5 = 420.0
            else:
                deep_cap_w14 = ammo_cap
                deep_cap_w5 = max(240.0, ammo_cap - 40.0)

            nogami_cash_hungry = has_1037 and (not has_sat_egg) and (week_no <= 4)
            is_bliz_gacha = is_blizzard_chapter(state)
            # 雪原大师 ch6 W4/W5 扭蛋流：无论雪灯祭是否可达、也无论是否持有 +140 周补助，W6 营舍 Lv9~10 + R40~R42 三天连抽均需深仓留金
            if is_bliz_ch6 and week_no in (4, 5):
                ch6_ga_ev = _calc_ch6_snow_lantern_keep_gold_ev(
                    g,
                    week_no=week_no,
                    arch_key="gacha",
                    arch_gold_mult=arch_gold_mult,
                    sat_allow=sat_allow,
                    need_120=need_120_g,
                    note_egg_done=note_egg_done,
                    pot_reserve=pot_reserve,
                    high_sat_printer=high_sat_printer,
                    fest_reachable=ch6_fest_reachable,
                    witch_active=ch6_witch_active,
                    sppa_b2=ch6_sppa_b2,
                    ammo_cap=ammo_cap,
                    deep_cap_w14=deep_cap_w14,
                    deep_cap_w5=deep_cap_w5,
                    high_mult_eng=high_mult_eng,
                )
                if ch6_ga_ev is not None:
                    return ch6_ga_ev

            if high_sat_printer:
                cap_hi = max(360.0, deep_cap_w5 if has_chain_eng else ammo_cap + 120.0)
                if note_egg_done or need_120_g <= 0.0:
                    return _eval_keep_gold_pw4(g, 60.0, 200.0, cap_hi, 0.54, 0.50, 0.40, 0.22)
                c0 = need_120_g
                c1 = max(200.0, c0 + 100.0)
                c2 = max(c1 + 160.0, cap_hi)
                return _eval_keep_gold_pw4(g, c0, c1, c2, 0.76, 0.50, 0.40, 0.22)

            if nogami_cash_hungry:
                c0_n = 0.0 if note_egg_done else need_120_g
                if week_no <= 2:
                    if is_bliz_gacha:
                        # 雪原扭蛋流 W1~W2 营舍仍低级，保障 >=200 金基础留存底仓与打工蓄水斜率（普通单蓝/单紫池让位于重打工）
                        c0_n = max(c0_n, 200.0)
                        c1_n = max(c0_n + 140.0, 380.0 if has_chain_eng else 320.0)
                        c2_n = max(c1_n + 200.0, deep_cap_w14)
                        if high_mult_eng and has_chain_eng:
                            r0_n, r1_n, r2_n, r3_n = (1.36, 1.28, 0.94, 0.46) if note_egg_done else (1.55, 1.32, 0.96, 0.46)
                        else:
                            r0_n, r1_n, r2_n, r3_n = (1.26, 1.18, 0.84, 0.40) if note_egg_done else (1.44, 1.22, 0.86, 0.40)
                    else:
                        c1_n = max(c0_n + 100.0, 300.0 if has_chain_eng else 240.0)
                        c2_n = max(c1_n + 160.0, deep_cap_w14)
                        if high_mult_eng and has_chain_eng:
                            r0_n, r1_n, r2_n, r3_n = (1.20, 1.20, 0.86, 0.42) if note_egg_done else (1.48, 1.24, 0.88, 0.42)
                        else:
                            r0_n, r1_n, r2_n, r3_n = (1.08, 1.08, 0.76, 0.36) if note_egg_done else (1.36, 1.12, 0.78, 0.36)
                elif week_no == 3:
                    c1_n = max(c0_n + 100.0, 280.0 if has_chain_eng else 220.0)
                    c2_n = max(c1_n + 160.0, max(deep_cap_w14 - 40.0, 420.0))
                    if is_bliz_ch6:
                        if high_mult_eng and has_chain_eng:
                            r0_n, r1_n, r2_n, r3_n = (1.22, 1.20, 0.94, 0.44) if note_egg_done else (1.46, 1.22, 0.94, 0.44)
                        else:
                            r0_n, r1_n, r2_n, r3_n = (1.12, 1.10, 0.86, 0.38) if note_egg_done else (1.34, 1.12, 0.86, 0.38)
                    elif high_mult_eng and has_chain_eng:
                        r0_n, r1_n, r2_n, r3_n = (1.12, 1.12, 0.80, 0.38) if note_egg_done else (1.42, 1.16, 0.82, 0.38)
                    else:
                        r0_n, r1_n, r2_n, r3_n = (1.00, 1.00, 0.70, 0.32) if note_egg_done else (1.30, 1.04, 0.72, 0.32)
                else:  # week_no == 4
                    c1_n = max(c0_n + 100.0, 260.0 if has_chain_eng else 200.0)
                    c2_n = max(c1_n + 160.0, max(deep_cap_w14 - 80.0, 400.0))
                    if high_mult_eng and has_chain_eng:
                        r0_n, r1_n, r2_n, r3_n = (1.04, 1.04, 0.74, 0.34) if note_egg_done else (1.34, 1.08, 0.76, 0.34)
                    else:
                        r0_n, r1_n, r2_n, r3_n = (0.94, 0.94, 0.64, 0.28) if note_egg_done else (1.22, 0.96, 0.66, 0.28)
                return _eval_keep_gold_pw4(
                    g, c0_n, c1_n, c2_n, r0_n, r1_n, r2_n, r3_n,
                    pot_reserve=(0.0 if note_egg_done else pot_reserve),
                )

            if is_bliz_gacha and week_no <= 2:
                # 雪原无野上扭蛋流 W1~W2 同样保障 >=200 金留存底仓等营舍升阶
                c0_bw = max(need_120_g if not note_egg_done else 0.0, 200.0)
                c1_bw = max(c0_bw + 120.0, ammo_cap)
                c2_bw = max(c1_bw + 160.0, deep_cap_w14)
                r0_bw = 1.24 if high_mult_eng else 1.14
                r1_bw = 0.96 if high_mult_eng else 0.88
                r2_bw = 0.78 if high_mult_eng else 0.68
                r3_bw = 0.38 if high_mult_eng else 0.30
                return _eval_keep_gold_pw4(
                    g, c0_bw, c1_bw, c2_bw, r0_bw, r1_bw, r2_bw, r3_bw,
                    pot_reserve=(0.0 if note_egg_done else pot_reserve),
                )

            if week_no == 3:
                if note_egg_done:
                    c1 = max(120.0, ammo_cap - 100.0)
                    c2 = max(c1 + 100.0, deep_cap_w14 - 40.0)
                    r2_3 = 0.66 if high_mult_eng else 0.56
                    r3_3 = 0.32 if high_mult_eng else 0.24
                    return _eval_keep_gold_pw4(g, 0.0, c1, c2, 0.80 if high_mult_eng else 0.74, 0.80 if high_mult_eng else 0.74, r2_3, r3_3)
                c1 = max(need_120_g + 80.0, ammo_cap - 100.0)
                c2 = max(c1 + 100.0, deep_cap_w14 - 40.0)
                r1_3 = 0.84 if high_mult_eng else 0.76
                r2_3 = 0.68 if high_mult_eng else 0.58
                r3_3 = 0.32 if high_mult_eng else 0.24
                return _eval_keep_gold_pw4(g, need_120_g, c1, c2, 1.14 if high_mult_eng else 1.08, r1_3, r2_3, r3_3, pot_reserve=pot_reserve)
            if week_no <= 4:
                if note_egg_done:
                    c1 = max(120.0, ammo_cap - 100.0)
                    c2 = max(c1 + 100.0, deep_cap_w14)
                    r1_4 = 0.86 if high_mult_eng else 0.78
                    r2_4 = 0.70 if high_mult_eng else 0.60
                    r3_4 = 0.34 if high_mult_eng else 0.26
                    return _eval_keep_gold_pw4(g, 0.0, c1, c2, r1_4, r1_4, r2_4, r3_4)
                c1 = max(need_120_g + 80.0, ammo_cap - 100.0)
                c2 = max(c1 + 100.0, deep_cap_w14)
                r0_4 = 1.18 if high_mult_eng else 1.12
                r1_4 = 0.88 if high_mult_eng else 0.80
                r2_4 = 0.72 if high_mult_eng else 0.62
                r3_4 = 0.34 if high_mult_eng else 0.26
                return _eval_keep_gold_pw4(g, need_120_g, c1, c2, r0_4, r1_4, r2_4, r3_4, pot_reserve=pot_reserve)
            # W5 扭蛋流
            if note_egg_done:
                c1 = max(100.0, ammo_cap - 120.0)
                c2 = max(c1 + 100.0, deep_cap_w5)
                r1_5 = 0.78 if high_mult_eng else 0.64
                r2_5 = 0.58 if high_mult_eng else 0.46
                r3_5 = 0.26 if high_mult_eng else 0.20
                return _eval_keep_gold_pw4(g, 0.0, c1, c2, r1_5, r1_5, r2_5, r3_5)
            c1 = max(need_120_g + 80.0, ammo_cap - 120.0)
            c2 = max(c1 + 100.0, deep_cap_w5)
            r0_5 = 1.08 if high_mult_eng else 0.98
            r1_5 = 0.82 if high_mult_eng else 0.68
            r2_5 = 0.60 if high_mult_eng else 0.48
            r3_5 = 0.28 if high_mult_eng else 0.22
            return _eval_keep_gold_pw4(g, need_120_g, c1, c2, r0_5, r1_5, r2_5, r3_5, pot_reserve=pot_reserve)

        # minigame
        if is_bliz_ch6 and ((week_no == 5) or (ch6_fest_reachable and week_no == 4)):
            ch6_mg_ev = _calc_ch6_snow_lantern_keep_gold_ev(
                g,
                week_no=week_no,
                arch_key="minigame",
                arch_gold_mult=arch_gold_mult,
                sat_allow=sat_allow,
                need_120=need_120,
                note_egg_done=note_egg_done,
                pot_reserve=pot_reserve,
                high_sat_printer=high_sat_printer,
                fest_reachable=ch6_fest_reachable,
                witch_active=ch6_witch_active,
                sppa_b2=ch6_sppa_b2,
            )
            if ch6_mg_ev is not None:
                return ch6_mg_ev
        if high_sat_printer:
            if note_egg_done or need_120 <= 0.0:
                return _eval_keep_gold_pw4(g, 60.0, 180.0, 340.0, 0.42, 0.42, 0.36, 0.20)
            c0 = need_120
            c1 = max(180.0, c0 + 100.0)
            c2 = max(340.0, c1 + 160.0)
            return _eval_keep_gold_pw4(g, c0, c1, c2, 0.58, 0.42, 0.36, 0.20)
        if week_no == 3:
            if note_egg_done:
                return _eval_keep_gold_pw4(g, 0.0, 100.0, 240.0, 0.48, 0.48, 0.34, 0.20)
            c1 = need_120 + 80.0
            c2 = max(c1 + 80.0, 280.0)
            return _eval_keep_gold_pw4(g, need_120, c1, c2, 0.84, 0.52, 0.36, 0.24, pot_reserve=pot_reserve)
        if week_no <= 4:
            if note_egg_done:
                return _eval_keep_gold_pw4(g, 0.0, 100.0, 220.0, 0.48, 0.48, 0.34, 0.20)
            c1 = need_120 + 80.0
            c2 = max(c1 + 100.0, 240.0)
            return _eval_keep_gold_pw4(g, need_120, c1, c2, 0.92, 0.54, 0.38, 0.26, pot_reserve=pot_reserve)
        # W5 小游戏流
        if note_egg_done:
            return _eval_keep_gold_pw4(g, 0.0, 90.0, 200.0, 0.42, 0.42, 0.30, 0.16)
        c1 = need_120 + 70.0
        c2 = max(c1 + 90.0, 220.0)
        return _eval_keep_gold_pw4(g, need_120, c1, c2, 0.82, 0.48, 0.32, 0.18, pot_reserve=pot_reserve)

    if week_no >= 6:
        if g <= 0.0:
            return 0.0
        if is_bliz_ch6 and week_no == 6 and ch6_witch_active:
            ch6_w6_tr = _calc_ch6_snow_lantern_keep_gold_ev(
                g,
                week_no=6,
                arch_key=arch_key,
                arch_gold_mult=arch_gold_mult,
                sat_allow=sat_allow,
                need_120=0.0,
                note_egg_done=True,
                pot_reserve=0.0,
                high_sat_printer=False,
                fest_reachable=True,
                witch_active=True,
                sppa_b2=ch6_sppa_b2,
            )
            if ch6_w6_tr is not None:
                return ch6_w6_tr
        # 第 7 周（R43~R48）实机含 2 轮独立商店：前半 store_id=14 (R43~44) + 周三刷新毕业终店 store_id=23 (R45~48)；
        # 实机多局配对双店背包边际收益（统一锚定 1 EV = 0.5 终局 Rank 原始属性标尺）：
        # - 总 W7 金币 <= 510（R48 终动 120~150 金 + 两店高性价比 +/++ 大件 ~360 金，含 0.40~0.50 EV/金档）：边际 0.40 EV/金，
        #   防止 W6 周日抢购 0.333~0.400 常规书，保留预算进 W7 挑两轮店里的 +/++ 大件与短板维；
        # - 总 W7 金币 510~850（两店 0.333 常规属性书消化区）：边际 0.35 EV/金（W6 刷出 +/++ 大件或未过 1200 短板维仍可买）；
        # - 总 W7 金币 > 850（两店趋于饱和溢出）：边际衰减至 0.22 EV/金，允许提前清仓常规属性书避免带进结算浪费。
        passive_w7 = 210.0 + sat_allow  # 下周3场比赛(3×70=210金) + R48周六补助
        extra_store_cap = 140.0 if arch_key == "store" else 0.0
        tier1_cap = max(0.0, 510.0 + extra_store_cap - passive_w7)
        tier2_cap = max(0.0, 850.0 + extra_store_cap - passive_w7)
        g1 = min(g, tier1_cap)
        g2 = max(0.0, min(g, tier2_cap) - tier1_cap)
        g3 = max(0.0, g - max(tier1_cap, tier2_cap))
        m_w6 = 1.0 + (arch_gold_mult - 1.0) * 0.5
        r1 = round(0.40 * m_w6, 2)
        r2 = round(0.35 * m_w6, 2)
        r3 = round(0.22 * m_w6, 2)
        return round(g1 * r1 + g2 * r2 + g3 * r3, 2)
    if _precomp is not None:
        note_egg_done = _precomp["note_egg_done"]
        sat_for_120_tr = _precomp["sat_for_120"]
    else:
        is_wd_outing_tr = (int(state.get("round_type", 2) or 2) == 1) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
        note_egg_done = not _has_next_week_note_egg_window(state, week_no, is_weekday_outing=is_wd_outing_tr)
        sat_for_120_tr = None
    high_sat_printer = (sat_allow >= 80.0 and week_no >= 4)
    # 低体入下周刚性药费挤出（仅在尚未消耗 #82 且非印钞机窗口、显式传入终态体力 end_ps 时生效）：
    # 带着低体进下周（如 68 体 < 74+4）平日必买 1~2 瓶精力药(30~60金)，会直接挤占下周 120 金 #82 笔记底仓。
    pot_reserve = 0.0
    if (end_ps is not None) and (not note_egg_done) and (not high_sat_printer):
        safe_floor_kg = (
            int(safe_ps_floor)
            if safe_ps_floor is not None
            else int(get_upcoming_schedule_context(state, strategy=strategy).get("safe_ps_floor", 74) or 74)
        )
        ps_gap_kg = max(0, (safe_floor_kg + 4) - int(end_ps))
        if ps_gap_kg > 0:
            pot_reserve = min(60.0, round(ps_gap_kg * 2.5, 1))

    # 闪堂电 (1007) 专属心愿炒股现金流保护（state_id=396 炒股气泡激活且仍有后续选股轮次 ER<32）：
    # 4 局实机日志实锤选股回合固定在 ER=4/11/18/32（W2 最高档达 200~260 金，W5 压轴档达 300~360 金；ER=39 只结算不买股）。
    is_shantang_stock = (
        int(state.get("main_char_id") or 0) == 1007
        and 396 in act_st
        and exp_r_now < 32
        and not high_sat_printer
    )
    if is_shantang_stock:
        if week_no == 3:
            need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - sat_allow)
            stock_cap = max(need_120 + 80.0, 280.0 - sat_allow)
            mid_cap = stock_cap + 120.0
            r0 = round(0.78 * arch_gold_mult, 2)
            r1 = round(0.62 * arch_gold_mult, 2)
            r2 = round(0.40 * arch_gold_mult, 2)
            r3 = round(0.22 * arch_gold_mult, 2)
        else:
            passive_next = 70.0 + sat_allow
            need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next)
            stock_base = 260.0 if week_no == 4 else 220.0
            stock_cap = max(need_120 + 80.0, stock_base - sat_allow)
            mid_cap = stock_cap + 120.0
            r0 = round(0.85 * arch_gold_mult, 2)
            r1 = round(0.62 * arch_gold_mult, 2)
            r2 = round(0.40 * arch_gold_mult, 2)
            r3 = round((0.24 if week_no <= 2 else 0.22) * arch_gold_mult, 2)
        return _eval_keep_gold_pw4(g, need_120, stock_cap, mid_cap, r0, r1, r2, r3, pot_reserve=pot_reserve)

    if week_no == 3:
        sat_for_120 = (
            sat_for_120_tr
            if sat_for_120_tr is not None
            else _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
        )
        if note_egg_done:
            # 本局已出现/购入 #82 彩蛋笔记（无证据表明一局出现 2 次）：不再需要为它硬攒 120 金，仅保留海滩周买药/跨周消费平滑估价
            need_base = max(0.0, 60.0 - sat_allow)
            buf_cap = need_base + 80.0
            mid_cap = max(buf_cap + 80.0, 240.0)
            r0 = round(0.46 * arch_gold_mult, 2)
            r1 = round(0.34 * arch_gold_mult, 2)
            r2 = round(0.26 * arch_gold_mult, 2)
            r3 = round(0.18 * arch_gold_mult, 2)
            return _eval_keep_gold_pw4(g, need_base, buf_cap, mid_cap, r0, r1, r2, r3)
        # 第3周周日(R21)特例：下周是第4周海滩合宿(R22)，周一无比赛(+0金)！必须直接带足 120 金出周日，下周六才有 120 金买彩蛋笔记
        need_120 = max(0.0, 120.0 - sat_for_120)
        buf_cap = need_120 + 70.0
        mid_cap = max(buf_cap + 80.0, 280.0)
        r0 = round(0.76 * arch_gold_mult, 2)
        r1 = round(0.46 * arch_gold_mult, 2)
        r2 = round(0.32 * arch_gold_mult, 2)
        r3 = round(0.22 * arch_gold_mult, 2)
        return _eval_keep_gold_pw4(g, need_120, buf_cap, mid_cap, r0, r1, r2, r3, pot_reserve=pot_reserve)
    # 第1、2、4、5周：老东部下周一均有比赛固定 +70 金（雪原 R8 虽非比赛但送全建材+10 升餐车实测吐金 +86~+136）；
    # 唯独雪原剧本 (ch6/ch7) W5 进 R36 暴风雪无 +70 比赛金，不虚扣不存在的 +70 金！
    sat_for_120 = (
        sat_for_120_tr
        if sat_for_120_tr is not None
        else _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
    )
    passive_next = sat_for_120 if (is_bliz_now and week_no == 5) else (70.0 + sat_for_120)
    need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next)  # 已出现笔记或有 80/110 金周六补助时无需凑 120 金！
    if is_bliz_ch6 and ((week_no == 5) or (ch6_fest_reachable and week_no == 4)):
        ch6_tr_ev = _calc_ch6_snow_lantern_keep_gold_ev(
            g,
            week_no=week_no,
            arch_key=arch_key,
            arch_gold_mult=arch_gold_mult,
            sat_allow=sat_allow,
            need_120=need_120,
            note_egg_done=note_egg_done,
            pot_reserve=pot_reserve,
            high_sat_printer=high_sat_printer,
            fest_reachable=ch6_fest_reachable,
            witch_active=ch6_witch_active,
            sppa_b2=ch6_sppa_b2,
        )
        if ch6_tr_ev is not None:
            return ch6_tr_ev
    if high_sat_printer:
        # 已持有『每周六+80/+110金』印钞机且进入第4~5周：与 W6 双店清仓 (0.40/0.35/0.22) 锚定对齐，
        # 消除旧版 0.24/0.12/0.05 跨周倒挂导致的低金误买 0.333 蓝书问题：
        # - 0~60 金 (0.42)：护住下周平日买药/器材指导书流动底仓（野上 #82 窗口未结时为 0.56）；
        # - 60~180 金 (0.40)：对齐 W6 双店基准，精准拦住蓝书 (0.333) 与常规紫书 (0.400)，仅放行金色 ++ (0.462~0.50+) 与未过 1200 短板大件；
        # - 180~340 金 (0.35)：现金宽裕后顺手收紫书 + (0.400)，仍不抢常规蓝书；
        # - >340 金 (0.18)：真溢出泄洪区，严防继续打工屯钱导致 R48 爆仓。
        has_note_floor = (not note_egg_done) and (need_120 > 0.0)
        c0 = max(60.0, need_120) if has_note_floor else 60.0
        c1 = max(180.0, c0 + 120.0)
        c2 = max(340.0, c1 + 160.0)
        r0 = round((0.56 if has_note_floor else 0.42) * arch_gold_mult, 2)
        r1 = round(0.40 * arch_gold_mult, 2)
        r2 = round(0.35 * arch_gold_mult, 2)
        r3 = round(0.18 * arch_gold_mult, 2)
        return _eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3)
    buf_cap = 90.0 if note_egg_done else (need_120 + 70.0)
    if week_no <= 4:
        if note_egg_done:
            mid_cap = 200.0
            r1 = round(0.42 * arch_gold_mult, 2)
            r2 = round(0.28 * arch_gold_mult, 2)
            r3 = round(0.19 * arch_gold_mult, 2)
            return _eval_keep_gold_pw4(g, 0.0, buf_cap, mid_cap, r1, r1, r2, r3)
        mid_cap = 220.0 if week_no <= 2 else 240.0
        r2_base = 0.30 if week_no <= 2 else 0.31
        g3_base = 0.28 if week_no <= 2 else 0.22
        r0 = round(0.85 * arch_gold_mult, 2)
        r1 = round(0.48 * arch_gold_mult, 2)
        r2 = round(r2_base * arch_gold_mult, 2)
        r3 = round(g3_base * arch_gold_mult, 2)
        return _eval_keep_gold_pw4(g, need_120, buf_cap, mid_cap, r0, r1, r2, r3, pot_reserve=pot_reserve)
    # 第5周（仅剩 W6 + W7 双店）：适当低于 W1~W4 以防过度打工，但保持与 W6 双店衔接
    mid_cap = 220.0
    if note_egg_done:
        r1 = round(0.38 * arch_gold_mult, 2)
        r2 = round(0.26 * arch_gold_mult, 2)
        r3 = round(0.14 * arch_gold_mult, 2)
        return _eval_keep_gold_pw4(g, 0.0, buf_cap, mid_cap, r1, r1, r2, r3)
    r0 = round(0.76 * arch_gold_mult, 2)
    r1 = round(0.44 * arch_gold_mult, 2)
    r2 = round(0.28 * arch_gold_mult, 2)
    r3 = round(0.15 * arch_gold_mult, 2)
    return _eval_keep_gold_pw4(g, need_120, buf_cap, mid_cap, r0, r1, r2, r3, pot_reserve=pot_reserve)


def calc_sunday_blind_gasha_ev(
    budget: int,
    state: dict,
    sunday_pivot: dict = None,
    gasha_discount: bool = False,
    *,
    _keep_gold_fn=None,
    strategy: Optional[dict] = None,
    _gasha_profile: Optional[dict] = None,
) -> dict:
    """
    基于 edu_team_building_data.weight_distribution (如场外升满后 {1:35, 2:30, 3:25, 4:9})，
    精确遍历周日 3 台扭蛋机 4^3 = 64 种档位组合，计算在给定金币预算 budget 下的：
    - 3选1最优机台期望 EV (machine_ev)
    - 含剩余金币留存价值 (calc_keep_gold_ev 分段饱和折现)、『周日明牌期权托底（若刷出普通蛋则改买高EV商店道具+轻度打工）』
      以及『凹上限神局期权溢价（保留 >=100/120 金进周日博取 82彩色笔记 / 100熟练暴涨+ / 30器材暴击++ 的上分位爆发价值）』的综合期望 (total_ev)
    """
    w = state.get("gasha_weights") or {1: 35, 2: 30, 3: 25, 4: 9}
    w_eff = {k: max(0.0, float(w.get(k, 0) or 0)) for k in (1, 2, 3, 4)}
    tot_w = sum(w_eff.values())
    if tot_w <= 0.0:
        w_eff = {1: 35.0, 2: 30.0, 3: 25.0, 4: 9.0}
        tot_w = 99.0
    probs = {k: w_eff[k] / tot_w for k in (1, 2, 3, 4)}

    rem_turns = get_remaining_trains(state)
    note_stat = state.get("note_stat_sum", 0)
    note_cap = state.get("note_cap_sum", 0)
    note_ev = max(195.0, note_stat * 1.15 + note_cap * 0.22) if (note_stat > 0 or note_cap > 0) else 215.0
    # 凹上限神局视角：前中期周日刷出彩蛋(120金)/金蛋(100金)/紫蛋(80金)时，玩家可挑走 82读笔记 / 30器材暴击++ / 33训练增强++ / 59&60周六补助 / Lv+2&+3升级包，
    # 其长期复利价值高于常规纯属性蛋；但溢价需克制校准，避免周日未开池盲盒期望虚高反杀周六眼前实锤 120 金彩蛋（如单维+100）！
    high_roll_t4 = 22.0 if rem_turns >= 14 else (14.0 if rem_turns >= 10 else (8.0 if rem_turns >= 4 else 0.0))
    high_roll_t3 = 12.0 if rem_turns >= 14 else (8.0 if rem_turns >= 10 else (3.0 if rem_turns >= 4 else 0.0))
    high_roll_t2 = 6.0 if rem_turns >= 14 else (3.0 if rem_turns >= 10 else 0.0)
    arch_k_bl, _, arch_g_mult = _fast_strategy_archetype(strategy)
    gasha_prof_bl = None
    if arch_k_bl == "gacha":
        gasha_prof_bl = _gasha_profile if _gasha_profile is not None else calc_gacha_lineup_profile(state, strategy)
        arch_g_mult = round(1.0 + (float(gasha_prof_bl.get("stat_mult", 1.0)) - 1.0) * 0.85, 4)
    # 82 号彩蛋笔记在任何流派都保底 100% 原值，仅对非笔记扭蛋池按流派微调；
    # 雪原剧本下按 gasha_ppa[1..4] 仅放大纯属性期望基数（严禁放大 high_roll、#82/30052 笔记彩蛋与队友保险）；
    # 本局已出现/购入笔记彩蛋或已过剧本周末刷新窗口后，周日盲盒不再计入笔记溢价：
    # - 东部老剧本 (ch5)：第 5 周起周末（无论是否带野上）均不再刷 #82；
    # - 雪原新剧本 (ch6/ch7)：W1~W6 周末均会刷 30052（含 W5 周日 R35 与 W6 周日 R42），仅 W7 起排除。
    _wk_bl = min(7, (max(1, infer_exp_round(state)) - 1) // 7 + 1)
    _bl_wk_cut = 7 if is_blizzard_chapter(state) else 5
    note_egg_done = is_note_egg_exhausted(state) or (_wk_bl >= _bl_wk_cut)
    g_ppa_mults = _get_blizzard_blind_gasha_stat_mults(state)
    t4_stat_base = 112.0 * g_ppa_mults[4]
    if note_egg_done:
        tier4_ev = round((0.90 * t4_stat_base + 0.10 * 12.0 + 5.6 + high_roll_t4 * 0.7) * arch_g_mult, 1)
        tier4_norm_ev = tier4_ev
    else:
        tier4_ev = round(0.16 * note_ev + (0.74 * t4_stat_base + 0.10 * 12.0 + 5.6 + high_roll_t4) * arch_g_mult, 1)
        # 精确条件期望拆分（0.16 * note_ev + 0.84 * tier4_norm_ev == tier4_ev），保留买得起 120 金时唯独遇到 #82 改抽的真实 Jensen 期权价值
        tier4_norm_ev = round(((0.74 * t4_stat_base + 0.10 * 12.0 + 5.6 + high_roll_t4) / 0.84) * arch_g_mult, 1)

    c1, c2, c3, c4 = (30, 40, 50, 60) if gasha_discount else (60, 80, 100, 120)
    ins_b1 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=1, strategy=strategy), 1)
    ins_b2 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=2, strategy=strategy), 1)
    ins_b3 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=3, strategy=strategy), 1)
    ins_b4 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=4, strategy=strategy), 1)
    tier_specs = {
        1: {"cost": c1, "ev": round(40.0 * g_ppa_mults[1] * arch_g_mult + ins_b1, 1), "is_note": False},
        2: {"cost": c2, "ev": round((62.0 * g_ppa_mults[2] + high_roll_t2) * arch_g_mult + ins_b2, 1), "is_note": False},
        3: {"cost": c3, "ev": round((90.0 * g_ppa_mults[3] + high_roll_t3) * arch_g_mult + ins_b3, 1), "is_note": False},
        4: {"cost": c4, "ev": round(tier4_norm_ev + ins_b4, 1), "is_note": False},
        5: {"cost": c4, "ev": round(note_ev, 1), "is_note": True},
    }
    probs_5 = {
        1: probs[1],
        2: probs[2],
        3: probs[3],
        4: probs[4] if note_egg_done else probs[4] * 0.84,
        5: 0.0 if note_egg_done else probs[4] * 0.16,
    }
    active_tiers = (1, 2, 3, 4) if note_egg_done else (1, 2, 3, 4, 5)
    state_after_82 = state if note_egg_done else {**state, "note_egg_bought": True}

    pivot_ev = float(sunday_pivot["sunday_ev"]) if sunday_pivot else 0.0
    after_gasha_shop = sunday_pivot.get("after_gasha_shop", {}) if sunday_pivot else {}
    base_end_ps = sunday_pivot.get("base_end_ps") if sunday_pivot else None
    piv_safe_floor = sunday_pivot.get("safe_ps_floor") if sunday_pivot else None

    if _keep_gold_fn is not None:
        keep_budget_ev = _keep_gold_fn(budget, note_egg_bought=False, end_ps=base_end_ps)
    else:
        keep_budget_ev = calc_keep_gold_ev(
            budget, state, is_final_single_weekend=False, end_ps=base_end_ps, safe_ps_floor=piv_safe_floor, strategy=strategy
        )

    # 预计算每档可执行时的总 EV / 机台 EV / 终态余金，避免在 5^3 循环内重复算 calc_keep_gold_ev
    tier_eval = {}
    for t in active_tiers:
        spec = tier_specs[t]
        if spec["cost"] <= budget:
            rem = budget - spec["cost"]
            is_note_t = bool(spec["is_note"])
            if _keep_gold_fn is not None:
                rem_keep_ev = _keep_gold_fn(rem, note_egg_bought=is_note_t, end_ps=base_end_ps)
            else:
                st_rem = state_after_82 if is_note_t else state
                rem_keep_ev = calc_keep_gold_ev(
                    rem, st_rem, is_final_single_weekend=False, end_ps=base_end_ps, safe_ps_floor=piv_safe_floor, strategy=strategy
                )
            extra_shop = after_gasha_shop.get(rem)
            if extra_shop:
                after_end_ps = extra_shop.get("end_ps", base_end_ps)
                if _keep_gold_fn is not None:
                    after_shop_keep = _keep_gold_fn(
                        rem - extra_shop["cost"], note_egg_bought=is_note_t, end_ps=after_end_ps
                    )
                else:
                    st_rem = state_after_82 if is_note_t else state
                    after_shop_keep = calc_keep_gold_ev(
                        rem - extra_shop["cost"],
                        st_rem,
                        is_final_single_weekend=False,
                        end_ps=after_end_ps,
                        safe_ps_floor=piv_safe_floor,
                        strategy=strategy,
                    )
                shop_net = extra_shop["ev"] - (rem_keep_ev - after_shop_keep)
            else:
                shop_net = 0.0
            cand_tot = spec["ev"] + rem_keep_ev + max(0.0, shop_net)
            cand_rem = rem - (extra_shop["cost"] if extra_shop and shop_net > 0 else 0)
            # 扭蛋流羽濑川/春澄连抽净增：仅使用买完商店后的真实余钱 cand_rem，严守 #82 120 金底仓绝不双花
            if gasha_prof_bl and gasha_prof_bl.get("chain_probs") and cand_rem > 0:
                ch_ev_t, ch_cost_t = _eval_gacha_chain_addon(
                    cand_rem,
                    state,
                    strategy,
                    _keep_gold_fn,
                    gasha_prof_bl,
                    gasha_disc=gasha_discount,
                    note_egg_bought=(is_note_t or note_egg_done),
                    is_sunday=True,
                )
                if ch_ev_t > 0.0 and ch_cost_t > 0.0:
                    ch_cost_i = min(cand_rem, int(round(ch_cost_t)))
                    if _keep_gold_fn is not None:
                        kg_before_ch = _keep_gold_fn(cand_rem, note_egg_bought=is_note_t, end_ps=base_end_ps)
                        kg_after_ch = _keep_gold_fn(cand_rem - ch_cost_i, note_egg_bought=is_note_t, end_ps=base_end_ps)
                    else:
                        st_rem_c = state_after_82 if is_note_t else state
                        kg_before_ch = calc_keep_gold_ev(
                            cand_rem, st_rem_c, is_final_single_weekend=False, end_ps=base_end_ps, safe_ps_floor=piv_safe_floor, strategy=strategy
                        )
                        kg_after_ch = calc_keep_gold_ev(
                            cand_rem - ch_cost_i, st_rem_c, is_final_single_weekend=False, end_ps=base_end_ps, safe_ps_floor=piv_safe_floor, strategy=strategy
                        )
                    chain_net_t = ch_ev_t - (kg_before_ch - kg_after_ch)
                    if chain_net_t > 0.0:
                        cand_tot += chain_net_t
                        cand_rem -= ch_cost_i
            tier_eval[t] = (cand_tot, spec["ev"], cand_rem)
        else:
            tier_eval[t] = (-1e9, 0.0, budget)

    base_comb_tot = max(keep_budget_ev, pivot_ev)
    base_used_pivot = pivot_ev > keep_budget_ev
    above_tiers = [
        (tier_eval[t][0], tier_eval[t][1], tier_eval[t][2], probs_5[t])
        for t in active_tiers
        if probs_5[t] > 0.0 and tier_eval[t][0] > base_comb_tot
    ]
    above_tots = [x[0] for x in above_tiers]

    if len(above_tots) == len(set(above_tots)):
        # O(K) 精确顺序统计量 CDF 差分（3 台独立同分布取最大者，数学上 100% 恒等于 5^3 穷举）
        p_base = sum(probs_5[t] for t in active_tiers if probs_5[t] > 0.0 and tier_eval[t][0] <= base_comb_tot)
        p_base3 = p_base * p_base * p_base
        exp_total = p_base3 * base_comb_tot
        exp_machine_ev = 0.0
        exp_left_gold = p_base3 * budget
        pivot_prob = p_base3 if base_used_pivot else 0.0
        cum_p = p_base
        cum_p3 = p_base3
        above_tiers.sort(key=lambda x: x[0])
        for cand_tot, cand_m, cand_r, pt in above_tiers:
            nxt_p = cum_p + pt
            nxt_p3 = nxt_p * nxt_p * nxt_p
            win_p = nxt_p3 - cum_p3
            exp_total += win_p * cand_tot
            exp_machine_ev += win_p * cand_m
            exp_left_gold += win_p * cand_r
            cum_p = nxt_p
            cum_p3 = nxt_p3
    else:
        exp_total = 0.0
        exp_machine_ev = 0.0
        exp_left_gold = 0.0
        pivot_prob = 0.0

        for t1 in active_tiers:
            p1 = probs_5[t1]
            if p1 <= 0:
                continue
            for t2 in active_tiers:
                p2 = probs_5[t2]
                if p2 <= 0:
                    continue
                p12 = p1 * p2
                for t3 in active_tiers:
                    p3 = probs_5[t3]
                    if p3 <= 0:
                        continue
                    p_comb = p12 * p3
                    best_comb_tot = base_comb_tot
                    used_pivot = base_used_pivot
                    best_m_ev = 0.0
                    best_rem = budget
                    for t in (t1, t2, t3):
                        cand_tot, cand_m, cand_r = tier_eval[t]
                        if cand_tot > best_comb_tot:
                            best_comb_tot = cand_tot
                            best_m_ev = cand_m
                            best_rem = cand_r
                            used_pivot = False
                    if used_pivot:
                        pivot_prob += p_comb
                    exp_total += p_comb * best_comb_tot
                    exp_machine_ev += p_comb * best_m_ev
                    exp_left_gold += p_comb * best_rem

    p4 = probs[4]
    p_rainbow_pct = round((1.0 - (1.0 - p4) ** 3) * 100.0, 1) if budget >= c4 else 0.0
    return {
        "total_ev": round(exp_total, 1),
        "machine_ev": round(exp_machine_ev, 1),
        "left_gold": round(exp_left_gold, 0),
        "p_rainbow_pct": p_rainbow_pct,
        "tier4_ev": tier4_ev,
        "pivot_prob_pct": round(pivot_prob * 100.0, 0),
    }


def estimate_sunday_blind_train_dist(
    state: dict,
    week_no: int,
    ps_sun_before_train: int,
    sat_scored_trains: list = None,
) -> dict:
    """
    2星百目鬼专属：估算周日未开牌 6 项加训面板的 4 档离散 EV 分布（严格基于 276 组实机百目鬼周末加训样本校准）：
    - 分周实机均值基线：W1=274 / W2=284 / W3=320 / W4=270 / W5=325 / W6=315（均已含 2 星表情+5%与周六/周日同效加成）；
    - 用周六 6 项加训 non_ps_score 中位数（抗单按钮大爆/极烂池干扰）温和校准账号练度（±18% 封顶）；
    - 若持有训练类多日商店 Buff 且周六为最后有效日 (state_rounds == 1)，周日过期无法享用，自动扣减对应期望；
    - 若周日加训前（买药后）体力仍低于 50，按实机低体失败率曲线平滑折减。
    """
    # 2026-12-03 基于 26~30 局/周实机归档按 1200 折半绝对标尺重标（原 270~325 虚高 +40~95 EV）
    wk_prior = {1: 235.0, 2: 232.0, 3: 255.0, 4: 220.0, 5: 230.0, 6: 232.0}.get(week_no, 232.0)
    mu_base = wk_prior
    if sat_scored_trains and len(sat_scored_trains) >= 4:
        non_ps_vals = sorted(float(t.get("non_ps_score", t.get("score", 0.0))) for t in sat_scored_trains)
        mid = len(non_ps_vals) // 2
        sat_med = (
            (non_ps_vals[mid - 1] + non_ps_vals[mid]) * 0.5
            if len(non_ps_vals) % 2 == 0
            else non_ps_vals[mid]
        )
        ref_med = wk_prior * 0.62
        # 放宽盘面自适应区间（从 ±6.3% 放宽至 ±19.25%），防止锁死虚高先验
        ratio = max(0.65, min(1.35, sat_med / max(1.0, ref_med)))
        mu_base = wk_prior * (0.45 + 0.55 * ratio)

    # 多日商店训练 Buff 在周六最后一天到期时，周日加训吃不到该 Buff
    active_states = state.get("active_states", set())
    state_rounds = state.get("state_rounds", {}) or {}
    buff_expire_pen = 0.0
    for sid, pen_v in ((337, 26.0), (302, 20.0), (301, 14.0), (420, 18.0), (303, 4.0), (304, 4.0)):
        if sid in active_states:
            rem_d = state_rounds.get(sid)
            if rem_d is not None and int(rem_d) == 1:
                buff_expire_pen += pen_v
    buff_expire_pen = min(48.0, buff_expire_pen)

    # 周日加训耗体 -80%（约 -4~-6 体，6 号 +4 体），50+ 体基本 0% 失败率；
    # 若阵容含望月透/克拉丽丝且周日加训前（买药后）体力仍低于精力被动线，扣减对应全队表情被动断档期望
    ps_pre = int(ps_sun_before_train)
    if ps_pre >= 50:
        low_ps_scale = 1.0
    elif ps_pre >= 42:
        low_ps_scale = 0.90 + 0.10 * (ps_pre - 42) / 8.0
    elif ps_pre >= 30:
        low_ps_scale = 0.72 + 0.18 * (ps_pre - 30) / 12.0
    else:
        low_ps_scale = 0.62

    passive_pen = 0.0
    ps_passive_sun = calc_lineup_ps_passive_turn_ev(state)
    if ps_passive_sun["thresh"] > 0 and ps_pre < ps_passive_sun["thresh"]:
        passive_pen = round(ps_passive_sun["turn_loss_ev"] * 0.80, 1)

    mu_eff = max(80.0, (mu_base - buff_expire_pen - passive_pen) * low_ps_scale)
    # 4 档离散分布（均值严格守恒：0.20*0.72 + 0.35*0.94 + 0.30*1.10 + 0.15*1.32 = 1.001）
    dist = [
        (0.20, round(mu_eff * 0.72, 1)),
        (0.35, round(mu_eff * 0.94, 1)),
        (0.30, round(mu_eff * 1.10, 1)),
        (0.15, round(mu_eff * 1.32, 1)),
    ]
    return {
        "mean_ev": round(mu_eff, 1),
        "dist": dist,
        "avg_ps_delta": -4,
        "buff_expire_pen": round(buff_expire_pen, 1),
        "low_ps_scale": round(low_ps_scale, 3),
    }


def _estimate_gasha_whistle_gain(cfg_id: int, state: dict) -> int:
    """
    估算抽到熟练度类扭蛋 (25/26/27/99/100 及其增强/超增强款) 对哨子(11004)熟练度的期望推进量：
    - #27 全队所有器材 +30（增强 +45 / 超增强 +60）：100% 确定推进 min(t_gain, 100 - cur_w)；
    - #99/#100 随机 1/2 件未满器材拉满 100（增强 +1 件 / 超增强 +2 件）：按未满卡池无放回命中概率折算；
    - #25/#26 随机 1/2 件未满器材 +30（增强 +1 件 / 超增强 +2 件）：同源按命中概率折算。
    """
    blz_bid, eff_vo, is_blz_unk = _resolve_blizzard_gasha_effective_entry(cfg_id, state)
    if is_blz_unk:
        return 0
    eff_cfg_w = blz_bid if blz_bid is not None else cfg_id
    base_id, upg_tier = _resolve_gasha_upgrade_tier(eff_cfg_w, eff_vo)
    if base_id not in (25, 26, 27, 99, 100) and not (upg_tier >= 2 and base_id in (29, 30)):
        return 0
    raw_map = state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
    card_to_cfg = state.get("supactor_card_to_cfg") or {}
    if raw_map:
        cur_w = None
        unmaxed_cnt = 0
        for k_id, v in raw_map.items():
            c_id = int(card_to_cfg.get(k_id, k_id))
            tv = min(100, max(0, int(v or 0)))
            if c_id == 11004:
                cur_w = tv
            if tv < 100:
                unmaxed_cnt += 1
        if cur_w is None or cur_w >= 100 or unmaxed_cnt <= 0:
            return 0
    else:
        cur_w = 50
        unmaxed_cnt = 5

    gap = max(0, 100 - cur_w)
    extra_picks = 2 if upg_tier >= 2 else (1 if upg_tier == 1 else 0)
    if upg_tier >= 2 and base_id in (29, 30):
        # 和歌占星超增强图鉴实锤：#29 器材暴击+ 附带全器材熟+10，#30 器材暴击++ 附带全器材熟+20
        return min(20 if base_id == 30 else 10, gap)
    if base_id == 27:
        t_gain = 30 + (20 if upg_tier >= 2 else (15 if upg_tier == 1 else 0))
        return min(t_gain, gap)
    if base_id in (99, 100):
        k_pick = (2 if base_id == 100 else 1) + extra_picks
        p_hit = min(1.0, k_pick / max(1, unmaxed_cnt))
        return int(round(gap * p_hit))
    k_pick = (2 if base_id == 26 else 1) + extra_picks
    p_hit = min(1.0, k_pick / max(1, unmaxed_cnt))
    return int(round(min(30, gap) * p_hit))


def _build_weekend_shop_optimizer(state: dict, strategy: dict, ctx: dict) -> dict:
    """阶段 1/4：商店货架盘点与动态寻优器（0金白嫖、体力药水、全器材熟练度、训练设施书、属性书与 V_ps 凹势函数）。"""
    ps_cap = ctx["ps_cap"]
    props = ctx["props"]
    prop_max = ctx["prop_max"]
    round_num = ctx["round_num"]
    sched_ctx = ctx["sched_ctx"]
    arch_shop_stat_buy = ctx["arch_shop_stat_buy"]
    week_no = ctx["week_no"]
    next_week_trains = ctx["next_week_trains"]
    is_final_single_weekend = ctx["is_final_single_weekend"]
    gold_keep_unit_ev = ctx["gold_keep_unit_ev"]

    _state_note_bought_cache = None
    _kg_cache: dict[tuple, float] = {}
    _vps_single_cache: dict[tuple, float] = {}

    _sched_safe_floor = int(sched_ctx.get("safe_ps_floor", 74) or 74)
    _note_egg_exhausted_base = is_note_egg_exhausted(state)
    _kg_precomp_base = _build_keep_gold_precomp(state, strategy=strategy)
    _kg_precomp_nb: Optional[dict] = None
    _is_wd_outing_kg = bool(ctx.get("is_weekday_outing", False))
    _note_egg_done_next_wk = (
        _kg_precomp_base["note_egg_done"]
        if _is_wd_outing_kg == _kg_precomp_base["is_wd_outing"]
        else (not _has_next_week_note_egg_window(state, week_no, is_weekday_outing=_is_wd_outing_kg))
    )
    _sat_allow_kg = _kg_precomp_base["sat_allow"]
    _high_sat_printer_kg = (_sat_allow_kg >= 80.0 and week_no >= 4)
    _ep_hi_cutoff = _sched_safe_floor + 4
    _ep_lo_cutoff = _sched_safe_floor - 20

    def keep_gold_ev(
        rem_g: float,
        *,
        note_egg_bought: Optional[bool] = None,
        end_ps: Optional[int] = None,
    ) -> float:
        nonlocal _state_note_bought_cache, _kg_precomp_nb
        if is_final_single_weekend:
            return 0.0
        g_key = 0.0 if rem_g <= 0 else float(rem_g)
        use_nb = bool(note_egg_bought is True and not _note_egg_done_next_wk)
        if end_ps is None or _note_egg_done_next_wk or use_nb or _high_sat_printer_kg or week_no >= 6:
            ep_key = None
        else:
            ep_i = int(end_ps)
            if ep_i >= _ep_hi_cutoff:
                ep_key = None
            elif ep_i <= _ep_lo_cutoff:
                ep_key = _ep_lo_cutoff
            else:
                ep_key = ep_i
        ck = (g_key, use_nb, ep_key)
        cached = _kg_cache.get(ck)
        if cached is not None:
            return cached
        if use_nb:
            if _state_note_bought_cache is None:
                _state_note_bought_cache = dict(state)
                _state_note_bought_cache["note_egg_bought"] = True
                _kg_precomp_nb = dict(_kg_precomp_base)
                _kg_precomp_nb["note_egg_done"] = True
            val = calc_keep_gold_ev(
                g_key,
                _state_note_bought_cache,
                is_final_single_weekend=is_final_single_weekend,
                end_ps=ep_key,
                safe_ps_floor=_sched_safe_floor,
                strategy=strategy,
                _precomp=_kg_precomp_nb,
            )
        else:
            val = calc_keep_gold_ev(
                g_key,
                state,
                is_final_single_weekend=is_final_single_weekend,
                end_ps=ep_key,
                safe_ps_floor=_sched_safe_floor,
                strategy=strategy,
                _precomp=_kg_precomp_base,
            )
        _kg_cache[ck] = val
        return val

    exp_r_shop_vps = infer_exp_round(state)
    vps_is_weekend_shop = not (
        bool(ctx.get("is_weekday_outing")) and (exp_r_shop_vps > 0 and exp_r_shop_vps % 7 not in (0, 5, 6))
    )

    def _v_ps_single(fin_ps: int, extra_w_gain: int = 0, cap_override: Optional[int] = None) -> float:
        """委托给全引擎统一严格凹势函数 calc_stamina_potential（周末/周五用周末势能，野上非周五平日与周中训练100%同尺）。"""
        if next_week_trains == 0:
            return 0.0
        ck = (fin_ps, extra_w_gain, cap_override)
        cached = _vps_single_cache.get(ck)
        if cached is not None:
            return cached
        val = calc_stamina_potential(
            fin_ps,
            state,
            extra_w_gain=extra_w_gain,
            cap_override=cap_override,
            sched_ctx=sched_ctx if (extra_w_gain == 0 and vps_is_weekend_shop) else None,
            is_weekend=vps_is_weekend_shop,
            strategy=strategy,
        )
        _vps_single_cache[ck] = val
        return val

    def _v_ps_dist(ps_dist: dict[int, float], extra_w_gain: int = 0, cap_override: Optional[int] = None) -> float:
        if next_week_trains == 0:
            return 0.0
        return sum(prob * _v_ps_single(p_v, extra_w_gain=extra_w_gain, cap_override=cap_override) for p_v, prob in ps_dist.items())

    def v_ps_delta(start_p: int, end_p: int, extra_w_gain: int = 0, cap_override: Optional[int] = None) -> float:
        """单套凹势函数的严格单步增量 V_ps(end_p) - V_ps(start_p)（可正可负，跨步严格 Telescoping 零重复计价）。"""
        if next_week_trains == 0:
            return 0.0
        return round(
            _v_ps_single(end_p, extra_w_gain=extra_w_gain, cap_override=cap_override)
            - _v_ps_single(start_p, extra_w_gain=extra_w_gain, cap_override=cap_override),
            1,
        )

    store_items = [it for it in state.get("store_items", []) if is_store_item_buyable(it)]
    _raw_w_mates = state.get("weekend_teammates", {}) or {}
    if is_blizzard_chapter(state):
        w_mates = {int(k): int(v) for k, v in _raw_w_mates.items() if int(k) in (17, 102, 103, 104, 105, 106) and int(v or 0) > 0}
    else:
        w_mates = _raw_w_mates
    sels = state.get("weekend_selections", {})
    gashapons = state.get("gashapon_list", [])
    minigames = state.get("minigame_list", [])

    # 1. 盘点商店道具并计算每件道具的动态 EV：0金白嫖、体力药水、全器材熟练度、训练设施书、直接加属性道具
    free_items = []
    stamina_items = []
    value_items = []
    stat_shop_items = []
    inv_candidates = []  # 可参与周末金币预算分配与机会成本PK的商店投资项 (bond / facility / 高优stat)

    w_cfg = strategy.get("weights") or {}
    base_w_map = w_cfg.get("stat_base_value") or {}
    growth_scale = float(w_cfg.get("growth_rate_synergy_scale", 0.0))
    iso_106_mult = float(w_cfg.get("isolated_106_catchup_extra_mult", 1.08))
    stamina_104_decay = float(w_cfg.get("stamina_104_early_decay_ratio", 0.85))
    growth_rates = state.get("growth_rates", {})

    sorted_by_low = sorted(props.items(), key=lambda x: x[1] / max(1, prop_max.get(x[0], 1600)))
    short_stats = {k for k, _ in sorted_by_low[:2]}
    rec_stats = get_char_rec_stats(state)
    rem_trains_now = 0 if is_final_single_weekend else get_remaining_trains(state)
    sat_allow_shop = _get_passive_sat_allowance(state, strategy=strategy)
    arch_key_shop, _, _ = _fast_strategy_archetype(strategy)
    store_mult_by_tier = (
        {
            "low": calc_store_lineup_mult(state, strategy, item_tier="low", is_state_item=False),
            "mid": calc_store_lineup_mult(state, strategy, item_tier="mid", is_state_item=False),
            "high": calc_store_lineup_mult(state, strategy, item_tier="high", is_state_item=False),
        }
        if arch_key_shop == "store"
        else {"low": 1.0, "mid": 1.0, "high": 1.0}
    )
    # 纯属性直购书/饮料无跨周复利，延后至 W6/R48 清仓收益等价且保留全周期流动性期权（防 W1~W5 提前烧钱击穿 #82 彩蛋底仓或平日药/Buff 预算）；
    # 仅在 W6 溢出清仓期、商店流 (arch_shop_stat_buy) 或 W4~W5 持有周六 +80/+110 印钞机时纳入常规周末商店投资候选（仍受非线性 keep_gold_ev 严格把关）。
    is_bliz_shop = is_blizzard_chapter(state)
    bliz_extra_eff66 = int(state.get("store_extra_effect_pct", 0) or 0) if is_bliz_shop else 0
    bliz_max_sppa = (
        max((int(v or 0) for v in (state.get("store_ppa") or {}).values()), default=0) + max(0, bliz_extra_eff66)
        if is_bliz_shop
        else 0
    )
    allow_weekend_stat_buy = bool(
        (week_no >= 6)
        or arch_shop_stat_buy
        or (sat_allow_shop >= 80.0 and week_no >= 4)
        or (is_bliz_shop and bliz_max_sppa >= 20)
    )

    def eval_shop_stat_item(iid: int, cnt: int, cur_props: dict) -> dict:
        """
        基于当前六维属性 cur_props 与上限 prop_max，计算购买 cnt 件商店属性道具 iid 的：
        - 真实入账属性点 real_gain（雪原先乘 store_ppa + store_extra_effect_pct 再扣除 >=1200 折半与触顶归零）
        - 动态有效属性当量 ev
        - 购买后的递推属性字典 next_props
        - 精确展示标签 tag
        """
        meta = _get_store_item_meta(iid, state)
        if not meta:
            return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(cur_props), "tag": ""}
        mode = meta.get("mode", "single")
        st_id = int(meta.get("stat", 0) or 0)
        raw_gain_val = meta.get("gain")
        raw_per_stat_val = meta.get("per_stat")
        if raw_gain_val is None and raw_per_stat_val is None:
            return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(cur_props), "tag": "数值待核验"}
        raw_per = int(raw_gain_val if raw_gain_val is not None else (raw_per_stat_val or 20))
        per_stat = int(raw_per_stat_val if raw_per_stat_val is not None else raw_per)
        ppa_pct = 0
        if is_bliz_shop and meta.get("uses_store_ppa"):
            ppa_bucket = int(meta.get("ppa_bucket", 2) or 2)
            ppa_pct = _get_blizzard_store_eff_ppa(state, ppa_bucket)
        restock_pct = _get_shelf_item_restock_effect_pct(int(iid), state)
        eff_ppa_tot = ppa_pct + restock_pct
        eff_raw_per = (raw_per * (100 + eff_ppa_tot)) // 100 if eff_ppa_tot > 0 else raw_per
        eff_per_stat = (per_stat * (100 + eff_ppa_tot)) // 100 if eff_ppa_tot > 0 else per_stat
        sim_p = dict(cur_props)
        tot_ev = 0.0
        tot_real = 0.0

        for _ in range(max(1, cnt)):
            if mode == "all_6":
                for k in range(101, 107):
                    ev_k, real_k = calc_stat_gain_ev(
                        k, eff_per_stat, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    if is_bliz_shop and eff_ppa_tot > 0:
                        real_k = apply_blizzard_ppa(per_stat, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                    tot_ev += ev_k
                    tot_real += real_k
                    sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
            elif mode == "rec_2":
                for k in rec_stats:
                    ev_k, real_k = calc_stat_gain_ev(
                        k, eff_per_stat, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    if is_bliz_shop and eff_ppa_tot > 0:
                        real_k = apply_blizzard_ppa(per_stat, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                    tot_ev += ev_k
                    tot_real += real_k
                    sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
            elif mode == "dual_observed":
                obs_dims = tuple(int(x) for x in (meta.get("observed_stats") or rec_stats[:2]))
                for k in obs_dims:
                    ev_k, real_k = calc_stat_gain_ev(
                        k, eff_per_stat, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    if is_bliz_shop and eff_ppa_tot > 0:
                        real_k = apply_blizzard_ppa(per_stat, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                    tot_ev += ev_k
                    tot_real += real_k
                    sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
            elif mode == "rec_1":
                ev_sum = 0.0
                real_sum = 0.0
                step_reals = {}
                for k in rec_stats:
                    ev_k, real_k = calc_stat_gain_ev(
                        k, eff_raw_per, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    if is_bliz_shop and eff_ppa_tot > 0:
                        real_k = apply_blizzard_ppa(raw_per, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                    ev_sum += 0.5 * ev_k
                    real_sum += 0.5 * real_k
                    step_reals[k] = real_k
                tot_ev += ev_sum
                tot_real += real_sum
                for k, rk in step_reals.items():
                    sim_p[k] = min(prop_max.get(k, 1600), int(round(sim_p.get(k, 200) + 0.5 * rk)))
            elif mode == "rand_1":
                ev_sum = 0.0
                real_sum = 0.0
                for k in range(101, 107):
                    ev_k, real_k = calc_stat_gain_ev(
                        k, eff_raw_per, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    if is_bliz_shop and eff_ppa_tot > 0:
                        real_k = apply_blizzard_ppa(raw_per, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                    ev_sum += ev_k / 6.0
                    real_sum += real_k / 6.0
                tot_ev += ev_sum
                tot_real += real_sum
            else:
                ev_k, real_k = calc_stat_gain_ev(
                    st_id, eff_raw_per, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                )
                if is_bliz_shop and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(raw_per, eff_ppa_tot, sim_p.get(st_id, 200), prop_cap=prop_max.get(st_id, 1600))
                tot_ev += ev_k
                tot_real += real_k
                sim_p[st_id] = min(prop_max.get(st_id, 1600), sim_p.get(st_id, 200) + real_k)

        if arch_key_shop == "store":
            item_tier_s = _classify_store_stat_tier(meta)
            tot_ev *= store_mult_by_tier[item_tier_s]

        raw_tot = (eff_per_stat * 6 if mode == "all_6" else (eff_per_stat * 2 if mode in ("rec_2", "dual_observed") else eff_raw_per)) * max(1, cnt)
        real_disp = int(round(tot_real)) if abs(tot_real - round(tot_real)) < 0.05 else round(tot_real, 1)
        ppa_sfx = f"·加成+{ppa_pct}%" if ppa_pct > 0 else ""
        if mode == "all_6":
            p_tot = eff_per_stat * max(1, cnt)
            if real_disp <= 0:
                tag = f"全属性+{p_tot}·⚠️已满+0"
            elif real_disp < raw_tot:
                tag = f"全属性+{p_tot}·实+{real_disp}{ppa_sfx}"
            else:
                tag = f"全属性+{p_tot}·共+{raw_tot}{ppa_sfx}"
        elif mode == "rec_1":
            full_recs = [STAT_NAMES.get(k, str(k)) for k in rec_stats if cur_props.get(k, 200) >= prop_max.get(k, 1600)]
            if real_disp <= 0:
                tag = f"随机推+{raw_tot}·⚠️双推已满+0"
            elif full_recs:
                tag = f"随机推+{raw_tot}·⚠️{full_recs[0]}满·实均+{real_disp}"
            elif real_disp < raw_tot:
                tag = f"随机推+{raw_tot}·实均+{real_disp}"
            else:
                rec_s = "/".join(STAT_NAMES.get(k, str(k)) for k in rec_stats)
                tag = f"随机推+{raw_tot}·{rec_s}"
        elif mode in ("rec_2", "dual_observed"):
            lbl_d = "双推" if mode == "rec_2" else "双维"
            if real_disp <= 0:
                tag = f"{lbl_d}+{raw_tot}·⚠️已满+0"
            elif real_disp < raw_tot:
                tag = f"{lbl_d}+{raw_tot}·实+{real_disp}{ppa_sfx}"
            else:
                tag = f"{lbl_d}+{raw_tot}{ppa_sfx}"
        elif mode == "rand_1":
            tag = f"随机+{raw_tot}·实均+{real_disp}{ppa_sfx}" if real_disp < raw_tot else f"随机+{raw_tot}{ppa_sfx}"
        else:
            st_nm = STAT_NAMES.get(st_id, "属性")
            if real_disp <= 0:
                tag = f"+{raw_tot}{st_nm}·⚠️已满+0"
            elif real_disp < raw_tot:
                tag = f"+{raw_tot}{st_nm}·实+{real_disp}{ppa_sfx}"
            else:
                tag = f"+{raw_tot}{st_nm}{ppa_sfx}"

        return {
            "ev": round(tot_ev, 1),
            "real_gain": tot_real,
            "raw_gain": raw_tot,
            "next_props": sim_p,
            "tag": tag,
        }

    exp_r_shop = infer_exp_round(state)
    for it in store_items:
        iid, num, price = it["id"], it["num"], it["price"]
        meta = _get_store_item_meta(iid, state)
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, state)
        if is_recommended_free_store_item(it, state) and not is_blizzard_deferred_free_gift(it, state):
            rec_free_qty = calc_recommended_free_store_qty(it, state)
            if rec_free_qty <= 0:
                continue
            name = (
                resolve_shirakami_store_item_name(iid, price, state, fallback_free="白神免费强力商品")
                if is_shira_free
                else (meta["name"] if meta else f"免费道具#{iid}")
            )
            free_items.append({"id": iid, "name": name, "num": rec_free_qty, "price": 0, "is_shirakami": is_shira_free})
            continue

        # 白神(1045) 2★ 专属超强力商品 (30001..30099, 售价 <= 35 金)：STORE_ITEM_CATALOG 未收录，须显式放行作为 cat="special" 必买级
        if is_shira_sp and not is_shira_free:
            sp_ev = 95.0
            sp_name = "白神超强力商品"
            sp_tag = "白神2★特供"
            eff_cost_sp = 0.12 if next_week_trains == 0 else gold_keep_unit_ev
            net_sp = round(sp_ev - price * eff_cost_sp, 1)
            value_items.append({
                "id": iid,
                "cat": "special",
                "name": sp_name,
                "price": price,
                "ev": sp_ev,
                "tag": sp_tag,
                "prio": round(80.0 + net_sp, 1),
                "desc": "🌟白神2★超强力商品",
            })
            if next_week_trains > 0:
                is_sp_rst = is_store_item_arashiyama_restockable(it, state)
                for _ in range(max(1, min(int(num), 3))):
                    inv_candidates.append({
                        "id": iid,
                        "cat": "special",
                        "name": sp_name,
                        "num": 1,
                        "price": price,
                        "unit_ev": sp_ev,
                        "w_gain": 0,
                        "tag": sp_tag,
                        "is_restockable": is_sp_rst,
                    })
            else:
                stat_shop_items.append({
                    "id": iid,
                    "name": sp_name,
                    "num": max(1, int(num)),
                    "price": price,
                    "stat": 0,
                    "gain": 95,
                    "unit_ev": sp_ev,
                    "tag_1": sp_tag,
                    "is_special": True,
                })
            continue

        if meta:
            clean_desc = re.sub(r"\([^)]*金[^)]*\)", "", meta["desc"]).strip()
            if meta["cat"] == "stamina":
                is_gamble = bool(meta.get("is_gamble", False))
                ps_gain, max_ps = get_store_potion_effective_ps(meta, state)
                stat_ev = estimate_potion_stat_ev(meta, state, strategy=strategy)
                eff_gold_cost = max(1.0, price - stat_ev / max(0.35, gold_keep_unit_ev))
                cost_per_ps = round(eff_gold_cost / max(1, ps_gain), 2)
                stamina_items.append({
                    "id": iid,
                    "name": meta["name"],
                    "num": num,
                    "price": price,
                    "ps": ps_gain,
                    "max_ps": max_ps,
                    "stat_ev": stat_ev,
                    "is_gamble": is_gamble,
                    "cost_per_ps": cost_per_ps,
                })
            elif meta["cat"] == "bond" and next_week_trains > 0:
                b_info = calc_shop_bond_item_ev(iid, price, state, strategy=strategy)
                b_ev = b_info["ev"]
                net_over_keep = round(b_ev - price * gold_keep_unit_ev, 1)
                value_items.append({
                    "id": iid,
                    "cat": "bond",
                    "name": meta["name"],
                    "price": price,
                    "ev": b_ev,
                    "tag": b_info["tag"],
                    "prio": round(50.0 + net_over_keep, 1),
                    "desc": clean_desc,
                })
                if b_ev > 0.0 or int(b_info.get("eff_total", 0) or 0) > 0:
                    inv_candidates.append({
                        "id": iid,
                        "cat": "bond",
                        "name": meta["name"],
                        "num": num,
                        "price": price,
                        "unit_ev": b_ev,
                        "w_gain": b_info["w_gain"],
                        "tag": b_info["tag"],
                    })
            elif meta["cat"] == "buff" and next_week_trains > 0:
                days = int(meta.get("days", 3) or 3)
                subcat = meta.get("subcat", "")
                sid_wk = meta.get("state_id")
                if subcat in ("equip_boost_ps", "equip_boost_free"):
                    crit_ready_cnt, tracked_cnt = get_crit_ready_equipment_count(state)
                    if tracked_cnt > 0 and crit_ready_cnt == 0:
                        value_items.append({
                            "id": iid,
                            "cat": "buff",
                            "name": f"{meta['name']}(无暴击器材暂缓)",
                            "price": price,
                            "ev": 0.0,
                            "tag": "",
                            "prio": 15,
                            "desc": clean_desc,
                        })
                        continue
                # 雪原第 3 周末（R20/R21）进入第 4 周温泉合宿（R22 周一非比赛且立刻刷店！）：
                # - R21 关店前买 4 天 Buff（如 31104 器材指导教程+）可完整覆盖 R22~R24 共 3 次全 Lv5 温泉训练，纳入周末商店投资比价；
                # - R20 周六提示「周日R21关店前买覆温泉3训」（不误写「周二买」，因 R22 已刷店）。
                exp_r_shop = infer_exp_round(state)
                if (
                    is_bliz_shop
                    and exp_r_shop == 21
                    and days >= 4
                    and (not sid_wk or sid_wk not in (state.get("active_states") or set()))
                    and subcat in ("equip_boost_ps", "equip_boost_free", "ps_discount", "teammate_emoji")
                ):
                    cov_onsen = count_training_days_in_window(21, days, has_sat_train=has_doumeki_in_lineup(state), state=state)
                    if cov_onsen >= 3:
                        buff_ev = 0.0
                        if subcat in ("equip_boost_ps", "equip_boost_free"):
                            crit_ready_c, tracked_c = get_crit_ready_equipment_count(state)
                            eff_crit_c = max(1, crit_ready_c) if tracked_c > 0 else 2
                            crit_prob = min(0.88, 0.42 + 0.14 * eff_crit_c)
                            bonus_pct = float(meta.get("crit_bonus_pct", 40 if subcat == "equip_boost_ps" else 25) or 30)
                            per_train_ev = (bonus_pct / 40.0) * 32.0 * crit_prob
                            ps_pen = (cov_onsen * 3.5) if subcat == "equip_boost_ps" else 0.0
                            buff_ev = round(max(0.0, cov_onsen * per_train_ev - ps_pen), 1)
                        elif subcat == "ps_discount":
                            disc_pct = int(meta.get("discount_pct", 40) or 40)
                            saved_ps = cov_onsen * (14 if disc_pct >= 60 else 10)
                            buff_ev = round(saved_ps * 1.45, 1)
                        elif subcat == "teammate_emoji":
                            buff_ev = round(cov_onsen * 18.0, 1)
                        tag_b = f"覆温泉{cov_onsen}训"
                        net_over_keep_b = round(buff_ev - price * gold_keep_unit_ev, 1)
                        value_items.append({
                            "id": iid,
                            "cat": "buff",
                            "name": f"{meta['name']}({tag_b})",
                            "price": price,
                            "ev": buff_ev,
                            "tag": tag_b,
                            "prio": round(52.0 + net_over_keep_b, 1),
                            "desc": clean_desc,
                        })
                        if buff_ev >= 20.0:
                            inv_candidates.append({
                                "id": iid,
                                "cat": "buff",
                                "name": meta["name"],
                                "num": 1,
                                "price": price,
                                "unit_ev": buff_ev,
                                "w_gain": 0,
                                "tag": tag_b,
                            })
                        continue
                if is_bliz_shop and exp_r_shop == 20 and days >= 4:
                    wait_lbl = f"⏳周日R21买覆温泉{min(3, days - 1)}训"
                else:
                    wait_lbl = f"⏳周二买覆{min(4, days)}训"
                value_items.append({
                    "id": iid,
                    "cat": "buff",
                    "name": f"{meta['name']}({wait_lbl})",
                    "price": price,
                    "ev": 0.0,
                    "tag": "",
                    "prio": 42 if meta["tier"] == "T0" else 35,
                    "desc": clean_desc,
                })
            elif meta["cat"] == "facility" and next_week_trains > 0:
                f_info = calc_shop_facility_item_ev(iid, price, state, strategy)
                f_ev = f_info["ev"]
                net_over_keep = round(f_ev - price * gold_keep_unit_ev, 1)
                value_items.append({
                    "id": iid,
                    "cat": "facility",
                    "name": meta["name"],
                    "price": price,
                    "ev": f_ev,
                    "tag": f_info["tag"],
                    "prio": round(45.0 + net_over_keep, 1),
                    "desc": clean_desc,
                })
                if f_ev >= 4.0:
                    inv_candidates.append({
                        "id": iid,
                        "cat": "facility",
                        "name": meta["name"],
                        "num": num,
                        "price": price,
                        "unit_ev": f_ev,
                        "w_gain": 0,
                        "train_idx": int(meta.get("train_idx", 1)),
                        "lv_gain": int(meta.get("lv_gain") or (2 if (iid % 100 == 20) else 1)),
                        "tag": f_info["tag"],
                    })
            elif meta["cat"] == "stat":
                st_id = int(meta.get("stat", 0) or 0)
                gain_v = int(meta.get("gain") or 0)
                eval_1 = eval_shop_stat_item(iid, 1, props)
                unit_ev = eval_1["ev"]
                if unit_ev > 0:
                    stat_shop_items.append({
                        "id": iid,
                        "name": meta["name"],
                        "num": num,
                        "price": price,
                        "stat": st_id,
                        "gain": gain_v,
                        "unit_ev": unit_ev,
                        "tag_1": eval_1["tag"],
                    })
                    # 仅在允许常规周末直购纯属性的窗口（W6 清仓 / 商店流 / W4~W5 高额印钞机 / 雪原高PPA）纳入商店投资候选，
                    # 统一由 plan_shop_investments 按真实非线性边际金价裁决（W1~W5 常规局保留现金给 #82/彩蛋/药水/Buff）；
                    # 雪原 W1 周末 (R06/R07) 商店跨周末不刷新且 R08 暴风雪送建材，餐车未满级前延后吃商店 PPA 属性货至 R09 刷店前统一扫货；
                    # 全流派同款属性货均按 min(num, 3) 拆件进入 0/1 背包，一次报清应买件数（×2/×3），避免买 1 件后又冒出第 2 件。
                    is_bliz_w1_defer_ppa_stat = (
                        is_bliz_shop
                        and bool(meta.get("uses_store_ppa"))
                        and (exp_r_shop in (6, 7))
                        and int((state.get("building_levels_by_mat") or {}).get(22, 0) or 0) < 9
                    )
                    if (next_week_trains > 0 or is_bliz_shop) and unit_ev >= 4.0 and allow_weekend_stat_buy and not is_bliz_w1_defer_ppa_stat:
                        split_cnt = min(int(num), 3)
                        is_st_rst = is_store_item_arashiyama_restockable(it, state)
                        for _ in range(max(1, split_cnt)):
                            inv_candidates.append({
                                "id": iid,
                                "cat": "stat",
                                "name": meta["name"],
                                "num": 1,
                                "price": price,
                                "unit_ev": unit_ev,
                                "w_gain": 0,
                                "tag": eval_1["tag"],
                                "is_restockable": is_st_rst,
                            })
                if st_id in short_stats or st_id == 0 or gain_v >= 35 or next_week_trains == 0:
                    eff_cost_w = 0.12 if next_week_trains == 0 else gold_keep_unit_ev
                    net_s = round(unit_ev - price * eff_cost_w, 1)
                    value_items.append({
                        "id": iid,
                        "cat": "stat",
                        "name": meta["name"],
                        "price": price,
                        "ev": unit_ev,
                        "tag": eval_1["tag"],
                        "prio": (round(60.0 + net_s, 1) if next_week_trains == 0 else round(38.0 + net_s, 1)) if unit_ev > 0 else -10.0,
                        "desc": clean_desc,
                    })

    # 稳定必回体药水 (is_gamble=False: 1201/1202/1001~1003) 绝对优先于 50% 赌狗特价饮 (1161~1163)
    stamina_items.sort(key=lambda x: (x.get("is_gamble", False), x["cost_per_ps"], x["price"]))
    value_items.sort(key=lambda x: -x["prio"])
    stat_shop_items.sort(key=lambda x: -(x["unit_ev"] / max(1, x["price"])))
    arashi_prof_wk = get_arashiyama_restock_profile(state)
    if arashi_prof_wk["active"] and arashi_prof_wk["rem_total"] > 0:
        wk_gold_now = max(0, int(state.get("gold", 0) or 0))
        def _arashi_inv_sort_key(x: dict) -> tuple:
            base_roi = (x["unit_ev"] - x["price"] * gold_keep_unit_ev) / max(1, x["price"])
            if x.get("cat") in ("special", "stat") and x.get("is_restockable", False):
                m_a = calc_arashiyama_item_chain_metrics(
                    int(x["id"]),
                    int(x["price"]),
                    float(x["unit_ev"]),
                    wk_gold_now,
                    gold_keep_unit_ev,
                    state,
                    profile=arashi_prof_wk,
                    is_restockable=True,
                    is_stat_like=True,
                )
                return (
                    -(1 if m_a["is_stacking"] else 0),
                    -m_a["per_slot_net_ev"],
                    -(x["unit_ev"] - x["price"] * gold_keep_unit_ev),
                    -base_roi,
                )
            return (0, 0.0, -(x["unit_ev"] - x["price"] * gold_keep_unit_ev), -base_roi)
        inv_candidates.sort(key=_arashi_inv_sort_key)
    else:
        inv_candidates.sort(key=lambda x: -((x["unit_ev"] - x["price"] * gold_keep_unit_ev) / max(1, x["price"])))

    def plan_final_shop_stats(avail_gold: int, init_props: dict = None) -> dict:
        """毕业前最后周末(R48, 仅周六1动)：在给定剩余金币预算 avail_gold 下，动态递推属性上限与1200折半求商店加属性道具的最优购买组合"""
        if not is_final_single_weekend or avail_gold <= 0 or not stat_shop_items:
            return {"str": "", "cost": 0, "ev": 0.0, "items": []}
        start_props = dict(init_props if init_props is not None else props)
        best_combo = (0.0, 0, [], [])  # (ev, -cost, picked_list, items_list)

        def _dfs(idx: int, rem_g: int, cur_p: dict, acc_ev: float, spent_g: int, picked: list, picked_items: list):
            nonlocal best_combo
            if (acc_ev, -spent_g) > (best_combo[0], best_combo[1]):
                best_combo = (acc_ev, -spent_g, list(picked), list(picked_items))
            if idx >= len(stat_shop_items):
                return
            it = stat_shop_items[idx]
            # 0 件分支
            _dfs(idx + 1, rem_g, cur_p, acc_ev, spent_g, picked, picked_items)
            for cnt in range(1, it["num"] + 1):
                cost_c = cnt * it["price"]
                if cost_c <= rem_g:
                    if it.get("is_special"):
                        res_c = {"ev": float(it["unit_ev"]) * cnt, "next_props": cur_p, "tag": it.get("tag_1", "白神特供")}
                    else:
                        res_c = eval_shop_stat_item(it["id"], cnt, cur_p)
                    ev_c = res_c["ev"]
                    if ev_c <= 0:
                        break
                    cnt_s = f"×{cnt}" if cnt > 1 else ""
                    picked.append(f"{it['name']}{cnt_s}({res_c['tag']})")
                    picked_items.append({
                        "id": it["id"],
                        "count": cnt,
                        "cat": "stat",
                        "reason": f"末周清仓({res_c['tag']})",
                    })
                    _dfs(idx + 1, rem_g - cost_c, res_c["next_props"], round(acc_ev + ev_c, 1), spent_g + cost_c, picked, picked_items)
                    picked.pop()
                    picked_items.pop()

        _dfs(0, avail_gold, start_props, 0.0, 0, [], [])
        return {
            "str": "+".join(best_combo[2]),
            "cost": -best_combo[1],
            "ev": round(best_combo[0], 1),
            "items": best_combo[3],
        }

    _inv_plan_cache: dict[tuple, dict] = {}
    _bond_eval_cache: dict[tuple, dict] = {}
    _fac_eval_cache: dict[tuple, dict] = {}
    _stat_any_cache: dict[tuple, tuple[float, dict, str]] = {}
    _pot_plan_cache: dict[tuple, dict] = {}
    _pareto_inv_built = False
    _pareto_inv_cands: list[dict] = []
    _pareto_inv_frontier: list[tuple[int, float, int, list[tuple[int, str]]]] = []  # (cost, ev, w_gain, picked)

    def _eval_stat_one_cached(iid_s: int, cur_props: dict) -> tuple[float, dict, str]:
        meta_s = _get_store_item_meta(iid_s, state) or {}
        mode_s = meta_s.get("mode", "single")
        if mode_s == "single":
            st_k_s = int(meta_s.get("stat", 0))
            cur_v_s = int(cur_props.get(st_k_s, 200))
            ck_s = ("s", iid_s, cur_v_s)
            hit = _stat_any_cache.get(ck_s)
            if hit is None:
                res_s = eval_shop_stat_item(iid_s, 1, cur_props)
                new_v_s = int(res_s["next_props"].get(st_k_s, cur_v_s))
                hit = (float(res_s.get("ev", 0.0)), (st_k_s, new_v_s), str(res_s.get("tag", "")))
                _stat_any_cache[ck_s] = hit
            ev_s, (stk_h, new_vh), tag_h = hit
            if new_vh != cur_v_s:
                nxt_p = dict(cur_props)
                nxt_p[stk_h] = new_vh
            else:
                nxt_p = cur_props
            return ev_s, nxt_p, tag_h
        if mode_s in ("rec_1", "rec_2"):
            rec_key = tuple(int(cur_props.get(k, 200)) for k in rec_stats)
            ck_s = ("r", iid_s, rec_key)
            hit = _stat_any_cache.get(ck_s)
            if hit is None:
                res_s = eval_shop_stat_item(iid_s, 1, cur_props)
                new_rec = tuple(int(res_s["next_props"].get(k, 200)) for k in rec_stats)
                hit = (float(res_s.get("ev", 0.0)), new_rec, str(res_s.get("tag", "")))
                _stat_any_cache[ck_s] = hit
            ev_s, new_rec, tag_h = hit
            if new_rec != rec_key:
                nxt_p = dict(cur_props)
                for rk_i, k in enumerate(rec_stats):
                    nxt_p[k] = new_rec[rk_i]
            else:
                nxt_p = cur_props
            return ev_s, nxt_p, tag_h
        # all_6 / rand_1
        p6_key = (
            int(cur_props.get(101, 200)),
            int(cur_props.get(102, 200)),
            int(cur_props.get(103, 200)),
            int(cur_props.get(104, 200)),
            int(cur_props.get(105, 200)),
            int(cur_props.get(106, 200)),
        )
        ck_s = ("a", iid_s, p6_key)
        hit = _stat_any_cache.get(ck_s)
        if hit is None:
            res_s = eval_shop_stat_item(iid_s, 1, cur_props)
            np_s = res_s["next_props"]
            new_p6 = (
                int(np_s.get(101, 200)),
                int(np_s.get(102, 200)),
                int(np_s.get(103, 200)),
                int(np_s.get(104, 200)),
                int(np_s.get(105, 200)),
                int(np_s.get(106, 200)),
            )
            hit = (float(res_s.get("ev", 0.0)), new_p6, str(res_s.get("tag", "")))
            _stat_any_cache[ck_s] = hit
        ev_s, new_p6, tag_h = hit
        if new_p6 != p6_key:
            nxt_p = dict(cur_props)
            for ki, k in enumerate((101, 102, 103, 104, 105, 106)):
                nxt_p[k] = new_p6[ki]
        else:
            nxt_p = cur_props
        return ev_s, nxt_p, tag_h

    def _build_pareto_inv_frontier():
        """
        全周末一次性精确分解构造商店投资 Pareto 前沿（0 启发式剪枝，100% 数学等价于暴力穷举）：
        - bond / facility / special / stat 四类内部收益完全独立可加，各自做精确子表枚举后按成本卷积合并；
        - 按 cost 升序保留严格递增 ev 的 Pareto 前沿，全周末 20~50 次 plan_shop_investments 调用全部退化为 O(|Pareto|) 查表。
        """
        nonlocal _pareto_inv_built, _pareto_inv_cands, _pareto_inv_frontier
        _pareto_inv_built = True
        if not inv_candidates:
            _pareto_inv_cands = []
            _pareto_inv_frontier = []
            return

        max_inv_cands = 14 if arch_key_shop == "store" else 12
        if len(inv_candidates) > max_inv_cands:
            prio_c = [x for x in inv_candidates if x["cat"] in ("special", "bond")]
            other_c = [x for x in inv_candidates if x["cat"] not in ("special", "bond")]
            cands = (prio_c + other_c)[:max_inv_cands]
        else:
            cands = list(inv_candidates)
        _pareto_inv_cands = cands

        bond_idx = [i for i, x in enumerate(cands) if x["cat"] == "bond"]
        fac_idx = [i for i, x in enumerate(cands) if x["cat"] == "facility"]
        spec_idx = [i for i, x in enumerate(cands) if x["cat"] == "special"]
        stat_idx = [i for i, x in enumerate(cands) if x["cat"] == "stat"]

        # 1) bond 子表（含 w_gain，按 cost 保留最大 ev；同 ev 保留更大 w_gain；支持同款多件递推）
        base_tram = dict(state.get("supactor_trammel") or state.get("supactor_card_trammel") or {})
        bond_tbl: dict[int, tuple[float, int, list[tuple[int, str]]]] = {0: (0.0, 0, [])}

        def _enum_bond(pos: int, cur_tram: dict, acc_ev: float, cost: int, w_g: int, picked: list):
            if pos >= len(bond_idx):
                if cost > 0:
                    prev = bond_tbl.get(cost)
                    if prev is None or (acc_ev, w_g) > (prev[0], prev[1]):
                        bond_tbl[cost] = (acc_ev, w_g, list(picked))
                return
            _enum_bond(pos + 1, cur_tram, acc_ev, cost, w_g, picked)
            ci = bond_idx[pos]
            it = cands[ci]
            max_qty_b = max(1, min(int(it.get("num", 1) or 1), 3))
            gain_v = (_get_store_item_meta(it["id"], state) or {}).get("trammel_gain", 5)
            tram_run = cur_tram
            ev_run = acc_ev
            cost_run = cost
            wg_run = w_g
            added_b = 0
            for _ in range(max_qty_b):
                if tram_run and all(int(v) >= 100 for v in tram_run.values()):
                    break
                b_ck = (it["id"], it["price"], tuple(sorted(tram_run.items())) if tram_run else ())
                b_res = _bond_eval_cache.get(b_ck)
                if b_res is None:
                    b_res = calc_shop_bond_item_ev(it["id"], it["price"], state, trammel_override=tram_run, strategy=strategy)
                    _bond_eval_cache[b_ck] = b_res
                b_ev_one = float(b_res["ev"])
                if b_ev_one <= 0.0 and int(b_res.get("eff_total", 0) or 0) <= 0:
                    break
                tram_run = {k: min(100, v + gain_v) for k, v in tram_run.items()} if tram_run else {}
                ev_run += b_ev_one
                cost_run += it["price"]
                wg_run += int(b_res["w_gain"])
                picked.append((ci, str(b_res["tag"])))
                added_b += 1
                _enum_bond(pos + 1, tram_run, ev_run, cost_run, wg_run, picked)
            for _ in range(added_b):
                picked.pop()

        if bond_idx:
            _enum_bond(0, base_tram, 0.0, 0, 0, [])

        # 2) facility 子表（与原 _dfs_inv 100% 同口径：从 base_fac_lvs 起点递推 cur_lv_override；支持同款多本递推）
        base_fac_lvs = dict(_resolve_effective_focus_levels(state))
        fac_tbl: dict[int, tuple[float, list[tuple[int, str]]]] = {0: (0.0, [])}

        def _enum_fac(pos: int, cur_lvs: dict, acc_ev: float, cost: int, picked: list):
            if pos >= len(fac_idx):
                if cost > 0:
                    prev = fac_tbl.get(cost)
                    if prev is None or acc_ev > prev[0]:
                        fac_tbl[cost] = (acc_ev, list(picked))
                return
            _enum_fac(pos + 1, cur_lvs, acc_ev, cost, picked)
            ci = fac_idx[pos]
            it = cands[ci]
            t_idx_f = int(it.get("train_idx", 1))
            max_qty_f = max(1, min(int(it.get("num", 1) or 1), 3))
            lvs_run = cur_lvs
            ev_run = acc_ev
            cost_run = cost
            added_f = 0
            for _ in range(max_qty_f):
                cur_lv_f = int(lvs_run.get(t_idx_f, 1))
                if cur_lv_f >= 5:
                    break
                f_ck = (it["id"], cur_lv_f)
                f_res = _fac_eval_cache.get(f_ck)
                if f_res is None:
                    f_res = calc_shop_facility_item_ev(it["id"], it["price"], state, strategy, cur_lv_override=cur_lv_f)
                    _fac_eval_cache[f_ck] = f_res
                f_ev_v = float(f_res.get("ev", 0.0))
                if f_ev_v <= 0.0:
                    break
                nxt_lvs = dict(lvs_run)
                nxt_lvs[t_idx_f] = min(5, cur_lv_f + int(it.get("lv_gain", 1)))
                lvs_run = nxt_lvs
                ev_run += f_ev_v
                cost_run += it["price"]
                picked.append((ci, str(f_res.get("tag", it["tag"]))))
                added_f += 1
                _enum_fac(pos + 1, lvs_run, ev_run, cost_run, picked)
            for _ in range(added_f):
                picked.pop()

        if fac_idx:
            _enum_fac(0, base_fac_lvs, 0.0, 0, [])

        # 3) stat + special 子表（同 ID 拆件分组；单维可独立维先卷积，多维耦合做精确枚举 + 全模式缓存）
        stat_tbl: dict[int, tuple[float, list[tuple[int, str]]]] = {0: (0.0, [])}
        base_props = dict(props)
        if stat_idx:
            groups_by_id: dict[int, list[int]] = {}
            group_order: list[int] = []
            for ci in stat_idx:
                iid_g = int(cands[ci]["id"])
                if iid_g not in groups_by_id:
                    groups_by_id[iid_g] = []
                    group_order.append(iid_g)
                groups_by_id[iid_g].append(ci)

            has_multi_dim = any(
                (_get_store_item_meta(iid_g, state) or {}).get("mode", "single") != "single" for iid_g in group_order
            )
            if not has_multi_dim:
                # 全单维：按 stat_id 严格独立分解 + 1D 价格卷积（绝对 O(sum(dim_states) + D * C)）
                by_dim: dict[int, list[list[int]]] = {}
                for iid_g in group_order:
                    st_dim = int((_get_store_item_meta(iid_g, state) or {}).get("stat", 0) or 0)
                    by_dim.setdefault(st_dim, []).append(groups_by_id[iid_g])
                for dim_groups in by_dim.values():
                    dim_tbl: dict[int, tuple[float, list[tuple[int, str]]]] = {0: (0.0, [])}

                    def _enum_dim(g_pos: int, cur_p: dict, acc_ev: float, cost: int, picked: list):
                        if g_pos >= len(dim_groups):
                            if cost > 0:
                                prev = dim_tbl.get(cost)
                                if prev is None or acc_ev > prev[0]:
                                    dim_tbl[cost] = (acc_ev, list(picked))
                            return
                        grp = dim_groups[g_pos]
                        _enum_dim(g_pos + 1, cur_p, acc_ev, cost, picked)
                        p_run = cur_p
                        ev_run = acc_ev
                        c_run = cost
                        added = 0
                        for ci in grp:
                            it_g = cands[ci]
                            ev_one, p_nxt, tag_one = _eval_stat_one_cached(it_g["id"], p_run)
                            if ev_one <= 0.0:
                                break
                            p_run = p_nxt
                            ev_run += ev_one
                            c_run += it_g["price"]
                            picked.append((ci, tag_one))
                            added += 1
                            _enum_dim(g_pos + 1, p_run, ev_run, c_run, picked)
                        for _ in range(added):
                            picked.pop()

                    _enum_dim(0, base_props, 0.0, 0, [])
                    if len(dim_tbl) > 1:
                        nxt_tbl = dict(stat_tbl)
                        for c1, (e1, pk1) in stat_tbl.items():
                            for c2, (e2, pk2) in dim_tbl.items():
                                if c2 == 0:
                                    continue
                                nc = c1 + c2
                                ne = e1 + e2
                                prev = nxt_tbl.get(nc)
                                if prev is None or ne > prev[0]:
                                    nxt_tbl[nc] = (ne, pk1 + pk2)
                        stat_tbl = nxt_tbl
            else:
                # 含多维道具（如 1043 rand_1 / all_6 / rec_1 / rec_2）：按同 ID 分组精确枚举（全模式缓存 O(1) 命中）
                all_groups = [groups_by_id[iid_g] for iid_g in group_order]

                def _enum_stat_all(g_pos: int, cur_p: dict, acc_ev: float, cost: int, picked: list):
                    if g_pos >= len(all_groups):
                        if cost > 0:
                            prev = stat_tbl.get(cost)
                            if prev is None or acc_ev > prev[0]:
                                stat_tbl[cost] = (acc_ev, list(picked))
                        return
                    grp = all_groups[g_pos]
                    _enum_stat_all(g_pos + 1, cur_p, acc_ev, cost, picked)
                    p_run = cur_p
                    ev_run = acc_ev
                    c_run = cost
                    added = 0
                    for ci in grp:
                        it_g = cands[ci]
                        ev_one, p_nxt, tag_one = _eval_stat_one_cached(it_g["id"], p_run)
                        if ev_one <= 0.0:
                            break
                        p_run = p_nxt
                        ev_run += ev_one
                        c_run += it_g["price"]
                        picked.append((ci, tag_one))
                        added += 1
                        _enum_stat_all(g_pos + 1, p_run, ev_run, c_run, picked)
                    for _ in range(added):
                        picked.pop()

                _enum_stat_all(0, base_props, 0.0, 0, [])

        # 融入 special（白神 2★ 30 金特供等，互相独立 0/1 卷积）
        for ci in spec_idx:
            it_sp = cands[ci]
            sp_c = int(it_sp["price"])
            sp_e = float(it_sp["unit_ev"])
            sp_t = str(it_sp.get("tag") or "白神特供")
            nxt_tbl = dict(stat_tbl)
            for c1, (e1, pk1) in stat_tbl.items():
                nc = c1 + sp_c
                ne = e1 + sp_e
                prev = nxt_tbl.get(nc)
                if prev is None or ne > prev[0]:
                    nxt_tbl[nc] = (ne, pk1 + [(ci, sp_t)])
            stat_tbl = nxt_tbl

        # 4) 合并 fac_tbl × stat_tbl -> non_bond_tbl（并预先做单调 Pareto 压缩加速下一层卷积）
        non_bond_raw: dict[int, tuple[float, list[tuple[int, str]]]] = {}
        for cf, (ef, pkf) in fac_tbl.items():
            for cs, (es, pks) in stat_tbl.items():
                nc = cf + cs
                ne = ef + es
                prev = non_bond_raw.get(nc)
                if prev is None or ne > prev[0]:
                    non_bond_raw[nc] = (ne, pkf + pks)
        non_bond_pareto: list[tuple[int, float, list[tuple[int, str]]]] = []
        best_nb_ev = -1.0
        for c_k in sorted(non_bond_raw.keys()):
            e_k, pk_k = non_bond_raw[c_k]
            if c_k == 0 or e_k > best_nb_ev + 1e-9:
                non_bond_pareto.append((c_k, e_k, pk_k))
                if e_k > best_nb_ev:
                    best_nb_ev = e_k

        # 5) 合并 bond_tbl × non_bond_pareto -> 全局严格 Pareto 前沿（按 cost 升序仅保留严格递增 ev）
        # 带日向巡(1047)时按购买件数 mod 3 分桶保留前沿，防止“名义多花少量金币但恰好凑满 3 件触发返 30 金”的组合被误剪；
        # 未带日向巡时保持原单桶路径 0.000 零漂移。
        has_hinata_inv = get_hinata_rebate_cap(state) > 0
        if has_hinata_inv:
            bucket_by_mod: dict[int, dict[int, tuple[float, int, list[tuple[int, str]]]]] = {0: {}, 1: {}, 2: {}}
            for cb, (eb, wb, pkb) in bond_tbl.items():
                for cnb, enb, pknb in non_bond_pareto:
                    nc = cb + cnb
                    if nc == 0:
                        continue
                    ne = eb + enb
                    pk_all = pkb + pknb
                    mod_k = len(pk_all) % 3
                    tbl_m = bucket_by_mod[mod_k]
                    prev = tbl_m.get(nc)
                    if prev is None or (ne, wb) > (prev[0], prev[1]):
                        tbl_m[nc] = (ne, wb, pk_all)
            frontier = []
            for mod_k in (0, 1, 2):
                best_m_ev = 0.0
                for c_k in sorted(bucket_by_mod[mod_k].keys()):
                    e_k, w_k, pk_k = bucket_by_mod[mod_k][c_k]
                    if e_k > best_m_ev + 1e-9:
                        frontier.append((c_k, e_k, w_k, pk_k))
                        best_m_ev = e_k
            frontier.sort(key=lambda x: x[0])
            _pareto_inv_frontier = frontier
        else:
            total_by_cost: dict[int, tuple[float, int, list[tuple[int, str]]]] = {}
            for cb, (eb, wb, pkb) in bond_tbl.items():
                for cnb, enb, pknb in non_bond_pareto:
                    nc = cb + cnb
                    if nc == 0:
                        continue
                    ne = eb + enb
                    prev = total_by_cost.get(nc)
                    if prev is None or (ne, wb) > (prev[0], prev[1]):
                        total_by_cost[nc] = (ne, wb, pkb + pknb)

            frontier: list[tuple[int, float, int, list[tuple[int, str]]]] = []
            best_tot_ev = 0.0
            for c_k in sorted(total_by_cost.keys()):
                e_k, w_k, pk_k = total_by_cost[c_k]
                if e_k > best_tot_ev + 1e-9:
                    frontier.append((c_k, e_k, w_k, pk_k))
                    best_tot_ev = e_k
            _pareto_inv_frontier = frontier

    def plan_shop_investments(
        avail_gold: int,
        extra_gold_after: int = 0,
        *,
        note_egg_bought: Optional[bool] = None,
    ) -> dict:
        """
        在常规周末给定可用金币预算 avail_gold（及后续确定进账 extra_gold_after）下，
        使用真实非线性边际金价 keep_gold_ev(rem) - keep_gold_ev(rem - price) 寻优商店投资组合：
        - 彻底消除旧版死常数 0.36 与非线性 keep_gold_ev 打架（650 金任务期自动零买入不亏分、W3 守 120 底仓、W6 溢出期自动买赚分道具）；
        - 基于精确子表分解与全局 Pareto 前沿查表，100% 严格等价于暴力穷举（0 误剪）且热路径 O(|Pareto|)。
        """
        if is_final_single_weekend or avail_gold <= 0 or not inv_candidates:
            return {"str": "", "cost": 0, "ev": 0.0, "net_ev": 0.0, "w_gain": 0, "items": []}

        use_nb_inv = bool(note_egg_bought is True and not _note_egg_exhausted_base)
        inv_ck = (int(avail_gold), int(extra_gold_after or 0), use_nb_inv)
        cached_inv = _inv_plan_cache.get(inv_ck)
        if cached_inv is not None:
            return cached_inv

        if not _pareto_inv_built:
            _build_pareto_inv_frontier()

        end_gold_base = max(0, int(avail_gold)) + max(0, int(extra_gold_after or 0))
        base_keep_ev = keep_gold_ev(end_gold_base, note_egg_bought=note_egg_bought)
        best_net_key = (0.0, 0)
        best_entry = None
        cands_ref_inv = _pareto_inv_cands
        free_buy_cnt_inv = sum(int(x.get("num", 1) or 1) for x in free_items)
        hinata_base_cnt_inv = int(state.get("normal_store_buy_cnt", 0) or 0) + free_buy_cnt_inv
        buy5_base_cnt = hinata_base_cnt_inv if is_bliz_shop else 99
        for spent_g, acc_ev, acc_w, picked_list in _pareto_inv_frontier:
            if spent_g > avail_gold:
                break
            rem_no_h_inv = max(0, end_gold_base - spent_g)
            keep_no_h_inv = keep_gold_ev(rem_no_h_inv, note_egg_bought=note_egg_bought)
            _, eff_hinata_inv = calc_hinata_buy3_rebate(
                state,
                cur_buy_cnt=hinata_base_cnt_inv,
                step_buys=len(picked_list),
            )
            hinata_inv_ev = (
                keep_gold_ev(float(rem_no_h_inv) + eff_hinata_inv, note_egg_bought=note_egg_bought) - keep_no_h_inv
                if eff_hinata_inv > 0.0
                else 0.0
            )
            gold_opp = base_keep_ev - keep_no_h_inv
            buy5_bonus = (
                calc_blizzard_buy5_marginal_ev(state, strategy, cur_buy_cnt=buy5_base_cnt, step_buys=len(picked_list))
                if (is_bliz_shop and buy5_base_cnt < BLIZZARD_STORE_FREE_GIFT_THRESHOLD and picked_list)
                else 0.0
            )
            arashi_bonus_inv = 0.0
            if arashi_prof_wk["active"] and arashi_prof_wk["rem_total"] > 0 and picked_list:
                rem_bud_inv = max(0, int(avail_gold) - int(spent_g)) + int(eff_hinata_inv)
                if rem_bud_inv > 0:
                    pk_entries_inv = [
                        {
                            "id": int(cands_ref_inv[p_idx]["id"]),
                            "price": int(cands_ref_inv[p_idx]["price"]),
                            "count": 1,
                            "unit_ev": float(cands_ref_inv[p_idx]["unit_ev"]),
                            "cat": str(cands_ref_inv[p_idx]["cat"]),
                            "is_restockable": bool(cands_ref_inv[p_idx].get("is_restockable", False)),
                        }
                        for p_idx, _ in picked_list
                    ]
                    arashi_bonus_inv = calc_arashiyama_bundle_restock_bonus(
                        pk_entries_inv,
                        rem_bud_inv,
                        state,
                        profile=arashi_prof_wk,
                        keep_gold_fn=(lambda g_v: keep_gold_ev(g_v, note_egg_bought=note_egg_bought)),
                        end_gold_after_picked=float(rem_no_h_inv) + eff_hinata_inv,
                        is_clearance=False,
                    )
            eff_acc_ev = round(acc_ev + buy5_bonus + hinata_inv_ev + arashi_bonus_inv, 2)
            net_exact = round(eff_acc_ev - gold_opp, 2)
            # 纯设施书组合与平日 eval_shop_facility_buy_advice 的 net_ev >= 3.0 门槛严格对齐，
            # 防止 +0.1~+2.9 EV 的边缘设施书在周日推荐买、周一又因未达 3.0 门槛反悔不买
            min_net_req = (
                3.0
                if (picked_list and all(cands_ref_inv[p_idx]["cat"] == "facility" for p_idx, _ in picked_list))
                else 0.0
            )
            if net_exact >= min_net_req and net_exact > 0.0 and (net_exact, -spent_g) > best_net_key:
                best_net_key = (net_exact, -spent_g)
                best_entry = (spent_g, eff_acc_ev, net_exact, acc_w, picked_list)

        if best_entry is None:
            best_res = {"str": "", "cost": 0, "ev": 0.0, "net_ev": 0.0, "w_gain": 0, "items": []}
        else:
            b_spent, b_ev, b_net, b_w, b_picked = best_entry
            merged_items: list[dict] = []
            merged_str_meta: list[dict] = []
            by_key: dict[tuple[int, str], dict] = {}
            by_str_key: dict[tuple[int, str], dict] = {}
            cands_ref = _pareto_inv_cands
            for p_idx, p_tag in b_picked:
                pit = cands_ref[p_idx]
                mk = (int(pit["id"]), str(pit["cat"]))
                ex = by_key.get(mk)
                if ex is not None:
                    ex["count"] = int(ex["count"]) + 1
                    sm = by_str_key[mk]
                    sm["count"] += 1
                    sm["total_price"] += int(pit["price"])
                else:
                    cp = {
                        "id": pit["id"],
                        "count": 1,
                        "cat": pit["cat"],
                        "reason": f"周末投资({p_tag})",
                    }
                    by_key[mk] = cp
                    merged_items.append(cp)
                    sm = {
                        "name": pit["name"],
                        "count": 1,
                        "total_price": int(pit["price"]),
                        "tag": p_tag,
                    }
                    by_str_key[mk] = sm
                    merged_str_meta.append(sm)
            str_parts = [
                f"{sm['name']}{'×' + str(sm['count']) if sm['count'] > 1 else ''}({sm['total_price']}金·{sm['tag']})"
                for sm in merged_str_meta
            ]
            best_res = {
                "str": "+".join(str_parts),
                "cost": b_spent,
                "ev": round(b_ev, 1),
                "net_ev": round(b_net, 1),
                "w_gain": b_w,
                "items": merged_items,
            }
        _inv_plan_cache[inv_ck] = best_res
        return best_res

    def plan_shop_potions(
        cur_ps: int,
        avail_gold: int,
        extra_w_gain: int = 0,
        cap_override: Optional[int] = None,
        post_ps_delta: int = 0,
        *,
        allow_gamble: bool = True,
        regen_ps_bonus: int = 0,
        extra_gold_after: int = 0,
        exclude_item_counts: Optional[dict[int, int]] = None,
        note_egg_bought: Optional[bool] = None,
    ):
        """
        在给定当前体力 cur_ps 与可用预算 avail_gold 下，使用全引擎统一凹势函数 V_ps + 动态边际金价 keep_gold_ev 规划体力药：
        - 稳定药水：直接转移 ps -> min(cap, ps + gain)；
        - 50% 赌狗药 (is_gamble=True: 1161/1162/1163)：严格按两点真实分布计算，且 allow_gamble=False 时禁入；
        - 破限 cap > ps_cap 时在 W2~W4 无排队哨子同步延展 target_p；
        - 若指定 regen_ps_bonus > 0（如 #22~24 持续回体蛋），将终态评估水位上移防止与持续回体双计；
        - 买药门槛改用真实边际金价 keep_gold_ev(rem) - keep_gold_ev(rem - price)，消除 0.32 死常数冲突。
        """
        cap = max(ps_cap, int(cap_override or ps_cap))
        start_p = max(0, min(cap, int(cur_ps)))
        post_d = int(post_ps_delta or 0)
        regen_b = max(0, int(regen_ps_bonus or 0))
        eff_post = post_d + regen_b

        def _shift_dist_val(dist: dict[int, float]) -> dict[int, float]:
            if eff_post == 0:
                return dist
            shifted: dict[int, float] = {}
            for p_k, pr in dist.items():
                p_fin = max(0, min(cap, p_k + eff_post))
                shifted[p_fin] = shifted.get(p_fin, 0.0) + pr
            return shifted

        def _shift_dist_real(dist: dict[int, float]) -> dict[int, float]:
            if post_d == 0:
                return dist
            shifted: dict[int, float] = {}
            for p_k, pr in dist.items():
                p_fin = max(0, min(cap, p_k + post_d))
                shifted[p_fin] = shifted.get(p_fin, 0.0) + pr
            return shifted

        start_fin_p = max(0, min(cap, start_p + post_d))
        if next_week_trains == 0 or avail_gold < 0 or not stamina_items:
            return {
                "str": "",
                "ps_gain": 0,
                "final_ps": start_fin_p,
                "cost": 0,
                "ev": 0.0,
                "ps_dist": {start_p: 1.0},
                "items": [],
            }

        use_nb_pot = bool(note_egg_bought is True and not _note_egg_exhausted_base)
        excl_ck = tuple(sorted((int(k), int(v)) for k, v in (exclude_item_counts or {}).items() if v))
        pot_ck = (
            start_p, int(avail_gold), int(extra_w_gain or 0), cap, post_d,
            bool(allow_gamble), regen_b, int(extra_gold_after or 0), excl_ck, use_nb_pot,
        )
        cached_pot = _pot_plan_cache.get(pot_ck)
        if cached_pot is not None:
            return cached_pot

        avail_pots = []
        for st_it in stamina_items:
            is_gamb = bool(st_it.get("is_gamble", False))
            if is_gamb and not allow_gamble:
                continue
            rem_cnt = int(st_it["num"]) - int((exclude_item_counts or {}).get(st_it["id"], 0))
            if rem_cnt <= 0 or int(st_it["price"]) > avail_gold:
                continue
            avail_pots.append((st_it, rem_cnt))

        base_dist: dict[int, float] = {start_p: 1.0}
        if not avail_pots:
            return {
                "str": "",
                "ps_gain": 0,
                "final_ps": start_fin_p,
                "cost": 0,
                "ev": 0.0,
                "ps_dist": base_dist,
                "items": [],
            }

        base_p_fin = start_p + eff_post
        if base_p_fin < 0:
            base_p_fin = 0
        elif base_p_fin > cap:
            base_p_fin = cap
        base_v = _v_ps_single(base_p_fin, extra_w_gain=extra_w_gain, cap_override=cap)
        end_gold_base = max(0, int(avail_gold)) + max(0, int(extra_gold_after or 0))
        base_keep_ev = keep_gold_ev(end_gold_base, note_egg_bought=note_egg_bought, end_ps=base_p_fin)

        # 精确小背包 DFS：最大化全局目标 (ΔV_ps + stat_ev + KeepGold(rem_gold_end) - KeepGold(init_gold_end))
        # 商店药水通常 1~5 种、总库存极小，自然兼顾稳定药与 50% 赌狗药两点分布卷积，彻底消除顺序贪心次优
        best_key = (0.0, 0, 0, 0)  # (net_obj, -gamble_cnt, -cost_g, -total_cnt)
        best_state = (base_dist, base_v, 0.0, 0, [])  # (dist, v_val, stat_ev, cost_g, picks[(st_it, take_n)])

        def _convolve_one(dist: dict[int, float], is_gamb: bool, step_max_p: int, step_exp_p: int) -> dict[int, float]:
            if (not is_gamb) and len(dist) == 1:
                p0 = next(iter(dist))
                p_nxt = p0 + step_exp_p
                return {(cap if p_nxt > cap else p_nxt): 1.0}
            nxt: dict[int, float] = {}
            if is_gamb:
                for p_k, pr in dist.items():
                    p_win = p_k + step_max_p
                    if p_win > cap:
                        p_win = cap
                    half_pr = 0.5 * pr
                    nxt[p_win] = nxt.get(p_win, 0.0) + half_pr
                    nxt[p_k] = nxt.get(p_k, 0.0) + half_pr
            else:
                for p_k, pr in dist.items():
                    p_nxt = p_k + step_exp_p
                    if p_nxt > cap:
                        p_nxt = cap
                    nxt[p_nxt] = nxt.get(p_nxt, 0.0) + pr
            return nxt

        avail_pots_spec = [
            (
                st_it,
                rem_cnt,
                int(st_it["price"]),
                bool(st_it.get("is_gamble", False)),
                int(st_it.get("max_ps", st_it["ps"])),
                int(st_it["ps"]),
                float(st_it.get("stat_ev", 0.0) or 0.0),
            )
            for st_it, rem_cnt in avail_pots
        ]
        n_pots = len(avail_pots_spec)

        hinata_base_cnt_pot = int(state.get("normal_store_buy_cnt", 0) or 0) + sum(
            int(x.get("num", 1) or 1) for x in free_items
        )

        def _dfs_pot(
            idx: int,
            rem_g: int,
            cur_dist: dict[int, float],
            stat_acc: float,
            cost_acc: int,
            gamble_cnt: int,
            tot_cnt: int,
            picks: list,
        ):
            nonlocal best_key, best_state
            if idx >= n_pots:
                if tot_cnt > 0:
                    rem_end_no_h = max(0, end_gold_base - cost_acc)
                    _, eff_hinata_pot = calc_hinata_buy3_rebate(
                        state,
                        cur_buy_cnt=hinata_base_cnt_pot,
                        step_buys=tot_cnt,
                    )
                    rem_end_with_h = float(rem_end_no_h) + eff_hinata_pot
                    if len(cur_dist) == 1:
                        p_fin = next(iter(cur_dist)) + eff_post
                        if p_fin < 0:
                            p_fin = 0
                        elif p_fin > cap:
                            p_fin = cap
                        v_now = _v_ps_single(p_fin, extra_w_gain=extra_w_gain, cap_override=cap)
                        cur_keep_no_h = keep_gold_ev(rem_end_no_h, note_egg_bought=note_egg_bought, end_ps=p_fin)
                        hinata_pot_ev = (
                            keep_gold_ev(rem_end_with_h, note_egg_bought=note_egg_bought, end_ps=p_fin) - cur_keep_no_h
                            if eff_hinata_pot > 0.0
                            else 0.0
                        )
                    else:
                        cur_dist_fin = _shift_dist_val(cur_dist)
                        v_now = 0.0
                        cur_keep_no_h = 0.0
                        hinata_pot_ev = 0.0
                        for p_k, pr in cur_dist_fin.items():
                            v_now += pr * _v_ps_single(p_k, extra_w_gain=extra_w_gain, cap_override=cap)
                            k_no_h = keep_gold_ev(rem_end_no_h, note_egg_bought=note_egg_bought, end_ps=p_k)
                            cur_keep_no_h += pr * k_no_h
                            if eff_hinata_pot > 0.0:
                                hinata_pot_ev += pr * (
                                    keep_gold_ev(rem_end_with_h, note_egg_bought=note_egg_bought, end_ps=p_k) - k_no_h
                                )
                    gold_opp = base_keep_ev - cur_keep_no_h
                    eff_stat_acc = stat_acc + hinata_pot_ev
                    net_obj = round((v_now - base_v) + eff_stat_acc - gold_opp, 2)
                    cand_key = (net_obj, -gamble_cnt, -cost_acc, -tot_cnt)
                    if net_obj > 0.5 and cand_key > best_key:
                        best_key = cand_key
                        best_state = (cur_dist, v_now, eff_stat_acc, cost_acc, list(picks))
                return

            st_it, rem_cnt, price_i, is_gamb, step_max_p, step_exp_p, step_stat_ev = avail_pots_spec[idx]

            # 0 瓶分支
            _dfs_pot(idx + 1, rem_g, cur_dist, stat_acc, cost_acc, gamble_cnt, tot_cnt, picks)

            # 1..max_take 瓶分支（若当前全部概率质量均已触及上限 cap 则无需继续加瓶）
            max_take = min(rem_cnt, rem_g // price_i) if price_i > 0 else rem_cnt
            d_step = cur_dist
            for k in range(1, max_take + 1):
                if len(d_step) == 1:
                    if next(iter(d_step)) >= cap:
                        break
                else:
                    all_capped = True
                    for p_k in d_step:
                        if p_k < cap:
                            all_capped = False
                            break
                    if all_capped:
                        break
                d_step = _convolve_one(d_step, is_gamb, step_max_p, step_exp_p)
                picks.append((st_it, k))
                _dfs_pot(
                    idx + 1,
                    rem_g - k * price_i,
                    d_step,
                    stat_acc + k * step_stat_ev,
                    cost_acc + k * price_i,
                    gamble_cnt + (k if is_gamb else 0),
                    tot_cnt + k,
                    picks,
                )
                picks.pop()

        _dfs_pot(0, avail_gold, base_dist, 0.0, 0, 0, 0, [])

        ps_dist, cur_v, stat_ev_acc, cost_g, best_picks = best_state
        # 实机喝药顺序铁律：同时含 50% 赌狗怪味饮料与稳定精力药时，必先赌怪味饮料（赌中即停省钱），未中再补稳药
        ordered_picks = sorted(
            best_picks,
            key=lambda pair: (0 if bool(pair[0].get("is_gamble", False)) else 1),
        )
        gamble_parts = []
        safe_parts = []
        picked_items = []
        for st_it, take_n in ordered_picks:
            is_gamb = bool(st_it.get("is_gamble", False))
            step_max_p = int(st_it.get("max_ps", st_it["ps"]))
            step_exp_p = int(st_it["ps"])
            cnt_s = f"×{take_n}" if take_n > 1 else ""
            if is_gamb:
                gamble_parts.append(f"{st_it['name']}{cnt_s}(50%+{step_max_p*take_n}/0体)")
            else:
                safe_parts.append(f"{st_it['name']}{cnt_s}(+{step_exp_p*take_n}体)")
            picked_items.append({
                "id": st_it["id"],
                "count": take_n,
                "cat": "stamina",
                "is_gamble": is_gamb,
                "reason": f"{'先赌回体' if is_gamb else '周末回体'}({st_it['name']}{cnt_s})",
            })
        if gamble_parts and safe_parts:
            pot_str = f"先赌{'+'.join(gamble_parts)}→未中补{'+'.join(safe_parts)}"
        elif gamble_parts:
            pot_str = "+".join(
                f"{st_it['name']}{f'×{take_n}' if take_n > 1 else ''}(🎲50%赌+{int(st_it.get('max_ps', st_it['ps']))*take_n}/0·均+{int(st_it['ps'])*take_n}体)"
                for st_it, take_n in ordered_picks
            )
        else:
            pot_str = "+".join(safe_parts)
        exp_end_p = sum(p_k * pr for p_k, pr in ps_dist.items())
        exp_fin_p = sum(p_k * pr for p_k, pr in _shift_dist_real(ps_dist).items())
        eff_gain = max(0, int(round(exp_end_p - start_p)))
        res_pot = {
            "str": pot_str,
            "ps_gain": eff_gain,
            "final_ps": int(round(exp_fin_p)),
            "cost": cost_g,
            "ev": round(max(0.0, (cur_v - base_v) + stat_ev_acc), 1),
            "ps_dist": ps_dist,
            "items": picked_items,
        }
        _pot_plan_cache[pot_ck] = res_pot
        return res_pot

    return {
        "keep_gold_ev": keep_gold_ev,
        "v_ps_delta": v_ps_delta,
        "w_mates": w_mates,
        "sels": sels,
        "gashapons": gashapons,
        "minigames": minigames,
        "free_items": free_items,
        "stamina_items": stamina_items,
        "value_items": value_items,
        "allow_weekend_stat_buy": allow_weekend_stat_buy,
        "rem_trains_now": rem_trains_now,
        "plan_final_shop_stats": plan_final_shop_stats,
        "plan_shop_investments": plan_shop_investments,
        "plan_shop_potions": plan_shop_potions,
    }


def lua_table_sort(items: list, key) -> list:
    """
    严格复现 Lua 5.1~5.4 / LuaJIT (`ltablib.c:auxsort`) 的原生不稳定快排行为（`n < 100` 确定性分支）。
    背景（2026-11-16 ~ 2026-12-03 共 5 组实机截图 + 日志交叉验证）：
      客户端 `mini_game_choose_view.lua` 直接调用 `table.sort(list, function(a, b) return a.diff < b.diff end)`，
      不带二级平手键；三元数组在 `[H1, H2, L]` 或 `[H, L1, L2]`（即 `a[3] < a[1]`）时首步会直接交换 `a[1]` 与 `a[3]`，
      从而把两个同档平手项的相对顺序翻转，而 `[L, H1, H2]` 等其余排列则保持原序。
    """
    arr = list(items)
    n = len(arr)
    if n <= 1:
        return arr

    def _auxsort(lo: int, up: int) -> None:
        while lo < up:
            # 1) 比较首尾：a[up] < a[lo] 则交换
            if key(arr[up]) < key(arr[lo]):
                arr[lo], arr[up] = arr[up], arr[lo]
            if up - lo == 1:
                return
            # 2) 中点三数取中：p = (lo + up) // 2（与 1-based 下标严格等价）
            p = (lo + up) // 2
            if key(arr[p]) < key(arr[lo]):
                arr[p], arr[lo] = arr[lo], arr[p]
            elif key(arr[up]) < key(arr[p]):
                arr[p], arr[up] = arr[up], arr[p]
            if up - lo == 2:
                return
            # 3) n >= 4 时的标准 Hoare 划分（pivot 暂存至 up - 1）
            pivot_key = key(arr[p])
            arr[p], arr[up - 1] = arr[up - 1], arr[p]
            i = lo
            j = up - 1
            while True:
                i += 1
                while i < up - 1 and key(arr[i]) < pivot_key:
                    i += 1
                j -= 1
                while j > lo and pivot_key < key(arr[j]):
                    j -= 1
                if j < i:
                    arr[i], arr[up - 1] = arr[up - 1], arr[i]
                    p = i
                    break
                arr[i], arr[j] = arr[j], arr[i]
            if p - lo < up - p:
                _auxsort(lo, p - 1)
                lo = p + 1
            else:
                _auxsort(p + 1, up)
                up = p - 1

    _auxsort(0, n - 1)
    return arr


def sort_minigames_for_ui(minigames: list[dict]) -> list[dict]:
    """
    按游戏客户端 `mini_game_choose_view.lua` 的真实屏幕排布（左 → 右）重排 `games_list`。
    5 组实机铁证（含 {3, 12, 36} 不可传递环 `3 ≺ 12 ≺ 36 ≺ 3`，数学证明绝非静态二级键排序）：
      - 2026-11-16: [36(100), 12(100), 32(80)]  → [32, 12, 36]（[H1, H2, L] 首尾交换翻转）
      - 2026-11-17: [35(40),  21(50),  34(30)]  → [34, 35, 21]
      - 2026-12-01: [11(65),  19(45),  3(85)]   → [19, 11, 3]
      - 2026-12-02: [12(100), 3(100),  31(60)]  → [31, 3, 12]（[H1, H2, L] 首尾交换翻转）
      - 2026-12-03: [10(60),  36(100), 3(100)]  → [10, 36, 3]（[L, H1, H2] 不交换保原序）
    """
    raw_order = sorted(minigames or (), key=lambda m: int(m.get("idx", 0)))
    return lua_table_sort(
        raw_order,
        key=lambda m: (
            int(m.get("price", 0)),
            int(MINIGAME_CFG_CATALOG.get(int(m["game_id"]), {}).get("base_gain", 0)),
        ),
    )


def format_gasha_weights_summary(state: Optional[dict]) -> str:
    """将实时扭蛋池档位权重（蓝/紫/金/彩）格式化为紧凑单行摘要，供 HUD 卡片与顶栏实时展示。"""
    w = (state or {}).get("gasha_weights") or {}
    if not isinstance(w, dict) or not w:
        return ""
    vals = [int(w.get(k, w.get(str(k), 0)) or 0) for k in (1, 2, 3, 4)]
    tot = sum(vals)
    if tot <= 0:
        return ""
    if 95 <= tot <= 105:
        return f"蓝{vals[0]}/紫{vals[1]}/金{vals[2]}/彩{vals[3]}"
    pcts = [int(round(v * 100.0 / tot)) for v in vals]
    return f"蓝{pcts[0]}%/紫{pcts[1]}%/金{pcts[2]}%/彩{pcts[3]}%"


def evaluate_waka_divination_refresh(
    state: dict,
    strategy: Optional[dict],
    scored_gashapon: list[dict],
    keep_gold_ev,
    gasha_profile: Optional[dict] = None,
    *,
    gasha_disc: bool = False,
    is_continue: bool = False,
    is_pool_stale: bool = False,
    is_final_single_weekend: bool = False,
) -> Optional[dict]:
    """
    1036 和歌初咲（文班）「转运 / 占卜刷新扭蛋货架」决策估值器：
    - 机制真值（docs/verified_mechanics.md 12/3 官方公告核销）：
      * 第 2 / 3 / 5 周各获得 1 次免费刷新扭蛋货架机会，最多保留 1 次（W2 末不刷进 W3 会溢出，W4 末不刷进 W5 会溢出）；
      * 2★ 命定：刷新后首次购买扭蛋必升级为超增强款；
    - 零花钱 360 满弹药权重：手握高现金（≥ gold_benchmark - 20，羽濑川队即 ≥ 340~360 金）且当前池无高 EV 蛋时，
      花钱转扭蛋的机会成本处于低位、刷新重 roll 池 + 2★ 超增强首购期望大幅拉高，果断建议占卜刷新；
    - 硬保护：当前池已有买得起的 #82/#1082/#11082 笔记继承彩蛋时严禁建议刷新。
    """
    _, lineup_set, _, _has_hk, _, _ = _build_lineup_talent_readers(state)
    if 1036 not in lineup_set:
        return None
    exp_r = infer_exp_round(state)
    week_no = min(7, max(1, (exp_r - 1) // 7 + 1))
    if week_no < 2:
        return None
    if bool(state.get("gasha_refreshed_in_session")) or int(state.get("gasha_refresh_cnt", 0) or 0) > 0:
        return None
    # 优先尊重服务端权威剩余次数 group_refresh_count（0/1）；无字段时按 W2/W3/W5 各发 1 次（上限留 1）精确递推库存
    grp_rf_cnt = state.get("gasha_group_refresh_cnt")
    if grp_rf_cnt is not None and int(grp_rf_cnt) <= 0:
        return None
    used_wks = set(int(w) for w in (state.get("waka_refresh_used_weeks") or set()) if w)
    if grp_rf_cnt is None:
        avail_charges = 0
        for w_sim in range(1, week_no + 1):
            if w_sim in (2, 3, 5):
                avail_charges = min(1, avail_charges + 1)
            if w_sim in used_wks and avail_charges > 0:
                avail_charges -= 1
        if avail_charges <= 0:
            return None

    gold = int(state.get("gold", 0) or 0)
    refresh_price = int(state.get("gasha_refresh_price", 0) or 0)
    min_egg_p = 30 if gasha_disc else 50
    if gold < refresh_price + min_egg_p:
        return None

    prof = gasha_profile if isinstance(gasha_profile, dict) else calc_gacha_lineup_profile(state, strategy)
    has_waka_s2 = bool(prof.get("has_waka_s2")) or _has_hk(1036, 2)
    gold_bench = int(prof.get("gold_benchmark", 360) or 360)
    high_ammo = gold >= max(240, gold_bench - 20)

    # 护城河：当前明牌池已有买得起的笔记继承彩蛋（82/1082/11082），或 W1~W5 2★和歌下有买得起的 #10151 预支金蛋时绝不建议洗掉
    if not is_pool_stale and any(
        is_note_egg_cfg_id(int(g.get("cfg_id", 0) or 0), state) and gold >= int(g.get("price", 0) or 0)
        for g in (scored_gashapon or [])
    ):
        return {
            "available": True,
            "recommend": False,
            "gain_ev": 0.0,
            "threshold": 999.0,
            "high_ammo": high_ammo,
            "gold_bench": gold_bench,
            "urgency": "",
            "reason": "当前池已有笔记继承彩蛋，直接买勿刷新",
            "short_text": "",
        }
    if (
        not is_pool_stale
        and has_waka_s2
        and week_no <= 5
        and any(
            normalize_gashapon_cfg_id(int(g.get("cfg_id", 0) or 0))[0] == 10151
            and gold >= int(g.get("price", 0) or 0)
            for g in (scored_gashapon or [])
        )
    ):
        return {
            "available": True,
            "recommend": False,
            "gain_ev": 0.0,
            "threshold": 999.0,
            "high_ammo": high_ammo,
            "gold_bench": gold_bench,
            "urgency": "",
            "reason": "当前池已有2★和歌必升级预支零花钱神蛋，直接买勿刷新",
            "short_text": "",
        }

    # 1. 计算点文班占卜刷新后的期望总 EV（基于实时 gasha_weights 与当前可用现金）
    bud_after_rf = max(0, gold - refresh_price)
    blind_rf = calc_sunday_blind_gasha_ev(
        bud_after_rf,
        state,
        None,
        gasha_discount=gasha_disc,
        _keep_gold_fn=keep_gold_ev,
        strategy=strategy,
        _gasha_profile=(prof if prof.get("stat_mult", 1.0) > 1.0 or prof.get("chain_probs") else None),
    )
    refresh_exp_tot = float(blind_rf.get("total_ev", keep_gold_ev(bud_after_rf)))
    if has_waka_s2:
        # 2★ 命定：刷新后首购必升超增强款（相对 50% 占星均值额外增幅约 +24% 机台 EV，封顶 +40 EV）
        blind_m_ev = float(blind_rf.get("machine_ev", 0.0))
        refresh_exp_tot += min(40.0, round(blind_m_ev * 0.24, 1))
    refresh_exp_tot = round(refresh_exp_tot, 1)

    # 2. 结合第 2/3/5 周发 1 次（上限保留 1 次）的溢出规律与 360 金满弹药权重标定使用门槛
    is_bliz_ch6_w5 = bool(
        week_no == 5 and is_blizzard_chapter(state) and int(state.get("chapter_cfg_id", 7) or 7) == 6
    )
    urgency = ""
    if is_final_single_weekend or week_no >= 7:
        thresh = 2.0
        urgency = "毕业末动"
    elif week_no == 2:
        thresh = 3.0 if high_ammo else 6.0
        urgency = "W3将补发·不用会溢出"
    elif week_no == 4:
        thresh = 3.0 if high_ammo else 6.0
        urgency = "W5将补发·不用会溢出"
    elif week_no == 6:
        thresh = 6.0 if high_ammo else 12.0
        urgency = "冲刺窗口"
    elif week_no == 3:
        thresh = 10.0 if high_ammo else 18.0
    else:  # W5
        if is_bliz_ch6_w5:
            # 雪原大师 ch6 W5 刷新券可完整保留至 W6（营舍 Lv9~10 gPPA=55%~70% + 雪灯祭/野上 R40~R42 连抽），仅极端收益差才在 W5 提前交掉
            thresh = 85.0 if high_ammo else 95.0
            urgency = "留至W6雪灯祭/满级营舍再刷更赚"
        else:
            thresh = 12.0 if high_ammo else 22.0
    if week_no in used_wks:
        thresh = max(thresh, 14.0)

    # 3. 若处于连抽旧池过期态（日志暂未吐新 3 颗），按现金/溢出给出软提醒（点刷新还会顺带同步明牌）
    if is_pool_stale:
        recommend_stale = (
            False
            if is_bliz_ch6_w5
            else bool(high_ammo or urgency in ("W3将补发·不用会溢出", "W5将补发·不用会溢出", "毕业末动"))
        )
        ammo_s = f"满弹药{gold}金(≥{gold_bench})" if high_ammo else f"余{gold}金"
        urg_s = f"·{urgency}" if urgency else ""
        s2_s = "·2★首购必超增强" if has_waka_s2 else ""
        txt = f"🔮 若当前池偏弱，可点和歌占卜刷新（{ammo_s}{urg_s}{s2_s}，刷新后自动同步精确三选一）"
        return {
            "available": True,
            "recommend": recommend_stale,
            "gain_ev": 0.0,
            "threshold": thresh,
            "high_ammo": high_ammo,
            "gold_bench": gold_bench,
            "urgency": urgency,
            "reason": txt,
            "short_text": f"🔮和歌占卜刷新可用({ammo_s}{urg_s})",
        }

    # 4. 明牌三选一：精确对比「不刷新买当前最优蛋/停手」vs「点和歌占卜刷新」
    is_wd_nogami_rf = (int(state.get("round_type", 2) or 2) == 1) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
    base_kg = float(keep_gold_ev(gold))
    cur_best_tot = base_kg
    best_cur_item = None
    for g in (scored_gashapon or []):
        p_g = int(g.get("price", 0) or 0)
        if gold < p_g:
            continue
        g_inst = int(g.get("instant_gold", 0) or 0)
        rem_g = gold - p_g + g_inst
        note_o = True if (is_note_egg_cfg_id(int(g.get("cfg_id", 0) or 0), state) or is_note_egg_exhausted(state)) else None
        kg_aft = float(keep_gold_ev(rem_g, note_egg_bought=note_o))
        ch_net = 0.0
        if prof.get("chain_probs") and rem_g > 0:
            ce, cc = _eval_gacha_chain_addon(
                rem_g,
                state,
                strategy,
                keep_gold_ev,
                prof,
                gasha_disc=gasha_disc,
                note_egg_bought=note_o,
                is_sunday=(not is_wd_nogami_rf),
            )
            cci = min(rem_g, int(round(cc)))
            if ce > 0.0 and cci > 0:
                kg_d = kg_aft - float(keep_gold_ev(max(0, rem_g - cci), note_egg_bought=note_o))
                ch_net = max(0.0, ce - kg_d)
        tot_g = float(g.get("ev", 0.0)) + ch_net + kg_aft
        if tot_g > cur_best_tot:
            cur_best_tot = tot_g
            best_cur_item = g

    gain_ev = round(refresh_exp_tot - cur_best_tot, 1)
    best_p = int((best_cur_item or {}).get("price", 0) or 0)
    is_weak_pool = (best_cur_item is None) or (best_p <= 80 and float((best_cur_item or {}).get("net_ev", 0.0)) < 38.0)
    recommend = bool(
        gain_ev >= thresh
        or ((not is_bliz_ch6_w5) and high_ammo and is_weak_pool and gain_ev >= max(0.0, thresh - 8.0))
    )

    ammo_s = f"满弹药{gold}金" if high_ammo else f"{gold}金"
    urg_s = f"·{urgency}" if urgency else ""
    s2_s = "·2★必升超增强" if has_waka_s2 else ""
    if recommend:
        reason = f"🔮 建议和歌(文班)占卜刷新（期望+{max(0.0, gain_ev):.0f} EV · {ammo_s}{urg_s}{s2_s}）"
        short_text = f"🔮建议和歌占卜刷新(+{max(0.0, gain_ev):.0f} EV{urg_s})"
    elif is_bliz_ch6_w5:
        reason = f"留至W6雪灯祭/满级营舍再刷更赚（当前刷新差值{gain_ev:+.0f} EV < {thresh:.0f}）"
        short_text = ""
    else:
        reason = f"当前池已够强，可保留和歌占卜刷新（刷新差值{gain_ev:+.0f} EV）"
        short_text = ""

    return {
        "available": True,
        "recommend": recommend,
        "gain_ev": gain_ev,
        "threshold": thresh,
        "high_ammo": high_ammo,
        "gold_bench": gold_bench,
        "urgency": urgency,
        "reason": reason,
        "short_text": short_text,
    }


def _calc_nogami_weekday_gasha_mult(state: dict) -> float:
    """非扭蛋流（如训练流带野上）在野上平日额外出行日时，按野上自身天赋/星级计算单颗属性蛋倍率。"""
    _, lineup_set, _, _has_hk, _role_scale, _ = _build_lineup_talent_readers(state)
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


def _build_weekend_action_candidates(state: dict, strategy: dict, ctx: dict, shop_ctx: dict) -> dict:
    """阶段 2/4：周末候选动作生成与单动估值（6号扭蛋、3号街机、8号打工、1号公园及周日拐点上下文）。"""
    ps = ctx["ps"]
    ps_cap = ctx["ps_cap"]
    gold = ctx["gold"]
    props = ctx["props"]
    prop_max = ctx["prop_max"]
    round_num = ctx["round_num"]
    sched_ctx = ctx["sched_ctx"]
    arch_work_bonus = ctx["arch_work_bonus"]
    arch_gasha_mult = ctx["arch_gasha_mult"]
    arch_mg_mult = ctx["arch_mg_mult"]
    arch_key_cand, _, _ = _fast_strategy_archetype(strategy)
    gasha_profile = calc_gacha_lineup_profile(state, strategy)
    mg_profile = calc_minigame_lineup_profile(state, strategy)
    week_no = ctx["week_no"]
    next_week_trains = ctx["next_week_trains"]
    is_final_single_weekend = ctx["is_final_single_weekend"]
    gold_keep_unit_ev = ctx["gold_keep_unit_ev"]
    keep_gold_ev = shop_ctx["keep_gold_ev"]
    v_ps_delta = shop_ctx["v_ps_delta"]
    w_mates = shop_ctx["w_mates"]
    sels = shop_ctx["sels"]
    gashapons = shop_ctx["gashapons"]
    minigames = shop_ctx["minigames"]
    rem_trains_now = shop_ctx["rem_trains_now"]
    plan_shop_investments = shop_ctx["plan_shop_investments"]
    plan_shop_potions = shop_ctx["plan_shop_potions"]

    # 2. 评估今日 6号建筑·扭蛋机 (#1~#3) 的精确动态 EV（按扣除金币机会成本后的净收益 net_ev 优选）
    # 单卡净 EV 的金币机会成本：与路线总分共用 keep_gold_ev 分段曲线的边际差（不再用固定 0.38/0.28 单价，避免与路线总分口径打架）
    def gold_opp_cost(price: int) -> float:
        if is_final_single_weekend or price <= 0:
            return 0.0
        g_now = max(float(gold), float(price))
        return round(keep_gold_ev(g_now) - keep_gold_ev(g_now - price), 1)

    scored_gashapon = []
    refreshed_s2_waka = bool(state.get("gasha_refreshed_in_session")) and bool(gasha_profile.get("has_waka_s2"))
    _, lineup_set_cand, _, _, _, _lv7_cand = _build_lineup_talent_readers(state)
    _WOYUN_LV_CAND = {1: 0.25, 2: 0.27, 3: 0.30, 4: 0.40, 5: 0.50, 6: 0.53, 7: 0.55}
    p_woyun_cand = _WOYUN_LV_CAND[_lv7_cand(1033)] if 1033 in lineup_set_cand else 0.0
    _GOLD_RAINBOW_BASE_IDS = {
        3, 16, 17, 18, 19, 20, 21, 52, 53, 54, 55, 56, 57,
        104, 105, 106, 113, 114, 115, 116, 117, 118, 1127, 10143, 10144,
    }
    _GOLD_RAINBOW_STATE_IDS = {24, 27, 60, 96, 98, 100, 107, 10151}
    for g in gashapons:
        cid = g["cfg_id"]
        vis_ovr = g.get("visual_override")
        g_trans_ids = g.get("trans_id_list")
        call_vis_ovr = (
            {**(vis_ovr if isinstance(vis_ovr, dict) else {}), "trans_id_list": list(g_trans_ids)}
            if g_trans_ids
            else vis_ovr
        )
        blz_base_id, eff_vis_ovr, is_unknown_cfg = _resolve_blizzard_gasha_effective_entry(
            cid, state, call_vis_ovr, trans_id_list=g_trans_ids
        )
        eff_cid_tier = blz_base_id if blz_base_id is not None else cid
        base_cid, upg_tier = _resolve_gasha_upgrade_tier(eff_cid_tier, eff_vis_ovr)
        price = g["price"]
        total_mates = g["mates"]
        g_meta_c = GASHAPON_CFG_NOTES.get(base_cid) or {}
        _, tier_ico_c, _ = _infer_blizzard_gasha_tier_bucket(
            price, state, base_cid=(None if is_unknown_cfg else base_cid), g_meta=g_meta_c
        )
        g_ev, short_tag, g_ps = calc_gashapon_dynamic_ev(
            cid,
            price,
            total_mates,
            state,
            strategy=strategy,
            visual_override=call_vis_ovr,
        )
        g_cap_after = ps_cap + (0 if is_unknown_cfg else _resolve_gasha_extra_ps_cap(base_cid, upg_tier, eff_vis_ovr))
        g_inst_gold = 0 if is_unknown_cfg else calc_gasha_instant_gold(
            cid,
            state,
            strategy,
            gasha_profile=gasha_profile,
            visual_override=call_vis_ovr,
        )
        daily_ps_c = 0 if is_unknown_cfg else (int(g_meta_c.get("daily_ps", 0) or 0) + (5 if (base_cid == 23 and upg_tier >= 2) else 0))
        g_regen_bonus = int(round(daily_ps_c * 1.5)) if (not is_unknown_cfg and base_cid in (22, 23, 24) and next_week_trains > 0) else 0
        # calc_gashapon_dynamic_ev 内部已统一采用全引擎凹势函数 calc_stamina_potential_delta，
        # 彻底消除外层 0.90 反扣导致 #22~24 多扣 -22 EV 与 #1119~1124 扣体蛋漏转/截断翻正
        is_super_imm_97 = (upg_tier >= 2 and base_cid in (97, 98)) or bool(isinstance(eff_vis_ovr, dict) and eff_vis_ovr.get("immediate"))
        if not is_unknown_cfg and next_week_trains == 0 and (
            base_cid in (99, 100, 28, 29, 30, 31, 32, 33, 58, 59, 60, 95, 96, 10151)
            or (base_cid in (97, 98) and not is_super_imm_97)
        ):
            # 毕业前最后周末(R48/雪原普通R42)：5天后生效的延迟满足(97/98，超增强立即生效除外)、金币蛋与后续训练乘区类扭蛋仅剩当场队友加点价值
            g_ev = round(6.0 + total_mates * 11.0, 1)
            if base_cid in (58, 59, 60, 96, 10151):
                g_inst_gold = 0
        # 雪原扭蛋流状态/体力/零钱蛋（upg_tier == 0）补齐和歌/卧云真实升阶期望（绝不叠千圣/先斗属性倍率，老剧本 ch5 零漂移）
        is_sure_success_vis = bool(isinstance(eff_vis_ovr, dict) and eff_vis_ovr.get("sure_success_days"))
        is_pure_state_egg_all = base_cid in (25, 26, 27, 28, 29, 30, 31, 32, 33, 95, 96, 97, 98, 99, 100, 10151)
        is_upgradable_state_egg = is_pure_state_egg_all or (base_cid in (22, 23, 24, 58, 59, 60, 107))
        if (
            is_blizzard_chapter(state)
            and arch_key_cand == "gacha"
            and not is_unknown_cfg
            and not is_sure_success_vis
            and upg_tier == 0
            and next_week_trains > 0
            and is_upgradable_state_egg
            and (bool(gasha_profile.get("has_waka")) or p_woyun_cand > 0.0)
        ):
            orig_p_st = int(g_meta_c.get("orig_price", price) or price)
            is_gr_st = (orig_p_st >= 95) or (base_cid in _GOLD_RAINBOW_STATE_IDS)
            if refreshed_s2_waka:
                p_st_t1, p_st_t2 = 0.0, 1.0
            elif gasha_profile.get("has_waka_s2") and is_gr_st:
                p_st_t1, p_st_t2 = 0.65, 0.35
            elif gasha_profile.get("has_waka"):
                p_st_t2 = 0.15
                p_no_up = 0.50 * (1.0 - p_woyun_cand)
                p_st_t1 = max(0.0, 1.0 - p_no_up - p_st_t2)
            else:
                p_st_t1, p_st_t2 = p_woyun_cand, 0.0
            if (p_st_t1 + p_st_t2) > 0.0:
                ovr_st_base = dict(call_vis_ovr) if isinstance(call_vis_ovr, dict) else {}
                ev_st_t1 = (
                    calc_gashapon_dynamic_ev(
                        cid, price, total_mates, state, strategy=strategy,
                        visual_override={**ovr_st_base, "upgrade_tier": 1},
                    )[0]
                    if p_st_t1 > 0.0
                    else g_ev
                )
                ev_st_t2 = (
                    calc_gashapon_dynamic_ev(
                        cid, price, total_mates, state, strategy=strategy,
                        visual_override={**ovr_st_base, "upgrade_tier": 2},
                    )[0]
                    if p_st_t2 > 0.0
                    else g_ev
                )
                g_ev = round(
                    g_ev + p_st_t1 * max(0.0, ev_st_t1 - g_ev) + p_st_t2 * max(0.0, ev_st_t2 - g_ev),
                    1,
                )
                # #10151 已在 calc_gasha_instant_gold 内部计入和歌/卧云金币期望，仅对其余状态蛋（如 #58~60/#96 超增强立得金）补升阶金币期望
                if base_cid != 10151:
                    ig_st_t1 = (
                        calc_gasha_instant_gold(
                            cid, state, strategy, gasha_profile=gasha_profile,
                            visual_override={**ovr_st_base, "upgrade_tier": 1},
                        )
                        if p_st_t1 > 0.0
                        else g_inst_gold
                    )
                    ig_st_t2 = (
                        calc_gasha_instant_gold(
                            cid, state, strategy, gasha_profile=gasha_profile,
                            visual_override={**ovr_st_base, "upgrade_tier": 2},
                        )
                        if p_st_t2 > 0.0
                        else g_inst_gold
                    )
                    g_inst_gold = int(
                        round(
                            g_inst_gold
                            + p_st_t1 * max(0, ig_st_t1 - g_inst_gold)
                            + p_st_t2 * max(0, ig_st_t2 - g_inst_gold)
                        )
                    )
        # 流派感知微调：#82 笔记彩蛋、纯体力势能蛋 (#107/#22~24，保护全引擎 ΔV_ps Telescoping 守恒)、
        # 周六补助蛋 (#58~60，严禁被商店流 0.85 误杀)、0~20 金特惠神蛋与雪原未收录未知卡不乘流派倍率；
        # 扭蛋流非状态属性蛋切用物理建模倍率；若 cid 已是增强/超增强明牌 (upg_tier>=1)，去除重复的「升级概率」避免双计！
        if (
            not is_unknown_cfg
            and not is_sure_success_vis
            and base_cid not in (82, 107, 22, 23, 24, 58, 59, 60)
            and price > 20
            and next_week_trains > 0
            and g_ev > 0
        ):
            is_pure_state_egg = is_pure_state_egg_all
            orig_p_c = int(g_meta_c.get("orig_price", price) or price)
            is_gr_tier = (orig_p_c >= 95) or (base_cid in _GOLD_RAINBOW_BASE_IDS)
            if arch_key_cand == "gacha":
                if not is_pure_state_egg:
                    if upg_tier >= 2:
                        # 已明牌超增强：使用精准增强倍率（含千圣+15%/卧云2★+10% × 先斗独立乘区），不重复叠随机升阶概率
                        eff_m_g = float(gasha_profile.get("enh_stat_mult", gasha_profile.get("stat_mult_no_upgrade_chance", 1.0)))
                    elif upg_tier == 1:
                        # 已明牌增强：精准吃千圣+15%/卧云2★+10% × 先斗独立乘区，外加和歌升至超增强残差（2★刷新后/金彩必升超增强）
                        enh_m = float(gasha_profile.get("enh_stat_mult", gasha_profile.get("stat_mult_no_upgrade_chance", 1.0)))
                        waka_step_s = float(gasha_profile.get("base_flat", 1.0)) * float(gasha_profile.get("sendo_crit_mult", 1.0))
                        if refreshed_s2_waka or (gasha_profile.get("has_waka_s2") and is_gr_tier):
                            waka_res = 0.24 * waka_step_s
                        elif gasha_profile.get("has_waka_s2"):
                            waka_res = 0.16 * waka_step_s
                        elif gasha_profile.get("has_waka"):
                            waka_res = 0.12 * waka_step_s
                        else:
                            waka_res = 0.0
                        eff_m_g = min(3.80, enh_m + waka_res)
                    else:
                        if gasha_profile.get("has_waka_s2") and is_gr_tier:
                            # 2★ 和歌命定：买普通金/彩蛋 100% 必升阶（含激活千圣+15%/卧云2★+10%）
                            eff_m_g = float(gasha_profile.get("waka_gold_rainbow_mult", gasha_profile.get("stat_mult", 1.0)))
                        elif gasha_profile.get("has_waka_s2"):
                            # 2★ 和歌对普通蓝/紫蛋维持真实 50% 占星升级率，不套用 85% 全池均值虚抬普通蓝/紫蛋
                            eff_m_g = float(gasha_profile.get("waka_low_tier_mult", gasha_profile.get("stat_mult", 1.0)))
                        else:
                            eff_m_g = float(gasha_profile.get("stat_mult", 1.0))
                        if refreshed_s2_waka:
                            enh_m_rf = float(gasha_profile.get("enh_stat_mult", eff_m_g))
                            eff_m_g = min(3.85, max(eff_m_g, enh_m_rf * 1.25))
                    # 升级包 (#40..57 / #1119..1124)：实机 12_10 实锤扭蛋倍率同步放大训练等级跳跃（Lv+2 在 1.54× 跳 Lv1->Lv4），
                    # 但严格受 Lv5 封顶约束（同名已高/满级不再二次虚抬 fac_ev），属性部分正常乘 eff_m_g！
                    foc_idx_c = int((eff_vis_ovr or {}).get("foc_idx") or g_meta_c.get("foc_idx") or 0)
                    foc_up_c = int((eff_vis_ovr or {}).get("foc_up") or g_meta_c.get("foc_up") or 0)
                    if foc_idx_c > 0 and foc_up_c > 0:
                        eff_flvs = _resolve_effective_focus_levels(state)
                        cur_lv_c = int(eff_flvs.get(foc_idx_c, 1))
                        is_blz_gacha_fac = is_blizzard_chapter(state)
                        fac_plain_raw = float(
                            calc_shop_facility_book_p5_ev(
                                0, state, strategy, lv_gain_override=foc_up_c, train_idx_override=foc_idx_c
                            ).get("ev", 0.0)
                        )
                        if is_blz_gacha_fac:
                            # Issue #36 实盘校准：雪原扭蛋流全设施终局停 Lv1~2，与 calc_gashapon_dynamic_ev 严格同口径按 0.20× 折算，
                            # 不再用扭蛋倍率把等级跳跃放大到 Lv5 虚抬升级包，确保同价纯属性蛋稳压升级包（老剧本 ch5 严守零漂移）
                            fac_plain = round(fac_plain_raw * 0.20, 1)
                            fac_boost = fac_plain
                        else:
                            fac_plain = fac_plain_raw
                            lv_mult_eff = float(
                                gasha_profile.get("enh_stat_mult", eff_m_g)
                                if upg_tier >= 1
                                else gasha_profile.get("stat_mult_no_upgrade_chance", eff_m_g)
                            )
                            boosted_lv_up = min(max(0, 5 - cur_lv_c), max(foc_up_c, int(math.floor(foc_up_c * lv_mult_eff))))
                            fac_boost = float(
                                calc_shop_facility_book_p5_ev(
                                    0, state, strategy, lv_gain_override=boosted_lv_up, train_idx_override=foc_idx_c
                                ).get("ev", 0.0)
                            ) if boosted_lv_up > 0 else 0.0
                        non_fac_part = g_ev - fac_plain
                        scaled_non_fac = (non_fac_part * eff_m_g) if non_fac_part > 0.0 else non_fac_part
                        g_ev = round(scaled_non_fac + fac_boost, 1)
                    else:
                        g_ev = round(g_ev * eff_m_g, 1)
            elif ctx.get("is_weekday_outing"):
                nogami_m = _calc_nogami_weekday_gasha_mult(state)
                if not is_pure_state_egg and nogami_m > 1.0:
                    if upg_tier >= 1:
                        nogami_m = max(1.0, nogami_m - 0.25)
                    g_ev = round(g_ev * nogami_m, 1)
                elif arch_gasha_mult != 1.0:
                    g_ev = round(g_ev * arch_gasha_mult, 1)
            elif arch_gasha_mult != 1.0:
                g_ev = round(g_ev * arch_gasha_mult, 1)
        if is_final_single_weekend:
            net_g_ev = round(g_ev, 1)
        elif g_inst_gold > 0:
            g_base_now = max(float(gold), float(price))
            gold_delta_ev = keep_gold_ev(g_base_now - price + g_inst_gold) - keep_gold_ev(g_base_now)
            net_g_ev = round(g_ev + gold_delta_ev, 1)
        else:
            net_g_ev = round(g_ev - gold_opp_cost(price), 1)
        mate_s = f"·👥{total_mates}" if total_mates > 0 else ""
        scored_gashapon.append({
            "idx": g["idx"],
            "cfg_id": cid,
            "base_cfg_id": base_cid,
            "upgrade_tier": upg_tier,
            "is_unknown_cfg": bool(is_unknown_cfg),
            "tier_ico": tier_ico_c,
            "price": price,
            "score": g_ev,
            "ev": g_ev,
            "net_ev": net_g_ev,
            "ps_gain": g_ps,
            "ps_cap_after": g_cap_after,
            "instant_gold": g_inst_gold,
            "regen_ps_bonus": g_regen_bonus,
            "mates": total_mates,
            "short_tag": short_tag,
            "short": f"【{short_tag}】{mate_s}({price}金 EV:{g_ev:.0f}·净{net_g_ev:.0f})",
            "desc": f"【{short_tag}{mate_s}】({price}金)",
        })
    scored_gashapon.sort(key=lambda x: (0 if x.get("is_unknown_cfg") else 1, x["net_ev"], x["ev"]), reverse=True)
    afford_gashas = [x for x in scored_gashapon if gold >= x["price"]]
    best_gasha = afford_gashas[0] if afford_gashas else (scored_gashapon[0] if scored_gashapon else None)
    gasha_cost = best_gasha["price"] if best_gasha else 60
    gasha_today_str = f"🎰扭蛋{best_gasha['desc']}" if best_gasha else "🎰扭蛋机"
    best_gasha_w_gain = _estimate_gasha_whistle_gain(int(best_gasha["cfg_id"]), state) if best_gasha else 0

    # 3. 评估今日 3号建筑·街机小游戏 (#1~#3) 的精确动态 EV（按净收益 net_ev 排序，确保 60金+1队友 优于 80金无队友）
    # ⚠️ 实机 UI 排布终极铁律（2026-11-16 ~ 2026-12-03 五组实机闭环验证，详见 sort_minigames_for_ui）：
    #    客户端 mini_game_choose_view.lua 直接调用原生 Lua table.sort 仅按价格/难度单一档位升序（无二级平手键），
    #    [H1, H2, L] / [H, L1, L2] 会因首步 a[1]↔a[3] 交换翻转平手项顺序，其余组合保持原序（构成 3≺12≺36≺3 非传递环）。
    mg_ui_order = sort_minigames_for_ui(minigames)
    mg_idx_to_ui_slot = {int(m["idx"]): slot_i for slot_i, m in enumerate(mg_ui_order, 1)}
    scored_minigame = []
    for mg in minigames:
        gid = mg["game_id"]
        price = mg["price"]
        total_mates = mg["mates"]
        ui_slot = mg_idx_to_ui_slot.get(int(mg["idx"]), int(mg["idx"]))
        mg_ev, mg_name, disc_tag = calc_minigame_dynamic_ev(
            gid, price, total_mates, state, strategy, _mg_profile=(mg_profile if arch_key_cand == "minigame" else None)
        )
        # 小游戏流已在 calc_minigame_dynamic_ev 内部精确接入物理乘区，移除旧粗暴外层 arch_mg_mult=1.15 重复乘
        if arch_key_cand != "minigame" and arch_mg_mult != 1.0 and next_week_trains > 0:
            mg_ev = round(mg_ev * arch_mg_mult, 1)
        net_mg_ev = round(mg_ev - gold_opp_cost(price), 1)
        mate_s = f"·👥{total_mates}" if total_mates > 0 else ""
        scored_minigame.append({
            "idx": mg["idx"],
            "ui_slot": ui_slot,
            "game_id": gid,
            "price": price,
            "mates": total_mates,
            "score": mg_ev,
            "ev": mg_ev,
            "net_ev": net_mg_ev,
            "short_tag": mg_name,
            "short": f"【{mg_name}】{mate_s}({disc_tag} EV:{mg_ev:.0f}·净{net_mg_ev:.0f})",
            "desc": f"【{mg_name}{mate_s}】({disc_tag})",
        })
    scored_minigame.sort(key=lambda x: (x["net_ev"], x["ev"]), reverse=True)
    afford_mgs = [x for x in scored_minigame if gold >= x["price"]]
    best_mg = afford_mgs[0] if afford_mgs else (scored_minigame[0] if scored_minigame else None)
    is_bliz_cand = is_blizzard_chapter(state)
    gasha_disc_active = (sels.get(17, {}).get("status", 1) == 2)
    mg_disc_active = (
        (sels.get(106, {}).get("status", 1) == 2)
        if is_bliz_cand
        else (sels.get(6, {}).get("status", 1) == 2)
    )
    mg_spec_active = (
        (sels.get(106, {}).get("status", 1) == 3)
        if is_bliz_cand
        else (sels.get(6, {}).get("status", 1) == 3)
    )
    out_spec_active = (
        (sels.get(102, {}).get("status", 1) == 3)
        if is_bliz_cand
        else (sels.get(13, {}).get("status", 1) == 3)
    )

    gasha_disc_tag = "🏷️5折" if (gasha_disc_active and any(g["price"] in (30, 40, 50) for g in gashapons)) else "🏷️特价"
    mg_disc_tag = "🏷️5折" if (mg_disc_active and any(m["price"] in (30, 40, 50) for m in minigames)) else "🏷️特价"

    if gasha_disc_active and best_gasha:
        gasha_today_str = f"🎰扭蛋{gasha_disc_tag}{best_gasha['desc']}"
    mg_cost = best_mg["price"] if best_mg else 60
    mg_prefix = "🎮街机🔥特级" if mg_spec_active else (f"🎮街机{mg_disc_tag}" if mg_disc_active else "🎮街机")
    mg_today_str = f"{mg_prefix}{best_mg['desc']}" if best_mg else "🎮街机"

    # 独立计算周日保留的街机特级机台 (status=3)：
    # 1) 不受周六现钱不足过滤（如周六仅 90 金打完重打工后周日买得起 150 金特级台）；
    # 2) 严格以 mates=0 计价，不把周六作废的街机驻留队友混入周日！
    sun_spec_mg = None
    if mg_spec_active and minigames:
        spec_raw = next((m for m in minigames if int(m.get("game_id", 0)) == 4), None)
        if spec_raw is None:
            spec_raw = max(minigames, key=lambda m: int(m.get("price", 0)))
        sp_gid = int(spec_raw["game_id"])
        sp_price = int(spec_raw["price"])
        sp_ev, sp_name, sp_disc = calc_minigame_dynamic_ev(
            sp_gid, sp_price, 0, state, strategy, _mg_profile=(mg_profile if arch_key_cand == "minigame" else None)
        )
        if arch_key_cand != "minigame" and arch_mg_mult != 1.0 and next_week_trains > 0:
            sp_ev = round(sp_ev * arch_mg_mult, 1)
        sun_spec_mg = {
            "game_id": sp_gid,
            "price": sp_price,
            "ev": sp_ev,
            "label": f"🎮街机🔥特级【{sp_name}】({sp_disc})",
        }

    # 4. 评估打工 (ch5: 8号 / 雪原: 10号 104/105，底薪优先读实时 work_base_salaries) 与休养/散心 (ch5: 1号 / 雪原: 9号 102轻休+40体 / 103大休+90体)
    has_work_penalty_447 = 447 in (state.get("active_states") or set())
    if is_bliz_cand:
        w_sals = state.get("work_base_salaries") or {}
        def_wl_sal = int(BLIZZARD_WEEKEND_OPTIONS[(10, 104)]["default_base_salary"])
        def_wh_sal = int(BLIZZARD_WEEKEND_OPTIONS[(10, 105)]["default_base_salary"])
        _wl_raw = w_sals.get(104)
        _wh_raw = w_sals.get(105)
        _wl_src = (
            _wl_raw
            if isinstance(_wl_raw, dict)
            else ({"base_gold": int(_wl_raw)} if isinstance(_wl_raw, (int, float)) else (sels.get(104) or {}))
        )
        _wh_src = (
            _wh_raw
            if isinstance(_wh_raw, dict)
            else ({"base_gold": int(_wh_raw)} if isinstance(_wh_raw, (int, float)) else (sels.get(105) or {}))
        )
        _wl_stat_src = sels.get(104) or {}
        _wh_stat_src = sels.get(105) or {}
        work_light = {
            "sel_id": 104,
            "ps_cost": int(_wl_src.get("ps_cost", 0) or 0),
            "base_gold": (
                int(_wl_src["base_gold"])
                if _wl_src.get("base_gold") is not None
                else (max(0, def_wl_sal - 60) if has_work_penalty_447 else def_wl_sal)
            ),
            "tips_gold": int(_wl_src.get("tips_gold", 20) or 20),
            "status": int(_wl_stat_src.get("status", 1) or 1),
        }
        work_heavy = {
            "sel_id": 105,
            "ps_cost": int(_wh_src.get("ps_cost", -25) or -25),
            "base_gold": (
                int(_wh_src["base_gold"])
                if _wh_src.get("base_gold") is not None
                else (max(0, def_wh_sal - 60) if has_work_penalty_447 else def_wh_sal)
            ),
            "tips_gold": int(_wh_src.get("tips_gold", 30) or 30),
            "status": int(_wh_stat_src.get("status", 1) or 1),
        }
        wl_urgent = (work_light.get("status", 1) == 4)
        wh_urgent = (work_heavy.get("status", 1) == 4)
        # 2026-12-24 实机双日志铁证（11/11 点击结算零反例）：雪原严禁回退读老东部幽灵键 14/19/20/13/6/1/2/3/5，
        # 只读雪原原生键 102/103/104/105（商业街扭蛋共用 17），防止无人休养被误算成 👥1/+110体！
        wl_mates = int(w_mates.get(104, 0) or 0)
        wh_mates = int(w_mates.get(105, 0) or 0)
        out_mates = int(w_mates.get(102, 0) or 0)
        rest_mates = int(w_mates.get(103, 0) or 0)
    else:
        work_light = sels.get(19) or sels.get(3) or {
            "sel_id": 19,
            "ps_cost": 0,
            "base_gold": 0 if has_work_penalty_447 else 60,
            "tips_gold": 20,
            "total_gold": 20 if has_work_penalty_447 else 80,
            "status": 1,
        }
        work_heavy = sels.get(20) or sels.get(5) or {
            "sel_id": 20,
            "ps_cost": -25,
            "base_gold": 50 if has_work_penalty_447 else 110,
            "tips_gold": 30,
            "total_gold": 80 if has_work_penalty_447 else 140,
            "status": 1,
        }
        wl_urgent = (work_light.get("status", 1) == 4)
        wh_urgent = (work_heavy.get("status", 1) == 4)
        wl_mates = w_mates.get(19, 0) + w_mates.get(3, 0)
        wh_mates = w_mates.get(20, 0) + w_mates.get(5, 0)
        out_mates = w_mates.get(13, 0) + w_mates.get(1, 0)
        rest_mates = w_mates.get(14, 0) + w_mates.get(2, 0)

    # 2026-12-13 实机铁证：挂上 state:447 (#10151 预支零花钱) 后，服务端会直接下发轻打工 base_gold=0、Lv1重打工 base_gold=50；
    # 严禁再用 `base_gold or 60` 把合法的 0 误判成缺失回退成 60！
    raw_wl_bg = work_light.get("base_gold")
    if raw_wl_bg is not None:
        wl_base = max(0, int(raw_wl_bg))
    elif work_light.get("total_gold") is not None:
        wl_base = max(0, int(work_light["total_gold"]) - int(work_light.get("tips_gold", 20) or 20))
    else:
        wl_base = 0 if has_work_penalty_447 else 60

    raw_wh_bg = work_heavy.get("base_gold")
    if raw_wh_bg is not None:
        wh_base = max(0, int(raw_wh_bg))
    elif work_heavy.get("total_gold") is not None:
        wh_base = max(0, int(work_heavy["total_gold"]) - int(work_heavy.get("tips_gold", 30) or 30))
    else:
        wh_base = 50 if has_work_penalty_447 else 110
    wl_tips = int(work_light.get("tips_gold", 20) or 20)
    wh_tips = int(work_heavy.get("tips_gold", 30) or 30)
    # 实机日志核销 (edu_weekend_activity_data.work_effect)：急招(status==4)时小费同样同步翻倍(30->60，实收 220+60=280 金)，
    # 而客户端预估字段 tips_gold 仍报未翻倍基数 (20/30)，故急招有效分支按 2 倍小费计价。
    wl_tips_urg = wl_tips * 2 if (wl_urgent and wl_tips <= 25) else wl_tips
    wh_tips_urg = wh_tips * 2 if (wh_urgent and wh_tips <= 40) else wh_tips

    # 当日保底到手金币 = 面板基础工资(急招已翻倍) + 驻留队友每人固定 +10 金；随机小费与急招暴富期权计入直接 EV
    # 注意：打工驻留队友的 +10 金已计入 wl_today_gold/wh_today_gold，额外仅触发队友自身默契提升(sub_type=29, 约+4.0 EV/人)
    mate_10_pairs = [
        calc_stat_gain_ev(k, 10, props, prop_max, strategy, round_num, True, rem_trains_now)
        for k in range(101, 107)
    ]
    mate_10_ev_stat = sum(p[0] for p in mate_10_pairs) / 6.0
    mate_10_real = sum(p[1] for p in mate_10_pairs) / 6.0
    mate_stat_10_ev = round(mate_10_ev_stat + 1.0, 1)
    wl_today_gold = wl_base + wl_mates * 10
    wh_today_gold = wh_base + wh_mates * 10
    wl_tip_ev = round(wl_tips_urg * 0.6 * gold_keep_unit_ev + (8.0 if (wl_urgent and next_week_trains > 0) else 0.0), 1)
    wh_tip_ev = round(wh_tips_urg * 0.6 * gold_keep_unit_ev + (12.0 if (wh_urgent and next_week_trains > 0) else 0.0), 1)

    work_arch_add = arch_work_bonus if next_week_trains > 0 else 0.0
    wl_ev_direct = round(wl_mates * 4.0 + (0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev + work_arch_add, 1)

    active_regen_daily_wk, active_regen_rem_wk = _get_active_nightly_ps_regen(state)
    active_regen_tonight = active_regen_daily_wk if (active_regen_daily_wk > 0 and active_regen_rem_wk >= 1) else 0
    base_regen_ps_bonus = (
        min(40, int(round(active_regen_daily_wk * min(1.5, max(0.0, active_regen_rem_wk - 0.5)))))
        if (active_regen_daily_wk > 0 and active_regen_rem_wk >= 1 and next_week_trains > 0)
        else 0
    )

    def _calc_wh_dir_ev(
        mates_cnt: int,
        is_urg: bool,
        extra_w_gain: int = 0,
        start_ps: int = ps,
        cap_override: Optional[int] = None,
        nightly_regen: Optional[int] = None,
    ) -> float:
        eff_regen = active_regen_tonight if nightly_regen is None else max(0, int(nightly_regen))
        eff_cap_wh = max(ps_cap, int(cap_override or ps_cap), int(start_ps))
        after_wh_ps = min(eff_cap_wh, max(0, start_ps - 25) + eff_regen)
        ps_ev_d = 0.0 if next_week_trains == 0 else v_ps_delta(start_ps, after_wh_ps, extra_w_gain=extra_w_gain, cap_override=cap_override)
        eff_tips = wh_tips_urg if is_urg else wh_tips
        t_ev = round(eff_tips * 0.6 * gold_keep_unit_ev + (12.0 if (is_urg and next_week_trains > 0) else 0.0), 1)
        return round(mates_cnt * 4.0 + (0.0 if next_week_trains == 0 else 4.5) + t_ev + work_arch_add + ps_ev_d, 1)

    wh_ev_direct = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=0, start_ps=ps)

    wl_short = f"💼{'🔥急招' if wl_urgent else ''}轻打工(+{wl_today_gold}金" + (f"·👥{wl_mates})" if wl_mates else ")")
    wh_short = f"🔨{'🔥急招' if wh_urgent else ''}重打工(-25体+{wh_today_gold}金" + (f"·👥{wh_mates})" if wh_mates else ")")
    # 扭蛋流带野上且前期尚未拿到零用钱蛋、资金偏紧时，周末打工标注「留钱给野上」提示攒弹药目的
    if (
        arch_key_cand == "gacha"
        and (not ctx.get("is_weekday_outing"))
        and (not is_final_single_weekend)
        and week_no <= 4
        and bool(gasha_profile.get("has_nogami"))
        and _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False) < 40.0
        and gold < 300
    ):
        wl_short = f"{wl_short}·留钱给野上"
        wh_short = f"{wh_short}·留钱给野上"

    # 周六未打工时，急招状态保留到周日；周六已打工时，周日急招已消耗恢复 1 倍基础工资（且不再享有急招暴富期权）
    sun_wl_keep_gold = wl_base
    sun_wh_keep_gold = wh_base
    sun_wl_keep_short = f"💼{'🔥急招' if wl_urgent else ''}轻打工(+{sun_wl_keep_gold}金)"
    sun_wh_keep_short = f"🔨{'🔥急招' if wh_urgent else ''}重打工(-25体+{sun_wh_keep_gold}金)"
    sun_wl_keep_ev = round((0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev + work_arch_add, 1)
    wl_tip_ev_no_urg = round(wl_tips * 0.6 * gold_keep_unit_ev, 1)
    sun_wl_after_work_ev = round((0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev_no_urg + work_arch_add, 1)
    if wl_urgent:
        if has_work_penalty_447:
            sun_wl_after_work_gold = max(0, (wl_base + 60) // 2 - 60) if wl_base > 0 else 0
        else:
            sun_wl_after_work_gold = wl_base // 2
    else:
        sun_wl_after_work_gold = wl_base
    if wh_urgent:
        if has_work_penalty_447:
            sun_wh_after_work_gold = max(0, (wh_base + 60) // 2 - 60) if wh_base > 0 else 0
        else:
            sun_wh_after_work_gold = wh_base // 2
    else:
        sun_wh_after_work_gold = wh_base
    # 实机 3 局全量日志实锤：第 1 周商店 (store_id=8) 贯穿 R01~R09（跨过第 1 周周末，至 R10 周三集训才首刷）；
    # 第 2~6 周商店 (store_id=9..13) 才在下周一 (R15/22/29/36/43) 刷新！
    # 因此第 1 周周日打工拿到钱后，下周一 (R08 比赛前/后) 仍可原价买光本周商店里的全器材熟练度与药水！
    store_persists_after_sun = (week_no == 1 and not is_final_single_weekend)

    bliz_deer_opt = BLIZZARD_WEEKEND_OPTIONS[(9, 102)]
    park_big_rest_ps = int(BLIZZARD_WEEKEND_OPTIONS[(9, 103)]["ps_gain"]) if is_bliz_cand else 70
    park_light_rest_ps = int(bliz_deer_opt["ps_gain"]) if is_bliz_cand else 30
    out_gold_gain = int(bliz_deer_opt.get("gold_avg", 40) or 40) if is_bliz_cand else 0
    rest_est_gain = park_big_rest_ps + rest_mates * 20
    rest_short = (
        f"⛺湖边大休(+{rest_est_gain}体" + (f"·👥{rest_mates})" if rest_mates else ")")
        if is_bliz_cand
        else (f"🧺外出野餐(+{rest_est_gain}体" + (f"·👥{rest_mates})" if rest_mates else ")"))
    )
    if is_bliz_cand:
        # 实机实锤：雪原 (9, 102) 前往后山鹿道 = 精力+40 + 20~60零用钱（期望+40金，0基础属性）
        out_base_stat_ev = 0.0
        out_short = (
            f"🦌后山鹿道(+{park_light_rest_ps}体+20~60金"
            + (f"·👥{out_mates})" if out_mates else ")")
        )
        sun_out_no_mate_short = f"🦌后山鹿道(+{park_light_rest_ps}体+20~60金)"
    else:
        out_mult = 2 if out_spec_active else 1
        out_base_raw = 20 * out_mult
        out_base_pairs = [
            calc_stat_gain_ev(k, out_base_raw, props, prop_max, strategy, round_num, True, rem_trains_now)
            for k in range(101, 107)
        ]
        out_base_ev_avg = sum(p[0] for p in out_base_pairs) / 6.0
        out_base_real_avg = sum(p[1] for p in out_base_pairs) / 6.0
        out_base_stat_ev = round(out_base_ev_avg, 1)
        out_mate_raw = out_mates * 10
        out_raw_total = out_base_raw + out_mate_raw
        out_real_total = int(round(out_base_real_avg + out_mates * mate_10_real))
        out_stat_str = f"+{out_base_raw}+{out_mate_raw}属" if out_mates > 0 else f"+{out_base_raw}属"
        if out_real_total < out_raw_total:
            out_stat_str += f"·实+{out_real_total}"
        out_short = (
            f"🚣{'🔥划船特活' if out_spec_active else '公园划船'}(+30体{out_stat_str}"
            + (f"·👥{out_mates})" if out_mates else ")")
        )
        out_no_mate_real = int(round(out_base_real_avg))
        out_no_mate_stat_str = f"+{out_base_raw}属" + (f"·实+{out_no_mate_real}" if out_no_mate_real < out_base_raw else "")
        sun_out_no_mate_short = f"🚣{'🔥划船特活' if out_spec_active else '公园划船'}(+30体{out_no_mate_stat_str})"
    # 仅当体力真正低于下周安全底线 safe_ps_floor 时才将外出野餐纳入备选，杜绝中高体力(如70~100体)纯回体空过
    rest_check_ps = sched_ctx["safe_ps_floor"]
    # 外出野餐的驻留队友 +20体/人 已计入 rest_est_gain (70 + 20 * rest_mates)，不再重复加 +10~14 属性分；且周末纯回体亏损发育/生钱行动轮次
    rest_mate_bond_ev = 2.5 if week_no <= 4 else 0.0
    # 机会成本已自然体现在「未执行扭蛋/街机就没拿到其 EV」的直接对比中，不再额外重复倒扣 -14.0
    weekend_rest_opp_pen = 0.0

    _piv_cache: dict[tuple, dict] = {}

    def _build_sunday_pivot_ctx(
        sun_morning_gold: int,
        base_w_gain: int = 0,
        sun_work_gold: Optional[int] = None,
        gasha_disc: bool = False,
        work_consumed: bool = False,
        ps_sun_start: Optional[int] = None,
        cap_after_sat: Optional[int] = None,
        inv_already_bought: bool = False,
        pot_already_bought: bool = False,
        regen_ps_bonus: int = 0,
        exclude_item_counts: Optional[dict[int, int]] = None,
        note_egg_bought: Optional[bool] = None,
        ps_sun_dist: Optional[dict[int, float]] = None,
    ) -> dict:
        """
        构造周日明牌期权上下文（统一联合规划 inv + pot，彻底消除外层 `_def` 覆写抹掉商店投资与轻打工漏买药）：
        - 各扭蛋档位余钱 (全部 4 档) 联合评估 inv_rem + pot_rem，互不覆写；
        - 轻打工托底与急招重打工托底均严格感知 pot_already_bought、regen_ps_bonus 与 note_egg_bought；
        - 若传入含多个离散点的 ps_sun_dist（买到 50% 赌狗药），按真实分布逐点求期望 ∑ pr * f(p_k)，彻底消除 Jensen 上偏；
        - 若上层路线已先买完商店投资/药水，绝不重复计入。
        """
        if ps_sun_dist and len(ps_sun_dist) > 1:
            tot_pr = sum(max(0.0, float(pr)) for pr in ps_sun_dist.values())
            if tot_pr > 0.0:
                exp_sun_ev = 0.0
                agg_after: dict[int, list[float]] = {}
                rep_inv = {"str": "", "cost": 0, "ev": 0.0, "net_ev": 0.0, "w_gain": 0, "items": []}
                best_pr = -1.0
                for p_k, pr_raw in ps_sun_dist.items():
                    pr = max(0.0, float(pr_raw)) / tot_pr
                    if pr <= 0.0:
                        continue
                    sub_ctx = _build_sunday_pivot_ctx(
                        sun_morning_gold,
                        base_w_gain,
                        sun_work_gold=sun_work_gold,
                        gasha_disc=gasha_disc,
                        work_consumed=work_consumed,
                        ps_sun_start=int(p_k),
                        cap_after_sat=cap_after_sat,
                        inv_already_bought=inv_already_bought,
                        pot_already_bought=pot_already_bought,
                        regen_ps_bonus=regen_ps_bonus,
                        exclude_item_counts=exclude_item_counts,
                        note_egg_bought=note_egg_bought,
                        ps_sun_dist=None,
                    )
                    exp_sun_ev += pr * float(sub_ctx["sunday_ev"])
                    if pr > best_pr:
                        best_pr = pr
                        rep_inv = sub_ctx["inv"]
                    for rk, rv in (sub_ctx.get("after_gasha_shop") or {}).items():
                        acc_r = agg_after.setdefault(rk, [0.0, 0.0])
                        acc_r[0] += pr * float(rv["cost"])
                        acc_r[1] += pr * float(rv["ev"])
                merged_after = {
                    rk: {"cost": int(round(vals[0])), "ev": round(vals[1], 1)}
                    for rk, vals in agg_after.items()
                    if vals[0] > 0.0 or vals[1] > 0.0
                }
                return {"sunday_ev": round(exp_sun_ev, 2), "inv": rep_inv, "after_gasha_shop": merged_after}
        elif ps_sun_dist and len(ps_sun_dist) == 1 and ps_sun_start is None:
            ps_sun_start = int(next(iter(ps_sun_dist.keys())))
        if sun_work_gold is None:
            sun_work_gold = sun_wl_after_work_gold if work_consumed else sun_wl_keep_gold
        ps_sun_eff = ps if ps_sun_start is None else int(ps_sun_start)
        cap_eff = max(ps_cap, int(cap_after_sat or ps_cap))
        excl_pck = tuple(sorted((int(k), int(v)) for k, v in (exclude_item_counts or {}).items() if v))
        piv_ck = (
            int(sun_morning_gold), int(base_w_gain or 0), int(sun_work_gold), bool(gasha_disc),
            bool(work_consumed), ps_sun_eff, cap_eff, bool(inv_already_bought),
            bool(pot_already_bought), int(regen_ps_bonus or 0), excl_pck, note_egg_bought,
        )
        cached_piv = _piv_cache.get(piv_ck)
        if cached_piv is not None:
            return cached_piv
        empty_inv = {"str": "", "cost": 0, "ev": 0.0, "net_ev": 0.0, "w_gain": 0, "items": []}
        empty_pot = {"str": "", "ps_gain": 0, "final_ps": ps_sun_eff, "cost": 0, "ev": 0.0, "ps_dist": {ps_sun_eff: 1.0}, "items": []}

        inv_p = (
            empty_inv
            if inv_already_bought
            else plan_shop_investments(sun_morning_gold, extra_gold_after=sun_work_gold, note_egg_bought=note_egg_bought)
        )
        after_map = {}
        tier_costs = (30, 40, 50, 60) if gasha_disc else (60, 80, 100, 120)
        for c_tier in tier_costs:
            if sun_morning_gold >= c_tier:
                rem_after_g = sun_morning_gold - c_tier
                inv_rem = empty_inv if inv_already_bought else plan_shop_investments(rem_after_g, note_egg_bought=note_egg_bought)
                pot_rem = (
                    empty_pot
                    if pot_already_bought
                    else plan_shop_potions(
                        ps_sun_eff,
                        rem_after_g - inv_rem["cost"],
                        extra_w_gain=base_w_gain + inv_rem["w_gain"],
                        cap_override=cap_eff,
                        regen_ps_bonus=regen_ps_bonus,
                        exclude_item_counts=exclude_item_counts,
                        note_egg_bought=note_egg_bought,
                    )
                )
                comb_cost = inv_rem["cost"] + pot_rem["cost"]
                comb_ev = round(inv_rem["ev"] + pot_rem["ev"], 1)
                if comb_cost > 0:
                    after_map[rem_after_g] = {
                        "cost": comb_cost,
                        "ev": comb_ev,
                        "end_ps": min(cap_eff, int(pot_rem["final_ps"]) + regen_ps_bonus),
                    }

        sun_wl_base = (sun_wl_after_work_ev if work_consumed else sun_wl_keep_ev) if next_week_trains > 0 else 0.0
        pot_l_piv = (
            empty_pot
            if pot_already_bought
            else plan_shop_potions(
                ps_sun_eff,
                sun_morning_gold - inv_p["cost"],
                extra_w_gain=base_w_gain + inv_p["w_gain"],
                cap_override=cap_eff,
                regen_ps_bonus=regen_ps_bonus,
                extra_gold_after=sun_work_gold,
                exclude_item_counts=exclude_item_counts,
                note_egg_bought=note_egg_bought,
            )
        )
        rem_end = sun_morning_gold - inv_p["cost"] - pot_l_piv["cost"] + sun_work_gold
        end_ps_l_piv = min(cap_eff, int(pot_l_piv["final_ps"]) + regen_ps_bonus)
        sunday_ev = round(
            inv_p["ev"] + pot_l_piv["ev"] + sun_wl_base + keep_gold_ev(rem_end, note_egg_bought=note_egg_bought, end_ps=end_ps_l_piv),
            1,
        )

        # 第 1 周商店 (store_id=8) 跨周日不刷新：周日打完轻打工拿到钱后，下周一仍可买走当周高优商店道具与药水
        if store_persists_after_sun and (not inv_already_bought or not pot_already_bought):
            bud_post_l = sun_morning_gold + sun_work_gold
            inv_post_l = empty_inv if inv_already_bought else plan_shop_investments(bud_post_l, note_egg_bought=note_egg_bought)
            pot_post_l = (
                empty_pot
                if pot_already_bought
                else plan_shop_potions(
                    ps_sun_eff,
                    bud_post_l - inv_post_l["cost"],
                    extra_w_gain=base_w_gain + inv_post_l["w_gain"],
                    cap_override=cap_eff,
                    regen_ps_bonus=regen_ps_bonus,
                    exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                )
            )
            if inv_post_l["cost"] + pot_post_l["cost"] > 0:
                end_ps_post_l = min(cap_eff, int(pot_post_l["final_ps"]) + regen_ps_bonus)
                ev_post_l = round(
                    inv_post_l["ev"]
                    + pot_post_l["ev"]
                    + sun_wl_base
                    + keep_gold_ev(
                        bud_post_l - inv_post_l["cost"] - pot_post_l["cost"],
                        note_egg_bought=note_egg_bought,
                        end_ps=end_ps_post_l,
                    ),
                    1,
                )
                if ev_post_l > sunday_ev:
                    sunday_ev = ev_post_l

        # 若周六未打工且保留了急招重打工 (wh_urgent)，周日烂池可直接转急招重打工托底！
        if (not work_consumed) and wh_urgent and ps_sun_eff >= 40 and next_week_trains > 0:
            inv_h_pre = (
                empty_inv
                if inv_already_bought
                else plan_shop_investments(sun_morning_gold, extra_gold_after=sun_wh_keep_gold, note_egg_bought=note_egg_bought)
            )
            tot_w_pre = base_w_gain + inv_h_pre["w_gain"]
            # 周日重打工后即进下周一刷新商店，必须按「先买药(上限截断) ➔ 再重打工(-25体)」结算终态体力
            pot_h_pre = (
                empty_pot
                if pot_already_bought
                else plan_shop_potions(
                    ps_sun_eff,
                    sun_morning_gold - inv_h_pre["cost"],
                    extra_w_gain=tot_w_pre,
                    cap_override=cap_eff,
                    post_ps_delta=-25,
                    regen_ps_bonus=regen_ps_bonus,
                    extra_gold_after=sun_wh_keep_gold,
                    exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                )
            )
            rem_h_pre = sun_morning_gold - inv_h_pre["cost"] - pot_h_pre["cost"] + sun_wh_keep_gold
            wh_dir_pre = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_pre, start_ps=ps_sun_eff, cap_override=cap_eff)
            end_ps_h_pre = min(
                cap_eff,
                (max(0, ps_sun_eff - 25) if pot_already_bought else int(pot_h_pre["final_ps"])) + regen_ps_bonus,
            )
            ev_h_piv = round(
                inv_h_pre["ev"] + wh_dir_pre + pot_h_pre["ev"] + keep_gold_ev(rem_h_pre, note_egg_bought=note_egg_bought, end_ps=end_ps_h_pre),
                1,
            )
            # 仅第 1 周商店跨周日不刷新，允许先重打工扣 25 体领工资、下周一再买药
            if store_persists_after_sun and (not inv_already_bought or not pot_already_bought):
                bud_post_h = sun_morning_gold + sun_wh_keep_gold
                inv_post_h = empty_inv if inv_already_bought else plan_shop_investments(bud_post_h, note_egg_bought=note_egg_bought)
                tot_w_post = base_w_gain + inv_post_h["w_gain"]
                pot_post_h = (
                    empty_pot
                    if pot_already_bought
                    else plan_shop_potions(
                        max(0, ps_sun_eff - 25),
                        bud_post_h - inv_post_h["cost"],
                        extra_w_gain=tot_w_post,
                        cap_override=cap_eff,
                        regen_ps_bonus=regen_ps_bonus,
                        exclude_item_counts=exclude_item_counts,
                        note_egg_bought=note_egg_bought,
                    )
                )
                wh_dir_post = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_post, start_ps=ps_sun_eff, cap_override=cap_eff)
                rem_post_h = bud_post_h - inv_post_h["cost"] - pot_post_h["cost"]
                end_ps_post_h = min(
                    cap_eff,
                    (max(0, ps_sun_eff - 25) if pot_already_bought else int(pot_post_h["final_ps"])) + regen_ps_bonus,
                )
                ev_h_post = round(
                    inv_post_h["ev"] + wh_dir_post + pot_post_h["ev"] + keep_gold_ev(rem_post_h, note_egg_bought=note_egg_bought, end_ps=end_ps_post_h),
                    1,
                )
                if ev_h_post > ev_h_piv:
                    ev_h_piv = ev_h_post
            if ev_h_piv > sunday_ev:
                sunday_ev = ev_h_piv

        res_piv = {
            "sunday_ev": sunday_ev,
            "inv": inv_p,
            "after_gasha_shop": after_map,
            "base_end_ps": min(cap_eff, ps_sun_eff + regen_ps_bonus),
            "safe_ps_floor": int(sched_ctx.get("safe_ps_floor", 74) or 74),
        }
        _piv_cache[piv_ck] = res_piv
        return res_piv

    return {
        "scored_gashapon": scored_gashapon,
        "afford_gashas": afford_gashas,
        "best_gasha": best_gasha,
        "gasha_cost": gasha_cost,
        "gasha_today_str": gasha_today_str,
        "best_gasha_w_gain": best_gasha_w_gain,
        "scored_minigame": scored_minigame,
        "afford_mgs": afford_mgs,
        "best_mg": best_mg,
        "mg_prefix": mg_prefix,
        "gasha_disc_active": gasha_disc_active,
        "mg_disc_active": mg_disc_active,
        "mg_spec_active": mg_spec_active,
        "out_spec_active": out_spec_active,
        "gasha_disc_tag": gasha_disc_tag,
        "mg_disc_tag": mg_disc_tag,
        "mg_cost": mg_cost,
        "mg_today_str": mg_today_str,
        "sun_spec_mg": sun_spec_mg,
        "work_light": work_light,
        "work_heavy": work_heavy,
        "wl_urgent": wl_urgent,
        "wh_urgent": wh_urgent,
        "wl_mates": wl_mates,
        "wh_mates": wh_mates,
        "out_mates": out_mates,
        "rest_mates": rest_mates,
        "mate_stat_10_ev": mate_stat_10_ev,
        "wl_today_gold": wl_today_gold,
        "wh_today_gold": wh_today_gold,
        "wl_ev_direct": wl_ev_direct,
        "_calc_wh_dir_ev": _calc_wh_dir_ev,
        "wh_ev_direct": wh_ev_direct,
        "wl_short": wl_short,
        "wh_short": wh_short,
        "sun_wl_keep_gold": sun_wl_keep_gold,
        "sun_wh_keep_gold": sun_wh_keep_gold,
        "sun_wl_keep_short": sun_wl_keep_short,
        "sun_wh_keep_short": sun_wh_keep_short,
        "sun_wl_keep_ev": sun_wl_keep_ev,
        "sun_wl_after_work_gold": sun_wl_after_work_gold,
        "sun_wh_after_work_gold": sun_wh_after_work_gold,
        "has_work_penalty_447": has_work_penalty_447,
        "store_persists_after_sun": store_persists_after_sun,
        "rest_short": rest_short,
        "is_bliz_cand": is_bliz_cand,
        "park_big_rest_ps": park_big_rest_ps,
        "park_light_rest_ps": park_light_rest_ps,
        "out_gold_gain": out_gold_gain,
        "out_base_stat_ev": out_base_stat_ev,
        "out_short": out_short,
        "sun_out_no_mate_short": sun_out_no_mate_short,
        "rest_check_ps": rest_check_ps,
        "rest_mate_bond_ev": rest_mate_bond_ev,
        "weekend_rest_opp_pen": weekend_rest_opp_pen,
        "_build_sunday_pivot_ctx": _build_sunday_pivot_ctx,
        "gasha_profile": gasha_profile,
        "mg_profile": mg_profile,
        "active_regen_tonight": active_regen_tonight,
        "base_regen_ps_bonus": base_regen_ps_bonus,
    }


def _solve_weekend_dp_routes(
    state: dict,
    strategy: dict,
    ctx: dict,
    shop_ctx: dict,
    cand_ctx: dict,
) -> dict:
    """阶段 3/4：周六×周日双步动态规划（与周日/末周单步寻优）及推荐购物清单决策。"""
    ps = ctx["ps"]
    ps_cap = ctx["ps_cap"]
    gold = ctx["gold"]
    wk_day = ctx["wk_day"]
    sched_ctx = ctx["sched_ctx"]
    week_no = ctx["week_no"]
    next_week_trains = ctx["next_week_trains"]
    is_final_single_weekend = ctx["is_final_single_weekend"]
    is_weekday_outing = bool(ctx.get("is_weekday_outing", False))
    is_special_event_gasha = bool(ctx.get("is_special_event_gasha", False))
    is_gasha_continue = bool(ctx.get("is_gasha_continue", False))
    gasha_select_cnt = int(ctx.get("gasha_select_cnt", 0) or 0)
    weekday_train_scored = ctx.get("weekday_train_scored") or []
    has_weekend_train = ctx["has_weekend_train"]
    scored_sat_trains = ctx["scored_sat_trains"]
    keep_gold_ev = shop_ctx["keep_gold_ev"]
    base_keep_gold_ev = round(float(keep_gold_ev(gold)), 1)

    def _to_net_ev(raw_ev: float) -> float:
        return round(float(raw_ev) - base_keep_gold_ev, 1)
    v_ps_delta = shop_ctx["v_ps_delta"]
    free_items = shop_ctx["free_items"]
    stamina_items = shop_ctx["stamina_items"]
    plan_final_shop_stats = shop_ctx["plan_final_shop_stats"]
    plan_shop_investments = shop_ctx["plan_shop_investments"]
    plan_shop_potions = shop_ctx["plan_shop_potions"]
    scored_gashapon = cand_ctx["scored_gashapon"]
    afford_gashas = cand_ctx["afford_gashas"]
    best_gasha = cand_ctx["best_gasha"]
    gasha_cost = cand_ctx["gasha_cost"]
    gasha_today_str = cand_ctx["gasha_today_str"]
    best_gasha_w_gain = cand_ctx["best_gasha_w_gain"]
    scored_minigame = cand_ctx["scored_minigame"]
    afford_mgs = cand_ctx["afford_mgs"]
    best_mg = cand_ctx["best_mg"]
    mg_prefix = cand_ctx["mg_prefix"]
    gasha_disc_active = cand_ctx["gasha_disc_active"]
    mg_disc_active = cand_ctx["mg_disc_active"]
    mg_spec_active = cand_ctx["mg_spec_active"]
    out_spec_active = cand_ctx["out_spec_active"]
    gasha_disc_tag = cand_ctx["gasha_disc_tag"]
    mg_disc_tag = cand_ctx["mg_disc_tag"]
    mg_cost = cand_ctx["mg_cost"]
    mg_today_str = cand_ctx["mg_today_str"]
    sun_spec_mg = cand_ctx.get("sun_spec_mg")
    work_light = cand_ctx["work_light"]
    work_heavy = cand_ctx["work_heavy"]
    wl_urgent = cand_ctx["wl_urgent"]
    wh_urgent = cand_ctx["wh_urgent"]
    wl_mates = cand_ctx["wl_mates"]
    wh_mates = cand_ctx["wh_mates"]
    out_mates = cand_ctx["out_mates"]
    rest_mates = cand_ctx["rest_mates"]
    mate_stat_10_ev = cand_ctx["mate_stat_10_ev"]
    wl_today_gold = cand_ctx["wl_today_gold"]
    wh_today_gold = cand_ctx["wh_today_gold"]
    wl_ev_direct = cand_ctx["wl_ev_direct"]
    _calc_wh_dir_ev = cand_ctx["_calc_wh_dir_ev"]
    wh_ev_direct = cand_ctx["wh_ev_direct"]
    wl_short = cand_ctx["wl_short"]
    wh_short = cand_ctx["wh_short"]
    sun_wl_keep_gold = cand_ctx["sun_wl_keep_gold"]
    sun_wh_keep_gold = cand_ctx["sun_wh_keep_gold"]
    sun_wl_keep_short = cand_ctx["sun_wl_keep_short"]
    sun_wh_keep_short = cand_ctx["sun_wh_keep_short"]
    sun_wl_keep_ev = cand_ctx["sun_wl_keep_ev"]
    sun_wl_after_work_gold = cand_ctx["sun_wl_after_work_gold"]
    sun_wh_after_work_gold = cand_ctx["sun_wh_after_work_gold"]
    has_work_penalty_447 = bool(cand_ctx.get("has_work_penalty_447"))
    exp_r_dp = infer_exp_round(state)
    _gt_dp = state.get("active_gold_task")
    _gt_deadline_dp = int((_gt_dp or {}).get("deadline_round", 31) or 31)
    gold_task_sun_wh_active = bool(
        _gt_dp and _gt_dp.get("status") == 1 and exp_r_dp <= _gt_deadline_dp
    )
    store_persists_after_sun = cand_ctx["store_persists_after_sun"]
    rest_short = cand_ctx["rest_short"]
    is_bliz_dp = bool(cand_ctx.get("is_bliz_cand"))
    park_big_rest_ps = int(cand_ctx.get("park_big_rest_ps", 70) or 70)
    park_light_rest_ps = int(cand_ctx.get("park_light_rest_ps", 30) or 30)
    out_gold_gain = int(cand_ctx.get("out_gold_gain", 0) or 0)
    out_base_stat_ev = cand_ctx["out_base_stat_ev"]
    out_short = cand_ctx["out_short"]
    sun_out_no_mate_short = cand_ctx["sun_out_no_mate_short"]
    sun_rest_no_mate_short = (
        f"⛺营地大休(+{park_big_rest_ps}体)"
        if is_blizzard_chapter(state)
        else "🧺外出野餐(+70体)"
    )
    is_bliz_ch7_w6_dp = bool(
        is_blizzard_chapter(state)
        and int(state.get("chapter_cfg_id", 7) or 7) == 7
        and week_no == 6
    )
    rest_check_ps = cand_ctx["rest_check_ps"]
    rest_mate_bond_ev = cand_ctx["rest_mate_bond_ev"]
    weekend_rest_opp_pen = cand_ctx["weekend_rest_opp_pen"]
    _build_sunday_pivot_ctx = cand_ctx["_build_sunday_pivot_ctx"]
    gasha_profile = cand_ctx.get("gasha_profile") or {}
    active_regen_tonight = int(cand_ctx.get("active_regen_tonight", 0) or 0)
    base_regen_ps_bonus = int(cand_ctx.get("base_regen_ps_bonus", 0) or 0)
    rem_regen_after_tonight = max(0, base_regen_ps_bonus - active_regen_tonight)
    arch_key_dp, _, _ = _fast_strategy_archetype(strategy)
    allow_regular_sun_mg = (arch_key_dp == "minigame") and (next_week_trains > 0)
    _sun_mg_pool_cache: dict[tuple[bool, bool], tuple[int, list[tuple[float, int, float]]]] = {}
    _sun_mg_tot_cache: dict[tuple, tuple[float, int, str]] = {}
    _state_after_sat_mg = None

    def _eval_regular_sun_mg_total(
        avail_g: int,
        ps_start: int,
        disc_flag: bool,
        after_sat_mg: bool = False,
        *,
        base_w_gain: int = 0,
        cap_override: Optional[int] = None,
        regen_ps_bonus: int = 0,
        exclude_item_counts: Optional[dict[int, int]] = None,
        note_egg_bought: Optional[bool] = None,
        sat_ev_recalc_fn=None,
        sat_ev_base: float = 0.0,
    ) -> tuple[float, int, str]:
        """
        精确联合评价小游戏流常规周日 3 选 1 街机 + 余钱商店投资 + 买药 + 留金的期望终态总分 (sun_tot_ev, disp_cost, shop_str)：
        - 对最多 3 档买得起的机台价格分别计算扣费后真实残局 tail_ev(p_c) = inv + pot + keep_gold_ev；
        - 按终态总分 V_k = ev_k + tail_ev(p_c) 做精确 O(18) 顺序统计量 3 选 1 CDF 差分，
          数学严格保证关于预算 avail_g 全局单调非减（彻底消除 PROP-02 预算倒挂与期望取整误差）。
        """
        nonlocal _state_after_sat_mg
        bud_i = max(0, int(avail_g))
        cap_eff = max(ps_cap, int(cap_override or ps_cap))
        excl_k = tuple(sorted((int(k), int(v)) for k, v in exclude_item_counts.items())) if exclude_item_counts else ()
        use_nb = bool(note_egg_bought is True)
        ck_tot = (
            bud_i, int(ps_start), bool(disc_flag), bool(after_sat_mg),
            int(base_w_gain), cap_eff, int(regen_ps_bonus or 0), excl_k, use_nb,
            sat_ev_recalc_fn is not None,
        )
        if sat_ev_recalc_fn is None:
            hit_tot = _sun_mg_tot_cache.get(ck_tot)
            if hit_tot is not None:
                return hit_tot

        pool_ck = (bool(disc_flag), bool(after_sat_mg))
        pool_entry = _sun_mg_pool_cache.get(pool_ck)
        if pool_entry is None:
            if after_sat_mg:
                if _state_after_sat_mg is None:
                    cur_cnt = state.get("minigame_play_cnt")
                    base_cnt = max(0, int(cur_cnt)) if cur_cnt is not None else max(0, week_no - 1)
                    _state_after_sat_mg = {**state, "minigame_play_cnt": base_cnt + 1}
                st_mg_use = _state_after_sat_mg
                mg_prof_u = calc_minigame_lineup_profile(st_mg_use, strategy)
            else:
                st_mg_use = state
                mg_prof_u = cand_ctx.get("mg_profile") or calc_minigame_lineup_profile(state, strategy)
            flat_d = int(mg_prof_u.get("price_discount", 0))
            p1 = max(10, (30 if disc_flag else 60) - flat_d)
            p2 = max(15, (40 if disc_flag else 80) - flat_d)
            p3 = max(20, (50 if disc_flag else 100) - flat_d)
            pool_rows: list[tuple[float, int, float]] = []
            for gids_t, p_c, pr_c in (
                ((1, 7, 10, 19, 31, 34), p1, 0.45 / 6.0),
                ((2, 8, 11, 20, 32, 35), p2, 0.30 / 6.0),
                ((3, 9, 12, 21, 33, 36), p3, 0.25 / 6.0),
            ):
                for gk in gids_t:
                    ev_gk = calc_minigame_dynamic_ev(gk, p_c, 0, st_mg_use, strategy, _mg_profile=mg_prof_u)[0]
                    pool_rows.append((ev_gk, p_c, pr_c))
            pool_entry = (p1, pool_rows)
            _sun_mg_pool_cache[pool_ck] = pool_entry

        min_p_mg, pool_rows = pool_entry
        if bud_i < min_p_mg:
            res_empty = (-1e9, 0, "")
            if sat_ev_recalc_fn is None:
                _sun_mg_tot_cache[ck_tot] = res_empty
            return res_empty

        def _tail_after_cost(cost_spend: int) -> tuple[float, str]:
            rem_after = max(0, bud_i - cost_spend)
            inv_m = plan_shop_investments(rem_after, note_egg_bought=note_egg_bought)
            tot_w_m = base_w_gain + inv_m["w_gain"]
            pot_m = plan_shop_potions(
                ps_start,
                rem_after - inv_m["cost"],
                extra_w_gain=tot_w_m,
                cap_override=cap_eff,
                regen_ps_bonus=regen_ps_bonus,
                exclude_item_counts=exclude_item_counts,
                note_egg_bought=note_egg_bought,
            )
            fin_g_m = rem_after - inv_m["cost"] - pot_m["cost"]
            fin_ps_m = min(cap_eff, int(pot_m["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
            sat_delta = (sat_ev_recalc_fn(tot_w_m) - sat_ev_base) if sat_ev_recalc_fn else 0.0
            t_ev = (
                sat_delta
                + inv_m["ev"]
                + pot_m["ev"]
                + keep_gold_ev(fin_g_m, note_egg_bought=note_egg_bought, end_ps=fin_ps_m)
            )
            sh_parts = [x for x in (inv_m["str"], pot_m["str"]) if x]
            return t_ev, ("+".join(sh_parts) if sh_parts else "")

        tail_by_p: dict[int, tuple[float, str]] = {}
        ranked_mg: list[tuple[float, int, float, str]] = []
        unaff_p = 0.0
        for ev_gk, p_c, pr_c in pool_rows:
            if p_c > bud_i:
                unaff_p += pr_c
                continue
            tb = tail_by_p.get(p_c)
            if tb is None:
                tb = _tail_after_cost(p_c)
                tail_by_p[p_c] = tb
            ranked_mg.append((ev_gk + tb[0], p_c, pr_c, tb[1]))

        if not ranked_mg:
            return -1e9, 0, ""

        tail_0_ev = _tail_after_cost(0)[0] if unaff_p > 1e-9 else 0.0
        ranked_mg.sort(key=lambda x: x[0])
        cdf_p = min(1.0, unaff_p)
        exp_tot = (cdf_p ** 3) * tail_0_ev if unaff_p > 1e-9 else 0.0
        exp_c = 0.0
        best_sh_w = -1.0
        rep_shop_s = ""
        for tot_k, p_c, pr_c, sh_s in ranked_mg:
            cdf_n = min(1.0, cdf_p + pr_c)
            w_p = (cdf_n ** 3) - (cdf_p ** 3)
            exp_tot += tot_k * w_p
            exp_c += p_c * w_p
            if w_p > best_sh_w:
                best_sh_w = w_p
                rep_shop_s = sh_s
            cdf_p = cdf_n

        p_any_a = max(0.0, 1.0 - (min(1.0, unaff_p) ** 3))
        res_out = (round(exp_tot + 3.2 * p_any_a, 2), max(1, int(round(exp_c / max(1e-9, p_any_a)))), rep_shop_s)
        if sat_ev_recalc_fn is None:
            _sun_mg_tot_cache[ck_tot] = res_out
        return res_out

    # 5. 生成基于统一 EV 的极简决策路线（去掉标题与分步的重复啰嗦，直接单行呈现①周六➔②周日）
    plan_steps = []
    if free_items:
        f_names = "、".join(x["name"] for x in free_items)
        plan_steps.append(f"🎁 先领商店 0 金【{f_names}】")

    def _find_cheapest_safe_rescue_potions(
        start_p_in: int, need_ps_min: int, budget_g: int, reason_prefix: str = "加训低体防炸"
    ) -> Optional[dict]:
        """寻找成本最低的稳药组合（1~2 瓶，严禁 50% 赌狗药）将体力拉至 >= need_ps_min。"""
        if start_p_in >= need_ps_min or budget_g < 0:
            return None
        safe_units = []
        for st_it in stamina_items:
            if st_it.get("is_gamble") or int(st_it.get("ps", 0)) <= 0 or int(st_it.get("price", 0)) > budget_g:
                continue
            for _ in range(int(st_it.get("num", 0))):
                safe_units.append(st_it)
        if not safe_units:
            return None
        best_combo = None
        n_u = len(safe_units)
        for i_u in range(n_u):
            u1 = safe_units[i_u]
            c1 = int(u1["price"])
            p1 = int(u1["ps"])
            if c1 <= budget_g and start_p_in + p1 >= need_ps_min:
                cand = (c1, -p1, -float(u1.get("stat_ev", 0.0) or 0.0), [u1])
                if best_combo is None or cand[:3] < best_combo[:3]:
                    best_combo = cand
            for j_u in range(i_u + 1, n_u):
                u2 = safe_units[j_u]
                c2 = c1 + int(u2["price"])
                p2 = p1 + int(u2["ps"])
                if c2 <= budget_g and start_p_in + p2 >= need_ps_min:
                    s2 = float(u1.get("stat_ev", 0.0) or 0.0) + float(u2.get("stat_ev", 0.0) or 0.0)
                    cand = (c2, -p2, -s2, [u1, u2])
                    if best_combo is None or cand[:3] < best_combo[:3]:
                        best_combo = cand
        if best_combo is None:
            return None
        picked_u = best_combo[3]
        cnt_map: dict[int, int] = {}
        names_u = []
        for u_x in picked_u:
            cnt_map[u_x["id"]] = cnt_map.get(u_x["id"], 0) + 1
        items_u = []
        for uid, ucnt in cnt_map.items():
            u_meta = next(x for x in picked_u if x["id"] == uid)
            names_u.append(f"{u_meta['name']}" + (f"×{ucnt}" if ucnt > 1 else ""))
            items_u.append({
                "id": uid,
                "count": ucnt,
                "cat": "stamina",
                "reason": f"{reason_prefix}({u_meta['name']})",
            })
        return {
            "cost": int(best_combo[0]),
            "ps_gain": int(-best_combo[1]),
            "stat_ev": float(-best_combo[2]),
            "str": "+".join(names_u),
            "counts": cnt_map,
            "items": items_u,
        }

    lineup_ps_bonus_thresholds = _get_lineup_ps_bonus_thresholds(state)
    _lifted_sat_train_cache: dict[int, dict[int, dict]] = {}

    def _get_lifted_train_non_ps(t_item_in: dict, ps_before_train: int) -> float:
        """
        精确返回先喝稳药将训前精力抬至 ps_before_train 后的训练非体力 EV（non_ps_score）：
        - 自动同步结算低体失败率清零（>=50 体）以及望月透/克拉丽丝精力阈值被动激活后的真实合训倍率；
        - 惰性缓存按跨越的最高精力阈值复用 score_training_turn 真值，单局零额外开销且与平日公式 100% 同源。
        """
        base_non_ps = float(t_item_in.get("non_ps_score", t_item_in["score"]))
        if ps_before_train <= ps:
            return base_non_ps
        t_fail_in = int((t_item_in.get("cmd") or {}).get("fail_rate", 0) or 0)
        clears_fail = (t_fail_in > 0 and ps < 50 <= ps_before_train)
        crossed_ths = [th for th, _ in lineup_ps_bonus_thresholds if ps < th <= ps_before_train]
        if not crossed_ths:
            if clears_fail:
                return float(t_item_in.get("pre_fail_non_ps_score", base_non_ps))
            return base_non_ps
        eff_th = max(crossed_ths)
        cached_map = _lifted_sat_train_cache.get(eff_th)
        if cached_map is None:
            st_lifted = dict(state)
            st_lifted["ps"] = max(ps, eff_th)
            lifted_scored = score_training_turn(st_lifted, state.get("weekend_train_cmds") or [], strategy)
            cached_map = {int(x["idx"]): x for x in lifted_scored}
            _lifted_sat_train_cache[eff_th] = cached_map
        lifted_item = cached_map.get(int(t_item_in["idx"]))
        if lifted_item is None:
            return float(t_item_in.get("pre_fail_non_ps_score", base_non_ps)) if clears_fail else base_non_ps
        if t_fail_in > 0 and ps_before_train >= 50:
            return float(lifted_item.get("pre_fail_non_ps_score", lifted_item.get("non_ps_score", lifted_item["score"])))
        return float(lifted_item.get("non_ps_score", lifted_item["score"]))

    def _collect_safe_pre_drink_candidates(
        start_p_in: int,
        targets: list[tuple[int, str]],
        budget_g: int,
    ) -> list[dict]:
        """
        为周末加训收集所有有意义的「先喝稳药再加训」去重候选组合（严禁 50% 赌狗药）：
        - 对每个待跨越阈值（50 体防炸 / 望月或克拉丽丝精力线）既纳入最便宜 1~2 瓶组合，
          也纳入所有能单瓶跨线的稳药（如周日本就会喝的酸奶），确保双步 DP 不会为省小钱反买两瓶药。
        """
        if budget_g < 0 or not targets:
            return []
        valid_targets = sorted(
            [(int(th), str(lbl)) for th, lbl in targets if int(th) > start_p_in],
            key=lambda x: x[0],
        )
        if not valid_targets:
            return []

        dedup: dict[tuple[tuple[int, int], ...], tuple[int, dict]] = {}

        def _register(cand_d: dict, target_th: int):
            sig = tuple(sorted((int(k), int(v)) for k, v in cand_d["counts"].items()))
            prev = dedup.get(sig)
            if prev is None or target_th >= prev[0]:
                dedup[sig] = (target_th, cand_d)

        for need_th, reason_pfx in valid_targets:
            cheapest = _find_cheapest_safe_rescue_potions(start_p_in, need_th, budget_g, reason_prefix=reason_pfx)
            if cheapest is not None:
                _register(cheapest, need_th)
            for st_it in stamina_items:
                if (
                    st_it.get("is_gamble")
                    or int(st_it.get("num", 0)) <= 0
                    or int(st_it.get("ps", 0)) <= 0
                    or int(st_it.get("price", 0)) > budget_g
                ):
                    continue
                if start_p_in + int(st_it["ps"]) >= need_th:
                    uid = int(st_it["id"])
                    _register(
                        {
                            "cost": int(st_it["price"]),
                            "ps_gain": int(st_it["ps"]),
                            "stat_ev": float(st_it.get("stat_ev", 0.0) or 0.0),
                            "str": str(st_it["name"]),
                            "counts": {uid: 1},
                            "items": [
                                {
                                    "id": uid,
                                    "count": 1,
                                    "cat": "stamina",
                                    "reason": f"{reason_pfx}({st_it['name']})",
                                }
                            ],
                        },
                        need_th,
                    )

        return [pair[1] for pair in dedup.values()]

    gasha_continue_action = ""
    continue_tier_guides: list[dict] = []
    gasha_pool_stale = bool(ctx.get("gasha_pool_stale", False))
    if is_gasha_continue and gasha_pool_stale:
        # 实机铁证（Issue #26）：羽濑川/春澄连抽触发时客户端保持 LockData 锁不打印新 team_building_list 明文。
        # 此时绝不能拿上一颗的旧池误导玩家，改为实时输出「剩余金币底仓止损线 + 蓝/紫/金/彩四档实时净 EV 参考标尺」。
        cont_step = gasha_select_cnt + 1
        stop_ev = round(base_keep_gold_ev, 1)
        note_done_c = is_note_egg_exhausted(state)
        sat_allow_c = _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
        is_bliz_c = is_blizzard_chapter(state)
        end_wk_cut_c = 7 if is_bliz_c else 6
        if note_done_c or week_no >= end_wk_cut_c or is_final_single_weekend:
            reserve_82 = 0
        elif is_weekday_outing:
            if is_bliz_c or week_no <= 4:
                reserve_82 = max(0, int(round((60.0 if gasha_disc_active else 120.0) - sat_allow_c)))
            else:
                reserve_82 = max(0, int(round(120.0 - 70.0 - sat_allow_c)))
        elif wk_day == 1:
            if is_bliz_c:
                reserve_82 = 60 if gasha_disc_active else 120
            elif week_no <= 4:
                reserve_82 = max(0, int(round((60.0 if gasha_disc_active else 120.0) - sat_allow_c)))
            else:
                # 老剧本 W5 周六（仅含野上时未耗尽）：R35 周日周末不出 #82，仅保 W6 周五 R40 扣周一 +70 金后的 50 金
                reserve_82 = 50
        elif not _has_next_week_note_egg_window(state, week_no, is_weekday_outing=False):
            reserve_82 = 0
        else:
            if is_bliz_c:
                if week_no in (3, 5):
                    p_next_c = 0.0 if (_has_nogami_in_lineup(state) and week_no == 5) else sat_allow_c
                elif _has_nogami_in_lineup(state) and week_no == 4:
                    p_next_c = 70.0
                else:
                    p_next_c = 70.0 + sat_allow_c
            elif _has_nogami_in_lineup(state) and week_no >= 4:
                p_next_c = 70.0
            else:
                p_next_c = sat_allow_c if week_no == 3 else (70.0 + sat_allow_c)
            reserve_82 = max(0, int(round(120.0 - p_next_c)))
        free_bud = max(0, gold - reserve_82)
        c_mult = float(gasha_profile.get("chain_stat_mult", gasha_profile.get("stat_mult", 1.0))) if arch_key_dp == "gacha" else (
            max(1.0, _calc_nogami_weekday_gasha_mult(state) - 0.25) if is_weekday_outing else 1.0
        )
        eff_cm = 1.0 + (c_mult - 1.0) * 0.85
        disc_f = 0.5 if gasha_disc_active else 1.0
        char_disc_g = max(0, min(35, int(round(85.0 - float(gasha_profile.get("avg_blind_cost", 85.0))))))
        tier_defs = [
            ("🌈彩蛋", max(30, int(round((120 - char_disc_g) * disc_f))), round(102.0 * eff_cm, 1)),
            ("✨金蛋", max(30, int(round((100 - char_disc_g) * disc_f))), round(74.0 * eff_cm, 1)),
            ("🟣紫蛋", max(25, int(round((80 - char_disc_g) * disc_f))), round(52.0 * eff_cm, 1)),
            ("🔵蓝蛋", max(20, int(round((60 - char_disc_g) * disc_f))), round(34.0 * eff_cm, 1)),
        ]
        best_tier_net = -999.0
        for t_lbl, t_p, t_ev in tier_defs:
            can_b_t = gold >= t_p
            if can_b_t:
                kg_d_t = stop_ev - float(keep_gold_ev(gold - t_p))
                net_t = round(t_ev - kg_d_t, 1)
                if net_t > best_tier_net:
                    best_tier_net = net_t
            else:
                net_t = round(t_ev - max(1.0, t_p * float(ctx.get("gold_keep_unit_ev", 0.30))), 1)
            continue_tier_guides.append({
                "label": t_lbl,
                "price": t_p,
                "est_ev": t_ev,
                "net_ev": net_t,
                "can_buy": can_b_t,
                "buy_ok": bool(can_b_t and net_t > 0.0),
            })
        min_p_any = min(t["price"] for t in continue_tier_guides)
        buyable_pos = [t for t in continue_tier_guides if t["buy_ok"]]
        if gold < min_p_any or not buyable_pos:
            gasha_continue_action = "stop"
            stop_why = "金币不足" if gold < min_p_any else (f"保#82底仓{reserve_82}金·留金更优" if reserve_82 > 0 else "留金更优")
            best_act = (-1, 0)
            best_ev = stop_ev
            best_compact = f"🛑 建议停手第{cont_step}颗（{stop_why}·余{gold}金）"
            alt_compact = "若刷出笔记继承(#82)且买得起必拿" if (not note_done_c and gold >= (60 if gasha_disc_active else 120)) else ""
            alt_diff_ev = 0.0
        else:
            gasha_continue_action = "guide"
            ok_names = "/".join(t["label"] for t in buyable_pos[:2])
            res_s = f"·留{reserve_82}金保#82" if reserve_82 > 0 else ""
            best_act = (6, 17)
            best_ev = round(stop_ev + max(0.0, best_tier_net), 1)
            best_compact = f"🎰连抽第{cont_step}颗(余{gold}金)：优先买{ok_names}(可花{free_bud}金{res_s})"
            alt_compact = f"🛑 若3颗均偏弱可放弃停手(留{gold}金)"
            alt_diff_ev = round(max(0.0, best_tier_net), 1)
        headline = f"👑 连抽第{cont_step}颗(余{gold}金)：{best_compact}"
        if alt_compact:
            plan_steps.append(f"🥈 备选：{alt_compact}")
        act_ev_map = {
            best_act: {
                "total_ev": best_ev,
                "net_total_ev": _to_net_ev(best_ev),
                "compact": best_compact,
            }
        }
        recommended_shop_buys = []
    elif is_gasha_continue and scored_gashapon:
        # 羽濑川 / 春澄触发「再买一个」连抽态：玩家正停在扭蛋三选一界面，仅在「买这 3 颗之一」或「放弃退出留金」间择优
        cont_step = gasha_select_cnt + 1
        stop_ev = round(base_keep_gold_ev, 1)
        chain_all = list((gasha_profile or {}).get("chain_probs") or [])
        rem_chain_profile = None
        if arch_key_dp == "gacha" and chain_all and gasha_select_cnt < len(chain_all):
            prev_p = float(chain_all[gasha_select_cnt - 1]) if gasha_select_cnt > 0 else 1.0
            cond_chain = [
                round(min(1.0, float(p) / max(1e-6, prev_p)), 4)
                for p in chain_all[gasha_select_cnt:]
            ]
            if cond_chain:
                rem_chain_profile = dict(gasha_profile)
                rem_chain_profile["chain_probs"] = cond_chain

        cont_options = []
        for g_item in scored_gashapon:
            price_c = int(g_item.get("price", 0) or 0)
            g_inst_c = int(g_item.get("instant_gold", 0) or 0)
            g_ps_c = int(g_item.get("ps_gain", 0) or 0)
            g_regen_c = int(g_item.get("regen_ps_bonus", 0) or 0)
            g_cap_c = max(ps_cap, int(g_item.get("ps_cap_after", ps_cap)))
            note_ovr_c = True if (is_note_egg_cfg_id(int(g_item.get("cfg_id", 0) or 0), state) or is_note_egg_exhausted(state)) else None
            end_ps_c = max(0, min(g_cap_c, ps + g_ps_c + g_regen_c))
            if gold >= price_c:
                rem_g_c = gold - price_c + g_inst_c
                kg_after_c = keep_gold_ev(rem_g_c, note_egg_bought=note_ovr_c, end_ps=end_ps_c)
                chain_tail_ev = 0.0
                # 实机日志实锤买蛋金币（如 #10151/+1082）当场入账，紧接着即可用于后续羽濑川/春澄连抽！
                if rem_chain_profile and rem_g_c > 0:
                    ch_ev_c, ch_cost_c = _eval_gacha_chain_addon(
                        rem_g_c,
                        state,
                        strategy,
                        keep_gold_ev,
                        rem_chain_profile,
                        gasha_disc=gasha_disc_active,
                        note_egg_bought=note_ovr_c,
                        is_sunday=True,
                    )
                    ch_cost_ci = min(rem_g_c, int(round(ch_cost_c)))
                    if ch_ev_c > 0.0 and ch_cost_ci > 0:
                        kg_c_diff = (
                            kg_after_c
                            - keep_gold_ev(max(0, rem_g_c - ch_cost_ci), note_egg_bought=note_ovr_c, end_ps=end_ps_c)
                        )
                        chain_tail_ev = max(0.0, ch_ev_c - kg_c_diff)
                tot_c = round(float(g_item["ev"]) + chain_tail_ev + kg_after_c, 1)
                net_c = round(tot_c - stop_ev, 1)
                g_item["continue_net_ev"] = net_c
                cont_options.append({
                    "act": (6, 17),
                    "g_item": g_item,
                    "total_ev": tot_c,
                    "net_ev": net_c,
                    "compact": f"🎰连抽第{cont_step}颗：买{g_item['desc']}(净{net_c:+.0f})",
                })
            else:
                g_item["continue_net_ev"] = round(float(g_item.get("net_ev", 0.0)), 1)

        cont_options.sort(key=lambda x: (x["total_ev"], x["g_item"]["ev"]), reverse=True)
        stop_reason = "金币不足" if not cont_options else "留金更优"
        stop_opt = {
            "act": (-1, 0),
            "g_item": None,
            "total_ev": stop_ev,
            "net_ev": 0.0,
            "compact": f"🛑 放弃连抽第{cont_step}颗（{stop_reason}·留{gold}金）",
        }
        all_cont = cont_options + [stop_opt]
        all_cont.sort(key=lambda x: x["total_ev"], reverse=True)
        # 刷出买得起的 #82/#1082/#11082 笔记彩蛋时永不被停手或微弱领先覆盖；
        # 若同池存在净总分显著更高的 T0 神蛋（如 2★和歌下必升级的 #10151 预支零花钱），则诚实按总 EV 选第一（单槽替换会原地保留 #82）
        buyable_82 = next(
            (x for x in cont_options if is_note_egg_cfg_id(int((x.get("g_item") or {}).get("cfg_id", 0) or 0), state)),
            None,
        )
        if buyable_82 is not None and (
            all_cont[0]["act"] != (6, 17)
            or all_cont[0]["total_ev"] <= buyable_82["total_ev"] + 30.0
        ):
            top_c = buyable_82
        else:
            top_c = all_cont[0]
        alt_c = next((x for x in all_cont if x is not top_c), None)
        gasha_continue_action = "buy" if top_c["act"] == (6, 17) else "stop"
        best_act = top_c["act"]
        best_ev = top_c["total_ev"]
        best_compact = top_c["compact"]
        headline = f"👑 连抽第{cont_step}颗(净EV:{_to_net_ev(best_ev):+.0f})：{best_compact}"
        alt_compact = alt_c["compact"] if alt_c else ""
        alt_diff_ev = round(max(0.0, best_ev - alt_c["total_ev"]), 1) if alt_c else 0.0
        if alt_c:
            plan_steps.append(f"🥈 备选(净EV:{_to_net_ev(alt_c['total_ev']):+.0f}, -{alt_diff_ev:.0f})：{alt_compact}")
        act_ev_map = {
            top_c["act"]: {
                "total_ev": best_ev,
                "net_total_ev": _to_net_ev(best_ev),
                "compact": best_compact,
            }
        }
        if alt_c and alt_c["act"] not in act_ev_map:
            act_ev_map[alt_c["act"]] = {
                "total_ev": alt_c["total_ev"],
                "net_total_ev": _to_net_ev(alt_c["total_ev"]),
                "compact": alt_compact,
            }
        recommended_shop_buys = []
    elif wk_day == 1 and not is_final_single_weekend and not is_weekday_outing:
        routes = []
        can_doumeki_sun_train = has_weekend_train and has_doumeki_star2(state)

        def _append_sunday_train_joint_route(
            route_prefix: str,
            sat_family: str,
            sat_str: str,
            sat_ev: float,
            ps_sun: int,
            gold_sun: int,
            base_w_gain: int = 0,
            cap_after_sat: int = ps_cap,
            gasha_disc_sun: bool = False,
            work_consumed: bool = False,
            mg_kept_sun: bool = False,
            sat_ev_recalc_fn=None,
            regen_ps_bonus: int = 0,
            out_consumed: bool = False,
            note_egg_bought: Optional[bool] = None,
        ):
            """
            2星百目鬼专属：周六先执行外出动作，保留加训资格进入周日（64种扭蛋池 × 4档周日训练面板 = 256 联合状态精确纯 EV 期望）。
            - 周日加训 0 金消耗，可先买商店高优投资 + 体力药补体（先买药再扣平均 4 体），再执行周日加训；
            - 若周日刷出超高 EV 彩蛋（如 #82 笔记）或因缺体/缺钱必须转打工/野餐，自动择优切换并精确统计少训概率 skip_train_prob。
            """
            if not can_doumeki_sun_train:
                return
            inv_t = plan_shop_investments(gold_sun, note_egg_bought=note_egg_bought)
            tot_w_t = base_w_gain + inv_t["w_gain"]
            # 仅加训分支按 tot_w_t 重算周六 EV 差值，非加训分支（扭蛋/打工/街机）各自独立计价，避免跨分支污染
            sat_ev_delta_train = (sat_ev_recalc_fn(tot_w_t) - sat_ev) if sat_ev_recalc_fn else 0.0
            pot_t = plan_shop_potions(
                ps_sun,
                gold_sun - inv_t["cost"],
                extra_w_gain=tot_w_t,
                cap_override=cap_after_sat,
                post_ps_delta=-4,
                regen_ps_bonus=regen_ps_bonus,
                note_egg_bought=note_egg_bought,
            )
            ps_pre_train = min(cap_after_sat, ps_sun + pot_t["ps_gain"])
            blind_tr = estimate_sunday_blind_train_dist(
                state,
                week_no,
                ps_sun_before_train=ps_pre_train,
                sat_scored_trains=scored_sat_trains,
            )
            avg_d = int(blind_tr["avg_ps_delta"])
            # 若存在持续回体缓冲 regen_ps_bonus > 0，与 pot_t 统一在 ps_sun + regen_ps_bonus 基点结算周日加训耗体差
            ps_train_base = min(cap_after_sat, ps_sun + max(0, int(regen_ps_bonus or 0)))
            train_ps_ev = v_ps_delta(
                ps_train_base,
                max(0, min(cap_after_sat, ps_train_base + avg_d)),
                extra_w_gain=tot_w_t,
                cap_override=cap_after_sat,
            )
            rem_g_t = gold_sun - inv_t["cost"] - pot_t["cost"]
            end_ps_t = min(cap_after_sat, int(pot_t["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
            train_shop_and_keep = (
                sat_ev_delta_train
                + train_ps_ev
                + inv_t["ev"]
                + pot_t["ev"]
                + keep_gold_ev(rem_g_t, note_egg_bought=note_egg_bought, end_ps=end_ps_t)
            )
            sun_train_tiers = [
                (p_k, raw_ev_k + train_shop_and_keep)
                for p_k, raw_ev_k in blind_tr["dist"]
            ]

            # 周日非加训托底：打工/急招 + 商店投资、野餐/划船、保留的街机特活
            sun_work_g = sun_wl_after_work_gold if work_consumed else sun_wl_keep_gold
            piv_ctx = _build_sunday_pivot_ctx(
                gold_sun,
                base_w_gain,
                sun_work_gold=sun_work_g,
                gasha_disc=gasha_disc_sun,
                work_consumed=work_consumed,
                ps_sun_start=ps_sun,
                cap_after_sat=cap_after_sat,
                pot_already_bought=False,
                regen_ps_bonus=regen_ps_bonus,
                note_egg_bought=note_egg_bought,
            )
            non_train_pivot = float(piv_ctx["sunday_ev"])
            # 若周六已执行公园划船特活 (out_consumed=True)，周日不再重复享受划船特活双倍奖励
            sun_out_spec_avail = out_spec_active and (not out_consumed)
            if (ps_sun < rest_check_ps or sun_out_spec_avail or is_bliz_dp) and next_week_trains > 0:
                rest_gain_p = min(park_big_rest_ps, max(0, cap_after_sat - ps_sun))
                rest_end_ps_p = min(cap_after_sat, ps_sun + rest_gain_p)
                rest_ev_p = v_ps_delta(
                    ps_sun, rest_end_ps_p, extra_w_gain=tot_w_t, cap_override=cap_after_sat
                ) - weekend_rest_opp_pen
                out_gain_p = min(park_light_rest_ps, max(0, cap_after_sat - ps_sun))
                out_end_ps_p = min(cap_after_sat, ps_sun + out_gain_p)
                out_ev_p = v_ps_delta(
                    ps_sun, out_end_ps_p, extra_w_gain=tot_w_t, cap_override=cap_after_sat
                ) + (out_base_stat_ev if sun_out_spec_avail else 0.0)
                if is_bliz_dp:
                    rest_tot_p = rest_ev_p + keep_gold_ev(
                        gold_sun - inv_t["cost"], note_egg_bought=note_egg_bought, end_ps=rest_end_ps_p
                    )
                    out_tot_p = out_ev_p + keep_gold_ev(
                        gold_sun - inv_t["cost"] + out_gold_gain, note_egg_bought=note_egg_bought, end_ps=out_end_ps_p
                    )
                    park_tot = sat_ev_delta_train + inv_t["ev"] + max(rest_tot_p, out_tot_p)
                else:
                    use_out_p = bool(sun_out_spec_avail and out_ev_p >= rest_ev_p)
                    best_park_p = out_ev_p if use_out_p else rest_ev_p
                    park_end_ps = out_end_ps_p if use_out_p else rest_end_ps_p
                    park_tot = (
                        sat_ev_delta_train
                        + inv_t["ev"]
                        + best_park_p
                        + keep_gold_ev(gold_sun - inv_t["cost"], note_egg_bought=note_egg_bought, end_ps=park_end_ps)
                    )
                if park_tot > non_train_pivot:
                    non_train_pivot = park_tot
            if (mg_kept_sun and (sun_spec_mg is not None or mg_disc_active)) or allow_regular_sun_mg:
                use_spec_p = bool(mg_kept_sun and sun_spec_mg is not None)
                use_disc_p = bool(mg_kept_sun and mg_disc_active)
                if (not use_spec_p) and allow_regular_sun_mg:
                    mg_tot, _, _ = _eval_regular_sun_mg_total(
                        gold_sun,
                        ps_sun,
                        use_disc_p,
                        after_sat_mg=(not mg_kept_sun),
                        base_w_gain=base_w_gain,
                        cap_override=cap_after_sat,
                        regen_ps_bonus=regen_ps_bonus,
                        note_egg_bought=note_egg_bought,
                        sat_ev_recalc_fn=sat_ev_recalc_fn,
                        sat_ev_base=sat_ev,
                    )
                    if mg_tot > non_train_pivot:
                        non_train_pivot = mg_tot
                else:
                    sun_mg_cost_p = sun_spec_mg["price"] if use_spec_p else 45
                    if gold_sun >= sun_mg_cost_p:
                        sun_mg_ev_p = (
                            sun_spec_mg["ev"]
                            if use_spec_p
                            else estimate_blind_sunday_minigame_ev(state, strategy, disc_active=True)
                        )
                        rem_after_mg_p = gold_sun - sun_mg_cost_p
                        inv_mg_p = plan_shop_investments(rem_after_mg_p, note_egg_bought=note_egg_bought)
                        w_mg_p = base_w_gain + inv_mg_p["w_gain"]
                        sat_ev_delta_mg = (sat_ev_recalc_fn(w_mg_p) - sat_ev) if sat_ev_recalc_fn else 0.0
                        pot_mg_p = plan_shop_potions(
                            ps_sun,
                            rem_after_mg_p - inv_mg_p["cost"],
                            extra_w_gain=w_mg_p,
                            cap_override=cap_after_sat,
                            regen_ps_bonus=regen_ps_bonus,
                            note_egg_bought=note_egg_bought,
                        )
                        mg_tot = (
                            sat_ev_delta_mg
                            + sun_mg_ev_p
                            + inv_mg_p["ev"]
                            + pot_mg_p["ev"]
                            + keep_gold_ev(
                                rem_after_mg_p - inv_mg_p["cost"] - pot_mg_p["cost"],
                                note_egg_bought=note_egg_bought,
                                end_ps=min(cap_after_sat, int(pot_mg_p["final_ps"]) + max(0, int(regen_ps_bonus or 0))),
                            )
                        )
                        if mg_tot > non_train_pivot:
                            non_train_pivot = mg_tot

            # 周日扭蛋池展开（与 calc_sunday_blind_gasha_ev 完全同源的 5 档精确拆分：将 #82 笔记彩蛋与普通 4 档蛋拆开，
            # 精确量化 2 星百目鬼「平时周日加训、唯独刷出 #82 时改买笔记蛋」的真实 Jensen 期权价值，无需拍脑袋硬罚）
            w_g = state.get("gasha_weights") or {1: 35, 2: 30, 3: 25, 4: 9}
            w_g_eff = {k: max(0.0, float(w_g.get(k, 0) or 0)) for k in (1, 2, 3, 4)}
            tot_wg = sum(w_g_eff.values())
            if tot_wg <= 0.0:
                w_g_eff = {1: 35.0, 2: 30.0, 3: 25.0, 4: 9.0}
                tot_wg = 99.0
            probs_raw = {k: w_g_eff[k] / tot_wg for k in (1, 2, 3, 4)}
            rem_turns_g = get_remaining_trains(state)
            note_stat_g = state.get("note_stat_sum", 0)
            note_cap_g = state.get("note_cap_sum", 0)
            note_ev_g = (
                max(195.0, note_stat_g * 1.15 + note_cap_g * 0.22)
                if (note_stat_g > 0 or note_cap_g > 0)
                else 215.0
            )
            hr_t4 = 22.0 if rem_turns_g >= 14 else (14.0 if rem_turns_g >= 10 else (8.0 if rem_turns_g >= 4 else 0.0))
            hr_t3 = 12.0 if rem_turns_g >= 14 else (8.0 if rem_turns_g >= 10 else (3.0 if rem_turns_g >= 4 else 0.0))
            hr_t2 = 6.0 if rem_turns_g >= 14 else (3.0 if rem_turns_g >= 10 else 0.0)
            _, _, arch_g_m = _fast_strategy_archetype(strategy)
            if arch_key_dp == "gacha":
                arch_g_m = round(1.0 + (float(gasha_profile.get("stat_mult", 1.0)) - 1.0) * 0.85, 4)
            _wk_cut_j = 7 if is_blizzard_chapter(state) else 5
            note_egg_done_j = is_note_egg_exhausted(state) or bool(note_egg_bought) or (week_no >= _wk_cut_j)
            g_ppa_mults_j = _get_blizzard_blind_gasha_stat_mults(state)
            t4_stat_base_j = 112.0 * g_ppa_mults_j[4]
            if note_egg_done_j:
                t4_norm_ev_g = round((0.90 * t4_stat_base_j + 0.10 * 12.0 + 5.6 + hr_t4 * 0.7) * arch_g_m, 1)
            else:
                t4_norm_ev_g = round(((0.74 * t4_stat_base_j + 0.10 * 12.0 + 5.6 + hr_t4) / 0.84) * arch_g_m, 1)
            c1, c2, c3, c4 = (30, 40, 50, 60) if gasha_disc_sun else (60, 80, 100, 120)
            ins_j1 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=1, strategy=strategy), 1)
            ins_j2 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=2, strategy=strategy), 1)
            ins_j3 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=3, strategy=strategy), 1)
            ins_j4 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=4, strategy=strategy), 1)
            t_specs = {
                1: (c1, round(40.0 * g_ppa_mults_j[1] * arch_g_m + ins_j1, 1), False),
                2: (c2, round((62.0 * g_ppa_mults_j[2] + hr_t2) * arch_g_m + ins_j2, 1), False),
                3: (c3, round((90.0 * g_ppa_mults_j[3] + hr_t3) * arch_g_m + ins_j3, 1), False),
                4: (c4, round(t4_norm_ev_g + ins_j4, 1), False),
                5: (c4, round(note_ev_g, 1), True),
            }
            probs_g = {
                1: probs_raw[1],
                2: probs_raw[2],
                3: probs_raw[3],
                4: probs_raw[4] if note_egg_done_j else probs_raw[4] * 0.84,
                5: 0.0 if note_egg_done_j else probs_raw[4] * 0.16,
            }
            active_tiers_j = (1, 2, 3, 4) if note_egg_done_j else (1, 2, 3, 4, 5)
            # 预先按档位缓存周日抽该档扭蛋后的商店投资+买药+留存金币总 EV（抽 #82 后剩余金币立即按 note_egg_bought=True 解除底仓）
            tier_tot_cache = {}
            for tk in active_tiers_j:
                tc, tev, is_note_tk = t_specs[tk]
                if gold_sun >= tc:
                    rem_after_c = gold_sun - tc
                    note_ovr_tk = True if (is_note_tk or note_egg_done_j) else note_egg_bought
                    inv_g = plan_shop_investments(rem_after_c, note_egg_bought=note_ovr_tk)
                    tot_w_g = base_w_gain + inv_g["w_gain"]
                    pot_g = plan_shop_potions(
                        ps_sun,
                        rem_after_c - inv_g["cost"],
                        extra_w_gain=tot_w_g,
                        cap_override=cap_after_sat,
                        regen_ps_bonus=regen_ps_bonus,
                        note_egg_bought=note_ovr_tk,
                    )
                    sat_ev_delta_g = (sat_ev_recalc_fn(tot_w_g) - sat_ev) if sat_ev_recalc_fn else 0.0
                    tier_tot_cache[tk] = (
                        sat_ev_delta_g
                        + tev
                        + inv_g["ev"]
                        + pot_g["ev"]
                        + keep_gold_ev(
                            rem_after_c - inv_g["cost"] - pot_g["cost"],
                            note_egg_bought=note_ovr_tk,
                            end_ps=min(cap_after_sat, int(pot_g["final_ps"]) + max(0, int(regen_ps_bonus or 0))),
                        )
                    )
                else:
                    tier_tot_cache[tk] = -1e9

            exp_sun_tot = 0.0
            skip_train_prob = 0.0
            for t1 in active_tiers_j:
                p1 = probs_g[t1]
                if p1 <= 0:
                    continue
                v1 = tier_tot_cache[t1]
                for t2 in active_tiers_j:
                    p2 = probs_g[t2]
                    if p2 <= 0:
                        continue
                    v12 = v1 if v1 >= tier_tot_cache[t2] else tier_tot_cache[t2]
                    p12 = p1 * p2
                    for t3 in active_tiers_j:
                        p3 = probs_g[t3]
                        if p3 <= 0:
                            continue
                        p_comb = p12 * p3
                        best_g = v12 if v12 >= tier_tot_cache[t3] else tier_tot_cache[t3]
                        best_non_tr = best_g if best_g >= non_train_pivot else non_train_pivot
                        for p_tr, tr_tot in sun_train_tiers:
                            p_joint = p_comb * p_tr
                            if tr_tot >= best_non_tr:
                                exp_sun_tot += p_joint * tr_tot
                            else:
                                exp_sun_tot += p_joint * best_non_tr
                                skip_train_prob += p_joint

            tot_ev_j = round(sat_ev + exp_sun_tot, 1)
            skip_pct = int(round(skip_train_prob * 100.0))
            shop_j_parts = [x for x in (inv_t["str"], pot_t["str"]) if x]
            shop_j_pre = f"🛒{'+'.join(shop_j_parts)} + " if shop_j_parts else ""
            risk_tag = f"·少训险{skip_pct}%" if skip_pct >= 5 else ""
            routes.append({
                "key": f"{route_prefix}_sun_train",
                "sat_family": sat_family,
                "total_ev": tot_ev_j,
                "compact": f"①周六 {sat_str} ➔ ②周日 {shop_j_pre}🏋️留待周日加训(看池机动{risk_tag})",
                "skip_train_prob": round(skip_train_prob, 3),
            })

        def _append_sunday_work_routes(
            sat_key_prefix: str,
            sat_family: str,
            sat_str: str,
            sat_ev: float,
            ps_sun_start: int,
            gold_sun_start: int,
            base_w_gain: int = 0,
            cap_after_sat: Optional[int] = None,
            regen_ps_bonus: int = 0,
            exclude_item_counts: Optional[dict[int, int]] = None,
            note_egg_bought: Optional[bool] = None,
            sat_pre_items: Optional[list] = None,
            sat_ev_override: Optional[float] = None,
            sun_wl_gold_override: Optional[int] = None,
            sun_wh_gold_override: Optional[int] = None,
        ):
            """当周六未执行打工时，周日仍保留轻度打工及（若有急招双倍）重度打工选项；第 1 周商店跨周日不刷新，打完打工进下周一仍可买本周货架。"""
            cap_eff = max(ps_cap, int(cap_after_sat or ps_cap))
            sun_wl_g_eff = sun_wl_keep_gold if sun_wl_gold_override is None else max(0, int(sun_wl_gold_override))
            sun_wh_g_eff = sun_wh_keep_gold if sun_wh_gold_override is None else max(0, int(sun_wh_gold_override))
            sun_wl_short_eff = (
                sun_wl_keep_short
                if sun_wl_gold_override is None
                else f"💼{'🔥急招' if wl_urgent else ''}轻打工(+{sun_wl_g_eff}金)"
            )
            sun_wh_short_eff = (
                sun_wh_keep_short
                if sun_wh_gold_override is None
                else f"🔨{'🔥急招' if wh_urgent else ''}重打工(-25体+{sun_wh_g_eff}金)"
            )
            inv_sw = plan_shop_investments(gold_sun_start, extra_gold_after=sun_wl_g_eff, note_egg_bought=note_egg_bought)
            tot_w_sw = base_w_gain + inv_sw["w_gain"]
            gold_for_pot_sw = gold_sun_start - inv_sw["cost"]

            # 选项 1：周日轻度打工（若周六有轻打工急招，周日仍在）
            pot_sw_l = plan_shop_potions(
                ps_sun_start,
                gold_for_pot_sw,
                extra_w_gain=tot_w_sw,
                cap_override=cap_eff,
                regen_ps_bonus=regen_ps_bonus,
                extra_gold_after=sun_wl_g_eff,
                exclude_item_counts=exclude_item_counts,
                note_egg_bought=note_egg_bought,
            )
            rem_gold_l = gold_for_pot_sw - pot_sw_l["cost"] + sun_wl_g_eff
            end_ps_sw_l = min(cap_eff, int(pot_sw_l["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
            ev_sw_l = round(
                sat_ev + inv_sw["ev"] + sun_wl_keep_ev + pot_sw_l["ev"] + keep_gold_ev(rem_gold_l, note_egg_bought=note_egg_bought, end_ps=end_ps_sw_l),
                1,
            )
            shop_l_parts = [x for x in (inv_sw["str"], pot_sw_l["str"]) if x]
            shop_s_l = f"🛒{'+'.join(shop_l_parts)} + " if shop_l_parts else ""
            compact_sw_l = f"①周六 {sat_str} ➔ ②周日 {shop_s_l}{sun_wl_short_eff}"
            if store_persists_after_sun:
                bud_post_l = gold_sun_start + sun_wl_g_eff
                inv_post_l = plan_shop_investments(bud_post_l, note_egg_bought=note_egg_bought)
                tot_w_post_l = base_w_gain + inv_post_l["w_gain"]
                pot_post_l = plan_shop_potions(
                    ps_sun_start,
                    bud_post_l - inv_post_l["cost"],
                    extra_w_gain=tot_w_post_l,
                    cap_override=cap_eff,
                    regen_ps_bonus=regen_ps_bonus,
                    exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                )
                rem_post_l = bud_post_l - inv_post_l["cost"] - pot_post_l["cost"]
                end_ps_post_l2 = min(cap_eff, int(pot_post_l["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
                ev_post_l = round(
                    sat_ev + inv_post_l["ev"] + sun_wl_keep_ev + pot_post_l["ev"] + keep_gold_ev(rem_post_l, note_egg_bought=note_egg_bought, end_ps=end_ps_post_l2),
                    1,
                )
                if ev_post_l > ev_sw_l + 0.1:
                    ev_sw_l = ev_post_l
                    post_l_parts = [x for x in (inv_post_l["str"], pot_post_l["str"]) if x]
                    post_s_l = f" + 下周一🛒{'+'.join(post_l_parts)}" if post_l_parts else ""
                    compact_sw_l = f"①周六 {sat_str} ➔ ②周日 {sun_wl_short_eff}{post_s_l}"
            route_sw_l = {
                "key": f"{sat_key_prefix}_sun_work_light",
                "sat_family": sat_family,
                "total_ev": ev_sw_l,
                "compact": compact_sw_l,
            }
            if sat_pre_items:
                route_sw_l["sat_pre_items"] = list(sat_pre_items)
            if sat_ev_override is not None:
                route_sw_l["sat_ev"] = sat_ev_override
            routes.append(route_sw_l)

            # 选项 2：若重度打工处于急招 2 倍状态（周六未打工则周日仍在），或龙宫寺攒钱心愿未过死线需冲线，评估周日重打工（严禁 50% 赌狗药放行重打工！）
            if wh_urgent or gold_task_sun_wh_active:
                min_direct_wh_ps = 25 if (gold_task_sun_wh_active and exp_r_dp >= 27) else 40
                can_direct_wh = ps_sun_start >= min_direct_wh_ps
                pot_pre_wh = None
                if not can_direct_wh and ps_sun_start >= 20 and gold_sun_start > 0:
                    pot_try = plan_shop_potions(
                        ps_sun_start,
                        gold_sun_start,
                        extra_w_gain=base_w_gain,
                        cap_override=cap_eff,
                        allow_gamble=False,
                        extra_gold_after=sun_wh_g_eff,
                        exclude_item_counts=exclude_item_counts,
                        note_egg_bought=note_egg_bought,
                    )
                    if ps_sun_start + pot_try["ps_gain"] >= min_direct_wh_ps:
                        pot_pre_wh = pot_try
                if can_direct_wh or pot_pre_wh is not None:
                    best_ev_h = -1e9
                    best_compact_h = ""
                    if can_direct_wh:
                        inv_sw_h = plan_shop_investments(gold_sun_start, extra_gold_after=sun_wh_g_eff, note_egg_bought=note_egg_bought)
                        tot_w_sw_h = base_w_gain + inv_sw_h["w_gain"]
                        gold_for_pot_h = gold_sun_start - inv_sw_h["cost"]
                        ps_after_sun_wh = max(0, ps_sun_start - 25)
                        # 周日先买药(上限截断) ➔ 再重打工(-25体)；只有第 1 周商店跨周一不刷新才支持先重打工再买药
                        pot_sw_h = plan_shop_potions(
                            ps_sun_start,
                            gold_for_pot_h,
                            extra_w_gain=tot_w_sw_h,
                            cap_override=cap_eff,
                            post_ps_delta=-25,
                            regen_ps_bonus=regen_ps_bonus,
                            extra_gold_after=sun_wh_g_eff,
                            exclude_item_counts=exclude_item_counts,
                            note_egg_bought=note_egg_bought,
                        )
                        rem_gold_h = gold_for_pot_h - pot_sw_h["cost"] + sun_wh_g_eff
                        sun_wh_dir_ev = _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=tot_w_sw_h, start_ps=ps_sun_start, cap_override=cap_eff)
                        end_ps_sw_h = min(cap_eff, int(pot_sw_h["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
                        best_ev_h = round(
                            sat_ev + inv_sw_h["ev"] + sun_wh_dir_ev + pot_sw_h["ev"] + keep_gold_ev(rem_gold_h, note_egg_bought=note_egg_bought, end_ps=end_ps_sw_h),
                            1,
                        )
                        shop_h_parts = [x for x in (inv_sw_h["str"], pot_sw_h["str"]) if x]
                        shop_s_h = f"🛒{'+'.join(shop_h_parts)} + " if shop_h_parts else ""
                        best_compact_h = f"①周六 {sat_str} ➔ ②周日 {shop_s_h}{sun_wh_short_eff}"
                        if store_persists_after_sun:
                            bud_post_h = gold_sun_start + sun_wh_g_eff
                            inv_post_h = plan_shop_investments(bud_post_h, note_egg_bought=note_egg_bought)
                            tot_w_post_h = base_w_gain + inv_post_h["w_gain"]
                            pot_post_h = plan_shop_potions(
                                ps_after_sun_wh,
                                bud_post_h - inv_post_h["cost"],
                                extra_w_gain=tot_w_post_h,
                                cap_override=cap_eff,
                                regen_ps_bonus=regen_ps_bonus,
                                exclude_item_counts=exclude_item_counts,
                                note_egg_bought=note_egg_bought,
                            )
                            rem_post_h = bud_post_h - inv_post_h["cost"] - pot_post_h["cost"]
                            sun_wh_dir_post = _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=tot_w_post_h, start_ps=ps_sun_start, cap_override=cap_eff)
                            end_ps_post_h2 = min(cap_eff, int(pot_post_h["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
                            ev_post_h = round(
                                sat_ev + inv_post_h["ev"] + sun_wh_dir_post + pot_post_h["ev"] + keep_gold_ev(rem_post_h, note_egg_bought=note_egg_bought, end_ps=end_ps_post_h2),
                                1,
                            )
                            if ev_post_h > best_ev_h + 0.1:
                                best_ev_h = ev_post_h
                                post_h_parts = [x for x in (inv_post_h["str"], pot_post_h["str"]) if x]
                                post_s_h = f" + 下周一🛒{'+'.join(post_h_parts)}" if post_h_parts else ""
                                best_compact_h = f"①周六 {sat_str} ➔ ②周日 {sun_wh_short_eff}{post_s_h}"
                    if pot_pre_wh is not None:
                        ps_boosted = min(cap_eff, ps_sun_start + pot_pre_wh["ps_gain"])
                        gold_after_pot = gold_sun_start - pot_pre_wh["cost"]
                        inv_after_pot = plan_shop_investments(
                            gold_after_pot + sun_wh_g_eff if store_persists_after_sun else gold_after_pot,
                            extra_gold_after=0 if store_persists_after_sun else sun_wh_g_eff,
                            note_egg_bought=note_egg_bought,
                        )
                        tot_w_ap = base_w_gain + inv_after_pot["w_gain"]
                        sun_wh_dir_ap = _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=tot_w_ap, start_ps=ps_boosted, cap_override=cap_eff)
                        rem_ap = gold_after_pot + sun_wh_g_eff - inv_after_pot["cost"]
                        end_ps_ap = min(cap_eff, max(0, ps_boosted - 25) + max(0, int(regen_ps_bonus or 0)))
                        ev_ap = round(
                            sat_ev + pot_pre_wh["ev"] + inv_after_pot["ev"] + sun_wh_dir_ap + keep_gold_ev(rem_ap, note_egg_bought=note_egg_bought, end_ps=end_ps_ap),
                            1,
                        )
                        if ev_ap > best_ev_h:
                            best_ev_h = ev_ap
                            pre_s = f"🛒{pot_pre_wh['str']} + "
                            post_s = (
                                f" + 下周一🛒{inv_after_pot['str']}"
                                if (store_persists_after_sun and inv_after_pot["cost"] > gold_after_pot)
                                else (f"🛒{inv_after_pot['str']} + " if inv_after_pot["str"] else "")
                            )
                            if post_s.startswith(" + "):
                                best_compact_h = f"①周六 {sat_str} ➔ ②周日 {pre_s}{sun_wh_short_eff}{post_s}"
                            else:
                                best_compact_h = f"①周六 {sat_str} ➔ ②周日 {pre_s}{post_s}{sun_wh_short_eff}"
                    route_sw_h = {
                        "key": f"{sat_key_prefix}_sun_work_heavy",
                        "sat_family": sat_family,
                        "total_ev": best_ev_h,
                        "compact": best_compact_h,
                    }
                    if sat_pre_items:
                        route_sw_h["sat_pre_items"] = list(sat_pre_items)
                    if sat_ev_override is not None:
                        route_sw_h["sat_ev"] = sat_ev_override
                    routes.append(route_sw_h)

        def _eval_sunday_blind_with_dist(
            budget_in: int,
            state_in: dict,
            ps_dist_in: dict[int, float],
            *,
            base_w_gain: int = 0,
            sun_work_gold: Optional[int] = None,
            gasha_disc: bool = False,
            work_consumed: bool = False,
            cap_after_sat: Optional[int] = None,
            inv_already_bought: bool = False,
            pot_already_bought: bool = True,
            regen_ps_bonus: int = 0,
            exclude_item_counts: Optional[dict[int, int]] = None,
            note_egg_bought: Optional[bool] = None,
        ) -> tuple[float, dict]:
            """
            对买药后的体力离散分布 ps_dist_in（含 50% 赌狗药多点分布）精确按 E[f(ps)] 求周日盲盒总期望，
            彻底消除把两点分布坍缩为确定均值 f(E[ps]) 引发的 Jensen 上偏。
            """
            if not ps_dist_in or len(ps_dist_in) <= 1:
                p_only = int(next(iter(ps_dist_in.keys()))) if ps_dist_in else ps
                piv_one = _build_sunday_pivot_ctx(
                    budget_in, base_w_gain, sun_work_gold=sun_work_gold, gasha_disc=gasha_disc,
                    work_consumed=work_consumed, ps_sun_start=p_only, cap_after_sat=cap_after_sat,
                    inv_already_bought=inv_already_bought, pot_already_bought=pot_already_bought,
                    regen_ps_bonus=regen_ps_bonus, exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                )
                _kg_one = keep_gold_ev if state_in is state else None
                blind_one = calc_sunday_blind_gasha_ev(
                    budget_in, state_in, sunday_pivot=piv_one, gasha_discount=gasha_disc, _keep_gold_fn=_kg_one, strategy=strategy, _gasha_profile=gasha_profile
                )
                return float(blind_one["total_ev"]), piv_one
            tot_pr = sum(max(0.0, float(pr)) for pr in ps_dist_in.values())
            exp_tot = 0.0
            rep_piv = None
            best_pr = -1.0
            _kg_dist = keep_gold_ev if state_in is state else None
            for p_k, pr_raw in ps_dist_in.items():
                pr = max(0.0, float(pr_raw)) / max(1e-9, tot_pr)
                if pr <= 0.0:
                    continue
                piv_k = _build_sunday_pivot_ctx(
                    budget_in, base_w_gain, sun_work_gold=sun_work_gold, gasha_disc=gasha_disc,
                    work_consumed=work_consumed, ps_sun_start=int(p_k), cap_after_sat=cap_after_sat,
                    inv_already_bought=inv_already_bought, pot_already_bought=pot_already_bought,
                    regen_ps_bonus=regen_ps_bonus, exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                )
                blind_k = calc_sunday_blind_gasha_ev(
                    budget_in, state_in, sunday_pivot=piv_k, gasha_discount=gasha_disc, _keep_gold_fn=_kg_dist, strategy=strategy, _gasha_profile=gasha_profile
                )
                exp_tot += pr * float(blind_k["total_ev"])
                if pr > best_pr:
                    best_pr = pr
                    rep_piv = piv_k
            return round(exp_tot, 2), (rep_piv or {"inv": {"str": ""}})

        # 路线族 A：遍历周六全部买得起的扭蛋 afford_gashas（最多 3 颗），恢复两步 DP 动作集单调性（Bellman 最优子结构）
        for g_cand in afford_gashas:
            g_cost_c = g_cand["price"]
            g_today_str_base = (
                f"🎰扭蛋{gasha_disc_tag}{g_cand['desc']}"
                if gasha_disc_active
                else f"🎰扭蛋{g_cand['desc']}"
            )
            g_w_gain_c = _estimate_gasha_whistle_gain(int(g_cand["cfg_id"]), state)
            g_cap_sat = max(ps_cap, int(g_cand.get("ps_cap_after", ps_cap)))
            ps_after_sat = max(0, min(g_cap_sat, ps + g_cand["ps_gain"]))
            gold_after_sat_base = gold - g_cost_c + int(g_cand.get("instant_gold", 0) or 0)
            g_regen_sat = int(g_cand.get("regen_ps_bonus", 0) or 0)
            _is_cand_82 = is_note_egg_cfg_id(int(g_cand.get("cfg_id", 0) or 0), state)
            sat_bought_82 = _is_cand_82 or is_note_egg_exhausted(state)
            note_ovr_a = True if sat_bought_82 else None
            # 若周六买下普通/增强 #10151（且此前尚未挂 state:447），周日打工立刻受永久 -60 金影响，连算时同步扣减；
            # 和歌占星超增强 #10151 取消打工减益，绝不扣减周日打工收益！
            sat_triggers_447 = (
                normalize_gashapon_cfg_id(int(g_cand.get("cfg_id", 0) or 0))[0] == 10151
                and int(g_cand.get("upgrade_tier", 0) or 0) < 2
                and not has_work_penalty_447
            )
            sun_wl_gold_a = max(0, sun_wl_keep_gold - 60) if sat_triggers_447 else sun_wl_keep_gold
            sun_wh_gold_a = max(0, sun_wh_keep_gold - 60) if sat_triggers_447 else sun_wh_keep_gold
            state_sun_a = (
                {**state, "note_egg_bought": True}
                if (_is_cand_82 and not is_note_egg_exhausted(state))
                else state
            )
            route_start_a = len(routes)

            # 扭蛋流羽濑川(1029)/春澄(1025)连抽变体：同时保留「不连抽」与「连抽（真扣期望金防周日双花 + 严守 #82 底仓）」，
            # 既真实反映高弹药连抽收益，又 100% 保证 PROP-02 预算单调性；非扭蛋流仅 1 个零开销变体。
            sat_gasha_variants = [("", g_today_str_base, float(g_cand["ev"]), gold_after_sat_base, False)]
            if arch_key_dp == "gacha" and gasha_profile.get("chain_probs"):
                ch_ev_a, ch_cost_a = _eval_gacha_chain_addon(
                    gold_after_sat_base,
                    state,
                    strategy,
                    keep_gold_ev,
                    gasha_profile,
                    gasha_disc=gasha_disc_active,
                    note_egg_bought=note_ovr_a,
                )
                ch_cost_a_i = min(gold_after_sat_base, int(round(ch_cost_a)))
                if ch_ev_a > 0.0 and ch_cost_a_i > 0:
                    sat_gasha_variants.append((
                        "_ch",
                        f"{g_today_str_base}+连抽(-约{ch_cost_a_i}金)",
                        round(float(g_cand["ev"]) + ch_ev_a, 1),
                        gold_after_sat_base - ch_cost_a_i,
                        False,
                    ))
                # A1 专属高弹药连抽：周日走打工回血 (+sun_wl_gold_a) 保障下周 #82 120 金底仓，释放周六满弹药连抽威力
                sat_for_120_a = _get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
                a1_match_gold = 0.0 if (week_no == 3 or (is_bliz_dp and week_no == 5)) else 70.0
                a1_need_120 = max(
                    0,
                    int(round(120.0 - a1_match_gold - sun_wl_gold_a - sat_for_120_a)),
                )
                ch_ev_aw, ch_cost_aw = _eval_gacha_chain_addon(
                    gold_after_sat_base,
                    state,
                    strategy,
                    keep_gold_ev,
                    gasha_profile,
                    gasha_disc=gasha_disc_active,
                    note_egg_bought=note_ovr_a,
                    need_120_override=a1_need_120,
                )
                ch_cost_aw_i = min(gold_after_sat_base, int(round(ch_cost_aw)))
                if ch_ev_aw > ch_ev_a + 0.1 and ch_cost_aw_i > 0:
                    sat_gasha_variants.append((
                        "_chw",
                        f"{g_today_str_base}+满仓连抽(-约{ch_cost_aw_i}金)",
                        round(float(g_cand["ev"]) + ch_ev_aw, 1),
                        gold_after_sat_base - ch_cost_aw_i,
                        True,
                    ))

            for ch_sfx, g_today_str_c, g_sat_ev_c, gold_after_sat, work_only_var in sat_gasha_variants:
                # A1: 周六抽扭蛋 ➔ 周日(先用周日早上现钱买商店高优道具 +) 打工(含周六保留下来的急招双倍！) + 体力药
                _append_sunday_work_routes(
                    f"sat_gasha_{g_cand['idx']}{ch_sfx}", "sat_gasha", g_today_str_c, g_sat_ev_c,
                    ps_after_sat, gold_after_sat, base_w_gain=g_w_gain_c, cap_after_sat=g_cap_sat,
                    regen_ps_bonus=g_regen_sat, note_egg_bought=note_ovr_a,
                    sun_wl_gold_override=(sun_wl_gold_a if sat_triggers_447 else None),
                    sun_wh_gold_override=(sun_wh_gold_a if sat_triggers_447 else None),
                )
                if work_only_var:
                    continue

                # A2: 周六抽扭蛋 ➔ 周日外出野餐/公园划船/后山鹿道 (+ 可选商店高优道具；周六未划船则划船特活保留至周日)
                if (ps_after_sat < rest_check_ps or out_spec_active or is_bliz_dp) and next_week_trains > 0:
                    inv_a2 = plan_shop_investments(gold_after_sat, note_egg_bought=note_ovr_a)
                    tot_w_a2 = g_w_gain_c + inv_a2["w_gain"]
                    rest_gain = min(park_big_rest_ps, max(0, g_cap_sat - ps_after_sat))
                    end_ps_rest_a2 = min(g_cap_sat, ps_after_sat + rest_gain)
                    rest_ev = round(v_ps_delta(ps_after_sat, end_ps_rest_a2, extra_w_gain=tot_w_a2, cap_override=g_cap_sat) - weekend_rest_opp_pen, 1)
                    out_gain = min(park_light_rest_ps, max(0, g_cap_sat - ps_after_sat))
                    end_ps_out_a2 = min(g_cap_sat, ps_after_sat + out_gain)
                    out_ev = round(
                        v_ps_delta(ps_after_sat, end_ps_out_a2, extra_w_gain=tot_w_a2, cap_override=g_cap_sat) + out_base_stat_ev,
                        1,
                    )
                    rem_g_a2 = gold_after_sat - inv_a2["cost"]
                    if is_bliz_dp:
                        rest_keep_a2 = rest_ev + keep_gold_ev(rem_g_a2, note_egg_bought=note_ovr_a, end_ps=end_ps_rest_a2)
                        out_keep_a2 = out_ev + keep_gold_ev(rem_g_a2 + out_gold_gain, note_egg_bought=note_ovr_a, end_ps=end_ps_out_a2)
                        if out_keep_a2 >= rest_keep_a2:
                            sun_act_str = sun_out_no_mate_short
                            ev_a2 = round(g_sat_ev_c + inv_a2["ev"] + out_keep_a2, 1)
                        else:
                            sun_act_str = sun_rest_no_mate_short
                            ev_a2 = round(g_sat_ev_c + inv_a2["ev"] + rest_keep_a2, 1)
                    else:
                        if out_spec_active and (ps_after_sat + park_light_rest_ps >= sched_ctx["safe_ps_floor"]) and out_ev >= rest_ev:
                            sun_act_str = sun_out_no_mate_short
                            sun_r_ev = out_ev
                            end_ps_a2 = end_ps_out_a2
                        else:
                            sun_act_str = sun_rest_no_mate_short
                            sun_r_ev = rest_ev
                            end_ps_a2 = end_ps_rest_a2
                        ev_a2 = round(g_sat_ev_c + inv_a2["ev"] + sun_r_ev + keep_gold_ev(rem_g_a2, note_egg_bought=note_ovr_a, end_ps=end_ps_a2), 1)
                    inv_pre_a2 = f"🛒{inv_a2['str']} + " if inv_a2["str"] else ""
                    routes.append({
                        "key": f"sat_gasha_{g_cand['idx']}{ch_sfx}_sun_rest",
                        "sat_family": "sat_gasha",
                        "total_ev": ev_a2,
                        "compact": f"①周六 {g_today_str_c} ➔ ②周日 {inv_pre_a2}{sun_act_str}",
                    })

                # A3: 资金充裕时，周六抽今日扭蛋 ➔ 周日留钱看池抽盲盒（按 pot["ps_dist"] 真实分布求期望，消除赌狗药 Jensen 上偏）
                pot_a3 = plan_shop_potions(
                    ps_after_sat, gold_after_sat, extra_w_gain=g_w_gain_c, cap_override=g_cap_sat,
                    regen_ps_bonus=g_regen_sat, note_egg_bought=note_ovr_a,
                )
                rem_for_sun_gasha = gold_after_sat - pot_a3["cost"]
                if gold_after_sat >= 60:
                    best_ev_a3 = -1e9
                    best_compact_a3 = ""
                    if rem_for_sun_gasha >= 60:
                        blind_ev_a3, piv_a3 = _eval_sunday_blind_with_dist(
                            rem_for_sun_gasha, state_sun_a, pot_a3["ps_dist"],
                            base_w_gain=g_w_gain_c, sun_work_gold=sun_wl_gold_a, gasha_disc=False,
                            work_consumed=False, cap_after_sat=g_cap_sat, pot_already_bought=True,
                            regen_ps_bonus=g_regen_sat, note_egg_bought=note_ovr_a,
                        )
                        best_ev_a3 = round(g_sat_ev_c + pot_a3["ev"] + blind_ev_a3, 1)
                        pot_pre_a3 = f"🛒{pot_a3['str']} + " if pot_a3["str"] else ""
                        piv_str_a3 = f"(普通池则🛒{piv_a3['inv']['str'].split('(')[0]}+💼打工)" if piv_a3["inv"]["str"] else ""
                        best_compact_a3 = f"①周六 {g_today_str_c} ➔ ②周日 {pot_pre_a3}🎰抽盲盒{piv_str_a3}"
                    # 统一经 _build_sunday_pivot_ctx(pot_already_bought=False) 评估『周日先看池再联合规划 inv+pot』
                    if pot_a3["cost"] > 0 and gold_after_sat >= 60:
                        piv_a3_def = _build_sunday_pivot_ctx(
                            gold_after_sat, g_w_gain_c, sun_work_gold=sun_wl_gold_a, gasha_disc=False,
                            work_consumed=False, ps_sun_start=ps_after_sat, cap_after_sat=g_cap_sat,
                            pot_already_bought=False, regen_ps_bonus=g_regen_sat, note_egg_bought=note_ovr_a,
                        )
                        blind_a3_def = calc_sunday_blind_gasha_ev(
                            gold_after_sat, state_sun_a, sunday_pivot=piv_a3_def, gasha_discount=False,
                            _keep_gold_fn=(keep_gold_ev if state_sun_a is state else None),
                            strategy=strategy,
                            _gasha_profile=gasha_profile,
                        )
                        ev_a3_def = round(g_sat_ev_c + blind_a3_def["total_ev"], 1)
                        if ev_a3_def > best_ev_a3:
                            best_ev_a3 = ev_a3_def
                            best_compact_a3 = f"①周六 {g_today_str_c} ➔ ②周日 🎰先看池抽盲盒(余钱/普通池再🛒{pot_a3['str']}+💼打工)"
                    if best_ev_a3 > -1e8:
                        routes.append({
                            "key": f"sat_gasha_{g_cand['idx']}{ch_sfx}_sun_blind",
                            "sat_family": "sat_gasha",
                            "total_ev": best_ev_a3,
                            "compact": best_compact_a3,
                        })

                # A4: 若周六有街机特级机台/特价或处于小游戏流（周六抽扭蛋未碰街机，特活保留至周日！），评估周日玩街机
                if sun_spec_mg is not None or mg_disc_active or allow_regular_sun_mg:
                    if sun_spec_mg is None and allow_regular_sun_mg:
                        sun_tot_a4, disp_c_a4, sh_a4 = _eval_regular_sun_mg_total(
                            gold_after_sat,
                            ps_after_sat,
                            mg_disc_active,
                            after_sat_mg=False,
                            base_w_gain=g_w_gain_c,
                            cap_override=g_cap_sat,
                            regen_ps_bonus=g_regen_sat,
                            note_egg_bought=note_ovr_a,
                        )
                        if sun_tot_a4 > -1e8:
                            shop_s_a4 = f"🛒{sh_a4} + " if sh_a4 else ""
                            sun_mg_lbl_a4 = f"🎮{mg_disc_tag}周日街机(约{disp_c_a4}金)" if mg_disc_active else f"🎮周日街机(约{disp_c_a4}金)"
                            routes.append({
                                "key": f"sat_gasha_{g_cand['idx']}{ch_sfx}_sun_mg",
                                "sat_family": "sat_gasha",
                                "total_ev": round(g_sat_ev_c + sun_tot_a4, 1),
                                "compact": f"①周六 {g_today_str_c} ➔ ②周日 {shop_s_a4}{sun_mg_lbl_a4}",
                            })
                    else:
                        sun_mg_cost_a4 = sun_spec_mg["price"] if sun_spec_mg is not None else (45 if mg_disc_active else 90)
                        if gold_after_sat >= sun_mg_cost_a4:
                            if sun_spec_mg is not None:
                                sun_mg_ev_a4 = sun_spec_mg["ev"]
                                sun_mg_lbl_a4 = sun_spec_mg["label"]
                            else:
                                sun_mg_ev_a4 = estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                                sun_mg_lbl_a4 = f"🎮{mg_disc_tag}周日街机" if mg_disc_active else "🎮周日街机"
                            rem_after_sun_mg = gold_after_sat - sun_mg_cost_a4
                            inv_a4 = plan_shop_investments(rem_after_sun_mg, note_egg_bought=note_ovr_a)
                            tot_w_a4 = g_w_gain_c + inv_a4["w_gain"]
                            pot_a4 = plan_shop_potions(
                                ps_after_sat, rem_after_sun_mg - inv_a4["cost"], extra_w_gain=tot_w_a4,
                                cap_override=g_cap_sat, regen_ps_bonus=g_regen_sat, note_egg_bought=note_ovr_a,
                            )
                            rem_g_a4 = rem_after_sun_mg - inv_a4["cost"] - pot_a4["cost"]
                            end_ps_a4 = min(g_cap_sat, int(pot_a4["final_ps"]) + g_regen_sat)
                            ev_a4 = round(
                                g_sat_ev_c + sun_mg_ev_a4 + inv_a4["ev"] + pot_a4["ev"] + keep_gold_ev(rem_g_a4, note_egg_bought=note_ovr_a, end_ps=end_ps_a4),
                                1,
                            )
                            shop_a4_parts = [x for x in (inv_a4["str"], pot_a4["str"]) if x]
                            shop_s_a4 = f"🛒{'+'.join(shop_a4_parts)} + " if shop_a4_parts else ""
                            routes.append({
                                "key": f"sat_gasha_{g_cand['idx']}{ch_sfx}_sun_mg",
                                "sat_family": "sat_gasha",
                                "total_ev": ev_a4,
                                "compact": f"①周六 {g_today_str_c} ➔ ②周日 {shop_s_a4}{sun_mg_lbl_a4}",
                            })

                # A5: 2星百目鬼专属 — 周六先拿今日限时高优扭蛋 ➔ 周日留待加训（64×4 联合看池机动）
                _append_sunday_train_joint_route(
                    f"sat_gasha_{g_cand['idx']}{ch_sfx}",
                    "sat_gasha",
                    g_today_str_c,
                    g_sat_ev_c,
                    ps_after_sat,
                    gold_after_sat,
                    base_w_gain=g_w_gain_c,
                    cap_after_sat=g_cap_sat,
                    gasha_disc_sun=False,
                    work_consumed=False,
                    mg_kept_sun=True,
                    regen_ps_bonus=g_regen_sat,
                    note_egg_bought=note_ovr_a,
                )
            for _r_a in routes[route_start_a:]:
                _r_a["sat_card"] = g_cand

        # 路线族 C：遍历周六全部买得起的 3号街机小游戏 afford_mgs（最多 3 台），恢复动作集单调性（Bellman 最优子结构）
        for m_cand in afford_mgs:
            m_cost_c = m_cand["price"]
            m_today_str_c = f"{mg_prefix}{m_cand['desc']}"
            gold_after_mg = gold - m_cost_c
            route_start_c = len(routes)
            # C1: 周六玩街机 ➔ 周日先买商店高优道具(如全器材熟练+15) + 打工(周六未打工，故急招2倍保留至周日！)
            _append_sunday_work_routes(
                f"sat_mg_{m_cand['idx']}", "sat_minigame", m_today_str_c, m_cand["ev"],
                ps, gold_after_mg, base_w_gain=0,
            )

            # C2: 周六玩街机(未碰扭蛋，若周六有扭蛋特价则保留至周日！) ➔ 周日看明牌抽盲盒，普通池则买商店道具+打工
            pot_c2 = plan_shop_potions(ps, gold_after_mg)
            rem_for_sun_g = gold_after_mg - pot_c2["cost"]
            min_gasha_c2 = 30 if gasha_disc_active else 60
            if gold_after_mg >= min_gasha_c2:
                best_ev_c2 = -1e9
                best_compact_c2 = ""
                blind_lbl_c2 = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
                if rem_for_sun_g >= min_gasha_c2:
                    blind_ev_c2, piv_c2 = _eval_sunday_blind_with_dist(
                        rem_for_sun_g, state, pot_c2["ps_dist"],
                        base_w_gain=0, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                        work_consumed=False, cap_after_sat=ps_cap, pot_already_bought=True,
                    )
                    best_ev_c2 = round(m_cand["ev"] + pot_c2["ev"] + blind_ev_c2, 1)
                    pot_pre_c2 = f"🛒{pot_c2['str']} + " if pot_c2["str"] else ""
                    piv_str_c2 = f"(或🛒{piv_c2['inv']['str'].split('(')[0]}+💼打工)" if piv_c2["inv"]["str"] else ""
                    best_compact_c2 = f"①周六 {m_today_str_c} ➔ ②周日 {pot_pre_c2}{blind_lbl_c2}{piv_str_c2}"
                # 统一经 _build_sunday_pivot_ctx(pot_already_bought=False) 联合规划 inv+pot
                if pot_c2["cost"] > 0 and gold_after_mg >= min_gasha_c2:
                    piv_c2_def = _build_sunday_pivot_ctx(
                        gold_after_mg, 0, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                        work_consumed=False, ps_sun_start=ps, pot_already_bought=False,
                    )
                    blind_c2_def = calc_sunday_blind_gasha_ev(
                        gold_after_mg, state, sunday_pivot=piv_c2_def, gasha_discount=gasha_disc_active,
                        _keep_gold_fn=keep_gold_ev,
                        strategy=strategy,
                        _gasha_profile=gasha_profile,
                    )
                    ev_c2_def = round(m_cand["ev"] + blind_c2_def["total_ev"], 1)
                    if ev_c2_def > best_ev_c2:
                        best_ev_c2 = ev_c2_def
                        best_compact_c2 = f"①周六 {m_today_str_c} ➔ ②周日 {blind_lbl_c2}(余钱/普通池再🛒{pot_c2['str']}+💼打工)"
                if best_ev_c2 > -1e8:
                    routes.append({
                        "key": f"sat_mg_{m_cand['idx']}_sun_blind",
                        "sat_family": "sat_minigame",
                        "total_ev": best_ev_c2,
                        "compact": best_compact_c2,
                    })

            if (ps < rest_check_ps or out_spec_active or is_bliz_dp) and next_week_trains > 0:
                inv_c3 = plan_shop_investments(gold_after_mg)
                w_c3 = inv_c3["w_gain"]
                rest_gain_c3 = min(park_big_rest_ps, max(0, ps_cap - ps))
                end_ps_rest_c3 = min(ps_cap, ps + rest_gain_c3)
                rest_ev_c3 = round(v_ps_delta(ps, end_ps_rest_c3, extra_w_gain=w_c3) - weekend_rest_opp_pen, 1)
                out_gain_c3 = min(park_light_rest_ps, max(0, ps_cap - ps))
                end_ps_out_c3 = min(ps_cap, ps + out_gain_c3)
                out_ev_c3 = round(v_ps_delta(ps, end_ps_out_c3, extra_w_gain=w_c3) + out_base_stat_ev, 1)
                rem_g_c3 = gold_after_mg - inv_c3["cost"]
                if is_bliz_dp:
                    rest_keep_c3 = rest_ev_c3 + keep_gold_ev(rem_g_c3, end_ps=end_ps_rest_c3)
                    out_keep_c3 = out_ev_c3 + keep_gold_ev(rem_g_c3 + out_gold_gain, end_ps=end_ps_out_c3)
                    if out_keep_c3 >= rest_keep_c3:
                        sun_act_c3 = sun_out_no_mate_short
                        ev_c3 = round(m_cand["ev"] + inv_c3["ev"] + out_keep_c3, 1)
                    else:
                        sun_act_c3 = sun_rest_no_mate_short
                        ev_c3 = round(m_cand["ev"] + inv_c3["ev"] + rest_keep_c3, 1)
                else:
                    if out_spec_active and (ps + park_light_rest_ps >= sched_ctx["safe_ps_floor"]) and out_ev_c3 >= rest_ev_c3:
                        sun_act_c3 = sun_out_no_mate_short
                        sun_ev_c3 = out_ev_c3
                        end_ps_c3 = end_ps_out_c3
                    else:
                        sun_act_c3 = sun_rest_no_mate_short
                        sun_ev_c3 = rest_ev_c3
                        end_ps_c3 = end_ps_rest_c3
                    ev_c3 = round(m_cand["ev"] + inv_c3["ev"] + sun_ev_c3 + keep_gold_ev(rem_g_c3, end_ps=end_ps_c3), 1)
                inv_pre_c3 = f"🛒{inv_c3['str']} + " if inv_c3["str"] else ""
                routes.append({
                    "key": f"sat_mg_{m_cand['idx']}_sun_rest",
                    "sat_family": "sat_minigame",
                    "total_ev": ev_c3,
                    "compact": f"①周六 {m_today_str_c} ➔ ②周日 {inv_pre_c3}{sun_act_c3}",
                })

            # C3b: 小游戏流专属 — 周六玩街机 ➔ 周日继续玩常规街机（双街机路线，精确联合评价 100% 守恒 PROP-02）
            if allow_regular_sun_mg and gold_after_mg > 0:
                sun_tot_c3b, disp_c_c3b, sh_c3b = _eval_regular_sun_mg_total(
                    gold_after_mg, ps, False, after_sat_mg=True
                )
                if sun_tot_c3b > -1e8:
                    shop_s_c3b = f"🛒{sh_c3b} + " if sh_c3b else ""
                    routes.append({
                        "key": f"sat_mg_{m_cand['idx']}_sun_mg",
                        "sat_family": "sat_minigame",
                        "total_ev": round(m_cand["ev"] + sun_tot_c3b, 1),
                        "compact": f"①周六 {m_today_str_c} ➔ ②周日 {shop_s_c3b}🎮周日街机(约{disp_c_c3b}金)",
                    })

            # C4: 2星百目鬼专属 — 周六先玩今日限时高优街机 ➔ 周日留待加训（64×4 联合看池机动）
            _append_sunday_train_joint_route(
                f"sat_mg_{m_cand['idx']}",
                "sat_minigame",
                m_today_str_c,
                m_cand["ev"],
                ps,
                gold_after_mg,
                base_w_gain=0,
                cap_after_sat=ps_cap,
                gasha_disc_sun=gasha_disc_active,
                work_consumed=False,
                mg_kept_sun=False,
            )
            for _r_c in routes[route_start_c:]:
                _r_c["sat_card"] = m_cand

        # 路线族 B：周六先打工攒钱 ➔ 周日(买高优商店道具 +) 抽盲盒扭蛋 / 玩特活街机 / 寝室休息
        for w_mode, w_info, w_today_g, w_dir_ev_base, w_lbl, w_is_urg in (
            ("light", work_light, wl_today_gold, wl_ev_direct, wl_short, wl_urgent),
            ("heavy", work_heavy, wh_today_gold, wh_ev_direct, wh_short, wh_urgent),
        ):
            ps_after_w_raw = ps + w_info["ps_cost"]
            # 仅重度打工(-25体)要求当场剩余体力 >= 15；轻度打工(0体)任何体力均可执行！
            if w_info["ps_cost"] < 0 and ps_after_w_raw < 15:
                continue
            ps_after_w = min(ps_cap, max(0, ps_after_w_raw) + active_regen_tonight) if active_regen_tonight > 0 else ps_after_w_raw
            gold_after_w = gold + w_today_g
            pot_b = plan_shop_potions(ps_after_w, gold_after_w, regen_ps_bonus=rem_regen_after_tonight)
            budget_sun = gold_after_w - pot_b["cost"]
            # 移除旧顶端一刀切硬剪枝，交由全引擎统一凹势函数 V_ps + 动态金价裁决（保留 B1/B2/B3/B4 完整两步竞争）
            # 周六已打工，故周日若托底再打工则恢复 1 倍基础工资且无急招暴富加成；若周六有扭蛋特价（周六未抽扭蛋），则保留至周日！
            blind_ev_b, _ = _eval_sunday_blind_with_dist(
                budget_sun, state, pot_b["ps_dist"],
                base_w_gain=0, sun_work_gold=sun_wl_after_work_gold, gasha_disc=gasha_disc_active,
                work_consumed=True, cap_after_sat=ps_cap, pot_already_bought=True,
            )
            ev_b = round(w_dir_ev_base + pot_b["ev"] + blind_ev_b, 1)
            pot_part = f"🛒{pot_b['str']} + " if pot_b["str"] else ""
            # 若周六打工后资金充裕(买完商店道具仍够抽周日盲盒)，显式对比『周日先买商店道具(如全器材熟练+15凑满哨子回体)再抽盲盒』
            inv_b_pre = plan_shop_investments(budget_sun)
            min_gasha_b = 30 if gasha_disc_active else 60
            if inv_b_pre["cost"] > 0 and (budget_sun - inv_b_pre["cost"]) >= min_gasha_b:
                w_gain_bi = inv_b_pre["w_gain"]
                pot_bi = plan_shop_potions(ps_after_w, gold_after_w - inv_b_pre["cost"], extra_w_gain=w_gain_bi)
                rem_after_inv_pot = gold_after_w - inv_b_pre["cost"] - pot_bi["cost"]
                if rem_after_inv_pot >= min_gasha_b:
                    blind_ev_bi, _ = _eval_sunday_blind_with_dist(
                        rem_after_inv_pot, state, pot_bi["ps_dist"],
                        base_w_gain=w_gain_bi, sun_work_gold=sun_wl_after_work_gold, gasha_disc=gasha_disc_active,
                        work_consumed=True, cap_after_sat=ps_cap, inv_already_bought=True, pot_already_bought=True,
                    )
                    w_dir_ev_bi = (
                        _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_gain_bi, start_ps=ps)
                        if w_mode == "heavy" else w_dir_ev_base
                    )
                    ev_b_inv = round(
                        w_dir_ev_bi + pot_bi["ev"] + inv_b_pre["ev"] + blind_ev_bi,
                        1,
                    )
                    if ev_b_inv >= ev_b:
                        ev_b = ev_b_inv
                        pot_part = f"🛒{'+'.join(x for x in (pot_bi['str'], inv_b_pre['str']) if x)} + "

            # 补齐 B1「先看盲盒池再买药」双分支（与 A3/C2/D2/E2 严格对齐，防新增药水拉低打工路线 EV）
            if pot_b["cost"] > 0 and gold_after_w >= min_gasha_b:
                piv_b_def = _build_sunday_pivot_ctx(
                    gold_after_w, 0, sun_work_gold=sun_wl_after_work_gold, gasha_disc=gasha_disc_active,
                    work_consumed=True, ps_sun_start=ps_after_w, pot_already_bought=False,
                )
                blind_b_def = calc_sunday_blind_gasha_ev(
                    gold_after_w, state, sunday_pivot=piv_b_def, gasha_discount=gasha_disc_active,
                    _keep_gold_fn=keep_gold_ev,
                    strategy=strategy,
                    _gasha_profile=gasha_profile,
                )
                ev_b_def = round(w_dir_ev_base + blind_b_def["total_ev"], 1)
                if ev_b_def > ev_b:
                    ev_b = ev_b_def
                    pot_part = ""

            blind_lbl_b = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
            routes.append({
                "key": f"sat_work_{w_mode}_sun_blind",
                "sat_family": "sat_work",
                "total_ev": ev_b,
                "compact": f"①周六 {w_lbl} ➔ ②周日 {pot_part}{blind_lbl_b}",
            })

            # B3: 周六打工攒钱 ➔ 周日玩 3号街机（特级/特价，或小游戏流常规周日街机）
            if sun_spec_mg is not None or mg_disc_active or allow_regular_sun_mg:
                if sun_spec_mg is None and allow_regular_sun_mg:
                    recalc_b3 = (
                        (lambda w_g: _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_g, start_ps=ps))
                        if w_mode == "heavy"
                        else None
                    )
                    sun_tot_b3, disp_c_b3, sh_b3 = _eval_regular_sun_mg_total(
                        gold_after_w,
                        ps_after_w,
                        mg_disc_active,
                        after_sat_mg=False,
                        sat_ev_recalc_fn=recalc_b3,
                        sat_ev_base=w_dir_ev_base,
                    )
                    if sun_tot_b3 > -1e8:
                        shop_s_b3 = f"🛒{sh_b3} + " if sh_b3 else ""
                        sun_mg_lbl_b3 = f"🎮{mg_disc_tag}周日街机(约{disp_c_b3}金)" if mg_disc_active else f"🎮周日街机(约{disp_c_b3}金)"
                        routes.append({
                            "key": f"sat_work_{w_mode}_sun_mg",
                            "sat_family": "sat_work",
                            "total_ev": round(w_dir_ev_base + sun_tot_b3, 1),
                            "compact": f"①周六 {w_lbl} ➔ ②周日 {shop_s_b3}{sun_mg_lbl_b3}",
                        })
                else:
                    sun_mg_cost_b3 = sun_spec_mg["price"] if sun_spec_mg is not None else 45
                    if gold_after_w >= sun_mg_cost_b3:
                        if sun_spec_mg is not None:
                            sun_mg_ev_b3 = sun_spec_mg["ev"]
                            sun_mg_lbl_b3 = sun_spec_mg["label"]
                        else:
                            sun_mg_ev_b3 = estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                            sun_mg_lbl_b3 = f"🎮{mg_disc_tag}周日街机(约45金)"
                        rem_after_mg_b3 = gold_after_w - sun_mg_cost_b3
                        inv_b3 = plan_shop_investments(rem_after_mg_b3)
                        w_b3 = inv_b3["w_gain"]
                        pot_b3 = plan_shop_potions(ps_after_w, rem_after_mg_b3 - inv_b3["cost"], extra_w_gain=w_b3)
                        rem_g_b3 = rem_after_mg_b3 - inv_b3["cost"] - pot_b3["cost"]
                        w_dir_ev_b3 = (
                            _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_b3, start_ps=ps)
                            if w_mode == "heavy" else w_dir_ev_base
                        )
                        ev_b3 = round(
                            w_dir_ev_b3 + sun_mg_ev_b3 + inv_b3["ev"] + pot_b3["ev"] + keep_gold_ev(rem_g_b3, end_ps=pot_b3["final_ps"]),
                            1,
                        )
                        shop_b3_parts = [x for x in (inv_b3["str"], pot_b3["str"]) if x]
                        shop_s_b3 = f"🛒{'+'.join(shop_b3_parts)} + " if shop_b3_parts else ""
                        routes.append({
                            "key": f"sat_work_{w_mode}_sun_mg",
                            "sat_family": "sat_work",
                            "total_ev": ev_b3,
                            "compact": f"①周六 {w_lbl} ➔ ②周日 {shop_s_b3}{sun_mg_lbl_b3}",
                        })

            # B2: 周六打工攒钱 ➔ 周日(买商店高优道具 +) 外出野餐/划船特活/后山鹿道补体
            if (ps_after_w < rest_check_ps or out_spec_active or is_bliz_dp) and next_week_trains > 0:
                inv_b2 = plan_shop_investments(gold_after_w)
                w_b2 = inv_b2["w_gain"]
                w_dir_ev_b2 = (
                    _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_b2, start_ps=ps)
                    if w_mode == "heavy" else w_dir_ev_base
                )
                sun_rest_gain = min(park_big_rest_ps, max(0, ps_cap - ps_after_w))
                end_ps_rest_b2 = min(ps_cap, ps_after_w + sun_rest_gain)
                sun_rest_ev = v_ps_delta(ps_after_w, end_ps_rest_b2, extra_w_gain=w_b2) - weekend_rest_opp_pen
                sun_out_gain = min(park_light_rest_ps, max(0, ps_cap - ps_after_w))
                end_ps_out_b2 = min(ps_cap, ps_after_w + sun_out_gain)
                sun_out_ev = v_ps_delta(ps_after_w, end_ps_out_b2, extra_w_gain=w_b2) + out_base_stat_ev
                rem_g_b2 = gold_after_w - inv_b2["cost"]
                if is_bliz_dp:
                    rest_keep_b2 = sun_rest_ev + keep_gold_ev(rem_g_b2, end_ps=end_ps_rest_b2)
                    out_keep_b2 = sun_out_ev + keep_gold_ev(rem_g_b2 + out_gold_gain, end_ps=end_ps_out_b2)
                    if out_keep_b2 >= rest_keep_b2:
                        sun_act_b2 = sun_out_no_mate_short
                        ev_b2 = round(w_dir_ev_b2 + inv_b2["ev"] + out_keep_b2, 1)
                    else:
                        sun_act_b2 = sun_rest_no_mate_short
                        ev_b2 = round(w_dir_ev_b2 + inv_b2["ev"] + rest_keep_b2, 1)
                else:
                    if out_spec_active and (ps_after_w + park_light_rest_ps >= sched_ctx["safe_ps_floor"]) and sun_out_ev >= sun_rest_ev:
                        sun_act_b2 = sun_out_no_mate_short
                        sun_r_ev_b2 = sun_out_ev
                        end_ps_b2 = end_ps_out_b2
                    else:
                        sun_act_b2 = sun_rest_no_mate_short
                        sun_r_ev_b2 = sun_rest_ev
                        end_ps_b2 = end_ps_rest_b2
                    ev_b2 = round(w_dir_ev_b2 + inv_b2["ev"] + sun_r_ev_b2 + keep_gold_ev(rem_g_b2, end_ps=end_ps_b2), 1)
                inv_pre_b2 = f"🛒{inv_b2['str']} + " if inv_b2["str"] else ""
                routes.append({
                    "key": f"sat_work_{w_mode}_sun_rest",
                    "sat_family": "sat_work",
                    "total_ev": ev_b2,
                    "compact": f"①周六 {w_lbl} ➔ ②周日 {inv_pre_b2}{sun_act_b2}",
                })

            # B5: 龙宫寺攒钱心愿期 — 周六打工 ➔ 周日再补一次重打工冲刺达标线（尤其在 state:447 轻打工归零时救命冲过 580 金悬崖）
            if gold_task_sun_wh_active and sun_wh_after_work_gold > 0:
                min_b5_ps = 25 if exp_r_dp >= 27 else 40
                can_direct_b5 = ps_after_w >= min_b5_ps
                pot_pre_b5 = None
                if not can_direct_b5 and ps_after_w >= 20 and gold_after_w > 0:
                    pot_try_b5 = plan_shop_potions(
                        ps_after_w,
                        gold_after_w,
                        allow_gamble=False,
                        extra_gold_after=sun_wh_after_work_gold,
                    )
                    if ps_after_w + pot_try_b5["ps_gain"] >= min_b5_ps:
                        pot_pre_b5 = pot_try_b5
                best_ev_b5 = -1e9
                best_compact_b5 = ""
                sun_wh_b5_short = f"🔨重打工(-25体+{sun_wh_after_work_gold}金)"
                if can_direct_b5:
                    inv_b5 = plan_shop_investments(gold_after_w, extra_gold_after=sun_wh_after_work_gold)
                    w_b5 = inv_b5["w_gain"]
                    gold_for_pot_b5 = gold_after_w - inv_b5["cost"]
                    pot_b5 = plan_shop_potions(
                        ps_after_w,
                        gold_for_pot_b5,
                        extra_w_gain=w_b5,
                        post_ps_delta=-25,
                        extra_gold_after=sun_wh_after_work_gold,
                    )
                    rem_g_b5 = gold_for_pot_b5 - pot_b5["cost"] + sun_wh_after_work_gold
                    w_dir_ev_b5 = (
                        _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_b5, start_ps=ps)
                        if w_mode == "heavy"
                        else w_dir_ev_base
                    )
                    sun_wh_ev_b5 = _calc_wh_dir_ev(0, False, extra_w_gain=w_b5, start_ps=ps_after_w)
                    best_ev_b5 = round(
                        w_dir_ev_b5 + inv_b5["ev"] + pot_b5["ev"] + sun_wh_ev_b5 + keep_gold_ev(rem_g_b5, end_ps=pot_b5["final_ps"]),
                        1,
                    )
                    shop_b5_parts = [x for x in (inv_b5["str"], pot_b5["str"]) if x]
                    shop_s_b5 = f"🛒{'+'.join(shop_b5_parts)} + " if shop_b5_parts else ""
                    best_compact_b5 = f"①周六 {w_lbl} ➔ ②周日 {shop_s_b5}{sun_wh_b5_short}"
                if pot_pre_b5 is not None:
                    ps_boost_b5 = min(ps_cap, ps_after_w + pot_pre_b5["ps_gain"])
                    gold_after_pot_b5 = gold_after_w - pot_pre_b5["cost"]
                    inv_ap_b5 = plan_shop_investments(gold_after_pot_b5, extra_gold_after=sun_wh_after_work_gold)
                    w_ap_b5 = inv_ap_b5["w_gain"]
                    w_dir_ap_b5 = (
                        _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_ap_b5, start_ps=ps)
                        if w_mode == "heavy"
                        else w_dir_ev_base
                    )
                    sun_wh_ap_b5 = _calc_wh_dir_ev(0, False, extra_w_gain=w_ap_b5, start_ps=ps_boost_b5)
                    rem_ap_b5 = gold_after_pot_b5 + sun_wh_after_work_gold - inv_ap_b5["cost"]
                    ev_ap_b5 = round(
                        w_dir_ap_b5 + pot_pre_b5["ev"] + inv_ap_b5["ev"] + sun_wh_ap_b5 + keep_gold_ev(rem_ap_b5, end_ps=max(0, ps_boost_b5 - 25)),
                        1,
                    )
                    if ev_ap_b5 > best_ev_b5:
                        best_ev_b5 = ev_ap_b5
                        ap_parts_b5 = [x for x in (pot_pre_b5["str"], inv_ap_b5["str"]) if x]
                        best_compact_b5 = f"①周六 {w_lbl} ➔ ②周日 🛒{'+'.join(ap_parts_b5)} + {sun_wh_b5_short}"
                if best_ev_b5 > -1e8:
                    routes.append({
                        "key": f"sat_work_{w_mode}_sun_work_heavy",
                        "sat_family": "sat_work",
                        "total_ev": best_ev_b5,
                        "compact": best_compact_b5,
                    })

            # B4: 2星百目鬼专属 — 周六先打工攒钱 ➔ 周日留待加训（适合周六训练烂池重刷，或先拿急招/攒钱买药后周日满血加训）
            _append_sunday_train_joint_route(
                f"sat_work_{w_mode}",
                "sat_work",
                w_lbl,
                w_dir_ev_base,
                ps_after_w,
                gold_after_w,
                base_w_gain=0,
                cap_after_sat=ps_cap,
                gasha_disc_sun=gasha_disc_active,
                work_consumed=True,
                mg_kept_sun=True,
                sat_ev_recalc_fn=(
                    (lambda w_g: _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_g, start_ps=ps))
                    if w_mode == "heavy"
                    else None
                ),
            )

        # 路线族 D：周六公园划船特活/多人划船/雪原后山鹿道（或极低体无药时的外出野餐）➔ 周日打工或抽盲盒
        # 注意：『①周六 🧺外出野餐 ➔ ②周日 💼打工』在博弈上恒被『①周六 💼打工 ➔ ②周日 看池机动/野餐』严格支配（周六打工能让周日早上多握60~90金看新扭蛋池！）
        if (ps < rest_check_ps or out_spec_active or is_bliz_dp) and next_week_trains > 0:
            sat_rest_candidates = []
            ps_cap_sat = max(ps_cap, int(ps))
            if ps < rest_check_ps:
                sat_rest_candidates.append(
                    ("rest", rest_short, min(park_big_rest_ps + rest_mates * 20, max(0, ps_cap_sat - ps)), rest_mates * rest_mate_bond_ev - weekend_rest_opp_pen, 0)
                )
            if is_bliz_dp or out_mates > 0 or out_spec_active:
                sat_rest_candidates.append(
                    ("out", out_short, min(park_light_rest_ps, max(0, ps_cap_sat - ps)), out_base_stat_ev + out_mates * mate_stat_10_ev, out_gold_gain)
                )
            for r_key, r_lbl, r_gain, r_mate_ev, r_gold_gain in sat_rest_candidates:
                ps_after_r = min(ps_cap_sat, ps + r_gain)
                gold_after_r = gold + r_gold_gain
                r_ps_ev = v_ps_delta(ps, ps_after_r)
                sat_r_ev = round(r_ps_ev + r_mate_ev, 1)

                # D1: 仅外出散心/后山鹿道允许接周日打工（周六寝室休息接周日打工恒不如周六先打工拿钱看周日池）
                if r_key != "rest":
                    _append_sunday_work_routes(
                        f"sat_{r_key}", "sat_rest", r_lbl, sat_r_ev,
                        ps_after_r, gold_after_r, base_w_gain=0,
                    )

                # D2: 周六散心/休息 ➔ 周日抽盲盒扭蛋（补齐「先看盲盒池再买药」双分支，严格对齐 A3/C2/E2）
                min_gasha_d2 = 30 if gasha_disc_active else 60
                if gold_after_r >= min_gasha_d2:
                    pot_d2 = plan_shop_potions(ps_after_r, gold_after_r)
                    rem_g_d2 = gold_after_r - pot_d2["cost"]
                    best_ev_d2 = -1e9
                    best_compact_d2 = ""
                    blind_lbl_d2 = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
                    if rem_g_d2 >= min_gasha_d2:
                        blind_ev_d2, _ = _eval_sunday_blind_with_dist(
                            rem_g_d2, state, pot_d2["ps_dist"],
                            base_w_gain=0, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                            work_consumed=False, cap_after_sat=ps_cap_sat, pot_already_bought=True,
                        )
                        best_ev_d2 = round(sat_r_ev + pot_d2["ev"] + blind_ev_d2, 1)
                        pot_pre_d2 = f"🛒{pot_d2['str']} + " if pot_d2["str"] else ""
                        best_compact_d2 = f"①周六 {r_lbl} ➔ ②周日 {pot_pre_d2}{blind_lbl_d2}"
                    if pot_d2["cost"] > 0 and gold_after_r >= min_gasha_d2:
                        piv_d2_def = _build_sunday_pivot_ctx(
                            gold_after_r, 0, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                            work_consumed=False, ps_sun_start=ps_after_r, cap_after_sat=ps_cap_sat,
                            pot_already_bought=False,
                        )
                        blind_d2_def = calc_sunday_blind_gasha_ev(
                            gold_after_r, state, sunday_pivot=piv_d2_def, gasha_discount=gasha_disc_active,
                            _keep_gold_fn=keep_gold_ev,
                            strategy=strategy,
                            _gasha_profile=gasha_profile,
                        )
                        ev_d2_def = round(sat_r_ev + blind_d2_def["total_ev"], 1)
                        if ev_d2_def > best_ev_d2:
                            best_ev_d2 = ev_d2_def
                            best_compact_d2 = (
                                f"①周六 {r_lbl} ➔ ②周日 {blind_lbl_d2}(余钱/普通池再🛒{pot_d2['str']}+💼打工)"
                            )
                    if best_ev_d2 > -1e8:
                        routes.append({
                            "key": f"sat_{r_key}_sun_blind",
                            "sat_family": "sat_rest",
                            "total_ev": best_ev_d2,
                            "compact": best_compact_d2,
                        })

                # D3: 周六散心/休息 ➔ 周日玩特活/打折街机（或小游戏流常规周日街机）
                if sun_spec_mg is not None or mg_disc_active or allow_regular_sun_mg:
                    if sun_spec_mg is None and allow_regular_sun_mg:
                        sun_tot_d3, disp_c_d3, sh_d3 = _eval_regular_sun_mg_total(
                            gold_after_r, ps_after_r, mg_disc_active, after_sat_mg=False, cap_override=ps_cap_sat
                        )
                        if sun_tot_d3 > -1e8:
                            shop_s_d3 = f"🛒{sh_d3} + " if sh_d3 else ""
                            sun_mg_lbl_d3 = f"🎮{mg_disc_tag}周日街机(约{disp_c_d3}金)" if mg_disc_active else f"🎮周日街机(约{disp_c_d3}金)"
                            routes.append({
                                "key": f"sat_{r_key}_sun_mg",
                                "sat_family": "sat_rest",
                                "total_ev": round(sat_r_ev + sun_tot_d3, 1),
                                "compact": f"①周六 {r_lbl} ➔ ②周日 {shop_s_d3}{sun_mg_lbl_d3}",
                            })
                    else:
                        sun_mg_cost_d3 = sun_spec_mg["price"] if sun_spec_mg is not None else 45
                        if gold_after_r >= sun_mg_cost_d3:
                            if sun_spec_mg is not None:
                                sun_mg_ev_d3 = sun_spec_mg["ev"]
                                sun_mg_lbl_d3 = sun_spec_mg["label"]
                            else:
                                sun_mg_ev_d3 = estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                                sun_mg_lbl_d3 = f"🎮{mg_disc_tag}周日街机(约45金)"
                            rem_after_mg_d3 = gold_after_r - sun_mg_cost_d3
                            inv_d3 = plan_shop_investments(rem_after_mg_d3)
                            pot_d3 = plan_shop_potions(ps_after_r, rem_after_mg_d3 - inv_d3["cost"], extra_w_gain=inv_d3["w_gain"], cap_override=ps_cap_sat)
                            rem_g_d3 = rem_after_mg_d3 - inv_d3["cost"] - pot_d3["cost"]
                            ev_d3 = round(
                                sat_r_ev + sun_mg_ev_d3 + inv_d3["ev"] + pot_d3["ev"] + keep_gold_ev(rem_g_d3, end_ps=pot_d3["final_ps"]),
                                1,
                            )
                            shop_d3_parts = [x for x in (inv_d3["str"], pot_d3["str"]) if x]
                            shop_s_d3 = f"🛒{'+'.join(shop_d3_parts)} + " if shop_d3_parts else ""
                            routes.append({
                                "key": f"sat_{r_key}_sun_mg",
                                "sat_family": "sat_rest",
                                "total_ev": ev_d3,
                                "compact": f"①周六 {r_lbl} ➔ ②周日 {shop_s_d3}{sun_mg_lbl_d3}",
                            })

                # D4: 2星百目鬼专属 — 周六先划船/野餐/后山鹿道补体避险 ➔ 周日满血留待加训（64×4 联合看池机动；划船已消耗时周日不再重复吃双倍特活）
                _append_sunday_train_joint_route(
                    f"sat_{r_key}",
                    "sat_rest",
                    r_lbl,
                    sat_r_ev,
                    ps_after_r,
                    gold_after_r,
                    base_w_gain=0,
                    cap_after_sat=ps_cap_sat,
                    gasha_disc_sun=gasha_disc_active,
                    work_consumed=False,
                    mg_kept_sun=True,
                    out_consumed=(r_key == "out"),
                )

        # 路线族 E：百目鬼『周末加训』(weekend_train=true) — 周六 0 金执行加训(耗体-80%)，且 100% 保留周六全部外出特活/特价/急招至周日！
        if has_weekend_train and scored_sat_trains:
            card_to_cfg_wk = state.get("supactor_card_to_cfg", {})
            cur_w_tram = int(state.get("supactor_trammel", {}).get(11004, 0))
            step_w_tram = 20 if 421 in state.get("active_states", set()) else 13

            for t_item in scored_sat_trains:
                t_idx = t_item["idx"]
                t_cmd = t_item["cmd"]
                ps_delta = int(t_cmd.get("ps", 0))
                t_fail_sat = int(t_cmd.get("fail_rate", 0) or 0)
                whistle_unmaxed_on_t = (
                    cur_w_tram < 100
                    and any(
                        card_to_cfg_wk.get(sc["card_id"], sc["card_id"]) == 11004 and sc.get("val", 0) < 2
                        for sc in (t_cmd.get("sup_cards") or [])
                    )
                )
                t_w_gain = step_w_tram if whistle_unmaxed_on_t else 0
                ps_lbl_t = f"+{ps_delta}体" if ps_delta > 0 else f"{ps_delta}体"
                fail_lbl_sat = f"·⚠️{t_fail_sat}%失败" if t_fail_sat > 0 else ""
                sat_fam_key = f"sat_train_{t_idx}"

                base_non_ps_0 = float(t_item.get("non_ps_score", t_item["score"]))
                ps_after_0 = max(0, min(ps_cap, ps + ps_delta))
                sat_t_ev_0 = round(base_non_ps_0 + v_ps_delta(ps, ps_after_0, extra_w_gain=t_w_gain), 1)
                sat_variants: list[dict] = [
                    {
                        "key_sfx": "",
                        "ps_after_t": ps_after_0,
                        "gold_after_t": gold,
                        "sat_base_non_ps": base_non_ps_0,
                        "sat_t_ev": sat_t_ev_0,
                        "sat_single_ev": None,
                        "sat_t_str": f"🏋️加训【{t_item['name']}】({ps_lbl_t}{fail_lbl_sat})",
                        "sat_pre_counts": None,
                        "sat_pre_items": [],
                    }
                ]

                # 若当前体力低于 50（带失败率）或低于望月透/克拉丽丝精力被动线，显式展开「周六先喝稳药再加训」候选分支，
                # 直接参与 E1~E4 全两天联合 DP 精确对比（既抓先喝酸奶白赚 +26 EV 被动，也在资金紧张留给 #82 彩蛋时自动让位）
                sat_targets: list[tuple[int, str]] = []
                if t_fail_sat > 0 and ps < 50:
                    sat_targets.append((50, "周六加训低体防炸"))
                for th_ps, th_lbl in lineup_ps_bonus_thresholds:
                    if ps < th_ps:
                        pfx = (
                            f"周六加训防炸+{th_lbl}"
                            if (t_fail_sat > 0 and ps < 50 <= th_ps)
                            else f"周六加训激活{th_lbl}"
                        )
                        sat_targets.append((th_ps, pfx))
                if sat_targets and gold > 0:
                    for cand_i, res_sat in enumerate(
                        _collect_safe_pre_drink_candidates(ps, sat_targets, gold)
                    ):
                        ps_before_var = min(ps_cap, ps + res_sat["ps_gain"])
                        lifted_non_ps_var = _get_lifted_train_non_ps(t_item, ps_before_var)
                        if lifted_non_ps_var <= base_non_ps_0 + 0.05:
                            continue
                        ps_res_after = max(0, min(ps_cap, ps_before_var + ps_delta))
                        gold_res_after = gold - res_sat["cost"]
                        res_base_non_ps = lifted_non_ps_var + res_sat["stat_ev"]
                        res_t_ev = round(res_base_non_ps + v_ps_delta(ps, ps_res_after, extra_w_gain=t_w_gain), 1)
                        res_gold_opp = keep_gold_ev(gold) - keep_gold_ev(max(0, gold_res_after))
                        fail_lbl_var = f"·⚠️{t_fail_sat}%失败" if (t_fail_sat > 0 and ps_before_var < 50) else ""
                        sat_variants.append(
                            {
                                "key_sfx": f"_pre{cand_i}",
                                "ps_after_t": ps_res_after,
                                "gold_after_t": gold_res_after,
                                "sat_base_non_ps": res_base_non_ps,
                                "sat_t_ev": res_t_ev,
                                "sat_single_ev": round(res_t_ev - res_gold_opp, 1),
                                "sat_t_str": f"🛒{res_sat['str']} + 🏋️加训【{t_item['name']}】({ps_lbl_t}{fail_lbl_var})",
                                "sat_pre_counts": res_sat["counts"],
                                "sat_pre_items": res_sat["items"],
                            }
                        )

                for var_s in sat_variants:
                    ps_after_t = var_s["ps_after_t"]
                    gold_after_t = var_s["gold_after_t"]
                    sat_base_non_ps = var_s["sat_base_non_ps"]
                    sat_t_ev = var_s["sat_t_ev"]
                    sat_t_str = var_s["sat_t_str"]
                    sat_pre_counts = var_s["sat_pre_counts"]
                    sat_pre_items = var_s["sat_pre_items"]
                    sat_single_ev_ov = var_s["sat_single_ev"]
                    sat_key_pfx = f"{sat_fam_key}{var_s['key_sfx']}"

                    # E1: 周六加训 ➔ 周日(买商店高优道具 +) 轻度打工 / 急招重度打工(周六未打工，急招2倍100%保留！) + 体力药
                    _append_sunday_work_routes(
                        sat_key_pfx,
                        sat_fam_key,
                        sat_t_str,
                        sat_t_ev,
                        ps_after_t,
                        gold_after_t,
                        base_w_gain=t_w_gain,
                        exclude_item_counts=sat_pre_counts,
                        sat_pre_items=sat_pre_items,
                        sat_ev_override=sat_single_ev_ov,
                    )

                    # E2: 周六加训(0金消耗，且扭蛋5折/8折特价100%保留至周日！) ➔ 周日看明牌抽盲盒(普通池则转买商店道具+打工)
                    pot_e2 = plan_shop_potions(
                        ps_after_t, gold_after_t, extra_w_gain=t_w_gain, exclude_item_counts=sat_pre_counts
                    )
                    rem_for_sun_e2 = gold_after_t - pot_e2["cost"]
                    min_gasha_e2 = 30 if gasha_disc_active else 60
                    high_gasha_e2 = 50 if gasha_disc_active else 100
                    if gold_after_t >= min_gasha_e2:
                        best_ev_e2 = -1e9
                        best_compact_e2 = ""
                        blind_lbl_e2 = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
                        if rem_for_sun_e2 >= min_gasha_e2:
                            blind_ev_e2, piv_e2 = _eval_sunday_blind_with_dist(
                                rem_for_sun_e2, state, pot_e2["ps_dist"],
                                base_w_gain=t_w_gain, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                                work_consumed=False, cap_after_sat=ps_cap, pot_already_bought=True,
                            )
                            best_ev_e2 = round(sat_t_ev + pot_e2["ev"] + blind_ev_e2, 1)
                            pot_pre_e2 = f"🛒{pot_e2['str']} + " if pot_e2["str"] else ""
                            piv_str_e2 = f"(或🛒{piv_e2['inv']['str'].split('(')[0]}+💼打工)" if piv_e2["inv"]["str"] else ""
                            best_compact_e2 = f"①周六 {sat_t_str} ➔ ②周日 {pot_pre_e2}{blind_lbl_e2}{piv_str_e2}"

                            # 资金宽裕时，同步对比『先买商店高优投资(如全器材熟练度)再抽周日盲盒』
                            inv_e2_pre = plan_shop_investments(rem_for_sun_e2)
                            if inv_e2_pre["cost"] > 0 and (rem_for_sun_e2 - inv_e2_pre["cost"]) >= min_gasha_e2:
                                tot_w_e2i = t_w_gain + inv_e2_pre["w_gain"]
                                pot_e2i = plan_shop_potions(
                                    ps_after_t,
                                    gold_after_t - inv_e2_pre["cost"],
                                    extra_w_gain=tot_w_e2i,
                                    exclude_item_counts=sat_pre_counts,
                                )
                                rem_after_e2i = gold_after_t - inv_e2_pre["cost"] - pot_e2i["cost"]
                                if rem_after_e2i >= min_gasha_e2:
                                    blind_ev_e2i, _ = _eval_sunday_blind_with_dist(
                                        rem_after_e2i, state, pot_e2i["ps_dist"],
                                        base_w_gain=tot_w_e2i, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                                        work_consumed=False, cap_after_sat=ps_cap, inv_already_bought=True, pot_already_bought=True,
                                    )
                                    sat_ps_e2i = v_ps_delta(ps, ps_after_t, extra_w_gain=tot_w_e2i)
                                    sat_t_ev_e2i = round(sat_base_non_ps + sat_ps_e2i, 1)
                                    ev_e2i = round(
                                        sat_t_ev_e2i
                                        + pot_e2i["ev"]
                                        + inv_e2_pre["ev"]
                                        + blind_ev_e2i,
                                        1,
                                    )
                                    if ev_e2i >= best_ev_e2:
                                        best_ev_e2 = ev_e2i
                                        shop_e2i = "+".join(x for x in (pot_e2i["str"], inv_e2_pre["str"]) if x)
                                        best_compact_e2 = f"①周六 {sat_t_str} ➔ ②周日 🛒{shop_e2i} + {blind_lbl_e2}"

                        # 统一经 _build_sunday_pivot_ctx(pot_already_bought=False) 联合规划 inv+pot，消除外部覆写补丁
                        if pot_e2["cost"] > 0 and gold_after_t >= min_gasha_e2:
                            piv_e2_def = _build_sunday_pivot_ctx(
                                gold_after_t, t_w_gain, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                                work_consumed=False, ps_sun_start=ps_after_t, pot_already_bought=False,
                                exclude_item_counts=sat_pre_counts,
                            )
                            blind_e2_def = calc_sunday_blind_gasha_ev(
                                gold_after_t, state, sunday_pivot=piv_e2_def, gasha_discount=gasha_disc_active,
                                _keep_gold_fn=keep_gold_ev,
                                strategy=strategy,
                                _gasha_profile=gasha_profile,
                            )
                            ev_e2_def = round(sat_t_ev + blind_e2_def["total_ev"], 1)
                            if ev_e2_def > best_ev_e2:
                                best_ev_e2 = ev_e2_def
                                best_compact_e2 = (
                                    f"①周六 {sat_t_str} ➔ ②周日 {blind_lbl_e2}(余钱/普通池再🛒{pot_e2['str']}+💼打工)"
                                )
                        if best_ev_e2 > -1e8:
                            route_e2 = {
                                "key": f"{sat_key_pfx}_sun_blind",
                                "sat_family": sat_fam_key,
                                "total_ev": best_ev_e2,
                                "compact": best_compact_e2,
                            }
                            if sat_pre_items:
                                route_e2["sat_pre_items"] = list(sat_pre_items)
                            if sat_single_ev_ov is not None:
                                route_e2["sat_ev"] = sat_single_ev_ov
                            routes.append(route_e2)

                    # E3: 周六加训 ➔ 周日玩特活/打折街机（或小游戏流常规周日街机）
                    if sun_spec_mg is not None or mg_disc_active or allow_regular_sun_mg:
                        if sun_spec_mg is None and allow_regular_sun_mg:
                            sun_tot_e3, disp_c_e3, sh_e3 = _eval_regular_sun_mg_total(
                                gold_after_t,
                                ps_after_t,
                                mg_disc_active,
                                after_sat_mg=False,
                                base_w_gain=t_w_gain,
                                exclude_item_counts=sat_pre_counts,
                            )
                            if sun_tot_e3 > -1e8:
                                shop_s_e3 = f"🛒{sh_e3} + " if sh_e3 else ""
                                sun_mg_lbl_e3 = f"🎮{mg_disc_tag}周日街机(约{disp_c_e3}金)" if mg_disc_active else f"🎮周日街机(约{disp_c_e3}金)"
                                route_e3 = {
                                    "key": f"{sat_key_pfx}_sun_mg",
                                    "sat_family": sat_fam_key,
                                    "total_ev": round(sat_t_ev + sun_tot_e3, 1),
                                    "compact": f"①周六 {sat_t_str} ➔ ②周日 {shop_s_e3}{sun_mg_lbl_e3}",
                                }
                                if sat_pre_items:
                                    route_e3["sat_pre_items"] = list(sat_pre_items)
                                if sat_single_ev_ov is not None:
                                    route_e3["sat_ev"] = sat_single_ev_ov
                                routes.append(route_e3)
                        else:
                            sun_mg_cost_e3 = sun_spec_mg["price"] if sun_spec_mg is not None else 45
                            if gold_after_t >= sun_mg_cost_e3:
                                if sun_spec_mg is not None:
                                    sun_mg_ev_e3 = sun_spec_mg["ev"]
                                    sun_mg_lbl_e3 = sun_spec_mg["label"]
                                else:
                                    sun_mg_ev_e3 = estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                                    sun_mg_lbl_e3 = f"🎮{mg_disc_tag}周日街机(约45金)"
                                rem_after_mg_e3 = gold_after_t - sun_mg_cost_e3
                                inv_e3 = plan_shop_investments(rem_after_mg_e3)
                                tot_w_e3 = t_w_gain + inv_e3["w_gain"]
                                pot_e3 = plan_shop_potions(
                                    ps_after_t,
                                    rem_after_mg_e3 - inv_e3["cost"],
                                    extra_w_gain=tot_w_e3,
                                    exclude_item_counts=sat_pre_counts,
                                )
                                rem_g_e3 = rem_after_mg_e3 - inv_e3["cost"] - pot_e3["cost"]
                                ev_e3 = round(
                                    sat_t_ev
                                    + sun_mg_ev_e3
                                    + inv_e3["ev"]
                                    + pot_e3["ev"]
                                    + keep_gold_ev(rem_g_e3, end_ps=pot_e3["final_ps"]),
                                    1,
                                )
                                shop_e3_parts = [x for x in (inv_e3["str"], pot_e3["str"]) if x]
                                shop_s_e3 = f"🛒{'+'.join(shop_e3_parts)} + " if shop_e3_parts else ""
                                route_e3 = {
                                    "key": f"{sat_key_pfx}_sun_mg",
                                    "sat_family": sat_fam_key,
                                    "total_ev": ev_e3,
                                    "compact": f"①周六 {sat_t_str} ➔ ②周日 {shop_s_e3}{sun_mg_lbl_e3}",
                                }
                                if sat_pre_items:
                                    route_e3["sat_pre_items"] = list(sat_pre_items)
                                if sat_single_ev_ov is not None:
                                    route_e3["sat_ev"] = sat_single_ev_ov
                                routes.append(route_e3)

                    # E4: 周六加训(划船特活100%保留至周日！) ➔ 周日外出野餐/划船特活/后山鹿道补体
                    if (ps_after_t < rest_check_ps or out_spec_active or is_bliz_dp) and next_week_trains > 0:
                        inv_e4 = plan_shop_investments(gold_after_t)
                        tot_w_e4 = t_w_gain + inv_e4["w_gain"]
                        rest_gain_e4 = min(park_big_rest_ps, max(0, ps_cap - ps_after_t))
                        end_ps_rest_e4 = min(ps_cap, ps_after_t + rest_gain_e4)
                        rest_ev_e4 = round(
                            v_ps_delta(ps_after_t, end_ps_rest_e4, extra_w_gain=tot_w_e4) - weekend_rest_opp_pen,
                            1,
                        )
                        out_gain_e4 = min(park_light_rest_ps, max(0, ps_cap - ps_after_t))
                        end_ps_out_e4 = min(ps_cap, ps_after_t + out_gain_e4)
                        out_ev_e4 = round(
                            v_ps_delta(ps_after_t, end_ps_out_e4, extra_w_gain=tot_w_e4) + out_base_stat_ev,
                            1,
                        )
                        rem_g_e4 = gold_after_t - inv_e4["cost"]
                        if is_bliz_dp:
                            rest_keep_e4 = rest_ev_e4 + keep_gold_ev(rem_g_e4, end_ps=end_ps_rest_e4)
                            out_keep_e4 = out_ev_e4 + keep_gold_ev(rem_g_e4 + out_gold_gain, end_ps=end_ps_out_e4)
                            if out_keep_e4 >= rest_keep_e4:
                                sun_act_e4 = sun_out_no_mate_short
                                ev_e4 = round(sat_t_ev + inv_e4["ev"] + out_keep_e4, 1)
                            else:
                                sun_act_e4 = sun_rest_no_mate_short
                                ev_e4 = round(sat_t_ev + inv_e4["ev"] + rest_keep_e4, 1)
                        else:
                            if out_spec_active and (ps_after_t + park_light_rest_ps >= sched_ctx["safe_ps_floor"]) and out_ev_e4 >= rest_ev_e4:
                                sun_act_e4 = sun_out_no_mate_short
                                sun_ev_e4 = out_ev_e4
                                end_ps_e4 = end_ps_out_e4
                            else:
                                sun_act_e4 = sun_rest_no_mate_short
                                sun_ev_e4 = rest_ev_e4
                                end_ps_e4 = end_ps_rest_e4
                            ev_e4 = round(
                                sat_t_ev + inv_e4["ev"] + sun_ev_e4 + keep_gold_ev(rem_g_e4, end_ps=end_ps_e4),
                                1,
                            )
                        inv_pre_e4 = f"🛒{inv_e4['str']} + " if inv_e4["str"] else ""
                        route_e4 = {
                            "key": f"{sat_key_pfx}_sun_rest",
                            "sat_family": sat_fam_key,
                            "total_ev": ev_e4,
                            "compact": f"①周六 {sat_t_str} ➔ ②周日 {inv_pre_e4}{sun_act_e4}",
                        }
                        if sat_pre_items:
                            route_e4["sat_pre_items"] = list(sat_pre_items)
                        if sat_single_ev_ov is not None:
                            route_e4["sat_ev"] = sat_single_ev_ov
                        routes.append(route_e4)

        if not routes:
            routes.append({
                "key": "sat_fallback_work",
                "sat_family": "sat_work",
                "total_ev": round(wl_ev_direct + keep_gold_ev(gold + wl_today_gold), 1),
                "compact": f"①周六 {wl_short} ➔ ②周日 视刷出池子行动",
            })

        routes.sort(key=lambda r: r["total_ev"], reverse=True)
        top_route = routes[0]
        # 备选优先展示不同周六起手动作（例如首选是周六街机➔周日急招打工，备选展示周六直接急招打工➔周日抽盲盒/街机），若无不同家族则取次优
        alt_route = next((r for r in routes[1:] if r["sat_family"] != top_route["sat_family"]), None)
        if alt_route is None and len(routes) > 1:
            alt_route = routes[1]

        headline = f"👑 首选(两天EV:{_to_net_ev(top_route['total_ev']):.0f})：{top_route['compact']}"
        alt_compact = ""
        alt_diff_ev = 0.0
        if alt_route:
            diff_ev = top_route["total_ev"] - alt_route["total_ev"]
            alt_compact = alt_route["compact"]
            alt_diff_ev = round(diff_ev, 1)
            plan_steps.append(
                f"🥈 备选(两天EV:{_to_net_ev(alt_route['total_ev']):.0f}, -{diff_ev:.0f}{'·≈打平,按喜好选' if diff_ev <= 2.0 else ''})：{alt_route['compact']}"
            )

        def _route_to_act(r_item: dict) -> tuple[int, int]:
            fam = r_item.get("sat_family", "")
            rk = r_item.get("key", "")
            if fam.startswith("sat_train_"):
                return (0, int(fam.split("_")[-1]))
            if fam == "sat_gasha":
                return (6, 17)
            if fam == "sat_minigame":
                return (3, 6)
            if rk.startswith("sat_work_heavy"):
                return (8, 20)
            if fam == "sat_work" or rk.startswith("sat_work"):
                return (8, 19)
            if rk.startswith("sat_out"):
                return (1, 13)
            return (1, 14)

        # 汇总周六各动作当步单独净 EV（统一含当步金币机会成本/收益变动，消除扭蛋/街机毛 EV vs 打工净 EV 量纲混排）
        ps_cap_sat_s = max(ps_cap, int(ps))
        sat_single_ev_map: dict[tuple[int, int], float] = {}
        if best_gasha:
            sat_single_ev_map[(6, 17)] = round(float(best_gasha["net_ev"]), 1)
        if best_mg:
            sat_single_ev_map[(3, 6)] = round(float(best_mg["net_ev"]), 1)
        sat_single_ev_map[(8, 19)] = round(
            wl_ev_direct + (keep_gold_ev(gold + wl_today_gold) - keep_gold_ev(gold)),
            1,
        )
        sat_single_ev_map[(8, 20)] = round(
            wh_ev_direct + (keep_gold_ev(gold + wh_today_gold) - keep_gold_ev(gold)),
            1,
        )
        _r_gain_s = min(park_big_rest_ps + rest_mates * 20, max(0, ps_cap_sat_s - ps))
        sat_single_ev_map[(1, 14)] = round(
            v_ps_delta(ps, min(ps_cap_sat_s, ps + _r_gain_s)) + rest_mates * rest_mate_bond_ev - weekend_rest_opp_pen,
            1,
        )
        _o_gain_s = min(park_light_rest_ps, max(0, ps_cap_sat_s - ps))
        _o_gold_ev_s = (keep_gold_ev(gold + out_gold_gain) - keep_gold_ev(gold)) if out_gold_gain > 0 else 0.0
        sat_single_ev_map[(1, 13)] = round(
            v_ps_delta(ps, min(ps_cap_sat_s, ps + _o_gain_s)) + out_base_stat_ev + out_mates * mate_stat_10_ev + _o_gold_ev_s,
            1,
        )
        sat_single_ev_map[(1, 1)] = sat_single_ev_map[(1, 13)]
        for t_it_s in (scored_sat_trains or []):
            t_d_s = int(t_it_s["cmd"].get("ps", 0))
            t_ps_after_s = max(0, min(ps_cap, ps + t_d_s))
            sat_single_ev_map[(0, int(t_it_s["idx"]))] = round(
                float(t_it_s.get("non_ps_score", t_it_s["score"])) + v_ps_delta(ps, t_ps_after_s),
                1,
            )

        act_ev_map = {}
        for r_item in routes:
            act_k = _route_to_act(r_item)
            if act_k not in act_ev_map or r_item["total_ev"] > act_ev_map[act_k]["total_ev"]:
                entry_m = {
                    "total_ev": r_item["total_ev"],
                    "net_total_ev": _to_net_ev(r_item["total_ev"]),
                    "compact": r_item["compact"],
                }
                sat_card = r_item.get("sat_card")
                if sat_card is not None and "net_ev" in sat_card:
                    entry_m["sat_ev"] = round(float(sat_card["net_ev"]), 1)
                elif r_item.get("sat_ev") is not None:
                    entry_m["sat_ev"] = round(float(r_item["sat_ev"]), 1)
                elif act_k in sat_single_ev_map:
                    entry_m["sat_ev"] = sat_single_ev_map[act_k]
                act_ev_map[act_k] = entry_m
        if (1, 13) in act_ev_map:
            act_ev_map[(1, 1)] = act_ev_map[(1, 13)]
        best_act = _route_to_act(top_route)
        best_ev = top_route["total_ev"]
        best_compact = top_route["compact"]
        # 周六(非末周)结构化推荐购物清单：先领 0 金白嫖（含白神免费强力商品）与白神 2★ 30 金超强力特供；
        # 商店周六➔周日不刷新，常规药水/投资留到周日看新扭蛋池后买；
        # 若周六加训最优路线经双步 DP 证明需先喝稳药（清零低体失败率或激活望月/克拉丽丝精力线），直接同步进推荐购物清单
        recommended_shop_buys = [
            {"id": x["id"], "count": x["num"], "cat": "free", "reason": f"0金免费领取({x['name']})"}
            for x in free_items
        ]
        for v_sp in (shop_ctx.get("value_items") or []):
            if v_sp.get("cat") == "special" and gold >= int(v_sp.get("price", 0) or 0):
                recommended_shop_buys.append({
                    "id": v_sp["id"],
                    "count": 1,
                    "cat": "special",
                    "reason": f"{v_sp.get('tag', '白神2★特供')}({v_sp['name']})",
                })
        if best_act[0] == 0 and scored_sat_trains:
            sat_pick = next((t for t in scored_sat_trains if t["idx"] == best_act[1]), None)
            top_sat_pre_items = top_route.get("sat_pre_items") or []
            if top_sat_pre_items:
                recommended_shop_buys.extend(top_sat_pre_items)
            elif sat_pick and int((sat_pick.get("cmd") or {}).get("fail_rate", 0) or 0) >= 10:
                safe_sat_pots = [x for x in stamina_items if not x.get("is_gamble") and x["price"] <= gold]
                if safe_sat_pots:
                    sp = safe_sat_pots[0]
                    recommended_shop_buys.append({
                        "id": sp["id"],
                        "count": 1,
                        "cat": "stamina",
                        "reason": f"周六加训低体防炸({sp['name']})",
                    })
    elif is_special_event_gasha:
        # 平日经理老虎机弹出的强制「特惠扭蛋三选一」(cfg_id >= 20000)：
        # 弹窗期间不可切去打工/街机/公园或商店，仅在当前 3 颗特惠蛋之间按净收益比价选最优。
        sun_options = []
        for g_item in scored_gashapon:
            if gold >= g_item["price"]:
                g_inst_g = int(g_item.get("instant_gold", 0) or 0)
                g_ps_s = int(g_item.get("ps_gain", 0) or 0)
                g_regen_s = max(base_regen_ps_bonus, int(g_item.get("regen_ps_bonus", 0) or 0))
                g_cap_s = max(ps_cap, int(g_item.get("ps_cap_after", ps_cap)))
                end_ps_g = max(0, min(g_cap_s, int(ps + g_ps_s + g_regen_s)))
                left_g = gold - g_item["price"] + g_inst_g
                tot_ev = round(g_item["ev"] + keep_gold_ev(left_g, end_ps=end_ps_g), 1)
                sun_options.append({
                    "act": (6, 17),
                    "total_ev": tot_ev,
                    "compact": f"🎁特惠扭蛋{g_item['desc']}",
                    "shop_buys": [],
                })
        sun_options.sort(key=lambda x: x["total_ev"], reverse=True)
        act_ev_map = {}
        best_act = (6, 17)
        best_ev = base_keep_gold_ev
        best_compact = "🎁经理特惠扭蛋"
        alt_compact = ""
        alt_diff_ev = 0.0
        headline = "🎁 经理特惠扭蛋"
        if sun_options:
            top_sun = sun_options[0]
            best_act = top_sun["act"]
            best_ev = top_sun["total_ev"]
            best_compact = top_sun["compact"]
            if len(sun_options) > 1:
                alt_compact = sun_options[1]["compact"]
                alt_diff_ev = round(best_ev - sun_options[1]["total_ev"], 1)
                plan_steps.append(
                    f"🥈 备选(EV:{_to_net_ev(sun_options[1]['total_ev']):.0f}, -{alt_diff_ev:.0f})：{alt_compact}"
                )
            headline = f"👑 首选(EV:{_to_net_ev(best_ev):.0f})：{best_compact}"
            act_ev_map[(6, 17)] = {
                "total_ev": best_ev,
                "net_total_ev": _to_net_ev(best_ev),
                "compact": best_compact,
            }
        recommended_shop_buys = []
    else:
        # 周末最后1动（含常规周末的周日 2/2 动，以及毕业前最后周末 R48 的唯一周六 1/1 动）：
        # 直接对本动所有可执行单步方案 + 商店投资组合（熟练度/设施书/末周属性书）统一算总 EV 排序
        sun_options = []
        for g_item in scored_gashapon:
            if gold >= g_item["price"]:
                g_inst_g = int(g_item.get("instant_gold", 0) or 0)
                g_ps_s = int(g_item.get("ps_gain", 0) or 0)
                g_regen_s = max(base_regen_ps_bonus, int(g_item.get("regen_ps_bonus", 0) or 0))
                # 第 2~6 周点完周日扭蛋立即切下周一刷新商店，实操买店只能动用点击扭蛋前现钱 shop_bud_g = gold - price，
                # 不能把尚未到账的 instant_gold(+300金) 提前花在本周商店（仅用于 extra_gold_after 边际金价与终态留金）
                shop_bud_g = gold - g_item["price"]
                w_gain_g = _estimate_gasha_whistle_gain(int(g_item["cfg_id"]), state)
                g_cap_s = max(ps_cap, int(g_item.get("ps_cap_after", ps_cap)))
                # 周日/野上单步抽 #82/#1082/#11082 彩蛋笔记后，剩余金币自动按 note_egg_bought=True 解除 120 金底仓高金价拦截
                note_ovr_sun = True if (is_note_egg_cfg_id(int(g_item.get("cfg_id", 0) or 0), state) or is_note_egg_exhausted(state)) else None
                inv_g = plan_shop_investments(shop_bud_g, extra_gold_after=g_inst_g, note_egg_bought=note_ovr_sun)
                tot_w_g = w_gain_g + inv_g["w_gain"]
                if g_ps_s < 0:
                    # 周日扣体扭蛋 (#1119~1124)：周日买完扭蛋即切下周一刷新商店，实操只能「先买药(受上限截断) ➔ 再点扣体扭蛋」
                    pot_s = plan_shop_potions(
                        ps,
                        shop_bud_g - inv_g["cost"],
                        extra_w_gain=tot_w_g,
                        cap_override=g_cap_s,
                        post_ps_delta=g_ps_s,
                        extra_gold_after=g_inst_g,
                        note_egg_bought=note_ovr_sun,
                    )
                else:
                    ps_after_g = max(0, min(g_cap_s, ps + g_ps_s))
                    pot_s = plan_shop_potions(
                        ps_after_g,
                        shop_bud_g - inv_g["cost"],
                        extra_w_gain=tot_w_g,
                        cap_override=g_cap_s,
                        regen_ps_bonus=g_regen_s,
                        extra_gold_after=g_inst_g,
                        note_egg_bought=note_ovr_sun,
                    )
                rem_shop_g = shop_bud_g - inv_g["cost"] - pot_s["cost"]
                stat_s = plan_final_shop_stats(rem_shop_g)
                rem_after_stat_g = rem_shop_g - stat_s["cost"]
                left_g = rem_after_stat_g + g_inst_g
                end_ps_g = max(0, min(g_cap_s, int(pot_s["final_ps"]) + g_regen_s))
                chain_addon_sun_ev = 0.0
                # 实机日志实锤买蛋金币（如 #10151/+1082）当场入账，紧接着即可用于后续羽濑川/春澄连抽（商店仍严守买前现钱 shop_bud_g 防透支）
                chain_avail_sun = rem_after_stat_g + g_inst_g
                if arch_key_dp == "gacha" and gasha_profile.get("chain_probs") and chain_avail_sun > 0:
                    ch_ev_s, ch_cost_s = _eval_gacha_chain_addon(
                        chain_avail_sun,
                        state,
                        strategy,
                        keep_gold_ev,
                        gasha_profile,
                        gasha_disc=gasha_disc_active,
                        note_egg_bought=note_ovr_sun,
                        is_sunday=True,
                    )
                    ch_cost_si = min(chain_avail_sun, int(round(ch_cost_s)))
                    if ch_ev_s > 0.0 and ch_cost_si > 0:
                        kg_s_diff = (
                            keep_gold_ev(left_g, note_egg_bought=note_ovr_sun, end_ps=end_ps_g)
                            - keep_gold_ev(max(0, left_g - ch_cost_si), note_egg_bought=note_ovr_sun, end_ps=end_ps_g)
                        )
                        chain_addon_sun_ev = max(0.0, ch_ev_s - kg_s_diff)
                tot_ev = round(
                    g_item["ev"] + inv_g["ev"] + pot_s["ev"] + stat_s["ev"] + chain_addon_sun_ev + keep_gold_ev(left_g, note_egg_bought=note_ovr_sun, end_ps=end_ps_g),
                    1,
                )
                shop_pre = " + ".join(x for x in (inv_g["str"], pot_s["str"], stat_s["str"]) if x)
                pot_txt = f"🛒{shop_pre} + " if shop_pre else ""
                g_prefix = f"🎰{gasha_disc_tag}抽扭蛋" if gasha_disc_active else "🎰抽扭蛋"
                compact_g = f"{pot_txt}{g_prefix}{g_item['desc']}"
                buys_g = list(inv_g["items"]) + list(pot_s["items"]) + list(stat_s["items"])
                # 唯独第 1 周商店跨周日不刷新：支持先抽 #10151 拿到 +300 金，下周一进店再扫货择优
                if store_persists_after_sun and g_inst_g > 0:
                    bud_g_post = shop_bud_g + g_inst_g
                    inv_g_post = plan_shop_investments(bud_g_post, note_egg_bought=note_ovr_sun)
                    tot_w_gp = w_gain_g + inv_g_post["w_gain"]
                    ps_after_gp = max(0, min(g_cap_s, ps + g_ps_s))
                    pot_g_post = plan_shop_potions(
                        ps_after_gp,
                        bud_g_post - inv_g_post["cost"],
                        extra_w_gain=tot_w_gp,
                        cap_override=g_cap_s,
                        regen_ps_bonus=g_regen_s,
                        note_egg_bought=note_ovr_sun,
                    )
                    left_gp = bud_g_post - inv_g_post["cost"] - pot_g_post["cost"]
                    end_ps_gp = max(0, min(g_cap_s, int(pot_g_post["final_ps"]) + g_regen_s))
                    ev_gp = round(
                        g_item["ev"] + inv_g_post["ev"] + pot_g_post["ev"] + keep_gold_ev(left_gp, note_egg_bought=note_ovr_sun, end_ps=end_ps_gp),
                        1,
                    )
                    if ev_gp > tot_ev + 0.1:
                        tot_ev = ev_gp
                        post_g_s = "+".join(x for x in (inv_g_post["str"], pot_g_post["str"]) if x)
                        compact_g = f"{g_prefix}{g_item['desc']}" + (f" + 下周一🛒{post_g_s}" if post_g_s else "")
                        buys_g = []
                sun_options.append({
                    "act": (6, 17),
                    "total_ev": tot_ev,
                    "compact": compact_g,
                    "shop_buys": buys_g,
                })

        # 本动玩 3号建筑·街机小游戏 (+ 可选商店高优投资/买药/末周买属性书)
        for mg_item in scored_minigame:
            if gold >= mg_item["price"]:
                rem_g_m = gold - mg_item["price"]
                inv_m = plan_shop_investments(rem_g_m)
                w_m = inv_m["w_gain"]
                pot_m = plan_shop_potions(ps, rem_g_m - inv_m["cost"], extra_w_gain=w_m)
                left_g_m = rem_g_m - inv_m["cost"] - pot_m["cost"]
                stat_m = plan_final_shop_stats(left_g_m)
                left_g_m -= stat_m["cost"]
                tot_ev_m = round(
                    mg_item["ev"] + inv_m["ev"] + pot_m["ev"] + stat_m["ev"] + keep_gold_ev(left_g_m, end_ps=pot_m["final_ps"]),
                    1,
                )
                shop_pre_m = " + ".join(x for x in (inv_m["str"], pot_m["str"], stat_m["str"]) if x)
                pot_txt_m = f"🛒{shop_pre_m} + " if shop_pre_m else ""
                m_prefix = "🎮🔥特级街机" if mg_spec_active else (f"🎮{mg_disc_tag}街机" if mg_disc_active else "🎮街机")
                sun_options.append({
                    "act": (3, 6),
                    "total_ev": tot_ev_m,
                    "compact": f"{pot_txt_m}{m_prefix}{mg_item['desc']}",
                    "shop_buys": list(inv_m["items"]) + list(pot_m["items"]) + list(stat_m["items"]),
                })

        # 轻度打工与重度打工（注意：第 2~6 周点完周日建筑会直接进下周一刷新商店，必须用点击打工前的现钱 gold；
        # 唯独第 1 周商店 store_id=8 跨周日保留至 R09，周日打完打工进 R08 周一比赛前仍可买走本周商店高优道具！）
        if next_week_trains > 0 or wl_mates > 0 or is_bliz_ch7_w6_dp:
            inv_w = plan_shop_investments(gold, extra_gold_after=wl_today_gold)
            w_w = inv_w["w_gain"]
            pot_w = plan_shop_potions(
                ps,
                gold - inv_w["cost"],
                extra_w_gain=w_w,
                regen_ps_bonus=base_regen_ps_bonus,
                extra_gold_after=wl_today_gold,
            )
            left_g_w = gold - inv_w["cost"] - pot_w["cost"] + wl_today_gold
            stat_w = plan_final_shop_stats(gold - inv_w["cost"] - pot_w["cost"])
            left_g_w -= stat_w["cost"]
            end_ps_w_sun = min(ps_cap, int(pot_w["final_ps"]) + base_regen_ps_bonus)
            ev_w = round(
                inv_w["ev"] + wl_ev_direct + pot_w["ev"] + stat_w["ev"] + keep_gold_ev(left_g_w, end_ps=end_ps_w_sun),
                1,
            )
            shop_pre_w = " + ".join(x for x in (inv_w["str"], pot_w["str"], stat_w["str"]) if x)
            pot_txt_w = f"🛒{shop_pre_w} + " if shop_pre_w else ""
            compact_w = f"{pot_txt_w}{wl_short}"
            buys_w = list(inv_w["items"]) + list(pot_w["items"]) + list(stat_w["items"])
            if store_persists_after_sun:
                bud_w_post = gold + wl_today_gold
                inv_w_post = plan_shop_investments(bud_w_post)
                pot_w_post = plan_shop_potions(ps, bud_w_post - inv_w_post["cost"], extra_w_gain=inv_w_post["w_gain"])
                left_w_post = bud_w_post - inv_w_post["cost"] - pot_w_post["cost"]
                ev_w_post = round(
                    inv_w_post["ev"] + wl_ev_direct + pot_w_post["ev"] + keep_gold_ev(left_w_post, end_ps=pot_w_post["final_ps"]),
                    1,
                )
                if ev_w_post > ev_w + 0.1:
                    ev_w = ev_w_post
                    post_w_s = "+".join(x for x in (inv_w_post["str"], pot_w_post["str"]) if x)
                    compact_w = f"{wl_short}" + (f" + 下周一🛒{post_w_s}" if post_w_s else "")
                    buys_w = []
            sun_options.append({
                "act": (8, 19),
                "total_ev": ev_w,
                "compact": compact_w,
                "shop_buys": buys_w,
            })

        if (next_week_trains > 0 or wh_mates > 0 or is_bliz_ch7_w6_dp) and ps >= (25 if is_bliz_ch7_w6_dp else 40):
            inv_wh = plan_shop_investments(gold, extra_gold_after=wh_today_gold)
            w_wh = inv_wh["w_gain"]
            ps_after_wh = min(ps_cap, max(0, ps - 25) + active_regen_tonight) if active_regen_tonight > 0 else (ps - 25)
            wh_post_delta_eff = min(0, -25 + active_regen_tonight) if active_regen_tonight > 0 else -25
            # 周日先买药(受 ps_cap 截断) ➔ 再重打工(-25体，当晚若有 306/307/308/600007 持续回体自动抵扣)，因第 2~6 周点完周日行动立即切下周一刷新商店
            pot_wh = plan_shop_potions(
                ps,
                gold - inv_wh["cost"],
                extra_w_gain=w_wh,
                post_ps_delta=wh_post_delta_eff,
                regen_ps_bonus=rem_regen_after_tonight,
                extra_gold_after=wh_today_gold,
            )
            fin_ps_wh = min(ps_cap, int(pot_wh["final_ps"]) + rem_regen_after_tonight) if rem_regen_after_tonight > 0 else pot_wh["final_ps"]
            wh_dir_ev_sun = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_wh, start_ps=ps)
            best_ev_wh = None
            best_compact_wh = ""
            best_buys_wh = []
            # 野上平日额外出行与扭蛋/商店流：重打工 -25 体成本已由凹势函数 v_ps_delta 精准计价，
            # 严禁复用训练流高体门槛 (safe_ps_floor+8=84) 把 80~108 体的重打工直接删除；训练流周日严格保持原阈值零漂移。
            exp_r_wh = infer_exp_round(state)
            if is_bliz_ch7_w6_dp:
                wh_ps_floor = 0
            elif is_weekday_outing:
                wh_ps_floor = 35 if (exp_r_wh > 0 and exp_r_wh % 7 == 5) else 48
            elif arch_key_dp in ("gacha", "store"):
                wh_ps_floor = max(45, sched_ctx["safe_ps_floor"] - 20)
            else:
                wh_ps_floor = max(72, sched_ctx["safe_ps_floor"] + 8)
            wh_bench_sfx = ""
            if is_weekday_outing and arch_key_dp == "gacha":
                g_bench_wh = int(gasha_profile.get("gold_benchmark", 360) or 360)
                if gold < g_bench_wh:
                    wh_bench_sfx = f"·冲{g_bench_wh}基准"
                else:
                    wh_bench_sfx = f"·已满{g_bench_wh}基准"
            if wh_urgent or fin_ps_wh >= wh_ps_floor:
                left_g_wh = gold - inv_wh["cost"] - pot_wh["cost"] + wh_today_gold
                stat_wh = plan_final_shop_stats(gold - inv_wh["cost"] - pot_wh["cost"])
                left_g_wh -= stat_wh["cost"]
                best_ev_wh = round(
                    inv_wh["ev"] + wh_dir_ev_sun + pot_wh["ev"] + stat_wh["ev"] + keep_gold_ev(left_g_wh, end_ps=fin_ps_wh),
                    1,
                )
                shop_pre_wh = " + ".join(x for x in (inv_wh["str"], pot_wh["str"], stat_wh["str"]) if x)
                pot_txt_wh = f"🛒{shop_pre_wh} + " if shop_pre_wh else ""
                best_compact_wh = f"{pot_txt_wh}{wh_short}{wh_bench_sfx}"
                best_buys_wh = list(inv_wh["items"]) + list(pot_wh["items"]) + list(stat_wh["items"])
            # 唯独第 1 周商店 (store_id=8) 跨周日保留至下周一(R08/R09)，支持先重打工(-25体领工资) ➔ 下周一再买药
            if store_persists_after_sun:
                bud_wh_post = gold + wh_today_gold
                inv_wh_post = plan_shop_investments(bud_wh_post)
                w_wh_post = inv_wh_post["w_gain"]
                pot_wh_post = plan_shop_potions(ps_after_wh, bud_wh_post - inv_wh_post["cost"], extra_w_gain=w_wh_post)
                fin_ps_wh_post = pot_wh_post["final_ps"]
                if wh_urgent or fin_ps_wh_post >= wh_ps_floor:
                    left_wh_post = bud_wh_post - inv_wh_post["cost"] - pot_wh_post["cost"]
                    wh_dir_ev_post = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_wh_post, start_ps=ps)
                    ev_wh_post = round(
                        inv_wh_post["ev"] + wh_dir_ev_post + pot_wh_post["ev"] + keep_gold_ev(left_wh_post, end_ps=fin_ps_wh_post),
                        1,
                    )
                    if best_ev_wh is None or ev_wh_post > best_ev_wh + 0.1:
                        best_ev_wh = ev_wh_post
                        post_wh_s = "+".join(x for x in (inv_wh_post["str"], pot_wh_post["str"]) if x)
                        best_compact_wh = f"{wh_short}{wh_bench_sfx}" + (f" + 下周一🛒{post_wh_s}" if post_wh_s else "")
                        best_buys_wh = []
            if best_ev_wh is not None:
                sun_options.append({
                    "act": (8, 20),
                    "total_ev": best_ev_wh,
                    "compact": best_compact_wh,
                    "shop_buys": best_buys_wh,
                })

        # 外出野餐 / 公园划船 (+ 可用现钱购买商店高优道具)
        # 留金缺口已由非线性 keep_gold_ev 精确计价（W3 120 金/常规 50 金/650 金任务期），取消重复叠加的 no_work_broke_pen=-16.0，
        # 消除缺钱双计与周六推荐、周日翻脸的不一致。
        no_work_broke_pen = 0.0
        if next_week_trains > 0:
            inv_r = plan_shop_investments(gold)
            w_r = inv_r["w_gain"]
            ps_cap_sun = max(ps_cap, int(ps))
            rest_gain = min(park_big_rest_ps + rest_mates * 20, max(0, ps_cap_sun - ps))
            rest_ps_ev = v_ps_delta(ps, min(ps_cap_sun, ps + rest_gain), extra_w_gain=w_r, cap_override=ps_cap_sun)
            ev_rest = round(
                inv_r["ev"]
                + rest_ps_ev
                + rest_mates * rest_mate_bond_ev
                - weekend_rest_opp_pen
                - no_work_broke_pen
                + keep_gold_ev(gold - inv_r["cost"], end_ps=min(ps_cap_sun, ps + rest_gain)),
                1,
            )
            inv_pre_r = f"🛒{inv_r['str']} + " if inv_r["str"] else ""
            sun_options.append({
                "act": (1, 14),
                "total_ev": ev_rest,
                "compact": f"{inv_pre_r}{rest_short}(⚡➔{ps+rest_gain})",
                "shop_buys": list(inv_r["items"]),
            })
        if (is_bliz_dp or out_mates > 0 or out_spec_active) and next_week_trains > 0:
            ps_cap_sun_o = max(ps_cap, int(ps))
            inv_o = plan_shop_investments(gold, extra_gold_after=out_gold_gain)
            w_o = inv_o["w_gain"]
            out_gain = min(park_light_rest_ps, max(0, ps_cap_sun_o - ps))
            out_ps_ev = v_ps_delta(ps, min(ps_cap_sun_o, ps + out_gain), extra_w_gain=w_o, cap_override=ps_cap_sun_o)
            stat_o = plan_final_shop_stats(gold - inv_o["cost"])
            rem_g_o = gold - inv_o["cost"] - stat_o["cost"] + out_gold_gain
            # 划船特活为 0 金收入；雪原后山鹿道自带期望 +40 金收入，一并计入 rem_g_o 的留金边际价值
            out_broke_pen = no_work_broke_pen
            ev_out = round(
                inv_o["ev"]
                + out_ps_ev
                + out_base_stat_ev
                + out_mates * mate_stat_10_ev
                + stat_o["ev"]
                + keep_gold_ev(rem_g_o, end_ps=min(ps_cap_sun_o, ps + out_gain))
                - out_broke_pen,
                1,
            )
            shop_pre_o = " + ".join(x for x in (inv_o["str"], stat_o["str"]) if x)
            stat_pre_o = f"🛒{shop_pre_o} + " if shop_pre_o else ""
            sun_options.append({
                "act": (1, 13),
                "total_ev": ev_out,
                "compact": f"{stat_pre_o}{out_short}(⚡➔{min(ps_cap_sun_o, ps+out_gain)})",
                "shop_buys": list(inv_o["items"]) + list(stat_o["items"]),
            })

        # 平日野上额外出行盲池兜底：若回合初尚未点进外出/扭蛋机（服务端尚未下发 gashapon_list），
        # 按实时 gasha_weights + 野上首轮增强倍率估算盲抽扭蛋期望，提醒玩家可免费点进外出看池再决定是否退回训练
        if is_weekday_outing and not scored_gashapon and gold >= 60:
            blind_res = calc_sunday_blind_gasha_ev(
                gold,
                state,
                None,
                gasha_discount=gasha_disc_active,
                _keep_gold_fn=keep_gold_ev,
                strategy=strategy,
                _gasha_profile=(gasha_profile if arch_key_dp == "gacha" else None),
            )
            blind_tot_ev = float(blind_res.get("total_ev", base_keep_gold_ev))
            if arch_key_dp != "gacha":
                nogami_m_b = _calc_nogami_weekday_gasha_mult(state)
                if nogami_m_b > 1.0:
                    blind_m_ev = float(blind_res.get("machine_ev", 0.0))
                    blind_tot_ev = round(blind_tot_ev + blind_m_ev * (nogami_m_b - 1.0) * 0.72, 1)
            sun_options.append({
                "act": (6, 17),
                "total_ev": round(blind_tot_ev, 1),
                "compact": "🎰外出看野上增强扭蛋池(可退回训练)",
                "shop_buys": [],
            })

        # 平日野上额外出行：将今日平日 6 项训练与休息同尺纳入 sun_options（训练不耗金，总 EV = 平日分 + 底仓留金势能）
        if is_weekday_outing and weekday_train_scored:
            for t_wd in weekday_train_scored:
                t_idx_wd = int(t_wd.get("idx", 0))
                t_ev_wd = round(float(t_wd.get("score", 0.0)) + base_keep_gold_ev, 1)
                if t_idx_wd == 0:
                    t_comp_wd = "😴平日休息回体"
                else:
                    t_cmd_wd = t_wd.get("cmd") or {}
                    ps_d_wd = int(t_cmd_wd.get("ps", 0))
                    ps_s_wd = f"+{ps_d_wd}体" if ps_d_wd > 0 else f"{ps_d_wd}体"
                    t_comp_wd = f"🏋️平日训练【{t_wd['name']}】({ps_s_wd})"
                sun_options.append({
                    "act": (0, t_idx_wd),
                    "total_ev": t_ev_wd,
                    "compact": t_comp_wd,
                    "shop_buys": [],
                })

        # 百目鬼周末加训（含毕业前最后周六 R48 唯一1动，以及 2 星百目鬼常规周日 2/2 留训）
        if has_weekend_train and scored_sat_trains:
            if is_final_single_weekend:
                stat_t_final = plan_final_shop_stats(gold)
                pot_txt_tf = f"🛒{stat_t_final['str']} + " if stat_t_final["str"] else ""
                for t_item in scored_sat_trains:
                    t_idx = t_item["idx"]
                    t_cmd_f = t_item["cmd"]
                    ps_delta = int(t_cmd_f.get("ps", 0))
                    t_fail_f = int(t_cmd_f.get("fail_rate", 0) or 0)
                    ps_lbl_t = f"+{ps_delta}体" if ps_delta > 0 else f"{ps_delta}体"
                    fail_lbl_f = f"·⚠️{t_fail_f}%失败" if t_fail_f > 0 else ""
                    base_non_ps_f = float(t_item.get("non_ps_score", t_item["score"]))
                    tot_ev_t = round(base_non_ps_f + stat_t_final["ev"], 1)
                    compact_tf = f"{pot_txt_tf}🏋️加训【{t_item['name']}】({ps_lbl_t}{fail_lbl_f})"
                    buys_tf = list(stat_t_final["items"])
                    # 毕业前最后一次加训若低体有失败率或低于望月/克拉丽丝精力线，显式尝试先喝稳药再买剩余属性书择优
                    rf_targets: list[tuple[int, str]] = []
                    if t_fail_f > 0 and ps < 50:
                        rf_targets.append((50, "末训防炸"))
                    for th_ps, th_lbl in lineup_ps_bonus_thresholds:
                        if ps < th_ps:
                            pfx_f = f"末训防炸+{th_lbl}" if (t_fail_f > 0 and ps < 50 <= th_ps) else f"末训激活{th_lbl}"
                            rf_targets.append((th_ps, pfx_f))
                    if rf_targets and gold > 0:
                        for res_rf in _collect_safe_pre_drink_candidates(ps, rf_targets, gold):
                            ps_before_f = min(ps_cap, ps + res_rf["ps_gain"])
                            lifted_non_ps_f = _get_lifted_train_non_ps(t_item, ps_before_f)
                            if lifted_non_ps_f <= base_non_ps_f + 0.05:
                                continue
                            st_aft = plan_final_shop_stats(gold - res_rf["cost"])
                            ev_rf = round(lifted_non_ps_f + res_rf["stat_ev"] + st_aft["ev"], 1)
                            if ev_rf > tot_ev_t:
                                tot_ev_t = ev_rf
                                parts_rf = [res_rf["str"]] + ([st_aft["str"]] if st_aft["str"] else [])
                                fail_lbl_rf = f"·⚠️{t_fail_f}%失败" if (t_fail_f > 0 and ps_before_f < 50) else ""
                                compact_tf = f"🛒{'+'.join(parts_rf)} + 🏋️加训【{t_item['name']}】({ps_lbl_t}{fail_lbl_rf})"
                                buys_tf = list(res_rf["items"]) + list(st_aft["items"])
                    sun_options.append({
                        "act": (0, t_idx),
                        "total_ev": tot_ev_t,
                        "compact": compact_tf,
                        "shop_buys": buys_tf,
                    })
            else:
                card_to_cfg_sun = state.get("supactor_card_to_cfg", {})
                cur_w_tram_sun = int(state.get("supactor_trammel", {}).get(11004, 0))
                step_w_tram_sun = 20 if 421 in state.get("active_states", set()) else 13
                inv_t_sun = plan_shop_investments(gold)
                for t_item in scored_sat_trains:
                    t_idx = t_item["idx"]
                    t_cmd = t_item["cmd"]
                    ps_delta = int(t_cmd.get("ps", 0))
                    t_fail_sun = int(t_cmd.get("fail_rate", 0) or 0)
                    ps_after_t = max(0, min(ps_cap, ps + ps_delta))
                    whistle_unmaxed_sun = (
                        cur_w_tram_sun < 100
                        and any(
                            card_to_cfg_sun.get(sc["card_id"], sc["card_id"]) == 11004 and sc.get("val", 0) < 2
                            for sc in (t_cmd.get("sup_cards") or [])
                        )
                    )
                    t_w_gain_sun = (step_w_tram_sun if whistle_unmaxed_sun else 0) + inv_t_sun["w_gain"]
                    pot_t_sun = plan_shop_potions(
                        ps,
                        gold - inv_t_sun["cost"],
                        extra_w_gain=t_w_gain_sun,
                        post_ps_delta=ps_delta,
                    )
                    t_ps_ev_sun = v_ps_delta(ps, ps_after_t, extra_w_gain=t_w_gain_sun)
                    # 低体周日加训若先喝稳药将体力拉过 50（清零失败率）和/或望月/克拉丽丝精力线，精确按抬体后真值计分
                    safe_pot_gain_sun = sum(
                        int((_get_store_item_meta(it_p["id"], state) or {}).get("ps", 0)) * int(it_p.get("count", 1))
                        for it_p in pot_t_sun["items"]
                        if not (_get_store_item_meta(it_p["id"], state) or {}).get("is_gamble", False)
                    )
                    ps_before_sun_0 = min(ps_cap, ps + safe_pot_gain_sun)
                    base_train_ev_sun = _get_lifted_train_non_ps(t_item, ps_before_sun_0)
                    rem_g_t_sun = gold - inv_t_sun["cost"] - pot_t_sun["cost"]
                    tot_ev_t = round(
                        base_train_ev_sun
                        + t_ps_ev_sun
                        + inv_t_sun["ev"]
                        + pot_t_sun["ev"]
                        + keep_gold_ev(rem_g_t_sun, end_ps=pot_t_sun["final_ps"]),
                        1,
                    )
                    best_pot_t_sun = pot_t_sun
                    best_inv_t_sun = inv_t_sun
                    # 若当前仍带失败率或未跨过望月/克拉丽丝精力线（如买投资挤占稳药、或高边际金价导致仅按体力拒买），
                    # 显式对比「优先喝稳药清零失败率/激活精力被动」的完整总路线 EV 择优
                    sun_targets: list[tuple[int, str]] = []
                    if t_fail_sun > 0 and ps_before_sun_0 < 50:
                        sun_targets.append((50, "周日加训低体防炸"))
                    for th_ps, th_lbl in lineup_ps_bonus_thresholds:
                        if ps_before_sun_0 < th_ps:
                            pfx_s = (
                                f"周日加训防炸+{th_lbl}"
                                if (t_fail_sun > 0 and ps < 50 <= th_ps)
                                else f"周日加训激活{th_lbl}"
                            )
                            sun_targets.append((th_ps, pfx_s))
                    if sun_targets and gold > 0:
                        pot_rescue = plan_shop_potions(
                            ps, gold, extra_w_gain=(step_w_tram_sun if whistle_unmaxed_sun else 0),
                            post_ps_delta=ps_delta, allow_gamble=False,
                        )
                        ps_res_plan_before = min(ps_cap, ps + pot_rescue["ps_gain"])
                        if ps_res_plan_before > ps_before_sun_0:
                            inv_after_res = plan_shop_investments(gold - pot_rescue["cost"])
                            w_res = (step_w_tram_sun if whistle_unmaxed_sun else 0) + inv_after_res["w_gain"]
                            t_ps_res = v_ps_delta(ps, ps_after_t, extra_w_gain=w_res)
                            ev_res = round(
                                _get_lifted_train_non_ps(t_item, ps_res_plan_before)
                                + t_ps_res
                                + inv_after_res["ev"]
                                + pot_rescue["ev"]
                                + keep_gold_ev(gold - pot_rescue["cost"] - inv_after_res["cost"], end_ps=pot_rescue["final_ps"]),
                                1,
                            )
                            if ev_res > tot_ev_t:
                                tot_ev_t = ev_res
                                best_pot_t_sun = pot_rescue
                                best_inv_t_sun = inv_after_res
                        for res_sun in _collect_safe_pre_drink_candidates(ps, sun_targets, gold):
                            ps_res_pre = min(ps_cap, ps + res_sun["ps_gain"])
                            lifted_sun_s = _get_lifted_train_non_ps(t_item, ps_res_pre)
                            if lifted_sun_s <= base_train_ev_sun + 0.05 and ps_res_pre <= ps_before_sun_0:
                                continue
                            inv_after_res = plan_shop_investments(gold - res_sun["cost"])
                            w_res = (step_w_tram_sun if whistle_unmaxed_sun else 0) + inv_after_res["w_gain"]
                            rem_after_res_inv = gold - res_sun["cost"] - inv_after_res["cost"]
                            extra_pot_sun = plan_shop_potions(
                                ps_res_pre,
                                rem_after_res_inv,
                                extra_w_gain=w_res,
                                post_ps_delta=ps_delta,
                                exclude_item_counts=res_sun["counts"],
                            )
                            extra_safe_ps = sum(
                                int((_get_store_item_meta(it_p["id"], state) or {}).get("ps", 0)) * int(it_p.get("count", 1))
                                for it_p in extra_pot_sun["items"]
                                if not (_get_store_item_meta(it_p["id"], state) or {}).get("is_gamble", False)
                            )
                            lifted_sun_full = _get_lifted_train_non_ps(t_item, min(ps_cap, ps_res_pre + extra_safe_ps))
                            ps_res1_after = max(0, min(ps_cap, ps_res_pre + ps_delta))
                            ps_res_fin = extra_pot_sun["final_ps"] if extra_pot_sun["cost"] > 0 else ps_res1_after
                            ev_res = round(
                                lifted_sun_full
                                + v_ps_delta(ps, ps_res1_after, extra_w_gain=w_res)
                                + res_sun["stat_ev"]
                                + extra_pot_sun["ev"]
                                + inv_after_res["ev"]
                                + keep_gold_ev(rem_after_res_inv - extra_pot_sun["cost"], end_ps=ps_res_fin),
                                1,
                            )
                            if ev_res > tot_ev_t:
                                tot_ev_t = ev_res
                                best_inv_t_sun = inv_after_res
                                if extra_pot_sun["cost"] > 0:
                                    best_pot_t_sun = {
                                        "str": "+".join(x for x in (res_sun["str"], extra_pot_sun["str"]) if x),
                                        "items": list(res_sun["items"]) + list(extra_pot_sun["items"]),
                                    }
                                else:
                                    best_pot_t_sun = res_sun
                    shop_pre_t = " + ".join(x for x in (best_inv_t_sun["str"], best_pot_t_sun["str"]) if x)
                    pot_txt_t = f"🛒{shop_pre_t} + " if shop_pre_t else ""
                    ps_lbl_t = f"+{ps_delta}体" if ps_delta > 0 else f"{ps_delta}体"
                    final_safe_gain_sun = sum(
                        int((_get_store_item_meta(it_p["id"], state) or {}).get("ps", 0)) * int(it_p.get("count", 1))
                        for it_p in (best_pot_t_sun.get("items") or [])
                        if not (_get_store_item_meta(it_p["id"], state) or {}).get("is_gamble", False)
                    )
                    fail_lbl_sun = f"·⚠️{t_fail_sun}%失败" if (t_fail_sun > 0 and ps + final_safe_gain_sun < 50) else ""
                    sun_options.append({
                        "act": (0, t_idx),
                        "total_ev": tot_ev_t,
                        "compact": f"{pot_txt_t}🏋️周日加训【{t_item['name']}】({ps_lbl_t}{fail_lbl_sun})",
                        "shop_buys": list(best_inv_t_sun["items"]) + list(best_pot_t_sun["items"]),
                    })

        if not sun_options:
            stat_fb = plan_final_shop_stats(gold)
            fb_pre = f"🛒{stat_fb['str']} + " if stat_fb["str"] else ""
            sun_options.append({
                "act": (8, 19),
                "total_ev": round(wl_ev_direct + stat_fb["ev"], 1),
                "compact": f"{fb_pre}{wl_short}",
                "shop_buys": list(stat_fb["items"]),
            })

        sun_options.sort(key=lambda x: x["total_ev"], reverse=True)
        top_sun = sun_options[0]
        headline = f"👑 首选(EV:{_to_net_ev(top_sun['total_ev']):.0f})：{top_sun['compact']}"
        alt_compact = ""
        alt_diff_ev = 0.0
        if len(sun_options) > 1:
            alt_sun = sun_options[1]
            diff_s = top_sun["total_ev"] - alt_sun["total_ev"]
            alt_compact = alt_sun["compact"]
            alt_diff_ev = round(diff_s, 1)
            plan_steps.append(f"🥈 备选(EV:{_to_net_ev(alt_sun['total_ev']):.0f}, -{diff_s:.0f}{'·≈打平,按喜好选' if diff_s <= 2.0 else ''})：{alt_sun['compact']}")

        act_ev_map = {}
        for opt_item in sun_options:
            act_k = opt_item.get("act", (8, 19))
            if act_k not in act_ev_map or opt_item["total_ev"] > act_ev_map[act_k]["total_ev"]:
                act_ev_map[act_k] = {
                    "total_ev": opt_item["total_ev"],
                    "net_total_ev": _to_net_ev(opt_item["total_ev"]),
                    "compact": opt_item["compact"],
                }
        if (1, 13) in act_ev_map:
            act_ev_map[(1, 1)] = act_ev_map[(1, 13)]
        best_act = top_sun.get("act", (8, 19))
        best_ev = top_sun["total_ev"]
        best_compact = top_sun["compact"]
        recommended_shop_buys = [
            {"id": x["id"], "count": x["num"], "cat": "free", "reason": f"0金免费领取({x['name']})"}
            for x in free_items
        ] + list(top_sun.get("shop_buys") or [])

    if recommended_shop_buys:
        recommended_shop_buys = order_items_for_arashiyama_restock(
            recommended_shop_buys,
            state,
            strategy=strategy,
            avail_gold=gold,
            is_final=is_final_single_weekend,
        )
        recommended_shop_buys = cap_upgradeable_stamina_buys_for_step(
            recommended_shop_buys,
            state,
            is_final=is_final_single_weekend,
        )

    return {
        "plan_steps": plan_steps,
        "headline": headline,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "best_act": best_act,
        "best_ev": best_ev,
        "base_keep_gold_ev": base_keep_gold_ev,
        "net_best_ev": _to_net_ev(best_ev),
        "best_compact": best_compact,
        "recommended_shop_buys": recommended_shop_buys,
        "gasha_continue_action": gasha_continue_action,
        "continue_tier_guides": continue_tier_guides,
    }


def _format_weekend_summary_and_badges(
    state: dict,
    ctx: dict,
    shop_ctx: dict,
    cand_ctx: dict,
    dp_res: dict,
) -> dict:
    """阶段 4/4：汇总周末文案、商店速览、#82 笔记彩蛋警报与双端 HUD 角标输出字典。"""
    ps = ctx["ps"]
    ps_cap = ctx["ps_cap"]
    gold = ctx["gold"]
    wk_day = ctx["wk_day"]
    sched_ctx = ctx["sched_ctx"]
    arch = ctx["arch"]
    week_no = ctx["week_no"]
    lookahead_notes = ctx["lookahead_notes"]
    has_weekend_train = ctx["has_weekend_train"]
    is_weekday_outing = bool(ctx.get("is_weekday_outing", False))
    is_gasha_continue = bool(ctx.get("is_gasha_continue", False))
    gasha_pool_stale = bool(ctx.get("gasha_pool_stale", False))
    gasha_select_cnt = int(ctx.get("gasha_select_cnt", 0) or 0)
    gasha_continue_action = str(dp_res.get("gasha_continue_action", "") or "")
    continue_tier_guides = list(dp_res.get("continue_tier_guides") or [])
    weekday_train_scored = ctx.get("weekday_train_scored") or []
    day_tag = ctx["day_tag"]
    scored_sat_trains = ctx["scored_sat_trains"]
    free_items = shop_ctx["free_items"]
    stamina_items = shop_ctx["stamina_items"]
    value_items = shop_ctx["value_items"]
    scored_gashapon = cand_ctx["scored_gashapon"]
    scored_minigame = cand_ctx["scored_minigame"]
    plan_steps = dp_res["plan_steps"]
    headline = dp_res["headline"]
    alt_compact = dp_res["alt_compact"]
    alt_diff_ev = dp_res["alt_diff_ev"]
    act_ev_map = dp_res["act_ev_map"]
    best_act = dp_res["best_act"]
    best_ev = dp_res["best_ev"]
    base_keep_gold_ev = round(float(dp_res.get("base_keep_gold_ev", 0.0) or 0.0), 1)
    net_best_ev = round(float(dp_res.get("net_best_ev", best_ev - base_keep_gold_ev)), 1)
    best_compact = dp_res["best_compact"]
    recommended_shop_buys = dp_res["recommended_shop_buys"]

    best_train_opt = None
    second_train_item = None
    best_outing_opt = None
    second_outing_opt = None
    nogami_comparison = None
    if has_weekend_train and scored_sat_trains:
        for t_item in scored_sat_trains:
            r_info = act_ev_map.get((0, t_item["idx"]))
            t_item["route_ev"] = r_info["total_ev"] if r_info else t_item["score"]
            t_item["net_route_ev"] = (
                r_info["net_total_ev"]
                if (r_info and "net_total_ev" in r_info)
                else (round(r_info["total_ev"] - base_keep_gold_ev, 1) if r_info else t_item["score"])
            )
            t_item["route_compact"] = r_info["compact"] if r_info else f"🏋️加训【{t_item['name']}】"
        scored_sat_trains.sort(key=lambda x: (x["route_ev"], x["score"]), reverse=True)
        top_t = scored_sat_trains[0]
        best_train_opt = {
            "act": (0, top_t["idx"]),
            "total_ev": top_t["route_ev"],
            "net_total_ev": top_t["net_route_ev"],
            "compact": top_t["route_compact"],
            "train_item": top_t,
        }
        second_train_item = scored_sat_trains[1] if len(scored_sat_trains) > 1 else None

        outing_cands = [
            {
                "act": ak,
                "total_ev": av["total_ev"],
                "net_total_ev": av.get("net_total_ev", round(av["total_ev"] - base_keep_gold_ev, 1)),
                "compact": av["compact"],
            }
            for ak, av in act_ev_map.items()
            if ak[0] != 0 and ak != (1, 1)
        ]
        outing_cands.sort(key=lambda x: x["total_ev"], reverse=True)
        best_outing_opt = outing_cands[0] if outing_cands else None
        second_outing_opt = outing_cands[1] if len(outing_cands) > 1 else None

        plan_steps = [s for s in plan_steps if not s.startswith("🥈 ")]
        if best_act[0] == 0:
            if second_train_item:
                diff_t2 = round(best_ev - second_train_item["route_ev"], 1)
                plan_steps.append(
                    f"🥈 加训次选(EV:{second_train_item['net_route_ev']:.0f}, -{diff_t2:.0f})：{second_train_item['route_compact']} [{second_train_item['reasons']}]"
                )
            if best_outing_opt:
                diff_out = round(best_ev - best_outing_opt["total_ev"], 1)
                alt_compact = best_outing_opt["compact"]
                alt_diff_ev = diff_out
                plan_steps.append(
                    f"🌴 外出最佳(EV:{best_outing_opt['net_total_ev']:.0f}, -{diff_out:.0f})：{best_outing_opt['compact']}"
                )
        else:
            diff_tr = round(best_ev - best_train_opt["total_ev"], 1)
            alt_compact = best_train_opt["compact"]
            alt_diff_ev = diff_tr
            plan_steps.append(
                f"🏋️ 加训最佳(EV:{best_train_opt['net_total_ev']:.0f}, -{diff_tr:.0f})：{best_train_opt['compact']} [{top_t['reasons']}]"
            )
            if second_outing_opt:
                diff_out2 = round(best_ev - second_outing_opt["total_ev"], 1)
                plan_steps.append(
                    f"🥈 外出次选(EV:{second_outing_opt['net_total_ev']:.0f}, -{diff_out2:.0f})：{second_outing_opt['compact']}"
                )
    elif is_weekday_outing and not is_gasha_continue:
        if weekday_train_scored:
            top_wd = weekday_train_scored[0]
            top_wd_info = act_ev_map.get((0, int(top_wd.get("idx", 0))))
            top_wd_tot = float(top_wd_info["total_ev"]) if top_wd_info else round(float(top_wd["score"]) + base_keep_gold_ev, 1)
            best_train_opt = {
                "act": (0, int(top_wd.get("idx", 0))),
                "total_ev": top_wd_tot,
                "net_total_ev": round(top_wd_tot - base_keep_gold_ev, 1),
                "compact": top_wd_info["compact"] if top_wd_info else f"🏋️平日训练【{top_wd['name']}】",
                "train_item": top_wd,
            }
            if len(weekday_train_scored) > 1:
                second_train_item = weekday_train_scored[1]
        outing_cands_wd = [
            {
                "act": ak,
                "total_ev": av["total_ev"],
                "net_total_ev": av.get("net_total_ev", round(av["total_ev"] - base_keep_gold_ev, 1)),
                "compact": av["compact"],
            }
            for ak, av in act_ev_map.items()
            if ak[0] > 0 and ak != (1, 1)
        ]
        outing_cands_wd.sort(key=lambda x: x["total_ev"], reverse=True)
        best_outing_opt = outing_cands_wd[0] if outing_cands_wd else None
        second_outing_opt = outing_cands_wd[1] if len(outing_cands_wd) > 1 else None

        # 对称整理野上额外出行 vs 平日训练双轨对比（与百目鬼加训同等级显式呈现）
        if best_train_opt and best_outing_opt:
            plan_steps = [s for s in plan_steps if not s.startswith("🥈 ")]
            if best_act[0] == 0:
                diff_out_wd = round(best_ev - best_outing_opt["total_ev"], 1)
                alt_compact = best_outing_opt["compact"]
                alt_diff_ev = diff_out_wd
                plan_steps.append(
                    f"🌴 野上外出最佳(EV:{best_outing_opt['net_total_ev']:.0f}, -{diff_out_wd:.0f})：{best_outing_opt['compact']}"
                )
            else:
                diff_tr_wd = round(best_ev - best_train_opt["total_ev"], 1)
                alt_compact = best_train_opt["compact"]
                alt_diff_ev = diff_tr_wd
                plan_steps.append(
                    f"🏋️ 平日训练最佳(EV:{best_train_opt['net_total_ev']:.0f}, -{diff_tr_wd:.0f})：{best_train_opt['compact']}"
                )
                if second_outing_opt:
                    diff_o2_wd = round(best_ev - second_outing_opt["total_ev"], 1)
                    plan_steps.append(
                        f"🥈 外出次选(EV:{second_outing_opt['net_total_ev']:.0f}, -{diff_o2_wd:.0f})：{second_outing_opt['compact']}"
                    )

        gasha_wd_e = act_ev_map.get((6, 17))
        work_wd_cands = [act_ev_map[k] for k in ((8, 20), (8, 19)) if k in act_ev_map]
        work_wd_cands.sort(key=lambda x: x["total_ev"], reverse=True)
        best_work_wd = work_wd_cands[0] if work_wd_cands else None
        g_prof_wd = cand_ctx.get("gasha_profile") or {}
        g_bench_wd = int(g_prof_wd.get("gold_benchmark", 360) or 360)
        nogami_comparison = {
            "best_train_ev": best_train_opt["net_total_ev"] if best_train_opt else None,
            "best_train_compact": best_train_opt["compact"] if best_train_opt else "",
            "best_gacha_ev": gasha_wd_e["net_total_ev"] if gasha_wd_e else None,
            "best_gacha_compact": gasha_wd_e["compact"] if gasha_wd_e else "",
            "best_work_ev": best_work_wd["net_total_ev"] if best_work_wd else None,
            "best_work_compact": best_work_wd["compact"] if best_work_wd else "",
            "gold_benchmark": g_bench_wd,
            "gold_gap_to_bench": max(0, g_bench_wd - gold),
            "verdict": (
                "train"
                if best_act[0] == 0
                else ("gacha" if best_act[0] == 6 else ("work" if best_act[0] == 8 else "other"))
            ),
        }

    # 汇总单行商店货架速览（供终端复盘查看当前货架余量与动态 EV；商店内 HUD 推荐统一读 recommended_shop_buys）
    shop_parts = []
    if free_items:
        shop_parts.append("🎁0金:" + "/".join(x["name"] for x in free_items))
    if stamina_items:
        st_strs = []
        for x in stamina_items[:2]:
            if x.get("is_gamble"):
                ps_s = f"50%+{x.get('max_ps', x['ps'] * 2)}/0体"
            else:
                ps_s = f"+{x['ps']}体"
            st_strs.append(f"{x['name']}×{x['num']}({x['price']}金{ps_s})")
        shop_parts.append("⚡" + "/".join(st_strs))
    else:
        shop_parts.append("⚡无药")
    if value_items:
        v_strs = []
        for x in value_items[:2]:
            if x.get("ev", 0) > 0:
                tag_s = f"·{x['tag']}" if x.get("tag") else ""
                v_strs.append(f"{x['name']}({x['price']}金 EV:{x['ev']:.0f}{tag_s})")
            else:
                v_strs.append(f"{x['name']}({x['price']}金)")
        shop_parts.append("🌟" + "/".join(v_strs))
    shop_one_line = "🛒 商店货架: " + " | ".join(shop_parts)

    _exp_r_free_wk = infer_exp_round(state)
    _is_blz_pre_refresh_wk = is_blizzard_chapter(state) and (
        wk_day == 2 or _exp_r_free_wk in (14, 21, 28, 35, 42) or bool(ctx.get("is_final_single_weekend", False))
    )
    if free_items:
        _free_names_wk = " / ".join(clean_store_item_display_name(x["name"]) for x in free_items)
        hud_free_tip = (
            f"⚠️ 刷店前领0金：{_free_names_wk}"
            if _is_blz_pre_refresh_wk
            else f"🎁 0金：{_free_names_wk}"
        )
    else:
        hud_free_tip = ""
    hud_shop_tip = ""
    # 周末 hud_shop_tip 严格与 DP 产出的 recommended_shop_buys 同源：
    # 严禁绕过当回合行动花销（如 120 金笔记继承/扭蛋/街机）与周六留金决策，把被 DP 淘汰的商店商品强行捞回侧边胶囊或进店顶栏
    rec_shop_ids = {int(it.get("id", 0)) for it in (recommended_shop_buys or [])}
    for x in value_items:
        if (
            int(x.get("id", 0)) in rec_shop_ids
            and x.get("ev", 0) >= 26
            and gold >= x["price"]
            and x["name"] not in best_compact
        ):
            hud_shop_tip = f"🛒 {clean_store_item_display_name(x['name'])} ({x['price']}金)"
            break

    mate_line = ""
    lookahead_parts = [lookahead_notes[0]] if lookahead_notes else []
    lookahead_line = " | ".join(lookahead_parts)

    # 任何情况下，只要当回合扭蛋池刷出 #82/#1082/#11082『笔记继承』彩蛋，都单独生成最高优先级警报（不受金币/首选/流派限制）
    note_egg_alert = None
    note_egg_items = (
        []
        if (is_gasha_continue and gasha_pool_stale)
        else [
            x
            for x in scored_gashapon
            if (
                not x.get("is_unknown_cfg")
                and (
                    is_note_egg_cfg_id(int(x.get("cfg_id", 0) or 0), state)
                    or int(x.get("base_cfg_id", 0) or 0) == 82
                )
            )
        ]
    )
    if note_egg_items:
        ne = note_egg_items[0]
        ne_cid = int(ne.get("cfg_id", 82) or 82)
        ne_price = int(ne.get("price", 120))
        ne_idx = int(ne.get("idx", 1))
        ne_can_buy = gold >= ne_price
        ne_short = max(0, ne_price - gold)
        _, ne_tier = normalize_gashapon_cfg_id(ne_cid)
        ne_name = "超增强笔记继承" if ne_tier >= 2 else ("增强笔记继承" if ne_tier == 1 else "笔记继承")
        if ne_can_buy:
            ne_text = f"🌈📜 扭蛋刷出【{ne_name}】(#{ne_idx}·{ne_price}金)"
            ne_short_text = f"🌈扭蛋出{ne_name}(#{ne_idx}·{ne_price}金)"
        else:
            ne_text = f"🌈📜 扭蛋刷出【{ne_name}】(#{ne_idx}·需{ne_price}金，当前差{ne_short}金)"
            ne_short_text = f"🌈扭蛋出{ne_name}(差{ne_short}金)"
        note_egg_alert = {
            "idx": ne_idx,
            "cfg_id": ne_cid,
            "price": ne_price,
            "can_buy": ne_can_buy,
            "short_gold": ne_short,
            "ev": float(ne.get("ev", 0.0)),
            "net_ev": float(ne.get("net_ev", 0.0)),
            "text": ne_text,
            "short_text": ne_short_text,
        }

    # 1036 和歌初咲（文班）占卜刷新扭蛋货架建议
    waka_refresh_advice = None
    if scored_gashapon or (is_gasha_continue and gasha_pool_stale):
        waka_refresh_advice = evaluate_waka_divination_refresh(
            state,
            ctx.get("strategy"),
            scored_gashapon,
            shop_ctx["keep_gold_ev"],
            cand_ctx.get("gasha_profile"),
            gasha_disc=bool(cand_ctx.get("gasha_disc_active", False)),
            is_continue=bool(is_gasha_continue),
            is_pool_stale=bool(is_gasha_continue and gasha_pool_stale),
            is_final_single_weekend=bool(ctx.get("is_final_single_weekend", False)),
        )

    is_cont_active = bool(is_gasha_continue and (scored_gashapon or gasha_pool_stale))
    out_wk = {
        "ps": ps,
        "ps_max": ps_cap,
        "gold": gold,
        "wk_day": wk_day,
        "day_tag": day_tag,
        "lineup_archetype": arch,
        "headline": headline,
        "plan_steps": plan_steps,
        "shop_one_line": shop_one_line,
        "mate_line": mate_line,
        "lookahead_line": lookahead_line,
        "hud_lookahead": sched_ctx.get("hud_lookahead", ""),
        "hud_free_tip": hud_free_tip,
        "hud_shop_tip": hud_shop_tip,
        "note_egg_alert": note_egg_alert,
        "hud_note_egg_tip": note_egg_alert["text"] if note_egg_alert else "",
        "scored_gashapon": scored_gashapon,
        "scored_minigame": scored_minigame,
        "gasha_weights": dict(state.get("gasha_weights") or {}),
        "gasha_weights_summary": format_gasha_weights_summary(state),
        "is_weekday_outing": is_weekday_outing,
        "is_special_event_gasha": bool(ctx.get("is_special_event_gasha", False)),
        "is_gasha_continue": is_cont_active,
        "gasha_pool_stale": bool(is_cont_active and gasha_pool_stale),
        "gasha_select_cnt": gasha_select_cnt,
        "gasha_continue_step": (gasha_select_cnt + 1) if is_cont_active else 1,
        "gasha_continue_action": gasha_continue_action,
        "continue_tier_guides": continue_tier_guides,
        "waka_refresh_advice": waka_refresh_advice,
        "nogami_comparison": nogami_comparison,
        "gasha_is_special": bool(state.get("gasha_is_special", False)),
        "has_weekend_train": has_weekend_train,
        "is_two_day_plan": bool(
            wk_day == 1
            and not ctx.get("is_final_single_weekend", False)
            and not is_weekday_outing
            and not is_cont_active
        ),
        "scored_sat_trains": scored_sat_trains,
        "best_train_opt": best_train_opt,
        "second_train_item": second_train_item,
        "best_outing_opt": best_outing_opt,
        "second_outing_opt": second_outing_opt,
        "best_act": best_act,
        "best_ev": best_ev,
        "base_keep_gold_ev": base_keep_gold_ev,
        "net_best_ev": net_best_ev,
        "best_compact": best_compact,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "recommended_shop_buys": recommended_shop_buys,
    }
    if is_blizzard_chapter(state):
        # 契约 #14：act_ev_map 保留规范键并镜像写入雪原原生键 (9..12, 102..106/17)，同时附带 blizzard_best_act 与 blizzard_shop_meta
        for canon_k, native_k in _BLIZZARD_CANON_TO_NATIVE_ACT.items():
            if canon_k in act_ev_map and native_k not in act_ev_map:
                act_ev_map[native_k] = act_ev_map[canon_k]
        out_wk["blizzard_best_act"] = _BLIZZARD_CANON_TO_NATIVE_ACT.get(best_act, best_act)
        out_wk["blizzard_shop_meta"] = build_blizzard_shop_meta(state)
    return out_wk


def evaluate_weekend_and_shop(
    state: dict,
    strategy: dict,
    *,
    weekday_train_scored: Optional[list] = None,
):
    """
    动态评估周末全行动与商店寻优（严格拆分为 4 段纯函数流水线）：
    1. `_build_weekend_shop_optimizer`: 商店货架盘点与药水/投资/属性书寻优器
    2. `_build_weekend_action_candidates`: 候选动作生成（扭蛋 / 街机 / 打工 / 公园）
    3. `_solve_weekend_dp_routes`: 周六×周日双步 DP、周日单步、野上平日额外出行单步与连抽扭蛋裁决
    4. `_format_weekend_summary_and_badges`: 文案汇总、商店提示与角标返回载荷
    """
    """
    周末出行 (round_type = 2) 与野上平日额外出行 (round_type = 1) 参谋（统一有效属性当量 EV + 商店道具机会成本 & 周日明牌期权联合 DP）：
    严格区分【周六（第1/2动，行动后扭蛋与街机会刷新，但商店货架周六➔周日不刷新）】与【周日（第2/2动，周末最后1动）】，
    同步支持【野上泷平日额外出行（单日单动与今日训练/休息同尺比价）】以及【羽濑川/春澄触发「再买一个」连续扭蛋实时裁决】。
    """
    strategy = resolve_turn_strategy(strategy, state)
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = state.get("gold", 0)
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    round_num = state.get("round", 1)
    exp_r_raw = int(state.get("exp_round", 0) or 0)
    is_special_event_gasha = (
        int(state.get("round_type", 2) or 2) == 1
        and is_special_event_gasha_pool(state.get("gashapon_list"))
        and not bool(state.get("weekday_outing"))
        and not bool(state.get("weekend_map_open"))
    )
    is_weekday_outing = (
        int(state.get("round_type", 2) or 2) == 1
        and int(state.get("weekend_day", 0) or 0) == 0
        and (exp_r_raw <= 0 or (exp_r_raw % 7 not in (0, 6)))
        and not is_special_event_gasha
    )
    is_gasha_continue = bool(state.get("gasha_is_continue")) or int(state.get("gasha_select_cnt", 0) or 0) > 0
    gasha_pool_stale = bool(state.get("gasha_pool_stale", False)) and is_gasha_continue
    gasha_select_cnt = max(
        int(state.get("gasha_select_cnt", 0) or 0),
        1 if bool(state.get("gasha_is_continue")) else 0,
    )
    wk_day = 2 if (is_weekday_outing or is_special_event_gasha) else (state.get("weekend_day", 1) or 1)  # 1=周六(第1/2动), 2=周日(最后1动)

    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    arch = detect_lineup_archetype(state, strategy)
    arch_work_bonus = float(arch.get("work_ev_bonus", 0.0))
    arch_gasha_mult = float(arch.get("gasha_ev_mult", 1.0))
    arch_mg_mult = float(arch.get("minigame_ev_mult", 1.0))
    arch_shop_stat_buy = bool(arch.get("shop_stat_weekend_buy", False))
    week_no = sched_ctx["week_no"]
    next_week_trains = sched_ctx["next_week_trains"]
    lookahead_notes = sched_ctx["lookahead_notes"]
    is_bliz_ch7_w6 = is_blizzard_chapter(state) and int(state.get("chapter_cfg_id", 7) or 7) == 7 and week_no == 6
    # ch7 普通模式第6周末 (R41周六+R42周日) 后紧接 R43 终战与终店，保留两日规划而非 ch5 R48 单日毕业
    is_final_single_weekend = (
        (next_week_trains == 0)
        and (not is_weekday_outing)
        and (not is_special_event_gasha)
        and (not is_bliz_ch7_w6)
    )
    has_weekend_train = (
        (not is_weekday_outing)
        and (not is_special_event_gasha)
        and bool(state.get("weekend_train"))
        and len(state.get("weekend_train_cmds") or []) == 6
        and (wk_day == 1 or (wk_day == 2 and not is_final_single_weekend))
    )
    if is_gasha_continue and (state.get("gashapon_list") or gasha_pool_stale):
        day_base = f"扭蛋连抽·第{gasha_select_cnt + 1}颗"
        day_tag = f"第{week_no}周·{day_base}"
    elif is_special_event_gasha:
        day_base = "经理特惠扭蛋"
        day_tag = f"第{week_no}周·{day_base}"
    elif is_weekday_outing:
        day_base = "野上额外出行(可训/外出)" if weekday_train_scored else "野上额外出行"
        day_tag = f"第{week_no}周·{day_base}"
    elif is_bliz_ch7_w6:
        day_base = (
            ("周六(1/2·可加训)" if has_weekend_train else "周六(1/2)")
            if wk_day == 1
            else ("周日(2/2·可加训)" if has_weekend_train else "周日(2/2)")
        )
        day_tag = f"第6周(终战前)·{day_base}"
    elif is_final_single_weekend:
        day_base = "周六(加训/外出·仅1动)" if has_weekend_train else "周六(仅1动·无周日)"
        day_tag = f"第{week_no}周(末周)·{day_base}"
    else:
        if wk_day == 1:
            day_base = "周六(1/2·可加训)" if has_weekend_train else "周六(1/2)"
        else:
            day_base = "周日(2/2·可加训)" if has_weekend_train else "周日(2/2)"
        day_tag = f"第{week_no}周·{day_base}"
    cur_label = "特惠扭蛋" if is_special_event_gasha else ("额外出行" if is_weekday_outing else ("周六" if wk_day == 1 else "周日"))
    if is_final_single_weekend:
        gold_keep_unit_ev = 0.0
    elif arch.get("archetype", "training") == "training":
        gold_keep_unit_ev = 0.36 if week_no <= 4 else 0.30
    else:
        # 非训练流按当周中段留金参考窗口 [120, 220] 的真实边际金价标定（独立于当前 state["gold"]，严守 PROP-02 预算单调性）
        marg_ref = (
            calc_keep_gold_ev(220.0, state, strategy=strategy)
            - calc_keep_gold_ev(120.0, state, strategy=strategy)
        ) / 100.0
        gold_keep_unit_ev = round(min(0.60, max(0.24, marg_ref)), 3)
    scored_sat_trains = (
        score_training_turn(state, state["weekend_train_cmds"], strategy)
        if has_weekend_train
        else []
    )

    ctx = {
        "ps": ps,
        "ps_cap": ps_cap,
        "gold": gold,
        "props": props,
        "prop_max": prop_max,
        "round_num": round_num,
        "wk_day": wk_day,
        "sched_ctx": sched_ctx,
        "arch": arch,
        "arch_work_bonus": arch_work_bonus,
        "arch_gasha_mult": arch_gasha_mult,
        "arch_mg_mult": arch_mg_mult,
        "arch_shop_stat_buy": arch_shop_stat_buy,
        "week_no": week_no,
        "next_week_trains": next_week_trains,
        "lookahead_notes": lookahead_notes,
        "is_final_single_weekend": is_final_single_weekend,
        "is_weekday_outing": is_weekday_outing,
        "is_special_event_gasha": is_special_event_gasha,
        "is_gasha_continue": is_gasha_continue,
        "gasha_pool_stale": gasha_pool_stale,
        "gasha_select_cnt": gasha_select_cnt,
        "weekday_train_scored": list(weekday_train_scored or []),
        "strategy": strategy,
        "has_weekend_train": has_weekend_train,
        "day_base": day_base,
        "day_tag": day_tag,
        "cur_label": cur_label,
        "gold_keep_unit_ev": gold_keep_unit_ev,
        "scored_sat_trains": scored_sat_trains,
    }
    shop_ctx = _build_weekend_shop_optimizer(state, strategy, ctx)
    cand_ctx = _build_weekend_action_candidates(state, strategy, ctx, shop_ctx)
    dp_res = _solve_weekend_dp_routes(state, strategy, ctx, shop_ctx, cand_ctx)
    return _format_weekend_summary_and_badges(state, ctx, shop_ctx, cand_ctx, dp_res)


def is_match_day_round(state: Optional[dict] = None, exp_round: Optional[int] = None) -> bool:
    """
    判定当前是否处于比赛日（当天无常规训练，按回合倒计时的商店持续 Buff 赛前买入会空转 1 天）：
    - state['round_type'] == 3 直接认定为比赛日；
    - 老剧本 ch5：第 2/3/5/6 周周一 (R08/R15/R29/R36) 及第 7 周 R43/R45/R47/R49+；
    - 雪原剧本：R8/R36 为暴风雪+训练日（非比赛日！），比赛日为 R15/R29 + ch7 终战 R43 / ch6 决赛 R43/R45/R47/R49+。
    """
    st = state if isinstance(state, dict) else {}
    if int(st.get("round_type", 0) or 0) == 3:
        return True
    er = int(exp_round if exp_round is not None else (st.get("exp_round", 0) or 0))
    if er <= 0:
        return False
    if is_blizzard_chapter(st):
        cid = int(st.get("chapter_cfg_id", 7) or 7)
        if cid == 7:
            return er >= 43 or er in (15, 29)
        return er >= 49 or er in (15, 29, 43, 45, 47)
    return er >= 49 or er in (8, 15, 29, 36, 43, 45, 47)


def count_training_days_in_window(
    exp_round: int,
    duration_days: int,
    has_sat_train: bool = False,
    *,
    state: Optional[dict] = None,
) -> int:
    """
    计算在当前阶段回合 exp_round 买入持续 duration_days 天的商店 Buff 道具，
    实际能覆盖多少个真正的训练回合（区分 ch5 与雪原 ch7/ch6 的 R8/R36 训练日与 ch7 R43 终局）。
    """
    if exp_round <= 0:
        return min(3, duration_days)
    if state is not None and is_blizzard_chapter(state):
        cid = int(state.get("chapter_cfg_id", 7) or 7)
        wd_set = set(_BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 if cid == 6 else _BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7)
        sat_set = set(_BLIZZARD_SAT_ROUNDS_CH6 if cid == 6 else _BLIZZARD_SAT_ROUNDS_CH7)
        end_r = 43 if cid == 7 else 50
        cnt = 0
        for r in range(exp_round, min(end_r, exp_round + duration_days)):
            if r in wd_set:
                cnt += 1
            elif has_sat_train and r in sat_set:
                cnt += 1
        return cnt
    cnt = 0
    for r in range(exp_round, min(50, exp_round + duration_days)):
        if r <= 42:
            day_idx = (r - 1) % 7  # 0=周一, 1=周二, 2=周三, 3=周四, 4=周五, 5=周六, 6=周日
            if day_idx in (1, 2, 3, 4) or r in (1, 22):
                cnt += 1
            elif has_sat_train and day_idx == 5:
                cnt += 1
        else:
            if r in (44, 46) or (has_sat_train and r == 48):
                cnt += 1
    return cnt


def get_crit_ready_equipment_count(state: dict) -> tuple[int, int]:
    """
    统计当前携带的「可暴击器材」中已达暴击门槛（熟练度 >= 70）的张数，以及已识别到的可暴击器材总数。
    返回 (crit_ready_cnt, tracked_cnt)。
    """
    sup_trammel = state.get("supactor_trammel") or {}
    if sup_trammel:
        tracked = [
            int(v)
            for cfg_id, v in sup_trammel.items()
            if not _is_non_crit_equip(int(cfg_id), state)
        ]
        return sum(1 for v in tracked if v >= 70), len(tracked)

    card_trammel = state.get("supactor_card_trammel") or {}
    card_to_cfg = state.get("supactor_card_to_cfg") or {}
    tracked = []
    for cid, v in card_trammel.items():
        cfg_id = int(card_to_cfg.get(cid, cid))
        if not _is_non_crit_equip(cfg_id, state):
            tracked.append(int(v))
    return sum(1 for v in tracked if v >= 70), len(tracked)


def _calc_finals_weekday_buff_gold_opp(
    gold: int,
    price: int,
    state: dict,
    strategy: Optional[dict] = None,
) -> float:
    """决赛周 (exp_r >= 43) 平日商店多日 Buff 的留金机会成本（兼顾 R48 清仓买书/扭蛋的真实金币边际价值）。"""
    if price <= 0:
        return 0.0
    k_diff = (
        calc_keep_gold_ev(gold, state, strategy=strategy)
        - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy)
    )
    g_hi = max(0.0, float(gold))
    g_lo = max(0.0, float(gold - price))
    # R48 毕业清仓每金约换 0.25~0.35 EV 确定属性（>260 金段平滑回落至 0.12），按 [0,260] 与 (260,+∞) 连续分段积分消除阶跃断崖
    low_band = max(0.0, min(g_hi, 260.0) - min(g_lo, 260.0))
    high_band = max(0.0, g_hi - max(g_lo, 260.0))
    floor_opp = low_band * 0.25 + high_band * 0.12
    return round(max(k_diff, floor_opp), 1)


def eval_equip_boost_shop_advice(
    subcat: str,
    meta: dict,
    price: int,
    state: dict,
    scored_cmds: list,
    exp_r: int,
    day_idx: int,
    strategy: Optional[dict] = None,
) -> dict:
    """
    统一裁决商店『器材指导教程/教程+(20010/20020, state=337)』与『器材指导书/书+(1181/1182, state=301/302)』的购买建议：
    - 据官方 states.json 实证，上述 Buff 全部绑定 condition_id=1158（训练有金圈），仅在暴击训练（金圈/彩圈 val>=1）时生效；
      且 state=337 无条件附带「所有训练精力消耗+10%」副作用。
    - 因此当卡组尚无任何可暴击器材（熟练度均 <70，排除口哨/吱神）或当回合最优训练本身无暴击圈（仅白圈合训 val=0）时，严禁推荐买入。
    """
    gold = state.get("gold", 0)
    ps = state.get("ps", 130)
    days = meta.get("days", 3)
    has_sat = has_doumeki_in_lineup(state)
    cov_trains = count_training_days_in_window(exp_r, days, has_sat_train=has_sat, state=state)

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    best_cmd = best_train["cmd"] if best_train else {}
    gold_cnt = int(best_cmd.get("gold_count", 0) or 0)
    rainbow_cnt = int(best_cmd.get("rainbow_count", 0) or 0)
    crit_cnt = gold_cnt + rainbow_cnt
    panel_gain = int(best_cmd.get("total_stat_gain", 0) or 0)

    any_cmd_crit = any(
        (int(x["cmd"].get("gold_count", 0) or 0) + int(x["cmd"].get("rainbow_count", 0) or 0)) >= 1
        for x in (scored_cmds or [])
        if x.get("idx", 0) != 0 and x.get("cmd")
    )
    crit_ready_cnt, tracked_cnt = get_crit_ready_equipment_count(state)
    # 若已追踪到可暴击器材熟练度但全部 < 70，且全面板也无任何暴击圈，说明暂无能暴击的器材
    has_crit_capable = (crit_ready_cnt > 0) or any_cmd_crit or (tracked_cnt == 0)

    res = {
        "recommend": False,
        "friday_trap": False,
        "cov_trains": cov_trains,
        "now_boost": 0,
        "level": "必买" if subcat == "equip_boost_ps" else "推荐",
        "icon": "💿" if subcat == "equip_boost_ps" else "📘",
    }
    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    pot_reserve, _ = calc_weekday_shop_potion_reserve(state, scored_cmds=scored_cmds)
    spendable_gold = gold - gold_reserve - pot_reserve
    if spendable_gold < price or not has_crit_capable:
        return res

    # 比赛日当天无训练且次日不刷店，严禁提前买入按自然回合倒计时的持续 Buff（避免空转当天 1 回合）
    if is_match_day_round(state, exp_r):
        return res

    # 周六加训日 (day_idx == 5) 必空转周日+周一2天，禁推多日 Buff；第1周周一 (exp_r == 1) 与第4周海边/温泉周一 (exp_r == 22)
    # 以及雪原 R8/R36（暴风雪日非比赛直接训练）允许参与评估
    _allow_mon_train = (exp_r in (1, 8, 22, 36)) if is_blizzard_chapter(state) else (exp_r in (1, 22))
    in_window = cov_trains >= 2 and day_idx != 5 and (_allow_mon_train or day_idx in (1, 2, 3) or has_sat)
    if not in_window:
        if day_idx == 4 and not has_sat and crit_cnt >= 1:
            res["friday_trap"] = True
        return res

    # 将实机暴击预览面板增幅 × 队友/经理合训倍率 (total_bonus) 换算为统一 EV 标尺（锚定 1 EV = 0.5 终局 Rank），
    # 再与全周期留金机会成本同尺比价；实机 8 组同回合快照标定：+20%/+30%/+40% 对应预览面板增幅约 +14.6%/+21.9%/+29.2%
    props_eb = state.get("props", {})
    prop_max_eb = state.get("prop_max", {})
    rem_tr_eb = get_remaining_trains(state)
    avg_w1200 = sum(
        calc_1200_marginal_weight(sid_k, props_eb, prop_max_eb, rem_tr_eb)
        for sid_k in (101, 102, 103, 104, 105, 106)
    ) / 6.0
    if exp_r >= 43:
        gold_opp = _calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy)
    else:
        gold_opp = round(
            calc_keep_gold_ev(gold, state, strategy=strategy)
            - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy),
            1,
        )

    # 当回合合训倍率：优先复用 score_training_turn 产出的 expected_bonus_pct；仅无字段的简化测试桩按在场同伴估算
    if best_train and "expected_bonus_pct" in best_train:
        now_bonus_mult = max(1.0, min(4.5, float(best_train.get("expected_bonus_pct") or 100.0) / 100.0))
    elif best_cmd and ("mate_count" in best_cmd or "is_manager" in best_cmd or "has_xiaodeng" in best_cmd):
        has_comp_now = int(best_cmd.get("mate_count", 0) or 0) > 0 or _cmd_has_companion_npc(best_cmd, state)
        now_bonus_mult = 2.2 if has_comp_now else 1.0
    else:
        now_bonus_mult = 1.8
    p_succ_now = max(0.0, 1.0 - min(100, max(0, int(best_cmd.get("fail_rate", 0) or 0))) / 100.0)

    # 后续 (cov_trains - 1) 训暴击触发率与期望合训倍率（随卡组可暴击器材数与共鸣核心动态标定，留足保守余量）
    eff_crit_cnt = max(1, crit_ready_cnt) if tracked_cnt > 0 else 2
    p_crit_fut = {1: 0.40, 2: 0.58, 3: 0.72}.get(eff_crit_cnt, 0.80)
    if exp_r <= 14:
        stage_panel = 44.0
    elif exp_r <= 21:
        stage_panel = 54.0
    elif exp_r <= 26:
        stage_panel = 72.0
    else:
        stage_panel = 60.0
    fut_base_panel = 0.65 * stage_panel + 0.35 * min(95.0, max(32.0, float(panel_gain)))

    lineup_all_eb = set(state.get("teammate_char_ids") or []) | (
        {state["main_char_id"]} if state.get("main_char_id") else set()
    )
    synergy_hits = sum(1 for cid in (1046, 1035, 1007, 1012, 1030, 1031, 1001) if cid in lineup_all_eb)
    arch_key_eb, _, _ = _fast_strategy_archetype(strategy)
    if arch_key_eb == "training":
        fut_bonus_mult = min(2.55, 1.95 + 0.15 * synergy_hits)
    else:
        fut_bonus_mult = min(2.15, 1.35 + 0.12 * synergy_hits)

    if subcat == "equip_boost_ps":
        if ps >= 78 and (rainbow_cnt >= 1 or (gold_cnt >= 1 and panel_gain >= 36)):
            crit_pct = int(meta.get("crit_bonus_pct", 40) or 40)
            panel_delta_ratio = crit_pct * 0.0073
            now_panel_delta = panel_gain * panel_delta_ratio
            now_b = max(6, int(round(now_panel_delta)))
            now_ev_raw = now_panel_delta * now_bonus_mult * p_succ_now
            fut_per_turn_raw = p_crit_fut * (fut_base_panel * panel_delta_ratio) * fut_bonus_mult
            est_raw = now_ev_raw + max(0, cov_trains - 1) * fut_per_turn_raw
            # 实事求是扣除 state=337 所有训练精力消耗 +10% 的真实体力代价（约 2.5~3 体/训）
            best_ps_cost = int(best_cmd.get("ps", -22) or 0)
            extra_ps = int(round((0.0 if best_ps_cost >= 0 else 3.0) + max(0, cov_trains - 1) * 2.5))
            ps_pen_ev = (
                calc_stamina_potential_delta(max(0, ps - extra_ps), ps, state, is_weekend=False, strategy=strategy)
                if extra_ps > 0
                else 0.0
            )
            est_ev = round(est_raw * avg_w1200 - ps_pen_ev, 1)
            min_margin = 2.0 if exp_r >= 43 else 0.0
            res["est_ev"] = est_ev
            res["gold_opp"] = gold_opp
            if est_ev <= gold_opp + min_margin:
                return res
            res["recommend"] = True
            if cov_trains < 3:
                res["level"] = "推荐"
            res["now_boost"] = now_b
    elif subcat == "equip_boost_free":
        if crit_cnt >= 1:
            crit_pct = int(meta.get("crit_bonus_pct", 20) or 20)
            panel_delta_ratio = crit_pct * 0.0073
            now_panel_delta = panel_gain * panel_delta_ratio
            now_b = max(5, int(round(now_panel_delta)))
            now_ev_raw = now_panel_delta * now_bonus_mult * p_succ_now
            fut_per_turn_raw = p_crit_fut * (fut_base_panel * panel_delta_ratio) * fut_bonus_mult
            est_raw = now_ev_raw + max(0, cov_trains - 1) * fut_per_turn_raw
            est_ev = round(est_raw * avg_w1200, 1)
            min_margin = 2.0 if exp_r >= 43 else 0.0
            res["est_ev"] = est_ev
            res["gold_opp"] = gold_opp
            if est_ev <= gold_opp + min_margin:
                return res
            res["recommend"] = True
            res["now_boost"] = now_b
    return res


def eval_weekday_store_refresh_potion_buy(
    state: dict,
    store_items: list,
    scored_cmds: Optional[list] = None,
    *,
    min_net_ev: float = 4.0,
    strategy: Optional[dict] = None,
) -> Optional[dict]:
    """
    评估平日「明日商店刷新前最后 1 天」的高性价比稳药清仓囤货窗口（仅 R09 第 2 周周二，`store_id=8` 次日 R10 刷新）：
    - 严守留金底仓，并优先预留同店必买/高优熟练度手册 (1111/1112/1113) 预算，绝不挤占核心大件；
    - 仅选无负属性的稳定回体药（不囤扣属性苦味饮或 50% 赌狗怪味饮）；
    - 精确推演本训预期耗体 + 次日固定回体（R10 集训 +30 体）后的净有效体力与溢出情况，
      采用引擎同源 `calc_stamina_potential_delta` 与 `calc_keep_gold_ev` 逐瓶校验边际净 EV ≥ min_net_ev。
    """
    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    exp_r = int(sched_ctx.get("exp_round", state.get("exp_round", 1)) or 1)
    # 全 7 周唯一跨周末保留至周二并在周三刷新的常规商店为 store_id=8 (R01~R09 -> R10 刷新)
    if exp_r != 9 or not store_items:
        return None

    ps = int(state.get("ps", 130) or 0)
    ps_cap = get_ps_max(state)
    gold = int(state.get("gold", 0) or 0)
    wk_next_heal = int(sched_ctx.get("weekday_next_turn_heal", 0) or 0)
    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)

    # 若同店尚有更高优先级的推荐熟练度手册 (1111/1112/1113) 或设施升级书 (13010..18020) 未买，先为其预留预算，避免买药挤爆大件钱
    priority_shop_reserve = 0
    prio_cands = []
    for it in store_items:
        if not is_store_item_buyable(it):
            continue
        iid_p = int(it.get("id", 0) or 0)
        price_p = int(it.get("price", 0) or 0)
        if price_p <= 0 or gold < price_p:
            continue
        meta_p = _get_store_item_meta(iid_p, state) or {}
        if meta_p.get("cat") == "bond":
            adv = eval_shop_bond_buy_advice(iid_p, price_p, state, strategy=strategy)
            if adv["recommend"]:
                prio_cands.append((adv["net_ev"], price_p))
        elif meta_p.get("cat") == "facility":
            adv_f = eval_shop_facility_buy_advice(iid_p, price_p, state, strategy=strategy, scored_cmds=scored_cmds)
            if adv_f["recommend"]:
                prio_cands.append((adv_f["net_ev"], price_p))
    if prio_cands:
        prio_cands.sort(key=lambda x: -x[0])
        priority_shop_reserve = prio_cands[0][1]

    effective_reserve = gold_reserve + priority_shop_reserve
    if gold <= effective_reserve:
        return None

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    best_cmd = best_train["cmd"] if best_train else {}
    best_ps_delta = int(best_cmd.get("ps", -20) if best_cmd else -20)

    st_next = dict(state)
    st_next["exp_round"] = exp_r + 1

    rem_items = [dict(it) for it in store_items if is_store_item_buyable(it)]
    cur_ps = ps
    cur_gold = gold
    picked: list[dict] = []
    final_next_ps = min(ps_cap, max(0, cur_ps + best_ps_delta) + wk_next_heal)

    while True:
        spendable = cur_gold - effective_reserve
        best_step = None
        for idx, it in enumerate(rem_items):
            if int(it.get("num", 0) or 0) <= 0:
                continue
            iid = int(it.get("id", 0) or 0)
            price = int(it.get("price", 0) or 0)
            meta = _get_store_item_meta(iid, state)
            if not meta or meta.get("cat") != "stamina":
                continue
            if meta.get("is_gamble") or int(meta.get("stat_delta", 0) or 0) < 0:
                continue
            if price <= 0 or price > spendable:
                continue
            ps_gain, _ = get_store_potion_effective_ps(meta, state)
            if ps_gain <= 0:
                continue

            ps_pre_1 = min(ps_cap, cur_ps + ps_gain)
            eff_now = ps_pre_1 - cur_ps
            if eff_now < ps_gain * 0.6:
                continue

            ps_next_0 = min(ps_cap, max(0, cur_ps + best_ps_delta) + wk_next_heal)
            ps_next_1 = min(ps_cap, max(0, ps_pre_1 + best_ps_delta) + wk_next_heal)
            eff_carry = ps_next_1 - ps_next_0
            if eff_carry < max(8, ps_gain * 0.5):
                continue

            dv_ps = calc_stamina_potential_delta(
                ps_next_0,
                ps_next_1,
                st_next,
                is_weekend=False,
                strategy=strategy,
                vps_scale_override=_get_weekday_supply_vps_scale(strategy),
            )
            stat_ev = estimate_potion_stat_ev(meta, state, strategy=strategy)
            cur_buy_cnt_r09 = int(state.get("normal_store_buy_cnt", 0) or 0) + len(picked)
            imm_reb_r09, eff_reb_r09 = calc_hinata_buy3_rebate(
                state, cur_buy_cnt=cur_buy_cnt_r09, step_buys=1
            )
            gold_opp = (
                calc_keep_gold_ev(cur_gold, st_next, strategy=strategy)
                - calc_keep_gold_ev(max(0.0, float(cur_gold - price)) + eff_reb_r09, st_next, strategy=strategy)
            )
            net_ev = dv_ps + stat_ev - gold_opp
            if net_ev < min_net_ev:
                continue

            score_key = (net_ev / max(1, price), net_ev, -price)
            if best_step is None or score_key > best_step["score_key"]:
                best_step = {
                    "score_key": score_key,
                    "idx": idx,
                    "id": iid,
                    "name": meta["name"],
                    "price": price,
                    "rebate_gold": imm_reb_r09,
                    "ps_gain": ps_gain,
                    "net_ev": net_ev,
                    "ps_pre_1": ps_pre_1,
                    "ps_next_1": ps_next_1,
                }
        if best_step is None:
            break
        picked.append(best_step)
        rem_items[best_step["idx"]]["num"] = int(rem_items[best_step["idx"]]["num"]) - 1
        cur_ps = best_step["ps_pre_1"]
        cur_gold = cur_gold - best_step["price"] + int(best_step.get("rebate_gold", 0) or 0)
        final_next_ps = best_step["ps_next_1"]

    if not picked:
        return None

    # 合并同类道具便于简洁展示
    grouped: dict[int, dict] = {}
    order: list[int] = []
    for p in picked:
        iid = p["id"]
        if iid not in grouped:
            order.append(iid)
            grouped[iid] = {
                "id": iid,
                "name": p["name"],
                "count": 0,
                "unit_price": p["price"],
                "unit_ps": p["ps_gain"],
                "total_price": 0,
                "total_ps": 0,
            }
        g = grouped[iid]
        g["count"] += 1
        g["total_price"] += p["price"]
        g["total_ps"] += p["ps_gain"]

    items_out = [grouped[iid] for iid in order]
    summary_parts = [
        f"{clean_store_item_display_name(g['name'])}×{g['count']}"
        if g["count"] > 1
        else clean_store_item_display_name(g["name"])
        for g in items_out
    ]
    total_cost = sum(p["price"] for p in picked)
    total_ps = sum(p["ps_gain"] for p in picked)
    total_net_ev = round(sum(p["net_ev"] for p in picked), 1)

    return {
        "items": items_out,
        "total_cost": total_cost,
        "total_ps": total_ps,
        "total_net_ev": total_net_ev,
        "after_next_ps": final_next_ps,
        "summary_text": " / ".join(summary_parts),
        "short_text": f"{' / '.join(summary_parts)}({total_cost}金)",
    }


def _eval_teammate_emoji_shop_advice(
    price: int,
    state: dict,
    exp_r: int,
    day_idx: int,
    cov_trains: int,
    panel_gain: int,
    eff_mates_now: float,
    gold: int,
    non_pot_spendable: int,
    has_sat: bool,
    strategy: Optional[dict] = None,
) -> dict:
    """
    统一评估商店『同心护符』(21010, 5天全队友表情+5%) 的平日购买建议：
    - 训练流 (training / strategy=None)：100% 维持原有口径零漂移；
    - 非训练流 (store / gacha / minigame)：按低合训倍率重估 est_ev，并与 calc_keep_gold_ev 真实边际金价比价，
      避免向高留金/低合训流派错误推荐 100 金同心护符。
    """
    arch_key, _, _ = _fast_strategy_archetype(strategy)
    if arch_key == "training":
        now_bonus = (
            max(3, int(round(panel_gain * 0.05 * eff_mates_now * (1.25 if eff_mates_now >= 1.8 else 1.0))))
            if eff_mates_now >= 1
            else 0
        )
        est_ev = now_bonus * 1.15 + max(0, cov_trains - 1) * 11.5
        worth_ok = (exp_r < 43) or (
            est_ev > _calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy) + 2.0
        )
    else:
        now_bonus = max(2, int(round(panel_gain * 0.05 * eff_mates_now * 0.60))) if eff_mates_now >= 1 else 0
        est_ev = now_bonus * 1.0 + max(0, cov_trains - 1) * 5.2
        if exp_r >= 43:
            gold_opp = _calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy)
        else:
            gold_opp = (
                calc_keep_gold_ev(gold, state, strategy=strategy)
                - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy)
            )
        worth_ok = est_ev > gold_opp + 4.0

    level = ""
    friday_trap = False
    is_match_day = is_match_day_round(state, exp_r)
    if non_pot_spendable >= price and day_idx != 5 and not is_match_day and worth_ok:
        if cov_trains >= 3 and (eff_mates_now >= 1 or gold >= 160):
            level = "必买"
        elif cov_trains >= 2 and (day_idx != 4 or has_sat) and eff_mates_now >= 1.8 and gold >= 150:
            level = "推荐"
        elif day_idx == 4 and not has_sat:
            friday_trap = True
    return {
        "recommend": bool(level),
        "level": level,
        "friday_trap": friday_trap,
        "now_bonus": now_bonus,
        "est_ev": round(est_ev, 1),
    }


def calc_shop_stat_item_ev(
    iid: int,
    state: dict,
    strategy: Optional[dict] = None,
    *,
    cur_props: Optional[dict] = None,
    cnt: int = 1,
    rem_trains_override: Optional[int] = None,
) -> dict:
    """
    计算平日/周末商店纯属性道具 (cat=='stat') 的动态有效属性 EV（复用 calc_stat_gain_ev、商店流物理乘区与雪原 store_ppa）。
    """
    is_bliz = is_blizzard_chapter(state)
    meta = _get_store_item_meta(iid, state)
    if not meta or meta.get("cat") != "stat":
        return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(cur_props or state.get("props", {})), "tag": ""}
    strat_eff = strategy if strategy is not None else _get_default_strategy()
    props_in = dict(cur_props if cur_props is not None else (state.get("props") or {}))
    prop_max = state.get("prop_max") or {}
    round_num = int(state.get("round", 1) or 1)
    rem_trains_now = get_remaining_trains(state) if rem_trains_override is None else int(rem_trains_override)
    rec_stats = get_char_rec_stats(state)

    mode = meta.get("mode", "single")
    st_id = int(meta.get("stat", 0) or 0)
    raw_gain_meta = meta.get("gain")
    raw_per_stat_meta = meta.get("per_stat")
    if raw_gain_meta is None and raw_per_stat_meta is None:
        return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(props_in), "tag": "数值待核验"}
    raw_per = int(raw_gain_meta if raw_gain_meta is not None else (raw_per_stat_meta or 20))
    per_stat = int(raw_per_stat_meta if raw_per_stat_meta is not None else raw_per)
    ppa_pct = 0
    if is_bliz and meta.get("uses_store_ppa"):
        ppa_bucket = int(meta.get("ppa_bucket", 2) or 2)
        ppa_pct = _get_blizzard_store_eff_ppa(state, ppa_bucket)
    restock_pct = _get_shelf_item_restock_effect_pct(int(iid), state)
    eff_ppa_tot = ppa_pct + restock_pct
    eff_raw_per = (raw_per * (100 + eff_ppa_tot)) // 100 if eff_ppa_tot > 0 else raw_per
    eff_per_stat = (per_stat * (100 + eff_ppa_tot)) // 100 if eff_ppa_tot > 0 else per_stat
    sim_p = dict(props_in)
    tot_ev = 0.0
    tot_real = 0.0

    for _ in range(max(1, cnt)):
        if mode == "all_6":
            for k in range(101, 107):
                ev_k, real_k = calc_stat_gain_ev(k, eff_per_stat, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(per_stat, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                tot_ev += ev_k
                tot_real += real_k
                sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
        elif mode == "rec_2":
            for k in rec_stats:
                ev_k, real_k = calc_stat_gain_ev(k, eff_per_stat, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(per_stat, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                tot_ev += ev_k
                tot_real += real_k
                sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
        elif mode == "dual_observed":
            obs_dims = tuple(int(x) for x in (meta.get("observed_stats") or rec_stats[:2]))
            for k in obs_dims:
                ev_k, real_k = calc_stat_gain_ev(k, eff_per_stat, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(per_stat, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                tot_ev += ev_k
                tot_real += real_k
                sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
        elif mode == "rec_1":
            ev_sum = 0.0
            real_sum = 0.0
            step_reals = {}
            for k in rec_stats:
                ev_k, real_k = calc_stat_gain_ev(k, eff_raw_per, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(raw_per, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                ev_sum += 0.5 * ev_k
                real_sum += 0.5 * real_k
                step_reals[k] = real_k
            tot_ev += ev_sum
            tot_real += real_sum
            for k, rk in step_reals.items():
                sim_p[k] = min(prop_max.get(k, 1600), int(round(sim_p.get(k, 200) + 0.5 * rk)))
        elif mode == "rand_1":
            ev_sum = 0.0
            real_sum = 0.0
            for k in range(101, 107):
                ev_k, real_k = calc_stat_gain_ev(k, eff_raw_per, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
                if is_bliz and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(raw_per, eff_ppa_tot, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
                ev_sum += ev_k / 6.0
                real_sum += real_k / 6.0
            tot_ev += ev_sum
            tot_real += real_sum
        else:
            ev_k, real_k = calc_stat_gain_ev(st_id, eff_raw_per, sim_p, prop_max, strat_eff, round_num, True, rem_trains_now)
            if is_bliz and eff_ppa_tot > 0:
                real_k = apply_blizzard_ppa(raw_per, eff_ppa_tot, sim_p.get(st_id, 200), prop_cap=prop_max.get(st_id, 1600))
            tot_ev += ev_k
            tot_real += real_k
            sim_p[st_id] = min(prop_max.get(st_id, 1600), sim_p.get(st_id, 200) + real_k)

    arch_key_st, _, _ = _fast_strategy_archetype(strat_eff)
    if arch_key_st == "store":
        tot_ev *= calc_store_lineup_mult(state, strat_eff, _classify_store_stat_tier(meta), is_state_item=False)

    raw_tot = (eff_per_stat * 6 if mode == "all_6" else (eff_per_stat * 2 if mode in ("rec_2", "dual_observed") else eff_raw_per)) * max(1, cnt)
    real_disp = int(round(tot_real)) if abs(tot_real - round(tot_real)) < 0.05 else round(tot_real, 1)
    ppa_sfx = f"·加成+{ppa_pct}%" if ppa_pct > 0 else ""
    if mode == "all_6":
        p_tot = eff_per_stat * max(1, cnt)
        tag = f"全属性+{p_tot}·实+{real_disp}{ppa_sfx}" if real_disp < raw_tot else f"全属性+{p_tot}·共+{raw_tot}{ppa_sfx}"
    elif mode == "rec_1":
        rec_s = "/".join(STAT_NAMES.get(k, str(k)) for k in rec_stats)
        tag = f"随机推+{raw_tot}·实均+{real_disp}" if real_disp < raw_tot else f"随机推+{raw_tot}·{rec_s}"
    elif mode in ("rec_2", "dual_observed"):
        lbl_d = "双推" if mode == "rec_2" else "双维"
        tag = f"{lbl_d}+{raw_tot}·实+{real_disp}{ppa_sfx}" if real_disp < raw_tot else f"{lbl_d}+{raw_tot}{ppa_sfx}"
    elif mode == "rand_1":
        tag = f"随机+{raw_tot}·实均+{real_disp}{ppa_sfx}" if real_disp < raw_tot else f"随机+{raw_tot}{ppa_sfx}"
    else:
        st_nm = STAT_NAMES.get(st_id, "属性")
        tag = f"+{raw_tot}{st_nm}·实+{real_disp}{ppa_sfx}" if real_disp < raw_tot else f"+{raw_tot}{st_nm}{ppa_sfx}"

    return {
        "ev": round(tot_ev, 1),
        "real_gain": tot_real,
        "raw_gain": raw_tot,
        "next_props": sim_p,
        "tag": tag,
    }


def _eval_final_clearance_stamina_stat_item(
    iid: int,
    state: dict,
    strategy: Optional[dict],
    cur_props: dict,
    cnt: int = 1,
) -> dict:
    """
    终局决赛清仓专用（无后续训练，体力=0价值）：
    计算带正向属性增量的体力药水（如 31200 牧场牛奶、1141/1142/31053/31054 酸奶）的精确属性 EV 与递推属性。
    """
    meta = _get_store_item_meta(iid, state)
    if not meta or meta.get("cat") != "stamina":
        return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(cur_props), "tag": ""}
    raw_delta = float(meta.get("stat_delta", 0) or 0)
    if raw_delta <= 0.0:
        return {"ev": 0.0, "real_gain": 0.0, "raw_gain": 0, "next_props": dict(cur_props), "tag": ""}
    strat_eff = strategy if strategy is not None else _get_default_strategy()
    is_bliz = is_blizzard_chapter(state)
    prop_max = state.get("prop_max") or {}
    round_num = int(state.get("round", 1) or 1)
    rec_stats = tuple(k for k in get_char_rec_stats(state) if k in (101, 102, 103, 104, 105, 106)) or (101, 102)
    mode = str(meta.get("mode") or "rand_1")
    base_i = int(round(raw_delta))
    ppa_pct = 0
    if is_bliz and meta.get("uses_store_ppa"):
        bucket = int(meta.get("ppa_bucket", 3) or 3)
        ppa_pct = _get_blizzard_store_eff_ppa(state, bucket)
    eff_raw = (base_i * (100 + ppa_pct)) // 100 if ppa_pct > 0 else base_i
    target_sids = rec_stats if mode == "rec_1" else (101, 102, 103, 104, 105, 106)
    sim_p = dict(cur_props)
    tot_ev = 0.0
    tot_real = 0.0
    inv_n = 1.0 / float(len(target_sids))
    for _ in range(max(1, int(cnt))):
        step_ev = 0.0
        step_real = 0.0
        step_reals = {}
        for k in target_sids:
            ev_k, real_k = calc_stat_gain_ev(
                k, eff_raw, sim_p, prop_max, strat_eff, round_num, True, 0
            )
            if is_bliz and ppa_pct > 0:
                real_k = apply_blizzard_ppa(base_i, ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600))
            step_ev += ev_k * inv_n
            step_real += real_k * inv_n
            step_reals[k] = real_k
        tot_ev += step_ev
        tot_real += step_real
        if mode == "rec_1":
            for k, rk in step_reals.items():
                sim_p[k] = min(prop_max.get(k, 1600), int(round(sim_p.get(k, 200) + rk * inv_n)))
    raw_tot = eff_raw * max(1, int(cnt))
    real_disp = int(round(tot_real)) if abs(tot_real - round(tot_real)) < 0.05 else round(tot_real, 1)
    lbl = "随机推" if mode == "rec_1" else "随机"
    tag = f"{lbl}+{raw_tot}·实均+{real_disp}" if real_disp < raw_tot else f"{lbl}+{raw_tot}"
    return {
        "ev": round(tot_ev, 1),
        "real_gain": tot_real,
        "raw_gain": raw_tot,
        "next_props": sim_p,
        "tag": tag,
    }


def plan_final_match_shop_clearance(
    state: dict,
    strategy: Optional[dict] = None,
    *,
    avail_gold: Optional[int] = None,
    init_props: Optional[dict] = None,
) -> dict:
    """
    终局决赛清仓（R49 / 雪原 ch7 R43 / left_round==0，无后续训练）精确有界背包求解器：
    1. 优先收集所有 0 金正收益免费福利（含 31056/31057 送金币礼盒，自动将领到的金币并入付费背包预算；决战日不延后买满赠礼）；
    2. 收录所有在终局有正属性收益的付费道具：纯属性秘籍/饮料/三明治、白神 2★ 特供，以及带正向属性的体力药水（如 31200 牧场牛奶、酸奶）；
       数值待核验且 EV<=0 的道具（如 31083 双维特调饮）不参与抢占预算；
    3. 按真实库存与预算做精确 DFS 动态递推（处理跨 1200 折半、触顶截断、策略/专项权重与雪原买5/买15赠礼跳档奖励），
       返回唯一最优清仓清单（同收益优先面板实收更高 → 花费更少 → 次数更少 → 稳定单维/推荐属性优先）。
    """
    if not isinstance(state, dict):
        return {
            "gold": 0,
            "effective_gold": 0,
            "free_gold_bonus": 0,
            "cost": 0,
            "rem_gold": 0,
            "ev": 0.0,
            "real_gain": 0.0,
            "gift_triggered": [],
            "items": [],
        }

    strat_eff = strategy if strategy is not None else _get_default_strategy()
    base_gold = max(0, int(avail_gold if avail_gold is not None else (state.get("gold", 0) or 0)))
    props_start = dict(init_props if init_props is not None else (state.get("props") or {}))
    prop_max = state.get("prop_max") or {}
    is_bliz = is_blizzard_chapter(state)
    rec_stats = tuple(k for k in get_char_rec_stats(state) if k in (101, 102, 103, 104, 105, 106))
    rec_set = set(rec_stats)

    def _resolve_clean_name(iid: int, meta: Optional[dict], is_shira_free: bool, is_shira_sp: bool) -> str:
        if is_shira_free:
            return resolve_shirakami_store_item_name(iid, 0, state, fallback_free="白神免费强力商品")
        if is_shira_sp:
            return "白神超强力商品"
        if isinstance(meta, dict) and meta.get("name"):
            return clean_store_item_display_name(str(meta["name"]))
        if is_bliz and 30000 <= iid <= 30999:
            return f"商品#{iid}"
        return f"道具#{iid}"

    free_gold_items: list[dict] = []
    free_other_items: list[dict] = []
    zero_restock_cands: list[dict] = []
    paid_cands: list[dict] = []
    seen_ids: set[int] = set()
    free_gold_bonus = 0
    free_buy_cnt = 0
    shelf_has_gift5 = False
    shelf_has_gift15 = False
    arashi_prof_clr = get_arashiyama_restock_profile(state)
    arashi_clr_active = bool(arashi_prof_clr["active"] and arashi_prof_clr["rem_total"] > 0)

    for it in (state.get("store_items") or []):
        if not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        inum = max(0, int(it.get("num", 0) or 0))
        iprice = max(0, int(it.get("price", 0) or 0))
        if iid <= 0 or inum <= 0 or iid in seen_ids:
            continue
        if iid == BLIZZARD_STORE_FREE_GIFT_ID:
            shelf_has_gift5 = True
        elif iid == 31223:
            shelf_has_gift15 = True

        meta = _get_store_item_meta(iid, state)
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, iprice, state)

        if iprice == 0 and is_recommended_free_store_item(it, state):
            seen_ids.add(iid)
            nm = _resolve_clean_name(iid, meta, is_shira_free, is_shira_sp)
            gold_gain = int((meta or {}).get("gold_gain", 0) or 0)
            is_shira_gold_gift = bool(is_shira_free and iid in SHIRAKAMI_GOLD_GIFT_IDS)
            is_zero_restockable = is_store_item_arashiyama_restockable(it, state)
            entry_f = {
                "id": iid,
                "kind": "free_urgent" if (gold_gain > 0 or is_shira_gold_gift) else "free",
                "name": nm,
                "count": inum,
                "price": 0,
                "ev": 0.0,
                "real_gain": 0.0,
                "tag": f"领+{gold_gain * inum}金" if gold_gain > 0 else ("领零用钱" if is_shira_gold_gift else "0金免费"),
            }
            if gold_gain > 0 or is_shira_gold_gift:
                free_buy_cnt += inum
                free_gold_bonus += gold_gain * inum
                free_gold_items.append(entry_f)
            elif arashi_clr_active and is_zero_restockable and not is_shira_free:
                # 暂存 0 金但原价 > 0 的折后可补货品，稍后与买得起连补的付费大件比较单槽 EV：
                # 仅当存在单槽 EV 显著更高的可连补付费大件时才后置（避免 200 金买不起 150 金大件连补时误压 0 金特调饮料+）
                zero_ev_1 = 0.0
                if isinstance(meta, dict) and meta.get("cat") == "stat":
                    zero_ev_1 = float(
                        calc_shop_stat_item_ev(iid, state, strat_eff, cur_props=props_start, cnt=1, rem_trains_override=0).get("ev", 0.0) or 0.0
                    )
                elif isinstance(meta, dict) and meta.get("cat") == "stamina" and float(meta.get("stat_delta", 0) or 0) > 0:
                    zero_ev_1 = float(_eval_final_clearance_stamina_stat_item(iid, state, strat_eff, props_start, cnt=1).get("ev", 0.0) or 0.0)
                zero_restock_cands.append({"entry": entry_f, "unit_ev": zero_ev_1})
            else:
                free_buy_cnt += inum
                free_other_items.append(entry_f)
            continue

        if iprice <= 0:
            continue

        # 暂先收录所有可能买得起的付费属性候选（后续按 effective_gold 过滤）
        cand_kind = ""
        det_rank = 0
        tie_score = 0.0
        if is_shira_sp and not is_shira_free:
            cand_kind = "special"
            det_rank = 5
            tie_score = 1000.0
        elif isinstance(meta, dict) and meta.get("cat") == "stat":
            cand_kind = "stat"
            mode_m = str(meta.get("mode") or "single")
            det_rank = {"single": 4, "rec_2": 3, "dual_observed": 3, "all_6": 2, "rec_1": 1, "rand_1": 0}.get(mode_m, 1)
            if mode_m == "single":
                st_k = int(meta.get("stat", 0) or 0)
                cur_v = int(props_start.get(st_k, 200))
                max_v = max(1, int(prop_max.get(st_k, 1600)))
                tie_score = (1000.0 if st_k in rec_set else 0.0) + (1.0 - min(1.0, cur_v / float(max_v))) * 100.0
            elif mode_m in ("rec_2", "rec_1"):
                tie_score = 500.0
        elif isinstance(meta, dict) and meta.get("cat") == "stamina" and float(meta.get("stat_delta", 0) or 0) > 0.0:
            cand_kind = "stamina_stat"
            mode_m = str(meta.get("mode") or "rand_1")
            det_rank = 1 if mode_m == "rec_1" else 0
            tie_score = 400.0 if mode_m == "rec_1" else 0.0

        if not cand_kind:
            continue
        seen_ids.add(iid)
        nm = _resolve_clean_name(iid, meta, is_shira_free, is_shira_sp)
        paid_cands.append({
            "id": iid,
            "kind": cand_kind,
            "name": nm,
            "num": inum,
            "price": iprice,
            "det_rank": det_rank,
            "tie_score": tie_score,
            "is_restockable": is_store_item_arashiyama_restockable(it, state),
        })

    # 若带日向巡(1047)，先领 0 元免费品本身跨过 3 的倍数时立刻落袋 +30 金并入终局可用预算
    base_buy_cnt = max(0, int(state.get("normal_store_buy_cnt", 0) or 0))
    post_free_buy_cnt = base_buy_cnt + free_buy_cnt
    has_hinata_clr = get_hinata_rebate_cap(state) > 0
    free_hinata_rebate = (
        calc_hinata_buy3_rebate(state, cur_buy_cnt=base_buy_cnt, step_buys=free_buy_cnt, allow_progress_credit=False)[0]
        if (has_hinata_clr and free_buy_cnt > 0)
        else 0
    )
    effective_gold = base_gold + free_gold_bonus + free_hinata_rebate
    free_all = free_gold_items + free_other_items

    def _eval_one(cand: dict, cur_p: dict) -> dict:
        if cand["kind"] == "special":
            return {"ev": 95.0, "real_gain": 0.0, "next_props": cur_p, "tag": "白神2★特供"}
        if cand["kind"] == "stat":
            return calc_shop_stat_item_ev(
                cand["id"], state, strat_eff, cur_props=cur_p, cnt=1, rem_trains_override=0
            )
        return _eval_final_clearance_stamina_stat_item(cand["id"], state, strat_eff, cur_p, cnt=1)

    # 带日向巡时，先买便宜件触发 +30 金可能解封原买不起的贵货，因此按最多可能返现上界放宽候选筛选
    max_possible_hinata_rebate = (
        calc_hinata_buy3_rebate(
            state,
            cur_buy_cnt=post_free_buy_cnt,
            step_buys=sum(int(c["num"]) for c in paid_cands),
            allow_progress_credit=False,
        )[0]
        if (has_hinata_clr and paid_cands)
        else 0
    )
    # 过滤掉买不起或初始单件 EV <= 0 的候选（如已触顶或 31083 数值待核验）
    viable_cands: list[dict] = []
    for c in paid_cands:
        if c["price"] > effective_gold + max_possible_hinata_rebate:
            continue
        ev1 = _eval_one(c, props_start)
        u_ev = float(ev1.get("ev", 0.0) or 0.0)
        if u_ev <= 0.0:
            continue
        c["unit_ev"] = u_ev
        c["unit_real"] = float(ev1.get("real_gain", 0.0) or 0.0)
        viable_cands.append(c)

    # 决议 0 金折后可补货品（zero_restock_cands）是排前免费先领，还是后置防偷大件补货槽：
    # 只有当货架存在「当前预算买得起连补（>=2件价）且单槽 EV 显著高于该 0 金折后品」的付费大件时才后置！
    deferred_restock_free_items: list[dict] = []
    if zero_restock_cands:
        top_affordable_paid_slot_ev = 0.0
        if arashi_clr_active and viable_cands:
            for vc in viable_cands:
                if not vc.get("is_restockable"):
                    continue
                m_vc = calc_arashiyama_item_chain_metrics(
                    int(vc["id"]),
                    int(vc["price"]),
                    float(vc["unit_ev"]),
                    effective_gold,
                    0.0,
                    state,
                    profile=arashi_prof_clr,
                    is_restockable=True,
                    stock_num=int(vc["num"]),
                    is_stat_like=True,
                )
                if m_vc["per_slot_net_ev"] > top_affordable_paid_slot_ev:
                    top_affordable_paid_slot_ev = float(m_vc["per_slot_net_ev"])
        extra_front_free_qty = 0
        for zc in zero_restock_cands:
            z_ev = float(zc["unit_ev"])
            if top_affordable_paid_slot_ev > 0.0 and top_affordable_paid_slot_ev >= max(25.0, z_ev * 1.4):
                deferred_restock_free_items.append(zc["entry"])
            else:
                free_other_items.append(zc["entry"])
                extra_front_free_qty += int(zc["entry"].get("count", 1) or 1)
        if extra_front_free_qty > 0:
            if has_hinata_clr:
                add_reb = calc_hinata_buy3_rebate(
                    state,
                    cur_buy_cnt=post_free_buy_cnt,
                    step_buys=extra_front_free_qty,
                    allow_progress_credit=False,
                )[0]
                effective_gold += add_reb
            post_free_buy_cnt += extra_front_free_qty
            free_all = free_gold_items + free_other_items

    # 按单金 EV 效率降序排列，常规货架 <=7 格完全无剪枝穷举；异常大货架安全截断前 12 格
    viable_cands.sort(key=lambda x: (-(x["unit_ev"] / max(1, x["price"])), -x["unit_ev"], -x["tie_score"], x["id"]))
    if len(viable_cands) > 12:
        viable_cands = viable_cands[:12]
    # 带日向巡时按单价升序遍历，确保“先买便宜件凑满 3 触发 +30 金、再买原超预算贵货”的合法顺序全部可达
    if has_hinata_clr and len(viable_cands) > 1:
        viable_cands.sort(key=lambda x: (int(x["price"]), -float(x["unit_ev"]), int(x["id"])))

    # 雪原买满赠礼（买5赠礼 31222 / 再买10件即累计15件 31223 神秘补给箱）跳档奖励
    can_trigger_gift5 = bool(is_bliz and not shelf_has_gift5 and post_free_buy_cnt < int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD))
    can_trigger_gift15 = bool(is_bliz and not shelf_has_gift15 and post_free_buy_cnt < 15)

    def _gift_milestone_bonus(paid_qty: int, cur_p: dict) -> tuple[float, float, list[str]]:
        if not is_bliz or paid_qty <= 0:
            return 0.0, 0.0, []
        tot_cnt = post_free_buy_cnt + paid_qty
        b_ev = 0.0
        b_real = 0.0
        names: list[str] = []
        if can_trigger_gift5 and tot_cnt >= int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD):
            g5 = calc_shop_stat_item_ev(
                BLIZZARD_STORE_FREE_GIFT_ID, state, strat_eff, cur_props=cur_p, cnt=1, rem_trains_override=0
            )
            g5_ev = float(g5.get("ev", 0.0) or 0.0)
            if g5_ev > 0.0:
                b_ev += g5_ev
                b_real += float(g5.get("real_gain", 0.0) or 0.0)
                names.append("买5赠礼")
        if can_trigger_gift15 and tot_cnt >= 15:
            g15 = calc_shop_stat_item_ev(
                31223, state, strat_eff, cur_props=cur_p, cnt=1, rem_trains_override=0
            )
            g15_ev = float(g15.get("ev", 0.0) or 0.0)
            if g15_ev > 0.0:
                b_ev += g15_ev
                b_real += float(g15.get("real_gain", 0.0) or 0.0)
                names.append("神秘补给箱")
        return b_ev, b_real, names

    # 比较键：(总EV, 总真实面板增量, -总花费, -总购买件数, 确定性分, 短板/推荐属性破平, -最小ID序列)
    best_key: tuple = (0.0, 0.0, 0, 0, -1, -1.0, ())
    best_picked: list[dict] = []
    best_spent = 0
    best_rem_gold = effective_gold
    best_ev = 0.0
    best_real = 0.0
    best_gifts: list[str] = []

    def _dfs(
        idx: int,
        rem_g: int,
        cur_p: dict,
        acc_ev: float,
        acc_real: float,
        spent_g: int,
        paid_qty: int,
        det_sum: int,
        tie_sum: float,
        picked: list[dict],
    ) -> None:
        nonlocal best_key, best_picked, best_spent, best_rem_gold, best_ev, best_real, best_gifts
        if idx >= len(viable_cands) or rem_g <= 0:
            if picked:
                g_ev, g_real, g_names = _gift_milestone_bonus(paid_qty, cur_p)
                arashi_clr_ev = 0.0
                if arashi_clr_active:
                    # 终局清仓按「总预算下首购顶级大件的岚山补货升级红利」加权（使用 effective_gold 而非 rem_g）：
                    # 1) 绝不诱导 DFS 故意不买当前货架明明能兜底买下的第 2 件商品（[A,B] 仍严格优于 [A]）；
                    # 2) 当大件与多件便宜货互斥抢预算时，真实反映「先买大件吃满补货槽/叠层」相对便宜货的上限优势。
                    best_item_upgrade = 0.0
                    avg_ev_per_g = acc_ev / max(1.0, float(spent_g)) if spent_g > 0 else 0.0
                    for x_pk in picked:
                        if not x_pk.get("is_restockable"):
                            continue
                        p_x = int(x_pk["price"])
                        c_x = max(1, int(x_pk.get("count", 1) or 1))
                        u_x = float(x_pk.get("ev", 0.0) or 0.0) / float(c_x)
                        m_x = calc_arashiyama_item_chain_metrics(
                            int(x_pk["id"]),
                            p_x,
                            u_x,
                            effective_gold,
                            avg_ev_per_g,
                            state,
                            profile=arashi_prof_clr,
                            is_restockable=True,
                            stock_num=c_x,
                            is_stat_like=True,
                        )
                        if m_x["expected_extra_net_ev"] > best_item_upgrade:
                            best_item_upgrade = float(m_x["expected_extra_net_ev"])
                    arashi_clr_ev = round(best_item_upgrade, 2)
                tot_ev = round(acc_ev + g_ev + arashi_clr_ev, 2)
                tot_real = round(acc_real + g_real, 2)
                cand_key = (
                    tot_ev,
                    tot_real,
                    -spent_g,
                    -paid_qty,
                    det_sum,
                    round(tie_sum, 2),
                    tuple(-int(x["id"]) for x in picked),
                )
                if cand_key > best_key:
                    best_key = cand_key
                    best_picked = [dict(x) for x in picked]
                    best_spent = spent_g
                    best_rem_gold = rem_g
                    best_ev = round(acc_ev + g_ev, 2)
                    best_real = tot_real
                    best_gifts = g_names
            return

        cand = viable_cands[idx]
        # 分支 0：不买该商品
        _dfs(idx + 1, rem_g, cur_p, acc_ev, acc_real, spent_g, paid_qty, det_sum, tie_sum, picked)

        price_c = int(cand["price"])
        stock_c = int(cand["num"])
        if price_c <= 0 or stock_c <= 0 or rem_g < price_c:
            return

        sim_p = cur_p
        sim_rem_g = rem_g
        item_ev_acc = 0.0
        item_real_acc = 0.0
        last_tag = ""
        for cnt in range(1, stock_c + 1):
            if sim_rem_g < price_c:
                break
            step_res = _eval_one(cand, sim_p)
            step_ev = float(step_res.get("ev", 0.0) or 0.0)
            if step_ev <= 0.0:
                break
            step_reb = (
                calc_hinata_buy3_rebate(
                    state,
                    cur_buy_cnt=post_free_buy_cnt + paid_qty + cnt - 1,
                    step_buys=1,
                    allow_progress_credit=False,
                )[0]
                if has_hinata_clr
                else 0
            )
            sim_rem_g = sim_rem_g - price_c + step_reb
            item_ev_acc += step_ev
            item_real_acc += float(step_res.get("real_gain", 0.0) or 0.0)
            sim_p = step_res["next_props"]
            last_tag = str(step_res.get("tag") or "")
            picked.append({
                "id": cand["id"],
                "kind": "stat",
                "name": cand["name"],
                "count": cnt,
                "price": price_c,
                "ev": round(item_ev_acc, 1),
                "real_gain": round(item_real_acc, 1),
                "tag": last_tag,
                "is_restockable": bool(cand.get("is_restockable", False)),
            })
            _dfs(
                idx + 1,
                sim_rem_g,
                sim_p,
                acc_ev + item_ev_acc,
                acc_real + item_real_acc,
                spent_g + cnt * price_c,
                paid_qty + cnt,
                det_sum + int(cand["det_rank"]) * cnt,
                tie_sum + float(cand["tie_score"]) * cnt,
                picked,
            )
            picked.pop()

    if viable_cands and effective_gold > 0:
        _dfs(0, effective_gold, props_start, 0.0, 0.0, 0, 0, 0, 0.0, [])

    # 保持真实可执行购买先后序：高价值优先，但当带日向返现需要先买便宜件凑足预算解锁贵货时，
    # 自动把当前余额买得起的垫件排到贵货之前，避免出现「先买①但现金不够」的死锁顺序。
    ordered_paid: list[dict] = []
    if best_picked:
        remaining = list(best_picked)
        sim_gold = effective_gold
        sim_buy_cnt = post_free_buy_cnt
        while remaining:
            affordable: list[tuple[int, dict, int, int]] = []
            for idx_r, it_r in enumerate(remaining):
                p_r = int(it_r.get("price", 0) or 0)
                c_r = max(1, int(it_r.get("count", 1) or 1))
                g_tmp = sim_gold
                b_tmp = sim_buy_cnt
                ok_all = True
                for _ in range(c_r):
                    if g_tmp < p_r:
                        ok_all = False
                        break
                    reb_step = (
                        calc_hinata_buy3_rebate(
                            state,
                            cur_buy_cnt=b_tmp,
                            step_buys=1,
                            allow_progress_credit=False,
                        )[0]
                        if has_hinata_clr
                        else 0
                    )
                    g_tmp = g_tmp - p_r + reb_step
                    b_tmp += 1
                if ok_all:
                    affordable.append((idx_r, it_r, g_tmp, b_tmp))
            if affordable:
                # 优先挑当前可买完中 EV 最高者；若剩余中存在当前买不起的贵货（需垫件凑日向返现），
                # 先优先挑能立刻带来返现或推进买3进度的便宜可买件，防止先花光钱导致贵货仍买不起。
                has_locked = len(affordable) < len(remaining)
                if has_locked and has_hinata_clr:
                    affordable.sort(
                        key=lambda t: (
                            -(t[2] - sim_gold),  # 净现金变化更大（触发返现/少花钱）优先
                            int(t[1].get("price", 0)) * max(1, int(t[1].get("count", 1) or 1)),
                            -float(t[1].get("ev", 0.0)),
                            int(t[1].get("id", 0)),
                        )
                    )
                else:
                    if arashi_clr_active:
                        def _clr_arashi_key(t: tuple[int, dict, int, int]) -> tuple:
                            it_t = t[1]
                            cnt_t = max(1, int(it_t.get("count", 1) or 1))
                            u_ev_t = float(it_t.get("ev", 0.0) or 0.0) / float(cnt_t)
                            m_t = calc_arashiyama_item_chain_metrics(
                                int(it_t.get("id", 0) or 0),
                                int(it_t.get("price", 0) or 0),
                                u_ev_t,
                                sim_gold,
                                0.0,
                                state,
                                profile=arashi_prof_clr,
                                is_restockable=bool(it_t.get("is_restockable", False)),
                                stock_num=cnt_t,
                                is_stat_like=True,
                            )
                            return (
                                -(1 if m_t["is_stacking"] else 0),
                                -(1 if (m_t["can_restock"] and m_t["per_slot_net_ev"] > 0.0) else 0),
                                -m_t["per_slot_net_ev"],
                                -u_ev_t,
                                -int(it_t.get("price", 0) or 0),
                                int(it_t.get("id", 0) or 0),
                            )
                        affordable.sort(key=_clr_arashi_key)
                    else:
                        affordable.sort(
                            key=lambda t: (
                                -float(t[1].get("ev", 0.0)),
                                -int(t[1].get("price", 0)) * max(1, int(t[1].get("count", 1) or 1)),
                                int(t[1].get("id", 0)),
                            )
                        )
                pick_idx, pick_item, next_g, next_b = affordable[0]
                ordered_paid.append(pick_item)
                sim_gold = next_g
                sim_buy_cnt = next_b
                remaining.pop(pick_idx)
            else:
                remaining.sort(
                    key=lambda x: (
                        -float(x.get("ev", 0.0)),
                        -int(x.get("price", 0)) * max(1, int(x.get("count", 1) or 1)),
                        int(x.get("id", 0)),
                    )
                )
                ordered_paid.extend(remaining)
                break
    all_items = free_all + ordered_paid + deferred_restock_free_items
    return {
        "gold": base_gold,
        "effective_gold": effective_gold,
        "free_gold_bonus": free_gold_bonus,
        "cost": best_spent,
        "rem_gold": max(0, best_rem_gold),
        "ev": round(best_ev, 1),
        "real_gain": round(best_real, 1),
        "gift_triggered": best_gifts,
        "items": all_items,
    }


def eval_weekday_store_stat_buy_advice(
    state: dict,
    store_items: list,
    *,
    strategy: Optional[dict] = None,
    scored_cmds: Optional[list] = None,
) -> Optional[dict]:
    """
    平日高性价比属性货与白神 2★ 特殊商品 (30001..30060) 购买建议：
    - 老剧本 ch5 与雪原常规平日仅商店流 (archetype == 'store') 生效，训练流/扭蛋流/小游戏流恒返 None；
    - 雪原剧本刷店前夜（exp_r in (9, 44)，次日刷店错过即无，含 R44 终店前 31206 盲盒三明治等高 ROI 大件）对全流派开放，
      且严守底仓与药水预留，要求净赚显著 (net_ev >= 8.0 且 gross_ev / price >= 0.65)，避免误推常规低性价比属性书；
    - 显式绕过 STORE_ITEM_CATALOG 识别白神 30001..30060 特殊商品（price <= 35, 95.0 EV）；
    - 商店流常规平日要求 net_ev >= 6.0，R09/R44 刷店前最后一天放宽至 net_ev >= 2.0。
    """
    if not store_items:
        return None
    arch_key, _, _ = _fast_strategy_archetype(strategy)
    exp_r = infer_exp_round(state)
    is_refresh_day = exp_r in (9, 44)
    is_blz_refresh_open = is_blizzard_chapter(state) and is_refresh_day
    if arch_key != "store" and not is_blz_refresh_open:
        return None
    has_shira_paid_item = (
        arch_key == "store"
        and any(
            (lambda r: r[0] and not r[1])(is_shirakami_special_store_item(it.get("id", 0), it.get("price", 0), state))
            for it in store_items
            if is_store_item_buyable(it)
        )
    )

    gold = int(state.get("gold", 0) or 0)
    gold_task = state.get("active_gold_task")
    has_gold_task = bool(
        gold_task
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    )
    if has_gold_task and gold < 680:
        return None

    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    pot_reserve, _ = calc_weekday_shop_potion_reserve(state, scored_cmds=scored_cmds)
    spendable = gold - gold_reserve - pot_reserve
    if spendable <= 0 and not has_shira_paid_item:
        return None

    min_net_ev = (2.0 if is_refresh_day else 6.0) if arch_key == "store" else 8.0
    is_blz_defer_ppa_weekday = (
        is_blizzard_chapter(state)
        and (not is_refresh_day)
        and exp_r < 45
        and int((state.get("building_levels_by_mat") or {}).get(22, 0) or 0) < 9
    )
    base_kg = calc_keep_gold_ev(gold, state, strategy=strategy)
    arashi_prof_wd = get_arashiyama_restock_profile(state)
    arashi_wd_active = bool(arashi_prof_wd["active"] and arashi_prof_wd["rem_total"] > 0)
    wd_gold_unit_opp = (
        max(0.0, (base_kg - calc_keep_gold_ev(max(0, gold - 100), state, strategy=strategy)) / 100.0)
        if gold > 0
        else 0.35
    )

    cands: list[dict] = []
    for it in store_items:
        if not is_store_item_buyable(it):
            continue
        num = int(it.get("num", 0) or 0)
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, state)
        uses_ppa_stat = False
        if is_shira_sp and not is_shira_free:
            if arch_key != "store":
                continue
            # 白神 2★ 30 金超强力商品（~95 EV / 30 金，ROI > 3.1 EV/金）豁免常规属性书底仓拦截，只要买得起且净赚为正即必买
            if price <= 0 or price > gold:
                continue
            gross_ev = 95.0
            name = f"白神超强力商品#{iid}"
            tag = "白神2★特供"
            cat = "special"
        else:
            if has_gold_task or price <= 0 or price > spendable:
                continue
            meta = _get_store_item_meta(iid, state)
            if not meta or meta.get("cat") != "stat":
                continue
            uses_ppa_stat = bool(meta.get("uses_store_ppa"))
            if is_blz_defer_ppa_weekday and uses_ppa_stat:
                # 雪原常规平日（非 R09/R44 刷店前夜且餐车 < 9 级）：商店流全员均为购买瞬间结算，
                # 吃商店 PPA 的付费属性货一律延后至刷店前最后窗口等餐车升阶再统一扫货，平日不催买
                continue
            s_res = calc_shop_stat_item_ev(iid, state, strategy=strategy)
            gross_ev = float(s_res.get("ev", 0.0) or 0.0)
            if gross_ev <= 0.0:
                continue
            if arch_key != "store" and (gross_ev / float(price)) < 0.65:
                continue
            if is_blizzard_chapter(state):
                gross_ev += calc_blizzard_buy5_marginal_ev(state, strategy=strategy, step_buys=1)
            name = str(meta.get("name") or f"属性道具#{iid}")
            tag = str(s_res.get("tag") or "商店属性")
            cat = "stat"

        gold_after_h = _gold_after_store_buy_with_hinata(gold, price, state, step_buys=1)
        gold_opp = round(base_kg - calc_keep_gold_ev(gold_after_h, state, strategy=strategy), 2)
        net_ev = round(gross_ev - gold_opp, 1)
        eff_min_net = max(min_net_ev, 16.0) if (is_blz_defer_ppa_weekday and uses_ppa_stat) else min_net_ev
        if cat != "special" and net_ev < eff_min_net:
            continue
        if cat == "special" and net_ev <= 0.0:
            continue
        arashi_m = (
            calc_arashiyama_item_chain_metrics(
                iid,
                price,
                gross_ev,
                gold if cat == "special" else spendable,
                wd_gold_unit_opp,
                state,
                profile=arashi_prof_wd,
                is_restockable=is_store_item_arashiyama_restockable(it, state),
                stock_num=num,
                is_stat_like=True,
            )
            if arashi_wd_active
            else {"is_stacking": False, "per_slot_net_ev": 0.0, "expected_extra_net_ev": 0.0}
        )
        level = "必买" if (cat == "special" or net_ev >= 18.0) else "推荐"
        cands.append({
            "id": iid,
            "name": name,
            "price": price,
            "num": num,
            "cat": cat,
            "ev": round(gross_ev, 1),
            "gold_opp": gold_opp,
            "net_ev": net_ev,
            "eff_min_net": eff_min_net,
            "tag": tag,
            "level": level,
            "arashi_stacking": bool(arashi_m["is_stacking"]),
            "arashi_slot_net": float(arashi_m["per_slot_net_ev"]),
            "arashi_chain_net": float(arashi_m["expected_extra_net_ev"]),
        })

    if not cands:
        return None

    if arashi_wd_active:
        cands.sort(
            key=lambda x: (
                1 if x["cat"] == "special" else 0,
                1 if x["arashi_stacking"] else 0,
                x["arashi_slot_net"],
                x["net_ev"] + x["arashi_chain_net"],
                x["net_ev"],
                x["price"],
            ),
            reverse=True,
        )
    else:
        cands.sort(key=lambda x: (1 if x["cat"] == "special" else 0, x["net_ev"], x["net_ev"] / max(1, x["price"]), -x["price"]), reverse=True)
    return {
        "best": cands[0],
        "candidates": cands,
        "is_refresh_day": is_refresh_day,
        "min_net_ev": min_net_ev,
    }


def _compact_potion_pair_short_name(name_a: str, name_b: str) -> str:
    """将两瓶不同回体药拼接为清晰原名组合（用 `/` 分隔，保留游戏内完整原名与 `+`/`++` 后缀，杜绝 `+` 号粘连）。"""
    a = clean_store_item_display_name(name_a)
    b = clean_store_item_display_name(name_b)
    return f"{a} / {b}" if (a and b) else (a or b)


def _eval_weekday_stamina_potion_advice(
    state: dict,
    store_items: list,
    scored_cmds: Optional[list] = None,
    *,
    sched_ctx: Optional[dict] = None,
    strategy: Optional[dict] = None,
) -> Optional[dict]:
    """
    平日商店补体药统一裁决（终端 tip / HUD 底部栏 / 右上角独立微窗 / 进店参谋四端单一真值）：
    1. 望月/克拉丽丝体力线前置买药（kind="passive"）：
       - 严守 120 金 #82 笔记 / 650 金任务底仓（仅用 spendable_gold，绝不为了 ~18 EV 被动花穿底仓）；
       - 喝完必须真正跨过被动门槛（支持同款多瓶×2或双瓶稳药组合跨线，赌狗药不拼单），
         杜绝「仅单瓶 +20 喝完仍远低于 55 体」却误报「立刻激活望月被动」；
       - 若本回合首选已是 💤休息（idx==0），仅当喝完该药能让训练反超休息时才提示，
         否则本回合本来就要点休息（直接回 +75 体），无需先花钱买药。
    2. 常规低体急救买药（kind="low_stamina"）：
       - 扫描全部非休息训练的失败率（`rescue_trains`），杜绝「高失败大训被失败率罚分砸至第 3～6 名，
         前 2 名落成 0% 失败的休息/意识」时漏判救场；
       - 支持同款多瓶（如货架 2 瓶精力饮料×2）与双瓶稳定药组合，并与单瓶在真实净 EV 上择优
         （单瓶已够救场时，仅当多瓶净赚至少多 +8.0 EV 且不破底仓才升级多瓶）；
       - 同步计入雪原 `effect_type=66`（物超所值！如 +12%）对回体药的实测加成，并在雪原高耗体寒潮训
         （耗体 >=32）下匹配实机 0% 失败边界（喝完 >=55 且训后 >=15；老剧本 ch5 严守 >=55 且训后 >=25）；
       - 仅当场上存在需救场的超级大训（稳定药或稳药组合喝完达安全线且相对当前最优行动净赚 >=60 EV）时，
         才允许破例动用底仓并显式标记 breaks_reserve=True 供三端同步警示。
    """
    if not store_items:
        return None
    if sched_ctx is None:
        sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    wk_next_heal = int(sched_ctx.get("weekday_next_turn_heal", 0) or 0)
    exp_r = int(sched_ctx.get("exp_round", state.get("exp_round", 1)) or 1)
    ps = int(state.get("ps", 130) or 0)
    ps_cap = get_ps_max(state)
    gold = int(state.get("gold", 0) or 0)
    gold_reserve, reserve_reason = get_weekday_gold_reserve(state, strategy=strategy)
    spendable_gold = max(0, gold - gold_reserve)
    ps_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    lineup_th = int(ps_passive_info.get("thresh", 0) or 0)
    passive_loss = float(ps_passive_info.get("turn_loss_ev", 0.0) or 0.0)
    is_bliz = is_blizzard_chapter(state)
    is_last_tr = (
        _blizzard_is_final_train(state, exp_r, int(state.get("round", 1) or 1))
        if is_bliz
        else ((exp_r >= 48) if has_doumeki_in_lineup(state) else (exp_r >= 46))
    )

    cmds_list = scored_cmds or []
    top_cmd = cmds_list[0] if cmds_list else None
    top_is_rest = bool(top_cmd and top_cmd.get("idx", 0) == 0)
    top_cmd_idx = int(top_cmd.get("idx", 0) or 0) if top_cmd else 0
    top_cmd_ps_delta = (
        int((top_cmd.get("cmd") or {}).get("ps", 0) or 0) if (top_cmd and not top_is_rest) else 0
    )
    baseline_ev = float(top_cmd["score"]) if top_cmd else 0.0
    non_rest_cmds = [x for x in cmds_list if x.get("idx", 0) != 0]
    best_train = non_rest_cmds[0] if non_rest_cmds else None
    max_top_fail = max(
        (int((x.get("cmd") or {}).get("fail_rate", 0) or 0) for x in cmds_list[:2] if x.get("idx", 0) != 0),
        default=0,
    )

    rescue_trains: list[dict] = []
    fail_rescue_trains: list[dict] = []
    flip_rescue_trains: list[dict] = []
    best_rescue_train = None
    for x in non_rest_cmds:
        cmd_x = x.get("cmd") or {}
        fr = int(cmd_x.get("fail_rate", 0) or 0)
        ps_d_x = int(cmd_x.get("ps", 0) or 0)
        ps_cost_x = abs(min(0, ps_d_x))
        x_idx = int(x.get("idx", 0) or 0)
        is_fail_rescue = fr >= 8
        is_action_flip = top_is_rest or (x_idx != top_cmd_idx)
        # 纳入两类救场/翻盘目标：
        # 1) 经典高危失败率救训 (fr >= 8%)；
        # 2) 0%~7% 失败率但因低体势能陡坡 / 周六加训低体风险 / 下训破被动而被压至「休息」或「摸意识/弱项」之下的耗体训练，
        #    或 1%~7% 轻度失败率耗体训练（避免漏判如 W5 周五 0% 失败被压成休息、喝药/赌药翻盘净赚的经典局面）。
        if is_fail_rescue or (ps_cost_x > 0 and (is_action_flip or fr >= 1)):
            zf_ev = float(x.get("raw_zero_fail_score", x["score"]))
            net_gain = zf_ev - baseline_ev
            r_info = {
                "item": x,
                "zf_ev": zf_ev,
                "fail_rate": fr,
                "ps_cost": ps_cost_x,
                "net_gain": net_gain,
                "is_fail_rescue": is_fail_rescue,
                "is_action_flip": is_action_flip,
            }
            rescue_trains.append(r_info)
            if is_fail_rescue:
                fail_rescue_trains.append(r_info)
            else:
                flip_rescue_trains.append(r_info)
            if best_rescue_train is None or net_gain > best_rescue_train["net_gain"]:
                best_rescue_train = r_info

    def _pot_rescues_train(pot: dict, rescue_info: Optional[dict]) -> bool:
        if not pot or not rescue_info:
            return False
        gain = int(pot["max_ps"] if pot.get("is_gamble") else pot["ps"])
        after_ps = min(ps_cap, ps + gain)
        p_cost = int(rescue_info["ps_cost"])
        end_floor = 15 if (is_bliz and p_cost >= 32) else 25
        return after_ps >= 55 and (after_ps - p_cost) >= end_floor

    def _calc_potion_rescue_net_gain(pot: dict, rescue_info: Optional[dict]) -> float:
        """
        统一精确计算「买补体药（单瓶稳药 / 多瓶稳药 / 50% 赌狗药）后执行 rescue_info 训练」
        相对「今日不买药（执行 baseline，且若明日不刷店可延迟至明日再买）」的真实净期望 EV 增量：
        - 命中分支（稳药 100% / 赌狗药 50%）增量 Δ_win：
            (raw_zero_fail_score(train @ ps) - baseline_ev)
            + (V_ps(ps_after - ps_cost) - V_ps(ps - ps_cost))
            + sat_risk_relieved + passive_relieved
        - 50% 赌狗药未命中分支：体力不变、原样退回 baseline（0 增量），药费 100% 实付：
            NetEV_gamble = 0.5 * max(0, Δ_win) + stat_ev - gold_opp
        - 非高危 (fr < 8%) 且当前首选非休息（例如从 6号·意识 切换至耗体大训），且明日不刷店时，
          额外扣除「今日先按原首选走、明日再买同款药」的延迟期权价值 B2，杜绝高体提前催买噪音。
        """
        if not pot or not rescue_info:
            return -999.0
        is_gamble = bool(pot.get("is_gamble", False))
        gain = int(pot["max_ps"] if is_gamble else pot["ps"])
        if gain <= 0:
            return -999.0
        ps_after = min(ps_cap, ps + gain)
        ps_cost = int(rescue_info.get("ps_cost", 0) or 0)
        ps_end_old = max(0, ps - ps_cost)
        ps_end_new = max(0, ps_after - ps_cost)
        supply_vps_scale = _get_weekday_supply_vps_scale(strategy)
        fri_camp_heal_p = _blizzard_camp_lv3_fri_heal(state, exp_r=exp_r) if is_bliz else 0
        dv_end = calc_stamina_potential_delta(
            min(ps_cap, ps_end_old + fri_camp_heal_p),
            min(ps_cap, ps_end_new + fri_camp_heal_p),
            state,
            strategy=strategy,
            vps_scale_override=supply_vps_scale,
        )
        price_p = int(pot.get("price", 0) or 0)
        pot_qty_p = max(1, int(pot.get("qty", 1) or 1))
        gold_opp_p = (
            calc_keep_gold_ev(gold, state, strategy=strategy)
            - calc_keep_gold_ev(
                _gold_after_store_buy_with_hinata(gold, price_p, state, step_buys=pot_qty_p),
                state,
                strategy=strategy,
            )
        )
        stat_ev_p = float(pot.get("stat_ev", 0.0) or 0.0)
        item_x = rescue_info.get("item") or {}
        # 若未喝药时该训因低体进周六已预扣过 sat_risk_ev（周六加训低体风险），喝药后训末体力(含雪原周五营舍Lv3+20体) >= 49 解除该风险，避免与上方 gold_opp_p 双重扣费
        sat_risk_relieved = (
            float(item_x.get("sat_risk_ev", 0.0) or 0.0)
            if (ps_end_new + fri_camp_heal_p) >= 49
            else 0.0
        )
        # 若本训原因下训跌破望月/克拉丽丝体力线被预扣罚分，喝药后不再跌破则同步解除
        passive_relieved = 0.0
        if lineup_th > 0 and passive_loss > 0.0:
            if ps < lineup_th and ps_after >= lineup_th:
                passive_relieved += passive_loss
            if (
                ps_end_old < lineup_th
                and ps_end_new >= lineup_th
                and ("破" in str(item_x.get("reasons") or ""))
            ):
                passive_relieved += passive_loss * 0.72

        delta_win = (
            float(rescue_info["zf_ev"])
            + sat_risk_relieved
            + passive_relieved
            + dv_end
            - baseline_ev
        )
        p_hit = 0.5 if is_gamble else 1.0
        net_val = (p_hit * max(0.0, delta_win) if is_gamble else delta_win) + stat_ev_p - gold_opp_p

        if not rescue_info.get("is_fail_rescue") and not top_is_rest:
            shop_refreshes_next = (exp_r == 9) or (
                is_bliz and int(state.get("chapter_cfg_id", 7) or 7) == 6 and exp_r == 44
            )
            if not shop_refreshes_next:
                ps_top_end = min(ps_cap, max(0, ps + top_cmd_ps_delta))
                ps_top_tom = min(ps_cap, ps_top_end + gain)
                dv_tom = calc_stamina_potential_delta(
                    min(ps_cap, ps_top_end + fri_camp_heal_p),
                    min(ps_cap, ps_top_tom + fri_camp_heal_p),
                    state,
                    strategy=strategy,
                    vps_scale_override=supply_vps_scale,
                )
                top_sat_relieved = (
                    float((top_cmd or {}).get("sat_risk_ev", 0.0) or 0.0)
                    if (ps_top_tom + fri_camp_heal_p) >= 49
                    else 0.0
                )
                b2_extra = max(0.0, p_hit * (dv_tom + top_sat_relieved) + stat_ev_p - gold_opp_p)
                net_val -= b2_extra

        return round(net_val, 1)

    def _build_potion_candidates(
        budget: int,
        target_ps: int,
        *,
        allow_gamble: bool,
        allow_multi: bool = True,
    ) -> list[dict]:
        """构建单瓶及稳定药多瓶/双瓶组合候选（含雪原 effect_type=66 回体加成，赌狗药永不拼单）。"""
        if budget <= 0:
            return []
        room_ps = max(0, ps_cap - ps)
        if room_ps <= 0:
            return []

        singles: list[dict] = []
        stable_units: list[dict] = []
        for it in store_items:
            if not is_store_item_buyable(it):
                continue
            iid = int(it.get("id", 0) or 0)
            price = int(it.get("price", 0) or 0)
            stock = max(1, int(it.get("num", 1) or 1))
            meta = _get_store_item_meta(iid, state)
            if not meta or meta.get("cat") != "stamina" or price > budget:
                continue
            is_gamble = bool(meta.get("is_gamble", False))
            if is_gamble and not allow_gamble:
                continue
            ps_u, max_ps_u = get_store_potion_effective_ps(meta, state)
            if ps_u <= 0:
                continue
            stat_ev_u = float(estimate_potion_stat_ev(meta, state, strategy=strategy))
            nm = str(meta.get("name") or f"精力药#{iid}")
            unit_rec = {
                "id": iid,
                "name": nm,
                "stock": stock,
                "price": price,
                "ps": ps_u,
                "max_ps": max_ps_u,
                "stat_ev": stat_ev_u,
                "is_gamble": is_gamble,
            }
            singles.append(unit_rec)
            if not is_gamble and stat_ev_u >= 0.0:
                stable_units.append(unit_rec)

        raw_bundles: list[dict] = []
        for u in singles:
            raw_bundles.append({
                "id": u["id"],
                "name": u["name"],
                "display_name": u["name"],
                "short_name": u["name"],
                "qty": 1,
                "ps": u["ps"],
                "max_ps": u["max_ps"],
                "price": u["price"],
                "stat_ev": u["stat_ev"],
                "is_gamble": u["is_gamble"],
                "bundle_items": [{"id": u["id"], "name": u["name"], "qty": 1, "price": u["price"]}],
            })

        if allow_multi and stable_units:
            # 1) 同款稳药连买 2 瓶（若连买 2 瓶仍够不到目标且库存 >=3 再试 3 瓶）
            for u in stable_units:
                max_q = min(u["stock"], 3 if (ps + 2 * u["ps"] < max(55, target_ps)) else 2)
                for q in range(2, max_q + 1):
                    tot_price = u["price"] * q
                    if tot_price > budget:
                        break
                    # 防止前 (q-1) 瓶已经溢出上限，或本瓶完全无效
                    if ps + (q - 1) * u["ps"] >= ps_cap:
                        break
                    tot_ps = u["ps"] * q
                    if ps + tot_ps > ps_cap + 25:
                        break
                    d_nm = f"{u['name']}×{q}"
                    raw_bundles.append({
                        "id": u["id"],
                        "name": d_nm,
                        "display_name": d_nm,
                        "short_name": d_nm,
                        "qty": q,
                        "ps": tot_ps,
                        "max_ps": tot_ps,
                        "price": tot_price,
                        "stat_ev": u["stat_ev"] * q,
                        "is_gamble": False,
                        "bundle_items": [{"id": u["id"], "name": u["name"], "qty": q, "price": u["price"]}],
                    })
            # 2) 两款不同无负属性稳药各买 1 瓶（例如 +20 + +45 = +65）
            n_st = len(stable_units)
            for i_u in range(n_st):
                u1 = stable_units[i_u]
                for j_u in range(i_u + 1, n_st):
                    u2 = stable_units[j_u]
                    tot_price = u1["price"] + u2["price"]
                    if tot_price > budget:
                        continue
                    if ps + max(u1["ps"], u2["ps"]) >= ps_cap:
                        continue
                    tot_ps = u1["ps"] + u2["ps"]
                    if ps + tot_ps > ps_cap + 20:
                        continue
                    d_nm = f"{u1['name']} / {u2['name']}"
                    s_nm = _compact_potion_pair_short_name(u1["name"], u2["name"])
                    raw_bundles.append({
                        "id": u1["id"],
                        "name": d_nm,
                        "display_name": d_nm,
                        "short_name": s_nm,
                        "qty": 2,
                        "ps": tot_ps,
                        "max_ps": tot_ps,
                        "price": tot_price,
                        "stat_ev": u1["stat_ev"] + u2["stat_ev"],
                        "is_gamble": False,
                        "bundle_items": [
                            {"id": u1["id"], "name": u1["name"], "qty": 1, "price": u1["price"]},
                            {"id": u2["id"], "name": u2["name"], "qty": 1, "price": u2["price"]},
                        ],
                    })

        scored_cands: list[dict] = []
        supply_vps_scale_cand = _get_weekday_supply_vps_scale(strategy)
        for c in raw_bundles:
            eff_gain = min(int(c["ps"]), room_ps)
            if eff_gain <= 0:
                continue
            if c["is_gamble"]:
                v0 = calc_stamina_potential(ps, state, strategy=strategy, vps_scale_override=supply_vps_scale_cand)
                v_win = calc_stamina_potential(min(ps_cap, ps + int(c["max_ps"])), state, strategy=strategy, vps_scale_override=supply_vps_scale_cand)
                ps_ev = 0.5 * (v_win - v0)
            else:
                ps_ev = calc_stamina_potential_delta(ps, min(ps_cap, ps + int(c["ps"])), state, strategy=strategy, vps_scale_override=supply_vps_scale_cand)
            marg_ev = ps_ev + float(c["stat_ev"])
            if marg_ev <= 0.0:
                continue
            reaches_target = (ps + (0 if c["is_gamble"] else int(c["ps"]))) >= target_ps
            clean_reach = reaches_target and (float(c["stat_ev"]) >= 0.0)
            c["eff_ps"] = eff_gain
            c["marg_ev"] = round(marg_ev, 2)
            c["reaches_target"] = reaches_target
            c["clean_reach"] = clean_reach
            c["unit_cost"] = int(c["price"]) / max(0.5, marg_ev)
            scored_cands.append(c)
        return scored_cands

    def _pick_best_rescue_cand(
        cands_pool: list[dict],
        target_trains: list[dict],
        *,
        min_stable_gain: float = 20.0,
        min_gamble_gain: float = 25.0,
        multi_upgrade_margin: float = 8.0,
        allow_multi_upgrade: bool = True,
    ) -> Optional[dict]:
        """在能将高危训练救回安全线的候选中择优：单瓶稳药优先，仅当多瓶组合额外净赚 >= multi_upgrade_margin 时升级多瓶。"""
        if not cands_pool or not target_trains:
            return None
        passing_single_stable: list[tuple[float, dict]] = []
        passing_multi_stable: list[tuple[float, dict]] = []
        passing_gamble: list[tuple[float, dict]] = []
        for c in cands_pool:
            valid_rt = [rt for rt in target_trains if _pot_rescues_train(c, rt)]
            if not valid_rt:
                continue
            best_gain = max(_calc_potion_rescue_net_gain(c, rt) for rt in valid_rt)
            req = min_gamble_gain if c.get("is_gamble") else min_stable_gain
            if best_gain < req:
                continue
            if c.get("is_gamble"):
                passing_gamble.append((best_gain, c))
            elif int(c.get("qty", 1) or 1) <= 1:
                passing_single_stable.append((best_gain, c))
            else:
                passing_multi_stable.append((best_gain, c))

        def _rank_key(pair: tuple[float, dict]):
            g_val, cand = pair
            return (
                -g_val,
                0 if float(cand.get("stat_ev", 0.0) or 0.0) >= 0.0 else 1,
                int(cand.get("price", 0) or 0),
                float(cand.get("unit_cost", 999.0) or 999.0),
            )

        best_s = min(passing_single_stable, key=_rank_key) if passing_single_stable else None
        best_m = min(passing_multi_stable, key=_rank_key) if passing_multi_stable else None
        chosen_pair = None
        if best_s is not None and best_m is not None:
            if allow_multi_upgrade and (best_m[0] >= best_s[0] + multi_upgrade_margin):
                chosen_pair = best_m
            else:
                chosen_pair = best_s
        elif best_s is not None:
            chosen_pair = best_s
        elif best_m is not None:
            chosen_pair = best_m
        elif passing_gamble:
            chosen_pair = min(passing_gamble, key=_rank_key)
        if chosen_pair is not None:
            chosen_pair[1]["rescue_net_ev"] = round(float(chosen_pair[0]), 1)
            return chosen_pair[1]
        return None

    # 1. 望月 / 克拉丽丝被动门槛前置买药：严守底仓 + 必须真能达标（支持同款多瓶/双瓶稳药跨线）+ 首选休息时仅能翻盘才买
    if lineup_th > 0 and not is_last_tr and ps < lineup_th and spendable_gold > 0:
        passive_cands = _build_potion_candidates(spendable_gold, lineup_th, allow_gamble=True, allow_multi=True)
        reaching_single_stable = [
            c for c in passive_cands
            if not c["is_gamble"] and c["qty"] == 1 and min(ps_cap, ps + int(c["ps"])) >= lineup_th
        ]
        pot = None
        if reaching_single_stable:
            reaching_single_stable.sort(
                key=lambda x: (not x["clean_reach"], not x["reaches_target"], x["unit_cost"], -x["marg_ev"], x["price"])
            )
            pot = reaching_single_stable[0]
        else:
            reaching_multi_stable = []
            for c in passive_cands:
                if c["is_gamble"] or c["qty"] <= 1:
                    continue
                if min(ps_cap, ps + int(c["ps"])) < lineup_th:
                    continue
                g_opp_m = (
                    calc_keep_gold_ev(gold, state, strategy=strategy)
                    - calc_keep_gold_ev(
                        _gold_after_store_buy_with_hinata(
                            gold, int(c["price"]), state, step_buys=max(1, int(c.get("qty", 1) or 1))
                        ),
                        state,
                        strategy=strategy,
                    )
                )
                if (float(c["marg_ev"]) + passive_loss - g_opp_m) > 0.0:
                    reaching_multi_stable.append(c)
            if reaching_multi_stable:
                reaching_multi_stable.sort(
                    key=lambda x: (not x["clean_reach"], x["price"], x["unit_cost"], -x["marg_ev"])
                )
                pot = reaching_multi_stable[0]
        if pot is None and spendable_gold >= 20:
            reaching_gamble = [
                c for c in passive_cands
                if c["is_gamble"] and min(ps_cap, ps + int(c["max_ps"])) >= lineup_th
            ]
            if reaching_gamble:
                reaching_gamble.sort(key=lambda x: (x["unit_cost"], -x["marg_ev"], x["price"]))
                pot = reaching_gamble[0]
        if pot is not None:
            allow_passive = True
            if top_is_rest:
                bt_fail = int((best_train.get("cmd") or {}).get("fail_rate", 0) or 0) if best_train else 100
                bt_flip_safe = bool(
                    best_train and bt_fail <= 10 and (float(best_train["score"]) + passive_loss) >= baseline_ev
                )
                bt_flip_rescue = bool(
                    best_rescue_train
                    and _pot_rescues_train(pot, best_rescue_train)
                    and (best_rescue_train["zf_ev"] + passive_loss) >= baseline_ev + 15.0
                )
                allow_passive = bt_flip_safe or bt_flip_rescue
            if allow_passive:
                p_gold_opp = (
                    calc_keep_gold_ev(gold, state, strategy=strategy)
                    - calc_keep_gold_ev(
                        _gold_after_store_buy_with_hinata(
                            gold, int(pot["price"]), state, step_buys=max(1, int(pot.get("qty", 1) or 1))
                        ),
                        state,
                        strategy=strategy,
                    )
                )
                pot_net_ev = float(pot["marg_ev"]) + passive_loss - p_gold_opp
                if best_rescue_train and _pot_rescues_train(pot, best_rescue_train):
                    pot_net_ev = max(pot_net_ev, _calc_potion_rescue_net_gain(pot, best_rescue_train))
                return {
                    "kind": "passive",
                    "pot": pot,
                    "net_ev": round(pot_net_ev, 1),
                    "breaks_reserve": False,
                    "gold_reserve": gold_reserve,
                    "reserve_reason": reserve_reason,
                    "ps_passive_info": ps_passive_info,
                }

    # 2. 常规低体/翻盘买药：优先守住底仓；无论首选是休息还是意识、无论失败率是否 >=8%，均评估稳药与 50% 赌药的真实期权净增量；极端超级大训才允许破底仓并警示
    low_ps_thresh = 50 if wk_next_heal >= 30 else 65
    top_cmd_fail = int((top_cmd.get("cmd") or {}).get("fail_rate", 0) or 0) if (top_cmd and not top_is_rest) else 0
    direct_low_pot = (not top_is_rest) and (
        (top_cmd_fail >= 8 and ps <= low_ps_thresh)
        or (ps <= 45 and wk_next_heal < 30 and not is_last_tr and (top_cmd_ps_delta < 0 or top_cmd_fail > 0))
    )
    fail_rescue_needed = bool(fail_rescue_trains) and (ps <= low_ps_thresh)
    # 0%~7% 失败率翻盘：首选休息时放宽至 ps <= 70，从摸意识/弱项切换至高耗体大训时放宽至 ps <= 85（严靠延迟期权 B2 防高体刷屏）
    flip_rescue_needed = bool(flip_rescue_trains) and (
        (top_is_rest and ps <= 70)
        or (not top_is_rest and ps <= 85 and not is_last_tr)
    )
    if direct_low_pot or fail_rescue_needed or flip_rescue_needed:
        best_pot = None
        breaks_reserve = False
        if spendable_gold > 0:
            cands_spend = None
            if fail_rescue_needed or flip_rescue_needed:
                cands_spend = _build_potion_candidates(
                    spendable_gold, max(75, lineup_th), allow_gamble=True, allow_multi=True
                )
            if fail_rescue_needed and cands_spend:
                # _calc_potion_rescue_net_gain 已精确扣完药费留金成本与终态体力差，
                # 雪原剧本以 +5.0 EV 作为稳药防抖门槛，老剧本 ch5 保持 20.0 严守零漂移；
                # 赌狗药已切换为精确 50/50 期权净 EV（扣除药费），以 +10.0 EV 控方差。
                stable_rescue_min = 5.0 if is_bliz else 20.0
                best_pot = _pick_best_rescue_cand(
                    cands_spend, fail_rescue_trains, min_stable_gain=stable_rescue_min, min_gamble_gain=10.0
                )
            if best_pot is None and flip_rescue_needed and cands_spend:
                flip_stable_min = 10.0 if top_is_rest else 12.0
                best_pot = _pick_best_rescue_cand(
                    cands_spend, flip_rescue_trains, min_stable_gain=flip_stable_min, min_gamble_gain=12.0
                )
            if best_pot is None and direct_low_pot:
                cand_safe = find_best_stamina_potion(
                    store_items, spendable_gold, ps, ps_cap, max(75, lineup_th),
                    allow_gamble=True, state=state, strategy=strategy,
                )
                if cand_safe is not None:
                    cand_safe.setdefault("display_name", cand_safe["name"])
                    cand_safe.setdefault("short_name", cand_safe["name"])
                    cand_safe.setdefault("qty", 1)
                    cand_safe.setdefault(
                        "bundle_items",
                        [{"id": cand_safe["id"], "name": cand_safe["name"], "qty": 1, "price": cand_safe["price"]}],
                    )
                    best_pot = cand_safe

        if (
            best_pot is None
            and gold_reserve > 0
            and gold > spendable_gold
            and fail_rescue_trains
        ):
            mega_trains = [rt for rt in fail_rescue_trains if float(rt["net_gain"]) >= 60.0]
            if mega_trains:
                cands_full = _build_potion_candidates(
                    gold, max(75, lineup_th), allow_gamble=False, allow_multi=True
                )
                # 破底仓急救：单瓶够救就不多花底仓钱拼多瓶，仅单瓶达不到安全线时才允许稳药组合
                cand_break = _pick_best_rescue_cand(
                    cands_full,
                    mega_trains,
                    min_stable_gain=20.0,
                    allow_multi_upgrade=False,
                )
                if cand_break is not None:
                    best_pot = cand_break
                    breaks_reserve = (gold - int(cand_break["price"])) < gold_reserve

        if best_pot is not None:
            if best_pot.get("rescue_net_ev") is not None:
                pot_net_ev_ls = float(best_pot["rescue_net_ev"])
            elif best_rescue_train is not None:
                pot_net_ev_ls = _calc_potion_rescue_net_gain(best_pot, best_rescue_train)
            else:
                p_price_ls = int(best_pot.get("price", 0) or 0)
                p_g_opp_ls = (
                    calc_keep_gold_ev(gold, state, strategy=strategy)
                    - calc_keep_gold_ev(
                        _gold_after_store_buy_with_hinata(
                            gold, p_price_ls, state, step_buys=max(1, int(best_pot.get("qty", 1) or 1))
                        ),
                        state,
                        strategy=strategy,
                    )
                )
                pot_net_ev_ls = float(best_pot.get("marg_ev", 0.0) or 0.0) - p_g_opp_ls
            return {
                "kind": "low_stamina",
                "pot": best_pot,
                "net_ev": round(pot_net_ev_ls, 1),
                "breaks_reserve": breaks_reserve,
                "gold_reserve": gold_reserve,
                "reserve_reason": reserve_reason,
                "ps_passive_info": ps_passive_info,
                "flips_rest": top_is_rest,
            }
    return None


def _eval_weekday_zero_fail_advice(
    state: dict,
    store_items: list,
    scored_cmds: Optional[list] = None,
    *,
    sched_ctx: Optional[dict] = None,
    strategy: Optional[dict] = None,
) -> Optional[dict]:
    """
    平日商店【神之庇佑 / 庇佑+ / 庇佑++】(subcat="zero_fail", state_id=205) 统一 EV 账本裁决：
    将「买 d 天神之庇佑 + 强点今日高危训练 T*」与「不买、走当前最优基线 baseline（如休息/意识）」
    放进同一张 EV 账本直接对比：
        net_ev = today_delta + future_shield_ev - gold_opp
    其中：
    - today_delta = raw_zero_fail_score(T*) - baseline_ev
      （已包含 0% 失败完整训练收益、今日扣体至 ps_end=max(0, ps-ps_cost) 的体力势能差与 0 体截断，
        且不回体故保留望月/克拉丽丝被动断档的真实代价）；
    - future_shield_ev：残余 (days-1) 天护盾在同周后续真正训练日的跨回合红利：
      1) 覆盖次日周六百目鬼加训 -> 完整退回本训预扣的 sat_risk_ev；
      2) 同周后续连续平日训练日（自动跳过周末与比赛日，并叠加次日固定/排队回体 wk_next_heal）：
         低体 (<55) 时计入「0 体地板白嫖省体 max(0, avg_cost - p_cur) * 1.35」
         +「失败悬崖选板期权 (55 - p_cur) * 0.22」-「望月/克拉丽丝低体续训被动折损」，
         按后续天数温和衰减 (1.0 / 0.82 / 0.68)，单日期权非负；终局最后一训按保底吃满上浮；
      3) 普通阵容周五 / 最后一训后续覆盖 0 训 -> future_shield_ev = 0；
    - gold_opp：动态金币机会成本（常规周取 Δcalc_keep_gold_ev，决赛周 exp_r>=43 取 _calc_finals_weekday_buff_gold_opp）；
    - 严守底仓：不破底仓需 net_ev >= 6.0；破底仓（120金笔记/650金任务）需 net_ev >= 20.0 且 today_delta >= 45.0；
    - 仅评估付费商品 (price > 0；0 金免费庇佑由 0 金通道处理)，多档位同时在架时仅返回净 EV 最优的一档。
    """
    if not store_items or not scored_cmds:
        return None
    if sched_ctx is None:
        sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    exp_r = int(sched_ctx.get("exp_round", state.get("exp_round", 1)) or 1)
    if is_match_day_round(state, exp_r):
        return None
    active_states = state.get("active_states") or set()
    if 205 in active_states:
        return None

    gold = int(state.get("gold", 0) or 0)
    if gold <= 0:
        return None
    ps = int(state.get("ps", 130) or 0)
    ps_cap = get_ps_max(state)
    wk_next_heal = int(sched_ctx.get("weekday_next_turn_heal", 0) or 0)
    is_bliz = is_blizzard_chapter(state)
    fri_camp_heal_today = _blizzard_camp_lv3_fri_heal(state, exp_r=exp_r) if is_bliz else 0
    has_dm = has_doumeki_in_lineup(state)
    gold_reserve, reserve_reason = get_weekday_gold_reserve(state, strategy=strategy)
    spendable_gold = max(0, gold - gold_reserve)
    ps_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    lineup_th = int(ps_passive_info.get("thresh", 0) or 0)
    passive_loss = float(ps_passive_info.get("turn_loss_ev", 0.0) or 0.0)

    shield_items: list[dict] = []
    for it in store_items:
        if not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        if price <= 0 or price > gold:
            continue
        meta = _get_store_item_meta(iid, state)
        if not meta or meta.get("cat") != "buff" or meta.get("subcat") != "zero_fail":
            continue
        shield_items.append({
            "id": iid,
            "price": price,
            "days": max(1, int(meta.get("days", 2) or 2)),
            "name": str(meta.get("name") or f"神之庇佑#{iid}"),
        })
    if not shield_items:
        return None

    top_cmd = scored_cmds[0]
    baseline_ev = float(top_cmd["score"])
    top_is_rest = int(top_cmd.get("idx", 0) or 0) == 0

    failing_trains: list[dict] = []
    for x in scored_cmds:
        if int(x.get("idx", 0) or 0) == 0:
            continue
        cmd_x = x.get("cmd") or {}
        fr = int(cmd_x.get("fail_rate", 0) or 0)
        if fr < 8:
            continue
        failing_trains.append(x)
    if not failing_trains:
        return None

    # 预构本剧本有效平日训练日与周六加训日集合（与 count_training_days_in_window 严格同源）
    if is_bliz:
        bliz_cid = int(state.get("chapter_cfg_id", 7) or 7)
        wd_set = set(_BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 if bliz_cid == 6 else _BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH7)
        sat_set = set(_BLIZZARD_SAT_ROUNDS_CH6 if bliz_cid == 6 else _BLIZZARD_SAT_ROUNDS_CH7)
        end_r = 43 if bliz_cid == 7 else 50
        final_wd_r = 40 if bliz_cid == 7 else 46
    else:
        wd_set = {
            r for r in range(1, 47)
            if (r <= 42 and (((r - 1) % 7) in (1, 2, 3, 4) or r in (1, 22))) or r in (44, 46)
        }
        sat_set = {
            r for r in range(1, 49)
            if (r <= 42 and ((r - 1) % 7) == 5) or r == 48
        }
        end_r = 50
        final_wd_r = 46

    avg_cost = 26 if is_bliz else 24
    cur_week_idx = (exp_r - 1) // 7 if exp_r > 0 else 0
    step_decays = (1.0, 0.82, 0.68)

    def _calc_future_shield_ev(days: int, ps_end: int, sat_risk_ev: float) -> tuple[float, int]:
        if days <= 1 or exp_r <= 0:
            return 0.0, 0
        fut_ev = 0.0
        fut_cnt = 0
        sat_applied = False
        wd_step = 0
        p_cur = min(ps_cap, max(0, ps_end) + wk_next_heal + fri_camp_heal_today)
        for r_next in range(exp_r + 1, min(end_r, exp_r + days)):
            # 一旦跨过周末进入新周，周末回体/行动选择会重置低体链条，不再按同周连续低体累加
            if exp_r <= 42 and (r_next > 42 or ((r_next - 1) // 7) > cur_week_idx):
                break
            if r_next in sat_set:
                if has_dm:
                    fut_cnt += 1
                    if sat_risk_ev > 0.0 and not sat_applied:
                        fut_ev += sat_risk_ev
                        sat_applied = True
                continue
            if r_next in wd_set:
                fut_cnt += 1
                if p_cur < 55:
                    floor_save_ev = max(0, avg_cost - p_cur) * 1.35
                    cliff_opt_ev = (55 - p_cur) * 0.22
                    day_passive_drag = (
                        passive_loss * 0.75 if (lineup_th > 0 and p_cur < lineup_th) else 0.0
                    )
                    day_val = max(0.0, floor_save_ev + cliff_opt_ev - day_passive_drag)
                    if r_next == final_wd_r and (not has_dm or r_next == 40):
                        day_val = max(day_val, (55 - p_cur) * 0.65)
                    decay = step_decays[min(wd_step, len(step_decays) - 1)]
                    fut_ev += day_val * decay
                wd_step += 1
                p_cur = max(0, p_cur - avg_cost)
                if r_next + 1 == 10:
                    p_cur = min(ps_cap, p_cur + 30)
                elif (not is_bliz) and (r_next + 1 == 24):
                    p_cur = min(ps_cap, p_cur + 25)
        return round(fut_ev, 1), fut_cnt

    best_pick: Optional[dict] = None
    for sh in shield_items:
        price = sh["price"]
        days = sh["days"]
        breaks_res = spendable_gold < price
        if exp_r >= 43:
            gold_opp = _calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy)
        else:
            gold_opp = round(
                calc_keep_gold_ev(gold, state, strategy=strategy)
                - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy),
                1,
            )

        for x in failing_trains:
            cmd_x = x.get("cmd") or {}
            fr = int(cmd_x.get("fail_rate", 0) or 0)
            ps_delta_x = int(cmd_x.get("ps", 0) or 0)
            ps_end_x = min(ps_cap, max(0, ps + ps_delta_x))
            zf_ev = round(float(x.get("raw_zero_fail_score", x["score"])), 1)
            today_delta = round(zf_ev - baseline_ev, 1)
            sat_risk_x = float(x.get("sat_risk_ev", 0.0) or 0.0)
            fut_ev, fut_cnt = _calc_future_shield_ev(days, ps_end_x, sat_risk_x)
            net_ev = round(today_delta + fut_ev - gold_opp, 1)

            if breaks_res:
                if net_ev < 20.0 or today_delta < 45.0:
                    continue
            else:
                if net_ev < 6.0:
                    continue

            cand = {
                "id": sh["id"],
                "name": sh["name"],
                "price": price,
                "days": days,
                "cov_trains": 1 + fut_cnt,
                "target_idx": int(x.get("idx", 0) or 0),
                "target_name": str(x.get("name") or f"{x.get('idx', 0)}号训练"),
                "fail_rate": fr,
                "zf_ev": zf_ev,
                "today_delta": today_delta,
                "future_shield_ev": fut_ev,
                "gold_opp": gold_opp,
                "net_ev": net_ev,
                "breaks_reserve": breaks_res,
                "gold_reserve": gold_reserve,
                "reserve_reason": reserve_reason,
                "flips_rest": top_is_rest,
            }
            if best_pick is None:
                best_pick = cand
            else:
                cand_key = (
                    cand["net_ev"],
                    0 if cand["breaks_reserve"] else 1,
                    -cand["price"],
                    -cand["days"],
                )
                best_key = (
                    best_pick["net_ev"],
                    0 if best_pick["breaks_reserve"] else 1,
                    -best_pick["price"],
                    -best_pick["days"],
                )
                if cand_key > best_key:
                    best_pick = cand

    return best_pick


def _resolve_weekday_rescue_advice(
    state: dict,
    store_items: list,
    scored_cmds: Optional[list] = None,
    *,
    sched_ctx: Optional[dict] = None,
    strategy: Optional[dict] = None,
) -> tuple[Optional[dict], Optional[dict]]:
    """
    同台仲裁「买回体药救训」与「买神之庇佑救训」：
    二者均以同一 baseline_ev 与动态留金机会成本净 EV 计分，且救场目标互斥，
    同回合最多只保留胜出的一条（稳药平局略占 +3 EV 续航偏好；赌药与 100% 庇佑平局略偏向确定庇佑）。
    """
    pot_adv = _eval_weekday_stamina_potion_advice(
        state, store_items, scored_cmds=scored_cmds, sched_ctx=sched_ctx, strategy=strategy
    )
    zf_adv = _eval_weekday_zero_fail_advice(
        state, store_items, scored_cmds=scored_cmds, sched_ctx=sched_ctx, strategy=strategy
    )
    if pot_adv is not None and zf_adv is not None:
        is_gamble_pot = bool((pot_adv.get("pot") or {}).get("is_gamble"))
        pot_bias = -2.0 if is_gamble_pot else 3.0
        if float(zf_adv.get("net_ev", 0.0)) > float(pot_adv.get("net_ev", 0.0)) + pot_bias:
            pot_adv = None
        else:
            zf_adv = None
    return pot_adv, zf_adv


def format_weekday_shop_tip(state: dict, best_ev: float = None, strategy: dict = None, scored_cmds: list = None):
    """在平时训练回合 (round_type = 1)，结合下一回合固定回体事件前瞻与商店0金福利/体力药/同心护符/器材指导教程/神之庇佑等道具生成参谋提醒。"""
    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    wk_heal_note = sched_ctx.get("weekday_heal_note", "")
    wk_next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r = sched_ctx.get("exp_round", state.get("exp_round", 1))
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1  # 1=周二, 2=周三, 3=周四, 4=周五

    store_items = [it for it in state.get("store_items", []) if is_store_item_buyable(it)]
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = state.get("gold", 0)
    active_states = state.get("active_states", set())
    state_rounds = state.get("state_rounds", {})

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    best_cmd = best_train["cmd"] if best_train else {}
    mate_cnt = best_cmd.get("mate_count", 0) + (1 if _cmd_has_companion_npc(best_cmd, state) else 0)
    mate_ids = best_cmd.get("mate_ids", [])
    lineup_all = set(state.get("teammate_char_ids", [])) | ({state["main_char_id"]} if state.get("main_char_id") else set())
    has_pull = (1046 in lineup_all) or (1035 in lineup_all) or (1046 in mate_ids) or (1035 in mate_ids)
    eff_mates_now = (mate_cnt + (0.9 if has_pull and best_cmd.get("mate_count", 0) < 4 else 0.0)) if mate_cnt > 0 else 0.0
    panel_gain = best_cmd.get("total_stat_gain", 0)

    tips = []
    # 1. 显示当前已挂载的商店持续 Buff 及剩余天数
    active_buff_tags = []
    for sid, bmeta in SHOP_BUFF_STATE_META.items():
        if sid in active_states:
            rem_d = state_rounds.get(sid)
            d_str = f"({rem_d}天)" if rem_d else ""
            active_buff_tags.append(f"{bmeta['short']}{d_str}")
    if active_buff_tags:
        tips.append("✨Buff:" + "/".join(active_buff_tags))

    if wk_heal_note:
        tips.append(wk_heal_note)

    if store_items:
        rec_free_items_t = [
            it for it in store_items
            if is_recommended_free_store_item(it, state) and not is_blizzard_deferred_free_gift(it, state)
        ]
        shira_free_items_t = [
            it for it in rec_free_items_t
            if is_shirakami_special_store_item(it["id"], it["price"], state)[1]
        ]
        has_shira_free_tip = bool(shira_free_items_t)
        shira_free_tip_nm = (
            resolve_shirakami_store_item_name(
                int(shira_free_items_t[0].get("id", 0) or 0),
                int(shira_free_items_t[0].get("price", 0) or 0),
                state,
                fallback_free="白神0金强力商品",
            )
            if shira_free_items_t
            else "白神0金强力商品"
        )
        if is_blizzard_chapter(state) and (has_shira_free_tip or rec_free_items_t):
            is_pre_rf_t = (exp_r in (9, 44)) or (int(state.get("chapter_cfg_id", 7) or 7) == 7 and exp_r >= 43)
            if is_pre_rf_t:
                free_nms_t: list[str] = []
                for it_f in rec_free_items_t:
                    iid_f = int(it_f.get("id", 0) or 0)
                    price_f = int(it_f.get("price", 0) or 0)
                    if is_shirakami_special_store_item(iid_f, price_f, state)[1]:
                        free_nms_t.append(resolve_shirakami_store_item_name(iid_f, price_f, state, fallback_free="白神0金特供"))
                    else:
                        mf = _get_store_item_meta(iid_f, state)
                        free_nms_t.append(str((mf or {}).get("name") or f"道具#{iid_f}"))
                if free_nms_t:
                    tips.append(f"⚠️刷店前必领 0金【{' / '.join(free_nms_t)}】")
            elif has_shira_free_tip:
                tips.append(
                    f"🎁商店有【{shira_free_tip_nm}】必领"
                    if "0金" in shira_free_tip_nm
                    else f"🎁商店有0金【{shira_free_tip_nm}】必领"
                )
            else:
                ppa_gift_nms_t: list[str] = []
                non_ppa_free_t = False
                for it_f in rec_free_items_t:
                    iid_f = int(it_f.get("id", 0) or 0)
                    mf = _get_store_item_meta(iid_f, state) or {}
                    if mf.get("is_free_gift") and mf.get("uses_store_ppa"):
                        ppa_gift_nms_t.append(str(mf.get("name") or f"赠礼#{iid_f}"))
                    else:
                        non_ppa_free_t = True
                if non_ppa_free_t:
                    tips.append("🎁商店有0金免费道具未领")
                elif ppa_gift_nms_t:
                    tips.append(f"🎁商店有0金【{' / '.join(ppa_gift_nms_t)}】先领")
        else:
            free_cnt = len(rec_free_items_t)
            if has_shira_free_tip:
                tips.append(
                    f"🎁商店有【{shira_free_tip_nm}】必领"
                    if "0金" in shira_free_tip_nm
                    else f"🎁商店有0金【{shira_free_tip_nm}】必领"
                )
            elif free_cnt > 0:
                tips.append("🎁商店有0金免费道具未领")

        # 2. 望月/克拉丽丝精力被动门槛买药优先提醒 + 常规低体药水/神之庇佑同台互斥裁决（走统一真值 _resolve_weekday_rescue_advice）
        gold_reserve, reserve_reason = get_weekday_gold_reserve(state, strategy=strategy)
        pot_reserve, _ = calc_weekday_shop_potion_reserve(state, scored_cmds=scored_cmds)
        spendable_gold = gold - gold_reserve
        non_pot_spendable = gold - gold_reserve - pot_reserve
        pot_adv, zf_adv = _resolve_weekday_rescue_advice(
            state, store_items, scored_cmds=scored_cmds, sched_ctx=sched_ctx, strategy=strategy
        )
        if pot_adv is not None:
            pot = pot_adv["pot"]
            pot_nm = pot.get("display_name") or pot["name"]
            pot_price_disp = int(pot.get("price", 0) or 0)
            st_gain_str = f"🎲50%赌+{pot['max_ps']}/0体" if pot["is_gamble"] else f"+{pot['ps']}体"
            upg_step_note = ""
            if has_shop_item_upgrade_chance(state):
                bundle_p = pot.get("bundle_items") or []
                tot_b_qty = sum(max(1, int(bi.get("qty", 1) or 1)) for bi in bundle_p)
                upg_bi = [
                    (i_b, bi)
                    for i_b, bi in enumerate(bundle_p)
                    if is_upgradeable_stamina_store_item(int(bi.get("id", 0) or 0), state)
                ]
                if tot_b_qty > 1 and upg_bi:
                    _, pick_bi = min(
                        upg_bi,
                        key=lambda pair: _stamina_item_upgrade_sort_key(
                            int(pair[1].get("id", 0) or 0), state, pair[0]
                        ),
                    )
                    pick_iid = int(pick_bi.get("id", 0) or 0)
                    pick_meta = _get_store_item_meta(pick_iid, state) or {}
                    pick_ps, pick_max_ps = get_store_potion_effective_ps(pick_meta, state)
                    pot_nm = clean_store_item_display_name(str(pick_bi.get("name") or pick_meta.get("name") or pot_nm))
                    pot_price_disp = int(pick_bi.get("price", 0) or 0)
                    st_gain_str = (
                        f"🎲50%赌+{pick_max_ps}/0体"
                        if pick_meta.get("is_gamble")
                        else f"+{pick_ps}体"
                    )
                    upg_step_note = "·先买1防升阶溢出"
            res_warn = f"·注意{pot_adv['reserve_reason']}" if pot_adv["breaks_reserve"] else ""
            if pot_adv["kind"] == "passive":
                pinfo = pot_adv["ps_passive_info"]
                tips.append(
                    f"⚡低于{pinfo['label']}！先买商店【{pot_nm}({st_gain_str}/{pot_price_disp}金{upg_step_note}{res_warn})】立刻激活{pinfo['char_name']}被动(每训约+{pinfo['turn_loss_ev']:.0f}EV)"
                )
            elif pot["is_gamble"] and pot_adv.get("flips_rest"):
                tips.append(
                    f"⚡可先赌商店【{pot_nm}({st_gain_str}/{pot_price_disp}金{upg_step_note}{res_warn})】救训，未中再休息"
                )
            else:
                tips.append(
                    f"⚡低体可先买商店【{pot_nm}({st_gain_str}/{pot_price_disp}金{upg_step_note}{res_warn})】防训练失败"
                )
        else:
            ref_pot = eval_weekday_store_refresh_potion_buy(state, store_items, scored_cmds=scored_cmds, strategy=strategy)
            if ref_pot is not None:
                ref_items = ref_pot.get("items") or []
                ref_tot_qty = sum(max(1, int(g.get("count", 1) or 1)) for g in ref_items)
                upg_ref = [
                    (i_r, g)
                    for i_r, g in enumerate(ref_items)
                    if is_upgradeable_stamina_store_item(int(g.get("id", 0) or 0), state)
                ]
                if has_shop_item_upgrade_chance(state) and ref_tot_qty > 1 and upg_ref:
                    _, pick_g = min(
                        upg_ref,
                        key=lambda pair: _stamina_item_upgrade_sort_key(
                            int(pair[1].get("id", 0) or 0), state, pair[0]
                        ),
                    )
                    pick_nm_r = clean_store_item_display_name(str(pick_g.get("name") or "精力药"))
                    tips.append(
                        f"🛒明日刷店囤药【⚡{pick_nm_r}(+{int(pick_g.get('unit_ps', 0))}体/{int(pick_g.get('unit_price', 0))}金·先买1防升阶溢出)】"
                    )
                else:
                    tips.append(
                        f"🛒明日刷店囤药【⚡{ref_pot['summary_text']}(+{ref_pot['total_ps']}体/{ref_pot['total_cost']}金·净+{ref_pot['total_net_ev']:.0f}EV)】"
                        f"(R10集训后约{ref_pot['after_next_ps']}体不溢出)"
                    )

        # 3. 盘点商店中的持续回合增益 Buff（同心护符 / 器材指导教程 / 器材指导书 / 特训牛奶 / 神之庇佑；比赛日当天无训练且次日不刷店，一律留到周二训练前再买）
        if not is_match_day_round(state, exp_r):
            for it in store_items:
                iid, price = it["id"], it["price"]
                meta = _get_store_item_meta(iid, state)
                if not meta or meta.get("cat") != "buff":
                    continue
                subcat = meta.get("subcat", "")
                sid = meta.get("state_id")
                days = meta.get("days", 3)
                if sid and sid in active_states:
                    continue  # 同类状态已生效中，不重复推荐

                has_sat = has_doumeki_in_lineup(state)
                cov_trains = count_training_days_in_window(exp_r, days, has_sat_train=has_sat, state=state)

                if subcat == "teammate_emoji":  # 21010 同心护符 (5天全队友表情+5%)
                    em = _eval_teammate_emoji_shop_advice(
                        price, state, exp_r, day_idx, cov_trains, panel_gain, eff_mates_now,
                        gold, non_pot_spendable, has_sat, strategy=strategy,
                    )
                    if em["level"] == "必买":
                        now_s = f"，本训即+{em['now_bonus']}属性" if em["now_bonus"] > 0 else ""
                        tips.append(f"🛒必买【🧧{meta['name']}({price}金)】(5天覆{cov_trains}训全队友表情+5%{now_s}/总约+{em['est_ev']:.0f}EV)")
                    elif em["level"] == "推荐":
                        tips.append(f"🛒推荐买【🧧{meta['name']}({price}金)】(覆{cov_trains}训多人表情+5%，本训+{em['now_bonus']}属性)")
                elif subcat in ("equip_boost_ps", "equip_boost_free"):  # 20010/20020 器材指导教程、1181/1182 指导书（仅对金/彩暴击生效）
                    eb = eval_equip_boost_shop_advice(subcat, meta, price, state, scored_cmds, exp_r, day_idx, strategy=strategy)
                    if eb["recommend"]:
                        if subcat == "equip_boost_ps":
                            tips.append(
                                f"🛒{eb['level']}【{eb['icon']}{meta['name']}({price}金)】({days}天覆{eb['cov_trains']}训暴击加成，本训面板即+{eb['now_boost']})"
                            )
                        else:
                            tips.append(
                                f"🛒推荐买【{eb['icon']}{meta['name']}({price}金)】({days}天覆{eb['cov_trains']}训暴击+{eb['now_boost']}且不加耗体)"
                            )
                elif subcat == "ps_discount":  # 1191/1192 特训牛奶/牛奶+ (-40% / -60% 训练耗体；严保120金底仓，周五/周六不买，含第1周R01与海边周一R22)
                    disc_pct = int(meta.get("discount_pct", 40) or 40)
                    per_save = 13 if disc_pct >= 60 else 9
                    finals_ps_ok = True
                    if exp_r >= 43:
                        saved_ps_fin = cov_trains * per_save
                        ps_base_fin = max(0, ps - 26)
                        est_ps_ev_fin = calc_stamina_potential_delta(
                            ps_base_fin,
                            min(ps_cap, ps_base_fin + saved_ps_fin),
                            state,
                            is_weekend=False,
                            strategy=strategy,
                            vps_scale_override=_get_weekday_supply_vps_scale(strategy),
                        )
                        finals_ps_ok = est_ps_ev_fin > _calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy) + 2.0
                    _mon_ok_tip = (exp_r in (1, 8, 22, 36)) if is_blizzard_chapter(state) else (exp_r in (1, 22))
                    if spendable_gold >= price and cov_trains >= 2 and (_mon_ok_tip or day_idx in (1, 2, 3)) and finals_ps_ok:
                        overflow_soon = wk_next_heal >= 30 and ps >= 110
                        lbl = "必买" if (disc_pct >= 60 and cov_trains >= 3 and not overflow_soon) else "高性价比"
                        tips.append(f"🛒{lbl}【🔥{meta['name']}({price}金)】(覆{cov_trains}训省{disc_pct}%体力≈+{cov_trains*per_save}体)")
                elif subcat == "zero_fail":  # 1131/1132/1133 / 雪原 31049~31051 神之庇佑系（由统一 EV 账本 zf_adv 单源裁决）
                    if zf_adv is not None and int(iid) == int(zf_adv["id"]):
                        lbl = "可买" if zf_adv["breaks_reserve"] else "必买"
                        res_s = f"·注意{zf_adv['reserve_reason']}" if zf_adv["breaks_reserve"] else ""
                        fut_s = (
                            f"·含跨日护盾+{zf_adv['future_shield_ev']:.0f}"
                            if float(zf_adv.get("future_shield_ev", 0.0) or 0.0) >= 5.0
                            else ""
                        )
                        tips.append(
                            f"🛒{lbl}【🔰{zf_adv['name']}({zf_adv['price']}金{res_s})】"
                            f"(锁0%失败解封【{zf_adv['target_name']}(EV:{zf_adv['zf_ev']:.0f})】，原失败{zf_adv['fail_rate']}%{fut_s}，净赚+{zf_adv['net_ev']:.0f}EV！)"
                        )
                        zf_adv = None  # 同一档位仅输出一次

        # 4. 全器材熟练度提升道具 (1113/1111/1112 / 雪原 31045/31043/31044)：统一离散台阶 EV 与动态金币机会成本排序推荐
        bond_cands = []
        for it in store_items:
            meta_b_it = _get_store_item_meta(it["id"], state)
            if meta_b_it and meta_b_it.get("cat") == "bond" and gold >= it["price"]:
                adv = eval_shop_bond_buy_advice(it["id"], it["price"], state, strategy=strategy)
                if adv["recommend"]:
                    bond_cands.append((adv["net_ev"], it, adv, meta_b_it))
        if bond_cands:
            bond_cands.sort(key=lambda x: -x[0])
            _, best_it, best_adv, meta = bond_cands[0]
            best_b = best_adv["b_info"]
            if best_adv["level"] == "必买":
                tips.append(f"🔥商店【{meta['name']}({best_it['price']}金 EV:{best_b['ev']:.0f}·{best_b['tag']})】必买")
            else:
                tips.append(f"🔧商店【{meta['name']}({best_it['price']}金 EV:{best_b['ev']:.0f}·{best_b['tag']})】高性价比")

        # 5. [待测] 平日训练设施升级书 (13010..18020)：与周末 DP 同口径 P5 复利 + 非线性留金机会成本，严守底仓与药水预留
        fac_cands = []
        for it in store_items:
            meta_f = _get_store_item_meta(it["id"], state)
            if meta_f and meta_f.get("cat") == "facility" and gold >= it["price"]:
                adv_f = eval_shop_facility_buy_advice(it["id"], it["price"], state, strategy=strategy, scored_cmds=scored_cmds)
                if adv_f["recommend"]:
                    fac_cands.append((adv_f["net_ev"], it, adv_f, meta_f))
        if fac_cands:
            fac_cands.sort(key=lambda x: -x[0])
            _, best_fit, best_fadv, meta_f = fac_cands[0]
            best_f = best_fadv["f_info"]
            tips.append(
                f"📈商店【{meta_f['name']}({best_fit['price']}金 EV:{best_f['ev']:.0f}·{best_f['tag']}·净+{best_fadv['net_ev']:.0f}EV)】{best_fadv['level']}"
            )

        # 6. 商店流平日 / 雪原刷店前夜 (R09/R44) 高性价比属性货与白神 2★ 特殊商品提醒
        st_adv = eval_weekday_store_stat_buy_advice(state, store_items, strategy=strategy, scored_cmds=scored_cmds)
        if st_adv is not None:
            bs = st_adv["best"]
            ref_tag = "·刷店前" if st_adv["is_refresh_day"] else ""
            st_pfx = "刷店前" if st_adv["is_refresh_day"] else ""
            tips.append(
                f"🛍️{st_pfx}{bs['level']}【{clean_store_item_display_name(bs['name'])}({bs['price']}金 EV:{bs['ev']:.0f}·{bs['tag']}·净+{bs['net_ev']:.0f}EV{ref_tag})】"
            )
    return ("💡 " + " | ".join(tips)) if tips else ""


def format_weekday_hud_tips(
    state: dict,
    scored_cmds: list = None,
    include_shop: bool = True,
    strategy: Optional[dict] = None,
) -> list[str]:
    """
    为清爽版 HUD 底部提示栏提炼极简『防忘与行动提醒』（平时没事时不显示，仅在有回体节点/必买道具/0金福利时出现）。
    返回带 Pango 颜色标签的单行短句列表。
    """
    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    wk_heal_note = sched_ctx.get("weekday_heal_note", "")
    active_states = state.get("active_states", set())
    state_rounds = state.get("state_rounds", {})

    hud_lines = []

    # 第 1 类：赛程固定回体 / 哨子排队回体前瞻 + 当前激活 Buff 剩余天数（合并为 1 行清爽状态提示）
    status_parts = []
    if wk_heal_note:
        status_parts.append(f"<span foreground='#B45309' weight='bold'>{html.escape(wk_heal_note)}</span>")
    active_buff_tags = []
    for sid, bmeta in SHOP_BUFF_STATE_META.items():
        if sid in active_states:
            rem_d = state_rounds.get(sid)
            d_str = f"{rem_d}天" if rem_d else ""
            active_buff_tags.append(f"{bmeta['short']}{d_str}")
    if active_buff_tags:
        status_parts.append(f"<span foreground='#1D4ED8'>{' / '.join(html.escape(t) for t in active_buff_tags)}</span>")
    if status_parts:
        hud_lines.append("  ·  ".join(status_parts))

    # 第 2 类：商店关键时机提醒（与 extract_weekday_shop_items 严格单源，极简去公式尾巴）
    shop_alerts = []
    if include_shop:
        items = extract_weekday_shop_items(state, scored_cmds=scored_cmds, strategy=strategy)
        free_u = [
            f"{x['name']}×{x['count']}" if int(x.get("count", 1) or 1) > 1 else x["name"]
            for x in items if x["kind"] == "free_urgent"
        ]
        free_n = [
            f"{x['name']}×{x['count']}" if int(x.get("count", 1) or 1) > 1 else x["name"]
            for x in items if x["kind"] == "free"
        ]
        if free_u:
            shop_alerts.append(f"⚠️ 刷店前领0金：{' / '.join(free_u)}")
        elif free_n:
            shop_alerts.append(f"🎁 0金：{' / '.join(free_n)}")

        pot_grp = [x for x in items if x["kind"] in ("passive_pot", "gamble_pot", "potion", "restock_pot")]
        if pot_grp:
            k0 = pot_grp[0]["kind"]
            p_names = " / ".join(f"{x['name']}×{x['count']}" if x["count"] > 1 else x["name"] for x in pot_grp)
            p_tot = sum(int(x["price"]) * int(x["count"]) for x in pot_grp)
            res_sfx = f"/{pot_grp[0]['note']}" if (pot_grp[0].get("breaks_reserve") and pot_grp[0].get("note")) else ""
            if k0 == "passive_pot":
                th = int(pot_grp[0].get("passive_thresh", 0) or 0)
                shop_alerts.append(f"⚡ 买 {p_names} ({p_tot}金·保{th}体{res_sfx})")
            elif k0 == "gamble_pot":
                tail = "·未中再休" if pot_grp[0].get("flips_rest") else ""
                shop_alerts.append(f"⚡ 赌 {p_names} ({p_tot}金{res_sfx}){tail}")
            elif k0 == "restock_pot":
                shop_alerts.append(f"🛒 刷店囤药：{p_names} ({p_tot}金)")
            else:
                shop_alerts.append(f"⚡ 买药：{p_names} ({p_tot}金{res_sfx})")

        for x in items:
            if x["kind"] in ("buff", "bond", "facility", "special", "stat"):
                cnt = max(1, int(x.get("count", 1) or 1))
                cnt_s = f"×{cnt}" if cnt > 1 else ""
                tot_p = int(x["price"]) * cnt
                res_s = f"/{x['note']}" if (x.get("breaks_reserve") and x.get("note")) else ""
                shop_alerts.append(f"🛒 {x['name']}{cnt_s} ({tot_p}金{res_s})")

    if shop_alerts:
        hud_lines.append(
            "<span foreground='#0369A1'>" + "  ·  ".join(html.escape(a) for a in shop_alerts) + "</span>"
        )

    return hud_lines


def extract_weekday_shop_items(
    state: dict,
    scored_cmds: list = None,
    strategy: Optional[dict] = None,
) -> list[dict]:
    """
    平日商店推荐的单一结构化真值：供右上角进店前胶囊、进商店底部逐件清单贴纸与经典浮窗共用。
    每项含 id / kind / name / count / price / note / is_gamble / breaks_reserve。
    """
    store_items = [it for it in state.get("store_items", []) if is_store_item_buyable(it)]
    if not store_items:
        return []

    out: list[dict] = []
    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    wk_next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r = sched_ctx.get("exp_round", state.get("exp_round", 1))
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = state.get("gold", 0)
    active_states = state.get("active_states", set())

    # 1. 0 金免费品（按游戏内干净原名逐件列出；雪原刷店前夜标 free_urgent）
    rec_free_items = [
        it for it in store_items
        if is_recommended_free_store_item(it, state) and not is_blizzard_deferred_free_gift(it, state)
    ]
    is_pre_rf = is_blizzard_chapter(state) and (
        (exp_r in (9, 44)) or (int(state.get("chapter_cfg_id", 7) or 7) == 7 and exp_r >= 43)
    )
    for it_f in rec_free_items:
        iid_f = int(it_f.get("id", 0) or 0)
        price_f = int(it_f.get("price", 0) or 0)
        rec_qty_f = calc_recommended_free_store_qty(it_f, state)
        if rec_qty_f <= 0:
            continue
        if is_shirakami_special_store_item(iid_f, price_f, state)[1]:
            nm_f = resolve_shirakami_store_item_name(iid_f, price_f, state, fallback_free="白神强力商品")
        else:
            mf = _get_store_item_meta(iid_f, state)
            nm_f = clean_store_item_display_name(str((mf or {}).get("name") or "")) or f"道具#{iid_f}"
        out.append({
            "id": iid_f,
            "kind": "free_urgent" if is_pre_rf else "free",
            "name": nm_f,
            "count": rec_qty_f,
            "price": 0,
            "note": "刷店前" if is_pre_rf else "",
            "is_gamble": False,
            "breaks_reserve": False,
        })

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    best_cmd = best_train["cmd"] if best_train else {}
    mate_cnt = best_cmd.get("mate_count", 0) + (1 if _cmd_has_companion_npc(best_cmd, state) else 0)
    mate_ids = best_cmd.get("mate_ids", [])
    lineup_all = set(state.get("teammate_char_ids", [])) | (
        {state["main_char_id"]} if state.get("main_char_id") else set()
    )
    has_pull = (1046 in lineup_all) or (1035 in lineup_all) or (1046 in mate_ids) or (1035 in mate_ids)
    eff_mates_now = (mate_cnt + (0.9 if has_pull and best_cmd.get("mate_count", 0) < 4 else 0.0)) if mate_cnt > 0 else 0.0

    # 2. 望月/克拉丽丝体力线前置买药 & 低体救训买药/赌药/神之庇佑同台互斥裁决 & R09 刷店前囤药
    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    pot_reserve, _ = calc_weekday_shop_potion_reserve(state, scored_cmds=scored_cmds)
    spendable_gold = gold - gold_reserve
    non_pot_spendable = gold - gold_reserve - pot_reserve
    pot_adv, zf_adv = _resolve_weekday_rescue_advice(
        state, store_items, scored_cmds=scored_cmds, sched_ctx=sched_ctx, strategy=strategy
    )
    spent_planned = 0
    if pot_adv is not None:
        pot = pot_adv["pot"]
        breaks_res = bool(pot_adv["breaks_reserve"])
        res_note = f"留{pot_adv['gold_reserve']}金" if breaks_res else ""
        bundle = pot.get("bundle_items") or [{
            "id": int(pot.get("id", 0) or 0),
            "name": str(pot.get("name") or "体力药"),
            "qty": max(1, int(pot.get("qty", 1) or 1)),
            "price": int(pot.get("price", 0) or 0),
        }]
        if pot_adv["kind"] == "passive":
            pinfo = pot_adv["ps_passive_info"]
            for bi in bundle:
                qty_b = max(1, int(bi.get("qty", 1) or 1))
                price_b = int(bi.get("price", 0) or 0)
                spent_planned += price_b * qty_b
                out.append({
                    "id": int(bi.get("id", 0) or 0),
                    "kind": "passive_pot",
                    "name": clean_store_item_display_name(str(bi.get("name") or "体力药")),
                    "count": qty_b,
                    "price": price_b,
                    "note": res_note,
                    "is_gamble": bool(pot.get("is_gamble")),
                    "breaks_reserve": breaks_res,
                    "passive_thresh": int(pinfo["thresh"]),
                    "passive_char": str(pinfo["char_name"]),
                })
        else:
            kind_p = "gamble_pot" if pot.get("is_gamble") else "potion"
            for bi in bundle:
                qty_b = max(1, int(bi.get("qty", 1) or 1))
                price_b = int(bi.get("price", 0) or 0)
                spent_planned += price_b * qty_b
                out.append({
                    "id": int(bi.get("id", 0) or 0),
                    "kind": kind_p,
                    "name": clean_store_item_display_name(str(bi.get("name") or "体力药")),
                    "count": qty_b,
                    "price": price_b,
                    "note": res_note,
                    "is_gamble": bool(pot.get("is_gamble")),
                    "breaks_reserve": breaks_res,
                    "flips_rest": bool(pot_adv.get("flips_rest")),
                })
    else:
        ref_pot = eval_weekday_store_refresh_potion_buy(state, store_items, scored_cmds=scored_cmds, strategy=strategy)
        if ref_pot is not None:
            for g in ref_pot["items"]:
                qty_g = max(1, int(g.get("count", 1) or 1))
                price_g = int(g.get("unit_price", 0) or 0)
                spent_planned += price_g * qty_g
                out.append({
                    "id": int(g.get("id", 0) or 0),
                    "kind": "restock_pot",
                    "name": clean_store_item_display_name(str(g.get("name") or "体力药")),
                    "count": qty_g,
                    "price": price_g,
                    "note": "刷店前",
                    "is_gamble": False,
                    "breaks_reserve": False,
                })

    # 3. 持续 Buff（严守底仓与比赛日隔离）
    has_sat = has_doumeki_in_lineup(state)
    if not is_match_day_round(state, exp_r):
        for it in store_items:
            iid, price = it["id"], it["price"]
            meta = _get_store_item_meta(iid, state)
            if not meta or meta.get("cat") != "buff" or gold < price:
                continue
            sid = meta.get("state_id")
            if sid and sid in active_states:
                continue
            subcat = meta.get("subcat", "")
            days = meta.get("days", 3)
            cov_trains = count_training_days_in_window(exp_r, days, has_sat_train=has_sat, state=state)
            picked_buff = False
            breaks_res_b = False
            if subcat == "zero_fail":
                if zf_adv is not None and int(iid) == int(zf_adv["id"]):
                    picked_buff = True
                    breaks_res_b = bool(zf_adv["breaks_reserve"])
                    zf_picked_meta = zf_adv
                    zf_adv = None
                else:
                    zf_picked_meta = None
            else:
                zf_picked_meta = None
            if subcat == "teammate_emoji":
                panel_gain_b = int(best_cmd.get("total_stat_gain", 0) or 0)
                em_b = _eval_teammate_emoji_shop_advice(
                    price, state, exp_r, day_idx, cov_trains, panel_gain_b, eff_mates_now,
                    gold, non_pot_spendable, has_sat, strategy=strategy,
                )
                picked_buff = bool(em_b["recommend"])
            elif subcat in ("equip_boost_ps", "equip_boost_free"):
                eb = eval_equip_boost_shop_advice(subcat, meta, price, state, scored_cmds, exp_r, day_idx, strategy=strategy)
                picked_buff = bool(eb["recommend"])
            elif subcat == "ps_discount" and spendable_gold >= price and cov_trains >= 2 and (((exp_r in (1, 8, 22, 36)) if is_blizzard_chapter(state) else (exp_r in (1, 22))) or day_idx in (1, 2, 3)):
                disc_pct = int(meta.get("discount_pct", 40) or 40)
                per_save_b = 13 if disc_pct >= 60 else 9
                finals_ps_ok_b = True
                if exp_r >= 43:
                    ps_base_b = max(0, ps - 26)
                    est_ps_b = calc_stamina_potential_delta(
                        ps_base_b,
                        min(ps_cap, ps_base_b + cov_trains * per_save_b),
                        state,
                        is_weekend=False,
                        strategy=strategy,
                        vps_scale_override=_get_weekday_supply_vps_scale(strategy),
                    )
                    finals_ps_ok_b = est_ps_b > _calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy) + 2.0
                picked_buff = bool(finals_ps_ok_b)
            if picked_buff:
                spent_planned += int(price)
                buff_entry = {
                    "id": int(iid),
                    "kind": "buff",
                    "name": clean_store_item_display_name(str(meta.get("name") or f"道具#{iid}")),
                    "count": 1,
                    "price": int(price),
                    "note": f"留{gold_reserve}金" if breaks_res_b else "",
                    "is_gamble": False,
                    "breaks_reserve": breaks_res_b,
                }
                if zf_picked_meta is not None:
                    buff_entry["subcat"] = "zero_fail"
                    buff_entry["flips_rest"] = bool(zf_picked_meta["flips_rest"])
                    buff_entry["target_idx"] = int(zf_picked_meta["target_idx"])
                    buff_entry["target_name"] = str(zf_picked_meta["target_name"])
                    buff_entry["net_ev"] = float(zf_picked_meta["net_ev"])
                out.append(buff_entry)

    # 4. 全器材熟练度道具（支持同款多件递推连买，避免买 1 件后又冒出第 2 件）
    bond_cands = []
    for it in store_items:
        meta_bb = _get_store_item_meta(it["id"], state)
        if meta_bb and meta_bb.get("cat") == "bond" and gold >= it["price"]:
            adv = eval_shop_bond_buy_advice(it["id"], it["price"], state, strategy=strategy)
            if adv["recommend"]:
                bond_cands.append((adv["net_ev"], it, meta_bb))
    if bond_cands:
        bond_cands.sort(key=lambda x: -x[0])
        _, best_it, meta_bb = bond_cands[0]
        p_bb = int(best_it["price"])
        stock_bb = max(1, min(int(best_it.get("num", 1) or 1), 3))
        buy_cnt_bb = 1
        sim_gold_bb = max(0, int(gold) - spent_planned - p_bb)
        if stock_bb > 1 and p_bb > 0 and sim_gold_bb >= p_bb:
            gain_bb = int(meta_bb.get("trammel_gain", 5) or 5)
            base_tram_bb = dict(state.get("supactor_trammel") or state.get("supactor_card_trammel") or {})
            sim_tram_bb = {k: min(100, int(v) + gain_bb) for k, v in base_tram_bb.items()} if base_tram_bb else {}
            while buy_cnt_bb < stock_bb and sim_gold_bb >= p_bb:
                if sim_tram_bb and all(int(v) >= 100 for v in sim_tram_bb.values()):
                    break
                st_sim_bb = dict(state, gold=sim_gold_bb)
                adv_next_bb = eval_shop_bond_buy_advice(
                    best_it["id"], p_bb, st_sim_bb, trammel_override=sim_tram_bb or None, strategy=strategy
                )
                if not adv_next_bb["recommend"]:
                    break
                buy_cnt_bb += 1
                sim_gold_bb = max(0, sim_gold_bb - p_bb)
                if sim_tram_bb:
                    sim_tram_bb = {k: min(100, int(v) + gain_bb) for k, v in sim_tram_bb.items()}
        spent_planned += p_bb * buy_cnt_bb
        out.append({
            "id": int(best_it["id"]),
            "kind": "bond",
            "name": clean_store_item_display_name(str(meta_bb.get("name") or f"道具#{best_it['id']}")),
            "count": buy_cnt_bb,
            "price": p_bb,
            "note": "",
            "is_gamble": False,
            "breaks_reserve": False,
        })

    # 5. 训练设施升级书（支持同款多本递推连买，避免买 1 本后又冒出第 2 本）
    fac_cands_b = []
    for it in store_items:
        meta_f = _get_store_item_meta(it["id"], state)
        if meta_f and meta_f.get("cat") == "facility" and gold >= it["price"]:
            adv_f = eval_shop_facility_buy_advice(it["id"], it["price"], state, strategy=strategy, scored_cmds=scored_cmds)
            if adv_f["recommend"]:
                fac_cands_b.append((adv_f["net_ev"], it, meta_f))
    if fac_cands_b:
        fac_cands_b.sort(key=lambda x: -x[0])
        _, best_fit, meta_f = fac_cands_b[0]
        p_ff = int(best_fit["price"])
        stock_ff = max(1, min(int(best_fit.get("num", 1) or 1), 3))
        buy_cnt_ff = 1
        sim_gold_ff = max(0, int(gold) - spent_planned - p_ff)
        if stock_ff > 1 and p_ff > 0 and sim_gold_ff >= p_ff:
            t_idx_ff = int(meta_f.get("train_idx", 1) or 1)
            lv_gain_ff = int(meta_f.get("lv_gain") or (2 if (int(best_fit["id"]) % 100 == 20) else 1))
            eff_lvs_ff = _resolve_effective_focus_levels(state)
            sim_lv_ff = min(5, int(eff_lvs_ff.get(t_idx_ff, 1)) + lv_gain_ff)
            while buy_cnt_ff < stock_ff and sim_gold_ff >= p_ff and sim_lv_ff < 5:
                st_sim_ff = dict(state, gold=sim_gold_ff)
                adv_next_ff = eval_shop_facility_buy_advice(
                    best_fit["id"], p_ff, st_sim_ff, strategy=strategy, scored_cmds=scored_cmds, cur_lv_override=sim_lv_ff
                )
                if not adv_next_ff["recommend"]:
                    break
                buy_cnt_ff += 1
                sim_gold_ff = max(0, sim_gold_ff - p_ff)
                sim_lv_ff = min(5, sim_lv_ff + lv_gain_ff)
        spent_planned += p_ff * buy_cnt_ff
        out.append({
            "id": int(best_fit["id"]),
            "kind": "facility",
            "name": clean_store_item_display_name(str(meta_f.get("name") or f"道具#{best_fit['id']}")),
            "count": buy_cnt_ff,
            "price": p_ff,
            "note": "",
            "is_gamble": False,
            "breaks_reserve": False,
        })

    # 6. 商店流平日 / 雪原刷店前夜高性价比属性货与白神 2★ 特殊商品
    st_adv_b = eval_weekday_store_stat_buy_advice(state, store_items, strategy=strategy, scored_cmds=scored_cmds)
    if st_adv_b is not None:
        arch_k_st, _, _ = _fast_strategy_archetype(strategy)
        prior_planned_qty = sum(max(1, int(x.get("count", 1) or 1)) for x in out)
        base_buy_cnt_st = int(state.get("normal_store_buy_cnt", 0) or 0)
        prior_hinata_reb = (
            calc_hinata_buy3_rebate(state, cur_buy_cnt=base_buy_cnt_st, step_buys=prior_planned_qty)[0]
            if prior_planned_qty > 0
            else 0
        )
        sim_buy_cnt_st = base_buy_cnt_st + prior_planned_qty
        rem_stat_bud = max(0, non_pot_spendable - spent_planned + prior_hinata_reb)
        sim_gold_st = max(0, int(gold) - spent_planned + prior_hinata_reb)
        sim_props_st = dict(state.get("props") or {})
        is_blz_st = is_blizzard_chapter(state)
        blz_step_idx = prior_planned_qty
        cands_st = list(st_adv_b.get("candidates") or [st_adv_b["best"]])
        added_stat = 0
        for idx_c, c_st in enumerate(cands_st):
            p_st = int(c_st["price"])
            iid_st = int(c_st["id"])
            stock_st = max(1, int(c_st.get("num", 1) or 1))
            is_spec = (c_st.get("cat") == "special")
            if idx_c > 0:
                if arch_k_st != "store" or added_stat >= 3:
                    break
                if not is_spec and p_st > rem_stat_bud:
                    continue
                if is_spec and p_st > sim_gold_st:
                    continue

            buy_cnt = 1
            if is_spec:
                imm_sp1, _ = calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_buy_cnt_st, step_buys=1)
                sim_gold_st = max(0, sim_gold_st - p_st) + imm_sp1
                sim_buy_cnt_st += 1
                blz_step_idx += 1
                while buy_cnt < stock_st and p_st > 0 and sim_gold_st >= p_st:
                    imm_spn, eff_spn = calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_buy_cnt_st, step_buys=1)
                    g_opp_next = calc_keep_gold_ev(sim_gold_st, state, strategy=strategy) - calc_keep_gold_ev(
                        max(0.0, float(sim_gold_st - p_st)) + eff_spn, state, strategy=strategy
                    )
                    if 95.0 - g_opp_next <= 0.0:
                        break
                    buy_cnt += 1
                    sim_gold_st = max(0, sim_gold_st - p_st) + imm_spn
                    sim_buy_cnt_st += 1
                    blz_step_idx += 1
            else:
                s1 = calc_shop_stat_item_ev(iid_st, state, strategy=strategy, cur_props=sim_props_st, cnt=1)
                sim_props_st = dict(s1.get("next_props") or sim_props_st)
                imm_st1, _ = calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_buy_cnt_st, step_buys=1)
                rem_stat_bud = max(0, rem_stat_bud - p_st) + imm_st1
                sim_gold_st = max(0, sim_gold_st - p_st) + imm_st1
                sim_buy_cnt_st += 1
                blz_step_idx += 1
                eff_min_net = float(c_st.get("eff_min_net", st_adv_b.get("min_net_ev", 6.0)) or 0.0)
                while buy_cnt < stock_st and p_st > 0 and p_st <= rem_stat_bud and p_st <= sim_gold_st:
                    s_next = calc_shop_stat_item_ev(iid_st, state, strategy=strategy, cur_props=sim_props_st, cnt=1)
                    g_ev_next = float(s_next.get("ev", 0.0) or 0.0)
                    if g_ev_next <= 0.0:
                        break
                    if arch_k_st != "store" and (g_ev_next / float(p_st)) < 0.65:
                        break
                    if is_blz_st:
                        g_ev_next += calc_blizzard_buy5_marginal_ev(
                            state, strategy=strategy, step_buys=blz_step_idx + 1
                        ) - calc_blizzard_buy5_marginal_ev(
                            state, strategy=strategy, step_buys=blz_step_idx
                        )
                    imm_stn, eff_stn = calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_buy_cnt_st, step_buys=1)
                    g_opp_next = calc_keep_gold_ev(sim_gold_st, state, strategy=strategy) - calc_keep_gold_ev(
                        max(0.0, float(sim_gold_st - p_st)) + eff_stn, state, strategy=strategy
                    )
                    if (g_ev_next - g_opp_next) < eff_min_net:
                        break
                    buy_cnt += 1
                    sim_props_st = dict(s_next.get("next_props") or sim_props_st)
                    rem_stat_bud = max(0, rem_stat_bud - p_st) + imm_stn
                    sim_gold_st = max(0, sim_gold_st - p_st) + imm_stn
                    sim_buy_cnt_st += 1
                    blz_step_idx += 1

            out.append({
                "id": iid_st,
                "kind": "special" if is_spec else "stat",
                "name": clean_store_item_display_name(str(c_st["name"])),
                "count": buy_cnt,
                "price": p_st,
                "note": "",
                "is_gamble": False,
                "breaks_reserve": False,
            })
            added_stat += 1

    ordered_items = order_items_for_arashiyama_restock(
        out, state, strategy=strategy, avail_gold=gold, is_final=False
    )
    return cap_upgradeable_stamina_buys_for_step(ordered_items, state, is_final=False)


def extract_weekday_shop_badge(
    state: dict,
    scored_cmds: list = None,
    strategy: Optional[dict] = None,
) -> str:
    """
    提取右上角独立「商店提示微窗」的极简好货摘要（由 extract_weekday_shop_items 单源派生，
    保留游戏内完整原名、去冗余动词与公式尾巴、项内严禁用 `+` 拼接商品）。
    """
    items = extract_weekday_shop_items(state, scored_cmds=scored_cmds, strategy=strategy)
    if not items:
        return ""

    alerts: list[str] = []

    free_u = [
        f"{x['name']}×{x['count']}" if int(x.get("count", 1) or 1) > 1 else x["name"]
        for x in items if x["kind"] == "free_urgent"
    ]
    free_n = [
        f"{x['name']}×{x['count']}" if int(x.get("count", 1) or 1) > 1 else x["name"]
        for x in items if x["kind"] == "free"
    ]
    if free_u:
        alerts.append(f"🎁 0金·速领 {' / '.join(free_u)}")
    elif free_n:
        alerts.append(f"🎁 0金 {' / '.join(free_n)}")

    pot_grp = [x for x in items if x["kind"] in ("passive_pot", "gamble_pot", "potion", "restock_pot")]
    if pot_grp:
        k0 = pot_grp[0]["kind"]
        p_names = " / ".join(f"{x['name']}×{x['count']}" if x["count"] > 1 else x["name"] for x in pot_grp)
        p_tot = sum(int(x["price"]) * int(x["count"]) for x in pot_grp)
        res_tag = f"/{pot_grp[0]['note']}" if (pot_grp[0].get("breaks_reserve") and pot_grp[0].get("note")) else ""
        if k0 == "passive_pot":
            th = int(pot_grp[0].get("passive_thresh", 0) or 0)
            alerts.append(f"⚡ 保{th}体 {p_names}({p_tot}金{res_tag})")
        elif k0 == "gamble_pot":
            alerts.append(f"🛒 赌 {p_names}({p_tot}金{res_tag})")
        elif k0 == "restock_pot":
            alerts.append(f"🛒 囤药 {p_names}({p_tot}金)")
        else:
            alerts.append(f"🛒 买药 {p_names}({p_tot}金{res_tag})")

    stat_shown = 0
    for x in items:
        k = x["kind"]
        if k == "buff":
            res_s = f"({x['note']})" if (x.get("breaks_reserve") and x.get("note")) else ""
            alerts.append(f"🛒 {x['name']}{res_s}")
        elif k in ("bond", "facility"):
            cnt = max(1, int(x.get("count", 1) or 1))
            cnt_s = f"×{cnt}" if cnt > 1 else ""
            alerts.append(f"🛒 {x['name']}{cnt_s}({int(x['price']) * cnt}金)")
        elif k in ("special", "stat"):
            if stat_shown < 2:
                cnt = max(1, int(x.get("count", 1) or 1))
                cnt_s = f"×{cnt}" if cnt > 1 else ""
                alerts.append(f"🛍️ {x['name']}{cnt_s}({int(x['price']) * cnt}金)")
                stat_shown += 1

    return " · ".join(alerts)


# 公开符号别名（供同仓模块与门面无私有导入引用）
eval_weekday_stamina_potion_advice = _eval_weekday_stamina_potion_advice
eval_weekday_zero_fail_advice = _eval_weekday_zero_fail_advice
resolve_weekday_rescue_advice = _resolve_weekday_rescue_advice
infer_event_branches = _infer_event_branches
resolve_effective_focus_levels = _resolve_effective_focus_levels
facility_stat_cap_room_factor = _facility_stat_cap_room_factor
count_maxed_crit_cards = _count_maxed_crit_cards
eval_single_card_trammel_gain_ev = _eval_single_card_trammel_gain_ev
calc_early_flat_stat_scale = _calc_early_flat_stat_scale
