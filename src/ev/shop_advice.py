#!/usr/bin/env python3
"""
ev/shop_advice.py — 商店单项采购建议、岚山补货排序与决赛清仓规划（DAG L6）。
"""

from __future__ import annotations

from typing import Optional

from coach_catalogs import (
    BLIZZARD_STORE_FREE_GIFT_ID,
    BLIZZARD_STORE_FREE_GIFT_THRESHOLD,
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
    calc_1200_marginal_weight,
    clean_store_item_display_name,
    cmd_has_companion_npc,
    count_training_days_in_window,
    get_crit_ready_equipment_count,
    get_remaining_trains,
    get_store_item_meta,
    get_store_potion_effective_ps,
    get_weekday_supply_vps_scale,
    has_doumeki_in_lineup,
    has_pending_blizzard_shop_ppa_growth,
    is_match_day_round,
    is_store_item_buyable,
)
from .strategy import fast_strategy_archetype, get_default_strategy, get_weekday_gold_reserve
from .facility import calc_shop_facility_book_p5_ev
from .stamina import (
    calc_stamina_potential_delta,
    calc_weekday_shop_potion_reserve,
    get_upcoming_schedule_context,
)
from .keep_gold import calc_keep_gold_ev
from .shop_core import (
    calc_arashiyama_item_chain_metrics,
    calc_hinata_buy3_rebate,
    calc_shop_bond_item_ev,
    calc_shop_stat_item_ev,
    estimate_arashiyama_full_clear_cost,
    estimate_potion_stat_ev,
    eval_final_clearance_stamina_stat_item,
    get_arashiyama_restock_profile,
    get_hinata_rebate_cap,
    gold_after_store_buy_with_hinata,
    is_recommended_free_store_item,
    is_shirakami_special_store_item,
    is_store_item_arashiyama_restockable,
    resolve_shirakami_store_item_name,
)
from .blizzard import calc_blizzard_buy5_marginal_ev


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
        gold_opp = calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy)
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
    fut_base_panel = 0.65 * stage_panel + 0.35 * min(95.0, max(32.0, float(panel_gain)))

    lineup_all_eb = set(state.get("teammate_char_ids") or []) | (
        {state["main_char_id"]} if state.get("main_char_id") else set()
    )
    synergy_hits = sum(1 for cid in (1046, 1035, 1007, 1012, 1030, 1031, 1001) if cid in lineup_all_eb)
    arch_key_eb, _, _ = fast_strategy_archetype(strategy)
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
            meta = get_store_item_meta(iid, state)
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
) -> dict:
    """
    统一评估商店『同心护符』(21010, 5天全队友表情+5%) 的平日购买建议：
    - 训练流 (training / strategy=None)：100% 维持原有口径零漂移；
    - 非训练流 (store / gacha / minigame)：按低合训倍率重估 est_ev，并与 calc_keep_gold_ev 真实边际金价比价，
      避免向高留金/低合训流派错误推荐 100 金同心护符。
    """
    arch_key, _, _ = fast_strategy_archetype(strategy)
    if arch_key == "training":
        now_bonus = (
            max(3, int(round(panel_gain * 0.05 * eff_mates_now * (1.25 if eff_mates_now >= 1.8 else 1.0))))
            if eff_mates_now >= 1
            else 0
        )
        est_ev = now_bonus * 1.15 + max(0, cov_trains - 1) * 11.5
        worth_ok = (exp_r < 43) or (
            est_ev > calc_finals_weekday_buff_gold_opp(gold, price, state, strategy=strategy) + 2.0
        )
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
        target_g = int(gold_task.get("target_gold", 650) or 650)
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
    arch_key, _, _ = fast_strategy_archetype(strategy)
    exp_r = infer_exp_round(state)
    is_refresh_day = exp_r in (9, 44)
    is_blz_refresh_open = is_blizzard_chapter(state) and is_refresh_day
    if arch_key != "store" and not is_blz_refresh_open:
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
    cid_wd = int(state.get("chapter_cfg_id", 7) or 7)
    active_states_wd = state.get("active_states") or set()
    state_rounds_wd = state.get("state_rounds") or {}
    is_free_spree_last_wd = (377 in active_states_wd) and (int(state_rounds_wd.get(377, 1) or 1) <= 1)
    is_blz_ch6_r43_defer = (cid_wd == 6 and exp_r == 43 and not is_free_spree_last_wd)
    is_blz_defer_ppa_weekday = (
        is_blizzard_chapter(state)
        and (not is_refresh_day)
        and exp_r < 45
        and (has_pending_blizzard_shop_ppa_growth(state) or is_blz_ch6_r43_defer)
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
        is_restockable = bool(is_store_item_arashiyama_restockable(it, state))
        if is_shira_sp and not is_shira_free and iid not in SHIRAKAMI_SUPER_DRINK_PS:
            if arch_key != "store":
                continue
            if is_blz_defer_ppa_weekday:
                # 雪原常规平日（非 R09/R44 刷店前夜且餐车 < 9 级）：2★ 白神超强力商品同吃商店加成且占岚山补货槽，
                # 与常规吃 PPA 属性货及 0★ 赠礼一致延后至刷店前最后窗口统筹，避免周一刚开店即催买白耗补货槽
                continue
            # 白神 2★ 原价 30 金超强力商品（含被 2★ 名雪减至 0 金；~95 EV）豁免常规属性书底仓拦截，买得起且净赚为正即必买
            if price < 0 or price > gold:
                continue
            raw_gross_ev = 95.0
            gross_ev = raw_gross_ev
            name = "白神超强力商品" if price == 0 else f"白神超强力商品#{iid}"
            tag = "白神2★折0金" if price == 0 else "白神2★特供"
            cat = "special"
        else:
            if has_gold_task or price <= 0 or price > spendable:
                continue
            meta = get_store_item_meta(iid, state)
            if not meta or meta.get("cat") != "stat":
                continue
            uses_ppa_stat = bool(meta.get("uses_store_ppa"))
            if is_blz_defer_ppa_weekday and uses_ppa_stat:
                # 雪原常规平日（非 R09/R44 刷店前夜且餐车 < 9 级）：商店流全员均为购买瞬间结算，
                # 吃商店 PPA 的付费属性货一律延后至刷店前最后窗口等餐车升阶再统一扫货，平日不催买
                continue
            s_res = calc_shop_stat_item_ev(iid, state, strategy=strategy)
            raw_gross_ev = float(s_res.get("ev", 0.0) or 0.0)
            if raw_gross_ev <= 0.0:
                continue
            if arch_key != "store" and (raw_gross_ev / float(price)) < 0.65:
                continue
            gross_ev = raw_gross_ev
            if is_blizzard_chapter(state):
                gross_ev += calc_blizzard_buy5_marginal_ev(state, strategy=strategy, step_buys=1)
            name = str(meta.get("name") or f"属性道具#{iid}")
            tag = str(s_res.get("tag") or "商店属性")
            cat = "stat"

        base_gold_opp = round(base_kg - calc_keep_gold_ev(max(0, gold - price), state, strategy=strategy), 2)
        base_net_ev = round(raw_gross_ev - base_gold_opp, 1)
        gold_after_h = gold_after_store_buy_with_hinata(gold, price, state, step_buys=1)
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
                is_restockable=is_restockable,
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
            "base_net_ev": base_net_ev,
            "is_restockable": is_restockable,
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
                x["net_ev"] + x["arashi_chain_net"],
                x["arashi_slot_net"],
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

    strat_eff = strategy if strategy is not None else get_default_strategy()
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
        else:
            rest_items.append(dict(it))

    if len(rest_items) <= 1:
        return pure_free + gold_arb_front + rest_items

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
        is_stat_like = bool(
            is_shira_stat_sp
            or kind in ("special", "stat", "stamina_stat")
            or (isinstance(meta, dict) and meta.get("cat") == "stat")
            or (is_final and isinstance(meta, dict) and meta.get("cat") == "stamina" and float(meta.get("stat_delta", 0) or 0) > 0)
        )
        u_ev = 0.0
        if is_shira_stat_sp or kind == "special":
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
        )
        is_discounted_zero_restock = bool(price == 0 and restockable and not is_shira_stat_sp)
        raw_scored.append((
            idx_r,
            it,
            metrics,
            u_ev,
            price,
            restockable,
            is_stat_like,
            is_discounted_zero_restock,
            is_shira_stat_sp,
        ))
        if is_stat_like:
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
    rem_after_full_clear = max(0, eff_gold + est_hinata_reb - full_clear_cost)
    per_cap_cur = int(prof.get("per_item_cap", 2) or 2)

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
    ) in raw_scored:
        # 满补原地收尾（0 占槽且无 EV 损耗）：
        # 某属性大件已达单品补货上限（cur_r >= per_item_cap，再买绝不消耗全店补货槽），
        # 且当前预算足以包圆全店待买货 + 剩余全部补货槽，且即便扣完满补货后在低余金处边际净 EV 仍 > 0：
        # 留在高优队首让玩家鼠标原地连点清完刚补出的 1~2 本，避免白白绕开再转一圈回来；
        # 若预算不足包圆（缺钱/挤穿留金线），严格放回后置以保留现金抽取其他商品的补货期权。
        cur_r_i = int(metrics.get("cur_restocked", 0) or 0)
        is_capped_finish = False
        if (
            can_afford_full_clear
            and restockable
            and is_stat_like
            and (not is_discounted_zero_restock)
            and (not metrics["can_restock"])
            and cur_r_i >= per_cap_cur
            and u_ev > 0.0
        ):
            if is_final or price <= 0:
                is_capped_finish = True
            else:
                cnt_i = max(1, int(it.get("count", 1) or 1))
                spend_i = price * cnt_i
                kg_after_hi = calc_keep_gold_ev(rem_after_full_clear + spend_i, state, strategy=strat_eff)
                kg_after_lo = calc_keep_gold_ev(rem_after_full_clear, state, strategy=strat_eff)
                post_clear_opp = max(gold_unit_opp, max(0.0, (kg_after_hi - kg_after_lo) / float(spend_i)))
                if u_ev > float(price) * post_clear_opp:
                    is_capped_finish = True

        # 门槛：必须是可补货属性大件/白神特供（或满足零损耗条件的满补原地收尾大件），严禁给折后 0 金占槽小件贴高优旗标；
        # 缺钱模式下放宽 12.0 硬门槛为 expected_extra_buys > 0 且 per_slot_net_ev > 0，防止 30 金蓝书或 1200+ 折半后被误踢
        if is_capped_finish:
            is_high_slot = True
        elif is_gold_bottleneck:
            is_high_slot = bool(
                restockable
                and is_stat_like
                and (not is_discounted_zero_restock)
                and metrics["can_restock"]
                and metrics["expected_extra_buys"] > 0.0
                and metrics["per_slot_net_ev"] > 0.0
            )
        else:
            is_high_slot = bool(
                restockable
                and is_stat_like
                and (not is_discounted_zero_restock)
                and metrics["can_restock"]
                and (metrics["per_slot_net_ev"] >= 12.0 or (metrics["is_stacking"] and u_ev >= 20.0))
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

    if not any(x[2] for x in scored_rest):
        if not (has_paid_restock_stat and has_discounted_zero):
            return pure_free + gold_arb_front + rest_items

    # 满补原地收尾（0 占槽且够包圆零损耗）稳居高优队首，避免玩家绕开刚补出的 1~2 本再转一圈回来；
    # 缺钱模式按「白神特供 → EV/金 → 单槽净变现 → 单件 EV」死磕高性价比可补货小件；
    # 缺槽模式（含 2★ 叠层）按「满补原地收尾 → 正在叠层 → 单槽净变现 → 单件 EV → 单价」喂给贵大件；非大件保持原相对顺序。
    # 注意：只要存在可补货付费属性大件，即使 1200+ 折半导致 per_slot_net_ev < 12.0 或低金买不起连补，
    # 所有折后 0 金占槽小件（is_discounted_zero_restock）一律压到可补货付费大件之后，且绝不贴 arashiyama_restock_prio=True！
    def _arashi_entry_sort_key(x: tuple) -> tuple:
        if is_gold_bottleneck:
            return (
                1 if x[10] else 0,
                1 if x[9] else 0,
                x[4] / max(1, x[5]),
                x[3]["per_slot_net_ev"],
                x[4],
                -x[0],
            )
        return (
            1 if x[10] else 0,
            1 if x[3]["is_stacking"] else 0,
            x[3]["per_slot_net_ev"],
            x[4],
            x[5],
            -x[0],
        )

    high_entries = [x for x in scored_rest if x[2]]
    low_entries = [x for x in scored_rest if not x[2]]
    high_entries.sort(key=_arashi_entry_sort_key, reverse=True)
    # 若存在特别高单槽 EV 大件（>= 25 EV/槽），把原本因价格=0 而被标为 free 的低 EV 折后货压到 low_entries
    if high_entries:
        top_slot_ev = max(x[3]["per_slot_net_ev"] for x in high_entries)
        if top_slot_ev >= 25.0:
            kept_high = []
            demoted_zero_low = []
            for x in high_entries:
                if x[5] == 0 and x[3]["per_slot_net_ev"] < top_slot_ev * 0.55 and not x[3]["is_stacking"] and not x[10]:
                    demoted_zero_low.append(x)
                else:
                    kept_high.append(x)
            if kept_high:
                high_entries = kept_high
                low_entries = low_entries + demoted_zero_low

    if has_paid_restock_stat and has_discounted_zero:
        low_paid_restock_stat = [x for x in low_entries if x[6] and x[7] and x[5] > 0]
        low_discounted_zero = [x for x in low_entries if x[8]]
        low_other = [x for x in low_entries if not (x[6] and x[7] and x[5] > 0) and not x[8]]
        low_paid_restock_stat.sort(key=_arashi_entry_sort_key, reverse=True)
        low_entries = low_paid_restock_stat + low_other + low_discounted_zero

    desired_order: list[tuple[dict, int]] = []
    for x in high_entries:
        it_cp = dict(x[1])
        it_cp["arashiyama_restock_prio"] = True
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

    return pure_free + gold_arb_front + ordered_rest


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

    strat_eff = strategy if strategy is not None else get_default_strategy()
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
        if iid == BLIZZARD_STORE_FREE_GIFT_ID:
            shelf_has_gift5 = True
        elif iid == 31223:
            shelf_has_gift15 = True
        elif iid == 31224:
            shelf_has_gift30 = True
        elif iid == 31226:
            shelf_has_gift60 = True

        meta = get_store_item_meta(iid, state)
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
                    zero_ev_1 = float(eval_final_clearance_stamina_stat_item(iid, state, strat_eff, props_start, cnt=1).get("ev", 0.0) or 0.0)
                zero_restock_cands.append({"entry": entry_f, "unit_ev": zero_ev_1})
            else:
                free_buy_cnt += inum
                free_other_items.append(entry_f)
            continue

        if iprice <= 0 and not (is_shira_sp and not is_shira_free):
            continue

        # 暂先收录所有可能买得起的付费属性候选（含 2★ 白神折 0 金，后续按 effective_gold 与补货槽统筹；2★ 纯回体 30063 在决赛日 0 属性收益跳过）
        cand_kind = ""
        det_rank = 0
        tie_score = 0.0
        if is_shira_sp and not is_shira_free and iid not in SHIRAKAMI_SUPER_DRINK_PS:
            if iprice == 0:
                seen_ids.add(iid)
                nm_sp0 = _resolve_clean_name(iid, meta, is_shira_free, is_shira_sp)
                entry_sp0 = {
                    "id": iid,
                    "kind": "special",
                    "name": nm_sp0,
                    "count": inum,
                    "price": 0,
                    "ev": round(95.0 * inum, 1),
                    "real_gain": 0.0,
                    "tag": "白神2★折0金",
                }
                if arashi_clr_active and is_store_item_arashiyama_restockable(it, state):
                    zero_restock_cands.append({"entry": entry_sp0, "unit_ev": 95.0})
                else:
                    free_buy_cnt += inum
                    free_other_items.append(entry_sp0)
                continue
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
        return eval_final_clearance_stamina_stat_item(cand["id"], state, strat_eff, cur_p, cnt=1)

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

    # 雪原买满赠礼（5件 31222 / 15件 31223 / 30件 31224 / 60件 31226 神秘补给箱）跳档奖励
    can_trigger_gift5 = bool(is_bliz and not shelf_has_gift5 and post_free_buy_cnt < int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD))
    can_trigger_gift15 = bool(is_bliz and not shelf_has_gift15 and post_free_buy_cnt < 15)
    can_trigger_gift30 = bool(is_bliz and not shelf_has_gift30 and post_free_buy_cnt < 30)
    can_trigger_gift60 = bool(is_bliz and not shelf_has_gift60 and post_free_buy_cnt < 60)

    def _gift_milestone_bonus(paid_qty: int, cur_p: dict) -> tuple[float, float, list[str]]:
        if not is_bliz or paid_qty <= 0:
            return 0.0, 0.0, []
        tot_cnt = post_free_buy_cnt + paid_qty
        b_ev = 0.0
        b_real = 0.0
        names: list[str] = []
        for can_trig, thr_cnt, g_iid, g_label in (
            (can_trigger_gift5, int(BLIZZARD_STORE_FREE_GIFT_THRESHOLD), BLIZZARD_STORE_FREE_GIFT_ID, "买5赠礼"),
            (can_trigger_gift15, 15, 31223, "神秘补给箱"),
            (can_trigger_gift30, 30, 31224, "神秘补给箱"),
            (can_trigger_gift60, 60, 31226, "神秘补给箱"),
        ):
            if can_trig and tot_cnt >= thr_cnt:
                g_res = calc_shop_stat_item_ev(
                    g_iid, state, strat_eff, cur_props=cur_p, cnt=1, rem_trains_override=0
                )
                g_ev = float(g_res.get("ev", 0.0) or 0.0)
                if g_ev > 0.0:
                    b_ev += g_ev
                    b_real += float(g_res.get("real_gain", 0.0) or 0.0)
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

                        def _clr_arashi_key(t: tuple[int, dict, int, int]) -> tuple:
                            it_t = t[1]
                            p_t = max(0, int(it_t.get("price", 0) or 0))
                            cnt_t = max(1, int(it_t.get("count", 1) or 1))
                            u_ev_t = float(it_t.get("ev", 0.0) or 0.0) / float(cnt_t)
                            m_t = calc_arashiyama_item_chain_metrics(
                                int(it_t.get("id", 0) or 0),
                                p_t,
                                u_ev_t,
                                sim_gold,
                                0.0,
                                state,
                                profile=arashi_prof_clr,
                                is_restockable=bool(it_t.get("is_restockable", False)),
                                stock_num=cnt_t,
                                is_stat_like=True,
                            )
                            can_rst_pos = bool(m_t["can_restock"] and m_t["per_slot_net_ev"] > 0.0)
                            is_capped_finish_clr = bool(
                                can_clr_full_clear
                                and bool(it_t.get("is_restockable", False))
                                and (not m_t["can_restock"])
                                and int(m_t.get("cur_restocked", 0) or 0) >= per_cap_clr
                                and u_ev_t > 0.0
                            )
                            if is_clr_gold_bottleneck:
                                return (
                                    -(1 if can_rst_pos else 0),
                                    -(u_ev_t / max(1, p_t)),
                                    -m_t["per_slot_net_ev"],
                                    -u_ev_t,
                                    int(it_t.get("id", 0) or 0),
                                )
                            return (
                                -(1 if is_capped_finish_clr else 0),
                                -(1 if m_t["is_stacking"] else 0),
                                -(1 if can_rst_pos else 0),
                                -m_t["per_slot_net_ev"],
                                -u_ev_t,
                                -p_t,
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
    all_items = free_all + gold_arb_items + ordered_paid + deferred_restock_free_items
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
