#!/usr/bin/env python3
"""Regression tests for analyzer.py data accuracy and multi-file log stitching."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import analyzer as az  # noqa: E402
import live_coach as lc  # noqa: E402


def _make_train_cmds_block(
    *,
    exp_round: int = 1,
    round_type: int = 1,
    weekend_train: bool = False,
    trammel_map: dict[int, int] | None = None,
    highlight_idx: int = 1,
) -> str:
    """Construct a compact [EDU_MODEL] block with 6 train_cmds and optional card trammel."""
    trammel_map = trammel_map or {5001: 40, 5002: 40}
    sup_dict_entries = ", ".join(
        f"[{i}] = {{awake_level = 1,break_level = 4,card_id = {cid},cfg_id = {16000 + i},trammel = {val}}}"
        for i, (cid, val) in enumerate(trammel_map.items(), 1)
    )
    cmds_lines = []
    for idx in range(1, 7):
        base_v = 30 if idx == highlight_idx else 10
        stat_id = 100 + idx
        cmds_lines.append(
            f"[{idx}] = {{"
            f"before_bonus_property_tbl = {{ [1] = {{key = {stat_id},value = {base_v}}} }},"
            f"company_supactor_tbl = {{}},"
            f"company_teammate_tbl = {{}},"
            f"fail_rate = 0,"
            f"idx = {idx},"
            f"is_edu_manager = false,"
            f"ps = -15,"
            f"pt = 10,"
            f"train_type = {idx}"
            f"}}"
        )
    wt_flag = "true" if weekend_train else "false"
    extra_train_cmds = (
        f"  train_cmds = {{ {', '.join(cmds_lines)} }},\n"
        + ("  team_building_list = { {building_cfg_id = 1} },\n" if round_type == 2 else "")
    )
    return (
        "[EDU_MODEL] 更新育成数据 {\n"
        f"  experience_round = {exp_round},\n"
        f"  round_type = {round_type},\n"
        f"  weekend_train = {wt_flag},\n"
        "  ps = 110,\n"
        "  ps_max = 130,\n"
        "  currency_list = { {key = 1,value = 200} },\n"
        "  initactor = {\n"
        "    cfg_id = 1046,\n"
        "    property_tbl = {\n"
        "      [1] = {key = 101,value = 500},\n"
        "      [2] = {key = 102,value = 600},\n"
        "      [3] = {key = 103,value = 400},\n"
        "      [4] = {key = 104,value = 450},\n"
        "      [5] = {key = 105,value = 420},\n"
        "      [6] = {key = 106,value = 410}\n"
        "    },\n"
        "    property_max_tbl = {\n"
        "      [1] = {key = 101,value = 1800},\n"
        "      [2] = {key = 102,value = 1800},\n"
        "      [3] = {key = 103,value = 1800},\n"
        "      [4] = {key = 104,value = 1800},\n"
        "      [5] = {key = 105,value = 1800},\n"
        "      [6] = {key = 106,value = 1800}\n"
        "    }\n"
        "  },\n"
        f"  supactor_dict = {{ {sup_dict_entries} }},\n"
        f"{extra_train_cmds}"
        "}\n"
    )


def _make_opening_notes_block(scores: tuple[int, int, int] = (690, 606, 690)) -> str:
    return (
        "[EDU_MODEL] 更新育成数据 {\n"
        "  borrow_note_info = {\n"
        f"    note_data = {{ note_score = {scores[0]} }}\n"
        "  },\n"
        "  edu_note_list = {\n"
        f"    [1] = {{ note_data = {{ note_score = {scores[1]} }} }},\n"
        f"    [2] = {{ note_data = {{ note_score = {scores[2]} }} }}\n"
        "  }\n"
        "}\n"
    )


def _make_synthetic_run_text() -> str:
    parts = ["request_call:    education.cs_start_education    {initactor_cfg_id = 1046}\n"]
    # 超过 45KB 前置噪声，验证 note_scores 不被 seg[:45000] 截断
    parts.append("#" + ("x" * 52000) + "\n")
    parts.append(_make_opening_notes_block((690, 606, 685)))
    # 后续另一个 [EDU_MODEL] 笔记快照不应导致 note_scores 重复
    parts.append(_make_opening_notes_block((999, 999, 999)))

    # 16 个训练回合：第 1~14 训为平日（100% 跟随首选 highlight_idx），
    # 第 15~16 训为周六加训（weekend_train=True，故意选非最优按钮 6 号，验证不污染平日 coach_match_pct）
    # 其中第 3 训把 5001(16001) 从 85 推至 100（在第 4 训前快照体现），
    # 第 16 训（最后一训）把 5002(16002) 从 90 推至 100（在 final_st 体现）。
    for turn in range(1, 17):
        if turn <= 14:
            tram_5001 = 100 if turn >= 4 else 85
            tram_5002 = 90
            hi = (turn % 5) + 1
            parts.append(
                _make_train_cmds_block(
                    exp_round=turn,
                    round_type=1,
                    weekend_train=False,
                    trammel_map={5001: tram_5001, 5002: tram_5002},
                    highlight_idx=hi,
                )
            )
            parts.append(f"request_call:    education.cs_train    {{cmd_idx = {hi}}}\n")
        else:
            parts.append(
                _make_train_cmds_block(
                    exp_round=13 if turn == 15 else 20,
                    round_type=2,
                    weekend_train=True,
                    trammel_map={5001: 100, 5002: 90},
                    highlight_idx=1,
                )
            )
            parts.append("request_call:    education.cs_train    {cmd_idx = 6}\n")

    # 老虎机（同时覆盖 slot_id 与 slot_machine_id）
    parts.append("request_call:    education.cs_select_edu_slot_machines    {slot_id = 63}\n")
    parts.append("request_call:    education.cs_select_edu_slot_machines    {slot_machine_id = 61}\n")

    # 终局快照：5002 在第 16 训后满 100，并结算 new_rank
    parts.append(
        _make_train_cmds_block(
            exp_round=49,
            round_type=1,
            weekend_train=False,
            trammel_map={5001: 100, 5002: 100},
            highlight_idx=1,
        )
    )
    parts.append("new_rank = 9650\n")
    return "".join(parts)


class TestAnalyzerRegression(unittest.TestCase):
    def test_parse_train_cmd_block_single_definition_and_importable(self):
        self.assertTrue(hasattr(az, "parse_train_cmd_block"))
        self.assertIs(lc.parse_train_cmd_block, az.parse_train_cmd_block)
        cmds = az.parse_train_cmd_block(_make_train_cmds_block(highlight_idx=2))
        self.assertEqual(len(cmds), 6)
        self.assertEqual(cmds[1]["total_stat_gain"], 30)

    def test_analyzer_fixes_slot_notes_trammel_and_weekend_split(self):
        seg = _make_synthetic_run_text()
        strat = lc.load_strategy("training_flow")
        res = az.build_single_run_archive(
            {"log": "test.txt", "end_log": "test.txt", "run_index": 1, "seg": seg},
            seq_no=1,
            lc=lc,
            strategy=strat,
        )
        self.assertIsNotNone(res)
        s = res["summary"]
        d = res["detail"]

        # 1. slot_machine_ids 兼容 slot_id 与 slot_machine_id
        self.assertEqual(s["slot_machine_ids"], [63, 61])
        self.assertEqual(s["slot_machines"], 2)

        # 2. note_scores 不受 45KB 截断且仅采 edu_note_list 两本（排除 borrow_note_info 重复）
        self.assertEqual(s["note_scores"], [606, 685])

        # 3. equip_max_turns 消除晚记 1 训偏移，且记录 equip_max_rounds
        self.assertEqual(s["equip_max_turns"]["16001"], 3)
        self.assertEqual(s["equip_max_turns"]["16002"], 16)
        self.assertEqual(s["equip_max_rounds"]["16001"], 3)
        self.assertEqual(s["equip_max_rounds"]["16002"], 20)

        # 4. 周六加训不污染平日 coach_match_pct，且完整保留 train_count 兼容与拆分字段
        self.assertEqual(s["train_count"], 16)
        self.assertEqual(s["weekday_train_count"], 14)
        self.assertEqual(s["weekend_train_count"], 2)
        self.assertEqual(s["coach_match_pct"], 100.0)
        self.assertEqual(s["weekend_count"], 2)
        self.assertEqual(sum(1 for r in d["weekday_timeline"] if r["is_weekend_train"]), 2)
        self.assertTrue(all(sub["turn_no"] not in (15, 16) for sub in d["top_suboptimal_turns"]))

    def test_multifile_mtime_sort_and_three_file_incremental_stitch(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            runs_dir = os.path.join(tmp, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir)
            os.makedirs(arch_dir)

            f1 = os.path.join(log_dir, "12_31___23_50_00___log.txt")
            f2 = os.path.join(log_dir, "01_01___00_10_00___log.txt")
            f3 = os.path.join(log_dir, "01_01___01_00_00___log.txt")

            seg1 = [
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1046}\n",
                _make_opening_notes_block((680, 610, 620)),
            ]
            for turn in range(1, 7):
                seg1.append(_make_train_cmds_block(exp_round=turn, trammel_map={5001: 50, 5002: 50}, highlight_idx=1))
                seg1.append("request_call:    education.cs_train    {cmd_idx = 1}\n")

            seg2 = ["request_call:    education.cs_restore_education    {}\n"]
            for turn in range(7, 13):
                seg2.append(_make_train_cmds_block(exp_round=turn, trammel_map={5001: 80, 5002: 80}, highlight_idx=2))
                seg2.append("request_call:    education.cs_train    {cmd_idx = 2}\n")

            seg3 = ["request_call:    education.cs_restore_education    {}\n"]
            for turn in range(13, 17):
                seg3.append(_make_train_cmds_block(exp_round=turn, trammel_map={5001: 100, 5002: 95}, highlight_idx=3))
                seg3.append("request_call:    education.cs_train    {cmd_idx = 3}\n")
            seg3.append("request_call:    education.cs_select_edu_slot_machines    {slot_id = 62}\n")
            seg3.append("new_rank = 9123\n")

            with patch.object(az, "LOG_DIR", log_dir), \
                 patch.object(az, "RUNS_DIR", runs_dir), \
                 patch.object(az, "ARCHIVE_DIR", arch_dir), \
                 patch.object(az, "MANIFEST_PATH", os.path.join(runs_dir, "archive_manifest.json")), \
                 patch.object(az, "OUT_PATH", os.path.join(runs_dir, "detailed_runs.json")):
                with open(f1, "w", encoding="utf-8") as fp:
                    fp.write("".join(seg1))
                with open(f2, "w", encoding="utf-8") as fp:
                    fp.write("".join(seg2))
                os.utime(f1, (1000, 1000))
                os.utime(f2, (2000, 2000))
                runs_before = az.extract_all_runs()
                self.assertEqual(runs_before, [])

                with open(f3, "w", encoding="utf-8") as fp:
                    fp.write("".join(seg3))
                os.utime(f3, (3000, 3000))
                runs_after = az.extract_all_runs()
                self.assertEqual(len(runs_after), 1)
                run = runs_after[0]
                self.assertEqual(run["log"], "12_31___23_50_00___log.txt")
                self.assertEqual(run["end_log"], "01_01___01_00_00___log.txt")
                self.assertEqual(run["train_count"], 16)
                self.assertEqual(run["final_rank"], 9123)
                self.assertEqual(run["note_scores"], [610, 620])
                self.assertEqual(run["slot_machine_ids"], [62])

    def test_note_egg_extra_alert_in_all_situations(self):
        import hud_badges as hb

        strategy = lc.load_strategy()
        st = lc.make_initial_state()
        st["exp_round"] = 13
        st["round"] = 9
        st["round_type"] = 2
        st["weekend_day"] = 1
        st["ps"] = 80
        st["ps_max"] = 120
        st["gold"] = 40  # 故意不足 120 金，测试缺钱也必提示
        st["gashapon_list"] = [
            {"idx": 1, "cfg_id": 109, "price": 60, "mates": 0},
            {"idx": 2, "cfg_id": 82, "price": 120, "mates": 1},
            {"idx": 3, "cfg_id": 110, "price": 60, "mates": 0},
        ]
        st["weekend_selections"] = {
            17: {"sel_id": 17, "status": 1},
            19: {"sel_id": 19, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80, "status": 1},
            20: {"sel_id": 20, "ps_cost": 20, "base_gold": 90, "tips_gold": 30, "total_gold": 120, "status": 1},
        }
        wk = lc.evaluate_weekend_and_shop(st, strategy)
        alert = wk.get("note_egg_alert")
        self.assertIsNotNone(alert)
        self.assertEqual(alert["idx"], 2)
        self.assertFalse(alert["can_buy"])
        self.assertEqual(alert["short_gold"], 80)
        self.assertIn("笔记继承", alert["text"])

        # 即使关闭 secondary 与 weekend 开关，大地图与扭蛋三选一仍必须强提示笔记继承彩蛋
        cfg_min = {"show_secondary": False, "show_weekend": False, "show_shop": False}
        specs_map, trough_map = hb.build_badges_for_mode(
            "weekend_map", st, last_wk_adv=wk, hud_config=cfg_min
        )
        self.assertIn("笔记继承", trough_map)
        self.assertTrue(any("笔记继承" in sp.get("right", "") for sp in specs_map))

        specs_gasha, trough_gasha = hb.build_badges_for_mode(
            "weekend_gashapon", st, last_wk_adv=wk, hud_config=cfg_min
        )
        self.assertIn("笔记继承", trough_gasha)
        self.assertTrue(any("笔记继承" in sp.get("right", "") for sp in specs_gasha))

    def test_slot_machine_results_parsing_stat_half_fail_and_gold(self):
        seg = "\n".join([
            "[EDU_MODEL] 更新育成数据 {",
            "  experience_round = 10,",
            "  currency_list = { {key = 1,value = 100} },",
            "  initactor = {",
            "    property_tbl = { {key = 101,value = 1250}, {key = 102,value = 500}, {key = 103,value = 400}, {key = 104,value = 400}, {key = 105,value = 600}, {key = 106,value = 500} },",
            "    ps = 90",
            "  }",
            "}",
            # Spin 1: 成功 +102 运控（包含实机同款 edu_slot_machines_effect = {...} 嵌套大括号）
            "request_call:    education.cs_select_edu_slot_machines    {slot_id = 63}",
            "dispatch:    education.cs_select_edu_slot_machines    {\n  code = 0,\n  edu_slot_machines_effect = {...},\n  result = true,\n  reward_result = true\n}",
            "[EDU_MODEL] 更新育成数据 {}",
            "[EDU_MODEL] 更新育成数据 {\n  initactor = {\n    property_tbl = { {key = 105,value = 702} }\n  }\n}",
            # Spin 2: 失败 +12 防守
            "request_call:    education.cs_select_edu_slot_machines    {slot_id = 63}",
            "dispatch:    education.cs_select_edu_slot_machines    {\n  code = 0,\n  edu_slot_machines_effect = {...},\n  result = true,\n  reward_result = false\n}",
            "[EDU_MODEL] 更新育成数据 {\n  initactor = {\n    property_tbl = { {key = 103,value = 412} }\n  }\n}",
            # Spin 3: 成功且 >=1200 折半 +51 投射
            "request_call:    education.cs_select_edu_slot_machines    {slot_id = 63}",
            "dispatch:    education.cs_select_edu_slot_machines    {\n  code = 0,\n  edu_slot_machines_effect = {...},\n  result = true,\n  reward_result = true\n}",
            "[EDU_MODEL] 更新育成数据 {\n  initactor = {\n    property_tbl = { {key = 101,value = 1301} }\n  }\n}",
            # Spin 4: 成功 金币 +80
            "request_call:    education.cs_select_edu_slot_machines    {slot_id = 63}",
            "dispatch:    education.cs_select_edu_slot_machines    {\n  code = 0,\n  edu_slot_machines_effect = {...},\n  result = true,\n  reward_result = true\n}",
            "[EDU_MODEL] 更新育成数据 {\n  currency_list = { {key = 1,value = 180} }\n}",
        ])
        res = az._extract_slot_machine_results(seg, lc)
        self.assertEqual(len(res), 4)
        self.assertTrue(res[0]["reward_result"])
        self.assertEqual(res[0]["stat_name"], "运控")
        self.assertEqual(res[0]["delta"], 102)
        self.assertIn("运控 +102", res[0]["summary"])

        self.assertFalse(res[1]["reward_result"])
        self.assertEqual(res[1]["stat_name"], "防守")
        self.assertEqual(res[1]["delta"], 12)

        self.assertTrue(res[2]["reward_result"])
        self.assertEqual(res[2]["stat_name"], "投射")
        self.assertEqual(res[2]["delta"], 51)
        self.assertIn("折半", res[2]["summary"])

        self.assertTrue(res[3]["reward_result"])
        self.assertEqual(res[3]["reward_type"], "gold")
        self.assertEqual(res[3]["gold_delta"], 80)
        self.assertIn("金币 +80", res[3]["summary"])

    def test_extract_note_superpower_stats(self):
        seg = "\n".join([
            "[EDU_MODEL] 更新育成数据 {",
            "  experience_round = 1,",
            "  borrow_note_info = { note_data = { entry = {",
            "    [1] = { entry_id = 314, entry_star_id = 3, entry_type = 103 }",
            "  } } },",
            "  edu_note_list = { {",
            "    note_data = { entry = {",
            "      [1] = { entry_id = 314, entry_star_id = 3, entry_type = 103 },",
            "      [2] = { entry_id = 315, entry_star_id = 2, entry_type = 103 }",
            "    } }",
            "  } }",
            "}",
            "[EDU_MODEL] 更新育成数据 { experience_round = 14 }",
            "[EDU_MODEL]_SwitchState 进入状态:    15    {",
            "  note_effect_result_list = { {",
            "    note_effect_list = {",
            "      [1] = { effect_type = 7, effect_value = 50, entry_id = 314, is_discount = false, star_id = 3 },",
            "      [2] = { effect_type = 7, effect_value = 45, entry_id = 314, is_discount = false, star_id = 3 }",
            "    }",
            "  } }",
            "}",
            "[EDU_MODEL] 更新育成数据 { experience_round = 28 }",
            "[EDU_MODEL]_SwitchState 进入状态:    15    {",
            "  note_effect_result_list = { {",
            "    note_effect_list = {",
            "      [1] = { effect_key = 101, effect_type = 1, effect_value = 14, entry_id = 10022, is_discount = false, star_id = 2 }",
            "    }",
            "  } }",
            "}",
        ])
        sp = az._extract_note_superpower_stats(seg)
        self.assertEqual(sp["carry_count"], 2)
        self.assertEqual(sp["carry_stars"], 5)
        self.assertEqual(sp["settle_count"], 2)
        self.assertEqual(sp["trigger_count"], 2)
        self.assertEqual(sp["trigger_stars"], 6)
        self.assertEqual(sp["total_stat_gain"], (50 + 45) * 6)
        self.assertEqual(sp["events"][0]["exp_round"], 14)
        self.assertEqual(sp["events"][0]["stars"], 6)
        self.assertEqual(sp["events"][1]["exp_round"], 28)
        self.assertEqual(sp["events"][1]["stars"], 0)

    def test_extract_run_timestamps_ignores_post_settlement_idle_tail(self):
        seg = "\n".join([
            "[12-01 17:16:49]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {initactor_cfg_id = 1046}",
            "[12-01 17:30:10]:[INFO]    [EDU_MODEL] 更新育成数据 { experience_round = 12 }",
            "[12-01 17:45:43]:[INFO]    [NETWORK]    request_call:    education.cs_end_education    nil",
            "[12-01 17:45:43]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {",
            "  new_rank = 9902,",
            "}",
            # 模拟完赛后在大厅挂机数小时的无关日志，不得拖偏 ended_at
            "[12-01 23:59:59]:[INFO]    [LOBBY]    idle heartbeat",
        ])
        started_at, ended_at = az._extract_run_timestamps(seg)
        self.assertEqual(started_at, "12-01 17:16:49")
        self.assertEqual(ended_at, "12-01 17:45:43")

    def test_same_log_multi_runs_and_cross_log_strict_chronological_order(self):
        def _timed_run(start_ts: str, end_ts: str, rank: int, split_at_end: bool = False):
            body = _make_synthetic_run_text()
            body = body.replace(
                "request_call:    education.cs_start_education",
                f"[{start_ts}]:[INFO]    request_call:    education.cs_start_education",
                1,
            )
            result_line = f"[{end_ts}]:[INFO]    dispatch:    education.sc_education_result    {{\n  new_rank = {rank},\n}}\n"
            idx_res = body.rfind("new_rank = 9650")
            self.assertGreater(idx_res, 0)
            prefix = body[:idx_res]
            if split_at_end:
                return prefix, result_line
            return prefix + result_line

        r1 = _timed_run("12-01 17:16:49", "12-01 17:45:43", 9902)
        r2 = _timed_run("12-01 19:13:09", "12-01 19:37:49", 9618)
        r3_head, r3_tail = _timed_run("12-01 20:24:06", "12-02 02:13:08", 9514, split_at_end=True)
        r4 = _timed_run("12-02 02:20:25", "12-02 02:42:11", 9888)

        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            runs_dir = os.path.join(td, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir, exist_ok=True)

            p1 = os.path.join(log_dir, "12_01___16_45_51___log.txt")
            p2 = os.path.join(log_dir, "12_02___00_38_04___log.txt")
            with open(p1, "w", encoding="utf-8") as f:
                f.write(r1 + "\n" + r2 + "\n" + r3_head)
            with open(p2, "w", encoding="utf-8") as f:
                f.write(r3_tail + "\n" + r4)
            os.utime(p1, (1700000100, 1700000100))
            os.utime(p2, (1700000200, 1700000200))

            with (
                patch.object(az, "LOG_DIR", log_dir),
                patch.object(az, "RUNS_DIR", runs_dir),
                patch.object(az, "ARCHIVE_DIR", arch_dir),
                patch.object(az, "MANIFEST_PATH", os.path.join(runs_dir, "archive_manifest.json")),
                patch.object(az, "OUT_PATH", os.path.join(runs_dir, "detailed_runs.json")),
            ):
                runs = az.extract_all_runs(force_rebuild=True)

        self.assertEqual(len(runs), 4)
        self.assertEqual(
            [r["run_id"] for r in runs],
            [
                "12_01___16_45_51_r1",
                "12_01___16_45_51_r2",
                "12_01___16_45_51__to__12_02___00_38_04",
                "12_02___00_38_04_r1",
            ],
        )
        self.assertEqual([r["seq_no"] for r in runs], [1, 2, 3, 4])
        self.assertEqual(
            [r["ended_at"] for r in runs],
            ["12-01 17:45:43", "12-01 19:37:49", "12-02 02:13:08", "12-02 02:42:11"],
        )
        self.assertEqual(runs[2]["started_at"], "12-01 20:24:06")

    def test_legacy_archive_sort_key_and_dashboard_date_label(self):
        import dashboard_server as ds

        legacy_items = [
            {"run_id": "12_02___00_38_04_r1", "log": "12_02___00_38_04___log.txt", "end_log": "12_02___00_38_04___log.txt", "run_index": 1},
            {"run_id": "12_01___16_45_51__to__12_02___00_38_04", "log": "12_01___16_45_51___log.txt", "end_log": "12_02___00_38_04___log.txt", "run_index": 5},
            {"run_id": "12_01___16_45_51_r4", "log": "12_01___16_45_51___log.txt", "end_log": "12_01___16_45_51___log.txt", "run_index": 4},
            {"run_id": "12_01___16_45_51_r1", "log": "12_01___16_45_51___log.txt", "end_log": "12_01___16_45_51___log.txt", "run_index": 1},
        ]
        legacy_items.sort(
            key=lambda x: ds._parse_run_sort_key(
                x["run_id"],
                x["log"],
                x["run_index"],
                end_log=x["end_log"],
            )
        )
        self.assertEqual(
            [x["run_id"] for x in legacy_items],
            [
                "12_01___16_45_51_r1",
                "12_01___16_45_51_r4",
                "12_01___16_45_51__to__12_02___00_38_04",
                "12_02___00_38_04_r1",
            ],
        )
        # 无真实行级时间戳的旧跨日志归档应展示完赛所在日志时间
        self.assertEqual(
            ds._parse_run_date_label(
                "12_01___16_45_51__to__12_02___00_38_04",
                "12_01___16_45_51___log.txt",
                end_log="12_02___00_38_04___log.txt",
            ),
            "12-02 00:38",
        )
        # 有真实完赛时间戳时，优先展示精确到分的完赛时间
        self.assertEqual(
            ds._parse_run_date_label(
                "12_01___16_45_51_r4",
                "12_01___16_45_51___log.txt",
                ended_at="12-01 20:14:14",
                started_at="12-01 19:59:09",
            ),
            "12-01 20:14",
        )

    def test_train_bingo_stats_from_sc_train_result_end(self):
        parts = ["request_call:    education.cs_start_education    {}"]
        # 10 次成功合训 + 表情一致 (multi = 200)
        for r in range(1, 11):
            parts.append(_make_train_cmds_block(exp_round=r, round_type=1, highlight_idx=1))
            parts.append("request_call:    education.cs_train    {cmd_idx = 1}")
            parts.append("dispatch:    education.sc_train_result_end    {\n  cmd_idx = 1,\n  code = 0,\n  multi = 200,\n  total_bonus = 344,\n}")
        # 3 次成功合训 + 表情未一致 (multi = 100)
        for r in range(11, 14):
            parts.append(_make_train_cmds_block(exp_round=r, round_type=1, highlight_idx=2))
            parts.append("request_call:    education.cs_train    {cmd_idx = 2}")
            parts.append("dispatch:    education.sc_train_result_end    {\n  cmd_idx = 2,\n  code = 0,\n  multi = 100,\n  total_bonus = 189,\n}")
        # 1 次单人无同伴训练 (无 multi)
        parts.append(_make_train_cmds_block(exp_round=14, round_type=1, highlight_idx=3))
        parts.append("request_call:    education.cs_train    {cmd_idx = 3}")
        parts.append("dispatch:    education.sc_train_result_end    {\n  cmd_idx = 3,\n  code = 0,\n}")
        # 1 次训练失败 (code = 1 且带 multi，不应计入合训或一致)
        parts.append(_make_train_cmds_block(exp_round=15, round_type=1, highlight_idx=4))
        parts.append("request_call:    education.cs_train    {cmd_idx = 4}")
        parts.append("dispatch:    education.sc_train_result_end    {\n  cmd_idx = 4,\n  code = 1,\n  multi = 235,\n  total_bonus = 451,\n}")
        parts.append("dispatch:    education.sc_education_result    {\n  new_rank = 9500,\n}")
        seg = "\n".join(parts)

        item = {
            "log": "12_02___12_00_00___log.txt",
            "end_log": "12_02___12_00_00___log.txt",
            "run_index": 1,
            "seg": seg,
        }
        res = az.build_single_run_archive(item, seq_no=1, lc=lc, strategy=lc.load_strategy())
        self.assertIsNotNone(res)
        summary = res["summary"]
        timeline = res["detail"]["weekday_timeline"]

        self.assertEqual(summary["train_count"], 15)
        self.assertEqual(summary["train_bingo_count"], 10)
        self.assertEqual(summary["train_coop_turns"], 13)
        self.assertEqual(summary["train_bingo_pct"], 76.9)
        self.assertEqual(summary["train_fail_count"], 1)

        self.assertEqual(timeline[0]["actual_bingo_multi"], 200)
        self.assertIs(timeline[0]["is_bingo"], True)
        self.assertEqual(timeline[10]["actual_bingo_multi"], 100)
        self.assertIs(timeline[10]["is_bingo"], False)
        self.assertIsNone(timeline[13]["actual_bingo_multi"])
        self.assertIsNone(timeline[13]["is_bingo"])
        self.assertIsNone(timeline[14]["actual_bingo_multi"])
        self.assertIsNone(timeline[14]["is_bingo"])

    def test_opening_notes_dedup_borrow_and_extract_ranks(self):
        seg = (
            "[EDU_MODEL] 更新育成数据 {\n"
            "  borrow_note_info = {\n"
            "    note_data = {\n"
            "      entry = { [1] = { entry_id = 315, entry_star_id = 2 } },\n"
            "      note_id = 991209751663513,\n"
            "      note_rank = 7,\n"
            "      note_score = 617,\n"
            "    },\n"
            "  },\n"
            "  edu_note_list = {\n"
            "    { note_data = { entry = { [1] = { entry_id = 314, entry_star_id = 3 } }, note_id = 981314143807747, note_rank = 7, note_score = 717 } },\n"
            "    { note_data = { entry = { [1] = { entry_id = 10022, entry_star_id = 2 } }, note_id = 991209751663513, note_rank = 6, note_score = 617 } },\n"
            "  },\n"
            "}\n"
        )
        scores, ranks, sp_stars = az._extract_opening_notes(seg)
        self.assertEqual(scores, [717, 617])
        self.assertEqual(ranks, [7, 6])
        self.assertEqual(sp_stars, [3, 0])

    def test_issue34_streaming_scan_handles_large_noisy_logs_without_full_read_spike(self):
        """Issue #34 回归：含海量大厅/特效/非育成协议噪声的超大日志流式扫描与跨文件续玩拼接，峰值内存远低于原始文件体积。"""
        import tracemalloc
        import note_advisor as na
        import run_replayer as rr

        base_run = _make_synthetic_run_text()
        idx_res = base_run.rfind("new_rank = 9650")
        self.assertGreater(idx_res, 0)
        run_head = base_run[:idx_res]

        noise_line = "[12-24 10:00:00]:[INFO][Unity] RenderFrame tick=1234567890 animation_blend=0.9876543210 padding=" + ("Z" * 160) + "\n"
        # 约 25 MB 噪声（含会触发旧版非育成 new_rank 误判的 card.sc_team_rank_reward 多行块与巨型 sc_refresh_education）
        noise_block_1mb = (
            "[12-24 10:05:00]:[INFO] dispatch:    card.sc_team_rank_reward    {\n"
            "  new_rank = 14999,\n"
            "  old_rank = 14500,\n"
            "}\n"
            "[12-24 10:05:01]:[INFO] dispatch:    education.sc_refresh_education    {\n"
            + ("  effect_cfg_id = 9901110,\n" * 400)
            + "}\n"
            + (noise_line * 4000)
        )

        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            runs_dir = os.path.join(td, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir)
            os.makedirs(arch_dir)

            p1 = os.path.join(log_dir, "12_24___08_00_00___log.txt")
            p2 = os.path.join(log_dir, "12_24___17_00_00___log.txt")

            # p1: 2 MB 噪声 + 完整局 #1 + 2 MB 噪声 + 未结算续玩局 #2 前半段 + 一份笔记数据供 note_advisor 流式提取
            with open(p1, "w", encoding="utf-8") as f1:
                for _ in range(2):
                    f1.write(noise_block_1mb)
                f1.write("[12-24 09:00:00]:[INFO]    " + run_head)
                f1.write("[12-24 09:30:00]:[INFO]    dispatch:    education.sc_education_result    {\n  new_rank = 9650,\n}\n")
                for _ in range(2):
                    f1.write(noise_block_1mb)
                f1.write(
                    "[12-24 12:00:00]:[INFO]    [EDU_MODEL] 更新育成数据 {\n"
                    "  borrow_note_info = {\n"
                    '    name = "StreamFriend",\n'
                    "    note_data = {\n"
                    "      entry = { {entry_id = 101, entry_star_id = 3, entry_type = 2, entry_value = {property_id = 101, property_value = 40}} },\n"
                    "      entry_num = 1, initactor_id = 1030, is_locked = true, mark_type = 0, note_id = 99100001, note_rank = 7, note_score = 688\n"
                    "    }\n"
                    "  },\n"
                    "  edu_note_list = {\n"
                    "    { note_data = {\n"
                    "      entry = { {entry_id = 102, entry_star_id = 2, entry_type = 1, entry_value = {property_id = 102, property_value = 35}} },\n"
                    "      entry_num = 1, initactor_id = 1012, is_locked = false, mark_type = 0, note_id = 99100002, note_rank = 6, note_score = 590\n"
                    "    } }\n"
                    "  }\n"
                    "}\n"
                )
                f1.write("[12-24 16:00:00]:[INFO]    " + run_head)

            # p2: 续玩局 #2 结算尾段 + 噪声
            with open(p2, "w", encoding="utf-8") as f2:
                f2.write("[12-24 17:01:00]:[INFO]    request_call:    education.cs_restore_education    {}\n")
                f2.write("[12-24 17:05:00]:[INFO]    dispatch:    education.sc_education_result    {\n  new_rank = 9812,\n}\n")
                for _ in range(2):
                    f2.write(noise_block_1mb)

            os.utime(p1, (1700001000, 1700001000))
            os.utime(p2, (1700002000, 1700002000))
            total_log_bytes = os.path.getsize(p1) + os.path.getsize(p2)
            self.assertGreater(total_log_bytes, 5 * 1024 * 1024)

            # 1) 验证边界探测 O(1) 识别
            self.assertEqual(rr.inspect_log_prefix_boundary(p1), (True, False))
            self.assertEqual(rr.inspect_log_prefix_boundary(p2), (False, False))

            # 2) 验证 analyzer.extract_all_runs 峰值内存远小于原始日志总大小且两局精准归档（排除 14999 假分）
            tracemalloc.start()
            with (
                patch.object(az, "LOG_DIR", log_dir),
                patch.object(az, "RUNS_DIR", runs_dir),
                patch.object(az, "ARCHIVE_DIR", arch_dir),
                patch.object(az, "MANIFEST_PATH", os.path.join(runs_dir, "archive_manifest.json")),
                patch.object(az, "OUT_PATH", os.path.join(runs_dir, "detailed_runs.json")),
            ):
                runs = az.extract_all_runs(force_rebuild=True)
            _, peak_az = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            self.assertEqual(len(runs), 2)
            self.assertEqual([r["final_rank"] for r in runs], [9650, 9812])
            self.assertEqual(runs[1]["log"], "12_24___08_00_00___log.txt")
            self.assertEqual(runs[1]["end_log"], "12_24___17_00_00___log.txt")
            self.assertLess(
                peak_az,
                total_log_bytes * 0.45,
                f"流式扫描峰值内存过高: peak={peak_az/1e6:.2f}MB vs raw={total_log_bytes/1e6:.2f}MB",
            )

            # 3) 验证 note_advisor.sync_note_and_actor_pool 流式提取笔记且峰值内存远小于原始日志
            chars, _, _, entries_cat = na.load_static_db()
            note_cache = os.path.join(td, "note_pool.json")
            tracemalloc.start()
            with (
                patch.object(na, "NOTE_POOL_CACHE_FILE", note_cache),
                patch.object(na, "NOTE_VISUAL_CACHE_FILE", os.path.join(td, "missing_vis.json")),
                patch.object(na, "NOTE_OVERRIDES_FILE", os.path.join(td, "missing_ov.json")),
            ):
                pool = na.sync_note_and_actor_pool(
                    chars, entries_cat, docs_dir="", log_dir=log_dir, force_rescan=True
                )
            _, peak_na = tracemalloc.get_traced_memory()
            tracemalloc.stop()

            self.assertIn("99100001", pool.get("borrowed_notes", {}))
            self.assertIn("99100002", pool.get("own_notes", {}))
            self.assertLess(
                peak_na,
                total_log_bytes * 0.35,
                f"笔记池流式扫描峰值内存过高: peak={peak_na/1e6:.2f}MB vs raw={total_log_bytes/1e6:.2f}MB",
            )

    def test_extract_education_result_ignores_team_rank_and_pvp_new_rank(self):
        seg = (
            "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n"
            "[11-27 02:46:47]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {\n"
            "  favor_exp_change = {...},\n"
            "  new_rank = 10420,\n"
            "  new_record = true\n"
            "}\n"
            "[11-27 02:47:01]:[INFO]    [NETWORK]    dispatch:    card.sc_team_rank_reward    {\n"
            "  new_rank = 19865,\n"
            "  old_rank = 19120,\n"
            "  reward_idx_list = {...}\n"
            "}\n"
            "[11-27 02:49:10]:[INFO]    [NETWORK]    dispatch:    pvp.cs_challenge_pvp    {\n"
            "  home_pvp_score = 4659,\n"
            "  new_rank = 14212,\n"
            "  ok = true,\n"
            "  old_rank = 14500\n"
            "}\n"
        )
        self.assertEqual(lc.extract_education_result_ranks(seg), [10420])
        self.assertTrue(lc.has_education_result(seg))

        unsettled_with_pvp = (
            "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n"
            "[11-27 02:47:01]:[INFO]    [NETWORK]    dispatch:    card.sc_team_rank_reward    {\n"
            "  new_rank = 18562,\n"
            "  old_rank = 18100,\n"
            "  reward_idx_list = {...}\n"
            "}\n"
            "[11-27 02:49:10]:[INFO]    [NETWORK]    dispatch:    pvp.cs_challenge_pvp    {\n"
            "  home_pvp_score = 4659,\n"
            "  new_rank = 17046,\n"
            "  ok = true,\n"
            "  old_rank = 17200\n"
            "}\n"
        )
        self.assertEqual(lc.extract_education_result_ranks(unsettled_with_pvp), [])
        self.assertFalse(lc.has_education_result(unsettled_with_pvp))

    def test_schema_v4_auto_rebuilds_stale_v3_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            runs_dir = os.path.join(tmp, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir)
            os.makedirs(arch_dir)

            log_fp = os.path.join(log_dir, "11_27___10_00_00___log.txt")
            parts = [
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1020}\n",
                _make_opening_notes_block((620, 610, 600)),
            ]
            for turn in range(1, 17):
                parts.append(_make_train_cmds_block(exp_round=turn, highlight_idx=1))
                parts.append("request_call:    education.cs_train    {cmd_idx = 1}\n")
            parts.append(
                "[11-27 10:20:00]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {\n"
                "  new_rank = 10388,\n"
                "  new_record = true\n"
                "}\n"
                "[11-27 10:20:05]:[INFO]    [NETWORK]    dispatch:    card.sc_team_rank_reward    {\n"
                "  new_rank = 19865,\n"
                "  old_rank = 19000,\n"
                "  reward_idx_list = {...}\n"
                "}\n"
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write("".join(parts))

            st = os.stat(log_fp)
            manifest_path = os.path.join(runs_dir, "archive_manifest.json")
            out_path = os.path.join(runs_dir, "detailed_runs.json")
            # 模拟旧版 v3 manifest 已缓存了错误的 19865 分数
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 3,
                        "log_meta": {
                            "11_27___10_00_00___log.txt": {"mtime": round(st.st_mtime, 2), "size": st.st_size}
                        },
                        "runs_order": ["11_27___10_00_00_r1"],
                        "runs_meta": [
                            {
                                "run_id": "11_27___10_00_00_r1",
                                "log": "11_27___10_00_00___log.txt",
                                "end_log": "11_27___10_00_00___log.txt",
                            }
                        ],
                    },
                    f,
                )
            with open(out_path, "w", encoding="utf-8") as f:
                json.dump([{"run_id": "11_27___10_00_00_r1", "seq_no": 1, "final_rank": 19865}], f)

            with patch.object(az, "LOG_DIR", log_dir), \
                 patch.object(az, "RUNS_DIR", runs_dir), \
                 patch.object(az, "ARCHIVE_DIR", arch_dir), \
                 patch.object(az, "MANIFEST_PATH", manifest_path), \
                 patch.object(az, "OUT_PATH", out_path):
                runs = az.extract_all_runs(force_rebuild=False)
                self.assertEqual(len(runs), 1)
                self.assertEqual(runs[0]["final_rank"], 10388)
                with open(manifest_path, "r", encoding="utf-8") as mf:
                    m_after = json.load(mf)
                self.assertEqual(m_after["schema_version"], az.MANIFEST_SCHEMA_VERSION)

    def test_schema_upgrade_recovers_archived_runs_and_filters_v3_polluted_orphans(self):
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            runs_dir = os.path.join(tmp, "runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(log_dir)
            os.makedirs(arch_dir)

            # 现存新日志：1 局正常结算 (9603)
            log_fp = os.path.join(log_dir, "11_25___00_55_44___log.txt")
            parts = [
                "request_call:    education.cs_start_education    {initactor_cfg_id = 1046}\n",
                _make_opening_notes_block((620, 610, 600)),
            ]
            for turn in range(1, 17):
                parts.append(_make_train_cmds_block(exp_round=turn, highlight_idx=1))
                parts.append("request_call:    education.cs_train    {cmd_idx = 1}\n")
            parts.append(
                "[11-25 01:10:00]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {\n"
                "  new_rank = 9603,\n"
                "  new_record = true\n"
                "}\n"
            )
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write("".join(parts))

            # 1) 原始日志已被游戏轮转清理的合法老归档（希雅 10247）：必须被召回
            old_good_arch = {
                "seq_no": 1,
                "run_id": "11_17___15_27_34_r1",
                "log": "11_17___15_27_34___log.txt",
                "end_log": "11_17___15_27_34___log.txt",
                "final_rank": 10247,
                "lineup": "⭐希雅+真崎/百目鬼/闪堂/望月",
                "final_stats": {"101": 1600, "102": 1650, "103": 1700, "104": 1650, "105": 1622, "106": 1650},
                "stat_sum": 9872,
            }
            with open(os.path.join(arch_dir, "11_17___15_27_34_r1.json"), "w", encoding="utf-8") as f:
                json.dump(old_good_arch, f, ensure_ascii=False)

            # 2) 原始日志已被清理但曾被旧版 v3 误采为队伍总评价 (19865) 的坏归档：必须被过滤
            old_bad_arch = {
                "seq_no": 2,
                "run_id": "11_16___12_00_00_r1",
                "log": "11_16___12_00_00___log.txt",
                "end_log": "11_16___12_00_00___log.txt",
                "final_rank": 19865,
                "lineup": "⭐希雅+真崎/百目鬼/闪堂/望月",
                "final_stats": {"101": 1500, "102": 1500, "103": 1500, "104": 1500, "105": 1500, "106": 1500},
                "stat_sum": 9000,
            }
            with open(os.path.join(arch_dir, "11_16___12_00_00_r1.json"), "w", encoding="utf-8") as f:
                json.dump(old_bad_arch, f, ensure_ascii=False)

            # 3) 对应现存日志但已被新解析器淘汰的幽灵假局归档：不得复活
            stale_current_ghost = {
                "seq_no": 3,
                "run_id": "11_25___00_55_44_r99",
                "log": "11_25___00_55_44___log.txt",
                "end_log": "11_25___00_55_44___log.txt",
                "final_rank": 10500,
                "lineup": "⭐希雅+真崎/百目鬼/闪堂/望月",
                "final_stats": {"101": 1700, "102": 1700, "103": 1700, "104": 1700, "105": 1700, "106": 1600},
                "stat_sum": 10100,
            }
            with open(os.path.join(arch_dir, "11_25___00_55_44_r99.json"), "w", encoding="utf-8") as f:
                json.dump(stale_current_ghost, f, ensure_ascii=False)

            # 模拟旧版 v4 manifest（已把老归档丢掉，仅登记了现存新日志的 1 局）
            st = os.stat(log_fp)
            manifest_path = os.path.join(runs_dir, "archive_manifest.json")
            out_path = os.path.join(runs_dir, "detailed_runs.json")
            with open(manifest_path, "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 4,
                        "log_meta": {
                            "11_25___00_55_44___log.txt": {"mtime": round(st.st_mtime, 2), "size": st.st_size}
                        },
                        "runs_order": ["11_25___00_55_44_r1"],
                        "runs_meta": [
                            {
                                "run_id": "11_25___00_55_44_r1",
                                "log": "11_25___00_55_44___log.txt",
                                "end_log": "11_25___00_55_44___log.txt",
                            }
                        ],
                    },
                    f,
                )

            with patch.object(az, "LOG_DIR", log_dir), \
                 patch.object(az, "RUNS_DIR", runs_dir), \
                 patch.object(az, "ARCHIVE_DIR", arch_dir), \
                 patch.object(az, "MANIFEST_PATH", manifest_path), \
                 patch.object(az, "OUT_PATH", out_path):
                runs = az.extract_all_runs(force_rebuild=False)
                run_ids = [r["run_id"] for r in runs]
                self.assertEqual(run_ids, ["11_17___15_27_34_r1", "11_25___00_55_44_r1"])
                self.assertEqual([r["final_rank"] for r in runs], [10247, 9603])
                self.assertEqual([r["seq_no"] for r in runs], [1, 2])

    def test_resolve_run_eval_strategy_name_all_archetypes_and_override(self):
        cases = [
            # (main_char_id, teammate_char_ids, expected_auto_strategy)
            (1041, [1045, 1011, 1019, 1038], "store_flow"),
            (1003, [1004, 1008, 1021], "gacha_flow"),
            (1015, [1017, 1018, 1022], "minigame_flow"),
            (1001, [1002, 1005, 1007], "training_flow"),
        ]
        for main_cid, tm_cids, expected in cases:
            st = {"main_char_id": main_cid, "teammate_char_ids": tm_cids}
            self.assertEqual(az._resolve_run_eval_strategy_name(st, None), expected)
            self.assertEqual(az._resolve_run_eval_strategy_name(st, ""), expected)
            self.assertEqual(az._resolve_run_eval_strategy_name(st, "auto"), expected)
            self.assertEqual(az._resolve_run_eval_strategy_name(st, "AUTO"), expected)
            # 显式传入具体策略时必须尊重覆盖
            self.assertEqual(az._resolve_run_eval_strategy_name(st, "training_flow"), "training_flow")
            self.assertEqual(az._resolve_run_eval_strategy_name(st, "store_flow"), "store_flow")

    def test_build_single_run_archive_auto_vs_explicit_strategy(self):
        tm_block = (
            "  team_mate_map = {\n"
            "    [1] = {cfg_id = 1045, talent_tbl = {[1] = {key = 1, value = 1}}},\n"
            "    [2] = {cfg_id = 1011, talent_tbl = {[1] = {key = 1, value = 1}}},\n"
            "    [3] = {cfg_id = 1019, talent_tbl = {[1] = {key = 1, value = 1}}},\n"
            "    [4] = {cfg_id = 1038, talent_tbl = {[1] = {key = 1, value = 1}}}\n"
            "    },\n"
        )
        base_seg = _make_synthetic_run_text().replace("cfg_id = 1046", "cfg_id = 1041")
        # 在开局快照后注入完整的岚山+白神/羽田/名雪/降旗商店流队友表
        store_seg = base_seg.replace(
            "  supactor_dict =",
            tm_block + "  supactor_dict =",
            1,
        )
        item = {"log": "store_test.txt", "end_log": "store_test.txt", "run_index": 1, "seg": store_seg}

        # 1) auto 模式：自动识别为 store_flow，且实际以 store_flow 策略调用评分函数并写入 cache
        cache: dict[str, dict] = {}
        seen_keys: list[str] = []
        orig_score = lc.score_training_turn

        def _spy_score(st, cmds, strat):
            seen_keys.append(str((strat or {}).get("_strategy_key") or ""))
            return orig_score(st, cmds, strat)

        with patch.object(lc, "score_training_turn", side_effect=_spy_score):
            res_auto = az.build_single_run_archive(
                item, seq_no=1, lc=lc, strategy=None, strategy_name="auto", strategy_cache=cache
            )
        self.assertIsNotNone(res_auto)
        self.assertEqual(res_auto["summary"]["eval_strategy_name"], "store_flow")
        self.assertEqual(res_auto["detail"]["eval_strategy_name"], "store_flow")
        self.assertIn("store_flow", cache)
        self.assertTrue(seen_keys and all(k == "store_flow" for k in seen_keys))

        # 2) 显式传入 training_flow：尊重覆盖，写入 standard key 而非中文名
        seen_keys.clear()
        train_strat = lc.load_strategy("training_flow")
        with patch.object(lc, "score_training_turn", side_effect=_spy_score):
            res_explicit = az.build_single_run_archive(
                item, seq_no=1, lc=lc, strategy=train_strat, strategy_name="training_flow"
            )
        self.assertIsNotNone(res_explicit)
        self.assertEqual(res_explicit["summary"]["eval_strategy_name"], "training_flow")
        self.assertEqual(res_explicit["detail"]["eval_strategy_name"], "training_flow")
        self.assertTrue(seen_keys and all(k == "training_flow" for k in seen_keys))

        # 3) 显式传入策略 dict 但不传 strategy_name：应读取 _strategy_key 而非中文展示名
        store_strat = lc.load_strategy("store_flow")
        res_dict_only = az.build_single_run_archive(item, seq_no=1, lc=lc, strategy=store_strat)
        self.assertIsNotNone(res_dict_only)
        self.assertEqual(res_dict_only["summary"]["eval_strategy_name"], "store_flow")

    def test_ch5_gasha_picked_desc_unpacks_dict_metadata(self):
        """回归：老剧本 ch5 扭蛋在 analyzer.py 中应从 GASHAPON_CFG_NOTES 字典提取短标签而非塞入整坨 dict。"""
        base_seg = _make_synthetic_run_text()
        item = {"log": "ch5_gasha_test.txt", "end_log": "ch5_gasha_test.txt", "run_index": 1, "seg": base_seg}
        fake_wk = [{
            "wk_no": 1,
            "state": {
                "chapter_cfg_id": 5,
                "exp_round": 7,
                "round": 5,
                "round_type": 2,
                "weekend_day": 2,
                "gold": 200,
                "ps": 90,
                "gashapon_list": [{"idx": 1, "cfg_id": 1001, "price": 50, "mates": 0}],
            },
            "chosen_act": (6, 17),
            "chosen_gasha_idx": 1,
            "bought_items": [],
        }]
        orig_parse = lc.parse_run_all_from_text

        def _fake_parse(seg_txt):
            turns, st, _, stories = orig_parse(seg_txt)
            return turns, st, fake_wk, stories

        with patch.object(lc, "parse_run_all_from_text", side_effect=_fake_parse):
            res = az.build_single_run_archive(item, seq_no=1, lc=lc, strategy=lc.load_strategy("training_flow"))
        self.assertIsNotNone(res)
        wk_list = res["detail"].get("weekend_timeline") or []
        self.assertEqual(len(wk_list), 1)
        gp = wk_list[0].get("gasha_picked")
        self.assertIsInstance(gp, dict)
        self.assertIsInstance(gp.get("desc"), str)
        self.assertTrue(len(gp["desc"]) > 0)


if __name__ == "__main__":
    unittest.main()
