#!/usr/bin/env python3
"""
ev/weekend_shop.py — 周末商店子集寻优器（DAG L7）。
"""

from __future__ import annotations

import re
from typing import Optional

from coach_catalogs import (
    BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
    STAT_NAMES,
    apply_blizzard_ppa,
    calc_blizzard_store_boosted,
    get_char_rec_stats,
)
from edu_state_machine import infer_exp_round, is_blizzard_chapter

from .constants import SHIRAKAMI_SPECIAL_DRINK_PS, SHIRAKAMI_SUPER_DRINK_PS
from .primitives import (
    calc_blizzard_cycle_expected_dppa,
    calc_stat_gain_ev,
    classify_store_stat_tier,
    count_training_days_in_window,
    get_blizzard_store_eff_ppa,
    get_blizzard_store_ppa_parts,
    get_crit_ready_equipment_count,
    get_remaining_trains,
    get_store_item_meta,
    get_store_potion_effective_ps,
    has_doumeki_in_lineup,
    has_next_week_note_egg_window,
    has_pending_blizzard_shop_ppa_growth,
    is_note_egg_exhausted,
    is_store_item_buyable,
)
from .strategy import calc_store_lineup_mult, fast_strategy_archetype, get_passive_sat_allowance
from .facility import calc_shop_facility_item_ev, resolve_effective_focus_levels
from .stamina import calc_stamina_potential
from .keep_gold import build_keep_gold_precomp, calc_keep_gold_ev
from .shop_core import (
    calc_arashiyama_bundle_restock_bonus,
    calc_arashiyama_item_chain_metrics,
    calc_hinata_buy3_rebate,
    calc_recommended_free_store_qty,
    calc_shop_bond_item_ev,
    calc_shop_ps_cap_delta_adjustment,
    calc_shop_stat_tie_score,
    can_item_consume_arashiyama_slot,
    estimate_potion_stat_ev,
    get_arashiyama_restock_profile,
    get_hinata_rebate_cap,
    get_shelf_item_restock_effect_pct,
    get_stamina_potion_meta,
    is_blizzard_deferred_free_gift,
    is_recommended_free_store_item,
    is_shirakami_special_store_item,
    is_store_item_arashiyama_restockable,
    resolve_shirakami_store_item_name,
)
from .blizzard import calc_blizzard_buy5_marginal_ev
from .shop_advice import (
    calc_arashiyama_slot_opp_cost,
    eval_store_gold_lottery_buy,
)


def build_weekend_shop_optimizer(state: dict, strategy: dict, ctx: dict) -> dict:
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
    _kg_precomp_base = build_keep_gold_precomp(state, strategy=strategy)
    _kg_precomp_nb: Optional[dict] = None
    _is_wd_outing_kg = bool(ctx.get("is_weekday_outing", False))
    _note_egg_done_next_wk = (
        _kg_precomp_base["note_egg_done"]
        if _is_wd_outing_kg == _kg_precomp_base["is_wd_outing"]
        else (not has_next_week_note_egg_window(state, week_no, is_weekday_outing=_is_wd_outing_kg))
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
    sat_allow_shop = get_passive_sat_allowance(state, strategy=strategy)
    arch_key_shop, _, _ = fast_strategy_archetype(strategy)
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
        meta = get_store_item_meta(iid, state)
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
        base_ppa_pct, eff66_pct = (0, 0)
        if is_bliz_shop and meta.get("uses_store_ppa"):
            ppa_bucket = int(meta.get("ppa_bucket", 2) or 2)
            base_ppa_pct, eff66_pct = get_blizzard_store_ppa_parts(state, ppa_bucket)
        ppa_pct = base_ppa_pct + eff66_pct
        restock_pct = get_shelf_item_restock_effect_pct(int(iid), state)
        eff_ppa_tot = base_ppa_pct + eff66_pct + restock_pct
        eff_raw_per = (
            calc_blizzard_store_boosted(raw_per, base_ppa_pct, eff66_pct=eff66_pct, extra_pct=restock_pct)
            if eff_ppa_tot > 0
            else raw_per
        )
        eff_per_stat = (
            calc_blizzard_store_boosted(per_stat, base_ppa_pct, eff66_pct=eff66_pct, extra_pct=restock_pct)
            if eff_ppa_tot > 0
            else per_stat
        )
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
                        real_k = apply_blizzard_ppa(
                            per_stat, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                            eff66_pct=eff66_pct, extra_pct=restock_pct,
                        )
                    tot_ev += ev_k
                    tot_real += real_k
                    sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
            elif mode == "rec_2":
                for k in rec_stats:
                    ev_k, real_k = calc_stat_gain_ev(
                        k, eff_per_stat, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    if is_bliz_shop and eff_ppa_tot > 0:
                        real_k = apply_blizzard_ppa(
                            per_stat, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                            eff66_pct=eff66_pct, extra_pct=restock_pct,
                        )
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
                        real_k = apply_blizzard_ppa(
                            per_stat, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                            eff66_pct=eff66_pct, extra_pct=restock_pct,
                        )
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
                        real_k = apply_blizzard_ppa(
                            raw_per, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                            eff66_pct=eff66_pct, extra_pct=restock_pct,
                        )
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
                        real_k = apply_blizzard_ppa(
                            raw_per, base_ppa_pct, sim_p.get(k, 200), prop_cap=prop_max.get(k, 1600),
                            eff66_pct=eff66_pct, extra_pct=restock_pct,
                        )
                    ev_sum += ev_k / 6.0
                    real_sum += real_k / 6.0
                tot_ev += ev_sum
                tot_real += real_sum
            else:
                ev_k, real_k = calc_stat_gain_ev(
                    st_id, eff_raw_per, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                )
                if is_bliz_shop and eff_ppa_tot > 0:
                    real_k = apply_blizzard_ppa(
                        raw_per, base_ppa_pct, sim_p.get(st_id, 200), prop_cap=prop_max.get(st_id, 1600),
                        eff66_pct=eff66_pct, extra_pct=restock_pct,
                    )
                tot_ev += ev_k
                tot_real += real_k
                sim_p[st_id] = min(prop_max.get(st_id, 1600), sim_p.get(st_id, 200) + real_k)

        if arch_key_shop == "store":
            item_tier_s = classify_store_stat_tier(meta)
            tot_ev *= store_mult_by_tier[item_tier_s]

        ps_cap_delta = int(meta.get("ps_cap_delta", 0) or 0)
        cap_ev_delta, cap_penalty_ev = calc_shop_ps_cap_delta_adjustment(
            ps_cap_delta, cnt, state, strategy, rem_trains_now
        )
        tot_ev += cap_ev_delta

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

        if ps_cap_delta != 0:
            cap_tot = ps_cap_delta * max(1, cnt)
            tag += f"·上限{cap_tot:+d}"

        return {
            "ev": round(tot_ev, 1),
            "real_gain": tot_real,
            "raw_gain": raw_tot,
            "next_props": sim_p,
            "tag": tag,
            "ps_cap_penalty": round(cap_penalty_ev, 1),
        }

    exp_r_shop = infer_exp_round(state)
    _wk_day_shop = int(ctx.get("wk_day", state.get("weekend_day", 1)) or 1)
    _as_shop = state.get("active_states") or set()
    _sr_shop = state.get("state_rounds") or {}
    _free_spree_sat_last = (_wk_day_shop == 1) and (377 in _as_shop) and (int(_sr_shop.get(377, 1) or 1) <= 1)
    for it in store_items:
        iid, num, price = it["id"], it["num"], it["price"]
        meta = get_store_item_meta(iid, state)
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, state)
        # 0 金纯回体药（白神 0★ 特制饮料 30043..30049、名雪减至 0 金的常驻精力药等）严禁直接吞进
        # 与行动无关的 free_items（否则周末 DP 既看不到其回体收益，也无法为重打工/扭蛋/便当精准比价）；
        # 除周六龙宫寺买单末日外，统一交由 stamina_items / plan_shop_potions 按真实体力曲线裁决。
        pot_meta_free = get_stamina_potion_meta(iid, price, state)
        is_zero_gold_pure_stamina = bool(
            price == 0
            and pot_meta_free is not None
            and float(pot_meta_free.get("stat_delta", 0) or 0) == 0.0
        )
        if (
            (not is_zero_gold_pure_stamina or _free_spree_sat_last)
            and is_recommended_free_store_item(it, state)
            and not is_blizzard_deferred_free_gift(it, state)
        ):
            rec_free_qty = calc_recommended_free_store_qty(it, state)
            if rec_free_qty <= 0:
                continue
            name = (
                resolve_shirakami_store_item_name(iid, price, state, fallback_free="白神免费强力商品")
                if is_shira_sp
                else (meta["name"] if meta else f"免费道具#{iid}")
            )
            is_disc_zero_wk = bool(price == 0 and is_store_item_arashiyama_restockable(it, state))
            free_items.append({
                "id": iid,
                "name": name,
                "num": rec_free_qty,
                "price": 0,
                "is_shirakami": is_shira_free,
                "is_discounted_zero": is_disc_zero_wk,
            })
            continue

        # 白神(1045) 2★ 专属超强力商品 (30001..30099, 售价 <= 35 金)：STORE_ITEM_CATALOG 未收录，须显式放行作为 cat="special" 必买级
        # 但 2★ 纯回体饮料 (30063 超·白神特制饮料) 严禁进入 cat="special" 拿 95.0 EV 属性分，必须下落走 stamina_items
        if is_shira_sp and not is_shira_free and iid not in SHIRAKAMI_SUPER_DRINK_PS:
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

        if meta is None and (
            (is_shira_free and iid in SHIRAKAMI_SPECIAL_DRINK_PS)
            or (is_shira_sp and not is_shira_free and iid in SHIRAKAMI_SUPER_DRINK_PS)
        ):
            meta = get_stamina_potion_meta(iid, price, state)

        if meta:
            clean_desc = re.sub(r"\([^)]*金[^)]*\)", "", meta.get("desc", "")).strip()
            if meta["cat"] == "stamina":
                is_gamble = bool(meta.get("is_gamble", False))
                ps_gain, max_ps = get_store_potion_effective_ps(meta, state)
                # 雪原 W1 周末 (R06/R07) 商店跨周不刷新且 R08 暴风雪送建材升建筑：
                # 带 uses_store_ppa 的体力药（如 31200 牧场牛奶）不提前按低 PPA 计入 stat_ev 诱买，留待 R08/R09 更高 PPA 窗口；
                # 但仍保留其完整回体值，确保无其他药且低体刚需时可正常救急。
                defer_ppa_stam_w1 = bool(
                    is_bliz_shop
                    and bool(meta.get("uses_store_ppa"))
                    and (exp_r_shop in (6, 7))
                    and has_pending_blizzard_shop_ppa_growth(state)
                )
                stat_ev = 0.0 if defer_ppa_stam_w1 else estimate_potion_stat_ev(meta, state, strategy=strategy)
                if price <= 0 and stat_ev >= 0.0:
                    eff_gold_cost = 0.0
                else:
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
                    "uses_store_ppa": bool(meta.get("uses_store_ppa", False)),
                    "deferred_ppa_stamina": defer_ppa_stam_w1,
                    "is_restockable": is_store_item_arashiyama_restockable(it, state),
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
                        "is_restockable": is_store_item_arashiyama_restockable(it, state),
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
                        # R21 周日同趟清仓：order_items_for_arashiyama_restock 会先买可补货属性大件清满补货槽再点 Buff，
                        # 预算层面 Buff 与属性件连补的权衡也已在 plan_shop_investments 的 calc_arashiyama_bundle_restock_bonus 中建模，
                        # 此处严禁再前置硬扣岚山占槽损，避免双扣并误杀 R21 温泉 Buff。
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
            elif meta["cat"] == "gold":
                lot_res = eval_store_gold_lottery_buy(
                    it,
                    state,
                    strategy=strategy,
                    avail_gold=int(state.get("gold", 0) or 0),
                    is_final=is_final_single_weekend,
                )
                if lot_res and lot_res.get("recommend"):
                    lot_gross_ev = float(lot_res["gross_ev"])
                    lot_net_ev = float(lot_res["net_ev"])
                    lot_tag = str(lot_res["tag"])
                    value_items.append({
                        "id": iid,
                        "cat": "gold_arb",
                        "name": meta["name"],
                        "price": price,
                        "ev": lot_gross_ev,
                        "tag": lot_tag,
                        "prio": round(78.0 + lot_net_ev, 1),
                        "desc": clean_desc,
                    })
                    if next_week_trains > 0 or is_bliz_shop:
                        inv_candidates.append({
                            "id": iid,
                            "cat": "gold_arb",
                            "name": meta["name"],
                            "num": 1,
                            "price": price,
                            "unit_ev": lot_gross_ev,
                            "w_gain": 0,
                            "tag": lot_tag,
                            "is_restockable": is_store_item_arashiyama_restockable(it, state),
                        })
            elif meta["cat"] == "stat":
                st_id = int(meta.get("stat", 0) or 0)
                gain_v = int(meta.get("gain") or 0)
                eval_1 = eval_shop_stat_item(iid, 1, props)
                unit_ev = eval_1["ev"]
                if unit_ev > 0:
                    tie_st = calc_shop_stat_tie_score(iid, state, cur_props=props)
                    stat_shop_items.append({
                        "id": iid,
                        "name": meta["name"],
                        "num": num,
                        "price": price,
                        "stat": st_id,
                        "gain": gain_v,
                        "unit_ev": unit_ev,
                        "tie_score": tie_st,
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
                        and has_pending_blizzard_shop_ppa_growth(state)
                    )
                    if (next_week_trains > 0 or (is_bliz_shop and not is_final_single_weekend)) and unit_ev >= 4.0 and allow_weekend_stat_buy and not is_bliz_w1_defer_ppa_stat:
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
                                "tie_score": tie_st,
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
    arashi_prof_wk_sort = get_arashiyama_restock_profile(state)
    arashi_slot_active_sort = bool(arashi_prof_wk_sort.get("active") and int(arashi_prof_wk_sort.get("rem_total", 0)) > 0)
    stamina_items.sort(
        key=lambda x: (
            x.get("is_gamble", False),
            x["cost_per_ps"],
            x["price"],
            1 if (arashi_slot_active_sort and x.get("is_restockable")) else 0,
            -int(x.get("ps", 0) or 0),
        )
    )
    value_items.sort(key=lambda x: -x["prio"])
    stat_shop_items.sort(key=lambda x: (-(x["unit_ev"] / max(1, x["price"])), -float(x.get("tie_score", 0.0) or 0.0)))
    arashi_prof_wk = get_arashiyama_restock_profile(state)
    if arashi_prof_wk["active"] and arashi_prof_wk["rem_total"] > 0:
        wk_gold_now = max(0, int(state.get("gold", 0) or 0))
        def _arashi_inv_sort_key(x: dict) -> tuple:
            base_roi = (x["unit_ev"] - x["price"] * gold_keep_unit_ev) / max(1, x["price"])
            tie_x = float(x.get("tie_score", 0.0) or 0.0)
            if x.get("cat") in ("special", "stat", "bond") and x.get("is_restockable", False):
                cat_x = str(x.get("cat") or "")
                m_a = calc_arashiyama_item_chain_metrics(
                    int(x["id"]),
                    int(x["price"]),
                    float(x["unit_ev"]),
                    wk_gold_now,
                    gold_keep_unit_ev,
                    state,
                    profile=arashi_prof_wk,
                    is_restockable=True,
                    is_stat_like=(cat_x != "bond"),
                    strategy=strategy,
                    cur_props=props,
                    item_cat=cat_x,
                )
                return (
                    -(1 if m_a["is_stacking"] else 0),
                    -m_a["per_slot_net_ev"],
                    -(x["unit_ev"] - x["price"] * gold_keep_unit_ev),
                    -base_roi,
                    -tie_x,
                )
            return (0, 0.0, -(x["unit_ev"] - x["price"] * gold_keep_unit_ev), -base_roi, -tie_x)
        inv_candidates.sort(key=_arashi_inv_sort_key)
    else:
        inv_candidates.sort(
            key=lambda x: (
                -((x["unit_ev"] - x["price"] * gold_keep_unit_ev) / max(1, x["price"])),
                -float(x.get("tie_score", 0.0) or 0.0),
            )
        )

    def plan_final_shop_stats(avail_gold: int, init_props: dict = None) -> dict:
        """毕业前最后周末(R48, 仅周六1动)：在给定剩余金币预算 avail_gold 下，动态递推属性上限与1200折半求商店加属性道具的最优购买组合"""
        if not is_final_single_weekend or avail_gold <= 0 or not stat_shop_items:
            return {"str": "", "cost": 0, "ev": 0.0, "items": []}
        start_props = dict(init_props if init_props is not None else props)
        best_combo = (0.0, 0, -1.0, [], [])  # (ev, -cost, tie_sum, picked_list, items_list)

        def _dfs(
            idx: int,
            rem_g: int,
            cur_p: dict,
            acc_ev: float,
            spent_g: int,
            acc_tie: float,
            picked: list,
            picked_items: list,
        ):
            nonlocal best_combo
            if (acc_ev, -spent_g, round(acc_tie, 2)) > (best_combo[0], best_combo[1], best_combo[2]):
                best_combo = (acc_ev, -spent_g, round(acc_tie, 2), list(picked), list(picked_items))
            if idx >= len(stat_shop_items):
                return
            it = stat_shop_items[idx]
            # 0 件分支
            _dfs(idx + 1, rem_g, cur_p, acc_ev, spent_g, acc_tie, picked, picked_items)
            it_tie_unit = 0.0 if it.get("is_special") else calc_shop_stat_tie_score(it["id"], state, cur_props=cur_p)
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
                    _dfs(
                        idx + 1,
                        rem_g - cost_c,
                        res_c["next_props"],
                        round(acc_ev + ev_c, 1),
                        spent_g + cost_c,
                        acc_tie + float(ev_c) * it_tie_unit,
                        picked,
                        picked_items,
                    )
                    picked.pop()
                    picked_items.pop()

        _dfs(0, avail_gold, start_props, 0.0, 0, 0.0, [], [])
        return {
            "str": "+".join(best_combo[3]),
            "cost": -best_combo[1],
            "ev": round(best_combo[0], 1),
            "items": best_combo[4],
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
        meta_s = get_store_item_meta(iid_s, state) or {}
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
        spec_idx = [i for i, x in enumerate(cands) if x["cat"] in ("special", "gold_arb", "buff")]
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
            gain_v = (get_store_item_meta(it["id"], state) or {}).get("trammel_gain", 5)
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
        base_fac_lvs = dict(resolve_effective_focus_levels(state))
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
        cand_tie_w = [
            float(c.get("unit_ev", 0.0) or 0.0) * float(c.get("tie_score", 0.0) or 0.0)
            for c in cands
        ]

        def _pk_tie_score(pk_list: list[tuple[int, str]]) -> float:
            return sum(cand_tie_w[ci_t] for ci_t, _ in pk_list)

        def _is_better_ev_pk(ne: float, pk_new: list[tuple[int, str]], prev: Optional[tuple[float, list[tuple[int, str]]]]) -> bool:
            if prev is None:
                return True
            diff = ne - prev[0]
            if diff > 1e-6:
                return True
            if diff >= -1e-6:
                return _pk_tie_score(pk_new) > _pk_tie_score(prev[1])
            return False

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
                (get_store_item_meta(iid_g, state) or {}).get("mode", "single") != "single" for iid_g in group_order
            )
            if not has_multi_dim:
                # 全单维：按 stat_id 严格独立分解 + 1D 价格卷积（绝对 O(sum(dim_states) + D * C)）
                by_dim: dict[int, list[list[int]]] = {}
                for iid_g in group_order:
                    st_dim = int((get_store_item_meta(iid_g, state) or {}).get("stat", 0) or 0)
                    by_dim.setdefault(st_dim, []).append(groups_by_id[iid_g])
                for dim_groups in by_dim.values():
                    dim_tbl: dict[int, tuple[float, list[tuple[int, str]]]] = {0: (0.0, [])}

                    def _enum_dim(g_pos: int, cur_p: dict, acc_ev: float, cost: int, picked: list):
                        if g_pos >= len(dim_groups):
                            if cost > 0:
                                prev = dim_tbl.get(cost)
                                if _is_better_ev_pk(acc_ev, picked, prev):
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
                                pk_c = pk1 + pk2
                                prev = nxt_tbl.get(nc)
                                if _is_better_ev_pk(ne, pk_c, prev):
                                    nxt_tbl[nc] = (ne, pk_c)
                        stat_tbl = nxt_tbl
            else:
                # 含多维道具（如 1043 rand_1 / all_6 / rec_1 / rec_2）：按同 ID 分组精确枚举（全模式缓存 O(1) 命中）
                all_groups = [groups_by_id[iid_g] for iid_g in group_order]

                def _enum_stat_all(g_pos: int, cur_p: dict, acc_ev: float, cost: int, picked: list):
                    if g_pos >= len(all_groups):
                        if cost > 0:
                            prev = stat_tbl.get(cost)
                            if _is_better_ev_pk(acc_ev, picked, prev):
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
                pk_sp = pk1 + [(ci, sp_t)]
                prev = nxt_tbl.get(nc)
                if _is_better_ev_pk(ne, pk_sp, prev):
                    nxt_tbl[nc] = (ne, pk_sp)
            stat_tbl = nxt_tbl

        # 4) 合并 fac_tbl × stat_tbl -> non_bond_tbl（并预先做单调 Pareto 压缩加速下一层卷积）
        non_bond_raw: dict[int, tuple[float, list[tuple[int, str]]]] = {}
        for cf, (ef, pkf) in fac_tbl.items():
            for cs, (es, pks) in stat_tbl.items():
                nc = cf + cs
                ne = ef + es
                pk_nb = pkf + pks
                prev = non_bond_raw.get(nc)
                if _is_better_ev_pk(ne, pk_nb, prev):
                    non_bond_raw[nc] = (ne, pk_nb)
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
                    pk_all = pkb + pknb
                    if not pk_all:
                        continue
                    nc = cb + cnb
                    ne = eb + enb
                    mod_k = len(pk_all) % 3
                    tbl_m = bucket_by_mod[mod_k]
                    prev = tbl_m.get(nc)
                    if prev is None:
                        tbl_m[nc] = (ne, wb, pk_all)
                    else:
                        diff_e = ne - prev[0]
                        if diff_e > 1e-6 or (
                            diff_e >= -1e-6
                            and (wb > prev[1] or (wb == prev[1] and _pk_tie_score(pk_all) > _pk_tie_score(prev[2])))
                        ):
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
                    pk_all = pkb + pknb
                    if not pk_all:
                        continue
                    nc = cb + cnb
                    ne = eb + enb
                    prev = total_by_cost.get(nc)
                    if prev is None:
                        total_by_cost[nc] = (ne, wb, pk_all)
                    else:
                        diff_e = ne - prev[0]
                        if diff_e > 1e-6 or (
                            diff_e >= -1e-6
                            and (wb > prev[1] or (wb == prev[1] and _pk_tie_score(pk_all) > _pk_tie_score(prev[2])))
                        ):
                            total_by_cost[nc] = (ne, wb, pk_all)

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
        extra_buy_cnt: int = 0,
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
        extra_bc_i = max(0, int(extra_buy_cnt or 0))
        inv_ck = (int(avail_gold), int(extra_gold_after or 0), use_nb_inv, extra_bc_i)
        cached_inv = _inv_plan_cache.get(inv_ck)
        if cached_inv is not None:
            return cached_inv

        if not _pareto_inv_built:
            _build_pareto_inv_frontier()

        end_gold_base = max(0, int(avail_gold)) + max(0, int(extra_gold_after or 0))
        base_keep_ev = keep_gold_ev(end_gold_base, note_egg_bought=note_egg_bought)
        best_net_key = (0.0, 0)
        best_tie_inv: Optional[float] = None
        best_entry = None
        cands_ref_inv = _pareto_inv_cands
        free_buy_cnt_inv = sum(int(x.get("num", 1) or 1) for x in free_items)
        hinata_base_cnt_inv = int(state.get("normal_store_buy_cnt", 0) or 0) + free_buy_cnt_inv + extra_bc_i
        buy5_base_cnt = hinata_base_cnt_inv if is_bliz_shop else 99
        _arashi_bond_step_cache: dict = {}
        _arashi_step_cache_wk: dict = {}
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
                        strategy=strategy,
                        cur_props=props,
                        bond_step_cache=_arashi_bond_step_cache,
                        step_cache=_arashi_step_cache_wk,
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
            if net_exact >= min_net_req and net_exact > 0.0:
                cur_net_pair = (net_exact, -spent_g)
                if cur_net_pair > best_net_key:
                    best_net_key = cur_net_pair
                    best_tie_inv = None
                    best_entry = (spent_g, eff_acc_ev, net_exact, acc_w, picked_list)
                elif cur_net_pair == best_net_key and best_entry is not None:
                    if best_tie_inv is None:
                        best_tie_inv = sum(
                            float(cands_ref_inv[p_idx].get("unit_ev", 0.0) or 0.0)
                            * float(cands_ref_inv[p_idx].get("tie_score", 0.0) or 0.0)
                            for p_idx, _ in best_entry[4]
                        )
                    cur_tie_inv = sum(
                        float(cands_ref_inv[p_idx].get("unit_ev", 0.0) or 0.0)
                        * float(cands_ref_inv[p_idx].get("tie_score", 0.0) or 0.0)
                        for p_idx, _ in picked_list
                    )
                    if cur_tie_inv > best_tie_inv:
                        best_tie_inv = cur_tie_inv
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

        arashi_prof_pot = get_arashiyama_restock_profile(state)
        arashi_slot_active_pot = bool(arashi_prof_pot.get("active") and int(arashi_prof_pot.get("rem_total", 0)) > 0)
        is_bliz_w1_defer_slot = bool(
            is_bliz_shop
            and (exp_r_shop in (6, 7))
            and has_pending_blizzard_shop_ppa_growth(state)
            and arashi_slot_active_pot
        )
        w1_dppa_pot = calc_blizzard_cycle_expected_dppa(state) if is_bliz_w1_defer_slot else None
        _w1_slot_opp_cache: dict[tuple, float] = {}
        shelf_by_id_pot = {
            int(sit.get("id", 0) or 0): sit
            for sit in store_items
            if isinstance(sit, dict) and int(sit.get("id", 0) or 0) > 0
        }
        # 含本回合动作即将到账的 extra_gold_after（如重/轻打工工资），保证「动作前买药」与「动作后下周一买药」
        # 对 W1 周期总预算的岚山槽位机会成本口径完全对称，避免预买分支少算预算而误杀延后分支
        w1_budget_adj = float(
            int(avail_gold) + max(0, int(extra_gold_after or 0)) - int(state.get("gold", 0) or 0)
        )

        avail_pots = []
        for st_it in stamina_items:
            is_gamb = bool(st_it.get("is_gamble", False))
            if is_gamb and not allow_gamble:
                continue
            rem_cnt = int(st_it["num"]) - int((exclude_item_counts or {}).get(st_it["id"], 0))
            if rem_cnt <= 0 or int(st_it["price"]) > avail_gold:
                continue
            # 0 金纯回体药（含白神特制饮料与名雪 0 金精力饮料）：始终纳入周末 DP 药池估值（W1 跨周一保留同样提供下周免费蓄水，
            # 是否在 W1 周日当场下单还是留到下周一由周日落地分支按是否前置刚需分别决定），仅缺体 < 8 时过滤防微缺口浪费。
            if int(st_it["price"]) == 0 and float(st_it.get("stat_ev", 0.0) or 0.0) == 0.0:
                if (cap - start_p) < 8:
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

        # 精确小背包 DFS：最大化全局目标 (ΔV_ps + stat_ev + KeepGold(rem_gold_end) - KeepGold(init_gold_end) - W1延后槽位机会成本)
        # 商店药水通常 1~5 种、总库存极小，自然兼顾稳定药与 50% 赌狗药两点分布卷积，彻底消除顺序贪心次优
        best_key = (0.0, 0, 0, 0, 0)  # (net_obj, -gamble_cnt, -cost_g, -restock_cnt, -total_cnt)
        best_state = (base_dist, base_v, 0.0, 0, [])  # (dist, v_val, stat_ev_after_slot, cost_g, picks[(st_it, take_n)])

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
                1
                if (
                    arashi_slot_active_pot
                    and bool(st_it.get("is_restockable", False))
                    and can_item_consume_arashiyama_slot(
                        shelf_by_id_pot.get(int(st_it["id"]), {"id": st_it["id"], "price": st_it["price"], "num": rem_cnt}),
                        state,
                        profile=arashi_prof_pot,
                    )
                )
                else 0,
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
            restock_cnt: int,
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
                    w1_slot_opp = 0.0
                    if is_bliz_w1_defer_slot and restock_cnt > 0:
                        occ_key = tuple(
                            (int(st_p["id"]), int(tk_p), int(st_p["price"]))
                            for st_p, tk_p in picks
                        )
                        w1_slot_opp = _w1_slot_opp_cache.get(occ_key)
                        if w1_slot_opp is None:
                            occ_items_w1 = [
                                {"id": int(st_p["id"]), "qty": int(tk_p), "price": int(st_p["price"])}
                                for st_p, tk_p in picks
                            ]
                            w1_slot_opp = calc_arashiyama_slot_opp_cost(
                                state,
                                store_items,
                                occ_items_w1,
                                strategy=strategy,
                                expected_dppa=w1_dppa_pot,
                                extra_budget_adj=w1_budget_adj,
                            )
                            _w1_slot_opp_cache[occ_key] = w1_slot_opp
                    eff_stat_acc = stat_acc + hinata_pot_ev - w1_slot_opp
                    net_obj = round((v_now - base_v) + eff_stat_acc - gold_opp, 2)
                    cand_key = (net_obj, -gamble_cnt, -cost_acc, -restock_cnt, -tot_cnt)
                    if net_obj > 0.5 and cand_key > best_key:
                        best_key = cand_key
                        best_state = (cur_dist, v_now, eff_stat_acc, cost_acc, list(picks))
                return

            st_it, rem_cnt, price_i, is_gamb, step_max_p, step_exp_p, step_stat_ev, step_rst_pen = avail_pots_spec[idx]

            # 0 瓶分支
            _dfs_pot(idx + 1, rem_g, cur_dist, stat_acc, cost_acc, gamble_cnt, restock_cnt, tot_cnt, picks)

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
                    restock_cnt + k * step_rst_pen,
                    tot_cnt + k,
                    picks,
                )
                picks.pop()

        _dfs_pot(0, avail_gold, base_dist, 0.0, 0, 0, 0, 0, [])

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
                "price": int(st_it["price"]),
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

    def plan_shop_inv_and_pot(
        cur_ps: int,
        avail_gold: int,
        *,
        base_w_gain: int = 0,
        cap_override: Optional[int] = None,
        post_ps_delta: int = 0,
        allow_gamble: bool = True,
        regen_ps_bonus: int = 0,
        extra_gold_after: int = 0,
        exclude_item_counts: Optional[dict[int, int]] = None,
        note_egg_bought: Optional[bool] = None,
        inv_already_bought: bool = False,
        pot_already_bought: bool = False,
        min_end_ps_floor: Optional[int] = None,
        min_pre_ps_floor: Optional[int] = None,
        extra_ev_fn=None,
    ) -> tuple[dict, dict, str]:
        """
        周末商店「先投资 inv → 再买药 pot」(顺序 A) 与「先买药 pot → 再投资 inv」(顺序 B) 双序评估：
        - 杜绝低现金残局下先买属性货抢走预算、饿死救命精力药（如 34 金下 31011 抢走 30 金导致买不起 31073 苦味饮料进而放弃重打工）；
        - 仅在 stamina_items 非空且顺序 A 的投资支出确实挤压了货架上某件可用精力药的预算时才触发顺序 B，常规富余场景零额外开销；
        - 顺序 B 自动顺延 pot_b 件数到 buy_cnt（同步推进日向 3 件返现与雪原买 5 赠礼），若有确定到账返现金币同步纳入 inv_b 可用现钱。
        """
        cap_eff = max(ps_cap, int(cap_override or ps_cap))
        start_p = max(0, min(cap_eff, int(cur_ps)))
        post_d = int(post_ps_delta or 0)
        regen_b = max(0, int(regen_ps_bonus or 0))
        start_fin_p = max(0, min(cap_eff, start_p + post_d))
        empty_inv = {"str": "", "cost": 0, "ev": 0.0, "net_ev": 0.0, "w_gain": 0, "items": []}
        empty_pot = {
            "str": "",
            "ps_gain": 0,
            "final_ps": start_fin_p,
            "cost": 0,
            "ev": 0.0,
            "ps_dist": {start_p: 1.0},
            "items": [],
        }

        inv_a = (
            empty_inv
            if inv_already_bought
            else plan_shop_investments(
                avail_gold,
                extra_gold_after=extra_gold_after,
                note_egg_bought=note_egg_bought,
            )
        )
        w_a = int(base_w_gain or 0) + int(inv_a["w_gain"])
        pot_a = (
            empty_pot
            if pot_already_bought
            else plan_shop_potions(
                start_p,
                avail_gold - inv_a["cost"],
                extra_w_gain=w_a,
                cap_override=cap_eff,
                post_ps_delta=post_d,
                allow_gamble=allow_gamble,
                regen_ps_bonus=regen_b,
                extra_gold_after=extra_gold_after,
                exclude_item_counts=exclude_item_counts,
                note_egg_bought=note_egg_bought,
            )
        )

        # 快速剪枝：仅当双方均未预购、有精力药可买、体力未满、且 inv_a 支出挤压了至少一件可用精力药预算时才评顺序 B
        if (
            inv_already_bought
            or pot_already_bought
            or inv_a["cost"] <= 0
            or not stamina_items
            or next_week_trains <= 0
            or start_p >= cap_eff
        ):
            return inv_a, pot_a, "inv_first"

        rem_after_a = int(avail_gold) - int(inv_a["cost"]) - int(pot_a["cost"])
        has_squeezed_pot = False
        for st_it in stamina_items:
            if bool(st_it.get("is_gamble", False)) and not allow_gamble:
                continue
            rem_cnt = int(st_it["num"]) - int((exclude_item_counts or {}).get(st_it["id"], 0))
            p_st = int(st_it["price"])
            if rem_cnt > 0 and 0 < p_st <= avail_gold and rem_after_a < p_st:
                has_squeezed_pot = True
                break
        if not has_squeezed_pot:
            return inv_a, pot_a, "inv_first"

        pot_b = plan_shop_potions(
            start_p,
            avail_gold,
            extra_w_gain=int(base_w_gain or 0),
            cap_override=cap_eff,
            post_ps_delta=post_d,
            allow_gamble=allow_gamble,
            regen_ps_bonus=regen_b,
            extra_gold_after=extra_gold_after,
            exclude_item_counts=exclude_item_counts,
            note_egg_bought=note_egg_bought,
        )
        if (
            int(pot_b["cost"]) == int(pot_a["cost"])
            and int(pot_b["ps_gain"]) == int(pot_a["ps_gain"])
            and float(pot_b["ev"]) == float(pot_a["ev"])
        ):
            return inv_a, pot_a, "inv_first"

        pot_b_cnt = sum(int(x.get("count", 1) or 1) for x in pot_b["items"])
        free_buy_cnt_loc = sum(int(x.get("num", 1) or 1) for x in free_items)
        base_buy_cnt_loc = int(state.get("normal_store_buy_cnt", 0) or 0) + free_buy_cnt_loc
        imm_h_pot_b, _ = calc_hinata_buy3_rebate(state, cur_buy_cnt=base_buy_cnt_loc, step_buys=pot_b_cnt)
        rem_gold_for_inv_b = max(0, int(avail_gold) - int(pot_b["cost"]) + int(imm_h_pot_b))
        inv_b = plan_shop_investments(
            rem_gold_for_inv_b,
            extra_gold_after=extra_gold_after,
            note_egg_bought=note_egg_bought,
            extra_buy_cnt=pot_b_cnt,
        )

        end_ps_a = min(cap_eff, int(pot_a["final_ps"]) + regen_b)
        end_ps_b = min(cap_eff, int(pot_b["final_ps"]) + regen_b)
        pre_ps_a = min(cap_eff, start_p + int(pot_a["ps_gain"]))
        pre_ps_b = min(cap_eff, start_p + int(pot_b["ps_gain"]))
        ok_a = (min_pre_ps_floor is None or pre_ps_a >= min_pre_ps_floor) and (
            min_end_ps_floor is None or end_ps_a >= min_end_ps_floor
        )
        ok_b = (min_pre_ps_floor is None or pre_ps_b >= min_pre_ps_floor) and (
            min_end_ps_floor is None or end_ps_b >= min_end_ps_floor
        )
        left_a = max(0, int(avail_gold) - int(inv_a["cost"]) - int(pot_a["cost"]) + int(extra_gold_after or 0))
        left_b_raw = int(avail_gold) - int(inv_b["cost"]) - int(pot_b["cost"]) + int(extra_gold_after or 0)
        kg_a = keep_gold_ev(left_a, note_egg_bought=note_egg_bought, end_ps=end_ps_a)
        kg_b = keep_gold_ev(max(0, left_b_raw), note_egg_bought=note_egg_bought, end_ps=end_ps_b)
        if left_b_raw < 0 and imm_h_pot_b > 0:
            used_reb = min(int(imm_h_pot_b), -left_b_raw)
            kg_b -= (
                keep_gold_ev(used_reb, note_egg_bought=note_egg_bought, end_ps=end_ps_b)
                - keep_gold_ev(0, note_egg_bought=note_egg_bought, end_ps=end_ps_b)
            )
        ext_a = float(extra_ev_fn(inv_a, pot_a, end_ps_a) or 0.0) if callable(extra_ev_fn) else 0.0
        ext_b = float(extra_ev_fn(inv_b, pot_b, end_ps_b) or 0.0) if callable(extra_ev_fn) else 0.0
        score_a = float(inv_a["ev"]) + float(pot_a["ev"]) + ext_a + kg_a
        score_b = float(inv_b["ev"]) + float(pot_b["ev"]) + ext_b + kg_b

        if (ok_b and not ok_a) or (ok_b == ok_a and score_b > score_a + 0.05):
            return inv_b, pot_b, "pot_first"
        return inv_a, pot_a, "inv_first"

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
        "plan_shop_inv_and_pot": plan_shop_inv_and_pot,
    }
