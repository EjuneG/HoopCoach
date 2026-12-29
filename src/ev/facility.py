#!/usr/bin/env python3
"""
ev/facility.py — 器材羁绊边际 EV 与训练设施复利/设施书 P5 估值（DAG L3）。
"""

from __future__ import annotations

from typing import Optional

from coach_catalogs import (
    BLIZZARD_LAMP_EQUIP_ID,
    DEFAULT_P5_FACILITY_WEIGHTS,
    FACILITY_MAIN_DELTA_IDX6,
    FACILITY_MAIN_DELTA_NORMAL,
    FACILITY_PS_COST_DELTA_NORMAL,
    FACILITY_PS_HEAL_DELTA_IDX6,
    FACILITY_STAT_TOPOLOGY,
    FACILITY_SUB_DELTA_IDX6,
    FACILITY_SUB_DELTA_NORMAL,
    FACILITY_UPGRADE_STEPS,
    get_active_focus,
    get_equip_pref_stat,
)
from edu_state_machine import infer_exp_round, is_blizzard_chapter

from .primitives import (
    blizzard_has_building_lv,
    blizzard_is_final_train,
    blizzard_sat_rounds_for_state,
    blizzard_weekday_rounds_for_state,
    calc_1200_marginal_weight,
    get_blizzard_building_lv,
    get_blizzard_lamp_info,
    get_remaining_trains,
    get_store_item_meta,
    has_doumeki_in_lineup,
    is_non_crit_equip,
)
from .strategy import fast_strategy_archetype


def interp_equip_comp_mult(maxed_cnt: float) -> float:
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


def equip_harvest_phase_weight(rem: int, s: int) -> float:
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


def exp_harvest_turns_int_cached(rem: int, n: int, q: float, turn_disc: float) -> float:
    """带分阶段底数权重与可选时间折现的期望加权可收割回合数（纯字典缓存，零额外 stdlib 依赖与零精度损失）。"""
    ck = (rem, n, q, turn_disc)
    cached = _EXP_HARVEST_TURNS_CACHE.get(ck)
    if cached is not None:
        return cached
    if n <= 0:
        tot = sum(equip_harvest_phase_weight(rem, s) * (turn_disc ** s) for s in range(rem))
    elif n > rem:
        tot = 0.0
    else:
        dp = [0.0] * (n + 1)
        dp[0] = 1.0
        tot = 0.0
        one_minus_q = 1.0 - q
        for s in range(rem):
            tot += dp[n] * equip_harvest_phase_weight(rem, s) * (turn_disc ** s)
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

    comp_mult = interp_equip_comp_mult(already_maxed_crit_cnt)

    def _exp_harvest_turns_int(n: int) -> float:
        return exp_harvest_turns_int_cached(rem, n, q, turn_disc)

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


def resolve_effective_focus_levels(state: dict) -> dict:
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
        weekday_train_rounds = list(blizzard_weekday_rounds_for_state(state))
        sat_rounds = list(blizzard_sat_rounds_for_state(state))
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


def facility_stat_cap_room_factor(st_id: int, state: dict, strategy: dict) -> float:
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
    focus_lvs = resolve_effective_focus_levels(state)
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
    cap_room = facility_stat_cap_room_factor(main_st, state, strategy)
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
        cap_f = facility_stat_cap_room_factor(st_id, state, strategy)
        return bw * g_mult * cap_f

    if idx == 6:
        d_main = FACILITY_MAIN_DELTA_IDX6.get(from_lv, 2.8)
        d_sub = FACILITY_SUB_DELTA_IDX6.get(from_lv, 0.8)
    else:
        d_main = FACILITY_MAIN_DELTA_NORMAL.get(from_lv, 3.0)
        d_sub = FACILITY_SUB_DELTA_NORMAL.get(from_lv, 1.0)

    bonus_mult = float(cfg["facility_harvest_bonus_mult"])
    stamina_opp_cost = float(cfg["facility_stamina_opp_cost"])
    if is_blizzard_chapter(state):
        arch_fac = fast_strategy_archetype(strategy)[0]
        if arch_fac == "training":
            if not (p5_cfg and "facility_harvest_bonus_mult" in p5_cfg):
                cid_fac = int(state.get("chapter_cfg_id", 7) or 7)
                court_lv = get_blizzard_building_lv(state, 23)
                # 雪原训练流实测平均训练倍率 2.55~2.70×（球场主/副加成 + ch6 雪灯祭 +20% + 多强卡高宾果），
                # 替代老剧本 ch5 写死的 1.75×，按球场等级平滑抬升至 2.35~2.65×（商店/扭蛋/ch5 零漂移）
                base_bliz_mult = 2.45 if cid_fac == 6 else 2.35
                court_add = min(0.20, max(0, court_lv - 2) * 0.03)
                bonus_mult = max(bonus_mult, round(base_bliz_mult + court_add, 2))
            if not (p5_cfg and "facility_stamina_opp_cost" in p5_cfg):
                # 营舍 Lv3+ 每周五自动回 +20 体（叠加雪原丰富回体渠道），温和下调升级增耗体力的机会成本
                if blizzard_has_building_lv(state, 21, 3):
                    stamina_opp_cost = min(stamina_opp_cost, 0.85)

    gross_stat_ev = (d_main * _eff_stat_w(main_st) + d_sub * _eff_stat_w(sub_st)) * bonus_mult

    if idx == 6:
        heal_delta = FACILITY_PS_HEAL_DELTA_IDX6.get(from_lv, 0.0)
        ps_net_ev = heal_delta * float(cfg["facility_idx6_heal_ev_per_ps"])
    else:
        ps_delta = FACILITY_PS_COST_DELTA_NORMAL.get(from_lv, 2.2)
        dm_discount = 0.86 if has_doumeki_in_lineup(state) else 1.0
        ps_net_ev = -ps_delta * dm_discount * stamina_opp_cost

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
    focus_lvs = resolve_effective_focus_levels(state)
    is_final_fac = (
        blizzard_is_final_train(state, er, int(state.get("round", 1) or 1))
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
    meta = get_store_item_meta(iid, state) or {}
    t_idx = int(train_idx_override if train_idx_override is not None else meta.get("train_idx", 1))
    lv_gain = int(
        lv_gain_override
        if lv_gain_override is not None
        else (meta.get("lv_gain") or (2 if (iid % 100 == 20) else 1))
    )

    focus_lvs = resolve_effective_focus_levels(state)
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


def calc_shop_facility_item_ev(iid: int, price: int, state: dict, strategy: dict, cur_lv_override: int | None = None) -> dict:
    """计算商店『训练设施直升书I/II』(13010..18020, +1/+2级) 的 P5 同口径动态复利 EV。"""
    return calc_shop_facility_book_p5_ev(iid, state, strategy, cur_lv_override=cur_lv_override)


def eval_single_card_trammel_gain_ev(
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
    *,
    has_blizzard_material: Optional[bool] = None,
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
    if is_non_crit_equip(int(cfg_id), state):
        if int(cfg_id) == BLIZZARD_LAMP_EQUIP_ID and is_blizzard_chapter(state):
            rem_ratio = max(0.0, min(1.0, rem_turns / 22.0))
            lamp = get_blizzard_lamp_info(state)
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
            if cur_v < 50 and new_v >= 50 and not (fired & {6101001, 6101002}):
                ev += ev50_base * (0.45 + 0.55 * rem_ratio)
                tags_l.append("灯➔50")
            if cur_v < 70 and new_v >= 70 and not (fired & {6101003, 6101004}):
                ev += ev70_base * (0.45 + 0.55 * rem_ratio)
                tags_l.append("灯➔70")
            if cur_v < 100 and new_v >= 100:
                # 6101005/6101006 (+50/+70体, +40/+50金) + ch6 满熟后小灯同框材料 +10➔+15 质变
                fired_100 = bool(fired & {6101005, 6101006})
                ev100_base = (
                    (20.2 if (not fired_100) else 10.5)
                    if has_companion
                    else (18.0 if (not fired_100) else 0.0)
                )
                ev += ev100_base * (0.45 + 0.55 * rem_ratio)
                tags_l.append("灯➔100")
            below_70 = max(0, min(new_v, 70) - cur_v)
            above_70 = max(0, new_v - max(cur_v, 70))
            u_below, u_above = (1.02, 1.06) if has_companion else (0.42, 0.48)
            rem_soft = min(1.0, max(0.0, rem_turns / 3.0))
            ev += (below_70 * u_below + above_70 * u_above) * rem_ratio * rem_soft
            if has_companion:
                arch_l = fast_strategy_archetype(strategy)[0]
                if arch_l == "gacha":
                    ev *= 1.35
                elif arch_l == "store":
                    # 2026-12-27 校准：ch6 商店流同享 50/100 熟事件高金价(+90金)与满熟小灯 +10➔+15 建材
                    # （冲营舍 Lv6 全桶 +23% PPA / 餐车 Lv9-10），按物理总盘对称补齐 1.30×（仅 ch6 商店流生效）；
                    # 护栏：10,000 局仿真证实 2★/3★ 灯已达甜点区（再抬权会推迟营舍 Lv6 反降总分，详证见 docs/ev_strategy_decisions.md DEC-001）
                    ev *= 1.30
                # 2026-12-28 Phase 4 Knife 3（Blood Phase 1 20k 局实锤）：
                # 0★/1★ 低星灯同框率仅 24%/26%（漏 100 熟率 51%~58%），仅在「显式低星灯 + 本格有建材」时
                # 将单站灯估值上调至 ~28~34 EV（净赚 +44~+56 分）；0 材空格硬锁不加权防 -220 崩盘，2★/3★ 零漂移。
                raw_lamp_lv = state.get("lamp_awake_level")
                if (
                    has_blizzard_material is True
                    and lamp.get("has_lamp")
                    and raw_lamp_lv is not None
                    and int(raw_lamp_lv) <= 1
                ):
                    ev *= 1.72 if int(raw_lamp_lv) == 0 else 1.62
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
        pref_st_eq = get_equip_pref_stat(int(cfg_id))
        if pref_st_eq:
            strat_eff = strategy or {}
            eq_main_cap_f = facility_stat_cap_room_factor(pref_st_eq, state, strat_eff)
            eq_sub_st = FACILITY_STAT_TOPOLOGY.get(pref_st_eq - 100, (pref_st_eq, 0))[1]
            eq_sub_cap_f = facility_stat_cap_room_factor(eq_sub_st, state, strat_eff) if eq_sub_st else eq_main_cap_f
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
