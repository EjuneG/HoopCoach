#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_blizzard_parser_sm.py — 新赛季「雪原越冬合训 (blizzard)」刀 1 解析层与状态机单测

全部使用精简脱敏 fixture 片段，覆盖：
1. edu_log_parser.parse_train_cmd_block（老剧本 ch5 9 字段 + 雪原 ch6/ch7 14 字段 + common_effect_list）
2. 顶层 2 空格缩进 chapter_cfg_id / season_id 防嵌套 8 空格污染
3. 温度、_RE_ACTIVE_STATE 常驻温度态 (round_num = -1) 与省略 operating_status 的开局态
4. 建筑双路追踪 (building_data + sc_upgrade_building + states 99102xx/99103xx/99104xx)
5. 雪灯祭双路追踪 (witch_data + sc_refresh_witch_burst + 9903300) 与暴风雪 blizzard_data 跨回合清空
6. currency_list 增量合并防 21/22/23 建筑材料闪零（空刷新 / 买道具局部包 / 真实耗尽归 0）
7. 薪火之灯 11010 星级/突破/熟度追踪 与 whistle_awake_level 归零零漂移守卫
8. 买 5 送 0 元 31222、岚山补货 item_restock_tbl、商店原价 orig_price 保留、三系 PPA、实时 work_data 底薪、雪原强化树 total_lv
9. 多行 SetActiveScene (drb_yc001/drb_yc002_01..04/drb_wq001 + _s_set_isOn)、周末新建筑 9/10/11/12、全部雪原 HUD 视图模式与常驻侧边栏零遮挡红线
10. 外围同步：log_mirror、clone_state_snapshot 深拷贝隔离
"""

from __future__ import annotations

import os
import sys
import unittest

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import edu_log_parser as elp  # noqa: E402
import edu_state_machine as esm  # noqa: E402
from log_mirror import LiveLogMirror  # noqa: E402


def _make_blizzard_train_block(*, with_lamp: bool = True, with_common_eff: bool = False) -> str:
    ce_line = (
        "    common_effect_list = { {effect_unique_id = 1285329093838073}, {effect_unique_id = 1285329093838081} },\n"
        if with_common_eff
        else ""
    )
    items = []
    for idx in range(1, 7):
        s_main = 100 + idx
        s_sub = 101 + (idx % 6)
        if idx == 4 and with_lamp:
            items.append(
                "      [4] = {\n"
                "        before_bonus_property_tbl = { {key = 102,value = 12}, {key = 104,value = 20} },\n"
                "        before_burst_property_tbl = { {key = 102,value = -6}, {key = 104,value = -10} },\n"
                "        clone_supactor_tbl = { {key = 90001,value = 1} },\n"
                "        company_supactor_tbl = { {key = 1296873964989537,value = 0}, {key = 1011550707731659,value = 2} },\n"
                "        company_teammate_tbl = {\n"
                "          [1013] = {\n"
                "            add_property_tbl = { {key = 104,value = 4} },\n"
                "            teammate_id = 1013\n"
                "          }\n"
                "        },\n"
                "        currency_tbl = { {key = 21,value = 14} },\n"
                "        extra_train_player_type = 2,\n"
                "        fail_rate = 13,\n"
                "        idx = 4,\n"
                "        npc_currency_tbl = { {key = 21,value = 3}, {key = 23,value = 10} },\n"
                "        preview_temperature = 8,\n"
                "        ps = -23,\n"
                "        pt = 5,\n"
                "        train_type = 4\n"
                "      }"
            )
        else:
            items.append(
                f"      [{idx}] = {{\n"
                f"        before_bonus_property_tbl = {{ {{key = {s_sub},value = 8}}, {{key = {s_main},value = 15}} }},\n"
                f"        before_burst_property_tbl = {{ {{key = {s_sub},value = -4}}, {{key = {s_main},value = -7}} }},\n"
                f"        clone_supactor_tbl = {{}},\n"
                f"        company_supactor_tbl = {{}},\n"
                f"        company_teammate_tbl = {{}},\n"
                f"        currency_tbl = {{ {{key = 23,value = 12}} }},\n"
                f"        extra_train_player_type = 0,\n"
                f"        fail_rate = 0,\n"
                f"        idx = {idx},\n"
                f"        npc_currency_tbl = {{}},\n"
                f"        preview_temperature = {5 if idx == 2 else 0},\n"
                f"        ps = -18,\n"
                f"        pt = 0,\n"
                f"        train_type = {idx}\n"
                f"      }}"
            )
    return (
        "[EDU_MODEL] 更新育成数据    {\n"
        "  experience_round = 3,\n"
        "  round_type = 1,\n"
        "  train_data = {\n"
        f"{ce_line}"
        "    train_cmds = {\n"
        + ",\n".join(items)
        + "\n    }\n"
        "  }\n"
        "}\n"
    )


class TestBlizzardParserAndStateMachine(unittest.TestCase):
    def test_parse_train_cmd_block_ch5_and_blizzard_14_fields(self):
        # 1) 老剧本 ch5 9 字段（含 is_edu_manager）
        ch5_blk = (
            "[EDU_MODEL] 更新育成数据 {\n"
            "  train_cmds = {\n"
            "    [1] = {before_bonus_property_tbl = { {key = 101,value = 20}, {key = 105,value = 8} }, "
            "company_supactor_tbl = { {key = 5001,value = 1}, {key = 5002,value = 2} }, "
            "company_teammate_tbl = { [1013] = {add_property_tbl = { {key = 101,value = 4} }, teammate_id = 1013} }, "
            "fail_rate = 5, idx = 1, is_edu_manager = true, ps = -20, pt = 10, train_type = 1}\n"
            "  }\n"
            "}\n"
        )
        c5 = elp.parse_train_cmd_block(ch5_blk)
        self.assertEqual(len(c5), 1)
        item = c5[0]
        self.assertEqual(item["idx"], 1)
        self.assertEqual(item["train_type"], 1)
        self.assertEqual(item["gains"], {101: 24, 105: 8})
        self.assertEqual(item["before_bonus_gains"], {101: 20, 105: 8})
        self.assertEqual(item["before_burst_gains"], {})
        self.assertEqual(item["total_stat_gain"], 32)
        self.assertEqual(item["mate_extra_gains"], 4)
        self.assertTrue(item["is_manager"])
        self.assertEqual(item["gold_count"], 1)
        self.assertEqual(item["rainbow_count"], 1)
        self.assertEqual(item["preview_temperature"], 0)
        self.assertEqual(item["currency_tbl"], {})
        self.assertEqual(item["npc_currency_tbl"], {})
        self.assertEqual(item["extra_train_player_type"], 0)
        self.assertFalse(item["has_xiaodeng"])
        self.assertEqual(item["clone_sup_cards"], [])

        # 2) 新赛季雪原 14 字段（无 is_edu_manager，含负向 before_burst、小灯同框、npc_currency_tbl、preview_temperature）
        bz_blk = _make_blizzard_train_block(with_lamp=True, with_common_eff=True)
        cmds = elp.parse_train_cmd_block(bz_blk)
        self.assertEqual(len(cmds), 6)
        c4 = next(c for c in cmds if c["idx"] == 4)
        self.assertFalse(c4["is_manager"])
        self.assertEqual(c4["before_bonus_gains"], {102: 12, 104: 20})
        self.assertEqual(c4["before_burst_gains"], {102: -6, 104: -10})
        # gains = (12-6) + (20-10+4) = {102: 6, 104: 14}
        self.assertEqual(c4["gains"], {102: 6, 104: 14})
        self.assertEqual(c4["total_stat_gain"], 20)
        self.assertEqual(c4["mate_extra_gains"], 4)
        self.assertEqual(c4["currency_tbl"], {21: 14})
        self.assertEqual(c4["npc_currency_tbl"], {21: 3, 23: 10})
        self.assertEqual(c4["preview_temperature"], 8)
        self.assertEqual(c4["extra_train_player_type"], 2)
        self.assertTrue(c4["has_xiaodeng"])
        self.assertEqual(c4["fail_rate"], 13)
        self.assertEqual(c4["clone_sup_cards"], [{"card_id": 90001, "val": 1}])
        self.assertEqual(
            elp.parse_train_common_effects(bz_blk),
            [1285329093838073, 1285329093838081],
        )

        # 状态机同步 train_common_effects 且下一包无 common_effect_list 时自动清空防残留
        st = esm.make_initial_state()
        esm.update_state_from_token(st, bz_blk)
        self.assertEqual(st["train_common_effects"], [1285329093838073, 1285329093838081])
        esm.update_state_from_token(st, _make_blizzard_train_block(with_lamp=False, with_common_eff=False))
        self.assertEqual(st["train_common_effects"], [])

    def test_top_level_chapter_and_season_anti_contamination(self):
        st = esm.make_initial_state()
        self.assertEqual(st["chapter_cfg_id"], 5)
        self.assertEqual(st["season_id"], 1)
        self.assertFalse(esm.is_blizzard_chapter(st))

        # 嵌套 8 空格的 edu_note_list 夹带 chapter_cfg_id = 5 / season_id = 1，严禁污染顶层 2 空格 ch7 / season 2
        tok_ch7 = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  chapter_cfg_id = 7,\n"
            "  edu_note_list = {\n"
            "    [1] = {\n"
            "      note_data = {\n"
            "        chapter_cfg_id = 5,\n"
            "        season_id = 1\n"
            "      }\n"
            "    }\n"
            "  },\n"
            "  experience_round = 1,\n"
            "  season_id = 2,\n"
            "  temperature_data = {change_temperature = 0,temperature = -33}\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_ch7)
        self.assertEqual(st["chapter_cfg_id"], 7)
        self.assertEqual(st["season_id"], 2)
        self.assertTrue(esm.is_blizzard_chapter(st))
        self.assertEqual(st["temperature"], -33)

        # 后续增量包仅含嵌套 8 空格 chapter_cfg_id = 5 时，绝不覆盖顶层 chapter_cfg_id = 7
        tok_nested_only = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  borrow_note_info = {\n"
            "    note_data = {\n"
            "      note_data = {\n"
            "        chapter_cfg_id = 5,\n"
            "        season_id = 1\n"
            "      }\n"
            "    }\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_nested_only)
        self.assertEqual(st["chapter_cfg_id"], 7)
        self.assertEqual(st["season_id"], 2)

    def test_temperature_permanent_negative_round_states(self):
        st = esm.make_initial_state()
        # 开局快照省略 operating_status，且 round_num = -1
        tok_open = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  chapter_cfg_id = 6,\n"
            "  season_id = 2,\n"
            "  states = {\n"
            "    [1] = {round_num = -1,state_id = 9903400}\n"
            "  },\n"
            "  temperature_data = {change_temperature = 0,temperature = -35}\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_open)
        self.assertIn(9903400, st["active_states"])
        self.assertEqual(st["state_rounds"][9903400], -1)
        self.assertEqual(st["temperature"], -35)
        self.assertEqual(st["temperature_tier"], "extreme_cold")

        # 升温切换至严寒 9903414 (round_num = -1)
        tok_warm = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  states = {\n"
            "    [1] = {operating_status = 2,round_num = 0,state_id = 9903400},\n"
            "    [2] = {operating_status = 1,round_num = -1,state_id = 9903414}\n"
            "  },\n"
            "  temperature_data = {change_temperature = 6,temperature = -29}\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_warm)
        self.assertNotIn(9903400, st["active_states"])
        self.assertIn(9903414, st["active_states"])
        self.assertEqual(st["temperature"], -29)
        self.assertEqual(st["temperature_change"], 6)
        self.assertEqual(st["temperature_tier"], "severe_cold")

        # 继续升温至 -20°C 寒冷 9903421
        tok_cold = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  states = {\n"
            "    [1] = {operating_status = 2,round_num = 0,state_id = 9903414},\n"
            "    [2] = {operating_status = 1,round_num = -1,state_id = 9903421}\n"
            "  },\n"
            "  temperature_data = {change_temperature = 9,temperature = -20}\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_cold)
        self.assertNotIn(9903414, st["active_states"])
        self.assertIn(9903421, st["active_states"])
        self.assertEqual(st["temperature_tier"], "cold")

    def test_building_and_witch_dual_path_and_blizzard_data_cleanup(self):
        st = esm.make_initial_state()
        tok_init = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  chapter_cfg_id = 6,\n"
            "  season_id = 2,\n"
            "  experience_round = 1,\n"
            "  building_data = {\n"
            "    building_consume_tbl = {},\n"
            "    building_level_tbl = {\n"
            "      [1] = {key = 1,value = 0},\n"
            "      [2] = {key = 2,value = 0},\n"
            "      [3] = {key = 3,value = 0},\n"
            "      [4] = {key = 4,value = 0} },\n"
            "    max_building_level_tbl = {\n"
            "      [1] = {key = 1,value = 15},\n"
            "      [2] = {key = 2,value = 12},\n"
            "      [3] = {key = 3,value = 12},\n"
            "      [4] = {key = 4,value = 12} },\n"
            "    weekdays_activity_material_list = {}\n"
            "  },\n"
            "  witch_data = {\n"
            "    burst_round_tbl = {},\n"
            "    is_burst = false\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_init)
        self.assertEqual(st["building_max_levels"], {1: 15, 2: 12, 3: 12, 4: 12})
        self.assertEqual(st["building_levels_by_mat"], {21: 0, 22: 0, 23: 0})
        self.assertEqual(st["building_consume_tbl"], {})

        # 实机高强化嵌套 building_consume_tbl（按 build_id 独立存储目标等级->耗材，互不覆盖）
        tok_consume = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  building_data = {\n"
            "    building_consume_tbl = {\n"
            "      [2] = {\n"
            "        build_id = 2,\n"
            "        level_consume_tbl = {\n"
            "          [1] = {key = 6,value = 30},\n"
            "          [2] = {key = 7,value = 38},\n"
            "          [3] = {key = 8,value = 46} }\n"
            "      },\n"
            "      [4] = {\n"
            "        build_id = 4,\n"
            "        level_consume_tbl = {\n"
            "          [1] = {key = 6,value = 28},\n"
            "          [2] = {key = 7,value = 36} }\n"
            "      }\n"
            "    }\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_consume)
        self.assertEqual(st["building_consume_tbl"], {2: {6: 30, 7: 38, 8: 46}, 4: {6: 28, 7: 36}})
        snap = esm.clone_state_snapshot(st)
        snap["building_consume_tbl"][2][6] = 999
        self.assertEqual(st["building_consume_tbl"][2][6], 30)

        # 路径 1：dispatch: education.sc_upgrade_building 多行推送
        upgrade_lines = (
            "[12-24 14:40:00]:[INFO]    [NETWORK]    dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 2,\n"
            "  build_level = 3,\n"
            "  effect_result_list = {...}\n"
            "}\n"
            "[12-24 14:40:01]:[INFO]    [NETWORK]    dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 1,\n"
            "  build_level = 1\n"
            "}\n"
        )
        esm.replay_ui_state_from_text(st, upgrade_lines)
        self.assertEqual(st["building_levels"][2], 3)
        self.assertEqual(st["building_levels_by_mat"][23], 3)
        self.assertEqual(st["building_total_level"], 1)

        # 路径 2：states 中 99103xx (餐车) / 99104xx (营舍) 兜底同步
        tok_st_bldg = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  states = {\n"
            "    [1] = {operating_status = 1,round_num = 999,state_id = 9910302},\n"
            "    [2] = {operating_status = 1,round_num = 999,state_id = 9910404}\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_st_bldg)
        self.assertEqual(st["building_levels_by_mat"], {21: 4, 22: 2, 23: 3})
        self.assertEqual(st["building_levels"][3], 2)
        self.assertEqual(st["building_levels"][4], 4)

        # 雪灯祭双路：sc_refresh_witch_burst + state_id=9903300
        esm.replay_ui_state_from_text(
            st,
            "dispatch:    education.sc_refresh_witch_burst    {\n  burst_round_tbl = {...},\n  is_burst = true\n}\n",
        )
        self.assertTrue(st["witch_burst"])
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  states = { {operating_status = 1,round_num = 7,state_id = 9903300} }\n}\n",
        )
        self.assertTrue(st["witch_burst"])
        self.assertEqual(st["witch_burst_left_rounds"], 7)

        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  states = { {operating_status = 2,round_num = 0,state_id = 9903300} }\n}\n",
        )
        self.assertFalse(st["witch_burst"])
        self.assertEqual(st["witch_burst_left_rounds"], 0)

        # 暴风雪 blizzard_data 在 R8 解析，跨入 R9 自动清空
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  experience_round = 8,\n  blizzard_data = {\n    auto_select = true,\n    option_list = { {great_rate = 0,index = 2,suc_rate = 100} }\n  }\n}\n",
        )
        self.assertTrue(st["blizzard_data"]["auto_select"])
        self.assertEqual(st["blizzard_data"]["option_list"], [{"index": 2, "suc_rate": 100, "great_rate": 0}])
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {\n  experience_round = 9\n}\n")
        self.assertEqual(st["blizzard_data"]["option_list"], [])

    def test_currency_list_incremental_merge_zero_flash_zero(self):
        st = esm.make_initial_state()
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  currency_list = {\n    [1] = {key = 1,value = 180},\n    [2] = {key = 21,value = 12},\n    [3] = {key = 22,value = 15},\n    [4] = {key = 23,value = 18} }\n}\n",
        )
        self.assertEqual(st["gold"], 180)
        self.assertEqual(st["building_materials"], {21: 12, 22: 15, 23: 18})

        # 1) sc_refresh_education 空刷新包：绝不把 21/22/23 闪零
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {\n  currency_list = {}\n}\n")
        self.assertEqual(st["building_materials"], {21: 12, 22: 15, 23: 18})
        self.assertEqual(st["gold"], 180)

        # 2) cs_buy_edu_item 仅下发 key=1 局部包：更新金币但不闪零 21/22/23
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {\n  currency_list = { {key = 1,value = 120} }\n}\n")
        self.assertEqual(st["gold"], 120)
        self.assertEqual(st["building_materials"], {21: 12, 22: 15, 23: 18})

        # 3) 仅含 key=23 的局部包：不清空金币与 21/22
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {\n  currency_list = { {key = 23,value = 25} }\n}\n")
        self.assertEqual(st["gold"], 120)
        self.assertEqual(st["building_materials"], {21: 12, 22: 15, 23: 25})

        # 4) 建筑升级真实耗尽 23 归 0（显式下发 value = 0）：正常更新为 0
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  currency_list = { {key = 21,value = 12}, {key = 22,value = 15}, {key = 23,value = 0} }\n}\n",
        )
        self.assertEqual(st["building_materials"], {21: 12, 22: 15, 23: 0})

    def test_lamp_11010_and_whistle_default_zero_drift_guard(self):
        # 1) 老剧本 ch5 默认状态 + 2 张精简器材（无 11004）：保持 whistle=3/4 零漂移
        st_ch5 = esm.make_initial_state()
        self.assertEqual((st_ch5["whistle_awake_level"], st_ch5["whistle_break_level"]), (3, 4))
        esm.update_state_from_token(
            st_ch5,
            "[EDU_MODEL] 更新育成数据 {\n  supactor_dict = {\n"
            "    [1] = {awake_level = 1,break_level = 4,card_id = 5001,cfg_id = 16001,trammel = 40},\n"
            "    [2] = {awake_level = 1,break_level = 4,card_id = 5002,cfg_id = 16002,trammel = 40}\n"
            "  }\n}\n",
        )
        self.assertEqual((st_ch5["whistle_awake_level"], st_ch5["whistle_break_level"]), (3, 4))

        # 2) 雪原 ch7 开局完整 supactor_dict 携带 11010 薪火之灯、无 11004：口哨归 0，薪火之灯完整入态
        st_bz = esm.make_initial_state()
        tok_sup = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  chapter_cfg_id = 7,\n"
            "  season_id = 2,\n"
            "  supactor_borrow_info = {\n"
            "    supactor_data = {\n"
            "      awake_level = 3,\n"
            "      break_level = 4,\n"
            "      card_id = 1296873964989537,\n"
            "      cfg_id = 11010\n"
            "    }\n"
            "  },\n"
            "  supactor_dict = {\n"
            "    [549755821423885] = {awake_level = 0,break_level = 4,card_id = 549755821423885,cfg_id = 34002,trammel = 20},\n"
            "    [590437750323791] = {awake_level = 2,break_level = 4,card_id = 590437750323791,cfg_id = 13003,trammel = 25},\n"
            "    [1296873964989537] = {awake_level = 3,break_level = 4,card_id = 1296873964989537,cfg_id = 11010,trammel = 0}\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st_bz, tok_sup)
        self.assertEqual(st_bz["whistle_awake_level"], 0)
        self.assertEqual(st_bz["whistle_break_level"], 0)
        self.assertTrue(st_bz["has_lamp"])
        self.assertEqual(st_bz["lamp_card_id"], 1296873964989537)
        self.assertEqual(st_bz["lamp_awake_level"], 3)
        self.assertEqual(st_bz["lamp_break_level"], 4)
        self.assertEqual(st_bz["lamp_trammel"], 0)

        # 增量 trammel 更新
        esm.update_state_from_token(
            st_bz,
            "[EDU_MODEL] 更新育成数据 {\n  supactor_dict = { [1296873964989537] = {card_id = 1296873964989537,trammel = 72} }\n}\n",
        )
        self.assertEqual(st_bz["lamp_trammel"], 72)
        self.assertEqual(st_bz["supactor_trammel"][11010], 72)

    def test_store_ppa_restock_orig_price_buy5_work_salaries_and_enhance(self):
        st = esm.make_initial_state()
        tok_shop_wk = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  chapter_cfg_id = 6,\n"
            "  season_id = 2,\n"
            "  normal_store_buy_cnt = 4,\n"
            "  edu_store_info = {\n"
            "    cur_buy_cnt = 3,\n"
            "    edu_store_open_status = true,\n"
            "    item_restock_tbl = { {key = 31073,value = 1}, {key = 31077,value = 2} },\n"
            "    items_data = {\n"
            "      [1] = {currency_tbl = {},edu_item_id = 31202,edu_item_num = 1,edu_item_price = { {key = 1,value = 150} },frozen = false,restock_item_effect_percent = 0},\n"
            "      [2] = {currency_tbl = {},edu_item_id = 31099,edu_item_num = 1,edu_item_price = { {key = 1,value = 0} },origin_price = { {key = 1,value = 30} },frozen = false,restock_item_effect_percent = 25}\n"
            "    },\n"
            "    property_percent_add = { {key = 2,value = 20}, {key = 3,value = 15} }\n"
            "  },\n"
            "  building_selection_list = {\n"
            "    [1] = {selection_consume_ps = 0,selection_id = 102,selection_status = 1,work_data = {all_work_currency = {},work_tips = {}}},\n"
            "    [2] = {selection_consume_ps = 0,selection_id = 104,selection_status = 1,work_data = {all_work_currency = { {key = 1,value = 80} },work_cnt = 1,work_level = 1,work_tips = { {key = 1,value = 20} }}},\n"
            "    [3] = {selection_consume_ps = -25,selection_id = 105,selection_status = 1,work_data = {all_work_currency = { {key = 1,value = 130} },work_cnt = 0,work_level = 1,work_tips = { {key = 1,value = 30} }}}\n"
            "  },\n"
            "  edu_mini_game_data = {\n"
            "    edu_mini_games_state_data = {\n"
            "      games_list = { {game_cfg_id = 3,price = { {key = 1,value = 100} },teammate_data_list = {}} }\n"
            "    },\n"
            "    property_percent_add = { {key = 1,value = 35}, {key = 2,value = 35}, {key = 3,value = 25}, {key = 4,value = 25} }\n"
            "  },\n"
            "  edu_team_building_data = {\n"
            "    edu_team_building_state_data = {\n"
            "      team_building_list = { {price = { {key = 1,value = 50} },team_building_cfg_id = 30020,teammate_data_list = {}} }\n"
            "    },\n"
            "    property_percent_add = { {key = 1,value = 55}, {key = 2,value = 55}, {key = 3,value = 45}, {key = 4,value = 45} }\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_shop_wk)
        self.assertEqual(st["normal_store_buy_cnt"], 4)
        self.assertEqual(st["store_cur_buy_cnt"], 3)
        self.assertEqual(st["item_restock_tbl"], {31073: 1, 31077: 2})
        self.assertEqual(st["last_store_buy_item_id"], 31077)
        self.assertEqual(st["store_ppa"], {2: 20, 3: 15})
        self.assertEqual(st["gasha_ppa"], {1: 55, 2: 55, 3: 45, 4: 45})
        self.assertEqual(st["minigame_ppa"], {1: 35, 2: 35, 3: 25, 4: 25})
        by_id = {x["id"]: x for x in st["store_items"]}
        self.assertIsNone(by_id[31202]["orig_price"])
        self.assertEqual(by_id[31099]["price"], 0)
        self.assertEqual(by_id[31099]["orig_price"], 30)
        self.assertEqual(by_id[31099]["restock_effect_pct"], 25)
        self.assertEqual(st["work_base_salaries"][104]["base_gold"], 80)
        self.assertEqual(st["work_base_salaries"][105]["base_gold"], 130)
        self.assertEqual(st["work_base_salaries"][105]["ps_cost"], -25)

        # 买 5 送 0 元 31222 经 add_store_item_list 即时入货架
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  normal_store_buy_cnt = 5,\n  add_store_item_list = { {currency_tbl = {},edu_item_id = 31222,edu_item_num = 1,edu_item_price = { {key = 1,value = 0} },frozen = false,restock_item_effect_percent = 0} }\n}\n",
        )
        self.assertEqual(st["normal_store_buy_cnt"], 5)
        self.assertIn(31222, [x["id"] for x in st["store_items"]])

        # 雪原强化树升级协议回包
        esm.replay_ui_state_from_text(
            st,
            "dispatch:    edu_enhance.cs_edu_season_enhance_lv_up    {\n"
            "  choice_cfg_id = 32,\n"
            "  choice_lv = 10,\n"
            "  group_id = 5,\n"
            "  total_lv = 29\n"
            "}\n",
        )
        self.assertEqual(st["season_enhance_total_lv"], 29)
        self.assertEqual(st["season_enhance_choices"][32], 10)

    def test_multiline_scene_onsen_toggle_weekend_buildings_and_hud_views(self):
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 7
        st["edu_state_id"] = 1

        # 1) 多行 SetActiveScene 切 drb_yc001_Pack + 开主训练视图 + 开常驻侧边栏（红线：严禁遮挡！）
        esm.replay_ui_state_from_text(
            st,
            "[12-24 14:06:53]:[INFO][SceneMgr]SetActiveScene:    {\n"
            '  asset_path = "Assets/ArtResources/AssetBundleRes/Scene/drb_yc001_Pack.unity",\n'
            '  scene_name = "drb_yc001_Pack",\n'
            "}\n"
            "[UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_train_view\n"
            "[UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_basecamp_entry_sidebar\n",
        )
        self.assertEqual(st["ycjm_scene"], "ycjm01")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "ycjm01")
        self.assertNotIn("edu_chapter_blizzard_basecamp_entry_sidebar", esm.OCCLUDING_UI_VIEW_SUFFIXES)

        # 2) 二级训练场景 drb_yc002_03_Pack -> ycjm02
        esm.replay_ui_state_from_text(
            st,
            "[12-24 14:17:06]:[INFO][SceneMgr]SetActiveScene:    {\n"
            '  scene_name = "drb_yc002_03_Pack",\n'
            "}\n",
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "ycjm02")

        # 3) 温泉单场景 drb_wq001_Pack + Toggle _s_set_isOn -> ycjm02
        esm.replay_ui_state_from_text(
            st,
            "[12-24 14:17:21]:[INFO][SceneMgr]SetActiveScene:    {\n"
            '  scene_name = "drb_wq001_Pack",\n'
            "}\n",
        )
        self.assertTrue(st["is_beach_scene"])
        self.assertTrue(st["is_onsen_scene"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "ycjm01")
        esm.update_ui_state_from_line(st, "XLua.CSObjectWrap.UnityEngineUIToggleWrap:_s_set_isOn(IntPtr)\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "ycjm02")

        # 4) 商店 / 扭蛋 / 小游戏 / 遮挡面板 / 隐藏状态号 9/29/201/301/302/303
        esm.update_ui_state_from_line(st, "[UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "store")
        esm.update_ui_state_from_line(st, "[UIManager] CloseUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view\n")

        for occ_v in (
            "edu_chapter_blizzard_train_loading_view",
            "edu_chapter_blizzard_effect_animation_popup_view",
            "edu_chapter_blizzard_building_upgrade_view",
            "edu_chapter_blizzard_week_summarize_view",
            "edu_chapter_blizzard_basecamp_view",
            "edu_chapter_blizzard_select_view",
            "edu_chapter_blizzard_incoming_view",
            "edu_chapter_blizzard_agenda_view",
            "edu_chapter_blizzard_witch_burst_start_view",
            "edu_chapter_blizzard_target_main_panel",
            "education_blizzard_target_thermometer_panel",
            "edu_formation_train_start_blizzard_view",
            "formation_after_confirm_blizzard_view",
        ):
            esm.update_ui_state_from_line(st, f"[UIManager] OpenUIView ui.view.education.{occ_v}\n")
            self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden", f"{occ_v} 应触发 hidden")
            esm.update_ui_state_from_line(st, f"[UIManager] CloseUIView ui.view.education.{occ_v}\n")

        for hid_st in (9, 29, 201, 301, 302, 303):
            st["edu_state_id"] = hid_st
            self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden", f"状态 {hid_st} 应触发 hidden")
        st["edu_state_id"] = 1

        # 5) 周末新建筑 SwitchState 105 (building_id=9/10，且防 building_id=10 被 'building_id = 1' 误命中) + cs_select_edu_activity 11/12
        st["round_type"] = 2
        esm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态:    105    {building_id = 10,selection_id = 105}\n")
        self.assertEqual(st["travel_sub_scene"], "restaurant")
        esm.update_ui_state_from_line(st, "[UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_travel_selection_info_view\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        esm.update_ui_state_from_line(st, "[UIManager] CloseUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_travel_selection_info_view\n")
        self.assertEqual(st["travel_sub_scene"], "restaurant")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_restaurant")

        esm.update_ui_state_from_line(st, "[EDU_MODEL]_SwitchState 进入状态:    105    {building_id = 9,selection_id = 103}\n")
        self.assertEqual(st["travel_sub_scene"], "park")

        # 11(电玩城) / 12(扭蛋机) 不应误触发 train_anim_lock
        st["train_anim_lock"] = False
        esm.update_ui_state_from_line(st, "request_call:    education.cs_select_edu_activity    {building_cfg_id = 12,selection_cfg_id = 17}\n")
        self.assertFalse(st["train_anim_lock"])
        esm.update_ui_state_from_line(st, "[UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_item_select_view\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_gashapon")
        esm.update_ui_state_from_line(st, "[UIManager] CloseUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_item_select_view\n")

        esm.update_ui_state_from_line(st, "request_call:    education.cs_select_edu_activity    {building_cfg_id = 11,selection_cfg_id = 106}\n")
        self.assertFalse(st["train_anim_lock"])
        esm.update_ui_state_from_line(st, "[UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_mini_game_choose_view\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_minigame")

    def test_peripheral_sync_log_mirror_and_clone(self):
        # 1) LiveLogMirror 同步雪原视图与薪火之灯事件
        mirror = LiveLogMirror(log_dir="")
        mirror._feed_line("[UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_train_view\n", record_events=False)
        self.assertTrue(mirror.has_edu_run)
        self.assertFalse(mirror.run_ended)
        mirror.state["store_buy_pending"] = True
        mirror._feed_line("[UIManager] OpenUIView ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view\n", record_events=False)
        self.assertFalse(mirror.state["store_buy_pending"])
        mirror._feed_line("[EDU_MODEL]_LoadStory:    6101002    薪火之灯50熟\n", record_events=False)
        self.assertIn("6101002", mirror.state["lamp_fired_events"])

        # 2) clone_state_snapshot 深拷贝隔离
        st_src = esm.make_initial_state()
        st_src["chapter_cfg_id"] = 6
        st_src["building_materials"][23] = 20
        st_src["store_ppa"][2] = 15
        st_src["blizzard_data"]["option_list"].append({"index": 2, "suc_rate": 100, "great_rate": 0})
        snap = esm.clone_state_snapshot(st_src)
        snap["building_materials"][23] = 999
        snap["store_ppa"][2] = 999
        snap["blizzard_data"]["option_list"][0]["suc_rate"] = 0
        self.assertEqual(st_src["building_materials"][23], 20)
        self.assertEqual(st_src["store_ppa"][2], 15)
        self.assertEqual(st_src["blizzard_data"]["option_list"][0]["suc_rate"], 100)

    def test_blizzard_weekend_teammate_ghost_filter_and_edu_activity_data_nested_braces(self):
        """实机第1周·周日 Bug 回归：雪原过滤老东部幽灵选项(6/13/14/19/20)仅留有效雪原选项(17/102..106)，且非空 edu_common_effect_list 不截断 weekend_special。"""
        wk_tok = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  edu_activity_data = {\n"
            "    edu_common_effect_list = { {effect_unique_id = 1274333977977155}, {effect_unique_id = 1274333977977161} },\n"
            "    selection_cfg_id = 106,\n"
            "    special_activity_id = 107\n"
            "  },\n"
            "  round_type = 2,\n"
            "  weekend_teammate_activity = {\n"
            "    {\n"
            "      selection_cfg_id = 14,\n"
            "      teammate_data_list = { {personality_cfg_id = 58,teammate_cfg_id = 1013} }\n"
            "    }, {\n"
            "      selection_cfg_id = 17,\n"
            "      teammate_data_list = { {personality_cfg_id = 52,teammate_cfg_id = 1007} }\n"
            "    }, {\n"
            "      selection_cfg_id = 19,\n"
            "      teammate_data_list = { {personality_cfg_id = 48,teammate_cfg_id = 1030} }\n"
            "    }\n"
            "  }\n"
            "}\n"
        )
        # 1) 雪原 ch6：过滤掉幽灵 14/19，仅保留真实商业街 17: 1；且 edu_activity_data 完整解析 (106, 107)
        st_bz = esm.make_initial_state()
        st_bz["chapter_cfg_id"] = 6
        st_bz["season_id"] = 2
        esm.update_state_from_token(st_bz, wk_tok)
        self.assertEqual(st_bz["weekend_teammates"], {17: 1})
        self.assertNotIn(14, st_bz["weekend_teammates"])
        self.assertNotIn(19, st_bz["weekend_teammates"])
        self.assertEqual(st_bz["weekend_special"], {"sel_id": 106, "act_id": 107})

        # 2) 老剧本 ch5：保持 100% 零漂移，保留 {14: 1, 17: 1, 19: 1}
        st_ch5 = esm.make_initial_state()
        st_ch5["chapter_cfg_id"] = 5
        esm.update_state_from_token(st_ch5, wk_tok)
        self.assertEqual(st_ch5["weekend_teammates"], {14: 1, 17: 1, 19: 1})
        self.assertEqual(st_ch5["weekend_special"], {"sel_id": 106, "act_id": 107})

    def test_blizzard_weekend_map_transitions_rank_up_and_bgm_anchors(self):
        """实机 Bug #2 回归：雪原周末主屏/大地图/子建筑/升评过场/小游戏结算101/跨周重置全链路精确锚定且 ch5 零漂移。"""
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["season_id"] = 2

        # 1) 第 1 周周日 (ER=7, wt=False)：开场落在 weekend_main（收 PostAMBEvent 周末主界面绝不可提前出地图角标），
        #    点「出行」(GUIDE:公园)才进 weekend_map，点「返回」(独立 BGM)退回 weekend_main，再进大地图 -> 公园 -> 结算休养
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  chapter_cfg_id = 6,\n  experience_round = 7,\n  round_type = 2,\n  weekend_train = false\n}\n",
        )
        esm.replay_ui_state_from_text(
            st,
            "[12-24 16:57:08]:[INFO][SceneMgr]SetActiveScene: {\n"
            '  scene_name = "drb_yc001_Pack",\n'
            "}\n"
            "[12-24 16:57:08]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {}\n"
            "[12-24 16:57:08]:[INFO][EDU_MODEL]UnlockData 解锁育成数据\n"
            "[12-24 16:57:08]:[INFO][UIManager] <color=cyan>OpenUIView</color> 152850 true ui.view.education.chapter.blizzard.edu_chapter_blizzard_train_view\n"
            "[12-24 16:57:08]:[INFO][AudioMgr] PostAMBEvent:    育成训练-周末主界面    AMB_SCENE_WEEKEND\n"
            "[12-24 16:57:08]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n",
        )
        self.assertFalse(st["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_main")

        # 玩家点击右下「出行」按钮 -> 收到 GUIDE:公园 + 伴生 BGM_PAGE_MORNING_01 -> 切入 weekend_map
        esm.replay_ui_state_from_text(
            st,
            "[12-24 16:57:10]:[UIGuidePanelConf] UI节点没有对应的Transform配置: 公园\n"
            "[12-24 16:57:10]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n",
        )
        self.assertTrue(st["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_map")

        # 周日大地图点「返回」-> 独立 BGM_PAGE_MORNING_01 -> 退回 weekend_main；再次点「出行」-> 回到 weekend_map
        esm.update_ui_state_from_line(st, "[12-24 16:57:11]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n")
        self.assertFalse(st["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_main")
        esm.replay_ui_state_from_text(
            st,
            "[12-24 16:57:12]:[UIGuidePanelConf] UI节点没有对应的Transform配置: 公园\n"
            "[12-24 16:57:12]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n",
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_map")

        # 进公园(9) -> 结算(9,103) -> hidden，清除 weekend_map_open
        esm.update_ui_state_from_line(st, "[12-24 16:57:11]:[INFO][AudioMgr] PostAMBEvent:    育成训练-公园    AMB_SCENE_PARK_NATURAL\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_park")
        esm.update_ui_state_from_line(
            st,
            "[12-24 16:57:57]:[INFO] request_call:    education.cs_select_edu_activity    {building_cfg_id = 9,selection_cfg_id = 103}\n",
        )
        self.assertFalse(st["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")

        # 2) 防御性兜底：即便无 experience_round 局部包从 round_type=2 切回 1，也必须清空残留大地图标记
        st["weekend_map_open"] = True
        st["travel_sub_scene"] = "park"
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {\n  round_type = 1\n}\n")
        self.assertFalse(st["weekend_map_open"])
        self.assertEqual(st["travel_sub_scene"], "")

        # 3) 第 2 周周六 (ER=13, wt=True)：进入主屏必须是 weekend_main，升评弹窗期间必须 hidden 防误触预切！
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  chapter_cfg_id = 6,\n  experience_round = 13,\n  round_type = 2,\n  weekend_train = true\n}\n",
        )
        esm.replay_ui_state_from_text(
            st,
            "[12-24 17:02:56]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {}\n"
            "[12-24 17:02:56]:[INFO][EDU_MODEL]UnlockData 解锁育成数据\n"
            "[12-24 17:02:56]:[INFO][UIManager] <color=cyan>OpenUIView</color> 1775116 true ui.view.education.chapter.blizzard.edu_chapter_blizzard_train_view\n"
            "[12-24 17:02:56]:[INFO][SceneMgr]SetActiveScene: {\n"
            '  scene_name = "drb_yc001_Pack",\n'
            "}\n",
        )
        self.assertFalse(st["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_main")

        # 升评过场弹窗打开 -> hidden（自动阻断并废除错误点击预切），关闭后稳回 weekend_main
        esm.update_ui_state_from_line(
            st,
            "[12-24 17:02:56]:[INFO][UIManager] <color=cyan>OpenUIView</color> 1775116 true ui.view.education.edu_main_rank_up_view\n",
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        esm.update_ui_state_from_line(
            st,
            "[12-24 17:02:57]:[INFO][UIManager] <color=cyan>CloseUIView</color> 1775279 ui.view.education.edu_main_rank_up_view PopUpRoot 1\n",
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_main")

        # 4) 周六点「出行」：GUIDE:公园 瞬间切入 weekend_map，紧随伴生 BGM_PAGE_MORNING_01 不误退
        esm.update_ui_state_from_line(st, "[12-24 15:22:17]:[UIGuidePanelConf] UI节点没有对应的Transform配置: 公园\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_map")
        esm.update_ui_state_from_line(st, "[12-24 15:22:17]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_map")

        # 进 11 号电玩城 -> 退出回到大地图（中间 BGM + GUIDE:公园 + 伴生 BGM 全程零闪烁保持 weekend_map）
        esm.replay_ui_state_from_text(
            st,
            "[12-24 15:22:22]:[INFO][EDU_MODEL]_SwitchState 进入状态:    14    {}\n"
            "[12-24 15:22:22]:[INFO][UIManager] <color=cyan>OpenUIView</color> 378261 true ui.view.education.chapter.blizzard.edu_chapter_blizzard_mini_game_choose_view\n"
            "[12-24 15:22:22]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n",
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_minigame")
        for ln in (
            "[12-24 15:22:24]:[INFO][EDU_MODEL]_SwitchState 离开状态:    14\n",
            "[12-24 15:22:24]:[INFO][UIManager] <color=cyan>CloseUIView</color> 378691 ui.view.education.chapter.blizzard.edu_chapter_blizzard_mini_game_choose_view NormalRoot 1\n",
            "[12-24 15:22:24]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n",
            "[12-24 15:22:24]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {}\n",
            "[12-24 15:22:24]:[UIGuidePanelConf] UI节点没有对应的Transform配置: 公园\n",
            "[12-24 15:22:24]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n",
        ):
            esm.update_ui_state_from_line(st, ln)
            self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_map")

        # 5) 周六从大地图点「返回」退回主屏：独立 BGM_PAGE_MORNING_01 瞬间切回 weekend_main
        esm.update_ui_state_from_line(st, "[12-24 15:22:24]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n")
        self.assertFalse(st["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_main")

        # 6) 小游戏结算态 state=101 保持 hidden 不闪 weekend_main
        esm.update_ui_state_from_line(st, "[12-24 17:03:45]:[INFO][EDU_MODEL]_SwitchState 进入状态:    101    {}\n")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")

        # 7) 老剧本 ch5 零漂移：PostAMBEvent 周末主界面仍直进 weekend_map，UIGuidePanelConf:公园 与 BGM_PAGE_MORNING_01 均不改 ch5 状态
        st_ch5 = esm.make_initial_state()
        st_ch5["chapter_cfg_id"] = 5
        st_ch5["round_type"] = 2
        st_ch5["weekend_train"] = True
        st_ch5["ycjm_scene"] = "ycjm01"
        st_ch5["edu_state_id"] = 1
        esm.update_ui_state_from_line(st_ch5, "[12-21 00:42:30]:[UIGuidePanelConf] UI节点没有对应的Transform配置: 公园\n")
        self.assertFalse(st_ch5["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st_ch5), "weekend_main")
        esm.update_ui_state_from_line(
            st_ch5,
            "[12-21 00:42:30]:[INFO][AudioMgr] PostAMBEvent:    育成训练-周末主界面    AMB_SCENE_WEEKEND\n",
        )
        self.assertTrue(st_ch5["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st_ch5), "weekend_map")
        esm.update_ui_state_from_line(st_ch5, "[12-21 00:42:31]:[INFO][AudioMgr] PostBGMEvent:    BGM_PAGE_MORNING_01\n")
        self.assertTrue(st_ch5["weekend_map_open"])
        self.assertEqual(esm.compute_active_hud_view_mode(st_ch5), "weekend_map")

    def test_issue33_blizzard_shopping_street_reentry_preserves_30xxx_gasha_pool_and_badges(self):
        """Issue #33 回归：雪原 30xxx 常规扭蛋绝不被 20000..29999 经理特惠蛋误杀；退出商业街进餐厅再重入时，池与角标 100% 保留。"""
        import coach_catalogs as cc
        import ev_engine as ev
        import hud_badges as hb

        # 1) 区间边界：仅 20000..29999 为东部经理老虎机特惠扭蛋；雪原 30xxx 与高阶增强蛋 101510 均为常规扭蛋
        self.assertTrue(esm.is_special_event_gasha_cfg_id(20001))
        self.assertTrue(esm.is_special_event_gasha_cfg_id(29999))
        self.assertFalse(esm.is_special_event_gasha_cfg_id(15))
        self.assertFalse(esm.is_special_event_gasha_cfg_id(11082))
        self.assertFalse(esm.is_special_event_gasha_cfg_id(30015))
        self.assertFalse(esm.is_special_event_gasha_cfg_id(30096))
        self.assertFalse(esm.is_special_event_gasha_cfg_id(30225))
        self.assertFalse(esm.is_special_event_gasha_cfg_id(101510))
        self.assertTrue(esm.is_normal_gasha_cfg_id(30096))
        self.assertFalse(esm.is_normal_gasha_cfg_id(20001))

        # 2) 还原 Issue #33 实机序列：雪原 ch7、野上泷(1037)平日额外出行(round_type=1, ER=12)、30096/30015/30225 三蛋池
        st = esm.make_initial_state()
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  chapter_cfg_id = 7,\n"
            "  season_id = 2,\n"
            "  experience_round = 12,\n"
            "  round_type = 1,\n"
            "  ps = 82,\n"
            "  ps_max = 130,\n"
            "  currency_list = { {key = 1,value = 309} },\n"
            "  initactor = { cfg_id = 1037 },\n"
            "  edu_team_building_data = {\n"
            "    edu_team_building_state_data = {\n"
            "      is_special_team_building = false,\n"
            "      select_cnt = 0,\n"
            "      team_building_list = {\n"
            "        { price = { {key = 1,value = 70} }, team_building_cfg_id = 30096, teammate_data_list = {} },\n"
            "        { price = { {key = 1,value = 50} }, team_building_cfg_id = 30015, teammate_data_list = {} },\n"
            "        { price = { {key = 1,value = 100} }, team_building_cfg_id = 30225, teammate_data_list = {} }\n"
            "      }\n"
            "    },\n"
            "    is_continue = false,\n"
            "    selection_cfg_id = 17\n"
            "  }\n"
            "}\n",
        )
        self.assertEqual(len(st["gashapon_list"]), 3)
        self.assertTrue(st["weekday_outing"])
        self.assertFalse(esm.is_special_event_gasha_pool(st["gashapon_list"]))

        strat = cc.load_strategy("gacha_flow")

        # 第一次进商业街（building_cfg_id=12）
        esm.replay_ui_state_from_text(
            st,
            "[12-24 13:08:54]:[INFO][EDU_MODEL]_SwitchState 进入状态:    104    {}\n"
            "[12-24 13:08:54]:[INFO] request_call:    education.cs_select_edu_activity    {building_cfg_id = 12,selection_cfg_id = 17}\n"
            "[12-24 13:08:54]:[INFO][EDU_MODEL]UnlockData 解锁育成数据\n"
            "[12-24 13:08:54]:[INFO][EDU_MODEL]_SwitchState 进入状态:    11    {activity_effect_cfg_id = 19,selection_cfg_id = 17,state = 11}\n"
            "[12-24 13:08:54]:[INFO][UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.chapter.blizzard.edu_chapter_blizzard_item_select_view\n",
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_gashapon")
        self.assertFalse(esm.is_in_weekday_special_gasha(st))
        wk1 = ev.evaluate_weekend_and_shop(st, strat)
        self.assertFalse(wk1["is_special_event_gasha"])
        self.assertTrue(wk1["is_weekday_outing"])
        self.assertEqual(len(wk1["scored_gashapon"]), 3)
        badges1, _ = hb.build_badges_for_mode("weekend_gashapon", st, strategy=strat, last_wk_adv=wk1)
        self.assertGreater(len(badges1), 0)

        # 退出商业街 -> 进入餐厅（渔港食堂） -> 退出餐厅 -> 第二次进入商业街（服务端不再重发 team_building_list）
        esm.replay_ui_state_from_text(
            st,
            "[12-24 13:08:58]:[INFO] request_call:    education.cs_exit_state    {state = 11}\n"
            "[12-24 13:08:58]:[INFO][UIManager] <color=cyan>CloseUIView</color> 1 ui.view.education.chapter.blizzard.edu_chapter_blizzard_item_select_view\n"
            "[12-24 13:08:58]:[INFO][EDU_MODEL]_SwitchState 离开状态:    11\n"
            "[12-24 13:08:58]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {}\n"
            "[12-24 13:08:59]:[INFO][AudioMgr] PostAMBEvent:    育成训练-餐厅    AMB_SCENE_RESTAURANT\n"
            "[12-24 13:08:59]:[INFO][EDU_MODEL]_SwitchState 进入状态:    104    {}\n"
            "[12-24 13:08:59]:[INFO][EDU_MODEL]_SwitchState 进入状态:    1    {}\n"
            "[12-24 13:09:02]:[INFO] request_call:    education.cs_select_edu_activity    {building_cfg_id = 12,selection_cfg_id = 17}\n"
            "[12-24 13:09:02]:[INFO][EDU_MODEL]_SwitchState 进入状态:    11    {activity_effect_cfg_id = 19,selection_cfg_id = 17,state = 11}\n"
            "[12-24 13:09:02]:[INFO][UIManager] <color=cyan>OpenUIView</color> 2 true ui.view.education.chapter.blizzard.edu_chapter_blizzard_item_select_view\n",
        )
        self.assertEqual(len(st["gashapon_list"]), 3)
        self.assertEqual(st["travel_sub_scene"], "")
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_gashapon")
        self.assertFalse(esm.is_in_weekday_special_gasha(st))
        wk2 = ev.evaluate_weekend_and_shop(st, strat)
        self.assertEqual(len(wk2["scored_gashapon"]), 3)
        badges2, _ = hb.build_badges_for_mode("weekend_gashapon", st, strategy=strat, last_wk_adv=wk2)
        self.assertEqual(len(badges2), len(badges1))

    def test_edu_team_info_rank_teammate_ranks_fold_guard_and_s4_enhance_inferred(self):
        """刀 C：全队战力 rank + 4 队友 rank 解析（防折叠包闪零）与 source_type=4 雪原强化下界反推。"""
        st = esm.make_initial_state()
        tok_full = (
            "[EDU_MODEL] 更新育成数据    {\n"
            "  chapter_cfg_id = 6,\n"
            "  season_id = 2,\n"
            "  edu_common_effect_info = {\n"
            "    [1] = {effect_cfg_id = 9957004,source_data = {source_id = 0,source_type = 4}},\n"
            "    [2] = {effect_cfg_id = 9958002,source_data = {source_id = 30,source_type = 4}}\n"
            "  },\n"
            "  edu_team_info = {\n"
            "    duty_map = {\n"
            "      [1] = {cfg_id = 1030,duty = 1}\n"
            "    },\n"
            "    rank = 33731,\n"
            "    team_mate_map = {\n"
            "      [1] = {\n"
            "        cfg_id = 1030,\n"
            "        property_tbl = { [1] = {key = 101,value = 900} },\n"
            "        rank = 6455,\n"
            "        talent_tbl = { [1] = {key = 103001,value = 5} }\n"
            "      },\n"
            "      [2] = {\n"
            "        cfg_id = 1012,\n"
            "        property_tbl = { [1] = {key = 101,value = 900} },\n"
            "        rank = 6408,\n"
            "        talent_tbl = { [1] = {key = 101201,value = 5} }\n"
            "      },\n"
            "      [3] = {\n"
            "        cfg_id = 1013,\n"
            "        property_tbl = { [1] = {key = 101,value = 900} },\n"
            "        rank = 5639,\n"
            "        talent_tbl = { [1] = {key = 101301,value = 5} }\n"
            "      },\n"
            "      [4] = {\n"
            "        cfg_id = 1007,\n"
            "        property_tbl = { [1] = {key = 101,value = 900} },\n"
            "        rank = 6291,\n"
            "        talent_tbl = { [1] = {key = 100701,value = 5} }\n"
            "      }\n"
            "    }\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_full)
        self.assertEqual(st["team_total_rank"], 33731)
        self.assertEqual(st["teammate_ranks"], [6455, 6408, 5639, 6291])
        self.assertIsNone(st["season_enhance_total_lv"])
        self.assertEqual(st["season_enhance_total_lv_inferred"], 40)

        # 折叠包与局部 1 人包绝不可闪零覆盖
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 {\n  edu_team_info = {...}\n}\n")
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n  edu_team_info = {\n    team_mate_map = {\n      [1] = {cfg_id = 1030,rank = 100}\n    }\n  }\n}\n",
        )
        self.assertEqual(st["team_total_rank"], 33731)
        self.assertEqual(st["teammate_ranks"], [6455, 6408, 5639, 6291])

        # clone_state_snapshot 完整深拷贝
        snap = esm.clone_state_snapshot(st)
        self.assertEqual(snap["team_total_rank"], 33731)
        self.assertEqual(snap["teammate_ranks"], [6455, 6408, 5639, 6291])
        self.assertEqual(snap["season_enhance_total_lv_inferred"], 40)

    def test_common_effects_effect_type_66_dynamic_parse_and_travel_info_occludes(self):
        """实机试玩回归：① effect_type=66（「物超所值！」）流式动态累加与清零；② travel_selection_info_view 遮挡隐藏底层 park_screen。"""
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["round_type"] = 2
        st["weekend_map_open"] = True
        st["travel_sub_scene"] = "park"
        self.assertEqual(st["store_extra_effect_pct"], 0)

        # 1) 真实多行通用效果表（含子表 params={...} 与 effect_type=66 params=12 + 额外非硬编码 effect_type=66 params=8）
        ce_lines = [
            "[12-24 19:05:51]:[INFO][EDU_MODEL] 更新后的通用效果数据：    {\n",
            "  [1274883734036875] = {\n",
            "    effect_cfg_id = 320,\n",
            "    effect_type = 35,\n",
            "    params = {\n",
            "      __proxy_cobj = <userdata 1>,\n",
            "    },\n",
            "    source_data = {source_id = 1,source_type = 4},\n",
            "  },\n",
            "  [1274883734085310] = {\n",
            "    effect_cfg_id = 9980008,\n",
            "    effect_type = 66,\n",
            "    is_big = true,\n",
            "    params = 12,\n",
            '    show_name = "物超所值！",\n',
            "    source_data = {source_id = 99033,source_type = 2},\n",
            "    trigger_list = { 7 }\n",
            "  },\n",
            "  [1274883734085311] = {\n",
            "    effect_cfg_id = 9980099,\n",
            "    effect_type = 66,\n",
            "    params = 8,\n",
            "  }\n",
            "}\n",
        ]
        for ln in ce_lines:
            esm.update_ui_state_from_line(st, ln)
        self.assertEqual(st["store_extra_effect_pct"], 20)
        self.assertEqual(esm.clone_state_snapshot(st)["store_extra_effect_pct"], 20)

        # 效果移除后（新快照不含 effect_type=66）必须清零，严禁残留
        for ln in (
            "[12-24 19:06:01]:[INFO][EDU_MODEL] 更新后的通用效果数据：    {\n",
            "  [1] = { effect_type = 35, params = 99 }\n",
            "}\n",
        ):
            esm.update_ui_state_from_line(st, ln)
        self.assertEqual(st["store_extra_effect_pct"], 0)

        # 单次单条目 12% 实机值
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新后的通用效果数据： { [1] = { effect_cfg_id = 9980008, effect_type = 66, params = 12 } }",
        )
        self.assertEqual(st["store_extra_effect_pct"], 12)

        # 2) 雪原二级确认弹窗 edu_chapter_blizzard_travel_selection_info_view 打开时必须返回 hidden，关闭立刻恢复 weekend_park
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_park")
        esm.update_ui_state_from_line(
            st,
            "[12-24 19:01:51]:[INFO] [UIManager] <color=cyan>OpenUIView</color>    425470    true    "
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_travel_selection_info_view\n",
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "hidden")
        esm.update_ui_state_from_line(
            st,
            "[12-24 19:02:06]:[INFO] [UIManager] <color=cyan>CloseUIView</color>    430398    "
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_travel_selection_info_view\n",
        )
        self.assertEqual(esm.compute_active_hud_view_mode(st), "weekend_park")

    def test_lamp_story_events_tracked_across_linux_hud_replayer_and_reset(self):
        """回归：薪火之灯 6101002/04/06 在 Linux HUD 冷启动、离线重放与跨局回跳重置中必须全部准确记账与清零。"""
        import linux_diegetic_hud as ldh
        import run_replayer as rr
        import ev_engine as ev
        import hud_badges as hb

        # 1) 统一登记入口同时覆盖老哨子与薪火之灯
        st = esm.make_initial_state()
        esm.apply_load_story_event(st, "6101002", "薪火之灯-50熟练度")
        esm.apply_load_story_event(st, "6101004", "薪火之灯-70熟练度")
        esm.apply_load_story_event(st, "6101006", "薪火之灯-100熟练度")
        self.assertEqual(st["lamp_fired_events"], {"6101002", "6101004", "6101006"})

        # 2) 跨局 exp_round 回跳（无 chapter_cfg_id 字段）也必须清空 lamp_fired_events
        st["exp_round"] = 28
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { experience_round = 2, ps = 130 }")
        self.assertEqual(st["lamp_fired_events"], set())

        # 3) Linux HUD 冷启动 hydrate_startup_state + run_replayer.parse_run_all_from_text 均须还原三档已触发，不再误报 下训灯50+40体
        sample_log = "\n".join([
            "[12-24 19:20:45]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {initactor_cfg_id = 1007}",
            "[12-24 19:20:46]:[INFO][EDU_MODEL] 更新育成数据    {",
            "  chapter_cfg_id = 6,",
            "  season_id = 2,",
            "  experience_round = 11,",
            "  round_type = 1,",
            "  ps = 100,",
            "  supactor_data = {",
            "    [1] = {card_id = 9001, cfg_id = 11010, trammel = 57, awake_level = 3, break_level = 4}",
            "  }",
            "}",
            "[12-24 19:26:56]:[INFO][EDU_MODEL]_LoadStory:    6101002    薪火之灯-50熟练度    new_disable_speed_up=    false",
            "[12-24 19:28:16]:[INFO][EDU_MODEL]_LoadStory:    6101004    薪火之灯-70熟练度    new_disable_speed_up=    false",
            "[12-24 19:32:56]:[INFO][EDU_MODEL]_LoadStory:    6101006    薪火之灯-100熟练度    new_disable_speed_up=    false",
            "[12-24 19:40:00]:[INFO][EDU_MODEL] 更新育成数据    {",
            "  experience_round = 38,",
            "  round_type = 1,",
            "  ps = 110,",
            "  supactor_data = {",
            "    [1] = {card_id = 9001, cfg_id = 11010, trammel = 100, awake_level = 3, break_level = 4}",
            "  }",
            "}",
        ]) + "\n"

        st_hud = esm.make_initial_state()
        ldh.hydrate_startup_state(st_hud, [], sample_log)
        self.assertEqual(st_hud["lamp_fired_events"], {"6101002", "6101004", "6101006"})
        sched = ev.get_upcoming_schedule_context(st_hud)
        self.assertIsNone(sched["lamp_next_event"])
        self.assertEqual(sched["weekday_next_turn_heal"], 0)
        trough = hb.strip_markup_to_clean_text(
            hb.build_blizzard_weekday_trough_line(
                st_hud,
                [],
                format_weekday_hud_tips_fn=ev.format_weekday_hud_tips,
            )
        )
        self.assertIn("灯100/100", trough)
        self.assertNotIn("下训灯", trough)
        self.assertNotIn("+40体", trough)

        _, fin_st, _, _ = rr.parse_run_all_from_text(sample_log)
        self.assertEqual(fin_st["lamp_fired_events"], {"6101002", "6101004", "6101006"})

    def test_wuying_log_effect66_filter_group_refresh_and_trans_id_list(self):
        """致谢玩家伍樱实机日志回归：① effect_type=66 严禁混入 source_type=3 角色天赋；② group_refresh_count 与 cs_refresh_team_building_group 权威跟踪；③ trans_id_list 解析。"""
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["exp_round"] = 14
        st["round_type"] = 2

        # 1) 模拟伍樱日志全量通用效果块：含千圣(+60/+15/+8)、羽濑川(+5)、白神(+20) 5 条 source_type=3 角色天赋 + 1 条 source_type=2 物超所值(+12) + 扭蛋同名项
        ce_block = """[EDU_MODEL] 更新后的通用效果数据： {
  [1] = { effect_cfg_id = 1029012, effect_type = 66, params = 5, show_name = "扭蛋效果", source_data = {source_id = 1029, source_type = 3} },
  [2] = { effect_cfg_id = 103708, effect_type = 66, params = 60, show_name = "扭蛋加成", source_data = {source_id = 1021, source_type = 3} },
  [3] = { effect_cfg_id = 103701, effect_type = 66, params = 15, show_name = "", source_data = {source_id = 1021, source_type = 3} },
  [4] = { effect_cfg_id = 1021002, effect_type = 66, params = 8, show_name = "扭蛋效果", source_data = {source_id = 1021, source_type = 3} },
  [5] = { effect_cfg_id = 1045001, effect_type = 66, params = 20, show_name = "道具加成", source_data = {source_id = 1045, source_type = 3} },
  [6] = { effect_cfg_id = 9990001, effect_type = 66, params = 30, show_name = "小游戏加成", source_data = {source_id = 99001, source_type = 2} },
  [7] = { effect_cfg_id = 9980008, effect_type = 66, params = 12, show_name = "物超所值！", source_data = {source_id = 99033, source_type = 2} }
}"""
        self.assertEqual(esm.parse_common_effects_store_extra_pct(ce_block), 12)
        esm.update_common_effects_from_block(st, ce_block)
        self.assertEqual(st["store_extra_effect_pct"], 12)

        # 1b) 跨行流式喂给 update_ui_state_from_line（真机日志格式，每字段独立成行），同样严禁混入 +108% 角色天赋
        st["store_extra_effect_pct"] = 99
        multiline_ce = [
            "[12-24 20:20:01]:[INFO][EDU_MODEL] 更新后的通用效果数据：    {\n",
            "  [1297423722649048] = {\n",
            "    effect_cfg_id = 1029012,\n",
            "    effect_type = 66,\n",
            "    params = 5,\n",
            '    show_name = "扭蛋效果",\n',
            "    source_data = {source_id = 1029,source_type = 3},\n",
            "  },\n",
            "  [1297423722649057] = {\n",
            "    effect_cfg_id = 103708,\n",
            "    effect_type = 66,\n",
            "    params = 60,\n",
            '    show_name = "扭蛋加成",\n',
            "    source_data = {source_id = 1021,source_type = 3},\n",
            "  },\n",
            "  [1297423722657986] = {\n",
            "    effect_cfg_id = 1045001,\n",
            "    effect_type = 66,\n",
            "    params = 20,\n",
            '    show_name = "道具加成",\n',
            "    source_data = {source_id = 1045,source_type = 3},\n",
            "  },\n",
            "  [1297423722699999] = {\n",
            "    effect_cfg_id = 9980008,\n",
            "    effect_type = 66,\n",
            "    params = 12,\n",
            '    show_name = "物超所值！",\n',
            "    source_data = {source_id = 99033,source_type = 2},\n",
            "  }\n",
            "}\n",
        ]
        for ln in multiline_ce:
            esm.update_ui_state_from_line(st, ln)
        self.assertEqual(st["store_extra_effect_pct"], 12)

        # 2) 解析 group_refresh_count=1 与 trans_id_list（含增强紫/彩蛋）
        tok_r19 = """[EDU_MODEL] 更新育成数据 {
  experience_round = 19,
  round_type = 1,
  edu_team_building_data = {
    edu_team_building_state_data = {
      group_refresh_count = 1,
      team_building_list = {
        { price = { {key = 1, value = 65} }, team_building_cfg_id = 30080, teammate_data_list = {}, trans_id_list = { 30010, 30080 } },
        { price = { {key = 1, value = 105} }, team_building_cfg_id = 30134, teammate_data_list = { {teammate_cfg_id = 1021} }, trans_id_list = { 30066, 30134 } },
        { price = { {key = 1, value = 105} }, team_building_cfg_id = 30133, teammate_data_list = {}, trans_id_list = { 30065, 30133 } }
      },
      team_building_refresh_cnt = 0
    }
  }
}"""
        esm.update_state_from_token(st, tok_r19)
        self.assertEqual(st["gasha_group_refresh_cnt"], 1)
        self.assertEqual(st["gashapon_list"][0]["trans_id_list"], [30010, 30080])
        self.assertEqual(st["gashapon_list"][1]["trans_id_list"], [30066, 30134])
        snap = esm.clone_state_snapshot(st)
        self.assertEqual(snap["gasha_group_refresh_cnt"], 1)
        self.assertEqual(snap["gashapon_list"][0]["trans_id_list"], [30010, 30080])

        # 3) 玩家点击和歌刷新 RPC：gasha_group_refresh_cnt 立刻归 0，跨回合 R20/R21/R28 绝不抹回 None
        esm.update_ui_state_from_line(
            st,
            "[12-24 20:47:33]:[INFO] [NETWORK] request_call: education.cs_refresh_team_building_group {}\n",
        )
        self.assertEqual(st["gasha_group_refresh_cnt"], 0)
        self.assertTrue(st["gasha_refreshed_in_session"])
        self.assertIn(3, st["waka_refresh_used_weeks"])

        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { experience_round = 20, round_type = 2 }")
        self.assertFalse(st["gasha_refreshed_in_session"])
        self.assertEqual(st["gasha_group_refresh_cnt"], 0)
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { experience_round = 28, round_type = 2 }")
        self.assertEqual(st["gasha_group_refresh_cnt"], 0)

        # 4) 跨入 W5 补发周（R29）：若无字段则放开为 None，若有字段则写入 1
        esm.update_state_from_token(st, "[EDU_MODEL] 更新育成数据 { experience_round = 29, round_type = 3 }")
        self.assertIsNone(st["gasha_group_refresh_cnt"])
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 { experience_round = 34, round_type = 2, edu_team_building_data = { edu_team_building_state_data = { group_refresh_count = 1 } } }",
        )
        self.assertEqual(st["gasha_group_refresh_cnt"], 1)

        # 5) 增强笔记蛋 30120 正确标记 note_egg_seen
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 { edu_team_building_data = { edu_team_building_state_data = { team_building_list = { { price = { {key = 1, value = 110} }, team_building_cfg_id = 30120, teammate_data_list = {}, trans_id_list = { 30052, 30120 } } } } } }",
        )
        self.assertTrue(st["note_egg_seen"])

    def test_unlock_edu_currency_syncs_gold_across_realtime_and_replay_issue37(self):
        """Issue #37 回归：雪原抽扭蛋 LockData 期间单独吐出 `[EDU_MODEL]解锁育成货币    1    <gold>`，
        随后 UnlockPartialData 仅吐 21/22/23 建材不含 key=1 时，必须精确扣金且不误计商店消费。"""
        import tempfile
        import coach_catalogs as cc
        import ev_engine as ev
        import hud_badges as hb
        import log_mirror as lm
        import run_replayer as rr
        import linux_diegetic_hud as ldh

        # 1) 状态机 + UI 实时行解析：168 -> 68，后续仅含 21/22/23 的 currency_list 绝不冲掉 gold=68，也不污染 store_spent_gold
        st = esm.make_initial_state()
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  chapter_cfg_id = 6,\n"
            "  experience_round = 6,\n"
            "  round_type = 2,\n"
            "  ps = 90,\n"
            "  ps_max = 130,\n"
            "  currency_list = {\n"
            "    [1] = {key = 1,value = 168},\n"
            "    [2] = {key = 21,value = 13},\n"
            "    [3] = {key = 22,value = 13},\n"
            "    [4] = {key = 23,value = 12} }\n"
            "}\n",
        )
        # 即便当时 store_open / 商店视图有残留，扭蛋解锁货币也绝不误记为 store_spent_gold
        st["store_open"] = True
        st["active_ui_views"].add("ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view")
        res = esm.update_ui_state_from_line(
            st,
            "[12-25 22:41:19]:[INFO][EDU_MODEL]解锁育成货币    1    68\n",
        )
        self.assertEqual(st["gold"], 68)
        self.assertTrue(res["changed"])
        self.assertEqual(st["store_spent_gold"], 0)
        self.assertEqual(st["_store_gold_credit"], 0)
        self.assertEqual(st["building_materials"], {21: 13, 22: 13, 23: 12})

        # 随后 UnlockPartialData 吐出仅含 21/22/23 的 currency_list，gold 保持 68
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  currency_list = { {key = 21,value = 13}, {key = 22,value = 13}, {key = 23,value = 12} }\n"
            "}\n",
        )
        self.assertEqual(st["gold"], 68)

        # 切到周日 R7（30012=80金, 30015=80金, 30043=100金）且打开雪原扭蛋界面：68 金买不起任何一颗，绝不标 ★
        st["store_open"] = False
        st["active_ui_views"].clear()
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  experience_round = 7,\n"
            "  round_type = 2,\n"
            "  edu_team_building_data = {\n"
            "    edu_team_building_state_data = {\n"
            "      is_special_team_building = false,\n"
            "      select_cnt = 0,\n"
            "      team_building_list = {\n"
            "        { price = { {key = 1,value = 80} }, team_building_cfg_id = 30012, teammate_data_list = {} },\n"
            "        { price = { {key = 1,value = 80} }, team_building_cfg_id = 30015, teammate_data_list = {} },\n"
            "        { price = { {key = 1,value = 100} }, team_building_cfg_id = 30043, teammate_data_list = {} }\n"
            "      }\n"
            "    },\n"
            "    is_continue = false,\n"
            "    selection_cfg_id = 17\n"
            "  }\n"
            "}\n",
        )
        esm.update_ui_state_from_line(
            st,
            "[12-25 22:41:49]:[INFO][UIManager] <color=cyan>OpenUIView</color> 645272 true "
            "ui.view.education.chapter.blizzard.edu_chapter_blizzard_item_select_view\n",
        )
        strat = cc.load_strategy("training_flow")
        wk = ev.evaluate_weekend_and_shop(st, strat)
        self.assertEqual(wk["gold"], 68)
        badges, _ = hb.build_badges_for_mode("weekend_gashapon", st, strategy=strat, last_wk_adv=wk)
        self.assertTrue(len(badges) > 0)
        self.assertFalse(any("★" in str(b.get("left", "")) for b in badges), f"68金买不起80/80/100蛋，不应出现★推荐: {badges}")
        self.assertTrue(any("需" in str(b.get("left", "")) for b in badges))

        # 2) Windows LogMirror 实时/快进 + Linux 冷启动 history_prefix + run_replayer 归档回放全链路验证
        sample_log = (
            "[12-25 22:39:04]:[INFO] [NETWORK] request_call: education.cs_start_education {chapter_cfg_id = 6,initactor_cfg_id = 1045}\n"
            "[12-25 22:41:00]:[INFO][EDU_MODEL] 更新育成数据 {\n"
            "  chapter_cfg_id = 6,\n"
            "  experience_round = 6,\n"
            "  round_type = 2,\n"
            "  ps = 90,\n"
            "  ps_max = 130,\n"
            "  currency_list = { [1] = {key = 1,value = 168}, [2] = {key = 21,value = 13}, [3] = {key = 22,value = 13}, [4] = {key = 23,value = 12} }\n"
            "}\n"
            "[12-25 22:41:19]:[INFO][EDU_MODEL]解锁育成货币    1    68\n"
            "[12-25 22:41:20]:[INFO][EDU_MODEL] 更新育成数据 {\n"
            "  currency_list = { {key = 21,value = 13}, {key = 22,value = 13}, {key = 23,value = 12} }\n"
            "}\n"
            "[12-25 22:41:21]:[INFO][EDU_MODEL] 更新育成数据 {\n"
            "  experience_round = 7,\n"
            "  round_type = 2,\n"
            "  edu_team_building_data = {\n"
            "    edu_team_building_state_data = {\n"
            "      team_building_list = {\n"
            "        { price = { {key = 1,value = 80} }, team_building_cfg_id = 30012, teammate_data_list = {} },\n"
            "        { price = { {key = 1,value = 80} }, team_building_cfg_id = 30015, teammate_data_list = {} },\n"
            "        { price = { {key = 1,value = 100} }, team_building_cfg_id = 30043, teammate_data_list = {} }\n"
            "      }\n"
            "    }\n"
            "  }\n"
            "}\n"
            "[12-25 22:41:50]:[INFO] [NETWORK] request_call: education.cs_select_edu_activity {building_cfg_id = 10,selection_cfg_id = 19}\n"
        )
        # 2a) LiveLogMirror 逐行监听
        mirror = lm.LiveLogMirror(log_dir="")
        mirror._reset_for_new_run(clear_main_actor=True)
        got_unlock_event = False
        for ln in sample_log.splitlines(True):
            evs = mirror._feed_line(ln, record_events=True)
            if "解锁育成货币" in ln and any(e.get("kind") == "state_changed" for e in evs):
                got_unlock_event = True
        self.assertEqual(mirror.state["gold"], 68)
        self.assertTrue(got_unlock_event)

        # 2b) Linux 冷启动回放（含 history_prefix include_ui=False）
        st_cold = esm.make_initial_state()
        ldh.hydrate_startup_state(st_cold, [], sample_log)
        self.assertEqual(st_cold["gold"], 68)

        # 2c) run_replayer 压缩归档流 + 全量/周末回放
        with tempfile.TemporaryDirectory() as tmp_dir:
            tmp_log = os.path.join(tmp_dir, "issue37_unlock_currency.txt")
            with open(tmp_log, "w", encoding="utf-8") as tf:
                tf.write(sample_log)
            compact_runs = [seg for kind, _, seg in rr.iter_compact_runs_from_log_file(tmp_log) if kind == "run"]
            self.assertEqual(len(compact_runs), 1)
            self.assertIn("解锁育成货币", compact_runs[0])
            _, final_st, wk_turns, _ = rr.parse_run_all_from_text(compact_runs[0])
            self.assertEqual(final_st["gold"], 68)
            self.assertEqual(len(wk_turns), 1)
            self.assertEqual(wk_turns[0]["state"]["gold"], 68)

    def test_store_refresh_fallback_clears_stale_restock_tbl_without_wiping_gift_addition(self):
        """跨期大换血刷店若局部包未显式携带 item_restock_tbl，必须兜底清零；同店新上架 31222 补给箱时严禁误清。"""
        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["store_items"] = [
            {"id": 31015, "num": 1, "price": 30},
            {"id": 31020, "num": 1, "price": 100},
            {"id": 31028, "num": 1, "price": 100},
        ]
        st["item_restock_tbl"] = {31015: 2, 31028: 1}
        st["store_cur_buy_cnt"] = 4

        # 1) 同店买满 5 件新增 31222 赠礼（无大换血）：item_restock_tbl 绝不被误清
        tok_gift = (
            "[EDU_MODEL] 更新育成数据 {\n"
            "  edu_store_info = {\n"
            "    items_data = {\n"
            "      { edu_item_id = 31015, edu_item_num = 1, edu_item_price = 30 },\n"
            "      { edu_item_id = 31020, edu_item_num = 1, edu_item_price = 100 },\n"
            "      { edu_item_id = 31028, edu_item_num = 1, edu_item_price = 100 },\n"
            "      { edu_item_id = 31222, edu_item_num = 1, edu_item_price = 0 }\n"
            "    }\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_gift)
        self.assertEqual(st["item_restock_tbl"], {31015: 2, 31028: 1})

        # 1b) 强化Ⅰ档 31227/31228/31229/31231 新上架时同样严禁误清 item_restock_tbl
        for gift_id in (31227, 31228, 31229, 31231):
            st["store_items"] = [
                {"id": 31015, "num": 1, "price": 30},
                {"id": 31020, "num": 1, "price": 100},
                {"id": 31028, "num": 1, "price": 100},
            ]
            st["item_restock_tbl"] = {31015: 2, 31028: 1}
            tok_gift_up = (
                "[EDU_MODEL] 更新育成数据 {\n"
                "  edu_store_info = {\n"
                "    items_data = {\n"
                "      { edu_item_id = 31015, edu_item_num = 1, edu_item_price = 30 },\n"
                "      { edu_item_id = 31020, edu_item_num = 1, edu_item_price = 100 },\n"
                "      { edu_item_id = 31028, edu_item_num = 1, edu_item_price = 100 },\n"
                f"      {{ edu_item_id = {gift_id}, edu_item_num = 1, edu_item_price = 0 }}\n"
                "    }\n"
                "  }\n"
                "}\n"
            )
            esm.update_state_from_token(st, tok_gift_up)
            self.assertEqual(st["item_restock_tbl"], {31015: 2, 31028: 1}, f"{gift_id} 不得误清补货计数")

        # 2) 跨期刷新（3 件旧货下架、3 件新货上架且协议包未带 item_restock_tbl）：自动清零防残留
        tok_refresh = (
            "[EDU_MODEL] 更新育成数据 {\n"
            "  edu_store_info = {\n"
            "    items_data = {\n"
            "      { edu_item_id = 31204, edu_item_num = 1, edu_item_price = 130 },\n"
            "      { edu_item_id = 31202, edu_item_num = 1, edu_item_price = 150 },\n"
            "      { edu_item_id = 31076, edu_item_num = 2, edu_item_price = 60 }\n"
            "    }\n"
            "  }\n"
            "}\n"
        )
        esm.update_state_from_token(st, tok_refresh)
        self.assertEqual(st["item_restock_tbl"], {})
        self.assertEqual(st["store_cur_buy_cnt"], 0)

    def test_store_popup_close_keeps_store_feature_open_true(self):
        """任务 #9 回归：UI 关闭商店弹窗仅重置 store_open=False，绝不覆写服务端商店开放态 store_feature_open。"""
        st = esm.make_initial_state()
        self.assertFalse(st["store_open"])
        self.assertFalse(st["store_feature_open"])

        # 1) 服务端下发 edu_store_open_status = true：仅置 store_feature_open=True，不误将弹窗态 store_open 置 True
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  edu_store_info = {\n"
            "    edu_store_open_status = true,\n"
            "    items_data = {\n"
            "      { edu_item_id = 31027, edu_item_num = 2, edu_item_price = 30 }\n"
            "    }\n"
            "  }\n"
            "}\n",
        )
        self.assertTrue(st["store_feature_open"])
        self.assertFalse(st["store_open"])

        # 2) 打开商店弹窗：store_open=True, store_feature_open=True
        esm.update_ui_state_from_line(
            st,
            "[12-26 10:00:01]:[INFO] [UIManager] <color=cyan>OpenUIView</color> 1 true ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view\n",
        )
        self.assertTrue(st["store_open"])
        self.assertTrue(st["store_feature_open"])

        # 3) 关闭商店弹窗切回主界面：store_open=False，但 store_feature_open 必须保持 True！
        esm.update_ui_state_from_line(
            st,
            "[12-26 10:00:05]:[INFO] [UIManager] <color=cyan>CloseUIView</color> 1 ui.view.education.chapter.blizzard.edu_chapter_blizzard_store_view\n",
        )
        self.assertFalse(st["store_open"])
        self.assertTrue(st["store_feature_open"])
        snap = esm.clone_state_snapshot(st)
        self.assertFalse(snap["store_open"])
        self.assertTrue(snap["store_feature_open"])

        # 4) 服务端显式关店 edu_store_open_status = false：两者一并归 False
        esm.update_state_from_token(
            st,
            "[EDU_MODEL] 更新育成数据 {\n"
            "  edu_store_info = { edu_store_open_status = false }\n"
            "}\n",
        )
        self.assertFalse(st["store_feature_open"])
        self.assertFalse(st["store_open"])

    def test_zero_star_lamp_story_events_6101001_03_05_end_to_end(self):
        """回归 #58（致谢 Sebastian）：0★ 未觉醒薪火之灯 50/70/100 熟事件 6101001/03/05 全链路识别、估值、跳 OCR 与状态机记账。"""
        import ev_engine as ev
        import hud_badges as hb
        import live_coach as lc
        import story_visual_parser as svp

        st = esm.make_initial_state()
        st["chapter_cfg_id"] = 6
        st["exp_round"] = 11
        st["round"] = 1
        st["round_type"] = 1
        st["ps"] = 112
        st["ps_max"] = 130
        st["gold"] = 62
        st["has_lamp"] = True
        st["lamp_awake_level"] = 0
        st["lamp_break_level"] = 4
        st["lamp_trammel"] = 52
        st["in_story_choice"] = True
        st["props"] = {101: 621, 102: 813, 103: 797, 104: 544, 105: 461, 106: 499}
        st["prop_max"] = {101: 2107, 102: 2450, 103: 2416, 104: 2110, 105: 2256, 106: 2110}

        # 1) 0★ 灯里程碑路由至奇数版 6101001/03/05；同档触发后立即推进下一档且不重复触发
        info_50 = ev.get_blizzard_lamp_info(st)
        self.assertEqual(info_50["next_event"], 6101001)
        sched_50 = ev.get_upcoming_schedule_context(st)
        self.assertEqual(sched_50["lamp_next_event"], "6101001")
        self.assertEqual(sched_50["weekday_next_turn_heal"], 30)

        # 2) 三档 0★ 事件均输出 3 个竖排评分分支并跳过无数值胶囊 OCR
        db = lc.load_event_db()
        strat = {}
        for eid, ename, expected_b3_coins in (
            ("6101001", "薪火之灯-50熟练度", 30),
            ("6101003", "薪火之灯-70熟练度", 40),
            ("6101005", "薪火之灯-100熟练度", 40),
        ):
            self.assertFalse(svp.should_trigger_story_visual_ocr(eid, ename, st, db))
            adv = lc.evaluate_story_event(eid, ename, st, strat, db)
            opts = adv.get("scored_options") or []
            self.assertEqual(len(opts), 3, f"{eid} 应输出 3 个评分选项")
            self.assertEqual(
                hb.resolve_story_option_layout(eid, ename, len(opts)),
                "vertical_three_options",
            )
            by_idx = {str(o["b_idx"]): o for o in opts}
            self.assertIn(f"金币+{expected_b3_coins}", by_idx["3"].get("effects", ""))

        # 3) 状态机登记 6101001/03/05 全部进入 lamp_fired_events，且 1★+ 仍默认走偶数版 6101002
        esm.apply_load_story_event(st, "6101001", "薪火之灯-50熟练度")
        st["lamp_trammel"] = 72
        self.assertEqual(ev.get_blizzard_lamp_info(st)["next_event"], 6101003)
        esm.apply_load_story_event(st, "6101003", "薪火之灯-70熟练度")
        st["lamp_trammel"] = 100
        self.assertEqual(ev.get_blizzard_lamp_info(st)["next_event"], 6101005)
        esm.apply_load_story_event(st, "6101005", "薪火之灯-100熟练度")
        self.assertEqual(st["lamp_fired_events"], {"6101001", "6101003", "6101005"})
        self.assertIsNone(ev.get_blizzard_lamp_info(st)["next_event"])

        st_1s = dict(st, lamp_awake_level=1, lamp_trammel=52, lamp_fired_events=set())
        self.assertEqual(ev.get_blizzard_lamp_info(st_1s)["next_event"], 6101002)


if __name__ == "__main__":
    unittest.main()
