#!/usr/bin/env python3
"""
tests/test_profile_identity_and_archives.py — Slice B 权威身份识别与战绩分桶归档测试

覆盖：
  1. RoleIdentityTracker 流式与批处理：
     - cs_choose_role (uid 锚点) + sc_enter_game (eid 权威锚点，支持单/多行与字段乱序)
     - 同 eid 的 [SDK_JF] CommitEvent 补全 roleName（JSON / Lua / 无括号 kv / 多行）
     - 切号时重置 roleName（避免旧账号昵称串到新账号）
     - 重复同 uid 的 cs_choose_role 不得把已确认的 eid 降级覆盖
  2. 严格防污染：
     - friend.cs_batch_get_role_info 包中的 roleId / roleName 严禁污染 role_id 或 role_name
     - 非本账号 roleId 的 [SDK_JF] CommitEvent 严禁修改 role_name
     - 其他普通日志行含 roleName / role_name / roleId 严禁污染
     - extract_role_identity_from_log_file 严守 max_lines 流式读取上限
  3. analyzer.py：
     - 持久化 my_eid（与非空 role_name）至 detailed_runs.json 与 archive/<run_id>.json
     - 主账号与无 eid 历史日志归入 data/runs/，副账号分桶至 data/profiles/<eid>/runs/
     - 批处理分析严格 auto_switch=False（绝不抢切当前激活账号）
     - 切号后 extract_all_runs / load_archived_run / load_detailed_runs 读取各自独立分桶
     - 保持 monkeypatch RUNS_DIR/ARCHIVE_DIR/MANIFEST_PATH/OUT_PATH 兼容
  4. battle_analyzer.py：
     - PVP 回放与圣山日志均持久化 my_eid 至 battles/index.json 与 detail/<id>.json
     - ob_<primary> 与无 eid 历史条目归入 data/battles/，ob_<secondary> 严格隔离至 data/profiles/<eid>/battles/
     - load_battles_overview(auto_sync=True) 触发按账号分桶同步且不串表
     - 显式 data_dir 参数保持单目录兼容且不写注册表
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(REPO_ROOT, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import analyzer as az  # noqa: E402
import battle_analyzer as ba  # noqa: E402
import edu_log_parser as elp  # noqa: E402
from log_mirror import LiveLogMirror  # noqa: E402
import profile_store as ps  # noqa: E402

from tests.test_analyzer_regression import _make_synthetic_run_text  # noqa: E402
from tests.test_battle_analyzer import _make_sample_replay  # noqa: E402


def _make_holy_mountain_log(prefix_lines: str = "", chapter_id: int = 1003, total_point: int = 88000) -> str:
    return (
        prefix_lines
        + "[2026-12-28 21:00:00] dispatch: fight.sc_point_challenge_match_result {\n"
        f"  chapter_id = {chapter_id},\n"
        "  level = 3,\n"
        f"  total_point = {total_point},\n"
        "  new_rank = 12,\n"
        "  new_mark = true,\n"
        "}\n"
        "[2026-12-28 21:00:01] InitBossBuffFx: 1003 15 6\n"
        "[2026-12-28 21:00:05] OpenUIView match_main_view\n"
        "[2026-12-28 21:00:25] fileName = performance/skill_1030001\n"
        "[2026-12-28 21:00:40] match_game_play_win_pop_view\n"
    )


class TestRoleIdentityTracker(unittest.TestCase):
    def test_choose_role_enter_game_and_commit_event_single_line(self) -> None:
        tr = elp.RoleIdentityTracker()
        ev1 = tr.feed_line("request_call:    client.cs_choose_role    { uid = 90001, server_id = 1 }\n")
        self.assertEqual(ev1, {"role_id": "90001", "role_name": "", "source": "cs_choose_role"})
        self.assertEqual(tr.uid, "90001")
        self.assertEqual(tr.role_id, "90001")

        # sc_enter_game 字段乱序，权威 eid 覆盖 uid 初始锚点
        ev2 = tr.feed_line("dispatch:    client.sc_enter_game    { uid = 90001, server = 1, eid = 10001 }\n")
        self.assertEqual(ev2, {"role_id": "10001", "role_name": "", "source": "sc_enter_game"})
        self.assertEqual(tr.role_id, "10001")
        self.assertEqual(tr.role_name, "")

        # 重复同 uid 的 cs_choose_role 不得把已确认 eid=10001 降级回 90001
        self.assertIsNone(tr.feed_line("request_call: client.cs_choose_role { uid = 90001 }\n"))
        self.assertEqual(tr.role_id, "10001")

        # 相同 roleId 的 CommitEvent 补全昵称
        ev3 = tr.feed_line('[2026-12-28 20:00:01] [SDK_JF] CommitEvent {"roleId":"10001","roleName":"星奈"}\n')
        self.assertEqual(ev3, {"role_id": "10001", "role_name": "星奈", "source": "commit_event"})
        self.assertEqual(tr.role_name, "星奈")

        # 相同昵称重复上报不产生冗余事件
        self.assertIsNone(tr.feed_line('[SDK_JF] CommitEvent {"roleId":"10001","roleName":"星奈"}\n'))

    def test_multiline_lua_and_commit_event_and_nested_table_safety(self) -> None:
        text = (
            "[2026-12-28 19:00:00] dispatch: client.sc_enter_game\n"
            "{\n"
            "  extra = { eid = 99999, uid = 88888 },\n"
            "  uid = 70002,\n"
            "  eid = 20002,\n"
            "}\n"
            "[2026-12-28 19:00:02] [SDK_JF] CommitEvent\n"
            "{\n"
            '  "event": "enter_game",\n'
            '  "roleId": 20002,\n'
            '  "roleName": "小奈副号"\n'
            "}\n"
        )
        ident = elp.extract_role_identity_from_text(text)
        self.assertEqual(ident, {"role_id": "20002", "role_name": "小奈副号"})

    def test_multiline_kv_commit_event_without_braces(self) -> None:
        text = (
            "dispatch: client.sc_enter_game { eid = 30003, uid = 70003 }\n"
            "[SDK_JF] CommitEvent type=login\n"
            "roleId = 30003\n"
            "roleName = 奈奈三号\n"
        )
        ident = elp.extract_role_identity_from_text(text)
        self.assertEqual(ident, {"role_id": "30003", "role_name": "奈奈三号"})

    def test_friend_packet_and_mismatched_commit_event_never_pollute(self) -> None:
        tr = elp.RoleIdentityTracker()
        tr.feed_line("dispatch: client.sc_enter_game { eid = 10001, uid = 90001 }\n")
        tr.feed_line('[SDK_JF] CommitEvent {"roleId":"10001","roleName":"真号"}\n')

        # 好友查询包（含同/异 roleId 与 roleName）必须彻底忽略
        self.assertIsNone(
            tr.feed_line(
                'dispatch: friend.cs_batch_get_role_info { roleId = 10001, roleName = "假好友", eid = 88888 }\n'
            )
        )
        # 好友包打断未闭合 CommitEvent 也不得污染
        self.assertIsNone(tr.feed_line("[SDK_JF] CommitEvent {\n"))
        self.assertIsNone(tr.feed_line('request_call: friend.cs_batch_get_role_info { roleId = 10001, roleName = "污染" }\n'))
        self.assertIsNone(tr.feed_line('  "roleId": "10001", "roleName": "残块污染"\n'))
        self.assertIsNone(tr.feed_line("}\n"))

        # 其他玩家的 CommitEvent（roleId 不匹配）必须彻底忽略
        self.assertIsNone(tr.feed_line('[SDK_JF] CommitEvent {"roleId":"99999","roleName":"路人甲"}\n'))

        # 普通日志行含 roleName / roleId 也必须忽略
        self.assertIsNone(tr.feed_line('chat_msg: {"roleId":"10001","roleName":"聊天假名"}\n'))

        self.assertEqual(tr.role_id, "10001")
        self.assertEqual(tr.role_name, "真号")

        # 切到新账号时必须清空旧昵称，避免旧号名字串到新号
        ev_sw = tr.feed_line("dispatch: client.sc_enter_game { eid = 20002, uid = 90002 }\n")
        self.assertEqual(ev_sw, {"role_id": "20002", "role_name": "", "source": "sc_enter_game"})
        self.assertEqual(tr.role_name, "")

    def test_extract_role_identity_from_log_file_respects_max_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            lp = os.path.join(tmp, "login.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write("noise line\n" * 20)
                f.write("dispatch: client.sc_enter_game { eid = 55555, uid = 11111 }\n")
                f.write('[SDK_JF] CommitEvent {"roleId":"55555","roleName":"早行号"}\n')
                f.write("noise line\n" * 50)
                f.write("dispatch: client.sc_enter_game { eid = 66666, uid = 22222 }\n")
            self.assertEqual(
                elp.extract_role_identity_from_log_file(lp, max_lines=40),
                {"role_id": "55555", "role_name": "早行号"},
            )

    def test_reset_clears_identity_and_pending_state(self) -> None:
        tr = elp.RoleIdentityTracker()
        tr.feed_line("dispatch: client.sc_enter_game { eid = 10001, uid = 90001 }\n")
        tr.feed_line('[SDK_JF] CommitEvent {"roleId":"10001","roleName":"大号"}\n')
        # 启动一个未闭合块，验证 reset() 会连带清空解析中间态
        self.assertIsNone(tr.feed_line("[SDK_JF] CommitEvent {\n"))
        self.assertEqual(tr._pending_kind, "commit_event")

        tr.reset()
        self.assertEqual(tr.role_id, "")
        self.assertEqual(tr.role_name, "")
        self.assertEqual(tr.uid, "")
        self.assertEqual(tr._verified_names, {})
        self.assertEqual(tr._last_role_source, "")
        self.assertIsNone(tr._pending_kind)
        self.assertEqual(tr._pending_lines, [])
        self.assertEqual(tr._pending_depth, 0)
        self.assertIsNone(tr._pending_in_quote)
        self.assertFalse(tr._pending_saw_brace)


class TestLiveLogMirrorRoleDetection(unittest.TestCase):
    def test_fast_replay_header_scan_and_live_switch_notice(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = os.path.join(tmp, "Logs")
            os.makedirs(logs_dir)
            lp = os.path.join(logs_dir, "big_login.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write("dispatch: client.sc_enter_game { eid = 10001, uid = 90001 }\n")
                f.write('[SDK_JF] CommitEvent {"roleId":"10001","roleName":"主号星奈"}\n')
                # 填充超过 1.5MB 触发 _find_fast_replay_offset 跳过头部登录包
                f.write("noise filler line\n" * 95000)
                f.write("request_call:    education.cs_start_education { initactor_cfg_id = 1001 }\n")

            self.assertGreater(LiveLogMirror._find_fast_replay_offset(lp), 0)

            with LiveLogMirror(logs_dir, profile_base_dir=tmp) as mirror:
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(mirror.state["active_profile_info"]["role_id"], "10001")
                self.assertEqual(mirror.state["active_profile_info"]["display_name"], "主号星奈")
                self.assertEqual(ps.get_primary_role_id(base_dir=tmp), "10001")

                # 实时增量切换至副账号
                evs1 = mirror._feed_line("dispatch: client.sc_enter_game { eid = 20002, uid = 90002 }\n")
                self.assertTrue(any(e.get("kind") == "profile_switched" and e.get("profile_id") == "20002" for e in evs1))
                self.assertEqual(mirror.state["active_profile_info"]["profile_id"], "20002")
                notice = mirror.state["profile_notice"]
                self.assertEqual(notice["kind"], "notice")
                self.assertEqual(notice["profile_id"], "20002")
                self.assertIn("已自动切换账号：", notice["hud_text"])

                # 后续 CommitEvent 补全昵称（同账号不重复触发 switched，但刷新 active_profile_info）
                mirror._feed_line('[SDK_JF] CommitEvent {"roleId":"20002","roleName":"副号小奈"}\n')
                self.assertEqual(mirror.state["active_profile_info"]["display_name"], "副号小奈")
                self.assertEqual(ps.get_active_profile_id(base_dir=tmp), "20002")

    def test_offline_replay_defaults_to_no_profile_mutation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = os.path.join(tmp, "Downloads")
            os.makedirs(logs_dir)
            lp = os.path.join(logs_dir, "player_bug.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write("dispatch: client.sc_enter_game { eid = 771557, uid = 771557 }\n")
                f.write('[SDK_JF] CommitEvent {"roleId":"771557","roleName":"外服玩家"}\n')

            # 默认构造（不传 profile_base_dir 也不传 track_profiles=True）：严禁写入 profiles.json 或触发切号
            with patch.object(ps, "record_seen_profile") as mock_record:
                with LiveLogMirror(logs_dir) as mirror:
                    self.assertFalse(mirror._track_profiles)
                    self.assertTrue(mirror.attach_latest())
                    evs = mirror._feed_line("dispatch: client.sc_enter_game { eid = 856755, uid = 856755 }\n")
                    self.assertEqual(evs, [])
                    self.assertEqual(mirror._role_tracker.role_id, "856755")
                mock_record.assert_not_called()

            # 显式传入 track_profiles=False 时，即使带 profile_base_dir 也不落盘
            with LiveLogMirror(logs_dir, profile_base_dir=tmp, track_profiles=False) as mirror:
                self.assertFalse(mirror._track_profiles)
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(mirror._role_tracker.role_id, "771557")
                self.assertFalse(os.path.exists(ps.get_registry_path(tmp)))

            # 显式传入 track_profiles=True（正式运行态）时，正常建档与切换
            with LiveLogMirror(logs_dir, profile_base_dir=tmp, track_profiles=True) as mirror:
                self.assertTrue(mirror._track_profiles)
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(ps.get_primary_role_id(base_dir=tmp), "771557")
                self.assertEqual(mirror.state["active_profile_info"]["display_name"], "外服玩家")

    def test_fast_replay_picks_latest_mid_log_account_switch_before_offset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = os.path.join(tmp, "Logs")
            os.makedirs(logs_dir)
            lp = os.path.join(logs_dir, "01_02___15_20_09___log.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write("dispatch: client.sc_enter_game { eid = 10001, uid = 90001 }\n")
                f.write('[SDK_JF] CommitEvent {"roleId":"10001","roleName":"大号"}\n')
                f.write("noise filler line\n" * 60000)
                f.write("dispatch: client.sc_enter_game { eid = 20002, uid = 90002 }\n")
                f.write('[SDK_JF] CommitEvent {"roleId":"20002","roleName":"若雪飘零"}\n')
                f.write("noise filler line\n" * 40000)
                f.write("request_call:    education.cs_start_education { initactor_cfg_id = 1046 }\n")

            self.assertGreater(LiveLogMirror._find_fast_replay_offset(lp), 0)
            with LiveLogMirror(logs_dir, profile_base_dir=tmp) as mirror:
                self.assertTrue(mirror.attach_latest())
                self.assertEqual(mirror.state["active_profile_info"]["role_id"], "20002")
                self.assertEqual(mirror.state["active_profile_info"]["display_name"], "若雪飘零")


class TestAnalyzerPerProfileArchiving(unittest.TestCase):
    def test_routes_primary_legacy_and_secondary_runs_without_auto_switch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = os.path.join(tmp, "Logs")
            os.makedirs(logs_dir)

            # 1) 历史无 eid 日志 -> 主账号 data/runs/
            legacy_log = os.path.join(logs_dir, "01_01___10_00_00___legacy.txt")
            with open(legacy_log, "w", encoding="utf-8") as f:
                f.write(_make_synthetic_run_text())

            # 2) 主账号 10001 日志 -> 主账号 data/runs/
            prim_log = os.path.join(logs_dir, "01_02___10_00_00___prim.txt")
            with open(prim_log, "w", encoding="utf-8") as f:
                f.write(
                    "dispatch: client.sc_enter_game { eid = 10001, uid = 90001 }\n"
                    '[SDK_JF] CommitEvent {"roleId":"10001","roleName":"大号"}\n'
                    'dispatch: friend.cs_batch_get_role_info { roleId = 10001, roleName = "好友假名" }\n'
                    + _make_synthetic_run_text()
                )

            # 3) 副账号 20002 日志 -> data/profiles/20002/runs/
            sec_log = os.path.join(logs_dir, "01_03___10_00_00___sec.txt")
            with open(sec_log, "w", encoding="utf-8") as f:
                f.write(
                    "dispatch: client.sc_enter_game { eid = 20002, uid = 90002 }\n"
                    '[SDK_JF] CommitEvent {"roleId":"20002","roleName":"小号"}\n'
                    + _make_synthetic_run_text()
                )

            os.utime(legacy_log, (1700000100, 1700000100))
            os.utime(prim_log, (1700000200, 1700000200))
            os.utime(sec_log, (1700000300, 1700000300))

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LQSN_PROFILE", None)
                prim_runs = az.extract_all_runs(log_dir=logs_dir, base_dir=tmp)

            # 批处理严禁强切当前激活账号
            self.assertEqual(ps.get_active_profile_id(base_dir=tmp), "default")
            self.assertEqual(ps.get_primary_role_id(base_dir=tmp), "10001")

            # 主账号目录包含 legacy + 10001 共 2 局，不含 20002
            self.assertEqual(len(prim_runs), 2)
            prim_eids = sorted(r.get("my_eid", "") for r in prim_runs)
            self.assertEqual(prim_eids, ["", "10001"])
            prim_named = [r for r in prim_runs if r["my_eid"] == "10001"][0]
            self.assertEqual(prim_named.get("role_name"), "大号")

            prim_out = os.path.join(tmp, "data", "runs", "detailed_runs.json")
            with open(prim_out, "r", encoding="utf-8") as f:
                prim_disk = json.load(f)
            self.assertEqual(len(prim_disk), 2)
            self.assertNotIn("20002", {r.get("my_eid") for r in prim_disk})

            # 副账号目录只含 20002 共 1 局
            sec_out = os.path.join(tmp, "data", "profiles", "20002", "runs", "detailed_runs.json")
            self.assertTrue(os.path.isfile(sec_out))
            with open(sec_out, "r", encoding="utf-8") as f:
                sec_disk = json.load(f)
            self.assertEqual(len(sec_disk), 1)
            self.assertEqual(sec_disk[0]["my_eid"], "20002")
            self.assertEqual(sec_disk[0]["role_name"], "小号")

            # 单局归档 JSON 也持久化 my_eid / role_name
            sec_arch = os.path.join(tmp, "data", "profiles", "20002", "runs", "archive", f"{sec_disk[0]['run_id']}.json")
            with open(sec_arch, "r", encoding="utf-8") as f:
                sec_detail = json.load(f)
            self.assertEqual(sec_detail["my_eid"], "20002")
            self.assertEqual(sec_detail["role_name"], "小号")

            # 切换到副账号后查询返回副账号分桶数据（不混主账号）
            ps.set_active_profile("20002", base_dir=tmp)
            sec_loaded = az.load_detailed_runs(base_dir=tmp)
            self.assertEqual(len(sec_loaded), 1)
            self.assertEqual(sec_loaded[0]["my_eid"], "20002")

            with patch.object(az, "LOG_DIR", logs_dir):
                sec_latest = az.load_archived_run(1, base_dir=tmp)
            self.assertIsNotNone(sec_latest)
            self.assertEqual(sec_latest["my_eid"], "20002")

            # 再次触发无变动快速通道，主/副各自独立命中
            self.assertEqual(len(az.extract_all_runs(log_dir=logs_dir, base_dir=tmp)), 1)
            self.assertEqual(len(az.extract_all_runs(log_dir=logs_dir, profile_id="default", base_dir=tmp)), 2)

    def test_monkeypatched_runs_dir_backward_compat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = os.path.join(tmp, "Logs")
            runs_dir = os.path.join(tmp, "custom_runs")
            arch_dir = os.path.join(runs_dir, "archive")
            os.makedirs(logs_dir)
            lp = os.path.join(logs_dir, "01_04___10_00_00___p.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write(
                    "dispatch: client.sc_enter_game { eid = 77777, uid = 11111 }\n"
                    + _make_synthetic_run_text()
                )
            with (
                patch.object(az, "RUNS_DIR", runs_dir),
                patch.object(az, "ARCHIVE_DIR", arch_dir),
                patch.object(az, "MANIFEST_PATH", os.path.join(runs_dir, "archive_manifest.json")),
                patch.object(az, "OUT_PATH", os.path.join(runs_dir, "detailed_runs.json")),
            ):
                runs = az.extract_all_runs(log_dir=logs_dir)
            self.assertEqual(len(runs), 1)
            self.assertEqual(runs[0]["my_eid"], "77777")
            self.assertTrue(os.path.isfile(os.path.join(runs_dir, "detailed_runs.json")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "data", "profiles")))

    def test_same_log_mid_session_account_switch_routes_per_run_and_cleans_stale_bucket(self) -> None:
        """Issue #80 回归：同客户端进程连续多小时日志中途切号，每局严格归入开局账号桶且清理旧错桶残档。"""
        with tempfile.TemporaryDirectory() as tmp:
            logs_dir = os.path.join(tmp, "Logs")
            os.makedirs(logs_dir)
            shared_log = os.path.join(logs_dir, "01_02___15_20_09___log.txt")
            with open(shared_log, "w", encoding="utf-8") as f:
                # 15:20 登录大号 10001 打第 1 局
                f.write("dispatch: client.sc_enter_game { eid = 10001, uid = 90001 }\n")
                f.write('[SDK_JF] CommitEvent {"roleId":"10001","roleName":"大号"}\n')
                f.write(_make_synthetic_run_text())
                # 填充超过旧版 max_lines=12000 的长日志噪声
                f.write("idle noise line\n" * 13000)
                # 晚间同进程切号到副号 20002（若雪飘零）打第 2 局
                f.write("dispatch: client.sc_enter_game { eid = 20002, uid = 90002 }\n")
                f.write('[SDK_JF] CommitEvent {"roleId":"20002","roleName":"若雪飘零"}\n')
                f.write(_make_synthetic_run_text())
                # 第 2 局完赛后在大厅又切号到 30003（未新开局），绝不得覆盖第 2 局归属
                f.write("dispatch: client.sc_enter_game { eid = 30003, uid = 90003 }\n")
                f.write('[SDK_JF] CommitEvent {"roleId":"30003","roleName":"三号"}\n')

            # 模拟旧版 Bug 遗留在主账号 archive/ 下的第 2 局错桶残档
            stale_run_id = az.sanitize_run_id("01_02___15_20_09___log.txt#2")
            prim_arch_dir = os.path.join(tmp, "data", "runs", "archive")
            os.makedirs(prim_arch_dir, exist_ok=True)
            stale_arch_fp = os.path.join(prim_arch_dir, f"{stale_run_id}.json")
            with open(stale_arch_fp, "w", encoding="utf-8") as f:
                json.dump({"run_id": stale_run_id, "my_eid": "10001", "final_rank": 9200}, f)

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LQSN_PROFILE", None)
                prim_runs = az.extract_all_runs(log_dir=logs_dir, base_dir=tmp)

            # 主账号只应有第 1 局（#1），且错桶残档（#2）已被清理
            self.assertEqual(len(prim_runs), 1)
            self.assertEqual(prim_runs[0]["my_eid"], "10001")
            self.assertEqual(prim_runs[0]["role_name"], "大号")
            self.assertEqual(prim_runs[0]["run_id"], az.sanitize_run_id("01_02___15_20_09___log.txt#1"))
            self.assertFalse(os.path.exists(stale_arch_fp))

            # 副账号 20002（若雪飘零）精准收到第 2 局（#2），未被大厅切去的 30003 覆盖
            sec_out = os.path.join(tmp, "data", "profiles", "20002", "runs", "detailed_runs.json")
            self.assertTrue(os.path.isfile(sec_out))
            with open(sec_out, "r", encoding="utf-8") as f:
                sec_runs = json.load(f)
            self.assertEqual(len(sec_runs), 1)
            self.assertEqual(sec_runs[0]["my_eid"], "20002")
            self.assertEqual(sec_runs[0]["role_name"], "若雪飘零")
            self.assertEqual(sec_runs[0]["run_id"], stale_run_id)

            # 三号已注册但未误拿第 2 局
            third_out = os.path.join(tmp, "data", "profiles", "30003", "runs", "detailed_runs.json")
            self.assertFalse(os.path.exists(third_out))
            reg = ps.load_profiles_state(base_dir=tmp)
            self.assertEqual(reg["profiles"]["20002"]["role_name"], "若雪飘零")
            self.assertEqual(reg["profiles"]["30003"]["role_name"], "三号")


class TestBattleAnalyzerPerProfileArchiving(unittest.TestCase):
    def test_routes_ob_replays_and_logs_per_profile_with_my_eid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            logs_dir = os.path.join(tmp, "Logs")
            ob1_dir = os.path.join(docs_dir, "ob_10001", "c5cc_10001")
            ob2_dir = os.path.join(docs_dir, "ob_20002", "c5cc_20002")
            os.makedirs(ob1_dir)
            os.makedirs(ob2_dir)
            os.makedirs(logs_dir)

            # 预置一条无 my_eid 的历史战报在主账号 data/battles/index.json
            prim_bdir = os.path.join(tmp, "data", "battles")
            os.makedirs(os.path.join(prim_bdir, "detail"))
            with open(os.path.join(prim_bdir, "index.json"), "w", encoding="utf-8") as f:
                json.dump(
                    {
                        "schema_version": ba.SCHEMA_VERSION,
                        "updated_at": 1.0,
                        "docs_detected": True,
                        "logs_detected": False,
                        "source_watermarks": {},
                        "battles": [
                            {
                                "battle_id": "legacy_ar_0",
                                "mode": "arena",
                                "timestamp": 100.0,
                                "win": True,
                                "my_score": 50,
                                "opp_score": 40,
                                "score_diff": 10,
                                "reb_diff": 2,
                                "my_chars": [],
                            }
                        ],
                    },
                    f,
                )

            r1 = _make_sample_replay("m_prim_1", 10001, 88888, 60, 50, match_reason=2)
            r2 = _make_sample_replay("m_sec_1", 20002, 77777, 55, 58, match_reason=2)
            with open(os.path.join(ob1_dir, "10001-88888_1.json"), "w", encoding="utf-8") as f:
                json.dump(r1, f)
            with open(os.path.join(ob2_dir, "20002-77777_1.json"), "w", encoding="utf-8") as f:
                json.dump(r2, f)

            # 副账号圣山日志
            sec_log = os.path.join(logs_dir, "hm_sec.txt")
            with open(sec_log, "w", encoding="utf-8") as f:
                f.write(
                    _make_holy_mountain_log(
                        prefix_lines="dispatch: client.sc_enter_game { eid = 20002, uid = 90002 }\n",
                        total_point=91000,
                    )
                )

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LQSN_PROFILE", None)
                ov_prim = ba.load_battles_overview(
                    repo_root=tmp,
                    auto_sync=True,
                    docs_root=docs_dir,
                    log_dir=logs_dir,
                )

            # auto_switch=False：当前激活账号仍为主账号
            self.assertEqual(ps.get_active_profile_id(base_dir=tmp), "default")
            self.assertEqual(ps.get_primary_role_id(base_dir=tmp), "10001")

            # 主账号：包含 legacy_ar_0 (my_eid=="") + ar_m_prim_1 (my_eid=="10001")，不含 20002
            prim_map = {b["battle_id"]: b for b in ov_prim["battles"]}
            self.assertEqual(set(prim_map.keys()), {"legacy_ar_0", "ar_m_prim_1"})
            self.assertEqual(prim_map["legacy_ar_0"]["my_eid"], "")
            self.assertEqual(prim_map["ar_m_prim_1"]["my_eid"], "10001")

            prim_det = ba.load_battle_detail("ar_m_prim_1", repo_root=tmp)
            self.assertIsNotNone(prim_det)
            self.assertEqual(prim_det["my_eid"], "10001")

            # 副账号：包含 ar_m_sec_1 + 圣山局，均带 my_eid=="20002"，不含主账号或 legacy
            sec_idx_path = os.path.join(tmp, "data", "profiles", "20002", "battles", "index.json")
            self.assertTrue(os.path.isfile(sec_idx_path))
            with open(sec_idx_path, "r", encoding="utf-8") as f:
                sec_idx = json.load(f)
            sec_ids = {b["battle_id"] for b in sec_idx["battles"]}
            self.assertIn("ar_m_sec_1", sec_ids)
            self.assertNotIn("ar_m_prim_1", sec_ids)
            self.assertNotIn("legacy_ar_0", sec_ids)
            self.assertTrue(any(b.get("mode") == "holy_mountain" for b in sec_idx["battles"]))
            for b in sec_idx["battles"]:
                self.assertEqual(b["my_eid"], "20002")

            # 切换激活账号到 20002 后，默认读取接口只返回 20002 的战报
            ps.set_active_profile("20002", base_dir=tmp)
            ov_sec = ba.load_battles_overview(repo_root=tmp, auto_sync=False)
            self.assertEqual({b["battle_id"] for b in ov_sec["battles"]}, sec_ids)
            self.assertIsNone(ba.load_battle_detail("ar_m_prim_1", repo_root=tmp))
            sec_det = ba.load_battle_detail("ar_m_sec_1", repo_root=tmp)
            self.assertIsNotNone(sec_det)
            self.assertEqual(sec_det["my_eid"], "20002")

    def test_explicit_data_dir_compat_persists_my_eid_without_registry(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            ob_dir = os.path.join(docs_dir, "ob_42424", "c5cc_42424")
            out_dir = os.path.join(tmp, "explicit_battles")
            os.makedirs(ob_dir)
            r1 = _make_sample_replay("m_exp_1", 42424, 99999, 70, 60, match_reason=2)
            with open(os.path.join(ob_dir, "42424-99999_1.json"), "w", encoding="utf-8") as f:
                json.dump(r1, f)
            ba.sync_battles(docs_root=docs_dir, log_dir=None, data_dir=out_dir)
            ov = ba.load_battles_overview(data_dir=out_dir)
            self.assertEqual(len(ov["battles"]), 1)
            self.assertEqual(ov["battles"][0]["my_eid"], "42424")
            self.assertFalse(os.path.exists(os.path.join(tmp, "data", "profiles")))

    def test_same_log_mid_session_switch_routes_holy_mountain_per_match(self) -> None:
        """同份日志中途切号打圣山模拟战，逐场归入各自账号桶且不串表。"""
        with tempfile.TemporaryDirectory() as tmp:
            docs_dir = os.path.join(tmp, "Documents")
            logs_dir = os.path.join(tmp, "Logs")
            os.makedirs(docs_dir)
            os.makedirs(logs_dir)

            shared_hm = os.path.join(logs_dir, "01_02___15_20_09___hm.txt")
            with open(shared_hm, "w", encoding="utf-8") as f:
                f.write(
                    _make_holy_mountain_log(
                        prefix_lines=(
                            "dispatch: client.sc_enter_game { eid = 10001, uid = 90001 }\n"
                            '[SDK_JF] CommitEvent {"roleId":"10001","roleName":"大号"}\n'
                        ),
                        chapter_id=1001,
                        total_point=77000,
                    )
                )
                f.write("idle noise line\n" * 13000)
                f.write(
                    _make_holy_mountain_log(
                        prefix_lines=(
                            "dispatch: client.sc_enter_game { eid = 20002, uid = 90002 }\n"
                            '[SDK_JF] CommitEvent {"roleId":"20002","roleName":"若雪飘零"}\n'
                        ),
                        chapter_id=1003,
                        total_point=96000,
                    )
                )

            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("LQSN_PROFILE", None)
                ov_prim = ba.load_battles_overview(
                    repo_root=tmp,
                    auto_sync=True,
                    docs_root=docs_dir,
                    log_dir=logs_dir,
                )

            self.assertEqual(len(ov_prim["battles"]), 1)
            self.assertEqual(ov_prim["battles"][0]["my_eid"], "10001")
            self.assertEqual(ov_prim["battles"][0]["total_point"], 77000)

            ov_sec = ba.load_battles_overview(repo_root=tmp, auto_sync=False, profile_id="20002")
            self.assertEqual(len(ov_sec["battles"]), 1)
            self.assertEqual(ov_sec["battles"][0]["my_eid"], "20002")
            self.assertEqual(ov_sec["battles"][0]["total_point"], 96000)

    def test_extract_last_role_identity_ignores_login_ack_and_lua_stack_after_switch(self) -> None:
        """反向登录扫描严禁被 [INFO][LOGIN]cs_choose_role / dispatch cs_choose_role / Lua 栈回退顶回旧号。"""
        with tempfile.TemporaryDirectory() as tmp:
            lp = os.path.join(tmp, "01_02___19_08_24___log.txt")
            with open(lp, "w", encoding="utf-8") as f:
                f.write(
                    "request_call:    client.cs_choose_role    { uid = 111111 }\n"
                    "dispatch:    client.sc_enter_game    { eid = 111111, uid = 111111 }\n"
                    '[SDK_JF] CommitEvent {"roleId":"111111","roleName":"Rag7"}\n'
                )
                f.write("idle noise line for padding beyond 12000 lines\n" * 13000)
                f.write(
                    "request_call:    client.cs_choose_role    { uid = 222222 }\n"
                    "dispatch:    client.sc_enter_game    { eid = 222222, uid = 222222 }\n"
                    "[INFO][LOGIN]cs_choose_role:    true    0\n"
                    "dispatch:    client.cs_choose_role    { code = 0, ok = true }\n"
                    "stack traceback:\n"
                    "\t...LogicLua\\network\\client.lua:53: in function 'network.sc_proto_conf.client.sc_enter_game'\n"
                    '[SDK_JF] CommitEvent {"roleId":"222222","roleName":"Ragnv1n"}\n'
                )
                end_off = f.tell()
                f.write("request_call:    education.cs_start_education    { chapter_id = 6 }\n")

            ident = elp.extract_last_role_identity_before_offset(lp, end_off)
            self.assertEqual(ident["role_id"], "222222")
            self.assertEqual(ident["role_name"], "Ragnv1n")


if __name__ == "__main__":
    unittest.main()
