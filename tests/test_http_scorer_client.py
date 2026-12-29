"""
L3 本机 HTTP 评分接口（`kind: "http_scorer"` · `weekday` v1）全链路单元测试。

零外部依赖：使用标准库 `http.server.ThreadingHTTPServer` 绑定 `127.0.0.1:0` 与 `tempfile.TemporaryDirectory` 实测。
"""

import http.server
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import coach_catalogs as cc
import edu_log_parser as elp
import edu_state_machine as esm
import http_scorer_client as hsc
import hud_badges
import hud_controller_base
import issue_reporter
import live_coach as lc
import platform_compat as pc


def _make_blizzard_weekday_state(**overrides) -> dict:
    st = esm.make_initial_state()
    st.update({
        "chapter_cfg_id": 6,
        "exp_round": 33,
        "round": 21,
        "round_type": 1,
        "rest_status": True,
        "weekday_outing": False,
        "weekend_train": False,
        "main_char_id": 1045,
        "teammate_char_ids": [1041, 1011, 1038, 1006],
        "season_enhance_total_lv": None,
        "season_enhance_total_lv_inferred": 40,
        "supactor_card_to_cfg": {
            9000000000001: 11010,
            9000000000002: 31003,
            9000000000003: 32003,
            9000000000004: 33002,
            9000000000005: 36001,
        },
        "supactor_trammel": {
            11010: 78,
            31003: 100,
            32003: 100,
            33002: 80,
            36001: 60,
        },
        "has_lamp": True,
        "lamp_trammel": 78,
        "props": {101: 468, 102: 477, 103: 1108, 104: 392, 105: 842, 106: 586},
        "prop_max": {101: 1964, 102: 2014, 103: 2506, 104: 2049, 105: 2264, 106: 1978},
        "ps": 49,
        "ps_max": 130,
        "temperature": -8,
        "building_materials": {21: 22, 22: 23, 23: 6},
        "building_levels_by_mat": {21: 3, 22: 5, 23: 2},
        "train_counts": {1: 1, 2: 1, 3: 0, 4: 2, 5: 0, 6: 0},
        "focus_levels": {1: 2, 2: 2, 3: 1, 4: 3, 5: 1, 6: 1},
    })
    st.update(overrides)
    return st


def _make_blizzard_weekday_cmds() -> list[dict]:
    """覆盖正/负 before_burst、双材料表相加、小灯与 11010 独立四象限以及未映射 64 位 card_id。"""
    lua_block = """
    train_cmds = {
      1 = {
        idx = 1, train_type = 1, ps = -23, pt = 10, fail_rate = 14, is_edu_manager = false,
        extra_train_player_type = 0, preview_temperature = 0,
        before_bonus_property_tbl = { { key = 101, value = 15 }, { key = 105, value = 8 } },
        before_burst_property_tbl = { { key = 101, value = -7 }, { key = 105, value = -4 } },
        company_teammate_tbl = { { teammate_id = 1041 } },
        company_supactor_tbl = { { key = 9000000000005, value = 0 }, { key = 9999999999999, value = 1 } },
        currency_tbl = { { key = 22, value = 13 } },
        npc_currency_tbl = {},
      },
      2 = {
        idx = 2, train_type = 2, ps = -18, pt = 10, fail_rate = 2, is_edu_manager = false,
        extra_train_player_type = 0, preview_temperature = 0,
        before_bonus_property_tbl = { { key = 102, value = 10 }, { key = 106, value = 4 } },
        before_burst_property_tbl = { { key = 102, value = 2 }, { key = 106, value = 1 } },
        company_teammate_tbl = {},
        company_supactor_tbl = { { key = 9000000000003, value = 0 } },
        currency_tbl = {},
        npc_currency_tbl = {},
      },
      3 = {
        idx = 3, train_type = 3, ps = -20, pt = 10, fail_rate = 7, is_edu_manager = false,
        extra_train_player_type = 2, preview_temperature = 5,
        before_bonus_property_tbl = { { key = 101, value = 7 }, { key = 103, value = 13 } },
        before_burst_property_tbl = {},
        company_teammate_tbl = {},
        company_supactor_tbl = { { key = 9000000000002, value = 0 } },
        currency_tbl = { { key = 21, value = 18 } },
        npc_currency_tbl = { { key = 21, value = 3 }, { key = 23, value = 15 } },
      },
      4 = {
        idx = 4, train_type = 4, ps = -23, pt = 10, fail_rate = 0, is_edu_manager = false,
        extra_train_player_type = 2, preview_temperature = 5,
        before_bonus_property_tbl = { { key = 102, value = 5 }, { key = 104, value = 11 } },
        before_burst_property_tbl = {},
        company_teammate_tbl = { { teammate_id = 1011 } },
        company_supactor_tbl = { { key = 9000000000001, value = 2 } },
        currency_tbl = { { key = 21, value = 16 } },
        npc_currency_tbl = { { key = 22, value = 10 } },
      },
      5 = {
        idx = 5, train_type = 5, ps = -23, pt = 10, fail_rate = 14, is_edu_manager = false,
        extra_train_player_type = 0, preview_temperature = 0,
        before_bonus_property_tbl = { { key = 103, value = 6 }, { key = 105, value = 11 } },
        before_burst_property_tbl = {},
        company_teammate_tbl = { { teammate_id = 1038 } },
        company_supactor_tbl = { { key = 9000000000001, value = 0 }, { key = 9000000000004, value = 0 } },
        currency_tbl = { { key = 23, value = 13 } },
        npc_currency_tbl = {},
      },
      6 = {
        idx = 6, train_type = 6, ps = 4, pt = 10, fail_rate = 0, is_edu_manager = false,
        extra_train_player_type = 0, preview_temperature = 0,
        before_bonus_property_tbl = { { key = 104, value = 3 }, { key = 106, value = 7 } },
        before_burst_property_tbl = {},
        company_teammate_tbl = { { teammate_id = 1006 } },
        company_supactor_tbl = {},
        currency_tbl = { { key = 22, value = 12 } },
        npc_currency_tbl = {},
      },
    }
    """
    return elp.parse_train_cmd_block(lua_block)


def _appendix_b_response(request_id: str, model: str = "snow36-1006") -> dict:
    return {
        "version": 1,
        "request_id": request_id,
        "status": "ok",
        "model": model,
        "best_idx": 4,
        "results": [
            {"idx": 4, "score": 85.045, "tag": "小灯同训", "rank": 1},
            {"idx": 6, "score": 74.458, "tag": "1人同训", "rank": 2},
            {"idx": 5, "score": 48.849, "tag": "失败14%", "rank": 3},
            {"idx": 1, "score": 34.408, "tag": "失败14%", "rank": 4},
            {"idx": 0, "score": 29.772, "tag": "回精力50", "rank": 5},
            {"idx": 2, "score": 1.521, "tag": "失败2%", "rank": 6},
            {"idx": 3, "score": -5.925, "tag": "失败7%", "rank": 7},
        ],
    }


def _make_official_scored_list(cmds: list[dict]) -> list[dict]:
    """构造 7 项官方 EV 列表（故意让官方首选与外部首选不同，检验隔离与不覆写）。"""
    by_idx = {c["idx"]: c for c in cmds}
    names = {0: "休息回体", 1: "投射", 2: "弹跳", 3: "防守", 4: "体能", 5: "运控", 6: "意识"}
    official_scores = {0: 120.5, 1: 95.0, 2: 88.0, 3: 82.0, 4: 76.0, 5: 70.0, 6: 65.0}
    out = []
    for idx in sorted(official_scores.keys(), key=lambda i: -official_scores[i]):
        cmd_obj = (
            {"idx": 0, "gains": {}, "total_stat_gain": 0, "ps": 75, "fail_rate": 0}
            if idx == 0
            else by_idx[idx]
        )
        out.append({
            "idx": idx,
            "name": names[idx],
            "score": official_scores[idx],
            "cmd": cmd_obj,
            "hud_tags": ["官方标签"],
            "reasons": "官方理由",
        })
    return out


class _MockScorerServer:
    """绑定 127.0.0.1:0 的轻量本地 mock HTTP 评分服务端。"""

    def __init__(self, handler_fn):
        self.handler_fn = handler_fn
        self.received_payloads: list[dict] = []
        self.received_headers: list[dict] = []
        self._lock = threading.Lock()
        outer = self

        class _Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                raw = self.rfile.read(length) if length > 0 else b""
                payload = json.loads(raw.decode("utf-8")) if raw else {}
                hdrs = {k.lower(): v for k, v in self.headers.items()}
                with outer._lock:
                    outer.received_payloads.append(payload)
                    outer.received_headers.append(hdrs)
                status_code, resp_body = outer.handler_fn(payload, hdrs)
                if isinstance(resp_body, (dict, list)):
                    body_bytes = json.dumps(resp_body, ensure_ascii=False).encode("utf-8")
                elif isinstance(resp_body, str):
                    body_bytes = resp_body.encode("utf-8")
                else:
                    body_bytes = bytes(resp_body)
                try:
                    self.send_response(status_code)
                    self.send_header("Content-Type", "application/json; charset=utf-8")
                    self.send_header("Content-Length", str(len(body_bytes)))
                    self.end_headers()
                    self.wfile.write(body_bytes)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def log_message(self, format, *args):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        self.endpoint = f"http://127.0.0.1:{self.port}/v1/score"
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=1.0)


def _wait_for_result(client: hsc.AsyncHttpScorerClient, timeout_s: float = 2.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        res = client.poll_result()
        if res is not None:
            return res
        time.sleep(0.01)
    return None


def _wait_for_status(client: hsc.AsyncHttpScorerClient, target_states: tuple[str, ...], timeout_s: float = 2.0):
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        info = client.get_status_info()
        if info.get("state") in target_states:
            return info
        time.sleep(0.01)
    return client.get_status_info()


class TestHttpScorerConfigAndCatalog(unittest.TestCase):
    def test_loopback_whitelist_and_param_validation(self) -> None:
        ok1, w1 = hsc.validate_http_scorer_config({
            "endpoint": "http://127.0.0.1:17685/v1/score",
            "timeout_ms": 150,
            "enabled_nodes": ["weekday"],
            "auth_token": "local-secret-123",
        })
        self.assertIsNotNone(ok1)
        self.assertEqual(w1, [])
        self.assertEqual(ok1["timeout_ms"], 150)

        ok2, w2 = hsc.validate_http_scorer_config({
            "endpoint": "http://LOCALHOST:18080/v1/score",
            "timeout_ms": 300,
        })
        self.assertIsNotNone(ok2)
        self.assertEqual(w2, [])
        self.assertEqual(ok2["enabled_nodes"], ["weekday"])

        bad_cases = [
            {"endpoint": "http://example.com:17685/v1/score"},
            {"endpoint": "http://192.168.1.10:17685/v1/score"},
            {"endpoint": "http://0.0.0.0:17685/v1/score"},
            {"endpoint": "http://127.0.0.2:17685/v1/score"},
            {"endpoint": "https://127.0.0.1:17685/v1/score"},
            {"endpoint": "https://example.com/v1/score"},
            {"endpoint": "http://127.0.0.1@evil.com/v1/score"},
            {"endpoint": "http://user:pass@127.0.0.1:17685/v1/score"},
            {"endpoint": "http://127.0.0.1:17685/v1/score", "timeout_ms": 49},
            {"endpoint": "http://127.0.0.1:17685/v1/score", "timeout_ms": 1001},
            {"endpoint": "http://127.0.0.1:17685/v1/score", "timeout_ms": float("nan")},
            {"endpoint": "http://127.0.0.1:17685/v1/score", "timeout_ms": True},
            {"endpoint": "http://127.0.0.1:17685/v1/score", "enabled_nodes": []},
            {"endpoint": "http://127.0.0.1:17685/v1/score", "auth_token": "bad\ntoken"},
        ]
        for cfg in bad_cases:
            res, errs = hsc.validate_http_scorer_config(cfg)
            self.assertIsNone(res, f"非法配置应被拒绝: {cfg!r}")
            self.assertTrue(errs)

    def test_official_http_template_zero_warnings_and_catalog_load(self) -> None:
        tpl_path = os.path.join(ROOT_DIR, "strategies", "custom_http_template.example.json")
        self.assertTrue(os.path.isfile(tpl_path))
        with open(tpl_path, "r", encoding="utf-8") as f:
            raw_tpl = json.load(f)

        with tempfile.TemporaryDirectory() as td:
            custom_dir = os.path.join(td, "custom")
            os.makedirs(custom_dir, exist_ok=True)
            with open(os.path.join(custom_dir, "snow_rl.json"), "w", encoding="utf-8") as f:
                json.dump(raw_tpl, f, ensure_ascii=False)
            # 放一份非法外网端点文件，验证被拒载并记入诊断
            bad_tpl = dict(raw_tpl)
            bad_tpl["http_scorer"] = {"endpoint": "http://evil.example.com/v1/score"}
            with open(os.path.join(custom_dir, "bad_remote.json"), "w", encoding="utf-8") as f:
                json.dump(bad_tpl, f, ensure_ascii=False)

            with (
                mock.patch.object(cc, "CUSTOM_STRATEGY_DIR", custom_dir),
                mock.patch.object(lc, "CUSTOM_STRATEGY_DIR", custom_dir),
            ):
                entries = cc.discover_custom_strategies()
                self.assertEqual([e["key"] for e in entries], ["custom:snow_rl"])
                self.assertEqual(entries[0]["warnings"], [])
                self.assertTrue(entries[0]["is_http_scorer"])
                self.assertNotIn("auth_token", entries[0])

                diags = cc.get_custom_strategy_diagnostics()
                self.assertEqual(len(diags), 1)
                self.assertEqual(diags[0]["file"], "bad_remote.json")

                strat = cc.load_strategy("custom:snow_rl")
                self.assertTrue(hsc.is_http_scorer_strategy(strat, "weekday"))
                self.assertEqual(strat["_base_strategy"], "store_flow")
                self.assertEqual(strat["_http_scorer"]["endpoint"], "http://127.0.0.1:17685/v1/score")
                self.assertIn("weights", strat)
                self.assertIn("risk_control", strat)

    def test_non_http_strategy_never_spawns_worker_thread(self) -> None:
        client = hsc.AsyncHttpScorerClient()
        try:
            st = _make_blizzard_weekday_state()
            cmds = _make_blizzard_weekday_cmds()
            builtin = cc.load_strategy("training_flow")
            req_id = client.submit_weekday(st, cmds, builtin)
            self.assertIsNone(req_id)
            self.assertFalse(client.worker_started)
            self.assertIsNone(client.poll_result())
        finally:
            client.close()


class TestWeekdayPayloadSerialization(unittest.TestCase):
    def test_ch6_payload_strict_schema_and_zero_card_id_leak(self) -> None:
        st = _make_blizzard_weekday_state()
        cmds = _make_blizzard_weekday_cmds()
        payload = hsc.build_weekday_score_payload(st, cmds, request_id="1-1")
        self.assertIsNotNone(payload)
        self.assertEqual(payload["version"], 1)
        self.assertEqual(payload["request_id"], "1-1")
        self.assertEqual(payload["node"], "weekday")
        self.assertEqual(payload["chapter_cfg_id"], 6)
        self.assertEqual(payload["exp_round"], 33)
        self.assertEqual(payload["team_ids"], [1045, 1041, 1011, 1038, 1006])

        # 未知绝不伪造 0：stars/next_cost 恒 null，未观测到的 enhance_level 严禁填 inferred 值或 0
        self.assertIsNone(payload["stars"])
        self.assertIsNone(payload["next_cost"])
        self.assertIsNone(payload["enhance_level"])

        # 开局器材只含 cfg_id，绝不泄漏 64 位 card_id
        self.assertEqual(payload["equip_ids"], [11010, 31003, 32003, 33002, 36001])
        self.assertEqual(payload["props"], [468, 477, 1108, 392, 842, 586])
        self.assertEqual(payload["prop_max"], [1964, 2014, 2506, 2049, 2264, 1978])
        self.assertEqual(payload["ps"], 49)
        self.assertEqual(payload["ps_max"], 130)
        self.assertEqual(payload["temperature"], -8)
        self.assertEqual(payload["materials"], [22, 23, 6])
        self.assertEqual(payload["building_levels"], [3, 5, 2])
        self.assertEqual(payload["lamp_bond"], 78)
        self.assertEqual(payload["train_progress"], [1, 1, 0, 2, 0, 0])

        actions = payload["actions"]
        self.assertEqual(len(actions), 7)
        self.assertEqual(actions[0], {"idx": 0})

        # idx=1: 极寒负 before_burst（15-7=8, 8-4=4）且未映射 64 位 card_id 9999999999999 绝不泄漏
        a1 = actions[1]
        self.assertEqual(a1["gains"], [8, 0, 0, 0, 4, 0])
        self.assertEqual(a1["ps"], -23)
        self.assertEqual(a1["fail_rate"], 14)
        self.assertEqual(a1["mate_count"], 1)
        self.assertFalse(a1["has_xiaodeng"])
        self.assertEqual(a1["equip_ids"], [36001])
        self.assertEqual(a1["material_gains"], [0, 13, 0])

        # idx=2: 正 before_burst（10+2=12, 4+1=5）
        self.assertEqual(actions[2]["gains"], [0, 12, 0, 0, 0, 5])

        # idx=3: 有小灯但无 11010；currency_tbl {21:18} + npc_currency_tbl {21:3, 23:15} -> [21, 0, 15]
        a3 = actions[3]
        self.assertTrue(a3["has_xiaodeng"])
        self.assertEqual(a3["equip_ids"], [31003])
        self.assertEqual(a3["material_gains"], [21, 0, 15])

        # idx=4: 同时有小灯与 11010；currency_tbl {21:16} + npc_currency_tbl {22:10} -> [16, 10, 0]
        a4 = actions[4]
        self.assertTrue(a4["has_xiaodeng"])
        self.assertEqual(a4["equip_ids"], [11010])
        self.assertEqual(a4["material_gains"], [16, 10, 0])

        # idx=5: 无小灯但有 11010（验证与 has_xiaodeng 完全独立）
        a5 = actions[5]
        self.assertFalse(a5["has_xiaodeng"])
        self.assertEqual(a5["equip_ids"], [11010, 33002])

        # idx=6: 回体正数 +4
        self.assertEqual(actions[6]["ps"], 4)

        # 全载荷字符串化后严禁出现任何 64 位实例 card_id
        dumped = json.dumps(payload)
        self.assertNotIn("9000000000", dumped)
        self.assertNotIn("9999999999", dumped)

        # 观测到真实 season_enhance_total_lv 且未携带 11010 时
        st2 = _make_blizzard_weekday_state(
            season_enhance_total_lv=36,
            has_lamp=False,
            lamp_trammel=0,
            supactor_card_to_cfg={9000000000002: 31003},
            supactor_trammel={31003: 100},
            temperature=None,
        )
        p2 = hsc.build_weekday_score_payload(st2, cmds, request_id="1-2")
        self.assertEqual(p2["enhance_level"], 36)
        self.assertIsNone(p2["lamp_bond"])
        self.assertIsNone(p2["temperature"])

    def test_precondition_gates_block_non_weekday_or_incomplete(self) -> None:
        cmds = _make_blizzard_weekday_cmds()
        self.assertIsNone(hsc.build_weekday_score_payload(_make_blizzard_weekday_state(round_type=0), cmds, request_id="1-1"))
        self.assertIsNone(hsc.build_weekday_score_payload(_make_blizzard_weekday_state(round_type=2), cmds, request_id="1-1"))
        self.assertIsNone(hsc.build_weekday_score_payload(_make_blizzard_weekday_state(weekend_train=True), cmds, request_id="1-1"))
        self.assertIsNone(hsc.build_weekday_score_payload(_make_blizzard_weekday_state(weekday_outing=True), cmds, request_id="1-1"))
        self.assertIsNone(hsc.build_weekday_score_payload(_make_blizzard_weekday_state(rest_status=False), cmds, request_id="1-1"))
        self.assertIsNone(hsc.build_weekday_score_payload(_make_blizzard_weekday_state(rest_status=0), cmds, request_id="1-1"))
        self.assertIsNone(hsc.build_weekday_score_payload(_make_blizzard_weekday_state(teammate_char_ids=[1041, 1011]), cmds, request_id="1-1"))
        self.assertIsNone(hsc.build_weekday_score_payload(_make_blizzard_weekday_state(), cmds[:5], request_id="1-1"))


class TestAsyncHttpScorerEndToEnd(unittest.TestCase):
    def _make_strategy(self, endpoint: str, *, timeout_ms: int = 200, auth_token: str = "") -> dict:
        strat = cc.load_strategy("store_flow")
        strat["_http_scorer"] = {
            "endpoint": endpoint,
            "timeout_ms": timeout_ms,
            "enabled_nodes": ["weekday"],
            "auth_token": auth_token,
        }
        strat["_is_http_scorer"] = True
        return strat

    def test_e2e_success_dedup_auth_header_and_official_score_isolation(self) -> None:
        srv = _MockScorerServer(lambda payload, _h: (200, _appendix_b_response(payload["request_id"])))
        client = hsc.AsyncHttpScorerClient()
        try:
            st = _make_blizzard_weekday_state()
            cmds = _make_blizzard_weekday_cmds()
            strat = self._make_strategy(srv.endpoint, auth_token="my-local-tok-99")

            rid1 = client.submit_weekday(st, cmds, strat)
            self.assertIsNotNone(rid1)
            # 相同快照二次提交去重，绝不重复发包
            self.assertIsNone(client.submit_weekday(st, cmds, strat))

            resp = _wait_for_result(client)
            self.assertIsNotNone(resp)
            self.assertEqual(resp["request_id"], rid1)
            self.assertEqual(resp["best_idx"], 4)
            self.assertEqual(resp["model"], "snow36-1006")
            self.assertEqual(len(srv.received_payloads), 1)
            self.assertEqual(srv.received_headers[0].get("authorization"), "Bearer my-local-tok-99")

            # 应用外部评分：严禁覆写官方 item["score"]，且原列表不被就地篡改
            official = _make_official_scored_list(cmds)
            orig_scores = {x["idx"]: x["score"] for x in official}
            ext_scored = hsc.apply_external_scores(official, resp)

            self.assertEqual(ext_scored[0]["idx"], 4)
            self.assertTrue(ext_scored[0]["external_is_best"])
            self.assertAlmostEqual(ext_scored[0]["external_score"], 85.045)
            self.assertEqual(ext_scored[0]["external_tag"], "小灯同训")
            self.assertEqual(ext_scored[-1]["idx"], 3)
            self.assertAlmostEqual(ext_scored[-1]["external_score"], -5.925)
            for x in ext_scored:
                self.assertEqual(x["score"], orig_scores[x["idx"]])
            for orig in official:
                self.assertNotIn("external_score", orig)
        finally:
            client.close()
            srv.close()

    def test_late_response_discard_and_new_run_invalidation(self) -> None:
        gate = threading.Event()
        call_idx = [0]

        def _handler(payload, _h):
            call_idx[0] += 1
            if call_idx[0] == 1:
                gate.wait(timeout=1.0)
            return 200, _appendix_b_response(payload["request_id"])

        srv = _MockScorerServer(_handler)
        client = hsc.AsyncHttpScorerClient()
        try:
            st1 = _make_blizzard_weekday_state(ps=49)
            cmds = _make_blizzard_weekday_cmds()
            strat = self._make_strategy(srv.endpoint, timeout_ms=500)

            rid1 = client.submit_weekday(st1, cmds, strat)
            self.assertTrue(rid1.startswith("1-"))
            # 等待请求 1 已经进入服务端处理
            deadline = time.monotonic() + 1.0
            while not srv.received_payloads and time.monotonic() < deadline:
                time.sleep(0.01)

            # 切局作废旧请求并递增 epoch，再释放迟到的请求 1
            client.invalidate(new_run=True)
            gate.set()
            time.sleep(0.08)
            self.assertIsNone(client.poll_result())

            # 新局请求 ID 使用新 epoch，跨局绝不复用
            rid2 = client.submit_weekday(st1, cmds, strat)
            self.assertTrue(rid2.startswith("2-"))
            self.assertNotEqual(rid1, rid2)
            resp2 = _wait_for_result(client)
            self.assertIsNotNone(resp2)
            self.assertEqual(resp2["request_id"], rid2)
        finally:
            gate.set()
            client.close()
            srv.close()

    def test_timeout_and_exponential_backoff_recovery(self) -> None:
        now = [100.0]
        mode = ["fail"]

        def _handler(payload, _h):
            if mode[0] == "timeout":
                time.sleep(0.25)
                return 200, _appendix_b_response(payload["request_id"])
            if mode[0] == "fail":
                return 503, {"error": "down"}
            return 200, _appendix_b_response(payload["request_id"])

        srv = _MockScorerServer(_handler)
        client = hsc.AsyncHttpScorerClient(clock_fn=lambda: now[0], backoff_schedule=(2.0, 5.0, 10.0))
        try:
            cmds = _make_blizzard_weekday_cmds()
            strat = self._make_strategy(srv.endpoint, timeout_ms=80)

            # 第 1 次失败 -> 退避 2s
            self.assertIsNotNone(client.submit_weekday(_make_blizzard_weekday_state(ps=49), cmds, strat))
            info1 = _wait_for_status(client, ("disconnected",))
            self.assertEqual(info1["state"], "disconnected")
            self.assertEqual(len(srv.received_payloads), 1)

            # 退避期内（+1.0s）即使面板变化也抑制重试
            now[0] = 101.0
            self.assertIsNone(client.submit_weekday(_make_blizzard_weekday_state(ps=48), cmds, strat))
            self.assertEqual(len(srv.received_payloads), 1)

            # +2.1s 后放行第 2 次失败 -> 退避 5s
            now[0] = 102.1
            self.assertIsNotNone(client.submit_weekday(_make_blizzard_weekday_state(ps=47), cmds, strat))
            deadline = time.monotonic() + 1.0
            while len(srv.received_payloads) < 2 and time.monotonic() < deadline:
                time.sleep(0.01)
            time.sleep(0.05)

            # +4.0s（距上次 < 5s）抑制
            now[0] = 106.0
            self.assertIsNone(client.submit_weekday(_make_blizzard_weekday_state(ps=46), cmds, strat))

            # 超过 5s 后切超时模式 -> 触发 timeout 状态且结果为空
            now[0] = 108.0
            mode[0] = "timeout"
            self.assertIsNotNone(client.submit_weekday(_make_blizzard_weekday_state(ps=45), cmds, strat))
            info_to = _wait_for_status(client, ("timeout",))
            self.assertEqual(info_to["state"], "timeout")
            self.assertIsNone(client.poll_result())

            # 超过 10s 退避后恢复正常 -> 退避清零并立即拿到结果
            now[0] = 120.0
            mode[0] = "ok"
            self.assertIsNotNone(client.submit_weekday(_make_blizzard_weekday_state(ps=44), cmds, strat))
            resp_ok = _wait_for_result(client)
            self.assertIsNotNone(resp_ok)
            self.assertEqual(client.get_status_info()["state"], "connected")
        finally:
            client.close()
            srv.close()

    def test_invalid_and_unsupported_responses_discarded(self) -> None:
        cmds = _make_blizzard_weekday_cmds()
        valid_base = _appendix_b_response("1-1")

        # 1. status="unsupported"
        res_u, code_u, rsn_u = hsc.validate_weekday_score_response(
            {"version": 1, "request_id": "1-1", "status": "unsupported", "reason": "missing_train_progress"},
            expected_request_id="1-1",
        )
        self.assertIsNone(res_u)
        self.assertEqual(code_u, "unsupported")
        self.assertEqual(rsn_u, "missing_train_progress")

        # 2. 缺 idx
        missing = dict(valid_base, results=valid_base["results"][:6])
        self.assertIsNone(hsc.validate_weekday_score_response(missing, expected_request_id="1-1")[0])

        # 3. 重复 idx
        dup_res = list(valid_base["results"][:6]) + [{"idx": 4, "score": 1.0, "tag": "", "rank": 7}]
        dup = dict(valid_base, results=dup_res)
        self.assertIsNone(hsc.validate_weekday_score_response(dup, expected_request_id="1-1")[0])

        # 4. 非有限浮点 NaN / Inf
        for bad_f in (float("nan"), float("inf"), float("-inf")):
            bad_items = [dict(x) for x in valid_base["results"]]
            bad_items[0]["score"] = bad_f
            self.assertIsNone(
                hsc.validate_weekday_score_response(dict(valid_base, results=bad_items), expected_request_id="1-1")[0]
            )

        # 5. version != 1 / request_id 不匹配 / best_idx 越界
        self.assertIsNone(hsc.validate_weekday_score_response(dict(valid_base, version=2), expected_request_id="1-1")[0])
        self.assertIsNone(hsc.validate_weekday_score_response(dict(valid_base, request_id="1-9"), expected_request_id="1-1")[0])
        self.assertIsNone(hsc.validate_weekday_score_response(dict(valid_base, best_idx=7), expected_request_id="1-1")[0])

        # 6. 端到端 HTTP 返回 unsupported 保持官方 EV 且更新状态
        srv = _MockScorerServer(
            lambda p, _h: (200, {"version": 1, "request_id": p["request_id"], "status": "unsupported", "reason": "unknown_lineup"})
        )
        client = hsc.AsyncHttpScorerClient()
        try:
            strat = self._make_strategy(srv.endpoint)
            client.submit_weekday(_make_blizzard_weekday_state(), cmds, strat)
            info = _wait_for_status(client, ("unsupported",))
            self.assertEqual(info["state"], "unsupported")
            self.assertEqual(info["reason"], "unknown_lineup")
            self.assertIsNone(client.poll_result())
        finally:
            client.close()
            srv.close()

    def test_redirect_307_strictly_blocked_never_followed(self) -> None:
        """回环服务返回 307 重定向到另一地址时严禁自动跟随，防止绕过回环白名单或外泄 auth_token。"""
        target_hits = [0]
        target_srv = _MockScorerServer(
            lambda p, _h: (target_hits.__setitem__(0, target_hits[0] + 1) or 200, _appendix_b_response(p["request_id"]))
        )
        redirect_url = target_srv.endpoint

        class _RedirectHandler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0") or "0")
                if length > 0:
                    self.rfile.read(length)
                self.send_response(307)
                self.send_header("Location", redirect_url)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format, *args):
                pass

        redir_httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
        redir_port = redir_httpd.server_address[1]
        redir_thread = threading.Thread(target=redir_httpd.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        redir_thread.start()
        client = hsc.AsyncHttpScorerClient()
        try:
            cmds = _make_blizzard_weekday_cmds()
            strat = self._make_strategy(f"http://127.0.0.1:{redir_port}/v1/score", auth_token="top-secret-tok")
            client.submit_weekday(_make_blizzard_weekday_state(), cmds, strat)
            info = _wait_for_status(client, ("disconnected",))
            self.assertEqual(info["state"], "disconnected")
            self.assertEqual(info["reason"], "HTTP 307")
            self.assertIsNone(client.poll_result())
            self.assertEqual(target_hits[0], 0)
        finally:
            client.close()
            redir_httpd.shutdown()
            redir_httpd.server_close()
            redir_thread.join(timeout=1.0)
            target_srv.close()


class TestExternalHudBadgesAndRedaction(unittest.TestCase):
    def test_ycjm01_and_ycjm02_external_badges_negative_score_fail_rate_and_shop_isolation(self) -> None:
        st = _make_blizzard_weekday_state()
        cmds = _make_blizzard_weekday_cmds()
        official = _make_official_scored_list(cmds)
        resp_norm, _, _ = hsc.validate_weekday_score_response(_appendix_b_response("1-1"), expected_request_id="1-1")
        ext_scored = hsc.apply_external_scores(official, resp_norm)

        # 验证商店回调始终收到按官方 EV 降序排列的列表（绝不被外部排序污染）
        seen_shop_first_idx = []

        def _fake_shop_badge(_st, scored_arg, strategy=None):
            if scored_arg:
                seen_shop_first_idx.append((scored_arg[0]["idx"], scored_arg[0]["score"]))
            return ""

        specs01, _ = hud_badges.build_badges_for_mode(
            "ycjm01",
            st,
            hud_config={"recommendations": {"train": True, "secondary": True, "shop": True}},
            last_turn_scored=ext_scored,
            extract_weekday_shop_badge_fn=_fake_shop_badge,
        )
        self.assertEqual(seen_shop_first_idx[-1], (0, 120.5))
        lefts01 = [s["left"] for s in specs01]
        self.assertIn("★ 85.0", lefts01)
        self.assertIn("#2 74.5", lefts01)
        self.assertIn("#5 29.8", lefts01)
        for s in specs01:
            self.assertNotIn("EV", s["left"])
            self.assertNotIn("EV", hud_badges.strip_markup_to_clean_text(s["right"]))
        best01 = next(s for s in specs01 if s["style"] == "best")
        self.assertIn("小灯同训", hud_badges.strip_markup_to_clean_text(best01["right"]))

        specs02, _ = hud_badges.build_badges_for_mode(
            "ycjm02",
            st,
            hud_config={"recommendations": {"train": True, "secondary": True, "shop": True}},
            last_turn_scored=ext_scored,
            extract_weekday_shop_badge_fn=_fake_shop_badge,
        )
        # 6 项训练全部展示（不受官方 diff <= 32 隐藏规则裁切），包含负分 #7 -5.9（另含 1 条商店状态胶囊）
        train_specs02 = [s for s in specs02 if s["left"] != "商店"]
        self.assertEqual(len(train_specs02), 6)
        lefts02 = [s["left"] for s in train_specs02]
        self.assertIn("★ 85.0", lefts02)
        self.assertIn("#2 74.5", lefts02)
        self.assertIn("#3 48.8", lefts02)
        self.assertIn("#4 34.4", lefts02)
        self.assertIn("#6 1.5", lefts02)
        self.assertIn("#7 -5.9", lefts02)
        for s in train_specs02:
            self.assertNotIn("EV", s["left"])

        # 显式保留原生 fail_rate 提示（idx=1/5 为 14%，idx=2 为 2%，idx=3 为 7%）
        all_right_02 = " | ".join(hud_badges.strip_markup_to_clean_text(s["right"]) for s in train_specs02)
        self.assertIn("失败14%", all_right_02)
        self.assertIn("失败2%", all_right_02)
        self.assertIn("失败7%", all_right_02)

        # 验证外部休息首选（best_idx=0）：ycjm01 休息标 ★、ycjm02 首训标 warn+退回休息更优，且全局无 EV 前缀
        rest_best_raw = {
            "version": 1,
            "request_id": "1-3",
            "status": "ok",
            "model": "snow36-rest",
            "best_idx": 0,
            "results": [
                {"idx": 0, "score": 66.2, "tag": "低体回血", "rank": 1},
                {"idx": 4, "score": 52.1, "tag": "次选", "rank": 2},
                {"idx": 6, "score": 30.0, "tag": "", "rank": 3},
                {"idx": 5, "score": 12.0, "tag": "", "rank": 4},
                {"idx": 1, "score": 4.0, "tag": "", "rank": 5},
                {"idx": 2, "score": -2.0, "tag": "", "rank": 6},
                {"idx": 3, "score": -9.5, "tag": "", "rank": 7},
            ],
        }
        rest_resp, _, _ = hsc.validate_weekday_score_response(rest_best_raw, expected_request_id="1-3")
        rest_ext = hsc.apply_external_scores(official, rest_resp)
        specs_r01, _ = hud_badges.build_badges_for_mode(
            "ycjm01",
            st,
            hud_config={"recommendations": {"train": True, "secondary": True, "shop": False}},
            last_turn_scored=rest_ext,
        )
        best_r01 = next(s for s in specs_r01 if s["style"] == "best")
        self.assertEqual(best_r01["left"], "★ 66.2")
        self.assertIn("休息回体", hud_badges.strip_markup_to_clean_text(best_r01["right"]))
        self.assertIn("低体回血", hud_badges.strip_markup_to_clean_text(best_r01["right"]))

        specs_r02, trough_r02 = hud_badges.build_badges_for_mode(
            "ycjm02",
            st,
            hud_config={"recommendations": {"train": True, "secondary": True, "shop": False}},
            last_turn_scored=rest_ext,
        )
        warn_r02 = next(s for s in specs_r02 if s["style"] == "warn")
        self.assertEqual(warn_r02["left"], "#2 52.1")
        self.assertIn("退回休息更优", hud_badges.strip_markup_to_clean_text(warn_r02["right"]))
        self.assertIn("★ 66.2", hud_badges.strip_markup_to_clean_text(trough_r02))
        self.assertNotIn("EV", hud_badges.strip_markup_to_clean_text(trough_r02))

        # 验证四舍五入后同分时严格按 best_idx/rank 决定 ★，且不重复拼失败率
        tie_raw = {
            "version": 1,
            "request_id": "1-2",
            "status": "ok",
            "model": "tie-test",
            "best_idx": 1,
            "results": [
                {"idx": 1, "score": 80.01, "tag": "失败14%", "rank": 1},
                {"idx": 4, "score": 80.04, "tag": "次选", "rank": 2},
                {"idx": 6, "score": 50.0, "tag": "", "rank": 3},
                {"idx": 5, "score": 40.0, "tag": "", "rank": 4},
                {"idx": 0, "score": 30.0, "tag": "", "rank": 5},
                {"idx": 2, "score": 20.0, "tag": "", "rank": 6},
                {"idx": 3, "score": -10.0, "tag": "", "rank": 7},
            ],
        }
        tie_resp, _, _ = hsc.validate_weekday_score_response(tie_raw, expected_request_id="1-2")
        tie_ext = hsc.apply_external_scores(official, tie_resp)
        specs_tie, _ = hud_badges.build_badges_for_mode(
            "ycjm02",
            st,
            hud_config={"recommendations": {"train": True, "secondary": True, "shop": False}},
            last_turn_scored=tie_ext,
        )
        best_tie = next(s for s in specs_tie if s["style"] == "best")
        best_tie_clean = hud_badges.strip_markup_to_clean_text(best_tie["right"])
        self.assertIn("投射", best_tie_clean)
        self.assertEqual(best_tie_clean.count("失败14%"), 1)

    def test_hud_controller_render_turn_external_mode_no_ev_prefix(self) -> None:
        st = _make_blizzard_weekday_state()
        cmds = _make_blizzard_weekday_cmds()
        official = _make_official_scored_list(cmds)
        resp_norm, _, _ = hsc.validate_weekday_score_response(_appendix_b_response("1-1"), expected_request_id="1-1")
        ext_scored = hsc.apply_external_scores(official, resp_norm)
        captured: dict = {}
        seen_tip_first = []

        class _StubHUD(hud_controller_base.HUDControllerBase):
            def __init__(self):
                self._init_controller_base(
                    hud_config={"recommendations": {"train": True, "secondary": True, "shop": False}},
                    strategy=cc.load_strategy("store_flow"),
                    format_weekday_tips_fn=lambda _s, sc, **_k: (seen_tip_first.append(sc[0]["idx"]) or []),
                )

            def _update_header(self, hdr_markup: str) -> None:
                captured["header"] = hdr_markup

            def _finish_rendered_scene(self, body_markup, *, mini_summary="", tip_markup="", trough_summary="", refresh_state=None):
                captured["body"] = body_markup
                captured["mini"] = mini_summary
                captured["tip"] = tip_markup

        stub = _StubHUD()
        stub.render_turn(st, ext_scored, "")
        body_plain = hud_badges.strip_markup_to_clean_text(captured["body"])
        mini_plain = hud_badges.strip_markup_to_clean_text(captured["mini"])
        tip_plain = hud_badges.strip_markup_to_clean_text(captured["tip"])
        self.assertIn("★ 体能 85.0", body_plain)
        self.assertIn("小灯同训", body_plain)
        self.assertIn("#2 74.5", body_plain)
        self.assertIn("失败14%", body_plain)
        self.assertNotIn("EV", body_plain)
        self.assertNotIn("EV", mini_plain)
        self.assertIn("snow36-1006", tip_plain)
        # tips_fn 仍收到按官方 EV 降序排列的 scored（idx=0 在首位）
        self.assertEqual(seen_tip_first[0], 0)

    def test_issue_reporter_marks_http_scorer_and_redacts_auth_token(self) -> None:
        secret_tok = "super_secret_rl_token_987654"
        with tempfile.TemporaryDirectory() as td:
            cdir = os.path.join(td, "strategies", "custom")
            os.makedirs(cdir, exist_ok=True)
            with open(os.path.join(cdir, "local_rl.json"), "w", encoding="utf-8") as f:
                json.dump({
                    "schema_version": 1,
                    "kind": "http_scorer",
                    "name": "本地测试",
                    "http_scorer": {
                        "endpoint": "http://127.0.0.1:17685/v1/score",
                        "auth_token": secret_tok,
                    },
                }, f, ensure_ascii=False)

            with mock.patch.object(pc, "BASE_DIR", td):
                diag = issue_reporter.collect_diagnostic_info({
                    "strategy": "custom:local_rl",
                    "is_custom_strategy": True,
                    "base_strategy": "store_flow",
                    "is_http_scorer": True,
                    "http_scorer_nodes": ["weekday"],
                    "http_scorer_port": 17685,
                    "auth_token": secret_tok,
                    "active_view_mode": "ycjm01",
                })
                self.assertTrue(diag["is_http_scorer"])
                self.assertEqual(diag["http_scorer_nodes"], ["weekday"])
                self.assertEqual(diag["http_scorer_port"], 17685)
                self.assertNotIn("auth_token", diag)
                self.assertNotIn(secret_tok, json.dumps(diag, ensure_ascii=False))

                # 即使日志文本或异常栈中误混入明文 token 或 Bearer 头，sanitize_text 必须彻底脱敏
                raw_log = f"Authorization: Bearer {secret_tok} | auth_token={secret_tok} | raw={secret_tok}"
                sanitized = issue_reporter.sanitize_text(raw_log)
                self.assertNotIn(secret_tok, sanitized)

                md = issue_reporter.build_issue_markdown(
                    "bug",
                    "测试标题",
                    f"误粘贴 token={secret_tok}",
                    diag_info=diag,
                )
                self.assertNotIn(secret_tok, md)
                self.assertIn("本机HTTP评分", md)

    def test_display_response_lifecycle_and_win_redraw_preserves_external_score(self) -> None:
        """同快照重绘必须保留已消费的外部评分，仅在快照签名变动/切局/关闭后失效。"""
        from types import SimpleNamespace
        import win_launcher as launcher

        def reply(payload, headers):
            return 200, _appendix_b_response(payload["request_id"])

        server = _MockScorerServer(reply)
        self.addCleanup(server.close)

        app = object.__new__(launcher.LQSNCoachDesktopApp)
        state = _make_blizzard_weekday_state(gold=120)
        cmds = _make_blizzard_weekday_cmds()
        official = _make_official_scored_list(cmds)
        app.mirror = SimpleNamespace(state=state, last_train_cmds=cmds)
        app.strategy_name = "custom:redraw_test"
        app.strategy = dict(launcher.lc.load_strategy("store_flow"))
        app.strategy.update(
            _is_http_scorer=True,
            _http_scorer={
                "endpoint": server.endpoint,
                "timeout_ms": 500,
                "enabled_nodes": ["weekday"],
                "auth_token": "",
            },
        )
        client = app._http_scorer = hsc.AsyncHttpScorerClient()
        self.addCleanup(client.close)
        app.hud_cfg = {}
        app.hud = mock.Mock()
        app.var_live_preview = mock.Mock()
        app._last_rendered_sig = ""
        app._refresh_strategy_warning = mock.Mock()
        app._sync_gacha_chain_auto_capture = mock.Mock()
        app._record_runtime_error = lambda msg, exc: self.fail(f"{msg}: {exc}")

        def first():
            return app.hud.render_turn.call_args.args[1][0]

        with mock.patch.object(launcher.lc, "compute_active_hud_view_mode", return_value="ycjm02"), \
             mock.patch.object(launcher.lc, "score_training_turn", return_value=official), \
             mock.patch.object(launcher.lc, "format_weekday_shop_tip", return_value=""):
            # 1. 首次渲染先展示官方首选 0 号休息并异步发包
            app._render_current_state(force=True)
            self.assertEqual(first()["idx"], 0)
            status = _wait_for_status(client, ("connected",))
            self.assertEqual(status["state"], "connected", status)

            # 2. 消费回包后切到外部首选 4 号体能，同时保留缓存用于重绘复用
            app._consume_http_scorer_tick()
            self.assertEqual(first()["idx"], 4)
            self.assertEqual(first()["external_score"], 85.045)
            self.assertIsNotNone(client.current_display_response(state, cmds, app.strategy))

            # 3. 同一局面强制重绘不得回退官方 EV，且官方原分完好保留
            app._render_current_state(force=True)
            self.assertEqual(first()["idx"], 4)
            self.assertEqual(first()["score"], 76.0)
            self.assertEqual(first()["external_score"], 85.045)

            # 4. 仅余额变化（不改变 weekday 快照签名）仍复用模型分且不重复请求
            state["gold"] += 1
            app._render_current_state(force=True)
            self.assertEqual(first()["idx"], 4)
            self.assertEqual(len(server.received_payloads), 1)

            # 5. 精力变化触发新快照，旧显示缓存立即可失效并先展示官方过渡
            state["ps"] -= 1
            app._render_current_state(force=True)
            self.assertNotIn("external_score", first())
            self.assertIsNone(client.current_display_response(state, cmds, app.strategy))

            # 6. 切局作废必须彻底清空 _display_response 与待消费结果
            app._invalidate_http_scorer(new_run=True)
            self.assertIsNone(client.poll_result())
            self.assertIsNone(client._display_response)

        # 7. close 后 _display_response 同步清空且不再命中
        client.close()
        self.assertIsNone(client._display_response)
        self.assertIsNone(client.current_display_response(state, cmds, app.strategy))


if __name__ == "__main__":
    unittest.main()
