#!/usr/bin/env python3
"""
ev_engine.py — 平日训练 EV 评分、剧情事件决策、周末双步 DP 与商店寻优引擎。
单向分层 L3c：仅依赖标准库、edu_log_parser、coach_catalogs、edu_state_machine 与 equipment_advisor。
"""

from __future__ import annotations

import html
import json
import math
import re
from typing import Optional

from coach_catalogs import (
    CHARACTER_DB,
    CLARICE_PS_THRESH_BY_LV,
    DEFAULT_P5_FACILITY_WEIGHTS,
    FACILITY_MAIN_DELTA_IDX6,
    FACILITY_MAIN_DELTA_NORMAL,
    FACILITY_PS_COST_DELTA_NORMAL,
    FACILITY_PS_HEAL_DELTA_IDX6,
    FACILITY_STAT_TOPOLOGY,
    FACILITY_SUB_DELTA_IDX6,
    FACILITY_SUB_DELTA_NORMAL,
    FACILITY_UPGRADE_STEPS,
    FIXED_STAT_BASE_W,
    GASHAPON_CFG_NOTES,
    KNOWN_EVENT_NOTES,
    MINIGAME_CFG_CATALOG,
    MOCHIZUKI_PS_THRESH_BY_LV,
    NON_CRIT_EQUIPMENT_IDS,
    SHOP_BUFF_STATE_META,
    SHORT_STAT_NAMES,
    STAT_NAMES,
    STAT_NAME_TO_ID,
    STORE_ITEM_CATALOG,
    TRAIN_NAMES,
    get_active_focus,
    get_char_rec_stats,
    get_char_short_name,
    get_equip_pref_stat,
    get_whistle_awake_level,
)
from edu_log_parser import apply_facility_book_purchase
from edu_state_machine import (
    clone_state_snapshot,
    get_ps_max,
    infer_exp_round,
)
from equipment_advisor import check_lineup_and_equip_synergy

# 本地内部兼容绑定（避免模块内改写大量已有引用）
_get_equip_pref_stat = get_equip_pref_stat
_get_whistle_awake_level = get_whistle_awake_level
_MOCHIZUKI_PS_THRESH_BY_LV = MOCHIZUKI_PS_THRESH_BY_LV
_CLARICE_PS_THRESH_BY_LV = CLARICE_PS_THRESH_BY_LV
_apply_facility_book_purchase = apply_facility_book_purchase


def calc_real_stat_gain(cur_v: int, max_v: int, raw_gain: float, apply_1200_discount: bool = True) -> int:
    """
    计算游戏内当场面板真实的单次属性增加量：
    1. 属性上限硬截断 (property_max_tbl)：已达或超过 max_v 的部分直接归零（+0）；
    2. 全局 1200 属性折半线 (2026-12-02 64/64 实机日志实锤)：
       平时训练（含彩圈乘区）与所有 sub_type=20 固定属性获取（商店道具/街机/扭蛋/事件/老虎机/驻留队友）
       统一在当前属性 <1200 区间享受 100% 面板入账，跨过或处于 >=1200 区间向下取整折半 (// 2)。
    """
    if raw_gain <= 0 or cur_v >= max_v:
        return 0
    raw_i = int(round(raw_gain))
    if apply_1200_discount:
        below_1200 = max(0, min(raw_i, 1200 - cur_v))
        above_1200 = max(0, raw_i - below_1200)
        eff = below_1200 + (above_1200 // 2)
    else:
        eff = raw_i
    return min(eff, max(0, max_v - cur_v))


def calc_raw_cap_headroom(cur_v: int, max_v: int) -> int:
    """
    计算从当前面板值 cur_v 填满上限 max_v 最多可吸收的「折半前原始属性点」容量：
    - max_v <= 1200：全程不折半，容量 = max_v - cur_v；
    - cur_v >= 1200：每 2 点原始属性才占 1 点上限空间，容量 = (max_v - cur_v) * 2；
    - 跨 1200 区间：1200 以下按 1:1，1200 以上按 2:1。
    """
    if cur_v >= max_v:
        return 0
    if max_v <= 1200:
        return max_v - cur_v
    if cur_v >= 1200:
        return (max_v - cur_v) * 2
    return (1200 - cur_v) + (max_v - 1200) * 2


def estimate_under_1200_final_prob(
    cur_v: int,
    max_v: int,
    rem_trains: int,
    raw_gain: float = 0.0,
) -> float:
    """
    基于全局 1200 折半与「终局路径无关定理」（2026-12-02 64/64 实机日志 + 50 局 7,011 回合样本拟合）：
    估算某维属性在毕业结算时仍停留在 <1200（即本次加点能真实保留 1.0x 终局分而非 0.5x）的概率 p_under：
    - cur_v >= 1200：已过线，终局必 >=1200 → 0.0；
    - max_v <= 1200：上限不超 1200，绝不会折半 → 1.0；
    - rem_trains <= 0（R48 毕业前最后清仓，后续无训练挤出 1200 缓冲）：精确按本次落在 <1200 的占比计算；
    - 一般情况：用实测拟合参数 (mu = 40*rem + 10, sigma = max(40, 32*sqrt(rem)), Brier=0.0651) 平滑计算。
    """
    if cur_v >= 1200:
        return 0.0
    if max_v <= 1200:
        return 1.0
    if rem_trains <= 0:
        if raw_gain <= 0:
            return 1.0
        below = max(0.0, min(float(raw_gain), float(1200 - cur_v)))
        return below / float(raw_gain)
    mid_gap = max(0.0, 1200.0 - (float(cur_v) + 0.5 * max(0.0, float(raw_gain))))
    if mid_gap <= 0.0:
        return 0.0
    mu = 40.0 * float(rem_trains) + 10.0
    sigma = max(40.0, 32.0 * math.sqrt(float(rem_trains)))
    z = max(-12.0, min(12.0, (mid_gap - mu) / sigma))
    return 1.0 / (1.0 + math.exp(-z))


def calc_1200_marginal_weight(
    st_id: int,
    props: dict,
    prop_max: dict,
    rem_trains: int,
    raw_gain: float = 0.0,
) -> float:
    """
    将各维的终局 1200 边际收益 m_k = 1.0 + P(终局<1200) 相对当前六维均值 mean_m 归一化：
    - 1 EV 锚定为「本局常规属性产出的 1 点原始属性当量」；
    - 六维均必破 1200、开局全 200 或全上限 <=1200 时均严格收敛为 1.000（与训练/体力/设施/老虎机严格同尺）；
    - 第 5 周 1100 弹跳（95% 必破 1200）与 1391 防守同权，彻底消除「未过线虚高 2 倍」误导；
    - 第 6 周真过不了 1200 的冷门短板维与 R48 毕业清仓自动享受高达 2.0x 终局红利。
    """
    m_vals = []
    for k in range(101, 107):
        cv = int(props.get(k, 200))
        mv = int(prop_max.get(k, 1600))
        m_vals.append(1.0 + estimate_under_1200_final_prob(cv, mv, rem_trains, 0.0))
    mean_m = sum(m_vals) / 6.0 if m_vals else 1.0
    cur_v = int(props.get(st_id, 200))
    max_v = int(prop_max.get(st_id, 1600))
    # 仅在 rem_trains <= 0（毕业前 R48 清仓，无后续训练缓冲）按精确跨 1200 占比算 raw_gain；
    # 其余回合与 mean_m 保持严格同口径边际评估（raw_gain=0.0），确保全六维相同时严格等于 1.000。
    eff_probe = raw_gain if rem_trains <= 0 else 0.0
    m_target = 1.0 + estimate_under_1200_final_prob(cur_v, max_v, rem_trains, eff_probe)
    return m_target / max(1e-6, mean_m)


def calc_stat_gain_ev(
    st_id: int,
    raw_gain: float,
    props: dict,
    prop_max: dict,
    strategy: dict = None,
    round_num: int = 20,
    apply_1200_discount: bool = True,
    rem_trains: int = 10,
) -> tuple[float, int]:
    """
    统一将原始固定属性加点 raw_gain（扭蛋/街机小游戏/商店属性道具/剧情固定加点）转化为
    (终局边际等效属性当量 EV, 当场面板真实入账属性点 real_gain)：
    - real_gain 严格反映点下去这一瞬间面板实际增加的点数（含 >=1200 折半与上限截断，供界面提示与属性递推）；
    - EV 采用「全局 1200 折半 + 终局路径无关定理」统一口径：
      * 先按 calc_raw_cap_headroom() 截断超出上限 max_v 的溢出原始点；
      * 再乘以相对六维均值的终局 1200 边际权重 calc_1200_marginal_weight()（终局必过 1200 维度约 1.0x，
        真过不了 1200 的收官短板维或 R48 清仓自动升至最高 2.0x）；
      * 若 apply_1200_discount=False（如 1152 老板的赠礼+ 真正免折半），在过线区享 2.0/mean_m 真实双倍价值；
    - 若开启专项偏科 (focus_stat == st_id)，对目标属性叠乘特化倍率并适度放宽衰减线（溢出仍严格归 0）；
    - 若后续仍有训练回合 (rem_trains > 0) 且逼近上限 (>=92%)，附加防溢出衰减系数；仅在中后期 (rem_trains <= 10) 真短板 (<45%上限) 时给予温和补齐倾斜。
    """
    cur_v = int(props.get(st_id, 200))
    max_v = int(prop_max.get(st_id, 1600))
    real_gain = calc_real_stat_gain(cur_v, max_v, raw_gain, apply_1200_discount=apply_1200_discount)
    if real_gain <= 0:
        return 0.0, 0
    if apply_1200_discount:
        eff_raw = min(float(raw_gain), float(calc_raw_cap_headroom(cur_v, max_v)))
        if eff_raw <= 0.0:
            return 0.0, 0
        w_1200 = calc_1200_marginal_weight(st_id, props, prop_max, rem_trains, raw_gain=eff_raw)
    else:
        eff_raw = float(real_gain)
        m_vals = [
            1.0 + estimate_under_1200_final_prob(int(props.get(k, 200)), int(prop_max.get(k, 1600)), rem_trains, 0.0)
            for k in range(101, 107)
        ]
        mean_m = sum(m_vals) / 6.0 if m_vals else 1.0
        w_1200 = 2.0 / max(1e-6, mean_m)

    focus_st, focus_bonus = get_active_focus(strategy)
    is_focus_stat = bool(focus_st and int(st_id) == focus_st)
    strat_stat_w = ((strategy or {}).get("weights") or {}).get("stat_base_value") or {}
    bw = float(strat_stat_w.get(str(int(st_id)), FIXED_STAT_BASE_W.get(int(st_id), 1.0)))
    if is_focus_stat:
        bw = bw * focus_bonus
    if rem_trains <= 0:
        return round(eff_raw * w_1200 * bw, 1), real_gain

    ratio = (cur_v + real_gain * 0.5) / max(1, max_v)
    decay_thresh = 0.94 if is_focus_stat else 0.92
    if ratio >= decay_thresh:
        prox_mult = 0.72
    elif ratio < 0.45 and rem_trains <= 10:
        prox_mult = 1.08
    else:
        prox_mult = 1.0
    return round(eff_raw * w_1200 * bw * prox_mult, 1), real_gain


def classify_shared_story_event(ev_id: str, ev_name: str, state: dict = None) -> Optional[str]:
    """
    将剧情事件统一归类到「通用日程/事件模板」或「角色专属心愿链」：
    - 优先级 1：91xxxx / 910xxxx 严格识别为角色专属心愿链 ("char_wish")，绝不误判为集训/许愿；
    - 优先级 2：全角色完全一致的固定日程三选一（R10 集训 "camp_r10"、R36 许愿 "wish_r36"）；
    - 优先级 3：全角色统一结构的通用事件模板（角色/经理技能事件 "skill_event"、
                加练事件 "extra_train"、器材冒头事件 "equip_burst"、球星卡日常 "card_daily"）。
    """
    eid_str = str(ev_id or "").strip()
    eid_num = int(eid_str) if eid_str.isdigit() else 0
    ename = str(ev_name or "")

    # 1. 角色专属心愿剧情链（91xxxx / 910xxxx）：不同角色差异化核心，严禁与集训/许愿混淆
    if (910000 <= eid_num <= 919999) or (9100000 <= eid_num <= 9199999):
        return "char_wish"

    # 2. R10 集训三选一（全角色固定同一天出现，条件与奖励完全一致，仅剧情文案不同）
    if "集训" in ename or (81001 <= eid_num <= 81034) or eid_num in (5200182, 5200186):
        return "camp_r10"

    # 3. R36 许愿三选一（全角色固定同一天出现，奖励统一为 双推荐+20 / +40体 / +50金）
    if "许愿" in ename or (81035 <= eid_num <= 81065) or eid_num in (5200190, 5200192):
        return "wish_r36"

    # 4. 角色/经理技能事件（统一 1=婉拒+10体 / 2=答应得随机比赛技能）
    if "技能事件" in ename or (5300220 <= eid_num <= 5300299):
        return "skill_event"

    # 5. 加练事件（注意：老角色多为 1=婉拒+10体/2=陪练，20090+ 新角色部分反序，由对偶补全保序）
    if "加练事件" in ename or ("失败" not in ename and ((15000 <= eid_num <= 15099) or (20080 <= eid_num <= 20150))):
        return "extra_train"

    # 6. 器材冒头事件（1=获得属性 / 2=获得属性上限）
    if (31000000 <= eid_num <= 31999999) or ("一砖入魂" in ename) or ("起跳之星" in ename):
        return "equip_burst"

    # 7. 日常球星卡事件（100001..100200）
    if 100001 <= eid_num <= 100200:
        return "card_daily"

    return None


def _infer_event_branches(ev_id: str, ev_name: str, event_db: dict, state: dict = None) -> dict:
    """获取或按通用模板 / 事件 ID 段自动推导事件各选项的基础属性/精力/金币/上限收益结构。"""
    eid_num = int(ev_id) if str(ev_id).isdigit() else 0
    existing = json.loads(json.dumps(event_db.get(str(ev_id), {}).get("branches", {})))
    shared_kind = classify_shared_story_event(str(ev_id), ev_name, state=state)

    if shared_kind == "camp_r10":
        existing.setdefault("1", {"count": 0, "effect_id": 400011, "ps": -20, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = -20
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"]["label"] = "和其他学校比赛的机会"
        existing["1"]["est_stat_ev"] = 32.0

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 30, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 30
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"]["label"] = "全队出游的休息日(⚡+30体)"

        # 实证修正：26/26局日志证实 R36『许愿事件』为第6周周一 100% 必出固定事件（即使 R10 集训选2回+30体也必出许愿），选3不再虚增开启许愿的 chain_ev
        existing.setdefault("3", {"count": 0, "effect_id": None, "ps": 0, "coins": 30, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 30
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"]["label"] = "满足队友的愿望(💰+30金)"
        existing["3"].pop("chain_ev", None)
    elif shared_kind == "wish_r36":
        rec_stats = get_char_rec_stats(state or {})
        rec_props = {str(st_id): 20 for st_id in rec_stats}
        rec_names_str = "/".join(STAT_NAMES.get(st_id, str(st_id)) for st_id in rec_stats)
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 0
        existing["1"]["coins"] = 0
        existing["1"]["props"] = rec_props
        existing["1"]["max_props"] = {}
        existing["1"].pop("est_stat_ev", None)
        existing["1"]["label"] = f"选项1(推荐属性{rec_names_str}各+20)"

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 40, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 40
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"]["label"] = "选项2(大回体⚡+40)"

        existing.setdefault("3", {"count": 0, "effect_id": None, "ps": 0, "coins": 50, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 50
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"]["label"] = "选项3(金币💰+50)"
    elif shared_kind == "skill_event":
        is_mgr_skill = (eid_num == 5300226) or ("经理" in str(ev_name or ""))
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({
            "ps": 10,
            "coins": 0,
            "props": {},
            "max_props": {},
            "label": "选项1(维持原计划·⚡精力+10)" if is_mgr_skill else "选项1(婉拒邀请·⚡精力+10)",
        })
        existing["1"].pop("est_stat_ev", None)

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].update({
            "ps": 0,
            "coins": 0,
            "props": {},
            "max_props": {},
            "est_stat_ev": 17.5,
            "label": "选项2(临时改练法·获得随机比赛技能)" if is_mgr_skill else "选项2(热情答应·获得随机比赛技能)",
        })
    elif shared_kind == "extra_train":
        # 加练事件实测规律（18/18 角色全命中）：
        # - ID <= 20089（15001~15046 及 20082~20088）：选项 1=婉拒加练(⚡精力+10, eff=392)，选项 2=陪同加练(💪推荐属性+10, eff=439)；
        # - ID >= 20090（先斗/真崎/降旗/希雅等新角色）：选项 1/2 严格反序（1=陪同加练，2=婉拒加练）。
        # 若库里已观测到任意一侧分支，优先按实测分支对称补全；两侧均未收录时按 20090 分界线自动模板化，新角色 0 接管。
        def _is_decline(br: dict) -> bool:
            return int(br.get("effect_id") or 0) == 392 or int(br.get("ps") or 0) >= 10

        def _is_accept(br: dict) -> bool:
            return int(br.get("effect_id") or 0) == 439 or (
                int(br.get("ps") or 0) == 0 and (bool(br.get("props")) or float(br.get("est_stat_ev") or 0) > 0)
            )

        b1 = existing.get("1")
        b2 = existing.get("2")
        if not b1 and not b2 and eid_num > 0:
            reversed_order = (eid_num >= 20090)
            decline_key, accept_key = ("2", "1") if reversed_order else ("1", "2")
            existing[decline_key] = {
                "count": 0,
                "effect_id": 392,
                "ps": 10,
                "coins": 0,
                "props": {},
                "max_props": {},
                "label": f"选项{decline_key}(婉拒加练·⚡精力+10)",
            }
            existing[accept_key] = {
                "count": 0,
                "effect_id": 439,
                "ps": 0,
                "coins": 0,
                "props": {},
                "max_props": {},
                "est_stat_ev": 18.0,
                "label": f"选项{accept_key}(陪同加练·💪属性+5~10+队友成长)",
            }
            b1 = existing.get("1")
            b2 = existing.get("2")
        if b1 and not b2:
            if _is_decline(b1):
                existing["2"] = {
                    "count": 0,
                    "effect_id": 439,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "est_stat_ev": 18.0,
                    "label": "选项2(陪同加练·💪属性+5~10+队友成长)",
                }
            elif _is_accept(b1):
                existing["2"] = {
                    "count": 0,
                    "effect_id": 392,
                    "ps": 10,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "label": "选项2(婉拒加练·⚡精力+10)",
                }
        elif b2 and not b1:
            if _is_decline(b2):
                existing["1"] = {
                    "count": 0,
                    "effect_id": 439,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "est_stat_ev": 18.0,
                    "label": "选项1(陪同加练·💪属性+5~10+队友成长)",
                }
            elif _is_accept(b2):
                existing["1"] = {
                    "count": 0,
                    "effect_id": 392,
                    "ps": 10,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "label": "选项1(婉拒加练·⚡精力+10)",
                }
        for bk in ("1", "2"):
            br = existing.get(bk)
            if not br:
                continue
            if _is_decline(br):
                br["ps"] = max(10, int(br.get("ps") or 0))
                br.setdefault("label", f"选项{bk}(婉拒加练·⚡精力+10)")
                if not br.get("label"):
                    br["label"] = f"选项{bk}(婉拒加练·⚡精力+10)"
            elif _is_accept(br):
                if not br.get("props") and not br.get("max_props") and not br.get("est_stat_ev"):
                    br["est_stat_ev"] = 18.0
                if not br.get("label"):
                    br["label"] = f"选项{bk}(陪同加练·💪属性+5~10+队友成长)"
    elif shared_kind == "equip_burst":
        # 器材冒头二选一（如一砖入魂 101投射 / 起跳之星 102弹跳）：1=加属性(+40)，2=加上限(+40~70)
        stat_k = None
        for br in existing.values():
            for d_key in ("props", "max_props"):
                d_map = br.get(d_key) or {}
                if d_map:
                    stat_k = str(next(iter(d_map.keys())))
                    break
            if stat_k:
                break
        if not stat_k:
            if "一砖入魂" in str(ev_name or "") or str(ev_id).startswith("3100301") and eid_num <= 31003012:
                stat_k = "101"
            elif "起跳之星" in str(ev_name or "") or eid_num == 31003013:
                stat_k = "102"
        if stat_k and stat_k.isdigit():
            st_nm = STAT_NAMES.get(int(stat_k), stat_k)
            if "1" not in existing:
                existing["1"] = {
                    "count": 0,
                    "effect_id": 1,
                    "ps": 0,
                    "coins": 0,
                    "props": {stat_k: 40},
                    "max_props": {},
                    "label": f"选项1(获得{st_nm}属性+40)",
                }
            elif not existing["1"].get("label"):
                v1 = (existing["1"].get("props") or {}).get(stat_k, 40)
                existing["1"]["label"] = f"选项1(获得{st_nm}属性+{v1})"

            if "2" not in existing:
                existing["2"] = {
                    "count": 0,
                    "effect_id": 2,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {stat_k: 40},
                    "label": f"选项2(获得{st_nm}上限+40)",
                }
            elif not existing["2"].get("label"):
                v2 = (existing["2"].get("max_props") or {}).get(stat_k, 40)
                existing["2"]["label"] = f"选项2(获得{st_nm}上限+{v2})"
    elif eid_num == 70 or "70熟练度" in ev_name:
        cap_70 = 80
        existing.setdefault("1", {"count": 0, "effect_id": 41004181, "ps": 40, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 40
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"]["label"] = "选项1(大回体⚡+40)"

        # 实证修正：选项2为六维随机1项属性上限+80，强制清空历史按字典累加的多维 max_props 脏数据
        existing.setdefault("2", {"count": 0, "effect_id": 41004182, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 0
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"]["random_max_prop"] = cap_70
        existing["2"]["label"] = f"选项2(随机1项上限📈+{cap_70})"

        existing.setdefault("3", {"count": 0, "effect_id": 41004183, "ps": 0, "coins": 40, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 40
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"]["label"] = "选项3(金币💰+40)"
    elif eid_num == 71 or "100熟练度" in ev_name:
        # 支援口哨 1 星觉醒词条(effect 2206)将 70/100 熟上限事件升级至合计 210 点（80 + 130 = 210；0觉为 +100）
        cap_71 = 130 if _get_whistle_awake_level() >= 1 else 100
        existing.setdefault("1", {"count": 0, "effect_id": 41004184, "ps": 70, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 70
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"]["label"] = "选项1(超大幅回体⚡+70)"

        # 实证修正：选项2为六维随机1项属性上限+130/+100，严禁把多次随机命中的不同属性叠成五维齐加
        existing.setdefault("2", {"count": 0, "effect_id": 41004185, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 0
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"]["random_max_prop"] = cap_71
        existing["2"]["label"] = f"选项2(随机1项上限📈+{cap_71})"

        existing.setdefault("3", {"count": 0, "effect_id": 41004186, "ps": 0, "coins": 50, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 50
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"]["label"] = "选项3(金币💰+50)"
    elif eid_num == 400105 or "理事长的神秘理疗" in ev_name:
        # 实证修正：选项1稳定+10体(eff=401)；选项2(eff=402/403)与选项3(eff=404/405)均为成功给随机1项属性~+30、失败扣10体的概率赌博
        existing.setdefault("1", {"count": 0, "effect_id": 401, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "选项1(稳健回体⚡+10)"})

        for b_k, eff_k, r_gain in (("2", 402, 30), ("3", 404, 31)):
            existing.setdefault(b_k, {"count": 0, "effect_id": eff_k, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
            existing[b_k].update({
                "ps": 0,
                "coins": 0,
                "props": {},
                "max_props": {},
                "random_prop": r_gain,
                "win_rate": 0.50,
                "fail_ps": -10,
                "label": f"选项{b_k}(🎲50%随机1项+{r_gain}/50%⚡-10)",
            })
            existing[b_k].pop("est_stat_ev", None)
    elif eid_num == 5200094 or "神秘的梦" in ev_name:
        # 实证修正：选项1稳定+10体(eff=417)；选项3大成功(eff=420, 3/5)真·全六维各+10(≥1200折半+5)，失败(eff=418, 2/5)精力-10且0属性
        existing.setdefault("1", {"count": 0, "effect_id": 417, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "选项1(稳回精力⚡+10)"})

        existing.setdefault("2", {"count": 0, "effect_id": 419, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].update({
            "ps": 0,
            "coins": 0,
            "props": {},
            "max_props": {},
            "random_prop": 30,
            "win_rate": 0.50,
            "fail_ps": -10,
            "label": "选项2(🎲50%随机1项+30/50%⚡-10)",
        })
        existing["2"].pop("est_stat_ev", None)

        all6_ten = {str(k): 10 for k in (101, 102, 103, 104, 105, 106)}
        existing.setdefault("3", {"count": 0, "effect_id": 420, "ps": 0, "coins": 0, "props": all6_ten, "max_props": {}})
        existing["3"].update({
            "ps": 0,
            "coins": 0,
            "props": all6_ten,
            "max_props": {},
            "win_rate": 0.55,
            "fail_ps": -10,
            "label": "选项3(🎲55%全六维各+10/45%⚡-10)",
        })
        existing["3"].pop("est_stat_ev", None)
    elif eid_num == 5100005 or "海边的波子汽水" in ev_name:
        # 海滩合宿周三(R24)单节点自动随机奖励：服务器在 +20/+30/+60体 与 全六维各+10 之间随机发一种，并非同时获得
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 35, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({
            "ps": 35,
            "coins": 0,
            "props": {},
            "max_props": {},
            "label": "海滩自动随机奖励(⚡+20~60体 或 全六维各+10)",
        })
    elif shared_kind == "card_daily":
        existing.setdefault("1", {"count": 0, "effect_id": 7000, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 10
        existing["1"].setdefault("label", "选项1(上/左·稳回精力)")

        existing.setdefault("2", {"count": 0, "effect_id": eid_num - 92922, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].setdefault("label", "选项2(下/右·加属性或上限)")
        if not existing["2"].get("props") and not existing["2"].get("max_props"):
            existing["2"]["est_stat_ev"] = 15.5

    return existing


def has_doumeki_in_lineup(state: dict) -> bool:
    """判定 5 人阵容中是否包含百目鬼 剑 (1013，解锁每周六『周末加训』weekend_train=true)。"""
    if state.get("weekend_train"):
        return True
    if state.get("main_char_id") == 1013:
        return True
    return 1013 in (state.get("teammate_char_ids") or [])


def has_doumeki_star2(state: dict) -> bool:
    """判定 5 人阵容中是否包含 2 星及以上百目鬼 剑 (1013，心结 10132 解锁周六/周日任选一天加训)。"""
    if not has_doumeki_in_lineup(state):
        return False
    char_talents = state.get("char_talents") or {}
    tmap = char_talents.get(1013) or char_talents.get("1013") or {}
    return tmap.get(10132, 0) > 0 or tmap.get("10132", 0) > 0


def is_note_egg_exhausted(state: dict) -> bool:
    """
    判定本局是否已出现过或已购入 #82『直接计算一次笔记』彩蛋。
    目前无证据表明一局内会出现两次笔记彩蛋：一旦本局已刷出过（含当回合扭蛋池正展示 #82）或已购入，
    后续将取消一切以「留金币买笔记彩蛋」为目的的策略倾向（当回合对眼前这颗 #82 本身的购买推荐不受影响）。
    """
    if not isinstance(state, dict):
        return False
    if bool(state.get("note_egg_bought", False)) or bool(state.get("note_egg_seen", False)):
        return True
    g_list = state.get("gashapon_list") or []
    return any(int(item.get("cfg_id", 0) or 0) == 82 for item in g_list)


def get_stamina_unit_ev(state: dict, ps_override: int = None) -> float:
    """
    全局统一的 1 点不溢出精力（体力）边际有效属性当量 (EV)：
    - 每 25 点精力约等于 0.9~1.0 个完整训练回合门票（含主副属性、队友合训乘区、器材熟练度、经理吹哨能量与设施升级复利），
      或周末免去寝室休息从而腾出 1 动抽扭蛋/急招打工；
    - 第 3 周（海滩合宿备战周）与第 4 周（海滩合宿全 Lv5 满级训练周）享 1.15x 黄金周精力溢价；
    - 毕业前最后 1 训后精力价值归零（含百目鬼阵容延后至 R48 周六加训后归零）。
    """
    ps = int(ps_override if ps_override is not None else state.get("ps", 130))
    exp_r = int(state.get("exp_round", 0) or 0)
    round_num = int(state.get("round", 1) or 1)
    if has_doumeki_in_lineup(state) and exp_r > 0:
        if exp_r >= 48:
            return 0.15
        if exp_r >= 46:
            return 0.45 if ps <= 55 else 0.18
    elif exp_r >= 46 if exp_r > 0 else round_num >= 28:
        return 0.15

    week_no = (exp_r - 1) // 7 + 1 if exp_r > 0 else ((round_num - 1) // 4 + 1)
    beach_mult = 1.15 if (16 <= exp_r <= 26 or week_no in (3, 4)) else 1.0

    if ps <= 55:
        base_u = 1.65
    elif ps <= 85:
        base_u = 1.45
    elif ps <= 102:
        base_u = 1.15
    elif ps <= 115:
        base_u = 0.72
    else:
        base_u = 0.40
    return round(base_u * beach_mult, 2)


def evaluate_story_event(ev_id: str, ev_name: str, state: dict, strategy: dict, event_db: dict):
    """
    当触发 [EDU_MODEL]_LoadStory + [SCENARIO]进入选择节点 时，
    使用与训练/周末完全统一的【有效属性当量 EV】对每个事件选项动态算分并排序推荐。
    """
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    w = strategy["weights"]["stat_base_value"]
    focus_st, focus_bonus = get_active_focus(strategy)
    rem_trains = get_remaining_trains(state)
    eid_num = int(ev_id) if str(ev_id).isdigit() else 0

    # 找出当前最缺的短板属性与最核心的高权重未满属性
    sorted_by_low = sorted(props.items(), key=lambda x: x[1] / max(1, prop_max.get(x[0], 1600)))
    lowest_two_ids = {k for k, _ in sorted_by_low[:2]}
    lowest_two = [f"{STAT_NAMES[k]}({v})" for k, v in sorted_by_low[:2]]

    def _ev_stat_w(k_id: int) -> float:
        bw_k = float(w.get(str(k_id), 1.0))
        if focus_st and k_id == focus_st:
            return bw_k * focus_bonus
        return bw_k

    core_prio = sorted(
        [k for k in (102, 103, 104, 106, 101, 105) if props.get(k, 200) < prop_max.get(k, 1600) * (0.94 if focus_st == k else 0.92)],
        key=lambda k: (-_ev_stat_w(k), props.get(k, 200)),
    )
    prio_names = " > ".join(STAT_NAMES[k] for k in core_prio[:4])

    # 使用全局统一的精力边际价值标尺（低体高溢价、海滩周提权、高体防溢出）
    ps_unit_ev = get_stamina_unit_ev(state, ps_override=ps)

    # 龙宫寺心愿攒钱挑战 (task 113~116: 200/350/500/650金，固定于 R31 第5周周三验收) 激活且未达标时：
    # 卡片事件(+10精力)与日常回体享有额外续航溢价，避免周末被迫寝室休息而丢掉打工位；直接给金币也按高折现计价
    _gt_ev = state.get("active_gold_task") or {}
    _er_ev = int(state.get("exp_round", 1) or 1)
    _gold_ev = float(state.get("gold", 0) or 0)
    _gt_deadline = int(_gt_ev.get("deadline_round", 31) or 31)
    gold_task_active = bool(
        (
            _gt_ev.get("status") == 1
            and _er_ev <= _gt_deadline
            and _gold_ev < float(_gt_ev.get("target", 650))
        )
        or (int(state.get("main_char_id") or 0) == 1002 and _er_ev <= 3)
    )

    branches = _infer_event_branches(str(ev_id), ev_name, event_db, state=state)
    scored_options = []

    for b_idx in sorted(branches.keys(), key=lambda x: int(x) if str(x).isdigit() else 99):
        b_info = branches[b_idx]
        b_ps = int(b_info.get("ps", 0) or 0)
        b_coins = int(b_info.get("coins", 0) or 0)
        b_props = b_info.get("props", {}) or {}
        b_max = b_info.get("max_props", {}) or {}
        est_stat_ev = float(b_info.get("est_stat_ev", 0.0) or 0.0)
        chain_ev = float(b_info.get("chain_ev", 0.0) or 0.0)
        win_rate = float(b_info.get("win_rate", 1.0) or 1.0)
        fail_ps = int(b_info.get("fail_ps", 0) or 0)
        cnt = int(b_info.get("count", 0) or 0)
        label = b_info.get("label", f"选项 {b_idx}")

        ev_score = 0.0
        eff_parts = []

        # 1. 精力收益/消耗 EV（自动扣除超过 ps_max 上限的溢出浪费，并计入省下休息回合带来的训练器材/设施复利）
        if b_ps > 0:
            eff_ps = min(b_ps, max(0, ps_cap - ps))
            over_ps = b_ps - eff_ps
            # 大额回体（如+30/+40/+70）跨多个体力区间时，按起止水位均值平滑计价
            mid_ps = ps + eff_ps * 0.45
            eff_unit = get_stamina_unit_ev(state, ps_override=int(mid_ps))
            train_ticket_compound = (2.5 if (100001 <= eid_num <= 100200 and over_ps == 0 and rem_trains >= 6) else 0.0)
            # 龙宫寺攒钱心愿期：未溢出的回体享有续航溢价，优先选 +10 精力保住周末打工位
            gold_task_ps_bonus = (eff_ps * 0.95) if (gold_task_active and eff_ps > 0) else 0.0
            ev_score += eff_ps * eff_unit + train_ticket_compound + gold_task_ps_bonus
            if over_ps > 0:
                eff_parts.append(f"⚡精力+{b_ps}(实回+{eff_ps},溢出{over_ps}!)")
            else:
                eff_parts.append(f"⚡精力+{b_ps}(➔{ps + eff_ps})")
        elif b_ps < 0:
            cost_unit = 1.65 if (ps + b_ps < 50) else max(1.20, ps_unit_ev)
            ev_score += b_ps * cost_unit
            eff_parts.append(f"⚡精力{b_ps}(➔{max(0, ps + b_ps)})")

        # 2. 精确六维属性收益 EV（计入属性权重、1200折半、当前属性上限硬截断、概率分支 win_rate）
        is_all6_uniform = (
            len(b_props) == 6
            and len({int(v) for v in b_props.values()}) == 1
            and next(iter(int(v) for v in b_props.values())) > 0
        )
        all6_real_total = 0
        for st_k, st_v in sorted(b_props.items(), key=lambda x: int(x[0])):
            kid = int(st_k)
            val = int(st_v)
            if val == 0:
                continue
            is_focus_k = bool(focus_st and kid == focus_st)
            base_w = _ev_stat_w(kid)
            cur_v = props.get(kid, 200)
            max_v = prop_max.get(kid, 1600)
            st_nm = STAT_NAMES.get(kid, str(kid))
            if val > 0:
                real_v = calc_real_stat_gain(cur_v, max_v, val, apply_1200_discount=(val >= 10))
                all6_real_total += real_v
                eff_raw_v = min(float(val), float(calc_raw_cap_headroom(cur_v, max_v)))
                w_1200_v = calc_1200_marginal_weight(kid, props, prop_max, rem_trains, raw_gain=eff_raw_v) if (val >= 10) else 1.0
                ratio = cur_v / max(1, max_v)
                if real_v <= 0 or eff_raw_v <= 0:
                    mult = 0.0
                elif ratio >= (0.94 if is_focus_k else 0.90):
                    mult = 0.62
                elif kid in lowest_two_ids and ratio < 0.55 and not (100001 <= eid_num <= 100200) and not is_all6_uniform:
                    mult = 0.94  # 大额短板事件保留高价值
                else:
                    # 剧情白板固定加点不提供器材熟练度/吹哨/设施升级复利，按 0.72 折现
                    mult = 0.72 if rem_trains >= 6 else 0.85
                ev_score += eff_raw_v * w_1200_v * base_w * mult * win_rate
                if not is_all6_uniform:
                    if real_v <= 0:
                        eff_parts.append(f"💪{st_nm}+{val}(⚠️已满+0)")
                    elif real_v < val:
                        eff_parts.append(f"💪{st_nm}+{val}(实+{real_v})")
                    else:
                        eff_parts.append(f"💪{st_nm}+{val}")
            else:
                ev_score += val * base_w * win_rate
                eff_parts.append(f"💪{st_nm}{val}")
        if is_all6_uniform:
            u_val = next(iter(int(v) for v in b_props.values()))
            if win_rate < 1.0:
                eff_parts.append(f"🎲{int(round(win_rate * 100))}%全六维各+{u_val}(实拿共+{all6_real_total})")
            else:
                eff_parts.append(f"🌟全六维各+{u_val}(实拿共+{all6_real_total})")

        # 2.4 六维随机1项固定属性收益 EV (random_prop，按 1/6 数学期望 × win_rate 折算)
        b_rand_prop = int(b_info.get("random_prop", 0) or 0)
        if b_rand_prop > 0 and not b_props:
            rand_p_evs = []
            rand_real_vals = []
            for kid in (101, 102, 103, 104, 105, 106):
                base_w = float(w.get(str(kid), 1.0))
                cur_v = props.get(kid, 200)
                max_v = prop_max.get(kid, 1600)
                real_v = calc_real_stat_gain(cur_v, max_v, b_rand_prop, apply_1200_discount=(b_rand_prop >= 10))
                rand_real_vals.append(real_v)
                eff_raw_r = min(float(b_rand_prop), float(calc_raw_cap_headroom(cur_v, max_v)))
                w_1200_r = calc_1200_marginal_weight(kid, props, prop_max, rem_trains, raw_gain=eff_raw_r) if (b_rand_prop >= 10) else 1.0
                ratio = cur_v / max(1, max_v)
                mult = 0.0 if (real_v <= 0 or eff_raw_r <= 0) else (0.62 if ratio >= 0.90 else (0.72 if rem_trains >= 6 else 0.85))
                rand_p_evs.append(eff_raw_r * w_1200_r * base_w * mult)
            ev_score += (sum(rand_p_evs) / 6.0) * win_rate
            avg_real = sum(rand_real_vals) / 6.0
            real_note = f"(均实+{avg_real:.0f})" if avg_real < b_rand_prop - 1.5 else ""
            if win_rate < 1.0:
                eff_parts.append(f"🎲{int(round(win_rate * 100))}%随机1项+{b_rand_prop}{real_note}")
            else:
                eff_parts.append(f"🎲随机1项属性+{b_rand_prop}{real_note}")

        # 2.5 概率分支失败扣体期望与残血防爆惩罚 (fail_ps < 0, 如 400105 理疗2/3 与 5200094 神秘的梦2/3)
        if win_rate < 1.0 and fail_ps < 0:
            fail_prob = max(0.0, 1.0 - win_rate)
            cost_unit = 1.65 if (ps + fail_ps < 55) else max(1.25, ps_unit_ev)
            low_ps_risk = 8.0 if (ps + fail_ps < 58) else (3.5 if ps < 75 else 0.0)
            ev_score += fail_prob * (fail_ps * cost_unit) - low_ps_risk
            eff_parts.append(f"{int(round(fail_prob * 100))}%失败⚡{fail_ps}(➔{max(0, ps + fail_ps)})")

        def _calc_single_cap_ev(kid: int, val: int):
            base_w = float(w.get(str(kid), 1.0))
            cur_v = props.get(kid, 200)
            max_v = prop_max.get(kid, 1600)
            ratio = cur_v / max(1, max_v)
            headroom = max(0, max_v - cur_v)
            if ratio >= 0.88 or headroom <= 180:
                return val * base_w * 0.72, True
            elif ratio >= 0.72 or (max_v <= 1650 and eid_num in (70, 71)):
                return val * base_w * 0.42, True
            elif ratio >= 0.58 and max_v <= 1750:
                return val * base_w * 0.22, True
            return val * base_w * 0.08, False

        # 3. 六维属性上限突破 EV (property_max_tbl 确定单项 vs random_max_prop 六维随机1项期望)
        # 凹 9500 分神局视角：若主属性初始上限偏低(<=1650)或中后期已冲高，突破上限是冲 9500 分的关键天花板；反之若上限已高(>1850)且属性尚低则价值极小。
        b_rand_max = int(b_info.get("random_max_prop", 0) or 0)
        if b_rand_max > 0:
            rand_cap_evs = []
            tight_names = []
            for kid in (101, 102, 103, 104, 105, 106):
                c_ev, is_tight = _calc_single_cap_ev(kid, b_rand_max)
                rand_cap_evs.append(c_ev)
                if is_tight:
                    tight_names.append(STAT_NAMES.get(kid, str(kid)))
            ev_score += sum(rand_cap_evs) / 6.0
            if tight_names:
                eff_parts.append(f"🎲随机1项上限+{b_rand_max}(缺上限{len(tight_names)}/6:{'/'.join(tight_names)})")
            else:
                eff_parts.append(f"🎲随机1项上限+{b_rand_max}(当前上限均充裕)")
        else:
            for st_k, st_v in sorted(b_max.items(), key=lambda x: int(x[0])):
                kid = int(st_k)
                val = int(st_v)
                if val <= 0:
                    continue
                cap_ev, _ = _calc_single_cap_ev(kid, val)
                ev_score += cap_ev
                eff_parts.append(f"📈{STAT_NAMES.get(kid, str(kid))}上限+{val}")

        # 4. 尚未观测到具体单项但已知加属性/上限/技能的分支期望 EV
        if est_stat_ev > 0 and not b_props and not b_max and not b_rand_max and not b_rand_prop:
            ev_score += est_stat_ev
            if 100001 <= (int(ev_id) if str(ev_id).isdigit() else 0) <= 100200:
                eff_parts.append("💪单维属性+20(或上限+15)")
            elif "技能" in label or classify_shared_story_event(str(ev_id), ev_name, state=state) == "skill_event":
                eff_parts.append(f"🎯获得随机比赛技能(约+{est_stat_ev:.1f}EV)")
            elif b_ps < 0:
                eff_parts.append(f"💪比赛/属性收益(约+{est_stat_ev:.0f}EV)")
            else:
                eff_parts.append(f"💪属性/技能增益(约+{est_stat_ev:.0f}EV)")

        # 5. 金币收益 EV（常规按商店买药/抽扭蛋折算率 1金 ≈ 0.38 EV；龙宫寺攒钱心愿未达标期提至 1.00 EV/金）
        if b_coins != 0:
            coin_unit = 1.00 if (gold_task_active and b_coins > 0) else 0.38
            ev_score += b_coins * coin_unit
            sign = "+" if b_coins > 0 else ""
            eff_parts.append(f"💰金币{sign}{b_coins}")

        # 6. 连锁后续事件收益（如集训事件选3开启后续许愿事件）
        if chain_ev > 0:
            ev_score += chain_ev
            eff_parts.append("🌟开启后续许愿(+40体/+50金)")

        if not eff_parts:
            eff_parts.append(f"历史选过 {cnt} 次(技能/剧情分支)")

        if not label.startswith("选项"):
            title_str = f"选项{b_idx}【{label}】"
        else:
            title_str = label

        scored_options.append({
            "b_idx": str(b_idx),
            "title": title_str,
            "ev": round(ev_score, 1),
            "effects": "，".join(eff_parts),
            "count": cnt,
        })

    # 仅当至少有 2 个可比分支（或单分支有明确非零 EV）时输出 EV 排序榜单
    has_meaningful_ev = len(scored_options) >= 2 or (len(scored_options) == 1 and scored_options[0]["ev"] > 0)
    opt_lines = []

    if has_meaningful_ev:
        scored_options.sort(key=lambda x: x["ev"], reverse=True)
        best = scored_options[0]
        for rank_i, item in enumerate(scored_options):
            badge = "👑首选" if rank_i == 0 else (f"🥈备选" if rank_i == 1 else f"#{rank_i+1}备选")
            opt_lines.append(f"{badge} 👉 {item['title']} (EV: {item['ev']:.1f}) — {item['effects']}")

        if len(scored_options) >= 2:
            diff = best["ev"] - scored_options[1]["ev"]
            recommended_choice = (
                f"👑 推荐点【{best['title']}】(EV: {best['ev']:.1f}，领先次选 +{diff:.1f} EV)！\n"
                f"   └ 理由：{best['effects']}（当前精力 {ps}/130 | 短板：{'、'.join(lowest_two)}）"
            )
        else:
            recommended_choice = f"👑 推荐点【{best['title']}】(EV: {best['ev']:.1f}) — {best['effects']}"
    else:
        for item in scored_options:
            opt_lines.append(f"• {item['title']}：{item['effects']}")
        if ps >= 115:
            recommended_choice = (
                f"👑 【满精力防溢出】当前精力 {ps}/130 接近满值，禁选『+精力』，优先选【加属性/技能】\n"
                f"   └ 属性优先级：{prio_names}（当前短板：{'、'.join(lowest_two)}）"
            )
        elif ps <= 60:
            recommended_choice = (
                f"👑 【低精力续航】当前精力仅 {ps}/130，若有『⚡精力+15~30』优先回体；否则选：{prio_names}"
            )
        else:
            recommended_choice = (
                f"👑 【属性/技能优先】当前精力 {ps}/130 充足 👉 优先选：{prio_names}（短板：{'、'.join(lowest_two)}）"
            )

    return {
        "ev_id": ev_id,
        "ev_name": ev_name,
        "scored_options": scored_options if has_meaningful_ev else [],
        "opt_lines": opt_lines,
        "recommendation": recommended_choice,
        "prio_names": prio_names,
        "lowest_two": lowest_two,
    }


def get_whistle_step(state: dict) -> tuple[int, str]:
    """
    根据本局携带的器材卡 (11004 支援口哨) 的星级 (awake_level)、突破等级 (break_level) 与实时熟练度 (trammel)，
    返回【哨子与经理同框时】的充能档位标识 (1=无哨+1, 2=固定+2, 3=满熟4破50%概率+3/50%概率+2，期望+2.5) 及 HUD 状态标签。
    注意（equipments.json 词条配表 + 日志实证）：
    - 0破基础词条 (11004151, probability_add_manager_exp=[100])：与经理同训 100% 额外 +1 经验（即同框保底 +2/次，单经理无哨子同框仅 +1/次）
    - 满破词条 (11004154, probability_add_manager_exp={"2": 50})：满 100 熟练度后，同框 50% 概率额外 +2 经验（共 +3/次）、50% 概率仍为 +2/次（期望 +2.5/次）
    - state_id=465 为老虎机器材暴击主属性+3，并非哨子状态，切勿混淆。
    """
    sup_trammel = state.get("supactor_trammel", {})
    card_to_cfg = state.get("supactor_card_to_cfg", {})
    card_trammel = state.get("supactor_card_trammel", {})
    w_effects = state.get("whistle_effects", set())

    has_whistle = (11004 in sup_trammel) or (11004 in card_to_cfg.values()) or bool(w_effects)
    if not has_whistle:
        return 1, "无哨子(经理+1/次)"

    w_tram = int(sup_trammel.get(11004, 0))
    for cid, cfg_id in card_to_cfg.items():
        if cfg_id == 11004:
            w_tram = max(w_tram, int(card_trammel.get(cid, 0)))
    if state.get("fired_71", False):
        w_tram = 100
    elif state.get("fired_70", False):
        w_tram = max(w_tram, 70)

    w_star = int(state.get("whistle_awake_level", 3))
    w_break = int(state.get("whistle_break_level", 4))
    has_triple_effect = (11004154 in w_effects) or (w_break >= 4)

    if w_tram >= 100 and has_triple_effect:
        return 3, f"🎺{w_star}星满熟哨(同框+2~3/次)"
    if w_tram >= 100:
        return 2, f"🎺{w_star}星满熟哨(同框+2/次)"
    return 2, f"🎺{w_star}星哨·熟{w_tram}/100(同框+2/次)"


def format_hud_props_bar(state: dict) -> str:
    """
    生成 HUD 紧凑染色六维仪表盘：
    - ≥上限: 红色⚠️满顶 | ≥92%上限: 橙色!近顶 | ≥1200折半区: 青色½ | 中后期短板: 黄色📉 | 主属性甜区: 翠绿粗体
    - 尾部同步展示当前六维总和 ∑ 与实时面板评价分 ⭐
    """
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    rec_set = set(get_char_rec_stats(state))
    r_num = int(state.get("round", 1) or 1)
    min_val = min((int(props.get(k, 200)) for k in range(101, 107)), default=200)
    parts = []
    total_sum = 0
    for k in range(101, 107):
        v = int(props.get(k, 200))
        cap = int(prop_max.get(k, 1600))
        total_sum += v
        sn = SHORT_STAT_NAMES.get(k, str(k))
        ratio = v / max(1, cap)
        if v >= cap:
            parts.append(f"<span foreground='#f87171' weight='bold'>{sn}{v}/{cap}⚠️</span>")
        elif ratio >= 0.92:
            parts.append(f"<span foreground='#fb923c'>{sn}<b>{v}</b>/{cap}!</span>")
        elif v >= 1200:
            parts.append(f"<span foreground='#38bdf8'>{sn}<b>{v}</b>/{cap}½</span>")
        elif r_num >= 12 and v == min_val and v < 850:
            parts.append(f"<span foreground='#facc15'>{sn}<b>{v}</b>/{cap}📉</span>")
        elif k in rec_set:
            parts.append(f"<span foreground='#a7f3d0'><b>{sn}{v}</b>/{cap}</span>")
        else:
            parts.append(f"<b>{sn}</b>{v}/{cap}")
    rank_v = int(state.get("rank", 0) or 0)
    tail = f" <span foreground='#fbbf24'>∑<b>{total_sum}</b></span>"
    if rank_v > 0:
        r_col = "#f43f5e" if rank_v >= 9500 else ("#34d399" if rank_v >= 8500 else "#fde047")
        tail += f" <span foreground='{r_col}'>⭐<b>{rank_v}</b></span>"
    return " ".join(parts) + tail


def get_remaining_trains(state: dict) -> int:
    """根据当前真实日程回合 experience_round (1..49) 精确返回本局剩余的期望训练总次数（百目鬼阵容计入周六加训窗口）。"""
    exp_r = infer_exp_round(state)
    if exp_r <= 5:
        base_rem = 28 - (exp_r - 1)
    elif exp_r <= 7:
        base_rem = 23
    elif exp_r <= 12:
        base_rem = 23 - max(0, exp_r - 9)
    elif exp_r <= 14:
        base_rem = 19
    elif exp_r <= 19:
        base_rem = 19 - max(0, exp_r - 16)
    elif exp_r <= 21:
        base_rem = 15
    elif exp_r <= 26:
        base_rem = 15 - max(0, exp_r - 22)
    elif exp_r <= 28:
        base_rem = 10
    elif exp_r <= 33:
        base_rem = 10 - max(0, exp_r - 30)
    elif exp_r <= 35:
        base_rem = 6
    elif exp_r <= 40:
        base_rem = 6 - max(0, exp_r - 37)
    elif exp_r <= 42:
        base_rem = 2
    elif exp_r <= 44:
        base_rem = 2
    elif exp_r <= 46:
        base_rem = 1
    else:
        base_rem = 0

    if has_doumeki_in_lineup(state):
        cur_is_wk_train = (
            (exp_r in (6, 13, 20, 27, 34, 41, 48))
            and (
                bool(state.get("weekend_train"))
                or (state.get("round_type") == 2 and state.get("weekend_day", 1) == 1)
            )
        ) or (
            (exp_r in (7, 14, 21, 28, 35, 42))
            and bool(state.get("weekend_train"))
        )
        future_sats = sum(1 for sr in (6, 13, 20, 27, 34, 41, 48) if sr > exp_r)
        sat_equiv = (1 if cur_is_wk_train else 0) + (
            1 if (exp_r >= 46 and future_sats >= 1) else int(round(future_sats * 0.75))
        )
        return base_rem + sat_equiv
    return base_rem


def get_upcoming_schedule_context(state: dict, extra_whistle_gain: int = 0) -> dict:
    """
    全周期固定事件与三选一回体窗口前瞻分析器：
    识别即将到来的固定回体事件（R10集训三选一+30体、R24合宿全员活动+25体、R36许愿三选一+40体）
    以及哨子(11004)熟练度跨过 70/100 后排队必出的 ID 70(+40体)/ID 71(+70体) 三选一事件。
    日志实证铁律：
    - 海滩合宿周(R22~R26)中，R22(周一开场)、R24(周三全员活动)、R25(周四落幕烟花)被固定剧情 100% 占满，绝不弹出 ID 70/71；
    - 海滩期间仅 R23(周二·第15训前) 与 R26(周五·第18训前) 可弹出 ID 70/71，且单日最多弹出 1 个（若70与100同时待弹，先弹ID70，ID71顺延至下一空闲窗口）。
    """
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
    weekday_heal_note = ""

    # 平日训练前瞻：检查下一训之前是否有必出的回体事件（严格区分海滩固定剧情占位日 R22/R24/R25 与空闲可弹日 R23/R26）
    if state.get("round_type", 1) == 1:
        # 哨子事件仅在『下一训前无强制全屏剧情锁死』时才能在下一训前立刻弹出
        can_pop_whistle_next_turn = exp_r not in (9, 13, 19, 23, 24, 26, 33, 40, 44, 46)
        if exp_r == 9:
            weekday_next_turn_heal = 30
            weekday_heal_note = "📅下训前必出集训(+30体/+30金)"
        elif exp_r == 23:
            weekday_next_turn_heal = 25
            weekday_heal_note = "🏖️下训前合宿活动自动回+20~60体"
        elif exp_r == 33:
            if has_doumeki_in_lineup(state):
                # 百目鬼阵容在周五(R33)后紧接周六加训(R34)，下周一R36许愿(+40体)在周六加训之后，不可计入下训前回体
                weekday_next_turn_heal = 0
                weekday_heal_note = "🌠下周一R36必出许愿(+40体/周六加训先不吃)"
            else:
                weekday_next_turn_heal = 40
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
                weekday_next_turn_heal = max(weekday_next_turn_heal, 40)
                weekday_heal_note = "🎁哨子达70：下训前必弹ID70(+40体/上限+80)"
            elif exp_r in (23, 24):
                weekday_heal_note = (weekday_heal_note + " | ⏳ID70将于周五R26弹出").strip(" | ")
        elif next_whistle_event == "id71":
            if can_pop_whistle_next_turn:
                weekday_next_turn_heal = max(weekday_next_turn_heal, 70)
                weekday_heal_note = "🎁哨子满100：下训前必弹ID71(+70体/上限+100)"
            elif exp_r in (23, 24):
                weekday_heal_note = (weekday_heal_note + " | ⏳ID71被合宿剧情顺延至周五R26弹出").strip(" | ")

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
        lookahead_notes.append("⚠️ 下周(第3周)4训无固定回体！连续彩圈耗体极快，周日务必补至 95~124 体防周五断体休息")
        hud_lookahead = "⚠️ 下周4训无固定回体 · 周日建议补至 ≥95 体"
    elif week_no == 3:
        next_week_trains = 5
        # 海滩合宿周(R22~R26)全员 Lv5 满级训练共 5 训，多人彩圈单训耗体高达 -33~-45，必须满体进海滩！
        target_pot_ps = 128
        safe_ps_floor = 98
        lookahead_notes.append("🏖️ 下周海滩5训全Lv5(单训耗体-30~-45)！周日务必靠买药/散心补至 105~130 满体进场")
        hud_lookahead = "🏖️ 下周海滩5训全Lv5 · 周日务必补满体力"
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
        # 下周决赛 2 训(R44+R46)，首训扣 -25~-32 体后，需保证最后1训(R46)仍有 >=70 体(0%失败率)，故周日需 95~108 体！
        next_week_trains = 2
        target_pot_ps = 108
        safe_ps_floor = 82
        lookahead_notes.append("🏆 下周决赛 2 训，为保最后一训(R46)仍有 70+ 体(0%失败率)，周日需补至 90~108 体")
        hud_lookahead = "🏆 下周决赛仅2训 · 周日补至 90~108 体保0%失败"
    elif week_no >= 7 or exp_r >= 48:
        next_week_trains = 0
        target_pot_ps = 0
        safe_ps_floor = 0
        if has_doumeki_in_lineup(state):
            lookahead_notes.append("🎓 毕业前最后周末(仅周六1动·无周日)：可⚡周六加训或外出，余钱全梭哈商店属性，禁买药/打工！")
            hud_lookahead = "🎓 最后周末(仅1动) · 可⚡加训或外出，余钱梭哈属性"
        else:
            lookahead_notes.append("🎓 毕业前最后周末(仅周六1动·无周日)：禁买药/休息/打工，全金币当场梭哈属性！")
            hud_lookahead = "🎓 最后周末(仅1动) · 全金币梭哈属性，禁买药/打工"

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

    # 若阵容中含有望月透(1012，精力>=59额外+5%全表情Bonus)或克拉丽丝(1009，精力>=48~55额外+4%Bonus)，周末留体底线额外上浮 +6 体防下周断被动
    lineup_cids = set(state.get("teammate_char_ids", []))
    if state.get("main_char_id"):
        lineup_cids.add(state.get("main_char_id"))
    if (1012 in lineup_cids or 1009 in lineup_cids) and next_week_trains >= 2 and not queued_id71:
        ps_cap_ctx = get_ps_max(state)
        safe_ps_floor = min(115, safe_ps_floor + 6)
        target_pot_ps = min(ps_cap_ctx, target_pot_ps + 6)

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
        "weekday_heal_note": weekday_heal_note,
    }


def format_hud_turn_header(state: dict) -> str:
    """生成极简平日训练顶栏：只保留训练进度与真实星期/赛程阶段，剔除游戏画面已有的体力/金币/经理/哨子星级。"""
    t_no = max(1, int(state.get("round", 1)))
    exp_r = infer_exp_round(state)
    has_dm = has_doumeki_in_lineup(state)
    if has_dm:
        if exp_r >= 48:
            phase_str = "最终周末·加训"
            phase_col = "#fbbf24"
        elif exp_r >= 46:
            phase_str = "决赛周五(周六可加训)"
            phase_col = "#fbbf24"
        elif exp_r >= 43:
            phase_str = "决赛周·倒数2平训"
            phase_col = "#fbbf24"
        else:
            week_no = (exp_r - 1) // 7 + 1
            day_idx = min(4, max(0, (exp_r - 1) % 7))
            wk_lbl = "海滩" if week_no == 4 else f"第{week_no}周"
            day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
            if day_idx == 4:
                phase_str = f"{wk_lbl}·{day_lbl}(明日可加训)"
                phase_col = "#fcd34d"
            else:
                phase_str = f"{wk_lbl}·{day_lbl}"
                phase_col = "#94a3b8"
        turn_badge = f"🏀 第{t_no:02d}训"
    else:
        if exp_r >= 46 or t_no >= 28:
            phase_str = "最终训"
            phase_col = "#fbbf24"
        elif exp_r >= 43 or t_no == 27:
            phase_str = "决赛周·倒数2训"
            phase_col = "#fbbf24"
        else:
            week_no = (exp_r - 1) // 7 + 1
            day_idx = min(4, max(0, (exp_r - 1) % 7))
            wk_lbl = "海滩" if week_no == 4 else f"第{week_no}周"
            day_lbl = ("周一", "周二", "周三", "周四", "周五")[day_idx]
            if day_idx == 4:
                phase_str = f"{wk_lbl}·{day_lbl}(末训)"
                phase_col = "#fcd34d"
            else:
                phase_str = f"{wk_lbl}·{day_lbl}"
                phase_col = "#94a3b8"
        turn_badge = f"🏀 第{t_no:02d}/28训"
    return (
        f"<span weight='bold' foreground='#fbbf24'>{turn_badge}</span>  "
        f"<span size='small' foreground='{phase_col}'>{phase_str}</span>"
    )


def get_lineup_ps_threshold(state: dict) -> tuple[int, str]:
    """
    检查本局 5 人阵容中是否存在依赖精力水位触发的核心育成天赋（按官方 characters.json Lv1..Lv7 精确查表）：
    - 望月透 (1012 / 101201)：Lv1=65 / Lv2=63 / Lv3=60 / Lv4=59 / Lv5=57 / Lv6=56 / Lv7=55；
    - 克拉丽丝 (1009 / 100901)：Lv1=60 / Lv2=58 / Lv3=55 / Lv4=53 / Lv5=50 / Lv6=47 / Lv7=45。
    返回 (阈值体力, 提示标签)；若无则返回 (0, "")。
    """
    lineup_set = set(state.get("teammate_char_ids", []))
    if state.get("main_char_id"):
        lineup_set.add(state.get("main_char_id"))
    char_talents = state.get("char_talents", {})
    if 1012 in lineup_set:
        lv_1012 = max(1, min(7, int(char_talents.get(1012, {}).get(101201, 4))))
        th = _MOCHIZUKI_PS_THRESH_BY_LV[lv_1012]
        return th, f"望月{th}体线"
    if 1009 in lineup_set:
        lv_1009 = max(1, min(7, int(char_talents.get(1009, {}).get(100901, 4))))
        th = _CLARICE_PS_THRESH_BY_LV[lv_1009]
        return th, f"克拉丽丝{th}体线"
    return 0, ""


def calc_lineup_ps_passive_turn_ev(state: dict, strategy: Optional[dict] = None) -> dict:
    """
    按当前阵容实际合训倍率，精确估算望月(1012) / 克拉丽丝(1009)精力阈值被动断档 1 回合的真实 EV 损失：
    - 望月(1012)：精力 >= th 时全表情基础 Bonus +5%/人，★2 心结精力 >=55 额外主属性基础 +2（均吃 Bingo 独立乘区放大）；
    - 克拉丽丝(1009)：精力 >= th 时全表情基础 Bonus +4%/人。
    """
    th, lbl = get_lineup_ps_threshold(state)
    if th <= 0:
        return {"thresh": 0, "label": "", "char_name": "", "turn_loss_ev": 0.0}

    main_cid = state.get("main_char_id")
    tm_cids = [c for c in (state.get("teammate_char_ids") or []) if c != main_cid]
    lineup_set = set(tm_cids)
    if main_cid:
        lineup_set.add(main_cid)
    char_talents = state.get("char_talents", {}) or {}

    def _r_scale(cid: int) -> float:
        if cid == main_cid:
            return 1.0
        lv = int(char_talents.get(cid, {}).get(cid * 100 + 1, 5))
        return {1: 0.70, 2: 0.75, 3: 0.80, 4: 0.85, 5: 0.90}.get(min(5, max(1, lv)), 0.85)

    # 估算当前阶段典型合训的面板底数与 Bingo 期望倍率
    round_num = int(state.get("round", 1) or 1)
    typical_panel = 38.0 if round_num <= 10 else (56.0 if round_num <= 20 else 64.0)
    has_pull = (1046 in lineup_set) or (1035 in lineup_set)
    typical_mates = 2.6 if has_pull else 1.8
    bingo_factor = 1.65 if (1007 in lineup_set or 1030 in lineup_set or 1031 in lineup_set) else 1.28

    if 1012 in lineup_set:
        scale = _r_scale(1012)
        has_hk2 = int(char_talents.get(1012, {}).get(10122, 0)) > 0
        # 全表情基础 Bonus +4.5%~5%/人，乘以在场人数与 Bingo 独立乘区
        emoji_ev = typical_panel * (0.045 * scale * typical_mates) * bingo_factor
        # ★2 心结：精力 >=55 额外主属性 +2（进 total_bonus 乘区）
        hk2_ev = (2.0 * scale * 2.4) if has_hk2 else 0.0
        loss_ev = round(max(12.0, min(40.0, emoji_ev + hk2_ev)), 1)
        return {"thresh": th, "label": lbl, "char_name": "望月", "turn_loss_ev": loss_ev}

    scale = _r_scale(1009)
    emoji_ev = typical_panel * (0.04 * scale * typical_mates) * bingo_factor
    loss_ev = round(max(9.0, min(30.0, emoji_ev)), 1)
    return {"thresh": th, "label": lbl, "char_name": "克拉丽丝", "turn_loss_ev": loss_ev}


def estimate_potion_stat_ev(meta: dict, state: Optional[dict] = None) -> float:
    """
    估算体力恢复药水附带的属性增减期望 EV（统一原始属性当量口径）：
    - 1201/1202 苦味饮料：实测倒扣随机属性 (-10/-15)，按全额负 EV 计入隐性成本；
    - 1141/1142 酸奶：随机六维加点，按未触上限维数比例折算（六维均值的终局 1200 权重恒为 1.0）。
    """
    raw_delta = float((meta or {}).get("stat_delta", 0) or 0)
    if raw_delta == 0.0:
        return 0.0
    if raw_delta < 0.0:
        return raw_delta
    props = (state or {}).get("props") or (state or {}).get("properties") or {}
    prop_max = (state or {}).get("prop_max") or {}
    if props and prop_max:
        open_cnt = sum(
            1 for sid in (101, 102, 103, 104, 105, 106)
            if int(props.get(sid, 0) or 0) < int(prop_max.get(sid, 1600) or 1600)
        )
        eff_mult = open_cnt / 6.0
    else:
        eff_mult = 1.0
    return round(raw_delta * eff_mult, 1)


def find_best_stamina_potion(
    store_items: list,
    gold: int,
    cur_ps: int,
    ps_cap: int,
    target_ps: int,
    allow_gamble: bool = False,
    state: Optional[dict] = None,
) -> Optional[dict]:
    """
    从商店可用货架中选出综合性价比最高且买得起的补体药：
    - 优先稳定必回体（精力饮料/酸奶/苦味饮料）> 50% 赌狗怪味饮料；
    - 优先一次能拉回 >= target_ps；
    - 将苦味饮料扣属性 (-10/-15 EV) 与酸奶加属性 (+EV) 按约 0.45 EV/金 折算进等效金币单价，
      避免在有精力饮料++/酸奶可选时无脑强推苦味饮料白白扣属性。
    """
    cands = []
    room_ps = max(0, ps_cap - cur_ps)
    gold_ev_rate = 0.45
    for it in (store_items or []):
        if int(it.get("num", 0) or 0) <= 0:
            continue
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        meta = STORE_ITEM_CATALOG.get(iid)
        if not meta or meta.get("cat") != "stamina" or gold < price:
            continue
        is_gamble = bool(meta.get("is_gamble", False))
        if is_gamble and not allow_gamble:
            continue
        ps_gain = int(meta.get("ps", 0) or 0)
        max_ps = int(meta.get("max_ps", ps_gain) or ps_gain)
        eff_gain = min(ps_gain, room_ps)
        if eff_gain <= 0:
            continue
        stat_ev = estimate_potion_stat_ev(meta, state)
        eff_gold_cost = max(1.0, price - stat_ev / gold_ev_rate)
        reaches_target = (cur_ps + ps_gain) >= target_ps
        cands.append({
            "id": iid,
            "name": meta["name"],
            "ps": ps_gain,
            "max_ps": max_ps,
            "eff_ps": eff_gain,
            "price": price,
            "stat_ev": stat_ev,
            "is_gamble": is_gamble,
            "reaches_target": reaches_target,
            "unit_cost": eff_gold_cost / max(1, eff_gain),
        })
    if not cands:
        return None
    # 排序：稳定药优先 > 能拉回目标线优先 > 综合等效单价最优 > 标价更低
    cands.sort(key=lambda x: (x["is_gamble"], not x["reaches_target"], x["unit_cost"], x["price"]))
    return cands[0]


def detect_lineup_archetype(state: dict, strategy: Optional[dict] = None) -> dict:
    """
    自动识别本局 5 人阵容（1主控 + 4陪练）所属的育成流派核（源自 2026-11-23 贴吧实测 × characters.json edu_stream 交叉验证）：
    - 商店流 (store)：含白神(1045)且商店流 ≥2 人，或商店流 ≥3 人 → 周末除 #82 笔记彩蛋与 0~20 金特惠蛋外重度倾斜打工清商店；
    - 扭蛋流 (gacha)：含野上(1037)+羽濑川(1029)双核，或扭蛋流 ≥3 人 → 强化周末高阶扭蛋期望与 120 金彩蛋留钱底仓；
    - 小游戏流 (minigame)：小游戏流 ≥3 人 → 强化 3 号街机小游戏估值；
    - 训练流 (training)：默认/经典训练核/尚未解析出阵容 → 全部系数保持中性 (1.0 / 0.0)，对既有训练流模型 0 副作用。
    """
    neutral = {
        "archetype": "training",
        "label": "训练流",
        "badge": "",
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

    stream_counts: dict[str, int] = {}
    for cid in lineup_set:
        ch = CHARACTER_DB.get(cid)
        st_name = (ch.get("edu_stream") or "").strip() if ch else ""
        if st_name:
            stream_counts[st_name] = stream_counts.get(st_name, 0) + 1

    store_cnt = stream_counts.get("商店流", 0)
    gacha_cnt = stream_counts.get("扭蛋流", 0)
    mg_cnt = stream_counts.get("小游戏流", 0)
    has_shirakami = 1045 in lineup_set
    has_nogami = 1037 in lineup_set
    has_hasegawa = 1029 in lineup_set

    strat_name = str((strategy or {}).get("name") or "")
    archetype = "training"
    core_names: list[str] = []

    if (has_shirakami and store_cnt >= 2) or store_cnt >= 3:
        archetype = "store"
        core_names = [get_char_short_name(c) for c in (1045, 1037, 1011, 1023, 1006, 1019, 1040) if c in lineup_set][:3]
    elif (has_nogami and has_hasegawa) or gacha_cnt >= 3:
        archetype = "gacha"
        core_names = [get_char_short_name(c) for c in (1037, 1029, 1021, 1032, 1033, 1004) if c in lineup_set][:3]
    elif mg_cnt >= 3:
        archetype = "minigame"
        core_names = [get_char_short_name(c) for c in (1015, 1017, 1018, 1022, 1028, 1039, 1042) if c in lineup_set][:3]
    elif not lineup_set:
        if "商店流" in strat_name or "Store Flow" in strat_name:
            archetype = "store"
        elif "扭蛋" in strat_name or "Gacha" in strat_name:
            archetype = "gacha"

    if archetype == "store":
        core_tag = "+".join(core_names) if core_names else "商店核"
        return {
            "archetype": "store",
            "label": "商店流",
            "badge": f"🛒商店流({core_tag})",
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 14.0,
            "gasha_ev_mult": 0.85,
            "minigame_ev_mult": 0.94,
            "shop_stat_weekend_buy": True,
            "keep_gold_mult": 1.28,
            "note": f"🛒 商店流({core_tag})：周末除 #82 彩蛋笔记外优先打工攒金、尽量清空商店高优属性/道具",
        }
    if archetype == "gacha":
        core_tag = "+".join(core_names) if core_names else "扭蛋核"
        return {
            "archetype": "gacha",
            "label": "扭蛋流",
            "badge": f"🎰扭蛋流({core_tag})",
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 4.0,
            "gasha_ev_mult": 1.12,
            "minigame_ev_mult": 0.96,
            "shop_stat_weekend_buy": False,
            "keep_gold_mult": 1.15,
            "note": f"🎰 扭蛋流({core_tag})：提高周末高阶扭蛋权重，优先保足 120 金防踏空彩蛋",
        }
    if archetype == "minigame":
        core_tag = "+".join(core_names) if core_names else "街机核"
        return {
            "archetype": "minigame",
            "label": "小游戏流",
            "badge": f"🎮小游戏流({core_tag})",
            "core_names": core_names,
            "stream_counts": stream_counts,
            "work_ev_bonus": 2.0,
            "gasha_ev_mult": 0.96,
            "minigame_ev_mult": 1.15,
            "shop_stat_weekend_buy": False,
            "keep_gold_mult": 1.05,
            "note": f"🎮 小游戏流({core_tag})：提升 3 号电玩城小游戏周末优先级",
        }

    neutral["stream_counts"] = stream_counts
    return neutral


def calc_lineup_teammate_ev(
    state: dict,
    cmd: dict,
    stat_ev: float,
    idx: int,
    props: dict,
    prop_max: dict,
    growth_rates: dict,
    w: dict,
    out_stats: dict | None = None,
) -> tuple[float, str]:
    """
    根据本局所选 5 名角色（1名主控 initactor + 4名陪练队友 team_mate_map）及其实际天赋/心结等级，
    动态计算『队友训练』（在场同伴数 head_cnt = mate_cnt + is_mgr >= 1）期望收益。
    ⚠️ 核心机制（日志 sc_train_result_end 实测验证）：
    1) 经理在场 (is_mgr=True) 在训练结算中完全视作 1 名在场同伴（与主控组成 >=2 人合训，头顶自带表情气泡）！
       即使按钮上 0 名队友、仅站了经理 (mate_cnt=0, is_mgr=True)，也 100% 触发『队友训练』、希雅拉人（此时场下 4 名队友全空可拉）、
       佐久间主副属性固定加点与全员同表情共鸣 (Bingo)；当 1 名队友 + 经理同框时，直接视为 2 名同伴在场！
    2) 只要触发『队友训练』，5人阵容 (lineup_set) 中所有角色的育成天赋与心结均全局无差别生效
       （主控 100%，陪练队友按 as_teammate_ratio 70%~90% 折算），无需该角色本人站在此训练按钮上 (mate_ids)！
    - 希雅(1046) / 出羽(1035) 在阵容中：任意队友/经理训练均可触发额外拉入 1~3 名场下队友（扩编人数 + 触发多人表情共鸣）
    - 佐久间(1020) / 龙宫寺(1002) 在阵容中：任意队友/经理训练额外增加训练主属性 (+2~3，且 40%~55% 概率再+2) 与副属性底数（进乘区放大）
    - 望月(1012) / 克拉丽丝(1009) 在阵容中：全部表情基础 Bonus 提升 (+3%~+8%/人) 及望月★2基础值+2
    - 闪堂(1007) 在阵容中：全部表情一致触发概率提升 (+15%~+25%) 及哭脸/平常脸升级
    - 真崎(1030) / 阵野(1031) 在阵容中：全部表情一致时的额外独立乘区倍率 (+25%~+45%)
    - 澪奈(1001) 在阵容中：队友训练时 Bonus 最终值放大 (+20%~+30%)
    """
    mate_cnt = cmd["mate_count"]
    is_mgr = bool(cmd.get("is_manager", False))
    head_cnt = mate_cnt + (1 if is_mgr else 0)
    mate_ids = cmd.get("mate_ids", [])
    main_cid = state.get("main_char_id")
    tm_cids = [c for c in state.get("teammate_char_ids", []) if c != main_cid]
    char_talents = state.get("char_talents", {})

    lineup_set = set(tm_cids)
    if main_cid:
        lineup_set.add(main_cid)

    # 辅助：按单维剩余上限空间真实截断队友合训倍率放大后的溢出属性（防逼近上限时虚高）
    def _apply_cap_truncation(
        raw_mate_ev: float,
        s_mult: float,
        f_main: float,
        f_sub: float,
    ) -> tuple[float, int, int]:
        gains_map = cmd.get("gains") or {}
        if not gains_map:
            est_raw = int(round((cmd.get("total_stat_gain", 0) + (f_main + f_sub) * 0.85) * s_mult + f_main + f_sub))
            return raw_mate_ev, est_raw, 0
        m_st = 100 + idx
        s_st = {1: 105, 2: 106, 3: 101, 4: 102, 5: 103, 6: 104}.get(idx, 104)
        total_raw_extra = 0.0
        total_real_extra = 0.0
        for st_k, raw_g in gains_map.items():
            st_id = int(st_k)
            cur_v = int(props.get(st_id, 200))
            max_v = int(prop_max.get(st_id, 1600))
            room = max(0, max_v - cur_v)
            base_used = min(float(raw_g), float(room))
            extra_room = max(0.0, float(room) - base_used)
            f_add = f_main if st_id == m_st else (f_sub if st_id == s_st else 0.0)
            raw_extra_st = base_used * s_mult + f_add * (1.0 + 0.85 * s_mult)
            real_extra_st = min(raw_extra_st, extra_room)
            total_raw_extra += raw_extra_st
            total_real_extra += real_extra_st
        wasted = max(0.0, total_raw_extra - total_real_extra)
        if total_raw_extra > 1e-6 and wasted > 0.0:
            keep_ratio = total_real_extra / total_raw_extra
            return raw_mate_ev * keep_ratio, int(round(total_real_extra)), int(round(wasted))
        return raw_mate_ev, int(round(total_real_extra)), 0

    # 若尚未从日志解析出 5 人阵容，则回退到校准后的基础人数模型
    has_tongxin = 420 in state.get("active_states", set())
    if not lineup_set:
        mult_map = w.get("teammate_skill_mult_by_count", {"1": 1.15, "2": 1.75, "3": 2.45, "4": 2.85})
        skill_mult = float(mult_map.get(str(min(4, max(1, head_cnt))), 2.45)) + (0.05 * head_cnt if has_tongxin else 0.0)
        mate_skill_ev, est_extra_stat, wasted_stat = _apply_cap_truncation(stat_ev * skill_mult, skill_mult, 0.0, 0.0)
        synergy = w.get("teammate_3plus_synergy_bonus", 0.0) if head_cnt >= 3 else 0.0
        mate_growth_ev = mate_cnt * float(w.get("teammate_head_bonus", 0.0)) + synergy
        tx_tag = "·🧧同心" if has_tongxin else ""
        waste_tag = f"·⚠️溢{wasted_stat}" if wasted_stat >= 15 else ""
        lbl = "经理合训" if (mate_cnt == 0 and is_mgr) else f"队友×{head_cnt}"
        if out_stats is not None:
            out_stats["est_extra_stat"] = est_extra_stat
            out_stats["exp_bonus_pct"] = round((1.0 + skill_mult) * 100.0, 1)
        return mate_skill_ev + mate_growth_ev, f"👥{lbl}(+{est_extra_stat}{tx_tag}{waste_tag})"

    ps = state.get("ps", 130)
    if mate_ids:
        on_btn_names = [get_char_short_name(mid) for mid in mate_ids]
        if is_mgr:
            on_btn_names.append("经理")
    elif mate_cnt > 0:
        on_btn_names = [f"队友×{mate_cnt}" + ("+经理" if is_mgr else "")]
    else:
        on_btn_names = ["经理合训"]
    tag_notes = []

    def _get_talent_lv(cid: int, tid: int, default: int = 5) -> int:
        return int(char_talents.get(cid, {}).get(tid, default))

    def _has_hk(cid: int, hk_idx: int) -> bool:
        tmap = char_talents.get(cid, {})
        # 5位 ID (如 10461, 10462) 为星级心结
        return tmap.get(cid * 10 + hk_idx, 0) > 0

    def _role_scale(cid: int) -> float:
        if cid == main_cid:
            return 1.0
        # 陪练位置严格按 characters.json 的 as_teammate_ratio [70, 75, 80, 85, 90] 折算，与是否在按钮上无关
        lv = _get_talent_lv(cid, cid * 100 + 1, 5)
        return {1: 0.70, 2: 0.75, 3: 0.80, 4: 0.85, 5: 0.90}.get(min(5, max(1, lv)), 0.85)

    # 1. 希雅(1046) / 出羽(1035) 在 5 人阵容中时，任意有队友或经理的训练均可触发技能额外拉场下队友进场
    # 注意：仅站经理 (mate_cnt=0, is_mgr=True) 时，场下 4 名队友全部空闲 (bench_avail=4)，拉人空间最大！
    bench_avail = max(0, 4 - mate_cnt)
    exp_pulled = 0.0
    prob_pull_any = 0.0
    prob_reach_3plus = 1.0 if head_cnt >= 3 else 0.0
    extra_pull_bonus_pct = 0.0

    if 1046 in lineup_set and bench_avail > 0:
        lv_1046 = _get_talent_lv(1046, 104601, 5)
        scale_1046 = _role_scale(1046)
        # Lv1~Lv7 总触发率 50%~70%（拆分为拉 1 人与拉 2+ 人）
        p1_table = {1: 0.30, 2: 0.33, 3: 0.35, 4: 0.40, 5: 0.43, 6: 0.45, 7: 0.50}
        p1 = p1_table.get(lv_1046, 0.43) * scale_1046
        p2 = 0.20 * scale_1046
        hk1_1046 = _has_hk(1046, 1)
        hk2_1046 = _has_hk(1046, 2)
        if head_cnt == 1 and hk1_1046:
            # ★1 心结：如果训练中只有 1 个同伴，最少会额外增加 1 个队友
            p1_eff = max(p1, 0.65 * scale_1046 / 0.85 if scale_1046 < 1.0 else 0.75)
            p2_eff = p2
        else:
            p1_eff, p2_eff = p1, p2

        prob_pull_any = min(1.0, p1_eff + p2_eff)
        max_pull_cap = 3 if hk2_1046 else 2
        raw_pulled = p1_eff * min(1, bench_avail) + p2_eff * min(max_pull_cap, bench_avail)
        exp_pulled += raw_pulled
        if head_cnt == 2:
            prob_reach_3plus = max(prob_reach_3plus, prob_pull_any)
        elif head_cnt == 1:
            prob_reach_3plus = max(prob_reach_3plus, p2_eff)

        if hk1_1046:
            extra_pull_bonus_pct += exp_pulled * 0.10 * scale_1046
        if hk2_1046:
            extra_pull_bonus_pct += (head_cnt + exp_pulled) * 0.05 * scale_1046
        tag_notes.append(f"希雅拉人(期望{head_cnt}➔{head_cnt+exp_pulled:.1f}人)")

    if 1035 in lineup_set and bench_avail > 0:
        lv_1035 = _get_talent_lv(1035, 103501, 5)
        scale_1035 = _role_scale(1035)
        p_1035 = (0.50 + 0.05 * (min(5, max(1, lv_1035)) - 1)) * scale_1035
        pulled_1035 = min(float(bench_avail) - exp_pulled, p_1035 * min(1.6, float(bench_avail)))
        if pulled_1035 > 0:
            exp_pulled += pulled_1035
            prob_pull_any = max(prob_pull_any, min(1.0, p_1035))
            if head_cnt == 2:
                prob_reach_3plus = max(prob_reach_3plus, min(1.0, p_1035))
            elif head_cnt == 1:
                prob_reach_3plus = max(prob_reach_3plus, min(1.0, p_1035 * 0.45))
            tag_notes.append(f"出羽拉人(+{pulled_1035:.1f}人)")

    eff_mates = min(4.5, head_cnt + exp_pulled)

    # 2. 队友训练专属『主/副属性基础加值』（佐久间 1020 / 龙宫寺 1002 / 望月 1012 全局天赋 + 在场同伴头顶表情基础加值 flat_property_add_by_emoji）
    main_st_id = 100 + idx
    sub_map = {1: 105, 2: 106, 3: 101, 4: 102, 5: 103, 6: 104}
    sub_st_id = sub_map.get(idx, 104)

    def _unit_stat_ev(st_id: int) -> float:
        bw = w["stat_base_value"].get(str(st_id), 1.0)
        cur_v = props.get(st_id, 200)
        max_v = prop_max.get(st_id, 1600)
        ratio = cur_v / max(1, max_v)
        if ratio >= 1.0:
            return 0.0
        g_rate = growth_rates.get(st_id, 0) / 10000.0
        g_mult = 1.0 + g_rate * float(w.get("growth_rate_synergy_scale", 0.35))
        if ratio >= w["cap_proximity_decay_start_ratio"]:
            m = 0.65
        elif ratio < 0.55 and state.get("round", 1) > 12:
            m = w["under_cap_catchup_bonus"]
        else:
            m = 1.0
        return bw * m * g_mult

    # teammate_bonus_rule: 每名在场同伴头顶冒表情时自带基础属性加值 (emoji_1 笑脸 +2~4, emoji_2 平常脸 +1~2)
    high_bonus_on_btn = sum(1 for mid in mate_ids if mid in (1007, 1013, 1020))
    emoji_flat_per_mate = 1.05 if eff_mates < 1.8 else 1.25
    flat_main_add = eff_mates * emoji_flat_per_mate + high_bonus_on_btn * 0.60
    flat_sub_add = eff_mates * (0.28 if head_cnt == 1 else 0.45)
    if 1020 in lineup_set:
        scale_1020 = _role_scale(1020)
        lv_1020 = _get_talent_lv(1020, 102001, 5)
        prob_extra2 = 0.40 + 0.025 * (min(7, max(1, lv_1020)) - 1)
        flat_main_add += (3.0 + prob_extra2 * 2.0) * scale_1020
        if _has_hk(1020, 2):
            flat_sub_add += (0.50 * 2.0) * scale_1020
    if 1002 in lineup_set:
        scale_1002 = _role_scale(1002)
        lv_1002 = _get_talent_lv(1002, 100201, 5)
        prob_extra2_1002 = 0.40 + 0.025 * (min(7, max(1, lv_1002)) - 1)
        flat_main_add += (2.0 + prob_extra2_1002 * 2.0) * scale_1002
    if 1012 in lineup_set and ps >= 55 and _has_hk(1012, 2):
        flat_main_add += 2.0 * _role_scale(1012)

    flat_talent_ev = flat_main_add * _unit_stat_ev(main_st_id) + flat_sub_add * _unit_stat_ev(sub_st_id)

    # 3. 计算表情基础 Bonus 与『全部表情一致』(Bingo) 独立总乘区期望倍率（v0.10.0 按 4 份实机日志 sc_train_result_end.total_bonus 1-to-1 校准）：
    # 实机底层结算铁律：total_bonus = (1 + base_emoji_bonus) × (bingo_mult if Bingo else 1.0)
    # 此前旧版误将 bingo_mult 仅乘在 base_emoji_bonus 上而漏乘底数 1.0，导致 1/2/3 同伴倍率系统性低估 80~120 pp！
    per_mate_bonus = 0.165 + (0.05 if has_tongxin else 0.0)
    if 1012 in lineup_set:
        scale_1012 = _role_scale(1012)
        lv_1012 = _get_talent_lv(1012, 101201, 4)
        ps_thresh = max(55, 65 - 2 * (lv_1012 - 1))
        wangyue_add = (0.025 + (0.045 if ps >= ps_thresh else 0.0)) * scale_1012
        per_mate_bonus += wangyue_add
    if 1009 in lineup_set:
        lv_1009 = _get_talent_lv(1009, 100901, 5)
        ps_thresh_1009 = max(45, 60 - 3 * (lv_1009 - 1))
        if ps >= ps_thresh_1009:
            per_mate_bonus += 0.04 * _role_scale(1009)
    if 1013 in lineup_set and (state.get("weekend_train") or state.get("round_type") == 2) and _has_hk(1013, 2):
        # 百目鬼 ★2 心结：在周六加训中，全部表情属性加成额外 +5%（★1/★2 的固定加点已包含在面板基础值中）
        per_mate_bonus += 0.05 * _role_scale(1013)

    base_emoji_bonus = 0.06 + eff_mates * per_mate_bonus + extra_pull_bonus_pct + high_bonus_on_btn * 0.02

    # 『全部表情一致』(Bingo)：主控 + 至少 1 名同伴（队友或经理，总人数 >= 2）即可触发全员同表情共鸣
    if head_cnt == 1:
        base_align_prob = 0.31
    elif head_cnt == 2:
        base_align_prob = 0.29
    else:
        base_align_prob = 0.42
    if 1007 in lineup_set:
        scale_1007 = _role_scale(1007)
        lv_1007 = _get_talent_lv(1007, 100701, 5)
        shantang_prob = (0.20 + 0.025 * (min(7, max(1, lv_1007)) - 1)) * scale_1007
        if _has_hk(1007, 1):
            shantang_prob += 0.06 * scale_1007
        base_align_prob = min(0.85, base_align_prob + shantang_prob)
        tag_notes.append("闪堂锁同表情")

    # 实机 multi = 225/245/265/285 对应随人数递增的 Bingo 总乘区，叠加真崎(1030)/阵野(1031)
    bingo_mult = 1.65 + 0.17 * max(0.0, eff_mates - 1.0)
    if 1030 in lineup_set:
        scale_1030 = _role_scale(1030)
        lv_1030 = _get_talent_lv(1030, 103001, 5)
        masaki_mult = (0.22 + 0.025 * (min(7, max(1, lv_1030)) - 1) + (0.10 if _has_hk(1030, 2) else 0.0)) * scale_1030
        bingo_mult += masaki_mult
        tag_notes.append("真崎高倍率")
    if 1031 in lineup_set:
        scale_1031 = _role_scale(1031)
        lv_1031 = _get_talent_lv(1031, 103101, 5)
        bingo_mult += (0.22 + 0.025 * (min(7, max(1, lv_1031)) - 1)) * scale_1031

    exp_total_mult = (1.0 + base_emoji_bonus) * (1.0 + base_align_prob * (bingo_mult - 1.0))
    skill_mult = max(0.0, exp_total_mult - 1.0)

    if 1001 in lineup_set:
        lv_1001 = _get_talent_lv(1001, 100101, 5)
        skill_mult *= 1.0 + (0.20 + 0.025 * (min(5, max(1, lv_1001)) - 1)) * _role_scale(1001)

    # 佐久间/望月/表情固定加点属于训练基础值 (train_main_property_add)，同样吃 total_bonus 乘区放大！
    raw_mate_skill_ev = (stat_ev + flat_talent_ev * 0.85) * skill_mult + flat_talent_ev
    mate_skill_ev, est_extra_stat, wasted_stat = _apply_cap_truncation(
        raw_mate_skill_ev, skill_mult, flat_main_add, flat_sub_add
    )

    # 4. 陪练队友自身涨属性不计入主控评价分（百分百通关前提下权重归零，默认 0.0）
    head_bonus = float(w.get("teammate_head_bonus", 0.0))
    synergy_3plus = float(w.get("teammate_3plus_synergy_bonus", 0.0)) * prob_reach_3plus
    effective_growth_mates = mate_cnt + exp_pulled * 0.85
    mate_growth_ev = effective_growth_mates * head_bonus + synergy_3plus

    total_mate_ev = mate_skill_ev + mate_growth_ev
    names_str = "/".join(on_btn_names)
    pull_badge = "·拉人" if exp_pulled > 0 else ""
    tx_badge = "·🧧同心" if has_tongxin else ""
    waste_badge = f"·⚠️溢{wasted_stat}" if wasted_stat >= 15 else ""
    if out_stats is not None:
        out_stats["est_extra_stat"] = est_extra_stat
        out_stats["exp_bonus_pct"] = round((1.0 + skill_mult) * 100.0, 1)
    return (
        total_mate_ev,
        f"👥{names_str}(+{est_extra_stat}{pull_badge}{tx_badge}{waste_badge})",
    )


def _interp_equip_comp_mult(maxed_cnt: float) -> float:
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


def _equip_harvest_phase_weight(rem: int, s: int) -> float:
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

    comp_mult = _interp_equip_comp_mult(already_maxed_crit_cnt)

    def _exp_harvest_turns_int(n: int) -> float:
        """带分阶段底数权重与可选时间折现的期望加权可收割回合数。"""
        if n <= 0:
            return sum(_equip_harvest_phase_weight(rem, s) * (turn_disc ** s) for s in range(rem))
        if n > rem:
            return 0.0
        dp = [0.0] * (n + 1)
        dp[0] = 1.0
        tot = 0.0
        for s in range(rem):
            tot += dp[n] * _equip_harvest_phase_weight(rem, s) * (turn_disc ** s)
            if s + 1 < rem:
                dp[n] = dp[n] + dp[n - 1] * q
                for j in range(n - 1, 0, -1):
                    dp[j] = dp[j] * (1.0 - q) + dp[j - 1] * q
                dp[0] = dp[0] * (1.0 - q)
        return tot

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

        # 离散台阶为主，空转部分仅留 15% 未来凑整垫步残值
        bridge_w = min(0.5, max(0.0, float(w.get("equip_discrete_bridge_weight", 0.15))))
        ev_final = ev_disc + bridge_w * max(0.0, ev_frac - ev_disc)
        rb_ev = rb_d + bridge_w * max(0.0, (rb_w_f - rb_0_f) - rb_d)
        gd_ev = gd_d
        saved_clicks = max(0, _n_need(100, cur, d_unit) - _n_need(100, next_t, d_unit))
        return {
            "ev": round(max(0.0, ev_final), 1),
            "rb_ev": round(rb_ev, 1),
            "gd_ev": round(gd_ev, 1),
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
    return {
        "ev": round(max(0.0, rb_ev + gd_ev), 1),
        "rb_ev": round(rb_ev, 1),
        "gd_ev": round(gd_ev, 1),
        "n_after": _n_need(100, next_t, 13 if fractional_step else step),
        "saved_clicks": saved_clicks,
        "grad": cur + step >= 100,
    }


def _resolve_effective_focus_levels(state: dict) -> dict:
    """获取当前用于海滩后复利评估的真实基础设施等级（海滩周 R22~R26 全锁 Lv5 时优先回退至 base_focus_levels）。"""
    focus_lvs = state.get("focus_levels", {}) or {}
    base_lvs = state.get("base_focus_levels", {}) or {}
    er = infer_exp_round(state)
    in_beach = (22 <= er <= 26) and not bool(state.get("weekend_train"))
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
    - 海滩合宿周 R22~R26 (平日 5 训) 强制临时锁 Lv5，常规等级不产生面板差值 → 记 0
    - 其余常规平日训及百目鬼周六加训均按常规设施等级结算 → 记 1
    """
    exp_r = infer_exp_round(state)
    has_dm = has_doumeki_in_lineup(state)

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

    future_events: list[tuple[int, int]] = []
    for r in weekday_train_rounds:
        if r > exp_r:
            is_beach = 1 if (22 <= r <= 26) else 0
            future_events.append((r, 0 if is_beach else 1))

    if has_dm:
        future_sats = [sr for sr in sat_rounds if sr > exp_r]
        sat_equiv = 1 if (exp_r >= 46 and future_sats) else int(round(len(future_sats) * 0.75))
        if sat_equiv > 0 and future_sats:
            step = len(future_sats) / sat_equiv
            picked_sats = [future_sats[min(len(future_sats) - 1, int(i * step))] for i in range(sat_equiv)]
            for sr in picked_sats:
                future_events.append((sr, 1))

    future_events.sort(key=lambda x: x[0])
    return [h for _, h in future_events]


def expected_harvest_turns_with_mask(n_clicks: int, harvest_mask: list[int], q: float) -> float:
    """
    精确计算：在未来回合序列 harvest_mask (1=可收割, 0=海滩锁Lv5) 中，
    当还需 n_clicks 次命中（每回合独立概率 q）即可达标时，达标后的期望可收割回合数：
        H(n) = sum_{s=1..M} harvest_mask[s-1] * P(Binomial(s-1, q) >= n)
    无海滩掩码时与负二项分布期望 E[(M - T_n)+] 严格恒等。
    """
    m = len(harvest_mask)
    if m <= 0:
        return 0.0
    if n_clicks <= 0:
        return float(sum(harvest_mask))
    if n_clicks > m:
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


def _facility_stat_cap_room_factor(st_id: int, state: dict, strategy: dict) -> float:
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
    focus_lvs = _resolve_effective_focus_levels(state)
    round_done = max(0, int(state.get("round", 1)) - 1)

    cur_cnt = int(train_counts.get(idx, 0))
    cur_lv = int(focus_lvs.get(idx, 1))
    er = infer_exp_round(state)
    in_beach = (22 <= er <= 26) and not bool(state.get("weekend_train"))
    if in_beach and all(int(focus_lvs.get(k, 1)) == 5 for k in range(1, 7)):
        est_clicks = cur_cnt
    else:
        prior_lv_clicks = sum(FACILITY_UPGRADE_STEPS.get(lv, 4) for lv in range(1, min(cur_lv, 5)))
        est_clicks = min(round_done, prior_lv_clicks + cur_cnt)

    q_est = (q_base * prior_n + est_clicks) / (prior_n + max(0, round_done))

    main_st = 100 + idx
    cap_room = _facility_stat_cap_room_factor(main_st, state, strategy)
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
    growth_scale = float(w.get("growth_rate_synergy_scale", 0.35))
    focus_st, focus_bonus = get_active_focus(strategy)

    def _eff_stat_w(st_id: int) -> float:
        bw = float(stat_base_w.get(str(st_id), 1.0))
        if focus_st and st_id == focus_st:
            bw = bw * (1.0 + (focus_bonus - 1.0) * 0.70)
        g_mult = 1.0 + (float(growth_rates.get(st_id, 0)) / 10000.0) * growth_scale
        cap_f = _facility_stat_cap_room_factor(st_id, state, strategy)
        return bw * g_mult * cap_f

    if idx == 6:
        d_main = FACILITY_MAIN_DELTA_IDX6.get(from_lv, 2.8)
        d_sub = FACILITY_SUB_DELTA_IDX6.get(from_lv, 0.8)
    else:
        d_main = FACILITY_MAIN_DELTA_NORMAL.get(from_lv, 3.0)
        d_sub = FACILITY_SUB_DELTA_NORMAL.get(from_lv, 1.0)

    bonus_mult = float(cfg["facility_harvest_bonus_mult"])
    gross_stat_ev = (d_main * _eff_stat_w(main_st) + d_sub * _eff_stat_w(sub_st)) * bonus_mult

    if idx == 6:
        heal_delta = FACILITY_PS_HEAL_DELTA_IDX6.get(from_lv, 0.0)
        ps_net_ev = heal_delta * float(cfg["facility_idx6_heal_ev_per_ps"])
    else:
        ps_delta = FACILITY_PS_COST_DELTA_NORMAL.get(from_lv, 2.2)
        dm_discount = 0.86 if has_doumeki_in_lineup(state) else 1.0
        ps_net_ev = -ps_delta * dm_discount * float(cfg["facility_stamina_opp_cost"])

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
    focus_lvs = _resolve_effective_focus_levels(state)
    if (has_dm and er >= 48) or (not has_dm and er >= 46):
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
    if base_focus_lv_override is not None:
        cur_lv = int(base_focus_lv_override)
        step_need = max(1, int(train_up_need.get(idx, FACILITY_UPGRADE_STEPS.get(cur_lv, 3))))
        rem_to_up = max(1, step_need - cur_cnt)
    elif idx in focus_lvs:
        cur_lv = int(focus_lvs[idx])
        step_need = max(1, int(train_up_need.get(idx, FACILITY_UPGRADE_STEPS.get(cur_lv, 3))))
        rem_to_up = max(1, step_need - cur_cnt)
    else:
        step_need = max(1, int(train_up_need.get(idx, 3)))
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
) -> dict:
    """
    商店设施直升书 I/II (+1/+2级) 与扭蛋设施升级包同口径复利估值：
    - 精确扣除海滩 5 训（R22~R26 不吃常规等级）
    - 精确扣除不买书时未来自然点击升级的重叠收割时段
    """
    meta = STORE_ITEM_CATALOG.get(iid, {})
    t_idx = int(train_idx_override if train_idx_override is not None else meta.get("train_idx", 1))
    lv_gain = int(lv_gain_override if lv_gain_override is not None else (2 if (iid % 100 == 20) else 1))

    focus_lvs = _resolve_effective_focus_levels(state)
    train_counts = state.get("train_counts", {}) or {}
    train_up_need = state.get("train_up_need", {}) or {}

    cur_lv = int(focus_lvs.get(t_idx, 1))
    cur_cnt = int(train_counts.get(t_idx, 0))
    step_need = max(1, int(train_up_need.get(t_idx, FACILITY_UPGRADE_STEPS.get(cur_lv, 3))))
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
            tot += FACILITY_UPGRADE_STEPS.get(lv, 5)
        return tot

    new_lv = cur_lv + eff_lv
    new_first_rem = FACILITY_UPGRADE_STEPS.get(new_lv, 5)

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


def _score_single_training_cmd(cmd: dict, state: dict, strategy: dict, turn_ctx: dict) -> dict:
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

    idx = cmd["idx"]
    gains = cmd["gains"]
    sup_cnt = cmd["sup_count"]
    gold_cnt = cmd.get("gold_count", 0)
    rainbow_cnt = cmd["rainbow_count"]
    mate_cnt = cmd["mate_count"]
    is_mgr = cmd["is_manager"]
    fail_rate = cmd["fail_rate"]
    ps_cost = cmd["ps"]

    score = 0.0
    reasons = []
    hud_tags = []

    # 1. 属性收益计算（考虑上限硬截断防溢出 + 全局统一 1200 终局边际权重 + 六维等权底盘 + 角色原生成长率 + 短板追赶 + 专项特化偏向）
    rem_trains_stat = max(0, get_remaining_trains(state) - 1)
    stat_ev = 0.0
    real_total_gain = 0
    for st_id, val in gains.items():
        is_focus_stat = bool(focus_st and st_id == focus_st)
        base_w = float(w["stat_base_value"].get(str(st_id), 1.0))
        if is_focus_stat:
            base_w = base_w * focus_bonus
        cur_v = props.get(st_id, 200)
        max_v = prop_max.get(st_id, 1600)
        room = max(0, max_v - cur_v)
        real_val = min(int(val), room)
        real_total_gain += real_val
        ratio = cur_v / max(1, max_v)
        st_name = STAT_NAMES.get(st_id, str(st_id))
        w_1200_tr = calc_1200_marginal_weight(st_id, props, prop_max, rem_trains_stat, raw_gain=float(real_val) * 2.2)

        # 角色原生成长率加成（如 value=500 即 +5.0%）
        g_rate = growth_rates.get(st_id, 0) / 10000.0
        growth_mult = 1.0 + g_rate * growth_scale
        cap_decay_start = max(float(w["cap_proximity_decay_start_ratio"]), 0.94) if is_focus_stat else float(w["cap_proximity_decay_start_ratio"])

        if room <= 0:
            mult = 0.0
            if st_id == 100 + idx:
                reasons.append(f"⚠️{st_name}已满(+0)")
                hud_tags.append(f"⚠️{st_name}已满")
        elif real_val < val:
            mult = 0.72
            if st_id == 100 + idx:
                reasons.append(f"⚠️{st_name}触顶(实+{real_val})")
                hud_tags.append(f"⚠️{st_name}触顶(实+{real_val})")
        elif ratio >= cap_decay_start:
            mult = 0.65
        elif st_id == 104 and not is_focus_stat and stamina_104_decay_ratio < cap_decay_start and ratio >= stamina_104_decay_ratio:
            mult = 0.72
        elif ratio < 0.55 and not is_early:
            mult = w["under_cap_catchup_bonus"] * (iso_106_mult if (st_id == 106 and iso_106_mult > 1.0) else 1.0)
            reasons.append(f"{st_name}补短")
            if st_id == 100 + idx:
                hud_tags.append(f"补{st_name}")
        elif max_v >= 1950 and ratio < 0.85 and not is_early:
            # 中后期主控高上限核心属性（上限 >=1950 且未满 85%）享主攻倾斜，避免被低上限副训补短板抢走大面板回合
            mult = 1.08
        elif st_id == 106 and iso_106_mult > 1.0 and ratio < 0.72:
            mult = iso_106_mult
        else:
            mult = 1.0

        stat_ev += real_val * base_w * w_1200_tr * mult * growth_mult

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
                    if cfg_id in NON_CRIT_EQUIPMENT_IDS:
                        noncrit_unmaxed_cnt += 1
                    else:
                        opt = calc_equip_trammel_option_ev(
                            cur_t, step_tram, rem_after_sup, w,
                            already_maxed_crit_cnt=already_maxed_crit_cnt,
                        )
                        opt_ev = opt["ev"]
                        pref_st_eq = _get_equip_pref_stat(cfg_id)
                        if pref_st_eq:
                            eq_main_cap_f = _facility_stat_cap_room_factor(pref_st_eq, state, strategy)
                            eq_sub_st = FACILITY_STAT_TOPOLOGY.get(pref_st_eq - 100, (pref_st_eq, 0))[1]
                            eq_sub_cap_f = _facility_stat_cap_room_factor(eq_sub_st, state, strategy) if eq_sub_st else eq_main_cap_f
                            eq_cap_scale = eq_main_cap_f * 0.78 + eq_sub_cap_f * 0.22
                            opt_ev = round(opt_ev * eq_cap_scale, 1)
                        if focus_st and focus_cur_ratio < 0.94 and pref_st_eq == focus_st:
                            opt_ev = round(opt_ev * (1.0 + (focus_bonus - 1.0) * 0.45), 1)
                        option_ev_total += opt_ev
                        option_cnt += 1
                        if opt["grad"] and opt_ev > 0:
                            grad_100_cnt += 1
                    # 哨子(11004)每次合训 +13(+20) 熟练度：
                    # 1) 满100熟后解锁『同框+3格必爆』，且跨70/100分别必弹 ID70(+40体)/ID71(+70体) 三选一；
                    # 2) 即使当回合未直接跨线(如 0->13, 39->52, 78->91)，未满100熟的哨子单走也享有高优先级充能推进分，防止像 8571 局因差 3~4 EV 漏点哨子导致第3周断体！
                    if cfg_id == 11004:
                        if (70 - step_tram) <= cur_t < 70 and not state.get("fired_70", False):
                            whistle_milestone_bonus = 15.0
                            whistle_milestone_tag = "🎯哨冲70"
                            hud_whistle_tag = "哨冲70(+40体)"
                        elif (100 - step_tram) <= cur_t < 100 and not state.get("fired_71", False):
                            whistle_milestone_bonus = 18.0
                            whistle_milestone_tag = "🎯哨冲100"
                            hud_whistle_tag = "哨冲100(+70体)"
                        elif cur_t < 70:
                            whistle_milestone_bonus = 9.5
                            whistle_milestone_tag = f"🎺哨涨熟({cur_t}➔{min(100, cur_t + step_tram)})"
                            hud_whistle_tag = "养哨子"
                        elif cur_t < 100:
                            whistle_milestone_bonus = 11.0
                            whistle_milestone_tag = f"🎺哨冲满({cur_t}➔{min(100, cur_t + step_tram)})"
                            hud_whistle_tag = "养哨子"
        else:
            unmaxed_sup_cnt = max(0, sup_cnt - rainbow_cnt)
            maxed_non_rainbow_cnt = 0

        if has_dm and exp_r_top >= 48:
            # 毕业周六最后 1 动加训后直接进入结算，涨熟练度与哨子冲线均无后续训练或事件弹出窗口
            unmaxed_sup_cnt = 0
            noncrit_unmaxed_cnt = 0
            option_ev_total = 0.0
            option_cnt = 0
            grad_100_cnt = 0
            whistle_milestone_bonus = 0.0
            whistle_milestone_tag = ""
            hud_whistle_tag = ""

        # 平滑人头分（去掉 is_early 台阶）：剩余训练 >=22 时取前期权重，<=10 时取中后期权重，中间线性过渡
        head_early = float(w["supactor_head_early"])
        head_late = float(w["supactor_head_mid_late"])
        rem_now_sup = get_remaining_trains(state)
        head_blend = max(0.0, min(1.0, (rem_now_sup - 10) / 12.0))
        head_w = head_late + (head_early - head_late) * head_blend
        gold_w = float(w.get("supactor_gold_bonus", 0.5))
        rainbow_w = float(w.get("supactor_rainbow_bonus", 2.0))
        if use_option_model:
            # 可暴击器材 → 期权 EV；不可暴击器材(哨子等) → 平滑人头分 × noncrit 系数（哨子另享里程碑分）
            noncrit_scale = float(w.get("supactor_noncrit_head_scale", 1.0))
            trammel_score = option_ev_total + noncrit_unmaxed_cnt * head_w * noncrit_scale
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
    if mate_cnt > 0 or is_mgr:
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
        if whistle_step == 1 and not whistle_on_cmd:
            unit_bar_ev += 2.0  # 全卡组无哨子时单格保底微调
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
                sync_save_ev = float(w.get("manager_sync_3bar_save_turn_bonus", 15.0)) * save_turn_scale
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
                sync_save_ev = float(w.get("manager_sync_2bar_save_turn_bonus", 9.0)) * save_turn_scale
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

    # 5. 体力消耗与失败率惩罚（结合全局精力边际标尺、角色59体力被动门槛保护、6号意识满体防溢出与高上限神局博弈模型）
    pre_ps_score = score
    sched_ctx = get_upcoming_schedule_context(state)
    next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r_now = sched_ctx.get("exp_round", 1)
    cur_ps = state.get("ps", 130)
    is_last_train = (exp_r_now >= 48) if has_dm else (exp_r_now >= 46 if exp_r_now > 0 else round_num >= 28)
    is_fri_before_sat_dm = (not is_sat_train) and has_dm and (exp_r_now in (5, 12, 19, 26, 33, 40))
    is_week_last_train = True if is_sat_train else (
        (exp_r_now == 46) if has_dm else (exp_r_now in (5, 12, 19, 26, 33, 40, 46))
    )
    ps_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    lineup_ps_thresh = ps_passive_info["thresh"]
    thresh_label = ps_passive_info["label"]
    passive_turn_loss = ps_passive_info["turn_loss_ev"]
    if ps_cost < 0:
        cost_mult = float(w.get("stamina_cost_penalty_per_ps", 0.65))
        if is_last_train:
            cost_mult *= 0.12  # 最后一训后无任何训练，只要不失败即可打空精力
        elif next_heal >= 25 and fail_rate == 0 and (cur_ps + ps_cost + next_heal) >= 85:
            cost_mult *= 0.45  # 下回合训练前必有 +25~+70 回体事件且耗体有助于防下回合回体溢出！
        elif cur_ps >= 118 and fail_rate == 0:
            cost_mult *= 0.72  # 满精力时主动耗体训练把精力槽转化为实打实的属性
        score += ps_cost * cost_mult
        if is_sat_train:
            reasons.append(f"省体{ps_cost}")
        # 若本训扣体后会导致下一训跌破望月透(55~65体)/克拉丽丝的精力被动门槛，按真实合训倍率计入下训断档损失
        next_ps_est = cur_ps + ps_cost + next_heal
        safe_pots_avail = [
            it for it in state.get("store_items", [])
            if it["id"] in (1001, 1002, 1003, 1201, 1202, 1141, 1142) and it["num"] > 0 and state.get("gold", 0) >= it["price"]
        ]
        has_safe_pot = bool(safe_pots_avail)
        if lineup_ps_thresh > 0 and not is_week_last_train and cur_ps >= lineup_ps_thresh and next_ps_est < lineup_ps_thresh:
            raw_drop_pen = passive_turn_loss * 0.85
            if has_safe_pot:
                cheapest_p = min(safe_pots_avail, key=lambda it: it["price"])
                g_now_p = float(state.get("gold", 0) or 0)
                pot_opp = max(6.0, calc_keep_gold_ev(g_now_p, state) - calc_keep_gold_ev(max(0.0, g_now_p - cheapest_p["price"]), state))
                drop_pen = min(raw_drop_pen, pot_opp * 0.65)
            else:
                drop_pen = raw_drop_pen
            score -= drop_pen
            reasons.append(f"下训破{thresh_label}(-{drop_pen:.0f})")
            if not has_safe_pot:
                hud_tags.append(f"破{lineup_ps_thresh}体被动")
        # 百目鬼周六加训前瞻（纯 EV 计价，绝不写死硬拦）：
        # 实机 19 组低体周六加训样本证实：周六加训耗体 -80%(-4~-6体)，49+体基本 0% 失败，43~48体均值仅 ~7% 失败；
        # 且放弃周六加训改外出/6号意识的净机会成本约为 ~160 EV（非归零 280 EV）。
        # 若商店此刻有买得起的稳定精力药或神之庇佑(1131/1132/1133，2~4天锁0%失败)，风险封顶为对应金币机会成本。
        if is_fri_before_sat_dm and next_ps_est < 49:
            if next_ps_est <= 25:
                sat_fail_p = 0.55
            elif next_ps_est <= 35:
                sat_fail_p = 0.35
            elif next_ps_est <= 42:
                sat_fail_p = 0.18
            else:
                sat_fail_p = 0.07
            sat_risk_ev = min(95.0, 160.0 * sat_fail_p)
            safe_shields_avail = [
                it for it in state.get("store_items", [])
                if it["id"] in (1131, 1132, 1133) and it["num"] > 0 and state.get("gold", 0) >= it["price"]
            ]
            sat_mitigators = safe_pots_avail + safe_shields_avail
            if sat_mitigators:
                cheapest_mit = min(sat_mitigators, key=lambda it: it["price"])
                g_now = float(state.get("gold", 0) or 0)
                mit_opp = max(8.0, calc_keep_gold_ev(g_now, state) - calc_keep_gold_ev(max(0.0, g_now - cheapest_mit["price"]), state))
                sat_risk_ev = min(sat_risk_ev, mit_opp)
            if sat_risk_ev >= 8.0:
                score -= sat_risk_ev
                reasons.append(f"周六加训低体风险-{sat_risk_ev:.0f}")
                if sat_risk_ev >= 45.0:
                    hud_tags.append(f"周六险-{sat_risk_ev:.0f}")
    elif ps_cost > 0:
        # 6号·意识训练：严格按 ps_max - cur_ps 截断溢出回体！
        ps_cap_tr = get_ps_max(state)
        eff_heal = min(ps_cost, max(0, ps_cap_tr - cur_ps))
        if is_last_train:
            score += eff_heal * 0.10
        elif is_sat_train:
            unit_h = get_stamina_unit_ev(state, ps_override=cur_ps)
            score += eff_heal * unit_h
        else:
            unit_h = get_stamina_unit_ev(state, ps_override=cur_ps)
            score += eff_heal * unit_h
            # 若当前已满体(>=116)或下回合有大回体事件即将溢出，点不耗体的6号意识等于白白憋死体力槽，扣除憋体机会成本；
            # 若当前恰处于 55~58 体(低于望月59体线)，点6号意识(+4体)可直接把下训拉回 >=59 体重新激活望月+5%表情被动！
            if cur_ps >= 118 or (next_heal >= 30 and cur_ps + next_heal >= 128):
                score -= 16.0
            elif cur_ps <= 43 and next_heal == 0 and not is_week_last_train:
                score -= 10.0
            elif lineup_ps_thresh > 0 and cur_ps < lineup_ps_thresh <= (cur_ps + eff_heal) and next_heal == 0 and not is_week_last_train:
                heal_passive_bonus = round(max(11.0, passive_turn_loss * 0.75), 1)
                score += heal_passive_bonus
                reasons.append(f"回{thresh_label}(+{heal_passive_bonus:.0f})")
                hud_tags.append(f"回{lineup_ps_thresh}体保被动")
            elif 44 <= cur_ps <= 58 and next_heal == 0:
                score += 6.0
        if eff_heal < ps_cost:
            reasons.append(f"回体+{ps_cost}(实+{eff_heal})")
            hud_tags.append(f"实回+{eff_heal}体")
        else:
            reasons.append(f"回体+{ps_cost}")

    raw_zero_fail_score = round(score, 1)
    non_ps_score = pre_ps_score
    if fail_rate > 0:
        p_fail = min(1.0, fail_rate / 100.0)
        if fail_rate >= rc["hard_reject_fail_rate"] or fail_rate >= 35:
            # 高危失败率 (>=35%，尤其 80%~100% 必败局)：按真实失败率折算并硬封顶一票否决，绝不让 100% 失败的大彩圈排第一！
            score = min(15.0, score * max(0.0, 1.0 - p_fail) - 120.0 - fail_rate * 1.5)
            non_ps_score = min(15.0, non_ps_score * max(0.0, 1.0 - p_fail) - 120.0 - fail_rate * 1.5)
            reasons.append(f"⚠️高危失败率{fail_rate}%")
            hud_tags.append(f"⚠️高危{fail_rate}%")
        elif fail_rate > rc["max_acceptable_fail_rate"]:
            # 中度失败率 (16%~34%)：160~190 线性平滑过渡，保留足够连锁续航惩罚防止低体强赌大彩圈翻车
            hr_blend = max(0.0, min(1.0, (score - 160.0) / 30.0)) if fail_rate <= 26 else 0.0
            loss_mult = 0.95 - 0.20 * hr_blend
            base_flat = float(rc["fail_rate_penalty_per_pct"])
            flat_rate = base_flat - (base_flat - 2.2) * hr_blend
            expected_loss = score * p_fail * loss_mult
            flat_pen = fail_rate * flat_rate
            score -= (expected_loss + flat_pen)
            non_ps_score -= (non_ps_score * p_fail * loss_mult + flat_pen)
            is_high_roll_tag = hr_blend >= 0.5
            reasons.append(f"🎲博上限失败率{fail_rate}%" if is_high_roll_tag else f"⚠️失败率{fail_rate}%")
            hud_tags.append(f"🎲博上限{fail_rate}%" if is_high_roll_tag else f"⚠️失败{fail_rate}%")
        else:
            hr_blend = max(0.0, min(1.0, (score - 160.0) / 30.0))
            flat_rate = 1.40 - 0.35 * hr_blend
            loss_mult = 0.65 - 0.15 * hr_blend
            pen = fail_rate * flat_rate + score * p_fail * loss_mult
            score -= pen
            non_ps_score -= (fail_rate * flat_rate + non_ps_score * p_fail * loss_mult)
            reasons.append(f"失败率{fail_rate}%")

    p_succ_stat = max(0.0, 1.0 - min(100, max(0, int(fail_rate or 0))) / 100.0)
    est_extra_stat = float(mate_detail.get("est_extra_stat", 0.0))
    expected_bonus_pct = float(mate_detail.get("exp_bonus_pct", 100.0))
    expected_stat_gain = round((real_total_gain + est_extra_stat) * p_succ_stat, 1)

    return {
        "idx": idx,
        "name": TRAIN_NAMES.get(idx, f"{idx}号训练"),
        "score": round(score, 1),
        "non_ps_score": round(non_ps_score, 1),
        "raw_zero_fail_score": raw_zero_fail_score,
        "p5_fac_ev": p5_fac_ev,
        "expected_stat_gain": expected_stat_gain,
        "expected_bonus_pct": expected_bonus_pct,
        "cmd": cmd,
        "reasons": " | ".join(reasons),
        "hud_tags": hud_tags[:4],
    }



def _score_weekday_rest_candidate(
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

    ps = state.get("ps", 130)
    sched_ctx = get_upcoming_schedule_context(state)
    next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r_now = sched_ctx.get("exp_round", 1)
    exp_gain = int(w.get("weekday_rest_expected_ps_gain", 75))
    ps_unit = float(w.get("weekday_rest_ps_unit_ev", 0.80))
    # 若下回合训练前必有固定/排队回体事件(如R10集训+30、R24合宿+25、ID70+40、ID71+70)，平时休息的有效不溢出体力需扣除即将到来的免费/三选一回体！
    ps_cap_rest = get_ps_max(state)
    effective_cap = max(65, ps_cap_rest - int(next_heal * 0.75))
    eff_ps = min(exp_gain, max(0, effective_cap - ps))
    over_ps = max(0, exp_gain - eff_ps)
    rest_score = eff_ps * ps_unit
    is_week_last_r = exp_r_now in (5, 12, 19, 26, 33, 40, 46)
    high_fail_cnt = sum(1 for c in cmds if c["idx"] != 6 and c["fail_rate"] >= 15)
    is_last_r = (exp_r_now >= 48) if has_dm else (exp_r_now >= 46 if exp_r_now > 0 else round_num >= 28)
    if is_last_r:
        rest_score = -99.0  # 最后一训绝不休息
    elif ps >= 75:
        # 精力充足(>=75，训练0%失败率)时休息会白白浪费一回合且严重溢出，施加高体机会成本扣分
        rest_score -= (ps - 70) * 0.85
    elif ps <= 44 and next_heal == 0 and not is_week_last_r and high_fail_cnt >= 4:
        # 周中残体(<=44体，1~5号全红高危)且非本周最后一训：及时休息一次回满，防止硬点6号意识(+4体)导致次日依然无法点彩圈/同框
        rest_score += 9.0

    # 望月(1012)/克拉丽丝(1009)体力线挽救评估：
    # 仅当「当前已跌破精力线 + 商店无买得起的稳定补体药 + 下回合无免费回体 + 本周后续还有连训日」时，
    # 提前休息可挽救后续 1~2 个连训日的全队表情被动断档（若商店有药应优先买药而非浪费回合休息；若本回合是大彩圈神局则仍远胜休息）。
    rest_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
    rest_ps_th = rest_passive_info["thresh"]
    rest_passive_rescue = 0.0
    if not is_last_r and rest_ps_th > 0 and ps < rest_ps_th and next_heal == 0 and not is_week_last_r:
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

    best_train = max(scored, key=lambda x: x["score"]) if scored else None
    rest_reasons = [f"⚡精力+70~80({ps}➔{min(ps_cap_rest, ps + exp_gain)})"]
    rest_hud_tags = [f"有效+{eff_ps}体" if (over_ps > 0 and ps < 85) else f"回体+{exp_gain}"]
    if rest_passive_rescue > 0:
        rest_reasons.append(f"无药提前蓄力保{rest_passive_info['label']}(+{rest_passive_rescue:.0f})")
        rest_hud_tags.append(f"保{rest_passive_info['char_name']}被动")
    if next_heal > 0:
        rest_reasons.append(f"下回合有+{next_heal}体事件，无需提前休息")
        rest_hud_tags.append(f"下训有+{next_heal}体")
    elif over_ps > 0 and ps < 85:
        rest_reasons.append(f"有效+{eff_ps}体")
    if high_fail_cnt >= 3 and best_train and best_train["score"] < rest_score:
        rest_reasons.append(f"1~5号高危失败率，攒体下回合爆发优于低效{best_train['idx']}号({best_train['score']:.1f})")
        rest_hud_tags.append("攒体防炸")
    elif ps <= 55 and next_heal == 0:
        rest_reasons.append("低体安全蓄力防炸训练")
    else:
        rest_reasons.append("当前精力充足无需休息")

    return {
        "idx": 0,
        "name": TRAIN_NAMES[0],
        "score": round(rest_score, 1),
        "expected_stat_gain": 0.0,
        "expected_bonus_pct": 0.0,
        "cmd": {"idx": 0, "gains": {}, "total_stat_gain": 0, "ps": exp_gain, "fail_rate": 0},
        "reasons": " | ".join(rest_reasons),
        "hud_tags": rest_hud_tags[:3],
    }



def _annotate_focus_dual_track(
    scored: list,
    state: dict,
    cmds: list,
    strategy: dict,
    focus_st: Optional[int],
) -> list:
    """子评分器 3：专项特化双轨对照，透明标注总评 EV 让利与原总评 #1。"""
    if focus_st and not (isinstance(strategy, dict) and "_focus_override" in strategy):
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
    w = strategy["weights"]
    rc = strategy["risk_control"]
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
    exp_r_top = infer_exp_round(state) if has_dm else 0

    is_early = (exp_r_top <= 18) if has_dm else (round_num <= 12)
    rem_turns_factor = (
        max(0.0, min(1.0, (get_remaining_trains(state) - 2) / 20.0))
        if has_dm
        else max(0.0, min(1.0, (26 - round_num) / 18.0))
    )
    stamina_104_decay_ratio = float(w.get("stamina_104_early_decay_ratio", w.get("cap_proximity_decay_start_ratio", 0.92)))
    iso_106_mult = float(w.get("isolated_106_catchup_extra_mult", 1.0))
    growth_scale = float(w.get("growth_rate_synergy_scale", 0.35))
    focus_st, focus_bonus = get_active_focus(strategy)
    focus_cur_ratio = (
        props.get(focus_st, 200) / max(1, prop_max.get(focus_st, 1600))
        if focus_st
        else 1.0
    )
    _card_tram_all = state.get("supactor_card_trammel", {}) or {}
    _card_to_cfg_all = state.get("supactor_card_to_cfg", {}) or {}
    _sup_tram_cfg_all = state.get("supactor_trammel", {}) or {}
    if _card_tram_all:
        already_maxed_crit_cnt = sum(
            1
            for cid_k, tv in _card_tram_all.items()
            if int(tv or 0) >= 100 and _card_to_cfg_all.get(cid_k, cid_k) not in NON_CRIT_EQUIPMENT_IDS
        )
    else:
        already_maxed_crit_cnt = sum(
            1
            for cfg_k, tv in _sup_tram_cfg_all.items()
            if int(tv or 0) >= 100 and int(cfg_k) not in NON_CRIT_EQUIPMENT_IDS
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
    }

    scored = [_score_single_training_cmd(cmd, state, strategy, turn_ctx) for cmd in cmds]
    if state.get("rest_status", True) and not is_sat_train:
        scored.append(_score_weekday_rest_candidate(state, cmds, scored, strategy, turn_ctx))

    scored.sort(key=lambda x: x["score"], reverse=True)
    return _annotate_focus_dual_track(scored, state, cmds, strategy, focus_st)


def _count_maxed_crit_cards(raw_map: dict, card_to_cfg: dict) -> int:
    """统计已满 100 熟的可暴击器材数量（排除 NON_CRIT_EQUIPMENT_IDS）。"""
    cnt = 0
    for k_id, cur_t in (raw_map or {}).items():
        cfg_k = card_to_cfg.get(k_id, k_id)
        if int(cfg_k) not in NON_CRIT_EQUIPMENT_IDS and int(cur_t or 0) >= 100:
            cnt += 1
    return cnt


def _eval_single_card_trammel_gain_ev(
    cfg_id: int,
    cur_v: int,
    eff_g: int,
    rem_turns: int,
    state: dict,
    w: dict,
    already_maxed_crit_cnt: float = 0.0,
    whistle_70_ev: float = 10.0,
    whistle_100_ev: float = 12.0,
) -> tuple[float, str]:
    """
    统一商店/扭蛋单张器材熟练度增量估值（与训练期权 calc_equip_trammel_option_ev 严格同口径）：
    - 不可暴击器材 (NON_CRIT_EQUIPMENT_IDS)：
      * 11004 支援口哨：单独走 70/100 里程碑事件、4破满熟(+0.5格同框)提前收益与推线进度估值；
      * 其余不可暴击器材 (如 11005)：无法触发彩圈暴击，记 0.0 EV；
    - 可暴击器材：调用 calc_equip_trammel_option_ev(..., fractional_step=True) 精确计价，
      剩余回合来不及满彩时自动归零，并受平滑多满彩竞争递减约束。
    """
    if eff_g <= 0 or rem_turns <= 0 or cur_v >= 100:
        return 0.0, ""
    new_v = min(100, cur_v + eff_g)
    if int(cfg_id) in NON_CRIT_EQUIPMENT_IDS:
        if int(cfg_id) == 11004:
            rem_ratio = max(0.0, min(1.0, rem_turns / 20.0))
            w_effects = state.get("whistle_effects", set()) or set()
            w_break = int(state.get("whistle_break_level", 4))
            is_4break = (11004154 in w_effects) or (w_break >= 4)
            ev = 0.0
            tag = ""
            if cur_v < 100 and new_v >= 100 and not state.get("fired_71", False):
                # 满4破哨子满100后每次同框多+0.5格经理能量，越早满100收益越大
                w100_base = max(whistle_100_ev, 22.0) if is_4break else whistle_100_ev
                ev += w100_base * (0.45 + 0.55 * rem_ratio)
                tag = "哨➔100"
            elif cur_v < 70 and new_v >= 70 and not state.get("fired_70", False):
                ev += whistle_70_ev * (0.45 + 0.55 * rem_ratio)
                tag = "哨➔70"
            # 推哨子跨线进度价值（仅在剩余训练 >= 3 时计入，防止末周虚高）
            if rem_turns >= 3:
                unit_prog = (0.52 if cur_v < 70 else 0.72) if is_4break else (0.42 if cur_v < 70 else 0.45)
                ev += eff_g * unit_prog * rem_ratio
            return round(ev, 1), tag
        return 0.0, ""

    opt = calc_equip_trammel_option_ev(
        cur_v,
        eff_g,
        rem_turns,
        w,
        already_maxed_crit_cnt=already_maxed_crit_cnt,
        fractional_step=True,
        discrete_train_step=13,
    )
    return float(opt["ev"]), ""


def _trammel_comp_increment(cfg_id: int, cur_v: int, eff_g: int) -> float:
    """单张可暴击器材在多卡并发提速（#27/#26/#100/商店手册）中对后续卡竞争计数的有效增量。"""
    if int(cfg_id) in NON_CRIT_EQUIPMENT_IDS or eff_g <= 0:
        return 0.0
    return 0.85 if (cur_v + eff_g >= 100) else min(0.55, eff_g / 50.0)


def get_teammate_stat_weight(state: dict, strategy: Optional[dict] = None) -> float:
    """
    自动区分「开荒未通关新手 (1.0)」与「稳过剧本的毕业冲分玩家 (0.0)」对『队友属性提升』的边际权重：
    - 毕业冲分玩家比赛稳胜，最终评分 final_rank 仅由主角六维 + 主角技能分决定，队友属性贡献为 0；
    - 开荒新手练度低、比赛存在翻车风险，全队属性提升有助于保通关，保留原队友微调分。
    完全基于 EDU_MODEL 实时硬件与当局进度自动判定，无需手动切开关：
      1) 当局六维总和已达当前周次稳过安全线 -> 0.0；
      2) 否则综合六维上限总和 sum(prop_max)（<=7800 为 1.0，>=9200 为 0.0）与阵容天赋等级平滑过渡。
    """
    w_strat = (strategy or {}).get("weights") or {}
    if "teammate_stat_weight" in w_strat:
        return max(0.0, min(1.0, float(w_strat["teammate_stat_weight"])))

    props = state.get("props") or {}
    prop_max = state.get("prop_max") or {}
    exp_r = infer_exp_round(state)
    week_no = min(7, (exp_r - 1) // 7 + 1)

    prop_sum = sum(int(props.get(k, 200)) for k in range(101, 107))
    safe_prop_by_week = {1: 1800, 2: 2800, 3: 4000, 4: 5400, 5: 6600, 6: 7400, 7: 7800}
    if prop_sum >= safe_prop_by_week.get(week_no, 7800):
        return 0.0

    cap_sum = sum(int(prop_max.get(k, 1600)) for k in range(101, 107))
    if cap_sum >= 9200:
        cap_w = 0.0
    elif cap_sum <= 7800:
        cap_w = 1.0
    else:
        cap_w = (9200.0 - cap_sum) / (9200.0 - 7800.0)

    talents = state.get("char_talents") or {}
    if talents and cap_sum < 9200:
        lv_vals = [
            int(lv)
            for tmap in talents.values()
            if isinstance(tmap, dict)
            for lv in tmap.values()
            if isinstance(lv, (int, float))
        ]
        if lv_vals:
            avg_lv = sum(lv_vals) / len(lv_vals)
            if avg_lv <= 2.5:
                cap_w = max(cap_w, 0.85)
            elif avg_lv <= 3.5:
                cap_w = max(cap_w, 0.45)

    return round(max(0.0, min(1.0, cap_w)), 3)


def _calc_early_flat_stat_scale(
    state: dict,
    strategy: Optional[dict],
    price: int,
    orig_price: int,
    st_id: int = 0,
) -> float:
    """
    统一第 1~3 周「纯单维固定属性直加」（街机小游戏 gid!=4 与纯单维属性扭蛋）的前中期折现系数：
    前中期纯单维白值无长期复利且容易过早把单维堆进 1200 折半墙，扭蛋与街机必须共享同一折现口径，避免双标。
    """
    exp_r = infer_exp_round(state)
    week_no = min(7, (exp_r - 1) // 7 + 1)
    if week_no <= 2:
        scale = 0.86 if price < orig_price else 0.78
    elif week_no == 3:
        scale = 0.92 if price < orig_price else 0.85
    else:
        scale = 1.0
    focus_st, _ = get_active_focus(strategy)
    if focus_st and st_id == focus_st:
        scale = min(1.0, scale + 0.08)
    return scale


def calc_gashapon_dynamic_ev(
    cid: int,
    price: int,
    mates: int,
    state: dict,
    strategy: Optional[dict] = None,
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

    g_meta = GASHAPON_CFG_NOTES.get(cid)
    short_tag = g_meta["short"] if g_meta else (
        f"🌈未知彩蛋#{cid}" if price >= 115 else ("✨金蛋" if price >= 95 else ("🟣紫蛋" if price >= 75 else "🔵蓝蛋"))
    )
    ps_gain = g_meta.get("ps_gain", 0) if g_meta else 0
    rem_turns = get_remaining_trains(state)
    rem_ratio = max(0.15, min(1.0, rem_turns / 24.0))
    ps_unit = get_stamina_unit_ev(state, ps_override=ps)
    exp_r = infer_exp_round(state)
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

    if cid in (100, 99):
        # 熟练度暴涨+ (100: 随机2件未满器材直满100) / 熟练度暴涨 (99: 随机1件未满器材直满100)：
        # 2026-12-01 实机日志核验：不挂载任何全训主属性+2状态！
        # 按未满卡池无放回精准抽样，并在 2 张并发拉满时精确遍历 C(k,2) 对称递增多满彩竞争计数
        raw_map = trammel_map or state.get("supactor_card_trammel") or {}
        card_to_cfg = state.get("supactor_card_to_cfg", {})
        if raw_map:
            maxed_crit_cnt = float(_count_maxed_crit_cards(raw_map, card_to_cfg))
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
                n_picks = min(2 if cid == 100 else 1, len(unmaxed_cards))
                if n_picks == 1:
                    evs_1 = [
                        _eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=14.0,
                        )[0]
                        for cfg_k, cur_v, eff_g in unmaxed_cards
                    ]
                    base_ev = round(sum(evs_1) / len(evs_1) + 3.0 * mate_w, 1)
                else:
                    pair_evs = []
                    k_un = len(unmaxed_cards)
                    for i_c in range(k_un):
                        for j_c in range(i_c + 1, k_un):
                            c1, v1, g1 = unmaxed_cards[i_c]
                            c2, v2, g2 = unmaxed_cards[j_c]
                            inc1 = _trammel_comp_increment(c1, v1, g1)
                            inc2 = _trammel_comp_increment(c2, v2, g2)
                            e1_a = _eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                            )[0]
                            e2_b = _eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc1,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                            )[0]
                            e2_a = _eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                            )[0]
                            e1_b = _eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc2,
                                whistle_70_ev=10.0, whistle_100_ev=14.0,
                            )[0]
                            pair_evs.append(0.5 * (e1_a + e2_b + e2_a + e1_b))
                    base_ev = round(sum(pair_evs) / len(pair_evs) + 3.0 * mate_w, 1)
        else:
            # 无实时字典时按期权近似（假设典型中前期 cur_t=40，第 2 张按 +0.85 竞争递增）
            approx_1 = calc_equip_trammel_option_ev(40, 60, rem_turns, w_strat, already_maxed_crit_cnt=0.0, fractional_step=True)["ev"]
            if cid == 100:
                approx_2 = calc_equip_trammel_option_ev(40, 60, rem_turns, w_strat, already_maxed_crit_cnt=0.85, fractional_step=True)["ev"]
                base_ev = round((approx_1 + approx_2) * 0.85 + 3.0 * mate_w, 1)
            else:
                base_ev = round(approx_1 * 0.85 + 3.0 * mate_w, 1)
    elif cid in (25, 26, 27):
        # 器材熟练度 (25,60金,随机1件+30) / 器材熟练度+ (26,80金,随机2件+30) / 器材熟练度++ (27,100金,全队+30)：
        # 逐卡区分 NON_CRIT_EQUIPMENT_IDS 并与 calc_equip_trammel_option_ev 对齐，多卡并发精确计入竞争递减！
        t_gain = int(g_meta.get("trammel_gain", g_meta.get("trammel_all", 30)))
        rand_n = int(g_meta.get("trammel_rand_n", 0))
        raw_map = trammel_map or state.get("supactor_card_trammel") or {}
        card_to_cfg = state.get("supactor_card_to_cfg", {})
        if raw_map:
            maxed_crit_cnt = float(_count_maxed_crit_cards(raw_map, card_to_cfg))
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
                        _, wt = _eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=12.0,
                        )
                        if wt:
                            whistle_tag = wt
                if n_eff == 1:
                    evs_r1 = [
                        _eval_single_card_trammel_gain_ev(
                            cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                            already_maxed_crit_cnt=maxed_crit_cnt,
                            whistle_70_ev=10.0, whistle_100_ev=12.0,
                        )[0]
                        for cfg_k, cur_v, eff_g in unmaxed_cards
                    ]
                    ev_rand = sum(evs_r1) / len(evs_r1)
                else:
                    pair_evs = []
                    k_un = len(unmaxed_cards)
                    for i_c in range(k_un):
                        for j_c in range(i_c + 1, k_un):
                            c1, v1, g1 = unmaxed_cards[i_c]
                            c2, v2, g2 = unmaxed_cards[j_c]
                            inc1 = _trammel_comp_increment(c1, v1, g1)
                            inc2 = _trammel_comp_increment(c2, v2, g2)
                            e1_a = _eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                            )[0]
                            e2_b = _eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc1,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                            )[0]
                            e2_a = _eval_single_card_trammel_gain_ev(
                                c2, v2, g2, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                            )[0]
                            e1_b = _eval_single_card_trammel_gain_ev(
                                c1, v1, g1, rem_turns, state, w_strat,
                                already_maxed_crit_cnt=maxed_crit_cnt + inc2,
                                whistle_70_ev=10.0, whistle_100_ev=12.0,
                            )[0]
                            pair_evs.append(0.5 * (e1_a + e2_b + e2_a + e1_b))
                    ev_rand = sum(pair_evs) / len(pair_evs)
                base_ev = round(ev_rand + 3.0 * mate_w, 1)
                w_sfx = f"·{whistle_tag}?" if whistle_tag else ""
                short_tag = f"{short_tag}(期望+{exp_eff_g:.0f}熟{w_sfx})"
            else:
                # #27 全队 +30：按当前熟练度降序推进，同步递增多满彩竞争计数 m_eff
                ordered = sorted(
                    unmaxed_cards,
                    key=lambda x: (1 if int(x[0]) in NON_CRIT_EQUIPMENT_IDS else 0, -x[1]),
                )
                ev_sum = 0.0
                m_eff = maxed_crit_cnt
                for cfg_k, cur_v, eff_g in ordered:
                    ev_k, w_tag_k = _eval_single_card_trammel_gain_ev(
                        cfg_k, cur_v, eff_g, rem_turns, state, w_strat,
                        already_maxed_crit_cnt=m_eff,
                        whistle_70_ev=10.0, whistle_100_ev=12.0,
                    )
                    ev_sum += ev_k
                    if w_tag_k:
                        whistle_tag = w_tag_k
                    m_eff += _trammel_comp_increment(cfg_k, cur_v, eff_g)
                base_ev = round(ev_sum + 3.0 * mate_w, 1)
                w_sfx = f"·{whistle_tag}" if whistle_tag else (f"·满{maxed_new}张" if maxed_new > 0 else "")
                short_tag = f"{short_tag}(实+{eff_total}熟{w_sfx})"
        else:
            if rand_n > 0:
                m_cur = 0.0
                ev_acc = 0.0
                for _ in range(rand_n):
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
    elif cid == 82:
        # 120金T0真神彩蛋：直接计算一次笔记（7局实测均值 +175~300属性 / +161~240上限，上限神局核心胜负手）
        high_roll_note_bonus = 18.0 if rem_turns >= 12 else (10.0 if rem_turns >= 5 else 4.0)
        if note_stat > 0 or note_cap > 0:
            base_ev = max(195.0, note_stat * 1.15 + note_cap * 0.22) + high_roll_note_bonus
        else:
            base_ev = 215.0 + high_roll_note_bonus
    elif cid == 76:
        # 120金功能型彩蛋：随机获得1个新的球员位置 + 队友属性提升（主控六维属性+0、上限+0）
        base_ev = round(2.0 + 10.0 * mate_w, 1)
    elif cid in (20003, 20002):
        base_ev = 165.0 if cid == 20003 else 142.0
    elif cid in (20001, 20013, 20022):
        base_ev = 92.0
    elif cid == 107:
        # 100金破限满体蛋：体力上限+10 且 当场回满体力（按 ps_cap + 10 算真实回满量！）
        eff_ps = max(0, (ps_cap + 10) - ps)
        ps_gain = eff_ps
        cap_10_bonus = 28.0 * rem_ratio + 6.0
        base_ev = eff_ps * ps_unit + cap_10_bonus
    elif cid in (22, 23, 24):
        # 持续4天每天结束回 10/20/30 体 (state_id: 306/307/308)：
        # 注意：周六/周日购买后，周六、周日、周一(比赛日)均会消耗天数或直接溢出；
        # 且若下周初必出固定/排队回体事件（第5周R36许愿+40体、第1周R10集训+30体、哨子ID70+40体/ID71+70体），持续回体将大面积溢出浪费！
        daily_ps = g_meta.get("daily_ps", 20) if g_meta else 20
        sched_c = get_upcoming_schedule_context(state)
        day1_eff_ps = min(daily_ps, max(0, ps_cap - ps))
        future_days = min(3, max(0, rem_turns))
        overlap_discount = 0.72
        if sched_c.get("queued_id71"):
            overlap_discount = 0.22
        elif week_no == 5 or sched_c.get("queued_id70"):
            overlap_discount = 0.34
        elif week_no == 1 or week_no >= 6:
            overlap_discount = 0.45
        if ps >= 80:
            overlap_discount *= 0.65
        future_eff_ps = future_days * daily_ps * overlap_discount
        base_ev = (day1_eff_ps * 0.55 + future_eff_ps) * (ps_unit * 0.85) + 3.0 * mate_w
    elif cid == 10151:
        # 100金预支300金（净+200金）+ 器材指导书+(state:302) + 永久打工金币-60(state:447)：
        # 前期缺钱买商店T0道具时可应急，但亏损1次周末行动机会成本与后续打工收益；第5~7周因决赛+210金饱和彻底贬值
        if week_no <= 2:
            base_ev = 82.0
        elif week_no == 3:
            base_ev = 68.0
        elif week_no == 4:
            base_ev = 52.0
        elif week_no == 5:
            base_ev = 32.0
        else:
            base_ev = 12.0
        short_tag = f"{short_tag}(净+200金)"
    elif g_meta and "sat_gold" in g_meta:
        # 周六零用钱补助 (58:+40金, 59:+80金, 60:+110金, state_id: 322/323/492)：
        # 前2周买入可连续白嫖 4~5 个周六（共 320~550 金），是支撑中后期连抽高阶扭蛋与买商店神器的长期发动机！第5~6周后迅速贬值
        sat_gold = int(g_meta["sat_gold"])
        rem_saturdays = max(0, 6 - week_no)
        eff_gold_unit = 0.42 if week_no <= 2 else (0.30 if week_no == 3 else (0.15 if week_no == 4 else 0.08))
        early_engine_bonus = (12.0 if sat_gold >= 80 else 6.0) if week_no <= 2 else 0.0
        base_ev = round(rem_saturdays * sat_gold * eff_gold_unit + early_engine_bonus + 2.0 * mate_w, 1)
        short_tag = f"{short_tag}(剩{rem_saturdays}周)"
    elif cid in (28, 29, 30):
        # 器材暴击(28,60金) / 器材暴击+(29,80金) / 器材暴击++(30,100金) [state_id: 310/311/312]：
        # 凹上限神局核心长期乘区！前中期买入覆盖 15~23 训彩圈合训与海滩满级暴击，复利远超单次属性街机
        if trammel_map:
            maxed_cnt = sum(1 for v in trammel_map.values() if v >= 100)
            avg_tram = sum(trammel_map.values()) / max(1, len(trammel_map))
            cur_mult = min(1.48, max(0.65, 0.65 + 0.14 * maxed_cnt + 0.35 * (avg_tram / 100.0)))
            crit_mult = max(1.18, cur_mult) if rem_turns >= 14 else (max(1.0, cur_mult) if rem_turns >= 8 else cur_mult)
        else:
            crit_mult = 1.18 if rem_turns >= 14 else 1.0
        per_turn_crit_ev = 4.8 if cid == 30 else (3.4 if cid == 29 else 2.1)
        high_roll_crit_bonus = (18.0 if cid == 30 else (11.0 if cid == 29 else 5.0)) if rem_turns >= 14 else (
            (10.0 if cid == 30 else (6.0 if cid == 29 else 2.5)) if rem_turns >= 10 else 0.0
        )
        base_ev = rem_turns * per_turn_crit_ev * crit_mult + high_roll_crit_bonus + 4.0 * mate_w
    elif cid in (31, 32, 33):
        # 训练增强(31,60金,+1基础主属性/训) / +(32,80金,+2) / ++(33,100金,+3) [state_id: 313/314/315]：
        # +1/+2/+3 直接加在训练底层基础主属性上，后续吃器材彩圈、队友合训、成长率与吹哨乘区，且不受 >=1200 属性折半限制！
        stat_per_turn = 3 if cid == 33 else (2 if cid == 32 else 1)
        high_roll_train_bonus = (16.0 if cid == 33 else (10.0 if cid == 32 else 5.0)) if rem_turns >= 14 else (
            (10.0 if cid == 33 else (6.0 if cid == 32 else 2.5)) if rem_turns >= 10 else 0.0
        )
        base_ev = rem_turns * (stat_per_turn * 2.85) + high_roll_train_bonus + 4.0 * mate_w
    elif cid in (97, 98):
        # 延迟满足(97,80金: 5天后全队全属性+13 => 主角6维各+13原始) / 98(100金: 5天后全维各+20原始)
        # 2026-12-02 统一终局边际口径：5 天后推演属性仅用于防触上限截断与剩余回合计算，不再因跨 1200 错误腰斩！
        if rem_turns >= 4:
            per_d = 13.0 if cid == 97 else 20.0
            stat_ev_97 = 0.0
            real_tot_97 = 0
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
        # 小游戏强化（后续每次小游戏+20/+30体能，训练流路线小游戏次数有限，按实效保守估值）
        base_ev = (22.0 if cid == 95 else 32.0) * rem_ratio + 4.0 * mate_w
    elif g_meta and ("stat" in g_meta or "foc_idx" in g_meta):
        st_id = int(g_meta.get("stat", 0))
        gain = float(g_meta.get("gain", 0))
        orig_p = int(g_meta.get("orig_price", price)) if g_meta else price
        stat_ev = 0.0
        if 101 <= st_id <= 106 and gain > 0:
            stat_ev, real_g = calc_stat_gain_ev(
                st_id, gain, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
            )
            if real_g <= 0:
                short_tag = f"{short_tag}(⚠️已满+0)"
            elif real_g < gain:
                short_tag = f"{short_tag}(实+{real_g})"
            # 纯单维固定直加扭蛋（无设施升级/回体/锁训）与街机小游戏共享第 1~3 周前中期折现口径，消除双标
            if "foc_idx" not in g_meta and ps_gain == 0 and not g_meta.get("lock_train_stat"):
                stat_ev *= _calc_early_flat_stat_scale(state, g_strat, price, orig_p, st_id=st_id)
        elif st_id == 0 and gain > 0:
            per_dim = gain / 6.0
            real_tot = 0
            for k in range(101, 107):
                ev_k, rk = calc_stat_gain_ev(
                    k, per_dim, props, prop_max, g_strat, round_num=round_num, apply_1200_discount=True, rem_trains=rem_turns
                )
                stat_ev += ev_k
                real_tot += rk
            if real_tot < int(round(gain)):
                short_tag = f"{short_tag}(实+{real_tot})"

        fac_ev = 0.0
        if "foc_idx" in g_meta:
            foc_idx = int(g_meta["foc_idx"])
            foc_up = int(g_meta.get("foc_up", 1))
            eff_focus_lvs = _resolve_effective_focus_levels(state)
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
            if eff_lv == 0:
                short_tag = f"{short_tag}(已Lv5)"
            else:
                short_tag = f"{short_tag}(Lv{cur_lv}➔{cur_lv + eff_lv})"

        ps_bonus_ev = 0.0
        penalty_ev = 0.0
        if ps_gain > 0:
            eff_ps_g = min(ps_gain, max(0, ps_cap - ps))
            ps_bonus_ev = eff_ps_g * (ps_unit * 0.90)
        elif ps_gain < 0:
            penalty_ev += abs(ps_gain) * (ps_unit * 1.15 if ps + ps_gain < 45 else ps_unit * 0.95)
        if cid in (10143, 10144):
            penalty_ev += 18.0 * rem_ratio
        if g_meta and g_meta.get("lock_train_stat"):
            # 104(意识暴涨+250/state:344) / 105(防守暴涨+250/state:345)：主力永久不再能从训练中获得该维属性
            # 后期(剩训少)或拿完已接近上限时几乎零代价血赚；前中期且该维成长空间很大(尤其为核心推荐/专注维)时扣减锁训机会成本
            lock_st = int(g_meta["lock_train_stat"])
            lock_real_g = calc_real_stat_gain(
                props.get(lock_st, 200), prop_max.get(lock_st, 1600), gain, apply_1200_discount=True
            )
            headroom_after = max(0, int(prop_max.get(lock_st, 1600)) - (int(props.get(lock_st, 200)) + lock_real_g))
            focus_st_l, _ = get_active_focus()
            rec_stats_l = get_char_rec_stats(state)
            is_key_lock = (focus_st_l == lock_st) or (lock_st in rec_stats_l)
            per_turn_lock = 11.5 if is_key_lock else 7.5
            lock_loss = min(headroom_after * 0.75, rem_turns * per_turn_lock * min(1.0, headroom_after / 450.0))
            penalty_ev += lock_loss
            st_nm_l = STAT_NAMES.get(lock_st, str(lock_st))
            if lock_real_g <= 0:
                short_tag = f"⚡{st_nm_l}+250(⚠️已满+0)"
            elif rem_turns <= 0 or lock_loss < 8.0:
                real_part = f"实+{lock_real_g}·" if lock_real_g < int(gain) else ""
                short_tag = f"⚡{st_nm_l}+250({real_part}无负)"
            else:
                real_part = f"实+{lock_real_g}·" if lock_real_g < int(gain) else ""
                short_tag = f"⚡{st_nm_l}+250({real_part}锁训-{lock_loss:.0f})"

        # 队友属性微调分 (2~4 EV) 按 get_teammate_stat_weight() 自动衰减：开荒新手保留，毕业冲分自动归 0
        is_gold_tier = orig_p >= 95 or cid in (3, 16, 17, 18, 19, 20, 21, 52, 53, 54, 55, 56, 57, 104, 105, 106, 1127)
        raw_mate_boost = 4.0 if (orig_p >= 115 or cid in (113, 114, 115, 116, 117, 118)) else (3.0 if is_gold_tier else 2.0)
        tie_mate_boost = round(raw_mate_boost * mate_w, 2)
        base_ev = max(0.0, stat_ev + fac_ev + ps_bonus_ev + tie_mate_boost - penalty_ev)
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
    total_ev = round(base_ev + mates * mate_unit_ev, 1)
    return total_ev, short_tag, ps_gain


def calc_minigame_dynamic_ev(gid: int, price: int, mates: int, state: dict, strategy: dict) -> tuple[float, str, str]:
    """
    计算 3号建筑·电玩小游戏的真实有效属性当量 (EV)（场外升级后自动结算必拿满额）：
    - 简单(60金/打折30~48金): 必拿主属性 +60
    - 普通(80金/打折40~64金): 必拿主属性 +70
    - 困难(100金/打折50~80金): 必拿主属性 +100
    - 特级(cfg_id=4, 150金/打折75~120金): 全六维各 +25 (合计 +150)！
    - 驻留队友 (👥×1): 触发 teammate_effect 给主角随机推荐/单维 +10 属性 + 默契提升（前期约 +12 EV/人）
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

    rem_trains = get_remaining_trains(state)
    if st_id == 0 and gid == 4:
        # 全维特级小游戏：按六维分别计算扣除 >=1200 折半与上限截断后的真实有效属性当量
        per_dim = base_gain / 6.0
        stat_ev = 0.0
        real_tot = 0
        for k in range(101, 107):
            ev_k, rk = calc_stat_gain_ev(
                k, per_dim, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
            )
            stat_ev += ev_k
            real_tot += rk
        if real_tot < int(round(base_gain)):
            short_name = f"{short_name}(实+{real_tot})"
    elif 101 <= st_id <= 106:
        stat_ev, real_g = calc_stat_gain_ev(
            st_id, base_gain, props, prop_max, strategy, round_num=round_num, apply_1200_discount=True, rem_trains=rem_trains
        )
        if real_g <= 0:
            short_name = f"{short_name}(⚠️已满+0)"
        elif real_g < int(round(base_gain)):
            short_name = f"{short_name}(实+{real_g})"
    else:
        stat_ev = base_gain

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
        stat_ev += ev_mg_sta

    # 街机驻留队友每人提供推荐/单维 +10 原始属性（统一终局边际口径，仅扣满上限溢出）+ 队友默契提升
    open_dim_cnt = sum(1 for k in range(101, 107) if props.get(k, 200) < prop_max.get(k, 1600))
    mate_unit_ev = round(10.0 * (open_dim_cnt / 6.0) + 1.5, 1)
    mate_ev = mates * mate_unit_ev
    # 前后期侧重：前2~3周纯单维固定直加无长期复利且易过早撞 1200 折半墙，与纯单维属性扭蛋共享同一折现口径
    if gid != 4:
        stat_ev *= _calc_early_flat_stat_scale(state, strategy, price, orig_price, st_id=st_id)
    total_ev = round(stat_ev + mate_ev, 1)

    disc_tag = f"折{price}金" if price < orig_price else f"{price}金"
    return total_ev, short_name, disc_tag


def estimate_blind_sunday_minigame_ev(state: dict, strategy: dict, disc_active: bool = False) -> float:
    """
    精确估算周日未开牌 3 选 1 街机池的期望 EV：
    依据实机日志 weight_distribution = {简单: 45%, 普通: 30%, 困难: 25%} 且 6 维等概率随机出 3 台，
    按独立同分布 3 选 1 最大值精确分布 E[max(X1, X2, X3)] = Σ ev_i * (F_i^3 - F_{i-1}^3) 计算，
    既体现多维折半时 3 选 1 避坑能力，又避免高估困难台出现数量。
    """
    tiers = (
        ((1, 7, 10, 19, 31, 34), 30 if disc_active else 60, 0.45 / 6.0),
        ((2, 8, 11, 20, 32, 35), 40 if disc_active else 80, 0.30 / 6.0),
        ((3, 9, 12, 21, 33, 36), 50 if disc_active else 100, 0.25 / 6.0),
    )
    outcomes: list[tuple[float, float]] = []
    for gids, p_cost, prob in tiers:
        for gid_k in gids:
            ev_k = calc_minigame_dynamic_ev(gid_k, p_cost, 0, state, strategy)[0]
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


def calc_shop_bond_item_ev(
    iid: int,
    price: int,
    state: dict,
    trammel_override: dict = None,
    strategy: Optional[dict] = None,
) -> dict:
    """
    基于 supactor_dict 实时器材熟练度 (0..100) 与本局剩余训练回合数，
    精确计算商店『全器材熟练+5/+10/+15』(1113/1111/1112) 的动态有效属性当量 (EV)（v0.10.2 离散台阶校准）：
    - 区分 NON_CRIT_EQUIPMENT_IDS（哨子 11004 单独走 70/100 里程碑；其余不可暴击器材计 0 EV）；
    - 可暴击器材按每训固定 +13 离散台阶为主值 + 15% 空转垫步残值计价，剩余回合来不及满彩自动归零；
    - 已满 100 熟练的器材溢出部分计 0 EV，并统计实际减少的满彩点击次数 saved_clicks。
    """
    meta = STORE_ITEM_CATALOG.get(iid, {})
    gain = int(meta.get("trammel_gain", 5))
    rem_turns = get_remaining_trains(state)
    if rem_turns <= 0:
        return {"ev": 0.0, "eff_total": 0, "maxed_new": 0, "saved_clicks": 0, "w_gain": 0, "tag": "末周0训"}

    w_strat = (strategy or {}).get("weights") or {}
    raw_map = trammel_override if trammel_override is not None else (
        state.get("supactor_trammel") or state.get("supactor_card_trammel") or {}
    )
    card_to_cfg = state.get("supactor_card_to_cfg", {})

    if raw_map:
        m_eff = float(_count_maxed_crit_cards(raw_map, card_to_cfg))
        eff_total = 0
        maxed_new = 0
        saved_clicks = 0
        w_gain = 0
        ev_sum = 0.0
        whistle_tag = ""
        ordered_items = sorted(
            raw_map.items(),
            key=lambda kv: (
                1 if int(card_to_cfg.get(kv[0], kv[0])) in NON_CRIT_EQUIPMENT_IDS else 0,
                -min(100, max(0, int(kv[1]))),
            ),
        )
        for k_id, cur_t in ordered_items:
            cfg_id = card_to_cfg.get(k_id, k_id)
            cur_v = min(100, max(0, int(cur_t)))
            if cur_v >= 100:
                continue
            eff_g = min(gain, 100 - cur_v)
            eff_total += eff_g
            new_v = cur_v + eff_g
            if int(cfg_id) not in NON_CRIT_EQUIPMENT_IDS:
                if new_v >= 100:
                    maxed_new += 1
                n_before = -(-max(0, 100 - cur_v) // 13)
                n_after = -(-max(0, 100 - new_v) // 13)
                saved_clicks += max(0, n_before - n_after)
            if int(cfg_id) == 11004:
                w_gain = eff_g
            ev_k, w_tag_k = _eval_single_card_trammel_gain_ev(
                cfg_id, cur_v, eff_g, rem_turns, state, w_strat,
                already_maxed_crit_cnt=m_eff,
                whistle_70_ev=8.0, whistle_100_ev=10.0,
            )
            ev_sum += ev_k
            if w_tag_k:
                whistle_tag = w_tag_k
            m_eff += _trammel_comp_increment(cfg_id, cur_v, eff_g)

        ev = round(ev_sum, 1)
        tag_parts = [f"+{eff_total}熟"]
        if saved_clicks > 0:
            tag_parts.append(f"省{saved_clicks}训")
        elif maxed_new == 0 and not whistle_tag:
            tag_parts.append("省0训")
        if whistle_tag:
            tag_parts.append(whistle_tag)
        elif maxed_new > 0:
            tag_parts.append(f"满{maxed_new}张")
        return {
            "ev": ev,
            "eff_total": eff_total,
            "maxed_new": maxed_new,
            "saved_clicks": saved_clicks,
            "w_gain": w_gain,
            "tag": "·".join(tag_parts),
        }

    approx_one = calc_equip_trammel_option_ev(45, gain, rem_turns, w_strat, fractional_step=True)["ev"]
    small_disc = 0.75 if gain < 10 else 1.0
    eff_total = 5 * gain
    ev = round((4.0 * approx_one * small_disc) + gain * 0.45 * min(1.0, rem_turns / 20.0), 1)
    return {"ev": ev, "eff_total": eff_total, "maxed_new": 0, "saved_clicks": 0, "w_gain": gain, "tag": f"约+{eff_total}熟"}


def get_weekday_gold_reserve(state: dict) -> tuple[int, str]:
    """
    计算平日训练回合进入本周六（或完成 650 金任务）前必须稳保的最低金币底仓 (reserve_gold, reason)：
    1. 650 金任务未达标期（active_gold_task status==1 且 exp_r <= deadline_round）：
       扣除截止前固定比赛 (+70×N)、周六补助与 R10 集训 (+30) 后，剩余目标额为硬底仓；
    2. 本局尚未购入 #82 彩蛋笔记（单局限 1 次）且处于第 1~5 周（week_no <= 5）：
       必须确保进入本周六时手握 >= 120 金（扣除本周六尚未入账的周六补助与 R09->R10 集训 +30 金）；
       特别是第 1 周 (R01~R06) 无周六补助且周一无比赛，严格需留足 120 金，绝不可因买商店 Buff/手册打穿底仓；
    3. 已买过 #82 彩蛋笔记或进入第 6~7 周（且无 650 金任务）时，底仓为 0。
    """
    exp_r = infer_exp_round(state)
    week_no = min(7, (exp_r - 1) // 7 + 1)
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1
    act_st = state.get("active_states", set())
    sat_allow = 110 if 492 in act_st else (80 if 323 in act_st else (40 if 322 in act_st else 0))

    task_reserve = 0
    gold_task = state.get("active_gold_task")
    if (
        gold_task
        and gold_task.get("status") == 1
        and exp_r <= int(gold_task.get("deadline_round", 31) or 31)
    ):
        deadline_r = int(gold_task.get("deadline_round", 31) or 31)
        target = int(gold_task.get("target", 650) or 650)
        passive_match = sum(70 for mr in (8, 15, 29) if exp_r < mr <= deadline_r)
        passive_sat = sum(sat_allow for sr in (6, 13, 20, 27) if exp_r < sr <= deadline_r) if sat_allow > 0 else 0
        passive_camp = 30 if exp_r < 10 <= deadline_r else 0
        task_reserve = max(0, target - passive_match - passive_sat - passive_camp)

    note_reserve = 0
    if not is_note_egg_exhausted(state) and week_no <= 5:
        sat_pending = sat_allow if day_idx < 5 else 0
        fixed_before_sat = 30 if exp_r == 9 else 0
        note_reserve = max(0, 120 - sat_pending - fixed_before_sat)

    if task_reserve > 0 and task_reserve >= note_reserve:
        return task_reserve, "650金任务"
    if note_reserve > 0:
        return note_reserve, "攒120金笔记"
    return 0, ""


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
    gold_reserve, _ = get_weekday_gold_reserve(state)
    breaks_reserve = (gold - p) < gold_reserve
    if week_no <= 4:
        gold_unit_ev = 0.40 if gold >= 240 else 0.48
    elif week_no <= 6:
        gold_unit_ev = 0.32 if gold >= 240 else 0.38
    else:
        gold_unit_ev = 0.25

    net_ev = round(ev - p * gold_unit_ev, 1)
    has_milestone = (int(b_info.get("maxed_new", 0) or 0) > 0) or ("哨➔" in str(b_info.get("tag") or ""))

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


def calc_shop_facility_item_ev(iid: int, price: int, state: dict, strategy: dict) -> dict:
    """计算商店『训练设施直升书I/II』(13010..18020, +1/+2级) 的 P5 同口径动态复利 EV。"""
    return calc_shop_facility_book_p5_ev(iid, state, strategy)


def calc_keep_gold_ev(rem_gold: float, state: dict, is_final_single_weekend: bool = False) -> float:
    """
    计算周末结束带入下周的留存金币真实期望价值（围绕「下周六保120金抽T0彩蛋笔记#82」与平日商店周转金定价）：
    - 毕业前最后周末 (R48, is_final_single_weekend=True)：后续0回合，留存金币价值为 0；
    - 周一比赛固定 +70 金规律（除第1周 R01 与第4周海滩合宿 R22 无比赛外，第2/3/5/6周的周一 R08/R15/R29/R36 均有比赛固定 +70 金）：
      * 第1、2、4、5周周末结束：下周一比赛保底 +70 金（另加周六补助 state 322/323/492）。
        因此周日结束留足 `need_120 = max(0, 120 - 70 - sat_allow)`（无补助时即 **50金**）即可保底凑够下周六 **120金** 买彩蛋笔记；
        `50~120金` 区间则提供平日商店买药/买T0器材书的周转缓冲（或下周六抽完80金蛋后周日靠打工再凑120金）。
      * 第3周周末结束 (R21 ➔ 进入第4周海滩合宿 R22)：**海滩周一 R22 无比赛（+0金）**！
        因此必须在第3周周日结束时直接留足 **120金**（减去周六补助），才能在第4周周六 (R27) 握有 120 金防踏空彩蛋笔记！
    - 第6周周末 (R41-42)：下周固定3场比赛保底 +210 金，叠加周六补助后被动进账高达 210~320 金，按分段饱和递减计价。
    """
    if is_final_single_weekend or rem_gold <= 0:
        return 0.0
    g = float(rem_gold)
    gold_task = state.get("active_gold_task")
    exp_r_now = int(state.get("exp_round", 1) or 1)
    deadline_r = int((gold_task or {}).get("deadline_round", 31) or 31)
    act_st = state.get("active_states", set())
    sat_allow = 110.0 if 492 in act_st else (80.0 if 323 in act_st else (40.0 if 322 in act_st else 0.0))
    if (
        gold_task
        and gold_task.get("status") == 1
        and exp_r_now <= deadline_r
    ):
        target = float(gold_task.get("target", 650))
        # 固定于 R31(第5周周三)验收：仅扣减 R31 前必拿的周一比赛 +70 金 (R08/R15/R29，海滩 R22 无比赛) 与周六补助 (R06/13/20/27)
        passive_match = sum(70.0 for mr in (8, 15, 29) if exp_r_now < mr <= deadline_r)
        passive_sat = sum(sat_allow for sr in (6, 13, 20, 27) if exp_r_now < sr <= deadline_r) if sat_allow > 0 else 0.0
        eff_target = max(0.0, target - passive_match - passive_sat)
        if eff_target > 0:
            g_toward = min(g, eff_target)
            g_excess = max(0.0, g - eff_target)
            # 达标 R31 奖励 4 天『龙宫寺集团买单』(商店/扭蛋/小游戏全 0 金，综合约 +350~500 EV)：
            # - 常规 W1~W4 缺口按 1.65 EV/金：周日打工稳压 100 金非必拿蛋与公园划船，同时周六百目鬼高分加训(250~420+ EV)仍自然胜出；
            # - 若进入第 4 周 (exp_r>=22) 且距 eff_target 缺口仍 >140 金（单靠最后 1 个周日普通打工难以达标），升至 2.40 紧急保底 650 金！
            cur_g_now = float(state.get("gold", 0) or 0)
            urgent_deficit = (exp_r_now >= 22) and ((eff_target - cur_g_now) > 140.0)
            rate_toward = 2.40 if urgent_deficit else 1.65
            return round(g_toward * rate_toward + g_excess * 0.25, 1)
    exp_r = exp_r_now
    week_no = min(7, (exp_r - 1) // 7 + 1)
    arch = detect_lineup_archetype(state)
    arch_gold_mult = float(arch.get("keep_gold_mult", 1.0))
    if week_no >= 6:
        passive_w7 = 210.0 + sat_allow  # 下周3场比赛(3×70=210金) + R48周六补助
        extra_store_cap = 140.0 if arch.get("archetype") == "store" else 0.0
        tier1_cap = max(0.0, 260.0 + extra_store_cap - passive_w7)  # 刚需缺口（凑够R48的120金扭蛋/街机 + 商店高优属性道具）
        tier2_cap = max(0.0, 390.0 + extra_store_cap - passive_w7)  # 次级商店属性书消化上限
        g1 = min(g, tier1_cap)
        g2 = max(0.0, min(g, tier2_cap) - tier1_cap)
        g3 = max(0.0, g - max(tier1_cap, tier2_cap))
        return round((g1 * 0.28 + g2 * 0.16 + g3 * 0.08) * (1.0 + (arch_gold_mult - 1.0) * 0.5), 1)
    note_egg_done = is_note_egg_exhausted(state)
    if week_no == 3:
        if note_egg_done:
            # 本局已出现/购入 #82 彩蛋笔记（无证据表明一局出现2次）：不再为它硬攒 120 金，仅保留海滩周买药/普通周转金的平滑估价
            need_base = max(0.0, 60.0 - sat_allow)
            buf_cap = need_base + 80.0
            g0 = min(g, need_base)
            g1 = max(0.0, min(g, buf_cap) - need_base)
            g2 = max(0.0, min(g, 220.0) - buf_cap)
            g3 = max(0.0, g - max(220.0, buf_cap))
            return round((g0 * 0.42 + g1 * 0.32 + g2 * 0.22 + g3 * 0.14) * arch_gold_mult, 1)
        # 第3周周日(R21)特例：下周是第4周海滩合宿(R22)，周一无比赛(+0金)！必须直接带足 120 金出周日，下周六才有 120 金买彩蛋笔记
        need_120 = max(0.0, 120.0 - sat_allow)
        buf_cap = need_120 + 60.0
        g0 = min(g, need_120)
        g1 = max(0.0, min(g, buf_cap) - need_120)
        g2 = max(0.0, min(g, 240.0) - buf_cap)
        g3 = max(0.0, g - max(240.0, buf_cap))
        return round((g0 * 0.56 + g1 * 0.38 + g2 * 0.26 + g3 * 0.18) * arch_gold_mult, 1)
    # 第1、2、4、5周：下周一均有比赛固定 +70 金！留 50 金即可在下周六凑满 120 金（50+70=120），50~120 金为平日买药/T0道具及连抽缓冲
    passive_next = 70.0 + sat_allow
    need_120 = 0.0 if note_egg_done else max(0.0, 120.0 - passive_next)  # 已出现笔记或有 80/110 金周六补助时无需凑 120 金！
    buf_cap = (
        (45.0 if (sat_allow >= 80.0 and week_no >= 4) else 90.0)
        if note_egg_done
        else (need_120 + (45.0 if (sat_allow >= 80.0 and week_no >= 4) else 70.0))
    )
    g0 = min(g, need_120)
    g1 = max(0.0, min(g, buf_cap) - need_120)
    g2 = max(0.0, min(g, 200.0) - buf_cap)
    g3 = max(0.0, g - max(200.0, buf_cap))
    if sat_allow >= 80.0 and week_no >= 4:
        # 已持有『每周六+80/+110金』印钞机且进入第4~5周：后续被动金币高达 370~600 金，严防继续打工屯钱导致 R48 爆仓作废
        return round((g0 * 0.50 + g1 * 0.24 + g2 * 0.12 + g3 * 0.05) * arch_gold_mult, 1)
    w_mult = 1.0 if week_no <= 4 else 0.88
    # 第5周：>200 金的富余部分边际价值显著下降（实测第6周周末常攒 500+、R48 余 700+ 金花不完），g3 系数 0.18 ➔ 0.11（折后约 0.10/金）
    g3_rate = 0.18 if week_no <= 4 else 0.11
    if note_egg_done:
        return round((g1 * 0.38 + g2 * 0.26 + g3 * g3_rate) * w_mult * arch_gold_mult, 1)
    return round((g0 * 0.62 + g1 * 0.40 + g2 * 0.28 + g3 * g3_rate) * w_mult * arch_gold_mult, 1)


def calc_sunday_blind_gasha_ev(
    budget: int,
    state: dict,
    sunday_pivot: dict = None,
    gasha_discount: bool = False,
) -> dict:
    """
    基于 edu_team_building_data.weight_distribution (如场外升满后 {1:35, 2:30, 3:25, 4:9})，
    精确遍历周日 3 台扭蛋机 4^3 = 64 种档位组合，计算在给定金币预算 budget 下的：
    - 3选1最优机台期望 EV (machine_ev)
    - 含剩余金币留存价值 (calc_keep_gold_ev 分段饱和折现)、『周日明牌期权托底（若刷出普通蛋则改买高EV商店道具+轻度打工）』
      以及『凹上限神局期权溢价（保留 >=100/120 金进周日博取 82彩色笔记 / 100熟练暴涨+ / 30器材暴击++ 的上分位爆发价值）』的综合期望 (total_ev)
    """
    w = state.get("gasha_weights") or {1: 35, 2: 30, 3: 25, 4: 9}
    tot_w = max(1, sum(w.values()))
    probs = {k: w.get(k, 0) / tot_w for k in (1, 2, 3, 4)}

    rem_turns = get_remaining_trains(state)
    note_stat = state.get("note_stat_sum", 0)
    note_cap = state.get("note_cap_sum", 0)
    note_ev = max(195.0, note_stat * 1.15 + note_cap * 0.22) if (note_stat > 0 or note_cap > 0) else 215.0
    # 凹上限神局视角：前中期周日刷出彩蛋(120金)/金蛋(100金)/紫蛋(80金)时，玩家可挑走 82读笔记 / 30器材暴击++ / 33训练增强++ / 59&60周六补助 / Lv+2&+3升级包，
    # 其长期复利价值高于常规纯属性蛋；但溢价需克制校准，避免周日未开池盲盒期望虚高反杀周六眼前实锤 120 金彩蛋（如单维+100）！
    high_roll_t4 = 22.0 if rem_turns >= 14 else (14.0 if rem_turns >= 10 else (8.0 if rem_turns >= 4 else 0.0))
    high_roll_t3 = 12.0 if rem_turns >= 14 else (8.0 if rem_turns >= 10 else (3.0 if rem_turns >= 4 else 0.0))
    high_roll_t2 = 6.0 if rem_turns >= 14 else (3.0 if rem_turns >= 10 else 0.0)
    arch_g_mult = float(detect_lineup_archetype(state).get("gasha_ev_mult", 1.0))
    # 82 号彩蛋笔记在任何流派都保底 100% 原值，仅对非笔记扭蛋池按流派微调；本局已出现/购入 #82 后彩蛋池不再计入笔记溢价
    if is_note_egg_exhausted(state):
        tier4_ev = round((0.90 * 112.0 + 0.10 * 12.0 + 5.6 + high_roll_t4 * 0.7) * arch_g_mult, 1)
    else:
        tier4_ev = round(0.16 * note_ev + (0.74 * 112.0 + 0.10 * 12.0 + 5.6 + high_roll_t4) * arch_g_mult, 1)

    c1, c2, c3, c4 = (30, 40, 50, 60) if gasha_discount else (60, 80, 100, 120)
    tier_specs = {
        1: {"cost": c1, "ev": round(40.0 * arch_g_mult, 1)},
        2: {"cost": c2, "ev": round((62.0 + high_roll_t2) * arch_g_mult, 1)},
        3: {"cost": c3, "ev": round((90.0 + high_roll_t3) * arch_g_mult, 1)},
        4: {"cost": c4, "ev": tier4_ev},
    }

    pivot_ev = float(sunday_pivot["sunday_ev"]) if sunday_pivot else 0.0
    after_gasha_shop = sunday_pivot.get("after_gasha_shop", {}) if sunday_pivot else {}
    keep_budget_ev = calc_keep_gold_ev(budget, state, is_final_single_weekend=False)

    exp_total = 0.0
    exp_machine_ev = 0.0
    exp_left_gold = 0.0
    pivot_prob = 0.0

    for t1 in (1, 2, 3, 4):
        for t2 in (1, 2, 3, 4):
            for t3 in (1, 2, 3, 4):
                p_comb = probs[t1] * probs[t2] * probs[t3]
                if p_comb <= 0:
                    continue
                best_comb_tot = max(keep_budget_ev, pivot_ev)
                used_pivot = pivot_ev > keep_budget_ev
                best_m_ev = 0.0
                best_rem = budget
                for t in (t1, t2, t3):
                    spec = tier_specs[t]
                    if spec["cost"] <= budget:
                        rem = budget - spec["cost"]
                        rem_keep_ev = calc_keep_gold_ev(rem, state, is_final_single_weekend=False)
                        extra_shop = after_gasha_shop.get(rem)
                        if extra_shop:
                            after_shop_keep = calc_keep_gold_ev(rem - extra_shop["cost"], state, is_final_single_weekend=False)
                            shop_net = extra_shop["ev"] - (rem_keep_ev - after_shop_keep)
                        else:
                            shop_net = 0.0
                        cand_tot = spec["ev"] + rem_keep_ev + max(0.0, shop_net)
                        if cand_tot > best_comb_tot:
                            best_comb_tot = cand_tot
                            best_m_ev = spec["ev"]
                            best_rem = rem - (extra_shop["cost"] if extra_shop and shop_net > 0 else 0)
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
    wk_prior = {1: 274.0, 2: 284.0, 3: 320.0, 4: 270.0, 5: 325.0, 6: 315.0}.get(week_no, 290.0)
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
        ratio = max(0.82, min(1.18, sat_med / max(1.0, ref_med)))
        mu_base = wk_prior * (0.65 + 0.35 * ratio)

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

    # 周日加训耗体 -80%（约 -4~-6 体，6 号 +4 体），50+ 体基本 0% 失败率
    ps_pre = int(ps_sun_before_train)
    if ps_pre >= 50:
        low_ps_scale = 1.0
    elif ps_pre >= 42:
        low_ps_scale = 0.90 + 0.10 * (ps_pre - 42) / 8.0
    elif ps_pre >= 30:
        low_ps_scale = 0.72 + 0.18 * (ps_pre - 30) / 12.0
    else:
        low_ps_scale = 0.62

    mu_eff = max(80.0, (mu_base - buff_expire_pen) * low_ps_scale)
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


def _build_weekend_shop_optimizer(state: dict, strategy: dict, ctx: dict) -> dict:
    """阶段 1/4：商店货架盘点与动态寻优器（0金白嫖、体力药水、全器材熟练度、训练设施书、属性书与 V_ps 凹势函数）。"""
    ps_cap = ctx["ps_cap"]
    props = ctx["props"]
    prop_max = ctx["prop_max"]
    round_num = ctx["round_num"]
    sched_ctx = ctx["sched_ctx"]
    arch_shop_stat_buy = ctx["arch_shop_stat_buy"]
    week_no = ctx["week_no"]
    next_week_trains = ctx["next_week_trains"]
    is_final_single_weekend = ctx["is_final_single_weekend"]
    gold_keep_unit_ev = ctx["gold_keep_unit_ev"]

    def keep_gold_ev(rem_g: float) -> float:
        return calc_keep_gold_ev(rem_g, state, is_final_single_weekend=is_final_single_weekend)

    def _v_ps_single(fin_ps: int, extra_w_gain: int = 0, cap_override: Optional[int] = None) -> float:
        """
        v0.10.0 单套严格凹形终态体力价值函数 V_ps(fin_ps)（彻底根除正收益+负惩罚双重计价）：
        - 毕业前最后周末 (next_week_trains == 0)：恒返回 0.0；
        - 严格非递增边际斜率（低体有效单价 1.60~1.80 EV/体；海滩前夕 week_no==3 为 1.80~2.00 EV/体）：
          * [0, floor_ps - 18]        : 1.80 EV/体（海滩前夕 2.00）
          * [floor_ps - 18, floor_ps] : 1.60 EV/体（海滩前夕 1.80）
          * [floor_ps, target_ps]     : 0.95 EV/体（海滩前夕 1.15）
          * [target_ps, cap]          : 0.22~0.45 EV/体（按事件替代程度递减）
          * > cap                     : 0.0 EV/体（溢出归零）
        """
        if next_week_trains == 0:
            return 0.0
        ctx = get_upcoming_schedule_context(state, extra_whistle_gain=extra_w_gain) if extra_w_gain > 0 else sched_ctx
        cap = max(ps_cap, int(cap_override or ps_cap))
        x = max(0, min(cap, int(fin_ps)))
        floor_ps = min(cap, int(ctx["safe_ps_floor"]))
        target_ps = min(cap, max(floor_ps, int(ctx["target_pot_ps"])))
        deep_ps = max(0, floor_ps - 18)

        s_deep = 2.00 if week_no == 3 else 1.80
        s_low = 1.80 if week_no == 3 else 1.60
        s_mid = 1.15 if week_no == 3 else 0.95
        if ctx["queued_id71"]:
            s_hi = 0.25
        elif week_no == 5 or ctx["queued_id70"]:
            s_hi = 0.32
        elif week_no == 1:
            s_hi = 0.30
        elif week_no == 3:
            s_hi = 0.45
        elif week_no == 6:
            s_hi = 0.22
        else:
            s_hi = 0.38

        v = min(x, deep_ps) * s_deep
        if x > deep_ps:
            v += (min(x, floor_ps) - deep_ps) * s_low
        if x > floor_ps:
            v += (min(x, target_ps) - floor_ps) * s_mid
        if x > target_ps:
            v += (x - target_ps) * s_hi
        return round(v, 2)

    def _v_ps_dist(ps_dist: dict[int, float], extra_w_gain: int = 0, cap_override: Optional[int] = None) -> float:
        if next_week_trains == 0:
            return 0.0
        return sum(prob * _v_ps_single(p_v, extra_w_gain=extra_w_gain, cap_override=cap_override) for p_v, prob in ps_dist.items())

    def v_ps_delta(start_p: int, end_p: int, extra_w_gain: int = 0, cap_override: Optional[int] = None) -> float:
        """单套凹势函数的严格单步增量 V_ps(end_p) - V_ps(start_p)（可正可负，跨步严格 Telescoping 零重复计价）。"""
        if next_week_trains == 0:
            return 0.0
        return round(
            _v_ps_single(end_p, extra_w_gain=extra_w_gain, cap_override=cap_override)
            - _v_ps_single(start_p, extra_w_gain=extra_w_gain, cap_override=cap_override),
            1,
        )

    store_items = [it for it in state.get("store_items", []) if it["num"] > 0]
    w_mates = state.get("weekend_teammates", {})
    sels = state.get("weekend_selections", {})
    gashapons = state.get("gashapon_list", [])
    minigames = state.get("minigame_list", [])

    # 1. 盘点商店道具并计算每件道具的动态 EV：0金白嫖、体力药水、全器材熟练度、训练设施书、直接加属性道具
    free_items = []
    stamina_items = []
    value_items = []
    stat_shop_items = []
    inv_candidates = []  # 可参与周末金币预算分配与机会成本PK的商店投资项 (bond / facility / 高优stat)

    w_cfg = strategy["weights"]
    base_w_map = w_cfg["stat_base_value"]
    growth_scale = float(w_cfg.get("growth_rate_synergy_scale", 0.35))
    iso_106_mult = float(w_cfg.get("isolated_106_catchup_extra_mult", 1.08))
    stamina_104_decay = float(w_cfg.get("stamina_104_early_decay_ratio", 0.85))
    growth_rates = state.get("growth_rates", {})

    sorted_by_low = sorted(props.items(), key=lambda x: x[1] / max(1, prop_max.get(x[0], 1600)))
    short_stats = {k for k, _ in sorted_by_low[:2]}
    rec_stats = get_char_rec_stats(state)
    rem_trains_now = get_remaining_trains(state)

    def eval_shop_stat_item(iid: int, cnt: int, cur_props: dict) -> dict:
        """
        基于当前六维属性 cur_props 与上限 prop_max，计算购买 cnt 件商店属性道具 iid 的：
        - 真实入账属性点 real_gain（扣除 >=1200 折半与触顶归零）
        - 动态有效属性当量 ev
        - 购买后的递推属性字典 next_props
        - 精确展示标签 tag
        """
        meta = STORE_ITEM_CATALOG[iid]
        mode = meta.get("mode", "single")
        st_id = int(meta.get("stat", 0))
        raw_per = int(meta.get("gain", 20))
        per_stat = int(meta.get("per_stat", raw_per))
        sim_p = dict(cur_props)
        tot_ev = 0.0
        tot_real = 0.0

        for _ in range(max(1, cnt)):
            if mode == "all_6":
                for k in range(101, 107):
                    ev_k, real_k = calc_stat_gain_ev(
                        k, per_stat, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    tot_ev += ev_k
                    tot_real += real_k
                    sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
            elif mode == "rec_2":
                for k in rec_stats:
                    ev_k, real_k = calc_stat_gain_ev(
                        k, per_stat, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    tot_ev += ev_k
                    tot_real += real_k
                    sim_p[k] = min(prop_max.get(k, 1600), sim_p.get(k, 200) + real_k)
            elif mode == "rec_1":
                ev_sum = 0.0
                real_sum = 0.0
                step_reals = {}
                for k in rec_stats:
                    ev_k, real_k = calc_stat_gain_ev(
                        k, raw_per, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    ev_sum += 0.5 * ev_k
                    real_sum += 0.5 * real_k
                    step_reals[k] = real_k
                tot_ev += ev_sum
                tot_real += real_sum
                for k, rk in step_reals.items():
                    sim_p[k] = min(prop_max.get(k, 1600), int(round(sim_p.get(k, 200) + 0.5 * rk)))
            elif mode == "rand_1":
                ev_sum = 0.0
                real_sum = 0.0
                for k in range(101, 107):
                    ev_k, real_k = calc_stat_gain_ev(
                        k, raw_per, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                    )
                    ev_sum += ev_k / 6.0
                    real_sum += real_k / 6.0
                tot_ev += ev_sum
                tot_real += real_sum
            else:
                ev_k, real_k = calc_stat_gain_ev(
                    st_id, raw_per, sim_p, prop_max, strategy, round_num, True, rem_trains_now
                )
                tot_ev += ev_k
                tot_real += real_k
                sim_p[st_id] = min(prop_max.get(st_id, 1600), sim_p.get(st_id, 200) + real_k)

        raw_tot = raw_per * max(1, cnt)
        real_disp = int(round(tot_real)) if abs(tot_real - round(tot_real)) < 0.05 else round(tot_real, 1)
        if mode == "all_6":
            p_tot = per_stat * max(1, cnt)
            if real_disp <= 0:
                tag = f"全属性+{p_tot}·⚠️已满+0"
            elif real_disp < raw_tot:
                tag = f"全属性+{p_tot}·实+{real_disp}"
            else:
                tag = f"全属性+{p_tot}·共+{raw_tot}"
        elif mode == "rec_1":
            full_recs = [STAT_NAMES.get(k, str(k)) for k in rec_stats if cur_props.get(k, 200) >= prop_max.get(k, 1600)]
            if real_disp <= 0:
                tag = f"随机推+{raw_tot}·⚠️双推已满+0"
            elif full_recs:
                tag = f"随机推+{raw_tot}·⚠️{full_recs[0]}满·实均+{real_disp}"
            elif real_disp < raw_tot:
                tag = f"随机推+{raw_tot}·实均+{real_disp}"
            else:
                rec_s = "/".join(STAT_NAMES.get(k, str(k)) for k in rec_stats)
                tag = f"随机推+{raw_tot}·{rec_s}"
        elif mode == "rec_2":
            if real_disp <= 0:
                tag = f"双推+{raw_tot}·⚠️已满+0"
            elif real_disp < raw_tot:
                tag = f"双推+{raw_tot}·实+{real_disp}"
            else:
                tag = f"双推+{raw_tot}"
        elif mode == "rand_1":
            tag = f"随机+{raw_tot}·实均+{real_disp}" if real_disp < raw_tot else f"随机+{raw_tot}"
        else:
            st_nm = STAT_NAMES.get(st_id, "属性")
            if real_disp <= 0:
                tag = f"+{raw_tot}{st_nm}·⚠️已满+0"
            elif real_disp < raw_tot:
                tag = f"+{raw_tot}{st_nm}·实+{real_disp}"
            else:
                tag = f"+{raw_tot}{st_nm}"

        return {
            "ev": round(tot_ev, 1),
            "real_gain": tot_real,
            "raw_gain": raw_tot,
            "next_props": sim_p,
            "tag": tag,
        }

    for it in store_items:
        iid, num, price = it["id"], it["num"], it["price"]
        meta = STORE_ITEM_CATALOG.get(iid)
        if price == 0 or (meta and meta["cat"] == "free"):
            name = meta["name"] if meta else f"免费道具#{iid}"
            free_items.append({"id": iid, "name": name, "num": num, "price": 0})
            continue

        if meta:
            clean_desc = re.sub(r"\([^)]*金[^)]*\)", "", meta["desc"]).strip()
            if meta["cat"] == "stamina":
                ps_gain = meta["ps"]
                is_gamble = bool(meta.get("is_gamble", False))
                max_ps = int(meta.get("max_ps", ps_gain))
                stat_ev = estimate_potion_stat_ev(meta, state)
                eff_gold_cost = max(1.0, price - stat_ev / max(0.35, gold_keep_unit_ev))
                cost_per_ps = round(eff_gold_cost / max(1, ps_gain), 2)
                stamina_items.append({
                    "id": iid,
                    "name": meta["name"],
                    "num": num,
                    "price": price,
                    "ps": ps_gain,
                    "max_ps": max_ps,
                    "stat_ev": stat_ev,
                    "is_gamble": is_gamble,
                    "cost_per_ps": cost_per_ps,
                })
            elif meta["cat"] == "bond" and next_week_trains > 0:
                b_info = calc_shop_bond_item_ev(iid, price, state, strategy=strategy)
                b_ev = b_info["ev"]
                net_over_keep = round(b_ev - price * gold_keep_unit_ev, 1)
                value_items.append({
                    "id": iid,
                    "name": meta["name"],
                    "price": price,
                    "ev": b_ev,
                    "tag": b_info["tag"],
                    "prio": round(50.0 + net_over_keep, 1),
                    "desc": clean_desc,
                })
                if b_ev > price * gold_keep_unit_ev + 8.0 and (b_ev / max(1, price)) >= 0.62:
                    inv_candidates.append({
                        "id": iid,
                        "cat": "bond",
                        "name": meta["name"],
                        "num": num,
                        "price": price,
                        "unit_ev": b_ev,
                        "w_gain": b_info["w_gain"],
                        "tag": b_info["tag"],
                    })
            elif meta["cat"] == "buff" and next_week_trains > 0:
                # 持续回合 Buff 在周六/周日购买会空转周六、周日、下周一比赛日（浪费2~3天），仅提醒留到下周二训练前再买
                days = meta.get("days", 3)
                subcat = meta.get("subcat", "")
                if subcat in ("equip_boost_ps", "equip_boost_free"):
                    crit_ready_cnt, tracked_cnt = get_crit_ready_equipment_count(state)
                    if tracked_cnt > 0 and crit_ready_cnt == 0:
                        value_items.append({
                            "id": iid,
                            "name": f"{meta['name']}(无暴击器材暂缓)",
                            "price": price,
                            "ev": 0.0,
                            "tag": "",
                            "prio": 15,
                            "desc": clean_desc,
                        })
                        continue
                value_items.append({
                    "id": iid,
                    "name": f"{meta['name']}(⏳周二买覆{min(4, days)}训)",
                    "price": price,
                    "ev": 0.0,
                    "tag": "",
                    "prio": 42 if meta["tier"] == "T0" else 35,
                    "desc": clean_desc,
                })
            elif meta["cat"] == "facility" and next_week_trains > 0:
                f_info = calc_shop_facility_item_ev(iid, price, state, strategy)
                f_ev = f_info["ev"]
                net_over_keep = round(f_ev - price * gold_keep_unit_ev, 1)
                value_items.append({
                    "id": iid,
                    "name": meta["name"],
                    "price": price,
                    "ev": f_ev,
                    "tag": f_info["tag"],
                    "prio": round(45.0 + net_over_keep, 1),
                    "desc": clean_desc,
                })
                if f_ev > price * gold_keep_unit_ev + 10.0 and (f_ev / max(1, price)) >= 0.52:
                    inv_candidates.append({
                        "id": iid,
                        "cat": "facility",
                        "name": meta["name"],
                        "num": num,
                        "price": price,
                        "unit_ev": f_ev,
                        "w_gain": 0,
                        "tag": f_info["tag"],
                    })
            elif meta["cat"] == "stat":
                st_id = meta.get("stat", 0)
                gain_v = int(meta.get("gain", 20))
                eval_1 = eval_shop_stat_item(iid, 1, props)
                unit_ev = eval_1["ev"]
                if unit_ev > 0:
                    stat_shop_items.append({
                        "id": iid,
                        "name": meta["name"],
                        "num": num,
                        "price": price,
                        "stat": st_id,
                        "gain": gain_v,
                        "unit_ev": unit_ev,
                        "tag_1": eval_1["tag"],
                    })
                    # 商店流(白神核等)：常规周末也允许把高性价比未折半的属性秘籍纳入商店清仓候选
                    if (
                        arch_shop_stat_buy
                        and next_week_trains > 0
                        and unit_ev > price * gold_keep_unit_ev + 6.0
                        and (unit_ev / max(1, price)) >= 0.50
                    ):
                        inv_candidates.append({
                            "id": iid,
                            "cat": "stat",
                            "name": meta["name"],
                            "num": 1,
                            "price": price,
                            "unit_ev": unit_ev,
                            "w_gain": 0,
                            "tag": eval_1["tag"],
                        })
                if st_id in short_stats or st_id == 0 or gain_v >= 35 or next_week_trains == 0:
                    eff_cost_w = 0.12 if next_week_trains == 0 else gold_keep_unit_ev
                    net_s = round(unit_ev - price * eff_cost_w, 1)
                    value_items.append({
                        "id": iid,
                        "name": meta["name"],
                        "price": price,
                        "ev": unit_ev,
                        "tag": eval_1["tag"],
                        "prio": (round(60.0 + net_s, 1) if next_week_trains == 0 else round(38.0 + net_s, 1)) if unit_ev > 0 else -10.0,
                        "desc": clean_desc,
                    })

    # 稳定必回体药水 (is_gamble=False: 1201/1202/1001~1003) 绝对优先于 50% 赌狗特价饮 (1161~1163)
    stamina_items.sort(key=lambda x: (x.get("is_gamble", False), x["cost_per_ps"], x["price"]))
    value_items.sort(key=lambda x: -x["prio"])
    stat_shop_items.sort(key=lambda x: -(x["unit_ev"] / max(1, x["price"])))
    inv_candidates.sort(key=lambda x: -((x["unit_ev"] - x["price"] * gold_keep_unit_ev) / max(1, x["price"])))

    def plan_final_shop_stats(avail_gold: int, init_props: dict = None) -> dict:
        """毕业前最后周末(R48, 仅周六1动)：在给定剩余金币预算 avail_gold 下，动态递推属性上限与1200折半求商店加属性道具的最优购买组合"""
        if not is_final_single_weekend or avail_gold <= 0 or not stat_shop_items:
            return {"str": "", "cost": 0, "ev": 0.0, "items": []}
        start_props = dict(init_props if init_props is not None else props)
        best_combo = (0.0, 0, [], [])  # (ev, -cost, picked_list, items_list)

        def _dfs(idx: int, rem_g: int, cur_p: dict, acc_ev: float, spent_g: int, picked: list, picked_items: list):
            nonlocal best_combo
            if (acc_ev, -spent_g) > (best_combo[0], best_combo[1]):
                best_combo = (acc_ev, -spent_g, list(picked), list(picked_items))
            if idx >= len(stat_shop_items):
                return
            it = stat_shop_items[idx]
            # 0 件分支
            _dfs(idx + 1, rem_g, cur_p, acc_ev, spent_g, picked, picked_items)
            for cnt in range(1, it["num"] + 1):
                cost_c = cnt * it["price"]
                if cost_c <= rem_g:
                    res_c = eval_shop_stat_item(it["id"], cnt, cur_p)
                    ev_c = res_c["ev"]
                    if ev_c <= 0:
                        break
                    cnt_s = f"×{cnt}" if cnt > 1 else ""
                    picked.append(f"{it['name']}{cnt_s}({res_c['tag']})")
                    picked_items.append({
                        "id": it["id"],
                        "count": cnt,
                        "cat": "stat",
                        "reason": f"末周清仓({res_c['tag']})",
                    })
                    _dfs(idx + 1, rem_g - cost_c, res_c["next_props"], round(acc_ev + ev_c, 1), spent_g + cost_c, picked, picked_items)
                    picked.pop()
                    picked_items.pop()

        _dfs(0, avail_gold, start_props, 0.0, 0, [], [])
        return {
            "str": "+".join(best_combo[2]),
            "cost": -best_combo[1],
            "ev": round(best_combo[0], 1),
            "items": best_combo[3],
        }

    def plan_shop_investments(avail_gold: int) -> dict:
        """
        在常规周末给定可用金币预算 avail_gold 下，求商店『全器材熟练度(1113/1111/1112) / 训练设施书』的最优投资组合：
        - 严格核算机会成本：仅当买入道具的动态 EV 显著高于留存金币成本 (price * gold_keep_unit_ev) 时才买入；
        - 若同时买入多件器材熟练度道具，动态递推熟练度上限(100)防重复高估溢出部分。
        """
        if is_final_single_weekend or avail_gold <= 0 or not inv_candidates:
            return {"str": "", "cost": 0, "ev": 0.0, "net_ev": 0.0, "w_gain": 0, "items": []}

        base_tram = dict(state.get("supactor_trammel") or state.get("supactor_card_trammel") or {})
        best_res = {"str": "", "cost": 0, "ev": 0.0, "net_ev": 0.0, "w_gain": 0, "items": []}

        def _dfs_inv(idx: int, rem_g: int, cur_tram: dict, acc_ev: float, spent_g: int, acc_w: int, picked: list, picked_items: list):
            nonlocal best_res
            net_now = round(acc_ev - spent_g * gold_keep_unit_ev, 1)
            if (net_now, -spent_g) > (best_res["net_ev"], -best_res["cost"]):
                best_res = {
                    "str": "+".join(picked),
                    "cost": spent_g,
                    "ev": round(acc_ev, 1),
                    "net_ev": net_now,
                    "w_gain": acc_w,
                    "items": list(picked_items),
                }
            if idx >= len(inv_candidates):
                return
            it = inv_candidates[idx]
            # 0 件分支
            _dfs_inv(idx + 1, rem_g, cur_tram, acc_ev, spent_g, acc_w, picked, picked_items)
            # 购买 1 件分支 (bond / facility 均限购 1 件)
            if it["price"] <= rem_g:
                if it["cat"] == "bond":
                    b_res = calc_shop_bond_item_ev(it["id"], it["price"], state, trammel_override=cur_tram, strategy=strategy)
                    item_ev = b_res["ev"]
                    w_add = b_res["w_gain"]
                    tag_s = b_res["tag"]
                    gain_v = STORE_ITEM_CATALOG[it["id"]]["trammel_gain"]
                    next_tram = {k: min(100, v + gain_v) for k, v in cur_tram.items()} if cur_tram else {}
                else:
                    item_ev = it["unit_ev"]
                    w_add = 0
                    tag_s = it["tag"]
                    next_tram = cur_tram
                if item_ev > it["price"] * gold_keep_unit_ev + 6.0:
                    picked.append(f"{it['name']}({it['price']}金·{tag_s})")
                    picked_items.append({
                        "id": it["id"],
                        "count": 1,
                        "cat": it["cat"],
                        "reason": f"周末投资({tag_s})",
                    })
                    _dfs_inv(
                        idx + 1,
                        rem_g - it["price"],
                        next_tram,
                        acc_ev + item_ev,
                        spent_g + it["price"],
                        acc_w + w_add,
                        picked,
                        picked_items,
                    )
                    picked.pop()
                    picked_items.pop()

        _dfs_inv(0, avail_gold, base_tram, 0.0, 0, 0, [], [])
        return best_res

    def plan_shop_potions(
        cur_ps: int,
        avail_gold: int,
        extra_w_gain: int = 0,
        cap_override: Optional[int] = None,
        post_ps_delta: int = 0,
    ):
        """
        在给定当前体力 cur_ps 与可用预算 avail_gold 下，使用单套凹形势函数 V_ps 规划不浪费的体力药：
        - 稳定药水：直接转移 ps -> min(cap, ps + gain)；
        - 50% 赌狗药 (is_gamble=True: 1161/1162/1163)：严格按两点真实分布
          0.5 * V_ps(min(cap, p + max_ps)) + 0.5 * V_ps(p) 计算真实期望增量，消除线性代入 Jensen 偏差；
        - 若指定 post_ps_delta（如第 2~6 周周日先买药再重打工 post_ps_delta=-25）：
          先在商店内喝药并受上限 cap 截断，再统一叠加 post_ps_delta 结算终态势能，
          返回 ev = E[V_ps(clamp(P_after_pot + post_ps_delta))] - V_ps(clamp(start_p + post_ps_delta)) + stat_ev_acc，
          与重打工本身势能差 V_ps(clamp(start_p + post_ps_delta)) - V_ps(start_p) 严格 Telescoping 守恒。
        """
        cap = max(ps_cap, int(cap_override or ps_cap))
        start_p = max(0, min(cap, int(cur_ps)))
        post_d = int(post_ps_delta or 0)

        def _shift_dist(dist: dict[int, float]) -> dict[int, float]:
            if post_d == 0:
                return dist
            shifted: dict[int, float] = {}
            for p_k, pr in dist.items():
                p_fin = max(0, min(cap, p_k + post_d))
                shifted[p_fin] = shifted.get(p_fin, 0.0) + pr
            return shifted

        start_fin_p = max(0, min(cap, start_p + post_d))
        if next_week_trains == 0 or avail_gold <= 0 or not stamina_items:
            return {
                "str": "",
                "ps_gain": 0,
                "final_ps": start_fin_p,
                "cost": 0,
                "ev": 0.0,
                "ps_dist": {start_p: 1.0},
                "items": [],
            }

        ctx = get_upcoming_schedule_context(state, extra_whistle_gain=extra_w_gain) if extra_w_gain > 0 else sched_ctx
        target_p = min(cap, int(ctx["target_pot_ps"]))
        floor_p = min(cap, int(ctx["safe_ps_floor"]))
        ps_dist: dict[int, float] = {start_p: 1.0}
        cur_v = _v_ps_dist(_shift_dist(ps_dist), extra_w_gain=extra_w_gain, cap_override=cap)
        base_v = cur_v

        picked = []
        picked_items = []
        cost_g = 0
        stat_ev_acc = 0.0
        for st_it in stamina_items:
            take_n = 0
            is_gamb = bool(st_it.get("is_gamble", False))
            step_max_p = int(st_it.get("max_ps", st_it["ps"]))
            step_exp_p = int(st_it["ps"])
            step_stat_ev = float(st_it.get("stat_ev", 0.0) or 0.0)
            for _ in range(st_it["num"]):
                mean_p = sum(p_k * pr for p_k, pr in ps_dist.items())
                eff_mean_p = (
                    sum(max(0, min(cap, p_k + post_d)) * pr for p_k, pr in ps_dist.items())
                    if post_d != 0
                    else mean_p
                )
                if mean_p >= cap or eff_mean_p >= target_p or (cost_g + st_it["price"] > avail_gold):
                    break
                if eff_mean_p >= floor_p and (eff_mean_p + step_exp_p - target_p) > 25:
                    break
                next_dist: dict[int, float] = {}
                if is_gamb:
                    for p_k, pr in ps_dist.items():
                        p_win = min(cap, p_k + step_max_p)
                        next_dist[p_win] = next_dist.get(p_win, 0.0) + 0.5 * pr
                        next_dist[p_k] = next_dist.get(p_k, 0.0) + 0.5 * pr
                else:
                    for p_k, pr in ps_dist.items():
                        p_nxt = min(cap, p_k + step_exp_p)
                        next_dist[p_nxt] = next_dist.get(p_nxt, 0.0) + pr
                next_v = _v_ps_dist(_shift_dist(next_dist), extra_w_gain=extra_w_gain, cap_override=cap)
                # 真实边际收益 = 终态精力势函数增量 + 药水附带属性净 EV（苦味饮料扣属性 / 酸奶加属性）
                marg_v = (next_v - cur_v) + step_stat_ev
                # 仅当真实两点期望收益高于金币机会成本门槛时才买入（防止高体溢出或赌狗药/扣属性药亏本强买）
                min_worth = st_it["price"] * max(0.32, gold_keep_unit_ev)
                if marg_v < min_worth:
                    break
                ps_dist = next_dist
                cur_v = next_v
                stat_ev_acc += step_stat_ev
                take_n += 1
                cost_g += st_it["price"]
            if take_n > 0:
                cnt_s = f"×{take_n}" if take_n > 1 else ""
                if is_gamb:
                    picked.append(f"{st_it['name']}{cnt_s}(🎲赌+{step_max_p*take_n}/0·均+{step_exp_p*take_n}体)")
                else:
                    picked.append(f"{st_it['name']}{cnt_s}(+{step_exp_p*take_n}体)")
                picked_items.append({
                    "id": st_it["id"],
                    "count": take_n,
                    "cat": "stamina",
                    "reason": f"周末回体({st_it['name']}{cnt_s})",
                })
        exp_end_p = sum(p_k * pr for p_k, pr in ps_dist.items())
        exp_fin_p = sum(p_k * pr for p_k, pr in _shift_dist(ps_dist).items())
        eff_gain = max(0, int(round(exp_end_p - start_p)))
        return {
            "str": "+".join(picked),
            "ps_gain": eff_gain,
            "final_ps": int(round(exp_fin_p)),
            "cost": cost_g,
            "ev": round(max(0.0, (cur_v - base_v) + stat_ev_acc), 1),
            "ps_dist": ps_dist,
            "items": picked_items,
        }

    return {
        "keep_gold_ev": keep_gold_ev,
        "v_ps_delta": v_ps_delta,
        "w_mates": w_mates,
        "sels": sels,
        "gashapons": gashapons,
        "minigames": minigames,
        "free_items": free_items,
        "stamina_items": stamina_items,
        "value_items": value_items,
        "rem_trains_now": rem_trains_now,
        "plan_final_shop_stats": plan_final_shop_stats,
        "plan_shop_investments": plan_shop_investments,
        "plan_shop_potions": plan_shop_potions,
    }


def _build_weekend_action_candidates(state: dict, strategy: dict, ctx: dict, shop_ctx: dict) -> dict:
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

    # 2. 评估今日 6号建筑·扭蛋机 (#1~#3) 的精确动态 EV（按扣除金币机会成本后的净收益 net_ev 优选）
    # 单卡净 EV 的金币机会成本：与路线总分共用 keep_gold_ev 分段曲线的边际差（不再用固定 0.38/0.28 单价，避免与路线总分口径打架）
    def gold_opp_cost(price: int) -> float:
        if is_final_single_weekend or price <= 0:
            return 0.0
        g_now = max(float(gold), float(price))
        return round(keep_gold_ev(g_now) - keep_gold_ev(g_now - price), 1)

    ps_unit_now = get_stamina_unit_ev(state, ps_override=ps)
    scored_gashapon = []
    for g in gashapons:
        cid = g["cfg_id"]
        price = g["price"]
        total_mates = g["mates"]
        g_ev, short_tag, g_ps = calc_gashapon_dynamic_ev(cid, price, total_mates, state, strategy=strategy)
        g_cap_after = (ps_cap + 10) if cid == 107 else ps_cap
        # 若扭蛋带回体效果，用单套 V_ps 势函数增量统一口径（#107 按 ps_cap + 10 算回满！）
        if g_ps > 0:
            raw_mult = 1.0 if cid == 107 else 0.90
            raw_ps_ev = min(g_ps, max(0, g_cap_after - ps)) * (ps_unit_now * raw_mult)
            adj_ps_ev = v_ps_delta(ps, min(g_cap_after, ps + g_ps), cap_override=g_cap_after)
            g_ev = round(max(10.0, g_ev - raw_ps_ev + adj_ps_ev), 1)
        elif next_week_trains == 0 and cid in (97, 98, 99, 100, 28, 29, 30, 31, 32, 33, 58, 59, 60, 95, 96, 10151):
            # 毕业前最后周末(R48)：5天后生效的延迟满足(97/98)、金币蛋与后续训练乘区类扭蛋仅剩当场队友加点价值
            g_ev = round(6.0 + total_mates * 11.0, 1)
        # 流派感知微调：#82 笔记彩蛋与 0~20 金特惠神蛋在任何流派都保持 100% 必选，仅常规付费扭蛋按流派加权
        if arch_gasha_mult != 1.0 and cid != 82 and price > 20 and next_week_trains > 0:
            g_ev = round(g_ev * arch_gasha_mult, 1)
        net_g_ev = round(g_ev - gold_opp_cost(price), 1)
        mate_s = f"·👥{total_mates}" if total_mates > 0 else ""
        scored_gashapon.append({
            "idx": g["idx"],
            "cfg_id": cid,
            "price": price,
            "score": g_ev,
            "ev": g_ev,
            "net_ev": net_g_ev,
            "ps_gain": g_ps,
            "ps_cap_after": g_cap_after,
            "mates": total_mates,
            "short_tag": short_tag,
            "short": f"【{short_tag}】{mate_s}({price}金 EV:{g_ev:.0f}·净{net_g_ev:.0f})",
            "desc": f"【{short_tag}{mate_s}】({price}金)",
        })
    scored_gashapon.sort(key=lambda x: (x["net_ev"], x["ev"]), reverse=True)
    afford_gashas = [x for x in scored_gashapon if gold >= x["price"]]
    best_gasha = afford_gashas[0] if afford_gashas else (scored_gashapon[0] if scored_gashapon else None)
    gasha_cost = best_gasha["price"] if best_gasha else 60
    gasha_today_str = f"🎰扭蛋{best_gasha['desc']}" if best_gasha else "🎰扭蛋机"
    best_gasha_w_gain = 35 if (best_gasha and best_gasha["cfg_id"] in (100, 99)) else 0

    # 3. 评估今日 3号建筑·街机小游戏 (#1~#3) 的精确动态 EV（按净收益 net_ev 排序，确保 60金+1队友 优于 80金无队友）
    # ⚠️ 实机 UI 排布（2026-11-17 [35(40金), 21(50金), 34(30金)] → [34, 35, 21]；
    #    2026-12-02 实机截图对照日志 games_list=[12(防守·困难 100金), 3(投射·困难 100金), 31(体能·简单 60金)] → [31, 3, 12]）：
    #    服务端下发的 games_list 顺序随机，客户端 mini_game_choose_view 画面从左到右按难度/价格升序（简单→普通→困难→特级），
    #    同价同难度平手时与技能三选一同源，按 game_cfg_id 升序排布（不可按服务端原始 idx 排）。
    mg_ui_order = sorted(
        minigames,
        key=lambda m: (
            int(m.get("price", 0)),
            int(MINIGAME_CFG_CATALOG.get(int(m["game_id"]), {}).get("base_gain", 0)),
            int(m["game_id"]),
            int(m.get("idx", 0)),
        ),
    )
    mg_idx_to_ui_slot = {int(m["idx"]): slot_i for slot_i, m in enumerate(mg_ui_order, 1)}
    scored_minigame = []
    for mg in minigames:
        gid = mg["game_id"]
        price = mg["price"]
        total_mates = mg["mates"]
        ui_slot = mg_idx_to_ui_slot.get(int(mg["idx"]), int(mg["idx"]))
        mg_ev, mg_name, disc_tag = calc_minigame_dynamic_ev(gid, price, total_mates, state, strategy)
        if arch_mg_mult != 1.0 and next_week_trains > 0:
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
    gasha_disc_active = (sels.get(17, {}).get("status", 1) == 2)
    mg_disc_active = (sels.get(6, {}).get("status", 1) == 2)
    mg_spec_active = (sels.get(6, {}).get("status", 1) == 3)
    out_spec_active = (sels.get(13, {}).get("status", 1) == 3)

    gasha_disc_tag = "🏷️5折" if (gasha_disc_active and any(g["price"] in (30, 40, 50) for g in gashapons)) else "🏷️特价"
    mg_disc_tag = "🏷️5折" if (mg_disc_active and any(m["price"] in (30, 40, 50) for m in minigames)) else "🏷️特价"

    if gasha_disc_active and best_gasha:
        gasha_today_str = f"🎰扭蛋{gasha_disc_tag}{best_gasha['desc']}"
    mg_cost = best_mg["price"] if best_mg else 60
    mg_prefix = "🎮街机🔥特级" if mg_spec_active else (f"🎮街机{mg_disc_tag}" if mg_disc_active else "🎮街机")
    mg_today_str = f"{mg_prefix}{best_mg['desc']}" if best_mg else "🎮街机"

    # 4. 评估 8号打工 与 1号休息/散心 的精确 EV（含急招2倍、散心特活及单周末生效一次的状态转移）
    work_light = sels.get(19) or sels.get(3) or {
        "sel_id": 19, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80, "status": 1
    }
    work_heavy = sels.get(20) or sels.get(5) or {
        "sel_id": 20, "ps_cost": -25, "base_gold": 110, "tips_gold": 30, "total_gold": 140, "status": 1
    }
    wl_urgent = (work_light.get("status", 1) == 4)
    wh_urgent = (work_heavy.get("status", 1) == 4)
    wl_mates = w_mates.get(19, 0) + w_mates.get(3, 0)
    wh_mates = w_mates.get(20, 0) + w_mates.get(5, 0)
    out_mates = w_mates.get(13, 0) + w_mates.get(1, 0)
    rest_mates = w_mates.get(14, 0) + w_mates.get(2, 0)

    wl_base = int(work_light.get("base_gold", 0) or max(60, work_light.get("total_gold", 80) - 20))
    wh_base = int(work_heavy.get("base_gold", 0) or max(110, work_heavy.get("total_gold", 140) - 30))
    wl_tips = int(work_light.get("tips_gold", 20) or 20)
    wh_tips = int(work_heavy.get("tips_gold", 30) or 30)

    # 当日保底到手金币 = 面板基础工资(急招已翻倍) + 驻留队友每人固定 +10 金；随机小费与急招暴富期权计入直接 EV
    # 注意：打工驻留队友的 +10 金已计入 wl_today_gold/wh_today_gold，额外仅触发队友自身默契提升(sub_type=29, 约+4.0 EV/人)
    mate_10_pairs = [
        calc_stat_gain_ev(k, 10, props, prop_max, strategy, round_num, True, rem_trains_now)
        for k in range(101, 107)
    ]
    mate_10_ev_stat = sum(p[0] for p in mate_10_pairs) / 6.0
    mate_10_real = sum(p[1] for p in mate_10_pairs) / 6.0
    mate_stat_10_ev = round(mate_10_ev_stat + 1.0, 1)
    wl_today_gold = wl_base + wl_mates * 10
    wh_today_gold = wh_base + wh_mates * 10
    wl_tip_ev = round(wl_tips * 0.6 * gold_keep_unit_ev + (8.0 if (wl_urgent and next_week_trains > 0) else 0.0), 1)
    wh_tip_ev = round(wh_tips * 0.6 * gold_keep_unit_ev + (12.0 if (wh_urgent and next_week_trains > 0) else 0.0), 1)

    work_arch_add = arch_work_bonus if next_week_trains > 0 else 0.0
    wl_ev_direct = round(wl_mates * 4.0 + (0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev + work_arch_add, 1)

    def _calc_wh_dir_ev(mates_cnt: int, is_urg: bool, extra_w_gain: int = 0, start_ps: int = ps, cap_override: Optional[int] = None) -> float:
        ps_ev_d = 0.0 if next_week_trains == 0 else v_ps_delta(start_ps, max(0, start_ps - 25), extra_w_gain=extra_w_gain, cap_override=cap_override)
        t_ev = round(wh_tips * 0.6 * gold_keep_unit_ev + (12.0 if (is_urg and next_week_trains > 0) else 0.0), 1)
        return round(mates_cnt * 4.0 + (0.0 if next_week_trains == 0 else 4.5) + t_ev + work_arch_add + ps_ev_d, 1)

    wh_ev_direct = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=0, start_ps=ps)

    wl_short = f"💼{'🔥急招' if wl_urgent else ''}轻打工(+{wl_today_gold}金" + (f"·👥{wl_mates})" if wl_mates else ")")
    wh_short = f"🔨{'🔥急招' if wh_urgent else ''}重打工(-25体+{wh_today_gold}金" + (f"·👥{wh_mates})" if wh_mates else ")")

    # 周六未打工时，急招状态保留到周日；周六已打工时，周日急招已消耗恢复 1 倍基础工资（且不再享有急招暴富期权）
    sun_wl_keep_gold = wl_base
    sun_wh_keep_gold = wh_base
    sun_wl_keep_short = f"💼{'🔥急招' if wl_urgent else ''}轻打工(+{sun_wl_keep_gold}金)"
    sun_wh_keep_short = f"🔨{'🔥急招' if wh_urgent else ''}重打工(-25体+{sun_wh_keep_gold}金)"
    sun_wl_keep_ev = round((0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev + work_arch_add, 1)
    wl_tip_ev_no_urg = round(wl_tips * 0.6 * gold_keep_unit_ev, 1)
    sun_wl_after_work_ev = round((0.0 if next_week_trains == 0 else 4.5) + wl_tip_ev_no_urg + work_arch_add, 1)
    sun_wl_after_work_gold = (wl_base // 2) if wl_urgent else wl_base
    # 实机 3 局全量日志实锤：第 1 周商店 (store_id=8) 贯穿 R01~R09（跨过第 1 周周末，至 R10 周三集训才首刷）；
    # 第 2~6 周商店 (store_id=9..13) 才在下周一 (R15/22/29/36/43) 刷新！
    # 因此第 1 周周日打工拿到钱后，下周一 (R08 比赛前/后) 仍可原价买光本周商店里的全器材熟练度与药水！
    store_persists_after_sun = (week_no == 1 and not is_final_single_weekend)

    rest_est_gain = 70 + rest_mates * 20
    rest_short = f"🧺外出野餐(+{rest_est_gain}体" + (f"·👥{rest_mates})" if rest_mates else ")")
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

    def _build_sunday_pivot_ctx(
        sun_morning_gold: int,
        base_w_gain: int = 0,
        sun_work_gold: Optional[int] = None,
        gasha_disc: bool = False,
        work_consumed: bool = False,
        ps_sun_start: Optional[int] = None,
        cap_after_sat: Optional[int] = None,
        inv_already_bought: bool = False,
    ) -> dict:
        """
        构造周日明牌期权上下文：
        因为商店货架在周六➔周日不刷新（第 1 周甚至跨至 R09 不刷新），若周日早上持有 sun_morning_gold：
        - 若周日刷出极品彩蛋/金蛋，则直接抽蛋（若有余钱再顺手买商店高优道具）；
        - 若周日扭蛋池平庸，则可在周日早上用 sun_morning_gold 先买商店高优道具 (如全器材熟练+15)，再点周日 8号轻度打工 托底；
        - 若周六未打工且有重度打工急招 (wh_urgent)，周日烂池同样可转急招重打工托底；
        - 若周六已打工 (work_consumed=True)，周日托底轻打工恢复 1 倍基础工资且不再享有急招暴富期权；
        - 若上层路线已先买完商店投资 (inv_already_bought=True)，严禁在托底期权里重复计入同一批商店道具！
        """
        if sun_work_gold is None:
            sun_work_gold = sun_wl_after_work_gold if work_consumed else sun_wl_keep_gold
        empty_inv = {"str": "", "cost": 0, "ev": 0.0, "net_ev": 0.0, "w_gain": 0, "items": []}
        inv_p = empty_inv if inv_already_bought else plan_shop_investments(sun_morning_gold)
        after_map = {}
        if not inv_already_bought:
            tier_costs = (30, 40, 50, 60) if gasha_disc else (60, 80, 100, 120)
            for c_tier in tier_costs:
                if sun_morning_gold >= c_tier:
                    rem_after_g = sun_morning_gold - c_tier
                    inv_rem = plan_shop_investments(rem_after_g)
                    if inv_rem["cost"] > 0:
                        after_map[rem_after_g] = inv_rem
        sun_wl_base = (sun_wl_after_work_ev if work_consumed else sun_wl_keep_ev) if next_week_trains > 0 else 0.0
        if inv_p["cost"] <= 0:
            rem_no_inv = sun_morning_gold + sun_work_gold
            sunday_ev = round(sun_wl_base + keep_gold_ev(rem_no_inv), 1)
        else:
            rem_end = sun_morning_gold - inv_p["cost"] + sun_work_gold
            sunday_ev = round(inv_p["ev"] + sun_wl_base + keep_gold_ev(rem_end), 1)

        # 第 1 周商店 (store_id=8) 跨周日不刷新：周日打完轻打工拿到钱后，下周一仍可买走当周高优商店道具
        if store_persists_after_sun and not inv_already_bought:
            inv_post_l = plan_shop_investments(sun_morning_gold + sun_work_gold)
            if inv_post_l["cost"] > 0:
                ev_post_l = round(inv_post_l["ev"] + sun_wl_base + keep_gold_ev(sun_morning_gold + sun_work_gold - inv_post_l["cost"]), 1)
                if ev_post_l > sunday_ev:
                    sunday_ev = ev_post_l

        # 若周六未打工且保留了急招重打工 (wh_urgent)，周日烂池可直接转急招重打工托底！
        ps_sun_eff = ps if ps_sun_start is None else int(ps_sun_start)
        cap_eff = max(ps_cap, int(cap_after_sat or ps_cap))
        if (not work_consumed) and wh_urgent and ps_sun_eff >= 40 and next_week_trains > 0:
            tot_w_pre = base_w_gain + inv_p["w_gain"]
            # 周日重打工后即进下周一刷新商店，必须按「先买药(上限截断) ➔ 再重打工(-25体)」结算终态体力
            pot_h_pre = plan_shop_potions(
                ps_sun_eff,
                sun_morning_gold - inv_p["cost"],
                extra_w_gain=tot_w_pre,
                cap_override=cap_eff,
                post_ps_delta=-25,
            )
            rem_h_pre = sun_morning_gold - inv_p["cost"] - pot_h_pre["cost"] + sun_wh_keep_gold
            wh_dir_pre = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_pre, start_ps=ps_sun_eff, cap_override=cap_eff)
            ev_h_piv = round(inv_p["ev"] + wh_dir_pre + pot_h_pre["ev"] + keep_gold_ev(rem_h_pre), 1)
            # 仅第 1 周商店跨周日不刷新，允许先重打工扣 25 体领工资、下周一再买药
            if store_persists_after_sun and not inv_already_bought:
                bud_post_h = sun_morning_gold + sun_wh_keep_gold
                inv_post_h = plan_shop_investments(bud_post_h)
                tot_w_post = base_w_gain + inv_post_h["w_gain"]
                pot_post_h = plan_shop_potions(ps_sun_eff - 25, bud_post_h - inv_post_h["cost"], extra_w_gain=tot_w_post, cap_override=cap_eff)
                wh_dir_post = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_post, start_ps=ps_sun_eff, cap_override=cap_eff)
                rem_post_h = bud_post_h - inv_post_h["cost"] - pot_post_h["cost"]
                ev_h_post = round(inv_post_h["ev"] + wh_dir_post + pot_post_h["ev"] + keep_gold_ev(rem_post_h), 1)
                if ev_h_post > ev_h_piv:
                    ev_h_piv = ev_h_post
            if ev_h_piv > sunday_ev:
                sunday_ev = ev_h_piv

        return {"sunday_ev": sunday_ev, "inv": inv_p, "after_gasha_shop": after_map}

    return {
        "scored_gashapon": scored_gashapon,
        "best_gasha": best_gasha,
        "gasha_cost": gasha_cost,
        "gasha_today_str": gasha_today_str,
        "best_gasha_w_gain": best_gasha_w_gain,
        "scored_minigame": scored_minigame,
        "best_mg": best_mg,
        "gasha_disc_active": gasha_disc_active,
        "mg_disc_active": mg_disc_active,
        "mg_spec_active": mg_spec_active,
        "out_spec_active": out_spec_active,
        "gasha_disc_tag": gasha_disc_tag,
        "mg_disc_tag": mg_disc_tag,
        "mg_cost": mg_cost,
        "mg_today_str": mg_today_str,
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
        "store_persists_after_sun": store_persists_after_sun,
        "rest_short": rest_short,
        "out_base_stat_ev": out_base_stat_ev,
        "out_short": out_short,
        "sun_out_no_mate_short": sun_out_no_mate_short,
        "rest_check_ps": rest_check_ps,
        "rest_mate_bond_ev": rest_mate_bond_ev,
        "weekend_rest_opp_pen": weekend_rest_opp_pen,
        "_build_sunday_pivot_ctx": _build_sunday_pivot_ctx,
    }


def _solve_weekend_dp_routes(
    state: dict,
    strategy: dict,
    ctx: dict,
    shop_ctx: dict,
    cand_ctx: dict,
) -> dict:
    """阶段 3/4：周六×周日双步动态规划（与周日/末周单步寻优）及推荐购物清单决策。"""
    ps = ctx["ps"]
    ps_cap = ctx["ps_cap"]
    gold = ctx["gold"]
    wk_day = ctx["wk_day"]
    sched_ctx = ctx["sched_ctx"]
    week_no = ctx["week_no"]
    next_week_trains = ctx["next_week_trains"]
    is_final_single_weekend = ctx["is_final_single_weekend"]
    has_weekend_train = ctx["has_weekend_train"]
    scored_sat_trains = ctx["scored_sat_trains"]
    keep_gold_ev = shop_ctx["keep_gold_ev"]
    v_ps_delta = shop_ctx["v_ps_delta"]
    free_items = shop_ctx["free_items"]
    stamina_items = shop_ctx["stamina_items"]
    plan_final_shop_stats = shop_ctx["plan_final_shop_stats"]
    plan_shop_investments = shop_ctx["plan_shop_investments"]
    plan_shop_potions = shop_ctx["plan_shop_potions"]
    scored_gashapon = cand_ctx["scored_gashapon"]
    best_gasha = cand_ctx["best_gasha"]
    gasha_cost = cand_ctx["gasha_cost"]
    gasha_today_str = cand_ctx["gasha_today_str"]
    best_gasha_w_gain = cand_ctx["best_gasha_w_gain"]
    scored_minigame = cand_ctx["scored_minigame"]
    best_mg = cand_ctx["best_mg"]
    gasha_disc_active = cand_ctx["gasha_disc_active"]
    mg_disc_active = cand_ctx["mg_disc_active"]
    mg_spec_active = cand_ctx["mg_spec_active"]
    out_spec_active = cand_ctx["out_spec_active"]
    gasha_disc_tag = cand_ctx["gasha_disc_tag"]
    mg_disc_tag = cand_ctx["mg_disc_tag"]
    mg_cost = cand_ctx["mg_cost"]
    mg_today_str = cand_ctx["mg_today_str"]
    work_light = cand_ctx["work_light"]
    work_heavy = cand_ctx["work_heavy"]
    wl_urgent = cand_ctx["wl_urgent"]
    wh_urgent = cand_ctx["wh_urgent"]
    wl_mates = cand_ctx["wl_mates"]
    wh_mates = cand_ctx["wh_mates"]
    out_mates = cand_ctx["out_mates"]
    rest_mates = cand_ctx["rest_mates"]
    mate_stat_10_ev = cand_ctx["mate_stat_10_ev"]
    wl_today_gold = cand_ctx["wl_today_gold"]
    wh_today_gold = cand_ctx["wh_today_gold"]
    wl_ev_direct = cand_ctx["wl_ev_direct"]
    _calc_wh_dir_ev = cand_ctx["_calc_wh_dir_ev"]
    wh_ev_direct = cand_ctx["wh_ev_direct"]
    wl_short = cand_ctx["wl_short"]
    wh_short = cand_ctx["wh_short"]
    sun_wl_keep_gold = cand_ctx["sun_wl_keep_gold"]
    sun_wh_keep_gold = cand_ctx["sun_wh_keep_gold"]
    sun_wl_keep_short = cand_ctx["sun_wl_keep_short"]
    sun_wh_keep_short = cand_ctx["sun_wh_keep_short"]
    sun_wl_keep_ev = cand_ctx["sun_wl_keep_ev"]
    sun_wl_after_work_gold = cand_ctx["sun_wl_after_work_gold"]
    store_persists_after_sun = cand_ctx["store_persists_after_sun"]
    rest_short = cand_ctx["rest_short"]
    out_base_stat_ev = cand_ctx["out_base_stat_ev"]
    out_short = cand_ctx["out_short"]
    sun_out_no_mate_short = cand_ctx["sun_out_no_mate_short"]
    rest_check_ps = cand_ctx["rest_check_ps"]
    rest_mate_bond_ev = cand_ctx["rest_mate_bond_ev"]
    weekend_rest_opp_pen = cand_ctx["weekend_rest_opp_pen"]
    _build_sunday_pivot_ctx = cand_ctx["_build_sunday_pivot_ctx"]

    # 5. 生成基于统一 EV 的极简决策路线（去掉标题与分步的重复啰嗦，直接单行呈现①周六➔②周日）
    plan_steps = []
    if free_items:
        f_names = "、".join(x["name"] for x in free_items)
        plan_steps.append(f"🎁 先领商店 0 金【{f_names}】")

    if wk_day == 1 and not is_final_single_weekend:
        routes = []
        can_doumeki_sun_train = has_weekend_train and has_doumeki_star2(state)
        note_egg_done_wk = is_note_egg_exhausted(state)
        protect_sun_note_egg = can_doumeki_sun_train and (not note_egg_done_wk) and (week_no <= 5)

        def _append_sunday_train_joint_route(
            route_prefix: str,
            sat_family: str,
            sat_str: str,
            sat_ev: float,
            ps_sun: int,
            gold_sun: int,
            base_w_gain: int = 0,
            cap_after_sat: int = ps_cap,
            gasha_disc_sun: bool = False,
            work_consumed: bool = False,
            mg_kept_sun: bool = False,
            sat_ev_recalc_fn=None,
        ):
            """
            2星百目鬼专属：周六先执行外出动作，保留加训资格进入周日（64种扭蛋池 × 4档周日训练面板 = 256 联合状态精确纯 EV 期望）。
            - 周日加训 0 金消耗，可先买商店高优投资 + 体力药补体（先买药再扣平均 4 体），再执行周日加训；
            - 若周日刷出超高 EV 彩蛋（如 #82 笔记）或因缺体/缺钱必须转打工/野餐，自动择优切换并精确统计少训概率 skip_train_prob。
            """
            if not can_doumeki_sun_train:
                return
            inv_t = plan_shop_investments(gold_sun)
            tot_w_t = base_w_gain + inv_t["w_gain"]
            eff_sat_ev = sat_ev_recalc_fn(tot_w_t) if sat_ev_recalc_fn else sat_ev
            pot_t = plan_shop_potions(
                ps_sun,
                gold_sun - inv_t["cost"],
                extra_w_gain=tot_w_t,
                cap_override=cap_after_sat,
                post_ps_delta=-4,
            )
            ps_pre_train = min(cap_after_sat, ps_sun + pot_t["ps_gain"])
            blind_tr = estimate_sunday_blind_train_dist(
                state,
                week_no,
                ps_sun_before_train=ps_pre_train,
                sat_scored_trains=scored_sat_trains,
            )
            avg_d = int(blind_tr["avg_ps_delta"])
            train_ps_ev = v_ps_delta(
                ps_sun,
                max(0, min(cap_after_sat, ps_sun + avg_d)),
                extra_w_gain=tot_w_t,
                cap_override=cap_after_sat,
            )
            rem_g_t = gold_sun - inv_t["cost"] - pot_t["cost"]
            train_shop_and_keep = train_ps_ev + inv_t["ev"] + pot_t["ev"] + keep_gold_ev(rem_g_t)
            sun_train_tiers = [
                (p_k, raw_ev_k + train_shop_and_keep)
                for p_k, raw_ev_k in blind_tr["dist"]
            ]

            # 周日非加训托底：打工/急招 + 商店投资、野餐/划船、保留的街机特活
            sun_work_g = sun_wl_after_work_gold if work_consumed else sun_wl_keep_gold
            piv_ctx = _build_sunday_pivot_ctx(
                gold_sun,
                base_w_gain,
                sun_work_gold=sun_work_g,
                gasha_disc=gasha_disc_sun,
                work_consumed=work_consumed,
                ps_sun_start=ps_sun,
                cap_after_sat=cap_after_sat,
            )
            non_train_pivot = float(piv_ctx["sunday_ev"])
            if (ps_sun < rest_check_ps or out_spec_active) and next_week_trains > 0:
                rest_gain_p = min(70, max(0, cap_after_sat - ps_sun))
                rest_ev_p = v_ps_delta(
                    ps_sun, min(cap_after_sat, ps_sun + rest_gain_p), extra_w_gain=tot_w_t, cap_override=cap_after_sat
                ) - weekend_rest_opp_pen
                out_gain_p = min(30, max(0, cap_after_sat - ps_sun))
                out_ev_p = v_ps_delta(
                    ps_sun, min(cap_after_sat, ps_sun + out_gain_p), extra_w_gain=tot_w_t, cap_override=cap_after_sat
                ) + out_base_stat_ev
                best_park_p = out_ev_p if (out_spec_active and out_ev_p >= rest_ev_p) else rest_ev_p
                park_tot = inv_t["ev"] + best_park_p + keep_gold_ev(gold_sun - inv_t["cost"])
                if park_tot > non_train_pivot:
                    non_train_pivot = park_tot
            if mg_kept_sun and ((best_mg and mg_spec_active) or mg_disc_active):
                sun_mg_cost_p = mg_cost if (best_mg and mg_spec_active) else 45
                if gold_sun >= sun_mg_cost_p:
                    sun_mg_ev_p = (
                        best_mg["ev"]
                        if (best_mg and mg_spec_active)
                        else estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                    )
                    rem_after_mg_p = gold_sun - sun_mg_cost_p
                    inv_mg_p = plan_shop_investments(rem_after_mg_p)
                    w_mg_p = base_w_gain + inv_mg_p["w_gain"]
                    pot_mg_p = plan_shop_potions(
                        ps_sun, rem_after_mg_p - inv_mg_p["cost"], extra_w_gain=w_mg_p, cap_override=cap_after_sat
                    )
                    mg_tot = (
                        sun_mg_ev_p
                        + inv_mg_p["ev"]
                        + pot_mg_p["ev"]
                        + keep_gold_ev(rem_after_mg_p - inv_mg_p["cost"] - pot_mg_p["cost"])
                    )
                    if mg_tot > non_train_pivot:
                        non_train_pivot = mg_tot

            # 周日 64 种扭蛋池展开（与 calc_sunday_blind_gasha_ev 完全同源的权重与档位定价）
            w_g = state.get("gasha_weights") or {1: 35, 2: 30, 3: 25, 4: 9}
            tot_wg = max(1, sum(w_g.values()))
            probs_g = {k: w_g.get(k, 0) / tot_wg for k in (1, 2, 3, 4)}
            rem_turns_g = get_remaining_trains(state)
            note_stat_g = state.get("note_stat_sum", 0)
            note_cap_g = state.get("note_cap_sum", 0)
            note_ev_g = (
                max(195.0, note_stat_g * 1.15 + note_cap_g * 0.22)
                if (note_stat_g > 0 or note_cap_g > 0)
                else 215.0
            )
            hr_t4 = 22.0 if rem_turns_g >= 14 else (14.0 if rem_turns_g >= 10 else (8.0 if rem_turns_g >= 4 else 0.0))
            hr_t3 = 12.0 if rem_turns_g >= 14 else (8.0 if rem_turns_g >= 10 else (3.0 if rem_turns_g >= 4 else 0.0))
            hr_t2 = 6.0 if rem_turns_g >= 14 else (3.0 if rem_turns_g >= 10 else 0.0)
            arch_g_m = float(detect_lineup_archetype(state).get("gasha_ev_mult", 1.0))
            if note_egg_done_wk:
                t4_ev_g = round((0.90 * 112.0 + 0.10 * 12.0 + 5.6 + hr_t4 * 0.7) * arch_g_m, 1)
            else:
                t4_ev_g = round(0.16 * note_ev_g + (0.74 * 112.0 + 0.10 * 12.0 + 5.6 + hr_t4) * arch_g_m, 1)
            c1, c2, c3, c4 = (30, 40, 50, 60) if gasha_disc_sun else (60, 80, 100, 120)
            t_specs = {
                1: (c1, round(40.0 * arch_g_m, 1)),
                2: (c2, round((62.0 + hr_t2) * arch_g_m, 1)),
                3: (c3, round((90.0 + hr_t3) * arch_g_m, 1)),
                4: (c4, t4_ev_g),
            }
            # 预先按档位缓存周日抽该档扭蛋后的商店投资+买药+留存金币总 EV（与周日加训分支同源对称）
            tier_tot_cache = {}
            for tk, (tc, tev) in t_specs.items():
                if gold_sun >= tc:
                    rem_after_c = gold_sun - tc
                    inv_g = plan_shop_investments(rem_after_c)
                    tot_w_g = base_w_gain + inv_g["w_gain"]
                    pot_g = plan_shop_potions(
                        ps_sun,
                        rem_after_c - inv_g["cost"],
                        extra_w_gain=tot_w_g,
                        cap_override=cap_after_sat,
                    )
                    tier_tot_cache[tk] = (
                        tev
                        + inv_g["ev"]
                        + pot_g["ev"]
                        + keep_gold_ev(rem_after_c - inv_g["cost"] - pot_g["cost"])
                    )
                else:
                    tier_tot_cache[tk] = -1e9

            exp_sun_tot = 0.0
            skip_train_prob = 0.0
            for t1 in (1, 2, 3, 4):
                p1 = probs_g[t1]
                if p1 <= 0:
                    continue
                v1 = tier_tot_cache[t1]
                for t2 in (1, 2, 3, 4):
                    p2 = probs_g[t2]
                    if p2 <= 0:
                        continue
                    v12 = v1 if v1 >= tier_tot_cache[t2] else tier_tot_cache[t2]
                    p12 = p1 * p2
                    for t3 in (1, 2, 3, 4):
                        p3 = probs_g[t3]
                        if p3 <= 0:
                            continue
                        p_comb = p12 * p3
                        best_g = v12 if v12 >= tier_tot_cache[t3] else tier_tot_cache[t3]
                        best_non_tr = best_g if best_g >= non_train_pivot else non_train_pivot
                        for p_tr, tr_tot in sun_train_tiers:
                            p_joint = p_comb * p_tr
                            if tr_tot >= best_non_tr:
                                exp_sun_tot += p_joint * tr_tot
                            else:
                                exp_sun_tot += p_joint * best_non_tr
                                skip_train_prob += p_joint

            # 2星百目鬼灵活加训护金：本局尚未出现 #82 彩蛋笔记且 W1~W5 时，避免周六花钱打穿周日 120 金(特价60金)彩蛋笔记底仓；
            # 若周六通过打工把资金从 <120 补足到 >=120，则给予温和的彩蛋解锁激励。
            note_egg_guard_adj = 0.0
            note_egg_guard_tag = ""
            if protect_sun_note_egg:
                sun_egg_floor = c4
                if gold >= sun_egg_floor > gold_sun:
                    note_egg_guard_adj = -55.0
                    note_egg_guard_tag = f"·⚠️破{sun_egg_floor}金笔记线"
                elif gold < sun_egg_floor <= gold_sun:
                    note_egg_guard_adj = 18.0
                    note_egg_guard_tag = f"·凑足{sun_egg_floor}金等笔记"

            tot_ev_j = round(eff_sat_ev + exp_sun_tot + note_egg_guard_adj, 1)
            skip_pct = int(round(skip_train_prob * 100.0))
            shop_j_parts = [x for x in (inv_t["str"], pot_t["str"]) if x]
            shop_j_pre = f"🛒{'+'.join(shop_j_parts)} + " if shop_j_parts else ""
            risk_tag = f"·少训险{skip_pct}%" if skip_pct >= 5 else ""
            routes.append({
                "key": f"{route_prefix}_sun_train",
                "sat_family": sat_family,
                "total_ev": tot_ev_j,
                "compact": f"①周六 {sat_str} ➔ ②周日 {shop_j_pre}🏋️留待周日加训(看池机动{risk_tag}{note_egg_guard_tag})",
                "skip_train_prob": round(skip_train_prob, 3),
                "_note_egg_guarded": True,
            })

        def _append_sunday_work_routes(
            sat_key_prefix: str,
            sat_family: str,
            sat_str: str,
            sat_ev: float,
            ps_sun_start: int,
            gold_sun_start: int,
            base_w_gain: int = 0,
            cap_after_sat: Optional[int] = None,
        ):
            """当周六未执行打工时，周日仍保留轻度打工及（若有急招双倍）重度打工选项；第 1 周商店跨周日不刷新，打完打工进下周一仍可买本周货架。"""
            cap_eff = max(ps_cap, int(cap_after_sat or ps_cap))
            inv_sw = plan_shop_investments(gold_sun_start)
            tot_w_sw = base_w_gain + inv_sw["w_gain"]
            gold_for_pot_sw = gold_sun_start - inv_sw["cost"]

            # 选项 1：周日轻度打工（若周六有轻打工急招，周日仍在）
            pot_sw_l = plan_shop_potions(ps_sun_start, gold_for_pot_sw, extra_w_gain=tot_w_sw, cap_override=cap_eff)
            rem_gold_l = gold_for_pot_sw - pot_sw_l["cost"] + sun_wl_keep_gold
            ev_sw_l = round(
                sat_ev + inv_sw["ev"] + sun_wl_keep_ev + pot_sw_l["ev"] + keep_gold_ev(rem_gold_l),
                1,
            )
            shop_l_parts = [x for x in (inv_sw["str"], pot_sw_l["str"]) if x]
            shop_s_l = f"🛒{'+'.join(shop_l_parts)} + " if shop_l_parts else ""
            compact_sw_l = f"①周六 {sat_str} ➔ ②周日 {shop_s_l}{sun_wl_keep_short}"
            if store_persists_after_sun:
                bud_post_l = gold_sun_start + sun_wl_keep_gold
                inv_post_l = plan_shop_investments(bud_post_l)
                tot_w_post_l = base_w_gain + inv_post_l["w_gain"]
                pot_post_l = plan_shop_potions(ps_sun_start, bud_post_l - inv_post_l["cost"], extra_w_gain=tot_w_post_l, cap_override=cap_eff)
                rem_post_l = bud_post_l - inv_post_l["cost"] - pot_post_l["cost"]
                ev_post_l = round(
                    sat_ev + inv_post_l["ev"] + sun_wl_keep_ev + pot_post_l["ev"] + keep_gold_ev(rem_post_l),
                    1,
                )
                if ev_post_l > ev_sw_l + 0.1:
                    ev_sw_l = ev_post_l
                    post_l_parts = [x for x in (inv_post_l["str"], pot_post_l["str"]) if x]
                    post_s_l = f" + 下周一🛒{'+'.join(post_l_parts)}" if post_l_parts else ""
                    compact_sw_l = f"①周六 {sat_str} ➔ ②周日 {sun_wl_keep_short}{post_s_l}"
            routes.append({
                "key": f"{sat_key_prefix}_sun_work_light",
                "sat_family": sat_family,
                "total_ev": ev_sw_l,
                "compact": compact_sw_l,
            })

            # 选项 2：若重度打工处于急招 2 倍状态（周六未打工则周日仍在），评估周日急招重打工（含体力略低时先喝药再急招）
            if wh_urgent:
                can_direct_wh = ps_sun_start >= 40
                pot_pre_wh = None
                if not can_direct_wh and ps_sun_start >= 20 and gold_sun_start > 0:
                    pot_try = plan_shop_potions(ps_sun_start, gold_sun_start, extra_w_gain=base_w_gain, cap_override=cap_eff)
                    if ps_sun_start + pot_try["ps_gain"] >= 40:
                        pot_pre_wh = pot_try
                if can_direct_wh or pot_pre_wh is not None:
                    best_ev_h = -1e9
                    best_compact_h = ""
                    if can_direct_wh:
                        ps_after_sun_wh = ps_sun_start - 25
                        # 周日先买药(上限截断) ➔ 再重打工(-25体)；只有第 1 周商店跨周一不刷新才支持先重打工再买药
                        pot_sw_h = plan_shop_potions(
                            ps_sun_start,
                            gold_for_pot_sw,
                            extra_w_gain=tot_w_sw,
                            cap_override=cap_eff,
                            post_ps_delta=-25,
                        )
                        rem_gold_h = gold_for_pot_sw - pot_sw_h["cost"] + sun_wh_keep_gold
                        sun_wh_dir_ev = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_sw, start_ps=ps_sun_start, cap_override=cap_eff)
                        best_ev_h = round(
                            sat_ev + inv_sw["ev"] + sun_wh_dir_ev + pot_sw_h["ev"] + keep_gold_ev(rem_gold_h),
                            1,
                        )
                        shop_h_parts = [x for x in (inv_sw["str"], pot_sw_h["str"]) if x]
                        shop_s_h = f"🛒{'+'.join(shop_h_parts)} + " if shop_h_parts else ""
                        best_compact_h = f"①周六 {sat_str} ➔ ②周日 {shop_s_h}{sun_wh_keep_short}"
                        if store_persists_after_sun:
                            bud_post_h = gold_sun_start + sun_wh_keep_gold
                            inv_post_h = plan_shop_investments(bud_post_h)
                            tot_w_post_h = base_w_gain + inv_post_h["w_gain"]
                            pot_post_h = plan_shop_potions(ps_after_sun_wh, bud_post_h - inv_post_h["cost"], extra_w_gain=tot_w_post_h, cap_override=cap_eff)
                            rem_post_h = bud_post_h - inv_post_h["cost"] - pot_post_h["cost"]
                            sun_wh_dir_post = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_post_h, start_ps=ps_sun_start, cap_override=cap_eff)
                            ev_post_h = round(
                                sat_ev + inv_post_h["ev"] + sun_wh_dir_post + pot_post_h["ev"] + keep_gold_ev(rem_post_h),
                                1,
                            )
                            if ev_post_h > best_ev_h + 0.1:
                                best_ev_h = ev_post_h
                                post_h_parts = [x for x in (inv_post_h["str"], pot_post_h["str"]) if x]
                                post_s_h = f" + 下周一🛒{'+'.join(post_h_parts)}" if post_h_parts else ""
                                best_compact_h = f"①周六 {sat_str} ➔ ②周日 {sun_wh_keep_short}{post_s_h}"
                    if pot_pre_wh is not None:
                        ps_boosted = min(cap_eff, ps_sun_start + pot_pre_wh["ps_gain"])
                        gold_after_pot = gold_sun_start - pot_pre_wh["cost"]
                        inv_after_pot = plan_shop_investments(gold_after_pot + sun_wh_keep_gold if store_persists_after_sun else gold_after_pot)
                        tot_w_ap = base_w_gain + inv_after_pot["w_gain"]
                        sun_wh_dir_ap = _calc_wh_dir_ev(0, True, extra_w_gain=tot_w_ap, start_ps=ps_boosted, cap_override=cap_eff)
                        rem_ap = gold_after_pot + sun_wh_keep_gold - inv_after_pot["cost"]
                        ev_ap = round(
                            sat_ev + pot_pre_wh["ev"] + inv_after_pot["ev"] + sun_wh_dir_ap + keep_gold_ev(rem_ap),
                            1,
                        )
                        if ev_ap > best_ev_h:
                            best_ev_h = ev_ap
                            pre_s = f"🛒{pot_pre_wh['str']} + "
                            post_s = (
                                f" + 下周一🛒{inv_after_pot['str']}"
                                if (store_persists_after_sun and inv_after_pot["cost"] > gold_after_pot)
                                else (f"🛒{inv_after_pot['str']} + " if inv_after_pot["str"] else "")
                            )
                            if post_s.startswith(" + "):
                                best_compact_h = f"①周六 {sat_str} ➔ ②周日 {pre_s}{sun_wh_keep_short}{post_s}"
                            else:
                                best_compact_h = f"①周六 {sat_str} ➔ ②周日 {pre_s}{post_s}{sun_wh_keep_short}"
                    routes.append({
                        "key": f"{sat_key_prefix}_sun_work_heavy",
                        "sat_family": sat_family,
                        "total_ev": best_ev_h,
                        "compact": best_compact_h,
                    })

        # 路线族 A：周六先拿今日最优扭蛋 best_gasha（防止周日被刷新覆盖）
        if best_gasha and gold >= gasha_cost:
            g_cap_sat = max(ps_cap, int(best_gasha.get("ps_cap_after", ps_cap)))
            ps_after_sat = min(g_cap_sat, ps + best_gasha["ps_gain"])
            gold_after_sat = gold - gasha_cost

            # A1: 周六抽扭蛋 ➔ 周日(先用周日早上现钱买商店高优道具 +) 打工(含周六保留下来的急招双倍！) + 体力药
            _append_sunday_work_routes(
                "sat_gasha", "sat_gasha", gasha_today_str, best_gasha["ev"],
                ps_after_sat, gold_after_sat, base_w_gain=best_gasha_w_gain, cap_after_sat=g_cap_sat,
            )

            # A2: 周六抽扭蛋 ➔ 周日外出野餐/公园划船 (+ 可选商店高优道具；周六未划船则划船特活保留至周日)
            if (ps_after_sat < rest_check_ps or out_spec_active) and next_week_trains > 0:
                inv_a2 = plan_shop_investments(gold_after_sat)
                tot_w_a2 = best_gasha_w_gain + inv_a2["w_gain"]
                rest_gain = min(70, max(0, g_cap_sat - ps_after_sat))
                rest_ev = round(v_ps_delta(ps_after_sat, min(g_cap_sat, ps_after_sat + rest_gain), extra_w_gain=tot_w_a2, cap_override=g_cap_sat) - weekend_rest_opp_pen, 1)
                out_gain = min(30, max(0, g_cap_sat - ps_after_sat))
                out_ev = round(
                    v_ps_delta(ps_after_sat, min(g_cap_sat, ps_after_sat + out_gain), extra_w_gain=tot_w_a2, cap_override=g_cap_sat) + out_base_stat_ev,
                    1,
                )
                if out_spec_active and (ps_after_sat + 30 >= sched_ctx["safe_ps_floor"]) and out_ev >= rest_ev:
                    sun_act_str = sun_out_no_mate_short
                    sun_r_ev = out_ev
                else:
                    sun_act_str = "🧺外出野餐(+70体)"
                    sun_r_ev = rest_ev
                rem_g_a2 = gold_after_sat - inv_a2["cost"]
                ev_a2 = round(best_gasha["ev"] + inv_a2["ev"] + sun_r_ev + keep_gold_ev(rem_g_a2), 1)
                inv_pre_a2 = f"🛒{inv_a2['str']} + " if inv_a2["str"] else ""
                routes.append({
                    "key": "sat_gasha_sun_rest",
                    "sat_family": "sat_gasha",
                    "total_ev": ev_a2,
                    "compact": f"①周六 {gasha_today_str} ➔ ②周日 {inv_pre_a2}{sun_act_str}",
                })

            # A3: 资金充裕时，周六抽今日扭蛋 ➔ 周日留钱看池抽盲盒（周六已抽过扭蛋，故周六若有扭蛋8折特价已在周六消耗，周日恢复原价）
            pot_a3 = plan_shop_potions(ps_after_sat, gold_after_sat, extra_w_gain=best_gasha_w_gain, cap_override=g_cap_sat)
            rem_for_sun_gasha = gold_after_sat - pot_a3["cost"]
            if gold_after_sat >= 60:
                best_ev_a3 = -1e9
                best_compact_a3 = ""
                if rem_for_sun_gasha >= 60:
                    piv_a3 = _build_sunday_pivot_ctx(
                        rem_for_sun_gasha, best_gasha_w_gain, sun_work_gold=sun_wl_keep_gold, gasha_disc=False,
                        work_consumed=False, ps_sun_start=ps_after_sat, cap_after_sat=g_cap_sat,
                    )
                    blind_a3 = calc_sunday_blind_gasha_ev(rem_for_sun_gasha, state, sunday_pivot=piv_a3, gasha_discount=False)
                    best_ev_a3 = round(best_gasha["ev"] + pot_a3["ev"] + blind_a3["total_ev"], 1)
                    pot_pre_a3 = f"🛒{pot_a3['str']} + " if pot_a3["str"] else ""
                    piv_str_a3 = f"(普通池则🛒{piv_a3['inv']['str'].split('(')[0]}+💼打工)" if piv_a3["inv"]["str"] else ""
                    best_compact_a3 = f"①周六 {gasha_today_str} ➔ ②周日 {pot_pre_a3}🎰抽盲盒{piv_str_a3}"
                # 若周六余钱原本够抽 100/120 金扭蛋，但前置买药会卡死高阶扭蛋预算，则同时评估『周日先看扭蛋池（60金池或普通池再顺手买药）』
                if pot_a3["cost"] > 0 and gold_after_sat >= 100 > rem_for_sun_gasha:
                    piv_a3_def = _build_sunday_pivot_ctx(
                        gold_after_sat, best_gasha_w_gain, sun_work_gold=sun_wl_keep_gold, gasha_disc=False,
                        work_consumed=False, ps_sun_start=ps_after_sat, cap_after_sat=g_cap_sat,
                    )
                    if gold_after_sat - 60 >= pot_a3["cost"]:
                        piv_a3_def.setdefault("after_gasha_shop", {})[gold_after_sat - 60] = {"cost": pot_a3["cost"], "ev": pot_a3["ev"]}
                    blind_a3_def = calc_sunday_blind_gasha_ev(gold_after_sat, state, sunday_pivot=piv_a3_def, gasha_discount=False)
                    ev_a3_def = round(best_gasha["ev"] + blind_a3_def["total_ev"], 1)
                    if ev_a3_def > best_ev_a3:
                        best_ev_a3 = ev_a3_def
                        best_compact_a3 = f"①周六 {gasha_today_str} ➔ ②周日 🎰先看池抽盲盒(余钱/普通池再🛒{pot_a3['str']}+💼打工)"
                if best_ev_a3 > -1e8:
                    routes.append({
                        "key": "sat_gasha_sun_blind",
                        "sat_family": "sat_gasha",
                        "total_ev": best_ev_a3,
                        "compact": best_compact_a3,
                    })

            # A4: 若周六有街机特级机台或街机特价（周六抽扭蛋未碰街机，特活保留至周日！），评估周日玩街机（注意：普通街机三选一与队友周日会刷新，仅特级机台cfg_id=4保留）
            if best_mg and (mg_spec_active or mg_disc_active):
                sun_mg_cost_a4 = mg_cost if mg_spec_active else (45 if mg_disc_active else 90)
                if gold_after_sat >= sun_mg_cost_a4:
                    if mg_spec_active:
                        sun_mg_ev_a4 = best_mg["ev"]
                    else:
                        sun_mg_ev_a4 = estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                    sun_mg_lbl_a4 = mg_today_str if mg_spec_active else (f"🎮{mg_disc_tag}周日街机" if mg_disc_active else "🎮周日街机")
                    rem_after_sun_mg = gold_after_sat - sun_mg_cost_a4
                    inv_a4 = plan_shop_investments(rem_after_sun_mg)
                    tot_w_a4 = best_gasha_w_gain + inv_a4["w_gain"]
                    pot_a4 = plan_shop_potions(ps_after_sat, rem_after_sun_mg - inv_a4["cost"], extra_w_gain=tot_w_a4, cap_override=g_cap_sat)
                    rem_g_a4 = rem_after_sun_mg - inv_a4["cost"] - pot_a4["cost"]
                    ev_a4 = round(
                        best_gasha["ev"] + sun_mg_ev_a4 + inv_a4["ev"] + pot_a4["ev"] + keep_gold_ev(rem_g_a4),
                        1,
                    )
                    shop_a4_parts = [x for x in (inv_a4["str"], pot_a4["str"]) if x]
                    shop_s_a4 = f"🛒{'+'.join(shop_a4_parts)} + " if shop_a4_parts else ""
                    routes.append({
                        "key": "sat_gasha_sun_mg",
                        "sat_family": "sat_gasha",
                        "total_ev": ev_a4,
                        "compact": f"①周六 {gasha_today_str} ➔ ②周日 {shop_s_a4}{sun_mg_lbl_a4}",
                    })

            # A5: 2星百目鬼专属 — 周六先拿今日限时高优扭蛋 ➔ 周日留待加训（64×4 联合看池机动）
            _append_sunday_train_joint_route(
                "sat_gasha",
                "sat_gasha",
                gasha_today_str,
                best_gasha["ev"],
                ps_after_sat,
                gold_after_sat,
                base_w_gain=best_gasha_w_gain,
                cap_after_sat=g_cap_sat,
                gasha_disc_sun=False,
                work_consumed=False,
                mg_kept_sun=True,
            )

        # 路线族 C：周六先玩今日最优 3号街机小游戏 best_mg
        if best_mg and gold >= mg_cost:
            gold_after_mg = gold - mg_cost
            # C1: 周六玩街机 ➔ 周日先买商店高优道具(如全器材熟练+15) + 打工(周六未打工，故急招2倍保留至周日！)
            _append_sunday_work_routes(
                "sat_mg", "sat_minigame", mg_today_str, best_mg["ev"],
                ps, gold_after_mg, base_w_gain=0,
            )

            # C2: 周六玩街机(未碰扭蛋，若周六有扭蛋特价则保留至周日！) ➔ 周日看明牌抽盲盒，普通池则买商店道具+打工
            pot_c2 = plan_shop_potions(ps, gold_after_mg)
            rem_for_sun_g = gold_after_mg - pot_c2["cost"]
            min_gasha_c2 = 30 if gasha_disc_active else 60
            high_gasha_c2 = (60 if gasha_disc_active else 120) if (not note_egg_done_wk and week_no <= 5) else (50 if gasha_disc_active else 100)
            if gold_after_mg >= min_gasha_c2:
                best_ev_c2 = -1e9
                best_compact_c2 = ""
                blind_lbl_c2 = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
                if rem_for_sun_g >= min_gasha_c2:
                    piv_c2 = _build_sunday_pivot_ctx(
                        rem_for_sun_g, 0, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                        work_consumed=False, ps_sun_start=ps,
                    )
                    blind_c2 = calc_sunday_blind_gasha_ev(rem_for_sun_g, state, sunday_pivot=piv_c2, gasha_discount=gasha_disc_active)
                    best_ev_c2 = round(best_mg["ev"] + pot_c2["ev"] + blind_c2["total_ev"], 1)
                    pot_pre_c2 = f"🛒{pot_c2['str']} + " if pot_c2["str"] else ""
                    piv_str_c2 = f"(或🛒{piv_c2['inv']['str'].split('(')[0]}+💼打工)" if piv_c2["inv"]["str"] else ""
                    best_compact_c2 = f"①周六 {mg_today_str} ➔ ②周日 {pot_pre_c2}{blind_lbl_c2}{piv_str_c2}"
                # 若周六玩完街机后余钱 >= 100/120金（够抽周日高阶金蛋/彩蛋），但前置买药会卡死高阶扭蛋预算，则同时评估『周日先看池抽盲盒（60金池或普通池再买药）』
                if pot_c2["cost"] > 0 and gold_after_mg >= high_gasha_c2 > rem_for_sun_g:
                    piv_c2_def = _build_sunday_pivot_ctx(
                        gold_after_mg, 0, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                        work_consumed=False, ps_sun_start=ps,
                    )
                    if gold_after_mg - min_gasha_c2 >= pot_c2["cost"]:
                        piv_c2_def.setdefault("after_gasha_shop", {})[gold_after_mg - min_gasha_c2] = {
                            "cost": pot_c2["cost"],
                            "ev": pot_c2["ev"],
                        }
                    blind_c2_def = calc_sunday_blind_gasha_ev(gold_after_mg, state, sunday_pivot=piv_c2_def, gasha_discount=gasha_disc_active)
                    ev_c2_def = round(best_mg["ev"] + blind_c2_def["total_ev"], 1)
                    if ev_c2_def > best_ev_c2:
                        best_ev_c2 = ev_c2_def
                        best_compact_c2 = f"①周六 {mg_today_str} ➔ ②周日 {blind_lbl_c2}(余钱/普通池再🛒{pot_c2['str']}+💼打工)"
                if best_ev_c2 > -1e8:
                    routes.append({
                        "key": "sat_mg_sun_blind",
                        "sat_family": "sat_minigame",
                        "total_ev": best_ev_c2,
                        "compact": best_compact_c2,
                    })

            if (ps < rest_check_ps or out_spec_active) and next_week_trains > 0:
                inv_c3 = plan_shop_investments(gold_after_mg)
                w_c3 = inv_c3["w_gain"]
                rest_gain_c3 = min(70, max(0, ps_cap - ps))
                rest_ev_c3 = round(v_ps_delta(ps, min(ps_cap, ps + rest_gain_c3), extra_w_gain=w_c3) - weekend_rest_opp_pen, 1)
                out_gain_c3 = min(30, max(0, ps_cap - ps))
                out_ev_c3 = round(v_ps_delta(ps, min(ps_cap, ps + out_gain_c3), extra_w_gain=w_c3) + out_base_stat_ev, 1)
                if out_spec_active and (ps + 30 >= sched_ctx["safe_ps_floor"]) and out_ev_c3 >= rest_ev_c3:
                    sun_act_c3 = sun_out_no_mate_short
                    sun_ev_c3 = out_ev_c3
                else:
                    sun_act_c3 = "🧺外出野餐(+70体)"
                    sun_ev_c3 = rest_ev_c3
                rem_g_c3 = gold_after_mg - inv_c3["cost"]
                ev_c3 = round(best_mg["ev"] + inv_c3["ev"] + sun_ev_c3 + keep_gold_ev(rem_g_c3), 1)
                inv_pre_c3 = f"🛒{inv_c3['str']} + " if inv_c3["str"] else ""
                routes.append({
                    "key": "sat_mg_sun_rest",
                    "sat_family": "sat_minigame",
                    "total_ev": ev_c3,
                    "compact": f"①周六 {mg_today_str} ➔ ②周日 {inv_pre_c3}{sun_act_c3}",
                })

            # C4: 2星百目鬼专属 — 周六先玩今日限时高优街机 ➔ 周日留待加训（64×4 联合看池机动）
            _append_sunday_train_joint_route(
                "sat_mg",
                "sat_minigame",
                mg_today_str,
                best_mg["ev"],
                ps,
                gold_after_mg,
                base_w_gain=0,
                cap_after_sat=ps_cap,
                gasha_disc_sun=gasha_disc_active,
                work_consumed=False,
                mg_kept_sun=False,
            )

        # 路线族 B：周六先打工攒钱 ➔ 周日(买高优商店道具 +) 抽盲盒扭蛋 / 玩特活街机 / 寝室休息
        for w_mode, w_info, w_today_g, w_dir_ev_base, w_lbl, w_is_urg in (
            ("light", work_light, wl_today_gold, wl_ev_direct, wl_short, wl_urgent),
            ("heavy", work_heavy, wh_today_gold, wh_ev_direct, wh_short, wh_urgent),
        ):
            ps_after_w = ps + w_info["ps_cost"]
            # 仅重度打工(-25体)要求剩余体力 >= 15；轻度打工(0体)任何体力均可执行！
            if w_info["ps_cost"] < 0 and ps_after_w < 15:
                continue
            gold_after_w = gold + w_today_g
            pot_b = plan_shop_potions(ps_after_w, gold_after_w)
            fin_ps_b = min(ps_cap, ps_after_w + pot_b["ps_gain"])
            # 普通重度打工(-25体)若买完药后仍低于安全高体线 max(72, safe_ps_floor+8)，则优先用 0 耗体的轻度打工，不硬扣 25 体！
            if w_mode == "heavy" and not w_is_urg and fin_ps_b < max(72, sched_ctx["safe_ps_floor"] + 8):
                continue
            budget_sun = gold_after_w - pot_b["cost"]
            # 周六已打工，故周日若托底再打工则恢复 1 倍基础工资且无急招暴富加成；若周六有扭蛋8折特价（周六未抽扭蛋），则8折保留至周日！
            piv_b = _build_sunday_pivot_ctx(
                budget_sun, 0, sun_work_gold=sun_wl_after_work_gold, gasha_disc=gasha_disc_active,
                work_consumed=True, ps_sun_start=ps_after_w,
            )
            blind_b = calc_sunday_blind_gasha_ev(budget_sun, state, sunday_pivot=piv_b, gasha_discount=gasha_disc_active)
            ev_b = round(w_dir_ev_base + pot_b["ev"] + blind_b["total_ev"], 1)
            pot_part = f"🛒{pot_b['str']} + " if pot_b["str"] else ""
            # 若周六打工后资金充裕(买完商店道具仍够抽周日盲盒)，显式对比『周日先买商店道具(如全器材熟练+15凑满哨子回体)再抽盲盒』
            inv_b_pre = plan_shop_investments(budget_sun)
            min_gasha_b = 30 if gasha_disc_active else 60
            if inv_b_pre["cost"] > 0 and (budget_sun - inv_b_pre["cost"]) >= min_gasha_b:
                w_gain_bi = inv_b_pre["w_gain"]
                pot_bi = plan_shop_potions(ps_after_w, gold_after_w - inv_b_pre["cost"], extra_w_gain=w_gain_bi)
                rem_after_inv_pot = gold_after_w - inv_b_pre["cost"] - pot_bi["cost"]
                if rem_after_inv_pot >= min_gasha_b:
                    piv_bi = _build_sunday_pivot_ctx(
                        rem_after_inv_pot, w_gain_bi, sun_work_gold=sun_wl_after_work_gold, gasha_disc=gasha_disc_active,
                        work_consumed=True, ps_sun_start=ps_after_w, inv_already_bought=True,
                    )
                    blind_b_inv = calc_sunday_blind_gasha_ev(
                        rem_after_inv_pot, state, sunday_pivot=piv_bi, gasha_discount=gasha_disc_active
                    )
                    w_dir_ev_bi = (
                        _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_gain_bi, start_ps=ps)
                        if w_mode == "heavy" else w_dir_ev_base
                    )
                    ev_b_inv = round(
                        w_dir_ev_bi + pot_bi["ev"] + inv_b_pre["ev"] + blind_b_inv["total_ev"],
                        1,
                    )
                    if ev_b_inv >= ev_b:
                        ev_b = ev_b_inv
                        pot_part = f"🛒{'+'.join(x for x in (pot_bi['str'], inv_b_pre['str']) if x)} + "

            blind_lbl_b = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
            routes.append({
                "key": f"sat_work_{w_mode}_sun_blind",
                "sat_family": "sat_work",
                "total_ev": ev_b,
                "compact": f"①周六 {w_lbl} ➔ ②周日 {pot_part}{blind_lbl_b}",
            })

            # B3: 周六打工攒钱 ➔ 周日玩 3号街机（注意：普通街机三选一与驻留队友在周日会重新随机刷新，仅特级机台 status=3 保留；无街机特活/打折时不靠盲盒街机虚高抢盲盒扭蛋路线）
            if (best_mg and mg_spec_active) or mg_disc_active:
                sun_mg_cost_b3 = mg_cost if (best_mg and mg_spec_active) else 45
                if gold_after_w >= sun_mg_cost_b3:
                    if best_mg and mg_spec_active:
                        sun_mg_ev_b3 = best_mg["ev"]
                    else:
                        sun_mg_ev_b3 = estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                    sun_mg_lbl_b3 = mg_today_str if (best_mg and mg_spec_active) else f"🎮{mg_disc_tag}周日街机(约45金)"
                    rem_after_mg_b3 = gold_after_w - sun_mg_cost_b3
                    inv_b3 = plan_shop_investments(rem_after_mg_b3)
                    w_b3 = inv_b3["w_gain"]
                    pot_b3 = plan_shop_potions(ps_after_w, rem_after_mg_b3 - inv_b3["cost"], extra_w_gain=w_b3)
                    rem_g_b3 = rem_after_mg_b3 - inv_b3["cost"] - pot_b3["cost"]
                    w_dir_ev_b3 = (
                        _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_b3, start_ps=ps)
                        if w_mode == "heavy" else w_dir_ev_base
                    )
                    ev_b3 = round(
                        w_dir_ev_b3 + sun_mg_ev_b3 + inv_b3["ev"] + pot_b3["ev"] + keep_gold_ev(rem_g_b3),
                        1,
                    )
                    shop_b3_parts = [x for x in (inv_b3["str"], pot_b3["str"]) if x]
                    shop_s_b3 = f"🛒{'+'.join(shop_b3_parts)} + " if shop_b3_parts else ""
                    routes.append({
                        "key": f"sat_work_{w_mode}_sun_mg",
                        "sat_family": "sat_work",
                        "total_ev": ev_b3,
                        "compact": f"①周六 {w_lbl} ➔ ②周日 {shop_s_b3}{sun_mg_lbl_b3}",
                    })

            # B2: 周六打工攒钱 ➔ 周日(买商店高优道具 +) 外出野餐/划船特活补体
            if (ps_after_w < rest_check_ps or out_spec_active) and next_week_trains > 0:
                inv_b2 = plan_shop_investments(gold_after_w)
                w_b2 = inv_b2["w_gain"]
                w_dir_ev_b2 = (
                    _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_b2, start_ps=ps)
                    if w_mode == "heavy" else w_dir_ev_base
                )
                sun_rest_gain = min(70, max(0, ps_cap - ps_after_w))
                sun_rest_ev = v_ps_delta(ps_after_w, min(ps_cap, ps_after_w + sun_rest_gain), extra_w_gain=w_b2) - weekend_rest_opp_pen
                sun_out_gain = min(30, max(0, ps_cap - ps_after_w))
                sun_out_ev = v_ps_delta(ps_after_w, min(ps_cap, ps_after_w + sun_out_gain), extra_w_gain=w_b2) + out_base_stat_ev
                if out_spec_active and (ps_after_w + 30 >= sched_ctx["safe_ps_floor"]) and sun_out_ev >= sun_rest_ev:
                    sun_act_b2 = sun_out_no_mate_short
                    sun_r_ev_b2 = sun_out_ev
                else:
                    sun_act_b2 = "🧺外出野餐(+70体)"
                    sun_r_ev_b2 = sun_rest_ev
                rem_g_b2 = gold_after_w - inv_b2["cost"]
                ev_b2 = round(w_dir_ev_b2 + inv_b2["ev"] + sun_r_ev_b2 + keep_gold_ev(rem_g_b2), 1)
                inv_pre_b2 = f"🛒{inv_b2['str']} + " if inv_b2["str"] else ""
                routes.append({
                    "key": f"sat_work_{w_mode}_sun_rest",
                    "sat_family": "sat_work",
                    "total_ev": ev_b2,
                    "compact": f"①周六 {w_lbl} ➔ ②周日 {inv_pre_b2}{sun_act_b2}",
                })

            # B4: 2星百目鬼专属 — 周六先打工攒钱 ➔ 周日留待加训（适合周六训练烂池重刷，或先拿急招/攒钱买药后周日满血加训）
            _append_sunday_train_joint_route(
                f"sat_work_{w_mode}",
                "sat_work",
                w_lbl,
                w_dir_ev_base,
                ps_after_w,
                gold_after_w,
                base_w_gain=0,
                cap_after_sat=ps_cap,
                gasha_disc_sun=gasha_disc_active,
                work_consumed=True,
                mg_kept_sun=True,
                sat_ev_recalc_fn=(
                    (lambda w_g: _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_g, start_ps=ps))
                    if w_mode == "heavy"
                    else None
                ),
            )

        # 路线族 D：周六公园划船特活/多人划船（或极低体无药时的外出野餐）➔ 周日打工或抽盲盒
        # 注意：『①周六 🧺外出野餐 ➔ ②周日 💼打工』在博弈上恒被『①周六 💼打工 ➔ ②周日 看池机动/野餐』严格支配（周六打工能让周日早上多握60~90金看新扭蛋池！）
        if (ps < rest_check_ps or out_spec_active) and next_week_trains > 0:
            sat_rest_candidates = []
            ps_cap_sat = max(ps_cap, int(ps))
            if ps < rest_check_ps:
                sat_rest_candidates.append(
                    ("rest", rest_short, min(70 + rest_mates * 20, max(0, ps_cap_sat - ps)), rest_mates * rest_mate_bond_ev - weekend_rest_opp_pen)
                )
            if out_mates > 0 or out_spec_active:
                sat_rest_candidates.append(
                    ("out", out_short, min(30, max(0, ps_cap_sat - ps)), out_base_stat_ev + out_mates * mate_stat_10_ev)
                )
            for r_key, r_lbl, r_gain, r_mate_ev in sat_rest_candidates:
                ps_after_r = min(ps_cap_sat, ps + r_gain)
                r_ps_ev = v_ps_delta(ps, ps_after_r)
                sat_r_ev = round(r_ps_ev + r_mate_ev, 1)

                # D1: 仅外出散心允许接周日打工（周六寝室休息接周日打工恒不如周六先打工拿钱看周日池）
                if r_key != "rest":
                    _append_sunday_work_routes(
                        f"sat_{r_key}", "sat_rest", r_lbl, sat_r_ev,
                        ps_after_r, gold, base_w_gain=0,
                    )

                # D2: 周六散心/休息 ➔ 周日抽盲盒扭蛋（周六未抽扭蛋，若有特价则保留至周日）
                min_gasha_d2 = 30 if gasha_disc_active else 60
                if gold >= min_gasha_d2:
                    pot_d2 = plan_shop_potions(ps_after_r, gold)
                    rem_g_d2 = gold - pot_d2["cost"]
                    if rem_g_d2 >= min_gasha_d2:
                        piv_d2 = _build_sunday_pivot_ctx(
                            rem_g_d2, 0, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                            work_consumed=False, ps_sun_start=ps_after_r, cap_after_sat=ps_cap_sat,
                        )
                        blind_d2 = calc_sunday_blind_gasha_ev(rem_g_d2, state, sunday_pivot=piv_d2, gasha_discount=gasha_disc_active)
                        ev_d2 = round(sat_r_ev + pot_d2["ev"] + blind_d2["total_ev"], 1)
                        pot_pre_d2 = f"🛒{pot_d2['str']} + " if pot_d2["str"] else ""
                        blind_lbl_d2 = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
                        routes.append({
                            "key": f"sat_{r_key}_sun_blind",
                            "sat_family": "sat_rest",
                            "total_ev": ev_d2,
                            "compact": f"①周六 {r_lbl} ➔ ②周日 {pot_pre_d2}{blind_lbl_d2}",
                        })

                # D3: 周六散心/休息(未碰街机，若周六有街机特级机台或5折特价则100%保留至周日！) ➔ 周日玩特活/打折街机
                if (best_mg and mg_spec_active) or mg_disc_active:
                    sun_mg_cost_d3 = mg_cost if (best_mg and mg_spec_active) else 45
                    if gold >= sun_mg_cost_d3:
                        if best_mg and mg_spec_active:
                            sun_mg_ev_d3 = best_mg["ev"]
                        else:
                            sun_mg_ev_d3 = estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                        sun_mg_lbl_d3 = mg_today_str if (best_mg and mg_spec_active) else f"🎮{mg_disc_tag}周日街机(约45金)"
                        rem_after_mg_d3 = gold - sun_mg_cost_d3
                        inv_d3 = plan_shop_investments(rem_after_mg_d3)
                        pot_d3 = plan_shop_potions(ps_after_r, rem_after_mg_d3 - inv_d3["cost"], extra_w_gain=inv_d3["w_gain"], cap_override=ps_cap_sat)
                        rem_g_d3 = rem_after_mg_d3 - inv_d3["cost"] - pot_d3["cost"]
                        ev_d3 = round(
                            sat_r_ev + sun_mg_ev_d3 + inv_d3["ev"] + pot_d3["ev"] + keep_gold_ev(rem_g_d3),
                            1,
                        )
                        shop_d3_parts = [x for x in (inv_d3["str"], pot_d3["str"]) if x]
                        shop_s_d3 = f"🛒{'+'.join(shop_d3_parts)} + " if shop_d3_parts else ""
                        routes.append({
                            "key": f"sat_{r_key}_sun_mg",
                            "sat_family": "sat_rest",
                            "total_ev": ev_d3,
                            "compact": f"①周六 {r_lbl} ➔ ②周日 {shop_s_d3}{sun_mg_lbl_d3}",
                        })

                # D4: 2星百目鬼专属 — 周六先划船/野餐补体避险 ➔ 周日满血留待加训（64×4 联合看池机动）
                _append_sunday_train_joint_route(
                    f"sat_{r_key}",
                    "sat_rest",
                    r_lbl,
                    sat_r_ev,
                    ps_after_r,
                    gold,
                    base_w_gain=0,
                    cap_after_sat=ps_cap_sat,
                    gasha_disc_sun=gasha_disc_active,
                    work_consumed=False,
                    mg_kept_sun=True,
                )

        # 路线族 E：百目鬼『周末加训』(weekend_train=true) — 周六 0 金执行加训(耗体-80%)，且 100% 保留周六全部外出特活/特价/急招至周日！
        if has_weekend_train and scored_sat_trains:
            card_to_cfg_wk = state.get("supactor_card_to_cfg", {})
            cur_w_tram = int(state.get("supactor_trammel", {}).get(11004, 0))
            step_w_tram = 20 if 421 in state.get("active_states", set()) else 13

            for t_item in scored_sat_trains:
                t_idx = t_item["idx"]
                t_cmd = t_item["cmd"]
                ps_delta = int(t_cmd.get("ps", 0))
                ps_after_t = max(0, min(ps_cap, ps + ps_delta))
                gold_after_t = gold
                whistle_unmaxed_on_t = (
                    cur_w_tram < 100
                    and any(
                        card_to_cfg_wk.get(sc["card_id"], sc["card_id"]) == 11004 and sc.get("val", 0) < 2
                        for sc in (t_cmd.get("sup_cards") or [])
                    )
                )
                t_w_gain = step_w_tram if whistle_unmaxed_on_t else 0
                sat_ps_ev = v_ps_delta(ps, ps_after_t, extra_w_gain=t_w_gain)
                sat_t_ev = round(float(t_item.get("non_ps_score", t_item["score"])) + sat_ps_ev, 1)
                ps_lbl_t = f"+{ps_delta}体" if ps_delta > 0 else f"{ps_delta}体"
                sat_t_str = f"🏋️加训【{t_item['name']}】({ps_lbl_t})"
                sat_fam_key = f"sat_train_{t_idx}"

                # E1: 周六加训 ➔ 周日(买商店高优道具 +) 轻度打工 / 急招重度打工(周六未打工，急招2倍100%保留！) + 体力药
                _append_sunday_work_routes(
                    sat_fam_key,
                    sat_fam_key,
                    sat_t_str,
                    sat_t_ev,
                    ps_after_t,
                    gold_after_t,
                    base_w_gain=t_w_gain,
                )

                # E2: 周六加训(0金消耗，且扭蛋5折/8折特价100%保留至周日！) ➔ 周日看明牌抽盲盒(普通池则转买商店道具+打工)
                pot_e2 = plan_shop_potions(ps_after_t, gold_after_t, extra_w_gain=t_w_gain)
                rem_for_sun_e2 = gold_after_t - pot_e2["cost"]
                min_gasha_e2 = 30 if gasha_disc_active else 60
                high_gasha_e2 = (60 if gasha_disc_active else 120) if (not note_egg_done_wk and week_no <= 5) else (50 if gasha_disc_active else 100)
                if gold_after_t >= min_gasha_e2:
                    best_ev_e2 = -1e9
                    best_compact_e2 = ""
                    blind_lbl_e2 = f"🎰{gasha_disc_tag}抽盲盒" if gasha_disc_active else "🎰抽盲盒"
                    if rem_for_sun_e2 >= min_gasha_e2:
                        piv_e2 = _build_sunday_pivot_ctx(
                            rem_for_sun_e2, t_w_gain, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                            work_consumed=False, ps_sun_start=ps_after_t,
                        )
                        blind_e2 = calc_sunday_blind_gasha_ev(
                            rem_for_sun_e2, state, sunday_pivot=piv_e2, gasha_discount=gasha_disc_active
                        )
                        best_ev_e2 = round(sat_t_ev + pot_e2["ev"] + blind_e2["total_ev"], 1)
                        pot_pre_e2 = f"🛒{pot_e2['str']} + " if pot_e2["str"] else ""
                        piv_str_e2 = f"(或🛒{piv_e2['inv']['str'].split('(')[0]}+💼打工)" if piv_e2["inv"]["str"] else ""
                        best_compact_e2 = f"①周六 {sat_t_str} ➔ ②周日 {pot_pre_e2}{blind_lbl_e2}{piv_str_e2}"

                        # 资金宽裕时，同步对比『先买商店高优投资(如全器材熟练度)再抽周日盲盒』
                        inv_e2_pre = plan_shop_investments(rem_for_sun_e2)
                        if inv_e2_pre["cost"] > 0 and (rem_for_sun_e2 - inv_e2_pre["cost"]) >= min_gasha_e2:
                            tot_w_e2i = t_w_gain + inv_e2_pre["w_gain"]
                            pot_e2i = plan_shop_potions(
                                ps_after_t, gold_after_t - inv_e2_pre["cost"], extra_w_gain=tot_w_e2i
                            )
                            rem_after_e2i = gold_after_t - inv_e2_pre["cost"] - pot_e2i["cost"]
                            if rem_after_e2i >= min_gasha_e2:
                                piv_e2i = _build_sunday_pivot_ctx(
                                    rem_after_e2i, tot_w_e2i, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                                    work_consumed=False, ps_sun_start=ps_after_t, inv_already_bought=True,
                                )
                                blind_e2i = calc_sunday_blind_gasha_ev(
                                    rem_after_e2i, state, sunday_pivot=piv_e2i, gasha_discount=gasha_disc_active
                                )
                                sat_ps_e2i = v_ps_delta(ps, ps_after_t, extra_w_gain=tot_w_e2i)
                                sat_t_ev_e2i = round(
                                    float(t_item.get("non_ps_score", t_item["score"])) + sat_ps_e2i, 1
                                )
                                ev_e2i = round(
                                    sat_t_ev_e2i
                                    + pot_e2i["ev"]
                                    + inv_e2_pre["ev"]
                                    + blind_e2i["total_ev"],
                                    1,
                                )
                                if ev_e2i >= best_ev_e2:
                                    best_ev_e2 = ev_e2i
                                    shop_e2i = "+".join(x for x in (pot_e2i["str"], inv_e2_pre["str"]) if x)
                                    best_compact_e2 = f"①周六 {sat_t_str} ➔ ②周日 🛒{shop_e2i} + {blind_lbl_e2}"

                    if pot_e2["cost"] > 0 and gold_after_t >= high_gasha_e2 > rem_for_sun_e2:
                        piv_e2_def = _build_sunday_pivot_ctx(
                            gold_after_t, t_w_gain, sun_work_gold=sun_wl_keep_gold, gasha_disc=gasha_disc_active,
                            work_consumed=False, ps_sun_start=ps_after_t,
                        )
                        if gold_after_t - min_gasha_e2 >= pot_e2["cost"]:
                            piv_e2_def.setdefault("after_gasha_shop", {})[gold_after_t - min_gasha_e2] = {
                                "cost": pot_e2["cost"],
                                "ev": pot_e2["ev"],
                            }
                        blind_e2_def = calc_sunday_blind_gasha_ev(
                            gold_after_t, state, sunday_pivot=piv_e2_def, gasha_discount=gasha_disc_active
                        )
                        ev_e2_def = round(sat_t_ev + blind_e2_def["total_ev"], 1)
                        if ev_e2_def > best_ev_e2:
                            best_ev_e2 = ev_e2_def
                            best_compact_e2 = (
                                f"①周六 {sat_t_str} ➔ ②周日 {blind_lbl_e2}(余钱/普通池再🛒{pot_e2['str']}+💼打工)"
                            )
                    if best_ev_e2 > -1e8:
                        routes.append({
                            "key": f"{sat_fam_key}_sun_blind",
                            "sat_family": sat_fam_key,
                            "total_ev": best_ev_e2,
                            "compact": best_compact_e2,
                        })

                # E3: 周六加训(街机特级机台/5折特价100%保留至周日！) ➔ 周日玩特活/打折街机
                if (best_mg and mg_spec_active) or mg_disc_active:
                    sun_mg_cost_e3 = mg_cost if (best_mg and mg_spec_active) else 45
                    if gold_after_t >= sun_mg_cost_e3:
                        if best_mg and mg_spec_active:
                            sun_mg_ev_e3 = best_mg["ev"]
                        else:
                            sun_mg_ev_e3 = estimate_blind_sunday_minigame_ev(state, strategy, disc_active=mg_disc_active)
                        sun_mg_lbl_e3 = (
                            mg_today_str if (best_mg and mg_spec_active) else f"🎮{mg_disc_tag}周日街机(约45金)"
                        )
                        rem_after_mg_e3 = gold_after_t - sun_mg_cost_e3
                        inv_e3 = plan_shop_investments(rem_after_mg_e3)
                        tot_w_e3 = t_w_gain + inv_e3["w_gain"]
                        pot_e3 = plan_shop_potions(
                            ps_after_t, rem_after_mg_e3 - inv_e3["cost"], extra_w_gain=tot_w_e3
                        )
                        rem_g_e3 = rem_after_mg_e3 - inv_e3["cost"] - pot_e3["cost"]
                        ev_e3 = round(
                            sat_t_ev
                            + sun_mg_ev_e3
                            + inv_e3["ev"]
                            + pot_e3["ev"]
                            + keep_gold_ev(rem_g_e3),
                            1,
                        )
                        shop_e3_parts = [x for x in (inv_e3["str"], pot_e3["str"]) if x]
                        shop_s_e3 = f"🛒{'+'.join(shop_e3_parts)} + " if shop_e3_parts else ""
                        routes.append({
                            "key": f"{sat_fam_key}_sun_mg",
                            "sat_family": sat_fam_key,
                            "total_ev": ev_e3,
                            "compact": f"①周六 {sat_t_str} ➔ ②周日 {shop_s_e3}{sun_mg_lbl_e3}",
                        })

                # E4: 周六加训(划船特活100%保留至周日！) ➔ 周日外出野餐/划船特活补体
                if (ps_after_t < rest_check_ps or out_spec_active) and next_week_trains > 0:
                    inv_e4 = plan_shop_investments(gold_after_t)
                    tot_w_e4 = t_w_gain + inv_e4["w_gain"]
                    rest_gain_e4 = min(70, max(0, ps_cap - ps_after_t))
                    rest_ev_e4 = round(
                        v_ps_delta(ps_after_t, min(ps_cap, ps_after_t + rest_gain_e4), extra_w_gain=tot_w_e4) - weekend_rest_opp_pen,
                        1,
                    )
                    out_gain_e4 = min(30, max(0, ps_cap - ps_after_t))
                    out_ev_e4 = round(
                        v_ps_delta(ps_after_t, min(ps_cap, ps_after_t + out_gain_e4), extra_w_gain=tot_w_e4) + out_base_stat_ev,
                        1,
                    )
                    if out_spec_active and (ps_after_t + 30 >= sched_ctx["safe_ps_floor"]) and out_ev_e4 >= rest_ev_e4:
                        sun_act_e4 = sun_out_no_mate_short
                        sun_ev_e4 = out_ev_e4
                    else:
                        sun_act_e4 = "🧺外出野餐(+70体)"
                        sun_ev_e4 = rest_ev_e4
                    rem_g_e4 = gold_after_t - inv_e4["cost"]
                    ev_e4 = round(
                        sat_t_ev + inv_e4["ev"] + sun_ev_e4 + keep_gold_ev(rem_g_e4),
                        1,
                    )
                    inv_pre_e4 = f"🛒{inv_e4['str']} + " if inv_e4["str"] else ""
                    routes.append({
                        "key": f"{sat_fam_key}_sun_rest",
                        "sat_family": sat_fam_key,
                        "total_ev": ev_e4,
                        "compact": f"①周六 {sat_t_str} ➔ ②周日 {inv_pre_e4}{sun_act_e4}",
                    })

        if not routes:
            routes.append({
                "key": "sat_fallback_work",
                "sat_family": "sat_work",
                "total_ev": round(wl_ev_direct + keep_gold_ev(gold + wl_today_gold), 1),
                "compact": f"①周六 {wl_short} ➔ ②周日 视刷出池子行动",
            })

        if protect_sun_note_egg:
            for r_item in routes:
                if r_item.get("_note_egg_guarded"):
                    continue
                fam = r_item.get("sat_family", "")
                if fam == "sat_gasha" and best_gasha:
                    sun_egg_floor = 120  # 周六抽蛋消耗了本周扭蛋特价，周日刷出 #82 需 120 金
                    g_after = gold - int(best_gasha.get("price", 0) or 0)
                    if gold >= sun_egg_floor > g_after:
                        r_item["total_ev"] = round(float(r_item["total_ev"]) - 55.0, 1)
                        r_item["compact"] = f"{r_item['compact']} (⚠️破{sun_egg_floor}金笔记线)"
                elif fam == "sat_minigame" and best_mg:
                    sun_egg_floor = 60 if gasha_disc_active else 120
                    g_after = gold - mg_cost
                    if gold >= sun_egg_floor > g_after:
                        r_item["total_ev"] = round(float(r_item["total_ev"]) - 55.0, 1)
                        r_item["compact"] = f"{r_item['compact']} (⚠️破{sun_egg_floor}金笔记线)"

        routes.sort(key=lambda r: r["total_ev"], reverse=True)
        top_route = routes[0]
        # 备选优先展示不同周六起手动作（例如首选是周六街机➔周日急招打工，备选展示周六直接急招打工➔周日抽盲盒/街机），若无不同家族则取次优
        alt_route = next((r for r in routes[1:] if r["sat_family"] != top_route["sat_family"]), None)
        if alt_route is None and len(routes) > 1:
            alt_route = routes[1]

        headline = f"👑 首选(两天EV:{top_route['total_ev']:.0f})：{top_route['compact']}"
        alt_compact = ""
        alt_diff_ev = 0.0
        if alt_route:
            diff_ev = top_route["total_ev"] - alt_route["total_ev"]
            alt_compact = alt_route["compact"]
            alt_diff_ev = round(diff_ev, 1)
            plan_steps.append(
                f"🥈 备选(两天EV:{alt_route['total_ev']:.0f}, -{diff_ev:.0f}{'·≈打平,按喜好选' if diff_ev <= 2.0 else ''})：{alt_route['compact']}"
            )

        def _route_to_act(r_item: dict) -> tuple[int, int]:
            fam = r_item.get("sat_family", "")
            rk = r_item.get("key", "")
            if fam.startswith("sat_train_"):
                return (0, int(fam.split("_")[-1]))
            if fam == "sat_gasha":
                return (6, 17)
            if fam == "sat_minigame":
                return (3, 6)
            if rk.startswith("sat_work_heavy"):
                return (8, 20)
            if fam == "sat_work" or rk.startswith("sat_work"):
                return (8, 19)
            if rk.startswith("sat_out"):
                return (1, 13)
            return (1, 14)

        # 汇总周六各动作当步单独 EV（与两天总 EV 区分展示，让玩家一眼看清「周六单次值多少 vs 两天合计值多少」）
        ps_cap_sat_s = max(ps_cap, int(ps))
        sat_single_ev_map: dict[tuple[int, int], float] = {}
        if best_gasha:
            sat_single_ev_map[(6, 17)] = round(float(best_gasha["ev"]), 1)
        if best_mg:
            sat_single_ev_map[(3, 6)] = round(float(best_mg["ev"]), 1)
        sat_single_ev_map[(8, 19)] = round(
            wl_ev_direct + (keep_gold_ev(gold + wl_today_gold) - keep_gold_ev(gold)),
            1,
        )
        sat_single_ev_map[(8, 20)] = round(
            wh_ev_direct + (keep_gold_ev(gold + wh_today_gold) - keep_gold_ev(gold)),
            1,
        )
        _r_gain_s = min(70 + rest_mates * 20, max(0, ps_cap_sat_s - ps))
        sat_single_ev_map[(1, 14)] = round(
            v_ps_delta(ps, min(ps_cap_sat_s, ps + _r_gain_s)) + rest_mates * rest_mate_bond_ev - weekend_rest_opp_pen,
            1,
        )
        _o_gain_s = min(30, max(0, ps_cap_sat_s - ps))
        sat_single_ev_map[(1, 13)] = round(
            v_ps_delta(ps, min(ps_cap_sat_s, ps + _o_gain_s)) + out_base_stat_ev + out_mates * mate_stat_10_ev,
            1,
        )
        sat_single_ev_map[(1, 1)] = sat_single_ev_map[(1, 13)]
        for t_it_s in (scored_sat_trains or []):
            t_d_s = int(t_it_s["cmd"].get("ps", 0))
            t_ps_after_s = max(0, min(ps_cap, ps + t_d_s))
            sat_single_ev_map[(0, int(t_it_s["idx"]))] = round(
                float(t_it_s.get("non_ps_score", t_it_s["score"])) + v_ps_delta(ps, t_ps_after_s),
                1,
            )

        act_ev_map = {}
        for r_item in routes:
            act_k = _route_to_act(r_item)
            if act_k not in act_ev_map or r_item["total_ev"] > act_ev_map[act_k]["total_ev"]:
                entry_m = {"total_ev": r_item["total_ev"], "compact": r_item["compact"]}
                if act_k in sat_single_ev_map:
                    entry_m["sat_ev"] = sat_single_ev_map[act_k]
                act_ev_map[act_k] = entry_m
        if (1, 13) in act_ev_map:
            act_ev_map[(1, 1)] = act_ev_map[(1, 13)]
        best_act = _route_to_act(top_route)
        best_ev = top_route["total_ev"]
        best_compact = top_route["compact"]
        # 周六(非末周)结构化推荐购物清单：先领 0 金白嫖；商店不刷新，常规药水/投资留到周日看新扭蛋池后买；
        # 仅当周六加训失败率 >=10% 时允许前置买入 1 瓶买得起的稳定体力药（严禁买赌狗药）急救
        recommended_shop_buys = [
            {"id": x["id"], "count": x["num"], "cat": "free", "reason": "0金免费领取"}
            for x in free_items
        ]
        if best_act[0] == 0 and scored_sat_trains:
            sat_pick = next((t for t in scored_sat_trains if t["idx"] == best_act[1]), None)
            if sat_pick and int((sat_pick.get("cmd") or {}).get("fail_rate", 0) or 0) >= 10:
                safe_sat_pots = [x for x in stamina_items if not x.get("is_gamble") and x["price"] <= gold]
                if safe_sat_pots:
                    sp = safe_sat_pots[0]
                    recommended_shop_buys.append({
                        "id": sp["id"],
                        "count": 1,
                        "cat": "stamina",
                        "reason": f"周六加训低体防炸({sp['name']})",
                    })
    else:
        # 周末最后1动（含常规周末的周日 2/2 动，以及毕业前最后周末 R48 的唯一周六 1/1 动）：
        # 直接对本动所有可执行单步方案 + 商店投资组合（熟练度/设施书/末周属性书）统一算总 EV 排序
        sun_options = []
        for g_item in scored_gashapon:
            if gold >= g_item["price"]:
                rem_g = gold - g_item["price"]
                w_gain_g = 35 if g_item["cfg_id"] in (100, 99) else 0
                g_cap_s = max(ps_cap, int(g_item.get("ps_cap_after", ps_cap)))
                ps_after_g = min(g_cap_s, ps + g_item["ps_gain"])
                inv_g = plan_shop_investments(rem_g)
                tot_w_g = w_gain_g + inv_g["w_gain"]
                pot_s = plan_shop_potions(ps_after_g, rem_g - inv_g["cost"], extra_w_gain=tot_w_g, cap_override=g_cap_s)
                left_g = rem_g - inv_g["cost"] - pot_s["cost"]
                stat_s = plan_final_shop_stats(left_g)
                left_g -= stat_s["cost"]
                tot_ev = round(
                    g_item["ev"] + inv_g["ev"] + pot_s["ev"] + stat_s["ev"] + keep_gold_ev(left_g),
                    1,
                )
                shop_pre = " + ".join(x for x in (inv_g["str"], pot_s["str"], stat_s["str"]) if x)
                pot_txt = f"🛒{shop_pre} + " if shop_pre else ""
                g_prefix = f"🎰{gasha_disc_tag}抽扭蛋" if gasha_disc_active else "🎰抽扭蛋"
                sun_options.append({
                    "act": (6, 17),
                    "total_ev": tot_ev,
                    "compact": f"{pot_txt}{g_prefix}{g_item['desc']}",
                    "shop_buys": list(inv_g["items"]) + list(pot_s["items"]) + list(stat_s["items"]),
                })

        # 本动玩 3号建筑·街机小游戏 (+ 可选商店高优投资/买药/末周买属性书)
        for mg_item in scored_minigame:
            if gold >= mg_item["price"]:
                rem_g_m = gold - mg_item["price"]
                inv_m = plan_shop_investments(rem_g_m)
                w_m = inv_m["w_gain"]
                pot_m = plan_shop_potions(ps, rem_g_m - inv_m["cost"], extra_w_gain=w_m)
                left_g_m = rem_g_m - inv_m["cost"] - pot_m["cost"]
                stat_m = plan_final_shop_stats(left_g_m)
                left_g_m -= stat_m["cost"]
                tot_ev_m = round(
                    mg_item["ev"] + inv_m["ev"] + pot_m["ev"] + stat_m["ev"] + keep_gold_ev(left_g_m),
                    1,
                )
                shop_pre_m = " + ".join(x for x in (inv_m["str"], pot_m["str"], stat_m["str"]) if x)
                pot_txt_m = f"🛒{shop_pre_m} + " if shop_pre_m else ""
                m_prefix = "🎮🔥特级街机" if mg_spec_active else (f"🎮{mg_disc_tag}街机" if mg_disc_active else "🎮街机")
                sun_options.append({
                    "act": (3, 6),
                    "total_ev": tot_ev_m,
                    "compact": f"{pot_txt_m}{m_prefix}{mg_item['desc']}",
                    "shop_buys": list(inv_m["items"]) + list(pot_m["items"]) + list(stat_m["items"]),
                })

        # 轻度打工与重度打工（注意：第 2~6 周点完周日建筑会直接进下周一刷新商店，必须用点击打工前的现钱 gold；
        # 唯独第 1 周商店 store_id=8 跨周日保留至 R09，周日打完打工进 R08 周一比赛前仍可买走本周商店高优道具！）
        if next_week_trains > 0 or wl_mates > 0:
            inv_w = plan_shop_investments(gold)
            w_w = inv_w["w_gain"]
            pot_w = plan_shop_potions(ps, gold - inv_w["cost"], extra_w_gain=w_w)
            left_g_w = gold - inv_w["cost"] - pot_w["cost"] + wl_today_gold
            stat_w = plan_final_shop_stats(gold - inv_w["cost"] - pot_w["cost"])
            left_g_w -= stat_w["cost"]
            ev_w = round(
                inv_w["ev"] + wl_ev_direct + pot_w["ev"] + stat_w["ev"] + keep_gold_ev(left_g_w),
                1,
            )
            shop_pre_w = " + ".join(x for x in (inv_w["str"], pot_w["str"], stat_w["str"]) if x)
            pot_txt_w = f"🛒{shop_pre_w} + " if shop_pre_w else ""
            compact_w = f"{pot_txt_w}{wl_short}"
            buys_w = list(inv_w["items"]) + list(pot_w["items"]) + list(stat_w["items"])
            if store_persists_after_sun:
                bud_w_post = gold + wl_today_gold
                inv_w_post = plan_shop_investments(bud_w_post)
                pot_w_post = plan_shop_potions(ps, bud_w_post - inv_w_post["cost"], extra_w_gain=inv_w_post["w_gain"])
                left_w_post = bud_w_post - inv_w_post["cost"] - pot_w_post["cost"]
                ev_w_post = round(
                    inv_w_post["ev"] + wl_ev_direct + pot_w_post["ev"] + keep_gold_ev(left_w_post),
                    1,
                )
                if ev_w_post > ev_w + 0.1:
                    ev_w = ev_w_post
                    post_w_s = "+".join(x for x in (inv_w_post["str"], pot_w_post["str"]) if x)
                    compact_w = f"{wl_short}" + (f" + 下周一🛒{post_w_s}" if post_w_s else "")
                    buys_w = []
            sun_options.append({
                "act": (8, 19),
                "total_ev": ev_w,
                "compact": compact_w,
                "shop_buys": buys_w,
            })

        if (next_week_trains > 0 or wh_mates > 0) and ps >= 40:
            inv_wh = plan_shop_investments(gold)
            w_wh = inv_wh["w_gain"]
            ps_after_wh = ps - 25
            # 周日先买药(受 ps_cap 截断) ➔ 再重打工(-25体)，因第 2~6 周点完周日行动立即切下周一刷新商店
            pot_wh = plan_shop_potions(
                ps,
                gold - inv_wh["cost"],
                extra_w_gain=w_wh,
                post_ps_delta=-25,
            )
            fin_ps_wh = pot_wh["final_ps"]
            wh_dir_ev_sun = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_wh, start_ps=ps)
            best_ev_wh = None
            best_compact_wh = ""
            best_buys_wh = []
            if wh_urgent or fin_ps_wh >= max(72, sched_ctx["safe_ps_floor"] + 8):
                left_g_wh = gold - inv_wh["cost"] - pot_wh["cost"] + wh_today_gold
                stat_wh = plan_final_shop_stats(gold - inv_wh["cost"] - pot_wh["cost"])
                left_g_wh -= stat_wh["cost"]
                best_ev_wh = round(
                    inv_wh["ev"] + wh_dir_ev_sun + pot_wh["ev"] + stat_wh["ev"] + keep_gold_ev(left_g_wh),
                    1,
                )
                shop_pre_wh = " + ".join(x for x in (inv_wh["str"], pot_wh["str"], stat_wh["str"]) if x)
                pot_txt_wh = f"🛒{shop_pre_wh} + " if shop_pre_wh else ""
                best_compact_wh = f"{pot_txt_wh}{wh_short}"
                best_buys_wh = list(inv_wh["items"]) + list(pot_wh["items"]) + list(stat_wh["items"])
            # 唯独第 1 周商店 (store_id=8) 跨周日保留至下周一(R08/R09)，支持先重打工(-25体领工资) ➔ 下周一再买药
            if store_persists_after_sun:
                bud_wh_post = gold + wh_today_gold
                inv_wh_post = plan_shop_investments(bud_wh_post)
                w_wh_post = inv_wh_post["w_gain"]
                pot_wh_post = plan_shop_potions(ps_after_wh, bud_wh_post - inv_wh_post["cost"], extra_w_gain=w_wh_post)
                fin_ps_wh_post = pot_wh_post["final_ps"]
                if wh_urgent or fin_ps_wh_post >= max(72, sched_ctx["safe_ps_floor"] + 8):
                    left_wh_post = bud_wh_post - inv_wh_post["cost"] - pot_wh_post["cost"]
                    wh_dir_ev_post = _calc_wh_dir_ev(wh_mates, wh_urgent, extra_w_gain=w_wh_post, start_ps=ps)
                    ev_wh_post = round(
                        inv_wh_post["ev"] + wh_dir_ev_post + pot_wh_post["ev"] + keep_gold_ev(left_wh_post),
                        1,
                    )
                    if best_ev_wh is None or ev_wh_post > best_ev_wh + 0.1:
                        best_ev_wh = ev_wh_post
                        post_wh_s = "+".join(x for x in (inv_wh_post["str"], pot_wh_post["str"]) if x)
                        best_compact_wh = f"{wh_short}" + (f" + 下周一🛒{post_wh_s}" if post_wh_s else "")
                        best_buys_wh = []
            if best_ev_wh is not None:
                sun_options.append({
                    "act": (8, 20),
                    "total_ev": best_ev_wh,
                    "compact": best_compact_wh,
                    "shop_buys": best_buys_wh,
                })

        # 外出野餐 / 公园划船 (+ 可用现钱购买商店高优道具)
        # 注意：除第4周海滩合宿(week_no==3的下一周)周一无比赛外，其余周一比赛固定+70金；若尚未买过 #82 彩蛋笔记，周日结束现钱+下周一比赛金 < 120金且放弃打工会导致下周六买不起 120金彩蛋笔记
        mon_match_gold = 0 if week_no == 3 else (210 if week_no >= 6 else 70)
        act_st_now = state.get("active_states", set())
        sat_allow_now = 110 if 492 in act_st_now else (80 if 323 in act_st_now else (40 if 322 in act_st_now else 0))
        broke_floor_120 = max(0, 120 - mon_match_gold - sat_allow_now)  # W1/2/4/5为50金，W3(进海滩前)为120金
        note_egg_done_now = is_note_egg_exhausted(state)
        no_work_broke_pen = (0.0 if note_egg_done_now else (16.0 if (week_no <= 5 and gold < broke_floor_120) else 0.0))
        if next_week_trains > 0:
            inv_r = plan_shop_investments(gold)
            w_r = inv_r["w_gain"]
            ps_cap_sun = max(ps_cap, int(ps))
            rest_gain = min(70 + rest_mates * 20, max(0, ps_cap_sun - ps))
            rest_ps_ev = v_ps_delta(ps, min(ps_cap_sun, ps + rest_gain), extra_w_gain=w_r, cap_override=ps_cap_sun)
            ev_rest = round(
                inv_r["ev"] + rest_ps_ev + rest_mates * rest_mate_bond_ev - weekend_rest_opp_pen - no_work_broke_pen + keep_gold_ev(gold - inv_r["cost"]),
                1,
            )
            inv_pre_r = f"🛒{inv_r['str']} + " if inv_r["str"] else ""
            sun_options.append({
                "act": (1, 14),
                "total_ev": ev_rest,
                "compact": f"{inv_pre_r}{rest_short}(⚡➔{ps+rest_gain})",
                "shop_buys": list(inv_r["items"]),
            })
        if (out_mates > 0 or out_spec_active) and next_week_trains > 0:
            inv_o = plan_shop_investments(gold)
            w_o = inv_o["w_gain"]
            out_gain = min(30, max(0, ps_cap - ps))
            out_ps_ev = v_ps_delta(ps, min(ps_cap, ps + out_gain), extra_w_gain=w_o)
            stat_o = plan_final_shop_stats(gold - inv_o["cost"])
            rem_g_o = gold - inv_o["cost"] - stat_o["cost"]
            # 划船特活同样为 0 金收入，不再豁免 no_work_broke_pen，杜绝低金低体时双标反杀外出野餐
            out_broke_pen = no_work_broke_pen
            ev_out = round(
                inv_o["ev"] + out_ps_ev + out_base_stat_ev + out_mates * mate_stat_10_ev + stat_o["ev"] + keep_gold_ev(rem_g_o) - out_broke_pen,
                1,
            )
            shop_pre_o = " + ".join(x for x in (inv_o["str"], stat_o["str"]) if x)
            stat_pre_o = f"🛒{shop_pre_o} + " if shop_pre_o else ""
            sun_options.append({
                "act": (1, 13),
                "total_ev": ev_out,
                "compact": f"{stat_pre_o}{out_short}(⚡➔{min(ps_cap, ps+out_gain)})",
                "shop_buys": list(inv_o["items"]) + list(stat_o["items"]),
            })

        # 百目鬼周末加训（含毕业前最后周六 R48 唯一1动，以及 2 星百目鬼常规周日 2/2 留训）
        if has_weekend_train and scored_sat_trains:
            if is_final_single_weekend:
                stat_t_final = plan_final_shop_stats(gold)
                pot_txt_tf = f"🛒{stat_t_final['str']} + " if stat_t_final["str"] else ""
                for t_item in scored_sat_trains:
                    t_idx = t_item["idx"]
                    ps_delta = int(t_item["cmd"].get("ps", 0))
                    ps_lbl_t = f"+{ps_delta}体" if ps_delta > 0 else f"{ps_delta}体"
                    tot_ev_t = round(float(t_item.get("non_ps_score", t_item["score"])) + stat_t_final["ev"], 1)
                    sun_options.append({
                        "act": (0, t_idx),
                        "total_ev": tot_ev_t,
                        "compact": f"{pot_txt_tf}🏋️加训【{t_item['name']}】({ps_lbl_t})",
                        "shop_buys": list(stat_t_final["items"]),
                    })
            else:
                card_to_cfg_sun = state.get("supactor_card_to_cfg", {})
                cur_w_tram_sun = int(state.get("supactor_trammel", {}).get(11004, 0))
                step_w_tram_sun = 20 if 421 in state.get("active_states", set()) else 13
                inv_t_sun = plan_shop_investments(gold)
                for t_item in scored_sat_trains:
                    t_idx = t_item["idx"]
                    t_cmd = t_item["cmd"]
                    ps_delta = int(t_cmd.get("ps", 0))
                    ps_after_t = max(0, min(ps_cap, ps + ps_delta))
                    whistle_unmaxed_sun = (
                        cur_w_tram_sun < 100
                        and any(
                            card_to_cfg_sun.get(sc["card_id"], sc["card_id"]) == 11004 and sc.get("val", 0) < 2
                            for sc in (t_cmd.get("sup_cards") or [])
                        )
                    )
                    t_w_gain_sun = (step_w_tram_sun if whistle_unmaxed_sun else 0) + inv_t_sun["w_gain"]
                    pot_t_sun = plan_shop_potions(
                        ps,
                        gold - inv_t_sun["cost"],
                        extra_w_gain=t_w_gain_sun,
                        post_ps_delta=ps_delta,
                    )
                    t_ps_ev_sun = v_ps_delta(ps, ps_after_t, extra_w_gain=t_w_gain_sun)
                    rem_g_t_sun = gold - inv_t_sun["cost"] - pot_t_sun["cost"]
                    tot_ev_t = round(
                        float(t_item.get("non_ps_score", t_item["score"]))
                        + t_ps_ev_sun
                        + inv_t_sun["ev"]
                        + pot_t_sun["ev"]
                        + keep_gold_ev(rem_g_t_sun),
                        1,
                    )
                    shop_pre_t = " + ".join(x for x in (inv_t_sun["str"], pot_t_sun["str"]) if x)
                    pot_txt_t = f"🛒{shop_pre_t} + " if shop_pre_t else ""
                    ps_lbl_t = f"+{ps_delta}体" if ps_delta > 0 else f"{ps_delta}体"
                    sun_options.append({
                        "act": (0, t_idx),
                        "total_ev": tot_ev_t,
                        "compact": f"{pot_txt_t}🏋️周日加训【{t_item['name']}】({ps_lbl_t})",
                        "shop_buys": list(inv_t_sun["items"]) + list(pot_t_sun["items"]),
                    })

        if not sun_options:
            stat_fb = plan_final_shop_stats(gold)
            fb_pre = f"🛒{stat_fb['str']} + " if stat_fb["str"] else ""
            sun_options.append({
                "act": (8, 19),
                "total_ev": round(wl_ev_direct + stat_fb["ev"], 1),
                "compact": f"{fb_pre}{wl_short}",
                "shop_buys": list(stat_fb["items"]),
            })

        sun_options.sort(key=lambda x: x["total_ev"], reverse=True)
        top_sun = sun_options[0]
        headline = f"👑 首选(EV:{top_sun['total_ev']:.0f})：{top_sun['compact']}"
        alt_compact = ""
        alt_diff_ev = 0.0
        if len(sun_options) > 1:
            alt_sun = sun_options[1]
            diff_s = top_sun["total_ev"] - alt_sun["total_ev"]
            alt_compact = alt_sun["compact"]
            alt_diff_ev = round(diff_s, 1)
            plan_steps.append(f"🥈 备选(EV:{alt_sun['total_ev']:.0f}, -{diff_s:.0f}{'·≈打平,按喜好选' if diff_s <= 2.0 else ''})：{alt_sun['compact']}")

        act_ev_map = {}
        for opt_item in sun_options:
            act_k = opt_item.get("act", (8, 19))
            if act_k not in act_ev_map or opt_item["total_ev"] > act_ev_map[act_k]["total_ev"]:
                act_ev_map[act_k] = {"total_ev": opt_item["total_ev"], "compact": opt_item["compact"]}
        if (1, 13) in act_ev_map:
            act_ev_map[(1, 1)] = act_ev_map[(1, 13)]
        best_act = top_sun.get("act", (8, 19))
        best_ev = top_sun["total_ev"]
        best_compact = top_sun["compact"]
        recommended_shop_buys = [
            {"id": x["id"], "count": x["num"], "cat": "free", "reason": "0金免费领取"}
            for x in free_items
        ] + list(top_sun.get("shop_buys") or [])

    return {
        "plan_steps": plan_steps,
        "headline": headline,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "best_act": best_act,
        "best_ev": best_ev,
        "best_compact": best_compact,
        "recommended_shop_buys": recommended_shop_buys,
    }


def _format_weekend_summary_and_badges(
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
    best_compact = dp_res["best_compact"]
    recommended_shop_buys = dp_res["recommended_shop_buys"]

    best_train_opt = None
    second_train_item = None
    best_outing_opt = None
    second_outing_opt = None
    if has_weekend_train and scored_sat_trains:
        for t_item in scored_sat_trains:
            r_info = act_ev_map.get((0, t_item["idx"]))
            t_item["route_ev"] = r_info["total_ev"] if r_info else t_item["score"]
            t_item["route_compact"] = r_info["compact"] if r_info else f"🏋️加训【{t_item['name']}】"
        scored_sat_trains.sort(key=lambda x: (x["route_ev"], x["score"]), reverse=True)
        top_t = scored_sat_trains[0]
        best_train_opt = {
            "act": (0, top_t["idx"]),
            "total_ev": top_t["route_ev"],
            "compact": top_t["route_compact"],
            "train_item": top_t,
        }
        second_train_item = scored_sat_trains[1] if len(scored_sat_trains) > 1 else None

        outing_cands = [
            {"act": ak, "total_ev": av["total_ev"], "compact": av["compact"]}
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
                    f"🥈 加训次选(EV:{second_train_item['route_ev']:.0f}, -{diff_t2:.0f})：{second_train_item['route_compact']} [{second_train_item['reasons']}]"
                )
            if best_outing_opt:
                diff_out = round(best_ev - best_outing_opt["total_ev"], 1)
                alt_compact = best_outing_opt["compact"]
                alt_diff_ev = diff_out
                plan_steps.append(
                    f"🌴 外出最佳(EV:{best_outing_opt['total_ev']:.0f}, -{diff_out:.0f})：{best_outing_opt['compact']}"
                )
        else:
            diff_tr = round(best_ev - best_train_opt["total_ev"], 1)
            alt_compact = best_train_opt["compact"]
            alt_diff_ev = diff_tr
            plan_steps.append(
                f"🏋️ 加训最佳(EV:{best_train_opt['total_ev']:.0f}, -{diff_tr:.0f})：{best_train_opt['compact']} [{top_t['reasons']}]"
            )
            if second_outing_opt:
                diff_out2 = round(best_ev - second_outing_opt["total_ev"], 1)
                plan_steps.append(
                    f"🥈 外出次选(EV:{second_outing_opt['total_ev']:.0f}, -{diff_out2:.0f})：{second_outing_opt['compact']}"
                )

    # 汇总单行商店速览（不拆多行，直接标出每件道具的动态 EV 与熟练度收益标签）
    shop_parts = []
    if free_items:
        shop_parts.append("🎁0金:" + "/".join(x["name"] for x in free_items))
    if stamina_items:
        shop_parts.append("⚡" + "/".join(f"{x['name']}×{x['num']}({x['price']}金+{x['ps']}体)" for x in stamina_items[:2]))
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
    shop_one_line = "🛒 商店: " + " | ".join(shop_parts)

    hud_free_tip = ("🎁 商店有 0金【" + " / ".join(x["name"] for x in free_items) + "】先领") if free_items else ""
    hud_shop_tip = ""
    rec_shop_ids = {int(it.get("id", 0)) for it in (recommended_shop_buys or [])}
    wk_gold_reserve, _ = get_weekday_gold_reserve(state)
    # 周日已过周六扭蛋，按留金进下周六所需底仓（除第3周海滩周一无比赛外，下周一固定+70金）折算
    if wk_day == 2 and wk_gold_reserve > 0 and not state.get("active_gold_task"):
        wk_gold_reserve = wk_gold_reserve if week_no == 3 else max(0, wk_gold_reserve - 70)
    for x in value_items[:2]:
        if (
            x.get("ev", 0) >= 26
            and gold >= x["price"]
            and x["name"] not in best_compact
            and (int(x.get("id", 0)) in rec_shop_ids or (gold - x["price"]) >= wk_gold_reserve)
        ):
            tag_s = f"·{x['tag']}" if x.get("tag") else ""
            hud_shop_tip = f"🛒 商店好货：{x['name']}({x['price']}金{tag_s})"
            break

    mate_line = ""
    lookahead_parts = [lookahead_notes[0]] if lookahead_notes else []
    if arch.get("note"):
        lookahead_parts.append(arch["note"])
    lookahead_line = " | ".join(lookahead_parts)

    # 任何情况下，只要当回合扭蛋池刷出 #82『笔记继承』彩蛋，都单独生成最高优先级警报（不受金币/首选/流派限制）
    note_egg_alert = None
    note_egg_items = [x for x in scored_gashapon if int(x.get("cfg_id", 0)) == 82]
    if note_egg_items:
        ne = note_egg_items[0]
        ne_price = int(ne.get("price", 120))
        ne_idx = int(ne.get("idx", 1))
        ne_can_buy = gold >= ne_price
        ne_short = max(0, ne_price - gold)
        if ne_can_buy:
            ne_text = f"🌈📜 彩蛋警报：扭蛋刷出【笔记继承】(#{ne_idx}·{ne_price}金，务必优先拿！)"
            ne_short_text = f"🌈扭蛋出笔记继承(#{ne_idx}·{ne_price}金)"
        else:
            ne_text = f"🌈📜 彩蛋警报：扭蛋刷出【笔记继承】(#{ne_idx}·需{ne_price}金，当前差{ne_short}金！)"
            ne_short_text = f"🌈扭蛋出笔记继承(差{ne_short}金)"
        note_egg_alert = {
            "idx": ne_idx,
            "cfg_id": 82,
            "price": ne_price,
            "can_buy": ne_can_buy,
            "short_gold": ne_short,
            "ev": float(ne.get("ev", 0.0)),
            "net_ev": float(ne.get("net_ev", 0.0)),
            "text": ne_text,
            "short_text": ne_short_text,
        }

    return {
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
        "has_weekend_train": has_weekend_train,
        "is_two_day_plan": bool(wk_day == 1 and not ctx.get("is_final_single_weekend", False)),
        "scored_sat_trains": scored_sat_trains,
        "best_train_opt": best_train_opt,
        "second_train_item": second_train_item,
        "best_outing_opt": best_outing_opt,
        "second_outing_opt": second_outing_opt,
        "best_act": best_act,
        "best_ev": best_ev,
        "best_compact": best_compact,
        "alt_compact": alt_compact,
        "alt_diff_ev": alt_diff_ev,
        "act_ev_map": act_ev_map,
        "recommended_shop_buys": recommended_shop_buys,
    }


def evaluate_weekend_and_shop(state: dict, strategy: dict):
    """
    动态评估周末全行动与商店寻优（严格拆分为 4 段纯函数流水线）：
    1. `_build_weekend_shop_optimizer`: 商店货架盘点与药水/投资/属性书寻优器
    2. `_build_weekend_action_candidates`: 候选动作生成（扭蛋 / 街机 / 打工 / 公园）
    3. `_solve_weekend_dp_routes`: 周六×周日双步 DP 与周日单步决策
    4. `_format_weekend_summary_and_badges`: 文案汇总、商店提示与角标返回载荷
    """
    """
    周末出行 (round_type = 2) 参谋（统一有效属性当量 EV + 商店道具机会成本 & 周日明牌期权联合 DP）：
    严格区分【周六（第1/2动，行动后扭蛋与街机会刷新，但商店货架周六➔周日不刷新）】与【周日（第2/2动，周末最后1动）】，
    结合当前器材熟练度缺口、下周必出事件（R10集训+30体、R24合宿+25体、R36许愿+40体、ID70/71器材三选一+40/+70体、决赛周2训/毕业周0训），
    对【周六动作 + 周日动作 + 商店买药/买熟练度/买设施书/买属性】统一计算包含机会成本 (Opportunity Cost) 的总 EV 并给出 Top 方案。
    """
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = state.get("gold", 0)
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    round_num = state.get("round", 1)
    wk_day = state.get("weekend_day", 1) or 1  # 1=周六(第1/2动), 2=周日(最后1动)

    sched_ctx = get_upcoming_schedule_context(state)
    arch = detect_lineup_archetype(state, strategy)
    arch_work_bonus = float(arch.get("work_ev_bonus", 0.0))
    arch_gasha_mult = float(arch.get("gasha_ev_mult", 1.0))
    arch_mg_mult = float(arch.get("minigame_ev_mult", 1.0))
    arch_shop_stat_buy = bool(arch.get("shop_stat_weekend_buy", False))
    week_no = sched_ctx["week_no"]
    next_week_trains = sched_ctx["next_week_trains"]
    lookahead_notes = sched_ctx["lookahead_notes"]
    is_final_single_weekend = next_week_trains == 0
    has_weekend_train = (
        bool(state.get("weekend_train"))
        and len(state.get("weekend_train_cmds") or []) == 6
        and (wk_day == 1 or (wk_day == 2 and not is_final_single_weekend))
    )
    if is_final_single_weekend:
        day_base = "周六(加训/外出·仅1动)" if has_weekend_train else "周六(仅1动·无周日)"
        day_tag = f"第{week_no}周(末周)·{day_base}"
    else:
        if wk_day == 1:
            day_base = "周六(1/2·可加训)" if has_weekend_train else "周六(1/2)"
        else:
            day_base = "周日(2/2·可加训)" if has_weekend_train else "周日(2/2)"
        day_tag = f"第{week_no}周·{day_base}"
    if arch.get("badge"):
        day_tag = f"{day_tag} · {arch['badge']}"
    cur_label = "周六" if wk_day == 1 else "周日"
    gold_keep_unit_ev = 0.0 if is_final_single_weekend else (0.36 if week_no <= 4 else 0.30)
    scored_sat_trains = (
        score_training_turn(state, state["weekend_train_cmds"], strategy)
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
        "has_weekend_train": has_weekend_train,
        "day_base": day_base,
        "day_tag": day_tag,
        "cur_label": cur_label,
        "gold_keep_unit_ev": gold_keep_unit_ev,
        "scored_sat_trains": scored_sat_trains,
    }
    shop_ctx = _build_weekend_shop_optimizer(state, strategy, ctx)
    cand_ctx = _build_weekend_action_candidates(state, strategy, ctx, shop_ctx)
    dp_res = _solve_weekend_dp_routes(state, strategy, ctx, shop_ctx, cand_ctx)
    return _format_weekend_summary_and_badges(state, ctx, shop_ctx, cand_ctx, dp_res)


def count_training_days_in_window(exp_round: int, duration_days: int, has_sat_train: bool = False) -> int:
    """
    计算在当前阶段回合 exp_round 买入持续 duration_days 天的商店 Buff 道具，
    实际能覆盖多少个真正的训练回合（含第1周周一 R01，自动扣除周日、后续周一比赛日、R10/R24固定事件日；百目鬼阵容计入周六加训日）。
    """
    if exp_round <= 0:
        return min(3, duration_days)
    cnt = 0
    for r in range(exp_round, min(50, exp_round + duration_days)):
        if r <= 42:
            day_idx = (r - 1) % 7  # 0=周一, 1=周二, 2=周三, 3=周四, 4=周五, 5=周六, 6=周日
            if (day_idx in (1, 2, 3, 4) or r in (1, 22)) and r not in (10, 24):
                cnt += 1
            elif has_sat_train and day_idx == 5:
                cnt += 1
        else:
            if r in (44, 46) or (has_sat_train and r == 48):
                cnt += 1
    return cnt


def get_crit_ready_equipment_count(state: dict) -> tuple[int, int]:
    """
    统计当前携带的「可暴击器材」中已达暴击门槛（熟练度 >= 70）的张数，以及已识别到的可暴击器材总数。
    返回 (crit_ready_cnt, tracked_cnt)。
    """
    sup_trammel = state.get("supactor_trammel") or {}
    if sup_trammel:
        tracked = [
            int(v)
            for cfg_id, v in sup_trammel.items()
            if int(cfg_id) not in NON_CRIT_EQUIPMENT_IDS
        ]
        return sum(1 for v in tracked if v >= 70), len(tracked)

    card_trammel = state.get("supactor_card_trammel") or {}
    card_to_cfg = state.get("supactor_card_to_cfg") or {}
    tracked = []
    for cid, v in card_trammel.items():
        cfg_id = int(card_to_cfg.get(cid, cid))
        if cfg_id not in NON_CRIT_EQUIPMENT_IDS:
            tracked.append(int(v))
    return sum(1 for v in tracked if v >= 70), len(tracked)


def eval_equip_boost_shop_advice(
    subcat: str,
    meta: dict,
    price: int,
    state: dict,
    scored_cmds: list,
    exp_r: int,
    day_idx: int,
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
    cov_trains = count_training_days_in_window(exp_r, days, has_sat_train=has_sat)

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
    gold_reserve, _ = get_weekday_gold_reserve(state)
    spendable_gold = gold - gold_reserve
    if spendable_gold < price or not has_crit_capable:
        return res

    # 周六加训日 (day_idx == 5) 必空转周日+周一2天，禁推多日 Buff；第1周周一 (exp_r == 1) 与第4周海边周一 (exp_r == 22) 无比赛直接训练，允许参与评估
    in_window = cov_trains >= 2 and day_idx != 5 and (exp_r in (1, 22) or day_idx in (1, 2, 3) or has_sat)
    if not in_window:
        if day_idx == 4 and not has_sat and crit_cnt >= 1:
            res["friday_trap"] = True
        return res

    if subcat == "equip_boost_ps":
        if ps >= 78 and (rainbow_cnt >= 1 or (gold_cnt >= 1 and panel_gain >= 36)):
            res["recommend"] = True
            if cov_trains < 3:
                res["level"] = "推荐"
            crit_pct = int(meta.get("crit_bonus_pct", 40) or 40)
            res["now_boost"] = max(6, int(round(panel_gain * (crit_pct * 0.0065))))
    elif subcat == "equip_boost_free":
        if crit_cnt >= 1:
            res["recommend"] = True
            crit_pct = int(meta.get("crit_bonus_pct", 20) or 20)
            res["now_boost"] = max(5, int(round(panel_gain * (crit_pct * 0.0065))))
    return res


def format_weekday_shop_tip(state: dict, best_ev: float = None, strategy: dict = None, scored_cmds: list = None):
    """在平时训练回合 (round_type = 1)，结合下一回合固定回体事件前瞻与商店0金福利/体力药/同心护符/器材指导教程/神之庇佑等道具生成参谋提醒。"""
    sched_ctx = get_upcoming_schedule_context(state)
    wk_heal_note = sched_ctx.get("weekday_heal_note", "")
    wk_next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r = sched_ctx.get("exp_round", state.get("exp_round", 1))
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1  # 1=周二, 2=周三, 3=周四, 4=周五

    store_items = [it for it in state.get("store_items", []) if it["num"] > 0]
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = state.get("gold", 0)
    active_states = state.get("active_states", set())
    state_rounds = state.get("state_rounds", {})

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    best_cmd = best_train["cmd"] if best_train else {}
    mate_cnt = best_cmd.get("mate_count", 0) + (1 if best_cmd.get("is_manager") else 0)
    mate_ids = best_cmd.get("mate_ids", [])
    lineup_all = set(state.get("teammate_char_ids", [])) | ({state["main_char_id"]} if state.get("main_char_id") else set())
    has_pull = (1046 in lineup_all) or (1035 in lineup_all) or (1046 in mate_ids) or (1035 in mate_ids)
    eff_mates_now = (mate_cnt + (0.9 if has_pull and best_cmd.get("mate_count", 0) < 4 else 0.0)) if mate_cnt > 0 else 0.0
    panel_gain = best_cmd.get("total_stat_gain", 0)
    max_top_fail = max(
        (x["cmd"].get("fail_rate", 0) for x in (scored_cmds or [])[:2] if x.get("idx", 0) != 0),
        default=0,
    )
    # 计算若使用【神之庇佑(1131/1132)】将全训练失败率强制归零后，能解封的最大潜能训练项
    best_safe_ev = max(
        (x["score"] for x in (scored_cmds or []) if (x.get("cmd") or {}).get("fail_rate", 0) <= 10),
        default=60.0,
    )
    best_zero_fail_unlock = None
    for x in (scored_cmds or []):
        if x.get("idx", 0) == 0:
            continue
        fr = x["cmd"].get("fail_rate", 0)
        if fr >= 12:
            # 直接读取未施加失败率惩罚前的真实 0% 失败率 EV（确保低体高危彩圈精准触发神之庇佑救场）
            zf_ev = round(float(x.get("raw_zero_fail_score", x["score"])), 1)
            if best_zero_fail_unlock is None or zf_ev > best_zero_fail_unlock["zf_ev"]:
                best_zero_fail_unlock = {
                    "name": x["name"],
                    "fail_rate": fr,
                    "zf_ev": zf_ev,
                    "net_gain": round(zf_ev - best_safe_ev, 1),
                }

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
        free_cnt = sum(1 for it in store_items if it["price"] == 0 or it["id"] in (1151, 1152))
        if free_cnt > 0:
            tips.append("🎁商店有0金免费道具未领")

        # 2. 望月/克拉丽丝精力被动门槛买药优先提醒 + 常规低体药水提醒（实机已证望月按训前精力判定，仅当回合已破线或真有失败风险时提示，绝不提前一回合误催）
        gold_reserve, reserve_reason = get_weekday_gold_reserve(state)
        spendable_gold = gold - gold_reserve
        ps_passive_info = calc_lineup_ps_passive_turn_ev(state, strategy)
        lineup_th = ps_passive_info["thresh"]
        th_lbl = ps_passive_info["label"]
        passive_char = ps_passive_info["char_name"]
        passive_loss = ps_passive_info["turn_loss_ev"]
        is_last_tr_tip = (exp_r >= 48) if has_doumeki_in_lineup(state) else (exp_r >= 46)

        passive_pot_prompted = False
        if lineup_th > 0 and not is_last_tr_tip and ps < lineup_th:
            pot_budget = spendable_gold if (max_top_fail < 8 and ps > 45) else gold
            pot = find_best_stamina_potion(store_items, pot_budget, ps, ps_cap, lineup_th, allow_gamble=False, state=state)
            if pot is None and pot_budget >= 20:
                pot = find_best_stamina_potion(store_items, pot_budget, ps, ps_cap, lineup_th, allow_gamble=True, state=state)
            if pot is not None:
                st_gain_str = f"🎲50%赌+{pot['max_ps']}/0体" if pot["is_gamble"] else f"+{pot['ps']}体"
                res_warn = f"·注意{reserve_reason}" if (gold - pot["price"]) < gold_reserve else ""
                tips.append(
                    f"⚡低于{th_lbl}！先买商店【{pot['name']}({st_gain_str}/{pot['price']}金{res_warn})】立刻激活{passive_char}被动(每训约+{passive_loss:.0f}EV)"
                )
                passive_pot_prompted = True

        if not passive_pot_prompted:
            low_ps_thresh = 50 if wk_next_heal >= 30 else 65
            need_low_pot = (max_top_fail >= 8 and ps <= low_ps_thresh) or (
                ps <= 45 and wk_next_heal < 30 and not is_last_tr_tip
            )
            if need_low_pot:
                pot_budget = gold if (max_top_fail >= 12 or ps <= 42) else spendable_gold
                best_pot = find_best_stamina_potion(store_items, pot_budget, ps, ps_cap, max(75, lineup_th), allow_gamble=True, state=state)
                if best_pot is not None:
                    st_gain_str = f"🎲50%赌+{best_pot['max_ps']}/0体" if best_pot["is_gamble"] else f"+{best_pot['ps']}体"
                    res_warn = f"·注意{reserve_reason}" if (gold - best_pot["price"]) < gold_reserve else ""
                    tips.append(f"⚡低体可先买商店【{best_pot['name']}({st_gain_str}/{best_pot['price']}金{res_warn})】防训练失败")

        # 3. 盘点商店中的持续回合增益 Buff（同心护符 / 训练教学 / 器材指导书 / 特训牛奶 / 神之庇佑）
        late_buff_warn = []
        for it in store_items:
            iid, price = it["id"], it["price"]
            meta = STORE_ITEM_CATALOG.get(iid)
            if not meta or meta.get("cat") != "buff":
                continue
            subcat = meta.get("subcat", "")
            sid = meta.get("state_id")
            days = meta.get("days", 3)
            if sid and sid in active_states:
                continue  # 同类状态已生效中，不重复推荐

            has_sat = has_doumeki_in_lineup(state)
            cov_trains = count_training_days_in_window(exp_r, days, has_sat_train=has_sat)

            if subcat == "teammate_emoji":  # 21010 同心护符 (5天全队友表情+5%)
                now_bonus = max(3, int(round(panel_gain * 0.05 * eff_mates_now * (1.25 if eff_mates_now >= 1.8 else 1.0)))) if eff_mates_now >= 1 else 0
                est_ev = now_bonus * 1.15 + max(0, cov_trains - 1) * 11.5
                if spendable_gold >= price and day_idx != 5:
                    if cov_trains >= 3 and (eff_mates_now >= 1 or gold >= 160):
                        now_s = f"，本训即+{now_bonus}属性" if now_bonus > 0 else ""
                        tips.append(f"🛒必买【🧧{meta['name']}({price}金)】(5天覆{cov_trains}训全队友表情+5%{now_s}/总约+{est_ev:.0f}EV)")
                    elif cov_trains >= 2 and (day_idx != 4 or has_sat) and eff_mates_now >= 1.8 and gold >= 150:
                        tips.append(f"🛒推荐买【🧧{meta['name']}({price}金)】(覆{cov_trains}训多人表情+5%，本训+{now_bonus}属性)")
                    elif day_idx == 4 and not has_sat:
                        late_buff_warn.append(f"⏳{meta['name']}周五买空转周末3天")
            elif subcat in ("equip_boost_ps", "equip_boost_free"):  # 20010/20020 训练教学、1181/1182 指导书（仅对金/彩暴击生效）
                eb = eval_equip_boost_shop_advice(subcat, meta, price, state, scored_cmds, exp_r, day_idx)
                if eb["recommend"]:
                    if subcat == "equip_boost_ps":
                        tips.append(
                            f"🛒{eb['level']}【{eb['icon']}{meta['name']}({price}金)】({days}天覆{eb['cov_trains']}训暴击加成，本训面板即+{eb['now_boost']})"
                        )
                    else:
                        tips.append(
                            f"🛒推荐买【{eb['icon']}{meta['name']}({price}金)】({days}天覆{eb['cov_trains']}训暴击+{eb['now_boost']}且不加耗体)"
                        )
                elif eb["friday_trap"]:
                    late_buff_warn.append(f"⏳{meta['name']}周五买空转周末")
            elif subcat == "ps_discount":  # 1191/1192 特训牛奶/牛奶+ (-40% / -60% 训练耗体；严保120金底仓，周五/周六不买，含第1周R01与海边周一R22)
                disc_pct = int(meta.get("discount_pct", 40) or 40)
                per_save = 13 if disc_pct >= 60 else 9
                if spendable_gold >= price and cov_trains >= 2 and (exp_r in (1, 22) or day_idx in (1, 2, 3)):
                    overflow_soon = wk_next_heal >= 30 and ps >= 110
                    lbl = "必买" if (disc_pct >= 60 and cov_trains >= 3 and not overflow_soon) else "高性价比"
                    tips.append(f"🛒{lbl}【🔥{meta['name']}({price}金)】(覆{cov_trains}训省{disc_pct}%体力≈+{cov_trains*per_save}体)")
            elif subcat == "zero_fail":  # 1131/1132 神之庇佑/庇佑+ (强制0%失败率)
                if gold >= price:
                    breaks_res = spendable_gold < price
                    if best_zero_fail_unlock and best_zero_fail_unlock["net_gain"] >= (45.0 if breaks_res else 35.0):
                        u = best_zero_fail_unlock
                        lbl = "可买" if breaks_res else "必买"
                        res_s = f"·注意{reserve_reason}" if breaks_res else ""
                        tips.append(
                            f"🛒{lbl}【🔰{meta['name']}({price}金{res_s})】(锁0%失败率解封【{u['name']}(EV:{u['zf_ev']:.0f})】，原失败{u['fail_rate']}%，净赚+{u['net_gain']:.0f}EV！)"
                        )
                    elif max_top_fail >= 12 and not breaks_res:
                        tips.append(f"🛒急救必买【🔰{meta['name']}({price}金)】(强制锁0%失败率，低体稳吃{max_top_fail}%高危训练！)")
                    elif day_idx == 4:
                        late_buff_warn.append(f"🚫{meta['name']}当前0%失败率勿买")

        if late_buff_warn and len(tips) < 3:
            tips.append(late_buff_warn[0])

        # 4. 全器材熟练度提升道具 (1113/1111/1112)：统一离散台阶 EV 与动态金币机会成本排序推荐
        bond_cands = []
        for it in store_items:
            if it["id"] in (1113, 1111, 1112) and gold >= it["price"]:
                adv = eval_shop_bond_buy_advice(it["id"], it["price"], state)
                if adv["recommend"]:
                    bond_cands.append((adv["net_ev"], it, adv))
        if bond_cands:
            bond_cands.sort(key=lambda x: -x[0])
            _, best_it, best_adv = bond_cands[0]
            best_b = best_adv["b_info"]
            meta = STORE_ITEM_CATALOG[best_it["id"]]
            if best_adv["level"] == "必买":
                tips.append(f"🔥商店【{meta['name']}({best_it['price']}金 EV:{best_b['ev']:.0f}·{best_b['tag']})】必买")
            else:
                tips.append(f"🔧商店【{meta['name']}({best_it['price']}金 EV:{best_b['ev']:.0f}·{best_b['tag']})】高性价比")
    return ("💡 " + " | ".join(tips)) if tips else ""


def format_weekday_hud_tips(state: dict, scored_cmds: list = None, include_shop: bool = True) -> list[str]:
    """
    为清爽版 HUD 底部提示栏提炼极简『防忘与行动提醒』（平时没事时不显示，仅在有回体节点/必买道具/0金福利时出现）。
    返回带 Pango 颜色标签的单行短句列表。
    """
    sched_ctx = get_upcoming_schedule_context(state)
    wk_heal_note = sched_ctx.get("weekday_heal_note", "")
    wk_next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r = sched_ctx.get("exp_round", state.get("exp_round", 1))
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1

    store_items = [it for it in state.get("store_items", []) if it["num"] > 0]
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = state.get("gold", 0)
    active_states = state.get("active_states", set())
    state_rounds = state.get("state_rounds", {})

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    best_cmd = best_train["cmd"] if best_train else {}
    mate_cnt = best_cmd.get("mate_count", 0) + (1 if best_cmd.get("is_manager") else 0)
    mate_ids = best_cmd.get("mate_ids", [])
    lineup_all = set(state.get("teammate_char_ids", [])) | ({state["main_char_id"]} if state.get("main_char_id") else set())
    has_pull = (1046 in lineup_all) or (1035 in lineup_all) or (1046 in mate_ids) or (1035 in mate_ids)
    eff_mates_now = (mate_cnt + (0.9 if has_pull and best_cmd.get("mate_count", 0) < 4 else 0.0)) if mate_cnt > 0 else 0.0
    max_top_fail = max(
        (x["cmd"].get("fail_rate", 0) for x in (scored_cmds or [])[:2] if x.get("idx", 0) != 0),
        default=0,
    )
    best_safe_ev = max(
        (x["score"] for x in (scored_cmds or []) if (x.get("cmd") or {}).get("fail_rate", 0) <= 10),
        default=60.0,
    )
    best_zero_fail_unlock = None
    for x in (scored_cmds or []):
        if x.get("idx", 0) == 0:
            continue
        fr = x["cmd"].get("fail_rate", 0)
        if fr >= 12:
            zf_ev = round(float(x.get("raw_zero_fail_score", x["score"])), 1)
            if best_zero_fail_unlock is None or zf_ev > best_zero_fail_unlock["zf_ev"]:
                best_zero_fail_unlock = {
                    "name": x["name"],
                    "fail_rate": fr,
                    "zf_ev": zf_ev,
                    "net_gain": round(zf_ev - best_safe_ev, 1),
                }

    hud_lines = []

    # 第 1 类：赛程固定回体 / 哨子排队回体前瞻 + 当前激活 Buff 剩余天数（合并为 1 行清爽状态提示）
    status_parts = []
    if wk_heal_note:
        status_parts.append(f"<span foreground='#fcd34d' weight='bold'>{html.escape(wk_heal_note)}</span>")
    active_buff_tags = []
    for sid, bmeta in SHOP_BUFF_STATE_META.items():
        if sid in active_states:
            rem_d = state_rounds.get(sid)
            d_str = f"{rem_d}天" if rem_d else ""
            active_buff_tags.append(f"{bmeta['short']}{d_str}")
    if active_buff_tags:
        status_parts.append(f"<span foreground='#93c5fd'>{' / '.join(html.escape(t) for t in active_buff_tags)}</span>")
    if status_parts:
        hud_lines.append("  ·  ".join(status_parts))

    # 第 2 类：商店关键时机提醒（0金白嫖 / 低体急救药 / 高收益 Buff / 哨子冲线熟练度）
    shop_alerts = []
    if include_shop and store_items:
        free_cnt = sum(1 for it in store_items if it["price"] == 0 or it["id"] in (1151, 1152))
        if free_cnt > 0:
            shop_alerts.append("🎁 商店有 0金免费道具")

        gold_reserve, reserve_reason = get_weekday_gold_reserve(state)
        spendable_gold = gold - gold_reserve
        ps_passive_info = calc_lineup_ps_passive_turn_ev(state)
        lineup_th = ps_passive_info["thresh"]
        passive_char = ps_passive_info["char_name"]
        passive_loss = ps_passive_info["turn_loss_ev"]
        is_last_tr_hud = (exp_r >= 48) if has_doumeki_in_lineup(state) else (exp_r >= 46)
        passive_hud_added = False
        if lineup_th > 0 and not is_last_tr_hud and ps < lineup_th:
            pot_budget = spendable_gold if (max_top_fail < 8 and ps > 45) else gold
            pot = find_best_stamina_potion(store_items, pot_budget, ps, ps_cap, lineup_th, allow_gamble=False, state=state)
            if pot is None and pot_budget >= 20:
                pot = find_best_stamina_potion(store_items, pot_budget, ps, ps_cap, lineup_th, allow_gamble=True, state=state)
            if pot is not None:
                st_gain_str = f"赌+{pot['max_ps']}体" if pot["is_gamble"] else f"+{pot['ps']}体"
                res_warn = f"·留{gold_reserve}金" if (gold - pot["price"]) < gold_reserve else ""
                shop_alerts.append(
                    f"⚡ 先买【{pot['name']}({st_gain_str}/{pot['price']}金{res_warn})】保{passive_char}{lineup_th}体(+{passive_loss:.0f}EV/训)"
                )
                passive_hud_added = True

        if not passive_hud_added:
            low_ps_thresh = 50 if wk_next_heal >= 30 else 65
            need_low_pot = (max_top_fail >= 8 and ps <= low_ps_thresh) or (
                ps <= 45 and wk_next_heal < 30 and not is_last_tr_hud
            )
            if need_low_pot:
                pot_budget = gold if (max_top_fail >= 12 or ps <= 42) else spendable_gold
                best_pot = find_best_stamina_potion(
                    store_items, pot_budget, ps, ps_cap, max(75, lineup_th), allow_gamble=True, state=state
                )
                if best_pot is not None:
                    st_gain_str = f"赌+{best_pot['max_ps']}体" if best_pot["is_gamble"] else f"+{best_pot['ps']}体"
                    res_warn = f"·留{gold_reserve}金" if (gold - best_pot["price"]) < gold_reserve else ""
                    shop_alerts.append(f"⚡ 低体可买 {best_pot['name']}({st_gain_str}/{best_pot['price']}金{res_warn})")

        friday_buff_trap = False
        for it in store_items:
            iid, price = it["id"], it["price"]
            meta = STORE_ITEM_CATALOG.get(iid)
            if not meta or meta.get("cat") != "buff" or gold < price:
                continue
            subcat = meta.get("subcat", "")
            sid = meta.get("state_id")
            days = meta.get("days", 3)
            if sid and sid in active_states:
                continue
            has_sat = has_doumeki_in_lineup(state)
            cov_trains = count_training_days_in_window(exp_r, days, has_sat_train=has_sat)
            if subcat == "teammate_emoji":
                if spendable_gold >= price and day_idx != 5:
                    if cov_trains >= 3 and (eff_mates_now >= 1 or gold >= 160):
                        shop_alerts.append(f"🛒 必买【{meta['name']} {price}金】覆{cov_trains}训")
                    elif cov_trains >= 2 and (day_idx != 4 or has_sat) and eff_mates_now >= 1.8 and gold >= 150:
                        shop_alerts.append(f"🛒 推荐【{meta['name']} {price}金】覆{cov_trains}训")
                    elif day_idx == 4 and not has_sat:
                        friday_buff_trap = True
            elif subcat in ("equip_boost_ps", "equip_boost_free"):
                eb = eval_equip_boost_shop_advice(subcat, meta, price, state, scored_cmds, exp_r, day_idx)
                if eb["recommend"]:
                    shop_alerts.append(f"🛒 {eb['level']}【{meta['name']} {price}金】覆{eb['cov_trains']}训")
                elif eb["friday_trap"]:
                    friday_buff_trap = True
            elif subcat == "ps_discount":
                disc_pct = int(meta.get("discount_pct", 40) or 40)
                if spendable_gold >= price and cov_trains >= 2 and (exp_r in (1, 22) or day_idx in (1, 2, 3)):
                    overflow_soon = wk_next_heal >= 30 and ps >= 110
                    lbl = "必买" if (disc_pct >= 60 and cov_trains >= 3 and not overflow_soon) else "推荐"
                    shop_alerts.append(f"🛒 {lbl}【{meta['name']} {price}金】省体{disc_pct}%覆{cov_trains}训")
            elif subcat == "zero_fail":
                breaks_res = spendable_gold < price
                if best_zero_fail_unlock and best_zero_fail_unlock["net_gain"] >= (45.0 if breaks_res else 35.0):
                    u = best_zero_fail_unlock
                    lbl = "可买" if breaks_res else "必买"
                    shop_alerts.append(f"🛒 {lbl}【{meta['name']} {price}金】锁0%救{u['name']}")
                elif max_top_fail >= 12 and not breaks_res:
                    shop_alerts.append(f"🛒 急救【{meta['name']} {price}金】锁0%失败")

        bond_cands = []
        for it in store_items:
            if it["id"] in (1113, 1111, 1112) and gold >= it["price"]:
                adv = eval_shop_bond_buy_advice(it["id"], it["price"], state)
                if adv["recommend"]:
                    bond_cands.append((adv["net_ev"], it, adv))
        if bond_cands:
            bond_cands.sort(key=lambda x: -x[0])
            _, best_it, best_adv = bond_cands[0]
            best_b = best_adv["b_info"]
            meta = STORE_ITEM_CATALOG[best_it["id"]]
            icon = "🔥" if best_adv["level"] == "必买" else "🔧"
            shop_alerts.append(f"{icon} 商店【{meta['name']} {best_it['price']}金】({best_b['tag']})")

        if not shop_alerts and friday_buff_trap:
            shop_alerts.append("⏳ 周五勿买多日Buff(周末空转)")

    if shop_alerts:
        hud_lines.append(
            "<span foreground='#7dd3fc'>" + "  ·  ".join(html.escape(a) for a in shop_alerts) + "</span>"
        )

    return hud_lines


def extract_weekday_shop_badge(state: dict, scored_cmds: list = None) -> str:
    """
    提取右上角独立「商店提示微窗」的好货摘要（按买药/商店/免费独立分轨保留，无必买/高优道具时返回空串，绝不误报打扰）。
    包含：0金免费领、望月/克拉丽丝体力线前置买药（仅当回合已破线）、常规低体买药、必买/推荐 Buff、冲哨/满彩熟练度与特调饮+。
    """
    store_items = [it for it in state.get("store_items", []) if it.get("num", 0) > 0]
    if not store_items:
        return ""

    alerts: list[str] = []
    if any(it["price"] == 0 or it["id"] in (1151, 1152) for it in store_items):
        alerts.append("🎁 0金免费领")

    sched_ctx = get_upcoming_schedule_context(state)
    wk_next_heal = sched_ctx.get("weekday_next_turn_heal", 0)
    exp_r = sched_ctx.get("exp_round", state.get("exp_round", 1))
    day_idx = (exp_r - 1) % 7 if exp_r > 0 else 1
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    gold = state.get("gold", 0)
    active_states = state.get("active_states", set())

    best_train = next((x for x in (scored_cmds or []) if x.get("idx", 0) != 0), None)
    best_cmd = best_train["cmd"] if best_train else {}
    best_ps_cost = int(best_cmd.get("ps", 0) or 0)
    mate_cnt = best_cmd.get("mate_count", 0) + (1 if best_cmd.get("is_manager") else 0)
    mate_ids = best_cmd.get("mate_ids", [])
    lineup_all = set(state.get("teammate_char_ids", [])) | (
        {state["main_char_id"]} if state.get("main_char_id") else set()
    )
    has_pull = (1046 in lineup_all) or (1035 in lineup_all) or (1046 in mate_ids) or (1035 in mate_ids)
    eff_mates_now = (mate_cnt + (0.9 if has_pull and best_cmd.get("mate_count", 0) < 4 else 0.0)) if mate_cnt > 0 else 0.0
    max_top_fail = max(
        (x["cmd"].get("fail_rate", 0) for x in (scored_cmds or [])[:2] if x.get("idx", 0) != 0),
        default=0,
    )
    best_safe_ev = max(
        (x["score"] for x in (scored_cmds or []) if (x.get("cmd") or {}).get("fail_rate", 0) <= 10),
        default=60.0,
    )
    best_zf_gain = 0.0
    for x in (scored_cmds or []):
        if x.get("idx", 0) != 0 and x["cmd"].get("fail_rate", 0) >= 12:
            zf_ev = float(x.get("raw_zero_fail_score", x["score"]))
            best_zf_gain = max(best_zf_gain, zf_ev - best_safe_ev)

    # 1. 望月/克拉丽丝精力被动门槛前置买药预警（实机已证按训前精力判定，仅当回合已真正破线时提示，绝不提前一回合误催；兼顾120金底仓）
    gold_reserve, _ = get_weekday_gold_reserve(state)
    spendable_gold = gold - gold_reserve
    ps_passive_info = calc_lineup_ps_passive_turn_ev(state)
    lineup_th = ps_passive_info["thresh"]
    passive_char = ps_passive_info["char_name"]
    has_sat_train_badge = has_doumeki_in_lineup(state)
    is_last_tr_badge = (exp_r >= 48) if has_sat_train_badge else (exp_r >= 46)
    passive_pot_added = False
    if lineup_th > 0 and not is_last_tr_badge and ps < lineup_th:
        pot_budget = spendable_gold if (max_top_fail < 8 and ps > 45) else gold
        pot = find_best_stamina_potion(store_items, pot_budget, ps, ps_cap, lineup_th, allow_gamble=False, state=state)
        if pot is None and pot_budget >= 20:
            pot = find_best_stamina_potion(store_items, pot_budget, ps, ps_cap, lineup_th, allow_gamble=True, state=state)
        if pot is not None:
            alerts.append(f"⚡ 买{pot['name'][:6]}({pot['price']}金)保{passive_char}{lineup_th}体")
            passive_pot_added = True

    # 2. 常规低体买药预警（仅当回合有真实失败率或当前已严重低体 <=45 时提示）
    if not passive_pot_added:
        low_ps_thresh = 50 if wk_next_heal >= 30 else 65
        need_low_pot = (max_top_fail >= 8 and ps <= low_ps_thresh) or (
            ps <= 45 and wk_next_heal < 30 and not is_last_tr_badge
        )
        if need_low_pot:
            pot_budget = gold if (max_top_fail >= 12 or ps <= 42) else spendable_gold
            pot = find_best_stamina_potion(store_items, pot_budget, ps, ps_cap, max(75, lineup_th), allow_gamble=True, state=state)
            if pot is not None:
                alerts.append(f"🛒 低体买{pot['name'][:6]}({pot['price']}金)")

    # 3. 必买/高优持续 Buff（严守120金底仓与650金任务；周六加训禁买多日Buff；特训牛奶禁周五/周六；不设总条数截断，条件成立全部保留）
    has_sat = has_doumeki_in_lineup(state)
    for it in store_items:
        iid, price = it["id"], it["price"]
        meta = STORE_ITEM_CATALOG.get(iid)
        if not meta or meta.get("cat") != "buff" or gold < price:
            continue
        sid = meta.get("state_id")
        if sid and sid in active_states:
            continue
        subcat = meta.get("subcat", "")
        days = meta.get("days", 3)
        cov_trains = count_training_days_in_window(exp_r, days, has_sat_train=has_sat)
        if subcat == "zero_fail":
            breaks_res = spendable_gold < price
            if best_zf_gain >= (45.0 if breaks_res else 35.0):
                lbl = "可买" if breaks_res else "必买"
                alerts.append(f"🛒 {lbl}{meta['name']}")
            elif max_top_fail >= 12 and not breaks_res:
                alerts.append(f"🛒 急救{meta['name']}")
        elif subcat == "teammate_emoji" and spendable_gold >= price and day_idx != 5 and (
            (cov_trains >= 3 and (eff_mates_now >= 1 or gold >= 160))
            or (cov_trains >= 2 and (day_idx != 4 or has_sat) and eff_mates_now >= 1.8 and gold >= 150)
        ):
            alerts.append(f"🛒 必买{meta['name']}")
        elif subcat in ("equip_boost_ps", "equip_boost_free"):
            eb = eval_equip_boost_shop_advice(subcat, meta, price, state, scored_cmds, exp_r, day_idx)
            if eb["recommend"]:
                alerts.append(f"🛒 {eb['level']}{meta['name']}")
        elif subcat == "ps_discount" and spendable_gold >= price and cov_trains >= 2 and (exp_r in (1, 22) or day_idx in (1, 2, 3)):
            disc_pct = int(meta.get("discount_pct", 40) or 40)
            overflow_soon = wk_next_heal >= 30 and ps >= 110
            lbl = "必买" if (disc_pct >= 60 and cov_trains >= 3 and not overflow_soon) else "推荐"
            alerts.append(f"🛒 {lbl}{meta['name']}")

    # 4. 冲哨/满彩全器材熟练度道具（不设总条数截断，与免费/买药/Buff 各自独立保留）
    bond_cands = []
    for it in store_items:
        if it["id"] in (1113, 1111, 1112) and gold >= it["price"]:
            adv = eval_shop_bond_buy_advice(it["id"], it["price"], state)
            if adv["recommend"]:
                bond_cands.append((adv["net_ev"], it))
    if bond_cands:
        bond_cands.sort(key=lambda x: -x[0])
        best_it = bond_cands[0][1]
        alerts.append(f"🛒 {STORE_ITEM_CATALOG[best_it['id']]['name'][:6]}({best_it['price']}金)")

    return " · ".join(alerts)


# 公开符号别名（供同仓模块与门面无私有导入引用）
infer_event_branches = _infer_event_branches
resolve_effective_focus_levels = _resolve_effective_focus_levels
facility_stat_cap_room_factor = _facility_stat_cap_room_factor
count_maxed_crit_cards = _count_maxed_crit_cards
eval_single_card_trammel_gain_ev = _eval_single_card_trammel_gain_ev
calc_early_flat_stat_scale = _calc_early_flat_stat_scale
