#!/usr/bin/env python3
"""Issue #23 专项回归测试：野上泷平日额外出行 + 扭蛋流连抽实时扫描与权重解析。"""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

import edu_state_machine as sm  # noqa: E402
import ev_engine as ev  # noqa: E402
import hud_badges  # noqa: E402
import live_coach as lc  # noqa: E402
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


def _make_dummy_train_cmds(gain_val: int = 18) -> list[dict]:
    cmds = []
    for idx in range(1, 7):
        stat_id = 100 + idx
        cmds.append({
            "idx": idx,
            "cmd_idx": idx,
            "ps": 12 if idx == 6 else -20,
            "pt": 15,
            "fail_rate": 0,
            "is_manager": False,
            "gains": {stat_id: gain_val},
            "total_stat_gain": gain_val,
            "sup_cards": [],
            "sup_count": 0,
            "mate_ids": [],
            "mate_count": 0,
            "gold_count": 0,
            "rainbow_count": 0,
            "white_count": 0,
        })
    return cmds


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

        # 4. 退回平日主界面（ycjm01）时，compact_card 与贴身角标均应醒目提示野上外出更优
        hud = _DummyHud()
        hud.render_turn(st, scored_tr, "", weekday_outing_wk=wk_open)
        self.assertIn("野上额外出行更优", hud._tip)
        specs_01, trough_01 = hud_badges.build_badges_for_mode(
            "ycjm01",
            st,
            last_turn_scored=scored_tr,
            last_wk_adv=wk_open,
            hud_config=hud._hud_config,
        )
        self.assertIn("野上外出更优", trough_01)
        self.assertTrue(any(sp.get("style") == "warn" and "野上外出更优" in sp.get("right", "") for sp in specs_01))


if __name__ == "__main__":
    unittest.main()
