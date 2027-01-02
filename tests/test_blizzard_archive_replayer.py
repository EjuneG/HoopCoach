#!/usr/bin/env python3
"""雪原越冬合训（blizzard, ch7/ch6）归档隔离、回放器与老剧本 ch5 兼容性测试。"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import analyzer as az  # noqa: E402
import live_coach as lc  # noqa: E402
import run_replayer as rr  # noqa: E402


def _make_blizzard_train_block(
    *,
    chapter_cfg_id: int = 7,
    season_id: int = 2,
    exp_round: int = 1,
    round_type: int = 1,
    temperature: int = -30,
    lamp_trammel: int = 60,
    highlight_idx: int = 2,
    witch_burst: bool = False,
    include_team_building: bool = False,
) -> str:
    cmds_lines = []
    for idx in range(1, 7):
        base_v = 36 if idx == highlight_idx else 14
        stat_id = 100 + idx
        cmds_lines.append(
            f"[{idx}] = {{"
            f"before_bonus_property_tbl = {{ [1] = {{key = {stat_id},value = {base_v}}} }},"
            f"before_burst_property_tbl = {{}},"
            f"clone_supactor_tbl = {{}},"
            f"company_supactor_tbl = {{}},"
            f"company_teammate_tbl = {{}},"
            f"currency_tbl = {{ [1] = {{key = 23,value = 10}} }},"
            f"extra_train_player_type = {2 if idx == highlight_idx else 0},"
            f"fail_rate = 0,"
            f"idx = {idx},"
            f"npc_currency_tbl = {{ [1] = {{key = 23,value = 10}} }},"
            f"preview_temperature = {4 if idx == highlight_idx else 0},"
            f"ps = -15,"
            f"pt = 12,"
            f"train_type = {idx}"
            f"}}"
        )
    tier_sid = 9903400 if temperature <= -31 else (9903414 if temperature <= -21 else 9903421)
    states_entries = [
        f"{{operating_status = {1 if sid == tier_sid else 2}, round_num = -1, state_id = {sid}}}"
        for sid in (9903400, 9903414, 9903421)
    ]
    if witch_burst:
        states_entries.append("{operating_status = 1, round_num = 3, state_id = 9903300}")
    tb_line = (
        "  edu_team_building_data = { team_building_list = { "
        "[1] = {price = { {key = 1, value = 60} }, team_building_cfg_id = 30052, teammate_data_list = {}}, "
        "[2] = {price = { {key = 1, value = 100} }, team_building_cfg_id = 30003, teammate_data_list = {}}, "
        "[3] = {price = { {key = 1, value = 60} }, team_building_cfg_id = 30070, teammate_data_list = {}} "
        "} },\n"
        if include_team_building
        else ""
    )
    return (
        "[EDU_MODEL] 更新育成数据 {\n"
        f"  chapter_cfg_id = {chapter_cfg_id},\n"
        f"  season_id = {season_id},\n"
        f"  experience_round = {exp_round},\n"
        f"  round_type = {round_type},\n"
        f"  left_round = {max(0, (43 if chapter_cfg_id == 7 else 49) - exp_round)},\n"
        "  ps = 105,\n"
        "  ps_max = 130,\n"
        "  normal_store_buy_cnt = 5,\n"
        f"  temperature_data = {{ temperature = {temperature}, change_temperature = 0 }},\n"
        f"  witch_data = {{ is_burst = {'true' if witch_burst else 'false'} }},\n"
        f"  states = {{ {', '.join(states_entries)} }},\n"
        "  currency_list = { {key = 1,value = 180}, {key = 21,value = 12}, {key = 22,value = 8}, {key = 23,value = 15} },\n"
        "  initactor = {\n"
        "    cfg_id = 1041,\n"
        "    property_tbl = {\n"
        "      [1] = {key = 101,value = 1100},\n"
        "      [2] = {key = 102,value = 1400},\n"
        "      [3] = {key = 103,value = 1200},\n"
        "      [4] = {key = 104,value = 1150},\n"
        "      [5] = {key = 105,value = 1050},\n"
        "      [6] = {key = 106,value = 1100}\n"
        "    },\n"
        "    property_max_tbl = {\n"
        "      [1] = {key = 101,value = 1800},\n"
        "      [2] = {key = 102,value = 2200},\n"
        "      [3] = {key = 103,value = 2000},\n"
        "      [4] = {key = 104,value = 2000},\n"
        "      [5] = {key = 105,value = 1800},\n"
        "      [6] = {key = 106,value = 1800}\n"
        "    }\n"
        "  },\n"
        f"  supactor_dict = {{ [1] = {{awake_level = 3,break_level = 4,card_id = 9101,cfg_id = 11010,trammel = {lamp_trammel}}} }},\n"
        f"  train_cmds = {{ {', '.join(cmds_lines)} }},\n"
        f"{tb_line}"
        "}\n"
    )


def _make_synthetic_blizzard_run(
    *,
    chapter_cfg_id: int = 7,
    final_rank: int = 7350,
    witch_burst: bool = False,
) -> str:
    parts = [
        "[12-24 14:00:00]:[INFO]    request_call:    education.cs_start_education    {initactor_cfg_id = 1041}\n",
        _make_blizzard_train_block(
            chapter_cfg_id=chapter_cfg_id,
            exp_round=1,
            temperature=-33 if chapter_cfg_id == 7 else -35,
            lamp_trammel=20,
        ),
    ]
    # 16 个训练回合，中间穿插 1 次周日商店购买(31202 + 31222)、1 次扭蛋(12,17)、建筑升级与雪灯祭推送
    for turn in range(1, 17):
        temp = -33 + turn * 2 if chapter_cfg_id == 7 else -35 + turn * 2
        if temp > -12:
            temp = -12
        is_wb = witch_burst and turn >= 13
        parts.append(
            _make_blizzard_train_block(
                chapter_cfg_id=chapter_cfg_id,
                exp_round=turn,
                round_type=1,
                temperature=temp,
                lamp_trammel=min(100, 20 + turn * 6),
                witch_burst=is_wb,
            )
        )
        parts.append(f"request_call:    education.cs_train    {{cmd_idx = 2}}\n")
        parts.append(
            "dispatch:    education.sc_train_result_end    {\n"
            "  cmd_idx = 2,\n"
            "  code = 0,\n"
            "  multi = 200,\n"
            "  total_bonus = 240,\n"
            "}\n"
        )
        if turn == 5:
            b_court = 5 if chapter_cfg_id == 7 else 2
            parts.append(
                "dispatch:    education.sc_upgrade_building    {\n"
                f"  build_id = {b_court},\n"
                "  build_level = 3,\n"
                "  building_select_group_tbl = {...}\n"
                "}\n"
            )
            parts.append(
                "dispatch:    education.sc_upgrade_building    {\n"
                "  build_id = 1,\n"
                "  build_level = 1,\n"
                "  building_select_group_tbl = {...}\n"
                "}\n"
            )
        if turn == 13 and witch_burst:
            parts.append(
                "dispatch:    education.sc_refresh_witch_burst    {\n"
                "  burst_round_tbl = {...},\n"
                "  is_burst = true\n"
                "}\n"
            )
        if turn == 7:
            # 周末：先买招牌三明治 31202 与 0 元赠礼 31222，再进 12 号扭蛋机选 3 号蛋(30070)
            parts.append(
                _make_blizzard_train_block(
                    chapter_cfg_id=chapter_cfg_id,
                    exp_round=7,
                    round_type=2,
                    temperature=temp,
                    lamp_trammel=62,
                    include_team_building=True,
                )
            )
            parts.append("request_call:    education.cs_buy_edu_item    {buy_num = 1,store_item_id = 31202}\n")
            parts.append("request_call:    education.cs_buy_edu_item    {buy_num = 1,store_item_id = 31222}\n")
            parts.append("request_call:    education.cs_select_edu_activity    {building_cfg_id = 12,selection_cfg_id = 17}\n")
            parts.append("request_call:    education.cs_select_team_building    {\n  index = 3,\n  is_choose = true\n}\n")
        if turn == 14:
            # 另一个周末：公园休养 (9, 103)
            parts.append(
                _make_blizzard_train_block(
                    chapter_cfg_id=chapter_cfg_id,
                    exp_round=14,
                    round_type=2,
                    temperature=temp,
                    lamp_trammel=100,
                    witch_burst=is_wb,
                    include_team_building=True,
                )
            )
            parts.append("request_call:    education.cs_select_edu_activity    {building_cfg_id = 9,selection_cfg_id = 103}\n")

    # 结算包
    parts.append(
        "[12-24 14:25:00]:[INFO]    dispatch:    education.sc_education_result    {\n"
        f"  new_rank = {final_rank},\n"
        "}\n"
    )
    return "".join(parts)


class TestBlizzardArchiveReplayer(unittest.TestCase):
    def test_blizzard_archive_fields_gasha_shop_and_dispatch_sync(self):
        seg = _make_synthetic_blizzard_run(chapter_cfg_id=6, final_rank=7420, witch_burst=True)
        strat = lc.load_strategy("training_flow")
        res = az.build_single_run_archive(
            {"log": "blizz.txt", "end_log": "blizz.txt", "run_index": 1, "seg": seg},
            seq_no=1,
            lc=lc,
            strategy=strat,
        )
        self.assertIsNotNone(res)
        s = res["summary"]
        d = res["detail"]

        # 剧本与赛季隔离键
        self.assertEqual(s["chapter_cfg_id"], 6)
        self.assertEqual(s["season_id"], 2)
        self.assertEqual(d["chapter_cfg_id"], 6)
        self.assertEqual(d["season_id"], 2)

        # 雪原客观事实字段（含 sc_upgrade_building build_id=1 汇总等级与雪灯祭）
        self.assertEqual(s["final_temperature"], -12)
        self.assertEqual(s["final_temperature_tier"], "cold")
        self.assertEqual(s["building_levels"].get("1"), 1)
        self.assertEqual(s["building_levels"].get("2"), 3)
        self.assertEqual(s["building_levels_by_mat"].get("23"), 3)
        self.assertEqual(s["building_total_level"], 1)
        self.assertEqual(s["building_milestone_rounds"], {"court": {"3": 5}, "diner": {}, "camp": {}})
        self.assertNotIn("building_upgrade_events", s)
        self.assertEqual(len(d["building_upgrade_events"]), 2)
        self.assertTrue(s["has_lamp"])
        self.assertEqual(s["lamp_trammel"], 100)
        self.assertEqual(s["lamp_awake_level"], 3)
        self.assertEqual(s["lamp_break_level"], 4)
        self.assertEqual(s["lamp_max_turn"], 13)
        self.assertEqual(s["lamp_max_round"], 13)
        # 11010 薪火之灯必须被剔除出可暴击器材计数
        self.assertEqual(s["crit_equip_total"], 0)
        self.assertEqual(s["crit_maxed_total"], 0)
        self.assertEqual(s["crit_maxed_by_t12"], 0)
        self.assertEqual(s["crit_maxed_by_t15"], 0)
        self.assertTrue(s["witch_burst_triggered"])
        self.assertEqual(s["normal_store_buy_cnt"], 5)

        # 周末新建筑、雪原扭蛋选机与 31xxx 中文道具名（含 30052 笔记彩蛋识别与 30070 真实中文名）
        self.assertEqual(s["building_dist"].get("12"), 1)
        self.assertEqual(s["building_dist"].get("9"), 1)
        wk_gasha = next(w for w in d["weekend_timeline"] if w["chosen_act"] == [12, 17])
        self.assertEqual(wk_gasha["chosen_bldg_name"], "商业街")
        self.assertEqual(wk_gasha["gasha_picked"]["index"], 3)
        self.assertEqual(wk_gasha["gasha_picked"]["cfg_id"], 30070)
        self.assertIn("意识彩蛋", wk_gasha["gasha_picked"]["desc"])
        self.assertEqual(wk_gasha["bought_items"], ["招牌三明治(31202)", "买5赠礼(随机+20)(31222)"])
        self.assertTrue(s["note_egg_seen"])
        self.assertEqual(s["note_egg_seen_count"], 2)
        self.assertEqual(s["note_egg_picked_count"], 0)

        # 时间轴不出现假口哨文本
        self.assertTrue(all("哨子" not in t["whistle"] for t in d["weekday_timeline"]))
        self.assertTrue(any(t.get("witch_burst") for t in d["weekday_timeline"]))

        # 雪原 weekend_timeline.best_act 严禁混入老剧本建筑 ID (1/3/6/8)
        for wt in d["weekend_timeline"]:
            if wt.get("best_act") is not None:
                self.assertNotIn(wt["best_act"][0], (1, 3, 6, 8))
                self.assertIn(wt["best_act"][0], (0, 9, 10, 11, 12))

        # 显式校验 analyzer 与 run_replayer 优先消费 blizzard_best_act
        fake_wk_adv = {
            "day_tag": "第1周·周日(2/2)",
            "ps": 80,
            "gold": 120,
            "best_act": (1, 14),
            "blizzard_best_act": (9, 103),
            "best_ev": 60.0,
            "net_best_ev": 60.0,
            "base_keep_gold_ev": 0.0,
            "act_ev_map": {
                (1, 14): {"total_ev": 60.0, "net_total_ev": 60.0},
                (9, 103): {"total_ev": 60.0, "net_total_ev": 60.0},
            },
            "headline": "👑 首选：⛺营地大休(+90体)",
            "shop_one_line": "🛒 商店货架: ⚡无药",
        }
        with patch.object(lc, "evaluate_weekend_and_shop", return_value=fake_wk_adv):
            res_mock = az.build_single_run_archive(
                {"log": "blizz.txt", "end_log": "blizz.txt", "run_index": 1, "seg": seg},
                seq_no=1,
                lc=lc,
                strategy=strat,
            )
        self.assertIsNotNone(res_mock)
        wk_rest = next(w for w in res_mock["detail"]["weekend_timeline"] if w["chosen_act"] == [9, 103])
        self.assertEqual(wk_rest["best_act"], [9, 103])
        self.assertTrue(wk_rest["is_match"])

    def test_chapter_isolation_and_legacy_ch5_defaults(self):
        legacy_ch5_a = {
            "seq_no": 1, "run_id": "old_1", "log_tag": "old#1", "final_rank": 9600, "stat_sum": 9200,
            "min_stat": 1400, "max_stat": 1800, "capped_stats": [], "short_stats": [],
            "mgr_explosive": 12, "coach_match_pct": 80.0, "coach_top2_pct": 90.0,
            "avg_turn_ev_loss": 5.0, "weekend_match_pct": 80.0, "lineup": "老阵容A",
            "building_dist": {"6": 2, "3": 1, "8": 1, "1": 1},
        }
        legacy_ch5_b = {
            "seq_no": 2, "run_id": "old_2", "log_tag": "old#2", "final_rank": 8300, "stat_sum": 7950,
            "min_stat": 1100, "max_stat": 1600, "capped_stats": [], "short_stats": ["意识(1100)"],
            "mgr_explosive": 7, "coach_match_pct": 60.0, "coach_top2_pct": 75.0,
            "avg_turn_ev_loss": 12.0, "weekend_match_pct": 65.0, "lineup": "老阵容B",
            "building_dist": {"6": 1, "3": 1, "8": 1, "1": 2},
        }
        blizz_ch7 = {
            "seq_no": 3, "run_id": "b7_1", "log_tag": "b7#1", "chapter_cfg_id": 7, "season_id": 2,
            "final_rank": 9210, "stat_sum": 8860, "min_stat": 1212, "max_stat": 2023,
            "capped_stats": [], "short_stats": [], "mgr_explosive": 0,
            "coach_match_pct": 60.0, "coach_top2_pct": 75.0, "avg_turn_ev_loss": 8.0,
            "weekend_match_pct": 50.0, "lineup": "雪原普通阵容",
            "building_dist": {"12": 1, "11": 1, "10": 1, "9": 4},
            "final_temperature": -15, "final_temperature_tier": "cold",
            "building_levels_by_mat": {"21": 6, "22": 4, "23": 7}, "building_total_level": 5,
            "has_lamp": True, "lamp_trammel": 100,
        }
        blizz_ch6 = {
            "seq_no": 4, "run_id": "b6_1", "log_tag": "b6#1", "chapter_cfg_id": 6, "season_id": 2,
            "final_rank": 8732, "stat_sum": 8432, "min_stat": 996, "max_stat": 2210,
            "capped_stats": [], "short_stats": ["运控(996)"], "mgr_explosive": 0,
            "coach_match_pct": 52.0, "coach_top2_pct": 65.0, "avg_turn_ev_loss": 18.0,
            "weekend_match_pct": 40.0, "lineup": "雪原大师阵容",
            "building_dist": {"12": 2, "11": 1, "10": 2, "9": 1},
            "final_temperature": -18, "final_temperature_tier": "cold",
            "building_levels_by_mat": {"21": 8, "22": 5, "23": 9}, "building_total_level": 7,
            "has_lamp": True, "lamp_trammel": 100,
        }
        mixed = [legacy_ch5_a, legacy_ch5_b, blizz_ch7, blizz_ch6]

        # 缺省向后兼容
        self.assertEqual(az.get_run_chapter_id(legacy_ch5_a), 5)
        self.assertEqual(az.get_run_season_id(legacy_ch5_a), 1)
        self.assertEqual(az.get_run_chapter_id(blizz_ch7), 7)
        self.assertEqual(az.get_run_season_id(blizz_ch7), 2)

        # 严格隔离基线计算：ch5 均分不受雪原 9210 / 8732 影响
        base_ch5 = az.compute_chapter_baseline_stats(mixed, chapter_cfg_id=5)
        base_ch7 = az.compute_chapter_baseline_stats(mixed, chapter_cfg_id=7)
        base_ch6 = az.compute_chapter_baseline_stats(mixed, chapter_cfg_id=6)
        self.assertEqual(base_ch5["count"], 2)
        self.assertEqual(base_ch5["avg_rank"], 8950.0)
        self.assertEqual(base_ch7["count"], 1)
        self.assertEqual(base_ch7["avg_rank"], 9210.0)
        self.assertEqual(base_ch6["count"], 1)
        self.assertEqual(base_ch6["avg_rank"], 8732.0)

        groups = az.group_runs_by_chapter(mixed)
        self.assertEqual(set(groups.keys()), {(1, 5), (2, 7), (2, 6)})

        # 报告按剧本分组且雪原最新局不弹假经理爆发提示
        buf = io.StringIO()
        with redirect_stdout(buf):
            az.print_learning_report(mixed)
        out = buf.getvalue()
        self.assertIn("东部(ch5) · 历史 Top 2 标杆（组内共 2 局 · 均分 8950", out)
        self.assertIn("雪原普通(ch7) · 历史 Top 1 标杆（组内共 1 局 · 均分 9210", out)
        self.assertIn("雪原大师(ch6) · 历史 Top 1 标杆（组内共 1 局 · 均分 8732", out)
        self.assertIn("❄️ 雪原终态：终温 -18°C", out)
        self.assertNotIn("经理爆发：本局共触发 0 次", out)

    def test_run_replayer_consistency_and_replay_last_run(self):
        seg = _make_synthetic_blizzard_run(chapter_cfg_id=7, final_rank=7350, witch_burst=False)
        t_all, fs_all, wk_all, st_all = rr.parse_run_all_from_text(seg)
        t_sep, fs_sep = rr.parse_state_and_turns_from_text(seg, return_final_state=True)
        wk_sep = rr.parse_weekend_turns_from_text(seg)
        st_sep = rr.parse_story_turns_from_text(seg)

        self.assertEqual(len(t_all), len(t_sep))
        self.assertEqual(len(wk_all), len(wk_sep))
        self.assertEqual(len(st_all), len(st_sep))
        self.assertEqual(fs_all["chapter_cfg_id"], 7)
        self.assertEqual(fs_all["building_total_level"], fs_sep["building_total_level"])
        self.assertEqual(fs_all["building_total_level"], 1)
        self.assertEqual(wk_all[0]["chosen_gasha_idx"], wk_sep[0]["chosen_gasha_idx"])
        self.assertEqual(wk_all[0]["chosen_gasha_idx"], 3)
        self.assertEqual(wk_all[0]["bought_items"], ["招牌三明治(31202)", "买5赠礼(随机+20)(31222)"])

        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            os.makedirs(log_dir)
            with open(os.path.join(log_dir, "12_24___14_00_00___log.txt"), "w", encoding="utf-8") as fp:
                fp.write(seg)
            buf = io.StringIO()
            with patch.object(rr, "LOG_DIR", log_dir), redirect_stdout(buf):
                rr.replay_last_run(run_offset=1)
            out = buf.getvalue()
            self.assertIn("雪原普通(ch7)", out)
            self.assertIn("薪火之灯(3★4破·熟度100)", out)
            self.assertIn("终局温度: -12°C", out)
            self.assertIn("汇总Lv1", out)
            self.assertNotIn("哨子状态:", out)

            fake_wk_adv = {
                "day_tag": "第2周·周日(2/2)",
                "ps": 80,
                "gold": 120,
                "best_act": (1, 14),
                "blizzard_best_act": (9, 103),
                "best_ev": 60.0,
                "net_best_ev": 60.0,
                "base_keep_gold_ev": 0.0,
                "act_ev_map": {
                    (1, 14): {"total_ev": 60.0, "net_total_ev": 60.0},
                    (9, 103): {"total_ev": 60.0, "net_total_ev": 60.0},
                },
                "headline": "👑 首选：⛺营地大休(+90体)",
                "shop_one_line": "🛒 商店货架: ⚡无药",
            }
            buf2 = io.StringIO()
            with (
                patch.object(rr, "LOG_DIR", log_dir),
                patch.object(rr, "evaluate_weekend_and_shop", return_value=fake_wk_adv),
                redirect_stdout(buf2),
            ):
                rr.replay_last_run(run_offset=1)
            self.assertIn("周末路线一致率: 1/2 (50.0%)", buf2.getvalue())

    def test_blizzard_events_pass_fail_great_and_fallback(self):
        seg = (
            "dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 6,\n  change_temperature = -15,\n  code = 0,\n"
            "  ok = true,\n  result = 1,\n  round = 8,\n  temperature = -25\n}\n"
            "dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 6,\n  change_temperature = -15,\n  code = 0,\n"
            "  ok = true,\n  result = 1,\n  round = 8,\n  temperature = -25\n}\n"
            "dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 6,\n  change_temperature = -20,\n  code = 1,\n"
            "  ok = false,\n  result = 0,\n  round = 21,\n  temperature = -40\n}\n"
            "dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 6,\n  change_temperature = -20,\n  code = 0,\n"
            "  ok = true,\n  result = 2,\n  round = 21,\n  temperature = -30\n}\n"
            "dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 6,\n  change_temperature = -10,\n  code = 0,\n"
            "  ok = true,\n  result = 0,\n  round = 36,\n  temperature = -38\n}\n"
            "[12-24 19:00:00]:[INFO][EDU_BLIZZARD] 暴风雪结算    6    8    1\n"
        )
        evs = az._extract_blizzard_events(seg)
        self.assertEqual(len(evs), 3)
        self.assertEqual(
            evs[0],
            {
                "index": 1,
                "blizzard_id": 6,
                "exp_round": 8,
                "result": 1,
                "result_label": "成功",
                "temp_before": -10,
                "change_temperature": -15,
                "temp_after": -25,
            },
        )
        self.assertEqual(evs[1]["result"], 2)
        self.assertEqual(evs[1]["result_label"], "大成功")
        self.assertEqual(evs[1]["temp_before"], -10)
        self.assertEqual(evs[2]["result"], 0)
        self.assertEqual(evs[2]["result_label"], "失败")
        self.assertEqual(evs[2]["temp_before"], -28)
        self.assertEqual(evs[2]["temp_after"], -38)

        # 纯兜底日志 [EDU_BLIZZARD] 暴风雪结算
        fb_seg = (
            "[12-24 19:00:00]:[INFO][EDU_BLIZZARD] 暴风雪结算    4    8    1\n"
            "[12-24 19:10:00]:[INFO][EDU_BLIZZARD] 暴风雪结算    4    21    2\n"
            "[12-24 19:20:00]:[INFO][EDU_BLIZZARD] 暴风雪结算    4    36    0\n"
        )
        fb_evs = az._extract_blizzard_events(fb_seg)
        self.assertEqual([e["result_label"] for e in fb_evs], ["成功", "大成功", "失败"])
        self.assertEqual([e["exp_round"] for e in fb_evs], [8, 21, 36])
        self.assertIsNone(fb_evs[0]["temp_before"])

    def test_building_upgrade_events_milestones_and_stream_preservation(self):
        # 含重复包 + 跨回合温度锚点 + ch7/ch6 映射 + 流式过滤不丢包
        raw_log = (
            "[12-24 18:00:00]:[INFO] request_call:    education.cs_start_education    {initactor_cfg_id = 1041}\n"
            "[12-24 18:01:00]:[INFO][EDU_MODEL] 更新育成数据 {\n"
            "  experience_round = 8,\n"
            "  temperature_data = { temperature = -19, change_temperature = 0 },\n"
            "}\n"
            "[12-24 18:01:05]:[INFO] dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 5,\n  build_level = 3,\n  building_select_group_tbl = {}\n}\n"
            "[12-24 18:01:06]:[INFO] dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 5,\n  build_level = 3,\n  building_select_group_tbl = {}\n}\n"
            "[12-24 18:02:00]:[INFO] dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 4,\n  change_temperature = -12,\n  code = 0,\n"
            "  ok = true,\n  result = 1,\n  round = 8,\n  temperature = -31\n}\n"
            "[12-24 18:02:01]:[INFO][EDU_BLIZZARD] 暴风雪结算    4    8    1\n"
            "[12-24 18:10:00]:[INFO][EDU_MODEL] 更新育成数据 {\n"
            "  experience_round = 24,\n"
            "  temperature_data = { temperature = -16, change_temperature = 0 },\n"
            "}\n"
            "[12-24 18:10:05]:[INFO] dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 5,\n  build_level = 6,\n  building_select_group_tbl = {}\n}\n"
            "[12-24 18:10:06]:[INFO] dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 6,\n  build_level = 3,\n  building_select_group_tbl = {}\n}\n"
            "[12-24 18:10:07]:[INFO] dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 1,\n  build_level = 3,\n  building_select_group_tbl = {}\n}\n"
            "[12-24 18:20:00]:[INFO][EDU_MODEL] 更新育成数据 {\n"
            "  experience_round = 38,\n"
            "  temperature_data = { temperature = -14, change_temperature = 0 },\n"
            "}\n"
            "[12-24 18:20:05]:[INFO] dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 5,\n  build_level = 9,\n  building_select_group_tbl = {}\n}\n"
            "[12-24 18:20:06]:[INFO] dispatch:    education.sc_upgrade_building    {\n"
            "  build_id = 7,\n  build_level = 6,\n  building_select_group_tbl = {}\n}\n"
        )
        with tempfile.TemporaryDirectory() as td:
            lp = os.path.join(td, "stream_test.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write(raw_log)
            compact_runs = [ev[2] for ev in rr.iter_compact_runs_from_log_file(lp, need_prefix=False) if ev[0] == "run"]
        self.assertEqual(len(compact_runs), 1)
        compact = compact_runs[0]
        self.assertIn("education.cs_confirm_enter_blizzard", compact)
        self.assertIn("[EDU_BLIZZARD] 暴风雪结算", compact)
        self.assertIn("education.sc_upgrade_building", compact)

        b_evs = az._extract_blizzard_events(compact)
        self.assertEqual(len(b_evs), 1)
        self.assertEqual(b_evs[0]["exp_round"], 8)
        self.assertEqual(b_evs[0]["temp_before"], -19)

        u_evs, milestones = az._extract_building_upgrade_events(compact, ch_id=7)
        self.assertEqual(len(u_evs), 6)  # 重复的 (5, 3) 已去重
        self.assertEqual(
            u_evs[0],
            {
                "exp_round": 8,
                "temperature": -19,
                "build_id": 5,
                "role": "court",
                "label": "球场",
                "build_level": 3,
            },
        )
        self.assertEqual(u_evs[3]["role"], "summary")
        self.assertEqual(u_evs[3]["label"], "营地总览")
        self.assertEqual(
            milestones,
            {
                "court": {"3": 8, "6": 24, "9": 38},
                "diner": {"3": 24},
                "camp": {"3": 38, "6": 38},
            },
        )

    def test_lamp_exclusion_crit_counts_and_30052_pick_and_unknown_gasha_fallback(self):
        # 构造带 11010 薪火之灯 + 2 张可暴击器材(11001/11002) + 选中 30052 笔记蛋与未知 30999 蛋的对局
        parts = [
            "[12-24 14:00:00]:[INFO]    request_call:    education.cs_start_education    {initactor_cfg_id = 1041}\n"
        ]
        for turn in range(1, 17):
            lamp_tr = min(100, 10 + turn * 9)  # turn 10 -> 100 -> 归属 trigger turn 9
            eq1_tr = min(100, 20 + turn * 10)  # turn 8 -> 100 -> trigger turn 7 (<=12)
            eq2_tr = min(100, 10 + turn * 6)   # turn 15 -> 100 -> trigger turn 14 (<=15)
            blk = _make_blizzard_train_block(
                chapter_cfg_id=6,
                exp_round=turn,
                round_type=1,
                temperature=-20,
                lamp_trammel=lamp_tr,
            )
            sup_replacement = (
                "  supactor_dict = { "
                f"[1] = {{awake_level = 3,break_level = 4,card_id = 9101,cfg_id = 11010,trammel = {lamp_tr}}}, "
                f"[2] = {{awake_level = 3,break_level = 4,card_id = 9102,cfg_id = 11001,trammel = {eq1_tr}}}, "
                f"[3] = {{awake_level = 3,break_level = 4,card_id = 9103,cfg_id = 11002,trammel = {eq2_tr}}} "
                "},\n"
            )
            blk = blk.replace(
                f"  supactor_dict = {{ [1] = {{awake_level = 3,break_level = 4,card_id = 9101,cfg_id = 11010,trammel = {lamp_tr}}} }},\n",
                sup_replacement,
            )
            parts.append(blk)
            parts.append("request_call:    education.cs_train    {cmd_idx = 2}\n")
            parts.append("dispatch:    education.sc_train_result_end    {\n  cmd_idx = 2,\n  code = 0,\n  multi = 200,\n  total_bonus = 240,\n}\n")
            if turn == 7:
                # 选 1 号蛋 30052（笔记继承彩蛋）
                wk_blk = _make_blizzard_train_block(
                    chapter_cfg_id=6, exp_round=7, round_type=2, temperature=-20, lamp_trammel=lamp_tr, include_team_building=True
                )
                parts.append(wk_blk)
                parts.append("request_call:    education.cs_select_edu_activity    {building_cfg_id = 12,selection_cfg_id = 17}\n")
                parts.append("request_call:    education.cs_select_team_building    {\n  index = 1,\n  is_choose = true\n}\n")
            if turn == 14:
                # 选未实锤 30999 蛋
                wk_blk2 = _make_blizzard_train_block(
                    chapter_cfg_id=6, exp_round=14, round_type=2, temperature=-18, lamp_trammel=lamp_tr, include_team_building=True
                ).replace("team_building_cfg_id = 30070", "team_building_cfg_id = 30999")
                parts.append(wk_blk2)
                parts.append("request_call:    education.cs_select_edu_activity    {building_cfg_id = 12,selection_cfg_id = 17}\n")
                parts.append("request_call:    education.cs_select_team_building    {\n  index = 3,\n  is_choose = true\n}\n")
        parts.append(
            "dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 6,\n  change_temperature = -15,\n  code = 0,\n  ok = true,\n  result = 1,\n  round = 8,\n  temperature = -25\n}\n"
            "dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 6,\n  change_temperature = -20,\n  code = 0,\n  ok = true,\n  result = 2,\n  round = 21,\n  temperature = -21\n}\n"
            "dispatch:    education.cs_confirm_enter_blizzard    {\n"
            "  blizzard_id = 6,\n  change_temperature = -10,\n  code = 0,\n  ok = true,\n  result = 0,\n  round = 36,\n  temperature = -35\n}\n"
            "[12-24 14:25:00]:[INFO]    dispatch:    education.sc_education_result    {\n  new_rank = 8888,\n}\n"
        )
        seg = "".join(parts)
        strat = lc.load_strategy("training_flow")
        res = az.build_single_run_archive(
            {"log": "blizz_lamp.txt", "end_log": "blizz_lamp.txt", "run_index": 1, "seg": seg},
            seq_no=1,
            lc=lc,
            strategy=strat,
        )
        self.assertIsNotNone(res)
        s = res["summary"]
        d = res["detail"]

        # 仅统计 11001/11002 两张可暴击器材，排除 11010
        self.assertEqual(s["crit_equip_total"], 2)
        self.assertEqual(s["crit_maxed_total"], 2)
        self.assertEqual(s["crit_maxed_by_t12"], 1)
        self.assertEqual(s["crit_maxed_by_t15"], 2)
        self.assertNotIn("11010", s["equip_max_turns"])
        self.assertEqual(s["lamp_max_turn"], 9)
        self.assertEqual(s["lamp_max_round"], 9)

        # 30052 选中计数与中文描述 + 30999 安全回退
        self.assertTrue(s["note_egg_seen"])
        self.assertEqual(s["note_egg_picked_count"], 1)
        g_list = [w["gasha_picked"] for w in d["weekend_timeline"] if w.get("gasha_picked")]
        self.assertEqual(len(g_list), 2)
        self.assertEqual(g_list[0]["cfg_id"], 30052)
        self.assertIn("笔记", g_list[0]["desc"])
        self.assertEqual(g_list[1]["cfg_id"], 30999)
        self.assertEqual(g_list[1]["desc"], "雪原扭蛋#30999")

        # 暴风雪三态统计
        self.assertEqual(s["blizzard_total_count"], 3)
        self.assertEqual(s["blizzard_pass_count"], 2)
        self.assertEqual(s["blizzard_great_count"], 1)
        self.assertEqual(s["blizzard_fail_count"], 1)

    def test_note_cold_resist_and_unknown_318_499_auto_capture(self):
        note_seg = (
            "[EDU_MODEL] 更新育成数据 {\n"
            "  experience_round = 1,\n"
            "  edu_note_list = {\n"
            "    { note_data = { note_score = 4200, note_rank = 22, entry = {\n"
            "      [1] = { entry_id = 315, entry_star_id = 3 },\n"
            "      [2] = { entry_id = 325, entry_star_id = 3 },\n"
            "      [3] = { entry_id = 501, entry_star_id = 2 }\n"
            "    } } },\n"
            "    { note_data = { note_score = 3900, note_rank = 20, entry = {\n"
            "      [1] = { entry_id = 330, entry_star_id = 2 },\n"
            "      [2] = { entry_id = 10022, entry_star_id = 3 }\n"
            "    } } }\n"
            "  }\n"
            "}\n"
            "[EDU_MODEL] 更新育成数据 { experience_round = 18 }\n"
            "[EDU_MODEL]_SwitchState 进入状态:    15    {\n"
            "  note_effect_result_list = { { note_effect_list = {\n"
            "    [1] = { effect_value = 30, entry_id = 315, star_id = 3 },\n"
            "    [2] = { effect_type = 7, effect_key = 9001, entry_id = 325, star_id = 3 },\n"
            "    [3] = { effect_type = 6, entry_id = 501, star_id = 2 }\n"
            "  } } }\n"
            "}\n"
            "[EDU_MODEL] 更新育成数据 { experience_round = 36 }\n"
            "[EDU_MODEL]_SwitchState 进入状态:    15    {\n"
            "  note_effect_result_list = { { note_effect_list = {\n"
            "    [1] = { effect_type = 7, effect_value = 2, entry_id = 330, star_id = 2 }\n"
            "  } } }\n"
            "}\n"
        )
        # 1) 向后兼容：默认 3 元组不破坏既有调用方
        scores, ranks, sp_stars = az._extract_opening_notes(note_seg)
        self.assertEqual(scores, [4200, 3900])
        self.assertEqual(ranks, [22, 20])
        self.assertEqual(sp_stars, [3, 0])

        # 2) 默认 SNOW_RESIST_ENTRY_IDS=(319, 320)（已验真 5 阶金/6 阶红）时：未收录的 325 & 330 仍由 318..499 自动捕获器客观落盘
        self.assertEqual(az.SNOW_RESIST_ENTRY_IDS, (319, 320))
        cr_default = az._extract_note_cold_resist_stats(note_seg)
        self.assertEqual(cr_default["carry_stars"], 0)
        self.assertEqual(cr_default["trigger_stars"], 0)
        self.assertEqual(cr_default["events"], [])
        self.assertIsNone(cr_default["skill_level"])
        self.assertEqual(cr_default["extra_carry_stars"], 5)
        self.assertEqual(cr_default["extra_trigger_stars"], 5)
        self.assertEqual(cr_default["extra_trigger_count"], 2)
        self.assertEqual(len(cr_default["extra_events"]), 2)
        self.assertEqual(cr_default["extra_events"][0]["exp_round"], 18)
        self.assertEqual(cr_default["extra_events"][0]["items"][0]["entry_id"], 325)
        self.assertIsNone(cr_default["extra_events"][0]["items"][0]["effect_value"])

        # 2b) 实机验真的 319(5阶金) / 320(6阶红) 与 entry_type=104 双轨直接归入 cold_resist
        verified_seg = (
            "[EDU_MODEL] 更新育成数据 {\n"
            "  experience_round = 1,\n"
            "  edu_note_list = {\n"
            "    { note_data = { note_score = 4300, note_rank = 23, entry = {\n"
            "      [1] = { entry_id = 320, entry_star_id = 3, entry_type = 104 }\n"
            "    } } },\n"
            "    { note_data = { note_score = 3800, note_rank = 19, entry = {\n"
            "      [1] = { entry_id = 319, entry_star_id = 2 }\n"
            "    } } }\n"
            "  }\n"
            "}\n"
            "[EDU_MODEL] 更新育成数据 { experience_round = 18 }\n"
            "[EDU_MODEL]_SwitchState 进入状态:    15    {\n"
            "  note_effect_result_list = { { note_effect_list = {\n"
            "    [1] = { effect_type = 7, effect_value = 3, entry_id = 320, star_id = 3 }\n"
            "  } } }\n"
            "}\n"
        )
        _, _, _, v_cold = az._extract_opening_notes(verified_seg, include_cold_resist=True)
        self.assertEqual(v_cold, [3, 2])
        cr_verified = az._extract_note_cold_resist_stats(verified_seg)
        self.assertEqual(cr_verified["carry_count"], 2)
        self.assertEqual(cr_verified["carry_stars"], 5)
        self.assertEqual(cr_verified["trigger_count"], 1)
        self.assertEqual(cr_verified["trigger_stars"], 3)
        self.assertEqual(cr_verified["extra_carry_stars"], 0)

        # 原有经理的超能力零回归
        sp_stats = az._extract_note_superpower_stats(note_seg)
        self.assertEqual(sp_stats["carry_stars"], 3)
        self.assertEqual(sp_stats["trigger_stars"], 3)

        # 3) 当未来填实机 SNOW_RESIST_ENTRY_IDS=(325,) 后：325 归入 cold_resist，不与 extra 重复计数
        with patch.object(az, "SNOW_RESIST_ENTRY_IDS", (325,)):
            _, _, _, cold_stars = az._extract_opening_notes(note_seg, include_cold_resist=True)
            self.assertEqual(cold_stars, [3, 0])
            cr_known = az._extract_note_cold_resist_stats(note_seg)
            self.assertEqual(cr_known["carry_count"], 1)
            self.assertEqual(cr_known["carry_stars"], 3)
            self.assertEqual(cr_known["trigger_count"], 1)
            self.assertEqual(cr_known["trigger_stars"], 3)
            self.assertEqual(cr_known["settle_count"], 2)
            self.assertEqual(len(cr_known["events"]), 2)
            self.assertEqual(cr_known["events"][0]["stars"], 3)
            self.assertEqual(cr_known["events"][1]["stars"], 0)
            self.assertEqual(cr_known["extra_carry_stars"], 2)
            self.assertEqual(cr_known["extra_trigger_stars"], 2)
            self.assertEqual(cr_known["extra_trigger_count"], 1)

    def test_ch5_zero_regression_and_schema_v11_summary_stripping(self):
        self.assertGreaterEqual(az.MANIFEST_SCHEMA_VERSION, 12)
        # 构造最小 ch5 东部局，确保无任何雪原专有字段污染
        parts = [
            "[12-20 12:00:00]:[INFO]    request_call:    education.cs_start_education    {initactor_cfg_id = 1041}\n"
        ]
        for turn in range(1, 17):
            cmds_lines = []
            for idx in range(1, 7):
                stat_id = 100 + idx
                cmds_lines.append(
                    f"[{idx}] = {{ before_bonus_property_tbl = {{ [1] = {{key = {stat_id},value = 20}} }}, "
                    f"company_supactor_tbl = {{}}, company_teammate_tbl = {{}}, fail_rate = 0, idx = {idx}, ps = -15, pt = 10, train_type = {idx} }}"
                )
            parts.append(
                "[EDU_MODEL] 更新育成数据 {\n"
                f"  experience_round = {turn},\n  round_type = 1,\n  left_round = {49 - turn},\n"
                "  ps = 100,\n  ps_max = 120,\n  currency_list = { {key = 1,value = 150} },\n"
                "  initactor = { cfg_id = 1041, property_tbl = { "
                "[1] = {key = 101,value = 1200}, [2] = {key = 102,value = 1200}, [3] = {key = 103,value = 1200}, "
                "[4] = {key = 104,value = 1200}, [5] = {key = 105,value = 1200}, [6] = {key = 106,value = 1200} }, "
                "property_max_tbl = { [1] = {key = 101,value = 1600}, [2] = {key = 102,value = 1600}, [3] = {key = 103,value = 1600}, "
                "[4] = {key = 104,value = 1600}, [5] = {key = 105,value = 1600}, [6] = {key = 106,value = 1600} } },\n"
                f"  train_cmds = {{ {', '.join(cmds_lines)} }},\n"
                "}\n"
                "request_call:    education.cs_train    {cmd_idx = 1}\n"
                "dispatch:    education.sc_train_result_end    {\n  cmd_idx = 1,\n  code = 0,\n  multi = 100,\n  total_bonus = 100,\n}\n"
            )
        parts.append(
            "[12-20 12:30:00]:[INFO]    dispatch:    education.sc_education_result    {\n  new_rank = 7600,\n}\n"
        )
        ch5_seg = "".join(parts)
        blizz_seg = _make_synthetic_blizzard_run(chapter_cfg_id=6, final_rank=7420, witch_burst=True)

        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            runs_dir = os.path.join(td, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir)
            os.makedirs(arch_dir)
            with open(os.path.join(log_dir, "12_20___12_00_00___log.txt"), "w", encoding="utf-8") as f:
                f.write(ch5_seg)
            with open(os.path.join(log_dir, "12_24___14_00_00___log.txt"), "w", encoding="utf-8") as f:
                f.write(blizz_seg)

            with (
                patch.object(az, "LOG_DIR", log_dir),
                patch.object(az, "RUNS_DIR", runs_dir),
                patch.object(az, "ARCHIVE_DIR", arch_dir),
                patch.object(az, "MANIFEST_PATH", os.path.join(runs_dir, "archive_manifest.json")),
                patch.object(az, "OUT_PATH", os.path.join(runs_dir, "detailed_runs.json")),
            ):
                runs = az.extract_all_runs(force_rebuild=True)
                self.assertEqual(len(runs), 2)
                ch5_s = next(r for r in runs if r["chapter_cfg_id"] == 5)
                blz_s = next(r for r in runs if r["chapter_cfg_id"] == 6)

                # ch5 零雪原污染
                for k in ("blizzard_events", "building_milestone_rounds", "building_upgrade_events", "lamp_max_turn", "lamp_max_round"):
                    self.assertNotIn(k, ch5_s)
                self.assertEqual(ch5_s["note_cold_resist_carry_stars"], 0)
                self.assertEqual(ch5_s["note_extra_scenario_carry_stars"], 0)

                # summary 与二次增量复用均严格剔除 detail-only 事件数组
                for detail_key in ("building_upgrade_events", "note_cold_resist_events", "note_extra_scenario_events"):
                    self.assertNotIn(detail_key, blz_s)
                # 删掉 ch5 原始日志触发 Step 3 历史归档召回路径，验证同样剔除 detail-only 键
                os.remove(os.path.join(log_dir, "12_20___12_00_00___log.txt"))
                runs_reload = az.extract_all_runs(force_rebuild=True)
                self.assertEqual(len(runs_reload), 2)
                for r in runs_reload:
                    for detail_key in ("building_upgrade_events", "note_cold_resist_events", "note_extra_scenario_events"):
                        self.assertNotIn(detail_key, r)

    def test_extract_all_runs_tail_append_fast_path_and_seg_sig_reuse(self):
        """验证活跃日志纯追加非结算内容走 O(delta) 快通道零重算，新结算第 2 局仅算新局、已完赛第 1 局按 seg_sig 零重写复用。"""
        seg1 = _make_synthetic_blizzard_run(chapter_cfg_id=6, final_rank=7420, witch_burst=True)
        seg2 = _make_synthetic_blizzard_run(chapter_cfg_id=6, final_rank=8120, witch_burst=False)

        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            runs_dir = os.path.join(td, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir)
            os.makedirs(arch_dir)
            active_log = os.path.join(log_dir, "12_24___18_00_00___log.txt")
            with open(active_log, "w", encoding="utf-8") as f:
                f.write(seg1)

            manifest_fp = os.path.join(runs_dir, "archive_manifest.json")
            out_fp = os.path.join(runs_dir, "detailed_runs.json")
            with (
                patch.object(az, "LOG_DIR", log_dir),
                patch.object(az, "RUNS_DIR", runs_dir),
                patch.object(az, "ARCHIVE_DIR", arch_dir),
                patch.object(az, "MANIFEST_PATH", manifest_fp),
                patch.object(az, "OUT_PATH", out_fp),
            ):
                runs1 = az.extract_all_runs()
                self.assertEqual(len(runs1), 1)
                self.assertEqual(runs1[0]["final_rank"], 7420)
                r1_arch = os.path.join(arch_dir, f"{runs1[0]['run_id']}.json")
                self.assertTrue(os.path.isfile(r1_arch))

                out_mtime_1 = os.stat(out_fp).st_mtime_ns
                r1_mtime_1 = os.stat(r1_arch).st_mtime_ns

                # 1. 活跃日志尾部追加大量非结算大厅/战斗噪声 -> 命中尾部快速通道，零重算且不覆写 detailed_runs 与 r1 归档
                with open(active_log, "a", encoding="utf-8") as f:
                    for i in range(50):
                        f.write(f"[12-24 18:30:{i % 60:02d}]:[INFO] [Lobby] heartbeat tick {i}\n")

                with patch.object(
                    az,
                    "build_single_run_archive",
                    side_effect=AssertionError("non-settling tail append must skip build_single_run_archive"),
                ):
                    runs_noop = az.extract_all_runs()
                self.assertEqual(len(runs_noop), 1)
                self.assertEqual(os.stat(out_fp).st_mtime_ns, out_mtime_1)
                self.assertEqual(os.stat(r1_arch).st_mtime_ns, r1_mtime_1)

                # 2. 同一份活跃日志尾部追加第 2 局完整结算 -> 第 1 局按 seg_sig 零重写复用，仅构建第 2 局
                with open(active_log, "a", encoding="utf-8") as f:
                    f.write(seg2)

                orig_build = az.build_single_run_archive
                built_indices = []

                def _spy_build(item, seq_no, lc_mod, strategy, **kwargs):
                    built_indices.append(item["run_index"])
                    return orig_build(item, seq_no, lc_mod, strategy, **kwargs)

                with patch.object(az, "build_single_run_archive", side_effect=_spy_build):
                    runs2 = az.extract_all_runs()

                self.assertEqual(len(runs2), 2)
                self.assertEqual(built_indices, [2], "已完赛的第 1 局应直接复用，仅重建新完赛的第 2 局")
                self.assertEqual(os.stat(r1_arch).st_mtime_ns, r1_mtime_1, "已完赛第 1 局归档文件不应被覆盖写盘")
                self.assertEqual(sorted(r["final_rank"] for r in runs2), [7420, 8120])

    def test_nogami_friday_weekday_outing_captured_without_slot_false_positive(self):
        """第 4 刀回归：run_replayer 补采野上周五额外出行 (round_type=1) 进 weekend_timeline，同时绝不误录常规平日训练与老虎机特殊扭蛋。"""
        parts = [
            "request_call:    education.cs_start_education    {chapter_cfg_id = 6}\n",
        ]
        # R1~R3 常规平日训练 + R4 老虎机特殊扭蛋 (20001) -> 绝不可录入 weekend_turns
        for er_i in (1, 2, 3):
            parts.append(_make_blizzard_train_block(chapter_cfg_id=6, exp_round=er_i, round_type=1, temperature=-28))
            parts.append("request_call:    education.cs_train    {cmd_idx = 1}\n")
        parts.extend([
            _make_blizzard_train_block(chapter_cfg_id=6, exp_round=4, round_type=1, temperature=-25, include_team_building=True)
            .replace("team_building_cfg_id = 30052", "team_building_cfg_id = 20001")
            .replace("team_building_cfg_id = 30065", "team_building_cfg_id = 20002")
            .replace("team_building_cfg_id = 30070", "team_building_cfg_id = 20003"),
            "request_call:    education.cs_train    {cmd_idx = 1}\n",
            # R5 周五野上额外出行 (round_type=1, 常规 30xxx 扭蛋池): 先看商业街再退出，改选重打工 (10, 105)
            _make_blizzard_train_block(chapter_cfg_id=6, exp_round=5, round_type=1, temperature=-18, include_team_building=True),
            "request_call:    education.cs_select_edu_activity    {building_cfg_id = 12,selection_cfg_id = 17}\n",
            "request_call:    education.cs_exit_state    {state = 11}\n",
            "request_call:    education.cs_select_edu_activity    {building_cfg_id = 10,selection_cfg_id = 105}\n",
            # R6 周六正常外出选商业街买 1 号蛋
            _make_blizzard_train_block(chapter_cfg_id=6, exp_round=6, round_type=2, temperature=-16, include_team_building=True),
            "request_call:    education.cs_select_edu_activity    {building_cfg_id = 12,selection_cfg_id = 17}\n",
            "request_call:    education.cs_select_team_building    {\n  index = 1,\n  is_choose = true\n}\n",
        ])
        for er_i in range(8, 22):
            parts.append(_make_blizzard_train_block(chapter_cfg_id=6, exp_round=er_i, round_type=1, temperature=-16))
            parts.append("request_call:    education.cs_train    {cmd_idx = 2}\n")
        parts.append("[12-27 01:00:00]:[INFO]    dispatch:    education.sc_education_result    {\n  new_rank = 9999,\n}\n")
        seg = "".join(parts)
        _, _, wk_all, _ = rr.parse_run_all_from_text(seg)
        wk_only = rr.parse_weekend_turns_from_text(seg)
        self.assertEqual(len(wk_all), 2)
        self.assertEqual(len(wk_only), 2)
        self.assertEqual(wk_all[0]["state"]["exp_round"], 5)
        self.assertEqual(wk_all[0]["state"]["round_type"], 1)
        self.assertTrue(wk_all[0]["state"]["weekday_outing"])
        self.assertEqual(wk_all[0]["chosen_act"], (10, 105))
        self.assertEqual(wk_all[1]["state"]["exp_round"], 6)
        self.assertEqual(wk_all[1]["chosen_act"], (12, 17))
        self.assertEqual(wk_only[0]["chosen_act"], (10, 105))

        res = az.build_single_run_archive(
            {"log": "nogami_fri.txt", "end_log": "nogami_fri.txt", "run_index": 1, "seg": seg},
            seq_no=1,
            lc=lc,
            strategy=lc.load_strategy("gacha_flow"),
        )
        self.assertIsNotNone(res)
        tl = res["detail"]["weekend_timeline"]
        self.assertEqual(len(tl), 2)
        self.assertTrue(tl[0]["is_weekday_outing"])
        self.assertEqual(tl[0]["day_tag"], "第1周·周五外出(野上)")
        self.assertFalse(tl[1]["is_weekday_outing"])


if __name__ == "__main__":
    unittest.main()
