/**
 * Cloudflare Worker 云同步端点 (`/api/sync`) 真实 ESM 测试
 *
 * 用法：
 *   node tests/worker/cloud_sync.test.mjs
 * 环境变量（Python 跨语言往返验真传入）：
 *   WORKER_JS_PATH — 可选，默认 ../../packaging/worker/index.js（公开仓回退 ../../worker/index.js）
 *   TEST_SLOT_ID   — 可选，默认 64 位十六进制占位 ID
 *   TEST_CIPHER_V1 — 可选，默认合法 Base64 占位密文
 *   TEST_CIPHER_V2 — 可选，默认合法 Base64 占位密文
 */

import assert from "node:assert/strict";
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

const slotId = process.env.TEST_SLOT_ID || "0123456789abcdef".repeat(4);
const cipherV1 = process.env.TEST_CIPHER_V1 || Buffer.from("mock-cipher-v1").toString("base64");
const cipherV2 = process.env.TEST_CIPHER_V2 || Buffer.from("mock-cipher-v2").toString("base64");

const db = createMockD1();
const env = { STATS_DB: db, GITHUB_REPO: "EjuneG/HoopCoach" };

// 1. OPTIONS CORS 必须允许 PUT
{
  const resp = await worker.fetch(new Request("https://worker.test/api/sync", { method: "OPTIONS" }), env, {});
  assert.equal(resp.status, 204);
  assert.ok((resp.headers.get("Access-Control-Allow-Methods") || "").includes("PUT"));
}

// 2. GET /health 保持兼容
{
  const resp = await worker.fetch(new Request("https://worker.test/health", { method: "GET" }), env, {});
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.ok, true);
  assert.equal(data.sync_enabled, true);
}

// 3. 未绑定 STATS_DB 返回 503
{
  const rGet = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.1" },
    }),
    {},
    {}
  );
  assert.equal(rGet.status, 503);
  assert.equal((await rGet.json()).error, "sync_storage_unavailable");

  const rPut = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.1" },
      body: JSON.stringify({ slot_id: slotId, base_version: 0, payload_b64: cipherV1 }),
    }),
    {},
    {}
  );
  assert.equal(rPut.status, 503);
  assert.equal((await rPut.json()).error, "sync_storage_unavailable");
}

// 4. 非法 slot_id 返回 400
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync?slot=BAD_SLOT", {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.2" },
    }),
    env,
    {}
  );
  assert.equal(resp.status, 400);
}

// 5. 空槽 GET 返回 404
{
  const resp = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.2" },
    }),
    env,
    {}
  );
  assert.equal(resp.status, 404);
  const data = await resp.json();
  assert.equal(data.ok, true);
  assert.equal(data.exists, false);
  assert.equal(data.version, 0);
}

// 6. PUT base_version=0 首次建槽 -> 200 version=1
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.2" },
      body: JSON.stringify({ slot_id: slotId, base_version: 0, payload_b64: cipherV1 }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.ok, true);
  assert.equal(data.version, 1);
}

// 7. 并发重复 PUT base_version=0 -> 409 返回最新 version=1 与 payload_b64
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.2" },
      body: JSON.stringify({ slot_id: slotId, base_version: 0, payload_b64: cipherV2 }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 409);
  const data = await resp.json();
  assert.equal(data.ok, false);
  assert.equal(data.error, "version_conflict");
  assert.equal(data.version, 1);
  assert.equal(data.payload_b64, cipherV1);
}

// 8. 正确 base_version=1 更新 -> 200 version=2
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.2" },
      body: JSON.stringify({ slot_id: slotId, base_version: 1, payload_b64: cipherV2 }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.ok, true);
  assert.equal(data.version, 2);
}

// 9. 过时 base_version=1 再次更新 -> 409 version=2
{
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.2" },
      body: JSON.stringify({ slot_id: slotId, base_version: 1, payload_b64: cipherV1 }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 409);
  const data = await resp.json();
  assert.equal(data.version, 2);
  assert.equal(data.payload_b64, cipherV2);
}

// 10. GET 取回 version=2 密文供 Python 校验解密
let fetchedB64 = "";
{
  const resp = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.2" },
    }),
    env,
    {}
  );
  assert.equal(resp.status, 200);
  const data = await resp.json();
  assert.equal(data.exists, true);
  assert.equal(data.version, 2);
  fetchedB64 = data.payload_b64;
}

// 11. 超过 128 KB 返回 413
{
  const oversized = "A".repeat(128 * 1024 + 8);
  const resp = await worker.fetch(
    new Request("https://worker.test/api/sync", {
      method: "PUT",
      headers: { "Content-Type": "application/json", "CF-Connecting-IP": "10.0.0.3" },
      body: JSON.stringify({ slot_id: slotId, base_version: 2, payload_b64: oversized }),
    }),
    env,
    {}
  );
  assert.equal(resp.status, 413);
}

// 12. 独立 IP 限流（30 次内成功，第 31 次返回 429，另一 IP 不受影响）
{
  for (let i = 0; i < 30; i++) {
    const r = await worker.fetch(
      new Request(`https://worker.test/api/sync?slot=${slotId}`, {
        method: "GET",
        headers: { "CF-Connecting-IP": "10.0.0.99" },
      }),
      env,
      {}
    );
    assert.equal(r.status, 200, `req #${i + 1} should succeed`);
  }
  const limited = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.99" },
    }),
    env,
    {}
  );
  assert.equal(limited.status, 429);

  const otherIp = await worker.fetch(
    new Request(`https://worker.test/api/sync?slot=${slotId}`, {
      method: "GET",
      headers: { "CF-Connecting-IP": "10.0.0.100" },
    }),
    env,
    {}
  );
  assert.equal(otherIp.status, 200);
}

console.log(JSON.stringify({ ok: true, fetched_b64: fetchedB64 }));
