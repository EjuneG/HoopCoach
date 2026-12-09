// 作战室轻彩蛋与高光纪念模块（零外部依赖 · 克制不打扰 · 支持一键静音）
import { esc } from "./utils.js";

const STORAGE_KEY = "lqsn_dash_celebrations_v1";

const TIER_THRESHOLDS = [
  { tier: "SSS", min: 11500 },
  { tier: "SS+", min: 10500 },
  { tier: "SS", min: 8500 },
  { tier: "S+", min: 7500 },
  { tier: "S", min: 6500 },
  { tier: "A+", min: 5500 },
  { tier: "A", min: 0 },
];

const PALETTES = {
  gold: ["#ffb703", "#ff5126", "#1b5bff", "#ffd166", "#fff1b8"],
  rainbow: ["#ff5126", "#ffb703", "#12b886", "#22a7ff", "#9b6bff", "#ff6b9d"],
  emerald: ["#12b886", "#ffb703", "#22a7ff", "#34d399", "#ffe082"],
};

export function scoreToTier(score) {
  const s = Number(score || 0);
  if (s <= 0) return "";
  for (const row of TIER_THRESHOLDS) {
    if (s >= row.min) return row.tier;
  }
  return "A";
}

function tierRankIndex(tier) {
  const idx = TIER_THRESHOLDS.findIndex((r) => r.tier === tier);
  return idx === -1 ? 99 : idx;
}

export function prefersReducedMotion() {
  try {
    return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  } catch (_) {
    return false;
  }
}

function makeDefaultStore() {
  return {
    version: 1,
    enabled: true,
    initialized: false,
    positions: {},
    chars: {},
    global_best: { rank: 0, char: "", run_id: "" },
    rainbow_notes: [],
    rainbow_chars: [],
    pending: {},
    seen: {},
    handoffs: {},
  };
}

let _storeCache = null;

function loadStore() {
  if (_storeCache) return _storeCache;
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === "object") {
        _storeCache = Object.assign(makeDefaultStore(), parsed);
        if (!_storeCache.positions || typeof _storeCache.positions !== "object") _storeCache.positions = {};
        if (!_storeCache.chars || typeof _storeCache.chars !== "object") _storeCache.chars = {};
        if (!_storeCache.pending || typeof _storeCache.pending !== "object") _storeCache.pending = {};
        if (!_storeCache.seen || typeof _storeCache.seen !== "object") _storeCache.seen = {};
        if (!_storeCache.handoffs || typeof _storeCache.handoffs !== "object") _storeCache.handoffs = {};
        if (!Array.isArray(_storeCache.rainbow_notes)) _storeCache.rainbow_notes = [];
        if (!Array.isArray(_storeCache.rainbow_chars)) _storeCache.rainbow_chars = [];
        return _storeCache;
      }
    }
  } catch (_) {}
  _storeCache = makeDefaultStore();
  return _storeCache;
}

function saveStore(st) {
  _storeCache = st;
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(st));
  } catch (_) {}
}

export function isCelebrationEnabled() {
  return loadStore().enabled !== false;
}

export function setCelebrationEnabled(on) {
  const st = loadStore();
  st.enabled = Boolean(on);
  saveStore(st);
  return st.enabled;
}

export function canPlayCelebrationFx() {
  return isCelebrationEnabled() && !prefersReducedMotion();
}

function buildCharBestSnapshot(overview) {
  const map = {};
  const records = (overview && overview.char_records) || [];
  for (const c of records) {
    const cid = Number(c && c.char_id);
    const rank = Number((c && c.best_rank) || 0);
    if (!cid || rank <= 0) continue;
    map[String(cid)] = {
      char_id: cid,
      name: String(c.name || ""),
      pos: String(c.pos || ""),
      rank,
      run_id: String(c.best_run_id || ""),
      card_key: "",
      source: "run",
    };
  }
  const rosterBest = (overview && overview.roster_summary && overview.roster_summary.by_char_best) || [];
  for (const r of rosterBest) {
    const cid = Number(r && r.actor_id);
    const rank = Number((r && r.score) || 0);
    if (!cid || rank <= 0) continue;
    const key = String(cid);
    if (!map[key] || rank > map[key].rank) {
      map[key] = {
        char_id: cid,
        name: String(r.actor_name || (map[key] && map[key].name) || ""),
        pos: String(((r.positions && r.positions[0]) || (map[key] && map[key].pos) || "")),
        rank,
        run_id: (map[key] && map[key].run_id) || "",
        card_key: String(r.card_key || ""),
        source: "roster",
      };
    } else if (map[key] && !map[key].card_key && r.card_key) {
      map[key].card_key = String(r.card_key);
    }
  }
  return map;
}

export function syncCelebrationState(overview, box) {
  if (!overview && !box) return;
  const st = loadStore();
  const positions = (overview && overview.positions) || [];
  const kpi = (overview && overview.kpi) || {};
  const charMap = buildCharBestSnapshot(overview);

  const ownNotes = (box && Array.isArray(box.own_notes)) ? box.own_notes : [];
  const curRainbowNotes = ownNotes.filter((n) => n && Number(n.rank || 0) >= 7 && n.note_id);
  const curRainbowIds = curRainbowNotes.map((n) => String(n.note_id));
  const curRainbowCharIds = Array.from(
    new Set(curRainbowNotes.map((n) => Number(n.actor_id || 0)).filter((x) => x > 0))
  );

  // 首次初始化：静默建立基线，绝不对历史老纪录集中狂轰滥炸
  if (!st.initialized) {
    for (const p of positions) {
      if (!p || !p.pos) continue;
      st.positions[p.pos] = {
        rank: Number(p.best_rank || 0),
        char: String(p.best_char || ""),
        run_id: String(p.best_run_id || ""),
      };
    }
    for (const [cid, info] of Object.entries(charMap)) {
      st.chars[cid] = {
        rank: info.rank,
        name: info.name,
        pos: info.pos,
        run_id: info.run_id,
        card_key: info.card_key,
      };
    }
    st.global_best = {
      rank: Number(kpi.best_rank || 0),
      char: String(kpi.best_char || ""),
      run_id: String(kpi.best_run_id || ""),
    };
    st.rainbow_notes = curRainbowIds;
    st.rainbow_chars = curRainbowCharIds;
    st.initialized = true;
    saveStore(st);
    return;
  }

  let dirty = false;
  const nowTs = Date.now();

  // 1) 5 位置最高分突破检测
  for (const p of positions) {
    if (!p || !p.pos) continue;
    const pos = String(p.pos);
    const newRank = Number(p.best_rank || 0);
    const newChar = String(p.best_char || "");
    const newRunId = String(p.best_run_id || "");
    const prev = st.positions[pos] || { rank: 0, char: "", run_id: "" };
    if (newRank > Number(prev.rank || 0)) {
      if (Number(prev.rank || 0) > 0) {
        const oldTier = scoreToTier(prev.rank);
        const newTier = scoreToTier(newRank);
        const tierUp = oldTier && newTier && tierRankIndex(newTier) < tierRankIndex(oldTier)
          ? `${oldTier} → ${newTier}`
          : "";
        const crossed10k = Number(prev.rank) < 10000 && newRank >= 10000;
        const throneChange = Boolean(prev.char && newChar && prev.char !== newChar);
        const sig = `pos:${pos}:${newRank}:${newRunId || newChar}`;
        if (!st.seen[sig]) {
          const item = {
            sig,
            kind: "pos_record",
            pos,
            char_name: newChar,
            run_id: newRunId,
            score: newRank,
            prev_score: Number(prev.rank),
            prev_char: String(prev.char || ""),
            delta: newRank - Number(prev.rank),
            throne_change: throneChange,
            crossed_10k: crossed10k,
            tier_up: tierUp,
            created_at: nowTs,
          };
          st.pending[`pos:${pos}`] = item;
          if (newRunId) st.handoffs[newRunId] = item;
          st.handoffs[`pos:${pos}`] = item;
        }
      }
      st.positions[pos] = { rank: newRank, char: newChar, run_id: newRunId };
      dirty = true;
    }
  }

  // 2) 全号历史新高检测
  const newGlobal = Number(kpi.best_rank || 0);
  const newGlobalChar = String(kpi.best_char || "");
  const newGlobalRunId = String(kpi.best_run_id || "");
  if (newGlobal > Number((st.global_best && st.global_best.rank) || 0)) {
    const prevG = st.global_best || { rank: 0, char: "" };
    if (Number(prevG.rank || 0) > 0) {
      const sig = `global:${newGlobal}:${newGlobalRunId || newGlobalChar}`;
      if (!st.seen[sig]) {
        st.pending.global = {
          sig,
          kind: "global_record",
          char_name: newGlobalChar,
          run_id: newGlobalRunId,
          score: newGlobal,
          prev_score: Number(prevG.rank),
          prev_char: String(prevG.char || ""),
          delta: newGlobal - Number(prevG.rank),
          throne_change: Boolean(prevG.char && newGlobalChar && prevG.char !== newGlobalChar),
          crossed_10k: Number(prevG.rank) < 10000 && newGlobal >= 10000,
          created_at: nowTs,
        };
      }
    }
    st.global_best = { rank: newGlobal, char: newGlobalChar, run_id: newGlobalRunId };
    dirty = true;
  }

  // 3) 单角色个人最高分突破检测（兼顾育成记录与注册球员库）
  for (const [cid, info] of Object.entries(charMap)) {
    const prev = st.chars[cid];
    if (!prev) {
      st.chars[cid] = {
        rank: info.rank,
        name: info.name,
        pos: info.pos,
        run_id: info.run_id,
        card_key: info.card_key,
      };
      dirty = true;
      continue;
    }
    if (info.rank > Number(prev.rank || 0)) {
      if (Number(prev.rank || 0) > 0) {
        const oldTier = scoreToTier(prev.rank);
        const newTier = scoreToTier(info.rank);
        const tierUp = oldTier && newTier && tierRankIndex(newTier) < tierRankIndex(oldTier)
          ? `${oldTier} → ${newTier}`
          : "";
        const crossed10k = Number(prev.rank) < 10000 && info.rank >= 10000;
        const sig = `char:${cid}:${info.rank}`;
        if (!st.seen[sig]) {
          st.pending[`char:${cid}`] = {
            sig,
            kind: "char_pb",
            char_id: Number(cid),
            char_name: info.name,
            pos: info.pos,
            run_id: info.run_id,
            card_key: info.card_key,
            score: info.rank,
            prev_score: Number(prev.rank),
            delta: info.rank - Number(prev.rank),
            crossed_10k: crossed10k,
            tier_up: tierUp,
            created_at: nowTs,
          };
        }
      }
      st.chars[cid] = {
        rank: info.rank,
        name: info.name,
        pos: info.pos,
        run_id: info.run_id,
        card_key: info.card_key,
      };
      dirty = true;
    } else if (info.card_key && !prev.card_key) {
      prev.card_key = info.card_key;
      dirty = true;
    }
  }

  // 4) 7 阶彩笔记新增 & 角色首次收获彩笔记检测
  if (box && Array.isArray(box.own_notes)) {
    const knownNotes = new Set(st.rainbow_notes || []);
    const knownChars = new Set((st.rainbow_chars || []).map((x) => Number(x)));
    for (const n of curRainbowNotes) {
      const nid = String(n.note_id);
      if (!knownNotes.has(nid)) {
        const aid = Number(n.actor_id || 0);
        const isFirstForChar = aid > 0 && !knownChars.has(aid);
        const sig = `note:${nid}`;
        if (!st.seen[sig]) {
          st.pending[`note:${nid}`] = {
            sig,
            kind: "rainbow_note",
            note_id: nid,
            char_id: aid,
            char_name: String(n.actor_name || ""),
            score: Number(n.score || 0),
            first_for_char: isFirstForChar,
            created_at: nowTs,
          };
        }
        if (isFirstForChar) {
          const csig = `char_rainbow:${aid}:${nid}`;
          if (!st.seen[csig]) {
            st.pending[`char_rainbow:${aid}`] = {
              sig: csig,
              kind: "char_first_rainbow",
              note_id: nid,
              char_id: aid,
              char_name: String(n.actor_name || ""),
              score: Number(n.score || 0),
              created_at: nowTs,
            };
          }
          knownChars.add(aid);
        }
        knownNotes.add(nid);
        dirty = true;
      }
    }
    if (dirty) {
      st.rainbow_notes = Array.from(knownNotes);
      st.rainbow_chars = Array.from(knownChars);
    }
  }

  if (dirty) saveStore(st);
}

/* ---------- 查询与消费未读纪念 ---------- */

export function getPendingByKey(key) {
  const st = loadStore();
  return (st.pending && st.pending[key]) || null;
}

export function getPendingPosCelebration(pos) {
  if (!pos) return null;
  return getPendingByKey(`pos:${pos}`);
}

export function getPendingCharCelebration(charId) {
  if (!charId) return null;
  return getPendingByKey(`char:${Number(charId)}`);
}

export function getPendingRainbowNote(noteId) {
  if (!noteId) return null;
  return getPendingByKey(`note:${String(noteId)}`);
}

export function getPendingCharRainbow(charId) {
  if (!charId) return null;
  return getPendingByKey(`char_rainbow:${Number(charId)}`);
}

export function getPendingCelebrationsForRun(run) {
  if (!run) return [];
  const st = loadStore();
  const out = [];
  const p = st.pending || {};
  if (p.global && (!p.global.run_id || p.global.run_id === run.run_id)) {
    out.push({ key: "global", item: p.global });
  }
  if (run.main_pos) {
    const pp = p[`pos:${run.main_pos}`];
    if (pp && (!pp.run_id || pp.run_id === run.run_id || (pp.char_name === run.main_name && Number(pp.score) === Number(run.final_rank)))) {
      out.push({ key: `pos:${run.main_pos}`, item: pp });
    }
  }
  if (run.main_char_id) {
    const pc = p[`char:${Number(run.main_char_id)}`];
    if (pc && (!pc.run_id || pc.run_id === run.run_id || Number(pc.score) === Number(run.final_rank))) {
      out.push({ key: `char:${Number(run.main_char_id)}`, item: pc });
    }
  }
  return out;
}

export function getPendingCelebrationsForChar(charId, posList = []) {
  const st = loadStore();
  const p = st.pending || {};
  const out = [];
  const cid = Number(charId || 0);
  if (cid && p[`char:${cid}`]) {
    out.push({ key: `char:${cid}`, item: p[`char:${cid}`] });
  }
  if (cid && p[`char_rainbow:${cid}`]) {
    out.push({ key: `char_rainbow:${cid}`, item: p[`char_rainbow:${cid}`] });
  }
  const posArr = Array.isArray(posList) ? posList : (posList ? [posList] : []);
  for (const pos of posArr) {
    const pp = p[`pos:${pos}`];
    if (pp && cid) {
      const ch = st.chars && st.chars[String(cid)];
      if (ch && ch.name && pp.char_name === ch.name) {
        out.push({ key: `pos:${pos}`, item: pp });
      }
    }
  }
  return out;
}

export function consumePendingKeys(keys) {
  const arr = Array.isArray(keys) ? keys : [keys];
  if (!arr.length) return false;
  const st = loadStore();
  let changed = false;
  const nowTs = Date.now();
  for (const k of arr) {
    if (st.pending && st.pending[k]) {
      const item = st.pending[k];
      if (item && item.sig) {
        st.seen[item.sig] = nowTs;
      }
      delete st.pending[k];
      changed = true;
    }
  }
  if (changed) saveStore(st);
  return changed;
}

/* ---------- 客观队史接棒推演（老纪录也能看懂当年怎么破的） ---------- */

export function computeHistoricalHandoff(overview, run) {
  if (!overview || !run || !(Number(run.final_rank || 0) > 0)) return null;
  const st = loadStore();
  if (run.run_id && st.handoffs && st.handoffs[run.run_id]) {
    const h = st.handoffs[run.run_id];
    return {
      scope: "pos",
      pos: h.pos || run.main_pos || "",
      prev_score: Number(h.prev_score || 0),
      prev_char: String(h.prev_char || ""),
      score: Number(h.score || run.final_rank),
      delta: Number(h.delta || 0),
      throne_change: Boolean(h.throne_change),
      crossed_10k: Boolean(h.crossed_10k),
      tier_up: String(h.tier_up || ""),
    };
  }
  const runs = Array.isArray(overview.runs) ? overview.runs : [];
  if (!runs.length) return null;
  const sorted = runs.slice().sort((a, b) => Number(a.seq_no || 0) - Number(b.seq_no || 0));
  const targetSeq = Number(run.seq_no || 0);
  const pos = String(run.main_pos || "");
  const cid = Number(run.main_char_id || 0);
  let prevPosBest = null;
  let prevCharBest = null;
  for (const r of sorted) {
    if (!r || !(Number(r.final_rank || 0) > 0)) continue;
    if (r.run_id === run.run_id) break;
    if (targetSeq > 0 && Number(r.seq_no || 0) >= targetSeq) continue;
    if (pos && r.main_pos === pos) {
      if (!prevPosBest || Number(r.final_rank) > Number(prevPosBest.final_rank)) {
        prevPosBest = r;
      }
    }
    if ((cid && Number(r.main_char_id) === cid) || (!cid && r.main_name === run.main_name)) {
      if (!prevCharBest || Number(r.final_rank) > Number(prevCharBest.final_rank)) {
        prevCharBest = r;
      }
    }
  }
  const score = Number(run.final_rank);
  if (prevPosBest && score > Number(prevPosBest.final_rank)) {
    const ps = Number(prevPosBest.final_rank);
    const oldT = scoreToTier(ps);
    const newT = scoreToTier(score);
    return {
      scope: "pos",
      pos,
      prev_score: ps,
      prev_char: String(prevPosBest.main_name || ""),
      score,
      delta: score - ps,
      throne_change: Boolean(prevPosBest.main_name && prevPosBest.main_name !== run.main_name),
      crossed_10k: ps < 10000 && score >= 10000,
      tier_up: oldT && newT && tierRankIndex(newT) < tierRankIndex(oldT) ? `${oldT} → ${newT}` : "",
    };
  }
  if (prevCharBest && score > Number(prevCharBest.final_rank)) {
    const ps = Number(prevCharBest.final_rank);
    const oldT = scoreToTier(ps);
    const newT = scoreToTier(score);
    return {
      scope: "char",
      pos,
      prev_score: ps,
      prev_char: String(prevCharBest.main_name || ""),
      score,
      delta: score - ps,
      throne_change: false,
      crossed_10k: ps < 10000 && score >= 10000,
      tier_up: oldT && newT && tierRankIndex(newT) < tierRankIndex(oldT) ? `${oldT} → ${newT}` : "",
    };
  }
  return null;
}

export function formatHandoffSummary(handoff) {
  if (!handoff || !(Number(handoff.delta || 0) > 0)) return "";
  const prevStr = Number(handoff.prev_score || 0).toLocaleString();
  const curStr = Number(handoff.score || 0).toLocaleString();
  const deltaStr = `+${Number(handoff.delta).toLocaleString()}`;
  const parts = [];
  if (handoff.scope === "pos" && handoff.pos) {
    if (handoff.throne_change && handoff.prev_char) {
      parts.push(`接棒 ${handoff.prev_char} · ${handoff.pos} ${prevStr} → ${curStr} (${deltaStr})`);
    } else {
      parts.push(`刷新 ${handoff.pos} 纪录 · ${prevStr} → ${curStr} (${deltaStr})`);
    }
  } else {
    parts.push(`突破个人最高 · ${prevStr} → ${curStr} (${deltaStr})`);
  }
  if (handoff.crossed_10k) {
    parts.push("首次破万");
  } else if (handoff.tier_up) {
    parts.push(handoff.tier_up);
  }
  return parts.join(" · ");
}

export function renderCelebrationStampHtml({ label, sub = "", theme = "gold", isFresh = false, palette = "gold", title = "" }) {
  const tip = title || "点击可重放庆祝彩带";
  const cls = `celebration-stamp theme-${esc(theme)}${isFresh ? " is-fresh" : ""}`;
  return `
    <button type="button" class="${cls}" data-cel-palette="${esc(palette)}" title="${esc(tip)}">
      <span class="celebration-stamp-star" aria-hidden="true">✦</span>
      <span class="celebration-stamp-main">${esc(label)}</span>
      ${sub ? `<span class="celebration-stamp-sub">${esc(sub)}</span>` : ""}
    </button>
  `;
}

/* ---------- 轻量 Canvas 漫画彩带与星星粒子引擎 ---------- */

let _canvas = null;
let _ctx = null;
let _particles = [];
let _rafId = 0;
let _lastTs = 0;

function ensureCanvas() {
  if (_canvas && document.body.contains(_canvas)) return _canvas;
  const c = document.createElement("canvas");
  c.id = "hoop-celebration-canvas";
  c.className = "celebration-canvas";
  c.setAttribute("aria-hidden", "true");
  document.body.appendChild(c);
  _canvas = c;
  _ctx = c.getContext("2d");
  resizeCanvas();
  window.addEventListener("resize", resizeCanvas, { passive: true });
  return _canvas;
}

function resizeCanvas() {
  if (!_canvas) return;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const w = window.innerWidth;
  const h = window.innerHeight;
  _canvas.width = Math.max(1, Math.floor(w * dpr));
  _canvas.height = Math.max(1, Math.floor(h * dpr));
  _canvas.style.width = `${w}px`;
  _canvas.style.height = `${h}px`;
  if (_ctx) _ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

function drawFourPointStar(ctx, r) {
  ctx.beginPath();
  for (let i = 0; i < 8; i++) {
    const rad = i % 2 === 0 ? r : r * 0.36;
    const ang = (i * Math.PI) / 4;
    const px = Math.cos(ang) * rad;
    const py = Math.sin(ang) * rad;
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.closePath();
  ctx.fill();
}

function drawMiniBall(ctx, r) {
  ctx.beginPath();
  ctx.arc(0, 0, r, 0, Math.PI * 2);
  ctx.fillStyle = "#ff5126";
  ctx.fill();
  ctx.lineWidth = 1.1;
  ctx.strokeStyle = "#101b33";
  ctx.stroke();
  ctx.beginPath();
  ctx.moveTo(-r, 0);
  ctx.lineTo(r, 0);
  ctx.moveTo(0, -r);
  ctx.lineTo(0, r);
  ctx.stroke();
}

function stepParticles(ts) {
  if (!_ctx || !_canvas) {
    _rafId = 0;
    return;
  }
  const dt = _lastTs ? Math.min(0.05, (ts - _lastTs) / 1000) : 0.016;
  _lastTs = ts;
  const w = window.innerWidth;
  const h = window.innerHeight;
  _ctx.clearRect(0, 0, w, h);

  const next = [];
  for (const p of _particles) {
    p.age += dt;
    if (p.age >= p.life) continue;
    p.vy += p.gravity * dt;
    p.vx *= Math.pow(p.drag, dt * 60);
    p.vy *= Math.pow(p.drag, dt * 60);
    p.x += p.vx * dt;
    p.y += p.vy * dt;
    p.rot += p.vrot * dt;
    p.flip += p.vflip * dt;

    const progress = p.age / p.life;
    const alpha = progress < 0.72 ? 1 : Math.max(0, 1 - (progress - 0.72) / 0.28);

    _ctx.save();
    _ctx.globalAlpha = alpha;
    _ctx.translate(p.x, p.y);
    _ctx.rotate(p.rot);

    if (p.shape === "ball") {
      drawMiniBall(_ctx, p.size * 0.58);
    } else if (p.shape === "star") {
      _ctx.fillStyle = p.color;
      drawFourPointStar(_ctx, p.size * 0.72);
    } else {
      const sy = Math.max(0.25, Math.abs(Math.cos(p.flip)));
      _ctx.scale(1, sy);
      _ctx.fillStyle = p.color;
      _ctx.fillRect(-p.size * 0.65, -p.size * 0.3, p.size * 1.3, p.size * 0.6);
      if (p.inkStroke) {
        _ctx.lineWidth = 0.8;
        _ctx.strokeStyle = "rgba(16, 27, 51, 0.45)";
        _ctx.strokeRect(-p.size * 0.65, -p.size * 0.3, p.size * 1.3, p.size * 0.6);
      }
    }
    _ctx.restore();
    next.push(p);
  }
  _particles = next;

  if (_particles.length > 0) {
    _rafId = requestAnimationFrame(stepParticles);
  } else {
    _ctx.clearRect(0, 0, w, h);
    _canvas.style.display = "none";
    _rafId = 0;
    _lastTs = 0;
  }
}

export function burstCelebration(anchorEl, options = {}) {
  if (!canPlayCelebrationFx()) return false;
  const paletteKey = options.palette || "gold";
  const colors = PALETTES[paletteKey] || PALETTES.gold;
  const count = Math.max(10, Math.min(54, Number(options.count || 32)));
  const includeBall = options.includeBall !== false;

  let ox = window.innerWidth * 0.5;
  let oy = Math.min(window.innerHeight * 0.34, 260);
  if (anchorEl && typeof anchorEl.getBoundingClientRect === "function") {
    const r = anchorEl.getBoundingClientRect();
    if (r.width > 0 || r.height > 0) {
      ox = r.left + r.width * 0.5;
      oy = r.top + r.height * 0.45 + Number(options.originOffsetY || 0);
    }
  }

  const canvas = ensureCanvas();
  canvas.style.display = "block";
  const isDark = document.documentElement.getAttribute("data-theme") === "dark";

  for (let i = 0; i < count; i++) {
    const angle = -Math.PI * 0.5 + (Math.random() - 0.5) * Math.PI * (options.spread || 1.05);
    const speed = (options.minSpeed || 140) + Math.random() * (options.maxSpeed || 240);
    const rnd = Math.random();
    const shape = (includeBall && i === 0) || (includeBall && rnd < 0.08)
      ? "ball"
      : (rnd < 0.38 ? "star" : "ribbon");
    _particles.push({
      x: ox + (Math.random() - 0.5) * 26,
      y: oy + (Math.random() - 0.5) * 10,
      vx: Math.cos(angle) * speed,
      vy: Math.sin(angle) * speed - 40,
      gravity: 480 + Math.random() * 140,
      drag: 0.975,
      size: shape === "ball" ? 7.5 : (5.5 + Math.random() * 4.5),
      color: colors[i % colors.length],
      shape,
      rot: Math.random() * Math.PI * 2,
      vrot: (Math.random() - 0.5) * 8,
      flip: Math.random() * Math.PI,
      vflip: 5 + Math.random() * 6,
      age: 0,
      life: 1.05 + Math.random() * 0.45,
      inkStroke: !isDark && shape === "ribbon" && Math.random() < 0.45,
    });
  }

  if (!_rafId) {
    _lastTs = 0;
    _rafId = requestAnimationFrame(stepParticles);
  }
  return true;
}

export function triggerStampPop(el) {
  if (!el || !canPlayCelebrationFx()) return;
  el.classList.remove("is-stamp-pop");
  void el.offsetWidth;
  el.classList.add("is-stamp-pop");
  clearTimeout(el._celStampTimer);
  el._celStampTimer = setTimeout(() => el.classList.remove("is-stamp-pop"), 560);
}

export function flashHoloElement(el, withSparkles = true) {
  if (!el) return;
  if (canPlayCelebrationFx()) {
    el.classList.remove("is-holo-flash");
    void el.offsetWidth;
    el.classList.add("is-holo-flash");
    clearTimeout(el._celHoloTimer);
    el._celHoloTimer = setTimeout(() => el.classList.remove("is-holo-flash"), 980);
    if (withSparkles) {
      burstCelebration(el, { palette: "rainbow", count: 18, spread: 1.25, minSpeed: 90, maxSpeed: 185, includeBall: false });
    }
  }
}

export function bindStampReplayButtons(container) {
  if (!container) return;
  container.querySelectorAll(".celebration-stamp").forEach((btn) => {
    if (btn.dataset.celBound === "1") return;
    btn.dataset.celBound = "1";
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const pal = btn.dataset.celPalette || "gold";
      triggerStampPop(btn);
      burstCelebration(btn, { palette: pal, count: 28 });
    });
  });
}

/* ---------- 隐藏小趣味：顶栏篮球图标连点 3 下投篮彩蛋 ---------- */

export function bindBrandBallEasterEgg(logoEl) {
  if (!logoEl || logoEl.dataset.ballEggBound === "1") return;
  logoEl.dataset.ballEggBound = "1";
  let clicks = 0;
  let resetTimer = null;
  logoEl.addEventListener("click", () => {
    clicks += 1;
    clearTimeout(resetTimer);
    resetTimer = setTimeout(() => { clicks = 0; }, 1100);
    if (clicks >= 3) {
      clicks = 0;
      if (canPlayCelebrationFx()) {
        logoEl.classList.remove("is-ball-dunk");
        void logoEl.offsetWidth;
        logoEl.classList.add("is-ball-dunk");
        clearTimeout(logoEl._dunkTimer);
        logoEl._dunkTimer = setTimeout(() => logoEl.classList.remove("is-ball-dunk"), 680);
        burstCelebration(logoEl, { palette: "gold", count: 22, spread: 1.35, minSpeed: 95, maxSpeed: 195, includeBall: true });
      }
    }
  });
}

/* ---------- 暴露轻量调试接口（仅用于实机验证与快速体验） ---------- */

export function exposeCelebrationHelpers() {
  if (typeof window === "undefined") return;
  window.__hoopCelebrations = {
    isEnabled: isCelebrationEnabled,
    setEnabled: setCelebrationEnabled,
    burst: burstCelebration,
    getState: () => JSON.parse(JSON.stringify(loadStore())),
    simulatePosBreakthrough(pos = "PG", delta = 180, prevChar = "上任主力") {
      const st = loadStore();
      const cur = st.positions && st.positions[pos];
      const curRank = Number((cur && cur.rank) || 10200);
      const prevScore = Math.max(8500, curRank - delta);
      const sig = `sim:pos:${pos}:${Date.now()}`;
      const item = {
        sig,
        kind: "pos_record",
        pos,
        char_name: String((cur && cur.char) || "测试主力"),
        run_id: String((cur && cur.run_id) || ""),
        score: curRank,
        prev_score: prevScore,
        prev_char: prevChar,
        delta: curRank - prevScore,
        throne_change: Boolean(prevChar && cur && prevChar !== cur.char),
        crossed_10k: prevScore < 10000 && curRank >= 10000,
        tier_up: scoreToTier(prevScore) !== scoreToTier(curRank) ? `${scoreToTier(prevScore)} → ${scoreToTier(curRank)}` : "",
        created_at: Date.now(),
      };
      st.pending[`pos:${pos}`] = item;
      if (item.run_id) st.handoffs[item.run_id] = item;
      saveStore(st);
      return item;
    },
    simulateCharBreakthrough(charId, delta = 160) {
      const st = loadStore();
      const cid = String(Number(charId || 0));
      const cur = (st.chars && st.chars[cid]) || { rank: 10100, name: "主力角色", pos: "PG", run_id: "", card_key: "" };
      const prevScore = Math.max(8500, Number(cur.rank || 10100) - delta);
      const item = {
        sig: `sim:char:${cid}:${Date.now()}`,
        kind: "char_pb",
        char_id: Number(cid),
        char_name: cur.name,
        pos: cur.pos,
        run_id: cur.run_id,
        card_key: cur.card_key,
        score: Number(cur.rank || 10100),
        prev_score: prevScore,
        delta: Number(cur.rank || 10100) - prevScore,
        crossed_10k: prevScore < 10000 && Number(cur.rank) >= 10000,
        tier_up: "",
        created_at: Date.now(),
      };
      st.pending[`char:${cid}`] = item;
      saveStore(st);
      return item;
    },
    simulateRainbowNote(noteId, charId = 0, charName = "", score = 950) {
      const st = loadStore();
      const nid = String(noteId || "");
      if (!nid) return null;
      const item = {
        sig: `sim:note:${nid}:${Date.now()}`,
        kind: "rainbow_note",
        note_id: nid,
        char_id: Number(charId || 0),
        char_name: String(charName || ""),
        score: Number(score || 0),
        first_for_char: Boolean(charId),
        created_at: Date.now(),
      };
      st.pending[`note:${nid}`] = item;
      if (charId) {
        st.pending[`char_rainbow:${Number(charId)}`] = Object.assign({}, item, {
          sig: `sim:char_rainbow:${charId}:${Date.now()}`,
          kind: "char_first_rainbow",
        });
      }
      saveStore(st);
      return item;
    },
  };
}
