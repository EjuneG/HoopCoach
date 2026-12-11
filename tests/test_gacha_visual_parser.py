#!/usr/bin/env python3
"""扭蛋连抽 3 卡事件触发按需 OCR 与防双计/顶栏瘦身专项回归测试。"""

import os
import sys
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from PIL import Image  # noqa: E402

import edu_state_machine as sm  # noqa: E402
import ev_engine as ev  # noqa: E402
import gacha_visual_parser as gvp  # noqa: E402
import hud_badges  # noqa: E402
import live_coach as lc  # noqa: E402


class TestGachaCardTextMatcher(unittest.TestCase):
    def test_core_card_families_and_upgrade_tiers(self) -> None:
        """覆盖实机直加/升级包/增强/超增强/笔记彩蛋/专注/暴击/训练增强防误判/免费蛋闭集匹配。"""
        cases = [
            (["投射增加++", "主力投射+72,队友属性", "大幅提升", "100"], "gold", 16, 0, 100),
            (
                ["增强款", "运控升级包+", "增强", "额外获得运控+10", "运控属性+30,运控训练", "的训练等级+2", "队友属性中幅提升", "80"],
                "purple",
                1050,
                1,
                80,
            ),
            (["弹跳专注", "消耗所有精力,训练主力", "获得弹跳+48", "队友属性中幅提升", "60"], "blue", 109, 0, 60),
            (
                ["增强款", "运控专注", "增强", "不需消耗所有精力", "消耗所有精力,训练主力", "获得运控+48", "队友属性中幅提升", "60"],
                "blue",
                1112,
                1,
                60,
            ),
            (
                ["增强款", "精力恢复++", "增强", "额外获取20精力上", "限", "立刻恢复90精力,之后每", "天恢复30点,持续4天", "队友属性大幅提升", "100"],
                "gold",
                1024,
                1,
                100,
            ),
            (["精力转换-投射", "消耗所有精力,投射训练", "等级+2,队友属性中幅提", "升", "60"], "blue", 1119, 0, 60),
            (["精力转换-防守", "消耗所有精力,防守训练", "等级+2,队友属性中幅提", "升", "60"], "blue", 1121, 0, 60),
            (
                ["增强款", "防守增加+++", "[增强] 额外获得防守+27", "主力防守+100，队友属性巨幅提升", "120"],
                "rainbow",
                1115,
                1,
                120,
            ),
            (["意识升级包++", "意识属性+40，意识训练", "的训练等级+3", "队友属性大幅提升", "100"], "gold", 57, 0, 100),
            (["器材暴击", "接下来的训练中，器材的", "暴击加成提高5%。队友", "属性小幅提升", "60"], "blue", 28, 0, 60),
            # 超增强笔记彩蛋 + 0 金免费
            (["超增强款", "笔记继承", "[超增强] 额外获得零用钱+50", "直接计算一次笔记", "免费"], "rainbow", 11082, 2, 0),
            # 重要防误判：「训练增强+」标题自带「增强」，绝不可误判为 upgrade_tier=1
            (["训练增强+", "接下来的训练中，主属性+2", "队友属性中幅提升", "80"], "purple", 32, 0, 80),
            # 标题漏读 + 时正文数值自动纠偏
            (["投射增加+", "主力投射+72，队友属性大幅提升", "100"], "gold", 16, 0, 100),
            # 周六补助 & 锁训 & 持续回体 & 熟练度暴涨
            (["周六补助++", "后续每周六获得110零用钱", "100"], "gold", 60, 0, 100),
            (["意识猛增", "意识+100，接下来1周不再能从训练获得意识", "100"], "gold", 10143, 0, 100),
            (["精力恢复+", "恢复精力+60，每日恢复20", "80"], "purple", 23, 0, 80),
            (["熟练度暴涨+", "随机2件器材熟练度达到100", "100"], "gold", 100, 0, 100),
            (["推荐属性++", "主力两项推荐属性+36", "队友属性大幅提升", "100"], "gold", 1127, 0, 100),
            (["推荐属性+", "主力两项推荐属性+24", "队友属性中幅提升", "80"], "purple", 1126, 0, 80),
            (["推荐属性", "主力两项推荐属性+15", "队友属性小幅提升", "60"], "blue", 1125, 0, 60),
            # Issue #23 官方图鉴真名与低清/折行/杂行/增强词条/必定成功压测
            (["额外零用钱", "接下来每个周六开始前，获得40零用钱", "60"], "blue", 58, 0, 60),
            (["增强款", "额外零用钱", "[增强] 额外获得40零用钱", "接下来每个周开始前，获得40零用钱", "60"], "blue", 1058, 1, 60),
            (["增强款", "延迟满足+", "[增强] 额外获得全属性+5", "5天后，全队成员获得全", "性+20", "100"], "gold", 1098, 1, 100),
            (["话8:10", "弹跳专注", "消花所有精力，训练主力", "获得弹跳+48", "60"], "blue", 109, 0, 60),
            (["增强款", "意识猛增", "[增强] 额外获得30意识", "获得100意识，接下来的一周，不再能从训练中获得意识", "100"], "gold", 101430, 1, 100),
            (["超增强款", "推荐属性++", "[超增强] 额外获得推荐属性+15", "主力两项推荐属性+36", "100"], "gold", 112700, 2, 100),
            (["增强款", "超前消费", "[增强] 额外获得100零用钱", "立刻获得300零用钱，接下来打工收益-60", "100"], "gold", 101510, 1, 100),
            (["全属性增加+", "主力全属性+6，队友属性中幅提升", "80"], "purple", 2, 0, 80),
            (["必定成功", "接下来2天内，训练必定成功", "60"], "blue", 205, 0, 60),
        ]
        for lines, color, exp_cid, exp_tier, exp_price in cases:
            with self.subTest(title=lines[0]):
                res = gvp.match_gacha_card_from_text(lines, tier_color=color)
                self.assertTrue(res["matched"], msg=f"failed: {res}")
                self.assertEqual(res["cfg_id"], exp_cid)
                self.assertEqual(res["upgrade_tier"], exp_tier)
                self.assertEqual(res["price"], exp_price)

        # 额外校验增强词条字段与 4/5 位 ID 档位透传
        r_10151 = gvp.match_gacha_card_from_text(
            ["增强款", "超前消费", "[增强] 额外获得100零用钱", "立刻获得300零用钱，接下来打工收益-60", "100"],
            tier_color="gold",
        )
        self.assertEqual(r_10151["visual_override"]["extra_gold"], 100)
        self.assertEqual(ev._resolve_gasha_upgrade_tier(r_10151["cfg_id"], r_10151["visual_override"]), (10151, 1))
        r_full = gvp.match_gacha_card_from_text(
            ["增强款", "精力恢复", "[增强] 额外恢复全部精力", "立刻恢复40精力，之后每天恢复10点，持续4天", "60"],
            tier_color="blue",
        )
        self.assertTrue(r_full["visual_override"]["full_ps_heal"])
        r_ss = gvp.match_gacha_card_from_text(["必定成功", "接下来2天内，训练必定成功", "60"], tier_color="blue")
        st_hi = sm.make_initial_state()
        st_hi["ps"] = 100
        st_hi["exp_round"] = 6
        ev_ss_hi, _, _ = ev.calc_gashapon_dynamic_ev(
            r_ss["cfg_id"], 60, 0, st_hi, visual_override=r_ss["visual_override"]
        )
        self.assertLess(ev_ss_hi, 10.0)

    def test_no_double_count_when_cs_dispatch_precedes_sc_effect(self) -> None:
        """实机日志铁证回归：dispatch cs_select_team_building 早于 sc_team_building_effect 15 行时绝不双计成第 3 颗，且单抽 is_finish=true 绝不误解锁。"""
        st = sm.make_initial_state()
        st["round_type"] = 2
        st["weekend_day"] = 2
        st["exp_round"] = 7
        st["round"] = 5
        st["ps"] = 71
        st["gold"] = 352
        st["main_char_id"] = 1029
        st["ycjm_scene"] = "ycjm01"
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态: 11 {}")
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>OpenUIView</color> 300 true ui.view.education.edu_item.edu_item_select_view",
        )
        sm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  edu_team_building_data = {
    edu_team_building_state_data = {
      select_cnt = 0,
      team_building_list = {
        { price = { {key = 1,value = 110} }, team_building_cfg_id = 1082, teammate_data_list = {} },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 4, teammate_data_list = {} },
        { price = { {key = 1,value = 80} }, team_building_cfg_id = 10, teammate_data_list = {} }
      }
    },
    is_continue = false
  }
}""",
        )
        # 1) 买第 1 颗后依次收到：LockData -> currency -> pending -> dispatch cs_select_team_building -> 15行后 sc_team_building_effect { is_finish = false }
        sm.update_ui_state_from_line(st, "request_call: education.cs_select_team_building { index = 1 }")
        sm.update_ui_state_from_line(st, "[EDU_MODEL]LockData 锁育成数据")
        sm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {\n  currency_list = { {key = 1,value = 242} }\n}")
        sm.update_state_from_token(
            st, "[EDU_MODEL] 更新育成数据 {\n  pending_team_building_list = { {cfg_id = 1082} }\n}"
        )
        sm.update_ui_state_from_line(st, "dispatch: education.cs_select_team_building { index = 1 }")
        # 此时尚未收到 sc_team_building_effect，绝不能抢跑解锁！
        self.assertTrue(st["train_anim_lock"])
        self.assertEqual(st["gasha_select_cnt"], 0)
        self.assertEqual(st["gasha_chain_event_seq"], 0)

        sm.update_ui_state_from_line(st, "dispatch: education.sc_team_building_effect {")
        sm.update_ui_state_from_line(st, "  is_finish = false")
        sm.update_ui_state_from_line(st, "}")
        self.assertFalse(st["train_anim_lock"])
        self.assertTrue(st["gasha_is_continue"])
        self.assertTrue(st["gasha_pool_stale"])
        self.assertEqual(st["gasha_select_cnt"], 1)
        self.assertEqual(st["gasha_chain_event_seq"], 1)

        gacha_strat = lc.load_strategy("gacha_flow")
        wk_stale = ev.evaluate_weekend_and_shop(st, gacha_strat)
        self.assertEqual(wk_stale["gasha_continue_step"], 2)
        specs_stale, trough_stale = hud_badges.build_badges_for_mode(
            "weekend_gashapon",
            st,
            last_wk_adv=wk_stale,
            hud_config={"recommendations": {"weekend": True, "secondary": True}},
        )
        self.assertEqual(specs_stale, [])
        clean_trough = hud_badges.strip_markup_to_clean_text(trough_stale)
        self.assertIn("连抽第2颗", clean_trough)
        self.assertLessEqual(len(clean_trough), 34, msg=f"trough too long: {clean_trough!r}")

    def test_single_draw_is_finish_true_never_triggers_chain_unlock(self) -> None:
        """单抽未触发连抽（sc_team_building_effect { is_finish = true }）绝不误触发连抽解锁。"""
        st = sm.make_initial_state()
        st["round_type"] = 2
        st["weekend_day"] = 1
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态: 11 {}")
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>OpenUIView</color> 300 true ui.view.education.edu_item.edu_item_select_view",
        )
        sm.update_ui_state_from_line(st, "request_call: education.cs_select_team_building { index = 1 }")
        sm.update_state_from_token(
            st, "[EDU_MODEL] 更新育成数据 {\n  pending_team_building_list = { {cfg_id = 16} }\n}"
        )
        sm.update_ui_state_from_line(st, "dispatch: education.cs_select_team_building { index = 1 }")
        sm.update_ui_state_from_line(st, "dispatch: education.sc_team_building_effect {")
        sm.update_ui_state_from_line(st, "  is_finish = true")
        sm.update_ui_state_from_line(st, "}")
        self.assertTrue(st["train_anim_lock"])
        self.assertFalse(st["gasha_pool_stale"])
        self.assertEqual(st["gasha_chain_event_seq"], 0)

    def test_edu_spell_skill_popup_retriggers_chain_ocr_without_double_count(self) -> None:
        """实机铁证回归：连抽触发春澄/羽濑川技能特写弹窗 (edu_spell_skill_view) 时，弹出暂挂、关闭后推进 event_seq 重扫增强款且不双计颗数。"""
        st = sm.make_initial_state()
        st["round_type"] = 2
        st["weekend_day"] = 2
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态: 11 {}")
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>OpenUIView</color> 300 true ui.view.education.edu_item.edu_item_select_view",
        )
        sm.update_ui_state_from_line(st, "request_call: education.cs_select_team_building { index = 1 }")
        sm.update_state_from_token(
            st, "[EDU_MODEL] 更新育成数据 {\n  pending_team_building_list = { {cfg_id = 7}, {cfg_id = 19} }\n}"
        )
        sm.update_ui_state_from_line(st, "dispatch: education.sc_team_building_effect {")
        sm.update_ui_state_from_line(st, "  is_finish = false")
        sm.update_ui_state_from_line(st, "}")
        self.assertEqual(st["gasha_select_cnt"], 2)
        self.assertEqual(st["gasha_chain_event_seq"], 1)

        # 假设 0.8s 时误扫了未增强前旧池并清了 stale，1s 后弹出技能特写弹窗，3s 后关闭
        st["gasha_pool_stale"] = False
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>OpenUIView</color> 916927 true ui.view.education.edu_spell_skill_view",
        )
        self.assertTrue(st["gasha_spell_popup_open"])
        self.assertTrue(st["gasha_pool_stale"])

        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>CloseUIView</color> 917301 ui.view.education.edu_spell_skill_view TopRoot 2",
        )
        self.assertFalse(st["gasha_spell_popup_open"])
        self.assertTrue(st["gasha_pool_stale"])
        self.assertEqual(st["gasha_select_cnt"], 2)  # 严禁重复计颗数！
        self.assertEqual(st["gasha_chain_event_seq"], 2)  # 推进事件号，触发对增强定型 3 卡的精准 OCR

    def test_controller_retry_graceful_degrade_and_cross_run_reset(self) -> None:
        """控制器：首帧暗场重试、成功回填解 stale、跨局 cancel_pending 后 seq=1 可再次触发。"""
        black = Image.new("RGB", (1280, 720), (10, 10, 10))
        white_cards = Image.new("RGB", (1280, 720), (245, 245, 245))
        frames = [black, white_cards]
        calls = {"cap": 0, "ocr": 0}

        class _FakeOcr:
            def recognize_text(self, crop, single_line=False):
                calls["ocr"] += 1
                idx = (calls["ocr"] - 1) % 3
                samples = [
                    ["投射增加++", "主力投射+72，队友属性大幅提升", "100"],
                    ["增强款", "运控升级包+", "[增强] 额外获得运控+10", "运控属性+30，运控训练的训练等级+2", "80"],
                    ["器材暴击", "接下来的训练中，器材的暴击加成提高5%", "60"],
                ]
                return {"ok": True, "lines": samples[idx], "text": " ".join(samples[idx])}

        st = sm.make_initial_state()
        st["gasha_is_continue"] = True
        st["gasha_pool_stale"] = True
        st["gasha_chain_event_seq"] = 1
        done_evt = threading.Event()
        resolved_holder = {}

        def _on_res(seq, glist, meta):
            resolved_holder["seq"] = seq
            resolved_holder["glist"] = glist
            done_evt.set()

        def _cap():
            calls["cap"] += 1
            return frames[min(calls["cap"] - 1, len(frames) - 1)]

        ctrl = gvp.GachaChainAutoCaptureController(
            on_resolved=_on_res,
            is_event_still_pending=lambda s: st["gasha_pool_stale"] and st["gasha_chain_event_seq"] == s,
            capture_fn=_cap,
            ocr_engine=_FakeOcr(),
            initial_delay_sec=0.01,
            retry_delay_sec=0.01,
            max_attempts=2,
        )
        try:
            self.assertTrue(ctrl.trigger_for_event(1))
            self.assertFalse(ctrl.trigger_for_event(1))  # 同 seq 去重
            self.assertTrue(done_evt.wait(timeout=2.0))
            self.assertEqual(calls["cap"], 2)  # 首帧暗场 -> 重试 1 次成功
            self.assertTrue(gvp.apply_visual_gacha_pool_to_state(st, resolved_holder["glist"], expected_event_seq=1))
            self.assertFalse(st["gasha_pool_stale"])
            self.assertEqual([g["cfg_id"] for g in st["gashapon_list"]], [16, 1050, 28])

            # 跨局重置：cancel_pending 后 seq=1 可重新触发
            ctrl.cancel_pending()
            st["gasha_pool_stale"] = True
            st["gasha_chain_event_seq"] = 1
            done_evt.clear()
            self.assertTrue(ctrl.trigger_for_event(1))
            self.assertTrue(done_evt.wait(timeout=2.0))
        finally:
            ctrl.close()


class TestGachaChainOfflineReferenceImages(unittest.TestCase):
    def test_archived_real_screenshots_end_to_end(self) -> None:
        """离线回归：校验 screenshots/gacha_chain_refs/ 下已归档实机样图 100% 精准识别与排序。"""
        ref_dir = os.path.join(ROOT, "screenshots", "gacha_chain_refs")
        cases = [
            ("01_chain_enh_purple_vs_gold.jpg", [16, 1050, 109], [100, 80, 60], [0, 0, 0]),
            ("02_rainbow_enh_gold_upgrade_crit.jpg", [1115, 57, 28], [120, 100, 60], [0, 0, 0]),
            ("03_drain_ps_convert_and_focus_with_mate.jpg", [1119, 108, 1121], [60, 60, 60], [0, 0, 1]),
            ("04_chain3_allstat_enhgold_psregen.jpg", [1, 1018, 22], [60, 100, 60], [0, 0, 0]),
            ("05_chain4_recommended_stat_gold.jpg", [1, 1127, 22], [60, 100, 60], [0, 0, 0]),
            ("06_enh_ps_regen_cap20_with_mate.jpg", [1024, 17, 4], [100, 100, 60], [0, 1, 0]),
            ("07_chain2_enh_ps_regen_cap20.jpg", [1024, 5, 4], [100, 60, 60], [0, 0, 0]),
            ("08_enh_focus_no_drain_with_mate.jpg", [8, 1112, 117], [60, 60, 120], [0, 1, 0]),
        ]
        existing = [(fn, cids, ps, ms) for fn, cids, ps, ms in cases if os.path.isfile(os.path.join(ref_dir, fn))]
        if not existing:
            self.skipTest("screenshots/gacha_chain_refs not present in public export")
        eng = gvp.locr.get_default_ocr_engine()
        if eng is None:
            self.skipTest("local OCR backend unavailable")
        probe = eng.recognize_text(Image.new("RGB", (64, 32), (255, 255, 255)), single_line=True)
        if probe.get("backend") == "unavailable":
            self.skipTest("local OCR backend unavailable")
        for fn, exp_cids, exp_prices, exp_mates in existing:
            with self.subTest(image=fn):
                img = Image.open(os.path.join(ref_dir, fn)).convert("RGB")
                res = gvp.parse_gacha_chain_frame(img, ocr_engine=eng)
                self.assertTrue(res["ok"], msg=f"parse failed: {res}")
                self.assertEqual([g["cfg_id"] for g in res["gashapon_list"]], exp_cids)
                self.assertEqual([g["price"] for g in res["gashapon_list"]], exp_prices)
                self.assertEqual([g["mates"] for g in res["gashapon_list"]], exp_mates)

        # 实机图 03 完整端到端决策验收：第 3 周日 99/130 精力、349 金面对三张「消耗所有精力」蓝卡，必须全部算负并果断建议放弃停手！
        p03 = os.path.join(ref_dir, "03_drain_ps_convert_and_focus_with_mate.jpg")
        if os.path.isfile(p03):
            res03 = gvp.parse_gacha_chain_frame(Image.open(p03).convert("RGB"), ocr_engine=eng)
            st = sm.make_initial_state()
            st["round_type"] = 2
            st["weekend_day"] = 2
            st["exp_round"] = 21
            st["round"] = 15
            st["ps"] = 99
            st["gold"] = 349
            st["main_char_id"] = 1029
            st["gasha_is_continue"] = True
            st["gasha_select_cnt"] = 1
            st["gasha_pool_stale"] = True
            st["gasha_chain_event_seq"] = 1
            self.assertTrue(gvp.apply_visual_gacha_pool_to_state(st, res03["gashapon_list"], expected_event_seq=1))
            wk03 = ev.evaluate_weekend_and_shop(st, lc.load_strategy("gacha_flow"))
            self.assertEqual(wk03["gasha_continue_action"], "stop")
            for sg in wk03["scored_gashapon"]:
                self.assertLess(sg["ev"], 0.0)
                self.assertLess(sg["ps_gain"], -90)

    def test_enhanced_stamina_cap20_and_no_drain_focus_valuation(self) -> None:
        """实机铁证估值回归：1024 增强精力恢复++ 精确计入 +20 精力上限与 ps_cap_after；1112 增强运控专注免耗体白嫖 +48。"""
        strat = lc.load_strategy("gacha_flow")

        # 1) 1024 增强精力恢复++ vs 普通 24（第 5 周周日 105/130 体：普通 24 仅吃 25 体即顶上限，1024 上限升至 150 多吃 20 体 + 上限复利）
        st_w5 = sm.make_initial_state()
        st_w5["round_type"] = 2
        st_w5["weekend_day"] = 2
        st_w5["exp_round"] = 35
        st_w5["round"] = 25
        st_w5["ps"] = 105
        st_w5["ps_max"] = 130
        st_w5["gold"] = 443
        st_w5["main_char_id"] = 1029
        st_w5["gashapon_list"] = [
            {"idx": 1, "cfg_id": 1024, "price": 100, "mates": 0, "visual_override": {"extra_ps_cap": 20}},
            {"idx": 2, "cfg_id": 24, "price": 100, "mates": 0},
            {"idx": 3, "cfg_id": 4, "price": 60, "mates": 0},
        ]
        wk5 = ev.evaluate_weekend_and_shop(st_w5, strat)
        by_cid = {g["cfg_id"]: g for g in wk5["scored_gashapon"]}
        self.assertEqual(by_cid[1024]["ps_cap_after"], 150)
        self.assertEqual(by_cid[24]["ps_cap_after"], 130)
        self.assertEqual(by_cid[1024]["ps_gain"], 90)  # 立回维持 90 不再虚高 ×1.20
        self.assertIn("+20上限", by_cid[1024]["short_tag"])
        self.assertGreater(by_cid[1024]["ev"], by_cid[24]["ev"] + 8.0)

        # 2) 1112 增强运控专注（免耗体）vs 普通 112（耗光 95 体）
        st_w6 = sm.make_initial_state()
        st_w6["round_type"] = 2
        st_w6["weekend_day"] = 1
        st_w6["exp_round"] = 41
        st_w6["round"] = 29
        st_w6["ps"] = 95
        st_w6["ps_max"] = 130
        st_w6["gold"] = 503
        st_w6["main_char_id"] = 1029
        st_w6["gashapon_list"] = [
            {"idx": 1, "cfg_id": 8, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 1112, "price": 60, "mates": 1},
            {"idx": 3, "cfg_id": 112, "price": 60, "mates": 1},
        ]
        wk6 = ev.evaluate_weekend_and_shop(st_w6, strat)
        by_cid6 = {g["cfg_id"]: g for g in wk6["scored_gashapon"]}
        self.assertEqual(by_cid6[1112]["ps_gain"], 0)
        self.assertEqual(by_cid6[112]["ps_gain"], -95)
        self.assertIn("免耗体", by_cid6[1112]["short_tag"])
        self.assertGreater(by_cid6[1112]["ev"], by_cid6[8]["ev"])  # 60金+48+队友 > 60金+30
        self.assertGreater(by_cid6[1112]["ev"], by_cid6[112]["ev"] + 50.0)  # 免耗体较耗光95体高出整段体力势能
        self.assertGreater(by_cid6[8]["ev"], by_cid6[112]["ev"])  # 即便在末周，耗光95体也远不如普通+30蓝蛋

        # 3) 中前期（W3 海滩前夕 95/130 体）：原版 112 耗光体力必为大负值，1112 免耗体依然高正值
        st_w3 = dict(st_w6)
        st_w3["exp_round"] = 21
        st_w3["round"] = 15
        st_w3["weekend_day"] = 2
        wk3 = ev.evaluate_weekend_and_shop(st_w3, strat)
        by_cid3 = {g["cfg_id"]: g for g in wk3["scored_gashapon"]}
        self.assertGreater(by_cid3[1112]["ev"], 80.0)
        self.assertLess(by_cid3[112]["ev"], 0.0)

    def test_dirty_slots_state_tracking_and_incremental_single_slot_ocr(self) -> None:
        """实机铁证回归(2026-12-11)：跨行 cs_select_team_building 精准记录被买走槽位，单槽位增量 OCR 保留旧卡真值并识别彩蛋青紫渐变。"""
        st = sm.make_initial_state()
        st["round_type"] = 2
        st["weekend_day"] = 2
        st["exp_round"] = 35
        tok_init = """[EDU_MODEL] 更新育成数据 {
  edu_team_building_data = {
    edu_team_building_state_data = {
      team_building_list = {
        { price = { {key = 1,value = 100} }, team_building_cfg_id = 1024, teammate_data_list = {} },
        { price = { {key = 1,value = 100} }, team_building_cfg_id = 17, teammate_data_list = { {teammate_cfg_id = 1032} } },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 4, teammate_data_list = {} }
      }
    }
  }
}"""
        sm.update_state_from_token(st, tok_init)
        self.assertEqual(st["gasha_dirty_slots"], set())

        # 1) 跨行 request_call 买槽 2 -> 触发连抽 -> 仅标记脏槽 {2}
        for ln in (
            "[12-11 00:45:57]:[INFO] request_call:    education.cs_select_team_building    {",
            "  index = 2,",
            "  is_choose = true",
            "}",
            "[12-11 00:45:57]:[INFO] dispatch:    education.sc_team_building_effect    {",
            "  is_finish = false,",
            "}",
        ):
            sm.update_ui_state_from_line(st, ln)
        self.assertTrue(st["gasha_is_continue"])
        self.assertTrue(st["gasha_pool_stale"])
        self.assertEqual(st["gasha_last_bought_idx"], 2)
        self.assertEqual(st["gasha_dirty_slots"], {2})

        # 2) 若上一颗尚未完成 OCR 玩家又立刻买了槽 3 -> 脏槽自动累积为 {2, 3} 防旧卡错用
        sm.update_ui_state_from_line(st, "request_call: education.cs_select_team_building { index = 3, is_choose = true }")
        sm.update_ui_state_from_line(st, "dispatch: education.sc_team_building_effect { is_finish = false }")
        self.assertEqual(st["gasha_dirty_slots"], {2, 3})

        # 3) 离线参考图存在时：校验 06->07 单槽位增量 OCR 与 08 无粉彩蛋 #117 颜色分类
        ref_dir = os.path.join(ROOT, "screenshots", "gacha_chain_refs")
        p07 = os.path.join(ref_dir, "07_chain2_enh_ps_regen_cap20.jpg")
        p08 = os.path.join(ref_dir, "08_enh_focus_no_drain_with_mate.jpg")
        eng = gvp.locr.get_default_ocr_engine()
        if os.path.isfile(p07) and os.path.isfile(p08) and eng is not None:
            probe = eng.recognize_text(Image.new("RGB", (64, 32), (255, 255, 255)), single_line=True)
            if probe.get("backend") != "unavailable":
                base_pool = [dict(x) for x in st["gashapon_list"]]
                res_inc = gvp.parse_gacha_chain_frame(
                    Image.open(p07).convert("RGB"),
                    ocr_engine=eng,
                    base_pool=base_pool,
                    target_slots={2},
                )
                self.assertTrue(res_inc["ok"], msg=f"incremental parse failed: {res_inc}")
                self.assertEqual(res_inc["mode"], "incremental")
                self.assertEqual(res_inc["ocr_slots"], [2])
                self.assertEqual([g["cfg_id"] for g in res_inc["gashapon_list"]], [1024, 5, 4])
                self.assertEqual([g["price"] for g in res_inc["gashapon_list"]], [100, 60, 60])
                self.assertTrue(res_inc["cards"][0].get("reused"))
                self.assertTrue(res_inc["cards"][2].get("reused"))
                self.assertFalse(res_inc["cards"][1].get("reused", False))

                # 回填成功后必须清空 gasha_dirty_slots 与 gasha_last_bought_idx
                seq_now = st["gasha_chain_event_seq"]
                self.assertTrue(gvp.apply_visual_gacha_pool_to_state(st, res_inc["gashapon_list"], expected_event_seq=seq_now))
                self.assertEqual(st["gasha_dirty_slots"], set())
                self.assertEqual(st["gasha_last_bought_idx"], 0)

                # 08 图卡 3 (#117 无粉彩蛋) 标题色阶必须精准判定为 rainbow
                im08 = Image.open(p08).convert("RGB")
                bx08 = gvp._compute_three_card_boxes(*im08.size)
                self.assertEqual(gvp._classify_card_tier_color(im08.crop(bx08[2])), "rainbow")


if __name__ == "__main__":
    unittest.main()
