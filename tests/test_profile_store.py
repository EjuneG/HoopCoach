#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_profile_store.py — 轻量多账号物理隔离底座回归测试

覆盖：
1. rt1 冻结壳静态导入红线（仅 stdlib 白名单与 storage_io，禁止 uuid/第三方）；
2. normalize_role_id 与路径穿越/非法字符拦截；
3. 主账号零迁移（13 项键解析到原始 data/、config/ 路径）与副账号扁平隔离；
4. 公共共享键与未知键严禁隔离（ValueError）；
5. 只读调用无副作用（不创建 data/profiles/）；
6. 损坏 profiles.json 安全回退且不覆写磁盘原文件；
7. record_seen_profile 主账号首绑、副账号自动建档、名称增量更新、60s 写入节流、auto_switch 控制；
8. set_active_profile / LQSN_PROFILE 环境变量覆盖 / 跨进程 mtime+size 缓存失效与 revision 递增；
9. change listener 回调顺序与异常隔离；
10. 13 个便捷路径函数与 ensure_parent 行为；
11. list_profiles 排序与 get_active_profile_info 汇总字段。
"""

from __future__ import annotations

import ast
import json
import os
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import profile_store as ps


class TestProfileStoreContracts(unittest.TestCase):
    def test_rt1_imports_whitelist(self):
        path = os.path.join(SRC_DIR, "profile_store.py")
        with open(path, "r", encoding="utf-8") as f:
            tree = ast.parse(f.read(), filename=path)

        allowed = {"__future__", "json", "os", "re", "sys", "threading", "time", "typing", "storage_io"}
        found: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.add(alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    found.add(node.module.split(".")[0])
        self.assertTrue(found.issubset(allowed), f"Disallowed imports: {sorted(found - allowed)}")
        self.assertNotIn("uuid", found)

    def test_normalize_role_id(self):
        self.assertEqual(ps.normalize_role_id("10001"), "10001")
        self.assertEqual(ps.normalize_role_id("  acc_01-A  "), "acc_01-A")
        self.assertEqual(ps.normalize_role_id(20002), "20002")
        self.assertEqual(ps.normalize_role_id(""), "")
        self.assertEqual(ps.normalize_role_id("   "), "")
        self.assertEqual(ps.normalize_role_id(None), "")
        self.assertEqual(ps.normalize_role_id(True), "")
        self.assertEqual(ps.normalize_role_id("../evil"), "")
        self.assertEqual(ps.normalize_role_id("a/b"), "")
        self.assertEqual(ps.normalize_role_id("a\\b"), "")
        self.assertEqual(ps.normalize_role_id("a..b"), "")
        self.assertEqual(ps.normalize_role_id("bad space"), "")
        self.assertEqual(ps.normalize_role_id("中文ID"), "")
        self.assertEqual(ps.normalize_role_id("x" * 65), "")
        self.assertEqual(ps.normalize_role_id("x" * 64), "x" * 64)

    def test_isolated_keys_and_shared_rejection(self):
        expected_13 = (
            "note_pool.json",
            "equip_pool.json",
            "roster_pool.json",
            "card_swap_state.json",
            "account_snapshot.json",
            "daily_queue.json",
            "daily_status.json",
            "note_overrides.json",
            "equip_overrides.json",
            "training_goal.yaml",
            "plans",
            "runs",
            "battles",
        )
        self.assertEqual(ps.ISOLATED_KEYS, expected_13)

        # Canonical & legacy relpaths
        for k in expected_13:
            self.assertTrue(ps.is_isolated_key(k), k)
        self.assertTrue(ps.is_isolated_key("data/note_pool.json"))
        self.assertTrue(ps.is_isolated_key("config/note_overrides.json"))
        self.assertTrue(ps.is_isolated_key("config/equip_overrides.json"))
        self.assertTrue(ps.is_isolated_key("config/training_goal.yaml"))
        self.assertTrue(ps.is_isolated_key("data/runs"))
        self.assertTrue(ps.is_isolated_key("data/runs/detailed_runs.json"))
        self.assertTrue(ps.is_isolated_key("data/runs/archive/r1.json"))
        self.assertTrue(ps.is_isolated_key("data/battles/index.json"))
        self.assertTrue(ps.is_isolated_key("data/plans/my.json"))

        # Wrong prefix, shared files, traversal
        for bad in (
            "verified_mechanics.json",
            "data/verified_mechanics.json",
            "skill_catalog.json",
            "equipment_guide_db.json",
            "event_choices.json",
            "hoopgirls/heads/1001.png",
            "cache/ocr.json",
            "hud_config.json",
            "config/hud_config.json",
            "button_coords.json",
            "app_meta.json",
            "dashboard/data/snapshot.js",
            "data/profiles/20002/note_pool.json",
            "data/training_goal.yaml",
            "config/note_pool.json",
            "data/note_pool.json/extra",
            "data/runs/../hud_config.json",
            "/etc/passwd",
            "",
        ):
            self.assertFalse(ps.is_isolated_key(bad), bad)

    def test_readonly_calls_do_not_create_profiles_dir(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LQSN_PROFILE", None)
                state = ps.load_profiles_state(td)
                self.assertEqual(state["schema_version"], 1)
                self.assertEqual(state["primary_role_id"], "")
                self.assertEqual(state["active_profile_id"], "default")
                self.assertTrue(state["auto_switch_on_login"])
                self.assertEqual(state["profiles"], {})
                self.assertEqual(ps.get_active_profile_id(td), "default")
                self.assertEqual(ps.get_active_role_id(td), "")
                self.assertEqual(ps.get_primary_role_id(td), "")
                self.assertTrue(ps.is_primary_profile(base_dir=td))
                self.assertEqual(ps.resolve_profile_id_for_role("10001", base_dir=td), "default")
                self.assertEqual(ps.resolve_profile_path("note_pool.json", base_dir=td), os.path.join(td, "data", "note_pool.json"))
                self.assertEqual(ps.resolve_profile_path("note_pool.json", profile_id="20002", base_dir=td), os.path.join(td, "data", "profiles", "20002", "note_pool.json"))
                self.assertEqual(ps.ensure_profile_dir("default", base_dir=td), os.path.abspath(td))
                self.assertFalse(os.path.exists(os.path.join(td, "data", "profiles")))

    def test_corrupt_registry_is_preserved_and_falls_back(self):
        with tempfile.TemporaryDirectory() as td:
            reg = ps.get_registry_path(td)
            os.makedirs(os.path.dirname(reg), exist_ok=True)
            corrupt_content = "{not valid json!!!"
            with open(reg, "w", encoding="utf-8") as f:
                f.write(corrupt_content)

            state = ps.load_profiles_state(td)
            self.assertEqual(state["active_profile_id"], "default")
            self.assertEqual(state["profiles"], {})

            with open(reg, "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), corrupt_content)

    def test_primary_and_secondary_resolution_and_wrappers(self):
        with tempfile.TemporaryDirectory() as td:
            primary_expected = {
                "note_pool.json": os.path.join(td, "data", "note_pool.json"),
                "equip_pool.json": os.path.join(td, "data", "equip_pool.json"),
                "roster_pool.json": os.path.join(td, "data", "roster_pool.json"),
                "card_swap_state.json": os.path.join(td, "data", "card_swap_state.json"),
                "account_snapshot.json": os.path.join(td, "data", "account_snapshot.json"),
                "daily_queue.json": os.path.join(td, "data", "daily_queue.json"),
                "daily_status.json": os.path.join(td, "data", "daily_status.json"),
                "note_overrides.json": os.path.join(td, "config", "note_overrides.json"),
                "equip_overrides.json": os.path.join(td, "config", "equip_overrides.json"),
                "training_goal.yaml": os.path.join(td, "config", "training_goal.yaml"),
                "plans": os.path.join(td, "data", "plans"),
                "runs": os.path.join(td, "data", "runs"),
                "battles": os.path.join(td, "data", "battles"),
            }
            wrapper_map = {
                "note_pool.json": ps.get_note_pool_path,
                "equip_pool.json": ps.get_equip_pool_path,
                "roster_pool.json": ps.get_roster_pool_path,
                "card_swap_state.json": ps.get_card_swap_state_path,
                "account_snapshot.json": ps.get_account_snapshot_path,
                "daily_queue.json": ps.get_daily_queue_path,
                "daily_status.json": ps.get_daily_status_path,
                "note_overrides.json": ps.get_note_overrides_path,
                "equip_overrides.json": ps.get_equip_overrides_path,
                "training_goal.yaml": ps.get_training_goal_path,
                "plans": ps.get_plans_dir,
                "runs": ps.get_runs_dir,
                "battles": ps.get_battles_dir,
            }

            ps.record_seen_profile("10001", "主号", base_dir=td)
            for k, exp in primary_expected.items():
                self.assertEqual(ps.resolve_profile_path(k, base_dir=td), exp)
                self.assertEqual(ps.resolve_profile_path(k, profile_id="10001", base_dir=td), exp)
                self.assertEqual(wrapper_map[k](base_dir=td), exp)
                self.assertEqual(
                    wrapper_map[k](profile_id="20002", base_dir=td),
                    os.path.join(td, "data", "profiles", "20002", k),
                )

            # Legacy relpath with subpaths
            self.assertEqual(
                ps.resolve_profile_path("data/runs/detailed_runs.json", profile_id="default", base_dir=td),
                os.path.join(td, "data", "runs", "detailed_runs.json"),
            )
            self.assertEqual(
                ps.resolve_profile_path("data/runs/detailed_runs.json", profile_id="20002", base_dir=td),
                os.path.join(td, "data", "profiles", "20002", "runs", "detailed_runs.json"),
            )
            self.assertEqual(
                ps.resolve_profile_path("runs", "archive", "r1.json", profile_id="20002", base_dir=td, ensure_parent=True),
                os.path.join(td, "data", "profiles", "20002", "runs", "archive", "r1.json"),
            )
            self.assertTrue(os.path.isdir(os.path.join(td, "data", "profiles", "20002", "runs", "archive")))
            self.assertFalse(os.path.exists(os.path.join(td, "data", "profiles", "20002", "runs", "archive", "r1.json")))

            # ensure_parent on dir key with no subpaths creates dir itself
            battles_dir = ps.get_battles_dir(profile_id="30003", base_dir=td, ensure_parent=True)
            self.assertTrue(os.path.isdir(battles_dir))

            # Reject shared / invalid / traversal
            with self.assertRaises(ValueError):
                ps.resolve_profile_path("verified_mechanics.json", base_dir=td)
            with self.assertRaises(ValueError):
                ps.resolve_profile_path("config/hud_config.json", base_dir=td)
            with self.assertRaises(ValueError):
                ps.resolve_profile_path("runs", "../secret.json", base_dir=td)
            with self.assertRaises(ValueError):
                ps.resolve_profile_path("note_pool.json", "extra", base_dir=td)
            with self.assertRaises(ValueError):
                ps.resolve_profile_path("note_pool.json", profile_id="../evil", base_dir=td)

    def test_record_seen_throttle_switch_listeners_and_list(self):
        with tempfile.TemporaryDirectory() as td:
            events: list[tuple[str, str]] = []

            def _good_cb(old_id: str, new_id: str) -> None:
                events.append((old_id, new_id))

            def _bad_cb(_old_id: str, _new_id: str) -> None:
                raise RuntimeError("listener boom")

            ps.register_profile_change_listener(_bad_cb)
            ps.register_profile_change_listener(_good_cb)
            try:
                t0 = 1_700_000_000.0
                with mock.patch.object(ps.time, "time", return_value=t0):
                    r1 = ps.record_seen_profile("10001", "大号", base_dir=td)
                self.assertTrue(r1["is_primary"])
                self.assertTrue(r1["is_new"])
                self.assertFalse(r1["switched"])
                self.assertEqual(r1["profile_id"], "default")
                self.assertFalse(os.path.exists(os.path.join(td, "data", "profiles", "10001")))
                self.assertEqual(events, [])

                # Invalid role_id raises ValueError
                with self.assertRaises(ValueError):
                    ps.record_seen_profile("../bad", base_dir=td)

                # Secondary profile with auto_switch=None (True by default)
                with mock.patch.object(ps.time, "time", return_value=t0 + 5.0):
                    r2 = ps.record_seen_profile("20002", "小号A", base_dir=td)
                self.assertFalse(r2["is_primary"])
                self.assertTrue(r2["is_new"])
                self.assertTrue(r2["switched"])
                self.assertEqual(r2["previous_profile_id"], "default")
                self.assertEqual(r2["profile_id"], "20002")
                self.assertEqual(events, [("default", "20002")])
                for sub in ("plans", "runs", os.path.join("runs", "archive"), "battles"):
                    self.assertTrue(os.path.isdir(os.path.join(td, "data", "profiles", "20002", sub)))

                # Throttled write within 60s when unchanged
                reg_path = ps.get_registry_path(td)
                with mock.patch.object(ps, "_persist_registry", wraps=ps._persist_registry) as spy_write:
                    with mock.patch.object(ps.time, "time", return_value=t0 + 20.0):
                        r2_dup = ps.record_seen_profile("20002", "", base_dir=td)
                    self.assertEqual(spy_write.call_count, 0)
                    self.assertEqual(r2_dup["role_name"], "小号A")
                    self.assertFalse(r2_dup["switched"])
                    self.assertFalse(r2_dup["is_new"])

                    # Non-empty name change bypasses throttle
                    with mock.patch.object(ps.time, "time", return_value=t0 + 25.0):
                        r2_ren = ps.record_seen_profile("20002", "小号新名", base_dir=td)
                    self.assertEqual(spy_write.call_count, 1)
                    self.assertEqual(r2_ren["role_name"], "小号新名")

                    # After 60s writes updated last_seen_at
                    with mock.patch.object(ps.time, "time", return_value=t0 + 100.0):
                        ps.record_seen_profile("20002", "", base_dir=td)
                    self.assertEqual(spy_write.call_count, 2)

                # Disable auto_switch_on_login -> new role 30003 does not switch active
                self.assertFalse(ps.set_auto_switch_on_login(False, base_dir=td))
                with mock.patch.object(ps.time, "time", return_value=t0 + 110.0):
                    r3 = ps.record_seen_profile("30003", "小号B", base_dir=td)
                self.assertFalse(r3["switched"])
                self.assertEqual(ps.get_active_profile_id(td), "20002")

                # list_profiles: primary first, then secondaries sorted by last_seen_at desc
                listing = ps.list_profiles(td)
                self.assertEqual([x["id"] for x in listing], ["default", "30003", "20002"])
                self.assertTrue(listing[0]["is_primary"])
                self.assertFalse(listing[0]["is_active"])
                self.assertTrue(listing[2]["is_active"])

                # get_active_profile_info
                info = ps.get_active_profile_info(td)
                self.assertEqual(info["profile_id"], "20002")
                self.assertEqual(info["role_id"], "20002")
                self.assertEqual(info["role_name"], "小号新名")
                self.assertFalse(info["is_primary"])
                self.assertEqual(info["primary_role_id"], "10001")
                self.assertFalse(info["auto_switch_on_login"])
                self.assertEqual(info["profile_count"], 3)

                # set_active_profile validation
                with self.assertRaises(KeyError):
                    ps.set_active_profile("99999", base_dir=td)
                created = ps.set_active_profile("40004", base_dir=td, create_if_missing=True)
                self.assertTrue(created["switched"])
                self.assertEqual(created["active_profile_id"], "40004")
                self.assertEqual(events[-1], ("20002", "40004"))

                # Switching by primary_role_id resolves to "default"
                back = ps.set_active_profile("10001", base_dir=td)
                self.assertTrue(back["switched"])
                self.assertEqual(back["active_profile_id"], "default")
                self.assertTrue(back["is_primary"])
                self.assertEqual(events[-1], ("40004", "default"))

                # Cross-process rewrite of profiles.json invalidates cache & bumps revision
                rev_before = ps.get_profile_revision(td)
                with open(reg_path, "r", encoding="utf-8") as f:
                    raw = json.load(f)
                raw["active_profile_id"] = "30003"
                raw["extra_note_for_size_diff"] = "x"
                time.sleep(0.01)
                with open(reg_path, "w", encoding="utf-8") as f:
                    json.dump(raw, f, indent=2, ensure_ascii=False)
                self.assertGreater(ps.get_profile_revision(td), rev_before)
                self.assertEqual(ps.get_active_profile_id(td), "30003")

                # LQSN_PROFILE env override
                with mock.patch.dict(os.environ, {"LQSN_PROFILE": "  20002  "}):
                    self.assertEqual(ps.get_active_profile_id(td), "20002")
                    self.assertEqual(ps.get_active_role_id(td), "20002")
                    self.assertFalse(ps.is_primary_profile(base_dir=td))
                with mock.patch.dict(os.environ, {"LQSN_PROFILE": "../evil"}):
                    self.assertEqual(ps.get_active_profile_id(td), "30003")
            finally:
                ps.unregister_profile_change_listener(_bad_cb)
                ps.unregister_profile_change_listener(_good_cb)


if __name__ == "__main__":
    unittest.main()
