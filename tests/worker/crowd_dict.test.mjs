/**
 * Cloudflare Worker 玩家共享匿名词典与暗改雷达 v1 (`/api/dict/*`) 全覆盖 ESM 测试
 *
 * 用法：
 *   node tests/worker/crowd_dict.test.mjs
 */

import assert from "node:assert/strict";
import crypto from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";

import { createMockD1 } from "./d1_mock.mjs";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const repoWorkerPath = path.resolve(__dirname, "..", "..", "packaging", "worker", "index.js");
const publicWorkerPath = path.resolve(__dirname, "..", "..", "worker", "index.js");
const defaultWorkerPath = fs.existsSync(repoWorkerPath) ? repoWorkerPath : publicWorkerPath;
const workerPath = process.env.WORKER_JS_PATH || defaultWorkerPath;
const mod = await import(pathToFileURL(workerPath).href);
const worker = mod.default;

function createMockEdgeCache() {
  const store = new Map();
  let matchCalls = 0;
  let putCalls = 0;
  let deleteCalls = 0;
  return {
    store,
    get stats() {
      return { matchCalls, putCalls, deleteCalls };
    },
    async match(req) {
      matchCalls += 1;
      const key = typeof req === "string" ? req : req.url;
      const hit = store.get(key);
      return hit ? hit.clone() : undefined;
    },
    async put(req, resp) {
      putCalls += 1;
      const key = typeof req === "string" ? req : req.url;
      store.set(key, resp.clone());
    },
    async delete(req) {
      deleteCalls += 1;
      const key = typeof req === "string" ? req : req.url;
      return store.delete(key);
    },
  };
}

function makeObserveItem(overrides = {}) {
  return {
    obs_key: "store:blizzard:31299",
    obs_kind: "store_diff",
    chapter_family: "blizzard",
    clean_grade: "gold",
    conflict_local: 0,
    payload: {
      item_id: 31299,
      round: 18,
      price_paid: 120,
      price_clean: true,
      stat_deltas: { "101": 18, "102": 18 },
      ppa_bucket: 2,
      ppa_pct: 20,
      eff66_s2: 0,
      mult_num: 120,
      mult_den: 100,
      base_lo: 15,
      base_hi: 15,
      clean_stat: true,
      clean_ps: true,
    },
    ...overrides,
  };
}

function makeObserveBody(overrides = {}) {
  return {
    schema: 1,
    app_version: "0.32.1",
    dict_version: "0",
    device_hash: "0123456789abcdef",
    items: [makeObserveItem()],
    ...overrides,
  };
}

const origCaches = globalThis.caches;
const origDateNow = Date.now;
let fakeNow = Date.parse("2026-12-28T06:00:00.000Z"); // 北京时间 2026-12-28 14:00:00
Date.now = () => fakeNow;

try {
  mod.resetDictRateLimits();

  // ==========================================================================
  // 1. /health 与 / 包含 dict_enabled，OPTIONS CORS 支持 PUT & If-None-Match
  // ==========================================================================
  {
    const db = createMockD1();
    const rWithDb = await worker.fetch(
      new Request("https://worker.test/health", { method: "GET" }),
      { STATS_DB: db },
      {}
    );
    assert.equal(rWithDb.status, 200);
    const d1 = await rWithDb.json();
    assert.equal(d1.ok, true);
    assert.equal(d1.dict_enabled, true);
    assert.equal(d1.sync_enabled, true);

    const rNoDb = await worker.fetch(
      new Request("https://worker.test/", { method: "GET" }),
      {},
      {}
    );
    assert.equal(rNoDb.status, 200);
    const d2 = await rNoDb.json();
    assert.equal(d2.dict_enabled, false);

    const rOpt = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "OPTIONS" }),
      { STATS_DB: db },
      {}
    );
    assert.equal(rOpt.status, 204);
    assert.ok((rOpt.headers.get("Access-Control-Allow-Methods") || "").includes("PUT"));
    assert.ok((rOpt.headers.get("Access-Control-Allow-Headers") || "").includes("If-None-Match"));
  }

  // ==========================================================================
  // 2. Canonical JSON & SHA-256 与 Python 规范字节级一致
  // ==========================================================================
  {
    const unordered = {
      sha256: "f".repeat(64),
      z_key: 1,
      a_key: { d: "雪原专属饮料", b: 2, a: [3, { y: true, x: null }] },
    };
    const canonical = mod.canonicalOverlayJson(unordered);
    assert.equal(
      canonical,
      '{"a_key":{"a":[3,{"x":null,"y":true}],"b":2,"d":"雪原专属饮料"},"z_key":1}'
    );
    const expectedSha = crypto.createHash("sha256").update(Buffer.from(canonical, "utf8")).digest("hex");
    const gotSha = await mod.computeOverlaySha256(unordered);
    assert.equal(gotSha, expectedSha);
    assert.match(gotSha, /^[0-9a-f]{64}$/);
  }

  // ==========================================================================
  // 3. GET /api/dict/overlay.json：空表默认值、SHA-256 自洽、ETag/304、缓存命中、零访客表写入
  // ==========================================================================
  {
    const edgeCache = createMockEdgeCache();
    globalThis.caches = { default: edgeCache };

    const db = createMockD1();
    const env = { STATS_DB: db, STATS_KEY: "admin-secret-999" };

    const r1 = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", {
        method: "GET",
        headers: {
          "User-Agent": "HoopCoach-Updater/0.32.1",
          "CF-Connecting-IP": "198.51.100.1",
        },
      }),
      env,
      {}
    );
    assert.equal(r1.status, 200);
    assert.equal(r1.headers.get("Cache-Control"), "public, max-age=300");
    assert.equal(r1.headers.get("X-HoopCoach-Cache"), "MISS");
    const etag1 = r1.headers.get("ETag");
    const data1 = await r1.json();
    assert.equal(data1.schema, 1);
    assert.equal(data1.dict_version, "0");
    assert.equal(data1.ingest_enabled, true);
    assert.equal(data1.min_client_version, "0.32.0");
    assert.deepEqual(data1.store_items, { blizzard: {}, ch5: {} });
    assert.deepEqual(data1.blizzard_gashapon, {});
    const recomputed = await mod.computeOverlaySha256(data1);
    assert.equal(data1.sha256, recomputed);
    assert.equal(etag1, `"${recomputed}"`);

    // 确认零写 D1、绝不触碰任何访客统计表
    for (const sql of db.seenSql) {
      assert.equal(/^\s*(INSERT|UPDATE|DELETE)\b/i.test(sql), false, `overlay GET 不得写库: ${sql}`);
      assert.equal(/visitors|site_daily_events/i.test(sql), false, `overlay GET 不得写访客表: ${sql}`);
    }

    // 第二次命中边缘缓存且不再查询 D1
    const sqlCountBefore = db.seenSql.length;
    const r2 = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }),
      env,
      {}
    );
    assert.equal(r2.status, 200);
    assert.equal(r2.headers.get("X-HoopCoach-Cache"), "HIT");
    assert.equal(r2.headers.get("ETag"), etag1);
    assert.equal(db.seenSql.length, sqlCountBefore, "缓存 HIT 不应回源查 D1");

    // If-None-Match 匹配（引号、无引号、W/ 前缀、列表）均返回 304
    for (const inm of [etag1, recomputed, `W/${etag1}`, `"other", ${etag1}`]) {
      const r304 = await worker.fetch(
        new Request("https://worker.test/api/dict/overlay.json", {
          method: "GET",
          headers: { "If-None-Match": inm },
        }),
        env,
        {}
      );
      assert.equal(r304.status, 304, `If-None-Match=${inm} 应返回 304`);
      assert.equal(r304.headers.get("ETag"), etag1);
      assert.equal(r304.headers.get("Cache-Control"), "public, max-age=300");
      assert.equal(r304.headers.get("Access-Control-Allow-Origin"), "*");
      assert.equal(await r304.text(), "");
    }

    // 未绑定 STATS_DB 且无 global caches 时同样优雅返回默认空表
    globalThis.caches = undefined;
    const rNoDb = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }),
      {},
      {}
    );
    assert.equal(rNoDb.status, 200);
    const noDbData = await rNoDb.json();
    assert.equal(noDbData.sha256, recomputed);

    // 非法 HTTP Method 返回 405
    const r405 = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "POST" }),
      env,
      {}
    );
    assert.equal(r405.status, 405);
  }

  // ==========================================================================
  // 4. POST /api/dict/observe：鉴权、白名单拒收、敏感信息拦截、大小上限、限流、去重、熔断、旧版拦截
  // ==========================================================================
  {
    mod.resetDictRateLimits();
    const db = createMockD1();
    const env = {
      STATS_DB: db,
      APP_KEY: "app-secret-123",
      STATS_KEY: "admin-secret-456",
      STATS_SALT: "salt-xyz",
    };

    // 4.1 X-App-Key 错误/缺失 -> 403
    {
      const rNoKey = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.1.0.1" },
          body: JSON.stringify(makeObserveBody()),
        }),
        env,
        {}
      );
      assert.equal(rNoKey.status, 403);

      const rBadKey = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "wrong-key",
            "CF-Connecting-IP": "10.1.0.1",
          },
          body: JSON.stringify(makeObserveBody()),
        }),
        env,
        {}
      );
      assert.equal(rBadKey.status, 403);
    }

    // 4.2 Body > 16KB -> 413（Content-Length 与实际字节数双检）
    {
      const bigBody = JSON.stringify({
        ...makeObserveBody(),
        items: [makeObserveItem({ payload: { title: "a".repeat(17000) } })],
      });
      assert.ok(new TextEncoder().encode(bigBody).byteLength > 16384);
      const r413 = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": "10.1.0.2",
          },
          body: bigBody,
        }),
        env,
        {}
      );
      assert.equal(r413.status, 413);

      const r413Hdr = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Content-Length": "20000",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": "10.1.0.3",
          },
          body: "{}",
        }),
        env,
        {}
      );
      assert.equal(r413Hdr.status, 413);
    }

    // 4.3 严格白名单校验拒收 400（未知键、敏感路径/token、非法 obs_key、超 10 条、深度>3 等）
    {
      const badPayloads = [
        ["未知顶层键", { ...makeObserveBody(), uid: "12345" }],
        ["错误 schema", makeObserveBody({ schema: 2 })],
        ["非法 app_version", makeObserveBody({ app_version: "bad-ver" })],
        ["非法 device_hash", makeObserveBody({ device_hash: "ABCDEF0123456789" })],
        ["items 为空", makeObserveBody({ items: [] })],
        [
          "items 超 10 条",
          makeObserveBody({
            items: Array.from({ length: 11 }, (_, i) =>
              makeObserveItem({ obs_key: `store:blizzard:${31300 + i}` })
            ),
          }),
        ],
        [
          "item 含未知键",
          makeObserveBody({ items: [{ ...makeObserveItem(), extra_field: 1 }] }),
        ],
        [
          "非法 obs_key",
          makeObserveBody({ items: [makeObserveItem({ obs_key: "badprefix:blizzard:123" })] }),
        ],
        [
          "非法 obs_kind",
          makeObserveBody({ items: [makeObserveItem({ obs_kind: "random_hack" })] }),
        ],
        [
          "payload 含非白名单键 path",
          makeObserveBody({ items: [makeObserveItem({ payload: { path: "/tmp/a" } })] }),
        ],
        [
          "payload 含非白名单键 token",
          makeObserveBody({ items: [makeObserveItem({ payload: { token: "abc" } })] }),
        ],
        [
          "payload 含非白名单键 screenshot",
          makeObserveBody({ items: [makeObserveItem({ payload: { screenshot: "data" } })] }),
        ],
        [
          "payload 含 Windows 用户路径",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { reason: "from C:\\Users\\alice\\Desktop\\log.txt" },
              }),
            ],
          }),
        ],
        [
          "payload 含字面双反斜杠 Windows 路径",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { title: "C:\\\\Users\\\\alice\\\\log.txt" },
              }),
            ],
          }),
        ],
        [
          "payload 含 Linux 用户路径",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { title: "err /home/alice/game.log" },
              }),
            ],
          }),
        ],
        [
          "payload 含 macOS 用户路径",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { reason: "from /Users/alice/game.log" },
              }),
            ],
          }),
        ],
        [
          "payload 含 GitHub token",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { reason: "ghp_1234567890abcdef123456" },
              }),
            ],
          }),
        ],
        [
          "payload 含短 gho_ token",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { reason: "gho_short1" },
              }),
            ],
          }),
        ],
        [
          "payload 含短 Bearer token (6~15位)",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { title: "Bearer abcdef12" },
              }),
            ],
          }),
        ],
        [
          "payload 含 Authorization Basic 头",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { title: "Authorization: Basic dXNlcjpwYXNz" },
              }),
            ],
          }),
        ],
        [
          "payload 含裸 10 位数字 UID",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { title: "1001234567" },
              }),
            ],
          }),
        ],
        [
          "payload 含 ob_ 游戏账号",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { title: "ob_1001234567" },
              }),
            ],
          }),
        ],
        [
          "payload 含 wx_ openid",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { reason: "wx_abc_123" },
              }),
            ],
          }),
        ],
        [
          "payload 嵌套对象伪装标量 item_id",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { item_id: { role_id: "1001234567", openid: "wx_abc" } },
              }),
            ],
          }),
        ],
        [
          "payload local_expected 禁止对象",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { local_expected: { uid: "9999" } },
              }),
            ],
          }),
        ],
        [
          "payload local_expected 禁止布尔",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { local_expected: true },
              }),
            ],
          }),
        ],
        [
          "payload local_expected 字符串含裸 10 位 UID",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { local_expected: "uid=1001234567" },
              }),
            ],
          }),
        ],
        [
          "payload stat_deltas 含非 101..106 键",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { stat_deltas: { "107": 10 } },
              }),
            ],
          }),
        ],
        [
          "payload stat_deltas 含非整数值",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { stat_deltas: { "101": 15.5 } },
              }),
            ],
          }),
        ],
        [
          "payload stat_deltas 数值超界",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { stat_deltas: { "101": 2001 } },
              }),
            ],
          }),
        ],
        [
          "payload trans_id_list 超 16 元素",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { trans_id_list: Array.from({ length: 17 }, (_, i) => i + 1) },
              }),
            ],
          }),
        ],
        [
          "payload states_added 含非整数",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { states_added: ["101"] },
              }),
            ],
          }),
        ],
        [
          "payload round 类型错误 (bool)",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { round: true },
              }),
            ],
          }),
        ],
        [
          "payload confidence 超出 0..1",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { confidence: 1.5 },
              }),
            ],
          }),
        ],
        [
          "payload inferred_mode 拒收 other",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { inferred_mode: "other" },
              }),
            ],
          }),
        ],
        [
          "payload entity_kind 非枚举",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { entity_kind: "player" },
              }),
            ],
          }),
        ],
        [
          "payload tier_color 非枚举",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: { tier_color: "pink" },
              }),
            ],
          }),
        ],
        [
          "单条 payload > 2048 字节（合法强类型多字节超限）",
          makeObserveBody({
            items: [
              makeObserveItem({
                payload: {
                  title: "雪".repeat(120),
                  reason: "原".repeat(120),
                  local_conflict_reason: "商".repeat(120),
                  local_expected: "店".repeat(64),
                  item_id: 9007199254740001,
                  cfg_id: 9007199254740002,
                  entity_id: 9007199254740003,
                  round: 9007199254740004,
                  price: 9007199254740005,
                  price_paid: 9007199254740006,
                  gold_delta: 9007199254740007,
                  ps_delta: 9007199254740008,
                  ps_before: 9007199254740009,
                  ps_after: 9007199254740010,
                  ps_cap: 9007199254740011,
                  max_ps_delta: 9007199254740012,
                  ppa_bucket: 9007199254740013,
                  ppa_pct: 9007199254740014,
                  eff66_s2: 9007199254740015,
                  mult_num: 9007199254740016,
                  mult_den: 9007199254740017,
                  base_lo: 9007199254740018,
                  base_hi: 9007199254740019,
                  inferred_stat: 9007199254740020,
                  states_added: Array.from({ length: 16 }, (_, i) => 999999900 + i),
                  trans_id_list: Array.from({ length: 16 }, (_, i) => 999999800 + i),
                  stat_deltas: { "101": 1000, "102": 1000, "103": 1000, "104": 1000, "105": 1000, "106": 1000 },
                  prop_max_deltas: { "101": 1000, "102": 1000, "103": 1000, "104": 1000, "105": 1000, "106": 1000 },
                },
              }),
            ],
          }),
        ],
      ];

      let ipIdx = 10;
      for (const [label, badBody] of badPayloads) {
        ipIdx += 1;
        const resp = await worker.fetch(
          new Request("https://worker.test/api/dict/observe", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-App-Key": "app-secret-123",
              "CF-Connecting-IP": `10.2.0.${ipIdx}`,
            },
            body: JSON.stringify(badBody),
          }),
          env,
          {}
        );
        assert.equal(resp.status, 400, `[${label}] 应拒收返回 400，实际=${resp.status}`);
      }
      assert.equal(db.dictObservations.length, 0, "所有脏请求拒收后 D1 应保持 0 行");
    }

    // 4.4 未绑定 STATS_DB -> 503
    {
      const rNoDb = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": "10.3.0.1",
          },
          body: JSON.stringify(makeObserveBody()),
        }),
        { APP_KEY: "app-secret-123" },
        {}
      );
      assert.equal(rNoDb.status, 503);
    }

    // 4.5 正常上报 + 前导 v 归一化 + 无明文 IP + 同设备同日去重
    {
      const clientIp = "203.0.113.42";
      const body1 = makeObserveBody({
        app_version: "v0.32.1",
        device_hash: "1111111111111111",
        items: [
          makeObserveItem({
            obs_key: "store:blizzard:31299",
            payload: {
              ...makeObserveItem().payload,
              inferred_mode: "all_5",
              local_expected: "all_5:15",
            },
          }),
          makeObserveItem({
            obs_key: "gasha:blizzard:30053",
            obs_kind: "gasha_ocr",
            clean_grade: "silver",
            payload: {
              cfg_id: 30053,
              base_cfg_id: 10012,
              local_expected: 10012,
              upgrade_tier: 1,
              tier_color: "gold",
              confidence: 0.94,
              trans_id_list: [10012],
            },
          }),
        ],
      });

      const r1 = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": clientIp,
          },
          body: JSON.stringify(body1),
        }),
        env,
        {}
      );
      assert.equal(r1.status, 200);
      const d1 = await r1.json();
      assert.deepEqual(d1, {
        ok: true,
        accepted: 2,
        deduplicated: 0,
        ingest_enabled: true,
        dict_version: "0",
      });
      assert.equal(db.dictObservations.length, 2);
      assert.equal(db.dictObservations[0].app_version, "0.32.1");
      assert.match(db.dictObservations[0].ip_day_hash, /^[0-9a-f]{24}$/);
      assert.equal(JSON.stringify(db.dictObservations).includes(clientIp), false, "D1 绝不能存明文 IP");

      // 同设备同日重发 1 条旧 + 1 条新
      const body2 = makeObserveBody({
        app_version: "0.32.1",
        device_hash: "1111111111111111",
        items: [
          makeObserveItem({ obs_key: "store:blizzard:31299" }),
          makeObserveItem({
            obs_key: "unknown:state:600099",
            obs_kind: "unknown_id",
            chapter_family: "other",
            clean_grade: "info_only",
            payload: { entity_kind: "state", entity_id: 600099 },
          }),
        ],
      });
      const r2 = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": clientIp,
          },
          body: JSON.stringify(body2),
        }),
        env,
        {}
      );
      assert.equal(r2.status, 200);
      const d2 = await r2.json();
      assert.equal(d2.accepted, 1);
      assert.equal(d2.deduplicated, 1);
      assert.equal(db.dictObservations.length, 3);
    }

    // 4.6 独立 IP 限流 20 次/分 -> 第 21 次 429，其他 IP 不受影响
    {
      mod.resetDictRateLimits();
      for (let i = 0; i < 20; i++) {
        const r = await worker.fetch(
          new Request("https://worker.test/api/dict/observe", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-App-Key": "app-secret-123",
              "CF-Connecting-IP": "10.9.9.1",
            },
            body: JSON.stringify(makeObserveBody({ device_hash: "aaaaaaaaaaaaaaaa" })),
          }),
          env,
          {}
        );
        assert.equal(r.status, 200, `第 ${i + 1} 次应放行`);
      }
      const r21 = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": "10.9.9.1",
          },
          body: JSON.stringify(makeObserveBody({ device_hash: "aaaaaaaaaaaaaaaa" })),
        }),
        env,
        {}
      );
      assert.equal(r21.status, 429);

      const rOtherIp = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": "10.9.9.2",
          },
          body: JSON.stringify(makeObserveBody({ device_hash: "bbbbbbbbbbbbbbbb" })),
        }),
        env,
        {}
      );
      assert.equal(rOtherIp.status, 200);
    }

    // 4.7 老版本 < min_client_version 拦截不写库
    {
      const rowsBefore = db.dictObservations.length;
      for (const oldVer of ["0.31.9", "v0.31.0", "0.32.0-beta.1"]) {
        const rOld = await worker.fetch(
          new Request("https://worker.test/api/dict/observe", {
            method: "POST",
            headers: {
              "Content-Type": "application/json",
              "X-App-Key": "app-secret-123",
              "CF-Connecting-IP": "10.9.9.3",
            },
            body: JSON.stringify(
              makeObserveBody({
                app_version: oldVer,
                device_hash: "cccccccccccccccc",
              })
            ),
          }),
          env,
          {}
        );
        assert.equal(rOld.status, 200);
        const dOld = await rOld.json();
        assert.equal(dOld.ok, true);
        assert.equal(dOld.accepted, 0);
        assert.equal(dOld.deduplicated, 0);
        assert.equal(dOld.ingest_enabled, true);
        assert.equal(dOld.min_client_version, "0.32.0");
        assert.equal(dOld.reason, "client_version_too_old");
      }
      assert.equal(db.dictObservations.length, rowsBefore, "老版本拦截不得写库");
    }
  }

  // ==========================================================================
  // 5. GET /api/dict/candidates：越权 403、多设备/多 IP 聚合、排序、过滤
  // ==========================================================================
  {
    mod.resetDictRateLimits();
    const db = createMockD1();
    const env = { STATS_DB: db, STATS_KEY: "admin-key-789", STATS_SALT: "salt-agg" };

    // 5.1 越权 403（无 key、错 key、未配置 STATS_KEY）
    assert.equal(
      (await worker.fetch(new Request("https://worker.test/api/dict/candidates"), env, {})).status,
      403
    );
    assert.equal(
      (
        await worker.fetch(
          new Request("https://worker.test/api/dict/candidates", {
            headers: { "X-Stats-Key": "wrong" },
          }),
          env,
          {}
        )
      ).status,
      403
    );
    assert.equal(
      (
        await worker.fetch(
          new Request("https://worker.test/api/dict/candidates", {
            headers: { "X-Stats-Key": "admin-key-789" },
          }),
          { STATS_DB: db },
          {}
        )
      ).status,
      403
    );

    // 5.2 写入多设备、多 IP 样本（普通未知项 + 暗改冲突项 + 扭蛋 OCR 项）
    const posts = [
      // 暗改冲突项：2 台设备，2 个 IP，conflict_local = 1（应排最前）
      {
        ip: "198.51.100.11",
        body: makeObserveBody({
          app_version: "0.32.2",
          device_hash: "d100000000000001",
          items: [
            makeObserveItem({
              obs_key: "store:blizzard:31008",
              obs_kind: "store_diff",
              clean_grade: "gold",
              conflict_local: 1,
              payload: {
                item_id: 31008,
                base_lo: 25,
                base_hi: 25,
                local_conflict_reason: "per_stat_mismatch",
              },
            }),
          ],
        }),
      },
      {
        ip: "198.51.100.12",
        body: makeObserveBody({
          app_version: "0.32.1",
          device_hash: "d100000000000002",
          items: [
            makeObserveItem({
              obs_key: "store:blizzard:31008",
              obs_kind: "store_diff",
              clean_grade: "gold",
              conflict_local: true,
              payload: {
                item_id: 31008,
                base_lo: 25,
                base_hi: 25,
                local_conflict_reason: "per_stat_mismatch",
              },
            }),
          ],
        }),
      },
      // 普通未知商品：3 台设备，2 个 IP（共享同 IP 模拟网吧/校园网），conflict_local = 0
      {
        ip: "198.51.100.21",
        body: makeObserveBody({
          app_version: "0.32.1",
          device_hash: "d200000000000001",
          items: [makeObserveItem({ obs_key: "store:blizzard:31299", clean_grade: "gold" })],
        }),
      },
      {
        ip: "198.51.100.21",
        body: makeObserveBody({
          app_version: "0.32.1",
          device_hash: "d200000000000002",
          items: [makeObserveItem({ obs_key: "store:blizzard:31299", clean_grade: "silver" })],
        }),
      },
      {
        ip: "198.51.100.22",
        body: makeObserveBody({
          app_version: "0.32.2",
          device_hash: "d200000000000003",
          items: [makeObserveItem({ obs_key: "store:blizzard:31299", clean_grade: "gold" })],
        }),
      },
      // 扭蛋 OCR：1 台设备
      {
        ip: "198.51.100.31",
        body: makeObserveBody({
          app_version: "0.32.1",
          device_hash: "d300000000000001",
          items: [
            makeObserveItem({
              obs_key: "gasha:blizzard:30055",
              obs_kind: "gasha_ocr",
              clean_grade: "info_only",
              payload: { cfg_id: 30055, base_cfg_id: 10010, upgrade_tier: 2, confidence: 0.96 },
            }),
          ],
        }),
      },
    ];

    for (const p of posts) {
      const r = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: { "Content-Type": "application/json", "CF-Connecting-IP": p.ip },
          body: JSON.stringify(p.body),
        }),
        env,
        {}
      );
      assert.equal(r.status, 200);
    }

    // 5.3 查询全量候选并核验聚合、排序与 samples
    const rAll = await worker.fetch(
      new Request("https://worker.test/api/dict/candidates?days=14", {
        headers: { "X-Stats-Key": "admin-key-789" },
      }),
      env,
      {}
    );
    assert.equal(rAll.status, 200);
    const dAll = await rAll.json();
    assert.equal(dAll.ok, true);
    assert.equal(dAll.days, 14);
    assert.equal(dAll.active_overlay.dict_version, "0");
    assert.equal(dAll.candidates.length, 3);

    // 第 1 位必须是暗改冲突项（conflict_count=2 DESC）
    assert.equal(dAll.candidates[0].obs_key, "store:blizzard:31008");
    assert.equal(dAll.candidates[0].conflict_count, 2);
    assert.equal(dAll.candidates[0].distinct_devices, 2);
    assert.equal(dAll.candidates[0].distinct_ip_days, 2);
    assert.deepEqual(dAll.candidates[0].app_versions, ["0.32.2", "0.32.1"]);
    assert.equal(dAll.candidates[0].samples.length, 2);
    assert.equal(dAll.candidates[0].samples[0].payload.base_lo, 25);

    // 第 2 位是 3 设备 2 IP 的未知商品
    assert.equal(dAll.candidates[1].obs_key, "store:blizzard:31299");
    assert.equal(dAll.candidates[1].total_rows, 3);
    assert.equal(dAll.candidates[1].distinct_devices, 3);
    assert.equal(dAll.candidates[1].distinct_ip_days, 2);
    assert.equal(dAll.candidates[1].gold_count, 2);
    assert.equal(dAll.candidates[1].silver_count, 1);
    assert.equal(dAll.candidates[1].info_only_count, 0);

    // 第 3 位是 1 设备的扭蛋 OCR
    assert.equal(dAll.candidates[2].obs_key, "gasha:blizzard:30055");
    assert.equal(dAll.candidates[2].info_only_count, 1);

    // 5.4 conflict_only=1 过滤
    const rConflict = await worker.fetch(
      new Request("https://worker.test/api/dict/candidates?conflict_only=1", {
        headers: { "X-Stats-Key": "admin-key-789" },
      }),
      env,
      {}
    );
    assert.equal(rConflict.status, 200);
    const dConflict = await rConflict.json();
    assert.equal(dConflict.candidates.length, 1);
    assert.equal(dConflict.candidates[0].obs_key, "store:blizzard:31008");

    // 5.5 kind=gasha_ocr 与 sample_limit 过滤
    const rGasha = await worker.fetch(
      new Request("https://worker.test/api/dict/candidates?kind=gasha_ocr", {
        headers: { "X-Stats-Key": "admin-key-789" },
      }),
      env,
      {}
    );
    assert.equal(rGasha.status, 200);
    const dGasha = await rGasha.json();
    assert.equal(dGasha.candidates.length, 1);
    assert.equal(dGasha.candidates[0].obs_key, "gasha:blizzard:30055");

    const rSampleLim = await worker.fetch(
      new Request("https://worker.test/api/dict/candidates?obs_key=store:blizzard:31299&sample_limit=1", {
        headers: { "X-Stats-Key": "admin-key-789" },
      }),
      env,
      {}
    );
    assert.equal(rSampleLim.status, 200);
    const dSampleLim = await rSampleLim.json();
    assert.equal(dSampleLim.candidates.length, 1);
    assert.equal(dSampleLim.candidates[0].samples.length, 1);
  }

  // ==========================================================================
  // 6. PUT /api/dict/overlay：鉴权、超 256KB、脏结构拒收、发布清缓存、set_ingest、空词典回滚
  // ==========================================================================
  {
    mod.resetDictRateLimits();
    const edgeCache = createMockEdgeCache();
    globalThis.caches = { default: edgeCache };

    const db = createMockD1();
    const env = { STATS_DB: db, STATS_KEY: "overlay-admin-key" };

    // 6.1 越权 403
    assert.equal(
      (
        await worker.fetch(
          new Request("https://worker.test/api/dict/overlay", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: "{}",
          }),
          env,
          {}
        )
      ).status,
      403
    );
    assert.equal(
      (
        await worker.fetch(
          new Request("https://worker.test/api/dict/overlay", {
            method: "PUT",
            headers: { "Content-Type": "application/json", "X-Stats-Key": "overlay-admin-key" },
            body: "{}",
          }),
          { STATS_DB: db },
          {}
        )
      ).status,
      403
    );

    // 6.2 超 256KB 返 413
    {
      const huge = JSON.stringify({
        dict_version: "2026-12-28.99",
        notes: "x".repeat(270 * 1024),
        store_items: { blizzard: {}, ch5: {} },
        blizzard_gashapon: {},
      });
      assert.ok(new TextEncoder().encode(huge).byteLength > 262144);
      const r413 = await worker.fetch(
        new Request("https://worker.test/api/dict/overlay", {
          method: "PUT",
          headers: { "Content-Type": "application/json", "X-Stats-Key": "overlay-admin-key" },
          body: huge,
        }),
        env,
        {}
      );
      assert.equal(r413.status, 413);
    }

    // 6.3 脏结构拒收 400
    {
      const badOverlays = [
        [
          "未知顶层键",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: {}, ch5: {} },
            blizzard_gashapon: {},
            evil: true,
          },
        ],
        [
          "未知商店桶",
          {
            dict_version: "2026-12-28.1",
            store_items: { ch99: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店 item_id 非正整数",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "0": { name: "x", cat: "stat", orig_price: 50 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店 item_id 超过 9 位",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "1000000000": { name: "x", cat: "stat", orig_price: 50 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目缺少必填 cat",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "新饮料", orig_price: 100 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目缺少必填 orig_price",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "新饮料", cat: "stat" } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目 orig_price 超上限 2000",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "新饮料", cat: "stat", orig_price: 2001 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目未知键",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "新饮料", cat: "stat", orig_price: 100, hacked: 1 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目 ps_cap_delta 超上限 50",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "超纲甘薯", cat: "stat", orig_price: 60, ps_cap_delta: 51 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目 ps_cap_delta 低于下限 -50",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "超纲苦茶", cat: "stat", orig_price: 100, ps_cap_delta: -51 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目 ps_cap_delta 非整数",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "小数甘薯", cat: "stat", orig_price: 60, ps_cap_delta: 10.5 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目 mode 拒收 other",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "新饮料", cat: "stat", orig_price: 100, mode: "other" } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目 mode=single 缺少合法 stat (101..106)",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "单属性药", cat: "stat", orig_price: 80, mode: "single", stat: 0 } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目 tier 非枚举 T4",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: { "31299": { name: "新饮料", cat: "stat", orig_price: 100, tier: "T4" } }, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目含敏感路径",
          {
            dict_version: "2026-12-28.1",
            store_items: {
              blizzard: { "31299": { name: "新饮料", cat: "stat", orig_price: 100, desc: "from /home/alice/secret" } },
              ch5: {},
            },
            blizzard_gashapon: {},
          },
        ],
        [
          "商店条目 desc 含裸 10 位 UID",
          {
            dict_version: "2026-12-28.1",
            store_items: {
              blizzard: { "31299": { name: "新饮料", cat: "stat", orig_price: 100, desc: "by 1001234567" } },
              ch5: {},
            },
            blizzard_gashapon: {},
          },
        ],
        [
          "扭蛋 key 超出 30000..39999",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: {}, ch5: {} },
            blizzard_gashapon: { "29999": { base_cfg_id: 10001, upgrade_tier: 1 } },
          },
        ],
        [
          "扭蛋 base_cfg_id 超上限 99999",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: {}, ch5: {} },
            blizzard_gashapon: { "30053": { base_cfg_id: 100000, upgrade_tier: 1 } },
          },
        ],
        [
          "扭蛋 upgrade_tier 非法",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: {}, ch5: {} },
            blizzard_gashapon: { "30053": { base_cfg_id: 10001, upgrade_tier: 3 } },
          },
        ],
        [
          "扭蛋 tier_color 非枚举",
          {
            dict_version: "2026-12-28.1",
            store_items: { blizzard: {}, ch5: {} },
            blizzard_gashapon: { "30053": { base_cfg_id: 10001, upgrade_tier: 1, tier_color: "red" } },
          },
        ],
        [
          "notes 含敏感 token",
          {
            dict_version: "2026-12-28.1",
            notes: "ghp_1234567890abcdef123456",
            store_items: { blizzard: {}, ch5: {} },
            blizzard_gashapon: {},
          },
        ],
      ];

      for (const [label, bad] of badOverlays) {
        const r = await worker.fetch(
          new Request("https://worker.test/api/dict/overlay", {
            method: "PUT",
            headers: { "Content-Type": "application/json", "X-Stats-Key": "overlay-admin-key" },
            body: JSON.stringify(bad),
          }),
          env,
          {}
        );
        assert.equal(r.status, 400, `[${label}] 应拒收返回 400，实际=${r.status}`);
      }
    }

    // 6.4 先 GET 填满边缘缓存（空版本 "0"），再 PUT 发布新版 -> 立刻清缓存并更新 ETag
    const rBefore = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }),
      env,
      {}
    );
    assert.equal(rBefore.status, 200);
    const oldEtag = rBefore.headers.get("ETag");
    assert.equal(edgeCache.store.size, 1);

    const publishBody = {
      schema: 1,
      dict_version: "2026-12-28.1",
      ingest_enabled: true,
      min_client_version: "0.32.0",
      notes: "首批人工复核补录：雪原新商店道具 + 扭蛋 30053",
      store_items: {
        blizzard: {
          "31299": {
            name: "雪原特调饮料",
            cat: "stat",
            orig_price: 120,
            mode: "all_6",
            per_stat: 15,
            ppa_bucket: 2,
            uses_store_ppa: true,
            tier: "T1",
            desc: "全属性+15",
          },
          "31300": {
            cat: "stat",
            orig_price: 90,
            mode: "all_5",
            per_stat: 12,
            tier: "T2",
          },
          "31301": {
            name: "雪原小体药",
            cat: "stamina",
            orig_price: 50,
            ps: 20,
            max_ps: 10,
            tier: "T1",
          },
        },
        ch5: {
          "1999": {
            name: "单属性手账",
            cat: "stat",
            orig_price: 60,
            mode: "single",
            stat: 101,
            gain: 20,
            tier: "T2",
          },
        },
      },
      blizzard_gashapon: {
        "30053": {
          base_cfg_id: 10012,
          upgrade_tier: 1,
          name: "雪原进阶卡",
          tier_color: "gold",
          notes: "人工交叉验真",
        },
      },
    };
    const rPub = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "overlay-admin-key" },
        body: JSON.stringify(publishBody),
      }),
      env,
      {}
    );
    assert.equal(rPub.status, 200);
    const dPub = await rPub.json();
    assert.equal(dPub.ok, true);
    assert.equal(dPub.dict_version, "2026-12-28.1");
    assert.equal(dPub.ingest_enabled, true);
    assert.match(dPub.sha256, /^[0-9a-f]{64}$/);
    assert.equal(edgeCache.store.size, 0, "PUT 发布必须立即清除边缘缓存");

    // 紧接着带旧 ETag 请求 GET /api/dict/overlay.json，必须返 200 + 新版 + 新 ETag
    const rAfter = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", {
        method: "GET",
        headers: { "If-None-Match": oldEtag },
      }),
      env,
      {}
    );
    assert.equal(rAfter.status, 200);
    assert.equal(rAfter.headers.get("X-HoopCoach-Cache"), "MISS");
    const newEtag = rAfter.headers.get("ETag");
    assert.notEqual(newEtag, oldEtag);
    assert.equal(newEtag, `"${dPub.sha256}"`);
    const dAfter = await rAfter.json();
    assert.equal(dAfter.dict_version, "2026-12-28.1");
    assert.equal(dAfter.store_items.blizzard["31299"].per_stat, 15);
    assert.equal(dAfter.store_items.blizzard["31300"].mode, "all_5");
    assert.equal(dAfter.store_items.blizzard["31300"].name, "");
    assert.equal(dAfter.store_items.blizzard["31301"].ps, 20);
    assert.equal(dAfter.store_items.blizzard["31301"].max_ps, 10);
    assert.equal(dAfter.store_items.ch5["1999"].stat, 101);
    assert.equal(dAfter.blizzard_gashapon["30053"].base_cfg_id, 10012);
    assert.equal(await mod.computeOverlaySha256(dAfter), dAfter.sha256);

    // 6.5 便捷开关 set_ingest: false -> 保留原词典内容 + 熔断 observe
    fakeNow += 5000;
    const rDisable = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "overlay-admin-key" },
        body: JSON.stringify({
          action: "set_ingest",
          ingest_enabled: false,
          notes: "临时暂停上报排查边界",
        }),
      }),
      env,
      {}
    );
    assert.equal(rDisable.status, 200);
    const dDisable = await rDisable.json();
    assert.equal(dDisable.dict_version, "2026-12-28.2");
    assert.equal(dDisable.ingest_enabled, false);

    // 拉取 overlay 确认词条完整保留且 ingest_enabled = false
    const rGetDisabled = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }),
      env,
      {}
    );
    assert.equal(rGetDisabled.status, 200);
    const dGetDisabled = await rGetDisabled.json();
    assert.equal(dGetDisabled.ingest_enabled, false);
    assert.equal(dGetDisabled.store_items.blizzard["31299"].per_stat, 15);
    assert.equal(dGetDisabled.blizzard_gashapon["30053"].base_cfg_id, 10012);

    // 此时 POST /api/dict/observe 应立刻熔断、不写库
    const rHalted = await worker.fetch(
      new Request("https://worker.test/api/dict/observe", {
        method: "POST",
        headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.8.0.1" },
        body: JSON.stringify(makeObserveBody()),
      }),
      env,
      {}
    );
    assert.equal(rHalted.status, 200);
    assert.deepEqual(await rHalted.json(), {
      ok: true,
      accepted: 0,
      deduplicated: 0,
      ingest_enabled: false,
      dict_version: "2026-12-28.2",
    });
    assert.equal(db.dictObservations.length, 0);

    // 6.6 一键回滚空词典（dict_version 递增）并恢复 ingest_enabled = true
    fakeNow += 5000;
    const rRollback = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "overlay-admin-key" },
        body: JSON.stringify({
          schema: 1,
          dict_version: "2026-12-28.3",
          ingest_enabled: true,
          notes: "rollback to empty overlay",
          store_items: { blizzard: {}, ch5: {} },
          blizzard_gashapon: {},
        }),
      }),
      env,
      {}
    );
    assert.equal(rRollback.status, 200);
    const dRollback = await rRollback.json();
    assert.equal(dRollback.dict_version, "2026-12-28.3");

    // 核实历史版本已被置为 is_active = 0，仅最新空版本 active
    assert.equal(db.dictOverlays.get("2026-12-28.1").is_active, 0);
    assert.equal(db.dictOverlays.get("2026-12-28.2").is_active, 0);
    assert.equal(db.dictOverlays.get("2026-12-28.3").is_active, 1);

    const rEmptyAfter = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }),
      env,
      {}
    );
    assert.equal(rEmptyAfter.status, 200);
    const dEmptyAfter = await rEmptyAfter.json();
    assert.equal(dEmptyAfter.dict_version, "2026-12-28.3");
    assert.deepEqual(dEmptyAfter.store_items, { blizzard: {}, ch5: {} });
    assert.deepEqual(dEmptyAfter.blizzard_gashapon, {});
  }

  // ==========================================================================
  // 7. scheduled() 清理 > 60 天 dict_observations，保留 60 天内记录
  // ==========================================================================
  {
    const db = createMockD1();
    const env = { STATS_DB: db, STATS_KEY: "admin-secret-999" };
    const oldCreated = new Date(fakeNow - 61 * 86400 * 1000).toISOString();
    const keepCreated1 = new Date(fakeNow - 59 * 86400 * 1000).toISOString();
    const keepCreated2 = new Date(fakeNow - 1 * 86400 * 1000).toISOString();

    await db
      .prepare(
        "INSERT OR IGNORE INTO dict_observations " +
          "(obs_key, obs_kind, chapter_family, app_version, dict_version, device_hash, ip_day_hash, clean_grade, conflict_local, payload_json, day, created_at) " +
          "VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)"
      )
      .bind(
        "store:blizzard:31901",
        "unknown_id",
        "blizzard",
        "0.32.1",
        "0",
        "0000000000000001",
        "aaaaaaaaaaaaaaaaaaaaaaaa",
        "info_only",
        0,
        "{}",
        "2026-10-28",
        oldCreated
      )
      .run();

    await db
      .prepare(
        "INSERT OR IGNORE INTO dict_observations " +
          "(obs_key, obs_kind, chapter_family, app_version, dict_version, device_hash, ip_day_hash, clean_grade, conflict_local, payload_json, day, created_at) " +
          "VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)"
      )
      .bind(
        "store:blizzard:31902",
        "unknown_id",
        "blizzard",
        "0.32.1",
        "0",
        "0000000000000002",
        "bbbbbbbbbbbbbbbbbbbbbbbb",
        "info_only",
        0,
        "{}",
        "2026-10-30",
        keepCreated1
      )
      .run();

    await db
      .prepare(
        "INSERT OR IGNORE INTO dict_observations " +
          "(obs_key, obs_kind, chapter_family, app_version, dict_version, device_hash, ip_day_hash, clean_grade, conflict_local, payload_json, day, created_at) " +
          "VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11, ?12)"
      )
      .bind(
        "store:blizzard:31903",
        "store_diff",
        "blizzard",
        "0.32.1",
        "0",
        "0000000000000003",
        "cccccccccccccccccccccccc",
        "gold",
        0,
        "{}",
        "2026-12-27",
        keepCreated2
      )
      .run();

    assert.equal(db.dictObservations.length, 3);
    await worker.scheduled({}, env, {});
    assert.equal(db.dictObservations.length, 2, "应清理 61 天前记录并保留 59/1 天前记录");
    const remainingKeys = db.dictObservations.map((r) => r.obs_key).sort();
    assert.deepEqual(remainingKeys, ["store:blizzard:31902", "store:blizzard:31903"]);

    // 验证 candidates 分页截断标记 truncated 与 limit
    const rTrunc = await worker.fetch(
      new Request("https://worker.test/api/dict/candidates?days=90&limit=1", {
        method: "GET",
        headers: { "X-Stats-Key": "admin-secret-999" },
      }),
      env,
      {}
    );
    assert.equal(rTrunc.status, 200);
    const jTrunc = await rTrunc.json();
    assert.equal(jTrunc.limit, 1);
    assert.equal(jTrunc.truncated, true);
    assert.equal(jTrunc.candidates.length, 1);

    const rFull = await worker.fetch(
      new Request("https://worker.test/api/dict/candidates?days=90&limit=10", {
        method: "GET",
        headers: { "X-Stats-Key": "admin-secret-999" },
      }),
      env,
      {}
    );
    assert.equal(rFull.status, 200);
    const jFull = await rFull.json();
    assert.equal(jFull.limit, 10);
    assert.equal(jFull.truncated, false);
    assert.equal(jFull.candidates.length, 2);
  }

  // -----------------------------------------------------------------
  // 13. store_ocr 上报白名单与随机区间 overlay schema:1 校验
  // -----------------------------------------------------------------
  {
    const db = createMockD1();
    const env = { STATS_DB: db, STATS_KEY: "admin-secret-999" };
    const rOcrOk = await worker.fetch(
      new Request("https://worker.test/api/dict/observe", {
        method: "POST",
        headers: { "Content-Type": "application/json", "CF-Connecting-IP": "198.51.100.77" },
        body: JSON.stringify({
          schema: 1,
          app_version: "0.33.0",
          dict_version: "2026.12.28.1",
          device_hash: "1122334455667788",
          items: [
            {
              obs_key: "store:blizzard:39216",
              obs_kind: "store_ocr",
              chapter_family: "blizzard",
              clean_grade: "gold",
              conflict_local: 0,
              payload: {
                item_id: 39216,
                name: "测试昆布汁",
                cat: "stat",
                mode: "random_1",
                gain: 55,
                gain_min: 30,
                gain_max: 80,
                orig_price: 50,
                uses_store_ppa: true,
                ppa_bucket: 4,
                is_probabilistic: true,
                confidence: 0.96,
                reason: "random_1_range",
                round: 6,
              },
            },
          ],
        }),
      }),
      env,
      {}
    );
    assert.equal(rOcrOk.status, 200);
    const jOcrOk = await rOcrOk.json();
    assert.equal(jOcrOk.accepted, 1);

    // 拒绝 store_ocr 非法 cat 枚举
    const rOcrBadCat = await worker.fetch(
      new Request("https://worker.test/api/dict/observe", {
        method: "POST",
        headers: { "Content-Type": "application/json", "CF-Connecting-IP": "198.51.100.78" },
        body: JSON.stringify({
          schema: 1,
          app_version: "0.33.0",
          dict_version: "2026.12.28.1",
          device_hash: "1122334455667789",
          items: [
            {
              obs_key: "store:blizzard:39216",
              obs_kind: "store_ocr",
              chapter_family: "blizzard",
              clean_grade: "gold",
              conflict_local: 0,
              payload: {
                item_id: 39216,
                name: "测试昆布汁",
                cat: "invalid_cat",
                mode: "random_1",
                confidence: 0.96,
              },
            },
          ],
        }),
      }),
      env,
      {}
    );
    assert.equal(rOcrBadCat.status, 400);

    // PUT /api/dict/overlay 放行 gain_min / gain_max / is_probabilistic 并拦截非法区间
    const ovRangeBody = {
      schema: 1,
      dict_version: "2026.12.30.1",
      ingest_enabled: true,
      min_client_version: "0.32.0",
      notes: "range item test",
      store_items: {
        blizzard: {
          "39216": {
            name: "测试昆布汁",
            cat: "stat",
            orig_price: 50,
            mode: "random_1",
            stat: 0,
            gain: 55,
            gain_min: 30,
            gain_max: 80,
            ppa_bucket: 4,
            uses_store_ppa: true,
            is_probabilistic: true,
            desc: "随机1属性+30~80",
          },
        },
        ch5: {},
      },
      blizzard_gashapon: {},
    };
    const rOvOk = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "admin-secret-999" },
        body: JSON.stringify(ovRangeBody),
      }),
      env,
      {}
    );
    assert.equal(rOvOk.status, 200);

    const badRangeBody = structuredClone(ovRangeBody);
    badRangeBody.dict_version = "2026.12.30.2";
    badRangeBody.store_items.blizzard["39216"].gain_min = 90;
    badRangeBody.store_items.blizzard["39216"].gain_max = 30;
    const rOvBad = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "admin-secret-999" },
        body: JSON.stringify(badRangeBody),
      }),
      env,
      {}
    );
    assert.equal(rOvBad.status, 400);
  }

  // ==========================================================================
  // 10. 统一 Data Pack v2（gasha_specs/event_choices/wish_tasks/wish_guides/verified_overrides/sig）
  //     与 gasha_card / event_branch_diff / wish_task_obs / min_app_version 过滤
  // ==========================================================================
  {
    mod.resetDictRateLimits();
    const db = createMockD1();
    const env = {
      STATS_DB: db,
      APP_KEY: "app-secret-123",
      STATS_KEY: "admin-secret-999",
      STATS_SALT: "salt-v2",
    };

    // 10.1 默认空 overlay 包含统一 Data Pack 全部顶层键且 SHA-256 自洽
    const rDef = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }),
      env,
      {}
    );
    assert.equal(rDef.status, 200);
    const dDef = await rDef.json();
    assert.equal(dDef.schema, 1);
    assert.equal(dDef.sig, "");
    assert.deepEqual(dDef.gasha_specs, { blizzard: {}, ch5: {} });
    assert.deepEqual(dDef.event_choices, {});
    assert.deepEqual(dDef.wish_tasks, {});
    assert.deepEqual(dDef.wish_guides, {});
    assert.deepEqual(dDef.verified_overrides, {});
    assert.equal(dDef.sha256, await mod.computeOverlaySha256(dDef));

    // 10.2 PUT 完整统一 Data Pack 成功，且 set_ingest 切换熔断开关完整保留全部扩展块
    const v2Overlay = {
      schema: 1,
      dict_version: "2027-01-02.1",
      ingest_enabled: true,
      min_client_version: "0.34.0",
      notes: "v2 data pack",
      sig: "ed25519:dGVzdA==",
      store_items: { blizzard: {}, ch5: {} },
      blizzard_gashapon: {},
      gasha_specs: {
        blizzard: {
          "30308": {
            name: "以寒淬骨+",
            short: "体意+105/上限-20",
            tier_color: "gold",
            orig_price: 100,
            upgrade_tier: 0,
            stats: [104, 106],
            per_stat_gain: 105,
            ps_cap_delta: -20,
            ppa_bucket: 3,
            provisional: false,
          },
        },
        ch5: {},
      },
      event_choices: {
        "9101234": {
          name: "心愿事件",
          branches: {
            "1": { ps: 20, coins: 50, props: { "101": 15 }, label: "稳健" },
          },
        },
      },
      wish_tasks: {
        "113": {
          char_id: 1030,
          name: "存钱大作战",
          kind: "gold_hold",
          target: 500,
          stat_id: 0,
          reward_ev: 120,
          reward_mode: "free_shop",
          short: "存满500金",
        },
      },
      wish_guides: {
        "1020": {
          wish_name: "标签配方",
          headline: "凑齐3速+2技触发大成功",
          short: "3速+2技",
          trigger_views: ["WishRecipeView"],
        },
      },
      verified_overrides: {
        gasha_specs: {
          blizzard: {
            "30001": {
              max_client_version: "0.36.9",
              name: "勘误热修",
              stat: 101,
              per_stat_gain: 99,
              orig_price: 80,
            },
          },
        },
      },
    };
    const rPutOk = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "admin-secret-999" },
        body: JSON.stringify(v2Overlay),
      }),
      env,
      {}
    );
    assert.equal(rPutOk.status, 200);

    // 切熔断开关 action=set_ingest 不得清零扩展块
    const rToggle = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "admin-secret-999" },
        body: JSON.stringify({ action: "set_ingest", ingest_enabled: false }),
      }),
      env,
      {}
    );
    assert.equal(rToggle.status, 200);

    const rGetV2 = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }),
      env,
      {}
    );
    const dGetV2 = await rGetV2.json();
    assert.equal(dGetV2.ingest_enabled, false);
    assert.equal(dGetV2.sig, "ed25519:dGVzdA==");
    assert.equal(dGetV2.gasha_specs.blizzard["30308"].per_stat_gain, 105);
    assert.equal(dGetV2.wish_tasks["113"].target, 500);
    assert.equal(dGetV2.event_choices["9101234"].branches["1"].coins, 50);
    assert.equal(dGetV2.wish_guides["1020"].short, "3速+2技");
    assert.equal(dGetV2.verified_overrides.gasha_specs.blizzard["30001"].max_client_version, "0.36.9");
    assert.equal(dGetV2.sha256, await mod.computeOverlaySha256(dGetV2));

    // 恢复 ingest_enabled=true 以便测试 observe
    await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "admin-secret-999" },
        body: JSON.stringify({ action: "set_ingest", ingest_enabled: true }),
      }),
      env,
      {}
    );

    // 10.3 拒绝非法 gasha_specs（禁止旧 gain 键名、互斥属性、非法 sig）
    for (const mutator of [
      (o) => { o.gasha_specs.blizzard["30308"] = { name: "旧gain", stats: [104, 106], gain: 105 }; },
      (o) => { o.gasha_specs.blizzard["30308"] = { name: "互斥", rec_one_stat: true, rec_two_stats: true, per_stat_gain: 30 }; },
      (o) => { o.sig = "bad sig with spaces"; },
      (o) => { o.verified_overrides.gasha_specs.blizzard["30001"] = { name: "缺版本", stat: 101, per_stat_gain: 50 }; },
    ]) {
      const badOv = structuredClone(v2Overlay);
      badOv.dict_version = "2027-01-02.9";
      mutator(badOv);
      const rBad = await worker.fetch(
        new Request("https://worker.test/api/dict/overlay", {
          method: "PUT",
          headers: { "Content-Type": "application/json", "X-Stats-Key": "admin-secret-999" },
          body: JSON.stringify(badOv),
        }),
        env,
        {}
      );
      assert.equal(rBad.status, 400);
    }

    // 10.4 POST /api/dict/observe 放行 gasha_card / event_branch_diff / wish_task_obs，拒绝聊天 card_desc
    const obsV2Body = {
      schema: 1,
      app_version: "0.37.0",
      dict_version: "2027-01-02.1",
      device_hash: "1111222233334444",
      items: [
        {
          obs_key: "gasha:blizzard:30308",
          obs_kind: "gasha_card",
          chapter_family: "blizzard",
          clean_grade: "silver",
          conflict_local: 0,
          payload: {
            cfg_id: 30308,
            round: 18,
            price: 100,
            price_clean: true,
            tier_color: "gold",
            card_title: "以寒淬骨+",
            card_desc: "体能和意识属性提升105，精力上限消耗20",
            stats: [104, 106],
            per_stat_gain: 105,
            ps_cap_delta: -20,
            confidence: 0.95,
          },
        },
        {
          obs_key: "event:blizzard:9101234_1",
          obs_kind: "event_branch_diff",
          chapter_family: "blizzard",
          clean_grade: "gold",
          conflict_local: 0,
          payload: {
            round: 20,
            main_char_id: 1041,
            event_id: 9101234,
            event_name: "严冬的邀请函？",
            branch_idx: 1,
            ps_delta: 20,
            gold_delta: 50,
            prop_deltas: { "101": 15 },
            prop_max_deltas: { "101": 20 },
            states_added: [370],
            atomic_clean: true,
          },
        },
        {
          obs_key: "wish:blizzard:113",
          obs_kind: "wish_task_obs",
          chapter_family: "blizzard",
          clean_grade: "gold",
          conflict_local: 0,
          payload: {
            round: 26,
            main_char_id: 1030,
            task_cfg_id: 113,
            obs_phase: "completed",
            progress_before: 480,
            progress_after: 520,
            left_round: 5,
            inferred_kind: "gold_hold",
            inferred_stat_id: 0,
            reward_ps_delta: 15,
            reward_gold_delta: 0,
            reward_prop_deltas: { "106": 30 },
            reward_prop_max_deltas: {},
            reward_states_added: [],
          },
        },
      ],
    };
    const rObsV2 = await worker.fetch(
      new Request("https://worker.test/api/dict/observe", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-App-Key": "app-secret-123",
          "CF-Connecting-IP": "198.51.100.77",
        },
        body: JSON.stringify(obsV2Body),
      }),
      env,
      {}
    );
    assert.equal(rObsV2.status, 200);
    const dObsV2 = await rObsV2.json();
    assert.equal(dObsV2.accepted, 3);

    // 聊天文本 card_desc 必须被 Worker 二次拦截
    const badChatBody = structuredClone(obsV2Body);
    badChatBody.items = [badChatBody.items[0]];
    badChatBody.items[0].payload.card_desc = "小明：精力不够了，推荐换体能训练";
    const rBadChat = await worker.fetch(
      new Request("https://worker.test/api/dict/observe", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-App-Key": "app-secret-123",
          "CF-Connecting-IP": "198.51.100.78",
        },
        body: JSON.stringify(badChatBody),
      }),
      env,
      {}
    );
    assert.equal(rBadChat.status, 400);

    // 脏 event_name（超 24 字 / 聊天冒号 / 隐私串）必须被 Worker 严格拒收
    for (const badEvName of [
      "一二三四五六七八九十一二三四五六七八九十一二三四五",
      "玩家甲：今天打球真爽",
      "ob_987654321",
      "OB_123456",
      "sk-12345678",
      "foo@bar.com",
    ]) {
      const badEvBody = structuredClone(obsV2Body);
      badEvBody.items = [badEvBody.items[1]];
      badEvBody.items[0].payload.event_name = badEvName;
      const rBadEv = await worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": "198.51.100.79",
          },
          body: JSON.stringify(badEvBody),
        }),
        env,
        {}
      );
      assert.equal(rBadEv.status, 400, `event_name=${badEvName} should be rejected`);
      const errBody = await rBadEv.json();
      assert.equal(errBody.error, "payload_unsafe_event_name");
    }

    // 10.5 GET /api/dict/candidates?min_app_version=0.36.0 过滤旧版样本
    const oldObsBody = {
      schema: 1,
      app_version: "0.34.1",
      dict_version: "2027-01-02.1",
      device_hash: "aaaa222233334444",
      items: [obsV2Body.items[2]],
    };
    const rObsOld = await worker.fetch(
      new Request("https://worker.test/api/dict/observe", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-App-Key": "app-secret-123",
          "CF-Connecting-IP": "198.51.100.79",
        },
        body: JSON.stringify(oldObsBody),
      }),
      env,
      {}
    );
    assert.equal(rObsOld.status, 200);

    const rCandFiltered = await worker.fetch(
      new Request("https://worker.test/api/dict/candidates?kind=wish_task_obs&min_app_version=0.36.0", {
        method: "GET",
        headers: { "X-Stats-Key": "admin-secret-999" },
      }),
      env,
      {}
    );
    assert.equal(rCandFiltered.status, 200);
    const dCandFiltered = await rCandFiltered.json();
    assert.equal(dCandFiltered.candidates.length, 1);
    assert.equal(dCandFiltered.candidates[0].total_rows, 1);
    assert.deepEqual(dCandFiltered.candidates[0].app_versions, ["0.37.0"]);
  }

  // 11. skill_overrides 热更桶 + skill_choice 叛逆率雷达（D1 聚合 + 去重 + /api/dict/skill-radar）
  {
    mod.resetDictRateLimits();
    const db = createMockD1();
    const env = {
      STATS_DB: db,
      APP_KEY: "app-secret-123",
      STATS_KEY: "admin-secret-999",
      STATS_SALT: "salt-skill-radar",
    };

    // 11.1 PUT /api/dict/overlay 含 skill_overrides -> GET 透传且 set_ingest 完整保留
    const rPutSk = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-Stats-Key": "admin-secret-999",
        },
        body: JSON.stringify({
          schema: 1,
          dict_version: "2027-01-02.10",
          ingest_enabled: true,
          min_client_version: "0.37.0",
          store_items: { blizzard: {}, ch5: {} },
          blizzard_gashapon: {},
          skill_overrides: {
            "210028": {
              card_style: "速度",
              disable_mismatch: true,
              action_attr_weights: { 防守: 70, 运控: 30 },
              notes: "实机热修",
            },
          },
        }),
      }),
      env,
      {}
    );
    assert.equal(rPutSk.status, 200);

    const rGetSk = await worker.fetch(new Request("https://worker.test/api/dict/overlay.json"), env, {});
    assert.equal(rGetSk.status, 200);
    const dGetSk = await rGetSk.json();
    assert.equal(dGetSk.skill_overrides["210028"].disable_mismatch, true);
    assert.deepEqual(dGetSk.skill_overrides["210028"].action_attr_weights, { 防守: 70, 运控: 30 });

    // 非法 skill_overrides 键必须拒收 400
    const rBadSk = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-Stats-Key": "admin-secret-999",
        },
        body: JSON.stringify({
          schema: 1,
          dict_version: "2027-01-02.11",
          store_items: { blizzard: {}, ch5: {} },
          blizzard_gashapon: {},
          skill_overrides: { "210028": { unknown_hack_key: 1 } },
        }),
      }),
      env,
      {}
    );
    assert.equal(rBadSk.status, 400);

    // set_ingest 必须保留 skill_overrides 不被清空
    const rToggle = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: {
          "Content-Type": "application/json",
          "X-Stats-Key": "admin-secret-999",
        },
        body: JSON.stringify({
          action: "set_ingest",
          ingest_enabled: true,
          dict_version: "2027-01-02.12",
        }),
      }),
      env,
      {}
    );
    assert.equal(rToggle.status, 200);
    const rGetAfterToggle = await worker.fetch(new Request("https://worker.test/api/dict/overlay.json"), env, {});
    const dAfterToggle = await rGetAfterToggle.json();
    assert.equal(dAfterToggle.skill_overrides["210028"].disable_mismatch, true);

    // 11.2 三台独立设备上报 skill_choice（其中 2 台逆选 mismatch 卡 210028，1 台顺从选 best 210418）
    const sendSkillObs = async (devHash, ip, pickedId, pickedRank, pickedStyle, isOverride) => {
      return worker.fetch(
        new Request("https://worker.test/api/dict/observe", {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "X-App-Key": "app-secret-123",
            "CF-Connecting-IP": ip,
          },
          body: JSON.stringify({
            schema: 1,
            app_version: "0.37.0",
            dict_version: "2027-01-02.12",
            device_hash: devHash,
            items: [
              {
                obs_key: `skill:combat:1046_${pickedId}`,
                obs_kind: "skill_choice",
                chapter_family: "blizzard",
                clean_grade: "gold",
                conflict_local: isOverride ? 1 : 0,
                payload: {
                  main_char_id: 1046,
                  round: 18,
                  skill_mode: "combat",
                  picked_skill_id: pickedId,
                  picked_rank: pickedRank,
                  picked_style_key: pickedStyle,
                  top1_skill_id: 210418,
                  top1_style_key: "best",
                  cand_skill_ids: [210418, 210028, 210288],
                  cand_mismatch_ids: [210028],
                  is_override: isOverride,
                },
              },
            ],
          }),
        }),
        env,
        {}
      );
    };

    assert.equal((await sendSkillObs("1111222233334444", "198.51.100.81", 210028, 3, "mismatch", true)).status, 200);
    // 同一设备当日重复提交必须被 dict_observations UNIQUE 去重，绝不重复累加 skill_choice_stats
    const rDup = await sendSkillObs("1111222233334444", "198.51.100.81", 210028, 3, "mismatch", true);
    assert.equal((await rDup.json()).deduplicated, 1);
    assert.equal((await sendSkillObs("2222333344445555", "198.51.100.82", 210028, 3, "mismatch", true)).status, 200);
    assert.equal((await sendSkillObs("3333444455556666", "198.51.100.83", 210418, 1, "best", false)).status, 200);

    // 未鉴权必须返回 403
    const rNoAuth = await worker.fetch(new Request("https://worker.test/api/dict/skill-radar"), env, {});
    assert.equal(rNoAuth.status, 403);

    // 管理员查询异常告警榜：210028 (mismatch) 曝光 3 / 被选 2 / 逆选 2 -> pick_rate=0.6667 -> anomaly_level="high"
    const rRadar = await worker.fetch(
      new Request("https://worker.test/api/dict/skill-radar?days=14&mode=combat&min_shown=3&only_anomalies=1", {
        method: "GET",
        headers: { "X-Stats-Key": "admin-secret-999" },
      }),
      env,
      {}
    );
    assert.equal(rRadar.status, 200);
    const dRadar = await rRadar.json();
    assert.equal(dRadar.ok, true);
    assert.equal(dRadar.anomaly_count, 1);
    assert.equal(dRadar.items.length, 1);
    assert.equal(dRadar.items[0].char_id, 1046);
    assert.equal(dRadar.items[0].skill_id, 210028);
    assert.equal(dRadar.items[0].style_key, "mismatch");
    assert.equal(dRadar.items[0].shown_cnt, 3);
    assert.equal(dRadar.items[0].picked_cnt, 2);
    assert.equal(dRadar.items[0].override_picked_cnt, 2);
    assert.equal(dRadar.items[0].anomaly_level, "high");
  }

  // ==========================================================================
  // 13. 跨位数整数键 canonical JSON 与 Python sort_keys=True 字节级 SHA-256 一致性回归
  // ==========================================================================
  {
    const sample = {
      schema: 1,
      dict_version: "2027-01-03.2",
      ingest_enabled: true,
      min_client_version: "0.32.0",
      published_at: "2027-01-03T00:00:00Z",
      notes: "int-key-lex-order-test",
      sig: "",
      store_items: { blizzard: {}, ch5: {} },
      blizzard_gashapon: {},
      gasha_specs: { blizzard: {}, ch5: {} },
      event_choices: {
        "81074": { name: "闪堂电许愿事件", branches: { "2": { ps: 40 } } },
        "9104103": { name: "岚山心愿#9104103", branches: { "3": { ps: 20 } } },
        "31003014": { name: "事件#31003014", branches: { "2": { max_props: { "102": 70 } } } },
        "31003028": { name: "神谕之牌·一", branches: { "2": { max_props: { "103": 70 } } } },
      },
      wish_tasks: {},
      wish_guides: {},
      skill_overrides: {},
      verified_overrides: {},
    };
    const canonical = mod.canonicalOverlayJson(sample);
    // 严格字典序："31003014" < "31003028" < "81074" < "9104103"（禁止 V8 按数值把 81074 排到 31003014 前面）
    const i31003014 = canonical.indexOf('"31003014"');
    const i31003028 = canonical.indexOf('"31003028"');
    const i81074 = canonical.indexOf('"81074"');
    const i9104103 = canonical.indexOf('"9104103"');
    assert.ok(i31003014 > 0 && i31003014 < i31003028 && i31003028 < i81074 && i81074 < i9104103);
    const jsSha = await mod.computeOverlaySha256(sample);
    assert.match(jsSha, /^[0-9a-f]{64}$/);
  }

  // ==========================================================================
  // 14. 未来新剧本 "other" 桶：非空透传/set_ingest 保留、空桶省略与 verified_overrides 隔离
  // ==========================================================================
  {
    const db = createMockD1();
    const env = { STATS_DB: db, STATS_KEY: "other-bucket-admin-key" };

    // 14.1 PUT 包含非空 store_items.other 与 gasha_specs.other
    const rPutOther = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "other-bucket-admin-key" },
        body: JSON.stringify({
          schema: 1,
          dict_version: "2027-01-04.1",
          ingest_enabled: true,
          notes: "future chapter other bucket",
          store_items: {
            blizzard: {},
            ch5: {},
            other: {
              "41001": { name: "新赛季能量棒", cat: "stamina", orig_price: 40, ps: 35, max_ps: 35 },
            },
          },
          blizzard_gashapon: {},
          gasha_specs: {
            blizzard: {},
            ch5: {},
            other: {
              "42001": {
                name: "新赛季神秘蛋",
                short: "投射+60",
                tier_color: "gold",
                orig_price: 80,
                stat: 101,
                per_stat_gain: 60,
              },
            },
          },
        }),
      }),
      env,
      {}
    );
    assert.equal(rPutOther.status, 200);
    const dGetOther = await (
      await worker.fetch(new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }), env, {})
    ).json();
    assert.equal(dGetOther.store_items.other["41001"].ps, 35);
    assert.equal(dGetOther.gasha_specs.other["42001"].per_stat_gain, 60);

    // 14.2 set_ingest 远程开关必须完整保留已有 non-empty other 桶
    const rToggle = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "other-bucket-admin-key" },
        body: JSON.stringify({
          action: "set_ingest",
          ingest_enabled: false,
          dict_version: "2027-01-04.2",
        }),
      }),
      env,
      {}
    );
    assert.equal(rToggle.status, 200);
    const dAfterToggle = await (
      await worker.fetch(new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }), env, {})
    ).json();
    assert.equal(dAfterToggle.ingest_enabled, false);
    assert.equal(dAfterToggle.store_items.other["41001"].name, "新赛季能量棒");
    assert.equal(dAfterToggle.gasha_specs.other["42001"].name, "新赛季神秘蛋");

    // 14.3 传入空 other: {} 时省略键，保持老客户端零破坏兼容
    const rEmptyOther = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "other-bucket-admin-key" },
        body: JSON.stringify({
          schema: 1,
          dict_version: "2027-01-04.3",
          ingest_enabled: true,
          store_items: { blizzard: {}, ch5: {}, other: {} },
          blizzard_gashapon: {},
          gasha_specs: { blizzard: {}, ch5: {}, other: {} },
        }),
      }),
      env,
      {}
    );
    assert.equal(rEmptyOther.status, 200);
    const dEmptyOther = await (
      await worker.fetch(new Request("https://worker.test/api/dict/overlay.json", { method: "GET" }), env, {})
    ).json();
    assert.equal("other" in dEmptyOther.store_items, false);
    assert.equal("other" in dEmptyOther.gasha_specs, false);

    // 14.4 verified_overrides 仅允许 blizzard/ch5（与 v0.38.0 客户端对齐）
    const rBadVo = await worker.fetch(
      new Request("https://worker.test/api/dict/overlay", {
        method: "PUT",
        headers: { "Content-Type": "application/json", "X-Stats-Key": "other-bucket-admin-key" },
        body: JSON.stringify({
          schema: 1,
          dict_version: "2027-01-04.4",
          ingest_enabled: true,
          store_items: { blizzard: {}, ch5: {} },
          blizzard_gashapon: {},
          verified_overrides: {
            store_items: {
              other: {
                "41001": {
                  name: "非法勘误",
                  cat: "stamina",
                  orig_price: 40,
                  ps: 30,
                  max_client_version: "0.38.0",
                },
              },
            },
          },
        }),
      }),
      env,
      {}
    );
    assert.equal(rBadVo.status, 400);
    const dBadVo = await rBadVo.json();
    assert.equal(dBadVo.error, "unknown_verified_override_fam:other");
  }

  console.log("WORKER_CROWD_DICT_V1_OK");
} finally {
  Date.now = origDateNow;
  globalThis.caches = origCaches;
  mod.resetDictRateLimits();
}
