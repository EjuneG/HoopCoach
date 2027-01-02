#!/usr/bin/env python3
"""
ev/events.py — 剧情事件分支推断与含商店免费银行/货架折算的选项 EV 评估（DAG L5）。
"""

from __future__ import annotations

import json
import math
import re
from typing import Optional

import crowd_dict
from coach_catalogs import (
    BLIZZARD_LAMP_EQUIP_ID,
    NON_CRIT_EQUIPMENT_IDS,
    STAT_NAMES,
    get_active_focus,
    get_char_rec_stats,
    get_equip_pref_stat,
    get_equip_pref_stat_by_name,
    get_whistle_awake_level,
)
from edu_state_machine import get_ps_max, infer_exp_round, is_blizzard_chapter

from .constants import (
    BLIZZARD_BOSS_GOLD_GIFT_IDS,
    SHIRAKAMI_GOLD_GIFT_GOLD,
    SHIRAKAMI_GOLD_GIFT_IDS,
)
from .primitives import (
    blizzard_camp_lv3_fri_heal,
    calc_raw_cap_headroom,
    calc_stat_gain_ev,
    estimate_shop_window_stamina_room,
    eval_bank_extended_stamina_potential,
    get_active_gold_hold_task,
    get_days_until_shop_refresh,
    get_remaining_trains,
    get_store_item_meta,
    get_store_potion_effective_ps,
    get_weekday_supply_vps_scale,
    has_next_week_note_egg_window,
    is_blizzard_wish_gated,
    is_store_item_buyable,
    softplus,
)
from .strategy import (
    fast_strategy_archetype,
    get_passive_sat_allowance,
    get_weekday_gold_reserve,
    resolve_turn_strategy,
)
from .facility import calc_shop_facility_item_ev
from .run_pace import calc_cap_gain_ev_single
from .stamina import (
    calc_stamina_potential_delta,
    get_stamina_unit_ev,
    resolve_stamina_potential_curve,
)
from .keep_gold import calc_keep_gold_ev
from .shop_core import (
    calc_shop_bond_item_ev,
    calc_shop_stat_item_ev,
    get_stamina_potion_meta,
    is_shirakami_special_store_item,
    is_store_item_arashiyama_restockable,
)
from .shop_advice import (
    calc_blizzard_heavy_work_weekend_step_profile,
    calc_blizzard_weekday_work_ps_potential_delta,
)


def classify_shared_story_event(ev_id: str, ev_name: str, state: dict = None) -> Optional[str]:
    """
    将剧情事件统一归类到「通用日程/事件模板」或「角色专属心愿链」：
    - 优先级 1：全角色完全一致的固定日程/通用技能事件（R10 集训/圣诞 "camp_r10"、
                R36 许愿 "wish_r36"、角色/经理技能事件 "skill_event"、雪原抗寒 "blizzard_skill_event"），
                必须先于 910xxxx 心愿兜底判定，防止新角色编入 910xxxx 号段的 R10/R30 固定事件（如 9104720 日向巡圣诞事件）被截胡；
    - 优先级 2：91xxxx / 910xxxx 角色专属心愿链 ("char_wish")；
    - 优先级 3：全角色统一结构的通用事件模板（加练事件 "extra_train"、普通训练失败 "train_fail"、器材冒头事件 "equip_burst"、球星卡日常 "card_daily"）。
    """
    eid_str = str(ev_id or "").strip()
    eid_num = int(eid_str) if eid_str.isdigit() else 0
    ename = str(ev_name or "")

    # 1. R10 集训/圣诞三选一（全角色固定 R10 出现，奖励结构一致：随机2项属性各+10 / 回体+30 / 金币+30；
    #    部分新角色如 5200290 岚山吟子圣诞事件、9104720 日向巡圣诞事件采用圣诞主题文案）
    if (
        "集训" in ename
        or "圣诞事件" in ename
        or (81001 <= eid_num <= 81034)
        or eid_num in (5200182, 5200186, 5200290, 9104720)
    ):
        return "camp_r10"

    # 2. R36/R30 许愿/新年三选一（全角色固定出现，奖励统一为 双推荐+20 / +40体 / +50金；
    #    部分新角色如 9104722 日向巡新年事件采用新年主题文案；雪原新角色/剧本段延伸至 81074~81120+）
    if (
        "许愿" in ename
        or "新年事件" in ename
        or (81035 <= eid_num <= 81120)
        or eid_num in (5200190, 5200192, 9104722)
    ):
        return "wish_r36"

    # 3. 角色/经理技能事件（统一 1=婉拒+10体 / 2=答应得随机比赛技能）
    if "技能事件" in ename or (5300220 <= eid_num <= 5300299):
        return "skill_event"

    # 3.5 雪原剧本抗寒技能事件《雪原的历练》（大师 ch6 第 6 周 R39 二选一：1=恢复精力 / 2=转盘必得「踏雪游龙」）
    # 实机 6/6 日志核验 6103208 (episode=6103204) 与 6103233 (episode=6103205)，其余暴风雪通关组合共用同事件名
    if ("雪原的历练" in ename) or (eid_num in (6103208, 6103233)):
        return "blizzard_skill_event"

    # 4. 角色专属心愿剧情链（91xxxx / 910xxxx）：不同角色差异化核心，严禁与普通加练/器材混淆
    if (910000 <= eid_num <= 919999) or (9100000 <= eid_num <= 9199999):
        return "char_wish"

    # 5. 普通「训练失败」事件（全角色统一结构，不含「训练大失败」）：
    # 实机跨 5 角色 10/10 样本：选项 1 稳回精力 +10；
    # 实机跨 5 角色 4 条非零样本（2 胜 +20 [eff=3] / 2 负 -20,-10 [eff=2]）：选项 2 概率多回精力 / 失败扣精力。
    # 注意：「训练大失败」（如 5300212 选项 1 仅 +5）数值不同，不混入本模板。
    if "训练失败" in ename and "大失败" not in ename:
        return "train_fail"

    # 5.5 加练事件（注意：老角色多为 1=婉拒+10体/2=陪练，20090+ 新角色部分反序，由对偶补全保序）
    if "加练事件" in ename or ("失败" not in ename and ((15000 <= eid_num <= 15099) or (20080 <= eid_num <= 20150))):
        return "extra_train"

    # 6. 器材冒头事件（除口哨/薪火之灯等熟练度三选一外，凡带选项的器材事件均为 1=获得属性 / 2=获得属性上限）
    if (
        "熟练度" not in ename
        and eid_num not in (70, 71, 6101001, 6101002, 6101003, 6101004, 6101005, 6101006)
        and (
            (11000000 <= eid_num <= 39999999)
            or bool(re.search(r"[·・][一二三四五1-5]$", ename.strip()))
            or ("一砖入魂" in ename)
            or ("起跳之星" in ename)
            or (get_equip_pref_stat_by_name(ename) > 0)
            or (
                eid_num >= 10000000
                and isinstance(state, dict)
                and (eid_num // 1000) not in NON_CRIT_EQUIPMENT_IDS
                and (eid_num // 1000) != BLIZZARD_LAMP_EQUIP_ID
                and (
                    (eid_num // 1000) in (state.get("supactor_trammel") or {})
                    or (eid_num // 1000) in (state.get("supactor_card_to_cfg") or {}).values()
                )
            )
        )
    ):
        return "equip_burst"

    # 7. 日常球星卡训练事件（100001..199999 或日志 event_source_data.source_type=13）
    if (100001 <= eid_num <= 199999) or (
        isinstance(state, dict) and int(state.get("cur_story_source_type") or 0) == 13
    ):
        return "card_daily"

    return None


def _normalize_crowd_event_branches(raw_entry: Optional[dict]) -> dict:
    """将 crowd_dict event_choices（verified_overrides / overlay）条目规整为 infer_event_branches 兼容字典。"""
    if not isinstance(raw_entry, dict):
        return {}
    raw_branches = raw_entry.get("branches")
    if not isinstance(raw_branches, dict):
        return {}
    out: dict[str, dict] = {}
    for bk, bv in raw_branches.items():
        if not isinstance(bv, dict):
            continue
        b_key = str(bk).strip()
        if not b_key.isdigit():
            continue
        props_clean = {}
        for pk, pv in (bv.get("props") or {}).items():
            if str(pk).isdigit() and int(pv or 0) != 0:
                props_clean[str(int(pk))] = int(pv)
        max_props_clean = {}
        for mk, mv in (bv.get("max_props") or {}).items():
            if str(mk).isdigit() and int(mv or 0) != 0:
                max_props_clean[str(int(mk))] = int(mv)
        norm: dict = {
            "count": 1,
            "effect_id": None,
            "ps": int(bv.get("ps", 0) or 0),
            "coins": int(bv.get("coins", 0) or 0),
            "props": props_clean,
            "max_props": max_props_clean,
            "_from_crowd_overlay": True,
        }
        lbl = str(bv.get("label") or "").strip()
        if lbl:
            norm["label"] = lbl
        out[b_key] = norm
    return out


def infer_event_branches(ev_id: str, ev_name: str, event_db: dict, state: dict = None) -> dict:
    """获取或按通用模板 / 事件 ID 段 / 实时白底胶囊 OCR / crowd_dict 词典自动推导事件各选项的基础属性/精力/金币/上限收益结构。"""
    eid_num = int(ev_id) if str(ev_id).isdigit() else 0

    # 优先采用当次高置信实拍白底胶囊 OCR 结果（可精准反映本号球星卡升级档位与任意新卡排布/反序）
    sv_ocr = state.get("story_visual_ocr") if isinstance(state, dict) else None
    if (
        isinstance(sv_ocr, dict)
        and sv_ocr.get("ok")
        and str(sv_ocr.get("ev_id") or "") == str(ev_id)
        and isinstance(sv_ocr.get("branches"), dict)
        and len(sv_ocr["branches"]) >= 2
    ):
        return {str(k): dict(v) for k, v in sv_ocr["branches"].items() if isinstance(v, dict)}

    existing = json.loads(json.dumps(event_db.get(str(ev_id), {}).get("branches", {})))

    # 消费 crowd_dict 缓存中的 event_choices，严格保证四层优先级：
    # verified_overrides > 静态 data/event_choices.json > 云端 overlay.event_choices > 本地 event_choices.local.json
    if eid_num > 0:
        try:
            ov_ev = crowd_dict.lookup_overlay_event_choice(eid_num)
            if isinstance(ov_ev, dict):
                ov_branches = _normalize_crowd_event_branches(ov_ev)
                for bk, bv in ov_branches.items():
                    br_num = int(bk) if str(bk).isdigit() else None
                    if bk not in existing or (
                        br_num is not None and not crowd_dict.is_known_static_event_choice(eid_num, br_num)
                    ):
                        existing[bk] = bv
        except Exception:
            pass
        try:
            vo_ev = crowd_dict.lookup_verified_override("event_choices", eid_num)
            if isinstance(vo_ev, dict):
                vo_branches = _normalize_crowd_event_branches(vo_ev)
                for bk, bv in vo_branches.items():
                    existing[bk] = bv
        except Exception:
            pass

    shared_kind = classify_shared_story_event(str(ev_id), ev_name, state=state)

    if shared_kind == "camp_r10":
        # 实证修正 (2026-12-25 16:56 实机日志 81001 澪奈集训事件 b1 实锤)：
        # 选1严格 0 耗体 (ps 112→112)，直接给予随机 2 项属性各 +10（实测 104体能592→602 / 105运控426→436，共+20，rank+20）；
        # 旧版 ps=-20 / est_stat_ev=32.0 源自早期 81005 单次训练扣体串台脏样本，现已彻底纠偏。
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 0
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"]["random_prop"] = 10
        existing["1"]["random_prop_count"] = 2
        existing["1"].pop("random_rec_prop", None)
        existing["1"].pop("est_stat_ev", None)
        existing["1"]["label"] = "选项1(随机2项属性各+10)"

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 30, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = 30
        existing["2"]["coins"] = 0
        existing["2"]["props"] = {}
        existing["2"]["max_props"] = {}
        existing["2"].pop("random_prop", None)
        existing["2"].pop("random_prop_count", None)
        existing["2"].pop("est_stat_ev", None)
        existing["2"]["label"] = "选项2(回体⚡+30)"

        # 实证修正：26/26局日志证实 R36『许愿事件』为第6周周一 100% 必出固定事件（即使 R10 集训选2回+30体也必出许愿），选3不再虚增开启许愿的 chain_ev
        existing.setdefault("3", {"count": 0, "effect_id": None, "ps": 0, "coins": 30, "props": {}, "max_props": {}})
        existing["3"]["ps"] = 0
        existing["3"]["coins"] = 30
        existing["3"]["props"] = {}
        existing["3"]["max_props"] = {}
        existing["3"].pop("chain_ev", None)
        existing["3"].pop("random_prop", None)
        existing["3"].pop("random_prop_count", None)
        existing["3"].pop("est_stat_ev", None)
        existing["3"]["label"] = "选项3(金币💰+30)"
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
        existing["1"].pop("must_pick_skill", None)

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].update({
            "ps": 0,
            "coins": 0,
            "props": {},
            "max_props": {},
            "est_stat_ev": 80.0,
            "must_pick_skill": True,
            "label": "选项2(临时改练法·获得随机比赛技能)" if is_mgr_skill else "选项2(热情答应·获得随机比赛技能)",
        })
    elif shared_kind == "blizzard_skill_event":
        # 雪原大师模式第 6 周(R39)《雪原的历练》二选一（6/6 实机日志证实 branch_idx=2 触发转盘发放抗寒技能 5000042/5000043）：
        # 选项 1 = 恢复精力（保留本地实测回体值，未观测时按基线 +10 估价）；
        # 选项 2 = 转盘必得抗寒技能「踏雪游龙」（剧本核心，must_pick_skill=True 无论精力多低恒排第一位）。
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        obs_ps = int(existing["1"].get("ps") or 0)
        existing["1"].update({
            "ps": obs_ps if obs_ps > 0 else 10,
            "coins": 0,
            "props": {},
            "max_props": {},
            "label": f"选项1(恢复精力·⚡+{obs_ps})" if obs_ps > 0 else "选项1(恢复精力)",
        })
        existing["1"].pop("est_stat_ev", None)
        existing["1"].pop("must_pick_skill", None)

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].update({
            "ps": 0,
            "coins": 0,
            "props": {},
            "max_props": {},
            "est_stat_ev": 120.0,
            "must_pick_skill": True,
            "label": "选项2(剧本抗寒技能·踏雪游龙)",
        })
    elif shared_kind == "train_fail":
        # 普通「训练失败」通用双分支（跨 150xx / 5200xxx / 5300xxx 全号段 11 事件 0 反序）：
        # - 选项 1（稳健）：跨 5 角色 10/10 实测严格为 ⚡精力+10（无属性/金币）；
        # - 选项 2（概率搏命）：跨 5 角色 4 条非零样本 2 胜(+20, eff=3) / 2 负(-20, eff=2; -10)，
        #   采用实测中值先验 win_rate=0.50 (+20 / -20) 估价并标记 prob_unverified=True，
        #   避免单次成功样本（如 15005/15038）污染成必回 +20 误导低体赌命；保留既有 count 统计。
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({
            "ps": 10,
            "coins": 0,
            "props": {},
            "max_props": {},
            "label": "选项1(稳健回体·⚡+10)",
        })
        existing["1"].pop("win_rate", None)
        existing["1"].pop("fail_ps", None)
        existing["1"].pop("prob_unverified", None)
        existing["1"].pop("est_stat_ev", None)

        existing.setdefault("2", {"count": 0, "effect_id": None, "ps": 20, "coins": 0, "props": {}, "max_props": {}})
        existing["2"].update({
            "ps": 20,
            "coins": 0,
            "props": {},
            "max_props": {},
            "win_rate": 0.50,
            "fail_ps": -20,
            "prob_unverified": True,
            "label": "选项2(概率⚡+20 / 失败⚡-20)",
        })
        existing["2"].pop("est_stat_ev", None)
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
                "est_stat_ev": 8.0,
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
                    "est_stat_ev": 8.0,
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
                    "est_stat_ev": 8.0,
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
                    br["est_stat_ev"] = 8.0
                if not br.get("label"):
                    br["label"] = f"选项{bk}(陪同加练·💪属性+5~10+队友成长)"
    elif shared_kind == "equip_burst":
        # 器材冒头二选一（全器材通用规律：1=获得属性 / 2=获得属性上限；支持单属性、双属性及未入库新器材）
        def _clean_stat_dict(raw_map: dict) -> dict[str, int]:
            out: dict[str, int] = {}
            for k_s, v_n in (raw_map or {}).items():
                if str(k_s).isdigit() and int(v_n or 0) > 0:
                    out[str(k_s)] = int(v_n)
            return out

        def _format_stat_label(stat_map: dict[str, int], suffix: str) -> str:
            items = sorted(stat_map.items(), key=lambda kv: int(kv[0]))
            if len(items) == 1:
                sk, sv = items[0]
                return f"获得{STAT_NAMES.get(int(sk), sk)}{suffix}+{sv}"
            names_join = "/".join(STAT_NAMES.get(int(sk), sk) for sk, _ in items)
            return f"获得{names_join}{suffix}"

        b1_obs_props = _clean_stat_dict((existing.get("1") or {}).get("props") or {})
        b2_obs_max = _clean_stat_dict((existing.get("2") or {}).get("max_props") or {})

        inferred_stat_k = None
        if not b1_obs_props and not b2_obs_max:
            # 优先按事件名匹配器材（因早期起跳之星/千金一掷/神谕之牌共用 310030xx 前缀，不可直接按 //1000 误判为一砖入魂）
            st_by_name = get_equip_pref_stat_by_name(str(ev_name or ""))
            if st_by_name:
                inferred_stat_k = str(st_by_name)
            elif "一砖入魂" in str(ev_name or "") or (str(ev_id).startswith("3100301") and eid_num <= 31003012):
                inferred_stat_k = "101"
            elif "起跳之星" in str(ev_name or "") or eid_num == 31003013:
                inferred_stat_k = "102"
            elif eid_num >= 10000000 and (eid_num // 1000) != 31003:
                st_by_cfg = get_equip_pref_stat(eid_num // 1000)
                if st_by_cfg:
                    inferred_stat_k = str(st_by_cfg)

        if b1_obs_props or b2_obs_max or inferred_stat_k:
            if b1_obs_props:
                synth_b2_max = dict(b1_obs_props)
            elif b2_obs_max:
                synth_b2_max = dict(b2_obs_max)
            else:
                synth_b2_max = {inferred_stat_k: 40}

            if b1_obs_props:
                synth_b1_props = dict(b1_obs_props)
            elif b2_obs_max:
                # 历史仅观测到上限侧（如一砖入魂·二 上限+70）时，属性侧保守按单维封顶 40 对称补齐
                synth_b1_props = {k: min(40, v) for k, v in b2_obs_max.items()}
            else:
                synth_b1_props = {inferred_stat_k: 40}

            if "1" not in existing:
                existing["1"] = {
                    "count": 0,
                    "effect_id": 1,
                    "ps": 0,
                    "coins": 0,
                    "props": synth_b1_props,
                    "max_props": {},
                    "label": f"选项1({_format_stat_label(synth_b1_props, '属性')})",
                }
            else:
                if not _clean_stat_dict(existing["1"].get("props") or {}):
                    existing["1"]["props"] = synth_b1_props
                if not existing["1"].get("label"):
                    existing["1"]["label"] = f"选项1({_format_stat_label(_clean_stat_dict(existing['1'].get('props') or {}) or synth_b1_props, '属性')})"

            if "2" not in existing:
                existing["2"] = {
                    "count": 0,
                    "effect_id": 2,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": synth_b2_max,
                    "label": f"选项2({_format_stat_label(synth_b2_max, '上限')})",
                }
            else:
                if not _clean_stat_dict(existing["2"].get("max_props") or {}):
                    existing["2"]["max_props"] = synth_b2_max
                if not existing["2"].get("label"):
                    existing["2"]["label"] = f"选项2({_format_stat_label(_clean_stat_dict(existing['2'].get('max_props') or {}) or synth_b2_max, '上限')})"
        else:
            # 全新未收录器材兜底：即便尚未知晓对应单维属性，也严格按「1=获得属性 vs 2=获得属性上限」算 EV，绝不回落至回体/低精力误导文案
            existing.setdefault(
                "1",
                {
                    "count": 0,
                    "effect_id": 1,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "random_prop": 40,
                    "label": "选项1(获得属性)",
                },
            )
            if not existing["1"].get("props") and not existing["1"].get("random_prop"):
                existing["1"]["random_prop"] = 40
            if not existing["1"].get("label"):
                existing["1"]["label"] = "选项1(获得属性)"

            existing.setdefault(
                "2",
                {
                    "count": 0,
                    "effect_id": 2,
                    "ps": 0,
                    "coins": 0,
                    "props": {},
                    "max_props": {},
                    "random_max_prop": 40,
                    "label": "选项2(获得属性上限)",
                },
            )
            if not existing["2"].get("max_props") and not existing["2"].get("random_max_prop"):
                existing["2"]["random_max_prop"] = 40
            if not existing["2"].get("label"):
                existing["2"]["label"] = "选项2(获得属性上限)"
    elif eid_num == 6101001:
        # 0★ 未觉醒薪火之灯 11010 50熟专属事件（三选一竖排；2026-12-30 Sebastian 实机日志实锤选3=金币+30 [6110003]；
        # 选1为普通「获得属性」非上限、选2回体低一档暂估+30，若本机已实测则优先保留实测正值）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        if not existing["1"].get("props") and not int(existing["1"].get("random_prop") or 0):
            existing["1"]["random_prop"] = 20
        existing["1"].update({"ps": 0, "coins": 0, "max_props": {}})
        existing["1"].pop("random_max_prop", None)
        if not existing["1"].get("props"):
            existing["1"]["label"] = f"选项1(随机属性+{int(existing['1'].get('random_prop') or 20)})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110001, "ps": 30, "coins": 0, "props": {}, "max_props": {}})
        if int(existing["2"].get("ps") or 0) <= 0:
            existing["2"]["ps"] = 30
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{int(existing['2']['ps'])})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110003, "ps": 0, "coins": 30, "props": {}, "max_props": {}})
        existing["3"]["coins"] = max(30, int(existing["3"].get("coins") or 0))
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{int(existing['3']['coins'])})"
    elif eid_num == 6101002:
        # 薪火之灯 11010 50熟专属事件（三选一竖排：选1 随机上限+100 / 选2 精力+40 / 选3 金币+40）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["random_max_prop"] = max(100, int(existing["1"].get("random_max_prop") or 0))
        existing["1"]["label"] = f"选项1(随机上限+{existing['1']['random_max_prop']})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110004, "ps": 40, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = max(40, int(existing["2"].get("ps") or 0))
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{existing['2']['ps']})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110006, "ps": 0, "coins": 40, "props": {}, "max_props": {}})
        existing["3"]["coins"] = max(40, int(existing["3"].get("coins") or 0))
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{existing['3']['coins']})"
    elif eid_num == 6101003:
        # 0★ 未觉醒薪火之灯 11010 70熟专属事件（三选一竖排；2026-12-30 Sebastian 实机日志实锤选3=金币+40 [6110009]；
        # 选1普通属性暂估+30、选2回体低一档暂估+50，若本机已实测则保留实测正值）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        if not existing["1"].get("props") and not int(existing["1"].get("random_prop") or 0):
            existing["1"]["random_prop"] = 30
        existing["1"].update({"ps": 0, "coins": 0, "max_props": {}})
        existing["1"].pop("random_max_prop", None)
        if not existing["1"].get("props"):
            existing["1"]["label"] = f"选项1(随机属性+{int(existing['1'].get('random_prop') or 30)})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110007, "ps": 50, "coins": 0, "props": {}, "max_props": {}})
        if int(existing["2"].get("ps") or 0) <= 0:
            existing["2"]["ps"] = 50
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{int(existing['2']['ps'])})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110009, "ps": 0, "coins": 40, "props": {}, "max_props": {}})
        existing["3"]["coins"] = max(40, int(existing["3"].get("coins") or 0))
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{int(existing['3']['coins'])})"
    elif eid_num == 6101004:
        # 薪火之灯 11010 70熟专属事件（三选一竖排：选1 随机上限+100 / 选2 精力+70[实机62→130触顶+68] / 选3 金币+50[3/3实锤]）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["random_max_prop"] = max(100, int(existing["1"].get("random_max_prop") or 0))
        existing["1"]["label"] = f"选项1(随机上限+{existing['1']['random_max_prop']})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110010, "ps": 70, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = max(70, int(existing["2"].get("ps") or 0))
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{existing['2']['ps']})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110012, "ps": 0, "coins": 50, "props": {}, "max_props": {}})
        existing["3"]["coins"] = max(50, int(existing["3"].get("coins") or 0))
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{existing['3']['coins']})"
    elif eid_num == 6101005:
        # 0★ 未觉醒薪火之灯 11010 100熟专属事件（三选一竖排；2026-12-30 Sebastian 实机日志实锤选2 [6110013] 92→130 触顶回满>=+38，
        # 按 0★ 低一档保守记+50、选3金币对齐70熟记+40、选1普通属性暂估+30，若后续低体实测更高自动抬升）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        if not existing["1"].get("props") and not int(existing["1"].get("random_prop") or 0):
            existing["1"]["random_prop"] = 30
        existing["1"].update({"ps": 0, "coins": 0, "max_props": {}})
        existing["1"].pop("random_max_prop", None)
        if not existing["1"].get("props"):
            existing["1"]["label"] = f"选项1(随机属性+{int(existing['1'].get('random_prop') or 30)})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110013, "ps": 50, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = max(50, int(existing["2"].get("ps") or 0))
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{int(existing['2']['ps'])})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110015, "ps": 0, "coins": 40, "props": {}, "max_props": {}})
        if int(existing["3"].get("coins") or 0) <= 0:
            existing["3"]["coins"] = 40
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{int(existing['3']['coins'])})"
    elif eid_num == 6101006:
        # 薪火之灯 11010 100熟专属事件（三选一竖排：选1 随机上限+100 / 选2 精力+70 / 选3 金币+50）
        existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 0, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["random_max_prop"] = max(100, int(existing["1"].get("random_max_prop") or 0))
        existing["1"]["label"] = f"选项1(随机上限+{existing['1']['random_max_prop']})"
        existing.setdefault("2", {"count": 0, "effect_id": 6110016, "ps": 70, "coins": 0, "props": {}, "max_props": {}})
        existing["2"]["ps"] = max(70, int(existing["2"].get("ps") or 0))
        existing["2"].update({"coins": 0, "props": {}, "max_props": {}})
        existing["2"].pop("random_max_prop", None)
        existing["2"]["label"] = f"选项2(精力+{existing['2']['ps']})"
        existing.setdefault("3", {"count": 0, "effect_id": 6110018, "ps": 0, "coins": 50, "props": {}, "max_props": {}})
        existing["3"]["coins"] = max(50, int(existing["3"].get("coins") or 0))
        existing["3"].update({"ps": 0, "props": {}, "max_props": {}})
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = f"选项3(金币+{existing['3']['coins']})"
    elif eid_num == 70 or ("70熟练度" in ev_name and "薪火之灯" not in ev_name and not str(ev_id).startswith("61010")):
        cap_70 = 80
        existing.setdefault("1", {"count": 0, "effect_id": 41004181, "ps": 40, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 40
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"].pop("random_max_prop", None)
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
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = "选项3(金币💰+40)"
    elif eid_num == 71 or ("100熟练度" in ev_name and "薪火之灯" not in ev_name and not str(ev_id).startswith("61010")):
        # 支援口哨 1 星觉醒词条(effect 2206)将 70/100 熟上限事件升级至合计 210 点（80 + 130 = 210；0觉为 +100）
        cap_71 = 130 if get_whistle_awake_level() >= 1 else 100
        existing.setdefault("1", {"count": 0, "effect_id": 41004184, "ps": 70, "coins": 0, "props": {}, "max_props": {}})
        existing["1"]["ps"] = 70
        existing["1"]["coins"] = 0
        existing["1"]["props"] = {}
        existing["1"]["max_props"] = {}
        existing["1"].pop("random_max_prop", None)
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
        existing["3"].pop("random_max_prop", None)
        existing["3"]["label"] = "选项3(金币💰+50)"
    elif eid_num == 400105 or "理事长的神秘理疗" in ev_name:
        # 实机真值：选项1稳定+10体(eff=401)；选项2为60%概率推荐属性+30/40%扣10体(eff=402/403)；选项3为30%概率推荐属性+60/70%扣10体(eff=404/405)
        existing.setdefault("1", {"count": 0, "effect_id": 401, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
        existing["1"].update({"ps": 10, "coins": 0, "props": {}, "max_props": {}, "label": "选项1(稳健回体⚡+10)"})

        for b_k, eff_k, r_gain, w_rate in (("2", 402, 30, 0.60), ("3", 404, 60, 0.30)):
            existing.setdefault(b_k, {"count": 0, "effect_id": eff_k, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
            w_pct = int(round(w_rate * 100))
            f_pct = 100 - w_pct
            existing[b_k].update({
                "ps": 0,
                "coins": 0,
                "props": {},
                "max_props": {},
                "random_prop": r_gain,
                "random_rec_prop": True,
                "win_rate": w_rate,
                "fail_ps": -10,
                "label": f"选项{b_k}(🎲{w_pct}%推荐属性+{r_gain}/{f_pct}%⚡-10)",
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
        # 实证分界：100001..100200（含 100200 卫生评比红旗）多为 1=回体+10 / 2=属性或上限；>100200 新批次球星卡普遍反序为 1=属性 / 2=回体+10
        # 若已有实测分支则尊重已有顺序，仅补齐缺失一侧（有实时白底胶囊 OCR 时已在顶部优先覆盖）
        b1_ex = existing.get("1") or {}
        b2_ex = existing.get("2") or {}
        b1_has_stat = bool(
            b1_ex.get("props")
            or b1_ex.get("max_props")
            or b1_ex.get("random_prop")
            or b1_ex.get("random_max_prop")
        )
        b2_has_ps = int(b2_ex.get("ps", 0) or 0) > 0
        is_flipped = (eid_num > 100200 or b1_has_stat or b2_has_ps) and not (
            int(b1_ex.get("ps", 0) or 0) > 0 and not b1_has_stat
        )
        if is_flipped:
            existing.setdefault("1", {"count": 0, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
            existing["1"].setdefault("label", "选项1(左·加属性或上限)")
            if not (
                existing["1"].get("props")
                or existing["1"].get("max_props")
                or existing["1"].get("random_prop")
                or existing["1"].get("random_max_prop")
            ):
                existing["1"]["est_stat_ev"] = 10.0

            existing.setdefault("2", {"count": 0, "effect_id": 7000, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
            if int(existing["2"].get("ps", 0) or 0) == 0:
                existing["2"]["ps"] = 10
            existing["2"].setdefault("label", "选项2(右·稳回精力)")
        else:
            existing.setdefault("1", {"count": 0, "effect_id": 7000, "ps": 10, "coins": 0, "props": {}, "max_props": {}})
            existing["1"]["ps"] = 10
            existing["1"].setdefault("label", "选项1(上/左·稳回精力)")

            existing.setdefault("2", {"count": 0, "effect_id": eid_num - 92922, "ps": 0, "coins": 0, "props": {}, "max_props": {}})
            existing["2"].setdefault("label", "选项2(下/右·加属性或上限)")
            if not (
                existing["2"].get("props")
                or existing["2"].get("max_props")
                or existing["2"].get("random_prop")
                or existing["2"].get("random_max_prop")
            ):
                existing["2"]["est_stat_ev"] = 15.5

    return existing


def get_store_free_stamina_bank(state: dict) -> tuple[int, int]:
    """
    扫描当前商店货架中未冰封、有库存的「0 金纯回体稳药」（活期体力血库）：
    - 涵盖白神 0★ 特制饮料 (30043..30049)、名雪减至 0 金的常驻回体稳药与龙宫寺买单期 (state 377) 0 金稳药；
    - 严格排除赌狗药 (is_gamble=True) 与负属性苦味饮 (stat_delta < 0)；自动计入雪原 eff66（物超所值!）回体增幅；
    - 返回 `(total_free_ps, effective_rem_rounds)`；无免费纯回体稳药时返回 `(0, 0)`。
    """
    items = state.get("store_items") or []
    if not items:
        return 0, 0
    rem_shop = get_days_until_shop_refresh(state)
    active_states = state.get("active_states") or set()
    state_rounds = state.get("state_rounds") or {}
    has_free_spree = 377 in active_states
    free_spree_rem = max(1, int(state_rounds.get(377, 1) or 1)) if has_free_spree else rem_shop

    total_ps = 0
    weighted_rem_sum = 0
    for it in items:
        if not isinstance(it, dict) or not is_store_item_buyable(it):
            continue
        price = int(it.get("price", 0) or 0)
        if price != 0:
            continue
        num = max(0, int(it.get("num", 0) or 0))
        iid = int(it.get("id", 0) or 0)
        if iid <= 0 or num <= 0:
            continue
        meta = get_stamina_potion_meta(iid, price, state=state)
        if not meta:
            continue
        if bool(meta.get("is_gamble", False)) or float(meta.get("stat_delta", 0) or 0) != 0.0:
            continue
        eff_ps, _ = get_store_potion_effective_ps(meta, state)
        if eff_ps <= 0:
            continue
        gain_ps = eff_ps * min(num, 6)
        # 若为龙宫寺买单临时折 0 金的付费药（非白神 0★ 免费特供），其免费有效期不超过买单剩余回合
        is_shira_free = bool(meta.get("is_shirakami_free", False))
        orig_p = int(it.get("orig_price", meta.get("orig_price", 0)) or 0)
        item_rem = min(rem_shop, free_spree_rem) if (has_free_spree and not is_shira_free and orig_p > 0) else rem_shop
        total_ps += gain_ps
        weighted_rem_sum += gain_ps * item_rem
    if total_ps <= 0:
        return 0, 0
    eff_rem = max(1, int(round(weighted_rem_sum / float(total_ps))))
    return total_ps, eff_rem


_FRI_CAMP_TRAIN_OUTCOMES: tuple[tuple[int, float], ...] = (
    (-22, 0.45),
    (-18, 0.30),
    (-14, 0.10),
    (4, 0.15),
)


def calc_story_stamina_ev_with_store_bank(
    ps: int,
    delta_ps: int,
    state: dict,
    *,
    strategy: Optional[dict] = None,
    vps_scale_override: Optional[float] = None,
    pre_train_buffer: int = 0,
    free_bank_ps: int = 0,
    free_bank_rem: int = 0,
    fri_camp_heal: int = 0,
) -> tuple[float, float]:
    """
    计算剧情事件体力变化 (delta_ps > 0 或 < 0) 在感知当前商店 0 金纯回体血库与雪原周五营舍 Lv.3 (+20) 后的真实 EV：
    - 返回 `(adjusted_ev, raw_ev)`；
    - 无免费血库且无周五营舍回体 (free_bank_ps <= 0 and fri_camp_heal <= 0) 时与原版 calc_stamina_potential_delta 严格逐比特一致（零漂移）；
    - 存在雪原周五营舍 Lv.3 (+20) 时，按周五训前经历 1 训耗体分布 + 周五夜营舍回体双截断至 ps_cap 计期望增量，
      真实捕捉高体下 6 号意识/省体训引发的营舍撞顶溢出；
    - 存在免费血库时，用同源凹势延展曲线评估「已有血库托底 + 跨日延迟兑现」后的真实边际增量，
      并施加物理单调护栏（有免费血库或营舍回体绝不会令正回体更值钱，也绝不会令扣体更痛）。
    """
    ps_cap = get_ps_max(state)
    target_ps = min(ps_cap, ps + delta_ps) if delta_ps >= 0 else max(0, ps + delta_ps)
    raw_delta = calc_stamina_potential_delta(
        ps,
        target_ps,
        state,
        strategy=strategy,
        vps_scale_override=vps_scale_override,
        pre_train_buffer=pre_train_buffer,
    )
    use_fri_camp = (
        int(fri_camp_heal or 0) > 0
        and delta_ps != 0
        and int(state.get("round_type", 1) or 1) == 1
    )
    if free_bank_ps <= 0 and not use_fri_camp:
        return raw_delta, raw_delta
    if delta_ps == 0:
        return raw_delta, raw_delta

    camp_heal_n = int(fri_camp_heal or 0) if use_fri_camp else 0
    camp_raw_delta = raw_delta
    if use_fri_camp:
        exp_dv = 0.0
        for tr_delta, prob in _FRI_CAMP_TRAIN_OUTCOMES:
            sat_before = min(ps_cap, max(0, int(ps) + tr_delta) + camp_heal_n)
            sat_after = min(ps_cap, max(0, int(target_ps) + tr_delta) + camp_heal_n)
            if sat_before == sat_after:
                continue
            exp_dv += prob * calc_stamina_potential_delta(
                sat_before,
                sat_after,
                state,
                strategy=strategy,
                vps_scale_override=vps_scale_override,
                pre_train_buffer=pre_train_buffer,
            )
        if delta_ps > 0:
            camp_raw_delta = round(max(0.0, min(raw_delta, exp_dv)), 2)
        else:
            camp_raw_delta = round(min(0.0, max(raw_delta, exp_dv)), 2)
        if free_bank_ps <= 0:
            return camp_raw_delta, raw_delta

    curve = resolve_stamina_potential_curve(
        state,
        strategy=strategy,
        vps_scale_override=vps_scale_override,
        pre_train_buffer=pre_train_buffer,
    )
    if curve is None:
        return 0.0, 0.0

    cap = int(curve["cap"])
    gap_room = estimate_shop_window_stamina_room(state, free_bank_rem)
    auto_shift = int(curve["eff_auto_shift"])

    if use_fri_camp:
        exp_bank_dv = 0.0
        for tr_delta, prob in _FRI_CAMP_TRAIN_OUTCOMES:
            sat_before = min(cap, max(0, int(ps) + tr_delta) + camp_heal_n)
            sat_after = min(cap, max(0, int(target_ps) + tr_delta) + camp_heal_n)
            if sat_before == sat_after:
                continue
            x_b = sat_before + auto_shift + int(free_bank_ps)
            x_a = sat_after + auto_shift + int(free_bank_ps)
            v_a = eval_bank_extended_stamina_potential(x_a, curve, gap_room)
            v_b = eval_bank_extended_stamina_potential(x_b, curve, gap_room)
            exp_bank_dv += prob * (v_a - v_b)
        if delta_ps > 0:
            adj = round(max(0.0, min(camp_raw_delta, exp_bank_dv)), 2)
        else:
            adj = round(min(0.0, max(camp_raw_delta, exp_bank_dv)), 2)
        return adj, raw_delta

    x_raw = max(0, min(cap, int(ps)))
    if delta_ps > 0:
        eff_gain = min(int(delta_ps), max(0, cap - x_raw))
        if eff_gain <= 0:
            return 0.0, raw_delta
        x_start = x_raw + auto_shift + int(free_bank_ps)
        x_end = x_start + eff_gain
        v_end = eval_bank_extended_stamina_potential(x_end, curve, gap_room)
        v_start = eval_bank_extended_stamina_potential(x_start, curve, gap_room)
        adj = round(max(0.0, min(raw_delta, v_end - v_start)), 2)
        return adj, raw_delta

    eff_drop = min(abs(int(delta_ps)), x_raw)
    if eff_drop <= 0:
        return 0.0, raw_delta
    x_start = x_raw + auto_shift + int(free_bank_ps)
    x_end = max(0, x_start - eff_drop)
    v_end = eval_bank_extended_stamina_potential(x_end, curve, gap_room)
    v_start = eval_bank_extended_stamina_potential(x_start, curve, gap_room)
    adj = round(min(0.0, max(raw_delta, v_end - v_start)), 2)
    return adj, raw_delta


def get_store_free_cash_pool(state: dict) -> int:
    """
    统计当前商店货架上未冰封、有库存的 0 金纯送钱礼（白神的馈赠 30015..30021、雪原老板的赠礼 31056/31057）
    可立即变现的零用钱总额（含雪原 eff66 增幅，排除岚山可补货项）。
    """
    items = state.get("store_items") or []
    if not items:
        return 0
    is_bliz = is_blizzard_chapter(state)
    eff66 = int(state.get("store_extra_effect_pct", 0) or 0) if is_bliz else 0
    total_gold = 0
    for it in items:
        if not isinstance(it, dict) or not is_store_item_buyable(it):
            continue
        price = int(it.get("price", 0) or 0)
        if price != 0:
            continue
        num = max(0, int(it.get("num", 0) or 0))
        iid = int(it.get("id", 0) or 0)
        if iid <= 0 or num <= 0:
            continue
        if is_store_item_arashiyama_restockable(it, state):
            continue
        is_shira_sp, is_shira_free = is_shirakami_special_store_item(iid, price, state)
        if is_shira_sp and not is_shira_free:
            continue
        unit_gold = 0
        if iid in BLIZZARD_BOSS_GOLD_GIFT_IDS:
            meta = get_store_item_meta(iid, state) or {}
            unit_gold = int(meta.get("gold_gain", 0) or (80 if iid == 31057 else 50))
        elif is_shira_free and iid in SHIRAKAMI_GOLD_GIFT_IDS:
            unit_gold = int(SHIRAKAMI_GOLD_GIFT_GOLD.get(iid, 60))
        if unit_gold > 0:
            if eff66 > 0:
                unit_gold = (unit_gold * (100 + eff66)) // 100
            total_gold += unit_gold * min(num, 5)
    return total_gold


def estimate_future_cash_before_shop_refresh(state: dict, strategy: dict, rem_rounds: int) -> float:
    """
    估算从明天至下次刷店前夜（不含今天）的保守可预期现金进账（固定比赛金 + 周六补助 + 周末打工），
    用于判断当前商店高性价比待买商品在刷店前是否真的存在现金缺口。
    """
    rem_r = int(rem_rounds or 1)
    if rem_r <= 1:
        return 0.0
    exp_r = infer_exp_round(state)
    if exp_r <= 0:
        return 0.0
    is_bliz = is_blizzard_chapter(state)
    arch_ev, _, _ = fast_strategy_archetype(strategy)
    sat_allow = float(get_passive_sat_allowance(state, strategy=strategy) or 0.0)
    wk_work_cash = 110.0 if arch_ev == "store" else 65.0
    total = 0.0
    for r in range(exp_r + 1, exp_r + rem_r):
        # 常规周一比赛 +70（雪原 R08/R36 无 +70 比赛金，W4 R22 海滩/温泉无比赛）
        if r in (8, 15, 29, 36):
            if not (is_bliz and r in (8, 36)):
                total += 70.0
        if r % 7 == 6:
            total += sat_allow + wk_work_cash
        elif r % 7 == 0:
            total += wk_work_cash
    return total


def calc_story_gold_ev_with_store_shelf(
    b_coins: int,
    state: dict,
    strategy: dict,
    *,
    gold_task_active: bool = False,
    free_bank_ps: int = 0,
    free_cash_pool: int = 0,
) -> tuple[float, str]:
    """
    计算剧情事件金币收益/消耗 EV，并结合当前商店货架状态：
    1. 未领 0 金纯送钱礼 (free_cash_pool) 计入有效起始现金（避免误判差钱底仓或虚高留金斜率）；
    2. 对正金币收益 (b_coins > 0)，扫描货架上未冰封、付费且单价 EV/金 高于基线的属性/器材/设施/低价稳药，
       当刷店前预期可用现金确实买不完这批高优商品时，以「货架直购变现增量」作为真实下界兜底。
    无 store_items 时与原逻辑 100% 严格一致（零漂移）。
    """
    arch_ev, _, _ = fast_strategy_archetype(strategy)
    raw_gold = float(state.get("gold", 0) or 0)
    eff_gold = raw_gold + float(max(0, int(free_cash_pool or 0)))
    coin_note = ""
    reserve_floor = 0.0

    if gold_task_active and b_coins > 0:
        return float(b_coins) * 1.00, ""

    if arch_ev == "training":
        er_coin = infer_exp_round(state)
        day_coin = (er_coin - 1) % 7 if er_coin > 0 else 1
        wd_res_coin, wd_reason_coin = (
            get_weekday_gold_reserve(state, strategy=strategy)
            if day_coin < 6
            else (0, "")
        )
        use_note_floor = (wd_res_coin > 0) and (wd_reason_coin == "攒120金笔记")
        if use_note_floor:
            reserve_floor = float(wd_res_coin)
        if use_note_floor and b_coins > 0 and eff_gold < wd_res_coin:
            fill_g = min(float(b_coins), float(wd_res_coin) - eff_gold)
            excess_g = max(0.0, float(b_coins) - fill_g)
            crosses_floor = (eff_gold + b_coins) >= wd_res_coin
            base_ev = fill_g * 1.20 + excess_g * 0.38 + (20.0 if crosses_floor else 0.0)
            coin_note = "(保120金笔记底仓)" if crosses_floor else "(补120金笔记底仓)"
        elif use_note_floor and b_coins < 0 and eff_gold >= wd_res_coin and (eff_gold + b_coins) < wd_res_coin:
            drop_below = min(float(abs(b_coins)), float(wd_res_coin) - (eff_gold + b_coins))
            above_part = max(0.0, float(abs(b_coins)) - drop_below)
            base_ev = -(drop_below * 1.20 + above_part * 0.38 + 20.0)
            coin_note = "(跌破120金笔记底仓)"
        else:
            base_ev = float(b_coins) * 0.38
    elif b_coins > 0:
        base_ev = (
            calc_keep_gold_ev(eff_gold + b_coins, state, strategy=strategy)
            - calc_keep_gold_ev(eff_gold, state, strategy=strategy)
        )
    else:
        spend_abs = abs(b_coins)
        if eff_gold >= spend_abs:
            base_ev = -(
                calc_keep_gold_ev(eff_gold, state, strategy=strategy)
                - calc_keep_gold_ev(eff_gold - spend_abs, state, strategy=strategy)
            )
        else:
            base_ev = -(
                calc_keep_gold_ev(eff_gold + spend_abs, state, strategy=strategy)
                - calc_keep_gold_ev(eff_gold, state, strategy=strategy)
            )

    items = state.get("store_items") or []
    # 付费货架直购扫货兜底仅对商店流 (arch_ev == "store") 启用：
    # 训练流/扭蛋流/小游戏流维持各自原生金币边际（含 120 金笔记底仓与 0 金送钱礼水位修正），不把普通书当必买刚需
    if b_coins <= 0 or not items or arch_ev != "store":
        return base_ev, coin_note

    # 货架直购边际兜底：仅统计未冰封、付费且单件 EV/金 严格高于基线单价的确定性待买好货
    base_unit = max(0.0, base_ev / float(b_coins))
    shelf_units: list[tuple[float, float]] = []  # (ev_per_gold, price)
    ps_now = int(state.get("ps", 130) or 0)
    ps_cap = get_ps_max(state)
    supply_vps = get_weekday_supply_vps_scale(strategy)
    ev_pre_buf = 22 if int(state.get("round_type", 1) or 1) == 1 else 0
    counted_paid_stamina = False

    for it in items:
        if not isinstance(it, dict) or not is_store_item_buyable(it):
            continue
        iid = int(it.get("id", 0) or 0)
        price = int(it.get("price", 0) or 0)
        num = max(0, int(it.get("num", 0) or 0))
        if iid <= 0 or price <= 0 or num <= 0:
            continue
        meta = get_store_item_meta(iid, state)
        if not meta:
            continue
        cat = str(meta.get("cat") or "")
        item_ev = 0.0
        max_copies = min(num, 4)
        if cat == "stat":
            item_ev = float((calc_shop_stat_item_ev(iid, state, strategy=strategy, cnt=1) or {}).get("ev", 0.0) or 0.0)
        elif cat == "bond":
            item_ev = float((calc_shop_bond_item_ev(iid, price, state, strategy=strategy) or {}).get("ev", 0.0) or 0.0)
            max_copies = 1
        elif cat == "facility":
            item_ev = float((calc_shop_facility_item_ev(iid, price, state, strategy) or {}).get("ev", 0.0) or 0.0)
            max_copies = 1
        elif cat == "stamina" and free_bank_ps <= 0 and not counted_paid_stamina:
            if not bool(meta.get("is_gamble", False)) and float(meta.get("stat_delta", 0) or 0) == 0.0:
                eff_ps, _ = get_store_potion_effective_ps(meta, state)
                if eff_ps > 0 and ps_now < ps_cap:
                    item_ev = calc_stamina_potential_delta(
                        ps_now,
                        min(ps_cap, ps_now + eff_ps),
                        state,
                        strategy=strategy,
                        vps_scale_override=supply_vps,
                        pre_train_buffer=ev_pre_buf,
                    )
                    max_copies = 1
                    counted_paid_stamina = True
        if item_ev <= 0.0:
            continue
        unit_ratio = item_ev / float(price)
        if unit_ratio > base_unit + 1e-6:
            for _ in range(max_copies):
                shelf_units.append((unit_ratio, float(price)))

    if not shelf_units:
        return base_ev, coin_note

    shelf_units.sort(key=lambda x: x[0], reverse=True)
    rem_rounds = get_days_until_shop_refresh(state)
    future_cash = estimate_future_cash_before_shop_refresh(state, strategy, rem_rounds)
    if arch_ev != "training" and rem_rounds <= 1:
        # 刷店前夜若有下周 120 金笔记刚需，扣留必要底仓避免虚判可全砸货架
        exp_r_now = infer_exp_round(state)
        week_now = min(7, (max(1, exp_r_now) - 1) // 7 + 1)
        is_wd_now = (int(state.get("round_type", 2) or 2) == 1) and (exp_r_now <= 0 or exp_r_now % 7 not in (0, 6))
        if week_now < 6 and has_next_week_note_egg_window(state, week_now, is_weekday_outing=is_wd_now):
            sat_120 = float(get_passive_sat_allowance(state, strategy=strategy, include_friday_nogami=False) or 0.0)
            is_bliz_now = is_blizzard_chapter(state)
            passive_next = sat_120 if (week_now == 3 or (is_bliz_now and week_now == 5)) else (70.0 + sat_120)
            reserve_floor = max(reserve_floor, max(0.0, 120.0 - passive_next))

    avail_before = max(0.0, eff_gold + future_cash - reserve_floor)
    # 在按单价降序排布的货架队列上积分 [avail_before, avail_before + b_coins]
    win_lo = avail_before
    win_hi = avail_before + float(b_coins)
    cursor = 0.0
    covered_gold = 0.0
    shelf_gain = 0.0
    for u_ratio, u_price in shelf_units:
        seg_lo = cursor
        seg_hi = cursor + u_price
        cursor = seg_hi
        ov_lo = max(win_lo, seg_lo)
        ov_hi = min(win_hi, seg_hi)
        if ov_hi > ov_lo:
            seg_g = ov_hi - ov_lo
            covered_gold += seg_g
            shelf_gain += seg_g * u_ratio
        if cursor >= win_hi:
            break
    rem_g = max(0.0, float(b_coins) - covered_gold)
    shelf_ev = shelf_gain + rem_g * base_unit

    if shelf_ev > base_ev + 1.5:
        if not coin_note:
            coin_note = "(商店扫货)"
        return round(shelf_ev, 2), coin_note
    return base_ev, coin_note


def evaluate_story_event(ev_id: str, ev_name: str, state: dict, strategy: dict, event_db: dict):
    """
    当触发 [EDU_MODEL]_LoadStory + [SCENARIO]进入选择节点 时，
    使用与训练/周末完全统一的【有效属性当量 EV】对每个事件选项动态算分并排序推荐。
    """
    strategy = resolve_turn_strategy(strategy, state)
    ps = state.get("ps", 130)
    ps_cap = get_ps_max(state)
    props = state.get("props", {})
    prop_max = state.get("prop_max", {})
    w = (strategy.get("weights") or {}).get("stat_base_value") or {}
    focus_st, focus_bonus = get_active_focus(strategy)
    rem_trains = 0 if infer_exp_round(state) >= 48 else get_remaining_trains(state)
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

    # 防御保护：评估哨子 70/100 熟事件本体或薪火之灯 50/70/100 熟事件本体时，若调用方尚未提前置 fired，
    # 严禁把事件本身即将发放的回体算进 weekday_next_turn_heal 造成自身水位右移误判溢出
    ps_eval_state = state
    if eid_num in (6101001, 6101002, 6101003, 6101004, 6101005, 6101006):
        fired_l = set(state.get("lamp_fired_events") or set())
        eid_s_guard = str(eid_num)
        if eid_s_guard not in fired_l and eid_num not in fired_l:
            fired_l.add(eid_s_guard)
            ps_eval_state = dict(state, lamp_fired_events=fired_l)
    elif (eid_num == 70 or ("70熟练度" in ev_name and "薪火之灯" not in ev_name)) and not state.get("fired_70", False):
        ps_eval_state = dict(state, fired_70=True)
    elif (eid_num == 71 or ("100熟练度" in ev_name and "薪火之灯" not in ev_name)) and not state.get("fired_71", False):
        ps_eval_state = dict(state, fired_71=True)

    # 使用全局统一的精力边际价值标尺（低体高溢价、海滩周提权、高体防溢出）
    ps_unit_ev = get_stamina_unit_ev(ps_eval_state, ps_override=ps, strategy=strategy)

    # 攒钱心愿任务（龙宫寺 113..116 或任意 wish_tasks kind=='gold_hold'）激活且未达标时：
    # 卡片事件(+10精力)与日常回体享有额外续航溢价，避免周末被迫寝室休息而丢掉打工位；直接给金币也按高折现计价
    # 雪原低强化期（is_blizzard_wish_gated）关闭未解锁心愿的 R1~R3 提前透支
    _gt_ev = get_active_gold_hold_task(state) or {}
    _er_ev = int(state.get("exp_round", 1) or 1)
    _gold_ev = float(state.get("gold", 0) or 0)
    _gt_deadline = int(_gt_ev.get("deadline_round", 31) or 31)
    gold_task_active = bool(
        (
            _gt_ev.get("status") == 1
            and _er_ev <= _gt_deadline
            and _gold_ev < float(_gt_ev.get("target", _gt_ev.get("target_gold", 650)) or 650)
        )
        or (int(state.get("main_char_id") or 0) == 1002 and _er_ev <= 3 and not is_blizzard_wish_gated(state))
    )

    # 预先扫描当前商店未冰封的免费活期体力血库、0 金纯送钱礼与雪原周五营舍 Lv.3 (+20) 被动，供全部事件选项同源复用
    store_free_bank_ps, store_free_bank_rem = get_store_free_stamina_bank(ps_eval_state)
    store_free_cash_pool = get_store_free_cash_pool(state)
    story_fri_camp_heal = (
        blizzard_camp_lv3_fri_heal(ps_eval_state)
        if (int(state.get("round_type", 1) or 1) == 1 and is_blizzard_chapter(ps_eval_state))
        else 0
    )
    ev_work_prof = (
        calc_blizzard_heavy_work_weekend_step_profile(ps_eval_state, strategy=strategy)
        if (int(state.get("round_type", 1) or 1) == 1 and is_blizzard_chapter(ps_eval_state))
        else {"active": False}
    )

    branches = infer_event_branches(str(ev_id), ev_name, event_db, state=state)
    scored_options = []

    for b_idx in sorted(branches.keys(), key=lambda x: int(x) if str(x).isdigit() else 99):
        b_info = branches[b_idx]
        b_ps = int(b_info.get("ps", 0) or 0)
        b_max_ps = int(b_info.get("max_ps", 0) or 0)
        b_coins = int(b_info.get("coins", 0) or 0)
        b_props = b_info.get("props", {}) or {}
        b_max = b_info.get("max_props", {}) or {}
        est_stat_ev = float(b_info.get("est_stat_ev", 0.0) or 0.0)
        chain_ev = float(b_info.get("chain_ev", 0.0) or 0.0)
        win_rate = float(b_info.get("win_rate", 1.0) or 1.0)
        fail_ps = int(b_info.get("fail_ps", 0) or 0)
        prob_unverified = bool(b_info.get("prob_unverified", False))
        cnt = int(b_info.get("count", 0) or 0)
        label = b_info.get("label", f"选项 {b_idx}")

        ev_score = 0.0
        eff_parts = []

        # 1. 精力收益/消耗 EV（统一由全引擎凹势函数驱动，同步感知当前商店未冰封 0 金活期体力血库）
        #    平日训前剧情事件发生在当天训练之前，传入 pre_train_buffer=22 避免每晚自动回体与次日撞顶误杀
        supply_vps_scale = get_weekday_supply_vps_scale(strategy)
        ev_pre_train_buf = 22 if int(state.get("round_type", 1) or 1) == 1 else 0
        is_prob_ps_gain = bool(b_ps > 0 and win_rate < 1.0 and not b_props and not int(b_info.get("random_prop", 0) or 0))
        if b_ps > 0:
            eff_ps = min(b_ps, max(0, ps_cap - ps))
            over_ps = b_ps - eff_ps
            ps_delta_ev, raw_ps_delta_ev = calc_story_stamina_ev_with_store_bank(
                ps,
                b_ps,
                ps_eval_state,
                strategy=strategy,
                vps_scale_override=supply_vps_scale,
                pre_train_buffer=ev_pre_train_buf,
                free_bank_ps=store_free_bank_ps,
                free_bank_rem=store_free_bank_rem,
                fri_camp_heal=story_fri_camp_heal,
            )
            # 龙宫寺攒钱心愿期：未溢出的回体享有续航溢价，优先选 +10 精力保住周末打工位
            gold_task_ps_bonus = (eff_ps * 0.95) if (gold_task_active and eff_ps > 0) else 0.0
            ev_work_ps_bonus = (
                calc_blizzard_weekday_work_ps_potential_delta(
                    ps,
                    ps + eff_ps,
                    ps_eval_state,
                    strategy=strategy,
                    profile=ev_work_prof,
                    is_story=True,
                )
                if (ev_work_prof.get("active") and eff_ps > 0)
                else 0.0
            )
            ps_total_ev = ps_delta_ev + gold_task_ps_bonus + ev_work_ps_bonus
            ev_score += (ps_total_ev * win_rate) if is_prob_ps_gain else ps_total_ev
            bank_tag = (
                f"(店免+{store_free_bank_ps})"
                if (store_free_bank_ps > 0 and (raw_ps_delta_ev - ps_delta_ev) >= 2.0)
                else ""
            )
            camp_tag = (
                f"(含营舍+{story_fri_camp_heal})"
                if (story_fri_camp_heal > 0 and not bank_tag and (raw_ps_delta_ev - ps_delta_ev) >= 2.0)
                else ""
            )
            prob_prefix = (
                ("🎲概率" if prob_unverified else f"🎲{int(round(win_rate * 100))}%")
                if is_prob_ps_gain
                else ""
            )
            if over_ps > 0:
                eff_parts.append(f"{prob_prefix}⚡精力+{b_ps}(实回+{eff_ps},溢出{over_ps}!){bank_tag}{camp_tag}")
            else:
                eff_parts.append(f"{prob_prefix}⚡精力+{b_ps}(➔{ps + eff_ps}){bank_tag}{camp_tag}")
        elif b_ps < 0:
            ps_delta_ev, _ = calc_story_stamina_ev_with_store_bank(
                ps,
                b_ps,
                ps_eval_state,
                strategy=strategy,
                vps_scale_override=supply_vps_scale,
                pre_train_buffer=ev_pre_train_buf,
                free_bank_ps=store_free_bank_ps,
                free_bank_rem=store_free_bank_rem,
                fri_camp_heal=story_fri_camp_heal,
            )
            ev_work_ps_loss = (
                calc_blizzard_weekday_work_ps_potential_delta(
                    ps,
                    max(0, ps + b_ps),
                    ps_eval_state,
                    strategy=strategy,
                    profile=ev_work_prof,
                    is_story=True,
                )
                if ev_work_prof.get("active")
                else 0.0
            )
            ev_score += ps_delta_ev + ev_work_ps_loss
            eff_parts.append(f"⚡精力{b_ps}(➔{max(0, ps + b_ps)})")

        if b_max_ps != 0:
            rem_weeks_ps = max(0.0, float(rem_trains) / 6.0)
            max_ps_unit = 0.75 + 0.15 * min(5.0, rem_weeks_ps)
            ev_score += b_max_ps * max_ps_unit
            eff_parts.append(f"🔋精力上限{b_max_ps:+d}")

        # 2. 精确六维属性收益 EV（统一复用 calc_stat_gain_ev，消除 0.72 折杀与 val>=10 假免折半）
        ev_round_num = int(state.get("round", 1) or 1)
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
            base_w = _ev_stat_w(kid)
            st_nm = STAT_NAMES.get(kid, str(kid))
            if val > 0:
                st_ev_k, real_v = calc_stat_gain_ev(
                    kid,
                    val,
                    props,
                    prop_max,
                    strategy=strategy,
                    round_num=ev_round_num,
                    apply_1200_discount=True,
                    rem_trains=rem_trains,
                )
                all6_real_total += real_v
                ev_score += st_ev_k * win_rate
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

        # 2.4 随机固定属性收益 EV (random_prop，支持 random_prop_count >= 1 项各加 random_prop；
        # 若 random_rec_prop=True 则在角色推荐属性内等权取期望，否则六维等权)
        b_rand_prop = int(b_info.get("random_prop", 0) or 0)
        b_rand_cnt = max(1, int(b_info.get("random_prop_count", 1) or 1))
        if b_rand_prop > 0 and not b_props:
            is_rec_pool = bool(b_info.get("random_rec_prop", False))
            rec_kids = [k for k in get_char_rec_stats(state) if k in (101, 102, 103, 104, 105, 106)] if is_rec_pool else []
            cand_kids = rec_kids if rec_kids else [101, 102, 103, 104, 105, 106]
            rand_p_evs = []
            rand_real_vals = []
            for kid in cand_kids:
                st_ev_r, real_v = calc_stat_gain_ev(
                    kid,
                    b_rand_prop,
                    props,
                    prop_max,
                    strategy=strategy,
                    round_num=ev_round_num,
                    apply_1200_discount=True,
                    rem_trains=rem_trains,
                )
                rand_real_vals.append(real_v)
                rand_p_evs.append(st_ev_r)
            n_cand = float(len(cand_kids))
            ev_score += (sum(rand_p_evs) / n_cand) * b_rand_cnt * win_rate
            avg_real = (sum(rand_real_vals) / n_cand) * b_rand_cnt
            raw_total = b_rand_prop * b_rand_cnt
            if b_rand_cnt > 1:
                pool_txt = f"推荐{b_rand_cnt}项" if is_rec_pool else f"随机{b_rand_cnt}项"
                real_note = f"(均实+{avg_real:.0f})" if avg_real < raw_total - 1.5 else f"(共+{raw_total})"
                if win_rate < 1.0:
                    eff_parts.append(f"🎲{int(round(win_rate * 100))}%{pool_txt}各+{b_rand_prop}{real_note}")
                else:
                    eff_parts.append(f"🎲{pool_txt}各+{b_rand_prop}{real_note}")
            else:
                real_note = f"(均实+{avg_real:.0f})" if avg_real < b_rand_prop - 1.5 else ""
                pool_txt = "推荐属性" if is_rec_pool else "随机1项"
                if win_rate < 1.0:
                    eff_parts.append(f"🎲{int(round(win_rate * 100))}%{pool_txt}+{b_rand_prop}{real_note}")
                else:
                    eff_parts.append(f"🎲{pool_txt}属性+{b_rand_prop}{real_note}")

        # 2.5 概率分支失败扣体期望与残血防爆惩罚 (fail_ps < 0, 如 400105 理疗2/3 与 5200094 神秘的梦2/3)
        if win_rate < 1.0 and fail_ps < 0:
            fail_prob = max(0.0, 1.0 - win_rate)
            fail_ps_ev, _ = calc_story_stamina_ev_with_store_bank(
                ps,
                fail_ps,
                ps_eval_state,
                strategy=strategy,
                vps_scale_override=supply_vps_scale,
                pre_train_buffer=ev_pre_train_buf,
                free_bank_ps=store_free_bank_ps,
                free_bank_rem=store_free_bank_rem,
                fri_camp_heal=story_fri_camp_heal,
            )
            if ev_work_prof.get("active"):
                fail_ps_ev += calc_blizzard_weekday_work_ps_potential_delta(
                    ps,
                    max(0, ps + fail_ps),
                    ps_eval_state,
                    strategy=strategy,
                    profile=ev_work_prof,
                    is_story=True,
                )
            eff_ps_after_fail = ps + fail_ps + store_free_bank_ps
            low_ps_risk_unit = 8.0 if (eff_ps_after_fail < 55) else (3.0 if (ps + store_free_bank_ps) < 70 else 0.0)
            ev_score += fail_prob * (fail_ps_ev - low_ps_risk_unit)
            if prob_unverified:
                eff_parts.append(f"失败⚡{fail_ps}(➔{max(0, ps + fail_ps)})")
            else:
                eff_parts.append(f"{int(round(fail_prob * 100))}%失败⚡{fail_ps}(➔{max(0, ps + fail_ps)})")

        def _calc_single_cap_ev(kid: int, val: int):
            cap_ev, p_hit_cur = calc_cap_gain_ev_single(
                kid,
                val,
                state,
                strategy,
                rem_trains,
                apply_stat_weight=True,
                include_midgame_blizzard_burst=True,
            )
            return cap_ev, (p_hit_cur >= 0.30)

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
        must_pick_skill = bool(b_info.get("must_pick_skill", False))
        shared_kind_ev = classify_shared_story_event(str(ev_id), ev_name, state=state)
        if est_stat_ev > 0 and not b_props and not b_max and not b_rand_max and not b_rand_prop:
            ev_score += est_stat_ev
            if must_pick_skill:
                if shared_kind_ev == "blizzard_skill_event":
                    eff_parts.append("🎯抗寒技能「踏雪游龙」")
                else:
                    eff_parts.append("🎯角色/比赛技能")
            elif 100001 <= eid_num <= 199999:
                eff_parts.append("💪属性/上限(待识)" if eid_num > 100200 else "💪单维属性+20(或上限+15)")
            elif "技能" in label or shared_kind_ev == "skill_event":
                eff_parts.append("🎯必拿角色/比赛技能")
            elif b_ps < 0:
                eff_parts.append(f"💪比赛/属性收益(约+{est_stat_ev:.0f}EV)")
            else:
                eff_parts.append(f"💪属性/技能增益(约+{est_stat_ev:.0f}EV)")

        # 5. 金币收益 EV（融合当前商店未领 0 金送钱礼与刷店前高性价比货架直购变现兜底；
        #    无商店货架时与原逻辑 100% 严格零漂移）
        if b_coins != 0:
            coin_ev_delta, coin_note = calc_story_gold_ev_with_store_shelf(
                b_coins,
                state,
                strategy,
                gold_task_active=gold_task_active,
                free_bank_ps=store_free_bank_ps,
                free_cash_pool=store_free_cash_pool,
            )
            ev_score += coin_ev_delta
            sign = "+" if b_coins > 0 else ""
            eff_parts.append(f"💰金币{sign}{b_coins}{coin_note}")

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
            "must_pick_skill": must_pick_skill,
        })

    # 仅当至少有 2 个可比分支（或单分支有明确非零 EV）时输出 EV 排序榜单
    has_meaningful_ev = len(scored_options) >= 2 or (len(scored_options) == 1 and scored_options[0]["ev"] > 0)
    shared_kind_ev = classify_shared_story_event(str(ev_id), ev_name, state=state)
    is_unknown_char_wish = bool(shared_kind_ev == "char_wish" and not has_meaningful_ev)
    wish_guide_entry: Optional[dict] = None
    main_cid_ev = int((state or {}).get("main_char_id") or 0)
    if main_cid_ev > 0 and shared_kind_ev == "char_wish":
        try:
            wg = crowd_dict.lookup_overlay_wish_guide(main_cid_ev)
            if isinstance(wg, dict):
                wish_guide_entry = wg
        except Exception:
            wish_guide_entry = None
    opt_lines = []

    if has_meaningful_ev:
        scored_options.sort(key=lambda x: (1 if x.get("must_pick_skill") else 0, x["ev"]), reverse=True)
        best = scored_options[0]
        for rank_i, item in enumerate(scored_options):
            badge = "👑首选" if rank_i == 0 else (f"🥈备选" if rank_i == 1 else f"#{rank_i+1}备选")
            if item.get("must_pick_skill"):
                opt_lines.append(f"{badge} 👉 {item['title']} (必选技能) — {item['effects']}")
            else:
                opt_lines.append(f"{badge} 👉 {item['title']} (EV: {item['ev']:.1f}) — {item['effects']}")

        if best.get("must_pick_skill"):
            recommended_choice = (
                f"👑 必选【{best['title']}】！\n"
                f"   └ 理由：{best['effects']}（当前精力 {ps}/{ps_cap}）"
            )
        elif len(scored_options) >= 2:
            diff = best["ev"] - scored_options[1]["ev"]
            recommended_choice = (
                f"👑 推荐点【{best['title']}】(EV: {best['ev']:.1f}，领先次选 +{diff:.1f} EV)！\n"
                f"   └ 理由：{best['effects']}（当前精力 {ps}/{ps_cap} | 短板：{'、'.join(lowest_two)}）"
            )
        else:
            recommended_choice = f"👑 推荐点【{best['title']}】(EV: {best['ev']:.1f}) — {best['effects']}"
    elif is_unknown_char_wish:
        for item in scored_options:
            opt_lines.append(f"• {item['title']}：{item['effects']}")
        wg_hint = str((wish_guide_entry or {}).get("headline") or (wish_guide_entry or {}).get("short") or "").strip()
        if wg_hint:
            recommended_choice = f"ℹ️ 未收录心愿分支（选后自动记住）\n   └ 攻略参考：{wg_hint}"
        else:
            recommended_choice = "ℹ️ 未收录心愿分支（选后自动记住），当前暂不编造分支 EV。"
    else:
        for item in scored_options:
            opt_lines.append(f"• {item['title']}：{item['effects']}")
        if ps >= max(115, ps_cap - 15):
            recommended_choice = (
                f"👑 【满精力防溢出】当前精力 {ps}/{ps_cap} 接近满值，优先选【加属性/技能】\n"
                f"   └ 属性优先级：{prio_names}（当前短板：{'、'.join(lowest_two)}）"
            )
        elif ps <= 60:
            recommended_choice = (
                f"👑 【低精力续航】当前精力仅 {ps}/{ps_cap}，若有『⚡精力+15~30』优先回体；否则选：{prio_names}"
            )
        else:
            recommended_choice = (
                f"👑 【属性/技能优先】当前精力 {ps}/{ps_cap} 充足 👉 优先选：{prio_names}（短板：{'、'.join(lowest_two)}）"
            )

    sv_ocr = state.get("story_visual_ocr") if isinstance(state, dict) else None
    ocr_active = bool(
        isinstance(sv_ocr, dict)
        and sv_ocr.get("ok")
        and str(sv_ocr.get("ev_id") or "") == str(ev_id)
        and isinstance(sv_ocr.get("branches"), dict)
        and len(sv_ocr["branches"]) >= 2
    )
    ocr_layout_key = str(sv_ocr.get("layout_key") or "").strip() if ocr_active else ""

    res_story: dict = {
        "ev_id": ev_id,
        "ev_name": ev_name,
        "scored_options": scored_options if has_meaningful_ev else [],
        "opt_lines": opt_lines,
        "recommendation": recommended_choice,
        "prio_names": prio_names,
        "lowest_two": lowest_two,
        "layout_key": ocr_layout_key,
        "visual_ocr_used": ocr_active,
        "is_unknown_char_wish": is_unknown_char_wish,
    }
    if wish_guide_entry is not None:
        res_story["wish_guide"] = wish_guide_entry
    return res_story
