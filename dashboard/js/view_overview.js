import { state, hooks } from "./state.js";
import { $, esc, avatarHtml, computeRunRecords } from "./utils.js";
import { loadCoreData } from "./api.js";

export function renderOverview() {
  const ov = state.overview;
  if (!ov) return;
  const k = ov.kpi;
  const rec = computeRunRecords(ov);

  // 1. 4 张 KPI 卡片
  const delta10 = k.avg_rank_prev10 ? (k.avg_rank_recent10 - k.avg_rank_prev10).toFixed(0) : null;
  const deltaHtml = delta10 !== null
    ? `<span class="badge ${Number(delta10) >= 0 ? "badge-green" : "badge-red"}">${Number(delta10) >= 0 ? "+" : ""}${delta10} vs 前10局</span>`
    : "";

  const bestChar = k.best_char || (rec.globalBestRun ? rec.globalBestRun.main_name : "");
  const bestPos = k.best_pos || (rec.globalBestRun ? rec.globalBestRun.main_pos : "");
  const bestHolderBadge = bestChar
    ? `<span class="badge badge-champ">★ ${esc(bestChar)}${bestPos ? " · " + esc(bestPos) : ""}</span>`
    : "";

  const positions = ov.positions || [];
  const coveredPos = positions.filter((p) => p.best_rank > 0);
  const avgPosBest = k.pos_avg_best_rank || (coveredPos.length
    ? Math.round(coveredPos.reduce((s, p) => s + p.best_rank, 0) / coveredPos.length)
    : 0);
  const avgPosAuto = k.pos_avg_auto_est || (coveredPos.length
    ? Math.round(coveredPos.reduce((s, p) => s + (p.auto_est || Math.round(p.best_rank * 0.97)), 0) / coveredPos.length)
    : 0);
  const weakestPos = coveredPos.length
    ? coveredPos.reduce((m, p) => (p.best_rank < m.best_rank ? p : m), coveredPos[0])
    : null;
  const posKpiBadge = coveredPos.length === 5 && weakestPos
    ? `<span class="badge">短板 ${esc(weakestPos.pos)} ${weakestPos.best_rank.toLocaleString()}</span>`
    : `<span class="badge">已覆盖 ${coveredPos.length} / 5 位</span>`;

  $("overview-kpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">历史最高分</div>
      <div class="kpi-val kpi-val-gold">${k.best_rank ? k.best_rank.toLocaleString() : "—"}</div>
      <div class="kpi-foot"><span>累计归档 ${k.total_runs} 局</span>${bestHolderBadge}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">近 10 局均分</div>
      <div class="kpi-val">${k.avg_rank_recent10 ? Math.round(k.avg_rank_recent10).toLocaleString() : "—"}</div>
      <div class="kpi-foot"><span>全历史均分 ${k.avg_rank_all ? Math.round(k.avg_rank_all).toLocaleString() : "—"}</span>${deltaHtml}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">5 位置底座均分</div>
      <div class="kpi-val">${avgPosBest ? avgPosBest.toLocaleString() : "—"}</div>
      <div class="kpi-foot"><span>托管均估 ~${avgPosAuto ? avgPosAuto.toLocaleString() : "—"}</span>${posKpiBadge}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">自备彩笔记</div>
      <div class="kpi-val kpi-val-purple">${k.rainbow_notes_count} <span style="font-size:14px;font-weight:600;font-style:normal;color:var(--text-muted)">(${k.rainbow_chars_count}人)</span></div>
      <div class="kpi-foot"><span>总笔记 ${k.own_notes_total} 自备 · ${k.borrowed_notes_total} 好友</span>${k.diamonds ? `<span class="badge badge-blue">◆ ${esc(k.diamonds)}</span>` : ""}</div>
    </div>
  `;

  // 2. 5 位置最高评分底座
  const posSummaryEl = $("pos-base-summary") || $("pos-10k-summary");
  if (posSummaryEl) {
    posSummaryEl.textContent = !coveredPos.length
      ? "暂无位置记录"
      : coveredPos.length === 5
      ? `5 位置均分 ${avgPosBest.toLocaleString()}`
      : `已覆盖 ${coveredPos.length} / 5 位 · 均分 ${avgPosBest.toLocaleString()}`;
  }
  const maxPosRank = Math.max(0, ...positions.map((p) => p.best_rank || 0));
  $("overview-positions").innerHTML = positions.map((p) => {
    const hasRank = p.best_rank > 0;
    const pct = maxPosRank > 0 && hasRank ? Math.min(100, Math.round((p.best_rank / maxPosRank) * 100)) : 0;
    const isBest = maxPosRank > 0 && p.best_rank === maxPosRank;
    const cardCls = !hasRank ? "is-empty" : isBest ? "is-best" : "";
    return `
      <div class="pos-card ${cardCls}" data-run-id="${esc(p.best_run_id)}">
        <div class="pos-top">
          <span class="pos-code">${esc(p.pos)} · ${esc(p.pos_cn)}</span>
        </div>
        <div class="pos-who">
          ${avatarHtml(p.best_head, p.best_char)}
          <div>
            <div class="pos-score num">${hasRank ? p.best_rank.toLocaleString() : "—"}</div>
            <div class="pos-name">${esc(p.best_char || "暂无记录")}</div>
          </div>
        </div>
        <div class="pos-bar"><div class="pos-bar-fill" style="width:${pct}%"></div></div>
        <div class="pos-foot">
          <span>托管估 ~${p.auto_est ? p.auto_est.toLocaleString() : "—"}</span>
          <span>${p.run_count} 局</span>
        </div>
      </div>
    `;
  }).join("");

  document.querySelectorAll(".pos-card[data-run-id]").forEach((el) => {
    el.addEventListener("click", () => {
      const rid = el.dataset.runId;
      if (rid) {
        hooks.switchView?.("runs");
        hooks.selectRun?.(rid);
      }
    });
  });

  // 3. 填充筛选下拉
  const fillCharSelect = (selId, currentVal) => {
    const sel = $(selId);
    if (!sel) return;
    const opts = ['<option value="">全部主力</option>'].concat(
      ov.played_chars.map((c) => `<option value="${esc(c.name)}">${esc(c.name)} (${esc(c.pos || "?")})</option>`)
    );
    sel.innerHTML = opts.join("");
    sel.value = currentVal || "";
  };
  fillCharSelect("trend-char-filter", state.trendChar);
  fillCharSelect("run-char-filter", state.runChar);

  // 4. 折线图
  renderTrendChart();

  // 5. 本地数据就绪卡（0 战绩冷启动）或主力战绩速览墙（有战绩）
  $("overview-updated").textContent = `快照同步 ${ov.generated_at || ""}`;
  $("overview-warnings").innerHTML = (ov.goal_warnings || [])
    .map((w) => `<div class="warn-banner">▲ ${esc(w)}</div>`)
    .join("");

  const sync = ov.sync_status || {
    log_dir_ok: false,
    runs_count: k.total_runs || 0,
    owned_actors: 0,
    own_notes: k.own_notes_total || 0,
    borrowed_notes: k.borrowed_notes_total || 0,
    owned_equips: 0,
  };
  const charRecords = ov.char_records || [];
  const titleEl = $("overview-bottom-title");
  const subEl = $("overview-bottom-sub");
  const bottomEl = $("overview-bottlenecks");

  syncAssetAttentionDots(sync);

  if (k.total_runs === 0 || !charRecords.length) {
    if (titleEl) titleEl.textContent = "本地数据就绪状态";
    if (subEl) subEl.textContent = "首次打开无需手动录入，一键扫描游戏日志即可同步历史战绩与个人角色/笔记/器材池";

    const statusItems = [
      {
        label: "游戏日志目录",
        val: sync.log_dir_ok ? "已定位" : "未绑定",
        ok: Boolean(sync.log_dir_ok),
        hint: sync.log_dir_ok ? "可随时扫描读取" : "请先在桌面控制台选择游戏目录",
      },
      {
        label: "已归档战绩",
        val: `${sync.runs_count} 局`,
        ok: sync.runs_count > 0,
        hint: "完成育成后自动可扫入",
      },
      {
        label: "已有角色",
        val: `${sync.owned_actors} 人`,
        ok: sync.owned_actors > 0,
        hint: "用于过滤自有配对方案",
      },
      {
        label: "笔记库存",
        val: `${sync.own_notes} 自备 / ${sync.borrowed_notes} 借用`,
        ok: (sync.own_notes + sync.borrowed_notes) > 0,
        hint: "开局选人自动计算最优相性",
      },
      {
        label: "SSR 器材库",
        val: `${sync.owned_equips} 张`,
        ok: sync.owned_equips > 0,
        hint: "用于实盘 4+借1 配装推荐",
      },
    ];

    bottomEl.className = "readiness-wrap";
    bottomEl.innerHTML = `
      <div class="readiness-grid">
        ${statusItems.map((it) => `
          <div class="readiness-item ${it.ok ? "is-ok" : ""}">
            <div class="readiness-top">
              <span class="readiness-label">${esc(it.label)}</span>
              <span class="badge ${it.ok ? "badge-green" : ""}">${it.ok ? "就绪" : "待同步"}</span>
            </div>
            <div class="readiness-val num">${esc(it.val)}</div>
            <div class="readiness-hint">${esc(it.hint)}</div>
          </div>
        `).join("")}
      </div>
      <div class="readiness-actions">
        <button type="button" class="action-btn action-btn-primary" id="btn-coldstart-scan">🔄 立即扫描战绩并同步个人池</button>
        <span class="panel-sub" id="coldstart-scan-msg">无历史战绩时，也可直接切换到「笔记与配装」或「相性查询」查看全图鉴通用方案。</span>
      </div>
    `;

    const coldBtn = $("btn-coldstart-scan");
    if (coldBtn) {
      coldBtn.addEventListener("click", () => triggerOverviewScan(coldBtn, $("coldstart-scan-msg")));
    }
  } else {
    if (titleEl) titleEl.textContent = "主力战绩速览墙";
    if (subEl) subEl.textContent = "按历史最高评分降序汇总各主力表现，点击卡片直达对应角色的笔记与配装";

    bottomEl.className = "goal-grid";
    bottomEl.innerHTML = charRecords.map((c) => {
      const is10k = c.best_rank >= 10000;
      const pct = k.best_rank > 0 ? Math.min(100, Math.round((c.best_rank / k.best_rank) * 100)) : 0;
      return `
        <div class="goal-card" data-cid="${c.char_id || ""}">
          <div class="goal-head">
            ${avatarHtml(c.head, c.name)}
            <div style="min-width:0;flex:1">
              <div class="goal-title">
                <span>${esc(c.name)}</span>
                ${c.pos ? `<span class="badge badge-blue">${esc(c.pos)}</span>` : ""}
                ${c.has_rainbow_note ? '<span class="badge badge-note-rainbow">彩笔记</span>' : '<span class="badge">暂无彩笔记</span>'}
              </div>
              <div class="goal-meta">均分 ${c.avg_rank ? c.avg_rank.toLocaleString() : "—"} · 累计 ${c.run_count} 局</div>
            </div>
          </div>
          <div class="goal-progress-row">
            <span class="num">最高 <strong style="color:${is10k ? "var(--gold-deep, var(--gold))" : "inherit"}">${c.best_rank ? c.best_rank.toLocaleString() : "—"}</strong></span>
            <span class="panel-sub">点击查看配装 →</span>
          </div>
          <div class="pos-bar"><div class="pos-bar-fill" style="width:${pct}%;background:${is10k ? "var(--mint)" : "var(--accent)"}"></div></div>
        </div>
      `;
    }).join("");

    document.querySelectorAll(".goal-card[data-cid]").forEach((el) => {
      el.addEventListener("click", () => {
        const cid = Number(el.dataset.cid);
        if (cid) {
          state.plannerCharId = cid;
          const sel = $("planner-char-select");
          if (sel) sel.value = String(cid);
          hooks.switchView?.("box");
          hooks.loadPlanner?.();
        }
      });
    });
  }
}

export function syncAssetAttentionDots(sync) {
  const attn = (sync && sync.asset_attention) || {};
  const notesDirty = Boolean(attn.notes_dirty || ((sync && sync.note_buckets && sync.note_buckets.own && sync.note_buckets.own.state) === "dirty"));
  const equipsDirty = Boolean(attn.equips_dirty || ((sync && sync.equip_freshness && sync.equip_freshness.state) === "dirty"));
  const anyDirty = Boolean(notesDirty || equipsDirty);
  const navDot = $("nav-box-dot");
  if (navDot) {
    navDot.classList.toggle("hidden", !anyDirty);
    const navBtn = navDot.closest(".nav-btn");
    if (navBtn) {
      navBtn.title = anyDirty && attn.summary ? `检测到资产变动：${attn.summary}（进入后可一键跟拍对齐）` : "";
    }
  }
  const ownDot = $("sub-dot-own");
  if (ownDot) ownDot.classList.toggle("hidden", !notesDirty);
  const eqDot = $("sub-dot-equips");
  if (eqDot) eqDot.classList.toggle("hidden", !equipsDirty);
}

export async function triggerOverviewScan(btnEl, msgEl) {
  if (!state.online) {
    alert("当前为离线静态快照模式，请通过桌面控制台打开本地作战室后再执行扫描。");
    return;
  }
  const origText = btnEl ? btnEl.textContent : "";
  if (btnEl) {
    btnEl.disabled = true;
    btnEl.textContent = "扫描中…";
  }
  if (msgEl) msgEl.textContent = "正在扫描游戏日志并同步个人库存…";
  try {
    const resp = await fetch("/api/scan", { method: "POST" });
    const data = await resp.json();
    await loadCoreData();
    const targetMsg = $("coldstart-scan-msg") || msgEl;
    if (targetMsg) {
      targetMsg.textContent = data && data.message ? data.message : "扫描完成";
    }
  } catch (e) {
    if (msgEl) msgEl.textContent = "扫描失败：" + (e.message || e);
  } finally {
    if (btnEl) {
      btnEl.disabled = false;
      btnEl.textContent = origText || "🔄 立即扫描战绩并同步个人池";
    }
  }
}

export function getThemeChartPalette() {
  const cs = getComputedStyle(document.documentElement);
  const pick = (name, fallback) => (cs.getPropertyValue(name) || "").trim() || fallback;
  const isDark = (document.documentElement.getAttribute("data-theme") || "light") === "dark";
  return {
    isDark,
    grid: pick("--chart-grid", isDark ? "rgba(148,184,255,0.14)" : "rgba(16,27,51,0.11)"),
    axis: pick("--chart-axis", isDark ? "#98acd0" : "#526485"),
    line: pick("--chart-line", isDark ? "#4d8dff" : "#1b5bff"),
    gradTop: pick("--chart-grad-top", isDark ? "rgba(77,141,255,0.30)" : "rgba(27,92,255,0.22)"),
    gradBot: pick("--chart-grad-bot", isDark ? "rgba(77,141,255,0.02)" : "rgba(27,92,255,0.02)"),
    dotStroke: pick("--chart-dot-stroke", isDark ? "#131f38" : "#ffffff"),
    refLine: pick("--chart-ref-line", isDark ? "#ffb703" : "#e68a00"),
    refLabel: pick("--chart-ref-label", isDark ? "#ffc83d" : "#b86700"),
    refPillBg: pick("--chart-ref-pill-bg", isDark ? "rgba(255,183,3,0.18)" : "#fff4d1"),
    peakDot: pick("--chart-peak-dot", isDark ? "#ffb703" : "#ff8a00"),
    peakDotStroke: pick("--chart-peak-dot-stroke", isDark ? "#131f38" : "#101b33"),
  };
}

export function renderTrendChart() {
  const ov = state.overview;
  if (!ov) return;
  let runs = ov.runs.filter((r) => r.final_rank > 0);
  if (state.trendChar) {
    runs = runs.filter((r) => r.main_name === state.trendChar);
  }
  if (state.trendLimit > 0 && runs.length > state.trendLimit) {
    runs = runs.slice(-state.trendLimit);
  }
  const host = $("trend-chart");
  if (!runs.length) {
    host.innerHTML = '<div class="empty-state">该筛选条件下暂无战绩数据</div>';
    return;
  }

  const pal = getThemeChartPalette();
  const measuredW = host.clientWidth ? Math.round(host.clientWidth) : 1120;
  const W = Math.max(680, Math.min(1320, measuredW));
  const H = 252;
  const padL = 54;
  const padR = 24;
  const padT = 20;
  const padB = 30;
  const plotW = W - padL - padR;
  const plotH = H - padT - padB;

  const scores = runs.map((r) => r.final_rank);
  const minScore = Math.min(...scores);
  const maxScore = Math.max(...scores);
  const avgScore = Math.round(scores.reduce((a, b) => a + b, 0) / scores.length);
  let minY = Math.max(0, Math.floor((minScore - 200) / 500) * 500);
  let maxY = Math.ceil((maxScore + 200) / 500) * 500;
  if (maxY - minY < 500) {
    maxY = minY + 500;
  }
  const spanY = Math.max(500, maxY - minY);

  const xOf = (i) => padL + (runs.length === 1 ? plotW / 2 : (i / (runs.length - 1)) * plotW);
  const yOf = (v) => padT + plotH - ((v - minY) / spanY) * plotH;

  // 水平网格线
  const ticks = [];
  const step = spanY > 3500 ? 1000 : 500;
  for (let v = minY; v <= maxY; v += step) {
    ticks.push(v);
  }
  const gridSvg = ticks.map((v) => {
    const y = yOf(v);
    const yStr = y.toFixed(1);
    return `
      <line x1="${padL}" y1="${yStr}" x2="${W - padR}" y2="${yStr}"
            stroke="${pal.grid}" stroke-width="1" />
      <text x="${padL - 9}" y="${(y + 4).toFixed(1)}" text-anchor="end"
            fill="${pal.axis}" font-size="11" font-weight="600">${v.toLocaleString()}</text>
    `;
  }).join("");

  // 动态均分参考线（标签自动避让高分侧）
  const qLen = Math.max(1, Math.ceil(runs.length * 0.28));
  const leftAvg = scores.slice(0, qLen).reduce((a, b) => a + b, 0) / qLen;
  const rightAvg = scores.slice(-qLen).reduce((a, b) => a + b, 0) / qLen;
  const pillOnLeft = leftAvg <= rightAvg;
  const avgLabel = `均分 ${avgScore.toLocaleString()}`;
  const pillW = Math.max(84, avgLabel.length * 9 + 18);
  const pillX = pillOnLeft ? (padL + 10) : (W - padR - pillW - 4);
  const avgY = yOf(avgScore);
  const avgPillY = Math.max(padT + 2, avgY - 21);
  const avgRefSvg = `
    <line x1="${padL}" y1="${avgY.toFixed(1)}" x2="${W - padR}" y2="${avgY.toFixed(1)}"
          stroke="${pal.refLine}" stroke-dasharray="6 4" stroke-width="1.6" />
    <rect x="${pillX}" y="${avgPillY.toFixed(1)}" width="${pillW}" height="18" rx="9"
          fill="${pal.refPillBg}" stroke="${pal.refLine}" stroke-width="1.2" />
    <text x="${pillX + pillW / 2}" y="${(avgPillY + 12.5).toFixed(1)}" text-anchor="middle"
          fill="${pal.refLabel}" font-size="10.5" font-weight="800">${avgLabel}</text>
  `;

  // 折线与渐变填充
  const pts = runs.map((r, i) => `${xOf(i).toFixed(1)},${yOf(r.final_rank).toFixed(1)}`).join(" ");
  const areaPts = `${xOf(0).toFixed(1)},${(padT + plotH).toFixed(1)} ${pts} ${xOf(runs.length - 1).toFixed(1)},${(padT + plotH).toFixed(1)}`;

  // X 轴稀疏日期标签
  const labelCount = Math.min(7, runs.length);
  const xLabels = [];
  for (let k = 0; k < labelCount; k++) {
    const idx = labelCount === 1 ? 0 : Math.round((k / (labelCount - 1)) * (runs.length - 1));
    xLabels.push(`<text x="${xOf(idx).toFixed(1)}" y="${H - 8}" text-anchor="middle" fill="${pal.axis}" font-size="11" font-weight="600">${esc(runs[idx].date_label.slice(0, 5))}</text>`);
  }

  // 识别本视图最高分与阶段刷新新高（PB）节点
  const pbFlags = [];
  let runningBest = -1;
  for (let i = 0; i < runs.length; i++) {
    const sc = runs[i].final_rank;
    const isPb = i > 0 && sc > runningBest;
    if (sc > runningBest) runningBest = sc;
    pbFlags.push(isPb);
  }

  // 节点圆点
  const baseRad = runs.length > 60 ? 3.6 : 4.5;
  const dots = runs.map((r, i) => {
    const cx = xOf(i).toFixed(1);
    const cy = yOf(r.final_rank).toFixed(1);
    const isPeak = r.final_rank === maxScore;
    const isPb = pbFlags[i];
    const highlight = isPeak || isPb;
    const col = highlight ? pal.peakDot : pal.line;
    const stroke = highlight ? pal.peakDotStroke : pal.dotStroke;
    const rad = isPeak ? baseRad + 1.6 : isPb ? baseRad + 0.8 : baseRad;
    return `<circle class="chart-dot" data-idx="${i}" cx="${cx}" cy="${cy}" r="${rad}" fill="${col}" stroke="${stroke}" stroke-width="${highlight ? 1.8 : 1.6}" style="cursor:pointer" />`;
  }).join("");

  const gradId = pal.isDark ? "trendGradDark" : "trendGradLight";
  host.innerHTML = `
    <svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="xMidYMid meet">
      <defs>
        <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0%" stop-color="${pal.gradTop}" />
          <stop offset="100%" stop-color="${pal.gradBot}" />
        </linearGradient>
      </defs>
      ${gridSvg}
      ${avgRefSvg}
      <polygon points="${areaPts}" fill="url(#${gradId})" />
      <polyline points="${pts}" fill="none" stroke="${pal.line}" stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round" />
      ${xLabels.join("")}
      ${dots}
    </svg>
  `;

  const tip = $("trend-tooltip");
  const wrap = $("trend-chart-wrap");
  host.querySelectorAll(".chart-dot").forEach((dot) => {
    dot.addEventListener("mouseenter", (e) => {
      const idx = Number(dot.dataset.idx);
      const r = runs[idx];
      const isPeak = r.final_rank === maxScore;
      const isPb = pbFlags[idx];
      const tag = isPeak ? " · ★ 最高" : isPb ? " · ▲ 新高" : "";
      tip.innerHTML = `
        <div style="font-weight:800;margin-bottom:3px">${esc(r.main_name)} · <span style="color:${(isPeak || isPb) ? "var(--gold-text)" : "var(--accent)"}">${r.final_rank.toLocaleString()}</span><span style="color:var(--gold-text);font-size:11px">${tag}</span></div>
        <div style="color:var(--text-muted)">${esc(r.date_label)} · #${r.seq_no}</div>
        <div style="color:var(--text-muted);margin-top:2px">吻合 ${r.coach_match_pct.toFixed(0)}% · 均差 ${r.avg_turn_ev_loss.toFixed(1)} EV</div>
      `;
      tip.classList.remove("hidden");
      const rect = wrap.getBoundingClientRect();
      const left = Math.min(rect.width - 185, Math.max(8, e.clientX - rect.left + 12));
      const top = Math.max(8, e.clientY - rect.top - 64);
      tip.style.left = left + "px";
      tip.style.top = top + "px";
    });
    dot.addEventListener("mouseleave", () => tip.classList.add("hidden"));
    dot.addEventListener("click", () => {
      const r = runs[Number(dot.dataset.idx)];
      hooks.switchView?.("runs");
      hooks.selectRun?.(r.run_id);
    });
  });
}

export function renderCloudSyncPanel(statusData) {
  const panel = $("cloud-sync-panel");
  if (!panel) return;
  if (!state.online) {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  const st = statusData || state.cloudSync;
  if (!st || !st.config) return;
  const cfg = st.config;
  const badge = $("cloud-sync-summary-badge");
  const chk = $("cloud-sync-enabled");
  const uidBadge = $("cloud-sync-uid-badge");
  const verMeta = $("cloud-sync-ver-meta");
  const passInp = $("cloud-sync-passphrase");
  const epInp = $("cloud-sync-endpoint");
  const msgEl = $("cloud-sync-status-msg");

  if (chk) chk.checked = Boolean(cfg.enabled);
  if (uidBadge) {
    if (st.uid_detected) {
      uidBadge.className = "badge badge-green";
      uidBadge.textContent = `账号锚点 ${st.account_uid_hint || "已探测"}`;
    } else {
      uidBadge.className = "badge";
      uidBadge.textContent = "未检测到游戏账号目录";
    }
  }
  if (badge) {
    if (!cfg.enabled) {
      badge.textContent = "未开启 · 仅本机保存";
      badge.className = "cloud-sync-brief";
    } else if (cfg.last_sync_status === "error") {
      badge.textContent = "同步异常 · 点开查看";
      badge.className = "cloud-sync-brief is-warn";
    } else if (cfg.last_sync_version > 0) {
      badge.textContent = `已开启 · v${cfg.last_sync_version}`;
      badge.className = "cloud-sync-brief is-ok";
    } else {
      badge.textContent = cfg.passphrase_configured ? "已开启 · 待同步" : "已开启 · 请设口令";
      badge.className = "cloud-sync-brief is-ok";
    }
  }
  if (verMeta) {
    const parts = [];
    if (cfg.last_sync_version > 0) parts.push(`版本 v${cfg.last_sync_version}`);
    if (cfg.last_sync_at) parts.push(`最近同步 ${cfg.last_sync_at.replace("T", " ").replace("Z", " UTC")}`);
    verMeta.textContent = parts.join(" · ");
  }
  if (passInp && !passInp.value) {
    passInp.placeholder = cfg.passphrase_configured
      ? "已设置漫游口令（留空保持不变，输入新口令可更换）"
      : "输入或点右侧随机生成口令（例：北空-三分-8421）";
  }
  if (epInp && !epInp.value && cfg.endpoint) {
    epInp.placeholder = cfg.endpoint;
  }
  if (msgEl && !msgEl.dataset.sticky) {
    if (cfg.last_error) {
      msgEl.textContent = `上次异常：${cfg.last_error}`;
    } else if (cfg.enabled && cfg.passphrase_configured) {
      msgEl.textContent = "在另一台电脑填入相同口令即可自动同步。";
    } else {
      msgEl.textContent = "默认关闭，不产生任何网络请求。";
    }
  }
}
