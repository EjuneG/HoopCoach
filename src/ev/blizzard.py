#!/usr/bin/env python3
"""
ev/blizzard.py — 雪原越冬合训核心估值：温度挽损、建筑材料平铺、商店 PPA 增量、休息材料与买 5 送 1（DAG L5）。
"""

from __future__ import annotations

import math
from typing import Optional

from coach_catalogs import (
    BLIZZARD_BUILDING_CAP_DIMS,
    BLIZZARD_BUILDING_LV3_PASSIVES,
    BLIZZARD_BUILDING_UPGRADE_REWARDS,
    BLIZZARD_BUILTIN_CROSS_BUILDING_LINKS,
    BLIZZARD_CAMP_GACHA_PPA_DELTA_BY_LV,
    BLIZZARD_COURT_TRAIN_BONUS_BY_LV,
    BLIZZARD_CROSS_BUILDING_LINKS,
    BLIZZARD_LAMP_3STAR_GIFTS,
    BLIZZARD_MATERIAL_TO_BUILDING,
    BLIZZARD_MODES,
    BLIZZARD_STORE_FREE_GIFT_ID,
    BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
    BLIZZARD_STORE_ITEM_CATALOG,
    get_blizzard_camp_eff_ppa_delta,
    get_blizzard_diner_eff_ppa_delta,
    get_blizzard_mode,
    get_blizzard_target_threshold,
    get_char_rec_stats,
)
from edu_state_machine import get_ps_max, infer_exp_round, is_blizzard_chapter

from .primitives import (
    blizzard_material_reach_prob,
    blizzard_next_building_cost,
    blizzard_upgrade_heat_deg,
    blizzard_weekday_rounds_for_state,
    calc_raw_cap_headroom,
    calc_stat_gain_ev,
    count_maxed_crit_cards,
    get_blizzard_enhance_mat_delta,
    get_blizzard_lamp_info,
    get_blizzard_store_eff_ppa,
    get_blizzard_temperature,
    get_effective_season_enhance_total_lv,
    get_remaining_trains,
    has_blizzard_onsen_r25_full_team,
    is_store_item_buyable,
    softplus,
)
from .strategy import (
    build_lineup_talent_readers,
    fast_strategy_archetype,
    get_passive_sat_allowance,
)
from .facility import eval_single_card_trammel_gain_ev
from .run_pace import calc_blizzard_cap_ev_single, calc_blizzard_great_cap_ev
from .stamina import estimate_blizzard_max_future_heat, is_ch6_snow_lantern_reachable
from .keep_gold import calc_keep_gold_ev
from .shop_core import (
    calc_shop_stat_item_ev,
    get_arashiyama_restock_profile,
    resolve_blizzard_item_orig_price,
)


def _get_locked_blizzard_free_mats(cid: int, exp_r: int, cur_temp: int) -> tuple[int, int]:
    """返回即将到来的暴风雪在当前温度下已 100% 锁定的保底全建材赠送量：
    (before_shop_mat, after_shop_mat)。
    - R21（24/24 日志实锤严格先于 W3 周日商店 R21）：exp_r in 16..19 且 cur_temp >= -20 时，
      计入 before_shop_mat（成功 +10；已锁大成功则为 ch6 +15 / ch7 +25）；
    - R8（W1 末，晚于 W1 商店）与 R36（W5 末，晚于 W5 商店）：cur_temp >= -20 时仅计入 after_shop_mat；
    - W4（exp_r in 22..26，跨 R29 赛后降温 -15°C / -10°C）：当 cur_temp + drop >= -20 时，
      锁定 R36 保底材，严格只计入 after_shop_mat（绝不放入 before_shop_mat）；
    - 未锁 -20°C、中间跨赛降温后不达 -20°C 或已过 R36 时恒返 (0, 0)。
    """
    if cur_temp < -20:
        return 0, 0
    if 16 <= exp_r <= 19:
        cfg = get_blizzard_target_threshold(cid, 21)
        g_t = int(cfg.get("great_min_temp", 5 if cid == 6 else 0))
        succ_m = int(cfg.get("success_materials_each", 10) or 10)
        great_m = int(cfg.get("great_materials_each", 15 if cid == 6 else 25) or succ_m)
        return (great_m if cur_temp >= g_t else succ_m), 0
    if 1 <= exp_r <= 5:
        cfg = get_blizzard_target_threshold(cid, 8)
        g_t = int(cfg.get("great_min_temp", 5))
        succ_m = int(cfg.get("success_materials_each", 10) or 10)
        great_m = int(cfg.get("great_materials_each", 15) or succ_m)
        return 0, (great_m if cur_temp >= g_t else succ_m)
    if 29 <= exp_r <= 33:
        cfg = get_blizzard_target_threshold(cid, 36)
        g_t = int(cfg.get("great_min_temp", 5))
        succ_m = int(cfg.get("success_materials_each", 10) or 10)
        great_m = int(cfg.get("great_materials_each", 15) or succ_m)
        return 0, (great_m if cur_temp >= g_t else succ_m)
    if 22 <= exp_r <= 26:
        mode = get_blizzard_mode(cid) or BLIZZARD_MODES[7]
        drop = int(mode.get("post_match_temp_drop", -15 if cid == 6 else -10))
        eff_temp = cur_temp + drop
        if eff_temp < -20:
            return 0, 0
        cfg = get_blizzard_target_threshold(cid, 36)
        g_t = int(cfg.get("great_min_temp", 5))
        succ_m = int(cfg.get("success_materials_each", 10) or 10)
        great_m = int(cfg.get("great_materials_each", 15) or succ_m)
        return 0, (great_m if eff_temp >= g_t else succ_m)
    return 0, 0


def _advance_building_stock(
    cid: int,
    lv: int,
    stock: int,
    add_mat: int,
    *,
    mat_key: int,
    state: dict,
) -> tuple[int, int, list[int]]:
    """按实时升级消耗表推进单栋建筑等级与余料，返回 (new_lv, new_stock, upgraded_lvs)。"""
    sim_lv = max(0, int(lv))
    sim_stock = max(0, int(stock)) + max(0, int(add_mat))
    ups: list[int] = []
    while sim_stock > 0:
        c_need = blizzard_next_building_cost(cid, sim_lv, mat_key=mat_key, state=state)
        if c_need is None or c_need <= 0 or sim_stock < int(c_need):
            break
        sim_stock -= int(c_need)
        sim_lv += 1
        ups.append(sim_lv)
    return sim_lv, sim_stock, ups


def _calc_blizzard_great_cap_ev(
    state: dict,
    strategy: dict,
    *,
    next_bliz: int,
    delta_cap_g: int,
    success_cap_g: int,
    rem_tr_g: int,
    cid: int,
) -> float:
    """统一委托 `ev.run_pace.calc_blizzard_great_cap_ev` 评估暴风雪大成功额外全上限 EV。"""
    return calc_blizzard_great_cap_ev(
        state,
        strategy,
        next_bliz=next_bliz,
        delta_cap_g=delta_cap_g,
        success_cap_g=success_cap_g,
        rem_tr_g=rem_tr_g,
        cid=cid,
    )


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
    cur_temp = get_blizzard_temperature(state)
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
    wd_rounds = blizzard_weekday_rounds_for_state(state)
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
        if has_blizzard_onsen_r25_full_team(state):
            typ_turn_ev = 148.0 if exp_r == 25 else 118.0
        else:
            typ_turn_ev = 108.0
    elif exp_r <= 33:
        typ_turn_ev = 96.0
    else:
        typ_turn_ev = 120.0 if witch_active else 104.0

    tier_ev = 0.0
    reasons: list[str] = []
    hud_tags: list[str] = []
    if cur_temp <= -31:
        if delta_t > 0:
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
        if delta_t > 0:
            if new_temp >= -20:
                saved_c = min(2.4, 0.75 + 0.55 * min(rem_spell_trains, 4))
                tier_ev += 0.10 * typ_turn_ev * saved_c
                reasons.append(f"🌡️破严寒({cur_temp}➔{new_temp}°C)")
                hud_tags.append(f"破严寒+{delta_t}°C")
            else:
                tier_ev += delta_t * 1.8
                reasons.append(f"🌡️升温+{delta_t}°C")
                hud_tags.append(f"升温+{delta_t}°C")
    elif exp_r < 36:
        # 已达 >= -20°C：暴风雪/赛后均为固定温差降温（21/21 日志实锤），提前堆温 100% 跨轮保值（防下轮落极寒 & 助冲下轮大成功）；R36 后无降温归零
        eff_carry_dt = delta_t
        # R8 / R21 暴风雪前夜（exp_r in (5, 19)）且已锁 -20°C 保底送材时（覆盖 delta_t > 0 与 delta_t == 0 蓄水推射程）：
        # - 仅提前透支了暴风雪必送的同一级升温（如营舍 28/30 + R21 保底+10）不产生净跨轮温差，扣除重复保温分；
        # - 反之把建筑推入暴风雪必升射程（如营舍 0→21/25 借 R8 +10 升 Lv4 或餐车 19→34/38 借 R21 +10 升 Lv7）产生的净增跨轮温差同步计入。
        if exp_r in (5, 19):
            bf_m, af_m = _get_locked_blizzard_free_mats(cid, exp_r, cur_temp)
            storm_m = bf_m + af_m
            if storm_m > 0:
                b_lvs_t = state.get("building_levels_by_mat") or {}
                b_mats_t = state.get("building_materials") or {}
                mat_g_t: dict[int, int] = {}
                for src_t in (cmd.get("currency_tbl") or {}, cmd.get("npc_currency_tbl") or {}):
                    for mk_t, mv_t in src_t.items():
                        try:
                            mki, mvi = int(mk_t), int(mv_t or 0)
                        except (TypeError, ValueError):
                            continue
                        if mki in (21, 22, 23) and mvi > 0:
                            mat_g_t[mki] = mat_g_t.get(mki, 0) + mvi
                if mat_g_t:
                    carry_adj = 0
                    for mki, mvi in mat_g_t.items():
                        clv = max(0, int(b_lvs_t.get(mki, 0) or 0))
                        cst = max(0, int(b_mats_t.get(mki, 0) or 0))
                        _, _, ups_now = _advance_building_stock(cid, clv, cst, mvi, mat_key=mki, state=state)
                        _, _, ups_storm = _advance_building_stock(cid, clv, cst, storm_m, mat_key=mki, state=state)
                        _, _, ups_both = _advance_building_stock(cid, clv, cst, mvi + storm_m, mat_key=mki, state=state)
                        deg_now = sum(blizzard_upgrade_heat_deg(u) for u in ups_now)
                        deg_net = sum(blizzard_upgrade_heat_deg(u) for u in ups_both) - sum(blizzard_upgrade_heat_deg(u) for u in ups_storm)
                        carry_adj += deg_net - deg_now
                    eff_carry_dt = max(0, delta_t + carry_adj)
        if eff_carry_dt > 0:
            tier_ev += eff_carry_dt * (2.6 if cid == 6 else 1.8)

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
            max_future_heat = estimate_blizzard_max_future_heat(state, future_wd_rounds)

            # 区分 ch6 R36 雪灯祭成败线（~400 EV）与 ch7 / 前两轮暴风雪保底线（135~155 EV）
            if cid == 6 and next_bliz == 36:
                succ_line_ev = 400.0
            elif cid == 7 and next_bliz == 36:
                succ_line_ev = 155.0
            elif cid == 6 and next_bliz == 21:
                succ_line_ev = 150.0
            else:
                succ_line_ev = 135.0

            # 强化树建材产出相对 80~179 级基线 (+3) 的单回合偏移，用于同步放宽/收紧蓄水下回合可点爆射程
            enh_mat_d1 = get_blizzard_enhance_mat_delta(state)
            enh_mat_d2 = 2.0 * enh_mat_d1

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

            # 预先推进本回合点击后的真实建筑等级与余料（含升级与溢出结转），供 A 段 (-20°C 救场线) 与 B 段 (大成功线) 共用，
            # 根治将本回合已升掉的廉价建筑级数在未来模拟中重复升一遍的双计假阳性
            b_lvs_carry = state.get("building_levels_by_mat") or {}
            b_mats_carry = state.get("building_materials") or {}
            post_lvs_g = {k: max(0, int(b_lvs_carry.get(k, 0) or 0)) for k in (21, 22, 23)}
            post_mats_g = {k: max(0, int(b_mats_carry.get(k, 0) or 0)) for k in (21, 22, 23)}
            for mk_c, gm_c in mat_gains_r.items():
                nlv_c, nst_c, _ = _advance_building_stock(
                    cid, post_lvs_g[mk_c], post_mats_g[mk_c], gm_c, mat_key=mk_c, state=state
                )
                post_lvs_g[mk_c] = nlv_c
                post_mats_g[mk_c] = nst_c

            # A. -20°C 成功线（直接升温 + delta_t==0 低费蓄水）
            if eff_cur < -20:
                gap_succ = max(1, -20 - eff_cur)
                slack_if_skip = (eff_cur + max_future_heat) - (-20.0)
                must_now_succ = slack_if_skip < 0.0
                is_ch6_fest_emerg = bool(cid == 6 and next_bliz == 36 and must_now_succ)
                eff_succ_line_ev = succ_line_ev * 1.15 if is_ch6_fest_emerg else succ_line_ev
                if rem_heat_turns == 1:
                    w_push = 0.85
                elif must_now_succ:
                    if is_ch6_fest_emerg:
                        # Phase 4 Knife 3：低强化局 R22~R25 冲 R36 雪灯祭一旦跳过即无退路，
                        # 抬升保祭紧迫度（对安全局 must_now_succ=False 100% 零影响）
                        w_push = 0.85 if rem_heat_turns <= 2 else (0.82 if rem_heat_turns == 3 else (0.80 if rem_heat_turns == 4 else 0.78))
                    else:
                        w_push = 0.80 if rem_heat_turns <= 2 else (0.75 if rem_heat_turns == 3 else (0.70 if rem_heat_turns == 4 else 0.62))
                elif slack_if_skip < 5.0:
                    w_push = 0.56 - (slack_if_skip / 5.0) * 0.22
                else:
                    w_push = max(0.14, 0.32 - (slack_if_skip - 5.0) * 0.025)

                if delta_t > 0:
                    deg_succ = min(delta_t, gap_succ)
                    if rem_heat_turns == 1:
                        if eff_new >= -20:
                            sprint_ev += eff_succ_line_ev * 0.85
                            reasons.append(f"🔥R{next_bliz}暴风雪保底达-20°C")
                            hud_tags.append("保-20°C成功")
                        else:
                            sprint_ev += deg_succ * 3.5
                    else:
                        if eff_new >= -20:
                            if must_now_succ:
                                sprint_ev += min(
                                    eff_succ_line_ev * 0.72,
                                    eff_succ_line_ev * (float(deg_succ) / max(4.0, float(gap_succ))) * 0.82 + 28.0,
                                )
                            else:
                                per_deg_lock = 8.0 if (cid == 6 and next_bliz == 36) else 4.0
                                sprint_ev += min(eff_succ_line_ev * 0.45, 22.0 + deg_succ * per_deg_lock)
                            reasons.append(f"🌡️R{next_bliz}锁-20°C成功线")
                            if not hud_tags:
                                hud_tags.append("锁-20°C")
                        else:
                            # 留 8°C（2 级小灯/事件）救场窗，并改用升级后建筑状态防与 delta_t 双计
                            max_future_heat_after = estimate_blizzard_max_future_heat(
                                state,
                                future_wd_rounds,
                                override_levels=post_lvs_g,
                                override_mats=post_mats_g,
                            )
                            rescue_reachable = (eff_new + max_future_heat_after + 8.0) >= -20.0
                            reach_scale = 1.0 if rescue_reachable else 0.55
                            frac_succ = min(1.0, float(deg_succ) / float(gap_succ))
                            urgent_bonus = (
                                min(38.0, abs(slack_if_skip) * 3.5) * min(2.0, float(deg_succ) / 4.0)
                                if must_now_succ
                                else 0.0
                            )
                            sprint_ev += (eff_succ_line_ev * frac_succ * w_push + urgent_bonus) * reach_scale
                            if cid == 6 and next_bliz == 36 and (must_now_succ or slack_if_skip < 4.0):
                                reasons.append(f"🔥冲R36雪灯祭(+{delta_t}°C)")
                                hud_tags.insert(0, f"冲雪灯+{delta_t}°C")
                    # 未在本回合触发升级的建筑蓄水估值（覆盖 delta_t==0 全图蓄水，以及 delta_t>0 时小灯对另一栋建筑的额外蓄水）：
                    # 严格跳过本回合已触发升级的建筑（防与 delta_t 重复计价），并按真实单位建材拉温效率 (25 / c_need) 区分低费餐车 vs 高费无底洞！
                if mat_gains_r and eff_new < -20:
                    b_lvs_r = state.get("building_levels_by_mat") or {}
                    b_mats_r = state.get("building_materials") or {}
                    urg_u = min(24.0, abs(slack_if_skip) * 2.5) if (rem_heat_turns >= 2 and must_now_succ) else 0.0
                    best_r_contrib = 0.0
                    best_r_mk: Optional[int] = None
                    best_r_after = 0
                    raw_res_sum = 0.0
                    max_one_up_ev = 0.0
                    for mk_i, gain_m in mat_gains_r.items():
                        cur_lv_r = max(0, int(b_lvs_r.get(mk_i, 0) or 0))
                        cur_st_r = max(0, int(b_mats_r.get(mk_i, 0) or 0))
                        c_need_r = blizzard_next_building_cost(cid, cur_lv_r, mat_key=mk_i, state=state)
                        if c_need_r is None or c_need_r <= 0:
                            continue
                        # 本回合已触发升级的建筑已计入 delta_t，严禁在蓄水侧重复计价
                        if cur_st_r + gain_m >= int(c_need_r):
                            continue
                        up_deg_r = float(blizzard_upgrade_heat_deg(cur_lv_r + 1))
                        if rem_heat_turns >= 2:
                            one_up_ev = eff_succ_line_ev * min(1.0, up_deg_r / float(gap_succ)) * w_push + urg_u
                        else:
                            # 最后 1 训全图 delta_t==0 时，为暴风雪后快速破极寒保留低费蓄水价值
                            one_up_ev = (85.0 if cid == 6 else 45.0) * (up_deg_r / 4.0)
                        if one_up_ev > max_one_up_ev:
                            max_one_up_ev = one_up_ev
                        rem_gap_r = max(1, int(c_need_r) - cur_st_r)
                        prog_frac = min(1.0, float(gain_m) / float(rem_gap_r))
                        rem_after_r = max(0, rem_gap_r - gain_m)
                        # 单位建材拉温效率（25 材低费档满权 1.0，38/48/58/70 材高费档按 25/c_need 自然衰减；严格保留不动防与 up_deg_r 平方双计）
                        cost_eff = 1.0 if int(c_need_r) <= 25 else max(0.32, 25.0 / float(c_need_r))
                        if rem_heat_turns == 2:
                            # 只剩最后 1 训可点爆：下回合点不爆的高费无底洞大幅折杀（阈值随强化产材加成平滑联动）
                            feas_disc = (
                                0.85 if rem_after_r <= (20.0 + enh_mat_d1)
                                else (0.48 if rem_after_r <= (28.0 + enh_mat_d1) else 0.08)
                            )
                        elif rem_heat_turns == 1:
                            feas_disc = (
                                0.82 if rem_after_r <= (18.0 + enh_mat_d1)
                                else (0.35 if rem_after_r <= (30.0 + enh_mat_d1) else 0.10)
                            )
                        else:
                            feas_disc = (
                                0.78 if rem_after_r <= (18.0 + enh_mat_d1)
                                else (0.52 if rem_after_r <= (28.0 + enh_mat_d2) else 0.22)
                            )
                        contrib_i = one_up_ev * prog_frac * feas_disc * cost_eff
                        raw_res_sum += contrib_i
                        if contrib_i > best_r_contrib:
                            best_r_contrib = contrib_i
                            best_r_mk = mk_i
                            best_r_after = rem_after_r
                    reserve_heat_ev = min(max_one_up_ev * 1.15, raw_res_sum) if max_one_up_ev > 0.0 else 0.0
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
            max_great_heat = estimate_blizzard_max_future_heat(
                state,
                future_wd_rounds,
                optimistic_for_great=True,
                override_levels=post_lvs_g,
                override_mats=post_mats_g,
            )
            max_great_heat_skip = estimate_blizzard_max_future_heat(
                state, future_wd_rounds, optimistic_for_great=True
            )
            # rem_heat_turns >= 3（剩 2+ 训）保留多轮小灯容错；
            # rem_heat_turns == 2（只剩最后 1 训，如 W3 周四）：Exact DP 已按逐级升温真源精确计入 +5°C，
            # 缓冲归零为 0.0，彻底消除物理不可达（如 -1°C 差 6°C 冲 +5°C）时的假阳性「蓄水冲大成功」。
            great_rescue_buf = (4.0 if cid == 6 else 2.0) if rem_heat_turns >= 3 else 0.0
            great_reachable = (
                eff_cur < great_min_temp
                and (
                    (eff_new >= great_min_temp)
                    if rem_heat_turns == 1
                    else ((eff_new + max_great_heat + great_rescue_buf) >= great_min_temp)
                )
            )
            if great_reachable and (delta_t > 0 or rem_heat_turns >= 2):
                arch_key_t, _, _ = fast_strategy_archetype(strategy)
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
                success_cap_g = int(bliz_round_cfg.get("success_all_prop_cap", 0) or 0)
                great_cap_ev = _calc_blizzard_great_cap_ev(
                    state,
                    strategy,
                    next_bliz=next_bliz,
                    delta_cap_g=delta_cap_g,
                    success_cap_g=success_cap_g,
                    rem_tr_g=rem_tr_g,
                    cid=cid,
                )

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
                    # 若 eff_new < -20 已在 A 段享受全额 -20°C 保底蓄水，大成功蓄水仅叠温和边际（0.35×）防双计
                    overlap_g_scale = 1.0 if eff_new >= -20 else 0.35
                    raw_g_res_sum = 0.0
                    max_one_up_g_ev = 0.0
                    for mk_i, gain_m in mat_gains_r.items():
                        cur_lv_g = max(0, int(b_lvs_g.get(mk_i, 0) or 0))
                        cur_st_g = max(0, int(b_mats_g.get(mk_i, 0) or 0))
                        c_need_g = blizzard_next_building_cost(cid, cur_lv_g, mat_key=mk_i, state=state)
                        if c_need_g is None or c_need_g <= 0:
                            continue
                        if cur_st_g + gain_m >= int(c_need_g):
                            continue
                        up_deg_g = float(blizzard_upgrade_heat_deg(cur_lv_g + 1))
                        one_up_g_ev = great_delta_ev * min(1.0, up_deg_g / float(gap_great)) * w_res_g
                        if one_up_g_ev > max_one_up_g_ev:
                            max_one_up_g_ev = one_up_g_ev
                        rem_gap_g = max(1, int(c_need_g) - cur_st_g)
                        prog_frac_g = min(1.0, float(gain_m) / float(rem_gap_g))
                        rem_after_g = max(0, rem_gap_g - gain_m)
                        cost_eff_g = 1.0 if int(c_need_g) <= 25 else max(0.32, 25.0 / float(c_need_g))
                        if rem_heat_turns == 2:
                            feas_disc_g = (
                                0.85 if rem_after_g <= (22.0 + enh_mat_d1)
                                else (0.48 if rem_after_g <= (32.0 + enh_mat_d1) else 0.10)
                            )
                        else:
                            feas_disc_g = (
                                0.80 if rem_after_g <= (22.0 + enh_mat_d1)
                                else (0.55 if rem_after_g <= (34.0 + enh_mat_d2) else 0.25)
                            )
                        raw_g_res_sum += one_up_g_ev * prog_frac_g * feas_disc_g * cost_eff_g * overlap_g_scale
                    great_reserve_ev = (
                        min(max_one_up_g_ev * 1.15 * overlap_g_scale, raw_g_res_sum)
                        if max_one_up_g_ev > 0.0
                        else 0.0
                    )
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


def calc_blizzard_store_ppa_delta_ev(
    delta_ppa_pct: float,
    state: dict,
    strategy: dict,
    *,
    exp_r: int,
    cid: int,
    arch_key: str,
    gold_now: float,
    upgrade_gold_add: float = 0.0,
    witch_active: bool,
    stat_ev_per_raw: float,
    next_sat_r: Optional[int],
    sat_rounds_all: tuple[int, ...],
) -> tuple[float, float]:
    """
    动态估算雪原商店 PPA 提升 +delta_ppa_pct（百分点）的真实期望属性 EV，
    并严格拆分为互斥的两段防止双计：
    - near_shop_ev：即将到来的最近一期周六商店窗口的收益（会随 next_sat_r 过期，走 k_to_next_sat 截止日 ΔP 模型）；
    - later_shops_ev：该期之后剩余所有商店轮次（含大师 ch6 W7 R43/R45/R48 终店清仓）的收益（入 long_passive 守恒池）。

    数学标尺严格锚定 calc_stat_gain_ev（1 EV = 折半前 1 原始属性点，stat_ev_per_raw 自动继承 1200 折半与近顶衰减）：
    - 仅计入与 ΔPPA 构成真乘法的因子（实时货架/名雪折价倍率、羽田/清水升阶、降旗后置乘区），
      严禁将同括号加法项（现有 store_ppa / eff66 / 雪灯祭+30% / 岚山补货+%）错误乘入 ΔPPA；
    - 1041 岚山吟子通过抬高单期货架吸收上限（6 次补货）与多买赠礼比例体现真实增量，1045 白神另计免费手册/笔记基础属性。
    """
    d_pct = float(delta_ppa_pct or 0.0)
    if d_pct <= 0.0 or stat_ev_per_raw <= 0.0:
        return 0.0, 0.0

    has_w7_final = (cid == 6)
    if next_sat_r is not None:
        later_sats = sum(1 for r in sat_rounds_all if r > next_sat_r)
        n_later = later_sats + (1 if has_w7_final else 0)
    else:
        # 大师 ch6 第 7 周平日（R44/R46）仍有 R45/R48 终店清仓；普通 ch7 W6 过后或终局归零
        if has_w7_final and exp_r <= 46:
            n_later = 1
        else:
            return 0.0, 0.0

    _, lineup_set, _lv5, _has_hk, _role_scale, _ = build_lineup_talent_readers(state)
    arash_prof = get_arashiyama_restock_profile(state)
    has_arashiyama = bool(arash_prof.get("active"))
    has_shirakami = 1045 in lineup_set
    has_hinata = 1047 in lineup_set
    has_nayuki = 1019 in lineup_set
    sat_allow = min(170.0, max(0.0, float(get_passive_sat_allowance(state, strategy=strategy) or 0.0)))

    # 1) 单位金币对应的商店基础原始属性（含买5/15/30/60免费赠礼摊入）
    base_raw_per_gold = 0.48 if has_arashiyama else 0.46
    # 实测货架折价倍率 orig_price / paid_price（优先读当前在售属性货真实折价，空架时按 1019 名雪保守回落）
    sum_orig = 0.0
    sum_paid = 0.0
    for it in (state.get("store_items") or []):
        if not isinstance(it, dict) or not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        meta = BLIZZARD_STORE_ITEM_CATALOG.get(iid) or {}
        if meta.get("cat") != "stat" or not meta.get("uses_store_ppa"):
            continue
        orig_p = resolve_blizzard_item_orig_price(it)
        if orig_p is None or orig_p < 30:
            continue
        paid_p = max(15, int(it.get("price", orig_p) or 0))
        sum_orig += float(orig_p)
        sum_paid += float(paid_p)
    if sum_paid > 0.0 and sum_orig > 0.0:
        price_disc_mult = min(1.70, max(1.0, sum_orig / sum_paid))
    elif has_nayuki:
        price_disc_mult = 1.42
    else:
        price_disc_mult = 1.0

    # 与 ΔPPA 构成真乘法的阵容乘区：1011 羽田 / 1023 清水（前置升阶）× 1038 降旗（后置效果激增）
    p_haneda = (0.55 + 0.025 * (_lv5(1011) - 1)) * _role_scale(1011) if 1011 in lineup_set else 0.0
    p_shimizu = (0.40 + 0.025 * (_lv5(1023) - 1)) * _role_scale(1023) if 1023 in lineup_set else 0.0
    up_mult = max(1.0 + p_haneda * 0.35, 1.0 + p_shimizu * 0.25)
    surge_mult = 1.0
    if 1038 in lineup_set:
        p_f = (0.40 + 0.0375 * (_lv5(1038) - 1)) * _role_scale(1038)
        surge_mult += p_f * (0.65 if _has_hk(1038, 2) else 0.50)
    post_ppa_mult = min(1.65, up_mult * surge_mult)
    # 商店流无具体阵容字段（如合成场景）仍保留温和精选书效率系数 1.12
    store_focus_mult = 1.12 if (arch_key == "store" and price_disc_mult <= 1.01 and post_ppa_mult <= 1.01) else 1.0
    eff_raw_per_gold = min(1.25, base_raw_per_gold * price_disc_mult * post_ppa_mult * store_focus_mult)

    # 2) 各流派投入「吃商店 PPA 属性货」的预算占比与单期货架吸收上限
    if arch_key == "store":
        f_store_stat = 0.80
        near_cap = 1050.0 if has_arashiyama else 620.0
        base_wk_inc = 220.0
        near_misc_inc = 55.0
    elif arch_key == "training":
        f_store_stat = 0.52
        near_cap = 650.0 if has_arashiyama else 420.0
        base_wk_inc = 155.0
        near_misc_inc = 50.0
    elif arch_key == "minigame":
        f_store_stat = 0.28
        near_cap = 520.0 if has_arashiyama else 360.0
        base_wk_inc = 155.0
        near_misc_inc = 25.0
    else:  # gacha
        f_store_stat = 0.18
        near_cap = 480.0 if has_arashiyama else 340.0
        base_wk_inc = 155.0
        near_misc_inc = 25.0

    wk_inc = base_wk_inc + sat_allow + (75.0 if has_shirakami else 0.0) + (55.0 if has_hinata else 0.0)
    w7_match_bonus = (140.0 if exp_r <= 44 else 70.0) if (has_w7_final and exp_r <= 46) else 0.0
    # 远期商店有效折现周数：W6->W7 冲刺期 (n_later=1) 保持 1.00 无压缩；早中期 (n_later>=2) 对数凹收敛防跨多周高估
    later_eff_wks = (1.0 + 0.55 * math.log1p(n_later - 1)) if n_later >= 1 else 0.0
    eff_gold_now = max(0.0, float(gold_now) + max(0.0, float(upgrade_gold_add)))

    # 3) 拆清近端最近一期周六窗口 vs 远端后续商店的资金分配（W6 雪灯祭倾仓 vs W5 囤金进雪灯祭）
    if next_sat_r is None:
        g_near_stat = 0.0
        g_later_tot = min(near_cap * 1.15, eff_gold_now + w7_match_bonus + (60.0 if has_shirakami else 0.0))
        g_later_stat = g_later_tot * f_store_stat
    else:
        if n_later == 0:
            near_cash_share = 1.00
        elif cid == 6 and exp_r >= 36:
            near_cash_share = 0.80 if witch_active else 0.58
        elif cid == 6 and 29 <= exp_r <= 33 and is_ch6_snow_lantern_reachable(state, exp_r):
            near_cash_share = 0.30 if arch_key == "store" else 0.22
        else:
            near_cash_share = 0.42 if arch_key == "store" else 0.38

        near_extra_inc = sat_allow + (75.0 if has_shirakami else 0.0) + near_misc_inc
        g_near_raw = eff_gold_now * near_cash_share + near_extra_inc
        g_near_tot = min(near_cap, g_near_raw)
        g_near_overflow = max(0.0, g_near_raw - g_near_tot)
        g_near_stat = g_near_tot * f_store_stat

        if n_later > 0:
            g_later_raw = (eff_gold_now * (1.0 - near_cash_share) + g_near_overflow) * 0.90 + wk_inc * later_eff_wks + w7_match_bonus
            g_later_tot = min(near_cap * max(1.0, later_eff_wks * 1.05), g_later_raw)
            g_later_stat = g_later_tot * f_store_stat
        else:
            g_later_stat = 0.0

    # 1045 白神每期商店免费送吃商店 PPA 的手册/笔记（均值约 +55 原始属性基数）
    free_raw_near = 55.0 if (has_shirakami and next_sat_r is not None) else 0.0
    free_raw_later = 55.0 * later_eff_wks if (has_shirakami and n_later > 0) else 0.0

    d_frac = d_pct / 100.0
    near_ev = d_frac * (g_near_stat * eff_raw_per_gold + free_raw_near) * stat_ev_per_raw
    later_ev = d_frac * (g_later_stat * eff_raw_per_gold + free_raw_later) * stat_ev_per_raw
    # 早中期（n_later >= 2）剩余平日充裕，远期商店 PPA 收益受低机会成本未来白圈替代上界约束，
    # 超出 120 EV 部分按 0.45 凹斜率平滑收敛，避免 W3/W4 营舍 Lv.6 (+23%) 反压 180+ 三彩；W6/W7 不压缩。
    if n_later >= 2 and later_ev > 120.0:
        later_ev = 120.0 + (later_ev - 120.0) * 0.45
    return near_ev, later_ev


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
    wd_rounds = blizzard_weekday_rounds_for_state(state)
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
    lamp_info = get_blizzard_lamp_info(state)
    has_lamp = bool(lamp_info["has_lamp"])
    lamp_3star = has_lamp and int(lamp_info["awake_level"]) >= 3
    lamp_stat_scale = 1.0 if has_lamp else (1.0 / 1.2)
    arch_key, _, _ = fast_strategy_archetype(strategy)
    gold_now = float(state.get("gold", 0) or 0)
    cur_temp = get_blizzard_temperature(state)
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

    stat_ev_per_raw = _rand_stat_ev(20.0) / 20.0
    enh_lv_opt = get_effective_season_enhance_total_lv(state)
    enh_lv_i = int(enh_lv_opt) if enh_lv_opt is not None else 0
    # 80~179 级 (+3) 实测基线：W1~W3 温泉前单刀常态 16 材、W4+ 温泉加持后均值 18 材；随 60/80/180/250 级强化加成自动偏移
    mat_avg_gain = max(10.0, (16.0 if exp_r <= 21 else 18.0) + get_blizzard_enhance_mat_delta(state))

    def _compress_guaranteed_onetime(
        onetime_val: float,
        *,
        mk_i: int = 0,
        target_lv: int = 0,
        cost_mats: int = 0,
        p_skip: Optional[float] = None,
    ) -> float:
        """早中期对不会过期的一次性断崖大礼包施加统一机会成本替代上界凹折减：
        - 按自然跳过可达概率 p_skip 在 [0.65, 0.95] 区间平滑过渡，彻底取消 3★ Lv.9 静态硬豁免；
        - 拐点 ot_knee = max(75.0, 95.0 * min(1.0, turns_need / 2.8))，兼顾低费防虚高与高费长周期档位；
        - 临近末班车（rem_wd_after <= 3）或跳过自然不可达（p_skip <= 0.65）始终保留全额 onetime。"""
        t_p = 1.0 if p_skip is None else max(0.0, min(1.0, (float(p_skip) - 0.65) / 0.30))
        if rem_wd_after <= 3 or t_p <= 0.0:
            return onetime_val
        eff_cost = float(cost_mats) if cost_mats > 0 else mat_avg_gain * 2.0
        turns_need = eff_cost / max(1.0, mat_avg_gain)
        s_turn = min(1.0, turns_need / 2.8)
        ot_knee = max(75.0, 95.0 * s_turn)
        if onetime_val <= ot_knee:
            return onetime_val
        base_slope = max(0.25, 1.0 - 0.15 * float(rem_wd_after - 3))
        eff_slope = 1.0 - t_p * (1.0 - base_slope)
        return ot_knee + (onetime_val - ot_knee) * eff_slope

    def _compress_guaranteed_static(
        onetime_val: float,
        long_passive_val: float,
        *,
        mk_i: int = 0,
        target_lv: int = 0,
        cost_mats: int = 0,
        p_skip: Optional[float] = None,
    ) -> float:
        """早中期（rem_wd_after >= 6）对不会过期的常驻总包
        （compressed(onetime) + long_passive）施加按回合数与 p_skip 联合标定的替代成本上界凹折减：
        - 替代上界 rep_cap = max(135.0, 294.0 * min(1.0, turns_need / 2.8))（turns_need <= 2.8 严等于 turns_need * 105.0），
          既消除 140/180 级降耗单材 EV 倒挂悖论，又封顶高费长周期档位避免无限上浮；
        - 按自然跳过可达概率 p_skip 在 [0.65, 0.95] 平滑启用压缩，W6/W7 冲刺（rem_wd_after <= 5）或跳过不可达时不折减。"""
        ot_c = _compress_guaranteed_onetime(
            onetime_val, mk_i=mk_i, target_lv=target_lv, cost_mats=cost_mats, p_skip=p_skip
        )
        raw_guar = ot_c + long_passive_val
        t_p = 1.0 if p_skip is None else max(0.0, min(1.0, (float(p_skip) - 0.65) / 0.30))
        if rem_wd_after <= 5 or t_p <= 0.0:
            return raw_guar
        eff_cost = float(cost_mats) if cost_mats > 0 else mat_avg_gain * 2.0
        turns_need = eff_cost / max(1.0, mat_avg_gain)
        s_turn = min(1.0, turns_need / 2.8)
        rep_cap = max(135.0, 294.0 * s_turn)
        if raw_guar <= rep_cap:
            return raw_guar
        base_slope = max(0.25, 1.0 - 0.12 * float(rem_wd_after - 5))
        eff_slope = 1.0 - t_p * (1.0 - base_slope)
        return rep_cap + (raw_guar - rep_cap) * eff_slope

    def _eval_single_level_up_breakdown(mk_i: int, target_lv: int) -> dict:
        """
        将建筑 mk_i 升至 target_lv 的全部非即时温度价值按性质拆分为：
        - onetime: 不会过期的一次性礼包（同级金币奖励与 3★ 馈赠合并估值防重复吃高斜率）
        - gold_ev: 其中一次性金币对应的 EV（供周五现金流微溢价参考）
        - long_passive: 剩余整局的长期持续被动总池（不含最近一期会过期的 Lv.3 截止日单期与近端周六商店 PPA）
        - per_train_rate: 每训练回合生效的持续被动速率（用于算提前生效时间差）
        - per_week_rate: 每周末消费窗口生效的非商店周 PPA 速率（营舍/扭蛋小游戏）
        - deadline_ev / deadline_k: 最近一期会过期的 Lv.3 周期窗口收益及距截止日剩余平日回合数 K
        - shop_near_ev: 最近一期周六商店（next_sat_r）会过期的商店 PPA 收益（严格与 long_passive 互斥防双计）
        """
        onetime = 0.0
        long_passive = 0.0
        per_train_rate = 0.0
        per_week_rate = 0.0
        deadline_ev = 0.0
        deadline_k: Optional[int] = None
        shop_near_ev = 0.0
        total_gold_reward = 0.0
        total_store_ppa_delta = 0.0

        def _add_store_ppa_delta(delta_pct: float) -> None:
            nonlocal total_store_ppa_delta
            if delta_pct > 0.0:
                total_store_ppa_delta += float(delta_pct)

        # 1) 直接升级奖励（目录 Lv.1~9 按 3★薪火之灯 ×1.2 记，无灯按 /1.2 折回；r3 实锤 Lv.10+ 不受 3★ 灯缩放；显式 {} 表示 0 直接奖励）
        #    Lv.8(+80) / Lv.11(+120) 双上限按 BLIZZARD_BUILDING_CAP_DIMS 固定分配（球场=投射/意识、餐车=体能/防守、营舍=弹跳/运控）
        eff_lamp_scale = lamp_stat_scale if target_lv <= 9 else 1.0
        cap_dims = BLIZZARD_BUILDING_CAP_DIMS.get(mk_i) or (rec_stats[:2] if len(rec_stats) >= 2 else (101, 102))
        if mk_i == 23:  # 球场
            court_tbl = BLIZZARD_BUILDING_UPGRADE_REWARDS["court"]
            rew = court_tbl[target_lv] if target_lv in court_tbl else ({} if target_lv >= 10 else {"stat": 18})
            if rew.get("stat"):
                onetime += _rand_stat_ev(float(rew["stat"]) * eff_lamp_scale)
            if rew.get("dual_prop_max"):
                cap_g = int(rew["dual_prop_max"])
                onetime += sum(calc_blizzard_cap_ev_single(dk, cap_g, state, strategy, rem_trains) for dk in cap_dims)
        elif mk_i == 22:  # 餐车
            diner_tbl = BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"]
            rew = diner_tbl[target_lv] if target_lv in diner_tbl else ({"gold": 20} if target_lv >= 10 else {"gold": 24})
            if rew.get("gold"):
                total_gold_reward += float(rew["gold"]) * eff_lamp_scale
            if rew.get("dual_prop_max"):
                cap_g = int(rew["dual_prop_max"])
                onetime += sum(calc_blizzard_cap_ev_single(dk, cap_g, state, strategy, rem_trains) for dk in cap_dims)
        else:  # 21 营舍
            camp_key = "camp_ch6" if cid == 6 else "camp_ch7"
            camp_tbl = BLIZZARD_BUILDING_UPGRADE_REWARDS[camp_key]
            rew = camp_tbl[target_lv] if target_lv in camp_tbl else ({} if (cid == 6 and target_lv >= 10) else {"stat": 18})
            if rew.get("stat"):
                onetime += _rand_stat_ev(float(rew["stat"]) * eff_lamp_scale)
            if rew.get("dual_prop_max"):
                cap_g = int(rew["dual_prop_max"])
                onetime += sum(calc_blizzard_cap_ev_single(dk, cap_g, state, strategy, rem_trains) for dk in cap_dims)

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
                    m_cnt = float(count_maxed_crit_cards(raw_tm, c2cfg, state=state))
                    for kid_t, cur_tv in raw_tm.items():
                        cfg_t = int(c2cfg.get(kid_t, kid_t))
                        cur_vi = min(100, max(0, int(cur_tv or 0)))
                        if cur_vi < 100:
                            onetime += eval_single_card_trammel_gain_ev(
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
            elif target_lv != 11:
                # Lv.11 为纯投射/意识双上限 +120（0% 训练加成），不再虚给训练被动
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
            diner_ppa_delta = get_blizzard_diner_eff_ppa_delta(target_lv, enh_lv_i)
            _add_store_ppa_delta(diner_ppa_delta)
        else:
            camp_ppa_delta = get_blizzard_camp_eff_ppa_delta(target_lv, enh_lv_i)
            if camp_ppa_delta > 0.0:
                if arch_key == "gacha":
                    _diner_lv_now = int(b_lvs.get(22, 0) or 0)
                    if target_lv <= 5:
                        if exp_r <= 5 and _diner_lv_now < 3 and target_lv <= 3:
                            # W1 扭蛋流低营舍蓄水期不抽常规属性蛋，餐车未达 Lv3 前下调营舍早期固定 gPPA
                            camp_eff_wks = min(rem_wks, 2.2)
                            camp_rate = camp_ppa_delta * 0.75
                        else:
                            camp_eff_wks = min(rem_wks, 2.8)
                            camp_rate = camp_ppa_delta * 1.35
                    else:
                        camp_eff_wks = min(max(rem_wks, 2.2 if exp_r <= 40 else rem_wks), 3.6)
                        camp_rate = camp_ppa_delta * 1.45
                    long_passive += camp_eff_wks * camp_rate
                    per_week_rate += camp_rate
                elif arch_key == "minigame":
                    camp_rate = camp_ppa_delta * 0.85
                    long_passive += rem_wks * camp_rate
                    per_week_rate += camp_rate
                else:
                    camp_rate = camp_ppa_delta * 0.14
                    long_passive += rem_wks * camp_rate
                    per_week_rate += camp_rate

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
                # 球场 Lv.3 (9910203→9406012 器材擅长出现率 +20% + 9962100 打工零用钱 +20)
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
        if (target_lv in (3, 6) and enh_lv_i >= 40) or (target_lv == 9 and enh_lv_i >= 240):
            other_lvs = [int(b_lvs.get(ok, 0) or 0) for ok in (21, 22, 23) if ok != mk_i]
            if other_lvs:
                if min(other_lvs) >= target_lv:
                    onetime += 10.0
                elif max(other_lvs) >= target_lv:
                    onetime += 4.0

        # 6) 三建筑 Lv.6 / Lv.9 两层跨流派联动：
        #    - 第 1 层（自带常驻 9958615~9958618）：Lv.6/Lv.9 无论强化等级均生效；
        #    - 第 2 层（强化树 100 级 Lv.6 9980001~9980005 / 390 级 Lv.9）：达门槛后额外叠加。
        def _apply_cross_link_cfg(link_cfg: Optional[dict], *, is_enhance_layer: bool = False) -> None:
            nonlocal long_passive, per_train_rate, per_week_rate
            if not link_cfg:
                return
            verify_scale = 1.0 if link_cfg.get("verified", True) else 0.70
            l_kind = link_cfg.get("kind")
            pct_v = float(link_cfg.get("pct", 0) or 0)
            if l_kind == "train_main_pct":
                sub_v = float(link_cfg.get("sub_pct", 0) or 0)
                eff_p = pct_v + 0.40 * sub_v
                tr_l = eff_p * (0.17 if arch_key == "training" else 0.09) * verify_scale
                long_passive += rem_trains * tr_l
                per_train_rate += tr_l
            elif l_kind == "gacha_minigame_ppa_pct":
                eff_w_g = min(max(rem_wks, 1.5 if exp_r <= 40 else rem_wks), 3.2)
                # 扭蛋流在 W4~W7 投入 1800~2500+ 金，每 1% 扭蛋 PPA 约 2.6~3.0 EV/周；非扭蛋流保持温和标尺
                if arch_key == "gacha":
                    unit_g = 3.0 if is_enhance_layer else 2.2
                elif arch_key == "minigame":
                    unit_g = 1.4 if is_enhance_layer else 1.0
                else:
                    unit_g = 0.45
                g_rate = pct_v * unit_g * verify_scale
                long_passive += eff_w_g * g_rate
                per_week_rate += g_rate
            elif l_kind == "store_ppa_pct":
                _add_store_ppa_delta(pct_v * verify_scale)

        if target_lv in (6, 9):
            _apply_cross_link_cfg((BLIZZARD_BUILTIN_CROSS_BUILDING_LINKS.get(target_lv) or {}).get(mk_i), is_enhance_layer=False)
        cross_tier = 100 if (target_lv == 6 and enh_lv_i >= 100) else (390 if (target_lv == 9 and enh_lv_i >= 390) else 0)
        if cross_tier:
            _apply_cross_link_cfg((BLIZZARD_CROSS_BUILDING_LINKS.get(cross_tier) or {}).get(mk_i), is_enhance_layer=True)

        # 同级全部商店 PPA 增量（含餐车自身 + 自带跨建筑联动 + 100/390 强化联动）严格合并为单次调用，
        # 避免拆分两次调用绕过 _calc_blizzard_store_ppa_delta_ev 的 120 EV 凹折减上限！
        if total_store_ppa_delta > 0.0:
            up_gold_add = total_gold_reward + (
                float(BLIZZARD_BUILDING_LV3_PASSIVES[22]["sat_gold_bonus"])
                if (mk_i == 22 and target_lv == 3)
                else 0.0
            )
            v_near_s, v_later_s = calc_blizzard_store_ppa_delta_ev(
                total_store_ppa_delta,
                state,
                strategy,
                exp_r=exp_r,
                cid=cid,
                arch_key=arch_key,
                gold_now=gold_now,
                upgrade_gold_add=up_gold_add,
                witch_active=witch_active,
                stat_ev_per_raw=stat_ev_per_raw,
                next_sat_r=next_sat_r,
                sat_rounds_all=sat_rounds_all,
            )
            shop_near_ev += v_near_s
            long_passive += v_later_s

        return {
            "onetime": onetime,
            "gold_ev": gold_ev_part,
            "long_passive": long_passive,
            "per_train_rate": per_train_rate,
            "per_week_rate": per_week_rate,
            "deadline_ev": deadline_ev,
            "deadline_k": deadline_k,
            "shop_near_ev": shop_near_ev,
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

    # 当前温度已锁定的下轮暴风雪保底全建材：
    # - 长期材料守恒池（1A / 2-partial）始终基于原始存量，确保各周材料边际单调连续无跨周断崖；
    # - storm_before_shop_mat（仅 R21 W3 平日且 T>=-20）：严格先于 W3 周日商店，专门用于推移「周日商店 PPA / 周被动窗口」
    #   （消除营舍 28/30 假错过本周商店 +95 EV 挽损，同时补回餐车 19→34/38 借 R21 +10 升 Lv7 的周日商店收益）；
    # - storm_tot_mat（R8/R21/R36 已锁 -20°C）：用于扣减终局末班车防错过概率（p_miss_forever / p_finish_after），
    #   避免已由暴风雪锁定跨级的建筑仍虚算终局错过挽损。
    storm_before_shop_mat, storm_after_shop_mat = _get_locked_blizzard_free_mats(cid, exp_r, cur_temp)
    storm_tot_mat = storm_before_shop_mat + storm_after_shop_mat

    for mk_i, gain_m in sorted(mat_gains.items()):
        cur_lv = int(b_lvs.get(mk_i, 0) or 0)
        cur_stock = int(b_mats.get(mk_i, 0) or 0)
        sim_lv = cur_lv
        cur_sim_stock = cur_stock
        rem_gain = int(gain_m)
        segments_3b: list[dict] = []

        # 1) 本回合直接触发升级的每一级：严格按实际补缺材料 used_m / c_need 守恒归属，绝不把溢出材重复算进本级！
        while rem_gain > 0:
            c_need = blizzard_next_building_cost(cid, sim_lv, mat_key=mk_i, state=state)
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
            end_gap_before = max(0, gap_before - storm_tot_mat)
            p_miss_forever = (
                0.0 if end_gap_before <= 0 else (1.0 - blizzard_material_reach_prob(rem_wd_after, end_gap_before, avg_gain=mat_avg_gain))
            )
            p_skip_s1 = 1.0 - p_miss_forever
            # 终局死胡同级离散回合底线（如 3★ 营舍 Lv.9 后接 0 收益 Lv.10）：
            # 仅当跳过后仍须自行补材（end_gap_before > 0，非由暴风雪保底免费锁定）时，
            # 训练按整回合离散消费才存在溢出报废风险，故有效份额不低于 1 刀占比（封顶 0.32）
            if lamp_3star and mk_i == 21 and sim_lv == 9 and arch_key != "gacha" and end_gap_before > 0:
                mat_share = max(mat_share, min(0.32, float(min(int(gain_m), int(round(mat_avg_gain)))) / float(max(1, c_need_i))))
            static_full = bd["onetime"] + bd["long_passive"]
            static_guar = _compress_guaranteed_static(
                bd["onetime"], bd["long_passive"], mk_i=mk_i, target_lv=sim_lv, cost_mats=c_need_i, p_skip=p_skip_s1
            )
            segments_3b.append({
                "seg_lv": sim_lv - 1,
                "cost_i": c_need_i,
                "gap_before": gap_before,
                "used_m": used_m,
                "v_l1_guar": static_guar,
                "w_l1": 1.0,
            })

            # 1A) 纯材料边际基底（全生命周期从 0 -> c_need 严格守恒累加至 100%）
            ev_up = mat_share * static_guar

            # 1B) 整局末班车防错过：扣减已锁暴风雪保底送材后的剩余缺口，仅在跳过真可能凑不齐时计入全额 static_full 挽损
            if p_miss_forever > 0.0:
                ev_up += p_miss_forever * max(0.0, static_full - ev_up)

            # 1C) 硬截止日单期窗口收益：
            #     - Lv.3 周期被动（周五晚 +20体 / 周六早 +30金）严格早于 R8/R21/R36，始终按原始 gap_before 计价；
            #     - 近端周末商店 PPA：当 storm_before_shop_mat == 0 时在此按原始 gap_before 计价；
            #       当 storm_before_shop_mat > 0（R21 先于 W3 周日商店）时交由下方 1C-R21 推移态统一精确结算。
            if bd["deadline_ev"] > 0.0 and bd["deadline_k"] is not None:
                dp_dl = 1.0 - blizzard_material_reach_prob(int(bd["deadline_k"]), gap_before, avg_gain=mat_avg_gain)
                ev_up += dp_dl * bd["deadline_ev"]
            if storm_before_shop_mat <= 0 and bd["shop_near_ev"] > 0.0 and next_sat_r is not None:
                dp_shop = 1.0 - blizzard_material_reach_prob(k_to_next_sat, gap_before, avg_gain=mat_avg_gain)
                ev_up += dp_shop * bd["shop_near_ev"]

            # 1D) 持续被动提前生效的时间差溢价（严格在 1B 互斥事件 1 - p_miss_forever 下计入，防与末班车挽损双计）
            if p_miss_forever < 1.0:
                p_finish_later = 1.0 - p_miss_forever
                if bd["per_train_rate"] > 0.0 and rem_trains > 0 and rem_wd_after > 0:
                    e_delay_tr = min(
                        float(rem_trains),
                        float(rem_wd_after),
                        min(3.5, max(1.0, float(gap_before) / mat_avg_gain) / 0.45),
                    )
                    ev_up += p_finish_later * (1.0 - mat_share) * e_delay_tr * bd["per_train_rate"]
                if storm_before_shop_mat <= 0 and bd["per_week_rate"] > 0.0 and next_sat_r is not None:
                    dp_wk = 1.0 - blizzard_material_reach_prob(k_to_next_sat, gap_before, avg_gain=mat_avg_gain)
                    ev_up += p_finish_later * (1.0 - mat_share) * dp_wk * bd["per_week_rate"]

            # 1E) 周五压线现金流微溢价（仅明天立刻进周六商店且手头金币偏紧时给温和周转分，非周五不虚抬）
            if bd["gold_ev"] > 0.0 and next_sat_r is not None and k_to_next_sat == 0 and gold_now < 260.0:
                ev_up += 0.15 * (1.0 - mat_share) * bd["gold_ev"]

            total_bldg_ev += ev_up

        # 2) 未触发升级的新增材料 / 升级后结转的剩余溢出 rem_gain：按下一级进度与终局达标概率平滑计价 + 截止日蓄水窗口
        if rem_gain > 0:
            nxt_cost = blizzard_next_building_cost(cid, sim_lv, mat_key=mk_i, state=state)
            if nxt_cost is not None and nxt_cost > 0:
                nxt_cost_i = int(nxt_cost)
                frac = min(1.0, float(rem_gain) / float(nxt_cost_i))
                if frac > 0.0:
                    nxt_bd = _eval_single_level_up_breakdown(mk_i, sim_lv + 1)
                    nxt_gap_before = max(1, nxt_cost_i - cur_sim_stock)
                    nxt_gap_after = max(0, nxt_gap_before - rem_gain)
                    # 终局凑齐概率 × 0.90 温和折现（扣减已锁暴风雪保底材），并在终局末班车阶段 (rem_wd_after <= 6) 与真实终局达标 ΔP（全额 onetime）取大防低估
                    end_nxt_before = max(0, nxt_gap_before - storm_tot_mat)
                    end_nxt_after = max(0, nxt_gap_after - storm_tot_mat)
                    p_finish_before = (
                        1.0 if end_nxt_before <= 0 else blizzard_material_reach_prob(rem_wd_after, end_nxt_before, avg_gain=mat_avg_gain)
                    )
                    p_finish_after = (
                        1.0 if end_nxt_after <= 0 else blizzard_material_reach_prob(rem_wd_after, end_nxt_after, avg_gain=mat_avg_gain)
                    )
                    nxt_static_full = nxt_bd["onetime"] + nxt_bd["long_passive"]
                    nxt_static_guar = _compress_guaranteed_static(
                        nxt_bd["onetime"], nxt_bd["long_passive"],
                        mk_i=mk_i, target_lv=sim_lv + 1, cost_mats=nxt_cost_i, p_skip=p_finish_before,
                    )
                    segments_3b.append({
                        "seg_lv": sim_lv,
                        "cost_i": nxt_cost_i,
                        "gap_before": nxt_gap_before,
                        "used_m": rem_gain,
                        "v_l1_guar": nxt_static_guar,
                        "w_l1": 0.90 * p_finish_after,
                    })
                    partial_ev = (frac * (0.90 * p_finish_after)) * nxt_static_guar
                    if rem_wd_after <= 6 and end_nxt_before > end_nxt_after:
                        dp_end_res = max(0.0, p_finish_after - p_finish_before)
                        partial_ev = max(partial_ev, dp_end_res * nxt_static_full)
                    # 若在 R5/R19 已锁 -20°C 保底送材时，rem_gain 已把该建筑推入暴风雪必升射程，
                    # 其跨轮升温收益已在 calc_blizzard_temperature_ev 的 carry_adj 中精确计价，此处不重复叠 future_heat_unit 防断崖双计
                    storm_pushed_up = (
                        exp_r in (5, 19)
                        and cur_temp >= -20
                        and storm_tot_mat > 0
                        and (cur_sim_stock + storm_tot_mat) < nxt_cost_i <= (cur_sim_stock + rem_gain + storm_tot_mat)
                    )
                    total_bldg_ev += partial_ev + (0.0 if storm_pushed_up else frac * (future_heat_unit * 0.55))

                    # 截止日蓄水窗口（Lv.3 截止日始终走原始存量；商店/周被动窗口在 storm_before_shop_mat==0 时走原始存量）
                    if nxt_bd["deadline_ev"] > 0.0 and nxt_bd["deadline_k"] is not None and int(nxt_bd["deadline_k"]) >= 1:
                        dl_k = int(nxt_bd["deadline_k"])
                        dp_res = max(
                            0.0,
                            blizzard_material_reach_prob(dl_k, nxt_gap_after, avg_gain=mat_avg_gain)
                            - blizzard_material_reach_prob(dl_k, nxt_gap_before, avg_gain=mat_avg_gain),
                        )
                        total_bldg_ev += dp_res * nxt_bd["deadline_ev"]
                    if storm_before_shop_mat <= 0 and nxt_bd["shop_near_ev"] > 0.0 and next_sat_r is not None and k_to_next_sat >= 1:
                        dp_shop_res = max(
                            0.0,
                            blizzard_material_reach_prob(k_to_next_sat, nxt_gap_after, avg_gain=mat_avg_gain)
                            - blizzard_material_reach_prob(k_to_next_sat, nxt_gap_before, avg_gain=mat_avg_gain),
                        )
                        total_bldg_ev += dp_shop_res * nxt_bd["shop_near_ev"]
                    if storm_before_shop_mat <= 0 and nxt_bd["per_week_rate"] > 0.0 and next_sat_r is not None and k_to_next_sat >= 1:
                        dp_wk_res = max(
                            0.0,
                            blizzard_material_reach_prob(k_to_next_sat, nxt_gap_after, avg_gain=mat_avg_gain)
                            - blizzard_material_reach_prob(k_to_next_sat, nxt_gap_before, avg_gain=mat_avg_gain),
                        )
                        total_bldg_ev += dp_wk_res * nxt_bd["per_week_rate"]

        # 2B) 1C-R21 专属商店/周被动窗口（仅 W3 平日 R16~R19 且 T>=-20 锁定 R21 保底送材时生效）：
        #     由于 R21 暴风雪严格结算在 W3 周日商店前且同货架可无损延后至周日购买，商店/周被动窗口按「存量 + R21 保底材」
        #     作为基准态精确算 ΔP：
        #     - 营舍 28/30 + R21(+10) = Lv.6(8/38)：周五补 2 材不再虚算 +95 EV 错过 W3 商店挽损；
        #     - 餐车 19/38 + R21(+10) = 29/38：周五加 15 材跨过 38 锁周日 Lv.7，自动补回当期商店 PPA 收益！
        if storm_before_shop_mat > 0 and next_sat_r is not None:
            sh_lv, sh_stock, _ = _advance_building_stock(
                cid, cur_lv, cur_stock, storm_before_shop_mat, mat_key=mk_i, state=state
            )
            sh_rem = int(gain_m)
            while sh_rem > 0:
                sh_need = blizzard_next_building_cost(cid, sh_lv, mat_key=mk_i, state=state)
                if sh_need is None or sh_need <= 0:
                    break
                sh_need_i = int(sh_need)
                sh_gap = max(1, sh_need_i - sh_stock)
                if sh_rem < sh_gap:
                    break
                sh_used = sh_gap
                sh_rem -= sh_used
                sh_stock = 0
                sh_lv += 1
                sh_bd = _eval_single_level_up_breakdown(mk_i, sh_lv)
                sh_share = min(1.0, float(sh_used) / float(max(1, sh_need_i)))
                if sh_bd["shop_near_ev"] > 0.0:
                    dp_shop = 1.0 - blizzard_material_reach_prob(k_to_next_sat, sh_gap, avg_gain=mat_avg_gain)
                    total_bldg_ev += dp_shop * sh_bd["shop_near_ev"]
                if sh_bd["per_week_rate"] > 0.0:
                    p_fin_sh = blizzard_material_reach_prob(rem_wd_after, sh_gap, avg_gain=mat_avg_gain)
                    dp_wk = 1.0 - blizzard_material_reach_prob(k_to_next_sat, sh_gap, avg_gain=mat_avg_gain)
                    total_bldg_ev += p_fin_sh * (1.0 - sh_share) * dp_wk * sh_bd["per_week_rate"]
            if sh_rem > 0 and k_to_next_sat >= 1:
                sh_nxt_cost = blizzard_next_building_cost(cid, sh_lv, mat_key=mk_i, state=state)
                if sh_nxt_cost is not None and sh_nxt_cost > 0:
                    sh_nxt_bd = _eval_single_level_up_breakdown(mk_i, sh_lv + 1)
                    sh_gap_before = max(1, int(sh_nxt_cost) - sh_stock)
                    sh_gap_after = max(0, sh_gap_before - sh_rem)
                    if sh_nxt_bd["shop_near_ev"] > 0.0:
                        dp_shop_res = max(
                            0.0,
                            blizzard_material_reach_prob(k_to_next_sat, sh_gap_after, avg_gain=mat_avg_gain)
                            - blizzard_material_reach_prob(k_to_next_sat, sh_gap_before, avg_gain=mat_avg_gain),
                        )
                        total_bldg_ev += dp_shop_res * sh_nxt_bd["shop_near_ev"]
                    if sh_nxt_bd["per_week_rate"] > 0.0:
                        dp_wk_res = max(
                            0.0,
                            blizzard_material_reach_prob(k_to_next_sat, sh_gap_after, avg_gain=mat_avg_gain)
                            - blizzard_material_reach_prob(k_to_next_sat, sh_gap_before, avg_gain=mat_avg_gain),
                        )
                        total_bldg_ev += dp_wk_res * sh_nxt_bd["per_week_rate"]

        # 3) 雪原扭蛋流 W1 餐车 Lv0->Lv3 阶梯前瞻（严格限定 arch_key=="gacha"、mk_i==22、cur_lv<2、exp_r<=5）：
        #    仅针对消耗在 Lv0->Lv2 阶段的材料（与已进入 Lv2->Lv3 的 nxt_bd 严格互斥零双计），克服单级贪心近视，
        #    使 W1 餐车 Lv0->1 / Lv1->2 合理领先营舍与球场（防 W1 周五断钱 + 抢吃 W1 周六 +30 金），且不碾压大彩训。
        if arch_key == "gacha" and mk_i == 22 and cur_lv < 2 and exp_r <= 5:
            c0 = int(blizzard_next_building_cost(cid, 0, mat_key=22, state=state) or 10)
            c1 = int(blizzard_next_building_cost(cid, 1, mat_key=22, state=state) or 15)
            c2 = int(blizzard_next_building_cost(cid, 2, mat_key=22, state=state) or 20)
            gap_to_lv2 = max(0, (c0 + c1 if cur_lv == 0 else c1) - cur_stock)
            used_pre_lv2 = min(int(gain_m), gap_to_lv2)
            rem_to_lv3 = max(c2, gap_to_lv2 + c2)
            if used_pre_lv2 > 0 and rem_to_lv3 > 0:
                bd_lv3 = _eval_single_level_up_breakdown(22, 3)
                lv3_core = bd_lv3["onetime"] + bd_lv3["long_passive"]
                if exp_r <= 4 or int(gain_m) >= rem_to_lv3:
                    lv3_lookahead_pool = lv3_core + 0.65 * bd_lv3["deadline_ev"]
                    disc = 0.28
                else:
                    lv3_lookahead_pool = lv3_core
                    disc = 0.24
                total_bldg_ev += lv3_lookahead_pool * (float(used_pre_lv2) / float(rem_to_lv3)) * disc

        # 3B) 通用多级建筑「低谷穿透」分段上包络前瞻（exp_r >= 22，按每段实际消费区间 seg 独立向后扫 4 级覆盖 Lv.9~12）：
        #     - 根治单级近视与跨级溢出断崖：无论单刀升穿 1 级还是溢出进下一级（含 cur_lv=5→6 溢出进 6→7），
        #       均按各互斥消耗段独立计算上包络穿透，避免跨级瞬间丢失溢出段的穿透价值；
        #     - 上包络守恒：各段仅针对自身消耗材料 used_pre，当且仅当「含后续可达高峰的摊薄单材率 > 本段既有单材率」时补齐差额；
        #     - 远端 lv_j 压缩严格按单级满费 c_j_i 的自然可达概率 p_skip 标定，终局末班车 (rem_wd_after <= 6) 采用严格伸缩 ΔP。
        if exp_r >= 22 and segments_3b:
            p_chase = 0.74
            for seg in segments_3b:
                seg_lv = int(seg["seg_lv"])
                used_pre = int(seg["used_m"])
                if seg_lv < 6 or used_pre <= 0:
                    continue
                c_l1_i = int(seg["cost_i"])
                gap_l1 = int(seg["gap_before"])
                v_l1_guar = float(seg["v_l1_guar"])
                w_l1 = float(seg["w_l1"])
                base_rate_l1 = (w_l1 * v_l1_guar) / float(c_l1_i)
                cum_cost = c_l1_i
                cum_gap = gap_l1
                cum_val = w_l1 * v_l1_guar
                best_bundle_rate = base_rate_l1
                dp_endgame_uplift = 0.0
                for step_k in range(2, 6):
                    lv_j = seg_lv + step_k
                    c_j = blizzard_next_building_cost(cid, lv_j - 1, mat_key=mk_i, state=state)
                    if not c_j or c_j <= 0:
                        break
                    c_j_i = int(c_j)
                    cum_cost += c_j_i
                    cum_gap += c_j_i
                    bd_j = _eval_single_level_up_breakdown(mk_i, lv_j)
                    v_j_full = bd_j["onetime"] + bd_j["long_passive"]
                    end_j_single = max(0, c_j_i - storm_tot_mat)
                    p_skip_j_nat = (
                        1.0 if end_j_single <= 0
                        else blizzard_material_reach_prob(rem_wd_after, end_j_single, avg_gain=mat_avg_gain)
                    )
                    v_j_guar = _compress_guaranteed_static(
                        bd_j["onetime"], bd_j["long_passive"],
                        mk_i=mk_i, target_lv=lv_j, cost_mats=c_j_i, p_skip=p_skip_j_nat,
                    )
                    if v_j_full <= 0.0 and v_j_guar <= 0.0:
                        continue
                    rem_after_pre_j = max(0, cum_gap - used_pre - storm_tot_mat)
                    rem_skip_j = max(0, cum_gap - storm_tot_mat)
                    p_after_pre_j = (
                        1.0 if rem_after_pre_j <= 0 else blizzard_material_reach_prob(
                            rem_wd_after, rem_after_pre_j, avg_gain=mat_avg_gain, base_p=p_chase
                        )
                    )
                    if p_after_pre_j <= 1e-4:
                        break
                    step_disc = 0.80 ** (step_k - 1)
                    cum_val += step_disc * p_after_pre_j * v_j_guar
                    bundle_rate = cum_val / float(cum_cost)
                    if bundle_rate > best_bundle_rate:
                        best_bundle_rate = bundle_rate
                    if rem_wd_after <= 6 and v_j_full > 0.0:
                        p_skip_j = (
                            1.0 if rem_skip_j <= 0 else blizzard_material_reach_prob(
                                rem_wd_after, rem_skip_j, avg_gain=mat_avg_gain, base_p=p_chase
                            )
                        )
                        dp_pre_j = max(0.0, p_after_pre_j - p_skip_j)
                        if dp_pre_j > 0.0:
                            dp_endgame_uplift += dp_pre_j * (0.95 * (0.85 ** (step_k - 2)) * v_j_full)
                amort_uplift = max(0.0, best_bundle_rate - base_rate_l1) * float(used_pre)
                uplift_3b = max(amort_uplift, dp_endgame_uplift)
                if uplift_3b > 0.0:
                    total_bldg_ev += uplift_3b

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
                _xd_camp_scale = 0.55 if (exp_r <= 5 and int(b_lvs.get(22, 0) or 0) < 3) else 1.45
                total_bldg_ev += min(24.0, round(npc_camp_mat * _xd_camp_scale, 1))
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

    lamp_info = get_blizzard_lamp_info(state)
    mat_qty = 10 + (2 if lamp_info.get("has_lamp") else 0)
    b_lvs = state.get("building_levels_by_mat") or {}
    b_mats = state.get("building_materials") or {}

    bldg_sum = 0.0
    temp_sum = 0.0
    for mk in (21, 22, 23):
        _, _, ups_list = _advance_building_stock(
            cid,
            max(0, int(b_lvs.get(mk, 0) or 0)),
            max(0, int(b_mats.get(mk, 0) or 0)),
            mat_qty,
            mat_key=mk,
            state=state,
        )
        heat_deg = sum(blizzard_upgrade_heat_deg(u) for u in ups_list)
        pseudo_cmd = {
            "currency_tbl": {mk: mat_qty},
            "npc_currency_tbl": {},
            "preview_temperature": heat_deg,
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


_BLIZZARD_MAT_DISPLAY_ORDER = {23: 0, 22: 1, 21: 2}
_BLIZZARD_MAT_SHORT_NAMES = {21: "营舍", 22: "餐车", 23: "球场"}


def evaluate_blizzard_activity_material_choices(
    state: dict,
    strategy: Optional[dict] = None,
) -> list[dict]:
    """
    评估雪原野上出行「额外获得建筑材料」三选一（23 球场 / 22 餐车 / 21 营舍）各选项的确定性 EV。
    - 复用 calc_blizzard_building_material_ev + calc_blizzard_temperature_ev（不施加随机休息折算系数）；
    - 自动读取 state["weekdays_activity_material_list"] 中的实测 cnt（含赛季强化等级缩放，如 +23）；
    - 返回按综合 EV 降序排列的候选列表。
    """
    if not isinstance(state, dict) or not is_blizzard_chapter(state):
        return []
    strat = strategy if isinstance(strategy, dict) else {}
    cid = int(state.get("chapter_cfg_id", 6) or 6)
    b_lvs = state.get("building_levels_by_mat") or {}
    b_mats = state.get("building_materials") or {}

    raw_list = state.get("weekdays_activity_material_list") or []
    entries: list[tuple[int, int]] = []
    seen_ids: set[int] = set()
    for item in raw_list:
        if isinstance(item, dict):
            mk = int(item.get("id") or 0)
            cnt = int(item.get("cnt") or 20)
        else:
            try:
                mk = int(item)
                cnt = 20
            except Exception:
                continue
        if mk in (21, 22, 23) and mk not in seen_ids and cnt > 0:
            seen_ids.add(mk)
            entries.append((mk, cnt))
    if not entries:
        entries = [(23, 20), (22, 20), (21, 20)]

    scored: list[dict] = []
    for mk, mat_qty in entries:
        cur_lv = max(0, int(b_lvs.get(mk, 0) or 0))
        cur_stock = max(0, int(b_mats.get(mk, 0) or 0))
        sim_lv, sim_stock, ups_list = _advance_building_stock(
            cid, cur_lv, cur_stock, mat_qty, mat_key=mk, state=state
        )
        ups = len(ups_list)
        heat_deg = sum(blizzard_upgrade_heat_deg(u) for u in ups_list)
        next_need_after = blizzard_next_building_cost(cid, sim_lv, mat_key=mk, state=state)
        remain_to_next = (
            max(0, int(next_need_after) - sim_stock)
            if (next_need_after is not None and int(next_need_after) > 0)
            else 0
        )

        pseudo_cmd = {
            "currency_tbl": {mk: mat_qty},
            "npc_currency_tbl": {},
            "preview_temperature": heat_deg,
            "has_xiaodeng": False,
            "sup_count": 0,
        }
        b_res = calc_blizzard_building_material_ev(pseudo_cmd, state, strat, is_sat_train=False)
        t_res = calc_blizzard_temperature_ev(pseudo_cmd, state, strat, is_sat_train=False)
        bldg_ev = float(b_res.get("ev", 0.0) or 0.0)
        temp_ev = float(t_res.get("ev", 0.0) or 0.0)
        total_ev = round(bldg_ev + temp_ev, 1)

        bname = _BLIZZARD_MAT_SHORT_NAMES.get(mk, f"建材{mk}")
        if ups > 0:
            short_hint = f"升Lv.{sim_lv}·+{heat_deg}°C"
        elif remain_to_next > 0:
            short_hint = f"差{remain_to_next}升"
        else:
            short_hint = f"+{mat_qty}"

        scored.append({
            "mat_id": mk,
            "name": bname,
            "cnt": mat_qty,
            "cur_lv": cur_lv,
            "new_lv": sim_lv,
            "immediate_ups": ups,
            "remain_to_next": remain_to_next,
            "bldg_ev": round(bldg_ev, 1),
            "temp_ev": round(temp_ev, 1),
            "ev": total_ev,
            "short_hint": short_hint,
            "reasons": list(b_res.get("reasons") or []) + list(t_res.get("reasons") or []),
        })

    scored.sort(
        key=lambda x: (
            -float(x["ev"]),
            -int(x["immediate_ups"]),
            -float(x["bldg_ev"]),
            _BLIZZARD_MAT_DISPLAY_ORDER.get(int(x["mat_id"]), 9),
        )
    )
    return scored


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
    _enh_lv = get_effective_season_enhance_total_lv(state)
    _gift5_id = 31227 if (_enh_lv is not None and _enh_lv >= 190) else BLIZZARD_STORE_FREE_GIFT_ID
    gift_res = calc_shop_stat_item_ev(_gift5_id, state, strategy=strategy)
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
