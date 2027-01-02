/**
 * 公共测试辅助：轻量 Cloudflare D1 SQLite 内存 Mock（无任何私有依赖，可随公开仓导出）
 *
 * 覆盖同步槽位 (`sync_slots`)、反馈截图盲存 (`feedback_images`)、
 * 玩家匿名词典观测与叠加层 (`dict_observations` / `dict_overlays`)、
 * 批量 SQL (`batch`) 以及常见故障注入开关 (`failImageInsert` / `failStats`)。
 */

export function createMockD1({ failImageInsert = false, failStats = false } = {}) {
  const slots = new Map();
  const feedbackImages = new Map();
  const dictObservations = [];
  const dictObsUniqueKeys = new Set();
  const dictOverlays = new Map();
  const skillChoiceStats = new Map();
  const seenSql = [];
  let nextDictObsId = 1;

  function makeDictObsUniqueKey(row) {
    return [
      row.obs_key,
      row.obs_kind,
      row.app_version,
      row.dict_version,
      row.device_hash,
      row.day,
    ].join("\0");
  }

  function rebuildDictObsUniqueKeys() {
    dictObsUniqueKeys.clear();
    for (const row of dictObservations) {
      dictObsUniqueKeys.add(makeDictObsUniqueKey(row));
    }
  }

  function queryDictObservations(sql, args) {
    let rows = dictObservations.slice();
    const whereMatch = sql.match(/\bWHERE\b([\s\S]*?)(?:\bGROUP BY\b|\bORDER BY\b|\bLIMIT\b|$)/i);
    const whereSql = whereMatch ? whereMatch[1] : "";

    const dayGeMatch = whereSql.match(/day >= \?(\d+)/);
    if (dayGeMatch) {
      const minDay = String(args[Number(dayGeMatch[1]) - 1] ?? "");
      rows = rows.filter((r) => String(r.day) >= minDay);
    }
    const kindMatch = whereSql.match(/obs_kind = \?(\d+)/);
    if (kindMatch) {
      const kind = String(args[Number(kindMatch[1]) - 1] ?? "");
      rows = rows.filter((r) => String(r.obs_kind) === kind);
    }
    if (whereSql.includes("conflict_local = 1")) {
      rows = rows.filter((r) => Number(r.conflict_local) === 1);
    }
    const obsKeyMatch = whereSql.match(/obs_key = \?(\d+)/);
    if (obsKeyMatch) {
      const obsKey = String(args[Number(obsKeyMatch[1]) - 1] ?? "");
      rows = rows.filter((r) => String(r.obs_key) === obsKey);
    }
    const chapterMatch = whereSql.match(/chapter_family = \?(\d+)/);
    if (chapterMatch) {
      const chap = String(args[Number(chapterMatch[1]) - 1] ?? "");
      rows = rows.filter((r) => String(r.chapter_family) === chap);
    }

    const limitMatch = sql.match(/LIMIT \?(\d+)/);
    const limit = limitMatch ? Number(args[Number(limitMatch[1]) - 1] ?? 200) : null;

    if (sql.includes("GROUP BY obs_key, obs_kind, chapter_family")) {
      const groups = new Map();
      for (const r of rows) {
        const gKey = `${r.obs_key}\0${r.obs_kind}\0${r.chapter_family}`;
        let g = groups.get(gKey);
        if (!g) {
          g = {
            obs_key: r.obs_key,
            obs_kind: r.obs_kind,
            chapter_family: r.chapter_family,
            total_rows: 0,
            devices: new Set(),
            ipDays: new Set(),
            gold_count: 0,
            silver_count: 0,
            info_only_count: 0,
            conflict_count: 0,
            appVersions: new Set(),
            latest_day: r.day,
          };
          groups.set(gKey, g);
        }
        g.total_rows += 1;
        g.devices.add(r.device_hash);
        g.ipDays.add(r.ip_day_hash);
        if (r.clean_grade === "gold") g.gold_count += 1;
        else if (r.clean_grade === "silver") g.silver_count += 1;
        else if (r.clean_grade === "info_only") g.info_only_count += 1;
        if (Number(r.conflict_local) === 1) g.conflict_count += 1;
        g.appVersions.add(r.app_version);
        if (String(r.day) > String(g.latest_day)) g.latest_day = r.day;
      }

      let out = Array.from(groups.values()).map((g) => ({
        obs_key: g.obs_key,
        obs_kind: g.obs_kind,
        chapter_family: g.chapter_family,
        total_rows: g.total_rows,
        distinct_devices: g.devices.size,
        distinct_ip_days: g.ipDays.size,
        gold_count: g.gold_count,
        silver_count: g.silver_count,
        info_only_count: g.info_only_count,
        conflict_count: g.conflict_count,
        app_versions_csv: Array.from(g.appVersions).join(","),
        latest_day: g.latest_day,
      }));
      out.sort(
        (a, b) =>
          b.conflict_count - a.conflict_count ||
          b.distinct_devices - a.distinct_devices ||
          b.total_rows - a.total_rows ||
          (b.latest_day < a.latest_day ? -1 : b.latest_day > a.latest_day ? 1 : 0)
      );
      if (limit !== null && Number.isFinite(limit)) {
        out = out.slice(0, Math.max(0, limit));
      }
      return out;
    }

    rows.sort((a, b) => {
      if (b.created_at !== a.created_at) {
        return b.created_at < a.created_at ? -1 : 1;
      }
      return b.id - a.id;
    });
    if (limit !== null && Number.isFinite(limit)) {
      rows = rows.slice(0, Math.max(0, limit));
    }
    return rows.map((r) => ({ ...r }));
  }

  function querySkillChoiceStats(sql, args) {
    let rows = Array.from(skillChoiceStats.values());
    const whereMatch = sql.match(/\bWHERE\b([\s\S]*?)(?:\bGROUP BY\b|\bORDER BY\b|\bLIMIT\b|$)/i);
    const whereSql = whereMatch ? whereMatch[1] : "";

    const dayGeMatch = whereSql.match(/day >= \?(\d+)/);
    if (dayGeMatch) {
      const minDay = String(args[Number(dayGeMatch[1]) - 1] ?? "");
      rows = rows.filter((r) => String(r.day) >= minDay);
    }
    const modeMatch = whereSql.match(/skill_mode = \?(\d+)/);
    if (modeMatch) {
      const mode = String(args[Number(modeMatch[1]) - 1] ?? "");
      rows = rows.filter((r) => String(r.skill_mode) === mode);
    }
    const charMatch = whereSql.match(/char_id = \?(\d+)/);
    if (charMatch) {
      const cid = Number(args[Number(charMatch[1]) - 1] ?? 0);
      rows = rows.filter((r) => Number(r.char_id) === cid);
    }

    if (sql.includes("GROUP BY char_id, skill_id, skill_mode, style_key")) {
      const groups = new Map();
      for (const r of rows) {
        const gKey = `${r.char_id}\0${r.skill_id}\0${r.skill_mode}\0${r.style_key}`;
        let g = groups.get(gKey);
        if (!g) {
          g = {
            char_id: r.char_id,
            skill_id: r.skill_id,
            skill_mode: r.skill_mode,
            style_key: r.style_key,
            shown_cnt: 0,
            picked_cnt: 0,
            override_picked_cnt: 0,
            latest_day: r.day,
          };
          groups.set(gKey, g);
        }
        g.shown_cnt += Number(r.shown_cnt || 0);
        g.picked_cnt += Number(r.picked_cnt || 0);
        g.override_picked_cnt += Number(r.override_picked_cnt || 0);
        if (String(r.day) > String(g.latest_day)) g.latest_day = r.day;
      }
      return Array.from(groups.values());
    }
    return rows.map((r) => ({ ...r }));
  }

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
        if (this._sql.startsWith("SELECT") && this._sql.includes("FROM dict_overlays")) {
          const actives = Array.from(dictOverlays.values()).filter((r) => Number(r.is_active) === 1);
          actives.sort((a, b) => (b.published_at < a.published_at ? -1 : b.published_at > a.published_at ? 1 : 0));
          return actives.length ? { ...actives[0] } : null;
        }
        return null;
      },
      async all() {
        if (this._sql.startsWith("SELECT") && this._sql.includes("FROM dict_observations")) {
          return { results: queryDictObservations(this._sql, this._args) };
        }
        if (this._sql.startsWith("SELECT") && this._sql.includes("FROM dict_overlays")) {
          const rows = Array.from(dictOverlays.values()).map((r) => ({ ...r }));
          return { results: rows };
        }
        if (this._sql.startsWith("SELECT") && this._sql.includes("FROM skill_choice_stats")) {
          return { results: querySkillChoiceStats(this._sql, this._args) };
        }
        return { results: [] };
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

        // --- dict_observations ---
        if (this._sql.startsWith("INSERT OR IGNORE INTO dict_observations")) {
          const [
            obs_key,
            obs_kind,
            chapter_family,
            app_version,
            dict_version,
            device_hash,
            ip_day_hash,
            clean_grade,
            conflict_local,
            payload_json,
            day,
            created_at,
          ] = this._args;
          const row = {
            id: nextDictObsId,
            obs_key,
            obs_kind,
            chapter_family,
            app_version,
            dict_version,
            device_hash,
            ip_day_hash,
            clean_grade,
            conflict_local: Number(conflict_local || 0),
            payload_json,
            day,
            created_at,
          };
          const uKey = makeDictObsUniqueKey(row);
          if (dictObsUniqueKeys.has(uKey)) {
            return { success: true, meta: { changes: 0 } };
          }
          nextDictObsId += 1;
          dictObsUniqueKeys.add(uKey);
          dictObservations.push(row);
          return { success: true, meta: { changes: 1 } };
        }
        if (this._sql.startsWith("DELETE FROM dict_observations WHERE created_at <")) {
          const [cutoff] = this._args;
          const before = dictObservations.length;
          for (let i = dictObservations.length - 1; i >= 0; i--) {
            if (String(dictObservations[i].created_at) < String(cutoff)) {
              dictObservations.splice(i, 1);
            }
          }
          const removed = before - dictObservations.length;
          if (removed > 0) {
            rebuildDictObsUniqueKeys();
          }
          return { success: true, meta: { changes: removed } };
        }

        // --- dict_overlays ---
        if (this._sql.startsWith("UPDATE dict_overlays SET is_active = 0")) {
          let changed = 0;
          for (const row of dictOverlays.values()) {
            if (Number(row.is_active) !== 0) {
              row.is_active = 0;
              changed += 1;
            }
          }
          return { success: true, meta: { changes: changed } };
        }
        if (this._sql.startsWith("INSERT OR REPLACE INTO dict_overlays")) {
          const [
            dict_version,
            sha256,
            ingest_enabled,
            min_client_version,
            payload_json,
            notes,
            published_at,
          ] = this._args;
          dictOverlays.set(dict_version, {
            dict_version,
            sha256,
            ingest_enabled: Number(ingest_enabled),
            min_client_version,
            payload_json,
            notes,
            is_active: 1,
            published_at,
          });
          return { success: true, meta: { changes: 1 } };
        }

        // --- skill_choice_stats ---
        if (this._sql.startsWith("INSERT INTO skill_choice_stats")) {
          const [day, app_version, char_id, skill_id, skill_mode, style_key, shown_inc, picked_inc, override_inc] =
            this._args;
          const pk = [day, app_version, char_id, skill_id, skill_mode, style_key].join("\0");
          const prev = skillChoiceStats.get(pk);
          if (prev) {
            prev.shown_cnt += Number(shown_inc || 0);
            prev.picked_cnt += Number(picked_inc || 0);
            prev.override_picked_cnt += Number(override_inc || 0);
          } else {
            skillChoiceStats.set(pk, {
              day: String(day),
              app_version: String(app_version),
              char_id: Number(char_id),
              skill_id: Number(skill_id),
              skill_mode: String(skill_mode),
              style_key: String(style_key),
              shown_cnt: Number(shown_inc || 0),
              picked_cnt: Number(picked_inc || 0),
              override_picked_cnt: Number(override_inc || 0),
            });
          }
          return { success: true, meta: { changes: 1 } };
        }
        if (this._sql.startsWith("DELETE FROM skill_choice_stats WHERE day <")) {
          const [cutoff] = this._args;
          let removed = 0;
          for (const [k, v] of skillChoiceStats.entries()) {
            if (String(v.day) < String(cutoff)) {
              skillChoiceStats.delete(k);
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
    dictObservations,
    dictOverlays,
    skillChoiceStats,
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
        if (
          s._sql.startsWith("DELETE") ||
          s._sql.startsWith("UPDATE") ||
          s._sql.startsWith("INSERT")
        ) {
          await s.run();
          out.push({ results: [] });
        } else if (
          s._sql.startsWith("SELECT") &&
          (s._sql.includes("FROM dict_observations") || s._sql.includes("FROM dict_overlays"))
        ) {
          out.push(await s.all());
        } else {
          out.push({ results: [] });
        }
      }
      return out;
    },
  };
}
