"""单元测试：每日进度纯只读追踪器（src/daily_tracker.py）与作战室 /api/daily 接口。"""

import datetime
import http.server
import json
import os
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
if SRC not in sys.path:
    sys.path.insert(0, SRC)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import daily_tracker  # noqa: E402
import dashboard_server  # noqa: E402


def _write_log(path: str, content: str, mtime_dt: datetime.datetime) -> None:
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    ts = mtime_dt.timestamp()
    os.utime(path, (ts, ts))


class TestDailyTracker(unittest.TestCase):
    def test_game_day_bounds_0500_reset(self) -> None:
        # 00:06 仍属前一日游戏日
        key, start, end = daily_tracker.get_game_day_bounds(
            datetime.datetime(2026, 12, 13, 0, 6, 49)
        )
        self.assertEqual(key, "2026-12-12")
        self.assertEqual(start, datetime.datetime(2026, 12, 12, 5, 0, 0))
        self.assertEqual(end, datetime.datetime(2026, 12, 13, 5, 0, 0))

        # 04:59:59 仍属前一日
        key2, _, _ = daily_tracker.get_game_day_bounds(
            datetime.datetime(2026, 12, 13, 4, 59, 59)
        )
        self.assertEqual(key2, "2026-12-12")

        # 05:00:00 切入新的一天
        key3, start3, end3 = daily_tracker.get_game_day_bounds(
            datetime.datetime(2026, 12, 13, 5, 0, 0)
        )
        self.assertEqual(key3, "2026-12-13")
        self.assertEqual(start3, datetime.datetime(2026, 12, 13, 5, 0, 0))
        self.assertEqual(end3, datetime.datetime(2026, 12, 14, 5, 0, 0))

        # 跨年凌晨 03:00 归 12-31
        key4, _, _ = daily_tracker.get_game_day_bounds(
            datetime.datetime(2027, 1, 1, 3, 0, 0)
        )
        self.assertEqual(key4, "2026-12-31")

    def test_full_day_parsing_holy_mountain_arena_and_borrows(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            os.makedirs(log_dir)
            cache_file = os.path.join(td, "daily_status.json")

            # 日志 1：含 04:30 昨天尾巴（不应计入） + 14:00 当天登录快照与手动开局（含一次失败）
            log1 = """\
[12-12 04:30:00]:[INFO]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  ok = true,
  total_point = 999999
}
[12-12 04:35:00]:[INFO]    [NETWORK]    dispatch:    pvp.sc_pvp_info    {
  challenge_count = 0
}
[12-12 14:00:00]:[INFO]    [NETWORK]    dispatch:    pvp.sc_pvp_info    {
  challenge_count = 5
}
[12-12 14:10:00]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {
  borrow_note_eid = 11477,
  borrow_supactor_eid = 1162902,
  note_source_type = 1,
  supactor_source_type = 2
}
[12-12 14:10:01]:[INFO]    [NETWORK]    dispatch:    education.cs_start_education    {
  code = 0,
  ok = true
}
[12-12 14:20:00]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {
  borrow_note_eid = 11478,
  borrow_supactor_eid = 1162903,
  note_source_type = 1,
  supactor_source_type = 1
}
[12-12 14:20:01]:[INFO]    [NETWORK]    dispatch:    education.cs_start_education    {
  code = 1001,
  ok = false
}
[12-12 14:30:00]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {
  chapter_cfg_id = 5,
  initactor_cfg_id = 1028
}
[12-12 14:30:01]:[INFO]    [NETWORK]    dispatch:    education.cs_start_education    {
  code = 0,
  ok = true
}
"""
            # 日志 2：自动育成预览+开局、仅预览未开局、圣山 2 场、竞技场更新剩 2 场
            log2 = """\
[12-12 16:45:00]:[INFO]    [NETWORK]    request_call:    education.cs_preview_auto_education    {
  borrow_note_eid = 742146,
  borrow_supactor_eid = 521244,
  note_source_type = 2,
  supactor_source_type = 1
}
[12-12 16:45:05]:[INFO]    [NETWORK]    dispatch:    education.cs_start_auto_education    {
  code = 0,
  ok = true
}
[12-12 16:46:00]:[INFO]    [NETWORK]    request_call:    education.cs_preview_auto_education    {
  borrow_note_eid = 742146,
  borrow_supactor_eid = 521244,
  note_source_type = 2,
  supactor_source_type = 1
}
[12-12 19:10:00]:[INFO]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  chapter_id = 1001,
  ok = true,
  total_point = 340890
}
[12-12 19:11:00]:[INFO]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  chapter_id = 1001,
  ok = true,
  total_point = 279639
}
[12-12 19:15:00]:[INFO]    [NETWORK]    dispatch:    pvp.sc_pvp_info    {
  challenge_count = 2
}
"""
            _write_log(
                os.path.join(log_dir, "12_12___13_55_00___log.txt"),
                log1,
                datetime.datetime(2026, 12, 12, 15, 0, 0),
            )
            _write_log(
                os.path.join(log_dir, "12_12___16_11_00___log.txt"),
                log2,
                datetime.datetime(2026, 12, 12, 20, 0, 0),
            )

            now = datetime.datetime(2026, 12, 12, 21, 0, 0)
            res = daily_tracker.get_daily_progress(logs_dir=log_dir, cache_file=cache_file, now_dt=now)

            self.assertEqual(res["day_key"], "2026-12-12")
            self.assertTrue(res["logs_found"])
            self.assertEqual(res["scanned_files"], 2)
            # 1 次手动借用成功 + 1 次自备开局 + 1 次自动育成成功 = 3 局（失败开局与仅预览不计）
            self.assertEqual(res["edu_runs_today"], 3)

            # 圣山：04:30 旧数据不计，当天 2 场，最高 340890
            self.assertEqual(res["holy_mountain"]["done"], 2)
            self.assertEqual(res["holy_mountain"]["remaining"], 1)
            self.assertEqual(res["holy_mountain"]["best_point"], 340890)
            self.assertFalse(res["holy_mountain"]["completed"])

            # 竞技场：服务器最新剩 2 场 → 已打 3/5
            self.assertEqual(res["arena"]["done"], 3)
            self.assertEqual(res["arena"]["remaining"], 2)
            self.assertTrue(res["arena"]["has_server_snapshot"])
            self.assertFalse(res["arena"]["completed"])
            self.assertFalse(res["core_all_done"])

            # 器材借用：手动 1 协会 + 自动 1 好友 = 2/6
            self.assertEqual(res["equip_borrow"]["friend"]["done"], 1)
            self.assertEqual(res["equip_borrow"]["guild"]["done"], 1)
            self.assertEqual(res["equip_borrow"]["done"], 2)
            self.assertEqual(res["equip_borrow"]["remaining"], 4)

            # 笔记借用：手动 1 好友 + 自动 1 协会 = 2/6
            self.assertEqual(res["note_borrow"]["friend"]["done"], 1)
            self.assertEqual(res["note_borrow"]["guild"]["done"], 1)
            self.assertEqual(res["note_borrow"]["done"], 2)

    def test_incremental_append_partial_block_and_truncate(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            os.makedirs(log_dir)
            cache_file = os.path.join(td, "daily_status.json")
            log_path = os.path.join(log_dir, "12_12___20_00_00___log.txt")
            now = datetime.datetime(2026, 12, 12, 22, 0, 0)

            # 第 1 次写入：含一个未闭合的半截多行块
            part1 = """\
[12-12 20:01:00]:[INFO]    [NETWORK]    dispatch:    pvp.sc_pvp_info    {
  challenge_count = 3
}
[12-12 20:05:00]:[INFO]    [NETWORK]    dispatch:    match_mirror.sc_point_challenge_match_result    {
  ok = true,
"""
            _write_log(log_path, part1, datetime.datetime(2026, 12, 12, 20, 5, 0))
            r1 = daily_tracker.get_daily_progress(logs_dir=log_dir, cache_file=cache_file, now_dt=now)
            self.assertEqual(r1["arena"]["done"], 2)
            self.assertEqual(r1["holy_mountain"]["done"], 0)

            # 第 2 次追加补全未闭合块并再加一条 pvp 清零
            part2 = """\
  total_point = 310000
}
[12-12 20:10:00]:[INFO]    [NETWORK]    dispatch:    pvp.sc_pvp_info    {challenge_count = 0}
"""
            with open(log_path, "a", encoding="utf-8") as f:
                f.write(part2)
            ts2 = datetime.datetime(2026, 12, 12, 20, 10, 1).timestamp()
            os.utime(log_path, (ts2, ts2))

            r2 = daily_tracker.get_daily_progress(logs_dir=log_dir, cache_file=cache_file, now_dt=now)
            self.assertEqual(r2["holy_mountain"]["done"], 1)
            self.assertEqual(r2["holy_mountain"]["best_point"], 310000)
            self.assertEqual(r2["arena"]["done"], 5)
            self.assertTrue(r2["arena"]["completed"])

            # 第 3 次截断重写，验证自动重扫而非残留旧累计
            part3 = "[12-12 20:20:00]:[INFO]    [NETWORK]    dispatch:    pvp.sc_pvp_info    {challenge_count = 4}\n"
            _write_log(log_path, part3, datetime.datetime(2026, 12, 12, 20, 20, 0))
            r3 = daily_tracker.get_daily_progress(logs_dir=log_dir, cache_file=cache_file, now_dt=now)
            self.assertEqual(r3["holy_mountain"]["done"], 0)
            self.assertEqual(r3["arena"]["done"], 1)

    def test_manual_adjust_and_next_day_auto_reset(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            os.makedirs(log_dir)
            cache_file = os.path.join(td, "daily_status.json")
            day1 = datetime.datetime(2026, 12, 12, 18, 0, 0)

            # 补记圣山 3 次、竞技场 5 次、好友器材借用 2 次
            for _ in range(3):
                daily_tracker.adjust_daily_progress("holy_mountain", "inc", logs_dir=log_dir, cache_file=cache_file, now_dt=day1)
            r = daily_tracker.adjust_daily_progress("arena", "toggle_done", logs_dir=log_dir, cache_file=cache_file, now_dt=day1)
            self.assertTrue(r["core_all_done"])
            self.assertTrue(r["has_manual_override"])
            self.assertEqual(r["holy_mountain"]["done"], 3)
            self.assertEqual(r["arena"]["done"], 5)

            r2 = daily_tracker.adjust_daily_progress("equip_friend", "inc", logs_dir=log_dir, cache_file=cache_file, now_dt=day1)
            self.assertEqual(r2["equip_borrow"]["friend"]["done"], 1)
            self.assertEqual(r2["equip_borrow"]["done"], 1)

            # 非法参数
            with self.assertRaises(ValueError):
                daily_tracker.adjust_daily_progress("unknown_key", "inc", logs_dir=log_dir, cache_file=cache_file, now_dt=day1)
            with self.assertRaises(ValueError):
                daily_tracker.adjust_daily_progress("all", "inc", logs_dir=log_dir, cache_file=cache_file, now_dt=day1)

            # 重置全部补记
            r_reset = daily_tracker.adjust_daily_progress("all", "reset", logs_dir=log_dir, cache_file=cache_file, now_dt=day1)
            self.assertFalse(r_reset["has_manual_override"])
            self.assertEqual(r_reset["holy_mountain"]["done"], 0)
            self.assertEqual(r_reset["arena"]["done"], 0)

            # 再次补记后，切到次日 05:05 自动清零
            daily_tracker.adjust_daily_progress("holy_mountain", "inc", logs_dir=log_dir, cache_file=cache_file, now_dt=day1)
            day2 = datetime.datetime(2026, 12, 13, 5, 5, 0)
            r_next = daily_tracker.get_daily_progress(logs_dir=log_dir, cache_file=cache_file, now_dt=day2)
            self.assertEqual(r_next["day_key"], "2026-12-13")
            self.assertEqual(r_next["holy_mountain"]["done"], 0)
            self.assertFalse(r_next["has_manual_override"])

    def test_dashboard_api_daily_endpoints(self) -> None:
        class _MiniMonitor:
            def __init__(self, log_dir: str) -> None:
                self.log_dir = log_dir
                self.tailer = None

            def get_snapshot(self) -> dict:
                return {"status": "lobby"}

        with tempfile.TemporaryDirectory() as td:
            log_dir = os.path.join(td, "Logs")
            os.makedirs(log_dir)
            orig_status_file = dashboard_server.DAILY_STATUS_FILE
            dashboard_server.DAILY_STATUS_FILE = os.path.join(td, "daily_status.json")
            srv = None
            srv_thread = None
            try:
                engine = dashboard_server.DashboardEngine()
                engine.set_game_dirs(docs_dir=td, log_dir=log_dir)
                monitor = _MiniMonitor(log_dir)
                handler = dashboard_server.make_handler(engine, monitor)
                srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
                port = srv.server_address[1]
                srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
                srv_thread.start()
                base_url = f"http://127.0.0.1:{port}"

                # GET /api/daily
                with urllib.request.urlopen(f"{base_url}/api/daily", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    daily = json.loads(resp.read().decode("utf-8"))
                self.assertIn("holy_mountain", daily)
                self.assertIn("arena", daily)
                self.assertIn("equip_borrow", daily)
                self.assertIn("note_borrow", daily)

                # GET /api/overview 必须包含 daily_progress
                with urllib.request.urlopen(f"{base_url}/api/overview", timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    ov = json.loads(resp.read().decode("utf-8"))
                self.assertIn("daily_progress", ov)
                self.assertEqual(ov["daily_progress"]["holy_mountain"]["target"], 3)

                # POST /api/daily/adjust 合法微调
                req = urllib.request.Request(
                    f"{base_url}/api/daily/adjust",
                    data=json.dumps({"key": "holy_mountain", "action": "inc"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Origin": base_url,
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=5) as resp:
                    self.assertEqual(resp.status, 200)
                    adj = json.loads(resp.read().decode("utf-8"))
                self.assertTrue(adj["ok"])
                self.assertEqual(adj["daily_progress"]["holy_mountain"]["done"], 1)

                # POST /api/daily/adjust 非法 key 返回 400
                bad_req = urllib.request.Request(
                    f"{base_url}/api/daily/adjust",
                    data=json.dumps({"key": "invalid", "action": "inc"}).encode("utf-8"),
                    headers={
                        "Content-Type": "application/json",
                        "Origin": base_url,
                    },
                    method="POST",
                )
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    urllib.request.urlopen(bad_req, timeout=5)
                self.assertEqual(ctx.exception.code, 400)
            finally:
                if srv is not None:
                    srv.shutdown()
                    srv.server_close()
                if srv_thread is not None:
                    srv_thread.join(timeout=3.0)
                dashboard_server.DAILY_STATUS_FILE = orig_status_file


if __name__ == "__main__":
    unittest.main()
