// DOM 工具、HTML 转义、头像与 Markdown 渲染基础模块
export function $(id) {
  return document.getElementById(id);
}

export function esc(str) {
  return String(str == null ? "" : str)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function avatarHtml(src, name, cls) {
  const c = cls ? "avatar " + cls : "avatar";
  if (src) {
    return `<img class="${c}" src="${esc(src)}" alt="${esc(name || "")}" loading="lazy" onerror="this.style.display='none'" />`;
  }
  const ch = (name || "?").slice(0, 1);
  return `<span class="${c} avatar-fallback">${esc(ch)}</span>`;
}

export function equipIcoHtml(src, name, extraCls, cfgId = null) {
  const cls = extraCls ? `equip-ico ${extraCls}` : "equip-ico";
  if (src) {
    return `<img class="${cls}" src="${esc(src)}" alt="${esc(name || "")}" loading="lazy" onerror="this.style.display='none'" />`;
  }
  const isLamp = Number(cfgId) === 11010 || String(name || "").includes("薪火之灯");
  if (isLamp) {
    return `<span class="${cls} equip-ico-lamp" aria-hidden="true" title="薪火之灯">🏮</span>`;
  }
  return `<span class="${cls} avatar-fallback">${esc((name || "器").slice(0, 1))}</span>`;
}

export function isSnowNote(n) {
  if (!n || typeof n !== "object") return false;
  if (n.sp_kind === "snow_exp") return true;
  const hl = String(n.highlights || "");
  return hl.includes("雪原");
}

export function renderScenarioFactorBadge(spKind, spStar = null, opts = {}) {
  const kind = String(spKind || "").trim();
  const hasStar = spStar !== null && spStar !== undefined && Number(spStar) > 0;
  const starTxt = hasStar ? `${Number(spStar)}★` : "";
  const compact = Boolean(opts && opts.compact);
  if (kind === "snow_exp") {
    const label = starTxt ? `❄️ 雪原${starTxt}` : "❄️ 雪原";
    const tip = "『雪原的历练』：触发大幅提属性并可获取/升级踏雪游龙，雪原剧本下任意品阶/星级优先于旧赛季超能力";
    return `<span class="badge badge-ice${compact ? " badge-compact" : ""}" title="${esc(tip)}">${esc(label)}</span>`;
  }
  if (kind === "superpower") {
    const label = starTxt ? `旧·超能力${starTxt}` : "旧·超能力";
    const tip = "旧赛季东部剧本因子『经理的超能力』，雪原开荒期仅作过渡，有雪原笔记时优先替换";
    return `<span class="badge badge-legacy-sp${compact ? " badge-compact" : ""}" title="${esc(tip)}">${esc(label)}</span>`;
  }
  return "";
}

export function stripLeadingFactorFromHighlights(highlights, spKind) {
  const raw = String(highlights || "").trim();
  if (!raw || !spKind) return raw;
  const parts = raw.split(/\s*[·|]\s*/).filter(Boolean);
  const filtered = parts.filter((seg) => {
    if (spKind === "snow_exp" && /雪原/.test(seg)) return false;
    if (spKind === "superpower" && /超能力/.test(seg)) return false;
    return true;
  });
  return filtered.join(" · ");
}

export function formatEquipTier(communityTier, statTier, fallback = "") {
  const ct = String(communityTier || "").trim();
  if (ct && ct !== "未上榜") return ct;
  const st = String(statTier || "").trim();
  if (st) return `面板 ${st}档`;
  return fallback;
}

// 球员总分评级表（与 src/roster_pool.py 严格 1:1 零漂移，2026-12-24 雪原改版实机锁死）
export const ROSTER_TIER_THRESHOLDS = [
  { tier: "★SSS+", min: 17500 },
  { tier: "★SSS", min: 16750 },
  { tier: "★SS+", min: 16000 },
  { tier: "★SS", min: 15250 },
  { tier: "★S+", min: 14500 },
  { tier: "★S", min: 13750 },
  { tier: "★A+", min: 13000 },
  { tier: "★A", min: 12250 },
  { tier: "SSS+", min: 11500 },
  { tier: "SSS", min: 10750 },
  { tier: "SS+", min: 10000 },
  { tier: "SS", min: 9000 },
  { tier: "S+", min: 7750 },
  { tier: "S", min: 6500 },
  { tier: "A+", min: 5500 },
  { tier: "A", min: 0 },
];

export const ROSTER_CUTOFF_CHOICES = [
  "★S+", "★S", "★A+", "★A", "SSS+", "SSS", "SS+", "SS", "S+", "S",
];

// 单项属性评级表（与 src/roster_pool.py 严格 1:1 零漂移，66/66 实拍样本零误差）
export const ATTR_TIER_THRESHOLDS = [
  { tier: "★S+", min: 4650 },
  { tier: "★S", min: 4500 },
  { tier: "★A+", min: 4350 },
  { tier: "★A", min: 4200 },
  { tier: "★B+", min: 4050 },
  { tier: "★B", min: 3900 },
  { tier: "★C+", min: 3750 },
  { tier: "★C", min: 3600 },
  { tier: "★D+", min: 3450 },
  { tier: "★D", min: 3300 },
  { tier: "★E+", min: 3150 },
  { tier: "★E", min: 3000 },
  { tier: "★F+", min: 2850 },
  { tier: "★F", min: 2700 },
  { tier: "★G+", min: 2500 },
  { tier: "★G", min: 2300 },
  { tier: "SSS+", min: 2100 },
  { tier: "SSS", min: 1900 },
  { tier: "SS+", min: 1700 },
  { tier: "SS", min: 1500 },
  { tier: "S+", min: 1200 },
  { tier: "S", min: 1000 },
  { tier: "A+", min: 800 },
  { tier: "A", min: 650 },
  { tier: "B+", min: 550 },
  { tier: "B", min: 450 },
  { tier: "C+", min: 350 },
  { tier: "C", min: 250 },
  { tier: "D+", min: 180 },
  { tier: "D", min: 120 },
  { tier: "E", min: 60 },
  { tier: "F", min: 30 },
  { tier: "G", min: 0 },
];

export function scoreToRosterTier(score) {
  const s = Number(score || 0);
  if (s <= 0) return "";
  for (const row of ROSTER_TIER_THRESHOLDS) {
    if (s >= row.min) return row.tier;
  }
  return "A";
}

export function attrValueToTier(val) {
  const v = Number(val || 0);
  if (v <= 0) return "";
  for (const row of ATTR_TIER_THRESHOLDS) {
    if (v >= row.min) return row.tier;
  }
  return "G";
}

export function rosterTierBadgeClass(tier) {
  const t = String(tier || "").trim().toUpperCase();
  if (t.startsWith("★SS") || t.startsWith("★SSS")) return "badge-roster-star-top";
  if (t.startsWith("★")) return "badge-roster-star";
  if (t === "SSS+") return "badge-roster-sssp";
  if (t === "SSS") return "badge-roster-sss";
  if (t === "SS+") return "badge-roster-ssp";
  if (t === "SS") return "badge-roster-ss";
  if (t === "S+") return "badge-roster-sp";
  return "badge-blue";
}

export function attrTierBadgeHtml(val) {
  const tier = attrValueToTier(val);
  if (!tier) return "";
  let cls = "attr-tier-low";
  if (tier.startsWith("★")) cls = "attr-tier-star";
  else if (tier === "SSS+" || tier === "SSS") cls = "attr-tier-sss";
  else if (tier === "SS+" || tier === "SS") cls = "attr-tier-ss";
  else if (tier === "S+" || tier === "S") cls = "attr-tier-s";
  return `<span class="attr-tier-pill ${cls}" title="${esc(`属性评级 ${tier}`)}">${esc(tier)}</span>`;
}

const NOTE_TIER_META = {
  7: { name: "彩", cls: "badge-note-rainbow", color: "var(--note-rainbow-text, var(--purple))" },
  6: { name: "红", cls: "badge-note-red", color: "var(--red)" },
  5: { name: "金", cls: "badge-note-gold", color: "var(--gold-text)" },
  4: { name: "紫", cls: "badge-note-purple", color: "var(--purple)" },
  3: { name: "蓝", cls: "badge-note-blue", color: "var(--accent)" },
  2: { name: "绿", cls: "badge-note-green", color: "var(--green)" },
  1: { name: "白", cls: "badge-note-white", color: "var(--text-muted)" },
};

export function noteTierName(rank) {
  const r = Number(rank || 0);
  if (r >= 7) return "彩";
  const m = NOTE_TIER_META[r];
  return m ? m.name : "";
}

export function noteTierBadgeClass(rank) {
  const r = Number(rank || 0);
  if (r >= 7) return NOTE_TIER_META[7].cls;
  const m = NOTE_TIER_META[r];
  return m ? m.cls : "badge-muted";
}

export function noteTierTextColor(rank) {
  const r = Number(rank || 0);
  if (r >= 7) return NOTE_TIER_META[7].color;
  const m = NOTE_TIER_META[r];
  return m ? m.color : "var(--text-muted)";
}

export function noteTierBadgeHtml(rank, score = null, suffix = "") {
  const r = Number(rank || 0);
  const name = noteTierName(r);
  if (!name) return "";
  const cls = noteTierBadgeClass(r);
  const hasScore = score !== null && score !== undefined && score !== "";
  const label = hasScore ? `${name} ${score}${suffix}` : `${name}${suffix}`;
  return `<span class="badge ${cls}" title="${esc(`${name}品质`)}">${esc(label)}</span>`;
}

export function setConnBadge(online, text) {
  const el = $("conn-badge");
  const btn = $("live-pulse-btn");
  const dot = $("live-pulse-dot");
  if (el) el.textContent = text;
  if (btn) {
    btn.classList.toggle("is-online", Boolean(online));
    btn.classList.toggle("is-offline", !online);
  }
  if (dot && !online) {
    dot.className = "live-pulse-dot offline";
  }
}

export function computeRunRecords(ov) {
  const runs = (ov && ov.runs) || [];
  let bestRun = null;
  const posBestIds = new Set();
  const charBestMap = {};
  for (const r of runs) {
    if (!r || !(r.final_rank > 0)) continue;
    if (!bestRun || r.final_rank > bestRun.final_rank) bestRun = r;
    const key = r.main_char_id || r.main_name;
    if (key && (!charBestMap[key] || r.final_rank > charBestMap[key].final_rank)) {
      charBestMap[key] = r;
    }
  }
  for (const p of (ov && ov.positions) || []) {
    if (p && p.best_rank > 0 && p.best_run_id) posBestIds.add(p.best_run_id);
  }
  const charBestIds = new Set(Object.values(charBestMap).map((r) => r.run_id));
  return {
    globalBestId: bestRun ? bestRun.run_id : "",
    globalBestRun: bestRun,
    posBestIds,
    charBestIds,
  };
}

let _noteUndoTimer = null;
export function showNoteUndoToast(text, onUndo) {
  let el = document.getElementById("note-undo-toast");
  if (!el) {
    el = document.createElement("div");
    el.id = "note-undo-toast";
    el.className = "note-undo-toast";
    el.setAttribute("role", "status");
    document.body.appendChild(el);
  }
  if (_noteUndoTimer) {
    clearTimeout(_noteUndoTimer);
    _noteUndoTimer = null;
  }
  el.innerHTML = `<span>${esc(text)}</span>${typeof onUndo === "function" ? '<button type="button" class="note-undo-btn">撤销</button>' : ""}`;
  if (typeof onUndo === "function") {
    const btn = el.querySelector(".note-undo-btn");
    if (btn) {
      btn.addEventListener("click", async () => {
        btn.disabled = true;
        el.classList.remove("visible");
        try {
          await onUndo();
        } catch (_) {}
      });
    }
  }
  requestAnimationFrame(() => el.classList.add("visible"));
  _noteUndoTimer = setTimeout(() => {
    el.classList.remove("visible");
    _noteUndoTimer = null;
  }, typeof onUndo === "function" ? 6000 : 2800);
}

function renderCharPillHtml(rawSpec, ctx) {
  const parts = String(rawSpec || "").split("|");
  const key = (parts[0] || "").trim();
  const meta = parts.slice(1).join("|").trim();
  const resolver = ctx && typeof ctx.resolveChar === "function" ? ctx.resolveChar : null;
  const info = resolver ? resolver(key) : null;
  const label = (info && info.name) || key;
  if (!info) {
    const metaHtml = meta ? `<span class="md-char-meta">${esc(meta)}</span>` : "";
    return `<span class="md-char-pill is-static"><span class="md-char-name">${esc(label)}</span>${metaHtml}</span>`;
  }
  const avatarHtml = info.head
    ? `<img class="md-char-avatar" src="${esc(info.head)}" alt="${esc(label)}" loading="lazy" />`
    : "";
  const metaHtml = meta ? `<span class="md-char-meta">${esc(meta)}</span>` : "";
  return `<button type="button" class="md-char-pill" data-jump-char="${Number(info.id)}" title="直达 ${esc(label)} 配装器">${avatarHtml}<span class="md-char-name">${esc(label)}</span>${metaHtml}</button>`;
}

export function renderInlineMd(raw, ctx = null) {
  const tokens = [];
  const rawStr = String(raw || "").replace(/@\{([^}]+)\}/g, (_, spec) => {
    const idx = tokens.length;
    tokens.push(renderCharPillHtml(spec, ctx));
    return `\u0000CHAR${idx}\u0000`;
  });
  let s = esc(rawStr);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/\*([^*]+)\*/g, "<em>$1</em>");
  s = s.replace(/\[([^\]]+)\]\(([^)]+)\)/g, (_, text, href) => {
    const safe = /^https?:\/\//i.test(href) ? href : "#";
    return safe === "#" ? `<span>${text}</span>` : `<a href="${safe}" target="_blank" rel="noopener">${text}</a>`;
  });
  if (tokens.length) {
    s = s.replace(/\u0000CHAR(\d+)\u0000/g, (_, idx) => tokens[Number(idx)] || "");
  }
  return s;
}

function renderPlanCardsBlock(blockText, ctx = null) {
  const rawCards = String(blockText || "")
    .split(/\n\s*---+\s*\n/)
    .map((s) => s.trim())
    .filter(Boolean);
  if (!rawCards.length) return "";
  const resolver = ctx && typeof ctx.resolveChar === "function" ? ctx.resolveChar : null;

  const cardsHtml = rawCards.map((chunk) => {
    const card = {};
    let lastKey = "";
    for (const rawLine of chunk.split("\n")) {
      const m = rawLine.match(/^\s*([a-zA-Z_]+)\s*[:：]\s*(.*)$/);
      if (m) {
        const k = m[1].trim().toLowerCase();
        card[k] = m[2].trim();
        lastKey = k;
      } else if (lastKey && rawLine.trim()) {
        card[lastKey] = `${card[lastKey]} ${rawLine.trim()}`.trim();
      }
    }

    const whoRaw = card.who || card.char || card.target || "";
    const whoParts = whoRaw
      .split(/\s*(?:\/|、|,|，|⇄|\+)\s*/)
      .map((x) => x.trim())
      .filter(Boolean);
    const resolvedChars = whoParts.map((w) => {
      const clean = w.replace(/^@\{|\}$/g, "").split("|")[0].trim();
      return (resolver && resolver(clean)) || { id: 0, name: clean, pos: "", head: "" };
    });
    const primary = resolvedChars[0] || { id: 0, name: whoRaw || "待定", pos: "", head: "" };
    const posText = card.pos || primary.pos || "";
    const toneRaw = (card.tone || "").toLowerCase();
    const toneCls = ["accent", "green", "gold", "muted"].includes(toneRaw) ? `tone-${toneRaw}` : "tone-accent";
    const badgeHtml = card.badge
      ? `<span class="plan-action-badge ${toneCls}">${esc(card.badge)}</span>`
      : "";

    const avatars = resolvedChars.filter((c) => c && c.head).slice(0, 2);
    const avatarHtml = avatars.length > 1
      ? `<div class="plan-action-avatars is-duo">${avatars.map((c) => `<img src="${esc(c.head)}" alt="${esc(c.name)}" loading="lazy" />`).join("")}</div>`
      : avatars.length === 1
        ? `<div class="plan-action-avatars"><img src="${esc(avatars[0].head)}" alt="${esc(avatars[0].name)}" loading="lazy" /></div>`
        : `<div class="plan-action-avatars is-fallback">${esc((primary.name || "?").slice(0, 1))}</div>`;

    const displayName = resolvedChars.length > 1
      ? resolvedChars.map((c) => c.name).join(" / ")
      : primary.name;

    const whoInner = `
      ${avatarHtml}
      <div class="plan-action-who-meta">
        ${badgeHtml}
        <div class="plan-action-name-row">
          <span class="plan-action-name">${esc(displayName)}</span>
          ${posText ? `<span class="plan-action-pos">${esc(posText)}</span>` : ""}
        </div>
      </div>
    `;

    const whoBox = primary.id
      ? `<button type="button" class="plan-action-who is-clickable" data-jump-char="${Number(primary.id)}" title="直达 ${esc(primary.name)} 配装器">${whoInner}</button>`
      : `<div class="plan-action-who">${whoInner}</div>`;

    const rows = [];
    if (card.notes) {
      rows.push(`
        <div class="plan-action-row">
          <span class="plan-action-label">笔记</span>
          <div class="plan-action-val">${renderInlineMd(card.notes, ctx)}</div>
        </div>
      `);
    }
    if (card.goal) {
      rows.push(`
        <div class="plan-action-row">
          <span class="plan-action-label">目的</span>
          <div class="plan-action-val is-goal">${renderInlineMd(card.goal, ctx)}</div>
        </div>
      `);
    }
    if (card.tip) {
      rows.push(`
        <div class="plan-action-row is-tip">
          <span class="plan-action-label">补充</span>
          <div class="plan-action-val">${renderInlineMd(card.tip, ctx)}</div>
        </div>
      `);
    }

    return `
      <div class="plan-action-card ${toneCls}">
        ${whoBox}
        <div class="plan-action-rows">${rows.join("")}</div>
      </div>
    `;
  }).join("");

  return `<div class="plan-action-list">${cardsHtml}</div>`;
}

export function renderMarkdown(mdText, ctx = null) {
  if (!mdText) return "";
  // 去掉 HTML 元信息注释块
  const cleaned = String(mdText).replace(/<!--[\s\S]*?-->/g, "").replace(/\r\n/g, "\n");
  const lines = cleaned.split("\n");
  const out = [];
  let i = 0;

  while (i < lines.length) {
    const line = lines[i];
    const trim = line.trim();

    if (!trim) {
      i += 1;
      continue;
    }

    // 折叠详情块（:::details [open] 标题 ... :::）
    const dm = trim.match(/^:::details(?:\s+(open))?\s+(.+)$/i);
    if (dm) {
      const isOpen = Boolean(dm[1]);
      const summary = dm[2].trim();
      const buf = [];
      i += 1;
      while (i < lines.length && lines[i].trim() !== ":::") {
        buf.push(lines[i]);
        i += 1;
      }
      i += 1;
      out.push(
        `<details class="md-details"${isOpen ? " open" : ""}><summary class="md-details-summary">${renderInlineMd(summary, ctx)}</summary><div class="md-details-body">${renderMarkdown(buf.join("\n"), ctx)}</div></details>`
      );
      continue;
    }

    // 代码块 / 极简行动卡片块
    if (trim.startsWith("```")) {
      const lang = trim.slice(3).trim();
      const buf = [];
      i += 1;
      while (i < lines.length && !lines[i].trim().startsWith("```")) {
        buf.push(lines[i]);
        i += 1;
      }
      i += 1;
      if (lang.toLowerCase() === "plan-cards") {
        out.push(renderPlanCardsBlock(buf.join("\n"), ctx));
      } else {
        out.push(`<pre class="md-pre"><code data-lang="${esc(lang)}">${esc(buf.join("\n"))}</code></pre>`);
      }
      continue;
    }

    // 分隔线
    if (/^-{3,}$/.test(trim) || /^\*{3,}$/.test(trim)) {
      out.push("<hr class=\"md-hr\" />");
      i += 1;
      continue;
    }

    // 标题
    const hm = trim.match(/^(#{1,4})\s+(.+)$/);
    if (hm) {
      const lvl = hm[1].length;
      out.push(`<h${lvl} class="md-h${lvl}">${renderInlineMd(hm[2], ctx)}</h${lvl}>`);
      i += 1;
      continue;
    }

    // 引用块
    if (trim.startsWith(">")) {
      const qbuf = [];
      while (i < lines.length && lines[i].trim().startsWith(">")) {
        qbuf.push(lines[i].trim().replace(/^>\s?/, ""));
        i += 1;
      }
      out.push(`<blockquote class="md-quote">${qbuf.map((x) => renderInlineMd(x, ctx)).join("<br/>")}</blockquote>`);
      continue;
    }

    // 表格
    if (trim.includes("|") && i + 1 < lines.length && /^\s*\|?[\s:\-|]+\|[\s:\-|]*$/.test(lines[i + 1])) {
      const parseRow = (row) => row.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
      const headers = parseRow(line);
      i += 2;
      const rows = [];
      while (i < lines.length && lines[i].trim().includes("|") && lines[i].trim() !== "") {
        rows.push(parseRow(lines[i]));
        i += 1;
      }
      const thead = `<thead><tr>${headers.map((h) => `<th>${renderInlineMd(h, ctx)}</th>`).join("")}</tr></thead>`;
      const tbody = `<tbody>${rows.map((r) => `<tr>${headers.map((_, idx) => `<td>${renderInlineMd(r[idx] || "", ctx)}</td>`).join("")}</tr>`).join("")}</tbody>`;
      out.push(`<div class="md-table-wrap"><table class="md-table">${thead}${tbody}</table></div>`);
      continue;
    }

    // 无序 / 任务列表
    if (/^[-*+]\s+/.test(trim)) {
      const items = [];
      while (i < lines.length && /^\s*[-*+]\s+/.test(lines[i])) {
        const itemRaw = lines[i].replace(/^\s*[-*+]\s+/, "");
        const chk = itemRaw.match(/^\[( |x|X)\]\s+(.*)$/);
        if (chk) {
          const done = chk[1].toLowerCase() === "x";
          items.push(`<li class="md-task ${done ? "done" : ""}"><span class="md-chk">${done ? "☑" : "☐"}</span><span>${renderInlineMd(chk[2], ctx)}</span></li>`);
        } else {
          items.push(`<li>${renderInlineMd(itemRaw, ctx)}</li>`);
        }
        i += 1;
      }
      out.push(`<ul class="md-ul">${items.join("")}</ul>`);
      continue;
    }

    // 有序列表
    if (/^\d+\.\s+/.test(trim)) {
      const items = [];
      while (i < lines.length && /^\s*\d+\.\s+/.test(lines[i])) {
        items.push(`<li>${renderInlineMd(lines[i].replace(/^\s*\d+\.\s+/, ""), ctx)}</li>`);
        i += 1;
      }
      out.push(`<ol class="md-ol">${items.join("")}</ol>`);
      continue;
    }

    // 普通段落
    const pbuf = [trim];
    i += 1;
    while (
      i < lines.length &&
      lines[i].trim() &&
      !/^(#{1,4}\s|```|:::details\b|>|[-*+]\s|\d+\.\s|---+$)/.test(lines[i].trim())
    ) {
      pbuf.push(lines[i].trim());
      i += 1;
    }
    out.push(`<p class="md-p">${renderInlineMd(pbuf.join(" "), ctx)}</p>`);
  }
  return out.join("\n");
}

/* ---------- 轻量级滑动胶囊指示器（主导航 / 分段开关 / 模式 Tab 共享） ---------- */
export function prefersReducedMotion() {
  return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
}

export function syncSlidingPill(container, activeSelector = ".active", opts = {}) {
  if (!container) return;
  const immediate = typeof opts === "boolean" ? opts : Boolean(opts && opts.immediate);
  const activeEl = container.querySelector(activeSelector);
  let pill = container.querySelector(":scope > .slide-indicator");
  if (!activeEl || !container.offsetWidth || !activeEl.offsetWidth) {
    if (pill) pill.classList.remove("is-ready");
    container.classList.remove("has-slider");
    return;
  }
  const firstMount = !pill;
  if (!pill) {
    pill = document.createElement("span");
    pill.className = "slide-indicator";
    pill.setAttribute("aria-hidden", "true");
    container.insertBefore(pill, container.firstChild);
  }
  const skipAnim = immediate || firstMount || prefersReducedMotion();
  if (skipAnim) pill.classList.add("no-anim");
  const x = activeEl.offsetLeft;
  const y = activeEl.offsetTop;
  const w = activeEl.offsetWidth;
  const h = activeEl.offsetHeight;
  pill.style.width = `${w}px`;
  pill.style.height = `${h}px`;
  pill.style.transform = `translate3d(${x}px, ${y}px, 0)`;
  container.classList.add("has-slider");
  pill.classList.add("is-ready");
  if (skipAnim) {
    void pill.offsetWidth;
    pill.classList.remove("no-anim");
  }
}

export function syncAllSliders(immediate = false) {
  document.querySelectorAll(".main-nav, .seg, .compat-mode-tabs").forEach((el) => {
    if (!el.offsetWidth) return;
    const closedReveal = el.closest(".hc-reveal-inline:not(.is-open), .hc-collapse:not(.is-open)");
    if (closedReveal) return;
    syncSlidingPill(el, ".active", { immediate });
  });
}

export function triggerTempClass(el, cls, durationMs = 300) {
  if (!el) return;
  el.classList.remove(cls);
  void el.offsetWidth;
  el.classList.add(cls);
  clearTimeout(el._hcTempTimer);
  el._hcTempTimer = setTimeout(() => el.classList.remove(cls), durationMs);
}

/* ---------- 全站统一内容切换过渡原语（柔光预载 / 高度稳态换帧 / 行内与纵向平滑展开） ---------- */
export function hasSubstantialContent(el) {
  if (!el) return false;
  if (!el.children.length) return false;
  if (el.children.length === 1 && el.firstElementChild.classList.contains("empty-state")) {
    return false;
  }
  return el.getBoundingClientRect().height > 48;
}

export function setSoftLoading(el, loading) {
  if (!el) return;
  el.classList.toggle("hc-soft-loading", Boolean(loading));
  if (loading) {
    el.setAttribute("aria-busy", "true");
  } else {
    el.removeAttribute("aria-busy");
  }
}

function _cancelHeightTransition(el) {
  if (!el) return;
  if (el._hcHeightTimer) {
    clearTimeout(el._hcHeightTimer);
    el._hcHeightTimer = null;
  }
  if (el._hcHeightEndHandler) {
    el.removeEventListener("transitionend", el._hcHeightEndHandler);
    el._hcHeightEndHandler = null;
  }
  el.classList.remove("hc-height-transition");
  el.style.height = "";
  el.style.overflow = "";
}

export function swapContentSmoothly(el, renderFn, { animateHeight = true, fade = true, immediate = false } = {}) {
  if (!el || typeof renderFn !== "function") return;
  const skipAnim = immediate || prefersReducedMotion() || el.offsetParent === null;
  const fromH = !skipAnim && animateHeight ? Math.round(el.getBoundingClientRect().height) : 0;

  _cancelHeightTransition(el);
  setSoftLoading(el, false);
  renderFn();

  if (skipAnim) return;

  if (animateHeight && fromH > 2) {
    const toH = Math.round(el.getBoundingClientRect().height);
    if (toH > 2 && Math.abs(toH - fromH) > 4) {
      el.style.height = `${fromH}px`;
      el.style.overflow = "hidden";
      void el.offsetHeight;
      el.classList.add("hc-height-transition");
      el.style.height = `${toH}px`;
      const cleanup = () => _cancelHeightTransition(el);
      el._hcHeightEndHandler = (ev) => {
        if (ev.target === el && ev.propertyName === "height") cleanup();
      };
      el.addEventListener("transitionend", el._hcHeightEndHandler);
      el._hcHeightTimer = setTimeout(cleanup, 260);
    }
  }

  if (fade) {
    triggerTempClass(el, "hc-swap-in", 210);
  }
}

export function setInlineReveal(wrapEl, open, { immediate = false, onOpen = null } = {}) {
  if (!wrapEl) return;
  const want = Boolean(open);
  const skip = immediate || prefersReducedMotion();
  if (skip) wrapEl.classList.add("no-anim");
  wrapEl.classList.toggle("is-open", want);
  wrapEl.setAttribute("aria-hidden", want ? "false" : "true");
  try {
    wrapEl.inert = !want;
  } catch (_) {}
  if (skip) {
    void wrapEl.offsetWidth;
    wrapEl.classList.remove("no-anim");
  }
  if (want && typeof onOpen === "function") {
    requestAnimationFrame(() => onOpen(wrapEl));
  }
}

export function setVerticalCollapse(wrapEl, open, { immediate = false } = {}) {
  if (!wrapEl) return;
  const want = Boolean(open);
  const skip = immediate || prefersReducedMotion();
  if (skip) wrapEl.classList.add("no-anim");
  wrapEl.classList.toggle("is-open", want);
  wrapEl.setAttribute("aria-hidden", want ? "false" : "true");
  try {
    wrapEl.inert = !want;
  } catch (_) {}
  if (skip) {
    void wrapEl.offsetHeight;
    wrapEl.classList.remove("no-anim");
  }
}

/* ---------- 通用防抖、IME 安全输入、错误重试卡、弹层 A11y 与非阻塞确认框 ---------- */
export function debounce(fn, wait = 160) {
  let timer = null;
  let lastArgs = null;
  let lastCtx = null;
  const delay = Math.max(0, Number(wait) || 0);

  function debounced(...args) {
    lastArgs = args;
    lastCtx = this;
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => {
      timer = null;
      const a = lastArgs;
      const ctx = lastCtx;
      lastArgs = null;
      lastCtx = null;
      fn.apply(ctx, a);
    }, delay);
  }

  debounced.cancel = () => {
    if (timer) {
      clearTimeout(timer);
      timer = null;
    }
    lastArgs = null;
    lastCtx = null;
  };

  debounced.flush = () => {
    if (!timer) return;
    clearTimeout(timer);
    timer = null;
    const a = lastArgs;
    const ctx = lastCtx;
    lastArgs = null;
    lastCtx = null;
    fn.apply(ctx, a);
  };

  return debounced;
}

export function bindImeSafeInput(inputEl, onSearch, wait = 160) {
  if (!inputEl || typeof onSearch !== "function") {
    return () => {};
  }
  if (typeof inputEl._hcImeUnbind === "function") {
    inputEl._hcImeUnbind();
  }

  let composing = false;
  let lastCompVal = null;
  let lastCompAt = 0;
  let lastEmptyAt = 0;
  const debounced = debounce((val) => {
    onSearch(val);
  }, wait);

  const onCompositionStart = () => {
    composing = true;
    debounced.cancel();
  };

  const onCompositionEnd = () => {
    composing = false;
    debounced.cancel();
    const val = String(inputEl.value == null ? "" : inputEl.value);
    lastCompVal = val;
    lastCompAt = Date.now();
    onSearch(val);
  };

  const onInput = (e) => {
    if (composing || (e && e.isComposing)) return;
    const val = String(inputEl.value == null ? "" : inputEl.value);
    if (val === "") {
      debounced.cancel();
      lastCompVal = null;
      lastCompAt = 0;
      lastEmptyAt = Date.now();
      onSearch("");
      return;
    }
    if (lastCompAt && Date.now() - lastCompAt < 60 && val === lastCompVal) {
      lastCompAt = 0;
      return;
    }
    debounced(val);
  };

  const onSearchEvent = () => {
    if (composing) return;
    const val = String(inputEl.value == null ? "" : inputEl.value);
    if (val === "" && Date.now() - lastEmptyAt > 40) {
      debounced.cancel();
      lastEmptyAt = Date.now();
      onSearch("");
    }
  };

  inputEl.addEventListener("compositionstart", onCompositionStart);
  inputEl.addEventListener("compositionend", onCompositionEnd);
  inputEl.addEventListener("input", onInput);
  inputEl.addEventListener("search", onSearchEvent);
  inputEl.dataset.imeBound = "1";

  const unbind = () => {
    debounced.cancel();
    inputEl.removeEventListener("compositionstart", onCompositionStart);
    inputEl.removeEventListener("compositionend", onCompositionEnd);
    inputEl.removeEventListener("input", onInput);
    inputEl.removeEventListener("search", onSearchEvent);
    delete inputEl.dataset.imeBound;
    if (inputEl._hcImeUnbind === unbind) {
      delete inputEl._hcImeUnbind;
    }
  };

  inputEl._hcImeUnbind = unbind;
  return unbind;
}

export function renderErrorRetryHtml(
  message,
  { retryAttr = 'data-retry-action="reload"', label = "重试", sub = "" } = {}
) {
  const safeMsg = esc(message || "加载失败，请稍后重试");
  const safeSub = sub ? `<div class="hc-error-retry-sub">${esc(sub)}</div>` : "";
  const safeLabel = esc(label || "重试");
  const attrStr = String(retryAttr || 'data-retry-action="reload"').trim();
  return `
    <div class="hc-error-retry" role="alert">
      <div class="hc-error-retry-body">
        <div class="hc-error-retry-msg">${safeMsg}</div>
        ${safeSub}
      </div>
      <button type="button" class="action-btn action-btn-sm hc-error-retry-btn" ${attrStr}>${safeLabel}</button>
    </div>
  `;
}

const _OVERLAY_FOCUSABLE_SELECTOR = [
  "a[href]",
  "area[href]",
  "button:not([disabled])",
  'input:not([disabled]):not([type="hidden"])',
  "select:not([disabled])",
  "textarea:not([disabled])",
  "summary",
  '[tabindex]:not([tabindex="-1"])',
].join(", ");

const _activeOverlays = new Map();
let _savedBodyOverflow = "";
let _savedBodyPaddingRight = "";

function _getFocusableInOverlay(root) {
  if (!root || typeof root.querySelectorAll !== "function") return [];
  return [...root.querySelectorAll(_OVERLAY_FOCUSABLE_SELECTOR)].filter((el) => {
    if (!el || el.disabled) return false;
    if (el.getClientRects().length === 0) return false;
    let cur = el;
    while (cur && cur !== root) {
      if (cur.hidden || cur.inert || (cur.classList && cur.classList.contains("hidden"))) {
        return false;
      }
      cur = cur.parentElement;
    }
    return true;
  });
}

function _isTopmostOverlay(overlayEl) {
  if (!_activeOverlays.has(overlayEl)) return false;
  let lastKey = null;
  for (const k of _activeOverlays.keys()) lastKey = k;
  return lastKey === overlayEl;
}

export function openOverlayA11y(overlayEl, { focusTarget = null, triggerEl = null } = {}) {
  if (!overlayEl) return;

  const focusResolved = () => {
    if (!_activeOverlays.has(overlayEl)) return;
    let target = null;
    if (typeof focusTarget === "string") {
      target = overlayEl.querySelector(focusTarget);
    } else if (focusTarget instanceof HTMLElement) {
      target = focusTarget;
    }
    if (!target || target.getClientRects().length === 0) {
      const list = _getFocusableInOverlay(overlayEl);
      target = list[0] || overlayEl;
    }
    if (target === overlayEl && !overlayEl.hasAttribute("tabindex")) {
      overlayEl.setAttribute("tabindex", "-1");
    }
    try {
      target.focus({ preventScroll: true });
    } catch (_) {}
  };

  if (_activeOverlays.has(overlayEl)) {
    const existing = _activeOverlays.get(overlayEl);
    _activeOverlays.delete(overlayEl);
    _activeOverlays.set(overlayEl, existing);
    requestAnimationFrame(focusResolved);
    return;
  }

  const prevTrigger = triggerEl instanceof HTMLElement
    ? triggerEl
    : (document.activeElement instanceof HTMLElement ? document.activeElement : null);

  if (_activeOverlays.size === 0 && document.body) {
    _savedBodyOverflow = document.body.style.overflow;
    _savedBodyPaddingRight = document.body.style.paddingRight;
    const sbw = window.innerWidth - document.documentElement.clientWidth;
    document.body.style.overflow = "hidden";
    if (sbw > 0) {
      document.body.style.paddingRight = `${sbw}px`;
    }
    document.body.classList.add("hc-scroll-locked");
  }

  const onKeydown = (e) => {
    if (e.key !== "Tab") return;
    if (!_isTopmostOverlay(overlayEl)) return;
    const focusables = _getFocusableInOverlay(overlayEl);
    if (!focusables.length) {
      e.preventDefault();
      if (!overlayEl.hasAttribute("tabindex")) overlayEl.setAttribute("tabindex", "-1");
      try {
        overlayEl.focus({ preventScroll: true });
      } catch (_) {}
      return;
    }
    const first = focusables[0];
    const last = focusables[focusables.length - 1];
    const active = document.activeElement;
    if (e.shiftKey) {
      if (active === first || !overlayEl.contains(active)) {
        e.preventDefault();
        last.focus();
      }
    } else if (active === last || !overlayEl.contains(active)) {
      e.preventDefault();
      first.focus();
    }
  };

  document.addEventListener("keydown", onKeydown, true);
  _activeOverlays.set(overlayEl, { triggerEl: prevTrigger, onKeydown });
  requestAnimationFrame(focusResolved);
}

export function closeOverlayA11y(overlayEl) {
  if (!overlayEl || !_activeOverlays.has(overlayEl)) return;
  const entry = _activeOverlays.get(overlayEl);
  _activeOverlays.delete(overlayEl);
  document.removeEventListener("keydown", entry.onKeydown, true);

  if (_activeOverlays.size === 0 && document.body) {
    document.body.style.overflow = _savedBodyOverflow;
    document.body.style.paddingRight = _savedBodyPaddingRight;
    document.body.classList.remove("hc-scroll-locked");
  }

  const trig = entry.triggerEl;
  if (trig && trig.isConnected && typeof trig.focus === "function") {
    requestAnimationFrame(() => {
      try {
        if (trig.isConnected && trig.getClientRects().length > 0) {
          trig.focus({ preventScroll: true });
        }
      } catch (_) {}
    });
  }
}

let _confirmUid = 0;

export function showInlineConfirm({
  title = "确认操作",
  message = "",
  confirmLabel = "确认",
  cancelLabel = "取消",
  danger = false,
  triggerEl = null,
} = {}) {
  return new Promise((resolve) => {
    _confirmUid += 1;
    const titleId = `hc-confirm-title-${_confirmUid}`;
    const msgId = `hc-confirm-msg-${_confirmUid}`;
    const capturedTrigger = triggerEl instanceof HTMLElement
      ? triggerEl
      : (document.activeElement instanceof HTMLElement ? document.activeElement : null);

    const backdrop = document.createElement("div");
    backdrop.className = "hc-confirm-backdrop";
    backdrop.setAttribute("role", "alertdialog");
    backdrop.setAttribute("aria-modal", "true");
    backdrop.setAttribute("aria-labelledby", titleId);
    if (message) backdrop.setAttribute("aria-describedby", msgId);

    const msgHtml = message
      ? `<p class="hc-confirm-msg" id="${msgId}">${esc(message).replace(/\n/g, "<br/>")}</p>`
      : "";
    const confirmCls = danger
      ? "action-btn hc-confirm-danger-btn"
      : "action-btn action-btn-primary";

    backdrop.innerHTML = `
      <div class="hc-confirm-dialog">
        <div class="hc-confirm-head">
          <h3 class="hc-confirm-title" id="${titleId}">${esc(title)}</h3>
        </div>
        ${msgHtml}
        <div class="hc-confirm-foot">
          <button type="button" class="action-btn" data-confirm-act="cancel">${esc(cancelLabel)}</button>
          <button type="button" class="${confirmCls}" data-confirm-act="ok">${esc(confirmLabel)}</button>
        </div>
      </div>
    `;

    document.body.appendChild(backdrop);
    const cancelBtn = backdrop.querySelector('[data-confirm-act="cancel"]');
    const okBtn = backdrop.querySelector('[data-confirm-act="ok"]');

    let settled = false;
    const finish = (val) => {
      if (settled) return;
      settled = true;
      document.removeEventListener("keydown", onKeydown, true);
      closeOverlayA11y(backdrop);
      backdrop.classList.remove("is-open");
      const removeNode = () => {
        if (backdrop.parentNode) backdrop.parentNode.removeChild(backdrop);
      };
      if (prefersReducedMotion()) {
        removeNode();
      } else {
        setTimeout(removeNode, 180);
      }
      resolve(Boolean(val));
    };

    const onKeydown = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        finish(false);
      } else if (e.key === "Enter") {
        if (document.activeElement === cancelBtn) return;
        e.preventDefault();
        e.stopPropagation();
        finish(true);
      }
    };

    document.addEventListener("keydown", onKeydown, true);
    backdrop.addEventListener("click", (e) => {
      if (e.target === backdrop) finish(false);
    });
    cancelBtn?.addEventListener("click", () => finish(false));
    okBtn?.addEventListener("click", () => finish(true));

    openOverlayA11y(backdrop, {
      focusTarget: danger ? cancelBtn : okBtn,
      triggerEl: capturedTrigger,
    });
    requestAnimationFrame(() => {
      backdrop.classList.add("is-open");
    });
  });
}
