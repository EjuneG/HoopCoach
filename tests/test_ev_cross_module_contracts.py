#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_ev_cross_module_contracts.py — 跨模块同源契约测试与合成阵容回归守卫（刀 3 防冲突雷达）。

100% 公开确定性用例，零私有日志/归档依赖，覆盖 5 条跨模块核心契约 + 3 类本地稀缺场景合成守卫：
1. 平日商店 `format_weekday_shop_tip` 与 `plan_weekday_paid_shop_items` 选品单源一致 & 预算守恒（含岚山回退重算）；
2. `shop_core.calc_shop_stat_item_ev` 与 `weekend_shop.build_weekend_shop_optimizer` 属性估值 / `real_gain` / `tag` 零误差一致；
3. `training` vs `rest` 在百目鬼与双阈值阵容下 `is_week_last` 与休息救援判定对称防双计；
4. 金币任务（`gold < 680`）+ 白神 2★ 折 0 金并存时，早退不屏蔽 0 金豁免且仍拦截付费项；
5. 望月 Lv7（55体）+ 克拉丽丝 Lv1（60体）双阈值阵容下平日与周末一致覆盖 60 体线；
6. `gacha_flow` / `minigame_flow` / `0★~1★` 低星灯（雪原 `lamp_awake_level=0/1`）合成全链路无越界、无 NaN 回归守卫。
"""

from __future__ import annotations

import math
import os
import random
import sys
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(PROJECT_ROOT, "src")
for _p in (TESTS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ev_engine as ev  # noqa: E402
import live_coach as lc  # noqa: E402
from _ev_fixtures import (  # noqa: E402
    default_weekend_selections,
    make_blizzard_cmd,
    make_blizzard_state,
    make_cmd,
    make_state,
    make_wk_state,
)
from ev.weekend_shop import build_weekend_shop_optimizer  # noqa: E402


def _load_strat(name: str) -> dict:
    s = lc.load_strategy(name)
    s["_focus_override"] = (None, 1.0)
    return s


def _weekday_effective_budget_cap(state: dict, picked_items: list[dict]) -> int:
    """计算平日商店买单的真实可用现金上限（当前持金 + 免费送钱礼增金 + 日向买3返现立即到账金）。"""
    gold = int(state.get("gold", 0) or 0)
    free_gold_gain = 0
    total_qty = 0
    for item in picked_items:
        qty = max(1, int(item.get("count", 1) or 1))
        price = int(item.get("price", 0) or 0)
        total_qty += qty
        if price == 0:
            meta = ev.get_store_item_meta(int(item.get("id", 0) or 0), state) or {}
            free_gold_gain += int(meta.get("gold_gain", 0) or meta.get("coins", 0) or 0) * qty
    hinata_imm = 0
    if total_qty > 0 and hasattr(ev, "calc_hinata_buy3_rebate"):
        imm, _ = ev.calc_hinata_buy3_rebate(state, step_buys=total_qty, allow_progress_credit=False)
        hinata_imm = int(imm or 0)
    return gold + free_gold_gain + hinata_imm


def _weekend_effective_budget_cap(state: dict, wk_res: dict) -> int:
    """计算周末商店买单的真实可用现金上限（持金 + 主推行动加金 + 免费送钱礼 + 日向返现）。"""
    gold = int(state.get("gold", 0) or 0)
    best_act = tuple(wk_res.get("best_act") or (0, 0))
    act_gold = 0
    sels = state.get("weekend_selections") or {}
    if len(best_act) == 2 and best_act[0] == 8:
        sel = sels.get(best_act[1]) or sels.get(str(best_act[1])) or {}
        act_gold = int(sel.get("total_gold", 0) or (int(sel.get("base_gold", 0) or 0) + int(sel.get("tips_gold", 0) or 0)))
    elif len(best_act) == 2 and best_act[0] == 10:
        # 含周六打工后再消费时放宽为最高打工工资上限（仅在确实有打工动作时）
        work_golds = [
            int(v.get("total_gold", 0) or (int(v.get("base_gold", 0) or 0) + int(v.get("tips_gold", 0) or 0)))
            for v in sels.values()
            if isinstance(v, dict)
        ]
        act_gold = max(work_golds, default=0)

    buys = wk_res.get("recommended_shop_buys") or []
    free_gold_gain = 0
    total_qty = 0
    shelf_prices = {int(it.get("id", 0)): int(it.get("price", 0)) for it in (state.get("store_items") or []) if isinstance(it, dict)}
    for b in buys:
        bid = int(b.get("id", 0) or 0)
        qty = max(1, int(b.get("qty", b.get("count", 1)) or 1))
        pr = int(b.get("price", shelf_prices.get(bid, 0)) or 0)
        total_qty += qty
        if pr == 0:
            meta = ev.get_store_item_meta(bid, state) or {}
            free_gold_gain += int(meta.get("gold_gain", 0) or meta.get("coins", 0) or 0) * qty
    hinata_imm = 0
    if total_qty > 0 and hasattr(ev, "calc_hinata_buy3_rebate"):
        imm, _ = ev.calc_hinata_buy3_rebate(state, step_buys=total_qty, allow_progress_credit=False)
        hinata_imm = int(imm or 0)
    return gold + act_gold + free_gold_gain + hinata_imm


class TestEvCrossModuleContracts(unittest.TestCase):
    """5 条跨模块同源契约守卫（防双轨漂移与跨分支冲突）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.train_strat = _load_strat("training_flow")
        cls.store_strat = _load_strat("store_flow")
        cls.gacha_strat = _load_strat("gacha_flow")
        cls.mg_strat = _load_strat("minigame_flow")

    # ------------------------------------------------------------------
    # 契约 1：平日商店选品单源一致 & 预算守恒（含岚山回退重算）
    # ------------------------------------------------------------------
    def test_contract_1_weekday_shop_tip_single_source_and_budget_conservation(self) -> None:
        rng = random.Random(20261231)
        shelves = [
            # 紧预算：雪原稳药(50) + 器材手册 + 属性货
            [
                {"id": 31001, "num": 1, "price": 50, "orig_price": 50},
                {"id": 31008, "num": 1, "price": 80, "orig_price": 80},
                {"id": 31021, "num": 1, "price": 100, "orig_price": 100},
            ],
            # 商店流多属性货 + 药水 + 白神特供
            [
                {"id": 31008, "num": 2, "price": 80, "orig_price": 80},
                {"id": 31125, "num": 1, "price": 60, "orig_price": 60},
                {"id": 31007, "num": 2, "price": 40, "orig_price": 40},
                {"id": 30057, "num": 1, "price": 30, "orig_price": 30},
            ],
            # 岚山 + 日向高交互货架
            [
                {"id": 31008, "num": 2, "price": 80, "orig_price": 80},
                {"id": 31021, "num": 2, "price": 80, "orig_price": 80},
                {"id": 31023, "num": 2, "price": 60, "orig_price": 60},
                {"id": 31001, "num": 1, "price": 50, "orig_price": 50},
            ],
        ]
        scored_low_ps = [
            {"idx": 0, "name": "💤休息", "score": 45.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": -5.0, "raw_zero_fail_score": 165.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 50, "ps": -22}},
        ]

        for trial in range(24):
            is_store = (trial % 2 == 1)
            strat = self.store_strat if is_store else self.train_strat
            gold = rng.choice([60, 110, 140, 180, 260, 420])
            ps = rng.choice([25, 48, 85, 115])
            exp_r = rng.choice([4, 10, 17, 25, 37, 44])
            shelf = [dict(x) for x in shelves[trial % len(shelves)]]
            st = make_blizzard_state(
                chapter_cfg_id=6,
                exp_round=exp_r,
                round=max(1, min(32, int(exp_r * 0.72))),
                ps=ps,
                gold=gold,
                main_char_id=1019 if is_store else 1013,
                teammate_char_ids=[1011, 1023, 1041, 1047] if is_store else [1012, 1046, 1011, 1038],
                building_levels_by_mat={21: 6, 22: 12, 23: 9},
                store_ppa={0: 10, 1: 10, 2: 45, 3: 45, 4: 45, 5: 45} if is_store else {0: 0, 1: 0, 2: 5},
                store_items=shelf,
                note_egg_bought=True,
                focus_levels={i: 1 for i in range(1, 7)},
                train_counts={i: 0 for i in range(1, 7)},
                train_up_need={i: 3 for i in range(1, 7)},
                supactor_trammel={11004: 75, 31003: 75, 32003: 75, 34003: 75, 16002: 75},
            )
            sc = scored_low_ps if ps <= 50 else []
            paid_items, details = ev.plan_weekday_paid_shop_items(
                st, shelf, scored_cmds=sc, strategy=strat, return_details=True
            )
            extracted = ev.extract_weekday_shop_items(st, scored_cmds=sc, strategy=strat)
            tip = ev.format_weekday_shop_tip(st, scored_cmds=sc, strategy=strat)

            # 1) 预算守恒：规划器与统一抽取清单总实付 <= 持金 + 免费红包 + 日向返现
            paid_spend = sum(int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1)) for x in paid_items)
            self.assertLessEqual(
                paid_spend,
                _weekday_effective_budget_cap(st, paid_items),
                f"trial={trial} plan_weekday_paid_shop_items 透支: spend={paid_spend}, gold={gold}, items={paid_items}",
            )
            ext_spend = sum(int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1)) for x in extracted)
            self.assertLessEqual(
                ext_spend,
                _weekday_effective_budget_cap(st, extracted),
                f"trial={trial} extract_weekday_shop_items 透支: spend={ext_spend}, gold={gold}, items={extracted}",
            )

            # 2) 单源一致性：规划器未选设施书时 tip 绝不虚报「设施书」；选中的核心属性货必在 tip 出现
            if details.get("facility") is None:
                self.assertNotIn("设施书", tip, f"trial={trial} 未选中设施书但文案虚报: {tip}")
            if details.get("bond") is None:
                self.assertNotIn("器材手册", tip, f"trial={trial} 未选中器材手册但文案虚报: {tip}")
            for sp in [x for x in paid_items if x.get("kind") in ("stat", "special")]:
                self.assertIn(sp["name"], tip, f"trial={trial} 规划器选中的 {sp['name']} 未出现在 tip: {tip}")

    # ------------------------------------------------------------------
    # 契约 2：shop_core.calc_shop_stat_item_ev vs weekend_shop 零误差一致
    # ------------------------------------------------------------------
    def test_contract_2_shop_stat_item_ev_zero_drift_between_shop_core_and_weekend_shop(self) -> None:
        rng = random.Random(20261232)
        stat_item_pool = [31007, 31008, 31021, 31023, 31024, 31025, 31125]
        for trial in range(18):
            is_store = (trial % 3 != 2)
            strat = self.store_strat if is_store else self.train_strat
            exp_r = rng.choice([13, 20, 27, 34, 41, 48])
            props = {k: rng.choice([550, 950, 1190, 1250, 1595, 1600]) for k in range(101, 107)}
            pmax = {k: 1600 for k in range(101, 107)}
            chosen_ids = rng.sample(stat_item_pool, k=4)
            if 31008 not in chosen_ids and trial % 2 == 0:
                chosen_ids[0] = 31008
            shelf = [{"id": iid, "num": rng.choice([1, 2]), "price": 60 if iid != 31008 else 80, "orig_price": 60 if iid != 31008 else 80} for iid in chosen_ids]
            st = make_blizzard_state(
                chapter_cfg_id=6,
                exp_round=exp_r,
                round=max(1, min(32, int(exp_r * 0.72))),
                round_type=2,
                weekend_day=2 if exp_r == 48 else 1,
                ps=110,
                gold=450,
                props=props,
                prop_max=pmax,
                main_char_id=1019 if is_store else 1007,
                teammate_char_ids=[1011, 1023, 1041, 1045] if is_store else [1012, 1046, 1011, 1038],
                store_ppa={0: 5, 1: 5, 2: 35, 3: 30, 4: 30, 5: 30},
                store_items=shelf,
                note_egg_bought=True,
                weekend_selections=default_weekend_selections(),
            )
            sched_ctx = ev.get_upcoming_schedule_context(st, strategy=strat)
            is_final = sched_ctx["next_week_trains"] == 0
            opt = build_weekend_shop_optimizer(
                st,
                strat,
                {
                    "ps_cap": ev.get_ps_max(st),
                    "props": st["props"],
                    "prop_max": st["prop_max"],
                    "round_num": st["round"],
                    "sched_ctx": sched_ctx,
                    "arch_shop_stat_buy": True,
                    "week_no": sched_ctx["week_no"],
                    "next_week_trains": sched_ctx["next_week_trains"],
                    "is_final_single_weekend": is_final,
                    "gold_keep_unit_ev": 0.0 if is_final else 0.40,
                },
            )
            rem_override = 0 if is_final else ev.get_remaining_trains(st)
            wk_stats = {int(x["id"]): x for x in opt["value_items"] if x.get("cat") == "stat"}
            wk_eval_stat = opt["eval_shop_stat_item"]
            for iid in chosen_ids:
                for cnt_q in (1, 2):
                    direct = ev.calc_shop_stat_item_ev(
                        iid, st, strat, cnt=cnt_q, rem_trains_override=rem_override
                    )
                    wk_direct = wk_eval_stat(iid, cnt_q, st["props"])
                    self.assertEqual(wk_direct["ev"], direct["ev"])
                    self.assertEqual(wk_direct["real_gain"], direct["real_gain"])
                    self.assertEqual(wk_direct["next_props"], direct["next_props"])
                    self.assertEqual(wk_direct["tag"], direct["tag"])
                direct_1 = ev.calc_shop_stat_item_ev(
                    iid, st, strat, cnt=1, rem_trains_override=rem_override
                )
                if direct_1["ev"] <= 0.0:
                    # 满属性 0 EV 商品直算必含 ⚠️已满+0；若被 weekend_shop 收录则同样为 ev=0.0 且 tag 比特一致
                    self.assertIn("⚠️已满+0", direct_1["tag"])
                if iid in wk_stats:
                    self.assertEqual(wk_stats[iid]["ev"], direct_1["ev"])
                    self.assertEqual(wk_stats[iid]["tag"], direct_1["tag"])

    # ------------------------------------------------------------------
    # 契约 3：training vs rest 百目鬼与双阈值对称防双计
    # ------------------------------------------------------------------
    def test_contract_3_training_vs_rest_doumeki_and_dual_threshold_symmetry(self) -> None:
        cmds = [make_cmd(i, {100 + i: 22}, ps=-22, fail_rate=10) for i in range(1, 7)]

        # 1) 全 7 个周五（含决赛 R46）：带百目鬼时，训练侧均计 sat_risk_ev 且休息侧绝不重复触发望月蓄力救援
        for fri_r in (5, 12, 19, 26, 33, 40, 46):
            st_fri = make_state(
                exp_round=fri_r,
                round_no=max(1, min(32, int(fri_r * 0.72))),
                ps=52,
                gold=120,
                chapter_cfg_id=6,
                main_char_id=1013,  # 百目鬼
                teammate_char_ids=[1012, 1009, 1046, 1011],  # 望月 + 克拉丽丝双阈值
                char_talents={1012: {101201: 7}, 1009: {100901: 1}},
                store_items=[],
            )
            scored = ev.score_training_turn(st_fri, cmds, self.train_strat)
            rest_item = next(x for x in scored if x["idx"] == 0)
            train_1 = next(x for x in scored if x["idx"] == 1)
            self.assertIn("周六加训低体风险", train_1.get("reasons", ""), f"R{fri_r} 训练侧漏计百目鬼周六低体风险")
            self.assertNotIn("无药提前蓄力保望月", rest_item.get("reasons", ""), f"R{fri_r} 休息侧发生百目鬼周五双计")

        # 2) 周四 R11：带百目鬼后续还有周五+周六 2 训，休息望月/克拉丽丝救援分严格高于无百目鬼
        st_thu_dm = make_state(
            exp_round=11,
            round_no=8,
            ps=54,
            gold=120,
            chapter_cfg_id=6,
            main_char_id=1013,
            teammate_char_ids=[1012, 1009, 1046, 1011],
            char_talents={1012: {101201: 7}, 1009: {100901: 1}},  # 望月55 + 克拉丽丝60
            store_items=[],
        )
        st_thu_nodm = dict(st_thu_dm, main_char_id=1038, teammate_char_ids=[1012, 1009, 1046, 1011])
        rest_dm = next(x for x in ev.score_training_turn(st_thu_dm, cmds, self.train_strat) if x["idx"] == 0)
        rest_nodm = next(x for x in ev.score_training_turn(st_thu_nodm, cmds, self.train_strat) if x["idx"] == 0)
        self.assertGreater(rest_dm["score"], rest_nodm["score"])

    # ------------------------------------------------------------------
    # 契约 4：金币任务（gold < 680）+ 白神 2★ 折 0 金早退不屏蔽豁免
    # ------------------------------------------------------------------
    def test_contract_4_gold_task_early_return_allows_zero_gold_shirakami_only(self) -> None:
        base_st = make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=9,
            round=7,
            ps=110,
            gold=480,
            main_char_id=1019,
            teammate_char_ids=[1045, 1041, 1011, 1047],
            active_gold_task={"status": 1, "target": 650, "deadline_round": 31},
            building_levels_by_mat={21: 3, 22: 9, 23: 3},
            store_ppa={0: 10, 1: 10, 2: 35, 3: 35, 4: 35, 5: 35},
        )
        # 1) 混合货架：白神 2★ 折 0 金 (30057 price=0) + 常规付费属性货 (31008 price=80) + 白神付费 (30058 price=30)
        shelf_mixed = [
            {"id": 30057, "num": 1, "price": 0, "orig_price": 30},
            {"id": 30058, "num": 1, "price": 30, "orig_price": 30},
            {"id": 31008, "num": 1, "price": 80, "orig_price": 80},
        ]
        st_mix = dict(base_st, store_items=shelf_mixed)
        adv = ev.eval_weekday_store_stat_buy_advice(st_mix, shelf_mixed, strategy=self.store_strat)
        self.assertIsNotNone(adv, "650金任务期间含白神2★折0金货架不应被早退屏蔽")
        cand_ids = {int(c["id"]) for c in adv.get("candidates", [])}
        self.assertIn(30057, cand_ids)
        self.assertNotIn(31008, cand_ids, "650金任务现金线仍应拦截 80 金常规属性货")
        self.assertNotIn(30058, cand_ids, "650金任务现金线仍应拦截 30 金付费白神商品")

        # 2) 端到端 extract_weekday_shop_items 放行 30057 且总实付 = 0 金
        picked = ev.extract_weekday_shop_items(st_mix, scored_cmds=[], strategy=self.store_strat)
        self.assertTrue(any(int(x["id"]) == 30057 for x in picked))
        self.assertEqual(sum(int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1)) for x in picked), 0)

    # ------------------------------------------------------------------
    # 契约 5：望月 Lv7(55) + 克拉丽丝 Lv1(60) 双阈值平日与周末一致覆盖 60 体线
    # ------------------------------------------------------------------
    def test_contract_5_dual_threshold_covers_60_on_both_weekday_and_weekend(self) -> None:
        st_dual = make_state(
            exp_round=15,
            round_no=11,
            ps=57,
            gold=220,
            chapter_cfg_id=6,
            main_char_id=1012,
            teammate_char_ids=[1009, 1046, 1011, 1047],
            char_talents={1012: {101201: 7}, 1009: {100901: 1}},  # 望月55 + 克拉丽丝60
        )
        st_single = dict(st_dual, teammate_char_ids=[1046, 1011, 1047, 1038])  # 仅望月55

        pinfo_dual = ev.calc_lineup_ps_passive_turn_ev(st_dual)
        pinfo_single = ev.calc_lineup_ps_passive_turn_ev(st_single)
        self.assertEqual(pinfo_dual["thresh"], 60)
        self.assertEqual([th for th, _ in pinfo_dual["thresholds"]], [55, 60])
        self.assertEqual(pinfo_single["thresh"], 55)

        # 1) 平日：体力势能曲线在 56->61 跨 60 线区间双阈值显著高于单望月（55 线已满足不再吃 60 线奖励）
        dv_dual_wd = ev.calc_stamina_potential_delta(56, 61, st_dual, is_weekend=False)
        dv_single_wd = ev.calc_stamina_potential_delta(56, 61, st_single, is_weekend=False)
        self.assertGreater(dv_dual_wd, dv_single_wd)

        # 2) 平日商店留药线：ps=98 经两训推演残体 54（介于 55-5=50 与 60-5=55 之间），双阈值 60 线触发留药钱，单望月 55 线不触发
        shelf_pot = [{"id": 31001, "num": 1, "price": 50, "orig_price": 50}]
        st_dual_res = dict(st_dual, exp_round=17, round=12, ps=98, store_items=shelf_pot)
        st_single_res = dict(st_single, exp_round=17, round=12, ps=98, store_items=shelf_pot)
        sc_22 = [{"idx": 1, "name": "1号·投射", "score": 80.0, "cmd": {"ps": -22, "fail_rate": 0}}]
        res_dual_g, _ = ev.calc_weekday_shop_potion_reserve(st_dual_res, scored_cmds=sc_22)
        res_single_g, _ = ev.calc_weekday_shop_potion_reserve(st_single_res, scored_cmds=sc_22)
        self.assertGreater(res_dual_g, 0, "双阈值60体线在推演残体54时应触发留药预留")
        self.assertEqual(res_single_g, 0, "单望月55体线在推演残体54时不触发留药预留")

        # 3) 周末 DP（R48 末周百目鬼加训，ps=57）：双阈值（60体线）触发先喝稳药跨 60 线激活克拉丽丝被动，总 EV 严格高于单望月 55 体线
        st_wk_dual = make_wk_state(
            exp_round=48,
            round_no=32,
            ps=57,
            gold=100,
            weekend_day=1,
            chapter_cfg_id=6,
            main_char_id=1013,  # 百目鬼解锁周六加训
            teammate_char_ids=[1012, 1009, 1046, 1011],
            char_talents={1012: {101201: 7}, 1009: {100901: 1}},
            weekend_train=True,
            weekend_train_cmds=[make_cmd(i, {100 + i: 60 if i == 1 else 25}, ps=-20, fail_rate=0, mate_count=2 if i == 1 else 0) for i in range(1, 7)],
            store_items=shelf_pot,
            selections=default_weekend_selections(),
        )
        st_wk_single = dict(st_wk_dual, teammate_char_ids=[1012, 1046, 1011, 1038])
        wk_dual = ev.evaluate_weekend_and_shop(st_wk_dual, self.train_strat)
        wk_single = ev.evaluate_weekend_and_shop(st_wk_single, self.train_strat)
        self.assertGreater(
            wk_dual["best_ev"],
            wk_single["best_ev"],
            f"周末末训 ps=57 跨 60 体线时双阈值总 EV ({wk_dual['best_ev']}) 应高于单望月 ({wk_single['best_ev']})",
        )


class TestNonTrainingAndLowStarLampSyntheticGuards(unittest.TestCase):
    """本地稀缺归档场景合成回归守卫（gacha_flow / minigame_flow / 0★~1★ 低星灯）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.train_strat = _load_strat("training_flow")
        cls.store_strat = _load_strat("store_flow")
        cls.gacha_strat = _load_strat("gacha_flow")
        cls.mg_strat = _load_strat("minigame_flow")

    def test_gacha_flow_end_to_end_weekend_and_weekday_budget_conservation(self) -> None:
        # 羽濑川(1029) + 野上(1037) + 和歌(1036) 扭蛋流核心阵容
        shelf = [
            {"id": 1002, "num": 1, "price": 50, "orig_price": 50},
            {"id": 1113, "num": 1, "price": 75, "orig_price": 75},
            {"id": 1001, "num": 2, "price": 30, "orig_price": 30},
        ]
        for gold in (60, 140, 260):
            st_wk = make_wk_state(
                exp_round=13,
                round_no=9,
                ps=85,
                gold=gold,
                weekend_day=1,
                main_char_id=1029,
                teammate_char_ids=[1037, 1036, 1012, 1046],
                char_talents={1029: {102901: 6}, 1037: {103701: 6}, 1036: {103601: 6}},
                store_items=shelf,
                gashapon_list=[
                    {"idx": 1, "cfg_id": 109, "price": 60, "mates": 1},
                    {"idx": 2, "cfg_id": 1126, "price": 80, "mates": 0},
                    {"idx": 3, "cfg_id": 16, "price": 120, "mates": 2},
                ],
                selections=default_weekend_selections(),
            )
            wk = ev.evaluate_weekend_and_shop(st_wk, self.gacha_strat)
            self.assertTrue(math.isfinite(float(wk["best_ev"])))
            self.assertTrue(bool(wk.get("best_compact")))
            shelf_p = {it["id"]: it["price"] for it in shelf}
            wk_spend = sum(
                int(b.get("price", shelf_p.get(int(b.get("id", 0)), 0)) or 0) * max(1, int(b.get("qty", b.get("count", 1)) or 1))
                for b in (wk.get("recommended_shop_buys") or [])
            )
            self.assertLessEqual(wk_spend, _weekend_effective_budget_cap(st_wk, wk))

            # 平日买单同样预算守恒且无异常
            st_wd = dict(st_wk, exp_round=10, round_type=1, weekend_day=0, ps=45)
            cmds = [make_cmd(i, {100 + i: 25}, ps=-20, fail_rate=25) for i in range(1, 7)]
            scored = ev.score_training_turn(st_wd, cmds, self.gacha_strat)
            self.assertTrue(all(math.isfinite(float(x["score"])) for x in scored))
            wd_items = ev.extract_weekday_shop_items(st_wd, scored_cmds=scored, strategy=self.gacha_strat)
            wd_spend = sum(int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1)) for x in wd_items)
            self.assertLessEqual(wd_spend, _weekday_effective_budget_cap(st_wd, wd_items))

    def test_minigame_flow_end_to_end_monotonicity_and_budget_conservation(self) -> None:
        # 稻叶(1027) + 林原(1030) 小游戏流核心阵容
        shelf = [
            {"id": 1002, "num": 1, "price": 50, "orig_price": 50},
            {"id": 1003, "num": 1, "price": 70, "orig_price": 70},
        ]
        prev_ev = None
        for gold in (70, 140, 240, 360):
            st_wk = make_wk_state(
                exp_round=20,
                round_no=14,
                ps=90,
                gold=gold,
                weekend_day=1,
                main_char_id=1027,
                teammate_char_ids=[1030, 1012, 1046, 1011],
                char_talents={1027: {102701: 6}, 1030: {103001: 6}},
                store_items=shelf,
                minigame_list=[
                    {"idx": 1, "game_id": 1, "price": 60, "mates": 1},
                    {"idx": 2, "game_id": 2, "price": 80, "mates": 2},
                    {"idx": 3, "game_id": 4, "price": 150, "mates": 0},
                ],
                selections=default_weekend_selections(),
            )
            wk = ev.evaluate_weekend_and_shop(st_wk, self.mg_strat)
            self.assertTrue(math.isfinite(float(wk["best_ev"])))
            if prev_ev is not None:
                self.assertGreaterEqual(wk["best_ev"], prev_ev - 0.15, f"minigame_flow 预算单调性违背: gold={gold}")
            prev_ev = wk["best_ev"]
            shelf_p = {it["id"]: it["price"] for it in shelf}
            wk_spend = sum(
                int(b.get("price", shelf_p.get(int(b.get("id", 0)), 0)) or 0) * max(1, int(b.get("qty", b.get("count", 1)) or 1))
                for b in (wk.get("recommended_shop_buys") or [])
            )
            self.assertLessEqual(wk_spend, _weekend_effective_budget_cap(st_wk, wk))

    def test_low_star_lamp_0_and_1_star_synthetic_blizzard_guard(self) -> None:
        # 合成雪原 ch6 0★ / 1★ 低星灯（含训练、平日休息、平日商店、周末 DP 全链路守卫）
        shelf = [
            {"id": 31008, "num": 1, "price": 80, "orig_price": 80},
            {"id": 31007, "num": 1, "price": 40, "orig_price": 40},
            {"id": 31001, "num": 1, "price": 50, "orig_price": 50},
        ]
        ev_by_star = {}
        for star in (0, 1, 3):
            st_wd = make_blizzard_state(
                chapter_cfg_id=6,
                exp_round=10,
                round=7,
                ps=80,
                gold=150,
                has_lamp=True,
                lamp_trammel=45,
                lamp_awake_level=star,
                lamp_break_level=star,
                building_levels_by_mat={21: 1, 22: 2, 23: 2},
                building_materials={21: 5, 22: 15, 23: 15},
                store_items=shelf,
                store_ppa={0: 5, 1: 5, 2: 20},
            )
            cmds = [
                make_blizzard_cmd(i, currency_tbl={22: 10} if i == 1 else {21: 8}, has_xiaodeng=(i == 1))
                for i in range(1, 7)
            ]
            scored = ev.score_training_turn(st_wd, cmds, self.train_strat)
            self.assertTrue(scored and all(math.isfinite(float(x["score"])) for x in scored))
            mat_ev = ev.calc_blizzard_building_material_ev(cmds[0], st_wd, self.train_strat)["ev"]
            ev_by_star[star] = mat_ev

            # 平日商店预算守恒 + tip 无崩溃
            wd_items = ev.extract_weekday_shop_items(st_wd, scored_cmds=scored, strategy=self.store_strat)
            wd_spend = sum(int(x.get("price", 0) or 0) * max(1, int(x.get("count", 1) or 1)) for x in wd_items)
            self.assertLessEqual(wd_spend, _weekday_effective_budget_cap(st_wd, wd_items))
            tip = ev.format_weekday_shop_tip(st_wd, scored_cmds=scored, strategy=self.store_strat)
            self.assertIsInstance(tip, str)

            # 周末 DP 无崩溃、无 NaN 且预算守恒
            st_wk = dict(
                st_wd,
                exp_round=13,
                round=9,
                round_type=2,
                weekend_day=1,
                weekend_selections=default_weekend_selections(),
                gashapon_list=[{"idx": 1, "cfg_id": 109, "price": 60, "mates": 0}],
            )
            wk = ev.evaluate_weekend_and_shop(st_wk, self.store_strat)
            self.assertTrue(math.isfinite(float(wk["best_ev"])))
            shelf_p = {it["id"]: it["price"] for it in shelf}
            wk_spend = sum(
                int(b.get("price", shelf_p.get(int(b.get("id", 0)), 0)) or 0) * max(1, int(b.get("qty", b.get("count", 1)) or 1))
                for b in (wk.get("recommended_shop_buys") or [])
            )
            self.assertLessEqual(wk_spend, _weekend_effective_budget_cap(st_wk, wk))

        # 3★ 满觉灯建筑赠礼增益应严格高于 0★ / 1★ 低星灯
        self.assertGreater(ev_by_star[3], ev_by_star[0])
        self.assertGreaterEqual(ev_by_star[1], ev_by_star[0] - 1e-6)

    def test_contract_turn_context_and_chapter_calendar_alignment(self):
        """
        刀 4 契约守卫：只读 TurnContext 与 L1 统一日历/刷店前夜/清仓判定必须在 ch5/ch6/ch7
        所有关键边界点保持精准口径隔离（严禁混同 W1~W5 周五、ch6 打工周五、含决赛周尾周五与刷店前夜）。
        """
        from ev.primitives import (
            is_bliz_shop_cycle_terminal_weekday,
            is_bliz_weekday_pre_refresh_eve,
            is_final_clearance_round,
            is_shop_refresh_eve,
        )
        from ev.strategy import TurnContext, build_turn_context

        # 1. 雪原大师 ch6 R40（W6 雪灯祭周五）：含打工周五、含周尾平日训、非 W1~W5 常规周五、非清仓
        st_ch6_r40 = make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=40,
            round=26,
            teammate_char_ids=[1012, 1009, 1037, 1013],  # 望月 + 克拉丽丝 + 野上 + 百目鬼
            char_talents={1012: {101201: 7}, 1009: {100901: 1}},
        )
        ctx6_40 = build_turn_context(st_ch6_r40, self.store_strat)
        self.assertIsInstance(ctx6_40, TurnContext)
        self.assertTrue(ctx6_40.is_bliz)
        self.assertEqual(ctx6_40.chapter_cfg_id, 6)
        self.assertEqual(ctx6_40.arch_key, "store")
        self.assertTrue(ctx6_40.has_dm)
        self.assertTrue(ctx6_40.has_nogami)
        self.assertEqual([th for th, _ in ctx6_40.lineup_ps_thresholds], [55, 60])
        self.assertFalse(ctx6_40.is_regular_w1_w5_fri)
        self.assertTrue(ctx6_40.is_bliz_work_fri)
        self.assertTrue(ctx6_40.is_week_last_weekday)
        self.assertTrue(ctx6_40.is_fri_before_sat_dm)
        self.assertFalse(ctx6_40.is_week_last_train)  # 带百目鬼时次日周六 R41 还能加训
        self.assertFalse(ctx6_40.is_clearance)

        # 2. 雪原普通 ch7 R40（终训周五）：不含打工周五（ch7 W6 非常规打工衔接），但属周尾且无 R46
        st_ch7_r40 = make_blizzard_state(
            chapter_cfg_id=7,
            exp_round=40,
            round=26,
            teammate_char_ids=[1013],
        )
        ctx7_40 = build_turn_context(st_ch7_r40, self.store_strat)
        self.assertEqual(ctx7_40.chapter_cfg_id, 7)
        self.assertFalse(ctx7_40.is_bliz_work_fri)
        self.assertTrue(ctx7_40.is_week_last_weekday)
        self.assertTrue(ctx7_40.is_week_last_train)  # ch7 R40 即使带百目鬼也已是本周最后平日训标记
        self.assertTrue(ctx7_40.is_fri_before_sat_dm)

        # 3. 刷店前夜与清仓区分：ch7 R43 属于清仓 + 平日刷店前夜 + 全口径刷店前夜；ch6 R43 则全为 False
        st_ch7_r43 = make_blizzard_state(chapter_cfg_id=7, exp_round=43, round=28)
        st_ch6_r43 = make_blizzard_state(chapter_cfg_id=6, exp_round=43, round=28)
        self.assertTrue(is_final_clearance_round(st_ch7_r43, 43))
        self.assertTrue(is_bliz_weekday_pre_refresh_eve(st_ch7_r43, 43))
        self.assertTrue(is_shop_refresh_eve(st_ch7_r43, 43))
        self.assertFalse(is_final_clearance_round(st_ch6_r43, 43))
        self.assertFalse(is_bliz_weekday_pre_refresh_eve(st_ch6_r43, 43))
        self.assertFalse(is_shop_refresh_eve(st_ch6_r43, 43))

        # 4. ch6 R44（固定刷店前夜，非清仓）vs ch6 R46（终盘无周期延后窗，非平日刷店前夜）vs ch6 R48（终局清仓）
        st_ch6_r44 = make_blizzard_state(chapter_cfg_id=6, exp_round=44, round=29)
        st_ch6_r46 = make_blizzard_state(chapter_cfg_id=6, exp_round=46, round=30)
        st_ch6_r48 = make_blizzard_state(chapter_cfg_id=6, exp_round=48, round=31)
        self.assertTrue(is_bliz_weekday_pre_refresh_eve(st_ch6_r44, 44))
        self.assertTrue(is_bliz_shop_cycle_terminal_weekday(st_ch6_r44, 44))
        self.assertFalse(is_final_clearance_round(st_ch6_r44, 44))
        self.assertFalse(is_bliz_weekday_pre_refresh_eve(st_ch6_r46, 46))
        self.assertTrue(is_bliz_shop_cycle_terminal_weekday(st_ch6_r46, 46))
        self.assertTrue(is_final_clearance_round(st_ch6_r48, 48))
        self.assertTrue(is_shop_refresh_eve(st_ch6_r48, 48))

        # 5. 老剧本 ch5 R09/R46/R48 隔离：绝不误触发雪原分支
        st_ch5_r46 = {"chapter_cfg_id": 5, "exp_round": 46, "round": 30, "teammate_char_ids": [1013]}
        ctx5_46 = build_turn_context(st_ch5_r46, self.train_strat)
        self.assertFalse(ctx5_46.is_bliz)
        self.assertEqual(ctx5_46.chapter_cfg_id, 5)
        self.assertFalse(ctx5_46.is_bliz_work_fri)
        self.assertFalse(ctx5_46.is_bliz_weekday_pre_refresh_eve)
        self.assertTrue(ctx5_46.is_week_last_weekday)
        self.assertTrue(ctx5_46.is_week_last_train)
        self.assertFalse(ctx5_46.is_clearance)
        self.assertTrue(is_final_clearance_round({"chapter_cfg_id": 5, "exp_round": 48}, 48))


if __name__ == "__main__":
    unittest.main()
