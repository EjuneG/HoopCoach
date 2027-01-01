#!/usr/bin/env python3
"""
ev/weekend.py — 周末决策汇总、角标格式化与 evaluate_weekend_and_shop 总编排入口（DAG L8）。
"""

from __future__ import annotations

from typing import Optional

from coach_catalogs import get_active_focus
from edu_state_machine import (
    get_ps_max,
    infer_exp_round,
    is_blizzard_chapter,
    is_special_event_gasha_pool,
)

from .constants import BLIZZARD_CANON_TO_NATIVE_ACT
from .primitives import (
    clean_store_item_display_name,
    format_gasha_weights_summary,
    get_store_item_meta,
    is_note_egg_cfg_id,
    normalize_gashapon_cfg_id,
)
from .strategy import resolve_turn_strategy
from .stamina import get_upcoming_schedule_context
from .keep_gold import calc_keep_gold_ev, detect_lineup_archetype
from .shop_core import build_blizzard_shop_meta
from .gacha import evaluate_waka_divination_refresh
from .training import score_training_turn
from .weekend_candidates import build_weekend_action_candidates
from .weekend_shop import build_weekend_shop_optimizer
from .weekend_dp import solve_weekend_dp_routes


def format_weekend_summary_and_badges(
    state: dict,
    ctx: dict,
    shop_ctx: dict,
    cand_ctx: dict,
    dp_res: dict,
) -> dict:
    """阶段 4/4：汇总周末文案、商店速览、#82 笔记彩蛋警报与双端 HUD 角标输出字典。"""
    ps = ctx["ps"]
    ps_cap = ctx["ps_cap"]
    gold = ctx["gold"]
    wk_day = ctx["wk_day"]
    sched_ctx = ctx["sched_ctx"]
    arch = ctx["arch"]
    week_no = ctx["week_no"]
    lookahead_notes = ctx["lookahead_notes"]
    has_weekend_train = ctx["has_weekend_train"]
    is_weekday_outing = bool(ctx.get("is_weekday_outing", False))
    is_gasha_continue = bool(ctx.get("is_gasha_continue", False))
    gasha_pool_stale = bool(ctx.get("gasha_pool_stale", False))
    gasha_select_cnt = int(ctx.get("gasha_select_cnt", 0) or 0)
    gasha_continue_action = str(dp_res.get("gasha_continue_action", "") or "")
    continue_tier_guides = list(dp_res.get("continue_tier_guides") or [])
    weekday_train_scored = ctx.get("weekday_train_scored") or []
    day_tag = ctx["day_tag"]
    scored_sat_trains = ctx["scored_sat_trains"]
    free_items = shop_ctx["free_items"]
    stamina_items = shop_ctx["stamina_items"]
    value_items = shop_ctx["value_items"]
    scored_gashapon = cand_ctx["scored_gashapon"]
    scored_minigame = cand_ctx["scored_minigame"]
    plan_steps = dp_res["plan_steps"]
    headline = dp_res["headline"]
    alt_compact = dp_res["alt_compact"]
    alt_diff_ev = dp_res["alt_diff_ev"]
    act_ev_map = dp_res["act_ev_map"]
    best_act = dp_res["best_act"]
    best_ev = dp_res["best_ev"]
    base_keep_gold_ev = round(float(dp_res.get("base_keep_gold_ev", 0.0) or 0.0), 1)
    shop_baseline_ev = round(float(dp_res.get("shop_baseline_ev", 0.0) or 0.0), 1)
    net_ev_baseline = round(float(dp_res.get("net_ev_baseline", base_keep_gold_ev + shop_baseline_ev)), 1)
    net_best_ev = round(float(dp_res.get("net_best_ev", best_ev - net_ev_baseline)), 1)
    best_compact = dp_res["best_compact"]
    recommended_shop_buys = dp_res["recommended_shop_buys"]

    best_train_opt = None
    second_train_item = None
    best_outing_opt = None
    second_outing_opt = None
    nogami_comparison = None
    if has_weekend_train and scored_sat_trains:
        for t_item in scored_sat_trains:
            r_info = act_ev_map.get((0, t_item["idx"]))
            t_item["route_ev"] = r_info["total_ev"] if r_info else t_item["score"]
            t_item["net_route_ev"] = (
                r_info["net_total_ev"]
                if (r_info and "net_total_ev" in r_info)
                else (round(r_info["total_ev"] - net_ev_baseline, 1) if r_info else t_item["score"])
            )
            t_item["route_compact"] = r_info["compact"] if r_info else f"🏋️加训【{t_item['name']}】"
        scored_sat_trains.sort(key=lambda x: (x["route_ev"], x["score"]), reverse=True)
        top_t = scored_sat_trains[0]
        best_train_opt = {
            "act": (0, top_t["idx"]),
            "total_ev": top_t["route_ev"],
            "net_total_ev": top_t["net_route_ev"],
            "compact": top_t["route_compact"],
            "train_item": top_t,
        }
        second_train_item = scored_sat_trains[1] if len(scored_sat_trains) > 1 else None

        outing_cands = [
            {
                "act": ak,
                "total_ev": av["total_ev"],
                "net_total_ev": av.get("net_total_ev", round(av["total_ev"] - net_ev_baseline, 1)),
                "compact": av["compact"],
            }
            for ak, av in act_ev_map.items()
            if ak[0] != 0 and ak != (1, 1)
        ]
        outing_cands.sort(key=lambda x: x["total_ev"], reverse=True)
        best_outing_opt = outing_cands[0] if outing_cands else None
        second_outing_opt = outing_cands[1] if len(outing_cands) > 1 else None

        plan_steps = [s for s in plan_steps if not s.startswith("🥈 ")]
        if best_act[0] == 0:
            if second_train_item:
                diff_t2 = round(best_ev - second_train_item["route_ev"], 1)
                plan_steps.append(
                    f"🥈 加训次选(EV:{second_train_item['net_route_ev']:.0f}, -{diff_t2:.0f})：{second_train_item['route_compact']} [{second_train_item['reasons']}]"
                )
            if best_outing_opt:
                diff_out = round(best_ev - best_outing_opt["total_ev"], 1)
                alt_compact = best_outing_opt["compact"]
                alt_diff_ev = diff_out
                plan_steps.append(
                    f"🌴 外出最佳(EV:{best_outing_opt['net_total_ev']:.0f}, -{diff_out:.0f})：{best_outing_opt['compact']}"
                )
        else:
            diff_tr = round(best_ev - best_train_opt["total_ev"], 1)
            alt_compact = best_train_opt["compact"]
            alt_diff_ev = diff_tr
            plan_steps.append(
                f"🏋️ 加训最佳(EV:{best_train_opt['net_total_ev']:.0f}, -{diff_tr:.0f})：{best_train_opt['compact']} [{top_t['reasons']}]"
            )
            if second_outing_opt:
                diff_out2 = round(best_ev - second_outing_opt["total_ev"], 1)
                plan_steps.append(
                    f"🥈 外出次选(EV:{second_outing_opt['net_total_ev']:.0f}, -{diff_out2:.0f})：{second_outing_opt['compact']}"
                )
    elif is_weekday_outing and not is_gasha_continue:
        if weekday_train_scored:
            top_wd = weekday_train_scored[0]
            top_wd_info = act_ev_map.get((0, int(top_wd.get("idx", 0))))
            top_wd_tot = float(top_wd_info["total_ev"]) if top_wd_info else round(float(top_wd["score"]) + base_keep_gold_ev, 1)
            best_train_opt = {
                "act": (0, int(top_wd.get("idx", 0))),
                "total_ev": top_wd_tot,
                "net_total_ev": round(top_wd_tot - base_keep_gold_ev, 1),
                "compact": top_wd_info["compact"] if top_wd_info else f"🏋️平日训练【{top_wd['name']}】",
                "train_item": top_wd,
            }
            if len(weekday_train_scored) > 1:
                second_train_item = weekday_train_scored[1]
        outing_cands_wd = [
            {
                "act": ak,
                "total_ev": av["total_ev"],
                "net_total_ev": av.get("net_total_ev", round(av["total_ev"] - base_keep_gold_ev, 1)),
                "compact": av["compact"],
            }
            for ak, av in act_ev_map.items()
            if ak[0] > 0 and ak != (1, 1)
        ]
        outing_cands_wd.sort(key=lambda x: x["total_ev"], reverse=True)
        best_outing_opt = outing_cands_wd[0] if outing_cands_wd else None
        second_outing_opt = outing_cands_wd[1] if len(outing_cands_wd) > 1 else None

        # 对称整理野上额外出行 vs 平日训练双轨对比（与百目鬼加训同等级显式呈现）
        if best_train_opt and best_outing_opt:
            plan_steps = [s for s in plan_steps if not s.startswith("🥈 ")]
            if best_act[0] == 0:
                diff_out_wd = round(best_ev - best_outing_opt["total_ev"], 1)
                alt_compact = best_outing_opt["compact"]
                alt_diff_ev = diff_out_wd
                plan_steps.append(
                    f"🌴 野上外出最佳(EV:{best_outing_opt['net_total_ev']:.0f}, -{diff_out_wd:.0f})：{best_outing_opt['compact']}"
                )
            else:
                diff_tr_wd = round(best_ev - best_train_opt["total_ev"], 1)
                alt_compact = best_train_opt["compact"]
                alt_diff_ev = diff_tr_wd
                plan_steps.append(
                    f"🏋️ 平日训练最佳(EV:{best_train_opt['net_total_ev']:.0f}, -{diff_tr_wd:.0f})：{best_train_opt['compact']}"
                )
                if second_outing_opt:
                    diff_o2_wd = round(best_ev - second_outing_opt["total_ev"], 1)
                    plan_steps.append(
                        f"🥈 外出次选(EV:{second_outing_opt['net_total_ev']:.0f}, -{diff_o2_wd:.0f})：{second_outing_opt['compact']}"
                    )

        gasha_wd_e = act_ev_map.get((6, 17))
        work_wd_cands = [act_ev_map[k] for k in ((8, 20), (8, 19)) if k in act_ev_map]
        work_wd_cands.sort(key=lambda x: x["total_ev"], reverse=True)
        best_work_wd = work_wd_cands[0] if work_wd_cands else None
        g_prof_wd = cand_ctx.get("gasha_profile") or {}
        g_bench_wd = int(g_prof_wd.get("gold_benchmark", 360) or 360)
        nogami_comparison = {
            "best_train_ev": best_train_opt["net_total_ev"] if best_train_opt else None,
            "best_train_compact": best_train_opt["compact"] if best_train_opt else "",
            "best_gacha_ev": gasha_wd_e["net_total_ev"] if gasha_wd_e else None,
            "best_gacha_compact": gasha_wd_e["compact"] if gasha_wd_e else "",
            "best_work_ev": best_work_wd["net_total_ev"] if best_work_wd else None,
            "best_work_compact": best_work_wd["compact"] if best_work_wd else "",
            "gold_benchmark": g_bench_wd,
            "gold_gap_to_bench": max(0, g_bench_wd - gold),
            "verdict": (
                "train"
                if best_act[0] == 0
                else ("gacha" if best_act[0] == 6 else ("work" if best_act[0] == 8 else "other"))
            ),
        }

    # 汇总单行商店货架速览（供终端复盘查看当前货架余量与动态 EV；商店内 HUD 推荐统一读 recommended_shop_buys）
    shop_parts = []
    if free_items:
        shop_parts.append("🎁0金:" + "/".join(x["name"] for x in free_items))
    if stamina_items:
        st_strs = []
        for x in stamina_items[:2]:
            if x.get("is_gamble"):
                ps_s = f"50%+{x.get('max_ps', x['ps'] * 2)}/0体"
            else:
                ps_s = f"+{x['ps']}体"
            st_strs.append(f"{x['name']}×{x['num']}({x['price']}金{ps_s})")
        shop_parts.append("⚡" + "/".join(st_strs))
    else:
        shop_parts.append("⚡无药")
    if value_items:
        v_strs = []
        for x in value_items[:2]:
            if x.get("ev", 0) > 0:
                tag_s = f"·{x['tag']}" if x.get("tag") else ""
                v_strs.append(f"{x['name']}({x['price']}金 EV:{x['ev']:.0f}{tag_s})")
            else:
                v_strs.append(f"{x['name']}({x['price']}金)")
        shop_parts.append("🌟" + "/".join(v_strs))
    shop_one_line = "🛒 商店货架: " + " | ".join(shop_parts)

    _exp_r_free_wk = infer_exp_round(state)
    _is_blz_pre_refresh_wk = is_blizzard_chapter(state) and (
        wk_day == 2 or _exp_r_free_wk in (14, 21, 28, 35, 42) or bool(ctx.get("is_final_single_weekend", False))
    )
    # 周末 hud_free_tip 同样与 recommended_shop_buys 同源：
    # 非末周周六延后至周日的 0 金道具不再弹出周六进店催领，仅在周六动态凑钱解封 / 买单末日 / 周日清仓时显示
    _free_by_id_wk = {int(x.get("id", 0) or 0): x for x in free_items}
    _rec_free_buys_wk = [b for b in (recommended_shop_buys or []) if b.get("cat") == "free"]
    if _rec_free_buys_wk:
        def _resolve_rec_free_name(b_it: dict) -> str:
            bid = int(b_it.get("id", 0) or 0)
            if bid in _free_by_id_wk:
                return clean_store_item_display_name(str(_free_by_id_wk[bid].get("name") or ""))
            rsn_b = str(b_it.get("reason") or "")
            if "(" in rsn_b and rsn_b.endswith(")"):
                return clean_store_item_display_name(rsn_b.split("(", 1)[1][:-1])
            meta_b = get_store_item_meta(bid, state)
            if meta_b and meta_b.get("name"):
                return clean_store_item_display_name(str(meta_b["name"]))
            return f"免费道具#{bid}"

        _cash_unlock_wk = [b for b in _rec_free_buys_wk if b.get("is_cash_unlock")]
        _pure_free_wk = [b for b in _rec_free_buys_wk if not b.get("is_discounted_zero") and not b.get("is_cash_unlock")]
        _disc_zero_wk = [b for b in _rec_free_buys_wk if b.get("is_discounted_zero")]
        if _cash_unlock_wk and not _pure_free_wk:
            _cash_names_wk = " / ".join(_resolve_rec_free_name(x) for x in _cash_unlock_wk)
            hud_free_tip = f"🎁 0金凑钱：{_cash_names_wk}"
        elif _pure_free_wk:
            _free_names_wk = " / ".join(_resolve_rec_free_name(x) for x in _pure_free_wk)
            hud_free_tip = (
                f"⚠️ 刷店前领0金：{_free_names_wk}"
                if _is_blz_pre_refresh_wk
                else f"🎁 0金：{_free_names_wk}"
            )
        else:
            _disc_names_wk = " / ".join(_resolve_rec_free_name(x) for x in _disc_zero_wk)
            hud_free_tip = f"🏷️ 折0金：{_disc_names_wk}"
    else:
        hud_free_tip = ""
    hud_shop_tip = ""
    # 周末 hud_shop_tip 严格与 DP 产出的 recommended_shop_buys 同源：
    # 严禁绕过当回合行动花销（如 120 金笔记继承/扭蛋/街机）与周六留金决策，把被 DP 淘汰的商店商品强行捞回侧边胶囊或进店顶栏
    rec_shop_ids = {int(it.get("id", 0)) for it in (recommended_shop_buys or [])}
    for x in value_items:
        if (
            int(x.get("id", 0)) in rec_shop_ids
            and x.get("ev", 0) >= 26
            and gold >= x["price"]
            and x["name"] not in best_compact
        ):
            hud_shop_tip = f"🛒 {clean_store_item_display_name(x['name'])} ({x['price']}金)"
            break

    mate_line = ""
    lookahead_parts = [lookahead_notes[0]] if lookahead_notes else []
    lookahead_line = " | ".join(lookahead_parts)

    # 任何情况下，只要当回合扭蛋池刷出 #82/#1082/#11082『笔记继承』彩蛋，都单独生成最高优先级警报（不受金币/首选/流派限制）
    note_egg_alert = None
    note_egg_items = (
        []
        if (is_gasha_continue and gasha_pool_stale)
        else [
            x
            for x in scored_gashapon
            if (
                not x.get("is_unknown_cfg")
                and (
                    is_note_egg_cfg_id(int(x.get("cfg_id", 0) or 0), state)
                    or int(x.get("base_cfg_id", 0) or 0) == 82
                )
            )
        ]
    )
    if note_egg_items:
        ne = note_egg_items[0]
        ne_cid = int(ne.get("cfg_id", 82) or 82)
        ne_price = int(ne.get("price", 120))
        ne_idx = int(ne.get("idx", 1))
        ne_can_buy = gold >= ne_price
        ne_short = max(0, ne_price - gold)
        _, ne_tier = normalize_gashapon_cfg_id(ne_cid)
        ne_name = "超增强笔记继承" if ne_tier >= 2 else ("增强笔记继承" if ne_tier == 1 else "笔记继承")
        if ne_can_buy:
            ne_text = f"🌈📜 扭蛋刷出【{ne_name}】(#{ne_idx}·{ne_price}金)"
            ne_short_text = f"🌈扭蛋出{ne_name}(#{ne_idx}·{ne_price}金)"
        else:
            ne_text = f"🌈📜 扭蛋刷出【{ne_name}】(#{ne_idx}·需{ne_price}金，当前差{ne_short}金)"
            ne_short_text = f"🌈扭蛋出{ne_name}(差{ne_short}金)"
        note_egg_alert = {
            "idx": ne_idx,
            "cfg_id": ne_cid,
            "price": ne_price,
            "can_buy": ne_can_buy,
            "short_gold": ne_short,
            "ev": float(ne.get("ev", 0.0)),
            "net_ev": float(ne.get("net_ev", 0.0)),
            "text": ne_text,
            "short_text": ne_short_text,
        }

    # 1036 和歌初咲（文班）占卜刷新扭蛋货架建议
    waka_refresh_advice = None
    if scored_gashapon or (is_gasha_continue and gasha_pool_stale):
        waka_refresh_advice = evaluate_waka_divination_refresh(
            state,
            ctx.get("strategy"),
            scored_gashapon,
            shop_ctx["keep_gold_ev"],
            cand_ctx.get("gasha_profile"),
            gasha_disc=bool(cand_ctx.get("gasha_disc_active", False)),
            is_continue=bool(is_gasha_continue),
            is_pool_stale=bool(is_gasha_continue and gasha_pool_stale),
            is_final_single_weekend=bool(ctx.get("is_final_single_weekend", False)),
        )

    is_cont_active = bool(is_gasha_continue and (scored_gashapon or gasha_pool_stale))
    out_wk = {
        "ps": ps,
        "ps_max": ps_cap,
        "gold": gold,
        "wk_day": wk_day,
        "day_tag": day_tag,
        "lineup_archetype": arch,
        "headline": headline,
        "plan_steps": plan_steps,
        "shop_one_line": shop_one_line,
        "mate_line": mate_line,
        "lookahead_line": lookahead_line,
        "hud_lookahead": sched_ctx.get("hud_lookahead", ""),
        "hud_free_tip": hud_free_tip,
        "hud_shop_tip": hud_shop_tip,
        "note_egg_alert": note_egg_alert,
        "hud_note_egg_tip": note_egg_alert["text"] if note_egg_alert else "",
        "scored_gashapon": scored_gashapon,
        "scored_minigame": scored_minigame,
        "gasha_weights": dict(state.get("gasha_weights") or {}),
        "gasha_weights_summary": format_gasha_weights_summary(state),
        "is_weekday_outing": is_weekday_outing,
        "is_special_event_gasha": bool(ctx.get("is_special_event_gasha", False)),
        "is_gasha_continue": is_cont_active,
        "gasha_pool_stale": bool(is_cont_active and gasha_pool_stale),
        "gasha_select_cnt": gasha_select_cnt,
        "gasha_continue_step": (gasha_select_cnt + 1) if is_cont_active else 1,
        "gasha_continue_action": gasha_continue_action,
        "continue_tier_guides": continue_tier_guides,
        "waka_refresh_advice": waka_refresh_advice,
        "nogami_comparison": nogami_comparison,
        "gasha_is_special": bool(state.get("gasha_is_special", False)),
        "has_weekend_train": has_weekend_train,
        "is_two_day_plan": bool(
            wk_day == 1
            and not ctx.get("is_final_single_weekend", False)
            and not is_weekday_outing
            and not is_cont_active
        ),
        "scored_sat_trains": scored_sat_trains,
        "best_train_opt": best_train_opt,
        "second_train_item": second_train_item,
        "best_outing_opt": best_outing_opt,
        "second_outing_opt": second_outing_opt,
        "best_act": best_act,
        "best_ev": best_ev,
        "base_keep_gold_ev": base_keep_gold_ev,
        "shop_baseline_ev": shop_baseline_ev,
        "net_ev_baseline": net_ev_baseline,
        "net_best_ev": net_best_ev,
        "best_compact": best_compact,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "recommended_shop_buys": recommended_shop_buys,
        "gamble_work_option": dp_res.get("gamble_work_option"),
    }
    if is_blizzard_chapter(state):
        # 契约 #14：act_ev_map 保留规范键并镜像写入雪原原生键 (9..12, 102..106/17)，同时附带 blizzard_best_act 与 blizzard_shop_meta
        for canon_k, native_k in BLIZZARD_CANON_TO_NATIVE_ACT.items():
            if canon_k in act_ev_map and native_k not in act_ev_map:
                act_ev_map[native_k] = act_ev_map[canon_k]
        out_wk["blizzard_best_act"] = BLIZZARD_CANON_TO_NATIVE_ACT.get(best_act, best_act)
        out_wk["blizzard_shop_meta"] = build_blizzard_shop_meta(state)
    return out_wk


def evaluate_weekend_and_shop(
    state: dict,
    strategy: dict,
    *,
    weekday_train_scored: Optional[list] = None,
):
    """
    动态评估周末全行动与商店寻优（严格拆分为 4 段纯函数流水线）：
    1. `_build_weekend_shop_optimizer`: 商店货架盘点与药水/投资/属性书寻优器
    2. `_build_weekend_action_candidates`: 候选动作生成（扭蛋 / 街机 / 打工 / 公园）
    3. `_solve_weekend_dp_routes`: 周六×周日双步 DP、周日单步、野上平日额外出行单步与连抽扭蛋裁决
    4. `_format_weekend_summary_and_badges`: 文案汇总、商店提示与角标返回载荷
    """
    """
    周末出行 (round_type = 2) 与野上平日额外出行 (round_type = 1) 参谋（统一有效属性当量 EV + 商店道具机会成本 & 周日明牌期权联合 DP）：
    严格区分【周六（第1/2动，行动后扭蛋与街机会刷新，但商店货架周六➔周日不刷新）】与【周日（第2/2动，周末最后1动）】，
    同步支持【野上泷平日额外出行（单日单动与今日训练/休息同尺比价）】以及【羽濑川/春澄触发「再买一个」连续扭蛋实时裁决】。
    """
    strategy = resolve_turn_strategy(strategy, state)
    raw_strategy = strategy
    if isinstance(strategy, dict) and "_focus_override" not in strategy:
        strategy = dict(strategy)
        strategy["_focus_override"] = get_active_focus(raw_strategy)
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = state.get("gold", 0)
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    round_num = state.get("round", 1)
    exp_r_raw = int(state.get("exp_round", 0) or 0)
    is_special_event_gasha = (
        int(state.get("round_type", 2) or 2) == 1
        and is_special_event_gasha_pool(state.get("gashapon_list"))
        and not bool(state.get("weekday_outing"))
        and not bool(state.get("weekend_map_open"))
    )
    is_weekday_outing = (
        int(state.get("round_type", 2) or 2) == 1
        and int(state.get("weekend_day", 0) or 0) == 0
        and (exp_r_raw <= 0 or (exp_r_raw % 7 not in (0, 6)))
        and not is_special_event_gasha
    )
    is_gasha_continue = bool(state.get("gasha_is_continue")) or int(state.get("gasha_select_cnt", 0) or 0) > 0
    gasha_pool_stale = bool(state.get("gasha_pool_stale", False)) and is_gasha_continue
    gasha_select_cnt = max(
        int(state.get("gasha_select_cnt", 0) or 0),
        1 if bool(state.get("gasha_is_continue")) else 0,
    )
    wk_day = 2 if (is_weekday_outing or is_special_event_gasha) else (state.get("weekend_day", 1) or 1)  # 1=周六(第1/2动), 2=周日(最后1动)

    sched_ctx = get_upcoming_schedule_context(state, strategy=strategy)
    arch = detect_lineup_archetype(state, strategy)
    arch_work_bonus = float(arch.get("work_ev_bonus", 0.0))
    arch_gasha_mult = float(arch.get("gasha_ev_mult", 1.0))
    arch_mg_mult = float(arch.get("minigame_ev_mult", 1.0))
    arch_shop_stat_buy = bool(arch.get("shop_stat_weekend_buy", False))
    week_no = sched_ctx["week_no"]
    next_week_trains = sched_ctx["next_week_trains"]
    lookahead_notes = sched_ctx["lookahead_notes"]
    is_bliz_ch7_w6 = is_blizzard_chapter(state) and int(state.get("chapter_cfg_id", 7) or 7) == 7 and week_no == 6
    # ch7 普通模式第6周末 (R41周六+R42周日) 后紧接 R43 终战与终店，保留两日规划而非 ch5 R48 单日毕业
    is_final_single_weekend = (
        (next_week_trains == 0)
        and (not is_weekday_outing)
        and (not is_special_event_gasha)
        and (not is_bliz_ch7_w6)
    )
    has_weekend_train = (
        (not is_weekday_outing)
        and (not is_special_event_gasha)
        and bool(state.get("weekend_train"))
        and len(state.get("weekend_train_cmds") or []) == 6
        and (wk_day == 1 or (wk_day == 2 and not is_final_single_weekend))
    )
    if is_gasha_continue and (state.get("gashapon_list") or gasha_pool_stale):
        day_base = f"扭蛋连抽·第{gasha_select_cnt + 1}颗"
        day_tag = f"第{week_no}周·{day_base}"
    elif is_special_event_gasha:
        day_base = "经理特惠扭蛋"
        day_tag = f"第{week_no}周·{day_base}"
    elif is_weekday_outing:
        day_base = "野上额外出行(可训/外出)" if weekday_train_scored else "野上额外出行"
        day_tag = f"第{week_no}周·{day_base}"
    elif is_bliz_ch7_w6:
        day_base = (
            ("周六(1/2·可加训)" if has_weekend_train else "周六(1/2)")
            if wk_day == 1
            else ("周日(2/2·可加训)" if has_weekend_train else "周日(2/2)")
        )
        day_tag = f"第6周(终战前)·{day_base}"
    elif is_final_single_weekend:
        day_base = "周六(加训/外出·仅1动)" if has_weekend_train else "周六(仅1动·无周日)"
        day_tag = f"第{week_no}周(末周)·{day_base}"
    else:
        if wk_day == 1:
            day_base = "周六(1/2·可加训)" if has_weekend_train else "周六(1/2)"
        else:
            day_base = "周日(2/2·可加训)" if has_weekend_train else "周日(2/2)"
        day_tag = f"第{week_no}周·{day_base}"
    cur_label = "特惠扭蛋" if is_special_event_gasha else ("额外出行" if is_weekday_outing else ("周六" if wk_day == 1 else "周日"))
    if is_final_single_weekend:
        gold_keep_unit_ev = 0.0
    elif arch.get("archetype", "training") == "training":
        gold_keep_unit_ev = 0.36 if week_no <= 4 else 0.30
    else:
        # 非训练流按当周中段留金参考窗口 [120, 220] 的真实边际金价标定（独立于当前 state["gold"]，严守 PROP-02 预算单调性）
        marg_ref = (
            calc_keep_gold_ev(220.0, state, strategy=strategy)
            - calc_keep_gold_ev(120.0, state, strategy=strategy)
        ) / 100.0
        gold_keep_unit_ev = round(min(0.60, max(0.24, marg_ref)), 3)
    scored_sat_trains = (
        score_training_turn(state, state["weekend_train_cmds"], raw_strategy)
        if has_weekend_train
        else []
    )

    ctx = {
        "ps": ps,
        "ps_cap": ps_cap,
        "gold": gold,
        "props": props,
        "prop_max": prop_max,
        "round_num": round_num,
        "wk_day": wk_day,
        "sched_ctx": sched_ctx,
        "arch": arch,
        "arch_work_bonus": arch_work_bonus,
        "arch_gasha_mult": arch_gasha_mult,
        "arch_mg_mult": arch_mg_mult,
        "arch_shop_stat_buy": arch_shop_stat_buy,
        "week_no": week_no,
        "next_week_trains": next_week_trains,
        "lookahead_notes": lookahead_notes,
        "is_final_single_weekend": is_final_single_weekend,
        "is_weekday_outing": is_weekday_outing,
        "is_special_event_gasha": is_special_event_gasha,
        "is_gasha_continue": is_gasha_continue,
        "gasha_pool_stale": gasha_pool_stale,
        "gasha_select_cnt": gasha_select_cnt,
        "weekday_train_scored": list(weekday_train_scored or []),
        "strategy": strategy,
        "has_weekend_train": has_weekend_train,
        "day_base": day_base,
        "day_tag": day_tag,
        "cur_label": cur_label,
        "gold_keep_unit_ev": gold_keep_unit_ev,
        "scored_sat_trains": scored_sat_trains,
    }
    shop_ctx = build_weekend_shop_optimizer(state, strategy, ctx)
    cand_ctx = build_weekend_action_candidates(state, strategy, ctx, shop_ctx)
    dp_res = solve_weekend_dp_routes(state, strategy, ctx, shop_ctx, cand_ctx)
    return format_weekend_summary_and_badges(state, ctx, shop_ctx, cand_ctx, dp_res)
