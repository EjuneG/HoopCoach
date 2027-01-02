#!/usr/bin/env python3
"""
ev/keep_gold.py — 留金机会成本（含 ch6 雪灯路径）与阵容流派判定（DAG L4）。
"""

from __future__ import annotations

from typing import Optional

from coach_catalogs import (
    BLIZZARD_BUILDING_UPGRADE_REWARDS,
    BLIZZARD_LAMP_3STAR_GIFTS,
    CHARACTER_DB,
    get_char_short_name,
    get_strategy_meta,
)
from edu_state_machine import infer_exp_round, is_blizzard_chapter

from .primitives import (
    get_active_gold_hold_task,
    get_blizzard_building_lv,
    get_blizzard_lamp_info,
    get_blizzard_store_eff_ppa,
    get_effective_season_enhance_total_lv,
    has_next_week_note_egg_window,
    is_ryuguji_650_gold_task,
)
from .strategy import (
    build_lineup_talent_readers,
    calc_gacha_lineup_profile,
    calc_minigame_lineup_profile,
    calc_store_lineup_mult,
    fast_strategy_archetype,
    get_default_strategy,
    get_passive_sat_allowance,
    infer_lineup_archetype,
    resolve_turn_strategy,
)
from .stamina import get_upcoming_schedule_context, is_ch6_snow_lantern_reachable


def eval_keep_gold_pw4(
    g: float,
    c0: float,
    c1: float,
    c2: float,
    r0: float,
    r1: float,
    r2: float,
    r3: float,
    pot_reserve: float = 0.0,
) -> float:
    """
    计算四段凹折线留金价值；当传入低体药费挤出量 pot_reserve > 0 时，将第一段底仓右移至 c0' = c0 + pot_reserve
    并减去常数偏移 Δ = F_shift(c0') - F_base(c0')：
    - 对 g >= c0' 且 c0' <= c1：精确与基准曲线重合（钱够买下周药且不跌穿 120 金底仓，零惩罚）；
    - 对 g < c0'：平滑扣减 (r0 - r1) * min(pot_reserve, c0' - g)（低体且低金被下周药费挤穿 120 金底仓）；
    - 关于 g 严格单调递增、全局严格凹（常数平移不改导数与二阶差分）、整数网格零离散锯齿；
    - 关于 end_ps 单调非减（绝不奖励低体）。
    """
    def _pw4(x: float, k0: float, k1: float, k2: float) -> float:
        g0 = min(x, k0)
        g1 = max(0.0, min(x, k1) - k0)
        g2 = max(0.0, min(x, k2) - k1)
        g3 = max(0.0, x - max(k2, k1))
        return g0 * r0 + g1 * r1 + g2 * r2 + g3 * r3

    if pot_reserve <= 0.0 or c0 <= 0.0 or r0 <= r1:
        return round(_pw4(g, c0, c1, c2), 2)
    c0_eff = c0 + pot_reserve
    c1_eff = max(c1, c0_eff)
    c2_eff = max(c2, c1_eff)
    shift_offset = _pw4(c0_eff, c0_eff, c1_eff, c2_eff) - _pw4(c0_eff, c0, c1, c2)
    return round(_pw4(g, c0_eff, c1_eff, c2_eff) - shift_offset, 2)


def extract_ch6_store_keep_gold_meta(state: dict, strategy: Optional[dict]) -> tuple[float, float, bool]:
    """提取雪原大师 ch6 商店流留金动态乘区与岚山扩仓元数据（供 W1~W6 预计算与回退路径共用，确保比特一致）。"""
    _, lineup_st, _, has_hk_st, _, _ = build_lineup_talent_readers(state)
    store_mult = float(calc_store_lineup_mult(state, strategy, item_tier="mid"))
    if 1019 in lineup_st:
        # 2026-12-27 物理校准：名雪固定折价 -20/-25/-30 金覆盖 60/100/130 金商品的实机加权篮子折价乘数
        store_disc = 1.55 if has_hk_st(1019, 2) else (1.42 if has_hk_st(1019, 1) else 1.30)
    else:
        store_disc = 1.0
    has_arashi = (1041 in lineup_st)
    return store_mult, store_disc, has_arashi


def _estimate_ch6_tr_diner_gold_deduct(diner_lv: int, week_no: int, lamp_3star: bool) -> float:
    """
    估算雪原大师 ch6 训练流 W1~W4 到 W6 前大概率兑现的餐车升级直奖 + 3★ 馈赠折抵额（用于适度左移 c1/c2 溢仓门槛）：
    - 仅统计 W6 前保守可达的 Lv.1~6 直奖（含 3★ Lv.3/6 馈赠 +50/+100）及 Lv.7 半概率预期；
    - 按周次严格单调递减折减并封顶（W1/W2 50% 上限 120 金 >= W3 40% 上限 95 金 >= W4 25% 上限 60 金 >= W5 0），
      代数保证固定餐车等级下 W1/W2 <= W3 <= W4 <= W5 零跨周仓位倒挂；
    - 仅作用于训练流，严禁影响商店流/扭蛋流/小游戏流及 120 金笔记底仓 c0。
    """
    if week_no not in (1, 2, 3, 4):
        return 0.0
    cur_lv = max(0, int(diner_lv or 0))
    diner_tbl = BLIZZARD_BUILDING_UPGRADE_REWARDS.get("diner") or {}
    gift_tbl = BLIZZARD_LAMP_3STAR_GIFTS.get("diner") or {}
    lamp_scale = 1.0 if lamp_3star else (1.0 / 1.2)
    rem_gold = 0.0
    for lv in range(cur_lv + 1, 7):
        rew = diner_tbl.get(lv)
        g_rew = float(rew.get("gold", 0) if isinstance(rew, dict) else 24)
        rem_gold += g_rew * lamp_scale
        if lamp_3star:
            gift = gift_tbl.get(lv)
            if isinstance(gift, dict) and gift.get("gold"):
                rem_gold += float(gift["gold"])
    if rem_gold <= 0.0:
        return 0.0
    if week_no in (1, 2):
        ded = min(120.0, rem_gold * 0.50)
    elif week_no == 3:
        ded = min(80.0, rem_gold * 0.20)
    else:
        ded = min(50.0, rem_gold * 0.15)
    return float(int(round(ded)))


def calc_ch6_snow_lantern_keep_gold_ev(
    g: float,
    *,
    week_no: int,
    arch_key: str,
    arch_gold_mult: float,
    sat_allow: float,
    need_120: float,
    note_egg_done: bool,
    pot_reserve: float,
    high_sat_printer: bool,
    fest_reachable: bool,
    witch_active: bool,
    sppa_b2: int,
    ammo_cap: float = 240.0,
    deep_cap_w14: float = 240.0,
    deep_cap_w5: float = 240.0,
    high_mult_eng: bool = False,
    store_lineup_mult: float = 1.0,
    store_disc_mult: float = 1.0,
    has_arashiyama: bool = False,
    store_extra_effect_pct: int = 0,
    diner_lv: int = 0,
    lamp_3star: bool = False,
    use_w3_store_slope_for_w12: bool = False,
    playoff_bonus_per_match: float = 0.0,
) -> Optional[float]:
    """
    雪原大师 ch6 雪灯祭跨周留金四段凹折线（全部经 _eval_keep_gold_pw4 与两位小数斜率构造，确保全局单调且整数网格严格凹）：
    1) W5 (week_no == 5, 雪灯祭可达)：R36 暴风雪 +0 金且触发 R36~R42 三系 PPA +30%，首段核心弹药仓 (0~360 金)
       锚定次日 W6 紫书+/专属+ 效率 (100+exp_w6_ppa)/250 (r1 ∈ [0.58, 0.64])，稳拦过 1200 的 W5 130 金 秘籍++
       (0.554 / 叠 eff66 0.608) 以及蓝/紫书，同时在中段溢仓泄洪区 (360~600 金, r2 ∈ [0.50, 0.54]) 与短板双倍维
       (1.108) 精准放行 ++ 大件防爆仓；
    2) W4 (week_no == 4, 雪灯祭可达)：对齐 W5 雪灯祭前瞻下界，防止餐车早升 Lv5 (PPA>=20%) 提前开闸漏买 45~100 金普/紫书；
    2B) W1~W3 (week_no in (1, 2, 3), 雪灯祭可达)：紧跟 W4 前瞻下界温和折现（W3 折 0.02，W1/W2 共享再折 0.02 避免 W1 周五 vs W2 周一断层），
        消除餐车早升或营舍 Lv.6 (+18% 商店 PPA) 提前触发 bliz_max_sppa>=20% 时回落老剧本 ch5 低斜率 (0.18~0.22)，
        导致温泉前夕 R21 与 W4 R28 3× 倒挂疯狂清仓的问题；
    3) W6 (week_no == 6, 雪灯祭生效中)：反映 R43 进入决赛周失去 +30% 雪灯祭 PPA 的真实回落；
       - 非商店流保留 0~80 金买药缓冲后下调至 W7 真实无祭 PPA 水平，鼓励在 R41/R42 黄金窗吃干抹净；
       - 商店流对齐 _calc_blizzard_store_ppa_delta_ev 与 calc_store_lineup_mult 的 W7 真实无祭 PPA、阵容乘区、
         名雪折价与岚山双店 12 补货槽容量扩容，同时以 0.24*(1+base_w7_ppa/100) < 0.30*(1+sppa_b2/100)
         严格保证 r0/r1 低于 W6 当期货架高优属性书，先买空 W6 商店再留金进 W7 绝不倒挂。
    """
    # 商店流名雪减价反向缩放系数：减价越多，买空同样货架所需实付总金越少
    # （无名雪 1.00 / 0★ 0.837 / 1★ 0.786 / 2★ 0.737；对齐 Blood Phase 2 全 6 周精确 DP 满仓边界）
    st_pay_scale = 1.0 / (1.0 + 0.65 * max(0.0, float(store_disc_mult or 1.0) - 1.0))

    # 1B. W6 -> 进 W7 (R43 立刻失 -30% 雪灯祭 PPA；商店流无论是否开雪灯祭均保留 W7 阵容动态乘区与岚山扩仓)
    if week_no == 6 and (witch_active or arch_key == "store"):
        if g <= 0.0:
            return 0.0
        # W7 固定 3 场决赛 R43(70) + R45/R47(70 + 强化>=150 附加赛虚张声势 +40/场) + R48 周六补助
        passive_w7 = 210.0 + 2.0 * max(0.0, float(playoff_bonus_per_match or 0.0)) + sat_allow
        base_w7_ppa = max(0, int(sppa_b2) - 30) if witch_active else min(55, max(0, int(sppa_b2)))
        ppa_adj = min(0.04, max(0.0, round(base_w7_ppa * 0.0012, 2)))
        c0 = 80.0
        if arch_key == "store":
            has_nayuki_w6 = float(store_disc_mult or 1.0) > 1.05
            # 2026-12-31 W6 满仓校准（19 局 ch6 2★名雪+0★岚山完赛分布：demand_w7 均值 1212.6 / 中位 1240，
            # net_w7 中位 855 / P75 956）：c2_gross=1650*st_pay_scale (N2=1216) 精准锚定 W7 均值毛需求，
            # 扣 passive_w7=320 后 c1=535 保底、c2=896 泄洪，r2 收柔至 0.70*r1 释放高加成街机且 0 误伤低金局
            c1_gross = round((1160.0 if has_arashiyama else 780.0) * st_pay_scale)
            c2_gross = round((1650.0 if has_arashiyama else 1120.0) * st_pay_scale)
            c1 = max(c0, float(c1_gross) - passive_w7)
            c2 = max(c1, float(c2_gross) - passive_w7)
            eff_mult_w7 = max(1.0, float(store_lineup_mult or 1.0)) * max(1.0, float(store_disc_mult or 1.0))
            ext_mult_w7 = 1.0 + max(0, int(store_extra_effect_pct or 0)) / 100.0
            r1_cap_w6 = 1.06 if has_nayuki_w6 else 0.88
            r0_cap_w6 = 1.10 if has_nayuki_w6 else 0.92
            dyn_r1 = round(0.32 * (1.0 + base_w7_ppa / 100.0) * ext_mult_w7 * eff_mult_w7, 2)
            r1 = min(r1_cap_w6, max(round(0.44 + ppa_adj, 2), dyn_r1))
            r0 = min(r0_cap_w6, max(r1, round(r1 + 0.04, 2)))
            r2 = min(r1, max(round(0.36 + ppa_adj, 2), round(r1 * 0.70, 2)))
            r3 = min(r2, 0.08)
        elif arch_key == "gacha":
            c1 = max(c0, 460.0 - passive_w7)
            c2 = max(c1, 780.0 - passive_w7)
            r0 = round(0.40 + ppa_adj * 0.5, 2)
            r1 = round(0.36 + ppa_adj, 2)
            r2 = round(0.30 + ppa_adj, 2)
            r3 = round(0.18 + ppa_adj, 2)
        else:  # training / minigame
            c1 = max(c0, 440.0 - passive_w7)
            c2 = max(c1, 760.0 - passive_w7)
            r0 = round(0.38 + ppa_adj * 0.5, 2)
            r1 = round(0.34 + ppa_adj, 2)
            r2 = round(0.28 + ppa_adj, 2)
            r3 = round(0.16 + ppa_adj, 2)
        r0 = max(r0, r1)
        r1 = max(r1, r2)
        r2 = max(r2, r3)
        return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3)

    if week_no not in (1, 2, 3, 4, 5):
        return None

    sat_printer_eff = bool(high_sat_printer or (week_no in (1, 2, 3) and sat_allow >= 80.0))
    # 四流派高额印钞机 (sat_allow >= 80) 统一采用温和 50% 封顶折抵，彻底杜绝 +140 金周补助 (492/502)
    # 100% 全额砸穿核心弹药仓（训练/小游戏上限 80 金，商店流上限 120 金，扭蛋流上限 140 金）
    sat_deduct_tr = float(int(round(min(80.0, sat_allow * 0.5)))) if sat_printer_eff else 0.0
    sat_deduct_mg = sat_deduct_tr
    sat_deduct_st = float(int(round(min(120.0, sat_allow * 0.5)))) if sat_printer_eff else 0.0
    has_note_floor = (not note_egg_done) and (need_120 > 0.0)
    pr_eff = 0.0 if (note_egg_done or sat_printer_eff or need_120 <= 0.0) else pot_reserve

    # 1D. W5 无雪灯祭（fest_reachable=False，非扭蛋/非商店流）：
    # 大师 ch6 在 R36 暴风雪无 +70 比赛金，且后续仍有 W6 商店 + W6 周末街机/扭蛋 + W7 双店 (store 14+23)；
    # 商店流将动态乘区与雪灯祭 +30% 解耦（走下方统一动态路径仅扣去 +30% 祭溢价，绝不清零名雪/羽田/白神/岚山乘区）。
    if week_no == 5 and (not fest_reachable) and arch_key not in ("gacha", "store"):
        if arch_key == "minigame":
            c0_base = max(0.0, 120.0 - sat_deduct_mg)
            c0 = max(need_120, c0_base) if has_note_floor else c0_base
            c1 = max(c0 + 120.0, 280.0 - sat_deduct_mg)
            c2 = max(c1 + 240.0, 620.0 - sat_deduct_mg)
            r0 = 0.82 if has_note_floor else 0.50
            return eval_keep_gold_pw4(g, c0, c1, c2, r0, 0.44, 0.37, 0.23, pot_reserve=pr_eff)
        # training 无雪灯祭 W5 锚定（严格 >= W6 的 0.40/0.35/0.22，同时显著低于雪灯祭可达的 0.52/0.46/0.26）
        c0_base = max(0.0, 120.0 - sat_deduct_tr)
        c0 = max(need_120, c0_base) if has_note_floor else c0_base
        c1 = max(c0 + 120.0, 260.0 - sat_deduct_tr)
        c2 = max(c1 + 240.0, 600.0 - sat_deduct_tr)
        r0 = round((0.76 if has_note_floor else 0.50) * arch_gold_mult, 2)
        r1 = min(r0, round(0.42 * arch_gold_mult, 2))
        r2 = min(r1, round(0.36 * arch_gold_mult, 2))
        r3 = min(r2, round(0.22 * arch_gold_mult, 2))
        return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)

    if (not fest_reachable) and arch_key not in ("gacha", "store"):
        return None

    exp_w6_ppa = int(sppa_b2) + (30 if (fest_reachable and not witch_active) else 0)
    w6_purple_eff = (100.0 + exp_w6_ppa) / 250.0
    # 商店流与小游戏流继续沿用既有封顶基准（保证 Blood Phase 4 商店流与小游戏流 100% 比特零漂移）
    r1_w5_legacy = min(0.72, max(0.58, round(w6_purple_eff, 2)))
    # 2026-12-29 训练流 W5 防倒挂校准：当高餐车+物超所值使 sppa_b2>=48% 时，W5 当期 130 金 ++ 货单金效率为
    # (60/130)*(1+sppa_b2/100)（sppa=60% 时达 0.738/金），旧 0.72 硬封顶会被直接击穿导致 R35 清仓断粮；
    # 现取次日紫书+ 与 当期 ++ 货+0.05 的上包络并将上限放宽至 0.84/0.74，稳拦 W5 ++ 货留足 R36 雪灯祭弹药
    # （sppa<=20% 区间与原 0.58~0.60 保持一致；短板 <1200 双倍维 ~1.10+/金 与 >600 金溢仓仍精准放行）。
    w6_hi_eff_tr = max(w6_purple_eff, (60.0 / 130.0) * (100.0 + float(sppa_b2)) / 100.0 + 0.05)
    r1_w5_tr = min(0.84, max(0.58, round(w6_hi_eff_tr, 2)))
    # W5 中段弹药仓 (c1~c2)：sppa<=20% 维持 0.50 放行溢仓 0.554 ++ 书；高 sppa(如 48%+12%=60%) 时
    # 次日 W6 紫书+ 已达 0.76、++ 货达 0.88+，须随 sppa 光滑抬升至 0.75 防止「轻打工+100金」借 r2 套利连买 2 件 ++ 货砸穿现金
    r2_w5_floor_hi = round(0.50 + max(0.0, float(sppa_b2) - 20.0) * 0.0062, 2)
    r2_w5_tr = min(0.76, r1_w5_tr, max(0.50, round(r1_w5_tr - 0.10, 2), r2_w5_floor_hi))
    r3_w5_tr = 0.28
    has_nayuki_st = float(store_disc_mult or 1.0) > 1.05
    eff_mult_st = max(1.0, float(store_lineup_mult or 1.0)) * max(1.0, float(store_disc_mult or 1.0))
    ext_mult_st = 1.0 + max(0, int(store_extra_effect_pct or 0)) / 100.0
    # 商店流将动态阵容乘区（名雪/羽田/降旗/白神/岚山）与雪灯祭 +30% PPA 解耦：
    # - 雪灯祭可达时：预期 W6 PPA 至少 75%（餐车 45% + 雪灯祭 30%）；
    # - 无雪灯祭时：仅扣去雪灯祭 +30% 溢价（按无祭至少 45% 餐车 PPA 计价），严禁清零阵容动态乘区，
    #   且代数保证全网格无祭 W5 >= W6、W1<=W3<=W4<=W5，同时同状态下有祭 >= 无祭。
    exp_w6_ppa_st = max(exp_w6_ppa, 75) if fest_reachable else max(int(sppa_b2), 45)
    r1_stat_w5_st = (
        min(0.78, max(0.68, round(r1_w5_legacy + 0.06, 2)))
        if fest_reachable
        else min(0.64, max(0.52, round((100.0 + exp_w6_ppa_st) / 250.0, 2)))
    )
    r1_cap_w5_st = (1.10 if has_nayuki_st else 0.90) if fest_reachable else (1.06 if has_nayuki_st else 0.88)
    dyn_r1_w5_st = round(0.32 * (1.0 + exp_w6_ppa_st / 100.0) * ext_mult_st * eff_mult_st, 2)
    r1_w5_st = min(r1_cap_w5_st, max(r1_stat_w5_st, dyn_r1_w5_st))
    r2_w5_st = min(r1_w5_st, max(0.48 if not fest_reachable else 0.56, round(r1_w5_st - 0.10, 2), round(r1_w5_st * 0.86, 2)))
    r3_w5_st = min(r2_w5_st, max(0.10, round(r1_w5_st * 0.22, 2)))
    r0_w5_st_no_note = min(round(r1_cap_w5_st + 0.06, 2), max(r1_w5_st, round(r1_w5_st + 0.06, 2)))
    # 商店流全周共用药费流动底仓挤出（即使 #82 笔记已完成，低体进下周仍在 0~80 金区保护救命药流动性）
    pr_eff_st = 0.0 if sat_printer_eff else pot_reserve
    # 预先构造 W4 / W3 / W1~W2 顺阶斜率，代数锁死 W1/W2 <= W3 <= W4 <= W5 >= W6 零跨周倒挂
    # （W1/W2 保持温和确保 T0 笔记彩蛋 #82 与低价货架零拦货，W3 温泉前夕重点收窄消除急招重工输给百目鬼）
    r1_cap_w4_st = (1.04 if has_nayuki_st else 0.88) if fest_reachable else (1.02 if has_nayuki_st else 0.86)
    r1_w4_st = min(r1_cap_w4_st, r1_w5_st, max(round(r1_stat_w5_st - 0.02, 2), round(r1_w5_st * 0.94, 2)))
    r2_w4_st = min(r1_w4_st, r2_w5_st, max(0.46 if not fest_reachable else 0.54, round(r1_w4_st - 0.10, 2), round(r1_w4_st * 0.86, 2)))
    r3_w4_st = min(r2_w4_st, r3_w5_st, max(0.09, round(r3_w5_st * 0.92, 2)))
    r0_w4_st_no_note = min(r0_w5_st_no_note, max(r1_w4_st, round(r1_w4_st + 0.06, 2)))

    r1_cap_w3_st = (0.98 if has_nayuki_st else 0.85) if fest_reachable else (0.96 if has_nayuki_st else 0.83)
    r1_w3_st = min(r1_cap_w3_st, r1_w4_st, max(round(r1_stat_w5_st - 0.04, 2), round(r1_w5_st * 0.90, 2)))
    r2_w3_st = min(r1_w3_st, r2_w4_st, max(0.45 if not fest_reachable else 0.52, round(r1_w3_st - 0.10, 2), round(r1_w3_st * 0.86, 2)))
    r3_w3_st = min(r2_w3_st, r3_w4_st, max(0.08, round(r3_w5_st * 0.86, 2)))
    r0_w3_st_no_note = min(r0_w4_st_no_note, max(r1_w3_st, round(r1_w3_st + 0.06, 2)))

    r1_cap_w12_st = (0.80 if has_nayuki_st else 0.76) if fest_reachable else (0.78 if has_nayuki_st else 0.74)
    r1_w12_st = min(r1_cap_w12_st, r1_w3_st, max(round(r1_stat_w5_st - 0.06, 2), round(r1_w5_st * 0.74, 2)))
    r2_w12_st = min(r1_w12_st, r2_w3_st, max(0.44 if not fest_reachable else 0.50, round(r1_w12_st - 0.10, 2), round(r1_w12_st * 0.85, 2)))
    r3_w12_st = min(r2_w12_st, r3_w3_st, max(0.08, round(r3_w5_st * 0.80, 2)))
    r0_w12_st_no_note = min(r0_w3_st_no_note, max(r1_w12_st, round(r1_w12_st + 0.06, 2)))

    # 1A. W5 雪灯祭可达 -> 留金进 W6 黄金窗
    if week_no == 5:
        if arch_key == "store":
            # 与 W6->W7 动态乘区/名雪反向满仓缩放/岚山扩仓严格对齐：首段保底 80 金护住下周买药缓冲，
            # c1/c2/r0/r1/r2/r3 全空间严格 >= W6，彻底消除 W5 < W6 倒挂，超满仓尾段温和收敛。
            c0 = max(need_120, 80.0) if has_note_floor else 80.0
            c1_base = float(round((1240.0 if has_arashiyama else 820.0) * st_pay_scale))
            c2_base = float(round((1760.0 if has_arashiyama else 1160.0) * st_pay_scale))
            c1 = max(c0 + 120.0, c1_base - sat_deduct_st)
            c2 = max(c1 + (260.0 if has_arashiyama else 220.0), c2_base - sat_deduct_st)
            r1 = r1_w5_st
            r2 = r2_w5_st
            r3 = r3_w5_st
            r0 = max(1.14, round(r1 + 0.40, 2)) if has_note_floor else r0_w5_st_no_note
            return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff_st)
        if arch_key == "gacha":
            # 雪原大师 ch6 W5 扭蛋流：W6 营舍 Lv9~10 (gPPA 55%->70%) + 野上 R40+R41+R42 三天连抽真实消化 600~900+ 金
            # （无论是否进雪灯祭，仅对雪灯祭可达加 +0.04 溢价；高额每周补助只温和折抵仓位不砸穿斜率）
            sat_deduct_g5 = min(140.0, sat_allow * 0.5) if high_sat_printer else 0.0
            c0 = need_120 if has_note_floor else 0.0
            c1 = max(c0 + 160.0, ammo_cap + 60.0, 420.0 - sat_deduct_g5)
            c2 = max(c1 + 260.0, deep_cap_w5 + 320.0, 860.0 - sat_deduct_g5)
            fest_add = 0.04 if fest_reachable else 0.0
            r1 = round((1.12 if high_mult_eng else 1.02) + fest_add, 2)
            r2 = round((0.86 if high_mult_eng else 0.78) + fest_add, 2)
            r3 = 0.42 if high_mult_eng else 0.36
            r0 = max(r1, round(r1 + 0.18, 2)) if has_note_floor else r1
            return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
        if arch_key == "minigame":
            c0 = need_120 if has_note_floor else 0.0
            c1 = max(c0 + 120.0, 380.0 - sat_deduct_mg)
            c2 = max(c1 + 200.0, 620.0 - sat_deduct_mg)
            r1 = min(0.74, max(0.60, round(r1_w5_legacy + 0.02, 2)))
            r2 = max(0.51, round(r1 - 0.07, 2))
            r3 = 0.28
            r0 = max(0.84, round(r1 + 0.26, 2)) if has_note_floor else r1
            return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
        # training（含无印钞机与有印钞机统一护住雪灯祭核心窗口）
        c0 = need_120 if has_note_floor else 0.0
        c1 = max(c0 + 120.0 if has_note_floor else 240.0, 360.0 - sat_deduct_tr)
        c2 = max(c1 + 200.0, 600.0 - sat_deduct_tr)
        r1 = round(r1_w5_tr * arch_gold_mult, 2)
        r2 = min(r1, round(r2_w5_tr * arch_gold_mult, 2))
        r3 = min(r2, round(r3_w5_tr * arch_gold_mult, 2))
        r0 = max(r1, round(max(0.85, r1_w5_tr + 0.16) * arch_gold_mult, 2)) if has_note_floor else r1
        return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)

    # 1C. W4 (week_no == 4, 雪灯祭可达)：对训练流采用温和折现（不把 W5 高 sppa ++ 防倒挂溢价无衰减压回 W1~W4），
    # 代数保证全 sppa 网格 W1/W2 <= W3 <= W4 <= W5；小游戏流沿用 legacy 顺阶斜率零漂移。
    r1_w4_legacy = min(0.68, max(0.56, round(r1_w5_legacy - 0.02, 2)))
    r1_w4_tr = min(0.72, r1_w5_tr, max(0.56, round(w6_purple_eff - 0.02, 2)))
    r2_w4_tr = min(0.62, r2_w5_tr, max(0.50, round(r1_w4_tr - 0.06, 2)))
    r3_w4_tr = 0.26

    # 1E. W1~W3 (week_no in (1, 2, 3), 雪灯祭可达)：紧跟 W4 雪灯祭前瞻下界温和折现（W3 折 0.01，W1/W2 进一步温和折现
    # 避免前期过度捂钱与多余轻打工；W1/W2 共享曲线保证 W1 周五 vs W2 周一零跨周台阶），同时保留 R22 无赛 +0 金的 #82 底仓垫高 (c0_pad)。
    if week_no in (1, 2, 3):
        is_w3 = (week_no == 3)
        r1_w3_tr = min(0.67, r1_w4_tr, max(0.55, round(r1_w4_tr - 0.01, 2)))
        r2_w3_tr = min(0.59, r2_w4_tr, max(0.49, round(r1_w3_tr - 0.05, 2)))
        r3_w3_tr = 0.26
        r1_w12_tr = min(0.62, r1_w3_tr, max(0.51, round(r1_w3_tr - 0.04, 2)))
        r2_w12_tr = min(0.54, r2_w3_tr, max(0.44, round(r1_w12_tr - 0.06, 2)))
        r3_w12_tr = 0.25
        r1_tr_w = r1_w3_tr if is_w3 else r1_w12_tr
        r2_tr_w = r2_w3_tr if is_w3 else r2_w12_tr
        r3_tr_w = r3_w3_tr if is_w3 else r3_w12_tr
        r1_mg_base = min(0.67 if is_w3 else 0.66, max(0.55 if is_w3 else 0.54, round(r1_w4_legacy - (0.01 if is_w3 else 0.02), 2)))
        c0_pad = need_120 if has_note_floor else 0.0
        if arch_key == "store":
            use_w3_st = is_w3 or (use_w3_store_slope_for_w12 and has_nayuki_st)
            c0 = max(c0_pad, 80.0) if has_note_floor else 80.0
            c1_base = float(round(((960.0 if use_w3_st else 800.0) if has_arashiyama else (560.0 if use_w3_st else 480.0)) * st_pay_scale))
            c2_base = float(round(((1440.0 if use_w3_st else 1240.0) if has_arashiyama else (860.0 if use_w3_st else 760.0)) * st_pay_scale))
            c1 = max(c0 + 120.0, c1_base - sat_deduct_st)
            c2 = max(c1 + 220.0, c2_base + c0_pad - sat_deduct_st)
            r1 = r1_w3_st if use_w3_st else r1_w12_st
            r2 = r2_w3_st if use_w3_st else r2_w12_st
            r3 = r3_w3_st if use_w3_st else r3_w12_st
            r0 = max(1.20, round(r1 + 0.54, 2)) if has_note_floor else (r0_w3_st_no_note if use_w3_st else r0_w12_st_no_note)
            return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff_st)
        if arch_key == "gacha":
            # 仅 W3 无野上扭蛋流接入，消除 W2(359) -> W3(188) -> W4(387) 的 V 型凹陷（W1~W2 保留 is_bliz_gacha 专属曲线）
            if not is_w3:
                return None
            sat_deduct_g3 = min(140.0, sat_allow * 0.5) if sat_printer_eff else 0.0
            c0 = c0_pad
            c1 = max(c0 + 160.0, ammo_cap + 40.0, 380.0 - sat_deduct_g3)
            c2 = max(c1 + 240.0, deep_cap_w14, 780.0 - sat_deduct_g3)
            fest_add_3 = 0.04 if fest_reachable else 0.0
            r1 = round((1.14 if high_mult_eng else 1.04) + fest_add_3, 2)
            r2 = round((0.88 if high_mult_eng else 0.80) + fest_add_3, 2)
            r3 = 0.44 if high_mult_eng else 0.38
            r0 = max(r1, round(r1 + 0.20, 2)) if has_note_floor else r1
            return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
        if arch_key == "minigame":
            c0 = c0_pad
            c1 = max(c0 + 100.0, (290.0 if is_w3 else 270.0) - sat_deduct_mg)
            c2 = max(c1 + 200.0, (520.0 if is_w3 else 490.0) + c0_pad - sat_deduct_mg)
            r1 = min(0.68 if is_w3 else 0.66, max(0.56 if is_w3 else 0.54, round(r1_mg_base + 0.02, 2)))
            r2 = min(r1, max(0.49 if is_w3 else 0.47, round(r1 - (0.06 if is_w3 else 0.07), 2)))
            r3 = 0.26 if is_w3 else 0.25
            r0 = max(0.92, round(r1 + 0.36, 2)) if has_note_floor else r1
            return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
        # training W1~W3（计入餐车未来升级直奖与 3★ 馈赠的保守吐金折抵：W1~W2 同步释放 c1/c2 缓解前期捂钱，
        # W3 临近温泉与雪灯祭以左移 c1 为主、c2 泄洪线克制收窄防止提前按 0.26 贱卖现金扫蓝书）
        diner_ded_w = _estimate_ch6_tr_diner_gold_deduct(diner_lv, week_no, lamp_3star)
        diner_ded_c2 = float(int(round(diner_ded_w * (0.25 if is_w3 else 1.0))))
        ded_tr_c1 = min(120.0 if is_w3 else 140.0, sat_deduct_tr + diner_ded_w)
        ded_tr_c2 = min(100.0 if is_w3 else 140.0, sat_deduct_tr + diner_ded_c2)
        c0 = c0_pad
        c1 = max(c0 + 100.0 if has_note_floor else (160.0 if is_w3 else 150.0), (280.0 if is_w3 else 260.0) - ded_tr_c1)
        c2 = max(c1 + 180.0, (500.0 if is_w3 else 470.0) + c0_pad - ded_tr_c2)
        r1 = round(r1_tr_w * arch_gold_mult, 2)
        r2 = min(r1, round(r2_tr_w * arch_gold_mult, 2))
        r3 = min(r2, round(r3_tr_w * arch_gold_mult, 2))
        r0 = max(r1, round(0.85 * arch_gold_mult, 2)) if has_note_floor else r1
        return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)

    if arch_key == "store":
        c0 = max(need_120, 80.0) if has_note_floor else 80.0
        c1_base = float(round((1100.0 if has_arashiyama else 680.0) * st_pay_scale))
        c2_base = float(round((1580.0 if has_arashiyama else 980.0) * st_pay_scale))
        c1 = max(c0 + 120.0, c1_base - sat_deduct_st)
        c2 = max(c1 + (240.0 if has_arashiyama else 220.0), c2_base - sat_deduct_st)
        r1 = r1_w4_st
        r2 = r2_w4_st
        r3 = r3_w4_st
        r0 = max(1.20, round(r1 + 0.54, 2)) if has_note_floor else r0_w4_st_no_note
        return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff_st)
    if arch_key == "gacha":
        # 雪原大师 ch6 W4 扭蛋流：严格保障各段斜率 >= W5，消除 W4->W5 跨周倒挂
        sat_deduct_g4 = min(140.0, sat_allow * 0.5) if high_sat_printer else 0.0
        c0 = need_120 if has_note_floor else 0.0
        c1 = max(c0 + 160.0, ammo_cap + 40.0, 400.0 - sat_deduct_g4)
        c2 = max(c1 + 240.0, deep_cap_w14, 800.0 - sat_deduct_g4)
        fest_add_4 = 0.04 if fest_reachable else 0.0
        r1 = round((1.14 if high_mult_eng else 1.04) + fest_add_4, 2)
        r2 = round((0.88 if high_mult_eng else 0.80) + fest_add_4, 2)
        r3 = 0.44 if high_mult_eng else 0.38
        r0 = max(r1, round(r1 + 0.20, 2)) if has_note_floor else r1
        return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
    if arch_key == "minigame":
        c0 = need_120 if has_note_floor else 0.0
        c1 = max(c0 + 100.0, 310.0 - sat_deduct_mg)
        c2 = max(c1 + 200.0, 550.0 - sat_deduct_mg)
        r1 = min(0.70, max(0.58, round(r1_w4_legacy + 0.02, 2)))
        r2 = max(0.50, round(r1 - 0.06, 2))
        r3 = 0.26
        r0 = max(0.92, round(r1 + 0.38, 2)) if has_note_floor else r1
        return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)
    # training W4（计入 W6 前餐车保守吐金折抵，严守 c1/c2 <= W5 且 c2 泄洪线克制收窄）
    diner_ded_w4 = _estimate_ch6_tr_diner_gold_deduct(diner_lv, 4, lamp_3star)
    diner_ded_w4_c2 = float(int(round(diner_ded_w4 * 0.25)))
    ded_tr_w4_c1 = min(110.0, sat_deduct_tr + diner_ded_w4)
    ded_tr_w4_c2 = min(90.0, sat_deduct_tr + diner_ded_w4_c2)
    c0_pad_w4 = need_120 if has_note_floor else 0.0
    c0 = c0_pad_w4
    c1 = max(c0 + 100.0 if has_note_floor else 180.0, 300.0 - ded_tr_w4_c1)
    c2 = max(c1 + 180.0, 540.0 + c0_pad_w4 - ded_tr_w4_c2)
    r1 = round(r1_w4_tr * arch_gold_mult, 2)
    r2 = min(r1, round(r2_w4_tr * arch_gold_mult, 2))
    r3 = min(r2, round(r3_w4_tr * arch_gold_mult, 2))
    r0 = max(r1, round(0.85 * arch_gold_mult, 2)) if has_note_floor else r1
    return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3, pot_reserve=pr_eff)


def build_keep_gold_precomp(state: dict, strategy: Optional[dict] = None) -> dict:
    """为单次周末 DP 预计算 calc_keep_gold_ev 的局内不变量，消除百次重复扫描 state/策略/阵容。"""
    exp_r_now = infer_exp_round(state)
    week_no = min(7, (exp_r_now - 1) // 7 + 1)
    sat_allow = get_passive_sat_allowance(state, strategy=strategy)
    sat_for_120 = get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
    arch_info = fast_strategy_archetype(strategy)
    is_wd_outing = (int(state.get("round_type", 2) or 2) == 1) and (exp_r_now <= 0 or exp_r_now % 7 not in (0, 6))
    note_egg_done = not has_next_week_note_egg_window(state, week_no, is_weekday_outing=is_wd_outing)
    lineup_readers = build_lineup_talent_readers(state) if arch_info[0] == "gacha" else None
    is_bliz_ch6 = is_blizzard_chapter(state) and int(state.get("chapter_cfg_id", 7) or 7) == 6
    if is_bliz_ch6:
        act_st_p = state.get("active_states") or set()
        ch6_witch_active = bool(state.get("witch_burst")) or (9903300 in act_st_p)
        ch6_fest_reachable = is_ch6_snow_lantern_reachable(state, exp_r_now)
        ch6_sppa_b2 = get_blizzard_store_eff_ppa(state, 2)
        ch6_store_extra_pct = max(0, int(state.get("store_extra_effect_pct", 0) or 0))
        ch6_diner_lv = get_blizzard_building_lv(state, 22)
        _lamp_p = get_blizzard_lamp_info(state)
        ch6_lamp_3star = bool(_lamp_p["has_lamp"]) and int(_lamp_p["awake_level"]) >= 3
        _enh_lv_p = get_effective_season_enhance_total_lv(state)
        ch6_playoff_bonus_g = 40.0 if (_enh_lv_p is not None and _enh_lv_p >= 150) else 0.0
        if arch_info[0] == "store":
            ch6_store_mult, ch6_store_disc, ch6_has_arashi = extract_ch6_store_keep_gold_meta(state, strategy)
        else:
            ch6_store_mult = 1.0
            ch6_store_disc = 1.0
            ch6_has_arashi = False
    else:
        ch6_witch_active = False
        ch6_fest_reachable = False
        ch6_sppa_b2 = 0
        ch6_store_extra_pct = 0
        ch6_diner_lv = 0
        ch6_lamp_3star = False
        ch6_playoff_bonus_g = 0.0
        ch6_store_mult = 1.0
        ch6_store_disc = 1.0
        ch6_has_arashi = False
    return {
        "exp_r_now": exp_r_now,
        "week_no": week_no,
        "sat_allow": sat_allow,
        "sat_for_120": sat_for_120,
        "arch_info": arch_info,
        "is_wd_outing": is_wd_outing,
        "note_egg_done": note_egg_done,
        "lineup_readers": lineup_readers,
        "is_bliz_ch6": is_bliz_ch6,
        "ch6_witch_active": ch6_witch_active,
        "ch6_fest_reachable": ch6_fest_reachable,
        "ch6_sppa_b2": ch6_sppa_b2,
        "ch6_store_extra_pct": ch6_store_extra_pct,
        "ch6_diner_lv": ch6_diner_lv,
        "ch6_lamp_3star": ch6_lamp_3star,
        "ch6_playoff_bonus_g": ch6_playoff_bonus_g,
        "ch6_store_mult": ch6_store_mult,
        "ch6_store_disc": ch6_store_disc,
        "ch6_has_arashi": ch6_has_arashi,
    }


def calc_keep_gold_ev(
    rem_gold: float,
    state: dict,
    is_final_single_weekend: bool = False,
    *,
    end_ps: Optional[int] = None,
    safe_ps_floor: Optional[int] = None,
    strategy: Optional[dict] = None,
    _precomp: Optional[dict] = None,
    _ch6_w12_store_stat_fwd: bool = False,
) -> float:
    """
    计算周末结束带入下周的留存金币真实期望价值（围绕「下周六保120金抽T0彩蛋笔记#82」、跨周时间价值一致性、
    低体入下周刚性药费挤出与闪堂电/龙宫寺角色专属心愿现金流定价）：
    - 毕业前最后周末 (R48, is_final_single_weekend=True)：后续0回合，留存金币价值为 0；
    - 周一比赛固定 +70 金规律（除第1周 R01 与第4周海滩合宿 R22 无比赛外，第2/3/5/6周的周一 R08/R15/R29/R36 均有比赛固定 +70 金）：
      * 第1、2、4、5周周末结束：下周一比赛保底 +70 金（另加周六补助 state 322/323/492）。
        因此周日结束留足 `need_120 = max(0, 120 - 70 - sat_allow)`（无补助时即 **50金**）即可保底凑够下周六 **120金** 买彩蛋笔记；
        若传入终态体力 `end_ps` 且低于下周安全底线，额外计入刚性药费挤出（防买药后跌破下周 120 金底仓）。
      * 第3周周末结束 (R21 ➔ 进入第4周海滩合宿 R22)：**海滩周一 R22 无比赛（+0金）**！
        因此必须在第3周周日结束时直接留足 **120金**（减去周六补助），才能在第4周周六 (R27) 握有 120 金防踏空彩蛋笔记！
    - 闪堂电 (1007) 炒股心愿 (state_id=396)：实机固定于 W1/W2/W3/W5 周四 (ER=4/11/18/32) 选股（W4 海滩跳过、W6 ER=39 只结算不买股），
      W2 股价最高达 200~260 金、W5 压轴档达 300~360 金，因此在 ER < 32 时抬升中段流动资金仓位与斜率，ER >= 32 自动解除。
    - 第6周周末 (R41-42)：下周固定3场比赛保底 +210 金，叠加两轮独立商店 (store_id=14+23) 按 0.40/0.35/0.22 分段递减计价；
      W1~W4 富余金币下界严格不低于 W6 对应区间，消除早周金币反不如末周值钱的跨周倒挂。
    """
    if is_final_single_weekend:
        return 0.0
    strategy = resolve_turn_strategy(strategy, state)
    g = max(0.0, float(rem_gold))
    if g <= 0.0 and end_ps is None:
        return 0.0
    gold_task = state.get("active_gold_task")
    if gold_task is None and state.get("active_wish_tasks"):
        gold_task = get_active_gold_hold_task(state)
    exp_r_now = _precomp["exp_r_now"] if _precomp is not None else infer_exp_round(state)
    deadline_r = int((gold_task or {}).get("deadline_round", 31) or 31)
    act_st = state.get("active_states", set())
    sat_allow = _precomp["sat_allow"] if _precomp is not None else get_passive_sat_allowance(state, strategy=strategy)
    # 雪原普通模式 ch7 (43R)：R43 终战日留金价值归零；W6 周末 (R41/R42) 仅剩 R43 终店清仓，无 ch5/ch6 的 W7 三赛 +210 金
    is_bliz_now = is_blizzard_chapter(state)
    cid_now = int(state.get("chapter_cfg_id", 7) or 7)
    if is_bliz_now and cid_now == 7:
        if exp_r_now >= 43:
            return 0.0
        if exp_r_now >= 36:
            return eval_keep_gold_pw4(g, 0.0, 260.0, 480.0, 0.34, 0.34, 0.24, 0.10)
    if _precomp is not None:
        is_bliz_ch6 = bool(_precomp["is_bliz_ch6"])
        ch6_witch_active = bool(_precomp["ch6_witch_active"])
        ch6_fest_reachable = bool(_precomp["ch6_fest_reachable"])
        ch6_sppa_b2 = int(_precomp["ch6_sppa_b2"])
        ch6_diner_lv = int(_precomp["ch6_diner_lv"])
        ch6_lamp_3star = bool(_precomp["ch6_lamp_3star"])
        ch6_playoff_bonus_g = float(_precomp.get("ch6_playoff_bonus_g", 0.0))
    else:
        is_bliz_ch6 = is_bliz_now and (cid_now == 6)
        if is_bliz_ch6:
            ch6_witch_active = bool(state.get("witch_burst")) or (9903300 in act_st)
            ch6_fest_reachable = is_ch6_snow_lantern_reachable(state, exp_r_now)
            ch6_sppa_b2 = get_blizzard_store_eff_ppa(state, 2)
            ch6_diner_lv = get_blizzard_building_lv(state, 22)
            _lamp_nc = get_blizzard_lamp_info(state)
            ch6_lamp_3star = bool(_lamp_nc["has_lamp"]) and int(_lamp_nc["awake_level"]) >= 3
            _enh_lv_nc = get_effective_season_enhance_total_lv(state)
            ch6_playoff_bonus_g = 40.0 if (_enh_lv_nc is not None and _enh_lv_nc >= 150) else 0.0
        else:
            ch6_witch_active = False
            ch6_fest_reachable = False
            ch6_sppa_b2 = 0
            ch6_diner_lv = 0
            ch6_lamp_3star = False
            ch6_playoff_bonus_g = 0.0
    if (
        gold_task
        and gold_task.get("status") == 1
        and exp_r_now <= deadline_r
    ):
        if g <= 0.0:
            return 0.0
        target = float(gold_task.get("target", gold_task.get("target_gold", 650)) or 650)
        tid_gt = int(gold_task.get("id", 0) or 0)
        is_ryuguji_gt = (tid_gt in (0, 113, 114, 115, 116)) or str(gold_task.get("reward_mode") or "").startswith("ryuguji")
        # 扣除验收前固定比赛金与周六补助：龙宫寺 R31 保持原 (8,15,29)/(6,13,20,27) 零漂移，通用新攒钱心愿支持全赛季任意 deadline_round
        if is_ryuguji_gt and deadline_r <= 31:
            match_rounds_gt: tuple[int, ...] = (8, 15, 29)
            sat_rounds_gt: tuple[int, ...] = (6, 13, 20, 27)
        else:
            match_rounds_gt = (15, 29, 43) if is_bliz_now else (8, 15, 29, 36, 43)
            sat_rounds_gt = (6, 13, 20, 27, 34, 41)
        passive_match = sum(70.0 for mr in match_rounds_gt if exp_r_now < mr <= deadline_r)
        passive_sat = sum(sat_allow for sr in sat_rounds_gt if exp_r_now < sr <= deadline_r) if sat_allow > 0 else 0.0
        eff_target = max(0.0, target - passive_match - passive_sat)
        if eff_target > 0:
            # 达标 R31 奖励 4 天『龙宫寺集团买单』(商店/扭蛋/小游戏全 0 金，综合约 +350~500 EV，且保留全部原有金币)，
            # 同时通过 wish_tasks(kind=='gold_hold') 零代码泛化服务林原树里及未来全部攒钱类心愿：
            arch_key_gt, arch_gold_m_gt, _ = (
                _precomp["arch_info"] if _precomp is not None else fast_strategy_archetype(strategy)
            )
            high_sat_gt = sat_allow >= 80.0 and exp_r_now >= 22
            if arch_key_gt == "training":
                excess_rate = 0.20 if high_sat_gt else 0.32
            else:
                excess_rate = 0.22 if high_sat_gt else min(0.45, round(0.32 * arch_gold_m_gt, 2))
            g_excess = max(0.0, g - eff_target)
            is_gt_650 = is_ryuguji_650_gold_task(gold_task)
            if is_gt_650 and exp_r_now == (deadline_r - 1):
                r_r30_ex = 0.20 if high_sat_gt else 0.28
                excess_ev = g_excess * r_r30_ex
            elif is_gt_650 and arch_key_gt == "store" and exp_r_now in (27, 28):
                has_arashi_gt = (
                    1041 in (state.get("teammate_char_ids") or ())
                    or int(state.get("main_char_id", 0) or 0) == 1041
                )
                r30_ammo_cap = 550.0 if has_arashi_gt else 380.0
                r_ammo = 0.42 if high_sat_gt else 0.56
                r_over = 0.20 if high_sat_gt else 0.30
                g_ammo = min(g_excess, r30_ammo_cap)
                g_over = max(0.0, g_excess - r30_ammo_cap)
                excess_ev = g_ammo * r_ammo + g_over * r_over
            else:
                excess_ev = g_excess * excess_rate

            # 相对死线节奏窗：龙宫寺 deadline=31 时恰好为 urgent_start=22 / cliff_start=27（100% 零漂移）
            urgent_start = deadline_r - 9
            cliff_start = deadline_r - 4
            if is_ryuguji_gt:
                slope_normal = 1.65
                slope_urgent = 2.40
                raw_pass_bonus = round(280.0 * min(1.0, target / 650.0), 1)
            else:
                rew_ev_gt = float(gold_task.get("reward_ev", 0) or 0)
                rew_scale = max(0.35, min(1.0, (rew_ev_gt / 420.0) if rew_ev_gt > 0 else (target / 650.0)))
                slope_normal = round(0.75 + 0.90 * rew_scale, 2)
                slope_urgent = round(1.10 + 1.30 * rew_scale, 2)
                raw_pass_bonus = round(min(280.0, (rew_ev_gt * 0.67) if rew_ev_gt > 0 else (280.0 * rew_scale)), 1)

            if exp_r_now >= urgent_start:
                urgent_cap = max(0.0, eff_target - 140.0)
                g_urgent = min(g, urgent_cap)
                g_normal = max(0.0, min(g, eff_target) - urgent_cap)
                pass_bonus = raw_pass_bonus if (exp_r_now >= cliff_start and g >= eff_target) else 0.0
                return round(g_urgent * slope_urgent + g_normal * slope_normal + excess_ev + pass_bonus, 2)
            g_toward = min(g, eff_target)
            return round(g_toward * slope_normal + excess_ev, 2)
    exp_r = exp_r_now
    week_no = _precomp["week_no"] if _precomp is not None else min(7, (exp_r - 1) // 7 + 1)
    arch_key, arch_gold_mult, _ = _precomp["arch_info"] if _precomp is not None else fast_strategy_archetype(strategy)
    if arch_key != "training":
        # 三大非训练流分阶段四段凹折线（全部通过 _eval_keep_gold_pw4 构造，严格满足 0<=c0<=c1<=c2 与 r0>=r1>=r2>=r3>0，
        # 所有斜率精确到两位小数保证整数网格离散凹性 0 锯齿；训练流路径下方 100% 原样保留零漂移）
        if week_no >= 6:
            if g <= 0.0:
                return 0.0
            is_wd_outing_w6 = bool(state.get("weekday_outing", False)) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
            if is_bliz_ch6 and week_no == 6 and arch_key == "gacha" and is_wd_outing_w6:
                # 2026-12-29 雪原大师 ch6 W6 野上平日出行（如 R40 周五）：次日并非失祭进 W7，而是 R41(周六)+R42(周日)
                # 连续两天营舍 Lv8~10 + 雪灯祭(+30% PPA)扭蛋连抽爆发窗；严格限定 weekday_outing=True 不波及普通训练日
                if ch6_witch_active:
                    return eval_keep_gold_pw4(g, 80.0, 360.0, 640.0, 1.05, 0.98, 0.72, 0.32)
                return eval_keep_gold_pw4(g, 80.0, 320.0, 560.0, 0.86, 0.78, 0.58, 0.26)
            if is_bliz_ch6 and week_no == 6 and (ch6_witch_active or arch_key == "store"):
                if arch_key == "store":
                    if _precomp is not None:
                        w6_st_mult = float(_precomp.get("ch6_store_mult", 1.0))
                        w6_st_disc = float(_precomp.get("ch6_store_disc", 1.0))
                        w6_has_ar = bool(_precomp.get("ch6_has_arashi", False))
                        w6_ext_pct = int(_precomp.get("ch6_store_extra_pct", 0) or 0)
                    else:
                        w6_st_mult, w6_st_disc, w6_has_ar = extract_ch6_store_keep_gold_meta(state, strategy)
                        w6_ext_pct = max(0, int(state.get("store_extra_effect_pct", 0) or 0))
                else:
                    w6_st_mult = 1.0
                    w6_st_disc = 1.0
                    w6_has_ar = False
                    w6_ext_pct = 0
                ch6_w6_nt = calc_ch6_snow_lantern_keep_gold_ev(
                    g,
                    week_no=6,
                    arch_key=arch_key,
                    arch_gold_mult=arch_gold_mult,
                    sat_allow=sat_allow,
                    need_120=0.0,
                    note_egg_done=True,
                    pot_reserve=0.0,
                    high_sat_printer=False,
                    fest_reachable=ch6_witch_active,
                    witch_active=ch6_witch_active,
                    sppa_b2=ch6_sppa_b2,
                    store_lineup_mult=w6_st_mult,
                    store_disc_mult=w6_st_disc,
                    has_arashiyama=w6_has_ar,
                    store_extra_effect_pct=w6_ext_pct,
                    playoff_bonus_per_match=ch6_playoff_bonus_g,
                )
                if ch6_w6_nt is not None:
                    return ch6_w6_nt
            if is_bliz_ch6 and week_no >= 7 and exp_r >= 45 and arch_key == "store":
                # 雪原大师 ch6 W7 终店待清仓窗（R45~R47，单轮 store_id=23 延至 R48/R49 终战前统一清仓）：
                # 按真实剩余比赛金（不再重复扣已结算的 R43/R45 比赛金；强化>=150 附加赛每场 110 金）与单轮终店容量/阵容动态乘区定价，
                # 防止 R46 末训前因现金估值过低而低价挥霍（R43/R44 保持原口径零漂移）。
                if _precomp is not None:
                    w7_st_mult = float(_precomp.get("ch6_store_mult", 1.0))
                    w7_st_disc = float(_precomp.get("ch6_store_disc", 1.0))
                    w7_has_ar = bool(_precomp.get("ch6_has_arashi", False))
                    w7_ext_pct = int(_precomp.get("ch6_store_extra_pct", 0) or 0)
                else:
                    w7_st_mult, w7_st_disc, w7_has_ar = extract_ch6_store_keep_gold_meta(state, strategy)
                    w7_ext_pct = max(0, int(state.get("store_extra_effect_pct", 0) or 0))
                st_pay_scale_w7 = 1.0 / (1.0 + 0.65 * max(0.0, float(w7_st_disc or 1.0) - 1.0))
                match_g_w7 = 70.0 + ch6_playoff_bonus_g
                passive_w7_rem = sum(match_g_w7 for mr in (45, 47) if exp_r < mr) + sat_allow
                base_w7_ppa = min(65, max(0, int(ch6_sppa_b2)))
                ppa_adj_w7 = min(0.05, max(0.0, round(base_w7_ppa * 0.0012, 2)))
                has_nayuki_w7 = float(w7_st_disc or 1.0) > 1.05
                c0_w7 = 80.0
                c1_gross_w7 = round((780.0 if w7_has_ar else 480.0) * st_pay_scale_w7)
                c2_gross_w7 = round((1120.0 if w7_has_ar else 720.0) * st_pay_scale_w7)
                c1_w7 = max(c0_w7, float(c1_gross_w7) - passive_w7_rem)
                c2_w7 = max(c1_w7, float(c2_gross_w7) - passive_w7_rem)
                eff_mult_w7 = max(1.0, float(w7_st_mult or 1.0)) * max(1.0, float(w7_st_disc or 1.0))
                ext_mult_w7 = 1.0 + max(0, int(w7_ext_pct or 0)) / 100.0
                r1_cap_w7 = 1.02 if has_nayuki_w7 else 0.86
                r0_cap_w7 = 1.06 if has_nayuki_w7 else 0.90
                dyn_r1_w7 = round(0.32 * (1.0 + base_w7_ppa / 100.0) * ext_mult_w7 * eff_mult_w7, 2)
                r1_w7 = min(r1_cap_w7, max(round(0.44 + ppa_adj_w7, 2), dyn_r1_w7))
                r0_w7 = min(r0_cap_w7, max(r1_w7, round(r1_w7 + 0.04, 2)))
                r2_w7 = min(r1_w7, max(round(0.36 + ppa_adj_w7, 2), round(r1_w7 * 0.84, 2)))
                r3_w7 = min(r2_w7, 0.08)
                return eval_keep_gold_pw4(g, c0_w7, c1_w7, c2_w7, r0_w7, r1_w7, r2_w7, r3_w7)
            passive_w7 = 210.0 + (2.0 * ch6_playoff_bonus_g if is_bliz_ch6 else 0.0) + sat_allow
            if arch_key == "store":
                c1 = max(0.0, 680.0 - passive_w7)
                c2 = max(c1, 1020.0 - passive_w7)
                return eval_keep_gold_pw4(g, 0.0, c1, c2, 0.52, 0.52, 0.44, 0.28)
            if arch_key == "gacha":
                c1 = max(0.0, 560.0 - passive_w7)
                c2 = max(c1, 900.0 - passive_w7)
                return eval_keep_gold_pw4(g, 0.0, c1, c2, 0.50, 0.50, 0.40, 0.24)
            # minigame
            c1 = max(0.0, 510.0 - passive_w7)
            c2 = max(c1, 850.0 - passive_w7)
            return eval_keep_gold_pw4(g, 0.0, c1, c2, 0.42, 0.42, 0.36, 0.23)

        if _precomp is not None:
            is_wd_outing_nt = _precomp["is_wd_outing"]
            note_egg_done = _precomp["note_egg_done"]
            sat_for_120 = _precomp["sat_for_120"]
        else:
            is_wd_outing_nt = (int(state.get("round_type", 2) or 2) == 1) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
            note_egg_done = not has_next_week_note_egg_window(state, week_no, is_weekday_outing=is_wd_outing_nt)
            sat_for_120 = get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
        high_sat_printer = (sat_allow >= 80.0 and week_no >= 4)
        pot_reserve = 0.0
        if (end_ps is not None) and ((not note_egg_done) or (is_bliz_ch6 and arch_key == "store")) and (not high_sat_printer):
            safe_floor_kg = (
                int(safe_ps_floor)
                if safe_ps_floor is not None
                else int(get_upcoming_schedule_context(state, strategy=strategy).get("safe_ps_floor", 74) or 74)
            )
            ps_gap_kg = max(0, (safe_floor_kg + 4) - int(end_ps))
            if ps_gap_kg > 0:
                pot_reserve = min(60.0, round(ps_gap_kg * 2.5, 1))

        # 雪原剧本 (ch6/ch7) 下 R8 虽非比赛但送全建材+10 推低级餐车当场吐金 +86~+136；唯独 W5 进 R36 暴风雪无 +70 比赛金，不虚扣 +70 金
        passive_next = sat_for_120 if (week_no == 3 or (is_bliz_now and week_no == 5)) else (70.0 + sat_for_120)
        need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next)

        if arch_key == "store":
            if is_bliz_ch6 and week_no in (1, 2, 3, 4, 5):
                if _precomp is not None:
                    st_mult_ch6 = float(_precomp.get("ch6_store_mult", 1.0))
                    st_disc_ch6 = float(_precomp.get("ch6_store_disc", 1.0))
                    has_ar_ch6 = bool(_precomp.get("ch6_has_arashi", False))
                    ext_pct_ch6 = int(_precomp.get("ch6_store_extra_pct", 0) or 0)
                else:
                    st_mult_ch6, st_disc_ch6, has_ar_ch6 = extract_ch6_store_keep_gold_meta(state, strategy)
                    ext_pct_ch6 = max(0, int(state.get("store_extra_effect_pct", 0) or 0))
                ch6_st_ev = calc_ch6_snow_lantern_keep_gold_ev(
                    g,
                    week_no=week_no,
                    arch_key="store",
                    arch_gold_mult=arch_gold_mult,
                    sat_allow=sat_allow,
                    need_120=need_120,
                    note_egg_done=note_egg_done,
                    pot_reserve=pot_reserve,
                    high_sat_printer=high_sat_printer,
                    fest_reachable=ch6_fest_reachable,
                    witch_active=ch6_witch_active,
                    sppa_b2=ch6_sppa_b2,
                    store_lineup_mult=st_mult_ch6,
                    store_disc_mult=st_disc_ch6,
                    has_arashiyama=has_ar_ch6,
                    store_extra_effect_pct=ext_pct_ch6,
                    use_w3_store_slope_for_w12=bool(
                        _ch6_w12_store_stat_fwd and week_no in (1, 2) and ch6_sppa_b2 < 20
                    ),
                )
                if ch6_st_ev is not None:
                    return ch6_st_ev
            if high_sat_printer:
                if note_egg_done or need_120 <= 0.0:
                    return eval_keep_gold_pw4(g, 60.0, 220.0, 380.0, 0.54, 0.52, 0.44, 0.24)
                c0 = need_120
                c1 = max(220.0, c0 + 120.0)
                c2 = max(380.0, c1 + 160.0)
                return eval_keep_gold_pw4(g, c0, c1, c2, 0.72, 0.52, 0.44, 0.24)
            if week_no == 3:
                if note_egg_done:
                    c1 = max(80.0, 150.0 - sat_allow)
                    c2 = max(c1 + 100.0, 300.0)
                    return eval_keep_gold_pw4(g, 0.0, c1, c2, 0.64, 0.64, 0.46, 0.28)
                c1 = need_120 + 90.0
                c2 = max(c1 + 100.0, 320.0)
                return eval_keep_gold_pw4(g, need_120, c1, c2, 1.12, 0.70, 0.52, 0.32, pot_reserve=pot_reserve)
            if week_no <= 4:
                if note_egg_done:
                    return eval_keep_gold_pw4(g, 0.0, 120.0, 280.0, 0.64, 0.64, 0.48, 0.28)
                c1 = need_120 + 90.0
                c2 = max(c1 + 120.0, 280.0)
                return eval_keep_gold_pw4(g, need_120, c1, c2, 1.20, 0.72, 0.56, 0.34, pot_reserve=pot_reserve)
            # W5 商店流过渡清仓
            if note_egg_done:
                return eval_keep_gold_pw4(g, 0.0, 120.0, 260.0, 0.56, 0.56, 0.42, 0.24)
            c1 = need_120 + 90.0
            c2 = max(c1 + 120.0, 280.0)
            return eval_keep_gold_pw4(g, need_120, c1, c2, 1.08, 0.64, 0.48, 0.26, pot_reserve=pot_reserve)

        if arch_key == "gacha":
            # 2026-12-12 精确 7 周 Bellman DP 校准（响应 Issue #23 第 3~5 条，严格全段 _eval_keep_gold_pw4 单调凹折线）：
            # 1) 羽濑川/春澄连抽 + 野上平日额外出行 + 2★和歌金彩必升级使 W1~W4 真实金币消化容量远高于 360 金（可达 640~760+ 金），
            #    消除旧版 >360 金骤降 0.26 导致 2★和歌 #10151（实收 700~1000 金）被严重贱卖的失真；
            # 2) 当阵容含 1037 野上且尚未拿到周六零用钱扭蛋（sat_for_120 < 40）时，W1~W4（尤以 W1~W2）现金高度紧缺且花在野上额外出行日
            #    的单金转化率高出普通周末 35%~65%，抬升前中段现金影子价格自然引导周末打工留钱喂野上，同时让便宜高性价比蓝色数值蛋反超低效状态蛋。
            _, g_lineup_set, _, _g_has_hk, _, _ = (
                _precomp["lineup_readers"]
                if (_precomp is not None and _precomp.get("lineup_readers") is not None)
                else build_lineup_talent_readers(state)
            )
            has_1029 = 1029 in g_lineup_set
            has_1025 = 1025 in g_lineup_set
            has_1037 = 1037 in g_lineup_set
            has_1037_s2 = has_1037 and _g_has_hk(1037, 2)
            has_1036_s2 = (1036 in g_lineup_set) and _g_has_hk(1036, 2)
            has_chain_eng = has_1029 or has_1025
            high_mult_eng = has_1037_s2 or has_1036_s2
            has_sat_egg = sat_for_120 >= 40.0
            # 扭蛋流满弹药基准：含羽濑川锚定 360 金（#82底仓+高概率连抽），含春澄锚定 280 金，其余 240 金
            ammo_cap = 360.0 if has_1029 else (280.0 if has_1025 else 240.0)
            # 平日野上额外出行日（round_type=1 且非周六/日）：次日并非周一比赛，绝不虚扣不存在的 +70 金比赛收入；雪原剧本 W5 进 R36 暴风雪亦 +0 金
            is_wd_gacha_now = is_wd_outing_nt
            passive_next_g = sat_for_120 if (week_no == 3 or is_wd_gacha_now or (is_bliz_now and week_no == 5)) else (70.0 + sat_for_120)
            need_120_g = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next_g)
            # 消化仓上限 c2：有连抽+野上/2★和歌时大幅拓展消化区间防 #10151 贱卖；常规队仍保守收口
            if has_1029 and (has_1037 or has_1036_s2):
                deep_cap_w14 = 760.0 if high_mult_eng else 640.0
                deep_cap_w5 = 520.0
            elif has_chain_eng or has_1036_s2:
                deep_cap_w14 = 580.0 if has_1029 else 460.0
                deep_cap_w5 = 420.0
            else:
                deep_cap_w14 = ammo_cap
                deep_cap_w5 = max(240.0, ammo_cap - 40.0)

            nogami_cash_hungry = has_1037 and (not has_sat_egg) and (week_no <= 4)
            is_bliz_gacha = is_blizzard_chapter(state)
            # 雪原大师 ch6 W4/W5 扭蛋流：无论雪灯祭是否可达、也无论是否持有 +140 周补助，W6 营舍 Lv9~10 + R40~R42 三天连抽均需深仓留金
            if is_bliz_ch6 and week_no in (4, 5):
                ch6_ga_ev = calc_ch6_snow_lantern_keep_gold_ev(
                    g,
                    week_no=week_no,
                    arch_key="gacha",
                    arch_gold_mult=arch_gold_mult,
                    sat_allow=sat_allow,
                    need_120=need_120_g,
                    note_egg_done=note_egg_done,
                    pot_reserve=pot_reserve,
                    high_sat_printer=high_sat_printer,
                    fest_reachable=ch6_fest_reachable,
                    witch_active=ch6_witch_active,
                    sppa_b2=ch6_sppa_b2,
                    ammo_cap=ammo_cap,
                    deep_cap_w14=deep_cap_w14,
                    deep_cap_w5=deep_cap_w5,
                    high_mult_eng=high_mult_eng,
                )
                if ch6_ga_ev is not None:
                    return ch6_ga_ev

            if high_sat_printer:
                cap_hi = max(360.0, deep_cap_w5 if has_chain_eng else ammo_cap + 120.0)
                if note_egg_done or need_120_g <= 0.0:
                    return eval_keep_gold_pw4(g, 60.0, 200.0, cap_hi, 0.54, 0.50, 0.40, 0.22)
                c0 = need_120_g
                c1 = max(200.0, c0 + 100.0)
                c2 = max(c1 + 160.0, cap_hi)
                return eval_keep_gold_pw4(g, c0, c1, c2, 0.76, 0.50, 0.40, 0.22)

            if nogami_cash_hungry:
                c0_n = 0.0 if note_egg_done else need_120_g
                if week_no <= 2:
                    if is_bliz_gacha:
                        if week_no == 1:
                            # 雪原扭蛋流 W1 低营舍蓄水轨：W1 营舍 Lv0~4 (gPPA 0~25%) 远低于 W3~W6 (75~105%)，
                            # 抬升全段蓄水影子价格使普通蓝/紫/常规金属性蛋让位给重打工，同时放行 T0 笔记/补助/250锁训/预支
                            c0_n = max(c0_n, 220.0)
                            c1_n = max(c0_n + 180.0, 440.0 if has_chain_eng else 360.0)
                            c2_n = max(c1_n + 220.0, deep_cap_w14)
                            if high_mult_eng and has_chain_eng:
                                r0_n, r1_n, r2_n, r3_n = (1.54, 1.42, 1.10, 0.50) if note_egg_done else (1.66, 1.48, 1.12, 0.50)
                            else:
                                r0_n, r1_n, r2_n, r3_n = (1.44, 1.32, 1.00, 0.44) if note_egg_done else (1.58, 1.38, 1.02, 0.44)
                        else:
                            # 雪原扭蛋流 W2 过渡轨：营舍 Lv4~6 渐起且进入零钱补助末班车窗口，维持平滑斜率不压 W2 彩蛋/猛增
                            c0_n = max(c0_n, 200.0)
                            c1_n = max(c0_n + 140.0, 380.0 if has_chain_eng else 320.0)
                            c2_n = max(c1_n + 200.0, deep_cap_w14)
                            if high_mult_eng and has_chain_eng:
                                r0_n, r1_n, r2_n, r3_n = (1.36, 1.28, 0.94, 0.46) if note_egg_done else (1.55, 1.32, 0.96, 0.46)
                            else:
                                r0_n, r1_n, r2_n, r3_n = (1.26, 1.18, 0.84, 0.40) if note_egg_done else (1.44, 1.22, 0.86, 0.40)
                    else:
                        c1_n = max(c0_n + 100.0, 300.0 if has_chain_eng else 240.0)
                        c2_n = max(c1_n + 160.0, deep_cap_w14)
                        if high_mult_eng and has_chain_eng:
                            r0_n, r1_n, r2_n, r3_n = (1.20, 1.20, 0.86, 0.42) if note_egg_done else (1.48, 1.24, 0.88, 0.42)
                        else:
                            r0_n, r1_n, r2_n, r3_n = (1.08, 1.08, 0.76, 0.36) if note_egg_done else (1.36, 1.12, 0.78, 0.36)
                elif week_no == 3:
                    c1_n = max(c0_n + 100.0, 280.0 if has_chain_eng else 220.0)
                    c2_n = max(c1_n + 160.0, max(deep_cap_w14 - 40.0, 420.0))
                    if is_bliz_ch6:
                        if high_mult_eng and has_chain_eng:
                            r0_n, r1_n, r2_n, r3_n = (1.22, 1.20, 0.94, 0.44) if note_egg_done else (1.46, 1.22, 0.94, 0.44)
                        else:
                            r0_n, r1_n, r2_n, r3_n = (1.12, 1.10, 0.86, 0.38) if note_egg_done else (1.34, 1.12, 0.86, 0.38)
                    elif high_mult_eng and has_chain_eng:
                        r0_n, r1_n, r2_n, r3_n = (1.12, 1.12, 0.80, 0.38) if note_egg_done else (1.42, 1.16, 0.82, 0.38)
                    else:
                        r0_n, r1_n, r2_n, r3_n = (1.00, 1.00, 0.70, 0.32) if note_egg_done else (1.30, 1.04, 0.72, 0.32)
                else:  # week_no == 4
                    c1_n = max(c0_n + 100.0, 260.0 if has_chain_eng else 200.0)
                    c2_n = max(c1_n + 160.0, max(deep_cap_w14 - 80.0, 400.0))
                    if high_mult_eng and has_chain_eng:
                        r0_n, r1_n, r2_n, r3_n = (1.04, 1.04, 0.74, 0.34) if note_egg_done else (1.34, 1.08, 0.76, 0.34)
                    else:
                        r0_n, r1_n, r2_n, r3_n = (0.94, 0.94, 0.64, 0.28) if note_egg_done else (1.22, 0.96, 0.66, 0.28)
                return eval_keep_gold_pw4(
                    g, c0_n, c1_n, c2_n, r0_n, r1_n, r2_n, r3_n,
                    pot_reserve=(0.0 if note_egg_done else pot_reserve),
                )

            if is_bliz_gacha and week_no <= 2:
                # 雪原无野上/已持单补助扭蛋流：同样区分 W1 低营舍蓄水 vs W2 过渡，保持全段严格凹且 W1 >= W2
                if week_no == 1:
                    c0_bw = max(need_120_g if not note_egg_done else 0.0, 220.0)
                    c1_bw = max(c0_bw + 160.0, max(ammo_cap, 400.0))
                    c2_bw = max(c1_bw + 180.0, deep_cap_w14)
                    r0_bw = 1.42 if high_mult_eng else 1.34
                    r1_bw = 1.22 if high_mult_eng else 1.14
                    r2_bw = 0.96 if high_mult_eng else 0.86
                    r3_bw = 0.44 if high_mult_eng else 0.36
                else:
                    c0_bw = max(need_120_g if not note_egg_done else 0.0, 200.0)
                    c1_bw = max(c0_bw + 120.0, ammo_cap)
                    c2_bw = max(c1_bw + 160.0, deep_cap_w14)
                    r0_bw = 1.24 if high_mult_eng else 1.14
                    r1_bw = 0.96 if high_mult_eng else 0.88
                    r2_bw = 0.78 if high_mult_eng else 0.68
                    r3_bw = 0.38 if high_mult_eng else 0.30
                return eval_keep_gold_pw4(
                    g, c0_bw, c1_bw, c2_bw, r0_bw, r1_bw, r2_bw, r3_bw,
                    pot_reserve=(0.0 if note_egg_done else pot_reserve),
                )

            if is_bliz_ch6 and week_no == 3:
                ch6_ga_w3_ev = calc_ch6_snow_lantern_keep_gold_ev(
                    g,
                    week_no=3,
                    arch_key="gacha",
                    arch_gold_mult=arch_gold_mult,
                    sat_allow=sat_allow,
                    need_120=need_120_g,
                    note_egg_done=note_egg_done,
                    pot_reserve=pot_reserve,
                    high_sat_printer=high_sat_printer,
                    fest_reachable=ch6_fest_reachable,
                    witch_active=ch6_witch_active,
                    sppa_b2=ch6_sppa_b2,
                    ammo_cap=ammo_cap,
                    deep_cap_w14=deep_cap_w14,
                    deep_cap_w5=deep_cap_w5,
                    high_mult_eng=high_mult_eng,
                )
                if ch6_ga_w3_ev is not None:
                    return ch6_ga_w3_ev

            if week_no == 3:
                if note_egg_done:
                    c1 = max(120.0, ammo_cap - 100.0)
                    c2 = max(c1 + 100.0, deep_cap_w14 - 40.0)
                    r2_3 = 0.66 if high_mult_eng else 0.56
                    r3_3 = 0.32 if high_mult_eng else 0.24
                    return eval_keep_gold_pw4(g, 0.0, c1, c2, 0.80 if high_mult_eng else 0.74, 0.80 if high_mult_eng else 0.74, r2_3, r3_3)
                c1 = max(need_120_g + 80.0, ammo_cap - 100.0)
                c2 = max(c1 + 100.0, deep_cap_w14 - 40.0)
                r1_3 = 0.84 if high_mult_eng else 0.76
                r2_3 = 0.68 if high_mult_eng else 0.58
                r3_3 = 0.32 if high_mult_eng else 0.24
                return eval_keep_gold_pw4(g, need_120_g, c1, c2, 1.14 if high_mult_eng else 1.08, r1_3, r2_3, r3_3, pot_reserve=pot_reserve)
            if week_no <= 4:
                if note_egg_done:
                    c1 = max(120.0, ammo_cap - 100.0)
                    c2 = max(c1 + 100.0, deep_cap_w14)
                    r1_4 = 0.86 if high_mult_eng else 0.78
                    r2_4 = 0.70 if high_mult_eng else 0.60
                    r3_4 = 0.34 if high_mult_eng else 0.26
                    return eval_keep_gold_pw4(g, 0.0, c1, c2, r1_4, r1_4, r2_4, r3_4)
                c1 = max(need_120_g + 80.0, ammo_cap - 100.0)
                c2 = max(c1 + 100.0, deep_cap_w14)
                r0_4 = 1.18 if high_mult_eng else 1.12
                r1_4 = 0.88 if high_mult_eng else 0.80
                r2_4 = 0.72 if high_mult_eng else 0.62
                r3_4 = 0.34 if high_mult_eng else 0.26
                return eval_keep_gold_pw4(g, need_120_g, c1, c2, r0_4, r1_4, r2_4, r3_4, pot_reserve=pot_reserve)
            # W5 扭蛋流
            if note_egg_done:
                c1 = max(100.0, ammo_cap - 120.0)
                c2 = max(c1 + 100.0, deep_cap_w5)
                r1_5 = 0.78 if high_mult_eng else 0.64
                r2_5 = 0.58 if high_mult_eng else 0.46
                r3_5 = 0.26 if high_mult_eng else 0.20
                return eval_keep_gold_pw4(g, 0.0, c1, c2, r1_5, r1_5, r2_5, r3_5)
            c1 = max(need_120_g + 80.0, ammo_cap - 120.0)
            c2 = max(c1 + 100.0, deep_cap_w5)
            r0_5 = 1.08 if high_mult_eng else 0.98
            r1_5 = 0.82 if high_mult_eng else 0.68
            r2_5 = 0.60 if high_mult_eng else 0.48
            r3_5 = 0.28 if high_mult_eng else 0.22
            return eval_keep_gold_pw4(g, need_120_g, c1, c2, r0_5, r1_5, r2_5, r3_5, pot_reserve=pot_reserve)

        # minigame
        if is_bliz_ch6 and ((week_no == 5) or (ch6_fest_reachable and week_no in (1, 2, 3, 4))):
            ch6_mg_ev = calc_ch6_snow_lantern_keep_gold_ev(
                g,
                week_no=week_no,
                arch_key="minigame",
                arch_gold_mult=arch_gold_mult,
                sat_allow=sat_allow,
                need_120=need_120,
                note_egg_done=note_egg_done,
                pot_reserve=pot_reserve,
                high_sat_printer=high_sat_printer,
                fest_reachable=ch6_fest_reachable,
                witch_active=ch6_witch_active,
                sppa_b2=ch6_sppa_b2,
            )
            if ch6_mg_ev is not None:
                return ch6_mg_ev
        if high_sat_printer:
            if note_egg_done or need_120 <= 0.0:
                return eval_keep_gold_pw4(g, 60.0, 180.0, 340.0, 0.42, 0.42, 0.36, 0.20)
            c0 = need_120
            c1 = max(180.0, c0 + 100.0)
            c2 = max(340.0, c1 + 160.0)
            return eval_keep_gold_pw4(g, c0, c1, c2, 0.58, 0.42, 0.36, 0.20)
        if week_no == 3:
            if note_egg_done:
                return eval_keep_gold_pw4(g, 0.0, 100.0, 240.0, 0.48, 0.48, 0.34, 0.20)
            c1 = need_120 + 80.0
            c2 = max(c1 + 80.0, 280.0)
            return eval_keep_gold_pw4(g, need_120, c1, c2, 0.84, 0.52, 0.36, 0.24, pot_reserve=pot_reserve)
        if week_no <= 4:
            if note_egg_done:
                return eval_keep_gold_pw4(g, 0.0, 100.0, 220.0, 0.48, 0.48, 0.34, 0.20)
            c1 = need_120 + 80.0
            c2 = max(c1 + 100.0, 240.0)
            return eval_keep_gold_pw4(g, need_120, c1, c2, 0.92, 0.54, 0.38, 0.26, pot_reserve=pot_reserve)
        # W5 小游戏流
        if note_egg_done:
            return eval_keep_gold_pw4(g, 0.0, 90.0, 200.0, 0.42, 0.42, 0.30, 0.16)
        c1 = need_120 + 70.0
        c2 = max(c1 + 90.0, 220.0)
        return eval_keep_gold_pw4(g, need_120, c1, c2, 0.82, 0.48, 0.32, 0.18, pot_reserve=pot_reserve)

    if week_no >= 6:
        if g <= 0.0:
            return 0.0
        if is_bliz_ch6 and week_no == 6 and ch6_witch_active:
            ch6_w6_tr = calc_ch6_snow_lantern_keep_gold_ev(
                g,
                week_no=6,
                arch_key=arch_key,
                arch_gold_mult=arch_gold_mult,
                sat_allow=sat_allow,
                need_120=0.0,
                note_egg_done=True,
                pot_reserve=0.0,
                high_sat_printer=False,
                fest_reachable=True,
                witch_active=True,
                sppa_b2=ch6_sppa_b2,
                playoff_bonus_per_match=ch6_playoff_bonus_g,
            )
            if ch6_w6_tr is not None:
                return ch6_w6_tr
        # 第 7 周（R43~R48）实机含 2 轮独立商店：前半 store_id=14 (R43~44) + 周三刷新毕业终店 store_id=23 (R45~48)；
        # 实机多局配对双店背包边际收益（统一锚定 1 EV = 0.5 终局 Rank 原始属性标尺）：
        # - 总 W7 金币 <= 510（R48 终动 120~150 金 + 两店高性价比 +/++ 大件 ~360 金，含 0.40~0.50 EV/金档）：边际 0.40 EV/金，
        #   防止 W6 周日抢购 0.333~0.400 常规书，保留预算进 W7 挑两轮店里的 +/++ 大件与短板维；
        # - 总 W7 金币 510~850（两店 0.333 常规属性书消化区）：边际 0.35 EV/金（W6 刷出 +/++ 大件或未过 1200 短板维仍可买）；
        # - 总 W7 金币 > 850（两店趋于饱和溢出）：边际衰减至 0.22 EV/金，允许提前清仓常规属性书避免带进结算浪费。
        passive_w7 = 210.0 + (2.0 * ch6_playoff_bonus_g if is_bliz_ch6 else 0.0) + sat_allow  # 下周3场比赛(含ch6强化>=150附加赛+80) + R48周六补助
        extra_store_cap = 140.0 if arch_key == "store" else 0.0
        tier1_cap = max(0.0, 510.0 + extra_store_cap - passive_w7)
        tier2_cap = max(0.0, 850.0 + extra_store_cap - passive_w7)
        g1 = min(g, tier1_cap)
        g2 = max(0.0, min(g, tier2_cap) - tier1_cap)
        g3 = max(0.0, g - max(tier1_cap, tier2_cap))
        m_w6 = 1.0 + (arch_gold_mult - 1.0) * 0.5
        r1 = round(0.40 * m_w6, 2)
        r2 = round(0.35 * m_w6, 2)
        r3 = round(0.22 * m_w6, 2)
        return round(g1 * r1 + g2 * r2 + g3 * r3, 2)
    if _precomp is not None:
        note_egg_done = _precomp["note_egg_done"]
        sat_for_120_tr = _precomp["sat_for_120"]
    else:
        is_wd_outing_tr = (int(state.get("round_type", 2) or 2) == 1) and (exp_r <= 0 or exp_r % 7 not in (0, 6))
        note_egg_done = not has_next_week_note_egg_window(state, week_no, is_weekday_outing=is_wd_outing_tr)
        sat_for_120_tr = None
    high_sat_printer = (sat_allow >= 80.0 and week_no >= 4)
    # 低体入下周刚性药费挤出（仅在尚未消耗 #82 且非印钞机窗口、显式传入终态体力 end_ps 时生效）：
    # 带着低体进下周（如 68 体 < 74+4）平日必买 1~2 瓶精力药(30~60金)，会直接挤占下周 120 金 #82 笔记底仓。
    pot_reserve = 0.0
    if (end_ps is not None) and (not note_egg_done) and (not high_sat_printer):
        safe_floor_kg = (
            int(safe_ps_floor)
            if safe_ps_floor is not None
            else int(get_upcoming_schedule_context(state, strategy=strategy).get("safe_ps_floor", 74) or 74)
        )
        ps_gap_kg = max(0, (safe_floor_kg + 4) - int(end_ps))
        if ps_gap_kg > 0:
            pot_reserve = min(60.0, round(ps_gap_kg * 2.5, 1))

    sat_for_120 = (
        sat_for_120_tr
        if sat_for_120_tr is not None
        else get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False)
    )
    # 闪堂电 (1007) 专属心愿炒股现金流保护（state_id=396 炒股气泡激活且仍有后续选股轮次 ER<32）：
    # 4 局实机日志实锤选股回合固定在 ER=4/11/18/32（W2 最高档达 200~260 金，W5 压轴档达 300~360 金；ER=39 只结算不买股）。
    is_shantang_stock = (
        int(state.get("main_char_id") or 0) == 1007
        and 396 in act_st
        and exp_r_now < 32
        and not high_sat_printer
    )
    if is_shantang_stock:
        if week_no == 3:
            need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - sat_allow)
            stock_cap = max(need_120 + 80.0, 280.0 - sat_allow)
            mid_cap = stock_cap + 120.0
            r0 = round(0.78 * arch_gold_mult, 2)
            r1 = round(0.62 * arch_gold_mult, 2)
            r2 = round(0.40 * arch_gold_mult, 2)
            r3 = round(0.22 * arch_gold_mult, 2)
        else:
            passive_next = 70.0 + sat_allow
            need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next)
            stock_base = 260.0 if week_no == 4 else 220.0
            stock_cap = max(need_120 + 80.0, stock_base - sat_allow)
            mid_cap = stock_cap + 120.0
            r0 = round(0.85 * arch_gold_mult, 2)
            r1 = round(0.62 * arch_gold_mult, 2)
            r2 = round(0.40 * arch_gold_mult, 2)
            r3 = round((0.24 if week_no <= 2 else 0.22) * arch_gold_mult, 2)
        if is_bliz_ch6 and ch6_fest_reachable and week_no in (1, 2, 3, 4):
            exp_w6_st = int(ch6_sppa_b2) + (0 if ch6_witch_active else 30)
            w6_purple_st = (100.0 + exp_w6_st) / 250.0
            w6_hi_st = max(w6_purple_st, (60.0 / 130.0) * (100.0 + float(ch6_sppa_b2)) / 100.0 + 0.05)
            r1_st_w5 = min(0.84, max(0.58, round(w6_hi_st, 2)))
            r2_st_w5 = min(0.76, r1_st_w5, max(0.50, round(r1_st_w5 - 0.10, 2), round(0.50 + max(0.0, float(ch6_sppa_b2) - 20.0) * 0.0062, 2)))
            r1_st_w4 = min(0.72, r1_st_w5, max(0.56, round(w6_purple_st - 0.02, 2)))
            r2_st_w4 = min(0.62, r2_st_w5, max(0.50, round(r1_st_w4 - 0.06, 2)))
            r1_st_w3 = min(0.67, r1_st_w4, max(0.55, round(r1_st_w4 - 0.01, 2)))
            r2_st_w3 = min(0.59, r2_st_w4, max(0.49, round(r1_st_w3 - 0.05, 2)))
            if week_no == 4:
                r1_min, r2_min, r3_min = r1_st_w4, r2_st_w4, 0.26
            elif week_no == 3:
                r1_min, r2_min, r3_min = r1_st_w3, r2_st_w3, 0.26
            else:
                r1_min = min(0.62, r1_st_w3, max(0.51, round(r1_st_w3 - 0.04, 2)))
                r2_min = min(0.54, r2_st_w3, max(0.44, round(r1_min - 0.06, 2)))
                r3_min = 0.25
            r1 = max(r1, round(r1_min * arch_gold_mult, 2))
            r2 = min(r1, max(r2, round(r2_min * arch_gold_mult, 2)))
            r3 = min(r2, max(r3, round(r3_min * arch_gold_mult, 2)))
            r0 = max(r0, r1)
            sat_ded_st = min(80.0, sat_allow * 0.5) if sat_allow >= 80.0 else 0.0
            c1_st_min = max(need_120 + 100.0 if (not note_egg_done and need_120 > 0.0) else 220.0, (300.0 if week_no == 4 else (280.0 if week_no == 3 else 260.0)) - sat_ded_st)
            stock_cap = max(stock_cap, c1_st_min)
            c2_st_min = max(stock_cap + 200.0, (540.0 if week_no == 4 else (500.0 if week_no == 3 else 470.0)) - sat_ded_st)
            mid_cap = max(mid_cap, c2_st_min)
        return eval_keep_gold_pw4(g, need_120, stock_cap, mid_cap, r0, r1, r2, r3, pot_reserve=pot_reserve)

    # 第1、2、4、5周：老东部下周一均有比赛固定 +70 金（雪原 R8 虽非比赛但送全建材+10 升餐车实测吐金 +86~+136）；
    # 第3周进海滩/温泉 (R22) 与雪原剧本 (ch6/ch7) W5 进 R36 暴风雪均无 +70 比赛金，不虚扣不存在的 +70 金！
    passive_next = sat_for_120 if (week_no == 3 or (is_bliz_now and week_no == 5)) else (70.0 + sat_for_120)
    need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next)  # 已出现笔记或有 80/110 金周六补助时无需凑 120 金！
    if is_bliz_ch6 and ((week_no == 5) or (ch6_fest_reachable and week_no in (1, 2, 3, 4))):
        ch6_tr_ev = calc_ch6_snow_lantern_keep_gold_ev(
            g,
            week_no=week_no,
            arch_key=arch_key,
            arch_gold_mult=arch_gold_mult,
            sat_allow=sat_allow,
            need_120=need_120,
            note_egg_done=note_egg_done,
            pot_reserve=pot_reserve,
            high_sat_printer=high_sat_printer,
            fest_reachable=ch6_fest_reachable,
            witch_active=ch6_witch_active,
            sppa_b2=ch6_sppa_b2,
            diner_lv=ch6_diner_lv,
            lamp_3star=ch6_lamp_3star,
        )
        if ch6_tr_ev is not None:
            return ch6_tr_ev

    if week_no == 3:
        if note_egg_done:
            # 本局已出现/购入 #82 彩蛋笔记（无证据表明一局出现 2 次）：不再需要为它硬攒 120 金，仅保留海滩周买药/跨周消费平滑估价
            need_base = max(0.0, 60.0 - sat_allow)
            buf_cap = need_base + 80.0
            mid_cap = max(buf_cap + 80.0, 240.0)
            r0 = round(0.46 * arch_gold_mult, 2)
            r1 = round(0.34 * arch_gold_mult, 2)
            r2 = round(0.26 * arch_gold_mult, 2)
            r3 = round(0.18 * arch_gold_mult, 2)
            return eval_keep_gold_pw4(g, need_base, buf_cap, mid_cap, r0, r1, r2, r3)
        # 第3周周日(R21)特例：下周是第4周海滩合宿(R22)，周一无比赛(+0金)！必须直接带足 120 金出周日，下周六才有 120 金买彩蛋笔记
        buf_cap = need_120 + 70.0
        mid_cap = max(buf_cap + 80.0, 280.0)
        r0 = round(0.76 * arch_gold_mult, 2)
        r1 = round(0.46 * arch_gold_mult, 2)
        r2 = round(0.32 * arch_gold_mult, 2)
        r3 = round(0.22 * arch_gold_mult, 2)
        return eval_keep_gold_pw4(g, need_120, buf_cap, mid_cap, r0, r1, r2, r3, pot_reserve=pot_reserve)
    if high_sat_printer:
        # 已持有『每周六+80/+110金』印钞机且进入第4~5周：与 W6 双店清仓 (0.40/0.35/0.22) 锚定对齐，
        # 消除旧版 0.24/0.12/0.05 跨周倒挂导致的低金误买 0.333 蓝书问题：
        # - 0~60 金 (0.42)：护住下周平日买药/器材指导书流动底仓（野上 #82 窗口未结时为 0.56）；
        # - 60~180 金 (0.40)：对齐 W6 双店基准，精准拦住蓝书 (0.333) 与常规紫书 (0.400)，仅放行金色 ++ (0.462~0.50+) 与未过 1200 短板大件；
        # - 180~340 金 (0.35)：现金宽裕后顺手收紫书 + (0.400)，仍不抢常规蓝书；
        # - >340 金 (0.18)：真溢出泄洪区，严防继续打工屯钱导致 R48 爆仓。
        has_note_floor = (not note_egg_done) and (need_120 > 0.0)
        c0 = max(60.0, need_120) if has_note_floor else 60.0
        c1 = max(180.0, c0 + 120.0)
        c2 = max(340.0, c1 + 160.0)
        r0 = round((0.56 if has_note_floor else 0.42) * arch_gold_mult, 2)
        r1 = round(0.40 * arch_gold_mult, 2)
        r2 = round(0.35 * arch_gold_mult, 2)
        r3 = round(0.18 * arch_gold_mult, 2)
        return eval_keep_gold_pw4(g, c0, c1, c2, r0, r1, r2, r3)
    buf_cap = 90.0 if note_egg_done else (need_120 + 70.0)
    if week_no <= 4:
        if note_egg_done:
            mid_cap = 200.0
            r1 = round(0.42 * arch_gold_mult, 2)
            r2 = round(0.28 * arch_gold_mult, 2)
            r3 = round(0.19 * arch_gold_mult, 2)
            return eval_keep_gold_pw4(g, 0.0, buf_cap, mid_cap, r1, r1, r2, r3)
        mid_cap = 220.0 if week_no <= 2 else 240.0
        r2_base = 0.30 if week_no <= 2 else 0.31
        g3_base = 0.28 if week_no <= 2 else 0.22
        r0 = round(0.85 * arch_gold_mult, 2)
        r1 = round(0.48 * arch_gold_mult, 2)
        r2 = round(r2_base * arch_gold_mult, 2)
        r3 = round(g3_base * arch_gold_mult, 2)
        return eval_keep_gold_pw4(g, need_120, buf_cap, mid_cap, r0, r1, r2, r3, pot_reserve=pot_reserve)
    # 第5周（仅剩 W6 + W7 双店）：适当低于 W1~W4 以防过度打工，但保持与 W6 双店衔接
    mid_cap = 220.0
    if note_egg_done:
        r1 = round(0.38 * arch_gold_mult, 2)
        r2 = round(0.26 * arch_gold_mult, 2)
        r3 = round(0.14 * arch_gold_mult, 2)
        return eval_keep_gold_pw4(g, 0.0, buf_cap, mid_cap, r1, r1, r2, r3)
    r0 = round(0.76 * arch_gold_mult, 2)
    r1 = round(0.44 * arch_gold_mult, 2)
    r2 = round(0.28 * arch_gold_mult, 2)
    r3 = round(0.15 * arch_gold_mult, 2)
    return eval_keep_gold_pw4(g, need_120, buf_cap, mid_cap, r0, r1, r2, r3, pot_reserve=pot_reserve)


def calc_weekday_store_stat_keep_gold_ev(
    rem_gold: float,
    state: dict,
    *,
    strategy: Optional[dict] = None,
    _precomp: Optional[dict] = None,
) -> float:
    """
    雪原大师 ch6 名雪商店流 W1~W2 低 PPA 窗口（如 R09 刷店前夜，餐车 Lv.3~4 仅 +10%~+15% PPA）
    无复利吃 PPA 纯属性书专用前瞻留金曲线：
    - 保持周末 DP 主曲线 calc_keep_gold_ev 的 W1/W2 封顶 (0.80) 零扰动，严守 T0 笔记彩蛋 #82 与 PROP-02；
    - 仅对含名雪固定减价 (has_nayuki_st) 且可无损跨期平移至 W6/W7 高 PPA (+73%~+103%) 商店兑换的纯属性书，
      采用同源 W3 顺阶商店斜率与仓位（2★名雪+岚山 0.98/0.88/0.21，0★名雪 0.82，保留当周真实 need_120 底仓且全局严格凹），
      精准拦截低 PPA 下的 70~100 金低效大件（~0.88~0.98 EV/g）同时放行 15~30 金高 ROI 书与溢仓泄洪；
    - 无名雪原价商店流（45/60 金蓝书本身仅 ~0.815 EV/g）、非 ch6、非商店流、W3+、餐车已达 Lv.6 (sppa_b2 >= 20) 或 650 金任务期
      与 calc_keep_gold_ev 100% 比特一致。
    """
    return calc_keep_gold_ev(
        rem_gold,
        state,
        strategy=strategy,
        _precomp=_precomp,
        _ch6_w12_store_stat_fwd=True,
    )


def detect_lineup_archetype(state: dict, strategy: Optional[dict] = None) -> dict:
    """
    流派策略判定（走稳妥不误伤口径）：
    - 仅当用户主动选择非训练流策略（store_flow / gacha_flow / minigame_flow）时，才启用对应的实验性流派倍率与提醒；
    - 默认训练流（training_flow）或未传 strategy 时，无论上场阵容凑巧带了几名商店/扭蛋/小游戏角色，全部系数严格保持中性 (1.0 / 0.0 / False)，对已实测的训练流模型 0 副作用；
    - 仍会按 characters.json `edu_stream` 计算阵容自然倾向 `detected_archetype` 与 `stream_counts` 供展示/调试参考。
    """
    neutral = {
        "archetype": "training",
        "label": "训练流",
        "badge": "",
        "is_experimental": False,
        "warning": "",
        "detected_archetype": "training",
        "core_names": [],
        "stream_counts": {},
        "work_ev_bonus": 0.0,
        "gasha_ev_mult": 1.0,
        "minigame_ev_mult": 1.0,
        "shop_stat_weekend_buy": False,
        "keep_gold_mult": 1.0,
        "note": "",
    }
    main_id = state.get("main_char_id")
    tm_ids = [int(c) for c in (state.get("teammate_char_ids") or []) if c]
    lineup_set = set(tm_ids)
    if main_id:
        lineup_set.add(int(main_id))

    detected_arch, stream_counts = infer_lineup_archetype(state)

    eff_strategy = resolve_turn_strategy(strategy, state) if strategy is not None else None
    strat_meta = get_strategy_meta(eff_strategy) if eff_strategy is not None else get_strategy_meta("training_flow")
    archetype = str(strat_meta.get("archetype") or "training")
    is_custom_strat = bool(strat_meta.get("is_custom", False))
    is_exp = bool(strat_meta.get("experimental", False)) and archetype != "training" and not is_custom_strat

    def _dyn_keep_gold_ratio(ref_gold: float) -> float:
        ref_st = dict(state)
        ref_st["active_gold_task"] = None
        ref_st["active_wish_tasks"] = []
        ref_st["exp_round"] = min(35, max(1, infer_exp_round(state)))
        base_kg = calc_keep_gold_ev(ref_gold, ref_st, strategy=get_default_strategy())
        arch_kg = calc_keep_gold_ev(ref_gold, ref_st, strategy=eff_strategy)
        return round(arch_kg / max(1.0, base_kg), 3)

    if archetype == "store":
        core_names = [
            get_char_short_name(c)
            for c in (1045, 1041, 1011, 1019, 1038, 1006, 1016, 1010, 1023, 1040, 1047, 1037)
            if c in lineup_set
        ][:3]
        core_tag = "+".join(core_names) if core_names else ("自定义" if is_custom_strat else ("实验" if is_exp else "实测"))
        badge = (
            f"🧩{strat_meta.get('short_label', '自定义')}({core_tag})"
            if is_custom_strat
            else (
                (f"🧪商店流·实验({core_tag})" if core_names else "🧪商店流·实验")
                if is_exp
                else (f"🛒商店流({core_tag})" if core_names else "🛒商店流")
            )
        )
        dyn_kg_mult = _dyn_keep_gold_ratio(200.0)
        return {
            "archetype": "store",
            "label": strat_meta.get("short_label", "商店流") if is_custom_strat else "商店流",
            "badge": badge,
            "is_experimental": is_exp,
            "warning": (
                "商店流策略尚未实机充分测试，请谨慎试用；欢迎通过反馈入口或 GitHub Issue 分享建议与日志"
                if is_exp
                else ""
            ),
            "detected_archetype": detected_arch,
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 4.0,
            "gasha_ev_mult": 0.85,
            "minigame_ev_mult": 0.94,
            "shop_stat_weekend_buy": True,
            "keep_gold_mult": dyn_kg_mult,
            "note": (
                f"🧪 商店流·实验版({core_tag})：周末除 #82 彩蛋笔记外优先打工攒金、尽量清空商店高优属性/道具（实验版持续校准中）"
                if is_exp
                else f"🛒 商店流({core_tag})：周末除 #82 彩蛋笔记外优先打工攒金、尽量清空商店高优属性/道具"
            ),
        }
    if archetype == "gacha":
        core_names = [
            get_char_short_name(c)
            for c in (1037, 1029, 1036, 1021, 1033, 1032, 1004, 1025, 1003)
            if c in lineup_set
        ][:3]
        core_tag = "+".join(core_names) if core_names else ("自定义" if is_custom_strat else "实验")
        badge = (
            f"🧩{strat_meta.get('short_label', '自定义')}({core_tag})"
            if is_custom_strat
            else (f"🧪扭蛋流·实验({core_tag})" if core_names else "🧪扭蛋流·实验")
        )
        gasha_prof = calc_gacha_lineup_profile(state, strategy)
        dyn_gasha_mult = round(float(gasha_prof.get("stat_mult", 1.4) or 1.4), 3)
        dyn_kg_mult = _dyn_keep_gold_ratio(260.0)
        return {
            "archetype": "gacha",
            "label": strat_meta.get("short_label", "扭蛋流") if is_custom_strat else "扭蛋流",
            "badge": badge,
            "is_experimental": is_exp,
            "warning": (
                "扭蛋流策略尚未实机充分测试，请谨慎试用；欢迎通过反馈入口或 GitHub Issue 分享建议与日志"
                if is_exp
                else ""
            ),
            "detected_archetype": detected_arch,
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 4.0,
            "gasha_ev_mult": dyn_gasha_mult,
            "minigame_ev_mult": 0.96,
            "shop_stat_weekend_buy": False,
            "keep_gold_mult": dyn_kg_mult,
            "note": f"🧪 扭蛋流·实验版({core_tag})：提高周末高阶扭蛋权重，优先保足 120 金防踏空彩蛋（实验版持续校准中）",
        }
    if archetype == "minigame":
        core_names = [get_char_short_name(c) for c in (1015, 1017, 1018, 1022, 1028, 1039, 1042) if c in lineup_set][:3]
        core_tag = "+".join(core_names) if core_names else ("自定义" if is_custom_strat else "实验")
        badge = (
            f"🧩{strat_meta.get('short_label', '自定义')}({core_tag})"
            if is_custom_strat
            else (f"🧪小游戏流·实验({core_tag})" if core_names else "🧪小游戏流·实验")
        )
        mg_prof = calc_minigame_lineup_profile(state, strategy)
        dyn_mg_mult = round(
            float(mg_prof.get("pct_mult", 1.0) or 1.0)
            * (100.0 + float(mg_prof.get("flat_add", 0.0) or 0.0))
            / 100.0,
            3,
        )
        dyn_kg_mult = _dyn_keep_gold_ratio(200.0)
        return {
            "archetype": "minigame",
            "label": strat_meta.get("short_label", "小游戏流") if is_custom_strat else "小游戏流",
            "badge": badge,
            "is_experimental": is_exp,
            "warning": (
                "小游戏流策略尚未实机充分测试，请谨慎试用；欢迎通过反馈入口或 GitHub Issue 分享建议与日志"
                if is_exp
                else ""
            ),
            "detected_archetype": detected_arch,
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 2.0,
            "gasha_ev_mult": 0.96,
            "minigame_ev_mult": dyn_mg_mult,
            "shop_stat_weekend_buy": False,
            "keep_gold_mult": dyn_kg_mult,
            "note": f"🧪 小游戏流·实验版({core_tag})：提升 3 号电玩城小游戏周末优先级（实验版持续校准中）",
        }

    neutral["detected_archetype"] = detected_arch
    neutral["stream_counts"] = stream_counts
    return neutral
