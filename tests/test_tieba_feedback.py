#!/usr/bin/env python3
"""
回归测试：2026-11-23 贴吧社区情报 Fact-Check 4 项反哺升级验证
覆盖：
1. note_advisor：自动 3 把刷彩笔记「原生同位置+最高契合」种马推荐 + 修订避坑铁律
2. equipment_advisor：冲评分向 vs PVP 实战偏科集中 (2+2 / 3+1) 双视角与阵型诊断
3. live_coach：5 人阵容流派感知 (训练流零副作用 / 白神商店流 / 野上+羽濑川扭蛋流 / 小游戏流)
4. verified_mechanics：build_mechanics_db 新机制入库验证
"""

import json
import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(BASE_DIR, "src"))

import equipment_advisor as eq_adv
import live_coach as lc
import note_advisor as na
import skill_advisor as sa


class TestTiebaFeedbackUpgrades(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.chars, cls.rules, cls.rel_scores, cls.entries_catalog = na.load_static_db()
        cls.strategy = lc.load_strategy("training_flow")

    def test_note_auto_breeder_same_pos_and_revision_warning(self):
        """验证自动训练刷彩种马严格筛选原生同位置、数值严格匹配 rel_scores，并带修订避坑提示。"""
        pool = {
            "owned_actors": [1002, 1020, 1010, 1022, 1030, 1007],
            "own_notes": {},
            "borrowed_notes": {},
            "min_kept_rank": 5,
        }
        # 龙宫寺 1002 是 PF 大前
        ab = na.recommend_auto_train_breeders(1002, self.chars, self.rel_scores, pool, top_k=5)
        self.assertEqual(ab["pos_code"], "PF")
        self.assertTrue(len(ab["same_pos_all"]) >= 3)
        self.assertTrue(len(ab["same_pos_owned"]) >= 2)
        for item in ab["same_pos_all"]:
            self.assertNotEqual(item["actor_id"], 1002)
            self.assertTrue(item["best_pos"].startswith("PF"))
            expected_rel = int(self.rel_scores[1002].get(item["actor_id"], 0))
            self.assertEqual(item["rel_to_core"], expected_rel)

        # 确保排序按 rel_to_core 非递增
        rels = [x["rel_to_core"] for x in ab["same_pos_all"]]
        self.assertEqual(rels, sorted(rels, reverse=True))

        # recommend_notes_for_character 与终端报告均携带自动刷彩与修订避坑
        adv = na.recommend_notes_for_character(1002, self.chars, self.rules, self.rel_scores, pool)
        self.assertIn("auto_breeders", adv)
        self.assertIn("仅保留共同拥有的词条", adv["revision_warning"])
        txt = na.format_character_note_advice_terminal(adv)
        self.assertIn("自动训练 3 把刷彩笔记最佳种马", txt)
        self.assertIn("笔记修订避坑", txt)

    def test_equipment_dual_perspective_score_vs_pvp(self):
        """验证器材参谋冲评分默认模式不变，且能给出 2+2 / 3+1 实战偏科方案与阵型诊断。"""
        rec_score = eq_adv.recommend_equipments_for_character(1002, mode="score")
        rec_22 = eq_adv.recommend_equipments_for_character(1002, mode="pvp_22")
        rec_31 = eq_adv.recommend_equipments_for_character(1002, mode="pvp_31")

        self.assertEqual(rec_score["mode"], "score")
        self.assertEqual(len(rec_score["bis_loadout"]), 5)
        self.assertEqual(int(rec_score["bis_loadout"][0]["equip"]["id"]), 11010)

        # 2+2 与 3+1 方案必须均为 5 卡（含薪火之灯）且金技能全部生效
        for rec in (rec_22, rec_31):
            self.assertEqual(len(rec["bis_loadout"]), 5)
            self.assertEqual(int(rec["bis_loadout"][0]["equip"]["id"]), 11010)
            for card in rec["bis_loadout"][1:]:
                self.assertTrue(card["skill_eval"]["active"])

        self.assertEqual(rec_22["pvp_22_pattern"]["archetype"], "pvp_22")
        self.assertEqual(rec_31["pvp_31_pattern"]["archetype"], "pvp_31")
        # 雪原中性分布胶囊：彻底去掉「半集中 / 偏水桶 / 极攻 / 专精」旧赛季价值评价词
        for pat_key in ("owned_pattern", "bis_pattern", "pvp_22_pattern", "pvp_31_pattern"):
            pat = rec_score[pat_key]
            tag = pat["tag"]
            if pat_key != "owned_pattern" or pat.get("counts"):
                self.assertTrue(tag.startswith("分布："), msg=f"{pat_key} unexpected tag: {tag}")
            for legacy_word in ("半集中", "偏水桶", "极攻", "专精"):
                self.assertNotIn(legacy_word, tag)

        report = eq_adv.format_terminal_report(1002)
        self.assertIn("训练流高配偏科集中参考", report)
        self.assertIn("2+2 双核", report)
        self.assertIn("3+1 单核", report)
        self.assertNotIn("偏水桶", report)
        self.assertNotIn("<span", report)

        hud_markup, icons = eq_adv.format_equip_advice_hud_markup(1002)
        self.assertNotIn("分布：", hud_markup)
        self.assertNotIn("阵型", hud_markup)
        self.assertNotIn("半集中", hud_markup)
        self.assertTrue(len(icons) >= 4)

    def _make_weekend_state(self, main_id: int, teammates: list[int], gold: int = 160, gashapons=None, store_items=None):
        st = lc.make_initial_state()
        st["main_char_id"] = main_id
        st["teammate_char_ids"] = list(teammates)
        st["round"] = 13
        st["exp_round"] = 13  # 第2周周六
        st["weekend_day"] = 1
        st["ps"] = 110
        st["ps_max"] = 130
        st["gold"] = gold
        st["props"] = {101: 600, 102: 600, 103: 600, 104: 600, 105: 600, 106: 600}
        st["prop_max"] = {101: 1650, 102: 1650, 103: 1650, 104: 1650, 105: 1650, 106: 1650}
        st["gashapon_list"] = gashapons or [
            {"idx": 1, "cfg_id": 1001, "price": 80, "mates": 0},
            {"idx": 2, "cfg_id": 1002, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 1003, "price": 60, "mates": 0},
        ]
        st["minigame_list"] = [
            {"idx": 1, "game_id": 2, "price": 80, "mates": 0},
            {"idx": 2, "game_id": 3, "price": 100, "mates": 0},
            {"idx": 3, "game_id": 1, "price": 60, "mates": 0},
        ]
        st["store_items"] = store_items or [
            {"id": 1101, "num": 1, "price": 40},  # 属性书 (+20投射)
        ]
        st["weekend_selections"] = {
            19: {"sel_id": 19, "ps_cost": 0, "base_gold": 70, "tips_gold": 20, "total_gold": 90, "status": 1},
            20: {"sel_id": 20, "ps_cost": -25, "base_gold": 120, "tips_gold": 30, "total_gold": 150, "status": 1},
            17: {"sel_id": 17, "status": 1},
            6: {"sel_id": 6, "status": 1},
            13: {"sel_id": 13, "status": 1},
            14: {"sel_id": 14, "status": 1},
        }
        return st

    def test_live_coach_archetype_detection_and_weekend_tuning(self):
        """验证流派安全收敛（默认训练流不因阵容暗改倍率；仅显式选择实验流派才启用对应倍率与警示）。"""
        store_strat = lc.load_strategy("store_flow")
        gacha_strat = lc.load_strategy("gacha_flow")
        mg_strat = lc.load_strategy("minigame_flow")

        # 1. 默认训练流下，无论带训练核、白神商店核、野上扭蛋核还是小游戏核，倍率严格保持中性且不误标实验
        st_train = self._make_weekend_state(1002, [1030, 1007, 1013, 1046])
        st_store = self._make_weekend_state(1002, [1045, 1011, 1023, 1037])
        st_gacha = self._make_weekend_state(1002, [1037, 1029, 1021, 1032])
        st_mg = self._make_weekend_state(1002, [1015, 1017, 1018, 1022])
        for st_case, expected_detected in (
            (st_train, "training"),
            (st_store, "store"),
            (st_gacha, "gacha"),
            (st_mg, "minigame"),
        ):
            arch_default = lc.detect_lineup_archetype(st_case, self.strategy)
            self.assertEqual(arch_default["archetype"], "training")
            self.assertEqual(arch_default["detected_archetype"], expected_detected)
            self.assertFalse(arch_default["is_experimental"])
            self.assertEqual(arch_default["keep_gold_mult"], 1.0)
            self.assertEqual(arch_default["work_ev_bonus"], 0.0)
            self.assertEqual(arch_default["gasha_ev_mult"], 1.0)
            self.assertEqual(arch_default["minigame_ev_mult"], 1.0)
            self.assertFalse(arch_default["shop_stat_weekend_buy"])

        # 2. 显式选择商店流（已转正非实验版；白神1045 + 羽田1011 + 清水1023 + 野上1037，练龙宫寺1002）
        arch_store = lc.detect_lineup_archetype(st_store, store_strat)
        self.assertEqual(arch_store["archetype"], "store")
        self.assertFalse(arch_store["is_experimental"])
        self.assertNotIn("实验", arch_store["badge"])
        self.assertTrue(arch_store["shop_stat_weekend_buy"])
        self.assertGreater(arch_store["keep_gold_mult"], 1.2)
        self.assertEqual(arch_store["work_ev_bonus"], 4.0)
        self.assertLess(arch_store["gasha_ev_mult"], 1.0)

        # 3. 显式选择扭蛋流与小游戏流
        arch_gacha = lc.detect_lineup_archetype(st_gacha, gacha_strat)
        self.assertEqual(arch_gacha["archetype"], "gacha")
        self.assertTrue(arch_gacha["is_experimental"])
        self.assertIn("实验", arch_gacha["badge"])
        self.assertGreater(arch_gacha["gasha_ev_mult"], 1.05)
        self.assertGreater(arch_gacha["keep_gold_mult"], 1.1)

        arch_mg = lc.detect_lineup_archetype(st_mg, mg_strat)
        self.assertEqual(arch_mg["archetype"], "minigame")
        self.assertTrue(arch_mg["is_experimental"])
        self.assertIn("实验", arch_mg["badge"])
        self.assertGreater(arch_mg["minigame_ev_mult"], 1.1)

        # 4. 显式商店流留钱边际价值 > 训练流；游戏内周末标题与 HUD 均不再刷流派/实验标签（保留控制台提示卡）
        self.assertGreater(
            lc.calc_keep_gold_ev(100, st_store, strategy=store_strat),
            lc.calc_keep_gold_ev(100, st_train, strategy=self.strategy),
        )

        # 5. 商店流自动识别阈值收紧为 >= 3 人：白神(1045) + 仅 1 名商店流队友(1011) 的混编队不误判为商店流
        st_store_2 = self._make_weekend_state(1002, [1045, 1011, 1030, 1013])
        arch_store_2 = lc.detect_lineup_archetype(st_store_2, self.strategy)
        self.assertEqual(arch_store_2["detected_archetype"], "training")

        # 6. 自适应流派（auto）：四流派全自动切换（含实验版扭蛋/小游戏），空阵容安全回落训练流，且透传 _focus_override
        auto_strat = lc.load_strategy("auto")
        self.assertTrue(lc.is_auto_strategy(auto_strat))
        self.assertEqual(lc.resolve_strategy_name("自适应"), "auto")
        self.assertEqual(lc.resolve_strategy_name("自动"), "auto")
        self.assertEqual(lc.resolve_strategy_name("auto"), "auto")
        for st_case, expected_key, expected_arch, expected_exp in (
            (st_train, "training_flow", "training", False),
            (st_store_2, "training_flow", "training", False),
            (st_store, "store_flow", "store", False),
            (st_gacha, "gacha_flow", "gacha", True),
            (st_mg, "minigame_flow", "minigame", True),
            ({}, "training_flow", "training", False),
        ):
            resolved = lc.resolve_turn_strategy(auto_strat, st_case)
            self.assertEqual(resolved.get("_strategy_key"), expected_key)
            arch_auto = lc.detect_lineup_archetype(st_case or {"exp_round": 6}, auto_strat)
            self.assertEqual(arch_auto["archetype"], expected_arch)
            self.assertEqual(arch_auto["is_experimental"], expected_exp)

        auto_with_focus = dict(auto_strat)
        auto_with_focus["_focus_override"] = (103, 1.35)
        resolved_focus = lc.resolve_turn_strategy(auto_with_focus, st_store)
        self.assertEqual(resolved_focus.get("_strategy_key"), "store_flow")
        self.assertEqual(resolved_focus.get("_focus_override"), (103, 1.35))
        res_store = lc.evaluate_weekend_and_shop(st_store, store_strat)
        res_gacha = lc.evaluate_weekend_and_shop(st_gacha, gacha_strat)
        res_mg = lc.evaluate_weekend_and_shop(st_mg, mg_strat)
        self.assertEqual(res_store["lineup_archetype"]["archetype"], "store")
        self.assertNotIn("商店流", res_store["day_tag"])
        self.assertNotIn("实验", res_store["day_tag"])
        self.assertEqual(res_gacha["lineup_archetype"]["archetype"], "gacha")
        self.assertNotIn("扭蛋流", res_gacha["day_tag"])
        self.assertNotIn("实验", res_gacha["day_tag"])
        self.assertEqual(res_mg["lineup_archetype"]["archetype"], "minigame")
        self.assertNotIn("小游戏流", res_mg["day_tag"])
        self.assertNotIn("实验", res_mg["day_tag"])

        # 5. 显式商店流遇到 #82 彩蛋笔记时依旧 100% 必拿，不被降温系数误伤
        st_store_82 = self._make_weekend_state(
            1002,
            [1045, 1011, 1023, 1037],
            gold=140,
            gashapons=[
                {"idx": 1, "cfg_id": 82, "price": 120, "mates": 0},
                {"idx": 2, "cfg_id": 1001, "price": 60, "mates": 0},
                {"idx": 3, "cfg_id": 1002, "price": 60, "mates": 0},
            ],
        )
        res_store_82 = lc.evaluate_weekend_and_shop(st_store_82, store_strat)
        self.assertEqual(res_store_82["best_act"], (6, 17))
        self.assertIn("笔记", res_store_82["best_compact"])

        # 6. 游戏内贴身角标顶栏与训练流一视同仁零流派/实验噪音；控制台 helper 仍可识别实验流派名
        import hud_badges
        _, trough_train = hud_badges.build_badges_for_mode(
            "ycjm01", st_train, strategy=self.strategy, last_turn_scored=[]
        )
        _, trough_store = hud_badges.build_badges_for_mode(
            "ycjm01", st_store, strategy=store_strat, last_turn_scored=[]
        )
        _, trough_mg = hud_badges.build_badges_for_mode(
            "ycjm01", st_mg, strategy=mg_strat, last_turn_scored=[]
        )
        for tr_line in (trough_train, trough_store, trough_mg):
            self.assertNotIn("实验版", tr_line)
            self.assertNotIn("商店流", tr_line)
            self.assertNotIn("小游戏流", tr_line)
        self.assertEqual(hud_badges.get_experimental_strategy_label(store_strat), "")
        self.assertEqual(hud_badges.get_experimental_strategy_label(mg_strat), "小游戏流")
        self.assertEqual(hud_badges.get_experimental_strategy_label(self.strategy), "")

    def test_equipment_advisor_mtime_cache_and_explicit_focus_stat(self):
        """验证 equip_pool.json mtime 自动失效刷新与显式 focus_stat 绕开全局 hud_config.json。"""
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "equip_pool.json")
            hud_path = os.path.join(tmp, "hud_config.json")
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump({"owned_cards": {"11002": {"cfg_id": 11002, "level": 50, "break_level": 4, "awake_level": 1}}}, f)
            with open(hud_path, "w", encoding="utf-8") as f:
                json.dump({"focus": {"stat": 101, "bonus": 1.15}}, f)
            os.utime(pool_path, (1000.0, 1000.0))

            with (
                mock.patch.object(eq_adv, "EQUIP_POOL_FILE", pool_path),
                mock.patch.object(eq_adv, "HUD_CONFIG_FILE", hud_path),
                mock.patch.object(eq_adv, "_CACHED_DATA", None),
                mock.patch.object(eq_adv, "_CACHED_MTIMES", None),
            ):
                _, pool1, _ = eq_adv.load_equip_data()
                self.assertIn("11002", pool1["owned_cards"])
                self.assertNotIn("32003", pool1["owned_cards"])

                # 外部更新 equip_pool.json 且推进 mtime 后，无需 force_reload 自动刷新
                with open(pool_path, "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "owned_cards": {
                                "11002": {"cfg_id": 11002, "level": 50, "break_level": 4, "awake_level": 1},
                                "32003": {"cfg_id": 32003, "level": 50, "break_level": 4, "awake_level": 0},
                            }
                        },
                        f,
                    )
                os.utime(pool_path, (2000.0, 2000.0))
                _, pool2, _ = eq_adv.load_equip_data()
                self.assertIn("32003", pool2["owned_cards"])

                # 显式传入 focus_stat=None 绕开 hud_config.json 中的 stat=101(投射)
                rec_default = eq_adv.recommend_equipments_for_character(1002)
                rec_none = eq_adv.recommend_equipments_for_character(1002, focus_stat=None)
                rec_jump = eq_adv.recommend_equipments_for_character(1002, focus_stat=102)
                score_default_11002 = next(x for x in rec_default["owned_loadout"] if int(x["equip"]["id"]) == 11002)
                score_none_11002 = next(x for x in rec_none["owned_loadout"] if int(x["equip"]["id"]) == 11002)
                score_jump_32003 = next(x for x in rec_jump["owned_loadout"] if int(x["equip"]["id"]) == 32003)
                self.assertIn("投射特化", score_default_11002["train_match"])
                self.assertNotIn("特化", score_none_11002["train_match"])
                self.assertIn("弹跳特化", score_jump_32003["train_match"])

    def test_equipment_advisor_owned_max_whistle_allows_borrow_missing_ssr(self):
        """验证自有 11010 3★满破(break>=4, awake>=3)时走「自有3★薪火之灯+自有3+借1缺失SSR」，未满3★仍必借满破 11010。"""
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "equip_pool.json")
            base_owned = {
                "11002": {"cfg_id": 11002, "level": 50, "break_level": 4, "awake_level": 1},
                "16002": {"cfg_id": 16002, "level": 50, "break_level": 4, "awake_level": 1},
                "16003": {"cfg_id": 16003, "level": 50, "break_level": 4, "awake_level": 1},
                "16004": {"cfg_id": 16004, "level": 50, "break_level": 4, "awake_level": 1},
            }
            with (
                mock.patch.object(eq_adv, "EQUIP_POOL_FILE", pool_path),
                mock.patch.object(eq_adv, "_CACHED_DATA", None),
                mock.patch.object(eq_adv, "_CACHED_MTIMES", None),
            ):
                # 1. 自有 11010 仅 2★ 未满 3★ -> 仍必借好友满破 3★ 11010
                owned_unmax = dict(base_owned)
                owned_unmax["11010"] = {"cfg_id": 11010, "level": 50, "break_level": 4, "awake_level": 2}
                with open(pool_path, "w", encoding="utf-8") as f:
                    json.dump({"owned_cards": owned_unmax}, f)
                os.utime(pool_path, (1000.0, 1000.0))
                rec_unmax = eq_adv.recommend_equipments_for_character(1002, focus_stat=None)
                assist_unmax = rec_unmax["owned_loadout"][0]
                self.assertEqual(int(assist_unmax["equip"]["id"]), 11010)
                self.assertTrue(assist_unmax["is_borrow"])
                self.assertIsNone(assist_unmax.get("owned_info"))
                self.assertEqual(sum(1 for x in rec_unmax["owned_loadout"] if x.get("is_borrow")), 1)
                self.assertNotIn(11010, [int(x["equip"]["id"]) for x in rec_unmax["owned_benched"]])

                # 2. 自有 11010 已满破 3★ (break>=4 且 awake>=3) -> 自有3★薪火之灯 + 自有 3 + 借 1 缺失 SSR
                owned_max = dict(base_owned)
                owned_max["11010"] = {"cfg_id": 11010, "level": 50, "break_level": 4, "awake_level": 3}
                with open(pool_path, "w", encoding="utf-8") as f:
                    json.dump({"owned_cards": owned_max}, f)
                os.utime(pool_path, (2000.0, 2000.0))
                rec_max = eq_adv.recommend_equipments_for_character(1002, focus_stat=None)
                self.assertEqual(len(rec_max["owned_loadout"]), 5)
                assist_max = rec_max["owned_loadout"][0]
                self.assertEqual(int(assist_max["equip"]["id"]), 11010)
                self.assertFalse(assist_max["is_borrow"])
                self.assertIsNotNone(assist_max.get("owned_info"))
                borrowed_cards = [x for x in rec_max["owned_loadout"] if x.get("is_borrow")]
                self.assertEqual(len(borrowed_cards), 1)
                borrowed_id = str(borrowed_cards[0]["equip"]["id"])
                self.assertNotIn(borrowed_id, owned_max)
                self.assertTrue(borrowed_cards[0]["skill_eval"]["active"])

    def test_pvp_22_never_forces_off_rec_stat_or_sr_over_strong_ssrs(self):
        """回归验证：pvp_22 绝不为凑 2+2 形状硬拉非推荐属性或用低分 SR 顶掉满破 SSR，且不输出练度焦虑文案。"""
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "equip_pool.json")
            owned_cards = {
                "11002": {"cfg_id": 11002, "level": 50, "break_level": 4, "awake_level": 2},  # 投射 SSR 高级智能篮球
                "16002": {"cfg_id": 16002, "level": 50, "break_level": 4, "awake_level": 3},  # 投射 SSR 高级跳绳
                "16003": {"cfg_id": 16003, "level": 50, "break_level": 4, "awake_level": 1},  # 运控 SSR 高级杠铃
                "35002": {"cfg_id": 35002, "level": 50, "break_level": 4, "awake_level": 1},  # 防守 SSR 伊澄11号球衣
                "32003": {"cfg_id": 32003, "level": 50, "break_level": 4, "awake_level": 0},  # 弹跳 SSR 起跳之星
                "26001": {"cfg_id": 26001, "level": 45, "break_level": 3, "awake_level": 0},  # 弹跳 SR 动感单车
                "15002": {"cfg_id": 15002, "level": 45, "break_level": 3, "awake_level": 1},  # 意识 SSR 经典录像带
                "15004": {"cfg_id": 15004, "level": 50, "break_level": 4, "awake_level": 0},  # 意识 SSR 进攻之路录音带
                "16004": {"cfg_id": 16004, "level": 50, "break_level": 4, "awake_level": 1},  # 体能 SSR 进阶教练手册(组织者)
                "31001": {"cfg_id": 31001, "level": 50, "break_level": 4, "awake_level": 0},  # 意识 SSR 东部大会冠军戒指(组织者)
            }
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump({"owned_cards": owned_cards}, f)

            with (
                mock.patch.object(eq_adv, "EQUIP_POOL_FILE", pool_path),
                mock.patch.object(eq_adv, "EQUIP_OVERRIDES_FILE", os.path.join(tmp, "no_overrides.json")),
                mock.patch.object(eq_adv, "_CACHED_DATA", None),
                mock.patch.object(eq_adv, "_CACHED_MTIMES", None),
            ):
                # 1. 望月(1012 推荐投射/运控)：运控与防守仅各1张有效SSR，绝不拉弹跳+动感单车凑假2+2
                rec_m = eq_adv.recommend_equipments_for_character(1012, mode="pvp_22", focus_stat=None)
                ids_m = [int(x["equip"]["id"]) for x in rec_m["owned_loadout"]]
                self.assertNotIn(26001, ids_m)
                self.assertIn(35002, ids_m)
                self.assertLess(rec_m["owned_pattern"]["counts"].get("弹跳", 0), 2)
                self.assertEqual(rec_m["owned_pvp_note"], "")

                # 2. 藤松(1014 推荐防守/投射)：绝不丢掉主练防守伊澄球衣去硬凑弹跳×2+意识×2
                rec_f = eq_adv.recommend_equipments_for_character(1014, mode="pvp_22", focus_stat=None)
                ids_f = [int(x["equip"]["id"]) for x in rec_f["owned_loadout"]]
                self.assertNotIn(26001, ids_f)
                self.assertIn(35002, ids_f)
                self.assertEqual(rec_f["owned_pvp_note"], "")

                # 3a. 龙宫寺(1002 推荐投射/意识)护栏：默认池里起跳之星(4破上限卡)高分领先3破录像带，
                #     即使显式 training + pvp_22 也绝不为凑 2+2 踢掉 4破上限卡换低分录像带
                rec_l_guard = eq_adv.recommend_equipments_for_character(1002, mode="pvp_22", archetype="training", focus_stat=None)
                self.assertIn(32003, [int(x["equip"]["id"]) for x in rec_l_guard["owned_loadout"]])
                self.assertEqual(rec_l_guard["owned_pvp_note"], "")

                # 3b. 高配双主练训练池（含投射一砖入魂+高级跳绳、意识千金一掷+经典录像带，不与4破弹跳上限卡冲突）：
                #     训练流合法凑出投射×2+意识×2 并输出集中参考；商店流不输出训练流集中横幅；
                #     pvp_31 严守第一主练(投射)绝不歪凑意识×3
                owned_cards_high = {k: v for k, v in owned_cards.items() if k != "32003"}
                owned_cards_high["31003"] = {"cfg_id": 31003, "level": 50, "break_level": 4, "awake_level": 1}  # 投射 SSR 一砖入魂
                owned_cards_high["36001"] = {"cfg_id": 36001, "level": 50, "break_level": 4, "awake_level": 1}  # 意识 SSR 千金一掷
                with open(pool_path, "w", encoding="utf-8") as f:
                    json.dump({"owned_cards": owned_cards_high}, f)
                os.utime(pool_path, (3000.0, 3000.0))

                rec_l_store = eq_adv.recommend_equipments_for_character(1002, mode="pvp_22", archetype="store", focus_stat=None)
                self.assertEqual(rec_l_store["owned_pvp_note"], "")

                rec_l_train = eq_adv.recommend_equipments_for_character(1002, mode="pvp_22", archetype="training", focus_stat=None)
                self.assertEqual(rec_l_train["owned_pattern"]["archetype"], "pvp_22")
                self.assertEqual(rec_l_train["owned_pattern"]["counts"].get("投射"), 2)
                self.assertEqual(rec_l_train["owned_pattern"]["counts"].get("意识"), 2)
                self.assertNotIn(26001, [int(x["equip"]["id"]) for x in rec_l_train["owned_loadout"]])
                self.assertIn("训练流集中参考", rec_l_train["owned_pvp_note"])

                rec_l_31 = eq_adv.recommend_equipments_for_character(1002, mode="pvp_31", archetype="training", focus_stat=None)
                self.assertLess(rec_l_31["owned_pattern"]["counts"].get("意识", 0), 3)

    def test_skill_advisor_note_pool_mtime_and_display_resolution(self):
        """验证 skill_advisor note_pool mtime 自动刷新与 display 检测优先级（不再硬编码回退 :1）。"""
        with tempfile.TemporaryDirectory() as tmp:
            np_path = os.path.join(tmp, "note_pool.json")
            with open(np_path, "w", encoding="utf-8") as f:
                json.dump({"own_notes": {"99001": {"note_id": 99001, "special_entries": [{"type": 6, "star": 1}]}}}, f)
            os.utime(np_path, (1000.0, 1000.0))

            with (
                mock.patch.object(sa, "NOTE_POOL_PATH", np_path),
                mock.patch.object(sa, "_CACHED_NOTE_POOL", None),
                mock.patch.object(sa, "_CACHED_NOTE_POOL_MTIME", -1.0),
            ):
                self.assertEqual(sa._lookup_note_skill_star(99001, None), 1)
                with open(np_path, "w", encoding="utf-8") as f:
                    json.dump({"own_notes": {"99001": {"note_id": 99001, "special_entries": [{"type": 6, "star": 3}]}}}, f)
                os.utime(np_path, (2000.0, 2000.0))
                self.assertEqual(sa._lookup_note_skill_star(99001, None), 3)

        # display 优先级：显式参数 > screen_capture.query_game_window_display_and_xid() > 环境变量 DISPLAY（不再硬编码 :1）
        with (
            mock.patch.object(sa.screen_capture, "query_game_window_display_and_xid", return_value=(":20", "0xabc")),
            mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=False),
        ):
            self.assertEqual(sa._resolve_capture_display(":9"), ":9")
            self.assertEqual(sa._resolve_capture_display(None), ":20")

        with (
            mock.patch.object(sa.screen_capture, "query_game_window_display_and_xid", return_value=("", "")),
            mock.patch.dict(os.environ, {"DISPLAY": ":0"}, clear=False),
        ):
            self.assertEqual(sa._resolve_capture_display(None), ":0")

        captured_envs = []

        def fake_run(cmd, env=None, **_kwargs):
            captured_envs.append(dict(env or {}))
            raise sa.subprocess.CalledProcessError(1, cmd)

        with (
            mock.patch.object(sa.screen_capture, "query_game_window_display_and_xid", return_value=("", "")),
            mock.patch.dict(os.environ, {}, clear=True),
            mock.patch.object(sa.time, "sleep", return_value=None),
            mock.patch.object(sa.subprocess, "run", side_effect=fake_run),
        ):
            self.assertEqual(sa._resolve_capture_display(None), "")
            sa._probe_and_learn_sync("0x1", [], (1,), None, display=None)
            self.assertEqual(len(captured_envs), 1)
            self.assertNotIn("DISPLAY", captured_envs[0])

    def test_36004_sprout_in_bottle_registered_and_preferred_for_arashiyama(self):
        """验证 36004 瓶中青芽正式入库、带高清图标、自动清洗占位名且在岚山借卡推荐中稳压明日叶队徽。"""
        with tempfile.TemporaryDirectory() as tmp:
            pool_path = os.path.join(tmp, "equip_pool.json")
            with open(pool_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "owned_cards": {
                            "11010": {"cfg_id": 11010, "name": "薪火之灯", "level": 50, "break_level": 4, "awake_level": 3},
                            "32003": {"cfg_id": 32003, "name": "起跳之星", "level": 50, "break_level": 4, "awake_level": 0},
                            "35002": {"cfg_id": 35002, "name": "伊澄11号球衣", "level": 50, "break_level": 4, "awake_level": 1},
                            "15002": {"cfg_id": 15002, "name": "经典录像带", "level": 50, "break_level": 4, "awake_level": 1},
                        },
                        "borrowed_cards": {
                            "36004": {
                                "cfg_id": 36004,
                                "name": "器材36004",
                                "level": 50,
                                "break_level": 4,
                                "awake_level": 3,
                                "borrow_friend": "测试好友",
                            },
                        },
                    },
                    f,
                    ensure_ascii=False,
                )

            with (
                mock.patch.object(eq_adv, "EQUIP_POOL_FILE", pool_path),
                mock.patch.object(eq_adv, "_CACHED_DATA", None),
                mock.patch.object(eq_adv, "_CACHED_MTIMES", None),
            ):
                guide_db, pool, _ = eq_adv.load_equip_data(force_reload=True)
                eq_36004 = guide_db["equipments"].get("36004")
                self.assertIsNotNone(eq_36004)
                self.assertTrue(eq_36004["released"])
                self.assertEqual(eq_36004["name"], "瓶中青芽")
                self.assertEqual(eq_36004["preferred_training"], "弹跳")
                self.assertEqual(eq_36004["action_card_style"], "力")
                self.assertEqual(eq_36004["lv50_composite"], 165)
                self.assertEqual(eq_36004["icon_file"], "36004_瓶中青芽.png")
                if os.path.isdir(eq_adv.ICONS_DIR):
                    self.assertTrue(os.path.isfile(eq_adv.get_equip_icon_path(eq_36004)))
                # 旧缓存占位名自动纠正为正式名
                self.assertEqual(pool["borrowed_cards"]["36004"]["name"], "瓶中青芽")

                rec = eq_adv.recommend_equipments_for_character(1041, focus_stat=None)
                borrowed = [x for x in rec["owned_loadout"] if x.get("is_borrow")]
                self.assertEqual(len(borrowed), 1)
                self.assertEqual(int(borrowed[0]["equip"]["id"]), 36004)
                self.assertEqual(borrowed[0].get("borrow_lender"), "测试好友")


if __name__ == "__main__":
    unittest.main()
