#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_non_training_archetypes.py — 非训练流（商店流 / 扭蛋流 / 小游戏流）权重底座、物理建模与端到端决策回归测试

覆盖：
1. 3 份非训练流策略 JSON (`store_flow.json` / `gacha_flow.json` / `minigame_flow.json`) 结构与红线校验；
2. `calc_keep_gold_ev` 三非训练流全周次 × 开关 × `g ∈ [0..700]` 离散凹性与单调性全扫；
3. `calc_stamina_potential` 三非训练流全周次 × `ps ∈ [0..ps_max]` 离散凹性与单调性全扫；
4. 商店流端到端场景（多件折后属性书、拒买高价同心/酸奶、W1 `#60/#82`、白神 30 金特殊商品、羽田+清水互斥、状态机 `store_spent_gold`）；
5. 扭蛋流端到端场景（低金重打工攒弹药、高金连抽压倒街机、`#104` 锁训正分、连抽守 `#82` 120 金底仓不双花、羽濑川+春澄互斥、野上额外出行、和歌 12/3 真值）；
6. 小游戏流端到端场景（W2 `#96` 高优、稻叶+林原叠层期权及满层/W7 归零、蓝/金台优紫台、无特价双街机路线、预算单调性、状态机 `minigame_play_cnt`）；
7. 平日四拖一低合训场景（哨子+经理同框 > 无经理单彩爆、白圈让位 6 号意识、周五低体保打工、剧情高体选金）；
8. `PROP-06` 势能蛋守恒与默认 `training_flow` 对非训练流阵容中性零漂移。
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

import edu_state_machine as esm  # noqa: E402
import ev_engine as ev  # noqa: E402
import hud_badges as hb  # noqa: E402
import live_coach as lc  # noqa: E402
from _ev_fixtures import make_cmd as _make_cmd  # noqa: E402
from _ev_fixtures import make_state as _fx_make_state  # noqa: E402


DEAD_STRATEGY_KEYS = (
    "manager_present_bonus_early_mid",
    "manager_present_bonus_final_turns",
    "stamina_cost_penalty_per_ps",
    "cap_overflow_multiplier",
)

REQUIRED_NEW_WEIGHT_KEYS = (
    "equip_card_click_rate",
    "equip_rainbow_harvest_prob",
    "equip_rainbow_realized_delta",
    "equip_gold_realized_delta",
    "equip_option_turn_discount",
    "supactor_head_early",
    "supactor_head_mid_late",
    "supactor_gold_bonus",
    "supactor_rainbow_bonus",
    "teammate_skill_mult_by_count",
    "manager_unit_bar_ev",
    "manager_milestone_scale",
    "facility_base_click_rate",
    "facility_harvest_bonus_mult",
    "facility_stamina_opp_cost",
    "facility_idx6_heal_ev_per_ps",
    "facility_max_lookahead_levels",
    "weekday_rest_expected_ps_gain",
    "stamina_potential_scale_weekday",
    "stamina_potential_scale_weekend",
    "weekend_target_ps_offset",
    "friday_work_ps_floor",
    "lock_train_penalty_scale",
)


def _make_state(
    *,
    main_id: int = 1002,
    teammates: list[int] | None = None,
    char_talents: dict | None = None,
    exp_round: int = 13,
    round_no: int = 10,
    round_type: int = 2,
    weekend_day: int = 1,
    ps: int = 110,
    ps_max: int = 130,
    gold: int = 160,
    props: dict | None = None,
    prop_max: dict | None = None,
    store_items: list[dict] | None = None,
    gashapon_list: list[dict] | None = None,
    minigame_list: list[dict] | None = None,
    weekend_selections: dict | None = None,
    active_states: set[int] | None = None,
) -> dict:
    return _fx_make_state(
        exp_round=exp_round,
        round_no=round_no,
        ps=ps,
        ps_max=ps_max,
        gold=gold,
        props=props,
        prop_val=600,
        prop_max=prop_max,
        prop_max_val=1650,
        focus_level=2,
        train_count=1,
        train_up_need=3,
        main_char_id=main_id,
        teammate_char_ids=list(teammates or []),
        char_talents={k: dict(v) for k, v in (char_talents or {}).items()},
        round_type=round_type,
        weekend_day=weekend_day,
        active_states=set(active_states or set()),
        store_items=list(store_items) if store_items is not None else [],
        gashapon_list=list(gashapon_list) if gashapon_list is not None else [
            {"idx": 1, "cfg_id": 109, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 1125, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 1126, "price": 80, "mates": 0},
        ],
        minigame_list=list(minigame_list) if minigame_list is not None else [
            {"idx": 1, "game_id": 1, "price": 60, "mates": 0},
            {"idx": 2, "game_id": 2, "price": 80, "mates": 0},
            {"idx": 3, "game_id": 3, "price": 100, "mates": 0},
        ],
        weekend_selections=dict(
            weekend_selections
            if weekend_selections is not None
            else {
                19: {"sel_id": 19, "ps_cost": 0, "base_gold": 70, "tips_gold": 20, "total_gold": 90, "status": 1},
                20: {"sel_id": 20, "ps_cost": -25, "base_gold": 120, "tips_gold": 30, "total_gold": 150, "status": 1},
                17: {"sel_id": 17, "status": 1},
                6: {"sel_id": 6, "status": 1},
                13: {"sel_id": 13, "status": 1},
                14: {"sel_id": 14, "status": 1},
            }
        ),
    )


class TestNonTrainingArchetypes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.strats = {}
        for name in ("training_flow", "store_flow", "gacha_flow", "minigame_flow"):
            s = lc.load_strategy(name)
            s["_focus_override"] = (None, 1.0)
            cls.strats[name] = s
        with open(os.path.join(PROJECT_ROOT, "data", "event_choices.json"), encoding="utf-8") as f:
            cls.event_db = json.load(f)

    # ------------------------------------------------------------------
    # 1. 3 份非训练流策略 JSON 完整性与红线校验
    # ------------------------------------------------------------------
    def test_strategy_jsons_integrity_and_redlines(self) -> None:
        expected_meta = {
            "store_flow": ("store", "store_stat_ev_mult_fallback", False),
            "gacha_flow": ("gacha", "gasha_stat_ev_mult_fallback", True),
            "minigame_flow": ("minigame", "minigame_flat_add_fallback", True),
        }
        for sname, (arch_name, extra_key, exp_flag) in expected_meta.items():
            path = os.path.join(PROJECT_ROOT, "strategies", f"{sname}.json")
            with open(path, encoding="utf-8") as f:
                raw = json.load(f)
            self.assertEqual(raw.get("archetype"), arch_name)
            self.assertIs(raw.get("experimental"), exp_flag, f"{sname} experimental 标记不符预期")
            if exp_flag:
                self.assertEqual(raw.get("version"), "0.15.0-exp")
            else:
                self.assertFalse(str(raw.get("version", "")).endswith("-exp"))
            w = raw.get("weights", {})
            for dk in DEAD_STRATEGY_KEYS:
                self.assertNotIn(dk, w, f"{sname} 仍含死键 {dk}")
            for rk in REQUIRED_NEW_WEIGHT_KEYS:
                self.assertIn(rk, w, f"{sname} 缺少校准键 {rk}")
            self.assertIn(extra_key, w)

            # 六维严格 1.0 & 红线参数
            sbv = w["stat_base_value"]
            for stat_id in ("101", "102", "103", "104", "105", "106"):
                self.assertEqual(float(sbv[stat_id]), 1.0)
            self.assertLessEqual(float(w["supactor_rainbow_bonus"]), 2.0)
            self.assertEqual(float(w["under_cap_catchup_bonus"]), 1.0)
            self.assertEqual(float(w["teammate_head_bonus"]), 0.0)
            self.assertTrue(raw.get("weekend_activity_rules", {}).get("fixed_schedule_lookahead"))

    # ------------------------------------------------------------------
    # 2. calc_keep_gold_ev 三非训练流全周次 × 开关 × g ∈ [0..700] 凹性与单调性
    # ------------------------------------------------------------------
    def test_keep_gold_ev_all_weeks_switches_concave_and_monotone(self) -> None:
        exp_rounds_by_week = (6, 13, 20, 27, 34, 41)
        g_grid = list(range(0, 1001, 5))
        for sname in ("store_flow", "gacha_flow", "minigame_flow"):
            strat = self.strats[sname]
            lineup_opts = (
                (
                    ([], {}),
                    ([1029], {1029: {102901: 5}}),
                    ([1029, 1037], {1029: {102901: 5}, 1037: {103701: 5}}),
                    ([1029, 1037, 1036], {1029: {102901: 6, 10292: 1}, 1037: {103701: 6, 10372: 1}, 1036: {103601: 6, 10361: 1, 10362: 1}}),
                )
                if sname == "gacha_flow"
                else (([], {}),)
            )
            for er in exp_rounds_by_week:
                for note_done in (False, True):
                    for sat_printer in (False, True):
                        for tms, ctals in lineup_opts:
                            for end_ps in (None, 64, 72, 110):
                                st = _make_state(
                                    main_id=1002,
                                    teammates=tms,
                                    char_talents=ctals,
                                    exp_round=er,
                                    round_no=max(1, er - 2),
                                    active_states={323} if sat_printer else set(),
                                )
                                st["note_egg_bought"] = note_done
                                vals = [
                                    ev.calc_keep_gold_ev(g, st, end_ps=end_ps, strategy=strat)
                                    for g in g_grid
                                ]
                                for i in range(1, len(vals)):
                                    self.assertGreaterEqual(
                                        vals[i],
                                        vals[i - 1] - 1e-9,
                                        f"keep_gold 非单调: {sname} er={er} note={note_done} pr={sat_printer} tms={tms} end_ps={end_ps} g={g_grid[i]}",
                                    )
                                for i in range(1, len(vals) - 1):
                                    d_left = vals[i] - vals[i - 1]
                                    d_right = vals[i + 1] - vals[i]
                                    self.assertLessEqual(
                                        d_right,
                                        d_left + 0.025,
                                        f"keep_gold 非凹: {sname} er={er} note={note_done} pr={sat_printer} tms={tms} end_ps={end_ps} g={g_grid[i]} d_l={d_left} d_r={d_right}",
                                    )

    # ------------------------------------------------------------------
    # 3. calc_stamina_potential 三非训练流全周次 × ps ∈ [0..ps_max] 凹性与单调性
    # ------------------------------------------------------------------
    def test_stamina_potential_all_weeks_concave_and_monotone(self) -> None:
        for sname in ("store_flow", "gacha_flow", "minigame_flow"):
            strat = self.strats[sname]
            for er in range(1, 49):
                for is_wk in (False, True):
                    for has_dm in (False, True):
                        for ps_max in (130, 140):
                            st = _make_state(
                                main_id=1002,
                                teammates=[1013] if has_dm else [],
                                exp_round=er,
                                ps_max=ps_max,
                                round_type=2 if is_wk else 1,
                            )
                            vals = [
                                ev.calc_stamina_potential(p, st, is_weekend=is_wk, strategy=strat)
                                for p in range(0, ps_max + 1)
                            ]
                            for p in range(1, ps_max + 1):
                                self.assertGreaterEqual(
                                    vals[p],
                                    vals[p - 1] - 1e-9,
                                    f"V_ps 非单调: {sname} er={er} wk={is_wk} dm={has_dm} ps={p}",
                                )
                            for p in range(1, ps_max):
                                d1 = vals[p] - vals[p - 1]
                                d2 = vals[p + 1] - vals[p]
                                self.assertLessEqual(
                                    d2,
                                    d1 + 1e-9,
                                    f"V_ps 非凹: {sname} er={er} wk={is_wk} dm={has_dm} ps={p} d1={d1} d2={d2}",
                                )
        # 验证 W6 决赛周 offset 减半且 target >= safe
        st_w6 = _make_state(exp_round=41, round_type=2)
        ctx_tr = ev.get_upcoming_schedule_context(st_w6, strategy=self.strats["training_flow"])
        ctx_st = ev.get_upcoming_schedule_context(st_w6, strategy=self.strats["store_flow"])
        self.assertGreaterEqual(ctx_st["target_pot_ps"], ctx_st["safe_ps_floor"])
        self.assertLess(ctx_st["target_pot_ps"], ctx_tr["target_pot_ps"])
        self.assertEqual(ctx_tr["target_pot_ps"] - ctx_st["target_pot_ps"], 9)

    # ------------------------------------------------------------------
    # 4. 商店流端到端场景 & 状态机 store_spent_gold
    # ------------------------------------------------------------------
    def test_store_flow_e2e_shop_buys_and_w1_overrides(self) -> None:
        store_strat = self.strats["store_flow"]
        talents_store = {
            1045: {104501: 5, 10451: 1, 10452: 1},
            1011: {101101: 5, 10112: 1},
            1006: {100601: 5, 10062: 1},
            1038: {103801: 5},
        }
        # 4a. W2 周日货架含打折同种多件属性书(num=2) + 白神 30 金特殊商品(30001) + 100 金酸奶 + 同心护符
        st_w2 = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            char_talents=talents_store,
            exp_round=14,
            round_no=10,
            weekend_day=2,
            ps=108,
            gold=280,
            store_items=[
                {"id": 1061, "num": 2, "price": 40},   # 弹跳秘籍 +20 × 2
                {"id": 30001, "num": 1, "price": 30},  # 白神 2★ 特殊商品
                {"id": 1141, "num": 1, "price": 100},  # 酸奶(高价回体)
                {"id": 21010, "num": 1, "price": 100}, # 同心护符
            ],
        )
        st_w2["note_egg_bought"] = True
        st_w2["store_spent_gold"] = 320
        res_w2 = ev.evaluate_weekend_and_shop(st_w2, store_strat)
        buy_map = {int(b["id"]): int(b.get("count", 1)) for b in res_w2["recommended_shop_buys"]}
        self.assertEqual(buy_map.get(30001), 1, "白神 30 金特殊商品必买")
        self.assertEqual(buy_map.get(1061), 2, "折后属性书同种多件 num=2 必须买空")
        self.assertNotIn(1141, buy_map, "高体商店流不应买 100 金酸奶")
        self.assertNotIn(21010, buy_map)

        # 4b. W5 货架有折后紫书(num=2)同样买空多件
        st_w5 = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            char_talents=talents_store,
            exp_round=35,
            round_no=25,
            weekend_day=2,
            ps=105,
            gold=320,
            store_items=[
                {"id": 1062, "num": 2, "price": 65},  # 弹跳秘籍+ × 2
                {"id": 1142, "num": 1, "price": 130}, # 酸奶+
            ],
        )
        st_w5["note_egg_bought"] = True
        st_w5["store_spent_gold"] = 350
        res_w5 = ev.evaluate_weekend_and_shop(st_w5, store_strat)
        buy_w5 = {int(b["id"]): int(b.get("count", 1)) for b in res_w5["recommended_shop_buys"]}
        self.assertEqual(buy_w5.get(1062), 2)
        self.assertNotIn(1142, buy_w5)

        # 4c. W1 见到 #60 周六补助与 #82 笔记彩蛋必拿（不受商店流压制）
        for cid, price, gold in ((60, 80, 160), (82, 120, 150)):
            with self.subTest(gasha_cfg_id=cid):
                st_w1 = _make_state(
                    main_id=1002,
                    teammates=[1045, 1011, 1006, 1038],
                    char_talents=talents_store,
                    exp_round=6,
                    round_no=6,
                    ps=110,
                    gold=gold,
                    gashapon_list=[
                        {"idx": 1, "cfg_id": cid, "price": price, "mates": 0},
                        {"idx": 2, "cfg_id": 109, "price": 60, "mates": 0},
                        {"idx": 3, "cfg_id": 110, "price": 60, "mates": 0},
                    ],
                )
                res_w1 = ev.evaluate_weekend_and_shop(st_w1, store_strat)
                self.assertEqual(res_w1["best_act"], (6, 17))
                if cid == 60:
                    self.assertIn("60", str(res_w1["scored_gashapon"][0]["cfg_id"]))

        # 4d. 无特价/无#82/#60 时，商店流周末常规打工优于普通扭蛋/街机
        st_work = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            char_talents=talents_store,
            exp_round=13,
            round_no=10,
            ps=115,
            gold=140,
        )
        res_work = ev.evaluate_weekend_and_shop(st_work, store_strat)
        self.assertEqual(res_work["best_act"][0], 8, f"商店流无好池应选 8 号打工，实际={res_work['best_act']}")

    def test_store_flow_mutex_and_state_machine_spent_gold(self) -> None:
        store_strat = self.strats["store_flow"]
        # 4e. 羽田(1011) + 清水(1023) 品质升阶互斥不叠加
        st_1011 = _make_state(main_id=1002, teammates=[1011], char_talents={1011: {101101: 5}})
        st_1023 = _make_state(main_id=1002, teammates=[1023], char_talents={1023: {102301: 5}})
        st_both = _make_state(
            main_id=1002,
            teammates=[1011, 1023],
            char_talents={1011: {101101: 5}, 1023: {102301: 5}},
        )
        m_1011 = ev.calc_store_lineup_mult(st_1011, store_strat, item_tier="low")
        m_1023 = ev.calc_store_lineup_mult(st_1023, store_strat, item_tier="low")
        m_both = ev.calc_store_lineup_mult(st_both, store_strat, item_tier="low")
        self.assertEqual(m_both, max(m_1011, m_1023))

        # 4e-2. 0★羽田(1011)对金品(high/++)同样享受金→彩(+++)升阶，2★再+10%概率；清水(1023)限蓝紫对金品不升阶
        st_1011_2s = _make_state(main_id=1002, teammates=[1011], char_talents={1011: {101101: 5, 10112: 1}})
        m_1011_hi = ev.calc_store_lineup_mult(st_1011, store_strat, item_tier="high")
        m_1011_2s_hi = ev.calc_store_lineup_mult(st_1011_2s, store_strat, item_tier="high")
        m_1023_hi = ev.calc_store_lineup_mult(st_1023, store_strat, item_tier="high")
        self.assertGreater(m_1011_hi, 1.15)
        self.assertGreater(m_1011_2s_hi, m_1011_hi)
        self.assertEqual(m_1023_hi, 1.0)
        # 同价 30 金雪原货架：31017 偶然饮料++(+30金品) 必须严格高于 31027 防守秘籍(+20蓝品)
        st_bliz_cmp = _make_state(
            main_id=1041,
            teammates=[1011, 1019, 1038, 1045],
            char_talents={1011: {101101: 5}, 1038: {103801: 4}, 1041: {104101: 5}},
        )
        st_bliz_cmp["chapter_cfg_id"] = 6
        st_bliz_cmp["exp_round"] = 14
        st_bliz_cmp["props"] = {101: 1076, 102: 1277, 103: 1047, 104: 1057, 105: 614, 106: 850}
        st_bliz_cmp["store_ppa"] = {2: 20}
        ev_drink = ev.calc_shop_stat_item_ev(31017, st_bliz_cmp, store_strat, cnt=1)["ev"]
        ev_def = ev.calc_shop_stat_item_ev(31027, st_bliz_cmp, store_strat, cnt=1)["ev"]
        self.assertGreater(ev_drink, ev_def + 5.0)

        # 4e-3. 实机 effect_list (source_type=3) 同步识别 2★降旗(1038002)/2★名雪(1019002)心结，0★羽田(101181/101182)零误判
        st_hk = esm.make_initial_state()
        st_hk["main_char_id"] = 1041
        st_hk["teammate_char_ids"] = [1011, 1019, 1038, 1045]
        st_hk["char_talents"] = {1038: {103801: 4}, 1011: {101101: 5}}
        esm.update_state_from_token(
            st_hk,
            """[EDU_MODEL] 更新育成数据 {
              effect_list = {
                [1] = {effect_cfg_id = 1038001, effect_type = 18, source_data = {source_id = 1038, source_type = 3}},
                [2] = {effect_cfg_id = 1038002, effect_type = 170, source_data = {source_id = 1038, source_type = 3}},
                [3] = {effect_cfg_id = 1019002, effect_type = 61, source_data = {source_id = 1019, source_type = 3}},
                [4] = {effect_cfg_id = 101182, effect_type = 105, source_data = {source_id = 1011, source_type = 3}},
                [5] = {effect_cfg_id = 1041147, effect_type = 96, source_data = {source_id = 1041, source_type = 3}}
              }
            }""",
        )
        self.assertEqual(st_hk["char_talents"][1038].get(10382), 1)
        self.assertEqual(st_hk["char_talents"][1019].get(10192), 1)
        self.assertNotIn(10112, st_hk["char_talents"].get(1011, {}))
        self.assertNotIn(10411, st_hk["char_talents"].get(1041, {}))
        # 2★ 降旗(+65%) 商店倍率应严格高于 0★ 降旗(+50%)
        st_hk_0s = esm.clone_state_snapshot(st_hk)
        st_hk_0s["char_talents"][1038].pop(10382, None)
        self.assertGreater(
            ev.calc_store_lineup_mult(st_hk, store_strat, item_tier="high"),
            ev.calc_store_lineup_mult(st_hk_0s, store_strat, item_tier="high"),
        )

        # 4f. edu_state_machine store_spent_gold 防假阳性 & 同店减库零双计
        st_sm = esm.make_initial_state()
        st_sm["gold"] = 300
        # 假阳性 A：仅 edu_store_open_status=true（未打开 edu_store_view），抽扭蛋扣 120 金不能算商店消费
        esm.update_state_from_token(
            st_sm,
            "edu_store_info = { edu_store_open_status = true, items_data = { [1] = {edu_item_id = 1001, edu_item_num = 1, edu_item_price = { {key = 1, value = 30} }} } }",
        )
        esm.update_state_from_token(st_sm, "currency_list = { {key = 1, value = 180} }")
        self.assertEqual(st_sm["store_spent_gold"], 0)
        # 假阳性 B：跨周刷店含共享 1001 且旧货下架，不能把下架商品算作消费
        esm.update_state_from_token(
            st_sm,
            "edu_store_info = { edu_store_open_status = true, items_data = { "
            "[1] = {edu_item_id = 1001, edu_item_num = 1, edu_item_price = { {key = 1, value = 30} }}, "
            "[2] = {edu_item_id = 1063, edu_item_num = 1, edu_item_price = { {key = 1, value = 120} }} } }",
        )
        esm.update_state_from_token(
            st_sm,
            "edu_store_info = { edu_store_open_status = true, items_data = { "
            "[1] = {edu_item_id = 1001, edu_item_num = 1, edu_item_price = { {key = 1, value = 30} }}, "
            "[2] = {edu_item_id = 1051, edu_item_num = 1, edu_item_price = { {key = 1, value = 40} }} } }",
        )
        self.assertEqual(st_sm["store_spent_gold"], 0)
        # 真购买：打开 edu_store_view 扣金 + 同店减库分包，不能双计
        st_sm["active_ui_views"].add("ui.view.education.edu_store.edu_store_view")
        esm.update_state_from_token(st_sm, "currency_list = { {key = 1, value = 140} }")
        esm.update_state_from_token(
            st_sm,
            "edu_store_info = { edu_store_open_status = true, items_data = { "
            "[1] = {edu_item_id = 1001, edu_item_num = 1, edu_item_price = { {key = 1, value = 30} }} } }",
        )
        self.assertEqual(st_sm["store_spent_gold"], 40)
        snap = esm.clone_state_snapshot(st_sm)
        self.assertEqual(snap["store_spent_gold"], 40)
        st_sm["exp_round"] = 20
        esm.update_state_from_token(st_sm, "experience_round = 1")
        self.assertEqual(st_sm["store_spent_gold"], 0)

    # ------------------------------------------------------------------
    # 5. 扭蛋流端到端场景
    # ------------------------------------------------------------------
    def test_gacha_flow_e2e_physics_chain_and_mutex(self) -> None:
        gacha_strat = self.strats["gacha_flow"]
        talents_gacha = {
            1029: {102901: 5, 10292: 1},
            1021: {102101: 5, 10212: 1},
            1036: {103601: 5, 10361: 1, 10362: 1},
            1037: {103701: 5, 10371: 1, 10372: 1},
        }
        # 5a. 低金(130)带羽濑川：无好蛋且缺弹药时先选重打工攒钱
        st_low = _make_state(
            main_id=1002,
            teammates=[1029, 1021, 1036, 1037],
            char_talents=talents_gacha,
            exp_round=13,
            round_no=10,
            ps=115,
            gold=130,
        )
        res_low = ev.evaluate_weekend_and_shop(st_low, gacha_strat)
        self.assertEqual(res_low["best_act"], (8, 20))

        # 5b. 高金(360)满弹药：连抽压倒街机（周六扭蛋连抽总分远高于街机；周日直接首选 6 号扭蛋）
        st_hi = _make_state(
            main_id=1002,
            teammates=[1029, 1021, 1036, 1037],
            char_talents=talents_gacha,
            exp_round=13,
            round_no=10,
            ps=110,
            gold=360,
            gashapon_list=[
                {"idx": 1, "cfg_id": 1126, "price": 80, "mates": 1},
                {"idx": 2, "cfg_id": 109, "price": 60, "mates": 0},
                {"idx": 3, "cfg_id": 110, "price": 60, "mates": 0},
            ],
        )
        res_hi = ev.evaluate_weekend_and_shop(st_hi, gacha_strat)
        self.assertIn("连抽", res_hi["act_ev_map"][(6, 17)]["compact"])
        self.assertGreater(
            res_hi["act_ev_map"][(6, 17)]["total_ev"],
            res_hi["act_ev_map"][(3, 6)]["total_ev"] + 50.0,
        )
        st_hi_sun = dict(st_hi, exp_round=14, weekend_day=2, ps=85)
        res_hi_sun = ev.evaluate_weekend_and_shop(st_hi_sun, gacha_strat)
        self.assertEqual(res_hi_sun["best_act"], (6, 17))

        # 5c. #104 锁训爆发蛋在扭蛋流下为高正分而非负分
        ev_104, _, _ = ev.calc_gashapon_dynamic_ev(104, 100, 0, st_hi, strategy=gacha_strat)
        self.assertGreater(ev_104, 150.0)

        # 5d. 连抽严守 #82 120 金底仓 & 扣款防双花
        prof = ev.calc_gacha_lineup_profile(st_hi, gacha_strat)
        # gold_after_sat=180 -> 扣 120 底仓只剩 60 可自由连抽（step_cost=65 时不应在周六透支底仓）
        kg_fn = lambda rem_g, *, note_egg_bought=None: ev.calc_keep_gold_ev(
            rem_g, st_hi, strategy=gacha_strat
        )
        ev_at_180, cost_at_180 = ev._eval_gacha_chain_addon(
            180, st_hi, gacha_strat, kg_fn, prof, gasha_disc=False, note_egg_bought=False, is_sunday=False
        )
        self.assertEqual((ev_at_180, cost_at_180), (0.0, 0.0))
        ev_at_300, cost_at_300 = ev._eval_gacha_chain_addon(
            300, st_hi, gacha_strat, kg_fn, prof, gasha_disc=False, note_egg_bought=False, is_sunday=False
        )
        self.assertGreater(ev_at_300, 0.0)
        self.assertLessEqual(cost_at_300, 300 - 120 + 1e-6)

        # 5e. 羽濑川(1029) + 春澄(1025) 连抽互斥不叠加
        st_has = _make_state(main_id=1002, teammates=[1029], char_talents={1029: {102901: 5}})
        st_har = _make_state(main_id=1002, teammates=[1025], char_talents={1025: {102501: 5}})
        st_both = _make_state(
            main_id=1002,
            teammates=[1029, 1025],
            char_talents={1029: {102901: 5}, 1025: {102501: 5}},
        )
        p_has = ev.calc_gacha_lineup_profile(st_has, gacha_strat)
        p_har = ev.calc_gacha_lineup_profile(st_har, gacha_strat)
        p_both = ev.calc_gacha_lineup_profile(st_both, gacha_strat)
        self.assertEqual(p_both["chain_probs"], p_has["chain_probs"])
        self.assertGreater(sum(p_has["chain_probs"]), sum(p_har["chain_probs"]))

        # 5f. 野上(1037) 周五(exp_r%7==5)与 2★(9,16,30)额外出行日倍率生效
        st_nog_sat = _make_state(
            main_id=1002, teammates=[1037], char_talents={1037: {103701: 5, 10372: 1}}, exp_round=13
        )
        st_nog_fri = _make_state(
            main_id=1002, teammates=[1037], char_talents={1037: {103701: 5, 10372: 1}}, exp_round=12
        )
        st_nog_r16 = _make_state(
            main_id=1002, teammates=[1037], char_talents={1037: {103701: 5, 10372: 1}}, exp_round=16
        )
        p_sat = ev.calc_gacha_lineup_profile(st_nog_sat, gacha_strat)
        p_fri = ev.calc_gacha_lineup_profile(st_nog_fri, gacha_strat)
        p_r16 = ev.calc_gacha_lineup_profile(st_nog_r16, gacha_strat)
        self.assertFalse(p_sat["is_nogami_extra_day"])
        self.assertTrue(p_fri["is_nogami_extra_day"])
        self.assertTrue(p_r16["is_nogami_extra_day"])
        self.assertGreater(p_fri["stat_mult"], p_sat["stat_mult"])
        self.assertGreater(p_r16["stat_mult"], p_sat["stat_mult"])

        # 5g. 和歌(1036) 12/3 真值：在扭蛋流提倍率+1★降盲抽价，在商店流不产生商店倍率
        st_1036_g = _make_state(
            main_id=1002, teammates=[1036], char_talents={1036: {103601: 5, 10361: 1, 10362: 1}}
        )
        p_1036 = ev.calc_gacha_lineup_profile(st_1036_g, gacha_strat)
        self.assertGreater(p_1036["stat_mult"], 1.3)
        self.assertLessEqual(p_1036["avg_blind_cost"], 72.0)
        self.assertLess(p_1036["avg_blind_cost"], 85.0)
        # 商店流带有 1036 应等同于无商店角色回退，不能因 characters.json 旧文本吃商店加成
        st_1036_base = _make_state(main_id=1002, teammates=[])
        self.assertEqual(
            ev.calc_store_lineup_mult(st_1036_g, self.strats["store_flow"]),
            ev.calc_store_lineup_mult(st_1036_base, self.strats["store_flow"]),
        )

    # ------------------------------------------------------------------
    # 6. 小游戏流端到端场景 & 状态机 minigame_play_cnt
    # ------------------------------------------------------------------
    def test_minigame_flow_e2e_stack_double_arcade_and_monotone(self) -> None:
        mg_strat = self.strats["minigame_flow"]
        talents_mg = {
            1022: {102201: 5, 10222: 1},
            1039: {103901: 5, 10392: 1},
            1018: {101801: 5},
            1015: {101501: 5},
            1042: {104201: 5, 10422: 1},
            1017: {101701: 5},
        }
        # 6a. W2 #96 小游戏强化蛋显著高于训练流估值
        st_w2 = _make_state(
            main_id=1002,
            teammates=[1022, 1039, 1018, 1015],
            char_talents=talents_mg,
            exp_round=13,
            round_no=10,
            ps=110,
            gold=280,
        )
        ev_96_mg, _, _ = ev.calc_gashapon_dynamic_ev(96, 80, 0, st_w2, strategy=mg_strat)
        ev_96_tr, _, _ = ev.calc_gashapon_dynamic_ev(96, 80, 0, st_w2, strategy=self.strats["training_flow"])
        self.assertGreater(ev_96_mg, ev_96_tr + 120.0)

        # 6b. 稻叶+林原叠层期权生效，且满层(9层)及 W7(exp_r>=43)严格归 0
        st_w2["minigame_play_cnt"] = 2
        prof_w2 = ev.calc_minigame_lineup_profile(st_w2, mg_strat)
        self.assertGreater(prof_w2["stack_option_ev"], 20.0)

        st_capped = dict(st_w2, minigame_play_cnt=9)
        prof_cap = ev.calc_minigame_lineup_profile(st_capped, mg_strat)
        self.assertEqual(prof_cap["stack_option_ev"], 0.0)

        st_w7 = dict(st_w2, exp_round=48, minigame_play_cnt=2)
        prof_w7 = ev.calc_minigame_lineup_profile(st_w7, mg_strat)
        self.assertEqual(prof_w7["stack_option_ev"], 0.0)

        # 6c. 蓝台(45金+60)性价比(EV/金)与金台(85金+100)净EV均优于普通紫台(65金+70)
        st_late = _make_state(
            main_id=1002,
            teammates=[1022, 1039, 1018, 1015, 1017],
            char_talents=talents_mg,
            exp_round=34,
            round_no=25,
            ps=115,
            gold=200,
        )
        st_late["minigame_play_cnt"] = 5
        ev_blue, _, _ = ev.calc_minigame_dynamic_ev(1, 45, 0, st_late, mg_strat)
        ev_purple, _, _ = ev.calc_minigame_dynamic_ev(2, 65, 0, st_late, mg_strat)
        ev_gold, _, _ = ev.calc_minigame_dynamic_ev(3, 85, 0, st_late, mg_strat)
        kg = lambda g: ev.calc_keep_gold_ev(g, st_late, strategy=mg_strat)
        net_blue = ev_blue - (kg(200) - kg(155))
        net_purple = ev_purple - (kg(200) - kg(135))
        net_gold = ev_gold - (kg(200) - kg(115))
        self.assertGreater(net_blue / 45.0, net_purple / 65.0)
        self.assertGreater(net_gold, net_purple)

        # 6d. 无特价周末开放 sat_minigame -> sun_minigame 双街机路线
        st_dbl = _make_state(
            main_id=1002,
            teammates=[1022, 1039, 1018, 1015],
            char_talents=talents_mg,
            exp_round=20,
            round_no=14,
            ps=115,
            gold=320,
        )
        st_dbl["note_egg_bought"] = True
        st_dbl["minigame_play_cnt"] = 2
        res_dbl = ev.evaluate_weekend_and_shop(st_dbl, mg_strat)
        self.assertIn((3, 6), res_dbl["act_ev_map"])
        self.assertEqual(res_dbl["best_act"], (3, 6))
        self.assertIn("周日街机", res_dbl["best_compact"])

        # 6e. 预算单调性 (PROP-02): W2 / W3 / W5 gold=40..480 (step 20) 严格单调非减
        for er_m in (13, 20, 34):
            prev_best = -1e9
            for g in range(40, 481, 20):
                st_m = _make_state(
                    main_id=1002,
                    teammates=[1022, 1039, 1018, 1015],
                    char_talents=talents_mg,
                    exp_round=er_m,
                    round_no=max(1, er_m - 2),
                    ps=110,
                    gold=g,
                )
                r_m = ev.evaluate_weekend_and_shop(st_m, mg_strat)
                self.assertGreaterEqual(
                    r_m["best_ev"],
                    prev_best - 1e-6,
                    f"PROP-02 违背: minigame er={er_m} gold={g} best_ev={r_m['best_ev']} < prev={prev_best}",
                )
                prev_best = r_m["best_ev"]

        # 6f. 状态机 minigame_play_cnt 追踪（cs_start_games / cs_games_result / sc_games_result 与新局清零）
        st_cnt = esm.make_initial_state()
        esm.update_ui_state_from_line(st_cnt, "request_call:    education.cs_start_games    {index = 1}\n")
        self.assertEqual(st_cnt["minigame_play_cnt"], 1)
        esm.update_state_from_token(st_cnt, "dispatch: education.sc_games_result { game_cfg_id = 12 }")
        self.assertEqual(st_cnt["minigame_play_cnt"], 2)
        snap_cnt = esm.clone_state_snapshot(st_cnt)
        self.assertEqual(snap_cnt["minigame_play_cnt"], 2)
        st_cnt["exp_round"] = 20
        esm.update_state_from_token(st_cnt, "experience_round = 1")
        self.assertEqual(st_cnt["minigame_play_cnt"], 0)

    # ------------------------------------------------------------------
    # 7. 平日四拖一场景（哨子+经理 > 单彩爆 / 白圈让位 6 号意识 / 周五低体保打工 / 剧情选金）
    # ------------------------------------------------------------------
    def test_weekday_low_synergy_whistle_manager_rest6_friday_and_story_gold(self) -> None:
        store_strat = self.strats["store_flow"]
        # 7a. 四拖一：哨子+经理同框(无彩爆) > 无经理无哨子单彩爆；普通白圈让位于 6 号意识回体
        st_wk = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=10,
            round_no=7,
            round_type=1,
            weekend_day=0,
            ps=82,
            gold=160,
        )
        st_wk["supactor_trammel"] = {11004: 60, 11008: 100, 11012: 100}
        cmds_7a = [
            _make_cmd(
                1,
                {101: 22, 105: 7},
                sup_cards=[{"card_id": 11004, "val": 0}],
                sup_count=1,
                is_manager=True,
                ps=-20,
            ),
            _make_cmd(
                2,
                {102: 26, 106: 8},
                sup_cards=[{"card_id": 11008, "val": 2}],
                sup_count=1,
                rainbow_count=1,
                is_manager=False,
                ps=-20,
            ),
            _make_cmd(3, {103: 18, 101: 6}, ps=-20),
            _make_cmd(4, {104: 18, 102: 6}, ps=-20),
            _make_cmd(5, {105: 18, 103: 6}, ps=-20),
            _make_cmd(6, {106: 18, 104: 6}, ps=4),
        ]
        scored_7a = ev.score_training_turn(st_wk, cmds_7a, store_strat)
        by_idx = {x["idx"]: x["score"] for x in scored_7a}
        self.assertGreater(by_idx[1], by_idx[2], "四拖一哨子+经理同框应压过无经理单彩爆")
        self.assertGreater(by_idx[6], by_idx[3], "四拖一普通垃圾白圈应让位于 6 号意识回体")

        # 7b. 周五低体保周末打工：store_flow 下 friday_work_ps_floor=25，exp_r=12, ps=38 时
        #     1 号常规耗体(-22->16<25)吃周五打工底线惩罚被 6 号回体反超；而健康高体 ps=60(-22->38>=25)不误触发底线惩罚
        st_fri = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=12,
            round_no=9,
            round_type=1,
            weekend_day=0,
            ps=38,
            gold=140,
        )
        cmds_fri = [
            _make_cmd(1, {101: 22, 105: 7}, mate_ids=[1045], mate_count=1, ps=-22),
            _make_cmd(2, {102: 18, 106: 6}, ps=-20),
            _make_cmd(3, {103: 18, 101: 6}, ps=-20),
            _make_cmd(4, {104: 18, 102: 6}, ps=-20),
            _make_cmd(5, {105: 18, 103: 6}, ps=-20),
            _make_cmd(6, {106: 16, 104: 6}, ps=4),
        ]
        scored_fri = ev.score_training_turn(st_fri, cmds_fri, store_strat)
        fri_scores = {x["idx"]: x["score"] for x in scored_fri}
        self.assertGreater(fri_scores[6], fri_scores[1], "周五低体保打工(ps=38->16<25)应使 6 号回体压过低价值耗体训")
        st_fri_hi = dict(st_fri, ps=60)
        scored_fri_hi = ev.score_training_turn(st_fri_hi, cmds_fri, store_strat)
        fri_hi_1 = next(x for x in scored_fri_hi if x["idx"] == 1)
        self.assertNotIn("周五保打工", str(fri_hi_1.get("reasons") or ""))

        # 7c. 剧情事件高体时选金币（#70 器材70熟练事件，ps=126 时选3(+40金) > 选1(+40体)）
        st_ev = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=11,
            round_no=8,
            round_type=1,
            weekend_day=0,
            ps=126,
            ps_max=130,
            gold=140,
        )
        ev_res = ev.evaluate_story_event("70", "器材加成-70熟练度", st_ev, store_strat, self.event_db)
        opt_scores = {int(o["b_idx"]): o["ev"] for o in ev_res["scored_options"]}
        self.assertGreater(opt_scores[3], opt_scores[1], "高体溢出期商店流剧情事件应选金币而非溢出回体")

    # ------------------------------------------------------------------
    # 8. PROP-06 势能蛋守恒 & 默认 training_flow 对非训练流阵容完全中性
    # ------------------------------------------------------------------
    def test_prop06_potential_eggs_and_training_flow_neutrality(self) -> None:
        tr_strat = self.strats["training_flow"]
        st_non_tr_lineup = _make_state(
            main_id=1002,
            teammates=[1045, 1029, 1022, 1036],
            char_talents={
                1045: {104501: 5, 10451: 1, 10452: 1},
                1029: {102901: 5, 10292: 1},
                1022: {102201: 5, 10222: 1},
                1036: {103601: 5, 10361: 1, 10362: 1},
            },
            exp_round=13,
            round_no=10,
            ps=95,
            gold=200,
        )
        # training_flow 下 3 大流派物理纯函数严格返回中性元
        self.assertEqual(ev.calc_store_lineup_mult(st_non_tr_lineup, tr_strat), 1.0)
        gp_tr = ev.calc_gacha_lineup_profile(st_non_tr_lineup, tr_strat)
        self.assertEqual(gp_tr["stat_mult"], 1.0)
        self.assertEqual(gp_tr["chain_probs"], [])
        mp_tr = ev.calc_minigame_lineup_profile(st_non_tr_lineup, tr_strat)
        self.assertEqual(mp_tr["flat_add"], 0.0)
        self.assertEqual(mp_tr["pct_mult"], 1.0)
        self.assertEqual(mp_tr["stack_option_ev"], 0.0)

        # training_flow 下带 1045/1029/1022/1036 与替换为无任何非训练特征的白板陪练(如 1005/1008/1014/1024)在扭蛋 #107/#22/#23/#82 上 0 漂移
        st_plain = _make_state(
            main_id=1002,
            teammates=[1005, 1008, 1014, 1024],
            exp_round=13,
            round_no=10,
            ps=95,
            gold=200,
        )
        for egg_id, price in ((82, 120), (107, 100), (22, 60), (23, 80), (24, 120)):
            e1, _, _ = ev.calc_gashapon_dynamic_ev(egg_id, price, 0, st_non_tr_lineup, strategy=tr_strat)
            e2, _, _ = ev.calc_gashapon_dynamic_ev(egg_id, price, 0, st_plain, strategy=tr_strat)
            self.assertEqual(e1, e2, f"training_flow 对非训练流阵容 {egg_id} 发生漂移")

        # PROP-06：四流派下 #107/#22/#23/#24 不受 gacha stat_mult / arch_gasha_mult 缩放，#107 严格等于 ΔV_ps(130->140) 语义
        for sname in ("training_flow", "store_flow", "gacha_flow", "minigame_flow"):
            strat = self.strats[sname]
            st_130 = _make_state(
                main_id=1002,
                teammates=[1029, 1021, 1036, 1037],
                char_talents={1029: {102901: 5, 10292: 1}, 1021: {102101: 5, 10212: 1}},
                exp_round=13,
                round_no=10,
                ps=130,
                ps_max=130,
                gold=220,
                gashapon_list=[
                    {"idx": 1, "cfg_id": 107, "price": 100, "mates": 0},
                    {"idx": 2, "cfg_id": 22, "price": 60, "mates": 0},
                    {"idx": 3, "cfg_id": 23, "price": 80, "mates": 0},
                ],
            )
            st_130_plain = _make_state(
                main_id=1002,
                teammates=[],
                exp_round=13,
                round_no=10,
                ps=130,
                ps_max=130,
                gold=220,
                gashapon_list=st_130["gashapon_list"],
            )
            ev_107_dyn, _, _ = ev.calc_gashapon_dynamic_ev(107, 100, 0, st_130, strategy=strat)
            ev_107_plain, _, _ = ev.calc_gashapon_dynamic_ev(107, 100, 0, st_130_plain, strategy=strat)
            self.assertEqual(ev_107_dyn, ev_107_plain, f"{sname} #107 不应受扭蛋流角色倍率缩放")
            res_p = ev.evaluate_weekend_and_shop(st_130, strat)
            scored_107 = next(x for x in res_p["scored_gashapon"] if x["cfg_id"] == 107)
            self.assertEqual(scored_107["ev"], ev_107_dyn, f"{sname} #107 不得被外层再次乘倍率")

    # ------------------------------------------------------------------
    # 9. 第 3 刀：平日商店流派适配（拆分为阵容识别 / 同心与绊卡 / 商店流属性货与白神 30001）
    # ------------------------------------------------------------------
    def test_detect_lineup_archetype_v3_profiles(self) -> None:
        st_strat = self.strats["store_flow"]
        ga_strat = self.strats["gacha_flow"]
        mg_strat = self.strats["minigame_flow"]

        st_store_new = _make_state(main_id=1002, teammates=[1006, 1038, 1016, 1010])
        arch_st = ev.detect_lineup_archetype(st_store_new, st_strat)
        self.assertEqual(arch_st["work_ev_bonus"], 4.0)
        self.assertEqual(arch_st["core_names"], ["降旗", "洺瑶", "雨森"])
        self.assertGreater(arch_st["keep_gold_mult"], 1.2)

        st_gacha_new = _make_state(
            main_id=1002,
            teammates=[1036, 1004, 1025, 1003],
            char_talents={1036: {103601: 5, 10361: 1, 10362: 1}},
        )
        arch_ga = ev.detect_lineup_archetype(st_gacha_new, ga_strat)
        self.assertEqual(arch_ga["core_names"], ["和歌", "和泉", "春澄"])
        gp_ga = ev.calc_gacha_lineup_profile(st_gacha_new, ga_strat)
        self.assertEqual(arch_ga["gasha_ev_mult"], round(gp_ga["stat_mult"], 3))

        st_mg_new = _make_state(main_id=1002, teammates=[1022, 1039, 1018, 1015])
        arch_mg = ev.detect_lineup_archetype(st_mg_new, mg_strat)
        mp_mg = ev.calc_minigame_lineup_profile(st_mg_new, mg_strat)
        self.assertEqual(
            arch_mg["minigame_ev_mult"],
            round(mp_mg["pct_mult"] * (100.0 + mp_mg["flat_add"]) / 100.0, 3),
        )

    def test_weekday_shop_amity_charm_and_bond_archetype_adaptation(self) -> None:
        tr_strat = self.strats["training_flow"]
        st_strat = self.strats["store_flow"]
        ga_strat = self.strats["gacha_flow"]
        mg_strat = self.strats["minigame_flow"]

        # 9b. 同心护符 (21010, 100 金)：训练流多合训推荐，三大非训练流三端均不推荐
        st_tx = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=10,
            round_no=7,
            round_type=1,
            weekend_day=0,
            ps=95,
            gold=280,
            store_items=[{"id": 21010, "num": 1, "price": 100}],
        )
        cmds_tx = [
            _make_cmd(1, {101: 28, 105: 8}, mate_ids=[1045, 1011], mate_count=2, ps=-20),
            _make_cmd(2, {102: 18, 106: 6}, ps=-20),
            _make_cmd(3, {103: 18, 101: 6}, ps=-20),
            _make_cmd(4, {104: 18, 102: 6}, ps=-20),
            _make_cmd(5, {105: 18, 103: 6}, ps=-20),
            _make_cmd(6, {106: 16, 104: 6}, ps=4),
        ]
        scored_tr = ev.score_training_turn(st_tx, cmds_tx, tr_strat)
        tip_tr = ev.format_weekday_shop_tip(st_tx, scored_tr[0]["score"], tr_strat, scored_tr)
        hud_tr = "\n".join(ev.format_weekday_hud_tips(st_tx, scored_tr, include_shop=True, strategy=tr_strat))
        bdg_tr = ev.extract_weekday_shop_badge(st_tx, scored_tr, strategy=tr_strat)
        self.assertIn("同心护符", tip_tr)
        self.assertIn("同心护符", hud_tr)
        self.assertIn("同心护符", bdg_tr)

        for non_tr in (st_strat, ga_strat, mg_strat):
            sc_non = ev.score_training_turn(st_tx, cmds_tx, non_tr)
            tip_non = ev.format_weekday_shop_tip(st_tx, sc_non[0]["score"], non_tr, sc_non)
            hud_non = "\n".join(ev.format_weekday_hud_tips(st_tx, sc_non, include_shop=True, strategy=non_tr))
            bdg_non = ev.extract_weekday_shop_badge(st_tx, sc_non, strategy=non_tr)
            self.assertNotIn("同心护符", tip_non)
            self.assertNotIn("同心护符", hud_non)
            self.assertNotIn("同心护符", bdg_non)

        # 9c. eval_shop_bond_buy_advice：训练流 0 漂移(0.48)，非训练流走真实留金边际差分
        st_bond = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=17,  # W3
            round_no=12,
            round_type=1,
            weekend_day=0,
            ps=95,
            gold=200,
        )
        st_bond["supactor_trammel"] = {11004: 60, 11008: 60, 11012: 60}
        b_tr = ev.eval_shop_bond_buy_advice(1112, 105, st_bond, strategy=tr_strat)
        b_st = ev.eval_shop_bond_buy_advice(1112, 105, st_bond, strategy=st_strat)
        self.assertEqual(b_tr["gold_unit_ev"], 0.48)
        self.assertGreater(b_st["gold_unit_ev"], b_tr["gold_unit_ev"])

    def test_weekday_store_flow_stat_and_shirakami_buy_advice(self) -> None:
        tr_strat = self.strats["training_flow"]
        st_strat = self.strats["store_flow"]
        ga_strat = self.strats["gacha_flow"]
        mg_strat = self.strats["minigame_flow"]
        cmds_tx = [
            _make_cmd(1, {101: 28, 105: 8}, mate_ids=[1045, 1011], mate_count=2, ps=-20),
            _make_cmd(2, {102: 18, 106: 6}, ps=-20),
            _make_cmd(3, {103: 18, 101: 6}, ps=-20),
            _make_cmd(4, {104: 18, 102: 6}, ps=-20),
            _make_cmd(5, {105: 18, 103: 6}, ps=-20),
            _make_cmd(6, {106: 16, 104: 6}, ps=4),
        ]

        # 9d. 商店流专属平日属性货与白神 30001..30060 提示（三端 + 120 金底仓/650金任务守卫 + R09 刷店放宽）
        st_wk_shop = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            char_talents={1045: {104501: 5, 10451: 1, 10452: 1}, 1011: {101101: 5, 10112: 1}, 1006: {100601: 5, 10062: 1}},
            exp_round=10,
            round_no=7,
            round_type=1,
            weekend_day=0,
            ps=98,
            gold=280,
            store_items=[
                {"id": 1061, "num": 1, "price": 40},
                {"id": 30001, "num": 1, "price": 30},
            ],
        )
        st_wk_shop["store_spent_gold"] = 320
        for other_strat in (tr_strat, ga_strat, mg_strat):
            self.assertIsNone(
                ev.eval_weekday_store_stat_buy_advice(st_wk_shop, st_wk_shop["store_items"], strategy=other_strat)
            )
        adv_wk = ev.eval_weekday_store_stat_buy_advice(st_wk_shop, st_wk_shop["store_items"], strategy=st_strat)
        self.assertIsNotNone(adv_wk)
        self.assertEqual(adv_wk["best"]["id"], 30001)
        self.assertEqual(adv_wk["best"]["level"], "必买")
        self.assertEqual(adv_wk["best"]["ev"], 95.0)

        sc_wk = ev.score_training_turn(st_wk_shop, cmds_tx, st_strat)
        tip_wk = ev.format_weekday_shop_tip(st_wk_shop, sc_wk[0]["score"], st_strat, sc_wk)
        hud_wk = "\n".join(ev.format_weekday_hud_tips(st_wk_shop, sc_wk, include_shop=True, strategy=st_strat))
        bdg_wk = ev.extract_weekday_shop_badge(st_wk_shop, sc_wk, strategy=st_strat)
        self.assertIn("必买", tip_wk)
        for out_txt in (tip_wk, hud_wk, bdg_wk):
            self.assertIn("30001", out_txt)
            self.assertIn("30金", out_txt)
        # HUD 与右上角胶囊去冗余动词（必买/商店流）
        self.assertNotIn("必买", hud_wk)
        self.assertNotIn("必买", bdg_wk)
        self.assertNotIn("商店流", bdg_wk)

        # R09 刷店前(exp_r=9) 门槛放宽至 2.0，R10(exp_r=10) 仍需 >= 6.0
        st_r09 = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006],
            char_talents={1045: {104501: 5}, 1011: {101101: 5}, 1006: {100601: 5}},
            exp_round=9,
            round_no=6,
            round_type=1,
            weekend_day=0,
            ps=98,
            gold=280,
            store_items=[{"id": 1061, "num": 1, "price": 50}],
        )
        adv_r09 = ev.eval_weekday_store_stat_buy_advice(st_r09, st_r09["store_items"], strategy=st_strat)
        if adv_r09 is not None:
            self.assertTrue(adv_r09["is_refresh_day"])
            self.assertEqual(adv_r09["min_net_ev"], 2.0)
        # 用精确边界校验 R09 (net_ev 2..6) 推荐而 R10 过滤
        st_r09_edge = _make_state(
            main_id=1002,
            teammates=[],
            exp_round=9,
            round_no=6,
            round_type=1,
            weekend_day=0,
            ps=98,
            gold=280,
            store_items=[{"id": 1061, "num": 1, "price": 50}],
        )
        # 无阵容角色时 fallback=1.45*1.07 => 1061(+20) ~31.0 EV, 50金机会成本 ~26 EV => net_ev ~5.0 ∈ [2.0, 6.0)
        adv_edge_r09 = ev.eval_weekday_store_stat_buy_advice(st_r09_edge, st_r09_edge["store_items"], strategy=st_strat)
        st_r10_edge = dict(st_r09_edge, exp_round=10, round_no=7)
        adv_edge_r10 = ev.eval_weekday_store_stat_buy_advice(st_r10_edge, st_r10_edge["store_items"], strategy=st_strat)
        self.assertIsNotNone(adv_edge_r09)
        self.assertGreaterEqual(adv_edge_r09["best"]["net_ev"], 2.0)
        self.assertLess(adv_edge_r09["best"]["net_ev"], 6.0)
        self.assertIsNone(adv_edge_r10)

        # 守 120 金底仓（常规属性书 1061 严格拦截；白神 2★ 30金超强力商品 95 EV 在无 650 金任务时豁免底仓误拦截）& 650 金任务不推荐
        st_low_gold_stat = dict(st_wk_shop, gold=130, store_items=[{"id": 1061, "num": 1, "price": 40}])
        self.assertIsNone(
            ev.eval_weekday_store_stat_buy_advice(st_low_gold_stat, st_low_gold_stat["store_items"], strategy=st_strat)
        )
        st_low_gold_shira = dict(st_wk_shop, gold=130)
        adv_low_shira = ev.eval_weekday_store_stat_buy_advice(
            st_low_gold_shira, st_low_gold_shira["store_items"], strategy=st_strat
        )
        self.assertIsNotNone(adv_low_shira)
        self.assertEqual(adv_low_shira["best"]["id"], 30001)
        st_task = dict(st_wk_shop, active_gold_task={"status": 1, "target": 650, "deadline_round": 31})
        self.assertIsNone(
            ev.eval_weekday_store_stat_buy_advice(st_task, st_task["store_items"], strategy=st_strat)
        )

    def test_minigame_ui_slot_matches_lua_table_sort_all_real_cases(self):
        """2026-11-16 ~ 2026-12-03 五组实机回归：小游戏槽位严格复现 Lua table.sort 单档不稳定快排（含 3≺12≺36≺3 环）。"""
        # 5 组实机日志 games_list -> 屏幕左到右 game_id 顺序（全部 5/5 命中）
        real_cases = [
            (
                "2026-11-16 [H1,H2,L] 首尾交换翻转平手项",
                [
                    {"idx": 1, "game_id": 36, "price": 100, "mates": 0},
                    {"idx": 2, "game_id": 12, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 32, "price": 80, "mates": 0},
                ],
                [32, 12, 36],
            ),
            (
                "2026-11-17 异价乱序",
                [
                    {"idx": 1, "game_id": 35, "price": 40, "mates": 0},
                    {"idx": 2, "game_id": 21, "price": 50, "mates": 0},
                    {"idx": 3, "game_id": 34, "price": 30, "mates": 0},
                ],
                [34, 35, 21],
            ),
            (
                "2026-12-01 异价乱序",
                [
                    {"idx": 1, "game_id": 11, "price": 65, "mates": 0},
                    {"idx": 2, "game_id": 19, "price": 45, "mates": 0},
                    {"idx": 3, "game_id": 3, "price": 85, "mates": 0},
                ],
                [19, 11, 3],
            ),
            (
                "2026-12-02 [H1,H2,L] 首尾交换翻转平手项 (3 ≺ 12)",
                [
                    {"idx": 1, "game_id": 12, "price": 100, "mates": 0},
                    {"idx": 2, "game_id": 3, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 31, "price": 60, "mates": 0},
                ],
                [31, 3, 12],
            ),
            (
                "2026-12-03 [L,H1,H2] 无交换保原序 (36 ≺ 3)",
                [
                    {"idx": 1, "game_id": 10, "price": 60, "mates": 0},
                    {"idx": 2, "game_id": 36, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 3, "price": 100, "mates": 0},
                ],
                [10, 36, 3],
            ),
        ]
        for label, mg_list, expected_gids in real_cases:
            ordered = [int(m["game_id"]) for m in ev.sort_minigames_for_ui(mg_list)]
            self.assertEqual(ordered, expected_gids, msg=label)

        # 补充验证 [H, L1, L2] 同样触发首尾交换翻转 L1/L2，而 [H1, L, H2] / [L1, H, L2] / 全同档保原序
        self.assertEqual(
            [int(m["game_id"]) for m in ev.sort_minigames_for_ui([
                {"idx": 1, "game_id": 3, "price": 100, "mates": 0},
                {"idx": 2, "game_id": 10, "price": 60, "mates": 0},
                {"idx": 3, "game_id": 31, "price": 60, "mates": 0},
            ])],
            [31, 10, 3],
        )
        self.assertEqual(
            [int(m["game_id"]) for m in ev.sort_minigames_for_ui([
                {"idx": 1, "game_id": 36, "price": 100, "mates": 0},
                {"idx": 2, "game_id": 10, "price": 60, "mates": 0},
                {"idx": 3, "game_id": 3, "price": 100, "mates": 0},
            ])],
            [10, 36, 3],
        )

        # 端到端角标位置校验：12-02 实机 ([12, 3, 31] -> 中卡投射3、右卡防守12) & 12-03 实机 ([10, 36, 3] -> 中卡运控36、右卡投射3)
        strat = self.strats["training_flow"]
        m_opts = hb.DEFAULT_HUD_ANCHORS["minigame_screen"]["options"]

        for mg_list, exp_slots, exp_mid, exp_right in [
            (
                [
                    {"idx": 1, "game_id": 12, "price": 100, "mates": 0},
                    {"idx": 2, "game_id": 3, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 31, "price": 60, "mates": 0},
                ],
                {31: 1, 3: 2, 12: 3},
                "投射",
                "防守",
            ),
            (
                [
                    {"idx": 1, "game_id": 10, "price": 60, "mates": 0},
                    {"idx": 2, "game_id": 36, "price": 100, "mates": 0},
                    {"idx": 3, "game_id": 3, "price": 100, "mates": 0},
                ],
                {10: 1, 36: 2, 3: 3},
                "运控",
                "投射",
            ),
        ]:
            state = lc.make_initial_state()
            state["round_type"] = 2
            state["exp_round"] = 27
            state["weekend_day"] = 1
            state["ps"] = 100
            state["gold"] = 200
            state["props"] = {101: 1250, 102: 900, 103: 1175, 104: 800, 105: 900, 106: 900}
            state["prop_max"] = {101: 1800, 102: 1800, 103: 1800, 104: 1800, 105: 1800, 106: 1800}
            state["minigame_list"] = mg_list
            wk = lc.evaluate_weekend_and_shop(state, strat)
            slot_by_gid = {int(m["game_id"]): int(m["ui_slot"]) for m in wk["scored_minigame"]}
            self.assertEqual(slot_by_gid, exp_slots)
            specs, _ = hb.build_badges_for_mode("weekend_minigame", state, last_wk_adv=wk)
            by_rx = {round(float(sp["rx"]), 4): str(sp.get("right") or "") for sp in specs}
            self.assertIn(exp_mid, by_rx.get(round(float(m_opts["2"]["rx"]), 4), ""))
            self.assertIn(exp_right, by_rx.get(round(float(m_opts["3"]["rx"]), 4), ""))

    # ------------------------------------------------------------------
    # 12. 平日买药/事件回体势能与训练/休息势能解耦守卫（含自定义 0.38 权重保护）
    # ------------------------------------------------------------------
    def test_weekday_supply_vps_decoupling_and_r09_milk_stockpile(self) -> None:
        import copy
        store_strat = self.strats["store_flow"]
        custom_38 = copy.deepcopy(store_strat)
        custom_38["weights"]["stamina_potential_scale_weekday"] = 0.38
        store_ref_68 = copy.deepcopy(store_strat)
        store_ref_68["weights"]["stamina_potential_scale_weekday"] = 0.68

        # 1) R09 刷店前夜：无论 0.48 还是自定义 0.38，均果断推荐囤 31200 牧场牛奶
        st_r09 = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=9,
            round_no=6,
            round_type=1,
            weekend_day=0,
            ps=68,
            gold=260,
        )
        st_r09.update(
            chapter_cfg_id=6,
            season_id=2,
            props={k: 450 for k in range(101, 107)},
            prop_max={k: 1800 for k in range(101, 107)},
            store_ppa={2: 10, 3: 10},
            store_items=[{"id": 31200, "num": 1, "price": 70}],
        )
        cmds_r09 = [_make_cmd(1, {101: 25, 105: 8}, mate_ids=[1045], mate_count=1, ps=-26)]
        for s_tag, strat in (("store_0.48", store_strat), ("custom_0.38", custom_38)):
            scored_r09 = ev.score_training_turn(st_r09, cmds_r09, strat)
            plan = ev.eval_weekday_store_refresh_potion_buy(
                st_r09, st_r09["store_items"], scored_cmds=scored_r09, strategy=strat
            )
            self.assertIsNotNone(plan, f"{s_tag} R09 刷店前夜不应漏囤牧场牛奶")
            self.assertIn("牧场牛奶", plan["summary_text"])
            self.assertGreater(plan["total_net_ev"], 20.0)

        # 2) W3 残体高光局 (ps=38, fr=22%)：0.48 与 0.38 均正常推荐买药救场（含仅纯精力饮料），且 ps=70 健康态不误推买药
        st_w3 = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=16,
            round_no=11,
            round_type=1,
            weekend_day=0,
            ps=38,
            gold=280,
        )
        st_w3.update(
            chapter_cfg_id=6,
            season_id=2,
            props={k: 650 for k in range(101, 107)},
            prop_max={k: 1800 for k in range(101, 107)},
            store_ppa={2: 20, 3: 20},
            building_levels_by_mat={21: 4, 22: 5, 23: 4},
            store_items=[{"id": 31001, "num": 2, "price": 30}],
        )
        cmds_w3_low = [
            _make_cmd(1, {101: 42, 105: 14}, mate_ids=[1045, 1011], mate_count=2, is_manager=True, fail_rate=22, ps=-26),
            _make_cmd(6, {106: 18, 104: 6}, ps=4),
        ]
        cmds_w3_hi = [
            _make_cmd(1, {101: 42, 105: 14}, mate_ids=[1045, 1011], mate_count=2, is_manager=True, fail_rate=0, ps=-26),
            _make_cmd(6, {106: 18, 104: 6}, ps=4),
        ]
        for s_tag, strat in (("store_0.48", store_strat), ("custom_0.38", custom_38)):
            scored_low = ev.score_training_turn(st_w3, cmds_w3_low, strat)
            adv_low = ev._eval_weekday_stamina_potion_advice(st_w3, st_w3["store_items"], scored_low, strategy=strat)
            self.assertIsNotNone(adv_low, f"{s_tag} ps=38 高危局应正常推荐买纯精力饮料救场")
            self.assertGreater(float(adv_low["net_ev"]), 20.0)

            st_w3_hi = dict(st_w3, ps=70)
            scored_hi = ev.score_training_turn(st_w3_hi, cmds_w3_hi, strat)
            adv_hi = ev._eval_weekday_stamina_potion_advice(st_w3_hi, st_w3_hi["store_items"], scored_hi, strategy=strat)
            self.assertIsNone(adv_hi, f"{s_tag} ps=70 健康局不得误推买药")

        # 3) 剧情事件回体解耦：0.48 与 0.38 下事件 #70 (+40体) EV 与 0.68 基准严格一致，不被腰斩
        st_ev_mid = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=11,
            round_no=8,
            round_type=1,
            weekend_day=0,
            ps=55,
            ps_max=130,
            gold=200,
        )
        ev_48 = ev.evaluate_story_event("70", "器材加成-70熟练度", st_ev_mid, store_strat, self.event_db)
        ev_38 = ev.evaluate_story_event("70", "器材加成-70熟练度", st_ev_mid, custom_38, self.event_db)
        ev_68 = ev.evaluate_story_event("70", "器材加成-70熟练度", st_ev_mid, store_ref_68, self.event_db)
        s48 = {int(o["b_idx"]): o["ev"] for o in ev_48["scored_options"]}
        s38 = {int(o["b_idx"]): o["ev"] for o in ev_38["scored_options"]}
        s68 = {int(o["b_idx"]): o["ev"] for o in ev_68["scored_options"]}
        self.assertAlmostEqual(s48[1], s68[1], places=2)
        self.assertAlmostEqual(s38[1], s68[1], places=2)

    # ------------------------------------------------------------------
    # 13. 日向巡 (1047) 『购物返钱』(每买 3 件返 30 金) 全链路建模与零漂移守卫
    # ------------------------------------------------------------------
    def test_hinata_1047_rebate_math_cap_and_store_fallback_guard(self) -> None:
        st_strat = self.strats["store_flow"]

        # 1) 未带 1047 恒返 0；主控/陪练上限对齐实机（陪练 Lv1×90%=270，主控 Lv1=300 / Lv7=360）
        st_none = _make_state(main_id=1002, teammates=[1045, 1011, 1006, 1038], exp_round=12)
        self.assertEqual(ev.get_hinata_rebate_cap(st_none), 0)
        self.assertEqual(ev.calc_hinata_buy3_rebate(st_none, cur_buy_cnt=2, step_buys=1), (0, 0.0))

        st_tm_lv1 = _make_state(
            main_id=1002, teammates=[1047, 1001, 1007, 1013], exp_round=12, char_talents={1047: {104701: 1}}
        )
        self.assertEqual(ev.get_hinata_rebate_cap(st_tm_lv1), 270)
        st_main_lv7 = _make_state(
            main_id=1047, teammates=[1001, 1007, 1013, 1012], exp_round=12, char_talents={1047: {104701: 7}}
        )
        self.assertEqual(ev.get_hinata_rebate_cap(st_main_lv7), 360)

        # 2) 伸缩求和零双计 + 凑 3 阶跃激励 + 终局只认实金 + 满上限归零
        i0, e0 = ev.calc_hinata_buy3_rebate(st_tm_lv1, cur_buy_cnt=0, step_buys=1)
        i1, e1 = ev.calc_hinata_buy3_rebate(st_tm_lv1, cur_buy_cnt=1, step_buys=1)
        i2, e2 = ev.calc_hinata_buy3_rebate(st_tm_lv1, cur_buy_cnt=2, step_buys=1)
        i_all, e_all = ev.calc_hinata_buy3_rebate(st_tm_lv1, cur_buy_cnt=0, step_buys=3)
        self.assertEqual((i0, i1, i2, i_all), (0, 0, 30, 30))
        self.assertAlmostEqual(e0 + e1 + e2, 30.0, places=2)
        self.assertAlmostEqual(e_all, 30.0, places=2)
        self.assertGreater(e2, e0)  # 凑满 3 阶跃激励严格大于前两件

        # 终局窗口只认实金（非满 3 不记进度折现）
        self.assertEqual(
            ev.calc_hinata_buy3_rebate(st_tm_lv1, cur_buy_cnt=0, step_buys=1, allow_progress_credit=False),
            (0, 0.0),
        )
        self.assertEqual(
            ev.calc_hinata_buy3_rebate(st_tm_lv1, cur_buy_cnt=2, step_buys=1, allow_progress_credit=False),
            (30, 30.0),
        )
        # 陪练 Lv1 满 27 件（已返满 270 金）后彻底归零
        self.assertEqual(ev.calc_hinata_buy3_rebate(st_tm_lv1, cur_buy_cnt=27, step_buys=3), (0, 0.0))

        # 3) 修坑守卫：雪原单带 1047 切商店流不得跳过 fallback 掉成 1.0，且徽章 core_names 识别日向/岚山
        st_solo_1047 = _make_state(
            main_id=1002, teammates=[1047, 1001, 1007, 1013], exp_round=12
        )
        st_solo_1047["chapter_cfg_id"] = 6
        self.assertGreater(ev.calc_store_lineup_mult(st_solo_1047, st_strat, "mid"), 1.3)
        arch_solo = ev.detect_lineup_archetype(st_solo_1047, st_strat)
        self.assertIn("日向", arch_solo["core_names"])
        st_arashi = _make_state(main_id=1002, teammates=[1041, 1047, 1001, 1007], exp_round=12)
        self.assertEqual(ev.detect_lineup_archetype(st_arashi, st_strat)["core_names"], ["岚山", "日向"])

    def test_hinata_1047_weekday_final_clearance_and_state_machine(self) -> None:
        st_strat = self.strats["store_flow"]

        # 1) 平日属性货比价：带 1047 在 buy_cnt=2（差 1 件凑 3）时净 EV 严格高于无 1047 对照组
        st_base = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1038],
            exp_round=16,
            round_no=11,
            round_type=1,
            weekend_day=0,
            ps=95,
            gold=260,
            store_items=[{"id": 1062, "num": 1, "price": 75}],
        )
        st_base["normal_store_buy_cnt"] = 2
        st_hinata = dict(st_base, teammate_char_ids=[1045, 1011, 1006, 1047])
        st_hinata["char_talents"] = {1047: {104701: 1}}
        # 对照只差 1047 返现（保持同为非 1038 阵容以便纯看返现增益）
        st_ctrl = dict(st_base, teammate_char_ids=[1045, 1011, 1006, 1001])
        adv_ctrl = ev.eval_weekday_store_stat_buy_advice(st_ctrl, st_ctrl["store_items"], strategy=st_strat)
        adv_h = ev.eval_weekday_store_stat_buy_advice(st_hinata, st_hinata["store_items"], strategy=st_strat)
        self.assertIsNotNone(adv_ctrl)
        self.assertIsNotNone(adv_h)
        self.assertGreater(float(adv_h["best"]["net_ev"]), float(adv_ctrl["best"]["net_ev"]) + 4.0)

        # 2) 终局清仓（雪原 ch6 R49）：先买便宜件凑满 3 触发 +30 金，反手解封原本买不起的高价大书
        # 50 金 + buy_cnt=2，货架有 31015(随机属性饮 30金) + 31020(投射秘籍+ 50金)：
        # 无日向只能二选一买 50 金；带日向先买 30 金触发 +30 金变 50 金，两件全拿下！
        st_fin_ctrl = _make_state(
            main_id=1002,
            teammates=[1001, 1007, 1013, 1012],
            exp_round=49,
            round_no=49,
            round_type=2,
            weekend_day=0,
            ps=80,
            gold=50,
            store_items=[
                {"id": 31015, "num": 1, "price": 30},
                {"id": 31020, "num": 1, "price": 50},
            ],
        )
        st_fin_ctrl["chapter_cfg_id"] = 6
        st_fin_ctrl["left_round"] = 0
        st_fin_ctrl["normal_store_buy_cnt"] = 2
        st_fin_ctrl["store_ppa"] = {2: 20}
        st_fin_h = dict(
            st_fin_ctrl, teammate_char_ids=[1047, 1007, 1013, 1012], char_talents={1047: {104701: 1}}
        )

        plan_ctrl = ev.plan_final_match_shop_clearance(st_fin_ctrl, st_strat)
        plan_h = ev.plan_final_match_shop_clearance(st_fin_h, st_strat)
        self.assertEqual(len(plan_ctrl["items"]), 1)
        self.assertEqual(len(plan_h["items"]), 2)
        self.assertGreater(plan_h["ev"], plan_ctrl["ev"])
        self.assertEqual(plan_h["rem_gold"], 0)

        # 3) 终局清仓：0 元常客赠礼 31222 在 buy_cnt=2 时领取即跨过 3 触发 +30 金并入 effective_gold
        st_fin_free = dict(
            st_fin_h,
            gold=20,
            store_items=[
                {"id": 31222, "num": 1, "price": 0},
                {"id": 31020, "num": 1, "price": 50},
            ],
        )
        plan_free = ev.plan_final_match_shop_clearance(st_fin_free, st_strat)
        self.assertEqual(plan_free["effective_gold"], 50)
        self.assertIn(31020, [x["id"] for x in plan_free["items"]])

        # 3b) 周末商店优化器：带日向巡在 buy_cnt=2 时走 3 桶 Pareto + 返现，推荐商店投资净 EV 严格高于对照组
        st_wk_ctrl = _make_state(
            main_id=1002,
            teammates=[1045, 1011, 1006, 1001],
            exp_round=20,
            round_no=14,
            round_type=2,
            weekend_day=1,
            ps=95,
            gold=220,
            store_items=[
                {"id": 1061, "num": 1, "price": 50},
                {"id": 1062, "num": 1, "price": 75},
            ],
        )
        st_wk_ctrl["normal_store_buy_cnt"] = 2
        st_wk_h = dict(
            st_wk_ctrl, teammate_char_ids=[1045, 1011, 1006, 1047], char_talents={1047: {104701: 1}}
        )
        wk_ctrl = ev.evaluate_weekend_and_shop(st_wk_ctrl, st_strat)
        wk_h = ev.evaluate_weekend_and_shop(st_wk_h, st_strat)
        self.assertGreater(float(wk_h["best_ev"]), float(wk_ctrl["best_ev"]))

        # 4) 状态机同步解析 104701..104707 核心天赋等级 + 老剧本未下发 normal_store_buy_cnt 时安全兜底计数
        from edu_state_machine import make_initial_state, update_state_from_token

        sm_st = make_initial_state()
        update_state_from_token(
            sm_st,
            "effect_cfg_id = 104705, effect_unique_id = 12345, source_data = {source_id = 1047,source_type = 3}",
        )
        self.assertEqual(sm_st["char_talents"][1047][104701], 5)

        # 未收到服务端 normal_store_buy_cnt 前按 cs_buy_edu_item 兜底累加
        update_state_from_token(
            sm_st,
            "request_call: education.cs_buy_edu_item {buy_num = 2,store_item_id = 1001}",
        )
        self.assertEqual(sm_st["normal_store_buy_cnt"], 2)
        # 一旦收到服务端权威 normal_store_buy_cnt 则直接覆盖且后续不再按请求重复累加
        update_state_from_token(sm_st, "normal_store_buy_cnt = 5,")
        self.assertEqual(sm_st["normal_store_buy_cnt"], 5)
        update_state_from_token(
            sm_st,
            "request_call: education.cs_buy_edu_item {buy_num = 1,store_item_id = 31000}",
        )
        self.assertEqual(sm_st["normal_store_buy_cnt"], 5)

    def test_upgrade_chance_caps_multi_stamina_potion_to_one(self) -> None:
        """带概率升级（1011 羽田 / 1023 清水）时，推荐多瓶可升阶精力药先推 1 瓶防升级溢出，且不破坏 DP 估值。"""
        st_strat = self.strats["store_flow"]

        # 1) 角色与白名单判定
        self.assertTrue(ev.has_shop_item_upgrade_chance(_make_state(teammates=[1011])))
        self.assertTrue(ev.has_shop_item_upgrade_chance(_make_state(teammates=[1023])))
        self.assertTrue(ev.has_shop_item_upgrade_chance(_make_state(main_id=1011, teammates=[])))
        self.assertFalse(ev.has_shop_item_upgrade_chance(_make_state(main_id=1045, teammates=[1006, 1038, 1041])))
        self.assertTrue(ev.is_upgradeable_stamina_store_item(1001, _make_state()))
        self.assertTrue(ev.is_upgradeable_stamina_store_item(1002, _make_state()))
        self.assertFalse(ev.is_upgradeable_stamina_store_item(1003, _make_state()))  # 精力饮料++ 满阶不升
        self.assertFalse(ev.is_upgradeable_stamina_store_item(1142, _make_state()))  # 酸奶+ 满阶不升
        self.assertTrue(ev.is_upgradeable_stamina_store_item(31000, {"chapter_cfg_id": 6}))
        self.assertFalse(ev.is_upgradeable_stamina_store_item(31002, {"chapter_cfg_id": 6}))

        # 2) 单步收口纯函数：同款 ×2、双瓶拼单优先高回体可升阶、混合满阶优先可升阶、赌+备双组、满阶不误伤、决赛清仓豁免
        st_haneda = _make_state(main_id=1045, teammates=[1011, 1006, 1038])
        st_shimizu = _make_state(main_id=1045, teammates=[1023, 1006, 1038])
        st_ctrl = _make_state(main_id=1045, teammates=[1006, 1038, 1019])

        # 2a. 同款可升阶 ×2 -> 1（羽田/清水均生效，对照组保持 ×2）
        same_x2 = [{"id": 1001, "kind": "potion", "name": "精力饮料", "count": 2, "price": 30}]
        out_h = ev.cap_upgradeable_stamina_buys_for_step(same_x2, st_haneda)
        self.assertEqual(len(out_h), 1)
        self.assertEqual(out_h[0]["count"], 1)
        self.assertTrue(out_h[0].get("step_buy_one_for_upgrade"))
        out_s = ev.cap_upgradeable_stamina_buys_for_step(same_x2, st_shimizu)
        self.assertEqual(out_s[0]["count"], 1)
        out_c = ev.cap_upgradeable_stamina_buys_for_step(same_x2, st_ctrl)
        self.assertEqual(out_c[0]["count"], 2)

        # 2b. 双款可升阶稳药拼单（1001 +20 与 1002 +45）：先买单瓶回体更高的 1002（升阶直接 +70 省小药）
        pair_upg = [
            {"id": 1001, "kind": "potion", "name": "精力饮料", "count": 1, "price": 30},
            {"id": 1002, "kind": "potion", "name": "精力饮料+", "count": 1, "price": 50},
            {"id": 1022, "kind": "stat", "name": "全能饮料+", "count": 2, "price": 110},
        ]
        out_pair = ev.cap_upgradeable_stamina_buys_for_step(pair_upg, st_haneda)
        self.assertEqual([(x["id"], x["count"]) for x in out_pair], [(1002, 1), (1022, 2)])

        # 2c. 可升阶(1001) + 满阶不可升阶(1003) 拼单：先买可升阶的 1001 定格升阶波动
        pair_mix = [
            {"id": 1003, "kind": "potion", "name": "精力饮料++", "count": 1, "price": 70},
            {"id": 1001, "kind": "potion", "name": "精力饮料", "count": 1, "price": 30},
        ]
        out_mix = ev.cap_upgradeable_stamina_buys_for_step(pair_mix, st_haneda)
        self.assertEqual([(x["id"], x["count"]) for x in out_mix], [(1001, 1)])

        # 2d. 满阶不可升阶精力药 ×2（1003 精力饮料++）：绝不误伤，保持 count=2
        max_tier_x2 = [{"id": 1003, "kind": "potion", "name": "精力饮料++", "count": 2, "price": 70}]
        self.assertEqual(ev.cap_upgradeable_stamina_buys_for_step(max_tier_x2, st_haneda)[0]["count"], 2)

        # 2e. 决赛日清仓（is_final=True）：买酸奶纯为属性，不限制瓶数
        final_yogurt = [{"id": 1141, "kind": "stamina", "name": "酸奶", "count": 2, "price": 100}]
        self.assertEqual(
            ev.cap_upgradeable_stamina_buys_for_step(final_yogurt, st_haneda, is_final=True)[0]["count"],
            2,
        )

        # 2f. 周末先赌怪味饮料×2 → 备精力饮料×2：各自收敛至 1 瓶并清洗 reason 中的 ×2
        gamble_and_safe = [
            {"id": 1161, "cat": "stamina", "is_gamble": True, "count": 2, "reason": "先赌回体(怪味饮料×2)"},
            {"id": 1001, "cat": "stamina", "is_gamble": False, "count": 2, "reason": "周末回体(精力饮料×2)"},
        ]
        out_gs = ev.cap_upgradeable_stamina_buys_for_step(gamble_and_safe, st_haneda)
        self.assertEqual([(x["id"], x["count"]) for x in out_gs], [(1161, 1), (1001, 1)])
        self.assertNotIn("×2", out_gs[0]["reason"])
        self.assertNotIn("×2", out_gs[1]["reason"])

        # 3) 端到端周末 DP：带 1011 羽田在低体周末需要买 2 瓶 1001 精力饮料时，recommended_shop_buys 收敛为先买 1 瓶
        st_wk_h = _make_state(
            main_id=1045,
            teammates=[1011, 1006, 1038, 1019],
            char_talents={1011: {101101: 5}},
            exp_round=14,
            round_no=14,
            round_type=2,
            weekend_day=2,
            ps=50,
            gold=260,
            store_items=[{"id": 1001, "num": 3, "price": 30}],
        )
        st_wk_h["note_egg_bought"] = True
        st_wk_ctrl = dict(st_wk_h, teammate_char_ids=[1006, 1038, 1019, 1001], char_talents={})
        wk_h = ev.evaluate_weekend_and_shop(st_wk_h, st_strat)
        wk_ctrl = ev.evaluate_weekend_and_shop(st_wk_ctrl, st_strat)
        pots_ctrl = [b for b in (wk_ctrl.get("recommended_shop_buys") or []) if int(b.get("id", 0)) == 1001]
        pots_h = [b for b in (wk_h.get("recommended_shop_buys") or []) if int(b.get("id", 0)) == 1001]
        self.assertTrue(pots_ctrl and pots_ctrl[0]["count"] >= 2, f"对照组应买多瓶精力药: {pots_ctrl}")
        self.assertEqual(len(pots_h), 1)
        self.assertEqual(pots_h[0]["count"], 1, f"带羽田周末应先推 1 瓶: {pots_h}")
        self.assertNotIn("×", str(pots_h[0].get("reason") or ""))

        # 4) 回归（2026-12-27 雪原 W2 周日实机）：主力 1011 羽田 + 0 金名雪精力饮料 (31000, cat="stamina") + 30 金苦味饮料 (31073)
        #    必须先领 1 瓶 0 金精力饮料看升阶结果并延后 30 金扣属性苦味饮料，绝不能因回体量 +80 > +20 反而剪掉免费精力饮料
        st_blz_free_vs_bitter = _make_state(
            main_id=1011,
            teammates=[1038, 1019, 1041, 1045],
            exp_round=14,
            round_no=14,
            round_type=2,
            weekend_day=2,
            ps=36,
            gold=92,
            store_items=[
                {"id": 31073, "num": 1, "price": 30},
                {"id": 31000, "num": 2, "price": 0},
                {"id": 31120, "num": 1, "price": 15},
                {"id": 31212, "num": 1, "price": 100},
            ],
        )
        st_blz_free_vs_bitter["chapter_cfg_id"] = 6
        # 4a. 纯函数（即使 item 未显式传 price 字段也能回查货架价认出 0 金 31000）
        wk_pair_no_price = [
            {"id": 31120, "count": 1, "cat": "stat", "reason": "周末投资(+18运控)"},
            {"id": 31000, "count": 1, "cat": "stamina", "is_gamble": False, "reason": "周末回体(精力饮料)"},
            {"id": 31073, "count": 1, "cat": "stamina", "is_gamble": False, "reason": "周末回体(苦味饮料)"},
        ]
        out_fb = ev.cap_upgradeable_stamina_buys_for_step(wk_pair_no_price, st_blz_free_vs_bitter)
        self.assertEqual(
            [(x["id"], x["count"]) for x in out_fb],
            [(31120, 1), (31000, 1)],
            f"0 金精力饮料应优先于 30 金苦味饮料保留: {out_fb}",
        )
        # 4b. 0 金满阶不可升阶稳药 ×2（整组无任何可升阶项）绝不误截成 ×1
        max_free_x2 = [{"id": 31002, "count": 2, "cat": "stamina", "price": 0, "is_gamble": False}]
        self.assertEqual(
            ev.cap_upgradeable_stamina_buys_for_step(max_free_x2, st_blz_free_vs_bitter)[0]["count"],
            2,
        )
        # 4c. 端到端雪原 W2 周日复现：recommended_shop_buys 必推荐 0 金 31000，绝不跳过免费饮料先推 30 金苦味饮料
        wk_blz = ev.evaluate_weekend_and_shop(st_blz_free_vs_bitter, st_strat)
        rec_ids = [int(b.get("id", 0)) for b in (wk_blz.get("recommended_shop_buys") or [])]
        self.assertIn(31000, rec_ids, f"雪原 W2 周日应优先推 0 金精力饮料: {wk_blz.get('recommended_shop_buys')}")
        self.assertNotIn(31073, rec_ids, f"先领 0 金精力饮料看升阶前应延后 30 金苦味饮料: {wk_blz.get('recommended_shop_buys')}")

        # 5) 规则 A（刷店前夜 + 不占岚山余槽 + 羽田 0 金免费博升阶前置）：
        #    领完第 1 瓶未升阶后 ps=56，DP 静态算 56+80=130 原本只推 31073 苦味饮料；
        #    在岚山 6/6 已满（不占余槽）时必须前置货架剩余 1 瓶 0 金 31000 博升阶、暂缓 31073；
        #    但若岚山还有余槽或非刷店前夜（周六 R13），绝不误触发！
        st_ps56_full_arashi = dict(
            st_blz_free_vs_bitter,
            ps=56,
            store_items=[
                {"id": 31073, "num": 1, "price": 30},
                {"id": 31000, "num": 1, "price": 0},
                {"id": 31120, "num": 1, "price": 15},
            ],
            item_restock_tbl={31125: 2, 31128: 2, 31027: 1, 31120: 1},
        )
        wk_a_on = ev.evaluate_weekend_and_shop(st_ps56_full_arashi, st_strat)
        ids_a_on = [int(b.get("id", 0)) for b in (wk_a_on.get("recommended_shop_buys") or [])]
        self.assertIn(31000, ids_a_on, f"规则 A 应在岚山满补且刷店前夜前置 0 金 31000 博升阶: {wk_a_on.get('recommended_shop_buys')}")
        self.assertNotIn(31073, ids_a_on, f"规则 A 应暂缓 30 金苦味饮料: {wk_a_on.get('recommended_shop_buys')}")

        # 岚山仍有余槽（used=0 < 6）：31000 占槽，规则 A 必须拦截不烧岚山补货槽
        st_ps56_arashi_avail = dict(st_ps56_full_arashi, item_restock_tbl={})
        out_a_slot_guard = ev.cap_upgradeable_stamina_buys_for_step(
            [{"id": 31073, "count": 1, "cat": "stamina", "price": 30, "is_gamble": False}],
            st_ps56_arashi_avail,
            entry_style="weekend",
        )
        self.assertEqual([x["id"] for x in out_a_slot_guard], [31073])

        # 周六 R13 非刷店前夜：规则 A 必须拦截不提前透支活期血库
        st_ps56_sat = dict(st_ps56_full_arashi, exp_round=13, round=13, weekend_day=1)
        out_a_sat_guard = ev.cap_upgradeable_stamina_buys_for_step(
            [{"id": 31073, "count": 1, "cat": "stamina", "price": 30, "is_gamble": False}],
            st_ps56_sat,
            entry_style="weekend",
        )
        self.assertEqual([x["id"] for x in out_a_sat_guard], [31073])

        # 6) 规则 B（刷店前夜 + 不占岚山余槽 + 满体零成本凑计数：雪原补给箱 <60 / 日向 1047 返现未满）：
        st_full_cnt = dict(
            st_ps56_full_arashi,
            ps=130,
            normal_store_buy_cnt=27,
            store_items=[{"id": 31000, "num": 2, "price": 0}],
        )
        wk_b_on = ev.evaluate_weekend_and_shop(st_full_cnt, st_strat)
        buys_b_on = wk_b_on.get("recommended_shop_buys") or []
        self.assertTrue(
            any(int(b.get("id", 0)) == 31000 and int(b.get("count", 0)) == 2 and b.get("cat") == "free" for b in buys_b_on),
            f"规则 B 应在满体+岚山满补+刷店前夜白嫖 0 金 31000×2 凑补给箱计数: {buys_b_on}",
        )

        # 岚山仍有余槽时：满体 31000 占槽，规则 B 必须拦截
        st_full_slot_guard = dict(st_full_cnt, item_restock_tbl={})
        wk_b_slot_guard = ev.evaluate_weekend_and_shop(st_full_slot_guard, st_strat)
        self.assertNotIn(31000, [int(b.get("id", 0)) for b in (wk_b_slot_guard.get("recommended_shop_buys") or [])])

        # 老剧本无日向 1047 满体买单末日：无计数收益，规则 B 不误推满体 0 金精力饮料
        st_old_full = _make_state(
            main_id=1011,
            teammates=[1038, 1006, 1019],
            exp_round=14,
            round_no=14,
            round_type=2,
            weekend_day=2,
            ps=130,
            gold=200,
            store_items=[{"id": 1001, "num": 2, "price": 0}],
        )
        self.assertEqual(
            ev.cap_upgradeable_stamina_buys_for_step([], st_old_full, entry_style="weekend"),
            [],
        )

        # 老剧本带 1047 日向巡（返现未满上限）在刷店前夜满体：规则 B 放行白嫖 0 金 1001 凑返现
        st_old_hinata = dict(st_old_full, teammate_char_ids=[1038, 1006, 1047], normal_store_buy_cnt=2)
        out_hinata = ev.cap_upgradeable_stamina_buys_for_step([], st_old_hinata, entry_style="weekend")
        self.assertEqual([(x["id"], x["count"], x["cat"]) for x in out_hinata], [(1001, 2, "free")])


if __name__ == "__main__":
    unittest.main()
