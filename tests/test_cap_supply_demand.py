#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
专项回归单测：笔记与器材推荐「供需上限截断 + 踏雪强化自适应 + 双向联动」
"""

import json
import os
import sys
import unittest

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
SRC_DIR = os.path.join(BASE_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import cap_supply_demand as csd
import dashboard_server as ds
import equipment_advisor as eq_adv
import note_advisor as na


def _mk_note(
    nid: str,
    aid: int,
    name: str,
    rank: int,
    score: int,
    *,
    sp_kind: str = "superpower",
    sp_star: int = 3,
    cap: dict | None = None,
    stat: dict | None = None,
    cap_stars: dict | None = None,
    harmony: dict | None = None,
    friend: str = "",
) -> dict:
    se = []
    if sp_kind == "snow_exp" and sp_star > 0:
        eid = 321 if rank >= 7 else (320 if rank == 6 else 319)
        se.append({"entry_id": eid, "name": "雪原的历练", "star": sp_star, "type": 104})
    elif sp_kind == "superpower" and sp_star > 0:
        se.append({"entry_id": 314, "name": "经理的超能力", "star": sp_star, "type": 103})
    return {
        "note_id": str(nid),
        "actor_id": int(aid),
        "actor_name": name,
        "rank": int(rank),
        "score": int(score),
        "friend": friend,
        "precision_layer": "log_gt",
        "harmony_targets": dict(harmony or {}),
        "harmony_entries": {},
        "cap_bonuses": dict(cap or {}),
        "cap_stars": dict(cap_stars or {}),
        "stat_bonuses": dict(stat or {}),
        "special_entries": se,
        "skill_entries": [],
    }


class TestCapSupplyDemandAndSynergy(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.chars, cls.rules, cls.rel_scores = na.load_static_db()[:3]
        cls.guide_db, _, _ = eq_adv.load_equip_data(force_reload=True)
        cls.equips = cls.guide_db["equipments"]

    def test_pace_adaptive_monotonicity_low_mid_high(self) -> None:
        """练度自适应单调性：低练度(8.5k面板≈9.5k原始)上限救回<5 Rank → 中高(11k面板≈14.5k原始)显著抬升 → 顶配(12.5k+≈17.5k原始)成为核心驱动力。"""
        # 白神(1045) 推荐属性：防守(103)/运控(105)
        char_obj = self.chars[1045]
        cap_t1 = ((103, 160, 3),)
        cap_t2 = ((105, 160, 3),)

        ctx_low = csd.build_supply_demand_context(
            char_obj, archetype="store", raw_total_override=9500.0, enhance_lv=200
        )
        ctx_mid = csd.build_supply_demand_context(
            char_obj, archetype="store", raw_total_override=14500.0, enhance_lv=200
        )
        ctx_hi = csd.build_supply_demand_context(
            char_obj, archetype="store", raw_total_override=17500.0, enhance_lv=200
        )

        ev_low = csd.calc_note_cap_and_stat_ev(
            ctx_low, cap_t1, (), cap_t2, (), total_compat=40, expected_triggers=37.5, sp_ev_per_round=0.0
        )
        ev_mid = csd.calc_note_cap_and_stat_ev(
            ctx_mid, cap_t1, (), cap_t2, (), total_compat=40, expected_triggers=37.5, sp_ev_per_round=0.0
        )
        ev_hi = csd.calc_note_cap_and_stat_ev(
            ctx_hi, cap_t1, (), cap_t2, (), total_compat=40, expected_triggers=37.5, sp_ev_per_round=0.0
        )

        self.assertLess(ev_low["cap_saved_rank"], 5.0)
        self.assertGreater(ev_mid["cap_saved_rank"], ev_low["cap_saved_rank"] + 50.0)
        self.assertGreater(ev_hi["cap_saved_rank"], ev_mid["cap_saved_rank"] + 200.0)
        self.assertGreater(ev_hi["cap_saved_rank"], 350.0)

    def test_snow_enhance_three_tier_adaptation(self) -> None:
        """踏雪游龙三档自适应：<230保1雪(1雪+1彩超+双对口上限稳赢0上限雪2)、230~409抬次雪、>=410保2雪且优选对口上限。"""
        # 目标角色 1045（白神，推荐 防守103 / 运控105）
        own_notes = {
            # 雪原1：带对口防守上限 160 (3★)
            "snow_good": _mk_note("snow_good", 1005, "搭档A", 6, 610, sp_kind="snow_exp", sp_star=2, cap={"103": 160}),
            # 雪原2：0 对口上限（带无关弹跳上限）
            "snow_zero_cap": _mk_note("snow_zero_cap", 1012, "搭档B", 6, 600, sp_kind="snow_exp", sp_star=2, cap={"102": 150}),
            # 雪原3：带对口运控上限 160 (3★)
            "snow_good_2": _mk_note("snow_good_2", 1013, "搭档C", 6, 595, sp_kind="snow_exp", sp_star=2, cap={"105": 160}),
            # 老彩3★超能力 + 对口运控上限 160 (3★)
            "east_god": _mk_note("east_god", 1014, "搭档D", 7, 680, sp_kind="superpower", sp_star=3, cap={"105": 160}),
        }
        # 先构造不含 snow_good_2 的池子测 <230 档：1雪+1彩超+双对口上限 稳赢 0对口上限雪2
        pool_mix = {
            "min_kept_rank": 5,
            "own_notes": {
                "snow_good": own_notes["snow_good"],
                "snow_zero_cap": own_notes["snow_zero_cap"],
                "east_god": own_notes["east_god"],
            },
            "borrowed_notes": {},
        }
        # 高流速（15000）放大撞顶需求
        pace_hi = {"ch6:store": {"theory_raw_total": 14000.0, "prior_pace_scale": 1.12, "source": "warroom_bayes"}}

        adv_lv3 = na.recommend_notes_for_character(
            1045, self.chars, self.rules, self.rel_scores, pool_mix,
            archetype="store", pace_prior_tbl=pace_hi, enhance_lv=180,
        )
        top_lv3 = adv_lv3["pure_own_combos"][0]
        self.assertEqual(top_lv3["snow_floor"], 1)
        self.assertEqual(top_lv3["snow_exp_count"], 1, "<230 档应选 1雪原+1彩3★对口上限 黄金混搭")
        self.assertEqual({top_lv3["note1"]["note_id"], top_lv3["note2"]["note_id"]}, {"snow_good", "east_god"})

        # 230~409 档：检查 second_snow_bonus 抬升至 120.0（对比 <230 档 35.0）
        pol_lv3 = csd.get_snow_policy(229, chapter=6)
        pol_lv4 = csd.get_snow_policy(230, chapter=6)
        pol_lv5 = csd.get_snow_policy(410, chapter=6)
        self.assertEqual((pol_lv3["min_snow_floor"], pol_lv3["second_snow_bonus"]), (1, 35.0))
        self.assertEqual((pol_lv4["min_snow_floor"], pol_lv4["second_snow_bonus"]), (1, 120.0))
        self.assertEqual((pol_lv5["min_snow_floor"], pol_lv5["second_snow_bonus"]), (2, 120.0))

        # >=410 档：自动进阶保底 2 雪，且在双雪原内部优选双对口上限（snow_good + snow_good_2 稳赢 snow_good + snow_zero_cap）
        pool_full = {"min_kept_rank": 5, "own_notes": own_notes, "borrowed_notes": {}}
        adv_lv5 = na.recommend_notes_for_character(
            1045, self.chars, self.rules, self.rel_scores, pool_full,
            archetype="store", pace_prior_tbl=pace_hi, enhance_lv=420,
        )
        top_lv5 = adv_lv5["pure_own_combos"][0]
        self.assertEqual(top_lv5["snow_floor"], 2)
        self.assertEqual(top_lv5["snow_exp_count"], 2, ">=410 档应强制保底 2 本雪原")
        self.assertEqual({top_lv5["note1"]["note_id"], top_lv5["note2"]["note_id"]}, {"snow_good", "snow_good_2"})

    def test_equip_to_note_synergy_three_awareness_cards_lifts_awareness_cap_notes(self) -> None:
        """器材→笔记联动：带 3 张意识器材（即使意识不是白神推荐维）时，笔记推荐自动把意识上限组合顶进 Top 3。"""
        # 白神(1045) 推荐属性是 防守(103)/运控(105)，意识(106) 并非推荐维
        own_notes = {
            "base_own": _mk_note("base_own", 1005, "搭档A", 7, 640, sp_kind="superpower", sp_star=3, cap={"106": 160}),
        }
        # 造 16 本同角色不同上限的借用笔记（同时检验大池剪枝不会误杀高压非推荐维意识上限卡！）
        borrowed = {}
        for i in range(14):
            dim = str(101 + (i % 5))  # 101..105 非意识
            borrowed[f"b_other_{i}"] = _mk_note(
                f"b_other_{i}", 1012, "搭档B", 7, 650 + i, sp_kind="superpower", sp_star=3, cap={dim: 155}
            )
        borrowed["b_aware_cap"] = _mk_note(
            "b_aware_cap", 1012, "搭档B", 7, 620, sp_kind="superpower", sp_star=3, cap={"106": 165}
        )
        pool = {"min_kept_rank": 5, "own_notes": own_notes, "borrowed_notes": borrowed}

        # 带 3 张无上限意识器材（模拟训练流/PVP 3+1 堆叠意识）+ 偏科意识
        three_aware_equips = [
            {"id": 11010, "break_level": 4, "awake_level": 3},
            {"id": 16001, "stat_id": 106, "preferred_training": "意识", "break_level": 4, "awake_level": 0},
            {"id": 16002, "stat_id": 106, "preferred_training": "意识", "break_level": 4, "awake_level": 0},
            {"id": 16003, "stat_id": 106, "preferred_training": "意识", "break_level": 4, "awake_level": 0},
            {"id": 13001, "stat_id": 103, "preferred_training": "防守", "break_level": 4, "awake_level": 0},
        ]
        pace_train = {"ch6:training": {"theory_raw_total": 14000.0, "prior_pace_scale": 1.15, "source": "warroom_bayes"}}
        adv = na.recommend_notes_for_character(
            1045, self.chars, self.rules, self.rel_scores, pool,
            archetype="training", equip_cards=three_aware_equips, focus_stat="意识", pace_prior_tbl=pace_train,
        )
        top3_n2 = [c["note2"]["note_id"] for c in adv["borrow_combos"][:3]]
        self.assertIn("b_aware_cap", top3_n2, "带 3 张意识器材且偏科意识时，意识上限借用笔记必须进入 Top 3")
        self.assertEqual(adv["borrow_combos"][0]["note2"]["note_id"], "b_aware_cap")
        self.assertGreater(adv["borrow_combos"][0]["cap_saved_rank"], 100.0)

    def test_joint_conservation_and_stress_test_with_and_without_awareness_cap_notes(self) -> None:
        """联合寻优守恒性与压力测试：有意识上限笔记时 3意识含上限卡胜出；清空后 3意识无上限卡残余撞顶暴跌并被劝退。"""
        # 构造三套候选器材（刻意让三套基础分接近，以纯验证供需截断与守恒寻优）
        eq_lamp = {"equip": self.equips["11010"], "break_level": 4, "base_power_score": 999.0, "total_score": 999.0, "is_borrow": True}
        eq_cap_aware = {"equip": self.equips["36001"], "break_level": 4, "owned_info": {"break_level": 4, "awake_level": 1}, "base_power_score": 92.0, "total_score": 92.0}
        # 用 2 张无上限的意识卡与 1 张非意识无上限防守卡构造对比
        aware_plain_a = {"equip": {"id": 99001, "name": "纯意识A", "preferred_training": "意识", "stat_id": 106}, "break_level": 4, "base_power_score": 96.0, "total_score": 96.0}
        aware_plain_b = {"equip": {"id": 99002, "name": "纯意识B", "preferred_training": "意识", "stat_id": 106}, "break_level": 4, "base_power_score": 96.0, "total_score": 96.0}
        aware_plain_c = {"equip": {"id": 99003, "name": "纯意识C", "preferred_training": "意识", "stat_id": 106}, "break_level": 4, "base_power_score": 97.0, "total_score": 97.0}
        def_plain_a = {"equip": {"id": 99004, "name": "纯防守A", "preferred_training": "防守", "stat_id": 103}, "break_level": 4, "base_power_score": 82.0, "total_score": 82.0}
        spd_plain_a = {"equip": {"id": 99005, "name": "纯运控A", "preferred_training": "运控", "stat_id": 105}, "break_level": 4, "base_power_score": 82.0, "total_score": 82.0}

        cands = {
            "tri_aware_with_cap": [eq_lamp, eq_cap_aware, aware_plain_a, aware_plain_b, def_plain_a],
            "tri_aware_no_cap": [eq_lamp, aware_plain_c, aware_plain_a, aware_plain_b, def_plain_a],
            "balanced_22": [eq_lamp, eq_cap_aware, aware_plain_a, def_plain_a, spd_plain_a],
        }
        pace_high = {"ch6:training": {"theory_raw_total": 11200.0, "prior_pace_scale": 1.12, "source": "warroom_bayes"}}

        # 场景 A：笔记池有充足 40 满档双意识上限笔记（龙宫寺 1002：意识为推荐主维之一）
        pool_with_aware = {
            "min_kept_rank": 5,
            "own_notes": {
                "o1": _mk_note("o1", 1030, "真崎", 7, 650, sp_kind="superpower", sp_star=3, cap={"106": 165}, harmony={"1002": 3}),
            },
            "borrowed_notes": {
                "b1": _mk_note("b1", 1007, "闪堂", 7, 650, sp_kind="superpower", sp_star=3, cap={"106": 165}, harmony={"1002": 3}),
            },
        }
        res_with = na.recommend_joint_plan(
            1002,
            note_pool=pool_with_aware,
            chars=self.chars,
            rules=self.rules,
            rel_scores=self.rel_scores,
            archetype="training",
            focus_stat="意识",
            pace_prior_tbl=pace_high,
            candidate_loadouts=cands,
        )
        # 严守守恒铁律：对每个候选验证 joint_net_rank == equip_base_power + note_non_cap_rank - residual_overflow
        for c in res_with["candidates"]:
            self.assertAlmostEqual(
                c["joint_net_rank"],
                round(c["equip_base_power"] + c["note_non_cap_rank"] - c["residual_overflow"], 1),
                delta=0.2,
            )
        by_key_with = {c["key"]: c for c in res_with["candidates"]}
        self.assertEqual(res_with["best_candidate_key"], "tri_aware_with_cap")
        self.assertGreater(
            by_key_with["tri_aware_with_cap"]["joint_net_rank"],
            by_key_with["tri_aware_no_cap"]["joint_net_rank"],
        )

        # 场景 B：清空所有意识上限笔记
        pool_no_aware = {
            "min_kept_rank": 5,
            "own_notes": {
                "o1": _mk_note("o1", 1030, "真崎", 7, 650, sp_kind="superpower", sp_star=3, cap={"101": 160}, harmony={"1002": 3}),
            },
            "borrowed_notes": {
                "b1": _mk_note("b1", 1007, "闪堂", 7, 650, sp_kind="superpower", sp_star=3, cap={"102": 160}, harmony={"1002": 3}),
            },
        }
        res_empty = na.recommend_joint_plan(
            1002,
            note_pool=pool_no_aware,
            chars=self.chars,
            rules=self.rules,
            rel_scores=self.rel_scores,
            archetype="training",
            focus_stat="意识",
            pace_prior_tbl=pace_high,
            candidate_loadouts=cands,
        )
        by_key_empty = {c["key"]: c for c in res_empty["candidates"]}
        # 无意识上限笔记后，tri_aware_no_cap 残余撞顶暴增，被 balanced_22 自动反超劝退，且挂出「缺意识顶」
        self.assertGreater(
            by_key_empty["tri_aware_no_cap"]["residual_overflow"],
            by_key_with["tri_aware_no_cap"]["residual_overflow"] + 200.0,
        )
        self.assertGreater(
            by_key_empty["balanced_22"]["joint_net_rank"],
            by_key_empty["tri_aware_no_cap"]["joint_net_rank"],
        )
        self.assertNotEqual(res_empty["best_candidate_key"], "tri_aware_no_cap")
        self.assertEqual(by_key_empty["tri_aware_no_cap"]["cap_check"]["cap_warning_short"], "缺意识顶")

    def test_cold_start_ch5_and_metadata_extraction_safety(self) -> None:
        """冷启动零污染（空战绩/空器材/enhance_lv=None/老剧本ch5）、321 彩雪原识别与 equipments.json 扫描。"""
        # 1. SNOW_EXP_ENTRY_IDS 包含 321
        self.assertIn(321, na.SNOW_EXP_ENTRY_IDS)
        n_321 = _mk_note("n321", 1005, "岚山", 7, 611, sp_kind="snow_exp", sp_star=2)
        sp_info = na.get_note_superpower_info(n_321)
        self.assertEqual(sp_info["kind"], "snow_exp")
        self.assertEqual(sp_info["entry_id"], 321)

        # 2. 冷启动 & ch5 老剧本零报错、零雪原硬保底
        empty_pool = {"min_kept_rank": 5, "own_notes": {}, "borrowed_notes": {}}
        adv_cold = na.recommend_notes_for_character(
            1002, self.chars, self.rules, self.rel_scores, empty_pool,
            equip_cards=None, pace_prior_tbl=None, enhance_lv=None, chapter=5,
        )
        self.assertTrue(adv_cold["is_empty_pool"])
        self.assertEqual(adv_cold["supply_demand_meta"]["snow_floor"], 0)
        self.assertTrue(len(adv_cold["generic_combos"]) > 0)

        # 3. 低强化 (<130) 扣减强化树上限节点
        ctx_lv5 = csd.build_supply_demand_context(self.chars[1002], enhance_lv=5, chapter=6)
        ctx_lv150 = csd.build_supply_demand_context(self.chars[1002], enhance_lv=150, chapter=6)
        self.assertAlmostEqual(ctx_lv150["h_base"][101] - ctx_lv5["h_base"][101], 240.0, places=1)

        # 4. equipments.json edu_effect_type==70 扫描 + 36004 瓶中青芽覆盖
        raw_eq_path = os.path.join(BASE_DIR, "data", "hoopgirls", "equipments.json")
        with open(raw_eq_path, "r", encoding="utf-8") as f:
            raw_eq = json.load(f)
        meta = csd.extract_equip_cap_meta(raw_eq)
        for eid, expected_pid in ((31003, 101), (32003, 102), (33002, 103), (34003, 104), (36001, 106), (36004, 102)):
            self.assertIn(eid, meta)
            self.assertEqual(meta[eid]["stat_id"], expected_pid)
            self.assertGreaterEqual(meta[eid]["bt4_cap"], 100.0)

        # 5. infer_account_enhance_lv 正确取历史最大观测值
        runs_sample = [
            {"chapter_cfg_id": 6, "season_enhance_total_lv": 140},
            {"chapter_cfg_id": 6, "season_enhance_total_lv": 265},
            {"chapter_cfg_id": 5, "season_enhance_total_lv": 520},
        ]
        self.assertEqual(csd.infer_account_enhance_lv(runs=runs_sample, chapter=6), 265)
        self.assertEqual(csd.infer_account_enhance_lv(runs=[], chapter=6), None)

    def test_dashboard_planner_linkage_and_meta_fields(self) -> None:
        """验证 DashboardEngine.get_planner 透传 planner_meta / cap_saved_rank / cap_check 并支持 equip_tab 联动。"""
        engine = ds.DashboardEngine()
        res_owned = engine.get_planner(1002, plan_mode="score", focus_stat="意识", equip_tab="owned")
        res_bis = engine.get_planner(1002, plan_mode="combat", focus_stat="意识", equip_mode="pvp_31", equip_tab="bis")

        self.assertIn("planner_meta", res_owned)
        self.assertEqual(res_owned["planner_meta"]["focus_stat_name"], "意识")
        self.assertEqual(res_owned["planner_meta"]["equip_tab"], "owned")
        self.assertEqual(res_bis["planner_meta"]["equip_tab"], "bis")
        self.assertIn("cap_check", res_owned["equipments"])
        self.assertIn("bis_cap_check", res_owned["equipments"])
        combos = res_owned["notes"]["borrow_combos"] or res_owned["notes"]["pure_own_combos"] or res_owned["notes"]["generic_combos"]
        self.assertTrue(len(combos) > 0)
        self.assertIn("cap_saved_rank", combos[0])
        self.assertIn("residual_overflow", combos[0])
        self.assertIn("snow_policy_label", combos[0])


if __name__ == "__main__":
    unittest.main()
