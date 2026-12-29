#!/usr/bin/env python3
"""Issue #23 专项回归测试：野上泷平日额外出行 + 扭蛋流连抽实时扫描与权重解析。"""

import copy
import os
import sys
import unittest

TESTS_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TESTS_DIR)
SRC_DIR = os.path.join(ROOT, "src")
for _p in (TESTS_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import edu_state_machine as sm  # noqa: E402
import ev_engine as ev  # noqa: E402
import hud_badges  # noqa: E402
import live_coach as lc  # noqa: E402
from _ev_fixtures import make_dummy_train_cmds as _make_dummy_train_cmds  # noqa: E402
from hud_controller_base import HUDControllerBase  # noqa: E402


class _DummyHud(HUDControllerBase):
    """最小内存 HUD 桩，用于校验 compact_card 渲染文本。"""

    def __init__(self) -> None:
        self.hud_config = {"recommendations": {"train": True, "weekend": True, "shop": True, "secondary": True}}
        self._hud_config = self.hud_config
        self._last_state = None
        self._last_wk_adv = None
        self._last_turn_scored = None
        self._header = ""
        self._body = ""
        self._tip = ""
        self._mini = ""
        self._trough = ""
        self._strategy_name = "gacha_flow"
        self.active_strategy = "gacha_flow"
        self._format_turn_header_fn = None
        self._format_weekday_tips_fn = None
        self._check_synergy_fn = None
        self.get_whistle_step = None
        self.check_lineup_and_equip_synergy = None

    def _update_header(self, markup: str) -> None:
        self._header = markup

    def _on_header_avatar_char(self, char_id) -> None:
        pass

    def _finish_rendered_scene(
        self,
        body_markup: str,
        *,
        mini_summary: str = "",
        equip_icons=None,
        tip_markup: str = "",
        trough_summary: str = "",
        refresh_state=None,
    ) -> None:
        self._body = body_markup
        self._mini = mini_summary
        self._tip = tip_markup
        self._trough = trough_summary


class TestGachaChainAndRealWeights(unittest.TestCase):
    def setUp(self) -> None:
        self.gacha_strat = lc.load_strategy("gacha_flow")
        self.train_strat = lc.load_strategy("training_flow")

    def test_real_dec09_edu_team_building_data_weights_and_flags(self) -> None:
        """实机 2026-12-09 格式包（含 team_building_refresh_price / is_continue / select_cnt / 免费蛋）完整解析且不与商店权重串台。"""
        st = sm.make_initial_state()
        st["round_type"] = 2
        st["exp_round"] = 13
        tok = """[EDU_MODEL] 更新育成数据 {
  edu_store_info = {
    edu_store_open_status = true,
    items_data = {},
    weight_distribution = {
      [1] = {key = 1,value = 99},
      [2] = {key = 2,value = 1} }
  },
  edu_team_building_data = {
    activity_effect_cfg_id = 19,
    edu_common_effect_list = {},
    edu_team_building_state_data = {
      is_special_team_building = true,
      select_cnt = 0,
      select_team_building_list = {},
      team_building_list = { {
          price = { {key = 1,value = 120} },
          team_building_cfg_id = 113,
          teammate_data_list = {},
          trans_id_list = {}
        }, {
          price = {},
          team_building_cfg_id = 8,
          teammate_data_list = { {teammate_cfg_id = 1029} },
          trans_id_list = {}
        }, {
          price = { {key = 1,value = 60} },
          team_building_cfg_id = 1124,
          teammate_data_list = {},
          trans_id_list = {}
        } },
      team_building_refresh_cnt = 0,
      team_building_refresh_price = { {key = 1,value = 0} }
    },
    is_continue = false,
    selection_cfg_id = 17,
    weight_distribution = {
      [1] = {key = 1,value = 35},
      [2] = {key = 2,value = 30},
      [3] = {key = 3,value = 25},
      [4] = {key = 4,value = 9} }
  }
}"""
        sm.update_state_from_token(st, tok)
        self.assertEqual(st["gasha_weights"], {1: 35, 2: 30, 3: 25, 4: 9})
        self.assertTrue(st["gasha_is_special"])
        self.assertFalse(st["gasha_is_continue"])
        self.assertEqual(st["gasha_select_cnt"], 0)
        self.assertEqual(len(st["gashapon_list"]), 3)
        self.assertEqual([g["cfg_id"] for g in st["gashapon_list"]], [113, 8, 1124])
        self.assertEqual([g["price"] for g in st["gashapon_list"]], [120, 0, 60])
        self.assertEqual(st["gashapon_list"][1]["mates"], 1)
        self.assertEqual(ev.format_gasha_weights_summary(st), "蓝35/紫30/金25/彩9")

    def test_chained_gacha_ui_lifecycle_and_buy_vs_stop_decision(self) -> None:
        """羽濑川连抽全生命周期：买完第 1 颗不踢 edu_item_select_view，第 2 颗好池推买、第 3 颗烂池推停手，退出后清零。"""
        st = sm.make_initial_state()
        st["round_type"] = 2
        st["weekend_day"] = 1
        st["exp_round"] = 13
        st["round"] = 10
        st["ps"] = 110
        st["gold"] = 320
        st["main_char_id"] = 1037
        st["teammate_char_ids"] = [1029, 1021, 1033, 1036]
        st["ycjm_scene"] = "ycjm01"

        # 1. 进入扭蛋机三选一
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态: 11 {}")
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>OpenUIView</color> 100 true ui.view.education.edu_item.edu_item_select_view",
        )
        sm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  edu_team_building_data = {
    edu_team_building_state_data = {
      is_special_team_building = false,
      select_cnt = 0,
      team_building_list = {
        { price = { {key = 1,value = 100} }, team_building_cfg_id = 16, teammate_data_list = {} },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 4, teammate_data_list = {} },
        { price = { {key = 1,value = 80} }, team_building_cfg_id = 10, teammate_data_list = {} }
      }
    },
    is_continue = false,
    weight_distribution = { [1] = {key = 1,value = 35}, [2] = {key = 2,value = 30}, [3] = {key = 3,value = 25}, [4] = {key = 4,value = 10} }
  }
}""",
        )
        self.assertEqual(sm.compute_active_hud_view_mode(st), "weekend_gashapon")

        # 2. 点击购买第 1 颗扭蛋 -> 弹结算弹窗 -> 期间应隐藏防遮挡
        sm.update_ui_state_from_line(st, "[NETWORK] request_call: education.cs_select_team_building { index = 1 }")
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>OpenUIView</color> 101 true ui.view.education.edu_item.edu_item_select_result_view",
        )
        self.assertEqual(sm.compute_active_hud_view_mode(st), "hidden")

        # 3. 服务端触发羽濑川「再买一个」：下发第 2 轮新池（is_continue=true, select_cnt=1），关结算弹窗
        sm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  currency_list = { {key = 1,value = 220} },
  edu_team_building_data = {
    edu_team_building_state_data = {
      is_special_team_building = false,
      select_cnt = 1,
      team_building_list = {
        { price = { {key = 1,value = 100} }, team_building_cfg_id = 17, teammate_data_list = { {teammate_cfg_id = 1029} } },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 4, teammate_data_list = {} },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 1124, teammate_data_list = {} }
      }
    },
    is_continue = true,
    weight_distribution = { [1] = {key = 1,value = 30}, [2] = {key = 2,value = 30}, [3] = {key = 3,value = 30}, [4] = {key = 4,value = 10} }
  }
}""",
        )
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>CloseUIView</color> 102 ui.view.education.edu_item.edu_item_select_result_view",
        )
        # 仍在扭蛋界面且自动解锁
        self.assertEqual(sm.compute_active_hud_view_mode(st), "weekend_gashapon")
        self.assertTrue(st["gasha_is_continue"])
        self.assertEqual(st["gasha_select_cnt"], 1)

        wk_buy = ev.evaluate_weekend_and_shop(st, self.gacha_strat)
        self.assertTrue(wk_buy["is_gasha_continue"])
        self.assertEqual(wk_buy["gasha_continue_step"], 2)
        self.assertEqual(wk_buy["gasha_continue_action"], "buy")
        self.assertEqual(wk_buy["best_act"], (6, 17))
        self.assertFalse(wk_buy["is_two_day_plan"])
        self.assertEqual(wk_buy["gasha_weights_summary"], "蓝30/紫30/金30/彩10")

        # compact_card 渲染应直出连抽第 2 颗 + 3 颗蛋明细 + 池率
        hud = _DummyHud()
        hud.render_weekend_advice(st, wk_buy)
        self.assertIn("连抽", hud._header)
        self.assertIn("继续购买", hud._body)
        self.assertIn("蓝30/紫30/金30/彩10", hud._tip)

        # 角标应给首选贴 ★ 连抽#2
        specs_buy, trough_buy = hud_badges.build_badges_for_mode(
            "weekend_gashapon",
            st,
            last_wk_adv=wk_buy,
            hud_config=hud._hud_config,
        )
        self.assertTrue(any("连抽#2" in sp.get("left", "") and sp.get("style") == "best" for sp in specs_buy))
        self.assertIn("连抽", trough_buy)

        # 4. 第 3 轮连抽：余钱仅 120 金（需死守 #82 彩蛋底仓）且 3 颗全是扣体坑蛋 -> 必须果断建议停手
        st["gold"] = 120
        st["gasha_select_cnt"] = 2
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 1119, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 1120, "price": 60, "mates": 0},
            {"idx": 3, "cfg_id": 1121, "price": 60, "mates": 0},
        ]
        wk_stop = ev.evaluate_weekend_and_shop(st, self.gacha_strat)
        self.assertTrue(wk_stop["is_gasha_continue"])
        self.assertEqual(wk_stop["gasha_continue_step"], 3)
        self.assertEqual(wk_stop["gasha_continue_action"], "stop")
        self.assertEqual(wk_stop["best_act"], (-1, 0))
        specs_stop, _ = hud_badges.build_badges_for_mode(
            "weekend_gashapon",
            st,
            last_wk_adv=wk_stop,
            hud_config=hud._hud_config,
        )
        self.assertFalse(any(sp.get("style") == "best" for sp in specs_stop))
        hud.render_weekend_advice(st, wk_stop)
        self.assertIn("建议停手", hud._body)

        # 5. 关闭扭蛋机后连抽态清零
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>CloseUIView</color> 105 ui.view.education.edu_item.edu_item_select_view",
        )
        self.assertFalse(st["gasha_is_continue"])
        self.assertEqual(st["gasha_select_cnt"], 0)

    def test_chained_gacha_fallback_without_explicit_is_continue_flag(self) -> None:
        """兜底协议测试：即使服务端连抽局部刷新包省略 is_continue 与 select_cnt，收到新池仍能识别连抽并解锁。"""
        st = sm.make_initial_state()
        st["round_type"] = 2
        st["exp_round"] = 20
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态: 11 {}")
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>OpenUIView</color> 200 true ui.view.education.edu_item.edu_item_select_view",
        )
        st["gashapon_list"] = [{"idx": 1, "cfg_id": 4, "price": 60, "mates": 0}]
        sm.update_ui_state_from_line(st, "[NETWORK] request_call: education.cs_select_team_building { index = 1 }")
        self.assertTrue(st["train_anim_lock"])

        # 服务端局部只吐新 team_building_list，无 is_continue / select_cnt
        sm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  team_building_list = {
    { price = { {key = 1,value = 100} }, team_building_cfg_id = 18, teammate_data_list = {} },
    { price = { {key = 1,value = 80} }, team_building_cfg_id = 12, teammate_data_list = {} }
  }
}""",
        )
        self.assertTrue(st["gasha_is_continue"])
        self.assertEqual(st["gasha_select_cnt"], 1)
        self.assertFalse(st["train_anim_lock"])
        self.assertEqual(sm.compute_active_hud_view_mode(st), "weekend_gashapon")


class TestNogamiWeekdayExtraOuting(unittest.TestCase):
    def setUp(self) -> None:
        self.gacha_strat = lc.load_strategy("gacha_flow")
        self.train_strat = lc.load_strategy("training_flow")

    def test_nogami_schedule_detection_and_clean_cross_round_reset(self) -> None:
        """野上周五（及 2★ R9/16/30）精确识别；无野上常规平日恒为 False；周日跨周一自动清残留防误触。"""
        st = sm.make_initial_state()
        st["round_type"] = 1
        st["exp_round"] = 5
        st["main_char_id"] = 1046  # 闪堂（无野上）
        st["teammate_char_ids"] = [1035, 1007, 1012, 1013]
        self.assertFalse(sm.is_nogami_extra_outing_day(st))
        self.assertFalse(sm.has_weekday_outing(st))

        # 换成野上泷（0★ 周五触发，R9 不触发；2★ 后 R9/16/30 也触发）
        st["main_char_id"] = 1037
        self.assertTrue(sm.is_nogami_extra_outing_day(st))
        self.assertTrue(sm.has_weekday_outing(st))
        st["exp_round"] = 9
        self.assertFalse(sm.is_nogami_extra_outing_day(st))
        st["char_talents"] = {1037: {10372: 1}}
        self.assertTrue(sm.is_nogami_extra_outing_day(st))
        self.assertTrue(sm.has_weekday_outing(st))

        # 周日结束后进入下周一（无野上），上回合周末扭蛋/建筑必须被清空，绝不误判为平日外出
        st_clean = sm.make_initial_state()
        st_clean["main_char_id"] = 1046
        st_clean["round_type"] = 2
        st_clean["exp_round"] = 7
        st_clean["gashapon_list"] = [{"idx": 1, "cfg_id": 16, "price": 100, "mates": 0}]
        st_clean["weekend_selections"] = {17: {"sel_id": 17, "status": 1}}
        sm.update_state_from_token(
            st_clean,
            "[EDU_MODEL] 更新育成数据 {\n  experience_round = 9,\n  round_type = 1\n}",
        )
        self.assertEqual(st_clean["gashapon_list"], [])
        self.assertEqual(st_clean["weekend_selections"], {})
        self.assertFalse(sm.has_weekday_outing(st_clean))

    def test_nogami_r30_to_r31_pending_team_building_list_clears_stale_gasha_pool(self) -> None:
        """回归（感谢 IVa）：2★野上 R30(周二) 推进到 R31(周三) 时，同包 pending_team_building_list={} 绝不可阻断清空旧扭蛋池。"""
        for extra_field in (
            "pending_team_building_list = {}",
            "select_team_building_list = {}",
            "edu_team_building_data = { team_building_list = {} }",
            "building_selection_list = {}",
        ):
            with self.subTest(extra_field=extra_field):
                st = sm.make_initial_state()
                st["chapter_cfg_id"] = 6
                st["main_char_id"] = 1037
                st["teammate_char_ids"] = [1029, 1021, 1033, 1036]
                st["char_talents"] = {1037: {10371: 1, 10372: 1}}
                st["round_type"] = 1
                st["exp_round"] = 30  # W5 周二（2★野上额外出行日）
                st["weekday_outing"] = True
                st["gashapon_list"] = [{"idx": 1, "cfg_id": 30013, "price": 70, "mates": 0, "trans_id_list": []}]
                st["weekend_selections"] = {17: {"sel_id": 17, "status": 1}}
                self.assertTrue(sm.has_weekday_outing(st))

                sm.update_state_from_token(
                    st,
                    (
                        "[EDU_MODEL] 更新育成数据 {\n"
                        "  experience_round = 31,\n"
                        "  round_type = 1,\n"
                        "  weekdays_activity = false,\n"
                        f"  {extra_field}\n"
                        "}"
                    ),
                )
                self.assertEqual(st["exp_round"], 31)
                self.assertEqual(st["gashapon_list"], [])
                self.assertEqual(st["weekend_selections"], {})
                self.assertFalse(st["weekday_outing"])
                self.assertFalse(sm.has_weekday_outing(st))

        # 同回合（未跨回合）下发截断占位 `{...}` 时，不可误清当前真实活跃池
        st_live = sm.make_initial_state()
        st_live["round_type"] = 1
        st_live["exp_round"] = 30
        st_live["weekday_outing"] = True
        st_live["gashapon_list"] = [{"idx": 1, "cfg_id": 30013, "price": 70, "mates": 0, "trans_id_list": []}]
        sm.update_state_from_token(
            st_live,
            "[EDU_MODEL] 更新育成数据 {\n  edu_team_building_data = { team_building_list = {...} }\n}",
        )
        self.assertEqual(len(st_live["gashapon_list"]), 1)

        # 同包显式 weekdays_activity = false 时，平日不可被旧建筑/扭蛋字段反推为 weekday_outing=True
        st_wa_false = sm.make_initial_state()
        st_wa_false["round_type"] = 1
        st_wa_false["exp_round"] = 31
        sm.update_state_from_token(
            st_wa_false,
            (
                "[EDU_MODEL] 更新育成数据 {\n"
                "  round_type = 1,\n"
                "  weekdays_activity = false,\n"
                "  edu_team_building_data = { team_building_list = { { team_building_cfg_id = 30013, price = { {key = 1, value = 70} } } } }\n"
                "}"
            ),
        )
        self.assertFalse(st_wa_false["weekday_outing"])

    def test_nogami_weekday_views_and_single_action_ev_comparison(self) -> None:
        """野上周五（round_type=1）：大地图/扭蛋/公园视图全放行，单动比价绝不误跑两天连招，且支持盲池与明牌双态。"""
        st = sm.make_initial_state()
        st["round_type"] = 1
        st["weekend_day"] = 0
        st["exp_round"] = 12  # 第 2 周周五
        st["round"] = 9
        st["ps"] = 110
        st["gold"] = 260
        st["ycjm_scene"] = "ycjm01"
        st["main_char_id"] = 1037
        st["teammate_char_ids"] = [1029, 1021, 1033, 1036]
        st["char_talents"] = {1037: {10371: 1, 10372: 1}}

        train_cmds = _make_dummy_train_cmds(gain_val=15)
        scored_tr = ev.score_training_turn(st, train_cmds, self.gacha_strat)

        # 1. 回合初盲池兜底（尚未下发 gashapon_list）：仍能产出野上单动外出对比，且非两天计划
        wk_blind = ev.evaluate_weekend_and_shop(st, self.gacha_strat, weekday_train_scored=scored_tr)
        self.assertTrue(wk_blind["is_weekday_outing"])
        self.assertFalse(wk_blind["is_two_day_plan"])
        self.assertIn("野上额外出行", wk_blind["day_tag"])
        self.assertIsNotNone(wk_blind["best_outing_opt"])
        self.assertIsNotNone(wk_blind["best_train_opt"])

        # 2. 点进外出大地图（round_type 仍为 1！）-> 视图正常切至 weekend_map，点右上返回热区放行
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态: 104 {}")
        self.assertEqual(sm.compute_active_hud_view_mode(st), "weekend_map")
        self.assertTrue(st["weekday_outing"])
        self.assertTrue(
            hud_badges.hit_test_weekend_back_click("weekend_map", st, (0, 0, 1920, 1080), int(1920 * 0.95), int(1080 * 0.045))
        )

        # 3. 点进 6 号扭蛋机拿到明牌增强池（含 #82 彩蛋或强金蛋）-> 视图正常切至 weekend_gashapon 且外出压倒平日普通训练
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
      is_special_team_building = true,
      select_cnt = 0,
      team_building_list = {
        { price = { {key = 1,value = 100} }, team_building_cfg_id = 17, teammate_data_list = { {teammate_cfg_id = 1021} } },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 4, teammate_data_list = {} },
        { price = { {key = 1,value = 80} }, team_building_cfg_id = 11, teammate_data_list = {} }
      }
    },
    is_continue = false,
    weight_distribution = { [1] = {key = 1,value = 35}, [2] = {key = 2,value = 30}, [3] = {key = 3,value = 25}, [4] = {key = 4,value = 10} }
  }
}""",
        )
        self.assertEqual(sm.compute_active_hud_view_mode(st), "weekend_gashapon")
        wk_open = ev.evaluate_weekend_and_shop(st, self.gacha_strat, weekday_train_scored=scored_tr)
        self.assertTrue(wk_open["is_weekday_outing"])
        self.assertFalse(wk_open["is_two_day_plan"])
        self.assertEqual(wk_open["best_act"], (6, 17))

        # 4. 退回平日主界面（ycjm01）时，compact_card 与贴身角标均应醒目提示野上外出更优，且主卡第 1 行置顶展示外出
        hud = _DummyHud()
        hud.render_turn(st, scored_tr, "", weekday_outing_wk=wk_open)
        self.assertIn("野上额外出行更优", hud._tip)
        self.assertIn("★ 🌴野上外出", hud._body.splitlines()[0])
        specs_01, trough_01 = hud_badges.build_badges_for_mode(
            "ycjm01",
            st,
            last_turn_scored=scored_tr,
            last_wk_adv=wk_open,
            hud_config=hud._hud_config,
        )
        self.assertIn("野上外出更优", trough_01)
        self.assertTrue(any(sp.get("style") == "warn" and "野上外出更优" in sp.get("right", "") for sp in specs_01))

    def test_weekday_slot_machine_special_gasha_never_triggers_nogami_outing(self) -> None:
        """实机回归：无野上阵容（如佐久间）平日经理老虎机弹出 20001..20003 特惠扭蛋（复用 state=11 / edu_item_select_view），
        弹窗期正常按经理特惠扭蛋估值且不标野上，关窗回主界面立即清池且绝不误报『野上外出更优』；
        即便真带野上在周五早触发该事件，关窗后也必须清掉已消耗的特惠蛋池防污染。"""
        st = sm.make_initial_state()
        st["round_type"] = 1
        st["exp_round"] = 4  # 第 1 周星期四
        st["round"] = 4
        st["ps"] = 121
        st["gold"] = 120
        st["ycjm_scene"] = "ycjm01"
        st["main_char_id"] = 1020  # 佐久间 雨乃（无野上）
        st["teammate_char_ids"] = [1046, 1030, 1013, 1007, 1020]

        # 1. 经理老虎机下发 20001/20002/20003 特惠扭蛋三选一并进入 state=11 + 打开 edu_item_select_view
        sm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  edu_team_building_data = {
    activity_effect_cfg_id = 0,
    edu_common_effect_list = {},
    edu_team_building_state_data = {
      is_special_team_building = true,
      select_cnt = 0,
      select_team_building_list = {},
      team_building_list = {
        { price = { {key = 1,value = 0} }, team_building_cfg_id = 20001, teammate_data_list = {} },
        { price = { {key = 1,value = 10} }, team_building_cfg_id = 20002, teammate_data_list = {} },
        { price = { {key = 1,value = 20} }, team_building_cfg_id = 20003, teammate_data_list = {} }
      }
    },
    is_continue = false,
    selection_cfg_id = 0,
    weight_distribution = {}
  }
}""",
        )
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态: 11 {}")
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>OpenUIView</color> 3004481 true ui.view.education.edu_item.edu_item_select_view",
        )

        # 弹窗打开期间：正常切 weekend_gashapon 给 3 颗特惠蛋估值，但绝不置 weekday_outing，且文案不含「野上」
        self.assertFalse(st["weekday_outing"])
        self.assertFalse(sm.has_weekday_outing(st))
        self.assertTrue(sm.is_in_weekday_special_gasha(st))
        self.assertEqual(sm.compute_active_hud_view_mode(st), "weekend_gashapon")

        wk_sp = ev.evaluate_weekend_and_shop(st, self.train_strat)
        self.assertTrue(wk_sp["is_special_event_gasha"])
        self.assertFalse(wk_sp["is_weekday_outing"])
        self.assertFalse(wk_sp["is_two_day_plan"])
        self.assertIn("经理特惠扭蛋", wk_sp["day_tag"])
        self.assertNotIn("野上", wk_sp["day_tag"])
        self.assertNotIn("野上", wk_sp["headline"])
        self.assertEqual(wk_sp["best_act"], (6, 17))
        self.assertEqual(len(wk_sp["scored_gashapon"]), 3)

        # 2. 玩家买完关闭弹窗并离开状态 11，回到第 1 周星期四主界面（同一 exp_round=4）
        sm.update_ui_state_from_line(
            st,
            "[UIManager] <color=cyan>CloseUIView</color> 3005302 ui.view.education.edu_item.edu_item_select_view",
        )
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 离开状态: 11")
        sm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态: 1 {}")

        self.assertEqual(st["gashapon_list"], [])
        self.assertFalse(st["weekday_outing"])
        self.assertFalse(sm.has_weekday_outing(st))
        self.assertFalse(sm.is_in_weekday_special_gasha(st))
        self.assertEqual(sm.compute_active_hud_view_mode(st), "ycjm01")

        # 3. 即便阵容真的带了野上（1037）且恰逢周五触发经理特惠扭蛋，选完退出后特惠蛋列表同样必须清空，绝不残留冒充野上扭蛋池
        st_nogami = copy.deepcopy(st)
        st_nogami["exp_round"] = 5
        st_nogami["main_char_id"] = 1037
        st_nogami["gashapon_list"] = [
            {"idx": 1, "cfg_id": 20001, "price": 0, "mates": 0},
            {"idx": 2, "cfg_id": 20002, "price": 10, "mates": 0},
            {"idx": 3, "cfg_id": 20003, "price": 20, "mates": 0},
        ]
        sm.update_ui_state_from_line(st_nogami, "[EDU_MODEL]_SwitchState 进入状态: 11 {}")
        self.assertFalse(st_nogami["weekday_outing"])
        sm.update_ui_state_from_line(st_nogami, "[EDU_MODEL]_SwitchState 离开状态: 11")
        self.assertEqual(st_nogami["gashapon_list"], [])
        self.assertTrue(sm.has_weekday_outing(st_nogami))  # 周五野上本身仍正常可外出（走盲池兜底而非已消耗的20金特惠蛋）


class TestIssue24To26GachaWakaNogamiAndShiragami(unittest.TestCase):
    """Issues #24/#25/#26 + #23 补充专项回归：锁包连抽、增强蛋、和歌占卜刷新、野上独立比价、白神商店提示。"""

    def setUp(self) -> None:
        self.gacha_strat = lc.load_strategy("gacha_flow")
        self.store_strat = lc.load_strategy("store_flow")
        self.train_strat = lc.load_strategy("training_flow")

    def test_locked_chained_gacha_unlock_stale_pool_and_waka_refresh_recovery(self) -> None:
        """复现 Issue #26 锁包连抽：LockData 下收到 is_finish=false + pending 增长立即解锁且绝不贴旧池 3 蛋角标，刷新吐新池后恢复精确角标。"""
        st = sm.make_initial_state()
        st["round_type"] = 2
        st["weekend_day"] = 1
        st["exp_round"] = 13
        st["round"] = 9
        st["ps"] = 63
        st["gold"] = 266
        st["main_char_id"] = 1029
        st["teammate_char_ids"] = [1036, 1037, 1004, 1033]
        st["char_talents"] = {
            1029: {102901: 5, 10291: 1, 10292: 1},
            1036: {103601: 5, 10361: 1, 10362: 1},
            1037: {103701: 5, 10371: 1, 10372: 1},
            1033: {103301: 5},
        }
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
      is_special_team_building = false,
      select_cnt = 0,
      team_building_refresh_cnt = 0,
      team_building_refresh_price = { {key = 1,value = 0} },
      team_building_list = {
        { price = { {key = 1,value = 65} }, team_building_cfg_id = 1018, teammate_data_list = {} },
        { price = { {key = 1,value = 85} }, team_building_cfg_id = 11017, teammate_data_list = {} },
        { price = { {key = 1,value = 45} }, team_building_cfg_id = 11012, teammate_data_list = {} }
      }
    },
    is_continue = false
  }
}""",
        )
        self.assertEqual(sm.compute_active_hud_view_mode(st), "weekend_gashapon")

        # 玩家买下第 1 颗增强蛋 1018 -> 客户端 LockData，期间不调用 UnlockData 且不打印新 team_building_list，
        # 仅吐 currency_list、pending_team_building_list 和 sc_team_building_effect { is_finish = false }
        sm.update_ui_state_from_line(st, "request_call: education.cs_select_team_building { idx = 1 }")
        self.assertTrue(st["train_anim_lock"])
        sm.update_ui_state_from_line(st, "[EDU_MODEL]LockData 锁育成数据")
        sm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  currency_list = { {key = 1,value = 201} }\n}",
        )
        sm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  pending_team_building_list = { {cfg_id = 1018}, {cfg_id = 11017} }\n}",
        )
        sm.update_ui_state_from_line(st, "dispatch: education.sc_team_building_effect {")
        sm.update_ui_state_from_line(st, "  is_finish = false")
        sm.update_ui_state_from_line(st, "}")

        # 必须立刻解锁 HUD，且标记 gasha_pool_stale=True 防错位贴旧池 3 蛋
        self.assertFalse(st["train_anim_lock"])
        self.assertTrue(st["gasha_is_continue"])
        self.assertTrue(st["gasha_pool_stale"])
        self.assertEqual(sm.compute_active_hud_view_mode(st), "weekend_gashapon")

        wk_stale = ev.evaluate_weekend_and_shop(st, self.gacha_strat)
        self.assertTrue(wk_stale["is_gasha_continue"])
        self.assertTrue(wk_stale["gasha_pool_stale"])
        self.assertTrue(wk_stale.get("continue_tier_guides"))
        self.assertIsNotNone(wk_stale.get("waka_refresh_advice"))

        hud = _DummyHud()
        hud.render_weekend_advice(st, wk_stale)
        self.assertIn("连抽色阶参考", hud._body)
        self.assertIn("和歌", hud._tip)

        specs_stale, trough_stale = hud_badges.build_badges_for_mode(
            "weekend_gashapon", st, last_wk_adv=wk_stale, hud_config=hud._hud_config
        )
        self.assertEqual(specs_stale, [])
        self.assertIn("连抽", trough_stale)

        # 随后点和歌占卜刷新，服务端推新 team_building_list -> 自动清除 gasha_pool_stale 并恢复精确 3 蛋角标
        sm.update_state_from_token(
            st,
            """[EDU_MODEL] 更新育成数据 {
  edu_team_building_data = {
    edu_team_building_state_data = {
      select_cnt = 2,
      team_building_refresh_cnt = 1,
      team_building_list = {
        { price = { {key = 1,value = 110} }, team_building_cfg_id = 1082, teammate_data_list = {} },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 4, teammate_data_list = {} },
        { price = { {key = 1,value = 80} }, team_building_cfg_id = 11, teammate_data_list = {} }
      }
    },
    is_continue = true
  }
}""",
        )
        self.assertFalse(st["gasha_pool_stale"])
        self.assertTrue(st["gasha_refreshed_in_session"])
        self.assertTrue(st["note_egg_seen"])
        wk_fresh = ev.evaluate_weekend_and_shop(st, self.gacha_strat)
        self.assertFalse(wk_fresh["gasha_pool_stale"])
        self.assertIsNotNone(wk_fresh.get("note_egg_alert"))
        self.assertIsNone(wk_fresh.get("waka_refresh_advice"))
        specs_fresh, _ = hud_badges.build_badges_for_mode(
            "weekend_gashapon", st, last_wk_adv=wk_fresh, hud_config=hud._hud_config
        )
        self.assertGreaterEqual(len(specs_fresh), 1)
        self.assertTrue(any("笔记继承" in sp.get("right", "") for sp in specs_fresh))

    def test_enhanced_gashapon_id_normalization_and_ev_scaling(self) -> None:
        """增强/超增强扭蛋 ID（1018/11017/11012/1082/11082）正确归一化与计价，不误伤 1119..1127/10143 等原生 ID。"""
        self.assertEqual(ev.normalize_gashapon_cfg_id(1018), (18, 1))
        self.assertEqual(ev.normalize_gashapon_cfg_id(11017), (17, 2))
        self.assertEqual(ev.normalize_gashapon_cfg_id(11012), (12, 2))
        self.assertEqual(ev.normalize_gashapon_cfg_id(1082), (82, 1))
        self.assertEqual(ev.normalize_gashapon_cfg_id(11082), (82, 2))
        self.assertTrue(ev.is_note_egg_cfg_id(82))
        self.assertTrue(ev.is_note_egg_cfg_id(1082))
        self.assertTrue(ev.is_note_egg_cfg_id(11082))
        # 原生高位 ID 不得误拆
        self.assertEqual(ev.normalize_gashapon_cfg_id(1124), (1124, 0))
        self.assertEqual(ev.normalize_gashapon_cfg_id(10143), (10143, 0))

        st = sm.make_initial_state()
        st["exp_round"] = 13
        st["round"] = 9
        st["round_type"] = 2
        st["gold"] = 200
        ev_base, _, _ = ev.calc_gashapon_dynamic_ev(18, 80, 0, st, strategy=self.gacha_strat)
        ev_enh, tag_enh, _ = ev.calc_gashapon_dynamic_ev(1018, 80, 0, st, strategy=self.gacha_strat)
        ev_sup, tag_sup, _ = ev.calc_gashapon_dynamic_ev(11018, 80, 0, st, strategy=self.gacha_strat)
        self.assertGreater(ev_enh, ev_base)
        self.assertGreater(ev_sup, ev_enh)
        self.assertIn("增强", tag_enh)
        self.assertIn("超增强", tag_sup)

    def test_waka_divination_refresh_and_nogami_360_gold_benchmark(self) -> None:
        """和歌(1036)占卜刷新（360满弹药+烂池推荐、#82/1082硬保护）与野上平日重打工冲360基准对比训练。"""
        st = sm.make_initial_state()
        st["main_char_id"] = 1029
        st["teammate_char_ids"] = [1036, 1037, 1004, 1033]
        st["char_talents"] = {
            1029: {102901: 5, 10291: 1, 10292: 1},
            1036: {103601: 5, 10361: 1, 10362: 1},
            1037: {103701: 5},
            1033: {103301: 5},
        }
        st["exp_round"] = 12
        st["round"] = 8
        st["round_type"] = 1
        st["ps"] = 95
        st["ps_max"] = 130
        st["weekday_outing"] = True
        st["gasha_refresh_cnt"] = 0
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 46, "price": 50, "bought": 0, "mates": 0, "is_manager": False},
            {"idx": 2, "cfg_id": 47, "price": 50, "bought": 0, "mates": 0, "is_manager": False},
            {"idx": 3, "cfg_id": 48, "price": 50, "bought": 0, "mates": 0, "is_manager": False},
        ]
        weak_scored = ev.score_training_turn(st, _make_dummy_train_cmds(gain_val=18), self.gacha_strat)

        # 1) 120 金低弹药面对弱训练 -> 优先野上重打工冲 360 基准
        st["gold"] = 120
        wk_120 = ev.evaluate_weekend_and_shop(st, self.gacha_strat, weekday_train_scored=weak_scored)
        self.assertEqual(wk_120["best_act"], (8, 20))
        self.assertIn("冲360基准", wk_120["best_compact"])
        self.assertEqual((wk_120.get("nogami_comparison") or {}).get("verdict"), "work")

        # 2) 360 金满弹药面对弱蓝池 + W2 未刷 -> 推荐和歌占卜刷新
        st["gold"] = 360
        wk_360 = ev.evaluate_weekend_and_shop(st, self.gacha_strat, weekday_train_scored=weak_scored)
        waka_360 = wk_360.get("waka_refresh_advice")
        self.assertIsNotNone(waka_360)
        self.assertTrue(waka_360["recommend"])
        self.assertTrue(waka_360["high_ammo"])
        self.assertIn("溢出", waka_360["urgency"])

        # 3) 池内已有可买 #1082 增强笔记蛋 -> 严禁推荐刷新
        st["gashapon_list"][0] = {"idx": 1, "cfg_id": 1082, "price": 110, "bought": 0, "mates": 0, "is_manager": False}
        wk_note = ev.evaluate_weekend_and_shop(st, self.gacha_strat, weekday_train_scored=weak_scored)
        waka_note = wk_note.get("waka_refresh_advice")
        self.assertIsNotNone(waka_note)
        self.assertFalse(waka_note["recommend"])

    def test_shiragami_free_empty_price_and_2star_store_items_hints(self) -> None:
        """白神(1045) 0★空价格表免费强力商品与 2★ 30金超强力商品：解析不丢失，平日/周末/商店弹窗均有明确提示。"""
        st = sm.make_initial_state()
        st["main_char_id"] = 1002
        st["teammate_char_ids"] = [1045, 1011, 1006, 1038]
        st["char_talents"] = {1045: {104501: 5, 10451: 1, 10452: 1}}
        st["exp_round"] = 10
        st["round"] = 7
        st["round_type"] = 1
        st["ps"] = 95
        st["gold"] = 130

        # 1) 状态机必须能解析 edu_item_price = {} 的白神 0★ 免费商品（旧正则会直接吞掉！）与字段乱序的 30 金商品
        tok_store = """[EDU_MODEL] 更新育成数据 {
  edu_store_info = {
    edu_store_open_status = true,
    items_data = {
      { edu_item_id = 30001, edu_item_num = 1, edu_item_price = {} },
      { edu_item_num = 1, edu_item_price = { {key = 1,value = 30} }, edu_item_id = 30008 }
    }
  }
}"""
        sm.update_state_from_token(st, tok_store)
        by_id = {it["id"]: it for it in st["store_items"]}
        self.assertIn(30001, by_id)
        self.assertEqual(by_id[30001]["price"], 0)
        self.assertIn(30008, by_id)
        self.assertEqual(by_id[30008]["price"], 30)

        # 2) 商店流平日三端提示：0★免费强力商品 + 2★ 30金超强力商品在 gold=130 时均清晰提示
        scored = ev.score_training_turn(st, _make_dummy_train_cmds(gain_val=24), self.store_strat)
        tip_s = ev.format_weekday_shop_tip(st, scored[0]["score"], self.store_strat, scored)
        hud_s = "\n".join(ev.format_weekday_hud_tips(st, scored, include_shop=True, strategy=self.store_strat))
        bdg_s = ev.extract_weekday_shop_badge(st, scored, strategy=self.store_strat)
        self.assertIn("白神的训练手册", tip_s)
        self.assertIn("白神超强力商品#30008", tip_s)
        self.assertIn("白神的训练手册", hud_s)
        self.assertIn("白神超强力商品#30008", hud_s)
        self.assertIn("0金 白神的训练手册", bdg_s)
        self.assertIn("白神超强力商品#30008", bdg_s)

        # 3) 周末商店弹窗推荐同源：非末周周六现金充裕时不催跑空商店，周日一趟同时包含 0★免费与 2★ 30金商品并逐件列出
        st_sat = dict(st, round_type=2, weekend_day=1, exp_round=13, round=9, gold=160)
        wk_sat = ev.evaluate_weekend_and_shop(st_sat, self.store_strat)
        self.assertEqual(wk_sat.get("recommended_shop_buys"), [])

        st_sun = dict(st, round_type=2, weekend_day=2, exp_round=14, round=9, gold=160)
        wk_sun = ev.evaluate_weekend_and_shop(st_sun, self.store_strat)
        rec_ids = {b["id"] for b in (wk_sun.get("recommended_shop_buys") or [])}
        self.assertIn(30001, rec_ids)
        self.assertIn(30008, rec_ids)
        store_specs, store_trough = hud_badges.build_badges_for_mode(
            "store",
            st_sun,
            last_wk_adv=wk_sun,
            hud_config={"recommendations": {"shop": True}},
        )
        self.assertEqual(store_trough, "商店｜先领①白神的训练手册 · 共2件")
        flat_st = " ".join(f"{sp.get('left')} {sp.get('right')}" for sp in store_specs)
        self.assertIn("白神的训练手册", flat_st)
        self.assertIn("白神超强力商品", flat_st)

    def test_stale_chain_low_gold_never_raises_name_error(self) -> None:
        """实机回归(2026-12-11 W6周日剩103金/3金)：连抽过期池金币买不起彩蛋/任何蛋时严禁 NameError。"""
        for g_rem in (103, 60, 3, 0):
            with self.subTest(gold=g_rem):
                st = sm.make_initial_state()
                st["main_char_id"] = 1033
                st["teammate_char_ids"] = [1029, 1032, 1021, 1025]
                st["round_type"] = 2
                st["weekend_day"] = 2
                st["exp_round"] = 42
                st["round"] = 28
                st["ps"] = 95
                st["gold"] = g_rem
                st["gasha_is_continue"] = True
                st["gasha_select_cnt"] = 1
                st["gasha_pool_stale"] = True
                st["gashapon_list"] = [
                    {"idx": 1, "cfg_id": 1003, "price": 100, "bought": 0, "mates": 0, "is_manager": False},
                    {"idx": 2, "cfg_id": 1117, "price": 120, "bought": 0, "mates": 0, "is_manager": False},
                    {"idx": 3, "cfg_id": 1, "price": 60, "bought": 0, "mates": 0, "is_manager": False},
                ]
                wk = ev.evaluate_weekend_and_shop(st, self.gacha_strat)
                self.assertTrue(wk.get("gasha_pool_stale"))
                guides = wk.get("continue_tier_guides") or []
                self.assertEqual(len(guides), 4)
                if g_rem < 60:
                    self.assertEqual(wk.get("gasha_continue_action"), "stop")

    def test_gacha_teammate_full_scaling_sendo_independent_mult_and_rec_two_stats(self) -> None:
        """实机零误差回归(2026-12-11)：千圣/羽濑川/先斗陪练核心满额、先斗独立乘区、#1127 定向两项推荐属性。"""
        # 1) 卧云(1033) + 羽濑川(1029) + 千圣2★(1021) + 先斗2★(1032) + 春澄2★(1025)
        st = sm.make_initial_state()
        st["main_char_id"] = 1033
        st["teammate_char_ids"] = [1029, 1032, 1021, 1025]
        st["char_talents"] = {
            1033: {103301: 1},
            1029: {102901: 1},
            1021: {102101: 1, 10212: 1},
            1032: {103201: 1, 10322: 1},
            1025: {102501: 1, 10252: 1},
        }
        st["round_type"] = 2
        st["weekend_day"] = 2
        st["exp_round"] = 28
        st["round"] = 18
        st["ps"] = 85
        st["gold"] = 360
        prof = ev.calc_gacha_lineup_profile(st, self.gacha_strat)
        # 羽濑川陪练首次必触发连抽 100% 满额
        self.assertEqual(prof["chain_probs"][0], 1.0)
        # 常驻底数 = 1 + 0.25 + 0.08 + 0.03 + 0.03 = 1.39；先斗 Lv1 独立期望 ×1.12 -> 1.5568
        self.assertAlmostEqual(prof["stat_mult_no_upgrade_chance"], round(1.39 * 1.12, 4), places=3)
        # 已明牌增强倍率 = (1.39 + 0.15) × 1.12 = 1.7248（严格大于普通底数）
        self.assertAlmostEqual(prof["enh_stat_mult"], round(1.54 * 1.12, 4), places=3)
        self.assertGreater(prof["enh_stat_mult"], prof["stat_mult_no_upgrade_chance"] + 0.14)

        # 2) #1127 推荐属性++：定向读取主控两项推荐属性（卧云=投射101/运控105；春澄=弹跳102/体能104）
        st_woyun = dict(st)
        st_woyun["exp_round"] = 48
        st_woyun["round"] = 33
        st_woyun["props"] = {101: 1500, 102: 800, 103: 800, 104: 800, 105: 1500, 106: 800}
        st_woyun["prop_max"] = {k: 2000 for k in range(101, 107)}
        ev_w, tag_w, _ = ev.calc_gashapon_dynamic_ev(1127, 100, 0, st_woyun, strategy=self.gacha_strat)

        st_harusumi = dict(st_woyun, main_char_id=1025)
        ev_h, tag_h, _ = ev.calc_gashapon_dynamic_ev(1127, 100, 0, st_harusumi, strategy=self.gacha_strat)
        # R48 末周：卧云双推全过 1200 折半(实+36)，春澄双推均 <1200 全额吃满(实+72)，EV 应明显拉开！
        self.assertIn("实+36", tag_w)
        self.assertGreater(ev_h, ev_w + 25.0)

    def test_replayer_skips_gacha_peek_exit_and_analyzer_counts_enhanced_1082(self) -> None:
        """实机回归：进扭蛋机看池未买直接退出切街机不应误记成选扭蛋；1082 增强笔记蛋必须计入 note_egg_seen。"""
        import run_replayer as rr

        sample_log = """
[EDU_MODEL] 更新育成数据 {
  round_type = 2,
  experience_round = 48,
  left_round = 1,
  currency_list = { {key = 1,value = 213} },
  edu_team_building_data = {
    edu_team_building_state_data = {
      team_building_list = {
        { price = { {key = 1,value = 120} }, team_building_cfg_id = 1082, teammate_data_list = {} },
        { price = { {key = 1,value = 60} }, team_building_cfg_id = 1006, teammate_data_list = {} },
        { price = { {key = 1,value = 80} }, team_building_cfg_id = 10, teammate_data_list = {} }
      }
    }
  }
}
[12-11 00:53:33]:[INFO] request_call: education.cs_select_edu_activity {building_cfg_id = 6,selection_cfg_id = 17}
""" + ("x" * 20000) + """
[12-11 00:53:42]:[INFO] request_call: education.cs_select_edu_activity {building_cfg_id = 3,selection_cfg_id = 6}
"""
        wk_turns = rr.parse_weekend_turns_from_text(sample_log)
        self.assertEqual(len(wk_turns), 1)
        self.assertEqual(wk_turns[0]["chosen_act"], (3, 6))
        g_pool = wk_turns[0]["state"]["gashapon_list"]
        self.assertTrue(any(ev.is_note_egg_cfg_id(int(g.get("cfg_id", 0) or 0)) for g in g_pool))

    def test_gacha_effect_cfg_id_star_and_lv7_extraction(self) -> None:
        """Issue #27 实机日志回归：从开局 source_type=3 效果表精准反推扭蛋队全员 1★/2★ 心结与 Lv1..Lv7 核心天赋。"""
        st = sm.make_initial_state()
        st["main_char_id"] = 1032
        st["teammate_char_ids"] = [1029, 1037, 1021, 1036, 1032]
        st["round_type"] = 2
        st["weekend_day"] = 1
        st["exp_round"] = 6
        st["round"] = 5
        st["ps"] = 100
        st["gold"] = 360
        tok = """[EDU_MODEL] 更新育成数据 {
  edu_common_effect_list = {
    { effect_cfg_id = 103708, is_set = true, source_data = {source_id = 1021,source_type = 3} },
    { effect_cfg_id = 1021001, is_set = true, source_data = {source_id = 1021,source_type = 3} },
    { effect_cfg_id = 1021002, is_set = true, source_data = {source_id = 1021,source_type = 3} },
    { effect_cfg_id = 103207, is_set = true, source_data = {source_id = 1029,source_type = 3} },
    { effect_cfg_id = 1029001, is_set = true, source_data = {source_id = 1029,source_type = 3} },
    { effect_cfg_id = 1029002, is_set = true, source_data = {source_id = 1029,source_type = 3} },
    { effect_cfg_id = 100911, is_set = true, source_data = {source_id = 1032,source_type = 3} },
    { effect_cfg_id = 1032001, is_set = true, source_data = {source_id = 1032,source_type = 3} },
    { effect_cfg_id = 1032002, is_set = true, source_data = {source_id = 1032,source_type = 3} },
    { effect_cfg_id = 103407, is_set = true, source_data = {source_id = 1037,source_type = 3} },
    { effect_cfg_id = 1036001, is_set = true, source_data = {source_id = 1036,source_type = 3} },
    { effect_cfg_id = 1036002, is_set = true, source_data = {source_id = 1036,source_type = 3} }
  }
}"""
        sm.update_state_from_token(st, tok)
        ct = st["char_talents"]
        self.assertEqual(ct[1021][102101], 7)
        self.assertEqual(ct[1021][10212], 1)
        self.assertEqual(ct[1029][102901], 7)
        self.assertEqual(ct[1029][10292], 1)
        self.assertEqual(ct[1032][103201], 7)
        self.assertEqual(ct[1032][10322], 1)
        self.assertEqual(ct[1037][103701], 6)
        self.assertNotIn(10372, ct[1037])  # 0★野上绝不误判2★
        self.assertEqual(ct[1036][10361], 1)
        self.assertEqual(ct[1036][10362], 1)

        prof = ev.calc_gacha_lineup_profile(st, self.gacha_strat)
        # base_flat = 1 + 0.60(千圣Lv7) + 0.08(千圣2★) + 0.05(羽濑川2★) + 0.03(先斗2★) = 1.76
        self.assertAlmostEqual(prof["base_flat"], 1.76, places=3)
        self.assertAlmostEqual(prof["enh_extra_add"], 0.15, places=3)
        # 先斗 Lv7 60% × 0.30 = 1.18
        self.assertAlmostEqual(prof["sendo_crit_mult"], 1.18, places=3)
        self.assertAlmostEqual(prof["enh_stat_mult"], round(1.91 * 1.18, 4), places=3)
        # 羽濑川 2★ 6 连抽（首购后最多再买 5 颗）
        self.assertEqual(len(prof["chain_probs"]), 5)
        self.assertEqual(prof["chain_probs"][0], 1.0)
        # 和歌 1★ 降价 + 2★ 金/彩必升级严格高于全池均值
        self.assertTrue(prof["has_waka_s1"])
        self.assertTrue(prof["has_waka_s2"])
        self.assertLess(prof["avg_blind_cost"], 80.0)
        self.assertGreater(prof["waka_gold_rainbow_mult"], prof["stat_mult"])

    def test_10151_advance_gold_scales_with_gacha_lineup_and_upgrade_tier(self) -> None:
        """Issue #27 核心校准：#10151 超前300零花钱在训练流保持300零漂移，在扭蛋队按角色倍率+增强档位放大至300~1000金并晋升T0高优。"""
        st = sm.make_initial_state()
        st["main_char_id"] = 1032
        st["teammate_char_ids"] = [1029, 1037, 1021, 1036, 1032]
        st["char_talents"] = {
            1021: {102101: 7, 10212: 1},
            1029: {102901: 7, 10292: 1},
            1032: {103201: 7, 10322: 1},
            1037: {103701: 6},
        }
        st["round_type"] = 2
        st["weekend_day"] = 1
        st["exp_round"] = 6
        st["round"] = 5
        st["ps"] = 100
        st["gold"] = 150
        st["props"] = {k: 450 for k in range(101, 107)}
        st["prop_max"] = {k: 1800 for k in range(101, 107)}

        # 1) 训练流普通 #10151 严守 300 金零漂移
        self.assertEqual(ev.calc_gasha_instant_gold(10151, st, self.train_strat), 300)

        # 2) 扭蛋流普通 #10151 与增强 #101510 精确享受角色倍率与增强增幅（落在 300~1000 金区间）
        g_plain = ev.calc_gasha_instant_gold(10151, st, self.gacha_strat)
        g_enh = ev.calc_gasha_instant_gold(101510, st, self.gacha_strat)
        g_super = ev.calc_gasha_instant_gold(1015100, st, self.gacha_strat)
        self.assertGreaterEqual(g_plain, 550)
        self.assertLessEqual(g_plain, 1000)
        self.assertGreater(g_enh, g_plain)
        self.assertGreaterEqual(g_super, g_enh)
        self.assertLessEqual(g_super, 1000)

        # 2b) 带 2★ 和歌时同样严格满足 普通 <= 增强 <= 超增强 <= 1000，不出现倒挂
        st_waka = copy.deepcopy(st)
        st_waka["char_talents"][1036] = {10361: 1, 10362: 1}
        gw0 = ev.calc_gasha_instant_gold(10151, st_waka, self.gacha_strat)
        gw1 = ev.calc_gasha_instant_gold(101510, st_waka, self.gacha_strat)
        gw2 = ev.calc_gasha_instant_gold(1015100, st_waka, self.gacha_strat)
        self.assertGreaterEqual(gw1, gw0)
        self.assertGreaterEqual(gw2, gw1)
        self.assertLessEqual(gw2, 1000)

        # 3) 周末三选一中，扭蛋队遇到 #10151 净 EV 显著胜过普通金蛋 #16
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 10151, "price": 100, "mates": 0},
            {"idx": 2, "cfg_id": 16, "price": 100, "mates": 0},
            {"idx": 3, "cfg_id": 1, "price": 60, "mates": 0},
        ]
        wk = ev.evaluate_weekend_and_shop(st, self.gacha_strat)
        by_cid = {g["cfg_id"]: g for g in wk["scored_gashapon"]}
        self.assertEqual(by_cid[10151]["instant_gold"], g_plain)
        self.assertGreater(by_cid[10151]["net_ev"], by_cid[16]["net_ev"] + 30.0)

    def test_enhanced_non_stat_eggs_gacha_discounts_and_lock_overwrite(self) -> None:
        """Issue #27 综合校准：增强熟练度/额外零用钱/延迟满足收益抬升、扭蛋流暴击/训练增强/小游戏折减、344 7天猛增顶掉永久锁训。"""
        st = sm.make_initial_state()
        st["main_char_id"] = 1032
        st["teammate_char_ids"] = [1029, 1037, 1021, 1036, 1032]
        st["round_type"] = 2
        st["weekend_day"] = 1
        st["exp_round"] = 6
        st["round"] = 5
        st["ps"] = 100
        st["gold"] = 260
        st["props"] = {k: 500 for k in range(101, 107)}
        st["prop_max"] = {k: 1800 for k in range(101, 107)}
        st["supactor_trammel"] = {11004: 30, 15006: 35, 16001: 40, 16002: 35, 21002: 30}

        # 1) 额外零用钱 58 vs 增强 1058 (+40 -> +80)
        ev_58, _, _ = ev.calc_gashapon_dynamic_ev(58, 60, 0, st, strategy=self.gacha_strat)
        ev_1058, tag_1058, _ = ev.calc_gashapon_dynamic_ev(1058, 60, 0, st, strategy=self.gacha_strat)
        self.assertGreater(ev_1058, ev_58 + 30.0)
        self.assertIn("+80金", tag_1058)

        # 2) 熟练度暴涨 99 vs 增强 1099 (1->2件) 及哨子推进估算
        ev_99, _, _ = ev.calc_gashapon_dynamic_ev(99, 80, 0, st, strategy=self.gacha_strat)
        ev_1099, tag_1099, _ = ev.calc_gashapon_dynamic_ev(1099, 80, 0, st, strategy=self.gacha_strat)
        self.assertGreater(ev_1099, ev_99 + 10.0)
        self.assertIn("拉满2件", tag_1099)
        self.assertGreater(ev._estimate_gasha_whistle_gain(1099, st), ev._estimate_gasha_whistle_gain(99, st))

        # 3) 延迟满足+ 98 vs 增强 1098
        ev_98, _, _ = ev.calc_gashapon_dynamic_ev(98, 100, 0, st, strategy=self.gacha_strat)
        ev_1098, _, _ = ev.calc_gashapon_dynamic_ev(1098, 100, 0, st, strategy=self.gacha_strat)
        self.assertGreater(ev_1098, ev_98 + 20.0)

        # 4) 扭蛋流下器材暴击(#30)、训练增强(#33)、小游戏强化(#96)显著低于训练流
        for cid_chk, p_chk in ((30, 100), (33, 100), (96, 100)):
            ev_tr, _, _ = ev.calc_gashapon_dynamic_ev(cid_chk, p_chk, 0, st, strategy=self.train_strat)
            ev_gc, _, _ = ev.calc_gashapon_dynamic_ev(cid_chk, p_chk, 0, st, strategy=self.gacha_strat)
            self.assertLess(ev_gc, ev_tr - 15.0, msg=f"cid={cid_chk}: gacha={ev_gc} vs train={ev_tr}")

        # 5) state_id=344 永久锁训存在时，#10143 意识猛增(7天)覆盖永久锁获得正向解封收益，#104 不重复扣惩罚
        st_lock = copy.deepcopy(st)
        st_lock["exp_round"] = 13
        st_lock["round"] = 10
        ev_10143_clean, _, _ = ev.calc_gashapon_dynamic_ev(10143, 100, 0, st_lock, strategy=self.train_strat)
        ev_104_clean, _, _ = ev.calc_gashapon_dynamic_ev(104, 100, 0, st_lock, strategy=self.train_strat)

        st_lock["active_states"] = {344}
        st_lock["state_rounds"] = {344: 999}
        ev_10143_ow, tag_10143_ow, _ = ev.calc_gashapon_dynamic_ev(10143, 100, 0, st_lock, strategy=self.train_strat)
        ev_104_dup, tag_104_dup, _ = ev.calc_gashapon_dynamic_ev(104, 100, 0, st_lock, strategy=self.train_strat)
        self.assertIn("顶永久锁", tag_10143_ow)
        self.assertGreater(ev_10143_ow, ev_10143_clean + 20.0)
        self.assertIn("已锁无新增负", tag_104_dup)
        self.assertGreater(ev_104_dup, ev_104_clean + 20.0)

        # 6) 升级包在 Lv4 封顶防二次虚高：Lv1(升3级) > Lv4(封顶只升1级) > Lv5(0级)
        st_lv1 = copy.deepcopy(st)
        st_lv1["focus_levels"] = {k: 1 for k in range(1, 7)}
        st_lv1["gashapon_list"] = [{"idx": 1, "cfg_id": 50, "price": 80, "mates": 0}]
        st_lv4 = copy.deepcopy(st)
        st_lv4["focus_levels"] = {1: 1, 2: 1, 3: 1, 4: 1, 5: 4, 6: 1}
        st_lv4["gashapon_list"] = [{"idx": 1, "cfg_id": 50, "price": 80, "mates": 0}]
        st_lv5 = copy.deepcopy(st)
        st_lv5["focus_levels"] = {1: 1, 2: 1, 3: 1, 4: 1, 5: 5, 6: 1}
        st_lv5["gashapon_list"] = [{"idx": 1, "cfg_id": 50, "price": 80, "mates": 0}]
        wk_lv1 = ev.evaluate_weekend_and_shop(st_lv1, self.gacha_strat)
        wk_lv4 = ev.evaluate_weekend_and_shop(st_lv4, self.gacha_strat)
        wk_lv5 = ev.evaluate_weekend_and_shop(st_lv5, self.gacha_strat)
        ev_lv1 = wk_lv1["scored_gashapon"][0]["ev"]
        ev_lv4 = wk_lv4["scored_gashapon"][0]["ev"]
        ev_lv5 = wk_lv5["scored_gashapon"][0]["ev"]
        self.assertGreater(ev_lv1, ev_lv4 + 18.0)
        self.assertGreater(ev_lv4, ev_lv5 + 5.0)
        self.assertLess(ev_lv4 - ev_lv5, 25.0)

        # 7) #98 延迟满足+ 属状态蛋(state_id=448)，高倍率扭蛋队下不吃千圣/先斗倍率虚高
        st_s98 = copy.deepcopy(st)
        st_s98["main_char_id"] = 1033
        st_s98["teammate_char_ids"] = [1033, 1021, 1032, 1029, 1036]
        st_s98["char_talents"] = {
            1021: {102101: 7, 10212: 1},
            1032: {103201: 7, 10322: 1},
            1033: {103301: 7, 10332: 1},
            1029: {102901: 7, 10292: 1},
            1036: {10361: 1, 10362: 1},
        }
        st_s98["gashapon_list"] = [
            {"idx": 1, "cfg_id": 98, "price": 100, "mates": 0},
            {"idx": 2, "cfg_id": 113, "price": 120, "mates": 0},
            {"idx": 3, "cfg_id": 10151, "price": 100, "mates": 0},
        ]
        wk_s98 = ev.evaluate_weekend_and_shop(st_s98, self.gacha_strat)
        by_cid = {g["cfg_id"]: g for g in wk_s98["scored_gashapon"]}
        self.assertLess(by_cid[98]["ev"], 160.0)
        self.assertGreater(by_cid[113]["ev"], by_cid[98]["ev"] + 80.0)
        self.assertGreater(by_cid[10151]["net_ev"], by_cid[98]["net_ev"] + 80.0)

    def test_issue23_dec12_waka2_10151_nogami_save_work_and_blue_value(self) -> None:
        """Issue #23 (2026-12-12) 专项回归：2★和歌 #10151 登顶+连抽即时入账、无零用钱蛋周末留钱给野上、免耗体蓝蛋反超紫蛋与状态蛋。"""
        talents_full = {
            1037: {103701: 6, 10371: 1, 10372: 1},
            1036: {103601: 6, 10361: 1, 10362: 1},
            1029: {102901: 6, 10291: 1, 10292: 1},
            1021: {102101: 6, 10212: 1},
            1032: {103201: 6, 10322: 1},
        }
        base_st = sm.make_initial_state()
        base_st["main_char_id"] = 1037
        base_st["teammate_char_ids"] = [1036, 1029, 1021, 1032]
        base_st["char_talents"] = talents_full
        base_st["round_type"] = 2
        base_st["weekend_day"] = 2
        base_st["exp_round"] = 14
        base_st["round"] = 10
        base_st["ps"] = 95
        base_st["ps_max"] = 130
        base_st["gold"] = 120
        base_st["props"] = {k: 450 for k in range(101, 107)}
        base_st["prop_max"] = {k: 1850 for k in range(101, 107)}
        base_st["weekend_selections"] = {
            17: {"sel_id": 17, "status": 1},
            6: {"sel_id": 6, "status": 1},
            19: {"sel_id": 19, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80, "status": 1},
            20: {"sel_id": 20, "ps_cost": -25, "base_gold": 110, "tips_gold": 30, "total_gold": 140, "status": 1},
            13: {"sel_id": 13, "status": 1},
            14: {"sel_id": 14, "status": 1},
        }

        # 1) 2★和歌下 W2 周日与连抽第 2 颗：#10151 净 EV 稳超 #82 与 #114，连抽吃满当场入账金且不被 #82 硬覆盖
        st_10151 = copy.deepcopy(base_st)
        st_10151["gashapon_list"] = [
            {"idx": 1, "cfg_id": 10151, "price": 90, "mates": 0},
            {"idx": 2, "cfg_id": 82, "price": 110, "mates": 0},
            {"idx": 3, "cfg_id": 114, "price": 110, "mates": 0},
        ]
        wk_sun = ev.evaluate_weekend_and_shop(st_10151, self.gacha_strat)
        self.assertEqual(wk_sun["best_act"], (6, 17))
        self.assertEqual(wk_sun["scored_gashapon"][0]["cfg_id"], 10151)
        by_c = {g["cfg_id"]: g for g in wk_sun["scored_gashapon"]}
        self.assertGreater(by_c[10151]["net_ev"], by_c[114]["net_ev"] + 150.0)
        self.assertGreater(by_c[10151]["net_ev"], by_c[82]["net_ev"] + 200.0)

        st_cont = copy.deepcopy(st_10151)
        st_cont["gasha_is_continue"] = True
        st_cont["gasha_select_cnt"] = 1
        wk_cont = ev.evaluate_weekend_and_shop(st_cont, self.gacha_strat)
        self.assertEqual(wk_cont["gasha_continue_action"], "buy")
        self.assertIn("得300金", wk_cont["best_compact"])
        by_cc = {g["cfg_id"]: g for g in wk_cont["scored_gashapon"]}
        # 当场入账金币解锁后续连抽，continue_net_ev 显著高于单卡 net_ev
        self.assertGreater(by_cc[10151]["continue_net_ev"], by_cc[10151]["net_ev"] + 60.0)
        # 2★和歌 W2 池内有买得起的 #10151 时严禁建议和歌占卜洗掉
        st_rf = copy.deepcopy(st_10151)
        st_rf["gashapon_list"][1] = {"idx": 2, "cfg_id": 4, "price": 50, "mates": 0}
        wk_rf = ev.evaluate_weekend_and_shop(st_rf, self.gacha_strat)
        self.assertFalse((wk_rf.get("waka_refresh_advice") or {}).get("recommend", False))

        # 2) 无零用钱蛋 + 带野上：W2 周六/周日 180 金遇普通池优先选打工留钱给野上；拿到 #60 (state:492) 后解除紧缺
        st_wk = copy.deepcopy(base_st)
        st_wk["exp_round"] = 13
        st_wk["weekend_day"] = 1
        st_wk["gold"] = 180
        st_wk["gashapon_list"] = [
            {"idx": 1, "cfg_id": 11, "price": 70, "mates": 0},
            {"idx": 2, "cfg_id": 5, "price": 50, "mates": 0},
            {"idx": 3, "cfg_id": 1, "price": 50, "mates": 0},
        ]
        wk_no_sat = ev.evaluate_weekend_and_shop(st_wk, self.gacha_strat)
        self.assertEqual(wk_no_sat["best_act"][0], 8)
        self.assertIn("留钱给野上", wk_no_sat["best_compact"])

        st_sun_no = copy.deepcopy(st_wk)
        st_sun_no["exp_round"] = 14
        st_sun_no["weekend_day"] = 2
        wk_sun_no = ev.evaluate_weekend_and_shop(st_sun_no, self.gacha_strat)
        self.assertEqual(wk_sun_no["best_act"][0], 8)
        self.assertIn("留钱给野上", wk_sun_no["best_compact"])

        # 已有 #60 周六+110金后，现金压力显著缓解，周末遇同池恢复正常扭蛋不再标「留钱给野上」
        st_sun_has = copy.deepcopy(st_sun_no)
        st_sun_has["active_states"] = {492}
        wk_sun_has = ev.evaluate_weekend_and_shop(st_sun_has, self.gacha_strat)
        self.assertEqual(wk_sun_has["best_act"], (6, 17))
        self.assertNotIn("留钱给野上", wk_sun_has["best_compact"])

        # 3) 免耗体蓝色专注 #1109 (45金) 反超普通紫蛋 #11 (70金) 与高价状态蛋 #98 (90金)，且 2★和歌区分蓝/紫 vs 金/彩升阶率
        prof = ev.calc_gacha_lineup_profile(st_wk, self.gacha_strat)
        self.assertLess(prof["waka_low_tier_mult"], prof["waka_gold_rainbow_mult"])
        st_blue = copy.deepcopy(st_wk)
        st_blue["gashapon_list"] = [
            {"idx": 1, "cfg_id": 1109, "price": 45, "mates": 0},
            {"idx": 2, "cfg_id": 11, "price": 70, "mates": 0},
            {"idx": 3, "cfg_id": 98, "price": 90, "mates": 0},
        ]
        wk_blue = ev.evaluate_weekend_and_shop(st_blue, self.gacha_strat)
        by_b = {g["cfg_id"]: g for g in wk_blue["scored_gashapon"]}
        self.assertGreater(by_b[1109]["net_ev"], by_b[11]["net_ev"] + 15.0)
        self.assertGreater(by_b[1109]["net_ev"], by_b[98]["net_ev"] + 15.0)

    def test_waka_group_refresh_count_and_ch6_w5_hold_for_w6(self) -> None:
        """致谢玩家伍樱：group_refresh_count=0 禁刷、无字段 W2/W3/W5 精确库存模拟、ch6 W5 留刷进 W6（ch5 零漂移）。"""
        st = sm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["season_id"] = 2
        st["main_char_id"] = 1045
        st["teammate_char_ids"] = [1021, 1029, 1037, 1036]
        st["char_talents"] = {
            1036: {103601: 7, 10361: 1, 10362: 1},
            1029: {102901: 7, 10291: 1, 10292: 1},
            1021: {102101: 7, 10212: 1},
            1037: {103701: 7, 10371: 1, 10372: 1},
        }
        st["round_type"] = 2
        st["weekend_day"] = 2
        st["ps"] = 120
        st["ps_max"] = 130
        st["gold"] = 450
        st["gasha_ppa"] = {1: 40, 2: 40, 3: 40, 4: 40}
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 30004, "price": 50, "mates": 0},
            {"idx": 2, "cfg_id": 30005, "price": 50, "mates": 0},
            {"idx": 3, "cfg_id": 30006, "price": 50, "mates": 0},
        ]

        # 1) 服务端权威 group_refresh_count=0（R20/R21/R28）-> 必须返回 None 严禁催刷
        for er in (20, 21, 28):
            st_zero = copy.deepcopy(st)
            st_zero["exp_round"] = er
            st_zero["gasha_group_refresh_cnt"] = 0
            wk = ev.evaluate_weekend_and_shop(st_zero, self.gacha_strat)
            self.assertIsNone(wk.get("waka_refresh_advice"), f"R{er} group_refresh_count=0 不得催刷")

        # 2) 无 group_refresh_count（旧日志/单测桩）：W2/W3 用完后，R20/R21/R28 库存为 0 均返回 None，W5 补发后才可用
        for er in (20, 21, 28):
            st_sim = copy.deepcopy(st)
            st_sim["exp_round"] = er
            st_sim["gasha_group_refresh_cnt"] = None
            st_sim["waka_refresh_used_weeks"] = {2, 3}
            wk = ev.evaluate_weekend_and_shop(st_sim, self.gacha_strat)
            self.assertIsNone(wk.get("waka_refresh_advice"), f"R{er} W2/W3已用完库存归零不得催刷")

        # 3) 雪原 ch6 W5 (R35) 抬高门槛（85/95 EV），引导留至 W6 爆发；老 ch5 W5 维持原阈值 12/22 零漂移
        st_w5_ch6 = copy.deepcopy(st)
        st_w5_ch6["exp_round"] = 35
        st_w5_ch6["gasha_group_refresh_cnt"] = 1
        wk_w5_ch6 = ev.evaluate_weekend_and_shop(st_w5_ch6, self.gacha_strat)
        adv_w5_ch6 = wk_w5_ch6.get("waka_refresh_advice")
        self.assertIsNotNone(adv_w5_ch6)
        self.assertEqual(adv_w5_ch6["threshold"], 85.0)
        self.assertFalse(adv_w5_ch6["recommend"])
        self.assertIn("W6", adv_w5_ch6["urgency"])

        st_w5_ch5 = copy.deepcopy(st_w5_ch6)
        st_w5_ch5["chapter_cfg_id"] = 5
        st_w5_ch5["season_id"] = 1
        st_w5_ch5["gashapon_list"] = [
            {"idx": 1, "cfg_id": 4, "price": 50, "mates": 0},
            {"idx": 2, "cfg_id": 5, "price": 50, "mates": 0},
            {"idx": 3, "cfg_id": 6, "price": 50, "mates": 0},
        ]
        wk_w5_ch5 = ev.evaluate_weekend_and_shop(st_w5_ch5, self.gacha_strat)
        adv_w5_ch5 = wk_w5_ch5.get("waka_refresh_advice")
        self.assertIsNotNone(adv_w5_ch5)
        self.assertEqual(adv_w5_ch5["threshold"], 12.0)


if __name__ == "__main__":
    unittest.main()
