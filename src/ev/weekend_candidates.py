#!/usr/bin/env python3
"""
ev/weekend_candidates.py — 周末公园/小游戏/扭蛋/打工行动候选生成器（DAG L6）。
"""

from __future__ import annotations

import math
from typing import Optional

from coach_catalogs import BLIZZARD_WEEKEND_OPTIONS, GASHAPON_CFG_NOTES
from edu_state_machine import infer_exp_round, is_blizzard_chapter

from .primitives import (
    calc_blizzard_heavy_work_upgrade_ev,
    calc_blizzard_master_teammate_insurance_ev,
    calc_stat_gain_ev,
    estimate_gasha_whistle_gain,
    get_active_nightly_ps_regen,
    infer_blizzard_gasha_tier_bucket,
    resolve_blizzard_gasha_effective_entry,
    resolve_gasha_extra_ps_cap,
    resolve_gasha_upgrade_tier,
    sort_minigames_for_ui,
)
from .strategy import (
    build_lineup_talent_readers,
    calc_gacha_lineup_profile,
    calc_minigame_lineup_profile,
    calc_nogami_weekday_gasha_mult,
    fast_strategy_archetype,
    get_passive_sat_allowance,
)
from .facility import calc_shop_facility_book_p5_ev, resolve_effective_focus_levels
from .keep_gold import calc_keep_gold_ev
from .gacha import calc_gasha_instant_gold, calc_gashapon_dynamic_ev, calc_minigame_dynamic_ev


def build_weekend_action_candidates(state: dict, strategy: dict, ctx: dict, shop_ctx: dict) -> dict:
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
    arch_key_cand, _, _ = fast_strategy_archetype(strategy)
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
    plan_shop_inv_and_pot = shop_ctx["plan_shop_inv_and_pot"]

    # 2. 评估今日 6号建筑·扭蛋机 (#1~#3) 的精确动态 EV（按扣除金币机会成本后的净收益 net_ev 优选）
    # 单卡净 EV 的金币机会成本：与路线总分共用「先扣本周计划扫货投资 + 岚山连补、再算留金折线」的真实边际现金价值
    # eff_gold_val(g) = plan_shop_investments(g)["ev"] + keep_gold_ev(g - cost)，
    # 消除高现金未逛店时错用溢仓尾段斜率导致单卡净 EV 虚高（买完商店后暴跌）的口径割裂；
    # 货架已空或野上平日出行/特惠扭蛋/连抽弹窗时自动退化为原 keep_gold_ev。
    use_shop_aware_gold = not (
        is_final_single_weekend
        or bool(ctx.get("is_weekday_outing", False))
        or bool(ctx.get("is_special_event_gasha", False))
        or bool(ctx.get("is_gasha_continue", False))
    )
    _eff_gold_val_cache: dict[int, float] = {}

    def eff_gold_val(g_amt: float) -> float:
        g_i = max(0, int(round(float(g_amt))))
        if not use_shop_aware_gold:
            return float(keep_gold_ev(g_i))
        cached = _eff_gold_val_cache.get(g_i)
        if cached is not None:
            return cached
        inv_g = plan_shop_investments(g_i, extra_gold_after=0)
        rem_g = max(0, g_i - int(inv_g["cost"]))
        val_g = float(inv_g["ev"]) + float(keep_gold_ev(rem_g))
        _eff_gold_val_cache[g_i] = val_g
        return val_g

    def gold_opp_cost(price: int) -> float:
        if is_final_single_weekend or price <= 0:
            return 0.0
        g_now = max(float(gold), float(price))
        return round(eff_gold_val(g_now) - eff_gold_val(g_now - price), 1)

    scored_gashapon = []
    refreshed_s2_waka = bool(state.get("gasha_refreshed_in_session")) and bool(gasha_profile.get("has_waka_s2"))
    _, lineup_set_cand, _, _, _, _lv7_cand = build_lineup_talent_readers(state)
    _WOYUN_LV_CAND = {1: 0.25, 2: 0.27, 3: 0.30, 4: 0.40, 5: 0.50, 6: 0.53, 7: 0.55}
    p_woyun_cand = _WOYUN_LV_CAND[_lv7_cand(1033)] if 1033 in lineup_set_cand else 0.0
    _GOLD_RAINBOW_BASE_IDS = {
        3, 16, 17, 18, 19, 20, 21, 52, 53, 54, 55, 56, 57,
        104, 105, 30057, 106, 113, 114, 115, 116, 117, 118, 1127, 10143, 10144,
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
        blz_base_id, eff_vis_ovr, is_unknown_cfg = resolve_blizzard_gasha_effective_entry(
            cid, state, call_vis_ovr, trans_id_list=g_trans_ids
        )
        eff_cid_tier = blz_base_id if blz_base_id is not None else cid
        base_cid, upg_tier = resolve_gasha_upgrade_tier(eff_cid_tier, eff_vis_ovr)
        price = g["price"]
        total_mates = g["mates"]
        g_meta_c = GASHAPON_CFG_NOTES.get(base_cid) or {}
        _, tier_ico_c, _ = infer_blizzard_gasha_tier_bucket(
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
        g_cap_after = max(1, ps_cap + (0 if is_unknown_cfg else resolve_gasha_extra_ps_cap(base_cid, upg_tier, eff_vis_ovr)))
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
                        eff_flvs = resolve_effective_focus_levels(state)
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
                        if is_blz_gacha_fac:
                            # 雪原铁律：驻留队友固定 +10 与大师队友战力保险绝不吃扭蛋倍率，扣出后再加回防虚高
                            _props_c = state.get("props") or {}
                            _pmax_c = state.get("prop_max") or {}
                            _open_d_c = sum(1 for k in range(101, 107) if _props_c.get(k, 200) < _pmax_c.get(k, 1600))
                            _mate_fixed_c = total_mates * round(10.0 * (_open_d_c / 6.0) + 1.0, 1)
                            _bkt_c, _, _ = infer_blizzard_gasha_tier_bucket(price, state, base_cid=base_cid, g_meta=g_meta_c)
                            _ins_fixed_c = (
                                calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=_bkt_c, strategy=strategy)
                                if g_ps >= 0
                                else 0.0
                            )
                            _unscaled_c = min(max(0.0, non_fac_part), _mate_fixed_c + _ins_fixed_c)
                            _hero_stat_c = non_fac_part - _unscaled_c
                            scaled_non_fac = (_hero_stat_c * eff_m_g + _unscaled_c) if _hero_stat_c > 0.0 else non_fac_part
                        else:
                            scaled_non_fac = (non_fac_part * eff_m_g) if non_fac_part > 0.0 else non_fac_part
                        g_ev = round(scaled_non_fac + fac_boost, 1)
                    else:
                        if is_blizzard_chapter(state):
                            _props_c = state.get("props") or {}
                            _pmax_c = state.get("prop_max") or {}
                            _open_d_c = sum(1 for k in range(101, 107) if _props_c.get(k, 200) < _pmax_c.get(k, 1600))
                            _mate_fixed_c = total_mates * round(10.0 * (_open_d_c / 6.0) + 1.0, 1)
                            _bkt_c, _, _ = infer_blizzard_gasha_tier_bucket(price, state, base_cid=base_cid, g_meta=g_meta_c)
                            _ins_fixed_c = (
                                calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=_bkt_c, strategy=strategy)
                                if g_ps >= 0
                                else 0.0
                            )
                            _unscaled_c = min(max(0.0, g_ev), _mate_fixed_c + _ins_fixed_c)
                            _hero_stat_c = g_ev - _unscaled_c
                            g_ev = round(_hero_stat_c * eff_m_g + _unscaled_c, 1)
                        else:
                            g_ev = round(g_ev * eff_m_g, 1)
            elif ctx.get("is_weekday_outing"):
                nogami_m = calc_nogami_weekday_gasha_mult(state)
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
            gold_delta_ev = eff_gold_val(g_base_now - price + g_inst_gold) - eff_gold_val(g_base_now)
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
    best_gasha_w_gain = estimate_gasha_whistle_gain(int(best_gasha["cfg_id"]), state) if best_gasha else 0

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
        _wh_cnt_raw = _wh_stat_src.get("work_cnt")
        if _wh_cnt_raw is None:
            _wh_cnt_raw = _wh_src.get("work_cnt")
        _wh_lvl_raw = _wh_stat_src.get("work_level")
        if _wh_lvl_raw is None:
            _wh_lvl_raw = _wh_src.get("work_level")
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
            "work_cnt": int(_wh_cnt_raw) if _wh_cnt_raw is not None else None,
            "work_level": int(_wh_lvl_raw) if _wh_lvl_raw is not None else None,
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
    # 实机日志核销 (edu_weekend_activity_data.work_effect)：
    # - 老东部 ch5：急招(status==4)时小费同样同步翻倍(30->60，实收 220+60=280 金)，客户端预估字段 tips_gold 仍报未翻倍基数(20/30)；
    # - 雪原 ch6/ch7（23/23 次跨 5 份大日志实锤）：0 次哑火，100% 必出至少 1× 面板 tips_gold（含急招 base=260 实出 30/60），
    #   且频繁出 2×/3×/5× 暴击（Lv1 均 40g / Lv2 均 106.7g / Lv3 均 100.0g）；故雪原将保底 1× tips_gold 并入保底到手现金，
    #   额外暴击期望按保守 +0.35×(轻/Lv1) / +0.50×(Lv2+/tips>=40) 折入 tip_ev，严保老东部 ch5 零漂移。
    wl_tips_urg = wl_tips * 2 if ((not is_bliz_cand) and wl_urgent and wl_tips <= 25) else wl_tips
    wh_tips_urg = wh_tips * 2 if ((not is_bliz_cand) and wh_urgent and wh_tips <= 40) else wh_tips
    wl_guar_tip = wl_tips if is_bliz_cand else 0
    wh_guar_tip = wh_tips if is_bliz_cand else 0

    # 当日保底到手金币 = 面板基础工资(急招已翻倍) + 雪原保底1×小费 + 驻留队友每人固定 +10 金；随机小费/暴击与急招暴富期权计入直接 EV
    # 注意：打工驻留队友的 +10 金已计入 wl_today_gold/wh_today_gold，额外仅触发队友自身默契提升(sub_type=29, 约+4.0 EV/人)
    mate_10_pairs = [
        calc_stat_gain_ev(k, 10, props, prop_max, strategy, round_num, True, rem_trains_now)
        for k in range(101, 107)
    ]
    mate_10_ev_stat = sum(p[0] for p in mate_10_pairs) / 6.0
    mate_10_real = sum(p[1] for p in mate_10_pairs) / 6.0
    mate_stat_10_ev = round(mate_10_ev_stat + 1.0, 1)
    wl_today_gold = wl_base + wl_guar_tip + wl_mates * 10
    wh_today_gold = wh_base + wh_guar_tip + wh_mates * 10
    if is_bliz_cand:
        if is_final_single_weekend:
            bliz_tip_unit_ev = 0.0
            bliz_upg_unit_ev = 0.0
        else:
            gt_tip = state.get("active_gold_task")
            exp_r_tip = infer_exp_round(state)
            gt_active_tip = bool(gt_tip and gt_tip.get("status") == 1 and exp_r_tip <= int(gt_tip.get("deadline_round", 31) or 31))
            if gt_active_tip:
                bliz_tip_unit_ev = gold_keep_unit_ev
                bliz_upg_unit_ev = 0.68 if next_week_trains > 0 else 0.0
            else:
                # 独立于当前 state["gold"] 的固定窗口边际金价，确保满足 PROP-02 预算单调性且对齐商店流/雪灯祭真实金价
                marg_bliz_tip = (
                    calc_keep_gold_ev(280.0, state, strategy=strategy)
                    - calc_keep_gold_ev(120.0, state, strategy=strategy)
                ) / 160.0
                bliz_tip_unit_ev = round(min(1.10, max(gold_keep_unit_ev, marg_bliz_tip)), 3)
                bliz_upg_unit_ev = round(min(0.85, max(0.45, marg_bliz_tip)), 3) if next_week_trains > 0 else 0.0
        wl_crit_mult = 0.35
        wh_crit_mult = 0.50 if wh_tips >= 40 else 0.35
        wl_tip_ev = round(wl_tips * wl_crit_mult * bliz_tip_unit_ev + (8.0 if (wl_urgent and next_week_trains > 0) else 0.0), 1)
        wh_tip_ev = round(wh_tips * wh_crit_mult * bliz_tip_unit_ev + (12.0 if (wh_urgent and next_week_trains > 0) else 0.0), 1)
        # 解析雪原重打工当前累计次数 work_cnt 与剩余周末行动槽位（用于计算 Lv1->Lv2->Lv3 递延复利，仅商店流生效且独立于 state["gold"]）
        if work_heavy.get("work_cnt") is not None:
            wh_cur_cnt = max(0, int(work_heavy["work_cnt"]))
        elif work_heavy.get("work_level") is not None:
            _wlvl_in = int(work_heavy["work_level"])
            wh_cur_cnt = 5 if _wlvl_in >= 3 else (3 if _wlvl_in == 2 else 0)
        else:
            _wh_base_norm = wh_base + (60 if has_work_penalty_447 else 0)
            if wh_tips >= 50 or ((not wh_urgent) and _wh_base_norm >= 180):
                wh_cur_cnt = 5
            elif wh_tips >= 40 or ((not wh_urgent) and _wh_base_norm >= 155):
                wh_cur_cnt = 3
            else:
                wh_cur_cnt = 0
        if is_final_single_weekend or next_week_trains == 0:
            wh_rem_wk_slots = 0
        else:
            _cid_wh = int(state.get("chapter_cfg_id", 7) or 7)
            _wk_day_wh = int(state.get("weekend_day", 1) or 1)
            _rem_this_wk = 2 if ctx.get("is_weekday_outing") else (1 if _wk_day_wh == 1 else 0)
            _rem_fut_wks = max(0, 6 - week_no) * 2 + (1 if (_cid_wh == 6 and week_no <= 6) else 0)
            wh_rem_wk_slots = _rem_this_wk + _rem_fut_wks
    else:
        bliz_tip_unit_ev = gold_keep_unit_ev
        bliz_upg_unit_ev = 0.0
        wh_cur_cnt = 5
        wh_rem_wk_slots = 0
        wl_crit_mult = 0.6
        wh_crit_mult = 0.6
        wl_tip_ev = round(wl_tips_urg * 0.6 * gold_keep_unit_ev + (8.0 if (wl_urgent and next_week_trains > 0) else 0.0), 1)
        wh_tip_ev = round(wh_tips_urg * 0.6 * gold_keep_unit_ev + (12.0 if (wh_urgent and next_week_trains > 0) else 0.0), 1)

    work_arch_add = arch_work_bonus if next_week_trains > 0 else 0.0
    wl_ev_direct = round(wl_mates * 4.0 + (0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev + work_arch_add, 1)

    active_regen_daily_wk, active_regen_rem_wk = get_active_nightly_ps_regen(state)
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
        cnt_offset: int = 0,
        rem_slots_offset: int = 0,
    ) -> float:
        eff_regen = active_regen_tonight if nightly_regen is None else max(0, int(nightly_regen))
        eff_cap_wh = max(ps_cap, int(cap_override or ps_cap), int(start_ps))
        after_wh_ps = min(eff_cap_wh, max(0, start_ps - 25) + eff_regen)
        ps_ev_d = 0.0 if next_week_trains == 0 else v_ps_delta(start_ps, after_wh_ps, extra_w_gain=extra_w_gain, cap_override=cap_override)
        if is_bliz_cand:
            t_ev = round(wh_tips * wh_crit_mult * bliz_tip_unit_ev + (12.0 if (is_urg and next_week_trains > 0) else 0.0), 1)
            upg_ev = calc_blizzard_heavy_work_upgrade_ev(
                wh_cur_cnt + int(cnt_offset),
                max(0, wh_rem_wk_slots + int(rem_slots_offset)),
                bliz_upg_unit_ev,
                arch_key=arch_key_cand,
            )
        else:
            eff_tips = wh_tips_urg if is_urg else wh_tips
            t_ev = round(eff_tips * 0.6 * gold_keep_unit_ev + (12.0 if (is_urg and next_week_trains > 0) else 0.0), 1)
            upg_ev = 0.0
        return round(mates_cnt * 4.0 + (0.0 if next_week_trains == 0 else 4.5) + t_ev + upg_ev + work_arch_add + ps_ev_d, 1)

    wh_ev_direct = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=0, start_ps=ps)

    wl_short_gold = f"+{wl_base + wl_mates * 10}+{wl_guar_tip}金" if (is_bliz_cand and wl_guar_tip > 0) else f"+{wl_today_gold}金"
    wh_short_gold = f"+{wh_base + wh_mates * 10}+{wh_guar_tip}金" if (is_bliz_cand and wh_guar_tip > 0) else f"+{wh_today_gold}金"
    wl_short = f"💼{'🔥急招' if wl_urgent else ''}轻打工({wl_short_gold}" + (f"·👥{wl_mates})" if wl_mates else ")")
    wh_short = f"🔨{'🔥急招' if wh_urgent else ''}重打工(-25体{wh_short_gold}" + (f"·👥{wh_mates})" if wh_mates else ")")
    # 扭蛋流带野上且前期尚未拿到零用钱蛋、资金偏紧时，周末打工标注「留钱给野上」提示攒弹药目的
    if (
        arch_key_cand == "gacha"
        and (not ctx.get("is_weekday_outing"))
        and (not is_final_single_weekend)
        and week_no <= 4
        and bool(gasha_profile.get("has_nogami"))
        and get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False) < 40.0
        and gold < 300
    ):
        wl_short = f"{wl_short}·留钱给野上"
        wh_short = f"{wh_short}·留钱给野上"

    # 周六未打工时，急招状态保留到周日；周六已打工时，周日急招已消耗恢复 1 倍基础工资（且不再享有急招暴富期权）
    sun_wl_keep_gold = wl_base + wl_guar_tip
    sun_wh_keep_gold = wh_base + wh_guar_tip
    sun_wl_keep_lbl = f"+{wl_base}+{wl_guar_tip}金" if (is_bliz_cand and wl_guar_tip > 0) else f"+{sun_wl_keep_gold}金"
    sun_wh_keep_lbl = f"+{wh_base}+{wh_guar_tip}金" if (is_bliz_cand and wh_guar_tip > 0) else f"+{sun_wh_keep_gold}金"
    sun_wl_keep_short = f"💼{'🔥急招' if wl_urgent else ''}轻打工({sun_wl_keep_lbl})"
    sun_wh_keep_short = f"🔨{'🔥急招' if wh_urgent else ''}重打工(-25体{sun_wh_keep_lbl})"
    sun_wl_keep_ev = round((0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev + work_arch_add, 1)
    wl_tip_ev_no_urg = round(
        wl_tips * wl_crit_mult * bliz_tip_unit_ev if is_bliz_cand else (wl_tips * 0.6 * gold_keep_unit_ev),
        1,
    )
    sun_wl_after_work_ev = round((0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev_no_urg + work_arch_add, 1)
    if wl_urgent:
        if has_work_penalty_447:
            sun_wl_after_work_base = max(0, (wl_base + 60) // 2 - 60) if wl_base > 0 else 0
        else:
            sun_wl_after_work_base = wl_base // 2
    else:
        sun_wl_after_work_base = wl_base
    if wh_urgent:
        if has_work_penalty_447:
            sun_wh_after_work_base = max(0, (wh_base + 60) // 2 - 60) if wh_base > 0 else 0
        else:
            sun_wh_after_work_base = wh_base // 2
    else:
        sun_wh_after_work_base = wh_base
    sun_wl_after_work_gold = sun_wl_after_work_base + wl_guar_tip
    sun_wh_after_work_gold = sun_wh_after_work_base + wh_guar_tip
    sun_wh_after_work_lbl = (
        f"+{sun_wh_after_work_base}+{wh_guar_tip}金"
        if (is_bliz_cand and wh_guar_tip > 0)
        else f"+{sun_wh_after_work_gold}金"
    )
    sun_wh_after_work_short = f"🔨重打工(-25体{sun_wh_after_work_lbl})"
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

        after_map = {}
        tier_costs = (30, 40, 50, 60) if gasha_disc else (60, 80, 100, 120)
        for c_tier in tier_costs:
            if sun_morning_gold >= c_tier:
                rem_after_g = sun_morning_gold - c_tier
                inv_rem, pot_rem, _ = plan_shop_inv_and_pot(
                    ps_sun_eff,
                    rem_after_g,
                    base_w_gain=base_w_gain,
                    cap_override=cap_eff,
                    regen_ps_bonus=regen_ps_bonus,
                    exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                    inv_already_bought=inv_already_bought,
                    pot_already_bought=pot_already_bought,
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
        inv_p, pot_l_piv, _ = plan_shop_inv_and_pot(
            ps_sun_eff,
            sun_morning_gold,
            base_w_gain=base_w_gain,
            cap_override=cap_eff,
            regen_ps_bonus=regen_ps_bonus,
            extra_gold_after=sun_work_gold,
            exclude_item_counts=exclude_item_counts,
            note_egg_bought=note_egg_bought,
            inv_already_bought=inv_already_bought,
            pot_already_bought=pot_already_bought,
        )
        rem_end = max(0, sun_morning_gold - inv_p["cost"] - pot_l_piv["cost"]) + sun_work_gold
        end_ps_l_piv = min(cap_eff, int(pot_l_piv["final_ps"]) + regen_ps_bonus)
        sunday_ev = round(
            inv_p["ev"] + pot_l_piv["ev"] + sun_wl_base + keep_gold_ev(rem_end, note_egg_bought=note_egg_bought, end_ps=end_ps_l_piv),
            1,
        )

        # 第 1 周商店 (store_id=8) 跨周日不刷新：周日打完轻打工拿到钱后，下周一仍可买走当周高优商店道具与药水
        if store_persists_after_sun and (not inv_already_bought or not pot_already_bought):
            bud_post_l = sun_morning_gold + sun_work_gold
            inv_post_l, pot_post_l, _ = plan_shop_inv_and_pot(
                ps_sun_eff,
                bud_post_l,
                base_w_gain=base_w_gain,
                cap_override=cap_eff,
                regen_ps_bonus=regen_ps_bonus,
                exclude_item_counts=exclude_item_counts,
                note_egg_bought=note_egg_bought,
                inv_already_bought=inv_already_bought,
                pot_already_bought=pot_already_bought,
            )
            if inv_post_l["cost"] + pot_post_l["cost"] > 0:
                end_ps_post_l = min(cap_eff, int(pot_post_l["final_ps"]) + regen_ps_bonus)
                ev_post_l = round(
                    inv_post_l["ev"]
                    + pot_post_l["ev"]
                    + sun_wl_base
                    + keep_gold_ev(
                        max(0, bud_post_l - inv_post_l["cost"] - pot_post_l["cost"]),
                        note_egg_bought=note_egg_bought,
                        end_ps=end_ps_post_l,
                    ),
                    1,
                )
                if ev_post_l > sunday_ev:
                    sunday_ev = ev_post_l

        # 若周六未打工且保留了急招重打工 (wh_urgent)，周日烂池可直接转急招重打工托底！
        if (not work_consumed) and wh_urgent and ps_sun_eff >= 40 and next_week_trains > 0:
            # 周日重打工后即进下周一刷新商店，必须按「先买药(上限截断) ➔ 再重打工(-25体)」结算终态体力
            inv_h_pre, pot_h_pre, _ = plan_shop_inv_and_pot(
                ps_sun_eff,
                sun_morning_gold,
                base_w_gain=base_w_gain,
                cap_override=cap_eff,
                post_ps_delta=-25,
                regen_ps_bonus=regen_ps_bonus,
                extra_gold_after=sun_wh_keep_gold,
                exclude_item_counts=exclude_item_counts,
                note_egg_bought=note_egg_bought,
                inv_already_bought=inv_already_bought,
                pot_already_bought=pot_already_bought,
                extra_ev_fn=lambda inv_c, _pot_c, _ep: _calc_wh_dir_ev(0, True, extra_w_gain=base_w_gain + inv_c["w_gain"], start_ps=ps_sun_eff, cap_override=cap_eff, rem_slots_offset=-1),
            )
            tot_w_pre = base_w_gain + inv_h_pre["w_gain"]
            rem_h_pre = max(0, sun_morning_gold - inv_h_pre["cost"] - pot_h_pre["cost"]) + sun_wh_keep_gold
            wh_dir_pre = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_pre, start_ps=ps_sun_eff, cap_override=cap_eff, rem_slots_offset=-1)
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
                inv_post_h, pot_post_h, _ = plan_shop_inv_and_pot(
                    max(0, ps_sun_eff - 25),
                    bud_post_h,
                    base_w_gain=base_w_gain,
                    cap_override=cap_eff,
                    regen_ps_bonus=regen_ps_bonus,
                    exclude_item_counts=exclude_item_counts,
                    note_egg_bought=note_egg_bought,
                    inv_already_bought=inv_already_bought,
                    pot_already_bought=pot_already_bought,
                    extra_ev_fn=lambda inv_c, _pot_c, _ep: _calc_wh_dir_ev(0, True, extra_w_gain=base_w_gain + inv_c["w_gain"], start_ps=ps_sun_eff, cap_override=cap_eff, rem_slots_offset=-1),
                )
                tot_w_post = base_w_gain + inv_post_h["w_gain"]
                wh_dir_post = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_post, start_ps=ps_sun_eff, cap_override=cap_eff, rem_slots_offset=-1)
                rem_post_h = max(0, bud_post_h - inv_post_h["cost"] - pot_post_h["cost"])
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
        "sun_wh_after_work_short": sun_wh_after_work_short,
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
        "eff_gold_val": eff_gold_val,
    }
