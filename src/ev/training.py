#!/usr/bin/env python3
"""
ev/training.py — 平日训练指令与休息综合评分、专注双轨标注与周日盲训分布（DAG L6）。
"""

from __future__ import annotations

from typing import Optional

from coach_catalogs import (
    BLIZZARD_LAMP_EQUIP_ID,
    FACILITY_STAT_TOPOLOGY,
    STAT_NAMES,
    TRAIN_NAMES,
    get_active_focus,
    get_equip_pref_stat,
)
from edu_state_machine import get_ps_max, infer_exp_round, is_blizzard_chapter

from .primitives import (
    blizzard_camp_lv3_fri_heal,
    blizzard_is_final_train,
    calc_1200_marginal_weight,
    calc_blizzard_cycle_expected_dppa,
    calc_raw_cap_headroom,
    calc_train_cap_proximity_mult,
    calc_train_fail_penalty,
    calc_wish_accumulate_action_bonus,
    get_blizzard_onsen_r25_ps_req,
    get_days_until_shop_refresh,
    get_remaining_trains,
    get_store_item_meta,
    get_store_potion_effective_ps,
    get_whistle_step,
    has_blizzard_onsen_r25_full_team,
    has_doumeki_in_lineup,
    has_doumeki_star2,
    is_non_crit_equip,
    is_regular_w1_w5_friday,
    is_store_item_buyable,
)
from .strategy import (
    build_turn_context,
    calc_lineup_ps_passive_turn_ev,
    calc_lineup_teammate_ev,
    fast_strategy_archetype,
    get_weekday_gold_reserve,
    resolve_turn_strategy,
)
from .facility import (
    calc_equip_trammel_option_ev,
    calc_facility_compound_option_ev,
    eval_single_card_trammel_gain_ev,
    facility_stat_cap_room_factor,
)
from .stamina import (
    calc_stamina_potential_delta,
    calc_stamina_potential_delta_with_shelf_buffer,
    get_upcoming_schedule_context,
)
from .keep_gold import calc_keep_gold_ev
from .shop_core import (
    can_item_consume_arashiyama_slot,
    estimate_potion_stat_ev,
    find_best_stamina_potion,
    get_arashiyama_restock_profile,
    get_stamina_potion_meta,
    gold_after_store_buy_with_hinata,
)
from .shop_advice import (
    calc_arashiyama_slot_opp_cost,
    calc_blizzard_heavy_work_weekend_step_profile,
    calc_blizzard_weekday_work_ps_potential_delta,
    calc_safe_potion_reach_min_opp,
    collect_weekday_shelf_potion_buffer,
    eval_arashiyama_midweek_early_drain,
)
from .blizzard import (
    calc_blizzard_building_material_ev,
    calc_blizzard_temperature_ev,
    calc_blizzard_weekday_rest_material_ev,
)


def _collect_weekday_shelf_potion_buffer(
    state: dict,
    strategy: Optional[dict] = None,
) -> tuple[list[tuple[int, float]], int]:
    return collect_weekday_shelf_potion_buffer(state, strategy=strategy)


def _calc_safe_potion_reach_min_opp(
    state: dict,
    base_ps: int,
    target_ps: int,
    budget_gold: int,
    strategy: Optional[dict] = None,
    *,
    min_opp: float = 6.0,
) -> Optional[float]:
    return calc_safe_potion_reach_min_opp(
        state,
        base_ps,
        target_ps,
        budget_gold,
        strategy=strategy,
        min_opp=min_opp,
        include_arashi_slot=False,
    )


def score_single_training_cmd(cmd: dict, state: dict, strategy: dict, turn_ctx: dict) -> dict:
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
        prox_mult = calc_train_cap_proximity_mult(cur_v, max_v, cap_decay_start, rem_trains_stat)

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
                    if is_non_crit_equip(cfg_id, state):
                        noncrit_unmaxed_cnt += 1
                        # 统一训练端与商店/扭蛋端不可暴击器材口径（消除 11004 4.3× 分裂与 11005 吱神 0 vs +19.5 分裂）：
                        # - 11005 等无暴击/无里程碑器材：两头统一计 0.0 EV；
                        # - 11004 口哨（老剧本） / 11010 薪火之灯（雪原）：直接复用 _eval_single_card_trammel_gain_ev 统一定价！
                        if (not is_bliz) and cfg_id == 11004 and rem_after_sup > 0:
                            eff_w_step = min(step_tram, 100 - cur_t)
                            w_ev_tr, w_tag_tr = eval_single_card_trammel_gain_ev(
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
                            cmd_has_bliz_mat = any(
                                str(mk_l).isdigit() and int(mk_l) in (21, 22, 23) and int(mv_l or 0) > 0
                                for tbl_l in (cmd.get("currency_tbl") or {}, cmd.get("npc_currency_tbl") or {})
                                for mk_l, mv_l in tbl_l.items()
                            )
                            l_ev_tr, l_tag_tr = eval_single_card_trammel_gain_ev(
                                BLIZZARD_LAMP_EQUIP_ID,
                                cur_t,
                                eff_l_step,
                                rem_after_sup,
                                state,
                                w,
                                strategy=strategy,
                                has_blizzard_material=cmd_has_bliz_mat,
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
                        pref_st_eq = get_equip_pref_stat(cfg_id)
                        if pref_st_eq:
                            eq_main_cap_f = facility_stat_cap_room_factor(pref_st_eq, state, strategy)
                            eq_sub_st = FACILITY_STAT_TOPOLOGY.get(pref_st_eq - 100, (pref_st_eq, 0))[1]
                            eq_sub_cap_f = facility_stat_cap_room_factor(eq_sub_st, state, strategy) if eq_sub_st else eq_main_cap_f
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
            blizzard_is_final_train(state, exp_r_top, round_num)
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
        blizzard_camp_lv3_fri_heal(state, exp_r=exp_r_now, immediate_ups=bldg_immediate_ups)
        if (is_bliz and not is_sat_train)
        else 0
    )
    cur_ps = state.get("ps", 130)
    ev_tctx = build_turn_context(state, strategy, is_sat_train=is_sat_train, exp_round=exp_r_now)
    is_last_train = (
        blizzard_is_final_train(state, exp_r_now, round_num)
        if is_bliz
        else ((exp_r_now >= 48) if has_dm else (exp_r_now >= 46 if exp_r_now > 0 else round_num >= 28))
    )
    is_fri_before_sat_dm = ev_tctx.is_fri_before_sat_dm
    is_week_last_train = ev_tctx.is_week_last_train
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
                    get_store_item_meta(it["id"], state)
                )
            )
            if is_bliz
            else it["id"] in (1001, 1002, 1003, 1201, 1202, 1141, 1142)
        )
    ]
    ps_after_turn = cur_ps
    shelf_potions_tr = turn_ctx.get("shelf_potions") or []
    shelf_rem_tr = int(turn_ctx.get("shelf_rem_rounds", 1) or 1)
    if ps_cost < 0:
        ps_after_cost = max(0, cur_ps + ps_cost)
        ps_after_turn = ps_after_cost
        score += calc_stamina_potential_delta_with_shelf_buffer(
            min(ps_cap_tr, cur_ps + fri_camp_heal_existing),
            min(ps_cap_tr, ps_after_cost + fri_camp_heal_existing),
            state,
            shelf_potions=shelf_potions_tr if not is_sat_train else None,
            shelf_rem_rounds=shelf_rem_tr,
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
            if is_bliz:
                day_in_wk_tr = ((exp_r_now - 1) % 7) if exp_r_now > 0 else 1
                rem_wk_tr = (1 if exp_r_now == 44 else 0) if exp_r_now >= 43 else (max(0, 4 - day_in_wk_tr) + (1 if has_dm else 0))
                is_deep_drop = (next_ps_est <= lineup_ps_thresh - 15) and (rem_wk_tr >= 2)
                raw_drop_pen = passive_turn_loss * (1.35 if is_deep_drop else 1.05)
                gold_res_tr, _ = get_weekday_gold_reserve(state, strategy=strategy)
                spendable_tr = max(0, int(state.get("gold", 0) or 0) - int(gold_res_tr or 0))
                pot_opp_tr = _calc_safe_potion_reach_min_opp(
                    state,
                    max(0, next_ps_est),
                    lineup_ps_thresh,
                    spendable_tr,
                    strategy=strategy,
                    min_opp=6.0,
                )
                has_safe_pot_eff = pot_opp_tr is not None
                drop_pen = min(raw_drop_pen, pot_opp_tr * 0.65) if has_safe_pot_eff else raw_drop_pen
            else:
                has_safe_pot_eff = has_safe_pot
                raw_drop_pen = passive_turn_loss * 0.85
                if has_safe_pot_eff:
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
            if not has_safe_pot_eff:
                hud_tags.append(f"破{lineup_ps_thresh}体被动")
    elif ps_cost > 0:
        # 6号·意识训练：与 1~5 号扣体、平时休息、周末 DP 严格共享同一凹势函数 calc_stamina_potential_delta，
        # 自动感知 ps_max=140 破限与 W6/R44/R46 封顶，彻底删除旧 cur_ps>=118 (-16)/-10/+6 硬台阶
        eff_heal = min(ps_cost, max(0, ps_cap_tr - cur_ps))
        ps_after_heal = min(ps_cap_tr, cur_ps + ps_cost)
        ps_after_turn = ps_after_heal
        score += calc_stamina_potential_delta_with_shelf_buffer(
            min(ps_cap_tr, cur_ps + fri_camp_heal_existing),
            min(ps_cap_tr, ps_after_heal + fri_camp_heal_existing),
            state,
            shelf_potions=shelf_potions_tr if not is_sat_train else None,
            shelf_rem_rounds=shelf_rem_tr,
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
                        get_store_item_meta(it["id"], state)
                    )
                )
                if is_bliz
                else it["id"] in (1131, 1132, 1133)
            )
        ]
        if is_bliz:
            mit_opps: list[float] = []
            pot_opp_sat49 = _calc_safe_potion_reach_min_opp(
                state,
                sat_ps_est,
                49,
                int(state.get("gold", 0) or 0),
                strategy=strategy,
                min_opp=8.0,
            )
            if pot_opp_sat49 is not None:
                mit_opps.append(pot_opp_sat49)
            if safe_shields_avail:
                cheapest_sh = min(safe_shields_avail, key=lambda it: it["price"])
                g_now = float(state.get("gold", 0) or 0)
                mit_opps.append(max(
                    8.0,
                    calc_keep_gold_ev(g_now, state, strategy=strategy)
                    - calc_keep_gold_ev(max(0.0, g_now - cheapest_sh["price"]), state, strategy=strategy),
                ))
            if mit_opps:
                sat_risk_ev = min(sat_risk_ev, min(mit_opps))
        else:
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

    # 雪原周五百目鬼周六望月/克拉丽丝断档（覆盖 1~6 号全部训练；神之庇佑 205 不豁免；绝不混入 sat_risk_ev）
    if (
        is_bliz
        and is_fri_before_sat_dm
        and lineup_ps_thresh > 0
        and sat_ps_est < lineup_ps_thresh
    ):
        sat_passive_risk = passive_turn_loss * (0.35 if can_defer_dm_to_sun else 1.00)
        pot_opp_sat_pass = _calc_safe_potion_reach_min_opp(
            state,
            sat_ps_est,
            lineup_ps_thresh,
            int(state.get("gold", 0) or 0),
            strategy=strategy,
            min_opp=8.0,
        )
        if pot_opp_sat_pass is not None:
            sat_passive_risk = min(sat_passive_risk, pot_opp_sat_pass * 0.65)
        if sat_passive_risk >= 1.0:
            score -= sat_passive_risk
            reasons.append(f"周六破{thresh_label}(-{sat_passive_risk:.0f})")
            if sat_passive_risk >= 18.0:
                hud_tags.append(f"周六破{lineup_ps_thresh}体")

    # 雪原 200 级口哨·温泉周三 (R24) 前夜留体风险前瞻（与百目鬼周六加训 sat_risk_ev 严格同构，覆盖 1~6 号全部训练）：
    # - 仅在雪原 200+ 级强化且 exp_r == 24 时生效（<200 级、未观测与老剧本 ch5 严格零漂移）；
    # - 次日 R25 全体 4 队友必上阵，1~5 号硬性耗体 -45（牛奶覆盖时 -25），若 R24 训后预计进场体力跌破安全线，
    #   将面临丢掉 R25 专属超额爆发的连续单调风险（上限 95 EV，不重复计入 V_ps 普通断体斜率）；
    # - 若已挂覆盖 R25 的神之庇佑 (state_id=205, round_num>=2) 则完全豁免；
    # - 若同店货架存在买得起的稳药（含 0 金白神饮料）或神之庇佑，风险严格封顶于其真实金币机会成本，
    #   确保 R24 有药/有庇佑时不误放超级大彩圈，无药无钱时果断留体保 R25。
    r25_risk_applied = 0.0
    if (
        is_bliz
        and not is_sat_train
        and exp_r_now == 24
        and has_blizzard_onsen_r25_full_team(state)
    ):
        has_r25_zero_fail_shield = (
            205 in (state.get("active_states") or ())
            and int((state.get("state_rounds") or {}).get(205, 0) or 0) >= 2
        )
        if not has_r25_zero_fail_shield:
            r25_ps_est = min(ps_cap_tr, ps_after_turn + next_heal)
            _, r25_safe_ps = get_blizzard_onsen_r25_ps_req(state)
            r25_deficit = r25_safe_ps - r25_ps_est
            if r25_deficit > 0:
                if r25_deficit >= 20:
                    r25_fail_sev = 1.0
                elif r25_deficit >= 10:
                    r25_fail_sev = 0.60 + 0.40 * ((r25_deficit - 10.0) / 10.0)
                else:
                    r25_fail_sev = 0.60 * (r25_deficit / 10.0)
                r25_risk_ev = 95.0 * r25_fail_sev
                r25_mit_opps: list[float] = []
                pot_opp_r25 = _calc_safe_potion_reach_min_opp(
                    state,
                    r25_ps_est,
                    r25_safe_ps,
                    int(state.get("gold", 0) or 0),
                    strategy=strategy,
                    min_opp=6.0,
                )
                if pot_opp_r25 is not None:
                    r25_mit_opps.append(pot_opp_r25)
                r25_shields_avail = [
                    it for it in state.get("store_items", [])
                    if is_store_item_buyable(it)
                    and state.get("gold", 0) >= it["price"]
                    and (
                        lambda m: bool(m and m.get("cat") == "buff" and m.get("subcat") == "zero_fail")
                    )(get_store_item_meta(it["id"], state))
                ]
                if r25_shields_avail:
                    cheapest_r25_sh = min(r25_shields_avail, key=lambda it: it["price"])
                    g_now_r25 = float(state.get("gold", 0) or 0)
                    r25_mit_opps.append(max(
                        8.0,
                        calc_keep_gold_ev(g_now_r25, state, strategy=strategy)
                        - calc_keep_gold_ev(
                            max(0.0, g_now_r25 - cheapest_r25_sh["price"]),
                            state,
                            strategy=strategy,
                        ),
                    ))
                if r25_mit_opps:
                    r25_risk_ev = min(r25_risk_ev, min(r25_mit_opps))
                if r25_risk_ev >= 6.0:
                    score -= r25_risk_ev
                    r25_risk_applied = round(r25_risk_ev, 1)
                    reasons.append(f"R25全员留体险-{r25_risk_ev:.0f}")
                    if r25_risk_ev >= 30.0:
                        hud_tags.append(f"保R25-{r25_risk_ev:.0f}")

    # 雪原商店流平时体力 → 周末 30/40/95 重打工统一势能（与周五/周中两段严格互斥零双算）：
    # - 周五 (d_after == 0)：以精确周末上包络缺口 phi_max - sat_phi(sat_ps_est) 取代旧 25/50 单边扣分；
    # - 周一~周四 (d_after >= 1)：叠加平滑凹积分前瞻（满体静默上限 target_hi <= cap - 22 杜绝满体误翻 6 号意识）；
    # - 老剧本 ch5、扭蛋流、训练流、小游戏流严格走下方原 fri_floor 分支，100% 零漂移。
    bliz_work_ps_prof = turn_ctx.get("bliz_work_ps_prof")
    if bliz_work_ps_prof is None:
        bliz_work_ps_prof = (
            calc_blizzard_heavy_work_weekend_step_profile(state, strategy=strategy)
            if (is_bliz and not is_sat_train)
            else {"active": False}
        )
    fri_work_gap_applied = 0.0
    if bliz_work_ps_prof.get("active") and not is_sat_train and not is_last_train:
        bw_d_after = int(bliz_work_ps_prof.get("d_after", 0) or 0)
        if bw_d_after == 0:
            work_gap = max(
                0.0,
                float(bliz_work_ps_prof["phi_max"]) - float(bliz_work_ps_prof["sat_phi"](sat_ps_est)),
            )
            if work_gap >= 1.0:
                score -= work_gap
                fri_work_gap_applied = work_gap
                t_sat_bw = int(bliz_work_ps_prof["t_sat"])
                if sat_ps_est < t_sat_bw:
                    reasons.append(f"周六锁重打工-{work_gap:.0f}")
                    if work_gap >= 15.0:
                        hud_tags.append(f"锁重打工-{work_gap:.0f}")
                else:
                    reasons.append(f"保周末双打工体-{work_gap:.0f}")
                    if work_gap >= 15.0:
                        hud_tags.append(f"保双打工-{work_gap:.0f}")
        else:
            w_ps_bonus = calc_blizzard_weekday_work_ps_potential_delta(
                cur_ps,
                ps_after_turn,
                state,
                strategy=strategy,
                profile=bliz_work_ps_prof,
                is_story=False,
            )
            if abs(w_ps_bonus) >= 0.05:
                score += w_ps_bonus
    else:
        # 周五「保周末打工精力」前瞻（老 ch5 商店流 / 扭蛋流常规周五 W1~W5；默认 training_flow friday_work_ps_floor=0 零漂移）：
        fri_floor = int(w.get("friday_work_ps_floor", 0) or 0)
        if (
            fri_floor > 0
            and not is_sat_train
            and is_regular_w1_w5_friday(exp_r_now)
            and sat_ps_est < 50
        ):
            arch_key_tr, _, _ = fast_strategy_archetype(strategy)
            g_now_fp = float(state.get("gold", 0) or 0)
            if arch_key_tr != "gacha" or g_now_fp < 260.0:
                wsal_fp = state.get("work_base_salaries") or {}
                wh_ent_fp = (
                    (wsal_fp.get(105) or wsal_fp.get("105"))
                    if is_bliz
                    else (wsal_fp.get(20) or wsal_fp.get("20") or wsal_fp.get(5) or wsal_fp.get("5"))
                )
                wl_ent_fp = (
                    (wsal_fp.get(104) or wsal_fp.get("104"))
                    if is_bliz
                    else (wsal_fp.get(19) or wsal_fp.get("19") or wsal_fp.get(3) or wsal_fp.get("3"))
                )
                wh_gold_fp = int((wh_ent_fp or {}).get("total_gold", 160) or 160)
                wl_gold_fp = int((wl_ent_fp or {}).get("total_gold", 100) or 100)
                wh_gold_ev_diff = max(
                    0.0,
                    calc_keep_gold_ev(g_now_fp + float(wh_gold_fp), state, strategy=strategy)
                    - calc_keep_gold_ev(g_now_fp + float(wl_gold_fp), state, strategy=strategy),
                )
                wh_ps_cost_ev = max(
                    0.0,
                    -calc_stamina_potential_delta(
                        min(ps_cap_tr, 80),
                        min(ps_cap_tr, 55),
                        state,
                        sched_ctx=sched_ctx,
                        is_weekend=True,
                        strategy=strategy,
                    ),
                )
                wh_vs_wl_ev = max(0.0, wh_gold_ev_diff - wh_ps_cost_ev)

                fri_work_risk = 0.0
                fri_work_target_ps = fri_floor
                fri_work_is_dual = False
                if sat_ps_est < fri_floor:
                    base_lin_fp = min(24.0, (fri_floor - sat_ps_est) * 0.85)
                    if arch_key_tr == "store":
                        fri_work_risk = max(base_lin_fp, min(115.0, wh_vs_wl_ev * 0.85))
                    else:
                        fri_work_risk = base_lin_fp
                    fri_work_target_ps = fri_floor
                elif is_bliz and arch_key_tr == "store" and wh_vs_wl_ev >= 50.0 and sat_ps_est < 50:
                    fri_work_risk = min(45.0, wh_vs_wl_ev * 0.35)
                    fri_work_target_ps = 50
                    fri_work_is_dual = True

                if fri_work_risk > 0.0:
                    if is_bliz:
                        fp_opp_bliz = _calc_safe_potion_reach_min_opp(
                            state,
                            sat_ps_est,
                            fri_work_target_ps,
                            int(g_now_fp),
                            strategy=strategy,
                            min_opp=6.0,
                        )
                        if fp_opp_bliz is not None:
                            fri_work_risk = min(fri_work_risk, fp_opp_bliz)
                    elif safe_pots_avail:
                        cheapest_fp = min(safe_pots_avail, key=lambda it: it["price"])
                        fp_opp = max(
                            6.0,
                            calc_keep_gold_ev(g_now_fp, state, strategy=strategy)
                            - calc_keep_gold_ev(max(0.0, g_now_fp - cheapest_fp["price"]), state, strategy=strategy),
                        )
                        fri_work_risk = min(fri_work_risk, fp_opp)
                    if fri_work_risk > 0.0:
                        score -= fri_work_risk
                        if fri_work_is_dual:
                            reasons.append(f"保周末双打工体-{fri_work_risk:.0f}")
                            if fri_work_risk >= 15.0:
                                hud_tags.append(f"保双打工-{fri_work_risk:.0f}")
                        elif fri_work_risk >= 45.0:
                            reasons.append(f"周六锁重打工-{fri_work_risk:.0f}")
                            hud_tags.append(f"锁重打工-{fri_work_risk:.0f}")
                        else:
                            reasons.append(f"保周末打工体-{fri_work_risk:.0f}")
                            if fri_work_risk >= 10.0:
                                hud_tags.append(f"保打工体-{fri_work_risk:.0f}")

    # 通用 accumulate 心愿任务推力（无活跃已知任务时 O(1) 内联短路，严守 0 漂移与零额外函数调用）
    if state.get("active_wish_tasks"):
        wish_acc_bonus, wish_acc_tags = calc_wish_accumulate_action_bonus(
            state,
            "train",
            stat_gains=cmd.get("gains") or {},
            teammate_cnt=len(cmd.get("mate_ids") or ()),
            action_count=1,
        )
        if wish_acc_bonus > 0.0:
            score += wish_acc_bonus
            pre_ps_score += wish_acc_bonus
            for wt in wish_acc_tags:
                reasons.append(wt)
                hud_tags.append(wt)

    raw_zero_fail_score = round(score, 1)
    non_ps_score = pre_ps_score
    if fail_rate > 0:
        # 扣体训练（ps_cost <= 0）失败时体力已付出、受损对象为毛收益 pre_ps_score（避免 score=0 非物理折点与失败退体）；
        # 回体训练（ps_cost > 0，如 6 号意识）失败时连带失去回体收益，按 score + fri_work_gap_applied 计受损
        # （避免周五重打工缺口罚分把 6 号意识的失败风险折算得过轻）；
        # 雪原下高危失败（>=35%）叠加建材/升温节奏双损，采用更高二次风险厌恶系数（ch5 保持 450.0 零漂移）。
        at_risk_score = pre_ps_score if ps_cost <= 0 else (score + fri_work_gap_applied)
        fail_quad = 2200.0 if is_bliz else 450.0
        score -= calc_train_fail_penalty(at_risk_score, fail_rate, high_risk_quad=fail_quad)
        non_ps_score -= calc_train_fail_penalty(non_ps_score, fail_rate, high_risk_quad=fail_quad)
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
        "r25_risk_ev": r25_risk_applied,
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


def score_weekday_rest_candidate(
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
    next_auto_heal = int(sched_ctx.get("weekday_next_turn_auto_heal", 0) or 0)
    next_choice_heal = int(sched_ctx.get("weekday_next_turn_choice_heal", 0) or 0)
    fri_camp_heal_r = int(sched_ctx.get("friday_night_camp_heal", 0) or 0) if is_bliz else 0
    exp_r_now = sched_ctx.get("exp_round", 1)
    exp_gain = int(w.get("weekday_rest_expected_ps_gain", 75))
    ps_cap_rest = get_ps_max(state)
    effective_cap = max(65, ps_cap_rest - int(next_heal * 0.75) - fri_camp_heal_r)
    eff_ps = min(exp_gain, max(0, effective_cap - ps))
    over_ps = max(0, exp_gain - eff_ps)
    ev_tctx_r = build_turn_context(state, strategy, exp_round=exp_r_now)
    # 刻意不按 has_dm 放开周五：百目鬼周五已由训练侧 sat_risk_ev 统一计入次日周六加训低体风险，
    # 休息侧若再叠 rest_passive_rescue 会造成双计（下方 has_dm 仅在周一～周四计入周六剩余连训天数）。
    is_week_last_r = ev_tctx_r.is_week_last_weekday
    # 雪原下取消 6 号意识 0% 失败率写死（实测 ps=28 出现 13%、ps=22 出现 22%）
    high_fail_cnt = sum(1 for c in cmds if (is_bliz or c["idx"] != 6) and c["fail_rate"] >= 15)
    is_bliz_choice_rescue = False
    is_last_r = (
        blizzard_is_final_train(state, exp_r_now, round_num)
        if is_bliz
        else ((exp_r_now >= 48) if has_dm else (exp_r_now >= 46 if exp_r_now > 0 else round_num >= 28))
    )
    if is_last_r:
        rest_score = -99.0  # 最后一训绝不休息
    else:
        shelf_potions_r = turn_ctx.get("shelf_potions") or []
        shelf_rem_r = int(turn_ctx.get("shelf_rem_rounds", 1) or 1)
        # 统一使用全引擎凹势函数 calc_stamina_potential_delta_with_shelf_buffer（自动感知 ps_max=140、next_heal、雪原周五营舍Lv3+20体、货架免费/超低价稳药缓冲与 R44/R46 剩余训封顶）
        rest_score = calc_stamina_potential_delta_with_shelf_buffer(
            min(ps_cap_rest, ps + fri_camp_heal_r),
            min(ps_cap_rest, ps + exp_gain + fri_camp_heal_r),
            state,
            shelf_potions=shelf_potions_r,
            shelf_rem_rounds=shelf_rem_r,
            sched_ctx=sched_ctx,
            is_weekend=False,
            strategy=strategy,
        )
        if ps <= 44 and next_heal == 0 and not is_week_last_r and high_fail_cnt >= 4:
            # 周中残体(<=44体，1~5号全红高危)且非本周最后一训：及时休息一次回满，防止硬点6号意识(+4体)导致次日依然无法点彩圈/同框
            rest_score += 9.0
        elif (
            is_bliz
            and ps <= 44
            and next_auto_heal == 0
            and next_choice_heal > 0
            and not is_week_last_r
            and high_fail_cnt >= 4
        ):
            # Phase 4 Knife 3：雪原周中残体且全红高危时，次日待弹薪火之灯三选一（可改选 +50金/+100上限）
            # 属于弹性事件而非强制回体——今天休息可解放明日选金/上限选项并避开今日高危炸训，回收部分折损并补回残体补正。
            ctx_no_choice = dict(
                sched_ctx,
                weekday_next_turn_choice_heal=0,
                weekday_next_turn_heal=next_auto_heal,
            )
            raw_rest_pot = calc_stamina_potential_delta_with_shelf_buffer(
                min(ps_cap_rest, ps + fri_camp_heal_r),
                min(ps_cap_rest, ps + exp_gain + fri_camp_heal_r),
                state,
                shelf_potions=shelf_potions_r,
                shelf_rem_rounds=shelf_rem_r,
                sched_ctx=ctx_no_choice,
                is_weekend=False,
                strategy=strategy,
            )
            rest_score += 0.55 * max(0.0, raw_rest_pot - rest_score) + 9.0
            is_bliz_choice_rescue = True

    # 望月(1012)/克拉丽丝(1009)体力线挽救评估：
    # 仅当「当前已跌破精力线 + 商店无买得起的稳定补体药 + 下回合无免费回体 + 本周后续还有连训日」时，
    # 提前休息可挽救后续 1~2 个连训日的全队表情被动断档（若商店有药应优先买药而非浪费回合休息；若本回合是大彩圈神局则仍远胜休息）。
    rest_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    rest_ps_th = rest_passive_info["thresh"]
    rest_passive_rescue = 0.0
    if is_bliz:
        if (
            not is_last_r
            and rest_ps_th > 0
            and ps < rest_ps_th
            and (ps + next_auto_heal) < rest_ps_th
            and not is_week_last_r
        ):
            gold_res_r, _ = get_weekday_gold_reserve(state, strategy=strategy)
            spendable_r = max(0, int(state.get("gold", 0) or 0) - int(gold_res_r or 0))
            has_affordable_pot = (
                _calc_safe_potion_reach_min_opp(
                    state,
                    ps,
                    rest_ps_th,
                    spendable_r,
                    strategy=strategy,
                    min_opp=6.0,
                )
                is not None
            )
            if not has_affordable_pot:
                day_in_wk = ((exp_r_now - 1) % 7) if exp_r_now > 0 else 1  # 0=周一,1=周二,2=周三,3=周四,4=周五
                rem_wk_trains = max(0, 4 - day_in_wk) + (1 if has_dm else 0)
                if exp_r_now >= 43:
                    rem_wk_trains = 1 if exp_r_now == 44 else 0
                if rem_wk_trains >= 1:
                    choice_mult = 0.45 if next_choice_heal > 0 else 1.0
                    rest_passive_rescue = round(
                        min(2, rem_wk_trains) * rest_passive_info["turn_loss_ev"] * 0.80 * choice_mult,
                        1,
                    )
                    rest_score += rest_passive_rescue
    elif not is_last_r and rest_ps_th > 0 and ps < rest_ps_th and next_heal == 0 and not is_week_last_r:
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

    # 雪原商店流休息项与训练项同源对齐周末重打工 30/40/95 势能：
    # - 周五 (d_after == 0)：仅当休息后仍存在 >=5 EV 缺口（如无营舍 ps=0 -> 75 < 95）时扣减，满 95 线零污染；
    # - 周一~周四 (d_after >= 1)：叠加平滑凹积分蓄力收益（严格与训练项 Telescoping 零双算）。
    bliz_work_ps_prof_r = turn_ctx.get("bliz_work_ps_prof")
    if bliz_work_ps_prof_r is None:
        bliz_work_ps_prof_r = (
            calc_blizzard_heavy_work_weekend_step_profile(state, strategy=strategy)
            if is_bliz
            else {"active": False}
        )
    rest_work_gap = 0.0
    rest_work_bonus = 0.0
    if not is_last_r and bliz_work_ps_prof_r.get("active"):
        if int(bliz_work_ps_prof_r.get("d_after", 0) or 0) == 0:
            rest_sat_ps = min(ps_cap_rest, ps + exp_gain + next_heal + fri_camp_heal_r)
            rest_work_gap = max(
                0.0,
                float(bliz_work_ps_prof_r["phi_max"]) - float(bliz_work_ps_prof_r["sat_phi"](rest_sat_ps)),
            )
            if rest_work_gap >= 1.0:
                rest_score -= rest_work_gap
            else:
                rest_work_gap = 0.0
        else:
            rest_work_bonus = calc_blizzard_weekday_work_ps_potential_delta(
                ps,
                min(ps_cap_rest, ps + exp_gain),
                state,
                strategy=strategy,
                profile=bliz_work_ps_prof_r,
                is_story=False,
            )
            if rest_work_bonus >= 0.05:
                rest_score += rest_work_bonus

    best_train = max(scored, key=lambda x: x["score"]) if scored else None
    rest_reasons = [f"⚡精力+70~80({ps}➔{min(ps_cap_rest, ps + exp_gain)})"]
    rest_hud_tags = [f"有效+{eff_ps}体" if (over_ps > 0 and ps < 85) else f"回体+{exp_gain}"]
    if rest_bliz_mat_ev >= 1.0 and rest_bliz_mat_qty > 0:
        rest_reasons.append(f"🧱随机单建材+{rest_bliz_mat_qty}(期望+{rest_bliz_mat_ev:.1f})")
        if rest_bliz_mat_ev >= 4.0:
            rest_hud_tags.append(f"随机建材+{rest_bliz_mat_qty}")
    if rest_work_gap >= 5.0:
        rest_reasons.append(f"保周末双打工体-{rest_work_gap:.0f}")
    elif rest_work_bonus >= 8.0:
        rest_reasons.append(f"为周末重打工蓄力+{rest_work_bonus:.0f}")
    if rest_passive_rescue > 0:
        rest_reasons.append(f"无药提前蓄力保{rest_passive_info['label']}(+{rest_passive_rescue:.0f})")
        rest_hud_tags.append(f"保{rest_passive_info['char_name']}被动")
    if is_bliz_choice_rescue:
        rest_reasons.append(f"残体全红先休息，明日灯事件可改选金币/上限")
        rest_hud_tags.append("先休保明日选金")
    elif next_heal > 0:
        rest_reasons.append(f"下回合有+{next_heal}体事件，无需提前休息")
        rest_hud_tags.append(f"下训有+{next_heal}体")
    elif over_ps > 0 and ps < 85:
        rest_reasons.append(f"有效+{eff_ps}体")
    if high_fail_cnt >= 3 and best_train and best_train["score"] < rest_score:
        rest_reasons.append(f"1~5号高危失败率，攒体下回合爆发优于低效{best_train['idx']}号({best_train['score']:.1f})")
        rest_hud_tags.append("攒体防炸")
    elif is_bliz_choice_rescue:
        pass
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


def annotate_focus_dual_track(
    scored: list,
    state: dict,
    cmds: list,
    strategy: dict,
    focus_st: Optional[int],
    *,
    allow_dual_track: Optional[bool] = None,
) -> list:
    """子评分器 3：专项特化双轨对照，透明标注总评 EV 让利与原总评 #1。"""
    should_run = (
        allow_dual_track
        if allow_dual_track is not None
        else not (isinstance(strategy, dict) and "_focus_override" in strategy)
    )
    if focus_st and should_run:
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
    had_focus_override = isinstance(strategy, dict) and "_focus_override" in strategy
    focus_st, focus_bonus = get_active_focus(strategy)
    if isinstance(strategy, dict) and not had_focus_override:
        strategy = dict(strategy)
        strategy["_focus_override"] = (focus_st, focus_bonus)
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
            if int(tv or 0) >= 100 and not is_non_crit_equip(_card_to_cfg_all.get(cid_k, cid_k), state)
        )
    else:
        already_maxed_crit_cnt = sum(
            1
            for cfg_k, tv in _sup_tram_cfg_all.items()
            if int(tv or 0) >= 100 and not is_non_crit_equip(int(cfg_k), state)
        )

    shelf_potions_turn, shelf_rem_turn = (
        ([], 1) if is_sat_train else _collect_weekday_shelf_potion_buffer(state, strategy)
    )
    bliz_work_ps_prof_turn = (
        calc_blizzard_heavy_work_weekend_step_profile(
            state,
            strategy=strategy,
            shelf_potions=shelf_potions_turn,
        )
        if (is_bliz_turn and not is_sat_train)
        else {"active": False}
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
        "shelf_potions": shelf_potions_turn,
        "shelf_rem_rounds": shelf_rem_turn,
        "bliz_work_ps_prof": bliz_work_ps_prof_turn,
    }

    scored = [score_single_training_cmd(cmd, state, strategy, turn_ctx) for cmd in cmds]
    if state.get("rest_status", True) and not is_sat_train:
        scored.append(score_weekday_rest_candidate(state, cmds, scored, strategy, turn_ctx))

    scored.sort(key=lambda x: x["score"], reverse=True)
    return annotate_focus_dual_track(
        scored,
        state,
        cmds,
        strategy,
        focus_st,
        allow_dual_track=not had_focus_override,
    )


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
