import { state, hooks, STAT_LIST } from "./state.js";
import { $, esc, avatarHtml, computeRunRecords } from "./utils.js";
import { loadCoreData } from "./api.js";
import {
  syncCelebrationState,
  getPendingPosCelebration,
  getPendingCelebrationsForChar,
  consumePendingKeys,
  formatHandoffSummary,
  renderCelebrationStampHtml,
  burstCelebration,
  triggerStampPop,
  flashHoloElement,
  bindStampReplayButtons,
} from "./celebrations.js";

let _activeRosterDrawerNote = null;
let _rosterDrawerJustOpened = false;

export function renderOverview() {
  const ov = state.overview;
  if (!ov) return;
  hooks.renderOverviewLiveBanner?.(state.liveLast);
  const k = ov.kpi;
  const rec = computeRunRecords(ov);

  // 1. 4 张 KPI 卡片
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

  $("overview-kpis").innerHTML = `
    <div class="kpi-card">
      <div class="kpi-label">历史最高分</div>
      <div class="kpi-val kpi-val-gold">${k.best_rank ? k.best_rank.toLocaleString() : "—"}</div>
      <div class="kpi-foot"><span>累计归档 ${k.total_runs} 局</span>${bestHolderBadge}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">近 10 局均分</div>
      <div class="kpi-val">${k.avg_rank_recent10 ? Math.round(k.avg_rank_recent10).toLocaleString() : "—"}</div>
      <div class="kpi-foot"><span>全历史均分 ${k.avg_rank_all ? Math.round(k.avg_rank_all).toLocaleString() : "—"}</span></div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">5 位置底座均分</div>
      <div class="kpi-val">${avgPosBest ? avgPosBest.toLocaleString() : "—"}</div>
      <div class="kpi-foot"><span>托管均估 ~${avgPosAuto ? avgPosAuto.toLocaleString() : "—"}</span></div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">自备彩笔记</div>
      <div class="kpi-val kpi-val-purple">${k.rainbow_notes_count} <span style="font-size:14px;font-weight:600;font-style:normal;color:var(--text-muted)">(${k.rainbow_chars_count}人)</span></div>
      <div class="kpi-foot"><span>总笔记 ${k.own_notes_total} 自备 · ${k.borrowed_notes_total} 好友</span></div>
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
    const pendingPos = getPendingPosCelebration(p.pos);
    const cardCls = [!hasRank ? "is-empty" : isBest ? "is-best" : "", pendingPos ? "has-cel-pending" : ""].filter(Boolean).join(" ");
    const celBadge = pendingPos
      ? `<span class="cel-new-pill" title="${esc(pendingPos.throne_change && pendingPos.prev_char ? `接棒 ${pendingPos.prev_char} +${pendingPos.delta}` : `刷新纪录 +${pendingPos.delta}`)}">✦ 新纪录</span>`
      : "";
    return `
      <div class="pos-card ${cardCls}" data-run-id="${esc(p.best_run_id)}" data-pos="${esc(p.pos)}">
        <div class="pos-top">
          <span class="pos-code">${esc(p.pos)} · ${esc(p.pos_cn)}</span>
          ${celBadge}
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
        state.selectedRunId = rid;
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
  const updEl = $("overview-updated");
  if (updEl) updEl.textContent = `快照同步 ${ov.generated_at || ""}`;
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
  const rosterSummary = ov.roster_summary || null;
  const rosterActiveCount = Number((rosterSummary && rosterSummary.counts && rosterSummary.counts.active) || 0);
  const hasRosterPool = rosterActiveCount > 0;
  const titleEl = $("overview-bottom-title");
  const subEl = $("overview-bottom-sub");
  const bottomEl = $("overview-bottlenecks");
  const filterBarEl = $("roster-filter-bar");
  const drawerEl = $("roster-detail-drawer");

  syncAssetAttentionDots(sync);
  renderRosterToolbar(rosterSummary);
  renderRosterLiveScanBar();

  let wallMode = state.rosterWallMode || "auto";
  if (wallMode === "auto") {
    wallMode = (rosterSummary && (rosterSummary.has_authoritative_sweep || hasRosterPool)) ? "roster_best" : "history";
  }
  if (!hasRosterPool && (wallMode === "roster_best" || wallMode === "roster_all")) {
    wallMode = "history";
  }

  if (wallMode === "roster_best" || wallMode === "roster_all") {
    renderRosterWall(rosterSummary, wallMode, { titleEl, subEl, bottomEl, filterBarEl, drawerEl });
    return;
  }

  if (filterBarEl) filterBarEl.classList.add("hidden");
  if (drawerEl) drawerEl.classList.add("hidden");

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
    if (subEl) subEl.textContent = "";

    bottomEl.className = "goal-grid";
    bottomEl.innerHTML = charRecords.map((c) => {
      const is10k = c.best_rank >= 10000;
      const pct = k.best_rank > 0 ? Math.min(100, Math.round((c.best_rank / k.best_rank) * 100)) : 0;
      const pendingList = getPendingCelebrationsForChar(c.char_id, c.pos ? [c.pos] : []);
      const hasNew = pendingList.length > 0;
      const newBadge = hasNew
        ? `<span class="cel-new-pill cel-new-pill-sm" title="点开查看新突破">✦ 新突破</span>`
        : "";
      return `
        <div class="goal-card ${hasNew ? "has-cel-pending" : ""}" data-cid="${c.char_id || ""}">
          <div class="goal-head">
            ${avatarHtml(c.head, c.name)}
            <div style="min-width:0;flex:1">
              <div class="goal-title">
                <span>${esc(c.name)}</span>
                ${c.pos ? `<span class="badge badge-blue">${esc(c.pos)}</span>` : ""}
                ${c.has_rainbow_note ? '<span class="badge badge-note-rainbow">彩笔记</span>' : ""}
                ${newBadge}
              </div>
              <div class="goal-meta">均分 ${c.avg_rank ? c.avg_rank.toLocaleString() : "—"} · 累计 ${c.run_count} 局</div>
            </div>
          </div>
          <div class="goal-progress-row">
            <span class="num">最高 <strong style="color:${is10k ? "var(--gold-deep, var(--gold))" : "inherit"}">${c.best_rank ? c.best_rank.toLocaleString() : "—"}</strong></span>
          </div>
          <div class="pos-bar"><div class="pos-bar-fill" style="width:${pct}%;background:${is10k ? "var(--mint)" : "var(--accent)"}"></div></div>
        </div>
      `;
    }).join("");

    document.querySelectorAll(".goal-card[data-cid]").forEach((el) => {
      el.addEventListener("click", () => {
        const cid = Number(el.dataset.cid);
        if (cid) {
          hooks.openPlannerForChar?.(cid, { manual: true, scrollTop: true });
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
      navBtn.title = anyDirty
        ? (attn.summary ? `检测到资产变动：${attn.summary}（进入后可一键跟拍对齐）` : "检测到笔记或器材库存变动（进入后可一键跟拍对齐）")
        : "";
    }
  }
  const ownDot = $("sub-dot-own");
  if (ownDot) {
    ownDot.classList.toggle("hidden", !notesDirty);
    const ownBtn = ownDot.closest(".seg-btn");
    if (ownBtn) {
      const nReasons = Array.isArray(attn.notes_reasons) && attn.notes_reasons.length ? attn.notes_reasons.slice(0, 3).join("、") : "";
      ownBtn.title = notesDirty
        ? (attn.notes_hint || (nReasons ? `检测到近期${nReasons}，点此进入后可「跟拍对齐」同步最新自备笔记` : "检测到自备笔记变动，点此进入后可「跟拍对齐」同步最新库存"))
        : "";
    }
  }
  const eqDot = $("sub-dot-equips");
  if (eqDot) {
    eqDot.classList.toggle("hidden", !equipsDirty);
    const eqBtn = eqDot.closest(".seg-btn");
    if (eqBtn) {
      const eList = (Array.isArray(attn.equips_reasons) && attn.equips_reasons.length)
        ? attn.equips_reasons
        : ((sync && sync.equip_freshness && Array.isArray(sync.equip_freshness.dirty_reasons)) ? sync.equip_freshness.dirty_reasons : []);
      const eReasons = eList.length ? eList.slice(0, 3).join("、") : "";
      eqBtn.title = equipsDirty
        ? (attn.equips_hint || (eReasons ? `检测到近期${eReasons}，点此进入后可「跟拍对齐」或手动补录核对` : ((sync && sync.equip_freshness && sync.equip_freshness.hint) || "检测到器材库存变动，点此进入后可「跟拍对齐」或手动补录核对")))
        : "";
    }
  }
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
      state.selectedRunId = r.run_id;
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

/* ============================================================================
 * 现存注册球员墙、跟拍控制栏与全盒筛选（事实展示，简洁克制）
 * ========================================================================== */

const ROSTER_POS_CN = { PG: "控卫", SG: "分卫", SF: "小前", PF: "大前", C: "中锋" };
const ROSTER_SOURCE_LABEL = {
  battle_replay: "战报真值",
  manual_run: "育成日志",
  visual_detail: "详情补全",
  list_only: "列表跟拍",
};

function rosterTierBadgeClass(tier) {
  const t = String(tier || "").toUpperCase();
  if (t === "SSS") return "badge-roster-sss";
  if (t === "SS+") return "badge-roster-ssp";
  if (t === "SS") return "badge-roster-ss";
  if (t === "S+") return "badge-roster-sp";
  return "badge-blue";
}

function renderPosSuitBadges(card) {
  const positions = Array.isArray(card.positions) ? card.positions : [];
  const suit = (card.pos_suit && typeof card.pos_suit === "object") ? card.pos_suit : {};
  if (!positions.length) return "";
  const SUIT_NAME = { rainbow: "彩位", gold: "金位", purple: "紫位", gray: "灰位" };
  return positions.map((p) => {
    const lv = String(suit[p] || "");
    const cls = lv === "rainbow"
      ? "badge-pos-rainbow"
      : (lv === "gold" ? "badge-pos-gold" : (lv === "purple" ? "badge-pos-purple" : "badge-pos-gray"));
    const lbl = ROSTER_POS_CN[p] || p;
    const suitTxt = SUIT_NAME[lv] ? ` · ${SUIT_NAME[lv]}` : "";
    return `<span class="badge ${cls}" title="${esc(p)} 适性${esc(suitTxt)}">${esc(lbl)}</span>`;
  }).join("");
}

function renderRosterToolbar(summary) {
  const ctrlEl = $("overview-roster-controls");
  if (!ctrlEl) return;

  const hasRoster = Boolean(summary && summary.counts && summary.counts.active > 0);
  const cfg = (summary && summary.config) || { cutoff_tier: "SS", min_score: 8500 };
  const dirty = Boolean(summary && summary.dirty);
  const dirtyTips = ((summary && summary.dirty_reasons) || []).map((r) => r.reason).filter(Boolean).join(" / ");
  const isScanning = Boolean(state.rosterLiveScan && state.rosterLiveScan.active);

  let curMode = state.rosterWallMode || "auto";
  if (curMode === "auto") {
    curMode = hasRoster ? "roster_best" : "history";
  }

  const segHtml = hasRoster ? `
    <div class="seg" id="roster-wall-mode-seg">
      <button type="button" class="seg-btn ${curMode === "roster_best" ? "active" : ""}" data-rmode="roster_best">现存主力</button>
      <button type="button" class="seg-btn ${curMode === "roster_all" ? "active" : ""}" data-rmode="roster_all">现存全盒 (${summary.counts.active})</button>
      <button type="button" class="seg-btn ${curMode === "history" ? "active" : ""}" data-rmode="history">历史战绩</button>
    </div>
  ` : "";

  const dirtyHtml = dirty
    ? `<span class="badge badge-warn" title="${esc(dirtyTips || "球员库发生变动")}">有新变动</span>`
    : "";

  const tierSelectHtml = state.online ? `
    <select id="roster-cutoff-select" class="ctrl-select" title="跟拍收录与详情自动补全的最低段位（仅保留该段位及以上）">
      ${["SSS", "SS+", "SS", "S+", "S"].map((t) =>
        `<option value="${t}" ${cfg.cutoff_tier === t ? "selected" : ""}>≥ ${t}</option>`
      ).join("")}
    </select>
  ` : "";

  const scanBtnHtml = state.online ? `
    <button type="button" class="action-btn ${isScanning ? "action-btn-danger" : "action-btn-primary"}" id="btn-roster-live-scan">
      ${isScanning ? "⏹ 停止并入库" : "📷 跟拍注册球员"}
    </button>
  ` : "";

  ctrlEl.innerHTML = `
    ${dirtyHtml}
    ${segHtml}
    ${tierSelectHtml}
    ${scanBtnHtml}
  `;

  ctrlEl.querySelectorAll("[data-rmode]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.rosterWallMode = btn.dataset.rmode || "roster_best";
      state.rosterSelectedKey = "";
      renderOverview();
    });
  });

  const selEl = $("roster-cutoff-select");
  if (selEl) {
    selEl.addEventListener("change", () => updateRosterCutoffTier(selEl.value));
  }

  const scanBtn = $("btn-roster-live-scan");
  if (scanBtn) {
    scanBtn.addEventListener("click", () => toggleRosterLiveScan());
  }
}

async function updateRosterCutoffTier(tier) {
  if (!state.online) return;
  try {
    const resp = await fetch("/api/roster/config", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cutoff_tier: tier, detail_filter_tier: tier }),
    });
    const data = await resp.json();
    if (data && data.ok && state.overview) {
      state.overview.roster_summary = data.roster_summary;
      renderOverview();
    }
  } catch (err) {
    console.warn("updateRosterCutoffTier failed:", err);
  }
}

function renderRosterLiveScanBar() {
  const bar = $("roster-live-scan-bar");
  if (!bar) return;
  const ls = state.rosterLiveScan;
  const d = ls && ls.data;
  if (!ls || (!ls.active && !(d && (d.committed || d.message || d.last_error)))) {
    bar.classList.add("hidden");
    bar.innerHTML = "";
    return;
  }

  const active = Boolean(ls.active);
  const committing = Boolean(active && d && (d.finalizing || d.phase_state === "committing"));
  const cnt = Number((d && d.card_count) || 0);
  const inTeam = Number((d && d.in_team_count) || 0);
  const tier = (d && d.cutoff_tier) || "SS";
  const minSc = Number((d && d.min_score) || 8500);
  const defaultActiveMsg = (d && d.phase_state === "waiting")
    ? `请切回游戏打开「注册球员」，慢滑至低于 ${tier}(${minSc}) 自动停`
    : `已开启跟拍，慢滑至低于 ${tier}(${minSc}) 自动停`;
  const msg = (d && (d.last_error || d.message)) || (active ? defaultActiveMsg : (d && d.committed ? "跟拍已完成入库" : "本次跟拍已停止"));
  const commitRes = d && d.commit_result;
  const doneDetail = (!active && commitRes && commitRes.ok)
    ? ` · 新增 ${commitRes.added || 0} / 更新 ${commitRes.updated || 0}${commitRes.archived ? ` / 清理旧卡 ${commitRes.archived}` : ""}`
    : "";
  const badgeCls = active ? "badge-blue" : (d && d.committed ? "badge-green" : "badge-warn");
  const badgeTxt = committing ? "入库中" : (active ? "跟拍中" : (d && d.committed ? "已入库" : "已停止"));

  bar.className = `roster-scan-bar ${active ? "is-active" : "is-done"}`;
  bar.innerHTML = `
    <div class="roster-scan-bar-main">
      <span class="badge ${badgeCls}">${badgeTxt}</span>
      <span class="num">已收 <strong>${cnt}</strong> 张（编队 ${inTeam}）</span>
      <span class="panel-sub">${esc(msg)}${esc(doneDetail)}</span>
    </div>
    ${!active ? '<button type="button" class="mini-btn" id="btn-roster-bar-close">收起</button>' : ""}
  `;
  const closeBtn = $("btn-roster-bar-close");
  if (closeBtn) {
    closeBtn.addEventListener("click", () => {
      state.rosterLiveScan.data = null;
      renderRosterLiveScanBar();
    });
  }
}

function _applyCompletedRosterScanData(data) {
  if (data && data.roster_summary && state.overview) {
    state.overview.roster_summary = data.roster_summary;
    syncCelebrationState(state.overview, state.box);
    const activeCnt = Number((data.roster_summary.counts && data.roster_summary.counts.active) || 0);
    if (data.committed && activeCnt > 0 && (!state.rosterWallMode || state.rosterWallMode === "auto" || state.rosterWallMode === "history")) {
      state.rosterWallMode = "roster_best";
    }
  }
}

async function toggleRosterLiveScan() {
  if (!state.online) return;
  const ls = state.rosterLiveScan;
  if (ls.active) {
    stopRosterPollTimer();
    try {
      const resp = await fetch("/api/roster/live-scan/stop", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ commit: true }),
      });
      const data = await resp.json();
      ls.active = false;
      ls.data = data;
      _applyCompletedRosterScanData(data);
      renderOverview();
      if (data && (data.committed || !data.roster_summary)) {
        await loadCoreData();
      }
    } catch (err) {
      console.warn("stop roster live scan failed:", err);
    }
    return;
  }

  const sel = $("roster-cutoff-select");
  const tier = sel ? sel.value : "SS";
  try {
    const resp = await fetch("/api/roster/live-scan/start", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ cutoff_tier: tier, interval_sec: 0.15 }),
    });
    const data = await resp.json();
    if (!data || !data.ok) {
      ls.active = false;
      ls.data = { message: (data && data.error) || "启动跟拍失败", committed: false };
      renderRosterLiveScanBar();
      return;
    }
    ls.active = Boolean(data.active);
    ls.data = data;
    renderOverview();
    if (ls.active) {
      startRosterPollTimer();
    }
  } catch (err) {
    console.warn("start roster live scan failed:", err);
  }
}

let _rosterPollInFlight = false;

export function stopRosterPollTimer() {
  if (state.rosterLiveScan && state.rosterLiveScan.timer) {
    clearInterval(state.rosterLiveScan.timer);
    state.rosterLiveScan.timer = null;
  }
}

export async function pollRosterLiveScan() {
  if (!state.online || _rosterPollInFlight) return;
  _rosterPollInFlight = true;
  try {
    const resp = await fetch("/api/roster/live-scan/status", { cache: "no-store" });
    const data = await resp.json();
    state.rosterLiveScan.data = data;
    if (!data || !data.active) {
      state.rosterLiveScan.active = false;
      stopRosterPollTimer();
      _applyCompletedRosterScanData(data);
      renderOverview();
      if (data && (data.committed || !data.roster_summary)) {
        await loadCoreData();
      }
    } else {
      state.rosterLiveScan.active = true;
      renderRosterLiveScanBar();
    }
  } catch (_) {
    // 网络暂抖不打断轮询
  } finally {
    _rosterPollInFlight = false;
  }
}

export function startRosterPollTimer() {
  stopRosterPollTimer();
  state.rosterLiveScan.timer = setInterval(pollRosterLiveScan, 450);
}

export async function refreshRosterSummarySilently() {
  if (!state.online || !state.overview) return;
  if (state.rosterLiveScan && state.rosterLiveScan.active) {
    await pollRosterLiveScan();
    return;
  }
  try {
    const resp = await fetch("/api/roster", { cache: "no-store" });
    if (!resp.ok) return;
    const data = await resp.json();
    if (!data || !data.ok) return;
    const prevTs = String((state.overview.roster_summary && state.overview.roster_summary.updated_at) || "");
    const prevCnt = Number((state.overview.roster_summary && state.overview.roster_summary.counts && state.overview.roster_summary.counts.active) || 0);
    const nextTs = String(data.updated_at || "");
    const nextCnt = Number((data.counts && data.counts.active) || 0);
    if (nextTs !== prevTs || nextCnt !== prevCnt) {
      state.overview.roster_summary = data;
      syncCelebrationState(state.overview, state.box);
      if (state.view === "overview") {
        renderOverview();
      }
    }
  } catch (_) {}
}

const ROSTER_ARCHIVE_REASON_LABEL = {
  manual_decomposed: "已手动移出",
  edu_end_decomposed: "结算分解撤回",
  not_seen_in_authoritative_sweep: "全扫核销",
};

let _rosterLastArchivedUndo = null;
let _rosterUndoTimer = null;

function _setRosterUndoNotice(card) {
  if (_rosterUndoTimer) {
    clearTimeout(_rosterUndoTimer);
    _rosterUndoTimer = null;
  }
  if (!card) {
    _rosterLastArchivedUndo = null;
    return;
  }
  _rosterLastArchivedUndo = {
    card_key: card.card_key,
    actor_name: card.actor_name || `#${card.actor_id || ""}`,
    score: Number(card.score || 0),
  };
  _rosterUndoTimer = setTimeout(() => {
    _rosterLastArchivedUndo = null;
    _rosterUndoTimer = null;
    if (state.view === "overview") {
      renderOverview();
    }
  }, 10000);
}

async function archiveRosterCardByKey(card, { reason = "manual_decomposed" } = {}) {
  if (!state.online || !card || !card.card_key) return;
  if (card.in_team) {
    const okConfirm = window.confirm(
      `「${card.actor_name || "?"} ${card.score || 0}」当前标记为编队中，确认移出球员库吗？（移出后仍可在全盒「已归档」中随时还原）`
    );
    if (!okConfirm) return;
  }
  try {
    const resp = await fetch("/api/roster/archive", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ card_key: card.card_key, reason }),
    });
    const data = await resp.json();
    if (!data || !data.ok) {
      window.alert((data && data.error) || "移出球员库失败");
      return;
    }
    if (data.roster_summary && state.overview) {
      state.overview.roster_summary = data.roster_summary;
      syncCelebrationState(state.overview, state.box);
    }
    if (state.rosterSelectedKey === card.card_key) {
      state.rosterSelectedKey = "";
      _activeRosterDrawerNote = null;
    }
    _setRosterUndoNotice(card);
    renderOverview();
  } catch (err) {
    console.warn("archive roster card failed:", err);
  }
}

async function restoreRosterCardByKey(cardKey) {
  if (!state.online || !cardKey) return;
  try {
    const resp = await fetch("/api/roster/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ card_key: cardKey }),
    });
    const data = await resp.json();
    if (!data || !data.ok) {
      window.alert((data && data.error) || "还原球员失败");
      return;
    }
    if (data.roster_summary && state.overview) {
      state.overview.roster_summary = data.roster_summary;
      syncCelebrationState(state.overview, state.box);
    }
    _setRosterUndoNotice(null);
    if (state.rosterSelectedKey === cardKey) {
      state.rosterSelectedKey = "";
    }
    renderOverview();
  } catch (err) {
    console.warn("restore roster card failed:", err);
  }
}

function renderRosterWall(summary, mode, els) {
  const { titleEl, subEl, bottomEl, filterBarEl, drawerEl } = els;
  const counts = (summary && summary.counts) || {};
  const allCards = (summary && summary.cards) || [];
  const archivedCards = (summary && summary.archived_cards) || [];
  const bestCards = (summary && summary.by_char_best) || [];
  const isAll = mode === "roster_all";
  const isArchivedView = isAll && state.rosterFilterStatus === "archived";

  if (titleEl) {
    titleEl.textContent = isAll ? (isArchivedView ? "已归档 / 已分解球员" : "现存注册球员全盒") : "现存主力球员墙";
  }
  if (subEl) {
    const sweepLabel = summary.authoritative_sweep_ts
      ? `核销于 ${String(summary.authoritative_sweep_ts).replace("T", " ").slice(5, 16)}`
      : "增量收录";
    const archTxt = Number(counts.archived || archivedCards.length) > 0
      ? ` · 已归档 ${counts.archived || archivedCards.length}`
      : "";
    subEl.textContent = `${counts.unique_chars || bestCards.length} 角色 · ${counts.active || allCards.length} 张现存 · ${counts.full || 0} 张含完整面板与技能${archTxt} · ${sweepLabel}`;
  }

  // 全盒筛选条
  if (filterBarEl) {
    if (!isAll) {
      if (_rosterLastArchivedUndo) {
        filterBarEl.classList.remove("hidden");
        filterBarEl.innerHTML = `
          <div class="roster-undo-bar">
            <span>已将 <strong>${esc(_rosterLastArchivedUndo.actor_name)} ${Number(_rosterLastArchivedUndo.score || 0).toLocaleString()}</strong> 移入归档</span>
            <button type="button" class="mini-btn" id="btn-roster-undo-archive">撤销移出</button>
          </div>
        `;
        const undoBtn = $("btn-roster-undo-archive");
        if (undoBtn) {
          undoBtn.addEventListener("click", () => restoreRosterCardByKey(_rosterLastArchivedUndo.card_key));
        }
      } else {
        filterBarEl.classList.add("hidden");
        filterBarEl.innerHTML = "";
      }
    } else {
      filterBarEl.classList.remove("hidden");
      const posOpts = ["ALL", "PG", "SG", "SF", "PF", "C"];
      const styleOpts = ["ALL", "全能", "技巧", "速度", "力量", "球商"];
      const archCnt = Number(counts.archived || archivedCards.length || 0);
      const statusOpts = [
        { v: "ALL", t: "全部状态" },
        { v: "in_team", t: "编队中" },
        { v: "full", t: "完整面板" },
        { v: "needs_detail", t: "待补详情" },
      ];
      if (archCnt > 0 || state.rosterFilterStatus === "archived") {
        statusOpts.push({ v: "archived", t: `已归档 (${archCnt})` });
      }
      const undoHtml = _rosterLastArchivedUndo ? `
        <div class="roster-undo-bar">
          <span>已将 <strong>${esc(_rosterLastArchivedUndo.actor_name)} ${Number(_rosterLastArchivedUndo.score || 0).toLocaleString()}</strong> 移入归档</span>
          <button type="button" class="mini-btn" id="btn-roster-undo-archive">撤销移出</button>
        </div>
      ` : "";
      filterBarEl.innerHTML = `
        <div class="roster-filter-group">
          ${posOpts.map((p) => `<button type="button" class="mini-btn ${state.rosterFilterPos === p ? "active" : ""}" data-rfpos="${p}">${p === "ALL" ? "全位置" : (ROSTER_POS_CN[p] || p)}</button>`).join("")}
        </div>
        <div class="roster-filter-group">
          ${styleOpts.map((s) => `<button type="button" class="mini-btn ${state.rosterFilterStyle === s ? "active" : ""}" data-rfstyle="${s}">${s === "ALL" ? "全流派" : s}</button>`).join("")}
        </div>
        <select id="roster-status-filter" class="ctrl-select">
          ${statusOpts.map((o) => `<option value="${o.v}" ${state.rosterFilterStatus === o.v ? "selected" : ""}>${o.t}</option>`).join("")}
        </select>
        <input type="text" id="roster-kw-filter" class="ctrl-input" placeholder="搜角色名…" value="${esc(state.rosterFilterKw || "")}" />
        ${undoHtml}
      `;
      filterBarEl.querySelectorAll("[data-rfpos]").forEach((b) => {
        b.addEventListener("click", () => {
          state.rosterFilterPos = b.dataset.rfpos || "ALL";
          renderOverview();
        });
      });
      filterBarEl.querySelectorAll("[data-rfstyle]").forEach((b) => {
        b.addEventListener("click", () => {
          state.rosterFilterStyle = b.dataset.rfstyle || "ALL";
          renderOverview();
        });
      });
      const stSel = $("roster-status-filter");
      if (stSel) {
        stSel.addEventListener("change", () => {
          state.rosterFilterStatus = stSel.value || "ALL";
          state.rosterSelectedKey = "";
          renderOverview();
        });
      }
      const kwInp = $("roster-kw-filter");
      if (kwInp) {
        kwInp.addEventListener("input", () => {
          state.rosterFilterKw = kwInp.value || "";
          renderOverview();
        });
      }
      const undoBtn = $("btn-roster-undo-archive");
      if (undoBtn && _rosterLastArchivedUndo) {
        undoBtn.addEventListener("click", () => restoreRosterCardByKey(_rosterLastArchivedUndo.card_key));
      }
    }
  }

  let list = isAll ? (isArchivedView ? archivedCards.slice() : allCards.slice()) : bestCards.slice();
  if (isAll) {
    if (state.rosterFilterPos && state.rosterFilterPos !== "ALL") {
      list = list.filter((c) => (c.positions || []).includes(state.rosterFilterPos));
    }
    if (state.rosterFilterStyle && state.rosterFilterStyle !== "ALL") {
      list = list.filter((c) => c.style === state.rosterFilterStyle);
    }
    if (!isArchivedView) {
      if (state.rosterFilterStatus === "in_team") {
        list = list.filter((c) => Boolean(c.in_team));
      } else if (state.rosterFilterStatus === "full") {
        list = list.filter((c) => c.completeness === "full");
      } else if (state.rosterFilterStatus === "needs_detail") {
        list = list.filter((c) => c.completeness !== "full");
      }
    }
    const kw = String(state.rosterFilterKw || "").trim().toLowerCase();
    if (kw) {
      list = list.filter((c) => String(c.actor_name || "").toLowerCase().includes(kw));
    }
  }

  const maxScore = list.length ? Math.max(...list.map((c) => Number(c.score || 0)), 10000) : 10000;

  bottomEl.className = "goal-grid";
  if (!list.length) {
    bottomEl.innerHTML = `<div class="panel-sub" style="padding:18px 4px">${isArchivedView ? "暂无已归档球员。" : "当前筛选条件下暂无匹配球员。"}</div>`;
  } else {
    bottomEl.innerHTML = list.map((c) => {
      const score = Number(c.score || 0);
      const is10k = score >= 10000;
      const pct = maxScore > 0 ? Math.min(100, Math.round((score / maxScore) * 100)) : 0;
      const skCnt = (c.skill_ids || []).length;
      const isSelected = state.rosterSelectedKey && state.rosterSelectedKey === c.card_key;
      const isArchCard = Boolean(c.archived || isArchivedView);
      const copyHtml = (!isAll && Number(c.copy_count || 1) > 1)
        ? `<span class="badge" title="现存同角色卡数">×${c.copy_count}</span>`
        : "";
      const teamHtml = (!isArchCard && c.in_team) ? '<span class="badge badge-roster-team">编队中</span>' : "";
      const archTagHtml = isArchCard
        ? `<span class="badge">${esc(ROSTER_ARCHIVE_REASON_LABEL[c.archive_reason] || "已归档")}</span>`
        : "";
      const pendingList = isArchCard ? [] : getPendingCelebrationsForChar(c.actor_id, c.positions || []);
      const hasNewCel = !isArchCard && pendingList.length > 0 && (!isAll || !c.card_key || pendingList.some((x) => !x.item.card_key || x.item.card_key === c.card_key));
      const newCelBadge = hasNewCel
        ? `<span class="cel-new-pill cel-new-pill-sm" title="点击展开庆祝本次突破">✦ 新突破</span>`
        : "";
      const footMeta = isArchCard
        ? `<span>${c.archived_at ? String(c.archived_at).replace("T", " ").slice(5, 16) : "已归档"}</span>`
        : (c.completeness === "full"
          ? `<span>${skCnt} 技能 · ${esc(ROSTER_SOURCE_LABEL[c.data_source] || "完整")}</span>`
          : `<span class="roster-need-detail">点开游戏详情自动补全</span>`);
      const quickRestoreHtml = (isArchCard && state.online)
        ? `<button type="button" class="mini-btn roster-card-restore-btn" data-restore-key="${esc(c.card_key)}" title="还原回现存球员库">还原</button>`
        : "";

      return `
        <div class="goal-card roster-card ${isSelected ? "is-selected" : ""} ${hasNewCel ? "has-cel-pending" : ""} ${isArchCard ? "is-archived" : ""}" data-rkey="${esc(c.card_key)}" data-cid="${c.actor_id || ""}">
          <div class="goal-head">
            ${avatarHtml(c.head, c.actor_name)}
            <div style="min-width:0;flex:1">
              <div class="goal-title">
                <span>${esc(c.actor_name || `#${c.actor_id}`)}</span>
                <span class="badge ${rosterTierBadgeClass(c.tier)}">${esc(c.tier || "")}</span>
                ${copyHtml}
                ${teamHtml}
                ${archTagHtml}
                ${newCelBadge}
              </div>
              <div class="goal-meta roster-meta-pills">
                ${renderPosSuitBadges(c)}
                ${c.style ? `<span class="badge">${esc(c.style)}</span>` : ""}
              </div>
            </div>
            ${quickRestoreHtml}
          </div>
          <div class="goal-progress-row">
            <span class="num"><strong style="color:${is10k ? "var(--gold-deep, var(--gold))" : "inherit"}">${score ? score.toLocaleString() : "—"}</strong></span>
            <span class="panel-sub">${footMeta}</span>
          </div>
          <div class="pos-bar"><div class="pos-bar-fill" style="width:${pct}%;background:${isArchCard ? "var(--text-muted)" : (is10k ? "var(--mint)" : "var(--accent)")}"></div></div>
        </div>
      `;
    }).join("");

    bottomEl.querySelectorAll(".roster-card-restore-btn[data-restore-key]").forEach((btn) => {
      btn.addEventListener("click", (ev) => {
        ev.stopPropagation();
        const rkey = btn.dataset.restoreKey || "";
        if (rkey) restoreRosterCardByKey(rkey);
      });
    });

    bottomEl.querySelectorAll(".roster-card[data-rkey]").forEach((el) => {
      el.addEventListener("click", () => {
        const key = el.dataset.rkey || "";
        const opening = state.rosterSelectedKey !== key;
        state.rosterSelectedKey = opening ? key : "";
        _rosterDrawerJustOpened = opening;
        if (!opening) {
          _activeRosterDrawerNote = null;
        }
        renderOverview();
      });
    });
  }

  renderRosterDetailDrawer(drawerEl, list, allCards, archivedCards);
}

function renderRosterDetailDrawer(drawerEl, visibleList, allCards, archivedCards = []) {
  if (!drawerEl) return;
  const key = state.rosterSelectedKey;
  if (!key) {
    drawerEl.classList.add("hidden");
    drawerEl.innerHTML = "";
    return;
  }
  const card = visibleList.find((c) => c.card_key === key)
    || allCards.find((c) => c.card_key === key)
    || archivedCards.find((c) => c.card_key === key);
  if (!card) {
    drawerEl.classList.add("hidden");
    drawerEl.innerHTML = "";
    return;
  }
  const isArchivedCard = Boolean(card.archived);

  const rawStats = (card.stats_6d && Object.keys(card.stats_6d).length === 6) ? card.stats_6d : null;
  const battleStats = (card.battle_stats_6d && Object.keys(card.battle_stats_6d).length === 6) ? card.battle_stats_6d : null;
  const showStats = rawStats || battleStats;
  const statsTag = rawStats
    ? (card.stats_source === "manual_run" ? "裸卡六维 · 育成日志" : "裸卡六维 · 详情补全")
    : (battleStats ? "实战六维 · 战报进场加成后" : "待点开游戏详情页补全六维");

  const statsHtml = showStats ? `
    <div class="roster-drawer-stats">
      ${STAT_LIST.map((st) => `
        <div class="roster-stat-cell">
          <span class="roster-stat-lbl">${esc(st.name)}</span>
          <span class="roster-stat-val num">${Number(showStats[st.id] || 0).toLocaleString()}</span>
        </div>
      `).join("")}
    </div>
  ` : `<p class="panel-sub">在游戏中点开该球员详情页（已开启自动监听）即可自动补齐裸卡六维与技能。</p>`;

  const skillNames = card.skill_names || [];
  const unverified = (card.unverified_skills || []).map((u) => u.raw_text || "").filter(Boolean);
  const skillsHtml = (skillNames.length || unverified.length) ? `
    <div class="roster-drawer-skills">
      ${skillNames.map((n, idx) => {
        const sid = (card.skill_ids || [])[idx] || 0;
        const cls = sid >= 1000000 && sid < 2000000
          ? "badge-note-rainbow"
          : (sid >= 2000000 ? "badge-green" : "badge-blue");
        return `<span class="badge ${cls}">${esc(n)}</span>`;
      }).join("")}
      ${unverified.map((u) => `<span class="badge">${esc(u)}（待核验）</span>`).join("")}
    </div>
  ` : `<p class="panel-sub">暂无技能记录</p>`;

  // 检测该角色是否有刚突破尚未庆祝的纪录，点开抽屉即触发专属庆祝！（已归档卡不触发突破章）
  const pendingItems = isArchivedCard ? [] : getPendingCelebrationsForChar(card.actor_id, card.positions || []);
  let freshEvent = null;
  if (pendingItems.length > 0) {
    const posEv = pendingItems.find((x) => x.item && x.item.kind === "pos_record");
    const charEv = pendingItems.find((x) => x.item && x.item.kind === "char_pb");
    const rainEv = pendingItems.find((x) => x.item && x.item.kind === "char_first_rainbow");
    const primary = (posEv || charEv || rainEv).item;
    let label = "突破新高";
    let sub = "";
    let theme = "gold";
    let palette = "gold";
    let handoffLine = "";
    if (primary.kind === "pos_record") {
      label = primary.throne_change ? `${primary.pos} 新王登顶` : `${primary.pos} 新纪录`;
      sub = primary.delta > 0 ? `+${primary.delta}` : "";
      handoffLine = formatHandoffSummary(Object.assign({ scope: "pos" }, primary));
    } else if (primary.kind === "char_pb") {
      label = primary.crossed_10k ? "首次破万" : (primary.tier_up ? primary.tier_up : "个人新高");
      sub = primary.delta > 0 ? `+${primary.delta}` : "";
      handoffLine = formatHandoffSummary(Object.assign({ scope: "char" }, primary));
    } else if (primary.kind === "char_first_rainbow") {
      label = "首获 7 阶彩笔记";
      sub = primary.score ? `${primary.score} 分` : "";
      theme = "rainbow";
      palette = "rainbow";
    }
    freshEvent = {
      card_key: card.card_key,
      label,
      sub,
      theme,
      palette,
      handoffLine,
      isRainbow: primary.kind === "char_first_rainbow",
      keys: pendingItems.map((x) => x.key),
    };
    _activeRosterDrawerNote = freshEvent;
    consumePendingKeys(freshEvent.keys);
    // 同步消掉刚点中卡片上的未读角标
    const openedCard = document.querySelector(`.roster-card[data-rkey="${CSS.escape(card.card_key)}"]`);
    if (openedCard) {
      openedCard.classList.remove("has-cel-pending");
      openedCard.querySelectorAll(".cel-new-pill").forEach((n) => n.remove());
    }
  } else if (_activeRosterDrawerNote && _activeRosterDrawerNote.card_key !== card.card_key) {
    _activeRosterDrawerNote = null;
  }

  // 若无未读，判断该卡本身是否是全队/位置领跑者，给一枚安静可点击回味的纪念章
  const positions = (state.overview && state.overview.positions) || [];
  const heldPos = positions.find((p) => p && p.best_char && p.best_char === card.actor_name && Number(p.best_rank || 0) > 0);
  const topCardScore = allCards.reduce((m, c) => Math.max(m, Number(c.score || 0)), 0);
  const isRosterTop = !isArchivedCard && topCardScore > 0 && Number(card.score || 0) === topCardScore;

  let stampHtml = "";
  let handoffHtml = "";
  const activeNote = (!isArchivedCard && _activeRosterDrawerNote && _activeRosterDrawerNote.card_key === card.card_key)
    ? _activeRosterDrawerNote
    : null;
  if (isArchivedCard) {
    stampHtml = `<span class="badge">${esc(ROSTER_ARCHIVE_REASON_LABEL[card.archive_reason] || "已归档")}</span>`;
  } else if (activeNote) {
    stampHtml = renderCelebrationStampHtml({
      label: activeNote.label,
      sub: activeNote.sub,
      theme: activeNote.theme,
      palette: activeNote.palette,
      isFresh: Boolean(freshEvent),
    });
    if (activeNote.handoffLine) {
      handoffHtml = `<div class="celebration-handoff-bar"><span class="celebration-handoff-dot" aria-hidden="true">✦</span><span>${esc(activeNote.handoffLine)}</span></div>`;
    }
  } else if (isRosterTop) {
    stampHtml = renderCelebrationStampHtml({
      label: "现存全盒第一",
      theme: "gold",
      palette: "gold",
    });
  } else if (heldPos) {
    stampHtml = renderCelebrationStampHtml({
      label: `${heldPos.pos} 纪录保持`,
      theme: "gold",
      palette: "gold",
    });
  } else if (Number(card.score || 0) >= 11500) {
    stampHtml = renderCelebrationStampHtml({
      label: "SSS 殿堂卡",
      theme: "rainbow",
      palette: "rainbow",
    });
  }

  drawerEl.classList.remove("hidden");
  drawerEl.innerHTML = `
    <div class="roster-drawer-head">
      <div class="roster-drawer-title">
        ${avatarHtml(card.head, card.actor_name)}
        <strong>${esc(card.actor_name)}</strong>
        <span class="badge ${rosterTierBadgeClass(card.tier)}">${esc(card.tier)} ${Number(card.score || 0).toLocaleString()}</span>
        ${stampHtml}
        ${renderPosSuitBadges(card)}
        <span class="panel-sub">${esc(statsTag)}</span>
      </div>
      <div class="roster-drawer-actions">
        <button type="button" class="mini-btn" id="btn-roster-goto-planner">查看笔记与配装 →</button>
        ${state.online ? (isArchivedCard
          ? `<button type="button" class="mini-btn roster-btn-restore" id="btn-roster-restore-card">还原回球员库</button>`
          : `<button type="button" class="mini-btn roster-btn-archive" id="btn-roster-archive-card" title="已分解成笔记时移出球员库（可在全盒「已归档」中随时还原）">移出球员库</button>`) : ""}
        <button type="button" class="mini-btn" id="btn-roster-close-drawer">关闭</button>
      </div>
    </div>
    ${handoffHtml}
    ${statsHtml}
    ${skillsHtml}
  `;

  bindStampReplayButtons(drawerEl);
  const shouldScrollDrawer = _rosterDrawerJustOpened;
  _rosterDrawerJustOpened = false;
  if (shouldScrollDrawer) {
    requestAnimationFrame(() => {
      drawerEl.scrollIntoView({ behavior: "smooth", block: "nearest" });
    });
  }
  if (freshEvent) {
    const fireDrawerFx = () => {
      if (!document.body.contains(drawerEl) || drawerEl.classList.contains("hidden")) return;
      const stampEl = drawerEl.querySelector(".celebration-stamp");
      if (stampEl) triggerStampPop(stampEl);
      burstCelebration(stampEl || drawerEl, { palette: freshEvent.palette || "gold", count: 36 });
      if (freshEvent.isRainbow) {
        flashHoloElement(drawerEl, false);
      }
    };
    if (shouldScrollDrawer) {
      setTimeout(fireDrawerFx, 240);
    } else {
      requestAnimationFrame(fireDrawerFx);
    }
  }

  const gotoBtn = $("btn-roster-goto-planner");
  if (gotoBtn) {
    gotoBtn.addEventListener("click", () => {
      if (card.actor_id) {
        hooks.openPlannerForChar?.(Number(card.actor_id), { manual: true, scrollTop: true });
      }
    });
  }
  const archiveBtn = $("btn-roster-archive-card");
  if (archiveBtn) {
    archiveBtn.addEventListener("click", () => archiveRosterCardByKey(card));
  }
  const restoreBtn = $("btn-roster-restore-card");
  if (restoreBtn) {
    restoreBtn.addEventListener("click", () => restoreRosterCardByKey(card.card_key));
  }
  const closeBtn = $("btn-roster-close-drawer");
  if (closeBtn) {
    closeBtn.addEventListener("click", () => {
      state.rosterSelectedKey = "";
      _activeRosterDrawerNote = null;
      renderOverview();
    });
  }
}
