#!/usr/bin/env python3
"""
EV v0.10 底层校准全量回归单测集 (tests/test_v010_ev.py)：
1. 六维双三元对称闭环拓扑 (FACILITY_STAT_TOPOLOGY[2] == (102, 106))、等权底盘与取消 106 孤岛/104 提前刹车；
2. calc_lineup_teammate_ev() 实收倍率校准（5 人训练队 head_cnt=1/2/3）与 ratio>=1.0 严格归零；
3. calc_equip_trammel_option_ev() Δ_rb 回调、cur_t 单调性修复（无 65>91 倒挂）、already_maxed_crit_cnt 递减与彩圈人头分去重；
4. 周末单套严格凹终态体力价值函数 V_ps(fin_ps)（无双重计价）、赌狗药两点真期望 Jensen 修正与 recommended_shop_buys 契约；
5. focus 专项倍率去除 max(bw, 1.15) 硬抬底（纯 bw * focus_bonus）与 cap_decay_start <= 0.94；
6. 扭蛋升级包接入 P5 设施模型、商店/扭蛋熟练度区分 NON_CRIT_EQUIPMENT_IDS 并与期权对齐、动态 ps_max=140 全链路生效（含 #107 按 ps_cap+10）；
7. parse_weekend_turns_from_text() 买药后采样修复（state 为买药后最新快照，保留 pre_shop_state）；
8. 已验证机制库 JSON & Markdown 同步收录 2 号弹跳副属性=106 意识与双三元闭环。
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

import live_coach as lc  # noqa: E402
from _ev_fixtures import make_cmd as _make_cmd  # noqa: E402
from _ev_fixtures import make_state as _fx_make_state  # noqa: E402
from _ev_fixtures import make_wk_state as _fx_make_wk_state  # noqa: E402


def _make_base_state(
    exp_round: int = 10,
    round_no: int = 7,
    ps: int = 100,
    ps_max: int = 130,
    gold: int = 180,
) -> dict:
    return _fx_make_state(exp_round=exp_round, round_no=round_no, ps=ps, ps_max=ps_max, gold=gold)


class TestV010EVCore(unittest.TestCase):
    def setUp(self):
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    # ------------------------------------------------------------------
    # 1. 六维拓扑 & 等权底盘
    # ------------------------------------------------------------------
    def test_1_topology_and_equal_weights(self):
        # 双三元对称闭环：101->105->103->101 与 102->106->104->102
        self.assertEqual(lc.FACILITY_STAT_TOPOLOGY[2], (102, 106))
        self.assertEqual(lc.FACILITY_STAT_TOPOLOGY[4], (104, 102))
        self.assertEqual(lc.FACILITY_STAT_TOPOLOGY[6], (106, 104))
        self.assertEqual(lc.FACILITY_STAT_TOPOLOGY[1], (101, 105))
        self.assertEqual(lc.FACILITY_STAT_TOPOLOGY[3], (103, 101))
        self.assertEqual(lc.FACILITY_STAT_TOPOLOGY[5], (105, 103))

        # strategies/training_flow.json 升至 0.10.0 且六维等权、取消 106 孤岛与 104 提前刹车
        self.assertEqual(self.strategy["version"], "0.10.0")
        w = self.strategy["weights"]
        for k in range(101, 107):
            self.assertAlmostEqual(w["stat_base_value"][str(k)], 1.0, places=4)
            self.assertAlmostEqual(lc.FIXED_STAT_BASE_W[k], 1.0, places=4)
        self.assertAlmostEqual(w["isolated_106_catchup_extra_mult"], 1.0, places=4)
        self.assertGreaterEqual(w["stamina_104_early_decay_ratio"], w["cap_proximity_decay_start_ratio"])

        # calc_stat_gain_ev 在同属性比例(86%)下，104 体能与 101 投射完全等权（不再 104 提前在 85% 刹车）
        props_86 = {k: 1462 for k in range(101, 107)}  # 1462/1700 = 0.86
        pmax = {k: 1700 for k in range(101, 107)}
        ev101, g101 = lc.calc_stat_gain_ev(101, 40, props_86, pmax, self.strategy, rem_trains=10)
        ev104, g104 = lc.calc_stat_gain_ev(104, 40, props_86, pmax, self.strategy, rem_trains=10)
        ev106, g106 = lc.calc_stat_gain_ev(106, 40, props_86, pmax, self.strategy, rem_trains=10)
        self.assertEqual((ev101, g101), (ev104, g104))
        self.assertEqual((ev101, g101), (ev106, g106))

        # calc_gashapon_dynamic_ev 读取 strategy 权重而非硬编码
        st = _make_base_state(exp_round=25, round_no=16)
        custom_strat = json.loads(json.dumps(self.strategy))
        custom_strat["_focus_override"] = (None, 1.0)
        custom_strat["weights"]["stat_base_value"]["101"] = 1.50
        ev_def, _, _ = lc.calc_gashapon_dynamic_ev(16, 100, 0, st, strategy=self.strategy)
        ev_hi, _, _ = lc.calc_gashapon_dynamic_ev(16, 100, 0, st, strategy=custom_strat)
        self.assertGreater(ev_hi - ev_def, 30.0)

    # ------------------------------------------------------------------
    # 2. calc_lineup_teammate_ev 校准 & 满上限严格归零
    # ------------------------------------------------------------------
    def test_2_lineup_teammate_ev_calibration_and_cap_zero(self):
        st = _make_base_state()
        st["main_char_id"] = 1046
        st["teammate_char_ids"] = [1007, 1012, 1013, 1030]
        st["char_talents"] = {
            1046: {104601: 7},
            1007: {100701: 7},
            1012: {101201: 7},
            1013: {101301: 7},
            1030: {103001: 7},
        }
        w = self.strategy["weights"]

        # 5 人满配训练队 head_cnt = 1 / 2 / 3 预测倍率应贴近实测 250% / 310% / 340%
        mults = {}
        for hc, m_ids, is_mgr in (
            (1, [], True),
            (2, [1007], True),
            (3, [1007, 1030], True),
        ):
            cmd = _make_cmd(2, {102: 40, 106: 15}, mate_ids=m_ids, mate_count=len(m_ids), is_manager=is_mgr)
            ev_big, _ = lc.calc_lineup_teammate_ev(
                st, cmd, 10000.0, 2, st["props"], st["prop_max"], st["growth_rates"], w
            )
            mults[hc] = 100.0 * (1.0 + ev_big / 10000.0)
        self.assertGreaterEqual(mults[1], 225.0)
        self.assertLessEqual(mults[1], 285.0)
        self.assertGreaterEqual(mults[2], 275.0)
        self.assertLessEqual(mults[2], 345.0)
        self.assertGreaterEqual(mults[3], 325.0)
        self.assertLessEqual(mults[3], 430.0)
        self.assertLess(mults[1], mults[2])
        self.assertLess(mults[2], mults[3])

        # 无闪堂 4 人合训 (head_cnt=3，2 队友 + 小灯)：Bingo 率回归实测 24% 后，预期倍率应落在 [165%, 185%]
        st_no_shantang = _make_base_state()
        st_no_shantang["main_char_id"] = 1013
        st_no_shantang["teammate_char_ids"] = [1019, 1041, 1045, 1047]
        st_no_shantang["char_talents"] = {}
        cmd_no_shantang = _make_cmd(
            2, {102: 40, 106: 15}, mate_ids=[1045, 1047], mate_count=2, is_manager=True
        )
        out_stats_no_st = {}
        lc.calc_lineup_teammate_ev(
            st_no_shantang,
            cmd_no_shantang,
            10000.0,
            2,
            st_no_shantang["props"],
            st_no_shantang["prop_max"],
            st_no_shantang["growth_rates"],
            w,
            out_stats=out_stats_no_st,
        )
        self.assertGreaterEqual(out_stats_no_st["exp_bonus_pct"], 165.0)
        self.assertLessEqual(out_stats_no_st["exp_bonus_pct"], 185.0)

        # 满上限硬编码残留清理：102 弹跳和 106 意识全满时，stat_ev=0 且 flat_talent_ev 必须严格为 0.0
        st_cap = _make_base_state()
        st_cap["main_char_id"] = 1020
        st_cap["teammate_char_ids"] = [1007, 1013, 1030, 1046]
        st_cap["props"] = {k: 1700 for k in range(101, 107)}
        st_cap["prop_max"] = {k: 1700 for k in range(101, 107)}
        cmd_cap = _make_cmd(2, {102: 30, 106: 10}, mate_ids=[1007], mate_count=1, is_manager=False)
        ev_cap, _ = lc.calc_lineup_teammate_ev(
            st_cap, cmd_cap, 0.0, 2, st_cap["props"], st_cap["prop_max"], st_cap["growth_rates"], w
        )
        self.assertEqual(ev_cap, 0.0)

    # ------------------------------------------------------------------
    # 3. 器材期权回调、单调性、多满彩竞争递减与人头分去重
    # ------------------------------------------------------------------
    def test_3_equip_option_monotonicity_and_competition_decay(self):
        w = self.strategy["weights"]
        self.assertLessEqual(w["supactor_rainbow_bonus"], 3.0)
        self.assertLessEqual(w["supactor_gold_bonus"], 1.5)

        # v0.14.2 实机校准检验：415 训实证 70~99 熟金爆已拿走彩爆 ~62% 净增（Δ_rb=56 / Δ_gd=35），
        # 故白圈区 (0..65) 冲 70 门槛价值显著高于金爆区 (78..91) 金升彩边际，且单张白圈期权峰值合理收敛 (<=32 EV)
        for rem in (28, 24, 18, 12, 6):
            evs = {ct: lc.calc_equip_trammel_option_ev(ct, 13, rem, w)["ev"] for ct in (0, 13, 26, 39, 52, 65, 78, 91)}
            self.assertLessEqual(max(evs.values()), 32.0, f"rem={rem} 单张白圈期权不应虚高超过 32 EV: {evs}")
            # 65熟(跨70进金爆) 应显著高于 78/91熟(已在金爆区仅冲100)
            self.assertGreater(evs[65], evs[78], f"rem={rem} 65熟跨70金爆应高于78熟: {evs}")
            self.assertGreater(evs[65], evs[91], f"rem={rem} 65熟跨70金爆应高于91熟: {evs}")
            self.assertLessEqual(evs[91], 16.0, f"rem={rem} 91熟金升彩边际不应虚高: {evs}")
        # 前期开局 rem=28 时，0 熟暴击卡保持合理起步存在感 (>=12 EV)
        ev_early_0 = lc.calc_equip_trammel_option_ev(0, 13, 28, w)["ev"]
        self.assertGreaterEqual(ev_early_0, 12.0)

        # 多满彩卡竞争边际递减：already_maxed_crit_cnt = 0 > 1 > 2 > 3
        c0 = lc.calc_equip_trammel_option_ev(65, 13, 20, w, already_maxed_crit_cnt=0)["ev"]
        c1 = lc.calc_equip_trammel_option_ev(65, 13, 20, w, already_maxed_crit_cnt=1)["ev"]
        c2 = lc.calc_equip_trammel_option_ev(65, 13, 20, w, already_maxed_crit_cnt=2)["ev"]
        c3 = lc.calc_equip_trammel_option_ev(65, 13, 20, w, already_maxed_crit_cnt=3)["ev"]
        self.assertGreater(c0, c1)
        self.assertGreater(c1, c2)
        self.assertGreater(c2, c3)

    # ------------------------------------------------------------------
    # 4. 周末单套凹势函数 V_ps + 赌狗药 Jensen 偏差 + recommended_shop_buys
    # ------------------------------------------------------------------
    def test_4_weekend_single_v_ps_gamble_jensen_and_shop_buys(self):
        # 4a. 海滩前夕 R21 (ps=64, gold=395, 无哨子兜底) 寝室休息纯体力增益：五段海滩防炸曲线下 64->130 合理收敛在 ~85~115 EV
        st_r21 = _make_base_state(exp_round=21, round_no=14, ps=64, gold=395)
        st_r21["round_type"] = 2
        st_r21["weekend_day"] = 2
        st_r21["gashapon_list"] = [
            {"idx": 1, "cfg_id": 82, "price": 120, "mates": 0},   # #82 笔记彩蛋
            {"idx": 2, "cfg_id": 4, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 5, "price": 60, "mates": 0},
        ]
        st_r21["minigame_list"] = [
            {"idx": 1, "game_id": 3, "price": 100, "mates": 0},
            {"idx": 2, "game_id": 1, "price": 60, "mates": 0},
            {"idx": 3, "game_id": 2, "price": 80, "mates": 0},
        ]
        st_r21["store_items"] = [{"id": 1201, "num": 1, "price": 60}]  # 稳定+80体营养餐
        st_r21["weekend_selections"] = {
            19: {"sel_id": 19, "ps_cost": 0, "base_gold": 70, "tips_gold": 20, "total_gold": 90, "status": 1},
            20: {"sel_id": 20, "ps_cost": -25, "base_gold": 120, "tips_gold": 30, "total_gold": 150, "status": 1},
            17: {"sel_id": 17, "status": 1}, 6: {"sel_id": 6, "status": 1},
            13: {"sel_id": 13, "status": 1}, 14: {"sel_id": 14, "status": 1},
        }
        wk_r21 = lc.evaluate_weekend_and_shop(st_r21, self.strategy)
        keep_395 = lc.calc_keep_gold_ev(395, st_r21)
        rest_ps_gain_ev = wk_r21["act_ev_map"][(1, 14)]["total_ev"] - keep_395
        self.assertGreaterEqual(rest_ps_gain_ev, 85.0)
        self.assertLessEqual(rest_ps_gain_ev, 115.0)
        # 校验低体(ps=64 -> 130, 66体)单位有效价值处于合理海滩防炸非双重计价区间
        self.assertLessEqual(rest_ps_gain_ev / 66.0, 1.65)

        # 校验 recommended_shop_buys 契约及 scored_minigame 原有字段
        self.assertIn("recommended_shop_buys", wk_r21)
        self.assertIsInstance(wk_r21["recommended_shop_buys"], list)
        self.assertTrue(any(x["id"] == 1201 and x["cat"] == "stamina" for x in wk_r21["recommended_shop_buys"]))
        for b in wk_r21["recommended_shop_buys"]:
            self.assertTrue({"id", "count", "cat", "reason"}.issubset(b.keys()))
        for mg in wk_r21["scored_minigame"]:
            self.assertIn("ui_slot", mg)
            self.assertIn("price", mg)

        # 4b. 极低体 ps=45 无药面对普通蓝蛋/普通街机时，寝室休息仍稳居第一保底续航
        st_low = _make_base_state(exp_round=14, round_no=9, ps=45, gold=140)
        st_low["round_type"] = 2
        st_low["weekend_day"] = 2
        st_low["gashapon_list"] = [
            {"idx": 1, "cfg_id": 4, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 5, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 6, "price": 60, "mates": 0},
        ]
        st_low["minigame_list"] = [{"idx": 1, "game_id": 1, "price": 60, "mates": 0}]
        st_low["store_items"] = []
        st_low["weekend_selections"] = dict(st_r21["weekend_selections"])
        wk_low = lc.evaluate_weekend_and_shop(st_low, self.strategy)
        self.assertEqual(wk_low["best_act"], (1, 14))

        # 4c. 赌狗药 Jensen 不等式：同样期望 +40 体、同价格，100% 稳定 +40 (1002) 严格优于 50% 赌 +80/0 (1162)
        st_det = _make_base_state(exp_round=14, round_no=9, ps=70, gold=200)
        st_det["round_type"] = 2
        st_det["weekend_day"] = 2
        st_det["gashapon_list"] = [{"idx": 1, "cfg_id": 4, "price": 60, "mates": 0}]
        st_det["weekend_selections"] = dict(st_r21["weekend_selections"])
        st_det["store_items"] = [{"id": 1002, "num": 1, "price": 45}]  # 稳定 +40 体

        st_gam = lc.clone_state_snapshot(st_det)
        st_gam["store_items"] = [{"id": 1162, "num": 1, "price": 45}]  # 50% 赌 +80/0 (期望也是 +40 体)

        wk_det = lc.evaluate_weekend_and_shop(st_det, self.strategy)
        wk_gam = lc.evaluate_weekend_and_shop(st_gam, self.strategy)
        # 在相同(6, 17)路线上，因 V_ps 严格凹，赌狗药两点真期望严格低于稳定药
        self.assertGreater(wk_det["act_ev_map"][(6, 17)]["total_ev"], wk_gam["act_ev_map"][(6, 17)]["total_ev"])

    # ------------------------------------------------------------------
    # 5. focus 专项倍率去除 max(bw, 1.15) 双重放大
    # ------------------------------------------------------------------
    def test_5_focus_multiplier_no_double_amplification(self):
        st = _make_base_state(exp_round=10, round_no=7)
        st["props"] = {k: 900 for k in range(101, 107)}
        strat_base = json.loads(json.dumps(self.strategy))
        strat_base["_focus_override"] = (None, 1.0)
        strat_foc = json.loads(json.dumps(self.strategy))
        strat_foc["_focus_override"] = (101, 1.15)

        # 5a. calc_stat_gain_ev: 过 1200 线绝对标尺下 100 点 101 投射在 focus=1.15 下严格为 115.0，未过线放大比也严格为 1.15
        props_over = {k: 1300 for k in range(101, 107)}
        ev_b, _ = lc.calc_stat_gain_ev(101, 100, props_over, st["prop_max"], strat_base, rem_trains=10)
        ev_f, _ = lc.calc_stat_gain_ev(101, 100, props_over, st["prop_max"], strat_foc, rem_trains=10)
        self.assertAlmostEqual(ev_b, 100.0, places=1)
        self.assertAlmostEqual(ev_f, 115.0, places=1)
        ev_u_b, _ = lc.calc_stat_gain_ev(101, 100, st["props"], st["prop_max"], strat_base, rem_trains=10)
        ev_u_f, _ = lc.calc_stat_gain_ev(101, 100, st["props"], st["prop_max"], strat_foc, rem_trains=10)
        self.assertAlmostEqual(ev_u_f / ev_u_b, 1.15, places=3)

        # 5b. score_training_turn: 纯 101 投射增益在 focus=1.15 下放大比严格为 1.15（不再是 1.3225）
        cmd = _make_cmd(1, {101: 100}, ps=0)
        # 设为 Lv5 剥离设施升级复利，纯测属性加权
        st_lv5 = _make_base_state(exp_round=10, round_no=7)
        st_lv5["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_lv5["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        sc_b = next(x for x in lc.score_training_turn(st_lv5, [cmd], strat_base) if x["idx"] == 1)["score"]
        sc_f = next(x for x in lc.score_training_turn(st_lv5, [cmd], strat_foc) if x["idx"] == 1)["score"]
        self.assertAlmostEqual(sc_f / sc_b, 1.15, places=3)

        # 5c. cap_decay_start 最多放宽至 0.94：在 95% 上限处必须触发防溢出衰减
        st_95 = _make_base_state(exp_round=30, round_no=19)
        st_95["focus_levels"] = {k: 5 for k in range(1, 7)}
        st_95["base_focus_levels"] = {k: 5 for k in range(1, 7)}
        st_95["props"][101] = 1615  # 1615/1700 = 0.95 > 0.94
        cmd_small = _make_cmd(1, {101: 20}, ps=0)
        sc_95 = next(x for x in lc.score_training_turn(st_95, [cmd_small], strat_foc) if x["idx"] == 1)["score"]
        # 若未触发衰减会是 20*1.15=23.0；C0 平滑线性衰减在 95% 处(t=1/6, mult=0.925)为 21.3，98% 处深度衰减 < 17.0
        self.assertLess(sc_95, 22.5)
        st_95["props"][101] = 1666  # 1666/1700 = 0.98
        sc_98 = next(x for x in lc.score_training_turn(st_95, [cmd_small], strat_foc) if x["idx"] == 1)["score"]
        self.assertLess(sc_98, 17.0)

        # 5d. calc_facility_level_step_net_ev & evaluate_story_event 同样无 max(bw, 1.15) 硬抬底
        d_b = lc.calc_facility_level_step_net_ev(1, 1, st, strat_base)
        d_f = lc.calc_facility_level_step_net_ev(1, 1, st, strat_foc)
        # focus_bonus=1.15 -> 1 + 0.15*0.70 = 1.105 仅作用于主属性 101，不应被 1.15 硬抬底放大
        self.assertGreater(d_f, d_b)
        self.assertLess(d_f / max(0.1, d_b), 1.16)

    # ------------------------------------------------------------------
    # 6. 扭蛋升级包 P5 接入 + 熟练度区分非暴击卡 + 全量 ps_max=140
    # ------------------------------------------------------------------
    def test_6_gasha_p5_bond_option_and_dynamic_ps_max(self):
        # 6a. 扭蛋升级包 #52 (1号Lv+3 & 投射+40) 接入 P5 设施模型：Lv5 时设施分归零，R20 海滩前正确扣除海滩 5 训
        st_lv1 = _make_base_state(exp_round=20, round_no=14)
        st_lv5 = _make_base_state(exp_round=20, round_no=14)
        st_lv5["focus_levels"][1] = 5
        st_lv5["base_focus_levels"][1] = 5
        ev_lv1, _, _ = lc.calc_gashapon_dynamic_ev(52, 100, 0, st_lv1, strategy=self.strategy)
        ev_lv5, _, _ = lc.calc_gashapon_dynamic_ev(52, 100, 0, st_lv5, strategy=self.strategy)
        p5_ref = lc.calc_shop_facility_book_p5_ev(0, st_lv1, self.strategy, lv_gain_override=3, train_idx_override=1)["ev"]
        self.assertAlmostEqual(ev_lv1 - ev_lv5, p5_ref, delta=0.5)

        # 6b. 商店/扭蛋熟练度区分 NON_CRIT_EQUIPMENT_IDS 并与期权对齐
        st_nc = _make_base_state(exp_round=10, round_no=7)
        st_nc["supactor_trammel"] = {11005: 40}  # 不可暴击且非哨子
        res_nc = lc.calc_shop_bond_item_ev(1112, 110, st_nc, strategy=self.strategy)
        self.assertEqual(res_nc["ev"], 0.0)

        # 哨子跨 70/100 单独走里程碑
        st_w = _make_base_state(exp_round=10, round_no=7)
        st_w["supactor_trammel"] = {11004: 60}
        res_w = lc.calc_shop_bond_item_ev(1112, 110, st_w, strategy=self.strategy)
        self.assertGreater(res_w["ev"], 10.0)
        self.assertIn("哨➔70", res_w["tag"])

        # 后期剩余 2 训且卡仅 20 熟（来不及满彩）-> 期权 EV 自动归零
        st_late = _make_base_state(exp_round=42, round_no=26)
        st_late["supactor_trammel"] = {31001: 20, 31002: 20}
        res_late = lc.calc_shop_bond_item_ev(1112, 110, st_late, strategy=self.strategy)
        self.assertEqual(res_late["ev"], 0.0)

        # 6c. 动态 ps_max=140 全链路生效（含 update_state_from_token 与 #107 按 ps_cap+10=150 算回满）
        st_pm = lc.make_initial_state()
        lc.update_state_from_token(st_pm, "[EDU_MODEL] 更新育成数据 {\n  ps = 132,\n  ps_max = 140,\n}")
        self.assertEqual(st_pm["ps"], 132)
        self.assertEqual(st_pm["ps_max"], 140)
        self.assertEqual(lc.get_ps_max(st_pm), 140)

        # 6号意识在 ps=132, ps_max=140 时应实回 +4 体（不截断为 0）
        cmd6 = _make_cmd(6, {106: 20, 104: 8}, ps=4)
        sc6 = next(x for x in lc.score_training_turn(st_pm, [cmd6], self.strategy) if x["idx"] == 6)
        self.assertNotIn("实+0", sc6["reasons"])

        # 扭蛋 #107 在 ps=130, ps_max=140 时，新上限为 150，应回满 +20 体（而非 0 体）
        st_107 = _make_base_state(exp_round=13, round_no=9, ps=130, ps_max=140)
        ev_107, _, ps_g_107 = lc.calc_gashapon_dynamic_ev(107, 100, 0, st_107, strategy=self.strategy)
        self.assertEqual(ps_g_107, 20)
        self.assertGreater(ev_107, 25.0)

    # ------------------------------------------------------------------
    # 7. parse_weekend_turns_from_text 买药后采样修复
    # ------------------------------------------------------------------
    def test_7_parse_weekend_turns_post_shop_snapshot(self):
        fake_log = (
            "[EDU_MODEL] 更新育成数据 {\n"
            "  experience_round = 14,\n"
            "  round_type = 2,\n"
            "  ps = 50,\n"
            "  ps_max = 130,\n"
            "  currency_list = {[1] = {key = 1, value = 200}},\n"
            "  edu_team_building_data = {team_building_list = {[1] = {cfg_id = 4, price = 60, company_teammate_tbl = {}}}}\n"
            "}\n"
            "request_call: education.cs_buy_edu_item {store_item_id = 1201}\n"
            "[EDU_MODEL] 更新育成数据 {\n"
            "  ps = 130,\n"
            "  currency_list = {[1] = {key = 1, value = 140}}\n"
            "}\n"
            "request_call: education.cs_select_edu_activity {building_cfg_id = 6,selection_cfg_id = 17}\n"
            "request_call: education.cs_select_team_building {index = 1}\n"
        )
        wturns = lc.parse_weekend_turns_from_text(fake_log)
        self.assertEqual(len(wturns), 1)
        wt = wturns[0]
        self.assertEqual(wt["state"]["ps"], 130)
        self.assertEqual(wt["state"]["gold"], 140)
        self.assertEqual(wt["pre_shop_state"]["ps"], 50)
        self.assertEqual(wt["pre_shop_state"]["gold"], 200)
        self.assertEqual(wt["chosen_act"], (6, 17))
        self.assertEqual(wt["chosen_gasha_idx"], 1)
        self.assertEqual(len(wt["bought_items"]), 1)

    # ------------------------------------------------------------------
    # 9. 周五→周六百目鬼加训低体风险校准 + 残局末 4 训经理 0→1 变现率校准
    # ------------------------------------------------------------------
    def test_9_friday_saturday_risk_and_endgame_manager_retention(self):
        # 复现 W6 周五 (ER=40, ps=68, gold=266, 经理 0/3, 剩余 5 训, 商店有 70 金神之庇佑 1131)：
        # #1 投射(1彩爆+希雅, +43/+17, ps=-23 -> 45体) 应稳压 #6 意识(单站经理, +21/+9, ps=+5)
        st = _make_base_state(exp_round=40, round_no=31, ps=68, gold=266)
        st["main_char_id"] = 1011
        st["teammate_char_ids"] = [1046, 1012, 1007, 1013]
        st["props"] = {101: 1796, 102: 1210, 103: 1257, 104: 1240, 105: 1564, 106: 1220}
        st["prop_max"] = {101: 2304, 102: 1745, 103: 1670, 104: 1640, 105: 2285, 106: 1670}
        st["growth_rates"] = {101: 500, 102: 0, 103: 0, 104: 0, 105: 400, 106: 0}
        st["mgr_energy"] = 0
        st["mgr_explosive"] = 15
        st["whistle_awake_level"] = 3
        st["whistle_break_level"] = 4
        st["supactor_trammel"] = {11004: 100}
        st["focus_levels"] = {1: 2, 2: 3, 3: 2, 4: 2, 5: 2, 6: 3}
        st["train_counts"] = {1: 2, 2: 1, 3: 3, 4: 0, 5: 3, 6: 3}
        st["train_up_need"] = {1: 4, 2: 5, 3: 4, 4: 4, 5: 4, 6: 5}
        st["store_items"] = [{"id": 1131, "num": 1, "price": 70}]

        cmd_shoot = _make_cmd(
            1, {101: 43, 105: 17},
            sup_cards=[{"card_id": 1, "val": 2}], sup_count=1, rainbow_count=1,
            mate_ids=[1046], mate_count=1, is_manager=False, ps=-23, fail_rate=0,
        )
        cmd_iq = _make_cmd(
            6, {106: 21, 104: 9},
            sup_cards=[], sup_count=0, rainbow_count=0,
            mate_ids=[], mate_count=0, is_manager=True, ps=5, fail_rate=0,
        )
        scored = lc.score_training_turn(st, [cmd_shoot, cmd_iq], self.strategy)
        self.assertEqual(scored[0]["idx"], 1, f"W6周五彩爆+希雅应胜过单经理意识: {scored}")
        # W6 金币按第 7 周双店边际校准后，70金神之庇佑机会成本高于 11.2 EV 风险，走真实风险兜底但投射仍稳胜 (>1.0 EV)
        self.assertGreater(scored[0]["score"] - scored[1]["score"], 1.0)

        # 即使商店没有任何药水/神之庇佑，45体对应风险也仅 ~11 EV（非旧版虚高 -56 EV），投射依然稳稳胜出
        st_empty = lc.clone_state_snapshot(st)
        st_empty["store_items"] = []
        scored_empty = lc.score_training_turn(st_empty, [cmd_shoot, cmd_iq], self.strategy)
        self.assertEqual(scored_empty[0]["idx"], 1, f"无神之庇佑时 45 体风险校准后投射仍应胜出: {scored_empty}")

        # 极低体 (next_ps_est=28, 无药无庇佑) 时周六加训风险仍应显著扣分 (>45 EV)
        st_low = lc.clone_state_snapshot(st_empty)
        st_low["ps"] = 51  # 51 - 23 = 28
        sc_low_shoot = next(x for x in lc.score_training_turn(st_low, [cmd_shoot, cmd_iq], self.strategy) if x["idx"] == 1)
        self.assertIn("周六加训低体风险", sc_low_shoot["reasons"])

    # ------------------------------------------------------------------
    # 10. 属性上限倍率溢出截断 & 触顶器材期权衰减
    # ------------------------------------------------------------------
    def test_10_cap_overflow_truncation_after_teammate_mult(self):
        st = _make_base_state(exp_round=30, round_no=19, ps=105, gold=160)
        st["main_char_id"] = 1046
        st["teammate_char_ids"] = [1007, 1012, 1013, 1030]
        st["char_talents"] = {
            1046: {104601: 7},
            1007: {100701: 7},
            1012: {101201: 5},
            1013: {101301: 5},
            1030: {103001: 7},
        }
        # 101 投射距离上限仅剩 50 点（2300/2350），102 弹跳空间充裕（1200/1900）
        st["props"] = {101: 2300, 102: 1200, 103: 1100, 104: 1100, 105: 1100, 106: 1100}
        st["prop_max"] = {101: 2350, 102: 1900, 103: 1700, 104: 1700, 105: 1700, 106: 1700}

        cmd_near_cap = _make_cmd(
            1, {101: 45, 105: 15},
            mate_ids=[1007, 1030], mate_count=2, is_manager=False, ps=-22, fail_rate=0,
        )
        cmd_open_room = _make_cmd(
            2, {102: 40, 106: 14},
            mate_ids=[1007, 1030], mate_count=2, is_manager=False, ps=-22, fail_rate=0,
        )
        scored = lc.score_training_turn(st, [cmd_near_cap, cmd_open_room], self.strategy)
        self.assertEqual(scored[0]["idx"], 2, f"倍率放大后会严重溢出的 101 不应击败空间充裕的 102: {scored}")
        sc1 = next(x for x in scored if x["idx"] == 1)
        self.assertIn("⚠️溢", sc1["reasons"])
        self.assertIn("⚠️倍率溢出", sc1["hud_tags"])

    # ------------------------------------------------------------------
    # 11. 望月体力线前置买药提醒（无需进商店 / 0% 失败率且不破 120 金底仓时亮灯）
    # ------------------------------------------------------------------
    def test_11_wangyue_ps_threshold_shop_alert_without_entering_shop(self):
        st = _make_base_state(exp_round=17, round_no=11, ps=58, gold=150)
        st["main_char_id"] = 1046
        st["teammate_char_ids"] = [1007, 1012, 1013, 1030]
        # 望月 Lv3 -> 60体线；当前 58 体已跌破但训练 0% 失败率，且买完 30 金药仍保 120 金底仓
        st["char_talents"] = {1012: {101201: 3}}
        st["store_items"] = [{"id": 1001, "num": 1, "price": 30}]
        cmd_ok = _make_cmd(2, {102: 38, 106: 14}, mate_ids=[1007], mate_count=1, fail_rate=0, ps=-20)
        scored = lc.score_training_turn(st, [cmd_ok], self.strategy)

        badge = lc.extract_weekday_shop_badge(st, scored)
        self.assertIn("保60体", badge)
        hud_tips = lc.format_weekday_hud_tips(st, scored, include_shop=True)
        self.assertTrue(any("保60体" in line for line in hud_tips), f"HUD 未提示保60体买药: {hud_tips}")
        shop_tip = lc.format_weekday_shop_tip(st, scored_cmds=scored, strategy=self.strategy)
        self.assertIn("望月", shop_tip)

        # 若仅有 120 金且未买 #82 彩蛋笔记、0% 失败率，则优先保 120 金底仓；买过 #82 后立刻解除底仓恢复提示
        st_120 = lc.clone_state_snapshot(st)
        st_120["gold"] = 120
        self.assertEqual(lc.extract_weekday_shop_badge(st_120, scored), "")
        st_120["note_egg_bought"] = True
        self.assertIn("保60体", lc.extract_weekday_shop_badge(st_120, scored))

    # ------------------------------------------------------------------
    # 12. 望月无药烂回合提前休息 vs 有药不乱休 vs 好回合不乱休
    # ------------------------------------------------------------------
    def test_12_wangyue_early_rest_ev_decision(self):
        st = _make_base_state(exp_round=16, round_no=10, ps=54, gold=120)  # 周二，后面还有 3 训
        st["main_char_id"] = 1046
        st["teammate_char_ids"] = [1007, 1012, 1013, 1030]
        st["char_talents"] = {1012: {101201: 4, 10122: 1}}  # 59 体线 + ★2 心结
        st["store_items"] = []  # 商店无药

        # 场景 A：纯烂回合（无队友、无彩圈、无经理），提前休息应获得保望月被动挽救 EV 并胜出
        cmd_bad = _make_cmd(1, {101: 18, 105: 7}, mate_count=0, is_manager=False, fail_rate=10, ps=-20)
        sc_no_pot = lc.score_training_turn(st, [cmd_bad], self.strategy)
        rest_no_pot = next(x for x in sc_no_pot if x["idx"] == 0)
        self.assertEqual(sc_no_pot[0]["idx"], 0, f"无药+烂回合+连训日跌破望月线应推荐提前休息: {sc_no_pot}")
        self.assertIn("保望月被动", rest_no_pot["hud_tags"])

        # 场景 B：商店有稳定补体药时，不给休息加望月挽救 EV（优先引导买药而非浪费回合休息）
        st_with_pot = lc.clone_state_snapshot(st)
        st_with_pot["store_items"] = [{"id": 1001, "num": 1, "price": 30}]
        rest_with_pot = next(x for x in lc.score_training_turn(st_with_pot, [cmd_bad], self.strategy) if x["idx"] == 0)
        self.assertLess(rest_with_pot["score"], rest_no_pot["score"] - 15.0)

        # 场景 C：无药但当回合是多人大彩圈神局，绝不能为了望月提前休息
        cmd_god = _make_cmd(
            2, {102: 52, 106: 18},
            sup_cards=[{"card_id": 1, "val": 2}], sup_count=1, rainbow_count=1,
            mate_ids=[1007, 1030], mate_count=2, is_manager=False, fail_rate=5, ps=-22,
        )
        sc_god = lc.score_training_turn(st, [cmd_god], self.strategy)
        self.assertEqual(sc_god[0]["idx"], 2, f"大彩圈神局绝不应为了望月提前休息: {sc_god}")

    # ------------------------------------------------------------------
    # 13. 扭蛋 #25 (蓝档随机1件器材+30熟) 不得误算为全队 5 张器材
    # ------------------------------------------------------------------
    def test_13_gasha_25_random_single_card_trammel_ev(self):
        st = _make_base_state(exp_round=13, round_no=8, ps=90, gold=160)
        st["supactor_trammel"] = {
            11004: 30,
            11002: 30,
            31003: 30,
            32003: 30,
            35002: 30,
        }
        ev25, tag25, _ = lc.calc_gashapon_dynamic_ev(25, 60, 0, st, strategy=self.strategy)
        ev26, tag26, _ = lc.calc_gashapon_dynamic_ev(26, 80, 0, st, strategy=self.strategy)
        ev27, tag27, _ = lc.calc_gashapon_dynamic_ev(27, 100, 0, st, strategy=self.strategy)
        self.assertIn("随机1器材熟练+30", tag25)
        self.assertIn("期望+30熟", tag25)
        self.assertIn("随机2器材熟练+30", tag26)
        self.assertIn("期望+60熟", tag26)
        self.assertIn("全器材熟练+30", tag27)
        self.assertLess(ev25, ev26, f"蓝档随机1件(25)不应高于紫档随机2件(26): {ev25} vs {ev26}")
        self.assertLess(ev26, ev27, f"紫档随机2件(26)不应高于金档全队(27): {ev26} vs {ev27}")

    # ------------------------------------------------------------------
    # 14. 独立右上角商店微窗在 ycjm01/ycjm02 常驻 + 望月精准破线才提醒(严禁早一回合催买药) + 顶栏解耦
    # ------------------------------------------------------------------
    def test_14_independent_shop_hud_ycjm02_and_wangyue_exact_threshold(self):
        import hud_badges as hb

        # 场景 A：望月 Lv3 (60体线)，当前 66 体（实机已证按训前精力判定，虽本训 -20 后将跌破，但本回合被动生效中且 0% 失败率 -> 绝不早一回合催买药）
        st = _make_base_state(exp_round=17, round_no=11, ps=66, gold=180)
        st["main_char_id"] = 1046
        st["teammate_char_ids"] = [1007, 1012, 1013, 1030]
        st["char_talents"] = {1012: {101201: 3}}
        st["supactor_trammel"] = {11004: 50}
        st["active_states"] = {20102}  # 同时挂一个生效中的商店 Buff，验证顶栏与独立商店微窗解耦互不覆盖
        st["state_rounds"] = {20102: 2}
        st["store_items"] = [{"id": 1001, "num": 1, "price": 30}]
        cmd_ok = _make_cmd(2, {102: 38, 106: 14}, mate_ids=[1007], mate_count=1, fail_rate=0, ps=-20)
        scored = lc.score_training_turn(st, [cmd_ok], self.strategy)

        # 1) 未破线时绝不提前一回合催买药
        self.assertEqual(lc.extract_weekday_shop_badge(st, scored), "")
        self.assertFalse(any("精力饮料" in t for t in lc.format_weekday_hud_tips(st, scored, include_shop=True)))
        self.assertNotIn("精力饮料", lc.format_weekday_shop_tip(st, scored_cmds=scored, strategy=self.strategy))

        # 2) 当真正跌破 60 体线（ps=56 < 60）且买完不破 120 金底仓时，ycjm02 独立商店微窗立刻精准亮灯且顶栏解耦
        st_below = lc.clone_state_snapshot(st)
        st_below["ps"] = 56
        scored_below = lc.score_training_turn(st_below, [cmd_ok], self.strategy)
        badge_below = lc.extract_weekday_shop_badge(st_below, scored_below)
        self.assertIn("保60体", badge_below)
        specs_02, trough_02 = hb.build_badges_for_mode("ycjm02", st_below, last_turn_scored=scored_below)
        shop_specs_02 = [sp for sp in specs_02 if sp.get("style") == "shop"]
        self.assertEqual(len(shop_specs_02), 1, f"ycjm02 缺少独立商店提示微窗: {specs_02}")
        self.assertIn("保60体", shop_specs_02[0]["right"])
        self.assertLess(shop_specs_02[0]["ry"], 0.16, "ycjm02 商店微窗应位于右上角留白区，避免与1号训练按钮重叠")
        self.assertNotIn("保60体", trough_02, "已有独立商店微窗时，顶栏第4槽应与商店提示解耦")

        # 3) 若回退单行顶栏模式（include_shop=True），望月「保60体」关键字也不得被哨子70回体前瞻覆盖
        st_below["supactor_trammel"] = {11004: 75}
        trough_fallback = hb.build_weekday_trough_line(st_below, scored_below, include_shop=True)
        self.assertIn("保60体", trough_fallback, f"单行顶栏兜底模式望月买药被覆盖: {trough_fallback}")

        # 4) 复现实机 58 体现场：望月 Lv7 (55体线) 当前 58 体、0% 失败率 -> 严禁提前一回合提示买精力药；跌至 54 体时立刻提醒
        st_58 = _make_base_state(exp_round=5, round_no=5, ps=58, gold=200)
        st_58["main_char_id"] = 1007
        st_58["teammate_char_ids"] = [1046, 1012, 1013, 1030]
        st_58["char_talents"] = {1012: {101201: 7}}  # 望月 55 体线
        st_58["store_items"] = [{"id": 1001, "num": 2, "price": 30}]
        cmd_58 = _make_cmd(4, {104: 42, 102: 12}, mate_ids=[1046], mate_count=1, fail_rate=0, ps=-18)
        scored_58 = lc.score_training_turn(st_58, [cmd_58], self.strategy)
        self.assertEqual(lc.extract_weekday_shop_badge(st_58, scored_58), "", "58体>=望月55体线且0%失败率时不得早一回合催买药")
        self.assertNotIn("精力饮料", lc.format_weekday_shop_tip(st_58, scored_cmds=scored_58, strategy=self.strategy))

        st_54 = lc.clone_state_snapshot(st_58)
        st_54["ps"] = 54
        scored_54 = lc.score_training_turn(st_54, [cmd_58], self.strategy)
        self.assertIn("保55体", lc.extract_weekday_shop_badge(st_54, scored_54))

        # 5) 第5周周五 (ER=33) 百目鬼+望月：weekday_next_turn_heal 保持 0（R36许愿在周六加训之后）
        st_er33 = _make_base_state(exp_round=33, round_no=26, ps=76, gold=180)
        st_er33["main_char_id"] = 1013  # 百目鬼
        st_er33["teammate_char_ids"] = [1046, 1012, 1007, 1030]
        st_er33["char_talents"] = {1012: {101201: 7}}
        self.assertEqual(lc.get_upcoming_schedule_context(st_er33)["weekday_next_turn_heal"], 0)

        # 6) 无必买项时，独立商店微窗仍常驻显示「商店｜暂无必买」(style="muted")
        st_idle = _make_base_state(exp_round=2, round_no=2, ps=100, gold=120)
        st_idle["store_items"] = [{"id": 1002, "num": 1, "price": 50}]
        specs_idle_01, _ = hb.build_badges_for_mode("ycjm01", st_idle, last_turn_scored=scored)
        specs_idle_02, _ = hb.build_badges_for_mode("ycjm02", st_idle, last_turn_scored=scored)
        self.assertTrue(any(sp.get("left") == "商店" and sp.get("right") == "暂无必买" and sp.get("style") == "muted" for sp in specs_idle_01))
        self.assertTrue(any(sp.get("left") == "商店" and sp.get("right") == "暂无必买" and sp.get("style") == "muted" for sp in specs_idle_02))

    # ------------------------------------------------------------------
    # 15. 第 1 周商店 (store_id=8) 跨周日留存 & 周末特活周六→周日对称留存回归
    # ------------------------------------------------------------------
    def test_15_weekend_special_preservation_and_w1_store_persistence(self):
        # 1) 复现佐久间 ER=6 周六实机现场：ps=72, gold=100, 扭蛋含 #32 训练增强+(80金),
        #    商店含 1112(+15熟/110金) + 1111(+10熟/100金), 周末特活为急招重打工(-25体+220金)。
        #    因 W1 商店跨周日不刷新，周六抽高价值扭蛋 ➔ 周日吃保留急招重打工 + 下周一买店必须严格优于周六直接急招重打工！
        st_w1 = _make_base_state(exp_round=6, round_no=6, ps=72, gold=100)
        st_w1["round_type"] = 2
        st_w1["weekend_day"] = 1
        st_w1["supactor_trammel"] = {11004: 26, 16004: 53, 26001: 40, 16003: 59, 16002: 35}
        st_w1["store_items"] = [
            {"id": 1112, "num": 1, "price": 110},
            {"id": 1111, "num": 1, "price": 100},
        ]
        st_w1["gashapon_list"] = [
            {"idx": 1, "cfg_id": 55, "price": 100, "mates": 0},
            {"idx": 2, "cfg_id": 82, "price": 120, "mates": 0},
            {"idx": 3, "cfg_id": 32, "price": 80, "mates": 0},
        ]
        st_w1["weekend_selections"] = {
            17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80},
            20: {"sel_id": 20, "status": 4, "ps_cost": -25, "base_gold": 220, "tips_gold": 30, "total_gold": 250},
            6: {"sel_id": 6, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        }
        wk1 = lc.evaluate_weekend_and_shop(st_w1, self.strategy)
        self.assertEqual(wk1["best_act"], (6, 17), f"W1 ER=6 高价值扭蛋+急招重打工应首选周六扭蛋，实际: {wk1['headline']}")
        self.assertIn("下周一🛒", wk1["best_compact"])
        self.assertGreater(
            wk1["act_ev_map"][(6, 17)]["total_ev"],
            wk1["act_ev_map"][(8, 20)]["total_ev"] + 25.0,
        )
        # 防止 ev_b_inv 在周日托底期权里重复购买同一批 1112+1111 商店道具导致路线 B 虚高
        self.assertLess(wk1["act_ev_map"][(8, 20)]["total_ev"], 420.0)

        # 2) W1 周日 (ER=7) 仅剩 20 金但有急招重打工 + 商店有 1112/1111：应正确算入下周一扫货并首选急招重打工，且周日打工前 shop_buys 不超预算
        st_w1_sun = lc.clone_state_snapshot(st_w1)
        st_w1_sun["exp_round"] = 7
        st_w1_sun["round"] = 7
        st_w1_sun["weekend_day"] = 2
        st_w1_sun["gold"] = 20
        st_w1_sun["gashapon_list"] = []
        wk1_sun = lc.evaluate_weekend_and_shop(st_w1_sun, self.strategy)
        self.assertEqual(wk1_sun["best_act"], (8, 20))
        self.assertIn("下周一🛒", wk1_sun["best_compact"])
        self.assertEqual(wk1_sun["recommended_shop_buys"], [])

        # 3) W2 周六 (ER=13) 实锤 120 金彩蛋 (#114 弹跳+100) + 急招重打工：周日盲盒不得反杀眼前实锤彩蛋
        st_w2 = _make_base_state(exp_round=13, round_no=10, ps=85, gold=120)
        st_w2["round_type"] = 2
        st_w2["weekend_day"] = 1
        st_w2["props"] = {k: 650 for k in range(101, 107)}
        st_w2["gashapon_list"] = [{"idx": 1, "cfg_id": 114, "price": 120, "mates": 0}]
        st_w2["store_items"] = []
        st_w2["weekend_selections"] = dict(st_w1["weekend_selections"])
        wk2 = lc.evaluate_weekend_and_shop(st_w2, self.strategy)
        # 检查周六急招打工➔周日抽盲盒的路线分严格低于周六实锤彩蛋➔周日急招打工
        self.assertEqual(wk2["best_act"], (6, 17))
        self.assertGreater(
            wk2["act_ev_map"][(6, 17)]["total_ev"],
            wk2["act_ev_map"][(8, 20)]["total_ev"],
        )

        # 4) 路线 D3：周六残血外出野餐/划船特活(未碰街机) ➔ 周日保留街机特级机台 (status=3)
        st_d3 = _make_base_state(exp_round=20, round_no=14, ps=50, gold=150)
        st_d3["round_type"] = 2
        st_d3["weekend_day"] = 1
        st_d3["props"] = {k: 700 for k in range(101, 107)}
        st_d3["store_items"] = []
        st_d3["gashapon_list"] = []
        st_d3["minigame_list"] = [{"idx": 1, "game_id": 4, "price": 150, "mates": 0}]
        st_d3["weekend_selections"] = {
            17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80},
            20: {"sel_id": 20, "status": 1, "ps_cost": -25, "base_gold": 110, "tips_gold": 30, "total_gold": 140},
            6: {"sel_id": 6, "status": 3, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        }
        wk_d3 = lc.evaluate_weekend_and_shop(st_d3, self.strategy)
        self.assertIn("特级", wk_d3["act_ev_map"][(1, 14)]["compact"])

    # ------------------------------------------------------------------
    # 16. 商店真名对齐 + 苦味饮料扣属性/酸奶加属性 EV 校准 + 特训牛奶 40%/60% + 1152 去重
    # ------------------------------------------------------------------
    def test_16_shop_real_names_bitter_penalty_and_milk_discount(self):
        # 1) 同货架存在 1003 精力饮料++(65金+70体无副作用) 与 1201 苦味饮料(60金+80体扣10属性)：
        #    缺口 <=70 体时应优先选无副作用的精力饮料++，不盲推苦味饮料扣属性
        items_both = [
            {"id": 1201, "num": 1, "price": 60},
            {"id": 1003, "num": 1, "price": 65},
        ]
        pot = lc.find_best_stamina_potion(items_both, gold=150, cur_ps=45, ps_cap=130, target_ps=75)
        self.assertIsNotNone(pot)
        self.assertEqual(pot["id"], 1003, f"有精力饮料++可选时不应优先推扣属性的苦味饮料: {pot}")
        self.assertEqual(pot["name"], "精力饮料++")

        # 2) 仅剩苦味饮料救急时仍会正常买它救急，且 estimate_potion_stat_ev 准确反映负/正 EV
        pot_only_bitter = lc.find_best_stamina_potion(
            [{"id": 1201, "num": 1, "price": 60}], gold=100, cur_ps=35, ps_cap=130, target_ps=75
        )
        self.assertIsNotNone(pot_only_bitter)
        self.assertEqual(pot_only_bitter["id"], 1201)
        self.assertLess(pot_only_bitter["stat_ev"], 0.0)
        self.assertGreater(lc.estimate_potion_stat_ev(lc.STORE_ITEM_CATALOG[1142]), 0.0)

        # 3) 特训牛奶(40%) vs 特训牛奶+(60%) 与 器材指导书(20%) vs 器材指导书+(30%) 差异化校验
        st_milk = _make_base_state(exp_round=9, round_no=9, ps=100, gold=200)
        st_milk["store_items"] = [{"id": 1192, "num": 1, "price": 60}]
        tip_milk = lc.format_weekday_shop_tip(st_milk, scored_cmds=[])
        badge_milk = lc.extract_weekday_shop_badge(st_milk, scored_cmds=[])
        self.assertIn("特训牛奶+", tip_milk)
        self.assertIn("省60%体力", tip_milk)
        self.assertIn("特训牛奶+", badge_milk)

        scored_crit = [{"idx": 1, "name": "投射", "score": 110.0, "cmd": {"gold_count": 1, "rainbow_count": 0, "total_stat_gain": 60, "ps": -20, "fail_rate": 0}}]
        st_eb = lc.clone_state_snapshot(st_milk)
        st_eb["gold"] = 250  # R09 严守 120 金底仓（不再预扣 R10 30 金），250 金买 130 金指导书+ 仍保 120 金底仓
        eb1 = lc.eval_equip_boost_shop_advice("equip_boost_free", lc.STORE_ITEM_CATALOG[1181], 100, st_eb, scored_crit, 9, 1)
        eb2 = lc.eval_equip_boost_shop_advice("equip_boost_free", lc.STORE_ITEM_CATALOG[1182], 130, st_eb, scored_crit, 9, 1)
        self.assertTrue(eb1["recommend"] and eb2["recommend"])
        self.assertGreater(eb2["now_boost"], eb1["now_boost"])

        # 4) R25 商店含 0 金 1152(老板的赠礼+) 时只弹「🎁 0金 老板的赠礼+」，绝不再误弹「🛒 特调专属饮+」
        st_gift = _make_base_state(exp_round=25, round_no=25, ps=110, gold=150)
        st_gift["store_items"] = [{"id": 1152, "num": 1, "price": 0}]
        badge_gift = lc.extract_weekday_shop_badge(st_gift, scored_cmds=[])
        self.assertIn("0金 老板的赠礼+", badge_gift)
        self.assertNotIn("特调专属饮+", badge_gift)

        # 5) 大师课程已收录
        for mid in (1171, 1172, 1173):
            self.assertIn(mid, lc.STORE_ITEM_CATALOG)
            self.assertEqual(lc.STORE_ITEM_CATALOG[mid]["cat"], "teammate")

    def test_17_exact_blind_sunday_minigame_ev_and_hell_full_auto(self):
        """验证周日盲盒街机精确 3 选 1 分布期望（45/30/25 权重）及特级全维 gid=4 保持 100% 满额计价。"""
        st_w4 = _make_base_state(exp_round=27, round_no=20, ps=100, gold=200)
        st_w4["round_type"] = 2
        st_w4["weekend_day"] = 1
        # 过 1200 线绝对标尺下 w_1200 == 1.000，精确验证 100% 满额计价与 3 选 1 精确期望
        st_w4["props"] = {k: 1300 for k in range(101, 107)}

        # 1) 特级/地狱全维 (gid=4) 实机解锁跳过后稳定拿满全六维各 +25 (合计 +150)，不打 0.88 折
        ev_sp, name_sp, _ = lc.calc_minigame_dynamic_ev(4, 150, 0, st_w4, self.strategy)
        self.assertAlmostEqual(ev_sp, 150.0, delta=0.5)
        self.assertIn("特级", name_sp)

        # 2) 同标尺 (w_1200=1.0) 时，精确 3 选 1 期望：60*(0.45^3) + 70*(0.75^3-0.45^3) + 100*(1-0.75^3) + 3.2 = 89.6
        blind_all_under = lc.estimate_blind_sunday_minigame_ev(st_w4, self.strategy, disc_active=False)
        self.assertAlmostEqual(blind_all_under, 89.6, delta=0.2)

        # 3) 收官期冷门维 (<1200 终局过不了线) 与达标维混合时，精确 3 选 1 仍显著高于 6 维简单平均，且不虚高至“3 台全困难”
        st_mix = _make_base_state(exp_round=39, round_no=25, ps=100, gold=200)
        st_mix["props"] = {101: 1400, 102: 1400, 103: 1400, 104: 800, 105: 800, 106: 800}
        blind_mix = lc.estimate_blind_sunday_minigame_ev(st_mix, self.strategy, disc_active=True)
        naive_avg = (
            0.50 * sum(lc.calc_minigame_dynamic_ev(g, 50, 0, st_mix, self.strategy)[0] for g in (3, 9, 12, 21, 33, 36)) / 6.0
            + 0.50 * sum(lc.calc_minigame_dynamic_ev(g, 40, 0, st_mix, self.strategy)[0] for g in (2, 8, 11, 20, 32, 35)) / 6.0
            + 3.2
        )
        self.assertGreater(blind_mix, naive_avg + 8.0)
        self.assertLess(blind_mix, 175.0)

    def test_18_sunday_heavy_work_pre_potion_cap_truncation(self):
        """
        回归验证：第 2~6 周周日点完重打工即切下周一刷新商店，实操只能「先买药(受 ps_cap 截断) ➔ 再重打工(-25体)」；
        仅第 1 周 (store_persists_after_sun=True) 允许「周日先重打工(-25体) ➔ 下周一再去未刷新商店买药」。
        """
        base_sels = {
            17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80},
            20: {"sel_id": 20, "status": 1, "ps_cost": -25, "base_gold": 110, "tips_gold": 30, "total_gold": 140},
            6: {"sel_id": 6, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        }

        # 1) W2 周日 (ER=14, R12) ps=91/130 gold=107 + 苦味饮料(60金+80体-10属)：
        #    真实路径 91 -> 130(溢41) -> 105，不得按错序 91 -> 66 -> 130 虚高 +20 EV
        st_w2_sun = _make_base_state(exp_round=14, round_no=12, ps=91, gold=107)
        st_w2_sun["round_type"] = 2
        st_w2_sun["weekend_day"] = 2
        st_w2_sun["store_items"] = [{"id": 1201, "num": 1, "price": 60}]
        st_w2_sun["weekend_selections"] = dict(base_sels)
        st_w2_sun["weekend_teammates"] = {20: 1}
        wk_w2_sun = lc.evaluate_weekend_and_shop(st_w2_sun, self.strategy)
        ev_wh_w2 = wk_w2_sun["act_ev_map"][(8, 20)]["total_ev"]
        ev_rest_w2 = wk_w2_sun["act_ev_map"][(1, 14)]["total_ev"]
        # 剥离终态留金基线后，纯当回合净增量（先喝苦味溢41体再重打工终态105体）严控 < 26 EV，绝不得按错序终态 130 虚高
        self.assertLess(
            ev_wh_w2 - lc.calc_keep_gold_ev(107 - 60 + 120, st_w2_sun),
            26.0,
            f"W2 周日苦味+重打工不得按终态130虚高，实际: {wk_w2_sun['act_ev_map'][(8, 20)]}",
        )
        self.assertLess(ev_wh_w2 - ev_rest_w2, 8.0)

        # 2) W2 周日高体 + 苦味饮料：先喝药会被 130 上限截断、扣 10 属性，完全亏本，绝不推荐先买苦味饮料；
        #    ps=122 时重打工终态 97 >= safe_ps_floor+8(96)，应直接裸重打工且不含苦味饮料；
        #    ps=120 时因不再误买苦味饮料虚增终态体力，普通非急招重打工(终态95<96)会被正确拦截
        st_w2_hi = lc.clone_state_snapshot(st_w2_sun)
        st_w2_hi["ps"] = 122
        wk_w2_hi = lc.evaluate_weekend_and_shop(st_w2_hi, self.strategy)
        self.assertIn((8, 20), wk_w2_hi["act_ev_map"])
        self.assertNotIn("苦味饮料", wk_w2_hi["act_ev_map"][(8, 20)]["compact"])
        st_w2_hi_120 = lc.clone_state_snapshot(st_w2_sun)
        st_w2_hi_120["ps"] = 120
        wk_w2_hi_120 = lc.evaluate_weekend_and_shop(st_w2_hi_120, self.strategy)
        self.assertNotIn((8, 20), wk_w2_hi_120["act_ev_map"])

        # 3) W1 周日 (ER=7, R7) 商店跨周一不刷新：同样 ps=91/130 + 苦味饮料，应选择「先重打工 ➔ 下周一🛒苦味饮料」，
        #    避开 41 体溢出，因此终态体力可达 130 且重打工 EV 显著高于 W2 同条件
        st_w1_sun = lc.clone_state_snapshot(st_w2_sun)
        st_w1_sun["exp_round"] = 7
        st_w1_sun["round"] = 7
        wk_w1_sun = lc.evaluate_weekend_and_shop(st_w1_sun, self.strategy)
        wh_w1 = wk_w1_sun["act_ev_map"][(8, 20)]
        self.assertIn("下周一🛒苦味饮料", wh_w1["compact"])
        # 第 1 周虽因 R10 集训 +30 体导致高体边际略低于第 2 周，但凭「先打工➔下周一再买药」避开 41 体溢出，总 EV 仍显著高于第 2 周
        self.assertGreater(wh_w1["total_ev"], ev_wh_w2 + 5.0)

        # 4) W2 周六前瞻「周日急招重打工」：ps=120/130 抽 0 耗体扭蛋后周日仍为 120 体，
        #    周日先买苦味饮料会严重溢出，前瞻路线不得把苦味饮料硬塞进周日急招重打工
        st_w2_sat = _make_base_state(exp_round=13, round_no=11, ps=120, gold=180)
        st_w2_sat["round_type"] = 2
        st_w2_sat["weekend_day"] = 1
        st_w2_sat["store_items"] = [{"id": 1201, "num": 1, "price": 60}]
        st_w2_sat["gashapon_list"] = [{"idx": 1, "cfg_id": 114, "price": 120, "mates": 0}]
        sels_urg = dict(base_sels)
        sels_urg[20] = {"sel_id": 20, "status": 4, "ps_cost": -25, "base_gold": 220, "tips_gold": 30, "total_gold": 250}
        st_w2_sat["weekend_selections"] = sels_urg
        wk_w2_sat = lc.evaluate_weekend_and_shop(st_w2_sat, self.strategy)
        sat_gasha_compact = wk_w2_sat["act_ev_map"][(6, 17)]["compact"]
        self.assertIn("急招重打工", sat_gasha_compact)
        self.assertNotIn("苦味饮料", sat_gasha_compact)

    # ------------------------------------------------------------------
    # 19. 扭蛋 #3 (全属性增加++, +10×6=60, 无省体Buff) 不得虚高反超 #97 (延迟满足, 80金 5天后+13×6=78)
    # ------------------------------------------------------------------
    def test_19_gasha_97_strictly_beats_cid3_after_removing_fake_buff(self):
        # 场景 A：毕业硬件前期全 200 低维，绝对标尺含真实终局不过 1200 概率红利，#97 仍严格大幅胜过 #3
        st_early = _make_base_state(exp_round=6, round_no=5, ps=90, gold=180)
        st_early["props"] = {k: 200 for k in range(101, 107)}
        ev3_e, tag3_e, _ = lc.calc_gashapon_dynamic_ev(3, 100, 0, st_early, strategy=self.strategy)
        ev97_e, tag97_e, _ = lc.calc_gashapon_dynamic_ev(97, 80, 0, st_early, strategy=self.strategy)
        self.assertGreaterEqual(ev3_e, 60.0)
        self.assertGreater(ev97_e, ev3_e + 15.0)
        self.assertIn("全维+60", tag3_e)

        # 场景 B：复现 R35 周日 101=1190 其余 5 维 >=1200 的场景（全局 1200 折半下 6 维均必破 1200，回归原始点守恒：#3 ≈ 60 / #97 ≈ 78）
        st_r35 = _make_base_state(exp_round=35, round_no=22, ps=106, gold=180)
        st_r35["props"] = {101: 1190, 102: 1556, 103: 1240, 104: 1523, 105: 1306, 106: 1224}
        st_r35["prop_max"] = {k: 2000 for k in range(101, 107)}
        ev3_l, tag3_l, _ = lc.calc_gashapon_dynamic_ev(3, 100, 0, st_r35, strategy=self.strategy)
        ev97_l, tag97_l, _ = lc.calc_gashapon_dynamic_ev(97, 80, 0, st_r35, strategy=self.strategy)
        self.assertAlmostEqual(ev3_l, 60.0, delta=0.5)
        self.assertAlmostEqual(ev97_l, 78.0, delta=0.5)
        self.assertGreater(ev97_l, ev3_l + 15.0)
        self.assertIn("(实+35)", tag3_l)
        self.assertIn("(面+36)", tag97_l)

    # ------------------------------------------------------------------
    # 20. auto 队友属性权重自适应（毕业归0 / 开荒保留）& 彩扭蛋 vs 街机同属性严格同口径
    # ------------------------------------------------------------------
    def test_20_auto_teammate_weight_and_gasha_vs_minigame_parity(self):
        # 1) 毕业冲分号（prop_max 总和 >=9200）：队友属性微调自动归 0，且 W2 / W3 / W5 同为 +100 弹跳时
        #    彩扭蛋 #114 (120金) 与街机困难 #9 (100金) 毛 EV 严格相等（不再有 +4 或 +26 虚高）
        for er, rno in ((13, 8), (20, 13), (34, 21)):
            st_grad = _make_base_state(exp_round=er, round_no=rno, ps=90, gold=200)
            st_grad["props"] = {k: 500 for k in range(101, 107)}
            self.assertEqual(lc.get_teammate_stat_weight(st_grad, self.strategy), 0.0)
            ev_gasha, _, _ = lc.calc_gashapon_dynamic_ev(114, 120, 0, st_grad, strategy=self.strategy)
            ev_mg, _, _ = lc.calc_minigame_dynamic_ev(9, 100, 0, st_grad, strategy=self.strategy)
            self.assertAlmostEqual(ev_gasha, ev_mg, delta=0.1, msg=f"ER={er} 毕业态彩蛋与街机应同EV: {ev_gasha} vs {ev_mg}")

        # 2) 未通关开荒新手号（prop_max 总和 <=7800 且低属性）：队友属性权重自动为 1.0，彩扭蛋保留 +4 EV 过关微调
        st_newbie = _make_base_state(exp_round=27, round_no=18, ps=90, gold=200)
        st_newbie["props"] = {k: 450 for k in range(101, 107)}
        st_newbie["prop_max"] = {k: 1200 for k in range(101, 107)}
        self.assertEqual(lc.get_teammate_stat_weight(st_newbie, self.strategy), 1.0)
        ev_gasha_nb, _, _ = lc.calc_gashapon_dynamic_ev(114, 120, 0, st_newbie, strategy=self.strategy)
        ev_mg_nb, _, _ = lc.calc_minigame_dynamic_ev(9, 100, 0, st_newbie, strategy=self.strategy)
        self.assertAlmostEqual(ev_gasha_nb - ev_mg_nb, 4.0, delta=0.1)

    # ------------------------------------------------------------------
    # 21. 商店器材手册 (+5/+10/+15) 离散 +13 台阶校准与防空转误推
    # ------------------------------------------------------------------
    def test_21_shop_bond_manual_discrete_step_calibration(self):
        # 1) 典型开局 (25/40/40/38 + 哨子 0)：+5 全员省 0 训应被跳过；+10 省 4 训在手里仅 135 金(买完跌破 120 金底仓)时暂缓，余钱充足(225金)或已买#82笔记时应为必买
        st_r01 = _make_base_state(exp_round=1, round_no=1, ps=130, gold=135)
        st_r01["supactor_trammel"] = {11004: 0, 32003: 25, 16004: 40, 35002: 40, 31001: 38}
        st_r01["store_items"] = [
            {"id": 1113, "price": 80, "num": 1},
            {"id": 1111, "price": 100, "num": 1},
        ]
        b5 = lc.calc_shop_bond_item_ev(1113, 80, st_r01, strategy=self.strategy)
        b10 = lc.calc_shop_bond_item_ev(1111, 100, st_r01, strategy=self.strategy)
        self.assertEqual(b5["saved_clicks"], 0)
        # 40+5=45 可提前 1 训跨 70 金爆但仍亏本 (net_ev < 0)，绝不推荐买
        self.assertLess(b5["ev"], 40.0)
        self.assertEqual(b10["saved_clicks"], 4)
        self.assertGreater(b10["ev"], 90.0)

        adv5 = lc.eval_shop_bond_buy_advice(1113, 80, st_r01, strategy=self.strategy)
        adv10_tight = lc.eval_shop_bond_buy_advice(1111, 100, st_r01, strategy=self.strategy)
        self.assertFalse(adv5["recommend"])
        self.assertFalse(adv10_tight["recommend"], "第1周仅135金买100金手册会跌破120金底仓，必须暂缓")

        st_r01_rich = dict(st_r01)
        st_r01_rich["gold"] = 225
        adv10 = lc.eval_shop_bond_buy_advice(1111, 100, st_r01_rich, strategy=self.strategy)
        self.assertTrue(adv10["recommend"])
        self.assertEqual(adv10["level"], "必买")

        # 仅有 1113 时，平日/HUD/顶栏均不该弹出推荐
        st_only5 = dict(st_r01_rich)
        st_only5["store_items"] = [{"id": 1113, "price": 80, "num": 1}]
        self.assertNotIn("器材手册", lc.format_weekday_shop_tip(st_only5, []))
        self.assertFalse(any("器材手册" in line for line in lc.format_weekday_hud_tips(st_only5, [])))

        # 2) 真卡线神局 (95/82/69)：+5 实省 3 训，且 200 金买 80 金仍稳保 120 金底仓，应精准触发推荐
        st_clutch = _make_base_state(exp_round=10, round_no=7, ps=100, gold=200)
        st_clutch["supactor_trammel"] = {11004: 50, 32003: 95, 16004: 82, 35002: 69, 31001: 40}
        adv5_clutch = lc.eval_shop_bond_buy_advice(1113, 80, st_clutch, strategy=self.strategy)
        self.assertEqual(adv5_clutch["b_info"]["saved_clicks"], 3)
        self.assertTrue(adv5_clutch["recommend"])
        self.assertIn(adv5_clutch["level"], ("推荐", "必买"))

        # 3) 单哨跨 70 但 4 张暴击卡已全满：80 金换 ~10 EV 亏本，严禁绕过性价比强推
        st_w_only = _make_base_state(exp_round=10, round_no=7, ps=100, gold=180)
        st_w_only["supactor_trammel"] = {11004: 65, 32003: 100, 16004: 100, 35002: 100, 31001: 100}
        adv_w_only = lc.eval_shop_bond_buy_advice(1113, 80, st_w_only, strategy=self.strategy)
        self.assertIn("哨➔70", adv_w_only["b_info"]["tag"])
        self.assertFalse(adv_w_only["recommend"])

        # 4) 650 金任务未达标期间，平日自动暂缓推荐手册
        st_gt = dict(st_r01)
        st_gt["active_gold_task"] = {"status": 1, "target": 650, "deadline_round": 31}
        self.assertFalse(lc.eval_shop_bond_buy_advice(1111, 100, st_gt, strategy=self.strategy)["recommend"])

    # ------------------------------------------------------------------
    # 22. 周日划船特活取消穷鬼惩罚双标豁免 + 已买 #82 笔记彩蛋自动解除 120 金底仓
    # ------------------------------------------------------------------
    def test_22_sunday_boating_no_double_standard_and_note_egg_bought(self):
        # 1) 实机复现：W3 周日(海滩前夕 ER=21) 残血 ps=38/130、gold=42、哨子事件已弹完、划船特活(status=3) + 野餐/划船各 1 队友
        #    无论本局是否已买 #82 笔记彩蛋，外出野餐(+90体➔128)都必须稳赢划船特活(+30体➔68) 且两者分差一致（无穷鬼双标豁免）
        base_sels = {
            17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80},
            20: {"sel_id": 20, "status": 1, "ps_cost": -25, "base_gold": 110, "tips_gold": 30, "total_gold": 140},
            6: {"sel_id": 6, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            13: {"sel_id": 13, "status": 3, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        }
        st_w3_sun = _make_base_state(exp_round=21, round_no=21, ps=38, gold=42)
        st_w3_sun["round_type"] = 2
        st_w3_sun["weekend_day"] = 2
        st_w3_sun["fired_70"] = True
        st_w3_sun["fired_71"] = True
        st_w3_sun["props"] = {101: 1160, 102: 1269, 103: 855, 104: 1255, 105: 841, 106: 927}
        st_w3_sun["weekend_selections"] = dict(base_sels)
        st_w3_sun["weekend_teammates"] = {14: 1, 13: 1, 19: 1, 20: 1}

        diffs_by_bought = {}
        for bought in (False, True):
            st_case = lc.clone_state_snapshot(st_w3_sun)
            st_case["note_egg_bought"] = bought
            wk = lc.evaluate_weekend_and_shop(st_case, self.strategy)
            ev_rest = wk["act_ev_map"][(1, 14)]["total_ev"]
            ev_out = wk["act_ev_map"][(1, 13)]["total_ev"]
            diffs_by_bought[bought] = round(ev_rest - ev_out, 2)
            self.assertEqual(wk["best_act"], (1, 14), f"note_egg_bought={bought} 时 38 体进海滩必须首选野餐，实际: {wk['headline']}")
            self.assertGreater(ev_rest - ev_out, 5.0, f"note_egg_bought={bought} 时野餐应稳压划船特活: {ev_rest} vs {ev_out}")
        # 未买 #82 时，划船特活结束仅 68 体 + 42 金进海滩会被下周刚性药费进一步挤穿 120 金底仓，
        # 因此野餐相对划船的领先优势应 >= 已买 #82 时（彻底杜绝旧版只罚野餐、豁免划船的倒挂双标）
        self.assertGreaterEqual(diffs_by_bought[False], diffs_by_bought[True] - 0.2)

        # 2) 已买 #82 后：解除 120 金刚需斜率与周日盲盒彩蛋笔记溢价，且周日低金不打工不再倒扣 -16.0
        st_unbought = lc.clone_state_snapshot(st_w3_sun)
        st_unbought["note_egg_bought"] = False
        st_bought = lc.clone_state_snapshot(st_w3_sun)
        st_bought["note_egg_bought"] = True
        self.assertLess(lc.calc_keep_gold_ev(120, st_bought), lc.calc_keep_gold_ev(120, st_unbought) - 15.0)
        self.assertLess(
            lc.calc_sunday_blind_gasha_ev(120, st_bought)["tier4_ev"],
            lc.calc_sunday_blind_gasha_ev(120, st_unbought)["tier4_ev"] - 20.0,
        )
        # W2 周日 50 金（原本刚好踩中 <50 的 120 金防踏空线）在已买笔记后留钱斜率明显下降
        st_w2_nb = _make_base_state(exp_round=14, round_no=12, ps=100, gold=40)
        st_w2_b = lc.clone_state_snapshot(st_w2_nb)
        st_w2_b["note_egg_bought"] = True
        self.assertLess(lc.calc_keep_gold_ev(50, st_w2_b), lc.calc_keep_gold_ev(50, st_w2_nb) - 8.0)

        # 3) 日志状态机自动识别 pending_team_building_list = { {cfg_id = 82} }，且跨新局(experience_round=1)自动清零
        st_tok = lc.make_initial_state()
        self.assertFalse(st_tok["note_egg_bought"])
        lc.update_state_from_token(st_tok, "experience_round = 7\npending_team_building_list = { {cfg_id = 82} }")
        self.assertTrue(st_tok["note_egg_bought"])
        lc.update_state_from_token(st_tok, "experience_round = 1")
        self.assertFalse(st_tok["note_egg_bought"])

        # 4) 划船特活单次 +40 属性在 1180 处应按单次跨 1200 折半(实 +30)，不得按 2*(+20)=+40 虚高
        st_1180 = lc.clone_state_snapshot(st_w3_sun)
        st_1180["props"] = {k: 1180 for k in range(101, 107)}
        st_1180["weekend_teammates"] = {}
        wk_1180 = lc.evaluate_weekend_and_shop(st_1180, self.strategy)
        self.assertIn("实+30", wk_1180["act_ev_map"][(1, 13)]["compact"])

    # ------------------------------------------------------------------
    # 23. 第 1 周 120 金底仓护金 + 周六加训禁买牛奶 + 望月/克拉丽丝官方表精确阈值
    # ------------------------------------------------------------------
    def test_23_w1_120_gold_reserve_and_exact_talent_thresholds(self):
        # 1) 第 1 周 R01/R02 手里 120 金，商店有特训牛奶+(60金) / 同心护符(100金)：买完会跌破 120 金底仓，三处出口均不得喊买
        for er in (1, 2, 4):
            st_w1 = _make_base_state(exp_round=er, round_no=er, ps=120, gold=120)
            st_w1["teammate_char_ids"] = [1007, 1012, 1013, 1030]
            st_w1["store_items"] = [
                {"id": 1192, "num": 1, "price": 60},
                {"id": 21010, "num": 1, "price": 100},
            ]
            self.assertEqual(lc.get_weekday_gold_reserve(st_w1)[0], 120)
            self.assertEqual(lc.extract_weekday_shop_badge(st_w1, []), "")
            self.assertNotIn("特训牛奶", lc.format_weekday_shop_tip(st_w1, []))
            self.assertFalse(any("特训牛奶" in x for x in lc.format_weekday_hud_tips(st_w1, [])))

        # 2) 第 1 周 R03 事件加钱到 200 金：买 60 金特训牛奶+ 后仍余 140 >= 120，正常推荐特训牛奶+
        st_w1_rich = _make_base_state(exp_round=3, round_no=3, ps=106, gold=200)
        st_w1_rich["teammate_char_ids"] = [1007, 1012, 1013, 1030]
        st_w1_rich["store_items"] = [{"id": 1192, "num": 1, "price": 60}]
        self.assertIn("特训牛奶+", lc.extract_weekday_shop_badge(st_w1_rich, []))

        # 3) 第 1 周 R06 周六百目鬼加训（即便有 200 金）严禁推荐多日 Buff（特训牛奶+）
        st_sat = _make_base_state(exp_round=6, round_no=6, ps=70, gold=200)
        st_sat["teammate_char_ids"] = [1007, 1012, 1013, 1030]
        st_sat["store_items"] = [{"id": 1192, "num": 1, "price": 60}, {"id": 1001, "num": 1, "price": 30}]
        self.assertEqual(lc.extract_weekday_shop_badge(st_sat, []), "")

        # 4) count_training_days_in_window 正确计入第 1 周周一 (R01) 与海边合宿周一 (R22)，且 R22 商店有特训牛奶+ 且钱足时三处出口必提示
        self.assertEqual(lc.count_training_days_in_window(1, 4, has_sat_train=False), 4)
        self.assertGreaterEqual(lc.count_training_days_in_window(22, 4, has_sat_train=False), 3)
        st_beach_mon = _make_base_state(exp_round=22, round_no=14, ps=111, gold=252)
        st_beach_mon["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        st_beach_mon["store_items"] = [{"id": 1192, "num": 1, "price": 60}]
        self.assertIn("特训牛奶+", lc.extract_weekday_shop_badge(st_beach_mon, []))
        self.assertIn("特训牛奶+", lc.format_weekday_shop_tip(st_beach_mon, scored_cmds=[], strategy=self.strategy))
        self.assertTrue(any("特训牛奶+" in x for x in lc.format_weekday_hud_tips(st_beach_mon, [])))

        # 5) 望月(1012) & 克拉丽丝(1009) Lv1..Lv7 官方 characters.json 精确查表核验
        expected_1012 = {1: 65, 2: 63, 3: 60, 4: 59, 5: 57, 6: 56, 7: 55}
        for lv, exp_th in expected_1012.items():
            s = _make_base_state()
            s["teammate_char_ids"] = [1012]
            s["char_talents"] = {1012: {101201: lv}}
            self.assertEqual(lc.get_lineup_ps_threshold(s)[0], exp_th, f"望月 Lv{lv} 阈值应为 {exp_th}")

        expected_1009 = {1: 60, 2: 58, 3: 55, 4: 53, 5: 50, 6: 47, 7: 45}
        for lv, exp_th in expected_1009.items():
            s = _make_base_state()
            s["teammate_char_ids"] = [1009]
            s["char_talents"] = {1009: {100901: lv}}
            self.assertEqual(lc.get_lineup_ps_threshold(s)[0], exp_th, f"克拉丽丝 Lv{lv} 阈值应为 {exp_th}")

    # ------------------------------------------------------------------
    # 26. 熟练度扭蛋 (#25/#26/#27/#99/#100) v0.14.2 实机校准防回退守卫
    # ------------------------------------------------------------------
    def test_26_trammel_gasha_v0142_empirical_calibration(self):
        # 1) #99/#100 目录描述与估价均不得含虚构的「全训主属性+2」
        self.assertNotIn("主属性+2", lc.GASHAPON_CFG_NOTES[99]["tag"])
        self.assertNotIn("主属性+2", lc.GASHAPON_CFG_NOTES[100]["tag"])

        # 2) W1 周六：#27/#100 强但严禁反超 120 金 #82 笔记彩蛋，且 #100 严格小于 2*#99（无放回竞争递减）
        st_w1 = _make_base_state(exp_round=6, round_no=6, ps=90, gold=200)
        st_w1["round_type"] = 2
        st_w1["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        st_w1["supactor_trammel"] = {11002: 20, 32003: 25, 16002: 35, 16003: 20, 11004: 0}
        st_w1["note_stat_sum"] = 195
        st_w1["note_cap_sum"] = 200
        ev82_w1, _, _ = lc.calc_gashapon_dynamic_ev(82, 120, 0, st_w1, strategy=self.strategy)
        ev100_w1, _, _ = lc.calc_gashapon_dynamic_ev(100, 100, 0, st_w1, strategy=self.strategy)
        ev99_w1, _, _ = lc.calc_gashapon_dynamic_ev(99, 80, 0, st_w1, strategy=self.strategy)
        ev27_w1, _, _ = lc.calc_gashapon_dynamic_ev(27, 100, 0, st_w1, strategy=self.strategy)
        self.assertLess(ev100_w1, ev82_w1, f"W1 #100 不应反超 #82 笔记彩蛋: {ev100_w1} vs {ev82_w1}")
        self.assertLess(ev27_w1, ev82_w1, f"W1 #27 不应反超 #82 笔记彩蛋: {ev27_w1} vs {ev82_w1}")
        self.assertLess(ev100_w1, 2.0 * ev99_w1, f"#100 应体现双卡并发递减: {ev100_w1} vs 2*{ev99_w1}")
        self.assertTrue(140.0 <= ev100_w1 <= 220.0, f"W1 #100 应在实机区间 [140,220]: {ev100_w1}")
        self.assertTrue(150.0 <= ev27_w1 <= 225.0, f"W1 #27 应在实机区间 [150,225]: {ev27_w1}")

        # 3) W2 周日 2 已满实盘局面 [100,100,74,59,65哨]：#99 应回落至 ~30 EV（杜绝旧版 122 EV 虚高）
        st_w2_2m = _make_base_state(exp_round=14, round_no=10, ps=90, gold=200)
        st_w2_2m["round_type"] = 2
        st_w2_2m["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        st_w2_2m["supactor_trammel"] = {11002: 100, 32003: 100, 16002: 74, 16003: 59, 11004: 65}
        ev99_2m, _, _ = lc.calc_gashapon_dynamic_ev(99, 80, 0, st_w2_2m, strategy=self.strategy)
        ev100_2m, _, _ = lc.calc_gashapon_dynamic_ev(100, 100, 0, st_w2_2m, strategy=self.strategy)
        self.assertTrue(20.0 <= ev99_2m <= 48.0, f"W2 已有2满时 #99 应在 [20,48]: {ev99_2m}")
        self.assertTrue(45.0 <= ev100_2m <= 85.0, f"W2 已有2满时 #100 应在 [45,85]: {ev100_2m}")

        # 4) W3 周六全队已进金爆区 [72,77,87,59,65哨]：#27 必须明显低于 W1（消除旧版 W3 340 > W1 245 倒挂）
        st_w3 = _make_base_state(exp_round=20, round_no=14, ps=90, gold=200)
        st_w3["round_type"] = 2
        st_w3["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        st_w3["supactor_trammel"] = {11002: 72, 32003: 77, 16002: 87, 16003: 59, 11004: 65}
        ev27_w3, _, _ = lc.calc_gashapon_dynamic_ev(27, 100, 0, st_w3, strategy=self.strategy)
        self.assertLess(ev27_w3, ev27_w1, f"W3 #27 不应反超 W1: {ev27_w3} vs {ev27_w1}")
        self.assertTrue(80.0 <= ev27_w3 <= 140.0, f"W3 全队70+时 #27 应在 [80,140]: {ev27_w3}")

    # ------------------------------------------------------------------
    # 27. 2星百目鬼周末任意日(周六/周日)加训联合 DP 与周日实机解析回归
    # ------------------------------------------------------------------
    def test_27_doumeki_star2_sunday_train_strategy(self):
        def _mk_wt_cmds(base_main=30, base_sub=12, teammates_on_btn1=None, crit_on_btn1=False):
            cmds = []
            for idx in range(1, 7):
                m_sid, s_sid = lc.FACILITY_STAT_TOPOLOGY[idx]
                m_val = base_main + (25 if (idx == 1 and crit_on_btn1) else 0)
                s_val = base_sub + (10 if (idx == 1 and crit_on_btn1) else 0)
                mates = list(teammates_on_btn1 or []) if idx == 1 else []
                sup_cards = [{"card_id": 11002, "val": 2 if (idx == 1 and crit_on_btn1) else 0}] if idx == 1 else []
                cmds.append(_make_cmd(
                    idx,
                    {m_sid: m_val, s_sid: s_val},
                    ps=4 if idx == 6 else -5,
                    mate_ids=mates,
                    mate_count=len(mates),
                    is_manager=(idx == 1 and crit_on_btn1),
                    sup_cards=sup_cards,
                    sup_count=len(sup_cards),
                    gold_count=1 if (idx == 1 and crit_on_btn1) else 0,
                ))
            return cmds

        base_sels = {
            19: {"ps_cost": 0, "status": 1, "base_gold": 70, "tips_gold": 0},
            20: {"ps_cost": -25, "status": 1, "base_gold": 120, "tips_gold": 0},
            14: {"ps_cost": 70, "status": 1, "base_gold": 0, "tips_gold": 0},
            13: {"ps_cost": 30, "status": 1, "base_gold": 0, "tips_gold": 0},
            17: {"ps_cost": 0, "status": 1, "base_gold": 0, "tips_gold": 0},
            6: {"ps_cost": 0, "status": 1, "base_gold": 0, "tips_gold": 0},
        }

        # 1) 星级门槛：1星百目鬼不解锁周日留训，2星百目鬼(10132)解锁
        st_star1 = _make_base_state(exp_round=13, round_no=9, ps=90, gold=180)
        st_star1["round_type"] = 2
        st_star1["weekend_day"] = 1
        st_star1["weekend_train"] = True
        st_star1["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        st_star1["char_talents"] = {1013: {10131: 1}}
        st_star1["weekend_selections"] = dict(base_sels)
        st_star1["gashapon_list"] = [
            {"idx": 1, "cfg_id": 82, "price": 120, "mates": 1},
            {"idx": 2, "cfg_id": 11, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 12, "price": 60, "mates": 0},
        ]
        st_star1["weekend_train_cmds"] = _mk_wt_cmds(base_main=40, base_sub=16, teammates_on_btn1=[1007])
        self.assertFalse(lc.has_doumeki_star2(st_star1))
        wk_s1 = lc.evaluate_weekend_and_shop(st_star1, self.strategy)
        self.assertNotIn("留待周日加训", wk_s1["headline"])

        # 2) 场景1：周六限时 #82 彩蛋笔记 + 普通加训面板 ➔ 2星百目鬼首选『①周六 抽#82 ➔ ②周日 留待周日加训』
        st_star2 = lc.clone_state_snapshot(st_star1)
        st_star2["char_talents"] = {1013: {10131: 1, 10132: 1}}
        self.assertTrue(lc.has_doumeki_star2(st_star2))
        wk_s2_note = lc.evaluate_weekend_and_shop(st_star2, self.strategy)
        self.assertEqual(wk_s2_note["best_act"], (6, 17), f"2星百目鬼遇周六#82应先抽蛋再周日加训，实际: {wk_s2_note['headline']}")
        self.assertIn("留待周日加训", wk_s2_note["headline"])

        # 3) 场景2：周六烂训练池(全白圈低分) + 轻度打工 ➔ 2星百目鬼选择周六先外出、周日重刷加训
        st_bad_pool = lc.clone_state_snapshot(st_star2)
        st_bad_pool["gold"] = 80
        st_bad_pool["gashapon_list"] = [
            {"idx": 1, "cfg_id": 11, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 12, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 13, "price": 60, "mates": 0},
        ]
        st_bad_pool["weekend_train_cmds"] = _mk_wt_cmds(base_main=22, base_sub=8, teammates_on_btn1=[])
        wk_bad = lc.evaluate_weekend_and_shop(st_bad_pool, self.strategy)
        self.assertNotEqual(wk_bad["best_act"][0], 0, f"周六极烂训练池应先外出留待周日重刷加训，实际: {wk_bad['headline']}")
        self.assertIn("留待周日加训", wk_bad["headline"])

        # 4) 场景3：周六大爆训练池(4人+经理+金爆) + 无神蛋 ➔ 2星百目鬼坚定周六立刻加训
        st_boom = lc.clone_state_snapshot(st_bad_pool)
        st_boom["weekend_train_cmds"] = _mk_wt_cmds(
            base_main=55, base_sub=24, teammates_on_btn1=[1007, 1012, 1013, 1046], crit_on_btn1=True
        )
        wk_boom = lc.evaluate_weekend_and_shop(st_boom, self.strategy)
        self.assertEqual(wk_boom["best_act"][0], 0, f"周六大爆面板必须立刻周六加训，实际: {wk_boom['headline']}")

        # 5) 多日训练 Buff 周六到期时，周日盲盒加训期望自动扣减
        st_buff_exp = lc.clone_state_snapshot(st_star2)
        st_buff_exp["active_states"] = {337, 420}
        st_buff_exp["state_rounds"] = {337: 1, 420: 1}
        dist_no_buff = lc.estimate_sunday_blind_train_dist(st_star2, 2, 90)
        dist_exp_buff = lc.estimate_sunday_blind_train_dist(st_buff_exp, 2, 90)
        self.assertGreater(dist_exp_buff["buff_expire_pen"], 30.0)
        self.assertLess(dist_exp_buff["mean_ev"], dist_no_buff["mean_ev"] - 30.0)

        # 6) 周日实机日志解析不误清空 weekend_train，且从开局效果表同项 effect_cfg_id=1013002 自动识别 2 星百目鬼（防跨项串台与 0★ 过渡包误判）
        st_cross = lc.make_initial_state()
        st_cross["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        lc.update_state_from_token(
            st_cross,
            "[1] = { effect_cfg_id = 100430, source_data = {source_id = 1099, source_type = 3} },\n"
            "[2] = { effect_cfg_id = 100421, source_data = {source_id = 1013, source_type = 3} }",
        )
        self.assertFalse(lc.has_doumeki_star2(st_cross), "非 1013 来源的 100430 不得跨项误判为 2 星百目鬼")
        st_cross["weekend_day"] = 2
        st_cross["weekend_train"] = True
        self.assertFalse(lc.has_doumeki_star2(st_cross), "0★/1★ 跨周日过渡帧不得误判为 2 星百目鬼")

        st_tok = lc.make_initial_state()
        st_tok["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        lc.update_state_from_token(
            st_tok,
            "effect_cfg_id = 1013002, effect_unique_id = 990659995432832, is_set = true, source_data = {source_id = 1013,source_type = 3}",
        )
        self.assertTrue(lc.has_doumeki_star2(st_tok), "应从实机 EDU_MODEL 效果表 1013002 自动识别 2 星百目鬼")
        lc.update_state_from_token(st_tok, "experience_round = 13\nround_type = 2\nweekend_train = true")
        self.assertEqual(st_tok["weekend_day"], 1)
        self.assertTrue(st_tok["weekend_train"])
        # 周六选了外出进入周日(ER=14)，服务端同包下发 weekend_train = true
        lc.update_state_from_token(st_tok, "experience_round = 14\nround_type = 2\nweekend_train = true")
        self.assertEqual(st_tok["weekend_day"], 2)
        self.assertTrue(st_tok["weekend_train"])

        st_sun = lc.clone_state_snapshot(st_star2)
        st_sun["exp_round"] = 14
        st_sun["weekend_day"] = 2
        st_sun["weekend_train"] = True
        st_sun["ps"] = 70
        st_sun["gold"] = 100
        st_sun["store_items"] = [{"id": 1002, "num": 1, "price": 50}]  # 精力饮料+ (+45体)
        st_sun["gashapon_list"] = [
            {"idx": 1, "cfg_id": 11, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 12, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 13, "price": 60, "mates": 0},
        ]
        st_sun["weekend_train_cmds"] = _mk_wt_cmds(base_main=45, base_sub=18, teammates_on_btn1=[1007, 1012])
        wk_sun = lc.evaluate_weekend_and_shop(st_sun, self.strategy)
        self.assertTrue(wk_sun["has_weekend_train"])
        self.assertIn("周日(2/2·可加训)", wk_sun["day_tag"])
        self.assertEqual(wk_sun["best_act"][0], 0, f"常规周日好面板应首选周日加训，实际: {wk_sun['headline']}")
        self.assertIn("周日加训", wk_sun["headline"])
        self.assertTrue(any(b["id"] == 1002 for b in wk_sun["recommended_shop_buys"]), "周日加训应自动搭配买药补体进下周")

    # ------------------------------------------------------------------
    # 26b. 全局 1200 折半与终局路径无关定理（2026-12-02 64/64 实机日志纠偏回归）
    # ------------------------------------------------------------------
    def test_26b_global_1200_path_independence_and_w5_sun_regression(self):
        # 1) 复现 2026-12-02 第 5 周周日实机局：弹跳 1100（终局必破 1200）vs 防守 1391（已过 1200）
        #    🌈防守+100彩蛋 (120金) 终局净增 +50 Rank，必须大幅胜过 🟣弹跳+48·👥1 (80金，终局仅净增 +24+队友)
        st_w5 = _make_base_state(exp_round=35, round_no=22, ps=85, gold=302)
        st_w5["ps_max"] = 140
        st_w5["round_type"] = 2
        st_w5["weekend_day"] = 2
        st_w5["props"] = {101: 1382, 102: 1100, 103: 1391, 104: 1238, 105: 967, 106: 1197}
        st_w5["prop_max"] = {101: 2474, 102: 1745, 103: 1750, 104: 1640, 105: 1745, 106: 1670}
        st_w5["focus_levels"] = {1: 2, 2: 3, 3: 2, 4: 2, 5: 1, 6: 2}
        st_w5["gashapon_list"] = [
            {"idx": 1, "cfg_id": 11, "price": 80, "mates": 1},   # 🟣弹跳+48 · 👥1
            {"idx": 2, "cfg_id": 115, "price": 120, "mates": 0}, # 🌈防守+100彩蛋
            {"idx": 3, "cfg_id": 54, "price": 100, "mates": 0},  # 📈3号防守Lv+3&+40
        ]
        st_w5["weekend_selections"] = {
            17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80},
            20: {"sel_id": 20, "status": 1, "ps_cost": -25, "base_gold": 110, "tips_gold": 30, "total_gold": 140},
        }
        wk_w5 = lc.evaluate_weekend_and_shop(st_w5, self.strategy)
        by_cid = {g["cfg_id"]: g for g in wk_w5["scored_gashapon"]}
        self.assertGreater(by_cid[115]["ev"], by_cid[11]["ev"] + 25.0, f"防守+100彩蛋毛EV应大幅领先弹跳+48: {by_cid}")
        self.assertGreater(by_cid[115]["net_ev"], by_cid[11]["net_ev"] + 20.0, f"防守+100彩蛋净EV应大幅领先弹跳+48: {by_cid}")
        self.assertEqual(wk_w5["scored_gashapon"][0]["cfg_id"], 115)

        # 2) R48 毕业前清仓 (rem_trains=0)：后续已无训练缓冲，<1200 维应严格享受 2.0x 终局分红利
        props_r48 = {101: 1500, 102: 1100, 103: 1500, 104: 1500, 105: 1500, 106: 1500}
        pmax_r48 = {k: 1800 for k in range(101, 107)}
        ev_under, rg_under = lc.calc_stat_gain_ev(102, 40, props_r48, pmax_r48, self.strategy, rem_trains=0)
        ev_over, rg_over = lc.calc_stat_gain_ev(103, 40, props_r48, pmax_r48, self.strategy, rem_trains=0)
        self.assertEqual(rg_under, 40)
        self.assertEqual(rg_over, 20)
        self.assertAlmostEqual(ev_under / ev_over, 2.0, delta=0.05)

        # 3) 上限硬截断按折半前原始容量计算：1720/1750 仅剩 30 面板空间 = 60 原始容量，+100 原始点应截断为 60 有效原始点
        props_cap = {101: 1500, 102: 1500, 103: 1720, 104: 1500, 105: 1500, 106: 1500}
        pmax_cap = {k: 1750 for k in range(101, 107)}
        self.assertEqual(lc.calc_raw_cap_headroom(1720, 1750), 60)
        ev_cap, rg_cap = lc.calc_stat_gain_ev(103, 100, props_cap, pmax_cap, self.strategy, rem_trains=0)
        self.assertEqual(rg_cap, 30)
        self.assertAlmostEqual(ev_cap, 60.0, delta=0.2)

        # 4) 第 6 周末冷门维（935 < 1200，剩 1 训终局真过不了 1200）在平日训练中也应自动获得约 2 倍终局收益倾斜
        st_late_cold = _make_base_state(exp_round=40, round_no=31, ps=68, gold=200)
        st_late_cold["props"] = {101: 1796, 102: 1300, 103: 1300, 104: 1022, 105: 1564, 106: 935}
        st_late_cold["prop_max"] = {101: 2304, 102: 1745, 103: 1670, 104: 1640, 105: 2285, 106: 1670}
        w_cold = lc.calc_1200_marginal_weight(106, st_late_cold["props"], st_late_cold["prop_max"], rem_trains=1)
        w_hot = lc.calc_1200_marginal_weight(101, st_late_cold["props"], st_late_cold["prop_max"], rem_trains=1)
        self.assertGreater(w_cold / w_hot, 1.85)

    # ------------------------------------------------------------------
    # 28. #107 破限满体蛋分段复利 + W4/W6 V_ps 实盘校准回归 (2026-12-03)
    # ------------------------------------------------------------------
    def test_28_gasha_107_cap_bonus_and_vps_calibration(self):
        # 1) 阵容感知：W1(R07) ps=95 下，望月(1012)+百目鬼(1013) 阵容给 #107 的 EV 应明显高于无望月无百目鬼阵容
        def _make_wk_state(exp_r, rnd, ps, gold=200, mates=None, store=None, gashas=None):
            return _fx_make_wk_state(
                exp_round=exp_r,
                round_no=rnd,
                ps=ps,
                gold=gold,
                weekend_day=2,
                store_items=store,
                gashapon_list=gashas if gashas is not None else [{"idx": 1, "cfg_id": 107, "price": 100, "mates": 0}],
                prop_val=900,
                prop_max_val=1800,
                focus_level=1,
                train_count=0,
                train_up_need=3,
                selections={
                    17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
                    13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
                    14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
                    19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80},
                },
                main_char_id=1016,
                teammate_char_ids=mates if mates is not None else [1046, 1013, 1007, 1012],
                char_talents={1012: {101201: 7, 10122: 1}},
            )

        wk_w1_mo_dm = lc.evaluate_weekend_and_shop(_make_wk_state(7, 5, 95, mates=[1046, 1013, 1007, 1012]), self.strategy)
        wk_w1_plain = lc.evaluate_weekend_and_shop(_make_wk_state(7, 5, 95, mates=[1046, 1030, 1007, 1020]), self.strategy)
        ev_w1_mo_dm = wk_w1_mo_dm["scored_gashapon"][0]["ev"]
        ev_w1_plain = wk_w1_plain["scored_gashapon"][0]["ev"]
        self.assertGreater(ev_w1_mo_dm, ev_w1_plain + 10.0, f"望月+百目鬼应放大 #107 破限与留体价值: {ev_w1_mo_dm} vs {ev_w1_plain}")
        self.assertGreaterEqual(ev_w1_mo_dm, 60.0)

        # 2) W6(R42) 末周前天花板收紧：ps=96 时（超过决赛2训满需），#107(0队友) 严格归零且不推荐买纯精力药水
        st_w6_hi = _make_wk_state(
            42, 26, 96, gold=180,
            store=[{"id": 1001, "price": 45, "num": 1}],
            gashas=[
                {"idx": 1, "cfg_id": 107, "price": 100, "mates": 0},
                {"idx": 2, "cfg_id": 11, "price": 80, "mates": 0},  # 🟣弹跳+48
            ],
        )
        wk_w6_hi = lc.evaluate_weekend_and_shop(st_w6_hi, self.strategy)
        by_cid_w6 = {g["cfg_id"]: g for g in wk_w6_hi["scored_gashapon"]}
        self.assertEqual(by_cid_w6[107]["ev"], 0.0, f"W6 高体(ps=96) #107 应严格归 0 EV，避免 max(10) 兜底: {by_cid_w6[107]}")
        self.assertEqual(wk_w6_hi["scored_gashapon"][0]["cfg_id"], 11)
        self.assertFalse(
            any(b["id"] == 1001 for b in wk_w6_hi["recommended_shop_buys"]),
            f"W6 ps=96 超过决赛2训满需，严禁推荐买纯精力药: {wk_w6_hi['recommended_shop_buys']}",
        )

        # 3) W6(R42) 真低体 (ps=55) + 常规属性扭蛋时，仍应正常推荐买精力药水保决赛 2 训 0% 失败
        st_w6_lo = _make_wk_state(
            42, 26, 55, gold=180,
            store=[{"id": 1001, "price": 45, "num": 1}],
            gashas=[{"idx": 1, "cfg_id": 11, "price": 80, "mates": 0}],
        )
        wk_w6_lo = lc.evaluate_weekend_and_shop(st_w6_lo, self.strategy)
        self.assertTrue(
            any(b["id"] == 1001 for b in wk_w6_lo["recommended_shop_buys"]),
            f"W6 低体(ps=55) 应正常推荐买精力药补体: {wk_w6_lo['recommended_shop_buys']}",
        )

        # 4) W4(R28) 破限 130->140 延展校验：ps=130 时 #107 的当场 +10 体应按 s_mid=1.10(共11.0) + cap10(~12.2) 计价，显著高于旧截断尾段
        wk_w4_full = lc.evaluate_weekend_and_shop(_make_wk_state(28, 18, 130, mates=[1046, 1013, 1007, 1012]), self.strategy)
        ev_w4_130 = wk_w4_full["scored_gashapon"][0]["ev"]
        self.assertGreaterEqual(ev_w4_130, 22.0, f"W4 ps=130 吃 #107 破限到 140 应完整计入 130->140 高位价值: {ev_w4_130}")

    # ------------------------------------------------------------------
    # 29. PR #17 吸收：本局见过 #82 笔记彩蛋即全面取消留金倾向 + 5 档精确拆分 #82 期权价值
    # ------------------------------------------------------------------
    def test_29_note_egg_seen_disables_reserve_and_jensen_option_split(self):
        # 1) 日志解析：扭蛋池出现 #82（即便未买下，note_egg_bought=False）即置位 note_egg_seen=True；新局清零
        st_tok = lc.make_initial_state()
        self.assertFalse(st_tok["note_egg_seen"])
        self.assertFalse(lc.is_note_egg_exhausted(st_tok))
        lc.update_state_from_token(
            st_tok,
            "experience_round = 13\nround_type = 2\n"
            "team_building_list = { "
            "[1] = { price = { [1] = {key = 1, value = 120} }, team_building_cfg_id = 82, teammate_data_list = {} }, "
            "[2] = { price = { [1] = {key = 1, value = 60} }, team_building_cfg_id = 11, teammate_data_list = {} } "
            "}, team_building_refresh_cnt = 0",
        )
        self.assertTrue(st_tok["note_egg_seen"])
        self.assertFalse(st_tok["note_egg_bought"])
        self.assertTrue(lc.is_note_egg_exhausted(st_tok))
        # 新开一局(experience_round=1)与 cs_start_education 均自动清零
        lc.update_state_from_token(st_tok, "experience_round = 1")
        self.assertFalse(st_tok["note_egg_seen"])
        self.assertFalse(lc.is_note_egg_exhausted(st_tok))
        st_tok["note_egg_seen"] = True
        st_tok["note_egg_bought"] = True
        lc.update_ui_state_from_line(st_tok, "request_call: education.cs_start_education {}")
        self.assertFalse(st_tok["note_egg_seen"])
        self.assertFalse(st_tok["note_egg_bought"])

        # 2) 已出现过笔记彩蛋（note_egg_seen=True, note_egg_bought=False）时，全面取消所有留金与盲盒溢价
        st_w1_unseen = _make_base_state(exp_round=2, round_no=2, ps=120, gold=120)
        st_w1_seen = lc.clone_state_snapshot(st_w1_unseen)
        st_w1_seen["note_egg_seen"] = True
        self.assertEqual(lc.get_weekday_gold_reserve(st_w1_unseen)[0], 120)
        self.assertEqual(lc.get_weekday_gold_reserve(st_w1_seen), (0, ""))

        st_w3_unseen = _make_base_state(exp_round=21, round_no=21, ps=90, gold=120)
        st_w3_seen = lc.clone_state_snapshot(st_w3_unseen)
        st_w3_seen["note_egg_seen"] = True
        st_w3_bought = lc.clone_state_snapshot(st_w3_unseen)
        st_w3_bought["note_egg_bought"] = True
        self.assertEqual(lc.calc_keep_gold_ev(120, st_w3_seen), lc.calc_keep_gold_ev(120, st_w3_bought))
        self.assertLess(lc.calc_keep_gold_ev(120, st_w3_seen), lc.calc_keep_gold_ev(120, st_w3_unseen) - 15.0)
        b_unseen = lc.calc_sunday_blind_gasha_ev(120, st_w3_unseen)
        b_seen = lc.calc_sunday_blind_gasha_ev(120, st_w3_seen)
        b_bought = lc.calc_sunday_blind_gasha_ev(120, st_w3_bought)
        self.assertEqual(b_seen["tier4_ev"], b_bought["tier4_ev"])
        self.assertEqual(b_seen["total_ev"], b_bought["total_ev"])
        self.assertLess(b_seen["tier4_ev"], b_unseen["tier4_ev"] - 20.0)
        self.assertGreater(b_unseen["total_ev"], b_seen["total_ev"])

        # 3) 2 星百目鬼联合 DP：5 档精确拆算 #82 期权价值——未见 #82 且周六带 >=120 金进周日加训时，
        #    留 >=120 金路线天然享有「平时周日加训、唯独刷出 #82 时改抽」的正期权价值，且一旦已见 #82 则该期权自动归零；
        #    同时绝不对眼前真神蛋或周六抽蛋->周日急招打工路线施加拍脑袋 -55 EV 硬罚。
        cmds_mid = []
        for idx in range(1, 7):
            m_sid, s_sid = lc.FACILITY_STAT_TOPOLOGY[idx]
            cmds_mid.append(_make_cmd(
                idx,
                {m_sid: 30, s_sid: 12},
                ps=4 if idx == 6 else -5,
                mate_ids=[1007] if idx == 1 else [],
                mate_count=1 if idx == 1 else 0,
            ))
        base_sels = {
            19: {"ps_cost": 0, "status": 1, "base_gold": 70, "tips_gold": 0},
            20: {"ps_cost": -25, "status": 1, "base_gold": 120, "tips_gold": 0},
            14: {"ps_cost": 70, "status": 1, "base_gold": 0, "tips_gold": 0},
            13: {"ps_cost": 30, "status": 1, "base_gold": 0, "tips_gold": 0},
            17: {"ps_cost": 0, "status": 1, "base_gold": 0, "tips_gold": 0},
            6: {"ps_cost": 0, "status": 1, "base_gold": 0, "tips_gold": 0},
        }
        st_d2_unseen = _make_base_state(exp_round=13, round_no=9, ps=95, gold=140)
        st_d2_unseen["round_type"] = 2
        st_d2_unseen["weekend_day"] = 1
        st_d2_unseen["weekend_train"] = True
        st_d2_unseen["teammate_char_ids"] = [1007, 1012, 1013, 1046]
        st_d2_unseen["char_talents"] = {1013: {10131: 1, 10132: 1}}
        st_d2_unseen["weekend_selections"] = dict(base_sels)
        st_d2_unseen["gashapon_list"] = [
            {"idx": 1, "cfg_id": 115, "price": 120, "mates": 1},
            {"idx": 2, "cfg_id": 11, "price": 80, "mates": 0},
            {"idx": 3, "cfg_id": 12, "price": 60, "mates": 0},
        ]
        st_d2_unseen["weekend_train_cmds"] = cmds_mid
        st_d2_seen = lc.clone_state_snapshot(st_d2_unseen)
        st_d2_seen["note_egg_seen"] = True

        wk_unseen = lc.evaluate_weekend_and_shop(st_d2_unseen, self.strategy)
        wk_seen = lc.evaluate_weekend_and_shop(st_d2_seen, self.strategy)
        # 未见 #82 时，周六打工保留 >=120 金进周日加训机动（能吃周日 #82 期权）相对已见 #82 应有明确正期权差，
        # 且周六花穿 120 金去抽非 #82 蛋时，两者的差值体现的是真实期权而非 -55 EV 失真断崖
        work_unseen_ev = float((wk_unseen["act_ev_map"].get((8, 19)) or {}).get("total_ev", 0.0))
        work_seen_ev = float((wk_seen["act_ev_map"].get((8, 19)) or {}).get("total_ev", 0.0))
        self.assertGreater(work_unseen_ev, work_seen_ev, "未见 #82 时保 >=120 金进周日应严格享有正的留金与 #82 期权价值")
        gasha_unseen_ev = float((wk_unseen["act_ev_map"].get((6, 17)) or {}).get("total_ev", 0.0))
        gasha_seen_ev = float((wk_seen["act_ev_map"].get((6, 17)) or {}).get("total_ev", 0.0))
        self.assertLess(abs(gasha_seen_ev - gasha_unseen_ev), 35.0, "不得对周六高 EV 彩蛋施加 -55 EV 拍脑袋硬罚")

    # ------------------------------------------------------------------
    # 30. 第 6 周双店留金校准（留钱进第 7 周挑 store_id=14/23）+ O(1) 日志块检测与倒序按需回放
    # ------------------------------------------------------------------
    def test_30_w6_two_store_keep_gold_and_fast_replayer(self):
        # 1) W6 周日 260 金遇到 0.333 EV/金 便宜小件（意识秘籍/专属双维/随机饮），应留金进第 7 周两轮商店，绝不抢购
        st_w6 = _make_base_state(exp_round=42, round_no=26, ps=95, gold=260)
        st_w6["round_type"] = 2
        st_w6["weekend_day"] = 2
        st_w6["props"] = {k: 1350 for k in range(101, 107)}
        st_w6["prop_max"] = {k: 2100 for k in range(101, 107)}
        st_w6["gashapon_list"] = [{"idx": 1, "cfg_id": 115, "price": 120, "mates": 0}]  # 🌈防守+100
        st_w6["store_items"] = [
            {"id": 1101, "num": 2, "price": 60},   # 意识秘籍 (+20, 0.333)
            {"id": 13031, "num": 2, "price": 60},  # 专属双维饮料 (+20, 0.333)
            {"id": 1041, "num": 2, "price": 30},   # 随机属性饮 (+10, 0.333)
        ]
        wk_cheap = lc.evaluate_weekend_and_shop(st_w6, self.strategy)
        self.assertEqual(
            wk_cheap["recommended_shop_buys"],
            [],
            f"W6周日260金不应购买 0.333 EV/金便宜小件，应留金看第7周双店: {wk_cheap['recommended_shop_buys']}",
        )
        self.assertEqual(wk_cheap["hud_shop_tip"], "")

        # 2) 若 W6 周日货架刷出 0.462 EV/金 的 ++ 精品大件（130金+60），在买完扭蛋仍有余金时仍应果断入手
        st_w6_hi = lc.clone_state_snapshot(st_w6)
        st_w6_hi["gold"] = 300
        st_w6_hi["store_items"] = [
            {"id": 1073, "num": 1, "price": 130},  # 防守秘籍++ (+60, 0.462)
            {"id": 1101, "num": 2, "price": 60},   # 意识秘籍 (+20, 0.333)
        ]
        wk_steal = lc.evaluate_weekend_and_shop(st_w6_hi, self.strategy)
        bought_ids = [int(b["id"]) for b in wk_steal["recommended_shop_buys"]]
        self.assertIn(1073, bought_ids, f"W6周日刷出 0.462 EV/金 ++ 大件仍应推荐购入: {wk_steal['recommended_shop_buys']}")
        self.assertNotIn(1101, bought_ids, f"同店 0.333 便宜小件不应顺手搭买: {wk_steal['recommended_shop_buys']}")

        # 3) W6 calc_keep_gold_ev 在整数网格 [0, 900] 严格单调递增且满足离散凹性 (Δ²V <= 0)
        vals_w6 = [lc.calc_keep_gold_ev(g, st_w6) for g in range(0, 901)]
        for g in range(1, 900):
            d1 = round(vals_w6[g] - vals_w6[g - 1], 6)
            d2 = round(vals_w6[g + 1] - vals_w6[g], 6)
            self.assertGreater(d1, 0.0)
            self.assertLessEqual(round(d2 - d1, 6), 1e-9, f"W6 keep_gold 离散凹性违背于 g={g}: d1={d1}, d2={d2}")

        # 4) O(1) extract_complete_edu_model_token 严格跳过缩进嵌套 `}`，并精准捕获多行/单行块
        import edu_log_parser as elp
        buf_multi = "[12-03 23:00:00][EDU_MODEL] 更新育成数据 {\n  a = {\n    b = 1\n  }\n"
        self.assertIsNone(elp.extract_complete_edu_model_token(buf_multi, "  }\n"))
        buf_done = buf_multi + "}\n"
        tok_done = elp.extract_complete_edu_model_token(buf_done, "}\n")
        self.assertIsNotNone(tok_done)
        self.assertTrue(tok_done.startswith("[EDU_MODEL] 更新育成数据 {") and tok_done.endswith("}"))
        line_single = "[12-03 23:00:01][EDU_MODEL] 更新育成数据 { ps = 80 }\n"
        self.assertEqual(
            elp.extract_complete_edu_model_token(line_single, line_single),
            "[EDU_MODEL] 更新育成数据 { ps = 80 }",
        )

        # 5) 倒序按需回放 extract_recent_stitched_run_segments：跨日志续玩拼接准确且跳过更早无关日志
        import tempfile
        import run_replayer as rr
        with tempfile.TemporaryDirectory() as td:
            with open(os.path.join(td, "10_01___00_00_00___log.txt"), "w", encoding="utf-8") as f0:
                f0.write("request_call: education.cs_start_education {}\nrequest_call: education.cs_train {cmd_idx = 1}\n")
            with open(os.path.join(td, "12_01___00_00_00___log.txt"), "w", encoding="utf-8") as f1:
                f1.write("request_call: education.cs_start_education {}\nrequest_call: education.cs_train {cmd_idx = 2}\n")
            with open(os.path.join(td, "12_02___00_00_00___log.txt"), "w", encoding="utf-8") as f2:
                f2.write("request_call: education.cs_restore_education {}\nrequest_call: education.cs_train {cmd_idx = 3}\n")
            rec1 = rr.extract_recent_stitched_run_segments(td, need_runs=1, require_train=True)
            self.assertEqual(len(rec1), 1)
            self.assertEqual(rec1[0]["log"], "12_01___00_00_00___log.txt")
            self.assertEqual(rec1[0]["end_log"], "12_02___00_00_00___log.txt")
            self.assertIn("cmd_idx = 2", rec1[0]["seg"])
            self.assertIn("cmd_idx = 3", rec1[0]["seg"])

        # 6) 跨年排序回归（12_31 旧文件 vs 01_01 新文件）：必须按 mtime 顺序，避免字典序把 12_31 当成最新日志
        import linux_diegetic_hud as ldh
        with tempfile.TemporaryDirectory() as td_ny:
            p_dec = os.path.join(td_ny, "12_31___16_03_00___log.txt")
            p_jan = os.path.join(td_ny, "01_01___03_49_57___log.txt")
            with open(p_dec, "w", encoding="utf-8") as fd:
                fd.write("request_call: education.cs_start_education {}\nrequest_call: education.cs_train {cmd_idx = 1}\n")
            with open(p_jan, "w", encoding="utf-8") as fj:
                fj.write("request_call: education.cs_start_education {}\nrequest_call: education.cs_train {cmd_idx = 5}\n")
            os.utime(p_dec, (1798704180, 1798704180))  # 2026-12-31
            os.utime(p_jan, (1798746597, 1798746597))  # 2027-01-01
            self.assertEqual(ldh._find_latest_log_in_dir(td_ny), p_jan)
            rec_ny = rr.extract_recent_stitched_run_segments(td_ny, need_runs=1, require_train=True)
            self.assertEqual(len(rec_ny), 1)
            self.assertEqual(rec_ny[0]["log"], "01_01___03_49_57___log.txt")
            self.assertIn("cmd_idx = 5", rec_ny[0]["seg"])
            all_ny = rr.extract_stitched_run_segments(td_ny)
            self.assertEqual([r["log"] for r in all_ny], ["12_31___16_03_00___log.txt", "01_01___03_49_57___log.txt"])

    # ------------------------------------------------------------------
    # 31. [待测] 平日商店设施升级书同口径推荐（2026-12-06 希雅 W2 周一 R08 回归）
    # ------------------------------------------------------------------
    def test_31_weekday_shop_facility_book_advice(self):
        # 1) W1 R01 120金：触发 120 金底仓保护且净 EV 为负，绝不推荐买 100 金设施书
        st_r1 = _make_base_state(exp_round=1, round_no=1, ps=130, gold=120)
        st_r1["main_char_id"] = 1046
        st_r1["teammate_char_ids"] = [1012, 1013, 1030, 1007]
        st_r1["focus_levels"] = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1}
        st_r1["store_items"] = [{"id": 16010, "num": 1, "price": 100}]
        adv_r1 = lc.eval_shop_facility_buy_advice(16010, 100, st_r1, strategy=self.strategy)
        self.assertFalse(adv_r1["recommend"])
        self.assertEqual(lc.extract_weekday_shop_badge(st_r1), "")

        # 2) W2 R08 260金（还原 2026-12-06 希雅实机：社团建筑已升4号体能至Lv2，货架保留16010）：与周末 DP 同口径净赚 >3 EV，三端一致推荐
        st_r8 = _make_base_state(exp_round=8, round_no=7, ps=71, gold=260)
        st_r8["main_char_id"] = 1046
        st_r8["teammate_char_ids"] = [1012, 1013, 1030, 1007]
        st_r8["props"] = {101: 517, 102: 602, 103: 832, 104: 353, 105: 592, 106: 520}
        st_r8["prop_max"] = {101: 1710, 102: 2270, 103: 2095, 104: 1818, 105: 1770, 106: 1834}
        st_r8["focus_levels"] = {1: 2, 2: 1, 3: 1, 4: 2, 5: 1, 6: 1}
        st_r8["train_counts"] = {1: 2, 2: 0, 3: 1, 4: 0, 5: 2, 6: 1}
        st_r8["train_up_need"] = {1: 4, 2: 3, 3: 3, 4: 4, 5: 3, 6: 3}
        st_r8["store_items"] = [{"id": 16010, "num": 1, "price": 100}]
        adv_r8 = lc.eval_shop_facility_buy_advice(16010, 100, st_r8, strategy=self.strategy)
        self.assertTrue(adv_r8["recommend"], f"W2 R08 260金 4号体能Lv2➔3 应推荐: {adv_r8}")
        self.assertGreaterEqual(adv_r8["net_ev"], 3.0)
        badge_r8 = lc.extract_weekday_shop_badge(st_r8)
        tip_r8 = lc.format_weekday_shop_tip(st_r8, strategy=self.strategy)
        hud_r8 = lc.format_weekday_hud_tips(st_r8)
        self.assertIn("4号体能设施书I", badge_r8)
        self.assertIn("4号体能设施书I", tip_r8)
        self.assertTrue(any("4号体能设施书I" in line for line in hud_r8))

        # 3) 存在未达标 650 金任务、或同店需留救命稳药钱击穿底仓时，严禁推荐
        st_task = lc.clone_state_snapshot(st_r8)
        st_task["active_gold_task"] = {"status": 1, "deadline_round": 31}
        self.assertFalse(lc.eval_shop_facility_buy_advice(16010, 100, st_task, strategy=self.strategy)["recommend"])

        st_pot_tight = lc.clone_state_snapshot(st_r8)
        st_pot_tight["exp_round"] = 10  # 真正的周中连训日(W2周三新店首日)：120底仓 + 50稳药预留 = 170，买100书剩150 < 170
        st_pot_tight["round"] = 8
        st_pot_tight["gold"] = 250
        st_pot_tight["ps"] = 50
        st_pot_tight["store_items"] = [
            {"id": 16010, "num": 1, "price": 100},
            {"id": 1002, "num": 1, "price": 50},
        ]
        self.assertFalse(lc.eval_shop_facility_buy_advice(16010, 100, st_pot_tight, strategy=self.strategy)["recommend"])

        # 4) 设施已满 Lv5 或末周无剩余非海滩训时坚决不推
        st_lv5 = lc.clone_state_snapshot(st_r8)
        st_lv5["focus_levels"][4] = 5
        self.assertFalse(lc.eval_shop_facility_buy_advice(16010, 100, st_lv5, strategy=self.strategy)["recommend"])

    # ------------------------------------------------------------------
    # 31b. 2026-12-15 实机回归：设施书周末 DP 与 W2 周一比赛日 (ER=8) 严守同口径
    # ------------------------------------------------------------------
    def test_31b_facility_book_weekend_monday_consistency(self):
        import hud_badges as hb

        # 0) 5 局实机日志实锤 Lv4->Lv5 门槛为 6 次
        self.assertEqual(lc.FACILITY_UPGRADE_STEPS[4], 6)

        # 1) 佐久间 W1 周日 (ER=7) 6号意识已点 2/3 次：传 cur_lv_override=1 不得误吞 cur_cnt=2，
        #    且周末 DP 与周一 ER=8 商店双双一致不买边缘 100 金意识书 I
        st_sk_sun = _make_base_state(exp_round=7, round_no=6, ps=69, gold=100)
        st_sk_sun["round_type"] = 2
        st_sk_sun["weekend_day"] = 2
        st_sk_sun["main_char_id"] = 1020
        st_sk_sun["teammate_char_ids"] = [1030, 1046, 1013, 1007, 1020]
        st_sk_sun["props"] = {101: 480, 102: 750, 103: 480, 104: 648, 105: 357, 106: 424}
        st_sk_sun["growth_rates"] = {101: 0, 102: 700, 103: 0, 104: 700, 105: 0, 106: 0}
        st_sk_sun["prop_max"] = {101: 1765, 102: 2546, 103: 1735, 104: 2105, 105: 2410, 106: 1735}
        st_sk_sun["focus_levels"] = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1}
        st_sk_sun["train_counts"] = {1: 0, 2: 0, 3: 2, 4: 2, 5: 0, 6: 2}
        st_sk_sun["train_up_need"] = {1: 3, 2: 3, 3: 3, 4: 3, 5: 3, 6: 3}
        st_sk_sun["store_items"] = [{"id": 18010, "num": 1, "price": 100}]
        st_sk_sun["weekend_activities"] = {20: 1}
        ev_no_ovr = lc.calc_shop_facility_book_p5_ev(18010, st_sk_sun, self.strategy)["ev"]
        ev_with_ovr = lc.calc_shop_facility_book_p5_ev(18010, st_sk_sun, self.strategy, cur_lv_override=1)["ev"]
        self.assertEqual(ev_no_ovr, ev_with_ovr)

        wk_sk = lc.evaluate_weekend_and_shop(st_sk_sun, self.strategy)
        self.assertNotIn("6号意识设施书I", wk_sk["headline"])
        self.assertFalse(any(b["id"] == 18010 for b in wk_sk.get("recommended_shop_buys", [])))

        st_sk_mon = lc.clone_state_snapshot(st_sk_sun)
        st_sk_mon["exp_round"] = 8
        st_sk_mon["round_type"] = 1
        st_sk_mon["edu_state_id"] = 16
        st_sk_mon["gold"] = 340
        st_sk_mon["ps"] = 44
        self.assertFalse(lc.eval_shop_facility_buy_advice(18010, 100, st_sk_mon, strategy=self.strategy)["recommend"])

        # 2) 希雅 W2 周一比赛日 (ER=8, g=280, ps=56，带两张意识上限笔记 2031，货架含 18020 150金 + 1001 30金)：
        #    ER=8 仅扣除即将开赛固定 +70 金（底仓 50 金，不提前透支 R10 集训 30 金）且不误锁药钱，比赛日外场与商店内三端一致必买 6号意识设施书II
        st_xy_mon = _make_base_state(exp_round=8, round_no=6, ps=56, gold=280)
        st_xy_mon["round_type"] = 1
        st_xy_mon["edu_state_id"] = 16
        st_xy_mon["main_char_id"] = 1046
        st_xy_mon["teammate_char_ids"] = [1030, 1012, 1013, 1007]
        st_xy_mon["props"] = {101: 420, 102: 460, 103: 520, 104: 380, 105: 400, 106: 460}
        st_xy_mon["prop_max"] = {101: 1760, 102: 2295, 103: 2160, 104: 1730, 105: 1795, 106: 2031}
        st_xy_mon["focus_levels"] = {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1}
        st_xy_mon["train_counts"] = {1: 2, 2: 0, 3: 1, 4: 1, 5: 0, 6: 1}
        st_xy_mon["train_up_need"] = {1: 3, 2: 3, 3: 3, 4: 3, 5: 3, 6: 3}
        st_xy_mon["store_items"] = [
            {"id": 18020, "num": 1, "price": 150},
            {"id": 1001, "num": 2, "price": 30},
        ]
        self.assertEqual(lc.get_weekday_gold_reserve(st_xy_mon, strategy=self.strategy)[0], 50)
        self.assertEqual(lc.calc_weekday_shop_potion_reserve(st_xy_mon)[0], 0)
        adv_xy = lc.eval_shop_facility_buy_advice(18020, 150, st_xy_mon, strategy=self.strategy)
        self.assertTrue(adv_xy["recommend"], f"希雅 ER=8 280金 18020 应必买: {adv_xy}")
        self.assertEqual(adv_xy["level"], "必买")

        m_specs, m_trough = hb.build_badges_for_mode(
            "match_ready",
            st_xy_mon,
            hud_config={"recommendations": {"shop": True}},
            strategy=self.strategy,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lc.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=lc.format_weekday_shop_tip,
        )
        self.assertIn("6号意识设施书II(150金)", m_trough)
        self.assertTrue(any(sp["left"] == "商店" and "6号意识设施书II(150金)" in sp["right"] for sp in m_specs))
        # 先 A(逛店) 后 B(开赛) 门控：有未买完商店必买时压掉开赛红标；买完后立即亮出「直接开赛」
        self.assertFalse(any(sp.get("style") == "best" for sp in m_specs), f"未买完商店货时应压掉开赛标: {m_specs}")
        st_xy_mon_bought = lc.clone_state_snapshot(st_xy_mon)
        st_xy_mon_bought["store_items"] = [{"id": 18020, "num": 0, "price": 150}, {"id": 1001, "num": 2, "price": 30}]
        m_specs_done, _ = hb.build_badges_for_mode(
            "match_ready",
            st_xy_mon_bought,
            hud_config={"recommendations": {"shop": True}},
            strategy=self.strategy,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lc.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=lc.format_weekday_shop_tip,
        )
        self.assertTrue(any(sp["right"] == "直接开赛" for sp in m_specs_done))

        s_specs, s_trough = hb.build_badges_for_mode(
            "store",
            st_xy_mon,
            hud_config={"recommendations": {"shop": True}},
            strategy=self.strategy,
            store_item_catalog=lc.STORE_ITEM_CATALOG,
            extract_weekday_shop_badge_fn=lc.extract_weekday_shop_badge,
            format_weekday_shop_tip_fn=lc.format_weekday_shop_tip,
        )
        self.assertEqual(s_trough, "商店｜先买①精力饮料 · 共2件")
        self.assertTrue(
            any(sp.get("row_group") == "store_checklist" and "6号意识设施书II · 150金" in sp.get("right", "") for sp in s_specs),
            f"商店底部清单应展示设施书II: {s_specs}",
        )

    # ------------------------------------------------------------------
    # 32. 2026-12-14 实锤：#82 笔记继承仅限前 4 周周末 + 野上(1037)前 6 周周五出行
    # ------------------------------------------------------------------
    def test_32_note_egg_week4_cutoff_and_nogami_friday_split(self):
        # 1) 增强版 1082 / 超增强版 11082 眼前货架同样触发 is_note_egg_exhausted
        st_1082 = _make_base_state(exp_round=13, round_no=9, ps=100, gold=140)
        st_1082["gashapon_list"] = [{"idx": 1, "cfg_id": 1082, "price": 120, "mates": 0}]
        self.assertTrue(lc.is_note_egg_exhausted(st_1082))
        st_11082 = _make_base_state(exp_round=13, round_no=9, ps=100, gold=140)
        st_11082["gashapon_list"] = [{"idx": 1, "cfg_id": 11082, "price": 120, "mates": 0}]
        self.assertTrue(lc.is_note_egg_exhausted(st_11082))

        # 2) 常规无野上阵容：W4 平日/周六仍守 R28 周日 #82，但 W4 周末结束进 W5 与整个 W5+ 全面解除
        st_w4_wd = _make_base_state(exp_round=23, round_no=16, ps=100, gold=150)
        st_w4_wd["round_type"] = 1
        self.assertFalse(lc.is_note_egg_exhausted(st_w4_wd))
        self.assertEqual(lc.get_weekday_gold_reserve(st_w4_wd)[0], 120)

        st_w4_sat = _make_base_state(exp_round=27, round_no=19, ps=95, gold=150)
        st_w4_sat["round_type"] = 2
        st_w4_sat["weekend_day"] = 1
        st_w4_sat_seen = lc.clone_state_snapshot(st_w4_sat)
        st_w4_sat_seen["note_egg_seen"] = True
        # W4 周六看 W4 周日(R28)盲盒仍保留 #82 溢价
        b_w4_unseen = lc.calc_sunday_blind_gasha_ev(120, st_w4_sat)
        b_w4_seen = lc.calc_sunday_blind_gasha_ev(120, st_w4_sat_seen)
        self.assertGreater(b_w4_unseen["tier4_ev"], b_w4_seen["tier4_ev"] + 15.0)
        # 但 W4 周末结束带入 W5 的留存金币不再锁 120 金防 #82
        self.assertEqual(lc.calc_keep_gold_ev(120, st_w4_sat), lc.calc_keep_gold_ev(120, st_w4_sat_seen))

        st_w5_wd = _make_base_state(exp_round=31, round_no=21, ps=100, gold=150)
        st_w5_wd["round_type"] = 1
        self.assertTrue(lc.is_note_egg_exhausted(st_w5_wd))
        self.assertEqual(lc.get_weekday_gold_reserve(st_w5_wd), (0, ""))

        st_w5_sat = _make_base_state(exp_round=34, round_no=23, ps=95, gold=150)
        st_w5_sat["round_type"] = 2
        st_w5_sat["weekend_day"] = 1
        st_w5_sat_seen = lc.clone_state_snapshot(st_w5_sat)
        st_w5_sat_seen["note_egg_seen"] = True
        self.assertTrue(lc.is_note_egg_exhausted(st_w5_sat))
        self.assertEqual(lc.calc_keep_gold_ev(120, st_w5_sat), lc.calc_keep_gold_ev(120, st_w5_sat_seen))
        self.assertEqual(
            lc.calc_sunday_blind_gasha_ev(120, st_w5_sat)["tier4_ev"],
            lc.calc_sunday_blind_gasha_ev(120, st_w5_sat_seen)["tier4_ev"],
        )

        # 3) 含 1037 野上 泷阵容：W5(R33) & W6(R40) 周五出行仍可能出 #82，但 W5+ 周末周日盲盒同样剥离 #82 溢价
        st_ng_w5_wd = _make_base_state(exp_round=31, round_no=21, ps=100, gold=150)
        st_ng_w5_wd["round_type"] = 1
        st_ng_w5_wd["teammate_char_ids"] = [1037, 1029, 1007, 1046]
        st_ng_w5_wd["active_states"] = {322}  # 周六零用钱+40，但周五野上出行时尚未到账，不得抵扣
        self.assertFalse(lc.is_note_egg_exhausted(st_ng_w5_wd))
        self.assertEqual(lc.get_weekday_gold_reserve(st_ng_w5_wd), (120, "攒120金笔记"))

        st_ng_w6_fri = lc.clone_state_snapshot(st_ng_w5_wd)
        st_ng_w6_fri["exp_round"] = 40
        self.assertFalse(lc.is_note_egg_exhausted(st_ng_w6_fri))
        self.assertEqual(lc.get_weekday_gold_reserve(st_ng_w6_fri), (120, "攒120金笔记"))

        st_ng_w5_sat = _make_base_state(exp_round=34, round_no=23, ps=95, gold=150)
        st_ng_w5_sat["round_type"] = 2
        st_ng_w5_sat["weekend_day"] = 1
        st_ng_w5_sat["teammate_char_ids"] = [1037, 1029, 1007, 1046]
        st_ng_w5_sat_seen = lc.clone_state_snapshot(st_ng_w5_sat)
        st_ng_w5_sat_seen["note_egg_seen"] = True
        self.assertFalse(lc.is_note_egg_exhausted(st_ng_w5_sat))
        # W5 周末周日(R35)不出 #82 -> 盲盒必须剥离 #82 溢价
        self.assertEqual(
            lc.calc_sunday_blind_gasha_ev(120, st_ng_w5_sat)["tier4_ev"],
            lc.calc_sunday_blind_gasha_ev(120, st_ng_w5_sat_seen)["tier4_ev"],
        )
        # 但 W5 周末结束带入 W6 仍有 W6 周五(R40)野上窗口 -> 跨周留金仍高于已见过 #82
        self.assertGreater(
            lc.calc_keep_gold_ev(50, st_ng_w5_sat),
            lc.calc_keep_gold_ev(50, st_ng_w5_sat_seen),
        )

        # 过完 R40 进入 W6 周六(R41)，含野上同样彻底退出 #82 窗口
        st_ng_w6_sat = lc.clone_state_snapshot(st_ng_w5_sat)
        st_ng_w6_sat["exp_round"] = 41
        self.assertTrue(lc.is_note_egg_exhausted(st_ng_w6_sat))


class TestP5FacilityModelAndFailCurve(unittest.TestCase):
    """P5 设施等级同口径复利模型、海滩基级保留、经理生命周期与失败率平滑过渡回归。"""

    def setUp(self):
        self.strategy = lc.load_strategy("training_flow")
        self.strategy["_focus_override"] = (None, 1.0)

    @staticmethod
    def _make_p5_state(
        exp_round: int = 1,
        round_no: int = 1,
        focus_levels: dict | None = None,
        base_focus_levels: dict | None = None,
        train_counts: dict | None = None,
        train_up_need: dict | None = None,
        props: dict | None = None,
        prop_max: dict | None = None,
        has_doumeki: bool = False,
    ) -> dict:
        st = lc.make_initial_state()
        st["exp_round"] = exp_round
        st["round"] = round_no
        st["ps"] = 110
        st["gold"] = 120
        st["focus_levels"] = focus_levels or {1: 1, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1}
        st["base_focus_levels"] = base_focus_levels or dict(st["focus_levels"])
        st["train_counts"] = train_counts or {1: 0, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0}
        st["train_up_need"] = train_up_need or {1: 3, 2: 3, 3: 3, 4: 3, 5: 3, 6: 3}
        st["props"] = props or {101: 450, 102: 450, 103: 450, 104: 450, 105: 450, 106: 450}
        st["prop_max"] = prop_max or {101: 1700, 102: 1700, 103: 1700, 104: 1700, 105: 1700, 106: 1700}
        st["teammate_char_ids"] = [1013, 1046, 1007, 1030] if has_doumeki else [1046, 1007, 1030, 1001]
        return st

    def test_p5_zero_boundaries(self):
        """Lv5 满级、末训 R46/R48、主副属性满格均严格返回 0.0 EV。"""
        st_lv5 = self._make_p5_state(exp_round=5, focus_levels={1: 5, 2: 1, 3: 1, 4: 1, 5: 1, 6: 1})
        self.assertEqual(lc.calc_facility_compound_option_ev(1, st_lv5, self.strategy)["ev"], 0.0)

        st_last = self._make_p5_state(exp_round=46, round_no=28, has_doumeki=False)
        self.assertEqual(lc.calc_facility_compound_option_ev(2, st_last, self.strategy)["ev"], 0.0)

        st_dm_last = self._make_p5_state(exp_round=48, round_no=34, has_doumeki=True)
        self.assertEqual(lc.calc_facility_compound_option_ev(2, st_dm_last, self.strategy)["ev"], 0.0)

        st_cap = self._make_p5_state(
            exp_round=10,
            props={101: 1700, 102: 1700, 103: 1700, 104: 1700, 105: 1700, 106: 1700},
            prop_max={101: 1700, 102: 1700, 103: 1700, 104: 1700, 105: 1700, 106: 1700},
        )
        self.assertEqual(lc.calc_facility_compound_option_ev(1, st_cap, self.strategy)["ev"], 0.0)

    def test_p5_monotonicity_progress_and_time(self):
        """连续单调性：2/3 > 1/3 > 0/3，且前期 > 中期 > 后期，无断崖跳跃。"""
        evs_prog = []
        for cnt in (0, 1, 2):
            st = self._make_p5_state(exp_round=10, round_no=7, train_counts={1: cnt, 2: 0, 3: 0, 4: 0, 5: 0, 6: 0})
            evs_prog.append(lc.calc_facility_compound_option_ev(1, st, self.strategy)["ev"])
        self.assertGreater(evs_prog[0], 0.0)
        self.assertGreater(evs_prog[1], evs_prog[0])
        self.assertGreater(evs_prog[2], evs_prog[1])

        evs_time = []
        props_over1200 = {k: 1300 for k in range(101, 107)}
        for er, rn in ((1, 1), (16, 10), (31, 20), (40, 26)):
            st = self._make_p5_state(
                exp_round=er,
                round_no=rn,
                train_counts={2: 2, 1: 0, 3: 0, 4: 0, 5: 0, 6: 0},
                props=props_over1200,
            )
            evs_time.append(lc.calc_facility_compound_option_ev(2, st, self.strategy)["ev"])
        self.assertGreater(evs_time[0], evs_time[1])
        self.assertGreater(evs_time[1], evs_time[2])
        self.assertGreater(evs_time[2], evs_time[3])

    def test_p5_idx6_awareness_free_stamina_advantage(self):
        """6 号意识升 Lv3 零新增耗体且多回 +1 体，单次净 EV 高于常规耗体 1 号投射。"""
        st = self._make_p5_state(exp_round=10, round_no=7, focus_levels={1: 2, 2: 2, 3: 2, 4: 2, 5: 2, 6: 2})
        d1 = lc.calc_facility_level_step_net_ev(1, 2, st, self.strategy)
        d6 = lc.calc_facility_level_step_net_ev(6, 2, st, self.strategy)
        self.assertGreaterEqual(d1, 3.5)
        self.assertLessEqual(d1, 7.5)
        self.assertGreater(d6, d1)

    def test_p5_active_vs_cold_facility_differentiation(self):
        """已高频点击的高上限主攻设施，贝叶斯点击率与复利 EV 高于冷门 0 点击设施。"""
        st = self._make_p5_state(
            exp_round=18,
            round_no=12,
            focus_levels={1: 1, 2: 2, 3: 1, 4: 1, 5: 1, 6: 1},
            train_counts={1: 0, 2: 3, 3: 0, 4: 0, 5: 0, 6: 0},
            train_up_need={1: 3, 2: 4, 3: 3, 4: 3, 5: 3, 6: 3},
            prop_max={101: 1600, 102: 2200, 103: 1600, 104: 1600, 105: 1600, 106: 1600},
        )
        self.assertGreater(
            lc.estimate_facility_click_rate(2, st, self.strategy),
            lc.estimate_facility_click_rate(3, st, self.strategy),
        )
        self.assertGreater(
            lc.calc_facility_compound_option_ev(2, st, self.strategy)["ev"],
            lc.calc_facility_compound_option_ev(3, st, self.strategy)["ev"],
        )

    def test_p5_shop_facility_book_consistency(self):
        """商店设施书同口径：calc_shop_facility_item_ev 接入 P5，满足 Lv+2 > Lv+1 > 0、时间衰减与 Lv5 归零。"""
        st_early = self._make_p5_state(exp_round=6, round_no=6)
        st_mid = self._make_p5_state(exp_round=20, round_no=14)
        st_late = self._make_p5_state(exp_round=42, round_no=27)
        st_lv5 = self._make_p5_state(exp_round=6, round_no=6, focus_levels={1: 5, 2: 5, 3: 5, 4: 5, 5: 5, 6: 5})

        b1_e = lc.calc_shop_facility_item_ev(13010, 60, st_early, self.strategy)
        b2_e = lc.calc_shop_facility_item_ev(13020, 100, st_early, self.strategy)
        b1_m = lc.calc_shop_facility_item_ev(13010, 60, st_mid, self.strategy)
        b1_l = lc.calc_shop_facility_item_ev(13010, 60, st_late, self.strategy)
        b1_5 = lc.calc_shop_facility_item_ev(13010, 60, st_lv5, self.strategy)

        self.assertGreater(b2_e["ev"], b1_e["ev"])
        self.assertGreater(b1_e["ev"], b1_m["ev"])
        self.assertGreater(b1_m["ev"], b1_l["ev"])
        self.assertEqual(b1_5["ev"], 0.0)
        self.assertLess(b1_m["ev"], 15.0)

    def test_p5_doumeki_extra_harvest_value(self):
        """含百目鬼阵容因多出周六加训收割窗口，同阶段设施复利 EV 高于无百目鬼阵容。"""
        st_no = self._make_p5_state(exp_round=10, round_no=7, train_counts={2: 2, 1: 0, 3: 0, 4: 0, 5: 0, 6: 0}, has_doumeki=False)
        st_dm = self._make_p5_state(exp_round=10, round_no=7, train_counts={2: 2, 1: 0, 3: 0, 4: 0, 5: 0, 6: 0}, has_doumeki=True)
        self.assertGreater(
            lc.calc_facility_compound_option_ev(2, st_dm, self.strategy)["ev"],
            lc.calc_facility_compound_option_ev(2, st_no, self.strategy)["ev"],
        )

    def test_p5_base_focus_levels_preserved_during_beach(self):
        """update_state_from_token 在海滩周 R22~R26 保留真实 base_focus_levels，不因临时全 Lv5 覆写而归零复利。"""
        st = lc.make_initial_state()
        tok_r19 = (
            "experience_round = 19\n"
            "focus_levels = {{key = 1, value = 2}, {key = 2, value = 3}, {key = 3, value = 1}, "
            "{key = 4, value = 2}, {key = 5, value = 1}, {key = 6, value = 2}}\n"
        )
        lc.update_state_from_token(st, tok_r19)
        self.assertEqual(st["focus_levels"][2], 3)
        self.assertEqual(st["base_focus_levels"][2], 3)

        tok_r22_beach = (
            "experience_round = 22\n"
            "focus_levels = {{key = 1, value = 5}, {key = 2, value = 5}, {key = 3, value = 5}, "
            "{key = 4, value = 5}, {key = 5, value = 5}, {key = 6, value = 5}}\n"
        )
        lc.update_state_from_token(st, tok_r22_beach)
        self.assertEqual(st["focus_levels"][2], 5)
        self.assertEqual(st["base_focus_levels"][2], 3)

        st["round"] = 14
        st["train_counts"][2] = 4
        st["train_up_need"][2] = 5
        res_beach = lc.calc_facility_compound_option_ev(2, st, self.strategy)
        self.assertEqual(res_beach["cur_lv"], 3)
        self.assertEqual(res_beach["ev"], 0.0)

        tok_r26_post_beach = (
            "experience_round = 26\n"
            "focus_levels = {{key = 1, value = 2}, {key = 2, value = 3}, {key = 3, value = 1}, "
            "{key = 4, value = 2}, {key = 5, value = 1}, {key = 6, value = 2}}\n"
        )
        lc.update_state_from_token(st, tok_r26_post_beach)
        res_post = lc.calc_facility_compound_option_ev(2, st, self.strategy)
        self.assertEqual(res_post["cur_lv"], 3)
        self.assertGreater(res_post["ev"], 0.0)

    def test_p5_manager_lifecycle_1200_decay_and_beach_rainbow_vs_nosync_mgr(self):
        """经理单格按 1200 折半 + 3/6/9 爆复利随周期衰减，海滩满级防守彩爆胜无哨单经理、但哨子同框稳压彩爆。"""
        base_cmd_def = {
            "idx": 3, "gains": {101: 17, 103: 39}, "total_stat_gain": 56, "mate_extra_gains": 0,
            "sup_cards": [{"card_id": 758663032125779, "val": 2}], "sup_count": 1, "gold_count": 0,
            "rainbow_count": 1, "mate_ids": [1012], "mate_count": 1, "is_manager": False,
            "fail_rate": 0, "ps": -33, "pt": 0,
        }
        base_cmd_sta = {
            "idx": 4, "gains": {102: 13, 104: 28}, "total_stat_gain": 41, "mate_extra_gains": 0,
            "sup_cards": [], "sup_count": 0, "gold_count": 0, "rainbow_count": 0,
            "mate_ids": [], "mate_count": 0, "is_manager": True, "fail_rate": 0, "ps": -30, "pt": 0,
        }
        st = self._make_p5_state(exp_round=24, round_no=19, has_doumeki=True)
        st["focus_levels"] = {i: 5 for i in range(1, 7)}
        st["base_focus_levels"] = {1: 2, 2: 2, 3: 1, 4: 1, 5: 2, 6: 2}
        st["train_counts"] = {1: 2, 2: 3, 3: 1, 4: 2, 5: 0, 6: 2}
        st["train_up_need"] = {1: 4, 2: 4, 3: 3, 4: 3, 5: 4, 6: 4}
        st["props"] = {101: 1073, 102: 1242, 103: 734, 104: 896, 105: 1358, 106: 755}
        st["prop_max"] = {101: 1857, 102: 2259, 103: 1695, 104: 1665, 105: 2170, 106: 1695}
        st["mgr_explosive"] = 5
        st["mgr_energy"] = 1
        st["whistle_awake_level"] = 3
        st["whistle_break_level"] = 4
        st["supactor_card_to_cfg"] = {255086698779515: 11004, 758663032125779: 35002}
        st["supactor_card_trammel"] = {255086698779515: 39, 758663032125779: 100}
        st["supactor_trammel"] = {11004: 39, 35002: 100}
        st["main_char_id"] = 1007
        st["teammate_char_ids"] = [1030, 1046, 1012, 1013, 1007]

        scored = {x["idx"]: x for x in lc.score_training_turn(st, [base_cmd_def, base_cmd_sta], self.strategy)}
        self.assertEqual(scored[3]["p5_fac_ev"], 0.0)
        self.assertEqual(scored[4]["p5_fac_ev"], 0.0)
        self.assertGreater(scored[3]["score"], scored[4]["score"])

        sync_cmd_sta = dict(base_cmd_sta, sup_cards=[{"card_id": 255086698779515, "val": 0}], sup_count=1)
        scored_sync = {x["idx"]: x for x in lc.score_training_turn(st, [base_cmd_def, sync_cmd_sta], self.strategy)}
        self.assertGreater(scored_sync[4]["score"], scored_sync[3]["score"])

    def test_p5_score_training_turn_integration(self):
        """score_training_turn 端到端集成 P5：输出 7 项、携带 p5_fac_ev，且 2/3 进度严格高于 0/3 冷门设施。"""
        st = self._make_p5_state(exp_round=10, round_no=7, train_counts={1: 2, 2: 1, 3: 0, 4: 0, 5: 0, 6: 2})
        cmds = [
            {
                "idx": idx,
                "gains": {100 + idx: 20, lc.FACILITY_STAT_TOPOLOGY[idx][1]: 8},
                "total_stat_gain": 28,
                "mate_extra_gains": 0,
                "sup_cards": [],
                "sup_count": 0,
                "gold_count": 0,
                "rainbow_count": 0,
                "mate_ids": [1046] if idx == 2 else [],
                "mate_count": 1 if idx == 2 else 0,
                "is_manager": idx == 6,
                "fail_rate": 0,
                "ps": 4 if idx == 6 else -20,
                "pt": 10,
            }
            for idx in range(1, 7)
        ]
        scored = lc.score_training_turn(st, cmds, self.strategy)
        self.assertEqual(len(scored), 7)
        by_idx = {x["idx"]: x for x in scored}
        self.assertIn("p5_fac_ev", by_idx[1])
        self.assertGreater(by_idx[1]["p5_fac_ev"], by_idx[3]["p5_fac_ev"])

    def test_high_roll_fail_rate_smooth_transition(self):
        """失败率 160~190 线性平滑过渡：中度 24% 与轻度 10% 失败率跨过 175 时连续单调、无悬崖跳分。"""
        def _eval_with_gain(gain_102: int, fail_rate: int) -> tuple[float, float]:
            st = self._make_p5_state(exp_round=30, round_no=19)
            st["ps"] = 45
            cmd = {
                "idx": 2,
                "gains": {102: gain_102, 104: 20},
                "total_stat_gain": gain_102 + 20,
                "mate_extra_gains": 0,
                "sup_cards": [],
                "sup_count": 0,
                "gold_count": 0,
                "rainbow_count": 0,
                "mate_ids": [],
                "mate_count": 0,
                "is_manager": False,
                "fail_rate": fail_rate,
                "ps": -20,
                "pt": 10,
            }
            scored = lc.score_training_turn(st, [cmd], self.strategy)
            item = next(x for x in scored if x["idx"] == 2)
            return item["raw_zero_fail_score"], item["score"]

        prev_raw = prev_sc_24 = prev_sc_10 = None
        crossed_160 = crossed_175 = crossed_190 = False
        for g in range(50, 140, 2):
            raw24, sc24 = _eval_with_gain(g, 24)
            raw10, sc10 = _eval_with_gain(g, 10)
            self.assertAlmostEqual(raw24, raw10, places=1)
            if prev_raw is not None:
                if prev_raw < 160.0 <= raw24:
                    crossed_160 = True
                if prev_raw < 175.0 <= raw24:
                    crossed_175 = True
                if prev_raw < 190.0 <= raw24:
                    crossed_190 = True
                self.assertGreater(sc24, prev_sc_24)
                self.assertLess(sc24 - prev_sc_24, 10.0)
                self.assertGreater(sc10, prev_sc_10)
                self.assertLess(sc10 - prev_sc_10, 6.0)
            prev_raw, prev_sc_24, prev_sc_10 = raw24, sc24, sc10
        self.assertTrue(crossed_160 and crossed_175 and crossed_190)


if __name__ == "__main__":
    unittest.main(verbosity=2)
