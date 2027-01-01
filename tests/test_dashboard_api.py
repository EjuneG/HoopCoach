#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_dashboard_api.py — 作战室 HTTP API 全盲区路由、安全防护与多线程并发压力单测

覆盖（全隔离临时目录，零污染本机 config/ 与 data/，且可在公开仓独立运行）：
1. 原未测的 13 个 HTTP 路由：
   - GET  /api/run/<run_id>（正常 / 404 / 路径穿越）
   - GET  /api/live
   - GET  /api/export-diag（ZIP 完整性与脱敏内容）
   - POST /api/notes/archive & POST /api/notes/unarchive
   - POST /api/equips/visual-scan（mock 识别）
   - 6 个实时跟拍路由：/api/equips/live-scan/{start,status,stop} & /api/notes/live-scan/{start,status,stop}（含跨端互斥冲突）
   - GET  /assets/heads/<name> & GET /assets/equips/<name>（正常 / 404 / 路径穿越拒绝）
2. 安全与异常处理：Host DNS Rebinding 403、Origin/Referer/Sec-Fetch-Site CSRF 403、非法 JSON 400、超长 Body 413、非法入参类型 400；
3. 多线程并发读写池/配置压力测试：并发打 POST/GET /api/hud-config 与 notes archive/unarchive，断言零 500、零 JSON 损坏、无锁死。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextlib
import http.client
import http.server
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from unittest import mock
import zipfile

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for p in (ROOT_DIR, os.path.join(ROOT_DIR, "src"), os.path.join(ROOT_DIR, "tests")):
    if p not in sys.path:
        sys.path.insert(0, p)

import cloud_sync
import dashboard_server as ds
import equip_visual_scanner
from helpers import isolated_dashboard_server
import hud_badges
import live_coach as lc
import note_advisor
import screen_capture
import storage_io


class _DummyLiveMonitor:
    def __init__(self, log_dir: str):
        self.log_dir = log_dir
        self.tailer = None

    def get_snapshot(self) -> dict:
        return {
            "active": True,
            "round": 12,
            "exp_round": 20,
            "ps": 85,
            "gold": 140,
            "hud_mode": "ycjm01",
        }


def _raw_http_request(
    port: int,
    method: str,
    path: str,
    body: bytes | str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10.0)
    try:
        req_headers = {"Host": f"127.0.0.1:{port}"}
        if headers:
            req_headers.update(headers)
        raw_body = body.encode("utf-8") if isinstance(body, str) else body
        if raw_body is not None and "Content-Type" not in req_headers:
            req_headers["Content-Type"] = "application/json"
        try:
            conn.request(method, path, body=raw_body, headers=req_headers)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # 服务端校验 Content-Length 超限后可能提前回写 413 并关闭写端，继续读取完整响应
            pass
        resp = conn.getresponse()
        data = resp.read()
        resp_hdrs = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_hdrs, data
    finally:
        conn.close()


class TestDashboardApiAndConcurrency(unittest.TestCase):
    def setUp(self) -> None:
        self._ctx = isolated_dashboard_server(
            prefix="hc_dash_api_",
            monitor_factory=lambda _eng, env: _DummyLiveMonitor(env.logs_dir),
            server_class=http.server.ThreadingHTTPServer,
        )
        self._srv = self._ctx.__enter__()
        env = self._srv.env
        self.base_dir = env.base_dir
        self.cfg_dir = env.cfg_dir
        self.data_dir = env.data_dir
        self.runs_dir = env.runs_dir
        self.archive_dir = env.archive_dir
        self.battles_dir = env.battles_dir
        self.plans_dir = env.plans_dir
        self.heads_dir = env.heads_dir
        self.equips_dir = env.equips_dir
        self.logs_dir = env.logs_dir
        self.hud_cfg_path = env.hud_cfg_path
        self.note_ov_path = env.note_ov_path
        self.note_pool_path = env.note_pool_path
        self.note_cache_path = env.note_cache_path
        self.detailed_runs_path = env.detailed_runs_path
        self.hud_scan_state_path = env.hud_scan_state_path
        self.engine = self._srv.engine
        self.monitor = self._srv.monitor
        self.srv = self._srv.server
        self.port = self._srv.port

        with open(self.hud_cfg_path, "w", encoding="utf-8") as f:
            json.dump({"diegetic_mode": True, "skill_mode": "score", "recommendations": {"train": True}}, f)
        with open(self.note_ov_path, "w", encoding="utf-8") as f:
            json.dump({"archived": {}, "manual_notes": []}, f)
        with open(self.note_pool_path, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "own": [{"note_id": "n_1001", "char_id": 1001, "score": 88, "entries": []}],
                    "friend": [],
                    "guild": [],
                },
                f,
            )
        with open(self.detailed_runs_path, "w", encoding="utf-8") as f:
            json.dump(
                [
                    {
                        "run_id": "run_001",
                        "seq_no": 1,
                        "char_id": 1001,
                        "final_rank": 15200,
                        "log": "run_001___log.txt",
                        "final_stats": {"101": 1200, "102": 1100},
                    }
                ],
                f,
            )
        with open(os.path.join(self.archive_dir, "run_001.json"), "w", encoding="utf-8") as f:
            json.dump(
                {
                    "run_id": "run_001",
                    "final_stats": {"101": 1200, "102": 1100, "103": 900, "104": 800, "105": 700, "106": 650},
                    "prop_max": {"101": 1600, "102": 1600, "103": 1600, "104": 1500, "105": 1500, "106": 1500},
                    "weekday_timeline": [{"round": 1, "action": "train_101"}],
                    "weekend_timeline": [],
                },
                f,
            )
        with open(os.path.join(self.heads_dir, "char_1001.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nHEAD_PNG_OK")
        with open(os.path.join(self.equips_dir, "equip_11001.png"), "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nEQUIP_PNG_OK")

    def tearDown(self) -> None:
        self._ctx.__exit__(None, None, None)

    def test_run_detail_live_export_diag_and_assets_routes(self):
        # 1. GET /api/run/<run_id> (合法 / 不存在 / 路径穿越)
        st, _, raw = _raw_http_request(self.port, "GET", "/api/run/run_001")
        self.assertEqual(st, 200)
        detail = json.loads(raw.decode("utf-8"))
        self.assertEqual(detail["run_id"], "run_001")
        self.assertTrue(detail["has_archive"])
        self.assertEqual(detail["final_stats"]["101"], 1200)

        st404, _, _ = _raw_http_request(self.port, "GET", "/api/run/nonexistent_run")
        self.assertEqual(st404, 404)

        st_trav, _, _ = _raw_http_request(self.port, "GET", "/api/run/%2e%2e/%2e%2e/config/hud_config")
        self.assertEqual(st_trav, 404)

        # 2. GET /api/live
        st_live, _, raw_live = _raw_http_request(self.port, "GET", "/api/live")
        self.assertEqual(st_live, 200)
        live = json.loads(raw_live.decode("utf-8"))
        self.assertEqual(live["hud_mode"], "ycjm01")
        self.assertEqual(live["round"], 12)

        # 3. GET /api/export-diag
        st_diag, hdrs, zbytes = _raw_http_request(self.port, "GET", "/api/export-diag")
        self.assertEqual(st_diag, 200)
        self.assertIn("application/zip", hdrs.get("content-type", ""))
        with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("diagnostic_env.json", names)
            self.assertIn("detailed_runs_sanitized.json", names)

        # 4. GET /assets/heads/<file> & /assets/equips/<file> (合法 / 404 / 路径穿越)
        st_h, hdr_h, raw_h = _raw_http_request(self.port, "GET", "/assets/heads/char_1001.png")
        self.assertEqual(st_h, 200)
        self.assertIn("image/png", hdr_h.get("content-type", ""))
        self.assertEqual(raw_h, b"\x89PNG\r\n\x1a\nHEAD_PNG_OK")

        st_e, _, raw_e = _raw_http_request(self.port, "GET", "/assets/equips/equip_11001.png")
        self.assertEqual(st_e, 200)
        self.assertEqual(raw_e, b"\x89PNG\r\n\x1a\nEQUIP_PNG_OK")

        st_missing, _, _ = _raw_http_request(self.port, "GET", "/assets/heads/missing_9999.png")
        self.assertEqual(st_missing, 404)

        st_escape, _, _ = _raw_http_request(self.port, "GET", "/assets/heads/%2e%2e/%2e%2e/%2e%2e/config/hud_config.json")
        self.assertEqual(st_escape, 404)

    def test_notes_archive_unarchive_and_equips_visual_scan(self):
        # 缺少 note_id -> 400
        st_bad, _, _ = _raw_http_request(self.port, "POST", "/api/notes/archive", json.dumps({}))
        self.assertEqual(st_bad, 400)

        # 归档并撤销归档
        st_arc, _, raw_arc = _raw_http_request(
            self.port,
            "POST",
            "/api/notes/archive",
            json.dumps({"note_id": "n_1001", "source": "own"}),
        )
        self.assertEqual(st_arc, 200)
        self.assertTrue(json.loads(raw_arc.decode("utf-8"))["ok"])

        with open(self.note_ov_path, "r", encoding="utf-8") as f:
            ov = json.load(f)
        self.assertIn("n_1001", str(ov))

        st_unarc_bad, _, _ = _raw_http_request(self.port, "POST", "/api/notes/unarchive", json.dumps({}))
        self.assertEqual(st_unarc_bad, 400)

        st_unarc, _, raw_unarc = _raw_http_request(
            self.port,
            "POST",
            "/api/notes/unarchive",
            json.dumps({"note_id": "n_1001"}),
        )
        self.assertEqual(st_unarc, 200)
        self.assertTrue(json.loads(raw_unarc.decode("utf-8"))["ok"])

        # POST /api/equips/visual-scan（空参 400 + mock 识别 200）
        st_ev_empty, _, _ = _raw_http_request(self.port, "POST", "/api/equips/visual-scan", json.dumps({}))
        self.assertEqual(st_ev_empty, 400)

        with (
            mock.patch.object(screen_capture, "load_image_from_base64", return_value=object()),
            mock.patch.object(
                equip_visual_scanner,
                "scan_single_image_and_commit",
                return_value={"ok": True, "recognized_count": 2, "added_count": 1},
            ),
        ):
            st_ev_ok, _, raw_ev = _raw_http_request(
                self.port,
                "POST",
                "/api/equips/visual-scan",
                json.dumps({"image_base64": "ZmFrZQ=="}),
            )
        self.assertEqual(st_ev_ok, 200)
        self.assertEqual(json.loads(raw_ev.decode("utf-8"))["recognized_count"], 2)

    def test_six_live_scan_routes_and_mutual_exclusion(self):
        with mock.patch.object(screen_capture, "capture_game_frame", return_value=None):
            # 1. 启动器材实时跟拍 -> 查状态 -> 停止器材跟拍
            st_q0, _, raw_q0 = _raw_http_request(self.port, "GET", "/api/equips/live-scan/status")
            self.assertEqual(st_q0, 200)
            self.assertFalse(json.loads(raw_q0.decode("utf-8"))["active"])

            st_s, _, raw_s = _raw_http_request(
                self.port, "POST", "/api/equips/live-scan/start", json.dumps({"interval_sec": 0.2})
            )
            self.assertEqual(st_s, 200)
            started_eq = json.loads(raw_s.decode("utf-8"))
            self.assertTrue(started_eq["active"])
            self.assertIn("器材库", started_eq["phase_hint"])

            st_q, _, raw_q = _raw_http_request(self.port, "GET", "/api/equips/live-scan/status")
            self.assertEqual(st_q, 200)
            self.assertTrue(json.loads(raw_q.decode("utf-8"))["active"])

            st_stop, _, raw_stop = _raw_http_request(
                self.port, "POST", "/api/equips/live-scan/stop", json.dumps({"commit": False})
            )
            self.assertEqual(st_stop, 200)
            self.assertFalse(json.loads(raw_stop.decode("utf-8"))["active"])

            # 2. 启动笔记实时跟拍 -> 查状态 -> 停止笔记跟拍
            st_nq0, _, raw_nq0 = _raw_http_request(self.port, "GET", "/api/notes/live-scan/status")
            self.assertEqual(st_nq0, 200)
            self.assertFalse(json.loads(raw_nq0.decode("utf-8"))["active"])

            st_ns, _, raw_ns = _raw_http_request(
                self.port, "POST", "/api/notes/live-scan/start", json.dumps({"view_type": "auto", "interval_sec": 0.2})
            )
            self.assertEqual(st_ns, 200)
            started_nt = json.loads(raw_ns.decode("utf-8"))
            self.assertTrue(started_nt["active"])
            self.assertIn("three_lights", started_nt)

            st_nq, _, raw_nq = _raw_http_request(self.port, "GET", "/api/notes/live-scan/status")
            self.assertEqual(st_nq, 200)
            self.assertTrue(json.loads(raw_nq.decode("utf-8"))["active"])

            st_nstop, _, raw_nstop = _raw_http_request(
                self.port, "POST", "/api/notes/live-scan/stop", json.dumps({"commit": False})
            )
            self.assertEqual(st_nstop, 200)
            self.assertFalse(json.loads(raw_nstop.decode("utf-8"))["active"])

            # 3. 跨端互斥冲突：桌面端持有全局跟拍槽位时，作战室启动器材/笔记跟拍均返回 400 conflict=True
            ok_slot, tok, _ = storage_io.acquire_live_scan_slot("win_launcher", "note", label="桌面端笔记跟拍")
            self.assertTrue(ok_slot)
            try:
                st_c1, _, raw_c1 = _raw_http_request(
                    self.port, "POST", "/api/equips/live-scan/start", json.dumps({"interval_sec": 0.2})
                )
                self.assertEqual(st_c1, 400)
                self.assertTrue(json.loads(raw_c1.decode("utf-8")).get("conflict"))

                st_c2, _, raw_c2 = _raw_http_request(
                    self.port, "POST", "/api/notes/live-scan/start", json.dumps({"view_type": "auto"})
                )
                self.assertEqual(st_c2, 400)
                self.assertTrue(json.loads(raw_c2.decode("utf-8")).get("conflict"))
            finally:
                storage_io.release_live_scan_slot(tok)

    def test_multithreaded_concurrent_config_and_pool_stress(self):
        errors: list[str] = []
        err_lock = threading.Lock()

        def _worker(tid: int) -> None:
            for step in range(15):
                try:
                    if step % 4 == 0:
                        st, _, raw = _raw_http_request(
                            self.port,
                            "POST",
                            "/api/hud-config",
                            json.dumps({"diegetic_mode": (tid + step) % 2 == 0, "focus": {"stat": 101}}),
                        )
                        if st != 200 or not json.loads(raw.decode("utf-8")).get("ok"):
                            with err_lock:
                                errors.append(f"hud-config post status={st}")
                    elif step % 4 == 1:
                        st, _, raw = _raw_http_request(self.port, "GET", "/api/hud-config")
                        if st != 200 or not isinstance(json.loads(raw.decode("utf-8")), dict):
                            with err_lock:
                                errors.append(f"hud-config get status={st}")
                    elif step % 4 == 2:
                        st, _, raw = _raw_http_request(
                            self.port,
                            "POST",
                            "/api/notes/archive",
                            json.dumps({"note_id": "n_1001", "source": "own"}),
                        )
                        if st not in (200, 400):
                            with err_lock:
                                errors.append(f"archive status={st}")
                    else:
                        st, _, raw = _raw_http_request(
                            self.port,
                            "POST",
                            "/api/notes/unarchive",
                            json.dumps({"note_id": "n_1001"}),
                        )
                        if st not in (200, 400):
                            with err_lock:
                                errors.append(f"unarchive status={st}")
                except Exception as exc:
                    with err_lock:
                        errors.append(f"exc={exc}")

        with ThreadPoolExecutor(max_workers=12) as pool:
            futs = [pool.submit(_worker, i) for i in range(12)]
            for fut in futs:
                fut.result(timeout=20.0)

        self.assertEqual(errors, [], f"并发压力测试出现错误: {errors}")

        # 磁盘 JSON 必须完整可解析、无残留 .tmp 文件
        with open(self.hud_cfg_path, "r", encoding="utf-8") as f:
            self.assertIsInstance(json.load(f), dict)
        with open(self.note_ov_path, "r", encoding="utf-8") as f:
            self.assertIsInstance(json.load(f), dict)
        leftover_tmps = [fn for fn in os.listdir(self.cfg_dir) if fn.endswith(".tmp")]
        self.assertEqual(leftover_tmps, [])

    def test_static_es_module_js_mime_immune_to_registry_pollution(self):
        """Windows 注册表将 .js 污染为 text/plain 时，ES Modules 仍必须返回 application/javascript。"""
        with mock.patch.object(
            ds.mimetypes,
            "guess_type",
            return_value=("text/plain", None),
        ):
            st_js, hdr_js, _ = _raw_http_request(self.port, "GET", "/js/main.js")
            self.assertEqual(st_js, 200)
            ct_js = hdr_js.get("content-type", "").lower()
            self.assertTrue(
                ct_js.startswith("application/javascript"),
                f"ES Module 脚本必须强制 application/javascript，实际: {ct_js}",
            )

            st_css, hdr_css, _ = _raw_http_request(self.port, "GET", "/css/style.css")
            self.assertEqual(st_css, 200)
            ct_css = hdr_css.get("content-type", "").lower()
            self.assertTrue(ct_css.startswith("text/css"), f"样式表 MIME 异常: {ct_css}")

    def test_note_scan_min_rank_hud_config_and_box_roundtrip(self):
        """验证跟拍品阶偏好 (7仅彩 / 6彩红 / 5彩红金) 经 /api/hud-config 校验落盘并透传至 /api/box 与跟拍启动。"""
        st0, _, raw0 = _raw_http_request(self.port, "GET", "/api/hud-config")
        self.assertEqual(st0, 200)
        self.assertEqual(json.loads(raw0.decode("utf-8"))["note_scan_min_rank"], 6)

        # 非法值返回 400
        st_bad, _, _ = _raw_http_request(self.port, "POST", "/api/hud-config", json.dumps({"note_scan_min_rank": 3}))
        self.assertEqual(st_bad, 400)

        # 切换为仅彩 (7) 并校验 /api/box 透传与跟拍启动生效
        st7, _, raw7 = _raw_http_request(self.port, "POST", "/api/hud-config", json.dumps({"note_scan_min_rank": 7}))
        self.assertEqual(st7, 200)
        self.assertEqual(json.loads(raw7.decode("utf-8"))["note_scan_min_rank"], 7)

        st_box, _, raw_box = _raw_http_request(self.port, "GET", "/api/box")
        self.assertEqual(st_box, 200)
        self.assertEqual(json.loads(raw_box.decode("utf-8"))["note_scan_min_rank"], 7)

        with mock.patch.object(screen_capture, "capture_game_frame", return_value=None):
            st_ns, _, raw_ns = _raw_http_request(self.port, "POST", "/api/notes/live-scan/start", json.dumps({"interval_sec": 0.2}))
            self.assertEqual(st_ns, 200)
            ns_data = json.loads(raw_ns.decode("utf-8"))
            self.assertEqual(ns_data["min_rank"], 7)
            self.assertIn("仅彩", ns_data["phase_hint"])
            _raw_http_request(self.port, "POST", "/api/notes/live-scan/stop", json.dumps({"commit": False}))

    def test_equip_verification_notice_and_new_pool_metadata(self):
        """验证器材待核验提示透传（/api/box & /api/planner）与 12.3 新池官方真值。"""
        st_box, _, raw_box = _raw_http_request(self.port, "GET", "/api/box")
        self.assertEqual(st_box, 200)
        box = json.loads(raw_box.decode("utf-8"))
        ssr_by_id = {int(x["cfg_id"]): x for x in (box.get("all_ssr_equips") or [])}
        # 12.3 新卡：官方定位与动作卡属性色均已按实机满级详情图核销（神谕之牌=速，千金一掷=技）
        for cid, exp_style in ((33002, "速"), (36001, "技")):
            self.assertIn(cid, ssr_by_id)
            self.assertFalse(ssr_by_id[cid]["tag_inferred"])
            self.assertEqual(ssr_by_id[cid]["action_card_style"], exp_style)
            self.assertFalse(ssr_by_id[cid]["needs_verify"])
        # 尚未核销的旧动作卡 SSR 仍须透传 needs_verify=True 与待核验提示
        for cid in (13001,):
            if cid in ssr_by_id:
                self.assertEqual(ssr_by_id[cid]["action_card_style"], "待核验")
                self.assertTrue(ssr_by_id[cid]["needs_verify"])
                self.assertIn("动作卡属性色", ssr_by_id[cid]["verify_hint"])
        # 2027-01-01 实机详情截图核销：13004 黑星瑜伽垫为防守者被动「疾影锁防」（非动作卡）
        if 13004 in ssr_by_id:
            self.assertFalse(ssr_by_id[13004]["tag_inferred"])
            self.assertFalse(ssr_by_id[13004]["needs_verify"])
            self.assertEqual(ssr_by_id[13004]["skill_name"], "疾影锁防")
        # 已完全实机验真的动作卡不应误标待核验
        for cid in (31003, 34003):
            self.assertIn(cid, ssr_by_id)
            self.assertFalse(ssr_by_id[cid]["needs_verify"])

        # /api/planner 同步透传 needs_verify / verify_hint，且 1036 和歌初咲已开放查询
        st_pl, _, raw_pl = _raw_http_request(self.port, "GET", "/api/planner?char_id=1036")
        self.assertEqual(st_pl, 200)
        pl = json.loads(raw_pl.decode("utf-8"))
        self.assertEqual(pl["character"]["id"], 1036)
        self.assertIn("和歌", pl["character"]["show_name"])
        for it in (pl["equipments"].get("bis_loadout") or []):
            self.assertIn("needs_verify", it)
            self.assertIn("verify_hint", it)

    def test_live_monitor_run_end_and_pre_edu_char_switch(self):
        """回归测试：上一局（闪堂 1007）结算返回大厅并在编队页改选真崎（1030）后，/api/live 必须退出局内并刷新为真崎，严禁残留闪堂数据。"""
        log_path = os.path.join(self.logs_dir, "12_06___17_02_18___log.txt")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write("[12-06 17:03:00]:[INFO][UIManager] <color=cyan>OpenUIView</color>    1    true    ui.view.lobby.lobby_main_view\n")

        mon = ds.LiveMonitor(self.engine)
        mon.set_log_dir(self.logs_dir)
        fake_procs = {"game_running": True, "driver_running": False, "hud_running": True}
        try:
            with mock.patch.object(mon, "_detect_processes", return_value=fake_procs):
                # 1. 初入大厅（未开局）：绝不可把 make_initial_state 的 exp_round=1 误判为 running_edu
                snap0 = mon.get_snapshot()
                self.assertEqual(snap0["status"], "lobby")
                self.assertIsNone(snap0["edu"]["main_char_id"])
                self.assertEqual(snap0["edu"]["exp_round"], 0)

                # 2. 开局闪堂（1007）进入局内
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(
                        "[12-06 17:41:05]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {initactor_cfg_id = 1007}\n"
                        "[12-06 17:41:06]:[INFO][EDU_MODEL] 更新育成数据    {\n"
                        "  experience_round = 49,\n"
                        "  left_round = 0,\n"
                        "  round_type = 1,\n"
                        "  ps = 66,\n"
                        "  initactor = {\n"
                        "    cfg_id = 1007,\n"
                        "    rank = 9757\n"
                        "  }\n"
                        "}\n"
                    )
                snap1 = mon.get_snapshot()
                self.assertEqual(snap1["status"], "running_edu")
                self.assertEqual(snap1["edu"]["main_char_id"], 1007)
                self.assertEqual(snap1["edu"]["rank"], 9757)
                self.assertEqual(snap1["edu"]["exp_round"], 49)

                # 3. 闪堂完赛结算（含 cs_end_education 后的结算尾包与结算页）
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(
                        "[12-06 17:59:11]:[INFO][EDU_MODEL]_SwitchState 进入状态:    5    {}\n"
                        "[12-06 17:59:11]:[INFO]    [NETWORK]    request_call:    education.cs_end_education    nil\n"
                        "[12-06 17:59:11]:[INFO][EDU_MODEL] 更新育成数据    {\n"
                        "  initactor = {\n"
                        "    rank = 9757\n"
                        "  }\n"
                        "}\n"
                        "[12-06 17:59:11]:[INFO]    [NETWORK]    dispatch:    education.sc_education_result    {new_rank = 9757}\n"
                        "[12-06 17:59:18]:[INFO][UIManager] <color=cyan>OpenUIView</color>    10    true    ui.view.education.edu_end.education_end_reward_view\n"
                    )
                snap2 = mon.get_snapshot()
                self.assertEqual(snap2["status"], "settlement")
                self.assertEqual(snap2["edu"]["main_char_id"], 1007)

                # 4. 关闭结算页回到大厅：必须脱离 running_edu 且不再残留闪堂数据
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(
                        "[12-06 17:59:27]:[INFO][UIManager] <color=cyan>CloseUIView</color>    11    ui.view.education.edu_end.education_end_reward_view\n"
                        "[12-06 17:59:27]:[INFO][UIManager] <color=cyan>OpenUIView</color>    12    true    ui.view.lobby.lobby_main_view\n"
                    )
                snap3 = mon.get_snapshot()
                self.assertEqual(snap3["status"], "lobby")
                self.assertIsNone(snap3["edu"]["main_char_id"])
                self.assertEqual(snap3["edu"]["rank"], 0)
                self.assertEqual(snap3["edu"]["exp_round"], 0)
                self.assertEqual(snap3["edu"]["stats"], [])

                # 5. 进入编队选人并改选真崎（1030），再进入选队友界面
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(
                        "[12-06 19:33:36]:[INFO][UIManager] <color=cyan>OpenUIView</color>    20    true    ui.view.education.formation.ui_education_formation_main_player_panel_v2\n"
                        "[12-06 19:33:36]:[INFO]    [NETWORK]    request_call:    education.cs_edu_initactor_record    {initactor_cfg_id = 1002}\n"
                        "[12-06 19:33:54]:[INFO]    [NETWORK]    request_call:    education.cs_edu_initactor_record    {initactor_cfg_id = 1030}\n"
                        "[12-06 19:33:57]:[INFO][UIManager] <color=cyan>OpenUIView</color>    21    true    ui.view.education.formation.ui_education_formation_teammate_panel_v2\n"
                    )
                snap4 = mon.get_snapshot()
                self.assertEqual(snap4["status"], "lobby")
                self.assertTrue(snap4["edu"]["is_pre_edu"])
                self.assertEqual(snap4["edu"]["main_char_id"], 1030)
                self.assertEqual(snap4["edu"]["rank"], 0)
                self.assertEqual(snap4["edu"]["exp_round"], 0)
                self.assertEqual(snap4["edu"]["equips"], [])
                self.assertIn("备战选人", snap4["status_label"])

                # 6. 真崎正式开局：切回 running_edu 并更新为真崎对局
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(
                        "[12-06 19:45:00]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {initactor_cfg_id = 1030}\n"
                        "[12-06 19:45:01]:[INFO][EDU_MODEL] 更新育成数据    {\n"
                        "  experience_round = 1,\n"
                        "  left_round = 7,\n"
                        "  round_type = 1,\n"
                        "  ps = 130,\n"
                        "  initactor = {\n"
                        "    cfg_id = 1030,\n"
                        "    rank = 1200\n"
                        "  }\n"
                        "}\n"
                    )
                snap5 = mon.get_snapshot()
                self.assertEqual(snap5["status"], "running_edu")
                self.assertFalse(snap5["edu"]["is_pre_edu"])
                self.assertEqual(snap5["edu"]["main_char_id"], 1030)
                self.assertEqual(snap5["edu"]["rank"], 1200)
                self.assertEqual(snap5["edu"]["exp_round"], 1)
        finally:
            mon.close()

    def test_battles_api_routes_notes_and_security(self) -> None:
        hm_log = os.path.join(self.logs_dir, "12_07___16_29_24___log.txt")
        with open(hm_log, "w", encoding="utf-8") as f:
            f.write(
                "[12-07 17:23:44]:[INFO][NETWORK] dispatch: match_mirror.sc_point_challenge_match_result {\n"
                "  chapter_id = 1003, level = 5, new_mark = true, new_rank = 188, ok = true, total_point = 266666\n"
                "}\n"
                "[12-07 17:23:46]:[INFO]InitBossBuffFx: 1003 15 6\n"
                "[12-07 17:24:38]:[INFO]cutscene_boss_reduce.lua:31\n"
                "[12-07 17:26:12]:[INFO][MATCH_DEBUG]MatchFinish: 43 42\n"
            )
        self.engine.set_game_dirs(os.path.join(self.base_dir, "empty_docs"), self.logs_dir)

        code, _, raw = _raw_http_request(self.port, "GET", "/api/battles?sync=1")
        self.assertEqual(code, 200)
        body = json.loads(raw.decode("utf-8"))
        self.assertEqual(body["counts"]["holy_mountain"], 1)
        bid = body["battles"][0]["battle_id"]

        # 单场详情
        code, _, raw = _raw_http_request(self.port, "GET", f"/api/battle/{bid}")
        self.assertEqual(code, 200)
        detail = json.loads(raw.decode("utf-8"))
        self.assertEqual(detail["total_point"], 266666)
        self.assertEqual(detail["playback_status"], "full")

        # 不存在与路径穿越拦截
        code, _, _ = _raw_http_request(self.port, "GET", "/api/battle/not_exist_999")
        self.assertEqual(code, 404)
        code, _, _ = _raw_http_request(self.port, "GET", "/api/battle/%2e%2e/%2e%2e/secret")
        self.assertEqual(code, 404)

        # 保存自定义短标签
        payload = json.dumps({"battle_id": bid, "note": "测试远野+3觉跳绳"}).encode("utf-8")
        code, _, raw = _raw_http_request(
            self.port,
            "POST",
            "/api/battles/note",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 200)
        res = json.loads(raw.decode("utf-8"))
        self.assertTrue(res["ok"])
        self.assertEqual(res["note"], "测试远野+3觉跳绳")

        code, _, raw = _raw_http_request(self.port, "GET", f"/api/battle/{bid}")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(raw.decode("utf-8"))["note"], "测试远野+3觉跳绳")

        # 缺少/非法 battle_id 返回 400
        bad_payload = json.dumps({"battle_id": "../bad", "note": "x"}).encode("utf-8")
        code, _, _ = _raw_http_request(
            self.port,
            "POST",
            "/api/battles/note",
            body=bad_payload,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(code, 400)

        # 跨站 Origin CSRF 拦截返回 403
        code, _, _ = _raw_http_request(
            self.port,
            "POST",
            "/api/battles/note",
            body=payload,
            headers={"Content-Type": "application/json", "Origin": "https://evil.example"},
        )
        self.assertEqual(code, 403)

        # 角色实战验收路由校验（合法整数返回 200 结构，非法参数返回 400）
        code, _, raw = _raw_http_request(self.port, "GET", "/api/battles/char/1030")
        self.assertEqual(code, 200)
        cdata = json.loads(raw.decode("utf-8"))
        self.assertEqual(cdata["char_id"], 1030)
        self.assertIn("overall", cdata)
        self.assertIn("versions", cdata)

        code, _, _ = _raw_http_request(self.port, "GET", "/api/battles/char/not_an_id")
        self.assertEqual(code, 400)

    def test_roster_api_routes_and_live_scan_lifecycle(self):
        import roster_pool as rp

        with tempfile.TemporaryDirectory() as tmp:
            tmp_roster = os.path.join(tmp, "roster_pool_api_test.json")
            with mock.patch.object(rp, "ROSTER_POOL_PATH", tmp_roster), mock.patch.object(
                screen_capture, "capture_game_frame", return_value=None
            ):
                # 1. GET /api/overview 包含 roster_summary
                st_ov, _, raw_ov = _raw_http_request(self.port, "GET", "/api/overview")
                self.assertEqual(st_ov, 200)
                ov = json.loads(raw_ov.decode("utf-8"))
                self.assertIn("roster_summary", ov)

                # 2. GET /api/roster & POST /api/roster/config
                st_r, _, raw_r = _raw_http_request(self.port, "GET", "/api/roster")
                self.assertEqual(st_r, 200)
                self.assertTrue(json.loads(raw_r.decode("utf-8"))["ok"])

                st_cfg, _, raw_cfg = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/config",
                    json.dumps({"cutoff_tier": "SS+"}),
                )
                self.assertEqual(st_cfg, 200)
                cfg_res = json.loads(raw_cfg.decode("utf-8"))
                self.assertEqual(cfg_res["config"]["cutoff_tier"], "SS+")
                self.assertEqual(cfg_res["config"]["min_score"], 10000)

                # 3. POST /api/roster/image 缺图返回 400
                st_img, _, _ = _raw_http_request(self.port, "POST", "/api/roster/image", json.dumps({}))
                self.assertEqual(st_img, 400)

                # 4. 启动 -> 查状态 -> 停止 注册球员实时跟拍
                st_start, _, raw_start = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/live-scan/start",
                    json.dumps({"cutoff_tier": "SS", "interval_sec": 0.2}),
                )
                self.assertEqual(st_start, 200)
                self.assertTrue(json.loads(raw_start.decode("utf-8"))["active"])

                st_stat, _, raw_stat = _raw_http_request(self.port, "GET", "/api/roster/live-scan/status")
                self.assertEqual(st_stat, 200)
                self.assertEqual(json.loads(raw_stat.decode("utf-8"))["kind"], "roster")

                st_stop, _, raw_stop = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/live-scan/stop",
                    json.dumps({"commit": False}),
                )
                self.assertEqual(st_stop, 200)
                self.assertFalse(json.loads(raw_stop.decode("utf-8"))["active"])

    def test_roster_live_scan_stop_commit_persists_and_no_premature_inactive(self):
        import time
        import roster_pool as rp
        import roster_visual_scanner as rvs

        with tempfile.TemporaryDirectory() as tmp:
            tmp_roster = os.path.join(tmp, "roster_pool_commit_test.json")
            commit_started = threading.Event()
            allow_commit_finish = threading.Event()
            orig_finalize = rvs.RosterVisualScanSession.finalize_and_save

            def _delayed_finalize(sess_self, *args, **kwargs):
                commit_started.set()
                allow_commit_finish.wait(timeout=2.0)
                return orig_finalize(sess_self, *args, **kwargs)

            fake_scan_res = {
                "ok": True,
                "is_roster_list_page": True,
                "footer": {"is_roster_list_page": True, "filter_off": True, "sort_desc": True},
                "cards": [
                    {"actor_id": 1046, "actor_name": "希雅", "score": 10514, "positions": ["C"], "in_team": True, "style": "全能"},
                    {"actor_id": 1013, "actor_name": "百目鬼", "score": 10383, "positions": ["PG", "SF"], "in_team": True, "style": "技巧"},
                ],
            }

            with mock.patch.object(rp, "ROSTER_POOL_PATH", tmp_roster), \
                 mock.patch.object(screen_capture, "capture_game_frame", return_value="fake_frame"), \
                 mock.patch.object(rvs, "load_and_prepare_frame", side_effect=lambda f: (f, rvs.FrameGeometry(1920, 1080))), \
                 mock.patch.object(rvs, "extract_roster_viewport_strip", side_effect=lambda img, geo: img), \
                 mock.patch.object(rvs.vp, "compute_raw_thumb_signature", side_effect=lambda img: img), \
                 mock.patch.object(rvs.vp, "raw_thumbs_similar", return_value=False), \
                 mock.patch.object(rvs.nss, "estimate_viewport_scroll_dy_ncc", return_value=(0.0, 0.99, 1.0)), \
                 mock.patch.object(rvs, "scan_roster_list_frame", return_value=fake_scan_res), \
                 mock.patch.object(rp, "collect_replay_card_truth", return_value={}), \
                 mock.patch.object(rp, "collect_manual_run_truth", return_value={}):
                # 1. 手动「停止并入库」必须真正落盘并返回最新 roster_summary（防止 worker finally 抢先 commit=False）
                st_s, _, raw_s = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/live-scan/start",
                    json.dumps({"cutoff_tier": "SS", "interval_sec": 0.1}),
                )
                self.assertEqual(st_s, 200)
                self.assertTrue(json.loads(raw_s.decode("utf-8"))["active"])

                # 等待至少扫入 1 帧（2 张卡）
                deadline = time.time() + 3.0
                got_cards = 0
                while time.time() < deadline:
                    _, _, raw_st = _raw_http_request(self.port, "GET", "/api/roster/live-scan/status")
                    got_cards = int(json.loads(raw_st.decode("utf-8")).get("card_count") or 0)
                    if got_cards >= 2:
                        break
                    time.sleep(0.05)
                self.assertEqual(got_cards, 2)

                # 在 finalize_and_save 落盘期间并发查 status，必须仍为 active=True / phase_state=committing
                stop_box: dict = {}
                with mock.patch.object(rvs.RosterVisualScanSession, "finalize_and_save", new=_delayed_finalize):
                    def _do_stop():
                        code, _, raw = _raw_http_request(
                            self.port,
                            "POST",
                            "/api/roster/live-scan/stop",
                            json.dumps({"commit": True}),
                        )
                        stop_box["code"] = code
                        stop_box["body"] = json.loads(raw.decode("utf-8"))

                    th = threading.Thread(target=_do_stop)
                    th.start()
                    self.assertTrue(commit_started.wait(timeout=3.0))
                    _, _, raw_mid = _raw_http_request(self.port, "GET", "/api/roster/live-scan/status")
                    mid = json.loads(raw_mid.decode("utf-8"))
                    self.assertTrue(mid["active"])
                    self.assertEqual(mid["phase_state"], "committing")
                    allow_commit_finish.set()
                    th.join(timeout=4.0)

                self.assertEqual(stop_box.get("code"), 200)
                stop_res = stop_box["body"]
                self.assertFalse(stop_res["active"])
                self.assertTrue(stop_res["committed"])
                self.assertEqual(stop_res["roster_summary"]["counts"]["active"], 2)
                self.assertTrue(os.path.isfile(tmp_roster))

                # 随后查 /api/overview 立刻可见最新 2 名注册球员
                _, _, raw_ov = _raw_http_request(self.port, "GET", "/api/overview")
                ov = json.loads(raw_ov.decode("utf-8"))
                self.assertEqual(ov["roster_summary"]["counts"]["active"], 2)

    def test_roster_archive_and_restore_api(self):
        import roster_pool as rp

        with tempfile.TemporaryDirectory() as tmp:
            tmp_roster = os.path.join(tmp, "roster_pool_archive_api.json")
            rp.merge_roster_sweep(
                [
                    {"actor_id": 1002, "score": 9939, "positions": ["PF"], "in_team": True},
                    {"actor_id": 1002, "score": 9662, "positions": ["PF"], "in_team": False},
                ],
                authoritative_sweep=False,
                pool_path=tmp_roster,
                auto_backfill=False,
            )
            with mock.patch.object(rp, "ROSTER_POOL_PATH", tmp_roster):
                # 1. 移出归档
                st_a, _, raw_a = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/archive",
                    json.dumps({"card_key": "1002_9662_PF", "reason": "manual_decomposed"}),
                )
                self.assertEqual(st_a, 200)
                body_a = json.loads(raw_a.decode("utf-8"))
                self.assertTrue(body_a["ok"])
                self.assertEqual(body_a["archived_count"], 1)
                self.assertEqual(body_a["roster_summary"]["counts"]["active"], 1)
                self.assertEqual(body_a["roster_summary"]["counts"]["archived"], 1)
                self.assertEqual(body_a["roster_summary"]["archived_cards"][0]["card_key"], "1002_9662_PF")

                # 2. 一键还原
                st_r, _, raw_r = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/restore",
                    json.dumps({"card_key": "1002_9662_PF"}),
                )
                self.assertEqual(st_r, 200)
                body_r = json.loads(raw_r.decode("utf-8"))
                self.assertTrue(body_r["ok"])
                self.assertTrue(body_r["restored"])
                self.assertEqual(body_r["restored_count"], 1)
                self.assertEqual(body_r["roster_summary"]["counts"]["active"], 2)
                self.assertEqual(body_r["roster_summary"]["counts"]["archived"], 0)

                # 2b. 批量移出两张 -> 批量一键还原两张
                st_ab, _, raw_ab = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/archive",
                    json.dumps({"card_keys": ["1002_9939_PF", "1002_9662_PF"], "reason": "manual_decomposed"}),
                )
                self.assertEqual(st_ab, 200)
                body_ab = json.loads(raw_ab.decode("utf-8"))
                self.assertTrue(body_ab["ok"])
                self.assertEqual(body_ab["archived_count"], 2)
                self.assertEqual(body_ab["roster_summary"]["counts"]["active"], 0)
                self.assertEqual(body_ab["roster_summary"]["counts"]["archived"], 2)

                st_rb, _, raw_rb = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/restore",
                    json.dumps({"card_keys": ["1002_9939_PF", "1002_9662_PF"]}),
                )
                self.assertEqual(st_rb, 200)
                body_rb = json.loads(raw_rb.decode("utf-8"))
                self.assertTrue(body_rb["ok"])
                self.assertEqual(body_rb["restored_count"], 2)
                self.assertEqual(body_rb["roster_summary"]["counts"]["active"], 2)
                self.assertEqual(body_rb["roster_summary"]["counts"]["archived"], 0)

                # 3. 非法 card_key -> 400
                st_bad, _, _ = _raw_http_request(
                    self.port,
                    "POST",
                    "/api/roster/archive",
                    json.dumps({"card_key": "9999_1000_PG"}),
                )
                self.assertEqual(st_bad, 400)

    def test_log_mirror_edu_and_battle_settled_signals(self):
        import log_mirror as lm

        mirror = lm.LiveLogMirror(self.logs_dir)
        # 1. 进入育成对局后，局内目标赛不得误触 battle_settled
        evs_start = mirror._feed_line(
            "[12-13 19:00:01] [NETWORK] request_call:    education.cs_start_education { initactor_cfg_id = 1002 }\n",
            record_events=True,
        )
        self.assertTrue(mirror.has_edu_run and not mirror.run_ended)
        self.assertFalse(any(e.get("kind") == "battle_settled" for e in evs_start))

        evs_in_edu_match = mirror._feed_line(
            "[12-13 19:05:00] [NETWORK] dispatch:    match.sc_match_result { ok = true }\n",
            record_events=True,
        )
        evs_in_edu_view = mirror._feed_line(
            "[12-13 19:05:01] [UIManager] OpenUIView ui.view.match.result.match_result_main_view\n",
            record_events=True,
        )
        self.assertFalse(any(e.get("kind") == "battle_settled" for e in evs_in_edu_match + evs_in_edu_view))

        # 2. 育成完赛触发 edu_settled
        evs_end1 = mirror._feed_line(
            "[12-13 19:10:00] [NETWORK] request_call:    education.cs_end_education {}\n",
            record_events=True,
        )
        evs_end2 = mirror._feed_line(
            "[12-13 19:10:01] [NETWORK] dispatch:    education.sc_education_result { new_rank = 10500 }\n",
            record_events=True,
        )
        self.assertTrue(any(e.get("kind") == "edu_settled" for e in evs_end1))
        self.assertTrue(any(e.get("kind") == "edu_settled" for e in evs_end2))
        self.assertTrue(mirror.run_ended)

        # 3. 局外战斗（圣山 / 竞技场 / 小组杯赛 / 通用局外结算）准确触发 battle_settled
        cases = [
            (
                "[12-13 19:12:00] [NETWORK] dispatch:    match_mirror.sc_point_challenge_match_result { ok = true }\n",
                "holy_mountain",
            ),
            (
                "[12-13 19:14:00] [NETWORK] dispatch:    pvp.cs_challenge_pvp { ok = true }\n",
                "arena",
            ),
            (
                "[12-13 19:16:00] [NETWORK] dispatch:    group_pvp.cs_group_pvp_match { ok = true }\n",
                "group_pvp",
            ),
            (
                "[12-13 19:18:00] [NETWORK] dispatch:    match.sc_match_result { ok = true }\n",
                "pvp",
            ),
            (
                "[12-13 19:18:01] [UIManager] OpenUIView ui.view.match.result.match_result_main_view\n",
                "pvp",
            ),
        ]
        for line, expected_mode in cases:
            evs = mirror._feed_line(line, record_events=True)
            hit = [e for e in evs if e.get("kind") == "battle_settled"]
            self.assertEqual(len(hit), 1, f"line should trigger battle_settled: {line}")
            self.assertEqual(hit[0].get("mode"), expected_mode)

    def test_live_monitor_auto_sync_debounce_and_followup(self):
        import time

        log_fp = os.path.join(self.logs_dir, "12_13___19_30_00___log.txt")
        with open(log_fp, "w", encoding="utf-8") as f:
            f.write("[12-13 19:30:00] [SceneMgr] EnterLobby\n")

        mon = ds.LiveMonitor(
            self.engine,
            auto_sync_enabled=True,
            auto_sync_debounce_sec=0.08,
            battle_followup_delay_sec=0.12,
            watch_interval_sec=0.05,
        )
        mon.set_log_dir(self.logs_dir)
        try:
            edu_calls: list[dict] = []
            battle_calls: list[dict] = []

            def _fake_sync_runs(**kwargs):
                edu_calls.append(kwargs)
                self.engine._record_sync_revision(
                    runs=True,
                    pools=True,
                    event={"kind": "edu", "label": "自动同步 +1 局育成", "ts": "19:30:05", "new_runs": 1, "new_battles": 0},
                )
                return {"ok": True, "new_runs": 1, "runs_changed": True}

            def _fake_sync_battles(**kwargs):
                battle_calls.append(kwargs)
                # 首次模拟 JSON 尚未落盘，第二次二段补查成功命中
                if len(battle_calls) == 1:
                    return {"ok": True, "changed": False, "new_battles": 0, "parsed_files": 0}
                self.engine._record_sync_revision(
                    battles=True,
                    event={"kind": "battle", "label": "自动同步 +1 场战报", "ts": "19:30:06", "new_runs": 0, "new_battles": 1},
                )
                return {"ok": True, "changed": True, "new_battles": 1, "parsed_files": 1}

            with (
                mock.patch.object(self.engine, "sync_runs_incremental", side_effect=_fake_sync_runs),
                mock.patch.object(self.engine, "sync_battles_incremental", side_effect=_fake_sync_battles),
            ):
                # 冷挂载旧内容不应误触任何同步
                snap0 = mon.get_snapshot()
                self.assertIn("sync_meta", snap0)
                time.sleep(0.15)
                self.assertEqual(len(edu_calls), 0)
                self.assertEqual(len(battle_calls), 0)

                # 1. 连续写入育成完赛双信号 -> 防抖合并成 1 次 sync_runs_incremental
                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write("[12-13 19:31:00] [NETWORK] request_call:    education.cs_end_education {}\n")
                    f.write("[12-13 19:31:01] [NETWORK] dispatch:    education.sc_education_result { new_rank = 10200 }\n")
                mon.get_snapshot()
                time.sleep(0.22)
                self.assertEqual(len(edu_calls), 1)
                self.assertEqual(self.engine.get_sync_meta()["runs_rev"], 1)

                # 2. 连续写入竞技场结算双信号 -> 防抖合并后主扫 1 次(未落盘) + 自动二段补查 1 次(命中)
                with open(log_fp, "a", encoding="utf-8") as f:
                    f.write("[12-13 19:32:00] [NETWORK] dispatch:    pvp.cs_challenge_pvp { ok = true }\n")
                    f.write("[12-13 19:32:01] [NETWORK] dispatch:    match.sc_match_result { ok = true }\n")
                mon.get_snapshot()
                time.sleep(0.40)
                self.assertEqual(len(battle_calls), 2)
                meta_after = mon.get_snapshot()["sync_meta"]
                self.assertEqual(meta_after["battles_rev"], 1)
                self.assertEqual(meta_after["last_event"]["label"], "自动同步 +1 场战报")
                self.assertIn("pools_mtime", meta_after)
                self.assertIsInstance(meta_after["pools_mtime"], (int, float))
        finally:
            mon.close()

    def _setup_feedback_fixture(self) -> tuple[str, str, dict]:
        launcher_ui_path = os.path.join(self.cfg_dir, "launcher_ui.json")
        with open(launcher_ui_path, "w", encoding="utf-8") as f:
            json.dump({"theme_mode": "dark", "feedback_reporter_note": "球馆老友", "feedback_submit_count": 2}, f)
        log_fp = os.path.join(self.logs_dir, "12_24___18_00_00___log.txt")
        with open(log_fp, "w", encoding="utf-8") as f:
            f.write(
                "[12-24 18:00:01]:[INFO] request_call:    education.cs_start_education { initactor_cfg_id = 1002 }\n"
                "[12-24 18:00:02]:[INFO][EDU_MODEL] chapter_cfg_id = 6, experience_round = 12\n"
            )
        fake_meta = {
            "app_name": "HoopCoach",
            "version": "v0.28.0",
            "github_repo": "EjuneG/HoopCoach",
            "feedback_worker_url": "https://api.614614614.xyz",
            "feedback_app_key": "test-key",
            "discord_url": "https://discord.gg/h7N4PQKfF8",
        }
        return launcher_ui_path, log_fp, fake_meta

    def test_feedback_meta_and_validation_guards(self):
        """验证 GET /api/feedback/meta 完整元数据与 POST /api/feedback 的 400/403/413 防护。"""
        import issue_reporter as ir
        import platform_compat as pc

        _, _, fake_meta = self._setup_feedback_fixture()
        with (
            mock.patch.object(pc, "BASE_DIR", self.base_dir),
            mock.patch.object(pc, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(ir, "load_app_meta", return_value=fake_meta),
        ):
            st_meta, _, raw_meta = _raw_http_request(self.port, "GET", "/api/feedback/meta")
            self.assertEqual(st_meta, 200)
            meta_body = json.loads(raw_meta.decode("utf-8"))
            self.assertTrue(meta_body["ok"])
            self.assertEqual(meta_body["version"], "v0.28.0")
            self.assertTrue(meta_body["worker_enabled"])
            self.assertEqual(meta_body["github_repo"], "EjuneG/HoopCoach")
            self.assertEqual(meta_body["discord_url"], "https://discord.gg/h7N4PQKfF8")
            self.assertEqual(meta_body["saved_reporter_note"], "球馆老友")
            self.assertEqual(meta_body["submit_count"], 2)
            self.assertGreaterEqual(len(meta_body["categories"]), 5)
            self.assertEqual(meta_body["categories"][0]["key"], "new_season")
            self.assertEqual(meta_body["live_summary"]["status"], "running_edu")
            self.assertEqual(meta_body["live_summary"]["round"], 12)
            self.assertEqual(meta_body["live_summary"]["exp_round"], 20)

            st_empty, _, raw_empty = _raw_http_request(
                self.port, "POST", "/api/feedback", json.dumps({"category": "new_season", "title": "", "description": "   "})
            )
            self.assertEqual(st_empty, 400)
            self.assertFalse(json.loads(raw_empty.decode("utf-8"))["ok"])

            st_csrf, _, _ = _raw_http_request(
                self.port,
                "POST",
                "/api/feedback",
                json.dumps({"category": "new_season", "description": "测试"}),
                headers={"Origin": "https://evil.example.com"},
            )
            self.assertEqual(st_csrf, 403)

            st_big, _, _ = _raw_http_request(
                self.port,
                "POST",
                "/api/feedback",
                json.dumps({"category": "new_season", "description": "x" * (520 * 1024)}),
            )
            self.assertEqual(st_big, 413)

    def test_feedback_submit_with_screenshot_and_ui_persistence(self):
        """验证正常免登直投、空标题兜底、截图规范压缩以及 launcher_ui.json 增量更新。"""
        import base64
        from PIL import Image
        import issue_reporter as ir
        import platform_compat as pc

        launcher_ui_path, log_fp, fake_meta = self._setup_feedback_fixture()
        img_buf = io.BytesIO()
        Image.new("RGBA", (1400, 780), (42, 98, 210, 255)).save(img_buf, format="PNG")
        data_url_png = "data:image/png;base64," + base64.b64encode(img_buf.getvalue()).decode("ascii")
        captured_calls: list[dict] = []

        def _fake_submit(worker_url, category_key, title, description, **kwargs):
            captured_calls.append({"worker_url": worker_url, "category_key": category_key, "title": title, "description": description, **kwargs})
            return True, {
                "ok": True,
                "issue_number": 99,
                "issue_url": "https://github.com/EjuneG/HoopCoach/issues/99",
                "image_url": "https://api.614614614.xyz/api/feedback-img/abcdef0123456789abcdef0123456789.jpg",
            }

        with (
            mock.patch.object(pc, "BASE_DIR", self.base_dir),
            mock.patch.object(pc, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(ir, "load_app_meta", return_value=fake_meta),
            mock.patch.object(ir, "submit_feedback_via_worker", side_effect=_fake_submit),
        ):
            st_ok, _, raw_ok = _raw_http_request(
                self.port,
                "POST",
                "/api/feedback",
                json.dumps(
                    {
                        "category": "new_season",
                        "title": "",
                        "description": "雪原第3周建筑升级角标位置偏了一点\n顺手附上截图",
                        "reporter_note": "雪原小队长",
                        "include_diag": True,
                        "dashboard_view": "runs",
                        "screenshot_b64": data_url_png,
                        "screenshot_mime": "image/png",
                    }
                ),
            )

        self.assertEqual(st_ok, 200)
        res_ok = json.loads(raw_ok.decode("utf-8"))
        self.assertTrue(res_ok["ok"])
        self.assertEqual(res_ok["issue_number"], 99)
        self.assertEqual(res_ok["submit_count"], 3)
        self.assertFalse(res_ok["deduplicated"])
        self.assertIn("/api/feedback-img/", res_ok["image_url"])

        self.assertEqual(len(captured_calls), 1)
        call = captured_calls[0]
        self.assertEqual(call["source"], "dashboard")
        self.assertEqual(call["category_key"], "new_season")
        self.assertTrue(call["title"].startswith("雪原第3周建筑升级角标"))
        self.assertEqual(call["diag_info"]["active_view_mode"], "dashboard:runs")
        self.assertEqual(call["state_snapshot"]["dashboard_context"]["dashboard_view"], "runs")
        self.assertEqual(call["state_snapshot"]["dashboard_context"]["runs_count"], 1)
        self.assertEqual(call["log_path"], log_fp)
        self.assertEqual(call["screenshot_mime"], "image/jpeg")
        decoded_shot = base64.b64decode(call["screenshot_b64"])
        self.assertTrue(decoded_shot.startswith(b"\xff\xd8\xff"))
        self.assertLessEqual(len(decoded_shot), 180_000)

        with open(launcher_ui_path, "r", encoding="utf-8") as f:
            saved_ui = json.load(f)
        self.assertEqual(saved_ui["theme_mode"], "dark")
        self.assertEqual(saved_ui["feedback_reporter_note"], "雪原小队长")
        self.assertEqual(saved_ui["feedback_submit_count"], 3)

    def test_feedback_dedup_and_worker_failure_fallback(self):
        """验证去重透传不重复计数，以及 Worker 失败/异常降级 502 与 GitHub 预填兜底链接。"""
        import issue_reporter as ir
        import platform_compat as pc

        _, _, fake_meta = self._setup_feedback_fixture()
        with (
            mock.patch.object(pc, "BASE_DIR", self.base_dir),
            mock.patch.object(pc, "CONFIG_DIR", self.cfg_dir),
            mock.patch.object(ir, "load_app_meta", return_value=fake_meta),
        ):
            with mock.patch.object(
                ir,
                "submit_feedback_via_worker",
                return_value=(
                    True,
                    {"ok": True, "issue_number": 99, "issue_url": "https://github.com/EjuneG/HoopCoach/issues/99", "deduplicated": True},
                ),
            ):
                st_dup, _, raw_dup = _raw_http_request(
                    self.port, "POST", "/api/feedback", json.dumps({"category": "new_season", "description": "同款连点反馈"})
                )
            self.assertEqual(st_dup, 200)
            res_dup = json.loads(raw_dup.decode("utf-8"))
            self.assertTrue(res_dup["ok"])
            self.assertTrue(res_dup["deduplicated"])
            self.assertEqual(res_dup["submit_count"], 2)

            cases = [
                ("upstream", mock.patch.object(ir, "submit_feedback_via_worker", return_value=(False, {"error": "上游暂时超时"})), "advice", "第12训推荐有点奇怪", "上游暂时超时"),
                ("exception", mock.patch.object(ir, "submit_feedback_via_worker", side_effect=RuntimeError("unexpected boom")), "feature", "希望增加夜间柔和配色", "unexpected boom"),
            ]
            for label, patcher, cat, desc, expected_err in cases:
                with self.subTest(case=label), patcher:
                    st_err, _, raw_err = _raw_http_request(
                        self.port, "POST", "/api/feedback", json.dumps({"category": cat, "description": desc})
                    )
                    self.assertEqual(st_err, 502)
                    res_err = json.loads(raw_err.decode("utf-8"))
                    self.assertFalse(res_err["ok"])
                    self.assertIn(expected_err, res_err["error"])
                    self.assertTrue(res_err.get("fallback_github_url", "").startswith("https://github.com/EjuneG/HoopCoach/issues/new?"))

    def test_blizzard_and_legacy_ch5_runs_api_passthrough(self):
        """验证雪原大师/普通对局在 /api/overview 与 /api/run/<id> 完整透传，且老东部 ch5 零污染向后兼容。"""
        def _make_run(run_id: str, seq_no: int, rank: int, lineup: str = "远野", **extra) -> dict:
            return {
                "run_id": run_id,
                "seq_no": seq_no,
                "final_rank": rank,
                "lineup": lineup,
                "log": f"{run_id[:-3]}___log.txt",
                "final_stats": extra.pop("final_stats", {"101": 1100}),
                **extra,
            }

        ch6_extra = {
            "chapter_cfg_id": 6,
            "season_id": 2,
            "final_stats": {"101": 1300, "102": 1250},
            "final_temperature": -18,
            "final_temperature_tier": "severe_cold",
            "building_levels": {"1": 7, "2": 8, "3": 6, "4": 8},
            "building_levels_by_mat": {"21": 8, "22": 6, "23": 8},
            "building_total_level": 7,
            "building_milestone_rounds": {"court": {"3": 10, "6": 24}, "diner": {"3": 12, "6": 30}, "camp": {"3": 9, "6": 22}},
            "has_lamp": True,
            "lamp_trammel": 100,
            "lamp_awake_level": 3,
            "lamp_break_level": 4,
            "lamp_max_turn": 14,
            "lamp_max_round": 21,
            "witch_burst_triggered": True,
            "normal_store_buy_cnt": 7,
            "blizzard_events": [
                {"index": 1, "blizzard_id": 1, "exp_round": 8, "result": 1, "result_label": "成功", "temp_before": -5, "change_temperature": 3, "temp_after": -2},
                {"index": 2, "blizzard_id": 2, "exp_round": 21, "result": 2, "result_label": "大成功", "temp_before": -14, "change_temperature": 6, "temp_after": -8},
                {"index": 3, "blizzard_id": 3, "exp_round": 36, "result": 1, "result_label": "成功", "temp_before": -22, "change_temperature": 4, "temp_after": -18},
            ],
            "blizzard_pass_count": 3,
            "blizzard_great_count": 1,
            "blizzard_fail_count": 0,
            "blizzard_total_count": 3,
            "note_cold_resist_stars": [2, 3],
            "note_cold_resist_carry_stars": 5,
            "note_cold_resist_carry_count": 2,
            "note_cold_resist_trigger_stars": 3,
            "note_cold_resist_trigger_count": 1,
            "note_cold_resist_settle_count": 3,
            "note_cold_resist_skill_level": 4,
            "note_extra_scenario_carry_stars": 2,
            "note_extra_scenario_trigger_stars": 1,
            "note_extra_scenario_trigger_count": 1,
        }
        runs_payload = [
            _make_run("12_01___10_00_00_r1", 1, 10200, "远野+闪堂", final_stats={"101": 1200, "102": 1150}),
            _make_run("12_24___18_36_12_r1", 2, 9845, "希雅+远野", **ch6_extra),
            _make_run("12_24___14_58_09_r1", 3, 8515, chapter_cfg_id=7, mode_label="雪原普通·测"),
            _make_run("12_24___20_00_00_r1", 4, 9100, final_stats={"101": 1180}),
        ]
        archives = {
            "12_01___10_00_00_r1": {"run_id": "12_01___10_00_00_r1", "final_stats": {"101": 1200}},
            "12_24___18_36_12_r1": {
                "run_id": "12_24___18_36_12_r1",
                "chapter_cfg_id": 6,
                "season_id": 2,
                "final_stats": {"101": 1300, "102": 1250},
                "building_upgrade_events": [{"exp_round": 9, "temperature": -6, "build_id": 4, "role": "camp", "label": "营舍", "build_level": 3}],
                "note_cold_resist_stars": [2, 3],
                "note_cold_resist_carry_stars": 5,
                "note_cold_resist_carry_count": 2,
                "note_cold_resist_trigger_stars": 3,
                "note_cold_resist_trigger_count": 1,
                "note_cold_resist_settle_count": 3,
                "note_cold_resist_skill_level": 4,
                "note_cold_resist_events": [{"exp_round": 12, "entry_id": 320, "stars": 3}],
                "note_extra_scenario_carry_stars": 2,
                "note_extra_scenario_trigger_stars": 1,
                "note_extra_scenario_trigger_count": 1,
                "note_extra_scenario_events": [{"exp_round": 18, "entry_id": 321, "stars": 1}],
            },
            "12_24___14_58_09_r1": {"run_id": "12_24___14_58_09_r1", "chapter_cfg_id": 7, "final_stats": {"101": 1100}},
            "12_24___20_00_00_r1": {
                "run_id": "12_24___20_00_00_r1",
                "chapter_cfg_id": 6,
                "final_stats": {"101": 1180},
                "blizzard_events": [{"index": 1, "blizzard_id": 1, "exp_round": 8, "result": 1}],
            },
        }
        with open(self.detailed_runs_path, "w", encoding="utf-8") as f:
            json.dump(runs_payload, f, ensure_ascii=False)
        for rid, doc in archives.items():
            with open(os.path.join(self.archive_dir, f"{rid}.json"), "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False)
        self.engine.invalidate_caches()

        # 1. GET /api/overview
        st_ov, _, raw_ov = _raw_http_request(self.port, "GET", "/api/overview")
        self.assertEqual(st_ov, 200)
        ov_runs = {r["run_id"]: r for r in json.loads(raw_ov.decode("utf-8"))["runs"]}

        with self.subTest(overview="ch5_legacy_clean"):
            ov_ch5 = ov_runs["12_01___10_00_00_r1"]
            self.assertEqual((ov_ch5["chapter_cfg_id"], ov_ch5["season_id"], ov_ch5["is_blizzard"], ov_ch5["mode_label"]), (5, 1, False, "东部"))
            for k in ("final_temperature", "building_levels", "blizzard_events", "lamp_max_turn", "note_cold_resist_stars", "note_extra_scenario_carry_stars"):
                self.assertNotIn(k, ov_ch5)

        with self.subTest(overview="ch6_blizzard_full"):
            ov_ch6 = ov_runs["12_24___18_36_12_r1"]
            self.assertEqual((ov_ch6["chapter_cfg_id"], ov_ch6["season_id"], ov_ch6["is_blizzard"], ov_ch6["mode_label"]), (6, 2, True, "雪原大师"))
            for k, expected in ch6_extra.items():
                if k in ("chapter_cfg_id", "season_id", "final_stats"):
                    continue
                self.assertEqual(ov_ch6[k], expected, f"overview ch6 字段不一致: {k}")

        with self.subTest(overview="ch7_defaults"):
            ov_ch7 = ov_runs["12_24___14_58_09_r1"]
            self.assertEqual((ov_ch7["chapter_cfg_id"], ov_ch7["season_id"], ov_ch7["is_blizzard"], ov_ch7["mode_label"]), (7, 2, True, "雪原普通·测"))
            self.assertEqual((ov_ch7["blizzard_events"], ov_ch7["blizzard_total_count"], ov_ch7["building_levels"], ov_ch7["building_milestone_rounds"]), ([], 0, {}, {}))
            for k in ("final_temperature", "lamp_max_turn", "lamp_max_round"):
                self.assertIsNone(ov_ch7[k])

        # 2. GET /api/run/<id>
        detail_cases = [
            ("12_24___18_36_12_r1", (6, 2, True, "雪原大师")),
            ("12_01___10_00_00_r1", (5, 1, False, "东部")),
            ("12_24___14_58_09_r1", (7, 2, True, "雪原普通·测")),
            ("12_24___20_00_00_r1", (6, 2, True, "雪原大师")),
        ]
        for rid, expected_meta in detail_cases:
            with self.subTest(detail=rid):
                st_d, _, raw_d = _raw_http_request(self.port, "GET", f"/api/run/{rid}")
                self.assertEqual(st_d, 200)
                det = json.loads(raw_d.decode("utf-8"))
                self.assertEqual((det["chapter_cfg_id"], det["season_id"], det["is_blizzard"], det["mode_label"]), expected_meta)
                if rid == "12_24___18_36_12_r1":
                    self.assertEqual((det["building_total_level"], det["blizzard_pass_count"], det["lamp_max_turn"], det["lamp_max_round"]), (7, 3, 14, 21))
                    self.assertEqual(len(det["building_upgrade_events"]), 1)
                    self.assertEqual(det["building_upgrade_events"][0]["role"], "camp")
                    self.assertEqual((len(det["note_cold_resist_events"]), len(det["note_extra_scenario_events"])), (1, 1))
                    self.assertTrue(det.get("lamp_icon", "").startswith("/assets/equips/11010_"))
                elif rid == "12_01___10_00_00_r1":
                    for k in ("building_upgrade_events", "blizzard_events", "note_cold_resist_events", "note_extra_scenario_events", "lamp_icon"):
                        self.assertNotIn(k, det)
                elif rid == "12_24___14_58_09_r1":
                    self.assertEqual(det["building_upgrade_events"], [])
                elif rid == "12_24___20_00_00_r1":
                    self.assertEqual(det["blizzard_total_count"], 1)

    def test_run_detail_unmaxed_lamp_still_exposes_lamp_icon(self):
        """雪原局携带薪火之灯(11010)但未满熟（不在 equip_max_turns 中）时，复盘详情仍应返回 lamp_icon，避免前端回退旧 SVG。"""
        runs_payload = [
            {
                "run_id": "12_26___16_58_00_r1",
                "seq_no": 1,
                "final_rank": 10560,
                "lineup": "希雅+望月",
                "log": "12_26___16_58_00___log.txt",
                "final_stats": {"101": 1392, "102": 2671},
                "chapter_cfg_id": 6,
                "season_id": 2,
                "has_lamp": True,
                "lamp_trammel": 93,
                "equip_max_turns": {"12002": 7, "13002": 9},
            },
        ]
        with open(self.detailed_runs_path, "w", encoding="utf-8") as f:
            json.dump(runs_payload, f, ensure_ascii=False)
        self.engine.invalidate_caches()

        st_d, _, raw_d = _raw_http_request(self.port, "GET", "/api/run/12_26___16_58_00_r1")
        self.assertEqual(st_d, 200)
        det = json.loads(raw_d.decode("utf-8"))
        self.assertNotIn("11010", det.get("equip_max_named") or {})
        self.assertTrue(det.get("lamp_icon", "").startswith("/assets/equips/11010_"))

    def test_run_detail_direct_path_lru_cache_and_invalidation(self):
        """验证单局复盘 O(1) 直达路径绕开全目录扫盘、LRU 字节缓存命中、文件变更自动失效与旧命名回退。"""
        runs_payload = [
            {
                "seq_no": 1,
                "run_id": "12_24___21_00_00_r1",
                "log": "12_24___21_00_00___log.txt",
                "final_rank": 9600,
                "lineup": "主力:克里斯",
                "final_stats": {"101": 1500},
                "prop_max": {"101": 1600},
            },
            {
                "seq_no": 2,
                "run_id": "legacy_run_alias",
                "log": "11_01___10_00_00___log.txt",
                "final_rank": 8800,
                "lineup": "主力:克里斯",
                "final_stats": {"101": 1400},
                "prop_max": {"101": 1600},
            },
        ]
        with open(self.detailed_runs_path, "w", encoding="utf-8") as f:
            json.dump(runs_payload, f, ensure_ascii=False)

        direct_fp = os.path.join(self.archive_dir, "12_24___21_00_00_r1.json")
        with open(direct_fp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "run_id": "12_24___21_00_00_r1",
                    "final_stats": {"101": 1500},
                    "prop_max": {"101": 1600},
                    "story_choices": [{"ev_id": 1, "ev_name": "测试事件A", "chosen_branch": 1}],
                },
                f,
                ensure_ascii=False,
            )

        legacy_fp = os.path.join(self.archive_dir, "old_custom_name.json")
        with open(legacy_fp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "run_id": "legacy_run_alias",
                    "final_stats": {"101": 1400},
                    "prop_max": {"101": 1600},
                    "story_choices": [{"ev_id": 2, "ev_name": "旧归档事件", "chosen_branch": 2}],
                },
                f,
                ensure_ascii=False,
            )
        self.engine.invalidate_caches()

        # 1. 标准命名单局 O(1) 直达，严禁触发全目录 _get_archive_index 扫描
        with mock.patch.object(
            self.engine,
            "_get_archive_index",
            side_effect=AssertionError("standard <run_id>.json should bypass _get_archive_index"),
        ):
            st1, _, raw1 = _raw_http_request(self.port, "GET", "/api/run/12_24___21_00_00_r1")
            self.assertEqual(st1, 200)
            det1 = json.loads(raw1.decode("utf-8"))
            self.assertTrue(det1["has_archive"])
            self.assertEqual(det1["story_choices"][0]["ev_name"], "测试事件A")

            # 2. 二次读取命中进程内字节缓存，零磁盘 JSON 反序列化
            with mock.patch.object(
                ds,
                "_safe_read_json",
                side_effect=AssertionError("cached run detail should not re-read json from disk"),
            ):
                st2, _, raw2 = _raw_http_request(self.port, "GET", "/api/run/12_24___21_00_00_r1")
                self.assertEqual(st2, 200)
                self.assertEqual(raw2, raw1)

        # 3. 归档文件在磁盘上更新后，指纹自动失效并读到最新内容
        with open(direct_fp, "w", encoding="utf-8") as f:
            json.dump(
                {
                    "run_id": "12_24___21_00_00_r1",
                    "final_stats": {"101": 1555},
                    "prop_max": {"101": 1600},
                    "story_choices": [
                        {"ev_id": 1, "ev_name": "测试事件A", "chosen_branch": 1},
                        {"ev_id": 3, "ev_name": "新事件B", "chosen_branch": 2},
                    ],
                },
                f,
                ensure_ascii=False,
            )
        st3, _, raw3 = _raw_http_request(self.port, "GET", "/api/run/12_24___21_00_00_r1")
        self.assertEqual(st3, 200)
        det3 = json.loads(raw3.decode("utf-8"))
        self.assertEqual(det3["final_stats"]["101"], 1555)
        self.assertEqual(len(det3["story_choices"]), 2)

        # 4. 非标准旧命名归档仍可回退增量目录索引正常命中
        st4, _, raw4 = _raw_http_request(self.port, "GET", "/api/run/legacy_run_alias")
        self.assertEqual(st4, 200)
        det4 = json.loads(raw4.decode("utf-8"))
        self.assertTrue(det4["has_archive"])
        self.assertEqual(det4["story_choices"][0]["ev_name"], "旧归档事件")

    def test_sync_runs_incremental_no_noop_rev_bump_and_cache_preservation(self):
        """验证活跃日志仅追加导致 scanned_logs 变更（零实质业务改动）时，不空刷 pools_rev、不清空复盘与相性缓存。"""
        runs_payload = [
            {
                "seq_no": 1,
                "run_id": "12_24___22_00_00_r1",
                "log": "12_24___22_00_00___log.txt",
                "final_rank": 9200,
                "lineup": "主力:克里斯",
                "final_stats": {"101": 1400},
                "prop_max": {"101": 1600},
            }
        ]
        equip_pool_path = os.path.join(self.data_dir, "equip_pool.json")
        with open(self.detailed_runs_path, "w", encoding="utf-8") as f:
            json.dump(runs_payload, f, ensure_ascii=False)
        with open(os.path.join(self.archive_dir, "12_24___22_00_00_r1.json"), "w", encoding="utf-8") as f:
            json.dump({"run_id": "12_24___22_00_00_r1", "final_stats": {"101": 1400}}, f, ensure_ascii=False)

        note_pool_base = {
            "owned_actors": [1002],
            "own_notes": {},
            "borrowed_notes": {},
            "scanned_logs": {"active.txt": {"mtime": 1.0, "size": 100}},
        }
        equip_pool_base = {
            "schema_version": 2,
            "owned_cards": {},
            "borrowed_cards": {},
            "scanned_logs": {"active.txt": {"mtime": 1.0, "size": 100}},
        }
        with open(self.note_pool_path, "w", encoding="utf-8") as f:
            json.dump(note_pool_base, f, ensure_ascii=False)
        with open(equip_pool_path, "w", encoding="utf-8") as f:
            json.dump(equip_pool_base, f, ensure_ascii=False)

        # 预热单局复盘缓存，并放置静态快照避免触发首次缺失导出
        self.engine.invalidate_caches()
        self.assertIsNotNone(self.engine.get_run_detail_json_bytes("12_24___22_00_00_r1"))
        self.assertIn("12_24___22_00_00_r1", self.engine._run_detail_cache)
        snap_dir = os.path.join(self.base_dir, "dashboard", "data")
        os.makedirs(snap_dir, exist_ok=True)
        with open(os.path.join(snap_dir, "snapshot.js"), "w", encoding="utf-8") as f:
            f.write("window.LQSN_DASHBOARD_SNAPSHOT={};")

        def _fake_note_noop(*args, **kwargs):
            updated = dict(note_pool_base, scanned_logs={"active.txt": {"mtime": 2.0, "size": 200}})
            with open(self.note_pool_path, "w", encoding="utf-8") as nf:
                json.dump(updated, nf, ensure_ascii=False)
            return updated

        def _fake_equip_noop(*args, **kwargs):
            updated = dict(equip_pool_base, scanned_logs={"active.txt": {"mtime": 2.0, "size": 200}})
            with open(equip_pool_path, "w", encoding="utf-8") as ef:
                json.dump(updated, ef, ensure_ascii=False)
            return updated

        import analyzer as _az

        with (
            mock.patch.object(ds, "EQUIP_POOL_FILE", equip_pool_path),
            mock.patch.object(ds, "DASHBOARD_DATA_DIR", snap_dir),
            mock.patch.object(_az, "extract_all_runs", return_value=runs_payload),
            mock.patch.object(ds.note_advisor, "sync_note_and_actor_pool", side_effect=_fake_note_noop),
            mock.patch.object(ds.equipment_advisor, "sync_equip_pool", side_effect=_fake_equip_noop),
            mock.patch.object(ds, "export_static_snapshot") as mock_snap,
        ):
            res0 = self.engine.sync_runs_incremental(docs_dir=self.base_dir, log_dir=self.logs_dir, async_snapshot=False)
            self.assertTrue(res0["ok"])
            self.assertFalse(res0["runs_changed"])
            self.assertFalse(res0["sync"]["changed"])
            meta0 = self.engine.get_sync_meta()
            self.assertEqual(meta0["runs_rev"], 0)
            self.assertEqual(meta0["pools_rev"], 0)
            self.assertIn("12_24___22_00_00_r1", self.engine._run_detail_cache)
            mock_snap.assert_not_called()

            # 真实新增角色时，pools_rev 正常推进并触发快照刷新
            def _fake_note_real_change(*args, **kwargs):
                updated = dict(note_pool_base, owned_actors=[1002, 1005])
                with open(self.note_pool_path, "w", encoding="utf-8") as nf:
                    json.dump(updated, nf, ensure_ascii=False)
                return updated

            with mock.patch.object(ds.note_advisor, "sync_note_and_actor_pool", side_effect=_fake_note_real_change):
                res1 = self.engine.sync_runs_incremental(docs_dir=self.base_dir, log_dir=self.logs_dir, async_snapshot=False)
                self.assertTrue(res1["sync"]["changed"])
                self.assertEqual(self.engine.get_sync_meta()["pools_rev"], 1)
                mock_snap.assert_called_once()

    def test_live_api_nested_equip_db_returns_chinese_names_and_lamp_icon(self):
        """回归测试：equip_db 为 nested equipments 结构时，GET /api/live 必须返回中文器材名与薪火之灯图标。"""
        log_path = os.path.join(self.logs_dir, "12_27___20_10_00___log.txt")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(
                "[12-27 20:10:01]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {initactor_cfg_id = 1007}\n"
                "[12-27 20:10:02]:[INFO][EDU_MODEL] 更新育成数据    {\n"
                "  chapter_cfg_id = 6,\n"
                "  experience_round = 12,\n"
                "  left_round = 2,\n"
                "  round_type = 1,\n"
                "  ps = 90,\n"
                "  initactor = {\n"
                "    cfg_id = 1007,\n"
                "    rank = 8800\n"
                "  },\n"
                "  supactor_dict = {\n"
                "    [1] = { card_id = 9001, cfg_id = 15002, trammel = 85 },\n"
                "    [2] = { card_id = 9002, cfg_id = 11010, trammel = 100 }\n"
                "  }\n"
                "}\n"
            )

        nested_equip_db = {
            "equipments": {
                "15002": {"id": 15002, "name": "经典录像带", "icon_file": "15002_经典录像带.png"},
                "11010": {"id": 11010, "name": "薪火之灯", "icon_file": "11010_薪火之灯.png"},
            }
        }
        fake_procs = {"game_running": True, "driver_running": False, "hud_running": True}
        with isolated_dashboard_server(
            prefix="hc_live_eq_",
            monitor_factory=lambda eng, _env: ds.LiveMonitor(eng),
            server_class=http.server.ThreadingHTTPServer,
        ) as live_srv:
            mon = live_srv.monitor
            mon.set_log_dir(self.logs_dir)
            try:
                with (
                    mock.patch.object(live_srv.engine, "equip_db", nested_equip_db),
                    mock.patch.object(
                        live_srv.engine,
                        "equip_icon_map",
                        {15002: "15002_经典录像带.png", 11010: "11010_薪火之灯.png"},
                    ),
                    mock.patch.object(mon, "_detect_processes", return_value=fake_procs),
                ):
                    st_live, _, raw_live = _raw_http_request(live_srv.port, "GET", "/api/live")
                    self.assertEqual(st_live, 200)
                    snap = json.loads(raw_live.decode("utf-8"))
                    self.assertTrue(snap["ok"])
                    self.assertEqual(snap["status"], "running_edu")
                    equips_by_id = {int(x["cfg_id"]): x for x in (snap["edu"]["equips"] or [])}
                    self.assertIn(15002, equips_by_id)
                    self.assertEqual(equips_by_id[15002]["name"], "经典录像带")
                    self.assertNotIn("器材#", equips_by_id[15002]["name"])
                    self.assertIn(11010, equips_by_id)
                    self.assertEqual(equips_by_id[11010]["name"], "薪火之灯")
                    self.assertTrue(snap["edu"]["lamp_icon"].startswith("/assets/equips/11010_"))
            finally:
                mon.close()

    def test_live_api_states_skills_and_shop_gasha_payload(self):
        """回归测试：/api/live 实时透出过滤后的生效状态、按品质排序的已获技能与商店/扭蛋速览。"""
        # 1) 状态过滤、雪原中文补译、极性纠偏与排序
        fake_st = {
            "active_states": {
                2, 201, 207, 280, 290, 305, 385,
                9910205, 9903300,
                9306800, 9306802, 9306700, 99034, 99036, 8888888,
                99033, 99013, 9307101,
            },
            "state_rounds": {2: 2, 201: -1, 207: 5, 280: 3, 290: 1, 9306800: 997, 9306802: 997, 99033: -1},
            "learned_skills": {200101, 1001001, 210432, 6300101, 6400102, 6800103, 7800101},
            "store_items": [
                {"id": 1001, "num": 2, "price": 60, "orig_price": 80, "frozen": True, "restock_effect_pct": 0},
            ],
            "gashapon_list": [
                {"idx": 0, "cfg_id": 82, "price": 120, "mates": 2, "trans_id_list": []},
            ],
            "gasha_refresh_cnt": 1,
            "gasha_refresh_price": 50,
            "gasha_group_refresh_cnt": 1,
        }
        states_out = ds._build_live_states(fake_st)
        state_ids = [s["state_id"] for s in states_out]
        # 内部系统态、强化树编码锚点与无中文文本的未知编码状态均应被隐藏
        for hidden_id in (305, 385, 9910205, 9903300, 9306800, 9306802, 9306700, 99034, 99036, 8888888):
            self.assertNotIn(hidden_id, state_ids)
        # 任何展示的状态不得退化为裸编码「状态#xxxx」
        for item in states_out:
            self.assertFalse(item["name"].startswith("状态#"), f"unexpected raw code state: {item}")
        # 病症 2（发烧）应排在最前面
        self.assertEqual(state_ids[0], 2)
        by_sid = {s["state_id"]: s for s in states_out}
        self.assertTrue(by_sid[2]["is_illness"])
        self.assertEqual(by_sid[201]["polarity"], "buff")
        self.assertTrue(bool(by_sid[280]["conflict_note"]))
        # 已实锤雪原状态应翻译为可读中文
        self.assertEqual(by_sid[99033]["name"], "物超所值！")
        self.assertEqual(by_sid[99013]["name"], "餐车 Lv.6 联动")
        self.assertEqual(by_sid[9307101]["name"], "薪火之灯·球场 Lv.6")

        # 2) 已获技能按品质（彩 > 金 > 白）排序，自动隐藏角色局外自带白天赋（6100101~7900103）并保留剧本白技
        skills_out = ds._build_live_skills(fake_st)
        self.assertEqual([sk["skill_id"] for sk in skills_out], [210432, 1001001, 200101])
        self.assertEqual(skills_out[0]["rarity"], "彩")
        self.assertEqual(skills_out[1]["rarity"], "金")
        self.assertEqual(skills_out[2]["rarity"], "白")

        # 3) 商店与扭蛋速览
        store_out, gasha_out = ds._build_live_shop_and_gasha(fake_st)
        self.assertEqual(len(store_out), 1)
        self.assertTrue(store_out[0]["frozen"])
        self.assertEqual(store_out[0]["orig_price"], 80)
        self.assertEqual(len(gasha_out["items"]), 1)
        self.assertIn("笔记", gasha_out["items"][0]["name"])
        self.assertEqual(gasha_out["refresh_price"], 50)

        # 4) 端到端 HTTP：/live.html 与 /index.html 悬浮窗入口均可访问，且 /api/live 含新字段
        log_path = os.path.join(self.logs_dir, "12_31___02_20_00___log.txt")
        with open(log_path, "w", encoding="utf-8") as f:
            f.write(
                "[12-31 02:20:01]:[INFO]    [NETWORK]    request_call:    education.cs_start_education    {initactor_cfg_id = 1007}\n"
                "[12-31 02:20:02]:[INFO][EDU_MODEL] 更新育成数据    {\n"
                "  chapter_cfg_id = 6,\n"
                "  experience_round = 10,\n"
                "  left_round = 4,\n"
                "  round_type = 1,\n"
                "  ps = 95,\n"
                "  initactor = {\n"
                "    cfg_id = 1007,\n"
                "    rank = 7500,\n"
                "    available_skills = { 210432, 200101 }\n"
                "  },\n"
                "  states = {\n"
                "    [1] = { operating_status = 1, round_num = 3, state_id = 280 },\n"
                "    [2] = { operating_status = 1, round_num = 2, state_id = 2 },\n"
                "    [3] = { operating_status = 1, round_num = -1, state_id = 9910205 }\n"
                "  }\n"
                "}\n"
            )

        with isolated_dashboard_server(
            prefix="hc_live_popout_",
            monitor_factory=lambda eng, _env: ds.LiveMonitor(eng),
            server_class=http.server.ThreadingHTTPServer,
        ) as live_srv:
            mon = live_srv.monitor
            mon.set_log_dir(self.logs_dir)
            try:
                st_html, _, raw_live_html = _raw_http_request(live_srv.port, "GET", "/live.html")
                self.assertEqual(st_html, 200)
                live_html_text = raw_live_html.decode("utf-8")
                self.assertIn('data-live-popout="1"', live_html_text)
                self.assertIn("js/live_standalone.js", live_html_text)

                st_idx, _, raw_idx = _raw_http_request(live_srv.port, "GET", "/index.html")
                self.assertEqual(st_idx, 200)
                idx_text = raw_idx.decode("utf-8")
                self.assertIn('id="btn-live-popout"', idx_text)
                self.assertIn('id="live-drawer-customize"', idx_text)

                fake_procs = {"game_running": True, "driver_running": False, "hud_running": True}
                with mock.patch.object(mon, "_detect_processes", return_value=fake_procs):
                    st_api, _, raw_api = _raw_http_request(live_srv.port, "GET", "/api/live")
                    self.assertEqual(st_api, 200)
                    snap = json.loads(raw_api.decode("utf-8"))
                    self.assertTrue(snap["ok"])
                    for key in ("active_states", "learned_skills", "store_items", "gashapon"):
                        self.assertIn(key, snap["edu"])
                    got_sids = [s["state_id"] for s in snap["edu"]["active_states"]]
                    self.assertEqual(got_sids, [2, 280])
                    got_skills = [sk["skill_id"] for sk in snap["edu"]["learned_skills"]]
                    self.assertEqual(got_skills, [210432, 200101])

                    # 5) 回归验证：train_top 的 ev / ps_cost / fail_rate / tags 必须对齐 score_training_turn 真实字段，不得归零
                    def _mk_cmd(idx: int, gains: dict[int, int], ps: int, fail_rate: int = 0) -> dict:
                        return {
                            "idx": idx,
                            "train_type": idx,
                            "gains": gains,
                            "before_bonus_gains": dict(gains),
                            "before_burst_gains": {},
                            "total_stat_gain": sum(gains.values()),
                            "mate_extra_gains": 0,
                            "sup_cards": [],
                            "clone_sup_cards": [],
                            "sup_count": 0,
                            "gold_count": 0,
                            "rainbow_count": 0,
                            "mate_ids": [],
                            "mate_count": 0,
                            "is_manager": False,
                            "fail_rate": fail_rate,
                            "ps": ps,
                            "pt": 10,
                            "preview_temperature": 0,
                            "currency_tbl": {},
                            "npc_currency_tbl": {},
                            "extra_train_player_type": 0,
                            "has_xiaodeng": False,
                        }

                    mon.tailer.last_train_cmds = [
                        _mk_cmd(1, {101: 22, 105: 9}, -20, 0),
                        _mk_cmd(2, {102: 34, 106: 12}, -22, 12),
                        _mk_cmd(3, {103: 18, 101: 7}, -18, 0),
                        _mk_cmd(4, {104: 18, 102: 7}, -18, 0),
                        _mk_cmd(5, {105: 18, 103: 7}, -18, 0),
                        _mk_cmd(6, {106: 15, 104: 6}, 4, 0),
                    ]
                    st_api2, _, raw_api2 = _raw_http_request(live_srv.port, "GET", "/api/live")
                    self.assertEqual(st_api2, 200)
                    snap2 = json.loads(raw_api2.decode("utf-8"))
                    top_list = snap2["edu"]["train_top"]
                    self.assertEqual(len(top_list), 3)
                    self.assertGreater(top_list[0]["ev"], 0.0)
                    self.assertNotEqual(top_list[0]["ps_cost"], 0)
                    top_by_idx = {t["idx"]: t for t in top_list}
                    if 2 in top_by_idx:
                        self.assertEqual(top_by_idx[2]["ps_cost"], -22)
                        self.assertEqual(top_by_idx[2]["fail_rate"], 12)
                    self.assertNotIn("(EV 0)", snap2["edu"]["next_action"])
            finally:
                mon.close()


if __name__ == "__main__":
    unittest.main()
