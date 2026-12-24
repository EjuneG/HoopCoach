#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
第 1 刀 P0 加固专项单测：
1. note_visual_scanner._clean_card_for_store() 剥离全部 `_` 前缀字段（含 _stat_crops PIL Image 引用）；
2. dashboard_server.py 本地安全防线：
   - Host 头校验（防 DNS Rebinding）
   - Origin / Referer / Sec-Fetch-Site 校验（防跨站 CSRF 盲写）
   - setup() 15s socket 超时及无 settimeout 对象的兼容保护
   - _read_json_body() 区分 413 PayloadTooLarge / 400 InvalidJson，同时兼容空 body
   - do_POST 顶层异常兜底（非法 int/float 返 400、内部未预期异常返脱敏 500 JSON）
3. dashboard/js/app.js 语法与关键修复点校验（esc 单引号转义、无未定义 startLivePoll、timer 清理）；
4. packaging/worker/index.js Node ESM 专项验证（UTF-8 字节长度 413、数组体 400、APP_KEY 403、/stats 500 JSON、严格 Base64、180 天槽位清理、无 app_daily_summary 死表写入）。
"""

import http.client
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_DIR = os.path.join(ROOT_DIR, "src")
if SRC_DIR not in sys.path:
    sys.path.insert(0, SRC_DIR)

import dashboard_server as ds  # noqa: E402
import note_visual_scanner as nvs  # noqa: E402


class TestVisualScannerCardCleaning(unittest.TestCase):
    def test_clean_card_for_store_strips_all_underscore_fields(self) -> None:
        class _DummyImage:
            pass

        card = {
            "actor_id": 1002,
            "score": 612,
            "rank": 7,
            "friend": "",
            "stat_caps": {"dribble": 30},
            "_nick_crop": _DummyImage(),
            "_stat_crops": (_DummyImage(), _DummyImage(), None),
            "_votes": {"score": [612]},
            "_debug_meta": {"frame": 3},
        }
        cleaned = nvs._clean_card_for_store(card)
        self.assertEqual(cleaned["actor_id"], 1002)
        self.assertEqual(cleaned["score"], 612)
        self.assertEqual(cleaned["stat_caps"], {"dribble": 30})
        for key in cleaned:
            self.assertFalse(str(key).startswith("_"), f"未剥离内部字段: {key}")
        # 必须可直接 JSON 序列化，不含任何 PIL Image 引用
        dumped = json.dumps(cleaned, ensure_ascii=False)
        self.assertIn("1002", dumped)


class TestDashboardServerSecurityAndRobustness(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        tmp = self._tmp.name
        self._orig_attrs = {
            "DATA_DIR": ds.DATA_DIR,
            "RUNS_DIR": ds.RUNS_DIR,
            "ARCHIVE_DIR": ds.ARCHIVE_DIR,
            "DASHBOARD_DATA_DIR": ds.DASHBOARD_DATA_DIR,
            "DETAILED_RUNS_FILE": ds.DETAILED_RUNS_FILE,
            "NOTE_POOL_FILE": ds.NOTE_POOL_FILE,
            "EQUIP_POOL_FILE": ds.EQUIP_POOL_FILE,
            "DAILY_QUEUE_FILE": ds.DAILY_QUEUE_FILE,
            "ACCOUNT_STATE_MD": ds.ACCOUNT_STATE_MD,
        }
        ds.DATA_DIR = os.path.join(tmp, "data")
        ds.RUNS_DIR = os.path.join(tmp, "data", "runs")
        ds.ARCHIVE_DIR = os.path.join(tmp, "data", "runs", "archive")
        ds.DASHBOARD_DATA_DIR = os.path.join(tmp, "dash_data")
        ds.DETAILED_RUNS_FILE = os.path.join(tmp, "data", "runs", "detailed_runs.json")
        ds.NOTE_POOL_FILE = os.path.join(tmp, "data", "note_pool.json")
        ds.EQUIP_POOL_FILE = os.path.join(tmp, "data", "equip_pool.json")
        ds.DAILY_QUEUE_FILE = os.path.join(tmp, "data", "daily_queue.json")
        ds.ACCOUNT_STATE_MD = os.path.join(tmp, "account_state.md")
        os.makedirs(ds.ARCHIVE_DIR, exist_ok=True)
        os.makedirs(ds.DASHBOARD_DATA_DIR, exist_ok=True)

        self.engine = ds.DashboardEngine()
        self.live_mon = ds.LiveMonitor(self.engine)
        self.handler_cls = ds.make_handler(self.engine, self.live_mon)
        self.server = ds.ThreadingHTTPServer(("127.0.0.1", 0), self.handler_cls)
        self.port = int(self.server.server_address[1])
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        for k, v in self._orig_attrs.items():
            setattr(ds, k, v)
        self._tmp.cleanup()

    def _request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        hdrs = dict(headers or {})
        if "Host" not in hdrs:
            hdrs["Host"] = f"127.0.0.1:{self.port}"
        try:
            conn.request(method, path, body=body, headers=hdrs)
            resp = conn.getresponse()
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw)
        finally:
            conn.close()

    def test_host_header_blocks_dns_rebinding(self) -> None:
        for bad_host in (
            f"evil.com:{self.port}",
            "127.0.0.1.evil.com",
            "127.0.0.1@evil.com",
            "0.0.0.0:8765",
            "",
        ):
            st_get, d_get = self._request("GET", "/api/hud-config", headers={"Host": bad_host})
            self.assertEqual(st_get, 403, f"GET 应拦截 Host={bad_host!r}")
            self.assertFalse(d_get.get("ok"))

            st_post, d_post = self._request(
                "POST",
                "/api/hud-config",
                body=b"{}",
                headers={"Host": bad_host, "Content-Type": "application/json"},
            )
            self.assertEqual(st_post, 403, f"POST 应拦截 Host={bad_host!r}")
            self.assertFalse(d_post.get("ok"))

        for ok_host in (f"127.0.0.1:{self.port}", f"localhost:{self.port}", "localhost", f"[::1]:{self.port}"):
            st_ok, _ = self._request("GET", "/api/hud-config", headers={"Host": ok_host})
            self.assertEqual(st_ok, 200, f"应放行本机 Host={ok_host!r}")

    def test_csrf_headers_block_cross_site_post(self) -> None:
        # 1. 外部 Origin -> 403
        st1, d1 = self._request(
            "POST",
            "/api/hud-config",
            body=b"{}",
            headers={"Origin": "https://evil.com", "Content-Type": "application/json"},
        )
        self.assertEqual(st1, 403)
        self.assertFalse(d1.get("ok"))

        # 2. Origin: null -> 403
        st2, _ = self._request(
            "POST",
            "/api/hud-config",
            body=b"{}",
            headers={"Origin": "null", "Content-Type": "application/json"},
        )
        self.assertEqual(st2, 403)

        # 3. 不同端口的本地 Origin（含隐式 80 端口 http://localhost）-> 403
        other_port = self.port + 1 if self.port < 65000 else self.port - 1
        st3, _ = self._request(
            "POST",
            "/api/hud-config",
            body=b"{}",
            headers={"Origin": f"http://127.0.0.1:{other_port}", "Content-Type": "application/json"},
        )
        self.assertEqual(st3, 403)

        if self.port != 80:
            st3b, _ = self._request(
                "POST",
                "/api/hud-config",
                body=b"{}",
                headers={"Origin": "http://localhost", "Content-Type": "application/json"},
            )
            self.assertEqual(st3b, 403)

        # 4. 外部 Referer -> 403
        st4, _ = self._request(
            "POST",
            "/api/hud-config",
            body=b"{}",
            headers={"Referer": "https://evil.com/csrf.html", "Content-Type": "application/json"},
        )
        self.assertEqual(st4, 403)

        # 5. 无 Origin/Referer 但 Sec-Fetch-Site: cross-site -> 403
        st5, _ = self._request(
            "POST",
            "/api/hud-config",
            body=b"{}",
            headers={"Sec-Fetch-Site": "cross-site", "Content-Type": "application/json"},
        )
        self.assertEqual(st5, 403)

        # 6. 同源 Origin + Referer -> 200
        st6, d6 = self._request(
            "POST",
            "/api/hud-config",
            body=b"{}",
            headers={
                "Origin": f"http://127.0.0.1:{self.port}",
                "Referer": f"http://127.0.0.1:{self.port}/",
                "Sec-Fetch-Site": "same-origin",
                "Content-Type": "application/json",
            },
        )
        self.assertEqual(st6, 200)
        self.assertTrue(d6.get("ok"))

    def test_post_invalid_json_oversized_body_bad_int_and_internal_error(self) -> None:
        # 1. 空 body POST 保持兼容
        st_empty, d_empty = self._request("POST", "/api/notes/clear-visual", body=b"")
        self.assertEqual(st_empty, 200)
        self.assertIn("ok", d_empty)

        # 2. 非法 JSON -> 400
        st_bad_json, d_bad_json = self._request(
            "POST",
            "/api/hud-config",
            body=b"{invalid_json",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad_json, 400)
        self.assertFalse(d_bad_json.get("ok"))

        # 3. 非对象 JSON（如数组）-> 400
        st_arr, d_arr = self._request(
            "POST",
            "/api/hud-config",
            body=b"[1, 2, 3]",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_arr, 400)
        self.assertFalse(d_arr.get("ok"))

        # 4. 超长 Body (> 64KB) -> 413
        oversized = json.dumps({"pad": "x" * 70000}).encode("utf-8")
        st_big, d_big = self._request(
            "POST",
            "/api/hud-config",
            body=oversized,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_big, 413)
        self.assertFalse(d_big.get("ok"))

        # 5. 非法 int 参数（如 level="abc"）-> 400 且不崩线程
        st_bad_int, d_bad_int = self._request(
            "POST",
            "/api/equips/override",
            body=json.dumps({"cfg_id": 11002, "owned": True, "level": "abc"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad_int, 400)
        self.assertFalse(d_bad_int.get("ok"))

        # 6. 非法 float 参数 -> 400
        st_bad_float, _ = self._request(
            "POST",
            "/api/equips/live-scan/start",
            body=json.dumps({"interval_sec": "not-a-float"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(st_bad_float, 400)

        # 7. 未预期异常统一返回脱敏 500 JSON，不泄露敏感细节
        with patch.object(self.engine, "refresh_all", side_effect=RuntimeError("SECRET_INTERNAL_TRACE")):
            st_500, d_500 = self._request("POST", "/api/refresh", body=b"")
        self.assertEqual(st_500, 500)
        self.assertFalse(d_500.get("ok"))
        self.assertNotIn("SECRET_INTERNAL_TRACE", json.dumps(d_500))

        # 服务线程依然健康
        st_after, _ = self._request("GET", "/api/hud-config")
        self.assertEqual(st_after, 200)

    def test_handler_setup_sets_socket_timeout_and_tolerates_mock_socket(self) -> None:
        recorded = []

        class _GoodSock:
            def settimeout(self, val: float) -> None:
                recorded.append(val)

            def makefile(self, *_args, **_kwargs):
                return None

        class _NoTimeoutSock:
            def makefile(self, *_args, **_kwargs):
                return None

        class _DummyHandler(self.handler_cls):
            def __init__(self, conn) -> None:
                self.connection = conn
                self.rfile = None
                self.wfile = None

        h1 = _DummyHandler(_GoodSock())
        with patch.object(ds.BaseHTTPRequestHandler, "setup", return_value=None):
            h1.setup()
        self.assertEqual(recorded, [15.0])

        h2 = _DummyHandler(_NoTimeoutSock())
        with patch.object(ds.BaseHTTPRequestHandler, "setup", return_value=None):
            h2.setup()


class TestFrontendAndWorkerHardening(unittest.TestCase):
    def test_app_js_syntax_and_bugfixes(self) -> None:
        js_dir = os.path.join(ROOT_DIR, "dashboard", "js")
        js_files = sorted(os.path.join(js_dir, fn) for fn in os.listdir(js_dir) if fn.endswith(".js"))
        self.assertTrue(js_files)

        all_src_parts: list[str] = []
        node_bin = shutil.which("node")
        for path in js_files:
            with open(path, "r", encoding="utf-8") as f:
                part = f.read()
            all_src_parts.append(part)
            if node_bin:
                chk = subprocess.run(
                    [node_bin, "--input-type=module", "--check"],
                    input=part,
                    capture_output=True,
                    text=True,
                    timeout=10,
                )
                self.assertEqual(chk.returncode, 0, f"{os.path.basename(path)} 语法检查失败: {chk.stderr}")

        src = "\n".join(all_src_parts)
        self.assertNotIn("startLivePoll", src)
        self.assertIn("startLiveLoop()", src)
        self.assertIn("&#39;", src)
        self.assertIn("_clearEquipLiveTimer()", src)
        self.assertIn("_clearNoteLiveTimer()", src)

        if node_bin:
            # 抽取 esc() 在 Node 中真实测试单引号等 5 个字符转义
            m = re.search(r"(?:export\s+)?(function esc\(str\)\s*\{[\s\S]*?\n\s*\})", src)
            self.assertIsNotNone(m)
            js_test = (
                m.group(1)
                + "\nconst out = esc(\"a'b\\\"c<d>&e\");"
                + "\nif (out !== 'a&#39;b&quot;c&lt;d&gt;&amp;e') { throw new Error('esc mismatch: ' + out); }"
            )
            res = subprocess.run([node_bin, "-e", js_test], capture_output=True, text=True, timeout=10)
            self.assertEqual(res.returncode, 0, res.stderr)

    def test_worker_p0_fixes_with_real_node_esm(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("系统未安装 node，跳过 Worker ESM 专项验证")

        worker_js = os.path.join(ROOT_DIR, "packaging", "worker", "index.js")
        if not os.path.isfile(worker_js):
            worker_js = os.path.join(ROOT_DIR, "worker", "index.js")
        self.assertTrue(os.path.isfile(worker_js), f"未找到 worker/index.js: {worker_js}")
        chk = subprocess.run([node_bin, "--check", worker_js], capture_output=True, text=True, timeout=10)
        self.assertEqual(chk.returncode, 0, f"worker/index.js 语法检查失败: {chk.stderr}")

        js_script = r"""
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const mod = await import(pathToFileURL(process.env.WORKER_JS_PATH).href);
const worker = mod.default;

function createMockD1({ failStats = false } = {}) {
  const slots = new Map();
  const seenSql = [];
  return {
    slots,
    seenSql,
    prepare(sql) {
      const norm = sql.replace(/\s+/g, " ").trim();
      seenSql.push(norm);
      return {
        _sql: norm,
        _args: [],
        bind(...args) {
          this._args = args;
          return this;
        },
        async first() {
          if (this._sql.startsWith("SELECT") && this._sql.includes("FROM sync_slots")) {
            return slots.get(this._args[0]) || null;
          }
          return null;
        },
        async run() {
          if (this._sql.startsWith("INSERT INTO sync_slots")) {
            const [sid, b64, sz, upd] = this._args;
            slots.set(sid, { slot_id: sid, version: 1, payload_b64: b64, size_bytes: sz, updated_at: upd });
            return { success: true, meta: { changes: 1 } };
          }
          if (this._sql.startsWith("DELETE FROM sync_slots")) {
            const [cutoff] = this._args;
            let removed = 0;
            for (const [k, v] of slots.entries()) {
              if (String(v.updated_at) < String(cutoff)) {
                slots.delete(k);
                removed += 1;
              }
            }
            return { success: true, meta: { changes: removed } };
          }
          return { success: true, meta: { changes: 0 } };
        },
      };
    },
    async batch(stmts) {
      if (failStats && stmts.some((s) => s._sql.startsWith("SELECT"))) {
        throw new Error("D1_QUERY_BOOM");
      }
      const out = [];
      for (const s of stmts) {
        if (s._sql.startsWith("DELETE")) {
          await s.run();
        }
        out.push({ results: [] });
      }
      return out;
    },
  };
}

// 1. /api/feedback 多字节 UTF-8 超过 420 KB 应被 413 拦截（即使 rawText.length < 420*1024）
{
  const chineseStr = "篮".repeat(145000); // 145000 chars (< 430080), 435000 UTF-8 bytes (> 430080)
  const body = JSON.stringify({ title: "t", description: chineseStr });
  assert.ok(body.length < 420 * 1024);
  assert.ok(new TextEncoder().encode(body).byteLength > 420 * 1024);
  const resp = await worker.fetch(
    new Request("https://worker.test/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.1.0.1" },
      body,
    }),
    {},
    {}
  );
  assert.equal(resp.status, 413);
}

// 2. /api/feedback 数组 JSON 体应返回 400
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.1.0.2" },
      body: JSON.stringify([{ title: "x" }]),
    }),
    {},
    {}
  );
  assert.equal(resp.status, 400);
}

// 3. APP_KEY 错误应返回 403，正确则继续进入校验（无标题返回 400）
{
  const envKey = { APP_KEY: "secret-app-key" };
  const rBad = await worker.fetch(
    new Request("https://worker.test/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-App-Key": "wrong-key", "CF-Connecting-IP": "10.1.0.3" },
      body: JSON.stringify({ title: "ok" }),
    }),
    envKey,
    {}
  );
  assert.equal(rBad.status, 403);

  const rGood = await worker.fetch(
    new Request("https://worker.test/api/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-App-Key": "secret-app-key", "CF-Connecting-IP": "10.1.0.3" },
      body: JSON.stringify({ title: "" }),
    }),
    envKey,
    {}
  );
  assert.equal(rGood.status, 400);
}

// 4. handleStatsRequest 数据库报错时返回 500 JSON，且不抛出未捕获异常
{
  const dbFail = createMockD1({ failStats: true });
  const resp = await worker.fetch(
    new Request("https://worker.test/stats", {
      method: "GET",
      headers: { "X-Stats-Key": "stats-secret" },
    }),
    { STATS_KEY: "stats-secret", STATS_DB: dbFail },
    {}
  );
  assert.equal(resp.status, 500);
  const data = await resp.json();
  assert.equal(data.ok, false);
  assert.equal(data.error, "stats_query_error");
}

// 5. 严格 Base64 校验 + 180 天陈旧槽位自动清理
{
  assert.equal(mod.isValidBase64("YWJjZA=="), true);
  assert.equal(mod.isValidBase64("YWJj"), true);
  assert.equal(mod.isValidBase64("YWJjZ==="), false);
  assert.equal(mod.isValidBase64("abc"), false);
  assert.equal(mod.isValidBase64("ab_cd-ef"), false);

  const db = createMockD1();
  const staleSlot = "a".repeat(64);
  const freshSlot = "b".repeat(64);
  const putSlot = "c".repeat(64);
  const oldDate = new Date(Date.now() - 185 * 86400 * 1000).toISOString();
  const newDate = new Date(Date.now() - 5 * 86400 * 1000).toISOString();
  db.slots.set(staleSlot, { slot_id: staleSlot, version: 1, payload_b64: "YWJjZA==", size_bytes: 8, updated_at: oldDate });
  db.slots.set(freshSlot, { slot_id: freshSlot, version: 1, payload_b64: "YWJjZA==", size_bytes: 8, updated_at: newDate });

  const badPut = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.1.0.4" },
      body: JSON.stringify({ slot_id: putSlot, base_version: 0, payload_b64: "bad=b64=" }),
    }),
    { STATS_DB: db },
    {}
  );
  assert.equal(badPut.status, 400);
  assert.equal((await badPut.json()).error, "invalid_payload_b64");

  mod.resetSyncRateLimits();
  const okPut = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.1.0.4" },
      body: JSON.stringify({ slot_id: putSlot, base_version: 0, payload_b64: "YWJjZA==" }),
    }),
    { STATS_DB: db },
    {}
  );
  assert.equal(okPut.status, 200);
  assert.equal(db.slots.has(staleSlot), false, "超过 180 天的陈旧槽位应被自动清理");
  assert.equal(db.slots.has(freshSlot), true, "未过期槽位应保留");
}

// 6. /manifest.json 记录日活时不再写入死表 app_daily_summary
{
  const db = createMockD1();
  const origFetch = globalThis.fetch;
  globalThis.fetch = async () => new Response(JSON.stringify({ version: "0.14.1" }), { status: 200 });
  try {
    const resp = await worker.fetch(
      new Request("https://worker.test/manifest.json", {
        method: "GET",
        headers: { "User-Agent": "HoopCoach-Updater/0.14.1", "CF-Connecting-IP": "10.1.0.5" },
      }),
      { GITHUB_REPO: "EjuneG/HoopCoach", STATS_DB: db },
      {}
    );
    assert.equal(resp.status, 200);
    assert.equal(db.seenSql.some((s) => s.includes("app_daily_summary")), false);
  } finally {
    globalThis.fetch = origFetch;
  }
}

console.log("WORKER_P0_OK");
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", js_script],
            env={**os.environ, "WORKER_JS_PATH": worker_js},
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Worker P0 测试失败:\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}")
        self.assertIn("WORKER_P0_OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
