#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests/test_issue_reporter.py — 诊断包状态快照增量字段与脱敏守卫测试。"""

import json
import os
import sys
import unittest
from unittest import mock
import urllib.error

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import issue_reporter as ir


class TestIssueReporterSnapshot(unittest.TestCase):
    def test_snapshot_props_and_prop_max_filter_non_ints(self):
        state = {
            "round": 8,
            "exp_round": 15,
            "props": {101: 680, "102": 720, 103: 12.5, 104: "bad", 105: True, 106: None},
            "prop_max": {101: 1600, "102": 1800, 103: False, 104: "1600"},
        }
        snap = ir.build_state_snapshot(state)
        self.assertEqual(snap["props"], {"101": 680, "102": 720})
        self.assertEqual(snap["prop_max"], {"101": 1600, "102": 1800})

    def test_snapshot_last_train_cmds_whitelist_and_aliases(self):
        raw_cmds = [
            {
                "idx": 1,
                "gains": {101: 45, 105: 12, 106: "bad", 104: False},
                "total_stat_gain": 57,
                "ps": -20,
                "fail_rate": 12,
                "sup_count": 2,
                "rainbow_count": 1,
                "is_manager": True,
                "currency_tbl": {21: 10, "22": 5, 23: "drop", 24: False},
                "npc_currency_tbl": {23: 3},
                "player_name": "SecretBob",
                "uid": "1234567890",
                "local_path": "/home/alice_dev/secret.txt",
            },
            {
                "idx": 2,
                "stat_gain": {101: 28, 102: 14, 103: "x"},
                "ps": -18,
                "fail_rate": 0,
                "sup_cnt": 1,
                "crit_cnt": 0,
                "is_mgr": False,
                "currency_tbl": {},
                "npc_currency_tbl": {},
                "extra_token": "ghp_secret1234567890abcdef",
            },
            {
                "idx": 3,
                "gains": {103: 30, 104: 18},
                "ps": -16,
            },
        ]
        snap = ir.build_state_snapshot({"round": 5}, extra={"last_train_cmds": raw_cmds})
        cmds = snap["last_train_cmds"]
        self.assertEqual(len(cmds), 3)

        allowed_keys = {
            "idx",
            "gains",
            "stat_gain",
            "ps",
            "fail_rate",
            "sup_cnt",
            "crit_cnt",
            "is_mgr",
            "currency_tbl",
            "npc_currency_tbl",
        }
        for c in cmds:
            self.assertTrue(set(c.keys()).issubset(allowed_keys), f"意外字段泄露: {c.keys()}")

        self.assertEqual(cmds[0]["idx"], 1)
        self.assertEqual(cmds[0]["gains"], {"101": 45, "105": 12})
        self.assertEqual(cmds[0]["stat_gain"], 57)
        self.assertEqual(cmds[0]["sup_cnt"], 2)
        self.assertEqual(cmds[0]["crit_cnt"], 1)
        self.assertTrue(cmds[0]["is_mgr"])
        self.assertEqual(cmds[0]["currency_tbl"], {"21": 10, "22": 5})
        self.assertEqual(cmds[0]["npc_currency_tbl"], {"23": 3})

        self.assertEqual(cmds[1]["stat_gain"], {"101": 28, "102": 14})
        self.assertEqual(cmds[1]["gains"], {"101": 28, "102": 14})
        self.assertFalse(cmds[1]["is_mgr"])

        self.assertEqual(cmds[2]["gains"], {"103": 30, "104": 18})
        self.assertEqual(cmds[2]["stat_gain"], 48)

        serialized = str(snap)
        self.assertNotIn("SecretBob", serialized)
        self.assertNotIn("alice_dev", serialized)
        self.assertNotIn("ghp_secret", serialized)

    def test_snapshot_gasha_ocr_items_optional_and_whitelisted(self):
        snap_absent = ir.build_state_snapshot({"round": 2})
        self.assertNotIn("gasha_ocr_items", snap_absent)

        snap_present = ir.build_state_snapshot(
            {
                "round": 3,
                "gasha_ocr_items": [
                    {
                        "slot": 1,
                        "cfg_id": 30063,
                        "enhanced": True,
                        "image_path": r"C:\Users\BobPlayer\snap.png",
                        "raw_text": "token=ghp_1234567890abcdef",
                    },
                    {"slot": 2, "cfg_id": 30011, "enhanced": False},
                ],
            }
        )
        self.assertEqual(
            snap_present["gasha_ocr_items"],
            [
                {"slot": 1, "cfg_id": 30063, "enhanced": True},
                {"slot": 2, "cfg_id": 30011, "enhanced": False},
            ],
        )

    def test_snapshot_extra_sanitized_recursively(self):
        snap = ir.build_state_snapshot(
            {"round": 1, "props": {101: 100}},
            extra={"note": "path=/home/alice_dev/log.txt token=ghp_1234567890abcdef1234567890"},
        )
        self.assertNotIn("alice_dev", snap["note"])
        self.assertNotIn("ghp_1234567890", snap["note"])
        self.assertIn("/home/<USER>/", snap["note"])
        self.assertIn("<REDACTED_TOKEN>", snap["note"])

    def test_launchers_forward_last_train_cmds_to_build_state_snapshot(self):
        # 守卫 win_launcher.py 与 dashboard_server.py 均在 build_state_snapshot 调用处透传 last_train_cmds
        for rel in ("src/win_launcher.py", "src/dashboard_server.py"):
            with open(os.path.join(ROOT_DIR, rel), "r", encoding="utf-8") as f:
                src_txt = f.read()
            self.assertIn("build_state_snapshot", src_txt)
            self.assertIn('"last_train_cmds"', src_txt, f"{rel} 未向 build_state_snapshot 透传 last_train_cmds")


class _FakeWorkerResponse:
    def __init__(self, payload: dict):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self) -> bytes:
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestSubmitFeedbackDedupCache(unittest.TestCase):
    def setUp(self) -> None:
        ir.clear_recent_feedback_cache()

    def tearDown(self) -> None:
        ir.clear_recent_feedback_cache()

    def test_duplicate_submit_within_60s_returns_cached_result_without_http(self) -> None:
        call_count = 0

        def _fake_open(req, **_kw):
            nonlocal call_count
            call_count += 1
            return _FakeWorkerResponse(
                {
                    "ok": True,
                    "issue_number": 100 + call_count,
                    "issue_url": f"https://github.com/EjuneG/HoopCoach/issues/{100 + call_count}",
                }
            )

        fake_clock = [1000.0]
        with (
            mock.patch.object(ir.time, "monotonic", side_effect=lambda: fake_clock[0]),
            mock.patch.object(ir.pc, "open_url_resilient", side_effect=_fake_open),
        ):
            ok1, res1 = ir.submit_feedback_via_worker(
                "https://api.example.com", "advice", " 商店推荐异常 ", "大乐透没买\n"
            )
            self.assertTrue(ok1)
            self.assertEqual(res1["issue_number"], 101)
            self.assertEqual(call_count, 1)

            # 30 秒后手滑连点（前后空白不同但 strip 后一致）-> 命中防连点缓存，不发 HTTP 请求
            fake_clock[0] = 1030.0
            ok2, res2 = ir.submit_feedback_via_worker(
                "https://api.example.com", "advice", "商店推荐异常", "  大乐透没买  "
            )
            self.assertTrue(ok2)
            self.assertEqual(res2["issue_number"], 101)
            self.assertEqual(res2["issue_url"], res1["issue_url"])
            self.assertTrue(res2.get("deduplicated"))
            self.assertEqual(call_count, 1)

            # 不同内容不命中缓存，正常发送
            ok_diff, res_diff = ir.submit_feedback_via_worker(
                "https://api.example.com", "advice", "另一条反馈", "能量胶没买"
            )
            self.assertTrue(ok_diff)
            self.assertEqual(res_diff["issue_number"], 102)
            self.assertEqual(call_count, 2)

            # 超过 60s TTL 后原内容可再次正常提交
            fake_clock[0] = 1061.0
            ok3, res3 = ir.submit_feedback_via_worker(
                "https://api.example.com", "advice", "商店推荐异常", "大乐透没买"
            )
            self.assertTrue(ok3)
            self.assertEqual(res3["issue_number"], 103)
            self.assertFalse(res3.get("deduplicated", False))
            self.assertEqual(call_count, 3)

    def test_failed_submit_is_never_cached_and_can_retry_immediately(self) -> None:
        attempts = 0

        def _flaky_open(req, **_kw):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise urllib.error.URLError("temporary timeout")
            if attempts == 2:
                return _FakeWorkerResponse({"ok": False, "error": "rate limited"})
            return _FakeWorkerResponse(
                {
                    "ok": True,
                    "issue_number": 205,
                    "issue_url": "https://github.com/EjuneG/HoopCoach/issues/205",
                }
            )

        with mock.patch.object(ir.pc, "open_url_resilient", side_effect=_flaky_open):
            ok1, res1 = ir.submit_feedback_via_worker(
                "https://api.example.com", "bug", "角标偏移", "营地页面角标偏右"
            )
            self.assertFalse(ok1)
            self.assertIn("error", res1)

            ok2, res2 = ir.submit_feedback_via_worker(
                "https://api.example.com", "bug", "角标偏移", "营地页面角标偏右"
            )
            self.assertFalse(ok2)
            self.assertIn("rate limited", res2["error"])

            ok3, res3 = ir.submit_feedback_via_worker(
                "https://api.example.com", "bug", "角标偏移", "营地页面角标偏右"
            )
            self.assertTrue(ok3)
            self.assertEqual(res3["issue_number"], 205)
            self.assertEqual(attempts, 3)

            # 第 3 次成功后，紧接着第 4 次才命中缓存
            ok4, res4 = ir.submit_feedback_via_worker(
                "https://api.example.com", "bug", "角标偏移", "营地页面角标偏右"
            )
            self.assertTrue(ok4)
            self.assertEqual(res4["issue_number"], 205)
            self.assertTrue(res4.get("deduplicated"))
            self.assertEqual(attempts, 3)

            # 同文字补传截图时不应被无图缓存拦截
            ok5, res5 = ir.submit_feedback_via_worker(
                "https://api.example.com",
                "bug",
                "角标偏移",
                "营地页面角标偏右",
                screenshot_b64="aGVsbG8=",
                screenshot_mime="image/png",
            )
            self.assertTrue(ok5)
            self.assertFalse(res5.get("deduplicated", False))
            self.assertEqual(attempts, 4)


class TestDiagnosticUpgradeAndPrivacyGuards(unittest.TestCase):
    def setUp(self):
        ir.clear_recent_feedback_cache()

    def test_sanitize_hud_config_whitelist_strips_salt_and_unknown_keys(self):
        raw_cfg = {
            "schema_version": 4,
            "diegetic_mode": True,
            "strategy_name": "blizzard_store",
            "skill_mode": "manual",
            "note_scan_min_rank": 6,
            "follow_game_focus": True,
            "crowd_dict_enabled": True,
            "crowd_dict_pull_enabled": True,
            "crowd_dict_install_salt": "SECRET_SALT_ABCDEF1234",
            "hud_positions": {"badge": [10, 20]},
            "recommendations": {"shop": True},
            "focus": {"stat": 101, "bonus": 1.15},
            "unexpected_private_key": "should_not_export",
        }
        safe_full = ir.sanitize_hud_config(raw_cfg, include_positions=True)
        self.assertEqual(safe_full["strategy_name"], "blizzard_store")
        self.assertEqual(safe_full["skill_mode"], "manual")
        self.assertEqual(safe_full["note_scan_min_rank"], 6)
        self.assertIn("hud_positions", safe_full)
        self.assertNotIn("crowd_dict_install_salt", safe_full)
        self.assertNotIn("unexpected_private_key", safe_full)
        self.assertNotIn("SECRET_SALT_ABCDEF1234", json.dumps(safe_full))

        safe_compact = ir.sanitize_hud_config(raw_cfg, include_positions=False)
        self.assertNotIn("hud_positions", safe_compact)

    def test_sanitize_text_and_recursive_block_new_secrets_and_escaped_quotes(self):
        import tempfile
        import platform_compat as pc

        with tempfile.TemporaryDirectory() as tmp:
            cfg_dir = os.path.join(tmp, "config")
            os.makedirs(cfg_dir, exist_ok=True)
            with open(os.path.join(cfg_dir, "app_meta.json"), "w", encoding="utf-8") as f:
                json.dump({"feedback_app_key": "APPKEY_LIVE_99887766"}, f)

            raw = (
                'key=APPKEY_LIVE_99887766 v_nick_deadbeef0123 '
                'role_name=\\"GuildLeader\\" friend_name="BestBuddy" '
                'crowd_dict_install_salt=my_salt_xyz123'
            )
            with mock.patch.object(pc, "CONFIG_DIR", cfg_dir):
                cleaned = ir.sanitize_text(raw)
            for forbidden in (
                "APPKEY_LIVE_99887766",
                "v_nick_deadbeef0123",
                "GuildLeader",
                "BestBuddy",
                "my_salt_xyz123",
            ):
                self.assertNotIn(forbidden, cleaned)
            self.assertIn("<REDACTED_APP_KEY>", cleaned)
            self.assertIn("v_nick_<REDACTED>", cleaned)

        nested = ir.sanitize_recursive({
            "role_id": "100998877",
            "primary_role_id": "100998877",
            "role_name": "CaptainA",
            "friend": "FriendB",
            "friend_eid": "eid_999",
            "borrow_lenders": ["LenderC"],
            "nickname_bindings": {"v_nick_11223344": "RealNameD"},
            "crowd_dict_install_salt": "salt_secret",
            "feedback_app_key": "app_key_secret",
            "safe_count": 42,
        })
        dump = json.dumps(nested, ensure_ascii=False)
        for forbidden in ("100998877", "CaptainA", "FriendB", "eid_999", "LenderC", "RealNameD", "salt_secret", "app_key_secret"):
            self.assertNotIn(forbidden, dump)
        self.assertEqual(nested["safe_count"], 42)

    def test_snapshot_includes_new_ocr_dicts_and_crowd_dict_overlay(self):
        state = {
            "round": 15,
            "exp_round": 24,
            "props": {101: 800},
            "_formation_main_char_ocr_diag": {
                "seq": 3,
                "ok": True,
                "char_id": 1046,
                "char_name": "夜上",
                "prev_char_id": 1037,
                "match_method": "exact",
                "elapsed_ms": 48,
                "role_name": "MustDropMe",
            },
            "_store_ocr_diag": {
                31220: {
                    "name": "苦荞茶",
                    "cat": "stamina",
                    "mode": "single",
                    "confidence": 0.91234,
                    "approx": False,
                    "reason": "ocr_exact",
                    "friend": "MustDropFriend",
                }
            },
            "_gasha_blizzard_learned_diag": {
                30309: {
                    "orig_cfg_id": 30309,
                    "base_cfg_id": 30009,
                    "price": 120,
                    "tier_color": "gold",
                    "reason": "ocr_chain",
                    "title": "极光护腕",
                }
            },
        }
        snap = ir.build_state_snapshot(
            state,
            extra={
                "crowd_dict_overlay": {
                    "dict_version": "2027.01.01",
                    "source": "cache",
                    "store_blizzard_count": 19,
                    "store_ch5_count": 4,
                    "gasha_count": 8,
                    "ingest_paused": False,
                    "last_refresh_result": "ok",
                }
            },
        )
        self.assertEqual(snap["formation_main_char_ocr_diag"]["char_id"], 1046)
        self.assertEqual(snap["formation_main_char_ocr_diag"]["match_method"], "exact")
        self.assertNotIn("MustDropMe", json.dumps(snap))
        self.assertEqual(snap["store_ocr_diag"]["31220"]["name"], "苦荞茶")
        self.assertEqual(snap["store_ocr_diag"]["31220"]["confidence"], 0.912)
        self.assertNotIn("MustDropFriend", json.dumps(snap))
        self.assertEqual(snap["gasha_blizzard_learned_diag"]["30309"]["base_cfg_id"], 30009)
        self.assertIn("ocr_diag", snap)
        for k in ("platform", "backend", "backend_failed", "language_unavailable", "persistent_worker_ready"):
            self.assertIn(k, snap["ocr_diag"])
        self.assertEqual(snap["crowd_dict_overlay"]["dict_version"], "2027.01.01")
        self.assertEqual(snap["crowd_dict_overlay"]["store_blizzard_count"], 19)

    def test_scan_and_pool_diagnostic_zero_privacy_leak_cross_year_and_corrupt_isolation(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            prof_dir = os.path.join(data_dir, "profiles")
            logs_dir = os.path.join(tmp, "Logs")
            os.makedirs(prof_dir, exist_ok=True)
            os.makedirs(logs_dir, exist_ok=True)

            with open(os.path.join(data_dir, "live_scan_hud_state.json"), "w", encoding="utf-8") as f:
                json.dump({"kind": "note", "active": True, "phase_state": "scanning", "total_cards": 18, "secret_note": "drop"}, f)

            with open(os.path.join(data_dir, "note_pool.json"), "w", encoding="utf-8") as f:
                json.dump({
                    "owned_actors": [1012, 1037],
                    "own_notes": {"n1": {"note_id": "n1"}, "n2": {"note_id": "n2"}},
                    "borrowed_notes": {
                        "b1": {"friend": "SecretGuildMate", "friend_eid": "eid_secret_1", "borrow_sources": ["guild"], "nickname_fingerprint": "v_nick_112233445566"},
                        "b2": {"friend": "SecretFriendTwo", "friend_eid": "eid_secret_2", "borrow_sources": ["friend"]},
                    },
                    "min_kept_rank": 6,
                    "archived_ids": [10],
                    "scanned_logs": {"Log_12_31_23_50_00.txt": {"mtime": 1767196200, "size": 100}},
                    "dirty_events": [{"event": "guild_switch", "label": "切换协会", "log": "/home/secretuser/Log.txt", "mtime": 1767200000}],
                    "bucket_sweeps": {"guild": {"date": "2026-12-31", "mtime": 1767196200, "count": 12}},
                    "nickname_bindings": {"v_nick_112233445566": "SecretRealNick"},
                    "freshness": {"state": "stale", "dirty_count": 1, "dirty_reasons": ["切换协会"], "buckets": {"guild": {"state": "stale", "last_sweep_date": "2026-12-31", "last_sweep_mtime": 1767196200}}},
                }, f)

            with open(os.path.join(data_dir, "equip_pool.json"), "w", encoding="utf-8") as f:
                json.dump({
                    "schema_version": 2,
                    "owned_cards": {"16002": 5},
                    "borrowed_cards": {"34003": 5},
                    "borrow_lenders": {"34003": ["SecretLenderName"]},
                    "unknown_cfg_ids": [99901],
                    "scanned_logs": {"Log_01_01_00_10_00.txt": {"mtime": 1767226200}},
                    "freshness": {"state": "fresh", "dirty_count": 0, "dirty_reasons": []},
                }, f)

            with open(os.path.join(data_dir, "roster_pool.json"), "w", encoding="utf-8") as f:
                json.dump({"schema_version": 1, "active_roster": [{"id": 1}], "archived_roster": [], "dirty": True, "dirty_reasons": [{"reason": "new_run", "ts": 100}]}, f)

            with open(os.path.join(prof_dir, "profiles.json"), "w", encoding="utf-8") as f:
                json.dump({
                    "schema_version": 1,
                    "primary_role_id": "ROLE_SECRET_001",
                    "active_profile_id": "ROLE_SECRET_002",
                    "auto_switch_on_login": True,
                    "profiles": {
                        "ROLE_SECRET_001": {"role_id": "ROLE_SECRET_001", "role_name": "MainSecretNick"},
                        "ROLE_SECRET_002": {"role_id": "ROLE_SECRET_002", "role_name": "AltSecretNick"},
                    },
                }, f)

            # 跨年日志：文件名 12_31 字典序 > 01_01，但 01_01 的 mtime_ns 更新
            old_log = os.path.join(logs_dir, "Log_12_31_23_50_00.txt")
            new_log = os.path.join(logs_dir, "Log_01_01_00_10_00.txt")
            with open(old_log, "w", encoding="utf-8") as f:
                f.write("old")
            with open(new_log, "w", encoding="utf-8") as f:
                f.write("new")
            os.utime(old_log, ns=(1767196200_000_000_000, 1767196200_000_000_000))
            os.utime(new_log, ns=(1767226200_000_000_000, 1767226200_000_000_000))

            diag = ir.build_scan_and_pool_diagnostic(
                base_dir=tmp,
                log_dir=logs_dir,
                hud_config={"strategy_name": "gasha_flow", "crowd_dict_install_salt": "SALT_LEAK_XYZ"},
            )
            dumped = json.dumps(diag, ensure_ascii=False)
            for forbidden in (
                "SecretGuildMate",
                "SecretFriendTwo",
                "eid_secret_1",
                "SecretRealNick",
                "SecretLenderName",
                "ROLE_SECRET_001",
                "ROLE_SECRET_002",
                "MainSecretNick",
                "AltSecretNick",
                "SALT_LEAK_XYZ",
                "secretuser",
                "secret_note",
            ):
                self.assertNotIn(forbidden, dumped, f"scan_diag 意外泄露隐私字段: {forbidden}")

            self.assertEqual(diag["note_pool"]["own_count"], 2)
            self.assertEqual(diag["note_pool"]["borrowed_by_channel"]["guild"], 1)
            self.assertEqual(diag["note_pool"]["borrowed_by_channel"]["friend"], 1)
            self.assertEqual(diag["equip_pool"]["unknown_cfg_ids"], [99901])
            self.assertEqual(diag["profiles"]["profile_count"], 2)
            self.assertFalse(diag["profiles"]["is_active_primary"])
            self.assertTrue(diag["log_files_meta"]["lex_vs_mtime_mismatch"])
            self.assertEqual(diag["log_files_meta"]["recent_logs"][0]["name"], "Log_01_01_00_10_00.txt")
            self.assertFalse(diag["log_files_meta"]["recent_logs"][0]["in_note_scanned"])
            self.assertTrue(diag["log_files_meta"]["recent_logs"][0]["in_equip_scanned"])

            # 单文件损坏隔离：损坏 note_pool.json 不应影响其他子块
            with open(os.path.join(data_dir, "note_pool.json"), "w", encoding="utf-8") as f:
                f.write("{broken json")
            diag_broken = ir.build_scan_and_pool_diagnostic(base_dir=tmp, log_dir=logs_dir)
            self.assertIn("_err", diag_broken["note_pool"])
            self.assertEqual(diag_broken["equip_pool"]["unknown_cfg_ids"], [99901])

    def test_extract_compact_run_log_recognition_and_budget_json_and_turn_debug_diag(self):
        import tempfile
        import zipfile

        with tempfile.TemporaryDirectory() as tmp:
            log_fp = os.path.join(tmp, "Log_01_01_01_00_00.txt")
            with open(log_fp, "w", encoding="utf-8") as f:
                f.write(
                    "UnityEngine.Debug:Log()\n"
                    "[UIManager]OpenUIView formation_train_note_select_view\n"
                    'request_call:    note.cs_compound_note    {note_id = 123, friend_name = "LeakFriend"}\n'
                    'borrow_note_info = { role_name = "LeakGuildLeader", is_friend = false }\n'
                    "dispatch:    card.cs_supactor_upgrade    {cfg_id = 16002}\n"
                    "request_call:    guild_war.cs_guild_war_get_info    {}\n"
                )
            compact_rec = ir.extract_compact_run_log(log_fp, max_chars=8000, category_key="recognition")
            self.assertIn("formation_train_note_select_view", compact_rec)
            self.assertIn("note.cs_compound_note", compact_rec)
            self.assertIn("borrow_note_info", compact_rec)
            self.assertIn("card.cs_supactor_upgrade", compact_rec)
            self.assertIn("guild_war.cs_guild_war_get_info", compact_rec)
            self.assertNotIn("LeakFriend", compact_rec)
            self.assertNotIn("LeakGuildLeader", compact_rec)

            # 预算序列化绝不产生非法 JSON
            huge_snap = {
                "round": 20,
                "active_ui_views": [f"ui.view.panel_{i}" for i in range(400)],
                "store_ocr_diag": {str(i): {"name": "N" * 40, "reason": "R" * 40} for i in range(50)},
            }
            budgeted = ir._compact_json_for_budget(huge_snap, 1800)
            self.assertLessEqual(len(budgeted), 1800)
            parsed = json.loads(budgeted)
            self.assertTrue(parsed.get("_budget_trimmed"))

            # 识别类空育成态自动瘦身，保留 dashboard_context 与 ocr_diag
            idle_snap = ir.build_state_snapshot({"round": 1, "props": {101: 200}}, extra={"dashboard_context": {"dashboard_view": "compat"}})
            trimmed_idle = ir._trim_state_snapshot_for_category(idle_snap, "recognition")
            self.assertNotIn("props", trimmed_idle)
            self.assertTrue(trimmed_idle.get("_idle_edu_fields_omitted"))
            self.assertEqual(trimmed_idle["dashboard_context"]["dashboard_view"], "compat")
            self.assertIn("ocr_diag", trimmed_idle)

            # 导出带主动截图与 scan_diag 的 zip，并验证 turn_debug --diag 消费新体检段
            zpath = ir.export_diagnostic_zip(
                {"version": "v0.35.1", "strategy": "training_flow", "active_view_mode": "dashboard:compat"},
                log_path=log_fp,
                out_dir=tmp,
                hud_config={"strategy_name": "training_flow", "skill_mode": "manual", "note_scan_min_rank": 6, "crowd_dict_install_salt": "NEVER_EXPORT"},
                state_snapshot=ir.build_state_snapshot({"round": 1, "_formation_main_char_ocr_diag": {"ok": True, "char_id": 1046, "char_name": "夜上", "match_method": "exact"}}),
                scan_diag={
                    "note_pool": {"own_count": 5, "borrowed_count": 10, "borrowed_by_channel": {"guild": 4, "friend": 6}, "freshness": {"state": "stale"}},
                    "equip_pool": {"owned_count": 12, "borrowed_count": 3, "unknown_cfg_ids": [99901]},
                    "crowd_dict": {"dict_version": "2027.01.01", "source": "cache", "store_blizzard_count": 19, "gasha_count": 8, "ingest_paused": False, "last_refresh_result": "ok"},
                    "log_files_meta": {"total_txt_count": 3, "lex_vs_mtime_mismatch": True, "recent_logs": [{"name": "Log_01_01.txt", "in_note_scanned": False, "in_equip_scanned": True}]},
                },
                category_key="recognition",
                screenshot_bytes=b"\xff\xd8\xff\xe0MOCKJPEG",
                screenshot_mime="image/jpeg",
            )
            with zipfile.ZipFile(zpath, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("scan_and_pool_diag.json", names)
                self.assertIn("hud_config_sanitized.json", names)
                self.assertIn("screenshot.jpg", names)
                self.assertNotIn("NEVER_EXPORT", zf.read("hud_config_sanitized.json").decode("utf-8"))

            # turn_debug.py 仅存于主仓 scripts/，公开仓导出不含该调试脚本时跳过终端摘要断言
            turn_debug_py = os.path.join(ROOT_DIR, "scripts", "turn_debug.py")
            if os.path.isfile(turn_debug_py):
                scripts_dir = os.path.join(ROOT_DIR, "scripts")
                if scripts_dir not in sys.path:
                    sys.path.insert(0, scripts_dir)
                import turn_debug

                report, _, _ = turn_debug.debug_diag_zip(zpath)
                self.assertIn("配置摘要", report)
                self.assertIn("子模块OCR", report)
                self.assertIn("众包词典", report)
                self.assertIn("扫描/池子", report)
                self.assertIn("跨年/mtime与字典序不一致", report)

    def test_scan_diag_default_profile_is_active_primary(self):
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            pf_dir = os.path.join(tmp, "data", "profiles")
            os.makedirs(pf_dir, exist_ok=True)
            with open(os.path.join(pf_dir, "profiles.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": 1,
                        "primary_role_id": "10086",
                        "active_profile_id": "default",
                        "auto_switch_on_login": True,
                        "profiles": {"10086": {"role_id": "10086", "name": "秘密昵称"}},
                    },
                    f,
                    ensure_ascii=False,
                )
            diag = ir.build_scan_and_pool_diagnostic(base_dir=tmp)
            self.assertIn("profiles", diag)
            self.assertTrue(diag["profiles"]["has_primary"])
            self.assertTrue(diag["profiles"]["is_active_primary"])
            self.assertEqual(diag["profiles"]["profile_count"], 1)

    def test_state_snapshot_exports_enhance_gold_task_and_recent_train_history(self):
        st = {
            "chapter_cfg_id": 6,
            "round": 12,
            "exp_round": 14,
            "ps": 82,
            "gold": 210,
            "season_enhance_total_lv": 210,
            "season_enhance_total_lv_inferred": 200,
            "active_gold_task": {
                "id": 116,
                "target": 650,
                "progress": 210,
                "left_round": 17,
                "deadline_round": 31,
                "status": 1,
            },
            "recent_train_history": [
                {
                    "exp_round": 12,
                    "round": 10,
                    "ps": 90,
                    "gold": 180,
                    "chosen_idx": 3,
                    "cmds": [
                        {"idx": i, "stat_gain": 20 + i * 5, "ps": -20, "fail_rate": 0, "sup_cnt": 1 if i == 3 else 0, "crit_cnt": 1 if i == 3 else 0, "is_mgr": False, "currency_tbl": {21: 18} if i == 3 else {}}
                        for i in range(1, 7)
                    ],
                }
            ],
        }
        snap = ir.build_state_snapshot(st)
        self.assertEqual(snap.get("season_enhance_total_lv"), 210)
        self.assertEqual(snap.get("season_enhance_total_lv_inferred"), 200)
        self.assertEqual(snap.get("active_gold_task", {}).get("target"), 650)
        hist = snap.get("recent_train_history")
        self.assertIsInstance(hist, list)
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["chosen_idx"], 3)
        self.assertEqual(len(hist[0]["cmds"]), 6)
        self.assertEqual(hist[0]["cmds"][2]["mat"], {"21": 18})

    def test_extract_recent_train_history_falls_back_to_prev_log_and_backfills_zip(self):
        import tempfile
        import zipfile

        sample_train_log = """[01-02 08:10:00]:[INFO][EDU_MODEL] 更新育成数据    {
  experience_round = 4,
  round_type = 1,
  ps = 88,
  currency_list = { {key = 1,value = 160} },
  train_data = {
    train_cmds = {
      [1] = {idx = 1,train_type = 1,fail_rate = 0,is_edu_manager = false,ps = -22,before_bonus_property_tbl = { {key = 101,value = 24} },company_supactor_tbl = {},currency_tbl = { {key = 21,value = 17} }},
      [2] = {idx = 2,train_type = 2,fail_rate = 0,is_edu_manager = false,ps = -20,before_bonus_property_tbl = { {key = 102,value = 20} },company_supactor_tbl = {}},
      [3] = {idx = 3,train_type = 3,fail_rate = 0,is_edu_manager = false,ps = -18,before_bonus_property_tbl = { {key = 103,value = 26} },company_supactor_tbl = {}},
      [4] = {idx = 4,train_type = 4,fail_rate = 0,is_edu_manager = false,ps = -20,before_bonus_property_tbl = { {key = 104,value = 22} },company_supactor_tbl = {}},
      [5] = {idx = 5,train_type = 5,fail_rate = 0,is_edu_manager = false,ps = -18,before_bonus_property_tbl = { {key = 105,value = 28} },company_supactor_tbl = {}},
      [6] = {idx = 6,train_type = 6,fail_rate = 0,is_edu_manager = false,ps = 8,before_bonus_property_tbl = { {key = 106,value = 16} },company_supactor_tbl = {}}
    }
  }
}
[01-02 08:10:05]:[INFO][t=1000ms][f=10]    [NETWORK]    request_call:    education.cs_train    {cmd_idx = 5}
"""
        with tempfile.TemporaryDirectory() as tmp:
            log_dir = os.path.join(tmp, "Logs")
            os.makedirs(log_dir, exist_ok=True)
            prev_log = os.path.join(log_dir, "01_01___22_00_00___log.txt")
            latest_log = os.path.join(log_dir, "01_02___09_00_00___log.txt")
            with open(prev_log, "w", encoding="utf-8") as f:
                f.write(sample_train_log)
            with open(latest_log, "w", encoding="utf-8") as f:
                f.write("[01-02 09:00:01]:[INFO][UIManager]OpenUIView ui.view.lobby.lobby_main_view\n")
            os.utime(prev_log, (1798800000, 1798800000))
            os.utime(latest_log, (1798850000, 1798850000))

            hist = ir.extract_recent_train_history_from_log(latest_log, log_dir=log_dir, max_rounds=5)
            self.assertEqual(len(hist), 1)
            self.assertEqual(hist[0]["exp_round"], 4)
            self.assertEqual(hist[0]["ps"], 88)
            self.assertEqual(hist[0]["gold"], 160)
            self.assertEqual(hist[0]["chosen_idx"], 5)
            self.assertEqual(len(hist[0]["cmds"]), 6)

            zpath = ir.export_diagnostic_zip(
                {"version": "v0.36.0"},
                log_path=latest_log,
                log_dir=log_dir,
                out_dir=tmp,
                state_snapshot={"chapter_cfg_id": 6, "round": 1, "last_train_cmds": []},
                category_key="strategy",
                include_scan_diag=False,
            )
            with zipfile.ZipFile(zpath, "r") as zf:
                snap_in_zip = json.loads(zf.read("state_snapshot.json").decode("utf-8"))
                self.assertEqual(len(snap_in_zip.get("recent_train_history") or []), 1)
                self.assertEqual(snap_in_zip["recent_train_history"][0]["chosen_idx"], 5)


if __name__ == "__main__":
    unittest.main()
