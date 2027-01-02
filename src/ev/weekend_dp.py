#!/usr/bin/env python3
"""
ev/weekend_dp.py — 周末双步 DP 路径与资金/体能联立求解器（DAG L7）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Any, Callable, Optional

from edu_state_machine import infer_exp_round, is_blizzard_chapter

from .primitives import (
    calc_blizzard_cycle_expected_dppa,
    calc_blizzard_master_teammate_insurance_ev,
    estimate_gasha_whistle_gain,
    get_blizzard_blind_gasha_stat_mults,
    get_remaining_trains,
    get_store_item_meta,
    has_doumeki_star2,
    has_next_week_note_egg_window,
    has_nogami_in_lineup,
    has_pending_blizzard_shop_ppa_growth,
    is_ch6_r48_store_persists_r49,
    is_note_egg_cfg_id,
    is_note_egg_exhausted,
    is_shop_refresh_eve,
    normalize_gashapon_cfg_id,
)
from .strategy import (
    calc_minigame_lineup_profile,
    calc_nogami_weekday_gasha_mult,
    fast_strategy_archetype,
    get_lineup_ps_bonus_thresholds,
    get_passive_sat_allowance,
)
from .constants import SHIRAKAMI_GOLD_GIFT_GOLD, SHIRAKAMI_GOLD_GIFT_IDS
from .shop_core import (
    sim_arashiyama_restock_step_evs,
    arashiyama_restock_bonus_pct,
    can_item_consume_arashiyama_slot,
    cap_upgradeable_stamina_buys_for_step,
    get_arashiyama_restock_profile,
    get_shelf_item_restock_effect_pct,
    pick_blizzard_cash_unlock_gifts,
)
from .gacha import (
    calc_minigame_dynamic_ev,
    calc_sunday_blind_gasha_ev,
    estimate_blind_sunday_minigame_ev,
    eval_gacha_chain_addon,
)
from .shop_advice import (
    calc_arashiyama_exact_burn_losses,
    calc_arashiyama_slot_opp_cost,
    eval_arashiyama_midweek_early_drain,
    order_items_for_arashiyama_restock,
    plan_final_match_shop_clearance,
)
from .training import estimate_sunday_blind_train_dist, score_training_turn


# =============================================================================
# 内部上下文容器（零闭包隐式依赖）
# =============================================================================

@dataclass(slots=True)
class _WeekendDpCtx:
    """周末双步 DP 与末动求解器的预计算只读参数、惰性缓存与输出容器。"""

    state: dict
    strategy: dict
    ctx: dict
    shop_ctx: dict
    cand_ctx: dict

    # 基础状态与上下文
    ps: int
    ps_cap: int
    gold: int
    wk_day: int
    sched_ctx: dict
    week_no: int
    next_week_trains: int
    is_final_single_weekend: bool
    is_weekday_outing: bool
    is_special_event_gasha: bool
    is_gasha_continue: bool
    gasha_select_cnt: int
    weekday_train_scored: list
    has_weekend_train: bool
    scored_sat_trains: list
    gasha_pool_stale: bool

    # 商店优化器回调与物品集
    keep_gold_ev: Callable[..., float]
    base_keep_gold_ev: float
    shop_baseline_ev: float
    net_ev_baseline: float
    eff_gold_val: Callable[[float], float]
    v_ps_delta: Callable[..., float]
    free_items: list
    stamina_items: list
    plan_final_shop_stats: Callable[..., dict]
    plan_shop_investments: Callable[..., dict]
    plan_shop_potions: Callable[..., dict]
    plan_shop_inv_and_pot: Callable[..., tuple]

    # 候选动作预估值（来自 weekend_candidates）
    scored_gashapon: list
    afford_gashas: list
    best_gasha: Optional[dict]
    scored_minigame: list
    afford_mgs: list
    best_mg: Optional[dict]
    mg_prefix: str
    gasha_disc_active: bool
    mg_disc_active: bool
    mg_spec_active: bool
    out_spec_active: bool
    gasha_disc_tag: str
    mg_disc_tag: str
    sun_spec_mg: Optional[dict]
    work_light: dict
    work_heavy: dict
    wl_urgent: bool
    wh_urgent: bool
    wl_mates: int
    wh_mates: int
    out_mates: int
    rest_mates: int
    mate_stat_10_ev: float
    wl_today_gold: int
    wh_today_gold: int
    wl_ev_direct: float
    calc_wh_dir_ev: Callable[..., float]
    wh_ev_direct: float
    wl_short: str
    wh_short: str
    sun_wl_keep_gold: int
    sun_wh_keep_gold: int
    sun_wl_keep_short: str
    sun_wh_keep_short: str
    sun_wl_keep_ev: float
    sun_wl_after_work_gold: int
    sun_wh_after_work_gold: int
    sun_wh_after_work_short: str
    has_work_penalty_447: bool
    exp_r_dp: int
    gold_task_sun_wh_active: bool
    store_persists_after_sun: bool
    rest_short: str
    is_bliz_dp: bool
    park_big_rest_ps: int
    park_light_rest_ps: int
    out_gold_gain: int
    out_base_stat_ev: float
    out_short: str
    sun_out_no_mate_short: str
    sun_rest_no_mate_short: str
    is_bliz_ch7_w6_dp: bool
    rest_check_ps: int
    rest_mate_bond_ev: float
    weekend_rest_opp_pen: float
    build_sunday_pivot_ctx: Callable[..., dict]
    gasha_profile: dict
    active_regen_tonight: int
    base_regen_ps_bonus: int
    rem_regen_after_tonight: int
    arch_key_dp: str
    allow_regular_sun_mg: bool

    # 岚山补货槽与前置饮药救援派生参数
    is_normal_saturday_dp: bool
    arashi_prof_resc: dict
    arashi_slot_active_resc: bool
    shelf_by_id_dp: dict[int, dict]
    is_sat_defer_arashi_slot: bool
    sat_dppa_dp: Any
    has_free_stamina_pot_wk: bool
    lineup_ps_bonus_thresholds: list

    # 惰性缓存与可变结果容器
    sun_mg_pool_cache: dict[tuple[bool, bool], tuple[int, list[tuple[float, int, float]]]] = field(default_factory=dict)
    sun_mg_tot_cache: dict[tuple, tuple[float, int, str]] = field(default_factory=dict)
    state_after_sat_mg: Optional[dict] = None
    sat_slot_opp_cache: dict[tuple, float] = field(default_factory=dict)
    lifted_sat_train_cache: dict[int, dict[int, dict]] = field(default_factory=dict)
    plan_steps: list[str] = field(default_factory=list)
    continue_tier_guides: list[dict] = field(default_factory=list)
    gasha_continue_action: str = ""


@dataclass(slots=True)
class _FinalStepCtx:
    """周日/R48 末动清仓求解的局部只读参数与 R49 清仓缓存。"""

    final_store_persists_r49: bool
    defer_w1_free_pure_pot: bool
    zero_gold_pure_pot_map: dict[int, dict]
    r49_clr_cache: dict[int, dict] = field(default_factory=dict)
    r49_raw_clr_cache: dict[int, dict] = field(default_factory=dict)
    r49_clr_eval_cache: dict = field(default_factory=dict)
    r49_full_clr_cache: Optional[dict] = None
    r49_joint_base_cache: Optional[dict] = None


def _build_weekend_dp_ctx(
    state: dict,
    strategy: dict,
    ctx: dict,
    shop_ctx: dict,
    cand_ctx: dict,
) -> _WeekendDpCtx:
    """预计算周末 DP 所需的全部只读参数与惰性缓存容器。"""
    ps = ctx["ps"]
    ps_cap = ctx["ps_cap"]
    gold = ctx["gold"]
    wk_day = ctx["wk_day"]
    week_no = ctx["week_no"]
    next_week_trains = ctx["next_week_trains"]
    is_final_single_weekend = ctx["is_final_single_weekend"]
    is_weekday_outing = bool(ctx.get("is_weekday_outing", False))
    is_special_event_gasha = bool(ctx.get("is_special_event_gasha", False))
    is_gasha_continue = bool(ctx.get("is_gasha_continue", False))
    keep_gold_ev = shop_ctx["keep_gold_ev"]
    base_keep_gold_ev = round(float(keep_gold_ev(gold)), 1)
    eff_gold_val = cand_ctx.get("eff_gold_val") or (lambda g_v: float(keep_gold_ev(max(0.0, float(g_v)))))
    if not (is_final_single_weekend or is_weekday_outing or is_special_event_gasha or is_gasha_continue):
        shop_only_tot = round(float(eff_gold_val(gold)), 1)
        shop_baseline_ev = max(0.0, round(shop_only_tot - base_keep_gold_ev, 1))
        net_ev_baseline = round(base_keep_gold_ev + shop_baseline_ev, 1)
    else:
        shop_baseline_ev = 0.0
        net_ev_baseline = base_keep_gold_ev
    free_items = shop_ctx["free_items"]
    stamina_items = shop_ctx["stamina_items"]

    sun_wh_after_work_gold = cand_ctx["sun_wh_after_work_gold"]
    sun_wh_after_work_short = cand_ctx.get("sun_wh_after_work_short") or f"🔨重打工(-25体+{sun_wh_after_work_gold}金)"
    exp_r_dp = infer_exp_round(state)
    gt_dp = state.get("active_gold_task")
    gt_deadline_dp = int((gt_dp or {}).get("deadline_round", 31) or 31)
    gold_task_sun_wh_active = bool(
        gt_dp and gt_dp.get("status") == 1 and exp_r_dp <= gt_deadline_dp
    )
    is_bliz_dp = bool(cand_ctx.get("is_bliz_cand"))
    park_big_rest_ps = int(cand_ctx.get("park_big_rest_ps", 70) or 70)
    park_light_rest_ps = int(cand_ctx.get("park_light_rest_ps", 30) or 30)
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
    active_regen_tonight = int(cand_ctx.get("active_regen_tonight", 0) or 0)
    base_regen_ps_bonus = int(cand_ctx.get("base_regen_ps_bonus", 0) or 0)
    rem_regen_after_tonight = max(0, base_regen_ps_bonus - active_regen_tonight)
    arch_key_dp, _, _ = fast_strategy_archetype(strategy)
    allow_regular_sun_mg = (arch_key_dp == "minigame") and (next_week_trains > 0)

    plan_steps: list[str] = []
    _as_dp = state.get("active_states") or set()
    _sr_dp = state.get("state_rounds") or {}
    _is_377_last_day_dp = (377 in _as_dp) and (int(_sr_dp.get(377, 1) or 1) <= 1)
    is_normal_saturday_dp = (
        wk_day == 1
        and not is_final_single_weekend
        and not is_weekday_outing
        and not is_gasha_continue
        and not is_special_event_gasha
        and not is_shop_refresh_eve(state)
    )
    final_store_persists_r49_dp = bool(
        is_final_single_weekend
        and is_bliz_dp
        and is_ch6_r48_store_persists_r49(state, exp_r_dp)
    )
    is_store_persists_weekend_dp = bool(
        is_normal_saturday_dp or (final_store_persists_r49_dp and not _is_377_last_day_dp)
    )
    if free_items and not is_store_persists_weekend_dp:
        f_names = "、".join(x["name"] for x in free_items)
        plan_steps.append(f"🎁 先领商店 0 金【{f_names}】")

    arashi_prof_resc = get_arashiyama_restock_profile(state)
    arashi_slot_active_resc = bool(arashi_prof_resc.get("active") and int(arashi_prof_resc.get("rem_total", 0)) > 0)
    shelf_by_id_dp = {
        int(sit.get("id", 0) or 0): sit
        for sit in (state.get("store_items") or [])
        if isinstance(sit, dict) and int(sit.get("id", 0) or 0) > 0
    }
    is_sat_defer_arashi_slot = bool(is_normal_saturday_dp and arashi_slot_active_resc)
    sat_dppa_dp = calc_blizzard_cycle_expected_dppa(state) if is_sat_defer_arashi_slot else None
    has_free_stamina_pot_wk = any(
        int(x.get("price", 0) or 0) == 0 and int(x.get("num", 0) or 0) > 0 and not x.get("is_gamble")
        for x in stamina_items
    )

    return _WeekendDpCtx(
        state=state,
        strategy=strategy,
        ctx=ctx,
        shop_ctx=shop_ctx,
        cand_ctx=cand_ctx,
        ps=ps,
        ps_cap=ps_cap,
        gold=gold,
        wk_day=wk_day,
        sched_ctx=ctx["sched_ctx"],
        week_no=week_no,
        next_week_trains=next_week_trains,
        is_final_single_weekend=is_final_single_weekend,
        is_weekday_outing=is_weekday_outing,
        is_special_event_gasha=is_special_event_gasha,
        is_gasha_continue=is_gasha_continue,
        gasha_select_cnt=int(ctx.get("gasha_select_cnt", 0) or 0),
        weekday_train_scored=ctx.get("weekday_train_scored") or [],
        has_weekend_train=ctx["has_weekend_train"],
        scored_sat_trains=ctx["scored_sat_trains"],
        gasha_pool_stale=bool(ctx.get("gasha_pool_stale", False)),
        keep_gold_ev=keep_gold_ev,
        base_keep_gold_ev=base_keep_gold_ev,
        shop_baseline_ev=shop_baseline_ev,
        net_ev_baseline=net_ev_baseline,
        eff_gold_val=eff_gold_val,
        v_ps_delta=shop_ctx["v_ps_delta"],
        free_items=free_items,
        stamina_items=stamina_items,
        plan_final_shop_stats=shop_ctx["plan_final_shop_stats"],
        plan_shop_investments=shop_ctx["plan_shop_investments"],
        plan_shop_potions=shop_ctx["plan_shop_potions"],
        plan_shop_inv_and_pot=shop_ctx["plan_shop_inv_and_pot"],
        scored_gashapon=cand_ctx["scored_gashapon"],
        afford_gashas=cand_ctx["afford_gashas"],
        best_gasha=cand_ctx["best_gasha"],
        scored_minigame=cand_ctx["scored_minigame"],
        afford_mgs=cand_ctx["afford_mgs"],
        best_mg=cand_ctx["best_mg"],
        mg_prefix=cand_ctx["mg_prefix"],
        gasha_disc_active=cand_ctx["gasha_disc_active"],
        mg_disc_active=cand_ctx["mg_disc_active"],
        mg_spec_active=cand_ctx["mg_spec_active"],
        out_spec_active=cand_ctx["out_spec_active"],
        gasha_disc_tag=cand_ctx["gasha_disc_tag"],
        mg_disc_tag=cand_ctx["mg_disc_tag"],
        sun_spec_mg=cand_ctx.get("sun_spec_mg"),
        work_light=cand_ctx["work_light"],
        work_heavy=cand_ctx["work_heavy"],
        wl_urgent=cand_ctx["wl_urgent"],
        wh_urgent=cand_ctx["wh_urgent"],
        wl_mates=cand_ctx["wl_mates"],
        wh_mates=cand_ctx["wh_mates"],
        out_mates=cand_ctx["out_mates"],
        rest_mates=cand_ctx["rest_mates"],
        mate_stat_10_ev=cand_ctx["mate_stat_10_ev"],
        wl_today_gold=cand_ctx["wl_today_gold"],
        wh_today_gold=cand_ctx["wh_today_gold"],
        wl_ev_direct=cand_ctx["wl_ev_direct"],
        calc_wh_dir_ev=cand_ctx["_calc_wh_dir_ev"],
        wh_ev_direct=cand_ctx["wh_ev_direct"],
        wl_short=cand_ctx["wl_short"],
        wh_short=cand_ctx["wh_short"],
        sun_wl_keep_gold=cand_ctx["sun_wl_keep_gold"],
        sun_wh_keep_gold=cand_ctx["sun_wh_keep_gold"],
        sun_wl_keep_short=cand_ctx["sun_wl_keep_short"],
        sun_wh_keep_short=cand_ctx["sun_wh_keep_short"],
        sun_wl_keep_ev=cand_ctx["sun_wl_keep_ev"],
        sun_wl_after_work_gold=cand_ctx["sun_wl_after_work_gold"],
        sun_wh_after_work_gold=sun_wh_after_work_gold,
        sun_wh_after_work_short=sun_wh_after_work_short,
        has_work_penalty_447=bool(cand_ctx.get("has_work_penalty_447")),
        exp_r_dp=exp_r_dp,
        gold_task_sun_wh_active=gold_task_sun_wh_active,
        store_persists_after_sun=cand_ctx["store_persists_after_sun"],
        rest_short=cand_ctx["rest_short"],
        is_bliz_dp=is_bliz_dp,
        park_big_rest_ps=park_big_rest_ps,
        park_light_rest_ps=park_light_rest_ps,
        out_gold_gain=int(cand_ctx.get("out_gold_gain", 0) or 0),
        out_base_stat_ev=cand_ctx["out_base_stat_ev"],
        out_short=cand_ctx["out_short"],
        sun_out_no_mate_short=cand_ctx["sun_out_no_mate_short"],
        sun_rest_no_mate_short=sun_rest_no_mate_short,
        is_bliz_ch7_w6_dp=is_bliz_ch7_w6_dp,
        rest_check_ps=cand_ctx["rest_check_ps"],
        rest_mate_bond_ev=cand_ctx["rest_mate_bond_ev"],
        weekend_rest_opp_pen=cand_ctx["weekend_rest_opp_pen"],
        build_sunday_pivot_ctx=cand_ctx["_build_sunday_pivot_ctx"],
        gasha_profile=cand_ctx.get("gasha_profile") or {},
        active_regen_tonight=active_regen_tonight,
        base_regen_ps_bonus=base_regen_ps_bonus,
        rem_regen_after_tonight=rem_regen_after_tonight,
        arch_key_dp=arch_key_dp,
        allow_regular_sun_mg=allow_regular_sun_mg,
        is_normal_saturday_dp=is_normal_saturday_dp,
        arashi_prof_resc=arashi_prof_resc,
        arashi_slot_active_resc=arashi_slot_active_resc,
        shelf_by_id_dp=shelf_by_id_dp,
        is_sat_defer_arashi_slot=is_sat_defer_arashi_slot,
        sat_dppa_dp=sat_dppa_dp,
        has_free_stamina_pot_wk=has_free_stamina_pot_wk,
        lineup_ps_bonus_thresholds=get_lineup_ps_bonus_thresholds(state),
        plan_steps=plan_steps,
    )

# =============================================================================
# 阶段 A：前置估值、岚山补货槽与饮药救援辅助层
# =============================================================================

def _to_net_ev(dp: _WeekendDpCtx, raw_ev: float) -> float:
    return round(float(raw_ev) - dp.net_ev_baseline, 1)

def _eval_regular_sun_mg_total(
    dp: _WeekendDpCtx,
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
    state = dp.state
    strategy = dp.strategy
    cand_ctx = dp.cand_ctx
    ps_cap = dp.ps_cap
    week_no = dp.week_no
    keep_gold_ev = dp.keep_gold_ev
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    _sun_mg_pool_cache = dp.sun_mg_pool_cache
    _sun_mg_tot_cache = dp.sun_mg_tot_cache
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
            if dp.state_after_sat_mg is None:
                cur_cnt = state.get("minigame_play_cnt")
                base_cnt = max(0, int(cur_cnt)) if cur_cnt is not None else max(0, week_no - 1)
                dp.state_after_sat_mg = {**state, "minigame_play_cnt": base_cnt + 1}
            st_mg_use = dp.state_after_sat_mg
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
        inv_m, pot_m, ord_m = plan_shop_inv_and_pot(
            ps_start,
            rem_after,
            base_w_gain=base_w_gain,
            cap_override=cap_eff,
            regen_ps_bonus=regen_ps_bonus,
            exclude_item_counts=exclude_item_counts,
            note_egg_bought=note_egg_bought,
            extra_ev_fn=(
                (lambda inv_c, _pot_c, _ep: sat_ev_recalc_fn(base_w_gain + inv_c["w_gain"]) - sat_ev_base)
                if sat_ev_recalc_fn
                else None
            ),
        )
        tot_w_m = base_w_gain + inv_m["w_gain"]
        fin_g_m = max(0, rem_after - inv_m["cost"] - pot_m["cost"])
        fin_ps_m = min(cap_eff, int(pot_m["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
        sat_delta = (sat_ev_recalc_fn(tot_w_m) - sat_ev_base) if sat_ev_recalc_fn else 0.0
        t_ev = (
            sat_delta
            + inv_m["ev"]
            + pot_m["ev"]
            + keep_gold_ev(fin_g_m, note_egg_bought=note_egg_bought, end_ps=fin_ps_m)
        )
        sh_parts = [x for x in ((pot_m["str"], inv_m["str"]) if ord_m == "pot_first" else (inv_m["str"], pot_m["str"])) if x]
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

def _item_consumes_arashi_slot_dp(dp: _WeekendDpCtx, st_it: dict) -> bool:
    if not dp.arashi_slot_active_resc:
        return False
    iid_d = int(st_it.get("id", 0) or 0)
    shelf_d = dp.shelf_by_id_dp.get(iid_d) or {"id": iid_d, "price": int(st_it.get("price", 0) or 0), "num": 1}
    return bool(can_item_consume_arashiyama_slot(shelf_d, dp.state, profile=dp.arashi_prof_resc))

def _calc_sat_pre_drink_slot_opp(dp: _WeekendDpCtx, pre_items: list[dict], *, extra_budget_adj: float = 0.0) -> float:
    """常规周六前置买药（重打工/加训）在周日清属性货之前触发，扣除真实岚山补货槽机会成本。"""
    state = dp.state
    strategy = dp.strategy
    _is_sat_defer_arashi_slot = dp.is_sat_defer_arashi_slot
    _shelf_by_id_dp = dp.shelf_by_id_dp
    arashi_prof_resc = dp.arashi_prof_resc
    _sat_slot_opp_cache = dp.sat_slot_opp_cache
    _sat_dppa_dp = dp.sat_dppa_dp
    if not _is_sat_defer_arashi_slot or not pre_items:
        return 0.0
    occ_items_d: list[dict] = []
    for pi in pre_items:
        iid_p = int(pi.get("id", 0) or 0)
        if iid_p <= 0:
            continue
        shelf_p = _shelf_by_id_dp.get(iid_p) or {"id": iid_p, "price": int(pi.get("price", 0) or 0), "num": 1}
        if not can_item_consume_arashiyama_slot(shelf_p, state, profile=arashi_prof_resc):
            continue
        p_p = int(pi.get("price", shelf_p.get("price", 0)) or 0)
        q_p = max(1, int(pi.get("count", pi.get("qty", 1)) or 1))
        occ_items_d.append({"id": iid_p, "qty": q_p, "price": p_p})
    if not occ_items_d:
        return 0.0
    ck = (
        tuple(sorted((x["id"], x["qty"], x["price"]) for x in occ_items_d)),
        int(round(extra_budget_adj)),
    )
    cached_s = _sat_slot_opp_cache.get(ck)
    if cached_s is not None:
        return cached_s
    val_s = calc_arashiyama_slot_opp_cost(
        state,
        state.get("store_items") or [],
        occ_items_d,
        strategy=strategy,
        expected_dppa=_sat_dppa_dp,
        extra_budget_adj=extra_budget_adj,
    )
    _sat_slot_opp_cache[ck] = val_s
    return val_s


def _calc_w1_sun_pre_drink_slot_opp(dp: _WeekendDpCtx, pre_items: list[dict], *, extra_budget_adj: float = 0.0) -> float:
    """雪原 W1 周末（R06/R07，待涨 PPA 且商店跨周不刷新）前置买占槽稳药时，扣除与 weekend_shop 同源的岚山补货槽机会成本。"""
    if not dp.arashi_slot_active_resc or not pre_items:
        return 0.0
    if not (dp.is_bliz_dp and dp.exp_r_dp in (6, 7) and has_pending_blizzard_shop_ppa_growth(dp.state)):
        return 0.0
    occ_items_d: list[dict] = []
    for pi in pre_items:
        iid_p = int(pi.get("id", 0) or 0)
        if iid_p <= 0:
            continue
        shelf_p = dp.shelf_by_id_dp.get(iid_p) or {"id": iid_p, "price": int(pi.get("price", 0) or 0), "num": 1}
        if not can_item_consume_arashiyama_slot(shelf_p, dp.state, profile=dp.arashi_prof_resc):
            continue
        p_p = int(pi.get("price", shelf_p.get("price", 0)) or 0)
        q_p = max(1, int(pi.get("count", pi.get("qty", 1)) or 1))
        occ_items_d.append({"id": iid_p, "qty": q_p, "price": p_p})
    if not occ_items_d:
        return 0.0
    ck = (
        "w1_sun",
        tuple(sorted((x["id"], x["qty"], x["price"]) for x in occ_items_d)),
        int(round(extra_budget_adj)),
    )
    cached_s = dp.sat_slot_opp_cache.get(ck)
    if cached_s is not None:
        return cached_s
    dppa_w1 = dp.sat_dppa_dp if dp.sat_dppa_dp is not None else calc_blizzard_cycle_expected_dppa(dp.state)
    val_s = calc_arashiyama_slot_opp_cost(
        dp.state,
        dp.state.get("store_items") or [],
        occ_items_d,
        strategy=dp.strategy,
        expected_dppa=dppa_w1,
        extra_budget_adj=extra_budget_adj,
    )
    dp.sat_slot_opp_cache[ck] = val_s
    return val_s


def _find_cheapest_safe_rescue_potions(
    dp: _WeekendDpCtx,
    start_p_in: int,
    need_ps_min: int,
    budget_g: int,
    reason_prefix: str = "加训低体防炸",
    *,
    exclude_arashi_slot: bool = False,
    exclude_item_counts: Optional[dict[int, int]] = None,
) -> Optional[dict]:
    """寻找成本最低的稳药组合（1~2 瓶，严禁 50% 赌狗药）将体力拉至 >= need_ps_min；同价优先不占岚山补货槽且单瓶回体更高者。"""
    stamina_items = dp.stamina_items
    if start_p_in >= need_ps_min or budget_g < 0:
        return None
    safe_units = []
    excl_map = exclude_item_counts or {}
    for st_it in stamina_items:
        if st_it.get("is_gamble") or int(st_it.get("ps", 0)) <= 0 or int(st_it.get("price", 0)) > budget_g:
            continue
        if exclude_arashi_slot and _item_consumes_arashi_slot_dp(dp, st_it):
            continue
        avail_num = int(st_it.get("num", 0)) - int(excl_map.get(st_it.get("id", 0), 0) or 0)
        for _ in range(max(0, avail_num)):
            safe_units.append(st_it)
    if not safe_units:
        return None
    best_combo = None
    n_u = len(safe_units)
    for i_u in range(n_u):
        u1 = safe_units[i_u]
        c1 = int(u1["price"])
        p1 = int(u1["ps"])
        r1 = 1 if _item_consumes_arashi_slot_dp(dp, u1) else 0
        if c1 <= budget_g and start_p_in + p1 >= need_ps_min:
            cand = (c1, r1, -p1, -float(u1.get("stat_ev", 0.0) or 0.0), [u1])
            if best_combo is None or cand[:4] < best_combo[:4]:
                best_combo = cand
        for j_u in range(i_u + 1, n_u):
            u2 = safe_units[j_u]
            c2 = c1 + int(u2["price"])
            p2 = p1 + int(u2["ps"])
            r2 = r1 + (1 if _item_consumes_arashi_slot_dp(dp, u2) else 0)
            if c2 <= budget_g and start_p_in + p2 >= need_ps_min:
                s2 = float(u1.get("stat_ev", 0.0) or 0.0) + float(u2.get("stat_ev", 0.0) or 0.0)
                cand = (c2, r2, -p2, -s2, [u1, u2])
                if best_combo is None or cand[:4] < best_combo[:4]:
                    best_combo = cand
    if best_combo is None:
        return None
    picked_u = best_combo[4]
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
            "price": int(u_meta.get("price", 0) or 0),
            "reason": f"{reason_prefix}({u_meta['name']})",
        })
    return {
        "cost": int(best_combo[0]),
        "ps_gain": int(-best_combo[2]),
        "stat_ev": float(-best_combo[3]),
        "str": "+".join(names_u),
        "counts": cnt_map,
        "items": items_u,
    }


def eval_sunday_gamble_work_option(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    wh_ps_floor: int,
    wh_post_delta_eff: int,
    wh_bench_sfx: str,
    *,
    base_wl_ev: float,
    base_wl_buys: list[dict],
) -> Optional[dict]:
    """
    周日「先赌怪味饮料+ → 中则重打工 / 未中退轻打工」动态期权求解器（含 1041 岚山补货精确条件树与零槽清槽路径）：
    - 严守 40 体安全线（仅在 ps >= 40 且裸重打工后体力 < wh_ps_floor 时触发，绝不用 50% 赌狗药放行低体 <40 重打工）；
    - 路径 A（零槽损优先）：带 1041 且货架正净 EV 属性书可先清满剩余岚山槽时，评估「先清满槽→零占槽赌饮料→中重/未中轻」；
    - 路径 B（条件边际追补货连赌）：对货架赌狗精力药从末瓶向前做精确反向归纳，每瓶仅在边际翻盘净值 > 现金+条件槽损时追买，
      特别地单品满 per_item_cap 后的末瓶自动按 0 新增槽损计价；
    - W1 跨周一不刷店 Apples-to-Apples 校准：若基准轻打工未在周日喝掉该赌狗药，扣减将其保留至 W2 零槽饮用的机会成本。
    """
    if (
        dp.is_weekday_outing
        or dp.is_final_single_weekend
        or dp.is_bliz_ch7_w6_dp
        or fctx.final_store_persists_r49
        or dp.next_week_trains <= 0
        or dp.wh_urgent
        or dp.arch_key_dp not in ("gacha", "store")
    ):
        return None

    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    if ps < 40 or wh_ps_floor <= 0:
        return None

    active_regen_tonight = dp.active_regen_tonight
    base_regen_ps_bonus = dp.base_regen_ps_bonus
    rem_regen_after_tonight = dp.rem_regen_after_tonight
    ps_after_wh_raw = (
        min(ps_cap, max(0, ps - 25) + active_regen_tonight)
        if active_regen_tonight > 0
        else max(0, ps - 25)
    )
    fin_ps_wh_raw = min(ps_cap, ps_after_wh_raw + rem_regen_after_tonight)
    if fin_ps_wh_raw >= wh_ps_floor:
        return None

    gamble_cands: list[dict] = []
    for st_it in dp.stamina_items:
        if not st_it.get("is_gamble"):
            continue
        cnt_g = int(st_it.get("num", 0) or 0)
        price_g = int(st_it.get("price", 0) or 0)
        max_ps_g = int(st_it.get("max_ps", 0) or 0)
        if cnt_g <= 0 or price_g > gold or max_ps_g <= 0:
            continue
        ps_hit_g = min(ps_cap, ps + max_ps_g)
        after_wh_hit_g = (
            min(ps_cap, max(0, ps_hit_g - 25) + active_regen_tonight)
            if active_regen_tonight > 0
            else max(0, ps_hit_g - 25)
        )
        fin_ps_hit_g = min(ps_cap, after_wh_hit_g + rem_regen_after_tonight)
        if fin_ps_hit_g >= wh_ps_floor:
            gamble_cands.append(st_it)

    if not gamble_cands:
        return None

    state = dp.state
    strategy = dp.strategy
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    wl_today_gold = dp.wl_today_gold
    wh_today_gold = dp.wh_today_gold
    wl_ev_direct = dp.wl_ev_direct
    _calc_wh_dir_ev = dp.calc_wh_dir_ev
    wh_mates = dp.wh_mates
    store_persists_after_sun = dp.store_persists_after_sun
    arashi_prof = dp.arashi_prof_resc
    store_items = state.get("store_items") or []
    wl_bought_ids = {int(x.get("id", 0) or 0) for x in (base_wl_buys or []) if isinstance(x, dict)}

    best_opt: Optional[dict] = None

    for st_it in gamble_cands:
        gamble_id = int(st_it["id"])
        g_name = str(st_it.get("name") or "怪味饮料")
        price = int(st_it["price"])
        init_stock = max(1, int(st_it["num"]))
        max_ps = int(st_it["max_ps"])
        stat_ev_g = float(st_it.get("stat_ev", 0.0) or 0.0)
        ps_hit = min(ps_cap, ps + max_ps)
        after_wh_hit = (
            min(ps_cap, max(0, ps_hit - 25) + active_regen_tonight)
            if active_regen_tonight > 0
            else max(0, ps_hit - 25)
        )
        excl_self = {gamble_id: 99}

        hit_cache: dict[int, float] = {}
        miss_cache: dict[int, float] = {}

        def _eval_hit_state(g_rem: int) -> float:
            g_k = max(0, int(g_rem))
            cv = hit_cache.get(g_k)
            if cv is not None:
                return cv
            inv_h, pot_h, _ = plan_shop_inv_and_pot(
                ps_hit,
                g_k,
                post_ps_delta=wh_post_delta_eff,
                allow_gamble=False,
                regen_ps_bonus=rem_regen_after_tonight,
                extra_gold_after=wh_today_gold,
                exclude_item_counts=excl_self,
                extra_ev_fn=lambda inv_c, _pot_c, _ep: (
                    v_ps_delta(ps, ps_hit, extra_w_gain=inv_c["w_gain"])
                    + _calc_wh_dir_ev(wh_mates, False, extra_w_gain=inv_c["w_gain"], start_ps=ps_hit)
                ),
            )
            w_h = inv_h["w_gain"]
            fin_p_h = (
                min(ps_cap, int(pot_h["final_ps"]) + rem_regen_after_tonight)
                if rem_regen_after_tonight > 0
                else int(pot_h["final_ps"])
            )
            left_h = max(0, g_k - inv_h["cost"] - pot_h["cost"]) + wh_today_gold
            best_h = (
                inv_h["ev"]
                + v_ps_delta(ps, ps_hit, extra_w_gain=w_h)
                + _calc_wh_dir_ev(wh_mates, False, extra_w_gain=w_h, start_ps=ps_hit)
                + pot_h["ev"]
                + keep_gold_ev(left_h, end_ps=fin_p_h)
            )
            if store_persists_after_sun:
                bud_hp = g_k + wh_today_gold
                inv_hp, pot_hp, _ = plan_shop_inv_and_pot(
                    after_wh_hit,
                    bud_hp,
                    allow_gamble=False,
                    regen_ps_bonus=rem_regen_after_tonight,
                    exclude_item_counts=excl_self,
                    extra_ev_fn=lambda inv_c, _pot_c, _ep: (
                        v_ps_delta(ps, ps_hit, extra_w_gain=inv_c["w_gain"])
                        + _calc_wh_dir_ev(wh_mates, False, extra_w_gain=inv_c["w_gain"], start_ps=ps_hit)
                    ),
                )
                w_hp = inv_hp["w_gain"]
                fin_p_hp = (
                    min(ps_cap, int(pot_hp["final_ps"]) + rem_regen_after_tonight)
                    if rem_regen_after_tonight > 0
                    else int(pot_hp["final_ps"])
                )
                left_hp = max(0, bud_hp - inv_hp["cost"] - pot_hp["cost"])
                ev_hp = (
                    inv_hp["ev"]
                    + v_ps_delta(ps, ps_hit, extra_w_gain=w_hp)
                    + _calc_wh_dir_ev(wh_mates, False, extra_w_gain=w_hp, start_ps=ps_hit)
                    + pot_hp["ev"]
                    + keep_gold_ev(left_hp, end_ps=fin_p_hp)
                )
                if ev_hp > best_h:
                    best_h = ev_hp
            hit_cache[g_k] = best_h
            return best_h

        def _eval_miss_state(g_rem: int) -> float:
            g_k = max(0, int(g_rem))
            cv = miss_cache.get(g_k)
            if cv is not None:
                return cv
            inv_m, pot_m, _ = plan_shop_inv_and_pot(
                ps,
                g_k,
                allow_gamble=False,
                regen_ps_bonus=base_regen_ps_bonus,
                extra_gold_after=wl_today_gold,
                exclude_item_counts=excl_self,
            )
            fin_p_m = min(ps_cap, int(pot_m["final_ps"]) + base_regen_ps_bonus)
            left_m = max(0, g_k - inv_m["cost"] - pot_m["cost"]) + wl_today_gold
            best_m = inv_m["ev"] + wl_ev_direct + pot_m["ev"] + keep_gold_ev(left_m, end_ps=fin_p_m)
            if store_persists_after_sun:
                bud_mp = g_k + wl_today_gold
                inv_mp, pot_mp, _ = plan_shop_inv_and_pot(
                    ps,
                    bud_mp,
                    allow_gamble=False,
                    regen_ps_bonus=base_regen_ps_bonus,
                    exclude_item_counts=excl_self,
                )
                fin_p_mp = min(ps_cap, int(pot_mp["final_ps"]) + base_regen_ps_bonus)
                left_mp = max(0, bud_mp - inv_mp["cost"] - pot_mp["cost"])
                ev_mp = inv_mp["ev"] + wl_ev_direct + pot_mp["ev"] + keep_gold_ev(left_mp, end_ps=fin_p_mp)
                if ev_mp > best_m:
                    best_m = ev_mp
            miss_cache[g_k] = best_m
            return best_m

        # W1 跨周一不刷店 Apples-to-Apples 留药校准：轻打工把货架原瓶留到 W2 零占槽饮用的净价值
        w1_keep_drink_ev = 0.0
        if store_persists_after_sun and gamble_id not in wl_bought_ids:
            g_w_end = gold + wl_today_gold
            gold_cost_w2 = max(
                0.0,
                keep_gold_ev(g_w_end, end_ps=ps) - keep_gold_ev(max(0, g_w_end - price), end_ps=ps),
            )
            ps_ref_w2 = min(ps, max(40, ps_cap - max_ps))
            w1_keep_drink_ev = max(
                0.0,
                0.5 * v_ps_delta(ps_ref_w2, min(ps_cap, ps_ref_w2 + max_ps)) + stat_ev_g - gold_cost_w2,
            )

        consumes_slot = _item_consumes_arashi_slot_dp(dp, st_it)
        rem_total = int(arashi_prof.get("rem_total", 0) or 0) if consumes_slot else 0
        per_cap = int(arashi_prof.get("per_item_cap", 2) or 2) if consumes_slot else 0
        cur_r = int((arashi_prof.get("restock_tbl") or {}).get(gamble_id, 0) or 0) if consumes_slot else 0
        first_guar = bool(arashi_prof.get("first_guaranteed", False)) if consumes_slot else False
        base_p = float(arashi_prof.get("base_prob", 0.75) or 0.75) if consumes_slot else 0.0
        max_burns = min(rem_total, max(0, per_cap - cur_r)) if consumes_slot else 0

        if consumes_slot and max_burns > 0:
            is_w1_ppa_defer = bool(
                dp.is_bliz_dp and store_persists_after_sun and has_pending_blizzard_shop_ppa_growth(state)
            )
            dppa_b = (
                (dp.sat_dppa_dp if dp.sat_dppa_dp is not None else calc_blizzard_cycle_expected_dppa(state))
                if is_w1_ppa_defer
                else {}
            )
            burn_losses = calc_arashiyama_exact_burn_losses(
                state,
                store_items,
                max_burns,
                strategy=strategy,
                expected_dppa=dppa_b,
                exclude_ids={gamble_id},
                occ_price_total=price,
            )
        else:
            burn_losses = [0.0] * (max_burns + 1)

        # ---- 路径 B：直接先赌怪味饮料+，未中按条件边际逐瓶追岚山补货连赌（精确反向归纳） ----
        max_steps_b = min(init_stock + max_burns, (gold // price) if price > 0 else (init_stock + max_burns))
        memo_b: dict[tuple[int, int, int, int], tuple[float, bool, float, float, int]] = {}

        def _solve_b(k_bought: int, shelf_rem: int, r_done: int, b_done: int) -> tuple[float, bool, float, float, int]:
            st_key = (k_bought, shelf_rem, r_done, b_done)
            cv = memo_b.get(st_key)
            if cv is not None:
                return cv
            g_now = gold - k_bought * price
            stop_ev = _eval_miss_state(g_now) - burn_losses[b_done]
            stop_res = (stop_ev, False, 0.0, float(b_done), k_bought)
            if shelf_rem <= 0 or g_now < price or k_bought >= max_steps_b:
                memo_b[st_key] = stop_res
                return stop_res

            g_next = g_now - price
            r_abs = cur_r + r_done
            p_trig = (
                (1.0 if (r_abs == 0 and first_guar) else base_p)
                if (consumes_slot and r_abs < per_cap and b_done < rem_total)
                else 0.0
            )
            ev_hit_next = _eval_hit_state(g_next)
            if p_trig > 0.0:
                hit_ev = p_trig * (ev_hit_next - burn_losses[b_done + 1]) + (1.0 - p_trig) * (ev_hit_next - burn_losses[b_done])
                hit_burns = p_trig * float(b_done + 1) + (1.0 - p_trig) * float(b_done)
            else:
                hit_ev = ev_hit_next - burn_losses[b_done]
                hit_burns = float(b_done)

            miss_ev = 0.0
            miss_hp = 0.0
            miss_burns = 0.0
            miss_max_b = k_bought + 1
            if p_trig > 0.0:
                m_rst = _solve_b(k_bought + 1, shelf_rem, r_done + 1, b_done + 1)
                miss_ev += p_trig * m_rst[0]
                miss_hp += p_trig * m_rst[2]
                miss_burns += p_trig * m_rst[3]
                if m_rst[4] > miss_max_b:
                    miss_max_b = m_rst[4]
            if p_trig < 1.0:
                m_no = _solve_b(k_bought + 1, shelf_rem - 1, r_done, b_done)
                miss_ev += (1.0 - p_trig) * m_no[0]
                miss_hp += (1.0 - p_trig) * m_no[2]
                miss_burns += (1.0 - p_trig) * m_no[3]
                if m_no[4] > miss_max_b:
                    miss_max_b = m_no[4]

            drink_ev = 0.5 * hit_ev + 0.5 * miss_ev + stat_ev_g
            drink_hp = 0.5 + 0.5 * miss_hp
            drink_burns = 0.5 * hit_burns + 0.5 * miss_burns
            drink_res = (drink_ev, True, drink_hp, drink_burns, miss_max_b)

            if k_bought == 0:
                eff_drink_ev = drink_ev - w1_keep_drink_ev
                chosen = (eff_drink_ev, True, drink_hp, drink_burns, miss_max_b) if eff_drink_ev > stop_ev + 0.5 else stop_res
            else:
                chosen = drink_res if drink_ev > stop_ev + 0.1 else stop_res
            memo_b[st_key] = chosen
            return chosen

        res_b = _solve_b(0, init_stock, 0, 0)
        cand_variants: list[dict] = []
        if res_b[1]:
            ev_b = round(res_b[0], 1)
            max_b_bottles = max(1, int(res_b[4]))
            hit_p_b = float(res_b[2])
            exp_burns_b = float(res_b[3])
            hit_pct_b = int(round(hit_p_b * 100.0))
            if max_b_bottles > 1 and consumes_slot:
                compact_b = f"🛒先赌{g_name}(追补≤{max_b_bottles}·{hit_pct_b}%)｜中➔重打工/未中➔轻打工{wh_bench_sfx}"
                reason_b = f"先赌重打工(中停➔重/未中补货续赌≤{max_b_bottles})"
            else:
                compact_b = f"🛒先赌{g_name}({hit_pct_b}%)｜中➔重打工/未中➔轻打工{wh_bench_sfx}"
                reason_b = "先赌重打工(中➔重打工/未中➔轻打工)"
            buys_b = [{
                "id": gamble_id,
                "count": 1,
                "cat": "stamina",
                "price": price,
                "is_gamble": True,
                "gamble_work_option": True,
                "gamble_work_option_first": True,
                "max_gamble_bottles": max_b_bottles,
                "reason": reason_b,
            }]
            cand_variants.append({
                "act": (8, 20),
                "total_ev": ev_b,
                "compact": compact_b,
                "shop_buys": buys_b,
                "is_gamble_option": True,
                "gamble_work_meta": {
                    "item_id": gamble_id,
                    "item_name": g_name,
                    "hit_act": (8, 20),
                    "miss_act": (8, 19),
                    "max_gamble_bottles": max_b_bottles,
                    "hit_prob": round(hit_p_b, 4),
                    "exp_burns": round(exp_burns_b, 2),
                    "clear_arashi_slots_first": False,
                    "arashi_rem_slots": rem_total,
                    "w1_keep_drink_ev": round(w1_keep_drink_ev, 2),
                    "path_mode": "gamble_restock_chain" if (max_b_bottles > 1 and consumes_slot) else "gamble_single",
                },
            })

        # ---- 路径 A：带 1041 且货架可先清满剩余岚山槽 → 零槽损赌怪味饮料+ → 中重 / 未中轻 ----
        if consumes_slot and rem_total > 0 and dp.is_bliz_dp:
            is_w1_early = bool(store_persists_after_sun and has_pending_blizzard_shop_ppa_growth(state))
            if is_w1_early:
                drain_res = eval_arashiyama_midweek_early_drain(
                    state,
                    store_items,
                    price,
                    strategy=strategy,
                    expected_dppa=(dp.sat_dppa_dp if dp.sat_dppa_dp is not None else calc_blizzard_cycle_expected_dppa(state)),
                    exclude_item_ids={gamble_id},
                    allow_w1_weekend=True,
                )
            elif not store_persists_after_sun:
                drain_res = eval_arashiyama_midweek_early_drain(
                    state,
                    store_items,
                    price,
                    strategy=strategy,
                    expected_dppa={},
                    exclude_item_ids={gamble_id},
                    allow_sunday_clearance=True,
                )
            else:
                drain_res = {"feasible": False}

            if drain_res.get("feasible") and drain_res.get("drain_item_ids"):
                # 零槽损下赌货架现有 init_stock 瓶（无补货，不烧任何槽）
                max_steps_a = min(init_stock, (gold // price) if price > 0 else init_stock)
                memo_a: dict[int, tuple[float, bool, float, int]] = {}

                def _solve_a(k_b: int) -> tuple[float, bool, float, int]:
                    if k_b in memo_a:
                        return memo_a[k_b]
                    g_now_a = gold - k_b * price
                    stop_a = (_eval_miss_state(g_now_a), False, 0.0, k_b)
                    if k_b >= max_steps_a or g_now_a < price:
                        memo_a[k_b] = stop_a
                        return stop_a
                    nxt_a = _solve_a(k_b + 1)
                    d_ev_a = 0.5 * _eval_hit_state(g_now_a - price) + 0.5 * nxt_a[0] + stat_ev_g
                    d_hp_a = 0.5 + 0.5 * nxt_a[2]
                    d_max_a = max(k_b + 1, nxt_a[3])
                    chosen_a = (d_ev_a, True, d_hp_a, d_max_a) if d_ev_a > stop_a[0] + 0.1 else stop_a
                    memo_a[k_b] = chosen_a
                    return chosen_a

                res_a = _solve_a(0)
                if res_a[1]:
                    early_cost = float(drain_res.get("early_clear_cost", 0.0) or 0.0)
                    ev_a_raw = res_a[0] - early_cost - w1_keep_drink_ev
                    if ev_a_raw > base_wl_ev + 0.5:
                        ev_a = round(ev_a_raw, 1)
                        hit_p_a = float(res_a[2])
                        hit_pct_a = int(round(hit_p_a * 100.0))
                        max_a_bottles = max(1, int(res_a[3]))
                        drain_buys: list[dict] = []
                        for d_iid in drain_res["drain_item_ids"]:
                            sit_d = dp.shelf_by_id_dp.get(int(d_iid))
                            if not sit_d:
                                continue
                            meta_d = get_store_item_meta(int(d_iid), state) or {}
                            drain_buys.append({
                                "id": int(d_iid),
                                "count": max(1, int(sit_d.get("num", 1) or 1)),
                                "cat": str(meta_d.get("cat") or "stat"),
                                "price": max(0, int(sit_d.get("price", 0) or 0)),
                                "arashi_early_drain": True,
                                "arashiyama_restock_prio": True,
                                "reason": f"先清{rem_total}岚山槽免占槽",
                            })
                        drain_buys.append({
                            "id": gamble_id,
                            "count": 1,
                            "cat": "stamina",
                            "price": price,
                            "is_gamble": True,
                            "gamble_work_option": True,
                            "after_arashi_drain": True,
                            "max_gamble_bottles": max_a_bottles,
                            "reason": "清槽后零槽赌重打工(中➔重/未中➔轻)",
                        })
                        compact_a = f"🛒先清{rem_total}岚山槽→零槽赌{g_name}({hit_pct_a}%)｜中➔重打工/未中➔轻打工{wh_bench_sfx}"
                        cand_variants.append({
                            "act": (8, 20),
                            "total_ev": ev_a,
                            "compact": compact_a,
                            "shop_buys": drain_buys,
                            "is_gamble_option": True,
                            "gamble_work_meta": {
                                "item_id": gamble_id,
                                "item_name": g_name,
                                "hit_act": (8, 20),
                                "miss_act": (8, 19),
                                "max_gamble_bottles": max_a_bottles,
                                "hit_prob": round(hit_p_a, 4),
                                "exp_burns": 0.0,
                                "clear_arashi_slots_first": True,
                                "arashi_rem_slots": rem_total,
                                "early_clear_cost": round(early_cost, 2),
                                "w1_keep_drink_ev": round(w1_keep_drink_ev, 2),
                                "path_mode": "drain_then_gamble",
                            },
                        })

        for cv in cand_variants:
            if best_opt is None or cv["total_ev"] > best_opt["total_ev"] + 0.05:
                best_opt = cv

    return best_opt

def _get_lifted_train_non_ps(dp: _WeekendDpCtx, t_item_in: dict, ps_before_train: int) -> float:
    """
    精确返回先喝稳药将训前精力抬至 ps_before_train 后的训练非体力 EV（non_ps_score）：
    - 自动同步结算低体失败率清零（>=50 体）以及望月透/克拉丽丝精力阈值被动激活后的真实合训倍率；
    - 惰性缓存按跨越的最高精力阈值复用 score_training_turn 真值，单局零额外开销且与平日公式 100% 同源。
    """
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    lineup_ps_bonus_thresholds = dp.lineup_ps_bonus_thresholds
    _lifted_sat_train_cache = dp.lifted_sat_train_cache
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
    dp: _WeekendDpCtx,
    start_p_in: int,
    targets: list[tuple[int, str]],
    budget_g: int,
) -> list[dict]:
    """
    为周末加训收集所有有意义的「先喝稳药再加训」去重候选组合（严禁 50% 赌狗药）：
    - 对每个待跨越阈值（50 体防炸 / 望月或克拉丽丝精力线）既纳入最便宜 1~2 瓶组合，
      也纳入所有能单瓶跨线的稳药（如周日本就会喝的酸奶），确保双步 DP 不会为省小钱反买两瓶药。
    """
    stamina_items = dp.stamina_items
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
        cheapest = _find_cheapest_safe_rescue_potions(dp, start_p_in, need_th, budget_g, reason_prefix=reason_pfx)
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
                                "price": int(st_it.get("price", 0) or 0),
                                "reason": f"{reason_pfx}({st_it['name']})",
                            }
                        ],
                    },
                    need_th,
                )

    return [pair[1] for pair in dedup.values()]

# =============================================================================
# 阶段 B：羽濑川/春澄连抽扭蛋双分支（旧池盲估止损 / 实池精算择优）
# =============================================================================

def _solve_gasha_continue_stale(dp: _WeekendDpCtx) -> dict:
    """连抽锁池态：输出剩余金币底仓止损线与蓝/紫/金/彩四档实时净 EV 参考标尺。"""
    state = dp.state
    strategy = dp.strategy
    ctx = dp.ctx
    gold = dp.gold
    wk_day = dp.wk_day
    week_no = dp.week_no
    is_final_single_weekend = dp.is_final_single_weekend
    is_weekday_outing = dp.is_weekday_outing
    gasha_select_cnt = dp.gasha_select_cnt
    keep_gold_ev = dp.keep_gold_ev
    base_keep_gold_ev = dp.base_keep_gold_ev
    gasha_disc_active = dp.gasha_disc_active
    gasha_profile = dp.gasha_profile
    arch_key_dp = dp.arch_key_dp
    plan_steps = dp.plan_steps
    continue_tier_guides = dp.continue_tier_guides
    # 实机铁证（Issue #26）：羽濑川/春澄连抽触发时客户端保持 LockData 锁不打印新 team_building_list 明文。
    # 此时绝不能拿上一颗的旧池误导玩家，改为实时输出「剩余金币底仓止损线 + 蓝/紫/金/彩四档实时净 EV 参考标尺」。
    cont_step = gasha_select_cnt + 1
    stop_ev = round(base_keep_gold_ev, 1)
    note_done_c = is_note_egg_exhausted(state)
    sat_allow_c = get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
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
    elif not has_next_week_note_egg_window(state, week_no, is_weekday_outing=False):
        reserve_82 = 0
    else:
        if is_bliz_c:
            if week_no in (3, 5):
                p_next_c = 0.0 if (has_nogami_in_lineup(state) and week_no == 5) else sat_allow_c
            elif has_nogami_in_lineup(state) and week_no == 4:
                p_next_c = 70.0
            else:
                p_next_c = 70.0 + sat_allow_c
        elif has_nogami_in_lineup(state) and week_no >= 4:
            p_next_c = 70.0
        else:
            p_next_c = sat_allow_c if week_no == 3 else (70.0 + sat_allow_c)
        reserve_82 = max(0, int(round(120.0 - p_next_c)))
    free_bud = max(0, gold - reserve_82)
    c_mult = float(gasha_profile.get("chain_stat_mult", gasha_profile.get("stat_mult", 1.0))) if arch_key_dp == "gacha" else (
        max(1.0, calc_nogami_weekday_gasha_mult(state) - 0.25) if is_weekday_outing else 1.0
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
            "net_total_ev": _to_net_ev(dp, best_ev),
            "compact": best_compact,
        }
    }
    recommended_shop_buys = []
    dp.gasha_continue_action = gasha_continue_action
    return {
        "headline": headline,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "best_act": best_act,
        "best_ev": best_ev,
        "best_compact": best_compact,
        "recommended_shop_buys": recommended_shop_buys,
    }

def _solve_gasha_continue_scored(dp: _WeekendDpCtx) -> dict:
    """连抽实池态：在当前 3 颗扭蛋与放弃退出留金之间按含续抽尾值总 EV 择优。"""
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    gasha_select_cnt = dp.gasha_select_cnt
    keep_gold_ev = dp.keep_gold_ev
    base_keep_gold_ev = dp.base_keep_gold_ev
    scored_gashapon = dp.scored_gashapon
    gasha_disc_active = dp.gasha_disc_active
    gasha_profile = dp.gasha_profile
    arch_key_dp = dp.arch_key_dp
    plan_steps = dp.plan_steps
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
                ch_ev_c, ch_cost_c = eval_gacha_chain_addon(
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
    headline = f"👑 连抽第{cont_step}颗(净EV:{_to_net_ev(dp, best_ev):+.0f})：{best_compact}"
    alt_compact = alt_c["compact"] if alt_c else ""
    alt_diff_ev = round(max(0.0, best_ev - alt_c["total_ev"]), 1) if alt_c else 0.0
    if alt_c:
        plan_steps.append(f"🥈 备选(净EV:{_to_net_ev(dp, alt_c['total_ev']):+.0f}, -{alt_diff_ev:.0f})：{alt_compact}")
    act_ev_map = {
        top_c["act"]: {
            "total_ev": best_ev,
            "net_total_ev": _to_net_ev(dp, best_ev),
            "compact": best_compact,
        }
    }
    if alt_c and alt_c["act"] not in act_ev_map:
        act_ev_map[alt_c["act"]] = {
            "total_ev": alt_c["total_ev"],
            "net_total_ev": _to_net_ev(dp, alt_c["total_ev"]),
            "compact": alt_compact,
        }
    recommended_shop_buys = []
    dp.gasha_continue_action = gasha_continue_action
    return {
        "headline": headline,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "best_act": best_act,
        "best_ev": best_ev,
        "best_compact": best_compact,
        "recommended_shop_buys": recommended_shop_buys,
    }

# =============================================================================
# 阶段 C：周六×周日双步动态规划引擎（路线族 A/C/B/D/E 与周六前置购店）
# =============================================================================

def _append_sunday_train_joint_route(
    dp: _WeekendDpCtx,
    routes: list[dict],
    can_doumeki_sun_train: bool,
    route_prefix: str,
    sat_family: str,
    sat_str: str,
    sat_ev: float,
    ps_sun: int,
    gold_sun: int,
    base_w_gain: int = 0,
    cap_after_sat: Optional[int] = None,
    gasha_disc_sun: bool = False,
    work_consumed: bool = False,
    mg_kept_sun: bool = False,
    sat_ev_recalc_fn=None,
    regen_ps_bonus: int = 0,
    out_consumed: bool = False,
    note_egg_bought: Optional[bool] = None,
    exclude_item_counts: Optional[dict[int, int]] = None,
):
    """
    2星百目鬼专属：周六先执行外出动作，保留加训资格进入周日（64种扭蛋池 × 4档周日训练面板 = 256 联合状态精确纯 EV 期望）。
    - 周日加训 0 金消耗，可先买商店高优投资 + 体力药补体（先买药再扣平均 4 体），再执行周日加训；
    - 若周日刷出超高 EV 彩蛋（如 #82 笔记）或因缺体/缺钱必须转打工/野餐，自动择优切换并精确统计少训概率 skip_train_prob。
    """
    if not can_doumeki_sun_train:
        return
    state = dp.state
    strategy = dp.strategy
    week_no = dp.week_no
    next_week_trains = dp.next_week_trains
    scored_sat_trains = dp.scored_sat_trains
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    mg_disc_active = dp.mg_disc_active
    out_spec_active = dp.out_spec_active
    sun_spec_mg = dp.sun_spec_mg
    sun_wl_keep_gold = dp.sun_wl_keep_gold
    sun_wl_after_work_gold = dp.sun_wl_after_work_gold
    is_bliz_dp = dp.is_bliz_dp
    park_big_rest_ps = dp.park_big_rest_ps
    park_light_rest_ps = dp.park_light_rest_ps
    out_gold_gain = dp.out_gold_gain
    out_base_stat_ev = dp.out_base_stat_ev
    rest_check_ps = dp.rest_check_ps
    weekend_rest_opp_pen = dp.weekend_rest_opp_pen
    _build_sunday_pivot_ctx = dp.build_sunday_pivot_ctx
    gasha_profile = dp.gasha_profile
    arch_key_dp = dp.arch_key_dp
    allow_regular_sun_mg = dp.allow_regular_sun_mg
    if cap_after_sat is None:
        cap_after_sat = dp.ps_cap
    inv_t, pot_t, _ = plan_shop_inv_and_pot(
        ps_sun,
        gold_sun,
        base_w_gain=base_w_gain,
        cap_override=cap_after_sat,
        post_ps_delta=-4,
        regen_ps_bonus=regen_ps_bonus,
        exclude_item_counts=exclude_item_counts,
        note_egg_bought=note_egg_bought,
        extra_ev_fn=(
            (lambda inv_c, _pot_c, _ep: sat_ev_recalc_fn(base_w_gain + inv_c["w_gain"]) - sat_ev)
            if sat_ev_recalc_fn
            else None
        ),
    )
    tot_w_t = base_w_gain + inv_t["w_gain"]
    # 仅加训分支按 tot_w_t 重算周六 EV 差值，非加训分支（扭蛋/打工/街机）各自独立计价，避免跨分支污染
    sat_ev_delta_train = (sat_ev_recalc_fn(tot_w_t) - sat_ev) if sat_ev_recalc_fn else 0.0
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
            mg_tot, _, _ = _eval_regular_sun_mg_total(dp,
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
                inv_mg_p, pot_mg_p, _ = plan_shop_inv_and_pot(
                    ps_sun,
                    rem_after_mg_p,
                    base_w_gain=base_w_gain,
                    cap_override=cap_after_sat,
                    regen_ps_bonus=regen_ps_bonus,
                    exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                    extra_ev_fn=(
                        (lambda inv_c, _pot_c, _ep: sat_ev_recalc_fn(base_w_gain + inv_c["w_gain"]) - sat_ev)
                        if sat_ev_recalc_fn
                        else None
                    ),
                )
                w_mg_p = base_w_gain + inv_mg_p["w_gain"]
                sat_ev_delta_mg = (sat_ev_recalc_fn(w_mg_p) - sat_ev) if sat_ev_recalc_fn else 0.0
                mg_tot = (
                    sat_ev_delta_mg
                    + sun_mg_ev_p
                    + inv_mg_p["ev"]
                    + pot_mg_p["ev"]
                    + keep_gold_ev(
                        max(0, rem_after_mg_p - inv_mg_p["cost"] - pot_mg_p["cost"]),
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
    _, _, arch_g_m = fast_strategy_archetype(strategy)
    if arch_key_dp == "gacha":
        arch_g_m = round(1.0 + (float(gasha_profile.get("stat_mult", 1.0)) - 1.0) * 0.85, 4)
    _wk_cut_j = 7 if is_blizzard_chapter(state) else 5
    note_egg_done_j = is_note_egg_exhausted(state) or bool(note_egg_bought) or (week_no >= _wk_cut_j)
    g_ppa_mults_j = get_blizzard_blind_gasha_stat_mults(state)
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
            inv_g, pot_g, _ = plan_shop_inv_and_pot(
                ps_sun,
                rem_after_c,
                base_w_gain=base_w_gain,
                cap_override=cap_after_sat,
                regen_ps_bonus=regen_ps_bonus,
                exclude_item_counts=exclude_item_counts,
                note_egg_bought=note_ovr_tk,
                extra_ev_fn=(
                    (lambda inv_c, _pot_c, _ep: sat_ev_recalc_fn(base_w_gain + inv_c["w_gain"]) - sat_ev)
                    if sat_ev_recalc_fn
                    else None
                ),
            )
            tot_w_g = base_w_gain + inv_g["w_gain"]
            sat_ev_delta_g = (sat_ev_recalc_fn(tot_w_g) - sat_ev) if sat_ev_recalc_fn else 0.0
            tier_tot_cache[tk] = (
                sat_ev_delta_g
                + tev
                + inv_g["ev"]
                + pot_g["ev"]
                + keep_gold_ev(
                    max(0, rem_after_c - inv_g["cost"] - pot_g["cost"]),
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
    dp: _WeekendDpCtx,
    routes: list[dict],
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
    ps_cap = dp.ps_cap
    keep_gold_ev = dp.keep_gold_ev
    plan_shop_investments = dp.plan_shop_investments
    plan_shop_potions = dp.plan_shop_potions
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    wl_urgent = dp.wl_urgent
    wh_urgent = dp.wh_urgent
    _calc_wh_dir_ev = dp.calc_wh_dir_ev
    sun_wl_keep_gold = dp.sun_wl_keep_gold
    sun_wh_keep_gold = dp.sun_wh_keep_gold
    sun_wl_keep_short = dp.sun_wl_keep_short
    sun_wh_keep_short = dp.sun_wh_keep_short
    sun_wl_keep_ev = dp.sun_wl_keep_ev
    exp_r_dp = dp.exp_r_dp
    gold_task_sun_wh_active = dp.gold_task_sun_wh_active
    store_persists_after_sun = dp.store_persists_after_sun
    is_bliz_dp = dp.is_bliz_dp
    arch_key_dp = dp.arch_key_dp
    has_free_stamina_pot_wk = dp.has_free_stamina_pot_wk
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
    # 选项 1：周日轻度打工（若周六有轻打工急招，周日仍在）
    inv_sw, pot_sw_l, ord_sw_l = plan_shop_inv_and_pot(
        ps_sun_start,
        gold_sun_start,
        base_w_gain=base_w_gain,
        cap_override=cap_eff,
        regen_ps_bonus=regen_ps_bonus,
        extra_gold_after=sun_wl_g_eff,
        exclude_item_counts=exclude_item_counts,
        note_egg_bought=note_egg_bought,
    )
    rem_gold_l = max(0, gold_sun_start - inv_sw["cost"] - pot_sw_l["cost"]) + sun_wl_g_eff
    end_ps_sw_l = min(cap_eff, int(pot_sw_l["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
    ev_sw_l = round(
        sat_ev + inv_sw["ev"] + sun_wl_keep_ev + pot_sw_l["ev"] + keep_gold_ev(rem_gold_l, note_egg_bought=note_egg_bought, end_ps=end_ps_sw_l),
        1,
    )
    shop_l_parts = [x for x in ((pot_sw_l["str"], inv_sw["str"]) if ord_sw_l == "pot_first" else (inv_sw["str"], pot_sw_l["str"])) if x]
    shop_s_l = f"🛒{'+'.join(shop_l_parts)} + " if shop_l_parts else ""
    compact_sw_l = f"①周六 {sat_str} ➔ ②周日 {shop_s_l}{sun_wl_short_eff}"
    if store_persists_after_sun:
        bud_post_l = gold_sun_start + sun_wl_g_eff
        inv_post_l, pot_post_l, ord_post_l = plan_shop_inv_and_pot(
            ps_sun_start,
            bud_post_l,
            base_w_gain=base_w_gain,
            cap_override=cap_eff,
            regen_ps_bonus=regen_ps_bonus,
            exclude_item_counts=exclude_item_counts,
            note_egg_bought=note_egg_bought,
        )
        rem_post_l = max(0, bud_post_l - inv_post_l["cost"] - pot_post_l["cost"])
        end_ps_post_l2 = min(cap_eff, int(pot_post_l["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
        ev_post_l = round(
            sat_ev + inv_post_l["ev"] + sun_wl_keep_ev + pot_post_l["ev"] + keep_gold_ev(rem_post_l, note_egg_bought=note_egg_bought, end_ps=end_ps_post_l2),
            1,
        )
        if ev_post_l > ev_sw_l + 0.1:
            ev_sw_l = ev_post_l
            post_l_parts = [x for x in ((pot_post_l["str"], inv_post_l["str"]) if ord_post_l == "pot_first" else (inv_post_l["str"], pot_post_l["str"])) if x]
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

    # 选项 2：若重度打工处于急招 2 倍状态（周六未打工则周日仍在）、龙宫寺攒钱心愿未过死线需冲线，
    # 或雪原商店流（周六限时高优扭蛋/街机 ➔ 周日买店+重打工，对称于「周六重打工 ➔ 周日抽盲盒」），评估周日重打工（严禁 50% 赌狗药放行重打工！）
    allow_bliz_store_sun_wh = bool(is_bliz_dp and arch_key_dp == "store")
    if wh_urgent or gold_task_sun_wh_active or allow_bliz_store_sun_wh:
        min_direct_wh_ps = 25 if (gold_task_sun_wh_active and exp_r_dp >= 27) else 40
        can_direct_wh = ps_sun_start >= min_direct_wh_ps
        pot_pre_wh = None
        if not can_direct_wh and (gold_sun_start > 0 or has_free_stamina_pot_wk):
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
            sun_wh_ps_floor_store = 45
            if can_direct_wh:
                ps_after_sun_wh = max(0, ps_sun_start - 25)
                # 周日先买药(上限截断) ➔ 再重打工(-25体)；只有第 1 周商店跨周一不刷新才支持先重打工再买药
                inv_sw_h, pot_sw_h, ord_sw_h = plan_shop_inv_and_pot(
                    ps_sun_start,
                    gold_sun_start,
                    base_w_gain=base_w_gain,
                    cap_override=cap_eff,
                    post_ps_delta=-25,
                    regen_ps_bonus=regen_ps_bonus,
                    extra_gold_after=sun_wh_g_eff,
                    exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                    min_end_ps_floor=(None if (wh_urgent or gold_task_sun_wh_active) else sun_wh_ps_floor_store),
                    extra_ev_fn=lambda inv_c, _pot_c, _ep: _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=base_w_gain + inv_c["w_gain"], start_ps=ps_sun_start, cap_override=cap_eff, rem_slots_offset=-1),
                )
                tot_w_sw_h = base_w_gain + inv_sw_h["w_gain"]
                rem_gold_h = max(0, gold_sun_start - inv_sw_h["cost"] - pot_sw_h["cost"]) + sun_wh_g_eff
                sun_wh_dir_ev = _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=tot_w_sw_h, start_ps=ps_sun_start, cap_override=cap_eff, rem_slots_offset=-1)
                end_ps_sw_h = min(cap_eff, int(pot_sw_h["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
                if wh_urgent or gold_task_sun_wh_active or end_ps_sw_h >= sun_wh_ps_floor_store:
                    best_ev_h = round(
                        sat_ev + inv_sw_h["ev"] + sun_wh_dir_ev + pot_sw_h["ev"] + keep_gold_ev(rem_gold_h, note_egg_bought=note_egg_bought, end_ps=end_ps_sw_h),
                        1,
                    )
                    shop_h_parts = [x for x in ((pot_sw_h["str"], inv_sw_h["str"]) if ord_sw_h == "pot_first" else (inv_sw_h["str"], pot_sw_h["str"])) if x]
                    shop_s_h = f"🛒{'+'.join(shop_h_parts)} + " if shop_h_parts else ""
                    best_compact_h = f"①周六 {sat_str} ➔ ②周日 {shop_s_h}{sun_wh_short_eff}"
                if store_persists_after_sun:
                    bud_post_h = gold_sun_start + sun_wh_g_eff
                    inv_post_h, pot_post_h, ord_post_h = plan_shop_inv_and_pot(
                        ps_after_sun_wh,
                        bud_post_h,
                        base_w_gain=base_w_gain,
                        cap_override=cap_eff,
                        regen_ps_bonus=regen_ps_bonus,
                        exclude_item_counts=exclude_item_counts,
                        note_egg_bought=note_egg_bought,
                        min_end_ps_floor=(None if (wh_urgent or gold_task_sun_wh_active) else sun_wh_ps_floor_store),
                        extra_ev_fn=lambda inv_c, _pot_c, _ep: _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=base_w_gain + inv_c["w_gain"], start_ps=ps_sun_start, cap_override=cap_eff, rem_slots_offset=-1),
                    )
                    tot_w_post_h = base_w_gain + inv_post_h["w_gain"]
                    rem_post_h = max(0, bud_post_h - inv_post_h["cost"] - pot_post_h["cost"])
                    sun_wh_dir_post = _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=tot_w_post_h, start_ps=ps_sun_start, cap_override=cap_eff, rem_slots_offset=-1)
                    end_ps_post_h2 = min(cap_eff, int(pot_post_h["final_ps"]) + max(0, int(regen_ps_bonus or 0)))
                    ev_post_h = round(
                        sat_ev + inv_post_h["ev"] + sun_wh_dir_post + pot_post_h["ev"] + keep_gold_ev(rem_post_h, note_egg_bought=note_egg_bought, end_ps=end_ps_post_h2),
                        1,
                    )
                    if (wh_urgent or gold_task_sun_wh_active or end_ps_post_h2 >= sun_wh_ps_floor_store) and ev_post_h > best_ev_h + 0.1:
                        best_ev_h = ev_post_h
                        post_h_parts = [x for x in ((pot_post_h["str"], inv_post_h["str"]) if ord_post_h == "pot_first" else (inv_post_h["str"], pot_post_h["str"])) if x]
                        post_s_h = f" + 下周一🛒{'+'.join(post_h_parts)}" if post_h_parts else ""
                        best_compact_h = f"①周六 {sat_str} ➔ ②周日 {sun_wh_short_eff}{post_s_h}"
                # 兜底（刀 1 对称修复）：40 <= ps_sun_start < 70 时若 plan_shop_inv_and_pot 未买足药跨过 45 线，显式尝试最省稳药兜底
                if best_ev_h <= -1e8 and not (wh_urgent or gold_task_sun_wh_active):
                    need_sun_wh_ps = sun_wh_ps_floor_store + 25 - max(0, int(regen_ps_bonus or 0))
                    if ps_sun_start < need_sun_wh_ps <= cap_eff:
                        resc_cands_sw = []
                        r_ns = _find_cheapest_safe_rescue_potions(
                            dp, ps_sun_start, need_sun_wh_ps, gold_sun_start,
                            reason_prefix="周日重打工补体", exclude_arashi_slot=True, exclude_item_counts=exclude_item_counts,
                        )
                        if r_ns is not None:
                            resc_cands_sw.append(r_ns)
                        r_any = _find_cheapest_safe_rescue_potions(
                            dp, ps_sun_start, need_sun_wh_ps, gold_sun_start,
                            reason_prefix="周日重打工补体", exclude_arashi_slot=False, exclude_item_counts=exclude_item_counts,
                        )
                        if r_any is not None and (r_ns is None or r_any["counts"] != r_ns["counts"]):
                            resc_cands_sw.append(r_any)
                        for r_cand in resc_cands_sw:
                            ps_b_sw = min(cap_eff, ps_sun_start + r_cand["ps_gain"])
                            end_p_sw = min(cap_eff, max(0, ps_b_sw - 25) + max(0, int(regen_ps_bonus or 0)))
                            if end_p_sw < sun_wh_ps_floor_store:
                                continue
                            g_after_r = gold_sun_start - r_cand["cost"]
                            inv_r = plan_shop_investments(
                                g_after_r + sun_wh_g_eff if store_persists_after_sun else g_after_r,
                                extra_gold_after=0 if store_persists_after_sun else sun_wh_g_eff,
                                note_egg_bought=note_egg_bought,
                            )
                            tot_w_r = base_w_gain + inv_r["w_gain"]
                            slot_opp_r = _calc_w1_sun_pre_drink_slot_opp(
                                dp, r_cand["items"], extra_budget_adj=float(gold_sun_start + sun_wh_g_eff - dp.gold - inv_r["cost"])
                            )
                            pot_ev_r = dp.v_ps_delta(ps_sun_start, ps_b_sw, extra_w_gain=tot_w_r, cap_override=cap_eff) + float(r_cand.get("stat_ev", 0.0) or 0.0) - slot_opp_r
                            sun_wh_dir_r = _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=tot_w_r, start_ps=ps_b_sw, cap_override=cap_eff, rem_slots_offset=-1)
                            rem_g_r = g_after_r + sun_wh_g_eff - inv_r["cost"]
                            ev_r = round(
                                sat_ev + pot_ev_r + inv_r["ev"] + sun_wh_dir_r + keep_gold_ev(rem_g_r, note_egg_bought=note_egg_bought, end_ps=end_p_sw),
                                1,
                            )
                            if ev_r > best_ev_h:
                                best_ev_h = ev_r
                                pre_sr = f"🛒{r_cand['str']} + "
                                post_sr = (
                                    f" + 下周一🛒{inv_r['str']}"
                                    if (store_persists_after_sun and inv_r["cost"] > g_after_r and inv_r["str"])
                                    else (f"🛒{inv_r['str']} + " if inv_r["str"] else "")
                                )
                                if post_sr.startswith(" + "):
                                    best_compact_h = f"①周六 {sat_str} ➔ ②周日 {pre_sr}{sun_wh_short_eff}{post_sr}"
                                else:
                                    best_compact_h = f"①周六 {sat_str} ➔ ②周日 {pre_sr}{post_sr}{sun_wh_short_eff}"
            if pot_pre_wh is not None:
                ps_boosted = min(cap_eff, ps_sun_start + pot_pre_wh["ps_gain"])
                gold_after_pot = gold_sun_start - pot_pre_wh["cost"]
                inv_after_pot = plan_shop_investments(
                    gold_after_pot + sun_wh_g_eff if store_persists_after_sun else gold_after_pot,
                    extra_gold_after=0 if store_persists_after_sun else sun_wh_g_eff,
                    note_egg_bought=note_egg_bought,
                )
                tot_w_ap = base_w_gain + inv_after_pot["w_gain"]
                sun_wh_dir_ap = _calc_wh_dir_ev(0, wh_urgent, extra_w_gain=tot_w_ap, start_ps=ps_boosted, cap_override=cap_eff, rem_slots_offset=-1)
                rem_ap = gold_after_pot + sun_wh_g_eff - inv_after_pot["cost"]
                end_ps_ap = min(cap_eff, max(0, ps_boosted - 25) + max(0, int(regen_ps_bonus or 0)))
                ev_ap = round(
                    sat_ev + pot_pre_wh["ev"] + inv_after_pot["ev"] + sun_wh_dir_ap + keep_gold_ev(rem_ap, note_egg_bought=note_egg_bought, end_ps=end_ps_ap),
                    1,
                )
                if (wh_urgent or gold_task_sun_wh_active or end_ps_ap >= sun_wh_ps_floor_store) and ev_ap > best_ev_h:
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
            if best_ev_h > -1e8:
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
    dp: _WeekendDpCtx,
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
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    keep_gold_ev = dp.keep_gold_ev
    _build_sunday_pivot_ctx = dp.build_sunday_pivot_ctx
    gasha_profile = dp.gasha_profile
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

def _eval_sat_sun_gasha_family(
    dp: _WeekendDpCtx,
    routes: list[dict],
    can_doumeki_sun_train: bool,
) -> None:
    """路线族 A：遍历周六全部买得起的扭蛋 afford_gashas，展开 A1~A5 两步路线。"""
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    sched_ctx = dp.sched_ctx
    week_no = dp.week_no
    next_week_trains = dp.next_week_trains
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_investments = dp.plan_shop_investments
    plan_shop_potions = dp.plan_shop_potions
    afford_gashas = dp.afford_gashas
    gasha_disc_active = dp.gasha_disc_active
    mg_disc_active = dp.mg_disc_active
    out_spec_active = dp.out_spec_active
    gasha_disc_tag = dp.gasha_disc_tag
    mg_disc_tag = dp.mg_disc_tag
    sun_spec_mg = dp.sun_spec_mg
    sun_wl_keep_gold = dp.sun_wl_keep_gold
    sun_wh_keep_gold = dp.sun_wh_keep_gold
    has_work_penalty_447 = dp.has_work_penalty_447
    is_bliz_dp = dp.is_bliz_dp
    park_big_rest_ps = dp.park_big_rest_ps
    park_light_rest_ps = dp.park_light_rest_ps
    out_gold_gain = dp.out_gold_gain
    out_base_stat_ev = dp.out_base_stat_ev
    sun_out_no_mate_short = dp.sun_out_no_mate_short
    sun_rest_no_mate_short = dp.sun_rest_no_mate_short
    rest_check_ps = dp.rest_check_ps
    weekend_rest_opp_pen = dp.weekend_rest_opp_pen
    _build_sunday_pivot_ctx = dp.build_sunday_pivot_ctx
    gasha_profile = dp.gasha_profile
    arch_key_dp = dp.arch_key_dp
    allow_regular_sun_mg = dp.allow_regular_sun_mg
    for g_cand in afford_gashas:
        g_cost_c = g_cand["price"]
        g_today_str_base = (
            f"🎰扭蛋{gasha_disc_tag}{g_cand['desc']}"
            if gasha_disc_active
            else f"🎰扭蛋{g_cand['desc']}"
        )
        g_w_gain_c = estimate_gasha_whistle_gain(int(g_cand["cfg_id"]), state)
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
            ch_ev_a, ch_cost_a = eval_gacha_chain_addon(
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
            sat_for_120_a = get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
            a1_match_gold = 0.0 if (week_no == 3 or (is_bliz_dp and week_no == 5)) else 70.0
            a1_need_120 = max(
                0,
                int(round(120.0 - a1_match_gold - sun_wl_gold_a - sat_for_120_a)),
            )
            ch_ev_aw, ch_cost_aw = eval_gacha_chain_addon(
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
            _append_sunday_work_routes(dp, routes,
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
                    blind_ev_a3, piv_a3 = _eval_sunday_blind_with_dist(dp,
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
                    sun_tot_a4, disp_c_a4, sh_a4 = _eval_regular_sun_mg_total(dp,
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
            _append_sunday_train_joint_route(dp, routes, can_doumeki_sun_train,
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

def _eval_sat_sun_arcade_family(
    dp: _WeekendDpCtx,
    routes: list[dict],
    can_doumeki_sun_train: bool,
) -> None:
    """路线族 C：遍历周六全部买得起的街机小游戏 afford_mgs，展开 C1~C4 两步路线。"""
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    sched_ctx = dp.sched_ctx
    next_week_trains = dp.next_week_trains
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_investments = dp.plan_shop_investments
    plan_shop_potions = dp.plan_shop_potions
    afford_mgs = dp.afford_mgs
    mg_prefix = dp.mg_prefix
    gasha_disc_active = dp.gasha_disc_active
    out_spec_active = dp.out_spec_active
    gasha_disc_tag = dp.gasha_disc_tag
    sun_wl_keep_gold = dp.sun_wl_keep_gold
    is_bliz_dp = dp.is_bliz_dp
    park_big_rest_ps = dp.park_big_rest_ps
    park_light_rest_ps = dp.park_light_rest_ps
    out_gold_gain = dp.out_gold_gain
    out_base_stat_ev = dp.out_base_stat_ev
    sun_out_no_mate_short = dp.sun_out_no_mate_short
    sun_rest_no_mate_short = dp.sun_rest_no_mate_short
    rest_check_ps = dp.rest_check_ps
    weekend_rest_opp_pen = dp.weekend_rest_opp_pen
    _build_sunday_pivot_ctx = dp.build_sunday_pivot_ctx
    gasha_profile = dp.gasha_profile
    allow_regular_sun_mg = dp.allow_regular_sun_mg
    for m_cand in afford_mgs:
        m_cost_c = m_cand["price"]
        m_today_str_c = f"{mg_prefix}{m_cand['desc']}"
        gold_after_mg = gold - m_cost_c
        route_start_c = len(routes)
        # C1: 周六玩街机 ➔ 周日先买商店高优道具(如全器材熟练+15) + 打工(周六未打工，故急招2倍保留至周日！)
        _append_sunday_work_routes(dp, routes,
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
                blind_ev_c2, piv_c2 = _eval_sunday_blind_with_dist(dp,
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
            sun_tot_c3b, disp_c_c3b, sh_c3b = _eval_regular_sun_mg_total(dp,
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
        _append_sunday_train_joint_route(dp, routes, can_doumeki_sun_train,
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

def _eval_sat_work_sun_heavy_b5(
    dp: _WeekendDpCtx,
    routes: list[dict],
    w_mode: str,
    w_lbl: str,
    w_dir_ev_base: float,
    ps_after_w: int,
    gold_after_w: int,
    sat_wh_pre_counts: Optional[dict[int, int]],
    _recalc_sat_wh_ev: Callable[[int], float],
) -> None:
    """路线族 B5：周六打工 ➔ 周日续打重打工（攒钱心愿期或雪原商店流）。"""
    ps_cap = dp.ps_cap
    keep_gold_ev = dp.keep_gold_ev
    plan_shop_investments = dp.plan_shop_investments
    plan_shop_potions = dp.plan_shop_potions
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    _calc_wh_dir_ev = dp.calc_wh_dir_ev
    sun_wh_after_work_gold = dp.sun_wh_after_work_gold
    sun_wh_after_work_short = dp.sun_wh_after_work_short
    exp_r_dp = dp.exp_r_dp
    gold_task_sun_wh_active = dp.gold_task_sun_wh_active
    store_persists_after_sun = dp.store_persists_after_sun
    is_bliz_dp = dp.is_bliz_dp
    arch_key_dp = dp.arch_key_dp
    has_free_stamina_pot_wk = dp.has_free_stamina_pot_wk
    # B5: 龙宫寺攒钱心愿期冲线 或 雪原商店流周六打工 ➔ 周日续打重打工（与 _append_sunday_work_routes 对称，且周日重打工按 cnt_offset/rem_slots_offset 精确折算升级递延）
    allow_bliz_store_b5 = bool(is_bliz_dp and arch_key_dp == "store")
    if (gold_task_sun_wh_active or allow_bliz_store_b5) and sun_wh_after_work_gold > 0:
        min_b5_ps = 25 if (gold_task_sun_wh_active and exp_r_dp >= 27) else 40
        sun_wh_ps_floor_b5 = 45
        b5_cnt_off = 1 if w_mode == "heavy" else 0
        can_direct_b5 = ps_after_w >= min_b5_ps
        pot_pre_b5 = None
        if not can_direct_b5 and (gold_after_w > 0 or has_free_stamina_pot_wk):
            pot_try_b5 = plan_shop_potions(
                ps_after_w,
                gold_after_w,
                allow_gamble=False,
                extra_gold_after=sun_wh_after_work_gold,
                exclude_item_counts=sat_wh_pre_counts,
            )
            if ps_after_w + pot_try_b5["ps_gain"] >= min_b5_ps:
                pot_pre_b5 = pot_try_b5
        best_ev_b5 = -1e9
        best_compact_b5 = ""
        sun_wh_b5_short = sun_wh_after_work_short
        if can_direct_b5:
            inv_b5, pot_b5, ord_b5 = plan_shop_inv_and_pot(
                ps_after_w,
                gold_after_w,
                post_ps_delta=-25,
                extra_gold_after=sun_wh_after_work_gold,
                exclude_item_counts=sat_wh_pre_counts,
                min_end_ps_floor=(None if gold_task_sun_wh_active else sun_wh_ps_floor_b5),
                extra_ev_fn=lambda inv_c, _pot_c, _ep: (
                    (_recalc_sat_wh_ev(inv_c["w_gain"]) if w_mode == "heavy" else w_dir_ev_base)
                    + _calc_wh_dir_ev(0, False, extra_w_gain=inv_c["w_gain"], start_ps=ps_after_w, cnt_offset=b5_cnt_off, rem_slots_offset=-1)
                ),
            )
            w_b5 = inv_b5["w_gain"]
            rem_g_b5 = max(0, gold_after_w - inv_b5["cost"] - pot_b5["cost"]) + sun_wh_after_work_gold
            w_dir_ev_b5 = (
                _recalc_sat_wh_ev(w_b5)
                if w_mode == "heavy"
                else w_dir_ev_base
            )
            sun_wh_ev_b5 = _calc_wh_dir_ev(0, False, extra_w_gain=w_b5, start_ps=ps_after_w, cnt_offset=b5_cnt_off, rem_slots_offset=-1)
            if gold_task_sun_wh_active or int(pot_b5["final_ps"]) >= sun_wh_ps_floor_b5:
                best_ev_b5 = round(
                    w_dir_ev_b5 + inv_b5["ev"] + pot_b5["ev"] + sun_wh_ev_b5 + keep_gold_ev(rem_g_b5, end_ps=pot_b5["final_ps"]),
                    1,
                )
                shop_b5_parts = [x for x in ((pot_b5["str"], inv_b5["str"]) if ord_b5 == "pot_first" else (inv_b5["str"], pot_b5["str"])) if x]
                shop_s_b5 = f"🛒{'+'.join(shop_b5_parts)} + " if shop_b5_parts else ""
                best_compact_b5 = f"①周六 {w_lbl} ➔ ②周日 {shop_s_b5}{sun_wh_b5_short}"
            if store_persists_after_sun:
                bud_post_b5 = gold_after_w + sun_wh_after_work_gold
                inv_post_b5, pot_post_b5, ord_post_b5 = plan_shop_inv_and_pot(
                    max(0, ps_after_w - 25),
                    bud_post_b5,
                    exclude_item_counts=sat_wh_pre_counts,
                    min_end_ps_floor=(None if gold_task_sun_wh_active else sun_wh_ps_floor_b5),
                    extra_ev_fn=lambda inv_c, _pot_c, _ep: (
                        (_recalc_sat_wh_ev(inv_c["w_gain"]) if w_mode == "heavy" else w_dir_ev_base)
                        + _calc_wh_dir_ev(0, False, extra_w_gain=inv_c["w_gain"], start_ps=ps_after_w, cnt_offset=b5_cnt_off, rem_slots_offset=-1)
                    ),
                )
                w_pb5 = inv_post_b5["w_gain"]
                rem_pb5 = max(0, bud_post_b5 - inv_post_b5["cost"] - pot_post_b5["cost"])
                w_dir_pb5 = _recalc_sat_wh_ev(w_pb5) if w_mode == "heavy" else w_dir_ev_base
                sun_wh_pb5 = _calc_wh_dir_ev(0, False, extra_w_gain=w_pb5, start_ps=ps_after_w, cnt_offset=b5_cnt_off, rem_slots_offset=-1)
                ev_pb5 = round(
                    w_dir_pb5 + inv_post_b5["ev"] + pot_post_b5["ev"] + sun_wh_pb5 + keep_gold_ev(rem_pb5, end_ps=pot_post_b5["final_ps"]),
                    1,
                )
                if (gold_task_sun_wh_active or int(pot_post_b5["final_ps"]) >= sun_wh_ps_floor_b5) and ev_pb5 > best_ev_b5 + 0.1:
                    best_ev_b5 = ev_pb5
                    post_b5_parts = [x for x in ((pot_post_b5["str"], inv_post_b5["str"]) if ord_post_b5 == "pot_first" else (inv_post_b5["str"], pot_post_b5["str"])) if x]
                    post_s_b5 = f" + 下周一🛒{'+'.join(post_b5_parts)}" if post_b5_parts else ""
                    best_compact_b5 = f"①周六 {w_lbl} ➔ ②周日 {sun_wh_b5_short}{post_s_b5}"
            # 兜底（刀 1 对称修复）：40 <= ps_after_w < 70 时若常规选药未跨过 45 线，显式尝试最省稳药兜底
            if best_ev_b5 <= -1e8 and not gold_task_sun_wh_active:
                need_b5_resc = sun_wh_ps_floor_b5 + 25
                if ps_after_w < need_b5_resc <= ps_cap:
                    resc_cands_b5 = []
                    r_b5_ns = _find_cheapest_safe_rescue_potions(
                        dp, ps_after_w, need_b5_resc, gold_after_w,
                        reason_prefix="周日重打工补体", exclude_arashi_slot=True, exclude_item_counts=sat_wh_pre_counts,
                    )
                    if r_b5_ns is not None:
                        resc_cands_b5.append(r_b5_ns)
                    r_b5_any = _find_cheapest_safe_rescue_potions(
                        dp, ps_after_w, need_b5_resc, gold_after_w,
                        reason_prefix="周日重打工补体", exclude_arashi_slot=False, exclude_item_counts=sat_wh_pre_counts,
                    )
                    if r_b5_any is not None and (r_b5_ns is None or r_b5_any["counts"] != r_b5_ns["counts"]):
                        resc_cands_b5.append(r_b5_any)
                    for r_b5 in resc_cands_b5:
                        ps_b_r = min(ps_cap, ps_after_w + r_b5["ps_gain"])
                        end_p_r = max(0, ps_b_r - 25)
                        if end_p_r < sun_wh_ps_floor_b5:
                            continue
                        g_after_b5r = gold_after_w - r_b5["cost"]
                        inv_b5r = plan_shop_investments(
                            g_after_b5r + sun_wh_after_work_gold if store_persists_after_sun else g_after_b5r,
                            extra_gold_after=0 if store_persists_after_sun else sun_wh_after_work_gold,
                        )
                        w_b5r = inv_b5r["w_gain"]
                        w_dir_b5r = _recalc_sat_wh_ev(w_b5r) if w_mode == "heavy" else w_dir_ev_base
                        slot_opp_b5r = _calc_w1_sun_pre_drink_slot_opp(
                            dp, r_b5["items"], extra_budget_adj=float(gold_after_w + sun_wh_after_work_gold - dp.gold - inv_b5r["cost"])
                        )
                        pot_ev_b5r = dp.v_ps_delta(ps_after_w, ps_b_r, extra_w_gain=w_b5r) + float(r_b5.get("stat_ev", 0.0) or 0.0) - slot_opp_b5r
                        sun_wh_b5r = _calc_wh_dir_ev(0, False, extra_w_gain=w_b5r, start_ps=ps_b_r, cnt_offset=b5_cnt_off, rem_slots_offset=-1)
                        rem_g_b5r = g_after_b5r + sun_wh_after_work_gold - inv_b5r["cost"]
                        ev_b5r = round(
                            w_dir_b5r + pot_ev_b5r + inv_b5r["ev"] + sun_wh_b5r + keep_gold_ev(rem_g_b5r, end_ps=end_p_r),
                            1,
                        )
                        if ev_b5r > best_ev_b5:
                            best_ev_b5 = ev_b5r
                            if store_persists_after_sun and inv_b5r["cost"] > g_after_b5r and inv_b5r["str"]:
                                best_compact_b5 = f"①周六 {w_lbl} ➔ ②周日 🛒{r_b5['str']} + {sun_wh_b5_short} + 下周一🛒{inv_b5r['str']}"
                            else:
                                b5r_parts = [x for x in (r_b5["str"], inv_b5r["str"]) if x]
                                best_compact_b5 = f"①周六 {w_lbl} ➔ ②周日 🛒{'+'.join(b5r_parts)} + {sun_wh_b5_short}"
        if pot_pre_b5 is not None:
            ps_boost_b5 = min(ps_cap, ps_after_w + pot_pre_b5["ps_gain"])
            gold_after_pot_b5 = gold_after_w - pot_pre_b5["cost"]
            inv_ap_b5 = plan_shop_investments(
                gold_after_pot_b5 + sun_wh_after_work_gold if store_persists_after_sun else gold_after_pot_b5,
                extra_gold_after=0 if store_persists_after_sun else sun_wh_after_work_gold,
            )
            w_ap_b5 = inv_ap_b5["w_gain"]
            w_dir_ap_b5 = (
                _recalc_sat_wh_ev(w_ap_b5)
                if w_mode == "heavy"
                else w_dir_ev_base
            )
            sun_wh_ap_b5 = _calc_wh_dir_ev(0, False, extra_w_gain=w_ap_b5, start_ps=ps_boost_b5, cnt_offset=b5_cnt_off, rem_slots_offset=-1)
            rem_ap_b5 = gold_after_pot_b5 + sun_wh_after_work_gold - inv_ap_b5["cost"]
            end_ps_ap_b5 = max(0, ps_boost_b5 - 25)
            ev_ap_b5 = round(
                w_dir_ap_b5 + pot_pre_b5["ev"] + inv_ap_b5["ev"] + sun_wh_ap_b5 + keep_gold_ev(rem_ap_b5, end_ps=end_ps_ap_b5),
                1,
            )
            if (gold_task_sun_wh_active or end_ps_ap_b5 >= sun_wh_ps_floor_b5) and ev_ap_b5 > best_ev_b5:
                best_ev_b5 = ev_ap_b5
                if store_persists_after_sun and inv_ap_b5["cost"] > gold_after_pot_b5 and inv_ap_b5["str"]:
                    best_compact_b5 = f"①周六 {w_lbl} ➔ ②周日 🛒{pot_pre_b5['str']} + {sun_wh_b5_short} + 下周一🛒{inv_ap_b5['str']}"
                else:
                    ap_parts_b5 = [x for x in (pot_pre_b5["str"], inv_ap_b5["str"]) if x]
                    best_compact_b5 = f"①周六 {w_lbl} ➔ ②周日 🛒{'+'.join(ap_parts_b5)} + {sun_wh_b5_short}"
        if best_ev_b5 > -1e8:
            routes.append({
                "key": f"sat_work_{w_mode}_sun_work_heavy",
                "sat_family": "sat_work",
                "total_ev": best_ev_b5,
                "compact": best_compact_b5,
            })

def _eval_sat_sun_work_family(
    dp: _WeekendDpCtx,
    routes: list[dict],
    can_doumeki_sun_train: bool,
) -> None:
    """路线族 B：周六先轻/重打工攒钱（含低体先喝稳药救重打工），展开 B1~B5 两步路线。"""
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    sched_ctx = dp.sched_ctx
    next_week_trains = dp.next_week_trains
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_investments = dp.plan_shop_investments
    plan_shop_potions = dp.plan_shop_potions
    gasha_disc_active = dp.gasha_disc_active
    mg_disc_active = dp.mg_disc_active
    out_spec_active = dp.out_spec_active
    gasha_disc_tag = dp.gasha_disc_tag
    mg_disc_tag = dp.mg_disc_tag
    sun_spec_mg = dp.sun_spec_mg
    work_light = dp.work_light
    work_heavy = dp.work_heavy
    wl_urgent = dp.wl_urgent
    wh_urgent = dp.wh_urgent
    wh_mates = dp.wh_mates
    wl_today_gold = dp.wl_today_gold
    wh_today_gold = dp.wh_today_gold
    wl_ev_direct = dp.wl_ev_direct
    _calc_wh_dir_ev = dp.calc_wh_dir_ev
    wh_ev_direct = dp.wh_ev_direct
    wl_short = dp.wl_short
    wh_short = dp.wh_short
    sun_wl_after_work_gold = dp.sun_wl_after_work_gold
    is_bliz_dp = dp.is_bliz_dp
    park_big_rest_ps = dp.park_big_rest_ps
    park_light_rest_ps = dp.park_light_rest_ps
    out_gold_gain = dp.out_gold_gain
    out_base_stat_ev = dp.out_base_stat_ev
    sun_out_no_mate_short = dp.sun_out_no_mate_short
    sun_rest_no_mate_short = dp.sun_rest_no_mate_short
    rest_check_ps = dp.rest_check_ps
    weekend_rest_opp_pen = dp.weekend_rest_opp_pen
    _build_sunday_pivot_ctx = dp.build_sunday_pivot_ctx
    gasha_profile = dp.gasha_profile
    active_regen_tonight = dp.active_regen_tonight
    rem_regen_after_tonight = dp.rem_regen_after_tonight
    allow_regular_sun_mg = dp.allow_regular_sun_mg
    for w_mode, w_info, w_today_g, w_dir_ev_base, w_lbl, w_is_urg in (
        ("light", work_light, wl_today_gold, wl_ev_direct, wl_short, wl_urgent),
        ("heavy", work_heavy, wh_today_gold, wh_ev_direct, wh_short, wh_urgent),
    ):
        sat_wh_pre_counts: Optional[dict[int, int]] = None
        sat_wh_pre_items: list[dict] = []
        ps_sat_work_start = ps
        gold_sat_work_start = gold
        pre_wh_stat_ev = 0.0
        ps_after_w_raw = ps + w_info["ps_cost"]
        # 仅重度打工(-25体)要求执行后剩余体力 >= 15（即当场 >= 40 体）；若低体但商店有稳药（含 0 金白神特制饮料/精力饮料）
        # 可先喝稳药再重打工，避免被迫放弃周末行动去吃便当/大休！轻度打工(0体)任何体力均可执行。
        if w_info["ps_cost"] < 0 and ps_after_w_raw < 15:
            pre_sat_wh = _find_cheapest_safe_rescue_potions(dp, ps, 40, gold, reason_prefix="周六重打工补体")
            if pre_sat_wh is None:
                continue
            sat_wh_slot_opp = _calc_sat_pre_drink_slot_opp(dp, pre_sat_wh["items"], extra_budget_adj=float(w_today_g))
            if sat_wh_slot_opp > 0.0:
                pre_sat_wh_ns = _find_cheapest_safe_rescue_potions(dp,
                    ps, 40, gold, reason_prefix="周六重打工补体", exclude_arashi_slot=True
                )
                if pre_sat_wh_ns is not None:
                    sl_val = (
                        float(pre_sat_wh.get("stat_ev", 0.0) or 0.0)
                        - (keep_gold_ev(gold) - keep_gold_ev(max(0, gold - pre_sat_wh["cost"])))
                        - sat_wh_slot_opp
                    )
                    ns_val = (
                        float(pre_sat_wh_ns.get("stat_ev", 0.0) or 0.0)
                        - (keep_gold_ev(gold) - keep_gold_ev(max(0, gold - pre_sat_wh_ns["cost"])))
                    )
                    if ns_val >= sl_val:
                        pre_sat_wh = pre_sat_wh_ns
                        sat_wh_slot_opp = 0.0
            ps_sat_work_start = min(ps_cap, ps + pre_sat_wh["ps_gain"])
            gold_sat_work_start = gold - pre_sat_wh["cost"]
            pre_wh_stat_ev = float(pre_sat_wh.get("stat_ev", 0.0) or 0.0) - sat_wh_slot_opp
            ps_after_w_raw = ps_sat_work_start + w_info["ps_cost"]
            w_dir_ev_base = round(
                v_ps_delta(ps, ps_sat_work_start)
                + pre_wh_stat_ev
                + _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=0, start_ps=ps_sat_work_start),
                1,
            )
            w_lbl = f"🛒{pre_sat_wh['str']} + {w_lbl}"
            sat_wh_pre_counts = pre_sat_wh["counts"]
            sat_wh_pre_items = list(pre_sat_wh["items"])

        def _recalc_sat_wh_ev(w_g_in: int, _start_p: int = ps_sat_work_start, _pre_s: float = pre_wh_stat_ev, _has_pre: bool = bool(sat_wh_pre_items)) -> float:
            if _has_pre:
                return round(
                    v_ps_delta(ps, _start_p, extra_w_gain=w_g_in)
                    + _pre_s
                    + _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_g_in, start_ps=_start_p),
                    1,
                )
            return _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_g_in, start_ps=ps)

        route_start_b = len(routes)
        ps_after_w = min(ps_cap, max(0, ps_after_w_raw) + active_regen_tonight) if active_regen_tonight > 0 else ps_after_w_raw
        gold_after_w = gold_sat_work_start + w_today_g
        pot_b = plan_shop_potions(
            ps_after_w,
            gold_after_w,
            regen_ps_bonus=rem_regen_after_tonight,
            exclude_item_counts=sat_wh_pre_counts,
        )
        budget_sun = gold_after_w - pot_b["cost"]
        # 移除旧顶端一刀切硬剪枝，交由全引擎统一凹势函数 V_ps + 动态金价裁决（保留 B1/B2/B3/B4 完整两步竞争）
        # 周六已打工，故周日若托底再打工则恢复 1 倍基础工资且无急招暴富加成；若周六有扭蛋特价（周六未抽扭蛋），则保留至周日！
        blind_ev_b, _ = _eval_sunday_blind_with_dist(dp,
            budget_sun, state, pot_b["ps_dist"],
            base_w_gain=0, sun_work_gold=sun_wl_after_work_gold, gasha_disc=gasha_disc_active,
            work_consumed=True, cap_after_sat=ps_cap, pot_already_bought=True,
            exclude_item_counts=sat_wh_pre_counts,
        )
        ev_b = round(w_dir_ev_base + pot_b["ev"] + blind_ev_b, 1)
        pot_part = f"🛒{pot_b['str']} + " if pot_b["str"] else ""
        # 若周六打工后资金充裕(买完商店道具仍够抽周日盲盒)，显式对比『周日先买商店道具(如全器材熟练+15凑满哨子回体)再抽盲盒』
        inv_b_pre = plan_shop_investments(budget_sun)
        min_gasha_b = 30 if gasha_disc_active else 60
        if inv_b_pre["cost"] > 0 and (budget_sun - inv_b_pre["cost"]) >= min_gasha_b:
            w_gain_bi = inv_b_pre["w_gain"]
            pot_bi = plan_shop_potions(
                ps_after_w,
                gold_after_w - inv_b_pre["cost"],
                extra_w_gain=w_gain_bi,
                exclude_item_counts=sat_wh_pre_counts,
            )
            rem_after_inv_pot = gold_after_w - inv_b_pre["cost"] - pot_bi["cost"]
            if rem_after_inv_pot >= min_gasha_b:
                blind_ev_bi, _ = _eval_sunday_blind_with_dist(dp,
                    rem_after_inv_pot, state, pot_bi["ps_dist"],
                    base_w_gain=w_gain_bi, sun_work_gold=sun_wl_after_work_gold, gasha_disc=gasha_disc_active,
                    work_consumed=True, cap_after_sat=ps_cap, inv_already_bought=True, pot_already_bought=True,
                    exclude_item_counts=sat_wh_pre_counts,
                )
                w_dir_ev_bi = (
                    _recalc_sat_wh_ev(w_gain_bi)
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
                exclude_item_counts=sat_wh_pre_counts,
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
                recalc_b3 = _recalc_sat_wh_ev if w_mode == "heavy" else None
                sun_tot_b3, disp_c_b3, sh_b3 = _eval_regular_sun_mg_total(dp,
                    gold_after_w,
                    ps_after_w,
                    mg_disc_active,
                    after_sat_mg=False,
                    exclude_item_counts=sat_wh_pre_counts,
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
                    pot_b3 = plan_shop_potions(
                        ps_after_w,
                        rem_after_mg_b3 - inv_b3["cost"],
                        extra_w_gain=w_b3,
                        exclude_item_counts=sat_wh_pre_counts,
                    )
                    rem_g_b3 = rem_after_mg_b3 - inv_b3["cost"] - pot_b3["cost"]
                    w_dir_ev_b3 = (
                        _recalc_sat_wh_ev(w_b3)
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
                _recalc_sat_wh_ev(w_b2)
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

        _eval_sat_work_sun_heavy_b5(
            dp,
            routes,
            w_mode,
            w_lbl,
            w_dir_ev_base,
            ps_after_w,
            gold_after_w,
            sat_wh_pre_counts,
            _recalc_sat_wh_ev,
        )

        # B4: 2星百目鬼专属 — 周六先打工攒钱 ➔ 周日留待加训（适合周六训练烂池重刷，或先拿急招/攒钱买药后周日满血加训）
        _append_sunday_train_joint_route(dp, routes, can_doumeki_sun_train,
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
            sat_ev_recalc_fn=_recalc_sat_wh_ev if w_mode == "heavy" else None,
            exclude_item_counts=sat_wh_pre_counts,
        )
        if sat_wh_pre_items:
            for _r_b in routes[route_start_b:]:
                _r_b["sat_pre_items"] = list(sat_wh_pre_items)

def _eval_sat_sun_outing_family(
    dp: _WeekendDpCtx,
    routes: list[dict],
    can_doumeki_sun_train: bool,
) -> None:
    """路线族 D：周六外出野餐/公园划船/后山鹿道，展开 D1~D4 两步路线。"""
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    next_week_trains = dp.next_week_trains
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_potions = dp.plan_shop_potions
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    gasha_disc_active = dp.gasha_disc_active
    mg_disc_active = dp.mg_disc_active
    out_spec_active = dp.out_spec_active
    gasha_disc_tag = dp.gasha_disc_tag
    mg_disc_tag = dp.mg_disc_tag
    sun_spec_mg = dp.sun_spec_mg
    out_mates = dp.out_mates
    rest_mates = dp.rest_mates
    mate_stat_10_ev = dp.mate_stat_10_ev
    sun_wl_keep_gold = dp.sun_wl_keep_gold
    rest_short = dp.rest_short
    is_bliz_dp = dp.is_bliz_dp
    park_big_rest_ps = dp.park_big_rest_ps
    park_light_rest_ps = dp.park_light_rest_ps
    out_gold_gain = dp.out_gold_gain
    out_base_stat_ev = dp.out_base_stat_ev
    out_short = dp.out_short
    rest_check_ps = dp.rest_check_ps
    rest_mate_bond_ev = dp.rest_mate_bond_ev
    weekend_rest_opp_pen = dp.weekend_rest_opp_pen
    _build_sunday_pivot_ctx = dp.build_sunday_pivot_ctx
    gasha_profile = dp.gasha_profile
    allow_regular_sun_mg = dp.allow_regular_sun_mg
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
                _append_sunday_work_routes(dp, routes,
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
                    blind_ev_d2, _ = _eval_sunday_blind_with_dist(dp,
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
                    sun_tot_d3, disp_c_d3, sh_d3 = _eval_regular_sun_mg_total(dp,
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
                        inv_d3, pot_d3, ord_d3 = plan_shop_inv_and_pot(ps_after_r, rem_after_mg_d3, cap_override=ps_cap_sat)
                        rem_g_d3 = max(0, rem_after_mg_d3 - inv_d3["cost"] - pot_d3["cost"])
                        ev_d3 = round(
                            sat_r_ev + sun_mg_ev_d3 + inv_d3["ev"] + pot_d3["ev"] + keep_gold_ev(rem_g_d3, end_ps=pot_d3["final_ps"]),
                            1,
                        )
                        shop_d3_parts = [x for x in ((pot_d3["str"], inv_d3["str"]) if ord_d3 == "pot_first" else (inv_d3["str"], pot_d3["str"])) if x]
                        shop_s_d3 = f"🛒{'+'.join(shop_d3_parts)} + " if shop_d3_parts else ""
                        routes.append({
                            "key": f"sat_{r_key}_sun_mg",
                            "sat_family": "sat_rest",
                            "total_ev": ev_d3,
                            "compact": f"①周六 {r_lbl} ➔ ②周日 {shop_s_d3}{sun_mg_lbl_d3}",
                        })

            # D4: 2星百目鬼专属 — 周六先划船/野餐/后山鹿道补体避险 ➔ 周日满血留待加训（64×4 联合看池机动；划船已消耗时周日不再重复吃双倍特活）
            _append_sunday_train_joint_route(dp, routes, can_doumeki_sun_train,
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

def _eval_sat_sun_doumeki_family(dp: _WeekendDpCtx, routes: list[dict]) -> None:
    """路线族 E：百目鬼周末加训（含低体/精力线先喝稳药变体），展开 E1~E4 两步路线。"""
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    sched_ctx = dp.sched_ctx
    next_week_trains = dp.next_week_trains
    has_weekend_train = dp.has_weekend_train
    scored_sat_trains = dp.scored_sat_trains
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_investments = dp.plan_shop_investments
    plan_shop_potions = dp.plan_shop_potions
    gasha_disc_active = dp.gasha_disc_active
    mg_disc_active = dp.mg_disc_active
    out_spec_active = dp.out_spec_active
    gasha_disc_tag = dp.gasha_disc_tag
    mg_disc_tag = dp.mg_disc_tag
    sun_spec_mg = dp.sun_spec_mg
    sun_wl_keep_gold = dp.sun_wl_keep_gold
    is_bliz_dp = dp.is_bliz_dp
    park_big_rest_ps = dp.park_big_rest_ps
    park_light_rest_ps = dp.park_light_rest_ps
    out_gold_gain = dp.out_gold_gain
    out_base_stat_ev = dp.out_base_stat_ev
    sun_out_no_mate_short = dp.sun_out_no_mate_short
    sun_rest_no_mate_short = dp.sun_rest_no_mate_short
    rest_check_ps = dp.rest_check_ps
    weekend_rest_opp_pen = dp.weekend_rest_opp_pen
    _build_sunday_pivot_ctx = dp.build_sunday_pivot_ctx
    gasha_profile = dp.gasha_profile
    allow_regular_sun_mg = dp.allow_regular_sun_mg
    has_free_stamina_pot_wk = dp.has_free_stamina_pot_wk
    lineup_ps_bonus_thresholds = dp.lineup_ps_bonus_thresholds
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
            if sat_targets and (gold > 0 or has_free_stamina_pot_wk):
                for cand_i, res_sat in enumerate(
                    _collect_safe_pre_drink_candidates(dp, ps, sat_targets, gold)
                ):
                    ps_before_var = min(ps_cap, ps + res_sat["ps_gain"])
                    lifted_non_ps_var = _get_lifted_train_non_ps(dp, t_item, ps_before_var)
                    if lifted_non_ps_var <= base_non_ps_0 + 0.05:
                        continue
                    ps_res_after = max(0, min(ps_cap, ps_before_var + ps_delta))
                    gold_res_after = gold - res_sat["cost"]
                    res_slot_opp = _calc_sat_pre_drink_slot_opp(dp, res_sat["items"])
                    res_base_non_ps = lifted_non_ps_var + res_sat["stat_ev"] - res_slot_opp
                    res_t_ev = round(res_base_non_ps + v_ps_delta(ps, ps_res_after, extra_w_gain=t_w_gain), 1)
                    res_gold_opp = dp.eff_gold_val(gold) - dp.eff_gold_val(max(0, gold_res_after))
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
                _append_sunday_work_routes(dp, routes,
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
                if gold_after_t >= min_gasha_e2:
                    best_ev_e2 = -1e9
                    best_compact_e2 = ""
                    blind_lbl_e2 = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
                    if rem_for_sun_e2 >= min_gasha_e2:
                        blind_ev_e2, piv_e2 = _eval_sunday_blind_with_dist(dp,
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
                                blind_ev_e2i, _ = _eval_sunday_blind_with_dist(dp,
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
                        sun_tot_e3, disp_c_e3, sh_e3 = _eval_regular_sun_mg_total(dp,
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

def _eval_sat_pre_shop_and_refresh(
    dp: _WeekendDpCtx,
    top_route: dict,
    best_act: tuple[int, int],
    sat_single_ev_map: dict[tuple[int, int], float],
) -> list[dict]:
    """周六前置商店清单：买单末日/刷新前夜、周六凑钱解封 0 金送钱礼与加训防炸稳药。"""
    state = dp.state
    shop_ctx = dp.shop_ctx
    gold = dp.gold
    scored_sat_trains = dp.scored_sat_trains
    free_items = dp.free_items
    stamina_items = dp.stamina_items
    scored_gashapon = dp.scored_gashapon
    scored_minigame = dp.scored_minigame
    _is_sat_defer_arashi_slot = dp.is_sat_defer_arashi_slot
    plan_steps = dp.plan_steps
    # 周六(非末周)结构化推荐购物清单：
    # 商店周六➔周日不刷新，常规 0 金属性/送钱道具（含白神 0★ 训练手册/笔记/馈赠与老板的赠礼）及白神 2★ 特供
    # 均默认留到周日与常规货架一趟清完，避免周六多跑一趟商店或误抢周六行动预算/岚山补货槽；
    # 仅以下 3 类周六刚需例外才在周六提醒进店：
    #   1) 龙宫寺免费买单 (state_id=377) 剩最后 1 回合（周六到期，不领次日恢复原价）；
    #   2) 周六行动（如 #82 笔记继承 / 高净收益扭蛋或街机 / 加训救训稳药）当前现金不足，按最小缺口动态解封 0 金送钱礼凑钱；
    #   3) 百目鬼周六加训 (best_act[0]==0) 所需的低体救训稳药或当日生效的 0 金训练增益/设施/器材书。
    _sat_active_states = state.get("active_states") or set()
    _sat_state_rounds = state.get("state_rounds") or {}
    _is_sat_free_spree_last = (377 in _sat_active_states) and (int(_sat_state_rounds.get(377, 1) or 1) <= 1)
    _is_sat_refresh_eve = is_shop_refresh_eve(state)
    _is_sat_train_act = (best_act[0] == 0)
    recommended_shop_buys = []
    sat_free_step_names: list[str] = []
    sat_cash_unlock_names: list[str] = []
    sat_unlocked_gold = 0

    if _is_sat_free_spree_last or _is_sat_refresh_eve:
        for x in free_items:
            recommended_shop_buys.append({
                "id": x["id"],
                "count": x["num"],
                "cat": "free",
                "reason": f"0金免费领取({x['name']})",
            })
            if not _is_sat_refresh_eve:
                sat_free_step_names.append(x["name"])
        _sat_seen_ids = {int(b.get("id", 0) or 0) for b in recommended_shop_buys}
        for v_sp in (shop_ctx.get("value_items") or []):
            if v_sp.get("cat") == "special" and (
                (_is_sat_free_spree_last and int(v_sp.get("price", 0) or 0) == 0)
                or (_is_sat_refresh_eve and gold >= int(v_sp.get("price", 0) or 0))
            ):
                _sp_id = int(v_sp["id"])
                if _sp_id not in _sat_seen_ids:
                    _sat_seen_ids.add(_sp_id)
                    recommended_shop_buys.append({
                        "id": _sp_id,
                        "count": 1,
                        "cat": "special",
                        "price": int(v_sp.get("price", 0) or 0),
                        "reason": f"{'买单末日0金' if _is_sat_free_spree_last else v_sp.get('tag', '白神2★特供')}({v_sp['name']})",
                    })
        # 方案 B：周六 377 买单末日（次日周日价格反弹回原价）抢领全部已通过主求解器估值（unit_ev > 0）的 0 金投资项
        if _is_sat_free_spree_last:
            _zero_inv_counts: dict[int, dict] = {}
            for inv_it in (shop_ctx.get("inv_candidates") or []):
                if int(inv_it.get("price", 0) or 0) != 0 or float(inv_it.get("unit_ev", 0.0) or 0.0) <= 0.0:
                    continue
                inv_id = int(inv_it.get("id", 0) or 0)
                if inv_id <= 0 or inv_id in _sat_seen_ids:
                    continue
                if inv_id not in _zero_inv_counts:
                    _zero_inv_counts[inv_id] = {
                        "id": inv_id,
                        "count": max(1, int(inv_it.get("num", 1) or 1)),
                        "cat": str(inv_it.get("cat") or "stat"),
                        "price": 0,
                        "reason": f"买单末日0金({inv_it.get('name', '')})",
                    }
                else:
                    _zero_inv_counts[inv_id]["count"] += max(1, int(inv_it.get("num", 1) or 1))
            for z_ent in _zero_inv_counts.values():
                _sat_seen_ids.add(z_ent["id"])
                recommended_shop_buys.append(z_ent)
    else:
        if _is_sat_train_act:
            for x in free_items:
                x_meta = get_store_item_meta(int(x.get("id", 0) or 0), state) or {}
                if x_meta.get("cat") in ("buff", "facility", "equip", "bond"):
                    recommended_shop_buys.append({
                        "id": x["id"],
                        "count": x["num"],
                        "cat": "free",
                        "reason": f"0金免费领取({x['name']})",
                    })
                    sat_free_step_names.append(x["name"])

        # 检查周六是否因缺现金卡住高优行动（#82 笔记继承 / 高净 EV 扭蛋或街机 / 加训救训稳药），若是则按最小缺口解封 0 金送钱礼
        sat_cash_deficit = 0
        best_sat_ref_ev = float(sat_single_ev_map.get(best_act, 0.0) or 0.0)
        for g_un in (scored_gashapon or []):
            g_p_u = int(g_un.get("price", 0) or 0)
            if g_p_u <= gold:
                continue
            g_cid_u = int(g_un.get("cfg_id", 0) or 0)
            is_ne_u = (not g_un.get("is_unknown_cfg")) and (
                is_note_egg_cfg_id(g_cid_u, state) or int(g_un.get("base_cfg_id", 0) or 0) == 82
            )
            if is_ne_u:
                sat_cash_deficit = max(sat_cash_deficit, g_p_u - gold)
                break
        if sat_cash_deficit <= 0:
            best_unaff_ev = -1e9
            for g_un in (scored_gashapon or []):
                g_p_u = int(g_un.get("price", 0) or 0)
                g_nev_u = float(g_un.get("net_ev", 0.0) or 0.0)
                if g_p_u > gold and float(g_un.get("ev", 0.0) or 0.0) > 0.0 and g_nev_u > 0.0:
                    if g_nev_u >= best_sat_ref_ev - 15.0 and g_nev_u > best_unaff_ev:
                        best_unaff_ev = g_nev_u
                        sat_cash_deficit = g_p_u - gold
            for m_un in (scored_minigame or []):
                m_p_u = int(m_un.get("price", 0) or 0)
                m_nev_u = float(m_un.get("net_ev", 0.0) or 0.0)
                if m_p_u > gold and m_nev_u > 0.0:
                    if m_nev_u >= best_sat_ref_ev - 15.0 and m_nev_u > best_unaff_ev:
                        best_unaff_ev = m_nev_u
                        sat_cash_deficit = m_p_u - gold
        if sat_cash_deficit <= 0 and _is_sat_train_act and scored_sat_trains and not (top_route.get("sat_pre_items") or []):
            sat_pick_u = next((t for t in scored_sat_trains if t["idx"] == best_act[1]), None)
            if sat_pick_u and int((sat_pick_u.get("cmd") or {}).get("fail_rate", 0) or 0) >= 10:
                safe_all_pots = [x for x in stamina_items if not x.get("is_gamble")]
                if safe_all_pots and not any(int(x.get("price", 0) or 0) <= gold for x in safe_all_pots):
                    min_pot_p = min(int(x.get("price", 0) or 0) for x in safe_all_pots)
                    sat_cash_deficit = max(0, min_pot_p - gold)

        if sat_cash_deficit > 0:
            unlocked_sat_gifts: list[dict] = []
            if is_blizzard_chapter(state):
                unlocked_sat_gifts = pick_blizzard_cash_unlock_gifts(
                    state,
                    sat_cash_deficit,
                    allow_ppa_mixed=True,
                    require_full_cover=True,
                )
            else:
                # 老剧本 ch5：从 free_items 中挑选 0 金送钱礼（1151/1152 老板的赠礼、30015..30021 白神的馈赠）按最小缺口凑钱
                ch5_cash_cands: list[dict] = []
                for x in free_items:
                    iid_c = int(x.get("id", 0) or 0)
                    if iid_c in (1151, 1152):
                        ug_c = 80 if iid_c == 1152 else 50
                        tier_c = 1
                    elif iid_c in SHIRAKAMI_GOLD_GIFT_IDS:
                        ug_c = int(SHIRAKAMI_GOLD_GIFT_GOLD.get(iid_c, 60))
                        tier_c = 2
                    else:
                        continue
                    ch5_cash_cands.append({
                        "id": iid_c,
                        "name": x["name"],
                        "num": max(1, int(x.get("num", 1) or 1)),
                        "unit_gold": ug_c,
                        "tier": tier_c,
                    })
                ch5_cash_cands.sort(key=lambda e: (e["tier"], e["unit_gold"], e["id"]))
                if sum(e["unit_gold"] * e["num"] for e in ch5_cash_cands) >= sat_cash_deficit:
                    rem_c5 = sat_cash_deficit
                    for e in ch5_cash_cands:
                        if rem_c5 <= 0:
                            break
                        take_n = min(e["num"], (rem_c5 + e["unit_gold"] - 1) // e["unit_gold"])
                        if take_n > 0:
                            unlocked_sat_gifts.append({
                                "id": e["id"],
                                "name": e["name"],
                                "count": take_n,
                                "gold_gain": take_n * e["unit_gold"],
                            })
                            rem_c5 -= take_n * e["unit_gold"]
            for ug_it in unlocked_sat_gifts:
                sat_unlocked_gold += int(ug_it.get("gold_gain", 0) or 0)
                recommended_shop_buys.append({
                    "id": ug_it["id"],
                    "count": int(ug_it.get("count", 1) or 1),
                    "cat": "free",
                    "is_cash_unlock": True,
                    "reason": f"周六凑钱({ug_it['name']})",
                })
                sat_cash_unlock_names.append(ug_it["name"])

    if sat_cash_unlock_names:
        plan_steps.insert(0, f"🎁 先领商店 0 金【{'、'.join(sat_cash_unlock_names)}】(周六凑钱)")
    elif sat_free_step_names:
        plan_steps.insert(0, f"🎁 先领商店 0 金【{'、'.join(sat_free_step_names)}】")

    top_sat_pre_items = top_route.get("sat_pre_items") or []
    if top_sat_pre_items:
        recommended_shop_buys.extend(top_sat_pre_items)
    elif best_act[0] == 0 and scored_sat_trains:
        sat_pick = next((t for t in scored_sat_trains if t["idx"] == best_act[1]), None)
        if sat_pick and int((sat_pick.get("cmd") or {}).get("fail_rate", 0) or 0) >= 10:
            eff_sat_gold = gold + sat_unlocked_gold
            safe_sat_pots = [x for x in stamina_items if not x.get("is_gamble") and x["price"] <= eff_sat_gold]
            if _is_sat_defer_arashi_slot and sat_unlocked_gold <= 0:
                # 常规周六带岚山有余槽且未触发周六凑钱时，sat_variants 已按槽位机会成本权衡过占槽药，
                # 兜底仅放行不占槽稳药，避免把 DP 主动放弃的占槽药塞回推荐清单
                safe_sat_pots = [x for x in safe_sat_pots if not _item_consumes_arashi_slot_dp(dp, x)]
            if safe_sat_pots:
                safe_sat_pots.sort(
                    key=lambda x: (
                        1 if _item_consumes_arashi_slot_dp(dp, x) else 0,
                        int(x.get("price", 0) or 0),
                        -int(x.get("ps", 0) or 0),
                    )
                )
                sp = safe_sat_pots[0]
                recommended_shop_buys.append({
                    "id": sp["id"],
                    "count": 1,
                    "cat": "stamina",
                    "price": int(sp.get("price", 0) or 0),
                    "reason": f"周六加训低体防炸({sp['name']})",
                })
    return recommended_shop_buys

def _solve_sat_sun_dp(dp: _WeekendDpCtx) -> dict:
    """常规周六×周日双步 DP 主调度：依次展开路线族 A/C/B/D/E 并生成周六首选与前置购物清单。"""
    routes: list[dict] = []
    can_doumeki_sun_train = dp.has_weekend_train and has_doumeki_star2(dp.state)
    _eval_sat_sun_gasha_family(dp, routes, can_doumeki_sun_train)
    _eval_sat_sun_arcade_family(dp, routes, can_doumeki_sun_train)
    _eval_sat_sun_work_family(dp, routes, can_doumeki_sun_train)
    _eval_sat_sun_outing_family(dp, routes, can_doumeki_sun_train)
    _eval_sat_sun_doumeki_family(dp, routes)

    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    scored_sat_trains = dp.scored_sat_trains
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    best_gasha = dp.best_gasha
    best_mg = dp.best_mg
    out_mates = dp.out_mates
    rest_mates = dp.rest_mates
    mate_stat_10_ev = dp.mate_stat_10_ev
    wl_today_gold = dp.wl_today_gold
    wh_today_gold = dp.wh_today_gold
    wl_ev_direct = dp.wl_ev_direct
    wh_ev_direct = dp.wh_ev_direct
    wl_short = dp.wl_short
    park_big_rest_ps = dp.park_big_rest_ps
    park_light_rest_ps = dp.park_light_rest_ps
    out_gold_gain = dp.out_gold_gain
    out_base_stat_ev = dp.out_base_stat_ev
    rest_mate_bond_ev = dp.rest_mate_bond_ev
    weekend_rest_opp_pen = dp.weekend_rest_opp_pen
    plan_steps = dp.plan_steps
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

    headline = f"👑 首选(两天EV:{_to_net_ev(dp, top_route['total_ev']):.0f})：{top_route['compact']}"
    alt_compact = ""
    alt_diff_ev = 0.0
    if alt_route:
        diff_ev = top_route["total_ev"] - alt_route["total_ev"]
        alt_compact = alt_route["compact"]
        alt_diff_ev = round(diff_ev, 1)
        plan_steps.append(
            f"🥈 备选(两天EV:{_to_net_ev(dp, alt_route['total_ev']):.0f}, -{diff_ev:.0f}{'·≈打平,按喜好选' if diff_ev <= 2.0 else ''})：{alt_route['compact']}"
        )

    # 汇总周六各动作当步单独净 EV（统一含当步金币机会成本/收益变动，消除扭蛋/街机毛 EV vs 打工净 EV 量纲混排）
    ps_cap_sat_s = max(ps_cap, int(ps))
    sat_single_ev_map: dict[tuple[int, int], float] = {}
    if best_gasha:
        sat_single_ev_map[(6, 17)] = round(float(best_gasha["net_ev"]), 1)
    if best_mg:
        sat_single_ev_map[(3, 6)] = round(float(best_mg["net_ev"]), 1)
    sat_single_ev_map[(8, 19)] = round(
        wl_ev_direct + (dp.eff_gold_val(gold + wl_today_gold) - dp.eff_gold_val(gold)),
        1,
    )
    sat_single_ev_map[(8, 20)] = round(
        wh_ev_direct + (dp.eff_gold_val(gold + wh_today_gold) - dp.eff_gold_val(gold)),
        1,
    )
    _r_gain_s = min(park_big_rest_ps + rest_mates * 20, max(0, ps_cap_sat_s - ps))
    sat_single_ev_map[(1, 14)] = round(
        v_ps_delta(ps, min(ps_cap_sat_s, ps + _r_gain_s)) + rest_mates * rest_mate_bond_ev - weekend_rest_opp_pen,
        1,
    )
    _o_gain_s = min(park_light_rest_ps, max(0, ps_cap_sat_s - ps))
    _o_gold_ev_s = (dp.eff_gold_val(gold + out_gold_gain) - dp.eff_gold_val(gold)) if out_gold_gain > 0 else 0.0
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
                "net_total_ev": _to_net_ev(dp, r_item["total_ev"]),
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
    recommended_shop_buys = _eval_sat_pre_shop_and_refresh(dp, top_route, best_act, sat_single_ev_map)
    return {
        "headline": headline,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "best_act": best_act,
        "best_ev": best_ev,
        "best_compact": best_compact,
        "recommended_shop_buys": recommended_shop_buys,
    }

# =============================================================================
# 阶段 D：平日特惠扭蛋与周日/R48 末动清仓单步求解器
# =============================================================================

def _solve_special_event_gasha(dp: _WeekendDpCtx) -> dict:
    """平日经理老虎机弹出的强制特惠扭蛋三选一比价求解。"""
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    keep_gold_ev = dp.keep_gold_ev
    base_keep_gold_ev = dp.base_keep_gold_ev
    scored_gashapon = dp.scored_gashapon
    base_regen_ps_bonus = dp.base_regen_ps_bonus
    plan_steps = dp.plan_steps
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
                f"🥈 备选(EV:{_to_net_ev(dp, sun_options[1]['total_ev']):.0f}, -{alt_diff_ev:.0f})：{alt_compact}"
            )
        headline = f"👑 首选(EV:{_to_net_ev(dp, best_ev):.0f})：{best_compact}"
        act_ev_map[(6, 17)] = {
            "total_ev": best_ev,
            "net_total_ev": _to_net_ev(dp, best_ev),
            "compact": best_compact,
        }
    recommended_shop_buys = []
    return {
        "headline": headline,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "best_act": best_act,
        "best_ev": best_ev,
        "best_compact": best_compact,
        "recommended_shop_buys": recommended_shop_buys,
    }

def _calc_arashi_restock_count_dist(
    stk: int,
    cur_r: int,
    max_steps: int,
    *,
    first_guar: bool,
    base_prob: float,
) -> dict[int, float]:
    """
    精确马尔可夫递推：购买货架 `stk` 份初版库存并持续追买补出件，
    返回额外补货总件数 `add_r in 0..max_steps` 的精确概率分布（与实机逐件独立掷骰同构）。
    """
    if stk <= 0 or max_steps <= 0:
        return {0: 1.0}
    dist: dict[tuple[int, int], float] = {(stk, 0): 1.0}
    done: dict[int, float] = {}
    while dist:
        nxt: dict[tuple[int, int], float] = {}
        for (rem_s, add_r), pr in dist.items():
            if rem_s <= 0 or add_r >= max_steps:
                done[add_r] = done.get(add_r, 0.0) + pr
                continue
            p_hit = 1.0 if ((cur_r + add_r) == 0 and first_guar) else base_prob
            if p_hit > 0.0:
                nxt[(rem_s, add_r + 1)] = nxt.get((rem_s, add_r + 1), 0.0) + pr * p_hit
            if p_hit < 1.0:
                nxt[(rem_s - 1, add_r)] = nxt.get((rem_s - 1, add_r), 0.0) + pr * (1.0 - p_hit)
        dist = nxt
    return done


def _calc_final_clearance_arashi_restock_ev(dp: _WeekendDpCtx, clearance_res: dict) -> float:
    """
    计算终局 R49 清仓买完当前货架后，利用剩余现金 rem_gold 触发 1041 岚山吟子剩余补货槽的额外期望 EV：
    - 严格仅消耗 rem_gold（终局留金机会成本为 0），且总补货次数受限于 rem_total (<=6) 与单品上限；
    - 同步复用 shop_core.sim_arashiyama_restock_step_evs（雪原 uses_store_ppa 严格加算 + 92% 近顶裁剪），
      杜绝雪原加算项按乘算高估补货 EV。
    """
    state = dp.state
    strategy = getattr(dp, "strategy", None)
    if not isinstance(clearance_res, dict):
        return 0.0
    rem_g_ar = max(0, int(clearance_res.get("rem_gold", 0) or 0))
    if rem_g_ar <= 0:
        return 0.0
    ar_prof = get_arashiyama_restock_profile(state)
    slots_left = int(ar_prof.get("rem_total", 0) or 0)
    if not ar_prof.get("active") or slots_left <= 0:
        return 0.0
    base_p_ar = float(ar_prof.get("base_prob", 0.75) or 0.75)
    first_guar_ar = bool(ar_prof.get("first_guaranteed", False))
    per_cap_ar = int(ar_prof.get("per_item_cap", 2) or 2)
    restock_tbl_ar = ar_prof.get("restock_tbl") or {}

    item_chains: list[list[tuple[int, int, float]]] = []
    for it_ar in (clearance_res.get("items") or []):
        if it_ar.get("kind") != "stat" or not it_ar.get("is_restockable"):
            continue
        p_ar = int(it_ar.get("price", 0) or 0)
        if p_ar <= 0 or p_ar > rem_g_ar:
            continue
        stk_ar = max(1, int(it_ar.get("count", 1) or 1))
        u_ev_ar = float(it_ar.get("ev", 0.0) or 0.0) / float(stk_ar)
        if u_ev_ar <= 0.0:
            continue
        iid_ar = int(it_ar.get("id", 0) or 0)
        cur_r_ar = int(restock_tbl_ar.get(iid_ar, 0) or 0)
        max_steps_ar = min(slots_left, max(0, per_cap_ar - cur_r_ar), rem_g_ar // p_ar)
        if max_steps_ar <= 0:
            continue
        obs_pct_ar = get_shelf_item_restock_effect_pct(iid_ar, state)
        raw_base_ar = u_ev_ar / (1.0 + obs_pct_ar / 100.0) if obs_pct_ar > 0 else u_ev_ar
        step_evs_ar = sim_arashiyama_restock_step_evs(
            iid_ar,
            raw_base_ar,
            cur_r_ar,
            max_steps_ar,
            stk_ar,
            ar_prof,
            state,
            strategy=strategy,
            is_final=True,
            obs_pct=obs_pct_ar,
            cur_unit_ev=u_ev_ar,
        )
        dist_ar = _calc_arashi_restock_count_dist(
            stk_ar, cur_r_ar, max_steps_ar, first_guar=first_guar_ar, base_prob=base_p_ar
        )
        chain_ar: list[tuple[int, int, float]] = [(0, 0, 0.0)]
        acc_ev_ar = 0.0
        for step_i in range(1, max_steps_ar + 1):
            p_reach = sum(pr for cnt_k, pr in dist_ar.items() if cnt_k >= step_i)
            step_ev_ar = step_evs_ar[step_i - 1] if step_i - 1 < len(step_evs_ar) else raw_base_ar
            acc_ev_ar += p_reach * step_ev_ar
            chain_ar.append((step_i, step_i * p_ar, acc_ev_ar))
        if len(chain_ar) > 1:
            item_chains.append(chain_ar)

    if not item_chains:
        return 0.0

    dp_ar: list[dict[int, float]] = [{} for _ in range(slots_left + 1)]
    dp_ar[0][0] = 0.0
    for chain_ar in item_chains:
        nxt_dp_ar: list[dict[int, float]] = [dict(layer) for layer in dp_ar]
        for used_s in range(slots_left + 1):
            if not dp_ar[used_s]:
                continue
            for add_s, add_c, add_ev in chain_ar[1:]:
                ns = used_s + add_s
                if ns > slots_left:
                    continue
                tgt_layer = nxt_dp_ar[ns]
                for sp_g, cur_ev_dp in dp_ar[used_s].items():
                    nc = sp_g + add_c
                    if nc > rem_g_ar:
                        continue
                    nev = cur_ev_dp + add_ev
                    if nev > tgt_layer.get(nc, -1.0):
                        tgt_layer[nc] = nev
        dp_ar = nxt_dp_ar

    best_extra_ar = 0.0
    for layer in dp_ar:
        for val in layer.values():
            if val > best_extra_ar:
                best_extra_ar = val
    return round(best_extra_ar, 1)


def _get_r49_raw_clearance(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    avail_gold: int,
    init_props: Optional[dict] = None,
) -> dict:
    """复用同拍 R48 终局清仓原结果缓存，避免 _plan_r48_final_shop 与先探补货闸门重复跑 DFS。"""
    ag = max(0, int(avail_gold))
    if init_props is None:
        cached = fctx.r49_raw_clr_cache.get(ag)
        if cached is not None:
            return cached
        res = plan_final_match_shop_clearance(
            dp.state, dp.strategy, avail_gold=ag, init_props=None, eval_cache=fctx.r49_clr_eval_cache
        )
        fctx.r49_raw_clr_cache[ag] = res
        return res
    return plan_final_match_shop_clearance(dp.state, dp.strategy, avail_gold=ag, init_props=init_props)


def _build_r48_joint_arashi_base(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    ar_prof: dict,
    *,
    init_props: Optional[dict] = None,
    min_full_gold: int = 50000,
) -> Optional[dict]:
    """预计算与当前预算无关的货架商品、岚山逐阶补货 EV、联合结局分布与价格 GCD。"""
    if init_props is None and fctx.r49_joint_base_cache is not None:
        return fctx.r49_joint_base_cache
    state = dp.state
    strategy = dp.strategy
    slots_left = int(ar_prof.get("rem_total", 0) or 0)
    if init_props is None:
        if fctx.r49_full_clr_cache is None:
            fctx.r49_full_clr_cache = plan_final_match_shop_clearance(
                state, strategy, avail_gold=50000, init_props=None, eval_cache=fctx.r49_clr_eval_cache
            )
        clr_full = fctx.r49_full_clr_cache
    else:
        clr_full = plan_final_match_shop_clearance(
            state, strategy, avail_gold=max(int(min_full_gold), 50000), init_props=init_props
        )

    base_p_ar = float(ar_prof.get("base_prob", 0.75) or 0.75)
    first_guar_ar = bool(ar_prof.get("first_guaranteed", False))
    per_cap_ar = int(ar_prof.get("per_item_cap", 2) or 2)
    restock_tbl_ar = ar_prof.get("restock_tbl") or {}

    paid_items: list[dict] = []
    for it_f in (clr_full.get("items") or []):
        if it_f.get("kind") not in ("stat", "special"):
            continue
        p_f = int(it_f.get("price", 0) or 0)
        stk_f = max(1, int(it_f.get("count", 1) or 1))
        tot_ev_f = float(it_f.get("ev", 0.0) or 0.0)
        if p_f <= 0 or tot_ev_f <= 0.0:
            continue
        u_ev_f = tot_ev_f / float(stk_f)
        iid_f = int(it_f.get("id", 0) or 0)
        is_rst = bool(it_f.get("is_restockable", False))
        cur_r_f = int(restock_tbl_ar.get(iid_f, 0) or 0)
        max_steps_f = min(slots_left, max(0, per_cap_ar - cur_r_f)) if is_rst else 0
        step_evs_f: list[float] = []
        dist_f: dict[int, float] = {0: 1.0}
        if max_steps_f > 0:
            obs_pct_f = get_shelf_item_restock_effect_pct(iid_f, state)
            raw_base_f = u_ev_f / (1.0 + obs_pct_f / 100.0) if obs_pct_f > 0 else u_ev_f
            step_evs_f = sim_arashiyama_restock_step_evs(
                iid_f,
                raw_base_f,
                cur_r_f,
                max_steps_f,
                stk_f,
                ar_prof,
                state,
                strategy=strategy,
                cur_props=init_props,
                is_final=True,
                obs_pct=obs_pct_f,
                cur_unit_ev=u_ev_f,
            )
            dist_f = _calc_arashi_restock_count_dist(
                stk_f, cur_r_f, max_steps_f, first_guar=first_guar_ar, base_prob=base_p_ar
            )
        paid_items.append({
            "id": iid_f,
            "price": p_f,
            "stk": stk_f,
            "u_ev": u_ev_f,
            "max_steps": max_steps_f,
            "step_evs": step_evs_f,
            "dist": dist_f,
            "rank_key": (
                (step_evs_f[0] / float(p_f)) if step_evs_f else 0.0,
                step_evs_f[0] if step_evs_f else 0.0,
                u_ev_f / float(p_f),
            ),
        })

    restock_indices = [
        idx for idx, x in enumerate(paid_items) if x["max_steps"] > 0 and x["step_evs"]
    ]
    if not restock_indices:
        bundle = {"empty": True}
        if init_props is None:
            fctx.r49_joint_base_cache = bundle
        return bundle

    restock_indices.sort(key=lambda idx: paid_items[idx]["rank_key"], reverse=True)
    top_indices = restock_indices[:3]
    tail_indices = set(restock_indices[3:])

    g_gcd = 0
    for x in paid_items:
        g_gcd = math.gcd(g_gcd, int(x["price"]))
    g_gcd = max(1, g_gcd)

    outcomes: list[tuple[float, dict[int, int], int]] = [(1.0, {}, slots_left)]
    for t_idx in top_indices:
        dist_t = paid_items[t_idx]["dist"]
        nxt_outcomes: list[tuple[float, dict[int, int], int]] = []
        for pr_o, k_map_o, rem_s_o in outcomes:
            if rem_s_o <= 0:
                new_m = dict(k_map_o)
                new_m[t_idx] = 0
                nxt_outcomes.append((pr_o, new_m, 0))
                continue
            merged_k: dict[int, float] = {}
            for k_val, p_val in dist_t.items():
                k_eff = min(k_val, rem_s_o)
                merged_k[k_eff] = merged_k.get(k_eff, 0.0) + p_val
            for k_eff, p_m in merged_k.items():
                new_m = dict(k_map_o)
                new_m[t_idx] = k_eff
                nxt_outcomes.append((pr_o * p_m, new_m, rem_s_o - k_eff))
        outcomes = nxt_outcomes

    bundle = {
        "empty": False,
        "paid_items": paid_items,
        "tail_indices": tail_indices,
        "g_gcd": g_gcd,
        "outcomes": outcomes,
    }
    if init_props is None:
        fctx.r49_joint_base_cache = bundle
    return bundle


def _eval_r48_joint_clearance_with_arashi(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    avail_gold: int,
    clr_det: dict,
    init_props: Optional[dict] = None,
) -> tuple[float, float]:
    """
    R48 终局清仓 × 岚山补货联合精确期望估值：
    1. 彻底消除「先让 plan_final_match_shop_clearance 贪心塞进低 EV 酸奶，再拿余金算补货」导致的
       高优大货补货预算被杂货挤占失真（如 545/565 金卡死 100 金扭蛋与 80 金街机）；
    2. 对 Top-3 高单槽 EV/金 可补货商品按真实逐件掷骰分布枚举联合补货结局 (k_1..k_m)，
       在每个具体结局下按真实可用现金做精确链式背包，完整体现「前一件断链省下的钱顺延给下家」，
       杜绝按最坏满额扣费导致的重打工边际收益虚高；
    3. 全程复用 shop_core.sim_arashiyama_restock_step_evs 精确雪原加算与近顶衰减公式。
    """
    det_ev = round(float(clr_det.get("ev", 0.0) or 0.0), 1)
    state = dp.state
    ar_prof = get_arashiyama_restock_profile(state)
    slots_left = int(ar_prof.get("rem_total", 0) or 0)
    if not ar_prof.get("active") or slots_left <= 0:
        return det_ev, 0.0

    ag = max(0, int(avail_gold))
    free_gold_bonus = int(clr_det.get("free_gold_bonus", 0) or 0)
    eff_ag = ag + free_gold_bonus
    if eff_ag <= 0:
        return det_ev, 0.0

    base = _build_r48_joint_arashi_base(
        dp, fctx, ar_prof, init_props=init_props, min_full_gold=ag
    )
    if not base or base.get("empty"):
        return det_ev, 0.0

    paid_items = base["paid_items"]
    tail_indices = base["tail_indices"]
    g_gcd = int(base["g_gcd"])
    outcomes = base["outcomes"]

    # 保留 0 金免费正向收益与已触发的买 5/15/30/60 里程碑赠礼 EV
    ev_zero_free = sum(
        float(x.get("ev", 0.0) or 0.0)
        for x in (clr_det.get("items") or [])
        if int(x.get("price", 0) or 0) == 0
    )
    ev_items_det = sum(float(x.get("ev", 0.0) or 0.0) for x in (clr_det.get("items") or []))
    gift_ev_det = max(0.0, float(clr_det.get("ev", 0.0) or 0.0) - ev_items_det)

    cap_u = eff_ag // g_gcd

    # 预计算每件商品的基础前缀链 (cost_u, ev)
    base_chains: list[list[tuple[int, float]]] = []
    for x in paid_items:
        pu = int(x["price"]) // g_gcd
        stk = int(x["stk"])
        u_ev = float(x["u_ev"])
        ch = [(0, 0.0)]
        for c_i in range(1, stk + 1):
            cu = c_i * pu
            if cu > cap_u:
                break
            ch.append((cu, c_i * u_ev))
        base_chains.append(ch)

    exp_paid_ev = 0.0
    for pr_o, k_map_o, rem_s_o in outcomes:
        if pr_o <= 1e-9:
            continue
        dp_v = [0.0] * (cap_u + 1)
        for idx_i, x in enumerate(paid_items):
            ch_i = list(base_chains[idx_i])
            pu = int(x["price"]) // g_gcd
            stk = int(x["stk"])
            u_ev = float(x["u_ev"])
            k_eff = int(k_map_o.get(idx_i, 0) or 0)
            if k_eff > 0 and stk * pu <= cap_u:
                acc_e = stk * u_ev
                for s_i in range(1, k_eff + 1):
                    cu = (stk + s_i) * pu
                    if cu > cap_u:
                        break
                    acc_e += float(x["step_evs"][s_i - 1])
                    ch_i.append((cu, acc_e))
            elif idx_i in tail_indices and rem_s_o > 0 and stk * pu <= cap_u:
                tail_steps = min(rem_s_o, int(x["max_steps"]))
                acc_e = stk * u_ev
                for s_i in range(1, tail_steps + 1):
                    cu = (stk + s_i) * pu
                    if cu > cap_u:
                        break
                    p_reach = sum(pr_d for cnt_k, pr_d in x["dist"].items() if cnt_k >= s_i)
                    acc_e += p_reach * float(x["step_evs"][s_i - 1])
                    ch_i.append((cu, acc_e))
            if len(ch_i) <= 1:
                continue
            nxt_dp = list(dp_v)
            for cu, ev_c in ch_i[1:]:
                for g_u in range(cap_u - cu, -1, -1):
                    cand_v = dp_v[g_u] + ev_c
                    if cand_v > nxt_dp[g_u + cu]:
                        nxt_dp[g_u + cu] = cand_v
            dp_v = nxt_dp
        exp_paid_ev += pr_o * dp_v[cap_u]

    joint_tot = max(det_ev, round(exp_paid_ev + ev_zero_free + gift_ev_det, 1))
    arashi_extra = round(max(0.0, joint_tot - det_ev), 1)
    return joint_tot, arashi_extra


def _plan_r48_final_shop(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    avail_gold: int,
    init_props: Optional[dict] = None,
) -> dict:
    """
    雪原大师 ch6 R48 跨日进入 R49 决赛前终店仍开放：所有候选动作（扭蛋/街机/轻重打工/末训）
    统一复用终局清仓背包 × 岚山补货联合精确期望估值；老东部 ch5 维持 plan_final_shop_stats 零漂移。
    """
    state = dp.state
    strategy = dp.strategy
    plan_final_shop_stats = dp.plan_final_shop_stats
    final_store_persists_r49 = fctx.final_store_persists_r49
    _r49_clr_cache = fctx.r49_clr_cache
    if not final_store_persists_r49:
        return plan_final_shop_stats(avail_gold, init_props=init_props)
    ag = max(0, int(avail_gold))
    if init_props is None and ag in _r49_clr_cache:
        return _r49_clr_cache[ag]
    clr = _get_r49_raw_clearance(dp, fctx, ag, init_props=init_props)
    tot_ev, arashi_ev = _eval_r48_joint_clearance_with_arashi(dp, fctx, ag, clr, init_props=init_props)
    paid_parts: list[str] = []
    buy_items: list[dict] = []
    for it_c in (clr.get("items") or []):
        if it_c.get("kind") != "stat":
            continue
        cnt_c = max(1, int(it_c.get("count", 1) or 1))
        cnt_s = f"×{cnt_c}" if cnt_c > 1 else ""
        tag_c = str(it_c.get("tag") or "")
        if cnt_c > 1 and tag_c:
            real_tot_c = int(round(float(it_c.get("real_gain", 0.0) or 0.0)))
            disp_tag = f"单件{tag_c}·共实+{real_tot_c}" if real_tot_c > 0 else f"单件{tag_c}"
        else:
            disp_tag = tag_c
        paid_parts.append(f"{it_c['name']}{cnt_s}" + (f"({disp_tag})" if disp_tag else ""))
        buy_items.append({
            "id": int(it_c["id"]),
            "count": cnt_c,
            "cat": "stat",
            "reason": f"末周清仓({disp_tag})" if disp_tag else "末周清仓",
        })
    if arashi_ev >= 5.0:
        paid_parts.append("岚山补货")
    res_d = {
        "str": "+".join(paid_parts),
        "cost": int(clr.get("cost", 0) or 0),
        "ev": tot_ev,
        "arashi_ev": arashi_ev,
        "items": buy_items,
    }
    if init_props is None:
        _r49_clr_cache[ag] = res_d
    return res_d

def _has_zero_gold_pure_pot(fctx: _FinalStepCtx, pot_res: dict) -> bool:
    return any(int(x.get("id", 0) or 0) in fctx.zero_gold_pure_pot_map for x in (pot_res.get("items") or []))


def _should_defer_w1_sun_wh_pot(dp: _WeekendDpCtx, fctx: _FinalStepCtx, pot_res: dict) -> bool:
    if _has_zero_gold_pure_pot(fctx, pot_res):
        return True
    if not dp.is_bliz_dp:
        return False
    arashi_prof = get_arashiyama_restock_profile(dp.state)
    if not (arashi_prof.get("active") and int(arashi_prof.get("rem_total", 0)) > 0):
        return False
    return any(
        str(x.get("cat") or "") == "stamina" and not bool(x.get("is_gamble", False))
        for x in (pot_res.get("items") or [])
    )

def _split_w1_deferred_pots(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    pot_res: dict,
    *, allow_defer: bool = True,
) -> tuple[list[dict], str, str]:
    """
    W1 周日商店跨周保留：非当日行动前置刚需的 0 金纯回体药与常规回体药均不催在周日当场下单
    （防下周一事件送体溢体、防雪原餐车升级前提前消耗 PPA 药水、防提前抢占岚山补货槽），
    保留全额下周蓄水 EV 并统一标注「下周一🛒...」。
    """
    stamina_items = dp.stamina_items
    _defer_w1_free_pure_pot = fctx.defer_w1_free_pure_pot
    _zero_gold_pure_pot_map = fctx.zero_gold_pure_pot_map
    items_p = list(pot_res.get("items") or [])
    if not (allow_defer and _defer_w1_free_pure_pot and items_p):
        return items_p, str(pot_res.get("str") or ""), ""
    now_items: list[dict] = []
    now_parts: list[str] = []
    defer_parts: list[str] = []
    for it_p in items_p:
        pid = int(it_p.get("id", 0) or 0)
        cnt = max(1, int(it_p.get("count", 1) or 1))
        cnt_s = f"×{cnt}" if cnt > 1 else ""
        st_m = next((s for s in stamina_items if int(s["id"]) == pid), None)
        z_meta = _zero_gold_pure_pot_map.get(pid)
        should_defer_pot = (z_meta is not None) or (
            st_m is not None and not bool(st_m.get("is_gamble", False))
        )
        if should_defer_pot:
            src_m = z_meta if z_meta is not None else st_m
            ps_m = int(src_m.get("ps", 0)) if src_m else 0
            nm_d = src_m["name"] if src_m else f"药水#{pid}"
            defer_parts.append(f"{nm_d}{cnt_s}(+{ps_m * cnt}体)" if ps_m > 0 else f"{nm_d}{cnt_s}")
        else:
            now_items.append(it_p)
            nm = st_m["name"] if st_m else f"药水#{pid}"
            ps_m = int(st_m.get("ps", 0)) if st_m else 0
            now_parts.append(f"{nm}{cnt_s}(+{ps_m * cnt}体)" if ps_m > 0 else f"{nm}{cnt_s}")
    if not defer_parts:
        return items_p, str(pot_res.get("str") or ""), ""
    return now_items, "+".join(now_parts), "+".join(defer_parts)

def _eval_final_step_gasha(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    sun_options: list[dict],
) -> None:
    """末动子段：周日/末周扭蛋（含连抽尾值、W1 延迟买药与 R49 跨日清仓）。"""
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    is_weekday_outing = dp.is_weekday_outing
    keep_gold_ev = dp.keep_gold_ev
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    scored_gashapon = dp.scored_gashapon
    gasha_disc_active = dp.gasha_disc_active
    gasha_disc_tag = dp.gasha_disc_tag
    store_persists_after_sun = dp.store_persists_after_sun
    gasha_profile = dp.gasha_profile
    base_regen_ps_bonus = dp.base_regen_ps_bonus
    arch_key_dp = dp.arch_key_dp
    final_store_persists_r49 = fctx.final_store_persists_r49
    for g_item in scored_gashapon:
        if gold >= g_item["price"]:
            g_inst_g = int(g_item.get("instant_gold", 0) or 0)
            g_ps_s = int(g_item.get("ps_gain", 0) or 0)
            g_regen_s = max(base_regen_ps_bonus, int(g_item.get("regen_ps_bonus", 0) or 0))
            # 第 2~6 周点完周日扭蛋立即切下周一刷新商店，实操买店只能动用点击扭蛋前现钱 shop_bud_g = gold - price，
            # 不能把尚未到账的 instant_gold(+300金) 提前花在本周商店（仅用于 extra_gold_after 边际金价与终态留金）
            shop_bud_g = gold - g_item["price"]
            w_gain_g = estimate_gasha_whistle_gain(int(g_item["cfg_id"]), state)
            g_cap_s = max(ps_cap, int(g_item.get("ps_cap_after", ps_cap)))
            # 周日/野上单步抽 #82/#1082/#11082 彩蛋笔记后，剩余金币自动按 note_egg_bought=True 解除 120 金底仓高金价拦截
            note_ovr_sun = True if (is_note_egg_cfg_id(int(g_item.get("cfg_id", 0) or 0), state) or is_note_egg_exhausted(state)) else None
            if g_ps_s < 0:
                # 周日扣体扭蛋 (#1119~1124)：周日买完扭蛋即切下周一刷新商店，实操只能「先买药(受上限截断) ➔ 再点扣体扭蛋」
                inv_g, pot_s, ord_g = plan_shop_inv_and_pot(
                    ps,
                    shop_bud_g,
                    base_w_gain=w_gain_g,
                    cap_override=g_cap_s,
                    post_ps_delta=g_ps_s,
                    extra_gold_after=g_inst_g,
                    note_egg_bought=note_ovr_sun,
                )
            else:
                ps_after_g = max(0, min(g_cap_s, ps + g_ps_s))
                inv_g, pot_s, ord_g = plan_shop_inv_and_pot(
                    ps_after_g,
                    shop_bud_g,
                    base_w_gain=w_gain_g,
                    cap_override=g_cap_s,
                    regen_ps_bonus=g_regen_s,
                    extra_gold_after=g_inst_g,
                    note_egg_bought=note_ovr_sun,
                )
            rem_shop_g = max(0, shop_bud_g - inv_g["cost"] - pot_s["cost"])
            stat_s = _plan_r48_final_shop(dp, fctx, rem_shop_g)
            rem_after_stat_g = rem_shop_g - stat_s["cost"]
            left_g = rem_after_stat_g + g_inst_g
            end_ps_g = max(0, min(g_cap_s, int(pot_s["final_ps"]) + g_regen_s))
            chain_addon_sun_ev = 0.0
            # 实机日志实锤买蛋金币（如 #10151/+1082）当场入账，紧接着即可用于后续羽濑川/春澄连抽（商店仍严守买前现钱 shop_bud_g 防透支）
            chain_avail_sun = rem_after_stat_g + g_inst_g
            if arch_key_dp == "gacha" and gasha_profile.get("chain_probs") and chain_avail_sun > 0:
                ch_ev_s, ch_cost_s = eval_gacha_chain_addon(
                    chain_avail_sun,
                    state,
                    strategy,
                    keep_gold_ev,
                    gasha_profile,
                    gasha_disc=gasha_disc_active,
                    note_egg_bought=note_ovr_sun,
                    is_sunday=(not is_weekday_outing),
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
            pot_s_now_items, pot_s_now_str, pot_s_defer_str = _split_w1_deferred_pots(dp, fctx, pot_s, allow_defer=(g_ps_s >= 0))
            shop_pre_parts_g = (pot_s_now_str, inv_g["str"], stat_s["str"]) if ord_g == "pot_first" else (inv_g["str"], pot_s_now_str, stat_s["str"])
            shop_pre = " + ".join(x for x in shop_pre_parts_g if x)
            pot_txt = f"🛒{shop_pre} + " if shop_pre else ""
            g_prefix = f"🎰{gasha_disc_tag}抽扭蛋" if gasha_disc_active else "🎰抽扭蛋"
            defer_g_sfx = f" + 下周一🛒{pot_s_defer_str}" if pot_s_defer_str else ""
            compact_g = f"{pot_txt}{g_prefix}{g_item['desc']}{defer_g_sfx}"
            buys_g = (pot_s_now_items + list(inv_g["items"]) if ord_g == "pot_first" else list(inv_g["items"]) + pot_s_now_items) + list(stat_s["items"])
            # 2026-12-29 扭蛋流单日/末周连抽留金竞争（R40 野上平日 / R42 周日 / R48 末周周六实盘校准）：
            # 严禁让 inv_g（商店常规属性秘籍）或 _plan_r48_final_shop 先把全部现钱买光（0.50~0.85 EV/金）
            # 而饿死羽濑川/春澄连抽（营9可达 2.0~4.5 EV/金）；构造「连抽优先、余款买店（R48 跨日则连抽后
            # 尾款留至 R49 决赛前清仓）」候选 B 与方案 A 严格同标尺竞价取优。
            chain_avail_full = max(0, shop_bud_g - pot_s["cost"]) + g_inst_g
            if (
                arch_key_dp == "gacha"
                and gasha_profile.get("chain_probs")
                and (inv_g["cost"] + stat_s["cost"]) > 0
                and chain_avail_full > 0
            ):
                ch_ev_b, ch_cost_b = eval_gacha_chain_addon(
                    chain_avail_full,
                    state,
                    strategy,
                    keep_gold_ev,
                    gasha_profile,
                    gasha_disc=gasha_disc_active,
                    note_egg_bought=note_ovr_sun,
                    is_sunday=(not is_weekday_outing),
                )
                ch_cost_bi = min(chain_avail_full, int(round(ch_cost_b)))
                if ch_ev_b > 0.0 and ch_cost_bi > 0:
                    if final_store_persists_r49:
                        rem_after_chain_b = max(0, shop_bud_g - pot_s["cost"] + g_inst_g - ch_cost_bi)
                        stat_b = _plan_r48_final_shop(dp, fctx, rem_after_chain_b)
                        left_gb = max(0, rem_after_chain_b - stat_b["cost"])
                        tot_ev_b = round(
                            g_item["ev"]
                            + pot_s["ev"]
                            + ch_ev_b
                            + stat_b["ev"]
                            + keep_gold_ev(left_gb, note_egg_bought=note_ovr_sun, end_ps=end_ps_g),
                            1,
                        )
                        if tot_ev_b > tot_ev + 0.1:
                            tot_ev = tot_ev_b
                            pot_txt_b = f"🛒{pot_s_now_str} + " if pot_s_now_str else ""
                            r49_tail_s = f" + 决赛前🛒{stat_b['str']}" if stat_b["str"] else ""
                            compact_g = f"{pot_txt_b}{g_prefix}{g_item['desc']}+连抽(-约{ch_cost_bi}金){r49_tail_s}{defer_g_sfx}"
                            buys_g = list(pot_s_now_items)
                    else:
                        pre_chain_reserve = max(0, ch_cost_bi - g_inst_g)
                        shop_bud_b = max(0, shop_bud_g - pre_chain_reserve)
                        extra_g_b = max(0, g_inst_g - ch_cost_bi)
                        if g_ps_s < 0:
                            inv_gb, pot_sb, ord_gb = plan_shop_inv_and_pot(
                                ps,
                                shop_bud_b,
                                base_w_gain=w_gain_g,
                                cap_override=g_cap_s,
                                post_ps_delta=g_ps_s,
                                extra_gold_after=extra_g_b,
                                note_egg_bought=note_ovr_sun,
                            )
                        else:
                            ps_after_gb = max(0, min(g_cap_s, ps + g_ps_s))
                            inv_gb, pot_sb, ord_gb = plan_shop_inv_and_pot(
                                ps_after_gb,
                                shop_bud_b,
                                base_w_gain=w_gain_g,
                                cap_override=g_cap_s,
                                regen_ps_bonus=g_regen_s,
                                extra_gold_after=extra_g_b,
                                note_egg_bought=note_ovr_sun,
                            )
                        rem_shop_b = max(0, shop_bud_b - inv_gb["cost"] - pot_sb["cost"])
                        stat_b = _plan_r48_final_shop(dp, fctx, rem_shop_b)
                        left_gb = max(0, shop_bud_g - inv_gb["cost"] - pot_sb["cost"] - stat_b["cost"] + g_inst_g - ch_cost_bi)
                        end_ps_gb = max(0, min(g_cap_s, int(pot_sb["final_ps"]) + g_regen_s))
                        tot_ev_b = round(
                            g_item["ev"]
                            + inv_gb["ev"]
                            + pot_sb["ev"]
                            + stat_b["ev"]
                            + ch_ev_b
                            + keep_gold_ev(left_gb, note_egg_bought=note_ovr_sun, end_ps=end_ps_gb),
                            1,
                        )
                        if tot_ev_b > tot_ev + 0.1:
                            tot_ev = tot_ev_b
                            pot_sb_now_items, pot_sb_now_str, pot_sb_defer_str = _split_w1_deferred_pots(
                                dp, fctx, pot_sb, allow_defer=(g_ps_s >= 0)
                            )
                            shop_pre_parts_b = (
                                (pot_sb_now_str, inv_gb["str"], stat_b["str"])
                                if ord_gb == "pot_first"
                                else (inv_gb["str"], pot_sb_now_str, stat_b["str"])
                            )
                            shop_pre_b = " + ".join(x for x in shop_pre_parts_b if x)
                            pot_txt_b = f"🛒{shop_pre_b} + " if shop_pre_b else ""
                            defer_gb_sfx = f" + 下周一🛒{pot_sb_defer_str}" if pot_sb_defer_str else ""
                            compact_g = f"{pot_txt_b}{g_prefix}{g_item['desc']}+连抽(-约{ch_cost_bi}金){defer_gb_sfx}"
                            buys_g = (
                                pot_sb_now_items + list(inv_gb["items"])
                                if ord_gb == "pot_first"
                                else list(inv_gb["items"]) + pot_sb_now_items
                            ) + list(stat_b["items"])
            if final_store_persists_r49 and g_inst_g > 0:
                stat_gp_r49 = _plan_r48_final_shop(dp, fctx, shop_bud_g + g_inst_g)
                ev_gp_r49 = round(g_item["ev"] + stat_gp_r49["ev"], 1)
                if ev_gp_r49 > tot_ev + 0.1:
                    tot_ev = ev_gp_r49
                    compact_g = f"{g_prefix}{g_item['desc']}" + (f" + 决赛前🛒{stat_gp_r49['str']}" if stat_gp_r49["str"] else "")
                    buys_g = []
            # 唯独第 1 周商店跨周日不刷新：支持先抽 #10151 拿到 +300 金，下周一进店再扫货择优
            if store_persists_after_sun and g_inst_g > 0:
                bud_g_post = shop_bud_g + g_inst_g
                ps_after_gp = max(0, min(g_cap_s, ps + g_ps_s))
                inv_g_post, pot_g_post, ord_gp = plan_shop_inv_and_pot(
                    ps_after_gp,
                    bud_g_post,
                    base_w_gain=w_gain_g,
                    cap_override=g_cap_s,
                    regen_ps_bonus=g_regen_s,
                    note_egg_bought=note_ovr_sun,
                )
                left_gp = max(0, bud_g_post - inv_g_post["cost"] - pot_g_post["cost"])
                end_ps_gp = max(0, min(g_cap_s, int(pot_g_post["final_ps"]) + g_regen_s))
                ev_gp = round(
                    g_item["ev"] + inv_g_post["ev"] + pot_g_post["ev"] + keep_gold_ev(left_gp, note_egg_bought=note_ovr_sun, end_ps=end_ps_gp),
                    1,
                )
                if ev_gp > tot_ev + 0.1:
                    tot_ev = ev_gp
                    post_g_parts = (pot_g_post["str"], inv_g_post["str"]) if ord_gp == "pot_first" else (inv_g_post["str"], pot_g_post["str"])
                    post_g_s = "+".join(x for x in post_g_parts if x)
                    compact_g = f"{g_prefix}{g_item['desc']}" + (f" + 下周一🛒{post_g_s}" if post_g_s else "")
                    buys_g = []
            sun_options.append({
                "act": (6, 17),
                "total_ev": tot_ev,
                "compact": compact_g,
                "shop_buys": buys_g,
            })

def _eval_final_step_arcade(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    sun_options: list[dict],
) -> None:
    """末动子段：周日/末周 3 号建筑街机小游戏。"""
    ps = dp.ps
    gold = dp.gold
    keep_gold_ev = dp.keep_gold_ev
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    scored_minigame = dp.scored_minigame
    mg_disc_active = dp.mg_disc_active
    mg_spec_active = dp.mg_spec_active
    mg_disc_tag = dp.mg_disc_tag
    # 本动玩 3号建筑·街机小游戏 (+ 可选商店高优投资/买药/末周买属性书)
    for mg_item in scored_minigame:
        if gold >= mg_item["price"]:
            rem_g_m = gold - mg_item["price"]
            inv_m, pot_m, ord_m = plan_shop_inv_and_pot(ps, rem_g_m)
            left_g_m = max(0, rem_g_m - inv_m["cost"] - pot_m["cost"])
            stat_m = _plan_r48_final_shop(dp, fctx, left_g_m)
            left_g_m -= stat_m["cost"]
            tot_ev_m = round(
                mg_item["ev"] + inv_m["ev"] + pot_m["ev"] + stat_m["ev"] + keep_gold_ev(left_g_m, end_ps=pot_m["final_ps"]),
                1,
            )
            pot_m_now_items, pot_m_now_str, pot_m_defer_str = _split_w1_deferred_pots(dp, fctx, pot_m, allow_defer=True)
            shop_pre_parts_m = (pot_m_now_str, inv_m["str"], stat_m["str"]) if ord_m == "pot_first" else (inv_m["str"], pot_m_now_str, stat_m["str"])
            shop_pre_m = " + ".join(x for x in shop_pre_parts_m if x)
            pot_txt_m = f"🛒{shop_pre_m} + " if shop_pre_m else ""
            m_prefix = "🎮🔥特级街机" if mg_spec_active else (f"🎮{mg_disc_tag}街机" if mg_disc_active else "🎮街机")
            defer_m_sfx = f" + 下周一🛒{pot_m_defer_str}" if pot_m_defer_str else ""
            sun_options.append({
                "act": (3, 6),
                "total_ev": tot_ev_m,
                "compact": f"{pot_txt_m}{m_prefix}{mg_item['desc']}{defer_m_sfx}",
                "shop_buys": (pot_m_now_items + list(inv_m["items"]) if ord_m == "pot_first" else list(inv_m["items"]) + pot_m_now_items) + list(stat_m["items"]),
            })

def _eval_final_step_work(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    sun_options: list[dict],
) -> None:
    """末动子段：周日/末周轻重打工（含低体稳药救重打工、W1 与 R49 跨日清仓）。"""
    state = dp.state
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    sched_ctx = dp.sched_ctx
    next_week_trains = dp.next_week_trains
    is_weekday_outing = dp.is_weekday_outing
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_investments = dp.plan_shop_investments
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    wh_urgent = dp.wh_urgent
    wl_mates = dp.wl_mates
    wh_mates = dp.wh_mates
    wl_today_gold = dp.wl_today_gold
    wh_today_gold = dp.wh_today_gold
    wl_ev_direct = dp.wl_ev_direct
    _calc_wh_dir_ev = dp.calc_wh_dir_ev
    wl_short = dp.wl_short
    wh_short = dp.wh_short
    store_persists_after_sun = dp.store_persists_after_sun
    is_bliz_ch7_w6_dp = dp.is_bliz_ch7_w6_dp
    gasha_profile = dp.gasha_profile
    active_regen_tonight = dp.active_regen_tonight
    base_regen_ps_bonus = dp.base_regen_ps_bonus
    rem_regen_after_tonight = dp.rem_regen_after_tonight
    arch_key_dp = dp.arch_key_dp
    final_store_persists_r49 = fctx.final_store_persists_r49
    _defer_w1_free_pure_pot = fctx.defer_w1_free_pure_pot
    # 轻度打工与重度打工（注意：第 2~6 周点完周日建筑会直接进下周一刷新商店，必须用点击打工前的现钱 gold；
    # 唯独第 1 周商店 store_id=8 跨周日保留至 R09，以及雪原大师 ch6 R48 跨日进 R49 决赛前终店仍开放，
    # 打完打工拿到保底工资（含雪原保底小费）即可直接并入跨日终店清仓预算！）
    wl_base_ev_sun = None
    wl_base_buys_sun: list[dict] = []
    if next_week_trains > 0 or wl_mates > 0 or is_bliz_ch7_w6_dp or final_store_persists_r49:
        inv_w, pot_w, ord_w = plan_shop_inv_and_pot(
            ps,
            gold,
            regen_ps_bonus=base_regen_ps_bonus,
            extra_gold_after=wl_today_gold,
        )
        rem_shop_w = max(0, gold - inv_w["cost"] - pot_w["cost"])
        left_g_w = rem_shop_w + wl_today_gold
        stat_w = _plan_r48_final_shop(dp, fctx, rem_shop_w)
        left_g_w -= stat_w["cost"]
        end_ps_w_sun = min(ps_cap, int(pot_w["final_ps"]) + base_regen_ps_bonus)
        ev_w = round(
            inv_w["ev"] + wl_ev_direct + pot_w["ev"] + stat_w["ev"] + keep_gold_ev(left_g_w, end_ps=end_ps_w_sun),
            1,
        )
        pot_w_now_items, pot_w_now_str, pot_w_defer_str = _split_w1_deferred_pots(dp, fctx, pot_w, allow_defer=True)
        shop_pre_parts_w = (pot_w_now_str, inv_w["str"], stat_w["str"]) if ord_w == "pot_first" else (inv_w["str"], pot_w_now_str, stat_w["str"])
        shop_pre_w = " + ".join(x for x in shop_pre_parts_w if x)
        pot_txt_w = f"🛒{shop_pre_w} + " if shop_pre_w else ""
        defer_w_sfx = f" + 下周一🛒{pot_w_defer_str}" if pot_w_defer_str else ""
        compact_w = f"{pot_txt_w}{wl_short}{defer_w_sfx}"
        buys_w = (pot_w_now_items + list(inv_w["items"]) if ord_w == "pot_first" else list(inv_w["items"]) + pot_w_now_items) + list(stat_w["items"])
        if final_store_persists_r49:
            stat_w_post = _plan_r48_final_shop(dp, fctx, gold + wl_today_gold)
            ev_w_post = round(wl_ev_direct + stat_w_post["ev"], 1)
            if ev_w_post > ev_w + 0.1:
                ev_w = ev_w_post
                compact_w = f"{wl_short}" + (f" + 决赛前🛒{stat_w_post['str']}" if stat_w_post["str"] else "")
                buys_w = []
        elif store_persists_after_sun:
            bud_w_post = gold + wl_today_gold
            inv_w_post, pot_w_post, ord_wp = plan_shop_inv_and_pot(
                ps,
                bud_w_post,
                regen_ps_bonus=base_regen_ps_bonus,
            )
            left_w_post = max(0, bud_w_post - inv_w_post["cost"] - pot_w_post["cost"])
            end_ps_w_post = min(ps_cap, int(pot_w_post["final_ps"]) + base_regen_ps_bonus)
            ev_w_post = round(
                inv_w_post["ev"] + wl_ev_direct + pot_w_post["ev"] + keep_gold_ev(left_w_post, end_ps=end_ps_w_post),
                1,
            )
            if ev_w_post > ev_w + 0.1 or (_defer_w1_free_pure_pot and _has_zero_gold_pure_pot(fctx, pot_w) and ev_w_post >= ev_w - 0.05):
                ev_w = ev_w_post
                post_w_parts = (pot_w_post["str"], inv_w_post["str"]) if ord_wp == "pot_first" else (inv_w_post["str"], pot_w_post["str"])
                post_w_s = "+".join(x for x in post_w_parts if x)
                compact_w = f"{wl_short}" + (f" + 下周一🛒{post_w_s}" if post_w_s else "")
                buys_w = []
        wl_base_ev_sun = ev_w
        wl_base_buys_sun = list(buys_w)
        sun_options.append({
            "act": (8, 19),
            "total_ev": ev_w,
            "compact": compact_w,
            "shop_buys": buys_w,
        })

    min_wh_ps_sun = 25 if (is_bliz_ch7_w6_dp or final_store_persists_r49) else 40
    can_direct_wh_sun = ps >= min_wh_ps_sun
    pre_wh_sun_rescue = (
        None
        if can_direct_wh_sun
        else _find_cheapest_safe_rescue_potions(dp, ps, min_wh_ps_sun, gold, reason_prefix="周日重打工补体")
    )
    if (next_week_trains > 0 or wh_mates > 0 or is_bliz_ch7_w6_dp or final_store_persists_r49) and (
        can_direct_wh_sun or pre_wh_sun_rescue is not None
    ):
        # 野上平日额外出行与扭蛋/商店流：重打工 -25 体成本已由凹势函数 v_ps_delta 精准计价，
        # 严禁复用训练流高体门槛 (safe_ps_floor+8=84) 把 80~108 体的重打工直接删除；训练流周日严格保持原阈值零漂移。
        exp_r_wh = infer_exp_round(state)
        if is_bliz_ch7_w6_dp or final_store_persists_r49:
            wh_ps_floor = 0
        elif is_weekday_outing:
            wh_ps_floor = 35 if (exp_r_wh > 0 and exp_r_wh % 7 == 5) else 48
        elif arch_key_dp in ("gacha", "store"):
            wh_ps_floor = 45
        else:
            wh_ps_floor = max(72, sched_ctx["safe_ps_floor"] + 8)
        ps_after_wh = min(ps_cap, max(0, ps - 25) + active_regen_tonight) if active_regen_tonight > 0 else (ps - 25)
        wh_post_delta_eff = min(0, -25 + active_regen_tonight) if active_regen_tonight > 0 else -25
        # 商店流/扭蛋流在裸打会跌破 wh_ps_floor 时，严禁普通确定性重打工靠 50% 赌狗药期望回体击穿 45 体护栏；
        # 赌狗药统一交由刀 2 动态期权「中➔重打工 / 未中➔轻打工」零低体风险求解（训练流/急招保持原行为零漂移）。
        allow_gamble_direct_wh = bool(
            can_direct_wh_sun
            and (
                wh_urgent
                or (ps_after_wh + rem_regen_after_tonight >= wh_ps_floor)
                or (arch_key_dp not in ("gacha", "store"))
            )
        )
        # 周日先买药(受 ps_cap 截断) ➔ 再重打工(-25体，当晚若有 306/307/308/600007 持续回体自动抵扣)，因第 2~6 周点完周日行动立即切下周一刷新商店；
        # 若当场低体(ps < min_wh_ps_sun)，严禁使用 50% 赌狗药放行重打工，须由稳药（含 0 金白神特制饮料）先把体力抬过安全线。
        # 双序评估「先投资再买药 vs 先买药再投资」，杜绝低现金残局先买属性货饿死救命精力药！
        inv_wh, pot_wh, ord_wh = plan_shop_inv_and_pot(
            ps,
            gold,
            post_ps_delta=wh_post_delta_eff,
            allow_gamble=allow_gamble_direct_wh,
            regen_ps_bonus=rem_regen_after_tonight,
            extra_gold_after=wh_today_gold,
            min_end_ps_floor=(None if wh_urgent else wh_ps_floor),
            min_pre_ps_floor=(None if can_direct_wh_sun else min_wh_ps_sun),
            extra_ev_fn=lambda inv_c, _pot_c, _ep: _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=inv_c["w_gain"], start_ps=ps),
        )
        w_wh = inv_wh["w_gain"]
        fin_ps_wh = min(ps_cap, int(pot_wh["final_ps"]) + rem_regen_after_tonight) if rem_regen_after_tonight > 0 else pot_wh["final_ps"]
        wh_dir_ev_sun = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_wh, start_ps=ps)
        best_ev_wh = None
        best_compact_wh = ""
        best_buys_wh = []
        wh_bench_sfx = ""
        if is_weekday_outing and arch_key_dp == "gacha":
            g_bench_wh = int(gasha_profile.get("gold_benchmark", 360) or 360)
            if gold < g_bench_wh:
                wh_bench_sfx = f"·冲{g_bench_wh}基准"
            else:
                wh_bench_sfx = f"·已满{g_bench_wh}基准"
        pot_wh_reaches_floor = can_direct_wh_sun or (ps + int(pot_wh["ps_gain"]) >= min_wh_ps_sun)
        if pot_wh_reaches_floor and (wh_urgent or fin_ps_wh >= wh_ps_floor):
            rem_shop_wh = max(0, gold - inv_wh["cost"] - pot_wh["cost"])
            left_g_wh = rem_shop_wh + wh_today_gold
            stat_wh = _plan_r48_final_shop(dp, fctx, rem_shop_wh)
            left_g_wh -= stat_wh["cost"]
            best_ev_wh = round(
                inv_wh["ev"] + wh_dir_ev_sun + pot_wh["ev"] + stat_wh["ev"] + keep_gold_ev(left_g_wh, end_ps=fin_ps_wh),
                1,
            )
            shop_pre_parts_wh = (pot_wh["str"], inv_wh["str"], stat_wh["str"]) if ord_wh == "pot_first" else (inv_wh["str"], pot_wh["str"], stat_wh["str"])
            shop_pre_wh = " + ".join(x for x in shop_pre_parts_wh if x)
            pot_txt_wh = f"🛒{shop_pre_wh} + " if shop_pre_wh else ""
            best_compact_wh = f"{pot_txt_wh}{wh_short}{wh_bench_sfx}"
            best_buys_wh = (list(pot_wh["items"]) + list(inv_wh["items"]) if ord_wh == "pot_first" else list(inv_wh["items"]) + list(pot_wh["items"])) + list(stat_wh["items"])
        elif best_ev_wh is None and ((not can_direct_wh_sun) or arch_key_dp in ("gacha", "store")):
            # 兜底（刀 1）：ps < min_wh_ps_sun 全流派保底，以及商店流/扭蛋流 40 <= ps < 70（fin_ps_wh < wh_ps_floor）
            # 若 plan_shop_potions 因现金或岚山槽机会成本未买足药，显式评估「先喝最省稳药跨线 ➔ 重打工」组合（完整扣除岚山槽机会成本）；
            # 训练流与老剧本 ch5 高体门槛严格保持零漂移。
            need_wh_pre_ps = max(
                min_wh_ps_sun,
                (wh_ps_floor - wh_post_delta_eff - rem_regen_after_tonight) if not wh_urgent else min_wh_ps_sun,
            )
            rescue_cands_sun: list[dict] = []
            if ps < need_wh_pre_ps <= ps_cap:
                r_sun_ns = _find_cheapest_safe_rescue_potions(
                    dp, ps, need_wh_pre_ps, gold, reason_prefix="周日重打工补体", exclude_arashi_slot=True
                )
                if r_sun_ns is not None:
                    rescue_cands_sun.append(r_sun_ns)
                r_sun_any = (
                    pre_wh_sun_rescue
                    if (not can_direct_wh_sun and pre_wh_sun_rescue is not None and ps + pre_wh_sun_rescue["ps_gain"] >= need_wh_pre_ps)
                    else _find_cheapest_safe_rescue_potions(
                        dp, ps, need_wh_pre_ps, gold, reason_prefix="周日重打工补体", exclude_arashi_slot=False
                    )
                )
                if r_sun_any is not None and (r_sun_ns is None or r_sun_any["counts"] != r_sun_ns["counts"]):
                    rescue_cands_sun.append(r_sun_any)
            elif (not can_direct_wh_sun) and pre_wh_sun_rescue is not None:
                rescue_cands_sun.append(pre_wh_sun_rescue)
            for resc_sun in rescue_cands_sun:
                ps_boost_sun = min(ps_cap, ps + resc_sun["ps_gain"])
                gold_after_pre_sun = gold - resc_sun["cost"]
                inv_wh_pre = plan_shop_investments(gold_after_pre_sun, extra_gold_after=wh_today_gold)
                w_wh_pre = inv_wh_pre["w_gain"]
                after_wh_pre_sun = (
                    min(ps_cap, max(0, ps_boost_sun - 25) + active_regen_tonight)
                    if active_regen_tonight > 0
                    else max(0, ps_boost_sun - 25)
                )
                fin_ps_pre_sun = min(ps_cap, after_wh_pre_sun + rem_regen_after_tonight)
                if wh_urgent or fin_ps_pre_sun >= wh_ps_floor:
                    slot_opp_sun = _calc_w1_sun_pre_drink_slot_opp(
                        dp, resc_sun["items"], extra_budget_adj=float(wh_today_gold - inv_wh_pre["cost"])
                    )
                    pre_pot_ev_sun = (
                        v_ps_delta(ps, ps_boost_sun, extra_w_gain=w_wh_pre)
                        + float(resc_sun.get("stat_ev", 0.0) or 0.0)
                        - slot_opp_sun
                    )
                    wh_dir_ev_pre_sun = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_wh_pre, start_ps=ps_boost_sun)
                    left_g_pre_sun = gold_after_pre_sun - inv_wh_pre["cost"] + wh_today_gold
                    stat_wh_pre = _plan_r48_final_shop(dp, fctx, gold_after_pre_sun - inv_wh_pre["cost"])
                    left_g_pre_sun -= stat_wh_pre["cost"]
                    cand_ev_wh = round(
                        inv_wh_pre["ev"] + pre_pot_ev_sun + wh_dir_ev_pre_sun + stat_wh_pre["ev"] + keep_gold_ev(left_g_pre_sun, end_ps=fin_ps_pre_sun),
                        1,
                    )
                    if best_ev_wh is None or cand_ev_wh > best_ev_wh:
                        best_ev_wh = cand_ev_wh
                        shop_pre_wh2 = " + ".join(x for x in (inv_wh_pre["str"], resc_sun["str"], stat_wh_pre["str"]) if x)
                        best_compact_wh = f"🛒{shop_pre_wh2} + {wh_short}{wh_bench_sfx}"
                        best_buys_wh = list(inv_wh_pre["items"]) + list(resc_sun["items"]) + list(stat_wh_pre["items"])
        if final_store_persists_r49 and can_direct_wh_sun:
            stat_wh_post = _plan_r48_final_shop(dp, fctx, gold + wh_today_gold)
            ev_wh_post = round(wh_dir_ev_sun + stat_wh_post["ev"], 1)
            if best_ev_wh is None or ev_wh_post > best_ev_wh + 0.1:
                best_ev_wh = ev_wh_post
                best_compact_wh = f"{wh_short}{wh_bench_sfx}" + (f" + 决赛前🛒{stat_wh_post['str']}" if stat_wh_post["str"] else "")
                best_buys_wh = []
        # 唯独第 1 周商店 (store_id=8) 跨周日保留至下周一(R08/R09)，当场体力足够直接重打工时支持先重打工(-25体领工资) ➔ 下周一再买药
        elif store_persists_after_sun and can_direct_wh_sun:
            bud_wh_post = gold + wh_today_gold
            inv_wh_post, pot_wh_post, ord_whp = plan_shop_inv_and_pot(
                ps_after_wh,
                bud_wh_post,
                allow_gamble=allow_gamble_direct_wh,
                regen_ps_bonus=rem_regen_after_tonight,
                min_end_ps_floor=(None if wh_urgent else wh_ps_floor),
                extra_ev_fn=lambda inv_c, _pot_c, _ep: _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=inv_c["w_gain"], start_ps=ps),
            )
            w_wh_post = inv_wh_post["w_gain"]
            fin_ps_wh_post = (
                min(ps_cap, int(pot_wh_post["final_ps"]) + rem_regen_after_tonight)
                if rem_regen_after_tonight > 0
                else pot_wh_post["final_ps"]
            )
            if wh_urgent or fin_ps_wh_post >= wh_ps_floor:
                left_wh_post = max(0, bud_wh_post - inv_wh_post["cost"] - pot_wh_post["cost"])
                wh_dir_ev_post = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_wh_post, start_ps=ps)
                ev_wh_post = round(
                    inv_wh_post["ev"] + wh_dir_ev_post + pot_wh_post["ev"] + keep_gold_ev(left_wh_post, end_ps=fin_ps_wh_post),
                    1,
                )
                if (
                    best_ev_wh is None
                    or ev_wh_post > best_ev_wh + 0.1
                    or (_defer_w1_free_pure_pot and _should_defer_w1_sun_wh_pot(dp, fctx, pot_wh) and ev_wh_post >= best_ev_wh - 0.05)
                ):
                    best_ev_wh = ev_wh_post
                    post_wh_parts = (pot_wh_post["str"], inv_wh_post["str"]) if ord_whp == "pot_first" else (inv_wh_post["str"], pot_wh_post["str"])
                    post_wh_s = "+".join(x for x in post_wh_parts if x)
                    best_compact_wh = f"{wh_short}{wh_bench_sfx}" + (f" + 下周一🛒{post_wh_s}" if post_wh_s else "")
                    best_buys_wh = []
        if best_ev_wh is not None:
            sun_options.append({
                "act": (8, 20),
                "total_ev": best_ev_wh,
                "compact": best_compact_wh,
                "shop_buys": best_buys_wh,
            })

        # 刀 2：周日「先赌怪味饮料+ → 中则重打工 / 未中退轻打工」动态期权（含 1041 岚山补货精确条件树与先清槽零槽损路径）
        if wl_base_ev_sun is not None:
            gamble_work_opt = eval_sunday_gamble_work_option(
                dp,
                fctx,
                wh_ps_floor,
                wh_post_delta_eff,
                wh_bench_sfx,
                base_wl_ev=wl_base_ev_sun,
                base_wl_buys=wl_base_buys_sun,
            )
            if gamble_work_opt is not None:
                sun_options.append(gamble_work_opt)

def _eval_final_step_outing_and_weekday(
    dp: _WeekendDpCtx,
    sun_options: list[dict],
) -> None:
    """末动子段：外出野餐/公园划船/后山鹿道，及野上平日额外出行盲池与平日训练同尺竞争。"""
    state = dp.state
    strategy = dp.strategy
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    next_week_trains = dp.next_week_trains
    is_weekday_outing = dp.is_weekday_outing
    weekday_train_scored = dp.weekday_train_scored
    keep_gold_ev = dp.keep_gold_ev
    base_keep_gold_ev = dp.base_keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_final_shop_stats = dp.plan_final_shop_stats
    plan_shop_investments = dp.plan_shop_investments
    scored_gashapon = dp.scored_gashapon
    gasha_disc_active = dp.gasha_disc_active
    out_spec_active = dp.out_spec_active
    out_mates = dp.out_mates
    rest_mates = dp.rest_mates
    mate_stat_10_ev = dp.mate_stat_10_ev
    rest_short = dp.rest_short
    is_bliz_dp = dp.is_bliz_dp
    park_big_rest_ps = dp.park_big_rest_ps
    park_light_rest_ps = dp.park_light_rest_ps
    out_gold_gain = dp.out_gold_gain
    out_base_stat_ev = dp.out_base_stat_ev
    out_short = dp.out_short
    rest_mate_bond_ev = dp.rest_mate_bond_ev
    weekend_rest_opp_pen = dp.weekend_rest_opp_pen
    gasha_profile = dp.gasha_profile
    arch_key_dp = dp.arch_key_dp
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
            nogami_m_b = calc_nogami_weekday_gasha_mult(state)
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

def _eval_final_step_extra_train(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    sun_options: list[dict],
) -> None:
    """末动子段：百目鬼周末加训（含 R48 毕业前末训与常规周日 2/2 留训防炸/精力线先喝药）。"""
    state = dp.state
    ps = dp.ps
    ps_cap = dp.ps_cap
    gold = dp.gold
    is_final_single_weekend = dp.is_final_single_weekend
    has_weekend_train = dp.has_weekend_train
    scored_sat_trains = dp.scored_sat_trains
    keep_gold_ev = dp.keep_gold_ev
    v_ps_delta = dp.v_ps_delta
    plan_shop_investments = dp.plan_shop_investments
    plan_shop_potions = dp.plan_shop_potions
    plan_shop_inv_and_pot = dp.plan_shop_inv_and_pot
    lineup_ps_bonus_thresholds = dp.lineup_ps_bonus_thresholds
    # 百目鬼周末加训（含毕业前最后周六 R48 唯一1动，以及 2 星百目鬼常规周日 2/2 留训）
    if has_weekend_train and scored_sat_trains:
        if is_final_single_weekend:
            stat_t_final = _plan_r48_final_shop(dp, fctx, gold)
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
                    for res_rf in _collect_safe_pre_drink_candidates(dp, ps, rf_targets, gold):
                        ps_before_f = min(ps_cap, ps + res_rf["ps_gain"])
                        lifted_non_ps_f = _get_lifted_train_non_ps(dp, t_item, ps_before_f)
                        if lifted_non_ps_f <= base_non_ps_f + 0.05:
                            continue
                        st_aft = _plan_r48_final_shop(dp, fctx, gold - res_rf["cost"])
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
                t_base_w_sun = step_w_tram_sun if whistle_unmaxed_sun else 0
                inv_t_sun_i, pot_t_sun, _ord_t_sun = plan_shop_inv_and_pot(
                    ps,
                    gold,
                    base_w_gain=t_base_w_sun,
                    post_ps_delta=ps_delta,
                )
                t_w_gain_sun = t_base_w_sun + inv_t_sun_i["w_gain"]
                t_ps_ev_sun = v_ps_delta(ps, ps_after_t, extra_w_gain=t_w_gain_sun)
                # 低体周日加训若先喝稳药将体力拉过 50（清零失败率）和/或望月/克拉丽丝精力线，精确按抬体后真值计分
                safe_pot_gain_sun = sum(
                    int((get_store_item_meta(it_p["id"], state) or {}).get("ps", 0)) * int(it_p.get("count", 1))
                    for it_p in pot_t_sun["items"]
                    if not (get_store_item_meta(it_p["id"], state) or {}).get("is_gamble", False)
                )
                ps_before_sun_0 = min(ps_cap, ps + safe_pot_gain_sun)
                base_train_ev_sun = _get_lifted_train_non_ps(dp, t_item, ps_before_sun_0)
                rem_g_t_sun = max(0, gold - inv_t_sun_i["cost"] - pot_t_sun["cost"])
                tot_ev_t = round(
                    base_train_ev_sun
                    + t_ps_ev_sun
                    + inv_t_sun_i["ev"]
                    + pot_t_sun["ev"]
                    + keep_gold_ev(rem_g_t_sun, end_ps=pot_t_sun["final_ps"]),
                    1,
                )
                best_pot_t_sun = pot_t_sun
                best_inv_t_sun = inv_t_sun_i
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
                            _get_lifted_train_non_ps(dp, t_item, ps_res_plan_before)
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
                    for res_sun in _collect_safe_pre_drink_candidates(dp, ps, sun_targets, gold):
                        ps_res_pre = min(ps_cap, ps + res_sun["ps_gain"])
                        lifted_sun_s = _get_lifted_train_non_ps(dp, t_item, ps_res_pre)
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
                            int((get_store_item_meta(it_p["id"], state) or {}).get("ps", 0)) * int(it_p.get("count", 1))
                            for it_p in extra_pot_sun["items"]
                            if not (get_store_item_meta(it_p["id"], state) or {}).get("is_gamble", False)
                        )
                        lifted_sun_full = _get_lifted_train_non_ps(dp, t_item, min(ps_cap, ps_res_pre + extra_safe_ps))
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
                    int((get_store_item_meta(it_p["id"], state) or {}).get("ps", 0)) * int(it_p.get("count", 1))
                    for it_p in (best_pot_t_sun.get("items") or [])
                    if not (get_store_item_meta(it_p["id"], state) or {}).get("is_gamble", False)
                )
                fail_lbl_sun = f"·⚠️{t_fail_sun}%失败" if (t_fail_sun > 0 and ps + final_safe_gain_sun < 50) else ""
                sun_options.append({
                    "act": (0, t_idx),
                    "total_ev": tot_ev_t,
                    "compact": f"{pot_txt_t}🏋️周日加训【{t_item['name']}】({ps_lbl_t}{fail_lbl_sun})",
                    "shop_buys": list(best_inv_t_sun["items"]) + list(best_pot_t_sun["items"]),
                })

def _apply_r48_arashiyama_probe_first(
    dp: _WeekendDpCtx,
    fctx: _FinalStepCtx,
    sun_options: list[dict],
) -> None:
    """
    雪原 ch6 R48 跨日终店 × 岚山吟子（1041）闭环先买探补货优化：
    1. 仅当首选是延后清仓的打工分支（重打工/轻打工 + 决赛前🛒）且岚山仍有剩余补货槽时触发；
    2. 信息价值闸门（VOI > 0）：若去掉全部未知未来补货后，仅靠货架确定库存打工依然稳赢所有街机/扭蛋
       （`v_work_det >= best_alt_ev_det`），说明无论补货黑红都必须打工，保持「无脑打工 + 留决赛前买」，
       绝不在低预算下提前乱买破坏最优岚山买购顺序；
    3. 一旦打工仅靠赌未来岚山补货才压过街机/扭蛋（`best_alt_ev_det > v_work_det`），则按打工后完整预算
       `gold + work_gold` 排出最优岚山顺位，并从队首严格截取与最强非打工分支的「高优公共必买前缀」
       （保证买完后余额仍 >= 最强替代动作价、不锁死替代路线、不买酸奶等低 EV 杂货、不颠倒岚山顺位），
       在 R48 先买实时观测补货结果，下一帧随真实货架自动定夺打工还是街机/扭蛋。
    """
    if (
        not fctx.final_store_persists_r49
        or dp.is_weekday_outing
        or dp.is_special_event_gasha
        or dp.is_gasha_continue
        or not sun_options
    ):
        return
    top_sun = sun_options[0]
    top_act = top_sun.get("act")
    if top_act not in ((8, 20), (8, 19)):
        return
    if top_sun.get("shop_buys") or "决赛前🛒" not in str(top_sun.get("compact") or ""):
        return

    state = dp.state
    strategy = dp.strategy
    ar_prof = get_arashiyama_restock_profile(state)
    if not ar_prof.get("active") or int(ar_prof.get("rem_total", 0) or 0) <= 0:
        return

    gold = dp.gold
    is_heavy = (top_act == (8, 20))
    work_gold = dp.wh_today_gold if is_heavy else dp.wl_today_gold
    work_dir_ev = (
        dp.calc_wh_dir_ev(dp.wh_mates, dp.wh_urgent, start_ps=dp.ps)
        if is_heavy
        else dp.wl_ev_direct
    )
    clr_work_det = _get_r49_raw_clearance(dp, fctx, gold + work_gold)
    v_work_det = round(float(work_dir_ev) + float(clr_work_det.get("ev", 0.0) or 0.0), 1)

    best_alt_ev_det = -1.0
    best_alt_price = 0
    best_alt_clr_det: Optional[dict] = None
    for g_it in (dp.scored_gashapon or []):
        gp = int(g_it.get("price", 0) or 0)
        if gold < gp:
            continue
        g_inst = int(g_it.get("instant_gold", 0) or 0)
        clr_a = _get_r49_raw_clearance(dp, fctx, max(0, gold - gp + g_inst))
        v_a = round(float(g_it.get("ev", 0.0) or 0.0) + float(clr_a.get("ev", 0.0) or 0.0), 1)
        if v_a > best_alt_ev_det:
            best_alt_ev_det = v_a
            best_alt_price = gp
            best_alt_clr_det = clr_a
    for mg_it in (dp.scored_minigame or []):
        mp = int(mg_it.get("price", 0) or 0)
        if gold < mp:
            continue
        clr_m = _get_r49_raw_clearance(dp, fctx, max(0, gold - mp))
        v_m = round(float(mg_it.get("ev", 0.0) or 0.0) + float(clr_m.get("ev", 0.0) or 0.0), 1)
        if v_m > best_alt_ev_det:
            best_alt_ev_det = v_m
            best_alt_price = mp
            best_alt_clr_det = clr_m

    # 即使零额外未知补货打工依然稳赢：无条件打工，保持「留决赛前买」
    if best_alt_clr_det is None or best_alt_ev_det <= v_work_det + 0.5:
        return

    work_paid = [
        dict(x)
        for x in (clr_work_det.get("items") or [])
        if x.get("kind") in ("stat", "special") and int(x.get("price", 0) or 0) > 0
    ]
    if not work_paid:
        return

    ordered_work = order_items_for_arashiyama_restock(
        work_paid,
        state,
        strategy=strategy,
        avail_gold=gold + work_gold,
        is_final=True,
    )
    top_ev_per_g = max(
        (
            float(x.get("ev", 0.0) or 0.0)
            / max(1.0, float(max(1, int(x.get("count", 1) or 1)) * max(1, int(x.get("price", 1) or 1))))
        )
        for x in ordered_work
    )
    probe_ev_per_g_floor = min(0.65, 0.55 * top_ev_per_g)

    alt_cnt_map = {
        int(x["id"]): max(1, int(x.get("count", 1) or 1))
        for x in (best_alt_clr_det.get("items") or [])
        if x.get("kind") in ("stat", "special") and int(x.get("price", 0) or 0) > 0
    }
    free_gold_bonus = int(clr_work_det.get("free_gold_bonus", 0) or 0)
    probe_budget_cap = max(0, gold + free_gold_bonus - best_alt_price)
    restock_tbl = ar_prof.get("restock_tbl") or {}
    per_cap = int(ar_prof.get("per_item_cap", 2) or 2)

    probe_buys: list[dict] = []
    probe_names: list[str] = []
    spent_probe = 0
    has_restock_probe = False

    for it_w in ordered_work:
        iid = int(it_w.get("id", 0) or 0)
        p = int(it_w.get("price", 0) or 0)
        cnt_w = max(1, int(it_w.get("count", 1) or 1))
        if iid <= 0 or p <= 0:
            break
        u_ev = float(it_w.get("ev", 0.0) or 0.0) / float(cnt_w)
        if (u_ev / float(p)) < probe_ev_per_g_floor:
            break
        cnt_a = int(alt_cnt_map.get(iid, 0) or 0)
        rem_bud = probe_budget_cap - spent_probe
        k_common = min(cnt_w, cnt_a, rem_bud // p) if rem_bud >= p else 0
        if k_common <= 0:
            break
        can_rst = bool(it_w.get("is_restockable", False)) and int(restock_tbl.get(iid, 0) or 0) < per_cap
        probe_buys.append({
            "id": iid,
            "count": k_common,
            "cat": "stat",
            "price": p,
            "arashiyama_restock_prio": bool(it_w.get("arashiyama_restock_prio") or can_rst),
            "reason": "先买探岚山补货",
        })
        probe_names.append(f"{it_w['name']}{'×' + str(k_common) if k_common > 1 else ''}")
        spent_probe += k_common * p
        if can_rst:
            has_restock_probe = True
        if k_common < cnt_w:
            break

    if not probe_buys or not has_restock_probe:
        return

    probe_cash_need = max(0, spent_probe - max(0, gold - best_alt_price))
    if probe_cash_need > 0:
        unlock_gifts = pick_blizzard_cash_unlock_gifts(
            state,
            probe_cash_need,
            allow_ppa_mixed=True,
            require_full_cover=True,
        )
        if not unlock_gifts:
            return
        probe_buys = [
            {
                "id": int(g["id"]),
                "count": max(1, int(g.get("count", 1) or 1)),
                "cat": "free",
                "reason": f"凑钱急买({g.get('name', '')})",
            }
            for g in unlock_gifts
        ] + probe_buys

    top_sun["shop_buys"] = probe_buys
    work_short = dp.wh_short if is_heavy else dp.wl_short
    top_sun["compact"] = f"🛒先探{'+'.join(probe_names)}(测补货) + {work_short}"


    # End of _apply_r48_arashiyama_probe_first


def _solve_final_step_weekend(dp: _WeekendDpCtx) -> dict:
    """周末最后 1 动（常规周日 2/2、R48 末周唯一 1 动与野上平日额外出行）单步寻优总控。"""
    state = dp.state
    final_store_persists_r49 = bool(
        dp.is_final_single_weekend
        and dp.is_bliz_dp
        and is_ch6_r48_store_persists_r49(state)
    )
    as_sun = state.get("active_states") or set()
    sr_sun = state.get("state_rounds") or {}
    defer_w1_free_pure_pot = bool(
        dp.store_persists_after_sun and not ((377 in as_sun) and (int(sr_sun.get(377, 1) or 1) <= 1))
    )
    zero_gold_pure_pot_map = {
        int(x["id"]): x
        for x in dp.stamina_items
        if int(x.get("price", 0) or 0) == 0 and float(x.get("stat_ev", 0.0) or 0.0) == 0.0
    }
    fctx = _FinalStepCtx(
        final_store_persists_r49=final_store_persists_r49,
        defer_w1_free_pure_pot=defer_w1_free_pure_pot,
        zero_gold_pure_pot_map=zero_gold_pure_pot_map,
    )
    if dp.is_final_single_weekend and not dp.is_weekday_outing and not dp.is_special_event_gasha and not dp.is_gasha_continue:
        r48_shop0 = _plan_r48_final_shop(dp, fctx, dp.gold)
        dp.shop_baseline_ev = max(0.0, round(float(r48_shop0.get("ev", 0.0) or 0.0), 1))
        dp.net_ev_baseline = round(dp.base_keep_gold_ev + dp.shop_baseline_ev, 1)
    sun_options: list[dict] = []
    _eval_final_step_gasha(dp, fctx, sun_options)
    _eval_final_step_arcade(dp, fctx, sun_options)
    _eval_final_step_work(dp, fctx, sun_options)
    _eval_final_step_outing_and_weekday(dp, sun_options)
    _eval_final_step_extra_train(dp, fctx, sun_options)

    gold = dp.gold
    free_items = dp.free_items
    plan_final_shop_stats = dp.plan_final_shop_stats
    wl_today_gold = dp.wl_today_gold
    wl_ev_direct = dp.wl_ev_direct
    wl_short = dp.wl_short
    plan_steps = dp.plan_steps
    if not sun_options:
        if final_store_persists_r49:
            stat_fb = _plan_r48_final_shop(dp, fctx, gold + wl_today_gold)
            sun_options.append({
                "act": (8, 19),
                "total_ev": round(wl_ev_direct + stat_fb["ev"], 1),
                "compact": f"{wl_short}" + (f" + 决赛前🛒{stat_fb['str']}" if stat_fb["str"] else ""),
                "shop_buys": [],
            })
        else:
            stat_fb = plan_final_shop_stats(gold)
            fb_pre = f"🛒{stat_fb['str']} + " if stat_fb["str"] else ""
            sun_options.append({
                "act": (8, 19),
                "total_ev": round(wl_ev_direct + stat_fb["ev"], 1),
                "compact": f"{fb_pre}{wl_short}",
                "shop_buys": list(stat_fb["items"]),
            })

    # 末周无后续训练时（如 R48 跨日进 R49 决赛前终店），体力消耗零负面代价：
    # 当轻打工与重打工清仓总 EV 完全打平时，优先推荐重打工提供额外安全垫资金，避免玩家困惑。
    is_final_no_next_train = bool(dp.next_week_trains <= 0 and not dp.is_weekday_outing)
    sun_options.sort(
        key=lambda x: (
            round(float(x["total_ev"]), 1),
            1 if (is_final_no_next_train and x.get("act") == (8, 20)) else 0,
        ),
        reverse=True,
    )
    _apply_r48_arashiyama_probe_first(dp, fctx, sun_options)
    top_sun = sun_options[0]
    headline = f"👑 首选(EV:{_to_net_ev(dp, top_sun['total_ev']):.0f})：{top_sun['compact']}"
    alt_compact = ""
    alt_diff_ev = 0.0
    if len(sun_options) > 1:
        alt_sun = sun_options[1]
        diff_s = top_sun["total_ev"] - alt_sun["total_ev"]
        alt_compact = alt_sun["compact"]
        alt_diff_ev = round(diff_s, 1)
        plan_steps.append(f"🥈 备选(EV:{_to_net_ev(dp, alt_sun['total_ev']):.0f}, -{diff_s:.0f}{'·≈打平,按喜好选' if diff_s <= 2.0 else ''})：{alt_sun['compact']}")

    act_ev_map = {}
    for opt_item in sun_options:
        act_k = opt_item.get("act", (8, 19))
        if act_k not in act_ev_map or opt_item["total_ev"] > act_ev_map[act_k]["total_ev"]:
            entry_m = {
                "total_ev": opt_item["total_ev"],
                "net_total_ev": _to_net_ev(dp, opt_item["total_ev"]),
                "compact": opt_item["compact"],
            }
            if opt_item.get("gamble_work_meta"):
                entry_m["gamble_work_option"] = dict(opt_item["gamble_work_meta"])
            act_ev_map[act_k] = entry_m
    if (1, 13) in act_ev_map:
        act_ev_map[(1, 1)] = act_ev_map[(1, 13)]
    best_act = top_sun.get("act", (8, 19))
    best_ev = top_sun["total_ev"]
    best_compact = top_sun["compact"]
    top_gamble_work_meta = dict(top_sun["gamble_work_meta"]) if top_sun.get("gamble_work_meta") else None
    is_377_last_day_sun = (377 in as_sun) and (int(sr_sun.get(377, 1) or 1) <= 1)
    top_buys_list = list(top_sun.get("shop_buys") or [])
    if final_store_persists_r49 and not is_377_last_day_sun:
        # ch6 R48 Store 38 跨日延续至 R49 决赛前终店：若本步不买付费货（留决赛前买），严禁强塞 free_items；
        # 即使本步先探补货或买急件，也不无条件混入延迟赠礼/折0金占槽货。
        recommended_shop_buys = top_buys_list
    else:
        recommended_shop_buys = [
            {
                "id": x["id"],
                "count": x["num"],
                "cat": "free",
                "reason": f"0金免费领取({x['name']})",
            }
            for x in free_items
        ] + top_buys_list
    return {
        "headline": headline,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "best_act": best_act,
        "best_ev": best_ev,
        "best_compact": best_compact,
        "recommended_shop_buys": recommended_shop_buys,
        "gamble_work_option": top_gamble_work_meta,
    }

# =============================================================================
# 公开入口：周末双步 DP 与单步寻优总编排
# =============================================================================

def solve_weekend_dp_routes(
    state: dict,
    strategy: dict,
    ctx: dict,
    shop_ctx: dict,
    cand_ctx: dict,
) -> dict:
    """阶段 3/4：周六×周日双步动态规划（与周日/末周单步寻优）及推荐购物清单决策。"""
    dp = _build_weekend_dp_ctx(state, strategy, ctx, shop_ctx, cand_ctx)

    if dp.is_gasha_continue and dp.gasha_pool_stale:
        res = _solve_gasha_continue_stale(dp)
    elif dp.is_gasha_continue and dp.scored_gashapon:
        res = _solve_gasha_continue_scored(dp)
    elif dp.wk_day == 1 and not dp.is_final_single_weekend and not dp.is_weekday_outing:
        res = _solve_sat_sun_dp(dp)
    elif dp.is_special_event_gasha:
        res = _solve_special_event_gasha(dp)
    else:
        res = _solve_final_step_weekend(dp)

    recommended_shop_buys = res["recommended_shop_buys"]
    gamble_work_option = res.get("gamble_work_option")
    if recommended_shop_buys:
        recommended_shop_buys = order_items_for_arashiyama_restock(
            recommended_shop_buys,
            state,
            strategy=strategy,
            avail_gold=dp.gold,
            is_final=dp.is_final_single_weekend,
            arashi_early_drain=bool((gamble_work_option or {}).get("clear_arashi_slots_first")),
        )
    if not dp.is_final_single_weekend:
        recommended_shop_buys = cap_upgradeable_stamina_buys_for_step(
            recommended_shop_buys,
            state,
            is_final=False,
            entry_style="weekend",
        )

    best_ev = res["best_ev"]
    return {
        "plan_steps": dp.plan_steps,
        "headline": res["headline"],
        "alt_compact": res["alt_compact"],
        "alt_diff_ev": res["alt_diff_ev"],
        "act_ev_map": res["act_ev_map"],
        "best_act": res["best_act"],
        "best_ev": best_ev,
        "base_keep_gold_ev": dp.base_keep_gold_ev,
        "shop_baseline_ev": dp.shop_baseline_ev,
        "net_ev_baseline": dp.net_ev_baseline,
        "net_best_ev": _to_net_ev(dp, best_ev),
        "best_compact": res["best_compact"],
        "recommended_shop_buys": recommended_shop_buys,
        "gamble_work_option": gamble_work_option,
        "gasha_continue_action": dp.gasha_continue_action,
        "continue_tier_guides": dp.continue_tier_guides,
    }
