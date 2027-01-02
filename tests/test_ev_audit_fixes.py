#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_ev_audit_fixes.py — ev_engine 深度体检 4 刀修复专项回归单元测试
（100% 确定性用例，零私有日志/归档依赖）
"""

from __future__ import annotations

import json
import os
import sys
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(PROJECT_ROOT, "src")
for _p in (TESTS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import ev_engine  # noqa: E402
import live_coach as lc  # noqa: E402
from _ev_fixtures import build_shop_opt as _build_shop_opt  # noqa: E402
from _ev_fixtures import make_cmd as _fx_make_cmd  # noqa: E402
from _ev_fixtures import make_state as _fx_make_state  # noqa: E402
from _ev_fixtures import make_wk_state as _make_wk_state  # noqa: E402


def _make_state(exp_round: int = 20, round_no: int = 14, ps: int = 90, gold: int = 180) -> dict:
    return _fx_make_state(
        exp_round=exp_round,
        round_no=round_no,
        ps=ps,
        gold=gold,
        prop_val=1000,
        prop_max_val=1700,
        growth_rates={k: 0 for k in range(101, 107)},
        focus_level=2,
        train_count=1,
        train_up_need=4,
    )


def _make_cmd(idx: int, gains: dict, **overrides) -> dict:
    return _fx_make_cmd(idx, gains, include_meta=False, **overrides)


class TestCut1StatScaleAndCapTruncation(unittest.TestCase):
    """第一刀回归：属性底盘、1200 折半绝对标尺、原始容量逐维截断、旧补短/折杀清理。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_p0_1_absolute_scale_no_mean_m_distortion_and_piecewise_cross(self) -> None:
        # 1) 取消 / mean_m：即使 2 维终局必不过 1200，已过线维 101 边际权重仍严格锚定 1.000（绝不被压成 0.75x）
        props_mix = {101: 1500, 102: 1500, 103: 1500, 104: 1500, 105: 800, 106: 800}
        pmax_mix = {k: 1800 for k in range(101, 107)}
        w_over = lc.calc_1200_marginal_weight(101, props_mix, pmax_mix, rem_trains=1)
        w_under = lc.calc_1200_marginal_weight(106, props_mix, pmax_mix, rem_trains=1)
        self.assertAlmostEqual(w_over, 1.0, places=5)
        self.assertGreater(w_under, 1.95)
        # apply_1200_discount=False（真正免折半如 1152）在 >=1200 区间严格返回 2.0 EV/面板点
        ev_nodisc, rg_nodisc = lc.calc_stat_gain_ev(
            101, 50, props_mix, pmax_mix, self.strategy, apply_1200_discount=False, rem_trains=1
        )
        self.assertEqual(rg_nodisc, 50)
        self.assertAlmostEqual(ev_nodisc, 100.0, delta=0.1)

        # 2) rem_trains > 0 大额跨 1200 闭式积分分段：1180 + 100 (20 在 <1200, 80 在 >=1200)
        #    旧版因 1180+50=1230>=1200 会误归零，新版必须严格 >0 且连续收敛至 rem=0 的 0.20
        p_cross_r1 = lc.estimate_under_1200_final_prob(1180, 1800, rem_trains=1, raw_gain=100.0)
        p_cross_r0 = lc.estimate_under_1200_final_prob(1180, 1800, rem_trains=0, raw_gain=100.0)
        self.assertAlmostEqual(p_cross_r0, 0.20, places=4)
        self.assertGreater(p_cross_r1, 0.03)
        self.assertLess(p_cross_r1, p_cross_r0)

        # 3) 闭式积分可加性守恒：p(cur, g1+g2)*(g1+g2) == p(cur, g1)*g1 + p(cur+g1, g2)*g2
        p_tot = lc.estimate_under_1200_final_prob(1050, 1800, rem_trains=4, raw_gain=100.0)
        p_a = lc.estimate_under_1200_final_prob(1050, 1800, rem_trains=4, raw_gain=40.0)
        p_b = lc.estimate_under_1200_final_prob(1090, 1800, rem_trains=4, raw_gain=60.0)
        self.assertAlmostEqual(p_tot * 100.0, p_a * 40.0 + p_b * 60.0, places=5)

        # 4) 典型补短区（gap=400, rem=8）：原始流速 mu=52*8-15=401 下不再高估至旧版 >0.75
        p_catchup = lc.estimate_under_1200_final_prob(800, 1700, rem_trains=8, raw_gain=0.0)
        self.assertLess(p_catchup, 0.55)
        self.assertGreater(p_catchup, 0.35)

    def test_p0_2_raw_headroom_per_dim_truncation_and_monotonic_cap_decay(self) -> None:
        # 1) 1520/1600 真实原始容量为 160（非面板余量 80）：2 队友合训总原始 ~165 应保留 ~97%，不再被腰斩
        st = _make_state(exp_round=30, round_no=19, ps=105)
        st["main_char_id"] = 1046
        st["teammate_char_ids"] = [1007, 1012, 1013, 1030]
        st["props"] = {101: 1520, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300}
        st["prop_max"] = {101: 1600, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1800}
        st["focus_levels"] = {k: 5 for k in range(1, 7)}
        st["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        cmd = _make_cmd(1, {101: 55}, mate_ids=[1007, 1030], mate_count=2, ps=0)
        det = {}
        ev_tm, _ = lc.calc_lineup_teammate_ev(
            st, cmd, 55.0, 1, st["props"], st["prop_max"], st["growth_rates"],
            self.strategy["weights"], out_stats=det, rem_trains=8, strategy=self.strategy,
        )
        # 55 基础 + 105 队友增量 = 160 原始容量满额（旧版按 room=80 仅剩 25 队友增量！）
        self.assertGreaterEqual(det["est_extra_stat"], 100)
        self.assertGreater(ev_tm, 55.0)

        # 2) 主维满顶 (1600/1600) 绝不误扣未满副维 (105: 1300/1800)
        st_full_main = lc.clone_state_snapshot(st)
        st_full_main["main_char_id"] = 1020  # 佐久间自带主维固定加点，旧版会污染 keep_ratio
        st_full_main["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        st_full_main["props"][101] = 1600
        cmd_full = _make_cmd(1, {101: 45, 105: 20}, mate_ids=[1007, 1046], mate_count=2, ps=0)
        cmd_sub_only = _make_cmd(1, {105: 20}, mate_ids=[1007, 1046], mate_count=2, ps=0)
        sc_full = next(x for x in lc.score_training_turn(st_full_main, [cmd_full], self.strategy) if x["idx"] == 1)["score"]
        sc_sub = next(x for x in lc.score_training_turn(st_full_main, [cmd_sub_only], self.strategy) if x["idx"] == 1)["score"]
        self.assertAlmostEqual(sc_full, sc_sub, delta=0.1, msg="主维满顶时不得对未满副维造成二次误扣")

        # 3) 近顶单调性：props[101] 从 1450 递增至 1595，单人训练分必须严格单调非增（根治 0.72 反超 0.65 倒挂）
        st_mono = _make_state(exp_round=30, round_no=19, ps=100)
        st_mono["prop_max"][101] = 1600
        st_mono["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_mono["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        cmd_mono = _make_cmd(1, {101: 50}, ps=0)
        prev_sc = None
        for cur_v in (1450, 1480, 1520, 1550, 1570, 1585, 1595, 1600):
            st_mono["props"][101] = cur_v
            sc = next(x for x in lc.score_training_turn(st_mono, [cmd_mono], self.strategy) if x["idx"] == 1)["score"]
            if prev_sc is not None:
                self.assertLessEqual(sc, prev_sc + 1e-6, f"近顶单调性倒挂: cur_v={cur_v} sc={sc} > prev={prev_sc}")
            prev_sc = sc

    def test_p0_3_legacy_multipliers_cleaned_and_story_event_unified(self) -> None:
        # 1) 策略文件脏参数已清理（gacha_flow / store_flow / minigame_flow / training_flow 六维等权、rainbow<=2.0、catchup==1.0）
        for sname in ("gacha_flow", "store_flow", "minigame_flow", "training_flow"):
            strat = lc.load_strategy(sname)
            w = strat["weights"]
            for k in range(101, 107):
                self.assertAlmostEqual(w["stat_base_value"][str(k)], 1.0, places=4)
            self.assertLessEqual(float(w["supactor_rainbow_bonus"]), 2.0)
            self.assertAlmostEqual(float(w["under_cap_catchup_bonus"]), 1.0, places=4)
            self.assertAlmostEqual(float(w.get("teammate_head_bonus", 0.0)), 0.0, places=4)

        # 2) calc_stat_gain_ev 清理 ratio<0.45 补短 1.08 叠乘（同过 1200 线不同上限比例同权）
        props_eq = {101: 1300, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300}
        pmax_diff = {101: 3200, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1800}  # 101 ratio=0.406 < 0.45
        ev_lo_r, _ = lc.calc_stat_gain_ev(101, 50, props_eq, pmax_diff, self.strategy, rem_trains=6)
        ev_hi_r, _ = lc.calc_stat_gain_ev(102, 50, props_eq, pmax_diff, self.strategy, rem_trains=6)
        self.assertAlmostEqual(ev_lo_r, ev_hi_r, places=4)

        # 3) 训练端不再叠乘 growth_mult / max_v>=1950 (1.08) / under_cap_catchup_bonus
        st_tr = _make_state(exp_round=25, round_no=16, ps=100)
        st_tr["props"] = {k: 1300 for k in range(101, 107)}
        st_tr["prop_max"] = {101: 2200, 102: 1700, 103: 1700, 104: 1700, 105: 1700, 106: 1700}
        st_tr["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_tr["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        st_tr["growth_rates"] = {101: 800, 102: 0, 103: 0, 104: 0, 105: 0, 106: 0}
        sc1 = next(x for x in lc.score_training_turn(st_tr, [_make_cmd(1, {101: 50}, ps=0)], self.strategy) if x["idx"] == 1)["score"]
        sc2 = next(x for x in lc.score_training_turn(st_tr, [_make_cmd(2, {102: 50}, ps=0)], self.strategy) if x["idx"] == 2)["score"]
        self.assertAlmostEqual(sc1, sc2, places=3, msg="相同面板增益下高上限/高成长率不得重复叠乘")

        # 4) _calc_early_flat_stat_scale 清零：W1 单维直加不打 0.78 折且折扣不改变毛 EV
        st_w1 = _make_state(exp_round=6, round_no=5, ps=100)
        st_w1["props"] = {k: 1300 for k in range(101, 107)}
        self.assertEqual(lc._calc_early_flat_stat_scale(st_w1, self.strategy, 100, 100, 101), 1.0)
        ev_full_p, _, _ = lc.calc_gashapon_dynamic_ev(16, 100, 0, st_w1, strategy=self.strategy)  # 投射+72
        ev_disc_p, _, _ = lc.calc_gashapon_dynamic_ev(16, 50, 0, st_w1, strategy=self.strategy)   # 5折同蛋
        ev_all6, _, _ = lc.calc_gashapon_dynamic_ev(3, 100, 0, st_w1, strategy=self.strategy)    # 全维+60
        self.assertAlmostEqual(ev_full_p, ev_disc_p, places=4)
        self.assertGreater(ev_full_p, ev_all6 + 10.0)

        # 5) 剧情事件 5200094 神秘的梦在 80 体应推选 3（去 0.72 折杀后 55% 全六维+10 稳压选 1 +10体）
        st_dream = _make_state(exp_round=18, round_no=12, ps=80)
        st_dream["props"] = {k: 1300 for k in range(101, 107)}
        adv_dream = lc.evaluate_story_event("5200094", "神秘的梦", st_dream, self.strategy, {})
        self.assertEqual(
            adv_dream["scored_options"][0]["b_idx"],
            "3",
            f"80体神秘的梦应首选3博全六维+10: {adv_dream['scored_options']}",
        )

        # 6) 剧情事件 val<10 同样过 1200 折半 + 上限估值感知 ×2.0 / focus_bonus / rem_trains
        st_cap = _make_state(exp_round=25, round_no=16, ps=90)
        st_cap["props"] = {101: 1480, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300}
        st_cap["prop_max"] = {101: 1600, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1800}
        ev_db_small = {
            "999001": {
                "branches": {
                    "1": {"ps": 0, "coins": 0, "props": {"101": 6}, "max_props": {}, "label": "选项1"},
                }
            }
        }
        adv_small = lc.evaluate_story_event("999001", "小额测试", st_cap, self.strategy, ev_db_small)
        self.assertIn("实+3", adv_small["scored_options"][0]["effects"], "val<10 在 >=1200 时也应正确折半")

        # 一砖入魂冒头：快触顶(1480/1600, rem=12) 时选 2 上限+40 (80原始容量) 应胜过选 1 属性+40
        adv_burst = lc.evaluate_story_event("31003011", "一砖入魂", st_cap, self.strategy, {})
        self.assertEqual(
            adv_burst["scored_options"][0]["b_idx"],
            "2",
            f"快触顶时上限+40应胜过属性+40: {adv_burst['scored_options']}",
        )
        # 专注加权感知 focus_bonus
        strat_foc = json.loads(json.dumps(self.strategy))
        strat_foc["_focus_override"] = (101, 1.20)
        adv_burst_foc = lc.evaluate_story_event("31003011", "一砖入魂", st_cap, strat_foc, {})
        ev_cap_base = next(o["ev"] for o in adv_burst["scored_options"] if o["b_idx"] == "2")
        ev_cap_foc = next(o["ev"] for o in adv_burst_foc["scored_options"] if o["b_idx"] == "2")
        self.assertAlmostEqual(ev_cap_foc / ev_cap_base, 1.20, delta=0.02)
        # R48 毕业无后续训练 (rem_trains=0) 时上限估值归零，转推选 1 属性+40
        st_cap_r48 = lc.clone_state_snapshot(st_cap)
        st_cap_r48["exp_round"] = 48
        st_cap_r48["round"] = 29
        adv_burst_r48 = lc.evaluate_story_event("31003011", "一砖入魂", st_cap_r48, self.strategy, {})
        self.assertEqual(
            adv_burst_r48["scored_options"][0]["b_idx"],
            "1",
            f"毕业无剩余训练时上限应归零推选1: {adv_burst_r48['scored_options']}",
        )

        # 全器材冒头二选一覆盖（36004010 瓶中青芽·一 / 31003027 千金一掷·三 / 未来未收录新器材）：
        # 低精力(40/130)下绝不得退回『低精力续航/精力+15~30』误导文案，严格在属性 vs 属性上限间算 EV
        self.assertEqual(lc.classify_shared_story_event("36004010", "瓶中青芽·一"), "equip_burst")
        self.assertEqual(lc.classify_shared_story_event("39009010", "未来新器材·一"), "equip_burst")
        self.assertNotEqual(lc.classify_shared_story_event("70", "器材加成-70熟练度"), "equip_burst")
        self.assertNotEqual(lc.classify_shared_story_event("6101004", "薪火之灯-70熟练度"), "equip_burst")

        st_low_ps = _make_state(exp_round=18, round_no=12, ps=40)
        st_low_ps["props"] = {101: 600, 102: 600, 103: 600, 104: 600, 105: 600, 106: 600}
        st_low_ps["prop_max"] = {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600}
        # 1) 瓶中青芽·一 首次未入库时自动识别弹跳(102)属性 vs 上限
        adv_bud_unseen = lc.evaluate_story_event("36004010", "瓶中青芽·一", st_low_ps, self.strategy, {})
        self.assertEqual({o["b_idx"] for o in adv_bud_unseen["scored_options"]}, {"1", "2"})
        self.assertEqual(adv_bud_unseen["scored_options"][0]["b_idx"], "1")
        self.assertNotIn("低精力续航", adv_bud_unseen["recommendation"])
        self.assertNotIn("精力+15", adv_bud_unseen["recommendation"])
        self.assertIn("弹跳", adv_bud_unseen["scored_options"][0]["effects"])
        # 2) 瓶中青芽·一 已观测 b1=+20 时对偶补全 b2 上限+20（不虚胀为+40），近顶切选上限
        bud_db = {
            "36004010": {
                "name": "瓶中青芽·一",
                "branches": {"1": {"count": 1, "effect_id": 1, "ps": 0, "coins": 0, "props": {"102": 20}, "max_props": {}}},
            }
        }
        st_bud_cap = lc.clone_state_snapshot(st_low_ps)
        st_bud_cap["props"][102] = 1520
        adv_bud_cap = lc.evaluate_story_event("36004010", "瓶中青芽·一", st_bud_cap, self.strategy, bud_db)
        self.assertEqual(adv_bud_cap["scored_options"][0]["b_idx"], "2")
        self.assertIn("弹跳上限+20", adv_bud_cap["scored_options"][0]["effects"])
        # 3) 多属性器材（千金一掷·三 101+106）完整对偶镜像双维上限
        multi_db = {
            "31003027": {
                "name": "千金一掷·三",
                "branches": {
                    "1": {"count": 1, "effect_id": 1, "ps": 0, "coins": 0, "props": {"101": 15, "106": 30}, "max_props": {}}
                },
            }
        }
        br_multi = lc.infer_event_branches("31003027", "千金一掷·三", multi_db, state=st_low_ps)
        self.assertEqual(br_multi["2"]["max_props"], {"101": 15, "106": 30})
        # 4) 未来全新未入库器材：即使查不到单维属性，也恒按 属性 vs 属性上限 算分，绝不输出回体兜底
        adv_future = lc.evaluate_story_event("39009010", "未来新器材·一", st_low_ps, self.strategy, {})
        self.assertEqual({o["b_idx"] for o in adv_future["scored_options"]}, {"1", "2"})
        self.assertEqual(adv_future["scored_options"][0]["b_idx"], "1")
        self.assertNotIn("低精力续航", adv_future["recommendation"])
        self.assertNotIn("精力+15", adv_future["recommendation"])

        # 上限增量严格单调性：低剩余训练(rem=1)近顶(1580/1600)时 +40 < +80 < +130 严格递增
        st_cap_mono = _make_state(exp_round=46, round_no=28, ps=90)
        st_cap_mono["props"] = {101: 1580, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300}
        st_cap_mono["prop_max"] = {101: 1600, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1800}
        cap_evs = []
        for dv in (40, 80, 130):
            ev_db_cap = {
                "999002": {
                    "branches": {
                        "1": {"ps": 0, "coins": 0, "props": {}, "max_props": {"101": dv}, "label": f"上限+{dv}"},
                    }
                }
            }
            adv_m = lc.evaluate_story_event("999002", "上限单调测试", st_cap_mono, self.strategy, ev_db_cap)
            cap_evs.append(adv_m["scored_options"][0]["ev"])
        self.assertLess(cap_evs[0], cap_evs[1], f"+80 必须严格高于 +40: {cap_evs}")
        self.assertLess(cap_evs[1], cap_evs[2], f"+130 必须严格高于 +80: {cap_evs}")

        # 7) extra_train 已观测 vs 未观测不再出现 5 倍断层
        adv_et_unseen = lc.evaluate_story_event("15010", "加练事件", st_dream, self.strategy, {})
        adv_et_seen = lc.evaluate_story_event(
            "15010",
            "加练事件",
            st_dream,
            self.strategy,
            {"15010": {"branches": {"2": {"effect_id": 439, "ps": 0, "coins": 0, "props": {"101": 8}, "max_props": {}}}}},
        )
        ev_unseen = next(o["ev"] for o in adv_et_unseen["scored_options"] if o["b_idx"] == "2")
        ev_seen = next(o["ev"] for o in adv_et_seen["scored_options"] if o["b_idx"] == "2")
        self.assertAlmostEqual(ev_unseen, ev_seen, delta=2.0)


class TestCut2UnifiedStaminaPotentialAndFailRate(unittest.TestCase):
    """第二刀回归：全引擎统一凹势函数 V_ps（解耦 safe_ps_floor / 感知 ps_max=140 / W6-R44-R46 封顶）与失败率连续平滑化。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_p0_4_vps_decoupled_from_safe_floor_and_globally_concave(self) -> None:
        # 1) 第 27 回合 (W4 周六含望月, floor_ps=96) 保持清醒健康区斜率 <= 1.00；
        #    第 20 回合 (W3 海滩前夕)：有哨子排队 (queued_id70) 时保持 <= 1.06 防溢出，无哨子裸打海滩 5 训时切入五段海滩防炸曲线 (1.60)
        st_w4 = _make_state(exp_round=27, round_no=18, ps=87)
        st_w4["round_type"] = 2
        st_w4["weekend_day"] = 1
        st_w4["teammate_char_ids"] = [1046, 1012, 1007, 1013]
        slope_87_w4 = ev_engine.calc_stamina_potential_delta(86, 87, st_w4, is_weekend=True)
        self.assertLessEqual(slope_87_w4, 1.00, f"exp_r=27 ps=87 健康区斜率过高: {slope_87_w4}")
        self.assertGreaterEqual(slope_87_w4, 0.70, f"exp_r=27 ps=87 健康区斜率过低: {slope_87_w4}")
        delta_9_w4 = ev_engine.calc_stamina_potential_delta(82, 91, st_w4, is_weekend=True)
        self.assertLessEqual(delta_9_w4, 9.6)

        st_w3_q = _make_state(exp_round=20, round_no=14, ps=87)
        st_w3_q["round_type"] = 2
        st_w3_q["weekend_day"] = 1
        st_w3_q["teammate_char_ids"] = [1046, 1012, 1007, 1013]
        st_w3_q["supactor_trammel"] = {11004: 80}
        st_w3_q["fired_70"] = False
        slope_87_w3q = ev_engine.calc_stamina_potential_delta(86, 87, st_w3_q, is_weekend=True)
        self.assertLessEqual(slope_87_w3q, 1.06, f"W3 有哨子排队时 ps=87 应保持清醒斜率: {slope_87_w3q}")

        st_w3_bare = lc.clone_state_snapshot(st_w3_q)
        st_w3_bare["fired_70"] = True
        st_w3_bare["fired_71"] = True
        slope_87_w3b = ev_engine.calc_stamina_potential_delta(86, 87, st_w3_bare, is_weekend=True)
        self.assertAlmostEqual(slope_87_w3b, 1.60, delta=0.02, msg=f"W3 无哨子进海滩 ps=87 应切入海滩防炸斜率: {slope_87_w3b}")

        # 2) 全局严格凹性与非递减性：覆盖 W1~W6 周末与平日、ps_max=130/140
        for exp_r, is_wk in ((6, True), (13, True), (20, True), (27, True), (34, True), (41, True), (10, False), (23, False), (38, False)):
            for ps_cap in (130, 140):
                st = _make_state(exp_round=exp_r, round_no=12, ps=80)
                st["round_type"] = 2 if is_wk else 1
                st["ps_max"] = ps_cap
                prev_d = None
                for p in range(0, ps_cap):
                    d = ev_engine.calc_stamina_potential(p + 1, st, is_weekend=is_wk) - ev_engine.calc_stamina_potential(p, st, is_weekend=is_wk)
                    self.assertGreaterEqual(d, -1e-6, f"exp_r={exp_r} is_wk={is_wk} p={p} 势函数非增: {d}")
                    if prev_d is not None:
                        self.assertLessEqual(d, prev_d + 0.02, f"exp_r={exp_r} is_wk={is_wk} p={p} 破坏凹性: {d} > {prev_d}")
                    prev_d = d

    def test_p0_5_unified_weekday_stamina_ps_max_140_and_endgame_caps(self) -> None:
        # 1) ps_max=140 且 cur_ps=118：6号回体(+4)必须给正体力 EV，绝不再触发旧 cur_ps>=118 (-16) 导致不如 1号扣 30 体
        st_140 = _make_state(exp_round=18, round_no=12, ps=118)
        st_140["ps_max"] = 140
        st_140["props"] = {k: 1300 for k in range(101, 107)}
        st_140["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_140["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        cmd1 = _make_cmd(1, {101: 40}, ps=-30)
        cmd6 = _make_cmd(6, {106: 40}, ps=4)
        sc = {x["idx"]: x for x in lc.score_training_turn(st_140, [cmd1, cmd6], self.strategy)}
        # 面板完全相同 (+40 过线维)，6号回体必须显著高于 1号扣30体，且 6号体力增量 > 0
        self.assertGreater(sc[6]["score"], sc[6]["non_ps_score"])
        self.assertGreater(sc[6]["score"], sc[1]["score"] + 15.0)

        # 2) 平日扣体 / 6号回体 / 平日休息 / 剧情事件 100% 与 calc_stamina_potential_delta 同源（无硬台阶）
        st_mid = _make_state(exp_round=17, round_no=11, ps=90)
        st_mid["props"] = {k: 1300 for k in range(101, 107)}
        st_mid["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_mid["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        c1 = _make_cmd(1, {101: 50}, ps=-20)
        c6 = _make_cmd(6, {106: 50}, ps=4)
        res = {x["idx"]: x for x in lc.score_training_turn(st_mid, [c1, c6], self.strategy)}
        exp_d1 = ev_engine.calc_stamina_potential_delta(90, 70, st_mid, is_weekend=False)
        exp_d6 = ev_engine.calc_stamina_potential_delta(90, 94, st_mid, is_weekend=False)
        exp_dr = ev_engine.calc_stamina_potential_delta(90, 130, st_mid, is_weekend=False)
        self.assertAlmostEqual(res[1]["score"] - res[1]["non_ps_score"], exp_d1, delta=0.2)
        self.assertAlmostEqual(res[6]["score"] - res[6]["non_ps_score"], exp_d6, delta=0.2)
        self.assertAlmostEqual(res[0]["score"], exp_dr, delta=0.2)

        # 3) W6 封顶、R46 非百目鬼归零、R44 平时休息不再把毕业作废体力算成 87 EV 碾压训练
        st_w6 = _make_state(exp_round=42, round_no=26, ps=96)
        st_w6["round_type"] = 2
        self.assertEqual(lc.get_stamina_unit_ev(st_w6, ps_override=96), 0.0)

        st_r46 = _make_state(exp_round=46, round_no=28, ps=60)
        self.assertEqual(lc.get_stamina_unit_ev(st_r46, ps_override=60), 0.0)
        self.assertEqual(ev_engine.calc_stamina_potential(60, st_r46, is_weekend=False), 0.0)

        st_r44 = _make_state(exp_round=44, round_no=27, ps=45)
        st_r44["props"] = {k: 1300 for k in range(101, 107)}
        cmd_r44 = _make_cmd(1, {101: 45, 105: 15}, ps=-20, fail_rate=0)
        res_r44 = {x["idx"]: x for x in lc.score_training_turn(st_r44, [cmd_r44], self.strategy)}
        self.assertLess(res_r44[0]["score"], 35.0, f"R44 毕业前第2训休息不得虚高: {res_r44[0]}")
        self.assertGreater(res_r44[1]["score"], res_r44[0]["score"])

    def test_p0_6_fail_rate_single_smooth_curve_no_cliffs(self) -> None:
        # 1) 0%..100% 逐 1% 扫描：彻底消除 15%->16% (-41 EV)、26%->27% (-50 EV) 与 34%->35% (-120 EV) 断崖
        for base_score in (130.0, 180.0, 220.0):
            prev_net = base_score
            for fr in range(1, 101):
                net = base_score - ev_engine.calc_train_fail_penalty(base_score, fr)
                step_drop = prev_net - net
                self.assertGreater(step_drop, 0.0, f"fail_rate={fr}% 必须严格递减")
                if fr in (16, 27, 35):
                    self.assertLess(
                        step_drop,
                        7.5,
                        f"base={base_score} fail_rate={fr-1}%->{fr}% 仍存在悬崖跳变: drop={step_drop:.2f}",
                    )
                prev_net = net

        # 2) 端到端 score_training_turn 检验：15%->16% 与 26%->27% 无悬崖，且 80%/100% 必炸绝对垫底
        st = _make_state(exp_round=25, round_no=16, ps=50)
        st["props"] = {k: 1300 for k in range(101, 107)}
        st["focus_levels"] = {k: 5 for k in range(1, 7)}
        st["base_focus_levels"] = {k: 5 for k in range(1, 7)}

        def _sc_at(fr: int) -> float:
            cmd = _make_cmd(1, {101: 140, 105: 40}, ps=-20, fail_rate=fr)
            return next(x for x in lc.score_training_turn(st, [cmd], self.strategy) if x["idx"] == 1)["score"]

        self.assertLess(_sc_at(15) - _sc_at(16), 7.5)
        self.assertLess(_sc_at(26) - _sc_at(27), 7.5)
        self.assertLess(_sc_at(34) - _sc_at(35), 7.5)
        self.assertLess(_sc_at(80), 0.0)
        self.assertLess(_sc_at(100), -200.0)


class TestCut3WeekendShopGachaDP(unittest.TestCase):
    """第三刀回归：周末商店动态金价/设施防双计、扣体与回体/#10151 扭蛋、百目鬼盲盒先验与周日联合规划、赌狗药/低体加训等 P1。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_p0_7_shop_investments_and_potions_nonlinear_keep_gold_and_fac_seq(self) -> None:
        # 1) 650 金任务未达标期（gold=560, 边际金价 ~1.65~2.40 EV/金）：
        #    plan_shop_investments 必须选 0 买入分支（不再花 105 金买手册净亏 -71~-175 EV），买药也遵守高金价
        st_650 = _make_wk_state(
            exp_round=21, round_no=14, ps=85, gold=560, weekend_day=2,
            store_items=[
                {"id": 1112, "price": 105, "num": 1},  # 全器材熟练度+15
                {"id": 1001, "price": 30, "num": 1},   # 精力+20
            ],
        )
        st_650["active_gold_task"] = {"status": 1, "target": 650, "deadline_round": 31}
        st_650["supactor_trammel"] = {11004: 70, 21001: 70, 21002: 70, 21003: 70}
        shop_opt = _build_shop_opt(st_650, self.strategy)
        inv_650 = shop_opt["plan_shop_investments"](560)
        pot_650 = shop_opt["plan_shop_potions"](85, 560)
        self.assertEqual(inv_650["cost"], 0, f"650金任务期不得强买105金手册亏分: {inv_650}")
        self.assertEqual(pot_650["cost"], 0, f"650金任务期健康85体不得高金价买药: {pot_650}")

        # 2) W3 未买 #82 彩蛋笔记且现金 150 金：动态金价保护 120 金底仓，不花 105 金打穿 120 金
        st_w3 = _make_wk_state(
            exp_round=21, round_no=14, ps=90, gold=150, weekend_day=2,
            store_items=[{"id": 1112, "price": 105, "num": 1}],
        )
        st_w3["note_egg_bought"] = False
        st_w3["supactor_trammel"] = {11004: 70, 21001: 70}
        shop_w3 = _build_shop_opt(st_w3, self.strategy)
        inv_w3 = shop_w3["plan_shop_investments"](150)
        self.assertEqual(inv_w3["cost"], 0, f"W3 现金150金买105金手册会击穿120金底仓，必须拦截: {inv_w3}")

        # 3) W6 溢出期（gold=350, note_egg_bought=True）：边际金价极低，应果断买入赚分道具
        st_w6 = _make_wk_state(
            exp_round=42, round_no=26, ps=95, gold=350, weekend_day=2,
            store_items=[{"id": 1102, "price": 75, "num": 1}],  # 意识+40 (20 EV)
        )
        st_w6["note_egg_bought"] = True
        shop_w6 = _build_shop_opt(st_w6, self.strategy)
        inv_w6 = shop_w6["plan_shop_investments"](350)
        self.assertGreater(inv_w6["cost"], 0, f"W6 溢出期应买入赚分属性书: {inv_w6}")

        # 4) 同维设施书 I+II (13010 + 13020) 在 Lv4 时递推更新 cur_fac_lvs，不得双计满顶溢出
        st_fac = _make_wk_state(
            exp_round=13, round_no=9, ps=95, gold=300, weekend_day=1,
            store_items=[
                {"id": 13010, "price": 40, "num": 1},  # +1级 -> Lv5
                {"id": 13020, "price": 60, "num": 1},  # +2级 -> Lv5 (已满不得再买)
            ],
        )
        st_fac["note_egg_bought"] = True
        st_fac["base_focus_levels"] = {k: 4 for k in range(1, 7)}
        st_fac["focus_levels"] = {k: 4 for k in range(1, 7)}
        shop_fac = _build_shop_opt(st_fac, self.strategy)
        inv_fac = shop_fac["plan_shop_investments"](300)
        fac_ids = [x["id"] for x in inv_fac["items"] if x["cat"] == "facility"]
        self.assertLessEqual(len(fac_ids), 1, f"Lv4 时同维设施书 I+II 最多买 1 本即满 Lv5，严禁双买双计: {inv_fac}")

        # 5) 破限 ps_max=140 在 W2~W4 无排队哨子时，plan_shop_potions 同步延展 target_p 覆盖 130->140
        st_140 = _make_wk_state(
            exp_round=21, round_no=14, ps=125, gold=250, weekend_day=2,
            store_items=[{"id": 1001, "price": 25, "num": 1}],
        )
        st_140["note_egg_bought"] = True
        st_140["ps_max"] = 130
        shop_140 = _build_shop_opt(st_140, self.strategy)
        pot_cap130 = shop_140["plan_shop_potions"](125, 250, cap_override=130)
        pot_cap140 = shop_140["plan_shop_potions"](125, 250, cap_override=140)
        self.assertEqual(pot_cap130["cost"], 0)
        self.assertGreater(pot_cap140["ps_gain"], 0, f"破限 cap=140 应在 125 体继续补药延展至 140: {pot_cap140}")

    def test_p0_8_negative_ps_gacha_never_clamped_or_inverted(self) -> None:
        # 1) #1120 精力转换-弹跳（2026-12-11 实机截图实锤：消耗所有精力换 2号Lv+2）在 ps=70 时必须真实反映 -70 耗体，绝不得截断为 0.0
        st = _make_wk_state(
            exp_round=13, round_no=9, ps=70, gold=200, weekend_day=1,
            store_items=[
                {"id": 1001, "price": 25, "num": 2},
                {"id": 1002, "price": 45, "num": 1},
            ],
            gashapon_list=[
                {"idx": 1, "cfg_id": 1120, "price": 60, "mates": 0},  # 消耗所有精力(-70体)+2号Lv+2
                {"idx": 2, "cfg_id": 11, "price": 80, "mates": 0},    # 弹跳+48 (0扣体)
            ],
        )
        ev_1120, _, ps_1120 = lc.calc_gashapon_dynamic_ev(1120, 60, 0, st, strategy=self.strategy)
        self.assertEqual(ps_1120, -70)
        self.assertLess(ev_1120, 0.0, f"#1120 (耗光70体) 应保留真实负 EV，绝不能被 max(0.0) 截断翻正: {ev_1120}")

        # 2) 周六整局评估中，#1120 绝不能因买药反弹反超正常属性蛋 #11
        wk_sat = lc.evaluate_weekend_and_shop(st, self.strategy)
        by_cid = {g["cfg_id"]: g for g in wk_sat["scored_gashapon"]}
        self.assertLess(by_cid[1120]["ev"], by_cid[11]["ev"] - 25.0)
        self.assertEqual(wk_sat["scored_gashapon"][0]["cfg_id"], 11)

        # 3) 极低体力 (ps=20) + #1120 (-40体)：状态转移钳制 max(0, ...)，不抛错不产生负体力异常
        st_low = lc.clone_state_snapshot(st)
        st_low["ps"] = 20
        wk_low = lc.evaluate_weekend_and_shop(st_low, self.strategy)
        self.assertIsNotNone(wk_low["best_act"])

        # 4) 周日 #1120 (-40体) 时空顺序：先喝药(受 130 截断) 再扣 40 体，ps=110 时喝 +45 药终态只能是 130-40=90（非 110-40+45=115）
        st_sun = _make_wk_state(
            exp_round=14, round_no=10, ps=110, gold=200, weekend_day=2,
            store_items=[{"id": 1002, "price": 45, "num": 1}],
            gashapon_list=[{"idx": 1, "cfg_id": 1120, "price": 60, "mates": 0}],
        )
        shop_sun = _build_shop_opt(st_sun, self.strategy)
        pot_post = shop_sun["plan_shop_potions"](110, 140, post_ps_delta=-40)
        self.assertLessEqual(pot_post["final_ps"], 90, f"周日先喝药(封顶130)再扣40体终态不得超90: {pot_post}")

    def test_p0_9_regen_gacha_and_10151_gold_transfer(self) -> None:
        # 1) #22/#23/#24 (实机20/20样本实锤：立回 40/60/90 体 + 5天日回 10/20/30 体)：
        #    不重复多扣，且通过 regen_ps_bonus 压制后续重复买药
        st_24 = _make_wk_state(
            exp_round=13, round_no=9, ps=80, gold=200, weekend_day=1,
            store_items=[{"id": 1001, "price": 25, "num": 2}],
            gashapon_list=[{"idx": 1, "cfg_id": 24, "price": 100, "mates": 0}],
        )
        wk_24 = lc.evaluate_weekend_and_shop(st_24, self.strategy)
        g24 = wk_24["scored_gashapon"][0]
        self.assertEqual(g24["ps_gain"], 90)
        self.assertEqual(g24["regen_ps_bonus"], 45)
        self.assertGreater(g24["ev"], 85.0, f"#24 立回90+5天日回30体在80体应有强劲正EV: {g24}")
        shop_24 = _build_shop_opt(st_24, self.strategy)
        pot_no_reg = shop_24["plan_shop_potions"](75, 100, regen_ps_bonus=0)
        pot_with_reg = shop_24["plan_shop_potions"](75, 100, regen_ps_bonus=45)
        self.assertLessEqual(pot_with_reg["cost"], pot_no_reg["cost"])
        self.assertEqual(pot_with_reg["cost"], 0, f"已有45点持续回体缓冲时不应再买药双计: {pot_with_reg}")

        # 1b) W3 周日 (R21) 75 体无药无哨子进海滩：#22 立回40+日回10 > 公园回满 > 街机困难(100金+100投射)；
        #     而满血 125 体或有哨子 ID70 排队时，街机困难稳压回体防溢出
        st_beach = _make_wk_state(
            exp_round=21, round_no=14, ps=75, gold=274, weekend_day=2,
            store_items=[],
            gashapon_list=[
                {"idx": 1, "cfg_id": 22, "price": 60, "mates": 0},
                {"idx": 2, "cfg_id": 1, "price": 60, "mates": 0},
            ],
        )
        st_beach["teammate_char_ids"] = [1030, 1012, 1013, 1007, 1046]
        st_beach["props"] = {101: 935, 102: 1229, 103: 1416, 104: 753, 105: 1257, 106: 965}
        st_beach["note_egg_seen"] = True
        st_beach["note_egg_bought"] = True
        st_beach["supactor_trammel"] = {11004: 100}
        st_beach["fired_70"] = True
        st_beach["fired_71"] = True
        st_beach["minigame_list"] = [{"idx": 1, "game_id": 3, "price": 100, "mates": 0}]
        wk_b_22 = lc.evaluate_weekend_and_shop(st_beach, self.strategy)
        self.assertEqual(wk_b_22["best_act"], (6, 17), f"R21 75体无药遇#22神蛋应首选扭蛋: {wk_b_22['act_ev_map']}")
        self.assertGreater(
            wk_b_22["act_ev_map"][(1, 14)]["total_ev"],
            wk_b_22["act_ev_map"][(3, 6)]["total_ev"],
            f"R21 75体无药无哨子进海滩，公园回满应压过街机困难: {wk_b_22['act_ev_map']}",
        )
        # 有哨子 ID70 排队在海滩周二必回+40体时，75 体不应盲目去公园而应选街机困难
        st_beach_q70 = lc.clone_state_snapshot(st_beach)
        st_beach_q70["fired_70"] = False
        st_beach_q70["gashapon_list"] = [{"idx": 1, "cfg_id": 1, "price": 60, "mates": 0}]
        wk_b_q70 = lc.evaluate_weekend_and_shop(st_beach_q70, self.strategy)
        self.assertEqual(wk_b_q70["best_act"], (3, 6), f"有哨子ID70兜底时75体应选街机而非纯回体: {wk_b_q70['act_ev_map']}")
        # 满血 125 体遇 #22 不虚高，稳选街机困难
        st_beach_full = lc.clone_state_snapshot(st_beach)
        st_beach_full["ps"] = 125
        wk_b_full = lc.evaluate_weekend_and_shop(st_beach_full, self.strategy)
        self.assertEqual(wk_b_full["best_act"], (3, 6), f"满血125体不得盲选#22压过街机困难: {wk_b_full['act_ev_map']}")

        # 2) #10151 (预支300金)：状态转移写入 instant_gold=300，在 650 金任务期净 EV 强劲为正（根治旧版 -83 EV）
        st_10151 = _make_wk_state(
            exp_round=21, round_no=14, ps=90, gold=400, weekend_day=1,
            gashapon_list=[
                {"idx": 1, "cfg_id": 10151, "price": 100, "mates": 0},
                {"idx": 2, "cfg_id": 11, "price": 80, "mates": 0},
            ],
        )
        st_10151["active_gold_task"] = {"status": 1, "target": 650, "deadline_round": 31}
        wk_10151 = lc.evaluate_weekend_and_shop(st_10151, self.strategy)
        by_c = {g["cfg_id"]: g for g in wk_10151["scored_gashapon"]}
        self.assertEqual(by_c[10151]["instant_gold"], 300)
        self.assertGreater(by_c[10151]["net_ev"], 150.0, f"650金任务期 #10151 净+200金应极高 EV: {by_c[10151]}")
        self.assertEqual(wk_10151["scored_gashapon"][0]["cfg_id"], 10151)

    def test_p0_10_doumeki_blind_train_calibration_and_unified_sunday_pivot(self) -> None:
        # 1) W4 百目鬼周日盲盒加训先验已从 270~325 重标至 ~220，且自适应区间放宽至 [0.65, 1.35]
        st_dm = _make_wk_state(exp_round=27, round_no=18, ps=90, gold=200, weekend_day=1)
        st_dm["main_char_id"] = 1013
        dist_base = ev_engine.estimate_sunday_blind_train_dist(st_dm, 4, 90, sat_scored_trains=None)
        self.assertAlmostEqual(dist_base["mean_ev"], 220.0, delta=2.0)

        dist_weak = ev_engine.estimate_sunday_blind_train_dist(
            st_dm, 4, 90, sat_scored_trains=[{"non_ps_score": 88.0}] * 6
        )
        dist_strong = ev_engine.estimate_sunday_blind_train_dist(
            st_dm, 4, 90, sat_scored_trains=[{"non_ps_score": 190.0}] * 6
        )
        self.assertLess(dist_weak["mean_ev"], 185.0, f"弱盘面应明显下拉盲盒均值而非锁死 ±6.3%: {dist_weak}")
        self.assertGreater(dist_strong["mean_ev"], 255.0, f"强盘面应明显上拉盲盒均值: {dist_strong}")

        # 2) 周六抽扭蛋/打工/加训的延迟买药路线统一经 _build_sunday_pivot_ctx(pot_already_bought=False) 联合规划 inv+pot
        st_piv = _make_wk_state(
            exp_round=13, round_no=9, ps=65, gold=140, weekend_day=1,
            store_items=[
                {"id": 1001, "price": 30, "num": 1},
                {"id": 1112, "price": 105, "num": 1},
            ],
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
        )
        st_piv["note_egg_bought"] = True
        st_piv["supactor_trammel"] = {11004: 70, 21001: 70, 21002: 70, 21003: 70}
        wk_piv = lc.evaluate_weekend_and_shop(st_piv, self.strategy)
        self.assertTrue(wk_piv["act_ev_map"], "应成功生成完整周末 DP 路线")
        self.assertIsNotNone(wk_piv["best_act"])

    def test_cut3_p1_gamble_potion_and_low_ps_weekend_train_rescue(self) -> None:
        # 1) 50% 赌狗药严禁放行周日急招重打工（allow_gamble=False），稳药允许放行
        def _run_wh_unlock(store_list):
            st_u = _make_wk_state(
                exp_round=20, round_no=13, ps=35, gold=160, weekend_day=1,
                store_items=store_list,
                gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
            )
            st_u["note_egg_bought"] = False  # W3 周末需留 120 金进 W4 买彩蛋笔记，急招重打工(+240金)极值钱
            st_u["weekend_selections"][20]["status"] = 4  # 急招2倍重打工 (+240金)
            st_u["weekend_selections"][20]["total_gold"] = 240
            return lc.evaluate_weekend_and_shop(st_u, self.strategy)

        wk_gamble_only = _run_wh_unlock([{"id": 1163, "price": 45, "num": 1}])  # 仅赌狗药(+90/0)
        wk_safe_pot = _run_wh_unlock([{"id": 1003, "price": 65, "num": 1}])     # 稳药(+70体 -> 105>=40)
        self.assertNotIn(
            "重打工",
            wk_gamble_only["act_ev_map"][(6, 17)]["compact"],
            f"赌狗药严禁放行低体急招重打工: {wk_gamble_only['act_ev_map'][(6, 17)]}",
        )
        self.assertIn(
            "重打工",
            wk_safe_pot["act_ev_map"][(6, 17)]["compact"],
            f"稳药应放行低体急招重打工: {wk_safe_pot['act_ev_map'][(6, 17)]}",
        )

        # 2) 低体百目鬼加训（周六 & 周日）：商店有稳药能拉至 >=50 体时，模拟清零失败率显著提升加训路线 EV
        for wk_day in (1, 2):
            def _eval_low_ps_dm(with_safe_pot: bool):
                st_t = _make_wk_state(
                    exp_round=20 if wk_day == 1 else 21,
                    round_no=13 if wk_day == 1 else 14,
                    ps=35,
                    gold=180,
                    weekend_day=wk_day,
                    store_items=[{"id": 1001, "price": 25, "num": 1}] if with_safe_pot else [],
                    gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
                )
                st_t["weekend_train"] = True
                st_t["weekend_train_cmds"] = [
                    _make_cmd(1, {101: 90, 105: 35}, ps=-4, fail_rate=25, mate_ids=[1007], mate_count=1),
                    _make_cmd(2, {102: 20}, ps=-4, fail_rate=25),
                    _make_cmd(3, {103: 20}, ps=-4, fail_rate=25),
                    _make_cmd(4, {104: 20}, ps=-4, fail_rate=25),
                    _make_cmd(5, {105: 20}, ps=-4, fail_rate=25),
                    _make_cmd(6, {106: 20}, ps=4, fail_rate=0),
                ]
                return lc.evaluate_weekend_and_shop(st_t, self.strategy)

            wk_no = _eval_low_ps_dm(False)
            wk_yes = _eval_low_ps_dm(True)
            ev_no = wk_no["act_ev_map"][(0, 1)]["total_ev"]
            ev_yes = wk_yes["act_ev_map"][(0, 1)]["total_ev"]
            self.assertGreater(ev_yes, ev_no + 25.0, f"wk_day={wk_day} 喝稳药清零25%失败率应显著提升加训EV: {ev_yes} vs {ev_no}")

        # 8) 周日低体百目鬼加训在 650 金任务高边际金价期（plan_shop_potions 仅按纯体力拒买时），
        #    仍能回退至 _find_cheapest_safe_rescue_potions 按总路线 EV 救回高收益训练
        st_sun_res = _make_wk_state(
            exp_round=21, round_no=14, ps=35, gold=400, weekend_day=2,
            store_items=[{"id": 1001, "price": 25, "num": 1}],
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
        )
        st_sun_res["active_gold_task"] = {"status": 1, "target": 650, "deadline_round": 31}
        st_sun_res["weekend_train"] = True
        st_sun_res["weekend_train_cmds"] = [
            _make_cmd(1, {101: 180, 105: 70}, ps=-4, fail_rate=30, mate_ids=[1007, 1030], mate_count=2),
            _make_cmd(2, {102: 20}, ps=-4, fail_rate=30),
            _make_cmd(3, {103: 20}, ps=-4, fail_rate=30),
            _make_cmd(4, {104: 20}, ps=-4, fail_rate=30),
            _make_cmd(5, {105: 20}, ps=-4, fail_rate=30),
            _make_cmd(6, {106: 20}, ps=4, fail_rate=0),
        ]
        st_sun_res_no_pot = lc.clone_state_snapshot(st_sun_res)
        st_sun_res_no_pot["store_items"] = []
        wk_res_yes = lc.evaluate_weekend_and_shop(st_sun_res, self.strategy)
        wk_res_no = lc.evaluate_weekend_and_shop(st_sun_res_no_pot, self.strategy)
        self.assertGreater(
            wk_res_yes["act_ev_map"][(0, 1)]["total_ev"],
            wk_res_no["act_ev_map"][(0, 1)]["total_ev"] + 30.0,
            f"650金任务期周日低体大爆加训应回退买25金稳药清零30%失败率: {wk_res_yes['act_ev_map'][(0, 1)]} vs {wk_res_no['act_ev_map'][(0, 1)]}",
        )
        self.assertIn("精力饮料", wk_res_yes["act_ev_map"][(0, 1)]["compact"])

        # 9) E2_def 透传 exclude_item_counts：周六低体百目鬼加训买走唯一稳药后，周日盲盒分支不得重复购入已售罄稳药
        st_e2_ex = _make_wk_state(
            exp_round=20, round_no=13, ps=42, gold=240, weekend_day=1,
            store_items=[{"id": 1002, "price": 45, "num": 1}],  # 42 + 45 - 4 = 83体，健康体下周日走盲盒而非野餐
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
        )
        st_e2_ex["note_egg_bought"] = False
        st_e2_ex["weekend_selections"][17]["status"] = 2  # 扭蛋打折保留至周日
        st_e2_ex["weekend_train"] = True
        st_e2_ex["weekend_train_cmds"] = [
            _make_cmd(1, {101: 120, 105: 50}, ps=-4, fail_rate=18, mate_ids=[1007], mate_count=1),
            _make_cmd(2, {102: 20}, ps=-4, fail_rate=18),
            _make_cmd(3, {103: 20}, ps=-4, fail_rate=18),
            _make_cmd(4, {104: 20}, ps=-4, fail_rate=18),
            _make_cmd(5, {105: 20}, ps=-4, fail_rate=18),
            _make_cmd(6, {106: 20}, ps=4, fail_rate=0),
        ]
        wk_e2_1 = lc.evaluate_weekend_and_shop(st_e2_ex, self.strategy)
        st_e2_ex2 = lc.clone_state_snapshot(st_e2_ex)
        st_e2_ex2["store_items"] = [{"id": 1002, "price": 45, "num": 2}]
        wk_e2_2 = lc.evaluate_weekend_and_shop(st_e2_ex2, self.strategy)
        # num=1 时周六买走唯一 1 瓶后周日盲盒分支(含 E2_def)无药可买，总 EV 严格低于 num=2
        self.assertIn("盲盒", wk_e2_1["act_ev_map"][(0, 1)]["compact"])
        self.assertLess(
            wk_e2_1["act_ev_map"][(0, 1)]["total_ev"],
            wk_e2_2["act_ev_map"][(0, 1)]["total_ev"] - 3.0,
            f"唯一稳药被周六加训买走后周日不得重复购买: num=1 {wk_e2_1['act_ev_map'][(0, 1)]} vs num=2 {wk_e2_2['act_ev_map'][(0, 1)]}",
        )

    def test_cut3_p1_gacha_lock_crit_and_net_ev_alignment(self) -> None:
        # 3) 锁训蛋 #104(意识106) 透传 strategy 感知 focus_bonus 且按 calc_raw_cap_headroom 算容量
        st_lock = _make_wk_state(exp_round=20, round_no=13, ps=90, gold=180)
        st_lock["props"] = {101: 1300, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1450}
        st_lock["prop_max"] = {101: 1800, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1600}
        strat_f = json.loads(json.dumps(self.strategy))
        strat_f["_focus_override"] = (106, 1.25)
        ev_l_base, tag_l_base, _ = lc.calc_gashapon_dynamic_ev(104, 100, 0, st_lock, strategy=self.strategy)
        ev_l_foc, _, _ = lc.calc_gashapon_dynamic_ev(104, 100, 0, st_lock, strategy=strat_f)
        self.assertNotIn("已满+0", tag_l_base)
        self.assertGreater(ev_l_foc, ev_l_base + 20.0, f"锁训蛋 #104 必须透传 strategy 感知 focus=106: {ev_l_foc} vs {ev_l_base}")

        # 4) #28 暴击器材蛋排除 NON_CRIT_EQUIPMENT_IDS (11004/11005)
        st_crit = _make_wk_state(exp_round=20, round_no=13, ps=90, gold=180)
        st_crit["supactor_trammel"] = {11004: 100, 11005: 100}
        ev_28_noncrit, _, _ = lc.calc_gashapon_dynamic_ev(28, 100, 0, st_crit, strategy=self.strategy)
        st_crit["supactor_trammel"] = {11004: 100, 21001: 100, 21002: 100, 21003: 100}
        ev_28_crit, _, _ = lc.calc_gashapon_dynamic_ev(28, 100, 0, st_crit, strategy=self.strategy)
        self.assertLess(ev_28_noncrit, ev_28_crit - 15.0, "#28 暴击率蛋必须排除 11004/11005 非暴击器材")

        # 5) sat_single_ev_map 扭蛋与打工统一净 EV（含金币机会成本）
        st_net = _make_wk_state(
            exp_round=13, round_no=9, ps=90, gold=200, weekend_day=1,
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
        )
        wk_net = lc.evaluate_weekend_and_shop(st_net, self.strategy)
        g11 = wk_net["scored_gashapon"][0]
        self.assertAlmostEqual(
            wk_net["act_ev_map"][(6, 17)]["sat_ev"],
            g11["net_ev"],
            delta=0.2,
            msg="sat_single_ev_map 扭蛋应使用含金价成本的 net_ev 与打工量纲对齐",
        )

        # 6) find_best_stamina_potion 在 W6 高体(ps=96) 过滤尾段废体，不推荐买药
        st_w6_pot = _make_wk_state(exp_round=42, round_no=26, ps=96, gold=200, weekend_day=2)
        pot_pick = lc.find_best_stamina_potion(
            [{"id": 1001, "price": 25, "num": 1}], 200, 96, 130, 75, allow_gamble=False, state=st_w6_pot
        )
        self.assertIsNone(pot_pick, f"W6 ps=96 超过决赛2训需求时 find_best_stamina_potion 必须过滤废体: {pot_pick}")

    def test_cut3_p1_sunday_10151_blocks_pre_spending_future_gold(self) -> None:
        # 7) 周日(W2~W6) #10151 禁止把尚未到账的 +300 金提前花在本周商店
        st_sun_10151 = _make_wk_state(
            exp_round=21, round_no=14, ps=60, gold=100, weekend_day=2,
            store_items=[
                {"id": 1112, "price": 105, "num": 1},
                {"id": 1001, "price": 30, "num": 1},
            ],
            gashapon_list=[{"idx": 1, "cfg_id": 10151, "price": 100, "mates": 0}],
        )
        st_sun_10151["active_gold_task"] = {"status": 1, "target": 650, "deadline_round": 31}
        st_sun_10151["supactor_trammel"] = {11004: 70, 21001: 70, 21002: 70}
        wk_s10151 = lc.evaluate_weekend_and_shop(st_sun_10151, self.strategy)
        self.assertEqual(wk_s10151["best_act"], (6, 17))
        self.assertEqual(
            wk_s10151["recommended_shop_buys"],
            [],
            f"周日 gold=100 抽 #10151 现钱已归零，严禁透支未到账的 300 金提前买店: {wk_s10151['recommended_shop_buys']}",
        )


class TestCut4CalendarFacilityWhistleAndP1(unittest.TestCase):
    """第四刀回归：海滩冻结 DP 与日历(R26/R10/R24)、哨子/非暴击/经理同口径、R48 rem=0、周六→周日状态递推与剩余 P1 扫尾。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_p0_11_beach_dp_freeze_and_calendar_r26_r10_r24(self) -> None:
        # 1) 海滩锁 Lv5 实机窗口为 R22~R25 共 4 训（R26 周五恢复常规等级），R01 掩码应有 4 个 0 与 23 个 1
        st_r01 = _make_state(exp_round=1, round_no=1, ps=130)
        mask = lc.build_future_train_harvest_mask(st_r01)
        self.assertEqual(len(mask), 27)
        self.assertEqual(mask.count(0), 4)
        self.assertEqual(sum(mask), 23)

        # 2) expected_harvest_turns_with_mask 在海滩冻结回合 (mask==0) 严格不推进升级 dp：
        #    [0,0,0,0,1,1,1,1] 与 [1,1,1,1] 对任意 n_clicks 必须严格恒等，消除海滩前设施 EV 被低估 3~4 倍！
        for n_c in (0, 1, 2, 3):
            h_beach_prefix = lc.expected_harvest_turns_with_mask(n_c, [0, 0, 0, 0, 1, 1, 1, 1], 0.25)
            h_pure_active = lc.expected_harvest_turns_with_mask(n_c, [1, 1, 1, 1], 0.25)
            self.assertAlmostEqual(h_beach_prefix, h_pure_active, places=8)
        # 边界：若 n_clicks > 活跃回合数，绝不能靠海滩 0 回合凑满
        self.assertEqual(lc.expected_harvest_turns_with_mask(5, [0, 0, 0, 0, 1, 1, 1, 1], 0.25), 0.0)

        # 3) count_training_days_in_window 纳入 R10 与 R24 两个实机训练日
        self.assertEqual(lc.count_training_days_in_window(9, 4, has_sat_train=False), 4)   # R09, R10, R11, R12
        self.assertEqual(lc.count_training_days_in_window(22, 5, has_sat_train=False), 5)  # R22, R23, R24, R25, R26
        self.assertEqual(lc.count_training_days_in_window(10, 1, has_sat_train=False), 1)
        self.assertEqual(lc.count_training_days_in_window(24, 1, has_sat_train=False), 1)

    def test_p0_12_whistle_noncrit_unification_r46_zero_and_manager_sync(self) -> None:
        # 1) 非百目鬼 R46 末训：哨子 (11004)、吱神 (11005) 与暴击卡熟练度推进均严格归零（无虚空 +29 EV）
        st_r46 = _make_state(exp_round=46, round_no=28, ps=80)
        st_r46["props"] = {k: 1300 for k in range(101, 107)}
        st_r46["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_r46["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        st_r46["supactor_card_to_cfg"] = {1: 11004, 2: 11005, 3: 32003}
        st_r46["supactor_card_trammel"] = {1: 60, 2: 40, 3: 60}
        st_r46["supactor_trammel"] = {11004: 60, 11005: 40, 32003: 60}
        cmd_plain = _make_cmd(1, {101: 40}, ps=0)
        cmd_with_cards = _make_cmd(
            1, {101: 40}, ps=0,
            sup_cards=[{"card_id": 1, "val": 0}, {"card_id": 2, "val": 0}, {"card_id": 3, "val": 0}],
            sup_count=3,
        )
        sc_plain = next(x for x in lc.score_training_turn(st_r46, [cmd_plain], self.strategy) if x["idx"] == 1)["score"]
        sc_cards = next(x for x in lc.score_training_turn(st_r46, [cmd_with_cards], self.strategy) if x["idx"] == 1)["score"]
        self.assertAlmostEqual(sc_cards, sc_plain, delta=0.1, msg="非百目鬼 R46 末训涨熟练度/哨子冲线必须严格归零")

        # 1b) 非百目鬼中途续接日志 (exp_round=46, round_no=26 且无 card_tram 回退人头模型)：exp_r_top>=46 同样严格归零
        st_r46_mid = _make_state(exp_round=46, round_no=26, ps=80)
        st_r46_mid["props"] = {k: 1300 for k in range(101, 107)}
        st_r46_mid["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_r46_mid["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        st_r46_mid["supactor_card_trammel"] = {}
        cmd_fb_plain = _make_cmd(1, {101: 40}, ps=0)
        cmd_fb_cards = _make_cmd(1, {101: 40}, ps=0, sup_cards=[], sup_count=2)
        sc_fb_plain = next(x for x in lc.score_training_turn(st_r46_mid, [cmd_fb_plain], self.strategy) if x["idx"] == 1)["score"]
        sc_fb_cards = next(x for x in lc.score_training_turn(st_r46_mid, [cmd_fb_cards], self.strategy) if x["idx"] == 1)["score"]
        self.assertAlmostEqual(sc_fb_cards, sc_fb_plain, delta=0.1, msg="非百目鬼 R46 即使 round<28 且无 card_tram 也必须归零人头分")

        # 2) 11005 吱神训练端与商店端统一 0.0 EV；11004 哨子训练端与商店端严格同源（消除 4.3× 分裂）
        st_mid = _make_state(exp_round=16, round_no=10, ps=100)
        st_mid["props"] = {k: 1300 for k in range(101, 107)}
        st_mid["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_mid["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        st_mid["supactor_card_to_cfg"] = {1: 11004, 2: 11005}
        st_mid["supactor_card_trammel"] = {1: 39, 2: 39}
        st_mid["supactor_trammel"] = {11004: 39, 11005: 39}
        cmd_base = _make_cmd(1, {101: 40}, ps=0)
        cmd_11005 = _make_cmd(1, {101: 40}, ps=0, sup_cards=[{"card_id": 2, "val": 0}], sup_count=1)
        cmd_11004 = _make_cmd(1, {101: 40}, ps=0, sup_cards=[{"card_id": 1, "val": 0}], sup_count=1)
        s_base = next(x for x in lc.score_training_turn(st_mid, [cmd_base], self.strategy) if x["idx"] == 1)["score"]
        s_11005 = next(x for x in lc.score_training_turn(st_mid, [cmd_11005], self.strategy) if x["idx"] == 1)["score"]
        s_11004 = next(x for x in lc.score_training_turn(st_mid, [cmd_11004], self.strategy) if x["idx"] == 1)["score"]
        self.assertAlmostEqual(s_11005, s_base, delta=0.1, msg="11005 吱神训练端应与商店端统一为 0 EV")
        rem_after = max(0, lc.get_remaining_trains(st_mid) - 1)
        shop_w_ev, _ = ev_engine._eval_single_card_trammel_gain_ev(
            11004, 39, 13, rem_after, st_mid, self.strategy["weights"],
            whistle_70_ev=10.0, whistle_100_ev=12.0, strategy=self.strategy,
        )
        self.assertAlmostEqual(s_11004 - s_base, shop_w_ev, delta=0.15, msg="11004 口哨训练端与商店端必须 1.0x 严格同源")

        # 3) 商店/扭蛋端哨子 50->100 双跨线同时计入 70 与 100 两段里程碑（不再被 elif 吞掉 70 线）
        ev_50_100, tag_50_100 = ev_engine._eval_single_card_trammel_gain_ev(
            11004, 50, 50, 18, st_mid, self.strategy["weights"],
            whistle_70_ev=10.0, whistle_100_ev=12.0, strategy=self.strategy,
        )
        ev_75_100, _ = ev_engine._eval_single_card_trammel_gain_ev(
            11004, 75, 25, 18, st_mid, self.strategy["weights"],
            whistle_70_ev=10.0, whistle_100_ev=12.0, strategy=self.strategy,
        )
        self.assertIn("哨➔70", tag_50_100)
        self.assertIn("哨➔100", tag_50_100)
        self.assertGreater(ev_50_100 - ev_75_100, 15.0, f"50->100 双跨线不得吞掉 70 线里程碑: {ev_50_100} vs {ev_75_100}")

        # 4) 经理+满熟4破哨子同框在 9 爆后：2.5 格期望 EV (71.25) 严格小于整管 3 格 (85.5)，无 sync_save_ev (+26) 双计
        st_9b = _make_state(exp_round=31, round_no=20, ps=100)
        st_9b["props"] = {k: 1300 for k in range(101, 107)}
        st_9b["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_9b["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        st_9b["mgr_explosive"] = 9
        st_9b["mgr_energy"] = 0
        st_9b["whistle_awake_level"] = 3
        st_9b["whistle_break_level"] = 4
        st_9b["supactor_card_to_cfg"] = {1: 11004}
        st_9b["supactor_card_trammel"] = {1: 100}
        st_9b["supactor_trammel"] = {11004: 100}
        cmd_nomgr = _make_cmd(1, {101: 40}, ps=0, is_manager=False)
        cmd_sync = _make_cmd(1, {101: 40}, ps=0, is_manager=True, sup_cards=[{"card_id": 1, "val": 0}], sup_count=1)
        sc_nomgr = next(x for x in lc.score_training_turn(st_9b, [cmd_nomgr], self.strategy) if x["idx"] == 1)["score"]
        sc_sync = next(x for x in lc.score_training_turn(st_9b, [cmd_sync], self.strategy) if x["idx"] == 1)["score"]
        # 差值含经理合训队友加点，这里直接比对纯经理+哨子同框净增量（无主控/队友天赋加点时 cmd_nomgr vs cmd_sync）
        # 用非队友拉人白板主控确保无多余队友乘区干扰
        st_9b["main_char_id"] = 0
        st_9b["teammate_char_ids"] = []
        sc_nomgr_pure = next(x for x in lc.score_training_turn(st_9b, [cmd_nomgr], self.strategy) if x["idx"] == 1)["score"]
        sc_sync_pure = next(x for x in lc.score_training_turn(st_9b, [cmd_sync], self.strategy) if x["idx"] == 1)["score"]
        # mgr_w 应为 2.5 * 28.5 = 71.25（不含 +26 双计，严格低于整管 3 格 85.5 + 经理合训基础加点）
        self.assertLess(sc_sync_pure - sc_nomgr_pure, 85.5 + 55.0)
        self.assertEqual(self.strategy["weights"]["manager_sync_3bar_save_turn_bonus"], 0.0)
        self.assertEqual(self.strategy["weights"]["manager_sync_2bar_save_turn_bonus"], 0.0)

    def test_cut4_p1_r48_rem0_and_sat_to_sun_state_propagation(self) -> None:
        # 1) R48 百目鬼清仓：外出扭蛋 / 街机 / 末周买书均传 rem_trains=0（无 0.72 近顶折扣，精确终局 w_1200）
        st_r48 = _make_wk_state(
            exp_round=48, round_no=29, ps=80, gold=200, weekend_day=1,
            store_items=[{"id": 1102, "price": 75, "num": 1}],  # 意识+40
        )
        st_r48["main_char_id"] = 1013  # 百目鬼
        st_r48["weekend_train"] = True
        st_r48["props"] = {101: 1560, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1100}
        st_r48["prop_max"] = {101: 1600, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1800}
        ev_g16_r48, _, _ = lc.calc_gashapon_dynamic_ev(16, 100, 0, st_r48, strategy=self.strategy)
        self.assertAlmostEqual(ev_g16_r48, 72.0, delta=0.5, msg="R48 百目鬼外出扭蛋必须按 rem_trains=0 计价，无 0.72 折扣")
        shop_r48 = _build_shop_opt(st_r48, self.strategy)
        fin_stat = shop_r48["plan_final_shop_stats"](200)
        self.assertAlmostEqual(fin_stat["ev"], 80.0, delta=0.5, msg="R48 末周买书必须按 rem_trains=0 计 2.0x 终局权重")

        # 2) 周六→周日状态递推：#27 设满 +30 哨子增益，#99 多卡未满时不虚报 35
        st_wg = _make_wk_state(exp_round=13, round_no=9, ps=90, gold=200)
        st_wg["supactor_trammel"] = {11004: 50, 21001: 50, 21002: 50, 21003: 50, 21004: 50}
        self.assertEqual(ev_engine._estimate_gasha_whistle_gain(27, st_wg), 30)
        self.assertEqual(ev_engine._estimate_gasha_whistle_gain(99, st_wg), 10)

        # 3) 周六/周日抽 #82 彩蛋笔记后，后续估值自动按 note_egg_bought=True 解除底仓高金价
        for exp_r, rnd, wd, gold, delta in ((20, 13, 1, 260, 0.5), (21, 14, 2, 220, 0.2)):
            with self.subTest(weekend_day=wd):
                st_82 = _make_wk_state(
                    exp_round=exp_r, round_no=rnd, ps=90, gold=gold, weekend_day=wd,
                    gashapon_list=[{"idx": 1, "cfg_id": 82, "price": 120, "mates": 0}],
                )
                st_82["note_egg_bought"] = False
                st_82_pre = lc.clone_state_snapshot(st_82)
                st_82_pre["note_egg_bought"] = True
                wk_82 = lc.evaluate_weekend_and_shop(st_82, self.strategy)
                wk_82_pre = lc.evaluate_weekend_and_shop(st_82_pre, self.strategy)
                self.assertAlmostEqual(
                    wk_82["act_ev_map"][(6, 17)]["total_ev"],
                    wk_82_pre["act_ev_map"][(6, 17)]["total_ev"],
                    delta=delta,
                    msg=f"wd={wd} 抽 #82 后必须传播 note_egg_bought=True",
                )

    def test_cut4_p1_sunday_special_arcade_boat_and_no_double_broke_pen(self) -> None:
        # 4) 周日特级街机 sun_spec_mg 且周六驻留队友绝不泄露进周日 EV
        st_mg = _make_wk_state(
            exp_round=13, round_no=9, ps=100, gold=90, weekend_day=1,
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
        )
        st_mg["note_egg_bought"] = True
        st_mg["weekend_selections"][6] = {"sel_id": 6, "status": 3, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0}
        st_mg["minigame_list"] = [
            {"idx": 1, "game_id": 1, "price": 60, "mates": 0},
            {"idx": 2, "game_id": 4, "price": 150, "mates": 3},
        ]
        wk_mg = lc.evaluate_weekend_and_shop(st_mg, self.strategy)
        st_mg_0m = lc.clone_state_snapshot(st_mg)
        st_mg_0m["minigame_list"][1]["mates"] = 0
        wk_mg_0m = lc.evaluate_weekend_and_shop(st_mg_0m, self.strategy)
        self.assertIn("特级", wk_mg["act_ev_map"][(8, 19)]["compact"])
        self.assertAlmostEqual(
            wk_mg["act_ev_map"][(8, 19)]["total_ev"],
            wk_mg_0m["act_ev_map"][(8, 19)]["total_ev"],
            delta=0.2,
            msg="周六特级街机驻留队友周日会刷新，严禁泄露进周日特级街机 EV",
        )

        # 4b) D4 划船特活周日托底不重复吃双倍
        st_d4 = _make_wk_state(
            exp_round=20, round_no=13, ps=70, gold=40, weekend_day=1,
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
        )
        st_d4["main_char_id"] = 1013
        st_d4["char_talents"] = {1013: {10132: 1}}
        st_d4["weekend_train"] = True
        st_d4["weekend_train_cmds"] = [_make_cmd(i, {100 + i: 20}, ps=-4) for i in range(1, 7)]
        st_d4["weekend_selections"][13]["status"] = 3
        wk_d4 = lc.evaluate_weekend_and_shop(st_d4, self.strategy)
        self.assertIn((1, 13), wk_d4["act_ev_map"])

        # 5) 周日单步取消 no_work_broke_pen=-16.0 双计
        st_sun_nb = _make_wk_state(exp_round=21, round_no=14, ps=50, gold=40, weekend_day=2)
        st_sun_nb["note_egg_bought"] = False
        wk_sun_nb = lc.evaluate_weekend_and_shop(st_sun_nb, self.strategy)
        exp_rest_ev = round(
            ev_engine.calc_stamina_potential_delta(50, 120, st_sun_nb, is_weekend=True)
            + lc.calc_keep_gold_ev(40, st_sun_nb),
            1,
        )
        self.assertAlmostEqual(
            wk_sun_nb["act_ev_map"][(1, 14)]["total_ev"],
            exp_rest_ev,
            delta=0.2,
            msg="周日野餐不再重复扣除 no_work_broke_pen=-16.0",
        )

    def test_cut4_p1_facility_trammel_r44_buff_and_misc_fixes(self) -> None:
        # 6) 设施书乘 w_1200 + _eval_single_card_trammel_gain_ev 触顶归零 + R44 高体不买特训牛奶
        st_f1200 = _make_state(exp_round=35, round_no=22, ps=90)
        st_f1200["props"] = {101: 750, 102: 1300, 103: 1300, 104: 1300, 105: 1300, 106: 1300}
        d_under = lc.calc_facility_level_step_net_ev(1, 2, st_f1200, self.strategy)
        d_over = lc.calc_facility_level_step_net_ev(2, 2, st_f1200, self.strategy)
        self.assertGreater(d_under, d_over * 1.4, f"设施单步净 EV 必须乘 w_1200 倾斜未过线维: {d_under} vs {d_over}")

        st_tr_cap = _make_state(exp_round=16, round_no=10, ps=90)
        st_tr_cap["props"] = {k: 1700 for k in range(101, 107)}
        st_tr_cap["prop_max"] = {k: 1700 for k in range(101, 107)}
        ev_capped_card, _ = ev_engine._eval_single_card_trammel_gain_ev(
            32003, 50, 15, 16, st_tr_cap, self.strategy["weights"], strategy=self.strategy
        )
        self.assertEqual(ev_capped_card, 0.0, "主副维全满顶时器材熟练度增量应衰减归零")

        st_r44_buff = _make_state(exp_round=44, round_no=27, ps=90, gold=140)
        st_r44_buff["store_items"] = [{"id": 1191, "price": 80, "num": 1}]
        tip_r44 = lc.format_weekday_shop_tip(st_r44_buff, scored_cmds=[{"idx": 1, "score": 120.0, "cmd": _make_cmd(1, {101: 40})}])
        self.assertNotIn("特训牛奶", tip_r44, f"R44 高体不应浪费 80 金买特训牛奶: {tip_r44}")

        # 7) calc_keep_gold_ev 用 infer_exp_round；哨子可弹窗口排 5/12；望月 Lv3 精确 60 体线；V_ps 覆盖 R45/R47
        st_infer = _make_state(exp_round=0, round_no=14, ps=90, gold=120)
        st_infer["round_type"] = 2
        st_infer["weekend_day"] = 2
        self.assertEqual(lc.calc_keep_gold_ev(120, st_infer), lc.calc_keep_gold_ev(120, {**st_infer, "exp_round": lc.infer_exp_round(st_infer)}))

        for fri_r in (5, 12):
            st_fri = _make_state(exp_round=fri_r, round_no=5, ps=80)
            st_fri["round_type"] = 1
            st_fri["supactor_trammel"] = {11004: 75}
            ctx_fri = lc.get_upcoming_schedule_context(st_fri)
            self.assertEqual(ctx_fri["weekday_next_turn_heal"], 0, f"周五 R{fri_r} 后进周末，不可误判下训前立刻弹哨子 ID70")

        st_mo3 = _make_state(exp_round=16, round_no=10, ps=60)
        st_mo3["main_char_id"] = 1046
        st_mo3["teammate_char_ids"] = [1012, 1007, 1013, 1030]
        st_mo3["char_talents"] = {1012: {101201: 3}}
        st_mo3_59 = lc.clone_state_snapshot(st_mo3)
        st_mo3_59["ps"] = 59
        cmd_mo = _make_cmd(1, {101: 50}, mate_ids=[1012, 1007], mate_count=2, ps=0)
        ev_mo_60, _ = lc.calc_lineup_teammate_ev(st_mo3, cmd_mo, 50.0, 1, st_mo3["props"], st_mo3["prop_max"], st_mo3["growth_rates"], self.strategy["weights"], strategy=self.strategy)
        ev_mo_59, _ = lc.calc_lineup_teammate_ev(st_mo3_59, cmd_mo, 50.0, 1, st_mo3_59["props"], st_mo3_59["prop_max"], st_mo3_59["growth_rates"], self.strategy["weights"], strategy=self.strategy)
        self.assertGreater(ev_mo_60, ev_mo_59 + 1.0, "望月 Lv3 在 ps=60 必须激活精准配表 60 体线（非旧线性 61）")

        st_r45 = _make_state(exp_round=45, round_no=27, ps=90)
        self.assertEqual(ev_engine.calc_stamina_potential_delta(85, 95, st_r45, is_weekend=False), 0.0)
        st_r47_dm = _make_state(exp_round=47, round_no=28, ps=65)
        st_r47_dm["main_char_id"] = 1013
        self.assertEqual(ev_engine.calc_stamina_potential_delta(60, 70, st_r47_dm, is_weekend=False), 0.0)


class TestInvariantCut1PureValuation(unittest.TestCase):
    """不变量修复第 1 刀回归：纯估值子函数单调性、C0 平滑衰减与边界防御（12 项反例守卫）。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_cut1_cap_proximity_smooth_and_stat_gain_monotonic(self) -> None:
        # 1) PROP-10: _calc_train_cap_proximity_mult 在 0.92 处 C0 连续平滑无 -30% 断崖
        m_1471 = ev_engine._calc_train_cap_proximity_mult(1471, 1600, 0.92, rem_trains=5)
        m_1472 = ev_engine._calc_train_cap_proximity_mult(1472, 1600, 0.92, rem_trains=5)
        m_1473 = ev_engine._calc_train_cap_proximity_mult(1473, 1600, 0.92, rem_trains=5)
        self.assertEqual(m_1471, 1.0)
        self.assertEqual(m_1472, 1.0)
        self.assertLess(m_1473, 1.0)
        self.assertLess(m_1472 - m_1473, 0.01)

        # 2) SYM-14 / PROP-01: 固定状态 raw_gain 严格单调非减，街机普通台(+70) 稳胜简单台(+60)
        st_mg = _make_wk_state(exp_round=27, round_no=18, ps=90, gold=180)
        st_mg["props"] = {k: 1455 for k in range(101, 107)}
        st_mg["prop_max"] = {k: 1600 for k in range(101, 107)}
        ev_easy, _, _ = ev_engine.calc_minigame_dynamic_ev(1, 60, 0, st_mg, self.strategy)
        ev_norm, _, _ = ev_engine.calc_minigame_dynamic_ev(2, 80, 0, st_mg, self.strategy)
        self.assertGreater(ev_norm, ev_easy)

        # 3) SYM-02: rem_trains=0 毕业清仓，>=1200 奇数被 //2 吞掉时与偶数同等 real_gain 严格同 EV
        ev2, r2 = ev_engine.calc_stat_gain_ev(101, 2, {101: 1200}, {101: 2000}, rem_trains=0)
        ev3, r3 = ev_engine.calc_stat_gain_ev(101, 3, {101: 1200}, {101: 2000}, rem_trains=0)
        self.assertEqual((r2, ev2), (1, 2.0))
        self.assertEqual((r3, ev3), (1, 2.0))

    def test_cut1_beach_need_story_risk_whistle_doumeki_and_defenses(self) -> None:
        # 4) PROP-07: 海滩周 train_up_need==0 回退真实升级门槛
        st_beach = _make_state(exp_round=23, round_no=15, ps=90)
        st_beach["focus_levels"] = {i: 5 for i in range(1, 7)}
        st_beach["base_focus_levels"] = {i: 1 for i in range(1, 7)}
        st_beach["train_counts"] = {i: 0 for i in range(1, 7)}
        st_beach["train_up_need"] = {i: 0 for i in range(1, 7)}
        st_true = dict(st_beach, train_up_need={i: 3 for i in range(1, 7)})
        self.assertEqual(
            ev_engine.calc_shop_facility_book_p5_ev(13010, st_beach, self.strategy)["ev"],
            ev_engine.calc_shop_facility_book_p5_ev(13010, st_true, self.strategy)["ev"],
        )

        # 5) PROP-08: 剧情事件 low_ps_risk 乘以失败概率，99.9% +30 稳胜 100% +25
        st_ev = _make_state(exp_round=15, round_no=10, ps=60)
        st_ev["props"] = {k: 1200 for k in range(101, 107)}
        fake_db = {
            "999999": {
                "branches": {
                    "1": {"ps": 0, "coins": 0, "props": {"101": 30}, "max_props": {}, "win_rate": 0.999, "fail_ps": -10, "label": "高胜率"},
                    "2": {"ps": 0, "coins": 0, "props": {"101": 25}, "max_props": {}, "win_rate": 1.0, "fail_ps": 0, "label": "确定低"},
                }
            }
        }
        opts = {o["b_idx"]: o["ev"] for o in ev_engine.evaluate_story_event("999999", "测试", st_ev, self.strategy, fake_db)["scored_options"]}
        self.assertGreater(opts["1"], opts["2"])

        # 6) PROP-14: 口哨 11004 跨 70 线严格单调且 rem_turns 软衰减
        st_w = _make_state(exp_round=10, round_no=7, ps=90)
        st_w["fired_70"] = True
        st_w["fired_71"] = False
        st_w["whistle_break_level"] = 4
        ev_69, _ = ev_engine._eval_single_card_trammel_gain_ev(11004, 69, 31, 15, st_w, self.strategy["weights"])
        ev_70, _ = ev_engine._eval_single_card_trammel_gain_ev(11004, 70, 30, 15, st_w, self.strategy["weights"])
        self.assertGreaterEqual(ev_69, ev_70)
        ev_r2, _ = ev_engine._eval_single_card_trammel_gain_ev(11004, 50, 13, 2, st_w, self.strategy["weights"])
        self.assertGreater(ev_r2, 0.0)

        # 7) PROP-19: 百目鬼决赛周五 R46 触发次日 R48 加训低体风险
        st_r46 = _make_state(exp_round=46, round_no=28, ps=50)
        st_r46["teammate_char_ids"] = [1013, 1046, 1020, 1001]
        sc_r46 = lc.score_training_turn(st_r46, [_make_cmd(1, {101: 30, 105: 10}, ps=-25)], self.strategy)
        self.assertIn("周六加训低体风险", next(x for x in sc_r46 if x["idx"] == 1)["reasons"])

        # 8) SYM-05 / SYM-09 / SYM-11 / PROP-15 / PROP-17
        self.assertGreater(500.0 - ev_engine.calc_train_fail_penalty(500.0, 100), 10.0 - ev_engine.calc_train_fail_penalty(10.0, 100))
        opt_d = ev_engine.calc_equip_trammel_option_ev(65, 5, 15, self.strategy["weights"], fractional_step=True, discrete_train_step=13)
        self.assertAlmostEqual(opt_d["ev"], opt_d["rb_ev"] + opt_d["gd_ev"], places=6)

        st_cap = _make_state(exp_round=10, round_no=7, ps=90)
        st_cap["props"] = {k: 1600 for k in range(101, 107)}
        st_cap["prop_max"] = {k: 1600 for k in range(101, 107)}
        c_mgr = _make_cmd(1, {101: 20}, is_manager=True)
        c_nom = _make_cmd(1, {101: 20}, is_manager=False)
        sc_cap = lc.score_training_turn(st_cap, [c_mgr, c_nom], self.strategy)
        self.assertEqual(
            next(x["score"] for x in sc_cap if x["idx"] == 1 and x["cmd"]["is_manager"]),
            next(x["score"] for x in sc_cap if x["idx"] == 1 and not x["cmd"]["is_manager"]),
        )

        st_r12 = _make_state(exp_round=12, round_no=8, ps=90)
        st_r12["teammate_char_ids"] = [1013, 1046, 1020, 1012]
        st_r13 = _make_wk_state(exp_round=13, round_no=9, ps=90, weekend_day=1)
        st_r13["teammate_char_ids"] = [1013, 1046, 1020, 1012]
        st_r13["weekend_train"] = True
        self.assertLess(ev_engine.get_remaining_trains(st_r13), ev_engine.get_remaining_trains(st_r12))

        self.assertEqual(ev_engine.calc_real_stat_gain(500, 1600, float("nan")), 0)
        ev_unk, _, _ = ev_engine.calc_minigame_dynamic_ev(999, 150, 0, st_cap, self.strategy)
        self.assertEqual(ev_unk, 0.0)
        st_w_bad = _make_wk_state(exp_round=13, round_no=9, ps=90)
        st_w_bad["gasha_weights"] = {1: 35, 2: 30, 3: 25, 4: 9, 5: 100}
        st_w_std = dict(st_w_bad, gasha_weights={1: 35, 2: 30, 3: 25, 4: 9})
        self.assertEqual(
            ev_engine.calc_sunday_blind_gasha_ev(120, st_w_bad)["total_ev"],
            ev_engine.calc_sunday_blind_gasha_ev(120, st_w_std)["total_ev"],
        )


class TestInvariantCut2PotentialAndGold(unittest.TestCase):
    """不变量修复第 2 刀回归：#107 破限起点势能基线 + 流派倍率豁免 + 金币势函数连续凹化（6 项反例守卫）。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_cut2_107_baseline_and_archetype_exemption(self) -> None:
        # 1) SYM-07: W2 ps=130 吃 #107 精确按 V(140;140) - V(130;130) + cap_10_bonus 释放 +3.18 EV
        st_w2 = _make_wk_state(exp_round=13, round_no=9, ps=130, gold=150, weekend_day=1)
        st_w2["teammate_char_ids"] = [1046, 1020, 1030, 1001]
        v_s = ev_engine.calc_stamina_potential(130, st_w2, is_weekend=True)
        v_e = ev_engine.calc_stamina_potential(140, st_w2, cap_override=140, is_weekend=True)
        ev_107, _, _ = ev_engine.calc_gashapon_dynamic_ev(107, 100, 0, st_w2, strategy=self.strategy)
        self.assertAlmostEqual(ev_107, round(v_e - v_s, 2) + 23.0, delta=0.11)

        # 2) PROP-06: 商店流 (arch_gasha_mult=0.85) 不对 #107 / #24 体力势能项打折
        st_store = _make_wk_state(
            exp_round=13, round_no=9, ps=60, gold=150, weekend_day=1,
            gashapon_list=[{"idx": 1, "cfg_id": 107, "price": 100, "mates": 0}],
        )
        st_store["main_char_id"] = 1045
        st_store["teammate_char_ids"] = [1037, 1011, 1023, 1006]
        raw_107, _, _ = ev_engine.calc_gashapon_dynamic_ev(107, 100, 0, st_store, strategy=self.strategy)
        wk_store = lc.evaluate_weekend_and_shop(st_store, self.strategy)
        self.assertAlmostEqual(wk_store["scored_gashapon"][0]["ev"], raw_107, delta=0.11)

    def test_cut2_keep_gold_continuous_concave_and_finals_buff_smooth(self) -> None:
        # 3) SYM-13 / PROP-05: 650 金任务 R27 gold=439 -> 440 -> 441 严格递增无断崖
        st_439 = _make_wk_state(exp_round=27, round_no=18, ps=100, gold=439, weekend_day=2)
        st_439["active_gold_task"] = {"status": 1, "target": 650, "deadline_round": 31}
        st_440 = dict(st_439, gold=440)
        st_441 = dict(st_439, gold=441)
        kg_439 = ev_engine.calc_keep_gold_ev(439, st_439)
        kg_440 = ev_engine.calc_keep_gold_ev(440, st_440)
        kg_441 = ev_engine.calc_keep_gold_ev(441, st_441)
        self.assertLess(kg_439, kg_440)
        self.assertLess(kg_440, kg_441)
        self.assertGreaterEqual(
            lc.evaluate_weekend_and_shop(st_440, self.strategy)["best_ev"],
            lc.evaluate_weekend_and_shop(st_439, self.strategy)["best_ev"],
        )

        # 4) PROP-09: 决赛周 Buff 机会成本在 rem_after=259->260 平滑无 -13 EV 断崖
        st_359 = _make_state(exp_round=44, round_no=27, ps=90, gold=359)
        st_360 = _make_state(exp_round=44, round_no=27, ps=90, gold=360)
        opp_359 = ev_engine._calc_finals_weekday_buff_gold_opp(359, 100, st_359)
        opp_360 = ev_engine._calc_finals_weekday_buff_gold_opp(360, 100, st_360)
        self.assertLessEqual(opp_359 - opp_360, 0.3)

        # 5) PROP-13: calc_keep_gold_ev 两位小数全整数网格零离散凹性锯齿
        st_w2 = _make_wk_state(exp_round=14, round_no=10, ps=90, gold=100, weekend_day=2)
        vals = [ev_engine.calc_keep_gold_ev(g, st_w2) for g in range(0, 301)]
        for g in range(1, 300):
            self.assertLessEqual(round(vals[g + 1] - 2 * vals[g] + vals[g - 1], 6), 1e-9)


class TestInvariantCut3ShopOptimizers(unittest.TestCase):
    """不变量修复第 3 刀回归：商店无损组合 DFS + 药水精确小背包（2 项反例守卫）。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_cut3_superadditive_bond_combo_and_exact_potion_knapsack(self) -> None:
        # 1) PROP-03: 4 张 76 熟器材面对 1113(+5熟/75金) + 1111(+10熟/95金)，必须合买跨台阶拿 +11.9 EV
        st_b = _make_wk_state(
            exp_round=14, round_no=10, ps=125, gold=400, weekend_day=2,
            store_items=[
                {"id": 1113, "num": 1, "price": 75},
                {"id": 1111, "num": 1, "price": 95},
            ],
        )
        st_b["note_egg_bought"] = True
        st_b["fired_70"] = True
        st_b["fired_71"] = True
        st_b["supactor_trammel"] = {11004: 100, 31003: 76, 32003: 76, 34003: 76, 16002: 76}
        shop_b = _build_shop_opt(st_b, self.strategy)
        inv = shop_b["plan_shop_investments"](400)
        self.assertEqual(inv["cost"], 170)
        self.assertGreater(inv["net_ev"], 10.0)

        # 2) PROP-11: R21 ps=40 gold=70 面对 1003(70金/+70体) 与 1201(55金/+80体-10属) 精确背包选出最优组合
        st_p = _make_wk_state(
            exp_round=21, round_no=14, ps=40, gold=70, weekend_day=2,
            store_items=[
                {"id": 1003, "num": 1, "price": 70},
                {"id": 1002, "num": 1, "price": 50},
                {"id": 1001, "num": 2, "price": 30},
                {"id": 1201, "num": 1, "price": 55},
            ],
        )
        st_p["note_egg_bought"] = True
        shop_p = _build_shop_opt(st_p, self.strategy)
        pot = shop_p["plan_shop_potions"](40, 70, allow_gamble=False)
        actual_obj = round(pot["ev"] + shop_p["keep_gold_ev"](70 - pot["cost"]), 2)
        obj_1003 = round(ev_engine.calc_stamina_potential_delta(40, 110, st_p, is_weekend=True) + shop_p["keep_gold_ev"](0), 2)
        obj_1201 = round(ev_engine.calc_stamina_potential_delta(40, 120, st_p, is_weekend=True) - 10.0 + shop_p["keep_gold_ev"](15), 2)
        self.assertGreaterEqual(actual_obj, max(obj_1003, obj_1201) - 0.15)


class TestInvariantCut4WeekendDPAndMechanics(unittest.TestCase):
    """不变量修复第 4 刀回归：周末两步 DP 最优子结构、赌狗药分布传播、D2/B1 双分支与性能守卫。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_cut4_action_set_heavy_work_d2_and_gamble_jensen(self) -> None:
        import time

        # 1) PROP-02: 周六新增 150 金特级街机不降低两步 DP 最优 EV
        mg_cheap = {"idx": 1, "game_id": 1, "price": 60, "mates": 2}
        mg_exp = {"idx": 2, "game_id": 4, "price": 150, "mates": 1}
        st_sm = _make_wk_state(exp_round=13, round_no=9, ps=120, gold=160, weekend_day=1)
        st_sm["props"] = {k: 1000 for k in range(101, 107)}
        st_sm["minigame_list"] = [mg_cheap]
        st_sm["weekend_selections"][17]["status"] = 2  # 扭蛋5折保留至周日
        st_lg = lc.clone_state_snapshot(st_sm)
        st_lg["minigame_list"] = [mg_cheap, mg_exp]
        r_sm = lc.evaluate_weekend_and_shop(st_sm, self.strategy)
        r_lg = lc.evaluate_weekend_and_shop(st_lg, self.strategy)
        self.assertGreaterEqual(r_lg["best_ev"], r_sm["best_ev"] - 0.15)

        # 2) PROP-04: 650 金任务期周六非急招重打工不被顶端一刀切剪死
        st_hw = _make_wk_state(exp_round=13, round_no=9, ps=70, gold=100, weekend_day=1)
        st_hw["active_gold_task"] = {"status": 1, "target": 650, "deadline_round": 31}
        r_hw = lc.evaluate_weekend_and_shop(st_hw, self.strategy)
        self.assertIn((8, 20), r_hw["act_ev_map"])
        self.assertGreater(r_hw["act_ev_map"][(8, 20)]["total_ev"], r_hw["act_ev_map"][(8, 19)]["total_ev"])

        # 3) PROP-20: 商店新增 1003(70金) 药水不拉低 D2 划船➔周日盲盒路线 EV
        st_d2_no = _make_wk_state(exp_round=13, round_no=9, ps=40, gold=95, weekend_day=1)
        st_d2_no["note_egg_bought"] = False
        st_d2_no["weekend_selections"][13]["status"] = 3
        st_d2_no["weekend_selections"][17]["status"] = 2
        st_d2_yes = lc.clone_state_snapshot(st_d2_no)
        st_d2_yes["store_items"] = [{"id": 1003, "num": 1, "price": 70}]
        r_d2_no = lc.evaluate_weekend_and_shop(st_d2_no, self.strategy)
        r_d2_yes = lc.evaluate_weekend_and_shop(st_d2_yes, self.strategy)
        self.assertGreaterEqual(r_d2_yes["act_ev_map"][(1, 13)]["total_ev"], r_d2_no["act_ev_map"][(1, 13)]["total_ev"] - 0.15)

        # 4) PROP-12: 赌狗药两点分布 {25:0.5, 85:0.5} 在 _build_sunday_pivot_ctx 下精确匹配 E[f(ps)]
        st_gb = _make_wk_state(
            exp_round=13, round_no=9, ps=25, gold=140, weekend_day=1,
            store_items=[{"id": 1162, "num": 1, "price": 35}],
            gashapon_list=[{"idx": 1, "cfg_id": 109, "price": 60, "mates": 0}],
        )
        st_gb["weekend_selections"][20] = {"sel_id": 20, "ps_cost": -25, "base_gold": 220, "tips_gold": 60, "total_gold": 280, "status": 4}
        st_gb["active_gold_task"] = {"status": 1, "target": 650, "deadline_round": 31}
        sched = ev_engine.get_upcoming_schedule_context(st_gb)
        ctx = {
            "ps": 25, "ps_cap": 130, "gold": 140, "props": st_gb["props"], "prop_max": st_gb["prop_max"],
            "round_num": 13, "sched_ctx": sched, "arch_work_bonus": 0.0, "arch_gasha_mult": 1.0,
            "arch_mg_mult": 1.0, "arch_shop_stat_buy": False, "week_no": 2, "next_week_trains": 4,
            "is_final_single_weekend": False, "gold_keep_unit_ev": 0.36,
        }
        shop_ctx = ev_engine._build_weekend_shop_optimizer(st_gb, self.strategy, ctx)
        cand_ctx = ev_engine._build_weekend_action_candidates(st_gb, self.strategy, ctx, shop_ctx)
        p_dist = cand_ctx["_build_sunday_pivot_ctx"](45, 0, ps_sun_dist={25: 0.5, 85: 0.5}, pot_already_bought=True)["sunday_ev"]
        pw = cand_ctx["_build_sunday_pivot_ctx"](45, 0, ps_sun_start=85, pot_already_bought=True)["sunday_ev"]
        pl = cand_ctx["_build_sunday_pivot_ctx"](45, 0, ps_sun_start=25, pot_already_bought=True)["sunday_ev"]
        self.assertAlmostEqual(p_dist, 0.5 * pw + 0.5 * pl, delta=0.05)

        # 5) 性能红线：满载 3 扭蛋 + 3 街机 + 6 商店道具单次周末 DP
        #    先预热 1 轮再跑 3 批取中位数抗 GC/冷缓存尖峰；本地守 < 10ms，共享 CI 虚机放宽至 < 25ms 防假红
        st_perf = _make_wk_state(
            exp_round=20, round_no=13, ps=75, gold=240, weekend_day=1,
            store_items=[
                {"id": 1001, "num": 2, "price": 25},
                {"id": 1002, "num": 1, "price": 45},
                {"id": 1162, "num": 1, "price": 35},
                {"id": 1111, "num": 1, "price": 95},
                {"id": 1113, "num": 1, "price": 75},
                {"id": 13010, "num": 1, "price": 40},
            ],
            gashapon_list=[
                {"idx": 1, "cfg_id": 11, "price": 80, "mates": 1},
                {"idx": 2, "cfg_id": 16, "price": 100, "mates": 0},
                {"idx": 3, "cfg_id": 107, "price": 100, "mates": 0},
            ],
        )
        st_perf["minigame_list"] = [
            {"idx": 1, "game_id": 1, "price": 60, "mates": 2},
            {"idx": 2, "game_id": 2, "price": 80, "mates": 1},
            {"idx": 3, "game_id": 4, "price": 150, "mates": 0},
        ]
        st_perf["supactor_trammel"] = {11004: 70, 31003: 76, 32003: 76, 34003: 76, 16002: 76}
        # 校验 calc_keep_gold_ev 预计算缓存路径与原始路径 100% 数值一致（覆盖全 4 流派 + 低体挤出）
        for strat_name in ("training_flow", "store_flow", "gacha_flow", "minigame_flow"):
            strat_chk = lc.load_strategy(strat_name)
            precomp_chk = ev_engine._build_keep_gold_precomp(st_perf, strategy=strat_chk)
            for rem_g_chk in (0, 50, 120, 260, 500):
                for ep_chk in (None, 55, 85):
                    raw_v = ev_engine.calc_keep_gold_ev(rem_g_chk, st_perf, end_ps=ep_chk, strategy=strat_chk)
                    fast_v = ev_engine.calc_keep_gold_ev(
                        rem_g_chk, st_perf, end_ps=ep_chk, strategy=strat_chk, _precomp=precomp_chk
                    )
                    self.assertEqual(raw_v, fast_v)
        lc.evaluate_weekend_and_shop(st_perf, self.strategy)
        batch_avgs = []
        n_runs = 10
        for _ in range(3):
            t0 = time.perf_counter()
            for _ in range(n_runs):
                lc.evaluate_weekend_and_shop(st_perf, self.strategy)
            batch_avgs.append((time.perf_counter() - t0) * 1000.0 / n_runs)
        batch_avgs.sort()
        avg_ms = batch_avgs[1]
        is_ci_env = str(os.environ.get("CI") or os.environ.get("GITHUB_ACTIONS") or "").lower() in ("1", "true", "yes")
        limit_ms = 25.0 if is_ci_env else 10.0
        self.assertLess(avg_ms, limit_ms, f"满载周末 DP 单次平均耗时 {avg_ms:.2f}ms 超过 {limit_ms:.0f}ms 红线")

    def test_w1_w5_no_premature_stat_book_and_120_gold_reserve_guard(self) -> None:
        # 1) 实机反例复现：W1 周日 160 金 + 公园划船(👥3)，商店含 弹跳秘籍++(130金/+60) & 随机属性饮++(60金/+30)：
        #    常规局绝不得提前烧钱买纯属性秘籍击穿下周六 120 金底仓，也不得在 hud_shop_tip 弹出属性书推荐
        st_w1 = _make_wk_state(
            exp_round=7, round_no=7, ps=70, gold=160, weekend_day=2,
            store_items=[
                {"id": 1063, "price": 130, "num": 1},  # 弹跳秘籍++ (+60)
                {"id": 1043, "price": 60, "num": 1},   # 随机属性饮++ (+30)
            ],
        )
        st_w1["props"] = {k: 300 for k in range(101, 107)}
        st_w1["prop_max"] = {k: 1800 for k in range(101, 107)}
        st_w1["weekend_teammates"] = {13: 3}
        st_w1["note_egg_bought"] = False
        wk_w1 = lc.evaluate_weekend_and_shop(st_w1, self.strategy)
        self.assertEqual(wk_w1["best_act"], (1, 13))
        self.assertNotIn("秘籍", wk_w1["best_compact"])
        self.assertNotIn("属性饮", wk_w1["best_compact"])
        self.assertEqual(wk_w1["recommended_shop_buys"], [])
        self.assertEqual(wk_w1["hud_shop_tip"], "")

        # 2) W3 周日 160 金（进海滩前周一无比赛）：同样不得买纯属性书击穿 120 金底仓
        st_w3 = _make_wk_state(
            exp_round=21, round_no=14, ps=70, gold=160, weekend_day=2,
            store_items=[{"id": 1043, "price": 60, "num": 1}, {"id": 1063, "price": 130, "num": 1}],
        )
        st_w3["weekend_teammates"] = {13: 3}
        st_w3["note_egg_bought"] = False
        wk_w3 = lc.evaluate_weekend_and_shop(st_w3, self.strategy)
        self.assertEqual(wk_w3["recommended_shop_buys"], [])
        self.assertEqual(wk_w3["hud_shop_tip"], "")

        # 3) 显式商店流（白神核+羽田+洺瑶双拐）：W1 140 金面对 130 金弹跳秘籍++（含 0★羽田金→彩升阶）仍被 120 金底仓斜率拦住；W2 260 金溢出时正常买入
        store_strat = lc.load_strategy("store_flow")
        st_store_w1 = _make_wk_state(
            exp_round=7, round_no=7, ps=70, gold=140, weekend_day=2,
            store_items=[{"id": 1063, "price": 130, "num": 1}],
        )
        st_store_w1["props"] = {k: 300 for k in range(101, 107)}
        st_store_w1["prop_max"] = {k: 1800 for k in range(101, 107)}
        st_store_w1["main_char_id"] = 1045
        st_store_w1["teammate_char_ids"] = [1037, 1011, 1023, 1006]
        st_store_w1["note_egg_bought"] = False
        shop_sw1 = _build_shop_opt(st_store_w1, store_strat)
        self.assertEqual(shop_sw1["plan_shop_investments"](140)["cost"], 0)

        st_store_w2 = _make_wk_state(
            exp_round=14, round_no=10, ps=70, gold=260, weekend_day=2,
            store_items=[{"id": 1063, "price": 130, "num": 1}],
        )
        st_store_w2["props"] = {k: 550 for k in range(101, 107)}
        st_store_w2["prop_max"] = {k: 1800 for k in range(101, 107)}
        st_store_w2["main_char_id"] = 1045
        st_store_w2["teammate_char_ids"] = [1037, 1011, 1023, 1006]
        st_store_w2["note_egg_bought"] = False
        shop_sw2 = _build_shop_opt(st_store_w2, store_strat)
        self.assertEqual(shop_sw2["plan_shop_investments"](260)["cost"], 130)

        # 4) W5 持有周六 +80 金印钞机 (state 323) & W6 清仓期：正常放行高 EV 纯属性书防爆仓
        st_w5_pr = _make_wk_state(
            exp_round=35, round_no=22, ps=80, gold=200, weekend_day=2,
            store_items=[{"id": 1063, "price": 130, "num": 1}],
        )
        st_w5_pr["active_states"] = {323}
        st_w5_pr["note_egg_bought"] = True
        shop_w5p = _build_shop_opt(st_w5_pr, self.strategy)
        self.assertEqual(shop_w5p["plan_shop_investments"](200)["cost"], 130)

    def test_story_event_400105_true_rec_stat_odds(self) -> None:
        """实机真值回归：400105 理事长的神秘理疗选2(60%推荐属性+30/40%-10体)严格优于选3(30%推荐属性+60/70%-10体)，残血仍选1回体。"""
        st_full = _make_state(exp_round=12, round_no=8, ps=125)
        st_full["main_char_id"] = 1013  # 百目鬼（推荐属性子集非空）
        res_full = lc.evaluate_story_event("400105", "理事长的神秘理疗", st_full, self.strategy, {})
        ev_map_full = {o["b_idx"]: o["ev"] for o in res_full["scored_options"]}
        self.assertGreater(
            ev_map_full["2"],
            ev_map_full["3"],
            f"选2(60%+30/40%-10)与选3(30%+60/70%-10)属性期望相同但失败扣体更轻，必须严格占优: {ev_map_full}",
        )
        self.assertEqual(res_full["scored_options"][0]["b_idx"], "2")

        st_low = _make_state(exp_round=12, round_no=8, ps=50)
        st_low["main_char_id"] = 1013
        res_low = lc.evaluate_story_event("400105", "理事长的神秘理疗", st_low, self.strategy, {})
        self.assertEqual(res_low["scored_options"][0]["b_idx"], "1")

    def test_r09_store_refresh_eve_stamina_potion_stockpile(self) -> None:
        """实盘回归：R09(第2周周二，store_id=8刷新前最后1天) 富余金币囤稳药正EV提示，且严守底仓/防溢出/不挤占必买手册。"""
        # 1) 复现 12_03 实盘：ER=9, ps=73/130, gold=250, 1001精力饮料×2(30金), 本训耗体-27 + R10集训+30
        st = _make_state(exp_round=9, round_no=6, ps=73, gold=250)
        st["main_char_id"] = 1013
        st["teammate_char_ids"] = [1030, 1046, 1012, 1007]
        st["char_talents"] = {1012: {101201: 7}}
        st["store_items"] = [{"id": 1001, "num": 2, "price": 30}]
        cmd_top = {
            "idx": 1,
            "gains": {101: 25, 105: 10},
            "total_stat_gain": 35,
            "mate_extra_gains": 0,
            "sup_cards": [],
            "sup_count": 0,
            "gold_count": 0,
            "rainbow_count": 0,
            "mate_ids": [1007, 1030],
            "mate_count": 2,
            "is_manager": True,
            "fail_rate": 0,
            "ps": -27,
            "pt": 10,
        }
        scored = lc.score_training_turn(st, [cmd_top], self.strategy)
        plan = lc.eval_weekday_store_refresh_potion_buy(st, st["store_items"], scored_cmds=scored)
        self.assertIsNotNone(plan)
        self.assertEqual(plan["summary_text"], "精力饮料×2")
        self.assertEqual(plan["total_cost"], 60)
        self.assertEqual(plan["after_next_ps"], 116)
        self.assertGreater(plan["total_net_ev"], 18.0)

        tip = lc.format_weekday_shop_tip(st, best_ev=scored[0]["score"], strategy=self.strategy, scored_cmds=scored)
        hud_tips = lc.format_weekday_hud_tips(st, scored_cmds=scored, include_shop=True)
        badge = lc.extract_weekday_shop_badge(st, scored_cmds=scored)
        self.assertIn("明日刷店囤药", tip)
        self.assertIn("精力饮料×2", tip)
        self.assertTrue(any("刷店囤药" in t and "精力饮料×2" in t for t in hud_tips))
        self.assertIn("囤药 精力饮料×2(60金)", badge)

        # 2) 余钱刚好只够 1 瓶（gold=170, reserve=120 -> spendable=50）：只买 1 瓶严守底仓；gold=140 跌穿 120 金底仓时拦截
        st_1 = lc.clone_state_snapshot(st)
        st_1["gold"] = 170
        plan_1 = lc.eval_weekday_store_refresh_potion_buy(st_1, st_1["store_items"], scored_cmds=scored)
        self.assertIsNotNone(plan_1)
        self.assertEqual(plan_1["summary_text"], "精力饮料")
        self.assertEqual(plan_1["total_cost"], 30)
        st_1_tight = lc.clone_state_snapshot(st)
        st_1_tight["gold"] = 140
        self.assertIsNone(lc.eval_weekday_store_refresh_potion_buy(st_1_tight, st_1_tight["store_items"], scored_cmds=scored))

        # 3) 高精力（ps=110，含R10集训+30将顶满溢出）：不得乱催买药
        st_hi = lc.clone_state_snapshot(st)
        st_hi["ps"] = 110
        self.assertIsNone(lc.eval_weekday_store_refresh_potion_buy(st_hi, st_hi["store_items"], scored_cmds=scored))
        self.assertEqual(lc.extract_weekday_shop_badge(st_hi, scored_cmds=scored), "")

        # 4) 同店尚有必买 1112 器材手册++(110金) 且 gold=230（230 - 120底仓 - 110手册 = 0）：优先保手册不挤占预算
        st_bond = lc.clone_state_snapshot(st)
        st_bond["gold"] = 230
        st_bond["supactor_trammel"] = {11004: 55, 31003: 55, 32003: 55, 34003: 55, 16002: 55}
        st_bond["store_items"] = [
            {"id": 1112, "num": 1, "price": 110},
            {"id": 1001, "num": 2, "price": 30},
        ]
        self.assertIsNone(lc.eval_weekday_store_refresh_potion_buy(st_bond, st_bond["store_items"], scored_cmds=scored))

        # 5) 苦味饮料(负属性) 与 怪味饮料(赌狗) 不得走刷店前囤货通道；非 R09 (如 ER=5) 也不触发
        st_bad = lc.clone_state_snapshot(st)
        st_bad["store_items"] = [
            {"id": 1201, "num": 1, "price": 60},
            {"id": 1161, "num": 1, "price": 25},
        ]
        self.assertIsNone(lc.eval_weekday_store_refresh_potion_buy(st_bad, st_bad["store_items"], scored_cmds=scored))
        st_r5 = lc.clone_state_snapshot(st)
        st_r5["exp_round"] = 5
        self.assertIsNone(lc.eval_weekday_store_refresh_potion_buy(st_r5, st_r5["store_items"], scored_cmds=scored))

    def test_weekday_weekend_vps_decoupling_and_story_stamina_calibration(self) -> None:
        """Issue #18 回归：周中刚性连训 5 段曲线与周末弹性补给曲线解耦，修正 W1/W5/W6 周中错位与哨子自身前瞻保护。"""
        # 1) W6 周一许愿 (R36，后接 4 训+决赛 2 训)：不得再误套 W6 周末 2 训低斜率；50~80 体稳选 +40 体，>=95 体切双推 +20
        for ps_heal in (50, 65, 80):
            st_w6_wish = _make_state(exp_round=36, round_no=22, ps=ps_heal)
            st_w6_wish["props"] = {k: 1350 for k in range(101, 107)}
            res = lc.evaluate_story_event("81035", "许愿", st_w6_wish, self.strategy, {})
            self.assertEqual(
                res["scored_options"][0]["b_idx"],
                "2",
                f"R36 许愿 ps={ps_heal} 必须稳选 +40 体: {res['scored_options']}",
            )
        st_w6_high = _make_state(exp_round=36, round_no=22, ps=95)
        st_w6_high["props"] = {k: 1350 for k in range(101, 107)}
        res_hi = lc.evaluate_story_event("81035", "许愿", st_w6_high, self.strategy, {})
        self.assertEqual(res_hi["scored_options"][0]["b_idx"], "1", f"R36 许愿 ps=95 应切双推+20防溢出: {res_hi['scored_options']}")

        # 2) 周中健康缓冲区 (75~95) 显著高于对应周末药水曲线，同时周末仍守住 <=1.05 低斜率防 87 体乱买药
        for wd_r, wk_r in ((4, 6), (31, 34), (38, 41)):
            st_wd = _make_state(exp_round=wd_r, round_no=10, ps=85)
            st_wd["round_type"] = 1
            st_wk = _make_state(exp_round=wk_r, round_no=10, ps=85)
            st_wk["round_type"] = 2
            d_wd = ev_engine.calc_stamina_potential_delta(80, 90, st_wd, is_weekend=False)
            d_wk = ev_engine.calc_stamina_potential_delta(80, 90, st_wk, is_weekend=True)
            self.assertGreater(d_wd, d_wk + 3.5, f"周中 R{wd_r} 应显著高于周末 R{wk_r}: wd={d_wd} vs wk={d_wk}")
            self.assertLessEqual(d_wk, 10.6)

        # 3) 400105 理事长的神秘理疗：80 体中段稳选 +10 体，110+ 满血区再赌推荐属性
        st_med = _make_state(exp_round=11, round_no=7, ps=80)
        st_med["main_char_id"] = 1013
        res_med = lc.evaluate_story_event("400105", "理事长的神秘理疗", st_med, self.strategy, {})
        self.assertEqual(res_med["scored_options"][0]["b_idx"], "1", f"80体理疗应稳选回体: {res_med['scored_options']}")

        # 4) 哨子 70/100 熟事件本体防御保护：即使调用方尚未提前置 fired_70/71=True，不得把自身回体算进 next_heal 误判溢出
        st_70_unfired = _make_state(exp_round=17, round_no=11, ps=75)
        st_70_unfired["supactor_trammel"] = {11004: 75}
        st_70_unfired["fired_70"] = False
        st_70_fired = dict(st_70_unfired, fired_70=True)
        ev_unfired = {o["b_idx"]: o["ev"] for o in lc.evaluate_story_event("70", "器材加成-70熟练度", st_70_unfired, self.strategy, {})["scored_options"]}
        ev_fired = {o["b_idx"]: o["ev"] for o in lc.evaluate_story_event("70", "器材加成-70熟练度", st_70_fired, self.strategy, {})["scored_options"]}
        self.assertEqual(ev_unfired["1"], ev_fired["1"], f"哨子70熟本体回体不得受自身 next_heal 自我右移压低: {ev_unfired} vs {ev_fired}")

        # 5) 五段周中曲线全周次(含 R40 周五)与双上限(130/140)严格单调非减且凹
        for exp_r in (2, 11, 17, 23, 31, 36, 38, 40):
            for ps_cap in (130, 140):
                st_c = _make_state(exp_round=exp_r, round_no=12, ps=80)
                st_c["ps_max"] = ps_cap
                prev_d = None
                for p in range(0, ps_cap):
                    d = ev_engine.calc_stamina_potential(p + 1, st_c, is_weekend=False) - ev_engine.calc_stamina_potential(p, st_c, is_weekend=False)
                    self.assertGreaterEqual(d, -1e-6)
                    if prev_d is not None:
                        self.assertLessEqual(d, prev_d + 0.02, f"R{exp_r} cap={ps_cap} p={p} 破坏凹性: {d} > {prev_d}")
                    prev_d = d

    def test_mochizuki_sakuma_teammate_physics_calibration(self) -> None:
        """2026-12-04 297 训实机核销回归：望月按含主控总人数满额+8%/人、佐久间/龙宫寺不重复计入 before_bonus 且断档代价精准。"""
        cmd_2m = _make_cmd(
            1, {101: 32, 105: 13}, ps=-22, mate_ids=[1030, 1046], mate_count=2, is_manager=False
        )
        base_talents = {
            1007: {100701: 7}, 1030: {103001: 7}, 1046: {104601: 7}, 1013: {101301: 7},
            1012: {101201: 7}, 1020: {102001: 7}, 1002: {100201: 7},
        }

        # 1) 望月(1012) ps>=55 较 ps<55 必须产生清晰的总人数×5%×Bingo 倍率阶跃（且 0★ 陪练与主控倍率严格相等，不打 7 折）
        st_mo_hi = _make_state(exp_round=16, round_no=11, ps=80)
        st_mo_hi["main_char_id"] = 1007
        st_mo_hi["teammate_char_ids"] = [1007, 1030, 1046, 1013, 1012]
        st_mo_hi["char_talents"] = base_talents
        st_mo_lo = lc.clone_state_snapshot(st_mo_hi)
        st_mo_lo["ps"] = 50
        # 严格控制变量对照：同样 5 人（羽田+真崎+希雅+百目鬼+望月），仅互换主控与陪练（羽田无合训倍率天赋）
        st_mo_peer = lc.clone_state_snapshot(st_mo_hi)
        st_mo_peer["main_char_id"] = 1011
        st_mo_peer["teammate_char_ids"] = [1011, 1030, 1046, 1013, 1012]
        st_mo_main = lc.clone_state_snapshot(st_mo_peer)
        st_mo_main["main_char_id"] = 1012

        sc_hi = next(x for x in lc.score_training_turn(st_mo_hi, [cmd_2m], self.strategy) if x["idx"] == 1)
        sc_lo = next(x for x in lc.score_training_turn(st_mo_lo, [cmd_2m], self.strategy) if x["idx"] == 1)
        sc_peer = next(x for x in lc.score_training_turn(st_mo_peer, [cmd_2m], self.strategy) if x["idx"] == 1)
        sc_main = next(x for x in lc.score_training_turn(st_mo_main, [cmd_2m], self.strategy) if x["idx"] == 1)
        self.assertGreater(sc_hi["expected_bonus_pct"], sc_lo["expected_bonus_pct"] + 25.0)
        self.assertEqual(sc_peer["expected_bonus_pct"], sc_main["expected_bonus_pct"])

        # 2) 佐久间(1020) 与龙宫寺(1002) 主属性加点已预写入 before_bonus_property_tbl，同面板下不得再凭空多加 flat_main_add
        st_sk = lc.clone_state_snapshot(st_mo_hi)
        st_sk["teammate_char_ids"] = [1007, 1030, 1046, 1013, 1020]
        st_lg = lc.clone_state_snapshot(st_mo_hi)
        st_lg["teammate_char_ids"] = [1007, 1030, 1046, 1013, 1002]
        st_plain = lc.clone_state_snapshot(st_mo_hi)
        st_plain["teammate_char_ids"] = [1007, 1030, 1046, 1013, 1011]

        sc_sk = next(x for x in lc.score_training_turn(st_sk, [cmd_2m], self.strategy) if x["idx"] == 1)
        sc_lg = next(x for x in lc.score_training_turn(st_lg, [cmd_2m], self.strategy) if x["idx"] == 1)
        sc_pl = next(x for x in lc.score_training_turn(st_plain, [cmd_2m], self.strategy) if x["idx"] == 1)
        self.assertAlmostEqual(sc_sk["expected_stat_gain"], sc_pl["expected_stat_gain"], delta=0.5)
        self.assertAlmostEqual(sc_lg["expected_stat_gain"], sc_pl["expected_stat_gain"], delta=0.5)

        # 3) 同真实面板下，带望月(ps>=55) 的期望倍率必须显著高于无望月/佐久间（约 +45~+65 pp）
        self.assertGreater(sc_hi["expected_bonus_pct"] - sc_sk["expected_bonus_pct"], 40.0)
        self.assertLess(sc_hi["expected_bonus_pct"] - sc_sk["expected_bonus_pct"], 80.0)

        # 4) 望月断档 1 回合 EV 损失随阶段平稳递增且落在实机精确区间 (12~22 EV)
        ev_early = ev_engine.calc_lineup_ps_passive_turn_ev(dict(st_mo_hi, round=5))["turn_loss_ev"]
        ev_mid = ev_engine.calc_lineup_ps_passive_turn_ev(dict(st_mo_hi, round=15))["turn_loss_ev"]
        ev_late = ev_engine.calc_lineup_ps_passive_turn_ev(dict(st_mo_hi, round=25))["turn_loss_ev"]
        self.assertTrue(12.0 <= ev_early < ev_mid < ev_late <= 22.0, (ev_early, ev_mid, ev_late))

    def test_10143_10144_weekly_lock_train_gacha(self) -> None:
        """2026-12-04 实机卡面核销回归：10143(意识猛增)/10144(防守猛增) 为 +100 锁 1 周，而非旧占位 +50。"""
        m_10143 = lc.GASHAPON_CFG_NOTES[10143]
        m_10144 = lc.GASHAPON_CFG_NOTES[10144]
        self.assertEqual((m_10143["stat"], m_10143["gain"], m_10143["lock_train_stat"], m_10143["lock_train_days"]), (106, 100, 106, 7))
        self.assertEqual((m_10144["stat"], m_10144["gain"], m_10144["lock_train_stat"], m_10144["lock_train_days"]), (103, 100, 103, 7))

        # 1) W6 周日仅剩 2 训，过 1200 后 10143/10144 应明显优于普通 +72 金蛋，且标签明示 +100 与 锁1周
        st_w6 = _make_wk_state(exp_round=42, weekend_day=2, ps=100, gold=200)
        st_w6["props"] = {k: 1300 for k in range(101, 107)}
        st_w6["prop_max"] = {k: 1600 for k in range(101, 107)}
        ev_21, _, _ = lc.calc_gashapon_dynamic_ev(21, 100, 0, st_w6, self.strategy)
        ev_143, tag_143, _ = lc.calc_gashapon_dynamic_ev(10143, 100, 0, st_w6, self.strategy)
        ev_144, tag_144, _ = lc.calc_gashapon_dynamic_ev(10144, 100, 0, st_w6, self.strategy)
        self.assertIn("意识+100", tag_143)
        self.assertIn("锁1周", tag_143)
        self.assertIn("防守+100", tag_144)
        self.assertGreater(ev_143, ev_21 + 12.0)
        self.assertAlmostEqual(ev_143, ev_144, delta=0.1)

        # 2) R48 毕业日无后续训练，锁训损失清零，拿满 100 EV 且标「无负」
        st_r48 = lc.clone_state_snapshot(st_w6)
        st_r48["round"] = 48
        st_r48["exp_round"] = 48
        ev_r48, tag_r48, _ = lc.calc_gashapon_dynamic_ev(10143, 100, 0, st_r48, self.strategy)
        self.assertAlmostEqual(ev_r48, 100.0, delta=0.5)
        self.assertIn("无负", tag_r48)

        # 3) 已满上限 1600 归零避坑
        st_cap = lc.clone_state_snapshot(st_w6)
        st_cap["props"][106] = 1600
        ev_cap, tag_cap, _ = lc.calc_gashapon_dynamic_ev(10143, 100, 0, st_cap, self.strategy)
        self.assertAlmostEqual(ev_cap, 0.0, delta=0.1)
        self.assertIn("已满+0", tag_cap)

        # 4) 主训副带被锁维度（2号弹跳副带106意识）惩罚应严于非关键主训（1号投射）
        st_w2 = _make_wk_state(exp_round=14, weekend_day=2, ps=100, gold=200)
        st_w2["props"] = {k: 700 for k in range(101, 107)}
        st_w2["prop_max"] = {k: 1600 for k in range(101, 107)}
        strat_shoot = dict(self.strategy, _focus_override=(101, 1.3))
        strat_jump = dict(self.strategy, _focus_override=(102, 1.3))
        ev_nonkey, _, _ = lc.calc_gashapon_dynamic_ev(10143, 100, 0, st_w2, strat_shoot)
        ev_subkey, _, _ = lc.calc_gashapon_dynamic_ev(10143, 100, 0, st_w2, strat_jump)
        self.assertGreater(ev_nonkey, ev_subkey + 10.0)

    def test_skill_event_always_picks_skill_even_at_low_ps(self):
        """实盘回归：角色/经理技能事件无论体力多低均恒首选拿技能，绝不放弃技能换 +10 体力。"""
        for ev_id, ev_name, exp_r, ps in (
            ("5300276", "角色技能事件", 12, 40),
            ("5300226", "经理技能事件", 22, 25),
        ):
            st = _make_state(exp_round=exp_r, round_no=exp_r, ps=ps, gold=200)
            res = lc.evaluate_story_event(ev_id, ev_name, st, self.strategy, {})
            self.assertEqual(res["scored_options"][0]["b_idx"], "2")
            self.assertTrue(res["scored_options"][0].get("must_pick_skill"))
            self.assertIn("必选", res["recommendation"])
            self.assertNotIn("注意补体", res["recommendation"])

    def test_w5_tuesday_reserves_same_shop_potion_cash_for_boost_book(self):
        """实盘回归：第 5 周周二 R30 (69体/172金/+110周六补助) 货架同有 70金精力饮料++ 与 130金器材指导书+，
        必须预留 70 金稳药现金流并拦截器材指导书+，防止次日 R31 断体买不起药。"""
        st = _make_state(exp_round=30, round_no=20, ps=69, gold=172)
        st["round_type"] = 1
        st["active_states"] = {492}  # 周六 +110 补助（周六才发，救不了 R31 断体）
        st["teammate_char_ids"] = [1012, 1013, 1011, 1008]
        st["store_items"] = [
            {"id": 1003, "num": 1, "price": 70},
            {"id": 1182, "num": 1, "price": 130},
        ]
        scored_crit = [{
            "idx": 2,
            "name": "2号·弹跳",
            "score": 146.8,
            "cmd": {"idx": 2, "ps": -25, "fail_rate": 0, "gold_count": 1, "rainbow_count": 0, "total_stat_gain": 65},
        }]
        pot_res, pot_reason = lc.calc_weekday_shop_potion_reserve(st, scored_cmds=scored_crit)
        self.assertEqual(pot_res, 70)
        self.assertIn("精力饮料++", pot_reason)

        eb = lc.eval_equip_boost_shop_advice("equip_boost_free", lc.STORE_ITEM_CATALOG[1182], 130, st, scored_crit, 30, 1)
        self.assertFalse(eb["recommend"])
        self.assertNotIn("器材指导书+", lc.format_weekday_shop_tip(st, self.strategy, scored_cmds=scored_crit))
        self.assertNotIn("器材指导书+", lc.extract_weekday_shop_badge(st, scored_crit))

        # 资金宽裕（买完 130 金书后仍够留 70 金稳药 + 10 金底仓）时正常推荐
        st_rich = lc.clone_state_snapshot(st)
        st_rich["gold"] = 240
        eb_rich = lc.eval_equip_boost_shop_advice("equip_boost_free", lc.STORE_ITEM_CATALOG[1182], 130, st_rich, scored_crit, 30, 1)
        self.assertTrue(eb_rich["recommend"])

    def test_equip_boost_multiplier_and_high_ps_potion_reserve_no_false_block(self):
        """实盘回归：
        1) 周二满体(130体)且货架仅含扣属性苦味饮料(1201)时，绝不误锁药钱拦截器材指导教程；
        2) 周三健康体力(93体，近2训不破安全线)有精力饮料+时，不误锁药钱拦截 100 金教程；
        3) eval_equip_boost_shop_advice 必须计入当回合队友/经理合训倍率 expected_bonus_pct，
           且保持「当回合最优训无暴击圈严禁推荐」铁律。"""
        # 1) W6 周二 ER=37 130 满体 + 60金苦味饮料 + 100金器材指导教程
        st_w6 = _make_state(exp_round=37, round_no=25, ps=130, gold=120)
        st_w6["round_type"] = 1
        st_w6["note_egg_seen"] = True
        st_w6["teammate_char_ids"] = [1012, 1013, 1046, 1007]
        st_w6["store_items"] = [
            {"id": 1201, "num": 1, "price": 60},   # 苦味饮料（扣属性，不纳入稳药预留）
            {"id": 20010, "num": 1, "price": 100},  # 器材指导教程
        ]
        scored_w6 = [{
            "idx": 3,
            "name": "3号·防守",
            "score": 124.6,
            "expected_bonus_pct": 250.0,
            "cmd": {"idx": 3, "ps": -18, "fail_rate": 0, "gold_count": 1, "rainbow_count": 0, "total_stat_gain": 42},
        }]
        pot_res_w6, _ = lc.calc_weekday_shop_potion_reserve(st_w6, scored_cmds=scored_w6)
        self.assertEqual(pot_res_w6, 0)
        eb_w6 = lc.eval_equip_boost_shop_advice("equip_boost_ps", lc.STORE_ITEM_CATALOG[20010], 100, st_w6, scored_w6, 37, 1)
        self.assertTrue(eb_w6["recommend"])
        self.assertGreater(eb_w6["est_ev"], eb_w6["gold_opp"])

        # 2) W5 周三 ER=31 93体 233金（含120底仓）+ 50金精力饮料+ + 100金教程：
        #    常规阵容(安全线55) 近2训后 93-18-22=53 >= 50 不误锁；有望月(59体线) 95体不误锁、85体则正确留药保线
        st_w5 = _make_state(exp_round=31, round_no=21, ps=93, gold=233)
        st_w5["round_type"] = 1
        st_w5["teammate_char_ids"] = [1008, 1013, 1046, 1030]
        st_w5["store_items"] = [
            {"id": 1002, "num": 1, "price": 50},
            {"id": 20010, "num": 1, "price": 100},
        ]
        scored_w5 = [{
            "idx": 2,
            "name": "2号·弹跳",
            "score": 174.7,
            "expected_bonus_pct": 280.0,
            "cmd": {"idx": 2, "ps": -18, "fail_rate": 0, "gold_count": 0, "rainbow_count": 1, "total_stat_gain": 65},
        }]
        pot_res_w5, _ = lc.calc_weekday_shop_potion_reserve(st_w5, scored_cmds=scored_w5)
        self.assertEqual(pot_res_w5, 0)
        eb_w5 = lc.eval_equip_boost_shop_advice("equip_boost_ps", lc.STORE_ITEM_CATALOG[20010], 100, st_w5, scored_w5, 31, 2)
        self.assertTrue(eb_w5["recommend"])

        st_w5_mz = lc.clone_state_snapshot(st_w5)
        st_w5_mz["teammate_char_ids"] = [1012, 1013, 1046, 1030]  # 望月 59 体线
        st_w5_mz["ps"] = 95
        self.assertEqual(lc.calc_weekday_shop_potion_reserve(st_w5_mz, scored_cmds=scored_w5)[0], 0)
        st_w5_mz["ps"] = 85
        self.assertEqual(lc.calc_weekday_shop_potion_reserve(st_w5_mz, scored_cmds=scored_w5)[0], 50)

        # 3) 当回合最优训无暴击圈时严禁推荐（防止买入当回合空转 1 天）
        scored_no_crit = [{
            "idx": 2,
            "name": "2号·弹跳",
            "score": 150.0,
            "expected_bonus_pct": 280.0,
            "cmd": {"idx": 2, "ps": -18, "fail_rate": 0, "gold_count": 0, "rainbow_count": 0, "total_stat_gain": 60},
        }]
        eb_nc = lc.eval_equip_boost_shop_advice("equip_boost_free", lc.STORE_ITEM_CATALOG[1182], 130, st_w5, scored_no_crit, 31, 2)
        self.assertFalse(eb_nc["recommend"])

    def test_weekend_sat_train_headline_surfaces_fail_rate(self):
        """实盘回归：周六百目鬼低体加训无药清零失败率时，顶栏主路线标题必须显式标出 ⚠️X%失败；
        若商店有稳药先喝清零失败率，则不再误标失败率。"""
        st = _make_wk_state(
            exp_round=13,
            weekend_day=1,
            ps=40,
            gold=212,
            store_items=[{"id": 1113, "num": 1, "price": 80}],
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
        )
        st["teammate_char_ids"] = [1012, 1013, 1011, 1008]
        st["weekend_train"] = True
        st["weekend_train_cmds"] = [
            _make_cmd(
                1,
                {101: 110, 105: 35},
                ps=-5,
                fail_rate=20,
                sup_cards=[{"card_id": 11002, "val": 2}],
                sup_count=1,
                gold_count=0,
                rainbow_count=1,
                mate_ids=[1012, 1011],
                mate_count=2,
                is_manager=True,
            ),
            _make_cmd(2, {102: 20}, ps=-4, fail_rate=20),
            _make_cmd(3, {103: 20}, ps=-4, fail_rate=20),
            _make_cmd(4, {104: 20}, ps=-4, fail_rate=20),
            _make_cmd(5, {105: 20}, ps=-4, fail_rate=20),
            _make_cmd(6, {106: 20}, ps=4, fail_rate=0),
        ]
        wk = lc.evaluate_weekend_and_shop(st, self.strategy)
        self.assertIn("加训【1号·投射】", wk["headline"])
        self.assertIn("⚠️20%失败", wk["headline"])
        self.assertIn("⚠️20%失败", wk["best_compact"])

        # 若商店有稳药先喝清零失败率，则主标题转为先买药且不再标 ⚠️20%失败
        st_pot = lc.clone_state_snapshot(st)
        st_pot["store_items"] = [{"id": 1001, "num": 1, "price": 25}]
        wk_pot = lc.evaluate_weekend_and_shop(st_pot, self.strategy)
        self.assertIn("加训【1号·投射】", wk_pot["headline"])
        self.assertNotIn("⚠️20%失败", wk_pot["headline"])

    def test_friday_sat_dm_risk_covers_cmd6_and_exempts_star2_and_multiday_shield(self):
        """实盘回归（R26 0体神之庇佑最后1天）：
        1) 周五次日百目鬼周六加训低体风险必须统一覆盖 1~6 号全部训练（含 6号·意识 完训后仍 <49 体），不再漏扣；
        2) 若 6号·意识 回体后达到 >=49 体（如 46+4=50），安全豁免；
        3) 2★ 百目鬼在常规周 (R26) 可周六休整/周日加训而豁免，但决赛周五 R46 (R48 无周日) 仍须扣减；
        4) 多日神之庇佑 (state_id=205, round_num>=2) 明日周六仍锁 0% 失败时自动豁免。"""
        st = _make_state(exp_round=26, round_no=18, ps=0, gold=56)
        st["teammate_char_ids"] = [1030, 1046, 1012, 1013]
        st["main_char_id"] = 1007
        st["active_states"] = {205, 465}
        st["state_rounds"] = {205: 1, 465: 993}  # 神之庇佑仅剩本日最后1回合，周六失效
        st["store_items"] = [{"id": 1131, "num": 0, "price": 70}]  # 商店无药且庇佑售罄
        cmds = [
            _make_cmd(1, {101: 33, 105: 15}, ps=-18, fail_rate=0),
            _make_cmd(2, {102: 21, 106: 10}, ps=-23, fail_rate=0),
            _make_cmd(
                3, {103: 30, 101: 13}, ps=-27, fail_rate=0,
                sup_cards=[{"card_id": 758663032125779, "val": 2}],
                sup_count=1, rainbow_count=1, mate_ids=[1030, 1046], mate_count=2,
            ),
            _make_cmd(4, {104: 18, 102: 10}, ps=-23, fail_rate=0, mate_ids=[1013], mate_count=1),
            _make_cmd(5, {105: 16, 103: 8}, ps=-18, fail_rate=0),
            _make_cmd(
                6, {106: 19, 104: 9}, ps=4, fail_rate=0,
                mate_ids=[1012], mate_count=1, is_manager=True,
            ),
        ]

        # 1) 0★ 百目鬼 + 0体 + 庇佑剩1回合：3号与6号均须扣周六加训低体风险，休息稳居第1并标明保周六加训
        sc = ev_engine.score_training_turn(st, cmds, self.strategy)
        by_idx = {x["idx"]: x for x in sc}
        self.assertEqual(sc[0]["idx"], 0)
        self.assertIn("保周六加训", by_idx[0]["hud_tags"])
        self.assertIn("周六加训低体风险", by_idx[3]["reasons"])
        self.assertIn("周六加训低体风险", by_idx[6]["reasons"])
        self.assertLess(by_idx[6]["score"], by_idx[0]["score"] - 50.0)

        # 2) ps=46 时点 6号 (+4 -> 50 >= 49) 不触发周六风险，而 3号 (-27 -> 19 < 49) 仍触发
        st_46 = lc.clone_state_snapshot(st)
        st_46["ps"] = 46
        by_46 = {x["idx"]: x for x in ev_engine.score_training_turn(st_46, cmds, self.strategy)}
        self.assertNotIn("周六加训低体风险", by_46[6]["reasons"])
        self.assertIn("周六加训低体风险", by_46[3]["reasons"])

        # 3) 2★ 百目鬼在常规周五 R26 豁免（可周日加训），但决赛周五 R46（R48无周日）仍不豁免
        st_s2 = lc.clone_state_snapshot(st)
        st_s2["char_talents"] = {1013: {10131: 1, 10132: 1}}
        by_s2 = {x["idx"]: x for x in ev_engine.score_training_turn(st_s2, cmds, self.strategy)}
        self.assertNotIn("周六加训低体风险", by_s2[3]["reasons"])
        self.assertNotIn("周六加训低体风险", by_s2[6]["reasons"])

        st_s2_r46 = lc.clone_state_snapshot(st_s2)
        st_s2_r46["exp_round"] = 46
        st_s2_r46["round"] = 28
        by_s2_r46 = {x["idx"]: x for x in ev_engine.score_training_turn(st_s2_r46, cmds, self.strategy)}
        self.assertIn("周六加训低体风险", by_s2_r46[3]["reasons"])
        self.assertIn("周六加训低体风险", by_s2_r46[6]["reasons"])

        # 4) 神之庇佑剩 >=2 回合（覆盖明日周六）时自动豁免周六低体风险
        st_sh2 = lc.clone_state_snapshot(st)
        st_sh2["state_rounds"] = {205: 2, 465: 993}
        by_sh2 = {x["idx"]: x for x in ev_engine.score_training_turn(st_sh2, cmds, self.strategy)}
        self.assertNotIn("周六加训低体风险", by_sh2[3]["reasons"])
        self.assertNotIn("周六加训低体风险", by_sh2[6]["reasons"])


class TestW1CashflowAndShantangStockFixes(unittest.TestCase):
    """回归验证：W1 跨周留金无倒挂 + 低体入下周药费挤出 + 急招小费翻倍 + 闪堂电炒股现金流保护。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_w1_keep_gold_no_inversion_and_low_ps_crowdout_concave(self) -> None:
        st_w1 = _make_wk_state(exp_round=7, round_no=5, ps=68, gold=150, weekend_day=2)
        st_w1["main_char_id"] = 1001
        st_w1["active_states"] = set()
        st_w6 = lc.clone_state_snapshot(st_w1)
        st_w6["exp_round"] = 42
        st_w6["round"] = 30

        # 1) W1 常规留金区间 (50~400金) 全程严格不低于 W6（根治 W1 300/400 金反低于 W6 的跨周倒挂）
        for g in (50, 100, 200, 300, 400):
            self.assertGreater(
                ev_engine.calc_keep_gold_ev(g, st_w1),
                ev_engine.calc_keep_gold_ev(g, st_w6),
                f"W1 keep_gold({g}) 应严格高于 W6",
            )

        # 2) 低体药费挤出（带望月 safe_ps_floor=74）：低体卡底仓(g=50, end_ps=68)受罚、高金(g=200)零罚、不奖低体、全网格离散凹无锯齿
        st_w1["teammate_char_ids"] = [1012]
        kg_hi_ps_50 = ev_engine.calc_keep_gold_ev(50, st_w1, end_ps=85)
        kg_lo_ps_50 = ev_engine.calc_keep_gold_ev(50, st_w1, end_ps=68)
        self.assertLess(kg_lo_ps_50, kg_hi_ps_50 - 6.0)
        self.assertEqual(
            ev_engine.calc_keep_gold_ev(200, st_w1, end_ps=68),
            ev_engine.calc_keep_gold_ev(200, st_w1, end_ps=85),
        )
        vals = [ev_engine.calc_keep_gold_ev(g, st_w1, end_ps=68) for g in range(0, 401)]
        for g in range(1, 400):
            self.assertGreater(vals[g], vals[g - 1])
            self.assertLessEqual(round(vals[g + 1] - 2 * vals[g] + vals[g - 1], 6), 1e-9)

    def test_w1_sunday_potion_heavy_work_beats_gasha_98_generic_and_shantang(self) -> None:
        # 复现 2026-12-05 实机 W1 周日场景：ER=7, ps=68, gold=150, 重急招 + 2 瓶 30 金精力药 + 扭蛋 #98(100金)
        st = _make_wk_state(
            exp_round=7, round_no=5, ps=68, gold=150, weekend_day=2,
            store_items=[
                {"id": 1113, "num": 1, "price": 80},
                {"id": 1001, "num": 2, "price": 30},
            ],
        )
        st["props"] = {101: 720, 102: 657, 103: 433, 104: 426, 105: 597, 106: 342}
        st["prop_max"] = {101: 1857, 102: 2270, 103: 1871, 104: 1680, 105: 2170, 106: 1695}
        st["teammate_char_ids"] = [1030, 1046, 1012, 1013]
        st["supactor_trammel"] = {11004: 26, 11002: 92, 32003: 51, 16003: 46, 35002: 66}
        st["weekend_selections"][20] = {
            "sel_id": 20, "status": 4, "is_urgent": True, "ps_cost": -25,
            "base_gold": 220, "tips_gold": 30, "total_gold": 250,
        }
        st["weekend_teammates"] = {19: 1, 13: 3}
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 28, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 48, "price": 80, "mates": 0},
            {"idx": 3, "cfg_id": 98, "price": 100, "mates": 0},
        ]

        # 1) 通用角色（非闪堂、无 396 炒股状态）：吃药 + 急招重打工也必须稳压 #98 扭蛋
        st_gen = lc.clone_state_snapshot(st)
        st_gen["main_char_id"] = 1001
        st_gen["active_states"] = set()
        adv_gen = lc.evaluate_weekend_and_shop(st_gen, self.strategy)
        self.assertEqual(adv_gen["best_act"], (8, 20), f"通用局应首选吃药+急招重打工: {adv_gen['headline']}")
        self.assertGreater(
            adv_gen["act_ev_map"][(8, 20)]["total_ev"],
            adv_gen["act_ev_map"][(6, 17)]["total_ev"] + 15.0,
        )

        # 2) 闪堂电 (1007 + state 396)：留金保护进一步拉开差距且主动留钱不买低性价比 80 金手册
        st_st = lc.clone_state_snapshot(st)
        st_st["main_char_id"] = 1007
        st_st["active_states"] = {396}
        adv_st = lc.evaluate_weekend_and_shop(st_st, self.strategy)
        self.assertEqual(adv_st["best_act"], (8, 20))
        self.assertGreater(
            adv_st["act_ev_map"][(8, 20)]["total_ev"] - adv_st["act_ev_map"][(6, 17)]["total_ev"],
            50.0,
        )
        self.assertEqual([b["id"] for b in adv_st["recommended_shop_buys"]], [1001])

        # 3) 闪堂电 W2 周日刷出 120 金 #82 笔记彩蛋时仍稳买 #82；W5 周末 (ER=35 >= 32) 自动解除炒股留金保护
        st_w2_82 = lc.clone_state_snapshot(st_st)
        st_w2_82["exp_round"] = 14
        st_w2_82["round"] = 10
        st_w2_82["ps"] = 72
        st_w2_82["gold"] = 325
        st_w2_82["gashapon_list"] = [{"idx": 1, "cfg_id": 82, "price": 120, "mates": 0}]
        adv_w2 = lc.evaluate_weekend_and_shop(st_w2_82, self.strategy)
        self.assertEqual(adv_w2["best_act"], (6, 17))

        st_w5_st = lc.clone_state_snapshot(st_st)
        st_w5_st["exp_round"] = 35
        st_w5_st["round"] = 25
        st_w5_gen = lc.clone_state_snapshot(st_w5_st)
        st_w5_gen["main_char_id"] = 1001
        st_w5_gen["active_states"] = set()
        self.assertEqual(
            ev_engine.calc_keep_gold_ev(250, st_w5_st),
            ev_engine.calc_keep_gold_ev(250, st_w5_gen),
        )

    def test_weekend_train_pre_drink_activates_mochizuki_and_clarice_passive(self) -> None:
        # 复现 2026-12-06 实机 W5 周六场景：ER=34, ps=52, gold=285, 望月透 Lv7(55体线),
        # 商店有酸奶(1141, 100金+60体), 周末扭蛋 5 折，3号防守为彩圈+双队友(-6体, 0%失败)。
        st = _make_wk_state(
            exp_round=34,
            round_no=24,
            ps=52,
            gold=285,
            weekend_day=1,
            store_items=[
                {"id": 1141, "num": 1, "price": 100},
                {"id": 1051, "num": 1, "price": 60},
            ],
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 40, "mates": 0}],
        )
        st["main_char_id"] = 1007
        st["teammate_char_ids"] = [1030, 1046, 1012, 1013]
        st["char_talents"] = {
            1007: {100701: 7},
            1030: {103001: 7},
            1046: {104601: 7},
            1012: {101201: 7},
            1013: {101301: 7},
        }
        st["weekend_selections"][17]["status"] = 2  # 扭蛋 5 折
        st["weekend_train"] = True
        st["weekend_train_cmds"] = [
            _make_cmd(1, {101: 29, 105: 14}, ps=-4, fail_rate=0),
            _make_cmd(2, {102: 36, 106: 15}, ps=-5, fail_rate=0, mate_ids=[1046], mate_count=1),
            _make_cmd(
                3, {103: 55, 101: 21}, ps=-6, fail_rate=0,
                mate_ids=[1013, 1030], mate_count=2, rainbow_count=1,
            ),
            _make_cmd(4, {104: 35, 102: 19}, ps=-4, fail_rate=0),
            _make_cmd(5, {105: 31, 103: 12}, ps=-5, fail_rate=0, mate_ids=[1012], mate_count=1, is_manager=True),
            _make_cmd(6, {106: 32, 104: 14}, ps=5, fail_rate=0),
        ]

        # 1) 望月 55 体线：周六必须先喝酸奶再加训【3号·防守】，且商店推荐同步高亮 1141
        adv = lc.evaluate_weekend_and_shop(st, self.strategy)
        self.assertEqual(adv["best_act"], (0, 3))
        sat_leg, sun_leg = adv["best_compact"].split("➔")
        self.assertIn("酸奶", sat_leg, f"周六应先喝酸奶激活望月被动: {adv['best_compact']}")
        self.assertNotIn("酸奶", sun_leg, f"周六已喝酸奶，周日不得重复出现酸奶: {adv['best_compact']}")
        self.assertEqual([b["id"] for b in adv["recommended_shop_buys"]], [1141])
        self.assertIn("望月55体线", adv["recommended_shop_buys"][0]["reason"])

        # 与不给酸奶对照：先喝酸奶激活望月被动应明显多赚 (>+20 EV 净差，含买药体能差)
        st_no_pot = lc.clone_state_snapshot(st)
        st_no_pot["store_items"] = [{"id": 1051, "num": 1, "price": 60}]
        adv_no_pot = lc.evaluate_weekend_and_shop(st_no_pot, self.strategy)
        self.assertGreater(adv["best_ev"] - adv_no_pot["best_ev"], 45.0)

        # 2) 同时存在 30 金小药(+10体) 与 100 金酸奶(+60体) 时：预算非过剩(220金，W5 已解除 #82 底仓)下周六直接喝酸奶(100金)，不额外多花 30 金买小药
        st_two_pots = lc.clone_state_snapshot(st)
        st_two_pots["gold"] = 220
        st_two_pots["store_items"] = [
            {"id": 1001, "num": 1, "price": 30},
            {"id": 1141, "num": 1, "price": 100},
        ]
        adv_two = lc.evaluate_weekend_and_shop(st_two_pots, self.strategy)
        self.assertEqual([b["id"] for b in adv_two["recommended_shop_buys"]], [1141])

        # 3) 0 队友 0 经理的单人加训（且 0% 失败率）：望月被动本就不生效，不应在周六无谓提前买药
        st_solo = lc.clone_state_snapshot(st)
        st_solo["weekend_train_cmds"] = [
            _make_cmd(1, {101: 29, 105: 14}, ps=-4, fail_rate=0),
            _make_cmd(2, {102: 20, 106: 10}, ps=-5, fail_rate=0),
            _make_cmd(3, {103: 90, 101: 40}, ps=-6, fail_rate=0, rainbow_count=1),
            _make_cmd(4, {104: 20, 102: 10}, ps=-4, fail_rate=0),
            _make_cmd(5, {105: 20, 103: 10}, ps=-5, fail_rate=0),
            _make_cmd(6, {106: 20, 104: 10}, ps=5, fail_rate=0),
        ]
        adv_solo = lc.evaluate_weekend_and_shop(st_solo, self.strategy)
        if adv_solo["best_act"] == (0, 3):
            self.assertEqual(adv_solo["recommended_shop_buys"], [], f"单人训不触发望月，不应周六提前买药: {adv_solo['best_compact']}")

        # 4) 克拉丽丝 (1009, Lv1 60体线) 在 ps=56 时同样触发周六先喝酸奶再加训
        st_cl = lc.clone_state_snapshot(st)
        st_cl["ps"] = 56
        st_cl["teammate_char_ids"] = [1030, 1046, 1009, 1013]
        st_cl["char_talents"] = {
            1007: {100701: 7},
            1030: {103001: 7},
            1046: {104601: 7},
            1009: {100901: 1},  # Lv1 -> 60体线
            1013: {101301: 7},
        }
        adv_cl = lc.evaluate_weekend_and_shop(st_cl, self.strategy)
        self.assertEqual(adv_cl["best_act"], (0, 3))
        self.assertEqual([b["id"] for b in adv_cl["recommended_shop_buys"]], [1141])
        self.assertIn("克拉丽丝60体线", adv_cl["recommended_shop_buys"][0]["reason"])

        # 5) 末周 R48 单动加训：52体/120金，商店有 30 金精力饮料(+10体) + 60 金属性书(+20)
        #    先花 30 金买药激活望月(+26 EV) + 买 60 金属性书，远胜省下 30 金干点低倍率训练
        st_r48 = lc.clone_state_snapshot(st)
        st_r48["exp_round"] = 48
        st_r48["round"] = 33
        st_r48["gold"] = 120
        st_r48["store_items"] = [
            {"id": 1001, "num": 1, "price": 30},
            {"id": 1051, "num": 1, "price": 60},
        ]
        adv_r48 = lc.evaluate_weekend_and_shop(st_r48, self.strategy)
        self.assertEqual(adv_r48["best_act"], (0, 3))
        buy_ids_r48 = [b["id"] for b in adv_r48["recommended_shop_buys"]]
        self.assertIn(1001, buy_ids_r48, f"R48 末训应先买 30 金精力饮料激活望月被动: {adv_r48['best_compact']}")
        self.assertIn(1051, buy_ids_r48)

        # 6) 周日 2★ 百目鬼留训 (ER=35, ps=52)：先喝酸奶计入望月被动抬升，总 EV 显著高于已过线但未增幅的旧估值
        st_sun = lc.clone_state_snapshot(st)
        st_sun["exp_round"] = 35
        st_sun["weekend_day"] = 2
        st_sun["char_talents"][1013][10132] = 1  # 2★ 百目鬼
        adv_sun = lc.evaluate_weekend_and_shop(st_sun, self.strategy)
        st_sun_high = lc.clone_state_snapshot(st_sun)
        st_sun_high["ps"] = 58  # 已经在望月 55 体线上方，但同场也喝酸奶
        adv_sun_high = lc.evaluate_weekend_and_shop(st_sun_high, self.strategy)
        # 两者的 3 号加训都以 >=55 体执行，终局差仅来自 6 点起始体力势差（约 ~6~10 EV），绝不应再差出 26+ EV 望月漏算缺口
        diff_sun = adv_sun_high["act_ev_map"][(0, 3)]["total_ev"] - adv_sun["act_ev_map"][(0, 3)]["total_ev"]
        self.assertLess(
            diff_sun,
            15.0,
            f"周日 52 体先喝酸奶应已计入望月被动抬升，与 58 体差应仅剩少量体力势差而非 26+ 断档: diff={diff_sun:.1f}",
        )

    def test_weekend_net_ev_normalizes_ryuguji_and_baseline_gold(self):
        """周末展示口径统一扣除进周末前底仓留金势能 base_keep_gold_ev，消除龙宫寺 650 金心愿期 1200+ 虚胖，同时保持 raw best_ev 单调性与差值零漂移。"""
        ryu_task = {"status": 1, "target": 650, "deadline_round": 31}

        def _make_wk_state(er, wd, gold, active_task=None, weekend_train=False):
            st = lc.make_initial_state()
            st["main_char_id"] = 1002
            st["teammate_char_ids"] = [1046, 1012, 1013, 1007]
            st["exp_round"] = er
            st["round"] = er
            st["round_type"] = 2
            st["weekend_day"] = wd
            st["ps"] = 90
            st["ps_max"] = 130
            st["gold"] = gold
            st["props"] = {k: 400 + er * 18 for k in range(101, 107)}
            st["prop_max"] = {k: 1800 for k in range(101, 107)}
            st["train_levels"] = {k: 3 for k in range(1, 7)}
            st["store_items"] = [{"id": 1121, "num": 1, "price": 30}]
            st["gashapon_list"] = [
                {"idx": 1, "cfg_id": 11, "price": 60, "mates": 1},
                {"idx": 2, "cfg_id": 16, "price": 120, "mates": 0},
            ]
            st["minigame_list"] = [{"idx": 1, "game_id": 1, "price": 60, "mates": 1}]
            st["active_gold_task"] = active_task
            if weekend_train:
                st["weekend_train"] = True
                st["weekend_train_cmds"] = [
                    _make_cmd(
                        i,
                        {100 + i: 28},
                        ps=-20 if i != 6 else 5,
                        fail_rate=0,
                        mate_count=2 if i == 1 else 0,
                        mate_ids=[1046, 1012] if i == 1 else [],
                    )
                    for i in range(1, 7)
                ]
            return st

        # 1) 龙宫寺 W4 周日 520 金 / 580 金：raw best_ev > 1200 且满足预算单调性，net_best_ev 剥离底仓势能
        #    （520 金打工跨 580 线救活 4 天买单含 +280 达标悬崖，真实净增 ~388 EV；580 金已过线不虚胖 < 80 EV）
        st_520 = _make_wk_state(28, 2, 520, active_task=ryu_task)
        st_580 = _make_wk_state(28, 2, 580, active_task=ryu_task)
        wk_520 = lc.evaluate_weekend_and_shop(st_520, self.strategy)
        wk_580 = lc.evaluate_weekend_and_shop(st_580, self.strategy)
        self.assertGreater(wk_520["best_ev"], 1200.0)
        self.assertGreaterEqual(wk_580["best_ev"], wk_520["best_ev"])
        self.assertAlmostEqual(wk_520["net_best_ev"], round(wk_520["best_ev"] - wk_520["base_keep_gold_ev"], 1), places=1)
        self.assertAlmostEqual(wk_580["net_best_ev"], round(wk_580["best_ev"] - wk_580["base_keep_gold_ev"], 1), places=1)
        self.assertGreater(wk_520["net_best_ev"], 300.0)
        self.assertLess(wk_520["net_best_ev"], 500.0)
        self.assertLess(wk_580["net_best_ev"], 80.0)
        self.assertIn(f"EV:{wk_520['net_best_ev']:.0f}", wk_520["headline"])
        self.assertIn(f"EV:{wk_580['net_best_ev']:.0f}", wk_580["headline"])
        # 任意两动作的 raw 差值与 net 差值严格相等
        acts_520 = list(wk_520["act_ev_map"].values())
        self.assertGreaterEqual(len(acts_520), 2)
        self.assertAlmostEqual(
            acts_520[0]["total_ev"] - acts_520[1]["total_ev"],
            acts_520[0]["net_total_ev"] - acts_520[1]["net_total_ev"],
            places=1,
        )

        # 2) 周六带百目鬼加训 + 650 金任务（460 金差 120 金，两天跨 580 线含 +280 救活买单奖，net_best 远低于 raw 1400+ 底仓虚胖）
        st_sat = _make_wk_state(27, 1, 460, active_task=ryu_task, weekend_train=True)
        wk_sat = lc.evaluate_weekend_and_shop(st_sat, self.strategy)
        self.assertGreater(wk_sat["base_keep_gold_ev"], 900.0)
        self.assertGreater(wk_sat["net_best_ev"], 350.0)
        self.assertLess(wk_sat["net_best_ev"], 650.0)
        self.assertIn(f"两天EV:{wk_sat['net_best_ev']:.0f}", wk_sat["headline"])
        top_tr = wk_sat["scored_sat_trains"][0]
        self.assertAlmostEqual(
            top_tr["net_route_ev"],
            round(top_tr["route_ev"] - wk_sat["base_keep_gold_ev"], 1),
            places=1,
        )

        # 3) R48 毕业末周：base_keep_gold_ev 严格为 0，net_best_ev == best_ev
        st_r48 = _make_wk_state(48, 1, 300, active_task=None)
        wk_r48 = lc.evaluate_weekend_and_shop(st_r48, self.strategy)
        self.assertEqual(wk_r48["base_keep_gold_ev"], 0.0)
        self.assertEqual(wk_r48["net_best_ev"], wk_r48["best_ev"])

    def test_weekend_shop_baseline_stripping_and_pre_post_shop_invariance(self):
        """实机回归(2026-12-31)：高现金商店流未扫货前剥离纯扫货基线 shop_baseline_ev，
        消除打工角标虚高 1700~2000+ 与买完店暴跌跳变，并同步校准单卡 net_ev 与周六 (今+xx) 边际金价。"""
        store_strat = lc.load_strategy("store_flow")

        def _make_ch6_store_wk(er, wd, gold, store_items, *, arashi_used=0, weekday_outing=False, gasha_cont=False):
            st = lc.make_initial_state()
            st["chapter_cfg_id"] = 6
            st["main_char_id"] = 1015  # 羽田
            st["teammate_char_ids"] = [1037, 1019, 1041, 1039]  # 降旗/名雪/岚山/白神
            st["char_talents"] = {1019: {101902: 2}}
            st["exp_round"] = er
            st["round"] = er
            st["round_type"] = 1 if weekday_outing else 2
            st["weekend_day"] = 0 if weekday_outing else wd
            st["weekday_outing"] = weekday_outing
            st["gasha_is_continue"] = gasha_cont
            st["ps"] = 90
            st["ps_max"] = 130
            st["gold"] = gold
            st["props"] = {101: 1800, 102: 1350, 103: 1300, 104: 700, 105: 1850, 106: 1350}
            st["prop_max"] = {k: 2600 for k in range(101, 107)}
            st["train_levels"] = {k: 2 for k in range(1, 7)}
            st["blizzard_buildings"] = {21: 8, 22: 8, 23: 9}
            st["blizzard_temp"] = 4
            st["active_states"] = {9910208, 9910308, 9910409}
            st["store_items"] = list(store_items)
            if arashi_used > 0:
                st["item_restock_tbl"] = {31036: arashi_used}
            st["gashapon_list"] = [
                {"idx": 1, "cfg_id": 11, "price": 80, "mates": 0},
                {"idx": 2, "cfg_id": 16, "price": 100, "mates": 0},
            ]
            st["minigame_list"] = [
                {"idx": 1, "game_id": 1, "price": 100, "mates": 0},
            ]
            return st

        shelf = [
            {"id": 31036, "num": 2, "price": 70},   # 体能秘籍+
            {"id": 31041, "num": 2, "price": 100},  # 意识秘籍++
            {"id": 31024, "num": 2, "price": 70},   # 弹跳秘籍+
            {"id": 31027, "num": 2, "price": 30},   # 防守秘籍
        ]  # 货架总价 540 金（4 种全买）

        # 1) W5 周日 1900 金（超过 c2 溢仓线），固定岚山补货已用满（arashi_used=6）以检验纯货架扫货前 vs 扫货后精确零跳变
        st_pre = _make_ch6_store_wk(35, 2, 1900, shelf, arashi_used=6)
        st_post = _make_ch6_store_wk(35, 2, 1900 - 540, [], arashi_used=6)
        wk_pre = lc.evaluate_weekend_and_shop(st_pre, store_strat)
        wk_post = lc.evaluate_weekend_and_shop(st_post, store_strat)

        self.assertGreater(wk_pre["shop_baseline_ev"], 250.0)
        self.assertEqual(wk_post["shop_baseline_ev"], 0.0)
        self.assertAlmostEqual(
            wk_pre["net_best_ev"],
            round(wk_pre["best_ev"] - wk_pre["base_keep_gold_ev"] - wk_pre["shop_baseline_ev"], 1),
            places=1,
        )
        # 扫货前与扫货后，重打工净 EV 及单卡街机/扭蛋净 EV 应保持完全一致（零跳变）
        self.assertAlmostEqual(
            wk_pre["act_ev_map"][(8, 20)]["net_total_ev"],
            wk_post["act_ev_map"][(8, 20)]["net_total_ev"],
            places=1,
        )
        self.assertAlmostEqual(
            wk_pre["scored_minigame"][0]["net_ev"],
            wk_post["scored_minigame"][0]["net_ev"],
            places=1,
        )
        self.assertAlmostEqual(
            wk_pre["scored_gashapon"][0]["net_ev"],
            wk_post["scored_gashapon"][0]["net_ev"],
            places=1,
        )
        # 任意两动作的 raw 差值与 net 差值严格相等
        self.assertAlmostEqual(
            wk_pre["act_ev_map"][(8, 20)]["total_ev"] - wk_pre["act_ev_map"][(8, 19)]["total_ev"],
            wk_pre["act_ev_map"][(8, 20)]["net_total_ev"] - wk_pre["act_ev_map"][(8, 19)]["net_total_ev"],
            places=1,
        )

        # 2) W5 周六 1700 金（含岚山 6 槽未买）：两天净 EV 剥离扫货不再虚胖 2000+，且 (今+xx) 按扣店后边际金价计算
        st_sat = _make_ch6_store_wk(34, 1, 1700, shelf, arashi_used=0)
        wk_sat = lc.evaluate_weekend_and_shop(st_sat, store_strat)
        self.assertGreater(wk_sat["shop_baseline_ev"], 200.0)
        self.assertLess(wk_sat["net_best_ev"], 700.0)
        self.assertGreater(wk_sat["act_ev_map"][(8, 20)]["sat_ev"], 80.0)

        # 3) 野上平日额外出行 & 连抽扭蛋弹窗：必须保留原留金基线（shop_baseline_ev == 0），不破坏跨尺对比
        st_wd_out = _make_ch6_store_wk(33, 0, 1500, shelf, arashi_used=6, weekday_outing=True)
        wk_wd_out = lc.evaluate_weekend_and_shop(st_wd_out, store_strat)
        self.assertEqual(wk_wd_out["shop_baseline_ev"], 0.0)
        self.assertEqual(wk_wd_out["net_ev_baseline"], wk_wd_out["base_keep_gold_ev"])

        st_cont = _make_ch6_store_wk(35, 2, 1500, shelf, arashi_used=6, gasha_cont=True)
        wk_cont = lc.evaluate_weekend_and_shop(st_cont, store_strat)
        self.assertEqual(wk_cont["shop_baseline_ev"], 0.0)
        self.assertEqual(wk_cont["net_ev_baseline"], wk_cont["base_keep_gold_ev"])

    def test_ryuguji_sat_gold_egg_and_w4_deadline_cliff_guard(self):
        """实机回归(2026-12-09/12-12)：龙宫寺650金心愿期 #58~#60 周六补助同源计价 + W4 死线周日 580 金 0/1 护栏 + 快照保留心愿。"""
        ryu_task = {"id": 116, "status": 1, "target": 650, "progress": 410, "left_round": 28, "deadline_round": 31}

        # 1) clone_state_snapshot 必须深拷贝 active_gold_task（修复离线复盘漏心愿上下文）
        st_snap = lc.make_initial_state()
        st_snap["active_gold_task"] = dict(ryu_task)
        st_cloned = lc.clone_state_snapshot(st_snap)
        self.assertEqual(st_cloned.get("active_gold_task"), ryu_task)
        st_cloned["active_gold_task"]["progress"] = 999
        self.assertEqual(st_snap["active_gold_task"]["progress"], 410)

        # 2) W2 周日 ER=14 (410 金) 遇 #60 (100金 换后续 4 个周六共 +440金，R31 死线前净赚 +120金)：
        #    必须强烈压倒 轻打工(+70金) 成为首选（修复旧版净 EV 仅 31.8 被轻打工 128 暴打的双标 Bug）
        st_w2 = _make_wk_state(
            exp_round=14,
            round_no=10,
            ps=66,
            gold=410,
            weekend_day=2,
            gashapon_list=[
                {"idx": 1, "cfg_id": 60, "price": 100, "mates": 0},
                {"idx": 2, "cfg_id": 17, "price": 100, "mates": 0},
            ],
        )
        st_w2["main_char_id"] = 1002
        st_w2["active_gold_task"] = dict(ryu_task)
        wk_w2 = lc.evaluate_weekend_and_shop(st_w2, self.strategy)
        by_cid = {g["cfg_id"]: g for g in wk_w2["scored_gashapon"]}
        self.assertGreater(by_cid[60]["net_ev"], 200.0, f"W2 #60 龙宫寺心愿期应 >200 净EV: {by_cid[60]}")
        self.assertEqual(wk_w2["best_act"], (6, 17), f"W2 410金遇#60必须首选抽扭蛋而非打工: {wk_w2['headline']}")

        # 3) W4 死线周日 ER=28 (602 金，eff_target=580，只有 22 金余量)：
        #    - 遇 5折街机(-50金 -> 552 < 580) 与 5折30金街机(-30金 -> 572 < 580) 与 #60(-100金, 死线前 pre_sats=0)：
        #      必须全部拦截，绝不推荐花穿 580 金导致 R31 650 金任务暴毙！
        #    - 610 金（刚好安全花 30 金剩 580）放行 30 金街机；630 金（刚好安全花 50 金剩 580）放行 50 金困难街机；
        #    - raw best_ev 全程严格满足预算单调性。
        st_w4 = _make_wk_state(
            exp_round=28,
            round_no=19,
            ps=125,
            gold=602,
            weekend_day=2,
            gashapon_list=[{"idx": 1, "cfg_id": 60, "price": 100, "mates": 0}],
        )
        st_w4["minigame_list"] = [
            {"idx": 1, "game_id": 9, "price": 50, "mates": 1},   # 5折弹跳困难(50金)
            {"idx": 2, "game_id": 34, "price": 30, "mates": 0},  # 5折运控简单(30金)
        ]
        st_w4["main_char_id"] = 1002
        st_w4["active_gold_task"] = dict(ryu_task)
        st_w4["weekend_special"] = {"minigame": True}
        wk_602 = lc.evaluate_weekend_and_shop(st_w4, self.strategy)
        self.assertNotIn(
            wk_602["best_act"],
            ((3, 6), (6, 17)),
            f"W4 死线周日 602 金绝不可推荐花穿 580 金的街机或延迟发钱蛋: {wk_602['headline']}",
        )
        self.assertLess(wk_602["scored_gashapon"][0]["net_ev"], -100.0)

        st_610 = lc.clone_state_snapshot(st_w4)
        st_610["gold"] = 610
        wk_610 = lc.evaluate_weekend_and_shop(st_610, self.strategy)
        self.assertEqual(wk_610["best_act"], (3, 6))
        self.assertIn("运控", wk_610["headline"])

        st_630 = lc.clone_state_snapshot(st_w4)
        st_630["gold"] = 630
        wk_630 = lc.evaluate_weekend_and_shop(st_630, self.strategy)
        self.assertEqual(wk_630["best_act"], (3, 6))
        self.assertIn("弹跳", wk_630["headline"])

        prev_raw = -1e9
        for g_chk in (480, 520, 580, 602, 610, 630, 700):
            s_chk = lc.clone_state_snapshot(st_w4)
            s_chk["gold"] = g_chk
            r_chk = lc.evaluate_weekend_and_shop(s_chk, self.strategy)
            self.assertGreaterEqual(r_chk["best_ev"], prev_raw - 1e-6, f"预算单调性在 gold={g_chk} 破坏")
            prev_raw = r_chk["best_ev"]


class TestFridayAndZeroFailShieldVpsFixes(unittest.TestCase):
    """2026-12-09 实机 R33 回归：常规周五衔接周末延续势能 + 多日神之庇佑(state_id=205)剥离低体失败悬崖 + 0金/周五神之庇佑提示修正。"""

    def setUp(self) -> None:
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    def test_friday_vps_matches_weekend_continuation_and_shield_strips_cliff_concavely(self) -> None:
        # 1) 常规周五 (R05/R12/R19/R26/R33) 完训后进入本周末，V_ps 严格对齐本周末延续势能（零跨日跳崖）
        for fri_r, sat_r in ((5, 6), (12, 13), (19, 20), (26, 27), (33, 34)):
            for has_dm in (False, True):
                mates = [1013, 1046, 1030, 1007] if has_dm else [1046, 1030, 1007, 1020]
                st_fri = _make_state(exp_round=fri_r, round_no=15, ps=55)
                st_fri["round_type"] = 1
                st_fri["teammate_char_ids"] = mates
                st_fri["supactor_trammel"] = {11004: 100}
                st_fri["fired_70"] = True
                st_fri["fired_71"] = True
                st_sat = lc.clone_state_snapshot(st_fri)
                st_sat["exp_round"] = sat_r
                st_sat["round_type"] = 2
                for p in (25, 55, 90, 130):
                    v_fri = ev_engine.calc_stamina_potential(p, st_fri, is_weekend=False)
                    v_sat = ev_engine.calc_stamina_potential(p, st_sat, is_weekend=True)
                    self.assertEqual(
                        v_fri, v_sat,
                        f"周五 R{fri_r} (dm={has_dm}) p={p} 应严格对齐周六 R{sat_r} 延续势能: {v_fri} vs {v_sat}",
                    )

        # 2) 多日神之庇佑 (state_id=205, round_num>=2) 剥离 0~55 悬崖溢价 (s1=s2)；仅剩 1 天 (明日失效) 不剥离
        st_r33 = _make_state(exp_round=33, round_no=26, ps=55)
        st_r33["teammate_char_ids"] = [1030, 1007, 1013, 1046]
        st_r33["supactor_trammel"] = {11004: 100}
        st_r33["fired_70"] = True
        st_r33["fired_71"] = True
        d_no_shield = ev_engine.calc_stamina_potential_delta(55, 30, st_r33, is_weekend=False)
        st_sh1 = lc.clone_state_snapshot(st_r33)
        st_sh1["active_states"] = {205}
        st_sh1["state_rounds"] = {205: 1}
        d_sh1 = ev_engine.calc_stamina_potential_delta(55, 30, st_sh1, is_weekend=False)
        st_sh2 = lc.clone_state_snapshot(st_r33)
        st_sh2["active_states"] = {205}
        st_sh2["state_rounds"] = {205: 2}
        d_sh2 = ev_engine.calc_stamina_potential_delta(55, 30, st_sh2, is_weekend=False)
        self.assertEqual(d_sh1, d_no_shield, "庇佑仅剩今日1回合时不得剥离次日悬崖溢价")
        self.assertAlmostEqual(d_no_shield, -36.25, places=2)
        self.assertAlmostEqual(d_sh2, -27.50, places=2)
        # 55~130 健康段势能不受 205 低体悬崖剥离影响
        self.assertEqual(
            ev_engine.calc_stamina_potential_delta(55, 130, st_sh2, is_weekend=False),
            ev_engine.calc_stamina_potential_delta(55, 130, st_r33, is_weekend=False),
        )

        # 3) 挂载 205(>=2天) 护盾时，全周次(含周中/周五/决赛)×双上限在整数网格严格单调非减且离散凹
        for exp_r in (4, 5, 17, 19, 23, 26, 31, 33, 38, 40, 44, 46):
            for ps_cap in (130, 140):
                st_c = _make_state(exp_round=exp_r, round_no=15, ps=55)
                st_c["ps_max"] = ps_cap
                st_c["active_states"] = {205}
                st_c["state_rounds"] = {205: 2}
                vals = [ev_engine.calc_stamina_potential(p, st_c, is_weekend=False) for p in range(0, ps_cap + 1)]
                for p in range(1, ps_cap):
                    self.assertGreaterEqual(vals[p], vals[p - 1] - 1e-9)
                    d2 = round(vals[p + 1] - 2 * vals[p] + vals[p - 1], 6)
                    self.assertLessEqual(d2, 1e-9, f"205护盾 R{exp_r} cap={ps_cap} p={p} 破坏离散凹性: d2={d2}")

    def test_r33_real_replay_with_205_shield_prefers_manager_coop_over_rest(self) -> None:
        """实机 2026-12-09 14:16 R33 (ps=55, 挂0金2天神之庇佑) 复现：3号防守(希雅+经理合训)稳居第1，不再误推休息。"""
        st = _make_state(exp_round=33, round_no=26, ps=55, gold=692)
        st["main_char_id"] = 1002
        st["teammate_char_ids"] = [1030, 1007, 1013, 1046]
        st["supactor_trammel"] = {11004: 100}
        st["fired_70"] = True
        st["fired_71"] = True
        st["mgr_charge"] = 1
        st["active_states"] = {205, 465, 466, 492}
        st["state_rounds"] = {205: 2, 465: 984, 466: 993, 492: 980}
        cmds = [
            _make_cmd(1, {101: 46, 105: 18}, ps=-20, fail_rate=0, rainbow_count=1, sup_count=2),
            _make_cmd(2, {102: 23, 106: 14}, ps=-18, fail_rate=0, sup_count=2),
            _make_cmd(3, {103: 22, 101: 10}, ps=-25, fail_rate=0, mate_ids=[1046], mate_count=1, is_manager=True),
            _make_cmd(4, {104: 22, 102: 10}, ps=-23, fail_rate=0, mate_ids=[1030], mate_count=1, sup_count=1),
            _make_cmd(5, {105: 18, 103: 9}, ps=-20, fail_rate=0),
            _make_cmd(6, {106: 17, 104: 7}, ps=4, fail_rate=0, mate_ids=[1007, 1013], mate_count=2),
        ]
        sc = ev_engine.score_training_turn(st, cmds, self.strategy)
        by_idx = {x["idx"]: x for x in sc}
        self.assertEqual(sc[0]["idx"], 3, f"挂2天0失败护盾时 R33 应稳选3号防守合训: {sc[:4]}")
        self.assertGreater(by_idx[3]["score"], by_idx[0]["score"] + 25.0)

    def test_weekday_shop_tip_zero_fail_free_and_no_negative_nag(self) -> None:
        """方案 B：orig_price > 0 的 0 金神之庇佑归位主求解器，0% 失败率不乱催白烧，高失败率精准推荐；付费 0% 失败率不再刷反向『勿买』提示。"""
        st = _make_state(exp_round=33, round_no=26, ps=55, gold=692)
        st["teammate_char_ids"] = [1030, 1007, 1013, 1046]
        st["store_items"] = [{"id": 1131, "price": 0, "num": 1}]
        cmds = [
            _make_cmd(3, {103: 22, 101: 10}, ps=-25, fail_rate=0, mate_ids=[1046], mate_count=1, is_manager=True),
            _make_cmd(6, {106: 17, 104: 7}, ps=4, fail_rate=0),
        ]
        sc = ev_engine.score_training_turn(st, cmds, self.strategy)
        tip_free = ev_engine.format_weekday_shop_tip(st, scored_cmds=sc, strategy=self.strategy)
        self.assertNotIn("0金免费道具", tip_free)
        self.assertNotIn("勿买", tip_free)

        # 低体高失败率时，主求解器 eval_weekday_zero_fail_advice 精准放行 0 金神之庇佑
        st_risk = lc.clone_state_snapshot(st)
        st_risk["ps"] = 18
        cmds_risk = [
            _make_cmd(3, {103: 55, 101: 25}, ps=-25, fail_rate=55, mate_ids=[1046, 1007], mate_count=2, is_manager=True),
            _make_cmd(6, {106: 17, 104: 7}, ps=4, fail_rate=0),
        ]
        sc_risk = ev_engine.score_training_turn(st_risk, cmds_risk, self.strategy)
        items_risk = lc.extract_weekday_shop_items(st_risk, scored_cmds=sc_risk, strategy=self.strategy)
        self.assertTrue(
            any(int(x.get("id", 0)) == 1131 and int(x.get("price", -1)) == 0 for x in items_risk),
            f"低体高危训练下主求解器应放行0金神之庇佑: {items_risk}",
        )

        # 付费 70 金（无论低体还是高体）均不再输出反向『勿买』提示
        st_sat_risk = lc.clone_state_snapshot(st)
        st_sat_risk["store_items"] = [{"id": 1131, "price": 70, "num": 1}]
        sc_sat = ev_engine.score_training_turn(st_sat_risk, cmds, self.strategy)
        tip_sat = ev_engine.format_weekday_shop_tip(st_sat_risk, scored_cmds=sc_sat, strategy=self.strategy)
        self.assertNotIn("勿买", tip_sat)

        st_safe = lc.clone_state_snapshot(st_sat_risk)
        st_safe["ps"] = 100
        sc_safe = ev_engine.score_training_turn(st_safe, cmds, self.strategy)
        tip_safe = ev_engine.format_weekday_shop_tip(st_safe, scored_cmds=sc_safe, strategy=self.strategy)
        self.assertNotIn("勿买", tip_safe)

    def test_free_store_item_filters_bitter_drink_full_ps_and_useless_zero_gold_items(self) -> None:
        """实机截图回归：龙宫寺买单 0 金商店下，满体/高体绝不推荐 0 金苦味饮料(1201/1202)或满体纯回体药，
        同时保留低体救急通道、买单末日 0 金酸奶正属性领取、以及比赛日/决赛清仓过滤。"""
        import hud_badges

        # 1) 精确复现搭档截图：W5 周六 R34、130/130 满体、660 金、龙宫寺买单(377 剩 1 天)、货架仅剩 0 金苦味饮料(1201)
        st_sat = _make_wk_state(
            exp_round=34,
            weekend_day=1,
            ps=130,
            gold=660,
            store_items=[{"id": 1201, "num": 1, "price": 0}],
            gashapon_list=[{"idx": 1, "cfg_id": 11, "price": 0, "mates": 0}],
        )
        st_sat["active_states"] = {377}
        st_sat["state_rounds"] = {377: 1}
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 1201, "num": 1, "price": 0}, st_sat))
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 1202, "num": 1, "price": 0}, st_sat))
        wk_sat = lc.evaluate_weekend_and_shop(st_sat, self.strategy)
        self.assertEqual(wk_sat["recommended_shop_buys"], [])
        self.assertEqual(wk_sat["hud_free_tip"], "")

        _, store_trough = hud_badges.build_badges_for_mode(
            "store",
            st_sat,
            last_wk_adv=wk_sat,
            hud_config={"recommendations": {"shop": True}},
        )
        self.assertNotIn("苦味饮料", store_trough)
        self.assertEqual(store_trough, "商店｜暂无必买")

        # 2) 同局平日满体：三端商店提示（tip / hud / badge）均不得把 0 金苦味饮料或满体 0 金精力饮料误报为 0 金免费领
        st_wd_full = _make_state(exp_round=31, round_no=21, ps=130, gold=660)
        st_wd_full["active_states"] = {377}
        st_wd_full["state_rounds"] = {377: 4}
        st_wd_full["store_items"] = [
            {"id": 1201, "num": 1, "price": 0},
            {"id": 1001, "num": 1, "price": 0},
        ]
        cmds_wd = [_make_cmd(1, {101: 45}, ps=-20, fail_rate=0)]
        sc_wd = ev_engine.score_training_turn(st_wd_full, cmds_wd, self.strategy)
        self.assertNotIn("0金免费", ev_engine.format_weekday_shop_tip(st_wd_full, scored_cmds=sc_wd, strategy=self.strategy))
        self.assertEqual(ev_engine.extract_weekday_shop_badge(st_wd_full, scored_cmds=sc_wd, strategy=self.strategy), "")

        # 3) 真正低体救急（周日 R35 ps=35/130 甚至 0 金、货架仅剩 0 金苦味饮料）：正常走 stamina_items 救急放行；
        #    但高体(ps=120/130) 即使 0 金也因 ΔV_ps - 10 < 0 严禁买入
        st_sun_low = _make_wk_state(
            exp_round=35,
            weekend_day=2,
            ps=35,
            gold=0,
            store_items=[{"id": 1201, "num": 1, "price": 0}],
            gashapon_list=[],
        )
        wk_sun_low = lc.evaluate_weekend_and_shop(st_sun_low, self.strategy)
        self.assertTrue(
            any(int(x.get("id", 0)) == 1201 and x.get("cat") == "stamina" for x in wk_sun_low["recommended_shop_buys"]),
            f"低体 35/130 仅剩 0 金苦味饮料时应走补体药链路救急: {wk_sun_low['recommended_shop_buys']}",
        )
        st_sun_hi = lc.clone_state_snapshot(st_sun_low)
        st_sun_hi["ps"] = 120
        wk_sun_hi = lc.evaluate_weekend_and_shop(st_sun_hi, self.strategy)
        self.assertFalse(
            any(int(x.get("id", 0)) == 1201 for x in wk_sun_hi["recommended_shop_buys"]),
            f"高体 120/130 不得因 0 金误买扣属性苦味饮料: {wk_sun_hi['recommended_shop_buys']}",
        )

        # 4) 0 金酸奶(正属性, orig_price > 0 方案 B 归位主求解器)：多日买单满体暂缓留体，买单末日满体由周末主求解器正常推荐领免费属性
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 1141, "num": 1, "price": 0}, st_wd_full))
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 1141, "num": 1, "price": 0}, st_sat))
        st_sat_yogurt = lc.clone_state_snapshot(st_sat)
        st_sat_yogurt["store_items"] = [{"id": 1141, "num": 1, "price": 0}]
        wk_sat_y = lc.evaluate_weekend_and_shop(st_sat_yogurt, self.strategy)
        self.assertTrue(
            any(int(x.get("id", 0)) == 1141 for x in wk_sat_y["recommended_shop_buys"]),
            f"买单末日满体周末主求解器应放行0金正属性酸奶: {wk_sat_y['recommended_shop_buys']}",
        )

        # 5) 0 金空转/已激活/无暴击副作用 Buff：均不误推
        st_sat_buff = lc.clone_state_snapshot(st_sat)
        st_sat_buff["teammate_char_ids"] = [1001, 1007, 1030, 1046]  # 无百目鬼，周六 2 天/3 天 Buff 覆盖 0 训
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 1131, "num": 1, "price": 0}, st_sat_buff))
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 20010, "num": 1, "price": 0}, st_sat_buff))
        st_wd_nocrit = lc.clone_state_snapshot(st_wd_full)
        st_wd_nocrit["supactor_trammel"] = {11001: 40, 11002: 50}
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 20010, "num": 1, "price": 0}, st_wd_nocrit))
        st_wd_nocrit["active_states"] = {377, 420}
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 21010, "num": 1, "price": 0}, st_wd_nocrit))

        # 6) 决赛日 R49（match_ready 与 store 视图）：0 金苦味饮料/精力饮料/Buff/手册全部屏蔽，只保留赠礼与属性书
        st_final = {
            "main_char_id": 1002,
            "exp_round": 49,
            "round_type": 3,
            "ps": 130,
            "ps_max": 130,
            "gold": 0,
            "props": {101: 900, 102: 900, 103: 900, 104: 900, 105: 900, 106: 900},
            "prop_max": {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
            "store_items": [
                {"id": 1201, "num": 1, "price": 0},
                {"id": 1001, "num": 1, "price": 0},
                {"id": 21010, "num": 1, "price": 0},
                {"id": 1112, "num": 1, "price": 0},
            ],
        }
        specs_mr, trough_mr = hud_badges.build_badges_for_mode(
            "match_ready", st_final, hud_config={"recommendations": {"shop": True}}
        )
        self.assertFalse(any(s.get("left") == "商店" for s in specs_mr), f"决赛日不应推荐0金无用/扣属性道具: {specs_mr}")
        self.assertNotIn("0金免费领完", trough_mr)
        _, trough_final_store = hud_badges.build_badges_for_mode(
            "store", st_final, hud_config={"recommendations": {"shop": True}}
        )
        self.assertNotIn("苦味饮料", trough_final_store)
        self.assertNotIn("精力饮料", trough_final_store)

    def test_state_447_zero_light_work_and_10151_ryuguji_linkage(self) -> None:
        """2026-12-13 龙宫寺实机回归：
        1) state:447 (#10151 预支零花钱) 生效后轻打工 base_gold=0 严禁被 `or 60` 吞零回退成 60 金；
        2) W4 周六 490 金挂 447 时，识别重打工 ➔ 周日重打工冲过 580 心愿悬崖，绝不误推 0 元轻打工；
        3) 无 weekend_selections 走 fallback 且挂 447 时同样按 0/50 扣减，急招折半不误算；
        4) 龙宫寺心愿期 #10151 的 work_pen 按死线前跨周缺口动态加权且满足预算单调性，周六买 #10151 连算周日打工同步扣 60 金。
        """
        # 1) 精确复现搭档 W4 周六 R27 (490金, 51体, 挂 state:447, 650金心愿未达标)
        st_w4 = _make_wk_state(
            exp_round=27,
            round_no=20,
            ps=51,
            gold=490,
            weekend_day=1,
            gashapon_list=[
                {"idx": 1, "cfg_id": 2, "price": 80, "mates": 0},
                {"idx": 2, "cfg_id": 116, "price": 120, "mates": 0},
                {"idx": 3, "cfg_id": 10144, "price": 100, "mates": 0},
            ],
        )
        st_w4["active_states"] = {447, 465}
        st_w4["active_gold_task"] = {"id": 116, "status": 1, "target": 650, "deadline_round": 31}
        st_w4["weekend_selections"] = {
            19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 20, "total_gold": 20, "work_level": 1},
            20: {"sel_id": 20, "status": 1, "ps_cost": -25, "base_gold": 50, "tips_gold": 30, "total_gold": 80, "work_level": 1},
            17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            6: {"sel_id": 6, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        }
        st_w4["weekend_teammates"] = {14: 1, 20: 1, 13: 1}
        wk_w4 = lc.evaluate_weekend_and_shop(st_w4, self.strategy)
        self.assertEqual(wk_w4["best_act"], (8, 20), f"490金挂447应选重打工冲580心愿线，绝不可误推0元轻打工: {wk_w4['headline']}")
        self.assertIn("重打工", wk_w4["headline"])
        self.assertNotIn("轻打工(+60金)", wk_w4["headline"])
        wl_info = wk_w4["act_ev_map"].get((8, 19)) or {}
        self.assertIn("轻打工(+0金)", str(wl_info.get("compact", "")))
        self.assertGreater(
            wk_w4["act_ev_map"][(8, 20)]["total_ev"],
            wl_info["total_ev"] + 80.0,
            f"重打工应大幅领先0元轻打工: heavy={wk_w4['act_ev_map'][(8, 20)]}, light={wl_info}",
        )

        # 2) 无 weekend_selections 走 fallback 且挂 state:447 时，轻打工同样为 +0 金、重打工为 +50 金
        # （第4周周日下周4训无回体 safe_ps_floor=90 -> wh_ps_floor=98，需初始体力 >=123 触发重打工入池）
        st_fb = _make_wk_state(exp_round=28, round_no=21, ps=125, gold=640, weekend_day=2)
        st_fb["active_states"] = {447}
        st_fb["weekend_selections"] = {}
        wk_fb = lc.evaluate_weekend_and_shop(st_fb, self.strategy)
        self.assertIn("轻打工(+0金)", str(wk_fb["act_ev_map"][(8, 19)]["compact"]))
        self.assertIn("重打工(-25体+50金)", str(wk_fb["act_ev_map"][(8, 20)]["compact"]))

        # 3) 龙宫寺心愿期 #10151 动态 work_pen：未达标且后续有跨周打工窗时惩罚更大，且随金币严格单调
        st_151_low = _make_wk_state(exp_round=21, round_no=14, ps=63, gold=240, weekend_day=2)
        st_151_low["active_gold_task"] = {"id": 116, "status": 1, "target": 650, "deadline_round": 31}
        st_151_high = lc.clone_state_snapshot(st_151_low)
        st_151_high["gold"] = 400
        ev_low, _, _ = ev_engine.calc_gashapon_dynamic_ev(10151, 100, 0, st_151_low, strategy=self.strategy)
        ev_high, _, _ = ev_engine.calc_gashapon_dynamic_ev(10151, 100, 0, st_151_high, strategy=self.strategy)
        self.assertLess(ev_low, ev_high - 50.0, f"心愿期买完仍缺钱时 #10151 应承受更高打工折损: low={ev_low}, high={ev_high}")
        prev_ev = -1e9
        for g_scan in (100, 180, 240, 320, 400, 500):
            st_sc = lc.clone_state_snapshot(st_151_low)
            st_sc["gold"] = g_scan
            cur_ev, _, _ = ev_engine.calc_gashapon_dynamic_ev(10151, 100, 0, st_sc, strategy=self.strategy)
            self.assertGreaterEqual(cur_ev, prev_ev - 1e-6, f"g={g_scan} 破坏 #10151 单调性: {cur_ev} < {prev_ev}")
            prev_ev = cur_ev

        # 4) 周六买 #10151 ➔ 周日打工连算：周日轻打工文案与收益同步按 447 扣减 60 金（不再显示 +60金）
        st_sat_151 = _make_wk_state(
            exp_round=20,
            round_no=13,
            ps=95,
            gold=240,
            weekend_day=1,
            gashapon_list=[{"idx": 1, "cfg_id": 10151, "price": 100, "mates": 0}],
        )
        st_sat_151["active_gold_task"] = {"id": 116, "status": 1, "target": 650, "deadline_round": 31}
        wk_sat_151 = lc.evaluate_weekend_and_shop(st_sat_151, self.strategy)
        gasha_route_str = str((wk_sat_151["act_ev_map"].get((6, 17)) or {}).get("compact", ""))
        self.assertNotIn("②周日 💼轻打工(+60金)", gasha_route_str, f"周六买#10151后周日轻打工必须同步扣60金: {gasha_route_str}")

    def test_weekday_potion_guard_rest_target_and_120_gold_reserve(self) -> None:
        """
        2026-12-17 实机回归（ER=26 百目鬼+望月, ps=7, gold=137, 未出 #82 彩蛋笔记）：
        1) 本回合首选已是 💤休息、买 +20 体药仍远低于望月 55 体线且会花穿 120 金底仓 -> 三端严禁误推精力饮料；
        2) 即使手头 300 金，ps=7 首选休息且货架仅 +20 体药（喝完 27<55 救不了训） -> 仍不乱推；
        3) ps=52 破望月 55 体线但余钱不足（gold=137, reserve=120）-> 严守 120 金底仓；gold=150 或已买 #82 立即恢复提示；
        4) ps=30 + 仅 +20 体药（喝完 50<55）-> 绝不误报「保望月55体」（高危训练下诚实走低体买药分支）；
        5) 仅当稳定药能把体力拉回安全线并解封 >=60 EV 超级大训时才允许破底仓，且三端（含微窗）同步带留金警示、微窗不被 `·` 拆碎。
        """
        import hud_badges as hb

        st_r26 = _make_state(exp_round=26, round_no=19, ps=7, gold=137)
        st_r26["main_char_id"] = 1013  # 百目鬼
        st_r26["teammate_char_ids"] = [1046, 1012, 1007, 1030]
        st_r26["char_talents"] = {1012: {101201: 7}}  # 望月 55 体线
        st_r26["note_egg_bought"] = False
        st_r26["note_egg_seen"] = False
        st_r26["store_items"] = [{"id": 1001, "num": 2, "price": 30}]
        cmds_r26 = [
            _make_cmd(1, {101: 29}, mate_ids=[1007, 1046], mate_count=2, fail_rate=100, ps=-29),
            _make_cmd(3, {103: 42}, mate_ids=[1030], mate_count=1, fail_rate=78, ps=-23),
            _make_cmd(6, {106: 34}, mate_count=0, fail_rate=39, ps=5),
        ]
        sc_r26 = lc.score_training_turn(st_r26, cmds_r26, self.strategy)
        self.assertEqual(sc_r26[0]["idx"], 0, f"7体全高危回合首选应为休息: {sc_r26[:2]}")

        # 1) ER=26 现场：137 金严守 120 金 #82 底仓，三端静默不推精力饮料
        self.assertEqual(lc.format_weekday_shop_tip(st_r26, scored_cmds=sc_r26, strategy=self.strategy), "")
        self.assertEqual(lc.format_weekday_hud_tips(st_r26, scored_cmds=sc_r26, include_shop=True, strategy=self.strategy), [])
        self.assertEqual(lc.extract_weekday_shop_badge(st_r26, scored_cmds=sc_r26, strategy=self.strategy), "")

        # 2) 即使金币充裕 (300金)，7体首选休息且单瓶 +20 喝完仅 27<55 救不了训，仍不得误推
        st_r26_rich = lc.clone_state_snapshot(st_r26)
        st_r26_rich["gold"] = 300
        self.assertEqual(lc.format_weekday_shop_tip(st_r26_rich, scored_cmds=sc_r26, strategy=self.strategy), "")
        self.assertEqual(lc.extract_weekday_shop_badge(st_r26_rich, scored_cmds=sc_r26, strategy=self.strategy), "")

        # 3) ps=52 破望月 55 体线、正常 0% 失败大训：137 金严守 120 金底仓；150 金或已买 #82 立刻提示保望月55体
        st_52 = lc.clone_state_snapshot(st_r26)
        st_52["ps"] = 52
        cmd_ok = _make_cmd(1, {101: 48, 105: 18}, mate_ids=[1007, 1046], mate_count=2, fail_rate=0, ps=-24)
        sc_52 = lc.score_training_turn(st_52, [cmd_ok], self.strategy)
        self.assertNotEqual(sc_52[0]["idx"], 0)
        self.assertEqual(lc.extract_weekday_shop_badge(st_52, scored_cmds=sc_52, strategy=self.strategy), "")

        st_52_150 = lc.clone_state_snapshot(st_52)
        st_52_150["gold"] = 150
        self.assertIn("保55体", lc.extract_weekday_shop_badge(st_52_150, scored_cmds=sc_52, strategy=self.strategy))

        st_52_done = lc.clone_state_snapshot(st_52)
        st_52_done["note_egg_bought"] = True
        self.assertIn("保55体", lc.extract_weekday_shop_badge(st_52_done, scored_cmds=sc_52, strategy=self.strategy))

        # 4a) ps=30、货架仅剩 1 瓶 +20 体药（喝完仅 50 < 55）：绝不误报「保55体」，有高危训练时诚实报「买药」
        st_30 = lc.clone_state_snapshot(st_r26)
        st_30["ps"] = 30
        st_30["gold"] = 200
        st_30["store_items"] = [{"id": 1001, "num": 1, "price": 30}]
        sc_30_hi = [
            {"idx": 1, "name": "1号·投射", "score": 150.0, "raw_zero_fail_score": 210.0, "cmd": _make_cmd(1, {101: 50}, fail_rate=18, ps=-22)},
            {"idx": 0, "name": "💤休息", "score": 95.0, "cmd": {"fail_rate": 0, "ps": 75}},
        ]
        badge_30 = lc.extract_weekday_shop_badge(st_30, scored_cmds=sc_30_hi, strategy=self.strategy)
        self.assertNotIn("保55体", badge_30)
        self.assertIn("买药 精力饮料(30金)", badge_30)

        # 4b) 同为 ps=30 但货架有 2 瓶 +20 体药且余钱够 60 金（200-120=80>=60，喝2瓶达 70>=55）：正确提示连买 2 瓶保55体
        st_30_pair = lc.clone_state_snapshot(st_30)
        st_30_pair["store_items"] = [{"id": 1001, "num": 2, "price": 30}]
        badge_30_pair = lc.extract_weekday_shop_badge(st_30_pair, scored_cmds=sc_30_hi, strategy=self.strategy)
        self.assertIn("精力饮料×2(60金)", badge_30_pair)
        self.assertIn("保55体", badge_30_pair)

        # 5) ps=42、首选休息 (95 EV)、货架有稳定 +40 体药 (50金) 可救出 220 EV 超级大训（净赚 +125 >= 60）：
        #    - 余钱够 (200金) 正常推荐救场且不带破底仓警示
        #    - 137 金破底仓时破例警示，三端同步带留 120 金提示，且微窗胶囊保持单枚不拆碎
        st_rescue = lc.clone_state_snapshot(st_r26)
        st_rescue["ps"] = 42
        st_rescue["gold"] = 200
        st_rescue["store_items"] = [{"id": 1002, "num": 1, "price": 50}]
        sc_rescue = [
            {"idx": 0, "name": "💤休息", "score": 95.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投射", "score": 70.0, "raw_zero_fail_score": 220.0, "cmd": _make_cmd(1, {101: 60}, fail_rate=30, ps=-25)},
        ]
        badge_safe = lc.extract_weekday_shop_badge(st_rescue, scored_cmds=sc_rescue, strategy=self.strategy)
        self.assertIn("精力饮料+(50金)", badge_safe)
        self.assertNotIn("留120金", badge_safe)

        st_rescue_tight = lc.clone_state_snapshot(st_rescue)
        st_rescue_tight["gold"] = 137
        tip_tight = lc.format_weekday_shop_tip(st_rescue_tight, scored_cmds=sc_rescue, strategy=self.strategy)
        hud_tight = " ".join(lc.format_weekday_hud_tips(st_rescue_tight, scored_cmds=sc_rescue, include_shop=True, strategy=self.strategy))
        badge_tight = lc.extract_weekday_shop_badge(st_rescue_tight, scored_cmds=sc_rescue, strategy=self.strategy)
        self.assertIn("注意攒120金笔记", tip_tight)
        self.assertIn("留120金", hud_tight)
        self.assertIn("50金/留120金", badge_tight)
        specs_tight, _ = hb.build_badges_for_mode("ycjm02", st_rescue_tight, last_turn_scored=sc_rescue)
        shop_specs = [sp for sp in specs_tight if sp.get("style") == "shop"]
        self.assertEqual(len(shop_specs), 1, f"微窗破底仓提示不得因分隔符被拆成多枚胶囊: {shop_specs}")
        self.assertEqual(shop_specs[0]["left"], "买药")
        self.assertIn("留120金", shop_specs[0]["right"])

    def test_issue30_match_day_blocks_duration_buffs_keeps_tuesday_buy(self) -> None:
        """2026-12-18 Issue #30 回归：
        1) 周一比赛日 (R15, round_type=3) 严禁催买同心护符 (21010) 或任何按自然回合倒计时的持续 Buff，
           无论是否携带百目鬼 (1013)、无论 match_ready 还是进 store（含残留 last_turn_scored）均不误推；
        2) 0 金同心护符在比赛日（非 0 金买单末日）同样延后至次日训练前免费领，买单最后 1 天才允许当日抢领；
        3) 同日若货架存在永久投资好货（如设施书），仍正常提示购买；
        4) 次日周二训练日 (R16) 正常推荐必买同心护符（带百目鬼覆盖 5 训）；无比赛周一 (R01/R22) 照常放行。
        """
        import hud_badges as hb

        st_r15 = _make_state(exp_round=15, round_no=13, ps=130, gold=360)
        st_r15["round_type"] = 3
        st_r15["main_char_id"] = 1007
        st_r15["teammate_char_ids"] = [1046, 1012, 1020, 1013, 1007]
        st_r15["supactor_trammel"] = {11004: 88, 13002: 75, 32003: 75, 14001: 75, 14006: 30}
        st_r15["active_states"] = {396}
        st_r15["store_items"] = [
            {"id": 21010, "num": 1, "price": 100},  # 同心护符
            {"id": 20010, "num": 1, "price": 60},   # 器材指导教程
            {"id": 1192, "num": 1, "price": 80},    # 特训牛奶+
            {"id": 1131, "num": 1, "price": 40},    # 神之庇佑
            {"id": 1001, "num": 2, "price": 30},    # 精力饮料
        ]
        stale_scored = [
            {
                "idx": 1,
                "name": "1号·投射",
                "score": 160.0,
                "raw_zero_fail_score": 210.0,
                "cmd": _make_cmd(1, {101: 55, 105: 20}, mate_ids=[1046, 1012], mate_count=2, rainbow_count=1, fail_rate=18, ps=-24),
            }
        ]

        # 1) R15 周一比赛日：三端商店提示 + match_ready + store 均不得推同心护符或任何持续 Buff
        self.assertTrue(ev_engine.is_match_day_round(st_r15))
        self.assertEqual(lc.extract_weekday_shop_badge(st_r15, scored_cmds=stale_scored, strategy=self.strategy), "")
        self.assertNotIn("同心护符", lc.format_weekday_shop_tip(st_r15, scored_cmds=stale_scored, strategy=self.strategy))
        hud_r15 = " ".join(lc.format_weekday_hud_tips(st_r15, scored_cmds=stale_scored, include_shop=True, strategy=self.strategy))
        self.assertNotIn("同心护符", hud_r15)
        self.assertNotIn("器材指导", hud_r15)
        self.assertNotIn("特训牛奶", hud_r15)

        specs_mr, trough_mr = hb.build_badges_for_mode(
            "match_ready",
            st_r15,
            hud_config={"recommendations": {"shop": True}},
            strategy=self.strategy,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lc.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=lc.format_weekday_shop_tip,
        )
        self.assertFalse(any(sp.get("left") == "商店" for sp in specs_mr), f"比赛日不得推荐多日Buff: {specs_mr}")
        self.assertTrue(any(sp.get("right") == "直接开赛" for sp in specs_mr), f"无必买永久货应直接开赛: {specs_mr}")
        self.assertNotIn("同心护符", trough_mr)

        _, trough_st = hb.build_badges_for_mode(
            "store",
            st_r15,
            last_turn_scored=stale_scored,
            hud_config={"recommendations": {"shop": True}},
            strategy=self.strategy,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lc.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=lc.format_weekday_shop_tip,
        )
        self.assertNotIn("同心护符", trough_st)
        self.assertEqual(trough_st, "商店｜暂无必买")

        # 2) 0 金同心护符（orig_price > 0，方案 B 归位主求解器）在比赛日（非买单末日）暂缓至周二，买单最后 1 天由主求解器放行抢领
        st_r15_free = lc.clone_state_snapshot(st_r15)
        st_r15_free["store_items"] = [{"id": 21010, "num": 1, "price": 0}]
        st_r15_free["active_states"] = {377}
        st_r15_free["state_rounds"] = {377: 2}
        self.assertFalse(ev_engine.is_recommended_free_store_item({"id": 21010, "num": 1, "price": 0}, st_r15_free))
        items_r15_d2 = lc.extract_weekday_shop_items(st_r15_free, scored_cmds=stale_scored, strategy=self.strategy)
        self.assertFalse(any(int(x.get("id", 0)) == 21010 for x in items_r15_d2), f"买单剩2天比赛日应暂缓同心护符: {items_r15_d2}")
        st_r15_free["state_rounds"] = {377: 1}
        items_r15_d1 = lc.extract_weekday_shop_items(st_r15_free, scored_cmds=stale_scored, strategy=self.strategy)
        self.assertTrue(
            any(int(x.get("id", 0)) == 21010 and x.get("kind") == "buff" and int(x.get("price", -1)) == 0 for x in items_r15_d1),
            f"买单最后1天比赛日主求解器应放行0金同心护符: {items_r15_d1}",
        )

        # 3) 次日 R16 周二训练日：正常推同心护符，带百目鬼覆 5 训
        st_r16 = lc.clone_state_snapshot(st_r15)
        st_r16["exp_round"] = 16
        st_r16["round_type"] = 1
        st_r16["gold"] = 430
        self.assertFalse(ev_engine.is_match_day_round(st_r16))
        badge_r16 = lc.extract_weekday_shop_badge(st_r16, scored_cmds=stale_scored, strategy=self.strategy)
        tip_r16 = lc.format_weekday_shop_tip(st_r16, scored_cmds=stale_scored, strategy=self.strategy)
        self.assertIn("同心护符", badge_r16)
        self.assertIn("覆5训", tip_r16)

        # 4) 无比赛周一 R01 与海滩周一 R22：不视为比赛日，同心护符照常可推
        for er_ok in (1, 22):
            st_ok = lc.clone_state_snapshot(st_r16)
            st_ok["exp_round"] = er_ok
            st_ok["round_type"] = 1
            self.assertFalse(ev_engine.is_match_day_round(st_ok))
            self.assertIn("同心护符", lc.extract_weekday_shop_badge(st_ok, scored_cmds=stale_scored, strategy=self.strategy))

    def test_r08_r09_no_camp_double_counting_and_story_note_reserve_valuation(self) -> None:
        """2026-12-20 百目鬼实盘回归：R08/R09 严禁提前扣除 R10 集训 30 金导致与+30体双重记账，且剧情选金缺口低于 120 金底仓时按保底仓计价。"""
        # 1) 复现百目鬼 W2 实盘：ER=8 赛前 122 金 / ER=9 周二 192 金，买 100 金 1111 器材手册+ 将剩 92 金跌破 120 金 #82 底仓，必须拦截
        tr_dmk = {11004: 39, 11002: 66, 32003: 51, 35002: 66, 16002: 48}
        st_r08 = _make_state(exp_round=8, round_no=6, ps=56, gold=122)
        st_r08["main_char_id"] = 1013
        st_r08["teammate_char_ids"] = [1030, 1046, 1012, 1007]
        st_r08["round_type"] = 1
        st_r08["edu_state_id"] = 16
        st_r08["supactor_trammel"] = dict(tr_dmk)
        st_r08["store_items"] = [{"id": 1111, "num": 1, "price": 100}]
        self.assertEqual(lc.get_weekday_gold_reserve(st_r08, strategy=self.strategy), (50, "攒120金笔记"))
        self.assertFalse(lc.eval_shop_bond_buy_advice(1111, 100, st_r08, strategy=self.strategy)["recommend"])

        st_r09 = lc.clone_state_snapshot(st_r08)
        st_r09["exp_round"] = 9
        st_r09["edu_state_id"] = 1
        st_r09["gold"] = 192
        self.assertEqual(lc.get_weekday_gold_reserve(st_r09, strategy=self.strategy), (120, "攒120金笔记"))
        self.assertFalse(lc.eval_shop_bond_buy_advice(1111, 100, st_r09, strategy=self.strategy)["recommend"])
        self.assertNotIn("器材手册", lc.format_weekday_shop_tip(st_r09, strategy=self.strategy))
        self.assertEqual(lc.extract_weekday_shop_badge(st_r09, strategy=self.strategy), "")

        # 余额 >= 220 金（买完仍 >= 120 金底仓）时正常放行
        st_r09_rich = lc.clone_state_snapshot(st_r09)
        st_r09_rich["gold"] = 220
        self.assertTrue(lc.eval_shop_bond_buy_advice(1111, 100, st_r09_rich, strategy=self.strategy)["recommend"])

        # 2) R10 集训剧情事件：已跌破底仓 (gold=92, ps=33) 时优先选3(+30金保120金底仓)；金币健康 (gold=192, ps=33) 时 0 漂移选2(+30体)
        st_r10_low = lc.clone_state_snapshot(st_r09)
        st_r10_low["exp_round"] = 10
        st_r10_low["ps"] = 33
        st_r10_low["gold"] = 92
        res_low = lc.evaluate_story_event("81013", "百目鬼剑集训事件", st_r10_low, self.strategy, {})
        opts_low = {o["b_idx"]: o for o in res_low["scored_options"]}
        self.assertEqual(res_low["scored_options"][0]["b_idx"], "3", f"92金缺口救#82底仓应首选+30金: {res_low['scored_options']}")
        self.assertIn("保120金笔记底仓", opts_low["3"]["effects"])

        st_r10_ok = lc.clone_state_snapshot(st_r10_low)
        st_r10_ok["gold"] = 192
        res_ok = lc.evaluate_story_event("81013", "百目鬼剑集训事件", st_r10_ok, self.strategy, {})
        opts_ok = {o["b_idx"]: o for o in res_ok["scored_options"]}
        self.assertEqual(res_ok["scored_options"][0]["b_idx"], "2")
        self.assertAlmostEqual(opts_ok["3"]["ev"], 11.4, places=1)
        self.assertNotIn("底仓", opts_ok["3"]["effects"])

        # 3) #82 已消耗或进入 W5+ 无野上窗口时，即使 gold=92 也不再触发保底仓加权（0 漂移）
        st_r10_done = lc.clone_state_snapshot(st_r10_low)
        st_r10_done["note_egg_bought"] = True
        res_done = lc.evaluate_story_event("81013", "百目鬼剑集训事件", st_r10_done, self.strategy, {})
        opts_done = {o["b_idx"]: o for o in res_done["scored_options"]}
        self.assertEqual(res_done["scored_options"][0]["b_idx"], "2")
        self.assertAlmostEqual(opts_done["3"]["ev"], 11.4, places=1)

        st_r36_low = _make_state(exp_round=36, round_no=22, ps=65, gold=90)
        st_r36_low["props"] = {k: 1350 for k in range(101, 107)}
        res_r36 = lc.evaluate_story_event("81035", "许愿", st_r36_low, self.strategy, {})
        opts_r36 = {o["b_idx"]: o for o in res_r36["scored_options"]}
        self.assertEqual(res_r36["scored_options"][0]["b_idx"], "2")
        self.assertAlmostEqual(opts_r36["3"]["ev"], 19.0, places=1)

        # 4) 哨子 70 熟事件 (ER=11, gold=80, ps=60)：选3(+40金->120金救底仓) 压过 选1(+40体)
        st_w70 = _make_state(exp_round=11, round_no=8, ps=60, gold=80)
        st_w70["fired_70"] = True
        res_w70 = lc.evaluate_story_event("70", "器材加成-70熟练度", st_w70, self.strategy, {})
        self.assertEqual(res_w70["scored_options"][0]["b_idx"], "3")

    def test_w4_w5_sat_printer_keep_gold_alignment_and_gold_tier_filter(self) -> None:
        """实盘 2026-12-20 W4周日(百目鬼+state:323周六+80金)回归：消除印钞机 W4~W5 vs W6 跨周留金倒挂，
        仅放行金色 ++ / 短板高EV道具，拒买 0.333 常规蓝书（真溢出 >340 金才清仓），且全 4 流派严格凹。"""
        # 1) 还原 2026-12-20 W4 周日实机快照：gold=112, ps=101, 弹跳=1462(>=1200), 5折扭蛋50金 + 蓝书弹跳秘籍60金
        base_st = _make_wk_state(
            exp_round=28,
            round_no=20,
            ps=101,
            gold=112,
            weekend_day=2,
            store_items=[{"id": 1061, "num": 2, "price": 60}],
        )
        base_st["main_char_id"] = 1013
        base_st["teammate_char_ids"] = [1030, 1046, 1012, 1007, 1013]
        base_st["props"] = {101: 1677, 102: 1462, 103: 892, 104: 985, 105: 1099, 106: 942}
        base_st["prop_max"] = {101: 2135, 102: 2582, 103: 1735, 104: 1765, 105: 1770, 106: 2066}
        base_st["active_states"] = {323}
        base_st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 106, "price": 50, "mates": 1},
            {"idx": 2, "cfg_id": 17, "price": 50, "mates": 0},
        ]
        base_st["minigame_list"] = [{"idx": 1, "game_id": 1, "price": 60, "mates": 0}]

        def _bought_ids(gold_total: int, item: dict) -> list[int]:
            st = lc.clone_state_snapshot(base_st)
            st["gold"] = gold_total
            st["store_items"] = [dict(item)]
            wk = lc.evaluate_weekend_and_shop(st, self.strategy)
            return [int(x["id"]) for x in wk["recommended_shop_buys"] if x.get("cat") == "stat"]

        # 蓝书 (0.333 EV/金)：112金(剩62)与250金(剩200)均不买；仅真爆仓 450金(剩400>340)才清仓
        self.assertEqual(_bought_ids(112, {"id": 1061, "num": 2, "price": 60}), [])
        self.assertEqual(_bought_ids(250, {"id": 1061, "num": 2, "price": 60}), [])
        self.assertEqual(_bought_ids(450, {"id": 1061, "num": 2, "price": 60}), [1061])

        # 紫书+ (0.400 EV/金)：紧/中预算(剩120/180)不抢，宽裕(剩280)才顺手买
        self.assertEqual(_bought_ids(170, {"id": 1062, "num": 1, "price": 100}), [])
        self.assertEqual(_bought_ids(230, {"id": 1062, "num": 1, "price": 100}), [])
        self.assertEqual(_bought_ids(330, {"id": 1062, "num": 1, "price": 100}), [1062])

        # 金书++ (0.462~0.50+ EV/金)：秘籍++、随机属性饮++、全能饮料++ 精准放行
        self.assertEqual(_bought_ids(190, {"id": 1063, "num": 1, "price": 130}), [1063])
        self.assertEqual(_bought_ids(250, {"id": 1063, "num": 1, "price": 130}), [1063])
        self.assertEqual(_bought_ids(112, {"id": 1043, "num": 1, "price": 60}), [1043])
        self.assertEqual(_bought_ids(250, {"id": 1023, "num": 1, "price": 150}), [1023])

        # 2) 全 4 流派 × {323(+80), 492(+110)}：W4/W5 低中金段 [0..180] 不低于 W6（零跨周倒挂）且 [0..600] 严格单调凹
        for sname in ("training_flow", "store_flow", "gacha_flow", "minigame_flow"):
            strat = lc.load_strategy(sname)
            for st_id in (323, 492):
                for note_done in (False, True):
                    st_w4 = _make_wk_state(exp_round=28, round_no=20, ps=100, gold=200, weekend_day=2)
                    st_w4["active_states"] = {st_id}
                    st_w4["note_egg_bought"] = note_done
                    st_w5 = lc.clone_state_snapshot(st_w4)
                    st_w5["exp_round"] = 35
                    st_w6 = lc.clone_state_snapshot(st_w4)
                    st_w6["exp_round"] = 42
                    for g in range(0, 181, 10):
                        v4 = ev_engine.calc_keep_gold_ev(g, st_w4, strategy=strat)
                        v5 = ev_engine.calc_keep_gold_ev(g, st_w5, strategy=strat)
                        v6 = ev_engine.calc_keep_gold_ev(g, st_w6, strategy=strat)
                        self.assertGreaterEqual(v4, v6 - 1e-9, f"{sname} state={st_id} note={note_done} g={g}: W4={v4}<W6={v6}")
                        self.assertGreaterEqual(v5, v6 - 1e-9, f"{sname} state={st_id} note={note_done} g={g}: W5={v5}<W6={v6}")
                    vals = [ev_engine.calc_keep_gold_ev(g, st_w4, strategy=strat) for g in range(0, 601)]
                    for i in range(1, len(vals)):
                        self.assertGreaterEqual(vals[i], vals[i - 1] - 1e-9)
                    for i in range(1, len(vals) - 1):
                        d2 = round(vals[i + 1] - 2 * vals[i] + vals[i - 1], 6)
                        self.assertLessEqual(d2, 1e-9, f"{sname} state={st_id} note={note_done} g={i} d2={d2}")

    def test_weekend_hud_shop_tip_respects_dp_budget_and_note_egg(self) -> None:
        """实盘 2026-12-24 W1周日(144金+120金笔记继承+100金器材手册+)回归：
        周末 hud_shop_tip 必须严格与 DP 产出的 recommended_shop_buys 同源，
        不得无视当回合 120 金扭蛋开销或周六留金决策，把被 DP 淘汰的商店商品捞回右侧胶囊与进店顶栏。"""
        import hud_badges

        # 1) 雪原 W1 周日 144 金：笔记继承(120金) 与 器材手册+(100金) 预算互斥，必须留钱抽笔记继承且右侧不得推手册
        st_blz = _make_wk_state(
            exp_round=7,
            round_no=7,
            ps=56,
            gold=144,
            weekend_day=2,
            store_items=[{"id": 31043, "num": 1, "price": 100}],
        )
        st_blz["chapter_cfg_id"] = 6
        st_blz["main_char_id"] = 1013
        st_blz["supactor_trammel"] = {11010: 26, 11002: 66, 32003: 38, 35002: 40, 16002: 74}
        st_blz["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30052, "price": 120, "mates": 1},
            {"idx": 2, "cfg_id": 30002, "price": 80, "mates": 0},
        ]
        wk_tight = lc.evaluate_weekend_and_shop(st_blz, self.strategy)
        self.assertEqual(wk_tight["best_act"], (6, 17))
        self.assertEqual(wk_tight["recommended_shop_buys"], [])
        self.assertEqual(wk_tight["hud_shop_tip"], "")
        side_specs_tight = hud_badges._build_weekend_stacked_side_specs(
            wk_tight,
            rx=0.862,
            ry=0.215,
            show_shop=True,
            include_note_egg=False,
            catalog=lc.STORE_ITEM_CATALOG,
            state=st_blz,
        )
        shop_texts_tight = [sp["right"] for sp in side_specs_tight if sp["left"] == "商店"]
        self.assertEqual(shop_texts_tight, ["暂无必买"])

        # 2) 老剧本 W1 周日 144 金同构复现：#82 笔记继承(120金) + 1111 器材手册+(100金)
        st_std = _make_wk_state(
            exp_round=7,
            round_no=7,
            ps=56,
            gold=144,
            weekend_day=2,
            store_items=[{"id": 1111, "num": 1, "price": 100}],
        )
        st_std["supactor_trammel"] = {11010: 26, 11002: 66, 11004: 38, 16001: 40, 16002: 74}
        st_std["gashapon_list"] = [{"idx": 1, "cfg_id": 82, "price": 120, "mates": 1}]
        wk_std = lc.evaluate_weekend_and_shop(st_std, self.strategy)
        self.assertEqual(wk_std["best_act"], (6, 17))
        self.assertEqual(wk_std["recommended_shop_buys"], [])
        self.assertEqual(wk_std["hud_shop_tip"], "")

        # 3) 预算宽裕正例（260 金足够同时 100 金手册 + 120 金笔记继承）：DP 纳入推荐，右侧正常展示器材手册+
        st_rich = lc.clone_state_snapshot(st_blz)
        st_rich["gold"] = 260
        wk_rich = lc.evaluate_weekend_and_shop(st_rich, self.strategy)
        rich_ids = [int(it["id"]) for it in wk_rich["recommended_shop_buys"]]
        self.assertIn(31043, rich_ids)
        side_specs_rich = hud_badges._build_weekend_stacked_side_specs(
            wk_rich,
            rx=0.862,
            ry=0.215,
            show_shop=True,
            include_note_egg=False,
            catalog=lc.STORE_ITEM_CATALOG,
            state=st_rich,
        )
        self.assertTrue(
            any(sp["left"] == "商店" and "器材手册+" in sp["right"] for sp in side_specs_rich),
            f"260 金宽裕预算下侧边商店胶囊应正常推荐器材手册+: {side_specs_rich}",
        )

        # 4) 常规周六 1/2 留金看周日池（200 金 + 器材手册+）：DP 不提前在周六买手册，hud_shop_tip 亦不得抢跑提示
        st_sat = lc.clone_state_snapshot(st_std)
        st_sat["exp_round"] = 6
        st_sat["round"] = 6
        st_sat["weekend_day"] = 1
        st_sat["gold"] = 200
        st_sat["gashapon_list"] = [{"idx": 1, "cfg_id": 17, "price": 80, "mates": 0}]
        wk_sat = lc.evaluate_weekend_and_shop(st_sat, self.strategy)
        self.assertEqual(wk_sat["recommended_shop_buys"], [])
        self.assertEqual(wk_sat["hud_shop_tip"], "")

    def test_camp_r10_branch1_random_two_props_zero_ps_cost(self) -> None:
        """2026-12-25 16:56 实机日志 (81001 澪奈集训事件 b1) 回归：
        R10 集训事件选1严格 0 耗体、随机 2 项属性各 +10 (共 +20)，绝不得沿用旧脏样本 ps=-20 / est_stat_ev=32。"""
        import hud_badges

        st_r10 = _make_state(exp_round=10, round_no=7, ps=112, gold=200)
        st_r10["main_char_id"] = 1001
        st_r10["props"] = {101: 559, 102: 701, 103: 603, 104: 592, 105: 426, 106: 531}
        st_r10["prop_max"] = {101: 2094, 102: 2376, 103: 1963, 104: 2120, 105: 2085, 106: 1981}

        rem_tr = lc.get_remaining_trains(st_r10)
        exp_b1_ev = round(
            sum(
                lc.calc_stat_gain_ev(
                    k, 10, st_r10["props"], st_r10["prop_max"],
                    strategy=self.strategy, round_num=7, apply_1200_discount=True, rem_trains=rem_tr,
                )[0]
                for k in range(101, 107)
            ) / 6.0 * 2.0,
            1,
        )

        for ev_id, ev_name in (
            ("81001", "澪奈集训事件"),
            ("5200186", "希雅集训事件"),
            ("5200290", "岚山吟子圣诞事件"),
            ("9104720", "日向巡圣诞事件"),
        ):
            self.assertEqual(lc.classify_shared_story_event(ev_id, ev_name), "camp_r10")
            adv = lc.evaluate_story_event(ev_id, ev_name, st_r10, self.strategy, {})
            opts = {o["b_idx"]: o for o in adv["scored_options"]}
            self.assertEqual(set(opts.keys()), {"1", "2", "3"})
            self.assertAlmostEqual(opts["1"]["ev"], exp_b1_ev, places=1)
            self.assertNotIn("精力-20", opts["1"]["effects"])
            self.assertNotIn("比赛/属性", opts["1"]["effects"])
            self.assertIn("随机2项各+10(共+20)", opts["1"]["effects"])
            self.assertEqual(
                hud_badges._format_story_badge_effect(opts["1"]["effects"]),
                "随机2项各+10(共+20)",
            )
            self.assertIn("精力+30", opts["2"]["effects"])
            self.assertIn("金币+30", opts["3"]["effects"])
            self.assertAlmostEqual(opts["3"]["ev"], 11.4, places=1)
            # HUD 贴纸应完整贴出 3 条选项，且顶栏返回空串不挂过时横条
            specs, trough = hud_badges.build_badges_for_mode(
                "story_choice",
                st_r10,
                hud_config={"recommendations": {"story": True}, "show_secondary_badges": True},
                last_story_adv=adv,
                anchors=hud_badges.load_ui_anchor_coords(),
            )
            self.assertEqual(len(specs), 3)
            self.assertEqual(trough, "")

        # R30/R36 新年事件（如 9104722 日向巡新年事件）同样归类为 wish_r36 并完整出齐 3 条贴纸、无顶栏横条
        st_r30 = lc.clone_state_snapshot(st_r10)
        st_r30["main_char_id"] = 1047
        st_r30["exp_round"] = 30
        self.assertEqual(lc.classify_shared_story_event("9104722", "日向巡新年事件"), "wish_r36")
        adv_ny = lc.evaluate_story_event("9104722", "日向巡新年事件", st_r30, self.strategy, {})
        opts_ny = {o["b_idx"]: o for o in adv_ny["scored_options"]}
        self.assertEqual(set(opts_ny.keys()), {"1", "2", "3"})
        self.assertIn("精力+40", opts_ny["2"]["effects"])
        self.assertIn("金币+50", opts_ny["3"]["effects"])
        specs_ny, trough_ny = hud_badges.build_badges_for_mode(
            "story_choice",
            st_r30,
            hud_config={"recommendations": {"story": True}, "show_secondary_badges": True},
            last_story_adv=adv_ny,
            anchors=hud_badges.load_ui_anchor_coords(),
        )
        self.assertEqual(len(specs_ny), 3)
        self.assertEqual(trough_ny, "")

        # 未知新剧情事件（无已观测分支）：不挂贴纸、也不弹过期『属性/技能优先』顶栏横条
        adv_unknown = lc.evaluate_story_event("9999999", "未知测试剧情", st_r10, self.strategy, {})
        specs_unk, trough_unk = hud_badges.build_badges_for_mode(
            "story_choice",
            st_r10,
            hud_config={"recommendations": {"story": True}, "show_secondary_badges": True},
            last_story_adv=adv_unknown,
            anchors=hud_badges.load_ui_anchor_coords(),
        )
        self.assertEqual(specs_unk, [])
        self.assertEqual(trough_unk, "")
        # 角色专属心愿链（910xxxx 非固定日程名）仍严格归类为 char_wish，不被误伤
        self.assertEqual(lc.classify_shared_story_event("9104601", "古典乐爱好者"), "char_wish")
        self.assertEqual(lc.classify_shared_story_event("9104607", "河神的祝福"), "char_wish")

        # 低体场景选1亦绝不扣体（EV 与高体严格相等），不因 ps=40 被扣成负分
        st_low_ps = lc.clone_state_snapshot(st_r10)
        st_low_ps["ps"] = 40
        adv_low = lc.evaluate_story_event("81001", "澪奈集训事件", st_low_ps, self.strategy, {})
        opts_low = {o["b_idx"]: o for o in adv_low["scored_options"]}
        self.assertAlmostEqual(opts_low["1"]["ev"], exp_b1_ev, places=1)
        self.assertEqual(adv_low["scored_options"][0]["b_idx"], "2")

        # 过 1200 折半场景：随机 2 项各 +10 折半后精确均实 +10
        st_1200 = lc.clone_state_snapshot(st_r10)
        st_1200["props"] = {k: 1300 for k in range(101, 107)}
        adv_1200 = lc.evaluate_story_event("81001", "澪奈集训事件", st_1200, self.strategy, {})
        opts_1200 = {o["b_idx"]: o for o in adv_1200["scored_options"]}
        self.assertAlmostEqual(opts_1200["1"]["ev"], 20.0, places=1)
        self.assertIn("随机2项各+10(均实+10)", opts_1200["1"]["effects"])


class TestKnife1EvDeconflictFixes(unittest.TestCase):
    """2026-12-31 策略引擎防冲突刀 1 专项回归（早退不吞豁免 / 设施书扣已预订金 / 百目鬼周五对称 / 双阈值覆盖）。"""

    def test_gold_task_early_return_preserves_zero_gold_shirakami_2star(self):
        store_strat = lc.load_strategy("store_flow")
        st = _make_state(exp_round=9, round_no=7, ps=110, gold=500)
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1019
        st["teammate_char_ids"] = [1045, 1041, 1011, 1047]
        st["active_gold_task"] = {"status": 1, "deadline_round": 31}
        st["building_levels_by_mat"] = {21: 3, 22: 9, 23: 3}
        # 白神 2★ 折 0 金 (30057) 在冲 650 金任务期间一分不花应照常放行
        shelf_zero = [{"id": 30057, "num": 1, "price": 0, "orig_price": 30}]
        adv_zero = ev_engine.eval_weekday_store_stat_buy_advice(st, shelf_zero, strategy=store_strat)
        self.assertIsNotNone(adv_zero)
        self.assertTrue(any(int(x["id"]) == 30057 for x in adv_zero.get("candidates", [])))

        # 白神 2★ 付费 30 金版本在冲 650 金任务期间 (<680 金) 仍受现金线保护不推荐
        shelf_paid = [{"id": 30057, "num": 1, "price": 30, "orig_price": 30}]
        adv_paid = ev_engine.eval_weekday_store_stat_buy_advice(st, shelf_paid, strategy=store_strat)
        self.assertIsNone(adv_paid)

    def test_weekday_facility_first_book_respects_spent_planned(self):
        strat = lc.load_strategy("training_flow")
        st = _make_state(exp_round=10, round_no=8, ps=25, gold=140)
        st["note_egg_bought"] = True
        st["focus_levels"] = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1}
        # 货架同时有 80 金稳药 (1002) 与 100 金设施书 (1101)；总金 140，先买药占 80 金后仅剩 60 金，绝不得再推 100 金设施书透支
        shelf = [
            {"id": 1002, "num": 1, "price": 80, "orig_price": 80},
            {"id": 1101, "num": 1, "price": 100, "orig_price": 100},
        ]
        st["store_items"] = shelf
        scored = [
            {"idx": 0, "name": "💤休息", "score": 40.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投篮", "score": -10.0, "raw_zero_fail_score": 160.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 55, "ps": -22}},
        ]
        items = ev_engine.plan_weekday_paid_shop_items(st, shelf, scored_cmds=scored, strategy=strat)
        tot_spend = sum(int(x["price"]) * int(x["count"]) for x in items)
        self.assertLessEqual(tot_spend, st["gold"], f"平日买单总支出不得透支现金: {items}")

    def test_dual_ps_threshold_mochizuki_lv7_and_clarice_lv1(self):
        st = _make_state(exp_round=15, round_no=11, ps=57, gold=300)
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1012
        st["teammate_char_ids"] = [1009, 1046, 1011, 1047]
        st["char_talents"] = {
            1012: {101201: 7},  # 望月 Lv7 = 55体
            1009: {100901: 1},  # 克拉丽丝 Lv1 = 60体（高于望月）
        }
        pinfo = ev_engine.calc_lineup_ps_passive_turn_ev(st)
        self.assertEqual(pinfo["thresh"], 60)
        self.assertIn("克拉丽丝60体线", pinfo["label"])
        self.assertEqual([th for th, _ in pinfo["thresholds"]], [55, 60])

        # 单望月阵容保持 100% 原口径
        st_single = dict(st, teammate_char_ids=[1046, 1011, 1047, 1038])
        pinfo_s = ev_engine.calc_lineup_ps_passive_turn_ev(st_single)
        self.assertEqual(pinfo_s["thresh"], 55)
        self.assertEqual(pinfo_s["label"], "望月55体线")
        self.assertEqual(pinfo_s["char_name"], "望月")

    def test_doumeki_thursday_rest_counts_saturday_and_friday_never_double_counts(self):
        strat = lc.load_strategy("training_flow")
        # 1) 周四 (R11)：带百目鬼后续还有周五+周六 2 训，无百目鬼仅周五 1 训，休息望月救援分应显著更高
        st_thu = _make_state(exp_round=11, round_no=8, ps=48, gold=120)
        st_thu["chapter_cfg_id"] = 6
        st_thu["main_char_id"] = 1013  # 百目鬼剑（解锁周六加训）
        st_thu["teammate_char_ids"] = [1012, 1046, 1011, 1038]
        st_thu["char_talents"] = {1012: {101201: 1}}  # 望月 65 体线
        st_thu["store_items"] = []
        cmds = [_make_cmd(i, {101: 20}, ps=-22, fail_rate=10) for i in range(1, 7)]
        sc_dm_thu = ev_engine.score_training_turn(st_thu, cmds, strat)
        rest_dm_thu = next(x for x in sc_dm_thu if x["idx"] == 0)

        st_nodm_thu = dict(st_thu, main_char_id=1038, teammate_char_ids=[1012, 1046, 1011, 1019])
        sc_nodm_thu = ev_engine.score_training_turn(st_nodm_thu, cmds, strat)
        rest_nodm_thu = next(x for x in sc_nodm_thu if x["idx"] == 0)
        self.assertGreater(
            rest_dm_thu["score"],
            rest_nodm_thu["score"],
            f"周四带百目鬼还有周五+周六 2 训，望月救援分应高于无百目鬼: dm={rest_dm_thu}, nodm={rest_nodm_thu}",
        )

        # 2) 周五 (R12)：百目鬼周五由训练侧统一计 sat_risk_ev，休息侧绝不得双计望月救援
        st_fri = dict(st_thu, exp_round=12, round_no=9)
        sc_dm_fri = ev_engine.score_training_turn(st_fri, cmds, strat)
        rest_dm_fri = next(x for x in sc_dm_fri if x["idx"] == 0)
        self.assertNotIn("无药提前蓄力保望月", rest_dm_fri.get("reasons", ""))


class TestKnife2EvDeconflictUnification(unittest.TestCase):
    """2026-12-31 策略引擎防冲突刀 2 专项回归（属性货估值单源化 / 平日商店规划与文案单源化）。"""

    def test_shop_stat_ev_single_source_matches_weekend_and_handles_cap_tags(self):
        from ev.weekend_shop import build_weekend_shop_optimizer

        store_strat = lc.load_strategy("store_flow")
        st = _make_state(exp_round=20, round_no=14, ps=110, gold=400)
        st["chapter_cfg_id"] = 6
        st["main_char_id"] = 1019
        st["teammate_char_ids"] = [1011, 1023, 1041, 1045]  # 羽田 + 清水（触发 31008 升阶 +66.7%）
        st["store_ppa"] = {0: 5, 1: 5, 2: 35, 3: 20, 4: 20, 5: 20}
        st["props"] = {101: 1600, 102: 900, 103: 800, 104: 800, 105: 800, 106: 800}
        st["prop_max"] = {101: 1600, 102: 1600, 103: 1600, 104: 1600, 105: 1600, 106: 1600}
        st["store_items"] = [
            {"id": 31008, "num": 2, "price": 80, "orig_price": 80},  # 全能饮料+(+6/项 mid all_6)
            {"id": 31021, "num": 1, "price": 60, "orig_price": 60},  # 投射单维（101 已触顶 1600）
            {"id": 31007, "num": 1, "price": 40, "orig_price": 40},  # 全能饮料(+3/项)
        ]

        # 1) 满属性单维必须展示 ⚠️已满+0
        r_cap = ev_engine.calc_shop_stat_item_ev(31021, st, store_strat, cnt=1)
        self.assertEqual(r_cap["ev"], 0.0)
        self.assertIn("⚠️已满+0", r_cap["tag"])

        # 2) 周末商店优化器产出的 stat_shop_items 必须与 shop_core.calc_shop_stat_item_ev 比特一致（含 31008 0.67 升阶跳幅）
        sched_ctx = ev_engine.get_upcoming_schedule_context(st, strategy=store_strat)
        opt = build_weekend_shop_optimizer(
            st,
            store_strat,
            {
                "ps_cap": ev_engine.get_ps_max(st),
                "props": st["props"],
                "prop_max": st["prop_max"],
                "round_num": st["round"],
                "sched_ctx": sched_ctx,
                "arch_shop_stat_buy": True,
                "week_no": 3,
                "next_week_trains": 5,
                "is_final_single_weekend": False,
                "gold_keep_unit_ev": 0.45,
            },
        )
        wk_by_id = {int(x["id"]): x for x in opt["value_items"] if x.get("cat") == "stat"}
        for iid in (31008, 31007):
            direct = ev_engine.calc_shop_stat_item_ev(iid, st, store_strat, cnt=1)
            self.assertIn(iid, wk_by_id)
            self.assertEqual(wk_by_id[iid]["ev"], direct["ev"])
            self.assertEqual(wk_by_id[iid]["tag"], direct["tag"])

    def test_weekday_shop_tip_single_source_prevents_overbudget_double_track(self):
        strat = lc.load_strategy("training_flow")
        st = _make_state(exp_round=10, round_no=8, ps=25, gold=140)
        st["note_egg_bought"] = True
        st["focus_levels"] = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1}
        # 货架同时有 80 金稳药 (1002) 与 100 金设施书 (1101)；总金 140，先买药占 80 金后仅剩 60 金
        shelf = [
            {"id": 1002, "num": 1, "price": 80, "orig_price": 80},
            {"id": 1101, "num": 1, "price": 100, "orig_price": 100},
        ]
        st["store_items"] = shelf
        scored = [
            {"idx": 0, "name": "💤休息", "score": 40.0, "raw_zero_fail_score": 0.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 0, "ps": 75}},
            {"idx": 1, "name": "1号·投篮", "score": -10.0, "raw_zero_fail_score": 160.0, "sat_risk_ev": 0.0, "cmd": {"fail_rate": 55, "ps": -22}},
        ]
        items, details = ev_engine.plan_weekday_paid_shop_items(
            st, shelf, scored_cmds=scored, strategy=strat, return_details=True
        )
        tip = ev_engine.format_weekday_shop_tip(st, scored_cmds=scored, strategy=strat)
        self.assertIsNone(details["facility"], "余额不足时规划器不应选中设施书")
        self.assertFalse(any(x["kind"] == "facility" for x in items))
        self.assertNotIn("设施书", tip, f"单源化后文案严禁虚报超预算设施书: {tip}")

    def test_weekday_shop_tip_renders_all_store_flow_combo_stats(self):
        store_strat = lc.load_strategy("store_flow")
        st = _make_state(exp_round=37, round_no=26, ps=120, gold=500)
        st["chapter_cfg_id"] = 6
        st["note_egg_bought"] = True
        st["main_char_id"] = 1019
        st["teammate_char_ids"] = [1011, 1023, 1045, 1047]
        st["building_levels_by_mat"] = {21: 6, 22: 12, 23: 9}
        st["store_ppa"] = {0: 10, 1: 10, 2: 50, 3: 50, 4: 50, 5: 50}
        st["props"] = {101: 700, 102: 700, 103: 700, 104: 700, 105: 700, 106: 700}
        shelf = [
            {"id": 31008, "num": 1, "price": 80, "orig_price": 80},
            {"id": 31125, "num": 1, "price": 80, "orig_price": 80},
        ]
        st["store_items"] = shelf
        items, details = ev_engine.plan_weekday_paid_shop_items(
            st, shelf, scored_cmds=[], strategy=store_strat, return_details=True
        )
        stat_picks = [x for x in items if x["kind"] in ("stat", "special")]
        self.assertGreaterEqual(len(stat_picks), 2, f"高 PPA 商店流预算充足应选中双属性货: {items}")
        self.assertIsNotNone(details["stat_section"])
        tip = ev_engine.format_weekday_shop_tip(st, scored_cmds=[], strategy=store_strat)
        for sp in stat_picks:
            self.assertIn(sp["name"], tip, f"tip 应完整呈现商店流 DFS 选中的全部属性货 {sp['name']}: {tip}")


if __name__ == "__main__":
    unittest.main()
