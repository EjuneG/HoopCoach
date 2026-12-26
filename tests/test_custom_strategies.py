#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_custom_strategies.py — 玩家自定义策略权重（L1 JSON）全链路回归单测

覆盖：
1. strategies/custom/*.json 自动发现、过滤 _/. 开头文件、重名消歧、基座深合并与 score_training_turn() 实际打分变化；
2. 畸形 JSON / 非法数值（NaN、字符串、布尔、负数倍率、风控倒挂）/ 路径穿越安全拒载与回退；
3. 历史死键与未知键温和告警，以及官方模板 strategies/custom_template.example.json 零告警自检；
4. hud_config.json 持久化、删除文件后平滑回退、云同步缺失文件平滑回退；
5. bootstrap / updater 热更保护边界与 build_update_bundle 跳过 strategies/custom/；
6. hud_badges 非实验抑制、issue_reporter 诊断透传、win_launcher 下拉刷新与非实验提醒回归。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT_DIR, os.path.join(ROOT_DIR, "src"), os.path.join(ROOT_DIR, "scripts")):
    if p not in sys.path:
        sys.path.insert(0, p)

import bootstrap
import build_update_bundle
import cloud_sync
import coach_catalogs as cc
import ev_engine as ev
import hud_badges
import issue_reporter
import live_coach as lc
import updater
from tests._ev_fixtures import make_cmd, make_state


def _make_sample_turn() -> tuple[dict, list[dict]]:
    state = make_state(exp_round=14, round_no=10, ps=100, prop_val=420, prop_max_val=1600)
    cmds = [
        make_cmd(1, {101: 28, 105: 10}, ps=-20),
        make_cmd(2, {102: 28, 106: 10}, ps=-20),
    ]
    return state, cmds


class TestCustomStrategies(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.custom_dir = os.path.join(self._tmp.name, "custom")
        os.makedirs(self.custom_dir, exist_ok=True)
        self.hud_cfg_file = os.path.join(self._tmp.name, "hud_config.json")
        self._p1 = mock.patch.object(cc, "CUSTOM_STRATEGY_DIR", self.custom_dir)
        self._p2 = mock.patch.object(lc, "CUSTOM_STRATEGY_DIR", self.custom_dir)
        self._p3 = mock.patch.object(cc, "HUD_CONFIG_FILE", self.hud_cfg_file)
        self._p4 = mock.patch.object(lc, "HUD_CONFIG_FILE", self.hud_cfg_file)
        self._p1.start()
        self._p2.start()
        self._p3.start()
        self._p4.start()

    def tearDown(self) -> None:
        self._p4.stop()
        self._p3.stop()
        self._p2.stop()
        self._p1.stop()
        self._tmp.cleanup()

    def _write_custom(self, filename: str, payload) -> str:
        path = os.path.join(self.custom_dir, filename)
        with open(path, "w", encoding="utf-8") as f:
            if isinstance(payload, str):
                f.write(payload)
            else:
                json.dump(payload, f, ensure_ascii=False, indent=2)
        return path

    def test_template_example_is_valid_and_zero_warnings(self):
        tpl_path = os.path.join(ROOT_DIR, "strategies", "custom_template.example.json")
        self.assertTrue(os.path.isfile(tpl_path))
        with open(tpl_path, "r", encoding="utf-8") as f:
            raw = json.load(f)
        self._write_custom("from_template.json", raw)
        loaded = lc.load_strategy("custom:from_template")
        self.assertTrue(loaded.get("_is_custom"))
        self.assertEqual(loaded.get("_strategy_key"), "custom:from_template")
        self.assertEqual(loaded.get("_base_strategy"), "training_flow")
        self.assertEqual(loaded.get("_custom_warnings"), [])
        self.assertFalse(lc.is_experimental_strategy(loaded))

    def test_discover_deep_merge_and_score_change(self):
        # 应忽略 _ 与 . 开头文件及非 json 文件
        self._write_custom("_draft.json", {"name": "草稿"})
        self._write_custom(".hidden.json", {"name": "隐藏"})
        self._write_custom("notes.txt", "ignore me")
        self._write_custom(
            "jump_rush.json",
            {
                "schema_version": 1,
                "kind": "weights",
                "name": "速拉弹跳流",
                "short_label": "自·弹跳",
                "base": "training_flow",
                "weights": {
                    "stat_base_value": {"102": 1.8},
                    "equip_rainbow_realized_delta": 64.0,
                    "keep_gold_mult": 1.25,
                },
                "risk_control": {
                    "max_acceptable_fail_rate": 20,
                    "hard_reject_fail_rate": 40,
                },
                "future_l2_section": {"ignored_safely": True},
            },
        )

        discovered = lc.discover_custom_strategies()
        self.assertEqual(len(discovered), 1)
        self.assertEqual(discovered[0]["key"], "custom:jump_rush")
        self.assertEqual(discovered[0]["label"], "自定义 · 速拉弹跳流")
        self.assertFalse(discovered[0]["experimental"])

        opts = lc.list_strategy_options()
        opt_dict = dict(opts)
        self.assertIn("training_flow", opt_dict)
        self.assertIn("custom:jump_rush", opt_dict)

        strat = lc.load_strategy("custom:jump_rush")
        base = lc.load_strategy("training_flow")
        # 深合并：102 被覆盖为 1.8，其余 101/103/104/105/106 完整继承基座 1.0
        self.assertAlmostEqual(strat["weights"]["stat_base_value"]["102"], 1.8)
        self.assertAlmostEqual(strat["weights"]["stat_base_value"]["101"], 1.0)
        self.assertAlmostEqual(strat["weights"]["equip_rainbow_realized_delta"], 64.0)
        self.assertAlmostEqual(
            strat["weights"]["manager_unit_bar_ev"],
            base["weights"]["manager_unit_bar_ev"],
        )
        self.assertEqual(strat["risk_control"]["max_acceptable_fail_rate"], 20)
        self.assertEqual(strat["risk_control"]["hard_reject_fail_rate"], 40)

        # resolve_turn_strategy O(1) 直返钩子
        self.assertIs(ev.resolve_turn_strategy(strat, {}), strat)
        # 可选标量覆盖键生效且不影响官方基座
        self.assertEqual(ev._fast_strategy_archetype(base), ("training", 1.0, 1.0))
        self.assertEqual(ev._fast_strategy_archetype(strat), ("training", 1.25, 1.0))

        # score_training_turn 实际权重变化：弹跳(idx=2) 分数显著拉升并反超投射(idx=1)
        state, cmds = _make_sample_turn()
        base_scored = {r["idx"]: r["score"] for r in lc.score_training_turn(state, cmds, base)}
        cust_scored = {r["idx"]: r["score"] for r in lc.score_training_turn(state, cmds, strat)}
        self.assertGreater(cust_scored[2], base_scored[2] + 15.0)
        self.assertGreater(cust_scored[2], cust_scored[1] + 15.0)

    def test_duplicate_display_names_disambiguated(self):
        self._write_custom("v1.json", {"name": "同好策略"})
        self._write_custom("v2.json", {"name": "同好策略"})
        discovered = lc.discover_custom_strategies()
        labels = [d["label"] for d in discovered]
        self.assertEqual(len(set(labels)), 2)
        self.assertIn("自定义 · 同好策略 (v1)", labels)
        self.assertIn("自定义 · 同好策略 (v2)", labels)

    def test_malformed_illegal_values_and_path_traversal_safely_rejected(self):
        # 1. 畸形 JSON
        self._write_custom("broken.json", "{invalid json")
        # 2. NaN / 字符串 / 布尔 / 负数倍率 / 风控倒挂
        self._write_custom("nan_val.json", '{"name": "NaN", "weights": {"equip_rainbow_realized_delta": NaN}}')
        self._write_custom("str_val.json", {"name": "Str", "weights": {"manager_unit_bar_ev": "abc"}})
        self._write_custom("bool_val.json", {"name": "Bool", "weights": {"manager_unit_bar_ev": True}})
        self._write_custom("neg_mult.json", {"name": "Neg", "weights": {"stamina_potential_scale_weekday": -0.5}})
        self._write_custom(
            "bad_rc.json",
            {"name": "BadRC", "risk_control": {"max_acceptable_fail_rate": 40, "hard_reject_fail_rate": 20}},
        )
        # 3. 含历史死键与未知键（应温和告警但仍合法加载）
        self._write_custom(
            "warn_ok.json",
            {
                "name": "带历史键",
                "weights": {
                    "manager_base_bonus": 99.0,
                    "typo_unknown_key": 12.0,
                    "equip_rainbow_realized_delta": 58.0,
                },
            },
        )

        discovered = lc.discover_custom_strategies()
        self.assertEqual([d["key"] for d in discovered], ["custom:warn_ok"])
        self.assertGreaterEqual(len(discovered[0]["warnings"]), 2)
        diags = lc.get_custom_strategy_diagnostics()
        self.assertEqual(len(diags), 6)

        # 畸形/非法策略直载均安全回退 training_flow
        for bad_key in ("custom:broken", "custom:nan_val", "custom:str_val", "custom:neg_mult", "custom:bad_rc"):
            fb = lc.load_strategy(bad_key)
            self.assertEqual(fb.get("_strategy_key"), "training_flow")
            self.assertFalse(fb.get("_is_custom"))

        # 路径穿越防护
        for evil in (
            "custom:../training_flow",
            "custom:..\\training_flow",
            "custom:sub/evil",
            "custom:_draft",
            "custom:.hidden",
        ):
            self.assertIsNone(lc.resolve_strategy_name(evil))
            self.assertEqual(lc.normalize_strategy_name(evil), "training_flow")
            fb = lc.load_strategy(evil)
            self.assertEqual(fb.get("_strategy_key"), "training_flow")

    def test_hud_config_persistence_deletion_fallback_and_cloud_sync_fallback(self):
        p = self._write_custom("my_persist.json", {"name": "持久化测试", "base": "store_flow"})
        cfg = lc.get_default_hud_config()
        cfg["strategy_name"] = "custom:my_persist"
        saved = lc.save_hud_config(cfg)
        self.assertEqual(saved["strategy_name"], "custom:my_persist")
        reloaded = lc.load_hud_config()
        self.assertEqual(reloaded["strategy_name"], "custom:my_persist")

        # 删除自定义文件后，重新读取配置平滑回退 training_flow
        os.remove(p)
        after_del = lc.load_hud_config()
        self.assertEqual(after_del["strategy_name"], "training_flow")

        # 云同步拉回 custom:...：本机无文件时平滑回退 training_flow；有合法文件时保留
        with tempfile.TemporaryDirectory() as sync_root:
            os.makedirs(os.path.join(sync_root, "config"), exist_ok=True)
            bundle = {
                "preferences": {
                    "hud_config": {
                        "strategy_name": "custom:remote_only",
                        "diegetic_mode": True,
                    }
                }
            }
            res1 = cloud_sync.apply_sync_bundle_to_local(bundle, base_dir=sync_root)
            self.assertTrue(res1["ok"])
            with open(os.path.join(sync_root, "config", "hud_config.json"), "r", encoding="utf-8") as f:
                disk1 = json.load(f)
            self.assertEqual(disk1["strategy_name"], "training_flow")

            # 在目标根目录放入对应合法自定义策略后再应用同步包，应保留 custom:remote_only
            sync_custom_dir = os.path.join(sync_root, "strategies", "custom")
            os.makedirs(sync_custom_dir, exist_ok=True)
            with open(os.path.join(sync_custom_dir, "remote_only.json"), "w", encoding="utf-8") as f:
                json.dump({"name": "远端同步策略", "base": "training_flow"}, f, ensure_ascii=False)
            res2 = cloud_sync.apply_sync_bundle_to_local(bundle, base_dir=sync_root)
            self.assertTrue(res2["ok"])
            with open(os.path.join(sync_root, "config", "hud_config.json"), "r", encoding="utf-8") as f:
                disk2 = json.load(f)
            self.assertEqual(disk2["strategy_name"], "custom:remote_only")

    def test_hot_update_protection_and_patch_bundle_skips_custom_dir(self):
        self.assertTrue(bootstrap.is_protected_relpath("strategies/custom/foo.json"))
        self.assertTrue(updater.is_protected_relpath("strategies/custom/foo.json"))
        self.assertTrue(bootstrap.is_protected_relpath("strategies/custom"))
        self.assertFalse(bootstrap.is_protected_relpath("strategies/training_flow.json"))
        self.assertFalse(bootstrap.is_protected_relpath("strategies/custom_template.example.json"))

        # 构造模拟仓库根目录，验证 build_patch_zip 跳过 strategies/custom/ 且打包模板与文档
        with tempfile.TemporaryDirectory() as fake_repo:
            os.makedirs(os.path.join(fake_repo, "strategies", "custom"), exist_ok=True)
            os.makedirs(os.path.join(fake_repo, "docs"), exist_ok=True)
            with open(os.path.join(fake_repo, "strategies", "training_flow.json"), "w", encoding="utf-8") as f:
                f.write("{}")
            with open(
                os.path.join(fake_repo, "strategies", "custom_template.example.json"), "w", encoding="utf-8"
            ) as f:
                f.write("{}")
            with open(os.path.join(fake_repo, "strategies", "custom", "my_secret.json"), "w", encoding="utf-8") as f:
                f.write('{"name": "private"}')
            with open(os.path.join(fake_repo, "docs", "custom_strategy_guide.md"), "w", encoding="utf-8") as f:
                f.write("# guide")

            patch_zip = os.path.join(fake_repo, "patch.zip")
            build_update_bundle.build_patch_zip(fake_repo, patch_zip, {"version": "v0.99.0"})
            with zipfile.ZipFile(patch_zip, "r") as zf:
                names = set(zf.namelist())
            self.assertIn("strategies/training_flow.json", names)
            self.assertIn("strategies/custom_template.example.json", names)
            self.assertIn("docs/custom_strategy_guide.md", names)
            self.assertFalse(any(n.startswith("strategies/custom/") for n in names))

    def test_badges_and_issue_reporter_and_launcher_refresh(self):
        # 哪怕基于实验流派 store_flow，自定义策略也不触发实验标语与催反馈
        self._write_custom("my_store.json", {"name": "自调商店流", "base": "store_flow"})
        cust_store = lc.load_strategy("custom:my_store")
        self.assertEqual(hud_badges.get_experimental_strategy_label(cust_store), "")
        self.assertFalse(lc.is_experimental_strategy(cust_store))
        arch_info = ev.detect_lineup_archetype(lc.make_initial_state(), cust_store)
        self.assertEqual(arch_info["archetype"], "store")
        self.assertFalse(arch_info["is_experimental"])
        self.assertEqual(arch_info["warning"], "")

        # issue_reporter 诊断明确透传自定义策略与基座
        diag = issue_reporter.collect_diagnostic_info(
            {
                "strategy": "custom:my_store",
                "is_custom_strategy": True,
                "base_strategy": "store_flow",
            }
        )
        self.assertEqual(diag["strategy"], "custom:my_store")
        self.assertTrue(diag["is_custom_strategy"])
        self.assertEqual(diag["base_strategy"], "store_flow")
        md = issue_reporter.build_issue_markdown("advice", "测试标题", "测试内容", diag)
        self.assertIn("custom:my_store", md)
        self.assertIn("自定义 · 基座=`store_flow`", md)

        # win_launcher 动态刷新下拉 + 删除回退 + 非实验提醒隐藏（纯内存桩，不弹窗抢屏）
        import win_launcher

        class _DummyVar:
            def __init__(self, v=""):
                self.v = v

            def get(self):
                return self.v

            def set(self, v):
                self.v = v

        class _DummyDropdown:
            def __init__(self):
                self.values = []

            def set_values(self, vals):
                self.values = list(vals)

        class _DummyWidget:
            def __init__(self):
                self.packed = False
                self.text = ""

            def configure(self, **kw):
                if "text" in kw:
                    self.text = kw["text"]

            def winfo_manager(self):
                return "pack" if self.packed else ""

            def pack(self, **_kw):
                self.packed = True

            def pack_forget(self):
                self.packed = False

        app = win_launcher.LQSNCoachDesktopApp.__new__(win_launcher.LQSNCoachDesktopApp)
        app._dpi_scale = 1.0
        app._s = lambda px, min_px=1: max(min_px, int(px))
        app._strategy_options = lc.list_strategy_options()
        app.strategy_name = "custom:my_store"
        app.strategy = cust_store
        app.hud_cfg = lc.get_default_hud_config()
        app.hud_cfg["strategy_name"] = "custom:my_store"
        app.var_strategy = _DummyVar("自定义 · 自调商店流")
        app.cb_strategy = _DummyDropdown()
        app._strategy_warn_frame = _DummyWidget()
        app._lbl_strategy_warn = _DummyWidget()
        app._lbl_custom_strat_note = _DummyWidget()
        app.hud = mock.MagicMock()
        app._dashboard_engine = None
        app._dashboard_monitor = None
        app._save_hud_cfg = mock.MagicMock()
        app._flash_strategy_saved = mock.MagicMock()
        app._render_current_state = mock.MagicMock()

        # 刷新后下拉应包含自定义策略，且实验版暖黄卡隐藏
        app._on_refresh_strategies()
        self.assertIn("自定义 · 自调商店流", app.cb_strategy.values)
        self.assertFalse(app._strategy_warn_frame.packed)

        # 切到已转正的商店流时暖黄卡仍保持隐藏
        app.var_strategy.set(dict(lc.STRATEGY_OPTIONS)["store_flow"])
        app._on_strategy_changed()
        self.assertFalse(app._strategy_warn_frame.packed)

        # 切到官方实验流派扭蛋流时暖黄卡应展开
        app.var_strategy.set(dict(lc.STRATEGY_OPTIONS)["gacha_flow"])
        app._on_strategy_changed()
        self.assertTrue(app._strategy_warn_frame.packed)

        # 切回自定义策略后暖黄卡收起
        app.var_strategy.set("自定义 · 自调商店流")
        app._on_strategy_changed()
        self.assertFalse(app._strategy_warn_frame.packed)

        # 删除自定义文件并点击刷新，应平滑回退训练流
        os.remove(os.path.join(self.custom_dir, "my_store.json"))
        app._on_refresh_strategies()
        self.assertEqual(app.strategy_name, "training_flow")
        self.assertNotIn("自定义 · 自调商店流", app.cb_strategy.values)


if __name__ == "__main__":
    unittest.main()
