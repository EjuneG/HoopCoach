#!/usr/bin/env python3
"""
ev/gacha.py — 扭蛋与小游戏动态 EV、周日盲抽/盲小游戏、扭蛋连抽加成与若菜占卜刷新（DAG L5）。
"""

from __future__ import annotations

import re
from typing import Optional

import crowd_dict
from coach_catalogs import (
    FACILITY_STAT_TOPOLOGY,
    FIXED_STAT_BASE_W,
    GASHAPON_CFG_NOTES,
    MINIGAME_CFG_CATALOG,
    NON_CRIT_EQUIPMENT_IDS,
    STAT_NAMES,
    get_active_focus,
    get_char_rec_stats,
)
from edu_state_machine import get_ps_max, infer_exp_round, is_blizzard_chapter

from .constants import BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET
from .primitives import (
    calc_allowance_missing_ratio,
    calc_blizzard_master_teammate_insurance_ev,
    calc_early_flat_stat_scale,
    calc_gasha_ps_cap_bonus,
    calc_raw_cap_headroom,
    calc_real_stat_gain,
    calc_stat_gain_ev,
    calc_wish_accumulate_action_bonus,
    count_maxed_crit_cards,
    count_training_days_in_window,
    get_blizzard_blind_gasha_stat_mults,
    get_remaining_trains,
    get_teammate_stat_weight,
    has_doumeki_in_lineup,
    has_next_week_note_egg_window,
    has_nogami_in_lineup,
    infer_blizzard_gasha_tier_bucket,
    is_note_egg_cfg_id,
    is_note_egg_exhausted,
    iter_combinations,
    normalize_gashapon_cfg_id,
    resolve_blizzard_gasha_effective_entry,
    resolve_gasha_extra_ps_cap,
    resolve_gasha_upgrade_tier,
    trammel_comp_increment,
    translate_gasha_spec_to_override,
)
from .strategy import (
    build_lineup_talent_readers,
    calc_gacha_lineup_profile,
    calc_minigame_lineup_profile,
    fast_strategy_archetype,
    get_passive_sat_allowance,
)
from .facility import (
    calc_equip_trammel_option_ev,
    calc_shop_facility_book_p5_ev,
    eval_single_card_trammel_gain_ev,
    resolve_effective_focus_levels,
)
from .stamina import (
    calc_stamina_potential,
    calc_stamina_potential_delta,
    get_stamina_unit_ev,
    get_upcoming_schedule_context,
)
from .keep_gold import calc_keep_gold_ev


def calc_gasha_instant_gold(
    cid: int,
    state: dict,
    strategy: Optional[dict] = None,
    *,
    gasha_profile: Optional[dict] = None,
    visual_override: Optional[dict] = None,
) -> int:
    """
    计算扭蛋即时落袋金币（#10151 预支 300 金、#1082/#11082 增强笔记蛋附带金币等）：
    - 2026-12-11 实机铁证（12_10 日志 1082 增强笔记 +30 金实收 +60 金）+ Issue #27 实测（#10151 增幅后 300~1000 金）：
      非状态类即时金币扭蛋完整吃增强/超增强增幅与扭蛋队角色倍率（千圣/先斗/羽濑川/卧云/和歌/野上额外出行）；
    - 默认 training_flow 下普通 #10151 (upg_tier=0) 严格返回 300 金（0.000 零漂移）。
    """
    blz_bid, eff_vo, is_blz_unk = resolve_blizzard_gasha_effective_entry(cid, state, visual_override)
    if is_blz_unk:
        return 0
    eff_cid_g = blz_bid if blz_bid is not None else cid
    base_cid, upg_tier = resolve_gasha_upgrade_tier(eff_cid_g, eff_vo)
    visual_override = eff_vo
    arch_key, _, _ = fast_strategy_archetype(strategy)
    prof = (
        gasha_profile
        if isinstance(gasha_profile, dict)
        else (calc_gacha_lineup_profile(state, strategy) if arch_key == "gacha" else None)
    )
    if base_cid == 82 and upg_tier >= 1:
        # 增强款 1082 实机 +30 金；和歌占星超增强 11082 图鉴实锤 +100 金
        base_note_gold = 100 if upg_tier >= 2 else 30
        if arch_key == "gacha" and prof:
            return int(round(base_note_gold * min(2.6, float(prof.get("enh_stat_mult", 1.0)))))
        return base_note_gold

    # 和歌占星超增强（全 89 种图鉴实锤）额外当场立得金币：
    # #58 蓝额外零用钱 +80金 / #59 紫额外零用钱+ +120金 / #60 金额外零用钱++ +150金 / #96 金小游戏强化+ +100金
    if upg_tier >= 2 and base_cid in (58, 59, 60, 96):
        base_super_gold = {58: 80, 59: 120, 60: 150, 96: 100}[base_cid]
        if arch_key == "gacha" and prof:
            return int(round(base_super_gold * min(2.6, float(prof.get("enh_stat_mult", 1.0)))))
        return base_super_gold

    if base_cid == 10151:
        extra_ocr_g = 0
        if isinstance(visual_override, dict) and visual_override.get("extra_gold"):
            try:
                extra_ocr_g = max(0, min(600, int(visual_override["extra_gold"])))
            except Exception:
                extra_ocr_g = 0
        if extra_ocr_g > 0:
            raw_g = 300.0 + float(extra_ocr_g)
        elif upg_tier >= 2:
            raw_g = 400.0  # 和歌占星超增强实机+图鉴实锤：300 + 100（且取消打工减益）
        elif upg_tier == 1:
            raw_g = 375.0  # 300 * 1.25
        else:
            raw_g = 300.0

        if arch_key == "gacha" and prof:
            enh_m = float(prof.get("enh_stat_mult", 1.0))
            plain_mult = float(
                prof.get("waka_gold_rainbow_mult", prof.get("stat_mult", 1.0))
                if prof.get("has_waka_s2")
                else prof.get("stat_mult", 1.0)
            )
            plain_floor = (300.0 * plain_mult) if upg_tier >= 1 else 300.0
            super_target = max(400.0, raw_g) * enh_m
            if upg_tier >= 2:
                est_g = raw_g * enh_m
            elif upg_tier == 1:
                # 增强款升级至超增强（基础 400 金）的期望按凸组合计算，数学上严格保证 普通 <= 增强 <= 超增强
                base_enh_g = raw_g * enh_m
                p_to_super = 0.75 if prof.get("has_waka_s2") else (0.35 if prof.get("has_waka") else 0.0)
                est_g = (1.0 - p_to_super) * base_enh_g + p_to_super * max(base_enh_g, super_target)
            else:
                # #10151 原价 100 金属金蛋，2★ 和歌命定必升级走 waka_gold_rainbow_mult
                est_g = 300.0 * plain_mult
            return min(1000, max(300, int(round(max(est_g, plain_floor)))))
        if upg_tier >= 1:
            return min(650, max(300, int(round(raw_g))))
        return 300

    if isinstance(visual_override, dict):
        ov_ig = int(visual_override.get("instant_gold") or visual_override.get("extra_gold") or 0)
        if ov_ig > 0:
            return ov_ig
    g_meta = GASHAPON_CFG_NOTES.get(base_cid) or {}
    return int(g_meta.get("instant_gold", 0) or 0)


def eval_gacha_chain_addon(
    rem_gold: int,
    state: dict,
    strategy: Optional[dict],
    keep_gold_fn,
    gasha_profile: dict,
    gasha_disc: bool = False,
    note_egg_bought: Optional[bool] = None,
    *,
    is_sunday: bool = False,
    need_120_override: Optional[int] = None,
) -> tuple[float, float]:
    """
    扭蛋流羽濑川(1029)/春澄(1025)连抽增量期望估值 (exp_chain_gross_ev, exp_chain_cost)：
    - 严守 #82 笔记 120 金底仓：周六保留 120 金（5 折 60 金）确保周日刷出 #82 必买得起；
      周日（is_sunday=True）下周一固定 +70 金比赛（W3 海滩除外），仅保留 need_120_next 即可守住下周六 #82 底仓；
    - 雪原剧本下连抽盲抽基数按当前营舍真实 gasha_ppa 加权折算（低营舍不虚高、高营舍+雪灯祭自然放大），
      并在 W2 周末末班车（尤其 W2 周日 R14，且未拿满高档零钱补助）计入统计标定的叠加补助期权；
    - 逐颗按 chain_probs[k] 与真实边际金价判断净赚 > 0 才执行，返回期望毛收益与期望扣款（防双花）。
    """
    chain_probs = (gasha_profile or {}).get("chain_probs") or []
    if not chain_probs or rem_gold <= 0:
        return 0.0, 0.0
    arch_key, _, _ = fast_strategy_archetype(strategy)
    if arch_key != "gacha":
        return 0.0, 0.0

    exp_r = infer_exp_round(state)
    week_no = min(7, (max(1, exp_r) - 1) // 7 + 1)
    is_weekday_nogami = (
        (int(state.get("round_type", 2) or 2) == 1) or bool(state.get("weekday_outing", False))
    ) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
    has_nogami = has_nogami_in_lineup(state)
    is_bliz_ch = is_blizzard_chapter(state)
    end_wk_cut = 7 if is_bliz_ch else 6
    note_egg_done_eff = bool(note_egg_bought) or is_note_egg_exhausted(state)
    if need_120_override is not None:
        need_120_protect = 0 if (note_egg_done_eff or week_no >= end_wk_cut) else max(0, int(need_120_override))
    elif note_egg_done_eff or week_no >= end_wk_cut:
        need_120_protect = 0
    elif is_weekday_nogami:
        sat_for_120 = get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
        if is_bliz_ch or week_no <= 4:
            # 雪原 W1~W6（或老剧本 W1~W4）平日野上额外出行后进本周末（仍可能出 #82/30052），严守本周末 120 金底仓（仅扣周六被动补助）
            need_120_protect = max(0, int(round((60.0 if gasha_disc else 120.0) - sat_for_120)))
        else:
            # 老剧本 W5 周五(R33) 结束后本周末不出 #82，下一窗口为 W6 周五(R40)，中间含 W6 周一比赛 +70 金与 W5 周六补助
            need_120_protect = max(0, int(round(120.0 - 70.0 - sat_for_120)))
    elif is_sunday:
        if not has_next_week_note_egg_window(state, week_no, is_weekday_outing=False):
            need_120_protect = 0
        else:
            sat_for_120 = get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
            if is_bliz_ch:
                # 雪原 W3(温泉 R22)与 W5(暴风雪 R36)下周一均无 +70 比赛金；W4(R29)有 +70 比赛金
                if week_no in (3, 5):
                    passive_next = 0.0 if (has_nogami and week_no == 5) else sat_for_120
                elif has_nogami and week_no == 4:
                    passive_next = 70.0
                else:
                    passive_next = 70.0 + sat_for_120
            elif has_nogami and week_no >= 4:
                # 老剧本 W4/W5 周日结束进 W5/W6：仅靠周一比赛 +70 金抵扣周五 R33/R40 野上出行前的 120 金（周六补助周五尚未发）
                passive_next = 70.0
            else:
                passive_next = sat_for_120 if week_no == 3 else (70.0 + sat_for_120)
            need_120_protect = max(0, int(round(120.0 - passive_next)))
    else:
        if is_bliz_ch or week_no <= 4:
            # 雪原 W1~W6（含 W5/W6 周六）或老剧本 W1~W4 周六：保护明天周日的 #82/30052 底仓
            need_120_protect = 60 if gasha_disc else 120
        else:
            # 老剧本 W5 周六（仅含野上时未耗尽）：R35 周日周末不出 #82，仅需为 W6 周五(R40) 留足扣周一 +70 金后的 50 金
            need_120_protect = 50
    chain_budget = max(0, int(rem_gold) - need_120_protect)
    step_cost = max(30, int(round(float(gasha_profile.get("avg_blind_cost", 85.0)) * (0.5 if gasha_disc else 1.0))))
    if chain_budget < step_cost:
        return 0.0, 0.0

    # 连抽第 2~6 颗严格使用 chain_stat_mult（不含野上仅限首轮的 +0.25 增强），消除野上日连抽虚高
    stat_mult = float(gasha_profile.get("chain_stat_mult", gasha_profile.get("stat_mult", 1.0)))
    # 单颗连抽盲抽期望毛收益：按扭蛋池非笔记均态 66 EV × (1 + 0.85*(stat_mult-1)) 保守估价；
    # 雪原剧本按当前营舍真实 gasha_ppa 折算（老剧本 ch5 恒为 1.0 严格零漂移）
    eff_mult = 1.0 + (stat_mult - 1.0) * 0.85
    if is_bliz_ch:
        _g_ppa_c = get_blizzard_blind_gasha_stat_mults(state)
        _ppa_avg_c = 0.35 * _g_ppa_c[1] + 0.30 * _g_ppa_c[2] + 0.25 * _g_ppa_c[3] + 0.10 * _g_ppa_c[4]
        _blz_ppa_fac = 0.35 + 0.65 * (_ppa_avg_c / 1.30)
        blind_single_ev = round(66.0 * eff_mult * _blz_ppa_fac, 1)
    else:
        _blz_ppa_fac = 1.0
        blind_single_ev = round(66.0 * eff_mult, 1)

    # 雪原 W2 末班车零钱补助叠加期权（181 局全库铁证：#58~60 / 30046~48 仅在 W1~W2 刷新，W3 起移出奖池）：
    # 在 W2 周日 R14（最后一次刷新机会）或 W2 周六具备连抽引擎且尚未叠满高档补助时，每步连抽翻开新槽计入克制期权增量；
    # 低金（连抽预算不足 step_cost）、低体（由体力势能主控）或 W3+ 时严格为 0，防盲赌烂池。
    w2_allowance_step_ev = 0.0
    if is_bliz_ch and week_no == 2 and (not is_weekday_nogami):
        miss_r = calc_allowance_missing_ratio(state)
        if miss_r > 0.0:
            if is_sunday:
                # W2 周日末班车：剩余 W3~W6 共 4 期发钱，单张未持有中高档补助净赚 ~300~360 EV，
                # 结合单槽统计刷新率与末班车稀缺期权（错过后 W3~W7 永久归零），标定每步满缺口 +24 EV × miss_r
                w2_allowance_step_ev = round(28.0 * miss_r, 1)
            else:
                # W2 周六：明天周日仍有窗口，给克制折半期权
                w2_allowance_step_ev = round(8.0 * miss_r, 1)

    # 野上平日（is_weekday_nogami）零套利校正：
    # 若手头资金 <= 满弹药基准（羽濑川 360 金），这些金币留到本周末（周六/周日）同样能打满 1 次羽濑川连抽！
    # 因此野上平日提前花掉基准以内资金的真实净增量，仅在于『野上 1★/2★ 额外出行日专属倍率差 + 提前变现/解放 1 格周末打工』，
    # 而不能把普通周末本来也能拿到的连抽利润重复算成今天的净超额 EV（彻底消除 360 金烂池虚高碾压强训练的套利缺口）。
    gold_bench = int(gasha_profile.get("gold_benchmark", 360) or 360)
    normal_c_mult = float(gasha_profile.get("normal_chain_stat_mult", stat_mult))
    normal_blind_ev = 66.0 * (1.0 + (normal_c_mult - 1.0) * 0.85) * _blz_ppa_fac
    # 留到本周末连抽的折现机会成本（保留 0.78 折算：含周末 1 格进场机会与提前兑现收益）
    weekend_chain_floor_step = round(0.78 * normal_blind_ev, 1) if is_weekday_nogami else 0.0

    exp_gross_ev = 0.0
    exp_cost = 0.0
    cur_rem = int(rem_gold)
    avail = chain_budget
    for p_k in chain_probs:
        if p_k <= 0.0 or avail < step_cost:
            break
        if keep_gold_fn is not None:
            kg_diff = keep_gold_fn(cur_rem, note_egg_bought=note_egg_done_eff) - keep_gold_fn(
                cur_rem - step_cost, note_egg_bought=note_egg_done_eff
            )
        else:
            kg_diff = calc_keep_gold_ev(cur_rem, state, strategy=strategy) - calc_keep_gold_ev(
                cur_rem - step_cost, state, strategy=strategy
            )
        eff_step_ev = round(blind_single_ev + w2_allowance_step_ev, 1)
        if is_weekday_nogami and cur_rem <= gold_bench + 15 and weekend_chain_floor_step > kg_diff:
            # 基准线以内资金：将『本可在周末同样拿到的普通连抽折现底价』从今天毛收益中扣除至与 kg_diff 对齐，
            # 保证最终 net_ev = (eff_step_ev - kg_diff) 严格等于 (blind_single_ev - weekend_chain_floor_step)
            eff_step_ev = round(blind_single_ev - (weekend_chain_floor_step - kg_diff), 1)
        if eff_step_ev - kg_diff > 0.0:
            exp_gross_ev += p_k * eff_step_ev
            exp_cost += p_k * step_cost
            cur_rem -= step_cost
            avail -= step_cost
        else:
            break
    return round(exp_gross_ev, 1), round(exp_cost, 1)


def calc_gashapon_dynamic_ev(
    cid: int,
    price: int,
    mates: int,
    state: dict,
    strategy: Optional[dict] = None,
    visual_override: Optional[dict] = None,
) -> tuple[float, str, int]:
    """
    基于 EDU_MODEL 实时数据与历史日志结算实证，按每颗扭蛋的具体效果计算真实有效属性当量 (EV)：
    - 1 EV = 1 点有效属性当量
    - 1 点不溢出的有效精力 = 动态边际体力价值 get_stamina_unit_ev (1.18~1.55 EV/ps)
    - 1 名驻留队友 (👥×1) = +10 点随机单属性（受 >=1200 折半影响，前期约 +11 EV，后期高维折半约 +6~8.5 EV）
    - 移除旧版虚高的固定队友战力补贴 (mate_boost)，严格以主角六维有效属性 + 前中期复利雪球上限 (High-Roll) 计分：
      * 82 (直接计算一次笔记): T0真神彩蛋 (~200~260 EV)
      * 100 / 99 (熟练度暴涨+ / 暴涨) & 25/26/27: 区分 NON_CRIT_EQUIPMENT_IDS 并对齐彩圈期权模型
      * 40~57 / 1119~1124 (设施升级包): 接入 P5 设施复利模型 calc_shop_facility_book_p5_ev()
      * 30 / 29 (器材暴击++ / +) & 33 / 32 (训练增强++ / +): 按剩余训练回合数复利计分，末期自动衰减
      * 10151 (预支300金+打工-60) & 58/59/60 (周六补助): 前期周转可用，后期/决赛前因金币饱和大幅衰减
    """
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    round_num = state.get("round", 1)
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    trammel_map = state.get("supactor_trammel", {})
    note_stat = state.get("note_stat_sum", 0)
    note_cap = state.get("note_cap_sum", 0)

    orig_cid = cid
    is_blz = is_blizzard_chapter(state)
    blz_base_id, eff_vis_ovr, is_blz_unk = resolve_blizzard_gasha_effective_entry(orig_cid, state, visual_override)
    visual_override = eff_vis_ovr

    # 雪原未收录 30xxx 诚实保守安全网（严禁乘 PPA 放大或盲猜映射！）：
    # 全部 6 颗属性彩蛋 (30065..70)、笔记彩蛋 (30052) 与位置蛋 (30051) 均已实锤入库，
    # 未收录项多为功能/状态/耗体蛋，给不乘 PPA 的克制中性先验，防止周末大地图被假 177 EV 拉偏进商业街。
    if is_blz_unk:
        g_bucket_u, tier_ico_u, _ = infer_blizzard_gasha_tier_bucket(price, state)
        prior_u = float(BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET.get(g_bucket_u, 24.0))
        # 2026-12-29 玩家实机日志实锤：30301..30336 为雪原专属新蛋族（+12 增强 / +24 超增强），
        # 严守「不乘 PPA、标 is_unknown_cfg=True、绝不压过已知强蛋」安全网，但对 303xx 新蛋族与升阶档位
        # 给予克制分档先验，避免 120 金增强彩蛋被打成 -81 EV 拖垮整回合商业街评估。
        orig_cid_i = int(orig_cid or 0)
        unk_upg_pfx = ""
        if 30301 <= orig_cid_i <= 30336:
            prior_u = max(prior_u, float({1: 30.0, 2: 48.0, 3: 68.0, 4: 84.0}.get(g_bucket_u, prior_u)))
            if 30325 <= orig_cid_i <= 30336:
                prior_u = round(prior_u * 1.50, 1)
                unk_upg_pfx = "🌟超增强·"
            elif 30313 <= orig_cid_i <= 30324:
                prior_u = round(prior_u * 1.25, 1)
                unk_upg_pfx = "✨增强·"
        rem_tr_u = 0 if (int(state.get("chapter_cfg_id", 7) or 7) == 7 and infer_exp_round(state) >= 42) else get_remaining_trains(state)
        g_strat_u = strategy if isinstance(strategy, dict) and "weights" in strategy else {
            "weights": {"stat_base_value": {str(k): 1.0 for k in range(101, 107)}}
        }
        ev_dims_u = [
            calc_stat_gain_ev(k, prior_u, props, prop_max, g_strat_u, round_num=round_num, apply_1200_discount=True, rem_trains=rem_tr_u)[0]
            for k in range(101, 107)
        ]
        base_ev_u = sum(ev_dims_u) / 6.0
        open_dim_u = sum(1 for k in range(101, 107) if props.get(k, 200) < prop_max.get(k, 1600))
        mate_unit_u = round(10.0 * (open_dim_u / 6.0) + 1.0, 1)
        vis_unk_short = str((eff_vis_ovr or {}).get("short") or "").strip() if isinstance(eff_vis_ovr, dict) else ""
        unk_label_u = vis_unk_short or f"{unk_upg_pfx}{tier_ico_u}未收录#{orig_cid}"
        return round(base_ev_u + mates * mate_unit_u, 1), unk_label_u, 0

    # 未来未知章节（chapter_family == "other"，非 ch5/ch6/ch7）扭蛋降级：
    # 1) 优先查云端 overlay（"other" 桶）；2) 仍未收录时返回带 `未收录#{cid}` 的中性保守 EV（绝不伪装成老剧本 '🔵蓝蛋'）。
    if not is_blz and isinstance(state, dict) and state.get("chapter_cfg_id") not in (None, 5):
        try:
            other_fam = str(crowd_dict.chapter_family_from_state(state) or "").strip().lower()
        except Exception:
            other_fam = ""
        if other_fam == "other":
            orig_cid_i = int(orig_cid or 0)
            base_cid_o, _upg_o = resolve_gasha_upgrade_tier(orig_cid_i, visual_override)
            has_explicit_ovr = isinstance(visual_override, dict) and any(
                (
                    int(visual_override.get("gain", 0) or 0) > 0,
                    int(visual_override.get("ps_gain", 0) or 0) != 0,
                    int(visual_override.get("ps_cap_delta", 0) or 0) != 0,
                    int(visual_override.get("instant_gold", 0) or 0) > 0,
                    int(visual_override.get("extra_gold", 0) or 0) > 0,
                    int(visual_override.get("sure_success_days", 0) or 0) > 0,
                )
            )
            if base_cid_o not in GASHAPON_CFG_NOTES and not has_explicit_ovr:
                ov_hit_o = None
                try:
                    ov_trans = visual_override.get("trans_id_list") if isinstance(visual_override, dict) else None
                    ov_hit_o = crowd_dict.lookup_overlay_gasha_spec(
                        orig_cid_i, chapter_family="other", trans_id_list=ov_trans
                    )
                except Exception:
                    ov_hit_o = None

                resolved_o = False
                prov_short_o = ""
                if isinstance(ov_hit_o, tuple) and len(ov_hit_o) >= 2:
                    ov_base_o = int(ov_hit_o[0] or 0)
                    ov_tier_o = int(ov_hit_o[1] or 0)
                    if ov_base_o in GASHAPON_CFG_NOTES:
                        cid = ov_base_o
                        if ov_tier_o > 0:
                            merged_o = dict(visual_override or {})
                            if not merged_o.get("upgrade_tier"):
                                merged_o["upgrade_tier"] = ov_tier_o
                            visual_override = merged_o
                        resolved_o = True
                elif isinstance(ov_hit_o, dict):
                    if ov_hit_o.get("provisional"):
                        prov_short_o = str(ov_hit_o.get("short") or ov_hit_o.get("name") or "").strip()
                    else:
                        spec_ovr_o = translate_gasha_spec_to_override(ov_hit_o, orig_cid_i)
                        if "gain" in ov_hit_o and not spec_ovr_o.get("gain"):
                            spec_ovr_o["gain"] = int(ov_hit_o.get("gain") or 0)
                        if isinstance(visual_override, dict) and visual_override:
                            merged_o = dict(spec_ovr_o)
                            merged_o.update(visual_override)
                            spec_ovr_o = merged_o
                        visual_override = spec_ovr_o
                        resolved_o = True

                if not resolved_o:
                    g_bucket_o, tier_ico_o, _ = infer_blizzard_gasha_tier_bucket(price, state)
                    prior_o = float(BLIZZARD_UNKNOWN_GASHA_PRIOR_BY_BUCKET.get(g_bucket_o, 24.0))
                    rem_tr_o = get_remaining_trains(state)
                    g_strat_o = strategy if isinstance(strategy, dict) and "weights" in strategy else {
                        "weights": {"stat_base_value": {str(k): 1.0 for k in range(101, 107)}}
                    }
                    ev_dims_o = [
                        calc_stat_gain_ev(
                            k, prior_o, props, prop_max, g_strat_o, round_num=round_num, apply_1200_discount=True, rem_trains=rem_tr_o
                        )[0]
                        for k in range(101, 107)
                    ]
                    base_ev_o = sum(ev_dims_o) / 6.0
                    open_dim_o = sum(1 for k in range(101, 107) if props.get(k, 200) < prop_max.get(k, 1600))
                    mate_unit_o = round(10.0 * (open_dim_o / 6.0) + 1.0, 1)
                    vis_short_o = str((visual_override or {}).get("short") or "").strip() if isinstance(visual_override, dict) else ""
                    unk_label_o = vis_short_o or prov_short_o or f"{tier_ico_o}未收录#{orig_cid}"
                    return round(base_ev_o + mates * mate_unit_o, 1), unk_label_o, 0

    if is_blz and blz_base_id is not None:
        cid = blz_base_id

    base_cid, upg_tier = resolve_gasha_upgrade_tier(cid, visual_override)
    # 雪原剧本已识别扭蛋（含静态实锤 30xxx、同会话 OCR 学到的 30xxx、Data Pack gasha_specs、以及连抽 OCR 直接回填的老 ID < 20000）：
    # 全部走下方统一标准估值器保留完整惩罚/复利/设施逻辑，仅对主角属性直加增量施加雪原分档 gasha_ppa；
    # 队友附赠绝不乘 PPA，老剧本 ch5 下 apply_blz_ppa 恒为 False（严格 0.000 零漂移）。
    g_meta_for_bucket = GASHAPON_CFG_NOTES.get(base_cid)
    if isinstance(visual_override, dict) and visual_override:
        g_meta_for_bucket = dict(g_meta_for_bucket or {})
        if "ppa_bucket" in visual_override and visual_override["ppa_bucket"] is not None:
            g_meta_for_bucket["ppa_bucket"] = int(visual_override["ppa_bucket"])
        if "orig_price" in visual_override and int(visual_override["orig_price"] or 0) > 0:
            g_meta_for_bucket["orig_price"] = int(visual_override["orig_price"])
    apply_blz_ppa = bool(is_blz and not (20000 <= int(orig_cid or 0) < 30000))
    if apply_blz_ppa:
        g_bucket_blz, tier_ico_blz, _ = infer_blizzard_gasha_tier_bucket(
            price, state, base_cid=base_cid, g_meta=g_meta_for_bucket
        )
        g_ppa_blz = int((state.get("gasha_ppa") or {}).get(g_bucket_blz, 0) or 0) if g_bucket_blz > 0 else 0
        if g_bucket_blz == 0:
            apply_blz_ppa = False
    else:
        g_bucket_blz, tier_ico_blz, g_ppa_blz = 1, "🔵", 0

    arch_key_gd, _, _ = fast_strategy_archetype(strategy)
    # 2026-12-11 实机铁证（trans_id_list={112, 1112}）：增强款专注 (#1108~1112) 为「不需消耗所有精力」；
    # 2026-12-14 全 89 种和歌占星超增强图鉴实锤：
    # - 单项专注 (#108~112) 超增强：无需耗尽精力，且精力 +30（不乘 1.55 属性倍率）；
    # - 精力转换 (#1119~1124) 超增强：仍消耗所有精力（除非 OCR 明确读到免耗体），改为额外加对应属性 +40（常规增强 tier=1 保持既有行为）。
    is_no_drain_enh = bool(isinstance(visual_override, dict) and visual_override.get("no_drain_ps")) or (
        (upg_tier >= 1 and base_cid in (108, 109, 110, 111, 112))
        or (upg_tier == 1 and base_cid in (1119, 1120, 1121, 1122, 1123, 1124))
    )
    is_exact_gasha_spec = bool(isinstance(visual_override, dict) and visual_override.get("_gasha_spec_exact"))
    upg_stat_mult = 1.0 if (is_no_drain_enh or is_exact_gasha_spec) else (1.55 if upg_tier >= 2 else (1.25 if upg_tier == 1 else 1.0))
    upg_pfx = "🌟超增强·" if upg_tier >= 2 else ("✨增强·" if upg_tier == 1 else "")
    g_meta = GASHAPON_CFG_NOTES.get(base_cid)
    if isinstance(visual_override, dict) and visual_override:
        g_meta = dict(g_meta or {})
        if visual_override.get("short"):
            g_meta["short"] = str(visual_override["short"])
        if "stat" in visual_override:
            g_meta["stat"] = int(visual_override["stat"] or 0)
        if "gain" in visual_override:
            g_meta["gain"] = int(visual_override["gain"] or 0)
        if "stats" in visual_override and visual_override["stats"]:
            g_meta["stats"] = tuple(int(x) for x in visual_override["stats"])
        if "rec_two_stats" in visual_override:
            g_meta["rec_two_stats"] = bool(visual_override["rec_two_stats"])
        if "rec_one_stat" in visual_override:
            g_meta["rec_one_stat"] = bool(visual_override["rec_one_stat"])
        if "gain_min" in visual_override:
            g_meta["gain_min"] = int(visual_override["gain_min"] or 0)
        if "gain_max" in visual_override:
            g_meta["gain_max"] = int(visual_override["gain_max"] or 0)
        if "orig_price" in visual_override and int(visual_override["orig_price"] or 0) > 0:
            g_meta["orig_price"] = int(visual_override["orig_price"])
        if "ppa_bucket" in visual_override and visual_override["ppa_bucket"] is not None:
            g_meta["ppa_bucket"] = int(visual_override["ppa_bucket"])
        if "ps_gain" in visual_override:
            g_meta["ps_gain"] = int(visual_override["ps_gain"] or 0)
        if "ps_cap_delta" in visual_override:
            g_meta["ps_cap_delta"] = int(visual_override["ps_cap_delta"] or 0)
        if "extra_gold" in visual_override:
            g_meta["extra_gold"] = int(visual_override["extra_gold"] or 0)
        if "instant_gold" in visual_override:
            g_meta["instant_gold"] = int(visual_override["instant_gold"] or 0)
        if "train_ps_cost_pct" in visual_override:
            g_meta["train_ps_cost_pct"] = int(visual_override["train_ps_cost_pct"] or 0)
        if "train_ps_cost_turns" in visual_override:
            g_meta["train_ps_cost_turns"] = int(visual_override["train_ps_cost_turns"] or 0)
        if "sure_success_days" in visual_override:
            g_meta["sure_success_days"] = int(visual_override["sure_success_days"] or 0)
        if "gasha_high_tier_prob_pct" in visual_override:
            g_meta["gasha_high_tier_prob_pct"] = int(visual_override["gasha_high_tier_prob_pct"] or 0)
        if "gasha_price_add" in visual_override:
            g_meta["gasha_price_add"] = int(visual_override["gasha_price_add"] or 0)
        if "foc_idx" in visual_override:
            fi_v = int(visual_override["foc_idx"] or 0)
            if fi_v > 0:
                g_meta["foc_idx"] = fi_v
                g_meta["foc_up"] = int(visual_override.get("foc_up", 1) or 1)
            else:
                g_meta.pop("foc_idx", None)
                g_meta.pop("foc_up", None)
        if visual_override.get("no_drain_ps") or visual_override.get("drain_all_ps") is False:
            g_meta["drain_all_ps"] = False
            g_meta["ps_gain"] = 0
        elif visual_override.get("drain_all_ps"):
            g_meta["drain_all_ps"] = True
            g_meta["ps_gain"] = -max(0, int(ps))
    raw_short = (g_meta.get("short") if isinstance(g_meta, dict) else None) or (
        f"🌈未知彩蛋#{cid}" if price >= 115 else ("✨金蛋" if price >= 95 else ("🟣紫蛋" if price >= 75 else "🔵蓝蛋"))
    )
    if is_no_drain_enh and "免耗体" not in raw_short:
        raw_short = raw_short.replace("⚠️耗光体·", "🔵免耗体·").replace("⚠️", "🔵免耗体·")
        raw_short = re.sub(r"\(扣\d+体\)", "", raw_short)
    short_tag = f"{upg_pfx}{raw_short}" if (upg_pfx and g_meta) else raw_short
    if is_no_drain_enh:
        if upg_tier >= 2 and base_cid in (108, 109, 110, 111, 112):
            ps_gain = int((visual_override or {}).get("extra_ps_heal") or 30)
            if "+30体" not in short_tag and f"+{ps_gain}体" not in short_tag:
                short_tag = f"{short_tag}(+{ps_gain}体)"
        else:
            ps_gain = 0
    elif g_meta and g_meta.get("drain_all_ps"):
        ps_gain = -max(0, int(ps))
    else:
        ps_gain = g_meta.get("ps_gain", 0) if g_meta else 0
    if upg_tier >= 1 and ps_gain > 0 and not is_exact_gasha_spec and base_cid not in (22, 23, 24, 107, 108, 109, 110, 111, 112):
        ps_gain = int(round(ps_gain * (1.35 if upg_tier >= 2 else 1.20)))
    exp_r = infer_exp_round(state)
    is_weekday_nonfri = (int(state.get("round_type", 2) or 2) == 1) and (exp_r > 0 and exp_r % 7 not in (0, 5, 6))
    vps_is_weekend = not is_weekday_nonfri
    # 毕业末周选外出扭蛋将消耗唯一 1 动，后续训练严格为 0（ch5/ch6 R48，雪原普通 ch7 R42）
    if is_blz and int(state.get("chapter_cfg_id", 7) or 7) == 7 and exp_r >= 42:
        rem_turns = 0
    else:
        rem_turns = 0 if exp_r >= 48 else get_remaining_trains(state)
    rem_ratio = max(0.15, min(1.0, rem_turns / 24.0))
    ps_unit = get_stamina_unit_ev(state, ps_override=ps, strategy=strategy)
    week_no = min(7, (exp_r - 1) // 7 + 1)
    wk_day = state.get("weekend_day", 1) or 1
    w_strat = (strategy or {}).get("weights") or {}
    strat_stat_raw = w_strat.get("stat_base_value") or {}
    stat_base_w = {
        k: float(strat_stat_raw.get(str(k), FIXED_STAT_BASE_W.get(k, 1.0)))
        for k in range(101, 107)
    }
    g_strat = strategy if isinstance(strategy, dict) and "weights" in strategy else {
        "weights": {"stat_base_value": {str(k): v for k, v in stat_base_w.items()}}
    }
    mate_w = get_teammate_stat_weight(state, strategy)
    cid = base_cid

    def _eval_one_rec_stat_bonus(bonus_v: float) -> float:
        """计算「一项推荐属性 +bonus_v」的期望 EV（按角色推荐维度均分求期望，防过估触顶维度）。"""
        if bonus_v <= 0.0:
            return 0.0
        rec_dims = tuple(sorted(get_char_rec_stats(state)))
        dims = rec_dims if rec_dims else (101, 102, 103, 104, 105, 106)
        tot_e = 0.0
        for dk in dims:
            ev_dk, _ = calc_stat_gain_ev(
                dk, bonus_v, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
            )
            tot_e += ev_dk
        return tot_e / float(len(dims))

    def _eval_all_equip_trammel_bonus(t_add: int) -> float:
        """计算「全部器材熟练度 +t_add」的精确期望 EV（供超增强 #29/#30 附带全器材熟练度复用）。"""
        if t_add <= 0 or rem_turns <= 0:
            return 0.0
        raw_tm = trammel_map or state.get("supactor_card_trammel") or {}
        c2cfg = state.get("supactor_card_to_cfg", {})
        if raw_tm:
            maxed_c = float(count_maxed_crit_cards(raw_tm, c2cfg))
            unmaxed_c = []
            for k_i, cur_t_i in raw_tm.items():
                cfg_i = c2cfg.get(k_i, k_i)
                cur_vi = min(100, max(0, int(cur_t_i)))
                if cur_vi < 100:
                    unmaxed_c.append((cfg_i, cur_vi, min(t_add, 100 - cur_vi)))
            if not unmaxed_c:
                return 0.0
            unmaxed_c.sort(key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]))
            ev_s = 0.0
            m_e = maxed_c
            for cfg_i, cur_vi, eff_gi in unmaxed_c:
                ev_i, _ = eval_single_card_trammel_gain_ev(
                    cfg_i, cur_vi, eff_gi, rem_turns, state, w_strat,
                    already_maxed_crit_cnt=m_e,
                    whistle_70_ev=10.0, whistle_100_ev=12.0,
                    strategy=g_strat,
                )
                ev_s += ev_i
                m_e += trammel_comp_increment(cfg_i, cur_vi, eff_gi)
            return ev_s
        m_e = 0.0
        ev_s = 0.0
        for _ in range(4):
            ev_s += calc_equip_trammel_option_ev(
                45, t_add, rem_turns, w_strat, already_maxed_crit_cnt=m_e, fractional_step=True
            )["ev"]
            m_e += 0.50
        return ev_s

    # 视觉 OCR 专属兜底：必定成功扭蛋（挂载 state_id=205，原版 4 天训练必定成功；和歌超增强额外训练主属性 +3）
    if (isinstance(visual_override, dict) and visual_override.get("sure_success_days")) or cid == 205:
        ss_days = max(1, min(5, int((visual_override or {}).get("sure_success_days") or 4)))
        if rem_turns <= 0 or week_no >= 7 or ps >= 75:
            base_ev = round(3.0 + 2.0 * mate_w, 1)
        elif ps >= 58:
            base_ev = round(min(14.0, ss_days * 4.5) + 2.0 * mate_w, 1)
        else:
            base_ev = round(min(28.0, ss_days * 9.0) + 2.0 * mate_w, 1)
        if upg_tier >= 2 and rem_turns > 0 and week_no < 7:
            if arch_key_gd == "gacha":
                ss_main_mult = 0.55 if is_blz else 0.85
            elif arch_key_gd == "store":
                ss_main_mult = 0.75 if is_blz else 1.25
            elif arch_key_gd == "minigame":
                ss_main_mult = 0.90 if is_blz else 1.35
            else:
                ss_main_mult = 2.85
            base_ev = round(base_ev + min(ss_days, rem_turns) * 3.0 * ss_main_mult, 1)
            short_tag = f"{short_tag}(+3主属)"
    elif cid in (100, 99):
        # 熟练度暴涨+ (100: 随机2件未满器材直满100) / 熟练度暴涨 (99: 随机1件未满器材直满100)：
        # 2026-12-01 实机日志核验：不挂载任何全训主属性+2状态！
        # 2026-12-11 Issue #27 实测补充：增强版额外多拉满 1 件（99->2件、100->3件，超增强再+1），
        # 对任意 n_picks <= len(unmaxed_cards) 按 C(k, n_picks) 无放回精确遍历竞争递减。
        base_picks = 2 if cid == 100 else 1
        upg_extra_picks = 2 if upg_tier >= 2 else (1 if upg_tier == 1 else 0)
        want_picks = base_picks + upg_extra_picks
        raw_map = trammel_map or state.get("supactor_card_trammel") or {}
        card_to_cfg = state.get("supactor_card_to_cfg", {})
        if raw_map:
            maxed_crit_cnt = float(count_maxed_crit_cards(raw_map, card_to_cfg))
            unmaxed_cards = []
            for k_id, cur_t in raw_map.items():
                cfg_k = card_to_cfg.get(k_id, k_id)
                cur_v = min(100, max(0, int(cur_t)))
                if cur_v < 98:
                    unmaxed_cards.append((cfg_k, cur_v, 100 - cur_v))
            if not unmaxed_cards:
                short_tag = f"{short_tag}(⚠️已全满)"
                base_ev = round(3.0 * mate_w, 1)
            else:
                n_picks = min(want_picks, len(unmaxed_cards))
                if n_picks == 1:
                    evs_1 = [
                        eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=14.0,
                            strategy=g_strat,
                        )[0]
                        for cfg_k, cur_v, eff_g in unmaxed_cards
                    ]
                    base_ev = round(sum(evs_1) / len(evs_1) + 3.0 * mate_w, 1)
                elif n_picks == 2:
                    pair_evs = []
                    k_un = len(unmaxed_cards)
                    for i_c in range(k_un):
                        for j_c in range(i_c + 1, k_un):
                            c1, v1, g1 = unmaxed_cards[i_c]
                            c2, v2, g2 = unmaxed_cards[j_c]
                            inc1 = trammel_comp_increment(c1, v1, g1)
                            inc2 = trammel_comp_increment(c2, v2, g2)
                            e1_a = eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            e2_b = eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc1,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            e2_a = eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            e1_b = eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc2,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            pair_evs.append(0.5 * (e1_a + e2_b + e2_a + e1_b))
                    base_ev = round(sum(pair_evs) / len(pair_evs) + 3.0 * mate_w, 1)
                else:
                    # n_picks >= 3（增强/超增强拉满 3~4 件）：精确遍历 C(k, n_picks) 组合，组合内按暴击优先+熟练降序递增竞争
                    comb_evs = []
                    for comb in iter_combinations(unmaxed_cards, n_picks):
                        ordered_c = sorted(
                            comb,
                            key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]),
                        )
                        m_eff_c = maxed_crit_cnt
                        c_sum = 0.0
                        for ck, cv, cg in ordered_c:
                            c_sum += eval_single_card_trammel_gain_ev(
                                ck, cv, cg, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=m_eff_c,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                                strategy=g_strat,
                            )[0]
                            m_eff_c += trammel_comp_increment(ck, cv, cg)
                        comb_evs.append(c_sum)
                    base_ev = round(sum(comb_evs) / len(comb_evs) + 3.0 * mate_w, 1)
                if upg_extra_picks > 0:
                    short_tag = f"{short_tag}(拉满{n_picks}件)"
        else:
            # 无实时字典时按期权近似（按 want_picks 递增竞争计数）
            m_cur_99 = 0.0
            ev_acc_99 = 0.0
            for _ in range(min(5, want_picks)):
                ev_acc_99 += calc_equip_trammel_option_ev(
                    40, 60, rem_turns, w_strat, already_maxed_crit_cnt=m_cur_99, fractional_step=True
                )["ev"]
                m_cur_99 += 0.85
            base_ev = round(ev_acc_99 * 0.85 + 3.0 * mate_w, 1)
        if is_blz and arch_key_gd in ("gacha", "store", "minigame"):
            # 雪原非训练流平训少追多张彩爆、薪火之灯靠平日跟走自然满熟，熟练度蛋按流派折算防挤占核心预算
            tr_egg_scale = 0.48 if arch_key_gd == "gacha" else (0.58 if arch_key_gd == "store" else 0.65)
            base_ev = round(max(0.0, base_ev - 3.0 * mate_w) * tr_egg_scale + 3.0 * mate_w, 1)
    elif cid in (25, 26, 27):
        # 器材熟练度 (25,60金,随机1件+30) / 器材熟练度+ (26,80金,随机2件+30) / 器材熟练度++ (27,100金,全队+30)：
        # 2026-12-11 Issue #27 实测补充：随机款增强后目标数 +1（25->2件、26->3件，超增强再+1），全队款增强后增幅提升 (+45/+60)；
        # 逐卡区分 NON_CRIT_EQUIPMENT_IDS 并与 calc_equip_trammel_option_ev 对齐，多卡并发精确计入竞争递减！
        base_t_gain = int(g_meta.get("trammel_gain", g_meta.get("trammel_all", 30)))
        base_rand_n = int(g_meta.get("trammel_rand_n", 0))
        upg_extra_t = 2 if upg_tier >= 2 else (1 if upg_tier == 1 else 0)
        if base_rand_n > 0:
            t_gain = base_t_gain
            rand_n = base_rand_n + upg_extra_t
        else:
            # #27 全器材 +30：常规增强 +45 (+15)，和歌占星超增强图鉴实锤 +50 (+20)
            t_gain = base_t_gain + (20 if upg_tier >= 2 else (15 if upg_tier == 1 else 0))
            rand_n = 0
        raw_map = trammel_map or state.get("supactor_card_trammel") or {}
        card_to_cfg = state.get("supactor_card_to_cfg", {})
        if raw_map:
            maxed_crit_cnt = float(count_maxed_crit_cards(raw_map, card_to_cfg))
            unmaxed_cards = []
            eff_total = 0
            maxed_new = 0
            whistle_tag = ""
            for k_id, cur_t in raw_map.items():
                cfg_k = card_to_cfg.get(k_id, k_id)
                cur_v = min(100, max(0, int(cur_t)))
                if cur_v >= 100:
                    continue
                eff_g = min(t_gain, 100 - cur_v)
                eff_total += eff_g
                new_v = cur_v + eff_g
                if new_v >= 100 and int(cfg_k) not in NON_CRIT_EQUIPMENT_IDS:
                    maxed_new += 1
                unmaxed_cards.append((cfg_k, cur_v, eff_g))

            if eff_total <= 0 or not unmaxed_cards:
                short_tag = f"{short_tag}(⚠️已全满)"
                base_ev = round(4.0 * mate_w, 1)
            elif rand_n > 0:
                n_eff = min(rand_n, len(unmaxed_cards))
                exp_eff_g = eff_total * (n_eff / len(unmaxed_cards))
                # 检查哨子是否在未满卡池中以生成标签
                for cfg_k, cur_v, eff_g in unmaxed_cards:
                    if int(cfg_k) == 11004:
                        _, wt = eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=12.0,
                            strategy=g_strat,
                        )
                        if wt:
                            whistle_tag = wt
                if n_eff == 1:
                    evs_r1 = [
                        eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=12.0,
                            strategy=g_strat,
                        )[0]
                        for cfg_k, cur_v, eff_g in unmaxed_cards
                    ]
                    ev_rand = sum(evs_r1) / len(evs_r1)
                elif n_eff == 2:
                    pair_evs = []
                    k_un = len(unmaxed_cards)
                    for i_c in range(k_un):
                        for j_c in range(i_c + 1, k_un):
                            c1, v1, g1 = unmaxed_cards[i_c]
                            c2, v2, g2 = unmaxed_cards[j_c]
                            inc1 = trammel_comp_increment(c1, v1, g1)
                            inc2 = trammel_comp_increment(c2, v2, g2)
                            e1_a = eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            e2_b = eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc1,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            e2_a = eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            e1_b = eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc2,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            pair_evs.append(0.5 * (e1_a + e2_b + e2_a + e1_b))
                    ev_rand = sum(pair_evs) / len(pair_evs)
                else:
                    comb_evs_r = []
                    for comb in iter_combinations(unmaxed_cards, n_eff):
                        ordered_r = sorted(
                            comb,
                            key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]),
                        )
                        m_eff_r = maxed_crit_cnt
                        c_sum_r = 0.0
                        for ck, cv, cg in ordered_r:
                            c_sum_r += eval_single_card_trammel_gain_ev(
                                ck, cv, cg, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=m_eff_r,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                                strategy=g_strat,
                            )[0]
                            m_eff_r += trammel_comp_increment(ck, cv, cg)
                        comb_evs_r.append(c_sum_r)
                    ev_rand = sum(comb_evs_r) / len(comb_evs_r)
                base_ev = round(ev_rand + 3.0 * mate_w, 1)
                w_sfx = f"·{whistle_tag}?" if whistle_tag else ""
                short_tag = f"{short_tag}(期望+{exp_eff_g:.0f}熟{w_sfx})"
            else:
                # #27 全队 +30 (增强 +45/+60)：按当前熟练度降序推进，同步递增多满彩竞争计数 m_eff
                ordered = sorted(
                    unmaxed_cards,
                    key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]),
                )
                ev_sum = 0.0
                m_eff = maxed_crit_cnt
                for cfg_k, cur_v, eff_g in ordered:
                    ev_k, w_tag_k = eval_single_card_trammel_gain_ev(
                        cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                        already_maxed_crit_cnt=m_eff,
                        whistle_70_ev=10.0, whistle_100_ev=12.0,
                        strategy=g_strat,
                    )
                    ev_sum += ev_k
                    if w_tag_k:
                        whistle_tag = w_tag_k
                    m_eff += trammel_comp_increment(cfg_k, cur_v, eff_g)
                base_ev = round(ev_sum + 3.0 * mate_w, 1)
                w_sfx = f"·{whistle_tag}" if whistle_tag else (f"·满{maxed_new}张" if maxed_new > 0 else "")
                short_tag = f"{short_tag}(实+{eff_total}熟{w_sfx})"
        else:
            if rand_n > 0:
                m_cur = 0.0
                ev_acc = 0.0
                for _ in range(min(5, rand_n)):
                    ev_acc += calc_equip_trammel_option_ev(45, t_gain, rem_turns, w_strat, already_maxed_crit_cnt=m_cur, fractional_step=True)["ev"]
                    m_cur += 0.50
                base_ev = round(ev_acc * 0.85 + 3.0 * mate_w, 1)
            else:
                m_cur = 0.0
                ev_acc = 0.0
                for _ in range(4):
                    ev_acc += calc_equip_trammel_option_ev(45, t_gain, rem_turns, w_strat, already_maxed_crit_cnt=m_cur, fractional_step=True)["ev"]
                    m_cur += 0.50
                base_ev = round(ev_acc + 3.0 * mate_w, 1)
        if is_blz and arch_key_gd in ("gacha", "store", "minigame"):
            # 雪原非训练流平训极少吃多张可暴击器材彩爆、薪火之灯靠跟灯自然满熟，按流派压低 #25~27 熟练度蛋
            tr_egg_scale_25 = 0.48 if arch_key_gd == "gacha" else (0.58 if arch_key_gd == "store" else 0.65)
            base_ev = round(max(0.0, base_ev - 3.0 * mate_w) * tr_egg_scale_25 + 3.0 * mate_w, 1)
    elif cid == 82:
        # 120金T0真神彩蛋：直接计算一次笔记（7局实测均值 +175~300属性 / +161~240上限，上限神局核心胜负手）
        # 增强版 1082 额外 +30 零用钱（超增强 11082 估 +50 零用钱），金币增量在外层 instant_gold 中严格转移不双计
        high_roll_note_bonus = 18.0 if rem_turns >= 12 else (10.0 if rem_turns >= 5 else 4.0)
        if note_stat > 0 or note_cap > 0:
            base_ev = max(195.0, note_stat * 1.15 + note_cap * 0.22) + high_roll_note_bonus
        else:
            base_ev = 215.0 + high_roll_note_bonus
        if is_blz:
            # 雪原新剧本下笔记额外兼顾「雪原的历练/踏雪游龙」与防后期高 gPPA 爆发顶穿上限，扭蛋流单局绝版稳坐 T0 顶档（确保 W1 蓄水期亦绝对压过重打工）
            if arch_key_gd == "gacha":
                base_ev += 135.0 if (note_stat <= 0 and note_cap <= 0) else 105.0
            else:
                base_ev += 25.0
        if upg_tier == 1:
            short_tag = f"{short_tag}(+30金)"
        elif upg_tier >= 2:
            short_tag = f"{short_tag}(+100金)"
    elif cid == 76:
        # 120金功能型彩蛋：随机获得1个新的球员位置 + 队友属性提升（原版主控0属性）
        # 和歌占星超增强图鉴实锤：获得金色位置 + 一项推荐属性 +40
        if upg_tier >= 2:
            rec_ev_76 = _eval_one_rec_stat_bonus(40.0)
            base_ev = round(rec_ev_76 + 8.0 + 10.0 * mate_w, 1)
            short_tag = f"{upg_pfx}🔄金位+推荐40"
        else:
            base_ev = round(2.0 + 10.0 * mate_w, 1)
    elif cid in (20003, 20002):
        base_ev = 165.0 if cid == 20003 else 142.0
    elif cid in (20001, 20013, 20022):
        base_ev = 92.0
    elif cid == 107:
        # 100金破限满体蛋：体力上限+10 且 当场回满体力（按 ps_cap + 10 算真实回满量！）
        # 2026-12-03 114 局实盘 + 精确 Bellman DP & 6000 局实战 MC 校准：
        # 失败率与望月 55~59 体线均按绝对精力判定，上限+10 的真实复利随剩余充放周期非线性衰减（W6仅剩2训严格归0），
        # 且阵容含望月/克拉丽丝(×1.18)或百目鬼(×1.15，周六加训压缩休息位)时安全缓冲价值显著放大。
        extra_cap_107 = resolve_gasha_extra_ps_cap(107, upg_tier, visual_override)
        eff_cap_107 = ps_cap + extra_cap_107
        eff_ps = max(0, eff_cap_107 - ps)
        ps_gain = eff_ps
        cap_10_bonus = calc_gasha_ps_cap_bonus(extra_cap_107, state, week_no, rem_turns)
        v_after_107 = calc_stamina_potential(eff_cap_107, state, cap_override=eff_cap_107, is_weekend=vps_is_weekend, strategy=strategy)
        v_before_107 = calc_stamina_potential(ps, state, is_weekend=vps_is_weekend, strategy=strategy)
        base_ev = round(v_after_107 - v_before_107, 2) + cap_10_bonus
    elif cid in (22, 23, 24):
        # 2026-12-06 20/20 实机样本零误差纠偏：22/23/24 为【当场立刻回 40/60/90 体】+【挂 state:306/307/308 (round_num=5) 持续 5 天每日结束回 10/20/30 体】
        # 2026-12-11 实机日志 + 截图实锤：增强款 1024 为【额外获取 +20 精力上限】+ 原档立回 90 体 / 日回 30 体（不放大回体量，改为抬高精力上限）！
        # 1) 当场立回 instant_ps：与外层周末 DP 状态转移 ps -> min(eff_cap, ps + ps_gain) 完全同源，走 calc_stamina_potential 差分；
        # 2) 周日当晚第 1 跳 (5200012/13/14)：周日买当晚立刻落袋进周一前 (权 1.0)，周六买延至周日当晚 (权 0.75 防重叠)，超上限自动归零；
        # 3) 下周 4 个平日训后每日结束回 +daily_ps：因训后已扣 20~35 体，+10 体几乎零溢出，按档位与下周固定/哨子大回体事件精确折算；
        # 4) 若为增强款/超增强款 (extra_ps_cap > 0)，同步计入永久精力上限抬高的周期复利 _calc_gasha_ps_cap_bonus()。
        instant_ps = int(g_meta.get("ps_gain", 60)) if g_meta else (40 if cid == 22 else (60 if cid == 23 else 90))
        daily_ps = int(g_meta.get("daily_ps", 20)) if g_meta else (10 if cid == 22 else (20 if cid == 23 else 30))
        # 和歌占星超增强图鉴实锤：#22 立即再回+40(共80)；#23 立即再回+30(共90)&日回+5(共25)；#24 精力上限+40
        if upg_tier >= 2:
            if cid == 22:
                instant_ps += 40
            elif cid == 23:
                instant_ps += 30
                daily_ps += 5
        extra_ps_cap = resolve_gasha_extra_ps_cap(cid, upg_tier, visual_override)
        eff_cap = ps_cap + extra_ps_cap
        if isinstance(visual_override, dict) and visual_override.get("full_ps_heal"):
            instant_ps = max(instant_ps, max(0, eff_cap - ps))
        ps_gain = instant_ps
        sched_c = get_upcoming_schedule_context(state, strategy=strategy)
        ps_after_inst = min(eff_cap, ps + instant_ps)
        if extra_ps_cap > 0:
            v_after_inst = calc_stamina_potential(ps_after_inst, state, cap_override=eff_cap, is_weekend=vps_is_weekend, strategy=strategy)
            v_before_inst = calc_stamina_potential(ps, state, is_weekend=vps_is_weekend, strategy=strategy)
            inst_ev = v_after_inst - v_before_inst
        else:
            inst_ev = calc_stamina_potential_delta(ps, ps_after_inst, state, is_weekend=vps_is_weekend, strategy=strategy)
        is_sun_now = (wk_day >= 2) or (exp_r > 0 and exp_r % 7 == 0)
        ps_after_n1 = min(eff_cap, ps_after_inst + daily_ps)
        night1_ev = calc_stamina_potential_delta(
            ps_after_inst,
            ps_after_n1,
            state,
            cap_override=(eff_cap if extra_ps_cap > 0 else None),
            is_weekend=vps_is_weekend,
            strategy=strategy,
        ) * (1.0 if is_sun_now else 0.75)
        future_days = min(4, max(0, rem_turns))
        if is_blz and arch_key_gd == "gacha" and rem_turns > 0 and week_no <= 5:
            # 雪原扭蛋流续航校准（老剧本 ch5 严守零漂移）：
            # 1) 持续 5 天日回 +30/+20 体可令平日少点 1~2 次休息、持续跟小灯拿定向建材并支持周末重打工(-25体)零损回满；
            # 2) 雪原 W5 进 W6 雪灯祭无老剧本 R36 +40 体许愿且商店缺常规药，严禁套用老剧本 W5 ×0.58 折算。
            overlap_discount = 0.86 if daily_ps <= 10 else (0.82 if daily_ps <= 20 else 0.80)
            if week_no == 1:
                overlap_discount *= 0.88
            if ps_after_n1 >= eff_cap - 10:
                overlap_discount *= 0.92
            future_unit = 1.10 if week_no == 3 else (1.02 if week_no in (4, 5) else (0.95 if week_no == 2 else 0.90))
            future_ev = future_days * daily_ps * overlap_discount * future_unit
            # 90 精力 (#24, 日回+30) 可完整抵消周末重打工(-25体)与全周跟灯高耗体连训，补齐跟灯省休 + 无损重打工红利
            blz_gacha_sustain = 42.0 if daily_ps >= 30 else (20.0 if daily_ps >= 20 else 6.0)
            if week_no == 5:
                blz_gacha_sustain *= 0.75
            future_ev += blz_gacha_sustain
        else:
            overlap_discount = 0.82 if daily_ps <= 10 else (0.72 if daily_ps <= 20 else 0.62)
            if sched_c.get("queued_id71"):
                overlap_discount *= 0.40
            elif ((not is_blz) and week_no == 5) or sched_c.get("queued_id70"):
                overlap_discount *= 0.58
            elif week_no == 1 or week_no >= 6:
                overlap_discount *= 0.65
            if ps_after_n1 >= eff_cap - 10:
                overlap_discount *= 0.85
            future_unit = 0.0 if (rem_turns <= 0 or week_no >= 7) else (
                1.10 if week_no == 3 else (1.00 if (week_no == 4 or (is_blz and week_no == 5)) else (0.90 if week_no == 2 else (0.80 if week_no in (1, 5) else 0.55)))
            )
            future_ev = future_days * daily_ps * overlap_discount * future_unit
        cap_bonus_regen = calc_gasha_ps_cap_bonus(extra_ps_cap, state, week_no, rem_turns)
        if extra_ps_cap > 0:
            short_tag = f"{short_tag}(+{extra_ps_cap}上限)"
        base_ev = round(inst_ev + night1_ev + future_ev + cap_bonus_regen + 3.0 * mate_w, 1)
    elif cid == 10151:
        # 100金超前预支300金（增幅/扭蛋队倍率后实测可达 300~1000 金，由 calc_gasha_instant_gold 写入金币状态转移并经 keep_gold_ev 差分精确体现）
        # + 器材指导书+(state:302) + 永久打工金币-60(state:447)：
        # base_ev 仅计非金币净效应；扭蛋流下获大额预支后几乎不再依赖打工，work_pen 随真实入账金币动态衰减；
        # 龙宫寺攒钱心愿期（status==1 且未过死线）若买完仍存在达标缺口，按死线前跨周剩余打工期望次数同步加权 -60 金折损；
        # 默认 training_flow 无心愿局下普通 10151 (est_g==300) 与旧版 100% 保持 0.000 零漂移。
        est_g_10151 = calc_gasha_instant_gold(orig_cid, state, strategy, visual_override=visual_override)
        # 和歌占星超增强实机+图鉴实锤：取消打工减益（不挂 state:447）+ 基础额外获得 100 零用钱（300+100）
        no_work_pen_151 = (upg_tier >= 2) or bool(isinstance(visual_override, dict) and visual_override.get("no_work_penalty"))
        if rem_turns <= 0 or week_no >= 7:
            base_ev = 0.0
        else:
            guide_ev = 22.0 if week_no <= 2 else (18.0 if week_no == 3 else (14.0 if week_no == 4 else (9.0 if week_no == 5 else 4.0)))
            work_pen = 47.0 if week_no <= 2 else (36.0 if week_no == 3 else (29.0 if week_no == 4 else (17.0 if week_no == 5 else 7.0)))
            if no_work_pen_151 or (447 in (state.get("active_states") or set())):
                # 超增强取消打工减益，或身上已挂 state:447 时不扣打工惩罚（含龙宫寺心愿期一并豁免）
                work_pen = 0.0
                if arch_key_gd == "gacha":
                    guide_ev *= 0.55
            else:
                if arch_key_gd == "gacha":
                    guide_ev *= 0.55
                    work_pen *= max(0.20, 1.0 - max(0.0, float(est_g_10151 - 300)) / 500.0)
                elif est_g_10151 > 300:
                    work_pen *= max(0.35, 1.0 - max(0.0, float(est_g_10151 - 300)) / 600.0)

                gold_task_151 = state.get("active_gold_task")
                deadline_r_151 = int((gold_task_151 or {}).get("deadline_round", 31) or 31)
                if (
                    gold_task_151
                    and gold_task_151.get("status") == 1
                    and exp_r <= deadline_r_151
                ):
                    sat_allow_151 = get_passive_sat_allowance(state, strategy=strategy)
                    passive_match_151 = sum(70.0 for mr in (8, 15, 29) if exp_r < mr <= deadline_r_151)
                    passive_sat_151 = (
                        sum(sat_allow_151 for sr in (6, 13, 20, 27) if exp_r < sr <= deadline_r_151)
                        if sat_allow_151 > 0
                        else 0.0
                    )
                    eff_target_151 = max(
                        0.0,
                        float(gold_task_151.get("target", 650)) - passive_match_151 - passive_sat_151,
                    )
                    cur_g_151 = float(state.get("gold", 0) or 0)
                    g_after_151 = max(0.0, max(cur_g_151, float(price)) - float(price)) + float(est_g_10151)
                    rem_gap_151 = max(0.0, eff_target_151 - g_after_151)
                    # 若当前为周六，周日那 1 格会在外层周末 DP 中直接实扣 sun_work_gold，此处只计跨周后续周末格防双扣
                    is_sat_now_151 = (exp_r in (6, 13, 20, 27)) and (wk_day == 1)
                    future_wk_slots_151 = sum(
                        1
                        for wr in (6, 7, 13, 14, 20, 21, 27, 28)
                        if (wr > exp_r + (1 if is_sat_now_151 else 0)) and wr <= deadline_r_151
                    )
                    if rem_gap_151 > 0.0 and future_wk_slots_151 > 0:
                        est_future_works = min(float(future_wk_slots_151), rem_gap_151 / 85.0) * 0.80
                        task_gold_u = 1.80 if exp_r >= 22 else 1.65
                        task_work_pen = round(est_future_works * 60.0 * task_gold_u + 17.0, 1)
                        work_pen = max(work_pen, task_work_pen)
            base_ev = round(guide_ev - work_pen + 2.0 * mate_w, 1)
        if no_work_pen_151:
            short_tag = short_tag.replace("(打工-60)", "(免减益)")
        if est_g_10151 > 300:
            short_tag = f"{short_tag}(约+{est_g_10151}金)"
        else:
            short_tag = f"{short_tag}(净+200金)"
    elif g_meta and "sat_gold" in g_meta:
        # 额外零用钱 / 周六补助 (58:+40金, 59:+80金, 60:+110金, state_id: 322/323/492)：
        # - 常规增强 tier=1 (Issue #27): 蓝 40+40 / 紫 80+30 / 金 110+20，普通版保持 40/80/110 零漂移；
        # - 和歌占星超增强 tier=2 (全 89 种图鉴): 蓝提至80+立得80金 / 紫提至120+立得120金 / 金维持110+立得150金（立得金走外层 instant_gold）。
        sat_gold = int(g_meta["sat_gold"])
        extra_sat = 0
        if isinstance(visual_override, dict) and visual_override.get("extra_sat_gold"):
            try:
                extra_sat = max(0, min(120, int(visual_override["extra_sat_gold"])))
            except Exception:
                extra_sat = 0
        elif upg_tier == 1:
            extra_sat = {58: 40, 59: 30, 60: 20}.get(cid, 30)
        elif upg_tier >= 2:
            extra_sat = {58: 40, 59: 40, 60: 0}.get(cid, 0)
        sat_gold += extra_sat
        rem_saturdays = max(0, 6 - week_no)
        arch_key_sat = arch_key_gd
        gold_task_sat = state.get("active_gold_task")
        deadline_r_sat = int((gold_task_sat or {}).get("deadline_round", 31) or 31)
        if (
            gold_task_sat
            and gold_task_sat.get("status") == 1
            and exp_r <= deadline_r_sat
        ):
            # 龙宫寺攒钱心愿期同源计价（消除支出按 1.65~2.40+悬崖扣、收入却写死 0.42 的双标）：
            # 1) R31 死线前会到账的周六补助 (R13/R20/R27) 与手头现金 1:1 抵扣目标缺口，按同一 keep_gold_ev 差分精确守恒；
            # 2) R31 死线后才到账的周六补助 (R34/R41) 按后期常规现金残值计价，死线前最后周末 (pre_sats=0) 绝不虚抬。
            pre_sats = sum(1 for sr in (6, 13, 20, 27) if exp_r < sr <= deadline_r_sat)
            post_sats = max(0, rem_saturdays - pre_sats)
            pre_gold = float(pre_sats * sat_gold)
            cur_gold_sat = float(state.get("gold", 0) or 0)
            g_base_sat = max(cur_gold_sat, float(price))
            g_after_sat = max(0.0, g_base_sat - float(price))
            pre_ev = (
                calc_keep_gold_ev(g_after_sat + pre_gold, state, strategy=strategy)
                - calc_keep_gold_ev(g_after_sat, state, strategy=strategy)
            ) if pre_gold > 0.0 else 0.0
            _, arch_gold_m_sat, _ = fast_strategy_archetype(strategy)
            post_unit = (
                0.28
                if arch_key_sat == "training"
                else min(0.45, max(0.28, round(0.32 * arch_gold_m_sat, 2)))
            )
            post_ev = post_sats * sat_gold * post_unit
            early_engine_bonus = (12.0 if sat_gold >= 80 else 6.0) if week_no <= 2 else 0.0
            base_ev = round(pre_ev + post_ev + early_engine_bonus + 2.0 * mate_w, 1)
        else:
            if arch_key_sat == "training":
                eff_gold_unit = 0.42 if week_no <= 2 else (0.30 if week_no == 3 else (0.15 if week_no == 4 else 0.08))
            else:
                marg_sat = (
                    calc_keep_gold_ev(220.0, state, strategy=strategy)
                    - calc_keep_gold_ev(120.0, state, strategy=strategy)
                ) / 100.0
                if arch_key_sat == "gacha":
                    if week_no <= 2:
                        eff_gold_unit = min(0.95, max(0.45, round(marg_sat * 0.90, 2)))
                    elif week_no == 3:
                        eff_gold_unit = min(0.75, max(0.32, round(marg_sat * 0.72, 2)))
                    elif week_no == 4:
                        eff_gold_unit = min(0.45, max(0.18, round(marg_sat * 0.45, 2)))
                    else:
                        eff_gold_unit = min(0.22, max(0.08, round(marg_sat * 0.25, 2)))
                else:
                    if week_no <= 2:
                        eff_gold_unit = min(0.72, max(0.42, round(marg_sat * 1.15, 2)))
                    elif week_no == 3:
                        eff_gold_unit = min(0.58, max(0.30, round(marg_sat * 0.90, 2)))
                    elif week_no == 4:
                        eff_gold_unit = min(0.32, max(0.15, round(marg_sat * 0.50, 2)))
                    else:
                        eff_gold_unit = min(0.18, max(0.08, round(marg_sat * 0.28, 2)))
            early_engine_bonus = (12.0 if sat_gold >= 80 else 6.0) if week_no <= 2 else 0.0
            base_ev = round(rem_saturdays * sat_gold * eff_gold_unit + early_engine_bonus + 2.0 * mate_w, 1)
        if upg_tier >= 2:
            super_inst_g_sat = {58: 80, 59: 120, 60: 150}.get(cid, 0)
            short_tag = f"{upg_pfx}💰周六+{sat_gold}&立得+{super_inst_g_sat}金"
        elif extra_sat > 0:
            short_tag = f"{upg_pfx}💰每周六+{sat_gold}金(剩{rem_saturdays}周)"
        else:
            short_tag = f"{short_tag}(剩{rem_saturdays}周)"
    elif cid in (28, 29, 30):
        # 器材暴击(28,60金,+5%) / 器材暴击+(29,80金,+10%) / 器材暴击++(30,100金,+20%) [state_id: 310/311/312]：
        # 统计满熟卡与平均熟练度时严格排除 NON_CRIT_EQUIPMENT_IDS（哨子/吱神不暴击）；
        # 扭蛋流四拖一低彩爆底座不依赖平训器材暴击，按 0.45 物理折算；
        # 和歌占星超增强图鉴实锤：#28 暴击+10%(共15%) / #29 暴击+5%(共15%)+全器材熟+10 / #30 暴击维持20%+全器材熟+20！
        raw_tmap = trammel_map or state.get("supactor_card_trammel") or {}
        card_to_cfg_crit = state.get("supactor_card_to_cfg", {})
        crit_vals = [
            min(100, max(0, int(v)))
            for k_id, v in raw_tmap.items()
            if int(card_to_cfg_crit.get(k_id, k_id)) not in NON_CRIT_EQUIPMENT_IDS
        ]
        if crit_vals:
            maxed_cnt = sum(1 for v in crit_vals if v >= 100)
            avg_tram = sum(crit_vals) / max(1, len(crit_vals))
            cur_mult = min(1.45, max(0.65, 0.65 + 0.14 * maxed_cnt + 0.35 * (avg_tram / 100.0)))
            crit_mult = max(1.12, cur_mult) if rem_turns >= 14 else (max(1.0, cur_mult) if rem_turns >= 8 else cur_mult)
        elif raw_tmap:
            # 卡组已知但全部为不可暴击器材（如仅哨子/吱神），暴击率蛋无暴击受益者
            crit_mult = 0.0
        else:
            crit_mult = 1.12 if rem_turns >= 14 else 1.0
        per_turn_crit_ev = 4.8 if cid == 30 else (3.4 if cid == 29 else 2.1)
        extra_tram_ev_crit = 0.0
        if upg_tier >= 2:
            if cid == 28:
                per_turn_crit_ev *= 3.0  # 5% -> 15%
            elif cid == 29:
                per_turn_crit_ev *= 1.5  # 10% -> 15%
                extra_tram_ev_crit = _eval_all_equip_trammel_bonus(10)
            else:
                extra_tram_ev_crit = _eval_all_equip_trammel_bonus(20)
        elif upg_tier == 1:
            per_turn_crit_ev *= 1.35
        if arch_key_gd == "gacha":
            per_turn_crit_ev *= (0.28 if is_blz else 0.45)
        elif arch_key_gd == "store":
            per_turn_crit_ev *= (0.42 if is_blz else 0.62)
        elif arch_key_gd == "minigame":
            per_turn_crit_ev *= (0.50 if is_blz else 0.68)
        base_ev = rem_turns * per_turn_crit_ev * crit_mult + extra_tram_ev_crit + 4.0 * mate_w
    elif cid in (31, 32, 33):
        # 训练增强(31,60金,+1基础主属性/训) / +(32,80金,+2) / ++(33,100金,+3) [state_id: 313/314/315]：
        # - 常规增强 tier=1 (Issue #27)：主属性 +1（2/3/4）；
        # - 和歌占星超增强 tier=2 (全 89 种图鉴)：#31 再+2(共3) / #32 再+1(共3)&训耗体-10% / #33 维持3&训耗体-20%；
        # - 流派差异化复利折算：非训练流合训倍率显著低于训练流（store_flow 满合训仅 1.25 且属性主力在商店/易触 1200 折半），
        #   仅 training 流保持 2.85 / 0.70 零漂移，gacha 保持 0.55/0.85 零漂移，补齐 store / minigame 折算防止虚高抢压周末打工/小游戏。
        if upg_tier >= 2:
            stat_per_turn = 3
            ps_save_pct = 0.20 if cid == 33 else (0.10 if cid == 32 else 0.0)
        elif upg_tier == 1:
            stat_per_turn = (3 if cid == 33 else (2 if cid == 32 else 1)) + 1
            ps_save_pct = 0.0
        else:
            stat_per_turn = 3 if cid == 33 else (2 if cid == 32 else 1)
            ps_save_pct = 0.0
        if arch_key_gd == "gacha":
            per_stat_mult = 0.55 if is_blz else 0.85
            ps_save_scale = 0.22 if is_blz else 0.30
        elif arch_key_gd == "store":
            per_stat_mult = 0.75 if is_blz else 1.25
            ps_save_scale = 0.28 if is_blz else 0.42
        elif arch_key_gd == "minigame":
            per_stat_mult = 0.90 if is_blz else 1.35
            ps_save_scale = 0.35 if is_blz else 0.48
        else:
            per_stat_mult = 2.85
            ps_save_scale = 0.70
        ps_save_ev = (
            rem_turns * (26.0 * ps_save_pct) * ps_save_scale
            if ps_save_pct > 0.0
            else 0.0
        )
        base_ev = rem_turns * (stat_per_turn * per_stat_mult) + ps_save_ev + 4.0 * mate_w
    elif cid in (97, 98):
        # 延迟满足(97,80金: 5天后全队全属性+13) / 98(100金: 5天后全维各+20)
        # 和歌占星超增强图鉴实锤：立即生效（无 5 天等待与剩 4 训门禁！），且全维精确 +22(13+9) / +39(20+19)！
        is_imm_97 = (upg_tier >= 2) or bool(isinstance(visual_override, dict) and visual_override.get("immediate"))
        if is_imm_97 or rem_turns >= 4:
            if upg_tier >= 2:
                per_d = 22.0 if cid == 97 else 39.0
            else:
                base_per_97 = 13.0 if cid == 97 else 20.0
                ocr_per_97 = int((visual_override or {}).get("enh_extra_per_dim") or 0) if (upg_tier == 1 and isinstance(visual_override, dict)) else 0
                if upg_tier == 1 and ocr_per_97 > 0:
                    per_d = base_per_97 + float(ocr_per_97)
                elif upg_tier == 1 and cid == 98:
                    per_d = 25.0  # 实拍铁证：延迟满足+ [增强] 额外获得全属性+5 (20+5=25)
                else:
                    per_d = base_per_97 * upg_stat_mult
            stat_ev_97 = 0.0
            real_tot_97 = 0
            if is_imm_97:
                proj_props = {k: int(props.get(k, 200)) for k in range(101, 107)}
                rem_after_97 = rem_turns
                short_tag = short_tag.replace("5天全维+13", "立即全维+22").replace("5天全维+20", "立即全维+39")
            else:
                proj_delta = 65 if rem_turns >= 6 else 35
                proj_props = {
                    k: min(int(prop_max.get(k, 1600)), int(props.get(k, 200)) + proj_delta)
                    for k in range(101, 107)
                }
                rem_after_97 = max(0, rem_turns - 4)
            for k in range(101, 107):
                ev_k, rk = calc_stat_gain_ev(
                    k, per_d, proj_props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_after_97
                )
                stat_ev_97 += ev_k
                real_tot_97 += rk
            if real_tot_97 < int(round(per_d * 6)):
                short_tag = f"{short_tag}(面+{real_tot_97})"
            base_ev = round(stat_ev_97 + 4.0 * mate_w, 1)
        else:
            base_ev = round(2.0 + 10.0 * mate_w, 1)  # 剩余不足4训时可能毕业前无法触发5天结算
    elif cid in (95, 96):
        # 小游戏强化（后续每次小游戏+20/+30体能）：
        # 和歌占星超增强图鉴实锤：#95 提至 40 体能/次；#96 提至 60 体能/次 + 另得 100 零用钱（走外层 instant_gold）。
        arch_key_95 = arch_key_gd
        if arch_key_95 == "minigame" and rem_turns > 0 and week_no < 7:
            per_mg = (40.0 if cid == 95 else 60.0) if upg_tier >= 2 else ((20.0 if cid == 95 else 30.0) * upg_stat_mult)
            n_fut_mg = max(1.0, (7 - week_no) * 1.45 + (1.0 if wk_day == 1 else 0.0))
            mg_prof_95 = calc_minigame_lineup_profile(state, strategy)
            pct_mult_eff = max(1.0, float(mg_prof_95.get("pct_mult", 1.0)))
            ev_9596, _ = calc_stat_gain_ev(
                104,
                per_mg * n_fut_mg * pct_mult_eff,
                props,
                prop_max,
                g_strat,
                round_num=round_num,
                apply_1200_discount=True,
                rem_trains=rem_turns,
            )
            base_ev = round(ev_9596 + 4.0 * mate_w, 1)
        elif arch_key_95 == "gacha":
            base_ev = round(4.0 * mate_w, 1)
        else:
            base_ev = (22.0 if cid == 95 else 32.0) * rem_ratio + 4.0 * mate_w
        if upg_tier >= 2 and cid == 96:
            short_tag = f"{short_tag}(+100金)"
    elif g_meta and ("stat" in g_meta or "foc_idx" in g_meta):
        st_id = int(g_meta.get("stat", 0))
        base_gain_raw = float(g_meta.get("gain", 0))
        if isinstance(visual_override, dict) and int(visual_override.get("exact_base_gain") or 0) > 0:
            base_gain_raw = float(int(visual_override["exact_base_gain"]))
        gain = base_gain_raw * upg_stat_mult
        extra_rec_stat_bonus = 0.0
        no_lock_train_super = bool(isinstance(visual_override, dict) and visual_override.get("no_lock_train"))
        # 常规增强款（upg_tier == 1）精确增量：优先消费 OCR 直读的 `[增强] 额外获得...` 精确值，
        # 其次查实机实锤表（避免统一粗乘 1.25 把 100+30 算成 125、30+6 算成 38 进而传导算偏紫字 PPA），未实锤系列保留 1.25 回落。
        if upg_tier == 1 and not is_no_drain_enh:
            ocr_enh_extra = int((visual_override or {}).get("enh_extra_gain") or 0) if isinstance(visual_override, dict) else 0
            ocr_enh_per = int((visual_override or {}).get("enh_extra_per_dim") or 0) if isinstance(visual_override, dict) else 0
            if ocr_enh_extra > 0 and base_gain_raw > 0:
                gain = base_gain_raw + float(ocr_enh_extra)
            elif ocr_enh_per > 0 and cid in (1, 2, 3):
                gain = base_gain_raw + float(ocr_enh_per * 6)
            elif ocr_enh_per > 0 and cid in (1125, 1126, 1127):
                gain = base_gain_raw + float(ocr_enh_per * 2)
            elif 4 <= cid <= 9:
                gain = 36.0   # 蓝单维 30+6（2026-12-27 实机截图实锤）
            elif 10 <= cid <= 15:
                gain = 58.0   # 紫单维 48+10（伍樱 30082 实机日志实锤）
            elif 16 <= cid <= 21:
                gain = 86.0   # 金单维 72+14（12_10 实机 1018 + 04 实拍 + 伍樱日志实锤）
            elif 113 <= cid <= 118:
                gain = 127.0  # 彩单维 100+27（12_10 实机 1117 + 02 实拍实锤）
            elif 46 <= cid <= 51:
                gain = 40.0   # 紫升级包 30+10（01 实拍 1050 运控升级包+ 实锤）
            elif cid in (10143, 10144):
                gain = 130.0  # 意识/防守猛增 100+30（2026-12-27 实机截图 + 图鉴实锤）
        # 和歌占星超增强（全 89 种图鉴精确真值，仅作用于 upg_tier >= 2，严守原版与 tier=1 零漂移）
        if upg_tier >= 2:
            if cid == 1:
                gain = 36.0   # 全属性 +4 -> +6/维 (总36)
            elif cid == 2:
                gain = 60.0   # 全属性 +6 -> +10/维 (总60)
            elif cid == 3:
                gain = 90.0   # 全属性 +10 -> +15/维 (总90)
            elif 4 <= cid <= 9:
                gain = 36.0   # 蓝单项 30+6 + 一项推荐+10
                extra_rec_stat_bonus = 10.0
            elif 10 <= cid <= 15:
                gain = 58.0   # 紫单项 48+10 + 一项推荐+15
                extra_rec_stat_bonus = 15.0
            elif 16 <= cid <= 21:
                gain = 86.0   # 金单项 72+14 + 一项推荐+20
                extra_rec_stat_bonus = 20.0
            elif 113 <= cid <= 118:
                gain = 127.0  # 彩单项 100+27 + 一项推荐+30
                extra_rec_stat_bonus = 30.0
            elif 40 <= cid <= 45:
                gain = 35.0   # 蓝升级包 20+15
            elif 46 <= cid <= 51:
                gain = 50.0   # 紫升级包 30+20
            elif 52 <= cid <= 57:
                gain = 64.0   # 金升级包 40+24
            elif cid == 1125:
                gain = 46.0   # 蓝推荐属性 两项各 15+8=23
            elif cid == 1126:
                # 紫推荐属性：东部两项各 24+12=36(总72)；雪原 30146->30240 伍樱日志+社区交叉实锤上调至两项各 ~48(总96)
                gain = 96.0 if is_blz else 72.0
            elif cid == 1127:
                # 金推荐属性：东部两项各 36+17=53(总106)；雪原 30147->30241 伍樱日志(103:+129/105:+169)+社区实锤上调为两项各 36+24=60(总120)
                gain = 120.0 if is_blz else 106.0
            elif cid in (104, 105, 30057):
                # 意识/防守暴涨超增强（含雪原 30057 防守+200 锁训）：取消永久锁训 + 一项推荐属性 +32
                gain = 200.0 if cid == 30057 else 250.0
                extra_rec_stat_bonus = 32.0
                no_lock_train_super = True
            elif cid in (10143, 10144):
                # 意识/防守猛增超增强(仍锁1周)：东部 100+73=173；雪原社区多源实测下调至 100+50=150（老剧本 ch5 严守零漂移）
                gain = 150.0 if is_blz else 173.0
            elif cid == 106:
                gain = 130.0  # 随机加成超增强：80+50
            elif 1119 <= cid <= 1124 and not is_no_drain_enh:
                # 精力转换超增强：仍消耗所有精力，额外得对应属性 +40
                st_id = 101 + (cid - 1119)
                gain = float((visual_override or {}).get("gain") or 40.0)
        orig_p = int(g_meta.get("orig_price", price)) if g_meta else price
        raw_gain_pre_ppa = gain
        ppa_add_single = 0
        ppa_add_per = 0
        stat_ev = 0.0
        if 101 <= st_id <= 106 and gain > 0:
            if apply_blz_ppa:
                raw_g_int = int(round(gain))
                eff_g_val = float((raw_g_int * (100 + g_ppa_blz)) // 100)
                ppa_add_single = max(0, int(eff_g_val) - raw_g_int)
                gain = eff_g_val
            stat_ev, real_g = calc_stat_gain_ev(
                st_id, gain, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
            )
            if apply_blz_ppa:
                st_nm_b = STAT_NAMES.get(st_id, str(st_id))
                ppa_sfx_b = f"(+{ppa_add_single})" if ppa_add_single > 0 else ""
                if (4 <= cid <= 21) or (113 <= cid <= 118):
                    short_tag = f"{upg_pfx}{tier_ico_blz}{st_nm_b}+{int(round(raw_gain_pre_ppa))}{ppa_sfx_b}"
                elif "foc_idx" in g_meta and (40 <= cid <= 57):
                    foc_up_lbl = int(g_meta.get("foc_up", 1))
                    short_tag = f"{upg_pfx}📈{st_nm_b}Lv+{foc_up_lbl}&+{int(round(raw_gain_pre_ppa))}{ppa_sfx_b}"
                elif ppa_add_single > 0 and "(+" not in short_tag:
                    raw_tok = f"+{int(round(raw_gain_pre_ppa))}"
                    if raw_tok in short_tag:
                        short_tag = short_tag.replace(raw_tok, f"{raw_tok}{ppa_sfx_b}", 1)
                    else:
                        short_tag = f"{short_tag}{ppa_sfx_b}"
            if real_g <= 0:
                short_tag = f"{short_tag}(⚠️已满+0)"
            elif real_g < gain and not (apply_blz_ppa and ppa_add_single > 0):
                short_tag = f"{short_tag}(实+{real_g})"
            # 纯单维固定直加扭蛋（无设施升级/回体/锁训）与街机小游戏共享第 1~3 周前中期折现口径，消除双标
            if "foc_idx" not in g_meta and ps_gain == 0 and not g_meta.get("lock_train_stat"):
                stat_ev *= calc_early_flat_stat_scale(state, g_strat, price, orig_p, st_id=st_id)
        elif st_id == 0 and gain > 0:
            fixed_dims = tuple(
                int(x) for x in (g_meta.get("stats") or ()) if 101 <= int(x) <= 106
            )
            rec_two = bool(g_meta.get("rec_two_stats"))
            rec_one = bool(g_meta.get("rec_one_stat"))
            target_dims = tuple(sorted(get_char_rec_stats(state))) if (rec_two or rec_one) else ()
            if fixed_dims:
                if apply_blz_ppa:
                    per_raw_f = int(round(gain)) // len(fixed_dims)
                    per_boosted_f = (per_raw_f * (100 + g_ppa_blz)) // 100
                    ppa_add_per = max(0, per_boosted_f - per_raw_f)
                    per_dim = float(per_boosted_f)
                    eff_tot_disp = per_boosted_f * len(fixed_dims)
                    ppa_sfx_f = f"(+{ppa_add_per})" if ppa_add_per > 0 else ""
                    if ppa_add_per > 0 and "(+" not in short_tag:
                        raw_tok_f = f"+{per_raw_f}"
                        if raw_tok_f in short_tag:
                            short_tag = short_tag.replace(raw_tok_f, f"{raw_tok_f}{ppa_sfx_f}", 1)
                        else:
                            short_tag = f"{short_tag}{ppa_sfx_f}"
                else:
                    per_dim = gain / float(len(fixed_dims))
                    eff_tot_disp = int(round(gain))
                real_tot = 0
                for k in fixed_dims:
                    ev_k, rk = calc_stat_gain_ev(
                        k, per_dim, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                    )
                    stat_ev += ev_k
                    real_tot += rk
            elif rec_one:
                # 随机1项推荐属性（含冰湖冬钓家族 +A~B 区间蛋）：按推荐维等概率 × 区间多点均摊计算 1200 折半后精确期望
                one_dims = target_dims if target_dims else tuple(range(101, 107))
                g_lo_raw = int(g_meta.get("gain_min") or 0)
                g_hi_raw = int(g_meta.get("gain_max") or 0)
                if g_lo_raw > 0 and g_hi_raw > g_lo_raw:
                    scale_r = (gain / base_gain_raw) if (base_gain_raw > 0 and upg_tier >= 1) else 1.0
                    lo_eff = max(1, int(round(g_lo_raw * scale_r)))
                    hi_eff = max(lo_eff, int(round(g_hi_raw * scale_r)))
                    sample_raws = [
                        lo_eff + (hi_eff - lo_eff) * frac
                        for frac in (0.0, 0.25, 0.5, 0.75, 1.0)
                    ]
                    ppa_base_for_bubble = lo_eff
                else:
                    sample_raws = [gain]
                    ppa_base_for_bubble = int(round(gain))
                if apply_blz_ppa and ppa_base_for_bubble > 0:
                    ppa_add_single = max(0, (ppa_base_for_bubble * (100 + g_ppa_blz)) // 100 - ppa_base_for_bubble)
                    if ppa_add_single > 0 and "(+" not in short_tag:
                        short_tag = f"{short_tag}(+{ppa_add_single})"
                ev_sum_one = 0.0
                real_sum_one = 0.0
                eff_sum_one = 0.0
                n_pts = len(sample_raws) * len(one_dims)
                for rv in sample_raws:
                    ev_gain_v = float((int(round(rv)) * (100 + g_ppa_blz)) // 100) if apply_blz_ppa else float(rv)
                    eff_sum_one += ev_gain_v * len(one_dims)
                    for k in one_dims:
                        ev_k, rk = calc_stat_gain_ev(
                            k, ev_gain_v, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                        )
                        ev_sum_one += ev_k
                        real_sum_one += float(rk)
                stat_ev += ev_sum_one / float(max(1, n_pts))
                real_tot = int(round(real_sum_one / float(max(1, n_pts))))
                eff_tot_disp = int(round(eff_sum_one / float(max(1, n_pts))))
            elif rec_two and len(target_dims) >= 2:
                if apply_blz_ppa:
                    per_raw_r = int(round(gain)) // len(target_dims)
                    per_boosted_r = (per_raw_r * (100 + g_ppa_blz)) // 100
                    ppa_add_per = max(0, per_boosted_r - per_raw_r)
                    per_dim = float(per_boosted_r)
                    eff_tot_disp = per_boosted_r * len(target_dims)
                    ppa_sfx_r = f"(+{ppa_add_per})" if ppa_add_per > 0 else ""
                    if cid == 30901 or (isinstance(visual_override, dict) and visual_override.get("_from_gasha_spec")):
                        if ppa_add_per > 0 and "(+" not in short_tag:
                            raw_tok_r = f"+{per_raw_r}"
                            if raw_tok_r in short_tag:
                                short_tag = short_tag.replace(raw_tok_r, f"{raw_tok_r}{ppa_sfx_r}", 1)
                            else:
                                short_tag = f"{short_tag}{ppa_sfx_r}"
                    else:
                        short_tag = f"{upg_pfx}{tier_ico_blz}双推各+{per_raw_r}{ppa_sfx_r}"
                else:
                    per_dim = gain / float(len(target_dims))
                    eff_tot_disp = int(round(gain))
                real_tot = 0
                for k in target_dims:
                    ev_k, rk = calc_stat_gain_ev(
                        k, per_dim, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                    )
                    stat_ev += ev_k
                    real_tot += rk
            elif apply_blz_ppa and cid in (1, 2, 3):
                per_raw_a = int(round(gain)) // 6
                per_boosted_a = (per_raw_a * (100 + g_ppa_blz)) // 100
                ppa_add_per = max(0, per_boosted_a - per_raw_a)
                per_dim = float(per_boosted_a)
                eff_tot_disp = per_boosted_a * 6
                ppa_sfx_a = f"(+{ppa_add_per})" if ppa_add_per > 0 else ""
                short_tag = f"{upg_pfx}{tier_ico_blz}全维+{per_raw_a}{ppa_sfx_a}"
                real_tot = 0
                for k in range(101, 107):
                    ev_k, rk = calc_stat_gain_ev(
                        k, per_dim, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                    )
                    stat_ev += ev_k
                    real_tot += rk
            else:
                if apply_blz_ppa:
                    raw_g0_int = int(round(gain))
                    boosted_g0 = (raw_g0_int * (100 + g_ppa_blz)) // 100
                    ppa_add_single = max(0, boosted_g0 - raw_g0_int)
                    per_dim = boosted_g0 / 6.0
                    eff_tot_disp = boosted_g0
                    if ppa_add_single > 0 and "(+" not in short_tag:
                        raw_tok0 = f"+{raw_g0_int}"
                        if raw_tok0 in short_tag:
                            short_tag = short_tag.replace(raw_tok0, f"{raw_tok0}(+{ppa_add_single})", 1)
                        else:
                            short_tag = f"{short_tag}(+{ppa_add_single})"
                else:
                    per_dim = gain / 6.0
                    eff_tot_disp = int(round(gain))
                real_tot = 0
                for k in range(101, 107):
                    ev_k, rk = calc_stat_gain_ev(
                        k, per_dim, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                    )
                    stat_ev += ev_k
                    real_tot += rk
            if real_tot < eff_tot_disp and not (apply_blz_ppa and (ppa_add_per > 0 or ppa_add_single > 0)):
                short_tag = f"{short_tag}(实+{real_tot})"
        if extra_rec_stat_bonus > 0.0:
            stat_ev += _eval_one_rec_stat_bonus(extra_rec_stat_bonus)

        fac_ev = 0.0
        if "foc_idx" in g_meta:
            foc_idx = int(g_meta["foc_idx"])
            foc_up = int(g_meta.get("foc_up", 1))
            eff_focus_lvs = resolve_effective_focus_levels(state)
            cur_lv = int(eff_focus_lvs.get(foc_idx, 1))
            eff_lv = max(0, min(foc_up, 5 - cur_lv))
            p5_fac = calc_shop_facility_book_p5_ev(
                0,
                state,
                g_strat,
                lv_gain_override=foc_up,
                train_idx_override=foc_idx,
            )
            fac_ev = float(p5_fac.get("ev", 0.0))
            if is_blz and arch_key_gd in ("gacha", "store", "minigame"):
                # 雪原非训练流六维设施等级复利远不如训练流（gacha 停 Lv1~2 折 0.20×，store 0.35×，minigame 0.45×；严守老剧本 ch5 与训练流零漂移）
                fac_egg_scale = 0.20 if arch_key_gd == "gacha" else (0.35 if arch_key_gd == "store" else 0.45)
                fac_ev = round(fac_ev * fac_egg_scale, 1)
            if eff_lv == 0:
                short_tag = f"{short_tag}(已Lv5)"
            elif not (apply_blz_ppa and 40 <= cid <= 57):
                short_tag = f"{short_tag}(Lv{cur_lv}➔{cur_lv + eff_lv})"

        ps_delta_ev = 0.0
        penalty_ev = 0.0
        if ps_gain > 0:
            ps_delta_ev = calc_stamina_potential_delta(ps, min(ps_cap, ps + ps_gain), state, is_weekend=vps_is_weekend, strategy=strategy)
        elif ps_gain < 0:
            # 扣体扭蛋 (#1119~1124 / #30901 极光献祭) 统一走凹势函数差分（自然为负），严禁外层 max(0.0) 截断翻正
            ps_delta_ev = calc_stamina_potential_delta(ps, max(0, ps + ps_gain), state, is_weekend=vps_is_weekend, strategy=strategy)

        # 雪原负代价新扭蛋附加折损：
        # 1) 永久精力上限削减（如 30307「以寒淬骨」本局精力上限-15）：复用 calc_gasha_ps_cap_bonus 周期复利模型，并计入当下超顶削体损失；
        # 2026-12-29 实机日志 R30 实锤：30307 超增强款 (30331, upg_tier>=2) 结算 Δps_max = 0（免除上限削减负面）
        ps_cap_delta = int(g_meta.get("ps_cap_delta", 0) or 0) if g_meta else 0
        if ps_cap_delta < 0 and base_cid == 30307 and upg_tier >= 2:
            ps_cap_delta = 0
            short_tag = short_tag.replace("上限-15", "免降上限")
        if ps_cap_delta < 0:
            cap_drop = abs(ps_cap_delta)
            penalty_ev += calc_gasha_ps_cap_bonus(cap_drop, state, week_no, rem_turns)
            new_cap = max(0, ps_cap - cap_drop)
            if ps > new_cap:
                ps_delta_ev += calc_stamina_potential_delta(
                    ps, new_cap, state, is_weekend=vps_is_weekend, strategy=strategy
                )
        elif ps_cap_delta > 0:
            ps_delta_ev += calc_gasha_ps_cap_bonus(ps_cap_delta, state, week_no, rem_turns)

        # 2) 持续数回合训练精力消耗+X%（如 30901「极光献祭」4回合训耗+10%）：按剩余训练次数与均耗 ~23 体折算额外体力消耗
        train_cost_pct = int(g_meta.get("train_ps_cost_pct", 0) or 0) if g_meta else 0
        train_cost_turns = int(g_meta.get("train_ps_cost_turns", 0) or 0) if g_meta else 0
        if train_cost_pct > 0 and train_cost_turns > 0 and rem_turns > 0 and week_no < 7:
            eff_cost_turns = min(train_cost_turns, max(0, rem_turns))
            extra_ps_burned = eff_cost_turns * 23.0 * (float(train_cost_pct) / 100.0)
            ps_unit_cost = 0.60 if rem_turns <= 2 else (0.95 if week_no >= 5 else 1.15)
            penalty_ev += round(extra_ps_burned * ps_unit_cost, 1)
        # 3) 步行街金/彩扭蛋概率提升伴随永久涨价（如 30311「高端购物」金/彩概率+5%、扭蛋价+15）：
        #    按剩余周末预估购蛋颗数对冲品质提升收益与永久涨价税（后期周几乎无后续购蛋，回归 0 主角收益）
        prob_up_pct = int(g_meta.get("gasha_high_tier_prob_pct", 0) or 0) if g_meta else 0
        price_add_v = int(g_meta.get("gasha_price_add", 0) or 0) if g_meta else 0
        if prob_up_pct > 0 or price_add_v > 0:
            rem_gasha_weeks = max(0, 6 - week_no)
            est_future_eggs = rem_gasha_weeks * (3.5 if arch_key_gd == "gacha" else 0.6)
            if est_future_eggs > 0:
                prob_mult = 1.0 if is_exact_gasha_spec else (1.50 if upg_tier >= 2 else (1.25 if upg_tier == 1 else 1.0))
                prob_ev = est_future_eggs * (float(prob_up_pct) / 5.0) * 9.0 * prob_mult
                price_tax_ev = est_future_eggs * float(price_add_v) * (0.55 if arch_key_gd == "gacha" else 0.40)
                net_shop_shift = max(-60.0, min(60.0, prob_ev - price_tax_ev))
                if net_shop_shift >= 0:
                    stat_ev += round(net_shop_shift, 1)
                else:
                    penalty_ev += round(-net_shop_shift, 1)
        if g_meta and g_meta.get("lock_train_stat") and no_lock_train_super:
            # 和歌占星超增强意识/防守暴涨 (#104/#105)：训练仍可获得该属性，彻底免除锁训惩罚！
            short_tag = short_tag.replace("(锁训)", "(免锁训+推荐32)")
        elif g_meta and g_meta.get("lock_train_stat"):
            # 104/105 (意识/防守暴涨+250 · 永久锁训 state:344/345) 与 10143/10144 (意识/防守猛增+100 · 锁训1周)
            # 2026-12-11 states.json × Issue #27 实锤：state_id=344/345 遵循 same_id_refresh_duration（同 ID 刷新持续时间），
            # 因此已有永久锁训时再买 7 天猛增不仅无新增负面，反而直接把永久锁覆盖缩短为 7 天（净解封正收益）！
            lock_st = int(g_meta["lock_train_stat"])
            lock_days = int(g_meta.get("lock_train_days", 0) or 0)
            lock_sid = 344 if lock_st == 106 else (345 if lock_st == 103 else 0)
            act_st_lock = state.get("active_states") or set()
            st_rounds_lock = state.get("state_rounds") or {}
            lock_cur = int(props.get(lock_st, 200))
            lock_max = int(prop_max.get(lock_st, 1600))
            lock_real_g = calc_real_stat_gain(lock_cur, lock_max, gain, apply_1200_discount=True)
            raw_headroom_after = calc_raw_cap_headroom(min(lock_max, lock_cur + lock_real_g), lock_max)
            focus_st_l, _ = get_active_focus(g_strat)
            rec_stats_l = get_char_rec_stats(state)
            # 2号弹跳副带106意识、5号运控副带103防守，主训副属性被锁同样属核心受影响维度
            focus_sub_l = FACILITY_STAT_TOPOLOGY.get(
                {101: 1, 102: 2, 103: 3, 104: 4, 105: 5, 106: 6}.get(focus_st_l, 0), (0, 0)
            )[1]
            is_key_lock = (focus_st_l == lock_st) or (focus_sub_l == lock_st) or (lock_st in rec_stats_l)
            lock_pen_scale = float(w_strat.get("lock_train_penalty_scale", 1.0))

            def _calc_lock_loss(turns_cnt: int, is_perm: bool) -> float:
                if turns_cnt <= 0:
                    return 0.0
                per_t = (11.5 if is_key_lock else 7.5) if is_perm else (10.5 if is_key_lock else 6.5)
                base_l = min(
                    raw_headroom_after * 0.55,
                    turns_cnt * per_t * min(1.0, raw_headroom_after / 650.0),
                )
                return base_l * lock_pen_scale if lock_pen_scale != 1.0 else base_l

            if lock_days > 0:
                eff_lock_turns = min(
                    rem_turns,
                    count_training_days_in_window(
                        exp_r + 1,
                        max(0, lock_days - 1),
                        has_sat_train=has_doumeki_in_lineup(state),
                    ),
                )
            else:
                eff_lock_turns = rem_turns

            unlock_ev = 0.0
            overwrite_tag = ""
            if lock_sid and lock_sid in act_st_lock:
                cur_lock_r = int(st_rounds_lock.get(lock_sid, 999) or 999)
                if cur_lock_r >= 50:
                    # 身上已有永久锁训 (round_num>=50/999)
                    if lock_days > 0:
                        # 7 天猛增覆盖永久锁 -> 解封剩余回合获得正收益
                        perm_l = _calc_lock_loss(rem_turns, True)
                        wk_l = _calc_lock_loss(eff_lock_turns, False)
                        unlock_ev = round(max(0.0, perm_l - wk_l), 1)
                        lock_loss = 0.0
                        overwrite_tag = f"🔓顶永久锁+{unlock_ev:.0f}" if unlock_ev >= 4.0 else "🔓顶永久锁"
                    else:
                        lock_loss = 0.0
                        overwrite_tag = "已锁无新增负"
                else:
                    # 身上已有短锁：仅按增量锁定回合扣罚
                    cur_locked_turns = min(
                        rem_turns,
                        count_training_days_in_window(
                            exp_r + 1,
                            max(0, cur_lock_r - 1),
                            has_sat_train=has_doumeki_in_lineup(state),
                        ),
                    )
                    if lock_days > 0:
                        lock_loss = _calc_lock_loss(max(0, eff_lock_turns - cur_locked_turns), False)
                    else:
                        lock_loss = max(0.0, _calc_lock_loss(rem_turns, True) - _calc_lock_loss(cur_locked_turns, False))
            else:
                lock_loss = _calc_lock_loss(eff_lock_turns, lock_days <= 0)

            penalty_ev += lock_loss
            stat_ev += unlock_ev
            st_nm_l = STAT_NAMES.get(lock_st, str(lock_st))
            gain_int = int(round(gain))
            gain_disp_l = (
                f"+{int(round(raw_gain_pre_ppa))}(+{ppa_add_single})"
                if (apply_blz_ppa and ppa_add_single > 0)
                else f"+{gain_int}"
            )
            lock_lbl = f"锁{max(1, lock_days // 7)}周" if lock_days > 0 else "锁训"
            if lock_real_g <= 0 and unlock_ev <= 0.0:
                short_tag = f"{upg_pfx}⚡{st_nm_l}{gain_disp_l}(⚠️已满+0)"
            elif overwrite_tag:
                real_part = f"实+{lock_real_g}·" if lock_real_g < gain_int else ""
                short_tag = f"{upg_pfx}⚡{st_nm_l}{gain_disp_l}({real_part}{overwrite_tag})"
            elif eff_lock_turns <= 0 or lock_loss < 8.0:
                real_part = f"实+{lock_real_g}·" if lock_real_g < gain_int else ""
                short_tag = f"{upg_pfx}⚡{st_nm_l}{gain_disp_l}({real_part}无负)"
            else:
                real_part = f"实+{lock_real_g}·" if lock_real_g < gain_int else ""
                short_tag = f"{upg_pfx}⚡{st_nm_l}{gain_disp_l}({real_part}{lock_lbl}-{lock_loss:.0f})"

        # 队友属性微调分 (2~4 EV) 按 get_teammate_stat_weight() 自动衰减：开荒新手保留，毕业冲分自动归 0
        is_gold_tier = orig_p >= 95 or cid in (3, 16, 17, 18, 19, 20, 21, 52, 53, 54, 55, 56, 57, 104, 105, 30057, 106, 1127, 10143, 10144, 30303)
        raw_mate_boost = 4.0 if (orig_p >= 115 or cid in (113, 114, 115, 116, 117, 118)) else (3.0 if is_gold_tier else 2.0)
        tie_mate_boost = round(raw_mate_boost * mate_w, 2)
        # 大师 ch6 商业街正向属性/升级包扭蛋另附克制队友战力保险分（耗体惩罚蛋与非属性蛋不加，ch5/ch7 恒为 0）
        master_ins_blz = (
            calc_blizzard_master_teammate_insurance_ev(
                state, source="gasha_stat", tier_bucket=g_bucket_blz, strategy=strategy
            )
            if (apply_blz_ppa and ps_gain >= 0 and (raw_gain_pre_ppa > 0 or fac_ev > 0.0))
            else 0.0
        )
        raw_base_ev = stat_ev + fac_ev + ps_delta_ev + tie_mate_boost + master_ins_blz - penalty_ev
        # 扣体扭蛋 (#1119~1124) 与负面惩罚允许真实负值，绝不 max(0.0, ...) 截断翻正
        base_ev = raw_base_ev if (ps_gain < 0 or penalty_ev > 0.0) else max(0.0, raw_base_ev)
    else:
        if price >= 115:
            base_ev = 90.0
        elif price >= 95:
            base_ev = 74.0
        elif price >= 75:
            base_ev = 54.0
        else:
            base_ev = 34.0

    # 驻留队友每人提供 +10 原始随机属性（六维均值终局 1200 权重恒为 1.0，仅扣满上限溢出）+ 默契微调
    open_dim_cnt = sum(1 for k in range(101, 107) if props.get(k, 200) < prop_max.get(k, 1600))
    mate_unit_ev = round(10.0 * (open_dim_cnt / 6.0) + 1.0, 1)
    wish_gasha_bonus = 0.0
    if state.get("active_wish_tasks"):
        wish_gasha_bonus, _ = calc_wish_accumulate_action_bonus(
            state,
            "gasha_buy",
            action_count=1,
        )
    total_ev = round(base_ev + mates * mate_unit_ev + wish_gasha_bonus, 1)
    return total_ev, short_tag, ps_gain


def calc_minigame_dynamic_ev(
    gid: int,
    price: int,
    mates: int,
    state: dict,
    strategy: dict,
    *,
    _mg_profile: Optional[dict] = None,
) -> tuple[float, str, str]:
    """
    计算 3号建筑·电玩小游戏的真实有效属性当量 (EV)（场外升级后自动结算必拿满额）：
    - 简单(60金/打折30~48金): 必拿主属性 +60
    - 普通(80金/打折40~64金): 必拿主属性 +70
    - 困难(100金/打折50~80金): 必拿主属性 +100
    - 特级(cfg_id=4, 150金/打折75~120金): 全六维各 +25 (合计 +150)！
    - 驻留队友 (👥×1): 触发 teammate_effect 给主角随机推荐/单维 +10 属性 + 默契提升（前期约 +12 EV/人）
    - 小游戏流 (archetype="minigame")：接入 calc_minigame_lineup_profile 的加法基础值(毒岛/稻叶) × 乘法倍率(林原/绿川)、
      五十岚额外弹跳、远野幸运台增量与稻叶+林原叠层复利期权（默认训练流 0.000 零漂移）。
    """
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    active_states = state.get("active_states", set())
    round_num = state.get("round", 1)

    meta = MINIGAME_CFG_CATALOG.get(gid)
    if not meta:
        is_special_fb = price >= 150
        tier_s = "特级" if is_special_fb else ("困难" if price >= 80 else ("普通" if price >= 60 else "简单"))
        base_g = 150 if is_special_fb else (100 if price >= 80 else (70 if price >= 60 else 60))
        meta = {"stat": 0, "tier": tier_s, "range": str(base_g), "base_gain": base_g, "orig_price": price, "short": f"小游戏#{gid}"}

    st_id = meta["stat"]
    base_gain = float(meta["base_gain"])
    orig_price = int(meta["orig_price"])
    short_name = meta["short"]

    arch_mg_key, _, _ = fast_strategy_archetype(strategy)
    is_mg_arch = (arch_mg_key == "minigame")
    mg_prof = (
        (_mg_profile if _mg_profile is not None else calc_minigame_lineup_profile(state, strategy))
        if is_mg_arch
        else None
    )
    eff_base_gain = base_gain + (float(mg_prof["flat_add"]) if mg_prof else 0.0)
    pct_mult = float(mg_prof["pct_mult"]) if mg_prof else 1.0

    # 雪原小游戏动态 PPA：先 floor(base * (1 + ppa/100)) 再交 calc_stat_gain_ev 判 >=1200 折半，绝不乘队友附赠
    mg_bucket = 1
    if is_blizzard_chapter(state):
        mg_bucket_map = {"简单": 1, "普通": 2, "困难": 3, "特级": 4}
        mg_bucket = mg_bucket_map.get(str(meta.get("tier", "")), 4 if orig_price >= 150 else (3 if orig_price >= 100 else (2 if orig_price >= 80 else 1)))
        mg_ppa = int((state.get("minigame_ppa") or {}).get(mg_bucket, 0) or 0)
        if mg_ppa > 0:
            eff_base_gain = float((int(round(eff_base_gain)) * (100 + mg_ppa)) // 100)
            short_name = f"{short_name}(建筑+{mg_ppa}%)"

    rem_trains = 0 if infer_exp_round(state) >= 48 else get_remaining_trains(state)
    if st_id == 0:
        # 全维特级小游戏（含未收录的兜底全维台）：按六维分别计算扣除 >=1200 折半与上限截断后的真实有效属性当量
        per_dim = eff_base_gain / 6.0
        stat_ev = 0.0
        real_tot = 0
        for k in range(101, 107):
            ev_k, rk = calc_stat_gain_ev(
                k, per_dim, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
            )
            stat_ev += ev_k
            real_tot += rk
        if real_tot < int(round(eff_base_gain)):
            short_name = f"{short_name}(实+{real_tot})"
    elif 101 <= st_id <= 106:
        stat_ev, real_g = calc_stat_gain_ev(
            st_id, eff_base_gain, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
        )
        if real_g <= 0:
            short_name = f"{short_name}(⚠️已满+0)"
        elif real_g < int(round(eff_base_gain)):
            short_name = f"{short_name}(实+{real_g})"
    else:
        stat_ev = eff_base_gain

    if is_mg_arch and pct_mult != 1.0:
        stat_ev *= pct_mult

    # 若持有扭蛋『小游戏强化/+』对应真实状态（state_id 338:+20体能 / 339:+30体能 / 367:+60体能）
    extra_mg_sta = (
        (20 if 338 in active_states else 0)
        + (30 if 339 in active_states else 0)
        + (60 if 367 in active_states else 0)
    )
    if extra_mg_sta > 0:
        ev_mg_sta, _ = calc_stat_gain_ev(
            104, extra_mg_sta, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
        )
        if is_mg_arch and pct_mult != 1.0:
            ev_mg_sta *= (1.0 + (pct_mult - 1.0) * 0.5)
        stat_ev += ev_mg_sta

    if is_mg_arch and mg_prof:
        extra_jump = float(mg_prof.get("extra_jump_add", 0.0))
        if extra_jump > 0.0:
            ev_jmp, _ = calc_stat_gain_ev(
                102, extra_jump, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
            )
            stat_ev += ev_jmp * pct_mult
        stat_ev += float(mg_prof.get("lucky_ev_bonus", 0.0)) + float(mg_prof.get("stack_option_ev", 0.0))

    # 街机驻留队友每人提供推荐/单维 +10 原始属性（统一终局边际口径，仅扣满上限溢出）+ 队友默契提升
    open_dim_cnt = sum(1 for k in range(101, 107) if props.get(k, 200) < prop_max.get(k, 1600))
    mate_unit_ev = round(10.0 * (open_dim_cnt / 6.0) + 1.5, 1)
    mate_ev = mates * mate_unit_ev
    # 前后期侧重：前2~3周纯单维固定直加无长期复利且易过早撞 1200 折半墙，与纯单维属性扭蛋共享同一折现口径
    if gid != 4:
        stat_ev *= calc_early_flat_stat_scale(state, strategy, price, orig_price, st_id=st_id)
    master_mg_ins = calc_blizzard_master_teammate_insurance_ev(
        state, source="minigame", tier_bucket=mg_bucket, strategy=strategy
    )
    total_ev = round(stat_ev + mate_ev + master_mg_ins, 1)

    disc_tag = f"折{price}金" if price < orig_price else f"{price}金"
    return total_ev, short_name, disc_tag


def estimate_blind_sunday_minigame_ev(
    state: dict,
    strategy: dict,
    disc_active: bool = False,
    *,
    budget: Optional[int] = None,
    keep_gold_fn=None,
):
    """
    精确估算周日未开牌 3 选 1 街机池的期望 EV：
    依据实机日志 weight_distribution = {简单: 45%, 普通: 30%, 困难: 25%} 且 6 维等概率随机出 3 台，
    按独立同分布 3 选 1 最大值精确分布 E[max(X1, X2, X3)] = Σ ev_i * (F_i^3 - F_{i-1}^3) 计算；
    - 不传 budget 时保持旧签名返回 float（向后兼容）；
    - 传入 budget 时，自动感知皆川(1017)降价、过滤买得起机台并按净收益做 O(K) 顺序统计量 CDF 差分，返回 (exp_ev, exp_cost)。
    """
    arch_k, _, _ = fast_strategy_archetype(strategy)
    mg_prof = calc_minigame_lineup_profile(state, strategy) if arch_k == "minigame" else None
    flat_disc = int(mg_prof.get("price_discount", 0)) if (mg_prof and budget is not None) else 0

    p1 = max(10, (30 if disc_active else 60) - flat_disc)
    p2 = max(15, (40 if disc_active else 80) - flat_disc)
    p3 = max(20, (50 if disc_active else 100) - flat_disc)
    tiers = (
        ((1, 7, 10, 19, 31, 34), p1, 0.45 / 6.0),
        ((2, 8, 11, 20, 32, 35), p2, 0.30 / 6.0),
        ((3, 9, 12, 21, 33, 36), p3, 0.25 / 6.0),
    )

    if budget is None:
        outcomes: list[tuple[float, float]] = []
        for gids, p_cost, prob in tiers:
            for gid_k in gids:
                ev_k = calc_minigame_dynamic_ev(gid_k, p_cost, 0, state, strategy, _mg_profile=mg_prof)[0]
                outcomes.append((ev_k, prob))
        outcomes.sort(key=lambda x: x[0])
        cdf_prev = 0.0
        exp_max = 0.0
        for ev_k, prob in outcomes:
            cdf_cur = min(1.0, cdf_prev + prob)
            exp_max += ev_k * (cdf_cur ** 3 - cdf_prev ** 3)
            cdf_prev = cdf_cur
        # 附带少量队友驻留期望 +3.2
        return round(exp_max + 3.2, 1)

    bud = max(0, int(budget))
    if bud < p1:
        return 0.0, 0.0

    # 预计算 3 档价格对应的边际金价机会成本（O(3) 而非 O(18)）
    kg_base = keep_gold_fn(bud) if keep_gold_fn is not None else None
    opp_by_price: dict[int, float] = {}
    for p_cost in (p1, p2, p3):
        if p_cost <= bud:
            if kg_base is not None:
                opp_by_price[p_cost] = kg_base - keep_gold_fn(bud - p_cost)
            else:
                opp_by_price[p_cost] = p_cost * 0.35

    ranked: list[tuple[float, float, float, float]] = []  # (net_k, ev_k, cost_k, prob)
    unafford_prob = 0.0
    for gids, p_cost, prob in tiers:
        if p_cost > bud:
            unafford_prob += prob * len(gids)
            continue
        opp_c = opp_by_price[p_cost]
        for gid_k in gids:
            ev_k = calc_minigame_dynamic_ev(gid_k, p_cost, 0, state, strategy, _mg_profile=mg_prof)[0]
            ranked.append((ev_k - opp_c, ev_k, float(p_cost), prob))

    if not ranked:
        return 0.0, 0.0

    ranked.sort(key=lambda x: x[0])
    cdf_prev = min(1.0, unafford_prob)
    exp_ev = 0.0
    exp_cost = 0.0
    for _, ev_k, cost_k, prob in ranked:
        cdf_cur = min(1.0, cdf_prev + prob)
        w_pick = (cdf_cur ** 3) - (cdf_prev ** 3)
        exp_ev += ev_k * w_pick
        exp_cost += cost_k * w_pick
        cdf_prev = cdf_cur

    p_any_afford = max(0.0, 1.0 - (min(1.0, unafford_prob) ** 3))
    return round(exp_ev + 3.2 * p_any_afford, 1), round(exp_cost, 1)


def calc_sunday_blind_gasha_ev(
    budget: int,
    state: dict,
    sunday_pivot: dict = None,
    gasha_discount: bool = False,
    *,
    _keep_gold_fn=None,
    strategy: Optional[dict] = None,
    _gasha_profile: Optional[dict] = None,
) -> dict:
    """
    基于 edu_team_building_data.weight_distribution (如场外升满后 {1:35, 2:30, 3:25, 4:9})，
    精确遍历周日 3 台扭蛋机 4^3 = 64 种档位组合，计算在给定金币预算 budget 下的：
    - 3选1最优机台期望 EV (machine_ev)
    - 含剩余金币留存价值 (calc_keep_gold_ev 分段饱和折现)、『周日明牌期权托底（若刷出普通蛋则改买高EV商店道具+轻度打工）』
      以及『凹上限神局期权溢价（保留 >=100/120 金进周日博取 82彩色笔记 / 100熟练暴涨+ / 30器材暴击++ 的上分位爆发价值）』的综合期望 (total_ev)
    """
    w = state.get("gasha_weights") or {1: 35, 2: 30, 3: 25, 4: 9}
    w_eff = {k: max(0.0, float(w.get(k, 0) or 0)) for k in (1, 2, 3, 4)}
    tot_w = sum(w_eff.values())
    if tot_w <= 0.0:
        w_eff = {1: 35.0, 2: 30.0, 3: 25.0, 4: 9.0}
        tot_w = 99.0
    probs = {k: w_eff[k] / tot_w for k in (1, 2, 3, 4)}

    rem_turns = get_remaining_trains(state)
    note_stat = state.get("note_stat_sum", 0)
    note_cap = state.get("note_cap_sum", 0)
    note_ev = max(195.0, note_stat * 1.15 + note_cap * 0.22) if (note_stat > 0 or note_cap > 0) else 215.0
    # 凹上限神局视角：前中期周日刷出彩蛋(120金)/金蛋(100金)/紫蛋(80金)时，玩家可挑走 82读笔记 / 30器材暴击++ / 33训练增强++ / 59&60周六补助 / Lv+2&+3升级包，
    # 其长期复利价值高于常规纯属性蛋；但溢价需克制校准，避免周日未开池盲盒期望虚高反杀周六眼前实锤 120 金彩蛋（如单维+100）！
    high_roll_t4 = 22.0 if rem_turns >= 14 else (14.0 if rem_turns >= 10 else (8.0 if rem_turns >= 4 else 0.0))
    high_roll_t3 = 12.0 if rem_turns >= 14 else (8.0 if rem_turns >= 10 else (3.0 if rem_turns >= 4 else 0.0))
    high_roll_t2 = 6.0 if rem_turns >= 14 else (3.0 if rem_turns >= 10 else 0.0)
    arch_k_bl, _, arch_g_mult = fast_strategy_archetype(strategy)
    gasha_prof_bl = None
    if arch_k_bl == "gacha":
        gasha_prof_bl = _gasha_profile if _gasha_profile is not None else calc_gacha_lineup_profile(state, strategy)
        arch_g_mult = round(1.0 + (float(gasha_prof_bl.get("stat_mult", 1.0)) - 1.0) * 0.85, 4)
    # 82 号彩蛋笔记在任何流派都保底 100% 原值，仅对非笔记扭蛋池按流派微调；
    # 雪原剧本下按 gasha_ppa[1..4] 仅放大纯属性期望基数（严禁放大 high_roll、#82/30052 笔记彩蛋与队友保险）；
    # 本局已出现/购入笔记彩蛋或已过剧本周末刷新窗口后，周日盲盒不再计入笔记溢价：
    # - 东部老剧本 (ch5)：第 5 周起周末（无论是否带野上）均不再刷 #82；
    # - 雪原新剧本 (ch6/ch7)：W1~W6 周末均会刷 30052（含 W5 周日 R35 与 W6 周日 R42），仅 W7 起排除。
    _wk_bl = min(7, (max(1, infer_exp_round(state)) - 1) // 7 + 1)
    _is_bliz_bl = is_blizzard_chapter(state)
    _bl_wk_cut = 7 if _is_bliz_bl else 5
    note_egg_done = is_note_egg_exhausted(state) or (_wk_bl >= _bl_wk_cut)
    # 零钱补助 (#58~60 / 30046~48) 仅在 W1~W2 刷新（181 局全库统计 W3~W7 严格 0/191）：
    # 雪原扭蛋流下按 W1~W2 窗口独立拆分补助期权，W3 起严格清零防中后期盲盒虚估（严守老剧本 ch5 与非扭蛋流零漂移）
    allowance_window_open = (_wk_bl <= 2)
    sub_t1_ev = 0.0
    sub_t2_ev = 0.0
    sub_t3_ev = 0.0
    if _is_bliz_bl and arch_k_bl == "gacha":
        if allowance_window_open:
            _miss_bl = calc_allowance_missing_ratio(state)
            if _miss_bl > 0.0:
                _wk_rem_sub_scale = 1.0 if _wk_bl == 1 else 0.85
                sub_t1_ev = round(6.5 * _miss_bl * _wk_rem_sub_scale, 1)
                sub_t2_ev = round(11.0 * _miss_bl * _wk_rem_sub_scale, 1)
                sub_t3_ev = round(16.0 * _miss_bl * _wk_rem_sub_scale, 1)
        else:
            # W3+ 零钱补助已移出奖池，从常规 high_roll_t2/t3 中剔除原本混计的 #59/#60 补助溢价
            high_roll_t2 = round(high_roll_t2 * 0.65, 1)
            high_roll_t3 = round(high_roll_t3 * 0.72, 1)
    g_ppa_mults = get_blizzard_blind_gasha_stat_mults(state)
    t4_stat_base = 112.0 * g_ppa_mults[4]
    if note_egg_done:
        tier4_ev = round((0.90 * t4_stat_base + 0.10 * 12.0 + 5.6 + high_roll_t4 * 0.7) * arch_g_mult, 1)
        tier4_norm_ev = tier4_ev
    else:
        tier4_ev = round(0.16 * note_ev + (0.74 * t4_stat_base + 0.10 * 12.0 + 5.6 + high_roll_t4) * arch_g_mult, 1)
        # 精确条件期望拆分（0.16 * note_ev + 0.84 * tier4_norm_ev == tier4_ev），保留买得起 120 金时唯独遇到 #82 改抽的真实 Jensen 期权价值
        tier4_norm_ev = round(((0.74 * t4_stat_base + 0.10 * 12.0 + 5.6 + high_roll_t4) / 0.84) * arch_g_mult, 1)

    c1, c2, c3, c4 = (30, 40, 50, 60) if gasha_discount else (60, 80, 100, 120)
    ins_b1 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=1, strategy=strategy), 1)
    ins_b2 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=2, strategy=strategy), 1)
    ins_b3 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=3, strategy=strategy), 1)
    ins_b4 = round(0.85 * calc_blizzard_master_teammate_insurance_ev(state, source="gasha_stat", tier_bucket=4, strategy=strategy), 1)
    tier_specs = {
        1: {"cost": c1, "ev": round(40.0 * g_ppa_mults[1] * arch_g_mult + ins_b1 + sub_t1_ev, 1), "is_note": False},
        2: {"cost": c2, "ev": round((62.0 * g_ppa_mults[2] + high_roll_t2) * arch_g_mult + ins_b2 + sub_t2_ev, 1), "is_note": False},
        3: {"cost": c3, "ev": round((90.0 * g_ppa_mults[3] + high_roll_t3) * arch_g_mult + ins_b3 + sub_t3_ev, 1), "is_note": False},
        4: {"cost": c4, "ev": round(tier4_norm_ev + ins_b4, 1), "is_note": False},
        5: {"cost": c4, "ev": round(note_ev, 1), "is_note": True},
    }
    probs_5 = {
        1: probs[1],
        2: probs[2],
        3: probs[3],
        4: probs[4] if note_egg_done else probs[4] * 0.84,
        5: 0.0 if note_egg_done else probs[4] * 0.16,
    }
    active_tiers = (1, 2, 3, 4) if note_egg_done else (1, 2, 3, 4, 5)
    state_after_82 = state if note_egg_done else {**state, "note_egg_bought": True}

    pivot_ev = float(sunday_pivot["sunday_ev"]) if sunday_pivot else 0.0
    after_gasha_shop = sunday_pivot.get("after_gasha_shop", {}) if sunday_pivot else {}
    base_end_ps = sunday_pivot.get("base_end_ps") if sunday_pivot else None
    piv_safe_floor = sunday_pivot.get("safe_ps_floor") if sunday_pivot else None

    if _keep_gold_fn is not None:
        keep_budget_ev = _keep_gold_fn(budget, note_egg_bought=False, end_ps=base_end_ps)
    else:
        keep_budget_ev = calc_keep_gold_ev(
            budget, state, is_final_single_weekend=False, end_ps=base_end_ps, safe_ps_floor=piv_safe_floor, strategy=strategy
        )

    # 预计算每档可执行时的总 EV / 机台 EV / 终态余金，避免在 5^3 循环内重复算 calc_keep_gold_ev
    tier_eval = {}
    for t in active_tiers:
        spec = tier_specs[t]
        if spec["cost"] <= budget:
            rem = budget - spec["cost"]
            is_note_t = bool(spec["is_note"])
            if _keep_gold_fn is not None:
                rem_keep_ev = _keep_gold_fn(rem, note_egg_bought=is_note_t, end_ps=base_end_ps)
            else:
                st_rem = state_after_82 if is_note_t else state
                rem_keep_ev = calc_keep_gold_ev(
                    rem, st_rem, is_final_single_weekend=False, end_ps=base_end_ps, safe_ps_floor=piv_safe_floor, strategy=strategy
                )
            extra_shop = after_gasha_shop.get(rem)
            if extra_shop:
                after_end_ps = extra_shop.get("end_ps", base_end_ps)
                if _keep_gold_fn is not None:
                    after_shop_keep = _keep_gold_fn(
                        rem - extra_shop["cost"], note_egg_bought=is_note_t, end_ps=after_end_ps
                    )
                else:
                    st_rem = state_after_82 if is_note_t else state
                    after_shop_keep = calc_keep_gold_ev(
                        rem - extra_shop["cost"],
                        st_rem,
                        is_final_single_weekend=False,
                        end_ps=after_end_ps,
                        safe_ps_floor=piv_safe_floor,
                        strategy=strategy,
                    )
                shop_net = extra_shop["ev"] - (rem_keep_ev - after_shop_keep)
            else:
                shop_net = 0.0
            cand_tot = spec["ev"] + rem_keep_ev + max(0.0, shop_net)
            cand_rem = rem - (extra_shop["cost"] if extra_shop and shop_net > 0 else 0)
            # 扭蛋流羽濑川/春澄连抽净增：仅使用买完商店后的真实余钱 cand_rem，严守 #82 120 金底仓绝不双花
            if gasha_prof_bl and gasha_prof_bl.get("chain_probs") and cand_rem > 0:
                ch_ev_t, ch_cost_t = eval_gacha_chain_addon(
                    cand_rem,
                    state,
                    strategy,
                    _keep_gold_fn,
                    gasha_prof_bl,
                    gasha_disc=gasha_discount,
                    note_egg_bought=(is_note_t or note_egg_done),
                    is_sunday=True,
                )
                if ch_ev_t > 0.0 and ch_cost_t > 0.0:
                    ch_cost_i = min(cand_rem, int(round(ch_cost_t)))
                    if _keep_gold_fn is not None:
                        kg_before_ch = _keep_gold_fn(cand_rem, note_egg_bought=is_note_t, end_ps=base_end_ps)
                        kg_after_ch = _keep_gold_fn(cand_rem - ch_cost_i, note_egg_bought=is_note_t, end_ps=base_end_ps)
                    else:
                        st_rem_c = state_after_82 if is_note_t else state
                        kg_before_ch = calc_keep_gold_ev(
                            cand_rem, st_rem_c, is_final_single_weekend=False, end_ps=base_end_ps, safe_ps_floor=piv_safe_floor, strategy=strategy
                        )
                        kg_after_ch = calc_keep_gold_ev(
                            cand_rem - ch_cost_i, st_rem_c, is_final_single_weekend=False, end_ps=base_end_ps, safe_ps_floor=piv_safe_floor, strategy=strategy
                        )
                    chain_net_t = ch_ev_t - (kg_before_ch - kg_after_ch)
                    if chain_net_t > 0.0:
                        cand_tot += chain_net_t
                        cand_rem -= ch_cost_i
            tier_eval[t] = (cand_tot, spec["ev"], cand_rem)
        else:
            tier_eval[t] = (-1e9, 0.0, budget)

    base_comb_tot = max(keep_budget_ev, pivot_ev)
    base_used_pivot = pivot_ev > keep_budget_ev
    above_tiers = [
        (tier_eval[t][0], tier_eval[t][1], tier_eval[t][2], probs_5[t])
        for t in active_tiers
        if probs_5[t] > 0.0 and tier_eval[t][0] > base_comb_tot
    ]
    above_tots = [x[0] for x in above_tiers]

    if len(above_tots) == len(set(above_tots)):
        # O(K) 精确顺序统计量 CDF 差分（3 台独立同分布取最大者，数学上 100% 恒等于 5^3 穷举）
        p_base = sum(probs_5[t] for t in active_tiers if probs_5[t] > 0.0 and tier_eval[t][0] <= base_comb_tot)
        p_base3 = p_base * p_base * p_base
        exp_total = p_base3 * base_comb_tot
        exp_machine_ev = 0.0
        exp_left_gold = p_base3 * budget
        pivot_prob = p_base3 if base_used_pivot else 0.0
        cum_p = p_base
        cum_p3 = p_base3
        above_tiers.sort(key=lambda x: x[0])
        for cand_tot, cand_m, cand_r, pt in above_tiers:
            nxt_p = cum_p + pt
            nxt_p3 = nxt_p * nxt_p * nxt_p
            win_p = nxt_p3 - cum_p3
            exp_total += win_p * cand_tot
            exp_machine_ev += win_p * cand_m
            exp_left_gold += win_p * cand_r
            cum_p = nxt_p
            cum_p3 = nxt_p3
    else:
        exp_total = 0.0
        exp_machine_ev = 0.0
        exp_left_gold = 0.0
        pivot_prob = 0.0

        for t1 in active_tiers:
            p1 = probs_5[t1]
            if p1 <= 0:
                continue
            for t2 in active_tiers:
                p2 = probs_5[t2]
                if p2 <= 0:
                    continue
                p12 = p1 * p2
                for t3 in active_tiers:
                    p3 = probs_5[t3]
                    if p3 <= 0:
                        continue
                    p_comb = p12 * p3
                    best_comb_tot = base_comb_tot
                    used_pivot = base_used_pivot
                    best_m_ev = 0.0
                    best_rem = budget
                    for t in (t1, t2, t3):
                        cand_tot, cand_m, cand_r = tier_eval[t]
                        if cand_tot > best_comb_tot:
                            best_comb_tot = cand_tot
                            best_m_ev = cand_m
                            best_rem = cand_r
                            used_pivot = False
                    if used_pivot:
                        pivot_prob += p_comb
                    exp_total += p_comb * best_comb_tot
                    exp_machine_ev += p_comb * best_m_ev
                    exp_left_gold += p_comb * best_rem

    p4 = probs[4]
    p_rainbow_pct = round((1.0 - (1.0 - p4) ** 3) * 100.0, 1) if budget >= c4 else 0.0
    return {
        "total_ev": round(exp_total, 1),
        "machine_ev": round(exp_machine_ev, 1),
        "left_gold": round(exp_left_gold, 0),
        "p_rainbow_pct": p_rainbow_pct,
        "tier4_ev": tier4_ev,
        "pivot_prob_pct": round(pivot_prob * 100.0, 0),
    }


def evaluate_waka_divination_refresh(
    state: dict,
    strategy: Optional[dict],
    scored_gashapon: list[dict],
    keep_gold_ev,
    gasha_profile: Optional[dict] = None,
    *,
    gasha_disc: bool = False,
    is_continue: bool = False,
    is_pool_stale: bool = False,
    is_final_single_weekend: bool = False,
) -> Optional[dict]:
    """
    1036 和歌初咲（文班）「转运 / 占卜刷新扭蛋货架」决策估值器：
    - 机制真值（docs/verified_mechanics.md 12/3 官方公告核销）：
      * 第 2 / 3 / 5 周各获得 1 次免费刷新扭蛋货架机会，最多保留 1 次（W2 末不刷进 W3 会溢出，W4 末不刷进 W5 会溢出）；
      * 2★ 命定：刷新后首次购买扭蛋必升级为超增强款；
    - 零花钱 360 满弹药权重：手握高现金（≥ gold_benchmark - 20，羽濑川队即 ≥ 340~360 金）且当前池无高 EV 蛋时，
      花钱转扭蛋的机会成本处于低位、刷新重 roll 池 + 2★ 超增强首购期望大幅拉高，果断建议占卜刷新；
    - 硬保护：当前池已有买得起的 #82/#1082/#11082 笔记继承彩蛋时严禁建议刷新。
    """
    _, lineup_set, _, _has_hk, _, _ = build_lineup_talent_readers(state)
    if 1036 not in lineup_set:
        return None
    exp_r = infer_exp_round(state)
    week_no = min(7, max(1, (exp_r - 1) // 7 + 1))
    if week_no < 2:
        return None
    if bool(state.get("gasha_refreshed_in_session")) or int(state.get("gasha_refresh_cnt", 0) or 0) > 0:
        return None
    # 优先尊重服务端权威剩余次数 group_refresh_count（0/1）；无字段时按 W2/W3/W5 各发 1 次（上限留 1）精确递推库存
    grp_rf_cnt = state.get("gasha_group_refresh_cnt")
    if grp_rf_cnt is not None and int(grp_rf_cnt) <= 0:
        return None
    used_wks = set(int(w) for w in (state.get("waka_refresh_used_weeks") or set()) if w)
    if grp_rf_cnt is None:
        avail_charges = 0
        for w_sim in range(1, week_no + 1):
            if w_sim in (2, 3, 5):
                avail_charges = min(1, avail_charges + 1)
            if w_sim in used_wks and avail_charges > 0:
                avail_charges -= 1
        if avail_charges <= 0:
            return None

    gold = int(state.get("gold", 0) or 0)
    refresh_price = int(state.get("gasha_refresh_price", 0) or 0)
    min_egg_p = 30 if gasha_disc else 50
    if gold < refresh_price + min_egg_p:
        return None

    prof = gasha_profile if isinstance(gasha_profile, dict) else calc_gacha_lineup_profile(state, strategy)
    has_waka_s2 = bool(prof.get("has_waka_s2")) or _has_hk(1036, 2)
    gold_bench = int(prof.get("gold_benchmark", 360) or 360)
    high_ammo = gold >= max(240, gold_bench - 20)

    # 护城河：当前明牌池已有买得起的笔记继承彩蛋（82/1082/11082），或 W1~W5 2★和歌下有买得起的 #10151 预支金蛋时绝不建议洗掉
    if not is_pool_stale and any(
        is_note_egg_cfg_id(int(g.get("cfg_id", 0) or 0), state) and gold >= int(g.get("price", 0) or 0)
        for g in (scored_gashapon or [])
    ):
        return {
            "available": True,
            "recommend": False,
            "gain_ev": 0.0,
            "threshold": 999.0,
            "high_ammo": high_ammo,
            "gold_bench": gold_bench,
            "urgency": "",
            "reason": "当前池已有笔记继承彩蛋，直接买勿刷新",
            "short_text": "",
        }
    if (
        not is_pool_stale
        and has_waka_s2
        and week_no <= 5
        and any(
            normalize_gashapon_cfg_id(int(g.get("cfg_id", 0) or 0))[0] == 10151
            and gold >= int(g.get("price", 0) or 0)
            for g in (scored_gashapon or [])
        )
    ):
        return {
            "available": True,
            "recommend": False,
            "gain_ev": 0.0,
            "threshold": 999.0,
            "high_ammo": high_ammo,
            "gold_bench": gold_bench,
            "urgency": "",
            "reason": "当前池已有2★和歌必升级预支零花钱神蛋，直接买勿刷新",
            "short_text": "",
        }

    # 1. 计算点文班占卜刷新后的期望总 EV（基于实时 gasha_weights 与当前可用现金）
    bud_after_rf = max(0, gold - refresh_price)
    blind_rf = calc_sunday_blind_gasha_ev(
        bud_after_rf,
        state,
        None,
        gasha_discount=gasha_disc,
        _keep_gold_fn=keep_gold_ev,
        strategy=strategy,
        _gasha_profile=(prof if prof.get("stat_mult", 1.0) > 1.0 or prof.get("chain_probs") else None),
    )
    refresh_exp_tot = float(blind_rf.get("total_ev", keep_gold_ev(bud_after_rf)))
    if has_waka_s2:
        # 2★ 命定：刷新后首购必升超增强款（相对 50% 占星均值额外增幅约 +24% 机台 EV，封顶 +40 EV）
        blind_m_ev = float(blind_rf.get("machine_ev", 0.0))
        refresh_exp_tot += min(40.0, round(blind_m_ev * 0.24, 1))
    refresh_exp_tot = round(refresh_exp_tot, 1)

    # 2. 结合第 2/3/5 周发 1 次（上限保留 1 次）的溢出规律与 360 金满弹药权重标定使用门槛
    is_bliz_ch6_w5 = bool(
        week_no == 5 and is_blizzard_chapter(state) and int(state.get("chapter_cfg_id", 7) or 7) == 6
    )
    urgency = ""
    if is_final_single_weekend or week_no >= 7:
        thresh = 2.0
        urgency = "毕业末动"
    elif week_no == 2:
        thresh = 3.0 if high_ammo else 6.0
        urgency = "W3将补发·不用会溢出"
    elif week_no == 4:
        thresh = 3.0 if high_ammo else 6.0
        urgency = "W5将补发·不用会溢出"
    elif week_no == 6:
        thresh = 6.0 if high_ammo else 12.0
        urgency = "冲刺窗口"
    elif week_no == 3:
        _blz_blds_w3 = state.get("building_levels_by_mat") or {}
        _camp_lv_w3 = int(_blz_blds_w3.get(21, 0) or 0) if (21 in _blz_blds_w3) else 0
        if is_blizzard_chapter(state) and 0 < _camp_lv_w3 < 6:
            # 雪原 W3 刷新券不会溢出（下次补发在 W5），营舍未达 Lv6 跨建筑联动节点前抬高刷新门槛，留至 Lv6 爆发再刷
            thresh = 45.0 if high_ammo else 60.0
            urgency = "留至营舍Lv6联动再刷更赚"
        else:
            thresh = 10.0 if high_ammo else 18.0
    else:  # W5
        if is_bliz_ch6_w5:
            # 雪原大师 ch6 W5 刷新券可完整保留至 W6（营舍 Lv9~10 gPPA=55%~70% + 雪灯祭/野上 R40~R42 连抽），仅极端收益差才在 W5 提前交掉
            thresh = 85.0 if high_ammo else 95.0
            urgency = "留至W6雪灯祭/满级营舍再刷更赚"
        else:
            thresh = 12.0 if high_ammo else 22.0
    if week_no in used_wks:
        thresh = max(thresh, 14.0)

    # 3. 若处于连抽旧池过期态（日志暂未吐新 3 颗），按现金/溢出给出软提醒（点刷新还会顺带同步明牌）
    if is_pool_stale:
        recommend_stale = (
            False
            if is_bliz_ch6_w5
            else bool(high_ammo or urgency in ("W3将补发·不用会溢出", "W5将补发·不用会溢出", "毕业末动"))
        )
        ammo_s = f"满弹药{gold}金(≥{gold_bench})" if high_ammo else f"余{gold}金"
        urg_s = f"·{urgency}" if urgency else ""
        s2_s = "·2★首购必超增强" if has_waka_s2 else ""
        txt = f"🔮 若当前池偏弱，可点和歌占卜刷新（{ammo_s}{urg_s}{s2_s}，刷新后自动同步精确三选一）"
        return {
            "available": True,
            "recommend": recommend_stale,
            "gain_ev": 0.0,
            "threshold": thresh,
            "high_ammo": high_ammo,
            "gold_bench": gold_bench,
            "urgency": urgency,
            "reason": txt,
            "short_text": f"🔮和歌占卜刷新可用({ammo_s}{urg_s})",
        }

    # 4. 明牌三选一：精确对比「不刷新买当前最优蛋/停手」vs「点和歌占卜刷新」
    is_wd_nogami_rf = (int(state.get("round_type", 2) or 2) == 1) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
    base_kg = float(keep_gold_ev(gold))
    cur_best_tot = base_kg
    best_cur_item = None
    for g in (scored_gashapon or []):
        p_g = int(g.get("price", 0) or 0)
        if gold < p_g:
            continue
        g_inst = int(g.get("instant_gold", 0) or 0)
        rem_g = gold - p_g + g_inst
        note_o = True if (is_note_egg_cfg_id(int(g.get("cfg_id", 0) or 0), state) or is_note_egg_exhausted(state)) else None
        kg_aft = float(keep_gold_ev(rem_g, note_egg_bought=note_o))
        ch_net = 0.0
        if prof.get("chain_probs") and rem_g > 0:
            ce, cc = eval_gacha_chain_addon(
                rem_g,
                state,
                strategy,
                keep_gold_ev,
                prof,
                gasha_disc=gasha_disc,
                note_egg_bought=note_o,
                is_sunday=(not is_wd_nogami_rf),
            )
            cci = min(rem_g, int(round(cc)))
            if ce > 0.0 and cci > 0:
                kg_d = kg_aft - float(keep_gold_ev(max(0, rem_g - cci), note_egg_bought=note_o))
                ch_net = max(0.0, ce - kg_d)
        tot_g = float(g.get("ev", 0.0)) + ch_net + kg_aft
        if tot_g > cur_best_tot:
            cur_best_tot = tot_g
            best_cur_item = g

    gain_ev = round(refresh_exp_tot - cur_best_tot, 1)
    best_p = int((best_cur_item or {}).get("price", 0) or 0)
    is_weak_pool = (best_cur_item is None) or (best_p <= 80 and float((best_cur_item or {}).get("net_ev", 0.0)) < 38.0)
    recommend = bool(
        gain_ev >= thresh
        or ((not is_bliz_ch6_w5) and high_ammo and is_weak_pool and gain_ev >= max(0.0, thresh - 8.0))
    )

    ammo_s = f"满弹药{gold}金" if high_ammo else f"{gold}金"
    urg_s = f"·{urgency}" if urgency else ""
    s2_s = "·2★必升超增强" if has_waka_s2 else ""
    if recommend:
        reason = f"🔮 建议和歌(文班)占卜刷新（期望+{max(0.0, gain_ev):.0f} EV · {ammo_s}{urg_s}{s2_s}）"
        short_text = f"🔮建议和歌占卜刷新(+{max(0.0, gain_ev):.0f} EV{urg_s})"
    elif is_bliz_ch6_w5:
        reason = f"留至W6雪灯祭/满级营舍再刷更赚（当前刷新差值{gain_ev:+.0f} EV < {thresh:.0f}）"
        short_text = ""
    else:
        reason = f"当前池已够强，可保留和歌占卜刷新（刷新差值{gain_ev:+.0f} EV）"
        short_text = ""

    return {
        "available": True,
        "recommend": recommend,
        "gain_ev": gain_ev,
        "threshold": thresh,
        "high_ammo": high_ammo,
        "gold_bench": gold_bench,
        "urgency": urgency,
        "reason": reason,
        "short_text": short_text,
    }
