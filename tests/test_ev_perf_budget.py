#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
tests/test_ev_perf_budget.py — EV 单帧算力防爆压力预算与顶层 _focus_override 固化护栏。

覆盖 4 个最坏实局压力态（满 8 件高库存 + 六维 93% 近顶 + 2★岚山 + 日向 + 高金 520）：
1. 平日训练 + 满架商店；
2. W5/W6 双步周末 DP；
3. R48 终局岚山先探 + 打工；
4. R49 终店清仓。
"""

from __future__ import annotations

import os
import sys
import time
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(PROJECT_ROOT, "src")
for _p in (TESTS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import coach_catalogs as cc  # noqa: E402
import ev_engine as ev  # noqa: E402
from _ev_fixtures import make_blizzard_cmd, make_blizzard_state  # noqa: E402

FRAME_BUDGET_MS = 200.0

_FULL_8_SHELF = [
    {"id": 31036, "num": 2, "price": 70, "orig_price": 100},
    {"id": 31077, "num": 2, "price": 70, "orig_price": 100},
    {"id": 31011, "num": 2, "price": 30, "orig_price": 60},
    {"id": 31007, "num": 2, "price": 40, "orig_price": 70},
    {"id": 31075, "num": 2, "price": 30, "orig_price": 60},
    {"id": 31015, "num": 2, "price": 30, "orig_price": 60},
    {"id": 31053, "num": 2, "price": 40, "orig_price": 70},
    {"id": 31039, "num": 1, "price": 45, "orig_price": 70},
]

_NEAR_CAP_PROPS = {101: 2420, 102: 2235, 103: 2140, 104: 2465, 105: 2930, 106: 2235}
_NEAR_CAP_MAX = {101: 2600, 102: 2400, 103: 2300, 104: 2650, 105: 3150, 106: 2400}

_STRESS_GASHAPON = [
    {"idx": 1, "cfg_id": 30005, "price": 60, "bought": 0, "mates": 1},
    {"idx": 2, "cfg_id": 30021, "price": 80, "bought": 0, "mates": 1},
    {"idx": 3, "cfg_id": 30052, "price": 120, "bought": 0, "mates": 0},
]

_STRESS_MINIGAMES = [
    {"idx": 1, "game_id": 12, "price": 60, "mates": 1},
    {"idx": 2, "game_id": 13, "price": 80, "mates": 0},
    {"idx": 3, "game_id": 14, "price": 100, "mates": 1},
]

_STRESS_WORK_SALARIES = {
    104: {"base_gold": 80, "tips_gold": 20, "total_gold": 100, "work_level": 1, "work_cnt": 1, "ps_cost": 0},
    105: {"base_gold": 180, "tips_gold": 50, "total_gold": 230, "work_level": 3, "work_cnt": 7, "ps_cost": -25},
}


def _make_stress_state(**overrides) -> dict:
    base = dict(
        chapter_cfg_id=6,
        exp_round=39,
        round=25,
        round_type=1,
        weekend_day=0,
        ps=95,
        ps_max=130,
        gold=520,
        temperature=-6,
        main_char_id=1011,
        teammate_char_ids=[1030, 1019, 1041, 1045],
        char_talents={1041: {104101: 5, 10412: 1}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
        props=dict(_NEAR_CAP_PROPS),
        prop_max=dict(_NEAR_CAP_MAX),
        building_levels_by_mat={21: 9, 22: 10, 23: 7},
        store_ppa={0: 36, 1: 36, 2: 68, 3: 68, 4: 68, 5: 68},
        item_restock_tbl={31039: 2},
        store_items=[dict(it) for it in _FULL_8_SHELF],
        work_base_salaries={k: dict(v) for k, v in _STRESS_WORK_SALARIES.items()},
        gashapon_list=[dict(g) for g in _STRESS_GASHAPON],
        minigame_list=[dict(m) for m in _STRESS_MINIGAMES],
    )
    base.update(overrides)
    return make_blizzard_state(**base)


def _make_6_stress_cmds() -> list[dict]:
    return [
        make_blizzard_cmd(1, gains={101: 48, 105: 18}, ps=-24, fail_rate=0, preview_temperature=5, sup_count=2),
        make_blizzard_cmd(2, gains={102: 44, 106: 16}, ps=-22, fail_rate=0, preview_temperature=4, sup_count=1),
        make_blizzard_cmd(3, gains={103: 42, 101: 14}, ps=-20, fail_rate=0, preview_temperature=4, sup_count=1),
        make_blizzard_cmd(4, gains={104: 46, 102: 15}, ps=-24, fail_rate=0, preview_temperature=5, sup_count=2),
        make_blizzard_cmd(5, gains={105: 40, 103: 15}, ps=-18, fail_rate=0, preview_temperature=3, sup_count=1),
        make_blizzard_cmd(6, gains={106: 34, 104: 12}, ps=10, fail_rate=0, preview_temperature=2, sup_count=1),
    ]


class TestEvPerfBudget(unittest.TestCase):
    def setUp(self) -> None:
        self.strat = ev.load_strategy("store_flow")
        self.strat.pop("_focus_override", None)

    def test_four_worst_case_stress_frames_under_budget(self) -> None:
        cmds = _make_6_stress_cmds()

        # 1) 平日训 + 满 8 件高库存商店
        st_wd = _make_stress_state(exp_round=39, round=25, round_type=1, weekend_day=0)
        t0 = time.perf_counter()
        scored_wd = ev.score_training_turn(st_wd, cmds, self.strat)
        shop_wd = ev.extract_weekday_shop_items(st_wd, scored_cmds=scored_wd, strategy=self.strat)
        wd_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(scored_wd)
        self.assertIsInstance(shop_wd, list)
        self.assertLess(wd_ms, FRAME_BUDGET_MS, f"平日训+满架商店超预算: {wd_ms:.1f}ms")

        # 2) W5/W6 双步周末 DP（周六 1/2，含满架商店+扭蛋+街机+打工+加训）
        st_wk = _make_stress_state(
            exp_round=34, round=22, round_type=2, weekend_day=1, weekend_train=True, weekend_train_cmds=cmds
        )
        t0 = time.perf_counter()
        adv_wk = ev.evaluate_weekend_and_shop(st_wk, self.strat)
        wk_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(adv_wk.get("headline"))
        self.assertLess(wk_ms, FRAME_BUDGET_MS, f"W5/W6 双步周末超预算: {wk_ms:.1f}ms")

        # 3) R48 终局岚山先探 + 打工
        st_r48 = _make_stress_state(
            exp_round=48, round=31, round_type=2, weekend_day=1, temperature=-1
        )
        t0 = time.perf_counter()
        adv_r48 = ev.evaluate_weekend_and_shop(st_r48, self.strat)
        r48_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(adv_r48.get("headline"))
        self.assertLess(r48_ms, FRAME_BUDGET_MS, f"R48 终局岚山先探+打工超预算: {r48_ms:.1f}ms")

        # 4) R49 终店清仓
        st_r49 = _make_stress_state(
            exp_round=49, round=32, round_type=3, weekend_day=0, temperature=-1
        )
        t0 = time.perf_counter()
        plan_r49 = ev.plan_final_match_shop_clearance(st_r49, self.strat, avail_gold=520)
        r49_ms = (time.perf_counter() - t0) * 1000.0
        self.assertIsInstance(plan_r49, dict)
        self.assertLess(r49_ms, FRAME_BUDGET_MS, f"R49 终店清仓超预算: {r49_ms:.1f}ms")

    def test_top_level_entrypoints_freeze_focus_override_and_preserve_dual_track(self) -> None:
        cmds = _make_6_stress_cmds()
        st_wd = _make_stress_state(exp_round=39, round=25, round_type=1, weekend_day=0)
        st_r48 = _make_stress_state(exp_round=48, round=31, round_type=2, weekend_day=1, temperature=-1)

        # 未开启专项时：顶层入口只刷新一次磁盘焦点，且不篡改调用方传入的 strategy
        with mock.patch.object(cc, "_refresh_active_focus_if_stale", wraps=cc._refresh_active_focus_if_stale) as spy:
            ev.score_training_turn(st_wd, cmds, self.strat)
            self.assertEqual(spy.call_count, 1, f"score_training_turn 内层不应重复 stat 磁盘焦点: {spy.call_count}")
            self.assertNotIn("_focus_override", self.strat)

            spy.reset_mock()
            ev.evaluate_weekend_and_shop(st_r48, self.strat)
            self.assertEqual(spy.call_count, 1, f"evaluate_weekend_and_shop 内层不应重复 stat 磁盘焦点: {spy.call_count}")
            self.assertNotIn("_focus_override", self.strat)

        # 开启专项时：依然只 stat 1 次磁盘焦点，且完整保留双轨对照标注（focus_delta / base_score）
        orig_focus = dict(cc._ACTIVE_FOCUS_CFG)
        try:
            cc._ACTIVE_FOCUS_CFG["stat"] = 101
            cc._ACTIVE_FOCUS_CFG["bonus"] = 1.35
            with mock.patch.object(cc, "_refresh_active_focus_if_stale", return_value=None) as spy_on:
                scored_on = ev.score_training_turn(st_wd, cmds, self.strat)
                self.assertEqual(spy_on.call_count, 1)
                self.assertTrue(any("base_score" in item and "focus_delta" in item for item in scored_on))
        finally:
            cc._ACTIVE_FOCUS_CFG.clear()
            cc._ACTIVE_FOCUS_CFG.update(orig_focus)


if __name__ == "__main__":
    unittest.main()
