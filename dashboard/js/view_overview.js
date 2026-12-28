import { state, hooks, STAT_LIST } from "./state.js";
import {
  $,
  esc,
  avatarHtml,
  computeRunRecords,
  syncSlidingPill,
  swapContentSmoothly,
  setVerticalCollapse,
  bindImeSafeInput,
  showInlineConfirm,
  showNoteUndoToast,
  ROSTER_CUTOFF_CHOICES,
  rosterTierBadgeClass,
  attrTierBadgeHtml,
} from "./utils.js";
import { apiGet, loadCoreData } from "./api.js";
import {
  syncCelebrationState,
  consumeOverviewFreshCelebrations,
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
let _dailyEventsBound = false;
let _dailyAdjustBusy = false;
let _dailyAdjustOpen = false;
let _dailyAdjustMounted = false;
let _rosterToolbarSig = "";

function _formatBestPoint(pt) {
  const n = Number(pt || 0);
  if (n <= 0) return "";
  if (n >= 10000) return `${(n / 10000).toFixed(1)}万`;
  return n.toLocaleString();
}

function _renderMiniDots(done, target) {
  const cap = Math.max(1, Number(target || 1));
  const filled = Math.max(0, Math.min(cap, Number(done || 0)));
  let html = '<span class="daily-mini-dots" aria-hidden="true">';
  for (let i = 0; i < cap; i++) {
    html += `<span class="daily-mini-dot${i < filled ? " is-on" : ""}"></span>`;
  }
  html += "</span>";
  return html;
}

function _renderAdjustItem(key, label, done, target) {
  const disDec = Number(done || 0) <= 0 ? " disabled" : "";
  const disInc = Number(done || 0) >= Number(target || 0) ? " disabled" : "";
  return `
    <div class="daily-adj-item">
      <span class="daily-adj-lbl">${esc(label)}</span>
      <span class="daily-stepper" role="group" aria-label="微调${esc(label)}">
        <button type="button" class="daily-step-btn" data-daily-key="${esc(key)}" data-daily-action="dec" title="${esc(label)} -1"${disDec}>−</button>
        <span class="daily-adj-val">${done}/${target}</span>
        <button type="button" class="daily-step-btn" data-daily-key="${esc(key)}" data-daily-action="inc" title="${esc(label)} +1"${disInc}>+</button>
      </span>
    </div>
  `;
}

async function _applyDailyAdjust(key, action) {
  if (!state.online || _dailyAdjustBusy) return;
  _dailyAdjustBusy = true;
  try {
    const resp = await fetch("/api/daily/adjust", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, action }),
    });
    const data = await resp.json().catch(() => ({}));
    if (resp.ok && data && data.ok && data.daily_progress) {
      if (state.overview) state.overview.daily_progress = data.daily_progress;
      renderDailyPanel(data.daily_progress);
    }
  } catch (_) {
    // 静默忽略网络抖动
  } finally {
    _dailyAdjustBusy = false;
  }
}

function _bindDailyPanelEvents() {
  if (_dailyEventsBound) return;
  const panel = $("overview-daily-panel");
  if (!panel) return;
  _dailyEventsBound = true;
  panel.addEventListener("click", (ev) => {
    const toggleBtn = ev.target.closest("#btn-daily-toggle-adjust, #btn-daily-close-adjust");
    if (toggleBtn) {
      if (!state.online) return;
      _dailyAdjustOpen = !_dailyAdjustOpen;
      if (state.overview && state.overview.daily_progress) {
        renderDailyPanel(state.overview.daily_progress);
      }
      return;
    }
    const pillTrigger = ev.target.closest(".daily-pill.is-clickable");
    if (pillTrigger) {
      if (!state.online) return;
      _dailyAdjustOpen = !_dailyAdjustOpen;
      if (state.overview && state.overview.daily_progress) {
        renderDailyPanel(state.overview.daily_progress);
      }
      return;
    }
    const resetBtn = ev.target.closest("#btn-daily-reset-all");
    if (resetBtn) {
      _applyDailyAdjust("all", "reset");
      return;
    }
    const stepBtn = ev.target.closest(".daily-step-btn");
    if (stepBtn && !stepBtn.disabled) {
      const key = stepBtn.dataset.dailyKey;
      const action = stepBtn.dataset.dailyAction;
      if (key && action) _applyDailyAdjust(key, action);
    }
  });
}

export function renderDailyPanel(daily) {
  const panel = $("overview-daily-panel");
  const grid = $("overview-daily-grid");
  const leadEl = $("overview-daily-lead");
  const metaEl = $("overview-daily-meta");
  const toggleBtn = $("btn-daily-toggle-adjust");
  const adjustBar = $("overview-daily-adjust");
  if (!panel || !grid) return;

  if (!daily || !daily.holy_mountain || !daily.arena || !daily.equip_borrow || !daily.note_borrow) {
    panel.classList.add("hidden");
    return;
  }
  panel.classList.remove("hidden");
  _bindDailyPanelEvents();

  const hm = daily.holy_mountain;
  const ar = daily.arena;
  const eq = daily.equip_borrow;
  const nt = daily.note_borrow;
  const hasManual = Boolean(daily.has_manual_override);

  if (metaEl) {
    const runsToday = Number(daily.edu_runs_today || 0);
    if (runsToday > 0) {
      metaEl.textContent = `已练 ${runsToday} 局`;
    } else if (!daily.logs_found && !hm.done && !ar.done && !eq.done && !nt.done) {
      metaEl.textContent = "等待日志";
    } else {
      metaEl.textContent = daily.reset_label || "05:00 重置";
    }
  }
  if (leadEl) {
    const tipParts = [];
    if (daily.day_key) tipParts.push(daily.day_key);
    tipParts.push(daily.reset_label || "05:00 重置");
    if (Number(daily.edu_runs_today || 0) > 0) tipParts.push(`今日育成 ${daily.edu_runs_today} 局`);
    leadEl.title = tipParts.join(" · ");
  }

  if (toggleBtn) {
    const showAdjust = Boolean(state.online);
    toggleBtn.classList.toggle("hidden", !showAdjust);
    toggleBtn.classList.toggle("is-active", showAdjust && _dailyAdjustOpen);
    toggleBtn.classList.toggle("has-override", showAdjust && hasManual);
    toggleBtn.setAttribute("aria-expanded", _dailyAdjustOpen ? "true" : "false");
    toggleBtn.textContent = _dailyAdjustOpen ? "收起" : hasManual ? "补记*" : "补记";
    toggleBtn.title = hasManual
      ? "当前包含手动补记，点击展开微调或重置"
      : "手动补记或微调今日次数";
  }

  const clickableCls = state.online ? " is-clickable" : "";
  const hmBest = _formatBestPoint(hm.best_point);
  const hmTip = [
    `圣山模拟战 ${hm.done}/${hm.target}`,
    hmBest ? `今日最高 ${hmBest}` : "PC 结算自动记录",
    hm.manual_delta ? "含手动补记" : "",
    state.online ? "点击可微调补记" : "",
  ].filter(Boolean).join(" · ");

  const arTip = [
    `竞技场 ${ar.done}/${ar.target}`,
    ar.has_server_snapshot ? "服务器直读 · 跨设备同步" : "登录游戏后自动同步",
    ar.manual_delta ? "含手动补记" : "",
    state.online ? "点击可微调补记" : "",
  ].filter(Boolean).join(" · ");

  const renderBorrowPill = (label, obj) => {
    const fr = obj.friend || { done: 0, target: 3, remaining: 3 };
    const gd = obj.guild || { done: 0, target: 3, remaining: 3 };
    const tip = [
      `${label} ${obj.done}/${obj.target}（好友 ${fr.done}/${fr.target} · 协会 ${gd.done}/${gd.target}）`,
      obj.completed ? "今日借用次数已用完" : `还可借 ${obj.remaining} 次`,
      obj.manual_delta ? "含手动补记" : "",
      state.online ? "点击可微调补记" : "",
    ].filter(Boolean).join(" · ");
    return `
      <div class="daily-pill is-borrow${obj.completed ? " is-full" : ""}${clickableCls}" title="${esc(tip)}">
        <span class="daily-pill-name">${esc(label)}</span>
        <span class="daily-pill-count">${obj.done}<span class="daily-pill-den">/${obj.target}</span></span>
        <span class="daily-pill-split">友${fr.done}·协${gd.done}</span>
      </div>
    `;
  };

  grid.innerHTML = `
    <div class="daily-pill is-core${hm.completed ? " is-done" : ""}${clickableCls}" title="${esc(hmTip)}">
      ${hm.completed ? '<span class="daily-check" aria-hidden="true">✓</span>' : _renderMiniDots(hm.done, hm.target)}
      <span class="daily-pill-name">圣山</span>
      <span class="daily-pill-count">${hm.done}<span class="daily-pill-den">/${hm.target}</span></span>
      ${hmBest ? `<span class="daily-pill-extra">${esc(hmBest)}</span>` : ""}
    </div>

    <div class="daily-pill is-core${ar.completed ? " is-done" : ""}${clickableCls}" title="${esc(arTip)}">
      ${ar.completed ? '<span class="daily-check" aria-hidden="true">✓</span>' : _renderMiniDots(ar.done, ar.target)}
      <span class="daily-pill-name">竞技场</span>
      <span class="daily-pill-count">${ar.done}<span class="daily-pill-den">/${ar.target}</span></span>
    </div>

    <span class="daily-group-sep" aria-hidden="true"></span>

    ${renderBorrowPill("器材借用", eq)}
    ${renderBorrowPill("笔记借用", nt)}
  `;

  if (adjustBar) {
    const adjustWrap = $("overview-daily-adjust-wrap");
    const showBar = Boolean(state.online && _dailyAdjustOpen);
    const firstMount = !_dailyAdjustMounted;
    _dailyAdjustMounted = true;
    if (showBar) {
      const eqFr = eq.friend || { done: 0, target: 3 };
      const eqGd = eq.guild || { done: 0, target: 3 };
      const ntFr = nt.friend || { done: 0, target: 3 };
      const ntGd = nt.guild || { done: 0, target: 3 };
      adjustBar.innerHTML = `
        <div class="daily-adj-list">
          ${_renderAdjustItem("holy_mountain", "圣山", hm.done, hm.target)}
          ${_renderAdjustItem("arena", "竞技场", ar.done, ar.target)}
          ${_renderAdjustItem("equip_friend", "器材·友", eqFr.done, eqFr.target)}
          ${_renderAdjustItem("equip_guild", "器材·协", eqGd.done, eqGd.target)}
          ${_renderAdjustItem("note_friend", "笔记·友", ntFr.done, ntFr.target)}
          ${_renderAdjustItem("note_guild", "笔记·协", ntGd.done, ntGd.target)}
        </div>
        <div class="daily-adj-foot">
          ${hasManual ? '<button type="button" class="link-btn daily-reset-btn" id="btn-daily-reset-all" title="清除所有手动补记，恢复纯日志统计">重置补记</button>' : ""}
          <button type="button" class="link-btn daily-close-btn" id="btn-daily-close-adjust">完成</button>
        </div>
      `;
    }
    if (adjustWrap) {
      setVerticalCollapse(adjustWrap, showBar, { immediate: firstMount });
    } else {
      adjustBar.classList.toggle("hidden", !showBar);
    }
  }
}

export async function refreshDailyProgressSilently() {
  if (!state.online) return;
  try {
    const data = await apiGet("/api/daily");
    if (data && data.holy_mountain) {
      if (state.overview) state.overview.daily_progress = data;
      renderDailyPanel(data);
    }
  } catch (_) {}
}

export function playFreshOverviewCelebrationIfVisible() {
  if (state.view !== "overview" || document.visibilityState === "hidden") return;
  const host = $("overview-positions");
  if (!host || host.offsetParent === null) return;
  const targets = consumeOverviewFreshCelebrations();
  if (!targets.length) return;
  targets.forEach((t, idx) => {
    const fire = () => {
      if (state.view !== "overview" || document.visibilityState === "hidden") return;
      const anchor = (t.pos && host.querySelector(`.pos-card[data-pos="${CSS.escape(t.pos)}"]`))
        || document.querySelector("#overview-kpis .kpi-card")
        || host;
      if (anchor && anchor.classList && anchor.classList.contains("pos-card")) {
        anchor.classList.remove("is-cel-pop");
        void anchor.offsetWidth;
        anchor.classList.add("is-cel-pop");
        clearTimeout(anchor._celPopTimer);
        anchor._celPopTimer = setTimeout(() => anchor.classList.remove("is-cel-pop"), 720);
      }
      burstCelebration(anchor, {
        palette: "gold",
        count: t.kind === "global_record" ? 40 : 28,
      });
    };
    if (idx === 0) {
      requestAnimationFrame(fire);
    } else {
      setTimeout(fire, idx * 180);
    }
  });
}

function isBlizzardRecord(r) {
  if (!r || typeof r !== "object") return false;
  if (r.is_blizzard === true || r.best_is_blizzard === true) return true;
  const ch = Number(r.chapter_cfg_id || 0);
  return ch === 6 || ch === 7;
}

export function renderOverview() {
  const ov = state.overview;
  if (!ov) return;
  hooks.renderOverviewLiveBanner?.(state.liveLast);
  const k = ov.kpi;
  const rec = computeRunRecords(ov);
  const onlySnow = Boolean(state.trendOnlySnow);
  const snowBtn = $("btn-trend-only-snow");
  if (snowBtn) {
    snowBtn.classList.toggle("active", onlySnow);
    snowBtn.setAttribute("aria-pressed", onlySnow ? "true" : "false");
  }

  // 1. 4 张 KPI 卡片（开启「❄️ 仅看雪原」时同步聚焦雪原赛季最高分与均分）
  renderDailyPanel(ov.daily_progress);
  const allRuns = ov.runs || [];
  const snowRuns = allRuns.filter((r) => isBlizzardRecord(r) && r.final_rank > 0);
  const snowBestRun = snowRuns.reduce((best, r) => (!best || r.final_rank > best.final_rank ? r : best), null);
  const snowRecent10 = snowRuns.slice(-10);
  const snowAvgRecent10 = snowRecent10.length
    ? Math.round(snowRecent10.reduce((s, r) => s + r.final_rank, 0) / snowRecent10.length)
    : 0;
  const snowAvgAll = snowRuns.length
    ? Math.round(snowRuns.reduce((s, r) => s + r.final_rank, 0) / snowRuns.length)
    : 0;

  const dispBestRank = onlySnow ? (snowBestRun ? snowBestRun.final_rank : 0) : k.best_rank;
  const dispBestChar = onlySnow
    ? (snowBestRun ? snowBestRun.main_name : "")
    : (k.best_char || (rec.globalBestRun ? rec.globalBestRun.main_name : ""));
  const dispBestPos = onlySnow
    ? (snowBestRun ? snowBestRun.main_pos : "")
    : (k.best_pos || (rec.globalBestRun ? rec.globalBestRun.main_pos : ""));
  const dispTotalRuns = onlySnow ? snowRuns.length : k.total_runs;
  const dispAvgRecent10 = onlySnow ? snowAvgRecent10 : (k.avg_rank_recent10 ? Math.round(k.avg_rank_recent10) : 0);
  const dispAvgAll = onlySnow ? snowAvgAll : (k.avg_rank_all ? Math.round(k.avg_rank_all) : 0);

  const bestHolderBadge = dispBestChar
    ? `<span class="badge badge-champ">★ ${esc(dispBestChar)}${dispBestPos ? " · " + esc(dispBestPos) : ""}</span>`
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
      <div class="kpi-label">${onlySnow ? "❄️ 雪原最高分" : "历史最高分"}</div>
      <div class="kpi-val kpi-val-gold">${dispBestRank ? dispBestRank.toLocaleString() : "—"}</div>
      <div class="kpi-foot"><span>${onlySnow ? `雪原归档 ${dispTotalRuns} 局` : `累计归档 ${dispTotalRuns} 局`}</span>${bestHolderBadge}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">${onlySnow ? "❄️ 雪原近 10 局均分" : "近 10 局均分"}</div>
      <div class="kpi-val">${dispAvgRecent10 ? dispAvgRecent10.toLocaleString() : "—"}</div>
      <div class="kpi-foot"><span>${onlySnow ? "雪原总均分" : "全历史均分"} ${dispAvgAll ? dispAvgAll.toLocaleString() : "—"}</span></div>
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
    const cardCls = !hasRank ? "is-empty" : isBest ? "is-best" : "";
    const snowChip = p.best_is_blizzard
      ? '<span class="badge badge-ice ov-snow-chip" title="雪原越冬合训产出">❄️</span>'
      : "";
    return `
      <div class="pos-card ${cardCls}" data-run-id="${esc(p.best_run_id)}" data-pos="${esc(p.pos)}">
        <div class="pos-top">
          <span class="pos-code">${esc(p.pos)} · ${esc(p.pos_cn)}</span>
          ${snowChip}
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

  playFreshOverviewCelebrationIfVisible();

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

  renderOverviewBottom(ov, { animate: false, immediateCollapse: true });
}

function renderOverviewBottom(ov, { animate = false, immediateCollapse = false } = {}) {
  if (!ov) return;
  const k = ov.kpi;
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
  const filterWrapEl = $("roster-filter-bar-wrap");
  const drawerEl = $("roster-detail-drawer");
  const drawerWrapEl = $("roster-detail-drawer-wrap");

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
    renderRosterWall(rosterSummary, wallMode, {
      titleEl,
      subEl,
      bottomEl,
      filterBarEl,
      filterWrapEl,
      drawerEl,
      drawerWrapEl,
      animate,
      immediateCollapse,
    });
    return;
  }

  if (filterWrapEl) setVerticalCollapse(filterWrapEl, false, { immediate: immediateCollapse });
  else if (filterBarEl) filterBarEl.classList.add("hidden");
  if (drawerWrapEl) setVerticalCollapse(drawerWrapEl, false, { immediate: immediateCollapse });
  else if (drawerEl) drawerEl.classList.add("hidden");

  const paintHistory = () => {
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
        const isBlizzC = isBlizzardRecord(c);
        const isHi = c.best_rank >= (isBlizzC ? 12000 : 10000);
        const pct = k.best_rank > 0 ? Math.min(100, Math.round((c.best_rank / k.best_rank) * 100)) : 0;
        return `
          <div class="goal-card" data-cid="${c.char_id || ""}">
            <div class="goal-head">
              ${avatarHtml(c.head, c.name)}
              <div style="min-width:0;flex:1">
                <div class="goal-title">
                  <span>${esc(c.name)}</span>
                  ${c.pos ? `<span class="badge badge-blue">${esc(c.pos)}</span>` : ""}
                  ${isBlizzC ? '<span class="badge badge-ice ov-snow-chip" title="雪原越冬合训产出">❄️</span>' : ""}
                  ${c.has_rainbow_note ? '<span class="badge badge-note-rainbow">彩笔记</span>' : ""}
                </div>
                <div class="goal-meta">均分 ${c.avg_rank ? c.avg_rank.toLocaleString() : "—"} · 累计 ${c.run_count} 局</div>
              </div>
            </div>
            <div class="goal-progress-row">
              <span class="num">最高 <strong style="color:${isHi ? "var(--gold-text)" : "inherit"}">${c.best_rank ? c.best_rank.toLocaleString() : "—"}</strong></span>
            </div>
            <div class="pos-bar"><div class="pos-bar-fill" style="width:${pct}%;background:${isHi ? "var(--mint)" : "var(--accent)"}"></div></div>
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
  };

  if (animate) {
    swapContentSmoothly(bottomEl, paintHistory);
  } else {
    paintHistory();
  }
}

export async function triggerOverviewScan(btnEl, msgEl) {
  if (!state.online) {
    showNoteUndoToast("当前为离线静态快照模式，请通过桌面控制台打开本地作战室后再执行扫描。");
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
    await loadCoreData({ refreshPlanner: true, syncMeta: data && data.sync_meta });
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
    grid: pick("--chart-grid", isDark ? "rgba(148,184,255,0.14)" : "rgba(22,34,56,0.085)"),
    axis: pick("--chart-axis", isDark ? "#98acd0" : "#596b89"),
    line: pick("--chart-line", isDark ? "#4d8dff" : "#2457d6"),
    gradTop: pick("--chart-grad-top", isDark ? "rgba(77,141,255,0.30)" : "rgba(36,87,214,0.15)"),
    gradBot: pick("--chart-grad-bot", isDark ? "rgba(77,141,255,0.02)" : "rgba(36,87,214,0.01)"),
    dotStroke: pick("--chart-dot-stroke", isDark ? "#131f38" : "#fafcff"),
    refLine: pick("--chart-ref-line", isDark ? "#ffb703" : "#d4830c"),
    refLabel: pick("--chart-ref-label", isDark ? "#ffc83d" : "#9c5800"),
    refPillBg: pick("--chart-ref-pill-bg", isDark ? "rgba(255,183,3,0.18)" : "#fcf3d7"),
    peakDot: pick("--chart-peak-dot", isDark ? "#ffb703" : "#e68216"),
    peakDotStroke: pick("--chart-peak-dot-stroke", isDark ? "#131f38" : "#162238"),
  };
}

export function renderTrendChart() {
  const ov = state.overview;
  if (!ov) return;
  let runs = ov.runs.filter((r) => r.final_rank > 0);
  if (state.trendOnlySnow) {
    runs = runs.filter((r) => isBlizzardRecord(r));
  }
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
      : "输入或随机生成口令（例：北空-三分-8421）";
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
  const activeCount = hasRoster ? Number(summary.counts.active || 0) : 0;
  const cfg = (summary && summary.config) || { cutoff_tier: "SS", min_score: 9000 };
  const isScanning = Boolean(state.rosterLiveScan && state.rosterLiveScan.active);

  let curMode = state.rosterWallMode || "auto";
  if (curMode === "auto") {
    curMode = hasRoster ? "roster_best" : "history";
  }

  const nextSig = `${hasRoster ? 1 : 0}:${state.online ? 1 : 0}`;
  const existingSeg = $("roster-wall-mode-seg");
  if (ctrlEl.dataset.rosterToolbarReady === "1" && _rosterToolbarSig === nextSig && (!hasRoster || existingSeg)) {
    // 原位更新：保留分段开关与滑动胶囊，零打断
    if (existingSeg) {
      const allBtn = existingSeg.querySelector('[data-rmode="roster_all"]');
      if (allBtn) {
        const nextLbl = `现存全盒 (${activeCount})`;
        if (allBtn.textContent !== nextLbl) allBtn.textContent = nextLbl;
      }
      existingSeg.querySelectorAll("[data-rmode]").forEach((b) => {
        b.classList.toggle("active", b.dataset.rmode === curMode);
      });
      syncSlidingPill(existingSeg, ".seg-btn.active", { immediate: false });
    }
    const selEl = $("roster-cutoff-select");
    if (selEl && selEl.value !== cfg.cutoff_tier) selEl.value = cfg.cutoff_tier;
    const scanBtn = $("btn-roster-live-scan");
    if (scanBtn) {
      scanBtn.className = `action-btn ${isScanning ? "action-btn-danger" : "action-btn-primary"}`;
      scanBtn.textContent = isScanning ? "⏹ 停止并入库" : "📷 跟拍注册球员";
    }
    return;
  }

  _rosterToolbarSig = nextSig;
  ctrlEl.dataset.rosterToolbarReady = "1";

  const segHtml = hasRoster ? `
    <div class="seg" id="roster-wall-mode-seg">
      <button type="button" class="seg-btn ${curMode === "roster_best" ? "active" : ""}" data-rmode="roster_best">现存主力</button>
      <button type="button" class="seg-btn ${curMode === "roster_all" ? "active" : ""}" data-rmode="roster_all">现存全盒 (${activeCount})</button>
      <button type="button" class="seg-btn ${curMode === "history" ? "active" : ""}" data-rmode="history">历史战绩</button>
    </div>
  ` : "";

  const tierChoices = (summary && Array.isArray(summary.cutoff_tier_choices) && summary.cutoff_tier_choices.length)
    ? summary.cutoff_tier_choices
    : ROSTER_CUTOFF_CHOICES;
  const tierSelectHtml = state.online ? `
    <select id="roster-cutoff-select" class="ctrl-select" title="跟拍收录与详情自动补全的最低段位（仅保留该段位及以上）">
      ${tierChoices.map((t) =>
        `<option value="${esc(t)}" ${cfg.cutoff_tier === t ? "selected" : ""}>≥ ${esc(t)}</option>`
      ).join("")}
    </select>
  ` : "";

  const scanBtnHtml = state.online ? `
    <button type="button" class="action-btn ${isScanning ? "action-btn-danger" : "action-btn-primary"}" id="btn-roster-live-scan">
      ${isScanning ? "⏹ 停止并入库" : "📷 跟拍注册球员"}
    </button>
  ` : "";

  ctrlEl.innerHTML = `
    ${segHtml}
    ${tierSelectHtml}
    ${scanBtnHtml}
  `;

  const seg = $("roster-wall-mode-seg");
  if (seg) {
    requestAnimationFrame(() => syncSlidingPill(seg, ".seg-btn.active", { immediate: true }));
    seg.querySelectorAll("[data-rmode]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const nextMode = btn.dataset.rmode || "roster_best";
        if (nextMode === state.rosterWallMode || (state.rosterWallMode === "auto" && nextMode === curMode && btn.classList.contains("active"))) {
          return;
        }
        state.rosterWallMode = nextMode;
        state.rosterSelectedKey = "";
        if (nextMode !== "roster_all") {
          state.rosterBatchMode = false;
          state.rosterBatchSelected = [];
        }
        seg.querySelectorAll("[data-rmode]").forEach((x) => x.classList.toggle("active", x === btn));
        syncSlidingPill(seg);
        renderOverviewBottom(state.overview, { animate: true, immediateCollapse: false });
      });
    });
  }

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
  const minSc = Number((d && d.min_score) || 9000);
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
  post_edu_decomposed: "结算后分解撤回",
  not_seen_in_authoritative_sweep: "全扫核销",
};

let _rosterLastArchivedUndo = null;
let _rosterUndoTimer = null;

function _exitRosterBatchMode() {
  state.rosterBatchMode = false;
  state.rosterBatchSelected = [];
}

function _computeDuplicateOldKeys(visibleList, allCards) {
  const bestByActor = new Map();
  for (const c of (allCards || [])) {
    const aid = Number(c.actor_id || 0);
    if (!aid || !c.card_key) continue;
    const prev = bestByActor.get(aid);
    if (!prev) {
      bestByActor.set(aid, c);
      continue;
    }
    const sc = Number(c.score || 0);
    const psc = Number(prev.score || 0);
    if (
      sc > psc
      || (sc === psc && Boolean(c.in_team) && !Boolean(prev.in_team))
      || (sc === psc && Boolean(c.in_team) === Boolean(prev.in_team) && c.completeness === "full" && prev.completeness !== "full")
    ) {
      bestByActor.set(aid, c);
    }
  }
  const out = [];
  for (const c of (visibleList || [])) {
    if (!c || !c.card_key || c.in_team) continue;
    const best = bestByActor.get(Number(c.actor_id || 0));
    if (best && best.card_key && best.card_key !== c.card_key) {
      out.push(c.card_key);
    }
  }
  return out;
}

function _setRosterUndoNotice(cardsOrCard) {
  if (_rosterUndoTimer) {
    clearTimeout(_rosterUndoTimer);
    _rosterUndoTimer = null;
  }
  const cards = Array.isArray(cardsOrCard)
    ? cardsOrCard.filter((c) => c && c.card_key)
    : (cardsOrCard && cardsOrCard.card_key ? [cardsOrCard] : []);
  if (!cards.length) {
    _rosterLastArchivedUndo = null;
    return;
  }
  const first = cards[0];
  _rosterLastArchivedUndo = {
    card_keys: cards.map((c) => c.card_key),
    count: cards.length,
    actor_name: first.actor_name || `#${first.actor_id || ""}`,
    score: Number(first.score || 0),
  };
  _rosterUndoTimer = setTimeout(() => {
    _rosterLastArchivedUndo = null;
    _rosterUndoTimer = null;
    if (state.view === "overview") {
      renderOverview();
    }
  }, 10000);
}

function _renderRosterUndoBarHtml() {
  if (!_rosterLastArchivedUndo || !(_rosterLastArchivedUndo.card_keys || []).length) return "";
  const labelHtml = _rosterLastArchivedUndo.count > 1
    ? `<strong>${_rosterLastArchivedUndo.count} 张球员卡</strong>`
    : `<strong>${esc(_rosterLastArchivedUndo.actor_name)} ${Number(_rosterLastArchivedUndo.score || 0).toLocaleString()}</strong>`;
  return `
    <div class="roster-undo-bar">
      <span>已将 ${labelHtml} 移入归档</span>
      <button type="button" class="mini-btn" id="btn-roster-undo-archive">撤销移出</button>
    </div>
  `;
}

async function archiveRosterCardsBatch(cards, { reason = "manual_decomposed" } = {}) {
  if (!state.online) return;
  const list = (Array.isArray(cards) ? cards : []).filter((c) => c && c.card_key);
  if (!list.length) return;
  const inTeamCards = list.filter((c) => Boolean(c.in_team));
  if (inTeamCards.length > 0) {
    const promptMsg = list.length === 1
      ? `「${list[0].actor_name || "?"} ${list[0].score || 0}」当前标记为编队中，确认移出球员库吗？（移出后仍可在全盒「已归档」中随时还原）`
      : `所选 ${list.length} 张球员卡中有 ${inTeamCards.length} 张当前标记为编队中，确认一并移出球员库吗？（移出后仍可在全盒「已归档」中随时还原）`;
    const ok = await showInlineConfirm({
      title: "确认移出球员库",
      message: promptMsg,
      confirmLabel: "移出",
      cancelLabel: "取消",
      danger: true,
    });
    if (!ok) return;
  }
  const keys = list.map((c) => c.card_key);
  const bodyPayload = keys.length === 1 ? { card_key: keys[0], reason } : { card_keys: keys, reason };
  try {
    const resp = await fetch("/api/roster/archive", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyPayload),
    });
    const data = await resp.json();
    if (!data || !data.ok) {
      showNoteUndoToast((data && data.error) || "移出球员库失败");
      return;
    }
    if (data.roster_summary && state.overview) {
      state.overview.roster_summary = data.roster_summary;
      syncCelebrationState(state.overview, state.box);
    }
    const keySet = new Set(keys);
    if (state.rosterSelectedKey && keySet.has(state.rosterSelectedKey)) {
      state.rosterSelectedKey = "";
      _activeRosterDrawerNote = null;
    }
    state.rosterBatchSelected = (state.rosterBatchSelected || []).filter((k) => !keySet.has(k));
    const remainCnt = Number((data.roster_summary && data.roster_summary.counts && data.roster_summary.counts.active) || 0);
    if (remainCnt <= 0) {
      _exitRosterBatchMode();
    }
    _setRosterUndoNotice(list);
    renderOverview();
  } catch (err) {
    console.warn("archive roster cards failed:", err);
  }
}

async function archiveRosterCardByKey(card, { reason = "manual_decomposed" } = {}) {
  if (!card || !card.card_key) return;
  await archiveRosterCardsBatch([card], { reason });
}

async function restoreRosterCardsByKeys(cardKeys) {
  if (!state.online) return;
  const keys = (Array.isArray(cardKeys) ? cardKeys : [cardKeys]).map((k) => String(k || "").trim()).filter(Boolean);
  if (!keys.length) return;
  const bodyPayload = keys.length === 1 ? { card_key: keys[0] } : { card_keys: keys };
  try {
    const resp = await fetch("/api/roster/restore", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(bodyPayload),
    });
    const data = await resp.json();
    if (!data || !data.ok) {
      showNoteUndoToast((data && data.error) || "还原球员失败");
      return;
    }
    if (data.roster_summary && state.overview) {
      state.overview.roster_summary = data.roster_summary;
      syncCelebrationState(state.overview, state.box);
    }
    _setRosterUndoNotice(null);
    if (state.rosterSelectedKey && keys.includes(state.rosterSelectedKey)) {
      state.rosterSelectedKey = "";
    }
    renderOverview();
  } catch (err) {
    console.warn("restore roster card failed:", err);
  }
}

async function restoreRosterCardByKey(cardKey) {
  await restoreRosterCardsByKeys([cardKey]);
}

function renderRosterWall(summary, mode, els) {
  const { titleEl, subEl, bottomEl, filterBarEl, filterWrapEl, drawerEl, drawerWrapEl, animate = false, immediateCollapse = false } = els;
  const counts = (summary && summary.counts) || {};
  const allCards = (summary && summary.cards) || [];
  const archivedCards = (summary && summary.archived_cards) || [];
  const bestCards = (summary && summary.by_char_best) || [];
  const isAll = mode === "roster_all";
  const isArchivedView = isAll && state.rosterFilterStatus === "archived";
  if (!isAll || isArchivedView || !state.online || !allCards.length) {
    _exitRosterBatchMode();
  }
  const activeKeySet = new Set(allCards.map((c) => c.card_key));
  state.rosterBatchSelected = (state.rosterBatchSelected || []).filter((k) => activeKeySet.has(k));
  const batchActive = Boolean(state.rosterBatchMode && isAll && !isArchivedView && state.online);
  if (batchActive && state.rosterSelectedKey) {
    state.rosterSelectedKey = "";
    _activeRosterDrawerNote = null;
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
  const dupOldKeys = batchActive ? _computeDuplicateOldKeys(list, allCards) : [];
  const batchSelectedSet = new Set(state.rosterBatchSelected || []);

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

  // 全盒筛选条（纵向平滑展开/收拢，收拢时不清空内容防闪烁）
  if (filterBarEl) {
    const showFilter = isAll || Boolean(_rosterLastArchivedUndo);
    if (!isAll) {
      if (_rosterLastArchivedUndo) {
        filterBarEl.dataset.mode = "undo_only";
        filterBarEl.dataset.controlsSig = "";
        filterBarEl.dataset.actionsSig = "";
        filterBarEl.dataset.batchSig = "";
        filterBarEl.innerHTML = _renderRosterUndoBarHtml();
        const undoBtn = $("btn-roster-undo-archive");
        if (undoBtn) {
          undoBtn.addEventListener("click", () => restoreRosterCardsByKeys(_rosterLastArchivedUndo.card_keys));
        }
      }
    } else {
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
      const undoHtml = _renderRosterUndoBarHtml();
      const batchToggleHtml = (state.online && !isArchivedView && allCards.length > 0)
        ? `<button type="button" class="mini-btn ${batchActive ? "active" : ""}" id="btn-roster-batch-toggle" title="勾选多张过期球员卡批量移入归档">${batchActive ? "完成整理" : "批量整理"}</button>`
        : "";
      const selCount = batchSelectedSet.size;
      const batchBarHtml = batchActive ? `
        <div class="roster-batch-bar" id="roster-batch-bar">
          <div class="roster-batch-group">
            <span class="roster-batch-count" id="roster-batch-count">${selCount > 0 ? `已选 <strong>${selCount}</strong> 张` : "点击卡片勾选要移出的旧卡"}</span>
            <button type="button" class="mini-btn" id="btn-roster-batch-select-dups" ${dupOldKeys.length === 0 ? "disabled" : ""} title="勾选当前列表中同角色非最高分且未编队的旧卡">选重复旧卡 (${dupOldKeys.length})</button>
            <button type="button" class="mini-btn" id="btn-roster-batch-select-all" ${list.length === 0 ? "disabled" : ""}>全选当前 (${list.length})</button>
            <button type="button" class="mini-btn" id="btn-roster-batch-clear" ${selCount === 0 ? "disabled" : ""}>清空</button>
          </div>
          <div class="roster-batch-group">
            <button type="button" class="mini-btn roster-btn-archive" id="btn-roster-batch-archive" ${selCount === 0 ? "disabled" : ""}>移出所选 (${selCount})</button>
          </div>
        </div>
      ` : "";

      // 首次进入全盒模式时挂载静态壳层（#roster-kw-filter 仅挂载一次，绝不随输入重建以保护中文 IME）
      if (filterBarEl.dataset.mode !== "roster_all" || !$("roster-kw-filter") || !$("roster-filter-controls")) {
        filterBarEl.innerHTML = `
          <div class="roster-filter-controls" id="roster-filter-controls" style="display:contents"></div>
          <input type="text" id="roster-kw-filter" class="ctrl-input" placeholder="搜角色名…" value="${esc(state.rosterFilterKw || "")}" />
          <div class="roster-filter-actions" id="roster-filter-actions" style="display:contents"></div>
          <div class="roster-filter-batch" id="roster-filter-batch" style="display:contents"></div>
        `;
        filterBarEl.dataset.mode = "roster_all";
        filterBarEl.dataset.controlsSig = "";
        filterBarEl.dataset.actionsSig = "";
        filterBarEl.dataset.batchSig = "";
        const kwInp = $("roster-kw-filter");
        if (kwInp) {
          bindImeSafeInput(kwInp, (val) => {
            state.rosterFilterKw = val || "";
            renderOverviewBottom(state.overview, { animate: false, immediateCollapse: true });
          }, 160);
        }
      } else {
        const kwInp = $("roster-kw-filter");
        if (kwInp && document.activeElement !== kwInp && kwInp.value !== (state.rosterFilterKw || "")) {
          kwInp.value = state.rosterFilterKw || "";
        }
      }

      const controlsEl = $("roster-filter-controls");
      const controlsSig = `${state.rosterFilterPos || "ALL"}|${state.rosterFilterStyle || "ALL"}|${state.rosterFilterStatus || "ALL"}|${archCnt}`;
      if (controlsEl && filterBarEl.dataset.controlsSig !== controlsSig) {
        filterBarEl.dataset.controlsSig = controlsSig;
        controlsEl.innerHTML = `
          <div class="roster-filter-group">
            ${posOpts.map((p) => `<button type="button" class="mini-btn ${state.rosterFilterPos === p ? "active" : ""}" data-rfpos="${p}">${p === "ALL" ? "全位置" : (ROSTER_POS_CN[p] || p)}</button>`).join("")}
          </div>
          <div class="roster-filter-group">
            ${styleOpts.map((s) => `<button type="button" class="mini-btn ${state.rosterFilterStyle === s ? "active" : ""}" data-rfstyle="${s}">${s === "ALL" ? "全流派" : s}</button>`).join("")}
          </div>
          <select id="roster-status-filter" class="ctrl-select">
            ${statusOpts.map((o) => `<option value="${o.v}" ${state.rosterFilterStatus === o.v ? "selected" : ""}>${o.t}</option>`).join("")}
          </select>
        `;
        controlsEl.querySelectorAll("[data-rfpos]").forEach((b) => {
          b.addEventListener("click", () => {
            state.rosterFilterPos = b.dataset.rfpos || "ALL";
            renderOverviewBottom(state.overview, { animate: true, immediateCollapse: true });
          });
        });
        controlsEl.querySelectorAll("[data-rfstyle]").forEach((b) => {
          b.addEventListener("click", () => {
            state.rosterFilterStyle = b.dataset.rfstyle || "ALL";
            renderOverviewBottom(state.overview, { animate: true, immediateCollapse: true });
          });
        });
        const stSel = $("roster-status-filter");
        if (stSel) {
          stSel.addEventListener("change", () => {
            state.rosterFilterStatus = stSel.value || "ALL";
            state.rosterSelectedKey = "";
            if (state.rosterFilterStatus === "archived") {
              _exitRosterBatchMode();
            }
            renderOverviewBottom(state.overview, { animate: true, immediateCollapse: true });
          });
        }
      }

      const actionsEl = $("roster-filter-actions");
      const undoKey = _rosterLastArchivedUndo ? (_rosterLastArchivedUndo.card_keys || []).join(",") : "";
      const actionsSig = `${batchActive ? 1 : 0}|${state.online ? 1 : 0}|${isArchivedView ? 1 : 0}|${allCards.length > 0 ? 1 : 0}|${undoKey}`;
      if (actionsEl && filterBarEl.dataset.actionsSig !== actionsSig) {
        filterBarEl.dataset.actionsSig = actionsSig;
        actionsEl.innerHTML = `${batchToggleHtml}${undoHtml}`;
        const batchToggleBtn = $("btn-roster-batch-toggle");
        if (batchToggleBtn) {
          batchToggleBtn.addEventListener("click", () => {
            if (state.rosterBatchMode) {
              _exitRosterBatchMode();
            } else {
              state.rosterBatchMode = true;
              state.rosterBatchSelected = [];
              state.rosterSelectedKey = "";
              _activeRosterDrawerNote = null;
            }
            renderOverviewBottom(state.overview, { animate: false, immediateCollapse: true });
          });
        }
        const undoBtn = $("btn-roster-undo-archive");
        if (undoBtn && _rosterLastArchivedUndo) {
          undoBtn.addEventListener("click", () => restoreRosterCardsByKeys(_rosterLastArchivedUndo.card_keys));
        }
      }

      filterBarEl._rosterRefs = { list, dupOldKeys, allCards };
      const batchEl = $("roster-filter-batch");
      const batchSig = batchActive ? `1|${selCount}|${dupOldKeys.length}|${list.length}` : "0";
      if (batchEl && filterBarEl.dataset.batchSig !== batchSig) {
        filterBarEl.dataset.batchSig = batchSig;
        batchEl.innerHTML = batchBarHtml;
        if (batchActive) {
          const syncBatchBarUi = () => {
            const curSet = new Set(state.rosterBatchSelected || []);
            const cnt = curSet.size;
            const cntEl = $("roster-batch-count");
            if (cntEl) {
              cntEl.innerHTML = cnt > 0 ? `已选 <strong>${cnt}</strong> 张` : "点击卡片勾选要移出的旧卡";
            }
            const clearBtn = $("btn-roster-batch-clear");
            if (clearBtn) clearBtn.disabled = cnt === 0;
            const archBtn = $("btn-roster-batch-archive");
            if (archBtn) {
              archBtn.disabled = cnt === 0;
              archBtn.textContent = `移出所选 (${cnt})`;
            }
            bottomEl.querySelectorAll(".roster-card[data-rkey]").forEach((cardEl) => {
              const checked = curSet.has(cardEl.dataset.rkey || "");
              cardEl.classList.toggle("is-batch-checked", checked);
              const chk = cardEl.querySelector(".roster-batch-check");
              if (chk) chk.textContent = checked ? "✓" : "";
            });
          };
          const dupBtn = $("btn-roster-batch-select-dups");
          if (dupBtn) {
            dupBtn.addEventListener("click", () => {
              const refs = filterBarEl._rosterRefs || {};
              const next = new Set(state.rosterBatchSelected || []);
              (refs.dupOldKeys || []).forEach((k) => next.add(k));
              state.rosterBatchSelected = Array.from(next);
              syncBatchBarUi();
            });
          }
          const selAllBtn = $("btn-roster-batch-select-all");
          if (selAllBtn) {
            selAllBtn.addEventListener("click", () => {
              const refs = filterBarEl._rosterRefs || {};
              const next = new Set(state.rosterBatchSelected || []);
              (refs.list || []).forEach((c) => { if (c && c.card_key) next.add(c.card_key); });
              state.rosterBatchSelected = Array.from(next);
              syncBatchBarUi();
            });
          }
          const clearBtn = $("btn-roster-batch-clear");
          if (clearBtn) {
            clearBtn.addEventListener("click", () => {
              state.rosterBatchSelected = [];
              syncBatchBarUi();
            });
          }
          const batchArchBtn = $("btn-roster-batch-archive");
          if (batchArchBtn) {
            batchArchBtn.addEventListener("click", () => {
              const refs = filterBarEl._rosterRefs || {};
              const curSet = new Set(state.rosterBatchSelected || []);
              const picked = (refs.allCards || []).filter((c) => curSet.has(c.card_key));
              archiveRosterCardsBatch(picked);
            });
          }
        }
      }
    }
    if (filterWrapEl) {
      setVerticalCollapse(filterWrapEl, showFilter, { immediate: immediateCollapse });
    } else {
      filterBarEl.classList.toggle("hidden", !showFilter);
    }
  }

  const maxScore = list.length ? Math.max(...list.map((c) => Number(c.score || 0)), 12000) : 12000;

  const paintRosterCards = () => {
    bottomEl.className = "goal-grid";
    if (!list.length) {
      bottomEl.innerHTML = `<div class="panel-sub" style="padding:18px 4px">${isArchivedView ? "暂无已归档球员。" : "当前筛选条件下暂无匹配球员。"}</div>`;
    } else {
      bottomEl.innerHTML = list.map((c) => {
        const score = Number(c.score || 0);
        const isBlizzCard = isBlizzardRecord(c);
        const isHi = score >= (isBlizzCard ? 12000 : 10000);
        const pct = maxScore > 0 ? Math.min(100, Math.round((score / maxScore) * 100)) : 0;
        const skCnt = (c.skill_ids || []).length;
        const isSelected = !batchActive && state.rosterSelectedKey && state.rosterSelectedKey === c.card_key;
        const isBatchChecked = batchActive && batchSelectedSet.has(c.card_key);
        const isArchCard = Boolean(c.archived || isArchivedView);
        const copyHtml = (!isAll && Number(c.copy_count || 1) > 1)
          ? `<span class="badge" title="现存同角色卡数">×${c.copy_count}</span>`
          : "";
        const snowHtml = isBlizzCard
          ? '<span class="badge badge-ice ov-snow-chip" title="雪原越冬合训产出">❄️</span>'
          : "";
        const teamHtml = (!isArchCard && c.in_team) ? '<span class="badge badge-roster-team">编队中</span>' : "";
        const archTagHtml = isArchCard
          ? `<span class="badge">${esc(ROSTER_ARCHIVE_REASON_LABEL[c.archive_reason] || "已归档")}</span>`
          : "";
        const footMeta = isArchCard
          ? `<span>${c.archived_at ? String(c.archived_at).replace("T", " ").slice(5, 16) : "已归档"}</span>`
          : (c.completeness === "full"
            ? `<span>${skCnt} 技能 · ${esc(ROSTER_SOURCE_LABEL[c.data_source] || "完整")}</span>`
            : `<span class="roster-need-detail">点开游戏详情自动补全</span>`);
        const quickRestoreHtml = (isArchCard && state.online)
          ? `<button type="button" class="mini-btn roster-card-restore-btn" data-restore-key="${esc(c.card_key)}" title="还原回现存球员库">还原</button>`
          : (batchActive
            ? `<span class="roster-batch-check" aria-hidden="true">${isBatchChecked ? "✓" : ""}</span>`
            : "");

        return `
          <div class="goal-card roster-card ${isSelected ? "is-selected" : ""} ${batchActive ? "is-batch-mode" : ""} ${isBatchChecked ? "is-batch-checked" : ""} ${isArchCard ? "is-archived" : ""}" data-rkey="${esc(c.card_key)}" data-cid="${c.actor_id || ""}">
            <div class="goal-head">
              ${avatarHtml(c.head, c.actor_name)}
              <div style="min-width:0;flex:1">
                <div class="goal-title">
                  <span>${esc(c.actor_name || `#${c.actor_id}`)}</span>
                  <span class="badge ${rosterTierBadgeClass(c.tier)}">${esc(c.tier || "")}</span>
                  ${snowHtml}
                  ${copyHtml}
                  ${teamHtml}
                  ${archTagHtml}
                </div>
                <div class="goal-meta roster-meta-pills">
                  ${renderPosSuitBadges(c)}
                  ${c.style ? `<span class="badge">${esc(c.style)}</span>` : ""}
                </div>
              </div>
              ${quickRestoreHtml}
            </div>
            <div class="goal-progress-row">
              <span class="num"><strong style="color:${isHi ? "var(--gold-text)" : "inherit"}">${score ? score.toLocaleString() : "—"}</strong></span>
              <span class="panel-sub">${footMeta}</span>
            </div>
            <div class="pos-bar"><div class="pos-bar-fill" style="width:${pct}%;background:${isArchCard ? "var(--text-muted)" : (isHi ? "var(--mint)" : "var(--accent)")}"></div></div>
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
          if (batchActive) {
            const curSet = new Set(state.rosterBatchSelected || []);
            if (curSet.has(key)) curSet.delete(key);
            else if (key) curSet.add(key);
            state.rosterBatchSelected = Array.from(curSet);
            const checked = curSet.has(key);
            el.classList.toggle("is-batch-checked", checked);
            const chk = el.querySelector(".roster-batch-check");
            if (chk) chk.textContent = checked ? "✓" : "";
            const cnt = curSet.size;
            const cntEl = $("roster-batch-count");
            if (cntEl) {
              cntEl.innerHTML = cnt > 0 ? `已选 <strong>${cnt}</strong> 张` : "点击卡片勾选要移出的旧卡";
            }
            const clearBtn = $("btn-roster-batch-clear");
            if (clearBtn) clearBtn.disabled = cnt === 0;
            const archBtn = $("btn-roster-batch-archive");
            if (archBtn) {
              archBtn.disabled = cnt === 0;
              archBtn.textContent = `移出所选 (${cnt})`;
            }
            return;
          }
          const opening = state.rosterSelectedKey !== key;
          state.rosterSelectedKey = opening ? key : "";
          _rosterDrawerJustOpened = opening;
          if (!opening) {
            _activeRosterDrawerNote = null;
          }
          bottomEl.querySelectorAll(".roster-card[data-rkey]").forEach((cardEl) => {
            cardEl.classList.toggle("is-selected", cardEl.dataset.rkey === state.rosterSelectedKey);
          });
          renderRosterDetailDrawer(drawerEl, list, allCards, archivedCards, { drawerWrapEl, immediate: false });
        });
      });
    }
  };

  if (animate) {
    swapContentSmoothly(bottomEl, paintRosterCards);
  } else {
    paintRosterCards();
  }

  renderRosterDetailDrawer(drawerEl, list, allCards, archivedCards, { drawerWrapEl, immediate: immediateCollapse });
}

function renderRosterDetailDrawer(drawerEl, visibleList, allCards, archivedCards = [], { drawerWrapEl = $("roster-detail-drawer-wrap"), immediate = false } = {}) {
  if (!drawerEl) return;
  const key = state.rosterSelectedKey;
  if (!key) {
    if (drawerWrapEl) setVerticalCollapse(drawerWrapEl, false, { immediate });
    else {
      drawerEl.classList.add("hidden");
      drawerEl.innerHTML = "";
    }
    return;
  }
  const card = visibleList.find((c) => c.card_key === key)
    || allCards.find((c) => c.card_key === key)
    || archivedCards.find((c) => c.card_key === key);
  if (!card) {
    if (drawerWrapEl) setVerticalCollapse(drawerWrapEl, false, { immediate });
    else {
      drawerEl.classList.add("hidden");
      drawerEl.innerHTML = "";
    }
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
      ${STAT_LIST.map((st) => {
        const sv = Number(showStats[st.id] || 0);
        return `
          <div class="roster-stat-cell">
            <span class="roster-stat-lbl">${esc(st.name)}</span>
            <div class="roster-stat-val-row">
              ${attrTierBadgeHtml(sv)}
              <span class="roster-stat-val num">${sv.toLocaleString()}</span>
            </div>
          </div>
        `;
      }).join("")}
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

  // 若顺路点开抽屉时恰好撞上尚未消费的新鲜真高光（位置/全号新高或首次出彩），轻放一次并当场消费
  const overviewVisible = state.view === "overview" && document.visibilityState !== "hidden" && drawerEl.offsetParent !== null;
  const pendingItems = (!isArchivedCard && overviewVisible) ? getPendingCelebrationsForChar(card.actor_id, card.positions || []) : [];
  let freshEvent = null;
  if (pendingItems.length > 0) {
    const globalEv = pendingItems.find((x) => x.item && x.item.kind === "global_record");
    const posEv = pendingItems.find((x) => x.item && x.item.kind === "pos_record");
    const rainEv = pendingItems.find((x) => x.item && x.item.kind === "char_first_rainbow");
    const primary = (globalEv || posEv || rainEv)?.item;
    if (primary) {
      let label = "突破新高";
      let sub = "";
      let theme = "gold";
      let palette = "gold";
      let handoffLine = "";
      if (primary.kind === "global_record") {
        label = "全号新纪录";
        sub = primary.delta > 0 ? `+${primary.delta}` : "";
        handoffLine = formatHandoffSummary(Object.assign({ scope: "pos" }, primary));
      } else if (primary.kind === "pos_record") {
        label = primary.throne_change ? `${primary.pos} 新王登顶` : `${primary.pos} 新纪录`;
        sub = primary.delta > 0 ? `+${primary.delta}` : "";
        handoffLine = formatHandoffSummary(Object.assign({ scope: "pos" }, primary));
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
  } else if (Number(card.score || 0) >= 12250) {
    stampHtml = renderCelebrationStampHtml({
      label: `${card.tier || "★A"} 星级殿堂`,
      theme: "rainbow",
      palette: "rainbow",
    });
  } else if (Number(card.score || 0) >= 11500) {
    stampHtml = renderCelebrationStampHtml({
      label: "SSS+ 殿堂卡",
      theme: "rainbow",
      palette: "rainbow",
    });
  }

  drawerEl.classList.remove("hidden");
  const paintDrawer = () => {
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
  };
  const wasOpen = Boolean(drawerWrapEl && drawerWrapEl.classList.contains("is-open"));
  if (wasOpen && !immediate) {
    swapContentSmoothly(drawerEl, paintDrawer, { animateHeight: false, fade: true });
  } else {
    paintDrawer();
  }
  if (drawerWrapEl) {
    setVerticalCollapse(drawerWrapEl, true, { immediate });
  }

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
      const closed = drawerWrapEl ? !drawerWrapEl.classList.contains("is-open") : drawerEl.classList.contains("hidden");
      if (!document.body.contains(drawerEl) || closed) return;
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
      document.querySelectorAll("#overview-bottlenecks .roster-card.is-selected").forEach((cEl) => {
        cEl.classList.remove("is-selected");
      });
      if (drawerWrapEl) setVerticalCollapse(drawerWrapEl, false, { immediate: false });
      else {
        drawerEl.classList.add("hidden");
        drawerEl.innerHTML = "";
      }
    });
  }
}
