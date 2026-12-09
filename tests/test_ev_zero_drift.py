#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_ev_zero_drift.py — 第 4 刀 EV 零偏移回归、导入期零弹窗、hud_badges 14 场景分发与 5 模块门面兼容性单测
（100% 公开确定性用例，零私有日志/归档依赖，主仓与导出公开仓均可独立运行）
"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
import unittest
from unittest import mock

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(PROJECT_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import coach_catalogs  # noqa: E402
import edu_state_machine  # noqa: E402
import ev_engine  # noqa: E402
import hud_badges  # noqa: E402
import linux_diegetic_hud  # noqa: E402
import live_coach as lc  # noqa: E402
import run_replayer  # noqa: E402


def _make_state(exp_round: int = 12, round_no: int = 9, ps: int = 85, gold: int = 140, **overrides) -> dict:
    st = lc.make_initial_state()
    st["exp_round"] = exp_round
    st["round"] = round_no
    st["ps"] = ps
    st["ps_max"] = 130
    st["gold"] = gold
    st["props"] = {101: 480, 102: 520, 103: 410, 104: 450, 105: 500, 106: 460}
    st["prop_max"] = {k: 1600 for k in range(101, 107)}
    st["focus_levels"] = {k: 2 for k in range(1, 7)}
    st["base_focus_levels"] = {k: 2 for k in range(1, 7)}
    st["train_counts"] = {k: 1 for k in range(1, 7)}
    st["train_up_need"] = {k: 3 for k in range(1, 7)}
    st["equips"] = {
        11004: {"cfg_id": 11004, "trammel": 60, "level": 50, "awake": 5, "is_crit": True},
        11008: {"cfg_id": 11008, "trammel": 45, "level": 50, "awake": 5, "is_crit": True},
        11012: {"cfg_id": 11012, "trammel": 80, "level": 50, "awake": 5, "is_crit": True},
        11015: {"cfg_id": 11015, "trammel": 100, "level": 50, "awake": 5, "is_crit": True},
        11020: {"cfg_id": 11020, "trammel": 50, "level": 50, "awake": 5, "is_crit": True},
        11023: {"cfg_id": 11023, "trammel": 40, "level": 50, "awake": 5, "is_crit": False},
    }
    st["whistle_id"] = 11023
    st["whistle_awake"] = 5
    st["lineup"] = [1001, 1004, 1007, 1012, 1019]
    st["char_id"] = 1001
    st.update(overrides)
    return st


def _make_cmd(idx: int, gains: dict, **overrides) -> dict:
    cmd = {
        "idx": idx,
        "gains": dict(gains),
        "total_stat_gain": sum(gains.values()),
        "mate_extra_gains": 0,
        "sup_cards": [],
        "sup_count": 0,
        "gold_count": 0,
        "rainbow_count": 0,
        "mate_ids": [],
        "mate_count": 0,
        "is_manager": False,
        "fail_rate": 0,
        "ps": 4 if idx == 6 else -20,
        "pt": 10,
    }
    cmd.update(overrides)
    return cmd


def _sample_cmds(scale: float = 1.0) -> list[dict]:
    return [
        _make_cmd(
            1,
            {101: int(24 * scale), 105: int(6 * scale)},
            sup_cards=[
                {"card_id": 11004, "is_gold": True, "is_rainbow": False},
                {"card_id": 11023, "is_gold": False, "is_rainbow": True},
            ],
            sup_count=2,
            gold_count=1,
            rainbow_count=1,
            mate_ids=[1004],
            mate_count=1,
            is_manager=True,
            ps=-20,
            pt=12,
        ),
        _make_cmd(
            2,
            {102: int(34 * scale), 106: int(8 * scale)},
            sup_cards=[
                {"card_id": 11008, "is_gold": True, "is_rainbow": True},
                {"card_id": 11012, "is_gold": False, "is_rainbow": True},
            ],
            sup_count=2,
            gold_count=1,
            rainbow_count=2,
            mate_ids=[1007, 1012],
            mate_count=2,
            fail_rate=5,
            ps=-24,
            pt=15,
        ),
        _make_cmd(
            3,
            {103: int(18 * scale), 101: int(6 * scale)},
            sup_cards=[{"card_id": 11015, "is_gold": False, "is_rainbow": True}],
            sup_count=1,
            rainbow_count=1,
            ps=-20,
            pt=10,
        ),
        _make_cmd(4, {104: int(16 * scale), 102: int(4 * scale)}, mate_ids=[1019], mate_count=1, ps=-22, pt=8),
        _make_cmd(
            5,
            {105: int(26 * scale), 103: int(8 * scale)},
            sup_cards=[{"card_id": 11020, "is_gold": False, "is_rainbow": True}],
            sup_count=1,
            rainbow_count=1,
            ps=-20,
            pt=11,
        ),
        _make_cmd(6, {106: int(20 * scale), 104: int(6 * scale)}, mate_ids=[1001], mate_count=1, ps=5, pt=10),
    ]


class TestEVZeroDriftAndModularSplit(unittest.TestCase):
    def setUp(self) -> None:
        self.strategies = {}
        for name in ("training_flow", "store_flow", "gacha_flow", "minigame_flow"):
            s = lc.load_strategy(name)
            s["_focus_override"] = (None, 1.0)
            self.strategies[name] = s

    def test_deterministic_weekday_and_weekend_ev_consistency(self) -> None:
        """确定性平日训练与周末寻优在 3 套流派下通过门面与 ev_engine 输出严格一致且关键排序稳定。"""
        st_train = _make_state(
            exp_round=38,
            round_no=26,
            ps=72,
            gold=220,
            props={101: 1185, 102: 1420, 103: 980, 104: 1210, 105: 1100, 106: 1350},
            prop_max={k: 1800 for k in range(101, 107)},
            focus_levels={1: 4, 2: 5, 3: 3, 4: 4, 5: 4, 6: 3},
        )
        cmds = _sample_cmds(1.4)
        for sname, strat in self.strategies.items():
            res_facade = lc.score_training_turn(st_train, cmds, strat)
            res_engine = ev_engine.score_training_turn(st_train, cmds, strat)
            self.assertEqual(res_facade, res_engine, f"{sname} 门面与 ev_engine 训练结果不一致")
            self.assertEqual(len(res_facade), 7)  # 6 训练 + 1 休息
            scores = [x["score"] for x in res_facade]
            self.assertEqual(scores, sorted(scores, reverse=True))

        base_sels = {
            17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80},
            20: {"sel_id": 20, "status": 1, "ps_cost": -25, "base_gold": 110, "tips_gold": 30, "total_gold": 140},
            6: {"sel_id": 6, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        }
        st_wk = _make_state(
            exp_round=6,
            round_no=6,
            ps=78,
            gold=150,
            round_type=2,
            weekend_day=1,
            weekend_selections=dict(base_sels),
            store_items=[{"id": 1101, "num": 1, "price": 60}, {"id": 1161, "num": 1, "price": 120}],
            gashapon_list=[
                {"idx": 1, "cfg_id": 82, "price": 120, "mates": 0},
                {"idx": 2, "cfg_id": 97, "price": 80, "mates": 1},
            ],
            minigame_list=[{"idx": 1, "game_id": 4, "price": 0, "mates": 0}],
        )
        for sname, strat in self.strategies.items():
            wk_facade = lc.evaluate_weekend_and_shop(st_wk, strat)
            wk_engine = ev_engine.evaluate_weekend_and_shop(st_wk, strat)
            self.assertEqual(wk_facade, wk_engine, f"{sname} 门面与 ev_engine 周末结果不一致")
            self.assertIsNotNone(wk_facade["note_egg_alert"])
            self.assertEqual(wk_facade["note_egg_alert"]["cfg_id"], 82)
            self.assertTrue(wk_facade["note_egg_alert"]["can_buy"])
            self.assertIn((6, 17), wk_facade["act_ev_map"])

        # 确认 120 金底仓与望月/克拉丽丝体力阈值在拆分后完整保留
        reserve_w1, reason_w1 = lc.get_weekday_gold_reserve(_make_state(exp_round=5, round_no=5, ps=80, gold=130))
        self.assertEqual(reserve_w1, 120)
        self.assertTrue(bool(reason_w1))

    def test_import_live_coach_has_no_interactive_popup_side_effect(self) -> None:
        """隔离进程导入全量公开 src/*.py 模块时，绝不调用 resolve_game_dirs(interactive_on_missing=True) 或触发 GUI 弹窗。"""
        probe_code = """
import importlib
import json
import os
import sys

root_dir = %r
src_dir = %r
sys.path.insert(0, src_dir)
import platform_compat as pc

calls = []

def guarded_resolve(*args, **kwargs):
    interactive = args[0] if args else kwargs.get("interactive_on_missing", True)
    calls.append((args, dict(kwargs), bool(interactive)))
    if interactive:
        raise AssertionError("forbidden interactive_on_missing=True during module import!")
    return ("", "")

def guarded_prompt(*args, **kwargs):
    raise AssertionError("forbidden _prompt_user_for_game_dir() during module import!")

pc.resolve_game_dirs = guarded_resolve
pc._prompt_user_for_game_dir = guarded_prompt

manifest_path = os.path.join(root_dir, "packaging", "release_manifest.json")
with open(manifest_path, "r", encoding="utf-8") as f:
    mf = json.load(f)

mods = [
    os.path.splitext(os.path.basename(rel))[0]
    for rel in mf.get("public_src_files", [])
    if rel.startswith("src/") and rel.endswith(".py")
]
assert "analyzer" in mods and "live_coach" in mods, mods

for mod_name in mods:
    if mod_name == "platform_compat":
        continue
    importlib.import_module(mod_name)

assert all(not interactive for _a, _kw, interactive in calls), calls
print("OK_NO_IMPORT_POPUP", len(mods), len(calls))
""" % (PROJECT_ROOT, SRC_DIR)
        proc = subprocess.run(
            [sys.executable, "-c", probe_code],
            capture_output=True,
            text=True,
            timeout=25,
            check=False,
        )
        self.assertEqual(
            proc.returncode,
            0,
            f"导入期触发了禁止的交互弹窗或报错:\nstdout={proc.stdout}\nstderr={proc.stderr}",
        )
        self.assertIn("OK_NO_IMPORT_POPUP", proc.stdout)

    def test_resolve_game_dirs_suppresses_gui_prompt_in_ci_env(self) -> None:
        """CI / 无头环境下，即使误传 interactive_on_missing=True 也绝不弹出 Windows 目录选择器。"""
        import platform_compat as pc

        with (
            mock.patch.object(pc, "IS_WINDOWS", True),
            mock.patch.object(pc, "get_saved_local_paths", return_value=None),
            mock.patch.object(pc, "_auto_scan_windows_game_dirs", return_value=None),
            mock.patch.object(
                pc,
                "_prompt_user_for_game_dir",
                side_effect=AssertionError("CI 环境下严禁调用 _prompt_user_for_game_dir"),
            ),
            mock.patch.dict(
                os.environ,
                {"CI": "true", "LQSN_LOG_DIR": "", "LQSN_GAME_DIR": ""},
                clear=False,
            ),
        ):
            docs_dir, log_dir = pc.resolve_game_dirs(interactive_on_missing=True)
            self.assertEqual((docs_dir, log_dir), ("", ""))

    def test_hud_badges_mode_builders_and_low_cyclomatic_complexity(self) -> None:
        """验证 build_badges_for_mode 已拆分为 14 场景 MODE_BADGE_BUILDERS 且圈复杂度 < 25。"""
        expected_modes = {
            "hidden",
            "initactor",
            "ycjm01",
            "ycjm02",
            "story_choice",
            "weekend_main",
            "weekend_map",
            "weekend_gashapon",
            "weekend_minigame",
            "weekend_park",
            "weekend_restaurant",
            "skill_choice",
            "match_ready",
            "store",
        }
        self.assertTrue(hasattr(hud_badges, "MODE_BADGE_BUILDERS"))
        self.assertEqual(set(hud_badges.MODE_BADGE_BUILDERS.keys()), expected_modes)
        for mode_name, fn in hud_badges.MODE_BADGE_BUILDERS.items():
            self.assertTrue(callable(fn), f"MODE_BADGE_BUILDERS[{mode_name!r}] 不可调用")

        # AST 圈复杂度断言：build_badges_for_mode 必须 < 25
        hb_path = os.path.join(SRC_DIR, "hud_badges.py")
        with open(hb_path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=hb_path)
        fn_node = next(
            n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "build_badges_for_mode"
        )
        cc = 1
        for sub in ast.walk(fn_node):
            if isinstance(
                sub,
                (ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.With, ast.AsyncWith, ast.IfExp, ast.comprehension),
            ):
                cc += 1
            elif isinstance(sub, ast.BoolOp):
                cc += len(sub.values) - 1
        self.assertLess(cc, 25, f"build_badges_for_mode 圈复杂度过高: {cc} >= 25")

        # 逐场景烟雾验证（确保全部 14 个场景正常返回 (specs, trough) 且核心场景生成角标）
        strat = self.strategies["training_flow"]
        st_day = _make_state(exp_round=12, round_no=9, ps=85, gold=160, main_char_id=1001)
        scored = lc.score_training_turn(st_day, _sample_cmds(1.0), strat)
        base_sels = {
            17: {"sel_id": 17, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            19: {"sel_id": 19, "status": 1, "ps_cost": 0, "base_gold": 60, "tips_gold": 20, "total_gold": 80},
            20: {"sel_id": 20, "status": 1, "ps_cost": -25, "base_gold": 110, "tips_gold": 30, "total_gold": 140},
            6: {"sel_id": 6, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            13: {"sel_id": 13, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
            14: {"sel_id": 14, "status": 1, "ps_cost": 0, "base_gold": 0, "tips_gold": 0, "total_gold": 0},
        }
        st_wk = _make_state(
            exp_round=13,
            round_no=10,
            ps=80,
            gold=180,
            round_type=2,
            weekend_day=1,
            main_char_id=1001,
            weekend_selections=dict(base_sels),
            gashapon_list=[{"idx": 1, "cfg_id": 97, "price": 80, "mates": 1}],
            minigame_list=[{"idx": 1, "game_id": 4, "price": 0, "mates": 0}],
        )
        wk_adv = lc.evaluate_weekend_and_shop(st_wk, strat)
        story_adv = {
            "ev_name": "测试事件",
            "recommendation": "选1回体",
            "scored_options": [
                {"b_idx": 1, "ev": 42.0, "effects": "精力+20"},
                {"b_idx": 2, "ev": 18.0, "effects": "投射+10"},
            ],
        }
        skill_evals = [
            {"slot_idx": 0, "rank": 1, "skill_name": "神射手", "style_key": "best", "badge_text": "首选", "reason": "契合得分手"},
            {"slot_idx": 1, "rank": 2, "skill_name": "抢断", "style_key": "second", "badge_text": "备选", "reason": "通用"},
        ]

        for mode in sorted(expected_modes):
            st_use = st_wk if mode.startswith("weekend_") else st_day
            specs, trough = hud_badges.build_badges_for_mode(
                mode,
                st_use,
                strategy=strat,
                last_turn_scored=scored,
                last_wk_adv=wk_adv,
                last_story_adv=story_adv,
                last_skill_evals=skill_evals,
            )
            self.assertIsInstance(specs, list)
            self.assertIsInstance(trough, str)
            if mode not in ("hidden", "initactor", "store"):
                self.assertGreater(len(specs), 0, f"模式 {mode} 应生成至少 1 条角标")

    def test_five_new_modules_facade_bindings_and_stage_structure(self) -> None:
        """验证 5 个拆出模块的薄门面 re-export 恒等性、分层单向性与 EV 引擎分段函数存在。"""
        self.assertIs(lc.STORE_ITEM_CATALOG, coach_catalogs.STORE_ITEM_CATALOG)
        self.assertIs(lc.load_hud_config, coach_catalogs.load_hud_config)
        self.assertIs(lc.make_initial_state, edu_state_machine.make_initial_state)
        self.assertIs(lc.compute_active_hud_view_mode, edu_state_machine.compute_active_hud_view_mode)
        self.assertIs(lc.score_training_turn, ev_engine.score_training_turn)
        self.assertIs(lc.evaluate_weekend_and_shop, ev_engine.evaluate_weekend_and_shop)
        self.assertIs(lc.replay_last_run, run_replayer.replay_last_run)
        self.assertIs(lc.extract_stitched_run_segments, run_replayer.extract_stitched_run_segments)
        self.assertIs(lc.BadgePillWindow, linux_diegetic_hud.BadgePillWindow)
        self.assertIs(lc.FloatingHUD, linux_diegetic_hud.FloatingHUD)
        self.assertIs(lc.watch_live, linux_diegetic_hud.watch_live)

        # 验证 ev_engine 已拆出清晰子评分器与 4 段周末寻优流水线
        for helper_name in (
            "_score_single_training_cmd",
            "_score_weekday_rest_candidate",
            "_annotate_focus_dual_track",
            "_build_weekend_shop_optimizer",
            "_build_weekend_action_candidates",
            "_solve_weekend_dp_routes",
            "_format_weekend_summary_and_badges",
        ):
            self.assertTrue(
                callable(getattr(ev_engine, helper_name, None)),
                f"ev_engine 缺少预期拆解函数: {helper_name}",
            )

        # 验证薄门面自身控制在轻量级（< 400 行）
        with open(os.path.join(SRC_DIR, "live_coach.py"), encoding="utf-8") as f:
            lc_lines = f.read().splitlines()
        self.assertLess(len(lc_lines), 400, f"live_coach.py 薄门面过大: {len(lc_lines)} 行")


if __name__ == "__main__":
    unittest.main()
