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

    def test_issue32_winrt_cjk_spaced_ocr_all_card_families(self) -> None:
        """Issue #32 回归：Windows.Media.Ocr (zh-Hans) 中文逐字插空格、打折双价与离散数字全系闭集识别。"""
        import re
        import local_ocr

        # 1) CJK 空格折叠保留英文词间空格与打折双价
        self.assertEqual(local_ocr.collapse_cjk_ocr_spaces("投 射 增 加 + +"), "投射增加++")
        self.assertEqual(local_ocr.collapse_cjk_ocr_spaces("主 力 投 射 + 72 ， 队 友 属 性"), "主力投射+72，队友属性")
        self.assertEqual(local_ocr.collapse_cjk_ocr_spaces("Hoop Coach"), "Hoop Coach")
        self.assertEqual(local_ocr.collapse_cjk_ocr_spaces("100 90"), "100 90")

        def _sim_winrt(line: str) -> str:
            toks = re.findall(r"[\u4e00-\u9fff]|[A-Za-z0-9]+|[^\s]", line)
            return local_ocr.clean_ocr_text(" ".join(toks))

        cases = [
            (["投射增加++", "主力投射+ 7 2,队友属性", "大幅提升", "1 0 0"], "gold", 16, 100),
            (
                ["增强款", "运控升级包+", "[增强] 额外获得运控+10", "运控属性+30,运控训练", "的训练等级+2", "8 0"],
                "purple",
                1050,
                80,
            ),
            (["弹跳专注", "消耗所有精力,训练主力", "获得弹跳+48", "6 0"], "blue", 109, 60),
            (
                ["增强款", "运控专注", "[增强] 不需消耗所有精力", "消耗所有精力,训练主力", "获得运控+48", "060"],
                "blue",
                1112,
                60,
            ),
            (
                ["增强款", "精力恢复++", "[增强] 额外获取20精力上限", "立刻恢复90精力,之后每天恢复30点,持续4天", "0100"],
                "gold",
                1024,
                100,
            ),
            (["精力转换-投射", "消耗所有精力,投射训练", "等级+2,队友属性中幅提升", "60"], "blue", 1119, 60),
            (["意识升级包++", "意识属性+40，意识训练", "的训练等级+3", "100"], "gold", 57, 100),
            (["超增强款", "笔记继承", "[超增强] 额外获得零用钱+50", "直接计算一次笔记", "免 费"], "rainbow", 11082, 0),
            (["意识猛增", "意识+100，接下来1周不再能从训练获得意识", "100"], "gold", 10143, 100),
            (
                ["超增强款", "占星", "打工不减益,额外", "获得100零用钱", "立刻获取300零用钱", "打折", "1 0 0 9 0"],
                "gold",
                1015100,
                90,
            ),
            (["必定成功", "接下来4回合，训练必定成功", "60"], "blue", 205, 60),
        ]
        for raw_lns, color, exp_cid, exp_price in cases:
            winrt_lns = [_sim_winrt(x) for x in raw_lns]
            with self.subTest(exp_cid=exp_cid, winrt_lns=winrt_lns):
                res = gvp.match_gacha_card_from_text(winrt_lns, tier_color=color)
                self.assertTrue(res["matched"], msg=f"WinRT spaced match failed: {winrt_lns} -> {res}")
                self.assertEqual(res["cfg_id"], exp_cid)
                self.assertEqual(res["price"], exp_price)

        # 确认 1024 增强精力恢复++ 在 WinRT 空格下完整保留 extra_ps_cap=20
        r_1024 = gvp.match_gacha_card_from_text(
            [_sim_winrt(x) for x in ["增强款", "精力恢复++", "[增强] 额外获取20精力上限", "立刻恢复90精力,之后每天恢复30点,持续4天", "100"]],
            tier_color="gold",
        )
        self.assertEqual((r_1024.get("visual_override") or {}).get("extra_ps_cap"), 20)

    def test_issue32_controller_retries_on_partial_unmatched_and_records_diag(self) -> None:
        """Issue #32 回归：翻卡过渡帧通过白底门禁但 OCR 残缺 (partial_or_unmatched_cards) 时必须重试直至稳定，并记录脱敏诊断。"""
        white_cards = Image.new("RGB", (1280, 720), (245, 245, 245))
        calls = {"ocr": 0}

        class _FlakyThenWinRtOcr:
            def recognize_text(self, crop, single_line=False):
                calls["ocr"] += 1
                # 第 1 帧（增量单槽位 attempt 1）：模拟翻卡半帧残影乱码 -> partial_or_unmatched_cards
                if calls["ocr"] == 1:
                    return {"ok": True, "lines": ["模 糊 残 影"], "text": "模 糊 残 影"}
                # 第 2 帧（attempt 2）：翻卡稳定后的 WinRT 汉字插空格卡面
                return {
                    "ok": True,
                    "lines": ["投 射 增 加 + +", "主 力 投 射 + 7 2 ， 队 友 属 性", "1 0 0"],
                    "text": "投 射 增 加 + + 主 力 投 射 + 7 2 1 0 0",
                }

        st = sm.make_initial_state()
        st["gasha_is_continue"] = True
        st["gasha_pool_stale"] = True
        st["gasha_chain_event_seq"] = 1
        st["gasha_dirty_slots"] = {3}
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 55, "price": 100, "mates": 0},
            {"idx": 2, "cfg_id": 109, "price": 60, "mates": 1},
            {"idx": 3, "cfg_id": 106, "price": 100, "mates": 0},
        ]
        done_evt = threading.Event()
        diags: list[dict] = []
        resolved_holder: dict = {}

        ctrl = gvp.GachaChainAutoCaptureController(
            on_resolved=lambda seq, gl, _m: (resolved_holder.update(seq=seq, glist=gl), done_evt.set()),
            on_diag=lambda d: diags.append(d),
            is_event_still_pending=lambda s: st["gasha_pool_stale"] and st["gasha_chain_event_seq"] == s,
            get_parse_context=lambda _s: (list(st["gashapon_list"]), set(st["gasha_dirty_slots"])),
            capture_fn=lambda: white_cards,
            ocr_engine=_FlakyThenWinRtOcr(),
            initial_delay_sec=0.01,
            retry_delay_sec=0.01,
            max_attempts=4,
        )
        try:
            self.assertTrue(ctrl.trigger_for_event(1))
            self.assertTrue(done_evt.wait(timeout=2.0))
            self.assertEqual([g["cfg_id"] for g in resolved_holder["glist"]], [55, 109, 16])
            self.assertGreaterEqual(len(diags), 2)
            self.assertEqual(diags[0]["reason"], "partial_or_unmatched_cards")
            self.assertTrue(diags[-1]["ok"])
            last_d = ctrl.get_last_diagnostic()
            self.assertIsNotNone(last_d)
            self.assertTrue(last_d["ok"])
        finally:
            ctrl.close()

    def test_issue32_pending_list_unique_slot_fallback_when_index_missing(self) -> None:
        """Issue #32 回归：cs_select_team_building 日志不含 index 时，从服务端权威 pending_team_building_list 唯一反推脏槽位。"""
        st = sm.make_initial_state()
        st["round_type"] = 1
        st["exp_round"] = 40
        st["main_char_id"] = 1032
        st["teammate_char_ids"] = [1029, 1037, 1036, 1021, 1032]
        sm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  edu_team_building_data = {
    edu_team_building_state_data = {
      team_building_list = {
        { price = { {key = 1,value = 100} }, team_building_cfg_id = 55, teammate_data_list = {} },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 109, teammate_data_list = { {teammate_cfg_id = 1021} } },
        { price = { {key = 1,value = 100} }, team_building_cfg_id = 106, teammate_data_list = {} }
      }
    }
  }
}""",
        )
        # 第 1 购（无 index 字段）：买 #106 -> 唯一命中槽 3
        sm.update_ui_state_from_line(st, "request_call: education.cs_select_team_building {")
        sm.update_state_from_token(
            st, "[EDU_MODEL] 更新育成数据 {\n  pending_team_building_list = { {cfg_id = 106} }\n}"
        )
        sm.update_ui_state_from_line(st, "dispatch: education.sc_team_building_effect {")
        sm.update_ui_state_from_line(st, "  is_finish = false,")
        self.assertEqual(st["gasha_dirty_slots"], {3})

        # 第 2 购（无 index 字段）：买 #55 -> 唯一命中槽 1，脏槽累积为 {1, 3}
        sm.update_ui_state_from_line(st, "request_call: education.cs_select_team_building {")
        sm.update_state_from_token(
            st, "[EDU_MODEL] 更新育成数据 {\n  pending_team_building_list = { {cfg_id = 106}, {cfg_id = 55} }\n}"
        )
        sm.update_ui_state_from_line(st, "dispatch: education.sc_team_building_effect {")
        sm.update_ui_state_from_line(st, "  is_finish = false,")
        self.assertEqual(st["gasha_dirty_slots"], {1, 3})


class TestGachaChainOfflineReferenceImages(unittest.TestCase):
    @unittest.skipIf(
        os.environ.get("LQSN_SKIP_REAL_OCR") == "1",
        "fast mode skips real-image OCR; run with --ocr or --all",
    )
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
        if os.environ.get("LQSN_SKIP_REAL_OCR") == "1":
            return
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

    def test_waka_astrology_super_enhanced_ocr_and_discount_price(self) -> None:
        """实机铁证回归(2026-12-14)：和歌「占星」超增强卡覆盖名称横幅、跨行词条与打折划价粘连全系闭集识别。"""
        # 1) 实机原图 OCR 行精确复现：超增强款 #10151 超前消费（占星框跨行折行 + 打折红贴纸 + '10090' 粘连价）
        real_10151 = [
            "超增强款", "占星", "打工不减益,额外", "获得100零用钱",
            "立刻获取300零用钱。所", "有打工的基础零用钱", "队友属性大幅提升", "打折", "10090",
        ]
        r151 = gvp.match_gacha_card_from_text(real_10151, tier_color="gold")
        self.assertTrue(r151["matched"])
        self.assertEqual((r151["base_cfg_id"], r151["cfg_id"], r151["upgrade_tier"], r151["price"], r151["title"]), (10151, 1015100, 2, 90, ""))
        self.assertIn("打工不减益", r151["enh_line"])
        self.assertIn("获得100零用钱", r151["enh_line"])
        self.assertEqual(r151.get("visual_override", {}).get("extra_gold"), 100)
        self.assertTrue(r151.get("visual_override", {}).get("no_work_penalty"))

        # 2) 全 89 种代表性占星超增强无标题卡：紧凑表驱动矩阵 (lines, tier, base, cfg, price, override_checks)
        astro_matrix = (
            (("超增强款", "占星", "该属性+14,一项推荐属性+20", "主力弹跳+72,队友属性大幅提升", "打折", "100 85"), "gold", 17, 11017, 85, None),
            (("超增强款", "占星", "全属性+4", "主力全属性+6,队友属性中幅提升", "8072"), "purple", 2, 11002, 72, None),
            (("超增强款", "占星", "该属性+24", "投射+40,投射训练等级+3,队友属性大幅提升", "100"), "gold", 52, 11052, 100, None),
            (("超增强款", "占星", "推荐属性+17", "主力两项推荐属性+36,队友属性大幅提升", "10090"), "gold", 1127, 112700, 90, None),
            (("超增强款", "占星", "立即再回40精力", "立即回40精力,之后连续4天每天回10精力", "6048"), "blue", 22, 11022, 48, None),
            (("超增强款", "占星", "精力上限+40", "立即回90精力,之后连续4天每天回30精力", "100"), "gold", 24, 11024, 100, None),
            (("超增强款", "占星", "无需耗尽精力,精力+30", "消耗所有精力,主力运控+48", "60"), "blue", 112, 11112, 60, {"no_drain_ps": True, "extra_ps_heal": 30}),
            (("超增强款", "占星", "对应属性+40", "消耗所有精力,防守训练等级+2", "60"), "blue", 1121, 112100, 60, {"drain_all_ps": True, "gain": 40}),
            (("超增强款", "占星", "立即生效,全属性再加19", "5天后全队全属性+20", "100"), "gold", 98, 11098, 100, {"immediate": True}),
            (("超增强款", "占星", "训练仍可获得该属性", "一项推荐属性+32", "意识+250,此后主力无法从训练获得该属性", "100"), "gold", 104, 11104, 100, {"no_lock_train": True}),
            (("超增强款", "占星", "对应属性+73", "防守+100,一周内无法从训练获得该属性", "100"), "gold", 10144, 1014400, 100, None),
            (("超增强款", "占星", "额外得100零用钱", "立即触发1次笔记继承", "打折", "120105"), "rainbow", 82, 11082, 105, None),
            (("超增强款", "占星", "训练时额外得3点主属性", "接下来4天训练必定成功", "100"), "gold", 205, 11205, 100, None),
            (("超增强款", "占星", "全部器材熟练度+20", "训练器材暴击加成+20%,队友属性大幅提升", "100"), "gold", 30, 11030, 100, None),
            (("超增强款", "占星", "立即获得150零用钱", "每周六开始前,获得110零用钱", "100"), "gold", 60, 11060, 100, None),
            (("超增强款", "占星", "获得金色位置,一项推荐属性+40", "随机得1个新位置,队友属性大幅提升", "120"), "rainbow", 76, 11076, 120, None),
        )
        for lines, tc, exp_base, exp_cid, exp_price, ov_checks in astro_matrix:
            with self.subTest(cfg=exp_cid):
                res = gvp.match_gacha_card_from_text(list(lines), tier_color=tc)
                self.assertTrue(res["matched"], msg=f"failed astro match: {lines} -> {res}")
                self.assertEqual((res["base_cfg_id"], res["cfg_id"], res["upgrade_tier"], res["price"]), (exp_base, exp_cid, 2, exp_price))
                if ov_checks:
                    vo = res.get("visual_override", {})
                    for k, v in ov_checks.items():
                        self.assertEqual(vo.get(k), v, msg=f"visual_override[{k}] mismatch for {exp_cid}")

        # 3) 色阶复核保护：占星彩虹标题条落在金卡顶部时，必须还原为 'gold' 而不误判 'rainbow'
        fake_gold_astro = Image.new("RGB", (300, 450), (245, 245, 245))
        fake_gold_astro.paste((245, 195, 55), (20, 45, 280, 130))
        for x0, x1, col in ((40, 110, (250, 225, 70)), (110, 185, (80, 210, 245)), (185, 260, (225, 95, 220))):
            fake_gold_astro.paste(col, (x0, 131, x1, 180))
        self.assertEqual(gvp._classify_card_tier_color(fake_gold_astro), "gold")

    def test_waka_super_enhanced_89_valuation_regression(self) -> None:
        """全 89 种和歌占星超增强扭蛋估值回归（与原版 tier=0 及常规增强 tier=1 严格分轨）。"""
        st = sm.make_initial_state()
        st.update({
            "main_char_id": 1007, "round": 10, "exp_round": 13, "round_type": 2, "weekend_day": 1,
            "ps": 85, "ps_max": 130, "gold": 200,
            "props": {101: 420, 102: 430, 103: 350, 104: 340, 105: 360, 106: 390},
            "prop_max": {101: 1600, 102: 1600, 103: 1500, 104: 1500, 105: 1500, 106: 1600},
            "supactor_trammel": {11004: 60, 31003: 55, 34003: 70, 36001: 45},
            "supactor_card_to_cfg": {11004: 11004, 31003: 31003, 34003: 34003, 36001: 36001},
            "teammate_char_ids": [1021, 1029, 1032, 1036],
        })
        strat = ev.load_strategy("gacha_flow")
        tr_strat = ev.load_strategy("training_flow")

        # 1) 超增强 #10151（超前消费）：免减益 + 400 金；心愿期豁免打工扣分
        ev_151_p, _, _ = ev.calc_gashapon_dynamic_ev(10151, 100, 0, st, strategy=strat)
        ev_151_s, tag_151_s, _ = ev.calc_gashapon_dynamic_ev(1015100, 90, 0, st, strategy=strat)
        self.assertGreater(ev_151_s, ev_151_p)
        self.assertIn("免减益", tag_151_s)
        st_wish = dict(st, active_gold_task={"target": 650, "status": 1, "deadline_round": 31}, gold=100)
        self.assertGreater(
            ev.calc_gashapon_dynamic_ev(1015100, 90, 0, st_wish, strategy=tr_strat)[0],
            ev.calc_gashapon_dynamic_ev(10151, 100, 0, st_wish, strategy=tr_strat)[0] + 35.0,
        )
        self.assertEqual(ev.calc_gasha_instant_gold(1015100, st_wish, tr_strat), 400)

        # 2) 即时金币 / 额外精力上限 / 哨子熟练度 / 精力恢复与转换 表驱动断言
        for cid, exp_gold in ((1082, 30), (11082, 100), (11058, 80), (11059, 120), (11060, 150), (11096, 100)):
            with self.subTest(instant_gold=cid):
                self.assertEqual(ev.calc_gasha_instant_gold(cid, st, tr_strat), exp_gold)
        for base_id, tier, exp_cap in ((107, 2, 30), (24, 2, 40), (24, 1, 20), (22, 2, 0), (23, 2, 0)):
            with self.subTest(ps_cap=(base_id, tier)):
                self.assertEqual(ev._resolve_gasha_extra_ps_cap(base_id, tier), exp_cap)
        for cid, exp_whistle in ((11029, 10), (11030, 20), (11027, 40)):
            with self.subTest(whistle=cid):
                self.assertEqual(ev._estimate_gasha_whistle_gain(cid, st), exp_whistle)
        for cid, price, exp_ps in ((11022, 60, 80), (11023, 80, 90), (11112, 60, 30), (1121, 60, -85), (112100, 60, -85)):
            with self.subTest(ps_delta=cid):
                self.assertEqual(ev.calc_gashapon_dynamic_ev(cid, price, 0, st, strategy=tr_strat)[2], exp_ps)

        # 3) 超增强相对原版 EV 跃迁表（#104 免锁训、#112100 转换、#76 金位）
        for cid_p, price_p, cid_s, price_s, min_delta, req_tag in (
            (104, 100, 11104, 100, 50.0, "免锁训"),
            (1121, 60, 112100, 60, 25.0, None),
            (76, 120, 11076, 120, 35.0, "金位"),
        ):
            with self.subTest(ev_jump=(cid_p, cid_s)):
                ev_p = ev.calc_gashapon_dynamic_ev(cid_p, price_p, 0, st, strategy=tr_strat)[0]
                ev_s, tag_s, _ = ev.calc_gashapon_dynamic_ev(cid_s, price_s, 0, st, strategy=tr_strat)
                self.assertGreater(ev_s, ev_p + min_delta)
                if req_tag:
                    self.assertIn(req_tag, tag_s)

        # 4) 延迟满足+ #98 超增强：R48 毕业前最后周末依然立即生效（全维 +39 共 +234），绝不归零！
        st_r48 = dict(st, exp_round=48, round=35, weekend_day=1, gashapon_list=[
            {"idx": 1, "cfg_id": 98, "price": 100, "bought": 0, "mates": 0},
            {"idx": 2, "cfg_id": 11098, "price": 100, "bought": 0, "mates": 0},
            {"idx": 3, "cfg_id": 4, "price": 60, "bought": 0, "mates": 0},
        ])
        by_cid_r48 = {g["cfg_id"]: g for g in ev.evaluate_weekend_and_shop(st_r48, strategy=tr_strat)["scored_gashapon"]}
        self.assertLess(by_cid_r48[98]["ev"], 15.0)
        self.assertGreater(by_cid_r48[11098]["ev"], 150.0)

    def test_blizzard_unknown_single_slot_ocr_partial_resolve_and_cache_guard(self) -> None:
        """雪原未知 30xxx 单槽增量 OCR：保留日志原价/原mates/原cfg_id、允许部分槽先回填、写入内存缓存并防过期覆盖。"""
        # 构造白底 3 卡合成画面 (1280x720)，使 3 槽白底门禁全部通过
        frame = Image.new("RGB", (1280, 720), (30, 36, 48))
        boxes = gvp._compute_three_card_boxes(1280, 720)
        for bx in boxes:
            for y in range(bx[1], bx[3]):
                for x in range(bx[0], bx[2]):
                    frame.putpixel((x, y), (248, 248, 250))

        # 槽 1 (30055 未知 80金 2队友) + 槽 2 (30011 已实锤 40金) + 槽 3 (30060 未知 100金 1队友)
        st = sm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["exp_round"] = 27
        st["round"] = 18
        st["round_type"] = 2
        st["weekend_day"] = 1
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30055, "price": 80, "bought": 0, "mates": 2},
            {"idx": 2, "cfg_id": 30011, "price": 40, "bought": 0, "mates": 0},
            {"idx": 3, "cfg_id": 30060, "price": 100, "bought": 0, "mates": 1},
        ]

        # 老剧本 ch5 严守 0 触发
        st_ch5 = dict(st, chapter_cfg_id=5)
        self.assertEqual(gvp.get_blizzard_unknown_gacha_slots(st_ch5), [])

        # 雪原仅挑出未知槽 {1, 3}，已知实锤 30011 自动跳过
        unk_slots = gvp.get_blizzard_unknown_gacha_slots(st)
        self.assertEqual([u["idx"] for u in unk_slots], [1, 3])
        pool_sig = gvp.build_blizzard_gacha_pool_sig(st)

        # Fake OCR：第 1 次仅槽 1 清晰（且故意不含底部价格，验证不依赖底部价格 OCR），槽 3 返回空模拟瞬态遮挡
        ocr_call_count = [0]

        class _PartialFakeOcr:
            def __init__(self, fail_slot3: bool = True) -> None:
                self.fail_slot3 = fail_slot3
                self.calls = 0

            def recognize_text(self, _crop, single_line: bool = False):
                self.calls += 1
                ocr_call_count[0] += 1
                if self.calls == 1:
                    # 故意不给价格行！仍应命中 #1126 推荐属性+
                    return {"ok": True, "lines": ["推荐属性+", "主力两项推荐属性各+24 +12"]}
                if self.fail_slot3:
                    return {"ok": False, "lines": [], "error": "transient_fx"}
                return {"ok": True, "lines": ["防守专注", "消耗所有精力，防守属性+48"]}

        eng_partial = _PartialFakeOcr(fail_slot3=True)
        res_p = gvp.parse_blizzard_unknown_gacha_frame(
            frame,
            base_pool=st["gashapon_list"],
            target_slots={1, 3},
            ocr_engine=eng_partial,
        )
        # 严格只跑了目标槽 1 和 3（绝不跑已知槽 2），且槽 1 先成功不连坐！
        self.assertEqual(eng_partial.calls, 2)
        self.assertTrue(res_p["ok"])
        self.assertFalse(res_p["all_resolved"])
        self.assertEqual(res_p["reason"], "partial_resolved")
        self.assertIn(1, res_p["resolved_by_idx"])
        self.assertNotIn(3, res_p["resolved_by_idx"])
        self.assertEqual(res_p["resolved_by_idx"][1]["base_cfg_id"], 1126)
        self.assertEqual(res_p["resolved_by_idx"][1]["price"], 80)
        self.assertEqual(res_p["resolved_by_idx"][1]["mates"], 2)

        # 过期签名 / 连抽过期池严禁写入
        bad_sig = (6, 99, 99, 0, 0, ())
        self.assertFalse(
            gvp.apply_visual_blizzard_unknown_gacha_to_state(st, res_p["resolved_by_idx"], expected_pool_sig=bad_sig)
        )
        st["gasha_pool_stale"] = True
        self.assertFalse(
            gvp.apply_visual_blizzard_unknown_gacha_to_state(st, res_p["resolved_by_idx"], expected_pool_sig=pool_sig)
        )
        st["gasha_pool_stale"] = False

        # 正常签名写入：保留原日志 cfg_id/price/mates，仅挂接 visual_override 并写入内存缓存与脱敏诊断
        self.assertTrue(
            gvp.apply_visual_blizzard_unknown_gacha_to_state(st, res_p["resolved_by_idx"], expected_pool_sig=pool_sig)
        )
        slot1 = st["gashapon_list"][0]
        self.assertEqual(slot1["cfg_id"], 30055)
        self.assertEqual(slot1["price"], 80)
        self.assertEqual(slot1["mates"], 2)
        self.assertEqual(slot1["visual_override"]["resolved_base_id"], 1126)
        self.assertEqual(st["blizzard_gasha_learned_map"][30055]["base_cfg_id"], 1126)
        self.assertEqual(st["_gasha_blizzard_learned_diag"][30055]["base_cfg_id"], 1126)

        # 剩余未知槽自动收敛为仅 {3}（已学 30055 下次 0ms 瞬出）
        self.assertEqual([u["idx"] for u in gvp.get_blizzard_unknown_gacha_slots(st)], [3])

        # 控制器端到端异步测试：仅补扫槽 3 命中 #110，命中后回调主线程并写缓存
        done_ev = threading.Event()
        got_resolved: list[dict] = []

        class _Slot3Ocr:
            def recognize_text(self, _crop, single_line: bool = False):
                return {"ok": True, "lines": ["防守专注", "消耗所有精力，防守属性+48"]}

        ctrl = gvp.GachaChainAutoCaptureController(
            capture_fn=lambda: frame,
            ocr_engine=_Slot3Ocr(),
            blizzard_initial_delay_sec=0.0,
            retry_delay_sec=0.01,
            max_attempts=2,
            is_blizzard_pool_still_pending=lambda sig: sig == pool_sig and bool(gvp.get_blizzard_unknown_gacha_slots(st)),
            get_blizzard_parse_context=lambda _sig: (
                [dict(x) for x in st["gashapon_list"]],
                {int(u["idx"]) for u in gvp.get_blizzard_unknown_gacha_slots(st)},
            ),
            on_blizzard_unknown_resolved=lambda sig, rb, _meta: (
                gvp.apply_visual_blizzard_unknown_gacha_to_state(st, rb, expected_pool_sig=sig),
                got_resolved.append(dict(rb)),
                done_ev.set(),
            ),
        )
        try:
            self.assertTrue(ctrl.trigger_for_blizzard_unknown(pool_sig))
            # 同池重复触发自动去重
            self.assertFalse(ctrl.trigger_for_blizzard_unknown(pool_sig))
            self.assertTrue(done_ev.wait(timeout=2.0))
        finally:
            ctrl.close()

        self.assertEqual(len(got_resolved), 1)
        self.assertEqual(st["blizzard_gasha_learned_map"][30060]["base_cfg_id"], 110)
        self.assertEqual(gvp.get_blizzard_unknown_gacha_slots(st), [])

    def test_blizzard_30057_and_30059_ocr_card_matching(self) -> None:
        """2026-12-25 实机回归：雪原 #30059「精力补充(恢复所有精力)」命中 #107；#30057「防守暴涨(获得200防守)」命中 30057(+200) 而非旧版 105(+250)。"""
        r_30059 = gvp.match_gacha_card_from_text(
            ["精力补充", "提高精力上限10点，并恢复所有精力，队友属性大幅提升", "100"],
            tier_color="gold",
        )
        self.assertTrue(r_30059["matched"])
        self.assertEqual(r_30059["cfg_id"], 107)

        r_30057 = gvp.match_gacha_card_from_text(
            ["防守暴涨", "获得200 +30防守，主力不再能从训练中获得防守。队友属性大幅提升", "100"],
            tier_color="gold",
        )
        self.assertTrue(r_30057["matched"])
        self.assertEqual(r_30057["cfg_id"], 30057)

        r_105_legacy = gvp.match_gacha_card_from_text(
            ["防守暴涨", "获得250防守，主力不再能从训练中获得防守。队友属性大幅提升", "100"],
            tier_color="gold",
        )
        self.assertTrue(r_105_legacy["matched"])
        self.assertEqual(r_105_legacy["cfg_id"], 105)

        # 普通蓝卡「训练增强」含「训练可以额外获得1点主属性」，严禁误判为增强款 1031
        r_31 = gvp.match_gacha_card_from_text(
            ["训练增强", "训练可以额外获得1点主属性，队友属性小幅提升", "60"],
            tier_color="blue",
        )
        self.assertTrue(r_31["matched"])
        self.assertEqual(r_31["cfg_id"], 31)
        self.assertEqual(r_31["upgrade_tier"], 0)

        # 若某未收录 30xxx 被 OCR 识出为 #82 笔记继承彩蛋，同步置 note_egg_seen = True
        st_note = sm.make_initial_state()
        st_note["chapter_cfg_id"] = 6
        st_note["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30099, "price": 120, "bought": 0, "mates": 0},
        ]
        self.assertFalse(st_note["note_egg_seen"])
        self.assertTrue(
            gvp.apply_visual_blizzard_unknown_gacha_to_state(
                st_note,
                {1: {"idx": 1, "orig_cfg_id": 30099, "base_cfg_id": 82, "visual_override": {"resolved_base_id": 82}}},
                expected_pool_sig=gvp.build_blizzard_gacha_pool_sig(st_note),
            )
        )
        self.assertTrue(st_note["note_egg_seen"])

    def test_tier1_enh_extra_extraction_and_200_ocr_typo_resilience(self) -> None:
        """2026-12-27 实机连抽回归：提取常规增强 [增强] 属性增量防 1.25 粗乘，并容错 WinRT OCR 错读「获得200」防退回 250。"""
        # 1) 意识猛增 [增强] 额外获得30意识 -> enh_extra_gain=30
        r_surge = gvp.match_gacha_card_from_text(
            ["增强款", "意识猛增", "增强", "额外获得30意识", "获得100+19", "意识，接下来的一周，不再能从训练中获得意识。", "打折", "10085"],
            tier_color="gold",
        )
        self.assertTrue(r_surge["matched"])
        self.assertEqual(r_surge["base_cfg_id"], 10143)
        self.assertEqual(r_surge["upgrade_tier"], 1)
        self.assertEqual((r_surge.get("visual_override") or {}).get("enh_extra_gain"), 30)

        # 2) 防守增加 [增强] 额外获得防守+6 -> enh_extra_gain=6
        r_def = gvp.match_gacha_card_from_text(
            ["增强款", "防守增加", "增强", "额外获得防守+6", "主力防守+30 +12，队友属性小幅提升", "打折", "6045"],
            tier_color="blue",
        )
        self.assertTrue(r_def["matched"])
        self.assertEqual(r_def["base_cfg_id"], 6)
        self.assertEqual(r_def["cfg_id"], 1006)
        self.assertEqual((r_def.get("visual_override") or {}).get("enh_extra_gain"), 6)

        # 3) 紫升级包 [增强] 额外获得运控+10 -> enh_extra_gain=10；延迟满足+ 全属性+5 -> enh_extra_per_dim=5
        r_up = gvp.match_gacha_card_from_text(
            ["增强款", "运控升级包+", "增强", "额外获得运控+10", "运控属性+30，运控训练的训练等级+2", "80"],
            tier_color="purple",
        )
        self.assertEqual((r_up.get("visual_override") or {}).get("enh_extra_gain"), 10)
        r_delay = gvp.match_gacha_card_from_text(
            ["增强款", "延迟满足+", "[增强] 额外获得全属性+5", "5天后，全队成员获得全属性+20", "100"],
            tier_color="gold",
        )
        self.assertEqual((r_delay.get("visual_override") or {}).get("enh_extra_per_dim"), 5)

        # 4) 负向守卫：非属性增强（零用钱 / 精力上限）绝不误写 enh_extra_gain
        r_gold = gvp.match_gacha_card_from_text(
            ["增强款", "超前消费", "[增强] 额外获得100零用钱", "立刻获得300零用钱，接下来打工收益-60", "100"],
            tier_color="gold",
        )
        self.assertNotIn("enh_extra_gain", r_gold.get("visual_override") or {})
        r_ps = gvp.match_gacha_card_from_text(
            ["增强款", "精力恢复++", "增强", "额外获取20精力上限", "立刻恢复90精力，之后每天恢复30点，持续4天", "100"],
            tier_color="gold",
        )
        self.assertNotIn("enh_extra_gain", r_ps.get("visual_override") or {})

        # 5) WinRT OCR 错读「获得」为「茯得」时，防守暴涨仍稳落 30057(+200)，意识暴涨带 exact_base_gain=200
        r_def_typo = gvp.match_gacha_card_from_text(
            ["防守暴涨", "茯得200防守，主力不再能从训练中获得防守。队友属性大幅提升", "10090"],
            tier_color="gold",
        )
        self.assertEqual(r_def_typo["cfg_id"], 30057)
        self.assertEqual(r_def_typo["price"], 90)
        r_aware_200 = gvp.match_gacha_card_from_text(
            ["意识暴涨", "茯得200意识，主力不再能从训练中获得意识。队友属性大幅提升", "10090"],
            tier_color="gold",
        )
        self.assertEqual(r_aware_200["base_cfg_id"], 104)
        self.assertEqual((r_aware_200.get("visual_override") or {}).get("exact_base_gain"), 200)

    def test_v11_recommended_two_stats_approx_split_and_polluted_title_guard(self) -> None:
        import crowd_dict as cd
        import edu_state_machine as esm

        # 1) 经典双推（推荐属性++）保持精确 recommended_two_stats 且 conf >= 0.85
        r_classic = gvp.match_gacha_card_from_text(
            ["推荐属性++", "两项推荐属性各+36", "100"],
            tier_color="gold",
        )
        self.assertEqual(r_classic["base_cfg_id"], 1127)
        self.assertEqual(r_classic["reason"], "recommended_two_stats")
        self.assertGreaterEqual(r_classic["confidence"], cd.MIN_GASHA_OCR_CONFIDENCE)

        # 1b) 冰湖冬钓++ 实机原文「随机获得1项推荐属性 +36 ~ 128 (+43)」必须精准解析为单推区间蛋 30303，绝不误映双推 1127
        r_ice_gold = gvp.match_gacha_card_from_text(
            ["冰湖冬钓++", "随机获得1项推荐属性 +36 ~ 128 (+43)，队友属性大幅提升", "50"],
            tier_color="gold",
        )
        self.assertTrue(r_ice_gold["matched"])
        self.assertEqual(r_ice_gold["base_cfg_id"], 30303)
        self.assertEqual(r_ice_gold["reason"], "blizzard_ice_fishing_30303")
        ovr_ice = r_ice_gold.get("visual_override") or {}
        self.assertTrue(ovr_ice.get("rec_one_stat"))
        self.assertEqual(ovr_ice.get("gain_min"), 36)
        self.assertEqual(ovr_ice.get("gain_max"), 128)
        self.assertEqual(ovr_ice.get("gain"), 82)

        # 1c) 紫/蓝冰湖冬钓未静态建档：本地按实读区间精准估算，但 reason 必须为 *_approx（conf=0.65 禁报 gold）
        r_ice_purp = gvp.match_gacha_card_from_text(
            ["冰湖冬钓+", "随机获得1项推荐属性 +24 ~ 88 (+29)，队友属性中幅提升", "80"],
            tier_color="purple",
        )
        self.assertTrue(r_ice_purp["matched"])
        self.assertEqual(r_ice_purp["reason"], "blizzard_rec1_range_approx")
        self.assertLess(r_ice_purp["confidence"], cd.MIN_GASHA_OCR_CONFIDENCE)
        self.assertEqual((r_ice_purp.get("visual_override") or {}).get("gain_min"), 24)
        self.assertEqual((r_ice_purp.get("visual_override") or {}).get("gain_max"), 88)

        # 1d) 非老蛋标准标题（风雪强训 / 苦寒训练 / 未知单维卡）命中老规则 15/10/16 时强制降级 *_approx 禁报 gold
        r_wind = gvp.match_gacha_card_from_text(
            ["风雪强训", "全属性+10，队友属性大幅提升", "100"],
            tier_color="gold",
        )
        self.assertEqual(r_wind["reason"], "all_stat_1_2_3_approx")
        self.assertLess(r_wind["confidence"], cd.MIN_GASHA_OCR_CONFIDENCE)

        r_bitter = gvp.match_gacha_card_from_text(
            ["苦寒训练", "每次训练主属性+3", "80"],
            tier_color="purple",
        )
        self.assertEqual(r_bitter["reason"], "train_enhance_perm_approx")
        self.assertLess(r_bitter["confidence"], cd.MIN_GASHA_OCR_CONFIDENCE)

        r_unk_stat = gvp.match_gacha_card_from_text(
            ["寒冰淬炼", "体能属性+48，队友属性中幅提升", "80"],
            tier_color="purple",
        )
        self.assertEqual(r_unk_stat["reason"], "stat_direct_purple_48_approx")
        self.assertLess(r_unk_stat["confidence"], cd.MIN_GASHA_OCR_CONFIDENCE)

        # 2) 《极寒苦行》《极光献祭》落入 recommended_two_stats_approx（本地保留近似估值，但 conf=0.65 禁报 gold）
        r_kuxing = gvp.match_gacha_card_from_text(
            ["极寒苦行+", "两项推荐属性各+45，期间触发负面寒霜状态", "100"],
            tier_color="gold",
        )
        self.assertTrue(r_kuxing["matched"])
        self.assertEqual(r_kuxing["reason"], "recommended_two_stats_approx")
        self.assertLess(r_kuxing["confidence"], cd.MIN_GASHA_OCR_CONFIDENCE)

        # 2b) 标题漏读/未知但带代价关键词的双推卡同样落入 recommended_two_stats_approx（绝不以 gold 错映 1125）
        r_sac = gvp.match_gacha_card_from_text(
            ["寒霜献礼", "消耗40精力，两项推荐属性各+35", "80"],
            tier_color="purple",
        )
        self.assertTrue(r_sac["matched"])
        self.assertEqual(r_sac["reason"], "recommended_two_stats_approx")
        self.assertLess(r_sac["confidence"], cd.MIN_GASHA_OCR_CONFIDENCE)

        # 3) apply_visual_blizzard_unknown_gacha_to_state 对脏标题（# 30319）与近似模板均严拒写入 gasha_ocr
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30304, "price": 100, "mates": 1},
            {"idx": 2, "cfg_id": 30319, "price": 80, "mates": 1},
            {"idx": 3, "cfg_id": 30055, "price": 80, "mates": 1},
        ]
        resolved = {
            1: {"base_cfg_id": 1127, "cfg_id": 1127, "upgrade_tier": 0, "title": "极寒苦行", "reason": "recommended_two_stats_approx", "confidence": 0.65, "tier_color": "gold", "foreground_verified": True},
            2: {"base_cfg_id": 95, "cfg_id": 95, "upgrade_tier": 0, "title": "# 30319", "reason": "minigame_boost_95_96", "confidence": 0.94, "tier_color": "purple", "foreground_verified": True},
            3: {"base_cfg_id": 95, "cfg_id": 95, "upgrade_tier": 1, "title": "小游戏强化", "reason": "minigame_boost_95_96", "confidence": 0.94, "tier_color": "purple", "foreground_verified": True},
        }
        gvp.apply_visual_blizzard_unknown_gacha_to_state(st, resolved)
        evs = [e for e in (st.get("_crowd_events") or []) if e.get("type") == "gasha_ocr"]
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["cfg_id"], 30055)

        # 3b) 非前台抓帧（foreground_verified=False 或缺失）允许本地 HUD 生效，但严禁发射 gasha_ocr 上报
        st_nofg = esm.make_initial_state()
        st_nofg["chapter_cfg_id"] = 6
        st_nofg["gashapon_list"] = [{"idx": 1, "cfg_id": 30055, "price": 80, "mates": 1}]
        self.assertTrue(
            gvp.apply_visual_blizzard_unknown_gacha_to_state(
                st_nofg,
                {1: {"base_cfg_id": 95, "cfg_id": 95, "upgrade_tier": 1, "title": "小游戏强化", "reason": "minigame_boost_95_96", "confidence": 0.94, "tier_color": "purple", "foreground_verified": False}},
            )
        )
        self.assertEqual([e for e in (st_nofg.get("_crowd_events") or []) if e.get("type") == "gasha_ocr"], [])

        # 4) 基础款「小游戏强化」正文含「小游戏额外获得20点体能」，不得被误判 upgrade_tier=1
        r_mg95 = gvp.match_gacha_card_from_text(
            ["小游戏强化", "本局所有小游戏额外获得20点体能。队友属性大幅提升", "80"],
            tier_color="purple",
        )
        self.assertEqual(r_mg95["base_cfg_id"], 95)
        self.assertEqual(r_mg95["upgrade_tier"], 0)

    def test_issue72_controller_stale_probe_recovers_and_logs_white_ratio(self) -> None:
        """Issue #72 回归：动画遮挡超过快速重试窗(max_attempts)时，进入低频轻量白底复探直至画面稳住解锁，且诊断写入 white_ratio。"""
        black = Image.new("RGB", (1280, 720), (10, 10, 10))
        white_cards = Image.new("RGB", (1280, 720), (245, 245, 245))
        calls = {"cap": 0}
        diags: list[dict] = []
        done_evt = threading.Event()
        resolved_holder: dict = {}

        class _Slot3Ocr:
            def recognize_text(self, _crop, single_line=False):
                return {"ok": True, "lines": ["弹跳专注", "消耗所有精力，训练主力获得弹跳+48", "60"]}

        st = sm.make_initial_state()
        st["gasha_is_continue"] = True
        st["gasha_pool_stale"] = True
        st["gasha_chain_event_seq"] = 15
        st["gasha_dirty_slots"] = {3}
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30140, "price": 60, "mates": 1},
            {"idx": 2, "cfg_id": 30311, "price": 80, "mates": 1},
            {"idx": 3, "cfg_id": 30056, "price": 100, "mates": 0},
        ]

        def _cap():
            calls["cap"] += 1
            # 前 4 帧全黑（超过 max_attempts=2 快速窗），第 5 帧在 stale_probe 阶段恢复白底卡片
            return black if calls["cap"] <= 4 else white_cards

        ctrl = gvp.GachaChainAutoCaptureController(
            on_resolved=lambda seq, gl, _m: (resolved_holder.update(seq=seq, glist=gl), done_evt.set()),
            on_diag=lambda d: diags.append(d),
            is_event_still_pending=lambda s: st["gasha_pool_stale"] and st["gasha_chain_event_seq"] == s,
            get_parse_context=lambda _s: (list(st["gashapon_list"]), set(st["gasha_dirty_slots"])),
            capture_fn=_cap,
            ocr_engine=_Slot3Ocr(),
            initial_delay_sec=0.0,
            retry_delay_sec=0.01,
            max_attempts=2,
            stale_probe_attempts=4,
            stale_probe_interval_sec=0.01,
        )
        try:
            self.assertTrue(ctrl.trigger_for_event(15))
            self.assertTrue(done_evt.wait(timeout=2.0))
            self.assertEqual(calls["cap"], 5)
            self.assertEqual([g["cfg_id"] for g in resolved_holder["glist"]], [30140, 30311, 109])
            # 首帧 not_gacha_card_scene 诊断必须记录白底率 wr= 而非空冒号
            self.assertEqual(diags[0]["reason"], "not_gacha_card_scene")
            self.assertTrue(all("wr=" in cr for cr in diags[0]["card_reasons"]))
            self.assertIn("ts", diags[0])
        finally:
            ctrl.close()

    def test_issue72_incremental_unknown_slot_fallback_and_30311_catalog(self) -> None:
        """Issue #72 回归：1) 雪原紫卡 30311「高端购物」全链路识别与估值；2) 增量模式单槽未收录新卡在末尾降级不连坐已知 2 卡。"""
        import coach_catalogs as cc
        import ev_engine as ev

        # 1) 30311 目录、+12/+24 升阶反解与 OCR 匹配
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30311), (30311, 0))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30323), (30311, 1))
        self.assertEqual(cc.resolve_blizzard_gashapon_base_and_tier(30335), (30311, 2))
        r_30311 = gvp.match_gacha_card_from_text(
            ["高端购物", "步行街金色和彩色扭蛋出现概率+5%，扭蛋价格+15。队友属性中幅提升", "80"],
            tier_color="purple",
        )
        self.assertTrue(r_30311["matched"])
        self.assertEqual(r_30311["cfg_id"], 30311)
        self.assertEqual(r_30311["price"], 80)

        # 2) 增量模式单槽未收录新卡：allow_partial_unknown_fallback=True 时保留已知槽 1/2，槽 3 标 visual_unknown
        white_cards = Image.new("RGB", (1280, 720), (245, 245, 245))

        class _UnknownNewCardOcr:
            def recognize_text(self, _crop, single_line=False):
                return {"ok": True, "lines": ["神秘雪原新蛋", "神秘未知效果说明文字", "80"]}

        base_pool = [
            {"idx": 1, "cfg_id": 30140, "price": 60, "mates": 1},
            {"idx": 2, "cfg_id": 30311, "price": 80, "mates": 1},
            {"idx": 3, "cfg_id": 30056, "price": 100, "mates": 0},
        ]
        # 严格模式仍返回 False（确保快速窗内先重试防半帧误判）
        res_strict = gvp.parse_gacha_chain_frame(
            white_cards,
            ocr_engine=_UnknownNewCardOcr(),
            base_pool=base_pool,
            target_slots={3},
            allow_partial_unknown_fallback=False,
        )
        self.assertFalse(res_strict["ok"])
        # 降级兜底模式解锁另外 2 张已知卡，槽 3 标记 visual_unknown 不抢头标
        res_fb = gvp.parse_gacha_chain_frame(
            white_cards,
            ocr_engine=_UnknownNewCardOcr(),
            base_pool=base_pool,
            target_slots={3},
            allow_partial_unknown_fallback=True,
        )
        self.assertTrue(res_fb["ok"])
        self.assertEqual(res_fb["reason"], "partial_unknown_fallback")
        self.assertEqual([g["cfg_id"] for g in res_fb["gashapon_list"][:2]], [30140, 30311])
        unk_slot = res_fb["gashapon_list"][2]
        self.assertTrue((unk_slot.get("visual_override") or {}).get("visual_unknown"))
        st_b = sm.make_initial_state()
        st_b["chapter_cfg_id"] = 6
        _, eff_vo, is_unk = ev.resolve_blizzard_gasha_effective_entry(
            unk_slot["cfg_id"], st_b, unk_slot["visual_override"]
        )
        self.assertTrue(is_unk)
        self.assertIn("未收录", str((eff_vo or {}).get("short") or ""))

    def test_blizzard_ppa_bubble_strip_and_cold_temper_30308_gasha_card_gates(self) -> None:
        """刀 2：雪原紫泡容错剥离（含漏认 + / 误认 十）、拆 30308 凑 30307 旧逻辑与 gasha_card 四重防误截硬闸。"""
        # 1) 雪原 PPA 紫泡各种 OCR 形态剥离，同时不误伤 4回合 / +10%
        cases = (
            ("体能、意识各+60\n[+48]，本局精力上限-15", "体能、意识各+60，本局精力上限-15"),
            ("体能、意识各+60 [48]，本局精力上限-15", "体能、意识各+60，本局精力上限-15"),
            ("体能、意识各+60 [十48]，本局精力上限-15", "体能、意识各+60，本局精力上限-15"),
            ("体能、意识各+105 (+63)，本局精力上限-20", "体能、意识各+105，本局精力上限-20"),
            ("体能、意识各+105 十63，本局精力上限-20", "体能、意识各+105，本局精力上限-20"),
            ("体能、意识各+105 63，本局精力上限-20", "体能、意识各+105，本局精力上限-20"),
            ("随机1项推荐属性+36~128 [十43]", "随机1项推荐属性+36~128"),
            ("两项推荐属性各+78，立刻扣除40精力且4回合训练精力消耗+10%", "两项推荐属性各+78，立刻扣除40精力且4回合训练精力消耗+10%"),
        )
        for raw_txt, exp_txt in cases:
            self.assertEqual(gvp.normalize_gacha_card_desc(raw_txt), exp_txt, raw_txt)

        # 2) 紫蛋 30307「以寒淬骨」仍精准命中；金蛋 30308「以寒淬骨+」严禁凑成 30307，输出剥离紫泡的 card_desc 与 per_stat_gain
        m_30307 = gvp.match_gacha_card_from_text(
            ["以寒淬骨", "体能、意识各+60 [十48]，本局精力上限-15", "80"],
            tier_color="purple",
            price_override=80,
        )
        self.assertTrue(m_30307["matched"])
        self.assertEqual(m_30307["base_cfg_id"], 30307)
        self.assertEqual(m_30307["card_desc"], "体能、意识各+60，本局精力上限-15")

        m_30308 = gvp.match_gacha_card_from_text(
            ["以寒淬骨+", "体能、意识各+105", "[+63]，本局精力上限-20", "100"],
            tier_color="gold",
            price_override=100,
        )
        self.assertFalse(m_30308["matched"])
        self.assertEqual(m_30308["base_cfg_id"], 0)
        self.assertEqual(m_30308["card_title"], "以寒淬骨+")
        self.assertEqual(m_30308["card_desc"], "体能、意识各+105，本局精力上限-20")
        self.assertEqual(m_30308["ocr_price"], 100)
        self.assertEqual(
            m_30308["inferred_spec"],
            {"stats": [104, 106], "per_stat_gain": 105, "ps_cap_delta": -20},
        )

        # 3) 四重防误截硬闸：前景焦点 + 价格一致 + 仅未知 ID + 文本清洗
        img = Image.new("RGB", (1280, 720), (242, 244, 248))

        class _GoldColdTemperOcr:
            def recognize_text(self, _crop, single_line: bool = False):
                return {
                    "ok": True,
                    "lines": ["以寒淬骨+", "体能、意识各+105 [十63]，本局精力上限-20", "100"],
                    "text": "",
                }

        st = sm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["exp_round"] = 20
        st["round"] = 20
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30001, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 30308, "price": 100, "mates": 0, "trans_id_list": [30308, 30320, 30332]},
            {"idx": 3, "cfg_id": 30004, "price": 60, "mates": 0},
        ]
        pool_sig = gvp.build_blizzard_gacha_pool_sig(st)

        # 3a) 前台未验证 -> emit 返回 0
        parsed_nofg = gvp.parse_blizzard_unknown_gacha_frame(
            img,
            base_pool=st["gashapon_list"],
            target_slots={2},
            ocr_engine=_GoldColdTemperOcr(),
            foreground_verified=False,
        )
        self.assertEqual(
            gvp.emit_visual_blizzard_gasha_card_observations(
                st, parsed_nofg["card_observations_by_idx"], expected_pool_sig=pool_sig
            ),
            0,
        )

        # 3b) 前台验证通过 + 价格对齐 + 未知雪原新蛋 30308 -> 干净发射 gasha_card 且无紫泡
        parsed_fg = gvp.parse_blizzard_unknown_gacha_frame(
            img,
            base_pool=st["gashapon_list"],
            target_slots={2},
            ocr_engine=_GoldColdTemperOcr(),
            foreground_verified=True,
        )
        self.assertIn(2, parsed_fg["card_observations_by_idx"])
        self.assertEqual(
            gvp.emit_visual_blizzard_gasha_card_observations(
                st, parsed_fg["card_observations_by_idx"], expected_pool_sig=pool_sig
            ),
            1,
        )
        evs = st.get("_crowd_events") or []
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["type"], "gasha_card")
        self.assertEqual(evs[0]["cfg_id"], 30308)
        self.assertEqual(evs[0]["card_desc"], "体能、意识各+105，本局精力上限-20")
        self.assertNotIn("base_cfg_id", evs[0])


class TestGachaVisualGuardsE22(unittest.TestCase):
    """E-2.2：多分辨率几何、价格冲突硬拦、连抽双前台校验、雪原 303xx 升阶与源头纵深防御纯合成回归。"""

    def test_compute_three_card_boxes_multires_matrix(self) -> None:
        cases = (
            (1920, 1080),
            (2560, 1440),
            (3840, 2160),
            (2560, 1080),
            (1280, 960),
            (1280, 800),
            (1440, 900),
        )
        for w, h in cases:
            with self.subTest(res=f"{w}x{h}"):
                boxes = gvp._compute_three_card_boxes(w, h)
                self.assertEqual(len(boxes), 3)
                for x1, y1, x2, y2 in boxes:
                    self.assertGreaterEqual(x1, 0)
                    self.assertGreaterEqual(y1, 0)
                    self.assertLessEqual(x2, w)
                    self.assertLessEqual(y2, h)
                    self.assertGreater(x2 - x1, 0)
                    self.assertGreater(y2 - y1, 0)
                # 左右不重叠且三卡宽高一致
                self.assertLess(boxes[0][2], boxes[1][0])
                self.assertLess(boxes[1][2], boxes[2][0])
                widths = [bx[2] - bx[0] for bx in boxes]
                heights = [bx[3] - bx[1] for bx in boxes]
                self.assertLessEqual(max(widths) - min(widths), 1)
                self.assertEqual(len(set(heights)), 1)
                # 窄屏（4:3 / 16:10）保持 16:9 居中比例且外侧卡留白不裁边
                if (w / float(h)) < (16.0 / 9.0) - 1e-4:
                    self.assertGreater(boxes[0][0], 0)
                    self.assertLess(boxes[2][2], w)
                    aspect = widths[1] / float(heights[1])
                    self.assertAlmostEqual(aspect, 0.410 / 0.560, delta=0.02)

    def test_price_mismatch_blocks_bind_and_gasha_ocr(self) -> None:
        img = Image.new("RGB", (1280, 720), (242, 244, 248))

        class _WrongPriceOcr:
            def recognize_text(self, _crop, single_line: bool = False):
                return {"ok": True, "lines": ["推荐属性+", "主力两项推荐属性各+24 +12", "100"]}

        st = sm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30055, "price": 80, "mates": 0},
            {"idx": 2, "cfg_id": 30001, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 30004, "price": 60, "mates": 0},
        ]
        res = gvp.parse_blizzard_unknown_gacha_frame(
            img,
            base_pool=st["gashapon_list"],
            target_slots={1},
            ocr_engine=_WrongPriceOcr(),
            foreground_verified=True,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["resolved_by_idx"], {})
        self.assertEqual(res["card_observations_by_idx"], {})
        self.assertEqual(res["cards"][0]["reason"], "price_mismatch")
        self.assertFalse(res["cards"][0]["price_aligned"])
        self.assertTrue(res["cards"][0]["price_mismatch"])

        # 直接喂入 price_aligned=False 给 apply 函数也必须严禁本地绑定与上报 gasha_ocr
        applied = gvp.apply_visual_blizzard_unknown_gacha_to_state(
            st,
            {
                1: {
                    "orig_cfg_id": 30055,
                    "base_cfg_id": 1126,
                    "price_aligned": False,
                    "title": "推荐属性+",
                    "reason": "recommended_two_stats",
                    "confidence": 0.96,
                    "foreground_verified": True,
                }
            },
        )
        self.assertFalse(applied)
        self.assertNotIn(30055, st.get("blizzard_gasha_learned_map") or {})
        self.assertFalse([e for e in (st.get("_crowd_events") or []) if e.get("type") == "gasha_ocr"])

    def test_chain_controller_double_foreground_guard(self) -> None:
        white_cards = Image.new("RGB", (1280, 720), (245, 245, 245))
        diags: list[dict] = []
        ocr_calls = {"n": 0}
        fg_seq = iter([True, False, False, False])
        done_ev = threading.Event()

        class _NoCallOcr:
            def recognize_text(self, _crop, single_line: bool = False):
                ocr_calls["n"] += 1
                return {"ok": True, "lines": ["弹跳专注", "消耗所有精力，训练主力获得弹跳+48", "60"]}

        def _on_diag(d: dict) -> None:
            diags.append(d)
            if len(diags) >= 2:
                done_ev.set()

        ctrl = gvp.GachaChainAutoCaptureController(
            on_diag=_on_diag,
            is_event_still_pending=lambda _s: True,
            get_parse_context=lambda _s: (
                [
                    {"idx": 1, "cfg_id": 30140, "price": 60, "mates": 0},
                    {"idx": 2, "cfg_id": 30311, "price": 80, "mates": 0},
                    {"idx": 3, "cfg_id": 30056, "price": 100, "mates": 0},
                ],
                {3},
            ),
            capture_fn=lambda: white_cards,
            is_foreground_fn=lambda: next(fg_seq, False),
            ocr_engine=_NoCallOcr(),
            initial_delay_sec=0.0,
            retry_delay_sec=0.01,
            max_attempts=2,
            stale_probe_attempts=0,
        )
        try:
            self.assertTrue(ctrl.trigger_for_event(77))
            self.assertTrue(done_ev.wait(timeout=2.0))
            self.assertEqual(ocr_calls["n"], 0)
            self.assertTrue(all(d.get("reason") == "not_foreground" for d in diags))
        finally:
            ctrl.close()

    def test_apply_blizzard_unknown_source_blocks_exclusive_and_polluted(self) -> None:
        st = sm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30320, "price": 100, "mates": 0},
            {"idx": 2, "cfg_id": 30055, "price": 80, "mates": 0},
            {"idx": 3, "cfg_id": 30056, "price": 80, "mates": 0},
        ]
        applied = gvp.apply_visual_blizzard_unknown_gacha_to_state(
            st,
            {
                1: {
                    "orig_cfg_id": 30320,
                    "base_cfg_id": 95,
                    "title": "小游戏强化",
                    "reason": "minigame_boost_95_96",
                    "confidence": 0.96,
                    "foreground_verified": True,
                },
                2: {
                    "orig_cfg_id": 30055,
                    "base_cfg_id": 95,
                    "title": "识卡中",
                    "reason": "minigame_boost_95_96",
                    "confidence": 0.96,
                    "foreground_verified": True,
                },
                3: {
                    "orig_cfg_id": 30056,
                    "base_cfg_id": 95,
                    "title": "#30319",
                    "reason": "minigame_boost_95_96",
                    "confidence": 0.96,
                    "foreground_verified": True,
                },
            },
        )
        self.assertFalse(applied)
        self.assertEqual(st.get("blizzard_gasha_learned_map") or {}, {})
        self.assertEqual([e for e in (st.get("_crowd_events") or []) if e.get("type") == "gasha_ocr"], [])

    def test_compose_upgraded_cfg_id_blizzard_303xx(self) -> None:
        self.assertEqual(gvp._compose_upgraded_cfg_id(30307, 0), 30307)
        self.assertEqual(gvp._compose_upgraded_cfg_id(30307, 1), 30319)
        self.assertEqual(gvp._compose_upgraded_cfg_id(30307, 2), 30331)
        self.assertEqual(gvp._compose_upgraded_cfg_id(30308, 0), 30308)
        self.assertEqual(gvp._compose_upgraded_cfg_id(30308, 1), 30320)
        self.assertEqual(gvp._compose_upgraded_cfg_id(30308, 2), 30332)
        self.assertEqual(gvp._compose_upgraded_cfg_id(30311, 1), 30323)
        self.assertEqual(gvp._compose_upgraded_cfg_id(30311, 2), 30335)
        self.assertEqual(gvp._compose_upgraded_cfg_id(1127, 1), 11270)
        self.assertEqual(gvp._compose_upgraded_cfg_id(1127, 2), 112700)


if __name__ == "__main__":
    unittest.main()
