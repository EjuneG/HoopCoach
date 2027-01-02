#!/usr/bin/env python3
"""
ev/weekday_shop.py — 平日商店急救药水/零失败/现金解锁、付费购物编排与 HUD 商店提示及角标提取（DAG L7）。
"""

from __future__ import annotations

import copy
import html
from typing import Optional

from coach_catalogs import BLIZZARD_STORE_FREE_GIFT_THRESHOLD, SHOP_BUFF_STATE_META
from edu_state_machine import get_ps_max, is_blizzard_chapter

from .primitives import (
    blizzard_camp_lv3_fri_heal,
    blizzard_is_final_train,
    blizzard_sat_rounds_for_state,
    blizzard_weekday_rounds_for_state,
    blizzard_work_friday_rounds_for_state,
    calc_blizzard_cycle_expected_dppa,
    clean_store_item_display_name,
    cmd_has_companion_npc,
    compact_potion_pair_short_name,
    count_training_days_in_window,
    get_blizzard_onsen_r25_ps_req,
    get_chapter_cfg_id,
    get_crit_ready_equipment_count,
    get_store_item_meta,
    get_store_potion_effective_ps,
    get_weekday_supply_vps_scale,
    has_blizzard_onsen_r25_full_team,
    has_doumeki_in_lineup,
    has_pending_blizzard_shop_ppa_growth,
    is_bliz_weekday_pre_refresh_eve,
    is_match_day_round,
    is_ryuguji_650_pre_refresh_eve,
    is_store_item_buyable,
)
from .strategy import (
    calc_lineup_ps_passive_turn_ev,
    fast_strategy_archetype,
    get_weekday_gold_reserve,
    resolve_turn_strategy,
)
from .facility import resolve_effective_focus_levels
from .stamina import (
    calc_stamina_potential,
    calc_stamina_potential_delta,
    calc_weekday_shop_potion_reserve,
    get_upcoming_schedule_context,
)
from .keep_gold import build_keep_gold_precomp, calc_keep_gold_ev, calc_weekday_store_stat_keep_gold_ev
from .shop_core import (
    calc_arashiyama_bundle_restock_bonus,
    calc_hinata_buy3_rebate,
    calc_recommended_free_store_qty,
    calc_shop_stat_item_ev,
    can_item_consume_arashiyama_slot,
    cap_upgradeable_stamina_buys_for_step,
    estimate_potion_stat_ev,
    find_best_stamina_potion,
    get_arashiyama_restock_profile,
    get_blizzard_deferred_cash_gift_pool,
    get_hinata_rebate_cap,
    get_shop_bond_gain_branches,
    get_stamina_potion_meta,
    gold_after_store_buy_with_hinata,
    has_shop_item_upgrade_chance,
    is_blizzard_deferred_free_gift,
    is_recommended_free_store_item,
    is_shirakami_special_store_item,
    is_store_item_arashiyama_restockable,
    is_upgradeable_stamina_store_item,
    pick_blizzard_cash_unlock_gifts,
    resolve_shirakami_store_item_name,
    stamina_item_upgrade_sort_key,
)
from .blizzard import calc_blizzard_buy5_marginal_ev
from .shop_advice import (
    calc_arashiyama_non_stat_slot_opp_ev,
    calc_arashiyama_slot_opp_cost,
    calc_blizzard_heavy_work_weekend_step_profile,
    calc_finals_weekday_buff_gold_opp,
    eval_arashiyama_midweek_early_drain,
    eval_equip_boost_shop_advice,
    eval_shop_bond_buy_advice,
    eval_shop_facility_buy_advice,
    eval_store_gold_lottery_buy,
    eval_teammate_emoji_shop_advice,
    eval_weekday_store_refresh_potion_buy,
    eval_weekday_store_stat_buy_advice,
    order_items_for_arashiyama_restock,
)


def eval_weekday_stamina_potion_advice(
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
    _kg_precomp_pot = build_keep_gold_precomp(state, strategy)
    ps_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    lineup_th = int(ps_passive_info.get("thresh", 0) or 0)
    passive_loss = float(ps_passive_info.get("turn_loss_ev", 0.0) or 0.0)
    is_bliz = is_blizzard_chapter(state)
    is_last_tr = (
        blizzard_is_final_train(state, exp_r, int(state.get("round", 1) or 1))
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
        is_non_fail_train_flip = (not rescue_info.get("is_fail_rescue")) and (not top_is_rest)
        # 高危低体救训 / 翻盘免休息保留 supply_vps_scale (如 0.68) 防止商店流平日缩放连坐压杀救命药；
        # 非高危非休息的纯训练翻盘比价必须与 zf_ev / baseline_ev 严格共用平日训练标尺，杜绝 0.68 vs 0.48 跨标尺凭空套利。
        eff_vps_scale = None if is_non_fail_train_flip else get_weekday_supply_vps_scale(strategy)
        fri_camp_heal_p = blizzard_camp_lv3_fri_heal(state, exp_r=exp_r) if is_bliz else 0
        dv_end = calc_stamina_potential_delta(
            min(ps_cap, ps_end_old + fri_camp_heal_p),
            min(ps_cap, ps_end_new + fri_camp_heal_p),
            state,
            strategy=strategy,
            vps_scale_override=eff_vps_scale,
        )
        price_p = int(pot.get("price", 0) or 0)
        pot_qty_p = max(1, int(pot.get("qty", 1) or 1))
        gold_opp_p = (
            calc_keep_gold_ev(gold, state, strategy=strategy, _precomp=_kg_precomp_pot)
            - calc_keep_gold_ev(
                gold_after_store_buy_with_hinata(gold, price_p, state, step_buys=pot_qty_p),
                state,
                strategy=strategy,
                _precomp=_kg_precomp_pot,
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
        r25_safe_ps_p = (
            get_blizzard_onsen_r25_ps_req(state)[1]
            if (is_bliz and exp_r == 24 and has_blizzard_onsen_r25_full_team(state))
            else 60
        )
        r25_risk_relieved = (
            float(item_x.get("r25_risk_ev", 0.0) or 0.0)
            if (ps_end_new + wk_next_heal) >= r25_safe_ps_p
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
            + r25_risk_relieved
            + passive_relieved
            + dv_end
            - baseline_ev
        )
        p_hit = 0.5 if is_gamble else 1.0
        net_val = (p_hit * max(0.0, delta_win) if is_gamble else delta_win) + stat_ev_p - gold_opp_p

        shop_refreshes_next = (exp_r == 9) or is_bliz_weekday_pre_refresh_eve(state, exp_r)
        is_early_ppa_pot = bool(
            is_bliz
            and not shop_refreshes_next
            and stat_ev_p > 0.0
            and bool(pot.get("uses_store_ppa"))
            and has_pending_blizzard_shop_ppa_growth(state)
        )

        if is_non_fail_train_flip:
            if not shop_refreshes_next:
                ps_top_end = min(ps_cap, max(0, ps + top_cmd_ps_delta))
                ps_top_tom = min(ps_cap, ps_top_end + gain)
                dv_tom = calc_stamina_potential_delta(
                    min(ps_cap, ps_top_end + fri_camp_heal_p),
                    min(ps_cap, ps_top_tom + fri_camp_heal_p),
                    state,
                    strategy=strategy,
                    vps_scale_override=eff_vps_scale,
                )
                top_sat_relieved = (
                    float((top_cmd or {}).get("sat_risk_ev", 0.0) or 0.0)
                    if (ps_top_tom + fri_camp_heal_p) >= 49
                    else 0.0
                )
                top_r25_relieved = (
                    float((top_cmd or {}).get("r25_risk_ev", 0.0) or 0.0)
                    if (ps_top_tom + wk_next_heal) >= r25_safe_ps_p
                    else 0.0
                )
                b2_top_delay = max(
                    0.0, p_hit * (dv_tom + top_sat_relieved + top_r25_relieved) + stat_ev_p - gold_opp_p
                )
                # 同步补齐「今日直接裸训目标训练 + 明日再买同款药」等价对照组：
                # 当 fail_rate==0 且裸训无周六低体/望月体力线惩罚时，今日先买药再训与今日裸训明日再买药终态等价
                # （若今日先喝药撞顶溢出反而更亏），自然抵消伪翻盘增益；若裸训有失败率、破被动或周六风险则如实保留真实救场收益。
                self_raw_ev = float(item_x.get("score", rescue_info["zf_ev"]))
                ps_self_tom = min(ps_cap, ps_end_old + gain)
                dv_self_tom = calc_stamina_potential_delta(
                    min(ps_cap, ps_end_old + fri_camp_heal_p),
                    min(ps_cap, ps_self_tom + fri_camp_heal_p),
                    state,
                    strategy=strategy,
                    vps_scale_override=eff_vps_scale,
                )
                self_r25_relieved = (
                    float(item_x.get("r25_risk_ev", 0.0) or 0.0)
                    if (ps_self_tom + wk_next_heal) >= r25_safe_ps_p
                    else 0.0
                )
                b2_self_total = self_raw_ev + max(
                    0.0, p_hit * (dv_self_tom + self_r25_relieved) + stat_ev_p - gold_opp_p
                )
                b2_self_delay = max(0.0, b2_self_total - baseline_ev)
                b2_extra = max(b2_top_delay, b2_self_delay)
                net_val -= b2_extra
                if is_early_ppa_pot:
                    net_val -= stat_ev_p * 0.15
        elif is_early_ppa_pot:
            # 非刷店前夜且雪原餐车/建筑未满级：带 uses_store_ppa 的付费体力药（如 31200 牧场牛奶）
            # 留到刷店前一样买得到且 PPA 更高，严禁把明天照样能拿的净属性套利当成本日独享收益去压过 0 金不占槽白神特制饮料。
            deferred_stat_arb = max(0.0, stat_ev_p - gold_opp_p)
            net_val -= (deferred_stat_arb + stat_ev_p * 0.15)

        return round(net_val, 1)

    arashi_prof_pot = get_arashiyama_restock_profile(state)
    arashi_slot_active_pot = bool(arashi_prof_pot.get("active") and int(arashi_prof_pot.get("rem_total", 0)) > 0)
    arashi_dppa_pot = calc_blizzard_cycle_expected_dppa(state) if arashi_slot_active_pot else None
    _arashi_slot_opp_cache: dict[tuple, float] = {}
    _arashi_early_drain_cache: dict[tuple, dict] = {}

    def _eval_arashi_three_way(cand: dict, raw_net_ev: float) -> tuple[float, float, bool, list[int], float]:
        """
        1041 岚山三选一账本（以方案 C「不买药走基线=0」为基准）：
        - 方案 A（直接买药吞槽）：raw_net_ev - SlotOppCost
        - 方案 B（周中先清满补货槽至 0 再买药）：raw_net_ev - EarlyClearCost（需净省 >= 2.0 EV 防抖）
        未带 1041 / rem_total<=0 / 不占槽 / 满补件严格返回 (raw_net_ev, 0.0, False, [], raw_net_ev) 零漂移。
        """
        if not arashi_slot_active_pot or not bool(cand.get("occupies_arashiyama_slot", False)):
            r_ev = round(float(raw_net_ev), 1)
            return r_ev, 0.0, False, [], r_ev
        occ_items = cand.get("bundle_items") or [{
            "id": int(cand.get("id", 0) or 0),
            "qty": max(1, int(cand.get("qty", 1) or 1)),
            "price": max(0, int(cand.get("price", 0) or 0)),
        }]
        occ_key = tuple(sorted(
            (int(bi.get("id", 0) or 0), max(1, int(bi.get("qty", 1) or 1)), max(0, int(bi.get("price", 0) or 0)))
            for bi in occ_items
        ))
        slot_opp = _arashi_slot_opp_cache.get(occ_key)
        if slot_opp is None:
            slot_opp = calc_arashiyama_slot_opp_cost(
                state,
                store_items,
                occ_items,
                strategy=strategy,
                expected_dppa=arashi_dppa_pot,
            )
            _arashi_slot_opp_cache[occ_key] = slot_opp
        if slot_opp <= 0.0:
            r_ev = round(float(raw_net_ev), 1)
            return r_ev, 0.0, False, [], r_ev

        opt_a_ev = float(raw_net_ev) - float(slot_opp)
        pot_p = max(0, int(cand.get("price", 0) or 0))
        excl_ids = frozenset(int(bi.get("id", 0) or 0) for bi in occ_items if int(bi.get("id", 0) or 0) > 0)
        drain_key = (pot_p, excl_ids)
        drain_res = _arashi_early_drain_cache.get(drain_key)
        if drain_res is None:
            drain_res = eval_arashiyama_midweek_early_drain(
                state,
                store_items,
                pot_p,
                strategy=strategy,
                scored_cmds=scored_cmds,
                expected_dppa=arashi_dppa_pot,
                exclude_item_ids=set(excl_ids),
            )
            _arashi_early_drain_cache[drain_key] = drain_res
        if drain_res.get("feasible"):
            clear_cost = float(drain_res.get("early_clear_cost", 0.0) or 0.0)
            opt_b_ev = float(raw_net_ev) - clear_cost
            if opt_b_ev >= opt_a_ev + 2.0:
                return round(opt_b_ev, 1), round(clear_cost, 1), True, list(drain_res.get("drain_item_ids") or []), round(opt_a_ev, 1)
        return round(opt_a_ev, 1), round(float(slot_opp), 1), False, [], round(opt_a_ev, 1)

    has_free_stamina_pot = any(
        int(it.get("price", 0) or 0) == 0 and bool(get_stamina_potion_meta(int(it.get("id", 0) or 0), 0, state))
        for it in store_items
        if is_store_item_buyable(it)
    )

    def _build_potion_candidates(
        budget: int,
        target_ps: int,
        *,
        allow_gamble: bool,
        allow_multi: bool = True,
    ) -> list[dict]:
        """构建单瓶及稳定药多瓶/双瓶组合候选（含雪原 effect_type=66 回体加成与白神 0 金特制饮料，赌狗药永不拼单）。"""
        if budget < 0:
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
            meta = get_stamina_potion_meta(iid, price, state)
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
            occ_slot = bool(arashi_slot_active_pot and can_item_consume_arashiyama_slot(it, state, profile=arashi_prof_pot))
            uses_ppa_u = bool(meta.get("uses_store_ppa", False))
            unit_rec = {
                "id": iid,
                "name": nm,
                "stock": stock,
                "price": price,
                "ps": ps_u,
                "max_ps": max_ps_u,
                "stat_ev": stat_ev_u,
                "is_gamble": is_gamble,
                "uses_store_ppa": uses_ppa_u,
                "occupies_arashiyama_slot": occ_slot,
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
                "uses_store_ppa": u["uses_store_ppa"],
                "occupies_arashiyama_slot": u["occupies_arashiyama_slot"],
                "arashi_slot_count": 1 if u["occupies_arashiyama_slot"] else 0,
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
                        "uses_store_ppa": u["uses_store_ppa"],
                        "occupies_arashiyama_slot": u["occupies_arashiyama_slot"],
                        "arashi_slot_count": q if u["occupies_arashiyama_slot"] else 0,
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
                    s_nm = compact_potion_pair_short_name(u1["name"], u2["name"])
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
                        "uses_store_ppa": bool(u1["uses_store_ppa"] or u2["uses_store_ppa"]),
                        "occupies_arashiyama_slot": bool(u1["occupies_arashiyama_slot"] or u2["occupies_arashiyama_slot"]),
                        "arashi_slot_count": (1 if u1["occupies_arashiyama_slot"] else 0) + (1 if u2["occupies_arashiyama_slot"] else 0),
                        "bundle_items": [
                            {"id": u1["id"], "name": u1["name"], "qty": 1, "price": u1["price"]},
                            {"id": u2["id"], "name": u2["name"], "qty": 1, "price": u2["price"]},
                        ],
                    })

        scored_cands: list[dict] = []
        supply_vps_scale_cand = get_weekday_supply_vps_scale(strategy)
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
            best_rt_c = max(valid_rt, key=lambda rt: _calc_potion_rescue_net_gain(c, rt))
            raw_best_gain = _calc_potion_rescue_net_gain(c, best_rt_c)
            eff_gain, eff_slot_cost, use_early_clear, drain_ids, opt_a_ev = _eval_arashi_three_way(c, raw_best_gain)
            req = min_gamble_gain if c.get("is_gamble") else min_stable_gain
            if eff_gain < req:
                continue
            c_eval = dict(c)
            c_eval["raw_rescue_net_ev"] = round(float(raw_best_gain), 1)
            c_eval["_rescue_train_info"] = best_rt_c
            c_eval["arashi_slot_cost"] = eff_slot_cost
            c_eval["arashi_early_clear"] = use_early_clear
            c_eval["arashi_drain_ids"] = drain_ids
            c_eval["arashi_opt_a_passes"] = bool(opt_a_ev >= req)
            if c_eval.get("is_gamble"):
                passing_gamble.append((eff_gain, c_eval))
            elif int(c_eval.get("qty", 1) or 1) <= 1:
                passing_single_stable.append((eff_gain, c_eval))
            else:
                passing_multi_stable.append((eff_gain, c_eval))

        def _rank_key(pair: tuple[float, dict]):
            g_val, cand = pair
            # 当货架暂无竞品属性书或松弛槽导致真实槽损=0 时，仅在同池排序保留轻量占槽偏置（绝不扣准入门槛），
            # 防止折 0 金占槽小药凭凹函数微小噪声反超完全不占槽的 0 金白神特制饮料。
            tie_slot_pen = 0.0
            if (
                arashi_slot_active_pot
                and bool(cand.get("occupies_arashiyama_slot", False))
                and float(cand.get("arashi_slot_cost", 0.0) or 0.0) <= 0.0
            ):
                tie_slot_pen = 2.0 * max(1, int(cand.get("arashi_slot_count", 1) or 1))
            return (
                -(g_val - tie_slot_pen),
                0 if float(cand.get("stat_ev", 0.0) or 0.0) >= 0.0 else 1,
                int(cand.get("price", 0) or 0),
                1 if bool(cand.get("occupies_arashiyama_slot", False)) else 0,
                float(cand.get("unit_cost", 999.0) or 999.0),
            )

        best_s = min(passing_single_stable, key=_rank_key) if passing_single_stable else None
        best_m = min(passing_multi_stable, key=_rank_key) if passing_multi_stable else None
        chosen_pair = None
        if best_s is not None and best_m is not None:
            multi_burns_arashi_slot = bool(
                best_m[1].get("occupies_arashiyama_slot") and not best_s[1].get("occupies_arashiyama_slot")
            )
            if allow_multi_upgrade and not multi_burns_arashi_slot and (best_m[0] >= best_s[0] + multi_upgrade_margin):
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

    # 1. 望月 / 克拉丽丝被动门槛前置买药：严守底仓 + 必须真能达标（支持同款多瓶/双瓶稳药跨线）+ 首选休息时仅能翻盘才买（0 金药零成本不受底仓阻塞）
    if lineup_th > 0 and not is_last_tr and ps < lineup_th and (spendable_gold > 0 or has_free_stamina_pot):
        passive_cands = _build_potion_candidates(spendable_gold, lineup_th, allow_gamble=True, allow_multi=True)

        def _score_passive_cand(c_p: dict) -> tuple[float, float, bool, list[int], float]:
            g_opp_p = (
                calc_keep_gold_ev(gold, state, strategy=strategy, _precomp=_kg_precomp_pot)
                - calc_keep_gold_ev(
                    gold_after_store_buy_with_hinata(
                        gold, int(c_p["price"]), state, step_buys=max(1, int(c_p.get("qty", 1) or 1))
                    ),
                    state,
                    strategy=strategy,
                    _precomp=_kg_precomp_pot,
                )
            )
            raw_ev_p = float(c_p["marg_ev"]) + passive_loss - g_opp_p
            if best_rescue_train and _pot_rescues_train(c_p, best_rescue_train):
                raw_ev_p = max(raw_ev_p, _calc_potion_rescue_net_gain(c_p, best_rescue_train))
            return _eval_arashi_three_way(c_p, raw_ev_p)

        reaching_single_stable = []
        for c in passive_cands:
            if c["is_gamble"] or c["qty"] != 1 or min(ps_cap, ps + int(c["ps"])) < lineup_th:
                continue
            eff_p, sc_p, ec_p, dids_p, opt_a_p = _score_passive_cand(c)
            if sc_p > 0.0 and eff_p <= 0.0:
                continue
            c_e = dict(c)
            c_e["passive_eff_ev"] = eff_p
            c_e["arashi_slot_cost"] = sc_p
            c_e["arashi_early_clear"] = ec_p
            c_e["arashi_drain_ids"] = dids_p
            c_e["arashi_opt_a_passes"] = bool(sc_p <= 0.0 or opt_a_p > 0.0)
            reaching_single_stable.append(c_e)
        pot = None
        if reaching_single_stable:
            reaching_single_stable.sort(
                key=lambda x: (
                    not x["clean_reach"],
                    not x["reaches_target"],
                    1 if (arashi_slot_active_pot and float(x.get("arashi_slot_cost", 0.0) or 0.0) > 0.0 and not x.get("arashi_early_clear")) else 0,
                    -float(x["passive_eff_ev"]) if arashi_slot_active_pot else 0.0,
                    x["unit_cost"],
                    1 if bool(x.get("occupies_arashiyama_slot", False)) else 0,
                    -x["marg_ev"],
                    x["price"],
                )
            )
            pot = reaching_single_stable[0]
        else:
            reaching_multi_stable = []
            for c in passive_cands:
                if c["is_gamble"] or c["qty"] <= 1:
                    continue
                if min(ps_cap, ps + int(c["ps"])) < lineup_th:
                    continue
                eff_p, sc_p, ec_p, dids_p, opt_a_p = _score_passive_cand(c)
                if eff_p > 0.0:
                    c_e = dict(c)
                    c_e["passive_eff_ev"] = eff_p
                    c_e["arashi_slot_cost"] = sc_p
                    c_e["arashi_early_clear"] = ec_p
                    c_e["arashi_drain_ids"] = dids_p
                    c_e["arashi_opt_a_passes"] = bool(opt_a_p > 0.0)
                    reaching_multi_stable.append(c_e)
            if reaching_multi_stable:
                reaching_multi_stable.sort(
                    key=lambda x: (
                        not x["clean_reach"],
                        -float(x["passive_eff_ev"]) if arashi_slot_active_pot else 0.0,
                        x["price"],
                        x["unit_cost"],
                        -x["marg_ev"],
                    )
                )
                pot = reaching_multi_stable[0]
        if pot is None and spendable_gold >= 20:
            reaching_gamble = []
            for c in passive_cands:
                if c["is_gamble"] and min(ps_cap, ps + int(c["max_ps"])) >= lineup_th:
                    eff_p, sc_p, ec_p, dids_p, opt_a_p = _score_passive_cand(c)
                    if sc_p > 0.0 and eff_p <= 0.0:
                        continue
                    c_e = dict(c)
                    c_e["passive_eff_ev"] = eff_p
                    c_e["arashi_slot_cost"] = sc_p
                    c_e["arashi_early_clear"] = ec_p
                    c_e["arashi_drain_ids"] = dids_p
                    c_e["arashi_opt_a_passes"] = bool(sc_p <= 0.0 or opt_a_p > 0.0)
                    reaching_gamble.append(c_e)
            if reaching_gamble:
                reaching_gamble.sort(
                    key=lambda x: (
                        -float(x["passive_eff_ev"]) if arashi_slot_active_pot else 0.0,
                        x["unit_cost"],
                        -x["marg_ev"],
                        x["price"],
                    )
                )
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
                pot_net_ev = float(pot["passive_eff_ev"])
                return {
                    "kind": "passive",
                    "pot": pot,
                    "net_ev": round(pot_net_ev, 1),
                    "breaks_reserve": False,
                    "gold_reserve": gold_reserve,
                    "reserve_reason": reserve_reason,
                    "ps_passive_info": ps_passive_info,
                    "arashi_slot_cost": float(pot.get("arashi_slot_cost", 0.0) or 0.0),
                    "arashi_early_clear": bool(pot.get("arashi_early_clear", False)),
                    "arashi_drain_ids": list(pot.get("arashi_drain_ids") or []),
                    "arashi_opt_a_passes": bool(pot.get("arashi_opt_a_passes", True)),
                }

    # 2. 常规低体/翻盘买药：优先守住底仓；无论首选是休息还是意识、无论失败率是否 >=8%，均评估稳药与 50% 赌药的真实期权净增量；极端超级大训才允许破底仓并警示
    #    身上已挂神之庇佑 (state_id=205) 时今日全训锁 0% 失败，禁止触发无条件低体兜底买药防失败（商店精力药/怪味饮料应留给周末或无敌期后再用）。
    active_states_pot = state.get("active_states") or set()
    has_zf_today_pot = 205 in active_states_pot
    low_ps_thresh = 50 if wk_next_heal >= 30 else 65
    top_cmd_fail = int((top_cmd.get("cmd") or {}).get("fail_rate", 0) or 0) if (top_cmd and not top_is_rest) else 0
    direct_low_pot = (not top_is_rest) and (not has_zf_today_pot) and (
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
        if spendable_gold > 0 or has_free_stamina_pot:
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
                    allow_gamble=(top_cmd_fail >= 8), state=state, strategy=strategy,
                )
                if cand_safe is not None:
                    cand_safe.setdefault("display_name", cand_safe["name"])
                    cand_safe.setdefault("short_name", cand_safe["name"])
                    cand_safe.setdefault("qty", 1)
                    cand_safe.setdefault(
                        "bundle_items",
                        [{"id": cand_safe["id"], "name": cand_safe["name"], "qty": 1, "price": cand_safe["price"]}],
                    )
                    shelf_safe = next(
                        (it for it in store_items if isinstance(it, dict) and int(it.get("id", 0) or 0) == int(cand_safe["id"])),
                        {"id": cand_safe["id"], "price": cand_safe["price"], "num": 1},
                    )
                    cand_safe["occupies_arashiyama_slot"] = bool(
                        arashi_slot_active_pot and can_item_consume_arashiyama_slot(shelf_safe, state, profile=arashi_prof_pot)
                    )
                    p_g_safe = (
                        calc_keep_gold_ev(gold, state, strategy=strategy, _precomp=_kg_precomp_pot)
                        - calc_keep_gold_ev(
                            gold_after_store_buy_with_hinata(gold, int(cand_safe["price"]), state, step_buys=1),
                            state,
                            strategy=strategy,
                            _precomp=_kg_precomp_pot,
                        )
                    )
                    marg_net_safe = float(cand_safe.get("marg_ev", 0.0) or 0.0) - p_g_safe
                    if cand_safe["occupies_arashiyama_slot"]:
                        if best_rescue_train is not None:
                            raw_safe_ev = _calc_potion_rescue_net_gain(cand_safe, best_rescue_train)
                        else:
                            raw_safe_ev = marg_net_safe
                        eff_safe, sc_safe, ec_safe, dids_safe, opt_a_safe = _eval_arashi_three_way(cand_safe, raw_safe_ev)
                        min_safe_req = 5.0 if is_bliz else 10.0
                        if (sc_safe <= 0.0 and (top_cmd_fail >= 8 or marg_net_safe > 0.0)) or eff_safe >= min_safe_req:
                            cand_safe["rescue_net_ev"] = eff_safe
                            cand_safe["arashi_slot_cost"] = sc_safe
                            cand_safe["arashi_early_clear"] = ec_safe
                            cand_safe["arashi_drain_ids"] = dids_safe
                            cand_safe["arashi_opt_a_passes"] = bool(sc_safe <= 0.0 or opt_a_safe >= min_safe_req)
                            best_pot = cand_safe
                    elif top_cmd_fail >= 8 or marg_net_safe > 0.0:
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
                    calc_keep_gold_ev(gold, state, strategy=strategy, _precomp=_kg_precomp_pot)
                    - calc_keep_gold_ev(
                        gold_after_store_buy_with_hinata(
                            gold, p_price_ls, state, step_buys=max(1, int(best_pot.get("qty", 1) or 1))
                        ),
                        state,
                        strategy=strategy,
                        _precomp=_kg_precomp_pot,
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
                "arashi_slot_cost": float(best_pot.get("arashi_slot_cost", 0.0) or 0.0),
                "arashi_early_clear": bool(best_pot.get("arashi_early_clear", False)),
                "arashi_drain_ids": list(best_pot.get("arashi_drain_ids") or []),
                "arashi_opt_a_passes": bool(best_pot.get("arashi_opt_a_passes", True)),
            }
    return None


def eval_weekday_zero_fail_advice(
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
    strategy = resolve_turn_strategy(strategy, state)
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
    fri_camp_heal_today = blizzard_camp_lv3_fri_heal(state, exp_r=exp_r) if is_bliz else 0
    has_dm = has_doumeki_in_lineup(state)
    gold_reserve, reserve_reason = get_weekday_gold_reserve(state, strategy=strategy)
    spendable_gold = max(0, gold - gold_reserve)
    ps_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    lineup_th = int(ps_passive_info.get("thresh", 0) or 0)
    passive_loss = float(ps_passive_info.get("turn_loss_ev", 0.0) or 0.0)

    arashi_prof_zf = get_arashiyama_restock_profile(state)
    arashi_slot_active_zf = bool(arashi_prof_zf.get("active") and int(arashi_prof_zf.get("rem_total", 0)) > 0)
    arashi_dppa_zf = calc_blizzard_cycle_expected_dppa(state) if arashi_slot_active_zf else None
    _kg_precomp_zf = build_keep_gold_precomp(state, strategy)

    shield_items: list[dict] = []
    for it in store_items:
        if not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        if price < 0 or price > gold:
            continue
        meta = get_store_item_meta(iid, state)
        if not meta or meta.get("cat") != "buff" or meta.get("subcat") != "zero_fail":
            continue
        occ_slot_zf = bool(arashi_slot_active_zf and can_item_consume_arashiyama_slot(it, state, profile=arashi_prof_zf))
        shield_items.append({
            "id": iid,
            "price": price,
            "days": max(1, int(meta.get("days", 2) or 2)),
            "name": str(meta.get("name") or f"神之庇佑#{iid}"),
            "occupies_arashiyama_slot": occ_slot_zf,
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
        bliz_cid = get_chapter_cfg_id(state)
        wd_set = set(blizzard_weekday_rounds_for_state(state))
        sat_set = set(blizzard_sat_rounds_for_state(state))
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
    vps_wd = float(((strategy or {}).get("weights") or {}).get("stamina_potential_scale_weekday", 1.0) or 1.0)
    bliz_work_prof_zf = (
        calc_blizzard_heavy_work_weekend_step_profile(state, strategy=strategy)
        if is_bliz
        else {"active": False}
    )
    eff_vps_wd = vps_wd if bliz_work_prof_zf.get("active") else 1.0
    bliz_fri_rounds_zf = blizzard_work_friday_rounds_for_state(state)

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
                    floor_save_ev = max(0, avg_cost - p_cur) * 1.35 * eff_vps_wd
                    cliff_opt_ev = (55 - p_cur) * 0.22 * eff_vps_wd
                    day_passive_drag = (
                        passive_loss * 0.75 if (lineup_th > 0 and p_cur < lineup_th) else 0.0
                    )
                    day_val = max(0.0, floor_save_ev + cliff_opt_ev - day_passive_drag)
                    if r_next == final_wd_r and (not has_dm or r_next == 40):
                        day_val = max(day_val, (55 - p_cur) * 0.65)
                    if bliz_work_prof_zf.get("active") and r_next in bliz_fri_rounds_zf:
                        _sat_phi_zf = bliz_work_prof_zf["sat_phi"]
                        _camp_fri_zf = int(bliz_work_prof_zf.get("camp_fri", 0) or 0)
                        _fri_rest_sat = min(ps_cap, p_cur + 75 + _camp_fri_zf)
                        _fri_train_sat = min(ps_cap, max(0, p_cur - avg_cost) + _camp_fri_zf)
                        _fri_work_drag = 0.35 * max(
                            0.0,
                            float(_sat_phi_zf(_fri_rest_sat)) - float(_sat_phi_zf(_fri_train_sat)),
                        )
                        day_val = max(0.0, day_val - _fri_work_drag)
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
            gold_opp = calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy)
        else:
            gold_opp = round(
                calc_keep_gold_ev(gold, state, strategy=strategy, _precomp=_kg_precomp_zf)
                - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy, _precomp=_kg_precomp_zf),
                1,
            )

        zf_slot_opp = 0.0
        zf_early_clear = False
        zf_drain_ids: list[int] = []
        zf_eff_slot_cost = 0.0
        if sh.get("occupies_arashiyama_slot"):
            zf_slot_opp = calc_arashiyama_slot_opp_cost(
                state,
                store_items,
                [{"id": sh["id"], "qty": 1, "price": price}],
                strategy=strategy,
                expected_dppa=arashi_dppa_zf,
            )
            zf_eff_slot_cost = zf_slot_opp
            if zf_slot_opp > 0.0:
                zf_drain = eval_arashiyama_midweek_early_drain(
                    state,
                    store_items,
                    price,
                    strategy=strategy,
                    scored_cmds=scored_cmds,
                    expected_dppa=arashi_dppa_zf,
                    exclude_item_ids={int(sh["id"])},
                )
                if zf_drain.get("feasible"):
                    clear_c_zf = float(zf_drain.get("early_clear_cost", 0.0) or 0.0)
                    if clear_c_zf + 2.0 <= zf_slot_opp:
                        zf_early_clear = True
                        zf_eff_slot_cost = clear_c_zf
                        zf_drain_ids = list(zf_drain.get("drain_item_ids") or [])

        for x in failing_trains:
            cmd_x = x.get("cmd") or {}
            fr = int(cmd_x.get("fail_rate", 0) or 0)
            ps_delta_x = int(cmd_x.get("ps", 0) or 0)
            ps_end_x = min(ps_cap, max(0, ps + ps_delta_x))
            zf_ev = round(float(x.get("raw_zero_fail_score", x["score"])), 1)
            today_delta = round(zf_ev - baseline_ev, 1)
            sat_risk_x = float(x.get("sat_risk_ev", 0.0) or 0.0)
            fut_ev, fut_cnt = _calc_future_shield_ev(days, ps_end_x, sat_risk_x)
            net_ev = round(today_delta + fut_ev - gold_opp - zf_eff_slot_cost, 1)
            opt_a_net_zf = round(today_delta + fut_ev - gold_opp - zf_slot_opp, 1)

            if breaks_res:
                if net_ev < 20.0 or today_delta < 45.0:
                    continue
                zf_opt_a_passes = bool(opt_a_net_zf >= 20.0 and today_delta >= 45.0)
            else:
                if net_ev < 6.0:
                    continue
                zf_opt_a_passes = bool(opt_a_net_zf >= 6.0)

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
                "arashi_slot_cost": round(zf_eff_slot_cost, 1),
                "arashi_early_clear": zf_early_clear,
                "arashi_drain_ids": zf_drain_ids,
                "arashi_opt_a_passes": zf_opt_a_passes,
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


def resolve_weekday_rescue_advice(
    state: dict,
    store_items: list,
    scored_cmds: Optional[list] = None,
    *,
    sched_ctx: Optional[dict] = None,
    strategy: Optional[dict] = None,
) -> tuple[Optional[dict], Optional[dict]]:
    """
    同台仲裁「买回体药救训」与「买神之庇佑救训」：
    1) 常规稳药 vs 神之庇佑：二者均以同一 baseline_ev 与动态留金机会成本净 EV 计分，且救场目标互斥，
       同回合最多只保留胜出的一条（稳药平局略占 +3 EV 续航偏好）。
    2) 50% 赌狗药（怪味饮料系列）+ 神之庇佑同时在架且赌空后仍够买神之庇佑兜底时，升级为两步动态期权精确对决：
       - 策略 S1（先赌后兜底）：先花少量金币赌怪味饮料，50% 赌中省下神之庇佑并提前获得体力抬升，50% 赌空立刻补买神之庇佑兜底；
       - 策略 S2（直接买无敌，留药到周末/后续）：今日直接买神之庇佑，若明日不刷店则保留怪味饮料到周末再赌。
       同标尺对比 S1 vs S2：S1 胜出时本帧只推怪味饮料（标明未中补庇佑）；S2 胜出时只推神之庇佑（买完挂 205 后怪味饮料留给周末）。
    """
    strategy = resolve_turn_strategy(strategy, state)
    if sched_ctx is None:
        sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    pot_adv = eval_weekday_stamina_potion_advice(
        state, store_items, scored_cmds=scored_cmds, sched_ctx=sched_ctx, strategy=strategy
    )
    zf_adv = eval_weekday_zero_fail_advice(
        state, store_items, scored_cmds=scored_cmds, sched_ctx=sched_ctx, strategy=strategy
    )
    if pot_adv is not None and zf_adv is not None:
        pot = pot_adv.get("pot") or {}
        is_gamble_pot = bool(pot.get("is_gamble"))
        if (
            is_gamble_pot
            and pot_adv.get("kind") != "passive"
            and pot.get("raw_rescue_net_ev") is not None
            and scored_cmds
        ):
            pot_id = int(pot.get("id", 0) or 0)
            pot_price = int(pot.get("price", 0) or 0)
            max_ps_g = int(pot.get("max_ps", 0) or 0)
            gold_now = int(state.get("gold", 0) or 0)
            gold_after_pot = gold_after_store_buy_with_hinata(gold_now, pot_price, state, step_buys=1)
            if gold_after_pot >= int(zf_adv.get("price", 0) or 0) and max_ps_g > 0:
                # 构造赌空后的真实货架与金币状态，精确评估「赌空立刻补买神之庇佑」兜底净 EV
                store_after_lose: list[dict] = []
                removed_one = False
                for sit in store_items:
                    if not isinstance(sit, dict):
                        continue
                    s_cp = dict(sit)
                    if (not removed_one) and int(s_cp.get("id", 0) or 0) == pot_id and int(s_cp.get("num", 0) or 0) > 0:
                        s_cp["num"] = max(0, int(s_cp.get("num", 1) or 1) - 1)
                        removed_one = True
                    store_after_lose.append(s_cp)
                st_after_lose = dict(state, gold=gold_after_pot, store_items=store_after_lose)
                zf_fb = eval_weekday_zero_fail_advice(
                    st_after_lose, store_after_lose, scored_cmds=scored_cmds, sched_ctx=sched_ctx, strategy=strategy
                )
                if zf_fb is not None:
                    ps_now = int(state.get("ps", 130) or 0)
                    ps_cap = get_ps_max(state)
                    exp_r = int(sched_ctx.get("exp_round", state.get("exp_round", 1)) or 1)
                    is_bliz = is_blizzard_chapter(state)
                    fri_camp_h = blizzard_camp_lv3_fri_heal(state, exp_r=exp_r) if is_bliz else 0
                    wk_next_h = int(sched_ctx.get("weekday_next_turn_heal", 0) or 0)
                    pot_gold_opp = (
                        calc_keep_gold_ev(gold_now, state, strategy=strategy)
                        - calc_keep_gold_ev(gold_after_pot, state, strategy=strategy)
                    )
                    pot_slot_cost = float(pot_adv.get("arashi_slot_cost", 0.0) or 0.0)
                    pot_stat_ev = float(pot.get("stat_ev", 0.0) or 0.0)

                    # 1) 策略 S1（先赌后兜底）：采用严格平日同标尺（不额外放大 supply_vps_scale）确保与 S2 苹果对苹果可比
                    rt_info = pot.get("_rescue_train_info")
                    baseline_ev_r = float(scored_cmds[0]["score"])
                    if isinstance(rt_info, dict):
                        ps_cost_r = int(rt_info.get("ps_cost", 0) or 0)
                        ps_end_old_r = max(0, ps_now - ps_cost_r)
                        ps_end_new_r = max(0, min(ps_cap, ps_now + max_ps_g) - ps_cost_r)
                        dv_end_fair = calc_stamina_potential_delta(
                            min(ps_cap, ps_end_old_r + fri_camp_h),
                            min(ps_cap, ps_end_new_r + fri_camp_h),
                            state,
                            is_weekend=False,
                            strategy=strategy,
                        )
                        item_r = rt_info.get("item") or {}
                        sat_rel_r = (
                            float(item_r.get("sat_risk_ev", 0.0) or 0.0)
                            if (ps_end_new_r + fri_camp_h) >= 49
                            else 0.0
                        )
                        r25_safe_r = (
                            get_blizzard_onsen_r25_ps_req(state)[1]
                            if (is_bliz and exp_r == 24 and has_blizzard_onsen_r25_full_team(state))
                            else 60
                        )
                        r25_rel_r = (
                            float(item_r.get("r25_risk_ev", 0.0) or 0.0)
                            if (ps_end_new_r + wk_next_h) >= r25_safe_r
                            else 0.0
                        )
                        delta_win_fair = (
                            float(rt_info["zf_ev"]) + sat_rel_r + r25_rel_r + dv_end_fair - baseline_ev_r
                        )
                    else:
                        delta_win_fair = max(0.0, 2.0 * (float(pot_adv["net_ev"]) + pot_gold_opp + pot_slot_cost - pot_stat_ev))
                    s1_ev = (
                        0.5 * max(0.0, delta_win_fair)
                        + 0.5 * float(zf_fb.get("net_ev", 0.0) or 0.0)
                        + pot_stat_ev
                        - pot_gold_opp
                        - pot_slot_cost
                    )

                    # 2) 策略 S2（直接买神之庇佑，若明日不刷店则留怪味饮料到周末/后续再赌）
                    shop_refreshes_next = (exp_r == 9) or is_bliz_weekday_pre_refresh_eve(state, exp_r)
                    deferred_pot_ev = 0.0
                    if (not shop_refreshes_next) and exp_r < 46:
                        avg_c_d = 26 if is_bliz else 24
                        # 估算买神之庇佑后练到周末前的预期余体
                        zf_t_idx = int(zf_adv.get("target_idx", 0) or 0)
                        zf_today_cost = avg_c_d
                        for sc_x in scored_cmds:
                            if int(sc_x.get("idx", 0) or 0) == zf_t_idx:
                                zf_today_cost = abs(min(0, int((sc_x.get("cmd") or {}).get("ps", -avg_c_d) or -avg_c_d)))
                                break
                        p_after_zf = max(0, ps_now - zf_today_cost) + wk_next_h + fri_camp_h
                        if exp_r <= 42:
                            day_of_wk = (exp_r - 1) % 7
                            rem_wd_after = max(0, 4 - day_of_wk)
                            for _ in range(rem_wd_after):
                                p_after_zf = max(0, p_after_zf - avg_c_d)
                            # 周五夜雪原营舍 Lv3+ 自动 +20 体
                            if is_bliz and rem_wd_after > 0:
                                fri_r_wk = exp_r + rem_wd_after
                                p_after_zf = min(ps_cap, p_after_zf + blizzard_camp_lv3_fri_heal(state, exp_r=fri_r_wk))
                            p_after_zf = min(ps_cap, max(0, p_after_zf))
                            dv_later = calc_stamina_potential_delta(
                                p_after_zf,
                                min(ps_cap, p_after_zf + max_ps_g),
                                state,
                                is_weekend=True,
                                strategy=strategy,
                            )
                        else:
                            p_after_zf = min(ps_cap, max(0, p_after_zf))
                            dv_later = calc_stamina_potential_delta(
                                p_after_zf,
                                min(ps_cap, p_after_zf + max_ps_g),
                                state,
                                is_weekend=False,
                                strategy=strategy,
                            )
                        deferred_pot_ev = max(0.0, 0.5 * dv_later + pot_stat_ev - pot_gold_opp)
                    s2_ev = float(zf_adv.get("net_ev", 0.0) or 0.0) + deferred_pot_ev

                    if s1_ev > s2_ev:
                        pot_adv = dict(pot_adv)
                        pot_adv["zf_fallback_id"] = int(zf_fb["id"])
                        pot_adv["zf_fallback_name"] = str(zf_fb["name"])
                        pot_adv["zf_fallback_price"] = int(zf_fb["price"])
                        pot_adv["seq_option_net_ev"] = round(s1_ev, 1)
                        pot_adv["deferred_pot_ev"] = round(deferred_pot_ev, 1)
                        zf_adv = None
                        return pot_adv, zf_adv
                    else:
                        pot_adv = None
                        return pot_adv, zf_adv

        pot_bias = -2.0 if is_gamble_pot else 3.0
        if float(zf_adv.get("net_ev", 0.0)) > float(pot_adv.get("net_ev", 0.0)) + pot_bias:
            pot_adv = None
        else:
            zf_adv = None
    return pot_adv, zf_adv


def plan_weekday_paid_shop_items(
    state: dict,
    store_items: list[dict],
    scored_cmds: Optional[list] = None,
    *,
    sched_ctx: Optional[dict] = None,
    strategy: Optional[dict] = None,
    eff_mates_now: float = 0.0,
    best_cmd: Optional[dict] = None,
    free_prior_qty: int = 0,
    _disable_early_drain: bool = False,
    return_details: bool = False,
):
    """评估当前现金 state['gold'] 下的平日付费商店推荐项（大乐透 / 买药 / 庇佑 / Buff / 器材 / 设施 / 属性货）。"""
    out: list[dict] = []
    details: Optional[dict] = (
        {
            "lotteries": [],
            "pot_adv": None,
            "ref_pot": None,
            "buffs": [],
            "bond": None,
            "facility": None,
            "stat_section": None,
        }
        if return_details
        else None
    )
    if sched_ctx is None:
        sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    exp_r = sched_ctx.get("exp_round", state.get("exp_round", 1))
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = int(state.get("gold", 0) or 0)
    active_states = state.get("active_states", set())
    best_cmd = best_cmd or {}

    # 2. 望月/克拉丽丝体力线前置买药 & 低体救训买药/赌药/神之庇佑同台互斥裁决 & R09 刷店前囤药
    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    pot_reserve, _ = calc_weekday_shop_potion_reserve(state, scored_cmds=scored_cmds)
    _kg_precomp_plan = build_keep_gold_precomp(state, strategy)
    spendable_gold = gold - gold_reserve
    non_pot_spendable = gold - gold_reserve - pot_reserve
    spent_planned = 0

    # 1.5 正期望大乐透（31047 / 1121）：先开奖拿钱再继续买后续好货；
    # 后续清单预算按保守最坏净支出 worst_loss = max(0, price - gold_min) 扣减，避免把后续高优大件误挤出清单
    for it_g in store_items:
        lot_x = eval_store_gold_lottery_buy(
            it_g, state, strategy=strategy, avail_gold=gold, pot_reserve=pot_reserve
        )
        if lot_x and lot_x.get("recommend"):
            spent_planned += int(lot_x["worst_loss"])
            if details is not None:
                details["lotteries"].append(lot_x)
            out.append({
                "id": int(lot_x["id"]),
                "kind": "gold_arb",
                "name": str(lot_x["name"]),
                "count": 1,
                "price": int(lot_x["price"]),
                "note": str(lot_x["tag"]),
                "is_gamble": False,
                "breaks_reserve": False,
            })

    pot_adv, zf_adv = resolve_weekday_rescue_advice(
        state, store_items, scored_cmds=scored_cmds, sched_ctx=sched_ctx, strategy=strategy
    )
    if _disable_early_drain:
        if pot_adv and pot_adv.get("arashi_early_clear") and not pot_adv.get("arashi_opt_a_passes", True):
            pot_adv = None
        if zf_adv and zf_adv.get("arashi_early_clear") and not zf_adv.get("arashi_opt_a_passes", True):
            zf_adv = None
    arashi_early_clear_active = (not _disable_early_drain) and bool(
        (pot_adv and pot_adv.get("arashi_early_clear"))
        or (zf_adv and zf_adv.get("arashi_early_clear"))
    )
    arashi_drain_ids: set[int] = set()
    arashi_opt_a_passes = True
    bond_via_early_drain = False
    if arashi_early_clear_active and pot_adv and pot_adv.get("arashi_early_clear"):
        arashi_drain_ids.update(int(x) for x in (pot_adv.get("arashi_drain_ids") or []) if int(x) > 0)
        arashi_opt_a_passes = bool(pot_adv.get("arashi_opt_a_passes", True))
    if arashi_early_clear_active and zf_adv and zf_adv.get("arashi_early_clear"):
        arashi_drain_ids.update(int(x) for x in (zf_adv.get("arashi_drain_ids") or []) if int(x) > 0)
        arashi_opt_a_passes = bool(zf_adv.get("arashi_opt_a_passes", True))
    if pot_adv is not None:
        if details is not None:
            details["pot_adv"] = pot_adv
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
                pot_entry = {
                    "id": int(bi.get("id", 0) or 0),
                    "kind": kind_p,
                    "name": clean_store_item_display_name(str(bi.get("name") or "体力药")),
                    "count": qty_b,
                    "price": price_b,
                    "note": res_note,
                    "is_gamble": bool(pot.get("is_gamble")),
                    "breaks_reserve": breaks_res,
                    "flips_rest": bool(pot_adv.get("flips_rest")),
                }
                if pot_adv.get("zf_fallback_name"):
                    pot_entry["zf_fallback_name"] = str(pot_adv["zf_fallback_name"])
                    pot_entry["zf_fallback_price"] = int(pot_adv.get("zf_fallback_price", 0) or 0)
                out.append(pot_entry)
    else:
        ref_pot = eval_weekday_store_refresh_potion_buy(state, store_items, scored_cmds=scored_cmds, strategy=strategy)
        if ref_pot is not None:
            if details is not None:
                details["ref_pot"] = ref_pot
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

    # 3. 持续 Buff（严守底仓、已排买单预算与比赛日隔离）
    has_sat = has_doumeki_in_lineup(state)
    pot_spent_before_buff = spent_planned
    buff_spent = 0
    has_gamble_zf_fork = bool(pot_adv is not None and pot_adv.get("zf_fallback_name"))
    zf_active_rem_b = int((state.get("state_rounds") or {}).get(205, 0) or 0) if (205 in active_states) else 0
    zf_planned_days_b = int((zf_adv or {}).get("days", 0) or 0)
    zf_shield_cov_b = max(zf_active_rem_b, zf_planned_days_b)
    is_match_day_b = is_match_day_round(state, exp_r)
    is_377_last_day_b = (377 in active_states) and (int((state.get("state_rounds") or {}).get(377, 1) or 1) <= 1)
    if (not is_match_day_b) or is_377_last_day_b:
        for it in store_items:
            iid, price = it["id"], it["price"]
            meta = get_store_item_meta(iid, state)
            rem_gold_b = max(0, gold - spent_planned)
            if not meta or meta.get("cat") != "buff" or rem_gold_b < price:
                continue
            if is_match_day_b and price > 0:
                continue
            sid = meta.get("state_id")
            if sid and sid in active_states:
                continue
            subcat = meta.get("subcat", "")
            days = meta.get("days", 3)
            cov_trains = count_training_days_in_window(exp_r, days, has_sat_train=has_sat, state=state)
            if is_match_day_b:
                # 比赛日仅在 377 买单末日抢领次日会涨回原价且后续窗口内有训练的 0 金持续 Buff（排除 zero_fail）
                if subcat == "zero_fail" or cov_trains <= 0:
                    continue
                if subcat == "equip_boost_ps":
                    crit_r_m, tracked_m = get_crit_ready_equipment_count(state)
                    if tracked_m > 0 and crit_r_m == 0:
                        continue
                out.append({
                    "id": int(iid),
                    "kind": "buff",
                    "name": clean_store_item_display_name(str(meta.get("name") or f"道具#{iid}")),
                    "count": 1,
                    "price": 0,
                    "note": "买单末日",
                    "is_gamble": False,
                    "breaks_reserve": False,
                })
                continue
            rem_spendable_b = max(0, gold - gold_reserve - max(pot_reserve, pot_spent_before_buff) - buff_spent)
            rem_non_pot_b = max(0, non_pot_spendable - spent_planned)
            st_buff_eval = dict(state, gold=rem_gold_b) if spent_planned > 0 else state
            picked_buff = False
            breaks_res_b = False
            buff_detail: Optional[dict] = None
            if subcat == "zero_fail":
                if zf_adv is not None and int(iid) == int(zf_adv["id"]):
                    picked_buff = True
                    breaks_res_b = bool(zf_adv["breaks_reserve"])
                    zf_picked_meta = zf_adv
                    buff_detail = {"subcat": "zero_fail", "zf_adv": zf_picked_meta}
                    zf_adv = None
                else:
                    zf_picked_meta = None
            else:
                zf_picked_meta = None
            if subcat == "teammate_emoji":
                panel_gain_b = int(best_cmd.get("total_stat_gain", 0) or 0)
                em_b = eval_teammate_emoji_shop_advice(
                    price, st_buff_eval, exp_r, day_idx, cov_trains, panel_gain_b, eff_mates_now,
                    gold, rem_non_pot_b, has_sat, strategy=strategy, item_id=iid,
                )
                picked_buff = bool(em_b["recommend"])
                if picked_buff:
                    buff_detail = {
                        "subcat": "teammate_emoji",
                        "meta": meta,
                        "price": int(price),
                        "cov_trains": cov_trains,
                        "em": em_b,
                    }
            elif subcat in ("equip_boost_ps", "equip_boost_free"):
                eb = eval_equip_boost_shop_advice(
                    subcat, meta, price, st_buff_eval, scored_cmds, exp_r, day_idx, strategy=strategy, item_id=iid,
                )
                picked_buff = bool(eb["recommend"])
                if picked_buff:
                    buff_detail = {
                        "subcat": subcat,
                        "meta": meta,
                        "price": int(price),
                        "days": days,
                        "eb": eb,
                    }
            elif subcat == "ps_discount" and (not has_gamble_zf_fork) and rem_spendable_b >= price and cov_trains >= 2 and (((exp_r in (1, 8, 22, 36)) if is_blizzard_chapter(state) else (exp_r in (1, 22))) or day_idx in (1, 2, 3)):
                disc_pct = int(meta.get("discount_pct", 40) or 40)
                per_save_b = 13 if disc_pct >= 60 else 9
                arashi_opp_ps_b = calc_arashiyama_non_stat_slot_opp_ev(
                    iid, price, st_buff_eval, strategy=strategy, meta=meta
                )
                arch_k_ps_b, _, _ = fast_strategy_archetype(strategy)
                finals_ps_ok_b = True
                ps_net_ev_b: Optional[float] = None
                real_save_ps_b: Optional[int] = None
                if zf_shield_cov_b >= 2:
                    # 无敌期（覆盖 >=2 天，全训锁 0% 失败）：须扣除 0 体地板白嫖截断，按真实净多出的剩余体力估值
                    avg_c_zf = 26 if is_blizzard_chapter(state) else 24
                    disc_c_zf = max(1, round(avg_c_zf * (1.0 - disc_pct / 100.0)))
                    ps_no_milk = max(0, ps - cov_trains * avg_c_zf)
                    ps_with_milk = max(0, ps - cov_trains * disc_c_zf)
                    real_save_zf = max(0, ps_with_milk - ps_no_milk)
                    real_save_ps_b = real_save_zf
                    if real_save_zf <= 0:
                        finals_ps_ok_b = False
                    else:
                        fri_end_heal_zf = 0
                        if is_blizzard_chapter(state) and exp_r <= 42:
                            rem_to_fri = max(0, 4 - day_idx)
                            fri_end_heal_zf = blizzard_camp_lv3_fri_heal(state, exp_r=exp_r + rem_to_fri)
                        p0_zf_m = min(ps_cap, ps_no_milk + fri_end_heal_zf)
                        p1_zf_m = min(ps_cap, p0_zf_m + real_save_zf)
                        est_ps_b = calc_stamina_potential_delta(
                            p0_zf_m,
                            p1_zf_m,
                            st_buff_eval,
                            is_weekend=(exp_r <= 42),
                            strategy=strategy,
                        )
                        if exp_r >= 43:
                            g_opp_ps_b = calc_finals_weekday_buff_gold_opp(rem_gold_b, price, st_buff_eval, strategy=strategy)
                        else:
                            g_opp_ps_b = (
                                calc_keep_gold_ev(rem_gold_b, st_buff_eval, strategy=strategy)
                                - calc_keep_gold_ev(max(0, rem_gold_b - price), st_buff_eval, strategy=strategy)
                            )
                        ps_net_ev_b = est_ps_b - g_opp_ps_b - arashi_opp_ps_b
                        finals_ps_ok_b = ps_net_ev_b > 2.0
                elif exp_r >= 43 or arashi_opp_ps_b > 0.0 or arch_k_ps_b != "training":
                    ps_base_b = max(0, ps - 26)
                    est_ps_b = calc_stamina_potential_delta(
                        ps_base_b,
                        min(ps_cap, ps_base_b + cov_trains * per_save_b),
                        st_buff_eval,
                        is_weekend=False,
                        strategy=strategy,
                        vps_scale_override=get_weekday_supply_vps_scale(strategy),
                    )
                    if exp_r >= 43:
                        g_opp_ps_b = calc_finals_weekday_buff_gold_opp(rem_gold_b, price, st_buff_eval, strategy=strategy)
                        ps_net_ev_b = est_ps_b - g_opp_ps_b - arashi_opp_ps_b
                        finals_ps_ok_b = ps_net_ev_b > 2.0
                    else:
                        g_opp_ps_b = (
                            calc_keep_gold_ev(rem_gold_b, st_buff_eval, strategy=strategy)
                            - calc_keep_gold_ev(max(0, rem_gold_b - price), st_buff_eval, strategy=strategy)
                        )
                        ps_net_ev_b = est_ps_b - g_opp_ps_b - arashi_opp_ps_b
                        finals_ps_ok_b = ps_net_ev_b > 0.0
                picked_buff = bool(finals_ps_ok_b)
                if picked_buff:
                    buff_detail = {
                        "subcat": "ps_discount",
                        "meta": meta,
                        "price": int(price),
                        "cov_trains": cov_trains,
                        "disc_pct": disc_pct,
                        "per_save": per_save_b,
                        "arashi_opp": arashi_opp_ps_b,
                        "ps_net_ev": ps_net_ev_b,
                        "real_save": real_save_ps_b,
                    }
            if picked_buff:
                spent_planned += int(price)
                buff_spent += int(price)
                if details is not None and buff_detail is not None:
                    details["buffs"].append(buff_detail)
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

    # 4. 全器材熟练度道具（支持同款多件递推连买，统一接入 1041 岚山双向期权 + 周中早清方案 B 闭环）
    bond_cands = []
    sim_gold_b_start = max(0, int(gold) - spent_planned)
    st_bond_eval = dict(state, gold=sim_gold_b_start) if spent_planned > 0 else state
    for it in store_items:
        meta_bb = get_store_item_meta(it["id"], st_bond_eval)
        if meta_bb and meta_bb.get("cat") == "bond" and sim_gold_b_start >= it["price"]:
            adv = eval_shop_bond_buy_advice(it["id"], it["price"], st_bond_eval, strategy=strategy)
            if adv["recommend"]:
                bond_cands.append((adv["net_ev"], it, meta_bb, adv, False, []))
            elif adv.get("deferred_for_arashiyama") and not _disable_early_drain:
                b_drain = eval_arashiyama_midweek_early_drain(
                    st_bond_eval,
                    store_items,
                    int(it["price"]),
                    strategy=strategy,
                    scored_cmds=scored_cmds,
                    exclude_item_ids={int(it["id"])},
                )
                if b_drain.get("feasible"):
                    clear_c_b = float(b_drain.get("early_clear_cost", 0.0) or 0.0)
                    net_slot_loss_b = float((adv.get("arashi_opt") or {}).get("net_slot_loss_ev", 0.0) or 0.0)
                    early_adv_b = float(adv.get("early_adv_ev", 0.0) or 0.0)
                    raw_net_b = float(adv.get("raw_net_ev", 0.0) or 0.0)
                    if (
                        clear_c_b + 2.0 <= net_slot_loss_b
                        and clear_c_b + 2.0 <= early_adv_b
                        and (raw_net_b - clear_c_b) >= 3.0
                    ):
                        bond_cands.append((
                            round(raw_net_b - clear_c_b, 1),
                            it,
                            meta_bb,
                            adv,
                            True,
                            list(b_drain.get("drain_item_ids") or []),
                        ))
    if bond_cands:
        bond_cands.sort(key=lambda x: -x[0])
        _, best_it, meta_bb, best_adv_b, best_via_drain, best_drain_ids = bond_cands[0]
        if best_via_drain and best_drain_ids:
            arashi_early_clear_active = True
            arashi_drain_ids.update(int(x) for x in best_drain_ids if int(x) > 0)
            bond_via_early_drain = True
        p_bb = int(best_it["price"])
        stock_bb = max(1, min(int(best_it.get("num", 1) or 1), 3))
        buy_cnt_bb = 1
        sim_gold_bb = max(0, int(gold) - spent_planned - p_bb)
        if stock_bb > 1 and p_bb >= 0 and sim_gold_bb >= p_bb:
            gb_bb, gu_bb, pu_bb = get_shop_bond_gain_branches(int(best_it["id"]), state, include_shelf_restock=True)
            gain_bb = int(round((1.0 - pu_bb) * gb_bb + pu_bb * gu_bb))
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
        if details is not None:
            details["bond"] = {
                "item": best_it,
                "meta": meta_bb,
                "adv": best_adv_b,
                "count": buy_cnt_bb,
                "via_early_drain": best_via_drain,
            }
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

    # 5. 训练设施升级书（支持同款多本递推连买，避免买 1 本后又冒出第 2 本；先扣减前面已预订支出）
    fac_cands_b = []
    sim_gold_f_start = max(0, int(gold) - spent_planned)
    st_fac_eval = dict(state, gold=sim_gold_f_start) if spent_planned > 0 else state
    for it in store_items:
        meta_f = get_store_item_meta(it["id"], st_fac_eval)
        if meta_f and meta_f.get("cat") == "facility" and sim_gold_f_start >= it["price"]:
            adv_f = eval_shop_facility_buy_advice(it["id"], it["price"], st_fac_eval, strategy=strategy, scored_cmds=scored_cmds)
            if adv_f["recommend"]:
                fac_cands_b.append((adv_f["net_ev"], it, meta_f, adv_f))
    if fac_cands_b:
        fac_cands_b.sort(key=lambda x: -x[0])
        _, best_fit, meta_f, best_fadv_b = fac_cands_b[0]
        p_ff = int(best_fit["price"])
        stock_ff = max(1, min(int(best_fit.get("num", 1) or 1), 3))
        buy_cnt_ff = 1
        sim_gold_ff = max(0, int(gold) - spent_planned - p_ff)
        if stock_ff > 1 and p_ff >= 0 and sim_gold_ff >= p_ff:
            t_idx_ff = int(meta_f.get("train_idx", 1) or 1)
            lv_gain_ff = int(meta_f.get("lv_gain") or (2 if (int(best_fit["id"]) % 100 == 20) else 1))
            eff_lvs_ff = resolve_effective_focus_levels(state)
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
        if details is not None:
            details["facility"] = {
                "item": best_fit,
                "meta": meta_f,
                "adv": best_fadv_b,
                "count": buy_cnt_ff,
            }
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

    # 6. 商店流平日 / 雪原刷店前夜高性价比属性货与白神 2★ 特殊商品（以及岚山方案 B 周中先清槽放行）
    st_adv_b = eval_weekday_store_stat_buy_advice(
        state,
        store_items,
        strategy=strategy,
        scored_cmds=scored_cmds,
        force_arashi_drain=arashi_early_clear_active,
        arashi_drain_ids=(arashi_drain_ids or None),
    )
    if st_adv_b is not None:
        arch_k_st, _, _ = fast_strategy_archetype(strategy)
        prior_planned_qty = int(free_prior_qty or 0) + sum(max(1, int(x.get("count", 1) or 1)) for x in out)
        base_buy_cnt_st = int(state.get("normal_store_buy_cnt", 0) or 0)
        prior_hinata_reb = (
            calc_hinata_buy3_rebate(state, cur_buy_cnt=base_buy_cnt_st, step_buys=prior_planned_qty)[0]
            if prior_planned_qty > 0
            else 0
        )
        sim_buy_cnt_st = base_buy_cnt_st + prior_planned_qty
        if arashi_early_clear_active:
            liq_pad_st = 0 if (day_idx == 4 or exp_r == 43) else 30
            rem_stat_bud = max(0, spendable_gold - spent_planned + prior_hinata_reb - liq_pad_st)
        else:
            rem_stat_bud = max(0, non_pot_spendable - spent_planned + prior_hinata_reb)
        sim_gold_st = max(0, int(gold) - spent_planned + prior_hinata_reb)
        sim_props_st = dict(state.get("props") or {})
        is_blz_st = is_blizzard_chapter(state)
        is_ryuguji_eve_st = is_ryuguji_650_pre_refresh_eve(state, exp_r)
        cands_st = list(st_adv_b.get("candidates") or [st_adv_b["best"]])

        if arch_k_st != "store":
            # 非商店流（如雪原 R09/R44/龙宫寺 R30 刷店前夜开放的高 ROI 大件）：先按剩余预算筛出买得起的最优单品（可连买同款多件）
            c_st = next(
                (
                    cand_s
                    for cand_s in cands_st
                    if int(cand_s.get("price", 0) or 0) <= sim_gold_st
                    and (
                        (cand_s.get("cat") == "special" and not is_ryuguji_eve_st)
                        or int(cand_s.get("price", 0) or 0) <= rem_stat_bud
                    )
                ),
                None,
            )
            if c_st is not None:
                p_st = int(c_st["price"])
                iid_st = int(c_st["id"])
                stock_st = max(1, int(c_st.get("num", 1) or 1))
                is_spec = (c_st.get("cat") == "special")
                blz_step_idx = prior_planned_qty
                buy_cnt = 1
                if is_spec:
                    imm_sp1, _ = calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_buy_cnt_st, step_buys=1)
                    sim_gold_st = max(0, sim_gold_st - p_st) + imm_sp1
                    sim_buy_cnt_st += 1
                    blz_step_idx += 1
                    while buy_cnt < stock_st and p_st >= 0 and sim_gold_st >= p_st:
                        imm_spn, eff_spn = calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_buy_cnt_st, step_buys=1)
                        g_opp_next = calc_keep_gold_ev(
                            sim_gold_st, state, strategy=strategy, _precomp=_kg_precomp_plan
                        ) - calc_keep_gold_ev(
                            max(0.0, float(sim_gold_st - p_st)) + eff_spn,
                            state,
                            strategy=strategy,
                            _precomp=_kg_precomp_plan,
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
                    while buy_cnt < stock_st and p_st >= 0 and (p_st == 0 or p_st <= rem_stat_bud) and p_st <= sim_gold_st:
                        s_next = calc_shop_stat_item_ev(iid_st, state, strategy=strategy, cur_props=sim_props_st, cnt=1)
                        g_ev_next = float(s_next.get("ev", 0.0) or 0.0)
                        if g_ev_next <= 0.0:
                            break
                        if p_st > 0 and (g_ev_next / float(p_st)) < 0.65:
                            break
                        if is_blz_st:
                            g_ev_next += calc_blizzard_buy5_marginal_ev(
                                state, strategy=strategy, step_buys=blz_step_idx + 1
                            ) - calc_blizzard_buy5_marginal_ev(
                                state, strategy=strategy, step_buys=blz_step_idx
                            )
                        imm_stn, eff_stn = calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_buy_cnt_st, step_buys=1)
                        g_opp_next = calc_keep_gold_ev(
                            sim_gold_st, state, strategy=strategy, _precomp=_kg_precomp_plan
                        ) - calc_keep_gold_ev(
                            max(0.0, float(sim_gold_st - p_st)) + eff_stn,
                            state,
                            strategy=strategy,
                            _precomp=_kg_precomp_plan,
                        )
                        if (g_ev_next - g_opp_next) < eff_min_net:
                            break
                        buy_cnt += 1
                        sim_props_st = dict(s_next.get("next_props") or sim_props_st)
                        rem_stat_bud = max(0, rem_stat_bud - p_st) + imm_stn
                        sim_gold_st = max(0, sim_gold_st - p_st) + imm_stn
                        sim_buy_cnt_st += 1
                        blz_step_idx += 1

                if details is not None:
                    details["stat_section"] = {
                        "is_refresh_day": bool(st_adv_b.get("is_refresh_day")),
                        "items": [{"cand": c_st, "count": buy_cnt}],
                    }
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
        else:
            # 商店流：小规模精确组合搜索（与周末 plan_shop_investments 同源，移除 added_stat>=3 硬上限、
            # 日向返现/买5/岚山补货槽全局只算一次、实时推进 props 防跨 1200 折半高估）
            if len(cands_st) > 6:
                cands_st = sorted(
                    cands_st,
                    key=lambda x: (
                        1 if x.get("cat") == "special" else 0,
                        1 if x.get("arashi_stacking") else 0,
                        float(x.get("net_ev", 0.0) or 0.0) + float(x.get("arashi_chain_net", 0.0) or 0.0),
                        float(x.get("net_ev", 0.0) or 0.0),
                        float(x.get("tie_score", 0.0) or 0.0),
                    ),
                    reverse=True,
                )[:6]

            _kg_cache_st: dict[float, float] = {}
            _use_fwd_kg_st = (not arashi_early_clear_active) and any(
                bool(c.get("uses_fwd_stat_kg")) for c in cands_st
            )
            _kg_fn_st = calc_weekday_store_stat_keep_gold_ev if _use_fwd_kg_st else calc_keep_gold_ev

            def _keep_gold_st(g_val: float) -> float:
                gk = round(max(0.0, float(g_val)), 2)
                cached = _kg_cache_st.get(gk)
                if cached is None:
                    cached = _kg_fn_st(gk, state, strategy=strategy, _precomp=_kg_precomp_plan)
                    _kg_cache_st[gk] = cached
                return cached

            base_kg_st = _keep_gold_st(float(sim_gold_st))
            has_hinata_st = get_hinata_rebate_cap(state) > 0
            arashi_prof_st = get_arashiyama_restock_profile(state)
            arashi_active_st = bool(arashi_prof_st.get("active") and int(arashi_prof_st.get("rem_total", 0)) > 0)

            n_sc = len(cands_st)
            # 预先计算每个候选的最大可买件数与单件基础金价门槛（防垃圾件靠买5/日向强行搭便车）
            cand_stocks_st: list[int] = []
            cand_unit_opp_st: list[float] = []
            for c_i in cands_st:
                p_i = max(0, int(c_i.get("price", 0) or 0))
                s_i = max(1, min(int(c_i.get("num", 1) or 1), 6))
                if arashi_early_clear_active and arashi_active_st and c_i.get("arashi_early_drain"):
                    cur_r_i = int((arashi_prof_st.get("restock_tbl") or {}).get(int(c_i["id"]), 0) or 0)
                    cap_i = max(
                        1,
                        min(
                            int(arashi_prof_st.get("rem_total", 1) or 1),
                            int(arashi_prof_st.get("per_item_cap", 2) or 2) - cur_r_i,
                        ),
                    )
                    s_i = min(s_i, cap_i)
                cand_stocks_st.append(s_i)
                u_opp_i = (base_kg_st - _keep_gold_st(max(0.0, float(sim_gold_st - p_i)))) if p_i > 0 else 0.0
                cand_unit_opp_st.append(u_opp_i)

            suffix_max_qty = [0] * (n_sc + 1)
            for idx_s in range(n_sc - 1, -1, -1):
                suffix_max_qty[idx_s] = suffix_max_qty[idx_s + 1] + cand_stocks_st[idx_s]

            def _cashflow_feasible_st(picked_tuples: list[tuple[int, int, float]]) -> bool:
                if not has_hinata_st:
                    return True
                prices_flat: list[int] = []
                for c_idx_f, qty_f, _ in picked_tuples:
                    pf = max(0, int(cands_st[c_idx_f].get("price", 0) or 0))
                    prices_flat.extend([pf] * qty_f)
                prices_flat.sort()
                g_cur = int(sim_gold_st)
                bc_cur = int(sim_buy_cnt_st)
                for pf in prices_flat:
                    if g_cur < pf:
                        return False
                    imm_step = calc_hinata_buy3_rebate(
                        state, cur_buy_cnt=bc_cur, step_buys=1, allow_progress_credit=False
                    )[0]
                    g_cur = g_cur - pf + imm_step
                    bc_cur += 1
                return True

            best_combo_key: Optional[tuple[float, int, float, float]] = None
            best_combo_picks: list[tuple[int, int]] = []
            _arashi_step_cache_st: dict = {}
            _stat_step_cache_st: dict = {}

            def _dfs_combo_st(
                idx_d: int,
                cur_props: dict,
                cur_picks: list[tuple[int, int, float]],
                tot_qty: int,
                gross_cost: int,
                stat_gross_cost: int,
                sum_ev: float,
            ) -> None:
                nonlocal best_combo_key, best_combo_picks
                if idx_d == n_sc:
                    if tot_qty <= 0:
                        return
                    imm_h, eff_h = (
                        calc_hinata_buy3_rebate(state, cur_buy_cnt=sim_buy_cnt_st, step_buys=tot_qty)
                        if has_hinata_st
                        else (0, 0.0)
                    )
                    net_spent = gross_cost - imm_h
                    if net_spent > sim_gold_st:
                        return
                    has_stat = any(cands_st[ci].get("cat") != "special" for ci, _, _ in cur_picks)
                    has_spec = any(cands_st[ci].get("cat") == "special" for ci, _, _ in cur_picks)
                    # 龙宫寺 650 档 R30 清仓：含白神 2★ 付费特供在内，全组合净支出严守 <= rem_stat_bud（余额铁律 >= 650）
                    if is_ryuguji_eve_st and gross_cost > 0 and (gross_cost - imm_h) > rem_stat_bud:
                        return
                    if has_stat and stat_gross_cost > 0 and (stat_gross_cost - imm_h) > rem_stat_bud:
                        return
                    if gross_cost > sim_gold_st and not _cashflow_feasible_st(cur_picks):
                        return

                    buy5_bonus = (
                        calc_blizzard_buy5_marginal_ev(
                            state, strategy=strategy, cur_buy_cnt=sim_buy_cnt_st, step_buys=tot_qty
                        )
                        if (is_blz_st and sim_buy_cnt_st < BLIZZARD_STORE_FREE_GIFT_THRESHOLD)
                        else 0.0
                    )
                    end_gold = max(0.0, float(sim_gold_st - gross_cost) + eff_h)
                    arashi_bonus = 0.0
                    if arashi_active_st:
                        reb_cash_ar = max(int(imm_h), int(eff_h))
                        if has_stat or is_ryuguji_eve_st:
                            rem_bud_ar = max(
                                0,
                                min(
                                    int(rem_stat_bud - (gross_cost if is_ryuguji_eve_st else stat_gross_cost)),
                                    int(sim_gold_st - gross_cost),
                                ) + reb_cash_ar,
                            )
                        else:
                            rem_bud_ar = max(0, int(sim_gold_st - gross_cost) + reb_cash_ar)
                        if rem_bud_ar > 0 or any(int(cands_st[ci]["price"]) == 0 for ci, _, _ in cur_picks):
                            pk_entries_st = [
                                {
                                    "id": int(cands_st[ci]["id"]),
                                    "price": int(cands_st[ci]["price"]),
                                    "count": q_ci,
                                    "unit_ev": ev_ci / float(q_ci),
                                    "cat": str(cands_st[ci]["cat"]),
                                    "is_restockable": bool(cands_st[ci].get("is_restockable", False)),
                                }
                                for ci, q_ci, ev_ci in cur_picks
                            ]
                            arashi_bonus = calc_arashiyama_bundle_restock_bonus(
                                pk_entries_st,
                                rem_bud_ar,
                                state,
                                profile=arashi_prof_st,
                                keep_gold_fn=_keep_gold_st,
                                end_gold_after_picked=end_gold,
                                is_clearance=False,
                                strategy=strategy,
                                cur_props=sim_props_st,
                                step_cache=_arashi_step_cache_st,
                            )

                    net_score = round(sum_ev + buy5_bonus + arashi_bonus - (base_kg_st - _keep_gold_st(end_gold)), 2)
                    min_req = (
                        0.0
                        if has_spec
                        else min(
                            float(cands_st[ci].get("eff_min_net", st_adv_b.get("min_net_ev", 6.0)) or 0.0)
                            for ci, _, _ in cur_picks
                        )
                    )
                    if net_score <= 0.0 or (not has_spec and net_score < min_req):
                        return
                    sum_tie = round(
                        sum(float(ev_ci) * float(cands_st[ci].get("tie_score", 0.0) or 0.0) for ci, _, ev_ci in cur_picks),
                        2,
                    )
                    cand_key = (net_score, -net_spent, round(sum_ev, 2), sum_tie)
                    if best_combo_key is None or cand_key > best_combo_key:
                        best_combo_key = cand_key
                        best_combo_picks = [(ci, q_ci) for ci, q_ci, _ in cur_picks]
                    return

                # 预算上界剪枝（考虑剩余最大可能日向返现，严格零误剪）
                max_imm_upper = (
                    calc_hinata_buy3_rebate(
                        state, cur_buy_cnt=sim_buy_cnt_st, step_buys=tot_qty + suffix_max_qty[idx_d]
                    )[0]
                    if has_hinata_st
                    else 0
                )
                if gross_cost - max_imm_upper > sim_gold_st:
                    return
                if is_ryuguji_eve_st and gross_cost > 0 and (gross_cost - max_imm_upper) > rem_stat_bud:
                    return
                if stat_gross_cost > 0 and (stat_gross_cost - max_imm_upper) > rem_stat_bud:
                    return

                # 分支 0：不买当前候选
                _dfs_combo_st(idx_d + 1, cur_props, cur_picks, tot_qty, gross_cost, stat_gross_cost, sum_ev)

                # 分支 1..stock：逐件推进 props 枚举购买件数
                c_cur = cands_st[idx_d]
                p_cur = max(0, int(c_cur.get("price", 0) or 0))
                iid_cur = int(c_cur["id"])
                is_spec_cur = (c_cur.get("cat") == "special")
                stock_cur = cand_stocks_st[idx_d]
                u_opp_cur = cand_unit_opp_st[idx_d]
                next_props_d = cur_props
                acc_item_ev = 0.0
                for q_try in range(1, stock_cur + 1):
                    new_gross = gross_cost + p_cur * q_try
                    new_stat_gross = stat_gross_cost + (0 if is_spec_cur else p_cur * q_try)
                    if new_gross - max_imm_upper > sim_gold_st:
                        break
                    if (not is_spec_cur) and p_cur > 0 and (new_stat_gross - max_imm_upper > rem_stat_bud):
                        break
                    if is_spec_cur:
                        u_ev_k = 95.0
                    else:
                        meta_cur = c_cur.get("meta")
                        if meta_cur is None:
                            meta_cur = get_store_item_meta(iid_cur, state) or {}
                            c_cur["meta"] = meta_cur
                        if meta_cur.get("mode", "single") == "single" and 101 <= int(meta_cur.get("stat", 0) or 0) <= 106:
                            st_id_cur = int(meta_cur["stat"])
                            cur_sv = int(next_props_d.get(st_id_cur, 0) or 0)
                            _p_key = ("s", iid_cur, cur_sv)
                            _cached_step = _stat_step_cache_st.get(_p_key)
                            if _cached_step is None:
                                s_step = calc_shop_stat_item_ev(
                                    iid_cur, state, strategy=strategy, cur_props=next_props_d, cnt=1
                                )
                                np_s = s_step.get("next_props") or next_props_d
                                _cached_step = (
                                    float(s_step.get("ev", 0.0) or 0.0),
                                    int(np_s.get(st_id_cur, cur_sv) or cur_sv),
                                )
                                _stat_step_cache_st[_p_key] = _cached_step
                            u_ev_k, new_sv = _cached_step
                            if u_ev_k <= 0.0:
                                break
                            if u_ev_k < u_opp_cur:
                                break
                            if new_sv != cur_sv:
                                _np_copy = dict(next_props_d)
                                _np_copy[st_id_cur] = new_sv
                                next_props_d = _np_copy
                        else:
                            _p_key = ("f", iid_cur, tuple(sorted(next_props_d.items())))
                            _cached_step = _stat_step_cache_st.get(_p_key)
                            if _cached_step is None:
                                s_step = calc_shop_stat_item_ev(
                                    iid_cur, state, strategy=strategy, cur_props=next_props_d, cnt=1
                                )
                                _cached_step = (
                                    float(s_step.get("ev", 0.0) or 0.0),
                                    dict(s_step.get("next_props") or next_props_d),
                                )
                                _stat_step_cache_st[_p_key] = _cached_step
                            u_ev_k, _next_p_res = _cached_step
                            if u_ev_k <= 0.0:
                                break
                            # 单品基本质量校验：单件自身不计日向/买5至少不亏本，防低效垃圾件靠返现/买5强行搭便车
                            if u_ev_k < u_opp_cur:
                                break
                            next_props_d = _next_p_res
                    acc_item_ev += u_ev_k
                    cur_picks.append((idx_d, q_try, acc_item_ev))
                    _dfs_combo_st(
                        idx_d + 1,
                        next_props_d,
                        cur_picks,
                        tot_qty + q_try,
                        new_gross,
                        new_stat_gross,
                        sum_ev + acc_item_ev,
                    )
                    cur_picks.pop()

            _dfs_combo_st(0, sim_props_st, [], 0, 0, 0, 0.0)

            if best_combo_picks and details is not None:
                details["stat_section"] = {
                    "is_refresh_day": bool(st_adv_b.get("is_refresh_day")),
                    "items": [{"cand": cands_st[ci_b], "count": q_b} for ci_b, q_b in best_combo_picks],
                }
            for ci_b, q_b in best_combo_picks:
                c_b = cands_st[ci_b]
                out.append({
                    "id": int(c_b["id"]),
                    "kind": "special" if c_b.get("cat") == "special" else "stat",
                    "name": clean_store_item_display_name(str(c_b["name"])),
                    "count": q_b,
                    "price": int(c_b["price"]),
                    "note": "",
                    "is_gamble": False,
                    "breaks_reserve": False,
                    "arashi_early_drain": bool(c_b.get("arashi_early_drain", False)),
                })

    if arashi_early_clear_active and not any(bool(x.get("arashi_early_drain")) for x in out):
        if (not arashi_opt_a_passes) or bond_via_early_drain:
            # 方案 B 未实际放出清槽大件：禁用 early_drain 后按真实释放的预算、返现与买5计数重算一轮，避免事后删项导致 DFS 账本失步
            return plan_weekday_paid_shop_items(
                state,
                store_items,
                scored_cmds=scored_cmds,
                sched_ctx=sched_ctx,
                strategy=strategy,
                eff_mates_now=eff_mates_now,
                best_cmd=best_cmd,
                free_prior_qty=free_prior_qty,
                _disable_early_drain=True,
                return_details=return_details,
            )

    return (out, details) if return_details else out


_WEEKDAY_CASH_UNLOCK_CACHE: dict[tuple, tuple[list[dict], list[dict], int, Optional[dict]]] = {}
_WEEKDAY_CASH_UNLOCK_CACHE_MAX = 16
_WEEKDAY_SHOP_ITEMS_CACHE: dict[tuple, list[dict]] = {}
_WEEKDAY_SHOP_ITEMS_CACHE_MAX = 16
_WEEKDAY_CACHE_SKIP_STATE_KEYS = frozenset({
    "active_ui_views",
    "cur_story",
    "cur_story_source_type",
    "story_choice_seq",
    "story_visual_ocr",
    "cur_skill_choices",
    "pre_edu_char_id",
    "pre_edu_teammate_seq",
    "ycjm_scene",
    "edu_state_id",
    "train_anim_lock",
    "in_story_choice",
    "store_open",
    "weekend_map_open",
    "travel_sub_scene",
    "player_pace_profiles",
    "gasha_dirty_slots",
    "gasha_chain_event_seq",
    "gasha_spell_popup_open",
    "blizzard_gasha_learned_map",
})


def _freeze_weekday_cache_val(v):
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, dict):
        return tuple(
            (k, _freeze_weekday_cache_val(val))
            for k, val in sorted(v.items(), key=lambda kv: str(kv[0]))
        )
    if isinstance(v, (list, tuple)):
        return tuple(_freeze_weekday_cache_val(x) for x in v)
    if isinstance(v, (set, frozenset)):
        return tuple(sorted((_freeze_weekday_cache_val(x) for x in v), key=repr))
    raise TypeError(f"unhashable cache value: {type(v)!r}")


def _build_weekday_cash_unlock_cache_key(
    state: dict,
    store_items: list[dict],
    scored_cmds: Optional[list],
    sched_ctx: Optional[dict],
    strategy: Optional[dict],
    eff_mates_now: float,
    best_cmd: Optional[dict],
    free_prior_qty: int,
):
    try:
        st_sig = tuple(
            (k, _freeze_weekday_cache_val(v))
            for k, v in sorted(state.items())
            if isinstance(k, str)
            and not k.startswith("_")
            and k not in _WEEKDAY_CACHE_SKIP_STATE_KEYS
        )
        return (
            id(plan_weekday_paid_shop_items),
            st_sig,
            _freeze_weekday_cache_val(store_items),
            _freeze_weekday_cache_val(scored_cmds),
            _freeze_weekday_cache_val(sched_ctx),
            _freeze_weekday_cache_val(strategy),
            round(float(eff_mates_now or 0.0), 4),
            _freeze_weekday_cache_val(best_cmd),
            int(free_prior_qty or 0),
        )
    except Exception:
        return None


def resolve_weekday_cash_unlock_plan(
    state: dict,
    store_items: list[dict],
    scored_cmds: Optional[list] = None,
    *,
    sched_ctx: Optional[dict] = None,
    strategy: Optional[dict] = None,
    eff_mates_now: float = 0.0,
    best_cmd: Optional[dict] = None,
    free_prior_qty: int = 0,
    return_details: bool = False,
):
    """
    雪原平日动态缺钱提前解封送钱礼统一裁决（供 extract_weekday_shop_items / format_weekday_shop_tip / decision_bridge 同源调用）：
    - 场景 A（硬现金缺口）：实有现金买不起急买项（精力药 / 大乐透 / 高优 Buff / 器材 / 设施 / 白神 2★ 等），
      但加上可解封红包够买时，按最小量提前解封（纯送钱礼 → 白神馈赠 → 31208 年货福袋），凑不够硬缺口则绝不白拆；
    - 场景 B（破留金底线缺口）：存在急买项且买完会压穿留金底线（或因会压穿底线被拦住），仅按最小量解封纯送钱礼
      （31056/31057 → 30015..30021，不动 31208 吃 PPA 混合礼）以消除/缓解破底线。
    默认返回 `(unlocked_free_entries, paid_items, unlocked_gold)`；
    传 `return_details=True` 时额外附带同一份 `plan_details`（供 `format_weekday_shop_tip` 零双跑复用）。
    """
    cache_key = _build_weekday_cash_unlock_cache_key(
        state,
        store_items,
        scored_cmds,
        sched_ctx,
        strategy,
        eff_mates_now,
        best_cmd,
        free_prior_qty,
    )
    if cache_key is not None:
        cached = _WEEKDAY_CASH_UNLOCK_CACHE.get(cache_key)
        if cached is not None:
            u_c, p_c, g_c, d_c = cached
            if return_details:
                return [dict(x) for x in u_c], [dict(x) for x in p_c], g_c, copy.deepcopy(d_c)
            return [dict(x) for x in u_c], [dict(x) for x in p_c], g_c

    u_r, p_r, g_r, d_r = _resolve_weekday_cash_unlock_plan_impl(
        state,
        store_items,
        scored_cmds=scored_cmds,
        sched_ctx=sched_ctx,
        strategy=strategy,
        eff_mates_now=eff_mates_now,
        best_cmd=best_cmd,
        free_prior_qty=free_prior_qty,
    )
    if cache_key is not None:
        if len(_WEEKDAY_CASH_UNLOCK_CACHE) >= _WEEKDAY_CASH_UNLOCK_CACHE_MAX:
            _WEEKDAY_CASH_UNLOCK_CACHE.pop(next(iter(_WEEKDAY_CASH_UNLOCK_CACHE)))
        _WEEKDAY_CASH_UNLOCK_CACHE[cache_key] = (
            [dict(x) for x in u_r],
            [dict(x) for x in p_r],
            g_r,
            copy.deepcopy(d_r),
        )
    if return_details:
        return u_r, p_r, g_r, d_r
    return u_r, p_r, g_r


def _call_plan_paid_with_details(
    state: dict,
    store_items: list[dict],
    scored_cmds: Optional[list] = None,
    *,
    sched_ctx: Optional[dict] = None,
    strategy: Optional[dict] = None,
    eff_mates_now: float = 0.0,
    best_cmd: Optional[dict] = None,
    free_prior_qty: int = 0,
) -> tuple[list[dict], Optional[dict]]:
    try:
        res = plan_weekday_paid_shop_items(
            state,
            store_items,
            scored_cmds=scored_cmds,
            sched_ctx=sched_ctx,
            strategy=strategy,
            eff_mates_now=eff_mates_now,
            best_cmd=best_cmd,
            free_prior_qty=free_prior_qty,
            return_details=True,
        )
    except TypeError:
        res = plan_weekday_paid_shop_items(
            state,
            store_items,
            scored_cmds=scored_cmds,
            sched_ctx=sched_ctx,
            strategy=strategy,
            eff_mates_now=eff_mates_now,
            best_cmd=best_cmd,
            free_prior_qty=free_prior_qty,
        )
    if isinstance(res, tuple) and len(res) == 2:
        return res[0], res[1]
    return res, None


def _resolve_weekday_cash_unlock_plan_impl(
    state: dict,
    store_items: list[dict],
    scored_cmds: Optional[list] = None,
    *,
    sched_ctx: Optional[dict] = None,
    strategy: Optional[dict] = None,
    eff_mates_now: float = 0.0,
    best_cmd: Optional[dict] = None,
    free_prior_qty: int = 0,
) -> tuple[list[dict], list[dict], int, Optional[dict]]:
    gold = int(state.get("gold", 0) or 0)
    paid_base, details_base = _call_plan_paid_with_details(
        state,
        store_items,
        scored_cmds=scored_cmds,
        sched_ctx=sched_ctx,
        strategy=strategy,
        eff_mates_now=eff_mates_now,
        best_cmd=best_cmd,
        free_prior_qty=free_prior_qty,
    )
    if not is_blizzard_chapter(state):
        return [], paid_base, 0, details_base

    pool_all, _ = get_blizzard_deferred_cash_gift_pool(state, allow_ppa_mixed=True)
    if pool_all <= 0:
        return [], paid_base, 0, details_base
    pool_pure, _ = get_blizzard_deferred_cash_gift_pool(state, allow_ppa_mixed=False)
    gold_reserve, _ = get_weekday_gold_reserve(state, strategy=strategy)
    pot_reserve, _ = calc_weekday_shop_potion_reserve(state, scored_cmds=scored_cmds)

    _urgent_kinds = frozenset({
        "gold_arb", "passive_pot", "gamble_pot", "potion", "restock_pot",
        "buff", "bond", "facility", "special", "stat",
    })
    _pot_kinds = frozenset({"passive_pot", "gamble_pot", "potion", "restock_pot"})

    def _summarize_paid(items_list: list[dict]) -> tuple[list[dict], int, bool]:
        urg = [
            x for x in items_list
            if int(x.get("price", 0) or 0) > 0 and str(x.get("kind") or "") in _urgent_kinds
        ]
        tot_cost = sum(int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1)) for x in urg)
        has_pot = any(str(x.get("kind") or "") in _pot_kinds for x in urg)
        return urg, tot_cost, has_pot

    def _to_free_entries(raw_gifts: list[dict]) -> list[dict]:
        return [
            {
                "id": int(g["id"]),
                "kind": "free_urgent",
                "name": str(g["name"]),
                "count": max(1, int(g.get("count", 1) or 1)),
                "price": 0,
                "note": "凑钱急买",
                "is_gamble": False,
                "breaks_reserve": False,
                "cash_unlock": True,
                "gold_gain": int(g.get("gold_gain", 0) or 0),
            }
            for g in raw_gifts
        ]

    # 场景 A1：优先仅用纯送钱礼（不动 31208 吃 PPA 混合礼）满足硬现金缺口（含岚山方案 B 周中清槽凑钱）
    if pool_pure > 0:
        paid_pure_a = plan_weekday_paid_shop_items(
            dict(state, gold=gold + pool_pure),
            store_items,
            scored_cmds=scored_cmds,
            sched_ctx=sched_ctx,
            strategy=strategy,
            eff_mates_now=eff_mates_now,
            best_cmd=best_cmd,
            free_prior_qty=free_prior_qty,
        )
        urg_pa, cost_pa, _ = _summarize_paid(paid_pure_a)
        if urg_pa and cost_pa > gold:
            hard_def_pa = cost_pa - gold
            picked_pa = pick_blizzard_cash_unlock_gifts(
                state, hard_def_pa, allow_ppa_mixed=False, require_full_cover=True
            )
            if picked_pa:
                u_gold_pa = sum(int(g["gold_gain"]) for g in picked_pa)
                u_cnt_pa = sum(max(1, int(g.get("count", 1) or 1)) for g in picked_pa)
                paid_u_pa, details_u_pa = _call_plan_paid_with_details(
                    dict(state, gold=gold + u_gold_pa),
                    store_items,
                    scored_cmds=scored_cmds,
                    sched_ctx=sched_ctx,
                    strategy=strategy,
                    eff_mates_now=eff_mates_now,
                    best_cmd=best_cmd,
                    free_prior_qty=free_prior_qty + u_cnt_pa,
                )
                urg_u_pa, cost_u_pa, has_pot_u_pa = _summarize_paid(paid_u_pa)
                if urg_u_pa and cost_u_pa > gold and cost_u_pa <= gold + u_gold_pa:
                    tight_def_pa = cost_u_pa - gold
                    if tight_def_pa < hard_def_pa:
                        tight_pk_pa = pick_blizzard_cash_unlock_gifts(
                            state, tight_def_pa, allow_ppa_mixed=False, require_full_cover=True
                        )
                        if tight_pk_pa:
                            tg_pa = sum(int(g["gold_gain"]) for g in tight_pk_pa)
                            tc_pa = sum(max(1, int(g.get("count", 1) or 1)) for g in tight_pk_pa)
                            paid_t_pa, details_t_pa = _call_plan_paid_with_details(
                                dict(state, gold=gold + tg_pa),
                                store_items,
                                scored_cmds=scored_cmds,
                                sched_ctx=sched_ctx,
                                strategy=strategy,
                                eff_mates_now=eff_mates_now,
                                best_cmd=best_cmd,
                                free_prior_qty=free_prior_qty + tc_pa,
                            )
                            urg_t_pa, cost_t_pa, has_pot_t_pa = _summarize_paid(paid_t_pa)
                            if urg_t_pa and cost_t_pa > gold and cost_t_pa <= gold + tg_pa:
                                picked_pa, u_gold_pa, u_cnt_pa, paid_u_pa, details_u_pa, cost_u_pa, has_pot_u_pa = (
                                    tight_pk_pa, tg_pa, tc_pa, paid_t_pa, details_t_pa, cost_t_pa, has_pot_t_pa
                                )
                    res_floor_pa = gold_reserve + (0 if has_pot_u_pa else pot_reserve)
                    rem_res_def_pa = res_floor_pa - (gold + u_gold_pa - cost_u_pa)
                    if rem_res_def_pa > 0:
                        extra_pa = pick_blizzard_cash_unlock_gifts(
                            state,
                            rem_res_def_pa,
                            allow_ppa_mixed=False,
                            require_full_cover=False,
                            exclude_ids={int(g["id"]) for g in picked_pa},
                        )
                        if extra_pa:
                            picked_pa = picked_pa + extra_pa
                            u_gold_pa = sum(int(g["gold_gain"]) for g in picked_pa)
                            u_cnt_pa = sum(max(1, int(g.get("count", 1) or 1)) for g in picked_pa)
                            paid_u_pa, details_u_pa = _call_plan_paid_with_details(
                                dict(state, gold=gold + u_gold_pa),
                                store_items,
                                scored_cmds=scored_cmds,
                                sched_ctx=sched_ctx,
                                strategy=strategy,
                                eff_mates_now=eff_mates_now,
                                best_cmd=best_cmd,
                                free_prior_qty=free_prior_qty + u_cnt_pa,
                            )
                    return _to_free_entries(picked_pa), paid_u_pa, u_gold_pa, details_u_pa

    # 场景 A2：纯送钱礼不足且货架含 31208 吃 PPA 混合礼时，严格仅针对「非早清槽刚需急买项」的真实硬缺口拆封 31208，
    # 严禁将岚山周中提前清槽属性货的金额并入 31208 拆包缺口！
    if pool_all > pool_pure:
        state_exp = dict(state, gold=gold + pool_all)
        paid_exp = plan_weekday_paid_shop_items(
            state_exp,
            store_items,
            scored_cmds=scored_cmds,
            sched_ctx=sched_ctx,
            strategy=strategy,
            eff_mates_now=eff_mates_now,
            best_cmd=best_cmd,
            free_prior_qty=free_prior_qty,
        )
        urg_exp, _, _ = _summarize_paid(paid_exp)
        non_drain_cost_exp = sum(
            int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1))
            for x in urg_exp
            if not x.get("arashi_early_drain")
        )
        if urg_exp and non_drain_cost_exp > gold:
            hard_def = non_drain_cost_exp - gold
            picked = pick_blizzard_cash_unlock_gifts(
                state, hard_def, allow_ppa_mixed=True, require_full_cover=True
            )
            if picked:
                u_gold = sum(int(g["gold_gain"]) for g in picked)
                u_cnt = sum(max(1, int(g.get("count", 1) or 1)) for g in picked)
                paid_u, details_u = _call_plan_paid_with_details(
                    dict(state, gold=gold + u_gold),
                    store_items,
                    scored_cmds=scored_cmds,
                    sched_ctx=sched_ctx,
                    strategy=strategy,
                    eff_mates_now=eff_mates_now,
                    best_cmd=best_cmd,
                    free_prior_qty=free_prior_qty + u_cnt,
                )
                urg_u, cost_u, has_pot_u = _summarize_paid(paid_u)
                non_drain_cost_u = sum(
                    int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1))
                    for x in urg_u
                    if not x.get("arashi_early_drain")
                )
                if urg_u and non_drain_cost_u > gold and cost_u <= gold + u_gold:
                    tight_def = non_drain_cost_u - gold
                    if tight_def < hard_def:
                        tight_picked = pick_blizzard_cash_unlock_gifts(
                            state, tight_def, allow_ppa_mixed=True, require_full_cover=True
                        )
                        if tight_picked:
                            tg = sum(int(g["gold_gain"]) for g in tight_picked)
                            tc = sum(max(1, int(g.get("count", 1) or 1)) for g in tight_picked)
                            paid_t, details_t = _call_plan_paid_with_details(
                                dict(state, gold=gold + tg),
                                store_items,
                                scored_cmds=scored_cmds,
                                sched_ctx=sched_ctx,
                                strategy=strategy,
                                eff_mates_now=eff_mates_now,
                                best_cmd=best_cmd,
                                free_prior_qty=free_prior_qty + tc,
                            )
                            urg_t, cost_t, has_pot_t = _summarize_paid(paid_t)
                            non_drain_cost_t = sum(
                                int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1))
                                for x in urg_t
                                if not x.get("arashi_early_drain")
                            )
                            if urg_t and non_drain_cost_t > gold and cost_t <= gold + tg:
                                picked, u_gold, u_cnt, paid_u, details_u, cost_u, has_pot_u = (
                                    tight_picked, tg, tc, paid_t, details_t, cost_t, has_pot_t
                                )
                    # 领完硬缺口后若仍压穿留金底线，尝试再拆最小量纯送钱礼（绝不动 31208）
                    res_floor_u = gold_reserve + (0 if has_pot_u else pot_reserve)
                    rem_res_def = res_floor_u - (gold + u_gold - cost_u)
                    if rem_res_def > 0 and pool_pure > 0:
                        extra_pure = pick_blizzard_cash_unlock_gifts(
                            state,
                            rem_res_def,
                            allow_ppa_mixed=False,
                            require_full_cover=False,
                            exclude_ids={int(g["id"]) for g in picked},
                        )
                        if extra_pure:
                            picked = picked + extra_pure
                            u_gold = sum(int(g["gold_gain"]) for g in picked)
                            u_cnt = sum(max(1, int(g.get("count", 1) or 1)) for g in picked)
                            paid_u, details_u = _call_plan_paid_with_details(
                                dict(state, gold=gold + u_gold),
                                store_items,
                                scored_cmds=scored_cmds,
                                sched_ctx=sched_ctx,
                                strategy=strategy,
                                eff_mates_now=eff_mates_now,
                                best_cmd=best_cmd,
                                free_prior_qty=free_prior_qty + u_cnt,
                            )
                    return _to_free_entries(picked), paid_u, u_gold, details_u

    # 场景 B：破留金底线缺口（仅动纯送钱礼 31056/31057 → 30015..30021，绝不动 31208 混合 PPA 礼）
    if pool_pure > 0:
        urg_base, cost_base, has_pot_base = _summarize_paid(paid_base)
        if urg_base:
            res_floor_b = gold_reserve + (0 if has_pot_base else pot_reserve)
            res_def_b = res_floor_b - (gold - cost_base)
            if res_def_b > 0 or any(bool(x.get("breaks_reserve")) for x in urg_base):
                picked_b = pick_blizzard_cash_unlock_gifts(
                    state, max(1, res_def_b), allow_ppa_mixed=False, require_full_cover=False
                )
                if picked_b:
                    u_gold_b = sum(int(g["gold_gain"]) for g in picked_b)
                    u_cnt_b = sum(max(1, int(g.get("count", 1) or 1)) for g in picked_b)
                    paid_u_b, details_u_b = _call_plan_paid_with_details(
                        dict(state, gold=gold + u_gold_b),
                        store_items,
                        scored_cmds=scored_cmds,
                        sched_ctx=sched_ctx,
                        strategy=strategy,
                        eff_mates_now=eff_mates_now,
                        best_cmd=best_cmd,
                        free_prior_qty=free_prior_qty + u_cnt_b,
                    )
                    if _summarize_paid(paid_u_b)[0]:
                        return _to_free_entries(picked_b), paid_u_b, u_gold_b, details_u_b
        else:
            paid_pure = plan_weekday_paid_shop_items(
                dict(state, gold=gold + pool_pure),
                store_items,
                scored_cmds=scored_cmds,
                sched_ctx=sched_ctx,
                strategy=strategy,
                eff_mates_now=eff_mates_now,
                best_cmd=best_cmd,
                free_prior_qty=free_prior_qty,
            )
            urg_p, cost_p, has_pot_p = _summarize_paid(paid_pure)
            if urg_p and cost_p <= gold:
                res_floor_p = gold_reserve + (0 if has_pot_p else pot_reserve)
                res_def_p = max(1, res_floor_p - (gold - cost_p))
                picked_p = pick_blizzard_cash_unlock_gifts(
                    state, res_def_p, allow_ppa_mixed=False, require_full_cover=False
                )
                if picked_p:
                    u_gold_p = sum(int(g["gold_gain"]) for g in picked_p)
                    u_cnt_p = sum(max(1, int(g.get("count", 1) or 1)) for g in picked_p)
                    paid_u_p, details_u_p = _call_plan_paid_with_details(
                        dict(state, gold=gold + u_gold_p),
                        store_items,
                        scored_cmds=scored_cmds,
                        sched_ctx=sched_ctx,
                        strategy=strategy,
                        eff_mates_now=eff_mates_now,
                        best_cmd=best_cmd,
                        free_prior_qty=free_prior_qty + u_cnt_p,
                    )
                    if _summarize_paid(paid_u_p)[0]:
                        return _to_free_entries(picked_p), paid_u_p, u_gold_p, details_u_p

    return [], paid_base, 0, details_base


def format_weekday_shop_tip(state: dict, best_ev: float = None, strategy: dict = None, scored_cmds: list = None):
    """在平时训练回合 (round_type = 1)，结合下一回合固定回体事件前瞻与商店0金福利/体力药/同心护符/器材指导教程/神之庇佑等道具生成参谋提醒。"""
    strategy = resolve_turn_strategy(strategy, state)
    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    wk_heal_note = sched_ctx.get("weekday_heal_note", "")
    wk_next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r = sched_ctx.get("exp_round", state.get("exp_round", 1))

    store_items = [it for it in state.get("store_items", []) if is_store_item_buyable(it)]
    ps = state.get("ps", 130)
    gold = state.get("gold", 0)
    active_states = state.get("active_states", set())
    state_rounds = state.get("state_rounds", {})

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    best_cmd = best_train["cmd"] if best_train else {}
    mate_cnt = best_cmd.get("mate_count", 0) + (1 if cmd_has_companion_npc(best_cmd, state) else 0)
    mate_ids = best_cmd.get("mate_ids", [])
    lineup_all = set(state.get("teammate_char_ids", [])) | ({state["main_char_id"]} if state.get("main_char_id") else set())
    has_pull = (1046 in lineup_all) or (1035 in lineup_all) or (1046 in mate_ids) or (1035 in mate_ids)
    eff_mates_now = (mate_cnt + (0.9 if has_pull and best_cmd.get("mate_count", 0) < 4 else 0.0)) if mate_cnt > 0 else 0.0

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
            is_pre_rf_t = is_bliz_weekday_pre_refresh_eve(state, exp_r)
            if is_pre_rf_t:
                free_nms_t: list[str] = []
                for it_f in rec_free_items_t:
                    iid_f = int(it_f.get("id", 0) or 0)
                    price_f = int(it_f.get("price", 0) or 0)
                    if is_shirakami_special_store_item(iid_f, price_f, state)[0]:
                        free_nms_t.append(resolve_shirakami_store_item_name(iid_f, price_f, state, fallback_free="白神0金特供"))
                    else:
                        mf = get_store_item_meta(iid_f, state)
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
                    mf = get_store_item_meta(iid_f, state) or {}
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

        # 动态缺钱提前解封送钱礼 + 平日付费商店规划统一走单源缓存，彻底消除双跑 plan_weekday_paid_shop_items
        free_prior_qty_tip = sum(
            qty_f
            for qty_f in (int(calc_recommended_free_store_qty(it_f, state) or 0) for it_f in rec_free_items_t)
            if qty_f > 0
        )
        _unlock_items_tip, _, _unlock_gold_tip, plan_details = resolve_weekday_cash_unlock_plan(
            state,
            store_items,
            scored_cmds=scored_cmds,
            sched_ctx=sched_ctx,
            strategy=strategy,
            eff_mates_now=eff_mates_now,
            best_cmd=best_cmd,
            free_prior_qty=free_prior_qty_tip,
            return_details=True,
        )
        if _unlock_items_tip:
            _u_nms_t = [
                f"{u['name']}×{u['count']}" if int(u.get("count", 1) or 1) > 1 else str(u["name"])
                for u in _unlock_items_tip
            ]
            tips.append(f"🎁先领0金【{' / '.join(_u_nms_t)}】(凑钱急买)")
        if plan_details is None:
            state_shop_eff = dict(state, gold=gold + _unlock_gold_tip) if _unlock_gold_tip > 0 else state
            free_prior_qty_eff = free_prior_qty_tip + sum(
                max(1, int(u.get("count", 1) or 1)) for u in _unlock_items_tip
            )
            _, plan_details = plan_weekday_paid_shop_items(
                state_shop_eff,
                store_items,
                scored_cmds=scored_cmds,
                sched_ctx=sched_ctx,
                strategy=strategy,
                eff_mates_now=eff_mates_now,
                best_cmd=best_cmd,
                free_prior_qty=free_prior_qty_eff,
                return_details=True,
            )

        # 1.5 正期望随机金币商品（大乐透 31047 / 1121）
        for lot_t in plan_details["lotteries"]:
            tips.append(
                f"🎰必买【{lot_t['name']}({lot_t['price']}金·{lot_t['gold_min']}~{lot_t['gold_max']}金·{lot_t['tag']})】"
            )

        # 2. 望月/克拉丽丝精力被动门槛买药优先提醒 + 常规低体药水 / 明日刷店囤药
        pot_adv = plan_details["pot_adv"]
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
                        key=lambda pair: stamina_item_upgrade_sort_key(
                            int(pair[1].get("id", 0) or 0), state, pair[0]
                        ),
                    )
                    pick_iid = int(pick_bi.get("id", 0) or 0)
                    pick_meta = get_store_item_meta(pick_iid, state) or {}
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
            elif pot["is_gamble"] and pot_adv.get("zf_fallback_name"):
                zf_fb_nm = str(pot_adv["zf_fallback_name"])
                zf_fb_p = int(pot_adv.get("zf_fallback_price", 0) or 0)
                tips.append(
                    f"⚡先赌商店【{pot_nm}({st_gain_str}/{pot_price_disp}金{upg_step_note}{res_warn})】救训，未中再补【🔰{zf_fb_nm}({zf_fb_p}金)】"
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
            ref_pot = plan_details["ref_pot"]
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
                        key=lambda pair: stamina_item_upgrade_sort_key(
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

        # 3. 持续回合增益 Buff（按规划器已选详单渲染）
        for bd in plan_details["buffs"]:
            subcat = bd["subcat"]
            if subcat == "teammate_emoji":
                meta = bd["meta"]
                price = bd["price"]
                cov_trains = bd["cov_trains"]
                em = bd["em"]
                if em["level"] == "必买":
                    now_s = f"，本训即+{em['now_bonus']}属性" if em["now_bonus"] > 0 else ""
                    tips.append(f"🛒必买【🧧{meta['name']}({price}金)】(5天覆{cov_trains}训全队友表情+5%{now_s}/总约+{em['est_ev']:.0f}EV)")
                elif em["level"] == "推荐":
                    tips.append(f"🛒推荐买【🧧{meta['name']}({price}金)】(覆{cov_trains}训多人表情+5%，本训+{em['now_bonus']}属性)")
            elif subcat in ("equip_boost_ps", "equip_boost_free"):
                meta = bd["meta"]
                price = bd["price"]
                days = bd["days"]
                eb = bd["eb"]
                if subcat == "equip_boost_ps":
                    tips.append(
                        f"🛒{eb['level']}【{eb['icon']}{meta['name']}({price}金)】({days}天覆{eb['cov_trains']}训暴击加成，本训面板即+{eb['now_boost']})"
                    )
                else:
                    tips.append(
                        f"🛒推荐买【{eb['icon']}{meta['name']}({price}金)】({days}天覆{eb['cov_trains']}训暴击+{eb['now_boost']}且不加耗体)"
                    )
            elif subcat == "ps_discount":
                meta = bd["meta"]
                price = bd["price"]
                cov_trains = bd["cov_trains"]
                disc_pct = bd["disc_pct"]
                per_save = bd["per_save"]
                tot_save_disp = (
                    int(bd["real_save"])
                    if bd.get("real_save") is not None
                    else cov_trains * per_save
                )
                arashi_opp_ps_tip = float(bd.get("arashi_opp", 0.0) or 0.0)
                ps_net_ev_tip = bd.get("ps_net_ev")
                overflow_soon = wk_next_heal >= 30 and ps >= 110
                lbl = "必买" if (disc_pct >= 60 and cov_trains >= 3 and not overflow_soon) else "高性价比"
                arashi_net_s = (
                    f"·扣岚山槽净+{ps_net_ev_tip:.0f}EV"
                    if (arashi_opp_ps_tip > 0.0 and ps_net_ev_tip is not None)
                    else ""
                )
                tips.append(f"🛒{lbl}【🔥{meta['name']}({price}金)】(覆{cov_trains}训省{disc_pct}%体力≈+{tot_save_disp}体{arashi_net_s})")
            elif subcat == "zero_fail":
                zf_adv = bd["zf_adv"]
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

        # 4. 全器材熟练度提升道具（按规划器已选详单渲染）
        bond_d = plan_details["bond"]
        if bond_d is not None:
            best_it = bond_d["item"]
            meta = bond_d["meta"]
            best_adv = bond_d["adv"]
            best_b = best_adv["b_info"]
            cnt_b = int(bond_d.get("count", 1) or 1)
            cnt_b_s = f"×{cnt_b}" if cnt_b > 1 else ""
            ar_d = float(best_adv.get("arashi_delta_ev", 0.0) or 0.0)
            ar_sfx = f"·连补+{ar_d:.0f}" if ar_d >= 3.0 else ""
            if best_adv["level"] == "必买":
                tips.append(f"🔥商店【{meta['name']}{cnt_b_s}({best_it['price']}金 EV:{best_b['ev']:.0f}·{best_b['tag']}{ar_sfx})】必买")
            else:
                tips.append(f"🔧商店【{meta['name']}{cnt_b_s}({best_it['price']}金 EV:{best_b['ev']:.0f}·{best_b['tag']}{ar_sfx})】高性价比")

        # 5. 平日训练设施升级书（按规划器已选详单渲染）
        fac_d = plan_details["facility"]
        if fac_d is not None:
            best_fit = fac_d["item"]
            meta_f = fac_d["meta"]
            best_fadv = fac_d["adv"]
            best_f = best_fadv["f_info"]
            cnt_f = int(fac_d.get("count", 1) or 1)
            cnt_f_s = f"×{cnt_f}" if cnt_f > 1 else ""
            tips.append(
                f"📈商店【{meta_f['name']}{cnt_f_s}({best_fit['price']}金 EV:{best_f['ev']:.0f}·{best_f['tag']}·净+{best_fadv['net_ev']:.0f}EV)】{best_fadv['level']}"
            )

        # 6. 商店流平日 / 雪原刷店前夜高性价比属性货与白神 2★ 特殊商品（按规划器实际选中组合渲染）
        stat_sec = plan_details["stat_section"]
        if stat_sec is not None:
            is_ref_d = bool(stat_sec.get("is_refresh_day"))
            ref_tag = "·刷店前" if is_ref_d else ""
            st_pfx = "刷店前" if is_ref_d else ""
            for st_entry in stat_sec["items"]:
                bs = st_entry["cand"]
                cnt_s = int(st_entry.get("count", 1) or 1)
                cnt_sfx = f"×{cnt_s}" if cnt_s > 1 else ""
                tips.append(
                    f"🛍️{st_pfx}{bs['level']}【{clean_store_item_display_name(bs['name'])}{cnt_sfx}({bs['price']}金 EV:{bs['ev']:.0f}·{bs['tag']}·净+{bs['net_ev']:.0f}EV{ref_tag})】"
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
        free_u_rf = [
            f"{x['name']}×{x['count']}" if int(x.get("count", 1) or 1) > 1 else x["name"]
            for x in items if x["kind"] == "free_urgent" and not x.get("cash_unlock")
        ]
        free_u_cash = [
            f"{x['name']}×{x['count']}" if int(x.get("count", 1) or 1) > 1 else x["name"]
            for x in items if x["kind"] == "free_urgent" and x.get("cash_unlock")
        ]
        free_n = [
            f"{x['name']}×{x['count']}" if int(x.get("count", 1) or 1) > 1 else x["name"]
            for x in items if x["kind"] == "free"
        ]
        if free_u_rf:
            shop_alerts.append(f"⚠️ 刷店前领0金：{' / '.join(free_u_rf)}")
        elif free_u_cash:
            shop_alerts.append(f"🎁 先领0金凑钱：{' / '.join(free_u_cash)}")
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
            if x["kind"] in ("gold_arb", "buff", "bond", "facility", "special", "stat"):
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


def _build_weekday_shop_items_cache_key(
    state: dict,
    scored_cmds: Optional[list],
    strategy: Optional[dict],
):
    try:
        st_sig = tuple(
            (k, _freeze_weekday_cache_val(v))
            for k, v in sorted(state.items())
            if isinstance(k, str)
            and not k.startswith("_")
            and k not in _WEEKDAY_CACHE_SKIP_STATE_KEYS
        )
        return (
            id(resolve_weekday_cash_unlock_plan),
            id(plan_weekday_paid_shop_items),
            id(order_items_for_arashiyama_restock),
            id(cap_upgradeable_stamina_buys_for_step),
            st_sig,
            _freeze_weekday_cache_val(scored_cmds),
            _freeze_weekday_cache_val(strategy),
        )
    except Exception:
        return None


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
    strategy = resolve_turn_strategy(strategy, state)

    items_cache_key = _build_weekday_shop_items_cache_key(state, scored_cmds, strategy)
    if items_cache_key is not None:
        cached_items = _WEEKDAY_SHOP_ITEMS_CACHE.get(items_cache_key)
        if cached_items is not None:
            return [dict(x) for x in cached_items]

    out: list[dict] = []
    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    exp_r = sched_ctx.get("exp_round", state.get("exp_round", 1))
    gold = int(state.get("gold", 0) or 0)

    # 1. 0 金免费品（按游戏内干净原名逐件列出；雪原刷店前夜标 free_urgent）
    rec_free_items = [
        it for it in store_items
        if is_recommended_free_store_item(it, state) and not is_blizzard_deferred_free_gift(it, state)
    ]
    is_pre_rf = is_bliz_weekday_pre_refresh_eve(state, exp_r)
    for it_f in rec_free_items:
        iid_f = int(it_f.get("id", 0) or 0)
        price_f = int(it_f.get("price", 0) or 0)
        rec_qty_f = calc_recommended_free_store_qty(it_f, state)
        if rec_qty_f <= 0:
            continue
        if is_shirakami_special_store_item(iid_f, price_f, state)[0]:
            nm_f = resolve_shirakami_store_item_name(iid_f, price_f, state, fallback_free="白神强力商品")
        else:
            mf = get_store_item_meta(iid_f, state)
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
    mate_cnt = best_cmd.get("mate_count", 0) + (1 if cmd_has_companion_npc(best_cmd, state) else 0)
    mate_ids = best_cmd.get("mate_ids", [])
    lineup_all = set(state.get("teammate_char_ids", [])) | (
        {state["main_char_id"]} if state.get("main_char_id") else set()
    )
    has_pull = (1046 in lineup_all) or (1035 in lineup_all) or (1046 in mate_ids) or (1035 in mate_ids)
    eff_mates_now = (mate_cnt + (0.9 if has_pull and best_cmd.get("mate_count", 0) < 4 else 0.0)) if mate_cnt > 0 else 0.0

    free_prior_qty = sum(max(1, int(x.get("count", 1) or 1)) for x in out)
    unlocked_free, paid_items, _ = resolve_weekday_cash_unlock_plan(
        state,
        store_items,
        scored_cmds=scored_cmds,
        sched_ctx=sched_ctx,
        strategy=strategy,
        eff_mates_now=eff_mates_now,
        best_cmd=best_cmd,
        free_prior_qty=free_prior_qty,
    )
    # 解封出的送钱红包置顶排在付费买单之前（①先领红包 → ②买急件）
    out = unlocked_free + out + paid_items
    has_early_drain = any(bool(x.get("arashi_early_drain")) for x in paid_items)

    ordered_items = order_items_for_arashiyama_restock(
        out,
        state,
        strategy=strategy,
        avail_gold=gold,
        is_final=False,
        arashi_early_drain=has_early_drain,
    )
    final_items = cap_upgradeable_stamina_buys_for_step(
        ordered_items, state, is_final=False, entry_style="weekday"
    )
    if items_cache_key is not None:
        if len(_WEEKDAY_SHOP_ITEMS_CACHE) >= _WEEKDAY_SHOP_ITEMS_CACHE_MAX:
            _WEEKDAY_SHOP_ITEMS_CACHE.pop(next(iter(_WEEKDAY_SHOP_ITEMS_CACHE)))
        _WEEKDAY_SHOP_ITEMS_CACHE[items_cache_key] = [dict(x) for x in final_items]
    return final_items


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

    for x in items:
        k = x["kind"]
        if k == "gold_arb":
            alerts.append(f"🎰 {x['name']}({int(x['price'])}金)")
        elif k == "buff":
            res_s = f"({x['note']})" if (x.get("breaks_reserve") and x.get("note")) else ""
            alerts.append(f"🛒 {x['name']}{res_s}")
        elif k in ("bond", "facility"):
            cnt = max(1, int(x.get("count", 1) or 1))
            cnt_s = f"×{cnt}" if cnt > 1 else ""
            alerts.append(f"🛒 {x['name']}{cnt_s}({int(x['price']) * cnt}金)")
        elif k in ("special", "stat"):
            cnt = max(1, int(x.get("count", 1) or 1))
            cnt_s = f"×{cnt}" if cnt > 1 else ""
            p_val = int(x["price"]) * cnt
            p_txt = "原30折0" if (k == "special" and p_val == 0) else ("折0金" if p_val == 0 else f"{p_val}金")
            alerts.append(f"🛍️ {x['name']}{cnt_s}({p_txt})")

    return " · ".join(alerts)
