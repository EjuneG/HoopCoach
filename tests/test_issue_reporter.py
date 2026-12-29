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


if __name__ == "__main__":
    unittest.main()
