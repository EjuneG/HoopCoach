/**
 * 公共测试辅助：轻量 Cloudflare D1 SQLite 内存 Mock（无任何私有依赖，可随公开仓导出）
 *
 * 覆盖同步槽位 (`sync_slots`)、反馈截图盲存 (`feedback_images`)、
 * 批量 SQL (`batch`) 以及常见故障注入开关 (`failImageInsert` / `failStats`)。
 */

export function createMockD1({ failImageInsert = false, failStats = false } = {}) {
  const slots = new Map();
  const feedbackImages = new Map();
  const seenSql = [];

  function makeStatement(sql) {
    const norm = String(sql).replace(/\s+/g, " ").trim();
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
          const row = slots.get(this._args[0]);
          return row ? { ...row } : null;
        }
        if (this._sql.startsWith("SELECT") && this._sql.includes("FROM feedback_images")) {
          const row = feedbackImages.get(this._args[0]);
          return row ? { ...row } : null;
        }
        return null;
      },
      async run() {
        // --- sync_slots ---
        if (this._sql.startsWith("INSERT INTO sync_slots")) {
          const [sid, b64, sz, upd] = this._args;
          if (slots.has(sid)) {
            throw new Error("UNIQUE constraint failed: sync_slots.slot_id");
          }
          slots.set(sid, {
            slot_id: sid,
            version: 1,
            payload_b64: b64,
            size_bytes: sz,
            updated_at: upd,
          });
          return { success: true, meta: { changes: 1 } };
        }
        if (this._sql.startsWith("UPDATE sync_slots")) {
          const [b64, sz, upd, sid, expectedVer] = this._args;
          const cur = slots.get(sid);
          if (!cur || cur.version !== expectedVer) {
            return { success: true, meta: { changes: 0 } };
          }
          slots.set(sid, {
            slot_id: sid,
            version: cur.version + 1,
            payload_b64: b64,
            size_bytes: sz,
            updated_at: upd,
          });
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

        // --- feedback_images ---
        if (this._sql.startsWith("INSERT INTO feedback_images")) {
          if (failImageInsert) {
            throw new Error("D1_IMAGE_WRITE_BOOM");
          }
          const [token, mime, data_b64, size_bytes, created_at] = this._args;
          feedbackImages.set(token, { token, mime, data_b64, size_bytes, created_at });
          return { success: true, meta: { changes: 1 } };
        }
        if (this._sql.startsWith("DELETE FROM feedback_images WHERE token =")) {
          const deleted = feedbackImages.delete(this._args[0]) ? 1 : 0;
          return { success: true, meta: { changes: deleted } };
        }
        if (this._sql.startsWith("DELETE FROM feedback_images WHERE created_at <")) {
          const [cutoff] = this._args;
          let removed = 0;
          for (const [k, v] of feedbackImages.entries()) {
            if (String(v.created_at) < String(cutoff)) {
              feedbackImages.delete(k);
              removed += 1;
            }
          }
          return { success: true, meta: { changes: removed } };
        }
        return { success: true, meta: { changes: 0 } };
      },
    };
  }

  return {
    table: slots,
    slots,
    feedbackImages,
    seenSql,
    prepare(sql) {
      return makeStatement(sql);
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
