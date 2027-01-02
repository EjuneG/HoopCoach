#!/usr/bin/env python3
"""
ev/shop_advice.py — 商店单项采购建议、岚山补货排序与决赛清仓规划（DAG L6）。
"""

from __future__ import annotations

from math import comb, erf, exp, pi, sqrt
from typing import Optional

from coach_catalogs import (
    BLIZZARD_LAMP_EQUIP_ID,
    BLIZZARD_STORE_FREE_GIFT_ID,
    BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
    get_active_focus,
    get_char_rec_stats,
)
from edu_state_machine import get_ps_max, infer_exp_round, is_blizzard_chapter

from .constants import (
    SHIRAKAMI_GOLD_GIFT_GOLD,
    SHIRAKAMI_GOLD_GIFT_IDS,
    SHIRAKAMI_SPECIAL_DRINK_PS,
    SHIRAKAMI_SUPER_DRINK_PS,
)
from .primitives import (
    blizzard_camp_lv3_fri_heal,
    blizzard_is_final_train,
    blizzard_sat_rounds_for_state,
    blizzard_weekday_rounds_for_state,
    calc_1200_marginal_weight,
    calc_blizzard_cycle_expected_dppa,
    calc_blizzard_heavy_work_upgrade_ev,
    clean_store_item_display_name,
    cmd_has_companion_npc,
    count_maxed_crit_cards,
    count_training_days_in_window,
    get_active_nightly_ps_regen,
    get_blizzard_shop_cycle_refresh_round,
    get_blizzard_store_eff_ppa,
    get_crit_ready_equipment_count,
    get_days_until_shop_refresh,
    get_effective_season_enhance_total_lv,
    get_remaining_trains,
    get_store_item_meta,
    is_pure_ps_cap_store_item,
    get_store_potion_effective_ps,
    get_weekday_supply_vps_scale,
    has_doumeki_in_lineup,
    has_pending_blizzard_shop_ppa_growth,
    is_bliz_shop_cycle_terminal_weekday,
    is_final_clearance_round,
    is_fixed_shop_refresh_weekday,
    is_match_day_round,
    is_non_crit_equip,
    is_ryuguji_650_pre_refresh_eve,
    is_store_item_buyable,
    trammel_comp_increment,
)
from .strategy import (
    build_turn_context,
    fast_strategy_archetype,
    get_default_strategy,
    get_passive_sat_allowance,
    get_weekday_gold_reserve,
    resolve_turn_strategy,
)
from .facility import calc_shop_facility_book_p5_ev, eval_single_card_trammel_gain_ev
from .stamina import (
    calc_stamina_potential_delta,
    calc_weekday_shop_potion_reserve,
    get_upcoming_schedule_context,
)
from .keep_gold import calc_keep_gold_ev, calc_weekday_store_stat_keep_gold_ev
from .shop_core import (
    advance_bond_trammel_dist,
    arashiyama_restock_bonus_pct,
    calc_arashiyama_bundle_restock_bonus,
    calc_arashiyama_item_chain_metrics,
    calc_arashiyama_item_restock_step_probs,
    calc_hinata_buy3_rebate,
    calc_shop_bond_item_ev,
    calc_shop_stat_item_ev,
    calc_shop_stat_tie_score,
    can_item_consume_arashiyama_slot,
    estimate_arashiyama_full_clear_cost,
    estimate_potion_stat_ev,
    eval_final_clearance_stamina_stat_item,
    get_arashiyama_restock_profile,
    get_arashiyama_stat_chain_steps,
    get_blizzard_deferred_cash_gift_pool,
    get_hinata_rebate_cap,
    get_shelf_item_restock_effect_pct,
    get_shop_bond_gain_branches,
    get_stamina_potion_meta,
    gold_after_store_buy_with_hinata,
    is_blizzard_deferred_free_gift,
    is_recommended_free_store_item,
    is_shirakami_special_store_item,
    is_store_item_arashiyama_restockable,
    resolve_blizzard_item_orig_price,
    resolve_shirakami_store_item_name,
    sim_arashiyama_bond_restock_step_evs,
)
from .blizzard import calc_blizzard_buy5_marginal_ev


def _remaining_shop_cycle_weekday_trains(state: Optional[dict]) -> int:
    """计算当前回合到本轮商店刷店/关店前还剩多少次平日训练回合（周末/比赛日/刷店末日返回 0）。"""
    if not isinstance(state, dict):
        return 0
    exp_r = infer_exp_round(state)
    if exp_r <= 0 or is_match_day_round(state, exp_r):
        return 0
    if is_blizzard_chapter(state):
        if is_bliz_shop_cycle_terminal_weekday(state, exp_r):
            return 0
        wd_rounds = blizzard_weekday_rounds_for_state(state)
        if exp_r not in wd_rounds:
            return 0
        refresh_r = get_blizzard_shop_cycle_refresh_round(state)
        return sum(1 for r in wd_rounds if exp_r <= r < refresh_r)
    wd_rounds_ch5 = tuple(
        r for r in range(1, 47)
        if (r <= 42 and (((r - 1) % 7) in (1, 2, 3, 4) or r in (1, 22))) or r in (44, 46)
    )
    if exp_r not in wd_rounds_ch5:
        return 0
    refresh_r_ch5 = 9 if exp_r <= 9 else ((((exp_r - 1) // 7) + 1) * 7 if exp_r <= 42 else 48)
    return sum(1 for r in wd_rounds_ch5 if exp_r <= r < refresh_r_ch5)


def calc_shop_bond_early_buy_metrics(
    iid: int,
    price: int,
    ev_now: float,
    gold_opp: float,
    state: dict,
    *,
    trammel_override: Optional[dict] = None,
    strategy: Optional[dict] = None,
) -> dict:
    """
    确定性量化「今天（周中）立刻买器材手册」vs「拖到本轮周末（刷店前夜）排在属性书后再买」的真实时序收益差：
    - 实机 3 份日志证实 bond 手册不吃 store_ppa（延迟无涨幅），拖过 d 次平日训练既缩减剩余收割回合，
      又会被自然训练点击提前冲高/碰撞满熟造成熟练度溢出蒸发；
    - 对每张未满卡按二项分布 Binomial(d, q_i) 精确展开 k=0..d，结合等待弃权期权 E[max(0, EV_wknd - gold_opp)]
      算出无偏且严格 <= (ev_now - gold_opp) 的早买净优势 early_adv_ev（仅用于周中挤槽时序抉择，绝不双计入绝对 EV）。
    """
    d_rem = _remaining_shop_cycle_weekday_trains(state)
    rem_turns = get_remaining_trains(state)
    raw_net_now = float(ev_now) - float(gold_opp)
    if d_rem <= 0 or rem_turns <= 0 or raw_net_now <= 0.0:
        return {
            "d_rem_wd": d_rem,
            "delayed_ev_mean": round(float(ev_now), 1),
            "defer_wknd_net_ev": round(max(0.0, raw_net_now), 1),
            "early_adv_ev": 0.0,
        }

    rem_after = max(0, rem_turns - d_rem)
    if rem_after <= 0:
        return {
            "d_rem_wd": d_rem,
            "delayed_ev_mean": 0.0,
            "defer_wknd_net_ev": 0.0,
            "early_adv_ev": round(max(0.0, raw_net_now), 1),
        }

    w_strat = (strategy or {}).get("weights") or {}
    q_default = min(0.95, max(0.05, float(w_strat.get("equip_card_click_rate", 0.24))))
    raw_map = trammel_override if trammel_override is not None else (
        state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
    )
    if not raw_map:
        ratio_r = rem_after / max(1.0, float(rem_turns))
        mu_fb = float(ev_now) * ratio_r
        defer_fb = max(0.0, mu_fb - float(gold_opp))
        return {
            "d_rem_wd": d_rem,
            "delayed_ev_mean": round(mu_fb, 1),
            "defer_wknd_net_ev": round(defer_fb, 1),
            "early_adv_ev": round(max(0.0, raw_net_now - defer_fb), 1),
        }

    card_to_cfg = state.get("supactor_card_to_cfg", {})
    step_click = 20 if 421 in (state.get("active_states") or set()) else 13
    g_base_eff, g_up_eff, p_up = get_shop_bond_gain_branches(iid, state, include_shelf_restock=True)
    is_bliz = is_blizzard_chapter(state)
    cid_b = int(state.get("chapter_cfg_id", 7) or 7)
    raw_lamp_lv = state.get("lamp_awake_level")
    q_lamp = 0.25 if (raw_lamp_lv is not None and int(raw_lamp_lv) <= 1) else 0.45

    # 估算经过 d_rem 次自然训练后的期望已满暴击卡数（作为竞争折扣基线）
    m_eff_delayed = float(count_maxed_crit_cards(raw_map, card_to_cfg, state=state))
    for k_id, cur_t in raw_map.items():
        cfg_id = int(card_to_cfg.get(k_id, k_id))
        cur_v = min(100, max(0, int(cur_t or 0)))
        if cur_v >= 100 or is_non_crit_equip(cfg_id, state):
            continue
        for k_hit in range(1, d_rem + 1):
            if cur_v + step_click * k_hit >= 100:
                pr_k = comb(d_rem, k_hit) * (q_default ** k_hit) * ((1.0 - q_default) ** (d_rem - k_hit))
                m_eff_delayed += pr_k

    ordered_items = sorted(
        raw_map.items(),
        key=lambda kv: (
            1 if is_non_crit_equip(int(card_to_cfg.get(kv[0], kv[0])), state) else 0,
            -min(100, max(0, int(kv[1] or 0))),
        ),
    )

    mu_tot = 0.0
    var_tot = 0.0
    m_run = m_eff_delayed
    for k_id, cur_t in ordered_items:
        cfg_id = int(card_to_cfg.get(k_id, k_id))
        cur_v = min(100, max(0, int(cur_t or 0)))
        if cur_v >= 100:
            continue
        q_i = q_lamp if (is_bliz and cid_b == 6 and cfg_id == BLIZZARD_LAMP_EQUIP_ID) else q_default
        mean_i = 0.0
        sq_i = 0.0
        inc_i = 0.0
        for k_hit in range(d_rem + 1):
            pr_k = comb(d_rem, k_hit) * (q_i ** k_hit) * ((1.0 - q_i) ** (d_rem - k_hit))
            if pr_k <= 1e-9:
                continue
            v_after = min(100, cur_v + step_click * k_hit)
            if v_after >= 100:
                ev_k = 0.0
            else:
                eff_gb = min(g_base_eff, 100 - v_after)
                ev_b, _ = eval_single_card_trammel_gain_ev(
                    cfg_id, v_after, eff_gb, rem_after, state, w_strat,
                    already_maxed_crit_cnt=m_run,
                    whistle_70_ev=8.0, whistle_100_ev=10.0,
                    strategy=strategy,
                )
                if p_up > 0.0 and g_up_eff > g_base_eff:
                    eff_gu = min(g_up_eff, 100 - v_after)
                    ev_u, _ = eval_single_card_trammel_gain_ev(
                        cfg_id, v_after, eff_gu, rem_after, state, w_strat,
                        already_maxed_crit_cnt=m_run,
                        whistle_70_ev=8.0, whistle_100_ev=10.0,
                        strategy=strategy,
                    )
                    ev_k = max(ev_b, (1.0 - p_up) * ev_b + p_up * ev_u)
                else:
                    ev_k = ev_b
                inc_i += pr_k * trammel_comp_increment(cfg_id, v_after, eff_gb, state=state)
            mean_i += pr_k * ev_k
            sq_i += pr_k * ev_k * ev_k
        mu_tot += mean_i
        var_tot += max(0.0, sq_i - mean_i * mean_i)
        m_run += inc_i

    sigma_tot = sqrt(max(0.0, var_tot))
    diff_g = mu_tot - float(gold_opp)
    if sigma_tot > 1e-6:
        z = diff_g / sigma_tot
        phi = exp(-0.5 * z * z) / sqrt(2.0 * pi)
        cdf = 0.5 * (1.0 + erf(z / sqrt(2.0)))
        defer_net = max(0.0, diff_g * cdf + sigma_tot * phi)
    else:
        defer_net = max(0.0, diff_g)

    early_adv = max(0.0, raw_net_now - defer_net)
    return {
        "d_rem_wd": d_rem,
        "delayed_ev_mean": round(mu_tot, 1),
        "defer_wknd_net_ev": round(defer_net, 1),
        "early_adv_ev": round(early_adv, 1),
    }


def calc_arashiyama_bond_net_option_ev(
    iid: int,
    price: int,
    state: dict,
    *,
    trammel_override: Optional[dict] = None,
    strategy: Optional[dict] = None,
    rem_total_override: Optional[int] = None,
    expected_dppa: Optional[dict] = None,
) -> dict:
    """
    岚山吟子（1041）对器材手册（cat=='bond'）的双向统一期权估值：
      ΔV_Arashi(x) = p1 * (E[U(1, R-1, 0, T1)] - V_other(R, 0))
    - 正外部性（ΔV > 0）：早中期全员低熟、补出来的第 2/3 本手册净收益高于被挤出的边际属性书槽位时，
      触发岚山补货本身就是正加分项；
    - 零外部性（ΔV == 0）：货架未满 6 槽（空槽）且第 2 本手册已不值钱时，精确归 0；
    - 负外部性（ΔV < 0）：满货架高价属性书竞争且第 2 本手册不如边际属性书时，精确退化为净挤槽机会成本。
    """
    empty = {
        "net_delta_ev": 0.0,
        "raw_slot_opp_ev": 0.0,
        "self_chain_ev": 0.0,
        "net_slot_loss_ev": 0.0,
        "expected_extra_buys": 0.0,
    }
    if not isinstance(state, dict) or int(iid or 0) <= 0:
        return empty
    prof = get_arashiyama_restock_profile(state)
    if not prof.get("active"):
        return empty
    rem_total = int(prof.get("rem_total", 0) or 0) if rem_total_override is None else max(0, int(rem_total_override))
    if rem_total <= 0:
        return empty

    iid_i = int(iid)
    p_eff = max(0, int(price or 0))
    store_items = state.get("store_items") or []
    shelf_it = None
    for sit in store_items:
        if isinstance(sit, dict) and int(sit.get("id", 0) or 0) == iid_i:
            shelf_it = sit
            break
    if shelf_it is None:
        shelf_it = {"id": iid_i, "price": p_eff, "num": 1}
    if not can_item_consume_arashiyama_slot(shelf_it, state, profile=prof):
        return empty

    strat_eff = strategy if strategy is not None else get_default_strategy()
    if isinstance(strat_eff, dict) and "_focus_override" not in strat_eff:
        strat_eff = dict(strat_eff)
        strat_eff["_focus_override"] = get_active_focus(strat_eff)
    per_cap = int(prof.get("per_item_cap", 2) or 2)
    first_guar = bool(prof.get("first_guaranteed", False))
    base_p = float(prof.get("base_prob", 0.75) or 0.75)
    cur_r = int((prof.get("restock_tbl") or {}).get(iid_i, 0) or 0)
    if cur_r >= per_cap:
        return empty

    p1 = 1.0 if (cur_r == 0 and first_guar) else base_p
    dppa_map = expected_dppa if expected_dppa is not None else calc_blizzard_cycle_expected_dppa(state)
    b_cycle = _estimate_arashi_cycle_budget(state, store_items, p_eff)

    exp_r = infer_exp_round(state)
    is_clearance = is_final_clearance_round(state, exp_r)
    gold_now = max(0, int(state.get("gold", 0) or 0))
    hard_gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strat_eff)
    gold_task = state.get("active_gold_task")
    has_gold_task = bool(
        gold_task
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    )
    arch_key_b, _, _ = fast_strategy_archetype(strat_eff)
    week_no = min(7, (max(1, exp_r) - 1) // 7 + 1)

    _kg_cache: dict[float, float] = {}

    def _kg_fn(g_val: float) -> float:
        gk = round(max(0.0, float(g_val)), 2)
        cv = _kg_cache.get(gk)
        if cv is None:
            cv = calc_keep_gold_ev(gk, state, strategy=strat_eff)
            _kg_cache[gk] = cv
        return cv

    def _bond_gold_opp(g_ref: int) -> float:
        if p_eff <= 0:
            return 0.0
        if arch_key_b == "training":
            if week_no <= 4:
                u_g = 0.40 if g_ref >= 240 else 0.48
            elif week_no <= 6:
                u_g = 0.32 if g_ref >= 240 else 0.38
            else:
                u_g = 0.25
            return float(p_eff) * u_g
        return max(0.0, _kg_fn(float(g_ref)) - _kg_fn(float(max(0, g_ref - p_eff))))

    picked_other, bud_rem_other = (
        _build_arashi_shelf_restock_plan(
            state,
            store_items,
            b_cycle,
            rem_total,
            prof=prof,
            strategy=strat_eff,
            dppa_map=dppa_map,
            exclude_ids={iid_i},
            keep_gold_fn=_kg_fn,
            is_clearance=is_clearance,
        )
        if b_cycle > 0
        else ([], 0)
    )

    v_other_cache: dict[tuple[int, int], float] = {}

    def _v_other(cap_r: int, extra_spent: int) -> float:
        if cap_r <= 0 or not picked_other:
            return 0.0
        eff_bud = max(0, int(bud_rem_other) - max(0, int(extra_spent)))
        if eff_bud <= 0:
            return 0.0
        ck = (int(cap_r), eff_bud)
        val = v_other_cache.get(ck)
        if val is None:
            val = _eval_arashi_plan_value(
                picked_other,
                eff_bud,
                cap_r,
                state,
                prof=prof,
                keep_gold_fn=_kg_fn,
                is_clearance=is_clearance,
                strategy=strat_eff,
            )
            v_other_cache[ck] = val
        return val

    v0 = _v_other(rem_total, 0)
    v_after1 = _v_other(rem_total - 1, 0)
    raw_slot_opp = p1 * max(0.0, v0 - v_after1)

    if is_clearance or get_remaining_trains(state) <= 0:
        return {
            "net_delta_ev": round(-raw_slot_opp, 1),
            "raw_slot_opp_ev": round(raw_slot_opp, 1),
            "self_chain_ev": 0.0,
            "net_slot_loss_ev": round(raw_slot_opp, 1),
            "expected_extra_buys": 0.0,
        }

    raw_tmap = trammel_override if trammel_override is not None else (
        state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
    )
    if not raw_tmap:
        return {
            "net_delta_ev": round(-raw_slot_opp, 1),
            "raw_slot_opp_ev": round(raw_slot_opp, 1),
            "self_chain_ev": 0.0,
            "net_slot_loss_ev": round(raw_slot_opp, 1),
            "expected_extra_buys": 0.0,
        }

    g_base_now, g_up_now, p_up_now = get_shop_bond_gain_branches(iid_i, state, include_shelf_restock=True)
    g_base_fut, g_up_fut, p_up_fut = get_shop_bond_gain_branches(iid_i, state, include_shelf_restock=False)
    init_tram = {k: min(100, max(0, int(v or 0))) for k, v in raw_tmap.items()}
    dist_1 = advance_bond_trammel_dist([(1.0, init_tram)], g_base_now, g_up_now, p_up_now)

    bond_ev_cache: dict[tuple[tuple, ...], float] = {}

    def _eval_bond_tm(tm: dict) -> float:
        if all(int(v) >= 100 for v in tm.values()):
            return 0.0
        ck = tuple(sorted(tm.items()))
        val = bond_ev_cache.get(ck)
        if val is None:
            val = float(
                calc_shop_bond_item_ev(
                    iid_i,
                    p_eff,
                    state,
                    trammel_override=tm,
                    strategy=strat_eff,
                    include_shelf_restock=False,
                ).get("ev", 0.0)
                or 0.0
            )
            bond_ev_cache[ck] = val
        return val

    def _eval_restock_node(
        step_idx: int,
        rem_slots_after: int,
        extra_spent: int,
        tm: dict,
        gold_cur: int,
    ) -> tuple[float, float]:
        val_skip = _v_other(rem_slots_after, extra_spent)
        if has_gold_task:
            return val_skip, 0.0
        # 本周期剩余可用预算须够买下这本补货手册且不击穿底仓
        avail_cycle_rem = b_cycle - extra_spent
        if p_eff > 0 and (avail_cycle_rem < p_eff + hard_gold_reserve):
            return val_skip, 0.0
        ev_s = _eval_bond_tm(tm)
        if ev_s <= 0.0:
            return val_skip, 0.0
        g_ref_s = max(gold_cur, avail_cycle_rem) if gold_cur < p_eff else gold_cur
        g_opp_s = _bond_gold_opp(g_ref_s)
        net_s = ev_s - g_opp_s
        if net_s <= 0.0:
            return val_skip, 0.0

        nxt_spent = extra_spent + p_eff
        nxt_gold = max(0, gold_cur - p_eff)
        can_retrigger = (rem_slots_after > 0) and ((cur_r + step_idx) < per_cap)
        if can_retrigger:
            nxt_dist = advance_bond_trammel_dist([(1.0, tm)], g_base_fut, g_up_fut, p_up_fut)
            val_trig = 0.0
            buys_trig = 0.0
            for pr_n, tm_n in nxt_dist:
                if pr_n <= 1e-9:
                    continue
                v_n, b_n = _eval_restock_node(step_idx + 1, rem_slots_after - 1, nxt_spent, tm_n, nxt_gold)
                val_trig += pr_n * v_n
                buys_trig += pr_n * b_n
            val_notrig = _v_other(rem_slots_after, nxt_spent)
            val_buy = net_s + (1.0 - base_p) * val_notrig + base_p * val_trig
            buys_buy = 1.0 + base_p * buys_trig
        else:
            val_buy = net_s + _v_other(rem_slots_after, nxt_spent)
            buys_buy = 1.0

        if val_buy > val_skip + 1e-6:
            return val_buy, buys_buy
        return val_skip, 0.0

    u1_val = 0.0
    u1_buys = 0.0
    gold_after_1 = max(0, gold_now - p_eff)
    for pr_1, tm_1 in dist_1:
        if pr_1 <= 1e-9:
            continue
        v_1, b_1 = _eval_restock_node(1, rem_total - 1, 0, tm_1, gold_after_1)
        u1_val += pr_1 * v_1
        u1_buys += pr_1 * b_1

    net_delta = p1 * (u1_val - v0)
    self_chain = max(0.0, net_delta + raw_slot_opp)
    net_slot_loss = max(0.0, -net_delta)
    return {
        "net_delta_ev": round(net_delta, 1),
        "raw_slot_opp_ev": round(raw_slot_opp, 1),
        "self_chain_ev": round(self_chain, 1),
        "net_slot_loss_ev": round(net_slot_loss, 1),
        "expected_extra_buys": round(p1 * u1_buys, 2),
    }


def eval_shop_bond_buy_advice(
    iid: int,
    price: int,
    state: dict,
    trammel_override: dict = None,
    strategy: Optional[dict] = None,
    *,
    include_arashiyama: bool = True,
) -> dict:
    """
    统一商店『器材手册 / + / ++』(1113/1111/1112 / 雪原 31045/31043/31044) 的平日/HUD/顶栏购买建议判据：
    - 训练流保持老常数边际金价与传统安全垫（ch5 严守 0 漂移）；
    - 非训练流（商店/扭蛋/小游戏）使用真实非线性留金差分 calc_keep_gold_ev，并接入 1041 岚山双向期权净外部性
      （自身低熟连补为正加分、空槽归零、满货架挤占高优书槽位为负成本），消除旧版双重扣分门槛与周初误拦；
    - 存在岚山净挤槽代价（arashi_delta_ev < 0）且处于本轮刷店前平日时，叠加早买时序复利护栏：
      若拖到周日排在属性书后 0 槽损再买更赚，则周中大方留槽延后（供 weekday_shop 视早清成本择优）。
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
    arch_key_bond, _, _ = fast_strategy_archetype(strategy)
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

    raw_net_ev = round(ev - gold_opp, 1)
    arashi_opt = (
        calc_arashiyama_bond_net_option_ev(
            iid,
            int(price or 0),
            state,
            trammel_override=trammel_override,
            strategy=strategy,
        )
        if (include_arashiyama and int(b_info.get("eff_total", 0) or 0) > 0)
        else {
            "net_delta_ev": 0.0,
            "raw_slot_opp_ev": 0.0,
            "self_chain_ev": 0.0,
            "net_slot_loss_ev": 0.0,
            "expected_extra_buys": 0.0,
        }
    )
    arashi_delta_ev = float(arashi_opt.get("net_delta_ev", 0.0) or 0.0)
    net_ev = round(raw_net_ev + arashi_delta_ev, 1)

    has_milestone = bool(
        b_info.get("has_milestone")
        or (int(b_info.get("maxed_new", 0) or 0) > 0)
        or ("哨➔" in str(b_info.get("tag") or ""))
        or ("灯➔" in str(b_info.get("tag") or ""))
    )

    early_adv_ev = 0.0
    defer_wknd_net_ev = max(0.0, raw_net_ev)
    deferred_for_arashiyama = False
    recommend = False
    level = ""
    if int(b_info.get("eff_total", 0) or 0) > 0 and not has_gold_task and not breaks_reserve:
        if arch_key_bond == "training":
            if ev_per_gold >= 0.90 and net_ev >= 25.0:
                recommend = True
                level = "必买"
            elif (ev_per_gold >= 0.65 and net_ev >= 14.0) or (has_milestone and ev_per_gold >= 0.62 and net_ev >= 8.0):
                recommend = True
                level = "推荐"
            if arashi_delta_ev < 0.0:
                early_m = calc_shop_bond_early_buy_metrics(
                    iid, int(price or 0), ev, gold_opp, state,
                    trammel_override=trammel_override, strategy=strategy,
                )
                early_adv_ev = float(early_m["early_adv_ev"])
                defer_wknd_net_ev = float(early_m["defer_wknd_net_ev"])
                if recommend and early_m["d_rem_wd"] >= 1 and net_ev < (defer_wknd_net_ev + 1.0):
                    recommend = False
                    level = ""
                    deferred_for_arashiyama = True
                elif (not recommend) and ((ev_per_gold >= 0.65 and raw_net_ev >= 14.0) or (has_milestone and ev_per_gold >= 0.62 and raw_net_ev >= 8.0)):
                    deferred_for_arashiyama = True
        else:
            min_rec_req = 1.5 if has_milestone else 3.0
            if net_ev >= 18.0 or (ev_per_gold >= 1.15 and net_ev >= 12.0):
                recommend = True
                level = "必买"
            elif net_ev >= min_rec_req:
                recommend = True
                level = "推荐"

            if arashi_delta_ev < 0.0:
                early_m = calc_shop_bond_early_buy_metrics(
                    iid, int(price or 0), ev, gold_opp, state,
                    trammel_override=trammel_override, strategy=strategy,
                )
                early_adv_ev = float(early_m["early_adv_ev"])
                defer_wknd_net_ev = float(early_m["defer_wknd_net_ev"])
                if recommend and early_m["d_rem_wd"] >= 1 and net_ev < (defer_wknd_net_ev + 1.0):
                    recommend = False
                    level = ""
                    deferred_for_arashiyama = True
                elif (not recommend) and raw_net_ev >= min_rec_req:
                    deferred_for_arashiyama = True

    return {
        "recommend": recommend,
        "level": level,
        "ev": ev,
        "net_ev": net_ev,
        "raw_net_ev": raw_net_ev,
        "arashi_delta_ev": arashi_delta_ev,
        "arashi_opt": arashi_opt,
        "early_adv_ev": early_adv_ev,
        "defer_wknd_net_ev": defer_wknd_net_ev,
        "deferred_for_arashiyama": deferred_for_arashiyama,
        "ev_per_gold": round(ev_per_gold, 2),
        "gold_unit_ev": gold_unit_ev,
        "b_info": b_info,
    }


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
    meta = get_store_item_meta(iid, state) or {}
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

    strat_eff = strategy if strategy is not None else get_default_strategy()
    if isinstance(strat_eff, dict) and "_focus_override" not in strat_eff:
        strat_eff = dict(strat_eff)
        strat_eff["_focus_override"] = get_active_focus(strat_eff)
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
    is_ryuguji_eve_fac = is_ryuguji_650_pre_refresh_eve(state, exp_r)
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
    if eff_lv > 0 and f_ev >= 4.0 and (not has_gold_task or is_ryuguji_eve_fac) and not breaks_reserve and net_ev >= 3.0:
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


def calc_finals_weekday_buff_gold_opp(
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


def calc_arashiyama_non_stat_slot_opp_ev(
    item_id: Optional[int],
    price: int,
    state: dict,
    *,
    strategy: Optional[dict] = None,
    meta: Optional[dict] = None,
) -> float:
    """
    计算带岚山吟子（1041）时，购入 1 件非属性可补货商品（如 31104 器材指导教程+ / 同心护符 / 特训牛奶）
    可能触发补货、从而挤占本轮剩余 6 槽配额的真实边际机会成本（EV）：
    - 统一委托 `calc_arashiyama_slot_opp_cost` 单源核算（同口径感知本轮刷新前可用总预算、预期 ΔPPA 与单品补货上限），
      彻底消除两套算法口径分叉：缺钱松弛槽、满 6/6 槽或单品已满补时自动归 0.0，绝不误杀穷局或零占槽窗口。
    """
    if not isinstance(state, dict):
        return 0.0
    iid = int(item_id or 0)
    p_eff = max(0, int(price or 0))
    if iid <= 0:
        orig_p = int((meta or {}).get("orig_price", p_eff) or 0)
        if orig_p <= 0:
            return 0.0
        occ_item = {"id": -1, "qty": 1, "price": p_eff, "orig_price": orig_p}
    else:
        occ_item = {"id": iid, "qty": 1, "price": p_eff}
    store_items = state.get("store_items") or []
    opp = calc_arashiyama_slot_opp_cost(
        state,
        store_items,
        [occ_item],
        strategy=strategy,
    )
    return round(max(0.0, float(opp)), 1)


def _scale_stat_ev_by_expected_dppa(
    u_ev_now: float,
    state: dict,
    *,
    is_shira_sp: bool,
    meta: Optional[dict],
    dppa_map: dict,
) -> tuple[float, float]:
    """
    返回 `(unit_ev_wknd, dppa_loss_ratio)`：
    - 常规吃 store_ppa 属性货按所属桶位 `dppa_bucket` 计算周末视角期望抬升与提前买损失比例；
    - 白神 2★ 特供按全桶加权 `avg` 计算；非雪原或不吃 PPA 恒返 `(u_ev_now, 0.0)`。
    """
    if u_ev_now <= 0.0 or not is_blizzard_chapter(state):
        return float(u_ev_now), 0.0
    if is_shira_sp:
        dppa = float(dppa_map.get("avg", 0.0) or 0.0)
        if dppa <= 0.0:
            return float(u_ev_now), 0.0
        cur_avg_ppa = (
            0.35 * float(get_blizzard_store_eff_ppa(state, 2))
            + 0.35 * float(get_blizzard_store_eff_ppa(state, 3))
            + 0.30 * 0.5 * (float(get_blizzard_store_eff_ppa(state, 4)) + float(get_blizzard_store_eff_ppa(state, 5)))
        )
        base_denom = max(100.0, 100.0 + cur_avg_ppa)
        ratio = dppa / base_denom
        return float(u_ev_now) * (1.0 + ratio), ratio
    if not isinstance(meta, dict) or not meta.get("uses_store_ppa"):
        return float(u_ev_now), 0.0
    bucket = int(meta.get("ppa_bucket", 2) or 2)
    dppa = float(dppa_map.get(bucket, 0.0) or 0.0)
    if dppa <= 0.0:
        return float(u_ev_now), 0.0
    cur_ppa = float(get_blizzard_store_eff_ppa(state, bucket))
    base_denom = max(100.0, 100.0 + cur_ppa)
    ratio = dppa / base_denom
    return float(u_ev_now) * (1.0 + ratio), ratio


def _estimate_arashi_cycle_budget(
    state: dict,
    store_items: list,
    pot_price: int,
    *,
    extra_budget_adj: float = 0.0,
) -> int:
    """估算本轮商店刷新前（扣除本次占槽道具开销 pot_price 后）可用于购买属性货与连补的预期总预算。"""
    gold_now = max(0, int(state.get("gold", 0) or 0))
    is_bliz = is_blizzard_chapter(state)
    pool_all = 0
    if is_bliz:
        pool_all, _ = get_blizzard_deferred_cash_gift_pool(state, allow_ppa_mixed=True)
    exp_r = infer_exp_round(state)
    refresh_r = get_blizzard_shop_cycle_refresh_round(state) if is_bliz else (
        9 if exp_r <= 9 else ((((exp_r - 1) // 7) + 1) * 7 if exp_r <= 42 else 48)
    )
    expected_income = 0
    if exp_r < refresh_r and not is_fixed_shop_refresh_weekday(exp_r):
        if is_bliz:
            sat_rounds = blizzard_sat_rounds_for_state(state)
            wd_rounds = blizzard_weekday_rounds_for_state(state)
        else:
            sat_rounds = (6, 13, 20, 27, 34, 41, 48)
            wd_rounds = tuple(
                r for r in range(1, 47)
                if (r <= 42 and (((r - 1) % 7) in (1, 2, 3, 4) or r in (1, 22))) or r in (44, 46)
            )
        if any(exp_r < sr <= refresh_r for sr in sat_rounds):
            expected_income += int(get_passive_sat_allowance(state) or 0)
        rem_wd_after = sum(1 for r in wd_rounds if exp_r < r < refresh_r)
        expected_income += rem_wd_after * 10
    total = gold_now + int(pool_all) + expected_income - max(0, int(pot_price or 0)) + int(round(extra_budget_adj))
    return max(0, total)


def _build_arashi_shelf_restock_plan(
    state: dict,
    store_items: list,
    total_budget: int,
    max_slots: int,
    *,
    prof: dict,
    strategy: dict,
    dppa_map: dict,
    exclude_ids: set[int],
    keep_gold_fn,
    is_clearance: bool = False,
    allowed_ids: Optional[set[int]] = None,
) -> tuple[list[dict], int]:
    """
    在给定总可用预算 total_budget 与基准槽数 max_slots 下，固定构造货架初始触发件集合与剩余补货预算 `(picked, bud_rem)`：
    - 后续比较 V(rem_total) 与 V(rem_total - k) 严格复用同一套 `(picked, bud_rem)`，确保 V(cap) 关于 cap 严格单调不减；
    - 缺钱局 bud_rem 不足以填满 max_slots 时，V(rem_total) == V(rem_total - 1) 自然归零，绝不误杀穷局买药。
    """
    if max_slots <= 0 or total_budget < 0 or not store_items:
        return [], 0
    per_cap = int(prof.get("per_item_cap", 2) or 2)
    restock_tbl = prof.get("restock_tbl") or {}

    if is_clearance or keep_gold_fn is None:
        eff_opp = 0.0
    else:
        g_ref = max(float(total_budget), 100.0)
        span_g = min(100.0, g_ref)
        eff_opp = max(0.0, (float(keep_gold_fn(g_ref)) - float(keep_gold_fn(g_ref - span_g))) / max(1.0, span_g))

    cands: list[dict] = []
    for sit in store_items:
        if not isinstance(sit, dict) or not is_store_item_buyable(sit):
            continue
        sid = int(sit.get("id", 0) or 0)
        if sid <= 0 or sid in exclude_ids:
            continue
        if allowed_ids is not None and sid not in allowed_ids:
            continue
        if not is_store_item_arashiyama_restockable(sit, state):
            continue
        cur_r = int(restock_tbl.get(sid, 0) or 0)
        if cur_r >= per_cap:
            continue
        s_price = max(0, int(sit.get("price", 0) or 0))
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(sid, s_price, state)
        if is_shira_free or sid in SHIRAKAMI_SUPER_DRINK_PS or sid in SHIRAKAMI_SPECIAL_DRINK_PS:
            continue
        s_meta = get_store_item_meta(sid, state)
        is_bond_comp = bool((not is_clearance) and isinstance(s_meta, dict) and s_meta.get("cat") == "bond")
        is_stat_comp = bool(is_shira_sp or (isinstance(s_meta, dict) and s_meta.get("cat") == "stat"))
        if not is_stat_comp and not is_bond_comp:
            continue
        if is_shira_sp:
            u_ev_now = 95.0
            cat_s = "special"
        elif is_bond_comp:
            u_ev_now = float(calc_shop_bond_item_ev(sid, s_price, state, strategy=strategy).get("ev", 0.0) or 0.0)
            cat_s = "bond"
        else:
            u_ev_now = float(calc_shop_stat_item_ev(sid, state, strategy, cnt=1).get("ev", 0.0) or 0.0)
            cat_s = "stat"
        if u_ev_now <= 0.0:
            continue
        if is_bond_comp:
            u_ev_wknd = u_ev_now
            next_steps_b = sim_arashiyama_bond_restock_step_evs(
                sid, s_price, max(1, int(sit.get("num", 1) or 1)), 1, state, strategy=strategy
            )
            next_ev_wknd = float(next_steps_b[0]) if next_steps_b else 0.0
        else:
            u_ev_wknd, _ = _scale_stat_ev_by_expected_dppa(
                u_ev_now, state, is_shira_sp=is_shira_sp, meta=s_meta, dppa_map=dppa_map
            )
            obs_pct = get_shelf_item_restock_effect_pct(sid, state)
            raw_wknd = u_ev_wknd / (1.0 + obs_pct / 100.0) if obs_pct > 0 else u_ev_wknd
            next_b_pct = arashiyama_restock_bonus_pct(cur_r + 1, prof)
            next_ev_wknd = raw_wknd * (1.0 + next_b_pct / 100.0)
        init_net = u_ev_wknd - float(s_price) * eff_opp
        slot_net = next_ev_wknd - float(s_price) * eff_opp
        if slot_net <= 0.0 or (init_net <= 0.0 and (is_bond_comp or not prof.get("has_hk2"))):
            continue
        if s_price > total_budget:
            continue
        cands.append({
            "id": sid,
            "price": s_price,
            "count": max(1, int(sit.get("num", 1) or 1)),
            "unit_ev": u_ev_wknd,
            "cat": cat_s,
            "is_restockable": True,
            "slot_net": slot_net,
            "roi": (slot_net / float(s_price)) if s_price > 0 else 999.0,
            "rem_i": max(0, per_cap - cur_r),
            "tie_score": 0.0 if (is_shira_sp or is_bond_comp) else calc_shop_stat_tie_score(sid, state),
        })

    if not cands:
        return [], 0

    full_need = sum(
        int(c["price"]) * (max(1, int(c.get("count", 1) or 1)) + min(int(c["rem_i"]), max_slots))
        for c in cands
    )
    is_gold_tight = (not prof.get("has_hk2")) and (total_budget < full_need)
    if is_gold_tight:
        cands.sort(
            key=lambda c: (1 if c["cat"] == "special" else 0, c["roi"], c["slot_net"], -c["price"], c["tie_score"]),
            reverse=True,
        )
    else:
        cands.sort(
            key=lambda c: (1 if c["cat"] == "special" else 0, c["slot_net"], c["unit_ev"], c["price"], c["tie_score"]),
            reverse=True,
        )

    first_guar = bool(prof.get("first_guaranteed", False))
    base_p = float(prof.get("base_prob", 0.75) or 0.75)
    picked: list[dict] = []
    bud_rem = int(total_budget)
    has_hinata = get_hinata_rebate_cap(state) > 0
    base_bc = int(state.get("normal_store_buy_cnt", 0) or 0)
    picked_cnt = 0
    exp_slots_covered = 0.0
    reserved_restock_bud = 0.0
    for c in cands:
        if exp_slots_covered >= float(max_slots) - 1e-6:
            break
        p_c = int(c["price"])
        if p_c > bud_rem:
            continue
        if picked and float(bud_rem - p_c) < reserved_restock_bud:
            continue
        cur_r_c = int(restock_tbl.get(int(c["id"]), 0) or 0)
        rem_i_c = int(c["rem_i"])
        raw_cnt = max(1, int(c.get("count", 1) or 1))
        # 按剩余预算尽量购入货架多件库存（至少 1 件），并实时预留其与前序商品的期望补货预算
        take_cnt = 0
        exp_i = 0.0
        for try_k in range(1, raw_cnt + 1):
            cost_k = p_c * try_k
            rebate_k = (
                int(calc_hinata_buy3_rebate(state, cur_buy_cnt=base_bc + picked_cnt, step_buys=try_k, allow_progress_credit=False)[0])
                if has_hinata
                else 0
            )
            bud_after_k = bud_rem - cost_k + rebate_k
            if bud_after_k < 0:
                break
            exp_k = sum(
                calc_arashiyama_item_restock_step_probs(
                    try_k,
                    cur_r_c,
                    rem_i_c,
                    first_guaranteed=first_guar,
                    base_prob=base_p,
                )
            )
            take_exp_k = min(exp_k, max(0.0, float(max_slots) - exp_slots_covered))
            # 第 1 件已在上方检查过对前序 reserved_restock_bud 的保护；追加第 2+ 件时同时确保不挤穿自身期望补货预算
            if try_k > 1 and float(bud_after_k) < reserved_restock_bud + take_exp_k * float(p_c):
                break
            take_cnt = try_k
            exp_i = exp_k
        if take_cnt <= 0:
            continue
        rebate_taken = (
            int(calc_hinata_buy3_rebate(state, cur_buy_cnt=base_bc + picked_cnt, step_buys=take_cnt, allow_progress_credit=False)[0])
            if has_hinata
            else 0
        )
        picked.append({
            "id": c["id"],
            "price": p_c,
            "count": take_cnt,
            "unit_ev": c["unit_ev"],
            "cat": c["cat"],
            "is_restockable": True,
        })
        bud_rem = bud_rem - p_c * take_cnt + rebate_taken
        picked_cnt += take_cnt
        take_exp = min(exp_i, max(0.0, float(max_slots) - exp_slots_covered))
        exp_slots_covered += take_exp
        reserved_restock_bud += take_exp * float(p_c)

    return picked, max(0, bud_rem)


def _eval_arashi_plan_value(
    picked: list[dict],
    bud_rem: int,
    cap_slots: int,
    state: dict,
    *,
    prof: dict,
    keep_gold_fn,
    is_clearance: bool = False,
    strategy: Optional[dict] = None,
) -> float:
    if cap_slots <= 0 or bud_rem < 0 or not picked:
        return 0.0
    prof_cap = dict(prof)
    prof_cap["rem_total"] = int(cap_slots)
    return float(
        calc_arashiyama_bundle_restock_bonus(
            picked,
            bud_rem,
            state,
            profile=prof_cap,
            keep_gold_fn=keep_gold_fn,
            end_gold_after_picked=float(bud_rem),
            is_clearance=is_clearance,
            strategy=strategy,
        )
    )


def calc_arashiyama_slot_opp_cost(
    state: dict,
    store_items: list,
    occ_items,
    *,
    strategy: Optional[dict] = None,
    expected_dppa: Optional[dict] = None,
    extra_budget_adj: float = 0.0,
    rem_total_override: Optional[int] = None,
) -> float:
    """
    计算带 1041 岚山吟子时，购入占槽救场道具 `occ_items`（精力药单瓶/多瓶组合、神之庇佑等）的真实槽位机会成本：
    - 未带 1041、rem_total <= 0、商品 orig_price == 0、或单品已达补货上限 (cur_r >= per_item_cap) 时恒返 0.0；
    - 精确递推 occ_items 消耗补货槽的分布 P(burn == k)，并按周末/刷店前预期可用总预算与预期 ΔPPA，
      复用 calc_arashiyama_bundle_restock_bonus 与 calc_keep_gold_ev 计算：
        SlotOppCost = sum_{k>=1} P(burn == k) * max(0.0, V_wknd(rem_total) - V_wknd(max(0, rem_total - k)))
    - 缺钱局（总预算填不满剩余槽位）自然得到 V(rem) == V(rem-1) ➔ 0.0，绝不误杀低金局买药。
    """
    prof = get_arashiyama_restock_profile(state)
    if not prof.get("active"):
        return 0.0
    rem_total = int(prof.get("rem_total", 0) or 0) if rem_total_override is None else max(0, int(rem_total_override))
    if rem_total <= 0:
        return 0.0

    if isinstance(occ_items, dict):
        occ_list = [occ_items]
    elif isinstance(occ_items, (list, tuple)):
        occ_list = [x for x in occ_items if isinstance(x, dict)]
    else:
        return 0.0
    if not occ_list:
        return 0.0

    shelf_by_id: dict[int, dict] = {}
    for sit in (store_items or []):
        if isinstance(sit, dict):
            sid = int(sit.get("id", 0) or 0)
            if sid > 0 and sid not in shelf_by_id:
                shelf_by_id[sid] = sit

    per_cap = int(prof.get("per_item_cap", 2) or 2)
    first_guar = bool(prof.get("first_guaranteed", False))
    base_p = float(prof.get("base_prob", 0.75) or 0.75)
    restock_tbl = prof.get("restock_tbl") or {}

    qty_by_id: dict[int, int] = {}
    synth_occ_qtys: list[int] = []
    occ_price_total = 0
    for oi in occ_list:
        iid = int(oi.get("id", 0) or 0)
        q_i = max(1, int(oi.get("qty", oi.get("count", 1)) or 1))
        p_i = max(0, int(oi.get("price", 0) or 0))
        occ_price_total += p_i * q_i
        if iid > 0:
            qty_by_id[iid] = qty_by_id.get(iid, 0) + q_i
        elif int(oi.get("orig_price", 0) or 0) > 0:
            synth_occ_qtys.append(q_i)

    # 精确递推每个占槽件的消耗槽分布
    burn_dist: dict[int, float] = {0: 1.0}
    occ_ids: set[int] = set(qty_by_id.keys())
    for iid, q_i in qty_by_id.items():
        shelf_it = shelf_by_id.get(iid) or {"id": iid, "price": 1, "num": q_i}
        if not can_item_consume_arashiyama_slot(shelf_it, state, profile=prof):
            continue
        cur_r = int(restock_tbl.get(iid, 0) or 0)
        # 按件递推 (tot_burns, item_burns)
        state_dist: dict[tuple[int, int], float] = {(tb, 0): pr for tb, pr in burn_dist.items()}
        for _ in range(q_i):
            nxt_dist: dict[tuple[int, int], float] = {}
            for (tb, ib), pr in state_dist.items():
                if pr <= 1e-9:
                    continue
                r_now = cur_r + ib
                if r_now >= per_cap or tb >= rem_total:
                    nxt_dist[(tb, ib)] = nxt_dist.get((tb, ib), 0.0) + pr
                    continue
                p_trig = 1.0 if (r_now == 0 and first_guar) else base_p
                if p_trig > 0.0:
                    nxt_dist[(tb + 1, ib + 1)] = nxt_dist.get((tb + 1, ib + 1), 0.0) + pr * p_trig
                if p_trig < 1.0:
                    nxt_dist[(tb, ib)] = nxt_dist.get((tb, ib), 0.0) + pr * (1.0 - p_trig)
            state_dist = nxt_dist
        burn_dist = {}
        for (tb, _), pr in state_dist.items():
            burn_dist[tb] = burn_dist.get(tb, 0.0) + pr
    for q_s in synth_occ_qtys:
        state_dist_s: dict[tuple[int, int], float] = {(tb, 0): pr for tb, pr in burn_dist.items()}
        for _ in range(q_s):
            nxt_dist_s: dict[tuple[int, int], float] = {}
            for (tb, ib), pr in state_dist_s.items():
                if pr <= 1e-9:
                    continue
                if ib >= per_cap or tb >= rem_total:
                    nxt_dist_s[(tb, ib)] = nxt_dist_s.get((tb, ib), 0.0) + pr
                    continue
                p_trig = 1.0 if (ib == 0 and first_guar) else base_p
                if p_trig > 0.0:
                    nxt_dist_s[(tb + 1, ib + 1)] = nxt_dist_s.get((tb + 1, ib + 1), 0.0) + pr * p_trig
                if p_trig < 1.0:
                    nxt_dist_s[(tb, ib)] = nxt_dist_s.get((tb, ib), 0.0) + pr * (1.0 - p_trig)
            state_dist_s = nxt_dist_s
        burn_dist = {}
        for (tb, _), pr in state_dist_s.items():
            burn_dist[tb] = burn_dist.get(tb, 0.0) + pr

    if sum(pr for k, pr in burn_dist.items() if k >= 1) <= 1e-9:
        return 0.0

    strat_eff = strategy if strategy is not None else get_default_strategy()
    if isinstance(strat_eff, dict) and "_focus_override" not in strat_eff:
        strat_eff = dict(strat_eff)
        strat_eff["_focus_override"] = get_active_focus(strat_eff)
    dppa_map = expected_dppa if expected_dppa is not None else calc_blizzard_cycle_expected_dppa(state)
    b_cycle = _estimate_arashi_cycle_budget(state, store_items, occ_price_total, extra_budget_adj=extra_budget_adj)
    if b_cycle < 0:
        return 0.0

    exp_r = infer_exp_round(state)
    is_clearance = is_final_clearance_round(state, exp_r)

    _kg_cache: dict[float, float] = {}

    def _kg_fn(g_val: float) -> float:
        gk = round(max(0.0, float(g_val)), 2)
        cv = _kg_cache.get(gk)
        if cv is None:
            cv = calc_keep_gold_ev(gk, state, strategy=strat_eff)
            _kg_cache[gk] = cv
        return cv

    picked_base, bud_rem_base = _build_arashi_shelf_restock_plan(
        state,
        store_items,
        b_cycle,
        rem_total,
        prof=prof,
        strategy=strat_eff,
        dppa_map=dppa_map,
        exclude_ids=occ_ids,
        keep_gold_fn=_kg_fn,
        is_clearance=is_clearance,
    )
    v_full = _eval_arashi_plan_value(
        picked_base,
        bud_rem_base,
        rem_total,
        state,
        prof=prof,
        keep_gold_fn=_kg_fn,
        is_clearance=is_clearance,
        strategy=strat_eff,
    )
    if v_full <= 0.0:
        return 0.0

    v_cache: dict[int, float] = {rem_total: v_full}
    opp_ev = 0.0
    for k_burn, pr in burn_dist.items():
        if k_burn <= 0 or pr <= 1e-9:
            continue
        rem_after = max(0, rem_total - k_burn)
        if rem_after not in v_cache:
            v_cache[rem_after] = _eval_arashi_plan_value(
                picked_base,
                bud_rem_base,
                rem_after,
                state,
                prof=prof,
                keep_gold_fn=_kg_fn,
                is_clearance=is_clearance,
                strategy=strat_eff,
            )
        opp_ev += pr * max(0.0, v_full - v_cache[rem_after])
    return round(max(0.0, opp_ev), 2)


def calc_arashiyama_exact_burn_losses(
    state: dict,
    store_items: list,
    max_burns: int,
    *,
    strategy: Optional[dict] = None,
    expected_dppa: Optional[dict] = None,
    extra_budget_adj: float = 0.0,
    exclude_ids: Optional[set[int]] = None,
    rem_total_override: Optional[int] = None,
    occ_price_total: int = 0,
) -> list[float]:
    """
    计算带 1041 岚山吟子时，确定消耗 k=0..max_burns 个补货槽对应的精确机会成本表 `[0.0, L(1), ..., L(max_burns)]`：
    - 复用与 `calc_arashiyama_slot_opp_cost` 100% 同源的货架清槽计划 `V_wknd(rem)`；
    - 供周日「怪味饮料+ 条件追补货连赌」反向归纳树做毫秒级逐槽边际核算（`ΔL = L(b+1) - L(b)`）。
    """
    n_k = max(0, int(max_burns))
    zeros = [0.0] * (n_k + 1)
    if n_k <= 0:
        return zeros
    prof = get_arashiyama_restock_profile(state)
    if not prof.get("active"):
        return zeros
    rem_total = int(prof.get("rem_total", 0) or 0) if rem_total_override is None else max(0, int(rem_total_override))
    if rem_total <= 0:
        return zeros

    strat_eff = strategy if strategy is not None else get_default_strategy()
    if isinstance(strat_eff, dict) and "_focus_override" not in strat_eff:
        strat_eff = dict(strat_eff)
        strat_eff["_focus_override"] = get_active_focus(strat_eff)
    dppa_map = expected_dppa if expected_dppa is not None else calc_blizzard_cycle_expected_dppa(state)
    b_cycle = _estimate_arashi_cycle_budget(
        state,
        store_items or [],
        max(0, int(occ_price_total)),
        extra_budget_adj=extra_budget_adj,
    )
    if b_cycle <= 0:
        return zeros

    exp_r = infer_exp_round(state)
    is_clearance = is_final_clearance_round(state, exp_r)

    _kg_cache: dict[float, float] = {}

    def _kg_fn(g_val: float) -> float:
        gk = round(max(0.0, float(g_val)), 2)
        cv = _kg_cache.get(gk)
        if cv is None:
            cv = calc_keep_gold_ev(gk, state, strategy=strat_eff)
            _kg_cache[gk] = cv
        return cv

    excl = set(exclude_ids or set())
    picked_base, bud_rem_base = _build_arashi_shelf_restock_plan(
        state,
        store_items or [],
        b_cycle,
        rem_total,
        prof=prof,
        strategy=strat_eff,
        dppa_map=dppa_map,
        exclude_ids=excl,
        keep_gold_fn=_kg_fn,
        is_clearance=is_clearance,
    )
    v_full = _eval_arashi_plan_value(
        picked_base,
        bud_rem_base,
        rem_total,
        state,
        prof=prof,
        keep_gold_fn=_kg_fn,
        is_clearance=is_clearance,
        strategy=strat_eff,
    )
    if v_full <= 0.0:
        return zeros

    losses = [0.0]
    v_cache: dict[int, float] = {rem_total: v_full}
    for k_burn in range(1, n_k + 1):
        rem_after = max(0, rem_total - k_burn)
        if rem_after not in v_cache:
            v_cache[rem_after] = _eval_arashi_plan_value(
                picked_base,
                bud_rem_base,
                rem_after,
                state,
                prof=prof,
                keep_gold_fn=_kg_fn,
                is_clearance=is_clearance,
                strategy=strat_eff,
            )
        losses.append(round(max(0.0, v_full - v_cache[rem_after]), 2))
    return losses


def eval_arashiyama_midweek_early_drain(
    state: dict,
    store_items: list,
    pot_price: int,
    *,
    strategy: Optional[dict] = None,
    scored_cmds: Optional[list] = None,
    expected_dppa: Optional[dict] = None,
    exclude_item_ids: Optional[set[int]] = None,
    allow_w1_weekend: bool = False,
    allow_sunday_clearance: bool = False,
) -> dict:
    """
    评估「方案 B：周中先清满 1041 岚山补货槽至 rem_total == 0，再立刻买救场药/庇佑」的可行性与总成本：
    - 仅在雪原商店流、带 1041、rem_total > 0 且处于平日延后窗（is_blz_defer_ppa_weekday）时评估；
    - 严守「清到 rem_total == 0 即停」铁律：仅计入可继续触发补货 (cur_r < per_item_cap) 的正净 EV 属性货/白神 2★ 特供，
      绝不把已满补副本（如 2★ +75%）与 0 金赠礼拉进周中；
    - 成本由两部分组成：
      1) ppa_loss：提前在周中购入这批清槽件放弃的预期 ΔPPA 属性损失；
      2) sub_loss：周中立即可用现金受限导致的换槽差价 max(0, V_wknd(rem_total) - V_early(rem_total))；
    - 预算不足或货架可补货属性货无法把 rem_total 期望清到 0 时返回 feasible=False。
    """
    dppa_map = expected_dppa if expected_dppa is not None else calc_blizzard_cycle_expected_dppa(state)
    infeasible = {
        "feasible": False,
        "early_clear_cost": 0.0,
        "ppa_loss": 0.0,
        "sub_loss": 0.0,
        "drain_item_ids": [],
        "expected_dppa": dppa_map,
    }
    if not store_items or not is_blizzard_chapter(state):
        return infeasible

    prof = get_arashiyama_restock_profile(state)
    rem_total = int(prof.get("rem_total", 0) or 0)
    if not prof.get("active") or rem_total <= 0:
        return infeasible

    strat_eff = strategy if strategy is not None else get_default_strategy()
    if isinstance(strat_eff, dict) and "_focus_override" not in strat_eff:
        strat_eff = dict(strat_eff)
        strat_eff["_focus_override"] = get_active_focus(strat_eff)
    arch_key, _, _ = fast_strategy_archetype(strat_eff)
    if arch_key != "store":
        return infeasible

    exp_r = infer_exp_round(state)
    if is_bliz_shop_cycle_terminal_weekday(state, exp_r) or is_match_day_round(state, exp_r):
        return infeasible
    is_w1_weekend_call = bool(allow_w1_weekend and exp_r in (6, 7))
    is_sun_clearance_call = bool(allow_sunday_clearance and exp_r > 7 and exp_r % 7 == 0)
    # 默认仅平日延后窗评估；当显式允许 W1 周末或常规周日清槽时放行
    wd_rounds = blizzard_weekday_rounds_for_state(state)
    if (exp_r not in wd_rounds) and (not is_w1_weekend_call) and (not is_sun_clearance_call):
        return infeasible

    cid = int(state.get("chapter_cfg_id", 7) or 7)
    active_states = state.get("active_states") or set()
    state_rounds = state.get("state_rounds") or {}
    is_free_spree_last = (377 in active_states) and (int(state_rounds.get(377, 1) or 1) <= 1)
    is_blz_ch6_r43_defer = (cid == 6 and exp_r == 43 and not is_free_spree_last)
    is_blz_defer_ppa_weekday = bool(has_pending_blizzard_shop_ppa_growth(state) or is_blz_ch6_r43_defer)
    if (not is_sun_clearance_call) and (not is_blz_defer_ppa_weekday):
        return infeasible

    gold_now = max(0, int(state.get("gold", 0) or 0))
    gold_task = state.get("active_gold_task")
    has_gold_task = bool(
        gold_task
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    )
    gt_min_unlock = int((gold_task or {}).get("target", (gold_task or {}).get("target_gold", 650)) or 650) + 30
    if has_gold_task and gold_now < gt_min_unlock:
        return infeasible

    pool_pure, _ = get_blizzard_deferred_cash_gift_pool(state, allow_ppa_mixed=False)
    hard_gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strat_eff)
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1
    liquidity_pad = 0 if (day_idx == 4 or exp_r == 43 or is_w1_weekend_call or is_sun_clearance_call) else 30
    b_drain = max(0, gold_now + int(pool_pure) - max(0, int(pot_price or 0)) - int(hard_gold_reserve) - liquidity_pad)

    _kg_cache: dict[float, float] = {}

    def _kg_fn(g_val: float) -> float:
        gk = round(max(0.0, float(g_val)), 2)
        cv = _kg_cache.get(gk)
        if cv is None:
            cv = calc_keep_gold_ev(gk, state, strategy=strat_eff)
            _kg_cache[gk] = cv
        return cv

    g_ref = max(float(gold_now), 100.0)
    span_g = min(100.0, g_ref)
    g_opp_u = max(0.0, (_kg_fn(g_ref) - _kg_fn(g_ref - span_g)) / max(1.0, span_g))

    excl_ids = set(exclude_item_ids or set())
    per_cap = int(prof.get("per_item_cap", 2) or 2)
    first_guar = bool(prof.get("first_guaranteed", False))
    base_p = float(prof.get("base_prob", 0.75) or 0.75)
    restock_tbl = prof.get("restock_tbl") or {}

    drain_cands: list[dict] = []
    for sit in store_items:
        if not isinstance(sit, dict) or not is_store_item_buyable(sit):
            continue
        sid = int(sit.get("id", 0) or 0)
        if sid <= 0 or sid in excl_ids:
            continue
        if not can_item_consume_arashiyama_slot(sit, state, profile=prof):
            continue
        s_price = max(0, int(sit.get("price", 0) or 0))
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(sid, s_price, state)
        if is_shira_free or sid in SHIRAKAMI_SUPER_DRINK_PS or sid in SHIRAKAMI_SPECIAL_DRINK_PS:
            continue
        s_meta = get_store_item_meta(sid, state)
        if is_shira_sp:
            u_ev_now = 95.0
            cat_s = "special"
        else:
            if not s_meta or s_meta.get("cat") != "stat":
                continue
            u_ev_now = float(calc_shop_stat_item_ev(sid, state, strat_eff, cnt=1).get("ev", 0.0) or 0.0)
            cat_s = "stat"
        if u_ev_now <= 0.0:
            continue
        # 单件在当前金价下须净赚 > 0（防止垃圾件硬充清槽）
        if (u_ev_now - float(s_price) * g_opp_u) <= 0.0:
            continue
        if s_price > b_drain:
            continue
        u_ev_wknd, loss_ratio = _scale_stat_ev_by_expected_dppa(
            u_ev_now, state, is_shira_sp=is_shira_sp, meta=s_meta, dppa_map=dppa_map
        )
        cur_r = int(restock_tbl.get(sid, 0) or 0)
        obs_pct = get_shelf_item_restock_effect_pct(sid, state)
        raw_now = u_ev_now / (1.0 + obs_pct / 100.0) if obs_pct > 0 else u_ev_now
        m_ar = calc_arashiyama_item_chain_metrics(
            sid,
            s_price,
            u_ev_now,
            b_drain,
            g_opp_u,
            state,
            profile=prof,
            is_restockable=True,
            stock_num=max(1, int(sit.get("num", 1) or 1)),
            is_stat_like=True,
            strategy=strat_eff,
        )
        if not m_ar.get("can_restock"):
            continue
        drain_cands.append({
            "id": sid,
            "price": s_price,
            "cat": cat_s,
            "stock": max(1, int(sit.get("num", 1) or 1)),
            "cur_r": cur_r,
            "rem_i": max(0, per_cap - cur_r),
            "u_ev_now": u_ev_now,
            "raw_now": raw_now,
            "loss_ratio": loss_ratio,
            "is_stacking": bool(m_ar.get("is_stacking", False)),
            "per_slot_net": float(m_ar.get("per_slot_net_ev", 0.0) or 0.0),
            "roi": (float(m_ar.get("per_slot_net_ev", 0.0) or 0.0) / float(s_price)) if s_price > 0 else 999.0,
            "tie_score": 0.0 if is_shira_sp else calc_shop_stat_tie_score(sid, state),
        })

    if not drain_cands:
        return infeasible

    full_clear_est = sum(int(c["price"]) * int(c["rem_i"]) for c in drain_cands)
    is_gold_tight = (not prof.get("has_hk2")) and (b_drain < full_clear_est)
    if is_gold_tight:
        drain_cands.sort(
            key=lambda c: (1 if c["cat"] == "special" else 0, c["roi"], c["per_slot_net"], -c["price"], c["tie_score"]),
            reverse=True,
        )
    else:
        drain_cands.sort(
            key=lambda c: (
                1 if c["cat"] == "special" else 0,
                1 if c["is_stacking"] else 0,
                c["per_slot_net"],
                c["u_ev_now"],
                c["price"],
                c["tie_score"],
            ),
            reverse=True,
        )

    # 模拟逐件购买直至期望触发补货次数累计清满 rem_total（严守「清到 0 槽即停」，不计满补最后一份副本）
    has_hinata = get_hinata_rebate_cap(state) > 0
    sim_bc = int(state.get("normal_store_buy_cnt", 0) or 0)
    bud_left = float(b_drain)
    slots_needed = float(rem_total)
    max_possible_slots = 0
    ppa_loss_acc = 0.0
    drain_ids: list[int] = []

    for c in drain_cands:
        if slots_needed <= 1e-6:
            break
        p_c = int(c["price"])
        cur_r = int(c["cur_r"])
        rem_i = int(c["rem_i"])
        if rem_i <= 0 or (p_c > 0 and bud_left < float(p_c)):
            continue

        used_this = False
        # 1) 初始货架存货（最多 stock 份，每份都能尝试触发 1 槽；实际只买至多 min(stock, rem_i) 份）
        surv = 1.0
        for step_idx in range(rem_i):
            if slots_needed <= 1e-6:
                break
            t_r = cur_r + step_idx + 1  # 本次购买要冲的是第 t_r 槽
            # step_idx == 0 买当前货架上的那件（必存在，概率 1.0）；
            # step_idx >= 1 买的是前一步触发补货出的副本（存在概率 surv），冲下一槽；
            # 注意第 per_cap 槽触发补出的最后 1 份副本绝不在周中购买！
            if step_idx == 0:
                exist_prob = 1.0
                step_ev_now = float(c["u_ev_now"])
                p_trig = 1.0 if (t_r == 1 and first_guar) else base_p
            else:
                exist_prob = surv
                b_pct_prev = arashiyama_restock_bonus_pct(cur_r + step_idx, prof)
                step_ev_now = float(c["raw_now"]) * (1.0 + b_pct_prev / 100.0)
                p_trig = base_p

            exp_slots_step = exist_prob * p_trig
            if exp_slots_step <= 1e-6:
                break
            frac = min(1.0, slots_needed / exp_slots_step)
            exp_buys = exist_prob * frac
            exp_cost = float(p_c) * exp_buys
            if p_c > 0 and bud_left + 1e-6 < (float(p_c) if step_idx == 0 else exp_cost):
                break

            bud_left = max(0.0, bud_left - exp_cost)
            if has_hinata and exp_buys >= 0.5:
                step_b_int = max(1, int(round(exp_buys)))
                imm_h = calc_hinata_buy3_rebate(
                    state, cur_buy_cnt=sim_bc, step_buys=step_b_int, allow_progress_credit=False
                )[0]
                bud_left += float(imm_h)
                sim_bc += step_b_int

            ppa_loss_acc += exp_buys * step_ev_now * float(c["loss_ratio"])
            slots_needed = max(0.0, slots_needed - exp_slots_step * frac)
            max_possible_slots += 1
            used_this = True
            surv = exist_prob * p_trig
        if used_this:
            drain_ids.append(int(c["id"]))

    # 可行性判定：既要最大可触发槽数 >= rem_total，且期望清槽进度达标（允许 0★ 0.75^2 尾差容忍并按残余槽折算成本）
    if max_possible_slots < rem_total or slots_needed > max(0.25, 0.20 * float(rem_total)):
        return infeasible

    # 2) 现金受限导致的换槽差价 sub_loss = max(0, V_wknd(全货架) - V_wknd(仅限周中实际清槽选中商品))
    # 若周中预算已足够按与周末相同的最高优先级清槽，则二者选中集合一致、换槽损严格为 0；
    # 仅当周中现钱不足被迫用次优货凑清槽时产生真实的换槽差价。
    b_cycle = _estimate_arashi_cycle_budget(state, store_items, pot_price)
    pk_wknd, br_wknd = _build_arashi_shelf_restock_plan(
        state,
        store_items,
        b_cycle,
        rem_total,
        prof=prof,
        strategy=strat_eff,
        dppa_map=dppa_map,
        exclude_ids=excl_ids,
        keep_gold_fn=_kg_fn,
        is_clearance=False,
    )
    v_wknd = _eval_arashi_plan_value(
        pk_wknd, br_wknd, rem_total, state, prof=prof, keep_gold_fn=_kg_fn, is_clearance=False, strategy=strat_eff
    )
    pk_sel, br_sel = _build_arashi_shelf_restock_plan(
        state,
        store_items,
        b_cycle,
        rem_total,
        prof=prof,
        strategy=strat_eff,
        dppa_map=dppa_map,
        exclude_ids=excl_ids,
        keep_gold_fn=_kg_fn,
        is_clearance=False,
        allowed_ids=set(drain_ids),
    )
    v_early = _eval_arashi_plan_value(
        pk_sel, br_sel, rem_total, state, prof=prof, keep_gold_fn=_kg_fn, is_clearance=False, strategy=strat_eff
    )
    sub_loss = max(0.0, v_wknd - v_early)
    # 若存在微小残余期望槽位（0★ 概率尾），补记对应比例槽损
    rem_tail_loss = 0.0
    if slots_needed > 1e-6 and v_wknd > 0.0:
        rem_tail_loss = (slots_needed / float(rem_total)) * (v_wknd / float(rem_total))

    total_cost = round(max(0.0, ppa_loss_acc + sub_loss + rem_tail_loss), 2)
    return {
        "feasible": True,
        "early_clear_cost": total_cost,
        "ppa_loss": round(ppa_loss_acc, 2),
        "sub_loss": round(sub_loss + rem_tail_loss, 2),
        "drain_item_ids": drain_ids,
        "expected_dppa": dppa_map,
    }


def eval_equip_boost_shop_advice(
    subcat: str,
    meta: dict,
    price: int,
    state: dict,
    scored_cmds: list,
    exp_r: int,
    day_idx: int,
    strategy: Optional[dict] = None,
    *,
    item_id: Optional[int] = None,
) -> dict:
    """
    统一裁决商店『器材指导教程/教程+(20010/20020/31103/31104, state=337)』与『器材指导书/书+(1181/1182/31067/31068, state=301/302)』的购买建议：
    - 据官方 states.json 与 2026-12-27 实机日志实证，上述 Buff 全部绑定 condition_id=1158（训练有金圈），仅在暴击训练（金圈/彩圈 val>=1）时生效；
      且 state=337 无条件附带「所有训练精力消耗+10%」副作用（多本线性叠层，非暴击训亦照扣）；
    - 因此当卡组尚无任何可暴击器材（熟练度均 <70，排除口哨/吱神）或当回合最优训练本身无暴击圈（仅白圈合训 val=0）时，严禁推荐买入；
    - 带岚山（1041）且本轮 6 补货槽未满时，额外扣除触发补货挤占同店高 EV 属性件的边际槽位机会成本（满 6/6 槽后自动归零）。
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
    is_bliz_eb = is_blizzard_chapter(state)
    _allow_mon_train = (exp_r in (1, 8, 22, 36)) if is_bliz_eb else (exp_r in (1, 22))
    in_window = cov_trains >= 2 and day_idx != 5 and (_allow_mon_train or day_idx in (1, 2, 3) or has_sat)
    if not in_window:
        if day_idx == 4 and not has_sat and crit_cnt >= 1:
            res["friday_trap"] = True
        return res

    # 将实机暴击预览面板增幅 × 队友/经理合训倍率 (total_bonus) 换算为统一 EV 标尺（锚定 1 EV = 0.5 终局 Rank），
    # 再与全周期留金机会成本 + 岚山补货槽机会成本同尺比价；
    # 东部 ch5 实机标定 +20%/+30%/+40% → 0.0073/pct；雪原后期自带高训练加成加算稀释（实机 Store 36 90→113 实测 +25.6% → 0.0064/pct）
    props_eb = state.get("props", {})
    prop_max_eb = state.get("prop_max", {})
    rem_tr_eb = get_remaining_trains(state)
    avg_w1200 = sum(
        calc_1200_marginal_weight(sid_k, props_eb, prop_max_eb, rem_tr_eb)
        for sid_k in (101, 102, 103, 104, 105, 106)
    ) / 6.0
    if exp_r >= 43:
        gold_opp = calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy)
    else:
        gold_opp = round(
            calc_keep_gold_ev(gold, state, strategy=strategy)
            - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy),
            1,
        )
    arashi_slot_opp = calc_arashiyama_non_stat_slot_opp_ev(
        item_id, price, state, strategy=strategy, meta=meta
    )

    # 当回合合训倍率：优先复用 score_training_turn 产出的 expected_bonus_pct；仅无字段的简化测试桩按在场同伴估算
    if best_train and "expected_bonus_pct" in best_train:
        now_bonus_mult = max(1.0, min(4.5, float(best_train.get("expected_bonus_pct") or 100.0) / 100.0))
    elif best_cmd and ("mate_count" in best_cmd or "is_manager" in best_cmd or "has_xiaodeng" in best_cmd):
        has_comp_now = int(best_cmd.get("mate_count", 0) or 0) > 0 or cmd_has_companion_npc(best_cmd, state)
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

    lineup_all_eb = set(state.get("teammate_char_ids") or []) | (
        {state["main_char_id"]} if state.get("main_char_id") else set()
    )
    synergy_hits = sum(1 for cid in (1046, 1035, 1007, 1012, 1030, 1031, 1001) if cid in lineup_all_eb)
    arch_key_eb, _, _ = fast_strategy_archetype(strategy)
    if arch_key_eb == "training":
        fut_bonus_mult = min(2.55, 1.95 + 0.15 * synergy_hits)
    else:
        # 商店/扭蛋/小游戏流派中后期训练底盘显著低于纯训练流（雪原 Store 36 实测 T2/T3 零层彩圈底盘约 54）
        stage_panel *= 0.85
        fut_bonus_mult = min(2.15, 1.35 + 0.12 * synergy_hits)
    fut_base_panel = 0.65 * stage_panel + 0.35 * min(95.0, max(32.0, float(panel_gain)))
    # 雪原中后期（W4+，exp_r >= 22）建筑与强化训练加成基数高导致 +40% 加算稀释（Store 36 实测 90->113 = +25.6% → 0.0064/pct）
    delta_per_pct = 0.0064 if (is_bliz_eb and exp_r >= 22) else 0.0073

    if subcat == "equip_boost_ps":
        if ps >= 78 and (rainbow_cnt >= 1 or (gold_cnt >= 1 and panel_gain >= 36)):
            crit_pct = int(meta.get("crit_bonus_pct", 40) or 40)
            panel_delta_ratio = crit_pct * delta_per_pct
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
            res["arashi_slot_opp"] = arashi_slot_opp
            if est_ev <= gold_opp + arashi_slot_opp + min_margin:
                return res
            res["recommend"] = True
            if cov_trains < 3:
                res["level"] = "推荐"
            res["now_boost"] = now_b
    elif subcat == "equip_boost_free":
        if crit_cnt >= 1:
            crit_pct = int(meta.get("crit_bonus_pct", 20) or 20)
            panel_delta_ratio = crit_pct * delta_per_pct
            now_panel_delta = panel_gain * panel_delta_ratio
            now_b = max(5, int(round(now_panel_delta)))
            now_ev_raw = now_panel_delta * now_bonus_mult * p_succ_now
            fut_per_turn_raw = p_crit_fut * (fut_base_panel * panel_delta_ratio) * fut_bonus_mult
            est_raw = now_ev_raw + max(0, cov_trains - 1) * fut_per_turn_raw
            est_ev = round(est_raw * avg_w1200, 1)
            min_margin = 2.0 if exp_r >= 43 else 0.0
            res["est_ev"] = est_ev
            res["gold_opp"] = gold_opp
            res["arashi_slot_opp"] = arashi_slot_opp
            if est_ev <= gold_opp + arashi_slot_opp + min_margin:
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
    if not store_items:
        return None
    active_states_rp = state.get("active_states") or set()
    state_rounds_rp = state.get("state_rounds") or {}
    is_377_last_rp = (377 in active_states_rp) and (int(state_rounds_rp.get(377, 1) or 1) <= 1)
    is_zero_only_refresh = (
        exp_r != 9
        and (is_fixed_shop_refresh_weekday(exp_r) or is_ryuguji_650_pre_refresh_eve(state, exp_r) or is_377_last_rp)
    )
    # 付费囤药仍仅限 R09；其余刷店前夜（R44/R30 龙宫寺）与 377 买单末日仅放行 0 金非赌稳药（如名雪折 0 金 31000 / 2★ 30063）
    if exp_r != 9 and not is_zero_only_refresh:
        return None
    has_sat_rp = has_doumeki_in_lineup(state)
    is_blz_rp = is_blizzard_chapter(state)
    if is_blz_rp and int(state.get("chapter_cfg_id", 7) or 7) == 7:
        no_more_tr_rp = (exp_r >= 43) or (exp_r >= 41 and not has_sat_rp)
    else:
        no_more_tr_rp = (exp_r >= 49) or (exp_r == 48 and not has_sat_rp)
    if no_more_tr_rp:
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
        meta_p = get_store_item_meta(iid_p, state) or {}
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
    has_zero_gold_safe_pot_r09 = any(
        is_store_item_buyable(it)
        and int(it.get("price", 0) or 0) == 0
        and is_store_item_arashiyama_restockable(it, state)
        and (lambda m: bool(m and m.get("cat") == "stamina" and not m.get("is_gamble") and int(m.get("stat_delta", 0) or 0) >= 0))(
            get_stamina_potion_meta(int(it.get("id", 0) or 0), 0, state) or get_store_item_meta(int(it.get("id", 0) or 0), state)
        )
        for it in store_items
    )
    if is_zero_only_refresh and not has_zero_gold_safe_pot_r09:
        return None
    if gold <= effective_reserve and not has_zero_gold_safe_pot_r09:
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
            if is_zero_only_refresh and price != 0:
                continue
            # 方案 B 防重：orig_price == 0 的 0★ 白神特制饮料 (30043..30049) 仅走真免费通道，绝不在囤药器双发
            if price == 0 and not is_store_item_arashiyama_restockable(it, state):
                continue
            meta = get_stamina_potion_meta(iid, price, state) if price == 0 else get_store_item_meta(iid, state)
            if not meta or meta.get("cat") != "stamina":
                continue
            if meta.get("is_gamble") or int(meta.get("stat_delta", 0) or 0) < 0:
                continue
            if price < 0 or (price > 0 and price > spendable):
                continue
            ps_gain, _ = get_store_potion_effective_ps(meta, state)
            if ps_gain <= 0:
                continue

            ps_pre_1 = min(ps_cap, cur_ps + ps_gain)
            eff_now = ps_pre_1 - cur_ps
            if price == 0:
                # 0 金非赌稳药（如名雪折 0 金 31000 / 2★ 30063）刷店前夜/买单末日清尾：
                # 与 calc_free_pure_stamina_qty 同源，缺体 >= 8 且允许单瓶小额溢出 <= 8
                if (ps_cap - cur_ps) < 8:
                    continue
                if eff_now < max(8, ps_gain - 8):
                    continue
                ps_next_0 = min(ps_cap, max(0, cur_ps + best_ps_delta) + wk_next_heal)
                ps_next_1 = min(ps_cap, max(0, ps_pre_1 + best_ps_delta) + wk_next_heal)
                dv_ps = calc_stamina_potential_delta(
                    cur_ps,
                    ps_pre_1,
                    state,
                    is_weekend=False,
                    strategy=strategy,
                    vps_scale_override=get_weekday_supply_vps_scale(strategy),
                )
                stat_ev = estimate_potion_stat_ev(meta, state, strategy=strategy)
                net_ev = dv_ps + stat_ev
                if net_ev <= 0.0:
                    continue
                imm_reb_r09 = 0
                score_key = (1e6 + net_ev, net_ev, 0)
            else:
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
                    vps_scale_override=get_weekday_supply_vps_scale(strategy),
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


def eval_teammate_emoji_shop_advice(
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
    *,
    item_id: Optional[int] = None,
) -> dict:
    """
    统一评估商店『同心护符』(21010 / 雪原 31106, 5天全队友表情+5%) 的平日购买建议：
    - 训练流 (training / strategy=None)：无岚山占槽时 100% 维持原有口径零漂移；
    - 非训练流 (store / gacha / minigame)：按低合训倍率重估 est_ev，并与 calc_keep_gold_ev 真实边际金价比价；
    - 带岚山（1041）且本轮 6 补货槽未满时，额外扣除触发补货挤占同店高 EV 属性件的边际槽位机会成本。
    """
    arch_key, _, _ = fast_strategy_archetype(strategy)
    arashi_slot_opp = calc_arashiyama_non_stat_slot_opp_ev(
        item_id, price, state, strategy=strategy
    )
    if arch_key == "training":
        now_bonus = (
            max(3, int(round(panel_gain * 0.05 * eff_mates_now * (1.25 if eff_mates_now >= 1.8 else 1.0))))
            if eff_mates_now >= 1
            else 0
        )
        est_ev = now_bonus * 1.15 + max(0, cov_trains - 1) * 11.5
        if exp_r >= 43:
            gold_opp = calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy)
            worth_ok = est_ev > gold_opp + arashi_slot_opp + 2.0
        elif arashi_slot_opp > 0.0:
            gold_opp = (
                calc_keep_gold_ev(gold, state, strategy=strategy)
                - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy)
            )
            worth_ok = est_ev > gold_opp + arashi_slot_opp
        else:
            worth_ok = True
    else:
        now_bonus = max(2, int(round(panel_gain * 0.05 * eff_mates_now * 0.60))) if eff_mates_now >= 1 else 0
        est_ev = now_bonus * 1.0 + max(0, cov_trains - 1) * 5.2
        if exp_r >= 43:
            gold_opp = calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy)
        else:
            gold_opp = (
                calc_keep_gold_ev(gold, state, strategy=strategy)
                - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy)
            )
        worth_ok = est_ev > gold_opp + arashi_slot_opp + 4.0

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
        "arashi_slot_opp": arashi_slot_opp,
    }


def eval_store_gold_lottery_buy(
    it: dict,
    state: dict,
    *,
    strategy: Optional[dict] = None,
    avail_gold: Optional[int] = None,
    pot_reserve: int = 0,
    is_final: bool = False,
    cash_gap: Optional[int] = None,
) -> Optional[dict]:
    """
    统一评估商店随机零用钱商品（cat == 'gold'，即大乐透 31047 / 1121，面板随机 20~200 零用钱、均值 110 金）：
    - 正期望套利卡：只要基础均值 > 售价、买得起且不会因极端保底(20金)击穿救命药或龙宫寺存钱线即推荐先买生钱；
    - 终局清仓(is_final=True)仅在当前现金买不空货架正 EV 属性货（cash_gap > 0）时推荐，现金已溢出时不抢岚山补货槽；
    - 雪原实机证实吃商店效果加成（实测单次开出 +229 金），此处保守按基础均值 110 金核算确保绝不虚高。
    """
    if not isinstance(it, dict) or not is_store_item_buyable(it):
        return None
    iid = int(it.get("id", 0) or 0)
    meta = get_store_item_meta(iid, state)
    if not meta or meta.get("cat") != "gold":
        return None
    price = max(0, int(it.get("price", 0) or 0))
    gold_now = int(state.get("gold", 0) or 0) if avail_gold is None else int(avail_gold)
    if gold_now < price:
        return None

    gold_min = max(0, int(meta.get("gold_min", 20) or 20))
    gold_max = max(gold_min, int(meta.get("gold_max", 200) or 200))
    base_gold_ev = float(meta.get("gold_ev", (gold_min + gold_max) / 2.0) or 110.0)
    net_gold_ev = base_gold_ev - float(price)
    if net_gold_ev <= 0.0:
        return None

    worst_loss = max(0, price - gold_min)
    # 龙宫寺存钱任务期护栏：若存在极端亏损风险且开出保底会跌破目标线，保守不赌
    exp_r = infer_exp_round(state)
    gold_task = state.get("active_gold_task")
    has_gold_task = bool(
        isinstance(gold_task, dict)
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    )
    if has_gold_task and worst_loss > 0:
        target_g = int(gold_task.get("target", gold_task.get("target_gold", 650)) or 650)
        if gold_now - worst_loss < target_g:
            return None

    # 救命药现金安全护栏：开出保底 20 金后仍须买得起当前救命药
    if pot_reserve > 0 and (gold_now - worst_loss) < int(pot_reserve):
        return None

    if is_final:
        if cash_gap is not None and int(cash_gap) <= 0:
            return None
        # 终局缺钱时，期望净增的每一金都能转化成高 ROI 属性货（保守 0.70 EV/金）
        eff_unit_g = 0.70
        gross_ev = round(base_gold_ev * eff_unit_g, 1)
        net_ev = round(net_gold_ev * eff_unit_g, 1)
    else:
        kg_now = calc_keep_gold_ev(gold_now, state, strategy=strategy)
        kg_after_net = calc_keep_gold_ev(gold_now + net_gold_ev, state, strategy=strategy)
        kg_unit = max(0.0, (kg_after_net - kg_now) / max(1.0, net_gold_ev))
        arch_k, _, _ = fast_strategy_archetype(strategy)
        # 商店流或本轮货架尚有买不空的高 EV 商品时，生钱边际价值不低于货架置换底线
        floor_unit = 0.45 if arch_k == "store" else 0.30
        if cash_gap is not None and int(cash_gap) > 0:
            floor_unit = max(floor_unit, 0.55)
        eff_unit_g = max(kg_unit, floor_unit)
        buy5_ev = calc_blizzard_buy5_marginal_ev(state, strategy=strategy, step_buys=1) if is_blizzard_chapter(state) else 0.0
        _, hinata_eff = calc_hinata_buy3_rebate(state, step_buys=1)
        extra_ev = buy5_ev + float(hinata_eff) * eff_unit_g
        gross_ev = round(base_gold_ev * eff_unit_g + extra_ev, 1)
        net_ev = round(net_gold_ev * eff_unit_g + extra_ev, 1)

    if net_ev < 8.0 and worst_loss > 0:
        return None

    nm = clean_store_item_display_name(str(meta.get("name") or "大乐透"))
    return {
        "recommend": True,
        "id": iid,
        "name": nm,
        "price": price,
        "gold_min": gold_min,
        "gold_max": gold_max,
        "gold_ev": round(base_gold_ev, 1),
        "net_gold_ev": round(net_gold_ev, 1),
        "worst_loss": worst_loss,
        "gross_ev": gross_ev,
        "net_ev": net_ev,
        "tag": f"均赚+{int(round(net_gold_ev))}金",
    }


def eval_weekday_store_stat_buy_advice(
    state: dict,
    store_items: list,
    *,
    strategy: Optional[dict] = None,
    scored_cmds: Optional[list] = None,
    force_arashi_drain: bool = False,
    arashi_drain_ids: Optional[set[int]] = None,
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
    if isinstance(strategy, dict) and "_focus_override" not in strategy:
        strategy = dict(strategy)
        strategy["_focus_override"] = get_active_focus(strategy)
    tctx = build_turn_context(state, strategy)
    arch_key = tctx.arch_key
    exp_r = tctx.exp_round
    is_ryuguji_eve = is_ryuguji_650_pre_refresh_eve(state, exp_r)
    is_refresh_day = bool(tctx.is_fixed_shop_refresh_weekday or is_ryuguji_eve)
    is_blz_refresh_open = tctx.is_bliz and is_refresh_day
    has_zero_gold_stat_item = any(
        is_store_item_buyable(it)
        and int(it.get("price", 0) or 0) == 0
        and not is_blizzard_deferred_free_gift(it, state)
        and (lambda m: bool(m and m.get("cat") == "stat"))(
            get_store_item_meta(int(it.get("id", 0) or 0), state)
        )
        for it in store_items
    )
    has_pure_pos_ps_cap_item = any(
        is_store_item_buyable(it)
        and (lambda m: bool(m and is_pure_ps_cap_store_item(m) and int(m.get("ps_cap_delta", 0) or 0) > 0))(
            get_store_item_meta(int(it.get("id", 0) or 0), state)
        )
        for it in store_items
    )
    if arch_key != "store" and not is_blz_refresh_open and not has_zero_gold_stat_item and not has_pure_pos_ps_cap_item:
        return None
    has_shira_paid_item = (
        arch_key == "store"
        and any(
            (lambda r: r[0] and not r[1])(is_shirakami_special_store_item(it.get("id", 0), it.get("price", 0), state))
            and int(it.get("id", 0) or 0) not in SHIRAKAMI_SUPER_DRINK_PS
            for it in store_items
            if is_store_item_buyable(it)
        )
    )
    has_shira_zero_gold_item = (
        has_shira_paid_item
        and any(
            int(it.get("price", 0) or 0) == 0
            and (lambda r: r[0] and not r[1])(is_shirakami_special_store_item(it.get("id", 0), it.get("price", 0), state))
            and int(it.get("id", 0) or 0) not in SHIRAKAMI_SUPER_DRINK_PS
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
    gt_min_unlock = int((gold_task or {}).get("target", (gold_task or {}).get("target_gold", 650)) or 650) + 30
    if has_gold_task and (not is_ryuguji_eve) and gold < gt_min_unlock and not has_shira_zero_gold_item and not has_zero_gold_stat_item:
        return None

    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    pot_reserve, _ = calc_weekday_shop_potion_reserve(state, scored_cmds=scored_cmds)
    spendable = (gold - gold_reserve) if force_arashi_drain else (gold - gold_reserve - pot_reserve)
    if spendable <= 0 and (not has_shira_paid_item or (is_ryuguji_eve and not has_shira_zero_gold_item)) and not has_zero_gold_stat_item:
        return None

    min_net_ev = (2.0 if is_refresh_day else 6.0) if arch_key == "store" else 8.0
    cid_wd = int(state.get("chapter_cfg_id", 7) or 7)
    active_states_wd = state.get("active_states") or set()
    state_rounds_wd = state.get("state_rounds") or {}
    is_free_spree_last_wd = (377 in active_states_wd) and (int(state_rounds_wd.get(377, 1) or 1) <= 1)
    # 第七周（49R 剧本 ch6/ch5）无特殊情况不提前扫属性货，与前几周同口径：
    # - R43 周一留至 R44 周二刷店前夜统一扫；R44 周二正常解封扫空 store_id=14；
    # - R45 周三刷新毕业终店 store_id=23 后一路延续至 R49 决赛前不刷店，R45~R47 统一留至周末最后一场比赛前清仓
    #   （既吃满 R46 末训产材与 1200 折半缓冲，也统筹最终现金池/岚山槽/日向返现；ch7 R43 终战清仓与买单末日豁免）。
    is_w7_non_refresh_defer = (
        (exp_r in (43, 45, 46, 47))
        and not (is_blizzard_chapter(state) and cid_wd == 7)
        and not is_free_spree_last_wd
    )
    if is_w7_non_refresh_defer and not force_arashi_drain:
        return None
    is_blz_ch6_r43_defer = (cid_wd == 6 and exp_r == 43 and not is_free_spree_last_wd)
    is_blz_defer_ppa_weekday = (
        is_blizzard_chapter(state)
        and (not is_refresh_day)
        and exp_r < 45
        and (has_pending_blizzard_shop_ppa_growth(state) or is_blz_ch6_r43_defer)
    )
    base_kg = calc_keep_gold_ev(gold, state, strategy=strategy)
    base_kg_fwd = (
        calc_weekday_store_stat_keep_gold_ev(gold, state, strategy=strategy)
        if (arch_key == "store" and not force_arashi_drain)
        else base_kg
    )
    arashi_prof_wd = get_arashiyama_restock_profile(state)
    arashi_wd_active = bool(arashi_prof_wd["active"] and arashi_prof_wd["rem_total"] > 0)
    wd_gold_unit_opp = (
        max(0.0, (base_kg - calc_keep_gold_ev(max(0, gold - 100), state, strategy=strategy)) / 100.0)
        if gold > 0
        else 0.35
    )
    wd_gold_unit_opp_fwd = (
        max(0.0, (base_kg_fwd - calc_weekday_store_stat_keep_gold_ev(max(0, gold - 100), state, strategy=strategy)) / 100.0)
        if (gold > 0 and arch_key == "store" and not force_arashi_drain)
        else wd_gold_unit_opp
    )
    has_fwd_stat_kg_diff = (
        abs(base_kg_fwd - base_kg) > 1e-6 or abs(wd_gold_unit_opp_fwd - wd_gold_unit_opp) > 1e-6
    )

    drain_id_filter = {int(x) for x in (arashi_drain_ids or set()) if int(x) > 0}
    cands: list[dict] = []
    for it in store_items:
        if not is_store_item_buyable(it):
            continue
        num = int(it.get("num", 0) or 0)
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, state)
        uses_ppa_stat = False
        is_restockable = bool(is_store_item_arashiyama_restockable(it, state))
        can_drain_slot = bool(
            force_arashi_drain
            and can_item_consume_arashiyama_slot(it, state, profile=arashi_prof_wd)
            and (not drain_id_filter or iid in drain_id_filter)
        )
        if is_shira_sp and not is_shira_free and iid not in SHIRAKAMI_SUPER_DRINK_PS:
            if arch_key != "store":
                continue
            if is_blz_defer_ppa_weekday and not can_drain_slot:
                # 雪原常规平日（非 R09/R44 刷店前夜且餐车 < 9 级）：2★ 白神超强力商品同吃商店加成且占岚山补货槽，
                # 与常规吃 PPA 属性货及 0★ 赠礼一致延后至刷店前最后窗口统筹，避免周一刚开店即催买白耗补货槽
                # （仅当方案 B 周中先清槽激活且该件仍可触发补货时放行）
                continue
            # 白神 2★ 原价 30 金超强力商品（含被 2★ 名雪减至 0 金；~95 EV）豁免常规属性书底仓拦截，买得起且净赚为正即必买
            # 冲 650 金任务期间仅放行折 0 金版本，付费版仍受任务现金线保护（R30 龙宫寺刷店前夜严守 price <= spendable 不破 650 线）
            if price < 0 or price > gold:
                continue
            if price > 0 and has_gold_task:
                if is_ryuguji_eve:
                    if price > spendable:
                        continue
                elif gold < gt_min_unlock:
                    continue
            raw_gross_ev = 95.0
            gross_ev = raw_gross_ev
            name = "白神超强力商品" if price == 0 else f"白神超强力商品#{iid}"
            tag = "白神2★折0金" if price == 0 else "白神2★特供"
            cat = "special"
        else:
            if price < 0:
                continue
            meta = get_store_item_meta(iid, state)
            if not meta or meta.get("cat") != "stat":
                continue
            is_pure_pos_ps_cap = bool(
                is_pure_ps_cap_store_item(meta) and int(meta.get("ps_cap_delta", 0) or 0) > 0
            )
            if price > 0:
                if (arch_key != "store" and not is_blz_refresh_open and not is_pure_pos_ps_cap) or (has_gold_task and not is_ryuguji_eve) or price > spendable:
                    continue
            # 方案 B 防重：orig_price == 0 的真免费补给礼/赠礼（如 31222..31231/31208）已由真免费通道统一收口，严禁重复进入主属性求解器
            if price == 0 and (meta.get("is_free_gift") or not is_restockable):
                continue
            if price == 0 and is_blizzard_deferred_free_gift(it, state) and not can_drain_slot:
                continue
            uses_ppa_stat = bool(meta.get("uses_store_ppa"))
            if is_blz_defer_ppa_weekday and uses_ppa_stat and not can_drain_slot:
                # 雪原常规平日（非 R09/R44 刷店前夜且餐车 < 9 级）：商店流全员均为购买瞬间结算，
                # 吃商店 PPA 的付费属性货一律延后至刷店前最后窗口等餐车升阶再统一扫货，平日不催买
                # （仅当方案 B 周中先清槽激活且该件仍可触发补货 cur_r < per_item_cap 时放行）
                continue
            if force_arashi_drain and is_blz_defer_ppa_weekday and not can_drain_slot:
                # 清槽模式下严禁顺带放出不占槽或已满补副本，确保 rem_total 归 0 即停
                continue
            s_res = calc_shop_stat_item_ev(iid, state, strategy=strategy)
            raw_gross_ev = float(s_res.get("ev", 0.0) or 0.0)
            if raw_gross_ev <= 0.0:
                continue
            if arch_key != "store" and price > 0 and (raw_gross_ev / float(price)) < 0.65:
                continue
            gross_ev = raw_gross_ev
            if is_blizzard_chapter(state):
                gross_ev += calc_blizzard_buy5_marginal_ev(state, strategy=strategy, step_buys=1)
            name = str(meta.get("name") or f"属性道具#{iid}")
            tag = str(s_res.get("tag") or "商店属性")
            cat = "stat"

        use_item_fwd_kg = bool(
            has_fwd_stat_kg_diff and arch_key == "store" and cat == "stat" and uses_ppa_stat and not can_drain_slot
        )
        kg_fn_item = calc_weekday_store_stat_keep_gold_ev if use_item_fwd_kg else calc_keep_gold_ev
        base_kg_item = base_kg_fwd if use_item_fwd_kg else base_kg
        unit_opp_item = wd_gold_unit_opp_fwd if use_item_fwd_kg else wd_gold_unit_opp
        base_gold_opp = round(base_kg_item - kg_fn_item(max(0, gold - price), state, strategy=strategy), 2)
        base_net_ev = round(raw_gross_ev - base_gold_opp, 1)
        gold_after_h = gold_after_store_buy_with_hinata(gold, price, state, step_buys=1)
        gold_opp = round(base_kg_item - kg_fn_item(gold_after_h, state, strategy=strategy), 2)
        net_ev = round(gross_ev - gold_opp, 1)
        # 方案 B：非刷店前夜且带岚山余槽时，折 0 金占槽属性小件须扣减补货槽机会成本，防止平日提前偷大件补货槽
        if (
            price == 0
            and cat == "stat"
            and is_restockable
            and arashi_wd_active
            and (not is_refresh_day)
            and (not is_free_spree_last_wd)
            and (not can_drain_slot)
        ):
            slot_opp_z0 = calc_arashiyama_slot_opp_cost(
                state,
                store_items,
                1,
                0,
                exclude_ids={iid},
                strategy=strategy,
            )
            net_ev = round(net_ev - float(slot_opp_z0), 1)
        # 方案 B 清槽件与 eval_arashiyama_midweek_early_drain 口径严格对齐（单件净赚 > 0 即放行，防判了方案 B 却被 6.0 门槛踢空）
        eff_min_net = (
            0.1
            if (can_drain_slot or price == 0)
            else (max(min_net_ev, 16.0) if (is_blz_defer_ppa_weekday and uses_ppa_stat) else min_net_ev)
        )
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
                unit_opp_item,
                state,
                profile=arashi_prof_wd,
                is_restockable=is_restockable,
                stock_num=num,
                is_stat_like=True,
                strategy=strategy,
            )
            if arashi_wd_active
            else {"is_stacking": False, "per_slot_net_ev": 0.0, "expected_extra_net_ev": 0.0}
        )
        level = "必买" if (cat == "special" or net_ev >= 18.0) else "推荐"
        tie_sc = 0.0 if cat == "special" else calc_shop_stat_tie_score(iid, state)
        cands.append({
            "id": iid,
            "name": name,
            "price": price,
            "num": num,
            "cat": cat,
            "ev": round(gross_ev, 1),
            "gold_opp": gold_opp,
            "net_ev": net_ev,
            "base_net_ev": base_net_ev,
            "is_restockable": is_restockable,
            "eff_min_net": eff_min_net,
            "tag": tag,
            "level": level,
            "tie_score": tie_sc,
            "arashi_stacking": bool(arashi_m["is_stacking"]),
            "arashi_slot_net": float(arashi_m["per_slot_net_ev"]),
            "arashi_chain_net": float(arashi_m["expected_extra_net_ev"]),
            "arashi_early_drain": bool(can_drain_slot),
            "uses_fwd_stat_kg": use_item_fwd_kg,
        })

    if not cands:
        return None

    if arashi_wd_active:
        cands.sort(
            key=lambda x: (
                1 if x["cat"] == "special" else 0,
                1 if x["arashi_stacking"] else 0,
                x["net_ev"] + x["arashi_chain_net"],
                x["arashi_slot_net"],
                x["net_ev"],
                x["price"],
                x["tie_score"],
            ),
            reverse=True,
        )
    else:
        cands.sort(
            key=lambda x: (
                1 if x["cat"] == "special" else 0,
                x["net_ev"],
                x["net_ev"] / max(1, x["price"]),
                -x["price"],
                x["tie_score"],
            ),
            reverse=True,
        )
    return {
        "best": cands[0],
        "candidates": cands,
        "is_refresh_day": is_refresh_day,
        "min_net_ev": min_net_ev,
    }


def _can_exec_shop_sequence(
    seq: list[dict],
    shelf_by_id: dict[int, dict],
    eff_gold: int,
    base_buy_cnt: int,
    state: dict,
    has_hinata: bool,
) -> int:
    """返回按给定顺序从头可执行购买的项数（含日向买3返30现金流模拟）。"""
    sim_g = max(0, int(eff_gold))
    sim_bc = max(0, int(base_buy_cnt))
    done = 0
    for it in seq:
        iid = int(it.get("id", 0) or 0)
        p = (
            max(0, int(it["price"]))
            if it.get("price") is not None
            else max(0, int((shelf_by_id.get(iid) or {}).get("price", 0) or 0))
        )
        cnt = max(1, int(it.get("count", 1) or 1))
        for _ in range(cnt):
            if sim_g < p:
                return done
            reb = (
                calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_bc, step_buys=1, allow_progress_credit=False)[0]
                if has_hinata
                else 0
            )
            sim_g = sim_g - p + reb
            sim_bc += 1
        done += 1
    return done


def _reorder_arashi_exhausted_inline_finish(
    items: list[dict],
    state: dict,
    *,
    avail_gold: Optional[int] = None,
) -> list[dict]:
    """
    6/6 岚山补货槽刚耗尽（rem_total == 0）时的零损原地收尾：
    - 若玩家刚购入并触发最后一槽的商品（last_store_buy_item_id）仍在待买清单中，
      且其前置到常规待买项最前（紧随真免费/大乐透/赌体药之后）不引入任何现金死锁，
      则将其置顶并标 `inline_finish_prio=True`，避免刚补出最后 1~2 份就被折0金小件或普通药水插队。
    - 无 last_store_buy_item_id 时严格原样返回，零漂移。
    """
    last_buy_id = int(state.get("last_store_buy_item_id", 0) or 0)
    if last_buy_id <= 0 or len(items) <= 1:
        return list(items)

    shelf_by_id: dict[int, dict] = {}
    for sit in (state.get("store_items") or []):
        if isinstance(sit, dict) and is_store_item_buyable(sit):
            sid = int(sit.get("id", 0) or 0)
            if sid > 0 and sid not in shelf_by_id:
                shelf_by_id[sid] = sit

    front_locked: list[dict] = []
    flex_items: list[dict] = []
    free_gold_gain = 0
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
        is_pure_free = bool(price == 0 and not restockable and kind in ("free", "free_urgent"))
        is_gamble_item = bool(kind == "gamble_pot" or it.get("is_gamble") or it.get("gamble_work_option_first"))
        if is_pure_free:
            front_locked.append(dict(it))
            meta_f = get_store_item_meta(iid, state) or {}
            g_unit_f = int(meta_f.get("gold_gain", 0) or 0)
            if g_unit_f <= 0 and iid in SHIRAKAMI_GOLD_GIFT_GOLD:
                g_unit_f = int(SHIRAKAMI_GOLD_GIFT_GOLD[iid])
            free_gold_gain += g_unit_f * cnt
        elif kind == "gold_arb" or is_gamble_item:
            front_locked.append(dict(it))
        else:
            flex_items.append(dict(it))

    target_idx = None
    for idx_f, it_f in enumerate(flex_items):
        if int(it_f.get("id", 0) or 0) == last_buy_id:
            target_idx = idx_f
            break
    if target_idx is None:
        return list(items)

    cand_flex = [dict(flex_items[target_idx])] + [
        dict(x) for i, x in enumerate(flex_items) if i != target_idx
    ]
    cand_flex[0]["inline_finish_prio"] = True
    gold_now = int(state.get("gold", 0) or 0) if avail_gold is None else int(avail_gold)
    eff_g = max(0, gold_now + free_gold_gain)
    has_hinata = get_hinata_rebate_cap(state) > 0
    base_bc = max(0, int(state.get("normal_store_buy_cnt", 0) or 0))
    orig_seq = front_locked + flex_items
    cand_seq = front_locked + cand_flex
    if _can_exec_shop_sequence(cand_seq, shelf_by_id, eff_g, base_bc, state, has_hinata) < _can_exec_shop_sequence(
        orig_seq, shelf_by_id, eff_g, base_bc, state, has_hinata
    ):
        return list(items)
    return cand_seq


def order_items_for_arashiyama_restock(
    items: list[dict],
    state: dict,
    *,
    strategy: Optional[dict] = None,
    avail_gold: Optional[int] = None,
    is_final: bool = False,
    arashi_early_drain: bool = False,
) -> list[dict]:
    """
    岚山吟子（1041）商店购买先后序统一重排器（零策略损耗·最少切项）：
    1. 未带 1041 原样返回；带 1041 且 6 槽刚耗尽（rem_total == 0）时，若刚点过的商品仍在清单中且无现金死锁，原地收尾；
    2. 真免费不占补货槽（orig_price == 0，如老板的赠礼、白神 0★ 赠礼、买5/15补给箱）永远排最前先领；
    3. 本轮剩余补货槽 > 0 时，执行零损最少切项排单：
       - 定理 1（满补 0 占槽无条件收尾）：已达单品补货上限（cur_r >= per_item_cap）的商品，按「实际计划买单 +
         预算受限未入池货 + 剩余最坏补货槽」精确校验现金充裕与最坏余金边际 EV > 0，满足即稳居队首原地买空；
       - 定理 2（半补零挤占原地连点）：已补过但未满上限（0 < cur_r < per_item_cap）的高优商品，若本身已并列最优
         或「自身剩余可吃槽 + 所有严格更优竞品最大可吃槽 ≤ 全店剩余槽数」且现金充裕，则保持队首连点买空，
         配合状态机 `last_store_buy_item_id` 焦点决胜避免来回切换商品；
       - 严格扣减刚需药水费用防挤穿，且自动维护日向巡（1047）返现解锁的可执行预算顺序防死锁。
    """
    if not items or len(items) <= 1:
        return list(items)
    prof = get_arashiyama_restock_profile(state)
    if not prof.get("active"):
        return list(items)
    rem_total_cur = int(prof.get("rem_total", 0) or 0)
    if rem_total_cur <= 0:
        return _reorder_arashi_exhausted_inline_finish(items, state, avail_gold=avail_gold)

    strat_raw = strategy if strategy is not None else get_default_strategy()
    strat_eff = resolve_turn_strategy(strat_raw, state)
    if isinstance(strat_eff, dict) and "_focus_override" not in strat_eff:
        strat_eff = dict(strat_eff)
        strat_eff["_focus_override"] = get_active_focus(strat_eff)
    shelf_by_id: dict[int, dict] = {}
    for sit in (state.get("store_items") or []):
        if isinstance(sit, dict) and is_store_item_buyable(sit):
            sid = int(sit.get("id", 0) or 0)
            if sid > 0 and sid not in shelf_by_id:
                shelf_by_id[sid] = sit

    gold_now = int(state.get("gold", 0) or 0) if avail_gold is None else int(avail_gold)
    # 1. 分离原价 0 的真免费品（不耗补货槽，永远最先领并把送金币纳入后续预算）
    #    以及正期望大乐透（gold_arb：先开奖生钱扩大后续买大件/吃连补的预算）
    pure_free: list[dict] = []
    gold_arb_front: list[dict] = []
    gamble_opt_front: list[dict] = []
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
            meta_f = get_store_item_meta(iid, state) or {}
            g_unit_f = int(meta_f.get("gold_gain", 0) or 0)
            if g_unit_f <= 0 and iid in SHIRAKAMI_GOLD_GIFT_GOLD:
                g_unit_f = int(SHIRAKAMI_GOLD_GIFT_GOLD[iid])
            free_gold_gain += g_unit_f * cnt
        elif kind == "gold_arb":
            gold_arb_front.append(dict(it))
        elif bool(it.get("gamble_work_option_first")):
            gamble_opt_front.append(dict(it))
        else:
            rest_items.append(dict(it))

    if len(rest_items) <= 1:
        return pure_free + gold_arb_front + gamble_opt_front + rest_items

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

    # 为每个剩余项打分，并同步收集整店属性货架候选以判定 0★/1★ 岚山当前处于「缺钱」还是「缺槽」瓶颈
    raw_scored: list[tuple[int, dict, dict, float, int, bool, bool, bool, bool]] = []
    non_stat_paid_cost = 0
    non_stat_paid_qty = 0
    stat_cands_by_id: dict[int, dict] = {}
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
        is_shira_stat_sp = bool(
            is_shira_sp and iid not in SHIRAKAMI_SUPER_DRINK_PS and iid not in SHIRAKAMI_SPECIAL_DRINK_PS
        )
        meta = get_store_item_meta(iid, state)
        is_bond_like = bool(
            (not is_final)
            and (kind == "bond" or (isinstance(meta, dict) and meta.get("cat") == "bond"))
        )
        is_stat_like = bool(
            is_shira_stat_sp
            or kind in ("special", "stat", "stamina_stat")
            or (isinstance(meta, dict) and meta.get("cat") == "stat")
            or (is_final and isinstance(meta, dict) and meta.get("cat") == "stamina" and float(meta.get("stat_delta", 0) or 0) > 0)
        )
        u_ev = 0.0
        if is_shira_stat_sp or kind == "special":
            u_ev = 95.0
        elif is_bond_like:
            u_ev = float(calc_shop_bond_item_ev(iid, price, state, strategy=strat_eff).get("ev", 0.0) or 0.0)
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
            s_res = eval_final_clearance_stamina_stat_item(iid, state, strat_eff, dict(state.get("props") or {}), cnt=1)
            u_ev = float(s_res.get("ev", 0.0) or 0.0)
        elif it.get("ev") is not None:
            u_ev = float(it.get("ev", 0.0) or 0.0) / float(cnt)

        stock_eff = max(cnt, int(shelf_it.get("num", cnt) or cnt))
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
            stock_num=stock_eff,
            is_stat_like=is_stat_like,
            strategy=strat_eff,
            is_final=is_final,
            item_cat=("bond" if is_bond_like else ""),
        )
        is_bond_chain_cand = bool(is_bond_like and restockable and metrics["expected_extra_buys"] > 0.0 and metrics["per_slot_net_ev"] > 0.0)
        is_slot_value_like = bool(is_stat_like or is_bond_chain_cand)
        is_discounted_zero_restock = bool(price == 0 and restockable and not is_shira_stat_sp)
        raw_scored.append((
            idx_r,
            it,
            metrics,
            u_ev,
            price,
            restockable,
            is_slot_value_like,
            is_discounted_zero_restock,
            is_shira_stat_sp,
            is_bond_like,
        ))
        if is_slot_value_like:
            prev_sc = stat_cands_by_id.get(iid)
            if prev_sc is None:
                stat_cands_by_id[iid] = {
                    "id": iid,
                    "price": price,
                    "stock_num": stock_eff,
                    "unit_ev": u_ev,
                    "is_restockable": restockable,
                    "is_discounted_zero": is_discounted_zero_restock,
                }
            else:
                prev_sc["stock_num"] = max(int(prev_sc["stock_num"]), stock_eff)
        elif price > 0:
            non_stat_paid_cost += price * cnt
            non_stat_paid_qty += cnt

    # 补齐货架上未被组合器纳入的正净 EV 属性货（避免预算截断导致低估整店包圆成本；全星级通用，供缺钱分流与满补原地收尾共用）
    for sid, sit in shelf_by_id.items():
        if sid in stat_cands_by_id:
            continue
        s_price = max(0, int(sit.get("price", 0) or 0))
        s_num = max(0, int(sit.get("num", 0) or 0))
        if s_num <= 0:
            continue
        s_restockable = is_store_item_arashiyama_restockable(sit, state)
        s_shira_sp, s_shira_free = is_shirakami_special_store_item(sid, s_price, state)
        if s_shira_free or sid in SHIRAKAMI_SUPER_DRINK_PS:
            continue
        s_meta = get_store_item_meta(sid, state)
        s_is_stat = bool(
            s_shira_sp
            or (isinstance(s_meta, dict) and s_meta.get("cat") == "stat")
            or (is_final and isinstance(s_meta, dict) and s_meta.get("cat") == "stamina" and float(s_meta.get("stat_delta", 0) or 0) > 0)
        )
        if not s_is_stat:
            continue
        s_disc_zero = bool(s_price == 0 and s_restockable and not s_shira_sp)
        if s_disc_zero:
            continue
        s_u_ev = 0.0
        if s_shira_sp:
            s_u_ev = 95.0
        elif isinstance(s_meta, dict) and s_meta.get("cat") == "stat":
            s_u_ev = float(
                calc_shop_stat_item_ev(
                    sid, state, strat_eff, cnt=1, rem_trains_override=(0 if is_final else None)
                ).get("ev", 0.0)
                or 0.0
            )
        elif is_final and isinstance(s_meta, dict) and s_meta.get("cat") == "stamina" and float(s_meta.get("stat_delta", 0) or 0) > 0:
            s_u_ev = float(
                eval_final_clearance_stamina_stat_item(
                    sid, state, strat_eff, dict(state.get("props") or {}), cnt=1
                ).get("ev", 0.0)
                or 0.0
            )
        stat_cands_by_id[sid] = {
            "id": sid,
            "price": s_price,
            "stock_num": s_num,
            "unit_ev": s_u_ev,
            "is_restockable": s_restockable,
            "is_discounted_zero": False,
        }

    full_clear_cost, est_hinata_reb = estimate_arashiyama_full_clear_cost(
        state,
        prof,
        list(stat_cands_by_id.values()),
        non_stat_paid_cost=non_stat_paid_cost,
        non_stat_paid_qty=non_stat_paid_qty,
        gold_unit_opp=gold_unit_opp,
        cur_buy_cnt=base_buy_cnt + pure_free_qty,
    )
    can_afford_full_clear = (eff_gold + est_hinata_reb) >= full_clear_cost
    is_gold_bottleneck = (not prof.get("has_hk2")) and (not can_afford_full_clear)
    per_cap_cur = int(prof.get("per_item_cap", 2) or 2)
    last_buy_id = int(state.get("last_store_buy_item_id", 0) or 0)

    # 精确计算「实际计划买单 + 预算受限未入池货 + 剩余最坏补货槽」总成本（供定理 1 满补收尾 & 定理 2 零挤占连点共用）：
    # 避免因 DP 主动拒绝的低净 EV 多余份（如 R14 234g 时不买第 2 瓶 70g 饮料）虚高 full_clear_cost 而误杀零损原地收尾。
    planned_cost = 0
    planned_qty = 0
    planned_cnt_by_id: dict[int, int] = {}
    plan_slot_prices: list[int] = []
    plan_slot_seen: set[int] = set()
    for (
        _idx_p,
        it_p,
        m_p,
        u_ev_p,
        p_p,
        rst_p,
        slot_val_p,
        disc0_p,
        _shira_p,
        bond_p,
    ) in raw_scored:
        iid_p = int(it_p.get("id", 0) or 0)
        cnt_p = max(1, int(it_p.get("count", 1) or 1))
        planned_cost += p_p * cnt_p
        planned_qty += cnt_p
        planned_cnt_by_id[iid_p] = planned_cnt_by_id.get(iid_p, 0) + cnt_p
        if (
            rst_p
            and (slot_val_p or bond_p)
            and (not disc0_p)
            and m_p["can_restock"]
            and iid_p not in plan_slot_seen
            and (is_final or m_p["per_slot_net_ev"] > 0.0 or u_ev_p > float(p_p) * gold_unit_opp)
        ):
            plan_slot_seen.add(iid_p)
            rem_item_p = max(0, per_cap_cur - int(m_p.get("cur_restocked", 0) or 0))
            if rem_item_p > 0:
                plan_slot_prices.extend([p_p] * rem_item_p)

    g_post_plan = max(0, eff_gold - planned_cost)
    unpicked_viable_cost = 0
    unpicked_viable_qty = 0
    restock_tbl_cur = prof.get("restock_tbl") or {}
    for sid_u, sc_u in stat_cands_by_id.items():
        if sc_u.get("is_discounted_zero"):
            continue
        extra_u = max(0, int(sc_u.get("stock_num", 0) or 0) - planned_cnt_by_id.get(sid_u, 0))
        if extra_u <= 0:
            continue
        p_u = max(0, int(sc_u.get("price", 0) or 0))
        u_ev_u = float(sc_u.get("unit_ev", 0.0) or 0.0)
        if u_ev_u <= 0.0:
            continue
        is_budget_excluded = False
        if is_final:
            is_budget_excluded = True
        elif p_u <= 0:
            is_budget_excluded = True
        elif g_post_plan >= p_u:
            kg_step_u = calc_keep_gold_ev(g_post_plan, state, strategy=strat_eff) - calc_keep_gold_ev(
                g_post_plan - p_u, state, strategy=strat_eff
            )
            if u_ev_u > max(0.0, kg_step_u) + 0.5:
                is_budget_excluded = True
        elif u_ev_u > float(p_u) * gold_unit_opp:
            is_budget_excluded = True
        if is_budget_excluded:
            unpicked_viable_cost += p_u * extra_u
            unpicked_viable_qty += extra_u
            if sc_u.get("is_restockable") and sid_u not in plan_slot_seen:
                plan_slot_seen.add(sid_u)
                rem_item_u = max(0, per_cap_cur - int(restock_tbl_cur.get(sid_u, 0) or 0))
                if rem_item_u > 0:
                    plan_slot_prices.extend([p_u] * rem_item_u)

    plan_slot_prices.sort(reverse=True)
    top_plan_rst = plan_slot_prices[:rem_total_cur]
    worst_plan_cost = planned_cost + unpicked_viable_cost + sum(top_plan_rst)
    total_plan_buys = planned_qty + unpicked_viable_qty + len(top_plan_rst)
    est_plan_reb = (
        calc_hinata_buy3_rebate(
            state,
            cur_buy_cnt=base_buy_cnt + pure_free_qty,
            step_buys=total_plan_buys,
            allow_progress_credit=False,
        )[0]
        if (total_plan_buys > 0 and has_hinata)
        else 0
    )
    can_afford_plan_clear = (eff_gold + est_plan_reb) >= worst_plan_cost
    rem_after_plan_clear = max(0, eff_gold + est_plan_reb - worst_plan_cost)

    def _is_unconditionally_profitable(it_obj: dict, price_v: int, u_ev_v: float) -> bool:
        if u_ev_v <= 0.0:
            return False
        if is_final or price_v <= 0:
            return True
        cnt_v = max(1, int(it_obj.get("count", 1) or 1))
        spend_v = price_v * cnt_v
        kg_after_hi = calc_keep_gold_ev(rem_after_plan_clear + spend_v, state, strategy=strat_eff)
        kg_after_lo = calc_keep_gold_ev(rem_after_plan_clear, state, strategy=strat_eff)
        post_clear_opp = max(gold_unit_opp, max(0.0, (kg_after_hi - kg_after_lo) / float(spend_v)))
        return u_ev_v > float(price_v) * post_clear_opp

    has_paid_can_restock_slot = any(
        rst_r and slot_val_r and p_r > 0 and m_r["can_restock"]
        for (_, _, m_r, _, p_r, rst_r, slot_val_r, _, _, _) in raw_scored
    )
    scored_rest: list[tuple[int, dict, bool, dict, float, int, bool, bool, bool, bool, bool]] = []
    for (
        idx_r,
        it,
        metrics,
        u_ev,
        price,
        restockable,
        is_stat_like,
        is_discounted_zero_restock,
        is_shira_sp,
        is_bond_like,
    ) in raw_scored:
        # 定理 1 · 满补原地收尾（0 占槽且严格零 EV 损耗）：
        # 某属性大件/器材手册已达单品补货上限（cur_r >= per_item_cap，再买绝不消耗全店补货槽），
        # 且当前预算足以包圆实际待买计划 + 剩余全部最坏补货槽，且最坏低余金下边际净 EV 仍 > 0：
        # 留在高优队首让玩家鼠标原地连点清完刚补出的 1~2 本，避免白白绕开再转一圈回来；
        # 若预算不足包圆（缺钱/挤穿留金线），严格放回后置以保留现金抽取其他商品的补货期权。
        cur_r_i = int(metrics.get("cur_restocked", 0) or 0)
        is_capped_finish = False
        if (
            (not arashi_early_drain)
            and can_afford_plan_clear
            and restockable
            and (is_stat_like or is_bond_like)
            and (not is_discounted_zero_restock)
            and (not metrics["can_restock"])
            and cur_r_i >= per_cap_cur
            and _is_unconditionally_profitable(it, price, u_ev)
        ):
            is_capped_finish = True

        # 方案 B 统一数学尺子：所有 orig_price > 0 可补货品（含折 0 金属性货与白神 2★ 折 0 金）与付费大件
        # 使用同一套 per_slot_net_ev / is_stacking 门槛竞争高优吃槽，按真实单槽净 EV 自动分高下
        # （高 EV 白神 2★ 折 0 金自动排蓝书前，低 EV 31015 偶然饮料自动沉底在大件吃满 6 槽后白嫖）。
        if is_capped_finish:
            is_high_slot = True
        elif arashi_early_drain and bool(it.get("arashi_early_drain")):
            is_high_slot = bool(
                restockable
                and is_stat_like
                and ((not is_discounted_zero_restock) or (not has_paid_can_restock_slot))
                and metrics["can_restock"]
            )
        elif is_gold_bottleneck:
            is_high_slot = bool(
                restockable
                and is_stat_like
                and metrics["can_restock"]
                and metrics["expected_extra_buys"] > 0.0
                and metrics["per_slot_net_ev"] > 0.0
            )
        else:
            is_high_slot = bool(
                restockable
                and is_stat_like
                and metrics["can_restock"]
                and (
                    metrics["per_slot_net_ev"] >= 12.0
                    or (metrics["is_stacking"] and u_ev >= 20.0)
                    or (is_discounted_zero_restock and not has_paid_can_restock_slot and u_ev > 0.0)
                )
            )
        scored_rest.append((
            idx_r,
            it,
            is_high_slot,
            metrics,
            u_ev,
            price,
            restockable,
            is_stat_like,
            is_discounted_zero_restock,
            is_shira_sp,
            is_capped_finish,
        ))

    has_paid_restock_stat = any(x[6] and x[7] and x[5] > 0 for x in scored_rest)
    has_discounted_zero = any(x[8] for x in scored_rest)
    has_discounted_zero_stat = any(x[8] and x[7] and x[3]["can_restock"] for x in scored_rest)

    if not any(x[2] for x in scored_rest):
        if not ((has_paid_restock_stat and has_discounted_zero) or has_discounted_zero_stat):
            return pure_free + gold_arb_front + gamble_opt_front + rest_items

    high_entries = [x for x in scored_rest if x[2]]
    low_entries = [x for x in scored_rest if not x[2]]

    # 定理 2 · 半补零挤占原地连点（0 < cur_r < per_item_cap）：
    # 对已补货且仍可补货的高优项 X，统计所有严格更优的可补货竞品 S_better(X)：
    #   - 若 S_better(X) 为空（X 本身已并列最高单槽 EV / 最高 ROI，无严格更优竞品），直接原地连点免受 cap headroom 漂移踢飞；
    #   - 若 S_better(X) 非空，只要不含 2★ 正在叠层的竞品、且 d_X + sum(d_Y for Y in S_better) <= rem_total（绝对零槽挤占）
    #     且现金足以包圆全计划 + 剩余全部补货槽、X 在最坏余金下仍净赚 > 0，也允许原地买完 X（零 EV 损耗，少一次往返切项）。
    def _entry_gold_bottleneck_roi(x: tuple) -> float:
        p_v = int(x[5])
        if p_v > 0:
            return float(x[4]) / float(p_v)
        iid_v = int(x[1].get("id", 0) or 0)
        sh_v = shelf_by_id.get(iid_v)
        orig_p = resolve_blizzard_item_orig_price(sh_v or x[1], state=state)
        if orig_p is None or orig_p <= 0:
            m_v = get_store_item_meta(iid_v, state) or {}
            orig_p = int(m_v.get("orig_price") or m_v.get("price") or 30)
        return float(x[3]["per_slot_net_ev"]) / float(max(1, orig_p))

    inline_continue_idxs: set[int] = set()
    if not arashi_early_drain and high_entries:
        def _is_strictly_better_slot(y: tuple, x: tuple) -> bool:
            if is_gold_bottleneck:
                if y[9] and not x[9]:
                    return True
                if x[9] and not y[9]:
                    return False
                return _entry_gold_bottleneck_roi(y) > _entry_gold_bottleneck_roi(x) + 0.02
            if y[3]["is_stacking"] and not x[3]["is_stacking"]:
                return True
            if x[3]["is_stacking"] and not y[3]["is_stacking"]:
                return False
            return float(y[3]["per_slot_net_ev"]) > float(x[3]["per_slot_net_ev"]) + 0.5

        for x in high_entries:
            if x[10] or x[8] or not x[3]["can_restock"]:
                continue
            cur_r_x = int(x[3].get("cur_restocked", 0) or 0)
            if cur_r_x <= 0:
                continue
            d_x = min(rem_total_cur, max(0, per_cap_cur - cur_r_x))
            if d_x <= 0:
                continue
            better_y = [
                y for y in high_entries
                if y[0] != x[0] and y[3]["can_restock"] and _is_strictly_better_slot(y, x)
            ]
            if not better_y:
                inline_continue_idxs.add(x[0])
            elif (
                can_afford_plan_clear
                and not any(y[3]["is_stacking"] for y in better_y)
                and _is_unconditionally_profitable(x[1], x[5], x[4])
            ):
                d_better = sum(
                    min(rem_total_cur, max(0, per_cap_cur - int(y[3].get("cur_restocked", 0) or 0)))
                    for y in better_y
                )
                if d_x + d_better <= rem_total_cur:
                    inline_continue_idxs.add(x[0])

    # 统一排单键（零损最少切项）：
    # - 满足定理 1（满补收尾）或定理 2（半补零挤占连点）的在手项稳居队首，其中刚点过的焦点商品 last_buy_id 优先收口；
    # - 缺钱模式按「白神特供 → EV/金 → 单槽净变现 → 单件 EV」死磕高性价比可补货小件；
    # - 缺槽模式（含 2★ 叠层）按「正在叠层 → 单槽净变现 → 单件 EV → 单价」喂给贵大件；非大件保持原相对顺序。
    # - 注意：只要存在可补货付费属性大件，所有折后 0 金占槽小件（is_discounted_zero_restock）一律压到付费大件之后，绝不贴高优旗标！
    def _arashi_entry_sort_key(x: tuple) -> tuple:
        iid_x = int(x[1].get("id", 0) or 0)
        tie_x = 0.0 if x[9] else calc_shop_stat_tie_score(iid_x, state)
        is_cap_x = bool(x[10])
        is_cont_x = x[0] in inline_continue_idxs
        is_inline_x = is_cap_x or is_cont_x
        is_focus_x = bool(is_inline_x and last_buy_id > 0 and iid_x == last_buy_id)
        cur_r_x = int(x[3].get("cur_restocked", 0) or 0)
        if is_gold_bottleneck:
            return (
                1 if is_inline_x else 0,
                1 if is_focus_x else 0,
                1 if is_cap_x else 0,
                1 if x[9] else 0,
                _entry_gold_bottleneck_roi(x),
                x[3]["per_slot_net_ev"],
                cur_r_x if is_inline_x else 0,
                x[4],
                tie_x,
                -x[0],
            )
        return (
            1 if is_inline_x else 0,
            1 if is_focus_x else 0,
            1 if is_cap_x else 0,
            1 if x[3]["is_stacking"] else 0,
            x[3]["per_slot_net_ev"],
            cur_r_x if is_inline_x else 0,
            x[4],
            x[5],
            tie_x,
            -x[0],
        )

    high_entries.sort(key=_arashi_entry_sort_key, reverse=True)
    # 若存在特别高单槽 EV 大件（>= 25 EV/槽），把原本因价格=0 而被标为 free 的低 EV 折后货压到 low_entries
    if high_entries:
        top_slot_ev = max(x[3]["per_slot_net_ev"] for x in high_entries)
        if top_slot_ev >= 25.0:
            kept_high = []
            demoted_zero_low = []
            for x in high_entries:
                if (
                    x[5] == 0
                    and x[3]["per_slot_net_ev"] < top_slot_ev * 0.55
                    and not x[3]["is_stacking"]
                    and not x[10]
                    and x[0] not in inline_continue_idxs
                ):
                    demoted_zero_low.append(x)
                else:
                    kept_high.append(x)
            if kept_high:
                high_entries = kept_high
                low_entries = low_entries + demoted_zero_low

    if has_discounted_zero:
        low_paid_restock_stat = [x for x in low_entries if x[6] and x[7] and x[5] > 0]
        low_disc_zero_stat = [x for x in low_entries if x[8] and x[7]]
        low_other = [x for x in low_entries if not (x[6] and x[7] and x[5] > 0) and not (x[8] and x[7])]
        low_paid_restock_stat.sort(key=_arashi_entry_sort_key, reverse=True)
        low_disc_zero_stat.sort(key=_arashi_entry_sort_key, reverse=True)
        low_entries = low_paid_restock_stat + low_disc_zero_stat + low_other

    desired_order: list[tuple[dict, int]] = []
    for x in high_entries:
        it_cp = dict(x[1])
        it_cp["arashiyama_restock_prio"] = True
        if x[8]:
            it_cp["is_discounted_zero"] = True
            if it_cp.get("kind") == "free_urgent":
                it_cp["kind"] = "free"
        desired_order.append((it_cp, x[5]))
    for x in low_entries:
        it_cp = dict(x[1])
        if x[8]:
            it_cp["is_discounted_zero"] = True
            it_cp.pop("arashiyama_restock_prio", None)
            if it_cp.get("kind") == "free_urgent":
                it_cp["kind"] = "free"
        desired_order.append((it_cp, x[5]))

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

    return pure_free + gold_arb_front + gamble_opt_front + ordered_rest


def plan_final_match_shop_clearance(
    state: dict,
    strategy: Optional[dict] = None,
    *,
    avail_gold: Optional[int] = None,
    init_props: Optional[dict] = None,
    eval_cache: Optional[dict] = None,
) -> dict:
    """
    终局决赛清仓（R49 / 雪原 ch7 R43 / left_round==0，无后续训练）精确有界背包求解器：
    1. 优先收集所有 0 金正收益免费福利（含 31056/31057 送金币礼盒，自动将领到的金币并入付费背包预算；决战日不延后买满赠礼）；
    2. 收录所有在终局有正属性收益的付费道具：纯属性秘籍/饮料/三明治、白神 2★ 特供，以及带正向属性的体力药水（如 31200 牧场牛奶、酸奶）；
       数值待核验且 EV<=0 的未知道具不参与抢占预算；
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

    strat_raw = strategy if strategy is not None else get_default_strategy()
    strat_eff = resolve_turn_strategy(strat_raw, state)
    if isinstance(strat_eff, dict) and "_focus_override" not in strat_eff:
        strat_eff = dict(strat_eff)
        strat_eff["_focus_override"] = get_active_focus(strat_eff)
    base_gold = max(0, int(avail_gold if avail_gold is not None else (state.get("gold", 0) or 0)))
    props_start = dict(init_props if init_props is not None else (state.get("props") or {}))
    prop_max = state.get("prop_max") or {}
    is_bliz = is_blizzard_chapter(state)
    rec_stats = tuple(k for k in get_char_rec_stats(state) if k in (101, 102, 103, 104, 105, 106))
    rec_set = set(rec_stats)

    def _resolve_clean_name(iid: int, meta: Optional[dict], is_shira_free: bool, is_shira_sp: bool) -> str:
        if is_shira_free or is_shira_sp:
            return resolve_shirakami_store_item_name(
                iid, 0 if is_shira_free else 30, state, fallback_free="白神免费强力商品", fallback_paid="白神超强力商品"
            )
        if isinstance(meta, dict) and meta.get("name"):
            return clean_store_item_display_name(str(meta["name"]))
        if is_bliz and 30000 <= iid <= 30999:
            return f"商品#{iid}"
        return f"道具#{iid}"

    free_gold_items: list[dict] = []
    free_other_items: list[dict] = []
    zero_restock_cands: list[dict] = []
    gold_arb_cands: list[dict] = []
    paid_cands: list[dict] = []
    seen_ids: set[int] = set()
    free_gold_bonus = 0
    free_buy_cnt = 0
    shelf_has_gift5 = False
    shelf_has_gift15 = False
    shelf_has_gift30 = False
    shelf_has_gift60 = False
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
        if iid in (BLIZZARD_STORE_FREE_GIFT_ID, 31227):
            shelf_has_gift5 = True
        elif iid in (31223, 31228):
            shelf_has_gift15 = True
        elif iid in (31224, 31229):
            shelf_has_gift30 = True
        elif iid in (31226, 31231):
            shelf_has_gift60 = True

        meta = get_store_item_meta(iid, state)
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, iprice, state)

        if iprice == 0 and is_recommended_free_store_item(it, state):
            seen_ids.add(iid)
            nm = _resolve_clean_name(iid, meta, is_shira_free, is_shira_sp)
            gold_gain = int((meta or {}).get("gold_gain", 0) or 0)
            is_shira_gold_gift = bool(is_shira_free and iid in SHIRAKAMI_GOLD_GIFT_IDS)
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
            free_buy_cnt += inum
            if gold_gain > 0 or is_shira_gold_gift:
                free_gold_bonus += gold_gain * inum
                free_gold_items.append(entry_f)
            else:
                free_other_items.append(entry_f)
            continue

        if iprice < 0:
            continue

        # 方案 B：所有 orig_price > 0 商品（含折 0 金属性货、白神 2★ 折 0 金与正属性酸奶；2★ 纯回体 30063 在决赛日 0 属性收益跳过）
        # 全部统一进入 paid_cands / viable_cands 参与背包与 _clr_arashi_key 单槽 EV 统一排序
        cand_kind = ""
        det_rank = 0
        tie_score = 0.0
        if is_shira_sp and not is_shira_free and iid not in SHIRAKAMI_SUPER_DRINK_PS:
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
        elif isinstance(meta, dict) and meta.get("cat") == "gold":
            gold_arb_cands.append(it)
            continue
        elif isinstance(meta, dict) and meta.get("cat") == "stamina" and float(meta.get("stat_delta", 0) or 0) > 0.0:
            cand_kind = "stamina_stat"
            mode_m = str(meta.get("mode") or "rand_1")
            det_rank = 1 if mode_m == "rec_1" else 0
            tie_score = 400.0 if mode_m == "rec_1" else 0.0

        if not cand_kind:
            continue
        seen_ids.add(iid)
        nm = _resolve_clean_name(iid, meta, is_shira_free, is_shira_sp)
        if cand_kind == "stat" and isinstance(meta, dict):
            m_mode = str(meta.get("mode") or "single")
            if m_mode in ("all_6", "rand_1"):
                touch_dims: tuple[int, ...] = (101, 102, 103, 104, 105, 106)
            elif m_mode in ("rec_2", "rec_1"):
                touch_dims = rec_stats if rec_stats else (101, 102)
            elif m_mode == "dual_observed":
                touch_dims = tuple(int(x) for x in (meta.get("observed_stats") or rec_stats[:2])) or (101, 102)
            else:
                st_d = int(meta.get("stat", 0) or 0)
                touch_dims = (st_d,) if 101 <= st_d <= 106 else (101, 102, 103, 104, 105, 106)
        elif cand_kind == "stamina_stat" and isinstance(meta, dict):
            m_mode = str(meta.get("mode") or "rand_1")
            touch_dims = (rec_stats if rec_stats else (101, 102)) if m_mode == "rec_1" else (101, 102, 103, 104, 105, 106)
        else:
            touch_dims = ()
        paid_cands.append({
            "id": iid,
            "kind": cand_kind,
            "name": nm,
            "num": inum,
            "price": iprice,
            "det_rank": det_rank,
            "tie_score": tie_score,
            "is_restockable": is_store_item_arashiyama_restockable(it, state),
            "touch_dims": touch_dims,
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

    if isinstance(eval_cache, dict):
        _eval_one_cache: dict[tuple, tuple] = eval_cache.setdefault("eval_one", {})
        _arashi_step_evs_cache: dict = eval_cache.setdefault("step_evs", {})
    else:
        _eval_one_cache = {}
        _arashi_step_evs_cache = {}
        _gift_ev_cache = {}

    if isinstance(eval_cache, dict):
        _gift_ev_cache = eval_cache.setdefault("gift_ev_cache", {})

    def _eval_one(cand: dict, cur_p: dict) -> dict:
        c_kind = cand["kind"]
        if c_kind == "special":
            sp_tag = "白神2★折0金" if int(cand.get("price", 0) or 0) == 0 else "白神2★特供"
            return {"ev": 95.0, "real_gain": 0.0, "next_props": cur_p, "tag": sp_tag}
        t_dims = cand.get("touch_dims") or (101, 102, 103, 104, 105, 106)
        n_td = len(t_dims)
        if n_td == 1:
            cache_k = (cand["id"], c_kind, cur_p.get(t_dims[0]))
        elif n_td == 2:
            cache_k = (cand["id"], c_kind, cur_p.get(t_dims[0]), cur_p.get(t_dims[1]))
        elif n_td == 6:
            cache_k = (
                cand["id"], c_kind,
                cur_p.get(t_dims[0]), cur_p.get(t_dims[1]), cur_p.get(t_dims[2]),
                cur_p.get(t_dims[3]), cur_p.get(t_dims[4]), cur_p.get(t_dims[5]),
            )
        else:
            cache_k = (cand["id"], c_kind) + tuple(cur_p.get(k) for k in t_dims)
        cached = _eval_one_cache.get(cache_k)
        if cached is not None:
            c_ev, c_real, c_tag, c_deltas = cached
            if c_deltas:
                nxt_p = dict(cur_p)
                for dk, dv in c_deltas:
                    nxt_p[dk] = dv
            else:
                nxt_p = cur_p
            return {"ev": c_ev, "real_gain": c_real, "next_props": nxt_p, "tag": c_tag}
        if c_kind == "stat":
            res_ev = calc_shop_stat_item_ev(
                cand["id"], state, strat_eff, cur_props=cur_p, cnt=1, rem_trains_override=0
            )
        else:
            res_ev = eval_final_clearance_stamina_stat_item(cand["id"], state, strat_eff, cur_p, cnt=1)
        nxt_raw = res_ev.get("next_props") or cur_p
        deltas = tuple((k, nxt_raw[k]) for k in t_dims if k in nxt_raw and nxt_raw[k] != cur_p.get(k))
        _eval_one_cache[cache_k] = (res_ev.get("ev", 0.0), res_ev.get("real_gain", 0.0), res_ev.get("tag", ""), deltas)
        return res_ev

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
    # 过滤掉买不起或初始单件 EV <= 0 的候选（如已触顶或数值待核验）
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

    # 按单金 EV 效率降序排列，常规货架 <=7 格完全无剪枝穷举；异常大货架安全截断前 12 格
    viable_cands.sort(key=lambda x: (-(x["unit_ev"] / max(1, x["price"])), -x["unit_ev"], -x["tie_score"], x["id"]))
    if len(viable_cands) > 12:
        viable_cands = viable_cands[:12]
    # 带日向巡时按单价升序遍历，确保“先买便宜件凑满 3 触发 +30 金、再买原超预算贵货”的合法顺序全部可达
    if has_hinata_clr and len(viable_cands) > 1:
        viable_cands.sort(key=lambda x: (int(x["price"]), -float(x["unit_ev"]), int(x["id"])))

    # 预计算后缀最小单价：即使 rem_g == 0，若后续仍有 price == 0 折 0 金候选也绝不提前剪枝
    n_vc = len(viable_cands)
    suffix_min_price = [10**9] * (n_vc + 1)
    for i_sp in range(n_vc - 1, -1, -1):
        suffix_min_price[i_sp] = min(int(viable_cands[i_sp]["price"]), suffix_min_price[i_sp + 1])

    # 雪原买满赠礼（5件 31222/31227 / 15件 31223/31228 / 30件 31224/31229 / 60件 31226/31231 补给箱）跳档奖励
    can_trigger_gift5 = bool(is_bliz and not shelf_has_gift5 and post_free_buy_cnt < int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD))
    can_trigger_gift15 = bool(is_bliz and not shelf_has_gift15 and post_free_buy_cnt < 15)
    can_trigger_gift30 = bool(is_bliz and not shelf_has_gift30 and post_free_buy_cnt < 30)
    can_trigger_gift60 = bool(is_bliz and not shelf_has_gift60 and post_free_buy_cnt < 60)
    _enh_lv = get_effective_season_enhance_total_lv(state)
    _gift_upgraded = bool(_enh_lv is not None and _enh_lv >= 190)
    _gift_milestones = (
        (
            (can_trigger_gift5, int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD), 31227, "买5赠礼"),
            (can_trigger_gift15, 15, 31228, "神秘补给箱"),
            (can_trigger_gift30, 30, 31229, "豪华补给箱"),
            (can_trigger_gift60, 60, 31231, "豪华补给箱"),
        )
        if _gift_upgraded
        else (
            (can_trigger_gift5, int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD), BLIZZARD_STORE_FREE_GIFT_ID, "买5赠礼"),
            (can_trigger_gift15, 15, 31223, "神秘补给箱"),
            (can_trigger_gift30, 30, 31224, "神秘补给箱"),
            (can_trigger_gift60, 60, 31226, "神秘补给箱"),
        )
    )

    def _gift_milestone_bonus(paid_qty: int, cur_p: dict) -> tuple[float, float, list[str]]:
        if not is_bliz or paid_qty <= 0:
            return 0.0, 0.0, []
        tot_cnt = post_free_buy_cnt + paid_qty
        b_ev = 0.0
        b_real = 0.0
        names: list[str] = []
        p_sig = None
        for can_trig, thr_cnt, g_iid, g_label in _gift_milestones:
            if can_trig and tot_cnt >= thr_cnt:
                if p_sig is None:
                    p_sig = (
                        cur_p.get(101, 0), cur_p.get(102, 0), cur_p.get(103, 0),
                        cur_p.get(104, 0), cur_p.get(105, 0), cur_p.get(106, 0),
                    )
                g_ck = (g_iid, p_sig)
                cached_g = _gift_ev_cache.get(g_ck)
                if cached_g is None:
                    g_res = calc_shop_stat_item_ev(
                        g_iid, state, strat_eff, cur_props=cur_p, cnt=1, rem_trains_override=0
                    )
                    cached_g = (float(g_res.get("ev", 0.0) or 0.0), float(g_res.get("real_gain", 0.0) or 0.0))
                    _gift_ev_cache[g_ck] = cached_g
                g_ev, g_real = cached_g
                if g_ev > 0.0:
                    b_ev += g_ev
                    b_real += g_real
                    names.append(g_label)
        return b_ev, b_real, names

    # 比较键：(总EV, 总真实面板增量, -总花费, -总购买件数, 确定性分, 短板/推荐属性破平, -最小ID序列)
    best_key: tuple = (0.0, 0.0, 0, 0, -1, -1.0, ())
    best_picked: list[dict] = []
    best_spent = 0
    best_rem_gold = effective_gold
    best_ev = 0.0
    best_real = 0.0
    best_gifts: list[str] = []

    _clr_chain_steps_cache: dict[tuple, tuple[tuple[float, float], ...]] = {}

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
        if idx >= len(viable_cands) or rem_g < suffix_min_price[idx]:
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
                        iid_x = int(x_pk["id"])
                        p_x = int(x_pk["price"])
                        c_x = max(1, int(x_pk.get("count", 1) or 1))
                        u_x = float(x_pk.get("ev", 0.0) or 0.0) / float(c_x)
                        prep_k = (iid_x, p_x, c_x, u_x)
                        steps_seq = _clr_chain_steps_cache.get(prep_k)
                        if steps_seq is None:
                            steps_seq = get_arashiyama_stat_chain_steps(
                                iid_x,
                                p_x,
                                u_x,
                                effective_gold,
                                state,
                                profile=arashi_prof_clr,
                                stock_num=c_x,
                                strategy=strat_eff,
                                cur_props=props_start,
                                is_final=True,
                                step_evs_cache=_arashi_step_evs_cache,
                            )
                            _clr_chain_steps_cache[prep_k] = steps_seq
                        if steps_seq:
                            exp_net_x = 0.0
                            p_opp_x = p_x * avg_ev_per_g
                            for surv_p_x, st_ev_x in steps_seq:
                                st_net_x = st_ev_x - p_opp_x
                                if st_net_x <= 0.0:
                                    break
                                exp_net_x += surv_p_x * st_net_x
                            exp_net_x_r = round(exp_net_x, 2)
                            if exp_net_x_r > best_item_upgrade:
                                best_item_upgrade = exp_net_x_r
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
        if price_c < 0 or stock_c <= 0 or rem_g < price_c:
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
                "kind": "special" if cand["kind"] == "special" else "stat",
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

    if viable_cands and effective_gold >= suffix_min_price[0]:
        _dfs(0, effective_gold, props_start, 0.0, 0.0, 0, 0, 0, 0.0, [])

    # 保持真实可执行购买先后序：高价值优先，但当带日向返现需要先买便宜件凑足预算解锁贵货时，
    # 自动把当前余额买得起的垫件排到贵货之前，避免出现「先买①但现金不够」的死锁顺序。
    ordered_paid: list[dict] = []
    if best_picked:
        remaining = list(best_picked)
        rem_shelf_stock_by_id: dict[int, int] = {
            int(vc["id"]): max(1, int(vc.get("num", 1) or 1))
            for vc in viable_cands
        }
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
                        clr_stat_cands = [
                            {
                                "id": int(vc["id"]),
                                "price": int(vc["price"]),
                                "stock_num": rem_shelf_stock_by_id.get(int(vc["id"]), 0),
                                "unit_ev": float(vc.get("unit_ev", 0.0) or 0.0),
                                "is_restockable": bool(vc.get("is_restockable", False)),
                                "is_discounted_zero": False,
                            }
                            for vc in viable_cands
                            if rem_shelf_stock_by_id.get(int(vc["id"]), 0) > 0
                        ]
                        clr_full_cost, clr_est_hinata = estimate_arashiyama_full_clear_cost(
                            state,
                            arashi_prof_clr,
                            clr_stat_cands,
                            gold_unit_opp=0.0,
                            cur_buy_cnt=sim_buy_cnt,
                        )
                        can_clr_full_clear = (sim_gold + clr_est_hinata) >= clr_full_cost
                        is_clr_gold_bottleneck = (
                            (not arashi_prof_clr.get("has_hk2"))
                            and (not can_clr_full_clear)
                        )
                        per_cap_clr = int(arashi_prof_clr.get("per_item_cap", 2) or 2)
                        rem_total_clr = max(0, int(arashi_prof_clr.get("rem_total", 0) or 0))
                        last_buy_id_clr = int(state.get("last_store_buy_item_id", 0) or 0)

                        aff_meta_clr: dict[int, tuple[dict, float, int, bool, bool]] = {}
                        for t_a in affordable:
                            idx_a, it_a = t_a[0], t_a[1]
                            p_a = max(0, int(it_a.get("price", 0) or 0))
                            cnt_a = max(1, int(it_a.get("count", 1) or 1))
                            u_ev_a = float(it_a.get("ev", 0.0) or 0.0) / float(cnt_a)
                            m_a = calc_arashiyama_item_chain_metrics(
                                int(it_a.get("id", 0) or 0),
                                p_a,
                                u_ev_a,
                                sim_gold,
                                0.0,
                                state,
                                profile=arashi_prof_clr,
                                is_restockable=bool(it_a.get("is_restockable", False)),
                                stock_num=cnt_a,
                                is_stat_like=True,
                                strategy=strat_eff,
                                cur_props=props_start,
                                is_final=True,
                                step_evs_cache=_arashi_step_evs_cache,
                            )
                            can_rst_pos_a = bool(m_a["can_restock"] and m_a["per_slot_net_ev"] > 0.0)
                            is_cap_a = bool(
                                can_clr_full_clear
                                and bool(it_a.get("is_restockable", False))
                                and (not m_a["can_restock"])
                                and int(m_a.get("cur_restocked", 0) or 0) >= per_cap_clr
                                and u_ev_a > 0.0
                            )
                            aff_meta_clr[idx_a] = (m_a, u_ev_a, p_a, can_rst_pos_a, is_cap_a)

                        inline_cont_clr: set[int] = set()
                        for t_x in affordable:
                            idx_x = t_x[0]
                            m_x, u_ev_x, p_x, can_rst_pos_x, is_cap_x = aff_meta_clr[idx_x]
                            if is_cap_x or not can_rst_pos_x:
                                continue
                            cur_r_x = int(m_x.get("cur_restocked", 0) or 0)
                            if cur_r_x <= 0:
                                continue
                            d_x = min(rem_total_clr, max(0, per_cap_clr - cur_r_x))
                            if d_x <= 0:
                                continue
                            better_y_clr = []
                            for t_y in affordable:
                                idx_y = t_y[0]
                                if idx_y == idx_x:
                                    continue
                                m_y, u_ev_y, p_y, can_rst_pos_y, _is_cap_y = aff_meta_clr[idx_y]
                                if not can_rst_pos_y:
                                    continue
                                if is_clr_gold_bottleneck:
                                    is_bet = (u_ev_y / max(1, p_y)) > (u_ev_x / max(1, p_x)) + 0.02
                                else:
                                    is_bet = (
                                        (m_y["is_stacking"] and not m_x["is_stacking"])
                                        or (
                                            (not m_x["is_stacking"])
                                            and float(m_y["per_slot_net_ev"]) > float(m_x["per_slot_net_ev"]) + 0.5
                                        )
                                    )
                                if is_bet:
                                    better_y_clr.append(m_y)
                            if not better_y_clr:
                                inline_cont_clr.add(idx_x)
                            elif can_clr_full_clear and not any(m_y["is_stacking"] for m_y in better_y_clr):
                                d_bet_clr = sum(
                                    min(rem_total_clr, max(0, per_cap_clr - int(m_y.get("cur_restocked", 0) or 0)))
                                    for m_y in better_y_clr
                                )
                                if d_x + d_bet_clr <= rem_total_clr:
                                    inline_cont_clr.add(idx_x)

                        def _clr_arashi_key(t: tuple[int, dict, int, int]) -> tuple:
                            idx_t, it_t = t[0], t[1]
                            iid_t = int(it_t.get("id", 0) or 0)
                            m_t, u_ev_t, p_t, can_rst_pos, is_capped_finish_clr = aff_meta_clr[idx_t]
                            is_cont_clr = idx_t in inline_cont_clr
                            is_inline_clr = is_capped_finish_clr or is_cont_clr
                            is_focus_clr = bool(is_inline_clr and last_buy_id_clr > 0 and iid_t == last_buy_id_clr)
                            cur_r_t = int(m_t.get("cur_restocked", 0) or 0)
                            tie_t = calc_shop_stat_tie_score(iid_t, state, cur_props=props_start)
                            if is_clr_gold_bottleneck:
                                if p_t > 0:
                                    roi_t = u_ev_t / float(p_t)
                                else:
                                    orig_t = resolve_blizzard_item_orig_price({"id": iid_t}, state=state)
                                    if orig_t is None or orig_t <= 0:
                                        mt_cat = get_store_item_meta(iid_t, state) or {}
                                        orig_t = int(mt_cat.get("orig_price") or mt_cat.get("price") or 30)
                                    roi_t = float(m_t["per_slot_net_ev"]) / float(max(1, orig_t))
                                return (
                                    -(1 if is_inline_clr else 0),
                                    -(1 if is_focus_clr else 0),
                                    -(1 if is_capped_finish_clr else 0),
                                    -(1 if can_rst_pos else 0),
                                    -roi_t,
                                    -m_t["per_slot_net_ev"],
                                    -(cur_r_t if is_inline_clr else 0),
                                    -u_ev_t,
                                    -tie_t,
                                    iid_t,
                                )
                            return (
                                -(1 if is_inline_clr else 0),
                                -(1 if is_focus_clr else 0),
                                -(1 if is_capped_finish_clr else 0),
                                -(1 if m_t["is_stacking"] else 0),
                                -(1 if can_rst_pos else 0),
                                -m_t["per_slot_net_ev"],
                                -(cur_r_t if is_inline_clr else 0),
                                -u_ev_t,
                                -p_t,
                                -tie_t,
                                iid_t,
                            )
                        affordable.sort(key=_clr_arashi_key)
                    else:
                        last_buy_id_clr = int(state.get("last_store_buy_item_id", 0) or 0)
                        affordable.sort(
                            key=lambda t: (
                                -(
                                    1
                                    if (
                                        last_buy_id_clr > 0
                                        and int(t[1].get("id", 0) or 0) == last_buy_id_clr
                                        and arashi_prof_clr.get("active")
                                    )
                                    else 0
                                ),
                                -float(t[1].get("ev", 0.0)),
                                -int(t[1].get("price", 0)) * max(1, int(t[1].get("count", 1) or 1)),
                                int(t[1].get("id", 0)),
                            )
                        )
                pick_idx, pick_item, next_g, next_b = affordable[0]
                ordered_paid.append(pick_item)
                pk_id = int(pick_item.get("id", 0) or 0)
                if pk_id in rem_shelf_stock_by_id:
                    rem_shelf_stock_by_id[pk_id] = max(
                        0, rem_shelf_stock_by_id[pk_id] - max(1, int(pick_item.get("count", 1) or 1))
                    )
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
    gold_arb_items: list[dict] = []
    if gold_arb_cands:
        total_viable_cost = sum(int(c["price"]) * int(c["num"]) for c in viable_cands)
        cash_gap_final = max(0, total_viable_cost - effective_gold)
        if cash_gap_final > 0:
            for it_g in gold_arb_cands:
                lot_f = eval_store_gold_lottery_buy(
                    it_g,
                    state,
                    strategy=strat_eff,
                    avail_gold=effective_gold,
                    is_final=True,
                    cash_gap=cash_gap_final,
                )
                if lot_f and lot_f.get("recommend"):
                    iid_g = int(it_g.get("id", 0) or 0)
                    p_g = max(0, int(it_g.get("price", 0) or 0))
                    gold_arb_items.append({
                        "id": iid_g,
                        "kind": "gold_arb",
                        "name": clean_store_item_display_name(str(lot_f["name"])),
                        "count": 1,
                        "price": p_g,
                        "ev": float(lot_f["net_ev"]),
                        "real_gain": 0.0,
                        "tag": str(lot_f["tag"]),
                        "is_restockable": is_store_item_arashiyama_restockable(it_g, state),
                    })
    all_items = free_all + gold_arb_items + ordered_paid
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


def collect_weekday_shelf_potion_buffer(
    state: dict,
    strategy: Optional[dict] = None,
) -> tuple[list[tuple[int, float]], int]:
    """
    扫描平日商店货架上可随时兑现、且扣完金币机会成本与岚山补货槽损后仍具高性价比的稳定补体药缓冲：
    - 仅在平日训练（round_type==1、非周六加训）、非刷店最后日（rem_shop >= 2）、非决赛收官训生效；
    - 仅纳入 0 金免费稳药（白神特制饮料 / 名雪折 0 金稳药 / 剩余 >=2 回合的买单期 0 金药）与雪原大额折后极廉价稳药 (<=15 金且不破底仓)；
    - 严扣金币机会成本与 1041 岚山占槽成本（按直接吞槽与清满槽再喝的较小真实槽损折算），高 ΔPPA 占槽药绝不虚压体力估值；
    - 返回 `(shelf_potions, effective_rem_rounds)`，其中每项为 `(total_ps, unit_cost_ev_per_ps)`。
    """
    if int(state.get("round_type", 1) or 1) != 1 or bool(state.get("weekend_train")):
        return [], 1
    store_items = state.get("store_items") or []
    if not store_items:
        return [], 1
    rem_shop = get_days_until_shop_refresh(state)
    if rem_shop < 2:
        return [], 1
    exp_r = infer_exp_round(state)
    is_bliz = is_blizzard_chapter(state)
    if is_bliz:
        if blizzard_is_final_train(state, exp_r, int(state.get("round", 1) or 1)):
            return [], 1
        if int(state.get("chapter_cfg_id", 7) or 7) == 7 and exp_r >= 40:
            return [], 1
    if exp_r >= 45:
        return [], 1

    gold = int(state.get("gold", 0) or 0)
    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    spendable_gold = max(0, gold - int(gold_reserve or 0))
    active_states = state.get("active_states") or set()
    state_rounds = state.get("state_rounds") or {}
    has_free_spree = 377 in active_states
    free_spree_rem = max(1, int(state_rounds.get(377, 1) or 1)) if has_free_spree else rem_shop

    arashi_prof = get_arashiyama_restock_profile(state)
    arashi_active = bool(arashi_prof.get("active") and int(arashi_prof.get("rem_total", 0)) > 0)
    arashi_dppa = None

    entries: list[tuple[int, float]] = []
    total_ps_w = 0
    weighted_rem = 0
    for it in store_items:
        if not isinstance(it, dict) or not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        num = max(0, int(it.get("num", 0) or 0))
        if iid <= 0 or num <= 0:
            continue
        if price > 0 and not (is_bliz and price <= 15 and spendable_gold >= price):
            continue
        meta = get_stamina_potion_meta(iid, price, state=state)
        if not meta or meta.get("cat") != "stamina":
            continue
        if bool(meta.get("is_gamble", False)) or float(meta.get("stat_delta", 0) or 0) < 0.0:
            continue
        if price > 0 and bool(meta.get("uses_store_ppa", False)):
            continue
        eff_ps, _ = get_store_potion_effective_ps(meta, state)
        if eff_ps <= 0:
            continue
        is_shira_free = bool(meta.get("is_shirakami_free", False))
        orig_p = int(it.get("orig_price", meta.get("orig_price", 0)) or 0)
        item_rem = (
            min(rem_shop, free_spree_rem)
            if (price == 0 and has_free_spree and not is_shira_free and orig_p > 0)
            else rem_shop
        )
        if item_rem < 2:
            continue

        cnt = min(num, 4) if price == 0 else min(num, 2, spendable_gold // max(1, price))
        if cnt <= 0:
            continue
        tot_ps = eff_ps * cnt

        if price > 0:
            gold_opp_1 = max(
                0.0,
                calc_keep_gold_ev(gold, state, strategy=strategy)
                - calc_keep_gold_ev(
                    gold_after_store_buy_with_hinata(gold, price, state, step_buys=1),
                    state,
                    strategy=strategy,
                ),
            )
            stat_ev_1 = float(estimate_potion_stat_ev(meta, state, strategy=strategy) or 0.0)
            base_unit_cost = max(0.0, (gold_opp_1 - stat_ev_1) / float(eff_ps))
        else:
            base_unit_cost = 0.0

        slot_unit_cost = 0.0
        if arashi_active and can_item_consume_arashiyama_slot(it, state, profile=arashi_prof):
            if arashi_dppa is None:
                arashi_dppa = calc_blizzard_cycle_expected_dppa(state)
            slot_opp_1 = float(
                calc_arashiyama_slot_opp_cost(
                    state,
                    store_items,
                    [{"id": iid, "qty": 1, "price": price}],
                    strategy=strategy,
                    expected_dppa=arashi_dppa,
                )
                or 0.0
            )
            if slot_opp_1 > 0.0:
                slot_unit_cost = slot_opp_1 / float(eff_ps)
                drain_res = eval_arashiyama_midweek_early_drain(
                    state,
                    store_items,
                    price,
                    strategy=strategy,
                    expected_dppa=arashi_dppa,
                    exclude_item_ids={iid},
                )
                if drain_res.get("feasible"):
                    clear_cost = max(0.0, float(drain_res.get("early_clear_cost", 0.0) or 0.0))
                    slot_unit_cost = min(slot_unit_cost, clear_cost / float(tot_ps))

        unit_cost = round(base_unit_cost + slot_unit_cost, 4)
        entries.append((tot_ps, unit_cost))
        total_ps_w += tot_ps
        weighted_rem += tot_ps * item_rem

    if not entries or total_ps_w <= 0:
        return [], 1
    eff_rem = max(2, int(round(weighted_rem / float(total_ps_w))))
    return entries, eff_rem


def _collect_safe_potion_specs(
    state: dict,
    budget_gold: int,
    strategy: Optional[dict] = None,
    *,
    include_arashi_slot: bool = False,
    d_after: int = 0,
) -> list[tuple[int, int, float, int]]:
    """
    预提取当前货架全部可买稳药规格 `(ps_gain, price, unit_pen, stock_num)`：
    - 覆盖 31xxx 稳药 + 白神特制饮料（30043..30049 / 30063），排除 is_gamble=True；
    - 当 `include_arashi_slot=True` 时，为占槽稳药单瓶叠加 1041 岚山槽位机会成本（与方案 B 清槽成本取较小值），
      感知买单期 377 到期还原原价，并为 0 金不占槽的免费饮料叠加 6.0 EV 血库留存折抵，防止被视作零成本无限空气。
    """
    budget = max(0, int(budget_gold or 0))
    store_items = state.get("store_items") or []
    if not store_items:
        return []
    active_states = state.get("active_states") or set()
    state_rounds = state.get("state_rounds") or {}
    has_free_spree = 377 in active_states
    free_spree_rem = max(1, int(state_rounds.get(377, 1) or 1)) if has_free_spree else 99
    arashi_prof = get_arashiyama_restock_profile(state) if include_arashi_slot else None
    arashi_active = bool(
        include_arashi_slot
        and arashi_prof
        and arashi_prof.get("active")
        and int(arashi_prof.get("rem_total", 0) or 0) > 0
    )
    dppa = calc_blizzard_cycle_expected_dppa(state) if arashi_active else None

    specs: list[tuple[int, int, float, int]] = []
    for it in store_items:
        if not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        raw_price = max(0, int(it.get("price", 0) or 0))
        num = max(0, int(it.get("num", 1) or 0))
        if num <= 0:
            continue
        meta = get_stamina_potion_meta(iid, raw_price, state)
        if not meta or meta.get("cat") != "stamina" or meta.get("is_gamble", False):
            continue
        is_shira_free = bool(meta.get("is_shirakami_free", False))
        orig_p = max(0, int(it.get("orig_price", meta.get("orig_price", 0)) or 0))
        # 买单期 377 若在到达周末前即到期，周末买药需按原价付费，不可按 0 金假免费压平周末台阶
        if (
            include_arashi_slot
            and raw_price == 0
            and has_free_spree
            and not is_shira_free
            and orig_p > 0
            and free_spree_rem <= max(0, int(d_after)) + 1
        ):
            price = orig_p
        else:
            price = raw_price
        if price > budget:
            continue
        ps_gain, _ = get_store_potion_effective_ps(meta, state)
        ps_gain = int(ps_gain or 0)
        if ps_gain <= 0:
            continue
        stat_pen = max(0.0, -float(meta.get("stat_delta", 0) or 0))
        slot_pen = 0.0
        free_bank_pen = 0.0
        if include_arashi_slot:
            if arashi_active and can_item_consume_arashiyama_slot(it, state, profile=arashi_prof):
                slot_pen = float(
                    calc_arashiyama_slot_opp_cost(
                        state,
                        store_items,
                        [{"id": iid, "qty": 1, "price": price}],
                        strategy=strategy,
                        expected_dppa=dppa,
                    )
                    or 0.0
                )
                if slot_pen > 0.0:
                    drain_res = eval_arashiyama_midweek_early_drain(
                        state,
                        store_items,
                        price,
                        strategy=strategy,
                        expected_dppa=dppa,
                        exclude_item_ids={iid},
                    )
                    if drain_res.get("feasible"):
                        clear_cost = max(0.0, float(drain_res.get("early_clear_cost", 0.0) or 0.0))
                        slot_pen = min(slot_pen, clear_cost / float(max(1, num)))
            if price == 0 and slot_pen <= 0.0:
                free_bank_pen = 6.0
        specs.append((ps_gain, price, stat_pen + slot_pen + free_bank_pen, num))
    return specs


def _solve_safe_potion_knapsack(
    specs: list[tuple[int, int, float, int]],
    need_ps: int,
    budget: int,
    g_now: float,
    keep_now: float,
    state: dict,
    strategy: Optional[dict] = None,
    *,
    min_opp: float = 6.0,
) -> Optional[float]:
    if need_ps <= 0:
        return 0.0
    if not specs:
        return None
    units: list[tuple[int, int, float]] = []
    for ps_gain, price, unit_pen, num in specs:
        if price > budget:
            continue
        take_cap = min(num, (need_ps + ps_gain - 1) // ps_gain)
        for _ in range(take_cap):
            units.append((ps_gain, price, unit_pen))
    if not units:
        return None

    dp: dict[tuple[int, int], float] = {(0, 0): 0.0}
    best_reach: dict[int, float] = {}
    for ps_gain, price, unit_pen in units:
        nxt = dict(dp)
        for (g_acc, s_acc), p_acc in dp.items():
            ns = s_acc + price
            if ns > budget:
                continue
            ng = min(need_ps, g_acc + ps_gain)
            np = p_acc + unit_pen
            if ng >= need_ps:
                prev_r = best_reach.get(ns)
                if prev_r is None or np < prev_r:
                    best_reach[ns] = np
            key = (ng, ns)
            prev = nxt.get(key)
            if prev is None or np < prev:
                nxt[key] = np
        dp = nxt
    if not best_reach:
        return None

    best_opp: Optional[float] = None
    for spent, pen in best_reach.items():
        if spent > 0:
            gold_opp = max(
                min_opp,
                keep_now - calc_keep_gold_ev(max(0.0, g_now - spent), state, strategy=strategy),
            )
        else:
            gold_opp = 0.0
        tot = gold_opp + pen
        if best_opp is None or tot < best_opp:
            best_opp = tot
    return best_opp


def calc_safe_potion_reach_min_opp(
    state: dict,
    base_ps: int,
    target_ps: int,
    budget_gold: int,
    strategy: Optional[dict] = None,
    *,
    min_opp: float = 6.0,
    include_arashi_slot: bool = False,
) -> Optional[float]:
    """
    雪原专属真实抬线药极小背包校验（公开底座）：
    - 覆盖 31xxx 稳药 + 白神特制饮料（30043..30049 / 30063），排除 is_gamble=True；
    - 计入雪原 eff66 实际单瓶回体量（get_store_potion_effective_ps）与库存 num 约束；
    - 0 金白神药在 budget_gold=0 时照常放行；付费药严格受 budget_gold 约束；
    - `include_arashi_slot=True` 时，额外计入 1041 岚山槽位机会成本与 0 金非占槽饮料 6.0 EV 血库留存折抵；
    - 可达时返回最小真实总成本（金币机会成本 + 苦味扣属性 + 槽损/留存折抵），不可达返 None。
    """
    need_ps = int(target_ps) - int(base_ps)
    if need_ps <= 0:
        return 0.0
    budget = max(0, int(budget_gold or 0))
    specs = _collect_safe_potion_specs(
        state,
        budget,
        strategy=strategy,
        include_arashi_slot=include_arashi_slot,
    )
    if not specs:
        return None
    g_now = float(state.get("gold", 0) or 0)
    keep_now = calc_keep_gold_ev(g_now, state, strategy=strategy)
    return _solve_safe_potion_knapsack(
        specs,
        need_ps,
        budget,
        g_now,
        keep_now,
        state,
        strategy=strategy,
        min_opp=min_opp,
    )


def calc_blizzard_heavy_work_weekend_step_profile(
    state: dict,
    strategy: Optional[dict] = None,
    *,
    shelf_potions: Optional[list[tuple[int, float]]] = None,
) -> dict:
    """
    雪原商店流平时体力 → 周末 30/40/95 重打工台阶统一势能画像（供 training/weekday_shop/events 单向复用）：
    - 严格门禁：仅雪原剧本 (ch6/ch7) + store_flow + 常规平日 (ch6: R1~40 / ch7: R1~33 且 day_in_wk <= 4) 生效；
      老剧本 ch5、训练/扭蛋/小游戏流、决赛周与周末恒返 {"active": False} 严保零漂移；
    - 实时重打工 vs 轻打工净差 (G1, G2) 严格同源 weekend_candidates（去急招 2× 污染、含保底小费+暴击差+升级递延-25体周末成本）；
    - 三大物理门槛 30(鹿道) / 40(周六单重) / 95(周六+周日双重=25+25+45) 自动适配 600007 持续回体与百目鬼阵容；
    - 用含 1041 岚山槽损的稳药背包上包络封顶（W2 R8/R9 即将刷店自动隔离），数学保证 sat_phi(p) 全域单调不减。
    """
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return {"active": False}
    if int(state.get("round_type", 1) or 1) != 1 or bool(state.get("weekend_train")):
        return {"active": False}
    arch_key, _, _ = fast_strategy_archetype(strategy)
    if arch_key != "store":
        return {"active": False}
    exp_r = infer_exp_round(state)
    bliz_cid = int(state.get("chapter_cfg_id", 7) or 7)
    max_wd_r = 40 if bliz_cid == 6 else 33
    if exp_r < 1 or exp_r > max_wd_r:
        return {"active": False}
    day_in_wk = (exp_r - 1) % 7
    if day_in_wk > 4:
        return {"active": False}

    cap = get_ps_max(state)
    week_no = (exp_r - 1) // 7 + 1
    d_after = 4 - day_in_wk
    fri_r = (week_no - 1) * 7 + 5
    camp_fri = blizzard_camp_lv3_fri_heal(state, exp_r=fri_r)

    wsal = state.get("work_base_salaries") or {}
    _wh_raw = wsal.get(105) if 105 in wsal else wsal.get("105")
    _wl_raw = wsal.get(104) if 104 in wsal else wsal.get("104")
    wh_ent = (
        _wh_raw
        if isinstance(_wh_raw, dict)
        else ({"base_gold": int(_wh_raw)} if isinstance(_wh_raw, (int, float)) else {})
    )
    wl_ent = (
        _wl_raw
        if isinstance(_wl_raw, dict)
        else ({"base_gold": int(_wl_raw)} if isinstance(_wl_raw, (int, float)) else {})
    )

    wh_tips = int(wh_ent.get("tips_gold", 30) or 30)
    raw_wh_bg = wh_ent.get("base_gold")
    if raw_wh_bg is not None:
        raw_wh_i = max(0, int(raw_wh_bg))
        wh_base = (raw_wh_i // 2) if raw_wh_i >= 220 else raw_wh_i
    elif wh_ent.get("total_gold") is not None:
        raw_wh_i = max(0, int(wh_ent["total_gold"]) - wh_tips)
        wh_base = (raw_wh_i // 2) if raw_wh_i >= 220 else raw_wh_i
    else:
        wh_base = 130

    wl_tips = int(wl_ent.get("tips_gold", 20) or 20)
    raw_wl_bg = wl_ent.get("base_gold")
    if raw_wl_bg is not None:
        raw_wl_i = max(0, int(raw_wl_bg))
        wl_base = (raw_wl_i // 2) if raw_wl_i >= 150 else raw_wl_i
    elif wl_ent.get("total_gold") is not None:
        raw_wl_i = max(0, int(wl_ent["total_gold"]) - wl_tips)
        wl_base = (raw_wl_i // 2) if raw_wl_i >= 150 else raw_wl_i
    else:
        wl_base = 80

    wh_g = float(wh_base + wh_tips)
    wl_g = float(wl_base + wl_tips)

    if wh_ent.get("work_cnt") is not None:
        wcnt = max(0, int(wh_ent["work_cnt"]))
    elif wh_ent.get("work_level") is not None:
        _wlvl = int(wh_ent["work_level"])
        wcnt = 5 if _wlvl >= 3 else (3 if _wlvl == 2 else 0)
    elif state.get("blizzard_heavy_work_cnt") is not None or state.get("work_heavy_cnt") is not None:
        wcnt = max(0, int(state.get("blizzard_heavy_work_cnt", state.get("work_heavy_cnt", 0)) or 0))
    else:
        if wh_tips >= 50 or wh_base >= 180:
            wcnt = 5
        elif wh_tips >= 40 or wh_base >= 155:
            wcnt = 3
        else:
            wcnt = 0

    rem_wk_slots_sat = 1 + max(0, 6 - week_no) * 2 + (1 if (bliz_cid == 6 and week_no <= 6) else 0)
    g_now = float(state.get("gold", 0) or 0)
    unit_g = max(
        0.0,
        (
            calc_keep_gold_ev(280.0, state, strategy=strategy)
            - calc_keep_gold_ev(120.0, state, strategy=strategy)
        )
        / 160.0,
    )
    tip_unit = min(1.10, unit_g)
    upg_unit = max(0.45, min(0.85, unit_g))
    tip_diff = max(0.0, (wh_tips * (0.50 if wh_tips >= 40 else 0.35) - wl_tips * 0.35) * tip_unit)
    c_ps = max(
        0.0,
        -calc_stamina_potential_delta(
            min(cap, 80),
            min(cap, 55),
            state,
            is_weekend=True,
            strategy=strategy,
        ),
    )

    cash_diff_1 = max(
        0.0,
        calc_keep_gold_ev(g_now + wh_g, state, strategy=strategy)
        - calc_keep_gold_ev(g_now + wl_g, state, strategy=strategy),
    )
    upg_1 = calc_blizzard_heavy_work_upgrade_ev(wcnt, rem_wk_slots_sat, upg_unit, arch_key="store")
    g1 = max(0.0, cash_diff_1 + tip_diff + upg_1 - c_ps)

    g_sat_end = g_now + wh_g
    cash_diff_2 = max(
        0.0,
        calc_keep_gold_ev(g_sat_end + wh_g, state, strategy=strategy)
        - calc_keep_gold_ev(g_sat_end + wl_g, state, strategy=strategy),
    )
    upg_2 = calc_blizzard_heavy_work_upgrade_ev(
        wcnt + 1,
        max(0, rem_wk_slots_sat - 1),
        upg_unit,
        arch_key="store",
    )
    g2 = max(0.0, cash_diff_2 + tip_diff + upg_2 - c_ps)

    # 600007 等每晚持续回体：覆及周五晚(d_after+1)折抵周六起点，覆及周六晚(d_after+2)再折抵周日起点
    daily_regen, rem_regen = get_active_nightly_ps_regen(state)
    sat_regen = daily_regen if (daily_regen > 0 and rem_regen >= d_after + 1) else 0
    sun_regen = daily_regen if (daily_regen > 0 and rem_regen >= d_after + 2) else 0
    t_deer = max(0, 30 - sat_regen)
    t_sat = max(t_deer, max(0, 40 - sat_regen))
    t_dual = max(t_sat, max(0, 95 - sat_regen - sun_regen))

    has_dm = has_doumeki_in_lineup(state)
    v_deer = 0.25 * g1
    v_sat = (0.65 if has_dm else 0.90) * g1
    v_dual = v_sat + (0.65 if has_dm else 0.78) * g2

    def _raw_phi(p_val: int) -> float:
        if p_val >= t_dual:
            return v_dual
        if p_val >= t_sat:
            return v_sat
        if p_val >= t_deer:
            return v_deer
        return 0.0

    # W2 周一/周二 (R8/R9) 在 R10 刷店，当前 W1 旧货架不延续至 W2 周末
    shelf_persists = exp_r not in (8, 9)
    budget_g = max(0, int(g_now))
    pot_specs = (
        _collect_safe_potion_specs(
            state,
            budget_g,
            strategy=strategy,
            include_arashi_slot=True,
            d_after=d_after,
        )
        if shelf_persists
        else []
    )
    keep_now = calc_keep_gold_ev(g_now, state, strategy=strategy) if pot_specs else 0.0
    thresholds = (t_deer, t_sat, t_dual)
    phi_cache: dict[int, float] = {}

    def sat_phi(p_in: int) -> float:
        p_clamped = max(0, min(cap, int(p_in)))
        cached = phi_cache.get(p_clamped)
        if cached is not None:
            return cached
        best_v = _raw_phi(p_clamped)
        if pot_specs:
            for tgt in thresholds:
                if tgt <= p_clamped:
                    continue
                tgt_raw = _raw_phi(tgt)
                if tgt_raw <= best_v + 1e-9:
                    continue
                c_pot = _solve_safe_potion_knapsack(
                    pot_specs,
                    tgt - p_clamped,
                    budget_g,
                    g_now,
                    keep_now,
                    state,
                    strategy=strategy,
                    min_opp=6.0,
                )
                if c_pot is not None:
                    cand_v = tgt_raw - c_pot
                    if cand_v > best_v:
                        best_v = cand_v
        phi_cache[p_clamped] = best_v
        return best_v

    phi_max = sat_phi(cap)
    phi_gap = max(0.0, phi_max - sat_phi(20))
    if not shelf_persists:
        wd_shelf_potions: list[tuple[int, float]] = []
    else:
        if shelf_potions is not None:
            wd_shelf_potions = list(shelf_potions)
        else:
            wd_shelf_potions, _ = collect_weekday_shelf_potion_buffer(state, strategy=strategy)
        # 补齐货架上 price > 15 但真实单价（金币机会成本 + 岚山槽损/扣属性）仍低于平日边际斜率的高性价比稳药
        # （如 20 金 +40 体精力饮料+），平滑衔接周四→周五药水封顶，同时确保常规 30/70 金药与高槽损占槽药零漂移
        for ps_gain_s, price_s, unit_pen_s, num_s in pot_specs:
            if price_s <= 15 or ps_gain_s <= 0 or num_s <= 0:
                continue
            max_cnt_s = min(num_s, budget_g // max(1, price_s))
            if max_cnt_s <= 0:
                continue
            gold_opp_s = max(
                0.0,
                keep_now
                - calc_keep_gold_ev(
                    gold_after_store_buy_with_hinata(int(g_now), price_s, state, step_buys=1),
                    state,
                    strategy=strategy,
                ),
            )
            u_cost_s = round(max(0.0, (gold_opp_s + unit_pen_s) / float(ps_gain_s)), 4)
            wd_shelf_potions.append((ps_gain_s * max_cnt_s, u_cost_s))

    return {
        "active": True,
        "exp_r": exp_r,
        "day_in_wk": day_in_wk,
        "d_after": d_after,
        "cap": cap,
        "camp_fri": camp_fri,
        "shelf_persists": shelf_persists,
        "g1": round(g1, 2),
        "g2": round(g2, 2),
        "t_deer": t_deer,
        "t_sat": t_sat,
        "t_dual": t_dual,
        "v_deer": round(v_deer, 2),
        "v_sat": round(v_sat, 2),
        "v_dual": round(v_dual, 2),
        "raw_phi_gap": v_dual,
        "wd_shelf_potions": wd_shelf_potions,
        "phi_max": phi_max,
        "phi_gap": phi_gap,
        "sat_phi": sat_phi,
    }


def calc_blizzard_weekday_work_ps_potential_delta(
    p_from: int,
    p_to: int,
    state: dict,
    *,
    strategy: Optional[dict] = None,
    profile: Optional[dict] = None,
    is_story: bool = False,
) -> float:
    """
    雪原商店流平时体力变化 (p_from -> p_to) 对周末重打工 30/40/95 势能的边际贡献：
    - 周五训后 (d_eff == 0)：精确周六台阶差 sat_phi(min(cap, p_to + camp_fri)) - sat_phi(min(cap, p_from + camp_fri))；
      （注意：周五训练/休息在 training.py 中直接用统一缺口 sat_phi - phi_max <= 0，严禁双算）
    - 周一~周四 (d_eff >= 1，含训前剧情 d_eff = d_after + 1)：平滑凹积分，设满体静默上限 target_hi <= cap - 22
      （130 上限时 <=108 体）杜绝 R1/R24 满体误翻 6 号意识；并与平日货架稳药血库同源做严格凹上包络，
      确保常规高价药与高槽损占槽药 (unit_cost >= base_rate) 严格零漂移，同时免费/低价稳药平滑衔接周四→周五；
    - 周一~周四若已生效多日神之庇佑 (state_id=205, round_num>=2)，明日全训锁 0% 失败，严禁在无敌期内虚抬提前休息反超 0% 失败彩圈。
    """
    prof = (
        profile
        if isinstance(profile, dict)
        else calc_blizzard_heavy_work_weekend_step_profile(state, strategy=strategy)
    )
    if not prof or not prof.get("active"):
        return 0.0
    cap = int(prof.get("cap", get_ps_max(state)) or 130)
    p0 = max(0, min(cap, int(p_from)))
    p1 = max(0, min(cap, int(p_to)))
    if p0 == p1:
        return 0.0

    d_after = int(prof.get("d_after", 0) or 0)
    d_eff = (d_after + 1) if is_story else d_after
    camp_fri = int(prof.get("camp_fri", 0) or 0)
    if d_eff <= 0:
        phi_gap = float(prof.get("phi_gap", 0.0) or 0.0)
        if phi_gap <= 1.0:
            return 0.0
        sat_phi = prof["sat_phi"]
        return round(
            float(sat_phi(min(cap, p1 + camp_fri))) - float(sat_phi(min(cap, p0 + camp_fri))),
            2,
        )

    # 周一~周四已挂多日神之庇佑 (state_id=205, rem>=2)：明日全训锁 0% 失败，提前休息/屯体不如无敌期内照常训并留到周五休
    if (
        d_after >= 1
        and (205 in (state.get("active_states") or ()))
        and int((state.get("state_rounds") or {}).get(205, 0) or 0) >= 2
    ):
        return 0.0

    raw_phi_gap = float(prof.get("raw_phi_gap", prof.get("v_dual", 0.0)) or 0.0)
    if raw_phi_gap <= 1.0:
        return 0.0

    decay_tbl = {1: 0.45, 2: 0.36, 3: 0.30, 4: 0.25, 5: 0.22}
    decay = decay_tbl.get(d_eff, 0.22)
    base_rate = min(0.65, (raw_phi_gap / 95.0) * decay)
    t_dual = int(prof.get("t_dual", 95) or 95)
    target_hi = min(max(0, cap - 22), max(55, t_dual - camp_fri + d_eff * 12))

    raw_pots = prof.get("wd_shelf_potions") or []
    cheap_pots = sorted(
        [(int(ps_v), float(u_c)) for ps_v, u_c in raw_pots if int(ps_v) > 0 and float(u_c) < base_rate],
        key=lambda x: x[1],
    )

    def _integral(x: int) -> float:
        val = float(min(x, target_hi)) * base_rate
        if cheap_pots:
            room = max(0, target_hi - x)
            for pot_ps, u_cost in cheap_pots:
                if room <= 0:
                    break
                used = min(room, pot_ps)
                val += float(used) * (base_rate - u_cost)
                room -= used
        return val

    return round(_integral(p1) - _integral(p0), 2)
