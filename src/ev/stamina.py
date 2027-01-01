#!/usr/bin/env python3
"""
ev/stamina.py — 日程与雪原雪灯可达性上下文、精力势能曲线与平日补药底仓（DAG L3）。
"""

from __future__ import annotations

from collections import Counter
from typing import Optional

from coach_catalogs import BLIZZARD_MODES, BLIZZARD_ROUNDS, get_blizzard_mode
from edu_state_machine import (
    get_ps_max,
    get_temperature_tier,
    infer_exp_round,
    is_blizzard_chapter,
)

from .constants import (
    BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6,
    SHIRAKAMI_SPECIAL_DRINK_PS,
    SHIRAKAMI_SUPER_DRINK_PS,
)
from .primitives import (
    blizzard_camp_lv3_fri_heal,
    blizzard_is_final_train,
    blizzard_next_building_cost,
    blizzard_upgrade_heat_deg,
    estimate_shop_window_stamina_room,
    get_active_nightly_ps_regen,
    get_blizzard_enhance_mat_bonus,
    get_blizzard_lamp_info,
    get_blizzard_onsen_r25_ps_req,
    get_blizzard_temperature,
    get_store_item_meta,
    get_store_potion_effective_ps,
    has_blizzard_onsen_r25_full_team,
    has_doumeki_in_lineup,
    has_nogami_in_lineup,
    is_blizzard_wish_gated,
    is_ryuguji_650_pre_refresh_eve,
    is_store_item_buyable,
)
from .strategy import (
    build_lineup_talent_readers,
    build_turn_context,
    fast_strategy_archetype,
    get_lineup_ps_bonus_thresholds,
)


def _eval_heat_steps(th: tuple[tuple[int, int], ...], mat_2x: int) -> int:
    deg = 0
    for need_2x, cum_deg in th:
        if mat_2x >= need_2x:
            deg = cum_deg
        else:
            break
    return deg


_HEAT_DP_CACHE: dict[tuple, int] = {}
_HEAT_DP_CACHE_MAX = 4096


def _solve_3bldg_heat_dp(
    th21: tuple[tuple[int, int], ...],
    th22: tuple[tuple[int, int], ...],
    th23: tuple[tuple[int, int], ...],
    groups_tuple: tuple[tuple[int, int], ...],
    total_2x: int,
) -> int:
    """2× 整数化分组无损 3 建筑精确升温 DP：
    状态仅记录 (m1, m2)（m3 = total_2x - m1 - m2 隐式唯一，严禁中途截断），
    保证对任意初始建材余料与未来产材严格单调无损。
    """
    if not (th21 or th22 or th23):
        return 0
    cache_key = (th21, th22, th23, groups_tuple, total_2x)
    cached = _HEAT_DP_CACHE.get(cache_key)
    if cached is not None:
        return cached
    reachable: set[tuple[int, int]] = {(0, 0)}
    for w, cnt in groups_tuple:
        if w <= 0 or cnt <= 0:
            continue
        deltas = [
            (a * w, b * w)
            for a in range(cnt + 1)
            for b in range(cnt - a + 1)
        ]
        nxt: set[tuple[int, int]] = set()
        for m1, m2 in reachable:
            for da, db in deltas:
                nxt.add((m1 + da, m2 + db))
        reachable = nxt
    best = 0
    for m1, m2 in reachable:
        m3 = total_2x - m1 - m2
        h = (
            _eval_heat_steps(th21, m1)
            + _eval_heat_steps(th22, m2)
            + _eval_heat_steps(th23, m3)
        )
        if h > best:
            best = h
    if len(_HEAT_DP_CACHE) >= _HEAT_DP_CACHE_MAX:
        _HEAT_DP_CACHE.clear()
    _HEAT_DP_CACHE[cache_key] = best
    return best


def estimate_blizzard_max_future_heat(
    state: dict,
    future_wd_rounds: list[int],
    *,
    optimistic_for_great: bool = False,
    carry_materials: Optional[dict[int, int]] = None,
    override_levels: Optional[dict[int, int]] = None,
    override_mats: Optional[dict[int, int]] = None,
) -> float:
    """
    基于三栋功能建筑（21 营舍 / 22 餐车 / 23 球场）当前等级与余料，按真实升级消耗表与逐级升温真源
    （blizzard_upgrade_heat_deg）精确求解剩余 future_wd_rounds 个平日可升温回合的真实升温上限（°C）。
    - 默认 optimistic_for_great=False（用于 `-20°C` 保底线严守不误判）：
      常规平日 14.5 / 温泉周 19.5 / 野上平日出行 20.0（仅在显式观测到强化树 >=60 级时叠加 +1/+3/+5/+6 实锤建材加成）；
    - optimistic_for_great=True（专用于评估 R8/R21/R36 大成功线是否可通过全力追小灯+灯同框摸到）：
      大师 ch6 带薪火之灯时按追灯同框与强化树产出估算真实冲刺上界，避免大成功线被保守均值误判不可达而全程归零；
    - carry_materials（可选）：本回合点击训练后**结转至下回合的未升级建材增量**（已扣除本回合已触发升级的建筑，严防与 delta_t 双计）；
    - override_levels / override_mats（可选）：本回合点击训练后推进完升级与余料后的**升级后建筑状态**，
      消除将本回合已升掉的廉价建筑级数在未来模拟中重复升一遍的双计假阳性，并保留升级溢出余料。
    """
    if not future_wd_rounds:
        return 0.0
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    b_lvs = override_levels if override_levels is not None else (state.get("building_levels_by_mat") or {})
    b_mats = override_mats if override_mats is not None else (state.get("building_materials") or {})
    sim_lvs = {k: max(0, int(b_lvs.get(k, 0) or 0)) for k in (21, 22, 23)}
    sim_mats = {
        k: max(0.0, float(b_mats.get(k, 0) or 0) + float((carry_materials or {}).get(k, 0) or 0))
        for k in (21, 22, 23)
    }
    enh_mat_bonus = get_blizzard_enhance_mat_bonus(state)
    lamp_info_h = get_blizzard_lamp_info(state) if optimistic_for_great else {}
    has_lamp_opt = bool(optimistic_for_great and cid == 6 and lamp_info_h.get("has_lamp"))
    lamp_full_opt = bool(has_lamp_opt and int(lamp_info_h.get("trammel", 0) or 0) >= 100)
    # 2026-12-25 官方第二期 FAQ Q7 + 伍樱 17.9MB 实机日志 6/6 实锤：
    # 含 1037 野上 泷时，周五额外出行（及 2★+ 的 R9/16/30 周二额外出行）经 cs_select_weekdays_activity_material 稳定自选单种建材 +20（不吃小灯 +2）
    has_nogami = False
    has_nogami_s2 = False
    try:
        _, lineup_set_h, _, _has_hk_h, _, _ = build_lineup_talent_readers(state)
        has_nogami = 1037 in lineup_set_h
        has_nogami_s2 = has_nogami and _has_hk_h(1037, 2)
    except Exception:
        has_nogami = has_nogami_in_lineup(state)

    turn_mats_raw: list[float] = []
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
            # 实机日志均值：野上平日出行稳定自选 +20、温泉周常规格 16~20 材、普通平日 12~15 材
            turn_mat = (20.0 if is_nogami_mat_day else (19.5 if (22 <= r_i <= 25) else 14.5)) + enh_mat_bonus
        turn_mats_raw.append(max(0.0, turn_mat))

    # 正常雪原暴风雪窗口 T <= 9，超出 12 训的极端调用保留防御回退（按逐级升温真源累加）
    if len(turn_mats_raw) > 12:
        deg_sum = 0
        for turn_mat in turn_mats_raw:
            best_k = None
            best_need = None
            for k in (21, 22, 23):
                c_need = blizzard_next_building_cost(cid, sim_lvs[k], mat_key=k, state=state)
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
                c_cur = blizzard_next_building_cost(cid, sim_lvs[best_k], mat_key=best_k, state=state)
                if c_cur is None or c_cur <= 0 or sim_mats[best_k] < float(c_cur):
                    break
                sim_mats[best_k] -= float(c_cur)
                sim_lvs[best_k] += 1
                deg_sum += blizzard_upgrade_heat_deg(sim_lvs[best_k])
        return round(float(deg_sum), 1)

    turn_mats_2x = [int(round(tm * 2.0)) for tm in turn_mats_raw]
    total_2x = sum(turn_mats_2x)
    groups_tuple = tuple(sorted(Counter(turn_mats_2x).items()))

    base_deg_sum = 0
    thresholds: dict[int, tuple[tuple[int, int], ...]] = {}
    for k in (21, 22, 23):
        lv_i = sim_lvs[k]
        stock_2x = int(round(sim_mats[k] * 2.0))
        while True:
            c_need = blizzard_next_building_cost(cid, lv_i, mat_key=k, state=state)
            if c_need is None or c_need <= 0:
                break
            c_2x = int(c_need) * 2
            if stock_2x < c_2x:
                break
            stock_2x -= c_2x
            lv_i += 1
            base_deg_sum += blizzard_upgrade_heat_deg(lv_i)
        th_list: list[tuple[int, int]] = []
        cum_need_2x = 0
        cum_deg = 0
        while True:
            c_need = blizzard_next_building_cost(cid, lv_i, mat_key=k, state=state)
            if c_need is None or c_need <= 0:
                break
            c_2x = int(c_need) * 2
            need_2x = c_2x - stock_2x
            stock_2x = 0
            cum_need_2x += need_2x
            if cum_need_2x > total_2x:
                break
            lv_i += 1
            cum_deg += blizzard_upgrade_heat_deg(lv_i)
            th_list.append((cum_need_2x, cum_deg))
        thresholds[k] = tuple(th_list)

    best_deg = _solve_3bldg_heat_dp(
        thresholds[21], thresholds[22], thresholds[23], groups_tuple, total_2x
    )
    return round(float(base_deg_sum + best_deg), 1)


def is_ch6_snow_lantern_reachable(state: dict, exp_r_now: int) -> bool:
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
    cur_temp = get_blizzard_temperature(state)
    if exp_r_now >= 34:
        return cur_temp >= -20
    if cur_temp >= -20 and exp_r_now >= 29:
        return True
    future_wd = [r for r in BLIZZARD_WEEKDAY_TRAIN_ROUNDS_CH6 if exp_r_now <= r <= 33]
    if not future_wd:
        return cur_temp >= -20
    max_heat = estimate_blizzard_max_future_heat(state, future_wd)
    if exp_r_now >= 29:
        return (cur_temp + max_heat + 4.0) >= -20.0
    if exp_r_now >= 22:
        # 跨 R29 比赛降温 -15°C，并保留温泉/小灯拉温余量
        return (cur_temp - 15.0 + max_heat + 10.0) >= -20.0
    return True


def get_blizzard_schedule_context(
    state: dict,
    strategy: Optional[dict] = None,
) -> dict:
    """雪原越冬合训（ch7 普通 43R / ch6 大师 49R）专属周历、暴风雪、温泉、雪灯祭与 11010 薪火之灯前瞻。"""
    exp_r = infer_exp_round(state)
    cid = int(state.get("chapter_cfg_id", 7) or 7)
    mode = get_blizzard_mode(cid) or BLIZZARD_MODES[7]
    week_no = min(7, (max(1, exp_r) - 1) // 7 + 1)
    cur_temp = get_blizzard_temperature(state)
    temp_tier = get_temperature_tier(state) or (
        "extreme_cold" if cur_temp <= -31 else ("severe_cold" if cur_temp <= -21 else "cold")
    )
    witch_burst = bool(state.get("witch_burst")) or (9903300 in (state.get("active_states") or set()))
    lamp = get_blizzard_lamp_info(state)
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
    fri_camp_heal = blizzard_camp_lv3_fri_heal(state, exp_r=exp_r)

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
            and not blizzard_is_final_train(state, exp_r, int(state.get("round", 1) or 1))
        )
        if lamp_next_ev == 6101001 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 30
            weekday_heal_note = "🏮薪火之灯50熟：下训前可触发回体(+30体/+30金)"
        elif lamp_next_ev == 6101002 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 40
            weekday_heal_note = "🏮薪火之灯50熟：下训前可触发回体(+40体/+40金)"
        elif lamp_next_ev == 6101003 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 50
            weekday_heal_note = "🏮薪火之灯70熟：下训前可触发事件(+50体/+40金)"
        elif lamp_next_ev == 6101004 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 70
            weekday_heal_note = "🏮薪火之灯70熟：下训前可触发事件(+70体/上限+100)"
        elif lamp_next_ev == 6101005 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 50
            weekday_heal_note = "🏮薪火之灯满熟：下训前可触发事件(+50体/+40金)"
        elif lamp_next_ev == 6101006 and can_pop_lamp_next:
            weekday_next_turn_choice_heal = 70
            weekday_heal_note = "🏮薪火之灯满熟：下训前可触发事件(+70体/+50金)"

        if not weekday_heal_note:
            if witch_burst and cid == 6:
                weekday_heal_note = "🏮雪灯祭爆发期(训练+20%·三系加成+30%)"
            elif 22 <= exp_r <= 25:
                if has_blizzard_onsen_r25_full_team(state):
                    weekday_heal_note = (
                        "♨️温泉收官(R25全员上阵·耗体-45)"
                        if exp_r == 25
                        else "♨️温泉合宿(R25周四全员上阵·注意留体)"
                    )
                else:
                    weekday_heal_note = "♨️温泉合宿(R22~R25全设施Lv5)"
            elif next_bliz is not None and bliz_left is not None and 1 <= bliz_left <= 4:
                weekday_heal_note = f"❄️距R{next_bliz}暴风雪{bliz_left}回合(当前{cur_temp}°C)"
            elif cid == 7 and exp_r >= 40:
                weekday_heal_note = "🏁普通模式最后平日训(周末后R43最终赛)"
            elif cid == 6 and exp_r >= 46:
                weekday_heal_note = "🏆大师决赛周最后平日训"

        active_regen_daily_b, active_regen_rem_b = get_active_nightly_ps_regen(state)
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
        if has_blizzard_onsen_r25_full_team(state):
            safe_ps_floor = 104
            lookahead_notes.append(
                "♨️ 下周温泉合宿4训全Lv5(R22~R25)+R25周四全员上阵(耗体-45)，周日建议补至 105~128 体进场"
            )
            hud_lookahead = "♨️ 下周温泉4训+R25全员上阵 · 建议周日补足体力"
        else:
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
            if is_ch6_snow_lantern_reachable(state, exp_r):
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
            raw_lamp_lv_w6 = state.get("lamp_awake_level")
            is_low_star_lamp_w6 = bool(
                lamp.get("has_lamp") and raw_lamp_lv_w6 is not None and int(raw_lamp_lv_w6) <= 1
            )
            target_pot_ps = 98 if is_low_star_lamp_w6 else 90
            safe_ps_floor = 82 if is_low_star_lamp_w6 else 74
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
        if exp_r >= 48:
            lookahead_notes.append("🎓 终局赛前收官：余钱可直接清仓商店属性")
            hud_lookahead = "🎓 终局收官 · 余钱可直接购属性"
        elif exp_r == 44:
            lookahead_notes.append("🛒 周二刷店前夜：本轮高优商品先清完，次日刷新毕业终店")
            hud_lookahead = "🛒 周二刷店前夜 · 本轮好货先清完"
        elif exp_r == 43:
            lookahead_notes.append("🏆 决赛周开场：商店商品留至周二(R44)刷店前夜统一买")
            hud_lookahead = "🏆 决赛周开场 · 留至周二刷店前买"
        else:
            lookahead_notes.append("🎓 终店不刷新：属性货与赠礼留至周末最后一场比赛前统一清仓")
            hud_lookahead = "🎓 终店不刷新 · 余钱留决赛前清仓"

    # 薪火之灯待弹回体事件平滑下调下周买药目标（防溢体）
    if next_week_trains > 0 and lamp_next_ev in (6101001, 6101002, 6101003, 6101004, 6101005, 6101006):
        lamp_heal_est = {
            6101001: 30,
            6101002: 40,
            6101003: 50,
            6101004: 60,
            6101005: 50,
            6101006: 70,
        }[lamp_next_ev]
        if lamp_heal_est >= 60:
            target_pot_ps = min(target_pot_ps, 98 if week_no != 3 else 112)
            safe_ps_floor = min(safe_ps_floor, 68 if week_no != 3 else 84)
        else:
            target_pot_ps = min(target_pot_ps, 108 if week_no != 3 else 118)
            safe_ps_floor = min(safe_ps_floor, 76 if week_no != 3 else 90)

    # 持续回体状态（306/307/308/600007）跨周续航下调周末买药目标水位（防满体/高体持回体还买冤枉药）
    active_regen_daily_bw, active_regen_rem_bw = get_active_nightly_ps_regen(state)
    if next_week_trains > 0 and active_regen_daily_bw > 0 and active_regen_rem_bw >= 2:
        regen_drop_bw = min(32, int(round(active_regen_daily_bw * min(1.4, (active_regen_rem_bw - 1) * 0.65))))
        target_pot_ps = max(75, target_pot_ps - regen_drop_bw)
        safe_ps_floor = max(55, min(target_pot_ps, safe_ps_floor - int(round(regen_drop_bw * 0.75))))
        lookahead_notes.append(f"💚当前持续回体+{active_regen_daily_bw}/晚(剩{active_regen_rem_bw}天)，下周续航充裕")

    # 望月/克拉丽丝被动底线保护
    lineup_cids = set(state.get("teammate_char_ids") or [])
    if state.get("main_char_id"):
        lineup_cids.add(state.get("main_char_id"))
    if (1012 in lineup_cids or 1009 in lineup_cids) and next_week_trains >= 2 and lamp_next_ev not in (6101005, 6101006):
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
        return get_blizzard_schedule_context(state, strategy=strategy)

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

        active_regen_daily_c, active_regen_rem_c = get_active_nightly_ps_regen(state)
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
    active_regen_daily_cw, active_regen_rem_cw = get_active_nightly_ps_regen(state)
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


def resolve_stamina_potential_curve(
    state: dict,
    *,
    extra_w_gain: int = 0,
    cap_override: Optional[int] = None,
    sched_ctx: Optional[dict] = None,
    is_weekend: Optional[bool] = None,
    strategy: Optional[dict] = None,
    vps_scale_override: Optional[float] = None,
    pre_train_buffer: int = 0,
) -> Optional[dict]:
    """
    解析全引擎唯一凹形体力势函数 V_ps(ps) 的分段拐点、非递增斜率与自动回体右移量。
    返回 None 表示毕业后已无剩余耗体训练（势能恒为 0）。
    供 calc_stamina_potential 与事件商店血库跨日延展同源复用，杜绝双套斜率漂移。
    """
    tctx = build_turn_context(state, strategy)
    exp_r = tctx.exp_round
    round_num = int(state.get("round", 1) or 1)
    has_dm = tctx.has_dm
    wk_mode = (state.get("round_type") == 2) if is_weekend is None else bool(is_weekend)

    # 1. 毕业后无剩余耗体训练：体力势能严格归零（雪原 ch7 普通 43R 严格按 R40/R41/R43 收官，绝不误套 49R）
    is_bliz_vps = tctx.is_bliz
    bliz_cid_vps = tctx.chapter_cfg_id
    if is_bliz_vps and bliz_cid_vps == 7:
        if exp_r >= 43 or (exp_r >= 41 and not wk_mode):
            return None
        if not wk_mode and not has_dm and exp_r >= 40:
            return None
    else:
        if exp_r >= 48:
            return None
        if not has_dm and (exp_r >= 46 if exp_r > 0 else round_num >= 28):
            return None

    ctx = (
        get_upcoming_schedule_context(state, extra_whistle_gain=extra_w_gain, strategy=strategy)
        if (sched_ctx is None or extra_w_gain > 0)
        else sched_ctx
    )
    if wk_mode and int(ctx.get("next_week_trains", 4)) == 0:
        return None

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
    is_fri_transition = (not wk_mode) and tctx.is_regular_w1_w5_fri
    use_wk_curve = wk_mode or is_fri_transition
    is_bliz_store_fri = (not wk_mode) and tctx.is_bliz_work_fri and (tctx.arch_key == "store")
    has_next_day_zero_fail_shield = (
        (not wk_mode)
        and (not is_bliz_store_fri)
        and (205 in (state.get("active_states") or ()))
        and (int((state.get("state_rounds") or {}).get(205, 0) or 0) >= 2)
    )
    use_five_seg = False
    b4 = cap
    s5 = 0.0
    # Phase 4 Knife 3（Blood Phase 1 20k 局实锤）：0★/1★ 薪火之灯仅 -5%/-8% 失败减免（对比 3★ -15%），
    # 显式携带低星灯时将雪原常规分段拐点 b1/b2/b3 (55/75/95) 右移 +10 (65/85/105)，cap 截断严格保持单调凹。
    raw_lamp_lv_vps = state.get("lamp_awake_level") if is_bliz_vps else None
    low_lamp_shift = (
        10
        if (
            is_bliz_vps
            and raw_lamp_lv_vps is not None
            and int(raw_lamp_lv_vps) <= 1
            and get_blizzard_lamp_info(state).get("has_lamp")
        )
        else 0
    )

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
        b1 = min(cap, 55 + low_lamp_shift)
        b2 = min(cap, 75 + low_lamp_shift)
        raw_target = int(ctx.get("target_pot_ps", 110))
        lamp_next_ev = str(ctx.get("lamp_next_event") or "") if is_bliz_vps else ""
        has_queued_lamp_heal = lamp_next_ev in ("6101001", "6101002", "6101003", "6101004", "6101005", "6101006")
        has_queued_big_lamp_heal = lamp_next_ev in ("6101003", "6101004", "6101005", "6101006")
        has_queued_heal_ev = bool(ctx.get("queued_id70") or ctx.get("queued_id71") or has_queued_lamp_heal)
        expand_weeks = (2, 3, 4, 5) if is_bliz_vps else (2, 3, 4)
        if cap > ps_cap and week_no in expand_weeks and not has_queued_heal_ev:
            raw_target += (cap - ps_cap)

        is_bliz_w5_high = (
            is_bliz_vps
            and week_no == 5
            and (bliz_cid_vps == 7 or is_ch6_snow_lantern_reachable(state, exp_r))
        )
        if week_no == 3 and not has_queued_heal_ev:
            use_five_seg = True
            b3 = min(cap, 95 + low_lamp_shift)
            b4 = min(cap, max(b3, raw_target))
            s1, s2, s3, s4, s5 = 1.90, 1.75, 1.60, 1.40, 0.42
        elif is_bliz_w5_high and not has_queued_heal_ev:
            use_five_seg = True
            b3 = min(cap, 95 + low_lamp_shift)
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
                        s1, s2, s3, s4 = 1.65, 1.35, 1.05, 0.38
                    elif not has_queued_heal_ev:
                        s1, s2, s3, s4 = 1.65, 1.40, 1.15, 0.38
                    else:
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
        use_five_seg = True
        b1 = min(cap, 55 + low_lamp_shift)
        b2 = min(cap, 75 + low_lamp_shift)
        b3 = min(cap, 95 + low_lamp_shift)
        if exp_r == 40:
            raw_target = 96 + (6 if has_mo_or_cl else 0)
            b4 = min(cap, max(b3, raw_target))
            s1, s2, s3, s4, s5 = 1.30, 0.95, 0.70, 0.70, 0.00
        else:
            b4 = min(cap, max(b3, cap - 12))
            if (22 <= exp_r <= 25) if is_bliz_vps else (22 <= exp_r <= 26):
                if (
                    is_bliz_vps
                    and 22 <= exp_r <= 24
                    and has_blizzard_onsen_r25_full_team(state)
                    and not has_next_day_zero_fail_shield
                    and get_blizzard_onsen_r25_ps_req(state)[0] >= 40
                ):
                    if exp_r == 24:
                        # 200级口哨 R24 前夜：次日 R25 全员上阵耗体 -45（对比常规 -30 多耗 +15），
                        # 拐点平滑右移 +5 并温和抬升前段斜率（R25 当天是收割日不抬斜率），严格保持单调凹。
                        b1 = min(cap, 60 + low_lamp_shift)
                        b2 = min(cap, max(b1, 80 + low_lamp_shift))
                        b3 = min(cap, max(b2, 100 + low_lamp_shift))
                        b4 = min(cap, max(b3, cap - 12))
                        s1, s2, s3, s4, s5 = 2.10, 1.85, 1.55, 1.18, 0.35
                    else:
                        # 200级口哨 R22~R23 蓄水期：4天温泉总耗体额外 +15，斜率轻幅温和上调
                        s1, s2, s3, s4, s5 = 1.98, 1.74, 1.52, 1.18, 0.35
                else:
                    s1, s2, s3, s4, s5 = 1.90, 1.65, 1.45, 1.15, 0.35
            elif (15 <= exp_r <= 19) or (29 <= exp_r <= 33) or (36 <= exp_r <= 39):
                s1, s2, s3, s4, s5 = 1.80, 1.58, 1.38, 1.05, 0.32
            else:
                s1, s2, s3, s4, s5 = 1.75, 1.52, 1.30, 1.00, 0.30
            if is_bliz_vps and exp_r not in (39, 40, 44, 45, 46, 47):
                lineup_ps_ths_vps = get_lineup_ps_bonus_thresholds(state)
                lineup_ps_th_vps = max((int(th) for th, _ in lineup_ps_ths_vps), default=0)
                if lineup_ps_th_vps > 0:
                    th_shift = max(0, lineup_ps_th_vps - 55)
                    b1 = min(cap, max(b1, lineup_ps_th_vps) + 3)
                    b2 = min(cap, max(b1, b2 + th_shift + 3))
                    b3 = min(cap, max(b2, b3 + th_shift))
                    b4 = min(cap, max(b3, b4))
                    s1 = round(s1 + 0.14, 2)
                    s2 = round(min(s1, s2 + 0.08), 2)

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

    eff_auto_shift = 0
    if not use_wk_curve and auto_heal > 0:
        eff_auto_shift = max(0, int(round(auto_heal * 0.80)) - max(0, int(pre_train_buffer or 0)))

    if vps_scale_override is not None:
        vps_scale = max(0.0, float(vps_scale_override))
    else:
        w_vps = (strategy or {}).get("weights") or {}
        # 常规周五 (is_fri_transition -> use_wk_curve=True) 完训即进入周末弹性补给体系，
        # 缩放系数须同步对齐周末标尺，消除商店/扭蛋流周五→周六跨日 40%+ 人为势能断崖（training_flow 两者均为 1.0 零漂移）。
        vps_scale = max(
            0.0,
            float(
                w_vps.get("stamina_potential_scale_weekend", 1.0)
                if use_wk_curve
                else w_vps.get("stamina_potential_scale_weekday", 1.0)
            ),
        )
    if vps_scale != 1.0:
        s1 = round(s1 * vps_scale, 2)
        s2 = round(s2 * vps_scale, 2)
        s3 = round(s3 * vps_scale, 2)
        s4 = round(s4 * vps_scale, 2)
        s5 = round(s5 * vps_scale, 2)

    return {
        "cap": cap,
        "use_five_seg": use_five_seg,
        "b1": b1,
        "b2": b2,
        "b3": b3,
        "b4": b4,
        "s1": s1,
        "s2": s2,
        "s3": s3,
        "s4": s4,
        "s5": s5,
        "eff_auto_shift": eff_auto_shift,
    }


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
    curve = resolve_stamina_potential_curve(
        state,
        extra_w_gain=extra_w_gain,
        cap_override=cap_override,
        sched_ctx=sched_ctx,
        is_weekend=is_weekend,
        strategy=strategy,
        vps_scale_override=vps_scale_override,
        pre_train_buffer=pre_train_buffer,
    )
    if curve is None:
        return 0.0
    cap = curve["cap"]
    b1, b2, b3, b4 = curve["b1"], curve["b2"], curve["b3"], curve["b4"]
    s1, s2, s3, s4, s5 = curve["s1"], curve["s2"], curve["s3"], curve["s4"], curve["s5"]
    x_raw = max(0, min(cap, int(ps)))
    x = min(cap, x_raw + int(curve["eff_auto_shift"]))

    v = min(x, b1) * s1
    if x > b1:
        v += (min(x, b2) - b1) * s2
    if x > b2:
        v += (min(x, b3) - b2) * s3
    if curve["use_five_seg"]:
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


def _eval_shelf_buffered_curve_value(
    ps: int,
    curve: dict,
    gap_room: int,
    shelf_potions: list[tuple[int, float]],
) -> float:
    """
    在同源跨日延展凹势曲线 V_ext(x) 上计算有限货架稳药库存的精确上确界卷积（凹包络）：
        V*(x) = max_{0 <= q_i <= Q_i} [ V_ext(x + sum q_i) - sum c_i * q_i ]
    - 严格连续、单调非减、保持离散凹性 (Δ²V* <= 0) 与同回合 Telescoping 零重复计价；
    - 免费药 (c=0) 精确退化为跨日活期血库右移，廉价药 (c>0) 自动按单位成本截平高于 c 的边际斜率且绝不压塌高价段；
    - 无可用稳药或所有稳药单位成本 >= 曲线最高斜率时严格退化为原版 V_ps(ps)。
    """
    cap = int(curve["cap"])
    use_five = bool(curve["use_five_seg"])
    b1, b2, b3, b4 = int(curve["b1"]), int(curve["b2"]), int(curve["b3"]), int(curve["b4"])
    s1, s2, s3, s4, s5 = (
        float(curve["s1"]),
        float(curve["s2"]),
        float(curve["s3"]),
        float(curve["s4"]),
        float(curve["s5"]),
    )
    g_room = max(0, int(gap_room or 0))
    cap_eff = cap + g_room

    # 构建严格单调分段 (seg_end, slope)
    segs: list[tuple[int, float]] = [(b1, s1)]
    if b2 > b1:
        segs.append((b2, s2))
    if b3 > b2:
        segs.append((b3, s3))
    if use_five:
        if b4 > b3:
            segs.append((b4, s4))
        b_last = b4
        s_healthy = s4
        s_near_cap = s5
    else:
        b_last = b3
        s_healthy = s3
        s_near_cap = s4

    if g_room > 0:
        tail_w = max(0, cap - b_last)
        b_tail_start = max(b_last, cap_eff - tail_w)
        s_bank = 0.0 if s_near_cap <= 0.0 else round(min(s_healthy, max(s_near_cap, s_healthy * 0.65)), 2)
        if b_tail_start > b_last:
            segs.append((b_tail_start, s_bank))
        if cap_eff > b_tail_start:
            segs.append((cap_eff, s_near_cap))
    elif cap > b_last:
        segs.append((cap, s_near_cap))

    x_raw = max(0, min(cap, int(ps)))
    cur_x = min(cap_eff, x_raw + int(curve.get("eff_auto_shift", 0) or 0))

    # 1. 基础点 V_ext(cur_x)
    v = 0.0
    prev_e = 0
    for seg_e, seg_s in segs:
        if cur_x <= prev_e:
            break
        w_seg = min(cur_x, seg_e) - prev_e
        if w_seg > 0:
            v += w_seg * seg_s
        prev_e = seg_e

    # 2. 按单位边际成本 c_i 从低到高贪心消耗有限库存 Q_i（仅当段斜率 > c_i 时兑现）
    ordered_pots = sorted(
        (
            (int(q_ps), max(0.0, float(u_cost)))
            for q_ps, u_cost in shelf_potions
            if int(q_ps or 0) > 0
        ),
        key=lambda item: item[1],
    )
    seg_idx = 0
    n_segs = len(segs)
    while seg_idx < n_segs and cur_x >= segs[seg_idx][0]:
        seg_idx += 1

    for rem_q, u_cost in ordered_pots:
        while rem_q > 0 and seg_idx < n_segs:
            seg_e, seg_s = segs[seg_idx]
            if cur_x >= seg_e:
                seg_idx += 1
                continue
            if seg_s <= u_cost + 1e-9:
                break
            take = min(rem_q, seg_e - cur_x)
            v += take * (seg_s - u_cost)
            cur_x += take
            rem_q -= take
            if cur_x >= seg_e:
                seg_idx += 1

    return round(v, 2)


def calc_stamina_potential_with_shelf_buffer(
    ps: int,
    state: dict,
    *,
    shelf_potions: Optional[list[tuple[int, float]]] = None,
    shelf_rem_rounds: int = 1,
    extra_w_gain: int = 0,
    cap_override: Optional[int] = None,
    sched_ctx: Optional[dict] = None,
    is_weekend: Optional[bool] = None,
    strategy: Optional[dict] = None,
    vps_scale_override: Optional[float] = None,
    pre_train_buffer: int = 0,
) -> float:
    """
    感知货架可随时兑现免费/超低价稳药后的平日体力势能 V*(ps)：
    - 无可用货架药缓冲或处于周末曲线时严格退化为 calc_stamina_potential（零漂移）；
    - 仅由平日训练打分显式传入 shelf_potions，绝不污染买药自身估值、周末 DP 与剧情事件血库。
    """
    if not shelf_potions or bool(is_weekend):
        return calc_stamina_potential(
            ps,
            state,
            extra_w_gain=extra_w_gain,
            cap_override=cap_override,
            sched_ctx=sched_ctx,
            is_weekend=is_weekend,
            strategy=strategy,
            vps_scale_override=vps_scale_override,
            pre_train_buffer=pre_train_buffer,
        )
    curve = resolve_stamina_potential_curve(
        state,
        extra_w_gain=extra_w_gain,
        cap_override=cap_override,
        sched_ctx=sched_ctx,
        is_weekend=is_weekend,
        strategy=strategy,
        vps_scale_override=vps_scale_override,
        pre_train_buffer=pre_train_buffer,
    )
    if curve is None:
        return 0.0
    gap_room = estimate_shop_window_stamina_room(state, max(1, int(shelf_rem_rounds or 1)))
    return _eval_shelf_buffered_curve_value(ps, curve, gap_room, shelf_potions)


def calc_stamina_potential_delta_with_shelf_buffer(
    start_ps: int,
    end_ps: int,
    state: dict,
    *,
    shelf_potions: Optional[list[tuple[int, float]]] = None,
    shelf_rem_rounds: int = 1,
    extra_w_gain: int = 0,
    cap_override: Optional[int] = None,
    sched_ctx: Optional[dict] = None,
    is_weekend: Optional[bool] = None,
    strategy: Optional[dict] = None,
    vps_scale_override: Optional[float] = None,
    pre_train_buffer: int = 0,
) -> float:
    """
    感知货架可随时兑现免费/超低价稳药后的平日单步体力势能增量 V*(end_ps) - V*(start_ps)：
    - 严守物理单调护栏：有货架药绝不会令正回体更值钱，也绝不会令扣体更痛；
    - 无货架药缓冲或周末模式下与 calc_stamina_potential_delta 严格逐比特一致。
    """
    raw_delta = calc_stamina_potential_delta(
        start_ps,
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
    if not shelf_potions or bool(is_weekend) or int(start_ps) == int(end_ps):
        return raw_delta
    v_end = calc_stamina_potential_with_shelf_buffer(
        end_ps,
        state,
        shelf_potions=shelf_potions,
        shelf_rem_rounds=shelf_rem_rounds,
        extra_w_gain=extra_w_gain,
        cap_override=cap_override,
        sched_ctx=sched_ctx,
        is_weekend=is_weekend,
        strategy=strategy,
        vps_scale_override=vps_scale_override,
        pre_train_buffer=pre_train_buffer,
    )
    v_start = calc_stamina_potential_with_shelf_buffer(
        start_ps,
        state,
        shelf_potions=shelf_potions,
        shelf_rem_rounds=shelf_rem_rounds,
        extra_w_gain=extra_w_gain,
        cap_override=cap_override,
        sched_ctx=sched_ctx,
        is_weekend=is_weekend,
        strategy=strategy,
        vps_scale_override=vps_scale_override,
        pre_train_buffer=pre_train_buffer,
    )
    adj = round(v_end - v_start, 2)
    if int(end_ps) > int(start_ps):
        return round(max(0.0, min(raw_delta, adj)), 2)
    return round(min(0.0, max(raw_delta, adj)), 2)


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
    # 龙宫寺 650 档达标 R30（W5·周二）：次日 R31 起连续 4 天商店/药全 0 金免费，无需替周三~周五预留稳药费
    if is_ryuguji_650_pre_refresh_eve(state, exp_r):
        return 0, ""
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
    lineup_cids_pr = set(state.get("teammate_char_ids") or [])
    if state.get("main_char_id"):
        lineup_cids_pr.add(state.get("main_char_id"))
    has_shira_pr = 1045 in lineup_cids_pr
    _shira_free_ps_map = {**SHIRAKAMI_SPECIAL_DRINK_PS, **SHIRAKAMI_SUPER_DRINK_PS}
    safe_pots = []
    free_pot_ps_total = 0
    safe_zero_fails = []
    for it in store_items:
        if not is_store_item_buyable(it):
            continue
        iid_pr = int(it.get("id", 0) or 0)
        pot_price = int(it.get("price", 0) or 0)
        it_num = max(1, int(it.get("num", 1) or 1))
        meta = get_store_item_meta(iid_pr, state)
        if not meta:
            if has_shira_pr and pot_price <= 0 and iid_pr in _shira_free_ps_map:
                free_pot_ps_total += _shira_free_ps_map[iid_pr] * it_num
            continue
        if (
            meta.get("cat") == "stamina"
            and not meta.get("is_gamble")
            and int(meta.get("stat_delta", 0) or 0) >= 0
        ):
            pot_ps, _ = get_store_potion_effective_ps(meta, state)
            if pot_ps > 0:
                if pot_price <= 0:
                    free_pot_ps_total += pot_ps * it_num
                elif pot_price <= gold:
                    safe_pots.append((pot_price, pot_ps, meta.get("name", "精力药"), it_num))
        elif (
            is_bliz_pr
            and meta.get("cat") == "buff"
            and meta.get("subcat") == "zero_fail"
            and 0 < pot_price <= gold
        ):
            safe_zero_fails.append((pot_price, meta.get("name", "神之庇佑")))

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
    lineup_ths = get_lineup_ps_bonus_thresholds(state)
    lineup_th = max((int(th) for th, _ in lineup_ths), default=0)
    safe_floor = max(55, int(lineup_th or 0))
    ps_after_cur = ps + next_heal - cur_burn
    near_normal = min(rem_normal, 1)
    near_sat = 1 if (rem_normal == 0 and rem_sat > 0) else 0
    proj_end_ps = ps_after_cur - int(round(near_normal * per_turn_burn)) - near_sat * 5

    base_res_gold = 0
    base_res_reason = ""
    if safe_pots and not (ps_after_cur >= safe_floor and proj_end_ps >= safe_floor - 5):
        deficit = max(safe_floor - ps_after_cur, safe_floor - proj_end_ps)
        # 优先预留足够覆盖缺口（至少 45 体档或最大可用档）里最便宜的稳药，确保关键时刻买得起
        need_pot_ps = min(deficit, 45)
        enough_pots = [p for p in safe_pots if p[1] >= need_pot_ps]
        chosen = (
            min(enough_pots, key=lambda x: (x[0], -x[1]))
            if enough_pots
            else min(safe_pots, key=lambda x: (x[0], -x[1]))
        )
        base_res_gold = chosen[0]
        base_res_reason = f"留药钱({chosen[2]})"

    # 雪原 200 级强化·温泉 R22~R24 为 R25 周四全员上阵（耗体 -45）专项预留稳药钱或神之庇佑钱：
    # - 严格仅在 has_blizzard_onsen_r25_full_team(state) 且 22 <= exp_r <= 24 时生效（<200 级与 ch5 零漂移）；
    # - 若已挂覆盖至 R25 的神之庇佑 (205) 或货架 0 金免费稳药已足够兜底则不额外锁钱；
    # - R22~R23 优先锁温和稳药钱（仅在 R24 前夜或 R23 残体时纳入神之庇佑预算，防 R22 满体过早锁高价护盾）。
    r25_res_gold = 0
    r25_res_reason = ""
    if is_bliz_pr and 22 <= exp_r <= 24 and has_blizzard_onsen_r25_full_team(state):
        st_rounds_pr = state.get("state_rounds") or {}
        need_r25_days = 25 - exp_r + 1
        has_r25_shield = (205 in act_st) and (
            st_rounds_pr.get(205) is None or int(st_rounds_pr.get(205) or 0) >= need_r25_days
        )
        if not has_r25_shield:
            _, r25_safe_raw = get_blizzard_onsen_r25_ps_req(state)
            r25_safe_floor = max(safe_floor, r25_safe_raw)
            mid_onsen_turns = max(0, 24 - exp_r)
            proj_r25_start_ps = ps_after_cur - int(round(mid_onsen_turns * 32.0 * milk_mult))
            if (proj_r25_start_ps + free_pot_ps_total) < r25_safe_floor:
                r25_need_ps = min(60, r25_safe_floor - (proj_r25_start_ps + free_pot_ps_total))
                # 构造单瓶与同款多瓶稳药候选
                r25_pot_cands: list[tuple[int, int, str]] = []
                for p_price, p_ps, p_name, p_num in safe_pots:
                    r25_pot_cands.append((p_price, p_ps, p_name))
                    if p_num >= 2 and p_ps < r25_need_ps and (p_price * 2) <= gold:
                        r25_pot_cands.append((p_price * 2, p_ps * 2, f"{p_name}×2"))
                full_rescue_cands: list[tuple[int, str]] = []
                for c_price, c_ps, c_name in r25_pot_cands:
                    if c_ps >= r25_need_ps:
                        full_rescue_cands.append((c_price, f"留R25药钱({c_name})"))
                allow_shield_reserve = (exp_r == 24) or (exp_r == 23 and ps_after_cur < 85)
                if allow_shield_reserve and safe_zero_fails:
                    cheapest_zf = min(safe_zero_fails, key=lambda x: x[0])
                    full_rescue_cands.append((cheapest_zf[0], f"留R25庇佑钱({cheapest_zf[1]})"))
                if full_rescue_cands:
                    r25_res_gold, r25_res_reason = min(full_rescue_cands, key=lambda x: x[0])
                elif r25_pot_cands:
                    best_part = min(r25_pot_cands, key=lambda x: (-x[1], x[0]))
                    r25_res_gold = best_part[0]
                    r25_res_reason = f"留R25药钱({best_part[2]})"

    if r25_res_gold > base_res_gold:
        return r25_res_gold, r25_res_reason
    return base_res_gold, base_res_reason
