import os
import sys
import unittest
from unittest import mock

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(PROJECT_ROOT, "src")
for _p in (TESTS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import edu_state_machine as esm  # noqa: E402
import ev_engine as ev  # noqa: E402
from _ev_fixtures import base_blizzard_strategy as _base_strategy  # noqa: E402
from _ev_fixtures import make_blizzard_cmd as _make_cmd  # noqa: E402
from _ev_fixtures import make_blizzard_state as _make_blizzard_state  # noqa: E402
from coach_catalogs import BLIZZARD_STORE_ITEM_CATALOG, apply_blizzard_ppa  # noqa: E402


class TestBlizzardTrainingCore(unittest.TestCase):
    def test_gains_not_double_added_with_before_burst(self):
        st = _make_blizzard_state(exp_round=10, round=7, temperature=-18)
        strat = _base_strategy()
        cmd_no_dup = _make_cmd(1, gains={101: 42, 102: 14}, before_burst_gains={})
        cmd_with_burst = _make_cmd(1, gains={101: 42, 102: 14}, before_burst_gains={101: 18, 102: 6})
        s1 = ev.score_training_turn(st, [cmd_no_dup], strat)
        s2 = ev.score_training_turn(st, [cmd_with_burst], strat)
        t1 = next(x for x in s1 if x["idx"] == 1)
        t2 = next(x for x in s2 if x["idx"] == 1)
        self.assertAlmostEqual(t1["score"], t2["score"], places=2)
        self.assertIn("blizzard_detail", t1)

    def test_cmd6_consciousness_trusts_fail_rate_in_blizzard(self):
        st = _make_blizzard_state(exp_round=17, round=12, ps=28, temperature=-18)
        strat = _base_strategy()
        cmd_safe = _make_cmd(6, ps=10, fail_rate=0, gains={106: 36, 101: 12})
        cmd_risky = _make_cmd(6, ps=10, fail_rate=13, gains={106: 36, 101: 12})
        cmd_very_risky = _make_cmd(6, ps=10, fail_rate=22, gains={106: 36, 101: 12})
        sc_safe = next(x for x in ev.score_training_turn(st, [cmd_safe], strat) if x["idx"] == 6)
        sc_risky = next(x for x in ev.score_training_turn(st, [cmd_risky], strat) if x["idx"] == 6)
        sc_very = next(x for x in ev.score_training_turn(st, [cmd_very_risky], strat) if x["idx"] == 6)
        self.assertGreater(sc_safe["score"], sc_risky["score"])
        self.assertGreater(sc_risky["score"], sc_very["score"])
        # 极低体 22% 失败意识不应强压休息
        rest_opt = next(x for x in ev.score_training_turn(st, [cmd_very_risky], strat) if x["idx"] == 0)
        self.assertGreater(rest_opt["score"], sc_very["score"] - 5.0)

    def test_no_whistle_step_and_lamp_tag_only_in_blizzard(self):
        st_lamp = _make_blizzard_state(has_lamp=True, lamp_trammel=62, lamp_fired_events={6101002})
        step_l, tag_l = ev.get_whistle_step(st_lamp)
        self.assertEqual(step_l, 0)
        self.assertIn("薪火之灯", tag_l)
        self.assertIn("62", tag_l)

        st_no_lamp = _make_blizzard_state(
            has_lamp=False,
            lamp_trammel=0,
            supactor_trammel={11001: 40},
            supactor_card_to_cfg={2: 11001},
        )
        step_n, tag_n = ev.get_whistle_step(st_no_lamp)
        self.assertEqual(step_n, 0)
        self.assertEqual(tag_n, "")

        # ch5 保持零漂移，不带 blizzard_detail
        st_ch5 = _make_blizzard_state(chapter_cfg_id=5, season_id=4)
        sc_ch5 = ev.score_training_turn(st_ch5, [_make_cmd(1)], _base_strategy())
        t1_ch5 = next(x for x in sc_ch5 if x["idx"] == 1)
        self.assertNotIn("blizzard_detail", t1_ch5)


class TestBlizzardTemperatureAndThresholds(unittest.TestCase):
    def test_three_tier_temperature_crossing_ev(self):
        strat = _base_strategy()
        cmd = _make_cmd(1, preview_temperature=6)
        r_ext = ev.calc_blizzard_temperature_ev(cmd, _make_blizzard_state(exp_round=2, temperature=-33), strat)
        r_sev = ev.calc_blizzard_temperature_ev(cmd, _make_blizzard_state(exp_round=2, temperature=-25), strat)
        r_cold = ev.calc_blizzard_temperature_ev(cmd, _make_blizzard_state(exp_round=2, temperature=-15), strat)
        self.assertGreater(r_ext["tier_ev"], r_sev["tier_ev"])
        self.assertGreater(r_sev["tier_ev"], r_cold["tier_ev"])

    def test_pre_blizzard_dual_threshold_great_success_vs_success(self):
        strat = _base_strategy()
        # 1) 普通模式 ch7 R19 (暴风雪 R21 前最后 1 平日升温回合)：-4°C + 5°C = +1°C 达 0°C 大成功
        st_ch7_great = _make_blizzard_state(chapter_cfg_id=7, exp_round=19, round=14, temperature=-4)
        res_great_7 = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=5), st_ch7_great, strat)
        res_miss_7 = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=2), st_ch7_great, strat)
        self.assertTrue(res_great_7["can_reach_great"])
        self.assertGreater(res_great_7["sprint_ev"], res_miss_7["sprint_ev"] + 40.0)

        # 2) 大师模式 ch6 R19：实机纠偏 R21 大成功门槛为 ≧5°C（与 R8/R36 统一），0°C+5°C=5°C 达大成功，而 -4°C+5°C=+1°C 未达 5°C！
        st_ch6_great = _make_blizzard_state(chapter_cfg_id=6, exp_round=19, round=14, temperature=0)
        res_great_6 = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=5), st_ch6_great, strat)
        res_miss_6 = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=4), st_ch6_great, strat)
        self.assertTrue(res_great_6["can_reach_great"])
        self.assertFalse(res_miss_6["can_reach_great"])
        self.assertGreater(res_great_6["sprint_ev"], res_miss_6["sprint_ev"] + 40.0)
        st_ch6_only_0c = _make_blizzard_state(chapter_cfg_id=6, exp_round=19, round=14, temperature=-4)
        res_only_0c = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=5), st_ch6_only_0c, strat)
        self.assertFalse(res_only_0c["can_reach_great"])

        # 3) R19 -24°C：够不到大成功，应冲 -20°C 成功线
        st_succ = _make_blizzard_state(exp_round=19, round=14, temperature=-24)
        res_save = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=5), st_succ, strat)
        res_fail = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=2), st_succ, strat)
        self.assertFalse(res_save["can_reach_great"])
        self.assertGreater(res_save["sprint_ev"], res_fail["sprint_ev"] + 50.0)

    def test_weekend_train_zero_heat_and_zero_materials(self):
        strat = _base_strategy()
        st_sat = _make_blizzard_state(exp_round=6, round=6, round_type=2, weekend_day=1, temperature=-24)
        cmd = _make_cmd(1, preview_temperature=8, currency_tbl={21: 15}, npc_currency_tbl={22: 10})
        t_res = ev.calc_blizzard_temperature_ev(cmd, st_sat, strat, is_sat_train=True)
        b_res = ev.calc_blizzard_building_material_ev(cmd, st_sat, strat, is_sat_train=True)
        self.assertEqual(t_res["ev"], 0.0)
        self.assertEqual(b_res["ev"], 0.0)


class TestBlizzardBuildingFlatSpreadAndLamp(unittest.TestCase):
    def test_flat_spread_beats_high_level_single_grinding(self):
        strat = _base_strategy()
        # 21 营舍 Lv0 (升级只需 10) vs 23 球场 Lv7 (ch6 升级需 55)
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=10,
            round=7,
            temperature=-24,
            building_levels_by_mat={21: 0, 22: 2, 23: 7},
            building_materials={21: 0, 22: 0, 23: 0},
        )
        res_low = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 12}), st, strat)
        res_high = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 12}), st, strat)
        self.assertGreater(res_low["ev"], res_high["ev"])
        self.assertIn((21, 1), res_low["immediate_ups"])

    def test_ch6_snow_lantern_summary_smooth_progression_no_rigid_966(self):
        strat = _base_strategy()
        # 实机 8/5/7 (总 20 级) 临近雪灯祭时，升 Lv5->6 仍获平滑汇总推进分，无刚性 9/6/6 卡死
        st_pre = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=32,
            round=22,
            temperature=-12,
            building_levels_by_mat={21: 8, 22: 5, 23: 7},
            building_materials={21: 0, 22: 25, 23: 0},
            witch_burst=False,
        )
        st_post = dict(st_pre, witch_burst=True)
        cmd = _make_cmd(1, currency_tbl={22: 15})
        r_pre = ev.calc_blizzard_building_material_ev(cmd, st_pre, strat)
        r_post = ev.calc_blizzard_building_material_ev(cmd, st_post, strat)
        self.assertGreater(r_pre["ev"], r_post["ev"])

    def test_building_stat_1200_halving_vs_lv8_dual_cap_no_halving(self):
        strat = _base_strategy()
        # 营舍 Lv1->2 纯属性奖励：>1200 严格折半，高属性时 EV 显著低于低属性
        st_lo = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=16,
            round=11,
            props={k: 900 for k in range(101, 107)},
            building_levels_by_mat={21: 1, 22: 1, 23: 1},
            building_materials={21: 10, 22: 0, 23: 0},
        )
        st_hi = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=16,
            round=11,
            props={k: 1350 for k in range(101, 107)},
            building_levels_by_mat={21: 1, 22: 1, 23: 1},
            building_materials={21: 10, 22: 0, 23: 0},
        )
        r_lo = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 10}), st_lo, strat)
        r_hi = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 10}), st_hi, strat)
        self.assertGreater(r_lo["ev"], r_hi["ev"])

        # Lv7->8 双上限 +80 不折半：近顶属性下仍产生正上限扩容 EV
        st_near_cap = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=25,
            round=18,
            props={k: 1560 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
            building_levels_by_mat={21: 7, 22: 5, 23: 5},
            building_materials={21: 48, 22: 0, 23: 0},
        )
        st_far_cap = dict(st_near_cap, props={k: 700 for k in range(101, 107)})
        cap_near = ev._calc_blizzard_cap_ev_single(101, 80, st_near_cap, strat, 12)
        cap_far = ev._calc_blizzard_cap_ev_single(101, 80, st_far_cap, strat, 12)
        self.assertGreater(cap_near, 40.0)
        self.assertGreater(cap_near, cap_far)

    def test_lamp_3star_gifts_and_xiaodeng_synergy(self):
        strat = _base_strategy()
        st_3s = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=8,
            round=6,
            lamp_awake_level=3,
            building_levels_by_mat={21: 1, 22: 2, 23: 2},
            building_materials={21: 0, 22: 15, 23: 15},
        )
        st_0s = dict(st_3s, lamp_awake_level=0)
        r_diner_3s = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 10}), st_3s, strat)
        r_diner_0s = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 10}), st_0s, strat)
        self.assertGreater(r_diner_3s["ev"], r_diner_0s["ev"])

        r_court_3s = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 10}), st_3s, strat)
        r_court_0s = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 10}), st_0s, strat)
        self.assertGreater(r_court_3s["ev"], r_court_0s["ev"])

        r_xd = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, currency_tbl={21: 10}, has_xiaodeng=True, sup_count=2), st_3s, strat
        )
        r_no_xd = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, currency_tbl={21: 10}, has_xiaodeng=False, sup_count=2), st_3s, strat
        )
        self.assertGreater(r_xd["ev"], r_no_xd["ev"])
        self.assertIn("小灯+器材", r_xd["hud_tags"])

    def test_dynamic_building_max_levels_and_40lv_all3_flat_spread_bonus(self):
        strat = _base_strategy()
        # 1) 默认 ch6 上限 12：Lv12 返回 None；320级强化实机下发 building_max_levels={2:15,3:15,4:15} 自动放行至 15
        self.assertIsNone(ev._blizzard_next_building_cost(6, 12))
        st_cap15 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=30,
            round=21,
            building_max_levels={1: 15, 2: 15, 3: 15, 4: 15},
            building_levels_by_mat={21: 12, 22: 8, 23: 8},
            building_materials={21: 120, 22: 0, 23: 0},
        )
        st_cap12 = dict(st_cap15, building_max_levels={1: 15, 2: 12, 3: 12, 4: 12})
        self.assertIsNotNone(ev._blizzard_next_building_cost(6, 12, mat_key=21, state=st_cap15))
        self.assertIsNotNone(ev._blizzard_next_building_cost(6, 14, mat_key=21, state=st_cap15))
        self.assertIsNone(ev._blizzard_next_building_cost(6, 15, mat_key=21, state=st_cap15))
        self.assertIsNone(ev._blizzard_next_building_cost(6, 12, mat_key=21, state=st_cap12))

        # 1B) 实时日志 building_consume_tbl（强化减耗）：优先按 build_id + 目标等级读取，未覆写低等级回落默认表
        st_disc = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=23,
            round=16,
            temperature=-17,
            building_levels_by_mat={21: 5, 22: 7, 23: 4},
            building_materials={21: 5, 22: 14, 23: 11},
            building_consume_tbl={
                2: {6: 30, 7: 38, 8: 46},  # 球场 (mat 23)
                3: {6: 30, 7: 38, 8: 46},  # 餐车 (mat 22)
                4: {6: 30, 7: 38, 8: 46},  # 营舍 (mat 21)
            },
        )
        # 1~5 级未在减耗表内 -> 回退默认表（Lv4->5 = 30）；Lv5->6 / Lv6->7 / Lv7->8 -> 读实时减耗 30/38/46
        self.assertEqual(ev._blizzard_next_building_cost(6, 4, mat_key=23, state=st_disc), 30)
        self.assertEqual(ev._blizzard_next_building_cost(6, 5, mat_key=21, state=st_disc), 30)
        self.assertEqual(ev._blizzard_next_building_cost(6, 6, mat_key=21, state=st_disc), 38)
        self.assertEqual(ev._blizzard_next_building_cost(6, 7, mat_key=22, state=st_disc), 46)
        # 不同建筑独立减耗时互不串扰
        st_diff_bid = dict(st_disc, building_consume_tbl={2: {6: 32}, 4: {6: 28}})
        self.assertEqual(ev._blizzard_next_building_cost(6, 5, mat_key=23, state=st_diff_bid), 32)
        self.assertEqual(ev._blizzard_next_building_cost(6, 5, mat_key=21, state=st_diff_bid), 28)
        self.assertEqual(ev._blizzard_next_building_cost(6, 5, mat_key=22, state=st_diff_bid), 38)
        # 端到端：营舍 Lv5(5材)+26材=31>=30 应识别立即升 Lv6，且 temp_ev 严禁再对已升级建筑重复计蓄水
        cmd_up6 = _make_cmd(6, currency_tbl={21: 26}, preview_temperature=5)
        r_bldg_up6 = ev.calc_blizzard_building_material_ev(cmd_up6, st_disc, strat)
        self.assertIn((21, 6), r_bldg_up6["immediate_ups"])
        r_temp_up6 = ev.calc_blizzard_temperature_ev(cmd_up6, st_disc, strat)
        self.assertEqual(r_temp_up6["reserve_heat_ev"], 0.0)

        cmd_camp = _make_cmd(1, currency_tbl={21: 20})
        r_cap15 = ev.calc_blizzard_building_material_ev(cmd_camp, st_cap15, strat)
        r_cap12 = ev.calc_blizzard_building_material_ev(cmd_camp, st_cap12, strat)
        self.assertGreater(r_cap15["ev"], 0.0)
        self.assertEqual(r_cap12["ev"], 0.0)

        # 2) 40 级强化节点「三座建筑均达 3/6 级奖励」：补齐短板球场 Lv2->3 时在 enh>=40 下获平铺激励
        st_40 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=12,
            round=9,
            season_enhance_total_lv=40,
            building_levels_by_mat={21: 3, 22: 3, 23: 2},
            building_materials={21: 0, 22: 0, 23: 10},
        )
        st_20 = dict(st_40, season_enhance_total_lv=20)
        r_40 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 10}), st_40, strat)
        r_20 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 10}), st_20, strat)
        self.assertGreater(r_40["ev"], r_20["ev"])

    def test_lamp_11010_excluded_from_crit_and_trammel_milestones(self):
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=10,
            round=7,
            supactor_trammel={11010: 100, 11001: 100, 11002: 40},
            supactor_card_to_cfg={1: 11010, 2: 11001, 3: 11002},
        )
        crit_cnt, tracked_cnt = ev.get_crit_ready_equipment_count(st)
        self.assertEqual(crit_cnt, 1)
        self.assertEqual(tracked_cnt, 2)

        # ch6 薪火之灯从 90 -> 100 触发 6101006 + 小灯 +10->+15 材料质变
        ev_to_100, tag_100 = ev._eval_single_card_trammel_gain_ev(
            11010, 90, 10, 18, st, _base_strategy()["weights"], strategy=_base_strategy()
        )
        self.assertGreater(ev_to_100, 25.0)
        self.assertIn("灯", tag_100)

        # 6101002/04/06 剧情事件不报错且给出合法推荐
        for eid in ("6101002", "6101004", "6101006"):
            res = ev.evaluate_story_event(eid, "薪火之灯", st, _base_strategy(), {})
            self.assertIsInstance(res, dict)


class TestBlizzardScheduleBurstAndWishGating(unittest.TestCase):
    def test_ch7_43r_and_ch6_49r_schedule_and_match_days(self):
        # 雪原 R8 与 R36 是暴风雪+平日训练，绝不是比赛日；R15/R29/R43 才是比赛日
        st_ch7 = _make_blizzard_state(chapter_cfg_id=7, exp_round=8, round=6)
        self.assertFalse(ev.is_match_day_round(st_ch7, 8))
        self.assertFalse(ev.is_match_day_round(st_ch7, 36))
        self.assertTrue(ev.is_match_day_round(st_ch7, 15))
        self.assertTrue(ev.is_match_day_round(st_ch7, 29))
        self.assertTrue(ev.is_match_day_round(st_ch7, 43))

        # ch7 R40 (第6周最后平日) 与 R41-42 (终战前两日周末) 无假 R49 警告
        st_r40 = _make_blizzard_state(chapter_cfg_id=7, exp_round=40, round=28)
        ctx_r40 = ev.get_upcoming_schedule_context(st_r40, strategy=_base_strategy())
        self.assertEqual(ctx_r40["next_week_trains"], 0)
        joined_notes = " ".join(ctx_r40.get("lookahead_notes") or []) + ctx_r40.get("hud_lookahead", "")
        self.assertNotIn("R49", joined_notes)
        self.assertNotIn("R48", joined_notes)

        # ch7 R41-42 keep_gold_ev > 0（供 R43 终店清仓），R43 归零
        st_r42 = _make_blizzard_state(chapter_cfg_id=7, exp_round=42, round=28, round_type=2, weekend_day=2)
        st_r43 = _make_blizzard_state(chapter_cfg_id=7, exp_round=43, round=29, round_type=3)
        self.assertGreater(ev.calc_keep_gold_ev(200, st_r42), 50.0)
        self.assertEqual(ev.calc_keep_gold_ev(200, st_r43), 0.0)

        # ch6 R36 雪灯祭爆发窗
        st_fest = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=36, round=24, witch_burst=True, active_states={9903300}
        )
        ctx_fest = ev.get_upcoming_schedule_context(st_fest, strategy=_base_strategy())
        self.assertIn("雪灯祭", " ".join(ctx_fest.get("lookahead_notes") or []) + ctx_fest.get("hud_lookahead", ""))

    def test_low_enhance_wish_gating(self):
        self.assertTrue(ev.is_blizzard_wish_gated(_make_blizzard_state(season_enhance_total_lv=29)))
        self.assertTrue(ev.is_blizzard_wish_gated(_make_blizzard_state(season_enhance_total_lv=None)))
        self.assertFalse(ev.is_blizzard_wish_gated(_make_blizzard_state(season_enhance_total_lv=210)))
        self.assertFalse(
            ev.is_blizzard_wish_gated(
                _make_blizzard_state(season_enhance_total_lv=29, active_gold_task={"status": 1, "target": 650})
            )
        )
        self.assertFalse(
            ev.is_blizzard_wish_gated(_make_blizzard_state(season_enhance_total_lv=29, active_states={396}))
        )
        self.assertFalse(ev.is_blizzard_wish_gated({"chapter_cfg_id": 5, "season_enhance_total_lv": 0}))

        # 低强化期 ER=1 龙宫寺 1002 不应触发未解锁 650 金心愿透支
        st_low_1002 = _make_blizzard_state(main_char_id=1002, exp_round=1, season_enhance_total_lv=29)
        fake_db = {
            "9100201": {
                "name": "测试心愿前置",
                "options": [
                    {"idx": 1, "desc": "选项1", "effects": {"props": {101: 15}}},
                    {"idx": 2, "desc": "选项2", "effects": {"gold": 30}},
                ],
            }
        }
        res_ev = ev.evaluate_story_event("9100201", "测试心愿前置", st_low_1002, _base_strategy(), fake_db)
        self.assertIsInstance(res_ev, dict)


class TestBlizzardWeekendShopGashaMinigame(unittest.TestCase):
    def test_weekend_9_12_dynamic_salaries_native_keys_and_ch7_r42_sunday(self):
        strat = _base_strategy()
        st_sat = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=6,
            round=5,
            round_type=2,
            weekend_day=1,
            ps=50,
            gold=90,
            work_base_salaries={
                104: {"base_gold": 95, "tips_gold": 20, "ps_cost": 0},
                105: {"base_gold": 155, "tips_gold": 30, "ps_cost": -25},
            },
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv = ev.evaluate_weekend_and_shop(st_sat, strat)
        self.assertIn("blizzard_best_act", adv)
        self.assertIn("blizzard_shop_meta", adv)
        # 镜像原生键 (10, 104) 与 (10, 105) 存在且未出现旧“外出野餐(+70体)”
        self.assertIn((10, 104), adv["act_ev_map"])
        all_txt = adv["headline"] + " " + " ".join(adv.get("plan_steps") or [])
        self.assertNotIn("外出野餐(+70体)", all_txt)
        # 动态底薪生效：95 金/155 金出现于路线文案
        self.assertTrue("95" in all_txt or "155" in all_txt)

        # ch7 W6 周日 (ER=42)：保留打工挣钱给 R43 终店，净 EV 为正！
        st_ch7_sun = _make_blizzard_state(
            chapter_cfg_id=7,
            exp_round=42,
            round=28,
            round_type=2,
            weekend_day=2,
            ps=85,
            gold=160,
            work_base_salaries={104: 80, 105: 130},
        )
        adv_sun = ev.evaluate_weekend_and_shop(st_ch7_sun, strat)
        self.assertGreater(adv_sun["net_best_ev"], 20.0)
        self.assertIn(adv_sun["blizzard_best_act"], ((10, 104), (10, 105)))

    def test_blizzard_weekend_ignores_legacy_ghost_mates_and_selections(self):
        """实机第1周周日回归：手造/旧快照即便带老东部幽灵键 {6,13,14,19,20}，雪原湖边大休仍为 +90体·0人，不串号成 +110体·👥1。"""
        strat = _base_strategy()
        st_ghost = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=7,
            round=5,
            round_type=2,
            weekend_day=2,
            ps=48,
            gold=40,
            weekend_teammates={14: 1, 17: 1, 19: 1, 20: 2, 13: 1, 6: 1},
            weekend_selections={
                6: {"status": 2},
                13: {"status": 3},
                19: {"status": 4, "base_gold": 120},
                102: {"status": 1},
                103: {"status": 1},
                104: {"status": 1},
                105: {"status": 1},
                106: {"status": 1},
                17: {"status": 1},
            },
        )
        adv = ev.evaluate_weekend_and_shop(st_ghost, strat)
        self.assertEqual(adv["blizzard_best_act"], (9, 103))
        self.assertIn("⛺湖边大休(+90体)", adv["best_compact"])
        self.assertNotIn("+110体", adv["best_compact"])
        self.assertNotIn("👥", adv["best_compact"])
        # 老键 19 急招/6 打折绝不污染雪原 104/106
        all_txt = adv["headline"] + " " + " ".join(adv.get("plan_steps") or [])
        self.assertNotIn("急招", all_txt)
        self.assertNotIn("特价", all_txt)

        # 对照老剧本 ch5：14 号 1 名队友仍正常触发 +90体(70+20) 与 👥1（零漂移）
        st_ch5 = _make_blizzard_state(
            chapter_cfg_id=5,
            season_id=1,
            exp_round=7,
            round=5,
            round_type=2,
            weekend_day=2,
            ps=35,
            gold=40,
            weekend_teammates={14: 1},
            weekend_selections={14: {"status": 1}, 19: {"status": 1}},
        )
        adv_ch5 = ev.evaluate_weekend_and_shop(st_ch5, strat)
        self.assertIn("外出野餐(+90体·👥1)", adv_ch5["best_compact"])

    def test_blizzard_store_31xxx_ppa_and_1200_halving(self):
        # 校验目录 PPA 公式：先 floor(base*(1+ppa/100)) 再判 >=1200 折半
        self.assertEqual(apply_blizzard_ppa(25, 20, 1100), 30)
        self.assertEqual(apply_blizzard_ppa(25, 20, 1250), 15)

        strat = _base_strategy()
        st_lo_0 = _make_blizzard_state(store_ppa={1: 0, 2: 0, 3: 0}, props={k: 800 for k in range(101, 107)})
        st_lo_30 = _make_blizzard_state(store_ppa={1: 30, 2: 30, 3: 30}, props={k: 800 for k in range(101, 107)})
        st_hi_30 = _make_blizzard_state(store_ppa={1: 30, 2: 30, 3: 30}, props={k: 1300 for k in range(101, 107)})

        for iid in (31017, 31077, 31084, 31202, 31222):
            r0 = ev.calc_shop_stat_item_ev(iid, st_lo_0, strategy=strat)
            r30 = ev.calc_shop_stat_item_ev(iid, st_lo_30, strategy=strat)
            rhi = ev.calc_shop_stat_item_ev(iid, st_hi_30, strategy=strat)
            self.assertGreater(r30["ev"], r0["ev"], f"iid={iid} should scale with store_ppa")
            self.assertLess(rhi["real_gain"], r30["real_gain"], f"iid={iid} should halve above 1200")

        # 31053 蜂蜜柠檬水含附加属性，受 store_ppa[1] 增益
        meta_53 = BLIZZARD_STORE_ITEM_CATALOG[31053]
        pot_0 = ev.estimate_potion_stat_ev(meta_53, st_lo_0)
        pot_30 = ev.estimate_potion_stat_ev(meta_53, st_lo_30)
        self.assertGreater(pot_30, pot_0)

    def test_buy5_gift_31222_marginal_ev_and_meta(self):
        strat = _base_strategy()
        # 1) W1~W5 全局累计不催单：买 5 赠礼跨周不清零，前中期返回 0.0，绝不把整份 +23 EV 算作当回合补贴
        st_early = _make_blizzard_state(exp_round=35, normal_store_buy_cnt=4, store_ppa={1: 0, 2: 20, 3: 0})
        self.assertEqual(ev.calc_blizzard_buy5_marginal_ev(st_early, strat), 0.0)
        self.assertEqual(ev.calc_blizzard_buy5_marginal_ev(dict(st_early, exp_round=1), strat), 0.0)

        # 2) W6 非终局仅保留轻度防漏单权重（< 终局满额的 25%，不顶穿留金线）
        st_w6 = dict(st_early, exp_round=40)
        w6_e4 = ev.calc_blizzard_buy5_marginal_ev(st_w6, strat)
        self.assertGreater(w6_e4, 0.0)

        # 3) 终局清仓窗口（ch6 R43+ / ch7 R41+）：按完整边际凑单计价并单调递增，满 5 归零
        st_0 = _make_blizzard_state(exp_round=45, normal_store_buy_cnt=0, store_ppa={1: 0, 2: 20, 3: 0})
        st_3 = dict(st_0, normal_store_buy_cnt=3)
        st_4 = dict(st_0, normal_store_buy_cnt=4)
        st_5 = dict(st_0, normal_store_buy_cnt=5)
        e0 = ev.calc_blizzard_buy5_marginal_ev(st_0, strat)
        e3 = ev.calc_blizzard_buy5_marginal_ev(st_3, strat)
        e4 = ev.calc_blizzard_buy5_marginal_ev(st_4, strat)
        e5 = ev.calc_blizzard_buy5_marginal_ev(st_5, strat)
        self.assertLess(w6_e4, e4 * 0.25)
        self.assertGreater(e0, 0.0)
        self.assertGreater(e3, e0)
        self.assertGreater(e4, e3)
        self.assertGreaterEqual(e4, 20.0)
        self.assertEqual(e5, 0.0)

        # ch7 决战周末 (exp_round=42) 同样命中终局清仓口径
        st_ch7_end = _make_blizzard_state(chapter_cfg_id=7, exp_round=42, normal_store_buy_cnt=4, store_ppa={1: 0, 2: 20, 3: 0})
        self.assertGreaterEqual(ev.calc_blizzard_buy5_marginal_ev(st_ch7_end, strat), 20.0)

        meta_4 = ev.build_blizzard_shop_meta(st_4)
        self.assertEqual(meta_4["buy_cnt"], 4)
        self.assertEqual(meta_4["threshold"], 5)
        self.assertEqual(meta_4["remaining_for_gift"], 1)

    def test_arashiyama_restock_orig_price_and_free_item_rules(self):
        st = _make_blizzard_state(teammate_char_ids=[1004, 1041])
        # 2★白神原价 30 金被 2★名雪减到 0 金 -> 仍合法触发补货！
        self.assertTrue(ev.is_blizzard_item_restockable({"id": 31017, "price": 0, "orig_price": 30}, st))
        # 目录原价 30 金缺省 orig_price 回落目录 -> True
        self.assertTrue(ev.is_blizzard_item_restockable({"id": 31017, "price": 0}, st))
        # 31056 / 31057 / 31222 原价 0 -> False
        for free_id in (31056, 31057, 31222):
            self.assertFalse(ev.is_blizzard_item_restockable({"id": free_id, "price": 0}, st))
            self.assertTrue(ev.is_recommended_free_store_item({"id": free_id, "price": 0, "num": 1}, st))
        # 未知 31xxx 缺 orig_price -> 保守 False
        self.assertFalse(ev.is_blizzard_item_restockable({"id": 31999, "price": 0}, st))
        # 雪原下 31xxx 与未知 30xxx (30052/30053) 均保守返回 (False, False)，严禁误报老白神特供；ch5 零漂移
        self.assertEqual(ev.is_shirakami_special_store_item(31017, 25, st), (False, False))
        st_ch7_no_shira = _make_blizzard_state(
            chapter_cfg_id=7,
            teammate_char_ids=[1004, 1011],
            store_items=[{"id": 30052, "num": 1, "price": 0}],
        )
        self.assertEqual(ev.is_shirakami_special_store_item(30052, 0, st_ch7_no_shira), (False, False))
        self.assertEqual(ev.is_shirakami_special_store_item(30053, 30, st_ch7_no_shira), (False, False))
        tip_30052 = ev.format_weekday_shop_tip(st_ch7_no_shira, best_ev=80.0, strategy=_base_strategy()) or ""
        self.assertNotIn("白神", tip_30052)
        st_ch5 = {"chapter_cfg_id": 5, "main_char_id": 1004, "teammate_char_ids": [1004, 1011]}
        self.assertEqual(ev.is_shirakami_special_store_item(30035, 0, st_ch5), (True, True))
        self.assertEqual(ev.is_shirakami_special_store_item(30052, 0, st_ch5), (True, False))
        self.assertEqual(ev.is_shirakami_special_store_item(30053, 30, st_ch5), (True, False))

    def test_gashapon_30xxx_and_minigame_ppa_never_multiply_mates(self):
        strat = _base_strategy()
        st_0 = _make_blizzard_state(
            exp_round=13, round=10, round_type=2, weekend_day=1,
            gasha_ppa={1: 0, 2: 0, 3: 0},
            minigame_ppa={1: 0, 2: 0, 3: 0},
        )
        st_30 = dict(st_0, gasha_ppa={1: 30, 2: 30, 3: 30}, minigame_ppa={1: 30, 2: 30, 3: 30})

        # 1) 已知实锤属性蛋 30010 (投射+48) 吃 gasha_ppa，且队友增量绝不乘 gasha_ppa！
        ev_k0_m0, desc_k0, _ = ev.calc_gashapon_dynamic_ev(30010, 80, 0, st_0, strat)
        ev_k0_m2, _, _ = ev.calc_gashapon_dynamic_ev(30010, 80, 2, st_0, strat)
        ev_k30_m0, _, _ = ev.calc_gashapon_dynamic_ev(30010, 80, 0, st_30, strat)
        ev_k30_m2, _, _ = ev.calc_gashapon_dynamic_ev(30010, 80, 2, st_30, strat)
        self.assertIn("投射+48", desc_k0)
        self.assertGreater(ev_k30_m0, ev_k0_m0)
        self.assertAlmostEqual(ev_k30_m2 - ev_k30_m0, ev_k0_m2 - ev_k0_m0, delta=0.3)

        # 2) 实锤增强蛋 30082 (= 30012+70 增强#12 弹跳+48) 绝不可误映 #82 彩蛋笔记；真正未收录 30055/30060/30999 保守中性且绝不乘 gasha_ppa！
        ev_82_0, desc_82, _ = ev.calc_gashapon_dynamic_ev(30082, 80, 0, st_0, strat)
        ev_82_30, _, _ = ev.calc_gashapon_dynamic_ev(30082, 80, 0, st_30, strat)
        self.assertNotIn("笔记继承", desc_82)
        self.assertIn("增强", desc_82)
        self.assertGreater(ev_82_30, ev_82_0)

        ev_g0_m0, desc_g, _ = ev.calc_gashapon_dynamic_ev(30055, 80, 0, st_0, strat)
        ev_g0_m2, _, _ = ev.calc_gashapon_dynamic_ev(30055, 80, 2, st_0, strat)
        ev_g30_m0, _, _ = ev.calc_gashapon_dynamic_ev(30055, 80, 0, st_30, strat)
        ev_g30_m2, _, _ = ev.calc_gashapon_dynamic_ev(30055, 80, 2, st_30, strat)
        self.assertLess(ev_g0_m0, 60.0)
        self.assertNotIn("笔记继承", desc_g)
        self.assertEqual(ev_g30_m0, ev_g0_m0)
        # 队友增量同样绝不乘 gasha_ppa！
        self.assertAlmostEqual(ev_g30_m2 - ev_g30_m0, ev_g0_m2 - ev_g0_m0, delta=0.3)

        # 小游戏基础吃 minigame_ppa，队友增量绝不乘 minigame_ppa！
        ev_m0_0, _, _ = ev.calc_minigame_dynamic_ev(1, 60, 0, st_0, strat)
        ev_m0_2, _, _ = ev.calc_minigame_dynamic_ev(1, 60, 2, st_0, strat)
        ev_m30_0, _, _ = ev.calc_minigame_dynamic_ev(1, 60, 0, st_30, strat)
        ev_m30_2, _, _ = ev.calc_minigame_dynamic_ev(1, 60, 2, st_30, strat)
        self.assertGreater(ev_m30_0, ev_m0_0)
        self.assertAlmostEqual(ev_m30_2 - ev_m30_0, ev_m0_2 - ev_m0_0, delta=0.3)

    def test_unknown_items_31083_and_zero_preachy_words(self):
        strat = _base_strategy()
        st = _make_blizzard_state(
            exp_round=10,
            round=7,
            gold=200,
            ps=80,
            main_char_id=1011,  # 羽田：推荐 [105 运控, 101 投射]
            store_ppa={1: 20, 2: 20, 3: 20},
            store_items=[
                {"id": 31083, "num": 1, "price": 50},
                {"id": 31999, "num": 1, "price": 40},
                {"id": 31056, "num": 1, "price": 0},
                {"id": 31017, "num": 1, "price": 30},
            ],
        )
        # 31083 摇摆专属饮料已实锤（双推随机+5~15，期望各+10/共+20，吃商店 PPA[2]），未知 31999 仍安全兜底 0
        r_83 = ev.calc_shop_stat_item_ev(31083, st, strategy=strat)
        self.assertGreater(r_83["ev"], 20.0)
        self.assertEqual(r_83["raw_gain"], 24)  # floor(10 * 1.20) * 2
        self.assertEqual(r_83["real_gain"], 24)
        self.assertIn("双推+24", r_83["tag"])
        r_unk = ev.calc_shop_stat_item_ev(31999, st, strategy=strat)
        self.assertEqual(r_unk["ev"], 0.0)

        # 实机回归（2026-12-27 第7周 R29 612金，31083 半价 30金×2 + 苦味饮料 30金×1）：必推摇摆专属饮料×2
        st_real = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=44,
            round=29,
            round_type=1,
            gold=612,
            ps=130,
            max_ps=130,
            main_char_id=1011,
            teammate_char_ids=[1038, 1041, 1045, 1047],
            props={101: 1979, 102: 1644, 103: 1585, 104: 1675, 105: 1760, 106: 1698},
            prop_max={101: 3081, 102: 2310, 103: 2235, 104: 2810, 105: 2665, 106: 2161},
            store_ppa={0: 28, 1: 28, 2: 48, 3: 48, 4: 48, 5: 48},
            store_items=[
                {"id": 31073, "num": 1, "price": 30},  # 苦味饮料
                {"id": 31083, "num": 2, "price": 30},  # 摇摆专属饮料（半价）
                {"id": 30049, "num": 0, "price": 0},
            ],
        )
        strat_store = ev.load_strategy("store_flow")
        badge_real = ev.extract_weekday_shop_badge(st_real, strategy=strat_store) or ""
        self.assertIn("摇摆专属饮料×2", badge_real, f"612金半价30金摇摆专属饮料应上平日角标，实得: {badge_real}")

        # 平日商店提示、HUD 提示与角标无说教词
        scored = ev.score_training_turn(st, [_make_cmd(i) for i in range(1, 7)], strat)
        tip_shop = ev.format_weekday_shop_tip(st, best_ev=80.0, strategy=strat, scored_cmds=scored) or ""
        hud_tips = ev.format_weekday_hud_tips(st, scored_cmds=scored, strategy=strat) or []
        badge = ev.extract_weekday_shop_badge(st, scored_cmds=scored, strategy=strat) or ""
        st_wk = dict(st, round_type=2, weekend_day=1, exp_round=13)
        wk_adv = ev.evaluate_weekend_and_shop(st_wk, strat)

        all_texts = [
            tip_shop,
            " ".join(str(x) for x in hud_tips),
            str(badge),
            str(wk_adv.get("headline", "")),
            str(wk_adv.get("shop_one_line", "")),
            " ".join(wk_adv.get("plan_steps") or []),
        ]
        joined = "\n".join(all_texts)
        for banned in ("禁选", "禁买", "务必", "千万别", "勿买", "漏借", "没带", "马后炮", "赶紧"):
            self.assertNotIn(banned, joined, f"Found preachy word {banned!r} in blizzard output")

    def test_blizzard_onsen_r22_to_r25_only_and_r36_5c_great_threshold(self):
        strat = _base_strategy()
        # R25 仍在温泉合宿(全设施Lv5)，R26 周五已恢复常规训练，绝不误报温泉全Lv5
        st_r25 = _make_blizzard_state(chapter_cfg_id=6, exp_round=25, round=17, round_type=1, temperature=-18)
        st_r26 = _make_blizzard_state(chapter_cfg_id=6, exp_round=26, round=18, round_type=1, temperature=-18)
        ctx25 = ev.get_upcoming_schedule_context(st_r25, strategy=strat)
        ctx26 = ev.get_upcoming_schedule_context(st_r26, strategy=strat)
        self.assertIn("R22~R25", ctx25["weekday_heal_note"])
        self.assertNotIn("温泉", ctx26["weekday_heal_note"])
        self.assertNotIn("Lv5", ctx26["weekday_heal_note"])

        # R36 雪灯祭大成功门槛实锤 ≧5°C：R33 在 0°C 下升温 +5°C 达 5°C 仍获冲刺大成功加权（不撞顶仅计全材净收益，逼近上限时显著抬升）
        st_r33 = _make_blizzard_state(chapter_cfg_id=6, exp_round=33, round=23, round_type=1, temperature=0)
        res_r33 = ev.calc_blizzard_temperature_ev({"preview_temperature": 5}, st_r33, strat)
        self.assertTrue(res_r33["can_reach_great"])
        self.assertGreater(res_r33["sprint_ev"], 10.0)
        self.assertLess(res_r33["sprint_ev"], 25.0)
        self.assertIn("达5°C大成功", res_r33["hud_tags"])
        st_r33_hi = dict(st_r33, props={k: 1300 for k in range(101, 107)}, prop_max={k: 1600 for k in range(101, 107)})
        res_r33_hi = ev.calc_blizzard_temperature_ev({"preview_temperature": 5}, st_r33_hi, strat)
        self.assertGreater(res_r33_hi["sprint_ev"], 75.0)
        self.assertGreater(res_r33_hi["sprint_ev"], res_r33["sprint_ev"] + 80.0)

    def test_blizzard_30xxx_mapped_gasha_and_30052_note_egg_and_ppa_bubble_ocr(self):
        import gacha_visual_parser as gvp

        strat = _base_strategy()
        st_g = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=21, round=14, round_type=2, weekend_day=2, gold=200,
            gasha_ppa={1: 35, 2: 25, 3: 15, 4: 45},
            props={k: 800 for k in range(101, 107)},
        )
        # 实拍三颗：#30005(弹跳+30, 蓝PPA35%->+10), #30010(投射+48, 紫PPA25%->+12), #30021(意识+72, 金PPA15%->+10)
        ev_05, tag_05, _ = ev.calc_gashapon_dynamic_ev(30005, 60, 0, st_g, strat)
        ev_10, tag_10, _ = ev.calc_gashapon_dynamic_ev(30010, 80, 0, st_g, strat)
        ev_21, tag_21, _ = ev.calc_gashapon_dynamic_ev(30021, 100, 0, st_g, strat)
        self.assertIn("弹跳+30(+10)", tag_05)
        self.assertIn("投射+48(+12)", tag_10)
        self.assertIn("意识+72(+10)", tag_21)
        self.assertLess(ev_05, ev_10)
        self.assertLess(ev_10, ev_21)

        # 实买 30052 -> 笔记继承 T0 彩蛋，触发 note_egg_alert；30070 -> 意识+100 彩蛋吃彩档 PPA45%
        self.assertTrue(ev.is_note_egg_cfg_id(30052, st_g))
        self.assertFalse(ev.is_note_egg_cfg_id(30052, {"chapter_cfg_id": 5}))
        ev_52, tag_52, _ = ev.calc_gashapon_dynamic_ev(30052, 120, 0, st_g, strat)
        self.assertGreater(ev_52, 190.0)
        self.assertIn("计算一次笔记", tag_52)
        ev_70, tag_70, _ = ev.calc_gashapon_dynamic_ev(30070, 120, 0, st_g, strat)
        self.assertIn("意识+100(+45)", tag_70)
        self.assertGreater(ev_70, 100.0)

        st_note_wk = dict(
            st_g,
            gashapon_list=[
                {"idx": 1, "cfg_id": 30005, "price": 60, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30052, "price": 120, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30021, "price": 100, "bought": 0, "mates": 0},
            ],
        )
        wk_adv = ev.evaluate_weekend_and_shop(st_note_wk, strat)
        self.assertIsNotNone(wk_adv.get("note_egg_alert"))
        self.assertEqual(wk_adv["note_egg_alert"]["idx"], 2)

        # gacha_visual_parser 免疫紫色 PPA 泡泡干扰（不跨档误判）
        p_def = gvp.match_gacha_card_from_text(["防守升级包", "防守属性+20 +5，防守训练的训练等级+1", "60"], tier_color="blue")
        self.assertTrue(p_def["matched"])
        self.assertEqual(p_def["base_cfg_id"], 42)
        p_all = gvp.match_gacha_card_from_text(["全属性增加", "主力全属性+4 +6", "60"], tier_color="blue")
        self.assertTrue(p_all["matched"])
        self.assertEqual(p_all["base_cfg_id"], 1)  # 绝不因泡泡 +6 误判成紫蛋 #2
        p_jmp = gvp.match_gacha_card_from_text(["弹跳增加", "主力弹跳属性+30 +10", "60"], tier_color="blue")
        self.assertTrue(p_jmp["matched"])
        self.assertEqual(p_jmp["base_cfg_id"], 5)

    def test_blizzard_frozen_store_items_excluded_and_r21_31104_onsen_buff_window(self):
        strat = _base_strategy()
        # 冻结的 0 金赠礼与冻结低体药绝不被推荐
        st_frz = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=33, round=23, round_type=1, ps=35, gold=200, temperature=-28,
            store_items=[
                {"id": 31056, "num": 1, "price": 0, "frozen": True},
                {"id": 31001, "num": 1, "price": 50, "frozen": True},
                {"id": 31077, "num": 1, "price": 100, "frozen": True},
            ],
        )
        self.assertFalse(ev.is_recommended_free_store_item(st_frz["store_items"][0], st_frz))
        scored_f = ev.score_training_turn(st_frz, [_make_cmd(i, fail_rate=25) for i in range(1, 7)], strat)
        badge_f = ev.extract_weekday_shop_badge(st_frz, scored_cmds=scored_f, strategy=strat)
        self.assertEqual(badge_f, "")

        # 第 3 周周日 R21 关店前（周一 R22 为温泉合宿非比赛日且刷店）：31104 器材指导教程+ (4天) 覆盖 R22~R24 共 3 训纳入投资候选
        st_r21 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=21, round=14, round_type=2, weekend_day=2, ps=125, gold=340, temperature=-10,
            supactor_trammel={11010: 80, 32003: 100, 35002: 100, 13003: 90, 16002: 85},
            store_items=[{"id": 31104, "num": 1, "price": 120, "frozen": False}],
        )
        self.assertEqual(ev.count_training_days_in_window(21, 4, has_sat_train=False, state=st_r21), 3)
        wk_r21 = ev.evaluate_weekend_and_shop(st_r21, strat)
        self.assertIn("器材指导教程+", wk_r21.get("shop_one_line", "") + " " + " ".join(wk_r21.get("plan_steps") or []) + " " + wk_r21.get("headline", ""))
        self.assertNotIn("周二买", wk_r21.get("shop_one_line", ""))

    def test_xiaodeng_solo_triggers_teammate_pull_without_legacy_whistle(self):
        """刀 A：雪原单站小灯（0 队友）100% 触发合训/希雅拉人，且绝不误触老剧本口哨/经理充能；老剧本 ch5 零漂移。"""
        strat = _base_strategy()
        st_bz = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=22,
            round=15,
            temperature=-29,
            ps=120,
            main_char_id=1046,
            teammate_char_ids=[1012, 1007, 1013, 1030],
            mgr_energy=2,
            mgr_explosive=2,
        )
        cmd_xd = _make_cmd(1, gains={101: 30, 104: 15}, mate_count=0, has_xiaodeng=True, is_manager=False)
        cmd_plain = _make_cmd(2, gains={102: 30, 104: 15}, mate_count=0, has_xiaodeng=False, is_manager=False)
        scored = ev.score_training_turn(st_bz, [cmd_xd, cmd_plain], strat)
        by_idx = {x["idx"]: x for x in scored}
        # 单站小灯较无伴格显著高出 >= 50 EV（含合训与希雅拉人）
        self.assertGreater(by_idx[1]["score"] - by_idx[2]["score"], 50.0)
        rsn_1 = str(by_idx[1].get("reasons") or "")
        self.assertIn("小灯合训", rsn_1)
        self.assertIn("拉人", rsn_1)
        # 绝不触发老剧本经理爆气/口哨充能
        self.assertNotIn("爆气", rsn_1)
        self.assertNotIn("经理充能", rsn_1)
        self.assertNotIn("冲3爆", rsn_1)

        # 老剧本 ch5：has_xiaodeng 绝不生效，is_manager 照常生效（零漂移）
        st_ch5 = dict(st_bz, chapter_cfg_id=5, season_id=1)
        cmd_ch5_fake_xd = _make_cmd(1, gains={101: 30, 104: 15}, mate_count=0, has_xiaodeng=True, is_manager=False)
        cmd_ch5_mgr = _make_cmd(2, gains={102: 30, 104: 15}, mate_count=0, has_xiaodeng=False, is_manager=True)
        sc_ch5 = {x["idx"]: x for x in ev.score_training_turn(st_ch5, [cmd_ch5_fake_xd, cmd_ch5_mgr], strat)}
        self.assertNotIn("小灯", str(sc_ch5[1].get("reasons") or ""))
        self.assertIn("经理合训", str(sc_ch5[2].get("reasons") or ""))

    def test_blizzard_dynamic_future_heat_w4_lookahead_r36_line_and_reserve_ev(self):
        """刀 B：动态升温上限、W4 温泉周前瞻 R36、大师 R36 雪灯祭高权与 delta_t==0 低费餐车蓄水碾压高费球场。"""
        strat = _base_strategy()
        # 1) E30 建筑 6/3/7、余料 0/10/33、剩余 3 训(E31/32/33)：动态升温上限应显著低于旧版 3*5.5=16.5
        st_e30 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=30,
            round=21,
            temperature=-31,
            ps=120,
            building_levels_by_mat={21: 6, 22: 3, 23: 7},
            building_materials={21: 0, 22: 10, 23: 33},
        )
        max_h_e30 = ev._estimate_blizzard_max_future_heat(st_e30, [31, 32, 33])
        self.assertLessEqual(max_h_e30, 10.0)
        self.assertGreaterEqual(max_h_e30, 4.0)

        # 2) E32 (-28°C, 6/3/8, 余料 0/10/5, 全图 delta_t==0)：餐车 Lv3(差15材,+13) 蓄水应显著高于球场 Lv8(差65材,+16)
        st_e32 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=32,
            round=22,
            temperature=-28,
            ps=90,
            building_levels_by_mat={21: 6, 22: 3, 23: 8},
            building_materials={21: 0, 22: 10, 23: 5},
        )
        cmd_diner = _make_cmd(5, gains={105: 25}, preview_temperature=0, currency_tbl={22: 13})
        cmd_court = _make_cmd(3, gains={103: 25}, preview_temperature=0, currency_tbl={23: 16})
        t_diner = ev.calc_blizzard_temperature_ev(cmd_diner, st_e32, strat)
        t_court = ev.calc_blizzard_temperature_ev(cmd_court, st_e32, strat)
        self.assertGreater(t_diner["reserve_heat_ev"], 80.0)
        self.assertLess(t_court["reserve_heat_ev"], 15.0)
        self.assertGreater(t_diner["ev"] - t_court["ev"], 70.0)

        # 3) W4 温泉首日 E22 (-29°C, 扣 R29 赛后 -15°C -> eff=-44°C)：进入 R36 前瞻窗，+8°C 较 +4°C 显著更高
        st_e22 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=22,
            round=15,
            temperature=-29,
            building_levels_by_mat={21: 4, 22: 3, 23: 6},
            building_materials={21: 12, 22: 10, 23: 40},
        )
        t_8 = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=8), st_e22, strat)
        t_4 = ev.calc_blizzard_temperature_ev(_make_cmd(3, preview_temperature=4), st_e22, strat)
        self.assertGreater(t_8["sprint_ev"], 60.0)
        self.assertGreater(t_8["sprint_ev"] - t_4["sprint_ev"], 30.0)

        # 4) E33 最后 1 训大师 ch6 压线达 -20°C：雪灯祭成败线冲刺分 >= 300 EV（远高于旧版 75 EV）
        st_e33_ok = _make_blizzard_state(chapter_cfg_id=6, exp_round=33, round=23, temperature=-24)
        t_lock = ev.calc_blizzard_temperature_ev(_make_cmd(2, preview_temperature=4), st_e33_ok, strat)
        self.assertGreaterEqual(t_lock["sprint_ev"], 300.0)

    def test_master_teammate_insurance_and_minigame_15_18_and_inferred_enhance(self):
        """刀 C：大师 ch6 队友战力保险（ch5/ch7 零漂移）、小游戏 15/18 半价困难台、强化下界自动激活 40 级平铺。"""
        strat = _base_strategy()
        st_ch6_low = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=27,
            round=18,
            round_type=2,
            weekend_day=1,
            team_total_rank=21000,
            gasha_ppa={3: 30},
            minigame_ppa={3: 30},
            props={k: 700 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
        )
        st_ch6_safe = dict(st_ch6_low, team_total_rank=32000)
        st_ch7 = dict(st_ch6_low, chapter_cfg_id=7)
        st_ch5 = dict(st_ch6_low, chapter_cfg_id=5, season_id=1)

        # 1) 保险分隔离与平滑衰减
        self.assertEqual(ev.calc_blizzard_master_teammate_insurance_ev(st_ch5, source="gasha_stat", tier_bucket=3), 0.0)
        self.assertEqual(ev.calc_blizzard_master_teammate_insurance_ev(st_ch7, source="gasha_stat", tier_bucket=3), 0.0)
        self.assertEqual(ev.calc_blizzard_master_teammate_insurance_ev(st_ch6_safe, source="gasha_stat", tier_bucket=3), 0.0)
        ins_g3 = ev.calc_blizzard_master_teammate_insurance_ev(st_ch6_low, source="gasha_stat", tier_bucket=3)
        ins_m2 = ev.calc_blizzard_master_teammate_insurance_ev(st_ch6_low, source="minigame", tier_bucket=2)
        ins_m3 = ev.calc_blizzard_master_teammate_insurance_ev(st_ch6_low, source="minigame", tier_bucket=3)
        self.assertEqual(ins_g3, 16.0)
        self.assertEqual(ins_m2, 0.0)
        self.assertEqual(ins_m3, 3.5)

        # 商业街属性扭蛋吃到 +16 EV，普通小游戏 +0，周日盲池扭蛋同步受益
        ev_g_low, _, _ = ev.calc_gashapon_dynamic_ev(30016, 100, 0, st_ch6_low, strat)
        ev_g_safe, _, _ = ev.calc_gashapon_dynamic_ev(30016, 100, 0, st_ch6_safe, strat)
        self.assertAlmostEqual(ev_g_low - ev_g_safe, 16.0, delta=0.2)

        blind_low = ev.calc_sunday_blind_gasha_ev(120, st_ch6_low, strategy=strat)
        blind_safe = ev.calc_sunday_blind_gasha_ev(120, st_ch6_safe, strategy=strat)
        self.assertGreater(blind_low["machine_ev"], blind_safe["machine_ev"] + 5.0)

        # 2) 小游戏 15（体能·困难）与 18（运控·困难）半价 50 金按 100 困难台 + PPA 估值，绝不落入 60 分简单台
        for gid, lbl in ((15, "体能·困难"), (18, "运控·困难")):
            ev_mg, short_mg, disc_mg = ev.calc_minigame_dynamic_ev(gid, 50, 0, st_ch6_low, strat)
            self.assertIn(lbl, short_mg)
            self.assertEqual(disc_mg, "折50金")
            self.assertGreater(ev_mg, 130.0)

        # 3) 未点开强化面板时，season_enhance_total_lv_inferred=40 自动激活三建筑平铺激励，且仍保守锁住 210 级心愿门禁
        st_inf = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=10,
            round=7,
            season_enhance_total_lv=None,
            season_enhance_total_lv_inferred=40,
            building_levels_by_mat={21: 3, 22: 2, 23: 3},
            building_materials={21: 0, 22: 15, 23: 0},
        )
        st_no_inf = dict(st_inf, season_enhance_total_lv_inferred=None)
        self.assertTrue(ev.is_blizzard_wish_gated(st_inf))
        cmd_lv3 = _make_cmd(2, currency_tbl={22: 10})
        b_inf = ev.calc_blizzard_building_material_ev(cmd_lv3, st_inf, strat)
        b_no = ev.calc_blizzard_building_material_ev(cmd_lv3, st_no_inf, strat)
        self.assertGreater(b_inf["ev"], b_no["ev"])

    def test_blizzard_weekday_rest_material_ev_and_ch5_isolation(self):
        """雪原平日休息计入随机单建材 +10/+12 期望 EV（含升温/满级归零/末训禁休），且老剧本 ch5 零漂移。"""
        strat = _base_strategy()
        # 1) 老剧本 ch5 恒返 0.0
        st_ch5 = _make_blizzard_state(
            chapter_cfg_id=5,
            season_id=1,
            exp_round=18,
            round=12,
            ps=50,
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 5, 22: 5, 23: 5},
        )
        r5 = ev.calc_blizzard_weekday_rest_material_ev(st_ch5, strat)
        self.assertEqual(r5["ev"], 0.0)
        self.assertEqual(r5["mat_qty"], 0)
        cmds_base = [_make_cmd(i, gains={100 + i: 20}, ps=-20) for i in range(1, 7)]
        scored_ch5 = ev.score_training_turn(st_ch5, cmds_base, strat)
        rest_ch5 = next(x for x in scored_ch5 if x["idx"] == 0)
        self.assertNotIn("blizzard_rest_mat_ev", rest_ch5)
        self.assertNotIn("随机单建材", rest_ch5["reasons"])

        # 2) 雪原 ch6 平日休息：带薪火之灯 +12 > 无灯 +10 > 0，且计入 score_training_turn 休息候选
        st_ch6_lamp = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=18,
            round=12,
            ps=50,
            temperature=-22,
            building_levels_by_mat={21: 2, 22: 2, 23: 3},
            building_materials={21: 10, 22: 10, 23: 15},
            supactor_trammel={11010: 80},
            supactor_card_trammel={11010: 80},
            supactor_card_to_cfg={11010: 11010},
            supactor_awake_level={11010: 3},
        )
        st_ch6_nolamp = dict(
            st_ch6_lamp,
            has_lamp=False,
            lamp_trammel=0,
            lamp_awake_level=0,
            supactor_trammel={31003: 80},
            supactor_card_trammel={31003: 80},
            supactor_card_to_cfg={31003: 31003},
            supactor_awake_level={31003: 3},
        )
        res_lamp = ev.calc_blizzard_weekday_rest_material_ev(st_ch6_lamp, strat)
        res_nolamp = ev.calc_blizzard_weekday_rest_material_ev(st_ch6_nolamp, strat)
        self.assertEqual(res_lamp["mat_qty"], 12)
        self.assertEqual(res_nolamp["mat_qty"], 10)
        self.assertGreater(res_lamp["ev"], res_nolamp["ev"])
        self.assertGreater(res_nolamp["ev"], 5.0)
        # 差 10 材升级且在严寒 -22°C 时，存在期望破严寒升温 EV
        self.assertGreater(res_lamp["temp_ev"], 0.0)

        scored_ch6 = ev.score_training_turn(st_ch6_lamp, cmds_base, strat)
        rest_ch6 = next(x for x in scored_ch6 if x["idx"] == 0)
        self.assertAlmostEqual(rest_ch6["blizzard_rest_mat_ev"], res_lamp["ev"], places=1)
        self.assertIn("随机单建材+12", rest_ch6["reasons"])

        # 3) 三栋建筑全部满级时归零，且最后一训仍维持 -99.0 绝不休息
        st_maxed = dict(
            st_ch6_lamp,
            building_levels_by_mat={21: 12, 22: 12, 23: 12},
            building_max_levels={1: 15, 2: 12, 3: 12, 4: 12},
        )
        res_maxed = ev.calc_blizzard_weekday_rest_material_ev(st_maxed, strat)
        self.assertEqual(res_maxed["ev"], 0.0)

        st_final = dict(st_ch6_lamp, exp_round=48, round=32)
        scored_final = ev.score_training_turn(st_final, cmds_base, strat)
        rest_final = next(x for x in scored_final if x["idx"] == 0)
        self.assertEqual(rest_final["score"], -99.0)

    def test_blizzard_store_94_items_facility_lv_gain_and_weekday_triggers(self):
        """回归：雪原 94 种道具目录补齐后，设施教科书 lv_gain=1/2、平日/周末商店识别与奇妙秘籍+ PPA 全通。"""
        from edu_log_parser import apply_facility_book_purchase

        strat = _base_strategy()
        # 1) 雪原设施教科书 lv_gain=2 (31081) 严格大于 lv_gain=1 (31080)，且 31099 意识教科书映射 6 号位 +1
        st_fac = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=10,
            round=7,
            gold=320,
            train_levels={1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1},
            train_counts={1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0},
            train_up_need={1: 3, 2: 3, 3: 3, 4: 3, 5: 3, 6: 3},
            store_items=[
                {"id": 31080, "num": 1, "price": 100},
                {"id": 31081, "num": 1, "price": 150},
                {"id": 31099, "num": 1, "price": 100},
            ],
        )
        f80 = ev.calc_shop_facility_book_p5_ev(31080, st_fac, strat)
        f81 = ev.calc_shop_facility_book_p5_ev(31081, st_fac, strat)
        f99 = ev.calc_shop_facility_book_p5_ev(31099, st_fac, strat)
        self.assertEqual(f80["eff_lv"], 1)
        self.assertEqual(f81["eff_lv"], 2)
        self.assertGreater(f81["ev"], f80["ev"] * 1.4)
        self.assertEqual(f99["eff_lv"], 1)
        self.assertIn("Lv1➔Lv2", f99["tag"])
        self.assertIn("Lv1➔Lv3", f81["tag"])

        # edu_log_parser 购买设施书同步累计次数：31081 (+2 级 = +6 次)、31099 (+1 级 = +3 次)
        st_parse = {"train_counts": {1: 1, 6: 0}, "train_up_need": {1: 3, 6: 3}}
        apply_facility_book_purchase(st_parse, 31081)
        apply_facility_book_purchase(st_parse, 31099)
        self.assertEqual(st_parse["train_counts"][1], 7)
        self.assertEqual(st_parse["train_counts"][6], 3)

        # 2) 平日商店识别新补齐的 31071 特训牛奶+、31106 同心护符、31067 器材指导书、31045 器材手册(+5)
        st_wd = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=9,
            round=7,
            ps=95,
            gold=360,
            note_egg_bought=True,
            supactor_trammel={11010: 96, 12001: 96, 12002: 96, 13001: 96, 14001: 96},
            supactor_card_to_cfg={1: 11010, 2: 12001, 3: 12002, 4: 13001, 5: 14001},
            supactor_card_trammel={1: 96, 2: 96, 3: 96, 4: 96, 5: 96},
            store_items=[
                {"id": 31071, "num": 1, "price": 60},
                {"id": 31106, "num": 1, "price": 100},
                {"id": 31067, "num": 1, "price": 100},
                {"id": 31045, "num": 1, "price": 80},
            ],
        )
        cmds_wd = [
            _make_cmd(1, gains={101: 55, 102: 18}, ps=-22, gold_count=1, mate_count=2, mate_ids=[1011, 1021]),
        ]
        sc_wd = ev.score_training_turn(st_wd, cmds_wd, strat)
        tip_wd = ev.format_weekday_shop_tip(st_wd, scored_cmds=sc_wd, strategy=strat)
        badge_wd = ev.extract_weekday_shop_badge(st_wd, scored_cmds=sc_wd, strategy=strat)
        self.assertIn("特训牛奶+", tip_wd)
        self.assertIn("同心护符", tip_wd)
        self.assertIn("器材指导书", tip_wd)
        self.assertIn("器材手册", tip_wd)
        self.assertIn("特训牛奶+", badge_wd)
        self.assertIn("器材手册", badge_wd)

        # 3) 31074 苦味饮料+（-15 属性）即便 0 金也绝不判为无条件免费领；31054 酸奶+ 吃 store_ppa[3]
        self.assertFalse(ev.is_recommended_free_store_item({"id": 31074, "num": 1, "price": 0}, st_wd))
        st_ppa = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=28,
            round=19,
            store_ppa={2: 20, 3: 50},
            props={101: 900, 102: 900, 103: 900, 104: 900, 105: 900, 106: 1300},
            prop_max={k: 1800 for k in range(101, 107)},
        )
        meta_54 = ev._get_store_item_meta(31054, st_ppa)
        self.assertGreater(ev.estimate_potion_stat_ev(meta_54, st_ppa), 25.0)

        # 4) 31125 / 31129 奇妙秘籍+（紫档）吃商店 PPA[3]，31007 全能饮料（蓝档）吃商店 PPA[2] + 1200 折半
        r_125 = ev.calc_shop_stat_item_ev(31125, st_ppa, strategy=strat)  # 体能 900 (<1200): floor(25*1.5)=37
        r_129 = ev.calc_shop_stat_item_ev(31129, st_ppa, strategy=strat)  # 意识 1300 (>=1200): floor(25*1.5)//2=18
        r_007 = ev.calc_shop_stat_item_ev(31007, st_ppa, strategy=strat)  # 全属性+3 -> floor(3*1.2)=3
        self.assertEqual(r_125["real_gain"], 37)
        self.assertEqual(r_129["real_gain"], 18)
        self.assertGreater(r_007["ev"], 10.0)

        # 5) 31200 牧场牛奶（70金 精力+60+随机推荐属性+30 吃PPA[3]）精确按推荐属性维结算；31206 盲盒三明治（60金 随机+40 吃PPA[2]）零误差实锤；未知 31999 保持安全兜底
        meta_200 = ev._get_store_item_meta(31200, st_ppa)
        self.assertIsNotNone(meta_200)
        self.assertEqual(meta_200["name"], "牧场牛奶")
        self.assertTrue(ev.is_blizzard_item_restockable({"id": 31200, "price": 70, "num": 1}, st_ppa))
        rec_ids = set(ev.get_char_rec_stats(st_ppa))
        self.assertEqual(len(rec_ids), 2)
        # 仅两项推荐属性 <1200 且未满上限（其余 4 维全满）：ppa[3]=50% 时 base=30 -> floor(30*1.5)=45.0
        st_milk = dict(
            st_ppa,
            props={k: (900 if k in rec_ids else 1800) for k in range(101, 107)},
            prop_max={k: (2200 if k in rec_ids else 1800) for k in range(101, 107)},
        )
        self.assertEqual(ev.estimate_potion_stat_ev(meta_200, st_milk), 45.0)
        # 10% PPA 时 floor(30*1.1)=33.0（与 12/24 19:28 实机截图「+30 (+3)」一致）
        st_milk_10 = dict(st_milk, store_ppa={2: 10, 3: 10})
        self.assertEqual(ev.estimate_potion_stat_ev(meta_200, st_milk_10), 33.0)
        # 若两项推荐属性已满上限（即便其余 4 维未满），牧场牛奶推荐属性期望应为 0.0
        st_milk_rec_full = dict(
            st_ppa,
            props={k: (1800 if k in rec_ids else 900) for k in range(101, 107)},
            prop_max={k: (1800 if k in rec_ids else 2200) for k in range(101, 107)},
        )
        self.assertEqual(ev.estimate_potion_stat_ev(meta_200, st_milk_rec_full), 0.0)
        # 31204 自选三明治（原价130金 两个推荐属性各+40，12/26 R36 实机截图+日志：sPPA[2]=60%/sPPA[3]=55% 时卡面+40(+22)，确认吃 PPA[3]）
        meta_204 = ev._get_store_item_meta(31204, st_ppa)
        self.assertIsNotNone(meta_204)
        self.assertEqual(meta_204["name"], "自选三明治")
        self.assertTrue(ev.is_blizzard_item_restockable({"id": 31204, "price": 125, "num": 1}, st_ppa))
        st_204_real = dict(
            st_ppa,
            store_ppa={0: 40, 1: 40, 2: 60, 3: 55, 4: 55, 5: 55},
            store_extra_effect_pct=0,
            props={k: 950 for k in range(101, 107)},
            prop_max={k: 2100 for k in range(101, 107)},
        )
        r_204 = ev.calc_shop_stat_item_ev(31204, st_204_real, strategy=strat)
        # 两个推荐属性各 floor(40 * 1.55) = 62，合计实收 124（若误用 PPA[2]=60% 则会错算为 128）
        self.assertAlmostEqual(r_204["real_gain"], 124.0, places=6)
        # 31206 盲盒三明治（60金 随机1属性+40，12/25 实机截图+日志：sPPA=30% + eff66=12% 过1200 实收 floor(40*1.42)//2 = +28）
        meta_206 = ev._get_store_item_meta(31206, st_ppa)
        self.assertIsNotNone(meta_206)
        self.assertEqual(meta_206["name"], "盲盒三明治")
        self.assertTrue(ev.is_blizzard_item_restockable({"id": 31206, "price": 60, "num": 1}, st_ppa))
        st_206_real = dict(
            st_ppa,
            store_ppa={2: 30, 3: 30},
            store_extra_effect_pct=12,
            props={k: 1435 for k in range(101, 107)},
            prop_max={k: 2163 for k in range(101, 107)},
        )
        r_206 = ev.calc_shop_stat_item_ev(31206, st_206_real, strategy=strat)
        self.assertAlmostEqual(r_206["real_gain"], 28.0, places=6)
        # 复现 R44（次日 R45 刷毕业终店）训练流 102 金遇到 60 金盲盒三明治：必买不留遗憾，且常规蓝书不误推
        st_206_r44 = dict(
            st_206_real,
            exp_round=44,
            round=30,
            round_type=1,
            ps=91,
            gold=102,
            store_items=[
                {"id": 31206, "num": 1, "price": 60},
                {"id": 31031, "num": 2, "price": 60},
                {"id": 31000, "num": 2, "price": 30},
            ],
        )
        badge_206_r44 = ev.extract_weekday_shop_badge(st_206_r44, scored_cmds=[], strategy=strat)
        self.assertIn("盲盒三明治(60金)", badge_206_r44)
        st_blue_only_r44 = dict(st_206_r44, store_items=[{"id": 31031, "num": 2, "price": 60}])
        self.assertEqual(ev.extract_weekday_shop_badge(st_blue_only_r44, scored_cmds=[], strategy=strat), "")
        self.assertIsNone(ev._get_store_item_meta(31999, st_ppa))
        self.assertFalse(ev.is_blizzard_item_restockable({"id": 31999, "price": 60, "num": 1}, st_ppa))
        self.assertTrue(ev.is_blizzard_item_restockable({"id": 31071, "price": 0, "num": 1}, st_ppa))
        self.assertTrue(ev.is_blizzard_item_restockable({"id": 31045, "price": 80, "num": 1}, st_ppa))

    def test_rich_gold_low_stamina_recommends_yogurt_over_weekday_rest(self):
        """实机回归(2026-12-24 R33 452金 34/130体 酸奶100金)：充裕金币时用真实势能与边际金价推买药救训，而非静默改推休息。"""
        strat = _base_strategy()
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=33,
            round=23,
            ps=34,
            gold=452,
            temperature=-18,
            main_char_id=1013,
            teammate_char_ids=[1046, 1020, 1007, 1030],
            props={101: 1662, 102: 1508, 103: 1170, 104: 1162, 105: 1044, 106: 869},
            prop_max={101: 2794, 102: 2908, 103: 1923, 104: 1950, 105: 1913, 106: 1950},
            building_levels_by_mat={21: 6, 22: 6, 23: 7},
            building_materials={21: 23, 22: 10, 23: 45},
            store_ppa={1: 5, 2: 20, 3: 20},
            store_items=[
                {"id": 31051, "num": 1, "price": 120},
                {"id": 31083, "num": 2, "price": 60},
                {"id": 31027, "num": 2, "price": 60},
                {"id": 31059, "num": 1, "price": 25},
                {"id": 31076, "num": 2, "price": 60},
                {"id": 31053, "num": 1, "price": 100},
            ],
        )
        cmds = [
            _make_cmd(1, gains={101: 68, 105: 23}, ps=-21, fail_rate=34, rainbow_count=2),
            _make_cmd(5, gains={105: 26, 103: 11}, ps=-23, fail_rate=29, preview_temperature=3, currency_tbl={21: 14}, npc_currency_tbl={21: 3, 23: 15}, mate_count=1, mate_ids=[1046], has_xiaodeng=True),
            _make_cmd(6, gains={106: 18, 104: 8}, ps=4, fail_rate=0, currency_tbl={22: 12}, mate_count=2, mate_ids=[1020, 1030]),
        ]
        sc = ev.score_training_turn(st, cmds, strat)
        self.assertEqual(sc[0]["idx"], 0, f"未喝药前 34 体首选应为休息: {sc[:2]}")

        badge = ev.extract_weekday_shop_badge(st, scored_cmds=sc, strategy=strat)
        tip = ev.format_weekday_shop_tip(st, scored_cmds=sc, strategy=strat)
        self.assertIn("酸奶", badge)
        self.assertIn("酸奶", tip)

        # 若货架同时有小药(+20体 34->54 救不了训)与酸奶(+60体 34->94 救训)，不得被小药遮挡
        st_mix = dict(st, store_items=[{"id": 31000, "num": 2, "price": 30}, {"id": 31053, "num": 1, "price": 100}])
        badge_mix = ev.extract_weekday_shop_badge(st_mix, scored_cmds=sc, strategy=strat)
        self.assertIn("酸奶", badge_mix)

    def test_store_effect_type_66_three_real_cases_zero_error(self):
        """实机 3/3 零误差验证：商店「物超所值！」(effect_type=66) 与 store_ppa 线性叠加再按 >=1200 折半，且非硬编码 12%。"""
        strat = ev._get_default_strategy()
        # Case 1: 31222 (base 20, rand_1), PPA 20% + eff66 12% = 32%, 全维 1162 < 1200 -> floor(20*1.32) = +26
        st1 = _make_blizzard_state(
            chapter_cfg_id=6,
            props={k: 1162 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            store_ppa={2: 20},
            store_extra_effect_pct=12,
        )
        r1 = ev.calc_shop_stat_item_ev(31222, st1, strat)
        self.assertAlmostEqual(r1["real_gain"], 26.0, places=3)

        # Case 2: 31028 (防守秘籍+, base 40, stat=103), PPA 50% + eff66 12% = 62%, 1364 >= 1200 -> floor(40*1.62)//2 = +32
        st2 = _make_blizzard_state(
            chapter_cfg_id=6,
            props={101: 1000, 102: 1000, 103: 1364, 104: 1000, 105: 1000, 106: 1000},
            prop_max={k: 2200 for k in range(101, 107)},
            store_ppa={2: 50},
            store_extra_effect_pct=12,
        )
        r2 = ev.calc_shop_stat_item_ev(31028, st2, strat)
        self.assertAlmostEqual(r2["real_gain"], 32.0, places=3)

        # Case 3: 31023 (弹跳秘籍, base 20, stat=102), PPA 50% + eff66 12% = 62%, 1809 >= 1200 -> floor(20*1.62)//2 = +16
        st3 = _make_blizzard_state(
            chapter_cfg_id=6,
            props={101: 1000, 102: 1809, 103: 1000, 104: 1000, 105: 1000, 106: 1000},
            prop_max={k: 2500 for k in range(101, 107)},
            store_ppa={2: 50},
            store_extra_effect_pct=12,
        )
        r3 = ev.calc_shop_stat_item_ev(31023, st3, strat)
        self.assertAlmostEqual(r3["real_gain"], 16.0, places=3)

        # 动态验证非 12 值（例如 25%）：31023 (base 20, PPA 50%+25%=75%, 1809 >= 1200) -> floor(20*1.75)//2 = 17
        st3_dyn = dict(st3, store_extra_effect_pct=25)
        r3_dyn = ev.calc_shop_stat_item_ev(31023, st3_dyn, strat)
        self.assertAlmostEqual(r3_dyn["real_gain"], 17.0, places=3)

        # 老剧本 ch5 严守零漂移（忽略 store_extra_effect_pct）
        st_ch5 = _make_blizzard_state(
            chapter_cfg_id=5,
            props={k: 900 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
            store_extra_effect_pct=50,
        )
        r_ch5 = ev.calc_shop_stat_item_ev(1001, st_ch5, strat)
        st_ch5_zero = dict(st_ch5, store_extra_effect_pct=0)
        r_ch5_zero = ev.calc_shop_stat_item_ev(1001, st_ch5_zero, strat)
        self.assertEqual(r_ch5["real_gain"], r_ch5_zero["real_gain"])

    def test_blizzard_deer_path_85ps_low_gold_beats_big_rest_and_r8_5c_threshold(self):
        """实机试玩回归：① 后山鹿道(9,102) 85体缺钱严格反超大休(9,103)且文案含+40体+20~60金；② R8暴风雪读5°C门槛。"""
        strat = ev._get_default_strategy()
        # 1) 周日单步：ps=85/130、gold=20（中高体且缺钱），(9, 102) 后山鹿道(+40体+40金)必须严格反超 (9, 103) 湖边大休(+90体0金)
        st_sun = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=14,
            round=10,
            round_type=2,
            weekend_day=2,
            ps=85,
            ps_max=130,
            gold=20,
            temperature=-18,
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
            work_base_salaries={104: 80, 105: 130},
            store_items=[],
        )
        adv = ev.evaluate_weekend_and_shop(st_sun, strat)
        a_map = adv["act_ev_map"]
        self.assertIn((9, 102), a_map)
        self.assertIn((9, 103), a_map)
        self.assertGreater(
            a_map[(9, 102)]["total_ev"],
            a_map[(9, 103)]["total_ev"],
            f"85体缺钱时后山鹿道(+40体+40金)应反超大休(+90体): 102={a_map[(9, 102)]}, 103={a_map[(9, 103)]}",
        )
        self.assertIn("后山鹿道(+40体+20~60金)", a_map[(9, 102)]["compact"])
        self.assertNotIn("划船", a_map[(9, 102)]["compact"])

        # 2) R8 暴风雪冲温门槛必须读 by_round[8].great_min_temp == 5（0°C 仍未达大成功，升温到 5°C 才锁 5°C 大成功）
        st_r8 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=5,
            round=5,
            temperature=0,
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 15, 22: 15, 23: 15},
        )
        cmd_heat_r8 = _make_cmd(1, gains={101: 25, 102: 10}, preview_temperature=5, currency_tbl={23: 10})
        t_res = ev.calc_blizzard_temperature_ev(cmd_heat_r8, st_r8, strat)
        self.assertTrue(t_res["can_reach_great"], f"R8 从 0°C 升 +5°C 应触发 5°C 大成功冲刺: {t_res}")
        self.assertTrue(any("5°C" in r for r in t_res["reasons"]), f"R8 理由应写明 5°C 大成功线: {t_res['reasons']}")

    def test_lamp_next_event_pop_window_and_fired_suppression(self):
        """回归：薪火之灯下训回体预告严格尊重已触发集合与固定剧情挡槽回合（含 ER=9/17/23/24/32(ch6) 挡槽与 ER=22→23 空槽放行）。"""
        # 1) 未触发 50 熟前 ER=11 正常报 6101002 (+40体)
        st_50 = _make_blizzard_state(chapter_cfg_id=6, exp_round=11, round=8, lamp_trammel=57, lamp_fired_events=set())
        c_50 = ev.get_upcoming_schedule_context(st_50)
        self.assertEqual(c_50["lamp_next_event"], "6101002")
        self.assertEqual(c_50["weekday_next_turn_heal"], 40)

        # 2) 已触发 6101002 且满 70 熟 -> 推进至 6101004 (+70体)；全触发后彻底清零
        st_70 = _make_blizzard_state(chapter_cfg_id=6, exp_round=16, round=11, lamp_trammel=70, lamp_fired_events={"6101002"})
        c_70 = ev.get_upcoming_schedule_context(st_70)
        self.assertEqual(c_70["lamp_next_event"], "6101004")
        self.assertEqual(c_70["weekday_next_turn_heal"], 70)
        self.assertEqual(c_70["weekday_next_turn_choice_heal"], 70)
        self.assertEqual(c_70["weekday_next_turn_auto_heal"], 0)

        st_done = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=38,
            round=28,
            lamp_trammel=100,
            lamp_fired_events={"6101002", "6101004", "6101006"},
        )
        c_done = ev.get_upcoming_schedule_context(st_done)
        self.assertIsNone(c_done["lamp_next_event"])
        self.assertEqual(c_done["weekday_next_turn_heal"], 0)
        self.assertNotIn("薪火之灯", c_done["weekday_heal_note"])

        # 3) 实机 4/4 挡槽回合（ER=9 次日集训、ER=17 次日温泉前夕、ER=23/24 温泉固定剧情、大师 ER=32 次日雪灯预感、周五）绝不误报下训回体
        for blocked_er in (5, 9, 12, 17, 19, 23, 24, 26, 32, 33, 40):
            st_blk = _make_blizzard_state(chapter_cfg_id=6, exp_round=blocked_er, round=10, lamp_trammel=57, lamp_fired_events=set())
            c_blk = ev.get_upcoming_schedule_context(st_blk)
            self.assertEqual(c_blk["weekday_next_turn_heal"], 0, f"ch6 ER={blocked_er} 次日被挡/周末，不应报下训灯回体")

        # 4) 实机 14_58_09 R1 实锤：ER=22 (温泉周一) 次日 ER=23 (温泉周二) 为空槽可弹 6101004
        st_er22 = _make_blizzard_state(chapter_cfg_id=7, exp_round=22, round=15, lamp_trammel=80, lamp_fired_events={"6101002"})
        c_er22 = ev.get_upcoming_schedule_context(st_er22)
        self.assertEqual(c_er22["lamp_next_event"], "6101004")
        self.assertEqual(c_er22["weekday_next_turn_heal"], 70)

    def test_queued_choice_heal_never_zeroes_story_stamina_ev_and_keeps_concavity(self):
        """回归：次日排队多选一回体事件 (6101004/ID71) 不得硬平移截顶把训前事件有效回体算成 EV 0，且全区保持严格凹性与档位支配。"""
        strat = _base_strategy()
        # 1) 实机复现：ch6 R11 触发 50 熟 6101002，ps=106/130 (实回+24)，小灯已 70 熟（次日排队 6101004）
        st_106 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=11,
            round=10,
            round_type=1,
            ps=106,
            ps_max=130,
            gold=217,
            has_lamp=True,
            lamp_trammel=70,
            lamp_fired_events={"6101002"},
            props={k: 450 for k in range(101, 107)},
            prop_max={k: 1800 for k in range(101, 107)},
        )
        res_106 = ev.evaluate_story_event("6101002", "薪火之灯-50熟练度", st_106, strat, {})
        evs_106 = {o["b_idx"]: o["ev"] for o in res_106["scored_options"]}
        self.assertGreaterEqual(evs_106["2"], 4.5, f"实回+24精力不得因次日6101004被清零: {evs_106}")
        self.assertLess(evs_106["2"], evs_106["3"], f"106体次日有6101004时仍应推荐+40金币: {evs_106}")

        # 2) 中低体零溢出守卫：ps=74/82 时 +40 精力回体绝不得被次日 +70 排队事件清零
        for ps_mid in (74, 82):
            st_mid = dict(st_106, ps=ps_mid)
            res_mid = ev.evaluate_story_event("6101002", "薪火之灯-50熟练度", st_mid, strat, {})
            evs_mid = {o["b_idx"]: o["ev"] for o in res_mid["scored_options"]}
            self.assertGreaterEqual(evs_mid["2"], 12.0, f"ps={ps_mid} 零溢出+40回体应有显著正EV: {evs_mid}")

        # 3) 强制每晚自动回体 (+30/晚, state 308)：训前事件扣除本回合 1 训耗体缓冲，ps=106 实回+24 同样不得清零
        st_regen = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=11,
            round=10,
            round_type=1,
            ps=106,
            ps_max=130,
            gold=217,
            has_lamp=True,
            lamp_trammel=50,
            lamp_fired_events={"6101002"},
            active_states={308},
            state_rounds={308: 3},
            props={k: 450 for k in range(101, 107)},
            prop_max={k: 1800 for k in range(101, 107)},
        )
        ctx_regen = ev.get_upcoming_schedule_context(st_regen, strategy=strat)
        self.assertEqual(ctx_regen["weekday_next_turn_auto_heal"], 30)
        self.assertEqual(ctx_regen["weekday_next_turn_choice_heal"], 0)
        res_regen = ev.evaluate_story_event("6101002", "薪火之灯-50熟练度", st_regen, strat, {})
        evs_regen = {o["b_idx"]: o["ev"] for o in res_regen["scored_options"]}
        self.assertGreaterEqual(evs_regen["2"], 10.0, f"每晚+30回体下训前106体实回+24不应撞顶归零: {evs_regen}")

        # 4) 全定义域严格单调、严格凹性与三档斜率单调支配 (dry >= +30 >= +40 >= +70)
        for er_c in (3, 10, 16, 22, 30, 37):
            st_dry = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=er_c, round=max(1, er_c - 2), round_type=1,
                ps=80, ps_max=140, has_lamp=True, lamp_trammel=100,
                lamp_fired_events={"6101002", "6101004", "6101006"},
            )
            ctx_dry = dict(ev.get_upcoming_schedule_context(st_dry, strategy=strat), weekday_next_turn_auto_heal=0, weekday_next_turn_choice_heal=0)
            ctx_30 = dict(ctx_dry, weekday_next_turn_choice_heal=30)
            ctx_40 = dict(ctx_dry, weekday_next_turn_choice_heal=40)
            ctx_70 = dict(ctx_dry, weekday_next_turn_choice_heal=70)
            for tag, cx in (("dry", ctx_dry), ("c30", ctx_30), ("c40", ctx_40), ("c70", ctx_70)):
                vals = [ev.calc_stamina_potential(p, st_dry, sched_ctx=cx, is_weekend=False, strategy=strat) for p in range(141)]
                for p in range(140):
                    self.assertGreaterEqual(vals[p + 1], vals[p], f"ER={er_c} {tag} ps={p} 必须单调非减")
                for p in range(1, 140):
                    d_left = round(vals[p] - vals[p - 1], 4)
                    d_right = round(vals[p + 1] - vals[p], 4)
                    self.assertLessEqual(d_right, d_left + 1e-6, f"ER={er_c} {tag} ps={p} 违反凹性: {d_left} -> {d_right}")
            for p in range(140):
                sl_dry = ev.calc_stamina_potential_delta(p, p + 1, st_dry, sched_ctx=ctx_dry, is_weekend=False, strategy=strat)
                sl_30 = ev.calc_stamina_potential_delta(p, p + 1, st_dry, sched_ctx=ctx_30, is_weekend=False, strategy=strat)
                sl_40 = ev.calc_stamina_potential_delta(p, p + 1, st_dry, sched_ctx=ctx_40, is_weekend=False, strategy=strat)
                sl_70 = ev.calc_stamina_potential_delta(p, p + 1, st_dry, sched_ctx=ctx_70, is_weekend=False, strategy=strat)
                self.assertGreaterEqual(sl_dry, sl_30 - 1e-6)
                self.assertGreaterEqual(sl_30, sl_40 - 1e-6)
                self.assertGreaterEqual(sl_40, sl_70 - 1e-6)
                self.assertGreater(sl_70, 0.0, f"ER={er_c} ps={p} 多选一排队不得把未满体边际斜率清零")


class TestBlizzardSnowLanternEconomyAndBlindGasha(unittest.TestCase):
    """雪原大师 ch6 雪灯祭跨周留金（W4/W5/W6）与周日盲盒 gasha_ppa 专项回归测试。"""

    def test_w5_snow_lantern_reachable_blocks_low_eff_books_and_w4_early_diner_aligned(self):
        """W5 雪灯祭可达（R34/R35 temp >= -20）拦住 60 金普通秘籍与 30 金随机饮，且 W4 餐车早满 Lv5 不倒挂漏买。"""
        strat = _base_strategy()
        # 复现 12_24___18_36_12 r2 R35：422 金，PPA+20%，temp=-15°C（100% 触发 R36 雪灯祭）
        st_r35 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            ps=95,
            gold=422,
            temperature=-15,
            props={k: 1350 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            store_ppa={1: 5, 2: 20, 3: 20},
            gasha_ppa={1: 55, 2: 55, 3: 45, 4: 45},
            minigame_ppa={1: 55, 2: 55, 3: 45, 4: 45},
            normal_store_buy_cnt=5,
            store_items=[
                {"id": 31039, "num": 1, "price": 60},  # 意识秘籍 (0.400/g)
                {"id": 31015, "num": 1, "price": 30},  # 随机属性饮 (~0.410/g)
                {"id": 31076, "num": 1, "price": 60},  # 特调专属饮料 (0.400/g)
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv_r35 = ev.evaluate_weekend_and_shop(st_r35, strat)
        headline_r35 = adv_r35.get("headline", "")
        self.assertNotIn("意识秘籍", headline_r35)
        self.assertNotIn("偶然饮料", headline_r35)
        self.assertNotIn("特调专属饮料", headline_r35)
        # 叠加 eff66=12% (PPA+32%) 后仍拦住 60 金普通秘籍 (0.433/g) 与 30 金偶然饮料
        st_r35_e66 = dict(st_r35, store_extra_effect_pct=12)
        adv_e66 = ev.evaluate_weekend_and_shop(st_r35_e66, strat)
        self.assertNotIn("意识秘籍", adv_e66.get("headline", ""))
        self.assertNotIn("偶然饮料", adv_e66.get("headline", ""))

        # W4 餐车提前升至 Lv5 (PPA+20%)：220 金现金也不提前漏买 45~60 金普书
        st_r28 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=28,
            round=19,
            round_type=2,
            weekend_day=2,
            ps=120,
            gold=220,
            temperature=-8,
            props={k: 1350 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            building_levels_by_mat={21: 6, 22: 5, 23: 7},
            store_ppa={1: 5, 2: 20, 3: 20},
            normal_store_buy_cnt=0,
            store_items=[
                {"id": 31035, "num": 1, "price": 60},  # 体能秘籍 (0.400/g)
                {"id": 31108, "num": 1, "price": 45},  # 奇妙投射秘籍 (0.400/g)
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv_r28 = ev.evaluate_weekend_and_shop(st_r28, strat)
        self.assertNotIn("体能秘籍", adv_r28.get("headline", ""))
        self.assertNotIn("奇妙投射秘籍", adv_r28.get("headline", ""))

        # 复现 2026-12-26 希雅雪原大师 R28：餐车 Lv6(PPA+25%) + eff66(+12%) = +37%，周六+140金印钞机，342金：
        # 应拦住 60金 奇妙弹跳秘籍+×2 (0.567/g)，把钱留给 W6 雪灯祭；但 31206 盲盒三明治 (0.90/g) 或真溢出 650金 仍精准放行
        st_r28_hi = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=28,
            round=23,
            round_type=2,
            weekend_day=2,
            ps=106,
            gold=342,
            temperature=1,
            props={101: 1070, 102: 1526, 103: 1262, 104: 1036, 105: 914, 106: 1040},
            prop_max={101: 2038, 102: 2725, 103: 2450, 104: 2605, 105: 2038, 106: 2056},
            building_levels_by_mat={21: 7, 22: 6, 23: 7},
            store_ppa={1: 10, 2: 25, 3: 25, 4: 25, 5: 25},
            store_extra_effect_pct=12,
            normal_store_buy_cnt=6,
            note_egg_seen=True,
            active_states={492},  # 周六 +110金 + 餐车 Lv3+ +30金 = 140金印钞机
            store_items=[
                {"id": 31113, "num": 2, "price": 60},  # 奇妙弹跳秘籍+ (0.567/g)
                {"id": 31016, "num": 1, "price": 50},  # 随机属性饮+ (0.546/g)
                {"id": 31019, "num": 2, "price": 60},  # 投射秘籍 (0.453/g)
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv_r28_hi = ev.evaluate_weekend_and_shop(st_r28_hi, strat)
        self.assertNotIn("奇妙弹跳秘籍+", adv_r28_hi.get("headline", ""))
        self.assertNotIn("投射秘籍", adv_r28_hi.get("headline", ""))
        self.assertNotIn("偶然饮料+", adv_r28_hi.get("headline", ""))

        # 同局势若刷出超模 31206 盲盒三明治 (60金, ~0.90/g) 仍应精准放行
        st_r28_sw = dict(
            st_r28_hi,
            store_items=[
                {"id": 31113, "num": 2, "price": 60},
                {"id": 31206, "num": 1, "price": 60},
            ],
        )
        adv_r28_sw = ev.evaluate_weekend_and_shop(st_r28_sw, strat)
        self.assertIn("盲盒三明治", adv_r28_sw.get("headline", ""))
        self.assertNotIn("奇妙弹跳秘籍+", adv_r28_sw.get("headline", ""))

        # 真溢出 650金 时仍正常清仓防爆仓
        st_r28_ovf = dict(st_r28_hi, gold=650)
        adv_r28_ovf = ev.evaluate_weekend_and_shop(st_r28_ovf, strat)
        self.assertIn("奇妙弹跳秘籍+", adv_r28_ovf.get("headline", ""))

    def test_w5_snow_lantern_unreachable_falls_back_naturally(self):
        """W5 周末温度 < -20°C（雪灯祭无望）低于雪灯祭档且与 W6 无倒挂：富余金放行普书，低金低体护住买药与流动底仓。"""
        strat = _base_strategy()
        st_ok = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=35, round=24, round_type=2, weekend_day=2,
            ps=100, gold=422, temperature=-20, store_ppa={2: 20},
            props={k: 1350 for k in range(101, 107)}, prop_max={k: 2200 for k in range(101, 107)},
            store_items=[{"id": 31039, "num": 1, "price": 60}, {"id": 31015, "num": 1, "price": 30}],
        )
        st_dead = dict(st_ok, temperature=-21)
        st_w6_no_fest = dict(st_dead, exp_round=42, round=28, witch_burst=False)
        kg_ok = ev.calc_keep_gold_ev(422, st_ok, strategy=strat)
        kg_dead = ev.calc_keep_gold_ev(422, st_dead, strategy=strat)
        self.assertGreater(kg_ok, kg_dead + 30.0)
        # 严格消除 W5 无雪灯祭 -> W6 无雪灯祭跨周倒挂，且在 0..1200 全网格满足单调凹性
        for arch in ("training", "store", "minigame"):
            a_strat = dict(strat, archetype=arch)
            vals_d = [ev.calc_keep_gold_ev(g, st_dead, strategy=a_strat) for g in range(0, 1201)]
            for g in (60, 150, 287, 422, 700, 1000):
                self.assertGreaterEqual(
                    vals_d[g] + 1e-6,
                    ev.calc_keep_gold_ev(g, st_w6_no_fest, strategy=a_strat),
                    f"cross-week inversion arch={arch} g={g}",
                )
            for g in range(0, 1199):
                d2 = (vals_d[g + 2] - vals_d[g + 1]) - (vals_d[g + 1] - vals_d[g])
                self.assertLessEqual(d2, 1e-6, f"non-concave arch={arch} g={g} d2={d2}")
        # 现金充裕（422 金）时仍放行 60 金普通秘籍；低金低体（287 金 / 74 体）时拦住 60 金蓝书并保住 50 金精力饮料+
        adv_dead = ev.evaluate_weekend_and_shop(st_dead, strat)
        self.assertIn("意识秘籍", adv_dead.get("headline", ""))

        st_tight = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=35, round=24, round_type=2, weekend_day=2,
            ps=74, gold=287, temperature=-23, store_ppa={2: 20}, normal_store_buy_cnt=4,
            props={k: 1350 for k in range(101, 107)}, prop_max={k: 2200 for k in range(101, 107)},
            store_items=[
                {"id": 31001, "num": 2, "price": 50},   # 精力饮料+ (+45体)
                {"id": 31023, "num": 2, "price": 60},   # 弹跳秘籍 (0.40/g)
                {"id": 31077, "num": 2, "price": 100},  # 特调专属饮料+ (0.48/g)
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv_tight = ev.evaluate_weekend_and_shop(st_tight, strat)
        self.assertIn("精力饮料+", adv_tight.get("headline", ""))
        self.assertNotIn("弹跳秘籍", adv_tight.get("headline", ""))
        self.assertIn("无雪灯祭", adv_tight.get("hud_lookahead", ""))

        # 温度达标（-15°C 雪灯祭可达）且 normal_store_buy_cnt=4 时，买 5 赠礼绝不顶穿 W5 雪灯祭留金线
        st_warm_b4 = dict(st_tight, temperature=-15)
        adv_warm_b4 = ev.evaluate_weekend_and_shop(st_warm_b4, strat)
        self.assertIn("雪灯祭", adv_warm_b4.get("hud_lookahead", ""))
        self.assertIn("精力饮料+", adv_warm_b4.get("headline", ""))
        self.assertNotIn("特调专属饮料+", adv_warm_b4.get("headline", ""))
        self.assertNotIn("弹跳秘籍", adv_warm_b4.get("headline", ""))

    def test_w5_overflow_gold_or_high_value_pp_book_still_allowed(self):
        """W5 现金真溢出（750 金）或顶级 130 金 ++ 书 / <1200 短板双倍维仍准确放行。"""
        strat = _base_strategy()
        # 1) 422 金时 130 金 ++ 书 (0.554/g > 0.46~0.52) 精准放行，同时普通 60 金书仍被拦住
        st_pp = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=35, round=24, round_type=2, weekend_day=2,
            ps=105, gold=422, temperature=-15, store_ppa={2: 20},
            props={k: 1350 for k in range(101, 107)}, prop_max={k: 2200 for k in range(101, 107)},
            store_items=[
                {"id": 31033, "num": 1, "price": 130},  # 运控秘籍++ (0.554/g)
                {"id": 31039, "num": 1, "price": 60},   # 意识秘籍 (0.400/g)
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv_pp = ev.evaluate_weekend_and_shop(st_pp, strat)
        self.assertIn("运控秘籍++", adv_pp.get("headline", ""))
        self.assertNotIn("意识秘籍", adv_pp.get("headline", ""))

        # 2) 真溢出 750 金（落入 >600 金 0.26 泄洪段）：顺手清仓防爆仓
        st_ovf = dict(st_pp, gold=750)
        adv_ovf = ev.evaluate_weekend_and_shop(st_ovf, strat)
        self.assertIn("运控秘籍++", adv_ovf.get("headline", ""))
        self.assertIn("意识秘籍", adv_ovf.get("headline", ""))

        # 3) 422 金下 <1200 短板维叠加 130 金 ++ 书同样放行
        st_short = dict(st_pp, props={101: 1350, 102: 1350, 103: 1350, 104: 1350, 105: 900, 106: 1350})
        adv_short = ev.evaluate_weekend_and_shop(st_short, strat)
        self.assertIn("运控秘籍++", adv_short.get("headline", ""))

    def test_w6_witch_burst_keep_gold_lower_than_w6_books_and_clears_shop(self):
        """W6 雪灯祭生效中（R41/R42）留金斜率严格低于雪灯祭当周 60 金普通书效率，果断吃干抹净高 PPA 商店。"""
        strat = _base_strategy()
        for sp2 in (30, 50, 55):
            st_w6 = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=42, round=28, round_type=2, weekend_day=2,
                ps=120, gold=240, temperature=-17, witch_burst=True, active_states={9903300},
                props={k: 1350 for k in range(101, 107)}, prop_max={k: 2200 for k in range(101, 107)},
                store_ppa={1: 35, 2: sp2, 3: sp2},
                store_items=[
                    {"id": 31039, "num": 1, "price": 60},
                    {"id": 31027, "num": 1, "price": 60},
                    {"id": 31015, "num": 1, "price": 30},
                ],
                weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
            )
            # W6 当周 60 金普通书单金效率
            book_res = ev.calc_shop_stat_item_ev(31039, st_w6, strat)
            book_eff = book_res["ev"] / 60.0
            # 全程边际留金斜率（含 0~80 缓冲、tier1、tier2）严格低于当周普通蓝书单金效率
            for g_pt in (40, 150, 300, 600):
                m_slope = ev.calc_keep_gold_ev(g_pt, st_w6, strategy=strat) - ev.calc_keep_gold_ev(g_pt - 1, st_w6, strategy=strat)
                self.assertLess(m_slope, book_eff, f"sp2={sp2} g={g_pt}: slope {m_slope:.3f} >= book_eff {book_eff:.3f}")
            # R42 240 金应清仓雪灯祭高 PPA 商店货
            adv_w6 = ev.evaluate_weekend_and_shop(st_w6, strat)
            self.assertIn("意识秘籍", adv_w6.get("headline", ""))
            self.assertIn("防守秘籍", adv_w6.get("headline", ""))

    def test_sunday_blind_gasha_scales_with_gasha_ppa_without_inflating_note_or_insurance(self):
        """周日盲盒接入雪原 gasha_ppa：提升 +30% 时盲盒 EV 合理上升，#82 笔记彩蛋与队友保险分绝不放大。"""
        strat = _base_strategy()
        # 1) W3 未消耗 #82：对比 gasha_ppa=0 vs +30% vs +60%
        st_p0 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=20, round=14, round_type=2, weekend_day=1,
            gold=200, team_total_rank=35000, gasha_ppa={}, note_stat_sum=180, note_cap_sum=100,
        )
        st_p30 = dict(st_p0, gasha_ppa={1: 30, 2: 30, 3: 30, 4: 30})
        st_p60 = dict(st_p0, gasha_ppa={1: 60, 2: 60, 3: 60, 4: 60})
        b0 = ev.calc_sunday_blind_gasha_ev(160, st_p0, strategy=strat)
        b30 = ev.calc_sunday_blind_gasha_ev(160, st_p30, strategy=strat)
        b60 = ev.calc_sunday_blind_gasha_ev(160, st_p60, strategy=strat)
        self.assertGreater(b30["machine_ev"], b0["machine_ev"] + 10.0)
        self.assertGreater(b60["machine_ev"], b30["machine_ev"] + 10.0)
        self.assertGreater(b30["total_ev"], b0["total_ev"] + 10.0)

        # 2) 验证 #82 笔记彩蛋分值严格不被 gasha_ppa 放大：将 note_stat_sum 提高 +100，tier4_ev 增量在 p0 与 p60 完全相同
        st_p0_hi_note = dict(st_p0, note_stat_sum=280)
        st_p60_hi_note = dict(st_p60, note_stat_sum=280)
        dt4_p0 = ev.calc_sunday_blind_gasha_ev(160, st_p0_hi_note, strategy=strat)["tier4_ev"] - b0["tier4_ev"]
        dt4_p60 = ev.calc_sunday_blind_gasha_ev(160, st_p60_hi_note, strategy=strat)["tier4_ev"] - b60["tier4_ev"]
        self.assertAlmostEqual(dt4_p0, dt4_p60, delta=0.2)

        # 3) 验证队友保险分绝不被 gasha_ppa 放大：仅把权重锁 100% 在 tier3 且 budget=120，高低总战力差值在 p0 与 p60 完全一致
        st_ins_p0_lo = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=34, round=24, round_type=2, weekend_day=1,
            team_total_rank=21000, gasha_weights={1: 0, 2: 0, 3: 100, 4: 0}, gasha_ppa={},
        )
        st_ins_p0_hi = dict(st_ins_p0_lo, team_total_rank=35000)
        st_ins_p60_lo = dict(st_ins_p0_lo, gasha_ppa={1: 60, 2: 60, 3: 60, 4: 60})
        st_ins_p60_hi = dict(st_ins_p0_hi, gasha_ppa={1: 60, 2: 60, 3: 60, 4: 60})
        diff_ins_0 = (
            ev.calc_sunday_blind_gasha_ev(120, st_ins_p0_lo, strategy=strat)["machine_ev"]
            - ev.calc_sunday_blind_gasha_ev(120, st_ins_p0_hi, strategy=strat)["machine_ev"]
        )
        diff_ins_60 = (
            ev.calc_sunday_blind_gasha_ev(120, st_ins_p60_lo, strategy=strat)["machine_ev"]
            - ev.calc_sunday_blind_gasha_ev(120, st_ins_p60_hi, strategy=strat)["machine_ev"]
        )
        self.assertGreater(diff_ins_0, 10.0)
        self.assertAlmostEqual(diff_ins_0, diff_ins_60, delta=0.2)

    def test_ch6_w4_w5_w6_keep_gold_monotone_and_strictly_concave_grid(self):
        """雪原大师 ch6 W1~W6 四流派在整数网格 0..1200 上严格单调递增且二阶差分 <= 0（零锯齿）。"""
        base = _base_strategy()
        for arch in ("training", "store", "gacha", "minigame"):
            strat = dict(base, archetype=arch)
            for er, temp, witch, sp2 in (
                (7, -18, False, 10),
                (14, -15, False, 20),
                (21, -16, False, 38),
                (27, -8, False, 20),
                (34, -15, False, 20),
                (35, -15, False, 32),
                (41, -18, True, 50),
                (42, -17, True, 55),
            ):
                for end_ps in (None, 45):
                    st = _make_blizzard_state(
                        chapter_cfg_id=6, exp_round=er, round=max(1, er - 10),
                        round_type=2, weekend_day=2 if er in (7, 14, 21, 35, 42) else 1,
                        temperature=temp, witch_burst=witch,
                        active_states=({9903300} if witch else set()),
                        teammate_char_ids=[1004, 1037, 1029, 1036],
                        store_ppa={2: sp2},
                        building_levels_by_mat={21: 6, 22: 6, 23: 7},
                    )
                    vals = [ev.calc_keep_gold_ev(g, st, end_ps=end_ps, strategy=strat) for g in range(0, 1201)]
                    for g in range(0, 1200):
                        self.assertGreaterEqual(
                            vals[g + 1] + 1e-9, vals[g],
                            f"non-monotone arch={arch} er={er} end_ps={end_ps} g={g}",
                        )
                    for g in range(0, 1199):
                        d2 = (vals[g + 2] - vals[g + 1]) - (vals[g + 1] - vals[g])
                        self.assertLessEqual(
                            d2, 1e-6,
                            f"non-concave arch={arch} er={er} end_ps={end_ps} g={g} d2={d2}",
                        )

    def test_ch6_w1_to_w3_snow_lantern_aligned_blocks_pre_onsen_shopping_spree(self):
        """2026-12-26 实机回归：ch6 W1~W3 接入雪灯祭前瞻，消除 W3->W4 3× 倒挂导致的温泉前 R21 疯狂扫店。"""
        strat = _base_strategy()

        # 1) 复现朋友第 5 局 R21（闪堂电·训练流）：营舍 Lv.6 (+18%) 推高 store_ppa=38%，358 金、+140 周补助、#82 已买；
        #    应拦住 6 件常规属性货（31125/31016/31124）改推湖边大休，但 31206 盲盒三明治与 680 金真溢出仍精准放行
        st_r21_run5 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=21,
            round=15,
            round_type=2,
            weekend_day=2,
            main_char_id=1007,
            teammate_char_ids=[1046, 1012, 1013, 1030],
            ps=67,
            max_ps=130,
            gold=358,
            temperature=-16,
            props={101: 720, 102: 880, 103: 680, 104: 750, 105: 690, 106: 760},
            prop_max={k: 1800 for k in range(101, 107)},
            building_levels_by_mat={21: 6, 22: 4, 23: 6},
            store_ppa={1: 10, 2: 38, 3: 38, 4: 38, 5: 38},
            normal_store_buy_cnt=4,
            note_egg_seen=True,
            active_states={492},  # 周六 +110 金 + 餐车 Lv3+ +30 金 = 140 金
            store_items=[
                {"id": 31125, "num": 2, "price": 60},  # 奇妙体能秘籍+ (~0.579/g)
                {"id": 31016, "num": 2, "price": 50},  # 偶然饮料+ (~0.546/g)
                {"id": 31124, "num": 2, "price": 45},  # 奇妙体能秘籍 (~0.451/g)
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv_r21 = ev.evaluate_weekend_and_shop(st_r21_run5, strat)
        hl_r21 = adv_r21.get("headline", "")
        self.assertNotIn("奇妙体能秘籍", hl_r21)
        self.assertNotIn("偶然饮料", hl_r21)
        self.assertIn("湖边大休", hl_r21)

        # 超模 31206 盲盒三明治仍精准放行，不连带放行常规属性书
        st_r21_sw = dict(
            st_r21_run5,
            store_items=list(st_r21_run5["store_items"]) + [{"id": 31206, "num": 1, "price": 60}],
        )
        hl_sw = ev.evaluate_weekend_and_shop(st_r21_sw, strat).get("headline", "")
        self.assertIn("盲盒三明治", hl_sw)
        self.assertNotIn("奇妙体能秘籍", hl_sw)

        # 680 金真溢出仍允许泄洪买高优属性书
        st_r21_ovf = dict(st_r21_run5, gold=680)
        hl_ovf = ev.evaluate_weekend_and_shop(st_r21_ovf, strat).get("headline", "")
        self.assertIn("奇妙体能秘籍+", hl_ovf)

        # 2) 复现朋友第 3 局 R21（雨乃·训练流）：PPA+20%、#82 未买、周补助 30 金 ->
        #    480 金时（即使叠轻打工 +100 仍 <= c2=590）零购入全部 6 件常规货；552 金时最多消化打工溢出端 1 件，绝不再扫空 6 件，且护住 #82 底仓
        st_r21_run3 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=21,
            round=15,
            round_type=2,
            weekend_day=2,
            main_char_id=1020,
            teammate_char_ids=[1046, 1012, 1013, 1007],
            ps=121,
            max_ps=130,
            gold=480,
            temperature=-14,
            props={k: 950 for k in range(101, 107)},
            prop_max={k: 1800 for k in range(101, 107)},
            building_levels_by_mat={21: 5, 22: 5, 23: 5},
            store_ppa={1: 5, 2: 20, 3: 20},
            note_egg_seen=False,
            store_items=[
                {"id": 31015, "num": 2, "price": 30},  # 偶然饮料 (~0.413/g)
                {"id": 31019, "num": 2, "price": 60},  # 投射秘籍 (~0.410/g)
                {"id": 31076, "num": 2, "price": 60},  # 特调专属饮料 (~0.405/g)
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        hl_run3 = ev.evaluate_weekend_and_shop(st_r21_run3, strat).get("headline", "")
        self.assertNotIn("偶然饮料", hl_run3)
        self.assertNotIn("投射秘籍", hl_run3)
        self.assertNotIn("特调专属饮料", hl_run3)
        hl_run3_552 = ev.evaluate_weekend_and_shop(dict(st_r21_run3, gold=552), strat).get("headline", "")
        self.assertNotIn("偶然饮料", hl_run3_552)
        self.assertNotIn("投射秘籍", hl_run3_552)
        self.assertGreater(
            ev.calc_keep_gold_ev(120, st_r21_run3, strategy=strat),
            ev.calc_keep_gold_ev(120, dict(st_r21_run3, note_egg_seen=True), strategy=strat) + 5.0,
        )

        # 3) 全 4 流派消除 W3->W4 跨周断崖，且无野上扭蛋流消除 W2->W3->W4 V 型凹陷；预计算缓存与原路径比特一致
        for arch in ("training", "store", "minigame", "gacha"):
            st_arch = dict(strat, archetype=arch)
            st_w3 = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=21, round=15, round_type=2, weekend_day=2,
                temperature=-15, store_ppa={2: 20}, note_egg_seen=True,
                teammate_char_ids=[1046, 1012, 1013, 1030],
            )
            st_w4 = dict(st_w3, exp_round=28, round=19)
            s_w3 = (ev.calc_keep_gold_ev(350, st_w3, strategy=st_arch) - ev.calc_keep_gold_ev(200, st_w3, strategy=st_arch)) / 150.0
            s_w4 = (ev.calc_keep_gold_ev(350, st_w4, strategy=st_arch) - ev.calc_keep_gold_ev(200, st_w4, strategy=st_arch)) / 150.0
            self.assertLessEqual(abs(s_w4 - s_w3), 0.06, f"arch={arch} W3->W4 cliff: {s_w3:.3f} vs {s_w4:.3f}")
            pre = ev._build_keep_gold_precomp(st_w3, strategy=st_arch)
            for g_chk in (0, 90, 220, 358, 600):
                self.assertEqual(
                    ev.calc_keep_gold_ev(g_chk, st_w3, strategy=st_arch),
                    ev.calc_keep_gold_ev(g_chk, st_w3, strategy=st_arch, _precomp=pre),
                )

        # 4) 闪堂电炒股心愿 (396) 在 ch6 W3 下不低于常规雪灯祭留金线且保持离散凹性
        st_stock_w3 = dict(st_r21_run5, active_states={396})
        st_plain_w3 = dict(st_r21_run5, active_states=set())
        self.assertGreaterEqual(
            ev.calc_keep_gold_ev(358, st_stock_w3, strategy=strat),
            ev.calc_keep_gold_ev(358, st_plain_w3, strategy=strat) - 1e-6,
        )
        vals_st = [ev.calc_keep_gold_ev(g, st_stock_w3, strategy=strat) for g in range(0, 701)]
        for g in range(0, 699):
            self.assertLessEqual((vals_st[g + 2] - vals_st[g + 1]) - (vals_st[g + 1] - vals_st[g]), 1e-6)

        # 5) 小游戏流在 +140 金周补助 (492) 温泉前 R21：温和 50% 封顶折抵不砸穿核心仓，358 金不漏买 31125，680 金真溢出仍放行，且 W1~W5 跨周单调
        strat_mg = dict(strat, archetype="minigame")
        adv_mg_r21 = ev.evaluate_weekend_and_shop(st_r21_run5, strat_mg)
        self.assertEqual([b["id"] for b in (adv_mg_r21.get("recommended_shop_buys") or [])], [])
        adv_mg_ovf = ev.evaluate_weekend_and_shop(dict(st_r21_run5, gold=680), strat_mg)
        self.assertIn(31125, {int(b["id"]) for b in (adv_mg_ovf.get("recommended_shop_buys") or [])})
        for g_chk in (100, 260, 420, 600):
            s_w2 = ev.calc_keep_gold_ev(g_chk + 20, dict(st_r21_run5, exp_round=14, round=10), strategy=strat_mg) - ev.calc_keep_gold_ev(g_chk, dict(st_r21_run5, exp_round=14, round=10), strategy=strat_mg)
            s_w3 = ev.calc_keep_gold_ev(g_chk + 20, st_r21_run5, strategy=strat_mg) - ev.calc_keep_gold_ev(g_chk, st_r21_run5, strategy=strat_mg)
            s_w4 = ev.calc_keep_gold_ev(g_chk + 20, dict(st_r21_run5, exp_round=28, round=19), strategy=strat_mg) - ev.calc_keep_gold_ev(g_chk, dict(st_r21_run5, exp_round=28, round=19), strategy=strat_mg)
            s_w5 = ev.calc_keep_gold_ev(g_chk + 20, dict(st_r21_run5, exp_round=35, round=24), strategy=strat_mg) - ev.calc_keep_gold_ev(g_chk, dict(st_r21_run5, exp_round=35, round=24), strategy=strat_mg)
            self.assertLessEqual(s_w2, s_w3 + 1e-6)
            self.assertLessEqual(s_w3, s_w4 + 1e-6)
            self.assertLessEqual(s_w4, s_w5 + 1e-6)

    def test_ch5_and_ch7_zero_drift(self):
        """老剧本 ch5 与雪原普通模式 ch7 留金曲线及无 PPA 周日盲盒严格 0 漂移。"""
        strat = _base_strategy()
        # 1) ch5 W5 & W6 精确基线（无雪原 PPA / 雪灯祭污染）
        st_ch5_w5 = _make_blizzard_state(
            chapter_cfg_id=5, season_id=1, exp_round=34, round=24, round_type=2, weekend_day=1,
            temperature=-15, store_ppa={2: 50}, gasha_ppa={1: 95, 2: 95, 3: 85, 4: 85},
            witch_burst=True, active_states={9903300},
        )
        # W5 note_egg_done=True: 0..90 * 0.38 + 90..220 * 0.26 + 220..422 * 0.14 = 34.2 + 33.8 + 28.28 = 96.28
        self.assertAlmostEqual(ev.calc_keep_gold_ev(422, st_ch5_w5, strategy=strat), 96.28, places=2)
        st_ch5_w6 = dict(st_ch5_w5, exp_round=41, round=28)
        # W6: passive_w7=210 -> tier1=300*0.40=120, tier2=122*0.35=42.7 -> 162.70
        self.assertAlmostEqual(ev.calc_keep_gold_ev(422, st_ch5_w6, strategy=strat), 162.70, places=2)
        # ch5 忽略 gasha_ppa
        st_ch5_noppa = dict(st_ch5_w5, gasha_ppa={})
        self.assertEqual(
            ev.calc_sunday_blind_gasha_ev(160, st_ch5_w5, strategy=strat),
            ev.calc_sunday_blind_gasha_ev(160, st_ch5_noppa, strategy=strat),
        )

        # 2) ch7 W4/W5/W6：已见过 30052 时严格保持原值 96.28，未见过时正确护住 W6 120 金笔记彩蛋底仓（R36 暴风雪 +0 金）
        st_ch7_w5 = _make_blizzard_state(
            chapter_cfg_id=7, exp_round=34, round=24, round_type=2, weekend_day=1,
            temperature=-15, store_ppa={2: 20},
        )
        st_ch7_w5_seen = dict(st_ch7_w5, note_egg_seen=True)
        self.assertAlmostEqual(ev.calc_keep_gold_ev(422, st_ch7_w5_seen, strategy=strat), 96.28, places=2)
        self.assertGreater(ev.calc_keep_gold_ev(422, st_ch7_w5, strategy=strat), 96.28 + 30.0)
        st_ch7_w6 = dict(st_ch7_w5, exp_round=41, round=28, witch_burst=True, active_states={9903300})
        # ch7 W6: 0..260 * 0.34 + 260..422 * 0.24 = 88.4 + 38.88 = 127.28
        self.assertAlmostEqual(ev.calc_keep_gold_ev(422, st_ch7_w6, strategy=strat), 127.28, places=2)
        # ch7 gasha_ppa={} 与显式 0 比特一致
        st_ch7_g0 = dict(st_ch7_w5, gasha_ppa={})
        st_ch7_gz = dict(st_ch7_w5, gasha_ppa={1: 0, 2: 0, 3: 0, 4: 0})
        self.assertEqual(
            ev.calc_sunday_blind_gasha_ev(160, st_ch7_g0, strategy=strat),
            ev.calc_sunday_blind_gasha_ev(160, st_ch7_gz, strategy=strat),
        )

    def test_blizzard_gasha_30051_1947_pool_and_unknown_fallback(self):
        """雪原扭蛋三层治本：19:47 实机池排序与区间 + 未知 30xxx 蛋不乘 PPA 且标 is_unknown_cfg。"""
        strat = _base_strategy()

        # 1) 复现 2026-12-24 19:47 实机池：30051(球员位置 5折60金) + 30009(意识+30 5折30金) + 30011(弹跳+48 5折40金)
        st_1947 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=27,
            round=18,
            round_type=2,
            weekend_day=1,
            gold=240,
            ps=90,
            team_total_rank=32000,
            gasha_ppa={1: 95, 2: 95, 3: 85, 4: 85},
            weekend_selections={17: {"status": 2}},
            props={k: 700 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
            gashapon_list=[
                {"idx": 1, "cfg_id": 30051, "price": 60, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30009, "price": 30, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30011, "price": 40, "bought": 0, "mates": 0},
            ],
        )
        wk_1947 = ev.evaluate_weekend_and_shop(st_1947, strat)
        sg_1947 = wk_1947["scored_gashapon"]
        by_cid_1947 = {g["cfg_id"]: g for g in sg_1947}
        self.assertEqual([g["cfg_id"] for g in sg_1947], [30011, 30009, 30051])
        self.assertGreaterEqual(by_cid_1947[30011]["ev"], 90.0)
        self.assertLessEqual(by_cid_1947[30011]["ev"], 135.0)
        self.assertIn("+48(+45)", by_cid_1947[30011]["short_tag"])
        self.assertGreaterEqual(by_cid_1947[30009]["ev"], 55.0)
        self.assertGreater(by_cid_1947[30011]["ev"], by_cid_1947[30009]["ev"])
        self.assertIn("+30(+28)", by_cid_1947[30009]["short_tag"])
        self.assertLess(by_cid_1947[30051]["ev"], 20.0)
        for cid_k in (30051, 30009, 30011):
            self.assertFalse(by_cid_1947[cid_k]["is_unknown_cfg"])

        # 2) 未收录 30xxx（如 30060 / 30999）：严禁乘 PPA，标 is_unknown_cfg=True，绝不抢已知卡首位
        st_unk0 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=21, round=14, round_type=2, weekend_day=2, gold=200,
            gasha_ppa={1: 0, 2: 0, 3: 0, 4: 0},
            props={k: 700 for k in range(101, 107)},
            gashapon_list=[
                {"idx": 1, "cfg_id": 30060, "price": 100, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30999, "price": 80, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30009, "price": 60, "bought": 0, "mates": 0},
            ],
        )
        st_unk95 = dict(st_unk0, gasha_ppa={1: 95, 2: 95, 3: 85, 4: 85})
        for unk_id, unk_p in ((30060, 100), (30999, 80)):
            ev0, _, _ = ev.calc_gashapon_dynamic_ev(unk_id, unk_p, 0, st_unk0, strat)
            ev95, _, _ = ev.calc_gashapon_dynamic_ev(unk_id, unk_p, 0, st_unk95, strat)
            self.assertEqual(ev0, ev95)
        wk_unk95 = ev.evaluate_weekend_and_shop(st_unk95, strat)
        by_cid_u = {g["cfg_id"]: g for g in wk_unk95["scored_gashapon"]}
        self.assertTrue(by_cid_u[30060]["is_unknown_cfg"])
        self.assertTrue(by_cid_u[30999]["is_unknown_cfg"])
        self.assertFalse(by_cid_u[30009]["is_unknown_cfg"])
        self.assertEqual(wk_unk95["scored_gashapon"][0]["cfg_id"], 30009)

    def test_blizzard_gasha_learned_map_full_category_and_chain_ppa(self):
        """blizzard_gasha_learned_map / visual_override 全品类打通 + 雪原连抽老 ID 吃 PPA。"""
        strat = _base_strategy()
        st_learn = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=20, round=13, round_type=2, weekend_day=1,
            gold=200, ps=110, main_char_id=1001,
            gasha_ppa={1: 50, 2: 50, 3: 50, 4: 50},
            props={k: 700 for k in range(101, 107)},
            blizzard_gasha_learned_map={
                30060: {"base_cfg_id": 110, "visual_override": {"resolved_base_id": 110, "drain_all_ps": True, "stat": 103, "gain": 48, "short": "⚠️耗光体·防守+48"}},
                30999: {"base_cfg_id": 1119, "visual_override": {"resolved_base_id": 1119, "drain_all_ps": True, "stat": 0, "gain": 0, "foc_idx": 1, "foc_up": 2, "short": "⚠️耗光体·1号投射Lv+2"}},
                30998: {"base_cfg_id": 10151, "visual_override": {"resolved_base_id": 10151}},
                30055: {"base_cfg_id": 1126, "visual_override": {"resolved_base_id": 1126}},
            },
            gashapon_list=[
                {"idx": 1, "cfg_id": 30060, "price": 60, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30998, "price": 100, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30055, "price": 80, "bought": 0, "mates": 0},
            ],
        )
        st_learn_0ppa = dict(st_learn, gasha_ppa={1: 0, 2: 0, 3: 0, 4: 0})

        ev_110_hi, tag_110, ps_110 = ev.calc_gashapon_dynamic_ev(30060, 60, 0, st_learn, strat)
        ev_110_0, _, _ = ev.calc_gashapon_dynamic_ev(30060, 60, 0, st_learn_0ppa, strat)
        self.assertEqual(ps_110, -110)
        self.assertLess(ev_110_hi, 0.0)
        self.assertGreater(ev_110_hi, ev_110_0 + 15.0)
        self.assertIn("(+24)", tag_110)

        ev_1119_hi, _, ps_1119 = ev.calc_gashapon_dynamic_ev(30999, 60, 0, st_learn, strat)
        ev_1119_0, _, _ = ev.calc_gashapon_dynamic_ev(30999, 60, 0, st_learn_0ppa, strat)
        self.assertEqual(ps_1119, -110)
        self.assertEqual(ev_1119_hi, ev_1119_0)
        self.assertLess(ev_1119_hi, 0.0)

        self.assertEqual(ev.calc_gasha_instant_gold(30998, st_learn, strat), 300)
        wk_learn = ev.evaluate_weekend_and_shop(st_learn, strat)
        by_cid_l = {g["cfg_id"]: g for g in wk_learn["scored_gashapon"]}
        self.assertEqual(by_cid_l[30998]["instant_gold"], 300)
        self.assertFalse(by_cid_l[30998]["is_unknown_cfg"])
        self.assertFalse(by_cid_l[30055]["is_unknown_cfg"])

        ev_1126_hi, tag_1126, _ = ev.calc_gashapon_dynamic_ev(30055, 80, 0, st_learn, strat)
        ev_1126_0, _, _ = ev.calc_gashapon_dynamic_ev(30055, 80, 0, st_learn_0ppa, strat)
        self.assertGreater(ev_1126_hi, ev_1126_0 + 18.0)
        self.assertIn("+24(+12)", tag_1126)

        ev_chain_hi, tag_chain, _ = ev.calc_gashapon_dynamic_ev(11, 80, 0, st_learn, strat)
        ev_chain_0, _, _ = ev.calc_gashapon_dynamic_ev(11, 80, 0, st_learn_0ppa, strat)
        self.assertGreater(ev_chain_hi, ev_chain_0 + 18.0)
        self.assertIn("+48(+24)", tag_chain)

    def test_blizzard_gasha_ch5_zero_drift_with_ppa(self):
        """老剧本 ch5 严格 0 漂移（无论 state 里是否有 gasha_ppa）。"""
        strat = _base_strategy()
        st_ch5_hi = _make_blizzard_state(
            chapter_cfg_id=5, season_id=1, exp_round=20, round=13, round_type=2, weekend_day=1,
            gold=200, ps=110, main_char_id=1001,
            gasha_ppa={1: 95, 2: 95, 3: 85, 4: 85},
            props={k: 700 for k in range(101, 107)},
        )
        st_ch5_0 = dict(st_ch5_hi, gasha_ppa={})
        for legacy_cid, legacy_p in ((11, 80), (76, 120), (110, 60), (1126, 80), (10151, 100)):
            self.assertEqual(
                ev.calc_gashapon_dynamic_ev(legacy_cid, legacy_p, 1, st_ch5_hi, strat),
                ev.calc_gashapon_dynamic_ev(legacy_cid, legacy_p, 1, st_ch5_0, strat),
            )

    def test_wuying_blizzard_state502_shira_31223_and_deferred_gift(self):
        """致谢玩家伍樱：state=502、雪原白神特供 30001..30099、31223 零误差、刷店前必领与赠礼留置决策。"""
        import hud_badges as hb

        gacha_strat = dict(_base_strategy(), archetype="gacha")
        store_strat = dict(_base_strategy(), archetype="store")

        # 1) state_id=502 每周 +140 金，且 181 局实锤不同周六补助 ID 独立叠加（{502, 323} = 140 + 80 = 220）
        st_502_only = _make_blizzard_state(chapter_cfg_id=6, active_states={502})
        self.assertEqual(ev._get_passive_sat_allowance(st_502_only, strategy=_base_strategy()), 140.0)
        st_502 = _make_blizzard_state(chapter_cfg_id=6, active_states={502, 323})
        self.assertEqual(ev._get_passive_sat_allowance(st_502, strategy=_base_strategy()), 220.0)

        # 2) 雪原白神 1045 商店特供 30001..30099 双轨 + 神秘补给箱 31223 零误差验真 (base=30: sPPA=20% -> +18; sPPA=30%+eff66=12% -> +21)
        st_shira = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=44, round=30, round_type=1,
            main_char_id=1045, teammate_char_ids=[1021, 1029, 1037, 1036],
            store_ppa={2: 20}, props={k: 1400 for k in range(101, 107)}, prop_max={k: 2600 for k in range(101, 107)},
            store_items=[
                {"id": 30007, "num": 1, "price": 0},
                {"id": 31223, "num": 1, "price": 0},
            ],
        )
        self.assertEqual(ev.is_shirakami_special_store_item(30007, 0, st_shira), (True, True))
        self.assertEqual(ev.is_shirakami_special_store_item(30021, 30, st_shira), (True, False))
        self.assertTrue(hb._is_legacy_shira_item_id(30007, st_shira))
        self.assertTrue(ev.is_recommended_free_store_item({"id": 31223, "num": 1, "price": 0}, st_shira))
        r_31223 = ev.calc_shop_stat_item_ev(31223, st_shira, gacha_strat)
        self.assertEqual(r_31223["real_gain"], 18)
        st_31223_42 = dict(st_shira, store_ppa={2: 30}, store_extra_effect_pct=12)
        self.assertEqual(ev.calc_shop_stat_item_ev(31223, st_31223_42, gacha_strat)["real_gain"], 21)

        # 刷店前平日 (R44) 与周日均强提醒免费速领（去硬编码冗余动词，保留完整原名）
        tip_r44 = ev.format_weekday_shop_tip(st_shira, strategy=gacha_strat) or ""
        badge_r44 = ev.extract_weekday_shop_badge(st_shira, strategy=gacha_strat)
        self.assertIn("刷店前必领 0金", tip_r44)
        self.assertIn("0金·速领", badge_r44)
        self.assertIn("白神的训练手册", badge_r44)
        self.assertIn("神秘补给箱", badge_r44)

        # 赠礼留置布尔决策（UI 层静默与去 PPA 黑话已由 test_blizzard_hud_badges 覆盖，此处保留 ev_engine 侧决策口径）
        st_r18_gift = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=18, round=12, round_type=1,
            building_levels_by_mat={21: 4, 22: 3, 23: 4},
            store_items=[{"id": 31222, "num": 1, "price": 0}],
        )
        self.assertTrue(ev.is_blizzard_deferred_free_gift({"id": 31222, "num": 1, "price": 0}, st_r18_gift))
        self.assertNotIn("0金", ev.format_weekday_shop_tip(st_r18_gift, strategy=gacha_strat) or "")
        self.assertNotIn("0金", ev.extract_weekday_shop_badge(st_r18_gift, strategy=gacha_strat))

        # 三建筑商店 PPA 全满（ch6: 营舍Lv6 + 餐车Lv12 + 球场Lv9）立即解除留置并恢复提醒；属性标签保留「加成+20%」
        st_r18_max_diner = dict(st_r18_gift, building_levels_by_mat={21: 6, 22: 12, 23: 9})
        self.assertFalse(ev.is_blizzard_deferred_free_gift({"id": 31222, "num": 1, "price": 0}, st_r18_max_diner))
        self.assertIn("0金", ev.extract_weekday_shop_badge(st_r18_max_diner, strategy=gacha_strat))

        st_tag_check = dict(st_r18_gift, store_ppa={2: 20}, witch_burst=True)
        tag_31031 = ev.calc_shop_stat_item_ev(31031, st_tag_check, gacha_strat)["tag"]
        self.assertIn("加成+20%", tag_31031)

        st_sun_free = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=21, round=14, round_type=2, weekend_day=2,
            store_items=[{"id": 31056, "num": 1, "price": 0}],
        )
        wk_sun_free = ev.evaluate_weekend_and_shop(st_sun_free, gacha_strat)
        self.assertIn("刷店前领0金", wk_sun_free.get("hud_free_tip", ""))

        # 雪原商店流平日餐车 <9 级时，吃 PPA 属性货与白神 2★ 特供（同吃商店加成且占岚山补货槽）一并延后至刷店前/满级餐车再买
        st_defer = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=18, round=12, round_type=1, gold=500, ps=120,
            main_char_id=1045, teammate_char_ids=[1001, 1002, 1003, 1004],
            building_levels_by_mat={21: 3, 22: 3, 23: 3},
            store_ppa={2: 10},
            props={k: 1300 for k in range(101, 107)}, prop_max={k: 2400 for k in range(101, 107)},
            store_items=[{"id": 31031, "num": 1, "price": 60}],
        )
        self.assertIsNone(ev.eval_weekday_store_stat_buy_advice(st_defer, st_defer["store_items"], strategy=store_strat))
        st_defer_shira = dict(st_defer, store_items=[{"id": 30021, "num": 1, "price": 30}])
        self.assertIsNone(ev.eval_weekday_store_stat_buy_advice(st_defer_shira, st_defer_shira["store_items"], strategy=store_strat))
        # 三建筑商店 PPA 全满（ch6: 营舍Lv6 + 餐车Lv12 + 球场Lv9）解除平日延后
        st_diner9_shira = dict(st_defer_shira, building_levels_by_mat={21: 6, 22: 12, 23: 9})
        adv_shira_wd = ev.eval_weekday_store_stat_buy_advice(st_diner9_shira, st_diner9_shira["store_items"], strategy=store_strat)
        self.assertIsNotNone(adv_shira_wd)
        self.assertEqual(adv_shira_wd["best"]["cat"], "special")

    def test_wuying_blizzard_upgraded_eggs_and_regen_600007(self):
        """R33 增强彩蛋/紫蛋升阶解析与持续回体 600007 (+25/晚) 联动。"""
        gacha_strat = dict(_base_strategy(), archetype="gacha")
        wuying_talents = {
            1045: {104501: 7, 10451: 1, 10452: 1},
            1021: {102101: 7, 10212: 1},
            1029: {102901: 7, 10291: 1, 10292: 1},
            1037: {103701: 7, 10371: 1, 10372: 1},
            1036: {103601: 7, 10361: 1, 10362: 1},
        }
        st_r33 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=33, round=23, round_type=1, gold=500, ps=110,
            weekday_outing=True,
            main_char_id=1045, teammate_char_ids=[1021, 1029, 1037, 1036], char_talents=wuying_talents,
            gasha_ppa={1: 45, 2: 45, 3: 45, 4: 45},
            gashapon_list=[
                {"idx": 1, "cfg_id": 30080, "price": 65, "mates": 0, "trans_id_list": [30010, 30080]},
                {"idx": 2, "cfg_id": 30134, "price": 105, "mates": 1, "trans_id_list": [30066, 30134]},
                {"idx": 3, "cfg_id": 30133, "price": 105, "mates": 0, "trans_id_list": [30065, 30133]},
            ],
        )
        wk_r33 = ev.evaluate_weekend_and_shop(st_r33, gacha_strat)
        by_r33 = {g["cfg_id"]: g for g in wk_r33["scored_gashapon"]}
        self.assertEqual(by_r33[30080]["base_cfg_id"], 10)
        self.assertEqual(by_r33[30080]["upgrade_tier"], 1)
        self.assertEqual(by_r33[30133]["base_cfg_id"], 113)
        self.assertEqual(by_r33[30133]["upgrade_tier"], 1)
        self.assertEqual(by_r33[30134]["base_cfg_id"], 114)
        self.assertEqual(by_r33[30134]["upgrade_tier"], 1)
        self.assertFalse(by_r33[30134]["is_unknown_cfg"])
        self.assertGreater(by_r33[30134]["ev"], 200.0)

        st_r21_regen = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=21, round=14, round_type=2, weekend_day=2,
            ps=130, ps_max=130, gold=400,
            active_states={600007}, state_rounds={600007: 4},
        )
        st_r21_no_regen = dict(st_r21_regen, active_states=set(), state_rounds={})
        wk_reg = ev.evaluate_weekend_and_shop(st_r21_regen, gacha_strat)
        wk_noreg = ev.evaluate_weekend_and_shop(st_r21_no_regen, gacha_strat)
        self.assertGreater(wk_reg["act_ev_map"][(8, 20)]["total_ev"], wk_noreg["act_ev_map"][(8, 20)]["total_ev"] + 15.0)
        st_r22_wd = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            active_states={600007}, state_rounds={600007: 3},
        )
        sched_r22 = ev.get_upcoming_schedule_context(st_r22_wd, strategy=gacha_strat)
        self.assertGreaterEqual(sched_r22["weekday_next_turn_heal"], 25)
        self.assertIn("持续回体+25/晚", sched_r22["weekday_heal_note"])

    def test_wuying_blizzard_waka_state_eggs_keep_gold_and_camp_lamp(self):
        """雪原扭蛋流状态蛋升阶期望、W4>=W5 高斜率留钱、营舍高权与薪火之灯满熟 ×1.35。"""
        gacha_strat = dict(_base_strategy(), archetype="gacha")
        wuying_talents = {
            1045: {104501: 7, 10451: 1, 10452: 1},
            1021: {102101: 7, 10212: 1},
            1029: {102901: 7, 10291: 1, 10292: 1},
            1037: {103701: 7, 10371: 1, 10372: 1},
            1036: {103601: 7, 10361: 1, 10362: 1},
        }
        st_st_waka = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=14, round=10, round_type=2, weekend_day=2,
            gold=300, ps=70,
            main_char_id=1045, teammate_char_ids=[1021, 1029, 1037, 1036], char_talents=wuying_talents,
            gashapon_list=[
                {"idx": 1, "cfg_id": 30048, "price": 90, "mates": 0},
                {"idx": 2, "cfg_id": 30023, "price": 80, "mates": 0},
            ],
        )
        st_st_nowaka = dict(st_st_waka, teammate_char_ids=[1021, 1029, 1037, 1001])
        wk_sw = ev.evaluate_weekend_and_shop(st_st_waka, gacha_strat)
        wk_snw = ev.evaluate_weekend_and_shop(st_st_nowaka, gacha_strat)
        by_sw = {g["cfg_id"]: g for g in wk_sw["scored_gashapon"]}
        by_snw = {g["cfg_id"]: g for g in wk_snw["scored_gashapon"]}
        self.assertGreater(by_sw[30048]["instant_gold"], by_snw[30048]["instant_gold"])
        self.assertGreater(by_sw[30023]["ev"], by_snw[30023]["ev"] + 10.0)

        st_w5_no_fest = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=35, round=24, round_type=2, weekend_day=2,
            temperature=-25, active_states={502},
            main_char_id=1045, teammate_char_ids=[1021, 1029, 1037, 1036], char_talents=wuying_talents,
        )
        st_w4_same = dict(st_w5_no_fest, exp_round=28, round=19)
        slope_w5_front = ev.calc_keep_gold_ev(300, st_w5_no_fest, strategy=gacha_strat) - ev.calc_keep_gold_ev(200, st_w5_no_fest, strategy=gacha_strat)
        slope_w4_front = ev.calc_keep_gold_ev(300, st_w4_same, strategy=gacha_strat) - ev.calc_keep_gold_ev(200, st_w4_same, strategy=gacha_strat)
        self.assertGreaterEqual(slope_w5_front, 100.0)
        self.assertGreaterEqual(slope_w4_front, slope_w5_front)

        st_camp = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=25, round=17, round_type=1,
            building_levels_by_mat={21: 6, 22: 5, 23: 5},
        )
        cmd_camp_xd = _make_cmd(1, currency_tbl={21: 12}, npc_currency_tbl={21: 15}, has_xiaodeng=True)
        ev_camp_ga = ev.calc_blizzard_building_material_ev(cmd_camp_xd, st_camp, gacha_strat)["ev"]
        ev_camp_tr = ev.calc_blizzard_building_material_ev(cmd_camp_xd, st_camp, _base_strategy())["ev"]
        self.assertGreater(ev_camp_ga, ev_camp_tr + 15.0)
        lamp_ev_ga, _ = ev._eval_single_card_trammel_gain_ev(11010, 88, 12, 18, st_camp, gacha_strat["weights"], strategy=gacha_strat)
        lamp_ev_tr, _ = ev._eval_single_card_trammel_gain_ev(11010, 88, 12, 18, st_camp, _base_strategy()["weights"], strategy=_base_strategy())
        self.assertGreater(lamp_ev_ga, lamp_ev_tr * 1.30)

    def test_blizzard_weekday_potion_eff66_multibottle_and_buried_rescue(self):
        """2026-12-24 实机回归：eff66 回体同步加成(8/8 零误差)、多瓶联买(精力饮料×2)与被失败率埋底大训救场。"""
        import hud_badges as hb

        strat = _base_strategy()

        # 1) effect_type=66 (物超所值! +12%) 放大回体药，store_ppa (含雪灯祭 50%) 不影响回体；老剧本 ch5 严格 0 漂移
        st_e66 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=33, round=27, ps=34, gold=302,
            store_ppa={2: 50, 3: 50}, store_extra_effect_pct=12,
        )
        self.assertEqual(ev.get_store_potion_effective_ps(ev.BLIZZARD_STORE_ITEM_CATALOG[31000], st_e66), (22, 22))
        self.assertEqual(ev.get_store_potion_effective_ps(ev.BLIZZARD_STORE_ITEM_CATALOG[31053], st_e66), (67, 67))
        self.assertEqual(ev.get_store_potion_effective_ps(ev.BLIZZARD_STORE_ITEM_CATALOG[31073], st_e66), (89, 89))
        self.assertEqual(ev.get_store_potion_effective_ps(ev.BLIZZARD_STORE_ITEM_CATALOG[31059], st_e66), (16, 33))
        st_e0 = dict(st_e66, store_extra_effect_pct=0)
        self.assertEqual(ev.get_store_potion_effective_ps(ev.BLIZZARD_STORE_ITEM_CATALOG[31000], st_e0), (20, 20))
        self.assertEqual(ev.get_store_potion_effective_ps(ev.BLIZZARD_STORE_ITEM_CATALOG[31073], st_e0), (80, 80))
        st_ch5 = _make_blizzard_state(chapter_cfg_id=5, season_id=1, store_extra_effect_pct=25)
        self.assertEqual(ev.get_store_potion_effective_ps(ev.STORE_ITEM_CATALOG[1001], st_ch5), (20, 20))

        # 2) 复现 R33 实机截图（ps=34, gold=302, 货架 31000 精力饮料×2, 休息85.9 vs 埋底 3号防守 raw_zf=116.6/fail=64%/ps=-31）：
        #    无概率升阶阵容下，无论 eff66=0 (单瓶 34+20=54<55 必须连买2瓶) 还是 eff66=12 (2瓶净赚比1瓶多+16 EV)，三端及胶囊统一推「精力饮料×2(60金)」；
        #    带 1011 羽田概率升阶时，EV 决策照样救训但当前步先推 1 瓶避免升级后溢出/多花钱。
        no_upg_mates = [1007, 1013, 1020, 1030]
        sc_r33 = [
            {"idx": 0, "name": "💤休息", "score": 85.9, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 6, "name": "6号·意识", "score": 75.5, "raw_zero_fail_score": 75.5, "cmd": {"fail_rate": 0, "ps": 4}},
            {"idx": 5, "name": "5号·运控", "score": -121.2, "raw_zero_fail_score": 98.1, "sat_risk_ev": 15.6, "cmd": {"fail_rate": 59, "ps": -31}},
            {"idx": 3, "name": "3号·防守", "score": -149.4, "raw_zero_fail_score": 116.6, "sat_risk_ev": 15.6, "cmd": {"fail_rate": 64, "ps": -31}},
        ]
        for e66_val, exp_ps_tag in ((0, "+40体"), (12, "+44体")):
            st_r33 = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=33, round=27, round_type=1, ps=34, gold=302,
                temperature=-15, store_extra_effect_pct=e66_val,
                teammate_char_ids=no_upg_mates,
                store_items=[{"id": 31000, "num": 2, "price": 30}],
            )
            badge = ev.extract_weekday_shop_badge(st_r33, scored_cmds=sc_r33, strategy=strat)
            tip = ev.format_weekday_shop_tip(st_r33, scored_cmds=sc_r33, strategy=strat)
            hud_s = " ".join(ev.format_weekday_hud_tips(st_r33, scored_cmds=sc_r33, include_shop=True, strategy=strat))
            self.assertIn("买药 精力饮料×2(60金)", badge, f"e66={e66_val} badge={badge}")
            self.assertIn(f"精力饮料×2({exp_ps_tag}/60金)", tip)
            self.assertIn("精力饮料×2 (60金)", hud_s)
            specs, _ = hb.build_badges_for_mode(
                "ycjm02", st_r33, last_turn_scored=sc_r33, strategy=strat,
                extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
                format_weekday_shop_tip_fn=ev.format_weekday_shop_tip,
            )
            shop_caps = [sp for sp in specs if sp.get("style") == "shop"]
            self.assertEqual(len(shop_caps), 1)
            self.assertEqual(shop_caps[0]["left"], "买药")
            self.assertIn("精力饮料×2(60金)", shop_caps[0]["right"])

        st_r33_haneda = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=33, round=27, round_type=1, ps=34, gold=302,
            temperature=-15, store_extra_effect_pct=0,
            teammate_char_ids=[1011, 1013, 1020, 1030],
            store_items=[{"id": 31000, "num": 2, "price": 30}],
        )
        badge_h = ev.extract_weekday_shop_badge(st_r33_haneda, scored_cmds=sc_r33, strategy=strat)
        tip_h = ev.format_weekday_shop_tip(st_r33_haneda, scored_cmds=sc_r33, strategy=strat)
        self.assertIn("买药 精力饮料(30金)", badge_h)
        self.assertNotIn("×2", badge_h)
        self.assertIn("先买1防升阶溢出", tip_h)

        # 3) 复现 R24 实机漏推（ps=47>45, gold=232 含120金底仓, 前2名为0%失败休息+意识，第4名埋着 353.6 EV 58%失败大训）：
        #    不再因 max_top_fail==0 跳过救场，果断推荐连买2瓶精力饮料(60金)且守住120金底仓
        st_r24 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=24, round=21, round_type=1, ps=47, gold=232,
            temperature=-12, note_egg_bought=False, note_egg_seen=False,
            teammate_char_ids=no_upg_mates,
            store_items=[{"id": 31000, "num": 2, "price": 30}],
        )
        sc_r24 = [
            {"idx": 0, "name": "💤休息", "score": 159.6, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 6, "name": "6号·意识", "score": 133.4, "raw_zero_fail_score": 133.4, "cmd": {"fail_rate": 0, "ps": 6}},
            {"idx": 4, "name": "4号·体能", "score": 69.7, "raw_zero_fail_score": 288.8, "cmd": {"fail_rate": 43, "ps": -39}},
            {"idx": 2, "name": "2号·弹跳", "score": -15.1, "raw_zero_fail_score": 353.6, "cmd": {"fail_rate": 58, "ps": -39}},
        ]
        badge_r24 = ev.extract_weekday_shop_badge(st_r24, scored_cmds=sc_r24, strategy=strat)
        self.assertIn("买药 精力饮料×2(60金)", badge_r24)
        self.assertNotIn("留120金", badge_r24)

        # 4) 复现 R44 首选是 0%失败意识(76.9 EV)、第5名埋着 99.3 EV / 26%失败大训：同样救场；若无更优埋底大训则保持静默零误报
        st_r44 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=44, round=34, round_type=1, ps=48, gold=92,
            store_extra_effect_pct=12, store_items=[{"id": 31000, "num": 2, "price": 30}],
        )
        sc_r44 = [
            {"idx": 6, "name": "6号·意识", "score": 76.9, "raw_zero_fail_score": 76.9, "cmd": {"fail_rate": 0, "ps": 4}},
            {"idx": 4, "name": "4号·体能", "score": 60.8, "raw_zero_fail_score": 71.1, "cmd": {"fail_rate": 6, "ps": -25}},
            {"idx": 3, "name": "3号·防守", "score": 37.6, "raw_zero_fail_score": 99.3, "cmd": {"fail_rate": 26, "ps": -27}},
            {"idx": 0, "name": "💤休息", "score": 35.0, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
        ]
        self.assertIn("精力饮料", ev.extract_weekday_shop_badge(st_r44, scored_cmds=sc_r44, strategy=strat))

        sc_r44_safe_top = [
            {"idx": 6, "name": "6号·意识", "score": 197.0, "raw_zero_fail_score": 197.0, "cmd": {"fail_rate": 0, "ps": 4}},
            {"idx": 3, "name": "3号·防守", "score": 40.0, "raw_zero_fail_score": 100.0, "cmd": {"fail_rate": 26, "ps": -27}},
        ]
        self.assertEqual(ev.extract_weekday_shop_badge(st_r44, scored_cmds=sc_r44_safe_top, strategy=strat), "")

        # 5) 雪原寒潮高耗体训(-35体)：ps=36 买单瓶+20达56(训后21>=15，实机已证0%失败) 正常救场
        st_cold = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=25, round=21, round_type=1, ps=36, gold=47,
            note_egg_bought=True, store_items=[{"id": 31000, "num": 2, "price": 30}],
        )
        sc_cold = [
            {"idx": 0, "name": "💤休息", "score": 157.5, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 2, "name": "2号·弹跳", "score": -185.5, "raw_zero_fail_score": 171.3, "cmd": {"fail_rate": 70, "ps": -35}},
        ]
        self.assertIn("买药 精力饮料(30金)", ev.extract_weekday_shop_badge(st_cold, scored_cmds=sc_cold, strategy=strat))

        # 6) 不同款双瓶稳药组合（+20 与 +45 各 1 瓶）在 ps=15 时合力救出大训（保留原名、用 '/' 分隔禁 '+' 粘连）
        st_pair = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=33, round=27, round_type=1, ps=15, gold=200,
            teammate_char_ids=no_upg_mates,
            store_items=[
                {"id": 31000, "num": 1, "price": 30},  # +20
                {"id": 31001, "num": 1, "price": 50},  # +45 -> 合计 +65 -> ps=80
            ],
        )
        sc_pair = [
            {"idx": 0, "name": "💤休息", "score": 95.0, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 3, "name": "3号·防守", "score": -200.0, "raw_zero_fail_score": 180.0, "cmd": {"fail_rate": 85, "ps": -31}},
        ]
        badge_pair = ev.extract_weekday_shop_badge(st_pair, scored_cmds=sc_pair, strategy=strat)
        self.assertIn("精力饮料 / 精力饮料+(80金)", badge_pair)

        # 带 1011 羽田概率升阶时：同局面先推单瓶高回体的「精力饮料+(50金)」，升阶变+70即可一步达85体省30金
        st_pair_h = dict(st_pair, teammate_char_ids=[1011, 1013, 1020, 1030])
        badge_pair_h = ev.extract_weekday_shop_badge(st_pair_h, scored_cmds=sc_pair, strategy=strat)
        self.assertIn("买药 精力饮料+(50金)", badge_pair_h)
        self.assertNotIn("/", badge_pair_h)

    def test_weekday_zero_fail_rest_flip_and_gamble_option_ev_with_hud_sync(self):
        """
        2026-12-25 W5 周五 R33 实机回归：
        1) ps=53 / gold=332 / 0% 失败但周六低体风险把 2号弹跳(110.3) 压到 💤休息(121.9) 之下，货架有 怪味饮料+(40金, 50% +60/0体)：
           50% 赌赢爽训+免周六险、50% 输退回休息，期权净期望 > +40 EV，必须触发「低体赌怪味饮料+(40金)」且 HUD 主界面/训练界面不再盲推「★休息回体」；
        2) 赌输卖空 (num=0) 后立即丝滑回退为「★ 休息回体」与「保周六加训：建议退回点休息」；
        3) 换成稳药 精力饮料+(50金) 同样触发 0% 失败翻盘离休，且 HUD 显示「先买药救训」；
        4) 赢面不足的弱训赌药严格静默，不乱推高方差赌药；
        5) 非休息首选为 6号·意识 时若喝药能高净赚切换至破被动高耗体大训正常提醒；同训带周六险可等明早买药时保持静默零刷屏。
        """
        import hud_badges as hb

        strat = _base_strategy()
        st_r33 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=33,
            round=27,
            round_type=1,
            ps=53,
            ps_max=130,
            gold=332,
            temperature=-20,
            main_char_id=1013,
            teammate_char_ids=[1046, 1020, 1007, 1030],
            store_items=[
                {"id": 31060, "num": 1, "price": 40},  # 怪味饮料+ (50% +60/0)
                {"id": 31049, "num": 1, "price": 70},  # 神之庇佑
            ],
        )
        sc_r33 = [
            {
                "idx": 0,
                "name": "💤休息",
                "score": 121.9,
                "raw_zero_fail_score": 0.0,
                "sat_risk_ev": 0.0,
                "reasons": "⚡精力+70~80(53➔128)",
                "cmd": {"fail_rate": 0, "ps": 75},
            },
            {
                "idx": 2,
                "name": "2号·弹跳",
                "score": 110.3,
                "raw_zero_fail_score": 110.3,
                "sat_risk_ev": 42.0,
                "reasons": "+66 | 🌈彩×1 | 周六加训低体风险-42",
                "cmd": {"fail_rate": 0, "ps": -23},
            },
            {
                "idx": 3,
                "name": "3号·防守",
                "score": 107.3,
                "raw_zero_fail_score": 107.3,
                "sat_risk_ev": 42.0,
                "reasons": "+68 | 🌈彩×1 | 周六加训低体风险-42",
                "cmd": {"fail_rate": 0, "ps": -23},
            },
        ]

        # 1) 50% 赌药翻盘离休 + HUD 双屏联动消歧
        pot_adv = ev.eval_weekday_stamina_potion_advice(
            st_r33, st_r33["store_items"], scored_cmds=sc_r33, strategy=strat
        )
        self.assertIsNotNone(pot_adv)
        self.assertEqual(pot_adv["pot"]["id"], 31060)
        self.assertTrue(pot_adv["pot"]["is_gamble"])
        self.assertTrue(pot_adv.get("flips_rest"))

        badge_g = ev.extract_weekday_shop_badge(st_r33, scored_cmds=sc_r33, strategy=strat)
        tip_g = ev.format_weekday_shop_tip(st_r33, scored_cmds=sc_r33, strategy=strat)
        self.assertIn("赌 怪味饮料+(40金)", badge_g)
        self.assertIn("先赌", tip_g)
        self.assertIn("未中再休息", tip_g)

        specs_01, trough_01 = hb.build_badges_for_mode(
            "ycjm01", st_r33, last_turn_scored=sc_r33, strategy=strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=ev.format_weekday_shop_tip,
        )
        # 严格「先赌药救训 → 再行动」门控：ycjm01 只亮商店买药胶囊、压掉休息/训练 B 气泡，救训说明移入顶栏
        self.assertFalse(any(sp.get("style") in ("best", "warn", "second") for sp in specs_01), f"先买药救训应压掉 B 气泡: {specs_01}")
        self.assertIn("先赌药救训·未中再休", trough_01)
        shop_sp = next(sp for sp in specs_01 if sp.get("style") == "shop")
        self.assertEqual(shop_sp["left"], "买药")
        self.assertIn("赌 怪味饮料+(40金)", shop_sp["right"])

        specs_02, trough_02 = hb.build_badges_for_mode(
            "ycjm02", st_r33, last_turn_scored=sc_r33, strategy=strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=ev.format_weekday_shop_tip,
        )
        self.assertTrue(any("先赌药救训" in str(sp.get("right", "")) for sp in specs_02))
        self.assertIn("可先赌药救训（怪味饮料+(40金)），未中再休息", trough_02)

        # 2) 赌输卖空 (num=0) 后立即回退为常规休息推荐
        st_r33_sold = dict(st_r33, gold=292, store_items=[{"id": 31060, "num": 0, "price": 40}])
        self.assertIsNone(
            ev.eval_weekday_stamina_potion_advice(st_r33_sold, [], scored_cmds=sc_r33, strategy=strat)
        )
        specs_01_sold, _ = hb.build_badges_for_mode(
            "ycjm01", st_r33_sold, last_turn_scored=sc_r33, strategy=strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
        )
        self.assertTrue(any(sp.get("style") == "best" and sp.get("right") == "休息回体" for sp in specs_01_sold))
        _, trough_02_sold = hb.build_badges_for_mode(
            "ycjm02", st_r33_sold, last_turn_scored=sc_r33, strategy=strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
        )
        self.assertIn("保周六加训：建议退回点休息", trough_02_sold)

        # 3) 稳药 0% 失败翻盘离休
        st_r33_stable = dict(st_r33, store_items=[{"id": 31001, "num": 1, "price": 50}])
        badge_s = ev.extract_weekday_shop_badge(st_r33_stable, scored_cmds=sc_r33, strategy=strat)
        self.assertIn("买药 精力饮料+(50金)", badge_s)
        _, trough_02_s = hb.build_badges_for_mode(
            "ycjm02", st_r33_stable, last_turn_scored=sc_r33, strategy=strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
        )
        self.assertIn("可先买药救训（精力饮料+(50金)），不买再休息", trough_02_s)

        # 4) 赢面不足的弱训赌药严格静默
        sc_weak = [
            sc_r33[0],
            {
                "idx": 2,
                "name": "2号·弹跳",
                "score": 15.0,
                "raw_zero_fail_score": 15.0,
                "sat_risk_ev": 0.0,
                "reasons": "+20",
                "cmd": {"fail_rate": 0, "ps": -23},
            },
        ]
        self.assertIsNone(
            ev.eval_weekday_stamina_potion_advice(st_r33, st_r33["store_items"], scored_cmds=sc_weak, strategy=strat)
        )

        # 5) 同训带周六险但首选已是 0% 失败大训（可等周六早买药解险），严守静默零刷屏
        st_r33_wait = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=33, round=27, round_type=1, ps=65, gold=392,
            note_egg_bought=True, store_items=[{"id": 31053, "num": 1, "price": 100}],
        )
        sc_wait = [
            {
                "idx": 2, "name": "2号·弹跳", "score": 137.5, "raw_zero_fail_score": 137.5,
                "sat_risk_ev": 56.0, "reasons": "+96 | 周六加训低体风险-56", "cmd": {"fail_rate": 0, "ps": -31},
            },
            {
                "idx": 5, "name": "5号·运控", "score": 105.2, "raw_zero_fail_score": 105.2,
                "sat_risk_ev": 56.0, "reasons": "+50 | 周六加训低体风险-56", "cmd": {"fail_rate": 0, "ps": -32},
            },
            {
                "idx": 0, "name": "💤休息", "score": 66.0, "raw_zero_fail_score": 0.0,
                "sat_risk_ev": 0.0, "reasons": "⚡精力+70~80", "cmd": {"fail_rate": 0, "ps": 75},
            },
        ]
        self.assertIsNone(
            ev.eval_weekday_stamina_potion_advice(
                st_r33_wait, st_r33_wait["store_items"], scored_cmds=sc_wait, strategy=strat
            )
        )

    def test_weekday_zero_fail_shield_unified_ev_and_hud_disambiguation(self):
        """
        神之庇佑统一 EV 账本 + 与回体药互斥择优 + HUD 主屏/训练屏救训消歧回归：
        1) 截图复现 A（付完 70 金打不过休息 EV 56）：不再按旧 >=35 粗门槛误推「神之庇佑」，主界面干净留「★ EV 56 | 休息回体」；
        2) 截图复现 B（神之庇佑解封超级大彩圈净赚远超休息）：主界面休息摘星降级为「先买庇佑救训·不买再休」且训练入口标「庇佑→EV」，
           训练界面顶栏与跌出前排的高危目标按钮同步高亮「庇佑→EV / 先买庇佑」；
        3) 多日护盾跨回合红利：周中 0 体地板白嫖 > 普通周五 0 红利；带望月低体续训被动折损严格压低多日红利；
           周五带百目鬼覆盖周六加训退回 sat_risk_ev；
        4) 多档神之庇佑 (70金/100金) 同架仅选最优单档，严禁同时推两张；
        5) 与回体药同台互斥择优：稳药更赚只推稳药、残体大彩圈庇佑压倒稳药/赌药时只推庇佑；
        6) 120 金底仓保护收敛。
        """
        import hud_badges as hb

        strat = _base_strategy()

        # 1) 截图复现 A：普通周五（无百目鬼，后续覆盖 0 训），休息 EV 56，高危训 0% 失败仅 EV 95 (+39)，
        #    扣除 70 金真实留金机会成本后净亏 -> 必须静默不推神之庇佑，避免与「★ EV 56 | 休息回体」左右互搏
        st_fri_lose = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=26,
            round=19,
            round_type=1,
            ps=40,
            ps_max=130,
            gold=240,
            main_char_id=1007,
            teammate_char_ids=[1046, 1020, 1030, 1029],
            store_items=[{"id": 31049, "num": 1, "price": 70}],
        )
        sc_lose = [
            {"idx": 0, "name": "💤休息", "score": 56.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 6, "name": "6号·意识", "score": 44.0, "raw_zero_fail_score": 44.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 4}},
            {"idx": 2, "name": "2号·弹跳", "score": 10.0, "raw_zero_fail_score": 95.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 42, "ps": -26}},
        ]
        self.assertIsNone(
            ev.eval_weekday_zero_fail_advice(st_fri_lose, st_fri_lose["store_items"], scored_cmds=sc_lose, strategy=strat)
        )
        self.assertEqual(ev.extract_weekday_shop_badge(st_fri_lose, scored_cmds=sc_lose, strategy=strat), "")
        specs_lose, _ = hb.build_badges_for_mode(
            "ycjm01", st_fri_lose, last_turn_scored=sc_lose, strategy=strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=ev.format_weekday_shop_tip,
        )
        self.assertTrue(any(sp.get("style") == "best" and sp.get("right") == "休息回体" for sp in specs_lose))
        self.assertFalse(any("神之庇佑" in str(sp.get("right", "")) for sp in specs_lose))

        # 2) 截图复现 B：同局高危 2 号大彩圈 0% 失败 EV 195（原 penalized score -25 跌出前排），扣 70 金仍净赚极大
        sc_win = [
            {"idx": 0, "name": "💤休息", "score": 56.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 6, "name": "6号·意识", "score": 44.0, "raw_zero_fail_score": 44.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 4}},
            {"idx": 5, "name": "5号·运控", "score": 22.0, "raw_zero_fail_score": 60.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 20, "ps": -22}},
            {"idx": 4, "name": "4号·体能", "score": 5.0, "raw_zero_fail_score": 55.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 25, "ps": -24}},
            {"idx": 2, "name": "2号·弹跳", "score": -25.0, "raw_zero_fail_score": 195.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 55, "ps": -28}},
        ]
        zf_win = ev.eval_weekday_zero_fail_advice(st_fri_lose, st_fri_lose["store_items"], scored_cmds=sc_win, strategy=strat)
        self.assertIsNotNone(zf_win)
        self.assertEqual(zf_win["id"], 31049)
        self.assertEqual(zf_win["target_idx"], 2)
        self.assertTrue(zf_win["flips_rest"])
        self.assertEqual(zf_win["future_shield_ev"], 0.0)
        self.assertGreater(zf_win["net_ev"], 50.0)

        badge_win = ev.extract_weekday_shop_badge(st_fri_lose, scored_cmds=sc_win, strategy=strat)
        self.assertIn("神之庇佑", badge_win)
        specs_01_w, trough_01_w = hb.build_badges_for_mode(
            "ycjm01", st_fri_lose, last_turn_scored=sc_win, strategy=strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=ev.format_weekday_shop_tip,
        )
        # 严格「先买庇佑救训 → 再训/休」门控：ycjm01 只亮商店庇佑胶囊、压掉休息/训练 B 气泡，顶栏完整保留救训与 EV 引导
        self.assertFalse(any(sp.get("style") in ("best", "warn", "second") for sp in specs_01_w), f"先买庇佑救训应压掉 B 气泡: {specs_01_w}")
        self.assertTrue(any(sp.get("style") == "shop" and "神之庇佑" in str(sp.get("right", "")) for sp in specs_01_w))
        self.assertIn("先买庇佑救训·不买再休", trough_01_w)
        self.assertIn("庇佑→EV 195", trough_01_w)

        specs_02_w, trough_02_w = hb.build_badges_for_mode(
            "ycjm02", st_fri_lose, last_turn_scored=sc_win, strategy=strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=ev.format_weekday_shop_tip,
        )
        self.assertIn("可先买庇佑救训（神之庇佑），不买再休息 (EV 56)", trough_02_w)
        # 2 号大彩圈虽跌至第 4 名，但训练页仍为其补挂橙色「庇佑→EV 195 | ... 先买庇佑」
        self.assertTrue(
            any("庇佑→EV 195" in str(sp.get("left", "")) and "先买庇佑" in str(sp.get("right", "")) for sp in specs_02_w)
        )

        # 3) 多日护盾跨回合红利：周二 0 体地板白嫖 > 0，望月低体折损压低红利，周五带百目鬼退回 sat_risk_ev
        st_tue_no_mo = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=16, round=12, round_type=1, ps=20, ps_max=130, gold=300,
            main_char_id=1007, teammate_char_ids=[1046, 1020, 1030, 1029],
            store_items=[{"id": 31049, "num": 1, "price": 70}],
        )
        st_tue_with_mo = dict(st_tue_no_mo, teammate_char_ids=[1046, 1012, 1020, 1030])
        sc_tue = [
            {"idx": 0, "name": "💤休息", "score": 110.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 2, "name": "2号·弹跳", "score": -60.0, "raw_zero_fail_score": 210.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 68, "ps": -26}},
        ]
        zf_no_mo = ev.eval_weekday_zero_fail_advice(st_tue_no_mo, st_tue_no_mo["store_items"], scored_cmds=sc_tue, strategy=strat)
        zf_with_mo = ev.eval_weekday_zero_fail_advice(st_tue_with_mo, st_tue_with_mo["store_items"], scored_cmds=sc_tue, strategy=strat)
        self.assertIsNotNone(zf_no_mo)
        self.assertIsNotNone(zf_with_mo)
        self.assertGreater(zf_no_mo["future_shield_ev"], 35.0)
        self.assertLess(zf_with_mo["future_shield_ev"], zf_no_mo["future_shield_ev"] - 10.0)

        st_fri_dm = dict(st_fri_lose, main_char_id=1013, teammate_char_ids=[1046, 1020, 1030, 1007])
        sc_fri_dm = [
            {"idx": 0, "name": "💤休息", "score": 95.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 2, "name": "2号·弹跳", "score": -30.0, "raw_zero_fail_score": 140.0, "sat_risk_ev": 42.0, "cmd": {"fail_rate": 45, "ps": -26}},
        ]
        zf_dm = ev.eval_weekday_zero_fail_advice(st_fri_dm, st_fri_dm["store_items"], scored_cmds=sc_fri_dm, strategy=strat)
        self.assertIsNotNone(zf_dm)
        self.assertAlmostEqual(zf_dm["future_shield_ev"], 42.0, places=1)

        # 4) 周四同时在架 2 天 (70金) 与 3 天 (100金)：后续均仅覆盖周五 1 训，仅推更便宜的 70 金单档，绝不双推
        st_thu_both = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=18, round=14, round_type=1, ps=20, ps_max=130, gold=350,
            main_char_id=1007, teammate_char_ids=[1046, 1020, 1030, 1029],
            store_items=[
                {"id": 31049, "num": 1, "price": 70},
                {"id": 31050, "num": 1, "price": 100},
            ],
        )
        wd_items_both = ev.extract_weekday_shop_items(st_thu_both, scored_cmds=sc_tue, strategy=strat)
        zf_entries = [x for x in wd_items_both if x.get("subcat") == "zero_fail"]
        self.assertEqual(len(zf_entries), 1)
        self.assertEqual(zf_entries[0]["id"], 31049)

        # 5) 药水与神之庇佑同台互斥择优：
        # 5a) ps=40 且货架有便宜稳药 31001 (+40体/50金) + 31049 (70金) -> 稳药既救训又补体，只推稳药、压掉神之庇佑
        st_both_pot = dict(
            st_fri_lose,
            ps=40,
            gold=320,
            store_items=[
                {"id": 31001, "num": 1, "price": 50},
                {"id": 31049, "num": 1, "price": 70},
            ],
        )
        pot_pick, zf_pick = ev.resolve_weekday_rescue_advice(
            st_both_pot, st_both_pot["store_items"], scored_cmds=sc_win, strategy=strat
        )
        self.assertIsNotNone(pot_pick)
        self.assertIsNone(zf_pick)
        badge_pot_wins = ev.extract_weekday_shop_badge(st_both_pot, scored_cmds=sc_win, strategy=strat)
        self.assertIn("精力饮料+", badge_pot_wins)
        self.assertNotIn("神之庇佑", badge_pot_wins)

        # 5b) ps=15 且货架仅有 50% 赌药 31060 (+60/0体, 40金) + 31049 (70金) 面对超大彩圈 -> 100% 确定庇佑压倒赌药，只推神之庇佑
        st_shield_beats_gamble = dict(
            st_tue_no_mo,
            ps=15,
            gold=320,
            store_items=[
                {"id": 31060, "num": 1, "price": 40},
                {"id": 31049, "num": 1, "price": 70},
            ],
        )
        sc_mega = [
            {"idx": 0, "name": "💤休息", "score": 115.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 2, "name": "2号·弹跳", "score": -120.0, "raw_zero_fail_score": 310.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 78, "ps": -26}},
        ]
        pot_pick_b, zf_pick_b = ev.resolve_weekday_rescue_advice(
            st_shield_beats_gamble, st_shield_beats_gamble["store_items"], scored_cmds=sc_mega, strategy=strat
        )
        self.assertIsNone(pot_pick_b)
        self.assertIsNotNone(zf_pick_b)
        badge_zf_wins = ev.extract_weekday_shop_badge(st_shield_beats_gamble, scored_cmds=sc_mega, strategy=strat)
        self.assertIn("神之庇佑", badge_zf_wins)
        self.assertNotIn("怪味饮料+", badge_zf_wins)

        # 6) 120 金底仓保护收敛
        st_tight = dict(st_fri_lose, gold=140, note_egg_bought=False)
        self.assertIsNone(
            ev.eval_weekday_zero_fail_advice(st_tight, st_tight["store_items"], scored_cmds=sc_lose, strategy=strat)
        )
        zf_tight_win = ev.eval_weekday_zero_fail_advice(st_tight, st_tight["store_items"], scored_cmds=sc_win, strategy=strat)
        if zf_tight_win is not None:
            self.assertTrue(zf_tight_win["breaks_reserve"])
            self.assertIn("留120金", ev.extract_weekday_shop_badge(st_tight, scored_cmds=sc_win, strategy=strat))


class TestBlizzardW5StaminaAndSnowLanternKeepGoldCalibration(unittest.TestCase):
    """2026-12-25 雪原 W5 体力势、W3/W5 薪火之灯同构降档、ch6 雪灯祭 W5 留金与离线通用效果透传专项回归。"""

    def test_blizzard_w5_stamina_potential_curve_lamp_downgrade_and_concavity(self):
        """校验雪原 W5 五段次温泉曲线、雪灯不可达温和四段、W3/W5 灯事件降档、整数网格严格凹及 ch5 零漂移。"""
        base = _base_strategy()
        fired_all = {"6101002", "6101004", "6101006"}

        # 1) ch6 雪灯祭可达 (T=-15°C) 与 ch7 普通 (R35) 无待弹灯事件 -> 五段次温泉曲线 (1.90/1.75/1.55/1.25/0.40)
        st_ch6_fest = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=35, round=24, round_type=2, weekend_day=2,
            ps=62, ps_max=130, temperature=-15, lamp_trammel=100, lamp_fired_events=fired_all,
        )
        st_ch7_w5 = _make_blizzard_state(
            chapter_cfg_id=7, exp_round=35, round=24, round_type=2, weekend_day=2,
            ps=62, ps_max=130, temperature=-25, lamp_trammel=100, lamp_fired_events=fired_all,
        )
        for st_hi in (st_ch6_fest, st_ch7_w5):
            self.assertAlmostEqual(ev.calc_stamina_potential_delta(62, 130, st_hi, is_weekend=True), 94.1, places=2)
            self.assertAlmostEqual(ev.calc_stamina_potential_delta(80, 130, st_hi, is_weekend=True), 63.6, places=2)
            # 周五 R33 与周末 R34/R35 严格同构零跳崖
            st_fri = dict(st_hi, exp_round=33, round=23, round_type=1)
            for p in (0, 34, 55, 62, 75, 80, 95, 114, 126, 130):
                self.assertEqual(
                    ev.calc_stamina_potential(p, st_fri, is_weekend=False),
                    ev.calc_stamina_potential(p, st_hi, is_weekend=True),
                    f"cid={st_hi['chapter_cfg_id']} fri!=wk at ps={p}",
                )

        # 2) ch6 雪灯祭不可达 (T=-23°C) 无待弹灯 -> 温和四段 (1.65/1.40/1.15/0.38)，全网格严格受雪灯可达支配且高于老 ch5
        st_ch6_dead = dict(st_ch6_fest, temperature=-23)
        st_ch5_w5 = _make_blizzard_state(
            chapter_cfg_id=5, season_id=1, exp_round=35, round=24, round_type=2, weekend_day=2,
            ps=62, ps_max=130, temperature=-15, lamp_trammel=55, lamp_fired_events=set(),
        )
        self.assertAlmostEqual(ev.calc_stamina_potential_delta(62, 130, st_ch6_dead, is_weekend=True), 78.37, places=2)
        # 老剧本 ch5 W5 周末 target_pot_ps=105，严格 0 漂移 (13*1.10 + 30*0.78 + 25*0.28 = 44.70)
        self.assertAlmostEqual(ev.calc_stamina_potential_delta(62, 130, st_ch5_w5, is_weekend=True), 44.7, places=2)
        for p in range(0, 130):
            s_fest = ev.calc_stamina_potential_delta(p, p + 1, st_ch6_fest, is_weekend=True)
            s_dead = ev.calc_stamina_potential_delta(p, p + 1, st_ch6_dead, is_weekend=True)
            s_ch5 = ev.calc_stamina_potential_delta(p, p + 1, st_ch5_w5, is_weekend=True)
            self.assertGreaterEqual(s_fest + 1e-6, s_dead, f"fest < dead at ps={p}")
            self.assertGreaterEqual(s_dead + 1e-6, s_ch5, f"dead < ch5 at ps={p}")

        # 3) 薪火之灯待弹回体事件在雪原 W3 与 W5 同构降档（6101002:+40体 s4<=0.28, 6101004/6101006:+60/+70体 s4<=0.22）
        for er_w in (21, 35):
            st_no_lamp = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=er_w, round=er_w - 8, round_type=2, weekend_day=2,
                ps=80, ps_max=130, temperature=-15, lamp_trammel=100, lamp_fired_events=fired_all,
            )
            st_lamp40 = dict(st_no_lamp, lamp_trammel=55, lamp_fired_events=set())
            st_lamp60 = dict(st_no_lamp, lamp_trammel=75, lamp_fired_events={"6101002"})
            d_no = ev.calc_stamina_potential_delta(80, 130, st_no_lamp, is_weekend=True)
            d_40 = ev.calc_stamina_potential_delta(80, 130, st_lamp40, is_weekend=True)
            d_60 = ev.calc_stamina_potential_delta(80, 130, st_lamp60, is_weekend=True)
            self.assertGreater(d_no, d_40 + 10.0, f"W er={er_w} lamp40 should downgrade")
            self.assertGreater(d_40, d_60 + 5.0, f"W er={er_w} lamp60 should downgrade further")
            self.assertAlmostEqual(ev.calc_stamina_potential_delta(125, 126, st_lamp40, is_weekend=True), 0.28, places=2)
            self.assertAlmostEqual(ev.calc_stamina_potential_delta(125, 126, st_lamp60, is_weekend=True), 0.22, places=2)

        # 4) 四流派 × W3/W5 × (ch6可达/不可达/ch7) × (无灯/有灯) × (cap=130/cap_override=140) 严格单调凹零锯齿
        for arch in ("training", "store", "gacha", "minigame"):
            strat = dict(base, archetype=arch)
            for st_c in (st_ch6_fest, st_ch6_dead, st_ch7_w5, dict(st_ch6_fest, lamp_trammel=75, lamp_fired_events={"6101002"})):
                for cap_ov in (None, 140):
                    max_p = cap_ov or 130
                    vals = [
                        ev.calc_stamina_potential(p, st_c, cap_override=cap_ov, is_weekend=True, strategy=strat)
                        for p in range(0, max_p + 1)
                    ]
                    for p in range(0, max_p):
                        self.assertGreaterEqual(vals[p + 1] + 1e-9, vals[p], f"non-monotone arch={arch} p={p}")
                    for p in range(0, max_p - 1):
                        d2 = (vals[p + 2] - vals[p + 1]) - (vals[p + 1] - vals[p])
                        self.assertLessEqual(d2, 1e-6, f"non-concave arch={arch} cap={max_p} p={p} d2={d2}")

    def test_r4_r35_real_case_prefers_rest_blocks_pp_book_and_handles_boundaries(self):
        """复现 12_24___18_36_12_r4 R35：62体0药选大休+拦130金秘籍++，80体无药打街机/有药买药，短板与高现金溢仓放行。"""
        strat = _base_strategy()
        st_r4 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            ps=62,
            ps_max=130,
            gold=272,
            temperature=-15,
            main_char_id=1035,
            teammate_char_ids=[1011, 1013, 1007, 1030],
            props={101: 1177, 102: 1535, 103: 1801, 104: 1253, 105: 1281, 106: 909},
            prop_max={101: 2288, 102: 2439, 103: 1998, 104: 2325, 105: 2218, 106: 2005},
            store_ppa={1: 5, 2: 20, 3: 20, 4: 20, 5: 20},
            minigame_ppa={1: 45, 2: 45, 3: 45, 4: 45},
            gasha_ppa={1: 45, 2: 45, 3: 45, 4: 45},
            building_levels_by_mat={21: 8, 22: 6, 23: 6},
            lamp_trammel=100,
            lamp_fired_events={"6101002", "6101004", "6101006"},
            normal_store_buy_cnt=6,
            store_items=[
                {"id": 31029, "num": 2, "price": 130},  # 防守秘籍++ (130金, 过1200)
                {"id": 31031, "num": 2, "price": 60},   # 运控秘籍 (60金)
                {"id": 31032, "num": 2, "price": 100},  # 运控秘籍+ (100金)
            ],
            minigame_list=[{"idx": 1, "game_id": 12, "price": 100, "mates": 0}],  # 防守·困难 (建筑+45% 实+72)
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}, 106: {"status": 1}},
        )
        # 1) 62体 272金 0药（无论 eff66=0 还是 eff66=12）：首选湖边大休 (+90体 ➔ 130) 且彻底拦住 130 金防守秘籍++
        for e66 in (0, 12):
            adv = ev.evaluate_weekend_and_shop(dict(st_r4, store_extra_effect_pct=e66), strat)
            hl = adv.get("headline", "")
            self.assertIn("湖边大休", hl, f"e66={e66} should rest: {hl}")
            self.assertNotIn("防守秘籍++", hl, f"e66={e66} should block 130g pp book: {hl}")

        # 2) 80体无药：不强迫大休硬弃 100 金顶配困难街机，同时仍拦住 130 金防守秘籍++
        for e66 in (0, 12):
            adv80 = ev.evaluate_weekend_and_shop(dict(st_r4, ps=80, store_extra_effect_pct=e66), strat)
            hl80 = adv80.get("headline", "")
            self.assertIn("街机", hl80, f"ps=80 e66={e66} should play arcade: {hl80}")
            self.assertNotIn("防守秘籍++", hl80, f"ps=80 e66={e66} should still block pp book: {hl80}")

        # 3) 80体有药（50金精力饮料+）：果断买药 + 打困难街机，仍拦住 130 金防守秘籍++
        st_r4_pot = dict(st_r4, ps=80, store_items=list(st_r4["store_items"]) + [{"id": 31001, "num": 1, "price": 50}])
        adv_pot = ev.evaluate_weekend_and_shop(st_r4_pot, strat)
        self.assertIn("精力饮料+", adv_pot.get("headline", ""))
        self.assertIn("街机", adv_pot.get("headline", ""))
        self.assertNotIn("防守秘籍++", adv_pot.get("headline", ""))

        # 4) <1200 短板双倍维：已出笔记彩蛋时直接书+街机全拿；未出笔记彩蛋时严守 W6 120 金 30052 底仓（不把 272 金花穿至 42 金）
        st_r4_short_seen = dict(st_r4, note_egg_seen=True, props={**st_r4["props"], 103: 900})
        adv_short_seen = ev.evaluate_weekend_and_shop(st_r4_short_seen, strat)
        self.assertIn("防守秘籍++", adv_short_seen.get("headline", ""))
        st_r4_short_unseen = dict(st_r4, note_egg_seen=False, props={**st_r4["props"], 103: 900})
        adv_short_unseen = ev.evaluate_weekend_and_shop(st_r4_short_unseen, strat)
        # 未出 30052 时不得同时花 130+100=230 金把钱包打穿 120 金底仓
        self.assertFalse(
            ("防守秘籍++" in adv_short_unseen.get("headline", ""))
            and ("街机" in adv_short_unseen.get("headline", "")),
            f"should not spend down to 42g before W6 30052 window: {adv_short_unseen.get('headline')}",
        )

        # 5) 高现金溢仓 (422金，无街机)：精准放行 130 金防守秘籍++，同时严拦 60 金蓝书与 100 金紫书+
        st_r4_rich = dict(
            st_r4, ps=105, gold=422, minigame_list=[],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv_rich = ev.evaluate_weekend_and_shop(st_r4_rich, strat)
        hl_rich = adv_rich.get("headline", "")
        self.assertIn("防守秘籍++", hl_rich)
        self.assertNotIn("运控秘籍+", hl_rich)
        self.assertNotIn("运控秘籍(", hl_rich)

    def test_w5_keep_gold_purple_anchor_slopes_and_replayer_compact_eff66(self):
        """校验 W5 雪灯祭首/中/溢段斜率随 PPA 锚定，以及 run_replayer 紧凑分段零膨胀透传 eff66。"""
        import tempfile
        import run_replayer as rr

        strat = _base_strategy()
        for sp2, e66, exp_r1, exp_r2 in (
            (0, 0, 0.58, 0.50),
            (15, 0, 0.58, 0.50),
            (20, 0, 0.60, 0.50),
            (25, 0, 0.63, 0.53),
            (20, 12, 0.66, 0.57),
            (25, 12, 0.68, 0.61),
            (40, 20, 0.79, 0.75),
            (60, 15, 0.84, 0.76),
        ):
            st = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=35, round=24, round_type=2, weekend_day=2,
                temperature=-15, store_ppa={2: sp2}, store_extra_effect_pct=e66,
            )
            m1 = round(ev.calc_keep_gold_ev(200, st, strategy=strat) - ev.calc_keep_gold_ev(199, st, strategy=strat), 2)
            m2 = round(ev.calc_keep_gold_ev(450, st, strategy=strat) - ev.calc_keep_gold_ev(449, st, strategy=strat), 2)
            m3 = round(ev.calc_keep_gold_ev(700, st, strategy=strat) - ev.calc_keep_gold_ev(699, st, strategy=strat), 2)
            self.assertEqual((m1, m2, m3), (exp_r1, exp_r2, 0.28), f"sp2={sp2} e66={e66}")

        # 验证 run_replayer.iter_compact_runs_from_log_file 压缩透传多行通用效果数据（过滤 source_type=3，支持叠加与清零）
        sample_log = "\n".join([
            "[12-24 22:54:08]:[INFO] request_call: education.cs_start_education { chapter_cfg_id = 6 }",
            "[12-24 22:54:09]:[INFO][EDU_MODEL] 更新育成数据 {",
            "  chapter_cfg_id = 6,",
            "  season_id = 2,",
            "  round = 24,",
            "  experience_round = 35,",
            "  round_type = 2,",
            "  ps = 62,",
            "  gold = 272,",
            "}",
            "[12-24 23:16:41]:[INFO][EDU_MODEL] 更新后的通用效果数据：    {",
            "  [101] = {",
            "    effect_type = 66,",
            "    params = 60,",
            '    show_name = "角色天赋",',
            "    source_data = {source_id = 1046, source_type = 3}",
            "  },",
            "  [102] = {",
            "    effect_type = 66,",
            "    params = 12,",
            '    show_name = "物超所值！",',
            "    source_data = {source_id = 99033, source_type = 2}",
            "  }",
            "}",
            "[12-24 23:16:42]:[INFO] request_call: education.cs_select_edu_activity {building_cfg_id = 9,selection_cfg_id = 103}",
        ]) + "\n"
        with tempfile.TemporaryDirectory() as td:
            log_path = os.path.join(td, "sample_eff66.txt")
            with open(log_path, "w", encoding="utf-8") as tf:
                tf.write(sample_log)
            runs = [x for x in rr.iter_compact_runs_from_log_file(log_path, need_prefix=False) if x[0] == "run"]
            self.assertEqual(len(runs), 1)
            compact_txt = runs[0][2]
            self.assertIn("更新后的通用效果数据", compact_txt)
            self.assertNotIn("角色天赋", compact_txt)
            _, final_st = rr.parse_state_and_turns_from_text(compact_txt, return_final_state=True)
            self.assertEqual(final_st["store_extra_effect_pct"], 12)
            # 后续若通用效果清空，压缩流同样透传归零
            with open(log_path, "a", encoding="utf-8") as tf:
                tf.write("[12-24 23:20:00]:[INFO][EDU_MODEL] 更新后的通用效果数据：    {\n}\n")
            runs_clr = [x for x in rr.iter_compact_runs_from_log_file(log_path, need_prefix=False) if x[0] == "run"]
            _, final_st_clr = rr.parse_state_and_turns_from_text(runs_clr[0][2], return_final_state=True)
            self.assertEqual(final_st_clr["store_extra_effect_pct"], 0)

    def test_blizzard_note_egg_w5_w6_window_full_coverage_and_ch5_zero_drift(self):
        """2026-12-25 实机双证：雪原 ch6/ch7 无野上 W5/W6 周末仍刷 30052，打通底仓/留金/周日盲盒/连抽/升阶已购且 ch5 零漂移。"""
        import edu_state_machine as sm

        strat = _base_strategy()
        gacha_strat = dict(strat, archetype="gacha")

        for cid in (6, 7):
            # 1) is_note_egg_exhausted：雪原无野上 W5/W6 均未耗尽，进入 W7 (ER=43) 才耗尽
            st_w5_wd = _make_blizzard_state(chapter_cfg_id=cid, exp_round=31, round=21, round_type=1, gold=150)
            st_w6_wd = _make_blizzard_state(chapter_cfg_id=cid, exp_round=40, round=27, round_type=1, gold=150)
            st_w6_sat = _make_blizzard_state(chapter_cfg_id=cid, exp_round=41, round=28, round_type=2, weekend_day=1, gold=150)
            st_w6_sun = _make_blizzard_state(chapter_cfg_id=cid, exp_round=42, round=28, round_type=2, weekend_day=2, gold=150)
            st_w7 = _make_blizzard_state(chapter_cfg_id=cid, exp_round=43, round=29, round_type=3, gold=150)
            self.assertFalse(ev.is_note_egg_exhausted(st_w5_wd))
            self.assertFalse(ev.is_note_egg_exhausted(st_w6_wd))
            self.assertFalse(ev.is_note_egg_exhausted(st_w6_sat))
            self.assertFalse(ev.is_note_egg_exhausted(st_w6_sun))
            self.assertTrue(ev.is_note_egg_exhausted(st_w7))

            # 2) 平日底仓：W5/W6（含 ch7 R40、R36 暴风雪 +0 比赛金、R29 比赛赛前 +70 金）精准护仓
            self.assertEqual(ev.get_weekday_gold_reserve(st_w5_wd, strat), (120, "攒120金笔记"))
            self.assertEqual(ev.get_weekday_gold_reserve(st_w6_wd, strat), (120, "攒120金笔记"))
            st_r29 = _make_blizzard_state(chapter_cfg_id=cid, exp_round=29, round=20, round_type=1, gold=150)
            self.assertEqual(ev.get_weekday_gold_reserve(st_r29, strat), (50, "攒120金笔记"))
            st_r36 = _make_blizzard_state(chapter_cfg_id=cid, exp_round=36, round=25, round_type=1, gold=150)
            self.assertEqual(ev.get_weekday_gold_reserve(st_r36, strat), (120, "攒120金笔记"))
            # 含周六补助 +40 时无野上 W6 平日扣 40 -> 80 金，含野上 W6 平日因周五早于周六补助仍守 120 金
            st_r36_sat40 = dict(st_r36, active_states={322})
            self.assertEqual(ev.get_weekday_gold_reserve(st_r36_sat40, strat), (80, "攒120金笔记"))
            st_r36_ng = dict(st_r36_sat40, teammate_char_ids=[1037, 1029, 1007, 1046])
            self.assertEqual(ev.get_weekday_gold_reserve(st_r36_ng, strat), (120, "攒120金笔记"))
            # 已买/已见过后立即解除
            self.assertEqual(ev.get_weekday_gold_reserve(dict(st_w6_wd, note_egg_seen=True), strat), (0, ""))

            # 3) W4/W5 跨周留金均高于已见过 30052（保护下周 120 金笔记底仓）
            for er_wk in (28, 35):
                st_wk = _make_blizzard_state(
                    chapter_cfg_id=cid, exp_round=er_wk, round=20, round_type=2, weekend_day=2,
                    temperature=-15, store_ppa={2: 20},
                )
                self.assertGreater(
                    ev.calc_keep_gold_ev(120, st_wk, strategy=strat),
                    ev.calc_keep_gold_ev(120, dict(st_wk, note_egg_seen=True), strategy=strat) + 5.0,
                    f"cid={cid} er={er_wk} should guard 120g note floor",
                )

            # 4) W5 周六 (R34) 与 W6 周六 (R41) 周日盲盒扭蛋均保留 30052 笔记彩蛋溢价
            for er_sat in (34, 41):
                st_sat = _make_blizzard_state(
                    chapter_cfg_id=cid, exp_round=er_sat, round=24, round_type=2, weekend_day=1,
                    gold=200, note_stat_sum=180, note_cap_sum=100,
                )
                b_unseen = ev.calc_sunday_blind_gasha_ev(120, st_sat, strategy=strat)
                b_seen = ev.calc_sunday_blind_gasha_ev(120, dict(st_sat, note_egg_seen=True), strategy=strat)
                self.assertGreater(
                    b_unseen["tier4_ev"], b_seen["tier4_ev"] + 15.0,
                    f"cid={cid} er={er_sat} Sunday blind gasha must include 30052 note egg premium",
                )

        # 5) 扭蛋流 W6 周六连抽护住明天 W6 周日 120 金底仓，W6 周日释放底仓
        st_w6_sat_ga = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=41, round=28, round_type=2, weekend_day=1,
            gold=200, teammate_char_ids=[1029, 1036, 1037, 1021],
        )
        g_prof = ev.calc_gacha_lineup_profile(st_w6_sat_ga, gacha_strat)
        ev_sat_chain, cost_sat_chain = ev._eval_gacha_chain_addon(
            180, st_w6_sat_ga, gacha_strat, None, g_prof, is_sunday=False,
        )
        # rem_gold=180 扣除 120 底仓后仅剩 60 < step_cost，故周六连抽守仓不花穿
        self.assertEqual((ev_sat_chain, cost_sat_chain), (0.0, 0.0))
        # W6 周日释放底仓，180 金可正常连抽
        ev_sun_chain, cost_sun_chain = ev._eval_gacha_chain_addon(
            180, dict(st_w6_sat_ga, exp_round=42, weekend_day=2), gacha_strat, None, g_prof, is_sunday=True,
        )
        self.assertGreater(ev_sun_chain, 0.0)
        self.assertGreater(cost_sun_chain, 0.0)

        # 6) 增强笔记彩蛋 30120 进 pending_team_building_list 同步置 note_egg_bought & note_egg_seen；
        #    30202 实锤为 #76 换位陷阱蛋超增强（{30051, 30119, 30202}），绝不可误标为笔记彩蛋！
        st_sm = sm.make_initial_state()
        st_sm["chapter_cfg_id"] = 6
        sm.update_state_from_token(
            st_sm,
            "[EDU_MODEL] 更新育成数据 { pending_team_building_list = { { cfg_id = 30120 } } }",
        )
        self.assertTrue(st_sm["note_egg_bought"], "upgraded_id=30120 must set note_egg_bought")
        self.assertTrue(st_sm["note_egg_seen"], "upgraded_id=30120 must set note_egg_seen")
        st_sm_trap = sm.make_initial_state()
        st_sm_trap["chapter_cfg_id"] = 6
        sm.update_state_from_token(
            st_sm_trap,
            "[EDU_MODEL] 更新育成数据 { pending_team_building_list = { { cfg_id = 30202 } } }",
        )
        self.assertFalse(st_sm_trap["note_egg_bought"], "30202 (#76 trap tier2) must NOT set note_egg_bought")
        self.assertFalse(st_sm_trap["note_egg_seen"], "30202 (#76 trap tier2) must NOT set note_egg_seen")
        self.assertFalse(ev.is_note_egg_cfg_id(30202, st_sm_trap))

        # 7) 东部老剧本 ch5 W5/W6 严格零漂移（无野上 W5 即耗尽，周日盲盒零溢价）
        st_ch5_w5 = _make_blizzard_state(
            chapter_cfg_id=5, season_id=1, exp_round=34, round=24, round_type=2, weekend_day=1, gold=150,
        )
        self.assertTrue(ev.is_note_egg_exhausted(st_ch5_w5))
        self.assertEqual(ev.get_weekday_gold_reserve(dict(st_ch5_w5, round_type=1), strat), (0, ""))
        self.assertEqual(
            ev.calc_sunday_blind_gasha_ev(120, st_ch5_w5, strategy=strat)["tier4_ev"],
            ev.calc_sunday_blind_gasha_ev(120, dict(st_ch5_w5, note_egg_seen=True), strategy=strat)["tier4_ev"],
        )

    def test_blizzard_rest_ch7_r1_guard_nogami_future_heat_and_super_enhanced_gasha(self):
        """回归（2026-12-25 晚间贴吧核查 × 实盘/伍樱日志实锤）：
        1. ch7 普通模式 R1 营地未开 & 周末全流派 0 建材：calc_blizzard_weekday_rest_material_ev 严格归 0，防 ps=130 满体推休息；
        2. 含 1037 野上 泷阵容在周五（及 2★+ 周二 R9/16/30）计入自选 +20 建材提升暴风雪升温上限前瞻，无野上队零变动；
        3. 雪原超增强扭蛋校准：30207(30057 超增强) 取消永久锁训惩罚；30241(#1127) 与 30240(#1126) 严格高于老剧本同档；
           30148(#10143) 雪原超增强 150 低于老剧本 173；老剧本 ch5 严格零漂移。
        """
        strat = _base_strategy()
        # 1) ch7 R1 (ps=130) 与周六/周日休息建材归 0，R1 满体绝不推荐休息
        st_ch7_r1 = _make_blizzard_state(
            chapter_cfg_id=7, exp_round=1, round=1, ps=130, temperature=-33,
            building_levels_by_mat={21: 0, 22: 0, 23: 0},
            building_materials={21: 0, 22: 0, 23: 0},
        )
        r_ch7_r1 = ev.calc_blizzard_weekday_rest_material_ev(st_ch7_r1, strat)
        self.assertEqual(r_ch7_r1["ev"], 0.0)
        self.assertEqual(r_ch7_r1["mat_qty"], 0)
        cmds_r1 = [_make_cmd(i, gains={100 + i: 13}, ps=-20) for i in range(1, 7)]
        sc_r1 = ev.score_training_turn(st_ch7_r1, cmds_r1, strat)
        self.assertNotEqual(sc_r1[0]["idx"], 0, "ch7 R1 ps=130 must never recommend weekday rest")

        for wk_r in (6, 7, 13, 14):
            r_wk = ev.calc_blizzard_weekday_rest_material_ev(
                _make_blizzard_state(chapter_cfg_id=6, exp_round=wk_r, round=5, ps=50, temperature=-25),
                strat,
            )
            self.assertEqual(r_wk["ev"], 0.0)

        # 2) 野上周五/2★周二 +20 自选建材反映在 _estimate_blizzard_max_future_heat
        st_heat_base = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=10, round=7,
            building_levels_by_mat={21: 3, 22: 3, 23: 3},
            building_materials={21: 12, 22: 12, 23: 12},
            teammate_char_ids=[1007, 1012, 1015, 1020],
        )
        st_heat_nogami = dict(st_heat_base, teammate_char_ids=[1037, 1021, 1029, 1036])
        h_base = ev._estimate_blizzard_max_future_heat(st_heat_base, [11, 12, 16, 17, 18, 19])
        h_nogami = ev._estimate_blizzard_max_future_heat(st_heat_nogami, [11, 12, 16, 17, 18, 19])
        self.assertGreaterEqual(h_nogami, h_base)
        # 临界缺口 18 材仅剩周五 R12 一训：普通 14.5 升不了级 (0.0°C)，野上周五 +20 稳升 1 级 (+4.2°C)
        st_crit = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=11, round=8,
            building_levels_by_mat={21: 3, 22: 3, 23: 3},
            building_materials={21: 7, 22: 7, 23: 7},  # Lv3->4 需 25 材，差 18 材
            teammate_char_ids=[1007, 1012, 1015, 1020],
        )
        self.assertEqual(ev._estimate_blizzard_max_future_heat(st_crit, [12]), 0.0)
        self.assertGreater(
            ev._estimate_blizzard_max_future_heat(dict(st_crit, teammate_char_ids=[1037, 1021, 1029, 1036]), [12]),
            0.0,
        )
        # build_lineup_talent_readers 异常时回退 has_nogami_in_lineup，绝不再抛 NameError
        with mock.patch("ev.stamina.build_lineup_talent_readers", side_effect=RuntimeError("boom")):
            self.assertGreater(
                ev._estimate_blizzard_max_future_heat(
                    dict(st_crit, teammate_char_ids=[1037, 1021, 1029, 1036]), [12]
                ),
                0.0,
            )
            self.assertEqual(ev._estimate_blizzard_max_future_heat(st_crit, [12]), 0.0)

        # 3) 雪原超增强扭蛋校准 & 老剧本 ch5 零漂移
        common_props = {k: 700 for k in range(101, 107)}
        st_blz_g = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=20, round=14, round_type=2, gold=300,
            props=common_props, gasha_ppa={1: 0, 2: 0, 3: 0, 4: 0},
        )
        st_ch5_g = dict(st_blz_g, chapter_cfg_id=5, season_id=1)
        # 30057 超增强 (取消永久锁训 + 推荐+32，由视觉/trans_id_list 解码 upgrade_tier=2)，其 EV 必须显著高于锁训的普通 30057
        ev_30057_base, _, _ = ev.calc_gashapon_dynamic_ev(30057, 100, 0, st_blz_g, strat)
        ev_30057_sup, _, _ = ev.calc_gashapon_dynamic_ev(30057, 100, 0, st_blz_g, strat, visual_override={"upgrade_tier": 2})
        self.assertGreater(ev_30057_sup, ev_30057_base + 25.0)
        # 30149 = #10144 防守猛增（含增强 30151 / 超增强 30231）完整解码
        ev_30149_base, _, _ = ev.calc_gashapon_dynamic_ev(30149, 100, 0, st_blz_g, strat)
        ev_30231_sup, _, _ = ev.calc_gashapon_dynamic_ev(30231, 100, 0, st_blz_g, strat)
        self.assertGreater(ev_30231_sup, ev_30149_base + 15.0)
        # 30241 (#1127 雪原超增强 120) > 老剧本 1127 超增强 (106)；30240 (#1126 雪原超增强 96) > 老剧本 1126 超增强 (72)
        ev_1127_blz, _, _ = ev.calc_gashapon_dynamic_ev(30241, 100, 0, st_blz_g, strat)
        ev_1127_ch5, _, _ = ev.calc_gashapon_dynamic_ev(1127, 100, 0, st_ch5_g, strat, visual_override={"upgrade_tier": 2})
        self.assertGreater(ev_1127_blz, ev_1127_ch5 + 10.0)
        ev_1126_blz, _, _ = ev.calc_gashapon_dynamic_ev(30240, 80, 0, st_blz_g, strat)
        ev_1126_ch5, _, _ = ev.calc_gashapon_dynamic_ev(1126, 80, 0, st_ch5_g, strat, visual_override={"upgrade_tier": 2})
        self.assertGreater(ev_1126_blz, ev_1126_ch5 + 15.0)
        # 30148 (#10143 雪原超增强 150) < 老剧本 10143 超增强 (173)，23 点原始差经终局折半权重实差约 12.4 EV
        ev_10143_blz, _, _ = ev.calc_gashapon_dynamic_ev(30148, 100, 0, st_blz_g, strat, visual_override={"upgrade_tier": 2})
        ev_10143_ch5, _, _ = ev.calc_gashapon_dynamic_ev(10143, 100, 0, st_ch5_g, strat, visual_override={"upgrade_tier": 2})
        self.assertLess(ev_10143_blz, ev_10143_ch5 - 10.0)

    def test_blizzard_skill_event_always_prioritizes_cold_resist_skill(self):
        """雪原第 6 周 R39《雪原的历练》二选一（6103208/6103233 及任意同事件名变体）无论精力多低恒首选抗寒技能。"""
        strat = _base_strategy()
        legacy_db = {
            "6103208": {
                "name": "雪原的历练",
                "branches": {
                    "2": {"count": 4, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}},
                },
            }
        }
        for ev_id, ev_name, ps in (
            ("6103208", "雪原的历练", 10),
            ("6103233", "雪原的历练", 25),
            ("6103299", "雪原的历练", 50),
            ("6103208", "", 125),
        ):
            self.assertEqual(ev.classify_shared_story_event(ev_id, ev_name), "blizzard_skill_event")
            st = _make_blizzard_state(chapter_cfg_id=6, exp_round=39, round=25, ps=ps, gold=120)
            res = ev.evaluate_story_event(ev_id, ev_name, st, strat, legacy_db)
            self.assertEqual(len(res["scored_options"]), 2)
            self.assertEqual(res["scored_options"][0]["b_idx"], "2")
            self.assertTrue(res["scored_options"][0].get("must_pick_skill"))
            self.assertIn("踏雪游龙", res["scored_options"][0]["effects"])
            self.assertIn("必选", res["recommendation"])
            self.assertNotIn("注意补体", res["recommendation"])

    def test_issue36_blizzard_gacha_egg_ranking_and_ch5_zero_drift(self):
        """Issue #36 校准：雪原扭蛋流下压低设施升级包/训练增强/杂项熟练度，抬正 90 精力与笔记彩蛋，老剧本 ch5/训练流零漂移。"""
        strat_g = ev.load_strategy("gacha_flow")
        strat_t = _base_strategy()
        eggs = [
            {"idx": 1, "cfg_id": 30052, "price": 120, "mates": 0},  # 笔记彩蛋
            {"idx": 2, "cfg_id": 30048, "price": 90, "mates": 0},   # 周六补助++
            {"idx": 3, "cfg_id": 30152, "price": 100, "mates": 0},  # 超前消费
            {"idx": 4, "cfg_id": 30024, "price": 100, "mates": 0},  # 90精力
            {"idx": 5, "cfg_id": 30065, "price": 120, "mates": 0},  # 彩单项+100
            {"idx": 6, "cfg_id": 30016, "price": 100, "mates": 0},  # 金单项+72
            {"idx": 7, "cfg_id": 30010, "price": 80, "mates": 0},   # 紫单项+48
            {"idx": 8, "cfg_id": 30004, "price": 60, "mates": 0},   # 蓝单项+30
            {"idx": 9, "cfg_id": 30040, "price": 100, "mates": 0},  # 金升级包 Lv+3
            {"idx": 10, "cfg_id": 30034, "price": 80, "mates": 0},  # 紫升级包 Lv+2
            {"idx": 11, "cfg_id": 30028, "price": 60, "mates": 0},  # 蓝升级包 Lv+1
            {"idx": 12, "cfg_id": 30027, "price": 100, "mates": 0}, # 训练增强++
            {"idx": 13, "cfg_id": 30026, "price": 80, "mates": 0},  # 训练增强+
            {"idx": 14, "cfg_id": 27, "price": 100, "mates": 0},    # 全器材熟练+30
        ]
        st_w2 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=14, round=10, round_type=2, weekend_day=2,
            gold=350, ps=60, temperature=-15,
            main_char_id=1041, teammate_char_ids=[1029, 1037, 1036, 1021],
            supactor_trammel={11010: 70, 14006: 60, 31003: 60, 33002: 60, 36001: 60},
            supactor_card_trammel={11010: 70, 14006: 60, 31003: 60, 33002: 60, 36001: 60},
            supactor_card_to_cfg={11010: 11010, 14006: 14006, 31003: 31003, 33002: 33002, 36001: 36001},
            props={k: 450 for k in range(101, 107)},
            gashapon_ppa={1: 25, 2: 25, 3: 25, 4: 25},
            gashapon_list=eggs,
            team_mate_star={1029: 2, 1037: 2, 1036: 2, 1021: 2},
            team_mate_talent_lv={1029: 7, 1037: 7, 1036: 7, 1021: 7},
        )
        res = ev.evaluate_weekend_and_shop(st_w2, strategy=strat_g)
        by_cid = {x["cfg_id"]: x for x in res["scored_gashapon"]}

        # 1) 笔记彩蛋稳压普通彩单项与所有升级包/训练增强
        self.assertGreater(by_cid[30052]["net_ev"], by_cid[30065]["net_ev"] + 15.0)
        # 2) 零花钱（周六补助++ / 超前消费）稳居顶档
        self.assertGreater(by_cid[30048]["net_ev"], 200.0)
        self.assertGreater(by_cid[30152]["net_ev"], 200.0)
        # 3) 90 精力稳为高正净值，显著高于升级包、训练增强与全器材熟练度
        self.assertGreater(by_cid[30024]["net_ev"], 40.0)
        self.assertGreater(by_cid[30024]["net_ev"], by_cid[30040]["net_ev"] + 40.0)
        self.assertGreater(by_cid[30024]["net_ev"], by_cid[30027]["net_ev"] + 100.0)
        self.assertGreater(by_cid[30024]["net_ev"], by_cid[27]["net_ev"] + 80.0)
        # 4) 同价纯属性蛋严格压过同价设施升级包
        self.assertGreater(by_cid[30016]["net_ev"], by_cid[30040]["net_ev"] + 45.0)
        self.assertGreater(by_cid[30010]["net_ev"], by_cid[30034]["net_ev"] + 25.0)
        self.assertGreater(by_cid[30004]["net_ev"], by_cid[30028]["net_ev"] + 12.0)
        # 5) 训练增强++在雪原扭蛋流为负净值且远低于训练流
        self.assertLess(by_cid[30027]["net_ev"], -30.0)
        ev_30027_train, _, _ = ev.calc_gashapon_dynamic_ev(30027, 100, 0, st_w2, strategy=strat_t)
        ev_30027_gacha, _, _ = ev.calc_gashapon_dynamic_ev(30027, 100, 0, st_w2, strategy=strat_g)
        self.assertLess(ev_30027_gacha, ev_30027_train * 0.30)

        # 6) 老剧本 ch5 训练流下 #33 训练增强++ 仍保持原 2.85 乘区零漂移
        st_ch5 = dict(st_w2, chapter_cfg_id=5, season_id=1)
        ev_33_ch5_t, _, _ = ev.calc_gashapon_dynamic_ev(33, 100, 0, st_ch5, strategy=strat_t)
        self.assertGreater(ev_33_ch5_t, 120.0)

    def test_blizzard_store_and_minigame_flow_train_boost_and_crit_egg_discount(self):
        """雪原商店流/小游戏流下，训练增强(#31~33)与器材暴击(#28~30)不得沿用训练流硬编码 2.85/1.0 虚高抢压打工。"""
        strat_s = ev.load_strategy("store_flow")
        strat_m = ev.load_strategy("minigame_flow")
        strat_t = _base_strategy()
        strat_g = ev.load_strategy("gacha_flow")

        # 复现雪原大师第 1 周周六(ER=6, 208金, 72/130体)商店流扭蛋三选一
        st_w1_sat = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=6, round=5, round_type=2, weekend_day=1,
            gold=208, ps=72, ps_max=130, temperature=-14,
            main_char_id=1019, teammate_char_ids=[1030, 1041, 1006, 1020],
            supactor_trammel={11010: 50, 14006: 50, 31003: 50, 33002: 50, 36001: 50},
            supactor_card_trammel={11010: 50, 14006: 50, 31003: 50, 33002: 50, 36001: 50},
            supactor_card_to_cfg={11010: 11010, 14006: 14006, 31003: 31003, 33002: 33002, 36001: 36001},
            props={101: 286, 102: 428, 103: 385, 104: 262, 105: 558, 106: 426},
            gashapon_list=[
                {"idx": 1, "cfg_id": 95, "price": 80, "mates": 0},   # 小游戏强化
                {"idx": 2, "cfg_id": 109, "price": 60, "mates": 0},  # 弹跳专注
                {"idx": 3, "cfg_id": 33, "price": 100, "mates": 1},  # 训练增强++
                {"idx": 4, "cfg_id": 30, "price": 100, "mates": 0},  # 器材暴击++
            ],
        )
        res_s = ev.evaluate_weekend_and_shop(st_w1_sat, strategy=strat_s)
        by_cid_s = {x["cfg_id"]: x for x in res_s["scored_gashapon"]}

        # 1) 雪原商店流下，100 金训练增强++ 净值应压至低位（<=10，绝不再虚高至 +135）
        self.assertLessEqual(by_cid_s[33]["net_ev"], 10.0)
        # 2) 毛 EV 严格满足：gacha < store < minigame < training
        ev33_t, _, _ = ev.calc_gashapon_dynamic_ev(33, 100, 0, st_w1_sat, strategy=strat_t)
        ev33_m, _, _ = ev.calc_gashapon_dynamic_ev(33, 100, 0, st_w1_sat, strategy=strat_m)
        ev33_s, _, _ = ev.calc_gashapon_dynamic_ev(33, 100, 0, st_w1_sat, strategy=strat_s)
        ev33_g, _, _ = ev.calc_gashapon_dynamic_ev(33, 100, 0, st_w1_sat, strategy=strat_g)
        self.assertLess(ev33_g, ev33_s)
        self.assertLess(ev33_s, ev33_m)
        self.assertLess(ev33_m, ev33_t * 0.45)

        # 3) 器材暴击++ (#30) 同样满足 store / minigame 显著低于 training，且 gacha 保持最低
        ev30_t, _, _ = ev.calc_gashapon_dynamic_ev(30, 100, 0, st_w1_sat, strategy=strat_t)
        ev30_m, _, _ = ev.calc_gashapon_dynamic_ev(30, 100, 0, st_w1_sat, strategy=strat_m)
        ev30_s, _, _ = ev.calc_gashapon_dynamic_ev(30, 100, 0, st_w1_sat, strategy=strat_s)
        ev30_g, _, _ = ev.calc_gashapon_dynamic_ev(30, 100, 0, st_w1_sat, strategy=strat_g)
        self.assertLess(ev30_g, ev30_s)
        self.assertLess(ev30_s, ev30_m)
        self.assertLess(ev30_m, ev30_t * 0.65)

        # 4) 同源蛋（#27 器材熟练度++、#100 熟练度暴涨+、#30040 金升级包 Lv+3、#205 必定成功超增强）
        #    在雪原下统一满足 gacha < store < minigame < training，避免 store/minigame 跌回训练流全额计价
        for cid_chk, vis_ovr in (
            (27, None),
            (100, None),
            (30040, None),
            (11205, {"sure_success_days": 4, "upgrade_tier": 2}),
        ):
            with self.subTest(cid=cid_chk):
                v_t, _, _ = ev.calc_gashapon_dynamic_ev(cid_chk, 100, 0, st_w1_sat, strategy=strat_t, visual_override=vis_ovr)
                v_m, _, _ = ev.calc_gashapon_dynamic_ev(cid_chk, 100, 0, st_w1_sat, strategy=strat_m, visual_override=vis_ovr)
                v_s, _, _ = ev.calc_gashapon_dynamic_ev(cid_chk, 100, 0, st_w1_sat, strategy=strat_s, visual_override=vis_ovr)
                v_g, _, _ = ev.calc_gashapon_dynamic_ev(cid_chk, 100, 0, st_w1_sat, strategy=strat_g, visual_override=vis_ovr)
                self.assertLess(v_g, v_s)
                self.assertLess(v_s, v_m)
                self.assertLess(v_m, v_t)

    def test_issue36_blizzard_great_success_reserve_heat_and_xiaodeng_pair(self):
        """Issue #36 校准：雪原暴风雪大成功线 delta_t==0 蓄水 + 结转余料前瞻 + 小灯同框 vs 单站区分。"""
        strat_g = ev.load_strategy("gacha_flow")

        # 1) W3 R17 (大师 ch6 R21 大成功实锤 5°C：T=-7°C 距 5°C 差 12°C，delta_t==0)：应正确识别 R21 5°C 大成功蓄水；
        #    而 T=-12°C 距 5°C 差 17°C 仅剩 2 训则不误判可达！
        st_r17 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=17, round=12, temperature=-7, ps=95,
            main_char_id=1041, teammate_char_ids=[1029, 1037, 1036, 1021],
            building_levels_by_mat={21: 4, 22: 4, 23: 4},
            building_materials={21: 10, 22: 10, 23: 10},
            has_lamp=True, lamp_trammel=100, lamp_awake_level=3,
        )
        cmd_xd_pair = _make_cmd(
            1, gains={101: 18, 105: 6}, ps=-18, has_xiaodeng=True,
            currency_tbl={23: 12}, npc_currency_tbl={22: 15, 23: 3}, preview_temperature=0,
        )
        cmd_plain = _make_cmd(
            3, gains={103: 18, 101: 6}, ps=-18, has_xiaodeng=False,
            currency_tbl={23: 12}, npc_currency_tbl={}, preview_temperature=0,
        )
        t_pair = ev.calc_blizzard_temperature_ev(cmd_xd_pair, st_r17, strat_g)
        t_plain = ev.calc_blizzard_temperature_ev(cmd_plain, st_r17, strat_g)
        self.assertTrue(t_pair["can_reach_great"])
        self.assertGreater(t_pair["reserve_heat_ev"], 12.0)
        self.assertGreater(t_pair["ev"], t_plain["ev"] + 8.0)
        self.assertTrue(any("蓄水冲R21大成功" in r for r in t_pair["reasons"]))
        t_r17_far = ev.calc_blizzard_temperature_ev(cmd_xd_pair, dict(st_r17, temperature=-12), strat_g)
        self.assertFalse(t_r17_far["can_reach_great"])

        # 2) W5 R31 (T=-5°C, delta_t==0)：小灯同框结转 +30 材把 R36 5°C 大成功拉入射程，普通 +12 材则够不到
        st_r31 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=31, round=21, temperature=-5, ps=95,
            main_char_id=1041, teammate_char_ids=[1029, 1037, 1036, 1021],
            building_levels_by_mat={21: 7, 22: 5, 23: 5},
            building_materials={21: 15, 22: 15, 23: 15},
            has_lamp=True, lamp_trammel=100, lamp_awake_level=3,
        )
        t_r31_pair = ev.calc_blizzard_temperature_ev(cmd_xd_pair, st_r31, strat_g)
        t_r31_plain = ev.calc_blizzard_temperature_ev(cmd_plain, st_r31, strat_g)
        self.assertTrue(t_r31_pair["can_reach_great"])
        self.assertFalse(t_r31_plain["can_reach_great"])
        self.assertGreater(t_r31_pair["ev"], 0.0)

        # 3) 小灯+薪火之灯同框 (+15营舍+3餐车) 在营舍 Lv10->11 冲刺期显著高于小灯单站 (+3餐车)
        st_camp10 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=38, round=25, temperature=-18, ps=90,
            main_char_id=1041, teammate_char_ids=[1029, 1037, 1036, 1021],
            building_levels_by_mat={21: 10, 22: 5, 23: 5},
            building_materials={21: 30, 22: 10, 23: 10},
            has_lamp=True, lamp_trammel=100, lamp_awake_level=3,
        )
        b_pair = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, has_xiaodeng=True, currency_tbl={22: 12}, npc_currency_tbl={21: 15, 22: 3}),
            st_camp10, strat_g,
        )
        b_solo = ev.calc_blizzard_building_material_ev(
            _make_cmd(2, has_xiaodeng=True, currency_tbl={22: 12}, npc_currency_tbl={22: 3}),
            st_camp10, strat_g,
        )
        self.assertGreater(b_pair["ev"], b_solo["ev"] + 30.0)

        # 4) 决战日 (rem_heat_turns==1, R19 T=-6, dt=+4 -> -2°C < 5°C) 严守不误判大成功
        st_r19_miss = _make_blizzard_state(chapter_cfg_id=6, exp_round=19, round=14, temperature=-6, has_lamp=True, lamp_trammel=100)
        t_miss = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=4, currency_tbl={22: 12}), st_r19_miss, strat_g)
        self.assertFalse(t_miss["can_reach_great"])


class TestBlizzardLampSmoothAndBuildingLv369Calibration(unittest.TestCase):
    """2026-12-25 雪原提灯 11010 前期平滑、大师 ch6 R21 5°C 纠偏、三建筑 Lv.3 常驻被动与 100/390 跨建筑联动专项回归。"""

    def test_master_ch6_r21_5c_threshold_and_decoupled_rewards_vs_ch7(self):
        strat = _base_strategy()
        # 大师 ch6 R19 (0°C + 5°C = 5°C) 精确吃全上限 +50×6 + 温泉材 +20% + 全材 +5×3（不含虚假 +90 全属性）
        st_lo_headroom = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=19, round=14, temperature=0,
            props={k: 1300 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
        )
        st_hi_headroom = dict(st_lo_headroom, props={k: 500 for k in range(101, 107)})
        r_near = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=5), st_lo_headroom, strat)
        r_far = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=5), st_hi_headroom, strat)
        self.assertTrue(r_near["can_reach_great"])
        self.assertIn("达5°C大成功", r_near["hud_tags"])
        # 近上限时全属性上限 +50×6 价值更高（反向证明走的上限+温泉材而非全属性+90，否则低属性<1200反而更高！）
        self.assertGreater(r_near["sprint_ev"], r_far["sprint_ev"] + 25.0)
        # 差 1°C (0°C + 4°C = 4°C < 5°C) 严守不误判达大成功
        r_4c = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=4), st_lo_headroom, strat)
        self.assertFalse(r_4c["can_reach_great"])

        # 普通 ch7 R19 (-1°C + 1°C = 0°C) 保持 0°C 门槛与 +90 全属性计价（低属性 <1200 时反超近顶属性）
        st_ch7_lo = _make_blizzard_state(
            chapter_cfg_id=7, exp_round=19, round=14, temperature=-1,
            props={k: 500 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
        )
        st_ch7_hi = dict(st_ch7_lo, props={k: 1400 for k in range(101, 107)})
        r7_lo = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=2), st_ch7_lo, strat)
        r7_hi = ev.calc_blizzard_temperature_ev(_make_cmd(1, preview_temperature=2), st_ch7_hi, strat)
        self.assertTrue(r7_lo["can_reach_great"])
        self.assertIn("达0°C大成功", r7_lo["hud_tags"])
        self.assertGreater(r7_lo["sprint_ev"], r7_hi["sprint_ev"])

    def test_lamp_11010_smooth_curve_and_t1_t2_calibration(self):
        strat = _base_strategy()
        w = strat["weights"]
        st_ch6 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=1, round=1, ps=120, temperature=-35,
            supactor_trammel={11010: 0, 12001: 20, 13001: 20, 14001: 20, 15001: 20},
            supactor_card_to_cfg={1: 11010, 2: 12001, 3: 13001, 4: 14001, 5: 15001},
            supactor_card_trammel={1: 0, 2: 20, 3: 20, 4: 20, 5: 20},
            lamp_trammel=0,
            lamp_fired_events=set(),
        )
        # 1) W1 (rem=26) 8 刀完整曲线：前期非跨线刀 13~15.5 EV，跨 50/70 温和上浮 18~26 EV，全 8 刀总盘 125~135 EV
        steps = [(0, 13), (13, 13), (26, 13), (39, 13), (52, 13), (65, 13), (78, 13), (91, 9)]
        evs = []
        for cur_v, g in steps:
            v, _ = ev._eval_single_card_trammel_gain_ev(11010, cur_v, g, 26, st_ch6, w, strategy=strat)
            evs.append(v)
        # 非跨线刀 (0->13, 13->26, 26->39, 52->65, 78->91) 落入 [13.0, 15.5]
        for idx_nc in (0, 1, 2, 4, 6):
            self.assertGreaterEqual(evs[idx_nc], 13.0, f"step {steps[idx_nc]} got {evs[idx_nc]}")
            self.assertLessEqual(evs[idx_nc], 15.5, f"step {steps[idx_nc]} got {evs[idx_nc]}")
        # 跨 50 / 70 里程碑刀落入 [18.0, 26.0]；W3 实战 (rem=18) 跨 100 刀落入 [18.0, 26.0]
        self.assertTrue(18.0 <= evs[3] <= 26.0, f"cross-50 got {evs[3]}")
        self.assertTrue(18.0 <= evs[5] <= 26.0, f"cross-70 got {evs[5]}")
        ev_100_w3, _ = ev._eval_single_card_trammel_gain_ev(11010, 91, 9, 18, st_ch6, w, strategy=strat)
        self.assertTrue(18.0 <= ev_100_w3 <= 26.5, f"W3 cross-100 got {ev_100_w3}")
        total_8 = sum(evs)
        self.assertTrue(125.0 <= total_8 <= 135.5, f"8-step total got {total_8}")

        # 2) 前期单刀仍严格低于未满核心暴击 SSR（20~24 EV）
        crit_ev, _ = ev._eval_single_card_trammel_gain_ev(12001, 20, 13, 26, st_ch6, w, strategy=strat)
        self.assertGreater(crit_ev, evs[0] + 5.0)

        # 3) T1 场景（3号防守含提灯+双暴击卡+双队友+16营舍材 vs 2号弹跳仅比面板略高但无提灯）：防守自然反超
        cmd_t1_def = _make_cmd(
            3, gains={103: 24, 101: 8}, ps=-20, mate_count=2, mate_ids=[1011, 1021],
            sup_count=3,
            sup_cards=[{"card_id": 1, "val": 0}, {"card_id": 2, "val": 0}, {"card_id": 3, "val": 0}],
            currency_tbl={21: 16},
        )
        cmd_t1_jmp = _make_cmd(
            2, gains={102: 29, 104: 10}, ps=-20, mate_count=2, mate_ids=[1011, 1021],
            sup_count=2,
            sup_cards=[{"card_id": 4, "val": 0}, {"card_id": 5, "val": 0}],
            currency_tbl={21: 16},
        )
        sc_t1 = {x["idx"]: x for x in ev.score_training_turn(st_ch6, [cmd_t1_def, cmd_t1_jmp], strat)}
        self.assertGreater(sc_t1[3]["score"], sc_t1[2]["score"])

        # 4) T2 场景（4号体能单提灯 vs 5号运控单核心暴击 SSR，同面板同材）：单提灯仍让位于单暴击卡
        cmd_t2_lamp = _make_cmd(
            4, gains={104: 20, 103: 6}, ps=-20, sup_count=1,
            sup_cards=[{"card_id": 1, "val": 0}], currency_tbl={23: 12},
        )
        cmd_t2_crit = _make_cmd(
            5, gains={105: 20, 101: 6}, ps=-20, sup_count=1,
            sup_cards=[{"card_id": 2, "val": 0}], currency_tbl={23: 12},
        )
        sc_t2 = {x["idx"]: x for x in ev.score_training_turn(st_ch6, [cmd_t2_lamp, cmd_t2_crit], strat)}
        self.assertGreater(sc_t2[5]["score"], sc_t2[4]["score"])

        # 5) 普通模式 ch7 保持温和斜率（0->13 远低于大师 ch6），且商店流 ch7 零漂移
        st_ch7 = dict(st_ch6, chapter_cfg_id=7)
        ev_ch7_0, _ = ev._eval_single_card_trammel_gain_ev(11010, 0, 13, 26, st_ch7, w, strategy=strat)
        self.assertLess(ev_ch7_0, 7.0)
        store_strat = ev.load_strategy("store_flow")
        gacha_strat = ev.load_strategy("gacha_flow")
        ev_ch7_st, _ = ev._eval_single_card_trammel_gain_ev(
            11010, 0, 13, 26, st_ch7, store_strat["weights"], strategy=store_strat
        )
        self.assertAlmostEqual(ev_ch7_st, ev_ch7_0, places=1)

        # 6) 2026-12-27 校准：大师 ch6 商店流同步享有 1.30× 小灯熟度系数（gacha 1.35 > store 1.30 > training 1.00）
        ev_st_100, tag_st_100 = ev._eval_single_card_trammel_gain_ev(
            11010, 90, 10, 20, st_ch6, store_strat["weights"], strategy=store_strat
        )
        ev_tr_100, _ = ev._eval_single_card_trammel_gain_ev(
            11010, 90, 10, 20, st_ch6, w, strategy=strat
        )
        ev_ga_100, _ = ev._eval_single_card_trammel_gain_ev(
            11010, 90, 10, 20, st_ch6, gacha_strat["weights"], strategy=gacha_strat
        )
        self.assertEqual(tag_st_100, "灯➔100")
        self.assertAlmostEqual(ev_st_100, round(ev_tr_100 * 1.30, 1), delta=0.2)
        self.assertGreater(ev_st_100, ev_tr_100 * 1.28)
        self.assertLess(ev_st_100, ev_ga_100)

    def test_diner_lv3_friday_rush_bonus_and_passive_sat_allowance(self):
        strat = _base_strategy()
        # 1) 餐车 Lv.2 -> Lv.3：W1 周五 (exp_r=5) 压线次日周六多吃一期 +30 金，显著高于 W2 周一 (exp_r=8) 且高于 W1 周四 (exp_r=4)
        base_diner = dict(
            chapter_cfg_id=6, temperature=-18, gold=120,
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 0, 22: 10, 23: 0},
        )
        cmd_up_diner = _make_cmd(1, currency_tbl={22: 12})
        r_thu = ev.calc_blizzard_building_material_ev(cmd_up_diner, _make_blizzard_state(exp_round=4, round=4, **base_diner), strat)
        r_fri = ev.calc_blizzard_building_material_ev(cmd_up_diner, _make_blizzard_state(exp_round=5, round=5, **base_diner), strat)
        r_mon = ev.calc_blizzard_building_material_ev(cmd_up_diner, _make_blizzard_state(exp_round=8, round=6, **base_diner), strat)
        self.assertIn((22, 3), r_fri["immediate_ups"])
        # 本训贡献 12/20 材 (归属系数 0.78)，周五压线多吃明天 R6 一期 +30 金净增约 +7.8 EV
        self.assertGreater(r_fri["ev"], r_mon["ev"] + 6.5)
        self.assertGreater(r_fri["ev"], r_thu["ev"])

        # 2) _get_passive_sat_allowance 接入雪原餐车 Lv.3 +30 金（双路兼容，Lv.4~10 不加码，ch5 严格零漂移）
        st_d2 = _make_blizzard_state(chapter_cfg_id=6, building_levels_by_mat={21: 2, 22: 2, 23: 2})
        st_d3 = _make_blizzard_state(chapter_cfg_id=6, building_levels_by_mat={21: 2, 22: 3, 23: 2})
        st_d7 = _make_blizzard_state(chapter_cfg_id=6, building_levels_by_mat={21: 2, 22: 7, 23: 2})
        st_d3_state = _make_blizzard_state(chapter_cfg_id=6, building_levels_by_mat={21: 0, 22: 0, 23: 0}, active_states={9910303})
        self.assertEqual(ev._get_passive_sat_allowance(st_d2, strategy=strat), 0.0)
        self.assertEqual(ev._get_passive_sat_allowance(st_d3, strategy=strat), 30.0)
        self.assertEqual(ev._get_passive_sat_allowance(st_d7, strategy=strat), 30.0)
        self.assertEqual(ev._get_passive_sat_allowance(st_d3_state, strategy=strat), 30.0)
        # 叠加 state_id=502 (+140) -> 170.0
        self.assertEqual(ev._get_passive_sat_allowance(dict(st_d3, active_states={502}), strategy=strat), 170.0)
        # 老剧本 ch5 零漂移
        st_ch5 = _make_blizzard_state(chapter_cfg_id=5, season_id=1, building_levels_by_mat={21: 3, 22: 5, 23: 3}, active_states={9910303})
        self.assertEqual(ev._get_passive_sat_allowance(st_ch5, strategy=strat), 0.0)

    def test_camp_lv3_friday_heal_valuation_and_sat_risk_offset_no_double_count(self):
        strat = _base_strategy()
        # 1) 营舍 Lv.2 -> Lv.3：W1 周五 (exp_r=5) 当晚即触发第 1 期 +20 体（共 6 期），显著高于 W2 周一 (exp_r=8, 剩 5 期)
        base_camp = dict(
            chapter_cfg_id=6, temperature=-18, ps=85,
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 10, 22: 0, 23: 0},
        )
        cmd_up_camp = _make_cmd(1, currency_tbl={21: 12})
        r_fri = ev.calc_blizzard_building_material_ev(cmd_up_camp, _make_blizzard_state(exp_round=5, round=5, **base_camp), strat)
        r_mon = ev.calc_blizzard_building_material_ev(cmd_up_camp, _make_blizzard_state(exp_round=8, round=6, **base_camp), strat)
        self.assertIn((21, 3), r_fri["immediate_ups"])
        self.assertGreater(r_fri["ev"], r_mon["ev"] + 8.0)

        # 2) 周五百目鬼 (1013 1★)：ps=54 训 -20体 ➔ 训末 34体 (<49体)
        dm_base = dict(
            chapter_cfg_id=6, exp_round=12, round=9, ps=54, temperature=-15,
            main_char_id=1004, teammate_char_ids=[1013, 1011, 1021, 1031],
            char_talents={1013: {10131: 5}},  # 1★ 百目鬼，不可推迟至周日
        )
        cmd_plain = _make_cmd(1, gains={101: 35, 102: 12}, ps=-20, currency_tbl={23: 10})
        # 营舍 Lv.2 且本训不升营舍 -> 正常触发周六加训低体风险
        st_c2 = _make_blizzard_state(**dm_base, building_levels_by_mat={21: 2, 22: 2, 23: 2}, building_materials={21: 0, 22: 0, 23: 0})
        sc_c2 = next(x for x in ev.score_training_turn(st_c2, [cmd_plain], strat) if x["idx"] == 1)
        self.assertGreater(sc_c2["sat_risk_ev"], 20.0)

        # 营舍 Lv.3 已解锁 -> 周五晚自动回 +20 体 (34+20=54 >= 49)，彻底解除虚假低体险！
        st_c3 = _make_blizzard_state(**dm_base, building_levels_by_mat={21: 3, 22: 2, 23: 2}, building_materials={21: 0, 22: 0, 23: 0})
        ctx_c3 = ev.get_upcoming_schedule_context(st_c3, strategy=strat)
        self.assertEqual(ctx_c3["friday_night_camp_heal"], 20)
        self.assertEqual(ctx_c3["weekday_next_turn_heal"], 0)
        sc_c3 = next(x for x in ev.score_training_turn(st_c3, [cmd_plain], strat) if x["idx"] == 1)
        self.assertEqual(sc_c3["sat_risk_ev"], 0.0)

        # 营舍 Lv.2 但本训刚好令营舍当场升至 Lv.3 -> 当晚同步抵扣 +20 体，解除低体险！
        st_c2_edge = _make_blizzard_state(**dm_base, building_levels_by_mat={21: 2, 22: 2, 23: 2}, building_materials={21: 12, 22: 0, 23: 0})
        cmd_hit_lv3 = _make_cmd(1, gains={101: 35, 102: 12}, ps=-20, currency_tbl={21: 10})
        sc_hit_lv3 = next(x for x in ev.score_training_turn(st_c2_edge, [cmd_hit_lv3], strat) if x["idx"] == 1)
        self.assertEqual(sc_hit_lv3["sat_risk_ev"], 0.0)

        # 3) 防双计校验：周五高体 ps=115 且已解锁营舍 Lv.3 时，平时休息 (+75体) 不把今晚白给的 20 体重复算进休息净增益
        st_c3_hi = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=12, round=9, ps=115, temperature=-15,
            building_levels_by_mat={21: 3, 22: 2, 23: 2},
        )
        st_c2_hi = dict(st_c3_hi, building_levels_by_mat={21: 2, 22: 2, 23: 2})
        rest_c3 = next(x for x in ev.score_training_turn(st_c3_hi, [_make_cmd(1)], strat) if x["idx"] == 0)
        rest_c2 = next(x for x in ev.score_training_turn(st_c2_hi, [_make_cmd(1)], strat) if x["idx"] == 0)
        self.assertLess(rest_c3["score"], rest_c2["score"])

    def test_diner_lv6_rewards_court_steps_camp10_zero_and_cross_building_links(self):
        strat = _base_strategy()
        strat_g = ev.load_strategy("gacha_flow")

        # 1) 餐车 Lv.5 -> Lv.6：直给 60 金 (+3★ 100 金) 且强化 >=100 级激活跨建筑训练主属性 +10% (9958618)
        st_d6_e80 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=18, round=13, temperature=-15, gold=100,
            season_enhance_total_lv=80, lamp_awake_level=3,
            building_levels_by_mat={21: 4, 22: 5, 23: 4},
            building_materials={21: 0, 22: 30, 23: 0},
        )
        st_d6_e100 = dict(st_d6_e80, season_enhance_total_lv=100)
        cmd_d6 = _make_cmd(1, currency_tbl={22: 12})
        r_d6_80 = ev.calc_blizzard_building_material_ev(cmd_d6, st_d6_e80, strat)
        r_d6_100 = ev.calc_blizzard_building_material_ev(cmd_d6, st_d6_e100, strat)
        self.assertIn((22, 6), r_d6_100["immediate_ups"])
        # 本训实际补缺 8/38 材 (守恒归属 21.1% + 溢出 4/48)，不再虚增 0.45 抢功底数（ch6 W3 留金对齐 W4 雪灯祭后约 36.6，仍远低于旧版 ~60 通胀）
        self.assertGreater(r_d6_80["ev"], 15.0)
        self.assertLess(r_d6_80["ev"], 40.0)
        self.assertGreater(r_d6_100["ev"], r_d6_80["ev"] + 7.0)

        # 2) 球场 Lv.6 (100 级扭蛋/小游戏 +10% PPA) 与营舍 Lv.6 (100 级商店 +10% PPA) & 球场 Lv.9 (390 级商店 +10% PPA)
        st_c6_80 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, temperature=-15, season_enhance_total_lv=80,
            building_levels_by_mat={21: 5, 22: 5, 23: 5},
            building_materials={21: 30, 22: 0, 23: 30},
        )
        st_c6_100 = dict(st_c6_80, season_enhance_total_lv=100)
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 12}), st_c6_100, strat_g)["ev"],
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 12}), st_c6_80, strat_g)["ev"] + 8.0,
        )
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 12}), st_c6_100, strat)["ev"],
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 12}), st_c6_80, strat)["ev"] + 3.5,
        )
        st_c9_300 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=30, round=21, temperature=-15, season_enhance_total_lv=300,
            building_levels_by_mat={21: 8, 22: 7, 23: 8},
            building_materials={21: 0, 22: 0, 23: 65},
        )
        st_c9_390 = dict(st_c9_300, season_enhance_total_lv=390)
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 12}), st_c9_390, strat)["ev"],
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 12}), st_c9_300, strat)["ev"] + 1.5,
        )

        # 3) 球场真实跳档：Lv.0->1 (+10%主) > Lv.1->2 (+5%副)
        st_court_0 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=2, round=2, temperature=-30,
            building_levels_by_mat={21: 0, 22: 0, 23: 0}, building_materials={21: 0, 22: 0, 23: 0},
        )
        st_court_1 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=2, round=2, temperature=-30,
            building_levels_by_mat={21: 0, 22: 0, 23: 1}, building_materials={21: 0, 22: 0, 23: 5},
        )
        r_lv1 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 10}), st_court_0, strat)
        r_lv2 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 10}), st_court_1, strat)
        self.assertGreater(r_lv1["ev"], r_lv2["ev"] + 15.0)

        # 4) 营舍 camp_ch6[10] = {} 实机 0 直接属性（刚好 75+10=85 材 0 溢出，高低属性下完全相等且远低于错回落 18 属性！）
        st_camp9_lo = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=38, round=25, temperature=-15,
            props={k: 600 for k in range(101, 107)},
            building_levels_by_mat={21: 9, 22: 6, 23: 6},
            building_materials={21: 75, 22: 0, 23: 0},
        )
        st_camp9_hi = dict(st_camp9_lo, props={k: 1400 for k in range(101, 107)})
        r_c10_lo = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 10}), st_camp9_lo, strat)
        r_c10_hi = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 10}), st_camp9_hi, strat)
        self.assertIn((21, 10), r_c10_lo["immediate_ups"])
        self.assertAlmostEqual(r_c10_lo["ev"], r_c10_hi["ev"], places=2)
        self.assertLess(r_c10_lo["ev"], 4.0)

    def test_building_conservative_attribution_no_overflow_double_count_and_deadline_dp(self):
        """2026-12-26 实机 W4D3 回归：
        1) 消除「存量白嫖 + 溢出双计」：餐车 34/38 差 4 材收尾给 22 材时，只按 4/38 归属 Lv.6 + 18/48 归属 Lv.7，
           不再把迟早必拿的一次性 160 金虚算成 ~92 EV 压平金爆+小灯投射；
        2) 全生命周期守恒：拆成 20+14+4 材三刀之和贴近单次 38 材整级价值，不出现 140%+ 通胀；
        3) 截止日窗口 ΔP(K) 单调梯度：餐车 Lv.3 / 营舍 Lv.3 严格满足 周五 > 周四 > 周三 > 下周一；
        4) 周四蓄水防周五一刀不够：周四差 24 材蓄 14 材压入单刀射程，显著高于周一无紧迫感同缺口蓄水；
        5) 整局末班车防错过：W6 周五不点必失 160 金的 EV 远高于 W4 周三必升局。"""
        strat = _base_strategy()

        # 1) 复现 2026-12-26 W4D3 (exp_r=24)：餐车 34/38 (+22材) vs 营舍 22/48 (+30材) + 球场 17/48 (+15材) + 小灯
        st_w4d3 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=24, round=19, temperature=-12, gold=142,
            season_enhance_total_lv=40, lamp_awake_level=3,
            building_levels_by_mat={21: 6, 22: 5, 23: 6},
            building_materials={21: 22, 22: 34, 23: 17},
        )
        b_shoot = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, has_xiaodeng=True, sup_count=2, currency_tbl={21: 26}, npc_currency_tbl={21: 4, 23: 15}),
            st_w4d3, strat,
        )
        b_drib = ev.calc_blizzard_building_material_ev(
            _make_cmd(5, has_xiaodeng=False, sup_count=1, currency_tbl={22: 22}),
            st_w4d3, strat,
        )
        self.assertGreater(b_shoot["ev"], b_drib["ev"] + 8.0)
        self.assertLess(b_drib["ev"], 32.0)

        # 2) 全生命周期守恒性：W4D3 餐车 0->20->34->38 三刀加总不应远超整级 0->38 单刀价值
        st_d5_0 = dict(st_w4d3, building_materials={21: 22, 22: 0, 23: 17})
        st_d5_20 = dict(st_w4d3, building_materials={21: 22, 22: 20, 23: 17})
        st_d5_34 = dict(st_w4d3, building_materials={21: 22, 22: 34, 23: 17})
        ev_one_shot = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 38}), st_d5_0, strat)["ev"]
        ev_split_sum = (
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 20}), st_d5_0, strat)["ev"]
            + ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 14}), st_d5_20, strat)["ev"]
            + ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 4}), st_d5_34, strat)["ev"]
        )
        self.assertLessEqual(ev_split_sum, ev_one_shot * 1.10)
        self.assertGreaterEqual(ev_split_sum, ev_one_shot * 0.85)

        # 3) 截止日窗口 ΔP(K) 梯度：餐车 Lv.2->3 差 10 材，周五 (K=0) > 周四 (K=1) > 周三 (K=2) > 下周一 (错过 R6)
        base_lv2 = dict(
            chapter_cfg_id=6, temperature=-18, gold=120,
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 0, 22: 10, 23: 0},
        )
        cmd_d3 = _make_cmd(1, currency_tbl={22: 10})
        e_wed = ev.calc_blizzard_building_material_ev(cmd_d3, _make_blizzard_state(exp_round=3, round=3, **base_lv2), strat)["ev"]
        e_thu = ev.calc_blizzard_building_material_ev(cmd_d3, _make_blizzard_state(exp_round=4, round=4, **base_lv2), strat)["ev"]
        e_fri = ev.calc_blizzard_building_material_ev(cmd_d3, _make_blizzard_state(exp_round=5, round=5, **base_lv2), strat)["ev"]
        e_mon = ev.calc_blizzard_building_material_ev(cmd_d3, _make_blizzard_state(exp_round=8, round=6, **base_lv2), strat)["ev"]
        self.assertGreater(e_fri, e_thu + 5.0)
        self.assertGreater(e_thu, e_wed + 2.0)
        self.assertGreater(e_wed, e_mon)

        # 4) 周四蓄水防周五一刀不够：0/20 先蓄 12 材 (缺口 20->8，把周五单刀概率显著拉升)
        #    周四 (K=1) 蓄水 ΔP 严格高于周一 (K=4)，且大幅高于周五当天已来不及升 Lv.3 的同量蓄水 (K=0, ΔP=0)
        base_res = dict(
            chapter_cfg_id=6, temperature=-18, gold=120,
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 0, 22: 0, 23: 0},
        )
        cmd_res = _make_cmd(1, currency_tbl={22: 12})
        res_thu = ev.calc_blizzard_building_material_ev(cmd_res, _make_blizzard_state(exp_round=4, round=4, **base_res), strat)["ev"]
        res_mon = ev.calc_blizzard_building_material_ev(cmd_res, _make_blizzard_state(exp_round=1, round=1, **base_res), strat)["ev"]
        res_fri_miss = ev.calc_blizzard_building_material_ev(cmd_res, _make_blizzard_state(exp_round=5, round=5, **base_res), strat)["ev"]
        self.assertGreater(res_thu, res_mon)
        self.assertGreater(res_thu, res_fri_miss + 4.0)

        # 5) 整局末班车防错过：同样差 16 材升餐车 Lv.6 (160 金)，ch6 真正最后一平日 (exp_r=46, rem_wd_after=0, p_miss=1.0)
        #    远高于 W6 周五 (exp_r=40, rem_wd_after=2) 与 W4 周三 (exp_r=24, rem_wd_after=13)
        st_mid = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=24, round=19, temperature=-12, gold=142,
            season_enhance_total_lv=40, lamp_awake_level=3,
            building_levels_by_mat={21: 6, 22: 5, 23: 6},
            building_materials={21: 0, 22: 22, 23: 0},
        )
        st_w6_fri = dict(st_mid, exp_round=40, round=29)
        st_last = dict(st_mid, exp_round=46, round=33)
        cmd_16 = _make_cmd(1, currency_tbl={22: 16})
        e_mid = ev.calc_blizzard_building_material_ev(cmd_16, st_mid, strat)["ev"]
        e_w6_fri = ev.calc_blizzard_building_material_ev(cmd_16, st_w6_fri, strat)["ev"]
        e_last = ev.calc_blizzard_building_material_ev(cmd_16, st_last, strat)["ev"]
        # 2026-12-26 实机日志证实餐车 Lv.6 在 tlv=20 即自带 9958618 (+10% 训主)，
        # W4/W6 尚有 13/2 训收益而 W7 末训 (exp_r=46) 仅吃 160 金与终店 PPA，但末班车挽损仍大幅反超 (+15 EV 以上)
        self.assertGreater(e_last, e_w6_fri + 15.0)
        self.assertGreater(e_last, e_mid + 15.0)

    def test_weekend_non_store_archetype_multi_qty_stat_buy_once(self):
        """2026-12-25 实机回归：雪原大师 R28 周日均衡流（547金、货架 31013 专属饮料++×2），
        全流派周末背包均按库存拆件，买前一次报清 count=2（买×2），绝不再出现买 1 瓶后又冒出第 2 瓶。"""
        import hud_badges as hb
        strat = ev.load_strategy()
        self.assertNotEqual(strat.get("archetype"), "store")
        base_props = {101: 1250, 102: 1449, 103: 1335, 104: 1250, 105: 1250, 106: 1250}
        st_before = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=28,
            round=20,
            round_type=2,
            weekend_day=2,
            ps=124,
            ps_max=130,
            gold=547,
            props=base_props,
            store_ppa={0: 5, 1: 5, 2: 20, 3: 20, 4: 20, 5: 20},
            normal_store_buy_cnt=4,
            store_items=[
                {"id": 31013, "num": 2, "price": 130},
            ],
        )
        adv_before = ev.evaluate_weekend_and_shop(st_before, strategy=strat)
        buys_before = [b for b in (adv_before.get("recommended_shop_buys") or []) if int(b.get("id", 0)) == 31013]
        self.assertEqual(len(buys_before), 1)
        self.assertEqual(buys_before[0]["count"], 2, f"547金应一次报清2瓶31013: {adv_before.get('recommended_shop_buys')}")

        specs_b, top_b = hb.build_badges_for_mode("store", st_before, last_wk_adv=adv_before, strategy=strat)
        cl_b = [(sp["left"], sp["right"]) for sp in specs_b if sp.get("row_group") == "store_checklist"]
        self.assertEqual(top_b, "商店｜先买①专属饮料++ · 共2件")
        self.assertIn(("①买×2", "专属饮料++ · 130金"), cl_b)

        # 买完第 1 瓶后（417金、库存剩 1、触发 31222 买5赠礼）应平滑递减为 0金速领 + 买 1 瓶
        st_after1 = dict(
            st_before,
            gold=417,
            normal_store_buy_cnt=5,
            props={101: 1250, 102: 1467, 103: 1353, 104: 1250, 105: 1250, 106: 1250},
            store_items=[
                {"id": 31013, "num": 1, "price": 130},
                {"id": 31222, "num": 1, "price": 0},
            ],
        )
        adv_after1 = ev.evaluate_weekend_and_shop(st_after1, strategy=strat)
        specs_a1, _ = hb.build_badges_for_mode("store", st_after1, last_wk_adv=adv_after1, strategy=strat)
        cl_a1 = [(sp["left"], sp["right"]) for sp in specs_a1 if sp.get("row_group") == "store_checklist"]
        self.assertEqual(cl_a1, [("①0金·速领", "买5赠礼"), ("②买", "专属饮料++ · 130金")])

    def test_blizzard_all_archetypes_low_synergy_rest_and_potion_stat_ev_1200(self):
        """2026-12-26 守卫：
        1) 四流派雪原 W2 低顺局：ps=65 (0% 失败) 全部严禁推休息，ps=40 (高危失败) 全部正常推休息；
        2) estimate_potion_stat_ev 传 strategy 时按 calc_stat_gain_ev 1200 分段加权，strategy=None 维持裸当量。
        """
        import json
        strat_names = ("training_flow", "store_flow", "gacha_flow", "minigame_flow")
        strats = {}
        for sname in strat_names:
            with open(os.path.join(PROJECT_ROOT, "strategies", f"{sname}.json"), encoding="utf-8") as f:
                strats[sname] = json.load(f)

        # 1) 雪原 W2 (exp_r=10, 低顺无彩无经理、仅常规基础面板 +12 建材)
        base_st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=10,
            round=7,
            round_type=1,
            ps=65,
            ps_max=130,
            gold=220,
            temperature=-5,
            building_levels_by_mat={21: 1, 22: 1, 23: 1},
            building_materials={21: 6, 22: 6, 23: 6},
            props={k: 450 for k in range(101, 107)},
            prop_max={k: 1800 for k in range(101, 107)},
            has_lamp=True,
            lamp_trammel=80,
            lamp_awake_level=3,
        )
        # building_materials=6 + currency_tbl=12 >= 15 在实机必触发 Lv.1->2 升温 (+4°C)，
        # 与 calc_blizzard_weekday_rest_material_ev 自动合成的 +4°C 保持物理对称
        cmds_65 = [
            _make_cmd(1, gains={101: 22, 105: 7}, mate_ids=[1045], mate_count=1, ps=-24, fail_rate=0, preview_temperature=4, currency_tbl={21: 12}),
            _make_cmd(2, gains={102: 20, 106: 6}, ps=-22, fail_rate=0, preview_temperature=4, currency_tbl={22: 12}),
            _make_cmd(3, gains={103: 18, 101: 6}, ps=-22, fail_rate=0, preview_temperature=4, currency_tbl={23: 12}),
            _make_cmd(4, gains={104: 18, 102: 6}, ps=-22, fail_rate=0, preview_temperature=4, currency_tbl={21: 12}),
            _make_cmd(5, gains={105: 18, 103: 6}, ps=-22, fail_rate=0, preview_temperature=4, currency_tbl={22: 12}),
            _make_cmd(6, gains={106: 14, 104: 5}, ps=4, fail_rate=0, preview_temperature=4, currency_tbl={23: 12}),
        ]
        cmds_40 = [
            _make_cmd(1, gains={101: 22, 105: 7}, mate_ids=[1045], mate_count=1, ps=-24, fail_rate=25, currency_tbl={21: 12}),
            _make_cmd(2, gains={102: 20, 106: 6}, ps=-22, fail_rate=25, currency_tbl={22: 12}),
            _make_cmd(3, gains={103: 18, 101: 6}, ps=-22, fail_rate=25, currency_tbl={23: 12}),
            _make_cmd(4, gains={104: 18, 102: 6}, ps=-22, fail_rate=25, currency_tbl={21: 12}),
            _make_cmd(5, gains={105: 18, 103: 6}, ps=-22, fail_rate=25, currency_tbl={22: 12}),
            _make_cmd(6, gains={106: 14, 104: 5}, ps=4, fail_rate=0, currency_tbl={23: 12}),
        ]
        for sname in strat_names:
            st_65 = dict(base_st, ps=65)
            scored_65 = ev.score_training_turn(st_65, cmds_65, strats[sname])
            self.assertNotEqual(
                scored_65[0]["idx"],
                0,
                f"{sname} 在雪原 W2 ps=65 (0%失败) 不得误推休息: top={scored_65[:2]}",
            )
            st_40 = dict(base_st, ps=40)
            scored_40 = ev.score_training_turn(st_40, cmds_40, strats[sname])
            self.assertEqual(
                scored_40[0]["idx"],
                0,
                f"{sname} 在雪原 W2 ps=40 (高危失败) 应正常推休息: top={scored_40[:2]}",
            )

        # 2) estimate_potion_stat_ev 1200 分段加权校验（strategy=None 维持裸当量 45.0 / 33.0 / 0.0）
        st_ppa = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=28,
            round=19,
            store_ppa={2: 20, 3: 50},
            prop_max={k: 2200 for k in range(101, 107)},
        )
        meta_200 = ev._get_store_item_meta(31200, st_ppa)
        rec_ids = set(ev.get_char_rec_stats(st_ppa))
        st_under = dict(
            st_ppa,
            props={k: (700 if k in rec_ids else 1800) for k in range(101, 107)},
            prop_max={k: (2200 if k in rec_ids else 1800) for k in range(101, 107)},
        )
        st_over = dict(
            st_ppa,
            props={k: (1350 if k in rec_ids else 1800) for k in range(101, 107)},
            prop_max={k: (2200 if k in rec_ids else 1800) for k in range(101, 107)},
        )
        st_full = dict(
            st_ppa,
            props={k: (1800 if k in rec_ids else 900) for k in range(101, 107)},
            prop_max={k: (1800 if k in rec_ids else 2200) for k in range(101, 107)},
        )
        st_10 = dict(st_under, store_ppa={2: 10, 3: 10})
        # strategy=None 严格维持裸当量 45.0 / 33.0 / 0.0
        self.assertEqual(ev.estimate_potion_stat_ev(meta_200, st_under), 45.0)
        self.assertEqual(ev.estimate_potion_stat_ev(meta_200, st_10), 33.0)
        self.assertEqual(ev.estimate_potion_stat_ev(meta_200, st_full), 0.0)
        # strategy!=None：未超 1200（终局难破 1200）按 1200 分段加权严格高于裸当量 45.0；已超 1200 折半锚定 45.0（不重复折半）
        ev_under = ev.estimate_potion_stat_ev(meta_200, st_under, strategy=strats["store_flow"])
        ev_over = ev.estimate_potion_stat_ev(meta_200, st_over, strategy=strats["store_flow"])
        ev_full = ev.estimate_potion_stat_ev(meta_200, st_full, strategy=strats["store_flow"])
        self.assertGreater(ev_under, 45.0)
        self.assertGreater(ev_under, ev_over)
        self.assertAlmostEqual(ev_over, 45.0, places=1)
        self.assertEqual(ev_full, 0.0)


class TestBlizzardStoreFlowThreeCalibrations(unittest.TestCase):
    """2026-12-26 雪原商店流实机校准回归：实锤原名、0金回体药防溢体限购、吃PPA属性货延后至刷店前夜。"""

    def _make_top_store_state(self, **kw) -> dict:
        base = dict(
            chapter_cfg_id=6,
            exp_round=3,
            round=3,
            round_type=1,
            ps=107,
            ps_max=130,
            gold=320,
            main_char_id=1045,
            teammate_char_ids=[1038, 1011, 1019, 1041],
            char_talents={
                1045: {104501: 7, 10451: 1, 10452: 1},
                1038: {103801: 7, 10381: 1, 10382: 1},
                1011: {101101: 7, 10111: 1, 10112: 1},
                1019: {101901: 7, 10191: 1, 10192: 1},
                1041: {104101: 7, 10411: 1, 10412: 1},
            },
            building_levels_by_mat={21: 1, 22: 1, 23: 1},
            store_ppa={1: 0, 2: 0, 3: 0},
            props={k: 500 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            store_items=[],
        )
        base.update(kw)
        return _make_blizzard_state(**base)

    def test_verified_names_shirakami_and_ou_ran_drink(self):
        # 1) 偶然饮料系列仅更新雪原 31015..31017，不误改老剧本 1041
        self.assertEqual(ev.BLIZZARD_STORE_ITEM_CATALOG[31015]["name"], "偶然饮料")
        self.assertEqual(ev.BLIZZARD_STORE_ITEM_CATALOG[31016]["name"], "偶然饮料+")
        self.assertEqual(ev.BLIZZARD_STORE_ITEM_CATALOG[31017]["name"], "偶然饮料++")
        self.assertEqual(ev.STORE_ITEM_CATALOG[1041]["name"], "随机属性饮")

        # 2) 白神 0★ 实锤原名与未确认组零猜测兜底
        self.assertEqual(ev.resolve_shirakami_store_item_name(30001, 0), "白神的训练手册")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30007, 0), "白神的训练手册")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30015, 0), "白神的馈赠")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30021, 0), "白神的馈赠")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30029, 0), "白神的笔记")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30035, 0), "白神的笔记")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30043, 0), "白神特制饮料")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30049, 0), "白神特制饮料")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30057, 0), "白神超强力商品")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30088, 0), "白神超强力商品")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30021, 30), "白神超强力商品")

        # 3) 30021 白神的馈赠吃「物超所值！」eff66：雪原每周初（含 W1 平日/W1 周末/常规平日、即便餐车 Lv9）延后至刷店前最后窗口与其他道具同买；
        #    到达刷店前夜（R09/W2~W6 周末/R44/决赛清仓/买单末日）立刻解除延后，且进店/决赛清仓仍排首项先领钱
        gift_it = {"id": 30021, "num": 1, "price": 0}
        st_w1 = self._make_top_store_state(
            exp_round=1,
            round=1,
            ps=130,
            store_items=[gift_it],
        )
        self.assertTrue(ev.is_blizzard_deferred_free_gift(gift_it, st_w1))
        self.assertEqual(ev.extract_weekday_shop_items(st_w1), [])

        st_w3_diner9 = self._make_top_store_state(
            exp_round=16,
            round=12,
            ps=130,
            building_levels_by_mat={21: 5, 22: 9, 23: 5},
            store_items=[gift_it],
        )
        self.assertTrue(ev.is_blizzard_deferred_free_gift(gift_it, st_w3_diner9))

        st_r09_g = self._make_top_store_state(
            exp_round=9,
            round=9,
            ps=130,
            store_items=[gift_it],
        )
        self.assertFalse(ev.is_blizzard_deferred_free_gift(gift_it, st_r09_g))
        wd_items_r09 = ev.extract_weekday_shop_items(st_r09_g)
        self.assertEqual(len(wd_items_r09), 1)
        self.assertEqual(wd_items_r09[0]["name"], "白神的馈赠")

        st_final = self._make_top_store_state(
            exp_round=49,
            round=34,
            round_type=3,
            gold=60,
            store_items=[
                gift_it,
                {"id": 31019, "num": 1, "price": 60},
            ],
        )
        self.assertFalse(ev.is_blizzard_deferred_free_gift(gift_it, st_final))
        plan_f = ev.plan_final_match_shop_clearance(st_final)
        self.assertEqual(plan_f["items"][0]["name"], "白神的馈赠")
        self.assertEqual(plan_f["items"][0]["kind"], "free_urgent")

    def test_zero_gold_pure_stamina_overflow_guard_and_qty_cap(self):
        import json
        import hud_badges as hb

        with open(os.path.join(PROJECT_ROOT, "strategies", "store_flow.json"), encoding="utf-8") as f:
            store_strat = json.load(f)

        pot_it = {"id": 31000, "num": 2, "price": 0, "orig_price": 30}
        shira_drink = {"id": 30049, "num": 1, "price": 0, "orig_price": 0}

        # 1) 复现 2026-12-26 实机 R15 比赛日（ps=105/130, gold=162, 岚山1041+白神1045+羽田1011+名雪1019+降旗1038）：
        #    商店次日不刷新，0 金精力饮料与白神特制饮料均不得作为无条件「0金免费领」在比赛日催买
        st_r15_match = self._make_top_store_state(
            exp_round=15,
            round=11,
            round_type=3,
            ps=105,
            gold=162,
            main_char_id=1041,
            teammate_char_ids=[1045, 1011, 1019, 1038],
            building_levels_by_mat={21: 5, 22: 6, 23: 3},
            store_items=[
                {"id": 31112, "num": 2, "price": 15, "orig_price": 45},
                shira_drink,
                {"id": 31070, "num": 1, "price": 20, "orig_price": 50},
                {"id": 31044, "num": 1, "price": 80, "orig_price": 110},
                {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
                {"id": 31016, "num": 2, "price": 20, "orig_price": 50},
                {"id": 31124, "num": 2, "price": 15, "orig_price": 45},
                pot_it,
            ],
        )
        self.assertFalse(ev.is_recommended_free_store_item(pot_it, st_r15_match))
        self.assertFalse(ev.is_recommended_free_store_item(shira_drink, st_r15_match))
        self.assertEqual(ev.calc_recommended_free_store_qty(pot_it, st_r15_match), 0)
        self.assertEqual(ev.extract_weekday_shop_items(st_r15_match, strategy=store_strat), [])
        self.assertEqual(ev.extract_weekday_shop_badge(st_r15_match, strategy=store_strat), "")
        import live_coach as _lc  # noqa: F401  确保 hud_badges 注册引擎回调

        specs_mr, trough_mr = hb.build_badges_for_mode(
            "match_ready",
            st_r15_match,
            hud_config={"recommendations": {"shop": True}},
            strategy=store_strat,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
        )
        self.assertFalse(any(s.get("left") == "商店" for s in specs_mr), f"比赛日不应催领0金精力饮料: {specs_mr}")
        self.assertNotIn("0金免费领完", trough_mr)
        self.assertTrue(any(s.get("right") == "直接开赛" for s in specs_mr))
        _, trough_r15_st = hb.build_badges_for_mode(
            "store",
            st_r15_match,
            hud_config={"recommendations": {"shop": True}},
            strategy=store_strat,
            extract_weekday_shop_items_fn=ev.extract_weekday_shop_items,
        )
        self.assertNotIn("精力饮料", trough_r15_st)

        # 2) 非刷店前夜且非买单末日（常规平日 / W1 周六 / W1 周日 / W6 周一）：
        #    0 金纯回体药（名雪 31000 与白神 30049）全部留作免费活期血库，高体/非刚需严禁催领
        for exp_r, ps_v, it_v in (
            (1, 130, pot_it),
            (2, 111, pot_it),
            (2, 107, pot_it),
            (2, 85, pot_it),
            (36, 71, shira_drink),
            (36, 60, shira_drink),
        ):
            st_idle = self._make_top_store_state(exp_round=exp_r, ps=ps_v, store_items=[it_v])
            self.assertFalse(ev.is_recommended_free_store_item(it_v, st_idle), f"R{exp_r} ps={ps_v} 不应无条件催领")
            self.assertEqual(ev.calc_recommended_free_store_qty(it_v, st_idle), 0)
            self.assertEqual(ev.extract_weekday_shop_items(st_idle), [])

        for wk_r, wk_d, ps_wk in ((6, 1, 107), (7, 2, 105)):
            st_w1_wk = self._make_top_store_state(
                exp_round=wk_r, round=wk_r, round_type=2, weekend_day=wk_d, ps=ps_wk, store_items=[pot_it]
            )
            wk_adv_w1 = ev.evaluate_weekend_and_shop(st_w1_wk, _base_strategy())
            self.assertFalse(
                any(b.get("id") == 31000 for b in (wk_adv_w1.get("recommended_shop_buys") or [])),
                f"W1 周末 R{wk_r} 商店不刷新，不应提前领0金精力饮料: {wk_adv_w1.get('recommended_shop_buys')}",
            )

        # 3) 真正低体救训（即便 gold=0 / 被底仓锁死 spendable_gold=0）：0 金精力饮料与白神特制饮料正常承接救命，
        #    且带岚山 1041 且有剩余补货槽时，优先不占补货槽的 30049 白神特制饮料而非占槽的名雪 31000
        low_cmds = [
            {"idx": 0, "name": "💤休息", "score": 65.0, "cmd": {"ps": 75, "fail_rate": 0, "total_stat_gain": 0}},
            {
                "idx": 1,
                "name": "1号·投射",
                "score": 45.0,
                "raw_zero_fail_score": 135.0,
                "cmd": {"ps": -24, "fail_rate": 42, "total_stat_gain": 90, "mate_count": 2, "mate_ids": [1011, 1019]},
            },
        ]
        st_low_0g = self._make_top_store_state(
            exp_round=16, round=12, round_type=1, ps=42, gold=0, store_items=[pot_it]
        )
        items_low_0g = ev.extract_weekday_shop_items(st_low_0g, scored_cmds=low_cmds, strategy=store_strat)
        self.assertTrue(
            any(x["id"] == 31000 and x["kind"] == "potion" and x["price"] == 0 for x in items_low_0g),
            f"0金低体救训应推荐0金精力饮料: {items_low_0g}",
        )

        st_low_both = self._make_top_store_state(
            exp_round=16,
            round=12,
            round_type=1,
            ps=42,
            gold=0,
            main_char_id=1041,
            teammate_char_ids=[1045, 1011, 1019, 1038],
            store_items=[pot_it, shira_drink],
        )
        items_low_both = ev.extract_weekday_shop_items(st_low_both, scored_cmds=low_cmds, strategy=store_strat)
        self.assertTrue(
            any(x["id"] == 30049 and x["kind"] == "potion" and x["price"] == 0 for x in items_low_both),
            f"带岚山且同有0金白神特制饮料时应优先不占补货槽的白神特制饮料: {items_low_both}",
        )

        # 4) 望月(1012)/克拉丽丝被动门槛前置买药（即便被底仓锁死 spendable_gold=0）：0 金精力饮料立刻跨线激活被动
        st_mochi_0g = self._make_top_store_state(
            exp_round=16,
            round=12,
            round_type=1,
            ps=50,
            gold=80,
            main_char_id=1012,
            teammate_char_ids=[1019, 1011, 1038, 1045],
            note_egg_bought=False,
            store_items=[pot_it],
        )
        safe_cmds = [
            {
                "idx": 1,
                "name": "1号·投射",
                "score": 110.0,
                "raw_zero_fail_score": 110.0,
                "cmd": {"ps": -20, "fail_rate": 0, "total_stat_gain": 75, "mate_count": 2, "mate_ids": [1019, 1011]},
            },
            {"idx": 0, "name": "💤休息", "score": 60.0, "cmd": {"ps": 75, "fail_rate": 0, "total_stat_gain": 0}},
        ]
        items_mochi = ev.extract_weekday_shop_items(st_mochi_0g, scored_cmds=safe_cmds, strategy=_base_strategy())
        self.assertTrue(
            any(x["id"] == 31000 and x["kind"] == "passive_pot" and x["price"] == 0 for x in items_mochi),
            f"锁底仓但有0金精力饮料时应激活望月被动线: {items_mochi}",
        )

        # 5) 刷店前夜（R09 / W6 周日 R42）与买单末日：
        # 方案 B 下 orig_price=30 的折 0 金精力饮料 (31000) 归位主求解器（eval_weekday_store_refresh_potion_buy），
        # 缺体 >= 8 正常清尾，且计入 eff66 与羽田单步防升阶溢出；0★ 白神特制饮料 (30049, orig_price=0) 仍走真免费限购门控
        st_r09_123 = self._make_top_store_state(exp_round=9, ps=123, store_items=[pot_it])
        self.assertEqual(ev.extract_weekday_shop_items(st_r09_123), [])

        st_r09_115 = self._make_top_store_state(exp_round=9, ps=115, store_items=[pot_it])
        items_r09_115 = ev.extract_weekday_shop_items(st_r09_115)
        self.assertEqual(len(items_r09_115), 1)
        self.assertEqual(items_r09_115[0]["id"], 31000)
        self.assertEqual(items_r09_115[0]["count"], 1)

        # R09 刷店前夜 ps=85 (缺45)：带 1011 羽田先推 1 瓶防升阶溢出，不带羽田推 2 瓶
        st_r09_85_upg = self._make_top_store_state(exp_round=9, ps=85, store_items=[pot_it])
        self.assertEqual(ev.extract_weekday_shop_items(st_r09_85_upg)[0]["count"], 1)
        st_r09_85_no_upg = self._make_top_store_state(
            exp_round=9, ps=85, teammate_char_ids=[1038, 1006, 1019, 1041], store_items=[pot_it]
        )
        self.assertEqual(ev.extract_weekday_shop_items(st_r09_85_no_upg)[0]["count"], 2)

        # R09 刷店前夜计入 eff66=+12%（20 -> 22 体）：ps=90 (缺40 -> 2瓶) vs ps=96 (缺34 -> 1瓶，不带羽田验证纯 qty)
        st_r09_e66_96 = self._make_top_store_state(
            exp_round=9, ps=96, store_extra_effect_pct=12, teammate_char_ids=[1038, 1006, 1019, 1041], store_items=[pot_it]
        )
        self.assertEqual(ev.extract_weekday_shop_items(st_r09_e66_96)[0]["count"], 1)
        st_r09_e66_90 = self._make_top_store_state(
            exp_round=9, ps=90, store_extra_effect_pct=12, teammate_char_ids=[1038, 1006, 1019, 1041], store_items=[pot_it]
        )
        self.assertEqual(ev.extract_weekday_shop_items(st_r09_e66_90)[0]["count"], 2)

        # W6 周日刷店前夜：30049 白神特制饮料正常清尾；决赛日 R49 不领
        st_w6_sun_100 = self._make_top_store_state(
            exp_round=42, round=29, round_type=2, weekend_day=2, ps=100, store_items=[shira_drink]
        )
        self.assertTrue(ev.is_recommended_free_store_item(shira_drink, st_w6_sun_100))
        st_final_sd = self._make_top_store_state(
            exp_round=49, round=34, round_type=3, ps=50, store_items=[shira_drink]
        )
        self.assertFalse(ev.is_recommended_free_store_item(shira_drink, st_final_sd))

        # 6) hud_badges 本地无回调兜底同步一致（含 0 金纯回体药活期血库 & 30021 白神的馈赠延后）
        from unittest import mock

        cat_blz = ev.BLIZZARD_STORE_ITEM_CATALOG
        with mock.patch.object(hb, "get_registered_hud_callback", return_value=None):
            self.assertFalse(hb._is_recommended_free_item_for_hud(pot_it, st_r15_match, cat_blz))
            self.assertFalse(hb._is_recommended_free_item_for_hud(shira_drink, st_r15_match, cat_blz))
            self.assertTrue(hb._is_recommended_free_item_for_hud(pot_it, st_r09_115, cat_blz))
            self.assertFalse(hb._is_recommended_free_item_for_hud(pot_it, st_r09_123, cat_blz))
            gift_30021 = {"id": 30021, "num": 1, "price": 0}
            self.assertTrue(hb._is_blizzard_deferred_free_gift_for_hud(gift_30021, st_r15_match, cat_blz))
            self.assertFalse(hb._is_blizzard_deferred_free_gift_for_hud(gift_30021, st_r09_115, cat_blz))

    def test_blizzard_defer_ppa_stat_items_until_refresh_eve(self):
        import json
        with open(os.path.join(PROJECT_ROOT, "strategies", "store_flow.json"), encoding="utf-8") as f:
            store_strat = json.load(f)
        # 1) 0 金吃 PPA 属性货：名雪 0 金偶然饮料 (31015)、白神的训练手册 (30007)、白神的笔记 (30035)、买5赠礼 (31222)
        ppa_free_items = [
            {"id": 31015, "num": 1, "price": 0},
            {"id": 30007, "num": 1, "price": 0},
            {"id": 30035, "num": 1, "price": 0},
            {"id": 31222, "num": 1, "price": 0},
        ]
        # W1 平日 R03 & W1 周末 R06/R07 & W2 周六 R13（跨周六➔周日不刷店）：全部静默延后
        for exp_r, rt, wday in ((3, 1, 1), (6, 2, 1), (7, 2, 2), (13, 2, 1)):
            st_d = self._make_top_store_state(
                exp_round=exp_r, round=exp_r, round_type=rt, weekend_day=wday, store_items=ppa_free_items
            )
            for it in ppa_free_items:
                self.assertTrue(
                    ev.is_blizzard_deferred_free_gift(it, st_d),
                    f"R{exp_r} 应延后吃 PPA 0金货 {it['id']}",
                )
            if rt == 1:
                self.assertEqual(ev.extract_weekday_shop_items(st_d, strategy=store_strat), [])
                self.assertNotIn("0金", ev.format_weekday_shop_tip(st_d, strategy=store_strat) or "")
            else:
                wk_d = ev.evaluate_weekend_and_shop(st_d, store_strat)
                rec_ids_d = {b["id"] for b in (wk_d.get("recommended_shop_buys") or [])}
                self.assertFalse(rec_ids_d & {31015, 30007, 30035, 31222})

        # W1 R09 刷店前夜 / W2 周日 R14 / 平日三建筑商店PPA全满(ch6: 营舍6+餐车12+球场9) / 买单末日：全部立即解除延后
        for kw_open in (
            dict(exp_round=9, round=9, round_type=1),
            dict(exp_round=14, round=10, round_type=2, weekend_day=2),
            dict(exp_round=3, round=3, round_type=1, building_levels_by_mat={21: 6, 22: 12, 23: 9}),
            dict(exp_round=3, round=3, round_type=1, active_states={377}, state_rounds={377: 1}),
        ):
            st_o = self._make_top_store_state(store_items=ppa_free_items, **kw_open)
            for it in ppa_free_items:
                self.assertFalse(
                    ev.is_blizzard_deferred_free_gift(it, st_o),
                    f"{kw_open} 应解除延后 {it['id']}",
                )

        # W2 周六即便三建筑满级，商店跨周六➔周日仍不刷新，不催周六单独跑一趟商店
        st_sat_max = self._make_top_store_state(
            exp_round=13, round=10, round_type=2, weekend_day=1,
            building_levels_by_mat={21: 6, 22: 12, 23: 9},
            store_items=ppa_free_items,
        )
        for it in ppa_free_items:
            self.assertTrue(ev.is_blizzard_deferred_free_gift(it, st_sat_max))

        # 2) 顶配商店流付费吃 PPA 属性货：W1 平日（即使 net EV 远超 16）与 W1 周末 (R06/R07) 全部延后；R09 恢复催买
        paid_ppa_items = [
            {"id": 31019, "num": 2, "price": 30},   # 名雪半价 投射秘籍
            {"id": 31201, "num": 1, "price": 100},  # 自选三明治
        ]
        st_wd_r03 = self._make_top_store_state(exp_round=3, round=3, round_type=1, gold=400, store_items=paid_ppa_items)
        self.assertIsNone(ev.eval_weekday_store_stat_buy_advice(st_wd_r03, paid_ppa_items, strategy=store_strat))

        st_wd_r09 = self._make_top_store_state(exp_round=9, round=9, round_type=1, gold=400, store_items=paid_ppa_items)
        adv_r09 = ev.eval_weekday_store_stat_buy_advice(st_wd_r09, paid_ppa_items, strategy=store_strat)
        self.assertIsNotNone(adv_r09)
        self.assertIn(adv_r09["best"]["id"], (31019, 31201))

        st_w1_sun = self._make_top_store_state(
            exp_round=7, round=7, round_type=2, weekend_day=2, gold=400, store_items=paid_ppa_items
        )
        wk_w1_sun = ev.evaluate_weekend_and_shop(st_w1_sun, store_strat)
        rec_w1_ids = {b["id"] for b in (wk_w1_sun.get("recommended_shop_buys") or [])}
        self.assertFalse(rec_w1_ids & {31019, 31201})

        # W2 周日 R14 刷店前夜恢复正常扫货
        st_w2_sun = self._make_top_store_state(
            exp_round=14, round=10, round_type=2, weekend_day=2, gold=400, store_items=paid_ppa_items
        )
        wk_w2_sun = ev.evaluate_weekend_and_shop(st_w2_sun, store_strat)
        rec_w2_ids = {b["id"] for b in (wk_w2_sun.get("recommended_shop_buys") or [])}
        self.assertTrue(bool(rec_w2_ids & {31019, 31201}))


class TestArashiyamaRestockOrderAndQuotaOptimization(unittest.TestCase):
    """2026-12-26 岚山吟子（1041）6 槽补货配额、2★ 叠层消费与大件优先购买顺序专项回归。"""

    def _store_strat(self) -> dict:
        strat = _base_strategy()
        strat["archetype"] = "store_flow"
        return strat

    def test_restock_effect_pct_and_arashiyama_profile_inference(self):
        st_base = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=36,
            round=24,
            main_char_id=1045,
            teammate_char_ids=[1041, 1011, 1038, 1019],
            store_ppa={2: 50, 3: 50},
            props={k: 800 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
            store_items=[{"id": 31204, "num": 1, "price": 130, "restock_effect_pct": 0}],
        )
        r0 = ev.calc_shop_stat_item_ev(31204, st_base, strategy=self._store_strat())
        st_stack = dict(
            st_base,
            item_restock_tbl={31204: 2},
            store_items=[{"id": 31204, "num": 1, "price": 130, "restock_effect_pct": 50}],
        )
        r2 = ev.calc_shop_stat_item_ev(31204, st_stack, strategy=self._store_strat())
        self.assertGreater(r2["real_gain"], r0["real_gain"] + 30.0)
        self.assertGreater(r2["ev"], r0["ev"] + 30.0)
        # 协议漏发 5 位心结时，根据货架 restock_effect_pct=50 自动反推 2★ 与单品上限 3 次
        prof = ev.get_arashiyama_restock_profile(st_stack)
        self.assertTrue(prof["active"])
        self.assertTrue(prof["has_hk2"])
        self.assertEqual(prof["per_item_cap"], 3)
        self.assertEqual(prof["rem_total"], 4)

        # 回归：跨期刷新商店（如 R45 毕业终店新货架全为 restock_effect_pct=0）不得让 1★/2★ 岚山失忆退化为 0★；
        # 只要本局早期通过 update_state_from_token 观测过 restock_effect_pct>=15/25，局内高水位应持久保留直至重开新局
        sm_st = esm.make_initial_state()
        sm_st["chapter_cfg_id"] = 6
        sm_st["main_char_id"] = 1021
        sm_st["teammate_char_ids"] = [1045, 1011, 1019, 1041]
        sm_st["exp_round"] = 10
        tok_obs15 = (
            "EDU_MODEL = { experience_round = 10, round_type = 1, "
            "edu_store_info = { item_restock_tbl = { [31027] = 1 }, items_data = { "
            "[1] = { edu_item_id = 31027, num = 1, edu_item_price = { [1] = 30 }, restock_item_effect_percent = 15 } "
            "} } }"
        )
        esm.update_state_from_token(sm_st, tok_obs15)
        self.assertEqual(sm_st["arashiyama_max_obs_restock_pct"], 15)
        # 模拟 R45 刷新终店：货架全换 0% 新货且 item_restock_tbl 清零
        tok_refresh = (
            "EDU_MODEL = { experience_round = 45, round_type = 1, "
            "edu_store_info = { item_restock_tbl = {}, items_data = { "
            "[1] = { edu_item_id = 31077, num = 2, edu_item_price = { [1] = 70 }, restock_item_effect_percent = 0 }, "
            "[2] = { edu_item_id = 31076, num = 2, edu_item_price = { [1] = 30 }, restock_item_effect_percent = 0 } "
            "} } }"
        )
        esm.update_state_from_token(sm_st, tok_refresh)
        self.assertEqual(sm_st["arashiyama_max_obs_restock_pct"], 15)
        prof_refreshed = ev.get_arashiyama_restock_profile(esm.clone_state_snapshot(sm_st))
        self.assertTrue(prof_refreshed["has_hk1"])
        self.assertFalse(prof_refreshed["has_hk2"])
        self.assertTrue(prof_refreshed["first_guaranteed"])
        self.assertEqual(prof_refreshed["per_item_cap"], 3)
        self.assertEqual(prof_refreshed["rem_total"], 6)
        # 重开新局（experience_round 回退至 1）必须清零高水位，避免污染下一局 0★ 岚山
        esm.update_state_from_token(sm_st, "EDU_MODEL = { experience_round = 1, round_type = 1 }")
        self.assertEqual(sm_st["arashiyama_max_obs_restock_pct"], 0)

    def test_weekday_and_weekend_prioritize_high_ev_big_item_over_cheap_and_zero_discounted_items(self):
        strat = self._store_strat()
        # 500 金充裕预算 + 岚山 0★（剩余 6 槽）：
        # 货架含：原价0真白嫖(31056)、高EV大件 自选三明治(31204, 130金)、招牌三明治(31202, 150金)、
        # 便宜随机饮(31015, 30金)、名雪折到0金的便宜货(31016 原价50 折后0金)
        shelf = [
            {"id": 31056, "num": 1, "price": 0, "orig_price": 0},
            {"id": 31016, "num": 1, "price": 0, "orig_price": 50},
            {"id": 31015, "num": 2, "price": 30, "orig_price": 30},
            {"id": 31204, "num": 1, "price": 130, "orig_price": 130},
            {"id": 31202, "num": 1, "price": 150, "orig_price": 150},
        ]
        st_wd = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=44,
            round=30,
            round_type=1,
            gold=500,
            ps=110,
            main_char_id=1045,
            teammate_char_ids=[1041, 1011, 1038, 1019],
            store_ppa={2: 40, 3: 40},
            props={k: 850 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
            item_restock_tbl={},
            store_items=shelf,
        )
        adv_wd = ev.eval_weekday_store_stat_buy_advice(st_wd, shelf, strategy=strat)
        self.assertIsNotNone(adv_wd)
        # 平日首选属性货必须是大件三明治(31204/31202)，绝不被 30 金便宜随机饮(31015)抢先
        self.assertIn(adv_wd["best"]["id"], (31204, 31202))

        wd_items = ev.extract_weekday_shop_items(st_wd, scored_cmds=[], strategy=strat)
        wd_ids = [int(x["id"]) for x in wd_items]
        # 原价 0 的真免费礼盒(31056) 不占槽最先领，随后紧跟顶级大件(31204/31202)，
        # 而原价 50 折后 0 金的小件(31016) 与 30 金小件(31015) 均压到大件之后防偷吃补货槽！
        self.assertEqual(wd_ids[0], 31056)
        self.assertIn(wd_ids[1], (31204, 31202))
        if 31016 in wd_ids:
            self.assertGreater(wd_ids.index(31016), wd_ids.index(wd_ids[1]))
        if 31015 in wd_ids:
            self.assertGreater(wd_ids.index(31015), wd_ids.index(wd_ids[1]))

        # 同场景切至 W6 周日扫货：recommended_shop_buys 同样先真白嫖(31056) → 大件(31204/31202) → 其余
        st_wk = dict(st_wd, exp_round=42, round=29, round_type=2, weekend_day=2, ps=120)
        wk_res = ev.evaluate_weekend_and_shop(st_wk, strat)
        wk_ids = [int(x["id"]) for x in (wk_res.get("recommended_shop_buys") or [])]
        self.assertGreaterEqual(len(wk_ids), 2)
        self.assertEqual(wk_ids[0], 31056)
        self.assertIn(wk_ids[1], (31204, 31202))
        if 31015 in wk_ids:
            self.assertGreater(wk_ids.index(31015), wk_ids.index(wk_ids[1]))

    def test_2star_arashiyama_locks_stacking_big_item_first_and_respects_low_budget_boundary(self):
        strat = self._store_strat()
        # 1) 2★ 岚山，31202 招牌三明治已补 1 次正在叠层 (+25%)：必须牢牢锁定第一位连点叠满 3 层
        shelf_stack = [
            {"id": 31204, "num": 1, "price": 130, "orig_price": 130, "restock_effect_pct": 0},
            {"id": 31202, "num": 1, "price": 150, "orig_price": 150, "restock_effect_pct": 25},
            {"id": 31015, "num": 2, "price": 30, "orig_price": 30, "restock_effect_pct": 0},
        ]
        st_2s = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=49,
            round=32,
            round_type=3,
            left_round=0,
            gold=500,
            main_char_id=1045,
            teammate_char_ids=[1041, 1011, 1038, 1019],
            char_talents={1041: {104101: 7, 10411: 1, 10412: 1}},
            item_restock_tbl={31202: 1},
            store_ppa={2: 40, 3: 40},
            props={k: 850 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
            store_items=shelf_stack,
        )
        clr_2s = ev.plan_final_match_shop_clearance(st_2s, strategy=strat)
        self.assertEqual(int(clr_2s["items"][0]["id"]), 31202)

        # 2) 低预算边界（只剩 170 金，买 150 金招牌三明治后买不起第 2 件 → 0 补货收益；买 60 金盲盒三明治剩 110 金可连补）
        m_big_poor = ev.calc_arashiyama_item_chain_metrics(
            31202, 150, 90.0, 170, 0.0, st_2s, is_restockable=True, stock_num=1
        )
        m_mid_poor = ev.calc_arashiyama_item_chain_metrics(
            31206, 60, 48.0, 170, 0.0, st_2s, is_restockable=True, stock_num=1
        )
        self.assertEqual(m_big_poor["expected_extra_buys"], 0.0)
        self.assertEqual(m_big_poor["per_slot_net_ev"], 0.0)
        self.assertGreater(m_mid_poor["expected_extra_buys"], 0.9)
        self.assertGreater(m_mid_poor["per_slot_net_ev"], 45.0)

        # 3) 当 6 次补货槽已耗尽（used_total == 6）时，order_items_for_arashiyama_restock 原样透传零改动
        st_full = dict(st_2s, item_restock_tbl={31202: 3, 31204: 3})
        sample_in = [
            {"id": 31015, "kind": "stat", "price": 30, "count": 1},
            {"id": 31204, "kind": "stat", "price": 130, "count": 1},
        ]
        self.assertEqual(ev.order_items_for_arashiyama_restock(sample_in, st_full, strategy=strat), sample_in)

    def test_arashiyama_non_stat_buff_slot_opp_ev_and_multi_buff_budget_guard(self):
        """2026-12-27 实盘 Store 36 回归：
        1) 带岚山(1041)且 6 补货槽未满时，31104 器材指导教程+ / 同心护符 / 特训牛奶必须扣除挤占竞品属性件的边际槽位机会成本；
           雪原商店流(Store 36: +78% PPA, 1042金, 盲盒三明治/专属饮料+/全能饮料+/秘籍满货架)下稳拦截 31104；
        2) 先填满 6/6 补货槽后（used_total == 6）或货架无足够竞品属性件时，arashi_slot_opp 严格归 0.0 不误杀零占槽窗口；
        3) 2★ 岚山（首购必补 + 25/50/75% 叠层）槽位机会成本严格高于 0★ 岚山；
        4) plan_weekday_paid_shop_items 连续评估多个持续 Buff 时必须扣减已排 Buff 预算，严防重复花同一笔金币。"""
        strat_st = ev.load_strategy("store_flow")
        strat_tr = _base_strategy()
        shelf_s36 = [
            {"id": 31008, "num": 2, "price": 80, "orig_price": 110},
            {"id": 31039, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31206, "num": 1, "price": 30, "orig_price": 60},
            {"id": 31012, "num": 1, "price": 70, "orig_price": 100},
            {"id": 31104, "num": 1, "price": 90, "orig_price": 120},
            {"id": 31031, "num": 2, "price": 30, "orig_price": 60},
        ]
        st_s36 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=36,
            round=24,
            round_type=1,
            gold=1042,
            ps=105,
            witch_burst=True,
            active_states={9903300},
            main_char_id=1011,
            teammate_char_ids=[1045, 1038, 1019, 1041],
            store_ppa={0: 58, 1: 58, 2: 78, 3: 73, 4: 73, 5: 73},
            props={101: 1638, 102: 1421, 103: 1497, 104: 1510, 105: 1465, 106: 1157},
            prop_max={k: 2000 for k in range(101, 107)},
            supactor_trammel={11010: 100, 32003: 100, 35002: 100, 16002: 65},
            item_restock_tbl={},
            store_items=shelf_s36,
        )
        scored_s36 = [{
            "idx": 1,
            "name": "1号·投射",
            "score": 140.0,
            "expected_bonus_pct": 143.0,
            "cmd": {"idx": 1, "ps": -20, "fail_rate": 0, "gold_count": 0, "rainbow_count": 1, "total_stat_gain": 78},
        }]
        meta_31104 = ev.get_store_item_meta(31104, st_s36)

        # 1) 0/6 槽时：商店流准确算出高占槽机会成本并拦截 31104，且校准后 est_ev 贴合实测 (~63 EV)
        eb_open = ev.eval_equip_boost_shop_advice(
            "equip_boost_ps", meta_31104, 90, st_s36, scored_s36, 36, 0, strategy=strat_st, item_id=31104
        )
        self.assertFalse(eb_open["recommend"])
        self.assertGreater(eb_open["arashi_slot_opp"], 20.0)
        self.assertLess(eb_open["est_ev"], 70.0)

        # 2) 6/6 槽填满且现金充裕覆盖 W7 双店后：arashi_slot_opp 严格归 0.0，零占槽窗口正常放行
        st_full = dict(st_s36, gold=1500, item_restock_tbl={31206: 2, 31012: 2, 31008: 2})
        eb_full = ev.eval_equip_boost_shop_advice(
            "equip_boost_ps", meta_31104, 90, st_full, scored_s36, 36, 0, strategy=strat_st, item_id=31104
        )
        self.assertEqual(eb_full["arashi_slot_opp"], 0.0)
        self.assertTrue(eb_full["recommend"])

        # 3) 货架无竞品属性件时 arashi_slot_opp == 0.0；2★ 岚山占槽机会成本严格高于 0★
        st_empty = dict(st_s36, store_items=[{"id": 31104, "num": 1, "price": 90, "orig_price": 120}])
        self.assertEqual(
            ev.calc_arashiyama_non_stat_slot_opp_ev(31104, 90, st_empty, strategy=strat_st, meta=meta_31104),
            0.0,
        )
        st_2s = dict(st_s36, char_talents={1041: {104101: 7, 10411: 1, 10412: 1}})
        opp_0s = ev.calc_arashiyama_non_stat_slot_opp_ev(31104, 90, st_s36, strategy=strat_st, meta=meta_31104)
        opp_2s = ev.calc_arashiyama_non_stat_slot_opp_ev(31104, 90, st_2s, strategy=strat_st, meta=meta_31104)
        self.assertGreater(opp_2s, opp_0s)

        # 4) 平日多 Buff 预算扣减防超支：150 金（无底仓）货架同时有 90 金 31104 和 100 金 31067，绝不同时推两件超预算
        st_tight = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=36,
            round=24,
            round_type=1,
            gold=150,
            ps=120,
            main_char_id=1011,
            teammate_char_ids=[1045, 1038, 1019, 1008],  # 无岚山
            note_egg_seen=True,
            supactor_trammel={11010: 100, 32003: 100, 35002: 100},
            store_items=[
                {"id": 31104, "num": 1, "price": 90, "orig_price": 120},
                {"id": 31067, "num": 1, "price": 100, "orig_price": 100},
            ],
        )
        plan_tight = ev.plan_weekday_paid_shop_items(
            st_tight, st_tight["store_items"], scored_cmds=scored_s36, strategy=strat_tr
        )
        buff_spent_tot = sum(int(x["price"]) * int(x.get("count", 1)) for x in plan_tight if x.get("kind") == "buff")
        self.assertLessEqual(buff_spent_tot, 150)

    def test_diner_dynamic_store_ppa_lv10_cross_links_and_exact_enhance_decode(self):
        """2026-12-26 实机 16:23 雪原商店流回归：
        1) W6 周二 (exp_r=37, 854金, 岚山+名雪+羽田+降旗+白神, 餐车 Lv.9 38/85) 动态商店 PPA 估值告别 4.4 EV 严重低估；
        2) 周二 -> 周四 -> 周五压线升 10 严格递增，全周期拆分 38+18+18+11 与单刀 0->85 严守守恒无双计；
        3) 跨流派与预算分层：高金商店流 >> 低金商店流 >> 训练流 > 扭蛋流，触顶自动衰减，岚山 1041 抬高高金单店吸收；
        4) W5 囤金进雪灯祭 vs W6 雪灯祭倾仓资金权重非对称，餐车 Lv.8 双上限+80、Lv.9 +270金、营舍 Lv.6 (+5%/+23%) 两层联动一致；
        5) edu_state_machine 精确解码 source_type=4 的 6 槽 9958001..9958570 总强化等级 (110/225) 与 210 级心愿自动解锁。"""
        import edu_state_machine as sm

        strat_st = ev.load_strategy("store_flow")
        strat_tr = _base_strategy()
        strat_ga = ev.load_strategy("gacha_flow")

        st_w6_tue = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=37,
            round=26,
            round_type=1,
            gold=854,
            ps=105,
            ps_max=130,
            temperature=-10,
            witch_burst=True,
            active_states={9903300, 9910309, 9910406, 9910207},
            props={101: 1497, 102: 1914, 103: 1550, 104: 1620, 105: 1700, 106: 1600},
            prop_max={101: 2400, 102: 3400, 103: 2400, 104: 2600, 105: 2800, 106: 2500},
            building_levels_by_mat={21: 6, 22: 9, 23: 7},
            building_materials={21: 43, 22: 38, 23: 43},
            store_ppa={0: 58, 1: 58, 2: 78, 3: 78, 4: 78, 5: 78},
            store_extra_effect_pct=12,
            season_enhance_total_lv=None,
            season_enhance_total_lv_inferred=110,
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            main_char_id=1045,
            teammate_char_ids=[1011, 1038, 1041, 1019],
            char_talents={
                1045: {10451: 7},
                1011: {10111: 5},
                1038: {10381: 5, 10382: 1},
                1041: {10411: 5},
                1019: {10191: 5},
            },
            store_items=[
                {"id": 31040, "num": 2, "price": 70, "frozen": False},
                {"id": 31011, "num": 2, "price": 30, "frozen": False},
                {"id": 31016, "num": 2, "price": 20, "frozen": False},
            ],
        )

        # 1) 实机 W6 周二 / 周四 / 周五压线升 Lv.10 梯度与整级真值锚定
        cmd_d18 = _make_cmd(5, currency_tbl={22: 18})
        r_tue = ev.calc_blizzard_building_material_ev(cmd_d18, st_w6_tue, strat_st)
        st_w6_thu = dict(st_w6_tue, exp_round=39, round=28, building_materials={21: 43, 22: 56, 23: 43})
        st_w6_fri = dict(st_w6_tue, exp_round=40, round=29, building_materials={21: 43, 22: 67, 23: 43})
        st_w6_zero = dict(st_w6_tue, building_materials={21: 43, 22: 0, 23: 43})
        ev_tue = r_tue["ev"]
        ev_thu = ev.calc_blizzard_building_material_ev(cmd_d18, st_w6_thu, strat_st)["ev"]
        ev_fri = ev.calc_blizzard_building_material_ev(cmd_d18, st_w6_fri, strat_st)["ev"]
        ev_full = ev.calc_blizzard_building_material_ev(_make_cmd(5, currency_tbl={22: 85}), st_w6_zero, strat_st)["ev"]

        self.assertGreater(ev_tue, 35.0)
        self.assertLess(ev_tue, 65.0)
        self.assertGreater(ev_thu, ev_tue + 10.0)
        self.assertGreater(ev_fri, ev_thu + 25.0)
        self.assertGreater(ev_full, 115.0)
        self.assertLess(ev_full, 155.0)

        # 2) W6 周二全周期拆分守恒（0->38->56->74->85 贴近 0->85 单刀，严防近/远商店双计）
        s38 = dict(st_w6_tue, building_materials={21: 43, 22: 38, 23: 43})
        s56 = dict(st_w6_tue, building_materials={21: 43, 22: 56, 23: 43})
        s74 = dict(st_w6_tue, building_materials={21: 43, 22: 74, 23: 43})
        ev_split = (
            ev.calc_blizzard_building_material_ev(_make_cmd(5, currency_tbl={22: 38}), st_w6_zero, strat_st)["ev"]
            + ev.calc_blizzard_building_material_ev(_make_cmd(5, currency_tbl={22: 18}), s38, strat_st)["ev"]
            + ev.calc_blizzard_building_material_ev(_make_cmd(5, currency_tbl={22: 18}), s56, strat_st)["ev"]
            + ev.calc_blizzard_building_material_ev(_make_cmd(5, currency_tbl={22: 11}), s74, strat_st)["ev"]
        )
        self.assertGreaterEqual(ev_split, ev_full * 0.90)
        self.assertLessEqual(ev_split, ev_full * 1.12)

        # 3) 跨流派、金币水位、岚山补货与满上限自动衰减
        st_poor = dict(st_w6_tue, gold=120)
        st_no_arash = dict(st_w6_tue, teammate_char_ids=[1011, 1038, 1019, 1006])
        st_tr = dict(st_w6_tue, gold=350, main_char_id=1004, teammate_char_ids=[1012, 1013, 1020, 1024], store_items=[])
        st_capped = dict(st_w6_tue, props=dict(st_w6_tue["prop_max"]))
        ev_poor = ev.calc_blizzard_building_material_ev(cmd_d18, st_poor, strat_st)["ev"]
        ev_no_arash = ev.calc_blizzard_building_material_ev(cmd_d18, st_no_arash, strat_st)["ev"]
        ev_tr = ev.calc_blizzard_building_material_ev(cmd_d18, st_tr, strat_tr)["ev"]
        ev_ga = ev.calc_blizzard_building_material_ev(cmd_d18, st_tr, strat_ga)["ev"]
        ev_cap = ev.calc_blizzard_building_material_ev(cmd_d18, st_capped, strat_st)["ev"]

        self.assertGreater(ev_tue, ev_poor + 10.0)
        self.assertGreater(ev_tue, ev_no_arash + 4.0)
        self.assertGreater(ev_poor, ev_tr + 5.0)
        self.assertGreater(ev_tr, ev_ga)
        self.assertLess(ev_tr, 14.0)
        self.assertLess(ev_cap, 8.0)

        # 4) W5 囤金进雪灯祭 vs W6 雪灯祭倾仓：近/远商店权重严格非对称
        near_w5, later_w5 = ev._calc_blizzard_store_ppa_delta_ev(
            8.0, dict(st_w6_tue, exp_round=31, witch_burst=False, active_states=set()), strat_st,
            exp_r=31, cid=6, arch_key="store", gold_now=700.0, witch_active=False,
            stat_ev_per_raw=1.0, next_sat_r=34, sat_rounds_all=(6, 13, 20, 27, 34, 41),
        )
        near_w6, later_w6 = ev._calc_blizzard_store_ppa_delta_ev(
            8.0, st_w6_tue, strat_st,
            exp_r=37, cid=6, arch_key="store", gold_now=700.0, witch_active=True,
            stat_ev_per_raw=1.0, next_sat_r=41, sat_rounds_all=(6, 13, 20, 27, 34, 41),
        )
        self.assertGreater(near_w6, near_w5 * 1.8)
        self.assertGreater(later_w5, later_w6)

        # 5) 餐车 Lv.8 双上限 +80、50 级餐车 Lv.6 +5% 与 100 级营舍 Lv.6 (+5% -> +23%) 联动校验
        st_d8_near = dict(
            st_w6_tue, exp_round=25, round=18, witch_burst=False, active_states=set(),
            props={k: 1560 for k in range(101, 107)}, prop_max={k: 1600 for k in range(101, 107)},
            building_levels_by_mat={21: 5, 22: 7, 23: 5}, building_materials={21: 0, 22: 40, 23: 0},
        )
        st_d8_far = dict(st_d8_near, props={k: 800 for k in range(101, 107)})
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 18}), st_d8_near, strat_tr)["ev"],
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 18}), st_d8_far, strat_tr)["ev"] + 10.0,
        )

        st_camp_96 = dict(
            st_w6_tue, exp_round=24, round=17, gold=300, witch_burst=False, active_states=set(),
            season_enhance_total_lv=None, season_enhance_total_lv_inferred=96,
            building_levels_by_mat={21: 5, 22: 5, 23: 5}, building_materials={21: 0, 22: 0, 23: 0},
        )
        st_camp_110 = dict(st_camp_96, season_enhance_total_lv_inferred=110)
        ev_camp_96_18 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 18}), st_camp_96, strat_st)["ev"]
        ev_camp_110_18 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 18}), st_camp_110, strat_st)["ev"]
        self.assertGreater(ev_camp_110_18, ev_camp_96_18 + 50.0)
        # 早中期替代成本封顶：W4 周三单次 +18 营舍材不超过怪物三彩 (~180 EV)
        self.assertLess(ev_camp_110_18, 175.0)

        # 6) edu_state_machine 精确解码 6 槽 source_type=4 总强化等级（110 与 225）及 210 级心愿解锁
        def _mk_s4_tok(eids):
            body = ",\n".join(
                f"  {{ effect_cfg_id = {eid}, source_data = {{ source_id = 30, source_type = 4 }} }}"
                for eid in eids
            )
            return f"  chapter_cfg_id = 6\nedu_common_effect_info = {{\n{body}\n}}"

        st_s110 = sm.make_initial_state()
        sm.update_state_from_token(
            st_s110, _mk_s4_tok([9958020, 9958120, 9958220, 9958312, 9958409, 9958499, 9957023])
        )
        self.assertEqual(st_s110["season_enhance_total_lv_inferred"], 110)
        self.assertTrue(ev.is_blizzard_wish_gated(st_s110))

        st_s225 = sm.make_initial_state()
        sm.update_state_from_token(
            st_s225, _mk_s4_tok([9958040, 9958140, 9958240, 9958335, 9958425, 9958515])
        )
        self.assertEqual(st_s225["season_enhance_total_lv_inferred"], 225)
        self.assertFalse(ev.is_blizzard_wish_gated(st_s225))

        st_m100 = sm.make_initial_state()
        sm.update_state_from_token(st_m100, _mk_s4_tok([9957023]))
        self.assertEqual(st_m100["season_enhance_total_lv_inferred"], 100)


class TestBlizzardStoreW6R48AndWorkTips(unittest.TestCase):
    """2026-12-26 刀1~刀3 回归：R48 打工接 R49 终店清仓、ch6 W6→W7 商店流留金校准、雪原小费保底与 ch5 零漂移。"""

    def _load_store_strat(self):
        import json
        with open(os.path.join(PROJECT_ROOT, "strategies", "store_flow.json"), encoding="utf-8") as f:
            return json.load(f)

    def _make_top_store_ch6_state(self, **overrides):
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            main_char_id=1041,
            teammate_char_ids=[1045, 1011, 1019, 1038],
            char_talents={
                1041: {104101: 5, 10411: 1, 10412: 1},
                1045: {104501: 5, 10451: 1},
                1011: {101101: 5, 10111: 1, 10112: 1},
                1019: {101901: 5, 10191: 1},
                1038: {103801: 5, 10381: 1, 10382: 1},
            },
            props={101: 1280, 102: 1260, 103: 1320, 104: 1240, 105: 1300, 106: 1250},
            prop_max={101: 1750, 102: 1750, 103: 1750, 104: 1750, 105: 1750, 106: 1750},
            building_levels_by_mat={21: 6, 22: 10, 23: 8},
            store_extra_effect_pct=12,
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 50, "ps_cost": -25},
            },
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        st.update(overrides)
        return st

    def test_r48_work_to_r49_clearance_with_arashiyama_and_boundaries(self):
        store_strat = self._load_store_strat()
        r48_items = [
            {"id": 31084, "num": 1, "price": 70},
            {"id": 31031, "num": 2, "price": 30},
            {"id": 31011, "num": 2, "price": 30},
        ]
        # 1) 现金 113 金不足清仓 + 岚山余 3 补货槽：重打工(+180+50金 -> 343金) 压过街机登顶，且不提前在 R48 乱买
        st_r48 = self._make_top_store_ch6_state(
            exp_round=48,
            round=33,
            round_type=2,
            weekend_day=1,
            ps=121,
            gold=113,
            store_open=True,
            store_ppa={0: 28, 1: 28, 2: 56, 3: 56, 4: 56, 5: 56},
            item_restock_tbl={31029: 2, 31206: 1},
            store_items=r48_items,
            minigame_list=[{"idx": 1, "game_id": 14, "price": 100, "mates": 0}],
            gashapon_list=[{"idx": 1, "cfg_id": 30005, "price": 60, "mates": 0, "trans_id_list": []}],
        )
        adv = ev.evaluate_weekend_and_shop(st_r48, store_strat)
        aev = adv["act_ev_map"]
        self.assertIn((8, 20), aev)
        self.assertIn((10, 105), aev)
        self.assertGreater(aev[(8, 20)]["total_ev"], aev[(3, 6)]["total_ev"] + 100.0)
        self.assertGreater(aev[(8, 20)]["total_ev"], aev[(8, 19)]["total_ev"] + 50.0)
        self.assertIn("重打工", adv["headline"])
        self.assertIn("决赛前🛒", adv["headline"])
        self.assertIn("岚山补货", adv["headline"])
        self.assertEqual(adv.get("recommended_shop_buys"), [])

        # 2) 终店已买空：R48 打工不虚高抢过街机
        st_empty = dict(st_r48, store_items=[])
        adv_empty = ev.evaluate_weekend_and_shop(st_empty, store_strat)
        self.assertGreater(adv_empty["act_ev_map"][(3, 6)]["total_ev"], adv_empty["act_ev_map"][(8, 20)]["total_ev"])
        self.assertEqual(adv_empty["act_ev_map"][(8, 20)]["total_ev"], 0.0)

        # 3) 手头现金 550 金已够街机(100金)后买空全店(190金)+岚山 3 次最贵补货(210金)：街机稳压重打工
        st_rich = dict(st_r48, gold=550)
        adv_rich = ev.evaluate_weekend_and_shop(st_rich, store_strat)
        self.assertGreater(adv_rich["act_ev_map"][(3, 6)]["total_ev"], adv_rich["act_ev_map"][(8, 20)]["total_ev"] + 50.0)

        # 4) 老东部 ch5 R48 零漂移：不触发雪原跨日 R49 清仓文案
        st_ch5 = {
            "chapter_cfg_id": 5,
            "season_id": 1,
            "exp_round": 48,
            "round": 33,
            "round_type": 2,
            "weekend_day": 1,
            "ps": 110,
            "max_ps": 130,
            "gold": 113,
            "props": {101: 1200, 102: 1200, 103: 1200, 104: 1200, 105: 1200, 106: 1200},
            "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
            "store_items": [{"id": 1001, "num": 1, "price": 60}],
            "minigame_list": [{"idx": 1, "game_id": 2, "price": 80, "mates": 0}],
            "gashapon_list": [],
            "weekend_selections": {19: {"status": 1, "base_gold": 60, "tips_gold": 20}, 20: {"status": 1, "base_gold": 110, "tips_gold": 30}},
        }
        adv_ch5 = ev.evaluate_weekend_and_shop(st_ch5, store_strat)
        self.assertNotIn("决赛前🛒", adv_ch5["headline"])
        self.assertNotIn((8, 20), adv_ch5["act_ev_map"])

    def test_r48_arashiyama_probe_first_and_joint_restock_valuation(self):
        """
        2027-01-01 实机回归（雪原 ch6 R48 645金 + 1★岚山 6/6 槽）：
        1) 重打工仅靠赌未来岚山补货才压过街机/扭蛋时，先买与非打工分支公共必买的高优核心件（31024/31085）
           实时观测补货，不提前买酸奶（31053），也不误贴「留决赛前买」；
        2) 两件核心大货买完断链、仅剩 65 金与酸奶时，立刻翻牌主推 60 金街机（避开重打工买 4 瓶酸奶）；
        3) 若补出第 3 份 31024（70金）而余额 65 金不够买，立刻切回无条件重打工 + 决赛前清仓；
        4) 低现金（180金）确定库存已令打工稳赢时，不提前乱买破坏打工后完整预算的岚山顺位；
        5) 联合补货估值不再让 70 金酸奶抢占 545 金档岚山补货预算，且雪原 1★ 补货加成按加算（+73%+15%）而非乘算 1.15x。
        """
        import copy
        from ev import weekend_dp as _wdp

        store_strat = self._load_store_strat()
        r48_shelf = [
            {"id": 31050, "num": 1, "price": 70, "orig_price": 100},  # 神之庇佑+
            {"id": 31053, "num": 1, "price": 70, "orig_price": 100},  # 酸奶（低EV杂货）
            {"id": 31024, "num": 2, "price": 70, "orig_price": 100},  # 弹跳秘籍+×2
            {"id": 31085, "num": 2, "price": 100, "orig_price": 140}, # 双维特调饮++×2
            {"id": 31074, "num": 1, "price": 70, "orig_price": 100},  # 苦味饮料+
            {"id": 31000, "num": 2, "price": 0, "orig_price": 30},    # 精力饮料
            {"id": 31001, "num": 2, "price": 20, "orig_price": 50},   # 精力饮料+
        ]
        st_r48 = self._make_top_store_ch6_state(
            exp_round=48,
            round=31,
            round_type=2,
            weekend_day=1,
            ps=95,
            max_ps=100,
            gold=645,
            store_open=True,
            store_feature_open=True,
            store_ppa={0: 38, 1: 38, 2: 73, 3: 73, 4: 73, 5: 73},
            props={101: 1946, 102: 2703, 103: 1286, 104: 2085, 105: 1762, 106: 1832},
            prop_max={101: 2929, 102: 3272, 103: 2416, 104: 2865, 105: 2250, 106: 2345},
            item_restock_tbl={},
            arashiyama_max_obs_restock_pct=15,
            store_items=r48_shelf,
            minigame_list=[
                {"idx": 1, "game_id": 11, "price": 80, "mates": 0},
                {"idx": 2, "game_id": 14, "price": 80, "mates": 0},
                {"idx": 3, "game_id": 3, "price": 60, "mates": 0},
            ],
            gashapon_list=[
                {"idx": 1, "cfg_id": 30016, "price": 100, "mates": 1, "trans_id_list": []},
                {"idx": 2, "cfg_id": 30003, "price": 60, "mates": 0, "trans_id_list": []},
            ],
        )

        # 1) 初始 645 金：先探核心大货（31024 + 31085），绝不塞入酸奶 31053，也不误贴决赛前延后文案
        adv0 = ev.evaluate_weekend_and_shop(st_r48, store_strat)
        buy_ids0 = [int(b["id"]) for b in (adv0.get("recommended_shop_buys") or [])]
        self.assertIn(31024, buy_ids0)
        self.assertIn(31085, buy_ids0)
        self.assertNotIn(31053, buy_ids0)
        self.assertIn("先探", adv0["headline"])
        self.assertNotIn("决赛前🛒", adv0["headline"])

        # 2) 两件大货买完断链、剩 65 金与酸奶：立刻翻牌 60 金街机，压过重打工吃酸奶
        st_dead = copy.deepcopy(st_r48)
        st_dead["gold"] = 65
        st_dead["item_restock_tbl"] = {31085: 1, 31024: 2}
        st_dead["store_items"] = [it for it in st_dead["store_items"] if it["id"] not in (31085, 31024)]
        adv_dead = ev.evaluate_weekend_and_shop(st_dead, store_strat)
        self.assertEqual(adv_dead["best_act"], (3, 6))
        self.assertGreater(
            adv_dead["act_ev_map"][(3, 6)]["total_ev"],
            adv_dead["act_ev_map"][(8, 20)]["total_ev"] + 15.0,
        )

        # 3) 若又补出第 3 份 31024（70金）且余额 65 金不够买：无条件切回重打工 + 决赛前清仓
        st_hit3 = copy.deepcopy(st_r48)
        st_hit3["gold"] = 65
        st_hit3["item_restock_tbl"] = {31085: 1, 31024: 3}
        st_hit3["store_items"] = [
            (dict(it, num=1, restock_effect_pct=15) if it["id"] == 31024 else it)
            for it in st_hit3["store_items"]
            if it["id"] != 31085
        ]
        adv_hit3 = ev.evaluate_weekend_and_shop(st_hit3, store_strat)
        self.assertEqual(adv_hit3["best_act"], (8, 20))
        self.assertEqual(adv_hit3.get("recommended_shop_buys"), [])
        self.assertIn("决赛前🛒", adv_hit3["headline"])

        # 4) 低现金 180 金（确定好货 340 金已令打工稳赢）：不提前乱买，保护打工后完整预算下的岚山顺位
        st_poor = copy.deepcopy(st_r48)
        st_poor["gold"] = 180
        adv_poor = ev.evaluate_weekend_and_shop(st_poor, store_strat)
        self.assertEqual(adv_poor["best_act"], (8, 20))
        self.assertEqual(adv_poor.get("recommended_shop_buys"), [])
        self.assertIn("决赛前🛒", adv_poor["headline"])

        # 5) 雪原加算校验：1★ 岚山在 store_ppa=+73% 下，单步补货增量严格按加算 (~1.087x) 而非旧乘算 (1.15x)
        class _MiniDp:
            def __init__(self, s, stg):
                self.state = s
                self.strategy = stg

        clr_single = {
            "rem_gold": 100,
            "items": [{
                "id": 31085,
                "kind": "stat",
                "count": 1,
                "price": 100,
                "ev": 108.0,
                "is_restockable": True,
            }],
        }
        ar_ev_1 = _wdp._calc_final_clearance_arashi_restock_ev(_MiniDp(st_r48, store_strat), clr_single)
        # _make_top_store_ch6_state 默认为 2★ 岚山（首补 +25%），在 store_ppa=73% + eff66=12% 下：
        # 精确加算约 108 * (210/185) ≈ 122.1，严格低于旧乘算 108 * 1.25 = 135.0
        self.assertGreater(ar_ev_1, 118.0)
        self.assertLess(ar_ev_1, 126.0)

    def test_ch6_w6_store_flow_keep_gold_dynamic_concave_and_no_inversion(self):
        store_strat = self._load_store_strat()
        train_strat = _base_strategy()
        st_w6 = self._make_top_store_ch6_state(
            exp_round=42,
            round=29,
            round_type=2,
            weekend_day=2,
            ps=130,
            gold=438,
            witch_burst=True,
            active_states={9903300},
            store_ppa={0: 58, 1: 58, 2: 86, 3: 86, 4: 86, 5: 86},
            store_items=[],
            minigame_list=[{"idx": 1, "game_id": 2, "price": 80, "mates": 0}],
            gashapon_list=[{"idx": 1, "cfg_id": 30005, "price": 80, "mates": 0, "trans_id_list": []}],
        )
        # 1) W6 商店流动态留金显著高于训练流，且在 0..1500 整数网格严格单调且全局凹
        vals = [ev.calc_keep_gold_ev(float(g), st_w6, strategy=store_strat) for g in range(0, 1501)]
        for g in range(1500):
            self.assertGreaterEqual(vals[g + 1] + 1e-9, vals[g], f"非单调 at g={g}")
        for g in range(1, 1500):
            d2 = (vals[g + 1] - vals[g]) - (vals[g] - vals[g - 1])
            self.assertLessEqual(d2, 1e-6, f"非凹 at g={g}, d2={d2}")
        slope_200_store = vals[210] - vals[200]
        slope_500_store = vals[510] - vals[500]
        slope_200_train = (
            ev.calc_keep_gold_ev(210.0, st_w6, strategy=train_strat)
            - ev.calc_keep_gold_ev(200.0, st_w6, strategy=train_strat)
        )
        self.assertGreater(slope_200_store / 10.0, 0.70)
        self.assertGreater(slope_500_store / 10.0, 0.70)  # 岚山 12 补货槽不提前掉溢出区
        self.assertGreater(slope_200_store, slope_200_train + 3.0)

        # 2) 严格不倒挂：W6 最高斜率 < W6 当期属性书真实单金 EV，未买空前先清 W6 商店
        w6_books = [
            {"id": 31040, "num": 2, "price": 70},
            {"id": 31011, "num": 2, "price": 30},
            {"id": 31016, "num": 2, "price": 20},
        ]
        st_w6_unbought = dict(st_w6, gold=874, store_items=w6_books)
        r0_slope = (vals[10] - vals[0]) / 10.0
        for it in w6_books:
            book_ev_per_g = ev.calc_shop_stat_item_ev(it["id"], st_w6_unbought, store_strat, cnt=1)["ev"] / it["price"]
            self.assertLess(r0_slope, book_ev_per_g)
        adv_unbought = ev.evaluate_weekend_and_shop(st_w6_unbought, store_strat)
        bought_ids = {int(x["id"]) for x in (adv_unbought.get("recommended_shop_buys") or [])}
        self.assertTrue({31040, 31011, 31016}.issubset(bought_ids))

        # 3) R42 清空 W6 商店后 (g=438, ps=130)：重打工反超街机登顶
        adv_cleared = ev.evaluate_weekend_and_shop(st_w6, store_strat)
        self.assertGreater(
            adv_cleared["act_ev_map"][(10, 105)]["total_ev"],
            adv_cleared["act_ev_map"][(11, 106)]["total_ev"] + 50.0,
        )
        self.assertIn("重打工", adv_cleared["headline"])

    def test_ch6_store_flow_w1_to_w5_dynamic_no_w5_w6_inversion_and_no_shelf_block(self):
        """雪原大师 ch6 商店流 W1~W5 接入动态乘区、岚山扩仓与 50% sat 折抵：消除 W5<W6 倒挂、守住高金段重打工、绝不误拦正常货架。"""
        store_strat = self._load_store_strat()
        # 1) 全网格单调与零倒挂：有/无岚山 × 常规/+140 补助 × 不同 sppa 下，W1<=W3<=W4<=W5 且 W5>=W6，预计算比特一致
        for teammates in ([1041, 1019, 1011, 1038], [1045, 1019, 1011, 1038], [1041, 1045, 1004, 1030]):
            for extra_states in (set(), {502}):
                for sp2 in (20, 42, 60):
                    st_base = self._make_top_store_ch6_state(
                        exp_round=35,
                        round=24,
                        round_type=2,
                        weekend_day=2,
                        ps=120,
                        gold=700,
                        temperature=-12,
                        witch_burst=False,
                        active_states=set(extra_states),
                        teammate_char_ids=teammates,
                        note_egg_seen=True,
                        store_ppa={0: sp2, 1: sp2, 2: sp2, 3: sp2, 4: sp2, 5: sp2},
                        store_items=[],
                    )
                    st_w1 = dict(st_base, exp_round=7, round=5)
                    st_w3 = dict(st_base, exp_round=21, round=15)
                    st_w4 = dict(st_base, exp_round=28, round=19)
                    st_w5 = st_base
                    st_w6 = dict(
                        st_base,
                        exp_round=42,
                        round=29,
                        witch_burst=True,
                        active_states=set(extra_states) | {9903300},
                        store_ppa={k: sp2 + 30 for k in range(6)},
                    )
                    pre_w5 = ev._build_keep_gold_precomp(st_w5, strategy=store_strat)
                    for g in range(0, 1400, 25):
                        d1 = ev.calc_keep_gold_ev(g + 25, st_w1, strategy=store_strat) - ev.calc_keep_gold_ev(g, st_w1, strategy=store_strat)
                        d3 = ev.calc_keep_gold_ev(g + 25, st_w3, strategy=store_strat) - ev.calc_keep_gold_ev(g, st_w3, strategy=store_strat)
                        d4 = ev.calc_keep_gold_ev(g + 25, st_w4, strategy=store_strat) - ev.calc_keep_gold_ev(g, st_w4, strategy=store_strat)
                        d5 = ev.calc_keep_gold_ev(g + 25, st_w5, strategy=store_strat) - ev.calc_keep_gold_ev(g, st_w5, strategy=store_strat)
                        d6 = ev.calc_keep_gold_ev(g + 25, st_w6, strategy=store_strat) - ev.calc_keep_gold_ev(g, st_w6, strategy=store_strat)
                        self.assertLessEqual(d1, d3 + 1e-6, f"W1>W3 at g={g}")
                        self.assertLessEqual(d3, d4 + 1e-6, f"W3>W4 at g={g}")
                        self.assertLessEqual(d4, d5 + 1e-6, f"W4>W5 at g={g}")
                        self.assertGreaterEqual(d5 + 1e-6, d6, f"W5<W6 inversion at g={g}: d5={d5:.3f} d6={d6:.3f}")
                    self.assertEqual(
                        ev.calc_keep_gold_ev(850, st_w5, strategy=store_strat),
                        ev.calc_keep_gold_ev(850, st_w5, strategy=store_strat, _precomp=pre_w5),
                    )

        # 1B) W5 无雪灯祭 (严寒 -33°C, fest_reachable=False)：全金段仍 >= W6 无祭且 0 倒挂
        st_w5_nofest = self._make_top_store_ch6_state(
            exp_round=35, round=24, round_type=2, weekend_day=2, ps=120, gold=700,
            temperature=-33, witch_burst=False, active_states={502}, note_egg_seen=True,
            store_ppa={0: 42, 1: 42, 2: 42, 3: 42, 4: 42, 5: 42}, store_items=[],
        )
        st_w6_nofest = dict(st_w5_nofest, exp_round=42, round=29)
        for g in range(0, 1400, 50):
            d5_nf = ev.calc_keep_gold_ev(g + 50, st_w5_nofest, strategy=store_strat) - ev.calc_keep_gold_ev(g, st_w5_nofest, strategy=store_strat)
            d6_nf = ev.calc_keep_gold_ev(g + 50, st_w6_nofest, strategy=store_strat) - ev.calc_keep_gold_ev(g, st_w6_nofest, strategy=store_strat)
            self.assertGreaterEqual(d5_nf + 1e-6, d6_nf, f"nofest W5<W6 at g={g}")

        # 2) 实机高金段重打工守卫（复现满配岚山 W5 R35 买空货架后余 700/950 金与叠 +140 补助 502）：
        #    重打工 (+180+50 金) 应稳压普通/困难街机，不再因 c2=740 / sat 全额砸穿到 0.30 而弃打工打街机
        st_r35_cleared = self._make_top_store_ch6_state(
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            ps=126,
            gold=700,
            temperature=-12,
            witch_burst=False,
            active_states={502},
            note_egg_seen=True,
            store_ppa={0: 60, 1: 60, 2: 60, 3: 60, 4: 60, 5: 60},
            store_items=[],
            minigame_list=[{"idx": 1, "game_id": 2, "price": 80, "mates": 0}],
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 50, "ps_cost": -25},
            },
        )
        for g_hi in (700, 950):
            adv_hi = ev.evaluate_weekend_and_shop(dict(st_r35_cleared, gold=g_hi), store_strat)
            self.assertIn("重打工", adv_hi["headline"])
            self.assertGreater(
                adv_hi["act_ev_map"][(10, 105)]["total_ev"],
                adv_hi["act_ev_map"][(11, 106)]["total_ev"] + 50.0,
            )

        # 3) 绝不误拦正常货架：W2/W5 满配（含低效常规货 31007 全能饮料 / 31084 摇摆专属饮料+）与无名雪原价商店流均正常清货
        w2_shelf = [
            {"id": 31007, "num": 2, "price": 40},
            {"id": 31084, "num": 1, "price": 70},
            {"id": 31011, "num": 2, "price": 30},
        ]
        st_w2_full = self._make_top_store_ch6_state(
            exp_round=14,
            round=10,
            round_type=2,
            weekend_day=2,
            ps=100,
            gold=550,
            witch_burst=False,
            active_states=set(),
            note_egg_seen=True,
            store_ppa={0: 15, 1: 15, 2: 15, 3: 15, 4: 15, 5: 15},
            store_items=w2_shelf,
        )
        bought_w2 = {int(x["id"]) for x in (ev.evaluate_weekend_and_shop(st_w2_full, store_strat).get("recommended_shop_buys") or [])}
        self.assertTrue({31007, 31084, 31011}.issubset(bought_w2))

        st_w5_no_nayuki = self._make_top_store_ch6_state(
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            ps=100,
            gold=650,
            temperature=-12,
            witch_burst=False,
            active_states=set(),
            teammate_char_ids=[1041, 1045, 1011, 1038],
            note_egg_seen=True,
            store_ppa={0: 42, 1: 42, 2: 42, 3: 42, 4: 42, 5: 42},
            store_items=[
                {"id": 31028, "num": 2, "price": 100},  # 无名雪原价 100 金秘籍+
                {"id": 31016, "num": 2, "price": 30},
            ],
        )
        bought_w5_nn = {int(x["id"]) for x in (ev.evaluate_weekend_and_shop(st_w5_no_nayuki, store_strat).get("recommended_shop_buys") or [])}
        self.assertTrue({31028, 31016}.issubset(bought_w5_nn))

    def test_blizzard_work_tips_guaranteed_cash_and_ch5_zero_drift(self):
        store_strat = self._load_store_strat()
        # 1) 雪原重打工 (base=180, tips=50)：文案展示 +180+50金，且保底小费真计入现金流
        st_hi_tip = self._make_top_store_ch6_state(
            exp_round=42,
            round=29,
            round_type=2,
            weekend_day=2,
            ps=130,
            gold=300,
            witch_burst=True,
            active_states={9903300},
            store_ppa={0: 58, 1: 58, 2: 86, 3: 86, 4: 86, 5: 86},
            store_items=[],
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 50, "ps_cost": -25},
            },
        )
        st_lo_tip = dict(
            st_hi_tip,
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 20, "ps_cost": -25},
            },
        )
        adv_hi = ev.evaluate_weekend_and_shop(st_hi_tip, store_strat)
        adv_lo = ev.evaluate_weekend_and_shop(st_lo_tip, store_strat)
        self.assertIn("+180+50金", adv_hi["act_ev_map"][(10, 105)]["compact"])
        self.assertIn("+80+20金", adv_hi["act_ev_map"][(10, 104)]["compact"])
        # +30g 保底小费 + Lv3 暴击增量在商店流应明显高于旧版 30*0.6*0.30=5.4 EV
        diff_tip_ev = adv_hi["act_ev_map"][(10, 105)]["total_ev"] - adv_lo["act_ev_map"][(10, 105)]["total_ev"]
        self.assertGreater(diff_tip_ev, 25.0)

        # 2) 老东部 ch5 维持旧文案与旧口径零漂移
        st_ch5 = {
            "chapter_cfg_id": 5,
            "season_id": 1,
            "exp_round": 14,
            "round": 10,
            "round_type": 2,
            "weekend_day": 2,
            "ps": 130,
            "max_ps": 130,
            "gold": 200,
            "props": {101: 600, 102: 600, 103: 600, 104: 600, 105: 600, 106: 600},
            "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
            "store_items": [],
            "minigame_list": [],
            "gashapon_list": [],
            "weekend_selections": {
                19: {"status": 1, "base_gold": 60, "tips_gold": 20},
                20: {"status": 1, "base_gold": 110, "tips_gold": 30},
            },
        }
        adv_ch5 = ev.evaluate_weekend_and_shop(st_ch5, _base_strategy())
        self.assertIn("轻打工(+60金)", adv_ch5["act_ev_map"][(8, 19)]["compact"])
        self.assertIn("重打工(-25体+110金)", adv_ch5["act_ev_map"][(8, 20)]["compact"])

    def test_issue40_shirakami_drink_weekend_dp_and_heavy_work(self):
        """
        回归 Issue #40（2026-12-26 实机快照）：
        商店有 0 金白神特制饮料 (30049, +70体) 与 0 金精力饮料 (31000, +20体×2) 时：
        1) W1 R6 周六 / R7 周日低体 (ps=34) 必须将 0 金纯回体药纳入周末 DP 与重打工前置补体，
           不再因 w1_shop_persists 盲筛或 ps<40 剪枝误推吃便当/湖边大休；
        2) 带 1011 羽田 + 1041 岚山时，与可升阶 31000 拼单优先先喝不升阶、不占补货槽的 30049；
        3) W1 R7 周日高体 (ps=105) 仍保持 0 金纯回体药顺延下周一领，不提前在周日催买；
        4) W2 R13 周六 / R14 周日刷店前夜低体 (ps=34)，30049 不再被盲吞进 free_items 导致 DP 失明，
           重打工与补体比价一致生效；
        5) 同步验证 local_ocr.time 正常导入（修复快照中 63 次 NameError）。
        """
        import json
        import local_ocr

        self.assertTrue(hasattr(local_ocr, "time") and callable(local_ocr.time.monotonic))

        with open(os.path.join(PROJECT_ROOT, "strategies", "store_flow.json"), encoding="utf-8") as f:
            store_strat = json.load(f)

        store_items_i40 = [
            {"id": 31080, "price": 70, "num": 1},
            {"id": 31023, "price": 30, "num": 2},
            {"id": 30049, "price": 0, "num": 1},
            {"id": 31045, "price": 50, "num": 1},
            {"id": 31019, "price": 30, "num": 2},
            {"id": 31017, "price": 30, "num": 2},
            {"id": 31000, "price": 0, "num": 2},
            {"id": 31020, "price": 70, "num": 2},
        ]
        base_kw = dict(
            ps_max=130,
            gold=562,
            main_char_id=1041,
            teammate_char_ids=[1045, 1011, 1019, 1038],
            building_levels={1: 1, 2: 0, 3: 3, 4: 2},
            store_items=store_items_i40,
            weekend_teammates={102: 0, 103: 1, 104: 0, 105: 0, 17: 0},
            gasha_items=[
                {"cfg_id": 30030, "price": 60},
                {"cfg_id": 30025, "price": 60},
                {"cfg_id": 30054, "price": 80},
            ],
        )

        # 1) W1 R6 周六 ps=34：先喝 30049 白神特制饮料 + 重打工，绝不推荐吃便当/湖边大休
        st_r6 = self._make_top_store_ch6_state(exp_round=6, round=6, round_type=2, weekend_day=1, ps=34, **base_kw)
        adv_r6 = ev.evaluate_weekend_and_shop(st_r6, store_strat)
        self.assertIn(adv_r6["best_act"], ((8, 20), (10, 105)), f"R6 低体有白神特制饮料应先喝药重打工: {adv_r6['headline']}")
        self.assertIn("白神特制饮料", adv_r6["headline"])
        buys_r6_ids = [b["id"] for b in (adv_r6.get("recommended_shop_buys") or [])]
        self.assertIn(30049, buys_r6_ids, f"R6 周六前置补体应推荐先买 30049: {adv_r6.get('recommended_shop_buys')}")

        # 2) W1 R7 周日 ps=34（含 gold=562 与 gold=722）：优先先买 30049 + 重打工，且羽田单步优先 30049 而非 31000
        for g_v in (562, 722):
            st_r7 = self._make_top_store_ch6_state(
                exp_round=7, round=7, round_type=2, weekend_day=2, ps=34, **{**base_kw, "gold": g_v}
            )
            adv_r7 = ev.evaluate_weekend_and_shop(st_r7, store_strat)
            self.assertIn(adv_r7["best_act"], ((8, 20), (10, 105)), f"R7 gold={g_v} 应推重打工: {adv_r7['headline']}")
            buys_r7 = adv_r7.get("recommended_shop_buys") or []
            buys_r7_ids = [b["id"] for b in buys_r7]
            self.assertIn(30049, buys_r7_ids, f"R7 gold={g_v} 应优先推荐 30049 白神特制饮料: {buys_r7}")
            self.assertNotIn(31000, buys_r7_ids, f"R7 gold={g_v} 带羽田时应先喝定额 30049 再看是否需要 31000: {buys_r7}")

        # 3) W1 R7 周日高体 ps=105：仍顺延至下周一，不在周日当场催买 30049/31000
        st_r7_hi = self._make_top_store_ch6_state(exp_round=7, round=7, round_type=2, weekend_day=2, ps=105, **base_kw)
        adv_r7_hi = ev.evaluate_weekend_and_shop(st_r7_hi, store_strat)
        buys_r7_hi_ids = [b["id"] for b in (adv_r7_hi.get("recommended_shop_buys") or [])]
        self.assertNotIn(30049, buys_r7_hi_ids, f"W1 R7 高体不应提前催买 30049: {adv_r7_hi.get('recommended_shop_buys')}")
        self.assertNotIn(31000, buys_r7_hi_ids, f"W1 R7 高体不应提前催买 31000: {adv_r7_hi.get('recommended_shop_buys')}")
        self.assertIn("下周一🛒", adv_r7_hi["headline"])

        # 4) W2 R14 周日刷店前夜 ps=34：30049 不再被 free_items 吞掉导致 DP 失明，解锁重打工且单步先喝 30049
        st_r14 = self._make_top_store_ch6_state(exp_round=14, round=10, round_type=2, weekend_day=2, ps=34, **base_kw)
        adv_r14 = ev.evaluate_weekend_and_shop(st_r14, store_strat)
        self.assertIn(adv_r14["best_act"], ((8, 20), (10, 105)), f"W2 R14 刷店前夜低体应先喝 30049 重打工: {adv_r14['headline']}")
        buys_r14_ids = [b["id"] for b in (adv_r14.get("recommended_shop_buys") or [])]
        self.assertIn(30049, buys_r14_ids, f"W2 R14 应优先推荐 30049: {adv_r14.get('recommended_shop_buys')}")
        self.assertNotIn(31000, buys_r14_ids, f"W2 R14 带羽田时应先喝 30049 再决定是否买 31000: {adv_r14.get('recommended_shop_buys')}")

    def test_w1_sunday_arashiyama_defer_stamina_drink_budget_symmetry(self):
        """W1 周日高体(98/130)+0★岚山 0/6 补货槽：预买与延后分支槽损必须同口径计入重打工工资，禁止周日催买精力饮料。"""
        store_strat = ev.load_strategy("store_flow")
        for drink_price in (0, 30):
            st_r7 = self._make_top_store_ch6_state(
                exp_round=7,
                round=6,
                round_type=2,
                weekend_day=2,
                ps=98,
                ps_max=130,
                gold=428,
                main_char_id=1021,
                teammate_char_ids=[1045, 1005, 1038, 1041],
                char_talents={},
                props={101: 328, 102: 699, 103: 369, 104: 540, 105: 320, 106: 464},
                prop_max={101: 2242, 102: 2550, 103: 2060, 104: 2518, 105: 2085, 106: 2112},
                building_levels_by_mat={21: 1, 22: 2, 23: 4},
                store_extra_effect_pct=0,
                work_base_salaries={
                    104: {"base_gold": 80, "tips_gold": 20, "ps_cost": 0},
                    105: {"base_gold": 130, "tips_gold": 30, "ps_cost": -25},
                },
                store_items=[
                    {"id": 31080, "price": 70, "num": 1},
                    {"id": 31112, "price": 15, "num": 2},
                    {"id": 31027, "price": 30, "num": 2},
                    {"id": 31000, "price": drink_price, "num": 2},
                    {"id": 31035, "price": 30, "num": 2},
                    {"id": 31019, "price": 30, "num": 2},
                    {"id": 31007, "price": 40, "num": 2},
                ],
                gashapon_items=[
                    {"id": 30025, "price": 100, "num": 1},
                    {"id": 30311, "price": 80, "num": 1},
                    {"id": 30027, "price": 60, "num": 1},
                ],
                out_actions=[
                    (1, 13, 0, []),
                    (1, 14, 0, []),
                    (3, 6, 0, []),
                    (6, 17, 0, []),
                    (8, 19, 0, []),
                    (8, 20, 0, []),
                ],
            )
            adv = ev.evaluate_weekend_and_shop(st_r7, store_strat)
            self.assertIn(adv["best_act"], ((8, 20), (10, 105)), f"price={drink_price} 应推重打工: {adv['headline']}")
            buys_ids = [b["id"] for b in (adv.get("recommended_shop_buys") or [])]
            self.assertNotIn(
                31000,
                buys_ids,
                f"W1 R7 商店跨周保留且体力充裕，price={drink_price} 不应在周日催买精力饮料抢占岚山补货槽: {adv['headline']} / {buys_ids}",
            )
            if drink_price == 0:
                self.assertIn("下周一🛒", adv["headline"])

    def test_issue41_shirakami_2star_discounted_to_zero_not_free_and_restockable(self):
        """Issue #41 回归：2★名雪把2★白神商品(30057, 原价30)减到0元时，严禁误判为0★免费并刷屏必领，且正确计入岚山补货。"""
        store_strat = ev.load_strategy("store_flow")
        st_wd = self._make_top_store_ch6_state(
            exp_round=36,
            round=14,
            round_type=1,
            ps=98,
            gold=960,
            main_char_id=1041,
            teammate_char_ids=[1045, 1011, 1019, 1038],
            building_levels_by_mat={21: 7, 22: 7, 23: 7},
            store_items=[
                {"id": 30035, "price": 0, "num": 0},
                {"id": 30057, "price": 0, "num": 1},
                {"id": 31040, "price": 70, "num": 1},
                {"id": 31000, "price": 0, "num": 2},
            ],
        )
        # 1) 精准分层：30035 为 0★ 真免费(不占补货槽)，30057 即使折至 0 元仍属 2★ 超强力商品(原价30·占岚山补货槽)
        self.assertEqual(ev.is_shirakami_special_store_item(30035, 0, st_wd), (True, True))
        self.assertEqual(ev.is_shirakami_special_store_item(30057, 0, st_wd), (True, False))
        self.assertFalse(ev.is_blizzard_item_restockable({"id": 30035, "price": 0}, st_wd))
        self.assertTrue(ev.is_blizzard_item_restockable({"id": 30057, "price": 0}, st_wd))
        self.assertTrue(ev.is_store_item_arashiyama_restockable({"id": 30057, "price": 0}, st_wd))
        self.assertFalse(ev.is_recommended_free_store_item({"id": 30057, "price": 0, "num": 1}, st_wd))
        self.assertEqual(ev.resolve_shirakami_store_item_name(30057, 0, st_wd), "白神超强力商品")

        # 2) 雪原常规平日(餐车 Lv7<9)不再狂喊「白神0金强力商品必领」
        tip_wd = ev.format_weekday_shop_tip(st_wd, 80.0, strategy=store_strat, scored_cmds=[])
        self.assertNotIn("白神", tip_wd)
        self.assertEqual(ev.extract_weekday_shop_items(st_wd, [], strategy=store_strat), [])

        # 3) 周日刷店前统筹时作为 cat="special" 正常入选，且不与 0★ 免费品混淆
        st_sun = dict(st_wd, round_type=2, weekend_day=2, exp_round=42)
        wk_sun = ev.evaluate_weekend_and_shop(st_sun, store_strat)
        buys_sun = {b["id"]: b for b in (wk_sun.get("recommended_shop_buys") or [])}
        self.assertIn(30057, buys_sun)
        self.assertEqual(buys_sun[30057]["cat"], "special")

        # 4) 终局清仓支持 0 金 2★ 白神不丢失
        st_fin = dict(st_wd, round_type=3, exp_round=49, gold=200)
        clr = ev.plan_final_match_shop_clearance(st_fin, store_strat)
        clr_ids = [x["id"] for x in (clr.get("items") or [])]
        self.assertIn(30057, clr_ids)

    def test_issue42_gold_lottery_modeled_across_weekday_weekend_and_clearance(self):
        """Issue #42 回归：大乐透(31047/1121, 随机20~200零用钱, 均110金)在平日/周末/终局缺钱清仓均前置入列，终局溢出与存钱任务受护栏约束。"""
        store_strat = ev.load_strategy("store_flow")
        # 1) R44 刷店前夜实拍口径：244 金，大乐透 30 金必作为首项前置买入，且不挤掉后续三明治/秘籍+/专属饮料
        st_r44 = self._make_top_store_ch6_state(
            exp_round=44,
            round=30,
            round_type=1,
            ps=101,
            gold=244,
            main_char_id=1045,
            teammate_char_ids=[1011, 1019, 1041, 1038],
            building_levels_by_mat={21: 7, 22: 8, 23: 8},
            store_items=[
                {"id": 31036, "price": 70, "num": 2},
                {"id": 31204, "price": 100, "num": 1},
                {"id": 31040, "price": 70, "num": 2},
                {"id": 31011, "price": 30, "num": 2},
                {"id": 31015, "price": 0, "num": 2},
                {"id": 31076, "price": 30, "num": 2},
                {"id": 31047, "price": 30, "num": 1},
            ],
        )
        wd_items = ev.extract_weekday_shop_items(st_r44, [], strategy=store_strat)
        self.assertTrue(wd_items)
        self.assertEqual(wd_items[0]["id"], 31047)
        self.assertEqual(wd_items[0]["kind"], "gold_arb")
        self.assertIn(31204, [x["id"] for x in wd_items])
        tip_r44 = ev.format_weekday_shop_tip(st_r44, 80.0, strategy=store_strat, scored_cmds=[])
        self.assertIn("大乐透", tip_r44)
        badge_r44 = ev.extract_weekday_shop_badge(st_r44, [], strategy=store_strat)
        self.assertIn("大乐透", badge_r44)

        # 2) 终局清仓：缺钱买不空货架(cash_gap > 0)时前置买大乐透；现金已足够买空货架时不买大乐透防占岚山补货槽
        st_clr_tight = dict(st_r44, round_type=3, exp_round=49, gold=200)
        clr_tight = ev.plan_final_match_shop_clearance(st_clr_tight, store_strat)
        self.assertEqual(clr_tight["items"][0]["id"], 31047)
        self.assertEqual(clr_tight["items"][0]["kind"], "gold_arb")

        st_clr_rich = dict(st_r44, round_type=3, exp_round=49, gold=900)
        clr_rich = ev.plan_final_match_shop_clearance(st_clr_rich, store_strat)
        self.assertNotIn(31047, [x["id"] for x in clr_rich["items"]])

        # 3) 龙宫寺 650 金存钱任务期临门一脚(如 655 金，原价 60 最坏亏 40 跌破 650)护栏不盲赌
        st_task = dict(
            st_r44,
            exp_round=25,
            gold=655,
            active_gold_task={"status": 1, "target_gold": 650, "deadline_round": 31},
        )
        self.assertIsNone(ev.eval_store_gold_lottery_buy({"id": 31047, "price": 60, "num": 1}, st_task, strategy=store_strat))

    def test_r09_refresh_eve_keeps_maxed_high_ev_book_over_low_ev_restockable_drink(self):
        """
        R09 刷店前夜精准实况回归：
        gold=269, bc=8, 0★岚山 item_restock_tbl={31053:1, 31036:2}（31036 已达单品补货上限 2 次，全店剩余 3 槽），
        货架 31035×2 / 31124×2 / 31007×2 / 31036×2：
        1) 候选排序不再因 arashi_slot_net 凌驾于 net_ev + arashi_chain_net 把高 EV 的 31036 压到低 EV 的 31007 之下；
        2) 精确组合搜索选品必须包含 31036、不被低效 31007 挤掉；
        3) 最终购买顺序中，仍可触发岚山补货的 31035 / 31124 排在已满上限的 31036 之前。
        """
        store_strat = ev.load_strategy("store_flow")
        shelf_r09 = [
            {"id": 31035, "num": 2, "price": 60, "orig_price": 60},
            {"id": 31124, "num": 2, "price": 45, "orig_price": 45},
            {"id": 31007, "num": 2, "price": 70, "orig_price": 70},
            {"id": 31036, "num": 2, "price": 100, "orig_price": 100},
        ]
        st_r09 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=9,
            round=6,
            round_type=1,
            ps=110,
            gold=269,
            main_char_id=1045,
            teammate_char_ids=[1041, 1011, 1047, 1038],
            char_talents={1047: {104701: 1}},
            normal_store_buy_cnt=8,
            item_restock_tbl={31053: 1, 31036: 2},
            store_ppa={2: 20, 3: 20},
            props={k: 450 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
            note_egg_seen=True,
            store_items=shelf_r09,
        )
        adv_r09 = ev.eval_weekday_store_stat_buy_advice(st_r09, shelf_r09, strategy=store_strat)
        self.assertIsNotNone(adv_r09)
        cand_ids = [int(c["id"]) for c in adv_r09["candidates"]]
        self.assertIn(31036, cand_ids)
        if 31007 in cand_ids:
            self.assertLess(cand_ids.index(31036), cand_ids.index(31007))
        for c in adv_r09["candidates"]:
            self.assertIn("base_net_ev", c)
            self.assertIn("is_restockable", c)

        wd_items = ev.extract_weekday_shop_items(st_r09, scored_cmds=[], strategy=store_strat)
        wd_ids = [int(x["id"]) for x in wd_items]
        self.assertIn(31036, wd_ids, f"R09 实况应保留高 EV 的 31036: {wd_items}")
        self.assertNotIn(31007, wd_ids, f"R09 实况不应被低效 31007 挤占预算: {wd_items}")
        idx_31036 = wd_ids.index(31036)
        for restock_id in (31035, 31124):
            self.assertIn(restock_id, wd_ids, f"R09 实况应选中可补货件 {restock_id}: {wd_items}")
            self.assertLess(
                wd_ids.index(restock_id),
                idx_31036,
                f"可补货件 {restock_id} 应排在已满补货上限的 31036 之前: {wd_items}",
            )

    def test_weekday_store_stat_combo_no_3_item_cap_and_no_hinata_double_count(self):
        """
        商店流平日精确组合搜索回归：
        1) 4+ 种高价值属性货在预算充足时全部入选，不再被旧版 added_stat >= 3 硬截断；
        2) bc=8 带日向 1047 时，裸买亏本（base_net_ev < 0）但单算独立白蹭返现才过门槛的低效件
           不会混入最终推荐组合。
        """
        store_strat = ev.load_strategy("store_flow")
        shelf = [
            {"id": 31036, "num": 1, "price": 70, "orig_price": 100},
            {"id": 31020, "num": 1, "price": 70, "orig_price": 100},
            {"id": 31024, "num": 1, "price": 70, "orig_price": 100},
            {"id": 31028, "num": 1, "price": 70, "orig_price": 100},
            {"id": 31007, "num": 1, "price": 65, "orig_price": 70},
        ]
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=9,
            round=6,
            round_type=1,
            ps=110,
            gold=500,
            main_char_id=1045,
            teammate_char_ids=[1041, 1011, 1047, 1038],
            char_talents={1047: {104701: 1}},
            normal_store_buy_cnt=8,
            item_restock_tbl={},
            store_ppa={2: 15, 3: 15},
            props={k: 450 for k in range(101, 107)},
            prop_max={k: 1600 for k in range(101, 107)},
            note_egg_seen=True,
            store_items=shelf,
        )
        adv = ev.eval_weekday_store_stat_buy_advice(st, shelf, strategy=store_strat)
        self.assertIsNotNone(adv)
        cand_map = {int(c["id"]): c for c in adv["candidates"]}
        # 确认 31007 确实因为 bc=8 独立蹭返现进了候选池，但无日向 base_net_ev < 0
        self.assertIn(31007, cand_map)
        self.assertLess(cand_map[31007]["base_net_ev"], 0.0)

        wd_items = ev.extract_weekday_shop_items(st, scored_cmds=[], strategy=store_strat)
        picked_ids = {int(x["id"]) for x in wd_items}
        self.assertTrue(
            {31036, 31020, 31024, 31028}.issubset(picked_ids),
            f"4 种高价值秘籍+应全部入选不被 3 种硬上限截断: {wd_items}",
        )
        self.assertNotIn(31007, picked_ids, f"低效件 31007 不应靠 bc=8 独立蹭日向返现混入推荐: {wd_items}")

    def test_31208_new_year_bag_and_unknown_zero_gold_defer_fallback(self):
        """#3 回归：31208 年货福袋收录/延后/解封/决赛清仓领钱买货，以及未收录 0 金道具（#31298）雪原通用延后兜底（严保 ch5 零漂移）。"""
        bag = {"id": 31208, "num": 1, "price": 0}
        unk = {"id": 31298, "num": 1, "price": 0}

        # 1) 31208 目录元数据核对
        meta = ev.BLIZZARD_STORE_ITEM_CATALOG[31208]
        self.assertEqual(meta["name"], "年货福袋")
        self.assertEqual(meta["orig_price"], 0)
        self.assertEqual(meta["gold_gain"], 20)
        self.assertEqual(meta["gain"], 20)
        self.assertTrue(meta["is_free_gift"])
        self.assertTrue(meta["uses_store_ppa"])
        self.assertEqual(meta["ppa_bucket"], 4)
        self.assertFalse(ev.is_blizzard_item_restockable(bag, _make_blizzard_state(chapter_cfg_id=6, exp_round=10)))

        # 2) R10 常规平日：31208 与未收录 #31298 均走延后静默；#31298 不被 is_recommended_free_store_item 误推
        st_r10 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=10, round=7, round_type=1, ps=110, gold=100,
            store_ppa={2: 15, 3: 15, 4: 10, 5: 10},
            store_items=[bag, unk],
        )
        self.assertTrue(ev.is_blizzard_deferred_free_gift(bag, st_r10))
        self.assertTrue(ev.is_blizzard_deferred_free_gift(unk, st_r10))
        self.assertFalse(ev.is_recommended_free_store_item(unk, st_r10))
        self.assertEqual(ev.extract_weekday_shop_items(st_r10, scored_cmds=[]), [])

        # 即使餐车 Lv9 满级，未收录 #31298 仍延后至刷店前最后窗口
        st_r10_diner9 = dict(st_r10, building_levels_by_mat={21: 5, 22: 9, 23: 5})
        self.assertTrue(ev.is_blizzard_deferred_free_gift(unk, st_r10_diner9))
        self.assertFalse(ev.is_recommended_free_store_item(unk, st_r10_diner9))

        # 3) R09 / R14 周末 / R44 / 买单末日 / 决赛日：31208 与 #31298 全部自动解封
        for kw in (
            dict(exp_round=9, round=6, round_type=1),
            dict(exp_round=14, round=10, round_type=2, weekend_day=2),
            dict(exp_round=44, round=31, round_type=1),
            dict(exp_round=10, round=7, round_type=1, active_states={377}, state_rounds={377: 1}),
            dict(exp_round=49, round=34, round_type=3),
        ):
            st_open = _make_blizzard_state(chapter_cfg_id=6, ps=110, gold=100, store_items=[bag, unk], **kw)
            self.assertFalse(ev.is_blizzard_deferred_free_gift(bag, st_open), f"{kw} 应解封 31208")
            self.assertTrue(ev.is_recommended_free_store_item(bag, st_open), f"{kw} 应放行 31208")
            self.assertFalse(ev.is_blizzard_deferred_free_gift(unk, st_open), f"{kw} 应解封 31298")
            self.assertTrue(ev.is_recommended_free_store_item(unk, st_open), f"{kw} 应放行 31298")

        # 4) 决赛清仓：31208 兼具 gold_gain=20 与 stat 属性，应置顶 free_urgent 先领 +20 金以凑足 60 金买付费货
        st_final = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=49, round=34, round_type=3, gold=40,
            store_items=[bag, {"id": 31019, "num": 1, "price": 60}],
        )
        plan_f = ev.plan_final_match_shop_clearance(st_final)
        self.assertGreaterEqual(len(plan_f["items"]), 2)
        self.assertEqual(plan_f["items"][0]["id"], 31208)
        self.assertEqual(plan_f["items"][0]["kind"], "free_urgent")
        self.assertEqual(plan_f["items"][0]["tag"], "领+20金")
        self.assertIn(31019, [it["id"] for it in plan_f["items"]])

        # 5) 2★ 白神折 0 金 (30057) 不误入未收录 0 金延后兜底
        st_shira = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=10, round=7, round_type=1,
            main_char_id=1045, store_items=[{"id": 30057, "num": 1, "price": 0}],
        )
        self.assertFalse(ev.is_blizzard_deferred_free_gift({"id": 30057, "num": 1, "price": 0}, st_shira))

        # 6) 老剧本 ch5 严保零漂移：未收录 0 金项不走雪原延后
        st_ch5 = {
            "chapter_cfg_id": 5,
            "exp_round": 10,
            "round": 10,
            "round_type": 1,
            "ps": 110,
            "gold": 100,
            "store_items": [unk],
        }
        self.assertFalse(ev.is_blizzard_deferred_free_gift(unk, st_ch5))
        self.assertTrue(ev.is_recommended_free_store_item(unk, st_ch5))

    def test_blizzard_boss_gift_defer_and_dynamic_cash_unlock(self):
        """
        雪原 31056/31057（老板的赠礼/赠礼+）事件加成延后 + 动态缺钱提前解封回归：
        1) W4 周一现金充裕且不缺体时，31056/31057 默认延后不催领（餐车 Lv9 亦不提前解封），ch5 零漂移；
        2) W4 周一低体急需 100 金酸奶+(31077) 救高危大训：
           - 身上仅 60 金（硬现金缺口）→ 引擎/提示/决策桥自动解封 31057 并排为 ①老板的赠礼+ → ②酸奶+；
           - 身上 120 金（买完破 120 金留金底线）→ 引擎/决策桥自动解封 31057 并排为 ①老板的赠礼+ → ②酸奶+；
           - 身上仅 10 金（领完 +80 仍买不起 100 金酸奶+）→ 绝不白拆红包；
        3) 纯吃 PPA 属性礼 (31222/31223/30001/30029) 与 2★ 白神折 0 金 (30057) 绝不被误解封，
           且拆包优先级严守 31056/31057 → 30015..30021 → 31208。
        """
        strat = {"archetype": "training_flow", "weekend_focus": "training"}
        gift_50 = {"id": 31056, "num": 1, "price": 0, "orig_price": 0}
        gift_80 = {"id": 31057, "num": 1, "price": 0, "orig_price": 0}
        yogurt_100 = {"id": 31054, "num": 1, "price": 100, "orig_price": 130}

        # 1) W4 周一现金充裕 (300金)、满体不缺药：31056/31057 纳入事件加成延后窗（餐车 Lv9 亦不解封）
        st_rich = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=300, ps=125, building_levels_by_mat={21: 3, 22: 9, 23: 3},
            store_items=[gift_50, gift_80, yogurt_100],
        )
        self.assertTrue(ev.is_blizzard_deferred_free_gift(gift_50, st_rich))
        self.assertTrue(ev.is_blizzard_deferred_free_gift(gift_80, st_rich))
        self.assertEqual(ev.extract_weekday_shop_items(st_rich, scored_cmds=[], strategy=strat), [])

        # 老剧本 ch5 零漂移
        st_ch5 = {"chapter_cfg_id": 5, "exp_round": 22, "round": 22, "round_type": 1, "gold": 300, "ps": 125}
        self.assertFalse(ev.is_blizzard_deferred_free_gift({"id": 1152, "num": 1, "price": 0}, st_ch5))

        # 构造 W4 周一低体急需 100 金酸奶+ 救高危大训的场景（休息=80 EV，1号大训 0% 失败=195 EV，原失败率 45%）
        scored_low_ps = [
            {"idx": 0, "name": "休息", "score": 80.0, "cmd": {"ps": 75, "fail_rate": 0, "total_stat_gain": 0}},
            {
                "idx": 1,
                "name": "弹跳",
                "score": 68.0,
                "raw_zero_fail_score": 195.0,
                "cmd": {"ps": -26, "fail_rate": 45, "total_stat_gain": 120, "mate_count": 3},
            },
        ]

        # 2a) 身上仅 60 金（买不起 100 金酸奶+）→ 场景 A 硬现金缺口自动解封 31057 并置顶
        st_60 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=60, ps=36,
            store_items=[gift_80, yogurt_100],
        )
        items_60 = ev.extract_weekday_shop_items(st_60, scored_cmds=scored_low_ps, strategy=strat)
        self.assertGreaterEqual(len(items_60), 2)
        self.assertEqual(items_60[0]["id"], 31057)
        self.assertEqual(items_60[0]["kind"], "free_urgent")
        self.assertTrue(items_60[0].get("cash_unlock"))
        self.assertEqual(items_60[1]["id"], 31054)

        tip_60 = ev.format_weekday_shop_tip(st_60, strategy=strat, scored_cmds=scored_low_ps)
        self.assertIn("老板的赠礼+", tip_60)
        self.assertIn("凑钱急买", tip_60)
        self.assertIn("酸奶+", tip_60)

        # 2b) 身上 120 金（买完 100 金酸奶+ 压穿 120 金留金底线）→ 场景 B 自动解封纯送钱礼 31057
        st_120 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=120, ps=36,
            store_items=[gift_80, yogurt_100],
        )
        items_120 = ev.extract_weekday_shop_items(st_120, scored_cmds=scored_low_ps, strategy=strat)
        self.assertGreaterEqual(len(items_120), 2)
        self.assertEqual(items_120[0]["id"], 31057)
        self.assertEqual(items_120[0]["kind"], "free_urgent")
        self.assertTrue(items_120[0].get("cash_unlock"))
        self.assertEqual(items_120[1]["id"], 31054)

        # 2c) 身上仅 10 金（领完 +80 仍仅 90 < 100 买不起酸奶+）→ 绝不白拆红包
        st_10 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=10, ps=36,
            store_items=[gift_80, yogurt_100],
        )
        self.assertEqual(ev.extract_weekday_shop_items(st_10, scored_cmds=scored_low_ps, strategy=strat), [])

        # 3) 纯吃 PPA 属性礼 (31222/31223/30001/30029) 与 2★ 白神折 0 金 (30057) 绝不被误解封
        st_ppa_only = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=60, ps=36, main_char_id=1045,
            store_items=[
                {"id": 31222, "num": 1, "price": 0},
                {"id": 31223, "num": 1, "price": 0},
                {"id": 30007, "num": 1, "price": 0},
                {"id": 30035, "num": 1, "price": 0},
                {"id": 30057, "num": 1, "price": 0},
                yogurt_100,
            ],
        )
        self.assertEqual(ev.pick_blizzard_cash_unlock_gifts(st_ppa_only, 40), [])
        self.assertEqual(ev.extract_weekday_shop_items(st_ppa_only, scored_cmds=scored_low_ps, strategy=strat), [])

        # 4) 拆包优先级验证：31056/31057 → 30015..30021 → 31208，且 allow_ppa_mixed=False 绝不动 31208
        st_prio = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=22, round=15, round_type=1,
            gold=20, ps=36, main_char_id=1045,
            store_items=[
                {"id": 31208, "num": 1, "price": 0},
                {"id": 30021, "num": 1, "price": 0},
                gift_50,
            ],
        )
        # 缺口 40 金：只拆 Tier 1 31056 (+50)
        self.assertEqual([x["id"] for x in ev.pick_blizzard_cash_unlock_gifts(st_prio, 40)], [31056])
        # 缺口 120 金：拆 Tier 1 31056 (+50) + Tier 2 30021 (+84) = 134，不动 Tier 3 31208
        self.assertEqual([x["id"] for x in ev.pick_blizzard_cash_unlock_gifts(st_prio, 120)], [31056, 30021])
        # 缺口 150 金：才动 Tier 3 31208 (+20)，合计 154；但 allow_ppa_mixed=False 仅允许前两类
        self.assertEqual([x["id"] for x in ev.pick_blizzard_cash_unlock_gifts(st_prio, 150)], [31056, 30021, 31208])
        self.assertEqual(
            ev.pick_blizzard_cash_unlock_gifts(st_prio, 150, allow_ppa_mixed=False, require_full_cover=True),
            [],
        )

    def test_blizzard_three_building_shop_ppa_growth_gate_w6_mon(self):
        """
        #6 回归：解除 diner_lv < 9 硬编码，改用三建筑商店 PPA 未满档位统一判定。
        复现 W6 周一（exp_round=36, ch=6, 建筑={21:6, 22:9, 23:6}, 雪灯祭 9903300 剩 7 回合）：
        餐车 Lv9 仍有 Lv10(+8%全桶) 及 Lv11~12，球场 Lv6 仍有 Lv9 联动(+5%全桶)，
        付费吃 PPA 商品 (31008/31011/31019) 与 0 金吃 PPA 商品 (31015) 均须继续延后留到周末扫货！
        """
        store_strat = dict(_base_strategy(), archetype="store", weekend_focus="store")
        shelf_w6_mon = [
            {"id": 31015, "num": 1, "price": 0, "orig_price": 30},
            {"id": 31008, "num": 1, "price": 80, "orig_price": 110},
            {"id": 31011, "num": 1, "price": 30, "orig_price": 60},
            {"id": 31019, "num": 1, "price": 30, "orig_price": 60},
        ]
        st_w6_mon = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=36,
            round=25,
            round_type=1,
            gold=600,
            ps=120,
            building_levels_by_mat={21: 6, 22: 9, 23: 6},
            active_states={9903300, 9910309, 9910406, 9910206},
            state_rounds={9903300: 7},
            store_ppa={0: 58, 1: 58, 2: 78, 3: 78, 4: 78, 5: 78},
            props={k: 1350 for k in range(101, 107)},
            prop_max={k: 2600 for k in range(101, 107)},
            store_items=shelf_w6_mon,
        )
        self.assertTrue(ev.has_pending_blizzard_shop_ppa_growth(st_w6_mon))
        self.assertTrue(ev.is_blizzard_deferred_free_gift(shelf_w6_mon[0], st_w6_mon))
        self.assertIsNone(ev.eval_weekday_store_stat_buy_advice(st_w6_mon, shelf_w6_mon, strategy=store_strat))
        self.assertEqual(ev.extract_weekday_shop_items(st_w6_mon, scored_cmds=[], strategy=store_strat), [])

        # ch7 普通模式全满（营舍6+餐车7+球场7，球场上限7无Lv9档）与 ch6 默认全满（营舍6+餐车12+球场9）返回 False
        st_ch7_full = _make_blizzard_state(chapter_cfg_id=7, building_levels_by_mat={21: 6, 22: 7, 23: 7})
        self.assertFalse(ev.has_pending_blizzard_shop_ppa_growth(st_ch7_full))
        st_ch6_full = _make_blizzard_state(chapter_cfg_id=6, building_levels_by_mat={21: 6, 22: 12, 23: 9})
        self.assertFalse(ev.has_pending_blizzard_shop_ppa_growth(st_ch6_full))
        # 320 级强化解锁 ch6 建筑上限 15 时，餐车 12 < 15 仍返回 True
        st_ch6_cap15 = dict(st_ch6_full, building_max_levels={1: 15, 2: 15, 3: 15, 4: 15})
        self.assertTrue(ev.has_pending_blizzard_shop_ppa_growth(st_ch6_cap15))

    def test_arashiyama_discounted_zero_restock_never_steals_paid_stat_slot(self):
        """
        #7 回归：折后 0 金且占岚山补货槽小件 (31015 偶然饮料, orig=30) 严禁抢付费属性大件补货槽或误标 0金·速领；
        真免费 (orig=0, 如 31056/31222) 稳居第 1 速领。
        """
        store_strat = dict(_base_strategy(), archetype="store", weekend_focus="store")
        shelf_base = [
            {"id": 31015, "num": 1, "price": 0, "orig_price": 30},
            {"id": 31008, "num": 1, "price": 80, "orig_price": 110},
            {"id": 31019, "num": 1, "price": 30, "orig_price": 60},
            {"id": 31011, "num": 1, "price": 30, "orig_price": 60},
        ]

        # 1) W6 周末 1200+ 折半（props=1400, gold=500, 岚山已补 1/6）：31015 必排在付费大件之后，无 arashiyama_restock_prio
        st_wk_500 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=42,
            round=29,
            round_type=2,
            weekend_day=2,
            gold=500,
            ps=120,
            main_char_id=1045,
            teammate_char_ids=[1011, 1038, 1041, 1019],
            char_talents={1041: {10411: 5}},
            item_restock_tbl={31008: 1},
            props={k: 1400 for k in range(101, 107)},
            prop_max={k: 2600 for k in range(101, 107)},
            store_ppa={0: 60, 1: 60, 2: 80, 3: 80, 4: 80, 5: 80},
            store_items=shelf_base,
        )
        raw_list = [
            {"id": 31015, "count": 1, "cat": "free", "kind": "free_urgent", "price": 0, "name": "偶然饮料"},
            {"id": 31008, "count": 1, "cat": "stat", "kind": "stat", "price": 80, "name": "全能饮料+"},
            {"id": 31019, "count": 1, "cat": "stat", "kind": "stat", "price": 30, "name": "投射秘籍"},
            {"id": 31011, "count": 1, "cat": "stat", "kind": "stat", "price": 30, "name": "专属饮料"},
        ]
        ord_500 = ev.order_items_for_arashiyama_restock(raw_list, st_wk_500, strategy=store_strat, avail_gold=500)
        ids_500 = [int(x["id"]) for x in ord_500]
        # 方案 B 统一单槽净 EV 尺子：31019(50.5/槽) 与 31011(48.4/槽) 严格排在 31015(40.1/槽) 之前，
        # 而高留金成本下 80 金 31008 仅 30.7/槽，不再机械凌驾于 0 金高净赚 31015 之上
        self.assertLess(ids_500.index(31019), ids_500.index(31015), f"高单槽付费大件 31019 须先于 31015: {ids_500}")
        self.assertLess(ids_500.index(31011), ids_500.index(31015), f"高单槽付费大件 31011 须先于 31015: {ids_500}")
        it_31015_500 = next(x for x in ord_500 if int(x["id"]) == 31015)
        self.assertNotEqual(it_31015_500.get("kind"), "free_urgent")

        # 2) 低金（gold=120）同阵容：买不起连补时 31015 同样不可压过可补货的 31019/31011
        st_wk_120 = dict(st_wk_500, gold=120)
        raw_low_g = [
            {"id": 31015, "count": 1, "cat": "free", "kind": "free_urgent", "price": 0, "name": "偶然饮料"},
            {"id": 31019, "count": 1, "cat": "stat", "kind": "stat", "price": 30, "name": "投射秘籍"},
            {"id": 31011, "count": 1, "cat": "stat", "kind": "stat", "price": 30, "name": "专属饮料"},
        ]
        ord_120 = ev.order_items_for_arashiyama_restock(raw_low_g, st_wk_120, strategy=store_strat, avail_gold=120)
        ids_120 = [int(x["id"]) for x in ord_120]
        self.assertEqual(ids_120[-1], 31015, f"120金低预算时 31015 不可压过 31019/31011: {ids_120}")

        # 3) 平日刷店前夜（R44, props=1400, gold=500）：extract_weekday_shop_items 与微窗不把 31015 置顶标 0金·速领
        st_r44 = dict(
            st_wk_500,
            exp_round=44,
            round=31,
            round_type=1,
            weekend_day=1,
            gold=500,
        )
        wd_items = ev.extract_weekday_shop_items(st_r44, scored_cmds=[], strategy=store_strat)
        wd_ids = [int(x["id"]) for x in wd_items]
        self.assertIn(31015, wd_ids)
        paid_wd_indices = [i for i, x in enumerate(wd_items) if int(x.get("price", 0) or 0) > 0]
        self.assertTrue(paid_wd_indices, f"R44 应推荐付费大件: {wd_items}")
        idx_31015_wd = wd_ids.index(31015)
        self.assertGreater(idx_31015_wd, max(paid_wd_indices), f"R44 31015 须排在付费大件后: {wd_items}")
        self.assertNotEqual(wd_items[idx_31015_wd].get("kind"), "free_urgent")
        badge_r44 = ev.extract_weekday_shop_badge(st_r44, scored_cmds=[], strategy=store_strat)
        self.assertNotIn("0金·速领 偶然饮料", badge_r44)
        self.assertIn("折0金", badge_r44)

        # 4) 同阵容加入真免费（orig_price=0, 如 31056/31222）：真免费稳居第 1 速领，付费大件居中，31015 殿后
        shelf_with_true_free = [
            {"id": 31056, "num": 1, "price": 0, "orig_price": 0},
            {"id": 31222, "num": 1, "price": 0, "orig_price": 0},
        ] + shelf_base
        st_r44_tf = dict(st_r44, store_items=shelf_with_true_free)
        wd_tf = ev.extract_weekday_shop_items(st_r44_tf, scored_cmds=[], strategy=store_strat)
        tf_ids = [int(x["id"]) for x in wd_tf]
        self.assertIn(tf_ids[0], (31056, 31222), f"真免费须稳居第 1 速领: {tf_ids}")
        self.assertEqual(wd_tf[0]["kind"], "free_urgent")
        self.assertEqual(tf_ids[-1], 31015, f"折0金 31015 须排在真免费与付费大件之后: {tf_ids}")

        # 5) 2027-01-02 回归：岚山 5/6 仅剩「折0金偶然饮料(31015)」+「药水(20金精力饮料+ / 0金精力饮料)」时，
        #    0金偶然饮料可合法触发岚山补给白嫖免费属性，须升格排在药水之前；且 0金精力饮料(31000)同样严格计入占槽机会成本
        st_r35_last_slot = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            gold=1221,
            ps=43,
            main_char_id=1039,
            teammate_char_ids=[1045, 1011, 1041, 1038],
            char_talents={1041: {10411: 5}},
            item_restock_tbl={31017: 2, 31016: 1, 31076: 2},
            props={101: 1287, 102: 1517, 103: 1796, 104: 1259, 105: 767, 106: 1231},
            prop_max={101: 2555, 102: 2575, 103: 2599, 104: 2295, 105: 2200, 106: 2627},
            store_ppa={0: 60, 1: 60, 2: 90, 3: 90, 4: 90, 5: 90},
            store_items=[
                {"id": 31001, "num": 2, "price": 20, "orig_price": 50},
                {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
            ],
        )
        ord_r35 = ev.order_items_for_arashiyama_restock(
            [
                {"id": 31001, "count": 1, "cat": "stamina", "kind": "potion", "price": 20, "name": "精力饮料+"},
                {"id": 31015, "count": 2, "cat": "free", "kind": "free_urgent", "price": 0, "name": "偶然饮料"},
            ],
            st_r35_last_slot,
            strategy=store_strat,
            avail_gold=1221,
        )
        self.assertEqual([int(x["id"]) for x in ord_r35], [31015, 31001], f"无付费大件时折0金偶然饮料须先于药水吃最后补给槽: {ord_r35}")
        self.assertTrue(bool(ord_r35[0].get("arashiyama_restock_prio")))
        self.assertTrue(bool(ord_r35[0].get("is_discounted_zero")))
        self.assertEqual(ord_r35[0].get("kind"), "free")

        # 5b) 付费大件 + 折0金偶然饮料 + 药水三混：付费大件① → 折0金偶然饮料② → 药水③（药水绝不可插在折0金偶然饮料前抢余槽）
        st_three_way = dict(
            st_r35_last_slot,
            item_restock_tbl={31016: 2, 31076: 2},
            store_items=[
                {"id": 31017, "num": 1, "price": 30, "orig_price": 60},
                {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
                {"id": 31001, "num": 1, "price": 20, "orig_price": 50},
            ],
        )
        ord_three = ev.order_items_for_arashiyama_restock(
            [
                {"id": 31001, "count": 1, "cat": "stamina", "kind": "potion", "price": 20, "name": "精力饮料+"},
                {"id": 31015, "count": 2, "cat": "free", "kind": "free", "price": 0, "name": "偶然饮料"},
                {"id": 31017, "count": 1, "cat": "stat", "kind": "stat", "price": 30, "name": "偶然饮料++"},
            ],
            st_three_way,
            strategy=store_strat,
            avail_gold=1221,
        )
        self.assertEqual([int(x["id"]) for x in ord_three], [31017, 31015, 31001], f"三混顺序须为 付费大件→折0金属性→药水: {ord_three}")

        # 5c) 0金精力饮料(31000, orig=30) 即使在 0金预算且货架仅剩 0金偶然饮料(31015) 时，占槽机会成本也严格 > 0
        st_zero_gold_slot = dict(
            st_r35_last_slot,
            gold=0,
            store_items=[
                {"id": 31000, "num": 2, "price": 0, "orig_price": 30},
                {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
            ],
        )
        self.assertTrue(ev.can_item_consume_arashiyama_slot(st_zero_gold_slot["store_items"][0], st_zero_gold_slot))
        opp_zero_pot = ev.calc_arashiyama_slot_opp_cost(
            st_zero_gold_slot,
            st_zero_gold_slot["store_items"],
            [{"id": 31000, "qty": 1, "price": 0}],
            strategy=store_strat,
        )
        self.assertGreater(opp_zero_pot, 5.0, f"0金精力饮料(31000) 抢占 0金偶然饮料补给槽须计正机会成本: {opp_zero_pot}")

    def test_w5_sunday_tight_cash_dual_order_prioritizes_bitter_drink_and_heavy_work_for_w6_festival(self):
        """任务 #5 回归：W5 周日 34 金低现金残局双序评估（先买药 vs 先投资），杜绝 31011 抢走 30 金饿死 31073 苦味饮料并放弃重打工。"""
        store_strat = dict(_base_strategy(), archetype="store")
        st_w5_tight = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round=25,
            round_type=2,
            weekend_day=2,
            ps=55,
            max_ps=130,
            gold=34,
            temperature=-12,
            main_char_id=1019,
            teammate_char_ids=[1038, 1041, 1011, 1047],
            normal_store_buy_cnt=75,
            item_restock_tbl={31024: 2, 31008: 2},
            building_levels_by_mat={21: 6, 22: 12, 23: 9},
            store_ppa={0: 15, 1: 15, 2: 35, 3: 30, 4: 30, 5: 30},
            store_extra_effect_pct=12,
            props={k: 1350 for k in range(101, 107)},
            prop_max={k: 2400 for k in range(101, 107)},
            note_egg_seen=True,
            store_items=[
                {"id": 31073, "num": 2, "price": 30, "orig_price": 60},  # 苦味饮料 (+80体/-10属性)
                {"id": 31011, "num": 2, "price": 30, "orig_price": 60},  # 专属饮料
                {"id": 31076, "num": 2, "price": 30, "orig_price": 60},  # 特调专属饮料
                {"id": 31007, "num": 2, "price": 40, "orig_price": 80},  # 全能饮料
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv = ev.evaluate_weekend_and_shop(st_w5_tight, store_strat)
        buys = adv.get("recommended_shop_buys") or []
        buy_ids = [int(b["id"]) for b in buys]
        hl = str(adv.get("headline") or "")
        self.assertEqual(adv.get("best_act"), (8, 20), f"34金残局应先买苦味饮料并执行周日重打工: {adv}")
        self.assertIn(31073, buy_ids, f"34金残局必须买 31073 苦味饮料救命: {buys}")
        self.assertNotIn(31011, buy_ids, f"31011 不可抢走 30 金饿死 31073: {buys}")
        self.assertIn("苦味饮料", hl)
        self.assertIn("重打工", hl)

    def test_ch6_r43_unconditional_defer_to_r44_even_with_max_buildings_and_ch7_unaffected(self):
        """任务 #8 回归：大师模式 ch6 R43 即使三建筑满级也无条件留到 R44 周二刷店前夜扫货；R44 立即解封；ch7 R43 终战清仓不受影响。"""
        store_strat = dict(_base_strategy(), archetype="store")
        shelf_r43 = [
            {"id": 30035, "num": 1, "price": 0, "orig_price": 0},    # 白神的笔记 (0金吃PPA)
            {"id": 31015, "num": 1, "price": 0, "orig_price": 30},   # 偶然饮料 (折0金吃PPA)
            {"id": 31032, "num": 2, "price": 50, "orig_price": 100}, # 运控秘籍+ (付费吃PPA)
            {"id": 31077, "num": 2, "price": 50, "orig_price": 100}, # 特调专属饮料+ (付费吃PPA)
            {"id": 31016, "num": 2, "price": 25, "orig_price": 50},  # 偶然饮料+ (付费吃PPA)
        ]
        st_ch6_r43 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=43,
            round=30,
            round_type=3,
            gold=500,
            ps=120,
            main_char_id=1019,
            teammate_char_ids=[1038, 1041, 1011, 1047],
            building_levels_by_mat={21: 6, 22: 12, 23: 9},
            store_ppa={0: 15, 1: 15, 2: 35, 3: 30, 4: 30, 5: 30},
            store_extra_effect_pct=12,
            props={k: 1350 for k in range(101, 107)},
            prop_max={k: 2400 for k in range(101, 107)},
            store_items=shelf_r43,
        )
        # 1) ch6 R43 全建筑满级：0金吃PPA赠礼与付费吃PPA属性货均无条件延后
        self.assertFalse(ev.has_pending_blizzard_shop_ppa_growth(st_ch6_r43))
        self.assertTrue(ev.is_blizzard_deferred_free_gift(shelf_r43[0], st_ch6_r43))
        self.assertTrue(ev.is_blizzard_deferred_free_gift(shelf_r43[1], st_ch6_r43))
        self.assertIsNone(ev.eval_weekday_store_stat_buy_advice(st_ch6_r43, shelf_r43, strategy=store_strat))

        # 2) 切到 ch6 R44 周二刷店前夜：立即全部解封推荐
        st_ch6_r44 = dict(st_ch6_r43, exp_round=44, round=31, round_type=1)
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_r43[0], st_ch6_r44))
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_r43[1], st_ch6_r44))
        adv_r44 = ev.eval_weekday_store_stat_buy_advice(st_ch6_r44, shelf_r43, strategy=store_strat)
        self.assertIsNotNone(adv_r44)
        cand_ids_r44 = {int(x["id"]) for x in (adv_r44.get("candidates") or [])}
        self.assertTrue(cand_ids_r44.issuperset({31032, 31077, 31016}), f"R44 应解封全部吃 PPA 属性货: {cand_ids_r44}")

        # 3) ch7 R43 终战清仓不受影响
        st_ch7_r43 = dict(st_ch6_r43, chapter_cfg_id=7, left_round=0)
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_r43[0], st_ch7_r43))
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_r43[1], st_ch7_r43))

    def test_w7_post_refresh_r45_to_r47_defer_sweep_until_final_weekend_ch6_and_ch5(self):
        """第七周 R45~R47（周三刷新终店 store_id=23 后至周五）：无特殊情况不提前扫属性货，统一留到周末最后一场比赛前清仓；R44 刷店前夜不变。"""
        import hud_badges as hb

        store_strat = ev.load_strategy("store_flow")
        shelf_ch6 = [
            {"id": 30035, "num": 1, "price": 0, "orig_price": 0},    # 白神的笔记 (0金吃PPA)
            {"id": 31015, "num": 1, "price": 0, "orig_price": 30},   # 偶然饮料 (折0金吃PPA)
            {"id": 30057, "num": 1, "price": 15, "orig_price": 30},  # 白神 2★ 付费超强力商品
            {"id": 31032, "num": 2, "price": 50, "orig_price": 100}, # 运控秘籍+
            {"id": 31077, "num": 2, "price": 50, "orig_price": 100}, # 特调专属饮料+
            {"id": 31016, "num": 2, "price": 25, "orig_price": 50},  # 偶然饮料+
            {"id": 31002, "num": 2, "price": 25, "orig_price": 50},  # 精力饮料+ (+45体，用于测 R46 低体救训不误伤)
        ]
        st_base_ch6 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=44,
            round=31,
            round_type=1,
            gold=680,
            ps=120,
            main_char_id=1019,
            teammate_char_ids=[1038, 1041, 1045, 1047],
            char_talents={1045: {104501: 5, 10451: 1, 10452: 1}, 1041: {104101: 5, 10411: 1, 10412: 1}},
            building_levels_by_mat={21: 6, 22: 12, 23: 9},
            store_ppa={0: 15, 1: 15, 2: 35, 3: 30, 4: 30, 5: 30},
            store_extra_effect_pct=12,
            props={k: 1350 for k in range(101, 107)},
            prop_max={k: 2400 for k in range(101, 107)},
            store_items=shelf_ch6,
        )

        # 1) R44 周二刷店前夜：照常扫货，不受影响
        adv_r44 = ev.eval_weekday_store_stat_buy_advice(st_base_ch6, shelf_ch6, strategy=store_strat)
        self.assertIsNotNone(adv_r44)
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_ch6[0], st_base_ch6))
        self.assertFalse(hb._is_blizzard_deferred_free_gift_for_hud(shelf_ch6[0], st_base_ch6, ev.BLIZZARD_STORE_ITEM_CATALOG))

        # 2) R45(周三比赛日) / R46(周四末训) / R47(周五比赛日)：即使三建筑满级且 680 金富余，均不提前扫属性货与 0 金属性赠礼
        for er_w7, rt_w7 in ((45, 3), (46, 1), (47, 3)):
            st_w7 = dict(st_base_ch6, exp_round=er_w7, round=er_w7 - 13, round_type=rt_w7)
            self.assertIsNone(
                ev.eval_weekday_store_stat_buy_advice(st_w7, shelf_ch6, strategy=store_strat),
                f"ch6 R{er_w7} 不应提前推付费属性货/白神特供",
            )
            self.assertTrue(
                ev.is_blizzard_deferred_free_gift(shelf_ch6[0], st_w7),
                f"ch6 R{er_w7} 0金白神笔记应延后至周末清仓",
            )
            self.assertTrue(
                ev.is_blizzard_deferred_free_gift(shelf_ch6[1], st_w7),
                f"ch6 R{er_w7} 折0金属性货应延后至周末清仓",
            )
            self.assertTrue(
                hb._is_blizzard_deferred_free_gift_for_hud(shelf_ch6[0], st_w7, ev.BLIZZARD_STORE_ITEM_CATALOG),
                f"HUD 兜底在 ch6 R{er_w7} 也应同步延后 0 金属性赠礼",
            )
            wd_items_w7 = ev.extract_weekday_shop_items(st_w7, [], strategy=store_strat)
            stat_kinds = [x for x in wd_items_w7 if x.get("kind") in ("stat", "special", "free")]
            self.assertEqual(stat_kinds, [], f"ch6 R{er_w7} extract_weekday_shop_items 不应推扫货: {wd_items_w7}")

        # 3) R45 龙宫寺买单末日(377 剩余 1 天)：特殊情况照常豁免解封，避免过期浪费免单
        st_r45_spree = dict(st_base_ch6, exp_round=45, round=32, round_type=3, active_states={377}, state_rounds={377: 1})
        self.assertIsNotNone(ev.eval_weekday_store_stat_buy_advice(st_r45_spree, shelf_ch6, strategy=store_strat))
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_ch6[0], st_r45_spree))

        # 4) R46 周四末训低体救训：刚需神之庇佑解封高危大训不被误伤，同时不顺带推属性货扫货
        shelf_r46_zf = list(shelf_ch6) + [{"id": 31049, "num": 1, "price": 35, "orig_price": 70}]
        st_r46_low_ps = dict(st_base_ch6, exp_round=46, round=33, round_type=1, ps=20, store_items=shelf_r46_zf)
        scored_r46 = [
            {
                "idx": 0,
                "name": "💤休息",
                "score": 45.0,
                "raw_zero_fail_score": 0.0,
                "sat_risk_ev": 0.0,
                "cmd": {"fail_rate": 0, "ps": 75},
            },
            {
                "idx": 1,
                "name": "1号·投篮",
                "score": -20.0,
                "raw_zero_fail_score": 210.0,
                "sat_risk_ev": 0.0,
                "cmd": {"fail_rate": 68, "ps": -26},
            },
        ]
        wd_r46_low = ev.extract_weekday_shop_items(st_r46_low_ps, scored_r46, strategy=store_strat)
        self.assertIn(31049, [int(x["id"]) for x in wd_r46_low], f"R46 解封高危大训的神之庇佑应照常推荐: {wd_r46_low}")
        self.assertTrue(
            {int(x["id"]) for x in wd_r46_low}.isdisjoint({30035, 31015, 30057, 31032, 31077, 31016}),
            f"R46 买庇佑时仍不得夹带提前扫属性货: {wd_r46_low}",
        )
        ctx_r46 = ev.get_upcoming_schedule_context(st_r46_low_ps, strategy=store_strat)
        self.assertIn("留决赛前清仓", str(ctx_r46.get("hud_lookahead") or ""))

        # 5) R49 决赛前终局清仓：全部解封正常清仓
        st_r49 = dict(st_base_ch6, exp_round=49, round=35, round_type=3, left_round=0)
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_ch6[0], st_r49))
        clr_r49 = ev.plan_final_match_shop_clearance(st_r49, store_strat)
        self.assertTrue(
            {int(x["id"]) for x in (clr_r49.get("items") or [])}.intersection({31032, 31077, 31016, 30057}),
            f"R49 决赛前应正常清仓扫货: {clr_r49}",
        )

        # 6) 老剧本 ch5 商店流同口径：R44 正常扫，R43/R45/R46/R47 延后不扫，R48 清仓放开
        shelf_ch5 = [
            {"id": 1002, "num": 2, "price": 70, "orig_price": 100},  # 力量秘籍+ (老剧本属性书)
            {"id": 1022, "num": 2, "price": 70, "orig_price": 100},  # 速度秘籍+
        ]
        st_ch5_base = {
            "chapter_cfg_id": 5,
            "season_id": 1,
            "exp_round": 44,
            "round": 31,
            "round_type": 1,
            "gold": 680,
            "ps": 120,
            "ps_max": 130,
            "main_char_id": 1019,
            "teammate_char_ids": [1038, 1041, 1011, 1047],
            "props": {k: 900 for k in range(101, 107)},
            "prop_max": {k: 2400 for k in range(101, 107)},
            "active_states": set(),
            "state_rounds": {},
            "store_items": shelf_ch5,
        }
        self.assertIsNotNone(ev.eval_weekday_store_stat_buy_advice(st_ch5_base, shelf_ch5, strategy=store_strat))
        for er_c5, rt_c5 in ((43, 3), (45, 3), (46, 1), (47, 3)):
            st_c5 = dict(st_ch5_base, exp_round=er_c5, round=er_c5 - 13, round_type=rt_c5)
            self.assertIsNone(
                ev.eval_weekday_store_stat_buy_advice(st_c5, shelf_ch5, strategy=store_strat),
                f"ch5 R{er_c5} 应延后不扫属性货",
            )

        # 7) 雪原 ch6 W7 R45~R47 动态留金曲线：单调凹且不再跌回 ch5 的 0.52 死斜率
        st_kg_46 = dict(st_base_ch6, exp_round=46, round=33, round_type=1)
        st_kg_47 = dict(st_base_ch6, exp_round=47, round=34, round_type=3)
        kg_vals = [ev.calc_keep_gold_ev(g, st_kg_46, strategy=store_strat) for g in range(0, 1201, 100)]
        diffs = [kg_vals[i + 1] - kg_vals[i] for i in range(len(kg_vals) - 1)]
        for i in range(len(diffs)):
            self.assertGreater(diffs[i], 0.0)
            if i + 1 < len(diffs):
                self.assertGreaterEqual(diffs[i] + 1e-6, diffs[i + 1], f"R46 留金须保持凹性: {diffs}")
        # 带满配商店阵容(1038/1041/1045/1047 + 35% PPA) 时，前 200 金边际价值明显高于 ch5 死斜率 0.52
        self.assertGreater(diffs[1] / 100.0, 0.70, f"R46 ch6 商店流留金边际不应跌回 0.52 死斜率: {diffs}")
        # R47 少了 1 场未结算比赛金(+70)，同等现金下留金价值 >= R46
        self.assertGreaterEqual(
            ev.calc_keep_gold_ev(600, st_kg_47, strategy=store_strat),
            ev.calc_keep_gold_ev(600, st_kg_46, strategy=store_strat),
        )

    def test_r48_heavy_work_to_r49_final_clearance_not_pruned_when_store_popup_closed(self):
        """任务 #9 回归：ch6 R48 玩家关闭商店弹窗切回周六主界面（store_open=False）时，服务端商店仍开放，重打工不可被整条剪枝且稳压街机，多件清仓文案准确区分单件与总实增。"""
        store_strat = self._load_store_strat()
        r48_shelf = [
            {"id": 31036, "num": 1, "price": 50, "orig_price": 100},  # 体能秘籍+
            {"id": 31008, "num": 2, "price": 55, "orig_price": 110},  # 全能饮料+
            {"id": 31039, "num": 1, "price": 30, "orig_price": 60},   # 意识秘籍
            {"id": 31027, "num": 2, "price": 30, "orig_price": 60},   # 防守秘籍×2
            {"id": 31023, "num": 2, "price": 30, "orig_price": 60},   # 弹跳秘籍×2
            {"id": 31050, "num": 1, "price": 50, "orig_price": 100},  # 神之庇佑+
            {"id": 31000, "num": 2, "price": 15, "orig_price": 30},   # 精力饮料×2
        ]
        st_r48 = self._make_top_store_ch6_state(
            exp_round=48,
            round=33,
            round_type=2,
            weekend_day=1,
            ps=72,
            max_ps=130,
            gold=126,
            store_open=False,
            store_feature_open=True,
            normal_store_buy_cnt=113,
            item_restock_tbl={31039: 1},
            store_ppa={0: 28, 1: 28, 2: 56, 3: 56, 4: 56, 5: 56},
            props={101: 1745, 102: 2504, 103: 1484, 104: 1997, 105: 1330, 106: 1425},
            prop_max={k: 3000 for k in range(101, 107)},
            store_items=r48_shelf,
            minigame_list=[{"idx": 1, "game_id": 14, "price": 100, "mates": 0}],
            gashapon_list=[{"idx": 1, "cfg_id": 30005, "price": 60, "mates": 0, "trans_id_list": []}],
        )
        adv = ev.evaluate_weekend_and_shop(st_r48, store_strat)
        aev = adv["act_ev_map"]
        self.assertIn((8, 20), aev, f"store_open=False 时重打工 (8, 20) 绝不可被剪枝: {aev}")
        self.assertEqual(adv.get("best_act"), (8, 20), f"R48 现金126金重打工应稳居首选: {adv}")
        self.assertGreater(
            aev[(8, 20)]["total_ev"],
            aev[(3, 6)]["total_ev"] + 50.0,
            f"重打工 EV 应远超街机: heavy={aev[(8, 20)]}, arcade={aev[(3, 6)]}",
        )
        self.assertIn("重打工", adv["headline"])
        self.assertIn("决赛前🛒", adv["headline"])
        # 若清仓文案出现 ×2 多件商品，必须标明「单件...·共实+...」避免混淆
        hl = str(adv.get("headline") or "")
        if "×2(" in hl:
            self.assertIn("单件", hl)
            self.assertIn("共实+", hl)

    def test_w1_sunday_defers_ppa_milk_and_r8_shirakami_drink_beats_milk_plus_restockable_drink(self):
        """
        2026-12-27 实机回归（W1 周日 R7 + W2 周一 R8）：
        1) W1 周日 (R7, ps=38, gold=184, 餐车 Lv3 未满级) 商店含 31200 牧场牛奶(40金, 吃PPA) + 30049 白神特制饮料(0金) + 31045 器材手册(50金)：
           牧场牛奶不得提前在 W1 周日催买（延后至 W2 更高 PPA 窗口），而不吃 PPA 的 31045 器材手册仍允许早买；
        2) W2 周一 (R8, ps=38, gold=128, 含 1045 白神 + 1011 羽田 + 1041 岚山) 货架同时有 30049 白神特制饮料(0金,+70体,不占槽)、
           31200 牧场牛奶(40金,+60体+30PPA,占槽) 与 31000 精力饮料(原30折0,+20体,占槽)：
           必须优先推 30049 白神特制饮料，绝不再被 31200+31000 组合反超后被羽田单步裁成只剩 31000 精力饮料；
        3) 凹函数延迟期权场景（top 非休息且非高危）下 30049 同样完胜占岚山槽的 31000；
        4) 货架无 30049 仅有 31000 时，低体仍可正常用 31000 救训（零误杀）。
        """
        import json

        with open(os.path.join(PROJECT_ROOT, "strategies", "store_flow.json"), encoding="utf-8") as f:
            store_strat = json.load(f)

        shelf = [
            {"id": 31200, "num": 1, "price": 40},
            {"id": 31128, "num": 2, "price": 15},
            {"id": 31040, "num": 1, "price": 70},
            {"id": 31045, "num": 1, "price": 50},
            {"id": 31110, "num": 1, "price": 40},
            {"id": 30049, "num": 1, "price": 0},
            {"id": 31124, "num": 2, "price": 15},
            {"id": 31000, "num": 2, "price": 0},
        ]
        # 1) W1 周日 (R7)
        st_r7 = self._make_top_store_ch6_state(
            exp_round=7,
            round=7,
            round_type=2,
            weekend_day=2,
            ps=38,
            max_ps=130,
            gold=184,
            main_char_id=1046,
            teammate_char_ids=[1045, 1011, 1041, 1019],
            building_levels_by_mat={21: 0, 22: 3, 23: 2},
            store_ppa={0: 0, 1: 0, 2: 10, 3: 10, 4: 10, 5: 10},
            supactor_trammel={11010: 25, 32003: 30, 16004: 32, 35002: 45, 36004: 35},
            store_items=shelf,
            gashapon_list=[{"idx": 1, "cfg_id": 30025, "price": 80, "mates": 0}],
        )
        adv_r7 = ev.evaluate_weekend_and_shop(st_r7, store_strat)
        buys_r7_ids = [int(b["id"]) for b in (adv_r7.get("recommended_shop_buys") or [])]
        self.assertNotIn(31200, buys_r7_ids, f"W1 周日餐车未满级不得提前推 31200 牧场牛奶: {adv_r7}")
        self.assertNotIn(31000, buys_r7_ids, f"W1 周日不得提前推占槽 31000 精力饮料: {adv_r7}")

        # 2) W2 周一 (R8) 低体救训实机现场
        st_r8 = self._make_top_store_ch6_state(
            exp_round=8,
            round=6,
            round_type=1,
            weekend_day=0,
            ps=38,
            max_ps=130,
            gold=128,
            main_char_id=1046,
            teammate_char_ids=[1045, 1011, 1041, 1019],
            building_levels_by_mat={21: 1, 22: 4, 23: 3},
            store_ppa={0: 0, 1: 0, 2: 15, 3: 10, 4: 10, 5: 10},
            supactor_trammel={11010: 31, 32003: 43, 16004: 45, 35002: 58, 36004: 35},
            store_items=shelf,
        )
        scored_r8 = [
            {"idx": 4, "name": "4号·体能", "score": 116.8, "raw_zero_fail_score": 136.0, "sat_risk_ev": 0.0, "reasons": "失败率9%", "cmd": {"fail_rate": 9, "ps": -18}},
            {"idx": 0, "name": "💤休息", "score": 81.2, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "reasons": "⚡精力+70~80", "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 6, "name": "6号·意识", "score": 49.6, "raw_zero_fail_score": 49.6, "sat_risk_ev": 0.0, "reasons": "回体+4", "cmd": {"fail_rate": 0, "ps": 4}},
            {"idx": 1, "name": "1号·投射", "score": -2.8, "raw_zero_fail_score": 62.9, "sat_risk_ev": 0.0, "reasons": "失败率31%", "cmd": {"fail_rate": 31, "ps": -21}},
        ]
        items_r8 = ev.extract_weekday_shop_items(st_r8, scored_r8, strategy=store_strat)
        pot_items_r8 = [x for x in items_r8 if x.get("kind") == "potion"]
        self.assertTrue(pot_items_r8, f"R8 低体应推荐买药: {items_r8}")
        self.assertEqual(pot_items_r8[0]["id"], 30049, f"必须首选不占槽 30049 白神特制饮料而非 31000/31200: {items_r8}")
        self.assertNotIn(31000, [x["id"] for x in items_r8], f"有 30049 时绝不推占槽 31000 精力饮料: {items_r8}")

        # 3) 非高危凹函数延迟期权场景：30049 同样完胜占槽 31000
        scored_concave = [
            {"idx": 4, "name": "4号·体能", "score": 100.0, "raw_zero_fail_score": 100.0, "sat_risk_ev": 0.0, "reasons": "", "cmd": {"fail_rate": 0, "ps": -20}},
            {"idx": 2, "name": "2号·弹跳", "score": 95.0, "raw_zero_fail_score": 122.0, "sat_risk_ev": 0.0, "reasons": "", "cmd": {"fail_rate": 5, "ps": -18}},
        ]
        st_r8_only_zero = dict(st_r8, store_items=[{"id": 30049, "num": 1, "price": 0}, {"id": 31000, "num": 2, "price": 0}])
        adv_conc = ev.eval_weekday_stamina_potion_advice(st_r8_only_zero, st_r8_only_zero["store_items"], scored_cmds=scored_concave, strategy=store_strat)
        self.assertIsNotNone(adv_conc)
        self.assertEqual(adv_conc["pot"]["id"], 30049, f"凹函数场景下 30049 仍必须压过占槽 31000: {adv_conc}")

        # 4) 无 30049 仅有 31000 时，低体仍正常放行 31000 救训（零误杀）
        st_r8_no_shira = dict(st_r8, store_items=[{"id": 31000, "num": 2, "price": 0}])
        adv_only_31000 = ev.eval_weekday_stamina_potion_advice(st_r8_no_shira, st_r8_no_shira["store_items"], scored_cmds=scored_r8, strategy=store_strat)
        self.assertIsNotNone(adv_only_31000)
        self.assertEqual(adv_only_31000["pot"]["id"], 31000)

    def test_bond_book_haneda_shimizu_upgrade_ev_calibration(self):
        """
        2026-12-27 实机日志实锤（31045 器材手册 +5 触发 1011 羽田升阶直接翻倍为 +10 全员熟度）：
        - 无羽田/清水时保持基础 EV 零漂移；
        - 带 1011 羽田时 31045(+5→+10)、31043(+10→+15)、31044(+15→+20) 均正确计入升阶期望 EV；
        - 带 1023 清水仅对蓝/紫档 (+5/+10) 生效，金档 (+15) 不越权。
        """
        import json

        with open(os.path.join(PROJECT_ROOT, "strategies", "store_flow.json"), encoding="utf-8") as f:
            store_strat = json.load(f)

        base_tr = {11010: 44, 32003: 43, 16004: 45, 35002: 58, 36004: 48}
        st_plain = self._make_top_store_ch6_state(
            exp_round=9, round=7, round_type=1, gold=128,
            main_char_id=1046, teammate_char_ids=[1045, 1041, 1019, 1038],
            supactor_trammel=base_tr,
        )
        st_haneda = dict(st_plain, teammate_char_ids=[1045, 1011, 1041, 1019])
        st_shimizu = dict(st_plain, teammate_char_ids=[1045, 1023, 1041, 1019])

        ev_plain_5 = ev.calc_shop_bond_item_ev(31045, 50, st_plain, strategy=store_strat)["ev"]
        ev_haneda_5 = ev.calc_shop_bond_item_ev(31045, 50, st_haneda, strategy=store_strat)["ev"]
        ev_shimizu_5 = ev.calc_shop_bond_item_ev(31045, 50, st_shimizu, strategy=store_strat)["ev"]
        self.assertGreater(ev_haneda_5, ev_plain_5 + 10.0, f"羽田应显著抬升 31045 期望 EV: plain={ev_plain_5}, haneda={ev_haneda_5}")
        self.assertGreater(ev_shimizu_5, ev_plain_5 + 5.0, f"清水应抬升蓝档 31045 期望 EV: plain={ev_plain_5}, shimizu={ev_shimizu_5}")
        self.assertGreater(ev_haneda_5, ev_shimizu_5)

        ev_plain_15 = ev.calc_shop_bond_item_ev(31044, 110, st_plain, strategy=store_strat)["ev"]
        ev_shimizu_15 = ev.calc_shop_bond_item_ev(31044, 110, st_shimizu, strategy=store_strat)["ev"]
        self.assertEqual(ev_shimizu_15, ev_plain_15, "清水不升金档 31044(+15)")

    def test_tier1_enhanced_gacha_exact_values_and_ppa_bubble_alignment(self):
        """
        2026-12-27 实机扭蛋流连抽截图回归（消除常规增强 tier=1 粗乘 1.25 导致基数与雪原 PPA 紫字双偏）：
        - 意识猛增增强 (101430 / 30150): 基数 100+30=130，金档 PPA 15% 下精确为 +130(+19)（旧 125(+18)）；
        - 防守增加增强 (1006 / 30076): 基数 30+6=36，蓝档 PPA 35% 下精确为 +36(+12)（旧 38(+13)）；
        - 紫单维 30082 -> +58、金单维 30088 -> +86、彩单维 30136 -> +127、紫升级包 30106 -> +40；
        - OCR 显式传 enh_extra_gain 时严禁二次叠乘 1.25；30057 防守暴涨稳落金档 bucket 3 且精确显示 +200。
        """
        st_g = {
            "chapter_cfg_id": 6,
            "round": 12,
            "round_type": 1,
            "weekend_day": 1,
            "ps": 97,
            "ps_max": 130,
            "gold": 461,
            "props": {101: 400, 102: 400, 103: 400, 104: 400, 105: 400, 106: 400},
            "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
            "gasha_ppa": {1: 35, 2: 35, 3: 15, 4: 0},
            "active_states": set(),
            "state_rounds": {},
            "focus_levels": {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1},
        }
        # 日志模式与 OCR 模式结果完全一致
        ev_log_s, tag_log_s, _ = ev.calc_gashapon_dynamic_ev(30150, 85, 0, st_g)
        ev_ocr_s, tag_ocr_s, _ = ev.calc_gashapon_dynamic_ev(101430, 85, 0, st_g, visual_override={"upgrade_tier": 1, "enh_extra_gain": 30})
        self.assertIn("意识+130(+19)", tag_log_s)
        self.assertIn("意识+130(+19)", tag_ocr_s)
        self.assertEqual(ev_log_s, ev_ocr_s)

        ev_log_d, tag_log_d, _ = ev.calc_gashapon_dynamic_ev(30076, 45, 0, st_g)
        ev_ocr_d, tag_ocr_d, _ = ev.calc_gashapon_dynamic_ev(1006, 45, 0, st_g, visual_override={"enh_extra_gain": 6})
        self.assertIn("防守+36(+12)", tag_log_d)
        self.assertIn("防守+36(+12)", tag_ocr_d)
        self.assertEqual(ev_log_d, ev_ocr_d)

        # 其余实锤常规增强系列
        self.assertIn("防守+58(+20)", ev.calc_gashapon_dynamic_ev(30082, 80, 0, st_g)[1])
        self.assertIn("防守+86(+12)", ev.calc_gashapon_dynamic_ev(30088, 100, 0, st_g)[1])
        self.assertIn("体能+127", ev.calc_gashapon_dynamic_ev(30136, 120, 0, st_g)[1])
        self.assertIn("Lv+2&+40(+14)", ev.calc_gashapon_dynamic_ev(30106, 80, 0, st_g)[1])

        # OCR 覆盖未入静态表的常规增强卡（如蓝升级包 1042 +8）：精准 20+8=28，绝不二次乘 1.25
        _, tag_blue_up, _ = ev.calc_gashapon_dynamic_ev(1042, 60, 0, st_g, visual_override={"enh_extra_gain": 8})
        self.assertIn("Lv+1&+28(+9)", tag_blue_up)

        # 30057 防守暴涨稳落金档 bucket 3 且精确显示 +200(+30)
        self.assertEqual(ev._BLIZZARD_GASHA_TIER_BY_BASE_ID.get(30057), 3)
        self.assertIn("防守+200(+30)", ev.calc_gashapon_dynamic_ev(30057, 90, 0, st_g)[1])

    def test_blizzard_gacha_w1_diner_lv3_lookahead_and_non_gacha_zero_drift(self):
        """第 2 刀回归：雪原扭蛋流 W1 餐车 Lv0->1 / Lv1->2 阶梯前瞻领先营舍与球场，餐车达 Lv3 后营舍反超，且训练/商店流零漂移。"""
        gacha_strat = ev.load_strategy("gacha_flow")
        train_strat = _base_strategy()
        store_strat = ev.load_strategy("store_flow")

        def _mk_w1(er: int, lvs: dict):
            return _make_blizzard_state(
                chapter_cfg_id=6, exp_round=er, round=er, round_type=1,
                ps=100, ps_max=130, gold=150, temperature=-30,
                props={k: 450 for k in range(101, 107)}, prop_max={k: 1300 for k in range(101, 107)},
                main_char_id=1001, teammate_char_ids=[1021, 1029, 1036, 1037],
                building_levels_by_mat=dict(lvs), building_materials={21: 0, 22: 0, 23: 0},
                season_enhance_total_lv=110,
            )

        # 1) W1 (ER=1/3) 餐车 Lv0 与 Lv1 均领先营舍与球场，且不畸形碾压超大彩训 (<90 EV)
        for lv_i in (0, 1):
            st_w1 = _mk_w1(2, {21: lv_i, 22: lv_i, 23: lv_i})
            ev_camp = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 12}), st_w1, gacha_strat)["ev"]
            ev_diner = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 12}), st_w1, gacha_strat)["ev"]
            ev_court = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 12}), st_w1, gacha_strat)["ev"]
            self.assertGreater(ev_diner, ev_camp + 15.0, f"W1 lv={lv_i} diner must beat camp")
            self.assertGreater(ev_diner, ev_court + 8.0, f"W1 lv={lv_i} diner must beat court")
            self.assertLess(ev_diner, 85.0, f"W1 lv={lv_i} diner lookahead must stay bounded")

        # 2) W1 餐车达 Lv3 后营舍立即反超餐车；进入 W2 (ER=8) 阶梯前瞻自动退出、营舍在 Lv1+ 领先餐车
        st_d3 = _mk_w1(4, {21: 1, 22: 3, 23: 1})
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 12}), st_d3, gacha_strat)["ev"],
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 12}), st_d3, gacha_strat)["ev"] + 10.0,
        )
        st_w2_lv1 = _mk_w1(8, {21: 1, 22: 1, 23: 1})
        st_w1_lv1 = _mk_w1(2, {21: 1, 22: 1, 23: 1})
        ev_diner_w1_lv1 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 12}), st_w1_lv1, gacha_strat)["ev"]
        ev_diner_w2_lv1 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 12}), st_w2_lv1, gacha_strat)["ev"]
        ev_camp_w1_lv1 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 12}), st_w1_lv1, gacha_strat)["ev"]
        ev_camp_w2_lv1 = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={21: 12}), st_w2_lv1, gacha_strat)["ev"]
        self.assertGreater(ev_diner_w1_lv1, ev_diner_w2_lv1 + 15.0)
        self.assertGreater(ev_camp_w2_lv1, ev_camp_w1_lv1 + 5.0)

        # 3) training / store 非扭蛋流严格不吃扭蛋餐车阶梯前瞻（球场 Lv0 仍大于餐车 Lv0）
        st_tr = _mk_w1(1, {21: 0, 22: 0, 23: 0})
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={23: 12}), st_tr, train_strat)["ev"],
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 12}), st_tr, train_strat)["ev"],
        )
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={22: 12}), st_tr, store_strat)["ev"],
            0.0,
        )

    def test_blizzard_gacha_w1_work_stockpile_t0_pass_and_w2_allowance_last_chance(self):
        """第 3 刀回归：雪原扭蛋流 W1 低营舍压普通属性蛋推重打工、放行 T0 核心蛋、W2 周日末班车博补助叠加，W3+ 补助清零且低金/叠满不盲赌。"""
        gacha_strat = ev.load_strategy("gacha_flow")
        talents = {
            1021: {"lv": 7, "hk": 2},
            1029: {"lv": 7, "hk": 2},
            1036: {"lv": 7, "hk": 1},
            1037: {"lv": 7, "hk": 1},
        }
        # 1) W1 周五 (R5) 低营舍期普通金蛋让位重打工，T0 核心蛋 (30052/30048/30057/30152) 全部绝对放行
        st_r5_base = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=5, round=5, round_type=1, weekday_outing=True,
            ps=107, ps_max=130, gold=358, temperature=-6,
            props={101: 346, 102: 666, 103: 326, 104: 509, 105: 269, 106: 419},
            prop_max={k: 1300 for k in range(101, 107)},
            main_char_id=1024, teammate_char_ids=[1029, 1037, 1021, 1036], char_talents=talents,
            building_levels_by_mat={21: 3, 22: 2, 23: 2},
            gasha_ppa={1: 25, 2: 25, 3: 15, 4: 15},
            work_data={104: {"gold": 80, "ps": 0}, 105: {"gold": 140, "ps": -25}},
        )
        res_r5_norm = ev.evaluate_weekend_and_shop(
            dict(st_r5_base, gashapon_list=[
                {"idx": 1, "cfg_id": 30020, "price": 90, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30064, "price": 50, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30140, "price": 50, "bought": 0, "mates": 0},
            ]),
            gacha_strat,
        )
        self.assertIn(res_r5_norm.get("blizzard_best_act") or res_r5_norm.get("best_act"), ((10, 105), (8, 20)))

        for t0_cid, t0_p in ((30052, 110), (30048, 90), (30057, 90), (30152, 90)):
            res_t0 = ev.evaluate_weekend_and_shop(
                dict(st_r5_base, gashapon_list=[
                    {"idx": 1, "cfg_id": t0_cid, "price": t0_p, "bought": 0, "mates": 0},
                    {"idx": 2, "cfg_id": 30005, "price": 50, "bought": 0, "mates": 0},
                    {"idx": 3, "cfg_id": 30006, "price": 50, "bought": 0, "mates": 0},
                ]),
                gacha_strat,
            )
            self.assertIn(
                res_t0.get("blizzard_best_act") or res_t0.get("best_act"),
                ((12, 17), (6, 17)),
                f"W1 FRI T0 egg {t0_cid} must beat heavy_work",
            )

        # 2) W2 周日 (R14) 末班车：弹药充裕+未叠满高档补助时翻转推扭蛋机，低金或已叠满 {323, 502} 时稳推重打工
        st_r14 = dict(
            st_r5_base,
            exp_round=14, round=10, round_type=2, weekend_day=2, weekday_outing=False,
            ps=130, gold=328, temperature=5,
            props={101: 772, 102: 958, 103: 865, 104: 780, 105: 719, 106: 675},
            building_levels_by_mat={21: 5, 22: 4, 23: 4},
            gasha_ppa={1: 35, 2: 35, 3: 15, 4: 15},
            active_states={323},
            work_data={104: {"gold": 100, "ps": 0}, 105: {"gold": 195, "ps": -25}},
            gashapon_list=[
                {"idx": 1, "cfg_id": 30005, "price": 50, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30032, "price": 50, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30062, "price": 50, "bought": 0, "mates": 0},
            ],
        )
        res_r14_go = ev.evaluate_weekend_and_shop(st_r14, gacha_strat)
        self.assertIn(res_r14_go.get("blizzard_best_act") or res_r14_go.get("best_act"), ((12, 17), (6, 17)))
        res_r14_lowg = ev.evaluate_weekend_and_shop(dict(st_r14, gold=110), gacha_strat)
        self.assertNotIn(res_r14_lowg.get("blizzard_best_act") or res_r14_lowg.get("best_act"), ((12, 17), (6, 17)))
        res_r14_full = ev.evaluate_weekend_and_shop(dict(st_r14, active_states={323, 502}), gacha_strat)
        self.assertNotIn(res_r14_full.get("blizzard_best_act") or res_r14_full.get("best_act"), ((12, 17), (6, 17)))

        # 3) 周日盲盒零钱补助窗口严格限定 W1~W2，W3 起归零
        st_w2_sat = dict(st_r14, exp_round=13, weekend_day=1, active_states=set())
        st_w3_sat = dict(st_r14, exp_round=20, weekend_day=1, active_states=set())
        self.assertGreater(
            ev.calc_sunday_blind_gasha_ev(200, st_w2_sat, strategy=gacha_strat)["machine_ev"],
            ev.calc_sunday_blind_gasha_ev(200, dict(st_w2_sat, active_states={322, 323, 502}), strategy=gacha_strat)["machine_ev"] + 3.0,
        )
        self.assertEqual(
            ev.calc_sunday_blind_gasha_ev(200, st_w3_sat, strategy=gacha_strat)["machine_ev"],
            ev.calc_sunday_blind_gasha_ev(200, dict(st_w3_sat, active_states={322, 323, 502}), strategy=gacha_strat)["machine_ev"],
        )

    def test_ch6_store_w1_heavy_work_upgrade_and_keep_gold_slope_calibration(self):
        """
        雪原 ch6 商店流回归（Run 9 R6/R7 实机样本）：
        1) R7 (gold=478, ps=74, work_cnt=1/Lv1, 5折投射困难街机50金)：重打工稳压5折街机，
           但遇到 T0 彩蛋 (#82/30052 笔记继承) 仍由 T0 扭蛋胜出；
        2) R6 周六两日 DP (gold=308, ps=99, work_cnt=0)：收敛为「周六重打工 ➔ 周日重打工」，胜过「5折街机 ➔ 重打工」；
        3) 重打工升级递延公式全边界：临门一脚递增、满级 cnt>=5 归零、R48 归零、非商店流恒为 0；
        4) W1/W2 常规付费书（30金常规秘籍、15金奇妙秘籍、40金奇妙++、40金全能饮料）绝不被误拦；
        5) PROP-02 预算单调性网格压测：W1~W6 周六/周日商店流在 gold=0..1000 严格单调非减，
           且 ch5 老剧本与雪原训练流零漂移。
        """
        store_strat = ev.load_strategy("store_flow")
        train_strat = _base_strategy()

        # 1) 实机复现 Run 9 R7：1001 澪奈 + 1045 白神 + 1011 羽田 + 1041 岚山 + 1019 2★名雪
        run9_base = _make_blizzard_state(
            chapter_cfg_id=6,
            main_char_id=1001,
            teammate_char_ids=[1045, 1011, 1041, 1019],
            char_talents={
                1045: {104501: 5, 10451: 1, 10452: 1},
                1011: {101101: 5, 10111: 1, 10112: 1},
                1041: {104101: 5, 10411: 1, 10412: 1},
                1019: {101901: 5, 10191: 1, 10192: 1},
            },
            props={101: 333, 102: 619, 103: 479, 104: 810, 105: 308, 106: 481},
            prop_max={k: 1650 for k in range(101, 107)},
            temperature=-5,
            lamp_trammel=52,
            supactor_trammel={11010: 52},
            building_levels_by_mat={21: 3, 22: 4, 23: 0},
            store_ppa={2: 15, 3: 10, 4: 10, 5: 10},
            minigame_ppa={1: 25, 2: 25, 3: 15, 4: 15},
            store_items=[
                {"id": 31112, "num": 2, "price": 15},
                {"id": 31130, "num": 2, "price": 40},
                {"id": 31116, "num": 2, "price": 15},
                {"id": 31027, "num": 2, "price": 30},
                {"id": 31019, "num": 2, "price": 30},
                {"id": 31007, "num": 1, "price": 40},
            ],
        )
        st_r7 = dict(
            run9_base,
            exp_round=7,
            round=6,
            round_type=2,
            weekend_day=2,
            ps=74,
            max_ps=130,
            gold=478,
            work_base_salaries={
                104: {"base_gold": 60, "tips_gold": 20, "work_level": 1, "work_cnt": 0, "ps_cost": 0},
                105: {"base_gold": 110, "tips_gold": 30, "work_level": 1, "work_cnt": 1, "ps_cost": -25},
            },
            weekend_selections={
                102: {"status": 1},
                103: {"status": 1},
                104: {"status": 1, "base_gold": 60, "tips_gold": 20, "work_level": 1, "work_cnt": 0, "ps_cost": 0},
                105: {"status": 1, "base_gold": 110, "tips_gold": 30, "work_level": 1, "work_cnt": 1, "ps_cost": -25},
                106: {"status": 2},  # 5折街机
                17: {"status": 1},
            },
            minigame_list=[
                {"idx": 1, "game_id": 35, "price": 40, "mates": 0},
                {"idx": 2, "game_id": 3, "price": 50, "mates": 0},
                {"idx": 3, "game_id": 32, "price": 40, "mates": 0},
            ],
            gashapon_list=[
                {"idx": 1, "cfg_id": 30002, "price": 80, "mates": 0, "trans_id_list": []},
                {"idx": 2, "cfg_id": 30041, "price": 100, "mates": 0, "trans_id_list": []},
                {"idx": 3, "cfg_id": 30001, "price": 60, "mates": 0, "trans_id_list": []},
            ],
        )
        # 478 金处于岚山扩仓核心段，斜率不再在 440 金骤降至 0.52
        slope_478 = (
            ev.calc_keep_gold_ev(488.0, st_r7, strategy=store_strat)
            - ev.calc_keep_gold_ev(478.0, st_r7, strategy=store_strat)
        ) / 10.0
        self.assertGreaterEqual(slope_478, 0.68)

        adv_r7 = ev.evaluate_weekend_and_shop(st_r7, store_strat)
        self.assertIn(adv_r7["best_act"], ((8, 20), (10, 105)), f"R7 应稳推重打工: {adv_r7['headline']}")
        self.assertGreater(
            adv_r7["act_ev_map"][(10, 105)]["total_ev"],
            adv_r7["act_ev_map"][(11, 106)]["total_ev"] + 35.0,
        )

        # 出现 T0 彩蛋 (#82 / 30052 笔记继承) 时，T0 扭蛋仍稳压重打工
        st_r7_egg = dict(
            st_r7,
            gashapon_list=[
                {"idx": 1, "cfg_id": 30052, "price": 120, "mates": 0, "trans_id_list": []},
                {"idx": 2, "cfg_id": 30002, "price": 80, "mates": 0, "trans_id_list": []},
                {"idx": 3, "cfg_id": 30001, "price": 60, "mates": 0, "trans_id_list": []},
            ],
        )
        adv_r7_egg = ev.evaluate_weekend_and_shop(st_r7_egg, store_strat)
        self.assertIn(adv_r7_egg["best_act"], ((6, 17), (12, 17)))

        # 2) 实机复现 Run 9 R6 周六两日 DP：收敛为「周六重打工 ➔ 周日重打工」，展示格式统一 +110+30金
        st_r6 = dict(
            st_r7,
            exp_round=6,
            round=6,
            weekend_day=1,
            ps=99,
            gold=308,
            work_base_salaries={
                104: {"base_gold": 60, "tips_gold": 20, "work_level": 1, "work_cnt": 0, "ps_cost": 0},
                105: {"base_gold": 110, "tips_gold": 30, "work_level": 1, "work_cnt": 0, "ps_cost": -25},
            },
            weekend_selections={
                102: {"status": 1},
                103: {"status": 1},
                104: {"status": 1, "base_gold": 60, "tips_gold": 20, "work_level": 1, "work_cnt": 0, "ps_cost": 0},
                105: {"status": 1, "base_gold": 110, "tips_gold": 30, "work_level": 1, "work_cnt": 0, "ps_cost": -25},
                106: {"status": 2},
                17: {"status": 1},
            },
            minigame_list=[
                {"idx": 1, "game_id": 34, "price": 30, "mates": 0},
                {"idx": 2, "game_id": 9, "price": 50, "mates": 0},
                {"idx": 3, "game_id": 10, "price": 30, "mates": 0},
            ],
        )
        adv_r6 = ev.evaluate_weekend_and_shop(st_r6, store_strat)
        self.assertIn(adv_r6["best_act"], ((8, 20), (10, 105)))
        self.assertIn("周六 🔨重打工(-25体+110+30金)", adv_r6["headline"])
        self.assertIn("周日 🔨重打工(-25体+110+30金)", adv_r6["headline"])
        self.assertGreater(
            adv_r6["act_ev_map"][(10, 105)]["total_ev"],
            adv_r6["act_ev_map"][(11, 106)]["total_ev"] + 30.0,
        )

        # 3) _calc_blizzard_heavy_work_upgrade_ev 全边界验算
        u = 0.70
        self.assertEqual(ev._calc_blizzard_heavy_work_upgrade_ev(5, 10, u, arch_key="store"), 0.0)
        self.assertEqual(ev._calc_blizzard_heavy_work_upgrade_ev(0, 0, u, arch_key="store"), 0.0)
        for non_store in ("training", "gacha", "minigame"):
            self.assertEqual(ev._calc_blizzard_heavy_work_upgrade_ev(1, 11, u, arch_key=non_store), 0.0)
        # 临门一脚：cnt=1 > cnt=0，cnt=4 > cnt=3；仅剩 1 槽 (W6 R42) 仅 cnt∈{1,4} 非零
        self.assertGreater(
            ev._calc_blizzard_heavy_work_upgrade_ev(1, 5, u, arch_key="store"),
            ev._calc_blizzard_heavy_work_upgrade_ev(0, 5, u, arch_key="store"),
        )
        self.assertGreater(
            ev._calc_blizzard_heavy_work_upgrade_ev(4, 3, u, arch_key="store"),
            ev._calc_blizzard_heavy_work_upgrade_ev(3, 3, u, arch_key="store"),
        )
        self.assertGreater(ev._calc_blizzard_heavy_work_upgrade_ev(1, 1, u, arch_key="store"), 0.0)
        self.assertGreater(ev._calc_blizzard_heavy_work_upgrade_ev(4, 1, u, arch_key="store"), 0.0)
        self.assertEqual(ev._calc_blizzard_heavy_work_upgrade_ev(0, 1, u, arch_key="store"), 0.0)
        self.assertEqual(ev._calc_blizzard_heavy_work_upgrade_ev(2, 1, u, arch_key="store"), 0.0)
        self.assertEqual(ev._calc_blizzard_heavy_work_upgrade_ev(3, 1, u, arch_key="store"), 0.0)

        # 4) W1/W2 高优付费书（Run 9 实机货架：30金常规秘籍 / 15金奇妙秘籍 / 40金奇妙++）绝不误拦
        st_w2_buy = dict(st_r7, exp_round=14, round=10, gold=500, ps=100, note_egg_seen=True)
        bought_w2 = {int(b["id"]) for b in (ev.evaluate_weekend_and_shop(st_w2_buy, store_strat).get("recommended_shop_buys") or [])}
        self.assertTrue({31112, 31116, 31130, 31027, 31019}.issubset(bought_w2), f"漏买高优付费书: {bought_w2}")

        # 5) PROP-02 预算单调性：W1/W2/W4/W5 周六与周日商店流 gold=0..1000 (step 25) 严格单调非减
        for er_chk, wk_day_chk, ps_chk in ((6, 1, 99), (7, 2, 74), (14, 2, 100), (28, 2, 110), (35, 2, 120)):
            prev_ev = -1e9
            for g_chk in range(0, 1001, 25):
                st_chk = dict(
                    st_r7 if wk_day_chk == 2 else st_r6,
                    exp_round=er_chk,
                    round=max(1, er_chk - 2),
                    weekend_day=wk_day_chk,
                    ps=ps_chk,
                    gold=g_chk,
                    store_items=[],
                )
                cur_ev = float(ev.evaluate_weekend_and_shop(st_chk, store_strat)["best_ev"])
                self.assertGreaterEqual(
                    cur_ev + 1e-6,
                    prev_ev,
                    f"PROP-02 违背: er={er_chk} wk={wk_day_chk} g={g_chk} best_ev={cur_ev} < prev={prev_ev}",
                )
                prev_ev = cur_ev

        # 6) 雪原训练流零漂移：work_cnt=0 vs work_cnt=5 对训练流重打工 EV 严格相等
        st_tr_c0 = dict(st_r7, work_base_salaries={104: {"base_gold": 60, "tips_gold": 20, "work_cnt": 0, "work_level": 1, "ps_cost": 0}, 105: {"base_gold": 110, "tips_gold": 30, "work_cnt": 0, "work_level": 1, "ps_cost": -25}}, weekend_selections={104: {"status": 1, "base_gold": 60, "tips_gold": 20, "work_cnt": 0, "work_level": 1, "ps_cost": 0}, 105: {"status": 1, "base_gold": 110, "tips_gold": 30, "work_cnt": 0, "work_level": 1, "ps_cost": -25}, 102: {"status": 1}, 103: {"status": 1}}, ps=115)
        st_tr_c5 = dict(st_tr_c0, work_base_salaries={104: {"base_gold": 60, "tips_gold": 20, "work_cnt": 0, "work_level": 1, "ps_cost": 0}, 105: {"base_gold": 110, "tips_gold": 30, "work_cnt": 5, "work_level": 3, "ps_cost": -25}}, weekend_selections={104: {"status": 1, "base_gold": 60, "tips_gold": 20, "work_cnt": 0, "work_level": 1, "ps_cost": 0}, 105: {"status": 1, "base_gold": 110, "tips_gold": 30, "work_cnt": 5, "work_level": 3, "ps_cost": -25}, 102: {"status": 1}, 103: {"status": 1}})
        self.assertEqual(
            ev.evaluate_weekend_and_shop(st_tr_c0, train_strat)["act_ev_map"][(10, 105)]["total_ev"],
            ev.evaluate_weekend_and_shop(st_tr_c5, train_strat)["act_ev_map"][(10, 105)]["total_ev"],
        )

    def test_w3_thu_camp_lv6_material_ev_no_inflation_over_jump_diner_lv7(self):
        """2026-12-27 实机回归（12_26___23_30_38___log.txt 第13训 W3周四 商店流）：
        1) 营舍 Lv.5->6 (+5% 自带 + 100级 +18% 跨建筑联动) 合并为单次 _calc_blizzard_store_ppa_delta_ev 调用，
           严防分两次调用绕过 120 EV 凹折减上限；
        2) W1~W3 温泉前单刀常态 16 材 + _blizzard_material_reach_prob 连续无断崖，gap=17 周五单刀达标率不虚吹至 45.6%；
        3) 早中期必然达标的一次性断崖大礼包（3★灯 Lv.6 双推荐+50）施加替代上界凹折减，同时末班车全额挽损零缩水；
        4) 实机第13训：2号·弹跳 (+48属性 + 小灯 + 餐车46/48直升Lv7 + 冲5°C升温+4°C) 严格反超 5号·运控 (+26属性 + 营舍6/38+15)。"""
        store_strat = ev.load_strategy("store_flow")
        st_r13 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=18,
            round=13,
            round_type=1,
            ps=95,
            ps_max=130,
            gold=296,
            temperature=-5,
            building_levels={1: 4, 2: 3, 3: 6, 4: 5},
            building_levels_by_mat={21: 5, 22: 6, 23: 3},
            building_materials={21: 6, 22: 46, 23: 2},
            building_max_levels={1: 15, 2: 12, 3: 12, 4: 12},
            props={101: 597, 102: 1192, 103: 966, 104: 1235, 105: 878, 106: 1222},
            prop_max={101: 2306, 102: 2403, 103: 2005, 104: 2355, 105: 2124, 106: 2005},
            growth_rates={101: 0, 102: 1100, 103: 0, 104: 1100, 105: 0, 106: 0},
            focus_levels={1: 1, 2: 2, 3: 1, 4: 1, 5: 1, 6: 2},
            train_counts={1: 0, 2: 1, 3: 1, 4: 2, 5: 2, 6: 0},
            train_up_need={1: 3, 2: 4, 3: 3, 4: 3, 5: 3, 6: 4},
            store_ppa={0: 5, 1: 5, 2: 20, 3: 20, 4: 20, 5: 20},
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            lamp_fired_events={"6101002", "6101004", "6101006"},
            season_enhance_total_lv=None,
            season_enhance_total_lv_inferred=118,
            main_char_id=1001,
            teammate_char_ids=[1045, 1011, 1041, 1019],
            supactor_trammel={11010: 100, 32003: 48, 35002: 63, 34003: 78, 15002: 100},
            supactor_card_to_cfg={
                985162423284157: 34003,
                330403245344275: 32003,
                758663032125779: 35002,
                1018697529723209: 15002,
                1274883734228720: 11010,
            },
        )
        cmds_r13 = [
            _make_cmd(1, gains={105: 9, 101: 17}, ps=-18, fail_rate=0),
            _make_cmd(
                2, gains={106: 13, 102: 35}, ps=-25, fail_rate=0, preview_temperature=4,
                sup_cards=[{"card_id": 1274883734228720, "val": 0}, {"card_id": 330403245344275, "val": 0}],
                sup_count=2, mate_ids=[1011], mate_count=1, has_xiaodeng=True,
                currency_tbl={22: 17}, npc_currency_tbl={22: 18},
            ),
            _make_cmd(3, gains={101: 9, 103: 17}, ps=-23, fail_rate=0, mate_ids=[1019], mate_count=1, currency_tbl={23: 15}),
            _make_cmd(
                4, gains={102: 21, 104: 39}, ps=-16, fail_rate=0,
                sup_cards=[{"card_id": 985162423284157, "val": 1}, {"card_id": 758663032125779, "val": 0}],
                sup_count=2, gold_count=1,
            ),
            _make_cmd(5, gains={105: 17, 103: 9}, ps=-27, fail_rate=0, mate_ids=[1041, 1045], mate_count=2, currency_tbl={21: 15}),
            _make_cmd(
                6, gains={106: 26, 104: 19}, ps=10, fail_rate=0,
                sup_cards=[{"card_id": 1018697529723209, "val": 2}],
                sup_count=1, rainbow_count=1,
            ),
        ]

        # 1) 未锁 R21 保底前（T=-22°C，+4°C 实打实破 -20°C 线）：2号·弹跳严格压过 5号·运控，且运控建筑材 EV 告别 149.4 虚高
        st_r13_prelock = dict(st_r13, temperature=-22)
        scored_pre = ev.score_training_turn(st_r13_prelock, cmds_r13, store_strat)
        by_idx_pre = {x["idx"]: x for x in scored_pre}
        self.assertEqual(scored_pre[0]["idx"], 2, f"未锁 -20°C 时 W3 周四第13训首选应为 2号·弹跳: {scored_pre[:3]}")
        self.assertGreater(by_idx_pre[2]["score"], by_idx_pre[5]["score"])
        self.assertLess(by_idx_pre[5]["blizzard_detail"]["building_ev"], 110.0)
        self.assertGreater(by_idx_pre[5]["score"], by_idx_pre[3]["score"] + 40.0)

        # 1B) 已锁 R21 保底且 T=-5°C（+4°C 仅至 -1°C 物理冲不到 +5°C 大成功）：
        #     2号·弹跳不再虚报大成功冲刺（can_reach_great=False）且餐车 46/48 已被 R21(+10) 锁定周日 Lv.7；
        #     5号·运控把营舍推至 21+10=31/38（差 7 材吃周日 Lv.6 +23% PPA），合理升至首位且无 149.4 虚高
        scored = ev.score_training_turn(st_r13, cmds_r13, store_strat)
        by_idx = {x["idx"]: x for x in scored}
        self.assertFalse(by_idx[2]["blizzard_detail"]["can_reach_great"])
        self.assertLess(by_idx[2]["blizzard_detail"]["building_ev"], 26.0)
        self.assertLess(by_idx[5]["blizzard_detail"]["building_ev"], 125.0)
        self.assertGreater(by_idx[5]["score"], by_idx[3]["score"] + 40.0)

        # 2) W1~W3 温泉前 reach_prob 连续无断崖：k=1 gap=17 不再虚吹至 45.6%，k=2 随缺口严格单调递减
        p_k1_g17 = ev._blizzard_material_reach_prob(1, 17, avg_gain=16.0)
        self.assertLess(p_k1_g17, 0.25)
        self.assertGreater(p_k1_g17, 0.10)
        p_k2_g16 = ev._blizzard_material_reach_prob(2, 16, avg_gain=16.0)
        p_k2_g17 = ev._blizzard_material_reach_prob(2, 17, avg_gain=16.0)
        p_k2_g20 = ev._blizzard_material_reach_prob(2, 20, avg_gain=16.0)
        self.assertGreater(p_k2_g16, p_k2_g17)
        self.assertGreater(p_k2_g17, p_k2_g20)

        # 3) 末班车（ch6 最后一平日 exp_r=46, rem_wd_after=0）升级营舍 Lv.5->6 仍享全额 onetime 挽损
        st_last_camp6 = dict(st_r13, exp_round=46, round=33, building_materials={21: 22, 22: 46, 23: 2})
        ev_last_camp6 = ev.calc_blizzard_building_material_ev(_make_cmd(5, currency_tbl={21: 16}), st_last_camp6, store_strat)["ev"]
        self.assertGreater(ev_last_camp6, 135.0)

    def test_story_event_store_awareness_free_stamina_bank_and_shelf_gold(self):
        """实机回归(2026-12-27)：事件选项感知商店未买 0 金纯回体血库(白神特制饮料)与商店流刷店前货架直购价值。"""
        import hud_badges

        store_strat = ev.load_strategy("store_flow")
        train_strat = ev.load_strategy("training_flow")
        edb = {
            "6101006": {
                "name": "薪火之灯-100熟练度",
                "branches": {
                    "1": {"count": 1, "effect_id": None, "ps": 0, "coins": 0, "props": {}, "max_props": {}, "random_max_prop": 100},
                    "2": {"count": 7, "effect_id": 6110016, "ps": 70, "coins": 0, "props": {}, "max_props": {}},
                    "3": {"count": 2, "effect_id": 6110018, "ps": 0, "coins": 50, "props": {}, "max_props": {}},
                },
            }
        }
        base_items = [
            {"id": 31112, "price": 15, "num": 2, "frozen": False},
            {"id": 31116, "price": 15, "num": 2, "frozen": False},
            {"id": 31031, "price": 30, "num": 2, "frozen": False},
            {"id": 31020, "price": 70, "num": 2, "frozen": False},
            {"id": 31060, "price": 10, "num": 1, "frozen": False},  # 赌药，不计入免费稳血库
        ]
        shira_drink = {"id": 30049, "price": 0, "num": 1, "frozen": False}  # 白神 0金 +70体
        st_base = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=17,
            round_type=1,
            ps=54,
            gold=246,
            main_char_id=1001,
            teammate_char_ids=[1045, 1011, 1041, 1019],
            has_lamp=True,
            lamp_trammel=100,
            lamp_fired_events={"6101002", "6101004", "6101006"},
            store_items=list(base_items),
        )
        st_with_bank = dict(st_base, store_items=list(base_items) + [dict(shira_drink)])

        # 1) 商店流 R17(ps=54)：无白神时精力+70 显著领先；货架有未冰封白神 30049 后，精力回落并由金币+50 反超
        adv_no_bank = ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_base, store_strat, edb)
        adv_bank = ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_with_bank, store_strat, edb)
        by_nb = {o["b_idx"]: o for o in adv_no_bank["scored_options"]}
        by_bk = {o["b_idx"]: o for o in adv_bank["scored_options"]}
        self.assertGreater(by_nb["2"]["ev"], by_nb["3"]["ev"] + 15.0)
        self.assertLess(by_bk["2"]["ev"], by_nb["2"]["ev"] - 15.0)
        self.assertGreater(by_bk["3"]["ev"], by_bk["2"]["ev"])
        self.assertIn("(店免+70)", by_bk["2"]["effects"])
        self.assertEqual(hud_badges._format_story_badge_effect(by_bk["2"]["effects"]), "精力+70(店免+70)")

        # 2) 冰封、售罄、负属性苦味饮(31073 折0金)均不得计入免费稳血库
        st_frozen = dict(st_base, store_items=list(base_items) + [dict(shira_drink, frozen=True)])
        st_soldout = dict(st_base, store_items=list(base_items) + [dict(shira_drink, num=0)])
        st_bitter0 = dict(st_base, store_items=list(base_items) + [{"id": 31073, "price": 0, "num": 1, "frozen": False}])
        for st_ignore in (st_frozen, st_soldout, st_bitter0):
            adv_ig = ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_ignore, store_strat, edb)
            by_ig = {o["b_idx"]: o for o in adv_ig["scored_options"]}
            self.assertAlmostEqual(by_ig["2"]["ev"], by_nb["2"]["ev"], places=1)

        # 3) 越临近刷店前夜（R17 -> R19 -> R21 刷店前夜），有免费白神时的事件回体 EV 严格递减，R21 几乎归零
        st_r19 = dict(st_with_bank, exp_round=19, round_type=1)
        st_r21 = dict(st_with_bank, exp_round=21, round_type=2, weekend_day=2)
        ev_r17_ps = {o["b_idx"]: o["ev"] for o in adv_bank["scored_options"]}["2"]
        ev_r19_ps = {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_r19, store_strat, edb)["scored_options"]}["2"]
        ev_r21_ps = {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_r21, store_strat, edb)["scored_options"]}["2"]
        self.assertGreater(ev_r17_ps, ev_r19_ps)
        self.assertGreater(ev_r19_ps, ev_r21_ps)
        self.assertLess(ev_r21_ps, 3.0)

        # 4) 商店流在刷店前夜低现金(gold=40)且货架有高性价比打折书时，金币+50 走货架直购扫货精准抬升
        st_r21_poor = dict(st_r21, gold=40)
        st_r21_poor_empty = dict(st_r21_poor, store_items=[])
        by_poor_shelf = {o["b_idx"]: o for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_r21_poor, store_strat, edb)["scored_options"]}
        by_poor_empty = {o["b_idx"]: o for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_r21_poor_empty, store_strat, edb)["scored_options"]}
        self.assertGreater(by_poor_shelf["3"]["ev"], by_poor_empty["3"]["ev"] + 15.0)
        self.assertIn("(商店扫货)", by_poor_shelf["3"]["effects"])

        # 5) 训练流分轨护栏：普通商店书绝不把训练流金币+50 误抬超 19.0；未领 0 金老板赠礼正确抵扣 120 金底仓缺口
        by_tr = {o["b_idx"]: o for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_with_bank, train_strat, edb)["scored_options"]}
        self.assertAlmostEqual(by_tr["3"]["ev"], 19.0, places=1)
        self.assertGreater(by_tr["2"]["ev"], by_tr["3"]["ev"])

        st_tr_low_gold_ch5 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=17,
            round_type=1,
            ps=80,
            gold=80,
            store_items=[{"id": 31056, "price": 0, "num": 1, "frozen": False}],  # 0金老板的赠礼 +50金
        )
        self.assertEqual(ev._get_store_free_cash_pool(st_tr_low_gold_ch5), 50)

        # 6) 物理单调护栏与决赛周封顶：任意 ps 下有血库回体 EV <= 无血库；W7 决赛封顶不无中生有
        for ps_probe in (20, 54, 80, 105, 125, 130):
            s_p0 = dict(st_base, ps=ps_probe)
            s_p1 = dict(st_with_bank, ps=ps_probe)
            e0 = {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", s_p0, store_strat, edb)["scored_options"]}["2"]
            e1 = {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", s_p1, store_strat, edb)["scored_options"]}["2"]
            self.assertLessEqual(e1, e0 + 1e-6)
            self.assertGreaterEqual(e1, 0.0)

        st_finals_full = dict(st_with_bank, exp_round=44, round_type=1, ps=75)
        e_fin = {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_finals_full, store_strat, edb)["scored_options"]}["2"]
        self.assertEqual(e_fin, 0.0)

    def test_arashiyama_bottleneck_split_r44_r48_and_506g_monotonicity(self):
        """
        岚山吟子（1041）补货排序「缺钱 vs 缺槽」瓶颈分流 & 506 金非单调 Bug 修复回归：
        1) Run 3 R44 货架（包圆需 740 金）：0★ 岚山在 454/280 金缺钱时先死磕 30 金蓝书且连买不横跳，
           800 金够包圆切回 70 金紫书+；2★ 岚山即使 454 金仍优先叠层 70 金大件；
        2) Run 4 W2 R14 506 金 {31032:2, 31008:1}：calc_arashiyama_bundle_restock_bonus 加入 31008 不再倒扣 -9.1 EV，
           且全能饮料+(31008) 1011 羽田升阶跳幅校准为 0.67、其余紫档保持 0.52 零漂移；
        3) 缺钱模式下真免费稳居 ①、折 0 金占槽件 (31015) 仍严格压在付费属性书之后；
        4) R48/R49 终局清仓 0★ 岚山低金 260 优先 30 金高 ROI 蓝书、高金 800 优先 70 金紫书+。
        """
        store_strat = self._load_store_strat()

        # --- 1) Run 3 R44 缺钱 vs 缺槽边界 & 2★ 对照 ---
        r44_shelf = [
            {"id": 31040, "num": 2, "price": 70, "orig_price": 100},  # 意识秘籍+
            {"id": 31024, "num": 2, "price": 70, "orig_price": 100},  # 弹跳秘籍+
            {"id": 31035, "num": 2, "price": 30, "orig_price": 60},   # 体能秘籍
            {"id": 31039, "num": 2, "price": 30, "orig_price": 60},   # 意识秘籍
        ]
        raw_r44_items = [
            {"id": 31040, "count": 2, "cat": "stat", "kind": "stat", "price": 70, "name": "意识秘籍+"},
            {"id": 31024, "count": 2, "cat": "stat", "kind": "stat", "price": 70, "name": "弹跳秘籍+"},
            {"id": 31035, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "体能秘籍"},
            {"id": 31039, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "意识秘籍"},
        ]
        st_r44_base = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=44,
            round=31,
            round_type=1,
            weekend_day=1,
            gold=454,
            ps=120,
            main_char_id=1046,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={1041: {104101: 5}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
            item_restock_tbl={},
            props={101: 1100, 102: 1100, 103: 1100, 104: 1100, 105: 1100, 106: 1100},
            prop_max={k: 2600 for k in range(101, 107)},
            store_ppa={0: 60, 1: 60, 2: 80, 3: 80, 4: 80, 5: 80},
            store_items=r44_shelf,
        )
        # 454 金 / 280 金（< 740 包圆线）：0★ 岚山进入缺钱模式，30 金蓝书稳排前两位
        for g_tight in (454, 280):
            st_g = dict(st_r44_base, gold=g_tight)
            ord_g = ev.order_items_for_arashiyama_restock(raw_r44_items, st_g, strategy=store_strat, avail_gold=g_tight)
            ids_g = [int(x["id"]) for x in ord_g]
            self.assertEqual(set(ids_g[:2]), {31035, 31039}, f"R44 {g_tight}金缺钱应先死磕 30金蓝书: {ids_g}")
            self.assertTrue(bool(ord_g[0].get("arashiyama_restock_prio")))

        # 模拟买 1 本蓝书并补 1 本（424 金, rtbl={31035: 1}）：仍稳排 30 金蓝书，不再一步一变脸
        st_r44_step2 = dict(st_r44_base, gold=424, item_restock_tbl={31035: 1})
        ord_step2 = ev.order_items_for_arashiyama_restock(raw_r44_items, st_r44_step2, strategy=store_strat, avail_gold=424)
        self.assertIn(int(ord_step2[0]["id"]), (31035, 31039), f"连买后仍应稳排 30金蓝书不横跳: {[x['id'] for x in ord_step2]}")

        # 800 金（>= 740 包圆线）：自动切回缺槽模式，70 金紫书+ 稳排前两位吃满补货槽
        st_r44_rich = dict(st_r44_base, gold=800)
        ord_rich = ev.order_items_for_arashiyama_restock(raw_r44_items, st_r44_rich, strategy=store_strat, avail_gold=800)
        ids_rich = [int(x["id"]) for x in ord_rich]
        self.assertEqual(set(ids_rich[:2]), {31040, 31024}, f"R44 800金够包圆应切回 70金紫书+: {ids_rich}")

        # 2★ 岚山（10412: 1）即使 454 金仍坚持叠层优先 70 金大件
        st_r44_2star = dict(
            st_r44_base,
            char_talents={1041: {104101: 5, 10411: 1, 10412: 1}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
        )
        ord_2star = ev.order_items_for_arashiyama_restock(raw_r44_items, st_r44_2star, strategy=store_strat, avail_gold=454)
        ids_2star = [int(x["id"]) for x in ord_2star]
        self.assertEqual(set(ids_2star[:2]), {31040, 31024}, f"2★岚山 454金应维持叠层优先 70金大件: {ids_2star}")

        # --- 2) Run 4 W2 R14 506 金 31008 单调性回归 & 羽田 0.67 升阶校准 ---
        st_w2_506 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=14,
            round=10,
            round_type=2,
            weekend_day=2,
            gold=506,
            ps=90,
            main_char_id=1001,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={1041: {104101: 5}, 1011: {101101: 5}, 1045: {104501: 5}},
            item_restock_tbl={31032: 2, 31008: 1},
            props={101: 420, 102: 420, 103: 420, 104: 420, 105: 420, 106: 420},
            prop_max={k: 2400 for k in range(101, 107)},
            store_ppa={0: 5, 1: 5, 2: 20, 3: 20, 4: 20, 5: 20},
            store_items=[
                {"id": 31129, "num": 2, "price": 30, "orig_price": 60},
                {"id": 31035, "num": 2, "price": 30, "orig_price": 60},
                {"id": 31032, "num": 2, "price": 70, "orig_price": 100},
                {"id": 31008, "num": 1, "price": 80, "orig_price": 110},
            ],
        )
        ev_31129 = ev.calc_shop_stat_item_ev(31129, st_w2_506, store_strat, cnt=1)["ev"]
        ev_31035 = ev.calc_shop_stat_item_ev(31035, st_w2_506, store_strat, cnt=1)["ev"]
        ev_31032 = ev.calc_shop_stat_item_ev(31032, st_w2_506, store_strat, cnt=1)["ev"]
        ev_31008 = ev.calc_shop_stat_item_ev(31008, st_w2_506, store_strat, cnt=1)["ev"]

        # 羽田 1011 对全能饮料+(31008) 升阶跳幅已校准至 0.67，高于默认 0.52；普通紫档 31032 仍为 0.52 零漂移
        m_mid_default = ev.calc_store_lineup_mult(st_w2_506, store_strat, "mid")
        m_mid_31008 = ev.calc_store_lineup_mult(st_w2_506, store_strat, "mid", upgrade_jump_override=0.67)
        self.assertGreater(m_mid_31008, m_mid_default + 0.05)
        st_w2_no_haneda = dict(st_w2_506, teammate_char_ids=[1019, 1041, 1045])
        ev_31008_no1011 = ev.calc_shop_stat_item_ev(31008, st_w2_no_haneda, store_strat, cnt=1)["ev"]
        ev_31032_no1011 = ev.calc_shop_stat_item_ev(31032, st_w2_no_haneda, store_strat, cnt=1)["ev"]
        m_no1011 = ev.calc_store_lineup_mult(st_w2_no_haneda, store_strat, "mid")
        self.assertAlmostEqual(ev_31008 / ev_31008_no1011, m_mid_31008 / m_no1011, delta=0.01)
        self.assertAlmostEqual(ev_31032 / ev_31032_no1011, m_mid_default / m_no1011, delta=0.01)

        entries_no_31008 = [
            {"id": 31129, "price": 30, "count": 2, "unit_ev": ev_31129, "cat": "stat", "is_restockable": True},
            {"id": 31035, "price": 30, "count": 2, "unit_ev": ev_31035, "cat": "stat", "is_restockable": True},
            {"id": 31032, "price": 70, "count": 2, "unit_ev": ev_31032, "cat": "stat", "is_restockable": True},
        ]
        entries_yes_31008 = entries_no_31008 + [
            {"id": 31008, "price": 80, "count": 1, "unit_ev": ev_31008, "cat": "stat", "is_restockable": True},
        ]
        # 线性 0.64 斜率（原基准留金）下：纳入 31008 后补货红利绝不非单调倒扣，且组合净赚严格提升
        kg_64 = lambda g: 0.64 * float(g)
        b_no_64 = ev.calc_arashiyama_bundle_restock_bonus(
            entries_no_31008, 246, st_w2_506, keep_gold_fn=kg_64, end_gold_after_picked=246.0
        )
        b_yes_64 = ev.calc_arashiyama_bundle_restock_bonus(
            entries_yes_31008, 166, st_w2_506, keep_gold_fn=kg_64, end_gold_after_picked=166.0
        )
        self.assertGreaterEqual(b_yes_64, b_no_64 - 1e-6, f"加入 31008 绝不可非单调倒扣补货红利: {b_no_64} -> {b_yes_64}")
        net_delta_31008 = (ev_31008 - 80.0 * 0.64) + (b_yes_64 - b_no_64)
        self.assertGreater(net_delta_31008, 5.0, f"506金纳入 31008 在 0.64 斜率下应稳赚正 EV: {net_delta_31008}")

        # --- 3) 缺钱模式下折 0 金占槽件 (31015) 铁律不退化 ---
        shelf_disc = [
            {"id": 31056, "num": 1, "price": 0, "orig_price": 0},   # 真免费不占槽
            {"id": 31015, "num": 1, "price": 0, "orig_price": 30},  # 折 0 金占槽
        ] + r44_shelf
        raw_disc = [
            {"id": 31056, "count": 1, "cat": "free", "kind": "free_urgent", "price": 0, "name": "老板的赠礼"},
            {"id": 31015, "count": 1, "cat": "free", "kind": "free_urgent", "price": 0, "name": "偶然饮料"},
            {"id": 31040, "count": 1, "cat": "stat", "kind": "stat", "price": 70, "name": "意识秘籍+"},
            {"id": 31024, "count": 1, "cat": "stat", "kind": "stat", "price": 70, "name": "弹跳秘籍+"},
            {"id": 31035, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "体能秘籍"},
            {"id": 31039, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "意识秘籍"},
        ]
        st_disc_tight = dict(st_r44_base, gold=240, store_items=shelf_disc)
        ord_disc = ev.order_items_for_arashiyama_restock(raw_disc, st_disc_tight, strategy=store_strat, avail_gold=240)
        ids_disc = [int(x["id"]) for x in ord_disc]
        self.assertEqual(ids_disc[0], 31056, f"真免费 31056 须稳居第 1: {ids_disc}")
        self.assertIn(ids_disc[1], (31035, 31039), f"缺钱模式下 30金蓝书应紧随真免费: {ids_disc}")
        self.assertEqual(ids_disc[-1], 31015, f"缺钱模式下折0金 31015 须严格压底: {ids_disc}")
        self.assertFalse(bool(ord_disc[-1].get("arashiyama_restock_prio")))
        self.assertNotEqual(ord_disc[-1].get("kind"), "free_urgent")

        # --- 4) R48/R49 终局清仓低金 vs 高金分流 ---
        st_clr_base = dict(
            st_r44_base,
            exp_round=49,
            round=34,
            round_type=3,
            left_round=0,
            store_open=True,
            store_feature_open=True,
        )
        # 0★ 岚山 260 金缺钱清仓：优先 30 金高 ROI 可补货蓝书
        clr_low = ev.plan_final_match_shop_clearance(dict(st_clr_base, gold=260), store_strat)
        clr_low_ids = [int(x["id"]) for x in (clr_low.get("items") or []) if int(x.get("price", 0) or 0) > 0]
        self.assertTrue(clr_low_ids, f"260金清仓应产出付费推荐: {clr_low}")
        self.assertIn(clr_low_ids[0], (31035, 31039), f"0★终局260金缺钱清仓应优先 30金蓝书: {clr_low_ids}")

        # 0★ 岚山 800 金缺槽清仓：优先 70 金紫书+ 吃满补货槽
        clr_high = ev.plan_final_match_shop_clearance(dict(st_clr_base, gold=800), store_strat)
        clr_high_ids = [int(x["id"]) for x in (clr_high.get("items") or []) if int(x.get("price", 0) or 0) > 0]
        self.assertEqual(set(clr_high_ids[:2]), {31040, 31024}, f"0★终局800金缺槽清仓应优先 70金紫书+: {clr_high_ids}")

        # 2★ 岚山 300 金清仓：保留叠层逻辑，叠层中的 31040 稳居最优先
        st_clr_2star = dict(
            st_clr_base,
            gold=300,
            char_talents={1041: {104101: 5, 10411: 1, 10412: 1}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
            item_restock_tbl={31040: 1},
        )
        clr_2star = ev.plan_final_match_shop_clearance(st_clr_2star, store_strat)
        clr_2star_ids = [int(x["id"]) for x in (clr_2star.get("items") or []) if int(x.get("price", 0) or 0) > 0]
        self.assertEqual(clr_2star_ids[0], 31040, f"2★岚山叠层中 31040 应保持最优先: {clr_2star_ids}")

    def test_arashiyama_capped_item_inline_finish_vs_gold_bottleneck(self):
        """
        岚山补货「满补原地收尾（0 占槽零损耗）」动线优化回归：
        1) 够包圆（缺槽）且买完后低余金仍净赚 > 0 时，已达单品补货上限的高额书（如 0★ 2/2 刚补出的 2 本）
           稳居高优队首（紧随真免费之后），让玩家鼠标原地连点清完不再绕圈；
        2) 预算不够包圆（缺钱）时，已满补高额书严格后置，让位给可补货高 ROI 书或 2★ 叠层书保留现金期权；
        3) 终局 R49 清仓同步遵循「够包圆原地清完 vs 缺钱让位期权」。
        """
        store_strat = self._load_store_strat()

        # --- 1) W2 R14 586 金 / 426 金（31032 已满补 2/2 剩 2 本，够包圆全货架+剩槽） ---
        w2_shelf_586 = [
            {"id": 31056, "num": 1, "price": 0, "orig_price": 0},    # 真免费不占槽
            {"id": 31015, "num": 1, "price": 0, "orig_price": 30},   # 折 0 金占槽
            {"id": 31129, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31035, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31032, "num": 2, "price": 70, "orig_price": 100}, # 已满补 2/2
            {"id": 31008, "num": 1, "price": 80, "orig_price": 110},
        ]
        raw_w2_586 = [
            {"id": 31056, "count": 1, "cat": "free", "kind": "free_urgent", "price": 0, "name": "老板的赠礼"},
            {"id": 31015, "count": 1, "cat": "free", "kind": "free_urgent", "price": 0, "name": "偶然饮料"},
            {"id": 31129, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "抢断秘籍"},
            {"id": 31035, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "体能秘籍"},
            {"id": 31032, "count": 2, "cat": "stat", "kind": "stat", "price": 70, "name": "运控秘籍+"},
            {"id": 31008, "count": 1, "cat": "stat", "kind": "stat", "price": 80, "name": "全能饮料+"},
        ]
        st_w2_586 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=14,
            round=10,
            round_type=2,
            weekend_day=2,
            gold=586,
            ps=90,
            main_char_id=1001,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={1041: {104101: 5}, 1011: {101101: 5}, 1045: {104501: 5}},
            item_restock_tbl={31032: 2},
            props={k: 420 for k in range(101, 107)},
            prop_max={k: 2400 for k in range(101, 107)},
            store_ppa={0: 5, 1: 5, 2: 20, 3: 20, 4: 20, 5: 20},
            store_items=w2_shelf_586,
        )
        ord_w2_586 = ev.order_items_for_arashiyama_restock(raw_w2_586, st_w2_586, strategy=store_strat, avail_gold=586)
        ids_w2_586 = [int(x["id"]) for x in ord_w2_586]
        self.assertEqual(ids_w2_586[0], 31056, f"真免费不占槽须稳居第 1: {ids_w2_586}")
        self.assertEqual(ids_w2_586[1], 31032, f"够包圆时已满补 31032 须原地收尾紧随真免费: {ids_w2_586}")
        self.assertTrue(bool(ord_w2_586[1].get("arashiyama_restock_prio")))
        # 方案 B 统一单槽净 EV 尺子：31129(45.6/槽) 与 31035(42.9/槽) 严格排在 31015(32.5/槽) 之前
        self.assertLess(ids_w2_586.index(31129), ids_w2_586.index(31015), f"高单槽付费大件 31129 须先于 31015: {ids_w2_586}")
        self.assertLess(ids_w2_586.index(31035), ids_w2_586.index(31015), f"高单槽付费大件 31035 须先于 31015: {ids_w2_586}")

        # --- 2) R44 800 金（够包圆）vs 454 金（缺钱）与 2★ 岚山对照 ---
        r44_shelf = [
            {"id": 31040, "num": 2, "price": 70, "orig_price": 100},  # 已满补
            {"id": 31024, "num": 2, "price": 70, "orig_price": 100},
            {"id": 31035, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31039, "num": 2, "price": 30, "orig_price": 60},
        ]
        raw_r44 = [
            {"id": 31040, "count": 2, "cat": "stat", "kind": "stat", "price": 70, "name": "意识秘籍+"},
            {"id": 31024, "count": 2, "cat": "stat", "kind": "stat", "price": 70, "name": "弹跳秘籍+"},
            {"id": 31035, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "体能秘籍"},
            {"id": 31039, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "意识秘籍"},
        ]
        st_r44_capped = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=44,
            round=31,
            round_type=1,
            weekend_day=1,
            gold=800,
            ps=120,
            main_char_id=1046,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={1041: {104101: 5}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
            item_restock_tbl={31040: 2},
            props={k: 1100 for k in range(101, 107)},
            prop_max={k: 2600 for k in range(101, 107)},
            store_ppa={0: 60, 1: 60, 2: 80, 3: 80, 4: 80, 5: 80},
            store_items=r44_shelf,
        )
        # 800 金够包圆：满补 31040 原地收尾稳居第 1
        ord_r44_800 = ev.order_items_for_arashiyama_restock(raw_r44, st_r44_capped, strategy=store_strat, avail_gold=800)
        self.assertEqual(int(ord_r44_800[0]["id"]), 31040, f"R44 800金够包圆时满补 31040 须原地收尾排第1: {[x['id'] for x in ord_r44_800]}")
        self.assertTrue(bool(ord_r44_800[0].get("arashiyama_restock_prio")))

        # 454 金缺钱：满补 31040 须让位给 30 金蓝书保留现金期权
        st_r44_454 = dict(st_r44_capped, gold=454)
        ord_r44_454 = ev.order_items_for_arashiyama_restock(raw_r44, st_r44_454, strategy=store_strat, avail_gold=454)
        ids_r44_454 = [int(x["id"]) for x in ord_r44_454]
        self.assertIn(ids_r44_454[0], (31035, 31039), f"R44 454金缺钱时满补 31040 不得抢占队首: {ids_r44_454}")
        self.assertNotEqual(ids_r44_454[0], 31040)

        # 2★ 岚山（单品上限 3）：满补 3/3 时 800 金够包圆原地收尾；454 金不够包圆仍让位给未满补 31024 叠层
        st_r44_2star_rich = dict(
            st_r44_capped,
            gold=800,
            char_talents={1041: {104101: 5, 10411: 1, 10412: 1}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
            item_restock_tbl={31040: 3},
        )
        ord_2star_rich = ev.order_items_for_arashiyama_restock(raw_r44, st_r44_2star_rich, strategy=store_strat, avail_gold=800)
        self.assertEqual(int(ord_2star_rich[0]["id"]), 31040, f"2★岚山 800金够包圆时满补 31040 须原地收尾: {[x['id'] for x in ord_2star_rich]}")

        st_r44_2star_tight = dict(st_r44_2star_rich, gold=454)
        ord_2star_tight = ev.order_items_for_arashiyama_restock(raw_r44, st_r44_2star_tight, strategy=store_strat, avail_gold=454)
        self.assertEqual(int(ord_2star_tight[0]["id"]), 31024, f"2★岚山 454金不够包圆时须先叠未满补 31024: {[x['id'] for x in ord_2star_tight]}")

        # --- 3) R49 终局清仓同步对齐：800 金够包圆原地收尾 vs 454 金缺钱让位 ---
        st_clr_capped = dict(
            st_r44_capped,
            exp_round=49,
            round=34,
            round_type=3,
            left_round=0,
            store_open=True,
            store_feature_open=True,
        )
        clr_800 = ev.plan_final_match_shop_clearance(dict(st_clr_capped, gold=800), store_strat)
        clr_800_ids = [int(x["id"]) for x in (clr_800.get("items") or []) if int(x.get("price", 0) or 0) > 0]
        self.assertEqual(clr_800_ids[0], 31040, f"R49 800金够包圆清仓满补 31040 须排第1原地清完: {clr_800_ids}")

        clr_454 = ev.plan_final_match_shop_clearance(dict(st_clr_capped, gold=454), store_strat)
        clr_454_ids = [int(x["id"]) for x in (clr_454.get("items") or []) if int(x.get("price", 0) or 0) > 0]
        self.assertIn(clr_454_ids[0], (31035, 31039), f"R49 454金缺钱清仓满补 31040 须让位给高ROI可补货蓝书: {clr_454_ids}")

    def test_arashiyama_zero_loss_min_switch_inline_continuation_and_exhausted_focus(self):
        """
        岚山补货「零策略损耗·最少切项」排单算法回归：
        1) 1★ 半补（cur_r=2 < 3, obs_pct=15）在并列最高单槽 EV 时稳居 ① 号位原地买空，不被未补同款踢飞；
        2) 定理 2 零槽挤占（d_X + D_better <= rem_total 且预算够包圆）时允许刚补出的次优件原地买空；
           一旦存在槽位挤占（rem_total 不足兼顾高单槽大件）或 2★ 正在叠层，严格切回更高单槽大件保 EV 零损；
        3) 第 6 槽刚耗尽（rem_total == 0）时，焦点商品 last_store_buy_item_id 标 inline_finish_prio 原地收尾，
           排在折 0 金小件/普通药水前，但不越过真免费/赌体药且不制造日向返现死锁；
        4) R49 终局清仓同步遵守半补零挤占与满槽焦点收尾。
        """
        store_strat = self._load_store_strat()

        # --- 1) 1★ 岚山 R22 实机同构：31128 刚补出 2 本（obs_pct=15, cur_r=2/3），不得被同价 31112/31120 反超踢飞 ---
        shelf_r22 = [
            {"id": 31112, "num": 2, "price": 15, "orig_price": 45, "restock_effect_pct": 0},
            {"id": 31120, "num": 2, "price": 15, "orig_price": 45, "restock_effect_pct": 0},
            {"id": 31027, "num": 2, "price": 30, "orig_price": 60, "restock_effect_pct": 0},
            {"id": 31128, "num": 2, "price": 15, "orig_price": 45, "restock_effect_pct": 15},
        ]
        raw_r22 = [
            {"id": 31112, "count": 2, "cat": "stat", "kind": "stat", "price": 15, "name": "奇妙弹跳秘籍"},
            {"id": 31120, "count": 2, "cat": "stat", "kind": "stat", "price": 15, "name": "奇妙运控秘籍"},
            {"id": 31027, "count": 2, "cat": "stat", "kind": "stat", "price": 30, "name": "防守秘籍"},
            {"id": 31128, "count": 2, "cat": "stat", "kind": "stat", "price": 15, "name": "奇妙意识秘籍"},
        ]
        st_r22 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=22,
            round=15,
            round_type=2,
            weekend_day=2,
            gold=900,
            ps=100,
            main_char_id=1001,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={1041: {104101: 5, 10411: 1}, 1011: {101101: 5}, 1045: {104501: 5}},
            item_restock_tbl={31128: 2},
            last_store_buy_item_id=31128,
            props={k: 650 for k in range(101, 107)},
            prop_max={k: 2400 for k in range(101, 107)},
            store_ppa={2: 48, 3: 48, 4: 48, 5: 48},
            store_items=shelf_r22,
        )
        ord_r22 = ev.order_items_for_arashiyama_restock(raw_r22, st_r22, strategy=store_strat, avail_gold=900)
        self.assertEqual(int(ord_r22[0]["id"]), 31128, f"1★半补 31128 须稳居①号位原地买空: {[x['id'] for x in ord_r22]}")

        # --- 2) 定理 2 零挤占（rem=4: d_X=1 + D_better=2 <= 4）vs 挤占（rem=2: 1+2 > 2） ---
        shelf_t2 = [
            {"id": 31204, "num": 1, "price": 130, "orig_price": 160},  # 自选三明治（高单槽大件，0★最多吃2槽）
            {"id": 31035, "num": 1, "price": 30, "orig_price": 60},    # 体能秘籍（已补1/2，最多再吃1槽）
        ]
        raw_t2 = [
            {"id": 31204, "count": 1, "cat": "stat", "kind": "stat", "price": 130, "name": "自选三明治"},
            {"id": 31035, "count": 1, "cat": "stat", "kind": "stat", "price": 30, "name": "体能秘籍"},
        ]
        st_t2_no_crowd = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            gold=1000,
            ps=100,
            main_char_id=1001,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={1041: {104101: 5}, 1011: {101101: 5}, 1045: {104501: 5}},
            item_restock_tbl={31035: 1, 31099: 1},  # used=2, rem=4 >= 1+2
            last_store_buy_item_id=31035,
            props={k: 800 for k in range(101, 107)},
            prop_max={k: 2600 for k in range(101, 107)},
            store_ppa={2: 60, 3: 60, 4: 60, 5: 60},
            store_items=shelf_t2,
        )
        ord_no_crowd = ev.order_items_for_arashiyama_restock(raw_t2, st_t2_no_crowd, strategy=store_strat, avail_gold=1000)
        self.assertEqual(int(ord_no_crowd[0]["id"]), 31035, f"零挤占(1+2<=4)时刚补出的 31035 须原地收尾: {[x['id'] for x in ord_no_crowd]}")

        st_t2_crowd = dict(st_t2_no_crowd, item_restock_tbl={31035: 1, 31099: 3})  # used=4, rem=2 < 1+2
        ord_crowd = ev.order_items_for_arashiyama_restock(raw_t2, st_t2_crowd, strategy=store_strat, avail_gold=1000)
        self.assertEqual(int(ord_crowd[0]["id"]), 31204, f"存在槽位挤占(1+2>2)时须让位给高单槽 31204: {[x['id'] for x in ord_crowd]}")

        # 2★ 正在叠层的 31204 绝不被非叠层 31035 抢跑
        st_t2_2star = dict(
            st_t2_no_crowd,
            char_talents={1041: {104101: 5, 10411: 1, 10412: 1}},
            item_restock_tbl={31204: 1, 31035: 1},
            store_items=[
                {"id": 31204, "num": 1, "price": 130, "orig_price": 160, "restock_effect_pct": 25},
                {"id": 31035, "num": 1, "price": 30, "orig_price": 60, "restock_effect_pct": 25},
            ],
        )
        ord_2star = ev.order_items_for_arashiyama_restock(raw_t2, st_t2_2star, strategy=store_strat, avail_gold=1000)
        self.assertEqual(int(ord_2star[0]["id"]), 31204, f"2★叠层大件 31204 不得被低单槽 31035 抢跑: {[x['id'] for x in ord_2star]}")

        # --- 3) 6/6 槽刚耗尽（rem_total == 0）：焦点商品原地收尾，不被折0金/普通药水插队，但真免费仍居首 ---
        shelf_rem0 = [
            {"id": 31056, "num": 1, "price": 0, "orig_price": 0},   # 真免费
            {"id": 31015, "num": 2, "price": 0, "orig_price": 30},  # 折0金
            {"id": 31000, "num": 1, "price": 0, "orig_price": 30},  # 折0金药水
            {"id": 31007, "num": 1, "price": 40, "orig_price": 70}, # 刚触发第6槽的焦点商品
        ]
        raw_rem0 = [
            {"id": 31056, "count": 1, "cat": "free", "kind": "free_urgent", "price": 0, "name": "老板的赠礼"},
            {"id": 31015, "count": 2, "cat": "free", "kind": "free", "price": 0, "name": "偶然饮料"},
            {"id": 31000, "count": 1, "cat": "stamina", "kind": "potion", "price": 0, "name": "精力饮料"},
            {"id": 31007, "count": 1, "cat": "stat", "kind": "stat", "price": 40, "name": "全能饮料"},
        ]
        st_rem0 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=44,
            round=31,
            round_type=1,
            gold=580,
            ps=100,
            main_char_id=1046,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={1041: {104101: 5}},
            item_restock_tbl={31084: 2, 31035: 2, 31031: 1, 31007: 1},  # used=6, rem=0
            last_store_buy_item_id=31007,
            store_items=shelf_rem0,
        )
        ord_rem0 = ev.order_items_for_arashiyama_restock(raw_rem0, st_rem0, strategy=store_strat, avail_gold=580)
        ids_rem0 = [int(x["id"]) for x in ord_rem0]
        self.assertEqual(ids_rem0[0], 31056, f"满槽时真免费仍居首: {ids_rem0}")
        self.assertEqual(ids_rem0[1], 31007, f"满槽时焦点商品 31007 须原地收尾排第2: {ids_rem0}")
        self.assertTrue(bool(ord_rem0[1].get("inline_finish_prio")))

        # 无焦点 ID 时保持原顺序零漂移
        ord_rem0_nf = ev.order_items_for_arashiyama_restock(raw_rem0, dict(st_rem0, last_store_buy_item_id=0), strategy=store_strat, avail_gold=580)
        self.assertEqual([int(x["id"]) for x in ord_rem0_nf], [31056, 31015, 31000, 31007])

        # --- 4) R49 终局清仓：6/6 满槽焦点商品稳居第 1 原地收尾 ---
        st_clr_rem0 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=49,
            round=34,
            round_type=3,
            left_round=0,
            gold=500,
            ps=120,
            store_open=True,
            store_feature_open=True,
            main_char_id=1046,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={1041: {104101: 5}},
            item_restock_tbl={31024: 2, 31040: 2, 31035: 2},  # used=6, rem=0
            last_store_buy_item_id=31035,
            props={k: 1100 for k in range(101, 107)},
            prop_max={k: 2600 for k in range(101, 107)},
            store_ppa={2: 80, 3: 80},
            store_items=[
                {"id": 31024, "num": 1, "price": 70, "orig_price": 100},
                {"id": 31035, "num": 2, "price": 30, "orig_price": 60},
            ],
        )
        clr_rem0 = ev.plan_final_match_shop_clearance(st_clr_rem0, store_strat)
        clr_rem0_ids = [int(x["id"]) for x in (clr_rem0.get("items") or []) if int(x.get("price", 0) or 0) > 0]
        self.assertEqual(clr_rem0_ids[0], 31035, f"R49 满槽焦点商品 31035 须排第1原地清完: {clr_rem0_ids}")

    def test_issue44_45_46_shirakami_super_drink_30063_full_chain(self):
        """
        回归 Issue #44 / #45 / #46：2★ 白神「超·白神特制饮料」(30063, 原价30金, 精力+70, 占岚山补货槽) 全链路识别。
        """
        store_strat = ev.load_strategy("store_flow")
        train_strat = ev.load_strategy("training_flow")

        base_kw = dict(
            ps_max=130,
            gold=250,
            main_char_id=1041,
            teammate_char_ids=[1045, 1011, 1019, 1038],
            building_levels={1: 1, 2: 0, 3: 3, 4: 2},
            building_levels_by_mat={21: 2, 22: 2, 23: 1},
            weekend_teammates={102: 0, 103: 1, 104: 0, 105: 0, 17: 0},
            store_items=[
                {"id": 30063, "price": 0, "num": 1},
                {"id": 31020, "price": 70, "num": 2},
                {"id": 31015, "price": 0, "num": 2},
            ],
            gasha_items=[
                {"cfg_id": 30030, "price": 60},
                {"cfg_id": 30025, "price": 60},
                {"cfg_id": 30054, "price": 80},
            ],
        )

        # 1) 常量/命名/元数据/岚山占槽校验
        st_r6 = self._make_top_store_ch6_state(exp_round=6, round=6, round_type=2, weekend_day=1, ps=66, **base_kw)
        self.assertEqual(ev.SHIRAKAMI_SUPER_DRINK_PS.get(30063), 70)
        self.assertNotIn(30063, ev.SHIRAKAMI_FREE_ITEM_IDS)
        self.assertEqual(ev.is_shirakami_special_store_item(30063, 0, st_r6), (True, False))
        self.assertEqual(ev.is_shirakami_special_store_item(30063, 30, st_r6), (True, False))
        self.assertEqual(ev.resolve_shirakami_store_item_name(30063, 0, st_r6), "超·白神特制饮料")
        self.assertEqual(ev.resolve_shirakami_store_item_name(30063, 30, st_r6), "超·白神特制饮料")
        self.assertTrue(ev.is_store_item_arashiyama_restockable({"id": 30063, "price": 0}, st_r6))
        self.assertTrue(ev.is_store_item_arashiyama_restockable({"id": 30063, "price": 30}, st_r6))
        meta_0 = ev._get_stamina_potion_meta(30063, 0, st_r6)
        meta_30 = ev._get_stamina_potion_meta(30063, 30, st_r6)
        self.assertIsNotNone(meta_0)
        self.assertEqual(meta_0["name"], "超·白神特制饮料")
        self.assertEqual(meta_0["cat"], "stamina")
        self.assertEqual(meta_0["ps"], 70)
        self.assertEqual(meta_0["orig_price"], 30)
        self.assertFalse(meta_0["is_shirakami_free"])
        self.assertEqual(meta_30["ps"], 70)
        self.assertFalse(meta_30["is_shirakami_free"])

        # 同时存在 0★ 不占槽 30049 与 2★ 占槽 30063 时，优先不占槽 30049
        st_both = dict(
            st_r6,
            exp_round=17,
            round_type=1,
            ps=40,
            store_items=[{"id": 30063, "price": 0, "num": 1}, {"id": 30049, "price": 0, "num": 1}],
        )
        best_pot = ev.find_best_stamina_potion(st_both["store_items"], 200, 40, 130, 100, state=st_both, strategy=store_strat)
        self.assertEqual(best_pot["id"], 30049)
        self.assertFalse(best_pot["occupies_arashiyama_slot"])

        # 2) #44：W1 R6 周六 66/130 体不催当场买 30063 防溢体，绝不以 cat="special" 强推
        adv_44 = ev.evaluate_weekend_and_shop(st_r6, store_strat)
        buys_44 = adv_44.get("recommended_shop_buys") or []
        self.assertNotIn(30063, [b["id"] for b in buys_44], f"#44 R6 66/130 体不应催买 30063: {buys_44}")
        self.assertFalse(any(b.get("cat") == "special" for b in buys_44))

        # 3) #45：W1 R7 周日 41/130 体识别 30063 (0金+70体) 进周末补体规划，不再盲推湖边大休 (9, 103)
        st_r7_41 = self._make_top_store_ch6_state(exp_round=7, round=7, round_type=2, weekend_day=2, ps=41, **base_kw)
        adv_45_st = ev.evaluate_weekend_and_shop(st_r7_41, store_strat)
        adv_45_tr = ev.evaluate_weekend_and_shop(st_r7_41, train_strat)
        self.assertNotEqual(adv_45_st["best_act"], (9, 103), f"#45 商店流有 30063 不得盲推湖边大休: {adv_45_st['headline']}")
        self.assertNotEqual(adv_45_tr["best_act"], (9, 103), f"#45 训练流有 30063 不得盲推湖边大休: {adv_45_tr['headline']}")
        self.assertIn("超·白神特制饮料", adv_45_st["headline"])
        self.assertIn("超·白神特制饮料", adv_45_tr["headline"])

        # R7 周日低体 ps=34（不够直接重打工）：先喝 30063(cat="stamina") 再重打工
        st_r7_34 = dict(st_r7_41, ps=34)
        adv_45_low = ev.evaluate_weekend_and_shop(st_r7_34, store_strat)
        self.assertIn(adv_45_low["best_act"], ((8, 20), (10, 105)))
        buys_low = {b["id"]: b for b in (adv_45_low.get("recommended_shop_buys") or [])}
        self.assertIn(30063, buys_low)
        self.assertEqual(buys_low[30063]["cat"], "stamina")

        # 4) #46：满体 130/130（周日与平日）以及决赛日清仓均不推荐 30063
        st_46_wk = self._make_top_store_ch6_state(exp_round=14, round=10, round_type=2, weekend_day=2, ps=130, **base_kw)
        adv_46_wk = ev.evaluate_weekend_and_shop(st_46_wk, store_strat)
        self.assertNotIn(30063, [b["id"] for b in (adv_46_wk.get("recommended_shop_buys") or [])])
        st_46_wd = self._make_top_store_ch6_state(exp_round=12, round=10, round_type=1, ps=130, **base_kw)
        self.assertNotIn(30063, [x["id"] for x in ev.extract_weekday_shop_items(st_46_wd, [], strategy=store_strat)])

        st_fin = dict(
            st_46_wd,
            exp_round=49,
            round_type=3,
            ps=40,
            gold=200,
            store_items=[{"id": 30063, "price": 0, "num": 1}, {"id": 30057, "price": 0, "num": 1}, {"id": 31020, "price": 70, "num": 1}],
        )
        clr_ids = [x["id"] for x in (ev.plan_final_match_shop_clearance(st_fin, store_strat).get("items") or [])]
        self.assertNotIn(30063, clr_ids)
        self.assertIn(30057, clr_ids)

        # 5) 免费血库（无 eff66 为 70、叠 eff66 +12% 为 floor(70*1.12)=78）与无名雪原价 30 金比价分流
        st_bank_0 = dict(st_46_wd, exp_round=17, ps=54, store_extra_effect_pct=0, store_items=[{"id": 30063, "price": 0, "num": 1}])
        st_bank_0_eff66 = dict(st_bank_0, store_extra_effect_pct=12)
        st_bank_30 = dict(st_bank_0, teammate_char_ids=[1045, 1011, 1038, 1007], store_items=[{"id": 30063, "price": 30, "num": 1}])
        self.assertEqual(ev._get_store_free_stamina_bank(st_bank_0)[0], 70)
        self.assertEqual(ev._get_store_free_stamina_bank(st_bank_0_eff66)[0], 78)
        self.assertEqual(ev._get_store_free_stamina_bank(st_bank_30), (0, 0))
        self.assertFalse(ev.is_recommended_free_store_item({"id": 30063, "price": 30, "num": 1}, st_bank_30))

        st_paid_wk = self._make_top_store_ch6_state(
            exp_round=14,
            round=10,
            round_type=2,
            weekend_day=2,
            ps=41,
            **{
                **base_kw,
                "teammate_char_ids": [1045, 1011, 1038, 1007],
                "store_items": [{"id": 30063, "price": 30, "num": 1}, {"id": 31000, "price": 30, "num": 2}],
            },
        )
        adv_paid = ev.evaluate_weekend_and_shop(st_paid_wk, store_strat)
        buys_paid = {b["id"]: b for b in (adv_paid.get("recommended_shop_buys") or [])}
        self.assertIn(30063, buys_paid, f"无名雪 30 金 +70 体应正常走买药比价入选: {adv_paid.get('recommended_shop_buys')}")
        self.assertEqual(buys_paid[30063]["cat"], "stamina")

    def test_saturday_defers_shirakami_free_and_special_items_until_sunday(self):
        """
        周六(非末周)跨周六➔周日不刷店：
        1) 雪原 W5 周六现金充裕时，0 金白神属性/送钱道具 (30021/30035)、老板的赠礼+ (31057) 与白神 2★ 30 金特供 (30057)
           均不催周六单独跑一趟商店，hud_free_tip 为空，HUD 状态角标温和提示留周日一起领；
        2) 周六刷出 #82 笔记继承 (120 金) 且现金不足 (50 金) 时，仅按最小缺口动态解封 Tier 1 送钱礼 (31057)，不乱拆属性货或 2★ 特供；
        3) 龙宫寺买单末日 (377 剩 1 回合) 周六立即放行；
        4) 周日 (weekend_day=2) 一趟清完全部 0 金道具与 2★ 白神特供；
        5) 老剧本 ch5 周六同样收紧：现金够时不催 0 金属性/钱与 2★ 特供，缺钱买 #82 时仅解封 1152 老板的赠礼+。
        """
        import json
        import hud_badges as hb
        import coach_catalogs as cc

        with open(os.path.join(PROJECT_ROOT, "strategies", "store_flow.json"), encoding="utf-8") as f:
            store_strat = json.load(f)

        shelf_blz = [
            {"id": 30021, "num": 1, "price": 0},   # 白神的馈赠 (+84金)
            {"id": 30035, "num": 1, "price": 0},   # 白神的笔记 (随机属性)
            {"id": 31057, "num": 1, "price": 0},   # 老板的赠礼+ (+80金)
            {"id": 30057, "num": 1, "price": 30},  # 白神 2★ 超强力商品 (30金)
            {"id": 31023, "num": 2, "price": 30},  # 弹跳秘籍
        ]
        # 1) 雪原 W5 周六 (R34) 现金充裕 (500 金)：零周六购物催促
        st_sat_rich = self._make_top_store_ch6_state(
            exp_round=34, round=24, round_type=2, weekend_day=1,
            ps=120, gold=500,
            main_char_id=1011,
            teammate_char_ids=[1045, 1029, 1038, 1007],
            store_items=shelf_blz,
            gashapon_list=[{"idx": 1, "cfg_id": 30005, "price": 60, "bought": 0, "mates": 0}],
        )
        wk_sat_rich = ev.evaluate_weekend_and_shop(st_sat_rich, store_strat)
        self.assertEqual(wk_sat_rich.get("recommended_shop_buys"), [])
        self.assertEqual(wk_sat_rich.get("hud_free_tip"), "")
        self.assertFalse(any("先领商店 0 金" in s for s in (wk_sat_rich.get("plan_steps") or [])))
        self.assertTrue(hb._is_blizzard_deferred_free_gift_for_hud(shelf_blz[0], st_sat_rich, cc.BLIZZARD_STORE_ITEM_CATALOG))
        st_sum_sat = hb.build_blizzard_shop_status_summary(st_sat_rich, cc.BLIZZARD_STORE_ITEM_CATALOG)
        self.assertEqual(st_sum_sat.get("deferred_gift_badge"), "商店｜赠礼留周日一起领")

        # 2) 雪原 W5 周六现金不足 (50 金) 且扭蛋池有 #82 笔记继承 (30052, 120 金)：仅按最小缺口解封 31057 (+80 金)
        st_sat_short = dict(
            st_sat_rich,
            gold=50,
            gashapon_list=[{"idx": 1, "cfg_id": 30052, "price": 120, "bought": 0, "mates": 0}],
        )
        wk_sat_short = ev.evaluate_weekend_and_shop(st_sat_short, store_strat)
        short_ids = [b["id"] for b in (wk_sat_short.get("recommended_shop_buys") or [])]
        self.assertEqual(short_ids, [31057], f"缺 70 金应仅解封 Tier1 31057，实际: {wk_sat_short.get('recommended_shop_buys')}")
        self.assertIn("0金凑钱", wk_sat_short.get("hud_free_tip") or "")
        self.assertTrue(any("周六凑钱" in s for s in (wk_sat_short.get("plan_steps") or [])))

        # 3) 龙宫寺免费买单末日 (377 剩 1 回合)：周六立即放行 0 金福利
        st_sat_377 = dict(st_sat_rich, active_states={377}, state_rounds={377: 1})
        wk_sat_377 = ev.evaluate_weekend_and_shop(st_sat_377, store_strat)
        ids_377 = {b["id"] for b in (wk_sat_377.get("recommended_shop_buys") or [])}
        self.assertTrue({30021, 30035, 31057}.issubset(ids_377))

        # 4) 雪原 W5 周日 (R35, weekend_day=2)：全部 0 金道具与 2★ 白神特供一趟清完
        st_sun = dict(st_sat_rich, exp_round=35, round=24, weekend_day=2)
        wk_sun = ev.evaluate_weekend_and_shop(st_sun, store_strat)
        sun_ids = {b["id"] for b in (wk_sun.get("recommended_shop_buys") or [])}
        self.assertTrue({30021, 30035, 31057, 30057}.issubset(sun_ids), f"周日应一趟清完，实际: {wk_sun.get('recommended_shop_buys')}")
        self.assertIn("刷店前领0金", wk_sun.get("hud_free_tip") or "")

        # 5) 老剧本 ch5 周六同步收紧：现金够时留周日，缺钱买 #82 时仅解封 1152
        st_ch5_sat = {
            "chapter_cfg_id": 5,
            "exp_round": 20,
            "round": 20,
            "round_type": 2,
            "weekend_day": 1,
            "ps": 120,
            "ps_max": 130,
            "gold": 500,
            "main_char_id": 1045,
            "teammate_char_ids": [1045, 1029, 1038, 1007],
            "props": {101: 700, 102: 700, 103: 700, 104: 700, 105: 700, 106: 700},
            "prop_max": {101: 2000, 102: 2000, 103: 2000, 104: 2000, 105: 2000, 106: 2000},
            "store_items": [
                {"id": 30007, "num": 1, "price": 0},   # 白神的训练手册
                {"id": 30021, "num": 1, "price": 0},   # 白神的馈赠
                {"id": 1152, "num": 1, "price": 0},    # 老板的赠礼+ (+80金)
                {"id": 30057, "num": 1, "price": 30},  # 白神 2★ 30金特供
            ],
            "gashapon_list": [{"idx": 1, "cfg_id": 22, "price": 80, "bought": 0, "mates": 0}],
            "minigame_list": [],
            "active_states": set(),
            "state_rounds": {},
        }
        wk_ch5_rich = ev.evaluate_weekend_and_shop(st_ch5_sat, store_strat)
        self.assertEqual(wk_ch5_rich.get("recommended_shop_buys"), [])
        self.assertEqual(wk_ch5_rich.get("hud_free_tip"), "")

        st_ch5_short = dict(
            st_ch5_sat,
            gold=50,
            gashapon_list=[{"idx": 1, "cfg_id": 82, "price": 120, "bought": 0, "mates": 0}],
        )
        wk_ch5_short = ev.evaluate_weekend_and_shop(st_ch5_short, store_strat)
        ch5_short_ids = [b["id"] for b in (wk_ch5_short.get("recommended_shop_buys") or [])]
        self.assertEqual(ch5_short_ids, [1152], f"ch5 缺 70 金应仅解封 1152，实际: {wk_ch5_short.get('recommended_shop_buys')}")
        self.assertIn("0金凑钱", wk_ch5_short.get("hud_free_tip") or "")


class TestArashiyamaMidweekPotionVsEarlyClear(unittest.TestCase):
    """岚山吟子（1041）周中买药/神之庇佑 vs 提前清槽（至 0 槽即停）三选一 EV 决策与 W1 周末对齐回归。"""

    @staticmethod
    def _store_strat() -> dict:
        strat = dict(ev.get_default_strategy())
        strat["archetype"] = "store"
        strat["strategy_archetype"] = "store"
        return strat

    @staticmethod
    def _make_bliz_arashi_state(**overrides) -> dict:
        st = {
            "chapter_cfg_id": 6,
            "exp_round": 31,
            "round": 21,
            "round_type": 1,
            "weekend_day": 0,
            "ps": 43,
            "ps_max": 130,
            "gold": 1103,
            "main_char_id": 1046,
            "teammate_char_ids": [1041, 1045, 1047, 1011],
            "char_talents": {},
            "props": {101: 720, 102: 710, 103: 700, 104: 740, 105: 730, 106: 700},
            "prop_max": {101: 2000, 102: 2000, 103: 2000, 104: 2000, 105: 2000, 106: 2000},
            "building_levels_by_mat": {21: 7, 22: 7, 23: 5},
            "building_materials": {21: 17, 22: 7, 23: 1},
            "season_enhance_total_lv": 110,
            "store_ppa": {0: 0, 1: 0, 2: 43, 3: 38, 4: 38, 5: 38},
            "store_extra_effect_pct": 0,
            "item_restock_tbl": {31036: 2},  # 已用 2 槽 -> rem_total = 4/6，且 31036 已达 0★ 上限
            "normal_store_buy_cnt": 0,
            "active_states": set(),
            "state_rounds": {},
            "store_items": [
                {"id": 31200, "num": 1, "price": 40},   # 牧场牛奶（占槽，+40体）
                {"id": 31036, "num": 1, "price": 120},  # 已满补属性大件（cur_r=2 == per_cap=2，绝不可被清槽放行）
                {"id": 31037, "num": 1, "price": 120},  # 可补货属性大件 1（体能秘籍++）
                {"id": 31013, "num": 1, "price": 120},  # 可补货属性大件 2（专属饮料++）
                {"id": 31021, "num": 1, "price": 120},  # 可补货属性大件 3（投射秘籍++）
                {"id": 31025, "num": 1, "price": 120},  # 可补货属性大件 4（弹跳秘籍++）
                {"id": 31009, "num": 1, "price": 120},  # 可补货属性大件 5（全能饮料++）
                {"id": 31012, "num": 1, "price": 90},   # 可补货属性大件 6（专属饮料+）
                {"id": 30035, "num": 1, "price": 0},    # 0 金延后白神赠礼（必须留周末）
                {"id": 31057, "num": 1, "price": 0},    # 0 金纯送钱赠礼（现金充足时必须留周末）
            ],
        }
        st.update(overrides)
        return st

    def test_r31_zero_dppa_triggers_early_clear_and_stops_at_zero_slots(self):
        strat = self._store_strat()
        st = self._make_bliz_arashi_state()
        dppa = ev.calc_blizzard_cycle_expected_dppa(st)
        self.assertEqual(dppa["avg"], 0.0, f"R31 营7/餐7(7/58)/球5 刷店前 ΔPPA 应为 0%: {dppa}")

        scored = [
            {"idx": 0, "name": "💤休息", "score": 82.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": 76.0, "raw_zero_fail_score": 126.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 24, "ps": -22}},
        ]
        pot_adv = ev.eval_weekday_stamina_potion_advice(st, st["store_items"], scored_cmds=scored, strategy=strat)
        self.assertIsNotNone(pot_adv)
        self.assertTrue(pot_adv.get("arashi_early_clear"), f"R31 零 ΔPPA 应选方案 B 先清槽再喝药: {pot_adv}")

        items = ev.extract_weekday_shop_items(st, scored_cmds=scored, strategy=strat)
        kinds = [x["kind"] for x in items]
        ids = [x["id"] for x in items]
        self.assertIn("stat", kinds, f"方案 B 应放行可补货属性大件清槽: {items}")
        self.assertIn("potion", kinds, f"方案 B 清槽后应保留精力药: {items}")
        self.assertLess(kinds.index("stat"), kinds.index("potion"), f"可补货属性大件必须排在精力药之前: {items}")
        self.assertNotIn(31036, ids, f"已达单品补货上限的 31036 绝不可在周中清槽放行: {items}")
        self.assertNotIn(30035, ids, f"0 金吃 PPA 赠礼 30035 必须留周末: {items}")

        # 模拟 rem_total 清到 0：立刻只剩精力药，余货与 0 金赠礼全部留周末
        st_zero = dict(st, item_restock_tbl={31036: 2, 31037: 2, 31013: 2})
        items_zero = ev.extract_weekday_shop_items(st_zero, scored_cmds=scored, strategy=strat)
        self.assertEqual([x["id"] for x in items_zero], [31200], f"rem_total 归 0 后应立刻停清只剩精力药: {items_zero}")

    def test_r22_camp_lv5_to_lv6_blocks_early_clear_and_arbitrates_a_vs_c(self):
        strat = self._store_strat()
        st = self._make_bliz_arashi_state(
            exp_round=22,
            round=15,
            gold=920,
            ps=56,
            building_levels_by_mat={21: 5, 22: 6, 23: 4},
            building_materials={21: 31, 22: 40, 23: 13},
            item_restock_tbl={},  # rem_total = 6/6
            store_items=[
                {"id": 31000, "num": 1, "price": 0},    # 2★名雪折 0 金精力饮料（仍占补货槽）
                {"id": 31037, "num": 1, "price": 100},
                {"id": 31013, "num": 1, "price": 100},
                {"id": 31012, "num": 1, "price": 70},
                {"id": 31020, "num": 1, "price": 70},
                {"id": 31024, "num": 1, "price": 70},
                {"id": 31023, "num": 1, "price": 40},
            ],
        )
        dppa = ev.calc_blizzard_cycle_expected_dppa(st)
        self.assertGreaterEqual(dppa[2], 24.0, f"R22 营5(31/38) 预期 ΔPPA 应 >= +24%: {dppa}")
        self.assertGreaterEqual(dppa[3], 20.0, f"R22 营5(31/38) 全桶 ΔPPA 应 >= +20%: {dppa}")
        opp_r22 = ev.calc_arashiyama_slot_opp_cost(
            st, st["store_items"], [{"id": 31000, "qty": 1, "price": 0}], strategy=strat
        )
        self.assertGreater(opp_r22, 20.0, f"R22 富余高槽值货架下 31000 占槽机会成本应 > 20 EV: {opp_r22}")

        # 1) 普通低收益救训（RescueNetEV < SlotOppCost）：选方案 C，既不开清也不误推折 0 金 31000 偷烧槽
        scored_small = [
            {"idx": 6, "name": "6号·意识", "score": 115.0, "raw_zero_fail_score": 115.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 4}},
            {"idx": 1, "name": "1号·投射", "score": 82.0, "raw_zero_fail_score": 96.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 12, "ps": -20}},
        ]
        adv_small = ev.eval_weekday_stamina_potion_advice(st, st["store_items"], scored_cmds=scored_small, strategy=strat)
        self.assertIsNone(adv_small, f"R22 低收益救训不应为了小赚去烧高价值补货槽: {adv_small}")

        # 2) 超级大训（RescueNetEV >> SlotOppCost）：严禁开清，但方案 A 依然推荐直接买药救大训
        scored_mega = [
            {"idx": 0, "name": "💤休息", "score": 80.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": 70.0, "raw_zero_fail_score": 185.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 28, "ps": -22}},
        ]
        adv_mega = ev.eval_weekday_stamina_potion_advice(st, st["store_items"], scored_cmds=scored_mega, strategy=strat)
        self.assertIsNotNone(adv_mega, "R22 超级大训方案 A 扣完槽损仍大赚，应继续推荐买药")
        self.assertFalse(adv_mega.get("arashi_early_clear"), f"R22 营舍即将升 Lv6 严禁周中清槽: {adv_mega}")
        items_mega = ev.extract_weekday_shop_items(st, scored_cmds=scored_mega, strategy=strat)
        self.assertFalse(any(x["kind"] == "stat" for x in items_mega), f"R22 方案 A 不得放出属性书: {items_mega}")

    def test_free_shirakami_beats_zero_gold_restockable_without_early_clear(self):
        strat = self._store_strat()
        st = self._make_bliz_arashi_state(
            exp_round=31,
            store_items=[
                {"id": 30049, "num": 1, "price": 0},    # 0★ 白神特制饮料（不占槽）
                {"id": 31000, "num": 1, "price": 0},    # 折 0 金占槽精力饮料
                {"id": 31037, "num": 1, "price": 120},
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
                {"id": 31009, "num": 1, "price": 120},
            ],
        )
        scored = [
            {"idx": 0, "name": "💤休息", "score": 80.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": 72.0, "raw_zero_fail_score": 120.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 20, "ps": -20}},
        ]
        adv = ev.eval_weekday_stamina_potion_advice(st, st["store_items"], scored_cmds=scored, strategy=strat)
        self.assertIsNotNone(adv)
        self.assertEqual(adv["pot"]["id"], 30049, f"有不占槽 30049 时应直接喝 30049: {adv}")
        self.assertFalse(adv.get("arashi_early_clear"), "喝不占槽免费饮不得触发清槽")
        self.assertEqual(adv.get("arashi_slot_cost", 0.0), 0.0)

    def test_poor_gold_slack_slots_zero_opp_cost(self):
        strat = self._store_strat()
        st = self._make_bliz_arashi_state(
            exp_round=23,
            round=16,
            gold=162,
            ps=42,
            item_restock_tbl={},  # rem_total = 6/6，但穷局加周末零用钱也填不满 6 槽
            store_items=[
                {"id": 31000, "num": 1, "price": 30},
                {"id": 31037, "num": 1, "price": 120},
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
            ],
        )
        opp = ev.calc_arashiyama_slot_opp_cost(
            st, st["store_items"], [{"id": 31000, "qty": 1, "price": 30}], strategy=strat
        )
        self.assertEqual(opp, 0.0, f"162 金缺钱局松弛槽机会成本应为 0.0: {opp}")
        scored = [
            {"idx": 0, "name": "💤休息", "score": 80.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": 74.0, "raw_zero_fail_score": 115.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 22, "ps": -20}},
        ]
        adv = ev.eval_weekday_stamina_potion_advice(st, st["store_items"], scored_cmds=scored, strategy=strat)
        self.assertIsNotNone(adv, "缺钱松弛槽下低体救训不应被误杀")
        self.assertEqual(adv.get("arashi_slot_cost", 0.0), 0.0)

    def test_item_at_per_item_cap_zero_slot_opp_cost(self):
        strat = self._store_strat()
        st = self._make_bliz_arashi_state(
            exp_round=22,
            gold=1150,
            building_levels_by_mat={21: 5, 22: 6, 23: 4},
            building_materials={21: 31, 22: 40, 23: 13},
            item_restock_tbl={31000: 2},  # 0★ per_item_cap=2 已满补，再买 31000 绝不占槽
            store_items=[
                {"id": 31000, "num": 1, "price": 30},
                {"id": 31037, "num": 1, "price": 120},
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
                {"id": 31009, "num": 1, "price": 120},
            ],
        )
        self.assertFalse(ev.can_item_consume_arashiyama_slot({"id": 31000, "num": 1, "price": 30}, st))
        opp = ev.calc_arashiyama_slot_opp_cost(
            st, st["store_items"], [{"id": 31000, "qty": 1, "price": 30}], strategy=strat
        )
        self.assertEqual(opp, 0.0, f"单品已达补货上限 (cur_r>=per_cap) 时槽位机会成本必须为 0.0: {opp}")

    def test_zero_fail_shield_w1_weekend_and_no_arashi_zero_drift(self):
        strat = self._store_strat()
        # 1) 神之庇佑：R31 零 ΔPPA 触发方案 B 清槽，R22 低收益被槽位机会成本拦下
        st_r31_zf = self._make_bliz_arashi_state(
            ps=25,
            store_items=[
                {"id": 31049, "num": 1, "price": 50},   # 神之庇佑
                {"id": 31037, "num": 1, "price": 120},
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
                {"id": 31009, "num": 1, "price": 120},
                {"id": 31012, "num": 1, "price": 90},
            ],
        )
        scored_zf = [
            {"idx": 0, "name": "💤休息", "score": 82.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": 45.0, "raw_zero_fail_score": 115.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 45, "ps": -24}},
        ]
        zf_r31 = ev.eval_weekday_zero_fail_advice(st_r31_zf, st_r31_zf["store_items"], scored_cmds=scored_zf, strategy=strat)
        self.assertIsNotNone(zf_r31)
        self.assertTrue(zf_r31.get("arashi_early_clear"), f"R31 零 ΔPPA 下神之庇佑应触发先清槽再买庇佑: {zf_r31}")

        st_r22_zf = dict(
            st_r31_zf,
            exp_round=22,
            round=15,
            ps=58,
            gold=920,
            building_levels_by_mat={21: 5, 22: 6, 23: 4},
            building_materials={21: 31, 22: 40, 23: 13},
            item_restock_tbl={},
            store_items=[
                {"id": 31049, "num": 1, "price": 50},
                {"id": 31037, "num": 1, "price": 100},
                {"id": 31013, "num": 1, "price": 100},
                {"id": 31012, "num": 1, "price": 70},
                {"id": 31020, "num": 1, "price": 70},
                {"id": 31024, "num": 1, "price": 70},
                {"id": 31023, "num": 1, "price": 40},
            ],
        )
        scored_zf_low = [
            {"idx": 0, "name": "💤休息", "score": 88.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": 78.0, "raw_zero_fail_score": 106.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 18, "ps": -22}},
        ]
        zf_r22 = ev.eval_weekday_zero_fail_advice(st_r22_zf, st_r22_zf["store_items"], scored_cmds=scored_zf_low, strategy=strat)
        self.assertIsNone(zf_r22, f"R22 禁清窗下低收益神之庇佑不应偷烧高价值补货槽: {zf_r22}")

        # 2) W1 周末 (R07) 延后窗：带 1041（2★）且富余预算下，plan_shop_potions 扣除真实 SlotOppCost 不再乱买微利占槽药
        st_w1_r07 = self._make_bliz_arashi_state(
            exp_round=7,
            round=5,
            round_type=2,
            weekend_day=2,
            ps=105,
            gold=920,
            char_talents={1041: {10411: 1, 10412: 1}},
            building_levels_by_mat={21: 1, 22: 2, 23: 1},
            building_materials={21: 5, 22: 5, 23: 5},
            store_ppa={0: 0, 1: 0, 2: 10, 3: 10, 4: 0, 5: 0},
            item_restock_tbl={},
            store_items=[
                {"id": 31000, "num": 1, "price": 0},    # 折 0 金占槽精力饮料（仅回 +20 体）
                {"id": 31037, "num": 1, "price": 100},
                {"id": 31013, "num": 1, "price": 100},
                {"id": 31012, "num": 1, "price": 70},
                {"id": 31020, "num": 1, "price": 70},
                {"id": 31024, "num": 1, "price": 70},
                {"id": 31023, "num": 1, "price": 40},
            ],
            gashapon_list=[{"idx": 1, "cfg_id": 30025, "price": 80, "bought": 0, "mates": 0}],
            minigame_list=[],
        )
        wk_arashi = ev.evaluate_weekend_and_shop(st_w1_r07, strat)
        self.assertNotIn("精力饮料", wk_arashi.get("best_compact") or "", f"W1 周末 R07 延后窗高槽损下不应乱买微利折 0 金占槽 31000: {wk_arashi}")

        # 3) 未带 1041 岚山时全链路严格 0.000 零漂移
        st_no_arashi = dict(st_w1_r07, teammate_char_ids=[1045, 1047, 1011, 1019])
        self.assertEqual(
            ev.calc_arashiyama_slot_opp_cost(
                st_no_arashi, st_no_arashi["store_items"], [{"id": 31000, "qty": 1, "price": 0}], strategy=strat
            ),
            0.0,
        )
        self.assertFalse(
            ev.eval_arashiyama_midweek_early_drain(
                dict(st_r31_zf, teammate_char_ids=[1045, 1047, 1011, 1019]),
                st_r31_zf["store_items"],
                50,
                strategy=strat,
            )["feasible"]
        )
        wk_no_arashi = ev.evaluate_weekend_and_shop(st_no_arashi, strat)
        self.assertIn("精力饮料", wk_no_arashi.get("best_compact") or "", f"未带 1041 时 W1 R07 折 0 金 31000 仍应零漂移正常纳入规划: {wk_no_arashi}")

    def test_cross_strategy_unified_arashi_slot_opp_poor_gold_and_r21_onsen_buff(self):
        """跨策略回归 1：
        1) 穷局松弛槽下 calc_arashiyama_non_stat_slot_opp_ev 与 calc_arashiyama_slot_opp_cost 同源归 0，不误杀平日 Buff；
        2) R21 温泉前夜周日同趟清仓时不再前置硬扣岚山占槽损，31104 器材指导教程+ 正常入选且排在属性大件之后（0 占槽）。"""
        strat = self._store_strat()
        # 1) 穷局 (162 金，松弛槽) 下 31104 槽位机会成本必须为 0.0
        st_poor = self._make_bliz_arashi_state(
            exp_round=23,
            round=16,
            gold=162,
            item_restock_tbl={},
            store_items=[
                {"id": 31104, "num": 1, "price": 90, "orig_price": 120},
                {"id": 31037, "num": 1, "price": 120},
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
            ],
        )
        meta_31104 = ev.get_store_item_meta(31104, st_poor)
        self.assertEqual(
            ev.calc_arashiyama_non_stat_slot_opp_ev(31104, 90, st_poor, strategy=strat, meta=meta_31104),
            0.0,
            "缺钱松弛槽下 non_stat 占槽机会成本必须与 slot_opp_cost 一致归 0",
        )

        # 2) R21 周日同趟清仓：带岚山 0/6 槽且预算足以包圆属性货连补 + 31104 时，31104 温泉 Buff 正常入选且排在可补货属性大件之后
        st_r21 = self._make_bliz_arashi_state(
            exp_round=21,
            round=14,
            round_type=2,
            weekend_day=2,
            gold=1500,
            ps=120,
            item_restock_tbl={},
            supactor_trammel={11010: 100, 32003: 100, 35002: 100},
            store_items=[
                {"id": 31104, "num": 1, "price": 90, "orig_price": 120},
                {"id": 31037, "num": 1, "price": 120},
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
                {"id": 31009, "num": 1, "price": 120},
            ],
            gashapon_list=[{"idx": 1, "cfg_id": 30005, "price": 60, "bought": 0, "mates": 0}],
            minigame_list=[],
        )
        wk_r21 = ev.evaluate_weekend_and_shop(st_r21, strat)
        buys_r21 = wk_r21.get("recommended_shop_buys") or []
        buy_ids_r21 = [int(b["id"]) for b in buys_r21]
        self.assertIn(31104, buy_ids_r21, f"R21 周日同趟清仓不应误杀 31104 温泉 Buff: {buys_r21}")
        stat_pos = [i for i, b in enumerate(buys_r21) if b.get("cat") == "stat"]
        self.assertTrue(stat_pos, f"R21 富余预算应同步购入属性大件: {buys_r21}")
        self.assertLess(
            stat_pos[0],
            buy_ids_r21.index(31104),
            f"岚山排序应把属性大件排在 31104 温泉 Buff 之前: {buys_r21}",
        )

    def test_cross_strategy_saturday_cash_unlock_emits_rescue_potion(self):
        """跨策略回归 2：常规周六百目鬼加训高危缺钱，动态解封 0 金送钱礼凑钱后必须同步推荐救训稳药。"""
        strat = self._store_strat()
        st_sat = self._make_bliz_arashi_state(
            exp_round=34,
            round=24,
            round_type=2,
            weekend_day=1,
            ps=32,
            gold=20,
            teammate_char_ids=[1026, 1045, 1038, 1011],  # 百目鬼周六加训，无岚山
            weekend_train=True,
            weekend_train_cmds=[
                _make_cmd(1, gains={101: 110, 102: 50}, ps=-20, fail_rate=28, gold_count=1, rainbow_count=1, mate_count=3, mate_ids=[1026, 1045, 1038]),
                _make_cmd(2, gains={102: 20}, ps=-20, fail_rate=28),
                _make_cmd(3, gains={103: 20}, ps=-20, fail_rate=28),
                _make_cmd(4, gains={104: 20}, ps=-20, fail_rate=28),
                _make_cmd(5, gains={105: 20}, ps=-20, fail_rate=28),
                _make_cmd(6, gains={106: 12}, ps=4, fail_rate=0),
            ],
            store_items=[
                {"id": 31057, "num": 1, "price": 0},   # 老板的赠礼+ (+80金)
                {"id": 31000, "num": 1, "price": 30},  # 精力饮料 (+20体, 30金 > 当前20金)
            ],
            gashapon_list=[{"idx": 1, "cfg_id": 30005, "price": 60, "bought": 0, "mates": 0}],
            minigame_list=[],
        )
        wk_sat = ev.evaluate_weekend_and_shop(st_sat, strat)
        self.assertEqual(wk_sat.get("best_act"), (0, 1), f"超级彩圈周六加训应为首选: {wk_sat.get('headline')}")
        buys_sat = wk_sat.get("recommended_shop_buys") or []
        buy_ids_sat = [int(b["id"]) for b in buys_sat]
        self.assertIn(31057, buy_ids_sat, f"周六加训高危缺钱应先解封 31057 凑钱: {buys_sat}")
        self.assertIn(31000, buy_ids_sat, f"解封凑够 100 金后必须同步推救训稳药 31000，不得漏药: {buys_sat}")
        self.assertLess(buy_ids_sat.index(31057), buy_ids_sat.index(31000))

    def test_cross_strategy_step_cap_respects_arashi_per_item_cap(self):
        """跨策略回归 3：cap_upgradeable_stamina_buys_for_step 规则 A/B 接入单品补货上限判定。"""
        st_base = self._make_bliz_arashi_state(
            exp_round=14,
            round=10,
            round_type=2,
            weekend_day=2,
            ps=80,
            ps_max=130,
            teammate_char_ids=[1041, 1047, 1011, 1045],  # 0★ 岚山 + 日向 + 羽田升阶
            normal_store_buy_cnt=2,
            store_items=[
                {"id": 31000, "num": 1, "price": 0, "orig_price": 30},  # 名雪折 0 金精力饮料
                {"id": 31054, "num": 1, "price": 40, "orig_price": 40}, # 付费酸奶+
            ],
        )
        # 1) 单品未满补 (cur_r=1 < per_cap=2)：仍占岚山槽，规则 A/B 必须跳过 31000
        st_uncapped = dict(st_base, item_restock_tbl={31000: 1})
        out_rule_a_uncap = ev.cap_upgradeable_stamina_buys_for_step(
            [{"id": 31054, "count": 1, "cat": "stamina", "price": 40}],
            st_uncapped,
            entry_style="weekend",
        )
        self.assertEqual([x["id"] for x in out_rule_a_uncap], [31054])
        out_rule_b_uncap = ev.cap_upgradeable_stamina_buys_for_step([], dict(st_uncapped, ps=130), entry_style="weekend")
        self.assertEqual(out_rule_b_uncap, [])

        # 2) 单品已满补 (cur_r=2 == per_cap=2)：买 31000 实际 0 占槽，规则 A 前置博升阶且规则 B 自动领满凑日向返现
        st_capped = dict(st_base, item_restock_tbl={31000: 2})
        out_rule_a_cap = ev.cap_upgradeable_stamina_buys_for_step(
            [{"id": 31054, "count": 1, "cat": "stamina", "price": 40}],
            st_capped,
            entry_style="weekend",
        )
        self.assertEqual([x["id"] for x in out_rule_a_cap], [31000])
        self.assertFalse(out_rule_a_cap[0].get("is_discounted_zero"))

        out_rule_b_cap = ev.cap_upgradeable_stamina_buys_for_step([], dict(st_capped, ps=130), entry_style="weekend")
        self.assertEqual([x["id"] for x in out_rule_b_cap], [31000])
        self.assertFalse(out_rule_b_cap[0].get("is_discounted_zero"))

    def test_cross_strategy_early_drain_never_opens_31208_and_aligns_low_margin_items(self):
        """跨策略回归 4：方案 B 早清槽绝不连带拆封 31208 吃 PPA 福袋，且纯送钱礼/单件低净 EV 门槛对齐。"""
        strat = self._store_strat()
        scored = [
            {"idx": 0, "name": "💤休息", "score": 82.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": 76.0, "raw_zero_fail_score": 126.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 24, "ps": -22}},
        ]
        # 1) 仅有 31208 年货福袋（无纯送钱礼）且当前 30 金买不起 40 金牧场牛奶：
        #    即便开启方案 B，31208 最多仅补救训药 10 金缺口（1 盒），绝不为 360 金清槽大件狂拆 4 盒 31208！
        st_mixed = self._make_bliz_arashi_state(
            gold=30,
            item_restock_tbl={31036: 2, 31037: 2},  # rem_total = 2
            store_items=[
                {"id": 31200, "num": 1, "price": 40},   # 牧场牛奶（救训药 40 金）
                {"id": 31208, "num": 4, "price": 0},    # 4 盒年货福袋 (+100金/盒，吃 PPA 混合礼)
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
            ],
        )
        unlocked_m, paid_m, _ = ev.resolve_weekday_cash_unlock_plan(
            st_mixed, st_mixed["store_items"], scored_cmds=scored, strategy=strat
        )
        cnt_31208 = sum(int(x.get("count", 1) or 1) for x in unlocked_m if int(x.get("id", 0) or 0) == 31208)
        self.assertLessEqual(cnt_31208, 1, f"严禁为方案 B 清槽大件连带拆封多盒 31208: unlocked={unlocked_m}, paid={paid_m}")

        # 2) 当前 100 金已买得起 40 金救训药，仅清槽大件缺钱且货架只有 31208（无纯送钱礼）：严格 0 拆 31208！
        st_mixed_afford_pot = dict(st_mixed, gold=100)
        unlocked_m2, _, _ = ev.resolve_weekday_cash_unlock_plan(
            st_mixed_afford_pot, st_mixed_afford_pot["store_items"], scored_cmds=scored, strategy=strat
        )
        self.assertFalse(
            any(int(x.get("id", 0) or 0) == 31208 for x in unlocked_m2),
            f"仅清槽大件缺钱时绝不可拆封 31208: {unlocked_m2}",
        )

        # 3) 货架有纯送钱礼 31057 (+80金×3) 时，可按需解封 31057 凑清槽钱，绝不动同架 31208
        st_pure_plus_mixed = dict(
            st_mixed,
            gold=280,
            store_items=[
                {"id": 31200, "num": 1, "price": 40},
                {"id": 31057, "num": 3, "price": 0},    # 纯送钱礼 (+80金×3)
                {"id": 31208, "num": 2, "price": 0},    # 混合礼（严禁动）
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
            ],
        )
        unlocked_pm, paid_pm, _ = ev.resolve_weekday_cash_unlock_plan(
            st_pure_plus_mixed, st_pure_plus_mixed["store_items"], scored_cmds=scored, strategy=strat
        )
        self.assertFalse(
            any(int(x.get("id", 0) or 0) == 31208 for x in unlocked_pm),
            f"纯送钱礼存在时绝不可动 31208: {unlocked_pm}",
        )
        if any(x.get("kind") == "potion" for x in paid_pm):
            self.assertTrue(
                any(x.get("arashi_early_drain") for x in paid_pm)
                or ev.calc_arashiyama_slot_opp_cost(
                    dict(st_pure_plus_mixed, gold=280 + sum(int(g.get("gold_gain", 0) or 0) for g in unlocked_pm)),
                    st_pure_plus_mixed["store_items"],
                    [{"id": 31200, "qty": 1, "price": 40}],
                    strategy=strat,
                ) < 20.0
            )

    def test_cross_strategy_w2_to_w6_saturday_pre_drink_slot_cost_and_refresh_eve_alignment(self):
        """跨策略回归 5：
        1) W2~W6 周六重打工前置喝药带 2★ 岚山时优先选不占槽 30049 避开占槽折 0 金 31000；
        2) is_shop_refresh_eve 与 ch7 R43 / ch6 R48 终局单日对齐；
        3) build_blizzard_shop_status_summary 周日即使缺省 weekend_day=1 也不误报留周日。"""
        import hud_badges as hb
        import coach_catalogs as cc

        strat = self._store_strat()
        # 1) W5 周六低体 ps=20，重打工(-25体，需拉到>=40体)前置喝药：同架有 0 金占槽 31000 与 30 金不占槽白神 30049(0金)
        st_sat_wh = self._make_bliz_arashi_state(
            exp_round=34,
            round=24,
            round_type=2,
            weekend_day=1,
            ps=20,
            gold=950,
            char_talents={1041: {10411: 1, 10412: 1}},
            item_restock_tbl={},
            store_items=[
                {"id": 31000, "num": 1, "price": 0, "orig_price": 30},  # 折 0 金占槽精力饮料 (+20体)
                {"id": 30049, "num": 1, "price": 0},                    # 0★ 白神特制饮料 (不占槽, +60体)
                {"id": 31037, "num": 1, "price": 120},
                {"id": 31013, "num": 1, "price": 120},
                {"id": 31021, "num": 1, "price": 120},
                {"id": 31025, "num": 1, "price": 120},
                {"id": 31009, "num": 1, "price": 120},
            ],
            gashapon_list=[{"idx": 1, "cfg_id": 30005, "price": 60, "bought": 0, "mates": 0}],
            minigame_list=[],
        )
        wk_sat_wh = ev.evaluate_weekend_and_shop(st_sat_wh, strat)
        sat_buys = wk_sat_wh.get("recommended_shop_buys") or []
        self.assertFalse(
            any(int(b.get("id", 0) or 0) == 31000 for b in sat_buys),
            f"W5 周六有不占槽 30049 时绝不可选占槽 31000 烧 2★ 岚山补货槽: {sat_buys}",
        )

        # 1b) W5 周六仅有占槽 0 金 31000（无 30049）时，周六重打工前置喝药须扣除真实 2★ 岚山槽损，
        #     对比无岚山对照组应显著拉低周六重打工路由 EV，防止周六抢在周日清属性货前白烧高价值补货槽
        st_sat_only_slot = dict(
            st_sat_wh,
            store_items=[x for x in st_sat_wh["store_items"] if int(x["id"]) != 30049],
        )
        wk_sat_arashi = ev.evaluate_weekend_and_shop(st_sat_only_slot, strat)
        sat_wh_arashi_ev = ((wk_sat_arashi.get("act_ev_map") or {}).get((8, 20)) or {}).get("total_ev")
        st_sat_no_arashi = dict(st_sat_only_slot, teammate_char_ids=[1045, 1047, 1011, 1019], char_talents={})
        wk_sat_no_arashi = ev.evaluate_weekend_and_shop(st_sat_no_arashi, strat)
        sat_wh_no_arashi_ev = ((wk_sat_no_arashi.get("act_ev_map") or {}).get((8, 20)) or {}).get("total_ev")
        self.assertIsNotNone(sat_wh_arashi_ev)
        self.assertIsNotNone(sat_wh_no_arashi_ev)
        # 2★ 岚山虽然提高周日清仓收益，但周六前置买占槽 31000 相对轻打工(8,19)的净优势必须被槽损显著压低
        sat_wl_arashi_ev = ((wk_sat_arashi.get("act_ev_map") or {}).get((8, 19)) or {}).get("total_ev")
        sat_wl_no_arashi_ev = ((wk_sat_no_arashi.get("act_ev_map") or {}).get((8, 19)) or {}).get("total_ev")
        self.assertLess(
            float(sat_wh_arashi_ev) - float(sat_wl_arashi_ev),
            float(sat_wh_no_arashi_ev) - float(sat_wl_no_arashi_ev) - 20.0,
            f"W5 周六前置占槽药应扣除高额 2★ 岚山槽损: arashi={(sat_wh_arashi_ev, sat_wl_arashi_ev)}, no_arashi={(sat_wh_no_arashi_ev, sat_wl_no_arashi_ev)}",
        )

        # 2) is_shop_refresh_eve 终局单日对齐
        self.assertTrue(ev.is_shop_refresh_eve({"chapter_cfg_id": 7, "exp_round": 43, "round_type": 2, "weekend_day": 1}))
        self.assertTrue(ev.is_shop_refresh_eve({"chapter_cfg_id": 6, "exp_round": 48, "round_type": 2, "weekend_day": 1}))
        self.assertFalse(ev.is_shop_refresh_eve({"chapter_cfg_id": 5, "exp_round": 43, "round_type": 1}))
        self.assertTrue(ev.is_shop_refresh_eve({"chapter_cfg_id": 5, "exp_round": 48, "round_type": 2, "weekend_day": 1}))

        # 3) build_blizzard_shop_status_summary 周日 (exp_round=35) 缺省 weekend_day=1 不误报留周日
        st_sun_def = self._make_bliz_arashi_state(
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=1,
            store_items=[{"id": 31057, "num": 1, "price": 0}],
        )
        sum_sun = hb.build_blizzard_shop_status_summary(st_sun_def, cc.BLIZZARD_STORE_ITEM_CATALOG)
        self.assertNotEqual(sum_sun.get("deferred_gift_badge"), "商店｜赠礼留周日一起领")

    def test_ch6_store_flow_doumeki_sat_work_vs_train_and_w6_high_gold_regression(self):
        """雪原 ch6 商店流留金曲线物理校准 + 百目鬼周六加训 vs 重打工回归：
        1) store_extra_effect_pct 预计算路径与直调路径全网格比特一致，W1~W6 跨周单调且超 1600 金真实溢仓衰减；
        2) 复现 22_04_16_r2：W5 R34 与 W6 R41 稳推周六重打工，W3 R20（急招+金爆）稳保周六加训 ➔ 周日急招重工；
        3) 复现 22_04_16_r1：W6 R41（1141金/ext=12%）不再误推街机，优先打工留金进 W7 双店。"""
        strat = self._store_strat()
        # 1) 预计算比特一致 + W1/W2 <= W3 <= W4 <= W5 >= W6 + 超 1600 金真实溢仓衰减
        base_kg = {
            "chapter_cfg_id": 6,
            "season_id": 2,
            "main_char_id": 1013,
            "teammate_char_ids": [1019, 1045, 1011, 1041],
            "char_talents": {1019: {10191: 1, 10192: 1}},
            "active_states": {9903300},
            "witch_burst": True,
            "store_ppa": {2: 90, 3: 90},
            "store_extra_effect_pct": 12,
            "note_egg_bought": True,
            "temperature": -10,
            "weekend_day": 1,
            "round_type": 2,
        }
        wk_rounds = {1: 6, 2: 13, 3: 20, 4: 27, 5: 34, 6: 41}
        curves = {}
        for wk, er in wk_rounds.items():
            st_k = dict(base_kg, exp_round=er, round=max(1, er - wk))
            if wk < 6:
                st_k["witch_burst"] = False
                st_k["active_states"] = set()
                st_k["building_levels_by_mat"] = {21: 6, 22: 7, 23: 5}
                st_k["lamp_level"] = 3
            pre_k = ev.build_keep_gold_precomp(st_k, strategy=strat)
            for g_probe in (0, 80, 200, 450, 750, 1100, 1500, 1900):
                v_dir = ev.calc_keep_gold_ev(float(g_probe), st_k, strategy=strat)
                v_pre = ev.calc_keep_gold_ev(float(g_probe), st_k, strategy=strat, _precomp=pre_k)
                self.assertEqual(v_dir, v_pre, f"W{wk} g={g_probe} 预计算与直调必须比特一致")
            curves[wk] = {g_p: ev.calc_keep_gold_ev(float(g_p), st_k, strategy=strat) for g_p in (300, 600, 1000, 1500, 1800)}
        for g_p in (300, 600, 1000):
            self.assertLessEqual(curves[1][g_p], curves[3][g_p] + 1e-6)
            self.assertLessEqual(curves[3][g_p], curves[4][g_p] + 1e-6)
            self.assertLessEqual(curves[4][g_p], curves[5][g_p] + 1e-6)
            self.assertGreaterEqual(curves[5][g_p], curves[6][g_p] - 1e-6)
        # W6 超 1600 金真实溢仓衰减：g=1700->1800 边际斜率须显著低于 g=400->500
        st_w6_ov = dict(base_kg, exp_round=41, round=29)
        slope_mid = (ev.calc_keep_gold_ev(500.0, st_w6_ov, strategy=strat) - ev.calc_keep_gold_ev(400.0, st_w6_ov, strategy=strat)) / 100.0
        slope_hi = (ev.calc_keep_gold_ev(1800.0, st_w6_ov, strategy=strat) - ev.calc_keep_gold_ev(1700.0, st_w6_ov, strategy=strat)) / 100.0
        self.assertGreaterEqual(slope_mid, 0.95)
        self.assertLessEqual(slope_hi, slope_mid * 0.55)

        def _make_6_sat_cmds(highlight_cmd):
            cmds = []
            for idx in range(1, 7):
                if idx == int(highlight_cmd["idx"]):
                    cmds.append(highlight_cmd)
                else:
                    attr_id = 100 + idx
                    cmds.append({
                        "idx": idx,
                        "gains": {attr_id: 24},
                        "total_stat_gain": 24,
                        "sup_cards": [],
                        "sup_count": 0,
                        "gold_count": 0,
                        "rainbow_count": 0,
                        "mate_ids": [],
                        "mate_count": 0,
                        "is_manager": False,
                        "fail_rate": 0,
                        "ps": 4 if idx == 6 else -4,
                        "pt": 10,
                    })
            return cmds

        def _make_doumeki_sat_state(**overrides):
            st = {
                "chapter_cfg_id": 6,
                "season_id": 2,
                "main_char_id": 1013,
                "teammate_char_ids": [1019, 1045, 1011, 1041],
                "char_talents": {1019: {10191: 1, 10192: 1}},
                "props": {101: 1500, 102: 1350, 103: 1100, 104: 1100, 105: 900, 106: 1400},
                "prop_max": {k: 2600 for k in range(101, 107)},
                "growth_rates": {k: 1.0 for k in range(101, 107)},
                "ps": 90,
                "ps_max": 130,
                "gold": 580,
                "round_type": 2,
                "weekend_day": 1,
                "weekend_train": True,
                "store_ppa": {2: 90, 3: 90},
                "store_extra_effect_pct": 12,
                "note_egg_bought": True,
                "temperature": -10,
                "active_states": {9903300},
                "witch_burst": True,
                "building_levels_by_mat": {21: 7, 22: 9, 23: 7},
                "lamp_level": 3,
                "weekend_selections": {
                    104: {"base_gold": 80, "tips_gold": 20, "status": 1},
                    105: {"base_gold": 180, "tips_gold": 50, "status": 1, "work_level": 3, "work_cnt": 6},
                },
                "store_items": [
                    {"id": 31023, "num": 2, "price": 30},
                    {"id": 31031, "num": 2, "price": 30},
                    {"id": 31027, "num": 2, "price": 30},
                    {"id": 31039, "num": 2, "price": 30},
                    {"id": 31000, "num": 1, "price": 0, "orig_price": 30},
                ],
                "gashapon_list": [{"idx": 1, "cfg_id": 30005, "price": 60, "bought": 0, "mates": 0}],
                "minigame_list": [
                    {"idx": 1, "game_id": 12, "price": 100, "mates": 0},
                ],
                "weekend_train_cmds": _make_6_sat_cmds({
                    "idx": 2,
                    "gains": {102: 52, 104: 18},
                    "total_stat_gain": 70,
                    "sup_cards": [],
                    "sup_count": 0,
                    "gold_count": 0,
                    "rainbow_count": 0,
                    "mate_ids": [1045, 1011],
                    "mate_count": 2,
                    "is_manager": True,
                    "fail_rate": 0,
                    "ps": -6,
                    "pt": 10,
                }),
            }
            st.update(overrides)
            return st

        # 2a) W5 R34（104体 / 393金 / Lv3 重打工 180+50）：真实加训 PK 下稳推周六重打工 (8, 20)
        st_r34 = _make_doumeki_sat_state(
            exp_round=34,
            round=24,
            ps=104,
            gold=393,
            active_states=set(),
            witch_burst=False,
            store_ppa={2: 60, 3: 60},
            weekend_train_cmds=_make_6_sat_cmds({
                "idx": 1,
                "gains": {101: 50, 105: 16},
                "total_stat_gain": 66,
                "sup_cards": [],
                "sup_count": 0,
                "gold_count": 0,
                "rainbow_count": 0,
                "mate_ids": [1045, 1011],
                "mate_count": 2,
                "is_manager": True,
                "fail_rate": 0,
                "ps": -5,
                "pt": 10,
            }),
        )
        wk_r34 = ev.evaluate_weekend_and_shop(st_r34, strat)
        self.assertIn((0, 1), wk_r34["act_ev_map"])
        self.assertEqual(wk_r34["best_act"], (8, 20), f"W5 R34 应主推周六重打工: {wk_r34.get('headline')}")

        # 2b) W6 R41（90体 / 580金 / Lv3 重打工 + 羽田/白神/小灯 hc=3）：真实加训 PK 下稳推周六重打工 (8, 20)
        st_r41 = _make_doumeki_sat_state(exp_round=41, round=29, ps=90, gold=580)
        wk_r41 = ev.evaluate_weekend_and_shop(st_r41, strat)
        self.assertIn((0, 2), wk_r41["act_ev_map"])
        self.assertEqual(wk_r41["best_act"], (8, 20), f"W6 R41 应主推周六重打工: {wk_r41.get('headline')}")

        # 2c) W3 R20（68体 / 314金 / 急招 310+40 + 金爆名雪小灯高光加训）：稳保周六加训 (0, 2)
        st_r20 = _make_doumeki_sat_state(
            exp_round=20,
            round=15,
            ps=68,
            gold=314,
            active_states=set(),
            witch_burst=False,
            props={101: 1100, 102: 950, 103: 635, 104: 545, 105: 442, 106: 1032},
            store_ppa={2: 38, 3: 38},
            building_levels_by_mat={21: 6, 22: 5, 23: 4},
            weekend_selections={
                104: {"base_gold": 80, "tips_gold": 20, "status": 1},
                105: {"base_gold": 310, "tips_gold": 40, "status": 4, "work_level": 2, "work_cnt": 3},
            },
            store_items=[
                {"id": 31031, "num": 2, "price": 30},
                {"id": 31027, "num": 2, "price": 30},
            ],
            weekend_train_cmds=_make_6_sat_cmds({
                "idx": 2,
                "gains": {102: 72, 104: 22},
                "total_stat_gain": 94,
                "sup_cards": [{"card_id": 10001, "trammel": 78, "val": 2, "is_gold": True, "is_rainbow": False}],
                "sup_count": 1,
                "gold_count": 1,
                "rainbow_count": 0,
                "mate_ids": [1019],
                "mate_count": 1,
                "is_manager": True,
                "fail_rate": 0,
                "ps": -5,
                "pt": 10,
            }),
        )
        wk_r20 = ev.evaluate_weekend_and_shop(st_r20, strat)
        self.assertIn((0, 2), wk_r20["act_ev_map"])
        self.assertEqual(wk_r20["best_act"], (0, 2), f"W3 R20 急招+金爆应稳保周六加训: {wk_r20.get('headline')}")

        # 3) 复现 22_04_16_r1 W6 R41（74体 / 1141金 / ext=12%）：不得误推街机，优先打工留金进 W7
        st_r1_w6 = _make_doumeki_sat_state(
            main_char_id=1002,
            exp_round=41,
            round=29,
            ps=74,
            gold=1141,
            weekend_train=False,
            weekend_train_cmds=[],
            store_items=[
                {"id": 31020, "num": 2, "price": 70},
                {"id": 31035, "num": 2, "price": 30},
                {"id": 31031, "num": 2, "price": 30},
            ],
            minigame_list=[
                {"idx": 3, "game_id": 11, "price": 100, "mates": 0},
            ],
        )
        wk_r1_w6 = ev.evaluate_weekend_and_shop(st_r1_w6, strat)
        self.assertEqual(wk_r1_w6["best_act"][0], 8, f"W6 R41 高金 1141g 不得误推街机: {wk_r1_w6.get('headline')}")


class TestPhase4BloodEvBackportRegression(unittest.TestCase):
    """Phase 4（Blood 离线实验室实锤反哺）Knife 1～3 专项回归测试。"""

    def test_k1_r46_final_shop_cap_ev_nonzero_for_capped_rec_stat(self):
        """Knife 1: R46 末训 (rem_trains=0) 双推维已触顶时，雪原 ch6 仍计入 R48 终店+决赛属性入流；ch5 零漂移。"""
        store_strat = ev.load_strategy("store_flow")
        st_r46 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=46,
            round=33,
            ps=130,
            gold=380,
            main_char_id=1004,
            teammate_char_ids=[1019, 1045, 1020, 1013],
            props={101: 1800, 102: 1800, 103: 2411, 104: 1800, 105: 2390, 106: 1800},
            prop_max={101: 2400, 102: 2400, 103: 2411, 104: 2400, 105: 2411, 106: 2400},
            building_levels_by_mat={21: 7, 22: 9, 23: 8},
            store_ppa={2: 45, 3: 45},
        )
        cap_ev = ev.calc_blizzard_cap_ev_single(103, 80, st_r46, store_strat, rem_trains=0)
        self.assertGreater(cap_ev, 25.0, f"R46 顶死维 +80 上限应吸收终店入流而非归零: {cap_ev}")

        # 普通 ch5 场景（非雪原）不受影响
        st_ch5 = dict(st_r46, chapter_cfg_id=5, season_id=1)
        cap_ev_ch5 = ev.calc_blizzard_cap_ev_single(103, 80, st_ch5, store_strat, rem_trains=0)
        self.assertEqual(cap_ev_ch5, 0.0)

    def test_k1_material_reach_prob_smooth_no_integer_cliff(self):
        """Knife 1: blizzard_material_reach_prob 在 3×avg_gain=54 整数边界连续光滑无断崖。"""
        prev = 1.0
        for gap in range(1, 95):
            p = ev.blizzard_material_reach_prob(5, gap, avg_gain=18.0)
            self.assertLessEqual(p, prev + 1e-9, f"gap={gap} 必须单调非增: {prev} -> {p}")
            self.assertLess(prev - p, 0.08, f"gap={gap-1}->{gap} 不得出现断崖跳变: {prev:.4f}->{p:.4f}")
            prev = p

    def test_k1_no_fest_store_dynamic_multiplier_preserved(self):
        """Knife 1: 无雪灯祭下商店流仍保留名雪/岚山/羽田动态乘区，仅扣去雪灯祭 +30% 溢价。"""
        store_strat = ev.load_strategy("store_flow")
        st_top_nofest = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            ps=120,
            gold=800,
            temperature=-28,
            witch_burst=False,
            teammate_char_ids=[1019, 1045, 1041, 1011],
            char_talents={1019: {10192: 1}},
            store_ppa={2: 35, 3: 35},
            building_levels_by_mat={21: 6, 22: 7, 23: 5},
        )
        st_base_nofest = dict(st_top_nofest, teammate_char_ids=[1001, 1002, 1003, 1004], char_talents={})
        top_slope = ev.calc_keep_gold_ev(600.0, st_top_nofest, strategy=store_strat) - ev.calc_keep_gold_ev(
            200.0, st_top_nofest, strategy=store_strat
        )
        base_slope = ev.calc_keep_gold_ev(600.0, st_base_nofest, strategy=store_strat) - ev.calc_keep_gold_ev(
            200.0, st_base_nofest, strategy=store_strat
        )
        self.assertGreater(top_slope, base_slope + 30.0, f"无祭顶配商店流动态乘区不应被清零: {top_slope} vs {base_slope}")

    def test_k1_3star_camp_lv7_to_8_to_9_gating_and_no_compress(self):
        """Knife 1: 3★ 薪火之灯非小灯喂养营舍 Lv.9 免折减且压过 0-PPA 餐车 Lv.8，Lv.7->8 具门控传导。"""
        store_strat = ev.load_strategy("store_flow")
        st_lv8 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=36,
            round=25,
            ps=100,
            gold=700,
            temperature=-17,
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            season_enhance_total_lv=148,
            building_levels_by_mat={21: 8, 22: 7, 23: 7},
            building_materials={21: 50, 22: 40, 23: 10},
            store_ppa={2: 50, 3: 50},
        )
        cmd_camp9 = _make_cmd(6, gains={106: 20}, ps=10, currency_tbl={21: 16})
        cmd_diner8 = _make_cmd(3, gains={103: 20}, ps=-20, currency_tbl={22: 16})
        r_camp9 = ev.calc_blizzard_building_material_ev(cmd_camp9, st_lv8, store_strat)
        r_diner8 = ev.calc_blizzard_building_material_ev(cmd_diner8, st_lv8, store_strat)
        self.assertGreater(r_camp9["ev"], r_diner8["ev"] + 30.0, f"3★营舍Lv9应远胜0-PPA餐车Lv8: {r_camp9} vs {r_diner8}")

        # Lv.7 -> Lv.8 在 3★ 灯下享有高于 0★ 灯的 Lv.9 门控传导（含 enh>=140 降耗表）
        st_lv7_3s = dict(
            st_lv8,
            exp_round=38,
            building_levels_by_mat={21: 7, 22: 9, 23: 6},
            building_materials={21: 32, 22: 0, 23: 0},
            building_consume_tbl={21: {7: 46, 8: 56}},
        )
        st_lv7_0s = dict(st_lv7_3s, lamp_awake_level=0)
        cmd_camp8 = _make_cmd(1, gains={101: 20}, ps=-20, currency_tbl={21: 20})
        ev_3s = ev.calc_blizzard_building_material_ev(cmd_camp8, st_lv7_3s, store_strat)["ev"]
        ev_0s = ev.calc_blizzard_building_material_ev(cmd_camp8, st_lv7_0s, store_strat)["ev"]
        self.assertGreater(ev_3s, ev_0s + 8.0, f"3★营舍Lv7->8应传导Lv9门控价值: 3★={ev_3s} vs 0★={ev_0s}")

    def test_k2_nayuki_discount_inverse_cap_scaling_and_r3_convergence(self):
        """Knife 2: 名雪减价反向缩小满仓需求，且 W6 超满仓尾段收敛至 ~0.08 EV/金、全程严格凹。"""
        store_strat = ev.load_strategy("store_flow")
        st_2s_nayuki = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=42,
            round=30,
            round_type=2,
            weekend_day=2,
            ps=100,
            gold=1800,
            witch_burst=True,
            teammate_char_ids=[1019, 1045, 1041, 1011],
            char_talents={1019: {10192: 1}},
            store_ppa={2: 65, 3: 65},
            building_levels_by_mat={21: 7, 22: 9, 23: 7},
        )
        st_no_nayuki = dict(st_2s_nayuki, teammate_char_ids=[1045, 1041, 1011, 1004], char_talents={})
        tail_2s = (
            ev.calc_keep_gold_ev(2000.0, st_2s_nayuki, strategy=store_strat)
            - ev.calc_keep_gold_ev(1800.0, st_2s_nayuki, strategy=store_strat)
        ) / 200.0
        mid_2s = (
            ev.calc_keep_gold_ev(1300.0, st_2s_nayuki, strategy=store_strat)
            - ev.calc_keep_gold_ev(1100.0, st_2s_nayuki, strategy=store_strat)
        ) / 200.0
        mid_no = (
            ev.calc_keep_gold_ev(1300.0, st_no_nayuki, strategy=store_strat)
            - ev.calc_keep_gold_ev(1100.0, st_no_nayuki, strategy=store_strat)
        ) / 200.0
        self.assertAlmostEqual(tail_2s, 0.08, delta=0.02, msg=f"W6 超满仓尾段应压至 ~0.08: {tail_2s}")
        self.assertLess(mid_2s, mid_no, f"2★名雪+岚山在 1100~1300g 应比无名雪+岚山更早满仓收敛: {mid_2s} vs {mid_no}")

    def test_k2_store_note_egg_done_low_gold_pot_crowdout_and_concavity(self):
        """Knife 2: note_egg_done=True 时商店流仍保低金救命药流动性底仓，且全网格单调凹。"""
        store_strat = ev.load_strategy("store_flow")
        st_done = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=21,
            round=15,
            round_type=2,
            weekend_day=2,
            ps=50,
            gold=200,
            temperature=-10,
            note_egg_done=True,
            teammate_char_ids=[1019, 1045, 1020, 1039],
            char_talents={1019: {10192: 1}},
            store_ppa={2: 35, 3: 35},
            building_levels_by_mat={21: 5, 22: 6, 23: 4},
        )
        vals = [ev.calc_keep_gold_ev(float(g), st_done, strategy=store_strat) for g in range(0, 2001, 20)]
        for i in range(len(vals) - 1):
            self.assertGreaterEqual(vals[i + 1], vals[i] - 1e-6)
        for i in range(1, len(vals) - 1):
            d_l = vals[i] - vals[i - 1]
            d_r = vals[i + 1] - vals[i]
            self.assertLessEqual(d_r, d_l + 1e-4, f"g={i*20} 违反凹性: {d_l} -> {d_r}")
        low_slope = (vals[4] - vals[0]) / 80.0
        mid_slope = (vals[14] - vals[10]) / 80.0
        self.assertGreater(low_slope, mid_slope + 0.03, f"note_egg_done 低金救命药底仓应高于中段: {low_slope} vs {mid_slope}")

    def test_k3_low_star_lamp_material_gated_boost_and_3star_zero_drift(self):
        """Knife 3: 0★/1★ 低星灯仅在 ch6 有建材格提权至 ~28~34 EV，0 材空格硬锁不加权，2★/3★ 与 ch7 零漂移。"""
        store_strat = ev.load_strategy("store_flow")
        w = store_strat["weights"]
        st_3s = _make_blizzard_state(chapter_cfg_id=6, exp_round=4, round=4, has_lamp=True, lamp_awake_level=3, lamp_trammel=13)
        st_2s = dict(st_3s, lamp_awake_level=2)
        st_1s = dict(st_3s, lamp_awake_level=1)
        st_0s = dict(st_3s, lamp_awake_level=0)
        st_ch7_0s = dict(st_0s, chapter_cfg_id=7)

        v3_mat, _ = ev._eval_single_card_trammel_gain_ev(11010, 13, 13, 24, st_3s, w, strategy=store_strat, has_blizzard_material=True)
        v2_mat, _ = ev._eval_single_card_trammel_gain_ev(11010, 13, 13, 24, st_2s, w, strategy=store_strat, has_blizzard_material=True)
        v1_mat, _ = ev._eval_single_card_trammel_gain_ev(11010, 13, 13, 24, st_1s, w, strategy=store_strat, has_blizzard_material=True)
        v0_mat, _ = ev._eval_single_card_trammel_gain_ev(11010, 13, 13, 24, st_0s, w, strategy=store_strat, has_blizzard_material=True)
        v0_nomat, _ = ev._eval_single_card_trammel_gain_ev(11010, 13, 13, 24, st_0s, w, strategy=store_strat, has_blizzard_material=False)
        vch7_0, _ = ev._eval_single_card_trammel_gain_ev(11010, 13, 13, 24, st_ch7_0s, w, strategy=store_strat, has_blizzard_material=True)

        self.assertAlmostEqual(v3_mat, v2_mat, places=2)
        self.assertAlmostEqual(v0_nomat, v3_mat, places=2, msg="0 材空格严禁提权防 -220 崩盘")
        self.assertTrue(27.0 <= v1_mat <= 34.0, f"1★有材单灯应落入 27~34 EV: {v1_mat}")
        self.assertTrue(28.0 <= v0_mat <= 35.5, f"0★有材单灯应落入 28~35.5 EV: {v0_mat}")
        self.assertGreater(v0_mat, v1_mat)
        self.assertLess(vch7_0, 8.0, f"普通 ch7 0★灯不应触发大师提权: {vch7_0}")

    def test_k3_low_star_lamp_stamina_curve_shift_and_concavity(self):
        """Knife 3: 显式 0★/1★ 低星灯将雪原体力势拐点右移 +10 且 W6 target_pot_ps +8，全区严格凹且未标星级零漂移。"""
        strat = _base_strategy()
        st_3s = _make_blizzard_state(chapter_cfg_id=6, exp_round=16, round=11, round_type=1, ps=70, lamp_awake_level=3)
        st_0s = dict(st_3s, lamp_awake_level=0)
        st_unspec = {k: v for k, v in st_3s.items() if k != "lamp_awake_level"}

        c3 = ev._resolve_stamina_potential_curve(st_3s, is_weekend=False, strategy=strat)
        c0 = ev._resolve_stamina_potential_curve(st_0s, is_weekend=False, strategy=strat)
        cu = ev._resolve_stamina_potential_curve(st_unspec, is_weekend=False, strategy=strat)
        self.assertEqual((c3["b1"], c3["b2"], c3["b3"]), (55, 75, 95))
        self.assertEqual((c0["b1"], c0["b2"], c0["b3"]), (65, 85, 105))
        self.assertEqual((cu["b1"], cu["b2"], cu["b3"]), (55, 75, 95))

        # 全区 0..140 严格单调凹
        st_0s_140 = dict(st_0s, ps_max=140)
        vals = [ev.calc_stamina_potential(p, st_0s_140, is_weekend=False, strategy=strat) for p in range(141)]
        for p in range(140):
            self.assertGreaterEqual(vals[p + 1], vals[p])
        for p in range(1, 140):
            self.assertLessEqual(vals[p + 1] - vals[p], (vals[p] - vals[p - 1]) + 1e-6)

        # W6 进 W7 target_pot_ps 对低星灯温和 +8 (90 -> 98)
        ctx_w6_3s = ev.get_upcoming_schedule_context(
            _make_blizzard_state(chapter_cfg_id=6, exp_round=42, round=30, round_type=2, weekend_day=2, lamp_awake_level=3),
            strategy=strat,
        )
        ctx_w6_0s = ev.get_upcoming_schedule_context(
            _make_blizzard_state(chapter_cfg_id=6, exp_round=42, round=30, round_type=2, weekend_day=2, lamp_awake_level=0),
            strategy=strat,
        )
        self.assertEqual(ctx_w6_3s["target_pot_ps"], 90)
        self.assertEqual(ctx_w6_0s["target_pot_ps"], 98)

    def test_k3_r36_snow_lantern_emergency_heat_push_preserves_safe_runs(self):
        """Knife 3: 低强化局 R22/R23 冲 R36 雪灯祭 must_now_succ 抬升保祭紧迫度，安全局零漂移。"""
        strat = _base_strategy()
        # 濒死局 (enh=45, R23, temp=-25, 经 R29 -10°C 后 eff=-35°C，距 -20°C 差 15°C)
        st_emerg = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=23,
            round=16,
            ps=82,
            temperature=-25,
            season_enhance_total_lv=45,
            building_levels_by_mat={21: 4, 22: 3, 23: 7},
            building_materials={21: 12, 22: 10, 23: 12},
        )
        cmd_heat = _make_cmd(1, gains={101: 40}, ps=-20, currency_tbl={21: 18}, preview_temperature=4)
        res_emerg = ev.calc_blizzard_temperature_ev(cmd_heat, st_emerg, strat)
        self.assertGreater(res_emerg["ev"], 88.0, f"R23 濒死保祭 +4°C 升温 EV 应抬升至 >88: {res_emerg}")

        # 安全局 (R23, temp=-8°C -> eff=-18 >= -20，must_now_succ=False) 显著低于濒死保祭态
        st_safe = dict(st_emerg, temperature=-8)
        res_safe = ev.calc_blizzard_temperature_ev(cmd_heat, st_safe, strat)
        self.assertGreater(res_emerg["sprint_ev"], res_safe["sprint_ev"] + 30.0, f"濒死保祭冲刺 EV 应远高于安全局: {res_emerg} vs {res_safe}")
        self.assertGreater(res_emerg["ev"], res_safe["ev"] + 25.0, f"濒死保祭总升温 EV 应远高于安全局: {res_emerg} vs {res_safe}")

    def test_k3_blizzard_high_fail_risk_and_choice_heal_rest_rescue(self):
        """Knife 3: 雪原高危失败率 (39%) 平滑重罚且 ch5 零漂移；残体全红下待弹弹性灯事件不得误杀休息。"""
        # 1) C1 光滑性 + 雪原高危加罚 vs ch5 零漂移
        pen_ch5_39 = ev.calc_train_fail_penalty(250.0, 39)
        pen_bliz_39 = ev.calc_train_fail_penalty(250.0, 39, high_risk_quad=2200.0)
        self.assertGreater(pen_bliz_39, pen_ch5_39 + 12.0)
        self.assertAlmostEqual(
            ev.calc_train_fail_penalty(250.0, 25),
            ev.calc_train_fail_penalty(250.0, 25, high_risk_quad=2200.0),
            places=6,
            msg="<=25% 失败率应严格零漂移",
        )
        step_35 = (
            ev.calc_train_fail_penalty(220.0, 35, high_risk_quad=2200.0)
            - ev.calc_train_fail_penalty(220.0, 34, high_risk_quad=2200.0)
        )
        self.assertLess(step_35, 7.5, f"雪原 34%->35% 步长必须保持光滑无悬崖: {step_35:.2f}")

        # 2) 复现 #9：R22 温泉 ps=38、次日待弹 6101006 (+70体/+50金)、1~5号全红高危，休息应回收弹性折损并胜过 39% 失败格
        store_strat = ev.load_strategy("store_flow")
        st_r22 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=22,
            round=16,
            ps=38,
            gold=364,
            temperature=-21,
            props={101: 1300, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300},
            prop_max={101: 2000, 102: 2000, 103: 2000, 104: 2000, 105: 2000, 106: 2000},
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            lamp_fired_events={"6101002", "6101004"},
            season_enhance_total_lv=143,
            teammate_char_ids=[1019, 1045, 1041, 1011],
            building_levels_by_mat={21: 6, 22: 5, 23: 4},
            building_materials={21: 25, 22: 22, 23: 25},
            store_ppa={2: 35, 3: 35},
        )
        cmds = [
            _make_cmd(1, gains={101: 40}, ps=-30, fail_rate=48),
            _make_cmd(2, gains={102: 54, 104: 20}, ps=-35, fail_rate=39, currency_tbl={21: 15}, npc_currency_tbl={22: 15}, preview_temperature=9),
            _make_cmd(3, gains={103: 35}, ps=-30, fail_rate=52),
            _make_cmd(4, gains={104: 35}, ps=-30, fail_rate=52),
            _make_cmd(5, gains={105: 35}, ps=-30, fail_rate=52),
            _make_cmd(6, gains={106: 25}, ps=6, fail_rate=10),
        ]
        scored = {x["idx"]: x for x in ev.score_training_turn(st_r22, cmds, store_strat)}
        self.assertGreater(
            scored[0]["score"],
            scored[2]["score"],
            f"R22 ps=38 残体全红下休息应胜过 39% 高危格: rest={scored[0]['score']} vs cmd2={scored[2]['score']}",
        )
        self.assertNotIn("无需提前休息", scored[0]["reasons"])


class TestIssue51MochizukiStaminaFix(unittest.TestCase):
    """Issue #51 回归：雪原训练流望月透(1012) + 百目鬼(1013) 卡精力 B_std 四处修复与零漂移守卫。"""

    def test_01_char_talents_str_and_int_keys_equivalent(self):
        """1) char_talents 与 lineup 字符 ID 的 str/int 键在阈值、奖励表、被动损失与队友评分中完全等价。"""
        strat = _base_strategy()
        for lv, exp_th in ((1, 65), (4, 59), (7, 55)):
            st_int = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=16, round=12, ps=70,
                main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
                char_talents={1012: {101201: lv, 10122: 1}, 1013: {101301: 5}},
            )
            st_str = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=16, round=12, ps=70,
                main_char_id="1004", teammate_char_ids=["1012", "1013", "1046", "1030"],
                char_talents={"1012": {"101201": lv, "10122": 1}, "1013": {"101301": 5}},
            )
            self.assertEqual(ev.get_lineup_ps_threshold(st_int), (exp_th, f"望月{exp_th}体线"))
            self.assertEqual(ev.get_lineup_ps_threshold(st_str), ev.get_lineup_ps_threshold(st_int))
            self.assertEqual(ev.get_lineup_ps_bonus_thresholds(st_str), ev.get_lineup_ps_bonus_thresholds(st_int))
            self.assertEqual(
                ev.calc_lineup_ps_passive_turn_ev(st_str, strat),
                ev.calc_lineup_ps_passive_turn_ev(st_int, strat),
            )
        cmd = _make_cmd(1, gains={101: 30, 102: 10}, mate_count=2, mate_ids=[1012, 1046], ps=-20)
        st_int_tm = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=16, round=12, ps=70,
            main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
            char_talents={1012: {101201: 7, 10122: 1}, 1013: {101301: 5}},
        )
        st_str_ct = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=16, round=12, ps=70,
            main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
            char_talents={"1012": {"101201": 7, "10122": 1}, "1013": {"101301": 5}},
        )
        sc_int = ev.calc_lineup_teammate_ev(
            st_int_tm, cmd, 50.0, 1, st_int_tm["props"], st_int_tm["prop_max"], {}, strat["weights"]
        )
        sc_str = ev.calc_lineup_teammate_ev(
            st_str_ct, cmd, 50.0, 1, st_str_ct["props"], st_str_ct["prop_max"], {}, strat["weights"]
        )
        self.assertEqual(sc_str, sc_int)

    def test_02_midweek_drop_penalty_real_potion_knapsack_and_reserve(self):
        """2) 盲区 1：单瓶小药抬不回望月线不减免；双瓶/大药可达按总价封顶；120 金底仓锁住时不误算有药；0 金白神药照常放行。"""
        strat = _base_strategy()
        base = dict(
            chapter_cfg_id=6, exp_round=16, round=12, ps=60,
            main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
            char_talents={1012: {101201: 4}},  # Lv4 -> 59体线
        )
        # 60 - 25 = 35，需 +24 体才能抬回 59 体线
        cmd_drop = _make_cmd(1, gains={101: 35, 102: 10}, ps=-25, fail_rate=0)
        st_no_pot = _make_blizzard_state(**base, gold=300, store_items=[])
        st_one_small = _make_blizzard_state(**base, gold=300, store_items=[{"id": 31000, "num": 1, "price": 30}])
        st_two_small = _make_blizzard_state(**base, gold=300, store_items=[{"id": 31000, "num": 2, "price": 30}])
        st_big_pot = _make_blizzard_state(**base, gold=300, store_items=[{"id": 31001, "num": 1, "price": 50}])
        st_reserve_lock = _make_blizzard_state(**base, gold=140, store_items=[{"id": 31001, "num": 1, "price": 50}])
        st_free_shira = _make_blizzard_state(
            **dict(base, teammate_char_ids=[1012, 1013, 1045, 1030]),
            gold=100,
            store_items=[{"id": 30049, "num": 1, "price": 0}],
        )
        st_lock_shira = _make_blizzard_state(
            **dict(base, teammate_char_ids=[1012, 1013, 1045, 1030]),
            gold=140,
            store_items=[{"id": 31001, "num": 1, "price": 50}],
        )

        def _s1(st):
            return next(x for x in ev.score_training_turn(st, [cmd_drop], strat) if x["idx"] == 1)

        s_none = _s1(st_no_pot)
        s_one = _s1(st_one_small)
        s_two = _s1(st_two_small)
        s_big = _s1(st_big_pot)
        s_lock = _s1(st_reserve_lock)
        s_lock_shira = _s1(st_lock_shira)
        s_free = _s1(st_free_shira)

        self.assertEqual(s_one["score"], s_none["score"], "单瓶 31000(+20) 抬不回 59 线时不得减免罚分")
        self.assertIn("破59体被动", s_one["hud_tags"])
        self.assertGreater(s_two["score"], s_none["score"] + 5.0, "双瓶 31000(+40) 可达时应按总价封顶")
        self.assertNotIn("破59体被动", s_two["hud_tags"])
        self.assertGreater(s_big["score"], s_two["score"], "单瓶 31001(50金) 应比双瓶 31000(60金) 封顶更宽松")
        self.assertIn("破59体被动", s_lock["hud_tags"], "120 金底仓锁住后仅剩 20 金买不起 50 金药，不得误判有药")
        self.assertGreater(s_free["score"], s_lock_shira["score"] + 15.0, "0 金白神特制饮料不受底仓限制，应照常放行抬线")
        self.assertNotIn("破59体被动", s_free["hud_tags"])

    def test_03_friday_doumeki_saturday_mochizuki_risk_isolated_from_sat_risk_ev(self):
        """3) 盲区 2：周五百目鬼 sat_ps_est 落 [49, th-1]（含 6 号意识与神之庇佑 205）扣周六破望月分且不污染 sat_risk_ev。"""
        strat = _base_strategy()
        base = dict(
            chapter_cfg_id=6, exp_round=12, round=9, ps=55, gold=200,
            main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 0, 22: 0, 23: 0},
        )
        # 6 号意识回 +3 体后 sat_ps_est=58，处于 [49, 58]（望月 Lv4=59 体线以下、但 >=49 体）
        cmd_c6 = _make_cmd(6, gains={106: 22}, ps=3, fail_rate=0)
        st_1star = _make_blizzard_state(
            **base,
            char_talents={1012: {101201: 4}, 1013: {10131: 5}},  # 1★ 百目鬼
            active_states={205}, state_rounds={205: 2},  # 神之庇佑 205 不豁免望月断档
        )
        st_no_mo = _make_blizzard_state(
            **dict(base, teammate_char_ids=[1011, 1013, 1046, 1030]),
            char_talents={1013: {10131: 5}},
            active_states={205}, state_rounds={205: 2},
        )
        st_2star = _make_blizzard_state(
            **base,
            char_talents={1012: {101201: 4}, 1013: {10131: 5, 10132: 5}},  # 2★ 百目鬼常规周
            active_states={205}, state_rounds={205: 2},
        )

        sc_1s = next(x for x in ev.score_training_turn(st_1star, [cmd_c6], strat) if x["idx"] == 6)
        sc_nm = next(x for x in ev.score_training_turn(st_no_mo, [cmd_c6], strat) if x["idx"] == 6)
        sc_2s = next(x for x in ev.score_training_turn(st_2star, [cmd_c6], strat) if x["idx"] == 6)

        self.assertEqual(sc_1s["sat_risk_ev"], 0.0, "望月断档罚分严禁混入 sat_risk_ev")
        self.assertIn("周六破望月59体线", sc_1s["reasons"])
        self.assertIn("周六破望月59体线", sc_2s["reasons"])
        self.assertLess(sc_1s["score"], sc_nm["score"], "神之庇佑 205 不得豁免周六望月断档罚分")
        self.assertLess(sc_1s["score"], sc_2s["score"], "1★ 百目鬼(1.0×)扣分应重于 2★ 常规周(0.35×)")

    def test_04_low_ps_rest_passive_rescue_snow_potions_and_lamp_choice(self):
        """4) 盲区 3：rest_passive_rescue 识别雪原 31xxx 药、小药抬不回线不归零、次日有灯三选一按 0.45× 弹性保留且周五不双计。"""
        strat = _base_strategy()
        base = dict(
            chapter_cfg_id=6, exp_round=16, round=12, ps=30, gold=300,
            main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
            char_talents={1012: {101201: 4}},  # Lv4 -> 59体线
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 0, 22: 0, 23: 0},
        )
        cmds = [_make_cmd(1, gains={101: 20}, ps=-15, fail_rate=25)]

        def _rest(st):
            return next(x for x in ev.score_training_turn(st, cmds, strat) if x["idx"] == 0)

        r_none = _rest(_make_blizzard_state(**base, store_items=[]))
        r_one_small = _rest(_make_blizzard_state(**base, store_items=[{"id": 31000, "num": 1, "price": 30}]))
        r_big = _rest(_make_blizzard_state(**base, store_items=[{"id": 31001, "num": 1, "price": 50}]))
        # 次日待弹薪火之灯三选一 6101002（弹性事件）
        r_choice = _rest(_make_blizzard_state(
            **base, store_items=[],
            has_lamp=True, lamp_awake_level=3, lamp_trammel=50, lamp_fired_events=set(),
        ))
        # 周五带百目鬼不得再在休息侧重复加挽救分
        r_fri = _rest(_make_blizzard_state(**dict(base, exp_round=12, round=9), store_items=[]))

        self.assertIn("无药提前蓄力保望月59体线", r_none["reasons"])
        self.assertIn("无药提前蓄力保望月59体线", r_one_small["reasons"], "单瓶 +20 抬不回 59 线不应抹掉挽救分")
        self.assertNotIn("无药提前蓄力保望月59体线", r_big["reasons"], "单瓶 +45 可从 30 抬回 75 >= 59 时应抑制挽救分")
        self.assertIn("无药提前蓄力保望月59体线", r_choice["reasons"], "次日灯三选一为弹性事件，应按 0.45× 保留挽救分")
        self.assertNotIn("无药提前蓄力保望月59体线", r_fri["reasons"], "周五由训练侧统一扣分，休息侧不得双计")

    def test_05_midweek_concave_curve_and_er39_er40_regression(self):
        """5) 盲区 4：周中凹势曲线对 Lv1/Lv4/Lv7 望月保持全局单调凹；复现 ER39(ps=56)/ER40(ps=27) 休息反超。"""
        strat = _base_strategy()
        for lv in (1, 4, 7):
            st_c = _make_blizzard_state(
                chapter_cfg_id=6, exp_round=16, round=12, ps=60,
                main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
                char_talents={1012: {101201: lv}},
            )
            curve = ev.resolve_stamina_potential_curve(st_c, is_weekend=False, strategy=strat)
            self.assertIsNotNone(curve)
            self.assertGreaterEqual(curve["s1"], curve["s2"])
            self.assertGreaterEqual(curve["s2"], curve["s3"])
            self.assertGreaterEqual(curve["s3"], curve["s4"])
            self.assertGreaterEqual(curve["s4"], curve["s5"])
            self.assertGreaterEqual(curve["s5"], 0.0)
            self.assertLessEqual(curve["b1"], curve["b2"])
            self.assertLessEqual(curve["b2"], curve["b3"])
            self.assertLessEqual(curve["b3"], curve["b4"])
            self.assertLessEqual(curve["b4"], curve["cap"])

        # ER39(ps=56, Lv4=59线以下无药) & ER40(ps=27 低体全红) 休息应高于普通弱训
        st_er39 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=16, round=12, ps=56, gold=110,
            main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
            char_talents={1012: {101201: 4}},
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 0, 22: 0, 23: 0},
        )
        cmds_er39 = [
            _make_cmd(1, gains={101: 28, 102: 8}, ps=-20, fail_rate=0),
            _make_cmd(6, gains={106: 18}, ps=4, fail_rate=0),
        ]
        sc39 = {x["idx"]: x for x in ev.score_training_turn(st_er39, cmds_er39, strat)}
        self.assertGreater(sc39[0]["score"], sc39[1]["score"])

        st_er40 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=16, round=12, ps=27, gold=100,
            main_char_id=1004, teammate_char_ids=[1012, 1013, 1046, 1030],
            char_talents={1012: {101201: 4}},
            building_levels_by_mat={21: 2, 22: 2, 23: 2},
            building_materials={21: 0, 22: 0, 23: 0},
        )
        cmds_er40 = [
            _make_cmd(1, gains={101: 30}, ps=-20, fail_rate=40),
            _make_cmd(6, gains={106: 20}, ps=4, fail_rate=12),
        ]
        sc40 = {x["idx"]: x for x in ev.score_training_turn(st_er40, cmds_er40, strat)}
        self.assertGreater(sc40[0]["score"], sc40[1]["score"])
        self.assertGreater(sc40[0]["score"], sc40[6]["score"])

    def test_06_ch5_and_blizzard_non_mochizuki_zero_drift(self):
        """6) 零漂移守卫：ch5 望月被动断档保持原 12~22 区间，雪原非望月/非克拉丽丝曲线拐点保持 55/75/95。"""
        strat = _base_strategy()
        st_ch5 = {
            "chapter_cfg_id": 5, "round": 15, "exp_round": 22, "round_type": 1, "ps": 65, "ps_max": 130,
            "main_char_id": 1004, "teammate_char_ids": [1012, 1013, 1046, 1030],
            "char_talents": {1012: {101201: 4}},
            "active_states": set(),
        }
        p_ch5 = ev.calc_lineup_ps_passive_turn_ev(st_ch5, strat)
        self.assertTrue(12.0 <= p_ch5["turn_loss_ev"] <= 22.0, p_ch5)

        st_bliz_no_mo = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=16, round=12, ps=65,
            main_char_id=1004, teammate_char_ids=[1011, 1013, 1046, 1030],
        )
        curve_no_mo = ev.resolve_stamina_potential_curve(st_bliz_no_mo, is_weekend=False, strategy=strat)
        self.assertIsNotNone(curve_no_mo)
        self.assertEqual((curve_no_mo["b1"], curve_no_mo["b2"], curve_no_mo["b3"]), (55, 75, 95))
        self.assertEqual((curve_no_mo["s1"], curve_no_mo["s2"]), (1.80, 1.58))


class TestWeek5StoreFlowAndArashiyamaMultiStock(unittest.TestCase):
    """回归 2026-12-29 第五周雪原商店流实机排查（岚山多库存补货槽、R33 周五休息保重打工、R34/R35 周末双重打工）。"""

    def test_arashiyama_multi_stock_markov_and_slot_opp_monotonicity(self):
        from ev import shop_advice as sa
        from ev import shop_core as sc
        from ev import weekday_shop as ws

        # 1) 精确马尔可夫分布验证：cnt=1 退化为独立连乘，cnt=2 精确抬升全部阶次
        p1 = sc.calc_arashiyama_item_restock_step_probs(1, 0, 2, first_guaranteed=False, base_prob=0.75)
        self.assertAlmostEqual(p1[0], 0.75, places=6)
        self.assertAlmostEqual(p1[1], 0.5625, places=6)
        p2 = sc.calc_arashiyama_item_restock_step_probs(2, 0, 2, first_guaranteed=False, base_prob=0.75)
        self.assertAlmostEqual(p2[0], 0.9375, places=6)
        self.assertAlmostEqual(p2[1], 0.84375, places=6)
        self.assertAlmostEqual(sum(p2), 1.78125, places=6)

        # 2) R30 7 件付费属性货架（num=2,2,2,1）：多库存槽位机会成本恢复真实量级 + 单调性 + 穷局归零
        shelf_r30 = [
            {"id": 31023, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31011, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31040, "num": 2, "price": 70, "orig_price": 100},
            {"id": 31077, "num": 1, "price": 70, "orig_price": 100},
            {"id": 31070, "num": 1, "price": 20, "orig_price": 50},
            {"id": 31049, "num": 1, "price": 40, "orig_price": 70},
        ]
        st_r30 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=30,
            round=20,
            round_type=1,
            ps=35,
            ps_max=130,
            gold=784,
            main_char_id=1013,
            teammate_char_ids=[1045, 1011, 1019, 1041],
            char_talents={1041: {104101: 5}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
            item_restock_tbl={},
            building_levels={1: 6, 2: 6, 3: 7, 4: 6},
            building_levels_by_mat={21: 6, 22: 7, 23: 6},
            store_ppa={0: 28, 1: 28, 2: 48, 3: 43, 4: 43, 5: 43},
            store_items=shelf_r30,
            props={k: 900 for k in range(101, 107)},
            prop_max={k: 2600 for k in range(101, 107)},
        )
        store_strat = ev.load_strategy("store_flow")
        train_strat = ev.load_strategy("training_flow")
        for strat, min_opp in ((store_strat, 6.0), (train_strat, 8.0)):
            opp = sa.calc_arashiyama_slot_opp_cost(
                st_r30, shelf_r30, [{"id": 31070, "qty": 1, "price": 20}], strategy=strat
            )
            self.assertGreaterEqual(opp, min_opp, f"{strat.get('name')} 7件多库存岚山槽位成本不应再被低估: {opp}")
            prof = sc.get_arashiyama_restock_profile(st_r30)
            dppa = ev.calc_blizzard_cycle_expected_dppa(st_r30)
            b_cyc = sa._estimate_arashi_cycle_budget(st_r30, shelf_r30, 20)
            kg_fn = lambda g, _s=strat: ev.calc_keep_gold_ev(g, st_r30, strategy=_s)
            picked, bud_rem = sa._build_arashi_shelf_restock_plan(
                st_r30, shelf_r30, b_cyc, 6,
                prof=prof, strategy=strat, dppa_map=dppa, exclude_ids={31070}, keep_gold_fn=kg_fn,
            )
            self.assertGreaterEqual(sum(int(x["count"]) for x in picked), 6)
            vals = [sa._eval_arashi_plan_value(picked, bud_rem, r, st_r30, prof=prof, keep_gold_fn=kg_fn) for r in range(7)]
            for idx_r in range(6):
                self.assertLessEqual(vals[idx_r], vals[idx_r + 1] + 1e-6, f"V(rem) 必须单调不减: {vals}")
            # 穷局边界：60 金填不满 6 槽，严禁误杀救场道具
            st_poor = dict(st_r30, gold=60)
            opp_poor = sa.calc_arashiyama_slot_opp_cost(
                st_poor, shelf_r30, [{"id": 31070, "qty": 1, "price": 20}], strategy=strat
            )
            self.assertEqual(opp_poor, 0.0)

        # 3) R32 买神之庇佑前自动激活方案 B（先清岚山 6 槽再买 31049）
        st_r32 = dict(st_r30, exp_round=32, round=22, ps=34)
        cmds_r32 = [
            _make_cmd(3, gains={103: 68, 101: 22}, ps=-25, fail_rate=28, mate_ids=[1041, 1045], mate_count=2, rainbow_count=1),
            _make_cmd(6, gains={106: 22}, ps=4, fail_rate=0),
        ]
        sc_r32 = [c for c in ev.score_training_turn(st_r32, cmds_r32, strategy=store_strat) if c.get("idx", 0) > 0]
        zf_r32 = ws.eval_weekday_zero_fail_advice(st_r32, shelf_r30, sc_r32, strategy=store_strat)
        self.assertIsNotNone(zf_r32)
        self.assertTrue(bool(zf_r32.get("arashi_early_clear")), f"R32 应自动激活方案B先清岚山槽: {zf_r32}")
        self.assertTrue(len(zf_r32.get("arashi_drain_ids") or []) >= 2)

    def test_w5_friday_stamina_scale_and_doumeki_heavy_work_floor(self):
        store_strat = ev.load_strategy("store_flow")
        train_strat = ev.load_strategy("training_flow")

        base_r33 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=33,
            round=23,
            round_type=1,
            ps=7,
            ps_max=130,
            gold=252,
            temperature=-14,
            main_char_id=1013,
            teammate_char_ids=[1045, 1011, 1019, 1041],
            char_talents={1041: {104101: 5}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
            active_states={205},
            state_rounds={205: 2},
            building_levels={1: 6, 2: 7, 3: 7, 4: 6},
            building_levels_by_mat={21: 6, 22: 7, 23: 7},
            store_ppa={0: 28, 1: 28, 2: 48, 3: 43, 4: 43, 5: 43},
            store_items=[{"id": 31050, "num": 1, "price": 70}],
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "total_gold": 100, "work_level": 1, "work_cnt": 1, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 50, "total_gold": 230, "work_level": 3, "work_cnt": 5, "ps_cost": -25},
            },
        )

        # 1) 周五跨周末势能斜率严格对齐周末 scale（消除 store_flow 0.48 -> 0.68 断崖；training_flow 零漂移）
        c_fri_st = ev.resolve_stamina_potential_curve(base_r33, is_weekend=False, strategy=store_strat)
        c_wk_st = ev.resolve_stamina_potential_curve(base_r33, is_weekend=True, strategy=store_strat)
        self.assertAlmostEqual(c_fri_st["s2"], c_wk_st["s2"], places=2)
        c_fri_tr = ev.resolve_stamina_potential_curve(base_r33, is_weekend=False, strategy=train_strat)
        c_wk_tr = ev.resolve_stamina_potential_curve(base_r33, is_weekend=True, strategy=train_strat)
        self.assertAlmostEqual(c_fri_tr["s2"], c_wk_tr["s2"], places=2)

        # 2) R33 周五 ps=7 + 营舍+20 + s205=2 无药：扣体训(sat_ps=20<40)与意识(sat_ps=37<40)均锁死周六重打工，休息稳压 1号与 6号
        cmds_r33 = [
            _make_cmd(1, gains={101: 60, 105: 24}, ps=-23, fail_rate=0, mates=[1045], rainbow=1),
            _make_cmd(6, gains={106: 30, 104: 11}, ps=10, fail_rate=0, mates=[1011], rainbow=1),
        ]
        res_r33 = ev.score_training_turn(base_r33, cmds_r33, strategy=store_strat)
        by_idx = {x["idx"]: x for x in res_r33}
        self.assertEqual(res_r33[0]["idx"], 0, f"R33 无药残血应优先休息保周末重打工: {[(x['idx'], x['score']) for x in res_r33]}")
        self.assertIn("周六锁重打工", by_idx[1]["reasons"])
        self.assertIn("周六锁重打工", by_idx[6]["reasons"])

        # 3) 若商店有买得起的 20 金稳药(+40体)，惩罚严格封顶为买药成本，大彩圈 1号不再被误压
        st_r33_pot = dict(base_r33, store_items=[{"id": 31001, "num": 2, "price": 20}])
        res_pot = ev.score_training_turn(st_r33_pot, cmds_r33, strategy=store_strat)
        by_idx_pot = {x["idx"]: x for x in res_pot}
        self.assertGreater(by_idx_pot[1]["score"], by_idx_pot[0]["score"])

        # 4) 中段体(ps=65 -> 1号sat_ps=62∈[40,95)命中保双打工体，6号sat_ps=95达标零扣分)；健康高体(ps=100 -> 1号sat_ps=97>=95)零误伤
        st_r33_mid = dict(base_r33, ps=65)
        res_mid = ev.score_training_turn(st_r33_mid, cmds_r33, strategy=store_strat)
        by_idx_mid = {x["idx"]: x for x in res_mid}
        self.assertIn("保周末双打工体", by_idx_mid[1]["reasons"])
        self.assertNotIn("打工", by_idx_mid[6]["reasons"])

        st_r33_hi = dict(base_r33, ps=100)
        res_hi = ev.score_training_turn(st_r33_hi, cmds_r33, strategy=store_strat)
        by_idx_hi = {x["idx"]: x for x in res_hi}
        self.assertNotIn("打工", by_idx_hi[1]["reasons"])
        self.assertNotIn("打工", by_idx_hi[6]["reasons"])

    def test_w5_weekend_store_flow_double_heavy_work_not_deleted(self):
        store_strat = ev.load_strategy("store_flow")
        train_strat = ev.load_strategy("training_flow")

        wk_base = dict(
            chapter_cfg_id=6,
            round=24,
            round_type=2,
            ps_max=130,
            temperature=-11,
            main_char_id=1013,
            teammate_char_ids=[1045, 1011, 1019, 1041],
            char_talents={1041: {104101: 5}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
            building_levels={1: 7, 2: 8, 3: 7, 4: 6},
            building_levels_by_mat={21: 6, 22: 7, 23: 8},
            store_ppa={0: 28, 1: 28, 2: 48, 3: 43, 4: 43, 5: 43},
            store_items=[{"id": 31050, "num": 1, "price": 70}],
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "total_gold": 100, "work_level": 1, "work_cnt": 1, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 50, "total_gold": 230, "work_level": 3, "work_cnt": 6, "ps_cost": -25},
            },
            weekend_teammates={102: 0, 103: 0, 104: 0, 105: 0, 17: 0},
        )

        # 1) R35 周日 ps=82, g=632：商店流 Lv.3 重打工(82-25=57>=45)必须保留且压过轻打工
        st_r35 = _make_blizzard_state(exp_round=35, weekend_day=2, ps=82, gold=632, **wk_base)
        wk_r35_st = ev.evaluate_weekend_and_shop(st_r35, strategy=store_strat)
        amap_35 = wk_r35_st.get("act_ev_map") or {}
        self.assertIn((10, 105), amap_35, f"R35 商店流重打工不得被 safe_ps_floor-20=58 误删: {list(amap_35.keys())}")
        self.assertGreater(amap_35[(10, 105)]["total_ev"], amap_35[(10, 104)]["total_ev"])

        # 训练流维持原高门槛（safe_ps_floor+8）零漂移
        wk_r35_tr = ev.evaluate_weekend_and_shop(st_r35, strategy=train_strat)
        self.assertNotIn((10, 105), wk_r35_tr.get("act_ev_map") or {})

        # 2) R34 周六 ps=107, g=402：商店流 B5「周六重打工 -> 周日重打工」完整入池并成为最优
        st_r34 = _make_blizzard_state(exp_round=34, weekend_day=1, ps=107, gold=402, **wk_base)
        wk_r34_st = ev.evaluate_weekend_and_shop(st_r34, strategy=store_strat)
        amap_34 = wk_r34_st.get("act_ev_map") or {}
        self.assertIn((10, 105), amap_34)
        self.assertIn("②周日 🔨重打工", str(amap_34[(10, 105)].get("compact") or ""))
        self.assertIn(wk_r34_st.get("best_act"), ((8, 20), (10, 105)))


class TestSnowfieldTrainingShopEvThreeKnives(unittest.TestCase):
    """2026-12-29 雪原大师 ch6 训练流商店 EV 三刀校准（R35 防清仓 + 教科书乘区 + 餐车吐金折抵）。"""

    def test_r35_snow_lantern_eve_blocks_pp_drinks_and_preserves_r36_ammo(self):
        """复现 12_29___02_44_06_r2 R35 PRE：sppa=48+12=60%、462金不再连买 2×特调专属饮料++砸穿现金，稳留 R36 雪灯祭弹药。"""
        strat = _base_strategy()
        st_r35 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            ps=96,
            ps_max=130,
            gold=462,
            temperature=-10,
            main_char_id=1013,
            teammate_char_ids=[1046, 1012, 1007, 1030],
            props={101: 1420, 102: 1480, 103: 1360, 104: 1120, 105: 1350, 106: 1310},
            prop_max={k: 2400 for k in range(101, 107)},
            building_levels_by_mat={21: 6, 22: 6, 23: 9},
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            store_ppa={1: 33, 2: 48, 3: 48, 4: 48, 5: 48, 0: 33},
            store_extra_effect_pct=12,
            normal_store_buy_cnt=11,
            note_egg_seen=False,
            store_items=[
                {"id": 31007, "num": 2, "price": 70},
                {"id": 31025, "num": 2, "price": 130},  # 弹跳秘籍++ (0.738/g)
                {"id": 31012, "num": 2, "price": 100},
                {"id": 31001, "num": 1, "price": 50},   # 精力饮料+ (+50体)
                {"id": 31078, "num": 2, "price": 130},  # 特调专属饮料++ (0.738/g)
            ],
            weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
        )
        adv = ev.evaluate_weekend_and_shop(st_r35, strat)
        hl = adv.get("headline", "")
        self.assertNotIn("特调专属饮料++×2", hl, f"R35 不应买空 2×特调专属饮料++ 砸穿现金: {hl}")
        self.assertNotIn("特调专属饮料++", hl, f"R35 应拦住 0.738/金 ++ 货留给 R36 雪灯祭: {hl}")
        self.assertNotIn("弹跳秘籍++", hl, f"R35 应拦住 0.738/金 ++ 货留给 R36 雪灯祭: {hl}")

        # 确认进 R36 保留充裕启动金（扣除 90 金笔记底仓后仍买得起 60g 短板体能秘籍 + 130g 专属饮料++）
        best_cost = sum(int(b.get("price", 0) or 0) * int(b.get("count", 1) or 1) for b in (adv.get("recommended_shop_buys") or []))
        self.assertGreaterEqual(462 - best_cost, 300)

        # <1200 短板双倍维（~1.10+/金）在 R35 仍精准放行
        st_r35_short = dict(
            st_r35,
            props={101: 1420, 102: 900, 103: 1360, 104: 1350, 105: 1350, 106: 1310},
        )
        adv_short = ev.evaluate_weekend_and_shop(st_r35_short, strat)
        self.assertIn("弹跳秘籍++", adv_short.get("headline", ""))

    def test_blizzard_training_facility_book_calibration_and_late_game_guard(self):
        """雪原 ch6 训练流 W1~W2 高金期 150g 教科书+ 净 EV 为正并推荐；W4 温泉后、Lv4/满级及 ch5/商店流均守边界。"""
        tr_strat = _base_strategy()
        st_strat = dict(tr_strat, archetype="store")

        # 1) W2 R12 高金溢仓期（624金, 球场Lv5, 营舍Lv3, 餐车Lv3, 3★灯, 百目鬼, Lv1 投射设施）-> 150g 教科书+ 正向推荐
        st_r12 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=12,
            round=9,
            round_type=1,
            ps=102,
            gold=624,
            temperature=-3,
            main_char_id=1013,
            teammate_char_ids=[1046, 1012, 1007, 1030],
            props={k: 650 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            focus_levels={1: 1, 2: 2, 3: 2, 4: 1, 5: 1, 6: 1},
            train_counts={1: 1, 2: 2, 3: 1, 4: 1, 5: 1, 6: 1},
            building_levels_by_mat={21: 3, 22: 3, 23: 5},
            has_lamp=True,
            lamp_awake_level=3,
            store_ppa={2: 10, 3: 10},
        )
        adv_r12 = ev.eval_shop_facility_buy_advice(31081, 150, st_r12, strategy=tr_strat)
        self.assertTrue(adv_r12["recommend"], f"W2 高金期 150g 教科书+ 应放行: {adv_r12}")
        self.assertGreater(adv_r12["ev"], 45.0)
        self.assertGreaterEqual(adv_r12["net_ev"], 3.0)

        # 2) W4 温泉后 R26（余 14 训, 422金, 101 已 >1200）-> 依然稳拦
        st_r26 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=26,
            round=19,
            round_type=1,
            ps=80,
            gold=422,
            temperature=-5,
            props={101: 1320, 102: 1180, 103: 1100, 104: 1050, 105: 1050, 106: 1050},
            prop_max={k: 2200 for k in range(101, 107)},
            focus_levels={1: 1, 2: 4, 3: 2, 4: 2, 5: 2, 6: 2},
            building_levels_by_mat={21: 6, 22: 5, 23: 8},
            has_lamp=True,
            lamp_awake_level=3,
            store_ppa={2: 38, 3: 38},
        )
        adv_r26 = ev.eval_shop_facility_buy_advice(31081, 150, st_r26, strategy=tr_strat)
        self.assertFalse(adv_r26["recommend"], f"温泉后 R26 不应买教科书+: {adv_r26}")

        # 3) 设施已 Lv4 / Lv5 时不买教科书+
        st_lv4 = dict(st_r12, focus_levels={1: 4, 2: 2, 3: 1, 4: 1, 5: 1, 6: 1})
        self.assertFalse(ev.eval_shop_facility_buy_advice(31081, 150, st_lv4, strategy=tr_strat)["recommend"])
        st_lv5 = dict(st_r12, focus_levels={1: 5, 2: 2, 3: 1, 4: 1, 5: 1, 6: 1})
        self.assertFalse(ev.eval_shop_facility_buy_advice(31081, 150, st_lv5, strategy=tr_strat)["recommend"])

        # 4) 商店流与老剧本 ch5 单级收益不受雪原训练流乘区污染（零漂移）
        w_base_fac = (tr_strat.get("weights") or {})
        orig_mult = float(w_base_fac.get("facility_harvest_bonus_mult", 1.75))
        orig_st_cost = float(w_base_fac.get("facility_stamina_opp_cost", 1.05))
        d_tr_bliz = ev.calc_facility_level_step_net_ev(1, 1, st_r12, tr_strat)
        d_st_bliz = ev.calc_facility_level_step_net_ev(1, 1, st_r12, st_strat)
        d_legacy_bliz = ev.calc_facility_level_step_net_ev(
            1, 1, st_r12, tr_strat,
            p5_cfg={"facility_harvest_bonus_mult": orig_mult, "facility_stamina_opp_cost": orig_st_cost},
        )
        self.assertGreater(d_tr_bliz, d_st_bliz * 1.25)
        self.assertAlmostEqual(d_st_bliz, d_legacy_bliz, places=6)
        st_ch5 = dict(st_r12, chapter_cfg_id=5, season_id=1)
        d_tr_ch5 = ev.calc_facility_level_step_net_ev(1, 1, st_ch5, tr_strat)
        d_legacy_ch5 = ev.calc_facility_level_step_net_ev(
            1, 1, st_ch5, tr_strat,
            p5_cfg={"facility_harvest_bonus_mult": orig_mult, "facility_stamina_opp_cost": orig_st_cost},
        )
        self.assertAlmostEqual(d_tr_ch5, d_legacy_ch5, places=6)

    def test_ch6_training_keep_gold_cross_week_monotone_concave_and_diner_deduct(self):
        """雪原 ch6 训练流在全 sppa × 餐车等级 × 3★灯 × 0..900金网格严格单调、离散凹、跨周零倒挂且预计算比特一致。"""
        strat = _base_strategy()
        for sp2 in (0, 20, 48, 60):
            for diner_lv in (0, 3, 5, 7):
                for lamp3 in (False, True):
                    week_curves = {}
                    for wk, er, witch in ((1, 7, False), (2, 14, False), (3, 21, False), (4, 28, False), (5, 35, False), (6, 42, True)):
                        st = _make_blizzard_state(
                            chapter_cfg_id=6,
                            exp_round=er,
                            round=max(1, er - 8),
                            round_type=2,
                            weekend_day=2,
                            temperature=-12,
                            witch_burst=witch,
                            active_states=({9903300} if witch else set()),
                            note_egg_seen=True,
                            store_ppa={2: sp2},
                            building_levels_by_mat={21: 4, 22: diner_lv, 23: 5},
                            has_lamp=lamp3,
                            lamp_awake_level=3 if lamp3 else 0,
                        )
                        pre = ev._build_keep_gold_precomp(st, strategy=strat)
                        vals = [ev.calc_keep_gold_ev(g, st, strategy=strat, _precomp=pre) for g in range(0, 901)]
                        week_curves[wk] = vals
                        # 预计算比特一致
                        for g_chk in (0, 90, 180, 320, 500, 750, 900):
                            self.assertEqual(vals[g_chk], ev.calc_keep_gold_ev(g_chk, st, strategy=strat))
                        # 单调递增 + 离散严凹
                        for g in range(0, 900):
                            self.assertGreaterEqual(vals[g + 1] + 1e-9, vals[g], f"non-monotone wk={wk} sp2={sp2} d={diner_lv} g={g}")
                        for g in range(0, 899):
                            d2 = (vals[g + 2] - vals[g + 1]) - (vals[g + 1] - vals[g])
                            self.assertLessEqual(d2, 1e-6, f"non-concave wk={wk} sp2={sp2} d={diner_lv} g={g} d2={d2}")
                    # 跨周单调不变量：W1 == W2 <= W3 <= W4 <= W5 >= W6（全网格每一点成立）
                    for g in range(0, 901, 10):
                        self.assertAlmostEqual(week_curves[1][g], week_curves[2][g], places=6)
                        self.assertLessEqual(week_curves[2][g], week_curves[3][g] + 1e-6, f"W2>W3 sp2={sp2} d={diner_lv} l3={lamp3} g={g}")
                        self.assertLessEqual(week_curves[3][g], week_curves[4][g] + 1e-6, f"W3>W4 sp2={sp2} d={diner_lv} l3={lamp3} g={g}")
                        self.assertLessEqual(week_curves[4][g], week_curves[5][g] + 1e-6, f"W4>W5 sp2={sp2} d={diner_lv} l3={lamp3} g={g}")
                        self.assertGreaterEqual(week_curves[5][g] + 1e-6, week_curves[6][g], f"W5<W6 sp2={sp2} d={diner_lv} l3={lamp3} g={g}")

        # 餐车未来吐金折抵验证：W2 3★灯 餐车 Lv3（待吐 Lv4~6+馈赠）在 400 金处的留金值严格低于餐车 Lv7（已吐完）
        st_d3 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=14, round=10, round_type=2, weekend_day=2,
            temperature=-10, note_egg_seen=True, store_ppa={2: 10},
            building_levels_by_mat={21: 3, 22: 3, 23: 5}, has_lamp=True, lamp_awake_level=3,
        )
        st_d7 = dict(st_d3, building_levels_by_mat={21: 3, 22: 7, 23: 5})
        self.assertLess(
            ev.calc_keep_gold_ev(400, st_d3, strategy=strat) + 10.0,
            ev.calc_keep_gold_ev(400, st_d7, strategy=strat),
        )

    def test_issue52_55_friday_camp_lv3_story_stamina_overflow_discount(self):
        """
        Issue #52/#55 回归：雪原周五训前剧情回体须计入营舍 Lv.3 周五夜 +20 精力导致的期望撞顶溢出，
        并确保老剧本 ch5 / 非周五 / 营舍 < Lv.3 严格零漂移，以及与商店免费血库保持物理单调。
        """
        import hud_badges

        strat = _base_strategy()
        # 1) #52 实机复现：W3 周五 (ER=19) ps=111/130，营舍 Lv.4 vs Lv.2
        st_52_lv4 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=19, round=16, round_type=1,
            ps=111, ps_max=130, gold=408,
            building_levels_by_mat={21: 4, 22: 5, 23: 6},
            has_lamp=True, lamp_trammel=100, lamp_fired_events={"6101002", "6101004", "6101006"},
        )
        st_52_lv2 = dict(st_52_lv4, building_levels_by_mat={21: 2, 22: 5, 23: 6})
        adv_lv4 = ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_52_lv4, strat, {})
        adv_lv2 = ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_52_lv2, strat, {})
        by_lv4 = {o["b_idx"]: o for o in adv_lv4["scored_options"]}
        by_lv2 = {o["b_idx"]: o for o in adv_lv2["scored_options"]}
        # 营舍 Lv.4 须显著压低高体回体 EV（26.6 -> ~20.9）并在角标中标注 (含营舍+20)
        self.assertLess(by_lv4["2"]["ev"], by_lv2["2"]["ev"] - 4.0)
        self.assertIn("(含营舍+20)", by_lv4["2"]["effects"])
        self.assertEqual(
            hud_badges._format_story_badge_effect(by_lv4["2"]["effects"]),
            "精力+70(实回+19)(含营舍+20)",
        )
        self.assertNotIn("(含营舍+20)", by_lv2["2"]["effects"])

        # 2) #55 实机复现：W2 周五 (ER=12) ps=85/130，营舍 Lv.3；经折算后仍远高于金币+50 (19.0)
        st_55_lv3 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=12, round=9, round_type=1,
            ps=85, ps_max=130, gold=294,
            building_levels_by_mat={21: 3, 22: 3, 23: 6},
            has_lamp=True, lamp_trammel=70, lamp_fired_events={"6101002", "6101004"},
        )
        adv_55 = ev.evaluate_story_event("6101004", "薪火之灯-70熟练度", st_55_lv3, strat, {})
        by_55 = {o["b_idx"]: o for o in adv_55["scored_options"]}
        self.assertGreater(by_55["2"]["ev"], by_55["3"]["ev"] + 10.0)

        # 3) 零漂移与单调性护栏：非周五(ER=18)不受影响；全 ps 区间内营舍 Lv.3 回体 EV <= 无营舍，且叠加免费血库单调非增
        st_thu_lv4 = dict(st_52_lv4, exp_round=18)
        st_thu_lv2 = dict(st_52_lv2, exp_round=18)
        self.assertAlmostEqual(
            {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_thu_lv4, strat, {})["scored_options"]}["2"],
            {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_thu_lv2, strat, {})["scored_options"]}["2"],
            places=6,
        )
        shira_free = {"id": 30049, "price": 0, "num": 1, "frozen": False}
        for ps_probe in (40, 70, 95, 111, 125, 130):
            s0 = dict(st_52_lv2, ps=ps_probe)
            s1 = dict(st_52_lv4, ps=ps_probe)
            s2 = dict(st_52_lv4, ps=ps_probe, store_items=[shira_free])
            e0 = {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", s0, strat, {})["scored_options"]}["2"]
            e1 = {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", s1, strat, {})["scored_options"]}["2"]
            e2 = {o["b_idx"]: o["ev"] for o in ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", s2, strat, {})["scored_options"]}["2"]
            self.assertLessEqual(e1, e0 + 1e-6)
            self.assertLessEqual(e2, e1 + 1e-6)
            self.assertGreaterEqual(e2, 0.0)

    def test_blizzard_new_gacha_aurora_sacrifice_and_cold_temper(self):
        """回归：雪原新扭蛋「极光献祭(#30901)」与「以寒淬骨(#30307)」视觉解析、PPA 紫泡泡与负代价 EV 建模。"""
        import gacha_visual_parser as gvp
        from ev.gacha import calc_gashapon_dynamic_ev
        from ev.primitives import resolve_gasha_extra_ps_cap

        # 1) 视觉 OCR 精确命中且不误落入 #1127 / #13
        m_aurora = gvp.match_gacha_card_from_text(
            [
                "极光献祭",
                "主力两项推荐属性各+78，立刻扣除40精力且4回合训练精力消耗+10%。队友属性巨幅提升",
                "120",
            ],
            tier_color="rainbow",
        )
        self.assertTrue(m_aurora["matched"])
        self.assertEqual(m_aurora["base_cfg_id"], 30901)
        self.assertEqual(m_aurora["visual_override"]["ps_gain"], -40)
        self.assertEqual(m_aurora["visual_override"]["gain"], 156)
        self.assertEqual(m_aurora["visual_override"]["train_ps_cost_pct"], 10)
        self.assertEqual(m_aurora["visual_override"]["train_ps_cost_turns"], 4)

        m_cold = gvp.match_gacha_card_from_text(
            [
                "以寒淬骨",
                "主力体能、意识各+60 (+15)，本局精力上限-15。队友属性中幅提升",
                "80",
            ],
            tier_color="purple",
        )
        self.assertTrue(m_cold["matched"])
        self.assertEqual(m_cold["base_cfg_id"], 30307)
        self.assertEqual(m_cold["visual_override"]["stats"], (104, 106))
        self.assertEqual(m_cold["visual_override"]["gain"], 120)
        self.assertEqual(m_cold["visual_override"]["ps_cap_delta"], -15)
        self.assertEqual(resolve_gasha_extra_ps_cap(30307, 0), -15)

        # 2) EV 物理单调性：W1 低体 52 买极光献祭痛感显著大于 W5 高体 105；W1 砍上限 -15 痛感显著大于 W5
        st_w1 = {
            "chapter_cfg_id": 6,
            "round": 5,
            "exp_round": 7,
            "round_type": 2,
            "ps": 52,
            "ps_max": 130,
            "gold": 284,
            "main_char_id": 1001,
            "props": {101: 400, 102: 400, 103: 400, 104: 400, 105: 400, 106: 400},
            "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
            "gasha_ppa": {1: 0, 2: 25, 3: 0, 4: 0},
        }
        st_w5 = dict(st_w1, round=24, exp_round=35, ps=105)

        ev_au_w1, tag_au_w1, ps_au_w1 = calc_gashapon_dynamic_ev(
            30901, 120, 0, st_w1, {}, visual_override=m_aurora["visual_override"]
        )
        ev_au_w5, _, ps_au_w5 = calc_gashapon_dynamic_ev(
            30901, 120, 0, st_w5, {}, visual_override=m_aurora["visual_override"]
        )
        self.assertEqual(ps_au_w1, -40)
        self.assertEqual(ps_au_w5, -40)
        self.assertIn("极光献祭", tag_au_w1)
        self.assertGreater(ev_au_w5, ev_au_w1 + 80.0)

        ev_co_w1, tag_co_w1, _ = calc_gashapon_dynamic_ev(30307, 80, 0, st_w1, {})
        ev_co_w5, _, _ = calc_gashapon_dynamic_ev(30307, 80, 0, st_w5, {})
        self.assertIn("(+15)", tag_co_w1)
        self.assertIn("上限-15", tag_co_w1)
        self.assertGreater(ev_co_w5, ev_co_w1 + 25.0)

    def test_gacha_r40_r48_chain_budget_and_303xx_tier_and_w3_waka_hold(self):
        """回归（2026-12-29 13374分雪原扭蛋实机日志）：303xx +12 双段解码与超增强免降上限、R40/R48 连抽留金保护、W3 营舍未满 Lv6 和歌留刷。"""
        import coach_catalogs as cc
        from ev.gacha import calc_gashapon_dynamic_ev
        from ev.keep_gold import calc_keep_gold_ev
        from ev.primitives import resolve_gasha_extra_ps_cap

        # 1) 303xx 段 5 (+12 / +24) 解码与 30307 超增强 (30331) 免降精力上限
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30307), (30307, 0))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30319), (30307, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30331), (30307, 2))
        self.assertEqual(resolve_gasha_extra_ps_cap(30307, 0), -15)
        self.assertEqual(resolve_gasha_extra_ps_cap(30307, 2), 0)

        st_cold = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=30, round=20, round_type=1, gold=450, ps=105,
            props={k: 900 for k in range(101, 107)},
            prop_max={k: 2000 for k in range(101, 107)},
            gasha_ppa={1: 60, 2: 60, 3: 50, 4: 50},
        )
        ev_c0, tag_c0, _ = calc_gashapon_dynamic_ev(30307, 70, 0, st_cold, {})
        ev_c2, tag_c2, _ = calc_gashapon_dynamic_ev(30331, 70, 0, st_cold, {})
        self.assertIn("上限-15", tag_c0)
        self.assertIn("免降上限", tag_c2)
        self.assertGreater(ev_c2, ev_c0 + 40.0)

        # 30303 冰湖冬钓++：随机1项推荐属性 +36~128（期望82），吃金蛋 PPA，火焰泡按区间下限36显示 (+43@121%)，绝不误标双推
        st_ice = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=42, round=29, round_type=2, gold=998, ps=86,
            main_char_id=1021,
            props={101: 1470, 102: 1995, 103: 1531, 104: 2211, 105: 1489, 106: 1737},
            prop_max={k: 2900 for k in range(101, 107)},
            gasha_ppa={1: 121, 2: 121, 3: 121, 4: 121},
        )
        ev_ice, tag_ice, _ = calc_gashapon_dynamic_ev(30303, 50, 0, st_ice, {})
        ev_rec2, tag_rec2, _ = calc_gashapon_dynamic_ev(30147, 50, 0, st_ice, {})
        self.assertIn("随机1推+36~128", tag_ice)
        self.assertIn("(+43)", tag_ice)
        self.assertNotIn("双推", tag_ice)
        self.assertIn("双推各+36(+43)", tag_rec2)
        # 冰湖冬钓++ 底数期望 82 > 老金双推 36×2=72，同状态下 EV 应高于老双推
        self.assertGreater(ev_ice, ev_rec2 + 5.0)
        # 30302 未收录紫版配合 OCR visual_override 可实时按区间动态估值且不冒充双推
        ev_ice_p, tag_ice_p, _ = calc_gashapon_dynamic_ev(
            30302,
            80,
            0,
            st_ice,
            {},
            visual_override={
                "base_cfg_id": 30303,
                "stat": 0,
                "gain": 56,
                "gain_min": 24,
                "gain_max": 88,
                "rec_one_stat": True,
                "orig_price": 80,
                "short": "🟣随机1推+24~88",
            },
        )
        self.assertIn("随机1推+24~88", tag_ice_p)
        self.assertIn("(+29)", tag_ice_p)
        self.assertGreater(ev_ice, ev_ice_p + 15.0)

        # 未收录 30322（增强彩蛋）严守不乘 PPA，且先验高于旧普通未知基桶
        st_u0 = dict(st_cold, gasha_ppa={1: 0, 2: 0, 3: 0, 4: 0})
        st_u95 = dict(st_cold, gasha_ppa={1: 95, 2: 95, 3: 85, 4: 85})
        ev_u0, tag_u0, _ = calc_gashapon_dynamic_ev(30322, 120, 0, st_u0, {})
        ev_u95, _, _ = calc_gashapon_dynamic_ev(30322, 120, 0, st_u95, {})
        self.assertEqual(ev_u0, ev_u95)
        self.assertIn("✨增强·", tag_u0)
        self.assertIn("未收录#30322", tag_u0)
        ev_30060, _, _ = calc_gashapon_dynamic_ev(30060, 120, 0, st_u0, {})
        self.assertGreater(ev_u0, ev_30060 + 25.0)

        # 2) ch6 W6 野上平日 (R40) 扭蛋流留金 0..1200 整数网格严格单调 + 严格凹
        gacha_strat = ev.load_strategy("gacha_flow")
        st_r40 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=40, round=26, round_type=1, weekday_outing=True,
            weekend_day=2, gold=659, ps=47, witch_burst=True,
            store_open=True, store_feature_open=True,
            main_char_id=1033, teammate_char_ids=[1036, 1029, 1037, 1021],
            char_talents={
                1033: {103301: 7, 10332: 1},
                1036: {103601: 7, 10361: 1, 10362: 1},
                1029: {102901: 7, 10291: 1, 10292: 1},
                1037: {103701: 7, 10371: 1, 10372: 1},
                1021: {102101: 7, 10212: 1},
            },
            building_levels_by_mat={21: 9, 22: 7, 23: 7},
            gasha_ppa={1: 111, 2: 111, 3: 111, 4: 111},
            store_ppa={0: 58, 1: 58, 2: 78, 3: 73, 4: 73, 5: 73},
            props={101: 2200, 102: 1600, 103: 1400, 104: 1500, 105: 2500, 106: 1500},
            prop_max={101: 3200, 102: 2400, 103: 2200, 104: 2200, 105: 3300, 106: 2200},
            gashapon_list=[
                {"idx": 1, "cfg_id": 30005, "price": 55, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30012, "price": 75, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30051, "price": 115, "bought": 0, "mates": 0},
            ],
            store_items=[
                {"id": 31026, "price": 130, "num": 1, "name": "弹跳秘籍++"},
                {"id": 31032, "price": 100, "num": 2, "name": "运控秘籍+"},
            ],
        )
        vals = [calc_keep_gold_ev(g, st_r40, strategy=gacha_strat) for g in range(0, 1201, 20)]
        for i in range(1, len(vals)):
            self.assertGreaterEqual(vals[i], vals[i - 1])
        for i in range(1, len(vals) - 1):
            self.assertLessEqual(vals[i + 1] - 2 * vals[i] + vals[i - 1], 1e-6)
        wk_r40 = ev.evaluate_weekend_and_shop(st_r40, gacha_strat)
        self.assertIn("抽扭蛋", wk_r40["headline"])
        self.assertEqual(wk_r40["recommended_shop_buys"], [])
        self.assertGreater(wk_r40["best_ev"], 650.0)

        # 2B) ch6 W6 周日 (R42)：商店属性书不得抢占羽濑川连抽预算，必须触发连抽优先竞价胜出
        st_r42 = dict(
            st_r40,
            exp_round=42, round=27, round_type=2, weekday_outing=False, weekend_day=2,
            gold=388, ps=130, witch_burst=True,
            gashapon_list=[
                {"idx": 1, "cfg_id": 30071, "price": 50, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30083, "price": 70, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30067, "price": 115, "bought": 0, "mates": 0},
            ],
        )
        wk_r42 = ev.evaluate_weekend_and_shop(st_r42, gacha_strat)
        self.assertIn("连抽", wk_r42["headline"])
        self.assertGreater(wk_r42["best_ev"], 700.0)

        # 3) ch6 R48 末周周六 (final_store_persists_r49=True)：羽濑川连抽优先于买光白秘籍打街机，尾款留至 R49 决赛前清仓
        st_r48 = dict(
            st_r40,
            exp_round=48, round=29, round_type=2, weekday_outing=False, weekend_day=1,
            gold=518, ps=96, witch_burst=False,
            gasha_ppa={1: 81, 2: 81, 3: 81, 4: 81},
            store_ppa={0: 28, 1: 28, 2: 48, 3: 43, 4: 43, 5: 43},
            weekend_selections={17: {"status": 1}, 106: {"status": 1}},
            gashapon_list=[
                {"idx": 1, "cfg_id": 30083, "price": 70, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30059, "price": 95, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30090, "price": 90, "bought": 0, "mates": 0},
            ],
            minigame_list=[
                {"idx": 1, "game_id": 11, "price": 100, "mates": 0},
            ],
            store_items=[
                {"id": 31031, "price": 60, "num": 2, "name": "运控秘籍"},
                {"id": 31029, "price": 60, "num": 2, "name": "体能秘籍"},
                {"id": 31033, "price": 60, "num": 2, "name": "意识秘籍"},
            ],
        )
        wk_r48 = ev.evaluate_weekend_and_shop(st_r48, gacha_strat)
        self.assertIn("抽扭蛋", wk_r48["headline"])
        self.assertIn("连抽", wk_r48["headline"])
        self.assertEqual(wk_r48["recommended_shop_buys"], [])

        # 4) 雪原 W3 营舍 Lv5 (<6) 抬高和歌刷新门槛，升至 Lv6 后恢复原门槛
        st_w3_lv5 = dict(
            st_r40,
            exp_round=16, round=10, round_type=1, weekday_outing=True,
            gold=360, ps=65, witch_burst=False,
            gasha_group_refresh_cnt=1,
            building_levels_by_mat={21: 5, 22: 3, 23: 4},
            gasha_ppa={1: 35, 2: 35, 3: 15, 4: 15},
            gashapon_list=[
                {"idx": 1, "cfg_id": 30005, "price": 55, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30006, "price": 55, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30004, "price": 55, "bought": 0, "mates": 0},
            ],
        )
        adv_lv5 = ev.evaluate_weekend_and_shop(st_w3_lv5, gacha_strat).get("waka_refresh_advice")
        self.assertIsNotNone(adv_lv5)
        self.assertEqual(adv_lv5["threshold"], 45.0)
        self.assertIn("Lv6", adv_lv5["urgency"])
        st_w3_lv6 = dict(st_w3_lv5, building_levels_by_mat={21: 6, 22: 4, 23: 4})
        adv_lv6 = ev.evaluate_weekend_and_shop(st_w3_lv6, gacha_strat).get("waka_refresh_advice")
        self.assertIsNotNone(adv_lv6)
        self.assertEqual(adv_lv6["threshold"], 10.0)


class TestBlizzardEnhanceMatScaling(unittest.TestCase):
    """雪原强化树 60/80/180/250 建材产出加成统一变量联动（零基线漂移 + 高强化自动自适应）。"""

    def test_enhance_mat_bonus_and_delta_tiers(self):
        self.assertEqual(ev.get_blizzard_enhance_mat_bonus({}), 0.0)
        self.assertEqual(ev.get_blizzard_enhance_mat_delta({}), 0.0)
        for lv, exp_bonus, exp_delta in (
            (0, 0.0, 0.0),
            (59, 0.0, 0.0),
            (60, 1.0, 0.0),
            (79, 1.0, 0.0),
            (80, 3.0, 0.0),
            (179, 3.0, 0.0),
            (180, 5.0, 2.0),
            (249, 5.0, 2.0),
            (250, 6.0, 3.0),
        ):
            st = {"season_enhance_total_lv": lv}
            self.assertEqual(ev.get_blizzard_enhance_mat_bonus(st), exp_bonus)
            self.assertEqual(ev.get_blizzard_enhance_mat_delta(st), exp_delta)
        # 未点强化面板时自动回退至 source_type=4 反推等级
        st_inf = {"season_enhance_total_lv": None, "season_enhance_total_lv_inferred": 180}
        self.assertEqual(ev.get_blizzard_enhance_mat_bonus(st_inf), 5.0)
        self.assertEqual(ev.get_blizzard_enhance_mat_delta(st_inf), 2.0)

        # 未来升温前瞻仍走完整 0/+1/+3/+5/+6 阶梯（与 180/250 大成功可达性一致）
        st_h = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=16,
            round=11,
            round_type=1,
            building_levels_by_mat={21: 4, 22: 4, 23: 4},
            building_materials={21: 0, 22: 0, 23: 0},
            building_max_levels={1: 15, 2: 12, 3: 12, 4: 12},
        )
        h_40 = ev._estimate_blizzard_max_future_heat(dict(st_h, season_enhance_total_lv=40), [16, 17, 18, 19])
        h_110 = ev._estimate_blizzard_max_future_heat(dict(st_h, season_enhance_total_lv=110), [16, 17, 18, 19])
        h_180 = ev._estimate_blizzard_max_future_heat(dict(st_h, season_enhance_total_lv=180), [16, 17, 18, 19])
        self.assertGreaterEqual(h_110, h_40)
        self.assertGreater(h_180, h_40)

    def test_expected_dppa_scales_with_enhance_lv_and_keeps_baseline_zero_drift(self):
        base_st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=16,
            round=11,
            round_type=1,
            building_levels_by_mat={21: 5, 22: 5, 23: 4},
            building_materials={21: 12, 22: 10, 23: 5},
            building_max_levels={1: 15, 2: 12, 3: 12, 4: 12},
            season_enhance_total_lv=110,
        )
        dppa_110 = ev.calc_blizzard_cycle_expected_dppa(base_st)
        dppa_180 = ev.calc_blizzard_cycle_expected_dppa(dict(base_st, season_enhance_total_lv=180))
        dppa_250 = ev.calc_blizzard_cycle_expected_dppa(dict(base_st, season_enhance_total_lv=250))
        dppa_179 = ev.calc_blizzard_cycle_expected_dppa(dict(base_st, season_enhance_total_lv=179))
        self.assertEqual(dppa_110["avg"], dppa_179["avg"])
        self.assertGreater(dppa_180["avg"], dppa_110["avg"])
        self.assertGreater(dppa_250["avg"], dppa_180["avg"])

    def test_great_reserve_heat_threshold_widens_at_180(self):
        strat = ev.load_strategy("store_flow")
        # R18 周四（距 R21 剩 2 平日 R18/R19，即 rem_heat_turns=2）：
        # 营舍 Lv5->6 需 38 材，当前 0 材，本回合 +14 材后剩余缺口 rem_after_g = 24：
        # 110 级单刀射程 <=22 (feas_disc_g=0.48)；180 级产材再 +2 后射程放宽至 <=24 (feas_disc_g=0.85)。
        st_110 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=18,
            round=13,
            round_type=1,
            temperature=0,
            building_levels_by_mat={21: 5, 22: 6, 23: 5},
            building_materials={21: 0, 22: 36, 23: 0},
            building_max_levels={1: 15, 2: 12, 3: 12, 4: 12},
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            season_enhance_total_lv=110,
        )
        st_180 = dict(st_110, season_enhance_total_lv=180)
        cmd_res = _make_cmd(1, currency_tbl={21: 14}, preview_temperature=0)
        t_110 = ev.calc_blizzard_temperature_ev(cmd_res, st_110, strat)
        t_180 = ev.calc_blizzard_temperature_ev(cmd_res, st_180, strat)
        self.assertTrue(t_110["can_reach_great"])
        self.assertTrue(t_180["can_reach_great"])
        self.assertGreater(t_180["reserve_heat_ev"], t_110["reserve_heat_ev"] * 1.5)

    def test_building_material_reach_prob_adapts_at_180(self):
        strat = ev.load_strategy("store_flow")
        # R18 周四（周五 R19 仅剩 1 平日），营舍差 18 材升 Lv.6：
        # 180 级单刀均材由 16->18，跳过后周五仍能自然补齐的概率上升，因此周四的「硬抢单期窗口急迫溢价」适度下降。
        st_110 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=18,
            round=13,
            round_type=1,
            gold=320,
            temperature=-5,
            building_levels_by_mat={21: 5, 22: 5, 23: 4},
            building_materials={21: 20, 22: 10, 23: 5},
            building_max_levels={1: 15, 2: 12, 3: 12, 4: 12},
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            season_enhance_total_lv=110,
        )
        st_180 = dict(st_110, season_enhance_total_lv=180)
        cmd_up = _make_cmd(1, currency_tbl={21: 18})
        ev_110 = ev.calc_blizzard_building_material_ev(cmd_up, st_110, strat)["ev"]
        ev_180 = ev.calc_blizzard_building_material_ev(cmd_up, st_180, strat)["ev"]
        self.assertGreater(ev_110, ev_180)
        self.assertGreater(ev_180, 50.0)


class TestShopStatCapHeadroomTieBreakAndArashiyamaChain(unittest.TestCase):
    """验证同价同 EV 商店属性书的上限余量/推荐属性破平，以及岚山连补逐份触顶截断。"""

    def test_tie_score_prioritizes_headroom_then_recommended_stat(self):
        # 1020 雨乃推荐属性按角色表解析
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=25,
            round=17,
            round_type=1,
            main_char_id=1020,
            props={101: 1300, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300},
            prop_max={101: 1600, 102: 2000, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
        )
        rec = set(ev.get_char_rec_stats(st))
        # 1) 上限余量更大者 (102: 1300/2000) 严格大于上限较低者 (101: 1300/1600)
        t_101 = ev.calc_shop_stat_tie_score(31020, st)
        t_102 = ev.calc_shop_stat_tie_score(31024, st)
        self.assertGreater(t_102, t_101)

        # 2) 余量完全相同时，优先角色推荐属性
        st_eq = dict(st, prop_max={k: 1800 for k in range(101, 107)})
        book_by_stat = {101: 31020, 102: 31024, 103: 31028, 104: 31036, 105: 31032, 106: 31040}
        rec_dim = next(k for k in book_by_stat if k in rec)
        non_rec_dim = next(k for k in book_by_stat if k not in rec)
        self.assertGreater(
            ev.calc_shop_stat_tie_score(book_by_stat[rec_dim], st_eq),
            ev.calc_shop_stat_tie_score(book_by_stat[non_rec_dim], st_eq),
        )

    def test_arashiyama_order_breaks_ties_by_cap_headroom_regardless_of_shelf_order(self):
        strat = ev.load_strategy("store_flow")
        # 两本 100 金秘籍+ 单件 EV 完全相同（均已过 1200 且 <92%），但 102 上限 2000 vs 101 上限 1600
        for shelf in (
            [{"id": 31020, "num": 1, "price": 100}, {"id": 31024, "num": 1, "price": 100}],
            [{"id": 31024, "num": 1, "price": 100}, {"id": 31020, "num": 1, "price": 100}],
        ):
            st = _make_blizzard_state(
                chapter_cfg_id=6,
                exp_round=28,
                round=19,
                round_type=2,
                weekend_day=2,
                gold=450,
                teammate_char_ids=[1041, 1045, 1047, 1007],
                char_talents={1041: {104101: 7, 10411: 1, 10412: 1}},
                props={101: 1300, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300},
                prop_max={101: 1600, 102: 2000, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
                store_ppa={1: 10, 2: 60, 3: 60},
                store_items=shelf,
            )
            items_in = [{"id": x["id"], "kind": "stat", "count": 1, "price": 100} for x in shelf]
            ordered = ev.order_items_for_arashiyama_restock(items_in, st, strategy=strat, avail_gold=450)
            self.assertEqual(ordered[0]["id"], 31024)

    def test_arashiyama_chain_metrics_penalizes_near_cap_restock_overflow_and_zero_drift_when_safe(self):
        strat = ev.load_strategy("store_flow")
        # 场景 A：2★ 岚山连补 3 份，101 仅剩 60 面板空位 (1540/1600) 买完即撞顶，102 尚余 460 面板空位 (1540/2000)
        st_cap = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=35,
            round=24,
            round_type=2,
            weekend_day=2,
            gold=700,
            teammate_char_ids=[1041, 1045, 1047, 1007],
            char_talents={1041: {104101: 7, 10411: 1, 10412: 1}},
            props={101: 1540, 102: 1540, 103: 1300, 104: 1300, 105: 1300, 106: 1300},
            prop_max={101: 1600, 102: 2000, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
            store_ppa={1: 10, 2: 100, 3: 100},
            store_items=[
                {"id": 31021, "num": 1, "price": 140},  # 投射秘籍++ (+60, PPA+100% -> +120 raw = +60 panel, 第1本就撞穿1600!)
                {"id": 31025, "num": 1, "price": 140},  # 弹跳秘籍++ (+60, 上限2000, 连补3本全吃满)
            ],
        )
        m_101 = ev.calc_arashiyama_item_chain_metrics(
            31021, 140, 90.0, 700, 0.2, st_cap, is_restockable=True, stock_num=1, is_stat_like=True, strategy=strat
        )
        m_102 = ev.calc_arashiyama_item_chain_metrics(
            31025, 140, 90.0, 700, 0.2, st_cap, is_restockable=True, stock_num=1, is_stat_like=True, strategy=strat
        )
        self.assertEqual(m_101["expected_extra_ev"], 0.0)
        self.assertGreater(m_102["expected_extra_ev"], 200.0)
        self.assertGreater(m_102["per_slot_net_ev"], m_101["per_slot_net_ev"] + 80.0)

        # 场景 B：远离近顶区（500 / 2000）走 O(1) 快速通道，按雪原真实整数加算倍率（PPA+100% 与 2★ +25%/+50%/+75% 加算）精确缩放
        st_safe = dict(st_cap, props={k: 500 for k in range(101, 107)}, prop_max={k: 2000 for k in range(101, 107)})
        m_safe = ev.calc_arashiyama_item_chain_metrics(
            31021, 140, 100.0, 700, 0.0, st_safe, is_restockable=True, stock_num=1, is_stat_like=True, strategy=strat
        )
        # base=60, PPA+100% -> 120; 2★ 补货 +25%/+50%/+75% 加算 -> 135/150/165（倍率 1.125/1.25/1.375）
        expected_add = round(1.0 * (100.0 * 135 / 120) + 0.75 * (100.0 * 150 / 120) + 0.5625 * (100.0 * 165 / 120), 2)
        self.assertAlmostEqual(m_safe["expected_extra_ev"], expected_add, places=2)

        # 场景 C：1★ 岚山（+15% 固定加算）已补货（obs_pct=15）与未补同款（obs_pct=0）的未来单槽 EV 严格对齐，不再被乘算误除打折
        st_1star = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=22,
            round=15,
            round_type=2,
            weekend_day=2,
            gold=900,
            teammate_char_ids=[1041, 1045, 1011, 1019],
            char_talents={1041: {104101: 5, 10411: 1}},
            item_restock_tbl={31128: 2},
            props={k: 600 for k in range(101, 107)},
            prop_max={k: 2400 for k in range(101, 107)},
            store_ppa={2: 48, 3: 48},
            store_items=[
                {"id": 31112, "num": 2, "price": 15, "restock_effect_pct": 0},
                {"id": 31128, "num": 2, "price": 15, "restock_effect_pct": 15},
            ],
        )
        ev_untouched = float(ev.calc_shop_stat_item_ev(31112, st_1star, strat, cnt=1)["ev"])
        ev_restocked = float(ev.calc_shop_stat_item_ev(31128, st_1star, strat, cnt=1)["ev"])
        m_untouched = ev.calc_arashiyama_item_chain_metrics(
            31112, 15, ev_untouched, 900, 0.9, st_1star, is_restockable=True, stock_num=2, is_stat_like=True, strategy=strat
        )
        m_restocked = ev.calc_arashiyama_item_chain_metrics(
            31128, 15, ev_restocked, 900, 0.9, st_1star, is_restockable=True, stock_num=2, is_stat_like=True, strategy=strat
        )
        self.assertAlmostEqual(m_restocked["per_slot_net_ev"], m_untouched["per_slot_net_ev"], delta=0.15)

    def test_weekday_and_weekend_shop_select_higher_cap_book_on_ev_tie(self):
        strat = ev.load_strategy("store_flow")
        # 1) 平日商店（R09 刷店前夜，预算仅够买 1 本 100 金书）：两本 EV 相同，稳选 102 (2000 上限)
        for shelf in (
            [{"id": 31020, "num": 1, "price": 100}, {"id": 31024, "num": 1, "price": 100}],
            [{"id": 31024, "num": 1, "price": 100}, {"id": 31020, "num": 1, "price": 100}],
        ):
            st_wd = _make_blizzard_state(
                chapter_cfg_id=6,
                exp_round=9,
                round=7,
                round_type=1,
                gold=250,
                props={101: 1300, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300},
                prop_max={101: 1600, 102: 2000, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
                store_ppa={1: 10, 2: 80, 3: 80},
                store_items=shelf,
            )
            adv_wd = ev.eval_weekday_store_stat_buy_advice(st_wd, shelf, strategy=strat)
            self.assertIsNotNone(adv_wd)
            self.assertEqual(adv_wd["best"]["id"], 31024)

            # 2) 周末商店 Pareto 背包（预算仅够买 1 本 100 金书）：两本 EV 相同，稳选 102 (2000 上限)
            st_wk = _make_blizzard_state(
                chapter_cfg_id=6,
                exp_round=35,
                round=24,
                round_type=2,
                weekend_day=2,
                gold=150,
                ps=130,
                max_ps=130,
                note_egg_seen=True,
                props={101: 1300, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300},
                prop_max={101: 1600, 102: 2000, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
                store_ppa={1: 10, 2: 100, 3: 100},
                store_items=shelf,
                weekend_selections={102: {"status": 1}, 103: {"status": 1}, 104: {"status": 1}, 105: {"status": 1}},
            )
            adv_wk = ev.evaluate_weekend_and_shop(st_wk, strat)
            buys = [b for b in (adv_wk.get("recommended_shop_buys") or []) if b.get("cat") == "stat"]
            self.assertEqual(len(buys), 1)
            self.assertEqual(buys[0]["id"], 31024)


class TestBondManualEarlyBuyAndArashiyamaBidirectionalEV(unittest.TestCase):
    """覆盖雪原器材手册 eff66/升阶里程碑、岚山双向统一期权、早买时序重构与 31007 地板除文案。"""

    def _base_r16_store_state(self, **overrides):
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=16,
            round=16,
            round_type=1,
            weekend_day=0,
            gold=590,
            ps=110,
            max_ps=130,
            main_char_id=1013,
            teammate_char_ids=[1019, 1045, 1011, 1041],
            char_talents={
                1019: {101901: 5, 10191: 1, 10192: 1},
                1045: {104501: 5},
                1011: {101101: 5, 10111: 1, 10112: 1},
                1041: {104101: 5},
            },
            props={101: 520, 102: 480, 103: 450, 104: 500, 105: 490, 106: 420},
            prop_max={101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
            store_ppa={0: 5, 1: 5, 2: 25, 3: 20, 4: 20, 5: 20},
            store_extra_effect_pct=0,
            supactor_trammel={11010: 70, 32003: 69, 35002: 58, 16002: 66, 31003: 56},
            supactor_card_to_cfg={11010: 11010, 32003: 32003, 35002: 35002, 16002: 16002, 31003: 31003},
            lamp_awake_level=3,
            blizzard_buildings={21: {"lv": 4}, 22: {"lv": 4}, 23: {"lv": 3}},
            season_enhance_total_lv=120,
            item_restock_tbl={},
            store_items=[
                {"id": 31044, "price": 80, "num": 1},
                {"id": 31045, "price": 50, "num": 1},
                {"id": 31108, "price": 15, "num": 2},
                {"id": 31113, "price": 30, "num": 2},
                {"id": 31007, "price": 40, "num": 2},
                {"id": 31073, "price": 30, "num": 1},
                {"id": 31099, "price": 70, "num": 1},
            ],
        )
        st.update(overrides)
        return st

    def test_bond_eff66_and_haneda_upgrade_milestone_matches_r21_log(self):
        """实机 R21 31044(+15) 羽田升阶(20) × 2★羽田 eff66(+5%) = +21，不吃 store_ppa，且感知升阶灯满熟里程碑。"""
        strat = ev.load_strategy("store_flow")
        st = self._base_r16_store_state()
        gb, gu, pu = ev.get_shop_bond_gain_branches(31044, st)
        self.assertEqual(gb, 15)
        self.assertEqual(gu, 21)
        self.assertGreater(pu, 0.60)

        # store_ppa 翻倍绝不影响 bond 手册估值
        st_hi_ppa = self._base_r16_store_state(store_ppa={0: 5, 1: 5, 2: 65, 3: 60, 4: 60, 5: 60})
        b_lo = ev.calc_shop_bond_item_ev(31044, 80, st, strategy=strat)
        b_hi = ev.calc_shop_bond_item_ev(31044, 80, st_hi_ppa, strategy=strat)
        self.assertEqual(b_lo["ev"], b_hi["ev"])

        # 物超所值 (+12%) 叠 2★羽田 (+5%) = +17%: floor(15*1.17)=17, floor(20*1.17)=23
        st_e66 = self._base_r16_store_state(store_extra_effect_pct=12)
        gb2, gu2, _ = ev.get_shop_bond_gain_branches(31044, st_e66)
        self.assertEqual((gb2, gu2), (17, 23))

        # R18 灯卡 83 熟：未升阶 83+15=98 未满，但羽田 68.5% 升阶 +21 一步顶满灯 100 熟
        st_r18 = self._base_r16_store_state(
            round=18,
            experience_round=18,
            supactor_trammel={11010: 83, 32003: 69, 35002: 71, 16002: 79, 31003: 56},
        )
        b18 = ev.calc_shop_bond_item_ev(31044, 80, st_r18, strategy=strat)
        self.assertTrue(b18["has_milestone"])
        self.assertEqual(b18["up_whistle_tag"], "灯➔100")
        self.assertIn("升阶灯➔100", b18["tag"])

    def test_r16_empty_arashiyama_slots_recommends_early_bond_buy(self):
        """实机 R16 空槽场景：31044 净赚正 EV 且岚山无槽损，周二第一训直接放行早买，不再连卡 5 天。"""
        from ev.weekday_shop import plan_weekday_paid_shop_items

        strat = ev.load_strategy("store_flow")
        st = self._base_r16_store_state()
        adv = ev.eval_shop_bond_buy_advice(31044, 80, st, strategy=strat)
        self.assertTrue(adv["recommend"])
        self.assertGreaterEqual(adv["arashi_delta_ev"], 0.0)
        self.assertGreater(adv["net_ev"], 8.0)

        paid = plan_weekday_paid_shop_items(st, st["store_items"], strategy=strat)
        self.assertIn(31044, [x["id"] for x in paid])

    def test_w1_low_trammel_bond_restock_positive_externality_and_order_priority(self):
        """早中期 W1 全员低熟：岚山触发补货补出第 2 本手册为显著正加分，且重排器与周末连补均公平优先。"""
        strat = ev.load_strategy("store_flow")
        st_w1 = self._base_r16_store_state(
            round=4,
            experience_round=4,
            gold=500,
            store_ppa={0: 0, 1: 0, 2: 10, 3: 0, 4: 0, 5: 0},
            supactor_trammel={11010: 30, 32003: 35, 35002: 28, 16002: 40, 31003: 25},
            store_items=[
                {"id": 31044, "price": 80, "num": 1},
                {"id": 31113, "price": 30, "num": 2},
                {"id": 31108, "price": 15, "num": 2},
            ],
        )
        opt = ev.calc_arashiyama_bond_net_option_ev(31044, 80, st_w1, strategy=strat)
        self.assertGreater(opt["net_delta_ev"], 10.0)
        self.assertGreater(opt["self_chain_ev"], 10.0)
        self.assertGreater(opt["expected_extra_buys"], 0.5)

        adv_w1 = ev.eval_shop_bond_buy_advice(31044, 80, st_w1, strategy=strat)
        self.assertTrue(adv_w1["recommend"])
        self.assertGreater(adv_w1["arashi_delta_ev"], 10.0)

        # 购买排序：高连补价值 31044 自动排在低单槽收益 31108 之前先抢岚山补货槽
        ordered = ev.order_items_for_arashiyama_restock(
            [
                {"id": 31108, "price": 15, "count": 2, "kind": "stat"},
                {"id": 31044, "price": 80, "count": 1, "kind": "bond"},
            ],
            st_w1,
            strategy=strat,
        )
        self.assertEqual(ordered[0]["id"], 31044)
        self.assertTrue(ordered[0].get("arashiyama_restock_prio"))

        # 周末捆绑连补加成同样纳入 bond 正连补期权
        b_ev1 = ev.calc_shop_bond_item_ev(31044, 80, st_w1, strategy=strat)["ev"]
        kg_fn = lambda g: ev.calc_keep_gold_ev(g, st_w1, strategy=strat)
        bonus = ev.calc_arashiyama_bundle_restock_bonus(
            [{"id": 31044, "price": 80, "count": 1, "unit_ev": b_ev1, "cat": "bond", "is_restockable": True}],
            420,
            st_w1,
            keep_gold_fn=kg_fn,
            end_gold_after_picked=420.0,
            strategy=strat,
        )
        self.assertGreater(bonus, 15.0)

    def test_full_shelf_high_stat_books_defers_bond_and_orders_after_books(self):
        """2★ 岚山满货架高价大书竞争：手册挤槽净损大于早买复利，周中大方留槽延后，且重排压在大书之后。"""
        from ev.weekday_shop import plan_weekday_paid_shop_items

        strat = ev.load_strategy("store_flow")
        st_crowd = self._base_r16_store_state(
            round=16,
            experience_round=16,
            gold=1400,
            char_talents={
                1019: {101901: 5, 10191: 1, 10192: 1},
                1045: {104501: 5},
                1011: {101101: 5, 10111: 1, 10112: 1},
                1041: {104101: 5, 10411: 1, 10412: 1},
            },
            store_ppa={0: 5, 1: 5, 2: 35, 3: 30, 4: 30, 5: 30},
            store_items=[
                {"id": 31044, "price": 80, "num": 1},
                {"id": 31024, "price": 100, "num": 2},
                {"id": 31025, "price": 100, "num": 2},
                {"id": 31026, "price": 100, "num": 2},
                {"id": 31027, "price": 100, "num": 2},
                {"id": 31028, "price": 100, "num": 2},
            ],
        )
        adv_cr = ev.eval_shop_bond_buy_advice(31044, 80, st_crowd, strategy=strat)
        self.assertFalse(adv_cr["recommend"])
        self.assertTrue(adv_cr["deferred_for_arashiyama"])
        self.assertLess(adv_cr["arashi_delta_ev"], -20.0)
        self.assertGreater(adv_cr["early_adv_ev"], 5.0)

        paid_cr = plan_weekday_paid_shop_items(st_crowd, st_crowd["store_items"], strategy=strat)
        self.assertNotIn(31044, [x["id"] for x in paid_cr])

        # 当已近满熟（第 2 本不值钱）时，购买排序把 31044 放在高优属性大书 31025 之后
        st_late_order = dict(
            st_crowd,
            supactor_trammel={11010: 90, 32003: 92, 35002: 90, 16002: 95, 31003: 88},
        )
        ordered = ev.order_items_for_arashiyama_restock(
            [
                {"id": 31044, "price": 80, "count": 1, "kind": "bond"},
                {"id": 31025, "price": 100, "count": 2, "kind": "stat"},
            ],
            st_late_order,
            strategy=strat,
        )
        self.assertEqual(ordered[0]["id"], 31025)

    def test_all_6_drink_floor_zero_ppa_hides_misleading_suffix(self):
        """31007 全能饮料(+3/项)在 25% PPA 下地板除吞成 +0 时不展示误导性『·加成+25%』，35%真增幅才展示。"""
        strat = ev.load_strategy("store_flow")
        st_25 = self._base_r16_store_state(store_ppa={0: 5, 1: 5, 2: 25, 3: 20, 4: 20, 5: 20})
        res_25 = ev.calc_shop_stat_item_ev(31007, st_25, strat)
        self.assertNotIn("加成+", res_25["tag"])
        self.assertIn("全属性+3", res_25["tag"])

        st_35 = self._base_r16_store_state(store_ppa={0: 5, 1: 5, 2: 35, 3: 20, 4: 20, 5: 20})
        res_35 = ev.calc_shop_stat_item_ev(31007, st_35, strat)
        self.assertIn("·加成+35%", res_35["tag"])
        self.assertIn("全属性+4", res_35["tag"])


class TestBlizzardStormGuaranteedMaterialsAndFakeGreatReserve(unittest.TestCase):
    """2026-12-30 实机回归（12_29___22_48_41 W3 周四/周五 大师 ch6 白神商店流）：
    1) R21 暴风雪在 W3 周日商店前保底全建材 +10：营舍 28/30 已锁定周日 Lv.6，严禁再塞 +95 EV 假商店挽损与重复 +5°C 跨轮保温；
       同时餐车 19→34/38 借 R21 +10 跨 38 锁周日 Lv.7，须补回当期商店 PPA 与次日净增升温；
    2) rem_heat_turns == 2（周四剩周五 1 训）收紧 great_rescue_buf=1.0°C：-1°C 不升温物理无法单级冲 +5°C，严禁给假「蓄水冲大成功」；
    3) 按回合数标定早中期 static_guar 替代上界，消除 140/180 级降耗（38→30）反而倒挂抬高单材 EV 的悖论；
    4) R36 已锁 -20°C 时同步扣减 W5 末班车终局错过挽损，且不推移 W5 周末商店窗口。"""

    def _make_w3_store_state(self, **overrides):
        base = dict(
            chapter_cfg_id=6,
            exp_round=19,
            round=14,
            round_type=1,
            ps=65,
            ps_max=130,
            gold=450,
            temperature=-1,
            building_levels={1: 5, 2: 4, 3: 6, 4: 5},
            building_levels_by_mat={21: 5, 22: 6, 23: 4},
            building_materials={21: 28, 22: 19, 23: 11},
            building_consume_tbl={
                2: {6: 30, 7: 38, 8: 46, 9: 56, 10: 68},
                3: {6: 30, 7: 38, 8: 46, 9: 56, 10: 68},
                4: {6: 30, 7: 38, 8: 46, 9: 56, 10: 68},
            },
            building_max_levels={1: 15, 2: 12, 3: 12, 4: 12},
            props={101: 826, 102: 857, 103: 1181, 104: 729, 105: 1101, 106: 1147},
            prop_max={101: 2357, 102: 2198, 103: 2485, 104: 2085, 105: 2485, 106: 2136},
            growth_rates={101: 0, 102: 0, 103: 700, 104: 0, 105: 700, 106: 0},
            focus_levels={1: 1, 2: 1, 3: 1, 4: 2, 5: 2, 6: 2},
            train_counts={1: 0, 2: 2, 3: 1, 4: 1, 5: 2, 6: 1},
            train_up_need={1: 3, 2: 3, 3: 3, 4: 4, 5: 4, 6: 4},
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            lamp_fired_events={"6101002", "6101004", "6101006"},
            season_enhance_total_lv=None,
            season_enhance_total_lv_inferred=181,
            main_char_id=1045,
            teammate_char_ids=[1019, 1038, 1011, 1041],
            supactor_trammel={11010: 100, 35001: 100, 16003: 100, 35002: 100, 31001: 100},
            supactor_card_to_cfg={
                444202699725148: 35001,
                456847082262450: 16003,
                758663032125779: 35002,
                1016498511566226: 31001,
                1274883734228720: 11010,
            },
        )
        base.update(overrides)
        return _make_blizzard_state(**base)

    def test_r21_friday_camp_28_30_eliminates_phantom_shop_ev_and_credits_diner_34_38(self):
        strat = ev.load_strategy("store_flow")
        st_fri = self._make_w3_store_state()
        cmd_camp24 = _make_cmd(
            3, gains={101: 17, 103: 42}, ps=-19, fail_rate=0, preview_temperature=5,
            sup_cards=[
                {"card_id": 758663032125779, "val": 2},
                {"card_id": 1016498511566226, "val": 0},
                {"card_id": 456847082262450, "val": 0},
            ],
            sup_count=3, rainbow_count=1, mate_ids=[1019], mate_count=1,
            currency_tbl={21: 24},
        )
        cmd_camp17 = _make_cmd(
            5, gains={105: 25, 103: 13}, ps=-25, fail_rate=0, preview_temperature=5,
            mate_ids=[1038], mate_count=1, currency_tbl={21: 17},
        )
        cmd_jump = _make_cmd(
            2, gains={106: 10, 102: 20}, ps=-23, fail_rate=0, preview_temperature=4,
            sup_cards=[{"card_id": 1274883734228720, "val": 0}],
            sup_count=1, mate_ids=[1011], mate_count=1, has_xiaodeng=True,
            currency_tbl={23: 18}, npc_currency_tbl={22: 15, 23: 3},
        )

        # 1) R21 已锁 -20°C：营舍 28/30 已由 R21(+10) 锁定周日 Lv.6，严禁再塞 +95 EV 假商店挽损与重复 +5°C 保温
        b_c24 = ev.calc_blizzard_building_material_ev(cmd_camp24, st_fri, strat)
        t_c24 = ev.calc_blizzard_temperature_ev(cmd_camp24, st_fri, strat)
        self.assertIn((21, 6), b_c24["immediate_ups"])
        self.assertLess(b_c24["ev"], 45.0)
        self.assertEqual(t_c24["ev"], 0.0)

        # 2) 2号·弹跳（球场 Lv.5 + 餐车 19+15=34/38 借 R21 +10 升 Lv.7）：
        #    补回餐车 Lv.7 周日商店 PPA 与 R21 次日净增 +4°C（并去重 bld_ev 同一级 future_heat_unit 防双计），稳压白板营舍 5号·运控 40+ EV
        b_jump = ev.calc_blizzard_building_material_ev(cmd_jump, st_fri, strat)
        t_jump = ev.calc_blizzard_temperature_ev(cmd_jump, st_fri, strat)
        self.assertGreaterEqual(b_jump["ev"], 50.0)
        self.assertGreaterEqual(t_jump["ev"], 20.0)
        self.assertGreater(b_jump["ev"] + t_jump["ev"], 72.0)

        scored = ev.score_training_turn(st_fri, [cmd_jump, cmd_camp24, cmd_camp17], strat)
        by_idx = {x["idx"]: x for x in scored}
        self.assertLess(by_idx[5]["score"], 70.0)
        self.assertGreater(by_idx[2]["score"], by_idx[5]["score"] + 40.0)
        self.assertLess(abs(by_idx[3]["score"] - by_idx[2]["score"]), 15.0)

        # 3) 对照：若温度为 -25°C（尚未锁 -20°C 保底），R21(+10) 不预扣，营舍 28/30 仍保有完整 W3 商店挽损
        st_cold = self._make_w3_store_state(temperature=-25)
        b_c24_cold = ev.calc_blizzard_building_material_ev(cmd_camp24, st_cold, strat)
        self.assertGreater(b_c24_cold["ev"], b_c24["ev"] + 80.0)

    def test_r21_thursday_great_rescue_buf_blocks_impossible_minus1c_reserve_heat(self):
        strat = ev.load_strategy("store_flow")
        st_thu = self._make_w3_store_state(
            exp_round=18, round=13, ps=61, temperature=-1,
            building_materials={21: 0, 22: 19, 23: 11},
        )
        cmd_camp28 = _make_cmd(6, gains={106: 50, 104: 25}, ps=4, preview_temperature=0, currency_tbl={21: 28})
        cmd_diner25 = _make_cmd(3, gains={101: 17, 103: 32}, ps=-16, preview_temperature=4, currency_tbl={22: 21}, npc_currency_tbl={22: 4})

        # T=-1°C 剩最后 1 训（rem_heat_turns=2）：0°C 蓄水单级最高 +5°C→+4°C 物理不可达 +5°C 大成功，严禁白送假蓄水分
        t_c28 = ev.calc_blizzard_temperature_ev(cmd_camp28, st_thu, strat)
        self.assertFalse(t_c28["can_reach_great"])
        self.assertEqual(t_c28["reserve_heat_ev"], 0.0)

        # 真实 +4°C 升至 +3°C 的选项仍正常可达大成功并拿冲刺分（不撞顶 12k 局挤掉假上限泡沫后回归真实温泉+全材收益）
        t_d25 = ev.calc_blizzard_temperature_ev(cmd_diner25, st_thu, strat)
        self.assertTrue(t_d25["can_reach_great"])
        self.assertGreater(t_d25["sprint_ev"], 20.0)

        # 边界 T=0°C（剩 1 训可凭单级 +5°C 碰线 +5°C）：仍正常保留可达判定与蓄水估值
        st_thu_0c = self._make_w3_store_state(
            exp_round=18, round=13, ps=61, temperature=0,
            building_materials={21: 0, 22: 19, 23: 11},
        )
        t_c28_0c = ev.calc_blizzard_temperature_ev(cmd_camp28, st_thu_0c, strat)
        self.assertTrue(t_c28_0c["can_reach_great"])
        self.assertGreater(t_c28_0c["reserve_heat_ev"], 10.0)

    def test_turn_based_rep_cap_prevents_cost_reduction_from_inflating_per_mat_ev(self):
        strat = ev.load_strategy("store_flow")
        # 隔离 R21 商店推移（T=-25°C）与周五蓄水窗口（exp_round=19, k_to_sat=0），
        # 纯粹对比早中期营舍 Lv.5->6 消耗 38 材 vs 140 级降耗 30 材的 +18 材 static_guar 边际：
        # 降耗使该级更容易补齐，绝不应让单材 EV 倒挂暴涨 +27%
        st_cost30 = self._make_w3_store_state(
            exp_round=19, round=14, temperature=-25,
            building_materials={21: 0, 22: 19, 23: 11},
        )
        st_cost38 = dict(st_cost30, building_consume_tbl={})
        cmd_18 = _make_cmd(1, currency_tbl={21: 18})
        ev_30 = ev.calc_blizzard_building_material_ev(cmd_18, st_cost30, strat)["ev"]
        ev_38 = ev.calc_blizzard_building_material_ev(cmd_18, st_cost38, strat)["ev"]
        self.assertLess(ev_30 / max(1.0, ev_38), 1.12)

        # 末班车（exp_r=46, rem_wd_after=0）不受早中期替代上界压缩，保持全额挽损
        st_end = dict(st_cost30, exp_round=46, round=33, building_materials={21: 12, 22: 19, 23: 11})
        ev_end = ev.calc_blizzard_building_material_ev(cmd_18, st_end, strat)["ev"]
        self.assertGreater(ev_end, 140.0)

    def test_r36_w5_locked_storm_deducts_endgame_miss_without_shifting_w5_shop(self):
        strat = ev.load_strategy("store_flow")
        # W5 周五（exp_r=33，R36 晚于 W5 商店）：营舍 Lv.8 差 4 材升 Lv.9（52/56）
        st_w5_locked = self._make_w3_store_state(
            exp_round=33, round=23, temperature=-10,
            building_levels_by_mat={21: 8, 22: 8, 23: 6},
            building_materials={21: 52, 22: 10, 23: 10},
        )
        st_w5_cold = dict(st_w5_locked, temperature=-25)
        cmd_lv9 = _make_cmd(1, currency_tbl={21: 18})
        ev_locked = ev.calc_blizzard_building_material_ev(cmd_lv9, st_w5_locked, strat)["ev"]
        ev_cold = ev.calc_blizzard_building_material_ev(cmd_lv9, st_w5_cold, strat)["ev"]
        # R36 已锁 -20°C 时保底 +10 材让 Lv.9 不存在终局错过风险（ev_locked <= ev_cold）
        self.assertLessEqual(ev_locked, ev_cold)


class TestShelfPotionStaminaBufferAndFlipFix(unittest.TestCase):
    """2026-12-30 R24 实机复现：货架免费/廉价稳药体力势能缓冲 + 下游买药翻盘对照组与标尺一致性回归。"""

    def _store_strat(self) -> dict:
        strat = ev.load_strategy("store_flow")
        strat["_focus_override"] = (None, 1.0)
        return strat

    def _make_r24_state(self, **overrides) -> dict:
        st = {
            "chapter_cfg_id": 6,
            "season_id": 2,
            "exp_round": 24,  # W4 周三（距周一 R29 刷店还有 5 天）
            "round": 17,
            "round_type": 1,
            "weekend_day": 0,
            "ps": 85,
            "max_ps": 130,
            "gold": 653,
            "main_char_id": 1011,  # 羽田朱志香
            "teammate_char_ids": [1019, 1045, 1041, 1038],  # 名雪 / 白神 / 岚山 / 降旗
            "char_talents": {1019: {10192: 1}, 1041: {}, 1011: {}, 1045: {}, 1038: {}},
            "props": {101: 720, 102: 680, 103: 650, 104: 700, 105: 660, 106: 690},
            "prop_max": {k: 1800 for k in range(101, 107)},
            "building_levels_by_mat": {21: 6, 22: 7, 23: 6},
            "building_materials": {21: 12, 22: 8, 23: 10},
            "store_ppa": {0: 0, 1: 0, 2: 20, 3: 30, 4: 30, 5: 30},
            "store_extra_effect_pct": 12,  # eff66 +12% -> 31000 单瓶 +22 体，2 瓶 +44 体
            "item_restock_tbl": {},
            "temperature": 2,
            "active_states": set(),
            "state_rounds": {},
            "supactor_trammel": {11010: 85, 32003: 90, 16004: 100, 35002: 100, 36004: 100},
            "store_items": [
                {"id": 31000, "num": 2, "price": 0, "orig_price": 30},   # 2 瓶名雪折 0 金精力饮料 (+22 体/瓶)
                {"id": 31018, "num": 2, "price": 30, "orig_price": 30},  # 5 种 30 金属性货（R24 零 ΔPPA 可无损清槽）
                {"id": 31022, "num": 2, "price": 30, "orig_price": 30},
                {"id": 31026, "num": 2, "price": 30, "orig_price": 30},
                {"id": 31030, "num": 2, "price": 30, "orig_price": 30},
                {"id": 31034, "num": 2, "price": 30, "orig_price": 30},
            ],
        }
        st.update(overrides)
        return st

    def test_r24_shelf_free_potion_ranks_body_train_above_iq_and_blocks_false_flip(self):
        """R24 实机端到端：85/130 体 + 2 瓶 0 金精力饮料下，4号·体能直接排第 1，且商店绝不触发先买药再训与清槽大扫货。"""
        strat = self._store_strat()
        st = self._make_r24_state()

        # 构造使 4号·体能 纯面板收益领先 6号·意识 约 +24~28 EV（含小灯合训，无缓冲时会因 27.0 体力势能差被 6号·意识 反超）
        cmd_body = _make_cmd(
            4,
            gains={104: 34, 102: 14},
            ps=-30,
            fail_rate=0,
            mate_ids=[1011],
            mate_count=1,
            has_xiaodeng=True,
            currency_tbl={22: 29},
        )
        cmd_iq = _make_cmd(
            6,
            gains={106: 29, 104: 12},
            ps=6,
            fail_rate=0,
            mate_ids=[1041],
            mate_count=1,
            currency_tbl={23: 25},
        )
        cmds = [cmd_body, cmd_iq]

        # 对照：抽空货架药时，6号·意识 因未感知血库压过 4号·体能（复现原始现象）
        st_no_pot = dict(st, store_items=[it for it in st["store_items"] if it["id"] != 31000])
        scored_no_pot = ev.score_training_turn(st_no_pot, cmds, strat)
        by_idx_no_pot = {x["idx"]: x for x in scored_no_pot}
        self.assertGreater(
            by_idx_no_pot[4]["non_ps_score"] - by_idx_no_pot[6]["non_ps_score"],
            20.0,
            f"测试前置条件应满足 4号·体能 纯面板显著领先 6号·意识: {by_idx_no_pot}",
        )
        self.assertEqual(
            scored_no_pot[0]["idx"],
            6,
            f"无货架药对照应复现 6号·意识 凭 27.0 体力势能差压过 4号·体能: {scored_no_pot}",
        )

        # 修复后（带 2 瓶 0 金精力饮料）：4号·体能 扣体罚分合理收窄、6号·意识 不再被虚捧，4号·体能 稳居第 1
        scored = ev.score_training_turn(st, cmds, strat)
        by_idx = {x["idx"]: x for x in scored}
        self.assertEqual(scored[0]["idx"], 4, f"R24 有 2 瓶 0 金药缓冲时 4号·体能 应直接排第 1: {scored}")
        self.assertGreater(by_idx[4]["score"] - by_idx[6]["score"], 5.0)
        self.assertGreater(by_idx[4]["score"], by_idx_no_pot[4]["score"] + 5.0)
        self.assertLess(by_idx[6]["score"], by_idx_no_pot[6]["score"] - 1.0)

        # 商店建议：绝不触发先买药再训，也绝不引爆岚山清槽大扫货
        pot_adv = ev.eval_weekday_stamina_potion_advice(st, st["store_items"], scored_cmds=scored, strategy=strat)
        self.assertIsNone(pot_adv, f"R24 85体 0%失败率绝不应提示先买药再训: {pot_adv}")
        shop_items = ev.extract_weekday_shop_items(st, scored_cmds=scored, strategy=strat)
        self.assertFalse(
            any(x.get("kind") in ("potion", "stat") for x in shop_items),
            f"R24 不得触发买药与连环清槽扫货: {shop_items}",
        )

    def test_downstream_self_delay_and_scale_unity_blocks_false_flip_independently(self):
        """下游独立止损：即便上游输入仍把 6号·意识 排第 1、4号·体能(0%失败)排第 2，补齐裸训对照+统一标尺后仍绝不误推买药。"""
        strat = self._store_strat()
        st = self._make_r24_state()
        scored_forced = [
            {
                "idx": 6,
                "name": "6号·意识",
                "score": 82.6,
                "raw_zero_fail_score": 82.6,
                "sat_risk_ev": 0.0,
                "reasons": "回体+6",
                "cmd": {"fail_rate": 0, "ps": 6},
            },
            {
                "idx": 4,
                "name": "4号·体能",
                "score": 82.0,
                "raw_zero_fail_score": 82.0,
                "sat_risk_ev": 0.0,
                "reasons": "",
                "cmd": {"fail_rate": 0, "ps": -30},
            },
        ]
        pot_adv = ev.eval_weekday_stamina_potion_advice(st, st["store_items"], scored_cmds=scored_forced, strategy=strat)
        self.assertIsNone(
            pot_adv,
            f"85体 0% 失败率今日裸训 4号·体能 + 明日喝药与今日喝药等价，绝不可误触翻盘买药: {pot_adv}",
        )

    def test_arashiyama_high_slot_cost_zero_gold_potion_does_not_flatten_stamina(self):
        """护栏验证：R22 营舍即将升 Lv6（高 ΔPPA 禁清槽且占槽成本 >20 EV）时，占槽 0 金药绝不白白压低体力估值。"""
        strat = self._store_strat()
        st_r22 = self._make_r24_state(
            exp_round=22,
            round=15,
            ps=85,
            gold=920,
            building_levels_by_mat={21: 5, 22: 6, 23: 4},
            building_materials={21: 31, 22: 40, 23: 13},
            store_items=[
                {"id": 31000, "num": 2, "price": 0, "orig_price": 30},
                {"id": 31037, "num": 1, "price": 100, "orig_price": 100},
                {"id": 31013, "num": 1, "price": 100, "orig_price": 100},
                {"id": 31012, "num": 1, "price": 70, "orig_price": 70},
                {"id": 31020, "num": 1, "price": 70, "orig_price": 70},
                {"id": 31024, "num": 1, "price": 70, "orig_price": 70},
            ],
        )
        st_r22_no_pot = dict(st_r22, store_items=[it for it in st_r22["store_items"] if it["id"] != 31000])
        cmds = [
            _make_cmd(4, gains={104: 34, 102: 14}, ps=-30, fail_rate=0),
            _make_cmd(6, gains={106: 29, 104: 12}, ps=6, fail_rate=0),
        ]
        s_with = {x["idx"]: x["score"] for x in ev.score_training_turn(st_r22, cmds, strat)}
        s_without = {x["idx"]: x["score"] for x in ev.score_training_turn(st_r22_no_pot, cmds, strat)}
        self.assertEqual(s_with[4], s_without[4], "高槽损占槽药不得压低 4号·体能 扣体势能")
        self.assertEqual(s_with[6], s_without[6], "高槽损占槽药不得压低 6号·意识 回体势能")

    def test_positive_controls_low_ps_passive_line_and_refresh_eve_still_trigger(self):
        """正向对照：低体高失败率、望月体力线破线、周五保周六门槛、刷店前夜均照常灵敏触发买药。"""
        strat = self._store_strat()

        # 1) 低体高失败率（45 体，4号·体能 22% 失败率）：买药救训与岚山方案 B 照常触发
        st_low = self._make_r24_state(ps=45)
        scored_low = [
            {"idx": 6, "name": "6号·意识", "score": 78.0, "raw_zero_fail_score": 78.0, "sat_risk_ev": 0.0, "reasons": "", "cmd": {"fail_rate": 0, "ps": 6}},
            {"idx": 4, "name": "4号·体能", "score": 45.0, "raw_zero_fail_score": 118.0, "sat_risk_ev": 0.0, "reasons": "失败率22%", "cmd": {"fail_rate": 22, "ps": -26}},
        ]
        adv_low = ev.eval_weekday_stamina_potion_advice(st_low, st_low["store_items"], scored_cmds=scored_low, strategy=strat)
        self.assertIsNotNone(adv_low, f"45体高失败大训必须正常触发买药救训: {adv_low}")
        self.assertEqual(adv_low["pot"]["id"], 31000)

        # 2) 0% 失败但带 1012 望月透且当前已跌破望月体力线（ps=52 < 59）：买药保线照常放行
        st_mo = self._make_r24_state(
            ps=52,
            teammate_char_ids=[1012, 1019, 1045, 1038],  # 无岚山、带 1012 望月透
            char_talents={1012: {}, 1019: {10192: 1}, 1011: {}, 1045: {}, 1038: {}},
            store_items=[{"id": 31000, "num": 1, "price": 0, "orig_price": 30}],
        )
        scored_mo = [
            {"idx": 6, "name": "6号·意识", "score": 82.0, "raw_zero_fail_score": 82.0, "sat_risk_ev": 0.0, "reasons": "", "cmd": {"fail_rate": 0, "ps": 6}},
            {"idx": 4, "name": "4号·体能", "score": 80.5, "raw_zero_fail_score": 80.5, "sat_risk_ev": 0.0, "reasons": "", "cmd": {"fail_rate": 0, "ps": -26}},
        ]
        adv_mo = ev.eval_weekday_stamina_potion_advice(st_mo, st_mo["store_items"], scored_cmds=scored_mo, strategy=strat)
        self.assertIsNotNone(adv_mo, f"0%失败但已跌破望月线时，喝药保线应正常放行: {adv_mo}")
        self.assertEqual(adv_mo["kind"], "passive")

        # 3) 0% 失败但周五进周六百目鬼 <49 体风险（sat_risk_ev=35.0）：买药保周六照常放行
        st_fri_sat = self._make_r24_state(
            exp_round=26,
            round=19,
            ps=68,
            teammate_char_ids=[1013, 1019, 1045, 1038],
            building_levels_by_mat={21: 2, 22: 7, 23: 6},  # 营舍 <Lv3 无周五+20回体
            store_items=[{"id": 30049, "num": 1, "price": 0}],
        )
        scored_fri_sat = [
            {"idx": 6, "name": "6号·意识", "score": 80.0, "raw_zero_fail_score": 80.0, "sat_risk_ev": 0.0, "reasons": "", "cmd": {"fail_rate": 0, "ps": 6}},
            {"idx": 4, "name": "4号·体能", "score": 76.0, "raw_zero_fail_score": 76.0, "sat_risk_ev": 35.0, "reasons": "周六加训低体风险(-35)", "cmd": {"fail_rate": 0, "ps": -26}},
        ]
        adv_sat = ev.eval_weekday_stamina_potion_advice(st_fri_sat, st_fri_sat["store_items"], scored_cmds=scored_fri_sat, strategy=strat)
        self.assertIsNotNone(adv_sat, f"0%失败但触及周六低体风险时，喝药解除风险应正常放行: {adv_sat}")

        # 4) 刷店前夜（R09）：上游不给跨日缓冲、下游不扣明日延迟对照，照常买药不浪费货架
        st_r09 = self._make_r24_state(
            exp_round=9,
            round=7,
            ps=76,
            teammate_char_ids=[1019, 1045, 1038, 1006],
            store_items=[{"id": 30049, "num": 1, "price": 0}],
        )
        scored_r09 = [
            {"idx": 6, "name": "6号·意识", "score": 82.0, "raw_zero_fail_score": 82.0, "sat_risk_ev": 0.0, "reasons": "", "cmd": {"fail_rate": 0, "ps": 6}},
            {"idx": 4, "name": "4号·体能", "score": 76.0, "raw_zero_fail_score": 76.0, "sat_risk_ev": 0.0, "reasons": "", "cmd": {"fail_rate": 0, "ps": -26}},
        ]
        adv_r09 = ev.eval_weekday_stamina_potion_advice(st_r09, st_r09["store_items"], scored_cmds=scored_r09, strategy=strat)
        self.assertIsNotNone(adv_r09, f"刷店前夜 R09 不应扣明日延迟对照，应放行免费药: {adv_r09}")

    def test_shelf_buffered_potential_concavity_monotonicity_and_paid_zero_drift(self):
        """数学不变量：货架缓冲势函数严格单调非减、离散凹、物理夹逼，且常规付费药（30/70 金）严格零漂移。"""
        strat = self._store_strat()
        st = self._make_r24_state(max_ps=140)
        pots_mixed = [(44, 0.0), (22, 0.45)]
        vals = [
            ev.calc_stamina_potential_with_shelf_buffer(
                p, st, shelf_potions=pots_mixed, shelf_rem_rounds=5, is_weekend=False, strategy=strat
            )
            for p in range(141)
        ]
        for p in range(140):
            self.assertGreaterEqual(vals[p + 1], vals[p] - 1e-6, f"非单调: p={p}")
        for p in range(1, 140):
            d_left = vals[p] - vals[p - 1]
            d_right = vals[p + 1] - vals[p]
            self.assertLessEqual(d_right, d_left + 0.02, f"破坏凹性: p={p}, dl={d_left}, dr={d_right}")

        # 物理夹逼：有药不让回体更值钱、不让扣体更痛
        raw_up = ev.calc_stamina_potential_delta(85, 91, st, is_weekend=False, strategy=strat)
        adj_up = ev.calc_stamina_potential_delta_with_shelf_buffer(
            85, 91, st, shelf_potions=pots_mixed, shelf_rem_rounds=5, is_weekend=False, strategy=strat
        )
        self.assertGreaterEqual(adj_up, 0.0)
        self.assertLessEqual(adj_up, raw_up)

        raw_dn = ev.calc_stamina_potential_delta(85, 55, st, is_weekend=False, strategy=strat)
        adj_dn = ev.calc_stamina_potential_delta_with_shelf_buffer(
            85, 55, st, shelf_potions=pots_mixed, shelf_rem_rounds=5, is_weekend=False, strategy=strat
        )
        self.assertLessEqual(adj_dn, 0.0)
        self.assertGreaterEqual(adj_dn, raw_dn)

        # 常规付费药（30 金/70 金）不得触发平日训练打分漂移
        st_paid = self._make_r24_state(
            store_items=[
                {"id": 31000, "num": 2, "price": 30, "orig_price": 30},
                {"id": 31002, "num": 1, "price": 70, "orig_price": 70},
            ]
        )
        st_empty = self._make_r24_state(store_items=[])
        cmds = [
            _make_cmd(4, gains={104: 34, 102: 14}, ps=-30, fail_rate=0),
            _make_cmd(6, gains={106: 29, 104: 12}, ps=6, fail_rate=0),
        ]
        self.assertEqual(
            [x["score"] for x in ev.score_training_turn(st_paid, cmds, strat)],
            [x["score"] for x in ev.score_training_turn(st_empty, cmds, strat)],
        )


class TestBlizzard3xGreatAuditCalibration(unittest.TestCase):
    """2026-12-30 雪原三次大成功策略审计专项回归：升级后状态防双计、great_cap_ev 区分撞顶/不撞顶与 R5/R19 delta_t==0 暴风雪推射程。"""

    def test_great_reachable_uses_post_upgrade_state_no_double_count(self):
        strat = ev.load_strategy("store_flow")
        # 复现 12_29b Run#2 R2（T=-23°C，营2/餐1/球0，stock=2/5/5，enh=181）：
        # #6 意识拿 球20 令球场 0→Lv2（delta_t=+8°C→-15°C），升级后剩余 [R3,R4,R5] 真实 maxH=12.9°C，
        # -15 + 12.9 + 4.0 = +1.9 < 5°C，严禁因把已升掉的廉价球场 0→2 双计而误判 can_reach_great=True
        st_r2 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=2,
            round=2,
            round_type=1,
            temperature=-23,
            ps=107,
            building_levels_by_mat={21: 2, 22: 1, 23: 0},
            building_materials={21: 2, 22: 5, 23: 5},
            building_consume_tbl={2: {6: 30, 7: 38, 8: 46}, 3: {6: 30, 7: 38, 8: 46}, 4: {6: 30, 7: 38, 8: 46}},
            season_enhance_total_lv=181,
            has_lamp=True,
            lamp_trammel=13,
        )
        cmd_6 = _make_cmd(
            6, gains={106: 20, 104: 6}, ps=4, preview_temperature=8,
            has_xiaodeng=True, currency_tbl={23: 17}, npc_currency_tbl={23: 3},
        )
        t6 = ev.calc_blizzard_temperature_ev(cmd_6, st_r2, strat)
        self.assertFalse(t6["can_reach_great"])
        # 直接校验 estimate_blizzard_max_future_heat 传入 override_levels/mats 后确实不再双计球场 0→2
        h_before = ev._estimate_blizzard_max_future_heat(st_r2, [3, 4, 5], optimistic_for_great=True)
        h_after = ev._estimate_blizzard_max_future_heat(
            st_r2, [3, 4, 5], optimistic_for_great=True,
            override_levels={21: 2, 22: 1, 23: 2},
            override_mats={21: 2, 22: 5, 23: 0},
        )
        self.assertGreater(h_before, h_after)

    def test_great_cap_ev_distinguishes_capped_15k_vs_uncapped_12k_and_preserves_w1(self):
        strat_store = ev.load_strategy("store_flow")
        strat_train = ev.load_strategy("training_flow")
        # 1) R33 12k 不撞顶实盘态（12_29b 口径）：sprint_ev 仅计全材净收益，不塞 +30~57 虚假上限
        st_12k = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=33,
            round=23,
            round_type=1,
            temperature=0,
            gold=450,
            store_ppa={2: 55, 3: 55, 4: 55, 5: 55},
            main_char_id=1013,
            teammate_char_ids=[1019, 1045, 1011, 1041],
            props={101: 1650, 102: 1450, 103: 1150, 104: 1300, 105: 1350, 106: 1450},
            prop_max={101: 3250, 102: 2750, 103: 2350, 104: 2350, 105: 2750, 106: 2250},
        )
        # 2) R33 15k 顶配重撞顶态（3 维以上已逼近上限）：大成功临门补刀分大幅跃升
        st_15k = dict(
            st_12k,
            gold=700,
            store_ppa={2: 75, 3: 75, 4: 75, 5: 75},
            props={101: 2100, 102: 1850, 103: 1780, 104: 1820, 105: 1950, 106: 1850},
            prop_max={101: 2700, 102: 2250, 103: 2250, 104: 2250, 105: 2550, 106: 2150},
        )
        cmd_hit = _make_cmd(1, preview_temperature=5)
        r_12k = ev.calc_blizzard_temperature_ev(cmd_hit, st_12k, strat_store)
        r_15k = ev.calc_blizzard_temperature_ev(cmd_hit, st_15k, strat_store)
        r_tr = ev.calc_blizzard_temperature_ev(cmd_hit, st_12k, strat_train)
        self.assertLess(r_12k["sprint_ev"], 20.0)
        self.assertLess(r_tr["sprint_ev"], 20.0)
        self.assertGreater(r_15k["sprint_ev"], 100.0)
        self.assertGreater(r_15k["sprint_ev"], r_12k["sprint_ev"] + 85.0)

        # 3) W1 R5 萌新低上限号（max=1550）不被反直觉误判为超级撞顶号
        st_w1_newbie = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=5, round=5, round_type=1, temperature=0,
            props={k: 360 for k in range(101, 107)},
            prop_max={k: 1550 for k in range(101, 107)},
        )
        r_w1 = ev.calc_blizzard_temperature_ev(cmd_hit, st_w1_newbie, strat_store)
        self.assertLess(r_w1["sprint_ev"], 85.0)

    def test_r5_r19_zero_dt_storm_pushed_carry_heat_and_no_double_count(self):
        strat = ev.load_strategy("store_flow")
        # 复现 12_29b Run#2 R5（T=-1°C，已锁 R8 保底全材 +10，营3(0/25)/餐3(2/25)/球2(0/20)）：
        # #3 防守当回合 delta_t==0，但拿 营21+餐10 把营舍推入 R8(+10) 必升 Lv4 (+4°C) 射程，
        # 应准确计入 tier_ev = 4 * 2.6 = 10.4 EV，且在 24/25 vs 25/25 边界无双计倒挂断崖
        st_r5 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=5,
            round=5,
            round_type=1,
            temperature=-1,
            ps=45,
            building_levels_by_mat={21: 3, 22: 3, 23: 2},
            building_materials={21: 0, 22: 2, 23: 0},
            season_enhance_total_lv=181,
            has_lamp=True,
            lamp_trammel=88,
        )
        cmd_push = _make_cmd(
            3, gains={103: 30, 101: 12}, ps=-23, fail_rate=7, preview_temperature=0,
            has_xiaodeng=True, currency_tbl={21: 18}, npc_currency_tbl={21: 3, 22: 10},
        )
        t_push = ev.calc_blizzard_temperature_ev(cmd_push, st_r5, strat)
        self.assertAlmostEqual(t_push["tier_ev"], 10.4, places=1)

        # 连续性护栏：差 1 材没升（24/25，借 R8+10 升 Lv4）vs 刚好当回合升（25/25，delta_t=+4°C），
        # 合并 (temp_ev + bld_ev) 绝不出现 24 材反而倒挂高于 25 材的双计断崖
        cmd_24 = _make_cmd(1, currency_tbl={21: 24}, preview_temperature=0)
        cmd_25 = _make_cmd(1, currency_tbl={21: 25}, preview_temperature=4)
        tot_24 = (
            ev.calc_blizzard_temperature_ev(cmd_24, st_r5, strat)["ev"]
            + ev.calc_blizzard_building_material_ev(cmd_24, st_r5, strat)["ev"]
        )
        tot_25 = (
            ev.calc_blizzard_temperature_ev(cmd_25, st_r5, strat)["ev"]
            + ev.calc_blizzard_building_material_ev(cmd_25, st_r5, strat)["ev"]
        )
        self.assertLessEqual(tot_24, tot_25 + 0.5)

    def test_ch6_store_r09_nayuki_low_ppa_stat_forward_keep_gold_skips_low_roi_big_books(self):
        """
        2026-12-31 实盘回归（12_31___00_01_07_r1 R09 餐车 Lv.4 PPA +10~15% · 583g · 2★名雪+岚山+白神+羽田）：
        1) 核心仓 583g 下，吃 PPA 纯属性书采用 W3 前瞻留金 (0.98 EV/g)，精准放行 15g 奇妙书 (2.0+ EV/g)、
           30g 常规蓝书 (1.22~1.28 EV/g) 与 0 金白神手册，同时跳过仅 0.976 EV/g 的 70g×2 投射秘籍+ 与 0.882 EV/g 的 100g 饮料++；
        2) 巨款溢仓 (1150g) 自然回落尾段斜率放行泄洪，高 PPA (sppa>=40) 自动退回常规留金；
        3) 严格保护：calc_keep_gold_ev 主曲线 W1/W2 (0.80)、无名雪原价商店流、老剧本 ch5 全零漂移，
           且 calc_weekday_store_stat_keep_gold_ev 全网格严格单调递增且严格凹。
        """
        from ev.keep_gold import calc_weekday_store_stat_keep_gold_ev

        store_strat = ev.load_strategy("store_flow")
        r09_shelf = [
            {"id": 30007, "num": 1, "price": 0, "orig_price": 0},
            {"id": 31108, "num": 2, "price": 15, "orig_price": 45},
            {"id": 31128, "num": 2, "price": 15, "orig_price": 45},
            {"id": 31035, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31083, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31020, "num": 2, "price": 70, "orig_price": 100},
            {"id": 31078, "num": 1, "price": 100, "orig_price": 130},
        ]
        st_r09 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=9,
            round=7,
            round_type=1,
            ps=90,
            max_ps=130,
            gold=583,
            temperature=-3,
            main_char_id=1017,
            teammate_char_ids=[1045, 1011, 1019, 1041],
            char_talents={
                1045: {104501: 7},
                1011: {101101: 7, 10111: 1, 10112: 1},
                1019: {101901: 7, 10191: 1, 10192: 1},
                1041: {104101: 7},
            },
            props={101: 305, 102: 502, 103: 641, 104: 549, 105: 347, 106: 444},
            prop_max={101: 2110, 102: 2497, 103: 2460, 104: 2306, 105: 2135, 106: 2292},
            building_levels_by_mat={21: 3, 22: 4, 23: 4},
            store_ppa={2: 15, 3: 10, 4: 10, 5: 10},
            normal_store_buy_cnt=2,
            item_restock_tbl={31045: 1},
            note_egg_seen=True,
            store_items=r09_shelf,
        )
        # 1) 核心仓 583g：精准买 0金 + 4 种 15/30g 书，跳过 70g 投射秘籍+ 与 100g 特调专属饮料++
        wd_items = ev.extract_weekday_shop_items(st_r09, scored_cmds=[], strategy=store_strat)
        picked_ids = {int(x["id"]) for x in wd_items}
        self.assertTrue({30007, 31108, 31128, 31035, 31083}.issubset(picked_ids), f"漏买高优货: {wd_items}")
        self.assertNotIn(31020, picked_ids, f"低 PPA 核心仓应跳过 0.976 EV/g 投射秘籍+: {wd_items}")
        self.assertNotIn(31078, picked_ids, f"低 PPA 核心仓应跳过 0.882 EV/g 特调专属饮料++: {wd_items}")

        # 2) 主曲线 W1/W2 斜率严格不动 (0.80)，前瞻曲线升至 W3 (0.98) 且全局严格单调凹
        s_main = (ev.calc_keep_gold_ev(500.0, st_r09, strategy=store_strat) - ev.calc_keep_gold_ev(400.0, st_r09, strategy=store_strat)) / 100.0
        s_fwd = (calc_weekday_store_stat_keep_gold_ev(500.0, st_r09, strategy=store_strat) - calc_weekday_store_stat_keep_gold_ev(400.0, st_r09, strategy=store_strat)) / 100.0
        self.assertAlmostEqual(s_main, 0.80, places=2)
        self.assertAlmostEqual(s_fwd, 0.98, places=2)

        prev_d = None
        for g in range(0, 1400, 25):
            d = calc_weekday_store_stat_keep_gold_ev(g + 25.0, st_r09, strategy=store_strat) - calc_weekday_store_stat_keep_gold_ev(float(g), st_r09, strategy=store_strat)
            self.assertGreaterEqual(d, 0.0)
            if prev_d is not None:
                self.assertLessEqual(d, prev_d + 1e-6, f"前瞻曲线非凹 at g={g}: d={d} > prev={prev_d}")
            prev_d = d

        # 3) 巨款溢仓 (1150g) 自动泄洪放行 31020
        st_overflow = dict(st_r09, gold=1150)
        picked_ov = {int(x["id"]) for x in ev.extract_weekday_shop_items(st_overflow, scored_cmds=[], strategy=store_strat)}
        self.assertIn(31020, picked_ov, "巨款溢仓应自动泄洪放行 31020")

        # 4) 高 PPA (sppa>=40) / 无名雪 / 老剧本 ch5 与 calc_keep_gold_ev 严格比特一致
        st_hi_ppa = dict(st_r09, store_ppa={2: 45, 3: 45, 4: 45, 5: 45})
        st_no_nayuki = dict(st_r09, teammate_char_ids=[1045, 1011, 1041, 1030])
        st_ch5 = dict(st_r09, chapter_cfg_id=5, season_id=1)
        for st_zero in (st_hi_ppa, st_no_nayuki, st_ch5):
            self.assertEqual(
                calc_weekday_store_stat_keep_gold_ev(500.0, st_zero, strategy=store_strat),
                ev.calc_keep_gold_ev(500.0, st_zero, strategy=store_strat),
            )


class TestSundayHeavyWorkRescueAndGambleOption(unittest.TestCase):
    """2026-12-31 周日重打工 40~70 体稳药兜底真空修复 + 怪味饮料+ 动态期权（含 1041 岚山补货树）。"""

    def _make_r7_anchor_state(self, **overrides):
        base_shelf = [
            {"id": 31128, "num": 2, "price": 15, "orig_price": 45},
            {"id": 31011, "num": 2, "price": 30, "orig_price": 60},
            {"id": 30007, "num": 1, "price": 0, "orig_price": 0},
            {"id": 31060, "num": 1, "price": 10, "orig_price": 40},
            {"id": 31031, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31120, "num": 2, "price": 15, "orig_price": 45},
            {"id": 31056, "num": 1, "price": 0, "orig_price": 0},
            {"id": 31076, "num": 2, "price": 30, "orig_price": 60},
        ]
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=7,
            round=6,
            round_type=2,
            weekend_day=2,
            ps=49,
            max_ps=130,
            gold=414,
            temperature=-9,
            main_char_id=1019,
            teammate_char_ids=[1045, 1011, 1041, 1038],
            char_talents={
                1019: {101901: 7, 10191: 1, 10192: 1},
                1045: {104501: 7},
                1011: {101101: 7, 10111: 1, 10112: 1},
                1041: {104101: 7},
                1038: {103801: 7},
            },
            building_levels_by_mat={21: 3, 22: 3, 23: 0},
            building_materials={21: 5, 22: 11, 23: 24},
            store_ppa={2: 10, 3: 10, 4: 10, 5: 10},
            work_heavy_cnt=1,
            blizzard_heavy_work_cnt=1,
            item_restock_tbl={},
            store_items=base_shelf,
            gashapon_list=[],
            minigame_list=[],
        )
        st.update(overrides)
        return st

    def test_r7_49ps_arashiyama_gamble_drink_dynamic_option_beats_light_work(self):
        """复现 12_31___00_01_07_r2 R7：0★岚山 6/6 槽 + 10金怪味饮料+ 动态期权连赌≤3瓶(75.78%)远胜轻打工。"""
        strat = ev.load_strategy("store_flow")
        st = self._make_r7_anchor_state()
        wk = ev.evaluate_weekend_and_shop(st, strat)

        self.assertEqual(wk["best_act"], (8, 20))
        gwo = wk.get("gamble_work_option")
        self.assertIsNotNone(gwo)
        self.assertEqual(gwo["item_id"], 31060)
        self.assertEqual(gwo["hit_act"], (8, 20))
        self.assertEqual(gwo["miss_act"], (8, 19))
        self.assertEqual(gwo["max_gamble_bottles"], 3)
        self.assertAlmostEqual(gwo["hit_prob"], 0.7578, places=3)
        self.assertAlmostEqual(gwo["exp_burns"], 1.03, places=1)
        self.assertGreater(gwo["w1_keep_drink_ev"], 5.0)

        wl_ev = wk["act_ev_map"][(8, 19)]["total_ev"]
        wh_ev = wk["act_ev_map"][(8, 20)]["total_ev"]
        self.assertGreater(wh_ev, wl_ev + 30.0)
        self.assertIn("中➔重打工/未中➔轻打工", wk["best_compact"])

        rec_ids = [int(x["id"]) for x in (wk.get("recommended_shop_buys") or [])]
        self.assertIn(31060, rec_ids)
        self.assertEqual(rec_ids[0], 31060)

    def test_40_to_69_ps_safe_potion_rescue_vacuum_fixed_and_sub40_no_gamble_bypass(self):
        """刀 1 稳药跨 wh_ps_floor 兜底修复 40<=ps<70 真空；同时严禁 ps<40 用赌狗药绕过 40 体安全线。"""
        strat = ev.load_strategy("store_flow")
        # 1) ps=52 (52-25=27 < 45)，货架有普通稳药精力饮料(30金,+20体；52+20-25=47 >= 45)，无赌狗药
        st_safe = self._make_r7_anchor_state(
            exp_round=14,
            round=12,
            ps=52,
            gold=220,
            teammate_char_ids=[1045, 1011, 1038, 1030],  # 无岚山
            store_ppa={2: 35, 3: 35, 4: 35, 5: 35},
            store_items=[
                {"id": 31000, "num": 1, "price": 30, "orig_price": 30},  # 精力饮料 +20体
            ],
        )
        wk_safe = ev.evaluate_weekend_and_shop(st_safe, strat)
        self.assertIn((8, 20), wk_safe["act_ev_map"])
        self.assertIsNone(wk_safe.get("gamble_work_option"))
        self.assertGreater(
            wk_safe["act_ev_map"][(8, 20)]["total_ev"],
            wk_safe["act_ev_map"][(8, 19)]["total_ev"],
        )

        # 2) ps=35 < 40 且货架仅有 50% 赌狗药：严禁触发动态期权或绕过 40 体安全线放行重打工
        st_low = self._make_r7_anchor_state(
            ps=35,
            store_items=[{"id": 31060, "num": 1, "price": 10, "orig_price": 40}],
        )
        wk_low = ev.evaluate_weekend_and_shop(st_low, strat)
        self.assertIsNone(wk_low.get("gamble_work_option"))
        self.assertNotIn((8, 20), wk_low["act_ev_map"])

    def test_arashiyama_star_tiers_full_slots_and_no_arashiyama_gamble_option(self):
        """校验 0★ / 1★ / 2★ 岚山概率树、满 6/6 槽零槽损与无岚山阵容动态期权数值。"""
        strat = ev.load_strategy("store_flow")
        # 1★ 岚山（10411: 1）：首购必补 + 单品 3 次上限，连赌命中率严格高于 0★ (0.7578)
        st_1star = self._make_r7_anchor_state(
            char_talents={
                1019: {101901: 7, 10191: 1, 10192: 1},
                1045: {104501: 7},
                1011: {101101: 7, 10111: 1, 10112: 1},
                1041: {104101: 7, 10411: 1},
                1038: {103801: 7},
            }
        )
        wk_1s = ev.evaluate_weekend_and_shop(st_1star, strat)
        gwo_1s = wk_1s.get("gamble_work_option")
        self.assertIsNotNone(gwo_1s)
        self.assertGreater(gwo_1s["hit_prob"], 0.80)
        self.assertGreaterEqual(gwo_1s["max_gamble_bottles"], 3)

        # 6/6 岚山槽已用满：0 槽损、不再触发补货连赌（1 瓶 50% 命中）
        st_full = self._make_r7_anchor_state(
            item_restock_tbl={31031: 2, 31011: 2, 31076: 2},
        )
        wk_full = ev.evaluate_weekend_and_shop(st_full, strat)
        gwo_full = wk_full.get("gamble_work_option")
        self.assertIsNotNone(gwo_full)
        self.assertEqual(gwo_full["exp_burns"], 0.0)
        self.assertEqual(gwo_full["max_gamble_bottles"], 1)
        self.assertAlmostEqual(gwo_full["hit_prob"], 0.5, places=3)

        # 无岚山阵容：0 槽损、单瓶 50% 命中且依然胜过轻打工
        st_no_arashi = self._make_r7_anchor_state(
            teammate_char_ids=[1045, 1011, 1038, 1030],
            char_talents={1019: {101901: 7, 10191: 1, 10192: 1}},
        )
        wk_na = ev.evaluate_weekend_and_shop(st_no_arashi, strat)
        gwo_na = wk_na.get("gamble_work_option")
        self.assertIsNotNone(gwo_na)
        self.assertEqual(gwo_na["exp_burns"], 0.0)
        self.assertEqual(gwo_na["max_gamble_bottles"], 1)
        self.assertAlmostEqual(gwo_na["hit_prob"], 0.5, places=3)
        self.assertEqual(wk_na["best_act"], (8, 20))

    def test_ch5_and_training_flow_wh_ps_floor_zero_drift_guard(self):
        """守卫老剧本 ch5 与训练流：绝不触发怪味饮料+重打工动态期权，原高体 wh_ps_floor 护栏零漂移。"""
        train_strat = ev.load_strategy("training_flow")
        st_ch6_tr = self._make_r7_anchor_state(exp_round=14, round=12, ps=78, gold=160)
        wk_ch6_tr = ev.evaluate_weekend_and_shop(st_ch6_tr, train_strat)
        self.assertIsNone(wk_ch6_tr.get("gamble_work_option"))
        self.assertNotIn((8, 20), wk_ch6_tr["act_ev_map"])

        st_ch5_tr = self._make_r7_anchor_state(
            chapter_cfg_id=5,
            season_id=1,
            exp_round=21,
            round=16,
            ps=78,
            max_ps=140,
            gold=160,
            teammate_char_ids=[1001, 1002, 1003, 1004],
            store_items=[{"id": 1162, "num": 1, "price": 40, "orig_price": 40}],
        )
        wk_ch5_tr = ev.evaluate_weekend_and_shop(st_ch5_tr, train_strat)
        self.assertIsNone(wk_ch5_tr.get("gamble_work_option"))
        self.assertNotIn((8, 20), wk_ch5_tr["act_ev_map"])


class TestBlizzardStoreWeekdayWorkStaminaCalibration(unittest.TestCase):
    """2026-12-31 雪原商店流平时体力×周末重打工 30/40/95 三刀校准专项回归（DEC-009）。"""

    def _store_strat(self) -> dict:
        strat = ev.load_strategy("store_flow")
        strat["_focus_override"] = (None, 1.0)
        return strat

    def _make_anchor_state(self, **overrides) -> dict:
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=30,
            round=20,
            round_type=1,
            ps=0,
            ps_max=130,
            gold=819,
            temperature=-15,
            main_char_id=1019,
            teammate_char_ids=[1045, 1011, 1041, 1038],
            char_talents={1019: {10192: 1}, 1041: {}, 1011: {}, 1045: {}, 1038: {}},
            building_levels={1: 6, 2: 8, 3: 6, 4: 6},
            building_levels_by_mat={21: 6, 22: 8, 23: 6},
            building_materials={21: 9, 22: 52, 23: 30},
            store_ppa={0: 28, 1: 28, 2: 48, 3: 43, 4: 43, 5: 43},
            props={101: 1383, 102: 1299, 103: 1180, 104: 1551, 105: 1184, 106: 1850},
            prop_max={101: 2160, 102: 2613, 103: 2367, 104: 2530, 105: 2185, 106: 2544},
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "total_gold": 100, "work_level": 1, "work_cnt": 1, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 50, "total_gold": 230, "work_level": 3, "work_cnt": 5, "ps_cost": -25},
            },
            has_lamp=True,
            lamp_trammel=100,
            lamp_fired_events={"6101002", "6101004", "6101006"},
            store_items=[
                {"id": 31027, "num": 2, "price": 30, "orig_price": 60},
                {"id": 31019, "num": 2, "price": 30, "orig_price": 60},
                {"id": 31039, "num": 2, "price": 30, "orig_price": 60},
                {"id": 31020, "num": 2, "price": 70, "orig_price": 100},
                {"id": 31049, "num": 1, "price": 40, "orig_price": 70},
                {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
            ],
        )
        st.update(overrides)
        return st

    def test_anchor1_r30_prebuy_rejects_zero_fail_shield_and_prefers_rest(self):
        """锚点①：12_31 R30 买前 0体 819金 40金神之庇佑 + 0★岚山6槽，拒绝提前清仓买无敌，直接主推休息。"""
        strat = self._store_strat()
        st = self._make_anchor_state(exp_round=30, round=20, ps=0, gold=819)
        cmds = [
            _make_cmd(4, gains={104: 60, 102: 26}, ps=-21, fail_rate=95, mate_ids=[1045], mate_count=1, rainbow_count=1, currency_tbl={21: 22}),
            _make_cmd(3, gains={103: 32, 101: 14}, ps=-27, fail_rate=100, mate_ids=[1038, 1041], mate_count=2, preview_temperature=4, currency_tbl={22: 26}),
            _make_cmd(6, gains={106: 26, 104: 12}, ps=5, fail_rate=55),
        ]
        scored = ev.score_training_turn(st, cmds, strategy=strat)
        self.assertEqual(scored[0]["idx"], 0, f"R30 买前 0 体应主推休息而非强训: {[(x['idx'], x['score']) for x in scored]}")
        zf = ev.eval_weekday_zero_fail_advice(st, st["store_items"], scored, strategy=strat)
        self.assertIsNone(zf, f"R30 买前应拒绝清仓买 40 金神之庇佑: {zf}")

    def test_anchor2_r33_friday_rest_beats_risky_iq_with_dual_work_gap(self):
        """锚点②：12_31 R33 周五 16体 营舍Lv7 16%失败率6号意识，休息稳胜6号意识且拆解含『保周末双打工体』。"""
        strat = self._store_strat()
        st = self._make_anchor_state(
            exp_round=33,
            round=23,
            ps=16,
            gold=359,
            temperature=-11,
            building_levels={1: 6, 2: 8, 3: 7, 4: 6},
            building_levels_by_mat={21: 7, 22: 8, 23: 6},
            building_materials={21: 43, 22: 52, 23: 30},
            store_items=[
                {"id": 31039, "num": 1, "price": 30, "orig_price": 60},
                {"id": 31027, "num": 1, "price": 30, "orig_price": 60},
                {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
            ],
        )
        cmds = [
            _make_cmd(6, gains={106: 62, 104: 25}, ps=5, fail_rate=16, mate_ids=[1041], mate_count=1, rainbow_count=1, preview_temperature=3, currency_tbl={21: 24}),
            _make_cmd(2, gains={102: 20, 106: 9}, ps=-18, fail_rate=68, has_xiaodeng=True, preview_temperature=3, currency_tbl={21: 20}),
        ]
        scored = ev.score_training_turn(st, cmds, strategy=strat)
        by_idx = {x["idx"]: x for x in scored}
        self.assertEqual(scored[0]["idx"], 0, f"R33 周五 16 体应主推休息保双打工: {[(x['idx'], x['score']) for x in scored]}")
        self.assertGreater(by_idx[0]["score"], by_idx[6]["score"] + 10.0)
        self.assertIn("保周末双打工体", by_idx[6]["reasons"])

    def test_anchor3_story_stamina_r23_r30_flip_and_r19_control(self):
        """锚点③：R23 薪火100熟(+70体>+50金)、R30 名雪许愿(+40体>+50金)翻正；R19 75体含20金稳药(+50金>=+70体)零误翻。"""
        strat = self._store_strat()
        edb = {
            "6101006": {
                "name": "薪火之灯-100熟练度",
                "branches": {
                    "1": {"count": 1, "ps": 0, "coins": 0, "props": {}, "max_props": {}, "random_max_prop": 100},
                    "2": {"count": 7, "ps": 70, "coins": 0, "props": {}, "max_props": {}},
                    "3": {"count": 2, "ps": 0, "coins": 50, "props": {}, "max_props": {}},
                },
            },
            "6101004": {
                "name": "薪火之灯-70熟练度",
                "branches": {
                    "1": {"count": 1, "ps": 0, "coins": 0, "props": {}, "max_props": {}, "random_max_prop": 100},
                    "2": {"count": 7, "ps": 70, "coins": 0, "props": {}, "max_props": {}},
                    "3": {"count": 2, "ps": 0, "coins": 50, "props": {}, "max_props": {}},
                },
            },
            "81077": {
                "name": "名雪纱夜许愿事件",
                "branches": {
                    "1": {"count": 1, "ps": 0, "coins": 0, "props": {104: 20, 106: 20}, "max_props": {}},
                    "2": {"count": 2, "ps": 40, "coins": 0, "props": {}, "max_props": {}},
                    "3": {"count": 3, "ps": 0, "coins": 50, "props": {}, "max_props": {}},
                },
            },
        }
        # R23 (W4 Tue ps=66): +70体 > +50金
        st_r23 = self._make_anchor_state(
            exp_round=23, round=16, ps=66, gold=754,
            building_levels_by_mat={21: 4, 22: 8, 23: 5},
            store_items=[{"id": 31027, "num": 2, "price": 30, "orig_price": 60}],
        )
        ev_r23 = ev.evaluate_story_event("6101006", "薪火之灯-100熟练度", st_r23, strat, edb)
        opts_23 = {o["b_idx"]: o["ev"] for o in ev_r23["scored_options"]}
        self.assertGreater(opts_23["2"], opts_23["3"], f"R23 66体应选 +70体 而非 +50金: {opts_23}")

        # R30 (W5 Tue ps=0): +40体 > +50金
        st_r30 = self._make_anchor_state(exp_round=30, round=20, ps=0, gold=359)
        ev_r30 = ev.evaluate_story_event("81077", "名雪纱夜许愿事件", st_r30, strat, edb)
        opts_30 = {o["b_idx"]: o["ev"] for o in ev_r30["scored_options"]}
        self.assertGreater(opts_30["2"], opts_30["3"], f"R30 0体应选 +40体 而非 +50金: {opts_30}")

        # R19 (W3 Fri ps=75, 营舍Lv4+20, 货架含 20金精力饮料+): +50金 >= +70体 不误翻
        st_r19 = self._make_anchor_state(
            exp_round=19, round=14, ps=75, gold=635,
            building_levels_by_mat={21: 4, 22: 7, 23: 4},
            store_items=[
                {"id": 31001, "num": 1, "price": 20, "orig_price": 50},
                {"id": 31031, "num": 2, "price": 30, "orig_price": 60},
            ],
        )
        ev_r19 = ev.evaluate_story_event("6101004", "薪火之灯-70熟练度", st_r19, strat, edb)
        opts_19 = {o["b_idx"]: o["ev"] for o in ev_r19["scored_options"]}
        self.assertGreaterEqual(opts_19["3"], opts_19["2"], f"R19 75体高体控制组不应误翻为 +70体: {opts_19}")

    def test_invariants_monotonicity_deurgent_w2_refresh_full_ps_and_zero_drift(self):
        """物理不变量与边界护栏：单调性、去急招2×、W2 R8/R9刷店隔离、满体130防误翻、600007回体偏移、零漂移门禁。"""
        strat = self._store_strat()
        # 1) sat_phi(p) 全域 0..130 严格单调不减（覆盖无药 / 付费药 / 白神免费药 / 岚山占槽药）
        shelves = [
            [],
            [{"id": 31001, "num": 1, "price": 20, "orig_price": 50}],
            [{"id": 30049, "num": 1, "price": 0, "orig_price": 0}, {"id": 31000, "num": 2, "price": 0, "orig_price": 30}],
            [{"id": 31001, "num": 2, "price": 20, "orig_price": 50}, {"id": 31027, "num": 2, "price": 30, "orig_price": 60}],
        ]
        for shelf in shelves:
            st_m = self._make_anchor_state(exp_round=33, round=23, ps=50, gold=500, store_items=shelf)
            prof = ev.calc_blizzard_heavy_work_weekend_step_profile(st_m, strategy=strat)
            self.assertTrue(prof["active"])
            vals = [prof["sat_phi"](p) for p in range(131)]
            for p in range(130):
                self.assertLessEqual(vals[p], vals[p + 1] + 1e-9, f"sat_phi 非单调 p={p}: {vals[p]} > {vals[p + 1]}")

        # 2) 去急招防爆：base_gold=360(急招2×) 与 base_gold=180 严格一致
        st_norm = self._make_anchor_state(exp_round=33, round=23, store_items=[])
        st_urg = self._make_anchor_state(
            exp_round=33,
            round=23,
            store_items=[],
            work_base_salaries={
                104: {"base_gold": 160, "tips_gold": 20, "total_gold": 180, "work_level": 1, "work_cnt": 1, "ps_cost": 0},
                105: {"base_gold": 360, "tips_gold": 50, "total_gold": 410, "work_level": 3, "work_cnt": 5, "ps_cost": -25},
            },
        )
        p_norm = ev.calc_blizzard_heavy_work_weekend_step_profile(st_norm, strategy=strat)
        p_urg = ev.calc_blizzard_heavy_work_weekend_step_profile(st_urg, strategy=strat)
        self.assertAlmostEqual(p_norm["g1"], p_urg["g1"], places=2)
        self.assertAlmostEqual(p_norm["g2"], p_urg["g2"], places=2)
        self.assertAlmostEqual(p_norm["phi_max"], p_urg["phi_max"], places=2)

        # 3) W2 R8/R9 刷店隔离：R9 货架有白神免费药时不压平 W2 周末 phi_gap 与平日 delta
        st_r9_empty = self._make_anchor_state(exp_round=9, round=7, ps=40, store_items=[])
        st_r9_pot = self._make_anchor_state(
            exp_round=9, round=7, ps=40,
            store_items=[{"id": 30049, "num": 1, "price": 0, "orig_price": 0}],
        )
        p_r9_e = ev.calc_blizzard_heavy_work_weekend_step_profile(st_r9_empty, strategy=strat)
        p_r9_p = ev.calc_blizzard_heavy_work_weekend_step_profile(st_r9_pot, strategy=strat)
        self.assertFalse(p_r9_p["shelf_persists"])
        self.assertAlmostEqual(p_r9_e["phi_gap"], p_r9_p["phi_gap"], places=2)
        self.assertEqual(
            ev.calc_blizzard_weekday_work_ps_potential_delta(40, 80, st_r9_empty, strategy=strat, profile=p_r9_e),
            ev.calc_blizzard_weekday_work_ps_potential_delta(40, 80, st_r9_pot, strategy=strat, profile=p_r9_p),
        )

        # 4) 满体护栏：W1 R1 / W4 R24 ps=130 扣 22 体 (130->108) 零打工势能扣分，不误翻 6 号意识
        for er_full in (1, 24):
            st_full = self._make_anchor_state(exp_round=er_full, round=1 if er_full == 1 else 17, ps=130, store_items=[])
            d_full = ev.calc_blizzard_weekday_work_ps_potential_delta(130, 108, st_full, strategy=strat)
            self.assertEqual(d_full, 0.0, f"R{er_full} 满体 130->108 不得产生打工势能扣分: {d_full}")

        # 5) 600007 每晚持续回体 (+25/晚) 准确平移周五/周六门槛
        st_regen = self._make_anchor_state(
            exp_round=33, round=23, active_states={600007}, state_rounds={600007: 2}, store_items=[]
        )
        p_regen = ev.calc_blizzard_heavy_work_weekend_step_profile(st_regen, strategy=strat)
        self.assertEqual((p_regen["t_deer"], p_regen["t_sat"], p_regen["t_dual"]), (5, 15, 45))

        # 6) 零漂移守卫：ch5 / training_flow / gacha_flow / minigame_flow / R43+ 决赛周 / 周末 严格 inactive
        st_ch5 = self._make_anchor_state(chapter_cfg_id=5, season_id=1, exp_round=33)
        self.assertFalse(ev.calc_blizzard_heavy_work_weekend_step_profile(st_ch5, strategy=strat)["active"])
        for flow in ("training_flow", "gacha_flow", "minigame_flow"):
            st_ok = self._make_anchor_state(exp_round=33)
            self.assertFalse(ev.calc_blizzard_heavy_work_weekend_step_profile(st_ok, strategy=ev.load_strategy(flow))["active"])
        for er_fin in (43, 44, 46):
            st_fin = self._make_anchor_state(exp_round=er_fin)
            self.assertFalse(ev.calc_blizzard_heavy_work_weekend_step_profile(st_fin, strategy=strat)["active"])
        st_ch7_w6 = self._make_anchor_state(chapter_cfg_id=7, exp_round=36)
        self.assertFalse(ev.calc_blizzard_heavy_work_weekend_step_profile(st_ch7_w6, strategy=strat)["active"])
        st_wk = self._make_anchor_state(exp_round=34, round_type=2)
        self.assertFalse(ev.calc_blizzard_heavy_work_weekend_step_profile(st_wk, strategy=strat)["active"])

    def test_adversarial_205_shield_int_salary_r40_fri_and_thu_fri_potion_bridge(self):
        """对抗找茬回归：205 无敌期周一~周四禁虚抬休息、R40 周五 205 不削 s1、整数薪资防崩、20金稳药周四→周五平滑衔接与 377 到期防假免费。"""
        strat = self._store_strat()

        # 1) R30 买后已挂 3 天 205 无敌 (ps=0)：周一~周四 work_ps delta 必须归零，4号体能彩圈稳压休息
        st_r30_post = self._make_anchor_state(
            exp_round=30,
            round=20,
            ps=0,
            gold=359,
            active_states={205},
            state_rounds={205: 3},
            store_items=[],
        )
        self.assertEqual(
            ev.calc_blizzard_weekday_work_ps_potential_delta(0, 75, st_r30_post, strategy=strat),
            0.0,
        )
        cmds_r30_post = [
            _make_cmd(4, gains={104: 60, 102: 26}, ps=-21, fail_rate=0, mate_ids=[1045], mate_count=1, rainbow_count=1, currency_tbl={21: 22}),
            _make_cmd(6, gains={106: 26, 104: 12}, ps=5, fail_rate=0),
        ]
        sc_r30_post = ev.score_training_turn(st_r30_post, cmds_r30_post, strategy=strat)
        by_idx_30 = {x["idx"]: x for x in sc_r30_post}
        self.assertEqual(sc_r30_post[0]["idx"], 4, f"挂 3 天无敌时 0% 失败彩圈必须稳压休息: {[(x['idx'], x['score']) for x in sc_r30_post]}")
        self.assertGreater(by_idx_30[4]["score"], by_idx_30[0]["score"] + 20.0)

        # 2) ch6 W6 雪灯祭周五 (exp_r=40) 挂 205 无敌：不削平 s1（无敌不豁免 W6 周末重打工体力线）
        st_r40_205 = self._make_anchor_state(
            exp_round=40, round=28, ps=20, active_states={205}, state_rounds={205: 2}, store_items=[]
        )
        st_r40_plain = self._make_anchor_state(exp_round=40, round=28, ps=20, store_items=[])
        c_r40_205 = ev.resolve_stamina_potential_curve(st_r40_205, is_weekend=False, strategy=strat)
        c_r40_plain = ev.resolve_stamina_potential_curve(st_r40_plain, is_weekend=False, strategy=strat)
        self.assertAlmostEqual(c_r40_205["s1"], c_r40_plain["s1"], places=2)

        # 3) work_base_salaries 整数简化格式 {104: 80, 105: 130} 不崩溃且正确识别
        st_int_sal = self._make_anchor_state(
            exp_round=33, round=23, work_base_salaries={104: 80, 105: 130}, store_items=[]
        )
        p_int = ev.calc_blizzard_heavy_work_weekend_step_profile(st_int_sal, strategy=strat)
        self.assertTrue(p_int["active"])
        self.assertGreater(p_int["g1"], 0.0)

        # 4) 周四 R32 货架有高性价比 20 金 +40 体稳药 (无岚山) 时平滑压低周四蓄力斜率，衔接周五上包络
        st_thu_empty = self._make_anchor_state(
            exp_round=32, round=22, ps=50, gold=500, teammate_char_ids=[1045, 1011, 1038, 1030], store_items=[]
        )
        st_thu_20g = dict(st_thu_empty, store_items=[{"id": 31001, "num": 2, "price": 20, "orig_price": 50}])
        d_thu_empty = abs(ev.calc_blizzard_weekday_work_ps_potential_delta(50, 28, st_thu_empty, strategy=strat))
        d_thu_20g = abs(ev.calc_blizzard_weekday_work_ps_potential_delta(50, 28, st_thu_20g, strategy=strat))
        self.assertLess(d_thu_20g, d_thu_empty - 1.5, f"20金+40体稳药应平滑缓冲周四斜率: {d_thu_20g} vs {d_thu_empty}")

        # 5) 买单期 377 在到达周末前即到期（周三 rem=1），周末台阶不把 30 金药误算作 0 金免费
        st_377_exp = self._make_anchor_state(
            exp_round=31,
            round=21,
            ps=50,
            gold=20,  # 仅 20 金买不起原价 30 金药
            teammate_char_ids=[1045, 1011, 1038, 1030],
            active_states={377},
            state_rounds={377: 1},
            store_items=[{"id": 31000, "num": 2, "price": 0, "orig_price": 30}],
        )
        p_377 = ev.calc_blizzard_heavy_work_weekend_step_profile(st_377_exp, strategy=strat)
        self.assertAlmostEqual(p_377["sat_phi"](40), p_377["v_sat"], places=2)
        self.assertLess(p_377["sat_phi"](40), p_377["v_dual"] - 10.0)


class TestCh6StoreW46OverflowAndSatStacking(unittest.TestCase):
    """2026-12-31 雪原大师 ch6 商店流 W4~W6 溢金爆仓修复（周六补助叠加 + 150 级附加赛奖金 + 满仓线校准 + DEC-007 门槛收紧）。"""

    def _store_strat(self):
        return ev.load_strategy("store_flow")

    def _make_w6_anchor_state(self, **overrides):
        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=42,
            round=29,
            round_type=2,
            weekend_day=2,
            ps=130,
            max_ps=130,
            gold=1013,
            temperature=-3,
            witch_burst=True,
            active_states={9903300},
            season_enhance_total_lv=180,
            main_char_id=1017,
            teammate_char_ids=[1045, 1011, 1019, 1041],
            char_talents={
                1045: {104501: 7},
                1011: {101101: 7, 10111: 1, 10112: 1},
                1019: {101901: 7, 10191: 1, 10192: 1},
                1041: {104101: 7},
            },
            props={101: 2182, 102: 1501, 103: 1331, 104: 1380, 105: 1470, 106: 1988},
            prop_max={101: 3272, 102: 2477, 103: 2460, 104: 2500, 105: 2379, 106: 3378},
            building_levels={1: 7, 2: 11, 3: 8, 4: 8},
            building_levels_by_mat={21: 7, 22: 11, 23: 8},
            store_ppa={0: 71, 1: 71, 2: 103, 3: 103, 4: 103, 5: 103},
            minigame_ppa={0: 81, 1: 81, 2: 111, 3: 111, 4: 111, 5: 111},
            gashapon_ppa={0: 81, 1: 81, 2: 111, 3: 111, 4: 111, 5: 111},
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "total_gold": 100, "work_level": 1, "work_cnt": 1, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 50, "total_gold": 230, "work_level": 3, "work_cnt": 8, "ps_cost": -25},
            },
            note_egg_seen=True,
            store_items=[],
            minigame_list=[
                {"idx": 1, "game_id": 4, "price": 60, "mates": 0},
                {"idx": 2, "game_id": 101, "price": 80, "mates": 0},
            ],
            gashapon_list=[],
        )
        st.update(overrides)
        return st

    def test_passive_sat_allowance_multi_state_stacking_and_ch5_zero_drift(self):
        """周六补助不同 ID 独立叠加（实锤 [323,492]+餐车30=220、[322,323]+餐车30=150），单状态与 ch5 零漂移。"""
        tr = _base_strategy()
        st_323_492 = _make_blizzard_state(
            chapter_cfg_id=6,
            active_states={323, 492},
            building_levels_by_mat={21: 3, 22: 3, 23: 3},
        )
        st_322_323 = _make_blizzard_state(
            chapter_cfg_id=6,
            active_states={322, 323},
            building_levels_by_mat={21: 3, 22: 3, 23: 3},
        )
        self.assertEqual(ev._get_passive_sat_allowance(st_323_492, strategy=tr), 220.0)
        self.assertEqual(ev._get_passive_sat_allowance(st_322_323, strategy=tr), 150.0)
        # 单状态与老剧本 ch5 精确等价
        for sid, val in ((502, 140.0), (324, 120.0), (492, 110.0), (323, 80.0), (322, 40.0)):
            st_ch5 = {"chapter_cfg_id": 5, "season_id": 1, "active_states": {sid}}
            self.assertEqual(ev._get_passive_sat_allowance(st_ch5, strategy=tr), val)

    def test_ch6_playoff_150_enhance_bonus_w6_w7_and_ch5_zero_drift(self):
        """强化 >=150 级附加赛 R45/R47 各 +40g（W6 扣 290+sat、W7 剩余赛按 110g），<150 与 ch5 保持 210/70g。"""
        strat = self._store_strat()
        st_lo = self._make_w6_anchor_state(season_enhance_total_lv=120, exp_round=42)
        st_hi = self._make_w6_anchor_state(season_enhance_total_lv=180, exp_round=42)
        # 强化 >=150 级使 W6 满仓线左移 80g，在 900->1000g 区间边际显著更低，且 precomp 比特一致
        d_lo = ev.calc_keep_gold_ev(1000.0, st_lo, strategy=strat) - ev.calc_keep_gold_ev(900.0, st_lo, strategy=strat)
        d_hi = ev.calc_keep_gold_ev(1000.0, st_hi, strategy=strat) - ev.calc_keep_gold_ev(900.0, st_hi, strategy=strat)
        self.assertLess(d_hi, d_lo - 20.0, f"强化>=150应左移W6满仓线80g: d_hi={d_hi} vs d_lo={d_lo}")
        pre_hi = ev._build_keep_gold_precomp(st_hi, strategy=strat)
        self.assertEqual(
            ev.calc_keep_gold_ev(950.0, st_hi, strategy=strat),
            ev.calc_keep_gold_ev(950.0, st_hi, strategy=strat, _precomp=pre_hi),
        )
        # W7 R46 (仅剩 R47 一场附加赛)：强化 >=150 级多扣 40g，左移 W7 终店满仓线
        st_w7_lo = self._make_w6_anchor_state(season_enhance_total_lv=120, exp_round=46, round=31, round_type=1, witch_burst=False, active_states=set())
        st_w7_hi = self._make_w6_anchor_state(season_enhance_total_lv=180, exp_round=46, round=31, round_type=1, witch_burst=False, active_states=set())
        v_w7_lo = ev.calc_keep_gold_ev(700.0, st_w7_lo, strategy=strat)
        v_w7_hi = ev.calc_keep_gold_ev(700.0, st_w7_hi, strategy=strat)
        self.assertLess(v_w7_hi, v_w7_lo)
        # 老剧本 ch5 严禁触发强化附加赛奖金
        st_ch5_lo = {"chapter_cfg_id": 5, "season_id": 1, "exp_round": 42, "season_enhance_total_lv": 0, "active_states": set()}
        st_ch5_hi = {"chapter_cfg_id": 5, "season_id": 1, "exp_round": 42, "season_enhance_total_lv": 200, "active_states": set()}
        self.assertEqual(
            ev.calc_keep_gold_ev(600.0, st_ch5_lo, strategy=strat),
            ev.calc_keep_gold_ev(600.0, st_ch5_hi, strategy=strat),
        )

    def test_anchor_r42_overflow_flips_to_minigame_and_low_gold_keeps_heavy_work(self):
        """锚点冻结：R42 1013g 溢金切回高加成街机；450g/667g 低金局稳守重打工不误切。"""
        strat = self._store_strat()
        # 1) R42 1013g 溢金局：高加成普通街机 (80g, 建筑+111%) 稳压重打工
        st_r42_ov = self._make_w6_anchor_state(
            gold=1013,
            minigame_list=[{"idx": 1, "game_id": 2, "price": 80, "mates": 0}],
        )
        adv_ov = ev.evaluate_weekend_and_shop(st_r42_ov, strat)
        self.assertIn("街机", adv_ov["headline"], f"R42 1013g 应泄洪打街机: {adv_ov['headline']}")
        self.assertGreater(
            adv_ov["act_ev_map"][(11, 106)]["total_ev"],
            adv_ov["act_ev_map"][(10, 105)]["total_ev"] + 30.0,
        )
        # 2) 低金保护守卫：450g 与 667g（对应 12_31_r2 终局仅余 6g 红线）仍优先重打工保 W7 弹药
        for g_low in (450, 667):
            st_low = dict(st_r42_ov, gold=g_low)
            adv_low = ev.evaluate_weekend_and_shop(st_low, strat)
            self.assertIn("重打工", adv_low["headline"], f"R42 {g_low}g 低金局应保重打工: {adv_low['headline']}")
            self.assertGreater(
                adv_low["act_ev_map"][(10, 105)]["total_ev"],
                adv_low["act_ev_map"][(11, 106)]["total_ev"] + 40.0,
            )

    def test_r09_dec007_threshold_tightened_to_sppa_lt_20(self):
        """刀 3 回归：R09 餐车达 Lv.6 (sppa_b2=20) 不再误抬前瞻斜率，Lv.4 (sppa_b2=15) 仍正常启用。"""
        from ev.keep_gold import calc_weekday_store_stat_keep_gold_ev

        strat = self._store_strat()
        st_lv4 = self._make_w6_anchor_state(
            exp_round=9, round=7, round_type=1, gold=542, ps=90,
            witch_burst=False, active_states=set(),
            building_levels_by_mat={21: 3, 22: 4, 23: 4},
            store_ppa={2: 15, 3: 10, 4: 10, 5: 10},
        )
        st_lv6 = dict(st_lv4, building_levels_by_mat={21: 3, 22: 6, 23: 4}, store_ppa={2: 20, 3: 20, 4: 20, 5: 20})
        self.assertGreater(
            calc_weekday_store_stat_keep_gold_ev(500.0, st_lv4, strategy=strat),
            ev.calc_keep_gold_ev(500.0, st_lv4, strategy=strat) + 10.0,
        )
        self.assertEqual(
            calc_weekday_store_stat_keep_gold_ev(500.0, st_lv6, strategy=strat),
            ev.calc_keep_gold_ev(500.0, st_lv6, strategy=strat),
        )

    def test_ch6_store_cross_week_monotone_and_strict_concavity_full_grid(self):
        """全网格不变量：无/0★/1★/2★名雪 × 有/无岚山 × enh<150/>=150 × 单/多周六补助下 W1<=W3<=W4<=W5>=W6 且严格凹。"""
        strat = self._store_strat()
        nayuki_cfgs = [
            ([1045, 1011, 1038, 1030], {}),
            ([1045, 1011, 1019, 1030], {1019: {101901: 7}}),
            ([1045, 1011, 1019, 1030], {1019: {101901: 7, 10191: 1}}),
            ([1045, 1011, 1019, 1030], {1019: {101901: 7, 10191: 1, 10192: 1}}),
        ]
        for base_tm, ct in nayuki_cfgs:
            for has_ar in (True, False):
                tm = (base_tm[:-1] + [1041]) if has_ar else base_tm
                for enh_lv in (100, 180):
                    for sat_st in (set(), {322, 323}, {323, 492}):
                        st_common = self._make_w6_anchor_state(
                            teammate_char_ids=tm,
                            char_talents=ct,
                            season_enhance_total_lv=enh_lv,
                            active_states=set(sat_st),
                            witch_burst=False,
                            store_ppa={k: 45 for k in range(6)},
                            building_levels_by_mat={21: 6, 22: 8, 23: 6},
                        )
                        sts = {
                            1: dict(st_common, exp_round=7, round=5),
                            3: dict(st_common, exp_round=21, round=15),
                            4: dict(st_common, exp_round=28, round=19),
                            5: dict(st_common, exp_round=35, round=24),
                            6: dict(st_common, exp_round=42, round=29, witch_burst=True, active_states=set(sat_st) | {9903300}, store_ppa={k: 75 for k in range(6)}),
                        }
                        prev_d = {w: None for w in sts}
                        for g in range(0, 1400, 50):
                            ds = {}
                            for w, stw in sts.items():
                                d = ev.calc_keep_gold_ev(g + 50.0, stw, strategy=strat) - ev.calc_keep_gold_ev(float(g), stw, strategy=strat)
                                self.assertGreaterEqual(d, -1e-6)
                                if prev_d[w] is not None:
                                    self.assertLessEqual(d, prev_d[w] + 1e-4, f"非凹 w={w} g={g} enh={enh_lv} sat={sat_st}")
                                prev_d[w] = d
                                ds[w] = d
                            self.assertLessEqual(ds[1], ds[3] + 1e-4)
                            self.assertLessEqual(ds[3], ds[4] + 1e-4)
                            self.assertLessEqual(ds[4], ds[5] + 1e-4)
                            self.assertGreaterEqual(ds[5] + 1e-4, ds[6], f"W5<W6 倒挂 g={g} has_ar={has_ar} enh={enh_lv} sat={sat_st}")

    def test_upgraded_blizzard_gift_ids_31227_31231_and_milestones(self):
        """Issue #67：强化Ⅰ档 31227/31228/31229/31231 实机零误差计价与 shop_advice 里程碑去重/切换。"""
        strat = ev._get_default_strategy()
        # 1) 12/31 实机样本零误差验真（无降旗、无羽田升阶）
        # 31227: base=30, ppa[2]=20%, eff66=5%, pre=658 -> 30+1+6=37
        st_31227 = _make_blizzard_state(
            chapter_cfg_id=6,
            props={k: 658 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            store_ppa={2: 20, 3: 20, 4: 20},
            store_extra_effect_pct=5,
        )
        self.assertAlmostEqual(ev.calc_shop_stat_item_ev(31227, st_31227, strat)["real_gain"], 37, places=3)
        # 31228: base=45, ppa[3]=20%(桶2=25%), eff66=5%, pre=706 -> 45+2+9=56 (若误走桶2得58)
        st_31228 = _make_blizzard_state(
            chapter_cfg_id=6,
            props={k: 706 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            store_ppa={2: 25, 3: 20, 4: 20},
            store_extra_effect_pct=5,
        )
        self.assertAlmostEqual(ev.calc_shop_stat_item_ev(31228, st_31228, strat)["real_gain"], 56, places=3)
        # 31231: base=60, ppa[4]=61%, eff66=12+5=17%, pre=1423>=1200 -> (60+10+36)//2=53
        st_31231 = _make_blizzard_state(
            chapter_cfg_id=6,
            props={k: 1423 for k in range(101, 107)},
            prop_max={k: 2500 for k in range(101, 107)},
            store_ppa={2: 61, 3: 61, 4: 61},
            store_extra_effect_pct=17,
        )
        self.assertAlmostEqual(ev.calc_shop_stat_item_ev(31231, st_31231, strat)["real_gain"], 53, places=3)
        # 31229: base=60, ppa[4]=20%(桶2=25%), eff66=5%, pre=1387>=1200 -> (60+3+12)//2=37 (若误走桶2得39)
        st_31229 = _make_blizzard_state(
            chapter_cfg_id=6,
            props={k: 1387 for k in range(101, 107)},
            prop_max={k: 2500 for k in range(101, 107)},
            store_ppa={2: 25, 3: 20, 4: 20},
            store_extra_effect_pct=5,
        )
        self.assertAlmostEqual(ev.calc_shop_stat_item_ev(31229, st_31229, strat)["real_gain"], 37, places=3)

        # 2) shop_advice 终局凑单里程碑：total_lv>=190 识别「豪华补给箱」31229，且货架已在售 31229 时不重复计跳档
        st_ms_trig = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=48,
            round=33,
            round_type=2,
            gold=500,
            normal_store_buy_cnt=29,
            season_enhance_total_lv=197,
            props={k: 900 for k in range(101, 107)},
            prop_max={k: 2200 for k in range(101, 107)},
            store_ppa={2: 20, 3: 20, 4: 20},
            store_items=[{"id": 31023, "num": 1, "price": 50, "orig_price": 50}],
        )
        res_trig = ev.plan_final_match_shop_clearance(st_ms_trig, strategy=strat)
        self.assertIn("豪华补给箱", res_trig.get("gift_triggered") or [])
        st_ms_on_shelf = dict(
            st_ms_trig,
            store_items=[
                {"id": 31023, "num": 1, "price": 50, "orig_price": 50},
                {"id": 31229, "num": 1, "price": 0, "orig_price": 0},
            ],
        )
        res_shelf = ev.plan_final_match_shop_clearance(st_ms_on_shelf, strategy=strat)
        self.assertEqual(res_shelf.get("gift_triggered") or [], [])

    def test_blizzard_200_enhance_onsen_r25_full_team_ev_and_zero_drift(self):
        """Issue #69：雪原 200 级口哨·温泉周四(R25)全员上阵留体/留药钱闭式建模与 <200/ch5 严格零漂移。"""
        import edu_state_machine as esm
        from ev.blizzard import calc_blizzard_temperature_ev
        from ev.primitives import get_blizzard_onsen_r25_ps_req, has_blizzard_onsen_r25_full_team
        from ev.stamina import (
            calc_stamina_potential,
            calc_weekday_shop_potion_reserve,
            get_upcoming_schedule_context,
        )
        from ev.training import score_training_turn
        from ev.weekday_shop import eval_weekday_stamina_potion_advice

        # 1) 状态机反推解码：200 级里程碑 ID 9957036 独立兜底 >=200，Issue #69 6 槽精确解码 207
        st_ms = esm.make_initial_state()
        esm.update_state_from_token(
            st_ms,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  chapter_cfg_id = 6,\n"
            "  edu_common_effect_info = {\n"
            "    [1] = {effect_cfg_id = 9957036,source_data = {source_id = 0,source_type = 4}}\n"
            "  }\n}\n",
        )
        self.assertGreaterEqual(int(st_ms.get("season_enhance_total_lv_inferred") or 0), 200)

        st_69 = esm.make_initial_state()
        esm.update_state_from_token(
            st_69,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  chapter_cfg_id = 6,\n"
            "  edu_common_effect_info = {\n"
            "    [1] = {effect_cfg_id = 9958039,source_data = {source_id = 30,source_type = 4}},\n"
            "    [2] = {effect_cfg_id = 9958139,source_data = {source_id = 31,source_type = 4}},\n"
            "    [3] = {effect_cfg_id = 9958239,source_data = {source_id = 32,source_type = 4}},\n"
            "    [4] = {effect_cfg_id = 9958330,source_data = {source_id = 33,source_type = 4}},\n"
            "    [5] = {effect_cfg_id = 9958420,source_data = {source_id = 34,source_type = 4}},\n"
            "    [6] = {effect_cfg_id = 9958510,source_data = {source_id = 35,source_type = 4}}\n"
            "  }\n}\n",
        )
        self.assertEqual(st_69.get("season_enhance_total_lv_inferred"), 207)

        # 2) 门禁隔离：ch5 / 未观测 / <200 严格关闭；ch6 & ch7 >=200 开启
        self.assertFalse(has_blizzard_onsen_r25_full_team({"chapter_cfg_id": 5, "season_enhance_total_lv": 300}))
        self.assertFalse(has_blizzard_onsen_r25_full_team({"chapter_cfg_id": 6}))
        self.assertFalse(has_blizzard_onsen_r25_full_team({"chapter_cfg_id": 6, "season_enhance_total_lv": 197}))
        self.assertTrue(has_blizzard_onsen_r25_full_team({"chapter_cfg_id": 6, "season_enhance_total_lv": 200}))
        self.assertTrue(has_blizzard_onsen_r25_full_team({"chapter_cfg_id": 7, "season_enhance_total_lv_inferred": 207}))

        # 3) 耗体与安全进场线：3★灯 45/60，无灯或低星灯 45/70，牛奶覆盖 25/40(3★) 或 25/50(无灯)
        self.assertEqual(
            get_blizzard_onsen_r25_ps_req({"chapter_cfg_id": 6, "exp_round": 24, "has_lamp": True, "supactor_cfg_ids": [11010]}),
            (45, 60),
        )
        self.assertEqual(
            get_blizzard_onsen_r25_ps_req({"chapter_cfg_id": 6, "exp_round": 24, "has_lamp": False}),
            (45, 70),
        )
        self.assertEqual(
            get_blizzard_onsen_r25_ps_req({
                "chapter_cfg_id": 6, "exp_round": 24, "has_lamp": True, "supactor_cfg_ids": [11010],
                "active_states": {303}, "state_rounds": {303: 2},
            }),
            (25, 40),
        )

        # 4) Issue #69 R24 实机对照：ps=81, gold=92（无体力药、买不起 100 金神之庇佑+），中等 -42 训在 enh=207 下让位给保 R25 选项
        def _mk_cmd(idx, gains, ps_d, sup_c=0, mate_c=0, cur_t=None):
            return {
                "idx": idx,
                "gains": gains,
                "total_stat_gain": sum(gains.values()),
                "ps": ps_d,
                "fail_rate": 0,
                "sup_count": sup_c,
                "gold_count": 0,
                "rainbow_count": 0,
                "mate_count": mate_c,
                "is_manager": False,
                "sup_ids": [],
                "teammates": [],
                "currency_tbl": cur_t or {},
                "npc_currency_tbl": {},
            }

        cmds_r24 = [
            _mk_cmd(1, {101: 30, 105: 12}, -28, cur_t={22: 24}),
            _mk_cmd(2, {102: 40, 106: 16}, -42, sup_c=1, mate_c=2, cur_t={21: 26}),
            _mk_cmd(6, {106: 25, 104: 12}, 6, cur_t={23: 24}),
        ]
        base_r24 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=24,
            round=19,
            round_type=1,
            ps=81,
            gold=92,
            temperature=-1,
            has_lamp=True,
            lamp_fired_events=[6101002, 6101004, 6101006],
            supactor_cfg_ids=[11010, 32003, 34001, 35002, 36001],
            supactor_trammel={11010: 100, 34001: 63, 32003: 87, 35002: 100, 36001: 74},
            main_char_id=1046,
            teammate_char_ids=[1030, 1012, 1013, 1007],
            props={101: 1066, 102: 1650, 103: 1444, 104: 876, 105: 626, 106: 1231},
            prop_max={101: 2588, 102: 2847, 103: 2903, 104: 2237, 105: 2210, 106: 2417},
            focus_levels={1: 5, 2: 5, 3: 5, 4: 5, 5: 5, 6: 5},
            building_levels={1: 6, 2: 8, 3: 5, 4: 7},
            building_levels_by_mat={21: 7, 22: 5, 23: 8},
            building_materials={21: 15, 22: 21, 23: 31},
            active_states={9306700, 9903421},
            store_items=[
                {"id": 31035, "price": 60, "num": 2},
                {"id": 31050, "price": 100, "num": 1},
            ],
        )
        strat = ev.load_strategy("training_flow")

        st_180 = dict(base_r24, season_enhance_total_lv=180)
        st_197 = dict(base_r24, season_enhance_total_lv=197)
        st_50 = dict(base_r24, season_enhance_total_lv=50)
        st_none = dict(base_r24)
        st_none.pop("season_enhance_total_lv", None)
        rk_180 = score_training_turn(st_180, cmds_r24, strat)
        rk_197 = score_training_turn(st_197, cmds_r24, strat)
        rk_50 = score_training_turn(st_50, cmds_r24, strat)
        rk_none = score_training_turn(st_none, cmds_r24, strat)
        self.assertEqual(rk_197[0]["idx"], 2)
        self.assertEqual(rk_197[0]["score"], rk_180[0]["score"])
        self.assertEqual(rk_50[0]["score"], rk_none[0]["score"])
        self.assertEqual(calc_stamina_potential(60, st_197, strategy=strat), calc_stamina_potential(60, st_none, strategy=strat))
        self.assertEqual(rk_197[0].get("r25_risk_ev", 0.0), 0.0)
        self.assertEqual(rk_none[0].get("r25_risk_ev", 0.0), 0.0)

        st_207 = dict(base_r24, season_enhance_total_lv=207)
        rk_207 = score_training_turn(st_207, cmds_r24, strat)
        cmd2_207 = next(x for x in rk_207 if x["idx"] == 2)
        self.assertEqual(cmd2_207["r25_risk_ev"], 95.0)
        self.assertIn(rk_207[0]["idx"], (0, 6))  # 保住体力进 R25

        # R24 残体 ps=40：休息稳胜 6 号意识（避免摸意识后仍残体进 R25 炸训）
        rk_low = score_training_turn(dict(st_207, ps=40), cmds_r24, strat)
        self.assertEqual(rk_low[0]["idx"], 0)
        cmd6_low = next(x for x in rk_low if x["idx"] == 6)
        self.assertGreater(cmd6_low["r25_risk_ev"], 50.0)

        # 5) 留药钱/留庇佑钱与货架救场封顶联动（强力 2 号大训在有救场预算时仍敢执行，同时锁住对应预算）
        cmds_r24_big = [
            cmds_r24[0],
            _mk_cmd(2, {102: 58, 106: 22}, -42, sup_c=2, mate_c=3, cur_t={21: 30}),
            cmds_r24[2],
        ]
        st_207_rich = dict(st_207, gold=152)
        rk_rich = score_training_turn(st_207_rich, cmds_r24_big, strat)
        self.assertEqual(rk_rich[0]["idx"], 2)
        cmd2_rich = rk_rich[0]
        self.assertGreater(cmd2_rich["r25_risk_ev"], 0.0)
        self.assertLess(cmd2_rich["r25_risk_ev"], 95.0)
        res_g, res_r = calc_weekday_shop_potion_reserve(st_207_rich, scored_cmds=rk_rich)
        self.assertEqual(res_g, 100)
        self.assertIn("庇佑", res_r)

        # 有 60 金稳药时优先锁 60 金稳药，且 R24 无失败率不提前催喝药
        st_207_pot = dict(
            st_207_rich,
            store_items=list(base_r24["store_items"]) + [{"id": 31002, "price": 60, "num": 1}],
        )
        rk_pot = score_training_turn(st_207_pot, cmds_r24_big, strat)
        self.assertEqual(rk_pot[0]["idx"], 2)
        res_pg, _ = calc_weekday_shop_potion_reserve(st_207_pot, scored_cmds=rk_pot)
        self.assertEqual(res_pg, 60)
        self.assertIsNone(
            eval_weekday_stamina_potion_advice(st_207_pot, st_207_pot["store_items"], scored_cmds=rk_pot, strategy=strat)
        )

        # 白神 0 金特制饮料在架：不锁现金且风险归零
        st_shira = dict(
            st_207_rich,
            teammate_char_ids=[1045, 1012, 1013, 1007],
            store_items=list(base_r24["store_items"]) + [{"id": 30049, "price": 0, "num": 1}],
        )
        rk_shira = score_training_turn(st_shira, cmds_r24_big, strat)
        self.assertEqual(next(x for x in rk_shira if x["idx"] == 2)["r25_risk_ev"], 0.0)
        self.assertEqual(calc_weekday_shop_potion_reserve(st_shira, scored_cmds=rk_shira)[0], 0)

        # 已挂 2 天神之庇佑 205 或覆及 R25 牛奶 303：正确豁免
        st_shield = dict(st_207, active_states={9306700, 9903421, 205}, state_rounds={205: 2})
        self.assertEqual(next(x for x in score_training_turn(st_shield, cmds_r24, strat) if x["idx"] == 2)["r25_risk_ev"], 0.0)
        st_milk = dict(st_207, active_states={9306700, 9903421, 303}, state_rounds={303: 2})
        self.assertEqual(next(x for x in score_training_turn(st_milk, cmds_r24, strat) if x["idx"] == 2)["r25_risk_ev"], 0.0)

        # 6) R25 当天收割日不抬 V_ps 斜率，但破极寒/严寒温度挽损 EV 显著抬升，且日程文案感知 200 级
        st_r25_197 = dict(st_197, exp_round=25, round=20, temperature=-32)
        st_r25_207 = dict(st_207, exp_round=25, round=20, temperature=-32)
        self.assertEqual(
            calc_stamina_potential(60, st_r25_197, strategy=strat),
            calc_stamina_potential(60, st_r25_207, strategy=strat),
        )
        cmd_warm = dict(cmds_r24[0], preview_temperature=5)
        self.assertGreater(
            calc_blizzard_temperature_ev(cmd_warm, st_r25_207, strat)["ev"],
            calc_blizzard_temperature_ev(cmd_warm, st_r25_197, strat)["ev"] + 15.0,
        )
        self.assertIn("全员上阵", get_upcoming_schedule_context(st_r25_207, strategy=strat)["weekday_heal_note"])

        # 7) 207 级温泉全周 (R20~R26) × 四流派严格单调非减与离散凹性
        for er in (20, 21, 22, 23, 24, 25, 26):
            for sname in ("training_flow", "store_flow", "gacha_flow", "minigame_flow"):
                st_g = dict(st_207, exp_round=er, round=max(1, er - 5), round_type=2 if er in (20, 21) else 1)
                st_obj = ev.load_strategy(sname)
                vals = [calc_stamina_potential(p, st_g, strategy=st_obj) for p in range(0, 131)]
                for p in range(1, 131):
                    self.assertGreaterEqual(vals[p], vals[p - 1] - 1e-6)
                for p in range(1, 130):
                    self.assertLessEqual(vals[p + 1] - vals[p], (vals[p] - vals[p - 1]) + 0.021)

    def test_blizzard_store_31220_tartary_buckwheat_tea_ps_cap_penalty(self):
        """回归（2026-12-31 实机截图+连买2杯日志）：#31220 苦荞茶金框 high 档 + 精力上限 -10 复利与超顶削体估值。"""
        from ev.primitives import calc_gasha_ps_cap_bonus, classify_store_stat_tier, get_store_item_meta
        from ev.shop_core import calc_shop_stat_item_ev

        st_base = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=6,
            round=5,
            round_type=2,
            ps=80,
            ps_max=130,
            gold=500,
            main_char_id=1001,
            teammate_char_ids=[1045, 1011, 1019, 1041],
            props={k: 600 for k in range(101, 107)},
            prop_max={k: 2000 for k in range(101, 107)},
            store_ppa={2: 0, 3: 0, 4: 0, 5: 0},
        )
        meta = get_store_item_meta(31220, st_base)
        self.assertEqual(meta["name"], "苦荞茶")
        self.assertEqual(meta["ps_cap_delta"], -10)
        self.assertEqual(classify_store_stat_tier(meta), "high")

        strat_train = ev.load_strategy("training_flow")
        strat_store = ev.load_strategy("store_flow")

        # 1) W1 (130->120) 复利扣分严格等于 calc_gasha_ps_cap_bonus(10, W1) = 27.0，且不吃商店流乘区放大
        res_w1_train = calc_shop_stat_item_ev(31220, st_base, strat_train)
        res_w1_store = calc_shop_stat_item_ev(31220, st_base, strat_store)
        self.assertEqual(res_w1_train["ps_cap_penalty"], calc_gasha_ps_cap_bonus(10, st_base, 1, 25))
        self.assertEqual(res_w1_store["ps_cap_penalty"], res_w1_train["ps_cap_penalty"])
        self.assertIn("上限-10", res_w1_train["tag"])

        # 2) 低上限递增护栏：100->90 惩罚严格高于 130->120
        st_low_cap = dict(st_base, ps=60, ps_max=100)
        res_low_cap = calc_shop_stat_item_ev(31220, st_low_cap, strat_train)
        self.assertGreater(res_low_cap["ps_cap_penalty"], res_w1_train["ps_cap_penalty"] + 5.0)
        self.assertLess(res_low_cap["ev"], res_w1_train["ev"] - 5.0)

        # 3) 当下超顶瞬时削体：128/130 买苦荞茶多削 8 点现存体力，扣分显著高于 80/130
        st_spill = dict(st_base, ps=128, ps_max=130)
        res_spill = calc_shop_stat_item_ev(31220, st_spill, strat_train)
        self.assertGreater(res_spill["ps_cap_penalty"], res_w1_train["ps_cap_penalty"] + 3.0)
        self.assertLess(res_spill["ev"], res_w1_train["ev"] - 3.0)

        # 4) W6（如实机 R41）无复利扣分，且决赛清仓 (rem_trains=0) 即使满体也不扣超顶削体
        st_w6 = dict(st_base, exp_round=41, round=29, ps=68, ps_max=130, store_ppa={2: 86, 3: 86, 4: 86, 5: 86})
        res_w6 = calc_shop_stat_item_ev(31220, st_w6, strat_store)
        self.assertEqual(res_w6["ps_cap_penalty"], 0.0)
        self.assertGreater(res_w6["ev"], 200.0)

        res_final_full = calc_shop_stat_item_ev(31220, st_spill, strat_train, rem_trains_override=0)
        self.assertEqual(res_final_full["ps_cap_penalty"], 0.0)
        self.assertGreater(res_final_full["ev"], res_w1_train["ev"] + 20.0)

    def test_blizzard_store_31218_roasted_sweet_potato_multi_archetype_ev(self):
        """回归（2027-01-03 R7 实机）：#31218 烤甘薯与通用纯 ps_cap_delta 商店道具跨流派/跨周次 EV 估分与买卖决策。"""
        from ev.primitives import calc_gasha_ps_cap_bonus, get_store_item_meta
        from ev.shop_advice import eval_weekday_store_stat_buy_advice
        from ev.shop_core import calc_shop_stat_item_ev, find_best_stamina_potion

        st_w1 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=7,
            round=7,
            round_type=2,
            weekend_day=2,
            ps=80,
            ps_max=130,
            gold=380,
            main_char_id=1001,
            teammate_char_ids=[1002, 1003, 1004, 1005],
            props={k: 500 for k in range(101, 107)},
            prop_max={k: 2000 for k in range(101, 107)},
            store_ppa={2: 80, 3: 80, 4: 80, 5: 80},
            store_items=[
                {"id": 31218, "num": 1, "price": 30, "orig_price": 60, "frozen": False},
            ],
        )
        meta = get_store_item_meta(31218, st_w1)
        self.assertEqual(meta["name"], "烤甘薯")
        self.assertEqual(meta["cat"], "stat")
        self.assertEqual(meta["ps_cap_delta"], 10)
        self.assertEqual(meta.get("rarity"), "gold")
        self.assertFalse(meta.get("uses_store_ppa", False))

        strat_train = ev.load_strategy("training_flow")
        strat_store = ev.load_strategy("store_flow")

        # 1) W1 EV 严格等于 calc_gasha_ps_cap_bonus(10, W1)=27.0，不吃商店 PPA / 商店流乘区放大
        res_train = calc_shop_stat_item_ev(31218, st_w1, strat_train)
        res_store = calc_shop_stat_item_ev(31218, st_w1, strat_store)
        self.assertEqual(res_train["ev"], calc_gasha_ps_cap_bonus(10, st_w1, 1, 25))
        self.assertEqual(res_store["ev"], res_train["ev"])
        self.assertEqual(res_train["tag"], "精力上限+10")

        # 2) W6 与决赛清仓 (rem_trains=0) EV 归零
        st_w6 = dict(st_w1, exp_round=41, round=29)
        self.assertEqual(calc_shop_stat_item_ev(31218, st_w6, strat_train)["ev"], 0.0)
        self.assertEqual(calc_shop_stat_item_ev(31218, st_w1, strat_train, rem_trains_override=0)["ev"], 0.0)

        # 3) 周末求解器：W1 现金偏紧(160金)时，非商店流 (training_flow) 对折后 30 金烤甘薯会买入，
        #    原价 60 金或 W6 则自然跳过
        st_w1_tight = dict(st_w1, gold=160)
        adv_half = ev.evaluate_weekend_and_shop(st_w1_tight, strat_train)
        self.assertIn("烤甘薯", adv_half["headline"])

        st_w1_full = dict(st_w1_tight, store_items=[{"id": 31218, "num": 1, "price": 60, "orig_price": 60, "frozen": False}])
        adv_full = ev.evaluate_weekend_and_shop(st_w1_full, strat_train)
        self.assertNotIn("烤甘薯", adv_full["headline"])

        adv_w6 = ev.evaluate_weekend_and_shop(st_w6, strat_train)
        self.assertNotIn("烤甘薯", adv_w6["headline"])

        # 4) 平日求解器：非商店流在 W1 折后 30 金 (27/30=0.90 >= 0.65) 可考虑买入，原价 60 金 (0.45 < 0.65) 跳过
        st_wd_half = dict(st_w1, exp_round=4, round=4, round_type=1)
        adv_half = eval_weekday_store_stat_buy_advice(st_wd_half, st_wd_half["store_items"], strategy=strat_train)
        self.assertIsNotNone(adv_half)
        self.assertTrue(any(int(c["id"]) == 31218 for c in (adv_half or {}).get("candidates") or []))

        wd_full_items = [{"id": 31218, "num": 1, "price": 60, "orig_price": 60, "frozen": False}]
        st_wd_full = dict(st_wd_half, store_items=wd_full_items)
        adv_full = eval_weekday_store_stat_buy_advice(st_wd_full, wd_full_items, strategy=strat_train)
        self.assertFalse(any(int(c["id"]) == 31218 for c in (adv_full or {}).get("candidates") or []))

        # 5) 未来纯 ps_cap_delta 道具经动态学习表/overlay 注入（即便原 cat="stamina" 含旧 max_ps）：
        #    不误入即时回体药分支，且自动归一化为 cat="stat" 走完同等 EV 算分
        st_dyn = dict(
            st_w1,
            store_items=[{"id": 39218, "num": 1, "price": 30, "orig_price": 60, "frozen": False}],
            blizzard_store_learned_map={
                39218: {"name": "烤甘薯+", "cat": "stamina", "orig_price": 60, "ps_cap_delta": 15, "max_ps": 15},
            },
        )
        self.assertIsNone(find_best_stamina_potion(st_dyn["store_items"], 300, 40, 130, 80, state=st_dyn))
        norm_meta = get_store_item_meta(39218, st_dyn)
        self.assertEqual(norm_meta["cat"], "stat")
        self.assertNotIn("max_ps", norm_meta)
        res_dyn = calc_shop_stat_item_ev(39218, st_dyn, strat_train)
        self.assertEqual(res_dyn["ev"], calc_gasha_ps_cap_bonus(15, st_dyn, 1, 25))
        self.assertEqual(res_dyn["tag"], "精力上限+15")

    def test_blizzard_multilevel_valley_tunneling_diner_court_and_horizon_cutoff(self):
        """回归（2026-12-31 R31 实机）：通用多级建筑低谷穿透前瞻（覆盖餐车 Lv.7->8->9->10->12 与球场 Lv.7->8->9）：
        1) 商店流 W5(R31) 餐车 Lv.7(19/46) 拿 +17 材必须穿透 0%-PPA Lv.8 看到 Lv.9/Lv.10，单材显著高于孤立 Lv.8 (~7.9 EV)；
        2) 球场 Lv.7(23/46) 拿 +18 材穿透看到 Lv.9（商店+5%PPA + 3★暴击+10%），且 3★ 灯显著高于 0★ 灯；
        3) 终局不可达自然截断：W6 周五(R40) 餐车 Lv.7(0/46) 无法凑齐 Lv.9，不虚报远期高额前瞻；
        4) 溢出边界严格连续无断崖：餐车 Lv.7 45/46 (+17) 与 46->Lv.8 0/56 (+17) 平滑过渡，高峰级 Lv.8->9 零通胀。"""
        store_strat = ev.load_strategy("store_flow")
        st_r31 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=31,
            round=21,
            ps=52,
            ps_max=130,
            gold=1675,
            temperature=-2,
            has_lamp=True,
            lamp_awake_level=3,
            lamp_trammel=100,
            season_enhance_total_lv=208,
            teammate_char_ids=[1038, 1019, 1041, 1045],
            main_char_id=1011,
            props={101: 1802, 102: 1321, 103: 1185, 104: 672, 105: 1840, 106: 1308},
            prop_max={101: 2735, 102: 2430, 103: 2210, 104: 2482, 105: 3021, 106: 2262},
            building_levels_by_mat={21: 9, 22: 7, 23: 7},
            building_materials={21: 13, 22: 19, 23: 23},
            building_consume_tbl={
                2: {8: 46, 9: 56, 10: 68, 11: 76, 12: 84},
                3: {8: 46, 9: 56, 10: 68, 11: 76, 12: 84},
                4: {8: 46, 9: 56, 10: 68, 11: 76, 12: 84},
            },
        )

        # 1) 餐车 Lv.7(19/46) +17 材与小灯同框 +15 餐车材均突破单级近视（远高于旧 7.9 / 6.9 EV）
        r_diner_17 = ev.calc_blizzard_building_material_ev(_make_cmd(4, currency_tbl={22: 17}), st_r31, store_strat)
        self.assertGreater(r_diner_17["ev"], 18.0, f"餐车Lv7->8应穿透看到Lv9/10: {r_diner_17}")

        r_xd_mix = ev.calc_blizzard_building_material_ev(
            _make_cmd(5, currency_tbl={21: 18}, npc_currency_tbl={21: 3, 22: 15}, has_xiaodeng=True),
            st_r31,
            store_strat,
        )
        self.assertGreater(r_xd_mix["ev"], 18.0, f"小灯同框+15餐车材应显著抬升: {r_xd_mix}")

        # 2) 球场 Lv.7(23/46) +18 材穿透 Lv.9，且 3★ 灯 > 0★ 灯
        st_r31_0s = dict(st_r31, lamp_awake_level=0)
        r_court_3s = ev.calc_blizzard_building_material_ev(_make_cmd(2, currency_tbl={23: 18}), st_r31, store_strat)
        r_court_0s = ev.calc_blizzard_building_material_ev(_make_cmd(2, currency_tbl={23: 18}), st_r31_0s, store_strat)
        self.assertGreater(r_court_3s["ev"], 22.0)
        self.assertGreater(r_court_3s["ev"], r_court_0s["ev"] + 2.0)

        # 3) 终局不可达自然截断：W6 周五(R40, rem_wd_after=2) 餐车 Lv.7(0/46) +17 材远凑不齐 Lv.9
        st_r40_far = dict(
            st_r31,
            exp_round=40,
            round=29,
            building_materials={21: 13, 22: 0, 23: 23},
        )
        r_diner_far = ev.calc_blizzard_building_material_ev(_make_cmd(4, currency_tbl={22: 17}), st_r40_far, store_strat)
        self.assertLess(r_diner_far["ev"], 8.0, f"W6周五远距Lv9不可达，不应虚报前瞻: {r_diner_far}")

        # 4) 溢出边界守恒：跨级 +17 (45/46 -> Lv.8 16/56) 不应超过纯 Lv.8 (0/56 +17) 的合理上界
        st_d7_edge = dict(st_r31, building_materials={21: 13, 22: 45, 23: 23})
        st_d8_zero = dict(st_r31, building_levels_by_mat={21: 9, 22: 8, 23: 7}, building_materials={21: 13, 22: 0, 23: 23})
        ev_edge = ev.calc_blizzard_building_material_ev(_make_cmd(4, currency_tbl={22: 17}), st_d7_edge, store_strat)["ev"]
        ev_lv8 = ev.calc_blizzard_building_material_ev(_make_cmd(4, currency_tbl={22: 17}), st_d8_zero, store_strat)["ev"]
        self.assertLessEqual(ev_edge, ev_lv8 + 4.0)

    def test_weekday_gamble_before_zero_fail_option_and_no_pot_under_205(self) -> None:
        """2027-01-01 W6 周四 (R39) 实机回归：
        1) 货架同现 怪味饮料(5金) + 神之庇佑+(70金) + 特训牛奶(20金) 且 1号投射 39% 失败时：
           动态两步期权（先赌怪味饮料，中则省70金且多33体、未中再补神之庇佑+）优于直接买无敌+留药周末，
           必须先推 ①赌 怪味饮料（带未中补庇佑标注），且赌前暂缓特训牛奶，绝不先推神之庇佑+；
        2) 赌中后(77体/0%失败)省下无敌钱，无缝切出特训牛奶；赌空后(44体/39%失败)无缝切出神之庇佑+兜底；
        3) 身上已挂 205(神之庇佑4天0失败)后，绝不再触发 direct_low_pot 强推负 EV 怪味饮料防失败（留给周末），
           且特训牛奶按扣除 0 体地板后的真实净省体估值（44体实省+12体，20体实省0体自动跳过）；
        4) 强跨日护盾场景（如周二 R37 便宜神之庇佑覆盖3天低体白嫖）中 S2 >= S1 时，直接推神之庇佑并留怪味饮料给周末。
        """
        import hud_badges as hb

        strat = ev.load_strategy("store_flow")
        base_store = [
            {"id": 31050, "num": 1, "price": 70},  # 神之庇佑+ (3天/4天 0失败)
            {"id": 31059, "num": 1, "price": 5},   # 怪味饮料 (50% +33/0体)
            {"id": 31070, "num": 1, "price": 20},  # 特训牛奶 (省40%体)
        ]
        st_pre = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=39,
            round=27,
            round_type=1,
            ps=44,
            ps_max=130,
            gold=1121,
            temperature=-6,
            store_extra_effect_pct=10,
            teammate_char_ids=[1038, 1011, 1019, 1041],
            main_char_id=1045,
            arashiyama_restock_tbl={31019: 2, 31023: 2, 31035: 2},
            store_items=base_store,
        )
        sc_fail = [
            {"idx": 0, "name": "💤休息", "score": 77.4, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 6, "name": "6号·意识", "score": 64.5, "raw_zero_fail_score": 64.5, "cmd": {"fail_rate": 0, "ps": 4}},
            {"idx": 1, "name": "1号·投射", "score": 25.0, "raw_zero_fail_score": 127.8, "cmd": {"fail_rate": 39, "ps": -29}},
        ]

        # 1) 买前：必须先赌怪味饮料，且暂缓神之庇佑+与特训牛奶
        items_pre = ev.extract_weekday_shop_items(st_pre, scored_cmds=sc_fail, strategy=strat)
        self.assertEqual([x["id"] for x in items_pre], [31059], f"应先只推怪味饮料赌回体: {items_pre}")
        self.assertEqual(items_pre[0].get("zf_fallback_name"), "神之庇佑+")
        tip_pre = ev.format_weekday_shop_tip(st_pre, scored_cmds=sc_fail, strategy=strat)
        self.assertIn("先赌商店【怪味饮料", tip_pre)
        self.assertIn("未中再补【🔰神之庇佑+(70金)】", tip_pre)
        specs_pre, _ = hb.build_badges_for_mode(
            "store",
            st_pre,
            last_turn_scored=sc_fail,
            strategy=strat,
            extract_weekday_shop_items_fn=ev.extract_weekday_shop_items,
            extract_weekday_shop_badge_fn=ev.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=ev.format_weekday_shop_tip,
        )
        self.assertEqual(len(specs_pre), 1)
        self.assertIn("未中补庇佑", specs_pre[0]["right"])

        # 2a) 赌赢(ps=77, 0%失败, 31059 售罄)：省下 70 金无敌，切出特训牛奶
        st_win = dict(
            st_pre,
            ps=77,
            gold=1116,
            store_items=[
                {"id": 31050, "num": 1, "price": 70},
                {"id": 31059, "num": 0, "price": 5},
                {"id": 31070, "num": 1, "price": 20},
            ],
        )
        sc_win = [
            {"idx": 1, "name": "1号·投射", "score": 130.2, "raw_zero_fail_score": 130.2, "cmd": {"fail_rate": 0, "ps": -29}},
            {"idx": 0, "name": "💤休息", "score": 75.8, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
        ]
        items_win = ev.extract_weekday_shop_items(st_win, scored_cmds=sc_win, strategy=strat)
        self.assertEqual([x["id"] for x in items_win], [31070])

        # 2b) 赌空(ps=44, 39%失败, 31059 售罄)：无缝切出神之庇佑+兜底
        st_lose = dict(
            st_pre,
            gold=1116,
            store_items=[
                {"id": 31050, "num": 1, "price": 70},
                {"id": 31059, "num": 0, "price": 5},
                {"id": 31070, "num": 1, "price": 20},
            ],
        )
        items_lose = ev.extract_weekday_shop_items(st_lose, scored_cmds=sc_fail, strategy=strat)
        self.assertEqual(items_lose[0]["id"], 31050)

        # 3a) 已挂 205 (4天 0 失败) 且金币充裕时：绝不再推怪味饮料防失败，特训牛奶诚实展示扣 0 体地板后的实省体力(+12体)
        st_205 = dict(
            st_pre,
            gold=1650,
            active_states={205},
            state_rounds={205: 4},
            store_items=[
                {"id": 31050, "num": 0, "price": 70},
                {"id": 31059, "num": 1, "price": 5},
                {"id": 31070, "num": 1, "price": 20},
            ],
        )
        sc_205 = [
            {"idx": 1, "name": "1号·投射", "score": 134.0, "raw_zero_fail_score": 134.0, "cmd": {"fail_rate": 0, "ps": -29}},
            {"idx": 0, "name": "💤休息", "score": 71.4, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
        ]
        items_205 = ev.extract_weekday_shop_items(st_205, scored_cmds=sc_205, strategy=strat)
        self.assertNotIn(31059, [x["id"] for x in items_205], f"205无敌期严禁误推怪味饮料: {items_205}")
        tip_205 = ev.format_weekday_shop_tip(st_205, scored_cmds=sc_205, strategy=strat)
        self.assertNotIn("怪味饮料", tip_205)
        self.assertIn("≈+12体", tip_205)

        # 3b) 已挂 205 且低体(ps=20)时，特训牛奶省体全被 0 体地板白嫖吞掉(real_save=0)，自动跳过
        st_205_low = dict(st_205, ps=20)
        items_205_low = ev.extract_weekday_shop_items(st_205_low, scored_cmds=sc_205, strategy=strat)
        self.assertEqual(items_205_low, [])

        # 4) 强跨日护盾（周二 R37 便宜神之庇佑++ 覆3天低体白嫖）时直接买无敌、怪味饮料留周末
        st_tue = dict(
            st_pre,
            exp_round=37,
            round=25,
            ps=32,
            gold=1121,
            store_items=[
                {"id": 31051, "num": 1, "price": 40},  # 神之庇佑++ (4天覆盖周二~周五)
                {"id": 31059, "num": 1, "price": 25},  # 怪味饮料 (50% +33/0体, 32+33=65 救回今日)
            ],
        )
        sc_tue = [
            {"idx": 0, "name": "💤休息", "score": 80.0, "raw_zero_fail_score": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": -20.0, "raw_zero_fail_score": 145.0, "cmd": {"fail_rate": 55, "ps": -26}},
        ]
        items_tue = ev.extract_weekday_shop_items(st_tue, scored_cmds=sc_tue, strategy=strat)
        self.assertEqual([x["id"] for x in items_tue], [31051], f"跨日无敌盾远超赌药时应直接买无敌并留药周末: {items_tue}")

    def test_r48_final_clearance_eval_cache_exact_equivalence_and_speed(self):
        """R48 终局岚山补货多预算清仓：共享 eval_cache 须与无缓存严格位级等价且单拍耗时远低于卡顿线。"""
        import time

        strat = ev.load_strategy("store_flow")
        st_r48 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=48,
            round=31,
            round_type=2,
            weekend_day=1,
            ps=100,
            ps_max=130,
            gold=520,
            temperature=-1,
            main_char_id=1011,
            teammate_char_ids=[1030, 1019, 1041, 1045],
            char_talents={1041: {104101: 5, 10412: 1}, 1011: {101101: 5}, 1045: {104501: 5, 10451: 1}},
            props={101: 2300, 102: 2150, 103: 2100, 104: 2450, 105: 2950, 106: 2240},
            prop_max={101: 2600, 102: 2400, 103: 2300, 104: 2650, 105: 3150, 106: 2400},
            building_levels_by_mat={21: 9, 22: 10, 23: 7},
            store_ppa={0: 36, 1: 36, 2: 68, 3: 68, 4: 68, 5: 68},
            item_restock_tbl={31039: 2},
            store_items=[
                {"id": 31036, "num": 2, "price": 70, "orig_price": 100},
                {"id": 31077, "num": 1, "price": 70, "orig_price": 100},
                {"id": 31011, "num": 2, "price": 30, "orig_price": 60},
                {"id": 31007, "num": 2, "price": 40, "orig_price": 70},
                {"id": 31075, "num": 2, "price": 30, "orig_price": 60},
                {"id": 31015, "num": 2, "price": 30, "orig_price": 60},
                {"id": 31053, "num": 1, "price": 40, "orig_price": 70},
            ],
            work_base_salaries={
                104: {"base_gold": 80, "tips_gold": 20, "total_gold": 100, "work_level": 1, "work_cnt": 1, "ps_cost": 0},
                105: {"base_gold": 180, "tips_gold": 50, "total_gold": 230, "work_level": 3, "work_cnt": 7, "ps_cost": -25},
            },
            gashapon_list=[
                {"idx": 1, "cfg_id": 30005, "price": 60, "bought": 0, "mates": 0},
                {"idx": 2, "cfg_id": 30021, "price": 80, "bought": 0, "mates": 0},
                {"idx": 3, "cfg_id": 30052, "price": 120, "bought": 0, "mates": 0},
            ],
            minigame_list=[
                {"idx": 1, "game_id": 12, "price": 60, "mates": 0},
                {"idx": 2, "game_id": 13, "price": 80, "mates": 0},
                {"idx": 3, "game_id": 14, "price": 100, "mates": 0},
            ],
        )
        shared_cache: dict = {}
        for ag in (400, 460, 520, 620, 750, 50000):
            uncached = ev.plan_final_match_shop_clearance(st_r48, strat, avail_gold=ag, eval_cache=None)
            cached = ev.plan_final_match_shop_clearance(st_r48, strat, avail_gold=ag, eval_cache=shared_cache)
            self.assertEqual(cached, uncached, f"avail_gold={ag} 缓存结果必须与无缓存严格一致")

        t0 = time.perf_counter()
        adv = ev.evaluate_weekend_and_shop(st_r48, strat)
        elapsed_ms = (time.perf_counter() - t0) * 1000.0
        self.assertTrue(bool(adv.get("headline")))
        self.assertLess(elapsed_ms, 500.0, f"R48 岚山终局决策耗时异常回归: {elapsed_ms:.1f}ms")

    def test_ryuguji_650_r30_pre_refresh_clearance_and_w4_ammo_pricing(self):
        """龙宫寺 650 档 R30 刷店前夜守 650 清仓 + 0 金赠礼解封 + 药费预留清零 + W4 两段凹溢金定价。"""
        from coach_catalogs import get_strategy_meta
        from ev.keep_gold import calc_keep_gold_ev
        from ev.primitives import (
            get_blizzard_shop_cycle_refresh_round,
            is_bliz_shop_cycle_terminal_weekday,
            is_bliz_weekday_pre_refresh_eve,
            is_ryuguji_650_pre_refresh_eve,
            is_shop_refresh_eve,
        )
        from ev.shop_core import is_blizzard_deferred_free_gift
        from ev.stamina import calc_weekday_shop_potion_reserve
        from ev.weekday_shop import plan_weekday_paid_shop_items
        import hud_badges as hb

        strat = get_strategy_meta("store_flow")
        base_items = [
            {"id": 30007, "num": 1, "price": 0, "orig_price": 0},    # 白神 0★ 吃 PPA 免费手册
            {"id": 31015, "num": 2, "price": 0, "orig_price": 40},   # 名雪折 0 金偶然饮料
            {"id": 31083, "num": 2, "price": 30, "orig_price": 60},  # 摇摆专属饮料
            {"id": 31009, "num": 2, "price": 100, "orig_price": 130},# 全能饮料++
            {"id": 31029, "num": 2, "price": 100, "orig_price": 130},# 防守秘籍++
            {"id": 31035, "num": 2, "price": 30, "orig_price": 60},  # 体能秘籍
            {"id": 31001, "num": 2, "price": 40, "orig_price": 70},  # 稳药（用于验证药费预留清零）
        ]

        def _mk_r30(gold_val, task_dict, extra_items=None):
            return _make_blizzard_state(
                chapter_cfg_id=6,
                exp_round=30,
                round_num=20,
                round_type=1,
                gold=gold_val,
                ps=45,  # 刻意偏低体力，验证常规日会预留药费但 R30 龙宫寺刷店前夜必须清零药费预留
                ps_max=130,
                main_char_id=1002,
                teammate_char_ids=[1045, 1022, 1044, 1041],
                char_talents={1041: {104101: 5, 10412: 1}, 1045: {104501: 5, 10451: 1}},
                active_gold_task=task_dict,
                props={101: 1724, 102: 1307, 103: 1396, 104: 1547, 105: 1240, 106: 2009},
                prop_max={101: 3195, 102: 2375, 103: 2296, 104: 2565, 105: 2250, 106: 2845},
                building_levels_by_mat={21: 6, 22: 9, 23: 8},
                store_ppa={0: 35, 1: 35, 2: 35, 3: 45, 4: 55, 5: 60},
                item_restock_tbl={},
                store_items=base_items + (extra_items or []),
            )

        t650 = {"id": 116, "target": 650, "progress": 1258, "left_round": 1, "deadline_round": 31, "status": 1}
        t500 = {"id": 115, "target": 500, "progress": 1258, "left_round": 1, "deadline_round": 31, "status": 1}

        # 1) 仅 650 档达标 R30 触发；500 档或 R30 未达标均绝不触发
        st_ok = _mk_r30(1258, t650)
        st_low = _mk_r30(620, t650)
        st_gift_ok = _mk_r30(620, t650, extra_items=[{"id": 31056, "num": 1, "price": 0, "orig_price": 0}])
        st_500 = _mk_r30(1258, t500)

        self.assertTrue(is_ryuguji_650_pre_refresh_eve(st_ok))
        self.assertTrue(is_bliz_weekday_pre_refresh_eve(st_ok, 30))
        self.assertTrue(is_bliz_shop_cycle_terminal_weekday(st_ok, 30))
        self.assertTrue(is_shop_refresh_eve(st_ok, 30))
        self.assertEqual(get_blizzard_shop_cycle_refresh_round(st_ok), 30)
        self.assertTrue(hb._is_weekday_shop_refresh_eve(st_ok))

        self.assertFalse(is_ryuguji_650_pre_refresh_eve(st_low))
        self.assertFalse(hb._is_weekday_shop_refresh_eve(st_low))
        self.assertTrue(is_ryuguji_650_pre_refresh_eve(st_gift_ok))
        self.assertTrue(hb._is_weekday_shop_refresh_eve(st_gift_ok))
        self.assertFalse(is_ryuguji_650_pre_refresh_eve(st_500))
        self.assertFalse(hb._is_weekday_shop_refresh_eve(st_500))

        # 2) R30 达标立刻解封 0 金吃 PPA 赠礼，且清零周三~周五药费预留
        self.assertFalse(is_blizzard_deferred_free_gift(base_items[0], st_ok))
        self.assertFalse(is_blizzard_deferred_free_gift(base_items[1], st_ok))
        self.assertTrue(is_blizzard_deferred_free_gift(base_items[0], st_low))
        self.assertEqual(calc_weekday_shop_potion_reserve(st_ok)[0], 0)

        # 3) R30 充裕预算 (1258g) 自动清仓属性货，且总支出严格守住 >= 650 硬地板
        paid_full = plan_weekday_paid_shop_items(st_ok, st_ok["store_items"], strategy=strat)
        stat_full = [x for x in paid_full if x.get("kind") in ("stat", "special")]
        spent_full = sum(int(x["price"]) * int(x["count"]) for x in paid_full)
        self.assertTrue(len(stat_full) >= 2, f"R30 1258金应积极清仓属性货，实际: {paid_full}")
        self.assertGreaterEqual(1258 - spent_full, 650, f"R30 清仓绝不可跌破 650 任务线，花费={spent_full}")

        # 4) R30 紧仓 (670g，仅 20g 余钱) + 白神 2★ 30g 特供：严禁白神 2★ 花穿 650 线
        st_tight = _mk_r30(670, t650, extra_items=[{"id": 30058, "num": 1, "price": 30, "orig_price": 30}])
        paid_tight = plan_weekday_paid_shop_items(st_tight, st_tight["store_items"], strategy=strat)
        spent_tight = sum(int(x["price"]) * int(x["count"]) for x in paid_tight)
        self.assertGreaterEqual(670 - spent_tight, 650, f"白神2★付费特供也不可把 R30 余额花穿 650，实际: {paid_tight}")

        # 5) W4 周末 (R28) 商店流 + 650 档两段溢金定价：前 550 金弹药仓斜率 0.56 > 溢出段 0.30，且全局严格凹
        st_w4 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=28,
            round_num=19,
            round_type=2,
            weekend_day=2,
            gold=1000,
            main_char_id=1002,
            teammate_char_ids=[1045, 1022, 1044, 1041],
            active_gold_task=t650,
        )
        # R28 eff_target = 650 - 70(R29赛) = 580；弹药仓 (580, 1130] 斜率 0.56，>1130 回落 0.30
        s_ammo = (calc_keep_gold_ev(800.0, st_w4, strategy=strat) - calc_keep_gold_ev(700.0, st_w4, strategy=strat)) / 100.0
        s_over = (calc_keep_gold_ev(1300.0, st_w4, strategy=strat) - calc_keep_gold_ev(1200.0, st_w4, strategy=strat)) / 100.0
        self.assertAlmostEqual(s_ammo, 0.56, places=2)
        self.assertAlmostEqual(s_over, 0.30, places=2)
        prev_d = None
        for g_pt in range(580, 1500, 25):
            d_pt = calc_keep_gold_ev(float(g_pt + 25), st_w4, strategy=strat) - calc_keep_gold_ev(float(g_pt), st_w4, strategy=strat)
            self.assertGreater(d_pt, 0.0)
            if prev_d is not None:
                self.assertLessEqual(d_pt, prev_d + 1e-6, f"W4 650 溢金段须严格凹，g={g_pt}")
            prev_d = d_pt

        # R30 自身超过 650 的溢金斜率为 0.28（鼓励在 R30 清仓白送的 6 槽商店）
        s_r30 = (calc_keep_gold_ev(900.0, st_ok, strategy=strat) - calc_keep_gold_ev(800.0, st_ok, strategy=strat)) / 100.0
        self.assertAlmostEqual(s_r30, 0.28, places=2)


class TestBlizzardV3HighLvAndExactHeatDP(unittest.TestCase):
    """2027-01-02 雪原高阶建筑 V3 估值底座、Lv.10~12 真值与精确单调升温 DP 守护单测。"""

    def _diner_consume_tbl_140(self) -> dict:
        sub = {6: 30, 7: 38, 8: 46, 9: 56, 10: 68, 11: 76, 12: 84, 13: 92, 14: 100, 15: 108}
        return {2: dict(sub), 3: dict(sub), 4: dict(sub)}

    def _strat_for(self, archetype: str = "store") -> dict:
        s = dict(_base_strategy())
        s["archetype"] = archetype
        return s

    def test_segmented_3b_overflow_invariance_and_lv5_to_lv6_overflow(self):
        """1) 跨 1/2 级分段 3B 溢出拆分不变性与 cur_lv=5->6 溢出保护。"""
        strat = self._strat_for("store")
        tbl = self._diner_consume_tbl_140()

        # Case A: cur_lv=7 餐车（缺 1 材升 Lv.8 接 Lv.9/Lv.10 高峰），验证跨级溢出不掉崖且大于仅升 Lv.8
        st_lv7 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=25,
            round=18,
            temperature=-4,
            gold=320,
            has_lamp=True,
            lamp_trammel=100,
            season_enhance_total_lv=180,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 6, 22: 7, 23: 6},
            building_materials={21: 10, 22: 45, 23: 10},  # 餐车 45/46，差 1 材升 Lv.8
        )
        ev_exact1 = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, currency_tbl={22: 1}), st_lv7, strat
        )["ev"]
        ev_over18 = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, currency_tbl={22: 18}), st_lv7, strat
        )["ev"]
        # 紧接着在 Lv.8 0 材下再拿 17 材
        st_lv8 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=25,
            round=18,
            temperature=-4,
            gold=320,
            has_lamp=True,
            lamp_trammel=100,
            season_enhance_total_lv=180,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 6, 22: 8, 23: 6},
            building_materials={21: 10, 22: 0, 23: 10},
        )
        ev_lv8_17 = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, currency_tbl={22: 17}), st_lv8, strat
        )["ev"]
        self.assertGreater(ev_over18, ev_exact1 + 15.0)
        # 分段 3B 保证「1 材升 Lv.8 + 17 材溢出进 Lv.8->9」与「拆两笔 (1材) + (17材)」高度守恒（偏差极小，不丢溢出段穿透）
        self.assertAlmostEqual(ev_over18, ev_exact1 + ev_lv8_17, delta=3.5)

        # Case B: cur_lv=5 餐车（缺 5 材升 Lv.6，溢出 15 材进 Lv.6->7）须正确为溢出段启用 3B 穿透
        st_lv5 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=25,
            round=18,
            temperature=-4,
            gold=320,
            has_lamp=True,
            lamp_trammel=100,
            season_enhance_total_lv=180,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 5, 22: 5, 23: 5},
            building_materials={21: 0, 22: 25, 23: 0},  # 餐车 25/30，差 5 材升 Lv.6
        )
        ev_lv5_5 = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, currency_tbl={22: 5}), st_lv5, strat
        )["ev"]
        ev_lv5_20 = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, currency_tbl={22: 20}), st_lv5, strat
        )["ev"]
        st_lv6 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=25,
            round=18,
            temperature=-4,
            gold=320,
            has_lamp=True,
            lamp_trammel=100,
            season_enhance_total_lv=180,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 5, 22: 6, 23: 5},
            building_materials={21: 0, 22: 0, 23: 0},
        )
        ev_lv6_15 = ev.calc_blizzard_building_material_ev(
            _make_cmd(1, currency_tbl={22: 15}), st_lv6, strat
        )["ev"]
        self.assertGreater(ev_lv5_20, ev_lv5_5 + 12.0)
        self.assertAlmostEqual(ev_lv5_20, ev_lv5_5 + ev_lv6_15, delta=3.5)

    def test_r2_r26_and_r31_frozen_regressions(self):
        """2) 01_01___19_37_00_r2 R26（防守>意识）与 R31（加 L1251 门禁后运控>意识）冻结回归。"""
        strat = self._strat_for("store")
        tbl = self._diner_consume_tbl_140()

        # R26(W4·周五): 🌡️-5°C, 球5/餐6/营8, 材 27/27/8, 灯熟 70
        st_r26 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=26,
            round=19,
            ps=99,
            ps_max=130,
            gold=445,
            temperature=-5,
            main_char_id=1011,
            teammate_char_ids=[1038, 1019, 1041, 1045],
            has_lamp=True,
            lamp_trammel=70,
            lamp_star=3,
            season_enhance_total_lv=180,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 8, 22: 6, 23: 5},
            building_materials={21: 27, 22: 27, 23: 8},
            props={101: 1349, 102: 1093, 103: 829, 104: 980, 105: 1584, 106: 1600},
            prop_max={101: 2591, 102: 2380, 103: 2166, 104: 2435, 105: 2986, 106: 2215},
            supactor_trammel={1: 70, 2: 85, 3: 85, 4: 85},
            supactor_card_trammel={1: 70, 2: 85, 3: 85, 4: 85},
            supactor_card_to_cfg={1: 11010, 2: 31001, 3: 31002, 4: 31003},
            lamp_fired_events={6101002},
        )
        # 3号防守：餐车 27+18=45>=38 升 Lv.7 (+4°C) + 小灯合训 + 养灯
        cmd_def = _make_cmd(
            3,
            ps=-18,
            gains={103: 34},
            currency_tbl={22: 18},
            npc_currency_tbl={22: 13},
            preview_temperature=4,
            has_xiaodeng=True,
            sup_count=1,
            sup_cards=[{"card_id": 1, "cfg_id": 11010, "val": 1}],
        )
        # 6号意识：单彩 + 营舍材+21（27->48/56 未升 Lv.9）+ 回体+10
        cmd_con = _make_cmd(
            6,
            ps=10,
            gains={106: 41},
            currency_tbl={21: 21},
            npc_currency_tbl={},
            preview_temperature=0,
            sup_count=1,
            rainbow_count=1,
        )
        sc_r26 = {x["idx"]: x["score"] for x in ev.score_training_turn(st_r26, [cmd_def, cmd_con], strat)}
        self.assertGreater(sc_r26[3], sc_r26[6] + 10.0, f"r2 R26 防守应显著高于意识，实际: {sc_r26}")

        # R31(W5·周三): 🌡️-16°C (已锁 R36 -20°C +10 保底材), 球5/餐7/营8, 材 48/30/8, 灯熟 96
        st_r31 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=31,
            round=21,
            ps=79,
            ps_max=130,
            gold=975,
            temperature=-16,
            main_char_id=1011,
            teammate_char_ids=[1038, 1019, 1041, 1045],
            has_lamp=True,
            lamp_trammel=96,
            lamp_star=3,
            season_enhance_total_lv=180,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 8, 22: 7, 23: 5},
            building_materials={21: 48, 22: 30, 23: 8},  # 营舍 48/56 差 8 材，但 R36 保底 +10 已 100% 免费锁定！
            props={101: 1554, 102: 1127, 103: 1135, 104: 1036, 105: 1788, 106: 1684},
            prop_max={101: 2591, 102: 2380, 103: 2166, 104: 2435, 105: 2986, 106: 2215},
            supactor_trammel={1: 96, 2: 85, 3: 85, 4: 85},
            supactor_card_trammel={1: 96, 2: 85, 3: 85, 4: 85},
            supactor_card_to_cfg={1: 11010, 2: 31001, 3: 31002, 4: 31003},
            lamp_fired_events={6101002, 6101004},
            store_items=[{"id": 30049, "num": 1, "price": 0, "orig_price": 0}],
            train_counts={1: 0, 2: 2, 3: 0, 4: 2, 5: 2, 6: 0},
            train_up_need={1: 3, 2: 3, 3: 3, 4: 3, 5: 3, 6: 3},
            active_states={381, 99013, 99015, 99021, 99022, 99034, 99036, 9306800, 9306802, 9903421, 9910205, 9910307, 9910408},
        )
        # 5号运控：灯 96->100 (+15材/+70体) + 3 队友合训 + 球场材+18
        cmd_dri = _make_cmd(
            5,
            ps=-30,
            gains={105: 37},
            currency_tbl={23: 18},
            npc_currency_tbl={},
            preview_temperature=0,
            mate_ids=[1019, 1038, 1041],
            mate_count=3,
            mate_extra_gains=26,
            sup_count=1,
            sup_cards=[{"card_id": 1, "cfg_id": 11010, "val": 1}],
        )
        # 6号意识：单彩 + 白神/小灯 + 营舍 48+18=66>=56 提前升 Lv.9（R36 已锁，不触发 L1251 死胡同底线）
        cmd_con_31 = _make_cmd(
            6,
            ps=10,
            gains={106: 41},
            currency_tbl={21: 18},
            npc_currency_tbl={},
            preview_temperature=5,
            has_xiaodeng=True,
            mate_ids=[1045],
            mate_count=1,
            mate_extra_gains=24,
            sup_count=1,
            rainbow_count=1,
        )
        b_con_31 = ev.calc_blizzard_building_material_ev(cmd_con_31, st_r31, strat)
        # R36 已锁营舍 Lv.9（end_gap_before==0），仅按 8/56 真实份额计价，不再因 L1251 虚飙至 ~48 EV
        self.assertLess(b_con_31["ev"], 32.0, f"R31 营舍已由 R36 保底锁定，建筑 EV 不应虚高: {b_con_31}")
        sc_r31 = {x["idx"]: x["score"] for x in ev.score_training_turn(st_r31, [cmd_dri, cmd_con_31], strat)}
        self.assertGreater(sc_r31[5], sc_r31[6] + 5.0, f"r2 R31 运控应高于意识，实际: {sc_r31}")

    def test_r3_high_lv_building_truths_and_lamp_scope(self):
        """3) r3 餐车 Lv.11/12、球场 Lv.10 实机真值、3★灯仅 Lv.1~9 生效、Lv.10~15 外推消耗与升温唯一真源。"""
        from coach_catalogs import (
            BLIZZARD_BUILDING_UPGRADE_REWARDS,
            BLIZZARD_COURT_TRAIN_BONUS_BY_LV,
            BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV,
        )

        # 目录真值锁定
        self.assertEqual(BLIZZARD_BUILDING_UPGRADE_REWARDS["court"][10], {})
        self.assertEqual(BLIZZARD_COURT_TRAIN_BONUS_BY_LV[10], (35, 10))
        self.assertEqual(BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"][11], {"gold": 20, "dual_prop_max": 120})
        self.assertEqual(BLIZZARD_BUILDING_UPGRADE_REWARDS["diner"][12], {"gold": 100})
        self.assertEqual(BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV[11], {2: 5, 3: 5, 4: 5, 5: 5})
        self.assertEqual(BLIZZARD_DINER_STORE_PPA_DELTA_BY_LV[12], {2: 5, 3: 5, 4: 5, 5: 5})

        # 无实表 Lv.10~15 外推校准：85 + (cur_lv - 9) * 10（320 级强化上限 15）
        st_no_tbl = _make_blizzard_state(
            chapter_cfg_id=6,
            season_enhance_total_lv=320,
            building_max_levels={2: 15, 3: 15, 4: 15},
            building_consume_tbl={},
        )
        self.assertEqual(
            [ev.blizzard_next_building_cost(6, lv, mat_key=22, state=st_no_tbl) for lv in range(9, 15)],
            [85, 95, 105, 115, 125, 135],
        )

        # 逐级升温唯一真源（Lv.1~12）
        self.assertEqual(
            [ev.blizzard_upgrade_heat_deg(lv) for lv in range(1, 13)],
            [4, 4, 5, 4, 4, 5, 4, 3, 5, 3, 3, 5],
        )

        # 餐车 Lv.12：3★薪火之灯 vs 无灯完全同价（不吃 ×1.2 且无 3★ 馈赠）
        strat = self._strat_for("store")
        tbl = self._diner_consume_tbl_140()
        common_kw = dict(
            chapter_cfg_id=6,
            exp_round=46,
            round=30,
            gold=480,
            temperature=8,
            season_enhance_total_lv=320,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 8, 22: 11, 23: 10},
            building_materials={21: 1, 22: 74, 23: 26},
        )
        cmd_d12 = _make_cmd(5, currency_tbl={22: 20}, preview_temperature=5)
        st_lamp3 = _make_blizzard_state(**common_kw, has_lamp=True, lamp_star=3, lamp_trammel=100)
        st_nolamp = _make_blizzard_state(**common_kw, has_lamp=False, lamp_star=0, lamp_trammel=0)
        ev_d12_l3 = ev.calc_blizzard_building_material_ev(cmd_d12, st_lamp3, strat)["ev"]
        ev_d12_nl = ev.calc_blizzard_building_material_ev(cmd_d12, st_nolamp, strat)["ev"]
        self.assertAlmostEqual(ev_d12_l3, ev_d12_nl, places=2)
        self.assertGreater(ev_d12_l3, 50.0)

        # 餐车 Lv.11（固定体能104/防守103双上限 +120 + 20g + 5% PPA）：显著为正且 3★ 与无灯同价
        st_d11_l3 = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=38, round=25, gold=400, temperature=4,
            season_enhance_total_lv=320, building_consume_tbl=tbl,
            building_levels_by_mat={21: 8, 22: 10, 23: 9},
            building_materials={21: 0, 22: 66, 23: 0},
            has_lamp=True, lamp_star=3, lamp_trammel=100,
            props={101: 1200, 102: 1200, 103: 2250, 104: 2350, 105: 1200, 106: 1200},
            prop_max={101: 2600, 102: 2400, 103: 2400, 104: 2500, 105: 2500, 106: 2600},
        )
        st_d11_nl = dict(st_d11_l3, has_lamp=False, lamp_star=0, lamp_trammel=0, supactor_trammel={}, supactor_card_to_cfg={})
        cmd_d11 = _make_cmd(1, currency_tbl={22: 15}, preview_temperature=3)
        ev_d11_l3 = ev.calc_blizzard_building_material_ev(cmd_d11, st_d11_l3, strat)["ev"]
        ev_d11_nl = ev.calc_blizzard_building_material_ev(cmd_d11, st_d11_nl, strat)["ev"]
        self.assertAlmostEqual(ev_d11_l3, ev_d11_nl, places=2)
        self.assertGreater(ev_d11_l3, 12.0)
        # 验证固定体能/防守贴顶时 Lv.11 双上限 +120 确实贡献正溢价；仅 101/106 贴顶时不误算餐车上限溢价
        st_d11_far_cap = dict(st_d11_l3, props={101: 1400, 102: 1400, 103: 1400, 104: 1400, 105: 1400, 106: 1400})
        st_d11_wrong_dims = dict(st_d11_l3, props={101: 2500, 102: 1400, 103: 1400, 104: 1400, 105: 1400, 106: 2500})
        ev_d11_far = ev.calc_blizzard_building_material_ev(cmd_d11, st_d11_far_cap, strat)["ev"]
        ev_d11_wrong = ev.calc_blizzard_building_material_ev(cmd_d11, st_d11_wrong_dims, strat)["ev"]
        self.assertGreater(ev_d11_l3, ev_d11_far + 2.0)
        self.assertLessEqual(ev_d11_wrong, ev_d11_far + 0.05)

        # 球场 Lv.11（固定投射101/意识106双上限 +120，0% 训加成）与营舍 Lv.11/12 固定双上限与扭蛋 PPA 阶梯
        st_c11_near = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=38, round=25, gold=400, temperature=4,
            season_enhance_total_lv=320, building_consume_tbl=tbl,
            building_levels_by_mat={21: 8, 22: 8, 23: 10},
            building_materials={21: 0, 22: 0, 23: 66},
            props={101: 2450, 102: 1000, 103: 1000, 104: 1000, 105: 1000, 106: 2450},
            prop_max={101: 2600, 102: 2400, 103: 2400, 104: 2500, 105: 2500, 106: 2600},
        )
        st_c11_far = dict(st_c11_near, props={k: 1000 for k in range(101, 107)})
        cmd_c11 = _make_cmd(1, currency_tbl={23: 15}, preview_temperature=3)
        strat_tr = self._strat_for("training")
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(cmd_c11, st_c11_near, strat_tr)["ev"],
            ev.calc_blizzard_building_material_ev(cmd_c11, st_c11_far, strat_tr)["ev"] + 3.0,
        )
        strat_ga = ev.load_strategy("gacha_flow")
        st_camp10_g = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=37, round=24, gold=400, temperature=6,
            season_enhance_total_lv=320, building_consume_tbl=tbl,
            building_levels_by_mat={21: 9, 22: 8, 23: 8},
            building_materials={21: 58, 22: 0, 23: 0},
        )
        st_camp12_g = dict(st_camp10_g, building_levels_by_mat={21: 11, 22: 8, 23: 8}, building_materials={21: 74, 22: 0, 23: 0})
        cmd_camp10 = _make_cmd(1, currency_tbl={21: 10}, preview_temperature=3)
        cmd_camp12 = _make_cmd(1, currency_tbl={21: 10}, preview_temperature=5)
        self.assertGreater(
            ev.calc_blizzard_building_material_ev(cmd_camp12, st_camp12_g, strat_ga)["ev"],
            ev.calc_blizzard_building_material_ev(cmd_camp10, st_camp10_g, strat_ga)["ev"],
        )

        # 球场 Lv.10：0 直接属性 + 35% 主训（较 Lv.9 仅 +5% 主训，不再误加旧回落 18 随机属性）
        st_c10_tr = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=44, round=29, gold=300, temperature=5,
            season_enhance_total_lv=320, building_consume_tbl=tbl,
            building_levels_by_mat={21: 8, 22: 10, 23: 9},
            building_materials={21: 0, 22: 0, 23: 60},  # 差 8 材升 Lv.10 (68)
            has_lamp=True, lamp_star=3, lamp_trammel=100,
        )
        cmd_c10 = _make_cmd(1, currency_tbl={23: 10}, preview_temperature=3)
        ev_c10_store = ev.calc_blizzard_building_material_ev(cmd_c10, st_c10_tr, self._strat_for("store"))["ev"]
        ev_c10_train = ev.calc_blizzard_building_material_ev(cmd_c10, st_c10_tr, self._strat_for("training"))["ev"]
        self.assertGreater(ev_c10_train, ev_c10_store)
        self.assertLess(ev_c10_store, 15.0, "R44 商店流球场 Lv.10 无直接属性且仅剩几训，不应被旧 +18 回落虚抬")

    def test_enhance_tiers_anti_inversion_and_w4_cross_match_locked_mats(self):
        """4) enh=100/219/360/390/420/430 三流派抗降耗、12k/15k R36 大成功分流与 W4 跨赛锁 R36 保底材。"""
        from ev.blizzard import _get_locked_blizzard_free_mats

        # W4 (R22~R26) 跨 R29 赛后降温 (-15°C ch6 / -10°C ch7) 锁 R36 保底材，严返 (0, m)
        self.assertEqual(_get_locked_blizzard_free_mats(6, 25, -6), (0, 0))   # -6 - 15 = -21 < -20
        self.assertEqual(_get_locked_blizzard_free_mats(6, 25, -5), (0, 10))  # -5 - 15 = -20 -> 锁成功 +10
        self.assertEqual(_get_locked_blizzard_free_mats(6, 25, 20), (0, 15))  # 20 - 15 = +5 -> 锁大成功 +15
        self.assertEqual(_get_locked_blizzard_free_mats(7, 24, -10), (0, 10)) # -10 - 10 = -20 -> 锁成功 +10

        # enh = 100/219/360/390/420/430 三流派抗降耗合理区间守护（全流派稳定有限、无爆炸或负数）
        for arch in ("store", "gacha", "training"):
            strat = self._strat_for(arch)
            for enh_lv, cost_lv9 in ((100, 70), (219, 56), (360, 48), (390, 48), (420, 42), (430, 42)):
                ct = {b: {6: 30, 7: 38, 8: 44, 9: cost_lv9, 10: cost_lv9 + 12} for b in (2, 3, 4)}
                st = _make_blizzard_state(
                    chapter_cfg_id=6,
                    exp_round=24,
                    round=17,
                    gold=350,
                    temperature=-6,
                    has_lamp=True,
                    lamp_star=3,
                    lamp_trammel=100,
                    season_enhance_total_lv=enh_lv,
                    building_consume_tbl=ct,
                    building_levels_by_mat={21: 8, 22: 8, 23: 8},
                    building_materials={21: 20, 22: 20, 23: 20},
                )
                for mk in (21, 22, 23):
                    res = ev.calc_blizzard_building_material_ev(_make_cmd(1, currency_tbl={mk: 18}), st, strat)
                    self.assertGreater(res["ev"], 0.0)
                    self.assertLess(res["ev"], 145.0, f"早中期单刀 18 材不应超 145 EV: arch={arch} enh={enh_lv} mk={mk} ev={res['ev']}")

        # 12k vs 15k 面板在 R33 冲 R36 +5°C 大成功分流：高面板更接近上限，大成功上限红利显著更高
        strat_s = self._strat_for("store")
        st_12k = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=33, round=23, temperature=1,
            props={101: 1400, 102: 1100, 103: 1100, 104: 1100, 105: 1400, 106: 1400},
            prop_max={101: 2600, 102: 2400, 103: 2400, 104: 2400, 105: 2600, 106: 2600},
        )
        st_15k = _make_blizzard_state(
            chapter_cfg_id=6, exp_round=33, round=23, temperature=1,
            props={101: 2350, 102: 1900, 103: 1900, 104: 1900, 105: 2350, 106: 2350},
            prop_max={101: 2600, 102: 2400, 103: 2400, 104: 2400, 105: 2600, 106: 2600},
        )
        cmd_hit = _make_cmd(1, preview_temperature=4)
        ev_12k = ev.calc_blizzard_temperature_ev(cmd_hit, st_12k, strat_s)["sprint_ev"]
        ev_15k = ev.calc_blizzard_temperature_ev(cmd_hit, st_15k, strat_s)["sprint_ev"]
        self.assertGreater(ev_15k, ev_12k + 10.0, f"高面板(15k)R36大成功上限红利应显著高于低面板(12k): {ev_15k} vs {ev_12k}")

    def test_exact_heat_dp_monotonicity_nogami_hint_and_rem2_no_false_positive(self):
        """5) 精确升温 DP 严格单调性（含 dt==0 蓄水与 Lv.8 +3°C）+ 野上 short_hint 精确温度 + rem_heat_turns==2 零假阳性。"""
        tbl = self._diner_consume_tbl_140()
        # A. 严格单调性：任意建筑余料单调递增（含 dt==0 蓄水与跨级）时 max_future_heat 严格非降
        base_st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=17,
            round=12,
            temperature=-10,
            has_lamp=True,
            lamp_trammel=100,
            season_enhance_total_lv=180,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 5, 22: 5, 23: 7},  # 球场 Lv.7->8 精确 +3°C，营舍/餐车 Lv.5->6 精确 +5°C
            building_materials={21: 0, 22: 0, 23: 0},
        )
        future_w3 = [18, 19]
        for mk in (21, 22, 23):
            prev_h = -1.0
            for stock_v in range(0, 50, 3):
                mats = {21: 0, 22: 0, 23: 0}
                mats[mk] = stock_v
                h_now = ev.estimate_blizzard_max_future_heat(
                    base_st, future_w3, optimistic_for_great=True, override_mats=mats
                )
                self.assertGreaterEqual(
                    h_now, prev_h, f"精确 DP 必须严格单调非降: mk={mk}, stock={stock_v}, {h_now} < {prev_h}"
                )
                prev_h = h_now

        # 验证 Lv.7->8 精确返 +3.0°C（而非旧版统一 4.2/4.3），Lv.5->6 精确返 +5.0°C
        st_only_lv8 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=18,
            round=13,
            season_enhance_total_lv=0,
            building_levels_by_mat={21: 7, 22: 7, 23: 7},
            building_materials={21: 0, 22: 0, 23: 45},  # 仅球场差 13 材可升 Lv.8 (58)
        )
        self.assertEqual(ev.estimate_blizzard_max_future_heat(st_only_lv8, [19]), 3.0)

        # B. 野上三选一 short_hint 精确显示逐级温度（Lv.6 +5°C / Lv.8 +3°C / Lv.12 +5°C）
        st_nogami = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=33,
            round=23,
            temperature=-5,
            season_enhance_total_lv=320,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 5, 22: 11, 23: 7},
            building_materials={21: 20, 22: 72, 23: 32},  # +20 后：营舍->Lv.6(+5°C), 餐车->Lv.12(+5°C), 球场->Lv.8(+3°C)
            weekdays_activity_material_list=[{"id": 21, "cnt": 20}, {"id": 22, "cnt": 20}, {"id": 23, "cnt": 20}],
        )
        choices = {c["mat_id"]: c for c in ev.evaluate_blizzard_activity_material_choices(st_nogami, _base_strategy())}
        self.assertEqual(choices[21]["short_hint"], "升Lv.6·+5°C")
        self.assertEqual(choices[22]["short_hint"], "升Lv.12·+5°C")
        self.assertEqual(choices[23]["short_hint"], "升Lv.8·+3°C")

        # C. rem_heat_turns==2 (W3 周四 R18) 且 T=-1°C（差 6°C 冲 +5°C 大成功）：
        #    仅剩 1 训最多升 1 级 (+5°C)，物理不可达 +5°C，great_rescue_buf=0.0 严防假阳性
        st_rem2 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=18,
            round=13,
            temperature=-1,
            has_lamp=True,
            lamp_trammel=100,
            season_enhance_total_lv=180,
            building_consume_tbl=tbl,
            building_levels_by_mat={21: 5, 22: 5, 23: 5},
            building_materials={21: 8, 22: 8, 23: 8},  # 均差 22 材升 Lv.6 (+5°C)，1 训最多升 1 级=+5°C -> 最高 +4°C < +5°C
        )
        res_rem2 = ev.calc_blizzard_temperature_ev(
            _make_cmd(1, currency_tbl={22: 12}, preview_temperature=0), st_rem2, _base_strategy()
        )
        self.assertFalse(res_rem2["can_reach_great"], f"rem_heat_turns==2 且 T=-1°C 最多+5°C 物理不可达 +5°C: {res_rem2}")
        self.assertEqual(res_rem2["reserve_heat_ev"], 0.0)

    def test_r48_final_clearance_milk_store_mult_and_auto_strategy_consistency(self):
        """31200 牧场牛奶在终局清仓须吃商店流乘区与岚山补货加成，且 auto 策略与 R48/R49 排单完全一致。"""
        import coach_catalogs
        from ev.shop_core import eval_final_clearance_stamina_stat_item

        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=48,
            round=31,
            gold=288,
            ps=64,
            max_ps=115,
            main_char_id=1007,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={
                1011: {101101: 5, 10111: 1, 10112: 1},
                1019: {101901: 5, 10191: 1, 10192: 1},
                1041: {104101: 7, 10411: 1, 10412: 1},
            },
            store_ppa={0: 28, 1: 28, 2: 61, 3: 61, 4: 61, 5: 61},
            props={101: 1827, 102: 2408, 103: 2048, 104: 1577, 105: 2602, 106: 1687},
            prop_max={101: 3113, 102: 3005, 103: 2487, 104: 2515, 105: 2780, 106: 2395},
            item_restock_tbl={31039: 1, 31216: 1, 31027: 2},
            last_store_buy_item_id=31027,
            store_items=[
                {"id": 31200, "num": 1, "price": 40, "orig_price": 70, "restock_item_effect_percent": 0},
                {"id": 31011, "num": 2, "price": 30, "orig_price": 50, "restock_item_effect_percent": 0},
                {"id": 31027, "num": 1, "price": 30, "orig_price": 50, "restock_item_effect_percent": 50},
                {"id": 31031, "num": 2, "price": 30, "orig_price": 50, "restock_item_effect_percent": 0},
                {"id": 31073, "num": 1, "price": 30, "orig_price": 50, "restock_item_effect_percent": 0},
            ],
        )
        auto_strat = coach_catalogs.load_strategy("auto")
        store_strat = ev.resolve_turn_strategy(auto_strat, st)
        train_strat = coach_catalogs.load_strategy("training_flow")

        # 1. 牧场牛奶在商店流下 EV 必须高于训练流，且吃岚山补货加成
        milk_train = eval_final_clearance_stamina_stat_item(31200, st, train_strat, st["props"], cnt=1)
        milk_store_0 = eval_final_clearance_stamina_stat_item(31200, st, store_strat, st["props"], cnt=1)
        milk_store_25 = eval_final_clearance_stamina_stat_item(
            31200, st, store_strat, st["props"], cnt=1, restock_pct_override=25
        )
        self.assertGreater(milk_store_0["ev"], milk_train["ev"] * 1.4)
        self.assertGreater(milk_store_25["ev"], milk_store_0["ev"])
        self.assertGreater(milk_store_25["real_gain"], milk_store_0["real_gain"])

        # 2. plan_final_match_shop_clearance 对未解析 auto 与已解析 store_flow 输出完全一致的顺序与 EV
        clr_auto = ev.plan_final_match_shop_clearance(st, auto_strat, avail_gold=288)
        clr_store = ev.plan_final_match_shop_clearance(st, store_strat, avail_gold=288)
        ids_auto = [int(x["id"]) for x in clr_auto["items"]]
        ids_store = [int(x["id"]) for x in clr_store["items"]]
        self.assertEqual(ids_auto, ids_store)
        self.assertEqual(clr_auto["ev"], clr_store["ev"])
        self.assertEqual(ids_auto[0], 31027)
        self.assertLess(ids_auto.index(31200), ids_auto.index(31031))
        self.assertLess(ids_auto.index(31200), ids_auto.index(31011))

    def test_r48_final_weekend_tie_prefers_heavy_work_and_badges_sync(self):
        """R48 末周无后续训练且轻/重打工清仓 EV 打平时，主推重打工且地图/食堂角标同步高亮重打工。"""
        import coach_catalogs
        import hud_badges

        st = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=48,
            round=31,
            gold=188,
            ps=64,
            max_ps=115,
            main_char_id=1007,
            teammate_char_ids=[1011, 1019, 1041, 1045],
            char_talents={
                1011: {101101: 5, 10111: 1, 10112: 1},
                1019: {101901: 5, 10191: 1, 10192: 1},
                1041: {104101: 7, 10411: 1, 10412: 1},
            },
            store_ppa={0: 28, 1: 28, 2: 61, 3: 61, 4: 61, 5: 61},
            props={101: 1827, 102: 2408, 103: 2048, 104: 1577, 105: 2602, 106: 1687},
            prop_max={101: 3113, 102: 3005, 103: 2487, 104: 2515, 105: 2780, 106: 2395},
            item_restock_tbl={31039: 1, 31216: 1, 31027: 2},
            last_store_buy_item_id=31027,
            store_feature_open=True,
            store_items=[
                {"id": 31200, "num": 1, "price": 40, "orig_price": 70, "restock_item_effect_percent": 0},
                {"id": 31011, "num": 2, "price": 30, "orig_price": 50, "restock_item_effect_percent": 0},
                {"id": 31027, "num": 1, "price": 30, "orig_price": 50, "restock_item_effect_percent": 50},
                {"id": 31031, "num": 2, "price": 30, "orig_price": 50, "restock_item_effect_percent": 0},
                {"id": 31073, "num": 1, "price": 30, "orig_price": 50, "restock_item_effect_percent": 0},
            ],
            gashapon_list=[],
            minigame_list=[],
        )
        auto_strat = coach_catalogs.load_strategy("auto")
        wk = ev.evaluate_weekend_and_shop(st, auto_strat)
        self.assertEqual(wk["best_act"], (8, 20))
        self.assertIn("重打工", wk["best_compact"])
        self.assertEqual(
            wk["act_ev_map"][(8, 20)]["total_ev"],
            wk["act_ev_map"][(8, 19)]["total_ev"],
        )

        # 验证 weekend_map 与 restaurant_screen 角标同步高亮「重度打工」
        hud_cfg = {"show_weekend": True, "show_shop": True, "show_second": True}
        wm_specs, _ = hud_badges.build_badges_for_mode(
            "weekend_map",
            st,
            hud_config=hud_cfg,
            anchors=hud_badges.DEFAULT_HUD_ANCHORS,
            strategy=auto_strat,
            last_wk_adv=wk,
            store_item_catalog=coach_catalogs.STORE_ITEM_CATALOG,
            plan_final_match_shop_clearance_fn=ev.plan_final_match_shop_clearance,
        )
        best_wm = [s for s in wm_specs if s.get("style") == "best"]
        self.assertTrue(best_wm and "重度打工" in str(best_wm[0].get("right") or ""), wm_specs)

        rs_specs, _ = hud_badges.build_badges_for_mode(
            "weekend_restaurant",
            st,
            hud_config=hud_cfg,
            anchors=hud_badges.DEFAULT_HUD_ANCHORS,
            strategy=auto_strat,
            last_wk_adv=wk,
            store_item_catalog=coach_catalogs.STORE_ITEM_CATALOG,
            plan_final_match_shop_clearance_fn=ev.plan_final_match_shop_clearance,
        )
        best_rs = [s for s in rs_specs if s.get("style") == "best"]
        self.assertTrue(best_rs and "重度打工" in str(best_rs[0].get("right") or ""), rs_specs)

    def test_ch6_r48_defer_free_and_discounted_zero_with_hud_trough(self):
        """回归（方案 B 第 1 刀）：ch6 R48 跨日终店含 #31056 真免费礼 + #31015 名雪折 0 金 + #31206 盲盒三明治时，
        DP 选重打工留决赛前买，绝不提前催领 0 金项或顶栏反转误报先逛店；R49 决赛前与 R48 377 末日则正常解封。"""
        import coach_catalogs
        import hud_badges

        shelf_r48 = [
            {"id": 31056, "num": 1, "price": 0, "orig_price": 0},
            {"id": 31015, "num": 2, "price": 0, "orig_price": 30},
            {"id": 31077, "num": 1, "price": 70, "orig_price": 100},
            {"id": 31206, "num": 1, "price": 30, "orig_price": 60},
            {"id": 31011, "num": 2, "price": 30, "orig_price": 60},
            {"id": 31016, "num": 2, "price": 20, "orig_price": 50},
            {"id": 31007, "num": 2, "price": 40, "orig_price": 70},
        ]
        st_r48 = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=48,
            round=31,
            round_type=2,
            weekend_day=1,
            ps=102,
            ps_cap=130,
            gold=258,
            main_char_id=1044,
            teammate_char_ids=[1045, 1011, 1019, 1041],
            char_talents={
                1041: {104101: 7, 10411: 1, 10412: 1},
                1019: {101901: 7, 10191: 1, 10192: 1},
                1011: {101101: 7, 10111: 1, 10112: 1},
                1045: {104501: 7, 10451: 1, 10452: 1},
            },
            building_levels_by_mat={21: 9, 22: 11, 23: 8},
            store_ppa={0: 38, 1: 38, 2: 38, 3: 38, 4: 38, 5: 38},
            store_extra_effect_pct=35,
            props={101: 1567, 102: 2831, 103: 2638, 104: 1832, 105: 1638, 106: 1881},
            prop_max={101: 2383, 102: 3005, 103: 2987, 104: 2989, 105: 2380, 106: 2860},
            item_restock_tbl={},
            store_feature_open=True,
            store_items=shelf_r48,
            gashapon_list=[],
            minigame_list=[],
        )

        # 1) ch6 R48 非 377 末日：#31056 与 #31015 均延后；R49 决赛前与 R48 377 末日均解封
        self.assertTrue(ev.is_blizzard_deferred_free_gift(shelf_r48[0], st_r48))
        self.assertTrue(ev.is_blizzard_deferred_free_gift(shelf_r48[1], st_r48))
        self.assertTrue(hud_badges._is_blizzard_deferred_free_gift_for_hud(shelf_r48[0], st_r48, ev.BLIZZARD_STORE_ITEM_CATALOG))

        st_r49 = dict(st_r48, exp_round=49, round=32, round_type=3, left_round=0)
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_r48[0], st_r49))
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_r48[1], st_r49))

        st_r48_377 = dict(st_r48, active_states={377}, state_rounds={377: 1})
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_r48[0], st_r48_377))
        self.assertFalse(ev.is_blizzard_deferred_free_gift(shelf_r48[1], st_r48_377))

        # 2) 周末 DP 选重打工 + 决赛前清仓，绝不塞 free_items 或「先领商店 0 金」
        auto_strat = coach_catalogs.load_strategy("auto")
        wk = ev.evaluate_weekend_and_shop(st_r48, auto_strat)
        self.assertEqual(wk["best_act"], (8, 20))
        self.assertIn("决赛前🛒", wk["best_compact"])
        self.assertEqual(wk["recommended_shop_buys"], [], f"R48 留决赛前买时绝不提前塞 0 金货: {wk['recommended_shop_buys']}")
        self.assertFalse(
            any("先领商店 0 金" in s for s in (wk.get("plan_steps") or [])),
            f"R48 跨日延后时不得催先领 0 金: {wk.get('plan_steps')}",
        )

        # 3) HUD 顶栏与商店胶囊一致：不得把「重打工 + 决赛前...盲盒三明治」拆反为「先逛店」
        hud_cfg = {"show_weekend": True, "show_shop": True, "show_second": True}
        wm_specs, wm_trough = hud_badges.build_badges_for_mode(
            "weekend_map",
            st_r48,
            hud_config=hud_cfg,
            anchors=hud_badges.DEFAULT_HUD_ANCHORS,
            strategy=auto_strat,
            last_wk_adv=wk,
            store_item_catalog=coach_catalogs.STORE_ITEM_CATALOG,
            plan_final_match_shop_clearance_fn=ev.plan_final_match_shop_clearance,
        )
        self.assertNotIn("先逛店", wm_trough, f"顶栏不得把决赛前盲盒三明治拆反: {wm_trough}")
        self.assertIn("重打工", wm_trough)
        shop_pill = next(sp for sp in wm_specs if sp.get("left") == "商店")
        self.assertEqual(shop_pill["right"], "留决赛前买")

        # 4) Neon 终审边界回归：
        # 4a) 0★ 白神特制饮料 (30049, orig_price=0) 刷店前夜缺体绝不双发（只走真免费通道，不重复进 restock_pot）
        st_r09_shira_pot = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=9,
            round=6,
            round_type=1,
            ps=80,
            ps_cap=130,
            gold=200,
            main_char_id=1045,
            teammate_char_ids=[1019, 1038, 1041, 1047],
            store_items=[{"id": 30049, "num": 1, "price": 0}],
        )
        items_r09_shira = ev.extract_weekday_shop_items(st_r09_shira_pot, scored_cmds=[], strategy=auto_strat)
        self.assertEqual(
            [int(x["id"]) for x in items_r09_shira].count(30049),
            1,
            f"0★ 白神特制饮料刷店前夜不得双发: {items_r09_shira}",
        )

        # 4b) R49 决赛前花光金币 (gold=0) 仍须买下货架上的折 0 金属性货 (31015, orig_price=30)
        st_r49_zero_gold = dict(
            st_r49,
            gold=0,
            store_items=[{"id": 31015, "num": 2, "price": 0, "orig_price": 30}],
        )
        clr_0g = ev.plan_final_match_shop_clearance(st_r49_zero_gold, auto_strat)
        self.assertTrue(
            any(int(x.get("id", 0)) == 31015 and int(x.get("count", 0)) == 2 for x in (clr_0g.get("items") or [])),
            f"R49 0金余额仍须清完折0金 31015×2: {clr_0g}",
        )

        # 4c) 非商店流 R44 刷店前夜折 0 金属性货多件库存 (num=2) 须完整推荐 2 件
        train_strat = coach_catalogs.load_strategy("training_flow")
        st_r44_tr_zero = _make_blizzard_state(
            chapter_cfg_id=6,
            exp_round=44,
            round=31,
            round_type=1,
            ps=120,
            gold=0,
            main_char_id=1044,
            teammate_char_ids=[1019, 1011, 1038, 1047],
            store_items=[{"id": 31015, "num": 2, "price": 0, "orig_price": 30}],
        )
        items_r44_tr = ev.extract_weekday_shop_items(st_r44_tr_zero, scored_cmds=[], strategy=train_strat)
        self.assertTrue(
            any(int(x.get("id", 0)) == 31015 and int(x.get("count", 0)) == 2 for x in items_r44_tr),
            f"非商店流 R44 折 0 金 31015×2 须完整推 2 件: {items_r44_tr}",
        )


if __name__ == "__main__":
    unittest.main()
